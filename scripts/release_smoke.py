#!/usr/bin/env python3
"""Deterministic release smoke verification for FilamentDB.

Runs non-destructive checks in isolated temporary directories without touching
the real data/filaments.tsv library, macOS Dock, built app bundles, or TD1 hardware.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python <3.11 fallback
    tomllib = None  # type: ignore[assignment]

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import filament_db
from tsv_safety import FIELDNAMES, ensure_hex_color, load_tsv_records, normalize_td


@dataclass(frozen=True)
class CheckResult:
    """Result for one deterministic release smoke check."""

    name: str
    passed: bool
    detail: str


def expected_visible_version(package_version: str) -> str:
    """Map a package version like '0.43.1' to its expected GUI badge 'v43.1'."""
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", package_version.strip())
    if not match:
        raise ValueError(
            f"Unsupported package version format {package_version!r} (expected MAJOR.MINOR.PATCH)"
        )
    major, minor, patch = (int(part) for part in match.groups())
    if major == 0:
        return f"v{minor}.{patch}"
    return f"v{major}.{minor}.{patch}"


def _read_pyproject_project(pyproject_path: Path) -> tuple[str, str]:
    text = pyproject_path.read_text(encoding="utf-8")
    if tomllib is not None:
        data = tomllib.loads(text)
        project = data.get("project", {})
        name = str(project.get("name", "")).strip()
        version = str(project.get("version", "")).strip()
        return name, version
    name_match = re.search(r'^name\s*=\s*"([^"]+)"', text, re.MULTILINE)
    version_match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    return (
        name_match.group(1).strip() if name_match else "",
        version_match.group(1).strip() if version_match else "",
    )


def _extract_regex(path: Path, pattern: str) -> str:
    text = path.read_text(encoding="utf-8")
    match = re.search(pattern, text, re.MULTILINE)
    return match.group(1).strip() if match else ""


def read_version_metadata(project_root: Path = PROJECT_ROOT) -> dict[str, str]:
    """Read package and visible version declarations across FilamentDB release files."""
    pyproject_name, pyproject_version = _read_pyproject_project(project_root / "pyproject.toml")
    gui_visible = _extract_regex(
        project_root / "filament_db_gui.py",
        r'^VISIBLE_VERSION\s*=\s*"([^"]+)"',
    )
    build_version = _extract_regex(
        project_root / "build_macos_app.py",
        r'^VERSION\s*=\s*"([^"]+)"',
    )
    build_app_name = _extract_regex(
        project_root / "build_macos_app.py",
        r'^APP_NAME\s*=\s*"([^"]+)"',
    )
    uv_lock_version = ""
    uv_lock_path = project_root / "uv.lock"
    if uv_lock_path.exists():
        uv_lock_version = _extract_regex(
            uv_lock_path,
            r'\[\[package\]\]\nname\s*=\s*"filamentdb"\nversion\s*=\s*"([^"]+)"',
        )
    return {
        "package_name": pyproject_name,
        "pyproject_version": pyproject_version,
        "gui_visible_version": gui_visible,
        "build_version": build_version,
        "build_app_name": build_app_name,
        "uv_lock_version": uv_lock_version,
    }


def check_version_metadata(project_root: Path = PROJECT_ROOT) -> CheckResult:
    """Verify package metadata and visible GUI version alignment across the repo."""
    meta = read_version_metadata(project_root)
    errors: list[str] = []

    if meta["package_name"] != "filamentdb":
        errors.append(f"pyproject.toml name={meta['package_name']!r} (expected 'filamentdb')")

    expected_gui: Optional[str] = None
    try:
        expected_gui = expected_visible_version(meta["pyproject_version"])
    except ValueError as exc:
        errors.append(f"pyproject.toml version invalid: {exc}")

    if expected_gui is not None and meta["gui_visible_version"] != expected_gui:
        errors.append(
            f"filament_db_gui.py VISIBLE_VERSION={meta['gui_visible_version']!r} "
            f"(expected {expected_gui!r} for pyproject.toml {meta['pyproject_version']!r})"
        )

    if meta["build_version"] != meta["pyproject_version"]:
        errors.append(
            f"build_macos_app.py VERSION={meta['build_version']!r} "
            f"(expected {meta['pyproject_version']!r})"
        )

    if meta["build_app_name"] != "filamentDB":
        errors.append(f"build_macos_app.py APP_NAME={meta['build_app_name']!r} (expected 'filamentDB')")

    uv_lock_path = project_root / "uv.lock"
    if uv_lock_path.exists() and meta["uv_lock_version"] != meta["pyproject_version"]:
        errors.append(
            f"uv.lock filamentdb version={meta['uv_lock_version']!r} "
            f"(expected {meta['pyproject_version']!r})"
        )

    for required_file in ("filament_db.py", "filament_db_gui.py", "filamentdb_icon.svg"):
        if not (project_root / required_file).is_file():
            errors.append(f"required release asset missing: {required_file}")

    if errors:
        return CheckResult("version_metadata", False, "; ".join(errors))

    detail = (
        f"pyproject.toml={meta['pyproject_version']}, "
        f"uv.lock={meta['uv_lock_version'] or 'absent'}, "
        f"build_macos_app.py={meta['build_version']}, "
        f"GUI={meta['gui_visible_version']}"
    )
    return CheckResult("version_metadata", True, detail)


def _run_cli(
    project_root: Path,
    db_path: Path,
    isolated_dir: Path,
    *args: str,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["FILAMENTDB_PROJECT_DIR"] = str(isolated_dir)
    return subprocess.run(
        [sys.executable, str(project_root / "filament_db.py"), "--db", str(db_path), *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def _require_ok(result: subprocess.CompletedProcess[str], label: str) -> str:
    if result.returncode != 0:
        output = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"{label} failed (exit {result.returncode}): {output}")
    return result.stdout


def check_sample_data(project_root: Path = PROJECT_ROOT) -> CheckResult:
    """Validate starter sample definitions and seed/validate them in a temp TSV."""
    samples = filament_db.SAMPLE_FILAMENTS
    if not samples:
        return CheckResult("sample_data", False, "SAMPLE_FILAMENTS is empty")

    for index, item in enumerate(samples, start=1):
        brand = str(item.get("brand", "")).strip()
        filament_type = str(item.get("type", "")).strip()
        name = str(item.get("name", "")).strip()
        if not brand or not filament_type or not name:
            return CheckResult("sample_data", False, f"Sample #{index} has empty brand/type/name")
        if not filament_db.is_known_filament_type(filament_type):
            return CheckResult(
                "sample_data",
                False,
                f"Sample #{index} type {filament_type!r} is not a recognized material family",
            )
        try:
            ensure_hex_color(str(item.get("color", "")))
            normalize_td(item.get("td"))
        except ValueError as exc:
            return CheckResult("sample_data", False, f"Sample #{index} invalid: {exc}")
        if item.get("source") != "sample":
            return CheckResult("sample_data", False, f"Sample #{index} source={item.get('source')!r} != 'sample'")

    with tempfile.TemporaryDirectory(prefix="filamentdb-sample-smoke-") as tmp_str:
        tmp_dir = Path(tmp_str)
        sample_db = tmp_dir / "samples.tsv"
        try:
            _require_ok(_run_cli(project_root, sample_db, tmp_dir, "init"), "init")
            _require_ok(_run_cli(project_root, sample_db, tmp_dir, "seed-samples", "--replace"), "seed-samples")
            _require_ok(_run_cli(project_root, sample_db, tmp_dir, "validate"), "validate")
            records, header = load_tsv_records(sample_db)
        except Exception as exc:
            return CheckResult("sample_data", False, str(exc))

        if header != FIELDNAMES:
            return CheckResult("sample_data", False, f"Unexpected header: {header}")
        if len(records) != len(samples):
            return CheckResult(
                "sample_data",
                False,
                f"Expected {len(samples)} seeded records, found {len(records)}",
            )
        if not all(rec["available"] is True and rec["source"] == "sample" for rec in records):
            return CheckResult("sample_data", False, "Seeded rows did not preserve available=True and source='sample'")

    return CheckResult(
        "sample_data",
        True,
        f"{len(samples)} starter sample rows validated and seeded cleanly",
    )


def check_cli_basics(project_root: Path = PROJECT_ROOT) -> CheckResult:
    """Exercise non-hardware CLI CRUD, export, and backup/restore on an isolated copy."""
    real_tsv = project_root / "data" / "filaments.tsv"
    with tempfile.TemporaryDirectory(prefix="filamentdb-cli-smoke-") as tmp_str:
        tmp_dir = Path(tmp_str)
        work_tsv = tmp_dir / "filaments_copy.tsv"
        export_path = tmp_dir / "export.csv"
        try:
            if real_tsv.is_file():
                shutil.copy2(real_tsv, work_tsv)
                initial_records, _ = load_tsv_records(work_tsv)
                copied_note = f"copied {len(initial_records)}-row library"
                _require_ok(_run_cli(project_root, work_tsv, tmp_dir, "validate"), "validate copy")
            else:
                copied_note = "initialized empty library"
                _require_ok(_run_cli(project_root, work_tsv, tmp_dir, "init"), "init")

            add_out = _require_ok(
                _run_cli(
                    project_root,
                    work_tsv,
                    tmp_dir,
                    "add",
                    "--brand",
                    "SmokeBrand",
                    "--type",
                    "PLA Matte",
                    "--name",
                    "Release Smoke Cyan",
                    "--color",
                    "#12ABCD",
                    "--td",
                    "3.45",
                    "--source",
                    "smoke",
                    "--notes",
                    "Isolated release smoke row",
                ),
                "add",
            )
            id_match = re.search(r"Added filament #(\d+)", add_out)
            if not id_match:
                raise RuntimeError(f"Could not parse added filament id from: {add_out!r}")
            added_id = id_match.group(1)

            list_out = _require_ok(_run_cli(project_root, work_tsv, tmp_dir, "list", "--limit", "500"), "list")
            if "Release Smoke Cyan" not in list_out:
                raise RuntimeError("Added filament missing from list output")

            search_out = _require_ok(
                _run_cli(project_root, work_tsv, tmp_dir, "search", "Release Smoke Cyan"),
                "search",
            )
            if "Release Smoke Cyan" not in search_out:
                raise RuntimeError("Added filament missing from search output")

            show_out = _require_ok(_run_cli(project_root, work_tsv, tmp_dir, "show", added_id), "show")
            for expected_line in ("color: #12ABCD", "td: 3.45", "available: True"):
                if expected_line not in show_out:
                    raise RuntimeError(f"Expected {expected_line!r} in show output")

            _require_ok(_run_cli(project_root, work_tsv, tmp_dir, "mark-unavailable", added_id), "mark-unavailable")
            show_out_unavail = _require_ok(_run_cli(project_root, work_tsv, tmp_dir, "show", added_id), "show unavailable")
            if "available: False" not in show_out_unavail:
                raise RuntimeError("mark-unavailable did not persist available: False")

            _require_ok(_run_cli(project_root, work_tsv, tmp_dir, "mark-available", added_id), "mark-available")
            _require_ok(_run_cli(project_root, work_tsv, tmp_dir, "export-csv", str(export_path)), "export-csv")
            with export_path.open("r", newline="", encoding="utf-8") as handle:
                exported_rows = list(csv.reader(handle))
            if not exported_rows or exported_rows[0][0:5] != ["id", "brand", "type", "name", "available"]:
                raise RuntimeError("Exported CSV header is invalid")
            if not any("Release Smoke Cyan" in row for row in exported_rows[1:]):
                raise RuntimeError("Added filament missing from exported CSV")

            _require_ok(_run_cli(project_root, work_tsv, tmp_dir, "delete", added_id), "delete")
            backups_out = _require_ok(_run_cli(project_root, work_tsv, tmp_dir, "backups"), "backups")
            if ".delete.bak.tsv" not in backups_out:
                raise RuntimeError("Expected pre-delete recovery backup in backups output")

            _require_ok(_run_cli(project_root, work_tsv, tmp_dir, "restore", "--latest"), "restore --latest")
            restored_show = _require_ok(_run_cli(project_root, work_tsv, tmp_dir, "show", added_id), "show restored")
            if "Release Smoke Cyan" not in restored_show:
                raise RuntimeError("restore --latest did not recover deleted filament")

            _require_ok(_run_cli(project_root, work_tsv, tmp_dir, "validate"), "final validate")
        except Exception as exc:
            return CheckResult("cli_basics", False, str(exc))

    return CheckResult(
        "cli_basics",
        True,
        f"{copied_note}; verified validate/add/list/search/show/availability/export-csv/delete/backups/restore",
    )


def check_gui_smoke(project_root: Path = PROJECT_ROOT) -> CheckResult:
    """Invoke the non-interactive offscreen PySide6 GUI smoke suite via pytest."""
    gui_test_path = project_root / "tests" / "test_gui_smoke.py"
    if not gui_test_path.is_file():
        return CheckResult("gui_smoke", False, f"GUI smoke test file not found: {gui_test_path}")

    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", str(gui_test_path)],
        cwd=str(project_root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    combined = "\n".join(part for part in (result.stdout.strip(), result.stderr.strip()) if part)
    summary_lines = [line.strip() for line in combined.splitlines() if line.strip()]
    summary = summary_lines[-1] if summary_lines else f"exit code {result.returncode}"
    if result.returncode != 0:
        return CheckResult("gui_smoke", False, combined or summary)
    return CheckResult("gui_smoke", True, f"{summary} (QT_QPA_PLATFORM=offscreen)")


def run_all_checks(project_root: Path = PROJECT_ROOT, *, include_gui: bool = True) -> list[CheckResult]:
    """Run all deterministic release smoke checks and return ordered results."""
    results = [
        check_version_metadata(project_root),
        check_sample_data(project_root),
        check_cli_basics(project_root),
    ]
    if include_gui:
        results.append(check_gui_smoke(project_root))
    return results


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run deterministic, isolated FilamentDB release smoke checks."
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print structured JSON output instead of human-readable lines.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    results = run_all_checks(PROJECT_ROOT, include_gui=True)
    passed_count = sum(1 for item in results if item.passed)
    all_passed = passed_count == len(results)

    if args.json:
        payload = {
            "ok": all_passed,
            "passed": passed_count,
            "total": len(results),
            "checks": [asdict(item) for item in results],
        }
        print(json.dumps(payload, indent=2))
    else:
        print("FilamentDB Release Smoke")
        for item in results:
            status = "PASS" if item.passed else "FAIL"
            print(f"[{status}] {item.name}: {item.detail}")
        print(f"Summary: {passed_count}/{len(results)} checks passed.")

    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
