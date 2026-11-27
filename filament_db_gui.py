#!/usr/bin/env python3

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QThread, Qt, Signal, Slot
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QColorDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QFrame,
    QStatusBar,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from filament_db import (
    DEFAULT_DB_PATH,
    KNOWN_FILAMENT_TYPES,
    RUNTIME_PROJECT_DIR,
    TsvValidationError,
    Td1ScanDetails,
    backup_dir_for,
    connect,
    delete_filaments,
    ensure_hex_color,
    fetch_filament,
    fetch_distinct_values,
    is_known_filament_type,
    list_filaments,
    save_td1_scan,
    set_filament_availability,
    update_filament,
    update_filament_color,
)

from td1_adapter import Td1CaptureAdapter, Td1CaptureError, Td1CaptureResult, Td1Status

VISIBLE_VERSION = "v331.0"
DEFAULT_TABLE_VISIBLE_ROWS = 10
DEFAULT_TABLE_ROW_HEIGHT = 26


class ScanWorker(QThread):
    """Capture independently of the GUI thread and hand back a structured outcome."""

    def __init__(self, details: Td1ScanDetails) -> None:
        super().__init__()
        self.details = details
        self.result: Td1CaptureResult | None = None
        self.error: Exception | None = None

    def run(self) -> None:
        try:
            self.result = Td1CaptureAdapter().capture(timeout=20.0)
        except Exception as exc:
            self.error = exc


class NumericTableWidgetItem(QTableWidgetItem):
    def __init__(self, numeric_value: float | int, text: str) -> None:
        super().__init__(text)
        self.numeric_value = numeric_value

    def __lt__(self, other: object) -> bool:
        if isinstance(other, NumericTableWidgetItem):
            return self.numeric_value < other.numeric_value
        return super().__lt__(other)


class ClickableColorSwatch(QFrame):
    clicked = Signal()

    def __init__(self, size: int = 28) -> None:
        super().__init__()
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.set_color("#CCCCCC")

    def set_color(self, value: str) -> None:
        color = QColor(value.strip())
        hex_value = color.name().upper() if color.isValid() else "#CCCCCC"
        self.setStyleSheet(
            f"border: 1px solid #888; border-radius: 4px; background: {hex_value};"
        )

    def mouseDoubleClickEvent(self, event) -> None:  # pragma: no cover - UI path
        self.clicked.emit()
        super().mouseDoubleClickEvent(event)


class FilamentTableWidget(QTableWidget):
    def wheelEvent(self, event) -> None:  # pragma: no cover - UI path
        # Let Qt/macOS handle native wheel semantics so natural scrolling works.
        super().wheelEvent(event)


class FilamentDbWindow(QMainWindow):
    COLOR_SWATCH_COLUMN = 5
    HEX_COLUMN = 6

    def __init__(self, db_path: Path | None = None) -> None:
        super().__init__()
        self.setWindowTitle("filamentDB")
        self.resize(980, 640)

        self.db_path = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
        self.connection = connect(self.db_path)
        self.scan_worker: ScanWorker | None = None
        self.scan_in_progress = False
        self.last_saved_record_id: int | None = None
        self.current_edit_record_id: int | None = None
        self.table_filter_text: str = ""
        self.app_icon_path = RUNTIME_PROJECT_DIR / "filamentdb_icon.svg"

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        root.addLayout(self._build_header_row(), 0)

        top_row = QHBoxLayout()
        top_row.setSpacing(10)
        root.addLayout(top_row, 0)

        top_row.addWidget(self._build_scan_panel(), 1)
        top_row.addWidget(self._build_details_panel(), 1)

        root.addWidget(self._build_table_panel(), 1)

        status = QStatusBar()
        status.showMessage(f"Library: {self.db_path}")
        self.setStatusBar(status)

        self.refresh_choices()
        self.refresh_table()
        self._apply_style()
        if self.app_icon_path.exists():
            self.setWindowIcon(QIcon(str(self.app_icon_path)))

    def _build_header_row(self) -> QHBoxLayout:
        header = QHBoxLayout()
        header.setSpacing(10)

        title_column = QVBoxLayout()
        title_column.setSpacing(1)

        title = QLabel("FilamentDB")
        title.setObjectName("appTitle")
        subtitle = QLabel("Local filament library for measured color and TD data")
        subtitle.setObjectName("appSubtitle")

        title_column.addWidget(title)
        title_column.addWidget(subtitle)

        header.addLayout(title_column, 1)

        self.version_badge = QLabel(VISIBLE_VERSION)
        self.version_badge.setObjectName("versionBadge")
        self.version_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header.addWidget(self.version_badge, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)

        return header

    def _build_scan_panel(self) -> QGroupBox:
        box = QGroupBox("Scan")
        layout = QVBoxLayout(box)
        layout.setSpacing(8)
        layout.setContentsMargins(14, 14, 14, 14)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setFormAlignment(Qt.AlignmentFlag.AlignTop)
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(8)

        self.brand_combo = self._editable_combo("SUNLU")
        self.type_combo = self._editable_combo("PLA+ 2.0")
        self.name_combo = self._editable_combo("Coffee")
        self.notes_input = QLineEdit()
        self.notes_input.setPlaceholderText("Optional notes")
        self.available_checkbox = QCheckBox("Available (in stock)")
        self.available_checkbox.setChecked(True)

        form.addRow("Brand", self.brand_combo)
        form.addRow("Type", self.type_combo)
        form.addRow("Name", self.name_combo)
        form.addRow("Notes", self.notes_input)
        form.addRow("Status", self.available_checkbox)
        layout.addLayout(form)

        button_row = QHBoxLayout()
        button_row.setSpacing(8)

        self.scan_button = QPushButton("Scan from TD1")
        self.scan_button.setObjectName("primaryButton")
        self.scan_button.clicked.connect(self.start_scan)
        self.save_changes_button = QPushButton("Save Changes")
        self.save_changes_button.clicked.connect(self.save_changes)
        self.save_changes_button.setEnabled(False)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.refresh_all)

        button_row.addWidget(self.scan_button)
        button_row.addWidget(self.save_changes_button)
        button_row.addWidget(self.refresh_button)
        layout.addLayout(button_row)

        self.scan_status = QLabel("Ready. Put filament in the TD1 and press Scan from TD1.")
        self.scan_status.setWordWrap(True)
        self.scan_status.setObjectName("statusBanner")
        layout.addWidget(self.scan_status)

        return box

    def _build_details_panel(self) -> QGroupBox:
        box = QGroupBox("Last Scan")
        form = QFormLayout(box)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(8)
        form.setContentsMargins(14, 14, 14, 14)

        self.device_value = QLabel("Auto-detect")
        self.td_value = QLabel("—")
        self.hex_input = QLineEdit()
        self.hex_input.setPlaceholderText("#AABBCC")
        self.hex_input.setMaximumWidth(120)
        self.hex_input.textChanged.connect(self.on_hex_changed)
        self.color_swatch = ClickableColorSwatch()
        self.color_swatch.clicked.connect(self.pick_color)
        self.save_color_button = QPushButton("Save Color")
        self.save_color_button.clicked.connect(self.save_manual_color)
        self.save_color_button.setEnabled(False)
        self.saved_value = QLabel("—")

        hex_row = QHBoxLayout()
        hex_row.setSpacing(6)
        hex_row.addWidget(self.hex_input)
        hex_row.addWidget(self.color_swatch)
        hex_row.addWidget(self.save_color_button)
        hex_row.addStretch(1)

        form.addRow("Device", self.device_value)
        form.addRow("TD", self.td_value)
        form.addRow("HEX", hex_row)
        form.addRow("Saved", self.saved_value)
        return box

    def _build_table_panel(self) -> QGroupBox:
        box = QGroupBox("Filaments")
        layout = QVBoxLayout(box)
        layout.setSpacing(8)
        layout.setContentsMargins(14, 14, 14, 14)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.delete_button = QPushButton("Delete Selected")
        self.delete_button.setObjectName("destructiveButton")
        self.delete_button.clicked.connect(self.delete_selected_row)
        controls.addWidget(self.delete_button)
        self.mark_unavailable_button = QPushButton("Mark Unavailable")
        self.mark_unavailable_button.clicked.connect(lambda: self.set_selected_availability(False))
        controls.addWidget(self.mark_unavailable_button)
        self.mark_available_button = QPushButton("Mark Available")
        self.mark_available_button.clicked.connect(lambda: self.set_selected_availability(True))
        controls.addWidget(self.mark_available_button)
        controls.addStretch(1)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search filaments")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setFixedWidth(260)
        self.search_edit.textChanged.connect(self.on_search_changed)
        controls.addWidget(self.search_edit)
        layout.addLayout(controls)

        self.table = FilamentTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels(["ID", "Brand", "Type", "Name", "Status", "Color", "HEX", "TD", "Source"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(True)
        self.table.setWordWrap(False)
        self.table.cellDoubleClicked.connect(self.on_table_cell_double_clicked)
        header = self.table.horizontalHeader()
        vertical_header = self.table.verticalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(8, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 48)
        self.table.setColumnWidth(1, 132)
        self.table.setColumnWidth(2, 140)
        self.table.setColumnWidth(4, 100)
        self.table.setColumnWidth(5, 54)
        self.table.setColumnWidth(6, 98)
        self.table.setColumnWidth(7, 72)
        self.table.setColumnWidth(8, 90)
        vertical_header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        vertical_header.setDefaultSectionSize(DEFAULT_TABLE_ROW_HEIGHT)
        vertical_header.setMinimumSectionSize(DEFAULT_TABLE_ROW_HEIGHT)
        header.setMinimumSectionSize(36)
        table_header_height = header.sizeHint().height()
        table_chrome_height = self.table.frameWidth() * 2
        self.table.setMinimumHeight(
            table_header_height + (DEFAULT_TABLE_VISIBLE_ROWS * DEFAULT_TABLE_ROW_HEIGHT) + table_chrome_height
        )
        layout.addWidget(self.table, 1)
        return box

    @staticmethod
    def _editable_combo(placeholder: str) -> QComboBox:
        combo = QComboBox()
        combo.setEditable(True)
        combo.lineEdit().setPlaceholderText(placeholder)
        combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        combo.setMinimumWidth(220)
        return combo

    def refresh_all(self) -> None:
        self.refresh_choices()
        self.refresh_table()

    def refresh_choices(self) -> None:
        current_brand = self.brand_combo.currentText()
        current_type = self.type_combo.currentText()
        current_name = self.name_combo.currentText()

        brands = fetch_distinct_values(self.connection, "brand")
        types = fetch_distinct_values(self.connection, "filament_type")
        names = fetch_distinct_values(self.connection, "name")

        self._set_combo_items(self.brand_combo, brands, current_brand)
        self._set_combo_items(self.type_combo, types, current_type)
        self._set_combo_items(self.name_combo, names, current_name)

    def refresh_table(self) -> None:
        rows = list_filaments(
            self.connection,
            limit=200,
            query=self.table_filter_text or None,
        )
        self.table.setSortingEnabled(False)
        selected_id = self.current_edit_record_id or self.last_saved_record_id
        self.table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            values = [
                str(row["id"]),
                row["brand"],
                row["filament_type"],
                row["name"],
                "Available" if bool(row["available"]) else "Out",
                "",
                row["color"],
                "" if row["td"] is None else f"{float(row['td']):.2f}",
                row["source"],
            ]
            for column, value in enumerate(values):
                if column == 0:
                    item = NumericTableWidgetItem(int(row["id"]), value)
                elif column == 7:
                    numeric_td = float(row["td"]) if row["td"] is not None else -1.0
                    item = NumericTableWidgetItem(numeric_td, value)
                else:
                    item = QTableWidgetItem(value)
                if column == 0:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if column == 7:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if column == 4:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if column == self.COLOR_SWATCH_COLUMN:
                    item.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)
                    item.setToolTip(f"Double-click to change {row['name']} color")
                if not bool(row["available"]):
                    item.setForeground(QColor("#9f9f9f"))
                self.table.setItem(row_index, column, item)
            swatch = ClickableColorSwatch(size=22)
            swatch.set_color(row["color"])
            swatch.clicked.connect(lambda record_id=row["id"]: self.edit_table_color(int(record_id)))
            self.table.setCellWidget(row_index, self.COLOR_SWATCH_COLUMN, swatch)
            if not bool(row["available"]):
                swatch.setToolTip(f"{row['name']} is marked out of stock")
            if selected_id is not None and int(row["id"]) == selected_id:
                self.table.selectRow(row_index)
                self.table.scrollToItem(self.table.item(row_index, 0))
        self.table.setSortingEnabled(True)

    @staticmethod
    def _set_combo_items(combo: QComboBox, items: list[str], current_text: str) -> None:
        combo.blockSignals(True)
        combo.clear()
        combo.addItems(items)
        combo.setCurrentText(current_text)
        combo.blockSignals(False)

    def on_search_changed(self, text: str) -> None:
        self.table_filter_text = text.strip()
        self.refresh_table()

    def start_scan(self) -> None:
        if self.scan_in_progress:
            return
        brand = self.brand_combo.currentText().strip()
        filament_type = self.type_combo.currentText().strip()
        name = self.name_combo.currentText().strip()
        notes = self.notes_input.text().strip()
        available = self.available_checkbox.isChecked()
        if not brand or not filament_type or not name:
            QMessageBox.warning(self, "Missing details", "Please fill in brand, type, and name before scanning.")
            return
        self._set_scan_in_progress(True)
        self.scan_status.setText("Starting TD1 scan…")
        try:
            if not is_known_filament_type(filament_type) and not self._warn_unknown_filament_type(filament_type):
                self.scan_status.setText("Scan cancelled. Edit the filament type or start a new scan.")
                return

            details = Td1ScanDetails(brand, filament_type, name, notes, available)
            worker = ScanWorker(details)
            worker.finished.connect(self.finish_scan)
            self.scan_worker = worker
            self.scan_status.setText("Waiting for a TD1 reading…")
            worker.start()
        except Exception as exc:
            self.scan_worker = None
            self._report_save_error("Could not start TD1 scan", exc)
        finally:
            if self.scan_worker is None:
                self._set_scan_in_progress(False)

    def _set_scan_in_progress(self, active: bool) -> None:
        """Lock scan and conflicting edit controls until capture and save finish."""
        self.scan_in_progress = active
        for control in (
            self.scan_button, self.brand_combo, self.type_combo, self.name_combo, self.notes_input,
            self.available_checkbox, self.hex_input, self.color_swatch, self.table,
            self.delete_button, self.mark_available_button, self.mark_unavailable_button,
        ):
            control.setEnabled(not active)
        self.save_changes_button.setEnabled(not active and self.current_edit_record_id is not None)
        self.on_hex_changed(self.hex_input.text())

    def _update_backup_status(self) -> None:
        backup = self.connection.last_backup_path
        if backup is not None:
            self.statusBar().showMessage(f"Library: {self.db_path}  |  Last backup: {backup.name}")
        else:
            self.statusBar().showMessage(f"Library: {self.db_path}")

    def _report_save_error(self, title: str, exc: Exception) -> None:
        self.scan_status.setText(f"{title}: {exc}")
        QMessageBox.critical(self, title, str(exc))

    @Slot()
    def finish_scan(self) -> None:
        """Handle capture and any duplicate confirmation on the GUI thread."""
        worker = self.scan_worker
        assert worker is not None
        try:
            if worker.error is not None:
                raise worker.error
            capture = worker.result
            assert capture is not None
            details = worker.details
            try:
                store, record_id = save_td1_scan(self.db_path, capture, details)
            except Td1CaptureError as exc:
                if exc.status is not Td1Status.DUPLICATE_MEASUREMENT:
                    raise
                self.scan_status.setText(f"{exc.title}. {exc}")
                answer = QMessageBox.question(
                    self, exc.title, f"{exc}\n\nSave this reading as a new entry?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    self.scan_status.setText(f"{exc.title}. Scan again after swapping or re-seating the filament.")
                    return
                store, record_id = save_td1_scan(self.db_path, capture, details, allow_duplicate=True)

            self.connection = store
            measurement = capture.measurement
            self.last_saved_record_id = self.current_edit_record_id = record_id
            self.td_value.setText(f"{measurement.td:.2f}")
            self.hex_input.setText(measurement.color)
            self.device_value.setText(str(capture.device))
            self.saved_value.setText(f"Saved as #{record_id}")
            self.scan_status.setText(
                f"Saved {details.brand} {details.filament_type} {details.name} "
                f"with TD {measurement.td:.2f} and HEX {measurement.color}."
            )
            self._update_backup_status()
            self.refresh_all()
        except Td1CaptureError as exc:
            self.scan_status.setText(f"{exc.title}. {' '.join(exc.user_message.splitlines())}")
            QMessageBox.warning(self, exc.title, exc.user_message)
        except Exception as exc:
            self._report_save_error("TD1 scan or save failed", exc)
        finally:
            self.scan_worker = None
            worker.deleteLater()
            self._set_scan_in_progress(False)

    def on_hex_changed(self, text: str) -> None:
        self._set_swatch_color(text)
        target_id = self.current_edit_record_id or self.last_saved_record_id
        self.save_color_button.setEnabled(not self.scan_in_progress and target_id is not None and bool(text.strip()))

    def pick_color(self) -> None:
        if self.scan_in_progress:
            return
        current = QColor(self.hex_input.text().strip())
        if not current.isValid():
            current = QColor("#CCCCCC")
        dialog = QColorDialog(current, self)
        dialog.setWindowTitle("Choose Filament Color")
        dialog.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog, False)
        if dialog.exec() != QColorDialog.DialogCode.Accepted:
            return
        chosen = dialog.currentColor()
        if chosen.isValid():
            self.hex_input.setText(chosen.name().upper())

    def save_manual_color(self) -> None:
        if self.scan_in_progress:
            return
        target_id = self.current_edit_record_id or self.last_saved_record_id
        if target_id is None:
            QMessageBox.warning(self, "No filament selected", "Scan a filament or load one from the table first.")
            return
        try:
            color = ensure_hex_color(self.hex_input.text())
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid HEX", str(exc))
            return
        try:
            updated = update_filament_color(self.connection, target_id, color)
        except (TsvValidationError, ValueError, OSError) as exc:
            self._report_save_error("Save failed", exc)
            return
        if not updated:
            QMessageBox.warning(self, "Update failed", "Could not update the saved filament color.")
            return
        self.hex_input.setText(color)
        self.saved_value.setText(f"Saved as #{target_id} (color updated)")
        self.scan_status.setText(f"Updated filament #{target_id} color to {color}.")
        self._update_backup_status()
        self.refresh_table()

    def _set_swatch_color(self, value: str) -> None:
        self.color_swatch.set_color(value)

    def delete_selected_row(self) -> None:
        if self.scan_in_progress:
            return
        selected_rows = self.table.selectionModel().selectedRows()
        if not selected_rows:
            QMessageBox.information(self, "Nothing selected", "Select a filament row first.")
            return
        selected_record_ids = sorted({int(self.table.item(index.row(), 0).text()) for index in selected_rows})
        count = len(selected_record_ids)
        if count == 1:
            row_index = selected_rows[0].row()
            name = self.table.item(row_index, 3).text()
            prompt = f"Delete filament #{selected_record_ids[0]} ({name}) from the library?"
            title = "Delete filament"
        else:
            prompt = f"Delete {count} selected filaments from the library?"
            title = "Delete filaments"
        answer = QMessageBox.question(
            self,
            title,
            prompt,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            delete_filaments(self.connection, selected_record_ids)
        except (TsvValidationError, ValueError, OSError) as exc:
            self._report_save_error("Delete failed", exc)
            return
        if self.last_saved_record_id in selected_record_ids:
            self.last_saved_record_id = None
        if self.current_edit_record_id in selected_record_ids:
            self.current_edit_record_id = None
            self._clear_form_after_delete()
        if count == 1:
            self.scan_status.setText(f"Deleted filament #{selected_record_ids[0]}.")
        else:
            self.scan_status.setText(f"Deleted {count} filaments.")
        self._update_backup_status()
        self.refresh_all()
        self.table.clearSelection()
        self.table.setCurrentCell(-1, -1)

    def on_table_cell_double_clicked(self, row: int, column: int) -> None:
        if self.scan_in_progress:
            return
        record_id = int(self.table.item(row, 0).text())
        if column == self.COLOR_SWATCH_COLUMN:
            self.edit_table_color(record_id)
            return
        self.load_filament_into_form(record_id)

    def edit_table_color(self, record_id: int) -> None:
        if self.scan_in_progress:
            return
        row = self._find_row_by_id(record_id)
        if row is None:
            return
        current_hex = self.table.item(row, self.HEX_COLUMN).text()
        current = QColor(current_hex)
        if not current.isValid():
            current = QColor("#CCCCCC")
        dialog = QColorDialog(current, self)
        dialog.setWindowTitle("Choose Filament Color")
        dialog.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog, False)
        if dialog.exec() != QColorDialog.DialogCode.Accepted:
            return
        chosen = dialog.currentColor()
        if not chosen.isValid():
            return
        color = chosen.name().upper()
        try:
            updated = update_filament_color(self.connection, record_id, color)
        except (TsvValidationError, ValueError, OSError) as exc:
            self._report_save_error("Save failed", exc)
            return
        if not updated:
            QMessageBox.warning(self, "Update failed", "Could not update the selected filament color.")
            return
        if self.last_saved_record_id == record_id:
            self.hex_input.setText(color)
        self.scan_status.setText(f"Updated filament #{record_id} color to {color}.")
        self._update_backup_status()
        self.refresh_table()

    def _find_row_by_id(self, record_id: int) -> int | None:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None and int(item.text()) == record_id:
                return row
        return None

    def load_filament_into_form(self, record_id: int) -> None:
        if self.scan_in_progress:
            return
        row = fetch_filament(self.connection, record_id)
        if row is None:
            QMessageBox.warning(self, "Not found", f"Could not load filament #{record_id}.")
            return
        self.current_edit_record_id = record_id
        self.last_saved_record_id = record_id
        self.brand_combo.setCurrentText(row["brand"])
        self.type_combo.setCurrentText(row["filament_type"])
        self.name_combo.setCurrentText(row["name"])
        self.notes_input.setText(row["notes"])
        self.td_value.setText("—" if row["td"] is None else f"{float(row['td']):.2f}")
        self.hex_input.setText(row["color"])
        self.available_checkbox.setChecked(bool(row["available"]))
        self.device_value.setText("Saved record")
        self.saved_value.setText(f"Loaded #{record_id}")
        self.save_color_button.setEnabled(True)
        self.save_changes_button.setEnabled(True)
        self.scan_status.setText(f"Loaded filament #{record_id} for editing.")
        self.refresh_table()

    def save_changes(self) -> None:
        if self.scan_in_progress:
            return
        if self.current_edit_record_id is None:
            QMessageBox.information(self, "Nothing loaded", "Double-click a filament row first to edit it.")
            return
        brand = self.brand_combo.currentText().strip()
        filament_type = self.type_combo.currentText().strip()
        name = self.name_combo.currentText().strip()
        notes = self.notes_input.text().strip()
        available = self.available_checkbox.isChecked()
        if not brand or not filament_type or not name:
            QMessageBox.warning(self, "Missing details", "Brand, type, and name are required.")
            return
        if not is_known_filament_type(filament_type) and not self._warn_unknown_filament_type(filament_type):
            return
        try:
            updated = update_filament(
                self.connection,
                record_id=self.current_edit_record_id,
                brand=brand,
                filament_type=filament_type,
                name=name,
                notes=notes,
                available=available,
            )
        except (TsvValidationError, ValueError, OSError) as exc:
            self._report_save_error("Save failed", exc)
            return
        if not updated:
            QMessageBox.warning(self, "Update failed", "Could not save the filament changes.")
            return
        self.saved_value.setText(f"Saved as #{self.current_edit_record_id} (details updated)")
        self.scan_status.setText(f"Updated filament #{self.current_edit_record_id}.")
        self._update_backup_status()
        self.refresh_all()

    def _build_unknown_filament_type_dialog(
        self, filament_type: str
    ) -> tuple[QMessageBox, QPushButton, QPushButton]:
        """Build the warning dialog shown when a filament type is not a known family."""
        msg = QMessageBox(self)
        msg.setWindowTitle("Unknown filament type")
        msg.setText(
            f'"{filament_type}" doesn\'t contain a recognized filament type '
            f'({", ".join(KNOWN_FILAMENT_TYPES)}).'
        )
        msg.setInformativeText("Save anyway or go back to modify the type?")
        modify_btn = msg.addButton("Modify", QMessageBox.ButtonRole.RejectRole)
        save_anyway_btn = msg.addButton("Save Anyway", QMessageBox.ButtonRole.AcceptRole)
        msg.setDefaultButton(modify_btn)
        return msg, modify_btn, save_anyway_btn

    def _warn_unknown_filament_type(self, filament_type: str) -> bool:
        """Show a warning when the type doesn't match a known material. Returns True to proceed."""
        msg, _modify_btn, save_anyway_btn = self._build_unknown_filament_type_dialog(filament_type)
        msg.exec()
        return msg.clickedButton() is save_anyway_btn

    def _clear_form_after_delete(self) -> None:
        self.saved_value.setText("Deleted")
        self.device_value.setText("Auto-detect")
        self.td_value.setText("—")
        self.hex_input.clear()
        self.notes_input.clear()
        self.available_checkbox.setChecked(True)
        self.save_color_button.setEnabled(False)
        self.save_changes_button.setEnabled(False)

    def set_selected_availability(self, available: bool) -> None:
        if self.scan_in_progress:
            return
        selected_rows = self.table.selectionModel().selectedRows()
        if not selected_rows:
            QMessageBox.information(self, "Nothing selected", "Select one or more filament rows first.")
            return
        selected_record_ids = sorted({int(self.table.item(index.row(), 0).text()) for index in selected_rows})
        try:
            updated_count = set_filament_availability(self.connection, selected_record_ids, available=available)
        except (TsvValidationError, ValueError, OSError) as exc:
            self._report_save_error("Save failed", exc)
            return
        if updated_count == 0:
            status_text = "available" if available else "unavailable"
            QMessageBox.information(self, "No changes", f"Selected filaments are already marked {status_text}.")
            return
        if self.current_edit_record_id in selected_record_ids:
            self.available_checkbox.setChecked(available)
        status_label = "available" if available else "unavailable"
        self.scan_status.setText(f"Marked {updated_count} filament(s) as {status_label}.")
        self._update_backup_status()
        self.refresh_table()

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow, QWidget {
                background: #2b2b2b;
                color: #f2f2f2;
                font-size: 13px;
            }
            QGroupBox {
                border: 1px solid #4a4a4a;
                border-radius: 10px;
                margin-top: 10px;
                padding-top: 10px;
                background: #323232;
                font-weight: 600;
            }
            QGroupBox::title {
                left: 12px;
                padding: 0 6px;
                color: #d9d9d9;
            }
            QLabel {
                color: #efefef;
            }
            QLineEdit, QComboBox {
                background: #1f1f1f;
                border: 1px solid #555555;
                border-radius: 7px;
                padding: 5px 8px;
                color: #f3f3f3;
                selection-background-color: #0a84ff;
            }
            QLineEdit[readOnly="false"], QComboBox {
                placeholder-text-color: #a8a8a8;
            }
            QDoubleSpinBox {
                background: #1f1f1f;
                border: 1px solid #555555;
                border-radius: 7px;
                padding: 6px 8px;
                color: #f3f3f3;
            }
            QTableWidget {
                background: #202020;
                alternate-background-color: #252525;
                gridline-color: #3b3b3b;
                border: 1px solid #4c4c4c;
                border-radius: 8px;
                color: #f2f2f2;
            }
            QHeaderView::section {
                background: #373737;
                color: #e8e8e8;
                padding: 6px 8px;
                border: none;
                border-right: 1px solid #4a4a4a;
                border-bottom: 1px solid #4a4a4a;
            }
            QPushButton {
                background: #565656;
                color: #fafafa;
                border: none;
                border-radius: 8px;
                padding: 7px 11px;
                font-weight: 600;
            }
            QPushButton:hover {
                background: #666666;
            }
            QPushButton#primaryButton {
                background: #0a84ff;
            }
            QPushButton#primaryButton:hover {
                background: #2b95ff;
            }
            QPushButton#destructiveButton {
                background: transparent;
                border: 1px solid #a55a5a;
                color: #f0b4b4;
            }
            QPushButton#destructiveButton:hover {
                background: #4a2424;
                color: #ffd0d0;
            }
            QPushButton:disabled {
                background: #434343;
                color: #8d8d8d;
                border: 1px solid #4e4e4e;
            }
            QLabel#statusBanner {
                background: #1e3347;
                border: 1px solid #335b7c;
                border-radius: 8px;
                padding: 8px 10px;
                color: #d5ebff;
                font-weight: 600;
            }
            QLabel#appTitle {
                color: #f5f5f5;
                font-size: 22px;
                font-weight: 700;
            }
            QLabel#appSubtitle {
                color: #b2b2b2;
                font-size: 12px;
            }
            QLabel#versionBadge {
                background: #17324a;
                border: 1px solid #376487;
                border-radius: 12px;
                color: #d9efff;
                font-size: 12px;
                font-weight: 700;
                padding: 6px 10px;
                min-width: 64px;
            }
            """
        )

    def closeEvent(self, event) -> None:
        if self.scan_in_progress:
            self.statusBar().showMessage("Wait for the TD1 scan to finish before closing.")
            event.ignore()
            return
        self.connection.close()
        super().closeEvent(event)


def main() -> int:
    app = QApplication([])
    app.setApplicationName("filamentDB")
    app.setApplicationDisplayName("filamentDB")
    app.setOrganizationName("Codex")
    try:
        window = FilamentDbWindow()
    except (TsvValidationError, OSError) as exc:
        QMessageBox.critical(
            None,
            "Could not load filament library",
            f"{exc}\n\nRecovery backups directory: {backup_dir_for(DEFAULT_DB_PATH)}",
        )
        return 1
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
