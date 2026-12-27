import sqlite3
import json
import csv
import math
import mimetypes
import shutil
import uuid
from pathlib import Path
from typing import Optional, Sequence

MIXTURE_DETAIL_FIELDS = (
    "appearance", "color", "odor", "ph", "storage_conditions",
    "light_sensitivity", "moisture_sensitivity", "air_sensitivity",
    "inert_atmosphere", "container_type", "shelf_life",
    "storage_compatibility", "ghs_classification", "ghs_pictograms",
    "signal_word", "hazard_statements", "precautionary_statements",
    "ppe", "handling_precautions", "toxicity_info", "exposure_limits",
    "first_aid", "spill_procedures", "contamination_procedures",
    "disposal_instructions", "incompatible_chemicals", "firefighting_measures",
    "general_notes", "chemical_notes", "storage_notes", "sds_path",
    "molecular_weight", "manufacturer", "supplier", "catalog_number",
    "product_url", "ph_min", "ph_max", "has_ph", "tags",
    "alternative_names",
)


class Database:
    def __init__(self, path: str = "lab_manager.sqlite3") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.attachments_dir = Path.home() / ".labmanager" / "attachments"
        self.actor_id: str | None = None
        self.connection = sqlite3.connect(
            self.path, check_same_thread=False
        )
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.initialize()

    def close(self) -> None:
        self.connection.close()

    def initialize(self) -> None:
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS lab_trash (
                entity_type TEXT NOT NULL,
                entity_id INTEGER NOT NULL,
                deleted_by TEXT,
                deleted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (entity_type, entity_id)
            );
            CREATE INDEX IF NOT EXISTS lab_trash_deleted_at_idx
                ON lab_trash(deleted_at);

            CREATE TABLE IF NOT EXISTS reagents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                chemical_name TEXT,
                alternative_names TEXT,
                description TEXT,
                formula TEXT,
                molecular_weight TEXT,
                cas_number TEXT,
                ec_number TEXT,
                category TEXT,
                manufacturer TEXT,
                supplier TEXT,
                catalog_number TEXT,
                purity TEXT,
                concentration TEXT,
                physical_state TEXT,
                appearance TEXT,
                color TEXT,
                odor TEXT,
                ph TEXT,
                storage_temperature TEXT,
                storage_conditions TEXT,
                storage_location TEXT,
                light_sensitivity TEXT,
                moisture_sensitivity TEXT,
                air_sensitivity TEXT,
                inert_atmosphere TEXT,
                container_type TEXT,
                shelf_life TEXT,
                storage_compatibility TEXT,
                expiration_date TEXT,
                sds_path TEXT,
                technical_data_sheet TEXT,
                reference_links TEXT,
                ghs_classification TEXT,
                ghs_pictograms TEXT,
                signal_word TEXT,
                hazard_statements TEXT,
                precautionary_statements TEXT,
                ppe TEXT,
                handling_precautions TEXT,
                toxicity_info TEXT,
                exposure_limits TEXT,
                first_aid TEXT,
                spill_procedures TEXT,
                contamination_procedures TEXT,
                disposal_instructions TEXT,
                incompatible_chemicals TEXT,
                firefighting_measures TEXT,
                safety_notes TEXT,
                internal_notes TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                modified_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS mixtures (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT,
                formula TEXT,
                concentration TEXT,
                physical_state TEXT,
                appearance TEXT,
                color TEXT,
                odor TEXT,
                ph TEXT,
                storage_temperature TEXT,
                storage_conditions TEXT,
                storage_location TEXT,
                light_sensitivity TEXT,
                moisture_sensitivity TEXT,
                air_sensitivity TEXT,
                inert_atmosphere TEXT,
                container_type TEXT,
                shelf_life TEXT,
                storage_compatibility TEXT,
                expiration_date TEXT,
                safety_notes TEXT,
                ghs_classification TEXT,
                ghs_pictograms TEXT,
                signal_word TEXT,
                hazard_statements TEXT,
                precautionary_statements TEXT,
                ppe TEXT,
                handling_precautions TEXT,
                toxicity_info TEXT,
                exposure_limits TEXT,
                first_aid TEXT,
                spill_procedures TEXT,
                contamination_procedures TEXT,
                disposal_instructions TEXT,
                incompatible_chemicals TEXT,
                firefighting_measures TEXT,
                internal_notes TEXT,
                batch_amount REAL NOT NULL DEFAULT 100,
                batch_unit TEXT NOT NULL DEFAULT 'mL',
                version INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                modified_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS mixture_components (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mixture_id INTEGER NOT NULL,
                component_type TEXT NOT NULL CHECK (component_type IN ('reagent', 'mixture', 'note')),
                component_id INTEGER,
                quantity REAL,
                unit TEXT,
                concentration TEXT,
                sort_order INTEGER NOT NULL DEFAULT 0,
                parent_component_id INTEGER,
                step_notes TEXT,
                FOREIGN KEY (mixture_id) REFERENCES mixtures(id) ON DELETE RESTRICT
            );

            CREATE TABLE IF NOT EXISTS protocols (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                protocol_format TEXT NOT NULL CHECK (protocol_format IN ('steps', 'markdown')),
                description TEXT,
                purpose TEXT,
                materials TEXT,
                equipment TEXT,
                safety TEXT,
                estimated_duration TEXT,
                difficulty TEXT,
                author TEXT,
                content TEXT,
                tags TEXT,
                category TEXT,
                version INTEGER NOT NULL DEFAULT 1,
                archived INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                modified_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS inventory_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                category TEXT,
                entity_type TEXT,
                entity_id INTEGER,
                manufacturer TEXT,
                supplier TEXT,
                catalog_number TEXT,
                lot_number TEXT,
                quantity REAL NOT NULL DEFAULT 0,
                unit TEXT,
                initial_quantity REAL NOT NULL DEFAULT 0,
                storage_location TEXT,
                storage_temperature TEXT,
                expiration_date TEXT,
                date_received TEXT,
                date_opened TEXT,
                critical_threshold REAL NOT NULL DEFAULT 0,
                notes TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                modified_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS inventory_transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                inventory_id INTEGER NOT NULL,
                delta REAL NOT NULL,
                unit TEXT,
                transaction_type TEXT NOT NULL,
                reason TEXT,
                protocol_id INTEGER,
                journal_id INTEGER,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (inventory_id) REFERENCES inventory_items(id) ON DELETE RESTRICT
            );

            CREATE TABLE IF NOT EXISTS journal_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                entry_type TEXT,
                entry_date TEXT,
                content TEXT,
                tags TEXT,
                protocol_id INTEGER,
                reagent_id INTEGER,
                mixture_id INTEGER,
                owner_id TEXT,
                prepared_quantity REAL,
                prepared_unit TEXT,
                archived INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                modified_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS reagent_versions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                reagent_id INTEGER NOT NULL,
                version INTEGER NOT NULL,
                snapshot_json TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (reagent_id) REFERENCES reagents(id) ON DELETE RESTRICT
            );

            CREATE TABLE IF NOT EXISTS mixture_versions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mixture_id INTEGER NOT NULL,
                version INTEGER NOT NULL,
                snapshot_json TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (mixture_id) REFERENCES mixtures(id) ON DELETE RESTRICT
            );

            CREATE TABLE IF NOT EXISTS protocol_steps (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                protocol_id INTEGER NOT NULL,
                step_number INTEGER NOT NULL,
                instructions TEXT,
                duration TEXT,
                temperature TEXT,
                quantity TEXT,
                notes TEXT,
                warnings TEXT,
                FOREIGN KEY (protocol_id) REFERENCES protocols(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS protocol_references (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                protocol_id INTEGER NOT NULL,
                entity_type TEXT NOT NULL CHECK (entity_type IN ('reagent', 'mixture', 'inventory')),
                entity_id INTEGER NOT NULL,
                entity_name TEXT NOT NULL,
                entity_version INTEGER,
                snapshot_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (protocol_id, entity_type, entity_id),
                FOREIGN KEY (protocol_id) REFERENCES protocols(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS protocol_versions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                protocol_id INTEGER NOT NULL,
                version INTEGER NOT NULL,
                snapshot_json TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (protocol_id) REFERENCES protocols(id) ON DELETE RESTRICT
            );

            CREATE TABLE IF NOT EXISTS journal_versions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                journal_id INTEGER NOT NULL,
                version INTEGER NOT NULL,
                snapshot_json TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (journal_id) REFERENCES journal_entries(id) ON DELETE RESTRICT
            );

            CREATE TABLE IF NOT EXISTS journal_references (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                journal_id INTEGER NOT NULL,
                entity_type TEXT NOT NULL CHECK (entity_type IN ('protocol', 'reagent', 'mixture')),
                entity_id INTEGER NOT NULL,
                entity_name TEXT NOT NULL,
                entity_version INTEGER,
                snapshot_json TEXT NOT NULL,
                FOREIGN KEY (journal_id) REFERENCES journal_entries(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS journal_shares (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                journal_id INTEGER NOT NULL,
                user_id TEXT NOT NULL,
                can_view INTEGER NOT NULL DEFAULT 1,
                can_edit INTEGER NOT NULL DEFAULT 0,
                shared_by TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                modified_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (journal_id, user_id),
                FOREIGN KEY (journal_id) REFERENCES journal_entries(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS attachments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entity_type TEXT NOT NULL,
                entity_id INTEGER NOT NULL,
                file_name TEXT NOT NULL,
                file_path TEXT NOT NULL,
                mime_type TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entity_type TEXT NOT NULL,
                entity_id INTEGER,
                action TEXT NOT NULL,
                details TEXT,
                actor_id TEXT,
                before_json TEXT,
                after_json TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS inventory_notification_state (
                inventory_id INTEGER PRIMARY KEY,
                low_stock INTEGER NOT NULL DEFAULT 0,
                expiring INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (inventory_id) REFERENCES inventory_items(id) ON DELETE CASCADE
            );
            """
        )
        self.ensure_column("reagents", "user_created", "TEXT")
        self.ensure_column("reagents", "user_modified", "TEXT")
        self.ensure_column("reagents", "archived", "INTEGER NOT NULL DEFAULT 0")
        self.ensure_column("reagents", "version", "INTEGER NOT NULL DEFAULT 1")
        for column in (
            "appearance", "color", "odor", "ph", "storage_conditions",
            "light_sensitivity", "moisture_sensitivity", "air_sensitivity",
            "inert_atmosphere", "container_type", "shelf_life",
            "storage_compatibility", "technical_data_sheet", "reference_links",
            "ghs_classification", "ghs_pictograms", "signal_word",
            "hazard_statements", "precautionary_statements", "ppe",
            "handling_precautions", "toxicity_info", "exposure_limits",
            "first_aid", "spill_procedures", "contamination_procedures",
            "disposal_instructions", "incompatible_chemicals", "firefighting_measures",
            "general_notes", "chemical_notes", "storage_notes", "product_url",
            "ph_min", "ph_max", "has_ph", "tags",
        ):
            self.ensure_column("reagents", column, "TEXT")
        self.ensure_column("mixtures", "archived", "INTEGER NOT NULL DEFAULT 0")
        self.ensure_column("mixtures", "batch_amount", "REAL NOT NULL DEFAULT 100")
        self.ensure_column("mixtures", "batch_unit", "TEXT NOT NULL DEFAULT 'mL'")
        for column in (
            "appearance", "color", "odor", "ph", "storage_conditions",
            "light_sensitivity", "moisture_sensitivity", "air_sensitivity",
            "inert_atmosphere", "container_type", "shelf_life",
            "storage_compatibility", "ghs_classification", "ghs_pictograms",
            "signal_word", "hazard_statements", "precautionary_statements",
            "ppe", "handling_precautions", "toxicity_info", "exposure_limits",
            "first_aid", "spill_procedures", "contamination_procedures",
            "disposal_instructions", "incompatible_chemicals", "firefighting_measures",
            "general_notes", "chemical_notes", "storage_notes", "sds_path",
            "molecular_weight", "manufacturer", "supplier", "catalog_number",
            "product_url", "ph_min", "ph_max", "has_ph", "tags", "alternative_names",
        ):
            self.ensure_column("mixtures", column, "TEXT")
        self.ensure_column("inventory_items", "archived", "INTEGER NOT NULL DEFAULT 0")
        self.ensure_column("journal_entries", "version", "INTEGER NOT NULL DEFAULT 1")
        self.ensure_column("journal_entries", "protocol_version", "INTEGER")
        self.ensure_column("journal_entries", "reagent_version", "INTEGER")
        self.ensure_column("journal_entries", "mixture_version", "INTEGER")
        self.ensure_column("journal_entries", "prepared_quantity", "REAL")
        self.ensure_column("journal_entries", "prepared_unit", "TEXT")
        self.ensure_column("journal_entries", "owner_id", "TEXT")
        self.ensure_column("journal_entries", "archived", "INTEGER NOT NULL DEFAULT 0")
        self.connection.execute(
            "UPDATE journal_entries SET owner_id=("
            "SELECT actor_id FROM audit_log WHERE entity_type='journal' "
            "AND entity_id=journal_entries.id AND action='created' "
            "ORDER BY id LIMIT 1) WHERE owner_id IS NULL"
        )
        self.ensure_column("protocol_references", "snapshot_json", "TEXT NOT NULL DEFAULT '{}'")
        self.ensure_column("protocols", "author", "TEXT")
        self.ensure_column("protocols", "requires_booking", "TEXT")
        for column in (
            "equipment", "requires_booking", "reagent_name", "reagent_quantity",
            "reagent_unit",
        ):
            self.ensure_column("protocol_steps", column, "TEXT")
        self.ensure_column("mixture_components", "parent_component_id", "INTEGER")
        self.ensure_column("mixture_components", "step_notes", "TEXT")
        self.migrate_mixture_components()
        self.ensure_column("audit_log", "actor_id", "TEXT")
        self.ensure_column("audit_log", "before_json", "TEXT")
        self.ensure_column("audit_log", "after_json", "TEXT")
        for version_table, entity_type, entity_column in (
            ("reagent_versions", "reagent", "reagent_id"),
            ("mixture_versions", "mixture", "mixture_id"),
            ("protocol_versions", "protocol", "protocol_id"),
            ("journal_versions", "journal", "journal_id"),
        ):
            self.ensure_column(version_table, "created_by", "TEXT")
            self.execute(
                f"UPDATE {version_table} SET created_by=("
                "SELECT actor_id FROM audit_log "
                "WHERE entity_type=? "
                f"AND entity_id={version_table}.{entity_column} "
                "AND action IN ('updated', 'reverted') "
                "AND actor_id IS NOT NULL "
                "AND abs(julianday(created_at)-julianday("
                f"{version_table}.created_at))<0.0007 "
                "ORDER BY id DESC LIMIT 1) "
                "WHERE created_by IS NULL",
                (entity_type,),
            )
        for table in ("reagents", "mixtures"):
            for row in self.connection.execute(
                f"SELECT id, ph, ph_min, ph_max, has_ph FROM {table} "
                "WHERE ph IS NOT NULL AND trim(ph) != ''"
            ).fetchall():
                if row["ph_min"] is not None and row["ph_max"] is not None:
                    continue
                try:
                    legacy_ph = float(row["ph"])
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(legacy_ph) or not 0 <= legacy_ph <= 14:
                    continue
                self.connection.execute(
                    f"UPDATE {table} SET ph_min=COALESCE(ph_min, ?), "
                    "ph_max=COALESCE(ph_max, ?), has_ph=COALESCE(has_ph, 'Yes') WHERE id=?",
                    (str(legacy_ph), str(legacy_ph), row["id"]),
                )
        self.connection.commit()

    def ensure_column(self, table: str, column: str, definition: str) -> None:
        existing = {row["name"] for row in self.connection.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            self.connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def migrate_mixture_components(self) -> None:
        table = self.fetchone(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='mixture_components'"
        )
        columns = {
            row["name"]: row for row in self.connection.execute(
                "PRAGMA table_info(mixture_components)"
            )
        }
        if (
            table is not None
            and "'note'" in (table["sql"] or "")
            and not columns["component_id"]["notnull"]
        ):
            return
        self.connection.commit()
        self.connection.execute("PRAGMA foreign_keys = OFF")
        try:
            with self.connection:
                self.connection.execute(
                    "CREATE TABLE mixture_components_replacement ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "mixture_id INTEGER NOT NULL, "
                    "component_type TEXT NOT NULL "
                    "CHECK (component_type IN ('reagent', 'mixture', 'note')), "
                    "component_id INTEGER, quantity REAL, unit TEXT, "
                    "concentration TEXT, sort_order INTEGER NOT NULL DEFAULT 0, "
                    "parent_component_id INTEGER, step_notes TEXT, "
                    "FOREIGN KEY (mixture_id) REFERENCES mixtures(id) ON DELETE RESTRICT)"
                )
                self.connection.execute(
                    "INSERT INTO mixture_components_replacement "
                    "(id, mixture_id, component_type, component_id, quantity, unit, "
                    "concentration, sort_order, parent_component_id, step_notes) "
                    "SELECT id, mixture_id, component_type, component_id, quantity, unit, "
                    "concentration, sort_order, parent_component_id, step_notes "
                    "FROM mixture_components"
                )
                self.connection.execute("DROP TABLE mixture_components")
                self.connection.execute(
                    "ALTER TABLE mixture_components_replacement RENAME TO mixture_components"
                )
        finally:
            self.connection.execute("PRAGMA foreign_keys = ON")

    def execute(self, sql: str, parameters: Sequence[object] = ()) -> sqlite3.Cursor:
        cursor = self.connection.execute(sql, parameters)
        self.connection.commit()
        return cursor

    @staticmethod
    def inserted_id(cursor: sqlite3.Cursor) -> int:
        if cursor.lastrowid is None:
            raise sqlite3.DatabaseError("The database did not return an inserted row ID.")
        return cursor.lastrowid

    def get_setting(self, key: str, default=None):
        row = self.fetchone("SELECT value FROM settings WHERE key=?", (key,))
        if row is None:
            return default
        try:
            return json.loads(row["value"])
        except json.JSONDecodeError as error:
            raise ValueError(f"Saved setting '{key}' contains invalid JSON.") from error

    def set_setting(self, key: str, value) -> None:
        self.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)),
        )

    def existing_tags(self) -> list[str]:
        rows = self.fetchall(
            "SELECT tags FROM protocols WHERE tags IS NOT NULL AND trim(tags) != '' "
            "UNION ALL "
            "SELECT tags FROM journal_entries WHERE tags IS NOT NULL AND trim(tags) != '' "
            "UNION ALL "
            "SELECT tags FROM reagents WHERE tags IS NOT NULL AND trim(tags) != '' "
            "UNION ALL "
            "SELECT tags FROM mixtures WHERE tags IS NOT NULL AND trim(tags) != ''"
        )
        tags: dict[str, str] = {}
        for row in rows:
            for value in row["tags"].split(","):
                tag = value.strip()
                if tag:
                    tags.setdefault(tag.casefold(), tag)
        return sorted(tags.values(), key=str.casefold)

    def create_inventory_item(self, values: dict) -> int:
        quantity = float(values.get("quantity", 0))
        threshold = float(values.get("critical_threshold", 0))
        if not math.isfinite(quantity) or not math.isfinite(threshold) or quantity < 0 or threshold < 0:
            raise ValueError("Inventory quantity and threshold cannot be negative.")
        entity_type = values.get("entity_type")
        entity_id = values.get("entity_id")
        table = (
            {"reagent": "reagents", "mixture": "mixtures"}.get(entity_type)
            if isinstance(entity_type, str) else None
        )
        if table is None or entity_id is None:
            raise ValueError("Choose a reagent or mixture for this inventory item.")
        linked_entity = self.fetchone(
            f"SELECT name, archived FROM {table} WHERE id=?", (entity_id,)
        )
        if linked_entity is None or linked_entity["archived"]:
            raise ValueError("The linked reagent or mixture does not exist or is archived.")
        with self.connection:
            cursor = self.connection.execute(
                "INSERT INTO inventory_items "
                "(name, entity_type, entity_id, lot_number, quantity, unit, initial_quantity, "
                "storage_location, expiration_date, date_received, date_opened, "
                "critical_threshold, notes) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    linked_entity["name"], entity_type, entity_id,
                    values.get("lot_number"), quantity, values.get("unit"),
                    quantity, values.get("storage_location"), values.get("expiration_date"),
                    values.get("date_received"), values.get("date_opened"), threshold,
                    values.get("notes"),
                ),
            )
            inventory_id = self.inserted_id(cursor)
            self.connection.execute(
                "INSERT INTO inventory_transactions "
                "(inventory_id, delta, unit, transaction_type, reason) "
                "VALUES (?, ?, ?, 'initial', 'Initial stock')",
                (inventory_id, quantity, values.get("unit", "")),
            )
        self.audit(
            "inventory", inventory_id, "created", linked_entity["name"],
            after=self.snapshot_row("inventory_items", inventory_id),
        )
        return int(inventory_id)

    def update_inventory_item(self, inventory_id: int, values: dict) -> None:
        with self.connection:
            current = self.connection.execute(
                "SELECT * FROM inventory_items WHERE id=?", (inventory_id,)
            ).fetchone()
            if current is None:
                raise ValueError("Inventory item does not exist.")
            entity_type = values.get("entity_type")
            entity_id = values.get("entity_id")
            table = (
                {"reagent": "reagents", "mixture": "mixtures"}.get(entity_type)
                if isinstance(entity_type, str) else None
            )
            if table is None or entity_id is None:
                raise ValueError("Choose a reagent or mixture for this inventory item.")
            linked_entity = self.connection.execute(
                f"SELECT name, archived FROM {table} WHERE id=?", (entity_id,)
            ).fetchone()
            is_existing_link = (
                current["entity_type"] == entity_type
                and current["entity_id"] == entity_id
            )
            if linked_entity is None or (
                linked_entity["archived"] and not is_existing_link
            ):
                raise ValueError(
                    "The linked reagent or mixture does not exist or is archived."
                )
            quantity = float(values["quantity"])
            threshold = float(values["critical_threshold"])
            if not math.isfinite(quantity) or not math.isfinite(threshold) or quantity < 0 or threshold < 0:
                raise ValueError("Inventory quantity and threshold cannot be negative.")
            if (
                (current["unit"] or "").strip() != (values.get("unit") or "").strip()
                and float(current["quantity"]) != 0
            ):
                raise ValueError(
                    "Cannot change the unit of an item with stock on hand. "
                    "Adjust the stock to zero first."
                )
            delta = quantity - float(current["quantity"])
            self.connection.execute(
                "UPDATE inventory_items SET name=?, entity_type=?, entity_id=?, "
                "lot_number=?, quantity=?, unit=?, storage_location=?, expiration_date=?, date_received=?, "
                "date_opened=?, critical_threshold=?, notes=?, "
                "modified_at=CURRENT_TIMESTAMP WHERE id=?",
                (
                    linked_entity["name"], entity_type, entity_id,
                    values.get("lot_number"), quantity, values.get("unit"),
                    values.get("storage_location"), values.get("expiration_date"),
                    values.get("date_received"), values.get("date_opened"), threshold,
                    values.get("notes"), inventory_id,
                ),
            )
            if delta:
                transaction_unit = (
                    current["unit"]
                    if (current["unit"] or "").strip() != (values.get("unit") or "").strip()
                    else values.get("unit", current["unit"])
                )
                self.connection.execute(
                    "INSERT INTO inventory_transactions "
                    "(inventory_id, delta, unit, transaction_type, reason) "
                    "VALUES (?, ?, ?, 'correction', 'Metadata edit quantity correction')",
                    (inventory_id, delta, transaction_unit),
                )
        self.audit(
            "inventory", inventory_id, "updated", "Inventory item metadata updated",
            before=dict(current),
            after=self.snapshot_row("inventory_items", inventory_id),
        )

    def inventory_notification_transitions(
        self, inventory_id: int, low_stock: bool, expiring: bool
    ) -> tuple[bool, bool]:
        with self.connection:
            previous = self.connection.execute(
                "SELECT low_stock, expiring FROM inventory_notification_state WHERE inventory_id=?",
                (inventory_id,),
            ).fetchone()
            was_low = bool(previous["low_stock"]) if previous else False
            was_expiring = bool(previous["expiring"]) if previous else False
            self.connection.execute(
                "INSERT INTO inventory_notification_state (inventory_id, low_stock, expiring) "
                "VALUES (?, ?, ?) ON CONFLICT(inventory_id) DO UPDATE SET "
                "low_stock=excluded.low_stock, expiring=excluded.expiring",
                (inventory_id, int(low_stock), int(expiring)),
            )
        return low_stock and not was_low, expiring and not was_expiring

    def fetchall(self, sql: str, parameters: Sequence[object] = ()) -> list[sqlite3.Row]:
        return list(self.connection.execute(sql, parameters).fetchall())

    def fetchone(self, sql: str, parameters: Sequence[object] = ()) -> Optional[sqlite3.Row]:
        return self.connection.execute(sql, parameters).fetchone()

    def would_create_mixture_cycle(self, mixture_id: int, component_mixture_id: int) -> bool:
        if mixture_id == component_mixture_id:
            return True

        if not self.fetchone("SELECT id FROM mixtures WHERE id=?", (mixture_id,)):
            return False
        if not self.fetchone("SELECT id FROM mixtures WHERE id=?", (component_mixture_id,)):
            return False

        to_visit = [component_mixture_id]
        visited = set()
        while to_visit:
            current = to_visit.pop()
            if current in visited:
                continue
            if current == mixture_id:
                return True
            visited.add(current)
            rows = self.fetchall(
                "SELECT component_id FROM mixture_components "
                "WHERE mixture_id=? AND component_type='mixture'",
                (current,),
            )
            to_visit.extend(row["component_id"] for row in rows)
        return False

    def mixture_components(self, mixture_id: int) -> list[sqlite3.Row]:
        return self.fetchall(
            "SELECT mc.*, "
            "CASE mc.component_type "
            "WHEN 'reagent' THEN (SELECT name FROM reagents WHERE id=mc.component_id) "
            "WHEN 'mixture' THEN (SELECT name FROM mixtures WHERE id=mc.component_id) "
            "ELSE 'Preparation note' END AS component_name "
            "FROM mixture_components mc WHERE mc.mixture_id=? ORDER BY mc.sort_order, mc.id",
            (mixture_id,),
        )

    def mixture_components_would_cycle(
        self, mixture_id: int | None, components: list[dict]
    ) -> bool:
        proposed_owner = mixture_id
        for component in components:
            if component.get("component_type") != "mixture":
                continue
            start = int(component["component_id"])
            if proposed_owner is not None and start == proposed_owner:
                return True
            visited: set[int] = set()
            to_visit = [start]
            while to_visit:
                current = to_visit.pop()
                if current == proposed_owner and proposed_owner is not None:
                    return True
                if current in visited:
                    continue
                visited.add(current)
                if current == proposed_owner:
                    continue
                children = self.fetchall(
                    "SELECT component_id FROM mixture_components "
                    "WHERE mixture_id=? AND component_type='mixture'",
                    (current,),
                )
                to_visit.extend(int(row["component_id"]) for row in children)
        return False

    def save_mixture(
        self,
        mixture_id: int | None,
        values: dict,
        components: list[dict],
    ) -> int:
        if sum(component.get("component_type") != "note" for component in components) < 2:
            raise ValueError("A mixture must contain at least two components.")
        if not values.get("name", "").strip():
            raise ValueError("Mixture name is required.")
        if self.mixture_components_would_cycle(mixture_id, components):
            raise ValueError(
                "This composition would create a circular mixture dependency. "
                "Choose a different mixture."
            )

        defaults = {"batch_amount": 100, "batch_unit": "mL"}

        def normalized_value(field: str):
            value = values.get(field)
            if value is None or value == "":
                return defaults.get(field, "")
            return value.strip() if isinstance(value, str) else value

        before_snapshot = None
        existing_component_keys: set[tuple[str, int]] = set()
        with self.connection:
            if mixture_id is not None:
                existing = self.connection.execute(
                    "SELECT * FROM mixtures WHERE id=?", (mixture_id,)
                ).fetchone()
                if existing is None:
                    raise ValueError("The mixture being edited no longer exists.")
                old_components = [
                    dict(row) for row in self.connection.execute(
                        "SELECT * FROM mixture_components WHERE mixture_id=? ORDER BY sort_order",
                        (mixture_id,),
                    )
                ]
                existing_component_keys = {
                    (row["component_type"], int(row["component_id"]))
                    for row in old_components
                    if row["component_type"] != "note" and row["component_id"] is not None
                }
                snapshot = dict(existing)
                snapshot["components"] = old_components
                before_snapshot = snapshot
                self.connection.execute(
                    "INSERT INTO mixture_versions "
                    "(mixture_id, version, snapshot_json, created_by) "
                    "VALUES (?, ?, ?, ?)",
                    (
                        mixture_id, existing["version"],
                        json.dumps(snapshot, sort_keys=True), self.actor_id,
                    ),
                )
                fields = list(dict.fromkeys([
                    "name", "description", "formula", "concentration", "physical_state",
                    "storage_temperature", "storage_conditions", "storage_location",
                    "expiration_date", "safety_notes", "internal_notes", "batch_amount", "batch_unit",
                    *MIXTURE_DETAIL_FIELDS,
                ]))
                updates = ", ".join(f"{field}=?" for field in fields)
                parameters = [normalized_value(field) for field in fields]
                self.connection.execute(
                    f"UPDATE mixtures SET {updates}, version=version+1, "
                    "modified_at=CURRENT_TIMESTAMP WHERE id=?",
                    (*parameters, mixture_id),
                )
                self.connection.execute(
                    "DELETE FROM mixture_components WHERE mixture_id=?", (mixture_id,)
                )
            else:
                fields = list(dict.fromkeys([
                    "name", "description", "formula", "concentration", "physical_state",
                    "storage_temperature", "storage_conditions", "storage_location",
                    "expiration_date", "safety_notes", "internal_notes", "batch_amount", "batch_unit",
                    *MIXTURE_DETAIL_FIELDS,
                ]))
                parameters = [normalized_value(field) for field in fields]
                cursor = self.connection.execute(
                    f"INSERT INTO mixtures ({', '.join(fields)}) "
                    f"VALUES ({', '.join('?' for _ in fields)})",
                    parameters,
                )
                mixture_id = self.inserted_id(cursor)

            if mixture_id is None:
                raise sqlite3.DatabaseError("Mixture save did not produce an ID.")
            for sort_order, component in enumerate(components):
                component_type = component["component_type"]
                if component_type == "note":
                    note = str(component.get("step_notes") or "").strip()
                    if not note:
                        raise ValueError("Note-only steps must include a note.")
                    self.connection.execute(
                        "INSERT INTO mixture_components "
                        "(mixture_id, component_type, component_id, quantity, unit, "
                        "concentration, sort_order, parent_component_id, step_notes) "
                        "VALUES (?, 'note', NULL, NULL, '', '', ?, NULL, ?)",
                        (mixture_id, sort_order, note),
                    )
                    continue
                if component_type not in {"reagent", "mixture"}:
                    raise ValueError("Components must reference a reagent or mixture.")
                component_id = int(component["component_id"])
                target_table = "reagents" if component_type == "reagent" else "mixtures"
                target = self.connection.execute(
                    f"SELECT id, archived FROM {target_table} WHERE id=?", (component_id,)
                ).fetchone()
                if target is None:
                    raise ValueError(f"Selected {component_type} no longer exists.")
                if target["archived"] and (
                    component_type, component_id
                ) not in existing_component_keys:
                    raise ValueError(
                        f"Archived {component_type}s cannot be added to a mixture."
                    )
                quantity = float(component["quantity"])
                if not math.isfinite(quantity) or quantity <= 0:
                    raise ValueError("Component quantities must be greater than zero.")
                self.connection.execute(
                    "INSERT INTO mixture_components "
                    "(mixture_id, component_type, component_id, quantity, unit, concentration, "
                    "sort_order, parent_component_id, step_notes) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?)",
                    (
                        mixture_id, component_type, component_id, quantity,
                        component.get("unit", ""), component.get("concentration", ""), sort_order,
                        component.get("step_notes", ""),
                    ),
                )
        if mixture_id is None:
            raise sqlite3.DatabaseError("Mixture save did not produce an ID.")
        after_snapshot = self.snapshot_row("mixtures", mixture_id)
        after_snapshot["components"] = [
            dict(row) for row in self.fetchall(
                "SELECT * FROM mixture_components WHERE mixture_id=? ORDER BY sort_order",
                (mixture_id,),
            )
        ]
        self.audit(
            "mixture", mixture_id, "created" if before_snapshot is None else "updated",
            values["name"].strip(), before=before_snapshot, after=after_snapshot,
        )
        return int(mixture_id)

    def snapshot_row(self, table: str, row_id: int) -> dict:
        row = self.fetchone(f"SELECT * FROM {table} WHERE id=?", (row_id,))
        return dict(row) if row else {}

    def create_reagent_version(self, reagent_id: int) -> None:
        row = self.snapshot_row("reagents", reagent_id)
        if not row:
            return
        version = int(row.get("version", 1)) if "version" in row.keys() else 1
        self.execute(
            "INSERT INTO reagent_versions "
            "(reagent_id, version, snapshot_json, created_by) VALUES (?, ?, ?, ?)",
            (reagent_id, version, json.dumps(row, sort_keys=True), self.actor_id),
        )

    def create_mixture_version(self, mixture_id: int) -> None:
        row = self.snapshot_row("mixtures", mixture_id)
        if not row:
            return
        components = [dict(item) for item in self.fetchall(
            "SELECT * FROM mixture_components WHERE mixture_id=? ORDER BY sort_order",
            (mixture_id,),
        )]
        row["components"] = components
        version = int(row.get("version", 1))
        self.execute(
            "INSERT INTO mixture_versions "
            "(mixture_id, version, snapshot_json, created_by) VALUES (?, ?, ?, ?)",
            (mixture_id, version, json.dumps(row, sort_keys=True), self.actor_id),
        )

    def create_protocol_version(self, protocol_id: int) -> None:
        row = self.snapshot_row("protocols", protocol_id)
        if not row:
            return
        row["steps"] = [dict(item) for item in self.fetchall(
            "SELECT * FROM protocol_steps WHERE protocol_id=? ORDER BY step_number",
            (protocol_id,),
        )]
        row["references"] = [dict(item) for item in self.fetchall(
            "SELECT entity_type, entity_id, entity_name, entity_version, snapshot_json "
            "FROM protocol_references WHERE protocol_id=? ORDER BY entity_type, entity_name",
            (protocol_id,),
        )]
        version = int(row.get("version", 1))
        self.execute(
            "INSERT INTO protocol_versions "
            "(protocol_id, version, snapshot_json, created_by) "
            "VALUES (?, ?, ?, ?)",
            (protocol_id, version, json.dumps(row, sort_keys=True), self.actor_id),
        )

    def replace_protocol_references(self, protocol_id: int, references: list[dict]) -> None:
        with self.connection:
            self.connection.execute(
                "DELETE FROM protocol_references WHERE protocol_id=?", (protocol_id,)
            )
            for reference in references:
                entity_type = reference["entity_type"]
                if entity_type not in {"reagent", "mixture", "inventory"}:
                    raise ValueError(f"Unsupported protocol reference: {entity_type}")
                table = {"reagent": "reagents", "mixture": "mixtures", "inventory": "inventory_items"}[entity_type]
                entity = self.connection.execute(
                    f"SELECT * FROM {table} WHERE id=?", (reference["entity_id"],)
                ).fetchone()
                if entity is None:
                    raise ValueError(f"The selected {entity_type} no longer exists.")
                snapshot = self.capture_entity_snapshot(entity_type, int(entity["id"]))
                self.connection.execute(
                    "INSERT INTO protocol_references "
                    "(protocol_id, entity_type, entity_id, entity_name, entity_version, snapshot_json) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        protocol_id, entity_type, entity["id"], entity["name"],
                        entity["version"] if "version" in entity.keys() else None,
                        json.dumps(snapshot, sort_keys=True),
                    ),
                )

    def capture_entity_snapshot(self, entity_type: str, entity_id: int, ancestry: set[int] | None = None) -> dict:
        table_name = {
            "reagent": "reagents",
            "mixture": "mixtures",
            "inventory": "inventory_items",
            "protocol": "protocols",
        }[entity_type]
        entity = self.fetchone(f"SELECT * FROM {table_name} WHERE id=?", (entity_id,))
        if entity is None:
            raise ValueError(f"The selected {entity_type} no longer exists.")
        snapshot = {"entity_type": entity_type, "entity": dict(entity)}
        if entity_type == "mixture":
            ancestry = set() if ancestry is None else ancestry
            if entity_id in ancestry:
                snapshot["cycle_detected"] = True
                return snapshot
            ancestry = ancestry | {entity_id}
            children = []
            for component in self.mixture_components(entity_id):
                component_type = component["component_type"]
                component_id = component["component_id"]
                child_snapshot = (
                    None if component_type == "note"
                    else self.capture_entity_snapshot(component_type, component_id, ancestry)
                )
                children.append({
                    "component": dict(component),
                    "snapshot": child_snapshot,
                })
            snapshot["components"] = children
        elif entity_type == "protocol":
            snapshot["steps"] = [
                dict(step) for step in self.fetchall(
                    "SELECT step_number, instructions, equipment, requires_booking, duration, "
                    "reagent_name, reagent_quantity, reagent_unit, temperature, quantity, notes, warnings "
                    "FROM protocol_steps WHERE protocol_id=? ORDER BY step_number",
                    (entity_id,),
                )
            ]
            snapshot["references"] = [
                dict(reference) for reference in self.fetchall(
                    "SELECT entity_type, entity_id, entity_name, entity_version, snapshot_json "
                    "FROM protocol_references WHERE protocol_id=? ORDER BY entity_type, entity_name",
                    (entity_id,),
                )
            ]
        return snapshot

    def revert_entity_version(
        self, entity_type: str, entity_id: int, version: int
    ) -> None:
        version_tables = {
            "reagent": ("reagents", "reagent_versions", "reagent_id"),
            "mixture": ("mixtures", "mixture_versions", "mixture_id"),
            "protocol": ("protocols", "protocol_versions", "protocol_id"),
            "journal": ("journal_entries", "journal_versions", "journal_id"),
        }
        config = version_tables.get(entity_type)
        if config is None:
            raise ValueError(f"Unsupported history type: {entity_type}")
        table, versions_table, id_column = config
        columns_by_related_table = {
            "mixture_components": (
                "component_type", "component_id", "quantity", "unit",
                "concentration", "sort_order", "parent_component_id",
                "step_notes",
            ),
            "protocol_steps": (
                "step_number", "instructions", "equipment", "requires_booking",
                "duration", "reagent_name", "reagent_quantity", "reagent_unit",
                "temperature", "quantity", "notes", "warnings",
            ),
            "protocol_references": (
                "entity_type", "entity_id", "entity_name", "entity_version",
                "snapshot_json",
            ),
            "journal_references": (
                "entity_type", "entity_id", "entity_name", "entity_version",
                "snapshot_json",
            ),
        }
        with self.connection:
            target = self.connection.execute(
                f"SELECT snapshot_json FROM {versions_table} "
                f"WHERE {id_column}=? AND version=? ORDER BY id DESC LIMIT 1",
                (entity_id, version),
            ).fetchone()
            if target is None:
                raise ValueError("The selected history version is unavailable.")
            try:
                restored = json.loads(target["snapshot_json"])
            except (TypeError, json.JSONDecodeError) as error:
                raise ValueError("The selected history version is invalid.") from error
            if not isinstance(restored, dict):
                raise ValueError("The selected history version is invalid.")
            restored_entity = restored.get("entity", restored)
            if not isinstance(restored_entity, dict):
                raise ValueError("The selected history version has invalid record data.")
            current_row = self.connection.execute(
                f"SELECT * FROM {table} WHERE id=?", (entity_id,)
            ).fetchone()
            if current_row is None:
                raise ValueError("The record no longer exists.")
            current_entity = dict(current_row)
            current_snapshot = dict(current_entity)
            if entity_type == "mixture":
                current_snapshot["components"] = [
                    dict(row) for row in self.connection.execute(
                        "SELECT * FROM mixture_components "
                        "WHERE mixture_id=? ORDER BY sort_order, id",
                        (entity_id,),
                    )
                ]
            elif entity_type == "protocol":
                current_snapshot["steps"] = [
                    dict(row) for row in self.connection.execute(
                        "SELECT * FROM protocol_steps "
                        "WHERE protocol_id=? ORDER BY step_number, id",
                        (entity_id,),
                    )
                ]
                current_snapshot["references"] = [
                    dict(row) for row in self.connection.execute(
                        "SELECT entity_type, entity_id, entity_name, "
                        "entity_version, snapshot_json FROM protocol_references "
                        "WHERE protocol_id=? ORDER BY entity_type, entity_name",
                        (entity_id,),
                    )
                ]
            elif entity_type == "journal":
                current_snapshot["references"] = [
                    dict(row) for row in self.connection.execute(
                        "SELECT entity_type, entity_id, entity_name, "
                        "entity_version, snapshot_json FROM journal_references "
                        "WHERE journal_id=? ORDER BY entity_type",
                        (entity_id,),
                    )
                ]
            self.connection.execute(
                f"INSERT INTO {versions_table} "
                f"({id_column}, version, snapshot_json, created_by) "
                "VALUES (?, ?, ?, ?)",
                (
                    entity_id, current_entity.get("version", 1),
                    json.dumps(current_snapshot, sort_keys=True), self.actor_id,
                ),
            )
            table_columns = {
                row["name"] for row in self.connection.execute(
                    f"PRAGMA table_info({table})"
                )
            }
            metadata = {
                "id", "version", "created_at", "modified_at", "archived",
                "owner_id",
            }
            update_columns = [
                key for key in restored_entity
                if key in table_columns and key not in metadata
            ]
            if not update_columns:
                raise ValueError("The selected history version has no record data.")
            assignments = ", ".join(f"{key}=?" for key in update_columns)
            self.connection.execute(
                f"UPDATE {table} SET {assignments}, version=version+1, "
                "modified_at=CURRENT_TIMESTAMP WHERE id=?",
                (*(restored_entity[key] for key in update_columns), entity_id),
            )

            if entity_type == "mixture":
                components = restored.get("components", [])
                if not isinstance(components, list):
                    raise ValueError(
                        "The selected history version has invalid composition data."
                    )
                if self.mixture_components_would_cycle(entity_id, components):
                    raise ValueError(
                        "This historical composition would create a circular mixture."
                    )
                self.connection.execute(
                    "DELETE FROM mixture_components WHERE mixture_id=?",
                    (entity_id,),
                )
                component_columns = columns_by_related_table["mixture_components"]
                for entry in components:
                    component = entry.get("component", entry)
                    if component.get("component_type") != "note":
                        referenced_table = (
                            "reagents"
                            if component.get("component_type") == "reagent"
                            else "mixtures"
                        )
                        found = self.connection.execute(
                            f"SELECT 1 FROM {referenced_table} WHERE id=?",
                            (component.get("component_id"),),
                        ).fetchone()
                        if found is None:
                            raise ValueError(
                                "A component in this history version no longer exists."
                            )
                    names = ("mixture_id", *component_columns)
                    self.connection.execute(
                        "INSERT INTO mixture_components "
                        f"({', '.join(names)}) VALUES "
                        f"({', '.join('?' for _ in names)})",
                        (
                            entity_id,
                            *(component.get(column) for column in component_columns),
                        ),
                    )
            elif entity_type == "protocol":
                steps = restored.get("steps", [])
                references = restored.get("references", [])
                if not isinstance(steps, list) or not isinstance(references, list):
                    raise ValueError(
                        "The selected history version has invalid protocol data."
                    )
                self.connection.execute(
                    "DELETE FROM protocol_steps WHERE protocol_id=?", (entity_id,)
                )
                step_columns = columns_by_related_table["protocol_steps"]
                for step in steps:
                    names = ("protocol_id", *step_columns)
                    self.connection.execute(
                        "INSERT INTO protocol_steps "
                        f"({', '.join(names)}) VALUES "
                        f"({', '.join('?' for _ in names)})",
                        (
                            entity_id,
                            *(step.get(column) for column in step_columns),
                        ),
                    )
                self.connection.execute(
                    "DELETE FROM protocol_references WHERE protocol_id=?",
                    (entity_id,),
                )
                reference_columns = columns_by_related_table[
                    "protocol_references"
                ]
                for reference in references:
                    names = ("protocol_id", *reference_columns)
                    self.connection.execute(
                        "INSERT INTO protocol_references "
                        f"({', '.join(names)}) VALUES "
                        f"({', '.join('?' for _ in names)})",
                        (
                            entity_id,
                            *(reference.get(column) for column in reference_columns),
                        ),
                    )
            elif entity_type == "journal":
                references = restored.get("references", [])
                if not isinstance(references, list):
                    raise ValueError(
                        "The selected history version has invalid journal data."
                    )
                self.connection.execute(
                    "DELETE FROM journal_references WHERE journal_id=?",
                    (entity_id,),
                )
                reference_columns = columns_by_related_table[
                    "journal_references"
                ]
                for reference in references:
                    names = ("journal_id", *reference_columns)
                    self.connection.execute(
                        "INSERT INTO journal_references "
                        f"({', '.join(names)}) VALUES "
                        f"({', '.join('?' for _ in names)})",
                        (
                            entity_id,
                            *(reference.get(column) for column in reference_columns),
                        ),
                    )
            after_snapshot = dict(self.connection.execute(
                f"SELECT * FROM {table} WHERE id=?", (entity_id,)
            ).fetchone())
            if entity_type == "mixture":
                after_snapshot["components"] = [
                    dict(row) for row in self.connection.execute(
                        "SELECT * FROM mixture_components "
                        "WHERE mixture_id=? ORDER BY sort_order, id",
                        (entity_id,),
                    )
                ]
            elif entity_type == "protocol":
                after_snapshot["steps"] = [
                    dict(row) for row in self.connection.execute(
                        "SELECT * FROM protocol_steps "
                        "WHERE protocol_id=? ORDER BY step_number, id",
                        (entity_id,),
                    )
                ]
                after_snapshot["references"] = [
                    dict(row) for row in self.connection.execute(
                        "SELECT entity_type, entity_id, entity_name, "
                        "entity_version, snapshot_json FROM protocol_references "
                        "WHERE protocol_id=? ORDER BY entity_type, entity_name",
                        (entity_id,),
                    )
                ]
            elif entity_type == "journal":
                after_snapshot["references"] = [
                    dict(row) for row in self.connection.execute(
                        "SELECT entity_type, entity_id, entity_name, "
                        "entity_version, snapshot_json FROM journal_references "
                        "WHERE journal_id=? ORDER BY entity_type",
                        (entity_id,),
                    )
                ]
            self.audit(
                entity_type, entity_id, "reverted",
                f"Restored version {version}",
                before=current_snapshot, after=after_snapshot,
            )

    def save_journal_entry(self, entry_id: int | None, values: dict) -> int:
        if not values.get("title", "").strip():
            raise ValueError("Journal entry title is required.")
        entity_ids = {
            "protocol": values.get("protocol_id"),
            "reagent": values.get("reagent_id"),
            "mixture": values.get("mixture_id"),
        }
        with self.connection:
            old_version = 0
            before_snapshot = None
            previous_reference_keys: set[tuple[str, int]] = set()
            inventory_audit_events: list[dict] = []
            if entry_id is not None:
                previous = self.connection.execute(
                    "SELECT * FROM journal_entries WHERE id=?", (entry_id,)
                ).fetchone()
                if previous is None:
                    raise ValueError("Journal entry no longer exists.")
                old_version = int(previous["version"])
                historical = dict(previous)
                historical["references"] = [
                    dict(reference) for reference in self.connection.execute(
                        "SELECT entity_type, entity_id, entity_name, entity_version, snapshot_json "
                        "FROM journal_references WHERE journal_id=? ORDER BY entity_type",
                        (entry_id,),
                    )
                ]
                before_snapshot = historical
                previous_reference_keys = {
                    (reference["entity_type"], int(reference["entity_id"]))
                    for reference in historical["references"]
                }
                self.connection.execute(
                    "INSERT INTO journal_versions "
                    "(journal_id, version, snapshot_json, created_by) "
                    "VALUES (?, ?, ?, ?)",
                    (
                        entry_id, old_version,
                        json.dumps(historical, sort_keys=True), self.actor_id,
                    ),
                )

            entity_versions = {}
            entity_snapshots = {}
            entity_tables = {
                "protocol": "protocols",
                "reagent": "reagents",
                "mixture": "mixtures",
            }
            for entity_type, referenced_id in entity_ids.items():
                if referenced_id is None:
                    entity_versions[entity_type] = None
                    continue
                entity = self.connection.execute(
                    f"SELECT * FROM {entity_tables[entity_type]} WHERE id=?",
                    (referenced_id,),
                ).fetchone()
                if entity is None:
                    raise ValueError(f"Referenced {entity_type} no longer exists.")
                if entity["archived"] and (
                    entity_type, int(referenced_id)
                ) not in previous_reference_keys:
                    raise ValueError(f"Archived {entity_type}s cannot be newly referenced.")
                entity_versions[entity_type] = entity["version"] if "version" in entity.keys() else None
                entity_snapshots[entity_type] = self.capture_entity_snapshot(
                    entity_type, int(referenced_id)
                )

            version = old_version + 1
            if entry_id is None:
                cursor = self.connection.execute(
                    "INSERT INTO journal_entries "
                    "(title, entry_type, entry_date, content, tags, protocol_id, reagent_id, mixture_id, "
                    "owner_id, protocol_version, reagent_version, mixture_version, "
                    "prepared_quantity, prepared_unit, version) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        values["title"].strip(), values.get("entry_type"), values.get("entry_date"),
                        values.get("content"), values.get("tags"), entity_ids["protocol"],
                        entity_ids["reagent"], entity_ids["mixture"], self.actor_id,
                        entity_versions["protocol"], entity_versions["reagent"],
                        entity_versions["mixture"], values.get("prepared_quantity"),
                        values.get("prepared_unit"), version,
                    ),
                )
                entry_id = self.inserted_id(cursor)
            else:
                self.connection.execute(
                    "UPDATE journal_entries SET title=?, entry_type=?, entry_date=?, content=?, tags=?, "
                    "protocol_id=?, reagent_id=?, mixture_id=?, protocol_version=?, reagent_version=?, "
                    "mixture_version=?, prepared_quantity=?, prepared_unit=?, "
                    "version=version+1, modified_at=CURRENT_TIMESTAMP WHERE id=?",
                    (
                        values["title"].strip(), values.get("entry_type"), values.get("entry_date"),
                        values.get("content"), values.get("tags"), entity_ids["protocol"],
                        entity_ids["reagent"], entity_ids["mixture"],
                        entity_versions["protocol"], entity_versions["reagent"],
                        entity_versions["mixture"], values.get("prepared_quantity"),
                        values.get("prepared_unit"), entry_id,
                    ),
                )

            self.connection.execute(
                "DELETE FROM journal_references WHERE journal_id=?", (entry_id,)
            )
            for entity_type, referenced_id in entity_ids.items():
                if referenced_id is None:
                    continue
                snapshot = entity_snapshots[entity_type]
                self.connection.execute(
                    "INSERT INTO journal_references "
                    "(journal_id, entity_type, entity_id, entity_name, entity_version, snapshot_json) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        entry_id, entity_type, referenced_id,
                        snapshot["entity"]["name"], entity_versions[entity_type],
                        json.dumps(snapshot, sort_keys=True),
                    ),
                )
            for usage in values.get("inventory_usages", []):
                inventory_id = int(usage["inventory_id"])
                amount = float(usage["quantity"])
                item = self.connection.execute(
                    "SELECT * FROM inventory_items WHERE id=? AND archived=0",
                    (inventory_id,),
                ).fetchone()
                if item is None:
                    raise ValueError("A selected inventory item no longer exists.")
                if not math.isfinite(amount) or amount <= 0:
                    raise ValueError("Consumed quantities must be greater than zero.")
                if (item["unit"] or "").strip() != usage["unit"].strip():
                    raise ValueError(
                        f"Unit mismatch for {usage.get('item_name', 'inventory item')}: "
                        f"inventory uses '{item['unit']}', but consumption uses '{usage['unit']}'."
                    )
                remaining = float(item["quantity"]) - amount
                if remaining < 0:
                    raise ValueError(
                        f"Insufficient stock for {usage.get('item_name', 'inventory item')}."
                    )
                self.connection.execute(
                    "UPDATE inventory_items SET quantity=?, modified_at=CURRENT_TIMESTAMP WHERE id=?",
                    (remaining, inventory_id),
                )
                self.connection.execute(
                    "INSERT INTO inventory_transactions "
                    "(inventory_id, delta, unit, transaction_type, reason, protocol_id, journal_id) "
                    "VALUES (?, ?, ?, 'use', ?, ?, ?)",
                    (
                        inventory_id, -amount, usage["unit"], usage.get("reason", ""),
                        entity_ids["protocol"], entry_id,
                    ),
                )
                updated_item = self.connection.execute(
                    "SELECT * FROM inventory_items WHERE id=?", (inventory_id,)
                ).fetchone()
                inventory_audit_events.append({
                    "inventory_id": inventory_id,
                    "action": "stock_used",
                    "details": f"Consumed {amount:g} {usage['unit']} from journal entry {entry_id}",
                    "before": dict(item),
                    "after": dict(updated_item) if updated_item else None,
                })
            inventory_output = values.get("inventory_output")
            if inventory_output is not None:
                mixture_id = entity_ids["mixture"]
                if mixture_id is None:
                    raise ValueError("Select the prepared mixture before adding it to inventory.")
                prepared_quantity = float(values.get("prepared_quantity") or 0)
                if not math.isfinite(prepared_quantity) or prepared_quantity <= 0:
                    raise ValueError("Prepared quantity must be greater than zero.")
                mixture = self.connection.execute(
                    "SELECT name, archived FROM mixtures WHERE id=?", (mixture_id,)
                ).fetchone()
                if mixture is None or mixture["archived"]:
                    raise ValueError("The prepared mixture no longer exists or is archived.")
                output_cursor = self.connection.execute(
                    "INSERT INTO inventory_items "
                    "(name, entity_type, entity_id, lot_number, quantity, unit, initial_quantity, "
                    "storage_location, expiration_date, critical_threshold, notes) "
                    "VALUES (?, 'mixture', ?, ?, ?, ?, ?, ?, ?, 0, ?)",
                    (
                        mixture["name"], mixture_id, inventory_output.get("lot_number"),
                        prepared_quantity, values.get("prepared_unit"), prepared_quantity,
                        inventory_output.get("storage_location"), inventory_output.get("expiration_date"),
                        f"Prepared from journal entry {entry_id}",
                    ),
                )
                output_id = self.inserted_id(output_cursor)
                self.connection.execute(
                    "INSERT INTO inventory_transactions "
                    "(inventory_id, delta, unit, transaction_type, reason, journal_id) "
                    "VALUES (?, ?, ?, 'initial', 'Mixture preparation', ?)",
                    (output_id, prepared_quantity, values.get("prepared_unit"), entry_id),
                )
                output_item = self.connection.execute(
                    "SELECT * FROM inventory_items WHERE id=?", (output_id,)
                ).fetchone()
                inventory_audit_events.append({
                    "inventory_id": output_id,
                    "action": "created",
                    "details": "Created from mixture preparation",
                    "before": None,
                    "after": dict(output_item) if output_item else None,
                })
        after_row = self.fetchone(
            "SELECT * FROM journal_entries WHERE id=?", (entry_id,)
        )
        if after_row is None:
            raise sqlite3.DatabaseError("Saved journal entry could not be loaded.")
        after_snapshot = dict(after_row)
        after_snapshot["references"] = [
            dict(reference) for reference in self.fetchall(
                "SELECT entity_type, entity_id, entity_name, entity_version, snapshot_json "
                "FROM journal_references WHERE journal_id=? ORDER BY entity_type",
                (entry_id,),
            )
        ]
        self.audit(
            "journal", entry_id, "created" if old_version == 0 else "updated",
            f"Version {version}", before=before_snapshot, after=after_snapshot,
        )
        for event in inventory_audit_events:
            self.audit(
                "inventory", event["inventory_id"], event["action"], event["details"],
                before=event["before"], after=event["after"],
            )
        if entry_id is None:
            raise sqlite3.DatabaseError("Journal save did not produce an ID.")
        return int(entry_id)

    @staticmethod
    def entity_table(entity_type: str) -> str:
        tables = {
            "reagent": "reagents",
            "mixture": "mixtures",
            "protocol": "protocols",
            "inventory": "inventory_items",
            "journal": "journal_entries",
        }
        try:
            return tables[entity_type]
        except KeyError as error:
            raise ValueError(f"Unsupported entity type: {entity_type}") from error

    def entity_dependencies(self, entity_type: str, entity_id: int) -> list[dict]:
        queries = {
            "reagent": (
                (
                    "SELECT 'mixture' AS entity_type, m.id, m.name, "
                    "'Used as a component in a mixture' AS relation "
                    "FROM mixture_components c JOIN mixtures m ON m.id=c.mixture_id "
                    "WHERE c.component_type='reagent' AND c.component_id=?",
                ),
                (
                    "SELECT 'protocol' AS entity_type, p.id, p.name, "
                    "'Referenced by a protocol' AS relation "
                    "FROM protocol_references r JOIN protocols p ON p.id=r.protocol_id "
                    "WHERE r.entity_type='reagent' AND r.entity_id=?",
                ),
                (
                    "SELECT 'inventory' AS entity_type, i.id, i.name, "
                    "'Linked to an inventory lot' AS relation "
                    "FROM inventory_items i WHERE i.entity_type='reagent' AND i.entity_id=?",
                ),
                (
                    "SELECT 'journal' AS entity_type, j.id, j.title AS name, "
                    "'Referenced by a journal entry' AS relation "
                    "FROM journal_entries j WHERE j.reagent_id=?",
                ),
                (
                    "SELECT 'journal' AS entity_type, j.id, j.title AS name, "
                    "'Saved in a journal reference snapshot' AS relation "
                    "FROM journal_references r JOIN journal_entries j ON j.id=r.journal_id "
                    "WHERE r.entity_type='reagent' AND r.entity_id=?",
                ),
            ),
            "mixture": (
                (
                    "SELECT 'mixture' AS entity_type, m.id, m.name, "
                    "'Used as a component in another mixture' AS relation "
                    "FROM mixture_components c JOIN mixtures m ON m.id=c.mixture_id "
                    "WHERE c.component_type='mixture' AND c.component_id=?",
                ),
                (
                    "SELECT 'protocol' AS entity_type, p.id, p.name, "
                    "'Referenced by a protocol' AS relation "
                    "FROM protocol_references r JOIN protocols p ON p.id=r.protocol_id "
                    "WHERE r.entity_type='mixture' AND r.entity_id=?",
                ),
                (
                    "SELECT 'inventory' AS entity_type, i.id, i.name, "
                    "'Linked to an inventory lot' AS relation "
                    "FROM inventory_items i WHERE i.entity_type='mixture' AND i.entity_id=?",
                ),
                (
                    "SELECT 'journal' AS entity_type, j.id, j.title AS name, "
                    "'Referenced by a journal entry' AS relation "
                    "FROM journal_entries j WHERE j.mixture_id=?",
                ),
                (
                    "SELECT 'journal' AS entity_type, j.id, j.title AS name, "
                    "'Saved in a journal reference snapshot' AS relation "
                    "FROM journal_references r JOIN journal_entries j ON j.id=r.journal_id "
                    "WHERE r.entity_type='mixture' AND r.entity_id=?",
                ),
            ),
            "protocol": (
                (
                    "SELECT 'journal' AS entity_type, j.id, j.title AS name, "
                    "'Referenced by a journal entry' AS relation "
                    "FROM journal_entries j WHERE j.protocol_id=?",
                ),
                (
                    "SELECT 'journal' AS entity_type, j.id, j.title AS name, "
                    "'Saved in a journal reference snapshot' AS relation "
                    "FROM journal_references r JOIN journal_entries j ON j.id=r.journal_id "
                    "WHERE r.entity_type='protocol' AND r.entity_id=?",
                ),
                (
                    "SELECT 'inventory' AS entity_type, i.id, i.name, "
                    "'Referenced by an inventory transaction' AS relation "
                    "FROM inventory_transactions t JOIN inventory_items i ON i.id=t.inventory_id "
                    "WHERE t.protocol_id=?",
                ),
            ),
            "inventory": (
                (
                    "SELECT 'protocol' AS entity_type, p.id, p.name, "
                    "'Referenced by a protocol' AS relation "
                    "FROM protocol_references r JOIN protocols p ON p.id=r.protocol_id "
                    "WHERE r.entity_type='inventory' AND r.entity_id=?",
                ),
                (
                    "SELECT 'journal' AS entity_type, j.id, j.title AS name, "
                    "'Referenced by an inventory transaction' AS relation "
                    "FROM inventory_transactions t JOIN journal_entries j ON j.id=t.journal_id "
                    "WHERE t.inventory_id=? AND t.journal_id IS NOT NULL",
                ),
            ),
            "journal": (
                (
                    "SELECT 'inventory' AS entity_type, i.id, i.name, "
                    "'Has inventory transactions from this journal entry' AS relation "
                    "FROM inventory_transactions t JOIN inventory_items i ON i.id=t.inventory_id "
                    "WHERE t.journal_id=?",
                ),
            ),
        }
        try:
            dependency_queries = queries[entity_type]
        except KeyError as error:
            raise ValueError(f"Unsupported entity type: {entity_type}") from error
        dependencies: dict[tuple[str, int, str], dict] = {}
        for (query,) in dependency_queries:
            for row in self.fetchall(query, (entity_id,)):
                dependency = dict(row)
                key = (
                    dependency["entity_type"],
                    dependency["id"],
                    dependency["relation"],
                )
                dependencies[key] = dependency
        return sorted(
            dependencies.values(),
            key=lambda item: (item["entity_type"], item["name"].casefold()),
        )

    def archive_entity(self, entity_type: str, entity_id: int) -> None:
        table = self.entity_table(entity_type)
        row = self.fetchone(f"SELECT * FROM {table} WHERE id=?", (entity_id,))
        if row is None:
            raise ValueError(f"The selected {entity_type} no longer exists.")
        name = row["title"] if entity_type == "journal" else row["name"]
        before = dict(row)
        with self.connection:
            self.connection.execute(
                f"UPDATE {table} SET archived=1, modified_at=CURRENT_TIMESTAMP WHERE id=?",
                (entity_id,),
            )
        self.audit(
            entity_type, entity_id, "archived", name, before=before,
            after=self.snapshot_row(table, entity_id),
        )

    def trash_entity(
        self, entity_type: str, entity_id: int, deleted_by: str | None
    ) -> None:
        table = self.entity_table(entity_type)
        row = self.fetchone(f"SELECT * FROM {table} WHERE id=?", (entity_id,))
        if row is None:
            raise ValueError(f"The selected {entity_type} no longer exists.")
        name = row["title"] if entity_type == "journal" else row["name"]
        before = dict(row)
        with self.connection:
            self.connection.execute(
                f"UPDATE {table} SET archived=1, modified_at=CURRENT_TIMESTAMP WHERE id=?",
                (entity_id,),
            )
            self.connection.execute(
                "INSERT INTO lab_trash (entity_type, entity_id, deleted_by) "
                "VALUES (?, ?, ?) ON CONFLICT(entity_type, entity_id) DO UPDATE SET "
                "deleted_by=excluded.deleted_by, deleted_at=CURRENT_TIMESTAMP",
                (entity_type, entity_id, deleted_by),
            )
        self.audit(
            entity_type, entity_id, "moved_to_trash", name, before=before,
            after=self.snapshot_row(table, entity_id),
        )

    def restore_trash_entity(self, entity_type: str, entity_id: int) -> None:
        table = self.entity_table(entity_type)
        row = self.fetchone(
            f"SELECT * FROM {table} WHERE id=? AND EXISTS ("
            "SELECT 1 FROM lab_trash WHERE entity_type=? AND entity_id=?)",
            (entity_id, entity_type, entity_id),
        )
        if row is None:
            raise ValueError("The selected item is no longer in Trash.")
        name = row["title"] if entity_type == "journal" else row["name"]
        before = dict(row)
        with self.connection:
            self.connection.execute(
                f"UPDATE {table} SET archived=0, modified_at=CURRENT_TIMESTAMP WHERE id=?",
                (entity_id,),
            )
            self.connection.execute(
                "DELETE FROM lab_trash WHERE entity_type=? AND entity_id=?",
                (entity_type, entity_id),
            )
        self.audit(
            entity_type, entity_id, "restored_from_trash", name, before=before,
            after=self.snapshot_row(table, entity_id),
        )

    def trash_entities(
        self, actor_id: str | None = None, include_all: bool = False
    ) -> list[dict]:
        rows: list[dict] = []
        for entity_type, table, name_column in (
            ("reagent", "reagents", "name"),
            ("mixture", "mixtures", "name"),
            ("protocol", "protocols", "name"),
            ("inventory", "inventory_items", "name"),
            ("journal", "journal_entries", "title"),
        ):
            access_clause = "" if include_all else " AND t.deleted_by IS ?"
            query = (
                f"SELECT t.entity_type, t.entity_id AS id, t.deleted_by, t.deleted_at, "
                f"{name_column} AS name"
                f"{', e.owner_id' if entity_type == 'journal' else ''} "
                f"FROM lab_trash t JOIN {table} e ON e.id=t.entity_id "
                "WHERE t.entity_type=?"
                + access_clause
                + " ORDER BY t.deleted_at DESC"
            )
            parameters: tuple = (
                (entity_type,) if include_all else (entity_type, actor_id)
            )
            rows.extend(dict(row) for row in self.fetchall(query, parameters))
        return sorted(rows, key=lambda item: item["deleted_at"], reverse=True)

    def purge_trash_entity(self, entity_type: str, entity_id: int) -> None:
        self._permanently_delete_entity(
            entity_type, entity_id, from_trash=True
        )

    def delete_archived_entity(self, entity_type: str, entity_id: int) -> None:
        self._permanently_delete_entity(
            entity_type, entity_id, from_trash=False
        )

    def _permanently_delete_entity(
        self, entity_type: str, entity_id: int, *, from_trash: bool
    ) -> None:
        table = self.entity_table(entity_type)
        if from_trash:
            row = self.fetchone(
                f"SELECT * FROM {table} WHERE id=? AND EXISTS ("
                "SELECT 1 FROM lab_trash WHERE entity_type=? AND entity_id=?)",
                (entity_id, entity_type, entity_id),
            )
        else:
            row = self.fetchone(
                f"SELECT * FROM {table} WHERE id=? AND archived=1 AND NOT EXISTS ("
                "SELECT 1 FROM lab_trash WHERE entity_type=? AND entity_id=?)",
                (entity_id, entity_type, entity_id),
            )
        if row is None:
            location = "Trash" if from_trash else "Archive"
            raise ValueError(f"The selected item is no longer in {location}.")
        dependencies = self.entity_dependencies(entity_type, entity_id)
        if dependencies:
            names = ", ".join(
                f"{item['entity_type']}: {item['name']}" for item in dependencies
            )
            raise ValueError(
                f"Cannot permanently delete this item while records depend on it: {names}"
            )
        name = row["title"] if entity_type == "journal" else row["name"]
        attachment_rows = self.fetchall(
            "SELECT id, file_path FROM attachments WHERE entity_type=? AND entity_id=?",
            (entity_type, entity_id),
        )
        attachment_paths = []
        for attachment in attachment_rows:
            path = Path(attachment["file_path"])
            try:
                path.resolve().relative_to(self.attachments_dir.resolve())
            except ValueError as error:
                raise ValueError(
                    "Cannot permanently delete an attachment outside the managed attachments folder."
                ) from error
            attachment_paths.append(path)
        try:
            with self.connection:
                if entity_type == "mixture":
                    self.connection.execute(
                        "DELETE FROM mixture_components WHERE mixture_id=?",
                        (entity_id,),
                    )
                elif entity_type == "protocol":
                    self.connection.execute(
                        "DELETE FROM protocol_versions WHERE protocol_id=?",
                        (entity_id,),
                    )
                elif entity_type == "journal":
                    self.connection.execute(
                        "DELETE FROM journal_versions WHERE journal_id=?",
                        (entity_id,),
                    )
                self.connection.execute(
                    "DELETE FROM attachments WHERE entity_type=? AND entity_id=?",
                    (entity_type, entity_id),
                )
                if from_trash:
                    self.connection.execute(
                        "DELETE FROM lab_trash WHERE entity_type=? AND entity_id=?",
                        (entity_type, entity_id),
                    )
                self.connection.execute(f"DELETE FROM {table} WHERE id=?", (entity_id,))
                for path in attachment_paths:
                    path.unlink(missing_ok=True)
        except sqlite3.IntegrityError as error:
            raise ValueError(
                "Cannot permanently delete this item because another record still references it."
            ) from error
        self.audit(entity_type, entity_id, "permanently_deleted", name, before=dict(row))

    def empty_trash(
        self, actor_id: str | None = None,
        journal_owner_id: str | None = None,
    ) -> dict:
        deleted = 0
        blocked: list[dict] = []
        for item in self.trash_entities(actor_id, include_all=actor_id is None):
            if (
                item["entity_type"] == "journal"
                and item.get("owner_id") != journal_owner_id
            ):
                continue
            try:
                self.purge_trash_entity(item["entity_type"], item["id"])
            except ValueError as error:
                blocked.append({
                    "entity_type": item["entity_type"],
                    "id": item["id"],
                    "name": item["name"],
                    "reason": str(error),
                })
            else:
                deleted += 1
        return {"deleted": deleted, "blocked": blocked}

    def purge_expired_trash(self, retention_days: int) -> list[dict]:
        expired = self.fetchall(
            "SELECT entity_type, entity_id FROM lab_trash "
            "WHERE deleted_at < datetime('now', ?)",
            (f"-{retention_days} days",),
        )
        blocked: list[dict] = []
        for item in expired:
            try:
                self.purge_trash_entity(item["entity_type"], item["entity_id"])
            except ValueError as error:
                blocked.append({
                    "entity_type": item["entity_type"],
                    "id": item["entity_id"],
                    "reason": str(error),
                })
        return blocked

    def restore_entity(self, entity_type: str, entity_id: int) -> None:
        table = self.entity_table(entity_type)
        row = self.fetchone(f"SELECT * FROM {table} WHERE id=?", (entity_id,))
        if row is None:
            raise ValueError(f"The selected {entity_type} no longer exists.")
        name = row["title"] if entity_type == "journal" else row["name"]
        before = dict(row)
        with self.connection:
            self.connection.execute(
                f"UPDATE {table} SET archived=0, modified_at=CURRENT_TIMESTAMP WHERE id=?",
                (entity_id,),
            )
        self.audit(
            entity_type, entity_id, "restored", name, before=before,
            after=self.snapshot_row(table, entity_id),
        )

    def archived_entities(self) -> list[dict]:
        archived: list[dict] = []
        for entity_type, table, name_column in (
            ("reagent", "reagents", "name"),
            ("mixture", "mixtures", "name"),
            ("protocol", "protocols", "name"),
            ("inventory", "inventory_items", "name"),
            ("journal", "journal_entries", "title"),
        ):
            owner_filter = (
                " AND owner_id IS ?"
                if entity_type == "journal" and self.actor_id is not None
                else ""
            )
            parameters = (
                (entity_type, self.actor_id)
                if owner_filter
                else (entity_type,)
            )
            for row in self.fetchall(
                f"SELECT id, {name_column} AS name, modified_at"
                f"{', owner_id' if entity_type == 'journal' else ''} FROM {table} "
                f"WHERE archived=1 AND NOT EXISTS ("
                f"SELECT 1 FROM lab_trash t WHERE t.entity_type=? "
                f"AND t.entity_id={table}.id){owner_filter} "
                "ORDER BY modified_at DESC",
                parameters,
            ):
                archived.append({
                    "entity_type": entity_type,
                    "id": row["id"],
                    "name": row["name"],
                    "modified_at": row["modified_at"],
                    **(
                        {"owner_id": row["owner_id"]}
                        if entity_type == "journal" else {}
                    ),
                })
        return sorted(archived, key=lambda item: item["modified_at"], reverse=True)

    def audit(
        self,
        entity_type: str,
        entity_id: int | None,
        action: str,
        details: str = "",
        before: dict | None = None,
        after: dict | None = None,
        actor_id: str | None = None,
    ) -> None:
        self.execute(
            "INSERT INTO audit_log "
            "(entity_type, entity_id, action, details, actor_id, before_json, after_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                entity_type, entity_id, action, details, actor_id or self.actor_id,
                json.dumps(before, sort_keys=True) if before is not None else None,
                json.dumps(after, sort_keys=True) if after is not None else None,
            ),
        )

    def adjust_stock(self, inventory_id: int, delta: float, unit: str, transaction_type: str,
                     reason: str = "", protocol_id: int | None = None,
                     journal_id: int | None = None) -> float:
        item = self.fetchone("SELECT * FROM inventory_items WHERE id=?", (inventory_id,))
        if item is None:
            raise ValueError("Inventory item does not exist.")
        if (item["unit"] or "").strip() != unit.strip():
            raise ValueError(
                f"Inventory uses '{item['unit']}', but adjustment uses '{unit}'."
            )
        if not math.isfinite(float(delta)):
            raise ValueError("Inventory adjustment must be a finite number.")
        new_quantity = float(item["quantity"]) + delta
        if not math.isfinite(new_quantity) or new_quantity < 0:
            raise ValueError("Inventory quantity cannot be negative.")
        with self.connection:
            self.connection.execute(
                "UPDATE inventory_items SET quantity=?, modified_at=CURRENT_TIMESTAMP WHERE id=?",
                (new_quantity, inventory_id),
            )
            self.connection.execute(
                "INSERT INTO inventory_transactions "
                "(inventory_id, delta, unit, transaction_type, reason, protocol_id, journal_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (inventory_id, delta, unit, transaction_type, reason, protocol_id, journal_id),
            )
        self.audit(
            "inventory", inventory_id, "stock_adjusted", f"{delta:+g} {unit}: {reason}",
            before=dict(item), after=self.snapshot_row("inventory_items", inventory_id),
        )
        return new_quantity

    def global_search(self, text: str) -> list[tuple[str, str, int]]:
        search_mode = "name"
        text = text.strip()
        if text.startswith("$"):
            search_mode, text = "alias", text[1:].strip()
        elif text.startswith("#"):
            search_mode, text = "tag", text[1:].strip()
        if not text:
            return []
        needle = f"%{text}%"
        results = []
        if search_mode == "alias":
            queries = (
                ("Reagent", "reagents", "name", "alternative_names"),
                ("Mixture", "mixtures", "name", "alternative_names"),
            )
        elif search_mode == "tag":
            queries = (
                ("Reagent", "reagents", "name", "tags"),
                ("Mixture", "mixtures", "name", "tags"),
                ("Protocol", "protocols", "name", "tags"),
            )
        else:
            queries = (
                ("Reagent", "reagents", "name", "name"),
                ("Mixture", "mixtures", "name", "name"),
                ("Protocol", "protocols", "name", "name"),
                ("Inventory", "inventory_items", "name", "name"),
                ("Journal", "journal_entries", "title", "title"),
            )
        for label, table, name_column, search_column in queries:
            for row in self.fetchall(
                f"SELECT id, {name_column} AS name FROM {table} "
                f"WHERE {search_column} LIKE ? LIMIT 20",
                (needle,),
            ):
                results.append((label, row["name"], row["id"]))
        return results

    def add_attachment(self, entity_type: str, entity_id: int, source_path: str) -> int:
        source = Path(source_path)
        if not source.is_file():
            raise ValueError(f"Attachment file does not exist: {source}")
        allowed_types = {
            "reagent", "mixture", "protocol", "inventory", "journal"
        }
        if entity_type not in allowed_types:
            raise ValueError(f"Unsupported attachment entity type: {entity_type}")
        table_name = {
            "reagent": "reagents",
            "mixture": "mixtures",
            "protocol": "protocols",
            "inventory": "inventory_items",
            "journal": "journal_entries",
        }[entity_type]
        if self.fetchone(f"SELECT id FROM {table_name} WHERE id=?", (entity_id,)) is None:
            raise ValueError(f"The selected {entity_type} no longer exists.")
        self.attachments_dir.mkdir(parents=True, exist_ok=True)
        destination = self.attachments_dir / f"{uuid.uuid4().hex}_{source.name}"
        shutil.copy2(source, destination)
        try:
            cursor = self.execute(
                "INSERT INTO attachments "
                "(entity_type, entity_id, file_name, file_path, mime_type) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    entity_type, entity_id, source.name, str(destination),
                    mimetypes.guess_type(source.name)[0],
                ),
            )
        except sqlite3.Error:
            destination.unlink(missing_ok=True)
            raise
        self.audit(entity_type, entity_id, "attachment_added", source.name)
        return self.inserted_id(cursor)

    def attachments_for(self, entity_type: str, entity_id: int) -> list[sqlite3.Row]:
        return self.fetchall(
            "SELECT id, file_name, file_path, mime_type, created_at FROM attachments "
            "WHERE entity_type=? AND entity_id=? ORDER BY created_at DESC, id DESC",
            (entity_type, entity_id),
        )

    def journal_owner_id(self, journal_id: int) -> str | None:
        row = self.fetchone(
            "SELECT owner_id FROM journal_entries WHERE id=?", (journal_id,)
        )
        return row["owner_id"] if row is not None else None

    def journal_access(self, journal_id: int, user_id: str) -> dict | None:
        row = self.fetchone(
            "SELECT owner_id FROM journal_entries WHERE id=?", (journal_id,)
        )
        if row is None:
            return None
        if row["owner_id"] == user_id:
            return {"owner": True, "can_view": True, "can_edit": True}
        share = self.fetchone(
            "SELECT can_view, can_edit FROM journal_shares "
            "WHERE journal_id=? AND user_id=?",
            (journal_id, user_id),
        )
        if share is None:
            return {"owner": False, "can_view": False, "can_edit": False}
        return {
            "owner": False,
            "can_view": bool(share["can_view"]),
            "can_edit": bool(share["can_edit"]),
        }

    def journal_shares(self, journal_id: int) -> list[sqlite3.Row]:
        return self.fetchall(
            "SELECT user_id, can_view, can_edit, shared_by, created_at, modified_at "
            "FROM journal_shares WHERE journal_id=? ORDER BY created_at, user_id",
            (journal_id,),
        )

    def set_journal_share(
        self, journal_id: int, user_id: str, can_view: bool,
        can_edit: bool, shared_by: str,
    ) -> None:
        if type(can_view) is not bool or type(can_edit) is not bool:
            raise ValueError("Journal share permissions must be true or false.")
        if can_edit:
            can_view = True
        if not can_view:
            self.remove_journal_share(journal_id, user_id)
            return
        with self.connection:
            self.connection.execute(
                "INSERT INTO journal_shares "
                "(journal_id, user_id, can_view, can_edit, shared_by) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(journal_id, user_id) DO UPDATE SET "
                "can_view=excluded.can_view, can_edit=excluded.can_edit, "
                "shared_by=excluded.shared_by, modified_at=CURRENT_TIMESTAMP",
                (journal_id, user_id, int(can_view), int(can_edit), shared_by),
            )

    def remove_journal_share(self, journal_id: int, user_id: str) -> bool:
        cursor = self.execute(
            "DELETE FROM journal_shares WHERE journal_id=? AND user_id=?",
            (journal_id, user_id),
        )
        return cursor.rowcount > 0

    def remove_attachment(
        self, attachment_id: int, entity_type: str, entity_id: int
    ) -> bool:
        attachment = self.fetchone(
            "SELECT file_name, file_path FROM attachments "
            "WHERE id=? AND entity_type=? AND entity_id=?",
            (attachment_id, entity_type, entity_id),
        )
        if attachment is None:
            return False
        path = Path(attachment["file_path"])
        try:
            path.resolve().relative_to(self.attachments_dir.resolve())
        except ValueError as error:
            raise ValueError("The attachment is outside the managed attachments folder.") from error
        with self.connection:
            self.connection.execute(
                "DELETE FROM attachments WHERE id=? AND entity_type=? AND entity_id=?",
                (attachment_id, entity_type, entity_id),
            )
            path.unlink(missing_ok=True)
        self.audit(entity_type, entity_id, "attachment_removed", attachment["file_name"])
        return True

    def backup(self, target: str) -> str:
        target_path = Path(target)
        if target_path.resolve() == self.path.resolve():
            raise ValueError("Choose a different file for the backup than the open database.")
        target_path.parent.mkdir(parents=True, exist_ok=True)
        backup_connection = sqlite3.connect(target_path)
        try:
            self.connection.backup(backup_connection)
        finally:
            backup_connection.close()
        return str(target_path)

    def restore(self, source: str) -> None:
        source_path = Path(source)
        if source_path.resolve() == self.path.resolve():
            raise ValueError("The selected restore file is already the active database.")
        if not source_path.is_file():
            raise ValueError(f"Database backup does not exist: {source_path}")
        source_connection = sqlite3.connect(source_path)
        try:
            result = source_connection.execute("PRAGMA integrity_check").fetchone()
            if result is None or result[0] != "ok":
                raise ValueError("The selected backup failed SQLite integrity validation.")
            source_connection.backup(self.connection)
        finally:
            source_connection.close()
        self.initialize()

    def export_inventory_csv(self, target: str) -> str:
        target_path = Path(target)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        rows = self.fetchall(
            "SELECT name, lot_number, quantity, unit, storage_location, expiration_date, "
            "critical_threshold, date_received, date_opened, notes FROM inventory_items "
            "WHERE archived=0 ORDER BY name"
        )
        with target_path.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle)
            writer.writerow([
                "Material", "Lot", "Quantity", "Unit", "Location", "Expiration",
                "Critical threshold", "Date received", "Date opened", "Notes",
            ])
            for row in rows:
                writer.writerow([row[column] for column in (
                    "name", "lot_number", "quantity", "unit", "storage_location",
                    "expiration_date", "critical_threshold", "date_received",
                    "date_opened", "notes",
                )])
        return str(target_path)
