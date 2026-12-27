import json

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QMessageBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .database import Database
from .widgets import configure_wrapped_header, format_datetime


class EntityDetailsDialog(QDialog):
    """Read-only details window for reagent, mixture, and protocol references."""

    def __init__(
        self,
        database: Database,
        entity_type: str,
        entity_id: int,
        snapshot: dict | None = None,
        version_label: str | None = None,
    ) -> None:
        super().__init__()
        self.database = database
        self.entity_type = entity_type
        self.entity_id = entity_id
        self.snapshot = snapshot
        self.version_label = version_label
        self.view_form = None
        self.setMinimumSize(720, 560)
        self.tabs = QTabWidget()
        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs)
        self.load_entity()

    def load_entity(self) -> None:
        table_name = {
            "reagent": "reagents",
            "mixture": "mixtures",
            "protocol": "protocols",
            "inventory": "inventory_items",
        }.get(self.entity_type)
        if table_name is None:
            raise ValueError(f"Unsupported detail type: {self.entity_type}")
        if self.snapshot:
            row = self.snapshot.get("entity", self.snapshot)
        else:
            row = self.database.fetchone(f"SELECT * FROM {table_name} WHERE id=?", (self.entity_id,))
        if row is None or not row:
            self.setWindowTitle("Item no longer available")
            message = QLabel("This item was removed or is no longer available.")
            message.setWordWrap(True)
            self.tabs.addTab(message, "Information")
            return

        title = f"{row['name']} — {self.entity_type.title()} details"
        if self.version_label:
            title += f" — version {self.version_label}"
        self.setWindowTitle(title)
        if self.snapshot is None and self.entity_type in {
            "reagent", "mixture", "protocol", "inventory",
        }:
            from .pages import (
                InventoryDialog,
                MixtureDialog,
                ProtocolDialog,
                ReagentDialog,
            )

            if self.entity_type == "reagent":
                self.view_form = ReagentDialog(dict(row), self.database, read_only=True)
            elif self.entity_type == "mixture":
                self.view_form = MixtureDialog(
                    self.database, dict(row), read_only=True
                )
            elif self.entity_type == "protocol":
                self.view_form = ProtocolDialog(
                    dict(row), self.database, read_only=True
                )
            else:
                self.view_form = InventoryDialog(
                    dict(row), self.database, read_only=True
                )
            self.view_form.setWindowTitle(
                f"{row['name']} — {self.entity_type.title()} details"
            )
            self.tabs = (
                self.view_form.tabs
                if hasattr(self.view_form, "tabs")
                else self.view_form.details_tabs
            )
            self.tabs.setCurrentIndex(0)
            return
        if self.snapshot:
            notice = QLabel(
                f"Historical snapshot: version {self.version_label}."
                if self.version_label else
                f"Historical snapshot: this is the {self.entity_type} data saved with the protocol reference."
            )
            notice.setWordWrap(True)
            self.tabs.addTab(notice, "Reference snapshot")
        self.add_information(dict(row))
        if self.entity_type == "mixture":
            self.add_mixture_composition(dict(row))
        elif self.entity_type == "protocol":
            self.add_protocol_content(dict(row))
        if self.snapshot is None:
            self.add_attachments(self.entity_type, self.entity_id)

    def exec(self) -> int:
        if self.view_form is not None:
            return self.view_form.exec()
        return super().exec()

    def show(self) -> None:
        if self.view_form is not None:
            self.view_form.show()
            return
        super().show()

    def add_attachments(self, entity_type: str, entity_id: int) -> None:
        attachments = self.database.attachments_for(entity_type, entity_id)
        if not attachments:
            return
        page = QWidget()
        layout = QVBoxLayout(page)
        for attachment in attachments:
            row = QHBoxLayout()
            row.addWidget(QLabel(
                f"{attachment['file_name']} — "
                f"{format_datetime(attachment['created_at'])}"
            ), 1)
            open_button = QPushButton("Open")
            open_button.clicked.connect(
                lambda _checked=False, path=attachment["file_path"]:
                self.open_attachment(path)
            )
            row.addWidget(open_button)
            layout.addLayout(row)
        layout.addStretch()
        self.tabs.addTab(page, "Attachments")

    def open_attachment(self, path: str) -> None:
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(path)):
            QMessageBox.warning(self, "Could not open attachment", path)

    def add_information(self, row: dict) -> None:
        page = QPlainTextEdit()
        page.setReadOnly(True)
        page.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        lines = []
        for key, value in row.items():
            if key in {"id", "archived", "components", "steps", "references"}:
                continue
            label = key.replace("_", " ").capitalize()
            display = "Unknown / not recorded" if value in (None, "") else str(value)
            lines.append(f"{label}\n{display}\n")
        page.setPlainText("\n".join(lines))
        self.tabs.addTab(page, "Information")

    def add_mixture_composition(self, mixture: dict) -> None:
        page_layout = QVBoxLayout()
        page = QListWidget()
        if self.snapshot:
            for index, item in enumerate(self.snapshot.get("components", []), 1):
                component = item.get("component", item)
                child_snapshot = item.get("snapshot")
                entity = child_snapshot.get("entity", {}) if child_snapshot else {}
                if not entity and component.get("component_type") != "note":
                    component_table = (
                        "reagents"
                        if component.get("component_type") == "reagent"
                        else "mixtures"
                    )
                    current_component = self.database.fetchone(
                        f"SELECT name FROM {component_table} WHERE id=?",
                        (component.get("component_id"),),
                    )
                    entity = dict(current_component) if current_component else {}
                page_item = QListWidgetItem(
                    self.component_summary(index, component, entity.get("name"))
                )
                if component.get("component_type") != "note" and entity.get("id") is not None:
                    page_item.setData(
                        Qt.ItemDataRole.UserRole,
                        (component["component_type"], entity["id"]),
                    )
                page.addItem(page_item)
        else:
            for index, component in enumerate(
                self.database.mixture_components(self.entity_id), 1
            ):
                page_item = QListWidgetItem(
                    self.component_summary(index, component, component["component_name"])
                )
                if component["component_type"] != "note":
                    page_item.setData(
                        Qt.ItemDataRole.UserRole,
                        (component["component_type"], component["component_id"]),
                    )
                page.addItem(page_item)
        page.itemDoubleClicked.connect(self.open_component)
        target_label = QLabel(
            "Read-only composition. Quantities show the saved recipe batch proportions."
        )
        target_label.setObjectName("subtitle")
        page_layout.addWidget(target_label)
        page_layout.addWidget(page)
        container = QWidget()
        container.setLayout(page_layout)
        self.tabs.addTab(container, "Preparation / Composition")

    @staticmethod
    def component_summary(index: int, component: dict, name: str | None) -> str:
        note = str(component.get("step_notes") or "").strip()
        if component.get("component_type") == "note":
            summary = note or "Preparation note"
        else:
            summary = name or component.get("component_name") or "Missing component"
            quantity = component.get("quantity")
            if quantity is not None:
                summary += f" — {float(quantity):g} {component.get('unit') or ''}".rstrip()
            if component.get("concentration"):
                summary += f" — {component['concentration']}"
            if note:
                summary += f" — {note}"
        return f"{index}. {summary}"

    def open_component(self, item: QListWidgetItem) -> None:
        target = item.data(Qt.ItemDataRole.UserRole)
        if target:
            EntityDetailsDialog(self.database, target[0], target[1]).exec()

    def add_protocol_content(self, protocol: dict) -> None:
        page = QPlainTextEdit()
        page.setReadOnly(True)
        page.setPlainText(protocol.get("content") or "")
        self.tabs.addTab(page, "Protocol")
        steps = (
            self.snapshot.get("steps", [])
            if self.snapshot is not None
            else self.database.fetchall(
                "SELECT step_number, instructions, equipment, requires_booking, duration, "
                "reagent_name, reagent_quantity, reagent_unit, temperature, notes, warnings "
                "FROM protocol_steps WHERE protocol_id=? ORDER BY step_number",
                (self.entity_id,),
            )
        )
        if steps:
            table = QTableWidget(len(steps), 11)
            configure_wrapped_header(table)
            table.setHorizontalHeaderLabels([
                "Step", "Instructions", "Equipment", "Requires booking", "Duration",
                "Reagent used", "How much", "Unit", "Temperature", "Notes", "Warnings",
            ])
            table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            step_fields = (
                "instructions", "equipment", "requires_booking", "duration",
                "reagent_name", "reagent_quantity", "reagent_unit",
                "temperature", "notes", "warnings",
            )
            for row_index, step in enumerate(steps):
                table.setItem(row_index, 0, QTableWidgetItem(str(row_index + 1)))
                for column, key in enumerate(step_fields, 1):
                    table.setItem(
                        row_index, column,
                        QTableWidgetItem(str(step.get(key) or "")),
                    )
            table.resizeColumnsToContents()
            self.tabs.addTab(table, "Steps")
        references = (
            self.snapshot.get("references", [])
            if self.snapshot is not None
            else self.database.fetchall(
                "SELECT entity_type, entity_id, entity_name, entity_version, snapshot_json "
                "FROM protocol_references WHERE protocol_id=? "
                "ORDER BY entity_type, entity_name",
                (self.entity_id,),
            )
        )
        if references:
            page = QWidget()
            layout = QVBoxLayout(page)
            for reference in references:
                row = QHBoxLayout()
                label_text = reference["entity_name"]
                if reference["entity_version"] is not None:
                    label_text += f" (version {reference['entity_version']})"
                label = QLabel(f"{reference['entity_type'].title()}: {label_text}")
                view = QPushButton("View")
                view.clicked.connect(
                    lambda _checked=False, kind=reference["entity_type"], entity_id=reference["entity_id"],
                    snapshot_json=reference["snapshot_json"]:
                    EntityDetailsDialog(
                        self.database, kind, entity_id, json.loads(snapshot_json)
                    ).exec()
                )
                row.addWidget(label, 1)
                row.addWidget(view)
                layout.addLayout(row)
            layout.addStretch()
            self.tabs.addTab(page, "References")


class JournalDetailsDialog(QDialog):
    def __init__(self, database: Database, journal_id: int) -> None:
        super().__init__()
        self.database = database
        self.journal_id = journal_id
        self.view_form = None
        entry = database.fetchone(
            "SELECT * FROM journal_entries WHERE id=?", (journal_id,)
        )
        if entry is not None:
            from .pages import JournalDialog, VersionHistoryDialog

            self.view_form = JournalDialog(
                database, dict(entry), read_only=True
            )
            self.view_form.setWindowTitle(f"{entry['title']} — Journal entry")
            versions = database.fetchall(
                "SELECT version, snapshot_json, created_at, created_by "
                "FROM journal_versions WHERE journal_id=? ORDER BY version DESC",
                (journal_id,),
            )
            if versions:
                history_page = QWidget()
                history_layout = QVBoxLayout(history_page)
                history_layout.addWidget(QLabel(
                    "Review, export, or restore a saved version of this entry."
                ))
                history_button = QPushButton("Open version history")
                def open_history() -> None:
                    def revert(version: int) -> None:
                        database.revert_entity_version(
                            "journal", journal_id, version
                        )
                        self.view_form.accept()

                    VersionHistoryDialog(
                        database,
                        "journal",
                        journal_id,
                        entry["title"],
                        versions,
                        revert,
                    ).exec()

                history_button.clicked.connect(
                    lambda _checked=False: open_history()
                )
                history_layout.addWidget(history_button)
                history_layout.addStretch()
                self.view_form.tabs.addTab(history_page, "Edit history")
            self.tabs = self.view_form.tabs
            self.tabs.setCurrentIndex(0)
            return
        self.setMinimumSize(720, 560)
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        entry = database.fetchone("SELECT * FROM journal_entries WHERE id=?", (journal_id,))
        if entry is None:
            self.setWindowTitle("Journal entry no longer available")
            return
        self.setWindowTitle(f"{entry['title']} — Journal entry")
        info = QPlainTextEdit()
        info.setReadOnly(True)
        info.setPlainText(
            f"Type: {entry['entry_type'] or ''}\n"
            f"Date performed: {entry['entry_date'] or ''}\n"
            f"Version: {entry['version']}\n"
            f"Prepared amount: {entry['prepared_quantity'] or ''} {entry['prepared_unit'] or ''}\n"
            f"Created: {format_datetime(entry['created_at'])}\n"
            f"Modified: {format_datetime(entry['modified_at'])}\n"
            f"Tags: {entry['tags'] or ''}"
        )
        self.tabs.addTab(info, "Information")
        content = QPlainTextEdit()
        content.setReadOnly(True)
        content.setPlainText(entry["content"] or "")
        self.tabs.addTab(content, "Observations")
        self.add_attachments("journal", journal_id)

        references = database.fetchall(
            "SELECT entity_type, entity_id, entity_name, entity_version, snapshot_json "
            "FROM journal_references WHERE journal_id=? ORDER BY entity_type",
            (journal_id,),
        )
        if references:
            page = QWidget()
            page_layout = QVBoxLayout(page)
            for reference in references:
                row = QHBoxLayout()
                version_text = (
                    f" (version {reference['entity_version']})"
                    if reference["entity_version"] is not None else ""
                )
                row.addWidget(QLabel(
                    f"{reference['entity_type'].title()}: {reference['entity_name']}{version_text}"
                ), 1)
                view = QPushButton("View saved data")
                view.clicked.connect(
                    lambda _checked=False, kind=reference["entity_type"],
                    entity_id=reference["entity_id"], saved=reference["snapshot_json"]:
                    EntityDetailsDialog(self.database, kind, entity_id, json.loads(saved)).exec()
                )
                row.addWidget(view)
                page_layout.addLayout(row)
            page_layout.addStretch()
            self.tabs.addTab(page, "Referenced entities")

        versions = database.fetchall(
            "SELECT version, snapshot_json, created_at FROM journal_versions "
            "WHERE journal_id=? ORDER BY version DESC",
            (journal_id,),
        )
        if versions:
            history = QPlainTextEdit()
            history.setReadOnly(True)
            history.setPlainText("\n\n".join(
                f"Version {version['version']} — "
                f"{format_datetime(version['created_at'])}\n"
                f"{version['snapshot_json']}"
                for version in versions
            ))
            self.tabs.addTab(history, "Edit history")

        transactions = database.fetchall(
            "SELECT inventory_items.name, inventory_transactions.delta, inventory_transactions.unit, "
            "inventory_transactions.reason, inventory_transactions.created_at "
            "FROM inventory_transactions JOIN inventory_items "
            "ON inventory_items.id=inventory_transactions.inventory_id "
            "WHERE inventory_transactions.journal_id=? ORDER BY inventory_transactions.id",
            (journal_id,),
        )
        if transactions:
            table = QTableWidget(len(transactions), 5)
            configure_wrapped_header(table)
            table.setHorizontalHeaderLabels(["Inventory item", "Quantity change", "Unit", "Reason", "Date"])
            table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            for row_index, transaction in enumerate(transactions):
                for column, key in enumerate(transaction.keys()):
                    value = transaction[key]
                    table.setItem(
                        row_index, column,
                        QTableWidgetItem(format_datetime(value)),
                    )
            table.resizeColumnsToContents()
            self.tabs.addTab(table, "Inventory used")

    def exec(self) -> int:
        if self.view_form is not None:
            return self.view_form.exec()
        return super().exec()

    def show(self) -> None:
        if self.view_form is not None:
            self.view_form.show()
            return
        super().show()

    def add_attachments(self, entity_type: str, entity_id: int) -> None:
        attachments = self.database.attachments_for(entity_type, entity_id)
        if not attachments:
            return
        page = QWidget()
        layout = QVBoxLayout(page)
        for attachment in attachments:
            row = QHBoxLayout()
            row.addWidget(QLabel(attachment["file_name"]), 1)
            button = QPushButton("Open")
            button.clicked.connect(
                lambda _checked=False, path=attachment["file_path"]:
                self.open_attachment(path)
            )
            row.addWidget(button)
            layout.addLayout(row)
        layout.addStretch()
        self.tabs.addTab(page, "Attachments")

    def open_attachment(self, path: str) -> None:
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(path)):
            QMessageBox.warning(self, "Could not open attachment", path)
