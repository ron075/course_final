import json
import socket
import tempfile
import urllib.error
import urllib.request

import pytest

from lab_manager.server_host import EmbeddedServer, ServerConfig


def available_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def test_server_config_saves_and_loads_from_file_or_folder():
    with tempfile.TemporaryDirectory() as directory:
        config = ServerConfig.create(
            directory, "127.0.0.1", 8765, "http://127.0.0.1:8765"
        )
        saved_path = config.save()

        from_file = ServerConfig.load(saved_path)
        from_folder = ServerConfig.load(directory)

        assert from_file == from_folder
        assert from_file.config_path == saved_path
        assert from_file.auth_path == config.folder / "auth.sqlite3"
        assert from_file.lab_path == config.folder / "lab.sqlite3"
        assert json.loads(saved_path.read_text(encoding="utf-8"))["version"] == 1


def test_server_config_persists_email_settings_without_storing_password():
    with tempfile.TemporaryDirectory() as directory:
        config = ServerConfig.create(
            directory, "127.0.0.1", 8765, "http://127.0.0.1:8765",
            smtp_host="smtp.example.org",
            smtp_port=587,
            smtp_username="labmanager",
            smtp_sender="lab@example.org",
            smtp_password_environment="LAB_MAIL_SECRET",
        )
        path = config.save()
        loaded = ServerConfig.load(path)
        assert loaded == config
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["smtp_host"] == "smtp.example.org"
        assert data["smtp_password_environment"] == "LAB_MAIL_SECRET"
        assert "smtp_password" not in data


def test_initial_password_email_uses_configured_smtp_and_environment_secret(
    monkeypatch, tmp_path
):
    from lab_manager.server import send_initial_password_email

    config = ServerConfig.create(
        tmp_path, "127.0.0.1", 8765, "http://127.0.0.1:8765",
        smtp_host="smtp.example.org",
        smtp_username="labmanager",
        smtp_sender="lab@example.org",
        smtp_password_environment="LAB_MAIL_SECRET",
    )
    config.save()
    monkeypatch.setenv("LAB_MAIL_SECRET", "not-stored-in-config")
    sent = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            sent["connection"] = (host, port, timeout)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def starttls(self):
            sent["starttls"] = True

        def login(self, username, password):
            sent["login"] = (username, password)

        def send_message(self, message):
            sent["message"] = message

    monkeypatch.setattr("lab_manager.server.smtplib.SMTP", FakeSMTP)
    delivered, notice = send_initial_password_email(
        config.config_path, "user@example.org", "scientist", "one-time-token"
    )
    assert delivered is True
    assert notice is None
    assert sent["connection"] == ("smtp.example.org", 587, 15)
    assert sent["starttls"] is True
    assert sent["login"] == ("labmanager", "not-stored-in-config")
    assert sent["message"]["To"] == "user@example.org"
    assert "one-time-token" in sent["message"].get_content()


def test_server_config_requires_tls_for_network_binding_and_addresses():
    with tempfile.TemporaryDirectory() as directory:
        with pytest.raises(ValueError, match="requires a TLS"):
            ServerConfig.create(
                directory, "0.0.0.0", 8000, "http://127.0.0.1:8000"
            )
        with pytest.raises(ValueError, match="HTTPS"):
            ServerConfig.create(
                directory, "127.0.0.1", 8000, "http://lab.example.org:8000"
            )


def test_embedded_server_starts_with_separate_manager_account_database():
    with tempfile.TemporaryDirectory() as directory:
        port = available_port()
        config = ServerConfig.create(
            directory, "127.0.0.1", port, f"http://127.0.0.1:{port}"
        )
        config.save()
        server = EmbeddedServer()
        server.start(config, "manager", "a-secure-manager-password")
        try:
            with urllib.request.urlopen(f"{config.address}/health", timeout=3) as response:
                assert json.loads(response.read()) == {"status": "ok"}
            request = urllib.request.Request(
                f"{config.address}/auth/login",
                data=json.dumps(
                    {
                        "username": "manager",
                        "password": "a-secure-manager-password",
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=3) as response:
                assert response.status == 200
                login_data = json.loads(response.read())
                assert login_data["user"]["role"] == "manager"
            lab_request = urllib.request.Request(
                f"{config.address}/api/lab/reagent",
                headers={
                    "Authorization": f"Bearer {login_data['access_token']}"
                },
            )
            with urllib.request.urlopen(lab_request, timeout=3) as response:
                assert json.loads(response.read()) == []
            assert config.auth_path.exists()
            assert config.lab_path.exists()
        finally:
            server.stop()
        assert not server.running


def test_embedded_server_loads_existing_accounts_without_credentials():
    from lab_manager.auth_store import AuthStore

    with tempfile.TemporaryDirectory() as directory:
        port = available_port()
        config = ServerConfig.create(
            directory, "127.0.0.1", port, f"http://127.0.0.1:{port}"
        )
        config.save()
        auth = AuthStore(config.auth_path)
        auth.create_user("manager", "a-secure-manager-password", "manager")
        auth.close()

        server = EmbeddedServer()
        server.start(config)
        try:
            with urllib.request.urlopen(f"{config.address}/health", timeout=3) as response:
                assert json.loads(response.read()) == {"status": "ok"}
        finally:
            server.stop()


def test_stopping_server_clears_sessions_so_manager_can_sign_in_after_restart():
    from lab_manager.auth_store import AuthStore

    with tempfile.TemporaryDirectory() as directory:
        port = available_port()
        config = ServerConfig.create(
            directory, "127.0.0.1", port, f"http://127.0.0.1:{port}"
        )
        auth = AuthStore(config.auth_path)
        auth.create_user("manager", "a-secure-manager-password", "manager")
        auth.close()
        server = EmbeddedServer()

        def sign_in() -> int:
            request = urllib.request.Request(
                f"{config.address}/auth/login",
                data=json.dumps({
                    "username": "manager",
                    "password": "a-secure-manager-password",
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(request, timeout=3) as response:
                    return response.status
            except urllib.error.HTTPError as error:
                return error.code

        try:
            server.start(config)
            assert sign_in() == 200
            server.stop()

            auth = AuthStore(config.auth_path)
            assert auth.connection.execute(
                "SELECT COUNT(*) FROM auth_sessions"
            ).fetchone()[0] == 0
            auth.close()

            server.start(config)
            assert sign_in() == 200
        finally:
            server.stop()
