from datetime import date, timedelta
from html import escape
import json
import math
import sqlite3

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QDesktopServices, QDoubleValidator
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QCheckBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHeaderView,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QMenu,
    QPushButton,
    QPlainTextEdit,
    QStackedWidget,
    QStyle,
    QSystemTrayIcon,
    QTabWidget,
    QTableWidgetItem,
    QTableWidget,
    QToolButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
    QFileDialog,
)

from .calculations import scale_batch_amount
from .database import Database
from .details import EntityDetailsDialog, JournalDetailsDialog
from .widgets import (
    EntityFilesTab,
    DateEdit,
    FileLinkLineEdit,
    format_datetime,
    FormDialog,
    populate_record_type_filter,
    selected_table_rows,
    style_record_type_item,
    SearchTable,
    TagLineEdit,
    ToggleCheckBox,
    configure_wrapped_header,
    add_record_export_button,
    add_table_export_button,
    format_date,
)


BOOLEAN_FIELDS = {"light_sensitivity", "moisture_sensitivity", "air_sensitivity"}


def filter_search_table_by_type(
    search_table: SearchTable, type_filter: QComboBox
) -> None:
    search_table.filter_rows(search_table.search.text())
    selected_type = type_filter.currentData()
    if selected_type in (None, "all"):
        return
    table = search_table.table
    for row in range(table.rowCount()):
        item = table.item(row, 0)
        metadata = item.data(Qt.ItemDataRole.UserRole) if item else None
        entity_type = metadata[0] if isinstance(metadata, tuple) else None
        if entity_type != selected_type:
            table.setRowHidden(row, True)


def is_enabled_value(value: object) -> bool:
    return str(value or "").strip().casefold() not in {
        "", "no", "false", "0", "not sensitive", "n/a",
    }


class PhRangeEditor(QWidget):
    def __init__(self, record: dict, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        minimum_value = str(record.get("ph_min") or "")
        maximum_value = str(record.get("ph_max") or "")
        if not minimum_value and record.get("ph"):
            minimum_value = str(record["ph"])
        if not maximum_value and minimum_value:
            maximum_value = minimum_value

        self.has_ph = ToggleCheckBox("Set pH")
        self.has_ph.setChecked(is_enabled_value(
            record.get("has_ph") or record.get("ph") or record.get("ph_min")
        ))
        self.mode = QComboBox()
        self.mode.addItem("Single value", "single")
        self.mode.addItem("Range", "range")
        self.mode.setCurrentIndex(
            self.mode.findData(
                "range" if minimum_value and maximum_value != minimum_value else "single"
            )
        )
        self.minimum = QLineEdit(minimum_value)
        self.minimum.setValidator(QDoubleValidator(0, 14, 3, self.minimum))
        self.minimum.setPlaceholderText("0–14")
        self.maximum = QLineEdit(maximum_value)
        self.maximum.setValidator(QDoubleValidator(0, 14, 3, self.maximum))
        self.maximum.setPlaceholderText("0–14")
        self.minimum_label = QLabel()
        self.maximum_label = QLabel("Max")

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.has_ph)
        row.addWidget(self.mode)
        row.addWidget(self.minimum_label)
        row.addWidget(self.minimum)
        row.addWidget(self.maximum_label)
        row.addWidget(self.maximum)
        row.addStretch()
        self.has_ph.toggled.connect(self.update_controls)
        self.mode.currentIndexChanged.connect(self.update_controls)
        self.update_controls()

    def update_controls(self, *_args) -> None:
        enabled = self.has_ph.isChecked()
        single_value = self.mode.currentData() == "single"
        self.minimum_label.setText("Value" if single_value else "Min")
        self.mode.setVisible(enabled)
        self.minimum_label.setVisible(enabled)
        self.minimum.setVisible(enabled)
        self.maximum_label.setVisible(enabled and not single_value)
        self.maximum.setVisible(enabled and not single_value)
        self.mode.setEnabled(enabled)
        self.minimum.setEnabled(enabled)
        self.maximum.setEnabled(enabled and not single_value)

    def display_value(self) -> str:
        if not self.has_ph.isChecked():
            return ""
        minimum = self.minimum.text().strip()
        maximum = self.maximum.text().strip()
        if self.mode.currentData() == "single":
            return minimum
        return f"{minimum}–{maximum}" if minimum and maximum else minimum or maximum

    def stored_values(self) -> tuple[str, str, str]:
        if not self.has_ph.isChecked():
            return "", "", ""
        minimum = self.minimum.text().strip()
        maximum = (
            minimum if self.mode.currentData() == "single"
            else self.maximum.text().strip()
        )
        ph = minimum if self.mode.currentData() == "single" else (
            f"{minimum}–{maximum}" if minimum and maximum else minimum
        )
        return minimum, maximum, ph

    def is_valid(self) -> bool:
        if not self.has_ph.isChecked():
            return True
        minimum_text = self.minimum.text().strip()
        maximum_text = (
            minimum_text if self.mode.currentData() == "single"
            else self.maximum.text().strip()
        )
        try:
            minimum, maximum = float(minimum_text), float(maximum_text)
        except ValueError:
            return False
        return (
            math.isfinite(minimum)
            and math.isfinite(maximum)
            and 0 <= minimum <= maximum <= 14
        )


class MixtureStepsEditor(QWidget):
    VOLUME_UNITS = ("nL", "uL", "mL", "L")
    MASS_UNITS = ("ng", "ug", "mg", "g")
    KEEP_SELECTION = object()

    def __init__(
        self,
        records: dict[str, list[dict]],
        steps: list[dict] | None = None,
        parent: QWidget | None = None,
        mixture_id: int | None = None,
    ) -> None:
        super().__init__(parent)
        saved_references = {
            (step.get("component_type"), step.get("component_id"))
            for step in (steps or [])
            if step.get("component_type") in {"reagent", "mixture"}
            and step.get("component_id") is not None
        }
        self.records = {
            kind: [
                dict(record) for record in records.get(kind, [])
                if not record.get("archived")
                or (kind, record.get("id")) in saved_references
                if not (kind == "mixture" and record.get("id") == mixture_id)
            ]
            for kind in ("reagent", "mixture")
        }
        self.steps: list[dict] = []
        self.record_lookup: dict[tuple[str, int], dict] = {}
        self.step_selector = QListWidget()
        self.step_selector.setObjectName("mixtureStepSelector")
        self.step_selector.setMinimumHeight(72)
        self.step_selector.setMaximumHeight(160)
        self.step_selector.currentRowChanged.connect(self.load_step)
        self.kind = QComboBox()
        self.kind.addItem("None (note only)", "note")
        if self.records["reagent"]:
            self.kind.addItem("Reagent", "reagent")
        if self.records["mixture"]:
            self.kind.addItem("Mixture", "mixture")
        self.record = QComboBox()
        self.quantity = QDoubleSpinBox()
        self.quantity.setRange(0.000001, 1_000_000_000)
        self.quantity.setDecimals(6)
        self.unit = QComboBox()
        self.concentration = QLineEdit()
        self.concentration.setPlaceholderText("Concentration (optional)")
        self.note = QPlainTextEdit()
        self.note.setPlaceholderText("Preparation note or step instructions")
        self.note.setMinimumHeight(90)
        self.save_step = QPushButton("Add step")
        self.remove_step = QPushButton("Remove step")
        self.remove_step.setObjectName("danger")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        form.addRow("Steps in order", self.step_selector)
        form.addRow("Item", self.kind)
        form.addRow("Reagent / mixture", self.record)
        form.addRow("Quantity", self.quantity)
        form.addRow("Units", self.unit)
        form.addRow("Concentration", self.concentration)
        form.addRow("Step note", self.note)
        layout.addLayout(form)
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(self.remove_step)
        actions.addWidget(self.save_step)
        layout.addLayout(actions)

        self.kind.currentIndexChanged.connect(
            lambda *_args: self.update_record_options(None)
        )
        self.record.currentIndexChanged.connect(self.update_unit_options)
        self.save_step.clicked.connect(self.commit_step)
        self.remove_step.clicked.connect(self.delete_step)
        for kind, candidates in self.records.items():
            for candidate in candidates:
                try:
                    self.record_lookup[(kind, int(candidate["id"]))] = candidate
                except (KeyError, TypeError, ValueError):
                    continue
        self.steps = [self.normalize_step(step) for step in (steps or [])]
        self.refresh_step_selector(len(self.steps))
        self.update_record_options()

    @staticmethod
    def normalize_step(step: dict) -> dict:
        return {
            "component_type": step.get("component_type") or "note",
            "component_id": step.get("component_id"),
            "quantity": step.get("quantity"),
            "unit": step.get("unit") or "",
            "concentration": step.get("concentration") or "",
            "step_notes": step.get("step_notes") or "",
        }

    def refresh_step_selector(self, select_row: int | None = None) -> None:
        self.step_selector.blockSignals(True)
        self.step_selector.clear()
        for index, step in enumerate(self.steps, start=1):
            if step["component_type"] == "note":
                summary = step["step_notes"].strip() or "Note"
            else:
                record = self.record_lookup.get(
                    (step["component_type"], int(step["component_id"]))
                )
                name = record.get("name", "Missing component") if record else "Missing component"
                summary = (
                    f"{name} — {float(step['quantity']):g} {step['unit']}"
                )
                if step["step_notes"]:
                    summary += f" — {step['step_notes']}"
            self.step_selector.addItem(f"{index}. {summary}")
        self.step_selector.addItem("+ Add a step")
        row = len(self.steps) if select_row is None else min(select_row, len(self.steps))
        self.step_selector.setCurrentRow(row)
        self.step_selector.blockSignals(False)
        self.load_step(row)

    def load_step(self, row: int) -> None:
        is_existing = 0 <= row < len(self.steps)
        self.save_step.setText("Update step" if is_existing else "Add step")
        self.remove_step.setEnabled(is_existing)
        step = self.steps[row] if is_existing else {
            "component_type": "note",
            "component_id": None,
            "quantity": 1.0,
            "unit": "",
            "concentration": "",
            "step_notes": "",
        }
        kind_index = self.kind.findData(step["component_type"])
        if kind_index < 0:
            self.kind.addItem(
                "Existing component (unavailable)", step["component_type"]
            )
            kind_index = self.kind.count() - 1
        self.kind.blockSignals(True)
        self.kind.setCurrentIndex(kind_index)
        self.kind.blockSignals(False)
        self.update_record_options(step["component_id"])
        self.quantity.setValue(max(0.000001, float(step["quantity"] or 1)))
        self.concentration.setText(step["concentration"])
        self.note.setPlainText(step["step_notes"])
        self.update_field_visibility()
        if step["unit"]:
            unit_index = self.unit.findText(step["unit"])
            if unit_index < 0:
                self.unit.addItem(step["unit"])
                unit_index = self.unit.count() - 1
            self.unit.setCurrentIndex(unit_index)

    def update_record_options(self, selected_id=KEEP_SELECTION) -> None:
        if selected_id is self.KEEP_SELECTION:
            selected_id = self.record.currentData()
        kind = self.kind.currentData()
        self.record.blockSignals(True)
        self.record.clear()
        if kind in {"reagent", "mixture"}:
            self.record.addItem("(Select item)", None)
            for candidate in self.records.get(kind, []):
                archived_suffix = " (archived)" if candidate.get("archived") else ""
                self.record.addItem(
                    f"{candidate.get('name', 'Unnamed')}{archived_suffix}",
                    candidate.get("id"),
                )
            if selected_id is not None and self.record.findData(selected_id) < 0:
                candidate = self.record_lookup.get((kind, int(selected_id)))
                if candidate is not None:
                    self.record.addItem(
                        f"{candidate.get('name', 'Unavailable')} (archived)",
                        selected_id,
                    )
            selected_index = self.record.findData(selected_id)
            self.record.setCurrentIndex(max(0, selected_index))
        self.record.blockSignals(False)
        self.update_field_visibility()
        self.update_unit_options()

    def update_unit_options(self, *_args) -> None:
        candidate = self.record_lookup.get(
            (str(self.kind.currentData()), int(self.record.currentData()))
        ) if self.record.currentData() is not None else None
        form = str(candidate.get("physical_state", "") if candidate else "").casefold()
        mass = form in {"solid", "powder"}
        options = self.MASS_UNITS if mass else self.VOLUME_UNITS
        default = "mg" if mass else "mL"
        previous = self.unit.currentText()
        self.unit.blockSignals(True)
        self.unit.clear()
        self.unit.addItems(options)
        self.unit.setCurrentText(previous if previous in options else default)
        self.unit.blockSignals(False)
        self.update_field_visibility()

    def update_field_visibility(self) -> None:
        is_note = self.kind.currentData() == "note"
        for field in (self.record, self.quantity, self.unit, self.concentration):
            field.setVisible(not is_note)
            label = self.findChild(QFormLayout).labelForField(field)
            if label is not None:
                label.setVisible(not is_note)

    def commit_step(self) -> None:
        kind = self.kind.currentData()
        if kind == "note":
            note = self.note.toPlainText().strip()
            if not note:
                QMessageBox.warning(self, "Step note required", "Enter a note for this step.")
                return
            step = {
                "component_type": "note", "component_id": None, "quantity": None,
                "unit": "", "concentration": "", "step_notes": note,
            }
        else:
            component_id = self.record.currentData()
            if component_id is None:
                QMessageBox.warning(self, "Item required", "Select a reagent or mixture for this step.")
                return
            step = {
                "component_type": kind,
                "component_id": int(component_id),
                "quantity": self.quantity.value(),
                "unit": self.unit.currentText(),
                "concentration": self.concentration.text().strip(),
                "step_notes": self.note.toPlainText().strip(),
            }
        selected = self.step_selector.currentRow()
        if selected < len(self.steps):
            self.steps[selected] = step
        else:
            self.steps.append(step)
        self.refresh_step_selector(len(self.steps))

    def delete_step(self) -> None:
        selected = self.step_selector.currentRow()
        if not 0 <= selected < len(self.steps):
            return
        self.steps.pop(selected)
        self.refresh_step_selector(len(self.steps))

    def values(self) -> list[dict]:
        return [
            {**step, "component_order": index}
            for index, step in enumerate(self.steps, start=1)
        ]


def field_value(
    field: QCheckBox | QComboBox | QDoubleSpinBox | QLineEdit | QPlainTextEdit | TagLineEdit,
) -> str:
    if isinstance(field, QCheckBox):
        return "Yes" if field.isChecked() else "No"
    if isinstance(field, QComboBox):
        return field.currentText().strip()
    if isinstance(field, QDoubleSpinBox):
        if field.specialValueText() and field.value() == field.minimum():
            return ""
        return str(field.value())
    if isinstance(field, QPlainTextEdit):
        return field.toPlainText().strip()
    return field.text().strip()


def required_field(label: str, default: str = "") -> tuple[str, QLineEdit]:
    field = QLineEdit(default)
    return label + " *", field


def required_label(label: str) -> QLabel:
    result = QLabel(
        f"<u>{escape(label)}</u> "
        '<span style="color:#c62828; font-weight:bold">*</span>'
    )
    result.setTextFormat(Qt.TextFormat.RichText)
    return result


def add_required_row(form: QFormLayout, label: str, field: QWidget) -> None:
    form.addRow(required_label(label), field)


def add_record_metadata_rows(form: QFormLayout, record: dict) -> None:
    for label, key in (
        ("Created", "created_at"),
        ("Last edited", "modified_at"),
        ("Last updated", "updated_at"),
        ("Created by", "created_by"),
        ("Edited by", "edited_by"),
    ):
        value = record.get(key)
        if key in {"created_by", "edited_by"}:
            value = value or record.get(
                "user_created" if key == "created_by" else "user_modified"
            )
        if value is None or not str(value).strip():
            continue
        display = (
            format_datetime(value)
            if key in {"created_at", "modified_at", "updated_at"}
            else str(value)
        )
        if key == "updated_at" and record.get("modified_at"):
            continue
        form.addRow(
            "Last edited" if key == "modified_at" else label,
            QLabel(display),
        )


def set_form_read_only(dialog: FormDialog) -> None:
    for field in dialog.findChildren(TagLineEdit):
        field.setReadOnly(True)
    for field in dialog.findChildren(QLineEdit):
        field.setReadOnly(True)
    for field in dialog.findChildren(QPlainTextEdit):
        field.setReadOnly(True)
    for field in dialog.findChildren(QComboBox):
        field.setEnabled(False)
    for field in dialog.findChildren(QDoubleSpinBox):
        field.setReadOnly(True)
    for field in dialog.findChildren(QCheckBox):
        field.setEnabled(False)
    for table in dialog.findChildren(QTableWidget):
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        for row in range(table.rowCount()):
            for column in range(table.columnCount()):
                item = table.item(row, column)
                if item is not None:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
    for button in dialog.findChildren(QPushButton):
        if button is getattr(dialog, "open_sds", None):
            continue
        if button in getattr(dialog, "read_only_buttons", []):
            continue
        parent = button.parentWidget()
        while parent is not None and not isinstance(parent, TagLineEdit):
            parent = parent.parentWidget()
        if parent is None:
            button.hide()


def save_entity_files(
    parent: QWidget, files_tab: EntityFilesTab | None,
    entity_type: str, entity_id: int,
) -> None:
    if files_tab is None:
        return
    try:
        files_tab.save_changes(entity_id)
    except (OSError, ValueError, sqlite3.Error) as error:
        QMessageBox.warning(
            parent,
            "File changes were not fully saved",
            f"The {entity_type} was saved, but a file change failed: {error}",
        )


def add_file_picker(form: QFormLayout, label: str, field: QLineEdit) -> None:
    row = QHBoxLayout()
    browse = QPushButton("Browse…")
    browse.clicked.connect(
        lambda: field.setText(
            QFileDialog.getOpenFileName(
                field, f"Choose {label}", field.text()
            )[0] or field.text()
        )
    )
    row.addWidget(field, 1)
    row.addWidget(browse)
    form.addRow(label, row)


def confirm_archive_entity(
    parent: QWidget, database: Database, entity_type: str, entity_id: int, name: str
) -> bool:
    if QMessageBox.question(
        parent,
        "Confirm archive",
        f"Archive '{name}'? It will disappear from active lists but can be restored.",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    ) != QMessageBox.StandardButton.Yes:
        return False
    dependencies = database.entity_dependencies(entity_type, entity_id)
    if dependencies:
        dependency_list = "\n".join(
            f"- {item['entity_type'].title()}: {item['name']} ({item['relation']})"
            for item in dependencies
        )
        answer = QMessageBox.question(
            parent,
            "Confirm dependent records",
            f"These records depend on '{name}':\n\n{dependency_list}\n\n"
            "Their links and historical data will be preserved. The archived "
            "item will be unavailable for new use. Archive anyway?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return False
    try:
        database.archive_entity(entity_type, entity_id)
    except (ValueError, sqlite3.Error) as error:
        QMessageBox.critical(parent, "Item was not archived", str(error))
        return False
    return True


def confirm_trash_entity(
    parent: QWidget, database: Database, entity_type: str, entity_id: int, name: str
) -> bool:
    if QMessageBox.question(
        parent,
        "Move to Trash",
        f"Move '{name}' to Trash? It can be restored before it expires.",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    ) != QMessageBox.StandardButton.Yes:
        return False
    dependencies = database.entity_dependencies(entity_type, entity_id)
    if dependencies:
        dependency_list = "\n".join(
            f"- {item['entity_type'].title()}: {item['name']} ({item['relation']})"
            for item in dependencies
        )
        answer = QMessageBox.question(
            parent,
            "Confirm dependent records",
            f"These records depend on '{name}':\n\n{dependency_list}\n\n"
            "Their links and historical data will be preserved. Move to Trash anyway?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return False
    try:
        database.trash_entity(entity_type, entity_id, database.actor_id)
    except (ValueError, sqlite3.Error) as error:
        QMessageBox.critical(parent, "Item was not moved to Trash", str(error))
        return False
    return True


class VersionHistoryDialog(QDialog):
    def __init__(
        self,
        database: Database,
        entity_type: str,
        entity_id: int,
        entity_name: str,
        versions: list[sqlite3.Row],
        on_revert=None,
    ) -> None:
        super().__init__()
        self.database = database
        self.entity_type = entity_type
        self.entity_id = entity_id
        self.on_revert = on_revert
        self.setWindowTitle(f"{entity_name} — version history")
        self.resize(760, 480)
        self.setMinimumSize(620, 360)
        layout = QVBoxLayout(self)
        self.table = QTableWidget(len(versions), 3)
        configure_wrapped_header(self.table)
        self.table.setHorizontalHeaderLabels(
            ["Version", "Saved", "Edited by"]
        )
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        for index, version in enumerate(versions):
            item = QTableWidgetItem(str(version["version"]))
            item.setData(Qt.ItemDataRole.UserRole, version["snapshot_json"])
            self.table.setItem(index, 0, item)
            self.table.setItem(
                index, 1, QTableWidgetItem(format_datetime(version["created_at"]))
            )
            self.table.setItem(
                index,
                2,
                QTableWidgetItem(str(version["created_by"] or "Unknown")),
            )
        self.table.doubleClicked.connect(self.open_selected)
        layout.addWidget(self.table)
        actions = QHBoxLayout()
        add_table_export_button(self, actions, self.table, "Version history")
        actions.addStretch()
        view = QPushButton("View saved version")
        view.clicked.connect(self.open_selected)
        self.revert = QPushButton("Revert to this version")
        self.revert.setVisible(on_revert is not None)
        self.revert.clicked.connect(self.revert_selected)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        actions.addWidget(view)
        actions.addWidget(self.revert)
        actions.addWidget(close)
        layout.addLayout(actions)
        self.table.itemSelectionChanged.connect(
            lambda: self.revert.setEnabled(
                self.table.currentRow() >= 0 and self.on_revert is not None
            )
        )
        self.revert.setEnabled(False)

    def open_selected(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        snapshot_text = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        try:
            snapshot = json.loads(snapshot_text)
        except (json.JSONDecodeError, TypeError) as error:
            QMessageBox.critical(self, "Version could not be opened", str(error))
            return
        if not isinstance(snapshot, dict):
            QMessageBox.critical(
                self, "Version could not be opened",
                "The saved version does not contain a valid record.",
            )
            return
        version = self.table.item(row, 0).text()
        if self.entity_type == "journal":
            dialog = JournalDialog(
                self.database, snapshot, read_only=True
            )
            dialog.setWindowTitle(f"Journal entry — version {version}")
            dialog.exec()
        else:
            EntityDetailsDialog(
                self.database,
                self.entity_type,
                int(snapshot.get("id", self.entity_id)),
                snapshot=snapshot,
                version_label=version,
            ).exec()

    def revert_selected(self) -> None:
        row = self.table.currentRow()
        if row < 0 or self.on_revert is None:
            return
        version = int(self.table.item(row, 0).text())
        answer = QMessageBox.question(
            self,
            "Revert record",
            f"Restore version {version}? The current data will be preserved "
            "as a new history entry.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.on_revert(version)
        except (ValueError, sqlite3.Error) as error:
            QMessageBox.critical(self, "Version was not restored", str(error))
            return
        self.accept()


class ReagentDialog(FormDialog):
    FIELD_GROUPS = {
        "General": [
            ("name", "Name", False), ("alternative_names", "Aliases", False),
            ("physical_state", "Form", False), ("storage_temperature", "Storage temperature", False),
            ("description", "Description", True), ("tags", "Tags", False),
            ("internal_notes", "Notes", True),
        ],
        "Chemical": [
            ("formula", "Chemical formula", False), ("molecular_weight", "Molecular weight", False),
            ("manufacturer", "Vendor / supplier / manufacturer", False),
            ("supplier", "Supplier", False),
            ("product_url", "Item page link", False), ("chemical_notes", "Notes", True),
            ("physical_state", "Form", False), ("has_ph", "pH range", False),
        ],
        "Storage": [
            ("storage_temperature", "Storage temperature", False),
            ("storage_conditions", "Storage conditions", True),
            ("light_sensitivity", "Light sensitivity", False),
            ("moisture_sensitivity", "Moisture sensitivity", False),
            ("air_sensitivity", "Air sensitivity", False),
            ("inert_atmosphere", "Requires vacuum", False),
            ("shelf_life", "Shelf life", False),
            ("storage_compatibility", "Storage compatibility / incompatibilities", True),
            ("storage_notes", "Notes", True),
        ],
        "Safety": [("sds_path", "Safety Data Sheet", False), ("safety_notes", "Notes", True)],
    }

    def __init__(
        self, reagent: dict | None = None, database: Database | None = None,
        read_only: bool = False,
    ) -> None:
        super().__init__("Edit Reagent" if reagent else "New Reagent")
        reagent = reagent or {}
        self.database = database
        layout = self.body_layout
        layout.addWidget(self.error_label)
        self.name = QLineEdit(reagent.get("name", ""))
        self.tabs = QTabWidget()
        self.fields: dict[
            str,
            QCheckBox | QComboBox | QDoubleSpinBox | QLineEdit | QPlainTextEdit | TagLineEdit,
        ] = {}
        self.fields["name"] = self.name
        self.ph_editor = PhRangeEditor(reagent)
        self.has_ph = self.ph_editor.has_ph
        self.ph_min = self.ph_editor.minimum
        self.ph_max = self.ph_editor.maximum
        self.ph_mode = self.ph_editor.mode
        self._form_fields: list[QComboBox] = []
        self._temperature_fields: list[QLineEdit] = []
        definitions_by_tab = {
            "General": self.FIELD_GROUPS["General"][1:],
            "Chemical": self.FIELD_GROUPS["Chemical"],
            "Storage": self.FIELD_GROUPS["Storage"],
            "Safety": self.FIELD_GROUPS["Safety"],
        }
        for group, definitions in definitions_by_tab.items():
            page = QWidget()
            form = QFormLayout(page)
            if group == "General":
                add_required_row(form, "Name", self.name)
            for key, label, multiline in definitions:
                if key == "has_ph":
                    self.fields["has_ph"] = self.ph_editor.has_ph
                    self.fields["ph_min"] = self.ph_editor.minimum
                    self.fields["ph_max"] = self.ph_editor.maximum
                    form.addRow("pH", self.ph_editor)
                    continue
                if key in self.fields and key not in {"physical_state", "storage_temperature"}:
                    field = self.fields[key]
                elif key == "tags":
                    field = TagLineEdit(database.existing_tags if database else (lambda: []))
                    field.setText(str(reagent.get("tags") or ""))
                elif key == "alternative_names":
                    field = TagLineEdit()
                    field.setText(str(reagent.get(key) or ""))
                elif key in BOOLEAN_FIELDS:
                    field = ToggleCheckBox("Yes")
                    enabled = reagent.get(key)
                    field.setChecked(is_enabled_value(enabled))
                elif key == "physical_state":
                    field = QComboBox()
                    field.addItems(
                        ["Solid", "Liquid", "Gas", "Powder", "Solution",
                         "Suspension", "Gel", "Other"]
                    )
                    saved_form = str(reagent.get(key) or "")
                    if saved_form and field.findText(saved_form) < 0:
                        field.addItem(saved_form)
                    field.setCurrentText(saved_form)
                    self._form_fields.append(field)
                elif key == "storage_temperature":
                    field = QLineEdit(str(reagent.get(key) or ""))
                    field.setValidator(QDoubleValidator(-273.15, 1000, 3, field))
                    field.setPlaceholderText("Temperature in °C")
                    self._temperature_fields.append(field)
                elif key in {"ph_min", "ph_max"}:
                    field = QLineEdit(str(reagent.get(key) or ""))
                    field.setValidator(QDoubleValidator(0, 14, 3, field))
                elif key == "molecular_weight":
                    field = QLineEdit(str(reagent.get(key) or ""))
                    field.setValidator(QDoubleValidator(0, 1_000_000_000, 6, field))
                else:
                    if key == "sds_path":
                        field = FileLinkLineEdit(str(reagent.get(key) or ""))
                    else:
                        field = (
                            QPlainTextEdit(str(reagent.get(key) or ""))
                            if multiline else QLineEdit(str(reagent.get(key) or ""))
                        )
                if isinstance(field, QPlainTextEdit):
                    field.setMinimumHeight(60)
                self.fields[key] = field
                if key == "sds_path" and isinstance(field, QLineEdit):
                    row = QHBoxLayout()
                    row.addWidget(field, 1)
                    browse = QPushButton("Browse…")
                    browse.clicked.connect(
                        lambda _checked=False, target=field: target.setText(
                            QFileDialog.getOpenFileName(self, "Choose Safety Data Sheet", target.text())[0]
                            or target.text()
                        )
                    )
                    row.addWidget(browse)
                    self.open_sds = QPushButton("Open sheet")
                    self.open_sds.setEnabled(bool(field.text().strip()))
                    field.textChanged.connect(
                        lambda text: self.open_sds.setEnabled(bool(text.strip()))
                    )
                    self.open_sds.clicked.connect(self.open_safety_sheet)
                    row.addWidget(self.open_sds)
                    form.addRow(label, row)
                else:
                    form.addRow(label, field)
            if group == "General":
                add_record_metadata_rows(form, reagent)
            self.tabs.addTab(page, group)
        for field in self._form_fields[1:]:
            self._form_fields[0].currentTextChanged.connect(field.setCurrentText)
            field.currentTextChanged.connect(self._form_fields[0].setCurrentText)
        for field in self._temperature_fields[1:]:
            self._temperature_fields[0].textChanged.connect(field.setText)
            field.textChanged.connect(self._temperature_fields[0].setText)
        self.fields["sds_path"] = self.fields.get("sds_path", QLineEdit())
        self.tags = self.fields.get("tags")
        self.aliases = self.fields.get("alternative_names")
        if database:
            self.files_tab = EntityFilesTab(
                database,
                "reagent",
                reagent.get("id"),
                {"sds_path": ("Safety Data Sheet", self.fields["sds_path"].text)},
            )
            self.tabs.addTab(self.files_tab, "Files")
            self.files_tab.set_read_only(read_only)
        self.tabs.setCurrentIndex(0)
        layout.addWidget(self.tabs)

        buttons = QHBoxLayout()
        if read_only:
            set_form_read_only(self)
            close = QPushButton("Close")
            close.clicked.connect(self.accept)
            buttons.addStretch()
            add_record_export_button(
                self, buttons, self.name.text().strip() or "Reagent", self.values
            )
            buttons.addWidget(close)
        else:
            buttons.addStretch()
            add_record_export_button(
                self, buttons, self.name.text().strip() or "Reagent", self.values
            )
            close = QPushButton("Close")
            close.clicked.connect(self.reject)
            save = QPushButton("Save")
            save.setObjectName("primary")
            save.clicked.connect(self.validate_and_accept)
            buttons.addWidget(close)
            buttons.addWidget(save)
        self.button_layout.addLayout(buttons)

    def values(self) -> dict[str, str]:
        values = {"name": self.name.text().strip()}
        for key, field in self.fields.items():
            values[key] = field_value(field)
        if "physical_state" in values:
            values["physical_state"] = self._form_fields[0].currentText().strip()
        if "storage_temperature" in values:
            values["storage_temperature"] = self._temperature_fields[0].text().strip()
        (
            values["ph_min"],
            values["ph_max"],
            values["ph"],
        ) = self.ph_editor.stored_values()
        return values

    def validate_and_accept(self) -> None:
        if not self.name.text().strip():
            self.error_label.setText("Name is required.")
            self.error_label.show()
            self.name.setFocus()
            return
        if not self.ph_editor.is_valid():
            self.error_label.setText(
                "Enter a pH value between 0 and 14, or a valid pH range."
            )
            self.error_label.show()
            return
        self.accept()

    def open_safety_sheet(self) -> None:
        value = self.fields["sds_path"].text().strip()
        if not value:
            return
        url = QUrl(value) if "://" in value else QUrl.fromLocalFile(value)
        if not QDesktopServices.openUrl(url):
            QMessageBox.warning(self, "Could not open Safety Data Sheet", value)


class MixtureDialog(FormDialog):
    DETAIL_GROUPS = {
        "Storage": [
            ("storage_conditions", "Storage conditions", True),
            ("light_sensitivity", "Light sensitivity", False),
            ("moisture_sensitivity", "Moisture sensitivity", False),
            ("air_sensitivity", "Air sensitivity", False),
            ("inert_atmosphere", "Requires vacuum", False),
            ("shelf_life", "Shelf life", False),
            ("storage_compatibility", "Storage compatibility / incompatibilities", True),
            ("storage_notes", "Notes", True),
        ],
        "Safety": [
            ("safety_notes", "Notes", True),
        ],
    }

    def __init__(
        self, database: Database, mixture: dict | None = None,
        read_only: bool = False,
    ) -> None:
        super().__init__("Edit Mixture" if mixture else "New Mixture")
        self.database = database
        self.mixture = mixture or {}
        layout = self.body_layout
        layout.addWidget(self.error_label)
        self.name = QLineEdit(self.mixture.get("name", ""))
        self.description = QPlainTextEdit(self.mixture.get("description", ""))
        self.formula = QLineEdit(self.mixture.get("formula", ""))
        self.concentration = QLineEdit(self.mixture.get("concentration", ""))
        self.state = QComboBox()
        self.state.addItems(
            ["Solid", "Liquid", "Gas", "Powder", "Solution",
             "Suspension", "Gel", "Other"]
        )
        saved_form = self.mixture.get("physical_state", "")
        if saved_form and self.state.findText(saved_form) < 0:
            self.state.addItem(saved_form)
        self.state.setCurrentText(saved_form)
        self.storage_temperature = QLineEdit(self.mixture.get("storage_temperature", ""))
        self.storage_temperature.setValidator(
            QDoubleValidator(-273.15, 1000, 3, self.storage_temperature)
        )
        self.storage_temperature.setPlaceholderText("Temperature in °C")
        self.storage_location = QLineEdit(self.mixture.get("storage_location", ""))
        self.temperature_storage = QLineEdit(self.mixture.get("storage_temperature", ""))
        self.temperature_storage.setValidator(
            QDoubleValidator(-273.15, 1000, 3, self.temperature_storage)
        )
        self.temperature_storage.setPlaceholderText("Temperature in °C")
        self.storage_temperature.textChanged.connect(self.temperature_storage.setText)
        self.temperature_storage.textChanged.connect(self.storage_temperature.setText)
        self.state_chemical = QComboBox()
        self.state_chemical.addItems(
            ["Solid", "Liquid", "Gas", "Powder", "Solution", "Suspension", "Gel", "Other"]
        )
        if saved_form and self.state_chemical.findText(saved_form) < 0:
            self.state_chemical.addItem(saved_form)
        self.state_chemical.setCurrentText(self.mixture.get("physical_state", ""))
        self.state.currentTextChanged.connect(self.state_chemical.setCurrentText)
        self.state_chemical.currentTextChanged.connect(self.state.setCurrentText)
        self.batch_amount = QDoubleSpinBox()
        self.batch_amount.setRange(0.001, 1_000_000_000)
        self.batch_amount.setDecimals(4)
        self.batch_amount.setValue(float(self.mixture.get("batch_amount") or 100))
        self.batch_unit = QComboBox()
        self.batch_unit.addItems(["mL", "L", "uL", "g", "mg", "kg", "unit"])
        saved_batch_unit = self.mixture.get("batch_unit") or "mL"
        if saved_batch_unit and self.batch_unit.findText(saved_batch_unit) < 0:
            self.batch_unit.addItem(saved_batch_unit)
        self.batch_unit.setCurrentText(saved_batch_unit)
        self.target = self.batch_amount
        self.target_unit = self.batch_unit
        self.extra_fields: dict[
            str, QCheckBox | QComboBox | QDoubleSpinBox | QLineEdit | QPlainTextEdit
        ] = {}
        self.details_tabs = QTabWidget()
        general_page = QWidget()
        general_form = QFormLayout(general_page)
        add_required_row(general_form, "Name", self.name)
        self.aliases = TagLineEdit()
        self.aliases.setText(str(self.mixture.get("alternative_names") or ""))
        general_form.addRow("Aliases", self.aliases)
        general_form.addRow("Form", self.state)
        general_form.addRow("Storage temperature", self.storage_temperature)
        general_form.addRow("Description", self.description)
        self.tags = TagLineEdit(database.existing_tags)
        self.tags.setText(str(self.mixture.get("tags") or ""))
        general_form.addRow("Tags", self.tags)
        general_notes = QPlainTextEdit(
            str(self.mixture.get("general_notes") or self.mixture.get("internal_notes") or "")
        )
        self.extra_fields["general_notes"] = general_notes
        general_form.addRow("Notes", general_notes)
        add_record_metadata_rows(general_form, self.mixture)
        self.details_tabs.addTab(general_page, "General")
        chemical_page = QWidget()
        chemical_form = QFormLayout(chemical_page)
        self.molecular_weight = QLineEdit(str(self.mixture.get("molecular_weight") or ""))
        self.molecular_weight.setValidator(
            QDoubleValidator(0, 1_000_000_000, 6, self.molecular_weight)
        )
        self.manufacturer = QLineEdit(str(self.mixture.get("manufacturer") or ""))
        self.supplier = QLineEdit(str(self.mixture.get("supplier") or ""))
        self.catalog_number = QLineEdit(str(self.mixture.get("catalog_number") or ""))
        self.product_url = QLineEdit(str(self.mixture.get("product_url") or ""))
        self.chemical_notes = QPlainTextEdit(str(self.mixture.get("chemical_notes") or ""))
        self.ph_editor = PhRangeEditor(self.mixture)
        self.chemical_ph_editor = PhRangeEditor(self.mixture)
        self.has_ph = self.ph_editor.has_ph
        self.ph_min = self.ph_editor.minimum
        self.ph_max = self.ph_editor.maximum
        self.ph_mode = self.ph_editor.mode
        chemical_form.addRow("Chemical formula", self.formula)
        chemical_form.addRow("Molecular weight", self.molecular_weight)
        chemical_form.addRow("Vendor / supplier / manufacturer", self.manufacturer)
        chemical_form.addRow("Supplier", self.supplier)
        chemical_form.addRow("Catalog number", self.catalog_number)
        chemical_form.addRow("Item page link", self.product_url)
        chemical_form.addRow("Notes", self.chemical_notes)
        chemical_form.addRow("Form", self.state_chemical)
        chemical_form.addRow("pH", self.chemical_ph_editor)
        self.details_tabs.addTab(chemical_page, "Chemical")
        storage_page = QWidget()
        storage_form = QFormLayout(storage_page)
        storage_form.addRow("Storage temperature", self.temperature_storage)
        for group, definitions in self.DETAIL_GROUPS.items():
            target_form = storage_form if group == "Storage" else None
            for key, label, multiline in definitions:
                default = str(self.mixture.get(key) or "")
                if key in BOOLEAN_FIELDS:
                    field = ToggleCheckBox("Yes")
                    field.setChecked(is_enabled_value(self.mixture.get(key)))
                elif key == "inert_atmosphere":
                    field = ToggleCheckBox("Yes")
                    field.setChecked(is_enabled_value(self.mixture.get(key)))
                else:
                    field = QPlainTextEdit(default) if multiline else QLineEdit(default)
                self.extra_fields[key] = field
                if target_form is not None:
                    target_form.addRow(label, field)
            if group == "Storage":
                self.details_tabs.addTab(storage_page, "Storage")
            else:
                safety_page = QWidget()
                safety_form = QFormLayout(safety_page)
                self.sds_path = FileLinkLineEdit(str(self.mixture.get("sds_path") or ""))
                sds_row = QHBoxLayout()
                sds_row.addWidget(self.sds_path, 1)
                browse = QPushButton("Browse…")
                browse.clicked.connect(
                    lambda: self.sds_path.setText(
                        QFileDialog.getOpenFileName(
                            self, "Choose Safety Data Sheet", self.sds_path.text()
                        )[0] or self.sds_path.text()
                    )
                )
                sds_row.addWidget(browse)
                self.open_sds = QPushButton("Open sheet")
                self.open_sds.setEnabled(bool(self.sds_path.text().strip()))
                self.sds_path.textChanged.connect(
                    lambda text: self.open_sds.setEnabled(bool(text.strip()))
                )
                self.open_sds.clicked.connect(self.open_safety_sheet)
                sds_row.addWidget(self.open_sds)
                safety_form.addRow("Safety Data Sheet", sds_row)
                for key, label, _multiline in definitions:
                    safety_form.addRow(label, self.extra_fields[key])
                self.details_tabs.addTab(safety_page, "Safety")
        layout.addWidget(self.details_tabs)

        components_page = QWidget()
        components_layout = QVBoxLayout(components_page)
        final_row = QHBoxLayout()
        final_row.addWidget(QLabel("Final volume / mass"))
        final_row.addWidget(self.batch_amount)
        final_row.addWidget(self.batch_unit)
        final_row.addWidget(QLabel("Concentration"))
        final_row.addWidget(self.concentration, 1)
        components_layout.addLayout(final_row)
        components_layout.addWidget(self.ph_editor)
        self.details_tabs.addTab(components_page, "Components")
        components_layout.addWidget(QLabel("Add components or note-only preparation steps in order."))
        def sync_chemical_to_components() -> None:
            if getattr(self, "_syncing_ph", False):
                return
            self._syncing_ph = True
            self.has_ph.setChecked(self.chemical_ph_editor.has_ph.isChecked())
            self.ph_mode.setCurrentIndex(
                self.ph_mode.findData(self.chemical_ph_editor.mode.currentData())
            )
            self.ph_min.setText(self.chemical_ph_editor.minimum.text())
            self.ph_max.setText(self.chemical_ph_editor.maximum.text())
            self._syncing_ph = False

        def sync_components_to_chemical() -> None:
            if getattr(self, "_syncing_ph", False):
                return
            self._syncing_ph = True
            self.chemical_ph_editor.has_ph.setChecked(self.has_ph.isChecked())
            self.chemical_ph_editor.mode.setCurrentIndex(
                self.chemical_ph_editor.mode.findData(self.ph_mode.currentData())
            )
            self.chemical_ph_editor.minimum.setText(self.ph_min.text())
            self.chemical_ph_editor.maximum.setText(self.ph_max.text())
            self._syncing_ph = False

        for control in (
            self.chemical_ph_editor.has_ph,
            self.chemical_ph_editor.mode,
            self.chemical_ph_editor.minimum,
            self.chemical_ph_editor.maximum,
        ):
            control.toggled.connect(sync_chemical_to_components) if isinstance(control, ToggleCheckBox) else control.currentIndexChanged.connect(sync_chemical_to_components) if isinstance(control, QComboBox) else control.textChanged.connect(sync_chemical_to_components)
        for control in (
            self.has_ph, self.ph_mode, self.ph_min, self.ph_max
        ):
            control.toggled.connect(sync_components_to_chemical) if isinstance(control, ToggleCheckBox) else control.currentIndexChanged.connect(sync_components_to_chemical) if isinstance(control, QComboBox) else control.textChanged.connect(sync_components_to_chemical)
        available_records = {
            kind: [
                dict(record) for record in database.fetchall(
                    f"SELECT id, name, physical_state, archived FROM "
                    f"{'reagents' if kind == 'reagent' else 'mixtures'} "
                    "ORDER BY name COLLATE NOCASE"
                )
                if not (
                    kind == "mixture"
                    and int(record["id"]) == self.mixture.get("id")
                )
            ]
            for kind in ("reagent", "mixture")
        }
        saved_steps = (
            [dict(component) for component in database.mixture_components(self.mixture["id"])]
            if self.mixture.get("id") else []
        )
        self.steps_editor = MixtureStepsEditor(
            available_records, saved_steps, self, self.mixture.get("id")
        )
        components_layout.addWidget(self.steps_editor, 1)
        self.details_tabs.setCurrentIndex(0)
        self.files_tab = EntityFilesTab(
            database,
            "mixture",
            self.mixture.get("id"),
            {"sds_path": ("Safety Data Sheet", self.sds_path.text)},
        )
        self.details_tabs.addTab(self.files_tab, "Files")
        self.files_tab.set_read_only(read_only)
        buttons = QHBoxLayout()
        if read_only:
            set_form_read_only(self)
            self.files_tab.set_read_only(True)
            close = QPushButton("Close")
            close.clicked.connect(self.accept)
            buttons.addStretch()
            add_record_export_button(
                self, buttons, self.name.text().strip() or "Mixture",
                self.export_values,
            )
            buttons.addWidget(close)
        else:
            buttons.addStretch()
            add_record_export_button(
                self, buttons, self.name.text().strip() or "Mixture",
                self.export_values,
            )
            close = QPushButton("Close")
            close.clicked.connect(self.reject)
            save = QPushButton("Save")
            save.setObjectName("primary")
            save.clicked.connect(self.validate_and_accept)
            buttons.addWidget(close)
            buttons.addWidget(save)
        self.button_layout.addLayout(buttons)

    def open_safety_sheet(self) -> None:
        value = self.sds_path.text().strip()
        if not value:
            return
        url = QUrl(value) if "://" in value else QUrl.fromLocalFile(value)
        if not QDesktopServices.openUrl(url):
            QMessageBox.warning(self, "Could not open Safety Data Sheet", value)

    def validate_and_accept(self) -> None:
        name = self.name.text().strip()
        if not name:
            self.error_label.setText("Name is required.")
            self.error_label.show()
            return
        if self.has_ph.isChecked():
            if not self.ph_editor.is_valid():
                self.error_label.setText(
                    "Enter a pH value between 0 and 14, or a valid pH range."
                )
                self.error_label.show()
                return
        components = self.component_values()
        if sum(component["component_type"] != "note" for component in components) < 2:
            self.error_label.setText("A mixture must contain at least two components.")
            self.error_label.show()
            return
        try:
            scale_batch_amount(
                self.target.value(), self.target_unit.currentText(),
                self.batch_amount.value(), self.batch_unit.currentText(),
            )
        except ValueError as error:
            self.error_label.setText(str(error))
            self.error_label.show()
            return
        if self.database.mixture_components_would_cycle(
            self.mixture.get("id"), components
        ):
            self.error_label.setText(
                "This composition would create a circular mixture dependency. "
                "Remove the component that leads back to this mixture."
            )
            self.error_label.show()
            return
        self.accept()

    def component_values(self) -> list[dict]:
        return self.steps_editor.values()

    def export_values(self) -> dict:
        return {
            "name": self.name.text().strip(),
            "description": self.description.toPlainText().strip(),
            **{
                key: field_value(field)
                for key, field in self.extra_fields.items()
            },
            "formula": self.formula.text().strip(),
            "concentration": self.concentration.text().strip(),
            "form": self.state.currentText(),
            "storage_temperature": self.storage_temperature.text().strip(),
            "tags": self.tags.text().strip(),
            "components": self.component_values(),
        }

class ReagentsPage(QWidget):
    def __init__(self, database: Database) -> None:
        super().__init__()
        self.database = database
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)

        title = QLabel("Compounds")
        title.setObjectName("section_title")
        self.title_label = title
        layout.addWidget(title)
        subtitle = QLabel("Manage chemical materials and composition hierarchies")
        subtitle.setObjectName("subtitle")
        layout.addWidget(subtitle)

        self.show_reagents = QToolButton()
        self.show_reagents.setText("Reagents")
        self.show_reagents.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.show_reagents.setCheckable(True)
        self.show_reagents.setMinimumHeight(44)
        self.show_reagents.setChecked(True)
        self.show_mixtures = QToolButton()
        self.show_mixtures.setText("Mixtures")
        self.show_mixtures.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.show_mixtures.setCheckable(True)
        self.show_mixtures.setMinimumHeight(44)
        self.show_mixtures.setChecked(True)
        self.show_reagents.toggled.connect(self.refresh)
        self.show_mixtures.toggled.connect(self.refresh)
        actions = QHBoxLayout()
        actions.addWidget(self.show_reagents)
        actions.addWidget(self.show_mixtures)
        actions.addSpacing(12)
        actions.addStretch()
        history_button = QPushButton("Version history")
        history_button.clicked.connect(self.show_history)
        actions.addWidget(history_button)
        new_reagent_button = QPushButton("+ New reagent")
        new_reagent_button.setObjectName("primary")
        self.new_reagent_button = new_reagent_button
        new_reagent_button.clicked.connect(
            lambda: self.create_compound("reagent")
        )
        actions.addWidget(new_reagent_button)
        new_mixture_button = QPushButton("+ New mixture")
        new_mixture_button.setObjectName("primary")
        self.new_mixture_button = new_mixture_button
        new_mixture_button.clicked.connect(
            lambda: self.create_compound("mixture")
        )
        actions.addWidget(new_mixture_button)
        layout.addLayout(actions)

        self.column_keys: list[str] = []
        self.column_headers: list[str] = []
        self.column_group_indexes: dict[str, list[int]] = {}
        for group, definitions in ReagentDialog.FIELD_GROUPS.items():
            indexes = []
            for key, label, _multiline in definitions:
                if key in self.column_keys:
                    continue
                self.column_keys.append(key)
                self.column_headers.append(label)
                indexes.append(len(self.column_headers) - 1)
            self.column_group_indexes[group] = indexes
        available_keys = set(self.column_keys)
        for group, definitions in MixtureDialog.DETAIL_GROUPS.items():
            indexes = []
            for key, label, _multiline in definitions:
                if key in available_keys:
                    continue
                available_keys.add(key)
                self.column_keys.append(key)
                self.column_headers.append(label)
                indexes.append(len(self.column_headers) - 1)
            if indexes:
                self.column_group_indexes[f"Mixture {group}"] = indexes
        self.table = SearchTable(
            self.column_headers,
            self.column_group_indexes,
            {"Name", "Aliases", "Form", "Storage temperature", "Description",
             "Tags", "Notes"},
        )
        add_table_export_button(self, actions, self.table.table, "Compounds")
        self.table.table.cellDoubleClicked.connect(self.show_selected_details)
        edit_button = QPushButton("Edit selected")
        edit_button.clicked.connect(self.edit_selected)
        actions.insertWidget(actions.count() - 1, edit_button)
        delete_button = QPushButton("Archive selected")
        delete_button.setObjectName("danger")
        delete_button.setToolTip(
            "Move the selected record to Archived, where it can be restored."
        )
        delete_button.clicked.connect(self.archive_selected)
        actions.insertWidget(actions.count() - 1, delete_button)
        trash_button = QPushButton("Move to Trash")
        trash_button.clicked.connect(self.trash_selected)
        actions.insertWidget(actions.count() - 1, trash_button)
        layout.addWidget(self.table)
        self.refresh()

    def refresh(self) -> None:
        rows = []
        show_reagents = self.show_reagents.isChecked()
        show_mixtures = self.show_mixtures.isChecked()
        visible_types = {"reagent", "mixture"}
        if show_reagents != show_mixtures:
            visible_types = {"reagent" if show_reagents else "mixture"}
        for entity_type, table_name in (
            ("reagent", "reagents"),
            ("mixture", "mixtures"),
        ):
            if entity_type in visible_types:
                rows.extend(
                    (entity_type, dict(row))
                    for row in self.database.fetchall(
                        f"SELECT * FROM {table_name} WHERE archived=0"
                    )
                )
        rows.sort(key=lambda item: item[1]["name"].casefold())
        total_count = self.database.fetchone(
            "SELECT (SELECT count(*) FROM reagents WHERE archived=0) + "
            "(SELECT count(*) FROM mixtures WHERE archived=0) AS total"
        )["total"]
        self.title_label.setText(f"Compounds ({total_count})")
        self.table.set_rows([
            [row.get(key, "") for key in self.column_keys]
            for _, row in rows
        ])
        for index, (entity_type, row) in enumerate(rows):
            for column in range(self.table.table.columnCount()):
                self.table.table.item(index, column).setData(
                    Qt.ItemDataRole.UserRole, (entity_type, row["id"])
                )

    def create_compound(self, entity_type: str | None = None) -> None:
        if entity_type is not None:
            if entity_type not in {"reagent", "mixture"}:
                raise ValueError(f"Unsupported compound type: {entity_type}")
        elif self.show_mixtures.isChecked() != self.show_reagents.isChecked():
            entity_type = "mixture" if self.show_mixtures.isChecked() else "reagent"
        else:
            entity_label, accepted = QInputDialog.getItem(
                self, "New compound", "Create a:", ["Reagent", "Mixture"], 0, False
            )
            if not accepted:
                return
            entity_type = "mixture" if entity_label == "Mixture" else "reagent"
        if entity_type == "mixture":
            dialog = MixtureDialog(self.database)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.save_mixture_dialog(dialog)
        else:
            dialog = ReagentDialog(database=self.database)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                values = dialog.values()
                columns = list(values)
                cursor = self.database.execute(
                    f"INSERT INTO reagents ({', '.join(columns)}) "
                    f"VALUES ({', '.join('?' for _ in columns)})",
                    tuple(values[column] for column in columns),
                )
                reagent_id = self.database.inserted_id(cursor)
                self.database.audit(
                    "reagent", reagent_id, "created", values["name"],
                    after=self.database.snapshot_row("reagents", reagent_id),
                )
                save_entity_files(self, dialog.files_tab, "reagent", reagent_id)
        self.refresh()

    def edit_selected(self) -> None:
        row = self.table.table.currentRow()
        if row < 0:
            return
        name_item = self.table.table.item(row, 0)
        if not name_item:
            return
        selected = name_item.data(Qt.ItemDataRole.UserRole)
        if not selected:
            return
        entity_type, entity_id = selected
        if entity_type == "mixture":
            mixture = self.database.fetchone("SELECT * FROM mixtures WHERE id=?", (entity_id,))
            if mixture:
                dialog = MixtureDialog(self.database, dict(mixture))
                if dialog.exec() == QDialog.DialogCode.Accepted:
                    self.save_mixture_dialog(dialog, mixture["id"])
        else:
            reagent = self.database.fetchone("SELECT * FROM reagents WHERE id=?", (entity_id,))
            if reagent:
                dialog = ReagentDialog(dict(reagent), self.database)
                if dialog.exec() == QDialog.DialogCode.Accepted:
                    self.database.create_reagent_version(reagent["id"])
                    before = dict(reagent)
                    values = dialog.values()
                    columns = [column for column in values if column != "name"]
                    self.database.execute(
                        f"UPDATE reagents SET name=?, "
                        f"{', '.join(f'{column}=?' for column in columns)}, "
                        "version=version+1, modified_at=CURRENT_TIMESTAMP WHERE id=?",
                        (values["name"], *(values[column] for column in columns), reagent["id"]),
                    )
                    save_entity_files(
                        self, dialog.files_tab, "reagent", reagent["id"]
                    )
                    self.database.audit(
                        "reagent", reagent["id"], "updated", values["name"],
                        before=before,
                        after=self.database.snapshot_row("reagents", reagent["id"]),
                    )
                    self.refresh()

    def save_mixture_dialog(self, dialog: MixtureDialog, mixture_id: int | None = None) -> None:
        ph_min, ph_max, ph = dialog.ph_editor.stored_values()
        values = {
            "name": dialog.name.text(),
            "description": dialog.description.toPlainText().strip(),
            "alternative_names": dialog.aliases.text().strip(),
            "formula": dialog.formula.text().strip(),
            "concentration": dialog.concentration.text().strip(),
            "physical_state": dialog.state.currentText().strip(),
            "storage_temperature": dialog.storage_temperature.text().strip(),
            "storage_location": dialog.storage_location.text().strip(),
            "batch_amount": dialog.batch_amount.value(),
            "batch_unit": dialog.batch_unit.currentText(),
            "molecular_weight": dialog.molecular_weight.text().strip(),
            "manufacturer": dialog.manufacturer.text().strip(),
            "supplier": dialog.supplier.text().strip(),
            "catalog_number": dialog.catalog_number.text().strip(),
            "product_url": dialog.product_url.text().strip(),
            "chemical_notes": dialog.chemical_notes.toPlainText().strip(),
            "has_ph": "Yes" if dialog.has_ph.isChecked() else "No",
            "ph_min": ph_min,
            "ph_max": ph_max,
            "ph": ph,
            "tags": dialog.tags.text().strip(),
            "sds_path": dialog.sds_path.text().strip(),
        }
        for key, field in dialog.extra_fields.items():
            values[key] = field_value(field)
        values["internal_notes"] = values.get("general_notes", "")
        values = {**dialog.mixture, **values}
        try:
            saved_id = self.database.save_mixture(
                mixture_id, values, dialog.component_values()
            )
        except (ValueError, TypeError) as error:
            QMessageBox.critical(self, "Mixture was not saved", str(error))
            return
        save_entity_files(self, dialog.files_tab, "mixture", saved_id)
        self.refresh()

    def show_selected_details(self, row: int, _column: int) -> None:
        if not self.table.double_click_to_view:
            return
        item = self.table.table.item(row, 0)
        if item is None:
            return
        selected = item.data(Qt.ItemDataRole.UserRole)
        if selected:
            entity_type, entity_id = selected
            EntityDetailsDialog(self.database, entity_type, entity_id).exec()

    def show_history(self) -> None:
        row = self.table.table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Version history", "Select a reagent or mixture first.")
            return
        item = self.table.table.item(row, 0)
        if item is None:
            return
        selected = item.data(Qt.ItemDataRole.UserRole)
        if not selected:
            return
        entity_type, entity_id = selected
        is_mixture = entity_type == "mixture"
        version_table = "mixture_versions" if is_mixture else "reagent_versions"
        id_column = "mixture_id" if is_mixture else "reagent_id"
        versions = self.database.fetchall(
            f"SELECT version, snapshot_json, created_at, created_by "
            f"FROM {version_table} "
            f"WHERE {id_column}=? ORDER BY version DESC",
            (entity_id,),
        )
        if not versions:
            QMessageBox.information(self, "Version history", "No earlier versions are available.")
            return
        VersionHistoryDialog(
            self.database,
            entity_type,
            entity_id,
            item.text(),
            versions,
            lambda version: self._revert_history(entity_type, entity_id, version),
        ).exec()

    def _revert_history(
        self, entity_type: str, entity_id: int, version: int
    ) -> None:
        self.database.revert_entity_version(entity_type, entity_id, version)
        self.refresh()

    def archive_selected(self) -> None:
        row = self.table.table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Archive compound", "Select a reagent or mixture first.")
            return
        item = self.table.table.item(row, 0)
        if item is None:
            return
        selected = item.data(Qt.ItemDataRole.UserRole)
        if not selected:
            return
        entity_type, entity_id = selected
        if confirm_archive_entity(
            self, self.database, entity_type, entity_id, item.text()
        ):
            self.refresh()

    def trash_selected(self) -> None:
        row = self.table.table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Move to Trash", "Select a reagent or mixture first.")
            return
        item = self.table.table.item(row, 0)
        if item is None:
            return
        selected = item.data(Qt.ItemDataRole.UserRole)
        if not selected:
            return
        entity_type, entity_id = selected
        if confirm_trash_entity(
            self, self.database, entity_type, entity_id, item.text()
        ):
            self.refresh()

class ProtocolDialog(FormDialog):
    def __init__(
        self, protocol: dict | None = None, database: Database | None = None,
        read_only: bool = False,
    ) -> None:
        super().__init__("Edit Protocol" if protocol else "New Protocol")
        protocol = protocol or {}
        self.database = database
        layout = self.body_layout
        layout.addWidget(self.error_label)
        self.tabs = QTabWidget()
        general_page = QWidget()
        general_form = QFormLayout(general_page)
        self.name = QLineEdit(protocol.get("name", ""))
        self.description = QPlainTextEdit(protocol.get("description", ""))
        self.description.setMinimumHeight(80)
        self.equipment = QPlainTextEdit(protocol.get("equipment", ""))
        self.requires_booking = ToggleCheckBox("Yes")
        self.requires_booking.setChecked(is_enabled_value(protocol.get("requires_booking")))
        self.estimated_duration = QLineEdit(protocol.get("estimated_duration", ""))
        self.author = QLineEdit(protocol.get("author", ""))
        self.tags = TagLineEdit(database.existing_tags if database else (lambda: []))
        self.tags.setText(protocol.get("tags", ""))
        add_required_row(general_form, "Name", self.name)
        add_required_row(general_form, "Description", self.description)
        general_form.addRow("Equipment", self.equipment)
        general_form.addRow("Requires booking", self.requires_booking)
        general_form.addRow("Estimated duration", self.estimated_duration)
        general_form.addRow("Author", self.author)
        general_form.addRow("Tags", self.tags)
        add_record_metadata_rows(general_form, protocol)
        self.purpose = QPlainTextEdit(protocol.get("purpose", ""))
        self.materials = QPlainTextEdit(protocol.get("materials", ""))
        self.safety = QPlainTextEdit(protocol.get("safety", ""))
        self.format = QComboBox()
        self.format.addItem("Steps", "steps")
        self.format.addItem("Text", "markdown")
        if protocol.get("protocol_format"):
            self.format.setCurrentIndex(self.format.findData(protocol["protocol_format"]))
        self.difficulty = QComboBox()
        self.difficulty.addItems(["Beginner", "Intermediate", "Advanced"])
        if protocol.get("difficulty") and self.difficulty.findText(protocol["difficulty"]) < 0:
            self.difficulty.addItem(protocol["difficulty"])
        self.difficulty.setCurrentText(protocol.get("difficulty", ""))
        self.tabs.addTab(general_page, "General")
        steps_page = QWidget()
        steps_layout = QVBoxLayout(steps_page)
        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("Content mode"))
        mode_row.addWidget(self.format)
        mode_row.addStretch()
        steps_layout.addLayout(mode_row)
        self.content_panel = QWidget()
        self.content_area = QVBoxLayout(self.content_panel)
        self.content = QPlainTextEdit(protocol.get("content", ""))
        self.markdown_preview = QTextBrowser()
        self.markdown_preview.setOpenExternalLinks(True)
        self.content_stack = QStackedWidget()
        self.content_stack.addWidget(self.content)
        self.content_stack.addWidget(self.markdown_preview)
        mode_buttons = QHBoxLayout()
        edit_markdown = QPushButton("Edit")
        preview_markdown = QPushButton("Preview")
        edit_markdown.clicked.connect(lambda: self.content_stack.setCurrentIndex(0))
        preview_markdown.clicked.connect(self.show_markdown_preview)
        mode_buttons.addWidget(edit_markdown)
        mode_buttons.addWidget(preview_markdown)
        mode_buttons.addStretch()
        self.content_area.addLayout(mode_buttons)
        self.content_area.addWidget(self.content_stack)
        self.content_label = QLabel("Text content")
        steps_layout.addWidget(self.content_label)
        steps_layout.addWidget(self.content_panel)
        self.steps = QTableWidget(1, 10)
        configure_wrapped_header(self.steps)
        self.steps.setHorizontalHeaderLabels(
            ["Instructions", "Equipment", "Requires booking", "Duration",
             "Reagent used", "How much", "Unit", "Temperature", "Notes", "Warnings"]
        )
        initial_booking = QTableWidgetItem()
        initial_booking.setFlags(initial_booking.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        initial_booking.setCheckState(Qt.CheckState.Unchecked)
        self.steps.setItem(0, 2, initial_booking)
        self.steps.setMinimumHeight(150)
        self.steps_label = QLabel("Steps")
        steps_layout.addWidget(self.steps_label)
        steps_layout.addWidget(self.steps)
        self.step_actions_widget = QWidget()
        step_actions = QHBoxLayout(self.step_actions_widget)
        for label, callback in (
            ("Add step", self.add_step),
            ("Duplicate step", self.duplicate_step),
            ("Remove step", self.remove_step),
            ("Move up", lambda: self.move_step(-1)),
            ("Move down", lambda: self.move_step(1)),
        ):
            button = QPushButton(label)
            button.clicked.connect(callback)
            step_actions.addWidget(button)
        steps_layout.addWidget(self.step_actions_widget)
        steps_layout.addWidget(QLabel("Linked materials and inventory"))
        self.reference_rows: list[dict] = []
        self.references_layout = QVBoxLayout()
        steps_layout.addLayout(self.references_layout)
        add_reference = QPushButton("Add reference")
        add_reference.clicked.connect(self.add_reference_row)
        steps_layout.addWidget(add_reference)
        self.tabs.addTab(steps_page, "Steps")
        self.files_tab = (
            EntityFilesTab(
                database, "protocol", protocol.get("id"), {}
            )
            if database else None
        )
        if self.files_tab is not None:
            self.tabs.addTab(self.files_tab, "Files")
        layout.addWidget(self.tabs)
        if protocol.get("id") and database:
            step_rows = database.fetchall(
                "SELECT * FROM protocol_steps WHERE protocol_id=? ORDER BY step_number",
                (protocol["id"],),
            )
            self.steps.setRowCount(max(1, len(step_rows)))
            for row_index, step in enumerate(step_rows):
                values = (
                    step["instructions"], step["equipment"], step["requires_booking"],
                    step["duration"], step["reagent_name"], step["reagent_quantity"],
                    step["reagent_unit"], step["temperature"], step["notes"], step["warnings"],
                )
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value or "")
                    if column == 2:
                        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                        item.setCheckState(
                            Qt.CheckState.Checked
                            if is_enabled_value(value) else Qt.CheckState.Unchecked
                        )
                        item.setText("")
                    self.steps.setItem(row_index, column, item)
            for reference in database.fetchall(
                "SELECT entity_type, entity_id FROM protocol_references "
                "WHERE protocol_id=? ORDER BY entity_type, entity_name",
                (protocol["id"],),
            ):
                self.add_reference_row(reference["entity_type"], reference["entity_id"])
        if not self.reference_rows:
            self.add_reference_row()
        self.format.currentTextChanged.connect(self.update_format_visibility)
        self.update_format_visibility()
        self.tabs.setCurrentIndex(0)
        buttons = QHBoxLayout()
        if read_only:
            set_form_read_only(self)
            close = QPushButton("Close")
            close.clicked.connect(self.accept)
            buttons.addStretch()
            add_record_export_button(
                self, buttons, self.name.text().strip() or "Protocol",
                self.export_values,
            )
            buttons.addWidget(close)
        else:
            buttons.addStretch()
            add_record_export_button(
                self, buttons, self.name.text().strip() or "Protocol",
                self.export_values,
            )
            close = QPushButton("Close")
            close.clicked.connect(self.reject)
            save = QPushButton("Save")
            save.setObjectName("primary")
            save.clicked.connect(self.validate_and_accept)
            buttons.addWidget(close)
            buttons.addWidget(save)
        self.button_layout.addLayout(buttons)

    def validate_and_accept(self) -> None:
        if not self.name.text().strip() or not self.description.toPlainText().strip():
            self.error_label.setText("Name and description are required.")
            self.error_label.show()
            return
        self.accept()

    def add_reference_row(
        self,
        _checked: bool = False,
        entity_type: str = "reagent",
        entity_id: int | None = None,
    ) -> None:
        if not self.database:
            return
        database = self.database
        row_layout = QHBoxLayout()
        type_combo = QComboBox()
        for label, value in (
            ("Reagent", "reagent"),
            ("Mixture", "mixture"),
            ("Inventory", "inventory"),
        ):
            type_combo.addItem(label, value)
        type_combo.setCurrentIndex(type_combo.findData(entity_type))
        entity_combo = QComboBox()
        view_button = QPushButton("View")
        remove_button = QPushButton("Remove")
        row = {"type": type_combo, "entity": entity_combo, "layout": row_layout}

        def update_entities() -> None:
            entity_combo.clear()
            table = {
                "reagent": "reagents",
                "mixture": "mixtures",
                "inventory": "inventory_items",
            }[type_combo.currentData()]
            entity_combo.addItem(f"(Select {type_combo.currentText().lower()})", None)
            for entity in database.fetchall(
                f"SELECT id, name FROM {table} WHERE archived=0 ORDER BY name"
            ):
                entity_combo.addItem(entity["name"], entity["id"])
            if entity_id is not None and type_combo.currentData() == entity_type:
                index = entity_combo.findData(entity_id)
                if index < 0:
                    archived = database.fetchone(
                        f"SELECT id, name FROM {table} WHERE id=? AND archived=1",
                        (entity_id,),
                    )
                    if archived is not None:
                        entity_combo.addItem(f"{archived['name']} (archived)", archived["id"])
                        index = entity_combo.count() - 1
                if index >= 0:
                    entity_combo.setCurrentIndex(index)

        def view_selected() -> None:
            selected_id = entity_combo.currentData()
            selected_type = type_combo.currentData()
            if selected_id is not None and selected_type != "inventory":
                EntityDetailsDialog(database, selected_type, selected_id).exec()

        def remove_row() -> None:
            self.reference_rows.remove(row)
            while row_layout.count():
                layout_item = row_layout.takeAt(0)
                widget = layout_item.widget() if layout_item else None
                if widget is not None:
                    widget.deleteLater()
            self.references_layout.removeItem(row_layout)

        type_combo.currentIndexChanged.connect(update_entities)
        view_button.clicked.connect(view_selected)
        remove_button.clicked.connect(remove_row)
        row_layout.addWidget(type_combo)
        row_layout.addWidget(entity_combo, 1)
        row_layout.addWidget(view_button)
        row_layout.addWidget(remove_button)
        self.reference_rows.append(row)
        self.references_layout.addLayout(row_layout)
        update_entities()

    def reference_values(self) -> list[dict]:
        values = []
        for row in self.reference_rows:
            entity_id = row["entity"].currentData()
            if entity_id is not None:
                values.append({
                    "entity_type": row["type"].currentData(),
                    "entity_id": entity_id,
                })
        return values

    def export_values(self) -> dict:
        steps = []
        for row in range(self.steps.rowCount()):
            step = {}
            for column, header in enumerate(
                ["instructions", "equipment", "requires_booking", "duration",
                 "reagent_name", "reagent_quantity", "reagent_unit", "temperature",
                 "notes", "warnings"]
            ):
                item = self.steps.item(row, column)
                if column == 2:
                    step[header] = (
                        item.checkState() == Qt.CheckState.Checked if item else False
                    )
                else:
                    step[header] = item.text() if item else ""
            steps.append(step)
        return {
            "name": self.name.text().strip(),
            "protocol_format": self.format.currentData(),
            "description": self.description.toPlainText().strip(),
            "equipment": self.equipment.toPlainText().strip(),
            "requires_booking": field_value(self.requires_booking),
            "estimated_duration": self.estimated_duration.text().strip(),
            "author": self.author.text().strip(),
            "tags": self.tags.text().strip(),
            "content": self.content.toPlainText().strip(),
            "steps": steps,
            "references": self.reference_values(),
        }

    def update_format_visibility(self, *_args) -> None:
        is_steps = self.format.currentData() == "steps"
        self.content_panel.setVisible(not is_steps)
        self.content_label.setVisible(not is_steps)
        self.steps.setVisible(is_steps)
        self.steps_label.setVisible(is_steps)
        self.step_actions_widget.setVisible(is_steps)

    def show_markdown_preview(self) -> None:
        self.markdown_preview.document().setMarkdown(self.content.toPlainText())
        self.content_stack.setCurrentIndex(1)

    def add_step(self) -> None:
        row = self.steps.rowCount()
        self.steps.insertRow(row)
        booking = QTableWidgetItem()
        booking.setFlags(booking.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        booking.setCheckState(Qt.CheckState.Unchecked)
        self.steps.setItem(row, 2, booking)
        self.steps.setCurrentCell(row, 0)

    def duplicate_step(self) -> None:
        row = self.steps.currentRow()
        if row < 0:
            return
        destination = row + 1
        self.steps.insertRow(destination)
        for column in range(self.steps.columnCount()):
            item = self.steps.item(row, column)
            if item:
                duplicate = QTableWidgetItem(item.text())
                if column == 2:
                    duplicate.setFlags(duplicate.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    duplicate.setCheckState(item.checkState())
                self.steps.setItem(destination, column, duplicate)
        self.steps.setCurrentCell(destination, 0)

    def remove_step(self) -> None:
        row = self.steps.currentRow()
        if row < 0:
            return
        if self.steps.rowCount() == 1:
            self.steps.clearContents()
            return
        self.steps.removeRow(row)

    def move_step(self, offset: int) -> None:
        source = self.steps.currentRow()
        destination = source + offset
        if source < 0 or not 0 <= destination < self.steps.rowCount():
            return
        source_items = [self.steps.takeItem(source, col) for col in range(self.steps.columnCount())]
        destination_items = [self.steps.takeItem(destination, col) for col in range(self.steps.columnCount())]
        for column in range(self.steps.columnCount()):
            self.steps.setItem(source, column, destination_items[column])
            self.steps.setItem(destination, column, source_items[column])
        self.steps.setCurrentCell(destination, 0)


class ProtocolsPage(QWidget):
    def __init__(self, database: Database) -> None:
        super().__init__()
        self.database = database
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        title = QLabel("Protocols")
        title.setObjectName("section_title")
        self.title_label = title
        layout.addWidget(title)
        subtitle = QLabel("Versioned step-by-step and Markdown protocols")
        subtitle.setObjectName("subtitle")
        layout.addWidget(subtitle)
        actions = QHBoxLayout()
        actions.addStretch()
        edit_button = QPushButton("Edit selected")
        edit_button.clicked.connect(self.edit_selected)
        actions.addWidget(edit_button)
        history_button = QPushButton("Version history")
        history_button.clicked.connect(self.show_history)
        actions.addWidget(history_button)
        archive_button = QPushButton("Archive selected")
        archive_button.setObjectName("danger")
        archive_button.setToolTip(
            "Move the selected protocol to Archived, where it can be restored."
        )
        archive_button.clicked.connect(self.archive_selected)
        actions.addWidget(archive_button)
        trash_button = QPushButton("Move to Trash")
        trash_button.clicked.connect(self.trash_selected)
        actions.addWidget(trash_button)
        new_button = QPushButton("+ New Protocol")
        new_button.setObjectName("primary")
        new_button.clicked.connect(self.create_protocol)
        actions.addWidget(new_button)
        layout.addLayout(actions)
        self.column_keys = [
            "name", "description", "equipment", "requires_booking",
            "estimated_duration", "author", "tags",
            "protocol_format", "version", "modified_at", "purpose", "materials",
            "safety", "difficulty", "content",
        ]
        self.column_headers = [
            "Name", "Description", "Equipment", "Requires booking",
            "Estimated duration", "Author", "Tags", "Format", "Version",
            "Modified", "Purpose", "Materials and reagents", "Safety",
            "Difficulty", "Protocol content",
        ]
        self.table = SearchTable(
            self.column_headers,
            {
                "General": list(range(7)),
                "Details": list(range(7, 14)),
                "Protocol content": [14],
            },
            {"Name", "Description", "Equipment", "Requires booking",
             "Estimated duration", "Author", "Tags"},
        )
        add_table_export_button(self, actions, self.table.table, "Protocols")
        self.table.table.cellDoubleClicked.connect(self.show_selected_details)
        layout.addWidget(self.table)
        self.refresh()

    def refresh(self) -> None:
        rows = self.database.fetchall(
            "SELECT * FROM protocols WHERE archived=0 ORDER BY modified_at DESC"
        )
        self.title_label.setText(f"Protocols ({len(rows)})")
        self.table.set_rows([
            [row[key] or "" for key in self.column_keys]
            for row in rows
        ])
        for index, row in enumerate(rows):
            for column in range(self.table.table.columnCount()):
                self.table.table.item(index, column).setData(Qt.ItemDataRole.UserRole, row["id"])

    def create_protocol(self) -> None:
        dialog = ProtocolDialog(database=self.database)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            cursor = self.database.execute(
                "INSERT INTO protocols "
                "(name, protocol_format, description, purpose, materials, equipment, safety, requires_booking, "
                "estimated_duration, difficulty, author, content, tags) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    dialog.name.text().strip(),
                    dialog.format.currentData(),
                    dialog.description.toPlainText().strip(),
                    dialog.purpose.toPlainText().strip(),
                    dialog.materials.toPlainText().strip(),
                    dialog.equipment.toPlainText().strip(),
                    dialog.safety.toPlainText().strip(),
                    "Yes" if dialog.requires_booking.isChecked() else "No",
                    dialog.estimated_duration.text().strip(),
                    dialog.difficulty.currentText().strip(),
                    dialog.author.text().strip(),
                    dialog.content.toPlainText().strip(),
                    dialog.tags.text().strip(),
                ),
            )
            protocol_id = self.database.inserted_id(cursor)
            self.save_steps(protocol_id, dialog)
            self.database.replace_protocol_references(
                protocol_id, dialog.reference_values()
            )
            self.database.audit(
                "protocol", protocol_id, "created", dialog.name.text().strip(),
                after=self.database.capture_entity_snapshot("protocol", protocol_id),
            )
            save_entity_files(
                self, dialog.files_tab, "protocol", protocol_id
            )
            self.refresh()

    def edit_selected(self) -> None:
        row = self.table.table.currentRow()
        if row < 0:
            return
        protocol_id = self.table.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        protocol = self.database.fetchone("SELECT * FROM protocols WHERE id=?", (protocol_id,))
        if not protocol:
            return
        dialog = ProtocolDialog(dict(protocol), self.database)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            before = self.database.capture_entity_snapshot("protocol", protocol_id)
            self.database.create_protocol_version(protocol["id"])
            self.database.execute(
                "UPDATE protocols SET name=?, protocol_format=?, description=?, purpose=?, materials=?, "
                "equipment=?, safety=?, requires_booking=?, estimated_duration=?, difficulty=?, author=?, "
                "content=?, tags=?, "
                "version=version+1, modified_at=CURRENT_TIMESTAMP WHERE id=?",
                (
                    dialog.name.text().strip(),
                    dialog.format.currentData(),
                    dialog.description.toPlainText().strip(),
                    dialog.purpose.toPlainText().strip(),
                    dialog.materials.toPlainText().strip(),
                    dialog.equipment.toPlainText().strip(),
                    dialog.safety.toPlainText().strip(),
                    "Yes" if dialog.requires_booking.isChecked() else "No",
                    dialog.estimated_duration.text().strip(),
                    dialog.difficulty.currentText().strip(),
                    dialog.author.text().strip(),
                    dialog.content.toPlainText().strip(),
                    dialog.tags.text().strip(),
                    protocol["id"],
                ),
            )
            self.save_steps(protocol["id"], dialog)
            self.database.replace_protocol_references(
                protocol["id"], dialog.reference_values()
            )
            save_entity_files(
                self, dialog.files_tab, "protocol", protocol["id"]
            )
            self.database.audit(
                "protocol", protocol["id"], "updated",
                f"Version {protocol['version']} -> {protocol['version'] + 1}",
                before=before,
                after=self.database.capture_entity_snapshot("protocol", protocol_id),
            )
            self.refresh()

    def show_selected_details(self, row: int, _column: int) -> None:
        if not self.table.double_click_to_view:
            return
        item = self.table.table.item(row, 0)
        if item is None:
            return
        protocol_id = item.data(Qt.ItemDataRole.UserRole)
        if protocol_id is not None:
            EntityDetailsDialog(self.database, "protocol", protocol_id).exec()

    def show_history(self) -> None:
        row = self.table.table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Version history", "Select a protocol first.")
            return
        item = self.table.table.item(row, 0)
        if item is None:
            return
        protocol_id = item.data(Qt.ItemDataRole.UserRole)
        versions = self.database.fetchall(
            "SELECT version, snapshot_json, created_at, created_by "
            "FROM protocol_versions "
            "WHERE protocol_id=? ORDER BY version DESC",
            (protocol_id,),
        )
        if not versions:
            QMessageBox.information(self, "Version history", "No earlier versions are available.")
            return
        VersionHistoryDialog(
            self.database,
            "protocol",
            protocol_id,
            item.text(),
            versions,
            lambda version: self._revert_history(protocol_id, version),
        ).exec()

    def _revert_history(self, protocol_id: int, version: int) -> None:
        self.database.revert_entity_version("protocol", protocol_id, version)
        self.refresh()

    def archive_selected(self) -> None:
        row = self.table.table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Archive protocol", "Select a protocol first.")
            return
        protocol_id = self.table.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        protocol = self.database.fetchone("SELECT name FROM protocols WHERE id=?", (protocol_id,))
        if protocol and confirm_archive_entity(
            self, self.database, "protocol", protocol_id, protocol["name"]
        ):
            self.refresh()

    def trash_selected(self) -> None:
        row = self.table.table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Move to Trash", "Select a protocol first.")
            return
        item = self.table.table.item(row, 0)
        if item is None:
            return
        protocol_id = item.data(Qt.ItemDataRole.UserRole)
        protocol = self.database.fetchone(
            "SELECT name FROM protocols WHERE id=?", (protocol_id,)
        )
        if protocol and confirm_trash_entity(
            self, self.database, "protocol", protocol_id, protocol["name"]
        ):
            self.refresh()

    def save_steps(self, protocol_id: int, dialog: ProtocolDialog) -> None:
        self.database.execute(
            "DELETE FROM protocol_steps WHERE protocol_id=?",
            (protocol_id,),
        )
        for row in range(dialog.steps.rowCount()):
            instructions = dialog.steps.item(row, 0).text().strip() if dialog.steps.item(row, 0) else ""
            if not instructions:
                continue
            values = []
            for column in range(1, dialog.steps.columnCount()):
                item = dialog.steps.item(row, column)
                if column == 2:
                    values.append(
                        "Yes" if item and item.checkState() == Qt.CheckState.Checked else "No"
                    )
                else:
                    values.append(item.text().strip() if item else "")
            step_number = sum(1 for previous in range(row) if (
                dialog.steps.item(previous, 0) and dialog.steps.item(previous, 0).text().strip()
            )) + 1
            self.database.execute(
                "INSERT INTO protocol_steps "
                "(protocol_id, step_number, instructions, equipment, requires_booking, duration, "
                "reagent_name, reagent_quantity, reagent_unit, temperature, quantity, notes, warnings) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    protocol_id, step_number, instructions, values[0], values[1], values[2],
                    values[3], values[4], values[5], values[6], values[4], values[7], values[8],
                ),
            )


class InventoryDialog(FormDialog):
    def __init__(
        self, item: dict | None = None, database: Database | None = None,
        read_only: bool = False,
    ) -> None:
        super().__init__("Edit Inventory Item" if item else "New Inventory Item")
        item = item or {}
        self.database = database
        layout = self.body_layout
        layout.addWidget(self.error_label)
        self.tabs = QTabWidget()
        general_page = QWidget()
        general_form = QFormLayout(general_page)
        details_page = QWidget()
        form = QFormLayout(details_page)
        self.entity = QComboBox()
        self.entity.addItem("(Select reagent or mixture)", (None, None))
        if database:
            for entity_kind, table in (("reagent", "reagents"), ("mixture", "mixtures")):
                for entity in database.fetchall(
                    f"SELECT id, name FROM {table} WHERE archived=0 ORDER BY name"
                ):
                    self.entity.addItem(
                        f"{entity_kind.title()}: {entity['name']}",
                        (entity_kind, entity["id"]),
                    )
                    self.entity.setItemData(
                        self.entity.count() - 1,
                        entity["name"],
                        Qt.ItemDataRole.UserRole + 1,
                    )
        selected_link = (item.get("entity_type"), item.get("entity_id"))
        selected_index = next(
            (
                index for index in range(self.entity.count())
                if self.entity.itemData(index) == selected_link
            ),
            -1,
        )
        if (
            selected_index == 0
            and not selected_link[0]
            and not selected_link[1]
            and item.get("name")
        ):
            self.entity.addItem(
                f"{item['name']} (unlinked legacy item)", (None, None)
            )
            self.entity.setItemData(
                self.entity.count() - 1,
                item["name"],
                Qt.ItemDataRole.UserRole + 1,
            )
            selected_index = self.entity.count() - 1
        if selected_index < 0 and database and all(selected_link):
            table = {"reagent": "reagents", "mixture": "mixtures"}.get(
                str(item.get("entity_type"))
            )
            archived = (
                database.fetchone(
                    f"SELECT id, name FROM {table} WHERE id=? AND archived=1",
                    (item["entity_id"],),
                )
                if table else None
            )
            if archived is not None:
                self.entity.addItem(
                    f"{item['entity_type'].title()}: {archived['name']} (archived)",
                    selected_link,
                )
                self.entity.setItemData(
                    self.entity.count() - 1,
                    archived["name"],
                    Qt.ItemDataRole.UserRole + 1,
                )
                selected_index = self.entity.count() - 1
        if selected_index >= 0:
            self.entity.setCurrentIndex(selected_index)
        elif item.get("name"):
            self.entity.addItem(
                f"{item['name']} (unlinked legacy item)", (None, None)
            )
            self.entity.setItemData(
                self.entity.count() - 1,
                item["name"],
                Qt.ItemDataRole.UserRole + 1,
            )
            self.entity.setCurrentIndex(self.entity.count() - 1)
        self.lot = QLineEdit(item.get("lot_number", ""))
        self.quantity = QDoubleSpinBox()
        self.quantity.setRange(0, 1_000_000_000)
        self.quantity.setDecimals(6)
        self.quantity.setValue(float(item.get("quantity", "0") or 0))
        self.unit = QComboBox()
        self.unit.addItems(["mL", "L", "uL", "g", "mg", "kg", "unit", "piece", "box"])
        if item.get("unit") and self.unit.findText(item["unit"]) < 0:
            self.unit.addItem(item["unit"])
        self.unit.setCurrentText(item.get("unit", ""))
        self.location = QLineEdit(item.get("storage_location", ""))
        self.expiration = DateEdit(item.get("expiration_date", ""))
        self.date_received = DateEdit(item.get("date_received", ""))
        self.date_opened = DateEdit(item.get("date_opened", ""))
        self.threshold = QDoubleSpinBox()
        self.threshold.setRange(0, 1_000_000_000)
        self.threshold.setDecimals(6)
        self.threshold.setValue(float(item.get("critical_threshold", "0") or 0))
        self.notes = QPlainTextEdit(item.get("notes", ""))
        add_required_row(general_form, "Reagent or mixture", self.entity)
        general_form.addRow("Current quantity *", self.quantity)
        general_form.addRow("Unit", self.unit)
        general_form.addRow("Lot / batch", self.lot)
        general_form.addRow("Storage location", self.location)
        form.addRow("Expiration date", self.expiration)
        form.addRow("Date received", self.date_received)
        form.addRow("Date opened", self.date_opened)
        form.addRow("Critical threshold", self.threshold)
        form.addRow("Notes", self.notes)
        add_record_metadata_rows(general_form, item)
        self.tabs.addTab(general_page, "General")
        self.tabs.addTab(details_page, "Details")
        self.files_tab = (
            EntityFilesTab(database, "inventory", item.get("id"), {})
            if database else None
        )
        if self.files_tab is not None:
            self.tabs.addTab(self.files_tab, "Files")
        layout.addWidget(self.tabs)
        self.tabs.setCurrentIndex(0)
        buttons = QHBoxLayout()
        if read_only:
            set_form_read_only(self)
            close = QPushButton("Close")
            close.clicked.connect(self.accept)
            buttons.addStretch()
            add_record_export_button(
                self, buttons,
                self.entity.currentData(Qt.ItemDataRole.UserRole + 1)
                or "Inventory item",
                self.values,
            )
            buttons.addWidget(close)
        else:
            buttons.addStretch()
            add_record_export_button(
                self, buttons,
                self.entity.currentData(Qt.ItemDataRole.UserRole + 1)
                or "Inventory item",
                self.values,
            )
            cancel = QPushButton("Cancel")
            cancel.clicked.connect(self.reject)
            save = QPushButton("Save Item")
            save.setObjectName("primary")
            save.clicked.connect(self.validate_and_accept)
            buttons.addWidget(cancel)
            buttons.addWidget(save)
        self.button_layout.addLayout(buttons)

    def validate_and_accept(self) -> None:
        if self.entity.currentData() == (None, None):
            self.error_label.setText("Choose a reagent or mixture.")
            self.error_label.show()
            self.entity.setFocus()
            return
        for label, field in (
            ("Expiration date", self.expiration),
            ("Date received", self.date_received),
            ("Date opened", self.date_opened),
        ):
            if field.text().strip():
                try:
                    date.fromisoformat(field.text().strip())
                except ValueError:
                    self.error_label.setText(f"{label} must use YYYY-MM-DD format.")
                    self.error_label.show()
                    field.setFocus()
                    return
        self.accept()

    def values(self) -> dict:
        entity_type, entity_id = self.entity.currentData()
        entity_name = self.entity.currentData(Qt.ItemDataRole.UserRole + 1)
        if not entity_name:
            entity_name = self.entity.currentText().split(": ", 1)[-1]
            entity_name = entity_name.removesuffix(" (unlinked legacy item)")
        if entity_name.endswith(" (archived)"):
            entity_name = entity_name.removesuffix(" (archived)")
        return {
            "name": entity_name,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "lot_number": self.lot.text().strip(),
            "quantity": self.quantity.value(),
            "unit": self.unit.currentText().strip(),
            "storage_location": self.location.text().strip(),
            "expiration_date": self.expiration.text().strip(),
            "date_received": self.date_received.text().strip(),
            "date_opened": self.date_opened.text().strip(),
            "critical_threshold": self.threshold.value(),
            "notes": self.notes.toPlainText().strip(),
        }


class InventoryPage(QWidget):
    def __init__(self, database: Database) -> None:
        super().__init__()
        self.database = database
        self.filter_mode = "all"
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        title = QLabel("Inventory")
        title.setObjectName("section_title")
        self.title_label = title
        layout.addWidget(title)
        self.warning_banner = QLabel()
        self.warning_banner.setObjectName("warning")
        self.warning_banner.setWordWrap(True)
        self.warning_banner.hide()
        layout.addWidget(self.warning_banner)
        actions = QHBoxLayout()
        low_stock = QPushButton("Low stock")
        low_stock.clicked.connect(self.show_low_stock)
        actions.addWidget(low_stock)
        expiring = QPushButton("Expiring")
        expiring.clicked.connect(self.show_expiring)
        actions.addWidget(expiring)
        show_all = QPushButton("Show all")
        show_all.clicked.connect(self.show_all)
        actions.addWidget(show_all)
        self.location_filter = QComboBox()
        self.location_filter.currentTextChanged.connect(self.apply_filters)
        actions.addWidget(self.location_filter)
        actions.addStretch()
        history = QPushButton("History")
        history.clicked.connect(self.show_history)
        actions.addWidget(history)
        adjust = QPushButton("Adjust stock")
        adjust.clicked.connect(self.adjust_stock)
        actions.addWidget(adjust)
        delete_button = QPushButton("Archive selected")
        delete_button.setObjectName("danger")
        delete_button.setToolTip(
            "Move the selected inventory lot to Archived, where it can be restored."
        )
        delete_button.clicked.connect(self.archive_selected)
        actions.addWidget(delete_button)
        trash_button = QPushButton("Move to Trash")
        trash_button.clicked.connect(self.trash_selected)
        actions.addWidget(trash_button)
        new_button = QPushButton("+ New Item")
        new_button.setObjectName("primary")
        new_button.clicked.connect(self.create_inventory_item)
        actions.addWidget(new_button)
        edit_button = QPushButton("Edit selected")
        edit_button.clicked.connect(self.edit_item)
        actions.addWidget(edit_button)
        layout.addLayout(actions)
        self.column_keys = [
            "name", "quantity", "unit", "lot_number", "storage_location",
            "expiration_date", "critical_threshold", "date_received",
            "date_opened", "notes",
        ]
        self.column_headers = [
            "Material", "Quantity", "Unit", "Lot", "Location", "Expiration",
            "Threshold", "Date received", "Date opened", "Notes",
        ]
        self.table = SearchTable(
            self.column_headers,
            {
                "General": [0, 1, 2, 3, 4],
                "Details": [5, 6, 7, 8, 9],
            },
            set(self.column_headers[:5]),
        )
        add_table_export_button(self, actions, self.table.table, "Inventory")
        self.table.table.cellDoubleClicked.connect(self.show_selected_details)
        self.table.search.textChanged.connect(self.apply_filters)
        layout.addWidget(self.table)
        icon = QApplication.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning)
        self.tray = QSystemTrayIcon(icon, self)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()
        self.refresh()

    def show_selected_details(self, row: int, _column: int) -> None:
        if not self.table.double_click_to_view:
            return
        item = self.table.table.item(row, 0)
        if item is not None:
            EntityDetailsDialog(
                self.database, "inventory",
                item.data(Qt.ItemDataRole.UserRole),
            ).exec()

    def edit_item(self) -> None:
        row = self.table.table.currentRow()
        if row < 0:
            return
        item_id = self.table.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        item = self.database.fetchone("SELECT * FROM inventory_items WHERE id=?", (item_id,))
        if not item:
            return
        dialog = InventoryDialog(dict(item), self.database)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                self.database.update_inventory_item(item["id"], dialog.values())
            except (ValueError, TypeError) as error:
                QMessageBox.warning(self, "Invalid values", str(error))
                return
            save_entity_files(self, dialog.files_tab, "inventory", item["id"])
            self.refresh()

    def export_csv(self) -> None:
        target, _ = QFileDialog.getSaveFileName(
            self, "Export Inventory", "inventory.csv", "CSV files (*.csv)"
        )
        if target:
            try:
                path = self.database.export_inventory_csv(target)
                QMessageBox.information(self, "Export complete", f"Inventory saved to:\n{path}")
            except OSError as error:
                QMessageBox.critical(self, "Export failed", str(error))

    def archive_selected(self) -> None:
        row = self.table.table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Delete inventory item", "Select an inventory item first.")
            return
        item = self.table.table.item(row, 0)
        if item is None:
            return
        if confirm_archive_entity(
            self, self.database, "inventory", item.data(Qt.ItemDataRole.UserRole), item.text()
        ):
            self.refresh()

    def trash_selected(self) -> None:
        row = self.table.table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Move to Trash", "Select an inventory item first.")
            return
        item = self.table.table.item(row, 0)
        if item is None:
            return
        if confirm_trash_entity(
            self, self.database, "inventory",
            item.data(Qt.ItemDataRole.UserRole), item.text(),
        ):
            self.refresh()

    def refresh(self) -> None:
        rows = self.database.fetchall(
            "SELECT * FROM inventory_items WHERE archived=0 ORDER BY name"
        )
        self.title_label.setText(f"Inventory ({len(rows)})")
        self.table.table.setSortingEnabled(False)
        self.table.set_rows([
            (
                row["name"], row["quantity"], row["unit"], row["lot_number"],
                row["storage_location"], format_date(row["expiration_date"]),
                row["critical_threshold"], format_date(row["date_received"]),
                format_date(row["date_opened"]), row["notes"],
            )
            for row in rows
        ])
        low_names = []
        expiring_names = []
        expired_names = []
        invalid_dates = []
        locations = sorted({row["storage_location"] for row in rows if row["storage_location"]})
        for combo, options in ((self.location_filter, ["All locations", *locations]),):
            selected = combo.currentText()
            combo.blockSignals(True)
            combo.clear()
            combo.addItems(options)
            if selected in options:
                combo.setCurrentText(selected)
            combo.blockSignals(False)
        today = date.today()
        warning_days = int(self.database.get_setting("expiration_warning_days", 30))
        desktop_notifications = bool(
            self.database.get_setting("desktop_notifications", True)
        )
        main_window = self.window()
        themes = getattr(main_window, "themes", None)
        client_settings = getattr(themes, "client_settings", None)
        if client_settings is not None:
            desktop_notifications = bool(
                client_settings.get("desktop_notifications", desktop_notifications)
            )
        notification_preferences = (
            client_settings.get("notification_preferences", {})
            if client_settings is not None else {}
        )
        for row_index, row_data in enumerate(rows):
            for column in range(self.table.table.columnCount()):
                item = self.table.table.item(row_index, column)
                item.setData(Qt.ItemDataRole.UserRole, row_data["id"])
                if column in (5, 7, 8):
                    value_key = {5: "expiration_date", 7: "date_received", 8: "date_opened"}[column]
                    item.setData(
                        Qt.ItemDataRole.UserRole + 1,
                        row_data[value_key],
                    )
            quantity = float(row_data["quantity"] or 0)
            threshold = float(row_data["critical_threshold"] or 0)
            is_low = quantity <= threshold
            if is_low:
                low_names.append(row_data["name"])
            expiration = None
            if row_data["expiration_date"]:
                try:
                    expiration = date.fromisoformat(row_data["expiration_date"])
                except ValueError:
                    invalid_dates.append(row_data["name"])
            is_expiring = expiration is not None and today <= expiration <= today + timedelta(days=warning_days)
            is_expired = expiration is not None and expiration < today
            if is_expiring:
                expiring_names.append(row_data["name"])
            if is_expired:
                expired_names.append(row_data["name"])
            low_transition, expiry_transition = (
                self.database.inventory_notification_transitions(
                    row_data["id"], is_low, is_expiring or is_expired
                )
            )
            for transition, event_type, title, message in (
                (
                    low_transition,
                    "inventory_low_stock",
                    "Low inventory",
                    f"{row_data['name']} is at or below its critical stock level.",
                ),
                (
                    expiry_transition,
                    "inventory_expiring",
                    "Expiration warning",
                    f"{row_data['name']} is expired or approaching expiration.",
                ),
            ):
                enabled = bool(
                    notification_preferences.get(event_type, {}).get(
                        "enabled", True
                    )
                )
                if transition and desktop_notifications and enabled:
                    if self.tray.isVisible():
                        self.tray.showMessage(
                            title,
                            message,
                            QSystemTrayIcon.MessageIcon.Warning,
                        )
                    play_sound = getattr(
                        main_window, "play_notification_sound", None
                    )
                    if callable(play_sound):
                        play_sound(event_type)
            table_row = row_index
            if quantity <= threshold:
                for column in range(self.table.table.columnCount()):
                    self.table.table.item(table_row, column).setForeground(Qt.GlobalColor.red)
            if is_expired:
                self.table.table.item(table_row, 0).setText(
                        f"{self.table.table.item(table_row, 0).text()} (EXPIRED)"
                )
            for column in range(self.table.table.columnCount()):
                self.table.table.item(table_row, column).setData(
                    Qt.ItemDataRole.UserRole, row_data["id"]
                )
        self.table.table.setSortingEnabled(True)
        messages = []
        if low_names:
            messages.append(f"Low stock: {', '.join(low_names)}")
        if expiring_names:
            messages.append(f"Expiring soon: {', '.join(expiring_names)}")
        if expired_names:
            messages.append(f"Expired: {', '.join(expired_names)}")
        if invalid_dates:
            messages.append(f"Invalid expiration date: {', '.join(invalid_dates)}")
        self.warning_banner.setText("  •  ".join(messages))
        self.warning_banner.setVisible(bool(messages))
        self.apply_filters()

    def show_low_stock(self) -> None:
        self.filter_mode = "low"
        self.apply_filters()

    def show_expiring(self) -> None:
        self.filter_mode = "expiring"
        self.apply_filters()

    def show_all(self) -> None:
        self.filter_mode = "all"
        self.location_filter.setCurrentIndex(0)
        self.table.search.clear()
        self.apply_filters()

    def apply_filters(self, *_args) -> None:
        if not hasattr(self, "location_filter"):
            return
        warning_days = int(self.database.get_setting("expiration_warning_days", 30))
        today = date.today()
        last_day = today + timedelta(days=warning_days)
        search_text = self.table.search.text().casefold()
        location = self.location_filter.currentText()
        for row in range(self.table.table.rowCount()):
            item = lambda column: self.table.table.item(row, column).text() if self.table.table.item(row, column) else ""
            quantity = float(item(1).replace("(EXPIRED)", "").strip() or 0)
            threshold = float(item(6) or 0)
            expiration_text = self.table.table.item(
                row, 5
            ).data(Qt.ItemDataRole.UserRole + 1) if self.table.table.item(row, 5) else ""
            try:
                expiration = date.fromisoformat(expiration_text or "")
            except ValueError:
                expiration = None
            matches = (
                (not search_text or any(search_text in item(col).casefold() for col in range(self.table.table.columnCount())))
                and (location == "All locations" or item(4) == location)
                and (self.filter_mode != "low" or quantity <= threshold)
                and (
                    self.filter_mode != "expiring"
                    or (expiration is not None and expiration <= last_day)
                )
            )
            self.table.table.setRowHidden(row, not matches)

    def show_history(self) -> None:
        row = self.table.table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Inventory history", "Select an inventory item first.")
            return
        item_id = self.table.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        transactions = self.database.fetchall(
            "SELECT transaction_type, delta, unit, reason, created_at "
            "FROM inventory_transactions WHERE inventory_id=? ORDER BY created_at DESC, id DESC",
            (item_id,),
        )
        dialog = QDialog(self)
        dialog.setWindowTitle("Inventory transaction history")
        dialog.resize(780, 420)
        dialog.setMinimumSize(600, 320)
        layout = QVBoxLayout(dialog)
        table = SearchTable(["Type", "Change", "Unit", "Reason", "Date"])
        table.set_rows([
            (r["transaction_type"], r["delta"], r["unit"], r["reason"], r["created_at"])
            for r in transactions
        ])
        layout.addWidget(table)
        close = QPushButton("Close")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close)
        dialog.exec()

    def create_inventory_item(self) -> None:
        dialog = InventoryDialog(database=self.database)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                inventory_id = self.database.create_inventory_item(dialog.values())
            except (ValueError, TypeError) as error:
                QMessageBox.critical(self, "Inventory item was not saved", str(error))
                return
            save_entity_files(self, dialog.files_tab, "inventory", inventory_id)
            self.refresh()

    def adjust_stock(self) -> None:
        row = self.table.table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Adjust stock", "Select an inventory item first.")
            return
        item_id = self.table.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        item = self.database.fetchone("SELECT * FROM inventory_items WHERE id=?", (item_id,))
        if not item:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Adjust Stock")
        dialog.setMinimumSize(360, 180)
        form = QFormLayout(dialog)
        delta = QLineEdit("0")
        reason = QLineEdit()
        form.addRow("Quantity change (+/-)", delta)
        form.addRow("Reason", reason)
        buttons = QHBoxLayout()
        save = QPushButton("Apply")
        save.setObjectName("primary")
        cancel = QPushButton("Cancel")
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        form.addRow(buttons)
        cancel.clicked.connect(dialog.reject)
        save.clicked.connect(dialog.accept)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                amount = float(delta.text())
            except ValueError:
                QMessageBox.warning(self, "Invalid amount", "Enter a numeric quantity.")
                return
            try:
                self.database.adjust_stock(
                    item["id"], amount, item["unit"], "adjustment", reason.text().strip()
                )
            except ValueError as error:
                QMessageBox.warning(self, "Invalid adjustment", str(error))
                return
            self.refresh()


class JournalDialog(FormDialog):
    def __init__(
        self, database: Database | None = None, entry: dict | None = None,
        read_only: bool = False,
    ) -> None:
        super().__init__("Edit Journal Entry" if entry else "New Journal Entry")
        entry = entry or {}
        self.database = database
        self.read_only = read_only
        layout = self.body_layout
        layout.addWidget(self.error_label)
        self.tabs = QTabWidget()
        general_page = QWidget()
        general_form = QFormLayout(general_page)
        details_page = QWidget()
        details_layout = QVBoxLayout(details_page)
        form = QFormLayout()
        self.title = QLineEdit(entry.get("title", ""))
        self.entry_type = QComboBox()
        self.entry_type.addItems(["General activity", "Protocol execution", "Mixture preparation", "Equipment maintenance"])
        if entry.get("entry_type"):
            self.entry_type.setCurrentText(entry["entry_type"])
        self.entry_date = DateEdit(entry.get("entry_date", date.today().isoformat()))
        self.tags = TagLineEdit(
            database.existing_tags if database else (lambda: []), self
        )
        self.tags.setText(entry.get("tags", ""))
        self.protocol = QComboBox(self)
        self.protocol.addItem("(none)", None)
        self.reagent = QComboBox(self)
        self.reagent.addItem("(none)", None)
        self.mixture = QComboBox(self)
        self.mixture.addItem("(none)", None)
        for hidden_field in (
            self.tags, self.protocol, self.reagent, self.mixture,
        ):
            hidden_field.hide()
        if database:
            for row in database.fetchall("SELECT id, name FROM protocols WHERE archived=0 ORDER BY name"):
                self.protocol.addItem(row["name"], row["id"])
            for row in database.fetchall("SELECT id, name FROM reagents WHERE archived=0 ORDER BY name"):
                self.reagent.addItem(row["name"], row["id"])
            for row in database.fetchall("SELECT id, name FROM mixtures WHERE archived=0 ORDER BY name"):
                self.mixture.addItem(row["name"], row["id"])
        if entry:
            for combo, key, table in (
                (self.protocol, "protocol_id", "protocols"),
                (self.reagent, "reagent_id", "reagents"),
                (self.mixture, "mixture_id", "mixtures"),
            ):
                selected_id = entry.get(key)
                index = combo.findData(selected_id)
                if selected_id is not None and index < 0 and database:
                    archived = database.fetchone(
                        f"SELECT id, name FROM {table} WHERE id=? AND archived=1",
                        (selected_id,),
                    )
                    if archived is not None:
                        combo.addItem(f"{archived['name']} (archived)", archived["id"])
                        index = combo.count() - 1
                if index >= 0:
                    combo.setCurrentIndex(index)
        self.content = QPlainTextEdit(entry.get("content", ""))
        self.prepared_quantity = QDoubleSpinBox()
        self.prepared_quantity.setRange(0, 1_000_000_000)
        self.prepared_quantity.setDecimals(4)
        self.prepared_quantity.setValue(float(entry.get("prepared_quantity") or 0))
        self.prepared_unit = QComboBox()
        self.prepared_unit.addItems(["mL", "L", "uL", "g", "mg", "kg", "unit"])
        prepared_unit = entry.get("prepared_unit") or "mL"
        if prepared_unit and self.prepared_unit.findText(prepared_unit) < 0:
            self.prepared_unit.addItem(prepared_unit)
        self.prepared_unit.setCurrentText(prepared_unit)
        preparation_row = QHBoxLayout()
        preparation_row.addWidget(self.prepared_quantity)
        preparation_row.addWidget(self.prepared_unit)
        self.preparation_widget = QWidget()
        self.preparation_widget.setLayout(preparation_row)
        self.add_prepared_to_inventory = ToggleCheckBox("Add prepared mixture to inventory")
        self.output_details = QWidget()
        output_form = QFormLayout(self.output_details)
        output_form.setContentsMargins(0, 0, 0, 0)
        self.output_lot = QLineEdit()
        self.output_location = QLineEdit()
        self.output_expiration = DateEdit()
        output_form.addRow("Prepared lot / batch", self.output_lot)
        output_form.addRow("Storage location", self.output_location)
        output_form.addRow("Expiration date", self.output_expiration)
        self.output_details.setVisible(False)
        self.add_prepared_to_inventory.toggled.connect(self.output_details.setVisible)
        add_required_row(general_form, "Title", self.title)
        link_buttons = QWidget()
        link_buttons_layout = QHBoxLayout(link_buttons)
        link_buttons_layout.setContentsMargins(0, 0, 0, 0)
        self.tags_button = QPushButton()
        self.protocol_button = QPushButton()
        self.reagent_button = QPushButton()
        self.mixture_button = QPushButton()
        self.read_only_buttons = [
            self.tags_button, self.protocol_button,
            self.reagent_button, self.mixture_button,
        ]
        self.tags_button.clicked.connect(self.edit_tag_list)
        for button, selector, title_text in (
            (self.protocol_button, self.protocol, "Protocols"),
            (self.reagent_button, self.reagent, "Reagents"),
            (self.mixture_button, self.mixture, "Mixtures"),
        ):
            button.clicked.connect(
                lambda _checked=False, combo=selector, label=title_text:
                self.edit_reference_list(combo, label)
            )
            selector.currentIndexChanged.connect(self.update_link_button_labels)
        self.tags.textChanged.connect(self.update_link_button_labels)
        for button in self.read_only_buttons:
            link_buttons_layout.addWidget(button)
        general_form.addRow("Tags and linked records", link_buttons)
        self.update_link_button_labels()
        add_record_metadata_rows(general_form, entry)
        form.addRow("Type", self.entry_type)
        form.addRow("Date", self.entry_date)
        form.addRow("Prepared amount", self.preparation_widget)
        form.addRow("", self.add_prepared_to_inventory)
        form.addRow("Prepared inventory details", self.output_details)
        details_layout.addLayout(form)
        details_layout.addWidget(QLabel("Notes and observations"))
        details_layout.addWidget(self.content)
        self.apply_stock_usage = ToggleCheckBox("Apply listed consumptions to inventory stock")
        self.apply_stock_usage.toggled.connect(self.toggle_usage_editor)
        self.entry_type.currentTextChanged.connect(self.update_preparation_visibility)
        self.update_preparation_visibility(self.entry_type.currentText())
        details_layout.addWidget(self.apply_stock_usage)
        self.usage_widget = QWidget()
        usage_layout = QVBoxLayout(self.usage_widget)
        usage_layout.setContentsMargins(0, 0, 0, 0)
        self.usage_rows: list[dict] = []
        self.usage_rows_layout = QVBoxLayout()
        usage_layout.addLayout(self.usage_rows_layout)
        add_usage = QPushButton("Add actual inventory use")
        add_usage.clicked.connect(self.add_usage_row)
        usage_layout.addWidget(add_usage)
        self.usage_widget.setVisible(False)
        details_layout.addWidget(self.usage_widget)
        self.tabs.addTab(general_page, "General")
        self.tabs.addTab(details_page, "Entry details")
        self.files_tab = (
            EntityFilesTab(database, "journal", entry.get("id"), {})
            if database else None
        )
        if self.files_tab is not None:
            self.tabs.addTab(self.files_tab, "Files")
        layout.addWidget(self.tabs)
        self.tabs.setCurrentIndex(0)
        buttons = QHBoxLayout()
        if read_only:
            set_form_read_only(self)
            close = QPushButton("Close")
            close.clicked.connect(self.accept)
            buttons.addStretch()
            add_record_export_button(
                self, buttons, self.title.text().strip() or "Journal entry",
                self.export_values,
            )
            buttons.addWidget(close)
        else:
            buttons.addStretch()
            add_record_export_button(
                self, buttons, self.title.text().strip() or "Journal entry",
                self.export_values,
            )
            cancel = QPushButton("Cancel")
            cancel.clicked.connect(self.reject)
            save = QPushButton("Save Entry")
            save.setObjectName("primary")
            save.clicked.connect(self.validate_and_accept)
            buttons.addWidget(cancel)
            buttons.addWidget(save)
        self.button_layout.addLayout(buttons)

    def update_link_button_labels(self, *_args) -> None:
        tag_count = len([tag for tag in self.tags.text().split(",") if tag.strip()])
        self.tags_button.setText(f"Tags ({tag_count})")
        for button, selector, label in (
            (self.protocol_button, self.protocol, "Protocols"),
            (self.reagent_button, self.reagent, "Reagents"),
            (self.mixture_button, self.mixture, "Mixtures"),
        ):
            button.setText(f"{label} ({int(selector.currentData() is not None)})")

    def edit_tag_list(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Entry tags")
        dialog.setMinimumSize(420, 220)
        layout = QVBoxLayout(dialog)
        editor = TagLineEdit(self.tags.tags_provider, dialog)
        editor.setText(self.tags.text())
        editor.setReadOnly(self.read_only)
        layout.addWidget(editor)
        actions = QHBoxLayout()
        actions.addStretch()
        if not self.read_only:
            cancel = QPushButton("Cancel")
            cancel.clicked.connect(dialog.reject)
            actions.addWidget(cancel)
        done = QPushButton("Close" if self.read_only else "Save")
        done.clicked.connect(dialog.accept)
        actions.addWidget(done)
        layout.addLayout(actions)
        if dialog.exec() == QDialog.DialogCode.Accepted and not self.read_only:
            self.tags.setText(editor.text())

    def edit_reference_list(self, selector: QComboBox, title: str) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.setMinimumSize(420, 180)
        layout = QVBoxLayout(dialog)
        selection = QComboBox(dialog)
        for index in range(selector.count()):
            selection.addItem(selector.itemText(index), selector.itemData(index))
        selection.setCurrentIndex(selector.currentIndex())
        selection.setEnabled(not self.read_only)
        layout.addWidget(selection)
        actions = QHBoxLayout()
        actions.addStretch()
        if not self.read_only:
            cancel = QPushButton("Cancel")
            cancel.clicked.connect(dialog.reject)
            actions.addWidget(cancel)
        done = QPushButton("Close" if self.read_only else "Save")
        done.clicked.connect(dialog.accept)
        actions.addWidget(done)
        layout.addLayout(actions)
        if dialog.exec() == QDialog.DialogCode.Accepted and not self.read_only:
            selector.setCurrentIndex(selection.currentIndex())

    def export_values(self) -> dict:
        return {
            "title": self.title.text().strip(),
            "entry_type": self.entry_type.currentText(),
            "entry_date": self.entry_date.text().strip(),
            "content": self.content.toPlainText().strip(),
            "tags": self.tags.text().strip(),
            "protocol_id": self.protocol.currentData(),
            "reagent_id": self.reagent.currentData(),
            "mixture_id": self.mixture.currentData(),
            "prepared_quantity": self.prepared_quantity.value(),
            "prepared_unit": self.prepared_unit.currentText(),
        }

    def validate_and_accept(self) -> None:
        if not self.title.text().strip():
            self.error_label.setText("Title is required.")
            self.error_label.show()
            return
        if self.entry_date.text().strip():
            try:
                date.fromisoformat(self.entry_date.text().strip())
            except ValueError:
                self.error_label.setText("Date performed must use YYYY-MM-DD format.")
                self.error_label.show()
                self.entry_date.setFocus()
                return
        if self.add_prepared_to_inventory.isChecked() and self.output_expiration.text().strip():
            try:
                date.fromisoformat(self.output_expiration.text().strip())
            except ValueError:
                self.error_label.setText("Prepared inventory expiration date must use YYYY-MM-DD.")
                self.error_label.show()
                self.output_expiration.setFocus()
                return
        if (
            self.entry_type.currentText() == "Mixture preparation"
            and (self.mixture.currentData() is None or self.prepared_quantity.value() <= 0)
        ):
            self.error_label.setText(
                "Choose the prepared mixture and enter a positive prepared amount."
            )
            self.error_label.show()
            return
        if self.apply_stock_usage.isChecked():
            totals: dict[int, float] = {}
            for usage in self.usage_values():
                if usage["unit"] != usage["inventory_unit"]:
                    self.error_label.setText(
                        f"Use the inventory unit '{usage['inventory_unit']}' for "
                        f"{usage['item_name']}."
                    )
                    self.error_label.show()
                    return
                inventory_id = usage["inventory_id"]
                totals[inventory_id] = totals.get(inventory_id, 0) + usage["quantity"]
            for inventory_id, total in totals.items():
                item = self.database.fetchone(
                    "SELECT name, quantity FROM inventory_items WHERE id=? AND archived=0",
                    (inventory_id,),
                )
                if item is None:
                    self.error_label.setText("A selected inventory item is no longer available.")
                    self.error_label.show()
                    return
                if total > item["quantity"]:
                    self.error_label.setText(
                        f"Insufficient stock for {item['name']}: {item['quantity']:g} available."
                    )
                    self.error_label.show()
                    return
        if self.apply_stock_usage.isChecked() and not self.usage_values():
            self.error_label.setText(
                "Add at least one actual inventory use, or turn off inventory updates."
            )
            self.error_label.show()
            return
        self.accept()

    def toggle_usage_editor(self, visible: bool) -> None:
        self.usage_widget.setVisible(visible)

    def update_preparation_visibility(self, entry_type: str) -> None:
        is_preparation = entry_type == "Mixture preparation"
        self.preparation_widget.setVisible(is_preparation)
        self.add_prepared_to_inventory.setVisible(is_preparation)
        self.output_details.setVisible(
            is_preparation and self.add_prepared_to_inventory.isChecked()
        )

    def add_usage_row(self, _checked: bool = False) -> None:
        if not self.database:
            return
        row_layout = QHBoxLayout()
        item_combo = QComboBox()
        item_combo.addItem("(Select inventory item)", None)
        for item in self.database.fetchall(
            "SELECT id, name, unit, quantity FROM inventory_items "
            "WHERE archived=0 ORDER BY name, lot_number"
        ):
            item_combo.addItem(
                f"{item['name']} — {item['quantity']:g} {item['unit'] or ''}",
                (item["id"], item["unit"] or "", float(item["quantity"])),
            )
        amount = QDoubleSpinBox()
        amount.setRange(0.000001, 1_000_000_000)
        amount.setDecimals(6)
        amount.setValue(1)
        unit = QLineEdit()
        reason = QLineEdit()
        reason.setPlaceholderText("Reason")
        remove = QPushButton("Remove")
        row = {"item": item_combo, "quantity": amount, "unit": unit, "reason": reason}

        def update_unit() -> None:
            selected = item_combo.currentData()
            unit.setText(selected[1] if selected else "")

        def remove_row() -> None:
            self.usage_rows.remove(row)
            while row_layout.count():
                layout_item = row_layout.takeAt(0)
                widget = layout_item.widget() if layout_item else None
                if widget is not None:
                    widget.deleteLater()
            self.usage_rows_layout.removeItem(row_layout)

        item_combo.currentIndexChanged.connect(update_unit)
        remove.clicked.connect(remove_row)
        row_layout.addWidget(item_combo, 3)
        row_layout.addWidget(amount)
        row_layout.addWidget(unit)
        row_layout.addWidget(reason, 2)
        row_layout.addWidget(remove)
        self.usage_rows.append(row)
        self.usage_rows_layout.addLayout(row_layout)

    def usage_values(self) -> list[dict]:
        values = []
        for row in self.usage_rows:
            selected = row["item"].currentData()
            if selected is None:
                continue
            values.append({
                "inventory_id": selected[0],
                "item_name": row["item"].currentText().split(" — ", 1)[0],
                "quantity": row["quantity"].value(),
                "unit": row["unit"].text().strip(),
                "inventory_unit": selected[1],
                "reason": row["reason"].text().strip(),
            })
        return values

    def view_reference(self, selector: QComboBox, entity_type: str) -> None:
        entity_id = selector.currentData()
        if entity_id is not None and self.database:
            EntityDetailsDialog(self.database, entity_type, entity_id).exec()


class JournalPage(QWidget):
    def __init__(self, database: Database) -> None:
        super().__init__()
        self.database = database
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        title = QLabel("Journal")
        title.setObjectName("section_title")
        layout.addWidget(title)
        actions = QHBoxLayout()
        actions.addStretch()
        edit_button = QPushButton("Edit selected")
        edit_button.clicked.connect(self.edit_entry)
        actions.addWidget(edit_button)
        delete_button = QPushButton("Archive selected")
        delete_button.setObjectName("danger")
        delete_button.setToolTip(
            "Move the selected journal entry to Archived, where it can be restored."
        )
        delete_button.clicked.connect(self.archive_selected)
        actions.addWidget(delete_button)
        trash_button = QPushButton("Move to Trash")
        trash_button.clicked.connect(self.trash_selected)
        actions.addWidget(trash_button)
        new_button = QPushButton("+ New Entry")
        new_button.setObjectName("primary")
        new_button.clicked.connect(self.create_entry)
        actions.addWidget(new_button)
        layout.addLayout(actions)
        self.column_keys = [
            "entry_date", "title", "entry_type", "tags", "modified_at",
            "content", "prepared_quantity", "prepared_unit",
            "protocol_id", "reagent_id", "mixture_id",
        ]
        self.column_headers = [
            "Date", "Title", "Type", "Tags", "Modified", "Content",
            "Prepared quantity", "Prepared unit", "Referenced protocol",
            "Referenced reagent", "Referenced mixture",
        ]
        self.table = SearchTable(
            self.column_headers,
            {"General": [0, 1, 2], "Details": list(range(3, 11))},
            {"Date", "Title", "Type", "Tags", "Modified"},
        )
        add_table_export_button(self, actions, self.table.table, "Journal")
        self.table.table.cellDoubleClicked.connect(self.show_entry_details)
        layout.addWidget(self.table)
        self.refresh()

    def refresh(self) -> None:
        rows = self.database.fetchall(
            "SELECT * FROM journal_entries WHERE archived=0 "
            "ORDER BY entry_date DESC, id DESC"
        )
        self.table.set_rows([
            [
                format_date(row[key]) if key == "entry_date" else row[key] or ""
                for key in self.column_keys
            ]
            for row in rows
        ])
        for index, row in enumerate(rows):
            for column in range(self.table.table.columnCount()):
                self.table.table.item(index, column).setData(Qt.ItemDataRole.UserRole, row["id"])

    def create_entry(self) -> None:
        dialog = JournalDialog(self.database)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                journal_id = self.database.save_journal_entry(
                    None, self.journal_values(dialog)
                )
            except ValueError as error:
                QMessageBox.critical(self, "Journal entry was not saved", str(error))
                return
            save_entity_files(self, dialog.files_tab, "journal", journal_id)
            self.refresh()

    def edit_entry(self) -> None:
        row = self.table.table.currentRow()
        if row < 0:
            return
        journal_id = self.table.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        entry = self.database.fetchone("SELECT * FROM journal_entries WHERE id=?", (journal_id,))
        if not entry:
            return
        dialog = JournalDialog(self.database, dict(entry))
        if dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                journal_id = self.database.save_journal_entry(
                    entry["id"], self.journal_values(dialog)
                )
            except ValueError as error:
                QMessageBox.critical(self, "Journal entry was not saved", str(error))
                return
            save_entity_files(self, dialog.files_tab, "journal", journal_id)
            self.refresh()

    def archive_selected(self) -> None:
        row = self.table.table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Archive journal entry", "Select a journal entry first.")
            return
        item = self.table.table.item(row, 1)
        if item is None:
            return
        if confirm_archive_entity(
            self, self.database, "journal", item.data(Qt.ItemDataRole.UserRole), item.text()
        ):
            self.refresh()

    def trash_selected(self) -> None:
        row = self.table.table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Move to Trash", "Select a journal entry first.")
            return
        item = self.table.table.item(row, 1)
        if item is None:
            return
        if confirm_trash_entity(
            self, self.database, "journal",
            item.data(Qt.ItemDataRole.UserRole), item.text(),
        ):
            self.refresh()

    def journal_values(self, dialog: JournalDialog) -> dict:
        return {
            "title": dialog.title.text().strip(),
            "entry_type": dialog.entry_type.currentText(),
            "entry_date": dialog.entry_date.text().strip(),
            "content": dialog.content.toPlainText().strip(),
            "tags": dialog.tags.text().strip(),
            "protocol_id": dialog.protocol.currentData(),
            "reagent_id": dialog.reagent.currentData(),
            "mixture_id": dialog.mixture.currentData(),
            "prepared_quantity": (
                dialog.prepared_quantity.value()
                if dialog.entry_type.currentText() == "Mixture preparation" else None
            ),
            "prepared_unit": (
                dialog.prepared_unit.currentText()
                if dialog.entry_type.currentText() == "Mixture preparation" else None
            ),
            "inventory_output": (
                {
                    "lot_number": dialog.output_lot.text().strip(),
                    "storage_location": dialog.output_location.text().strip(),
                    "expiration_date": dialog.output_expiration.text().strip(),
                }
                if dialog.add_prepared_to_inventory.isChecked() else None
            ),
            "inventory_usages": (
                dialog.usage_values() if dialog.apply_stock_usage.isChecked() else []
            ),
        }

    def show_entry_details(self, row: int, _column: int) -> None:
        if not self.table.double_click_to_view:
            return
        item = self.table.table.item(row, 0)
        if item is None:
            return
        journal_id = item.data(Qt.ItemDataRole.UserRole)
        if journal_id is not None:
            JournalDetailsDialog(self.database, journal_id).exec()

class ArchivedPage(QWidget):
    def __init__(self, database: Database) -> None:
        super().__init__()
        self.database = database
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        title = QLabel("Archived items")
        title.setObjectName("section_title")
        layout.addWidget(title)
        actions = QHBoxLayout()
        self.table = SearchTable(["Type", "Name", "Archived / modified"])
        self.table.table.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self.table.table.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu
        )
        self.table.table.customContextMenuRequested.connect(
            self.show_context_menu
        )
        self.type_filter = QComboBox()
        self.type_filter.setObjectName("archivedTypeFilter")
        self.type_filter.setAccessibleName(
            "Filter archived items by type"
        )
        self.type_filter.currentIndexChanged.connect(
            lambda _index: filter_search_table_by_type(
                self.table, self.type_filter
            )
        )
        self.table.toolbar.insertWidget(1, self.type_filter)
        self.table.search.textChanged.connect(
            lambda _text: filter_search_table_by_type(
                self.table, self.type_filter
            )
        )
        add_table_export_button(self, actions, self.table.table, "Archived items")
        layout.addLayout(actions)
        layout.addWidget(self.table)
        footer = QHBoxLayout()
        restore = QPushButton("Restore selected")
        restore.setObjectName("primary")
        restore.clicked.connect(self.restore_selected)
        footer.addWidget(restore)
        footer.addStretch()
        move_to_trash = QPushButton("Move to Trash")
        move_to_trash.setObjectName("danger")
        move_to_trash.clicked.connect(self.move_selected_to_trash)
        footer.addWidget(move_to_trash)
        layout.addLayout(footer)
        self.refresh()

    def refresh(self) -> None:
        rows = self.database.archived_entities()
        self.table.set_rows([
            (row["entity_type"].title(), row["name"], row["modified_at"])
            for row in rows
        ])
        for index, row in enumerate(rows):
            item = self.table.table.item(index, 0)
            if item is not None:
                style_record_type_item(item, row["entity_type"])
                item.setData(
                    Qt.ItemDataRole.UserRole, (row["entity_type"], row["id"])
                )
        populate_record_type_filter(
            self.type_filter,
            (row["entity_type"] for row in rows),
        )
        filter_search_table_by_type(self.table, self.type_filter)

    def show_context_menu(self, position: QPoint) -> None:
        table = self.table.table
        row = table.rowAt(position.y())
        if row < 0:
            return
        if row not in selected_table_rows(table):
            table.selectRow(row)
        menu = QMenu(table)
        restore_action = menu.addAction("Restore")
        restore_action.triggered.connect(
            lambda _checked=False: self.restore_selected()
        )
        menu.exec(table.viewport().mapToGlobal(position))

    def restore_selected(self) -> None:
        selected_rows = selected_table_rows(self.table.table)
        if not selected_rows:
            QMessageBox.information(self, "Restore item", "Select an archived item first.")
            return
        records = []
        for row in selected_rows:
            item = self.table.table.item(row, 0)
            name_item = self.table.table.item(row, 1)
            if item is None or name_item is None:
                QMessageBox.critical(
                    self, "Could not restore items",
                    "A selected archived row is missing its record details.",
                )
                return
            entity_type, entity_id = item.data(Qt.ItemDataRole.UserRole)
            records.append((entity_type, entity_id, name_item.text()))
        names = "\n".join(name for _kind, _id, name in records)
        question = (
            f"Restore '{records[0][2]}' to active lists?"
            if len(records) == 1
            else f"Restore these {len(records)} archived items "
            f"to active lists?\n\n{names}"
        )
        if QMessageBox.question(
            self, "Confirm restore", question,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        failures = []
        for entity_type, entity_id, name in records:
            try:
                self.database.restore_entity(entity_type, entity_id)
            except (ValueError, sqlite3.Error) as error:
                failures.append(f"{name}: {error}")
        self.refresh()
        if failures:
            QMessageBox.warning(
                self, "Some items were not restored",
                "\n".join(failures),
            )

    def move_selected_to_trash(self) -> None:
        selected_rows = selected_table_rows(self.table.table)
        if not selected_rows:
            QMessageBox.information(
                self, "Move to Trash", "Select an archived item first."
            )
            return
        records = []
        for row in selected_rows:
            item = self.table.table.item(row, 0)
            name_item = self.table.table.item(row, 1)
            if item is None or name_item is None:
                QMessageBox.critical(
                    self, "Could not move items to Trash",
                    "A selected archived row is missing its record details.",
                )
                return
            entity_type, entity_id = item.data(Qt.ItemDataRole.UserRole)
            records.append((entity_type, entity_id, name_item.text()))
        names = "\n".join(name for _kind, _id, name in records)
        question = (
            f"Move '{records[0][2]}' to Trash?"
            if len(records) == 1
            else f"Move these {len(records)} archived items to Trash?\n\n{names}"
        )
        if QMessageBox.question(
            self,
            "Move archived items to Trash",
            question,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        failures = []
        for entity_type, entity_id, name in records:
            try:
                self.database.trash_entity(
                    entity_type, entity_id, self.database.actor_id
                )
            except (ValueError, sqlite3.Error) as error:
                failures.append(f"{name}: {error}")
        self.refresh()
        if failures:
            QMessageBox.warning(
                self, "Some items were not moved to Trash",
                "\n".join(failures),
            )


class TrashPage(QWidget):
    def __init__(self, database: Database) -> None:
        super().__init__()
        self.database = database
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        title = QLabel("Trash")
        title.setObjectName("section_title")
        layout.addWidget(title)
        self.status = QLabel()
        self.status.setObjectName("caption")
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.table = SearchTable(["Type", "Name", "Moved to Trash"])
        self.table.table.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self.type_filter = QComboBox()
        self.type_filter.setObjectName("trashTypeFilter")
        self.type_filter.setAccessibleName("Filter Trash items by type")
        self.type_filter.currentIndexChanged.connect(
            lambda _index: filter_search_table_by_type(
                self.table, self.type_filter
            )
        )
        self.table.toolbar.insertWidget(1, self.type_filter)
        self.table.search.textChanged.connect(
            lambda _text: filter_search_table_by_type(
                self.table, self.type_filter
            )
        )
        add_table_export_button(self, actions, self.table.table, "Trash")
        layout.addLayout(actions)
        layout.addWidget(self.table, 1)
        footer = QHBoxLayout()
        restore = QPushButton("Restore selected")
        restore.setObjectName("primary")
        restore.clicked.connect(self.restore_selected)
        self.restore_button = restore
        footer.addWidget(restore)
        footer.addStretch()
        empty = QPushButton("Empty Trash")
        empty.setObjectName("danger")
        empty.clicked.connect(self.empty_trash)
        footer.addWidget(empty)
        layout.addLayout(footer)
        self.refresh()

    def refresh(self) -> None:
        try:
            retention_days = int(
                self.database.get_setting("trash_retention_days", 30)
            )
            blocked = self.database.purge_expired_trash(retention_days)
            actor_id = self.database.actor_id
            rows = self.database.trash_entities(
                actor_id=actor_id, include_all=actor_id is None
            )
        except (TypeError, ValueError, sqlite3.Error) as error:
            self.status.setText(f"Could not load Trash: {error}")
            self.table.set_rows([])
            return
        rows = [
            row for row in rows
            if row["entity_type"] != "journal"
            or row.get("owner_id") == actor_id
        ]
        self.table.set_rows([
            (row["entity_type"].title(), row["name"], row["deleted_at"])
            for row in rows
        ])
        for index, row in enumerate(rows):
            item = self.table.table.item(index, 0)
            if item is not None:
                style_record_type_item(item, row["entity_type"])
                item.setData(
                    Qt.ItemDataRole.UserRole,
                    (row["entity_type"], row["id"]),
                )
        populate_record_type_filter(
            self.type_filter,
            (row["entity_type"] for row in rows),
        )
        filter_search_table_by_type(self.table, self.type_filter)
        self.status.setText(
            f"{len(rows)} item(s) in Trash; items are kept for "
            f"{retention_days} days."
        )
        if blocked:
            self.status.setText(
                self.status.text()
                + f" {len(blocked)} expired item(s) could not be deleted "
                "because other records depend on them."
            )

    def restore_selected(self) -> None:
        selected_rows = selected_table_rows(self.table.table)
        if not selected_rows:
            QMessageBox.information(
                self, "Restore item", "Select an item in Trash first."
            )
            return
        records = []
        for row in selected_rows:
            item = self.table.table.item(row, 0)
            name_item = self.table.table.item(row, 1)
            if item is None or name_item is None:
                QMessageBox.critical(
                    self, "Could not restore items",
                    "A selected Trash row is missing its record details.",
                )
                return
            entity_type, entity_id = item.data(Qt.ItemDataRole.UserRole)
            records.append((entity_type, entity_id, name_item.text()))
        failures = []
        for entity_type, entity_id, name in records:
            try:
                self.database.restore_trash_entity(entity_type, entity_id)
            except (ValueError, sqlite3.Error) as error:
                failures.append(f"{name}: {error}")
        self.refresh()
        if failures:
            QMessageBox.warning(
                self, "Some items were not restored",
                "\n".join(failures),
            )

    def empty_trash(self) -> None:
        if QMessageBox.question(
            self,
            "Empty Trash",
            "Permanently delete all eligible items in Trash? This cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        actor_id = self.database.actor_id
        try:
            result = self.database.empty_trash(
                actor_id=actor_id, journal_owner_id=actor_id
            )
        except (ValueError, sqlite3.Error) as error:
            QMessageBox.critical(self, "Trash was not emptied", str(error))
            return
        self.refresh()
        if result["blocked"]:
            QMessageBox.warning(
                self,
                "Some items remain in Trash",
                f"Deleted {result['deleted']} item(s). "
                f"{len(result['blocked'])} item(s) have dependent records.",
            )
        else:
            self.status.setText(f"Trash emptied; {result['deleted']} item(s) deleted.")
