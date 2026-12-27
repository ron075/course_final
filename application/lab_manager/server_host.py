import json
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse


CONFIG_FILENAME = "labmanager-server.json"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


@dataclass(frozen=True)
class ServerConfig:
    config_path: Path
    folder: Path
    bind_host: str
    port: int
    address: str
    ssl_certfile: Path | None = None
    ssl_keyfile: Path | None = None
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_sender: str = ""
    smtp_starttls: bool = True
    smtp_password_environment: str = "LABMANAGER_SMTP_PASSWORD"

    @property
    def auth_path(self) -> Path:
        return self.folder / "auth.sqlite3"

    @property
    def lab_path(self) -> Path:
        return self.folder / "lab.sqlite3"

    @classmethod
    def create(
        cls,
        folder: str | Path,
        bind_host: str,
        port: int,
        address: str,
        ssl_certfile: str = "",
        ssl_keyfile: str = "",
        smtp_host: str = "",
        smtp_port: int = 587,
        smtp_username: str = "",
        smtp_sender: str = "",
        smtp_starttls: bool = True,
        smtp_password_environment: str = "LABMANAGER_SMTP_PASSWORD",
    ) -> "ServerConfig":
        folder_text = str(folder).strip()
        if not folder_text:
            raise ValueError("Choose a folder for the server configuration and databases.")
        target_folder = Path(folder_text).expanduser().resolve()
        config = cls(
            config_path=target_folder / CONFIG_FILENAME,
            folder=target_folder,
            bind_host=bind_host.strip(),
            port=port,
            address=address.strip().rstrip("/"),
            ssl_certfile=Path(ssl_certfile).expanduser().resolve() if ssl_certfile else None,
            ssl_keyfile=Path(ssl_keyfile).expanduser().resolve() if ssl_keyfile else None,
            smtp_host=smtp_host.strip(),
            smtp_port=smtp_port,
            smtp_username=smtp_username.strip(),
            smtp_sender=smtp_sender.strip(),
            smtp_starttls=smtp_starttls,
            smtp_password_environment=smtp_password_environment.strip(),
        )
        config.validate()
        return config

    @classmethod
    def load(cls, source: str | Path) -> "ServerConfig":
        path = Path(source).expanduser()
        if path.is_dir():
            path = path / CONFIG_FILENAME
        path = path.resolve()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except OSError as error:
            raise OSError(f"Could not read server configuration '{path}': {error}") from error
        except json.JSONDecodeError as error:
            raise ValueError(f"Server configuration '{path}' is not valid JSON.") from error
        if not isinstance(data, dict) or data.get("version") != 1:
            raise ValueError("This is not a supported LabManager server configuration.")

        folder_value = data.get("folder", ".")
        if not isinstance(folder_value, str):
            raise ValueError("Server configuration folder must be a path.")
        folder = Path(folder_value).expanduser()
        if not folder.is_absolute():
            folder = path.parent / folder
        folder = folder.resolve()

        def resolve_file(key: str) -> Path | None:
            value = data.get(key)
            if value is None or value == "":
                return None
            if not isinstance(value, str):
                raise ValueError(f"Server configuration '{key}' must be a path.")
            candidate = Path(value).expanduser()
            return (candidate if candidate.is_absolute() else path.parent / candidate).resolve()

        certfile = resolve_file("ssl_certfile")
        keyfile = resolve_file("ssl_keyfile")
        config = cls(
            config_path=path,
            folder=folder,
            bind_host=str(data.get("bind_host", "")),
            port=data.get("port"),
            address=str(data.get("address", "")),
            ssl_certfile=certfile,
            ssl_keyfile=keyfile,
            smtp_host=str(data.get("smtp_host", "")),
            smtp_port=data.get("smtp_port", 587),
            smtp_username=str(data.get("smtp_username", "")),
            smtp_sender=str(data.get("smtp_sender", "")),
            smtp_starttls=data.get("smtp_starttls", True),
            smtp_password_environment=str(
                data.get("smtp_password_environment", "LABMANAGER_SMTP_PASSWORD")
            ),
        )
        config.validate()
        return config

    def validate(self) -> None:
        if (
            not isinstance(self.bind_host, str)
            or not self.bind_host.strip()
            or isinstance(self.port, bool)
            or not isinstance(self.port, int)
            or not 1 <= self.port <= 65535
        ):
            raise ValueError("Enter a bind address and a port from 1 to 65535.")
        parsed = urlparse(self.address)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Server address must be an http:// or https:// URL.")
        if (self.ssl_certfile is None) != (self.ssl_keyfile is None):
            raise ValueError("Choose both a TLS certificate and private key.")
        if self.ssl_certfile is not None:
            if not self.ssl_certfile.is_file() or not self.ssl_keyfile.is_file():
                raise ValueError("The selected TLS certificate or private key does not exist.")
        if self.bind_host not in LOCAL_HOSTS and self.ssl_certfile is None:
            raise ValueError("Binding outside this computer requires a TLS certificate and key.")
        if parsed.scheme == "http" and parsed.hostname not in LOCAL_HOSTS:
            raise ValueError("Use an HTTPS server address for network connections.")
        if parsed.scheme == "https" and self.ssl_certfile is None:
            raise ValueError("An HTTPS address requires a TLS certificate and key.")
        if (
            isinstance(self.smtp_port, bool)
            or not isinstance(self.smtp_port, int)
            or not 1 <= self.smtp_port <= 65535
        ):
            raise ValueError("Email server port must be from 1 to 65535.")
        if type(self.smtp_starttls) is not bool:
            raise ValueError("Email STARTTLS setting must be true or false.")
        if any(
            not isinstance(value, str) or len(value) > 254
            for value in (
                self.smtp_host, self.smtp_username, self.smtp_sender
            )
        ):
            raise ValueError("Email server settings must be text of at most 254 characters.")
        if self.smtp_host and (
            any(character.isspace() for character in self.smtp_host)
            or any(ord(character) < 32 for character in self.smtp_host)
        ):
            raise ValueError("Email server host must be a hostname without whitespace.")
        if not isinstance(self.smtp_password_environment, str) or not re.fullmatch(
            r"[A-Za-z_][A-Za-z0-9_]*", self.smtp_password_environment
        ):
            raise ValueError("Email password environment variable name is invalid.")
        if self.smtp_host or self.smtp_sender or self.smtp_username:
            if not self.smtp_host or not re.fullmatch(
                r"[^@\s]+@[^@\s]+\.[^@\s]+", self.smtp_sender
            ):
                raise ValueError("Configure an email server and valid sender address.")
            if self.smtp_username and not self.smtp_starttls:
                raise ValueError("Authenticated email requires STARTTLS.")

    def save(self) -> Path:
        self.validate()
        self.folder.mkdir(parents=True, exist_ok=True)

        def stored_certificate_path(path: Path | None) -> str | None:
            if path is None:
                return None
            try:
                return str(path.relative_to(self.folder))
            except ValueError:
                return str(path)

        data = {
            "version": 1,
            "folder": ".",
            "bind_host": self.bind_host,
            "port": self.port,
            "address": self.address,
            "ssl_certfile": stored_certificate_path(self.ssl_certfile),
            "ssl_keyfile": stored_certificate_path(self.ssl_keyfile),
            "smtp_host": self.smtp_host,
            "smtp_port": self.smtp_port,
            "smtp_username": self.smtp_username,
            "smtp_sender": self.smtp_sender,
            "smtp_starttls": self.smtp_starttls,
            "smtp_password_environment": self.smtp_password_environment,
        }
        try:
            self.config_path.write_text(
                json.dumps(data, indent=2) + "\n", encoding="utf-8"
            )
        except OSError as error:
            raise OSError(
                f"Could not save server configuration '{self.config_path}': {error}"
            ) from error
        return self.config_path


class EmbeddedServer:
    def __init__(self) -> None:
        self.config: ServerConfig | None = None
        self.server = None
        self.thread: threading.Thread | None = None
        self.error: Exception | None = None

    @property
    def running(self) -> bool:
        return bool(self.server is not None and self.server.started)

    def start(
        self,
        config: ServerConfig,
        manager_username: str = "",
        manager_password: str = "",
    ) -> None:
        if self.thread is not None and self.thread.is_alive():
            if self.running:
                raise RuntimeError("The configured server is already running.")
            raise RuntimeError("The previous server is still shutting down.")
        config.validate()
        config.folder.mkdir(parents=True, exist_ok=True)

        from .bootstrap import ensure_server_dependencies

        ensure_server_dependencies()
        from .auth_store import AuthStore
        from .server import create_app
        import uvicorn

        auth = AuthStore(config.auth_path)
        try:
            active_manager = auth.connection.execute(
                "SELECT 1 FROM auth_users WHERE role='manager' AND active=1 LIMIT 1"
            ).fetchone()
            if active_manager is None:
                if auth.connection.execute(
                    "SELECT 1 FROM auth_users LIMIT 1"
                ).fetchone():
                    raise RuntimeError(
                        "This server has users but no active manager. Restore an "
                        "active manager account before starting it."
                    )
                if not manager_username or not manager_password:
                    raise ValueError(
                        "Create the first manager account before starting a new server."
                    )
                auth.create_user(manager_username, manager_password, "manager")
        finally:
            auth.close()

        self.config = config
        self.error = None
        self.server = uvicorn.Server(
            uvicorn.Config(
                create_app(
                    config.auth_path, config.lab_path, config.config_path
                ),
                host=config.bind_host,
                port=config.port,
                ssl_certfile=(
                    str(config.ssl_certfile) if config.ssl_certfile is not None else None
                ),
                ssl_keyfile=(
                    str(config.ssl_keyfile) if config.ssl_keyfile is not None else None
                ),
                log_config=None,
                access_log=False,
            )
        )

        def run_server() -> None:
            try:
                self.server.run()
            except Exception as error:
                self.error = error

        self.thread = threading.Thread(
            target=run_server, name="LabManager embedded server", daemon=True
        )
        self.thread.start()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self.running:
                return
            if not self.thread.is_alive():
                detail = f": {self.error}" if self.error else "."
                raise RuntimeError(f"The server stopped during startup{detail}")
            time.sleep(0.05)
        self.server.should_exit = True
        self.thread.join(timeout=5)
        raise RuntimeError("The server did not start within 10 seconds.")

    def stop(self) -> None:
        if self.server is None or self.thread is None:
            return
        if self.thread.is_alive():
            self.server.should_exit = True
            self.thread.join(timeout=10)
            if self.thread.is_alive():
                raise RuntimeError("The server did not stop within 10 seconds.")
        if self.config is not None:
            from .auth_store import AuthStore

            auth = AuthStore(self.config.auth_path)
            try:
                auth.clear_sessions_for_stopped_server()
            finally:
                auth.close()
        self.server = None
        self.thread = None
