import os
import io
import json
import sqlite3
import tempfile
import threading
import zipfile
from datetime import timedelta
from email.message import Message

import pytest
from fastapi.testclient import TestClient

from lab_manager.auth_store import (
    ActiveSessionError,
    AuthStore,
    ENTITY_PERMISSIONS,
    PasswordResetRequiredError,
    default_user_permissions,
    empty_user_permissions,
)
from lab_manager.database import Database
from lab_manager import online_media, server as server_module
from lab_manager.server import create_app, deliver_due_scheduled_messages


def test_auth_store_hashes_passwords_and_revokes_sessions():
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "auth.sqlite3")
        store = AuthStore(path)
        manager = store.create_user("manager", "correct-horse-battery")
        login = store.login("manager", "correct-horse-battery")
        assert login is not None
        token, user = login
        assert user["id"] == manager["id"]
        session = store.connection.execute(
            "SELECT token_hash FROM auth_sessions WHERE user_id=?", (user["id"],)
        ).fetchone()
        assert session["token_hash"] != token
        assert store.resolve_session(token)["id"] == user["id"]
        assert store.login("manager", "incorrect-password") is None
        store.logout(token, user["id"])
        assert store.resolve_session(token) is None
        stored_user = store.connection.execute(
            "SELECT password_hash FROM auth_users WHERE id=?", (user["id"],)
        ).fetchone()
        assert stored_user["password_hash"] != "correct-horse-battery"
        store.close()


def test_forgot_password_emails_token_only_for_matching_registered_email(
    tmp_path, monkeypatch,
):
    auth_path = tmp_path / "auth.sqlite3"
    lab_path = tmp_path / "lab.sqlite3"
    auth = AuthStore(auth_path)
    manager = auth.create_user("manager", "manager-password-123", "manager")
    auth.create_user(
        "alice",
        "alice-password-123",
        actor_id=manager["id"],
        profile={"email": "alice@example.test"},
    )
    auth.close()

    sent = []

    def send_reset(_config_path, recipient, username, token):
        sent.append((recipient, username, token))
        return True, None

    monkeypatch.setattr(
        server_module, "send_password_reset_email", send_reset
    )
    with TestClient(create_app(auth_path, lab_path)) as client:
        response = client.post(
            "/auth/password-reset/request",
            json={"username": "alice", "email": "alice@example.test"},
        )
        assert response.status_code == 200
        assert sent and sent[0][:2] == ("alice@example.test", "alice")
        assert sent[0][2] not in response.text

        invalid = client.post(
            "/auth/password-reset/request",
            json={"username": "alice", "email": "wrong@example.test"},
        )
        assert invalid.status_code == 200
        assert len(sent) == 1

    auth = AuthStore(auth_path)
    try:
        assert auth.login("alice", "alice-password-123") is None
        with pytest.raises(PasswordResetRequiredError):
            auth.login("alice", sent[0][2])
    finally:
        auth.close()


def test_sqlite_connections_support_fastapi_worker_thread_handoffs():
    def run_in_worker(callback):
        errors = []

        def run():
            try:
                callback()
            except Exception as error:
                errors.append(error)

        worker = threading.Thread(target=run)
        worker.start()
        worker.join()
        assert errors == []

    with tempfile.TemporaryDirectory() as directory:
        auth = AuthStore(os.path.join(directory, "auth.sqlite3"))
        auth.create_user("worker", "worker-password-123")
        token, _user = auth.login("worker", "worker-password-123")
        try:
            run_in_worker(lambda: auth.resolve_session(token))
            run_in_worker(auth.close)
        finally:
            auth.connection.close()

        database = Database(os.path.join(directory, "lab.sqlite3"))
        try:
            run_in_worker(lambda: database.fetchall("SELECT 1"))
            run_in_worker(database.close)
        finally:
            database.connection.close()


def test_user_presence_tracks_sessions_and_manual_status():
    with tempfile.TemporaryDirectory() as directory:
        store = AuthStore(os.path.join(directory, "auth.sqlite3"))
        manager = store.create_user("manager", "correct-horse-battery", "manager")
        store.create_user("scientist", "another-secure-password")
        manager_token, _ = store.login("manager", "correct-horse-battery")
        scientist_token, scientist = store.login(
            "scientist", "another-secure-password"
        )

        assert {
            row["username"]: row["presence"]
            for row in store.list_user_presence()
        } == {"manager": "online", "scientist": "online"}
        store.set_presence(scientist_token, "do_not_disturb")
        assert next(
            row for row in store.list_online_users()
            if row["user_id"] == scientist["id"]
        )["presence"] == "do_not_disturb"
        with pytest.raises(ValueError, match="Choose Online"):
            store.set_presence(scientist_token, "invisible")
        store.set_presence(scientist_token, "offline")
        assert next(
            row for row in store.list_user_presence()
            if row["username"] == "scientist"
        )["presence"] == "offline"
        store.logout(manager_token, manager["id"])
        assert next(
            row for row in store.list_user_presence()
            if row["username"] == "manager"
        )["presence"] == "offline"
        store.close()


def test_manual_presence_persists_but_automatic_away_does_not():
    with tempfile.TemporaryDirectory() as directory:
        store = AuthStore(os.path.join(directory, "auth.sqlite3"))
        store.create_user("presence", "presence-password-123")
        token, user = store.login("presence", "presence-password-123")
        store.set_presence(token, "away")
        store.logout(token, user["id"])

        token, user = store.login("presence", "presence-password-123")
        assert user["presence"] == "away"
        store.set_presence(token, "online")
        store.set_presence(token, "away", persist=False)
        store.logout(token, user["id"])

        _token, user = store.login("presence", "presence-password-123")
        assert user["presence"] == "online"
        store.close()


def test_auth_store_migrates_persistent_presence_column():
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "auth.sqlite3")
        store = AuthStore(path)
        store.connection.execute(
            "ALTER TABLE auth_users DROP COLUMN presence_status"
        )
        store.connection.commit()
        store.close()

        migrated = AuthStore(path)
        columns = {
            row["name"]
            for row in migrated.connection.execute(
                "PRAGMA table_info(auth_users)"
            )
        }
        assert "presence_status" in columns
        migrated.close()


def test_preflight_verifies_credentials_without_creating_a_session():
    with tempfile.TemporaryDirectory() as directory:
        store = AuthStore(os.path.join(directory, "auth.sqlite3"))
        store.create_user("manager", "correct-horse-battery", "manager")
        verified = store.verify_credentials(
            "manager", "correct-horse-battery", "127.0.0.1"
        )
        assert verified["username"] == "manager"
        assert store.connection.execute(
            "SELECT COUNT(*) FROM auth_sessions"
        ).fetchone()[0] == 0
        assert store.verify_credentials(
            "manager", "wrong-password", "127.0.0.1"
        ) is None
        failed_event = next(
            row for row in store.list_audit()
            if row["action"] == "login_failed"
        )
        assert failed_event["details"]["username"] == "manager"
        token, user = store.login("manager", "correct-horse-battery", "127.0.0.1")
        with pytest.raises(ActiveSessionError, match="already signed in"):
            store.verify_credentials(
                "manager", "correct-horse-battery", "127.0.0.1"
            )
        assert any(
            row["action"] == "login_blocked_active_session"
            for row in store.list_audit()
        )
        store.logout(token, user["id"])
        store.close()


def test_stale_session_is_reaped_after_process_shutdown():
    with tempfile.TemporaryDirectory() as directory:
        store = AuthStore(os.path.join(directory, "auth.sqlite3"))
        store.create_user("manager", "correct-horse-battery", "manager")
        token, user = store.login("manager", "correct-horse-battery")
        stale = (
            store.now() - timedelta(seconds=store.ACTIVE_SESSION_SECONDS + 1)
        ).isoformat()
        store.connection.execute(
            "UPDATE auth_sessions SET last_seen_at=? WHERE user_id=?",
            (stale, user["id"]),
        )
        store.connection.commit()

        assert store.resolve_session(token) is None
        assert store.verify_credentials(
            "manager", "correct-horse-battery"
        )["id"] == user["id"]
        assert store.connection.execute(
            "SELECT COUNT(*) FROM auth_sessions WHERE user_id=?", (user["id"],)
        ).fetchone()[0] == 0
        assert store.login("manager", "correct-horse-battery") is not None
        store.close()


def test_auth_store_migrates_chat_invitation_expiry_column():
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "auth.sqlite3")
        store = AuthStore(path)
        store.connection.execute(
            "ALTER TABLE chat_invitations DROP COLUMN expires_at"
        )
        store.connection.commit()
        store.close()

        migrated = AuthStore(path)
        columns = {
            row["name"]
            for row in migrated.connection.execute(
                "PRAGMA table_info(chat_invitations)"
            )
        }
        assert "expires_at" in columns
        migrated.connection.execute(
            "DELETE FROM chat_invitations WHERE expires_at IS NOT NULL "
            "AND expires_at<=?",
            (migrated.now().isoformat(),),
        )
        migrated.close()


def test_authenticated_heartbeat_acknowledges_live_session():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        user = auth.create_user(
            "heartbeat", "heartbeat-password-123",
            permissions=default_user_permissions(),
        )
        auth.close()

        with TestClient(create_app(auth_path, lab_path)) as client:
            login = client.post(
                "/auth/login",
                json={
                    "username": "heartbeat",
                    "password": "heartbeat-password-123",
                },
            )
            headers = {
                "Authorization": f"Bearer {login.json()['access_token']}"
            }
            response = client.post("/auth/heartbeat", headers=headers)

            assert response.status_code == 200
            assert response.json()["status"] == "ok"
            assert response.json()["user_id"] == user["id"]
            assert response.json()["timeout_seconds"] == AuthStore.ACTIVE_SESSION_SECONDS
            assert response.json()["server_time"]


def test_api_keeps_auth_data_separate_and_enforces_manager_role():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        auth.create_user("manager", "correct-horse-battery", "manager")
        auth.create_user(
            "scientist", "another-secure-password", "user",
            permissions=default_user_permissions(),
        )
        auth.close()
        with TestClient(create_app(auth_path, lab_path)) as client:
            rejected = client.post(
                "/auth/login",
                json={"username": "manager", "password": "not-the-password"},
            )
            assert rejected.status_code == 401
            login = client.post(
                "/auth/login",
                json={"username": "manager", "password": "correct-horse-battery"},
            )
            assert login.status_code == 200
            manager_token = login.json()["access_token"]
            manager_headers = {"Authorization": f"Bearer {manager_token}"}

            created = client.post(
                "/api/lab/reagent",
                headers=manager_headers,
                json={"name": "Sodium chloride", "formula": "NaCl"},
            )
            assert created.status_code == 201
            assert created.json()["entity"]["name"] == "Sodium chloride"

            user_login = client.post(
                "/auth/login",
                json={"username": "scientist", "password": "another-secure-password"},
            )
            user_headers = {
                "Authorization": f"Bearer {user_login.json()['access_token']}"
            }
            denied = client.get("/manager/users", headers=user_headers)
            assert denied.status_code == 403
            assert client.get(
                "/manager/sessions", headers=user_headers
            ).status_code == 403
            assert client.get("/api/lab/reagent", headers=user_headers).status_code == 200
            sessions = client.get("/manager/sessions", headers=manager_headers)
            assert sessions.status_code == 200
            assert {row["username"] for row in sessions.json()} == {
                "manager", "scientist"
            }

            changed_role = client.patch(
                f"/manager/users/{user_login.json()['user']['id']}",
                headers=manager_headers,
                json={"role": "manager"},
            )
            assert changed_role.status_code == 422
            assert client.get("/manager/users", headers=user_headers).status_code == 403
            self_demotion = client.patch(
                f"/manager/users/{login.json()['user']['id']}",
                headers=manager_headers,
                json={"role": "user"},
            )
            assert self_demotion.status_code == 422

            auth_connection = sqlite3.connect(auth_path)
            try:
                auth_tables = {
                    row[0] for row in auth_connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
            finally:
                auth_connection.close()
            lab_connection = sqlite3.connect(lab_path)
            try:
                lab_tables = {
                    row[0] for row in lab_connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
            finally:
                lab_connection.close()
            assert "auth_users" in auth_tables
            assert "reagents" not in auth_tables
            assert "reagents" in lab_tables
            assert "auth_users" not in lab_tables


def test_server_blocks_second_active_session_for_same_username():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        auth.create_user("manager", "correct-horse-battery", "manager")
        auth.close()

        with TestClient(create_app(auth_path, lab_path)) as client:
            credentials = {
                "username": "manager",
                "password": "correct-horse-battery",
            }
            first = client.post("/auth/login", json=credentials)
            assert first.status_code == 200
            first_token = first.json()["access_token"]

            second = client.post("/auth/login", json=credentials)
            assert second.status_code == 409
            assert "already signed in" in second.json()["detail"].lower()

            logged_out = client.post(
                "/auth/logout",
                headers={"Authorization": f"Bearer {first_token}"},
            )
            assert logged_out.status_code == 200

            next_client = client.post("/auth/login", json=credentials)
            assert next_client.status_code == 200


def test_permission_templates_assign_custom_permissions_without_manager_role_changes():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        auth.create_user("manager", "manager-password-123", "manager")
        auth.close()

        with TestClient(create_app(auth_path, lab_path)) as client:
            login = client.post(
                "/auth/login",
                json={"username": "manager", "password": "manager-password-123"},
            )
            headers = {
                "Authorization": f"Bearer {login.json()['access_token']}"
            }
            permissions = default_user_permissions()
            permissions["protocol"]["history"] = False
            permissions["admin"]["view_tracking"] = True
            template_response = client.post(
                "/manager/permission-templates",
                headers=headers,
                json={"name": "Protocol reviewer", "permissions": permissions},
            )
            assert template_response.status_code == 201
            template = template_response.json()

            created = client.post(
                "/manager/users",
                headers=headers,
                json={
                    "username": "reviewer",
                    "password": "reviewer-password-123",
                    "permission_template_id": template["id"],
                },
            )
            assert created.status_code == 201
            assert created.json()["permission_template_id"] == template["id"]
            assert created.json()["permissions"]["protocol"]["history"] is False

            user_id = created.json()["id"]
            custom_permissions = default_user_permissions()
            custom_permissions["protocol"]["history"] = True
            customized = client.patch(
                f"/manager/users/{user_id}",
                headers=headers,
                json={"permissions": custom_permissions},
            )
            assert customized.status_code == 200
            assert customized.json()["permission_template_id"] is None
            assert customized.json()["permissions"]["protocol"]["history"] is True

            second_manager = client.post(
                "/manager/users",
                headers=headers,
                json={
                    "username": "secondmanager",
                    "password": "another-password-123",
                    "role": "manager",
                },
            )
            assert second_manager.status_code == 201
            assert second_manager.json()["is_root_manager"] is False
            assert second_manager.json()["manager_id"] == login.json()["user"]["id"]
            assert client.patch(
                f"/manager/users/{login.json()['user']['id']}",
                headers=headers,
                json={"permissions": empty_user_permissions()},
            ).status_code == 422


def test_delegated_managers_are_scoped_by_granted_permissions_and_ownership():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        auth.create_user("rootmanager", "root-password-123", "manager")
        auth.close()
        with TestClient(create_app(auth_path, lab_path)) as client:
            def login(username, password):
                result = client.post(
                    "/auth/login",
                    json={"username": username, "password": password},
                )
                assert result.status_code == 200
                return {
                    "Authorization": f"Bearer {result.json()['access_token']}"
                }

            root_headers = login("rootmanager", "root-password-123")
            scoped = empty_user_permissions()
            scoped["reagent"]["read"] = True
            scoped["admin_actions"]["manage_users"] = {
                "read": True, "create": True, "edit": True, "delete": True,
            }
            manager_result = client.post(
                "/manager/users",
                headers=root_headers,
                json={
                    "username": "groupmanager",
                    "role": "manager",
                    "permissions": scoped,
                },
            )
            assert manager_result.status_code == 201
            manager = manager_result.json()
            assert manager["is_root_manager"] is False
            assert manager["permissions"]["reagent"]["read"] is True
            assert manager["permissions"]["protocol"]["read"] is False
            initial_login = client.post(
                "/auth/login",
                json={
                    "username": "groupmanager",
                    "password": manager["initial_password"],
                },
            )
            assert initial_login.status_code == 428
            reset = client.post(
                "/auth/complete-required-password-reset",
                json={
                    "username": "groupmanager",
                    "current_password": manager["initial_password"],
                    "new_password": "new-manager-password-123",
                },
            )
            assert reset.status_code == 200
            manager_headers = login(
                "groupmanager", "new-manager-password-123"
            )

            assert client.get(
                "/manager/settings", headers=manager_headers
            ).status_code == 403
            assert client.get(
                "/api/lab/protocol", headers=manager_headers
            ).status_code == 403
            assert client.get(
                "/api/lab/reagent", headers=manager_headers
            ).status_code == 200

            escalated = default_user_permissions()
            rejected = client.post(
                "/manager/users",
                headers=manager_headers,
                json={
                    "username": "escalated",
                    "permissions": escalated,
                },
            )
            assert rejected.status_code == 422
            child = client.post(
                "/manager/users",
                headers=manager_headers,
                json={
                    "username": "groupuser",
                    "permissions": scoped,
                },
            )
            assert child.status_code == 201
            assert child.json()["manager_id"] == manager["id"]
            assert client.get(
                "/manager/users", headers=manager_headers
            ).json()[0]["username"] == "groupuser"
            assert client.delete(
                f"/manager/users/{manager['id']}", headers=manager_headers
            ).status_code == 422
            assert client.delete(
                f"/manager/users/{child.json()['id']}",
                headers=manager_headers,
            ).status_code == 200
            assert client.delete(
                f"/manager/users/{manager['id']}",
                headers=root_headers,
            ).status_code == 200


def test_journal_entries_are_owner_private_and_shares_are_item_specific():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        manager = auth.create_user("manager", "manager-password-123", "manager")
        owner_permissions = default_user_permissions()
        owner_permissions["journal"]["read"] = False
        owner_permissions["journal"]["edit"] = False
        owner = auth.create_user(
            "owner", "owner-password-123", permissions=owner_permissions
        )
        reader = auth.create_user(
            "reader", "reader-password-123",
            permissions=default_user_permissions(),
        )
        auth.close()

        with TestClient(create_app(auth_path, lab_path)) as client:
            def login(username: str, password: str) -> dict[str, str]:
                result = client.post(
                    "/auth/login", json={"username": username, "password": password}
                )
                assert result.status_code == 200
                return {"Authorization": f"Bearer {result.json()['access_token']}"}

            manager_headers = login("manager", "manager-password-123")
            owner_headers = login("owner", "owner-password-123")
            reader_headers = login("reader", "reader-password-123")
            created = client.post(
                "/api/lab/journal",
                headers=owner_headers,
                json={"title": "Private entry", "content": "owner-only note"},
            )
            assert created.status_code == 201
            journal_id = created.json()["id"]

            assert client.get(
                "/api/lab/journal", headers=manager_headers
            ).json() == []
            assert client.get(
                f"/api/lab/journal/{journal_id}", headers=manager_headers
            ).status_code == 404
            assert all(
                row.get("entity_type") != "journal"
                for row in client.get(
                    "/manager/audit", headers=manager_headers
                ).json()
            )
            backup = client.get("/manager/backup", headers=manager_headers)
            assert backup.status_code == 200
            with zipfile.ZipFile(io.BytesIO(backup.content)) as archive:
                private_backup_path = os.path.join(directory, "private-backup.sqlite3")
                with open(private_backup_path, "wb") as backup_file:
                    backup_file.write(archive.read("lab.sqlite3"))
            private_backup = sqlite3.connect(private_backup_path)
            assert private_backup.execute(
                "SELECT COUNT(*) FROM journal_entries"
            ).fetchone()[0] == 0
            assert private_backup.execute(
                "SELECT COUNT(*) FROM journal_versions"
            ).fetchone()[0] == 0
            private_backup.close()
            assert client.get(
                f"/api/lab/journal/{journal_id}", headers=owner_headers
            ).status_code == 200
            assert client.put(
                f"/api/lab/journal/{journal_id}",
                headers=owner_headers,
                json={"title": "Updated private entry", "content": "updated"},
            ).status_code == 200

            assert client.get(
                f"/api/lab/journal/{journal_id}", headers=reader_headers
            ).status_code == 404
            updated_share = client.put(
                f"/api/lab/journal/{journal_id}/shares/{reader['id']}",
                headers=owner_headers,
                json={"can_view": True, "can_edit": False},
            )
            assert updated_share.status_code == 200
            shares = client.get(
                f"/api/lab/journal/{journal_id}/shares", headers=owner_headers
            )
            assert shares.status_code == 200
            assert shares.json()[0]["username"] == "reader"
            assert client.get(
                f"/api/lab/journal/{journal_id}", headers=reader_headers
            ).status_code == 200
            assert client.put(
                f"/api/lab/journal/{journal_id}",
                headers=reader_headers,
                json={"title": "Unauthorized edit", "content": ""},
            ).status_code == 403

            assert client.put(
                f"/api/lab/journal/{journal_id}/shares/{reader['id']}",
                headers=owner_headers,
                json={"can_view": True, "can_edit": True},
            ).status_code == 200
            assert client.put(
                f"/api/lab/journal/{journal_id}",
                headers=reader_headers,
                json={"title": "Shared edit", "content": "permitted edit"},
            ).status_code == 200

            assert client.delete(
                f"/api/lab/journal/{journal_id}/shares/{owner['id']}",
                headers=owner_headers,
            ).status_code == 422
            assert client.put(
                f"/api/lab/journal/{journal_id}/shares/{manager['id']}",
                headers=owner_headers,
                json={"can_view": True, "can_edit": False},
            ).status_code == 403
            assert client.delete(
                f"/api/lab/journal/{journal_id}/shares/{reader['id']}",
                headers=owner_headers,
            ).status_code == 200
            assert client.get(
                f"/api/lab/journal/{journal_id}", headers=reader_headers
            ).status_code == 404


def test_private_chats_support_members_messages_and_item_references():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        auth.create_user("manager", "manager-password-123", "manager")
        permissions = default_user_permissions()
        alice = auth.create_user("alice", "alice-password-123", permissions=permissions)
        bob = auth.create_user("bob", "bob-password-123", permissions=permissions)
        eve = auth.create_user("eve", "eve-password-123", permissions=permissions)
        auth.close()

        with TestClient(create_app(auth_path, lab_path)) as client:
            def login(username: str, password: str) -> dict[str, str]:
                result = client.post(
                    "/auth/login", json={"username": username, "password": password}
                )
                assert result.status_code == 200
                return {"Authorization": f"Bearer {result.json()['access_token']}"}

            alice_headers = login("alice", "alice-password-123")
            bob_headers = login("bob", "bob-password-123")
            eve_headers = login("eve", "eve-password-123")
            manager_headers = login("manager", "manager-password-123")
            reagent = client.post(
                "/api/lab/reagent", headers=alice_headers,
                json={"name": "Chat-linked reagent"},
            )
            assert reagent.status_code == 201
            room = client.post(
                "/api/chats", headers=alice_headers,
                json={"name": "Private lab chat"},
            )
            assert room.status_code == 201
            room_id = room.json()["id"]
            messages_path = f"/api/chats/{room_id}/messages"
            assert client.get(messages_path, headers=bob_headers).status_code == 404
            assert client.get(
                messages_path, headers=manager_headers
            ).status_code == 404

            invitation = client.post(
                f"/api/chats/{room_id}/members/{bob['id']}",
                headers=alice_headers,
            )
            assert invitation.status_code == 200
            assert invitation.json()["status"] == "invited"
            assert client.get(
                "/api/chat-invitations", headers=bob_headers
            ).json()[0]["room_id"] == room_id
            assert client.post(
                f"/api/chat-invitations/{room_id}/accept", headers=bob_headers
            ).status_code == 200
            owner_settings = client.get(
                f"/api/chats/{room_id}/settings", headers=alice_headers
            )
            assert owner_settings.status_code == 200
            assert owner_settings.json()["can_configure"] is True
            assert client.put(
                f"/api/chats/{room_id}/settings",
                headers=alice_headers,
                json={"members": [{
                    "user_id": bob["id"],
                    "can_send": False,
                    "can_invite": True,
                    "can_manage_members": False,
                }]},
            ).status_code == 200
            bob_settings = client.get(
                f"/api/chats/{room_id}/settings", headers=bob_headers
            )
            bob_capabilities = next(
                member for member in bob_settings.json()["members"]
                if member["id"] == bob["id"]
            )
            assert bob_capabilities["can_send"] is False
            assert bob_capabilities["can_invite"] is True
            assert client.post(
                messages_path,
                headers=bob_headers,
                json={"content": "This should be denied."},
            ).status_code == 403
            assert client.post(
                f"/api/chats/{room_id}/files",
                headers=bob_headers,
                params={"filename": "voice.m4a"},
                content=b"audio data",
            ).status_code == 403
            delegated_invitation = client.post(
                f"/api/chats/{room_id}/members/{eve['id']}",
                headers=bob_headers,
            )
            assert delegated_invitation.status_code == 200
            assert delegated_invitation.json()["status"] == "invited"
            assert client.post(
                "/auth/presence",
                headers=bob_headers,
                json={"status": "away"},
            ).status_code == 200
            presence = client.get("/api/users/presence", headers=alice_headers)
            assert presence.status_code == 200
            assert next(
                user for user in presence.json() if user["id"] == bob["id"]
            )["presence"] == "away"
            members = client.get(
                f"/api/chats/{room_id}/members", headers=bob_headers
            )
            assert members.status_code == 200
            assert next(
                member for member in members.json() if member["id"] == bob["id"]
            )["presence"] == "away"
            assert client.post(
                "/auth/presence",
                headers=bob_headers,
                json={"status": "invalid"},
            ).status_code == 422
            sent = client.post(
                messages_path, headers=alice_headers,
                json={
                    "content": "Please review this item.",
                    "entity_type": "reagent",
                    "entity_id": reagent.json()["entity"]["id"],
                },
            )
            assert sent.status_code == 201
            chats = client.get("/api/chats", headers=bob_headers).json()
            assert next(chat for chat in chats if chat["id"] == room_id)["unread_count"] == 1
            received = client.get(messages_path, headers=bob_headers)
            assert received.status_code == 200
            assert received.json()[0]["content"] == "Please review this item."
            assert received.json()[0]["reference"]["name"] == "Chat-linked reagent"
            water = client.post(
                "/api/lab/reagent", headers=alice_headers,
                json={"name": "Water"},
            ).json()["entity"]
            inline_content = "Review Chat-linked reagent and Water."
            inline_message = client.post(
                messages_path,
                headers=alice_headers,
                json={
                    "content": inline_content,
                    "references": [
                        {
                            "start": 7,
                            "end": 26,
                            "entity_type": "reagent",
                            "entity_id": reagent.json()["entity"]["id"],
                        },
                        {
                            "start": 31,
                            "end": 36,
                            "entity_type": "reagent",
                            "entity_id": water["id"],
                        },
                    ],
                },
            )
            assert inline_message.status_code == 201
            inline_received = client.get(
                f"{messages_path}?after_id={received.json()[0]['id']}",
                headers=bob_headers,
            ).json()[0]
            assert inline_received["content"] == inline_content
            assert [item["reference"]["name"] for item in inline_received["references"]] == [
                "Chat-linked reagent", "Water",
            ]
            invalid_reference = client.post(
                messages_path,
                headers=alice_headers,
                json={
                    "content": inline_content,
                    "references": [{
                        "start": 7,
                        "end": 26,
                        "entity_type": "reagent",
                        "entity_id": water["id"],
                    }],
                },
            )
            assert invalid_reference.status_code == 422

            assert client.post(
                f"/api/chats/{room_id}/files",
                headers=eve_headers,
                params={"filename": "blocked.txt"},
                content=b"not allowed",
            ).status_code == 404
            upload = client.post(
                f"/api/chats/{room_id}/files",
                headers=alice_headers,
                params={"filename": "notes.txt"},
                content=b"Attached notes",
            )
            assert upload.status_code == 201
            attachment_message = client.post(
                messages_path,
                headers=alice_headers,
                json={
                    "content": "",
                    "attachment_ids": [upload.json()["id"]],
                },
            )
            assert attachment_message.status_code == 201
            attachment_received = client.get(
                f"{messages_path}?after_id={inline_message.json()['id']}",
                headers=bob_headers,
            ).json()[0]
            assert attachment_received["attachments"][0]["file_name"] == "notes.txt"
            assert attachment_received["attachments"][0]["size_bytes"] == len(
                b"Attached notes"
            )
            downloaded = client.get(
                f"/api/chats/{room_id}/files/{upload.json()['id']}",
                headers=bob_headers,
            )
            assert downloaded.status_code == 200
            assert downloaded.content == b"Attached notes"
            assert client.get(
                f"/api/chats/{room_id}/files/{upload.json()['id']}",
                headers=eve_headers,
            ).status_code == 404
            image_upload = client.post(
                f"/api/chats/{room_id}/files",
                headers=alice_headers,
                params={"filename": "search-preview.png"},
                content=b"not-decoded-in-search",
            )
            assert image_upload.status_code == 201
            image_message = client.post(
                messages_path,
                headers=alice_headers,
                json={
                    "content": "Searchable image preview",
                    "attachment_ids": [image_upload.json()["id"]],
                },
            )
            assert image_message.status_code == 201
            search_results = client.get(
                "/api/chats/messages/search",
                headers=bob_headers,
                params={"q": "Searchable image"},
            )
            assert search_results.status_code == 200
            assert search_results.json()[0]["attachments"] == [{
                "id": image_upload.json()["id"],
                "file_name": "search-preview.png",
                "mime_type": "image/png",
                "size_bytes": len(b"not-decoded-in-search"),
            }]
            read = client.post(
                f"{messages_path}/read",
                headers=bob_headers,
                json={"message_id": image_message.json()["id"]},
            )
            assert read.status_code == 200
            assert read.json()["unread_count"] == 0
            chats = client.get("/api/chats", headers=bob_headers).json()
            assert next(chat for chat in chats if chat["id"] == room_id)["unread_count"] == 0
            assert client.post(
                "/auth/chat-preferences", headers=bob_headers,
                json={"auto_accept_invites": True},
            ).status_code == 405
            assert client.put(
                "/auth/chat-preferences", headers=bob_headers,
                json={"auto_accept_invites": True},
            ).json()["auto_accept_invites"] is True
            assert client.get(
                "/auth/chat-preferences", headers=bob_headers
            ).json()["allow_mentions"] is True
            assert client.get(
                "/auth/chat-preferences", headers=bob_headers
            ).json()["sticker_pack_urls"] is None
            mention_preference = client.put(
                "/auth/chat-preferences",
                headers=bob_headers,
                json={"allow_mentions": False},
            )
            assert mention_preference.status_code == 200
            assert mention_preference.json()["allow_mentions"] is False
            sticker_pack_urls = [
                "https://t.me/addstickers/sample_pack",
                "https://t.me/addstickers/another_pack",
            ]
            saved_sticker_packs = client.put(
                "/auth/chat-preferences",
                headers=bob_headers,
                json={"sticker_pack_urls": sticker_pack_urls},
            )
            assert saved_sticker_packs.status_code == 200
            assert saved_sticker_packs.json()["sticker_pack_urls"] == (
                sticker_pack_urls
            )
            assert client.get(
                "/auth/chat-preferences", headers=bob_headers
            ).json()["sticker_pack_urls"] == sticker_pack_urls
            assert client.get(
                "/auth/chat-preferences", headers=alice_headers
            ).json()["sticker_pack_urls"] is None
            assert client.put(
                "/auth/chat-preferences",
                headers=bob_headers,
                json={"sticker_pack_urls": ["https://example.org/stickers"]},
            ).status_code == 422
            assert client.get(
                "/api/users/mentionable?q=bob", headers=alice_headers
            ).json() == []
            assert client.put(
                "/auth/chat-preferences",
                headers=bob_headers,
                json={"auto_accept_invites": True},
            ).json()["allow_mentions"] is False
            second_room = client.post(
                "/api/chats", headers=alice_headers,
                json={"name": "Auto-accept chat"},
            ).json()
            auto_invite = client.post(
                f"/api/chats/{second_room['id']}/members/{bob['id']}",
                headers=alice_headers,
            )
            assert auto_invite.json()["status"] == "joined"
            declined_room = client.post(
                "/api/chats", headers=alice_headers,
                json={"name": "Declined chat"},
            ).json()
            assert client.post(
                f"/api/chats/{declined_room['id']}/members/{eve['id']}",
                headers=alice_headers,
            ).json()["status"] == "invited"
            assert client.post(
                f"/api/chat-invitations/{declined_room['id']}/decline",
                headers=eve_headers,
            ).status_code == 200
            assert client.post(
                f"/api/chats/{room_id}/leave", headers=bob_headers
            ).status_code == 200
            assert client.get(
                messages_path, headers=bob_headers
            ).status_code == 404
            assert client.delete(
                f"/api/chats/{room_id}/members/{alice['id']}",
                headers=alice_headers,
            ).status_code == 403


def test_chat_message_history_honors_requested_page_size():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        auth.create_user(
            "alice",
            "alice-password-123",
            permissions=default_user_permissions(),
        )
        auth.close()

        with TestClient(create_app(auth_path, lab_path)) as client:
            login = client.post(
                "/auth/login",
                json={
                    "username": "alice",
                    "password": "alice-password-123",
                },
            ).json()
            headers = {
                "Authorization": f"Bearer {login['access_token']}"
            }
            room = client.post(
                "/api/chats",
                headers=headers,
                json={"name": "Batch test"},
            ).json()
            messages_path = f"/api/chats/{room['id']}/messages"
            sent = [
                client.post(
                    messages_path,
                    headers=headers,
                    json={"content": f"Message {index}"},
                ).json()
                for index in range(12)
            ]

            latest = client.get(
                f"{messages_path}?after_id=0&limit=5",
                headers=headers,
            ).json()
            assert [message["id"] for message in latest] == [
                message["id"] for message in sent[-5:]
            ]

            boundary_id = sent[-1]["id"]
            assert client.post(
                f"{messages_path}/read",
                headers=headers,
                json={"message_id": boundary_id},
            ).status_code == 200
            unread = [
                client.post(
                    messages_path,
                    headers=headers,
                    json={"content": f"Unread {index}"},
                ).json()
                for index in range(8)
            ]
            unread_history = client.get(
                f"{messages_path}?after_id=0&limit=5",
                headers=headers,
            ).json()
            assert len(unread_history) == 5
            assert unread_history[0]["id"] == boundary_id
            assert [message["id"] for message in unread_history[1:]] == [
                message["id"] for message in unread[:4]
            ]
            recent = client.get(
                f"{messages_path}?after_id={boundary_id}"
                f"&before_id={unread[3]['id']}&limit=3",
                headers=headers,
            ).json()
            assert [message["id"] for message in recent] == [
                message["id"] for message in unread[:3]
            ]


def test_chat_mute_suppresses_unread_count_and_exposes_read_boundary():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        manager = auth.create_user("manager", "manager-password-123", "manager")
        reader = auth.create_user(
            "reader",
            "reader-password-123",
            permissions=default_user_permissions(),
        )
        auth.close()

        with TestClient(create_app(auth_path, lab_path)) as client:
            manager_login = client.post(
                "/auth/login",
                json={"username": "manager", "password": "manager-password-123"},
            ).json()
            reader_login = client.post(
                "/auth/login",
                json={"username": "reader", "password": "reader-password-123"},
            ).json()
            manager_headers = {
                "Authorization": f"Bearer {manager_login['access_token']}"
            }
            reader_headers = {
                "Authorization": f"Bearer {reader_login['access_token']}"
            }
            room = client.post(
                "/api/chats",
                headers=manager_headers,
                json={"name": "Muted chat"},
            ).json()
            room_id = room["id"]
            assert client.post(
                f"/api/chats/{room_id}/members/{reader['id']}",
                headers=manager_headers,
            ).status_code == 200
            assert client.post(
                f"/api/chat-invitations/{room_id}/accept",
                headers=reader_headers,
            ).status_code == 200

            first = client.post(
                f"/api/chats/{room_id}/messages",
                headers=manager_headers,
                json={"content": "Unread boundary test"},
            ).json()
            room_info = next(
                row for row in client.get(
                    "/api/chats", headers=reader_headers
                ).json() if row["id"] == room_id
            )
            assert room_info["unread_count"] == 1
            assert room_info["last_read_message_id"] == 0
            history = client.get(
                f"/api/chats/{room_id}/messages?after_id=0",
                headers=reader_headers,
            ).json()
            assert history[0]["unread_start"] is True
            room_info = next(
                row for row in client.get(
                    "/api/chats", headers=reader_headers
                ).json() if row["id"] == room_id
            )
            assert room_info["unread_count"] == 1
            assert room_info["last_read_message_id"] == 0
            read = client.post(
                f"/api/chats/{room_id}/messages/read",
                headers=reader_headers,
                json={"message_id": first["id"]},
            )
            assert read.json() == {
                "last_read_message_id": first["id"],
                "unread_count": 0,
                "mention_count": 0,
            }

            second = client.post(
                f"/api/chats/{room_id}/messages",
                headers=manager_headers,
                json={"content": "Muted message"},
            ).json()
            mute = client.post(
                f"/api/chats/{room_id}/mute",
                headers=reader_headers,
                json={"duration": "1h"},
            )
            assert mute.status_code == 200
            assert mute.json()["muted"] is True
            assert mute.json()["muted_until"] is not None
            muted_room = next(
                row for row in client.get(
                    "/api/chats", headers=reader_headers
                ).json() if row["id"] == room_id
            )
            assert muted_room["muted"] is True
            assert muted_room["unread_count"] == 0

            unmute = client.post(
                f"/api/chats/{room_id}/mute",
                headers=reader_headers,
                json={"duration": "unmute"},
            )
            assert unmute.json() == {"muted": False, "muted_until": None}
            unmuted_room = next(
                row for row in client.get(
                    "/api/chats", headers=reader_headers
                ).json() if row["id"] == room_id
            )
            assert unmuted_room["unread_count"] == 1
            recent = client.get(
                f"/api/chats/{room_id}/messages?after_id={first['id']}",
                headers=reader_headers,
            ).json()
            assert recent[0]["id"] == second["id"]
            assert recent[0]["unread_start"] is True
            reopened = client.get(
                f"/api/chats/{room_id}/messages?after_id=0",
                headers=reader_headers,
            ).json()
            assert [message["id"] for message in reopened] == [
                first["id"], second["id"]
            ]
            assert reopened[1]["unread_start"] is True

            archived = client.put(
                f"/api/chats/{room_id}/archive",
                headers=reader_headers,
                json={"archived": True},
            )
            assert archived.status_code == 200
            assert archived.json() == {"archived": True}
            assert all(
                row["id"] != room_id
                for row in client.get(
                    "/api/chats", headers=reader_headers
                ).json()
            )
            archived_room = next(
                row for row in client.get(
                    "/api/chats?archived=true", headers=reader_headers
                ).json() if row["id"] == room_id
            )
            assert archived_room["archived"] is True
            assert archived_room["archived_at"]
            assert archived_room["unread_count"] == 0
            assert archived_room["mention_count"] == 0
            assert any(
                row["id"] == room_id
                for row in client.get(
                    "/api/chats", headers=manager_headers
                ).json()
            )

            unarchived = client.put(
                f"/api/chats/{room_id}/archive",
                headers=reader_headers,
                json={"archived": False},
            )
            assert unarchived.status_code == 200
            assert unarchived.json() == {"archived": False}
            unarchived_room = next(
                row for row in client.get(
                    "/api/chats", headers=reader_headers
                ).json() if row["id"] == room_id
            )
            assert unarchived_room["archived"] is False
            assert unarchived_room["unread_count"] == 1


def test_chat_mentions_increment_and_clear_unread_mention_count():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        auth.create_user("manager", "manager-password-123", "manager")
        alice = auth.create_user(
            "alice", "alice-password-123",
            permissions=default_user_permissions(),
        )
        bob = auth.create_user(
            "bob", "bob-password-123",
            permissions=default_user_permissions(),
        )
        eve = auth.create_user(
            "eve", "eve-password-123",
            permissions=default_user_permissions(),
        )
        auth.close()

        with TestClient(create_app(auth_path, lab_path)) as client:
            def login(username: str) -> dict[str, str]:
                result = client.post(
                    "/auth/login",
                    json={"username": username, "password": f"{username}-password-123"},
                )
                assert result.status_code == 200
                return {"Authorization": f"Bearer {result.json()['access_token']}"}

            alice_headers = login("alice")
            bob_headers = login("bob")
            room = client.post(
                "/api/chats",
                headers=alice_headers,
                json={"name": "Mentions"},
            ).json()
            room_id = room["id"]
            assert client.post(
                f"/api/chats/{room_id}/members/{bob['id']}",
                headers=alice_headers,
            ).status_code == 200
            assert client.post(
                f"/api/chat-invitations/{room_id}/accept",
                headers=bob_headers,
            ).status_code == 200

            sent = client.post(
                f"/api/chats/{room_id}/messages",
                headers=alice_headers,
                json={
                    "content": "Hi @bob",
                    "mention_ids": [bob["id"]],
                },
            )
            assert sent.status_code == 201
            mentions_path = f"/api/chats/{room_id}/messages"
            message = client.get(
                mentions_path + "?after_id=0",
                headers=bob_headers,
            ).json()[0]
            assert message["mentions"] == [bob["id"]]
            assert message["unread_mention"] is True
            bob_room = next(
                item for item in client.get(
                    "/api/chats", headers=bob_headers
                ).json() if item["id"] == room_id
            )
            assert bob_room["mention_count"] == 1

            invalid = client.post(
                f"/api/chats/{room_id}/messages",
                headers=alice_headers,
                json={
                    "content": "Hi @eve",
                    "mention_ids": [eve["id"]],
                },
            )
            assert invalid.status_code == 422

            read = client.post(
                f"{mentions_path}/read",
                headers=bob_headers,
                json={"message_id": sent.json()["id"]},
            )
            assert read.json()["mention_count"] == 0
            assert client.get(
                mentions_path + "?after_id=0",
                headers=bob_headers,
            ).json()[0]["unread_mention"] is False

            all_sent = client.post(
                mentions_path,
                headers=alice_headers,
                json={"content": "Hello @all", "mention_ids": ["*"]},
            )
            assert all_sent.status_code == 201
            bob_room = next(
                item for item in client.get(
                    "/api/chats", headers=bob_headers
                ).json() if item["id"] == room_id
            )
            assert bob_room["mention_count"] == 1


def test_chat_invitations_expose_rules_expiry_and_are_idempotent():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        manager_account = auth.create_user(
            "manager", "manager-password-123", "manager"
        )
        owner = auth.create_user(
            "owner", "owner-password-123",
            permissions=default_user_permissions(),
        )
        invited = auth.create_user(
            "invited", "invited-password-123",
            permissions=default_user_permissions(),
        )
        declined = auth.create_user(
            "declined", "declined-password-123",
            permissions=default_user_permissions(),
        )
        auth.close()

        with TestClient(create_app(auth_path, lab_path)) as client:
            def headers_for(username: str, password: str) -> dict[str, str]:
                result = client.post(
                    "/auth/login",
                    json={"username": username, "password": password},
                )
                assert result.status_code == 200
                return {"Authorization": f"Bearer {result.json()['access_token']}"}

            manager = headers_for("manager", "manager-password-123")
            owner_headers = headers_for("owner", "owner-password-123")
            invited_headers = headers_for("invited", "invited-password-123")
            declined_headers = headers_for("declined", "declined-password-123")
            default_ruleset = client.post(
                "/manager/chat-permission-templates",
                headers=manager,
                json={"name": "Default participant"},
            )
            assert default_ruleset.status_code == 201
            assert default_ruleset.json()["permissions"]["can_send"] is True
            ruleset = client.post(
                "/manager/chat-permission-templates",
                headers=manager,
                json={
                    "name": "Chat host",
                    "can_send": True,
                    "can_invite": True,
                    "can_manage_members": False,
                },
            )
            assert ruleset.status_code == 201
            room = client.post(
                "/api/chats",
                headers=owner_headers,
                json={"name": "Rules and expiry"},
            ).json()
            room_id = room["id"]
            eligible = client.get(
                "/api/chats/users", headers=owner_headers
            ).json()
            assert manager_account["id"] in {
                row["id"] for row in eligible
            }
            assert owner["id"] not in {row["id"] for row in eligible}
            custom_rule_set = client.post(
                "/api/chat-permission-templates",
                headers=owner_headers,
                json={
                    "name": "Owner custom",
                    "can_send": False,
                    "can_invite": True,
                    "can_manage_members": False,
                },
            )
            assert custom_rule_set.status_code == 201
            assert custom_rule_set.json()["permissions"] == {
                "can_send": False,
                "can_attach_files": False,
                "can_send_voice_messages": False,
                "can_invite": True,
                "can_manage_members": False,
                "can_link": False,
            }
            assert custom_rule_set.json()["id"] in {
                row["id"] for row in client.get(
                    "/api/chat-permission-templates",
                    headers=owner_headers,
                ).json()
            }
            invite_path = f"/api/chats/{room_id}/members/{invited['id']}"
            first = client.post(
                invite_path,
                headers=owner_headers,
                json={
                    "permission_template_id": ruleset.json()["id"],
                    "can_send": True,
                    "can_invite": True,
                    "expires_in": "1d",
                },
            )
            assert first.status_code == 200
            assert first.json()["status"] == "invited"
            assert first.json()["expires_at"] is not None
            outgoing = client.get(
                "/api/chat-invitations/outgoing", headers=owner_headers
            )
            assert outgoing.status_code == 200
            assert [row["user_id"] for row in outgoing.json()] == [
                invited["id"]
            ]
            manager_invite = client.post(
                f"/api/chats/{room_id}/members/{manager_account['id']}",
                headers=owner_headers,
            )
            assert manager_invite.json()["status"] == "invited"
            cancelled = client.delete(
                f"/api/chat-invitations/{room_id}/{manager_account['id']}",
                headers=owner_headers,
            )
            assert cancelled.status_code == 200
            assert cancelled.json() == {"status": "cancelled"}
            assert client.delete(
                f"/api/chat-invitations/{room_id}/{manager_account['id']}",
                headers=owner_headers,
            ).status_code == 404
            listed = client.get(
                f"/api/chats/{room_id}/invitations",
                headers=owner_headers,
            ).json()
            assert listed == [{
                "user_id": invited["id"],
                "username": "invited",
                "created_at": listed[0]["created_at"],
                "expires_at": first.json()["expires_at"],
                "permission_template_id": ruleset.json()["id"],
                "rule_set_name": "Chat host",
            }]
            duplicate = client.post(
                invite_path,
                headers=owner_headers,
                json={"expires_in": "never"},
            )
            assert duplicate.json() == {
                "status": "already_invited",
                "expires_at": first.json()["expires_at"],
            }
            incoming = client.get(
                "/api/chat-invitations", headers=invited_headers
            ).json()[0]
            assert incoming["rule_set_name"] == "Chat host"
            assert incoming["expires_at"] == first.json()["expires_at"]

            accept_path = f"/api/chat-invitations/{room_id}/accept"
            assert client.post(accept_path, headers=invited_headers).json() == {
                "status": "accepted"
            }
            assert client.get(
                "/api/chat-invitations/outgoing", headers=owner_headers
            ).json() == []
            assert client.post(accept_path, headers=invited_headers).json() == {
                "status": "already_member"
            }

            decline_invite = client.post(
                f"/api/chats/{room_id}/members/{declined['id']}",
                headers=owner_headers,
            )
            assert decline_invite.json()["status"] == "invited"
            assert client.post(
                f"/api/chat-invitations/{room_id}/decline",
                headers=declined_headers,
            ).json() == {"status": "declined"}
            assert client.get(
                "/api/chat-invitations/outgoing", headers=owner_headers
            ).json() == []

            deletable_room = client.post(
                "/api/chats",
                headers=owner_headers,
                json={"name": "Chat with pending invitations"},
            ).json()
            deletable_room_id = deletable_room["id"]
            pending_invite = client.post(
                f"/api/chats/{deletable_room_id}/members/{declined['id']}",
                headers=owner_headers,
            )
            assert pending_invite.json()["status"] == "invited"
            assert any(
                invitation["room_id"] == deletable_room_id
                for invitation in client.get(
                    "/api/chat-invitations/outgoing",
                    headers=owner_headers,
                ).json()
            )
            assert any(
                invitation["room_id"] == deletable_room_id
                for invitation in client.get(
                    "/api/chat-invitations",
                    headers=declined_headers,
                ).json()
            )

            deleted = client.delete(
                f"/api/chats/{deletable_room_id}",
                headers=owner_headers,
            )
            assert deleted.status_code == 200
            assert not any(
                invitation["room_id"] == deletable_room_id
                for invitation in client.get(
                    "/api/chat-invitations/outgoing",
                    headers=owner_headers,
                ).json()
            )
            assert not any(
                invitation["room_id"] == deletable_room_id
                for invitation in client.get(
                    "/api/chat-invitations",
                    headers=declined_headers,
                ).json()
            )

def test_chat_invitation_rules_and_expiry_can_be_edited_before_accept():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        owner = auth.create_user(
            "owner", "owner-password-123",
            permissions=default_user_permissions(),
        )
        guest = auth.create_user(
            "guest", "guest-password-123",
            permissions=default_user_permissions(),
        )
        other = auth.create_user(
            "other", "other-password-123",
            permissions=default_user_permissions(),
        )
        auth.close()

        with TestClient(create_app(auth_path, lab_path)) as client:
            def headers_for(username: str, password: str) -> dict[str, str]:
                result = client.post(
                    "/auth/login",
                    json={"username": username, "password": password},
                )
                assert result.status_code == 200
                return {"Authorization": f"Bearer {result.json()['access_token']}"}

            owner_headers = headers_for("owner", "owner-password-123")
            guest_headers = headers_for("guest", "guest-password-123")
            other_headers = headers_for("other", "other-password-123")
            template_a = client.post(
                "/api/chat-permission-templates",
                headers=owner_headers,
                json={
                    "name": "Guest A",
                    "can_send": True,
                    "can_invite": False,
                    "can_manage_members": False,
                },
            ).json()
            template_b = client.post(
                "/api/chat-permission-templates",
                headers=owner_headers,
                json={
                    "name": "Guest B",
                    "can_send": True,
                    "can_invite": True,
                    "can_manage_members": False,
                },
            ).json()
            room_id = client.post(
                "/api/chats",
                headers=owner_headers,
                json={"name": "Editable invite"},
            ).json()["id"]
            invite_path = f"/api/chats/{room_id}/members/{guest['id']}"
            first = client.post(
                invite_path,
                headers=owner_headers,
                json={
                    "permission_template_id": template_a["id"],
                    "expires_in": "1h",
                },
            )
            assert first.json()["status"] == "invited"
            edit_path = f"/api/chat-invitations/{room_id}/{guest['id']}"
            edited = client.put(
                edit_path,
                headers=owner_headers,
                json={
                    "permission_template_id": template_b["id"],
                    "expires_in": "never",
                },
            )
            assert edited.status_code == 200
            assert edited.json()["status"] == "updated"
            assert edited.json()["expires_at"] is None
            outgoing = client.get(
                "/api/chat-invitations/outgoing", headers=owner_headers
            ).json()
            assert len(outgoing) == 1
            assert outgoing[0]["rule_set_name"] == "Guest B"
            assert outgoing[0]["permission_template_id"] == template_b["id"]
            assert outgoing[0]["expires_at"] is None
            assert client.post(
                f"/api/chat-invitations/{room_id}/accept",
                headers=guest_headers,
            ).json() == {"status": "accepted"}
            settings = client.get(
                f"/api/chats/{room_id}/settings", headers=guest_headers
            ).json()
            guest_member = next(
                member for member in settings["members"]
                if member["id"] == guest["id"]
            )
            assert guest_member["can_invite"] is True
            assert guest_member["permission_template_id"] == template_b["id"]
            other_invite_path = f"/api/chats/{room_id}/members/{other['id']}"
            guest_invite = client.post(
                other_invite_path,
                headers=guest_headers,
                json={
                    "permission_template_id": template_a["id"],
                    "expires_in": "1h",
                },
            )
            assert guest_invite.status_code == 200
            assert guest_invite.json()["status"] == "invited"
            owner_updated_other = client.put(
                f"/api/chat-invitations/{room_id}/{other['id']}",
                headers=owner_headers,
                json={
                    "permission_template_id": template_b["id"],
                    "expires_in": "never",
                },
            )
            assert owner_updated_other.status_code == 200
            assert client.get(
                "/api/chat-invitations/outgoing", headers=owner_headers
            ).json()[0]["user_id"] == other["id"]
            assert client.post(
                f"/api/chat-invitations/{room_id}/accept",
                headers=other_headers,
            ).json() == {"status": "accepted"}
            settings = client.get(
                f"/api/chats/{room_id}/settings", headers=other_headers
            ).json()
            other_member = next(
                member for member in settings["members"]
                if member["id"] == other["id"]
            )
            assert other_member["can_invite"] is True
            assert client.put(
                f"/api/chat-invitations/{room_id}/{other['id']}",
                headers=owner_headers,
                json={"expires_in": "never"},
            ).status_code == 404


def test_scheduled_chat_message_is_delivered_by_server_worker():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        auth.create_user(
            "scheduler",
            "scheduler-password-123",
            permissions=default_user_permissions(),
        )
        auth.create_user(
            "other-scheduler",
            "other-scheduler-password-123",
            permissions=default_user_permissions(),
        )
        auth.close()

        with TestClient(create_app(auth_path, lab_path)) as client:
            login = client.post(
                "/auth/login",
                json={
                    "username": "scheduler",
                    "password": "scheduler-password-123",
                },
            )
            headers = {
                "Authorization": f"Bearer {login.json()['access_token']}"
            }
            room = client.post(
                "/api/chats", headers=headers, json={"name": "Scheduled"}
            ).json()
            scheduled = client.post(
                f"/api/chats/{room['id']}/scheduled-messages",
                headers=headers,
                json={
                    "content": "Deliver this later",
                    "scheduled_at": (
                        AuthStore.now() + timedelta(minutes=1)
                    ).isoformat(),
                },
            )
            assert scheduled.status_code == 202
            assert scheduled.json()["status"] == "scheduled"
            second_scheduled = client.post(
                f"/api/chats/{room['id']}/scheduled-messages",
                headers=headers,
                json={
                    "content": "Cancel this later",
                    "scheduled_at": (
                        AuthStore.now() + timedelta(minutes=2)
                    ).isoformat(),
                },
            )
            assert second_scheduled.status_code == 202
            listing = client.get("/api/scheduled-messages", headers=headers)
            assert listing.status_code == 200
            assert {
                item["id"] for item in listing.json()
            } == {scheduled.json()["id"], second_scheduled.json()["id"]}

            other_login = client.post(
                "/auth/login",
                json={
                    "username": "other-scheduler",
                    "password": "other-scheduler-password-123",
                },
            )
            other_headers = {
                "Authorization": f"Bearer {other_login.json()['access_token']}"
            }
            assert client.get(
                "/api/scheduled-messages", headers=other_headers
            ).json() == []
            assert client.delete(
                f"/api/scheduled-messages/{scheduled.json()['id']}",
                headers=other_headers,
            ).status_code == 404
            assert client.delete(
                f"/api/scheduled-messages/{second_scheduled.json()['id']}",
                headers=headers,
            ).json() == {"status": "cancelled"}
            assert [
                item["id"]
                for item in client.get(
                    "/api/scheduled-messages", headers=headers
                ).json()
            ] == [scheduled.json()["id"]]

            auth = AuthStore(auth_path)
            auth.connection.execute(
                "UPDATE chat_scheduled_messages SET scheduled_at=? WHERE id=?",
                (
                    (AuthStore.now() - timedelta(seconds=1)).isoformat(),
                    scheduled.json()["id"],
                ),
            )
            auth.connection.commit()
            auth.close()

            assert deliver_due_scheduled_messages(auth_path) == 1
            messages = client.get(
                f"/api/chats/{room['id']}/messages", headers=headers
            ).json()
            assert [message["content"] for message in messages] == [
                "Deliver this later"
            ]


def test_server_files_are_uploaded_and_downloaded_with_record_permissions():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        auth.create_user("manager", "manager-password-123", "manager")
        auth.create_user("reader", "reader-password-123")
        auth.close()

        with TestClient(create_app(auth_path, lab_path)) as client:
            login = client.post(
                "/auth/login",
                json={"username": "manager", "password": "manager-password-123"},
            )
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
            reagent = client.post(
                "/api/lab/reagent", headers=headers, json={"name": "File reagent"}
            )
            reagent_id = reagent.json()["entity"]["id"]
            uploaded = client.post(
                f"/api/lab/reagent/{reagent_id}/files",
                headers=headers,
                params={"filename": "server-note.txt"},
                content=b"shared file contents",
            )
            assert uploaded.status_code == 201
            attachment_id = uploaded.json()["id"]
            downloaded = client.get(
                f"/api/lab/reagent/{reagent_id}/files/{attachment_id}",
                headers=headers,
            )
            assert downloaded.status_code == 200
            assert downloaded.content == b"shared file contents"
            assert client.delete(
                f"/api/lab/reagent/{reagent_id}/files/{attachment_id}",
                headers=headers,
            ).status_code == 200


def test_account_can_change_password_without_changing_username_or_losing_session():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        auth.create_user("scientist", "first-secure-password", "user")
        auth.close()

        with TestClient(create_app(auth_path, lab_path)) as client:
            login = client.post(
                "/auth/login",
                json={
                    "username": "scientist",
                    "password": "first-secure-password",
                },
            )
            token = login.json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}
            before = client.get("/auth/me", headers=headers).json()
            assert before["username"] == "scientist"

            wrong_current = client.patch(
                "/auth/password",
                headers=headers,
                json={
                    "current_password": "wrong-current-password",
                    "new_password": "second-secure-password",
                },
            )
            assert wrong_current.status_code == 422

            changed = client.patch(
                "/auth/password",
                headers=headers,
                json={
                    "current_password": "first-secure-password",
                    "new_password": "second-secure-password",
                },
            )
            assert changed.status_code == 200
            assert client.get("/auth/me", headers=headers).json()["username"] == "scientist"

            assert client.post(
                "/auth/logout", headers=headers
            ).status_code == 200
            assert client.post(
                "/auth/login",
                json={
                    "username": "scientist",
                    "password": "first-secure-password",
                },
            ).status_code == 401
            assert client.post(
                "/auth/login",
                json={
                    "username": "scientist",
                    "password": "second-secure-password",
                },
            ).status_code == 200


def test_manager_can_require_password_reset_without_access_to_passwords():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        auth.create_user("manager", "manager-password-123", "manager")
        target = auth.create_user("scientist", "old-password-123")
        auth.close()

        with TestClient(create_app(auth_path, lab_path)) as client:
            manager_login = client.post(
                "/auth/login",
                json={"username": "manager", "password": "manager-password-123"},
            )
            manager_headers = {
                "Authorization": f"Bearer {manager_login.json()['access_token']}"
            }
            user_login = client.post(
                "/auth/login",
                json={"username": "scientist", "password": "old-password-123"},
            )
            user_headers = {
                "Authorization": f"Bearer {user_login.json()['access_token']}"
            }

            required = client.post(
                f"/manager/users/{target['id']}/require-password-reset",
                headers=manager_headers,
            )
            assert required.status_code == 200
            users = client.get("/manager/users", headers=manager_headers).json()
            target_user = next(user for user in users if user["id"] == target["id"])
            assert target_user["must_change_password"] is True
            assert "password_hash" not in target_user
            assert "password" not in target_user
            assert client.get("/auth/me", headers=user_headers).status_code == 401

            required_login = client.post(
                "/auth/login",
                json={"username": "scientist", "password": "old-password-123"},
            )
            assert required_login.status_code == 428
            assert "password reset required" in required_login.json()["detail"].lower()

            wrong_password = client.post(
                "/auth/complete-required-password-reset",
                json={
                    "username": "scientist",
                    "current_password": "wrong-password",
                    "new_password": "new-password-123",
                },
            )
            assert wrong_password.status_code == 401
            completed = client.post(
                "/auth/complete-required-password-reset",
                json={
                    "username": "scientist",
                    "current_password": "old-password-123",
                    "new_password": "new-password-123",
                },
            )
            assert completed.status_code == 200
            assert client.post(
                "/auth/login",
                json={"username": "scientist", "password": "old-password-123"},
            ).status_code == 401
            new_login = client.post(
                "/auth/login",
                json={"username": "scientist", "password": "new-password-123"},
            )
            assert new_login.status_code == 200
            assert new_login.json()["user"]["must_change_password"] is False
            assert any(
                row["action"] == "user_password_reset_required"
                for row in client.get(
                    "/manager/audit", headers=manager_headers
                ).json()
            )


def test_complex_password_setting_applies_to_new_and_changed_passwords():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        auth.create_user("manager", "manager-password-123", "manager")
        auth.close()

        with TestClient(create_app(auth_path, lab_path)) as client:
            login = client.post(
                "/auth/login",
                json={"username": "manager", "password": "manager-password-123"},
            )
            headers = {
                "Authorization": f"Bearer {login.json()['access_token']}"
            }
            saved = client.put(
                "/manager/settings",
                headers=headers,
                json={"require_complex_passwords": True},
            )
            assert saved.status_code == 200
            assert saved.json()["require_complex_passwords"] is True

            assert client.post("/auth/logout", headers=headers).status_code == 200
            old_password_login = client.post(
                "/auth/login",
                json={"username": "manager", "password": "manager-password-123"},
            )
            assert old_password_login.status_code == 428
            reset = client.post(
                "/auth/complete-required-password-reset",
                json={
                    "username": "manager",
                    "current_password": "manager-password-123",
                    "new_password": "StrongPassword123!",
                },
            )
            assert reset.status_code == 200
            login = client.post(
                "/auth/login",
                json={"username": "manager", "password": "StrongPassword123!"},
            )
            assert login.status_code == 200
            headers = {
                "Authorization": f"Bearer {login.json()['access_token']}"
            }

            weak_user = client.post(
                "/manager/users",
                headers=headers,
                json={"username": "weakuser", "password": "simplepassword"},
            )
            assert weak_user.status_code == 422
            assert "lowercase" in weak_user.json()["detail"].lower()
            strong_user = client.post(
                "/manager/users",
                headers=headers,
                json={"username": "stronguser", "password": "StrongPassword123!"},
            )
            assert strong_user.status_code == 201

            weak_change = client.patch(
                "/auth/password",
                headers=headers,
                json={
                    "current_password": "StrongPassword123!",
                    "new_password": "simplepassword",
                },
            )
            assert weak_change.status_code == 422
            strong_change = client.patch(
                "/auth/password",
                headers=headers,
                json={
                    "current_password": "StrongPassword123!",
                    "new_password": "AnotherStrong123!",
                },
            )
            assert strong_change.status_code == 200

            assert client.put(
                "/manager/settings",
                headers=headers,
                json={"require_complex_passwords": False},
            ).status_code == 200
            short_demo_password = client.post(
                "/manager/users",
                headers=headers,
                json={"username": "demouser", "password": "1111"},
            )
            assert short_demo_password.status_code == 201


def test_invalid_telegram_bot_token_has_actionable_connection_error(
    tmp_path, monkeypatch,
):
    auth_path = tmp_path / "auth.sqlite3"
    lab_path = tmp_path / "lab.sqlite3"
    auth = AuthStore(auth_path)
    auth.create_user("manager", "manager-password-123", "manager")
    auth.close()

    def rejected_urlopen(request, timeout=30):
        raise server_module.urllib.error.HTTPError(
            request.full_url, 404, "Not Found", None, None
        )

    monkeypatch.setattr(
        server_module.urllib.request, "urlopen", rejected_urlopen
    )
    with TestClient(create_app(auth_path, lab_path)) as client:
        login = client.post(
            "/auth/login",
            json={"username": "manager", "password": "manager-password-123"},
        )
        headers = {
            "Authorization": f"Bearer {login.json()['access_token']}"
        }
        response = client.post(
            "/manager/settings/telegram/connect",
            headers=headers,
            json={"token": "12345:invalid-secret"},
        )
        assert response.status_code == 502
        assert (
            "Telegram rejected the bot token"
            in response.json()["detail"]
        )
        assert "12345:invalid-secret" not in response.text
        settings = client.get("/manager/settings", headers=headers)
        assert settings.json().get(
            "telegram_bot_token_configured", False
        ) is False


def test_telegram_sticker_proxy_masks_token_and_serves_full_pack(
    tmp_path, monkeypatch,
):
    auth_path = tmp_path / "auth.sqlite3"
    lab_path = tmp_path / "lab.sqlite3"
    auth = AuthStore(auth_path)
    auth.create_user("manager", "manager-password-123", "manager")
    auth.close()

    class FakeResponse:
        def __init__(self, content, content_type="application/json"):
            self.content = content
            self.headers = Message()
            self.headers["Content-Type"] = content_type

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self):
            return self.content

    sticker_set = {
        "ok": True,
        "result": {
            "title": "Sample pack",
            "stickers": [
                {
                    "file_id": f"file_{index}",
                    "emoji": "🙂",
                    "is_animated": False,
                    "is_video": False,
                }
                for index in range(25)
            ],
        },
    }

    def fake_urlopen(request, timeout=30):
        url = request.full_url
        assert timeout == 30
        if "/getMe" in url:
            assert "/bot12345:secret-token/getMe" in url
            return FakeResponse(json.dumps({
                "ok": True,
                "result": {"username": "lab_sticker_bot"},
            }).encode())
        if "/getStickerSet?" in url:
            return FakeResponse(json.dumps(sticker_set).encode())
        if "/getFile?" in url:
            return FakeResponse(
                json.dumps({
                    "ok": True,
                    "result": {"file_path": "stickers/sample.webp"},
                }).encode()
            )
        if "/file/bot" in url:
            return FakeResponse(b"webp sticker bytes", "image/webp")
        raise AssertionError(f"Unexpected Telegram URL: {url}")

    monkeypatch.setattr(server_module.urllib.request, "urlopen", fake_urlopen)
    with TestClient(create_app(auth_path, lab_path)) as client:
        assert client.get("/api/sticker-packs/sample_pack").status_code == 401
        login = client.post(
            "/auth/login",
            json={"username": "manager", "password": "manager-password-123"},
        )
        headers = {
            "Authorization": f"Bearer {login.json()['access_token']}"
        }
        bot_test = client.post(
            "/manager/settings/telegram/test",
            headers=headers,
            json={"token": "12345:secret-token"},
        )
        assert bot_test.status_code == 200
        assert bot_test.json() == {
            "connected": True,
            "username": "lab_sticker_bot",
        }
        assert "secret-token" not in bot_test.text
        connected = client.post(
            "/manager/settings/telegram/connect",
            headers=headers,
            json={"telegram_bot_token": "12345:secret-token"},
        )
        assert connected.status_code == 400
        connected = client.post(
            "/manager/settings/telegram/connect",
            headers=headers,
            json={"token": "12345:secret-token"},
        )
        assert connected.status_code == 200
        assert connected.json() == {
            "connected": True,
            "username": "lab_sticker_bot",
            "configured": True,
        }
        assert "secret-token" not in connected.text
        saved = client.get("/manager/settings", headers=headers)
        assert saved.status_code == 200
        assert saved.json()["telegram_bot_token"] == ""
        assert saved.json()["telegram_bot_token_configured"] is True
        assert saved.json()["telegram_bot_username"] == "lab_sticker_bot"
        assert "secret-token" not in saved.text
        audit = client.get("/manager/audit", headers=headers)
        assert audit.status_code == 200
        assert "secret-token" not in audit.text

        pack = client.get(
            "/api/sticker-packs/sample_pack", headers=headers
        )
        assert pack.status_code == 200
        assert pack.json()["title"] == "Sample pack"
        assert len(pack.json()["stickers"]) == 25
        assert len(pack.json()["images"]) == 25
        sticker_file = client.get(
            "/api/sticker-packs/sample_pack/files/file_0",
            headers=headers,
        )
        assert sticker_file.status_code == 200
        assert sticker_file.headers["content-type"] == "image/webp"
        assert sticker_file.content == b"webp sticker bytes"


def test_telegram_direct_sticker_fetch_surfaces_missing_file(
    monkeypatch,
):
    class FakeResponse:
        def __init__(self, content):
            self.content = content

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self):
            return self.content

    responses = iter([
        {"ok": True, "result": {
            "title": "Sample pack",
            "stickers": [{"file_id": "file_0", "emoji": "🙂"}],
        }},
        {"ok": False, "description": "Sticker file is unavailable."},
    ])

    def fake_urlopen(_request, timeout=30):
        assert timeout == 30
        return FakeResponse(json.dumps(next(responses)).encode())

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "12345:secret-token")
    monkeypatch.setattr(online_media.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(ValueError, match="Sticker file is unavailable"):
        online_media.fetch_sticker_pack("sample_pack")


def test_manager_cannot_change_own_role_or_disable_own_account():
    with tempfile.TemporaryDirectory() as directory:
        store = AuthStore(os.path.join(directory, "auth.sqlite3"))
        manager = store.create_user("manager", "correct-horse-battery", "manager")
        with pytest.raises(ValueError, match="server manager"):
            store.update_user(
                manager["id"], role="user", actor_id=manager["id"]
            )
        with pytest.raises(ValueError, match="server manager"):
            store.update_user(
                manager["id"], active=False, actor_id=manager["id"]
            )
        store.close()


def test_hosted_mixture_api_tracks_edits_and_dependency_confirmation():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        auth.create_user("manager", "correct-horse-battery", "manager")
        auth.close()
        with TestClient(create_app(auth_path, lab_path)) as client:
            login = client.post(
                "/auth/login",
                json={"username": "manager", "password": "correct-horse-battery"},
            )
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

            first = client.post(
                "/api/lab/reagent", headers=headers,
                json={"name": "Water", "formula": "H2O"},
            ).json()["entity"]
            second = client.post(
                "/api/lab/reagent", headers=headers,
                json={"name": "Salt", "formula": "NaCl"},
            ).json()["entity"]
            mixture = client.post(
                "/api/lab/mixture", headers=headers,
                json={
                    "name": "Buffer",
                    "components": [
                        {"component_type": "reagent", "component_id": first["id"], "quantity": 90, "unit": "mL"},
                        {"component_type": "reagent", "component_id": second["id"], "quantity": 10, "unit": "g"},
                        {"component_type": "note", "step_notes": "Mix gently."},
                    ],
                },
            )
            assert mixture.status_code == 201
            mixture_id = mixture.json()["entity"]["id"]
            steps = mixture.json()["components"]
            assert steps[-1]["component"]["component_type"] == "note"
            assert steps[-1]["component"]["component_id"] is None
            assert steps[-1]["snapshot"] is None

            protocol = client.post(
                "/api/lab/protocol", headers=headers,
                json={
                    "name": "Prepare buffer",
                    "description": "Combine the stock components.",
                    "protocol_format": "steps",
                    "steps": [{"instructions": "Combine components"}],
                    "references": [{"entity_type": "mixture", "entity_id": mixture_id}],
                },
            )
            assert protocol.status_code == 201
            protocol_id = protocol.json()["entity"]["id"]

            inventory = client.post(
                "/api/lab/inventory", headers=headers,
                json={
                    "name": "Buffer lot",
                    "quantity": 100,
                    "unit": "mL",
                    "entity_type": "mixture",
                    "entity_id": mixture_id,
                },
            )
            assert inventory.status_code == 201
            journal = client.post(
                "/api/lab/journal", headers=headers,
                json={
                    "title": "Buffer preparation",
                    "entry_type": "Protocol execution",
                    "protocol_id": protocol_id,
                    "mixture_id": mixture_id,
                },
            )
            assert journal.status_code == 201

            blocked = client.delete(
                f"/api/lab/mixture/{mixture_id}", headers=headers
            )
            assert blocked.status_code == 409
            assert blocked.json()["detail"]["dependencies"]
            trashed = client.delete(
                f"/api/lab/mixture/{mixture_id}?confirm_dependencies=true",
                headers=headers,
            )
            assert trashed.status_code == 200
            assert trashed.json()["status"] == "trashed"
            unavailable = client.get(
                f"/api/lab/mixture/{mixture_id}", headers=headers
            )
            assert unavailable.status_code == 404
            assert unavailable.json()["detail"] == "Record is unavailable."

            connection = sqlite3.connect(lab_path)
            try:
                actor_ids = {
                    row[0] for row in connection.execute(
                        "SELECT DISTINCT actor_id FROM audit_log"
                    )
                }
            finally:
                connection.close()
            assert actor_ids == {login.json()["user"]["id"]}


def test_trash_api_restores_items_and_empty_trash_permanently_deletes():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        auth.create_user("manager", "manager-password-123", "manager")
        auth.close()
        with TestClient(create_app(auth_path, lab_path)) as client:
            login = client.post(
                "/auth/login",
                json={"username": "manager", "password": "manager-password-123"},
            )
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

            settings = client.get("/manager/settings", headers=headers).json()
            assert settings.get("trash_retention_days", 30) == 30
            assert client.put(
                "/manager/settings", headers=headers,
                json={"trash_retention_days": 14},
            ).status_code == 200
            assert client.put(
                "/manager/settings", headers=headers,
                json={"trash_retention_days": 0},
            ).status_code == 422

            created = client.post(
                "/api/lab/reagent", headers=headers,
                json={"name": "Archived separately"},
            )
            archived_id = created.json()["entity"]["id"]
            archived = client.post(
                f"/api/lab/reagent/{archived_id}/archive",
                headers=headers,
            )
            assert archived.status_code == 200
            assert archived.json()["status"] == "archived"
            assert [
                row["name"]
                for row in client.get(
                    "/manager/archived", headers=headers
                ).json()
            ] == ["Archived separately"]
            assert client.get("/manager/trash", headers=headers).json() == []
            assert client.post(
                f"/manager/archived/reagent/{archived_id}/restore",
                headers=headers,
            ).status_code == 200
            created = client.post(
                "/api/lab/reagent", headers=headers,
                json={"name": "Moved from archive to Trash"},
            )
            moved_id = created.json()["entity"]["id"]
            assert client.post(
                f"/api/lab/reagent/{moved_id}/archive",
                headers=headers,
            ).status_code == 200
            moved = client.post(
                f"/manager/archived/reagent/{moved_id}/trash",
                headers=headers,
            )
            assert moved.status_code == 200
            assert moved.json() == {"status": "trashed"}
            assert client.get("/manager/archived", headers=headers).json() == []
            trash = client.get("/manager/trash", headers=headers).json()
            assert [row["name"] for row in trash] == [
                "Moved from archive to Trash"
            ]
            assert client.post(
                f"/manager/trash/reagent/{moved_id}/restore",
                headers=headers,
            ).status_code == 200
            assert client.get("/manager/trash", headers=headers).json() == []

            created = client.post(
                "/api/lab/reagent", headers=headers,
                json={"name": "Permanently deleted archive item"},
            )
            delete_archived_id = created.json()["entity"]["id"]
            assert client.post(
                f"/api/lab/reagent/{delete_archived_id}/archive",
                headers=headers,
            ).status_code == 200
            permanently_deleted = client.delete(
                f"/manager/archived/reagent/{delete_archived_id}",
                headers=headers,
            )
            assert permanently_deleted.status_code == 200
            assert permanently_deleted.json()["status"] == "deleted"
            assert client.get("/manager/archived", headers=headers).json() == []

            created = client.post(
                "/api/lab/reagent", headers=headers,
                json={"name": "Restorable reagent"},
            )
            reagent_id = created.json()["entity"]["id"]
            deleted = client.delete(
                f"/api/lab/reagent/{reagent_id}", headers=headers
            )
            assert deleted.status_code == 200
            assert deleted.json()["status"] == "trashed"
            assert client.get("/manager/archived", headers=headers).json() == []
            trash = client.get("/manager/trash", headers=headers).json()
            assert len(trash) == 1
            assert trash[0]["name"] == "Restorable reagent"
            assert client.post(
                f"/manager/trash/reagent/{reagent_id}/restore",
                headers=headers,
            ).status_code == 200
            assert client.get("/manager/trash", headers=headers).json() == []

            created = client.post(
                "/api/lab/reagent", headers=headers,
                json={"name": "Permanently deleted reagent"},
            )
            reagent_id = created.json()["entity"]["id"]
            assert client.delete(
                f"/api/lab/reagent/{reagent_id}", headers=headers
            ).status_code == 200
            emptied = client.post("/manager/trash/empty", headers=headers)
            assert emptied.status_code == 200
            assert emptied.json() == {"deleted": 1, "blocked": []}
            assert client.get(
                f"/api/lab/reagent/{reagent_id}", headers=headers
            ).status_code == 404


def test_chat_item_links_require_the_record_link_permission():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        permissions = default_user_permissions()
        permissions["reagent"]["link"] = False
        auth.create_user(
            "scientist",
            "scientist-password-123",
            permissions=permissions,
        )
        auth.close()
        with TestClient(create_app(auth_path, lab_path)) as client:
            login = client.post(
                "/auth/login",
                json={
                    "username": "scientist",
                    "password": "scientist-password-123",
                },
            )
            headers = {
                "Authorization": f"Bearer {login.json()['access_token']}"
            }
            reagent = client.post(
                "/api/lab/reagent",
                headers=headers,
                json={"name": "Unlinkable reagent"},
            )
            assert reagent.status_code == 201
            room = client.post(
                "/api/chats",
                headers=headers,
                json={"name": "Link permission test"},
            )
            assert room.status_code == 201
            response = client.post(
                f"/api/chats/{room.json()['id']}/messages",
                headers=headers,
                json={
                    "content": "Review this reagent.",
                    "entity_type": "reagent",
                    "entity_id": reagent.json()["entity"]["id"],
                },
            )
            assert response.status_code == 403


def test_public_chat_mentions_respect_cross_device_user_preference():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        chat_permissions = default_user_permissions()
        auth.create_user(
            "alice", "alice-password-123", permissions=chat_permissions
        )
        bob = auth.create_user(
            "bob", "bob-password-123", permissions=chat_permissions
        )
        auth.close()
        with TestClient(create_app(auth_path, lab_path)) as client:
            def headers_for(username: str, password: str) -> dict[str, str]:
                result = client.post(
                    "/auth/login",
                    json={"username": username, "password": password},
                )
                assert result.status_code == 200
                return {"Authorization": f"Bearer {result.json()['access_token']}"}

            alice_headers = headers_for("alice", "alice-password-123")
            bob_headers = headers_for("bob", "bob-password-123")
            mentionable = client.get(
                "/api/users/mentionable?q=bob", headers=alice_headers
            )
            assert mentionable.status_code == 200, mentionable.text
            assert [user["id"] for user in mentionable.json()] == [bob["id"]]
            message_path = "/api/chats/public/messages"
            sent = client.post(
                message_path,
                headers=alice_headers,
                json={
                    "content": "Hello @bob",
                    "mention_ids": [bob["id"]],
                },
            )
            assert sent.status_code == 201
            assert client.put(
                "/auth/chat-preferences",
                headers=bob_headers,
                json={"allow_mentions": False},
            ).status_code == 200
            blocked = client.post(
                message_path,
                headers=alice_headers,
                json={
                    "content": "Hello @bob",
                    "mention_ids": [bob["id"]],
                },
            )
            assert blocked.status_code == 422


def test_public_chat_allows_stickers_but_keeps_file_uploads_restricted(tmp_path):
    auth_path = tmp_path / "auth.sqlite3"
    lab_path = tmp_path / "lab.sqlite3"
    auth = AuthStore(auth_path)
    auth.create_user(
        "stickeruser",
        "sticker-user-password-123",
        permissions=default_user_permissions(),
    )
    auth.close()

    with TestClient(create_app(auth_path, lab_path)) as client:
        login = client.post(
            "/auth/login",
            json={
                "username": "stickeruser",
                "password": "sticker-user-password-123",
            },
        )
        assert login.status_code == 200
        headers = {
            "Authorization": f"Bearer {login.json()['access_token']}"
        }
        file_response = client.post(
            "/api/chats/public/files?filename=photo.png",
            headers=headers,
            content=b"\x89PNG\r\n\x1a\nimage",
        )
        assert file_response.status_code == 403

        sticker_response = client.post(
            "/api/chats/public/files?filename=sticker-sample.png",
            headers=headers,
            content=b"\x89PNG\r\n\x1a\nimage",
        )
        assert sticker_response.status_code == 201, sticker_response.text
        attachment_id = sticker_response.json()["id"]
        missing_metadata = client.post(
            "/api/chats/public/messages",
            headers=headers,
            json={"content": "", "attachment_ids": [attachment_id]},
        )
        assert missing_metadata.status_code == 422
        sent = client.post(
            "/api/chats/public/messages",
            headers=headers,
            json={
                "content": "",
                "attachment_ids": [attachment_id],
                "sticker_pack": "sample_pack",
                "sticker_emoji": "😢",
            },
        )
        assert sent.status_code == 201, sent.text
        history = client.get(
            "/api/chats/public/messages?after_id=0", headers=headers
        )
        assert history.status_code == 200
        sticker_attachment = history.json()[-1]["attachments"][0]
        assert sticker_attachment["attachment_kind"] == "sticker"

    auth = AuthStore(auth_path)
    try:
        attachment = auth.connection.execute(
            "SELECT a.attachment_kind, a.message_id, m.sticker_pack "
            "FROM chat_attachments a JOIN chat_messages m "
            "ON m.id=a.message_id WHERE a.id=?",
            (attachment_id,),
        ).fetchone()
        assert attachment["attachment_kind"] == "sticker"
        assert attachment["message_id"] is not None
        assert attachment["sticker_pack"] == "sample_pack"
    finally:
        auth.close()


def test_auth_store_migrates_chat_mention_preference():
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "auth.sqlite3")
        store = AuthStore(path)
        store.connection.execute(
            "ALTER TABLE chat_preferences DROP COLUMN allow_mentions"
        )
        store.connection.commit()
        store.close()
        migrated = AuthStore(path)
        columns = {
            row["name"]
            for row in migrated.connection.execute(
                "PRAGMA table_info(chat_preferences)"
            )
        }
        assert "allow_mentions" in columns
        migrated.close()


def test_builtin_rulesets_are_immutable_and_chat_file_permissions_are_separate():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        auth.create_user("manager", "manager-password-123", "manager")
        owner = auth.create_user(
            "owner", "owner-password-123",
            permissions=default_user_permissions(),
        )
        guest = auth.create_user(
            "guest", "guest-password-123",
            permissions=default_user_permissions(),
        )
        auth.close()

        with TestClient(create_app(auth_path, lab_path)) as client:
            def headers_for(username: str, password: str) -> dict[str, str]:
                result = client.post(
                    "/auth/login",
                    json={"username": username, "password": password},
                )
                assert result.status_code == 200
                return {"Authorization": f"Bearer {result.json()['access_token']}"}

            manager_headers = headers_for("manager", "manager-password-123")
            owner_headers = headers_for("owner", "owner-password-123")
            user_presets = client.get(
                "/manager/permission-templates",
                headers=manager_headers,
                params={"role": "user"},
            ).json()
            manager_presets = client.get(
                "/manager/permission-templates",
                headers=manager_headers,
                params={"role": "manager"},
            ).json()
            assert {
                template["name"] for template in user_presets
                if template.get("is_builtin")
            } == {"Read only", "Full control", "No permissions"}
            assert {
                template["name"] for template in manager_presets
                if template.get("is_builtin")
            } == {"Read only", "Full control", "No permissions"}
            no_permissions = next(
                template for template in user_presets
                if template.get("is_builtin")
                and template["name"] == "No permissions"
            )
            assigned_preset = client.post(
                "/manager/users",
                headers=manager_headers,
                json={
                    "username": "presetuser",
                    "password": "preset-password-123",
                    "permission_template_id": no_permissions["id"],
                },
            )
            assert assigned_preset.status_code == 201
            assert assigned_preset.json()["permission_template_id"] == (
                no_permissions["id"]
            )
            assert not assigned_preset.json()["permissions"]["reagent"]["read"]
            assert client.put(
                f"/manager/permission-templates/{no_permissions['id']}",
                headers=manager_headers,
                json={
                    "name": "Changed built-in",
                    "role": "user",
                    "permissions": default_user_permissions(),
                },
            ).status_code != 200
            assert client.delete(
                f"/manager/permission-templates/{no_permissions['id']}",
                headers=manager_headers,
            ).status_code == 404

            chat_presets = client.get(
                "/manager/chat-permission-templates",
                headers=manager_headers,
            ).json()
            text_only = next(
                template for template in chat_presets
                if template["id"] == "builtin-chat-text-only"
            )
            assert text_only["is_builtin"] is True
            assert client.delete(
                f"/manager/chat-permission-templates/{text_only['id']}",
                headers=manager_headers,
            ).status_code == 403
            assert client.put(
                f"/manager/chat-permission-templates/{text_only['id']}",
                headers=manager_headers,
                json={"name": "Changed built-in"},
            ).status_code == 403
            room = client.post(
                "/api/chats", headers=owner_headers, json={"name": "Text only"}
            ).json()
            invitation = client.post(
                f"/api/chats/{room['id']}/members/{guest['id']}",
                headers=owner_headers,
                json={"permission_template_id": text_only["id"]},
            )
            assert invitation.status_code == 200
            guest_headers = headers_for("guest", "guest-password-123")
            accepted = client.post(
                f"/api/chat-invitations/{room['id']}/accept",
                headers=guest_headers,
            )
            assert accepted.json()["status"] == "accepted"
            members = client.get(
                f"/api/chats/{room['id']}/members", headers=guest_headers
            ).json()
            guest_member = next(
                member for member in members if member["id"] == guest["id"]
            )
            assert bool(guest_member["can_send"]) is True
            assert bool(guest_member["can_attach_files"]) is False
            assert bool(guest_member["can_send_voice_messages"]) is False
            assert client.post(
                f"/api/chats/{room['id']}/messages",
                headers=guest_headers,
                json={"content": "Text works"},
            ).status_code == 201
            assert client.post(
                f"/api/chats/{room['id']}/files?filename=report.txt",
                headers=guest_headers,
                content=b"report",
            ).status_code == 403
            assert client.post(
                f"/api/chats/{room['id']}/files?filename=voice-test.m4a",
                headers=guest_headers,
                content=b"audio",
            ).status_code == 403


def test_history_revert_requires_all_permissions_and_records_editor_name(tmp_path):
    auth_path = tmp_path / "auth.sqlite3"
    lab_path = tmp_path / "lab.sqlite3"
    auth = AuthStore(auth_path)
    editor = auth.create_user(
        "historyeditor", "history-editor-password",
        permissions=default_user_permissions(),
    )
    no_edit = default_user_permissions()
    no_edit["reagent"]["edit"] = False
    no_history = default_user_permissions()
    no_history["reagent"]["history"] = False
    auth.create_user("noedit", "no-edit-password", permissions=no_edit)
    auth.create_user("nohistory", "no-history-password", permissions=no_history)
    auth.close()

    database = Database(lab_path)
    reagent_id = database.execute(
        "INSERT INTO reagents (name, formula) VALUES ('Earlier reagent', 'A')"
    ).lastrowid
    database.actor_id = editor["id"]
    database.create_reagent_version(reagent_id)
    database.execute(
        "UPDATE reagents SET name='Current reagent', formula='B', version=2 "
        "WHERE id=?", (reagent_id,)
    )
    database.close()

    with TestClient(create_app(str(auth_path), str(lab_path))) as client:
        def headers_for(username: str, password: str) -> dict[str, str]:
            result = client.post(
                "/auth/login",
                json={"username": username, "password": password},
            )
            assert result.status_code == 200
            return {"Authorization": f"Bearer {result.json()['access_token']}"}

        editor_headers = headers_for(
            "historyeditor", "history-editor-password"
        )
        history = client.get(
            f"/api/lab/reagent/{reagent_id}/history", headers=editor_headers
        )
        assert history.status_code == 200
        assert history.json()[0]["edited_by"] == "historyeditor"
        assert client.post(
            f"/api/lab/reagent/{reagent_id}/history/1/revert",
            headers=headers_for("noedit", "no-edit-password"),
        ).status_code == 403
        assert client.post(
            f"/api/lab/reagent/{reagent_id}/history/1/revert",
            headers=headers_for("nohistory", "no-history-password"),
        ).status_code == 403
        reverted = client.post(
            f"/api/lab/reagent/{reagent_id}/history/1/revert",
            headers=editor_headers,
        )
        assert reverted.status_code == 200
        check = Database(lab_path)
        row = check.fetchone(
            "SELECT name, formula, version FROM reagents WHERE id=?",
            (reagent_id,),
        )
        assert tuple(row) == ("Earlier reagent", "A", 3)
        check.close()


def test_user_profile_updates_and_visibility_are_enforced():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        auth.create_user("manager", "manager-password-123", "manager")
        auth.close()
        with TestClient(create_app(auth_path, lab_path)) as client:
            def headers_for(username: str, password: str) -> dict[str, str]:
                login = client.post(
                    "/auth/login",
                    json={"username": username, "password": password},
                )
                assert login.status_code == 200
                return {"Authorization": f"Bearer {login.json()['access_token']}"}

            manager_headers = headers_for("manager", "manager-password-123")
            created = client.post(
                "/manager/users",
                headers=manager_headers,
                json={
                    "username": "alice",
                    "password": "alice-password-123",
                    "profile": {
                        "first_name": "Alice",
                        "last_name": "Example",
                        "email": "alice@example.test",
                    },
                },
            )
            assert created.status_code == 201
            alice_id = created.json()["id"]
            client.post(
                "/manager/users",
                headers=manager_headers,
                json={
                    "username": "bob",
                    "password": "bob-password-123",
                },
            )
            token_user = client.post(
                "/manager/users",
                headers=manager_headers,
                json={
                    "username": "manual-token",
                    "profile": {"email": "manual@example.test"},
                },
            )
            assert token_user.status_code == 201
            assert token_user.json()["initial_password"]
            assert token_user.json()["email_sent"] is False
            assert "provide the token manually" in token_user.json()["email_notice"]
            alice_headers = headers_for("alice", "alice-password-123")
            bob_headers = headers_for("bob", "bob-password-123")

            public_profile = client.get(
                f"/api/users/{alice_id}/profile", headers=bob_headers
            )
            assert public_profile.status_code == 200
            assert public_profile.json()["profile"] == {
                "first_name": "Alice",
                "last_name": "Example",
            }
            assert client.patch(
                "/auth/profile",
                headers=alice_headers,
                json={
                    "profile": {},
                    "visibility": {
                        "first_name": True,
                        "last_name": True,
                        "email": True,
                    },
                },
            ).status_code == 200
            assert client.get(
                f"/api/users/{alice_id}/profile", headers=bob_headers
            ).json()["profile"]["email"] == "alice@example.test"
            assert client.patch(
                "/auth/profile",
                headers=alice_headers,
                json={
                    "profile": {},
                    "visibility": {
                        field: False for field in AuthStore.PROFILE_FIELDS
                    },
                },
            ).status_code == 200
            assert client.get(
                f"/api/users/{alice_id}/profile", headers=bob_headers
            ).status_code == 403
            assert client.get(
                "/auth/profile", headers=alice_headers
            ).json()["profile"]["email"] == "alice@example.test"


def test_user_search_matches_only_visible_contact_fields():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        auth.create_user("manager", "manager-password-123", "manager")
        alice = auth.create_user(
            "alice",
            "alice-password-123",
            profile={
                "email": "alice@example.test",
                "phone_prefix": "+1",
                "phone_number": "555-0100",
            },
        )
        auth.update_profile(
            alice["id"],
            {},
            {
                "email": True,
                "phone_prefix": True,
                "phone_number": False,
            },
        )
        auth.close()
        with TestClient(create_app(auth_path, lab_path)) as client:
            login = client.post(
                "/auth/login",
                json={
                    "username": "manager",
                    "password": "manager-password-123",
                },
            )
            headers = {
                "Authorization": f"Bearer {login.json()['access_token']}"
            }
            by_email = client.get(
                "/api/users/search",
                params={"q": "alice@example.test"},
                headers=headers,
            )
            assert by_email.status_code == 200
            assert by_email.json() == [{
                "id": alice["id"],
                "username": "alice",
                "role": "user",
                "active": True,
                "presence": "offline",
                "email": "alice@example.test",
                "phone_prefix": "+1",
            }]
            hidden_phone = client.get(
                "/api/users/search",
                params={"q": "555-0100"},
                headers=headers,
            )
            assert hidden_phone.status_code == 200
            assert hidden_phone.json() == []


def test_manager_can_see_creator_names_and_user_permissions_are_enforced():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        manager = auth.create_user("manager", "manager-password-123", "manager")
        chemist_permissions = default_user_permissions()
        chemist_permissions["reagent"]["delete"] = False
        auth.create_user(
            "chemist", "chemist-password-123",
            actor_id=manager["id"], permissions=chemist_permissions,
        )
        viewer_permissions = empty_user_permissions()
        for permission_group in ENTITY_PERMISSIONS:
            viewer_permissions[permission_group]["read"] = True
        auth.create_user(
            "viewer", "viewer-password-123", permissions=viewer_permissions
        )
        auth.close()

        with TestClient(create_app(auth_path, lab_path)) as client:
            def headers_for(username: str, password: str) -> dict[str, str]:
                login = client.post(
                    "/auth/login",
                    json={"username": username, "password": password},
                )
                assert login.status_code == 200
                return {"Authorization": f"Bearer {login.json()['access_token']}"}

            manager_headers = headers_for("manager", "manager-password-123")
            chemist_headers = headers_for("chemist", "chemist-password-123")
            viewer_headers = headers_for("viewer", "viewer-password-123")
            chemist_account = client.get(
                "/auth/me", headers=chemist_headers
            ).json()
            assert chemist_account["created_by"] == "manager"
            assert chemist_account["edited_by"] == "Not recorded"
            manager_users = client.get(
                "/manager/users", headers=manager_headers
            ).json()
            chemist_row = next(
                row for row in manager_users if row["username"] == "chemist"
            )
            assert chemist_row["created_by"] == "manager"
            assert client.patch(
                f"/manager/users/{chemist_row['id']}",
                headers=manager_headers,
                json={"active": True},
            ).status_code == 200
            updated_users = client.get(
                "/manager/users", headers=manager_headers
            ).json()
            updated_chemist = next(
                row for row in updated_users if row["username"] == "chemist"
            )
            assert updated_chemist["edited_by"] == "manager"
            created = client.post(
                "/api/lab/reagent",
                headers=chemist_headers,
                json={"name": "Creator-tracked reagent"},
            )
            assert created.status_code == 201
            reagent_id = created.json()["entity"]["id"]
            manager_rows = client.get(
                "/api/lab/reagent", headers=manager_headers
            ).json()
            created_row = next(row for row in manager_rows if row["id"] == reagent_id)
            assert created_row["created_by"] == "chemist"
            updated = client.put(
                f"/api/lab/reagent/{reagent_id}",
                headers=manager_headers,
                json={"name": "Creator-tracked reagent (edited)"},
            )
            assert updated.status_code == 200
            metadata = client.get(
                f"/api/lab/reagent/{reagent_id}", headers=manager_headers
            ).json()
            assert metadata["created_by"] == "chemist"
            assert metadata["edited_by"] == "manager"
            audit_rows = client.get(
                "/manager/audit", headers=manager_headers
            ).json()
            creation_event = next(
                row for row in audit_rows
                if row["entity_type"] == "reagent"
                and row["entity_id"] == reagent_id
                and row["action"] == "created"
            )
            assert creation_event["actor"] == "chemist"
            assert client.get(
                "/api/lab/reagent", headers=viewer_headers
            ).status_code == 200
            denied = client.post(
                "/api/lab/reagent",
                headers=viewer_headers,
                json={"name": "Should not be created"},
            )
            assert denied.status_code == 403
            denied_delete = client.delete(
                f"/api/lab/reagent/{reagent_id}", headers=chemist_headers
            )
            assert denied_delete.status_code == 403


def test_duplicate_endpoint_assigns_unique_names_and_audits_both_records():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        auth.create_user("manager", "manager-password-123", "manager")
        permissions = default_user_permissions()
        permissions["reagent"]["duplicate"] = False
        auth.create_user(
            "scientist", "scientist-password-123", permissions=permissions
        )
        auth.close()

        with TestClient(create_app(auth_path, lab_path)) as client:
            def headers_for(username: str, password: str) -> dict[str, str]:
                login = client.post(
                    "/auth/login",
                    json={"username": username, "password": password},
                )
                assert login.status_code == 200
                return {"Authorization": f"Bearer {login.json()['access_token']}"}

            manager_headers = headers_for("manager", "manager-password-123")
            scientist_headers = headers_for("scientist", "scientist-password-123")
            source = client.post(
                "/api/lab/reagent",
                headers=manager_headers,
                json={"name": "Buffer", "formula": "H2O"},
            ).json()["entity"]
            first = client.post(
                f"/api/lab/reagent/{source['id']}/duplicate",
                headers=manager_headers,
            )
            second = client.post(
                f"/api/lab/reagent/{source['id']}/duplicate",
                headers=manager_headers,
            )
            assert first.status_code == second.status_code == 201
            assert first.json()["entity"]["name"] == "Buffer (1)"
            assert second.json()["entity"]["name"] == "Buffer (2)"
            denied = client.post(
                f"/api/lab/reagent/{source['id']}/duplicate",
                headers=scientist_headers,
            )
            assert denied.status_code == 403

            connection = sqlite3.connect(lab_path)
            try:
                actions = connection.execute(
                    "SELECT entity_id, action FROM audit_log "
                    "WHERE entity_type='reagent' ORDER BY id"
                ).fetchall()
            finally:
                connection.close()
            first_id = first.json()["entity"]["id"]
            second_id = second.json()["entity"]["id"]
            assert (source["id"], "duplicated") in actions
            assert (first_id, "duplicated_from") in actions
            assert (source["id"], "duplicated") in actions
            assert (second_id, "duplicated_from") in actions


def test_manager_statistics_are_permission_gated_and_report_storage():
    with tempfile.TemporaryDirectory() as directory:
        auth_path = os.path.join(directory, "auth.sqlite3")
        lab_path = os.path.join(directory, "lab.sqlite3")
        auth = AuthStore(auth_path)
        auth.create_user("manager", "manager-password-123", "manager")
        auth.create_user(
            "scientist",
            "scientist-password-123",
            permissions=default_user_permissions(),
        )
        auth.close()

        with TestClient(create_app(auth_path, lab_path)) as client:
            def headers_for(username: str) -> dict[str, str]:
                login = client.post(
                    "/auth/login",
                    json={
                        "username": username,
                        "password": (
                            "manager-password-123"
                            if username == "manager"
                            else "scientist-password-123"
                        ),
                    },
                )
                assert login.status_code == 200
                return {
                    "Authorization": f"Bearer {login.json()['access_token']}"
                }

            manager_headers = headers_for("manager")
            scientist_headers = headers_for("scientist")
            database = Database(lab_path)
            database.audit("test", None, "created")
            database.close()
            auth_connection = sqlite3.connect(auth_path)
            scientist_id = auth_connection.execute(
                "SELECT id FROM auth_users WHERE username='scientist'"
            ).fetchone()[0]
            room_id = "statistics-workload-room"
            auth_connection.execute(
                "INSERT INTO chat_rooms (id, name, created_at) "
                "VALUES (?, ?, datetime('now'))",
                (room_id, "Statistics workload"),
            )
            auth_connection.execute(
                "INSERT INTO chat_messages "
                "(room_id, user_id, content, created_at) "
                "VALUES (?, ?, ?, datetime('now'))",
                (room_id, scientist_id, "Test workload message"),
            )
            auth_connection.commit()
            auth_connection.close()
            statistics = client.get(
                "/manager/statistics", headers=manager_headers
            )
            assert statistics.status_code == 200
            data = statistics.json()
            assert data["disk_total_bytes"] > 0
            assert data["disk_available_bytes"] >= 0
            assert data["disk_used_bytes"] >= 0
            assert data["database_bytes"] >= 0
            assert data["statistics"]["login_count"] == 2
            assert sum(data["presence_statistics"]["all_users"].values()) == 2
            assert data["presence_statistics"]["all_users"]["online"] == 2
            assert sum(data["presence_statistics"]["online_users"].values()) == 2
            workload = data["workload_activity"]
            assert len(workload) == 7
            assert [day["date"] for day in workload] == sorted(
                day["date"] for day in workload
            )
            assert workload[-1]["workspace_changes"] == 1
            assert workload[-1]["chat_messages"] == 1
            assert workload[-1]["successful_logins"] == 2
            assert client.get(
                "/manager/statistics", headers=scientist_headers
            ).status_code == 403
