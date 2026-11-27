"""Lightweight, non-interactive offscreen PySide6 GUI smoke tests for FilamentDB."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from PySide6.QtWidgets import QLabel, QMessageBox

import filament_db
import filament_db_gui
from filament_db import add_filament, connect, list_backups, load_tsv_records
from scripts.release_smoke import expected_visible_version, read_version_metadata
from td1_adapter import Td1CaptureAdapter


@contextmanager
def _open_window(qapp, db_path: Path) -> Iterator[filament_db_gui.FilamentDbWindow]:
    """Create and show a FilamentDbWindow against an isolated TSV, closing cleanly."""
    window = filament_db_gui.FilamentDbWindow(db_path=db_path)
    try:
        window.show()
        qapp.processEvents()
        yield window
    finally:
        window.close()
        qapp.processEvents()


def _seed_isolated_tsv(db_path: Path) -> list[int]:
    """Populate a temporary TSV file with deterministic sample records."""
    store = connect(db_path)
    id1 = add_filament(
        store,
        brand="SUNLU",
        filament_type="PLA Matte",
        name="Matte Black",
        available=True,
        color="#111111",
        td=0.45,
        source="td1",
        notes="Primary matte black",
    )
    id2 = add_filament(
        store,
        brand="eSUN",
        filament_type="PETG",
        name="Clear Blue",
        available=False,
        color="#2255AA",
        td=11.2,
        source="manual",
        notes="Empty spool",
    )
    id3 = add_filament(
        store,
        brand="OVERTURE",
        filament_type="TPU 95A",
        name="Flex White",
        available=True,
        color="#F5F5F5",
        td=None,
        source="sample",
        notes="",
    )
    return [id1, id2, id3]


def _patch_unknown_type_dialog_exec(
    monkeypatch: pytest.MonkeyPatch,
    *,
    click_button_text: str | None,
) -> list[dict[str, object]]:
    """Patch QMessageBox.exec non-blockingly and record dialog properties."""
    calls: list[dict[str, object]] = []

    def fake_exec(self: QMessageBox) -> int:
        buttons = list(self.buttons())
        default_btn = self.defaultButton()
        calls.append(
            {
                "title": self.windowTitle(),
                "text": self.text(),
                "informative_text": self.informativeText(),
                "button_texts": [btn.text() for btn in buttons],
                "default_button_text": default_btn.text() if default_btn is not None else None,
            }
        )
        if click_button_text is not None:
            for btn in buttons:
                if btn.text() == click_button_text:
                    btn.click()
                    break
        return 0

    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    return calls


def test_window_startup_and_table_population_from_isolated_tsv(qapp, tmp_path: Path) -> None:
    db_path = tmp_path / "filaments.tsv"
    _seed_isolated_tsv(db_path)

    with _open_window(qapp, db_path) as window:
        assert qapp.platformName() == "offscreen"
        assert window.db_path == db_path
        assert window.db_path != filament_db.DEFAULT_DB_PATH
        assert window.isVisible() is True
        assert window.windowTitle() == "filamentDB"
        assert str(db_path) in window.statusBar().currentMessage()

        headers = [window.table.horizontalHeaderItem(col).text() for col in range(window.table.columnCount())]
        assert headers == ["ID", "Brand", "Type", "Name", "Status", "Color", "HEX", "TD", "Source"]
        assert window.table.rowCount() == 3

        rows_by_id: dict[int, list[str]] = {}
        for row_idx in range(window.table.rowCount()):
            row_id = int(window.table.item(row_idx, 0).text())
            rows_by_id[row_id] = [window.table.item(row_idx, col).text() for col in range(window.table.columnCount())]
            swatch = window.table.cellWidget(row_idx, window.COLOR_SWATCH_COLUMN)
            assert isinstance(swatch, filament_db_gui.ClickableColorSwatch)

        assert rows_by_id[1] == ["1", "SUNLU", "PLA Matte", "Matte Black", "Available", "", "#111111", "0.45", "td1"]
        assert rows_by_id[2] == ["2", "eSUN", "PETG", "Clear Blue", "Out", "", "#2255AA", "11.20", "manual"]
        assert rows_by_id[3] == ["3", "OVERTURE", "TPU 95A", "Flex White", "Available", "", "#F5F5F5", "", "sample"]

        brand_items = [window.brand_combo.itemText(i) for i in range(window.brand_combo.count())]
        assert brand_items == ["OVERTURE", "SUNLU", "eSUN"]
        assert window.save_changes_button.isEnabled() is False
        assert window.save_color_button.isEnabled() is False

        # Live search narrows table rows and clearing restores all rows.
        window.search_edit.setText("Clear Blue")
        assert window.table.rowCount() == 1
        assert window.table.item(0, 3).text() == "Clear Blue"
        window.search_edit.setText("")
        assert window.table.rowCount() == 3


def test_version_badge_visible_and_aligned_with_repo_version(qapp, tmp_path: Path) -> None:
    db_path = tmp_path / "version_check.tsv"
    meta = read_version_metadata()
    expected_badge = expected_visible_version(meta["pyproject_version"])

    with _open_window(qapp, db_path) as window:
        badge = window.findChild(QLabel, "versionBadge")
        assert badge is not None
        assert badge is window.version_badge
        assert badge.isVisible() is True
        assert badge.width() > 0
        assert badge.height() > 0
        assert badge.text() == filament_db_gui.VISIBLE_VERSION
        assert badge.text() == expected_badge
        assert meta["build_version"] == meta["pyproject_version"]
        assert meta["uv_lock_version"] == meta["pyproject_version"]


def test_edit_and_save_behavior_persists_cleanly(qapp, tmp_path: Path) -> None:
    db_path = tmp_path / "edit_save.tsv"
    id1, id2, _ = _seed_isolated_tsv(db_path)

    with _open_window(qapp, db_path) as window:
        row_idx = window._find_row_by_id(id1)
        assert row_idx is not None
        window.on_table_cell_double_clicked(row_idx, 1)

        assert window.current_edit_record_id == id1
        assert window.brand_combo.currentText() == "SUNLU"
        assert window.type_combo.currentText() == "PLA Matte"
        assert window.name_combo.currentText() == "Matte Black"
        assert window.notes_input.text() == "Primary matte black"
        assert window.available_checkbox.isChecked() is True
        assert window.save_changes_button.isEnabled() is True
        assert window.save_color_button.isEnabled() is True

        # Edit metadata fields and persist.
        window.brand_combo.setCurrentText("Bambu Lab")
        window.type_combo.setCurrentText("PLA Basic")
        window.name_combo.setCurrentText("Charcoal Matte")
        window.notes_input.setText("Verified in offscreen GUI test")
        window.available_checkbox.setChecked(False)
        window.save_changes()

        assert f"Saved as #{id1}" in window.saved_value.text()
        assert f"Updated filament #{id1}." in window.scan_status.text()
        assert len(list_backups(db_path)) >= 1
        assert "Last backup:" in window.statusBar().currentMessage()

        # Edit manual HEX color and persist normalized uppercase form.
        window.hex_input.setText("33aa55")
        window.save_manual_color()
        assert window.hex_input.text() == "#33AA55"

    # Reload directly from disk and in a fresh window to confirm clean persistence.
    records, _ = load_tsv_records(db_path)
    by_id = {int(rec["id"]): rec for rec in records}
    assert by_id[id1]["brand"] == "Bambu Lab"
    assert by_id[id1]["filament_type"] == "PLA Basic"
    assert by_id[id1]["name"] == "Charcoal Matte"
    assert by_id[id1]["notes"] == "Verified in offscreen GUI test"
    assert by_id[id1]["available"] is False
    assert by_id[id1]["color"] == "#33AA55"
    assert by_id[id2]["name"] == "Clear Blue"

    with _open_window(qapp, db_path) as reopened:
        reopened_row = reopened._find_row_by_id(id1)
        assert reopened_row is not None
        assert reopened.table.item(reopened_row, 1).text() == "Bambu Lab"
        assert reopened.table.item(reopened_row, 4).text() == "Out"
        assert reopened.table.item(reopened_row, 6).text() == "#33AA55"


def test_unknown_material_warning_dialog_outcomes(
    qapp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "warning_dialog.tsv"

    with _open_window(qapp, db_path) as window:
        modify_calls = _patch_unknown_type_dialog_exec(monkeypatch, click_button_text="Modify")
        assert window._warn_unknown_filament_type("Mystery Polymer") is False
        assert len(modify_calls) == 1
        dialog_info = modify_calls[0]
        # Qt ignores QMessageBox window titles on macOS per platform HIG.
        assert dialog_info["title"] in ("", "Unknown filament type")
        assert "Mystery Polymer" in str(dialog_info["text"])
        assert "Save anyway" in str(dialog_info["informative_text"])
        for family in filament_db.KNOWN_FILAMENT_TYPES:
            assert family in str(dialog_info["text"])
        assert set(dialog_info["button_texts"]) == {"Modify", "Save Anyway"}
        assert dialog_info["default_button_text"] == "Modify"

        save_calls = _patch_unknown_type_dialog_exec(monkeypatch, click_button_text="Save Anyway")
        assert window._warn_unknown_filament_type("Mystery Polymer") is True
        assert len(save_calls) == 1

        dismiss_calls = _patch_unknown_type_dialog_exec(monkeypatch, click_button_text=None)
        assert window._warn_unknown_filament_type("Mystery Polymer") is False
        assert len(dismiss_calls) == 1


def test_save_changes_unknown_material_cancel_and_save_anyway(
    qapp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "unknown_type_save.tsv"
    id1, _, _ = _seed_isolated_tsv(db_path)

    with _open_window(qapp, db_path) as window:
        window.load_filament_into_form(id1)
        window.type_combo.setCurrentText("Nylon CF")
        before_bytes = db_path.read_bytes()
        backups_before = list_backups(db_path)

        # Cancel ("Modify") leaves disk and stored record untouched.
        cancel_calls = _patch_unknown_type_dialog_exec(monkeypatch, click_button_text="Modify")
        window.save_changes()
        assert len(cancel_calls) == 1
        assert db_path.read_bytes() == before_bytes
        assert list_backups(db_path) == backups_before
        assert filament_db.fetch_filament(window.connection, id1)["filament_type"] == "PLA Matte"

        # Proceed ("Save Anyway") persists the custom material family cleanly.
        proceed_calls = _patch_unknown_type_dialog_exec(monkeypatch, click_button_text="Save Anyway")
        window.save_changes()
        assert len(proceed_calls) == 1
        records, _ = load_tsv_records(db_path)
        updated = next(rec for rec in records if int(rec["id"]) == id1)
        assert updated["filament_type"] == "Nylon CF"
        assert len(list_backups(db_path)) == len(backups_before) + 1

        # Known material families save without triggering the warning dialog.
        def fail_if_dialog_shown(_self: QMessageBox) -> int:
            raise AssertionError("Unknown-type warning should not appear for a known material family")

        monkeypatch.setattr(QMessageBox, "exec", fail_if_dialog_shown)
        window.type_combo.setCurrentText("PETG-HF")
        window.save_changes()
        records_after, _ = load_tsv_records(db_path)
        assert next(rec for rec in records_after if int(rec["id"]) == id1)["filament_type"] == "PETG-HF"


def test_start_scan_unknown_material_cancel_and_proceed_without_hardware(
    qapp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "scan_warning.tsv"
    detect_calls: list[str] = []
    warnings: list[tuple[str, str]] = []

    def fake_detect() -> None:
        detect_calls.append("detect")
        return None

    monkeypatch.setattr("td1_adapter.detect_td1_device", fake_detect)
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda _parent, title, text: warnings.append((title, text)),
    )

    with _open_window(qapp, db_path) as window:
        window.brand_combo.setCurrentText("Prusament")
        window.type_combo.setCurrentText("Polycarbonate")
        window.name_combo.setCurrentText("Urban Grey")

        # Cancel stops before probing TD1 serial devices.
        cancel_calls = _patch_unknown_type_dialog_exec(monkeypatch, click_button_text="Modify")
        window.start_scan()
        assert len(cancel_calls) == 1
        assert detect_calls == []
        assert warnings == []
        assert window.scan_worker is None

        # Proceed checks for TD1 (mocked absent) and reports warning cleanly.
        proceed_calls = _patch_unknown_type_dialog_exec(monkeypatch, click_button_text="Save Anyway")
        window.start_scan()
        assert len(proceed_calls) == 1
        _complete_scan(qapp, window)
        assert detect_calls == ["detect"]
        assert [title for title, _message in warnings] == ["TD1 not found"]
        assert "/dev/cu.usbmodem*" in warnings[0][1]
        assert window.scan_button.isEnabled()


def test_availability_toggle_and_delete_cancel_vs_confirm(
    qapp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "table_actions.tsv"
    id1, _, _ = _seed_isolated_tsv(db_path)

    with _open_window(qapp, db_path) as window:
        row_idx = window._find_row_by_id(id1)
        assert row_idx is not None
        window.table.selectRow(row_idx)

        window.set_selected_availability(False)
        records, _ = load_tsv_records(db_path)
        assert next(rec for rec in records if int(rec["id"]) == id1)["available"] is False

        # Cancel delete preserves row and TSV bytes.
        before_delete_bytes = db_path.read_bytes()
        monkeypatch.setattr(QMessageBox, "question", lambda *_args, **_kwargs: QMessageBox.StandardButton.No)
        window.table.selectRow(window._find_row_by_id(id1))
        window.delete_selected_row()
        assert db_path.read_bytes() == before_delete_bytes
        assert window.table.rowCount() == 3

        # Confirm delete removes row, persists to disk, and writes a recovery backup.
        monkeypatch.setattr(QMessageBox, "question", lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes)
        window.table.selectRow(window._find_row_by_id(id1))
        window.delete_selected_row()
        assert window.table.rowCount() == 2
        remaining, _ = load_tsv_records(db_path)
        assert all(int(rec["id"]) != id1 for rec in remaining)
        assert ".delete.bak.tsv" in list_backups(db_path)[0].name


_TD1_FIXTURES = Path(__file__).parent / "fixtures" / "td1"


def _complete_scan(qapp, window):
    """Wait for the real worker to stop, then deliver its queued GUI completion."""
    worker = window.scan_worker
    assert worker is not None and worker.wait(3000)
    qapp.processEvents()
    assert window.scan_worker is None
    assert not window.scan_in_progress


def _scan_fixture(monkeypatch, filename):
    original_capture = Td1CaptureAdapter.capture
    monkeypatch.setattr(
        Td1CaptureAdapter, "capture",
        lambda adapter, timeout: original_capture(adapter, _TD1_FIXTURES / filename, timeout),
    )


@pytest.mark.parametrize(
    ("filename", "expected_title"),
    [
        ("unreadable_status_only.txt", "Unreadable TD1 output"),
        ("invalid_hex_color.txt", "Invalid TD1 measurement"),
    ],
)
def test_scan_errors_keep_the_current_record_and_restore_controls(qapp, tmp_path, monkeypatch, filename, expected_title):
    db_path = tmp_path / "library.tsv"
    first_id, *_ = _seed_isolated_tsv(db_path)
    original = db_path.read_bytes()
    warnings = []
    _scan_fixture(monkeypatch, filename)
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, title, text: warnings.append((title, text)))

    with _open_window(qapp, db_path) as window:
        window.load_filament_into_form(first_id)
        last_saved = window.saved_value.text()
        window.start_scan()
        assert not window.scan_button.isEnabled()
        assert not window.save_changes_button.isEnabled()
        assert not window.delete_button.isEnabled()
        assert window.search_edit.isEnabled()
        assert not window.close()
        window.start_scan()  # Direct calls are guarded, even with the button disabled.
        window.save_changes()
        window.set_selected_availability(False)
        _complete_scan(qapp, window)

        assert [title for title, _text in warnings] == [expected_title]
        assert expected_title in window.scan_status.text()
        assert window.saved_value.text() == last_saved
        assert window.current_edit_record_id == first_id
        assert window.scan_button.isEnabled()
        assert window.save_changes_button.isEnabled()
        assert window.save_color_button.isEnabled()
        assert db_path.read_bytes() == original


def test_scan_duplicate_can_be_declined_or_saved_after_explicit_confirmation(qapp, tmp_path, monkeypatch):
    db_path = tmp_path / "library.tsv"
    _scan_fixture(monkeypatch, "valid_csv_reading.txt")
    answers = iter([QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes])
    prompts = []

    def confirm(window, title, text, _buttons, default):
        assert not window.scan_button.isEnabled()
        assert default == QMessageBox.StandardButton.No
        prompts.append((title, text))
        return next(answers)

    monkeypatch.setattr(QMessageBox, "question", confirm)
    with _open_window(qapp, db_path) as window:
        window.brand_combo.setCurrentText("Test Maker")
        window.type_combo.setCurrentText("PLA")
        window.name_combo.setCurrentText("First Spool")
        window.start_scan()
        _complete_scan(qapp, window)
        assert window.saved_value.text() == "Saved as #1"
        original = db_path.read_bytes()

        window.name_combo.setCurrentText("Second Spool")
        window.start_scan()
        _complete_scan(qapp, window)
        assert window.saved_value.text() == "Saved as #1"
        assert window.scan_status.text().startswith("Duplicate TD1 measurement")
        assert db_path.read_bytes() == original

        window.start_scan()
        _complete_scan(qapp, window)
        assert window.saved_value.text() == "Saved as #2"
        records, _ = load_tsv_records(db_path)
        assert [row["name"] for row in records] == ["First Spool", "Second Spool"]
        assert all(row["td"] == 2.7 and row["color"] == "#6A696D" for row in records)
        assert all(title == "Duplicate TD1 measurement" and "#1" in text for title, text in prompts)
        assert len(prompts) == 2
