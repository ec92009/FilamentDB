"""Focused tests for FilamentDB TSV write-safety, backups, recovery, and validation."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

import filament_db
import tsv_safety
from filament_db import (
    FIELDNAMES,
    TsvValidationError,
    add_filament,
    backup_dir_for,
    connect,
    delete_filaments,
    delete_row,
    export_csv,
    fetch_filament,
    list_backups,
    load_tsv_records,
    restore_backup,
    seed_samples,
    set_filament_availability,
    update_filament,
    update_filament_color,
)


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _add_sample(store: filament_db.FilamentStore, *, name: str = "Coffee", color: str = "#6A696D", td: float | None = 2.7) -> int:
    return add_filament(
        store,
        brand="SUNLU",
        filament_type="PLA+ 2.0",
        name=name,
        available=True,
        color=color,
        td=td,
        source="td1",
        notes="Measured sample",
    )


def _leftover_tmp_files(directory: Path) -> list[Path]:
    return [entry for entry in directory.iterdir() if entry.name.endswith(".tmp")]


# ---------------------------------------------------------------------------
# 1. Atomic write behavior and temp cleanup on failure
# ---------------------------------------------------------------------------


def test_atomic_write_uses_same_dir_temp_fsync_and_replace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "filaments.tsv"
    events: list[str] = []
    real_fsync = os.fsync
    real_replace = os.replace

    def spy_fsync(fd: int) -> None:
        events.append("fsync")
        real_fsync(fd)

    replaced_targets: list[tuple[Path, Path]] = []

    def spy_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        src_path = Path(src)
        dst_path = Path(dst)
        assert src_path.parent == dst_path.parent
        assert src_path.name.endswith(".tmp")
        assert "fsync" in events
        events.append("replace")
        replaced_targets.append((src_path, dst_path))
        real_replace(src, dst)

    monkeypatch.setattr(tsv_safety.os, "fsync", spy_fsync)
    monkeypatch.setattr(tsv_safety.os, "replace", spy_replace)

    store = connect(target)
    _add_sample(store)

    assert "fsync" in events
    assert "replace" in events
    assert any(src.parent == tmp_path and dst == target for src, dst in replaced_targets)
    assert _leftover_tmp_files(tmp_path) == []
    assert _leftover_tmp_files(backup_dir_for(target)) == []
    assert target.exists()


def test_atomic_write_cleans_up_temp_and_preserves_file_on_write_error(tmp_path: Path) -> None:
    target = tmp_path / "filaments.tsv"
    original_bytes = b"id\tbrand\tfilament_type\tname\tavailable\tcolor\ttd\tsource\tnotes\tcreated_at\tupdated_at\n"
    target.write_bytes(original_bytes)

    def failing_writer(handle) -> None:
        handle.write("partial-corrupt-data")
        raise OSError("simulated disk full")

    with pytest.raises(OSError, match="simulated disk full"):
        tsv_safety.atomic_write_file(target, failing_writer)

    assert target.read_bytes() == original_bytes
    assert _leftover_tmp_files(tmp_path) == []


def test_atomic_write_cleans_up_temp_and_preserves_file_on_fsync_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "filaments.tsv"
    store = connect(target)
    _add_sample(store, name="Original")
    before_bytes = target.read_bytes()

    def failing_fsync(_fd: int) -> None:
        raise OSError("simulated fsync failure")

    monkeypatch.setattr(tsv_safety.os, "fsync", failing_fsync)

    with pytest.raises(OSError, match="simulated fsync failure"):
        _add_sample(store, name="Unsaved")

    assert target.read_bytes() == before_bytes
    assert _leftover_tmp_files(tmp_path) == []
    assert len(store.records) == 1
    assert store.records[0]["name"] == "Original"


def test_atomic_write_cleans_up_temp_and_preserves_file_on_replace_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "filaments.tsv"
    store = connect(target)
    rec_id = _add_sample(store, name="Intact")
    before_bytes = target.read_bytes()
    real_replace = os.replace

    def fail_on_target_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        if Path(dst) == target:
            raise OSError("simulated replace failure")
        real_replace(src, dst)

    monkeypatch.setattr(tsv_safety.os, "replace", fail_on_target_replace)

    with pytest.raises(OSError, match="simulated replace failure"):
        delete_row(store, rec_id)

    assert target.read_bytes() == before_bytes
    assert _leftover_tmp_files(tmp_path) == []
    assert fetch_filament(store, rec_id) is not None


def test_export_csv_is_atomic_and_cleans_up_temp_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "filaments.tsv"
    csv_path = tmp_path / "export.csv"
    store = connect(db_path)
    _add_sample(store)
    csv_path.write_text("previous-export\n", encoding="utf-8")

    def failing_replace(_src, _dst) -> None:
        raise OSError("export replace failed")

    monkeypatch.setattr(tsv_safety.os, "replace", failing_replace)

    with pytest.raises(OSError, match="export replace failed"):
        export_csv(store, csv_path)

    assert csv_path.read_text(encoding="utf-8") == "previous-export\n"
    assert _leftover_tmp_files(tmp_path) == []


# ---------------------------------------------------------------------------
# 2. Timestamped backup creation, bounded retention, and recovery
# ---------------------------------------------------------------------------


def test_mutations_create_timestamped_backups_with_clear_reasons(tmp_path: Path) -> None:
    db_path = tmp_path / "filaments.tsv"
    store = connect(db_path)
    # Initial file creation should not produce an empty backup.
    assert list_backups(db_path) == []

    id1 = _add_sample(store, name="First", color="#112233")
    id2 = _add_sample(store, name="Second", color="#445566")
    id3 = _add_sample(store, name="Third", color="#778899")
    pre_bulk_avail_bytes = db_path.read_bytes()

    assert set_filament_availability(store, [id1, id2], available=False) == 2
    backups_after_avail = list_backups(db_path)
    assert ".bulk-availability.bak.tsv" in backups_after_avail[0].name
    assert backups_after_avail[0].read_bytes() == pre_bulk_avail_bytes

    pre_bulk_delete_bytes = db_path.read_bytes()
    assert delete_filaments(store, [id1, id2]) == 2
    backups_after_delete = list_backups(db_path)
    assert ".bulk-delete.bak.tsv" in backups_after_delete[0].name
    assert backups_after_delete[0].read_bytes() == pre_bulk_delete_bytes

    pre_seed_replace_bytes = db_path.read_bytes()
    count_before = len(list_backups(db_path))
    inserted = seed_samples(store, replace=True)
    assert inserted == len(filament_db.SAMPLE_FILAMENTS)
    backups_after_seed = list_backups(db_path)
    # seed_samples(--replace) saves once atomically and produces exactly one recovery backup.
    assert len(backups_after_seed) == count_before + 1
    assert ".seed-replace.bak.tsv" in backups_after_seed[0].name
    assert backups_after_seed[0].read_bytes() == pre_seed_replace_bytes

    # Explicit import / merge save reasons also create backups cleanly.
    store.save(reason="import")
    assert ".import.bak.tsv" in list_backups(db_path)[0].name
    store.save(reason="merge")
    assert ".merge.bak.tsv" in list_backups(db_path)[0].name
    assert backup_dir_for(db_path) == tmp_path / "backups"
    assert id3 == 3


def test_schema_migration_backs_up_legacy_tsv_before_rewriting(tmp_path: Path) -> None:
    db_path = tmp_path / "filaments.tsv"
    legacy_content = (
        "id\tbrand\tfilament_type\tname\tcolor\ttd\tsource\tnotes\tcreated_at\tupdated_at\n"
        "5\tSUNLU\tPLA Matte\tBlack\t#111111\t0.50\ttd1\tlegacy row\t2026-03-01T00:00:00+00:00\t2026-03-01T00:00:00+00:00\n"
    )
    db_path.write_text(legacy_content, encoding="utf-8")

    store = connect(db_path)
    assert len(store.records) == 1
    assert store.records[0]["available"] is True

    backups = list_backups(db_path)
    assert len(backups) == 1
    assert ".migration.bak.tsv" in backups[0].name
    assert backups[0].read_text(encoding="utf-8") == legacy_content

    records, header = load_tsv_records(db_path)
    assert header == FIELDNAMES
    assert len(records) == 1
    assert records[0]["id"] == 5


def test_legacy_sqlite_import_backs_up_existing_tsv(tmp_path: Path) -> None:
    db_path = tmp_path / "filaments.tsv"
    sqlite_path = tmp_path / "filaments.db"
    initial_header = "\t".join(FIELDNAMES) + "\n"
    db_path.write_text(initial_header, encoding="utf-8")

    conn = sqlite3.connect(str(sqlite_path))
    try:
        conn.execute(
            """
            CREATE TABLE filaments (
                id INTEGER PRIMARY KEY,
                brand TEXT,
                filament_type TEXT,
                name TEXT,
                color TEXT,
                td REAL,
                source TEXT,
                notes TEXT,
                created_at TEXT,
                updated_at TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO filaments VALUES
            (9, 'eSUN', 'PLA Basic', 'Orange', '#FF583C', 4.9, 'td1', 'from sqlite', '2026-03-01', '2026-03-01')
            """
        )
        conn.commit()
    finally:
        conn.close()

    store = connect(db_path)
    assert len(store.records) == 1
    assert store.records[0]["id"] == 9
    backups = list_backups(db_path)
    assert len(backups) == 1
    assert ".legacy-import.bak.tsv" in backups[0].name
    assert backups[0].read_text(encoding="utf-8") == initial_header


def test_backup_retention_prunes_oldest_and_ignores_unrelated_files(tmp_path: Path) -> None:
    db_path = tmp_path / "filaments.tsv"
    bdir = backup_dir_for(db_path)
    bdir.mkdir(parents=True, exist_ok=True)
    unrelated = bdir / "README.txt"
    unrelated.write_text("keep me", encoding="utf-8")

    store = connect(db_path, max_backups=3)
    for idx in range(6):
        _add_sample(store, name=f"Filament {idx}")

    backups = list_backups(db_path)
    assert len(backups) == 3
    assert unrelated.exists()
    # Most recent backup should contain 5 records (state right before adding the 6th).
    newest_records, _ = load_tsv_records(backups[0])
    assert len(newest_records) == 5


def test_restore_backup_recovers_corrupted_file_and_rejects_corrupt_backup(tmp_path: Path) -> None:
    db_path = tmp_path / "filaments.tsv"
    store = connect(db_path)
    _add_sample(store, name="Good One", color="#AA1122")
    _add_sample(store, name="Good Two", color="#22BB33")
    good_backup = list_backups(db_path)[0]  # contains "Good One"

    # Corrupt the active file on disk.
    corrupt_bytes = b"id\tbrand\tfilament_type\tname\tavailable\tcolor\nnotanint\tSUNLU\tPLA\tBad\t1\t#ZZZZZZ\n"
    db_path.write_bytes(corrupt_bytes)

    restored, pre_restore = restore_backup(good_backup, db_path)
    assert len(restored) == 1
    assert restored[0]["name"] == "Good One"
    assert pre_restore is not None
    assert ".pre-restore.bak.tsv" in pre_restore.name
    assert pre_restore.read_bytes() == corrupt_bytes

    # A corrupted backup must never overwrite the valid active file.
    bad_backup = tmp_path / "bad.bak.tsv"
    bad_backup.write_bytes(corrupt_bytes)
    valid_bytes = db_path.read_bytes()
    with pytest.raises(TsvValidationError) as exc_info:
        restore_backup(bad_backup, db_path)
    assert "Row 2" in str(exc_info.value)
    assert db_path.read_bytes() == valid_bytes


# ---------------------------------------------------------------------------
# 3. Validation error reporting with exact row numbers & field names
# ---------------------------------------------------------------------------


def test_load_reports_exact_rows_and_fields_without_dropping_or_overwriting(tmp_path: Path) -> None:
    db_path = tmp_path / "filaments.tsv"
    malformed = "\n".join(
        [
            "\t".join(FIELDNAMES),
            # Row 2: invalid hex color
            "1\tSUNLU\tPLA\tAlpha\t1\tnot-a-hex\t2.50\ttd1\t\t2026-04-01\t2026-04-01",
            # Row 3: empty brand + negative TD
            "2\t\tPLA\tBeta\t1\t#112233\t-1.5\ttd1\t\t2026-04-01\t2026-04-01",
            # Row 4: invalid availability
            "3\tSUNLU\tPLA\tGamma\tmaybe\t#112233\t1.0\ttd1\t\t2026-04-01\t2026-04-01",
            # Row 5: duplicate id=1 + non-numeric TD
            "1\tSUNLU\tPLA\tDelta\t1\t#112233\tabc\ttd1\t\t2026-04-01\t2026-04-01",
            # Row 6: truncated row (missing notes, created_at, updated_at)
            "6\tSUNLU\tPLA\tShort\t1\t#112233\t1.0\ttd1",
            # Row 7: extra column
            "7\tSUNLU\tPLA\tWide\t1\t#112233\t1.0\ttd1\tnotes\t2026-04-01\t2026-04-01\textra",
            # Row 8: blank line
            "",
        ]
    ) + "\n"
    db_path.write_text(malformed, encoding="utf-8")

    with pytest.raises(TsvValidationError) as exc_info:
        connect(db_path)

    err = exc_info.value
    by_row_field = {(issue.row_number, issue.field) for issue in err.issues}
    assert (2, "color") in by_row_field
    assert (3, "brand") in by_row_field
    assert (3, "td") in by_row_field
    assert (4, "available") in by_row_field
    assert (5, "id") in by_row_field
    assert (5, "td") in by_row_field
    assert any(issue.row_number == 6 and "notes" in issue.field for issue in err.issues)
    assert (7, "columns") in by_row_field
    assert (8, "row") in by_row_field

    # File on disk must remain untouched (no silent row drop or overwrite).
    assert db_path.read_text(encoding="utf-8") == malformed
    assert list_backups(db_path) == []


def test_load_rejects_malformed_headers_with_row_1_details(tmp_path: Path) -> None:
    db_path = tmp_path / "bad_header.tsv"
    # Comma-separated instead of tab-separated.
    db_path.write_text("id,brand,filament_type,name,color\n1,SUNLU,PLA,Red,#FF0000\n", encoding="utf-8")

    with pytest.raises(TsvValidationError) as exc_info:
        load_tsv_records(db_path)

    assert all(issue.row_number == 1 for issue in exc_info.value.issues)
    assert "missing required header column" in str(exc_info.value)


def test_load_rejects_invalid_utf8_and_non_finite_or_boolean_values(tmp_path: Path) -> None:
    bad_utf8 = tmp_path / "bad_utf8.tsv"
    bad_utf8.write_bytes(b"\xff\xfe\x00\x00")
    with pytest.raises(TsvValidationError) as utf8_exc:
        load_tsv_records(bad_utf8)
    assert any(issue.row_number == 1 and issue.field == "encoding" for issue in utf8_exc.value.issues)

    with pytest.raises(TsvValidationError) as rec_exc:
        tsv_safety.validate_records(
            [
                {
                    "id": True,
                    "brand": "SUNLU",
                    "filament_type": "PLA",
                    "name": "BadID",
                    "available": True,
                    "color": "#112233",
                    "td": float("inf"),
                    "unexpected_col": "nope",
                }
            ]
        )
    by_row_field = {(issue.row_number, issue.field) for issue in rec_exc.value.issues}
    assert (2, "id") in by_row_field
    assert (2, "td") in by_row_field
    assert (2, "unexpected_col") in by_row_field


def test_save_validation_preserves_valid_file_and_creates_no_backup_or_temp(tmp_path: Path) -> None:
    db_path = tmp_path / "filaments.tsv"
    store = connect(db_path)
    rec_id = _add_sample(store, name="Valid Row", color="#ABCDEF")
    valid_bytes = db_path.read_bytes()
    backups_before = list_backups(db_path)

    with pytest.raises(TsvValidationError) as exc_info:
        add_filament(
            store,
            brand="",
            filament_type="PLA",
            name="Bad Row",
            available=True,
            color="not-hex",
            td=float("nan"),
            source="manual",
            notes="has\ttab",
        )

    fields = {issue.field for issue in exc_info.value.issues}
    assert {"brand", "color", "td", "notes"}.issubset(fields)
    assert all(issue.row_number == 3 for issue in exc_info.value.issues)
    assert db_path.read_bytes() == valid_bytes
    assert list_backups(db_path) == backups_before
    assert _leftover_tmp_files(tmp_path) == []
    assert len(store.records) == 1

    # Invalid update also preserves valid file and in-memory record.
    with pytest.raises(TsvValidationError) as edit_exc:
        update_filament(
            store,
            record_id=rec_id,
            brand="SUNLU",
            filament_type="",
            name="Valid Row",
            notes="",
            available=True,
        )
    assert any(issue.row_number == 2 and issue.field == "filament_type" for issue in edit_exc.value.issues)
    assert db_path.read_bytes() == valid_bytes
    assert fetch_filament(store, rec_id)["filament_type"] == "PLA+ 2.0"

    # Invalid color update also preserves valid file and in-memory record.
    with pytest.raises(TsvValidationError) as color_exc:
        update_filament_color(store, rec_id, "XYZ")
    assert any(issue.row_number == 2 and issue.field == "color" for issue in color_exc.value.issues)
    assert db_path.read_bytes() == valid_bytes
    assert fetch_filament(store, rec_id)["color"] == "#ABCDEF"


# ---------------------------------------------------------------------------
# 4. CLI round-trip safety and recovery workflow
# ---------------------------------------------------------------------------


def _run_cli(db_path: Path, *cli_args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "filament_db.py"), "--db", str(db_path), *cli_args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_round_trip_backup_and_restore_safety(tmp_path: Path) -> None:
    db_path = tmp_path / "cli_filaments.tsv"

    assert _run_cli(db_path, "init").returncode == 0
    assert _run_cli(
        db_path,
        "add",
        "--brand",
        "SUNLU",
        "--type",
        "PLA Matte",
        "--name",
        "Matte Black",
        "--color",
        "#111111",
        "--td",
        "0.4",
    ).returncode == 0
    assert _run_cli(
        db_path,
        "add",
        "--brand",
        "eSUN",
        "--type",
        "PETG",
        "--name",
        "Clear Blue",
        "--color",
        "#2255AA",
        "--td",
        "12.5",
    ).returncode == 0

    validate_ok = _run_cli(db_path, "validate")
    assert validate_ok.returncode == 0
    assert "2 filament record(s)" in validate_ok.stdout

    # Delete record #2, confirm it is gone, then restore from the automatic pre-delete backup.
    assert _run_cli(db_path, "delete", "2").returncode == 0
    list_after_delete = _run_cli(db_path, "list")
    assert list_after_delete.returncode == 0
    assert "Clear Blue" not in list_after_delete.stdout

    backups_res = _run_cli(db_path, "backups")
    assert backups_res.returncode == 0
    assert ".delete.bak.tsv" in backups_res.stdout

    restore_res = _run_cli(db_path, "restore", "--latest")
    assert restore_res.returncode == 0
    assert "Restored 2 filament record(s)" in restore_res.stdout

    list_after_restore = _run_cli(db_path, "list")
    assert list_after_restore.returncode == 0
    assert "Clear Blue" in list_after_restore.stdout
    assert "Matte Black" in list_after_restore.stdout


def test_cli_reports_validation_errors_and_recovers_corrupted_tsv(tmp_path: Path) -> None:
    db_path = tmp_path / "broken_cli.tsv"
    assert _run_cli(db_path, "init").returncode == 0
    assert _run_cli(
        db_path,
        "add",
        "--brand",
        "OVERTURE",
        "--type",
        "Rock PLA",
        "--name",
        "Rock White",
        "--color",
        "#E9DEDF",
        "--td",
        "2.1",
    ).returncode == 0
    # Create an additional write so a backup containing Rock White exists.
    assert _run_cli(db_path, "mark-unavailable", "1").returncode == 0

    # Corrupt the TSV on disk.
    corrupt_text = "\t".join(FIELDNAMES) + "\n1\tOVERTURE\tRock PLA\tRock White\t1\tBADHEX\t-4.0\tmanual\t\t2026-04-01\t2026-04-01\n"
    db_path.write_text(corrupt_text, encoding="utf-8")

    validate_bad = _run_cli(db_path, "validate")
    assert validate_bad.returncode == 1
    assert "Row 2, field 'color'" in validate_bad.stderr
    assert "Row 2, field 'td'" in validate_bad.stderr
    assert db_path.read_text(encoding="utf-8") == corrupt_text

    # Recovery commands work even when the active TSV fails validation.
    assert _run_cli(db_path, "backups").returncode == 0
    restore_res = _run_cli(db_path, "restore", "--latest")
    assert restore_res.returncode == 0
    assert _run_cli(db_path, "validate").returncode == 0


# ---------------------------------------------------------------------------
# 5. Headless GUI write-safety error handling smoke test
# ---------------------------------------------------------------------------


def test_gui_finish_scan_handles_write_failure_safely(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox
    import filament_db_gui

    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "gui_filaments.tsv"
    fixture_dir = Path(__file__).parent / "fixtures" / "td1"
    captures = iter([fixture_dir / "valid_csv_reading.txt", fixture_dir / "valid_display_reading.txt"])
    monkeypatch.setattr("td1_adapter.detect_td1_device", lambda: next(captures))
    window = filament_db_gui.FilamentDbWindow(db_path=db_path)

    def scan(name: str) -> None:
        window.brand_combo.setCurrentText("SUNLU")
        window.type_combo.setCurrentText("PLA")
        window.name_combo.setCurrentText(name)
        window.start_scan()
        assert window.scan_worker is not None and window.scan_worker.wait(3000)
        app.processEvents()

    try:
        scan("Coffee")
        assert len(window.connection.records) == 1
        before_bytes = db_path.read_bytes()

        critical_calls: list[tuple[str, str]] = []
        monkeypatch.setattr(
            QMessageBox,
            "critical",
            lambda _parent, title, text: critical_calls.append((title, text)),
        )

        def fail_replace(_src, _dst) -> None:
            raise OSError("disk read-only")

        monkeypatch.setattr(tsv_safety.os, "replace", fail_replace)
        scan("Red")

        assert window.scan_button.isEnabled() is True
        assert len(critical_calls) == 1
        assert "disk read-only" in critical_calls[0][1]
        assert db_path.read_bytes() == before_bytes
        assert len(window.connection.records) == 1
    finally:
        window.close()
        app.processEvents()
