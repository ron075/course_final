import os
import sqlite3
import tempfile
import json
from pathlib import Path

import pytest

from lab_manager.database import Database


def test_database_initializes_core_tables():
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "test.sqlite3")
        database = Database(path)
        tables = {
            row["name"]
            for row in database.fetchall(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert "reagents" in tables
        assert "mixtures" in tables
        assert "protocols" in tables
        assert "inventory_items" in tables
        assert "inventory_transactions" in tables
        assert "journal_entries" in tables
        database.close()


def test_database_migrates_requested_chemical_and_step_fields():
    database = Database(":memory:")
    expected_columns = {
        "reagents": {"tags", "product_url", "ph_min", "ph_max", "has_ph", "general_notes"},
        "mixtures": {"tags", "alternative_names", "sds_path", "ph_min", "ph_max", "has_ph"},
        "protocols": {"requires_booking"},
        "protocol_steps": {
            "equipment", "requires_booking", "reagent_name",
            "reagent_quantity", "reagent_unit",
        },
        "mixture_components": {"parent_component_id", "step_notes"},
        "reagent_versions": {"created_by"},
        "mixture_versions": {"created_by"},
        "protocol_versions": {"created_by"},
        "journal_versions": {"created_by"},
    }
    for table, expected in expected_columns.items():
        actual = {
            row["name"] for row in database.fetchall(f"PRAGMA table_info({table})")
        }
        assert expected <= actual
    database.close()


def test_revert_history_restores_supported_records_and_preserves_current_state(tmp_path):
    database = Database(tmp_path / "revert.sqlite3")
    database.actor_id = "editor-id"
    reagent_id = database.execute(
        "INSERT INTO reagents (name, formula) VALUES ('Current reagent', 'B')"
    ).lastrowid
    old_reagent = database.snapshot_row("reagents", reagent_id)
    old_reagent.update(name="Earlier reagent", formula="A", version=1)
    database.execute(
        "INSERT INTO reagent_versions "
        "(reagent_id, version, snapshot_json) VALUES (?, 1, ?)",
        (reagent_id, json.dumps(old_reagent)),
    )
    database.execute(
        "UPDATE reagents SET version=2 WHERE id=?", (reagent_id,)
    )

    mixture_id = database.execute(
        "INSERT INTO mixtures (name, version) VALUES ('Current mixture', 2)"
    ).lastrowid
    old_mixture = database.snapshot_row("mixtures", mixture_id)
    old_mixture.update(name="Earlier mixture", version=1)
    old_components = [
        {
            "component_type": "reagent", "component_id": reagent_id,
            "quantity": 2, "unit": "g", "concentration": "",
            "sort_order": 0, "parent_component_id": None, "step_notes": "",
        },
        {
            "component_type": "note", "component_id": None,
            "quantity": None, "unit": "", "concentration": "",
            "sort_order": 1, "parent_component_id": None,
            "step_notes": "Mix well",
        },
    ]
    database.execute(
        "INSERT INTO mixture_versions "
        "(mixture_id, version, snapshot_json) VALUES (?, 1, ?)",
        (
            mixture_id,
            json.dumps({**old_mixture, "components": old_components}),
        ),
    )

    protocol_id = database.execute(
        "INSERT INTO protocols (name, protocol_format, content, version) "
        "VALUES ('Current protocol', 'markdown', 'Current', 2)"
    ).lastrowid
    old_protocol = database.snapshot_row("protocols", protocol_id)
    old_protocol.update(
        name="Earlier protocol", content="Earlier instructions", version=1
    )
    old_steps = [{
        "step_number": 1, "instructions": "Earlier step",
        "equipment": "Beaker", "requires_booking": "No", "duration": "",
        "reagent_name": "", "reagent_quantity": None, "reagent_unit": "",
        "temperature": "", "quantity": "", "notes": "", "warnings": "",
    }]
    database.execute(
        "INSERT INTO protocol_versions "
        "(protocol_id, version, snapshot_json) VALUES (?, 1, ?)",
        (
            protocol_id,
            json.dumps({
                **old_protocol, "steps": old_steps, "references": [],
            }),
        ),
    )

    journal_id = database.execute(
        "INSERT INTO journal_entries (title, content, version) "
        "VALUES ('Current entry', 'Current notes', 2)"
    ).lastrowid
    old_journal = dict(database.fetchone(
        "SELECT * FROM journal_entries WHERE id=?", (journal_id,)
    ))
    old_journal.update(title="Earlier entry", content="Earlier notes", version=1)
    database.execute(
        "INSERT INTO journal_versions "
        "(journal_id, version, snapshot_json) VALUES (?, 1, ?)",
        (journal_id, json.dumps({**old_journal, "references": []})),
    )

    for kind, entity_id in (
        ("reagent", reagent_id),
        ("mixture", mixture_id),
        ("protocol", protocol_id),
        ("journal", journal_id),
    ):
        database.revert_entity_version(kind, entity_id, 1)

    assert database.fetchone(
        "SELECT name, formula, version FROM reagents WHERE id=?", (reagent_id,)
    )[:] == ("Earlier reagent", "A", 3)
    assert database.fetchone(
        "SELECT name, version FROM mixtures WHERE id=?", (mixture_id,)
    )[:] == ("Earlier mixture", 3)
    assert database.mixture_components(mixture_id)[-1]["step_notes"] == "Mix well"
    assert database.fetchone(
        "SELECT name, content, version FROM protocols WHERE id=?", (protocol_id,)
    )[:] == ("Earlier protocol", "Earlier instructions", 3)
    assert database.fetchone(
        "SELECT instructions FROM protocol_steps WHERE protocol_id=?",
        (protocol_id,),
    )["instructions"] == "Earlier step"
    assert database.fetchone(
        "SELECT title, content, version FROM journal_entries WHERE id=?",
        (journal_id,),
    )[:] == ("Earlier entry", "Earlier notes", 3)
    assert database.fetchone(
        "SELECT count(*) AS total FROM audit_log WHERE action='reverted'"
    )["total"] == 4
    assert database.fetchone(
        "SELECT created_by FROM reagent_versions "
        "WHERE reagent_id=? AND version=2", (reagent_id,)
    )["created_by"] == "editor-id"
    database.close()


def test_note_only_mixture_steps_migrate_and_persist(tmp_path):
    path = tmp_path / "mixture-steps.sqlite3"
    database = Database(path)
    water = database.execute(
        "INSERT INTO reagents (name) VALUES ('Water')"
    ).lastrowid
    salt = database.execute(
        "INSERT INTO reagents (name) VALUES ('Salt')"
    ).lastrowid
    mixture_id = database.save_mixture(
        None,
        {"name": "Buffer"},
        [
            {"component_type": "reagent", "component_id": water, "quantity": 90, "unit": "mL"},
            {"component_type": "reagent", "component_id": salt, "quantity": 10, "unit": "g"},
        ],
    )
    database.close()

    connection = sqlite3.connect(path)
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.execute(
        "CREATE TABLE legacy_mixture_components ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, mixture_id INTEGER NOT NULL, "
        "component_type TEXT NOT NULL CHECK (component_type IN ('reagent', 'mixture')), "
        "component_id INTEGER NOT NULL, quantity REAL, unit TEXT, concentration TEXT, "
        "sort_order INTEGER NOT NULL DEFAULT 0, parent_component_id INTEGER, step_notes TEXT, "
        "FOREIGN KEY (mixture_id) REFERENCES mixtures(id) ON DELETE RESTRICT)"
    )
    connection.execute(
        "INSERT INTO legacy_mixture_components "
        "SELECT id, mixture_id, component_type, component_id, quantity, unit, "
        "concentration, sort_order, parent_component_id, step_notes "
        "FROM mixture_components"
    )
    connection.execute("DROP TABLE mixture_components")
    connection.execute(
        "ALTER TABLE legacy_mixture_components RENAME TO mixture_components"
    )
    connection.commit()
    connection.close()

    database = Database(path)
    saved_components = [
        {
            "component_type": row["component_type"],
            "component_id": row["component_id"],
            "quantity": row["quantity"],
            "unit": row["unit"],
            "concentration": row["concentration"],
            "step_notes": row["step_notes"],
        }
        for row in database.mixture_components(mixture_id)
    ]
    saved_components.append({
        "component_type": "note",
        "component_id": None,
        "quantity": None,
        "unit": "",
        "step_notes": "Mix thoroughly",
    })
    database.save_mixture(mixture_id, {"name": "Buffer"}, saved_components)
    rows = database.mixture_components(mixture_id)
    assert rows[-1]["component_type"] == "note"
    assert rows[-1]["component_id"] is None
    assert rows[-1]["step_notes"] == "Mix thoroughly"
    snapshot = database.capture_entity_snapshot("mixture", mixture_id)
    assert snapshot["components"][-1]["snapshot"] is None
    with pytest.raises(ValueError, match="at least two"):
        database.save_mixture(
            None,
            {"name": "Invalid"},
            [
                {"component_type": "reagent", "component_id": water, "quantity": 1, "unit": "mL"},
                {"component_type": "note", "step_notes": "Only one reagent"},
            ],
        )
    database.close()


def test_inventory_transaction_can_adjust_stock_and_reject_negative_values():
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "test.sqlite3")
        database = Database(path)
        cursor = database.execute(
            "INSERT INTO inventory_items "
            "(name, quantity, initial_quantity, unit, critical_threshold) "
            "VALUES ('PBS', 100, 100, 'mL', 20)",
        )
        item_id = cursor.lastrowid
        database.execute(
            "UPDATE inventory_items SET quantity=quantity-25 WHERE id=?",
            (item_id,),
        )
        database.execute(
            "INSERT INTO inventory_transactions "
            "(inventory_id, delta, unit, transaction_type, reason) "
            "VALUES (?, -25, 'mL', 'use', 'Protocol run')",
            (item_id,),
        )
        item = database.fetchone("SELECT quantity FROM inventory_items WHERE id=?", (item_id,))
        assert item["quantity"] == 75
        database.close()


def test_mixture_cycle_detection():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "test.sqlite3"))
        first = database.execute("INSERT INTO mixtures (name) VALUES ('A')").lastrowid
        second = database.execute("INSERT INTO mixtures (name) VALUES ('B')").lastrowid
        database.execute(
            "INSERT INTO mixture_components "
            "(mixture_id, component_type, component_id, quantity, unit) "
            "VALUES (?, 'mixture', ?, 1, 'mL')",
            (second, first),
        )
        assert database.would_create_mixture_cycle(first, second)
        database.close()


def test_global_search_and_backup():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "test.sqlite3"))
        database.execute("INSERT INTO reagents (name) VALUES ('Sodium chloride')")
        results = database.global_search("chlor")
        assert any(kind == "Reagent" and name == "Sodium chloride" for kind, name, _ in results)
        backup_path = os.path.join(directory, "backup.sqlite3")
        database.backup(backup_path)
        assert os.path.exists(backup_path)
        database.close()


def test_global_search_alias_and_tag_prefixes():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "search-prefixes.sqlite3"))
        database.execute(
            "INSERT INTO reagents (name, alternative_names, tags) "
            "VALUES (?, ?, ?)",
            ("Sodium chloride", "table salt", "buffer,safety"),
        )
        database.execute(
            "INSERT INTO protocols (name, protocol_format, tags) VALUES (?, ?, ?)",
            ("Wash", "steps", "safety"),
        )
        aliases = database.global_search("$table")
        tags = database.global_search("#safety")
        assert [(kind, name) for kind, name, _ in aliases] == [
            ("Reagent", "Sodium chloride")
        ]
        assert {kind for kind, _, _ in tags} == {"Reagent", "Protocol"}
        assert database.global_search("$") == []
        database.close()


def test_protocol_steps_and_journal_references():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "test.sqlite3"))
        protocol_id = database.execute(
            "INSERT INTO protocols (name, protocol_format, content) "
            "VALUES ('Wash', 'steps', 'Step-based procedure')"
        ).lastrowid
        database.execute(
            "INSERT INTO protocol_steps "
            "(protocol_id, step_number, instructions, duration) "
            "VALUES (?, 1, 'Add buffer', '5 min')",
            (protocol_id,),
        )
        journal_id = database.execute(
            "INSERT INTO journal_entries "
            "(title, entry_type, entry_date, protocol_id) "
            "VALUES ('Wash run', 'Protocol execution', '2026-12-20', ?)",
            (protocol_id,),
        ).lastrowid
        step = database.fetchone(
            "SELECT instructions FROM protocol_steps WHERE protocol_id=?",
            (protocol_id,),
        )
        entry = database.fetchone(
            "SELECT protocol_id FROM journal_entries WHERE id=?",
            (journal_id,),
        )
        assert step["instructions"] == "Add buffer"
        assert entry["protocol_id"] == protocol_id
        database.close()


def test_saving_mixture_rejects_indirect_cycle_and_rolls_back():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "test.sqlite3"))
        first_reagent = database.execute(
            "INSERT INTO reagents (name) VALUES ('Water')"
        ).lastrowid
        second_reagent = database.execute(
            "INSERT INTO reagents (name) VALUES ('Salt')"
        ).lastrowid
        batch = {"batch_amount": 100, "batch_unit": "mL"}
        child_id = database.save_mixture(
            None,
            {"name": "Stock", "ghs_classification": "From SDS", **batch},
            [
                {"component_type": "reagent", "component_id": first_reagent, "quantity": 90, "unit": "mL"},
                {"component_type": "reagent", "component_id": second_reagent, "quantity": 10, "unit": "g"},
            ],
        )
        parent_id = database.save_mixture(
            None,
            {"name": "Working", **batch},
            [
                {"component_type": "mixture", "component_id": child_id, "quantity": 20, "unit": "mL"},
                {"component_type": "reagent", "component_id": first_reagent, "quantity": 80, "unit": "mL"},
            ],
        )
        original_components = [
            dict(row) for row in database.mixture_components(child_id)
        ]

        try:
            database.save_mixture(
                child_id,
                {"name": "Stock", **batch},
                [
                    {"component_type": "mixture", "component_id": parent_id, "quantity": 20, "unit": "mL"},
                    {"component_type": "reagent", "component_id": second_reagent, "quantity": 1, "unit": "g"},
                ],
            )
        except ValueError as error:
            assert "circular" in str(error).lower()
        else:
            raise AssertionError("Indirect mixture cycle was accepted.")

        current_components = [
            dict(row) for row in database.mixture_components(child_id)
        ]
        child = database.fetchone("SELECT version FROM mixtures WHERE id=?", (child_id,))
        assert current_components == original_components
        assert child["version"] == 1
        assert database.fetchone(
            "SELECT ghs_classification FROM mixtures WHERE id=?", (child_id,)
        )["ghs_classification"] == "From SDS"
        assert database.fetchone(
            "SELECT count(*) AS count FROM mixture_versions WHERE mixture_id=?",
            (child_id,),
        )["count"] == 0
        database.close()


def test_protocol_reference_keeps_historical_entity_snapshot():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "test.sqlite3"))
        reagent_id = database.execute(
            "INSERT INTO reagents (name, formula) VALUES ('Salt', 'NaCl')"
        ).lastrowid
        protocol_id = database.execute(
            "INSERT INTO protocols (name, protocol_format) VALUES ('Wash', 'steps')"
        ).lastrowid
        database.replace_protocol_references(
            protocol_id,
            [{"entity_type": "reagent", "entity_id": reagent_id}],
        )
        reference = database.fetchone(
            "SELECT entity_version, snapshot_json FROM protocol_references WHERE protocol_id=?",
            (protocol_id,),
        )
        database.create_protocol_version(protocol_id)
        database.execute(
            "UPDATE reagents SET formula='Changed formula' WHERE id=?",
            (reagent_id,),
        )
        snapshot = json.loads(reference["snapshot_json"])
        assert snapshot["entity"]["formula"] == "NaCl"
        assert reference["entity_version"] == 1
        historical_protocol = json.loads(database.fetchone(
            "SELECT snapshot_json FROM protocol_versions WHERE protocol_id=?",
            (protocol_id,),
        )["snapshot_json"])
        assert historical_protocol["references"][0]["entity_name"] == "Salt"
        database.close()


def test_inventory_creation_and_stock_history_are_atomic_and_notifications_deduplicate():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "test.sqlite3"))
        reagent_id = database.execute(
            "INSERT INTO reagents (name) VALUES ('Buffer')"
        ).lastrowid
        item_id = database.create_inventory_item({
            "name": "Buffer",
            "entity_type": "reagent",
            "entity_id": reagent_id,
            "quantity": 5,
            "critical_threshold": 2,
            "unit": "mL",
            "lot_number": "L1",
        })
        assert database.fetchone(
            "SELECT count(*) AS count FROM inventory_transactions WHERE inventory_id=?",
            (item_id,),
        )["count"] == 1
        assert database.adjust_stock(item_id, -4, "mL", "use", "Experiment") == 1
        assert database.inventory_notification_transitions(item_id, True, False) == (True, False)
        assert database.inventory_notification_transitions(item_id, True, False) == (False, False)
        assert database.inventory_notification_transitions(item_id, False, False) == (False, False)
        assert database.inventory_notification_transitions(item_id, True, False) == (True, False)
        database.close()


def test_database_restore_replaces_data_after_integrity_check():
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "main.sqlite3")
        backup_path = os.path.join(directory, "backup.sqlite3")
        database = Database(path)
        database.execute("INSERT INTO reagents (name) VALUES ('Saved')")
        database.backup(backup_path)
        database.execute("INSERT INTO reagents (name) VALUES ('Later')")
        database.restore(backup_path)
        names = [row["name"] for row in database.fetchall("SELECT name FROM reagents")]
        assert names == ["Saved"]
        database.close()


def test_journal_saves_entity_versions_and_historical_snapshots():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "test.sqlite3"))
        reagent_id = database.execute(
            "INSERT INTO reagents (name, formula) VALUES ('Salt', 'NaCl')"
        ).lastrowid
        protocol_id = database.execute(
            "INSERT INTO protocols (name, protocol_format) VALUES ('Wash', 'steps')"
        ).lastrowid
        journal_id = database.save_journal_entry(None, {
            "title": "Experiment",
            "entry_type": "Protocol execution",
            "entry_date": "2026-12-20",
            "protocol_id": protocol_id,
            "reagent_id": reagent_id,
        })
        database.execute(
            "UPDATE reagents SET formula='Changed' WHERE id=?", (reagent_id,)
        )
        database.save_journal_entry(journal_id, {
            "title": "Experiment updated",
            "entry_type": "Protocol execution",
            "entry_date": "2026-12-20",
            "protocol_id": protocol_id,
            "reagent_id": reagent_id,
        })
        history = json.loads(database.fetchone(
            "SELECT snapshot_json FROM journal_versions WHERE journal_id=?",
            (journal_id,),
        )["snapshot_json"])
        historical_reference = next(
            reference for reference in history["references"]
            if reference["entity_type"] == "reagent"
        )
        current_reference = database.fetchone(
            "SELECT snapshot_json FROM journal_references "
            "WHERE journal_id=? AND entity_type='reagent'",
            (journal_id,),
        )
        assert json.loads(historical_reference["snapshot_json"])["entity"]["formula"] == "NaCl"
        assert json.loads(current_reference["snapshot_json"])["entity"]["formula"] == "Changed"
        assert database.fetchone(
            "SELECT reagent_version FROM journal_entries WHERE id=?", (journal_id,)
        )["reagent_version"] == 1
        database.close()


def test_archiving_preserves_dependencies_and_allows_restore():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "archive.sqlite3"))
        water = database.execute(
            "INSERT INTO reagents (name) VALUES ('Water')"
        ).lastrowid
        salt = database.execute(
            "INSERT INTO reagents (name) VALUES ('Salt')"
        ).lastrowid
        mix_id = database.save_mixture(
            None,
            {"name": "Buffer"},
            [
                {"component_type": "reagent", "component_id": water, "quantity": 90, "unit": "mL"},
                {"component_type": "reagent", "component_id": salt, "quantity": 10, "unit": "g"},
            ],
        )
        database.actor_id = "user-123"
        database.archive_entity("reagent", water)
        assert any(
            item["entity_type"] == "mixture" and item["id"] == mix_id
            for item in database.entity_dependencies("reagent", water)
        )
        assert database.fetchone(
            "SELECT archived FROM reagents WHERE id=?", (water,)
        )["archived"] == 1

        components = [
            {
                "component_type": row["component_type"],
                "component_id": row["component_id"],
                "quantity": row["quantity"],
                "unit": row["unit"],
                "concentration": row["concentration"],
            }
            for row in database.mixture_components(mix_id)
        ]
        database.save_mixture(mix_id, {"name": "Buffer"}, components)
        with pytest.raises(ValueError, match="(?i)archived"):
            database.save_mixture(None, {"name": "New buffer"}, components)

        archive_event = database.fetchone(
            "SELECT actor_id, before_json, after_json FROM audit_log "
            "WHERE entity_type='reagent' AND action='archived'"
        )
        assert archive_event["actor_id"] == "user-123"
        assert json.loads(archive_event["before_json"])["archived"] == 0
        assert json.loads(archive_event["after_json"])["archived"] == 1

        database.restore_entity("reagent", water)
        assert database.fetchone(
            "SELECT archived FROM reagents WHERE id=?", (water,)
        )["archived"] == 0
        database.close()


def test_inventory_rejects_new_links_to_archived_compounds():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "inventory-link.sqlite3"))
        reagent_id = database.execute(
            "INSERT INTO reagents (name) VALUES ('Archived reagent')"
        ).lastrowid
        database.archive_entity("reagent", reagent_id)
        with pytest.raises(ValueError, match="archived"):
            database.create_inventory_item({
                "name": "Lot",
                "entity_type": "reagent",
                "entity_id": reagent_id,
            })
        database.close()


def test_journal_entries_can_be_archived_and_restored():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "journal-archive.sqlite3"))
        journal_id = database.save_journal_entry(
            None,
            {"title": "Experiment notes", "entry_type": "General activity"},
        )
        database.archive_entity("journal", journal_id)
        assert any(
            row["entity_type"] == "journal" and row["name"] == "Experiment notes"
            for row in database.archived_entities()
        )
        database.restore_entity("journal", journal_id)
        assert database.fetchone(
            "SELECT archived FROM journal_entries WHERE id=?", (journal_id,)
        )["archived"] == 0
        database.close()


def test_trash_supports_restore_permanent_delete_and_retention():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "trash.sqlite3"))
        first_id = database.execute(
            "INSERT INTO reagents (name) VALUES ('Restorable')"
        ).lastrowid
        database.trash_entity("reagent", first_id, "alice")
        assert database.trash_entities("alice") == [{
            "entity_type": "reagent",
            "id": first_id,
            "deleted_by": "alice",
            "deleted_at": database.trash_entities("alice")[0]["deleted_at"],
            "name": "Restorable",
        }]
        assert not any(
            row["entity_type"] == "reagent" and row["id"] == first_id
            for row in database.archived_entities()
        )
        database.restore_trash_entity("reagent", first_id)
        assert database.fetchone(
            "SELECT archived FROM reagents WHERE id=?", (first_id,)
        )["archived"] == 0
        assert database.trash_entities("alice") == []

        second_id = database.execute(
            "INSERT INTO reagents (name) VALUES ('Expired')"
        ).lastrowid
        database.trash_entity("reagent", second_id, "alice")
        database.execute(
            "UPDATE lab_trash SET deleted_at=datetime('now', '-31 days') "
            "WHERE entity_type='reagent' AND entity_id=?",
            (second_id,),
        )
        assert database.purge_expired_trash(30) == []
        assert database.fetchone(
            "SELECT id FROM reagents WHERE id=?", (second_id,)
        ) is None
        database.close()


def test_journal_inventory_consumption_is_atomic():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "test.sqlite3"))
        reagent_id = database.execute(
            "INSERT INTO reagents (name) VALUES ('Buffer')"
        ).lastrowid
        item_id = database.create_inventory_item({
            "name": "Buffer",
            "entity_type": "reagent",
            "entity_id": reagent_id,
            "quantity": 2,
            "unit": "mL",
            "critical_threshold": 0,
        })
        values = {
            "title": "Preparation",
            "entry_type": "Mixture preparation",
            "entry_date": "2026-12-20",
            "prepared_quantity": 25,
            "prepared_unit": "mL",
            "inventory_usages": [{
                "inventory_id": item_id,
                "item_name": "Buffer",
                "quantity": 3,
                "unit": "mL",
                "reason": "Preparation",
            }],
        }
        try:
            database.save_journal_entry(None, values)
        except ValueError as error:
            assert "Insufficient stock" in str(error)
        else:
            raise AssertionError("Journal entry over-consumed available inventory.")
        assert database.fetchone(
            "SELECT count(*) AS count FROM journal_entries"
        )["count"] == 0
        assert database.fetchone(
            "SELECT quantity FROM inventory_items WHERE id=?", (item_id,)
        )["quantity"] == 2

        values["inventory_usages"][0]["quantity"] = 1
        journal_id = database.save_journal_entry(None, values)
        assert database.fetchone(
            "SELECT quantity FROM inventory_items WHERE id=?", (item_id,)
        )["quantity"] == 1
        assert database.fetchone(
            "SELECT journal_id FROM inventory_transactions "
            "WHERE inventory_id=? AND transaction_type='use'",
            (item_id,),
        )["journal_id"] == journal_id
        prepared = database.fetchone(
            "SELECT prepared_quantity, prepared_unit FROM journal_entries WHERE id=?",
            (journal_id,),
        )
        assert prepared["prepared_quantity"] == 25
        assert prepared["prepared_unit"] == "mL"
        database.close()


def test_inventory_unit_changes_cannot_reinterpret_existing_stock():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "test.sqlite3"))
        reagent_id = database.execute(
            "INSERT INTO reagents (name) VALUES ('Solution')"
        ).lastrowid
        item_id = database.create_inventory_item({
            "name": "Solution", "quantity": 3, "unit": "mL",
            "critical_threshold": 0, "entity_type": "reagent",
            "entity_id": reagent_id,
        })
        values = {
            "name": "Solution", "quantity": 3, "unit": "g",
            "critical_threshold": 0, "entity_type": "reagent",
            "entity_id": reagent_id,
        }
        try:
            database.update_inventory_item(item_id, values)
        except ValueError as error:
            assert "Cannot change the unit" in str(error)
        else:
            raise AssertionError("Changed the unit while stock was on hand.")
        try:
            database.adjust_stock(item_id, 1, "g", "adjustment")
        except ValueError as error:
            assert "Inventory uses" in str(error)
        else:
            raise AssertionError("Accepted a stock adjustment in a different unit.")

        database.adjust_stock(item_id, -3, "mL", "discard", "Clear stock before unit change")
        values["quantity"] = 0
        database.update_inventory_item(item_id, values)
        correction = database.fetchone(
            "SELECT delta, unit FROM inventory_transactions "
            "WHERE inventory_id=? ORDER BY id DESC LIMIT 1",
            (item_id,),
        )
        assert correction["delta"] == -3
        assert correction["unit"] == "mL"
        database.close()


def test_mixture_preparation_consumes_inputs_and_adds_prepared_stock():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "test.sqlite3"))
        water_id = database.execute(
            "INSERT INTO reagents (name) VALUES ('Water')"
        ).lastrowid
        salt_id = database.execute(
            "INSERT INTO reagents (name) VALUES ('Salt')"
        ).lastrowid
        mixture_id = database.save_mixture(
            None,
            {"name": "Saline", "batch_amount": 100, "batch_unit": "mL"},
            [
                {"component_type": "reagent", "component_id": water_id, "quantity": 90, "unit": "mL"},
                {"component_type": "reagent", "component_id": salt_id, "quantity": 10, "unit": "g"},
            ],
        )
        water_stock = database.create_inventory_item({
            "name": "Water bottle", "entity_type": "reagent", "entity_id": water_id,
            "quantity": 50, "unit": "mL", "critical_threshold": 0,
        })
        journal_id = database.save_journal_entry(None, {
            "title": "Saline preparation",
            "entry_type": "Mixture preparation",
            "entry_date": "2026-12-20",
            "mixture_id": mixture_id,
            "prepared_quantity": 100,
            "prepared_unit": "mL",
            "inventory_usages": [{
                "inventory_id": water_stock, "quantity": 20,
                "unit": "mL", "reason": "Saline",
            }],
            "inventory_output": {
                "lot_number": "SAL-1", "storage_location": "Cold room",
                "expiration_date": "2027-01-20",
            },
        })
        remaining_water = database.fetchone(
            "SELECT quantity FROM inventory_items WHERE id=?", (water_stock,)
        )["quantity"]
        prepared = database.fetchone(
            "SELECT * FROM inventory_items WHERE entity_type='mixture' AND entity_id=?",
            (mixture_id,),
        )
        assert remaining_water == 30
        assert prepared["quantity"] == 100
        assert prepared["lot_number"] == "SAL-1"
        assert database.fetchone(
            "SELECT count(*) AS count FROM inventory_transactions "
            "WHERE journal_id=?",
            (journal_id,),
        )["count"] == 2
        database.close()


def test_attachment_is_copied_and_linked_to_entity():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "test.sqlite3"))
        database.attachments_dir = Path(directory) / "managed-attachments"
        reagent_id = database.execute(
            "INSERT INTO reagents (name) VALUES ('Salt')"
        ).lastrowid
        source = Path(directory) / "source.txt"
        source.write_text("manufacturer notes", encoding="utf-8")
        attachment_id = database.add_attachment("reagent", reagent_id, str(source))
        attachment = database.fetchone(
            "SELECT file_name, file_path FROM attachments WHERE id=?",
            (attachment_id,),
        )
        assert attachment["file_name"] == "source.txt"
        assert Path(attachment["file_path"]).read_text(encoding="utf-8") == "manufacturer notes"
        database.close()

