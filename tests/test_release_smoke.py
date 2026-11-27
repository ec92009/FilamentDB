"""Tests for the deterministic FilamentDB release smoke script."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import release_smoke


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_expected_visible_version_mapping() -> None:
    assert release_smoke.expected_visible_version("0.43.1") == "v43.1"
    assert release_smoke.expected_visible_version("0.100.0") == "v100.0"
    assert release_smoke.expected_visible_version("1.2.3") == "v1.2.3"
    with pytest.raises(ValueError, match="Unsupported package version format"):
        release_smoke.expected_visible_version("v43.1")


def test_check_version_metadata_passes_for_repo() -> None:
    result = release_smoke.check_version_metadata(PROJECT_ROOT)
    assert result.passed is True, result.detail
    assert "pyproject.toml=" in result.detail
    assert "GUI=v" in result.detail


def test_check_version_metadata_detects_mismatches(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "filamentdb"\nversion = "0.99.2"\n',
        encoding="utf-8",
    )
    (tmp_path / "filament_db.py").write_text("# stub\n", encoding="utf-8")
    (tmp_path / "filament_db_gui.py").write_text('VISIBLE_VERSION = "v99.1"\n', encoding="utf-8")
    (tmp_path / "build_macos_app.py").write_text(
        'APP_NAME = "filamentDB"\nVERSION = "0.99.0"\n',
        encoding="utf-8",
    )
    (tmp_path / "uv.lock").write_text(
        '[[package]]\nname = "filamentdb"\nversion = "0.98.0"\n',
        encoding="utf-8",
    )
    (tmp_path / "filamentdb_icon.svg").write_text("<svg/>\n", encoding="utf-8")

    result = release_smoke.check_version_metadata(tmp_path)
    assert result.passed is False
    assert "filament_db_gui.py VISIBLE_VERSION='v99.1'" in result.detail
    assert "build_macos_app.py VERSION='0.99.0'" in result.detail
    assert "uv.lock filamentdb version='0.98.0'" in result.detail


def test_release_smoke_cli_passes_and_leaves_real_tsv_untouched() -> None:
    real_tsv = PROJECT_ROOT / "data" / "filaments.tsv"
    before_hash = _sha256(real_tsv) if real_tsv.exists() else None

    proc = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "release_smoke.py")],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "[PASS] version_metadata:" in proc.stdout
    assert "[PASS] sample_data:" in proc.stdout
    assert "[PASS] cli_basics:" in proc.stdout
    assert "[PASS] gui_smoke:" in proc.stdout
    assert "Summary: 4/4 checks passed." in proc.stdout

    json_proc = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "release_smoke.py"), "--json"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert json_proc.returncode == 0, json_proc.stdout + json_proc.stderr
    payload = json.loads(json_proc.stdout)
    assert payload["ok"] is True
    assert payload["passed"] == 4
    assert payload["total"] == 4
    assert [check["name"] for check in payload["checks"]] == [
        "version_metadata",
        "sample_data",
        "cli_basics",
        "gui_smoke",
    ]
    assert all(check["passed"] is True for check in payload["checks"])

    if before_hash is not None:
        assert _sha256(real_tsv) == before_hash
