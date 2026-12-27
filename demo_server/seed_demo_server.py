from __future__ import annotations

import argparse
import io
import json
import math
import os
import shutil
import struct
import sys
import tempfile
import uuid
import wave
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

SCRIPT_ROOT = Path(__file__).resolve().parents[1]
APPLICATION_ROOT = SCRIPT_ROOT / "application"
PROJECT_ROOT = (
    APPLICATION_ROOT
    if (APPLICATION_ROOT / "lab_manager").is_dir()
    else SCRIPT_ROOT
)
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from lab_manager.auth_store import (  # noqa: E402
    AuthStore,
    ENTITY_PERMISSIONS,
    default_user_permissions,
    empty_user_permissions,
)
from lab_manager.database import Database  # noqa: E402
from lab_manager.server import save_protocol  # noqa: E402
from lab_manager.server_host import ServerConfig  # noqa: E402


PASSWORD = "1111"
ACCOUNT_ROLES = {
    "manager": "Manager",
    "chemist": "Chemist",
    "technician": "Technician",
    "trainee": "Trainee",
}

REAGENTS = (
    ("Purified water", "H2O", "Liquid", "Water", "general,solvent"),
    ("Sodium chloride", "NaCl", "Solid", "Table salt", "salt,buffer"),
    ("Tris base", "C4H11NO3", "Powder", "Tris(hydroxymethyl)aminomethane", "buffer"),
    ("Hydrochloric acid", "HCl", "Liquid", "Muriatic acid", "acid"),
    ("Sodium hydroxide", "NaOH", "Solid", "Caustic soda", "base"),
    ("EDTA disodium salt", "C10H14N2Na2O8", "Powder", "Disodium EDTA", "chelating-agent"),
    ("Ethanol", "C2H6O", "Liquid", "Ethyl alcohol", "solvent"),
    ("Agarose", "(C12H18O9)n", "Powder", "Agar", "gel"),
    ("D-Glucose", "C6H12O6", "Powder", "Dextrose", "sugar"),
    ("Glycerol", "C3H8O3", "Liquid", "Glycerin", "solvent"),
)


def _limited_permissions(*, read_only: bool = False) -> dict:
    permissions = empty_user_permissions() if read_only else default_user_permissions()
    for group in ENTITY_PERMISSIONS:
        permissions[group]["read"] = True
        permissions[group]["create"] = not read_only
        permissions[group]["edit"] = False
        permissions[group]["delete"] = False
        permissions[group]["duplicate"] = not read_only
        permissions[group]["history"] = True
        permissions[group]["revert"] = False
    return permissions


def _create_accounts(auth: AuthStore) -> dict[str, str]:
    manager = auth.create_user("manager", PASSWORD, role="manager")
    manager_id = manager["id"]

    contributor_template = auth.save_permission_template(
        "Demo Lab Contributor",
        _limited_permissions(),
        manager_id,
        role="user",
    )
    reader_template = auth.save_permission_template(
        "Demo Lab Reader",
        _limited_permissions(read_only=True),
        manager_id,
        role="user",
    )

    ids = {"manager": manager_id}
    for username, template in (
        ("chemist", contributor_template),
        ("technician", contributor_template),
        ("trainee", reader_template),
    ):
        account = auth.create_user(
            username,
            PASSWORD,
            role="user",
            actor_id=manager_id,
            permission_template_id=template["id"],
        )
        ids[username] = account["id"]

    auth.set_settings(
        {"require_complex_passwords": False},
        actor_id=manager_id,
    )
    return ids


def _insert_chat_template(
    auth: AuthStore, manager_id: str, name: str, permissions: dict
) -> str:
    template_id = uuid.uuid4().hex
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    auth.connection.execute(
        "INSERT INTO chat_permission_templates "
        "(id, name, permissions_json, created_by, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            template_id,
            name,
            json.dumps(permissions, sort_keys=True),
            manager_id,
            now,
            now,
        ),
    )
    return template_id


def _create_chat_data(
    auth: AuthStore, ids: dict[str, str]
) -> None:
    now = datetime.now(timezone.utc).replace(microsecond=0)
    manager_id = ids["manager"]
    send_all = {
        "can_send": True,
        "can_attach_files": True,
        "can_send_voice_messages": True,
        "can_invite": True,
        "can_manage_members": True,
        "can_link": True,
    }
    send_messages = {
        **send_all,
        "can_invite": False,
        "can_manage_members": False,
    }
    read_only = {
        "can_send": False,
        "can_attach_files": False,
        "can_send_voice_messages": False,
        "can_invite": False,
        "can_manage_members": False,
        "can_link": False,
    }
    full_template = _insert_chat_template(
        auth, manager_id, "Demo Chat Full Control", send_all
    )
    member_template = _insert_chat_template(
        auth, manager_id, "Demo Chat Member", send_messages
    )
    reader_template = _insert_chat_template(
        auth, manager_id, "Demo Chat Read Only", read_only
    )

    public_room_id = "public"
    auth.connection.execute(
        "UPDATE chat_rooms SET name=?, created_by=?, created_at=? WHERE id=?",
        ("Lab Community", manager_id, (now - timedelta(days=7)).isoformat(), public_room_id),
    )
    buffer_room_id = str(uuid.uuid4())
    instrument_room_id = str(uuid.uuid4())
    for room_id, name, created in (
        (buffer_room_id, "Buffer preparation", now - timedelta(days=4)),
        (instrument_room_id, "Instrument training", now - timedelta(days=2)),
    ):
        auth.connection.execute(
            "INSERT INTO chat_rooms (id, name, is_public, created_by, created_at) "
            "VALUES (?, ?, 0, ?, ?)",
            (room_id, name, manager_id, created.isoformat()),
        )

    room_members = {
        public_room_id: (
            ("manager", full_template),
            ("chemist", member_template),
            ("technician", member_template),
        ),
        buffer_room_id: (
            ("manager", full_template),
            ("chemist", member_template),
            ("technician", member_template),
        ),
        instrument_room_id: (
            ("manager", full_template),
            ("technician", member_template),
        ),
    }
    for room_id, members in room_members.items():
        for username, template_id in members:
            permission_set = send_all if template_id == full_template else send_messages
            auth.connection.execute(
                "INSERT INTO chat_members "
                "(room_id, user_id, added_by, created_at, can_send, "
                "can_attach_files, can_send_voice_messages, can_invite, "
                "can_manage_members, can_link, permission_template_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    room_id,
                    ids[username],
                    manager_id,
                    (now - timedelta(days=3)).isoformat(),
                    int(permission_set["can_send"]),
                    int(permission_set["can_attach_files"]),
                    int(permission_set["can_send_voice_messages"]),
                    int(permission_set["can_invite"]),
                    int(permission_set["can_manage_members"]),
                    int(permission_set["can_link"]),
                    template_id,
                ),
            )

    auth.connection.execute(
        "INSERT INTO chat_invitations "
        "(room_id, user_id, invited_by, created_at, expires_at, can_send, "
        "can_attach_files, can_send_voice_messages, can_invite, "
        "can_manage_members, can_link, permission_template_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            buffer_room_id,
            ids["trainee"],
            manager_id,
            (now - timedelta(hours=2)).isoformat(),
            (now + timedelta(days=5)).isoformat(),
            0, 0, 0, 0, 0, 0, reader_template,
        ),
    )

    messages = []

    def add_message(
        room_id: str,
        username: str,
        content: str,
        sent_at: datetime,
        *,
        mention: str | None = None,
        attachment: tuple[str, str, bytes, str] | None = None,
    ) -> int:
        cursor = auth.connection.execute(
            "INSERT INTO chat_messages "
            "(room_id, user_id, content, created_at) VALUES (?, ?, ?, ?)",
            (room_id, ids[username], content, sent_at.isoformat()),
        )
        message_id = int(cursor.lastrowid)
        if mention is not None:
            auth.connection.execute(
                "INSERT INTO chat_message_mentions (message_id, user_id) VALUES (?, ?)",
                (message_id, ids[mention]),
            )
        if attachment is not None:
            file_name, mime_type, content_bytes, kind = attachment
            auth.connection.execute(
                "INSERT INTO chat_attachments "
                "(room_id, uploader_id, message_id, file_name, mime_type, "
                "content, attachment_kind, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    room_id,
                    ids[username],
                    message_id,
                    file_name,
                    mime_type,
                    content_bytes,
                    kind,
                    sent_at.isoformat(),
                ),
            )
        messages.append((room_id, username, message_id))
        return message_id

    community_messages = (
        ("manager", "Welcome to the local LabManager demo. Use this room to try chat, tags, and mentions.", 180),
        ("chemist", "The Tris buffer batch is ready for review. #buffer", 165),
        ("technician", "I added the inventory lot and linked it to the preparation record.", 148),
        ("manager", "Thanks! The current protocol is in the Buffer preparation room.", 130),
        ("chemist", "I will attach the short prep note here for the next shift.", 115),
        ("manager", "Good morning, @chemist. The latest journal entry is ready.", 12),
    )
    for username, content, minutes_ago in community_messages:
        add_message(
            public_room_id,
            username,
            content,
            now - timedelta(minutes=minutes_ago),
            mention="chemist" if "@chemist" in content else None,
        )

    buffer_message_specs = (
        ("manager", "Let's confirm the buffer preparation steps.", 2 * 24 * 60 + 35),
        ("chemist", "The linked mixture record includes the target pH.", 2 * 24 * 60 + 25),
        ("technician", "Attached the bench note with the recorded measurements.", 2 * 24 * 60 + 15),
        ("chemist", "A quick voice note for the handoff.", 2 * 24 * 60 + 5),
    )
    text_attachment = (
        "buffer-preparation-note.txt",
        "text/plain",
        b"Demo handoff note: review the linked record and follow local procedures.\n",
        "file",
    )
    for index, (username, content, minutes_ago) in enumerate(buffer_message_specs):
        attachment = None
        if index == 2:
            attachment = text_attachment
        elif index == 3:
            attachment = (
                "voice-demo-note.wav",
                "audio/wav",
                _make_voice_sample(),
                "voice",
            )
        add_message(
            buffer_room_id,
            username,
            content,
            now - timedelta(minutes=minutes_ago),
            attachment=attachment,
        )

    add_message(
        instrument_room_id,
        "manager",
        "Instrument training notes are collected here.",
        now - timedelta(days=1, hours=3),
    )
    add_message(
        instrument_room_id,
        "technician",
        "I have added a cleaning checklist to the shared record.",
        now - timedelta(days=1, hours=2, minutes=45),
    )

    latest_by_room: dict[str, int] = {}
    for room_id, _username, message_id in messages:
        latest_by_room[room_id] = message_id
    for room_id, members in room_members.items():
        latest_message_id = latest_by_room.get(room_id, 0)
        for username, _template_id in members:
            last_read = (
                max(0, latest_message_id - 1)
                if username == "chemist" and room_id == public_room_id
                else latest_message_id
            )
            auth.connection.execute(
                "INSERT INTO chat_reads (room_id, user_id, last_read_message_id) "
                "VALUES (?, ?, ?)",
                (room_id, ids[username], last_read),
            )

    scheduled_at = (now + timedelta(days=1)).isoformat()
    auth.connection.execute(
        "INSERT INTO chat_scheduled_messages "
        "(id, room_id, user_id, content, scheduled_at, created_at, status) "
        "VALUES (?, ?, ?, ?, ?, ?, 'pending')",
        (
            str(uuid.uuid4()),
            buffer_room_id,
            manager_id,
            "Review the next buffer-preparation batch at the start of the shift.",
            scheduled_at,
            now.isoformat(),
        ),
    )

    login_counts = {"manager": 12, "chemist": 8, "technician": 6, "trainee": 2}
    for username, count in login_counts.items():
        for login_number in range(count):
            logged_in_at = now - timedelta(
                days=login_number % 9,
                hours=(login_number * 3) % 24,
            )
            auth.connection.execute(
                "INSERT INTO manager_audit "
                "(actor_id, action, entity_type, entity_id, details_json, created_at) "
                "VALUES (?, 'login_succeeded', 'user', ?, '{}', ?)",
                (ids[username], ids[username], logged_in_at.isoformat()),
            )
        auth.connection.execute(
            "UPDATE auth_users SET last_login_at=?, updated_at=? WHERE id=?",
            (now.isoformat(), now.isoformat(), ids[username]),
        )
    auth.audit(manager_id, "demo_data_seeded", "server", None, {
        "accounts": len(ids),
        "chat_rooms": 3,
        "chat_messages": len(messages),
        "pending_invitations": 1,
    })
    auth.connection.commit()

    return {
        "public_room_id": public_room_id,
        "buffer_room_id": buffer_room_id,
        "instrument_room_id": instrument_room_id,
        "message_count": len(messages),
    }


def _make_voice_sample() -> bytes:
    sample_rate = 16_000
    duration_seconds = 0.8
    frequency = 440
    samples = (
        int(5000 * math.sin(2 * math.pi * frequency * index / sample_rate))
        for index in range(int(sample_rate * duration_seconds))
    )
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio_file:
        audio_file.setnchannels(1)
        audio_file.setsampwidth(2)
        audio_file.setframerate(sample_rate)
        audio_file.writeframes(
            b"".join(struct.pack("<h", sample) for sample in samples)
        )
    return buffer.getvalue()


def _seed_lab_records(database: Database, ids: dict[str, str]) -> dict[str, int]:
    reagent_ids: dict[str, int] = {}
    creators = ("chemist", "technician", "chemist", "manager", "technician")
    for index, (name, formula, form, alias, tag) in enumerate(REAGENTS):
        creator = creators[index % len(creators)]
        database.actor_id = ids[creator]
        values = {
            "name": name,
            "formula": formula,
            "physical_state": form,
            "alternative_names": alias,
            "description": f"Demo record for {name}.",
            "chemical_notes": "Example data for local LabManager evaluation.",
            "internal_notes": "Seeded demo record; replace with verified local data.",
            "tags": tag,
            "storage_temperature": "20",
            "storage_conditions": "Keep sealed in a dry, labeled container.",
            "shelf_life": "24 months",
            "light_sensitivity": "No",
            "moisture_sensitivity": "No",
            "air_sensitivity": "No",
            "inert_atmosphere": "No",
            "manufacturer": "Demo supplier",
            "supplier": "Demo supplier",
        }
        columns = list(values)
        cursor = database.execute(
            f"INSERT INTO reagents ({', '.join(columns)}) "
            f"VALUES ({', '.join('?' for _ in columns)})",
            tuple(values[column] for column in columns),
        )
        reagent_id = database.inserted_id(cursor)
        reagent_ids[name] = reagent_id
        database.audit(
            "reagent", reagent_id, "created", name,
            after=database.snapshot_row("reagents", reagent_id),
        )

    mixture_specs = (
        (
            "1x saline solution", "PBS-style working saline.",
            [
                ("reagent", reagent_ids["Purified water"], 100, "mL"),
                ("reagent", reagent_ids["Sodium chloride"], 0.9, "g"),
            ],
            "chemist", "7.0", "6.8", "7.2",
        ),
        (
            "Tris buffer", "A buffered aqueous solution.",
            [
                ("reagent", reagent_ids["Purified water"], 100, "mL"),
                ("reagent", reagent_ids["Tris base"], 1.21, "g"),
                ("reagent", reagent_ids["Hydrochloric acid"], 0.4, "mL"),
            ],
            "technician", "7.5", "7.2", "7.8",
        ),
        (
            "EDTA stock solution", "A dilute EDTA stock solution.",
            [
                ("reagent", reagent_ids["Purified water"], 100, "mL"),
                ("reagent", reagent_ids["EDTA disodium salt"], 3.72, "g"),
                ("reagent", reagent_ids["Sodium hydroxide"], 0.1, "g"),
            ],
            "chemist", "8.0", "", "",
        ),
        (
            "Agarose gel mix", "A demonstration agarose mixture.",
            [
                ("reagent", reagent_ids["Purified water"], 50, "mL"),
                ("reagent", reagent_ids["Agarose"], 0.5, "g"),
            ],
            "manager", "", "", "",
        ),
        (
            "Glycerol working mix", "A dilute glycerol and water mixture.",
            [
                ("reagent", reagent_ids["Purified water"], 80, "mL"),
                ("reagent", reagent_ids["Glycerol"], 20, "mL"),
                ("reagent", reagent_ids["D-Glucose"], 1, "g"),
            ],
            "technician", "", "", "",
        ),
    )
    mixture_ids: dict[str, int] = {}
    for name, description, components, creator, ph, ph_min, ph_max in mixture_specs:
        database.actor_id = ids[creator]
        mixture_values = {
            "name": name,
            "description": description,
            "physical_state": "Solution",
            "batch_amount": 100,
            "batch_unit": "mL",
            "concentration": "Working solution",
            "storage_temperature": "20",
            "storage_conditions": "Store sealed and labeled.",
            "shelf_life": "30 days",
            "storage_notes": "Demo storage note.",
            "internal_notes": "Seeded demo record.",
            "tags": "demo,aqueous",
            "has_ph": "Yes" if ph else "No",
            "ph": ph,
            "ph_min": ph_min,
            "ph_max": ph_max,
        }
        component_rows = [
            {
                "component_type": kind,
                "component_id": component_id,
                "quantity": quantity,
                "unit": unit,
                "concentration": "",
                "step_notes": "",
                "parent_component_index": None if index == 0 else 0,
            }
            for index, (kind, component_id, quantity, unit) in enumerate(components)
        ]
        mixture_ids[name] = database.save_mixture(
            None, mixture_values, component_rows
        )

    protocol_specs = (
        (
            "Prepare saline working solution",
            "Prepare and label a small saline working solution.",
            "chemist",
            "1x saline solution",
            [
                ("Gather clean glassware and purified water.", "Glassware", "Purified water", "100", "mL"),
                ("Add the required sodium chloride and mix until dissolved.", "Balance and stir rod", "Sodium chloride", "0.9", "g"),
                ("Label the prepared solution with name and date.", "Label", "1x saline solution", "100", "mL"),
            ],
        ),
        (
            "Prepare Tris buffer",
            "Create a small demonstration Tris buffer batch.",
            "technician",
            "Tris buffer",
            [
                ("Measure purified water into a clean vessel.", "Graduated cylinder", "Purified water", "100", "mL"),
                ("Add Tris base and mix until dissolved.", "Balance and stir rod", "Tris base", "1.21", "g"),
                ("Adjust carefully with acid as required by local procedure.", "PPE and pH meter", "Hydrochloric acid", "0.4", "mL"),
            ],
        ),
        (
            "Cast a demonstration agarose gel",
            "Prepare a small agarose gel mix for training.",
            "manager",
            "Agarose gel mix",
            [
                ("Measure water and agarose into a suitable vessel.", "Heat-safe vessel", "Agarose", "0.5", "g"),
                ("Dissolve using the locally approved heating method.", "Approved heating equipment", "Purified water", "50", "mL"),
                ("Allow the mixture to cool before handling and labeling.", "Gloves", "Agarose gel mix", "50", "mL"),
            ],
        ),
    )
    protocol_ids: dict[str, int] = {}
    for name, description, creator, reference_name, steps in protocol_specs:
        database.actor_id = ids[creator]
        reference_kind = "mixture" if reference_name in mixture_ids else "reagent"
        reference_id = (
            mixture_ids[reference_name]
            if reference_kind == "mixture"
            else reagent_ids[reference_name]
        )
        protocol_ids[name] = save_protocol(database, None, {
            "name": name,
            "protocol_format": "steps",
            "description": description,
            "purpose": "Training example for the local demo server.",
            "materials": reference_name,
            "equipment": "Standard bench equipment",
            "safety": "Follow local laboratory safety procedures.",
            "requires_booking": "No",
            "estimated_duration": "30 minutes",
            "difficulty": "Beginner",
            "author": creator,
            "content": "",
            "tags": "demo,training",
            "references": [{
                "entity_type": reference_kind,
                "entity_id": reference_id,
            }],
            "steps": [
                {
                    "instructions": instructions,
                    "equipment": equipment,
                    "requires_booking": "No",
                    "duration": "10 minutes",
                    "reagent_name": reagent_name,
                    "reagent_quantity": quantity,
                    "reagent_unit": unit,
                    "notes": "",
                    "warnings": "",
                }
                for instructions, equipment, reagent_name, quantity, unit in steps
            ],
        })

    inventory_specs = (
        ("reagent", reagent_ids["Purified water"], 2000, "mL", "W-001", "chemist"),
        ("reagent", reagent_ids["Sodium chloride"], 500, "g", "N-002", "technician"),
        ("reagent", reagent_ids["Tris base"], 100, "g", "T-003", "chemist"),
        ("reagent", reagent_ids["EDTA disodium salt"], 50, "g", "E-004", "manager"),
        ("reagent", reagent_ids["Agarose"], 25, "g", "A-005", "technician"),
        ("mixture", mixture_ids["1x saline solution"], 250, "mL", "PBS-006", "chemist"),
        ("mixture", mixture_ids["Tris buffer"], 100, "mL", "TR-007", "technician"),
        ("mixture", mixture_ids["Glycerol working mix"], 100, "mL", "GL-008", "manager"),
    )
    inventory_ids: list[int] = []
    for kind, entity_id, quantity, unit, lot, creator in inventory_specs:
        database.actor_id = ids[creator]
        inventory_ids.append(database.create_inventory_item({
            "entity_type": kind,
            "entity_id": entity_id,
            "quantity": quantity,
            "unit": unit,
            "lot_number": lot,
            "critical_threshold": quantity * 0.1,
            "storage_location": f"Demo cabinet / shelf {entity_id}",
            "date_received": date.today().isoformat(),
            "notes": "Seeded demo inventory lot.",
        }))

    today = date.today().isoformat()
    journal_specs = (
        (
            "Saline preparation run",
            "Preparation",
            "Prepared the linked saline working mixture and recorded the batch details.",
            "saline,training",
            "Prepare saline working solution",
            "1x saline solution",
            "chemist",
        ),
        (
            "Tris buffer pH check",
            "Observation",
            "Single-value pH entry demonstrates recording a measured pH without a range.",
            "buffer,pH,training",
            "Prepare Tris buffer",
            "Tris buffer",
            "technician",
        ),
        (
            "Agarose training notes",
            "Protocol",
            "Training notes for the demonstration protocol and its linked mixture.",
            "training,gel",
            "Cast a demonstration agarose gel",
            "Agarose gel mix",
            "manager",
        ),
    )
    journal_ids: list[int] = []
    for title, entry_type, content, tags, protocol_name, mixture_name, owner in journal_specs:
        database.actor_id = ids[owner]
        journal_ids.append(database.save_journal_entry(None, {
            "title": title,
            "entry_type": entry_type,
            "entry_date": today,
            "content": content,
            "tags": tags,
            "protocol_id": protocol_ids[protocol_name],
            "mixture_id": mixture_ids[mixture_name],
        }))

    return {
        "reagents": len(reagent_ids),
        "mixtures": len(mixture_ids),
        "protocols": len(protocol_ids),
        "inventory": len(inventory_ids),
        "journals": len(journal_ids),
    }


def _write_config(folder: Path) -> None:
    ServerConfig.create(
        folder=folder,
        bind_host="127.0.0.1",
        port=8765,
        address="http://127.0.0.1:8765",
    ).save()


def _seed(folder: Path) -> dict[str, int]:
    folder.mkdir(parents=True, exist_ok=True)
    final_paths = (
        folder / "labmanager-server.json",
        folder / "auth.sqlite3",
        folder / "lab.sqlite3",
        folder / "offline_demo.sqlite3",
    )
    existing = [path.name for path in final_paths if path.exists()]
    if existing:
        raise FileExistsError(
            "Refusing to overwrite existing demo files: " + ", ".join(existing)
        )

    with tempfile.TemporaryDirectory(
        prefix=f".{folder.name}-seed-",
        dir=folder.parent,
    ) as temporary:
        staging = Path(temporary)
        auth = AuthStore(staging / "auth.sqlite3")
        try:
            ids = _create_accounts(auth)
            chat_data = _create_chat_data(auth, ids)
        finally:
            auth.close()

        database = Database(str(staging / "lab.sqlite3"))
        try:
            lab_counts = _seed_lab_records(database, ids)
            database.actor_id = ids["manager"]
            database.audit(
                "server",
                None,
                "demo_data_seeded",
                "Seeded lab data: " + ", ".join(
                    f"{name}={count}" for name, count in lab_counts.items()
                ),
            )
        finally:
            database.close()

        shutil.copy2(
            staging / "lab.sqlite3",
            staging / "offline_demo.sqlite3",
        )
        _write_config(staging)
        for file_name in (
            "labmanager-server.json",
            "auth.sqlite3",
            "lab.sqlite3",
            "offline_demo.sqlite3",
        ):
            os.replace(staging / file_name, folder / file_name)

    return {
        **lab_counts,
        "chat_rooms": 3,
        "chat_messages": chat_data["message_count"],
        "pending_invitations": 1,
        "offline_database": 1,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Create a reproducible localhost LabManager demo server."
    )
    parser.add_argument(
        "--folder",
        type=Path,
        default=Path(__file__).resolve().parent,
        help="target folder (existing server files will not be overwritten)",
    )
    args = parser.parse_args()
    folder = args.folder.expanduser().resolve()
    counts = _seed(folder)
    print(f"Seeded LabManager demo server in {folder}")
    print("Accounts (local demo password: 1111):")
    for username, role in ACCOUNT_ROLES.items():
        print(f"  {role}: {username}")
    print("Seeded records: " + ", ".join(
        f"{name}={count}" for name, count in counts.items()
    ))


if __name__ == "__main__":
    main()
