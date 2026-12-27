import hashlib
import base64
import json
import re
import secrets
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_DUMMY_HASH: str | None = None


class ActiveSessionError(ValueError):
    """Raised when an account already has an unexpired client session."""


class PasswordResetRequiredError(ValueError):
    """Raised when an account must set a new password before signing in."""


ENTITY_PERMISSIONS = (
    "reagent", "mixture", "protocol", "inventory", "journal", "chat",
    "time_tools",
)
ENTITY_ACTIONS = (
    "read", "create", "edit", "delete", "duplicate", "history", "revert",
    "link"
)
REVERTABLE_ENTITY_TYPES = ("reagent", "mixture", "protocol", "journal")
LINKABLE_ENTITY_TYPES = (
    "reagent", "mixture", "protocol", "inventory", "journal",
)
ADMIN_PERMISSIONS = (
    "manage_users", "manage_settings", "view_tracking",
    "restore_archived", "backup", "manage_permission_templates",
    "manage_chats", "view_statistics",
)
ADMIN_PERMISSION_ACTIONS = {
    "manage_users": ("read", "create", "edit", "delete"),
    "manage_settings": ("read", "edit"),
    "view_tracking": ("read",),
    "restore_archived": ("restore",),
    "backup": ("create",),
    "manage_permission_templates": ("read", "create", "edit", "delete"),
    "manage_chats": ("read", "create", "edit", "delete"),
    "view_statistics": ("read",),
}


def _admin_actions(enabled: bool = False) -> dict:
    return {
        group: {action: enabled for action in actions}
        for group, actions in ADMIN_PERMISSION_ACTIONS.items()
    }


def is_root_manager(user: dict) -> bool:
    return bool(
        user.get("role") == "manager"
        and user.get("manager_id") is None
    )


def default_user_permissions() -> dict:
    return {
        **{
            entity: {
                action: action != "revert"
                or entity in REVERTABLE_ENTITY_TYPES
                for action in ENTITY_ACTIONS
            }
            for entity in ENTITY_PERMISSIONS
        },
        "admin": {permission: False for permission in ADMIN_PERMISSIONS},
        "admin_actions": _admin_actions(),
    }


def manager_permissions() -> dict:
    return {
        **{
            entity: {
                action: action != "revert"
                or entity in REVERTABLE_ENTITY_TYPES
                for action in ENTITY_ACTIONS
            }
            for entity in ENTITY_PERMISSIONS
        },
        "admin": {permission: True for permission in ADMIN_PERMISSIONS},
        "admin_actions": _admin_actions(True),
    }


def empty_user_permissions() -> dict:
    return {
        **{
            entity: {action: False for action in ENTITY_ACTIONS}
            for entity in ENTITY_PERMISSIONS
        },
        "admin": {permission: False for permission in ADMIN_PERMISSIONS},
        "admin_actions": _admin_actions(),
    }


def builtin_permission_templates(role: str | None = None) -> list[dict]:
    presets = []
    roles = (role,) if role in {"user", "manager"} else ("user", "manager")
    for template_role in roles:
        if template_role not in {"user", "manager"}:
            continue
        read_only = empty_user_permissions()
        for entity in ENTITY_PERMISSIONS:
            read_only[entity]["read"] = True
        for capability, actions in ADMIN_PERMISSION_ACTIONS.items():
            if "read" in actions:
                read_only["admin_actions"][capability]["read"] = True
        for slug, name, permissions in (
            ("read-only", "Read only", read_only),
            (
                "full-control",
                "Full control",
                manager_permissions()
                if template_role == "manager"
                else default_user_permissions(),
            ),
            ("no-permissions", "No permissions", empty_user_permissions()),
        ):
            presets.append({
                "id": f"builtin-{template_role}-{slug}",
                "name": name,
                "role": template_role,
                "manager_id": None,
                "permissions": permissions,
                "created_by": "System",
                "edited_by": "System",
                "created_at": "",
                "updated_at": "",
                "is_builtin": True,
            })
    return presets


class AuthStore:
    SESSION_HOURS = 8
    ACTIVE_SESSION_SECONDS = 90
    PRESENCE_STATUSES = {"online", "offline", "away", "do_not_disturb"}
    FAILED_ATTEMPT_LIMIT = 5
    LOCKOUT_MINUTES = 15
    PROFILE_FIELDS = (
        "first_name", "middle_name", "last_name", "email", "department",
        "room", "phone_prefix", "phone_number", "image_data",
    )

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(
            self.path, timeout=30, check_same_thread=False
        )
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.hasher = PasswordHasher(type=Type.ID)
        self.session_hours = self.SESSION_HOURS
        global _DUMMY_HASH
        if _DUMMY_HASH is None:
            _DUMMY_HASH = self.hasher.hash(secrets.token_urlsafe(24))
        self._dummy_hash = _DUMMY_HASH
        self.initialize()

    def close(self) -> None:
        self.connection.close()

    def initialize(self) -> None:
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS auth_users (
                id TEXT PRIMARY KEY,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('manager', 'user')),
                manager_id TEXT REFERENCES auth_users(id) ON DELETE RESTRICT,
                permissions_json TEXT NOT NULL DEFAULT '{}',
                active INTEGER NOT NULL DEFAULT 1,
                must_change_password INTEGER NOT NULL DEFAULT 0,
                permission_template_id TEXT,
                presence_status TEXT NOT NULL DEFAULT 'online',
                profile_json TEXT NOT NULL DEFAULT '{}',
                profile_visibility_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_login_at TEXT
            );
            CREATE TABLE IF NOT EXISTS auth_sessions (
                token_hash TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                presence_status TEXT NOT NULL DEFAULT 'online'
            );
            CREATE INDEX IF NOT EXISTS auth_sessions_user_idx ON auth_sessions(user_id);
            CREATE TABLE IF NOT EXISTS auth_login_failures (
                username_key TEXT PRIMARY KEY,
                failure_count INTEGER NOT NULL,
                first_failure_at TEXT NOT NULL,
                locked_until TEXT
            );
            CREATE TABLE IF NOT EXISTS auth_password_reset_requests (
                user_id TEXT PRIMARY KEY REFERENCES auth_users(id) ON DELETE CASCADE,
                requested_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS manager_settings (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS permission_templates (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                permissions_json TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('manager', 'user')),
                manager_id TEXT REFERENCES auth_users(id) ON DELETE CASCADE,
                created_by TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS manager_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                actor_id TEXT,
                action TEXT NOT NULL,
                entity_type TEXT,
                entity_id TEXT,
                details_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chat_rooms (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                is_public INTEGER NOT NULL DEFAULT 0,
                created_by TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chat_members (
                room_id TEXT NOT NULL REFERENCES chat_rooms(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
                added_by TEXT,
                created_at TEXT NOT NULL,
                can_send INTEGER NOT NULL DEFAULT 1,
                can_attach_files INTEGER NOT NULL DEFAULT 1,
                can_send_voice_messages INTEGER NOT NULL DEFAULT 1,
                can_invite INTEGER NOT NULL DEFAULT 0,
                can_manage_members INTEGER NOT NULL DEFAULT 0,
                can_link INTEGER NOT NULL DEFAULT 0,
                permission_template_id TEXT,
                PRIMARY KEY (room_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id TEXT NOT NULL REFERENCES chat_rooms(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE RESTRICT,
                content TEXT NOT NULL,
                entity_type TEXT,
                entity_id INTEGER,
                mention_all INTEGER NOT NULL DEFAULT 0,
                sticker_pack TEXT,
                sticker_emoji TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chat_message_mentions (
                message_id INTEGER NOT NULL REFERENCES chat_messages(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
                PRIMARY KEY (message_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS chat_scheduled_messages (
                id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL REFERENCES chat_rooms(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
                content TEXT NOT NULL,
                scheduled_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                sent_message_id INTEGER REFERENCES chat_messages(id) ON DELETE SET NULL
            );
            CREATE INDEX IF NOT EXISTS idx_chat_scheduled_pending
                ON chat_scheduled_messages(status, scheduled_at);
            CREATE TABLE IF NOT EXISTS chat_message_references (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id INTEGER NOT NULL REFERENCES chat_messages(id) ON DELETE CASCADE,
                start_offset INTEGER NOT NULL,
                end_offset INTEGER NOT NULL,
                entity_type TEXT NOT NULL,
                entity_id INTEGER NOT NULL,
                UNIQUE(message_id, start_offset, end_offset)
            );
            CREATE TABLE IF NOT EXISTS chat_attachments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id TEXT NOT NULL REFERENCES chat_rooms(id) ON DELETE CASCADE,
                uploader_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE RESTRICT,
                message_id INTEGER REFERENCES chat_messages(id) ON DELETE CASCADE,
                file_name TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                content BLOB NOT NULL,
                attachment_kind TEXT NOT NULL DEFAULT 'file',
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_chat_attachments_message
                ON chat_attachments(message_id);
            CREATE TABLE IF NOT EXISTS chat_invitations (
                room_id TEXT NOT NULL REFERENCES chat_rooms(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
                invited_by TEXT REFERENCES auth_users(id) ON DELETE SET NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT,
                can_send INTEGER NOT NULL DEFAULT 1,
                can_attach_files INTEGER NOT NULL DEFAULT 1,
                can_send_voice_messages INTEGER NOT NULL DEFAULT 1,
                can_invite INTEGER NOT NULL DEFAULT 0,
                can_manage_members INTEGER NOT NULL DEFAULT 0,
                can_link INTEGER NOT NULL DEFAULT 0,
                permission_template_id TEXT,
                PRIMARY KEY (room_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS chat_permission_templates (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                permissions_json TEXT NOT NULL,
                created_by TEXT REFERENCES auth_users(id) ON DELETE SET NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chat_reads (
                room_id TEXT NOT NULL REFERENCES chat_rooms(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
                last_read_message_id INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (room_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS chat_mutes (
                room_id TEXT NOT NULL REFERENCES chat_rooms(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
                muted_until TEXT,
                PRIMARY KEY (room_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS chat_archives (
                room_id TEXT NOT NULL REFERENCES chat_rooms(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
                archived_at TEXT NOT NULL,
                PRIMARY KEY (room_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS chat_preferences (
                user_id TEXT PRIMARY KEY REFERENCES auth_users(id) ON DELETE CASCADE,
                auto_accept_invites INTEGER NOT NULL DEFAULT 0,
                allow_mentions INTEGER NOT NULL DEFAULT 1,
                sticker_pack_urls TEXT
            );
            """
        )
        self.connection.execute(
            "INSERT OR IGNORE INTO chat_rooms "
            "(id, name, is_public, created_at) VALUES ('public', 'Public', 1, ?)",
            (self.now().isoformat(),),
        )
        chat_message_columns = {
            row["name"]
            for row in self.connection.execute(
                "PRAGMA table_info(chat_messages)"
            )
        }
        if "mention_all" not in chat_message_columns:
            self.connection.execute(
                "ALTER TABLE chat_messages ADD COLUMN mention_all "
                "INTEGER NOT NULL DEFAULT 0"
            )
        chat_preference_columns = {
            row["name"]
            for row in self.connection.execute(
                "PRAGMA table_info(chat_preferences)"
            )
        }
        if "allow_mentions" not in chat_preference_columns:
            self.connection.execute(
                "ALTER TABLE chat_preferences ADD COLUMN allow_mentions "
                "INTEGER NOT NULL DEFAULT 1"
            )
        if "sticker_pack_urls" not in chat_preference_columns:
            self.connection.execute(
                "ALTER TABLE chat_preferences ADD COLUMN sticker_pack_urls TEXT"
            )
        for column in ("sticker_pack", "sticker_emoji"):
            if column not in chat_message_columns:
                self.connection.execute(
                    f"ALTER TABLE chat_messages ADD COLUMN {column} TEXT"
                )
        columns = {
            row["name"]
            for row in self.connection.execute("PRAGMA table_info(auth_users)")
        }
        if "permissions_json" not in columns:
            self.connection.execute(
                "ALTER TABLE auth_users ADD COLUMN permissions_json TEXT NOT NULL DEFAULT '{}'"
            )
        if "must_change_password" not in columns:
            self.connection.execute(
                "ALTER TABLE auth_users ADD COLUMN must_change_password "
                "INTEGER NOT NULL DEFAULT 0"
            )
        if "permission_template_id" not in columns:
            self.connection.execute(
                "ALTER TABLE auth_users ADD COLUMN permission_template_id TEXT"
            )
        if "manager_id" not in columns:
            self.connection.execute(
                "ALTER TABLE auth_users ADD COLUMN manager_id TEXT "
                "REFERENCES auth_users(id) ON DELETE RESTRICT"
            )
        if "presence_status" not in columns:
            self.connection.execute(
                "ALTER TABLE auth_users ADD COLUMN presence_status "
                "TEXT NOT NULL DEFAULT 'online'"
            )
        if "profile_json" not in columns:
            self.connection.execute(
                "ALTER TABLE auth_users ADD COLUMN profile_json "
                "TEXT NOT NULL DEFAULT '{}'"
            )
        if "profile_visibility_json" not in columns:
            self.connection.execute(
                "ALTER TABLE auth_users ADD COLUMN profile_visibility_json "
                "TEXT NOT NULL DEFAULT '{}'"
            )
        template_columns = {
            row["name"]
            for row in self.connection.execute(
                "PRAGMA table_info(permission_templates)"
            )
        }
        if "role" not in template_columns:
            self.connection.execute(
                "ALTER TABLE permission_templates ADD COLUMN role TEXT "
                "NOT NULL DEFAULT 'user'"
            )
        if "manager_id" not in template_columns:
            self.connection.execute(
                "ALTER TABLE permission_templates ADD COLUMN manager_id TEXT"
            )
        session_columns = {
            row["name"]
            for row in self.connection.execute("PRAGMA table_info(auth_sessions)")
        }
        if "presence_status" not in session_columns:
            self.connection.execute(
                "ALTER TABLE auth_sessions ADD COLUMN presence_status "
                "TEXT NOT NULL DEFAULT 'online'"
            )
        member_columns = {
            row["name"]
            for row in self.connection.execute("PRAGMA table_info(chat_members)")
        }
        for column, definition in (
            ("expires_at", "TEXT"),
            ("can_send", "INTEGER NOT NULL DEFAULT 1"),
            ("can_attach_files", "INTEGER NOT NULL DEFAULT 1"),
            ("can_send_voice_messages", "INTEGER NOT NULL DEFAULT 1"),
            ("can_invite", "INTEGER NOT NULL DEFAULT 0"),
            ("can_manage_members", "INTEGER NOT NULL DEFAULT 0"),
            ("can_link", "INTEGER NOT NULL DEFAULT 0"),
            ("permission_template_id", "TEXT"),
        ):
            if column not in member_columns:
                self.connection.execute(
                    f"ALTER TABLE chat_members ADD COLUMN {column} {definition}"
                )
        invitation_columns = {
            row["name"]
            for row in self.connection.execute(
                "PRAGMA table_info(chat_invitations)"
            )
        }
        for column, definition in (
            ("expires_at", "TEXT"),
            ("can_send", "INTEGER NOT NULL DEFAULT 1"),
            ("can_attach_files", "INTEGER NOT NULL DEFAULT 1"),
            ("can_send_voice_messages", "INTEGER NOT NULL DEFAULT 1"),
            ("can_invite", "INTEGER NOT NULL DEFAULT 0"),
            ("can_manage_members", "INTEGER NOT NULL DEFAULT 0"),
            ("can_link", "INTEGER NOT NULL DEFAULT 0"),
            ("permission_template_id", "TEXT"),
        ):
            if column not in invitation_columns:
                self.connection.execute(
                    f"ALTER TABLE chat_invitations ADD COLUMN {column} {definition}"
                )
        attachment_columns = {
            row["name"]
            for row in self.connection.execute(
                "PRAGMA table_info(chat_attachments)"
            )
        }
        if "attachment_kind" not in attachment_columns:
            self.connection.execute(
                "ALTER TABLE chat_attachments ADD COLUMN attachment_kind "
                "TEXT NOT NULL DEFAULT 'file'"
            )
        self.connection.commit()

    @staticmethod
    def now() -> datetime:
        return datetime.now(timezone.utc).replace(microsecond=0)

    @staticmethod
    def validate_username(username: str) -> str:
        username = username.strip()
        if not 3 <= len(username) <= 64:
            raise ValueError("Username must contain between 3 and 64 characters.")
        if not all(char.isascii() and (char.isalnum() or char in "._-") for char in username):
            raise ValueError("Username may contain only letters, numbers, '.', '_' and '-'.")
        return username

    @staticmethod
    def validate_password(password: str, require_complex: bool = False) -> None:
        if len(password) < 4:
            raise ValueError("Password must contain at least 4 characters.")
        if len(password) > 128:
            raise ValueError("Password must not exceed 128 characters.")
        if require_complex and not all((
            any(char.islower() for char in password),
            any(char.isupper() for char in password),
            any(char.isdigit() for char in password),
            any(not char.isalnum() and not char.isspace() for char in password),
        )):
            raise ValueError(
                "Password must include a lowercase letter, uppercase letter, "
                "number, and symbol."
            )

    @classmethod
    def validate_profile(cls, profile: dict | None) -> dict:
        if profile is None:
            profile = {}
        if not isinstance(profile, dict):
            raise ValueError("Profile data must be an object.")
        unknown = set(profile) - set(cls.PROFILE_FIELDS)
        if unknown:
            raise ValueError(f"Unsupported profile field: {sorted(unknown)[0]}")
        values = {field: "" for field in cls.PROFILE_FIELDS}
        for field, value in profile.items():
            if not isinstance(value, str):
                raise ValueError(f"{field.replace('_', ' ').title()} must be text.")
            if len(value) > (1_400_000 if field == "image_data" else 200):
                raise ValueError(f"{field.replace('_', ' ').title()} is too long.")
            values[field] = value.strip()
        email = values["email"]
        if email and (
            len(email) > 254
            or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email)
        ):
            raise ValueError("Enter a valid email address.")
        if values["phone_prefix"] and not re.fullmatch(
            r"\+[0-9]{1,4}", values["phone_prefix"]
        ):
            raise ValueError("Phone prefix must be a + followed by 1 to 4 digits.")
        if values["phone_number"] and not re.fullmatch(
            r"[0-9 ()-]{1,32}", values["phone_number"]
        ):
            raise ValueError("Phone number contains unsupported characters.")
        image_data = values["image_data"]
        if image_data:
            match = re.fullmatch(
                r"data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)",
                image_data,
            )
            if match is None:
                raise ValueError("Profile image must be a PNG, JPEG, or WebP data image.")
            try:
                decoded = base64.b64decode(match.group(2), validate=True)
            except ValueError as error:
                raise ValueError("Profile image data is invalid.") from error
            if len(decoded) > 1_000_000:
                raise ValueError("Profile image must be no larger than 1 MB.")
        return values

    @classmethod
    def validate_profile_visibility(cls, visibility: dict | None) -> dict:
        if visibility is None:
            visibility = {}
        if not isinstance(visibility, dict):
            raise ValueError("Profile visibility must be an object.")
        unknown = set(visibility) - set(cls.PROFILE_FIELDS)
        if unknown:
            raise ValueError(f"Unsupported profile visibility field: {sorted(unknown)[0]}")
        normalized = {
            field: field in {"first_name", "last_name"}
            for field in cls.PROFILE_FIELDS
        }
        for field, visible in visibility.items():
            if type(visible) is not bool:
                raise ValueError(f"Visibility for {field} must be true or false.")
            normalized[field] = visible
        return normalized

    def create_user(
        self, username: str, password: str, role: str = "user",
        actor_id: str | None = None, permissions: dict | None = None,
        permission_template_id: str | None = None,
        template_role: str | None = None,
        profile: dict | None = None,
    ) -> dict:
        username = self.validate_username(username)
        generated_password = password is None
        if generated_password:
            alphabet = "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789!@#$%"
            password = "".join(secrets.choice(alphabet) for _ in range(20))
            password = (
                secrets.choice("abcdefghijkmnopqrstuvwxyz")
                + secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ")
                + secrets.choice("23456789")
                + secrets.choice("!@#$%")
                + password[4:]
            )
        self.validate_password(
            password,
            bool(self.get_settings().get("require_complex_passwords", False)),
        )
        if role not in {"manager", "user"}:
            raise ValueError("Role must be 'manager' or 'user'.")
        actor = self.get_user(actor_id) if actor_id else None
        actor_is_root = actor is not None and actor["role"] == "manager" and actor["manager_id"] is None
        if role == "manager" and actor_id is not None and not actor_is_root:
            raise ValueError("Only the main manager can create manager accounts.")
        if role == "manager" and actor_id is None and self.has_users():
            raise ValueError("The main manager can only be created during initial setup.")
        if permission_template_id is not None and permissions is not None:
            raise ValueError("Choose either a rule set or custom rules.")
        selected_template_id = permission_template_id
        if role == "manager":
            if permission_template_id is not None:
                template = self.get_permission_template(
                    permission_template_id, role="manager", manager_id=actor_id
                )
                if template is None:
                    raise ValueError("The selected manager rule set is unavailable.")
                selected_permissions = template["permissions"]
            else:
                selected_permissions = (
                    empty_user_permissions() if permissions is None else permissions
                )
        elif permission_template_id is not None:
            template = self.get_permission_template(
                permission_template_id, role="user", manager_id=actor_id
            )
            if template is None:
                raise ValueError("The selected user rule set is unavailable.")
            selected_permissions = template["permissions"]
        else:
            selected_permissions = (
                empty_user_permissions() if permissions is None else permissions
            )
        normalized_permissions = self.validate_permissions(
            selected_permissions
        )
        normalized_profile = self.validate_profile(profile)
        profile_visibility = self.validate_profile_visibility(None)
        if not self._permissions_within_actor(normalized_permissions, actor_id):
            raise ValueError("A manager cannot grant permissions they do not have.")
        now = self.now().isoformat()
        user_id = str(uuid.uuid4())
        try:
            with self.connection:
                self.connection.execute(
                    "INSERT INTO auth_users "
                    "(id, username, password_hash, role, manager_id, permissions_json, "
                    "permission_template_id, profile_json, profile_visibility_json, "
                    "created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        user_id, username, self.hasher.hash(password), role,
                        actor_id,
                        json.dumps(normalized_permissions, sort_keys=True),
                        selected_template_id, json.dumps(normalized_profile),
                        json.dumps(profile_visibility), now, now,
                    ),
                )
        except sqlite3.IntegrityError as error:
            raise ValueError("That username is already in use.") from error
        self.audit(actor_id, "user_created", "user", user_id, {"username": username, "role": role})
        created = self.public_user(self.get_user(user_id))
        created["role"] = role
        if generated_password:
            self.connection.execute(
                "UPDATE auth_users SET must_change_password=1 WHERE id=?",
                (user_id,),
            )
            self.connection.commit()
            created["must_change_password"] = True
            created["initial_password"] = password
        return created

    def get_user(self, user_id: str) -> sqlite3.Row | None:
        return self.connection.execute(
            "SELECT id, username, password_hash, role, manager_id, permissions_json, active, "
            "must_change_password, permission_template_id, presence_status, "
            "created_at, updated_at, last_login_at "
            "FROM auth_users WHERE id=?",
            (user_id,),
        ).fetchone()

    def has_users(self) -> bool:
        return self.connection.execute(
            "SELECT 1 FROM auth_users LIMIT 1"
        ).fetchone() is not None

    def get_profile(self, user_id: str) -> dict:
        row = self.connection.execute(
            "SELECT profile_json, profile_visibility_json FROM auth_users WHERE id=?",
            (user_id,),
        ).fetchone()
        if row is None:
            raise ValueError("User does not exist.")
        try:
            profile = json.loads(row["profile_json"] or "{}")
            visibility = json.loads(row["profile_visibility_json"] or "{}")
        except json.JSONDecodeError as error:
            raise RuntimeError("The user's profile data is invalid.") from error
        return {
            "profile": self.validate_profile(profile),
            "visibility": self.validate_profile_visibility(visibility),
        }

    def password_reset_target(self, username: str, email: str) -> dict | None:
        if not isinstance(username, str) or not isinstance(email, str):
            return None
        account = self.connection.execute(
            "SELECT id, username, active FROM auth_users "
            "WHERE username=? COLLATE NOCASE",
            (username.strip(),),
        ).fetchone()
        if account is None or not account["active"]:
            return None
        profile = self.get_profile(account["id"])["profile"]
        if not profile["email"] or (
            profile["email"].strip().casefold() != email.strip().casefold()
        ):
            return None
        return {
            "id": account["id"],
            "username": account["username"],
            "email": profile["email"],
        }

    def reserve_password_reset(self, user_id: str) -> bool:
        now = self.now()
        previous = self.connection.execute(
            "SELECT requested_at FROM auth_password_reset_requests WHERE user_id=?",
            (user_id,),
        ).fetchone()
        if previous is not None:
            requested_at = datetime.fromisoformat(previous["requested_at"])
            if now - requested_at < timedelta(minutes=1):
                return False
        with self.connection:
            self.connection.execute(
                "INSERT INTO auth_password_reset_requests (user_id, requested_at) "
                "VALUES (?, ?) ON CONFLICT(user_id) DO UPDATE SET requested_at=excluded.requested_at",
                (user_id, now.isoformat()),
            )
        return True

    def activate_password_reset(self, user_id: str, token: str) -> None:
        now_text = self.now().isoformat()
        with self.connection:
            updated = self.connection.execute(
                "UPDATE auth_users SET password_hash=?, must_change_password=1, "
                "updated_at=? WHERE id=? AND active=1",
                (self.hasher.hash(token), now_text, user_id),
            )
            if updated.rowcount != 1:
                raise ValueError("The account is no longer available.")
            self.connection.execute(
                "DELETE FROM auth_sessions WHERE user_id=?", (user_id,)
            )
        self.audit(
            user_id, "password_reset_token_issued", "user", user_id, {}
        )

    def profile_for_viewer(self, user_id: str, viewer_id: str) -> dict:
        profile_data = self.get_profile(user_id)
        if user_id == viewer_id:
            return profile_data
        return {
            "profile": {
                field: value
                for field, value in profile_data["profile"].items()
                if profile_data["visibility"][field]
            },
            "visibility": None,
        }

    def update_profile(
        self, user_id: str, profile: dict, visibility: dict | None = None
    ) -> dict:
        current = self.get_profile(user_id)
        if not isinstance(profile, dict):
            raise ValueError("Profile data must be an object.")
        unknown = set(profile) - set(self.PROFILE_FIELDS)
        if unknown:
            raise ValueError(f"Unsupported profile field: {sorted(unknown)[0]}")
        merged = {**current["profile"], **profile}
        normalized_profile = self.validate_profile(merged)
        normalized_visibility = self.validate_profile_visibility(
            current["visibility"] if visibility is None else visibility
        )
        with self.connection:
            self.connection.execute(
                "UPDATE auth_users SET profile_json=?, profile_visibility_json=?, "
                "updated_at=? WHERE id=?",
                (
                    json.dumps(normalized_profile, sort_keys=True),
                    json.dumps(normalized_visibility, sort_keys=True),
                    self.now().isoformat(),
                    user_id,
                ),
            )
        self.audit(
            user_id, "profile_updated", "user", user_id,
            {"fields": sorted(profile), "visibility_updated": visibility is not None},
        )
        return {"profile": normalized_profile, "visibility": normalized_visibility}

    @staticmethod
    def public_user(user: sqlite3.Row | dict | None) -> dict:
        if user is None:
            raise RuntimeError("The user record disappeared unexpectedly.")
        keys = user.keys() if hasattr(user, "keys") else user
        permissions_text = user["permissions_json"] if "permissions_json" in keys else "{}"
        permissions = json.loads(permissions_text or "{}")
        if not isinstance(permissions, dict):
            raise RuntimeError("The user's permission data is invalid.")
        manager_id = user["manager_id"] if "manager_id" in keys else None
        presence = (
            user["current_presence"]
            if "current_presence" in keys
            else user["presence_status"]
            if "presence_status" in keys
            else "online"
        )
        root_manager = user["role"] == "manager" and manager_id is None
        effective_permissions = (
            manager_permissions() if root_manager else default_user_permissions()
        )
        if root_manager:
            return {
                "id": user["id"],
                "username": user["username"],
                "role": user["role"],
                "presence": presence,
                "manager_id": manager_id,
                "is_root_manager": True,
                "active": bool(user["active"]),
                "must_change_password": bool(user["must_change_password"]),
                "permission_template_id": user["permission_template_id"],
                "created_at": user["created_at"],
                "updated_at": user["updated_at"],
                "last_login_at": user["last_login_at"],
                "permissions": effective_permissions,
            }
        for section, actions in permissions.items():
            if section == "admin":
                if not isinstance(actions, dict):
                    raise RuntimeError("The user's permission data is invalid.")
                for permission, enabled in actions.items():
                    if permission not in ADMIN_PERMISSIONS or type(enabled) is not bool:
                        raise RuntimeError("The user's permission data is invalid.")
                    if enabled:
                        for action in ADMIN_PERMISSION_ACTIONS[permission]:
                            effective_permissions["admin_actions"][permission][action] = True
                continue
            if section == "admin_actions":
                if not isinstance(actions, dict):
                    raise RuntimeError("The user's permission data is invalid.")
                for capability, capability_actions in actions.items():
                    if (
                        capability not in ADMIN_PERMISSION_ACTIONS
                        or not isinstance(capability_actions, dict)
                        or set(capability_actions) - set(ADMIN_PERMISSION_ACTIONS[capability])
                    ):
                        raise RuntimeError("The user's permission data is invalid.")
                    for action, enabled in capability_actions.items():
                        if type(enabled) is not bool:
                            raise RuntimeError("The user's permission data is invalid.")
                        effective_permissions["admin_actions"][capability][action] = enabled
                continue
            if section not in effective_permissions or not isinstance(actions, dict):
                raise RuntimeError("The user's permission data is invalid.")
            if set(actions) - set(effective_permissions[section]):
                raise RuntimeError("The user's permission data contains an unknown permission.")
            effective_permissions[section].update(actions)
        for capability, actions in effective_permissions["admin_actions"].items():
            effective_permissions["admin"][capability] = any(actions.values())
        return {
            "id": user["id"],
            "username": user["username"],
            "role": user["role"],
            "presence": presence,
            "manager_id": manager_id,
            "is_root_manager": root_manager,
            "active": bool(user["active"]),
            "must_change_password": bool(user["must_change_password"]),
            "permission_template_id": user["permission_template_id"],
            "created_at": user["created_at"],
            "updated_at": user["updated_at"],
            "last_login_at": user["last_login_at"],
            "permissions": effective_permissions,
        }

    @staticmethod
    def validate_permissions(permissions: dict) -> dict:
        if not isinstance(permissions, dict):
            raise ValueError("Permissions must be an object.")
        normalized = {
            **{
                entity: {action: False for action in ENTITY_ACTIONS}
                for entity in ENTITY_PERMISSIONS
            },
            "admin": {permission: False for permission in ADMIN_PERMISSIONS},
            "admin_actions": _admin_actions(),
        }
        for section, actions in permissions.items():
            if section not in normalized or not isinstance(actions, dict):
                raise ValueError(f"Unsupported permission group: {section}")
            if section == "admin_actions":
                for capability, capability_actions in actions.items():
                    if (
                        capability not in ADMIN_PERMISSION_ACTIONS
                        or not isinstance(capability_actions, dict)
                    ):
                        raise ValueError(f"Invalid permission group: {section}.{capability}")
                    for action, enabled in capability_actions.items():
                        if (
                            action not in ADMIN_PERMISSION_ACTIONS[capability]
                            or type(enabled) is not bool
                        ):
                            raise ValueError(
                                f"Invalid permission: {section}.{capability}.{action}"
                            )
                        normalized[section][capability][action] = enabled
                continue
            for action, enabled in actions.items():
                if action not in normalized[section] or type(enabled) is not bool:
                    raise ValueError(f"Invalid permission: {section}.{action}")
                normalized[section][action] = enabled
        for entity in LINKABLE_ENTITY_TYPES:
            if "link" not in permissions.get(entity, {}):
                normalized[entity]["link"] = normalized[entity]["read"]
        return normalized

    def _permissions_within_actor(
        self, permissions: dict, actor_id: str | None
    ) -> bool:
        if actor_id is None:
            return True
        actor = self.public_user(self.get_user(actor_id))
        if actor["is_root_manager"]:
            return True
        ceiling = actor["permissions"]
        for group, actions in permissions.items():
            if group == "admin":
                continue
            if group == "admin_actions":
                for capability, capability_actions in actions.items():
                    for action, enabled in capability_actions.items():
                        if enabled and not ceiling["admin_actions"][capability].get(action):
                            return False
            else:
                for action, enabled in actions.items():
                    if enabled and not ceiling[group].get(action):
                        return False
        for capability, enabled in permissions["admin"].items():
            if enabled and not all(
                ceiling["admin_actions"][capability].values()
            ):
                return False
        return True

    def _record_failed_login(self, username: str, client_ip: str) -> None:
        key = hashlib.sha256(
            f"{username.strip().casefold()}|{client_ip}".encode("utf-8")
        ).hexdigest()
        now = self.now()
        row = self.connection.execute(
            "SELECT failure_count, first_failure_at FROM auth_login_failures "
            "WHERE username_key=?",
            (key,),
        ).fetchone()
        first = datetime.fromisoformat(row["first_failure_at"]) if row else now
        count = int(row["failure_count"]) + 1 if row else 1
        if now - first > timedelta(minutes=self.LOCKOUT_MINUTES):
            first, count = now, 1
        locked_until = (
            (now + timedelta(minutes=self.LOCKOUT_MINUTES)).isoformat()
            if count >= self.FAILED_ATTEMPT_LIMIT else None
        )
        with self.connection:
            self.connection.execute(
                "INSERT INTO auth_login_failures "
                "(username_key, failure_count, first_failure_at, locked_until) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(username_key) DO UPDATE SET "
                "failure_count=excluded.failure_count, first_failure_at=excluded.first_failure_at, "
                "locked_until=excluded.locked_until",
                (key, count, first.isoformat(), locked_until),
            )

    def verify_credentials(
        self,
        username: str,
        password: str,
        client_ip: str = "",
        *,
        reject_active_session: bool = True,
    ) -> dict | None:
        now = self.now()
        key = hashlib.sha256(
            f"{username.strip().casefold()}|{client_ip}".encode("utf-8")
        ).hexdigest()
        failure = self.connection.execute(
            "SELECT locked_until FROM auth_login_failures WHERE username_key=?", (key,)
        ).fetchone()
        if failure and failure["locked_until"]:
            locked_until = datetime.fromisoformat(failure["locked_until"])
            if now < locked_until:
                self.hasher.verify(self._dummy_hash, password)
                return None

        user = self.connection.execute(
            "SELECT * FROM auth_users WHERE username=? COLLATE NOCASE", (username.strip(),)
        ).fetchone()
        password_hash = user["password_hash"] if user else self._dummy_hash
        valid = False
        try:
            valid = self.hasher.verify(password_hash, password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            valid = False
        if not user or not user["active"] or not valid:
            self._record_failed_login(username, client_ip)
            self.audit(
                None, "login_failed", "user", user["id"] if user else None,
                {"username": username.strip()},
            )
            return None

        if reject_active_session:
            now_text = now.isoformat()
            with self.connection:
                self.connection.execute(
                    "DELETE FROM auth_sessions WHERE expires_at<=? OR last_seen_at<=?",
                    (
                        now_text,
                        (now - timedelta(seconds=self.ACTIVE_SESSION_SECONDS)).isoformat(),
                    ),
                )
                existing_session = self.connection.execute(
                    "SELECT 1 FROM auth_sessions WHERE user_id=? LIMIT 1",
                    (user["id"],),
                ).fetchone()
            if existing_session is not None:
                self.audit(
                    user["id"], "login_blocked_active_session", "user", user["id"],
                    {"username": user["username"]},
                )
                raise ActiveSessionError(
                    "This account is already signed in on another client. "
                    "Sign out there before connecting here."
                )
        return self.public_user(user)

    def login(
        self, username: str, password: str, client_ip: str = ""
    ) -> tuple[str, dict] | None:
        verified_user = self.verify_credentials(
            username, password, client_ip, reject_active_session=False
        )
        if verified_user is None:
            return None
        if verified_user["must_change_password"]:
            self.audit(
                verified_user["id"], "login_password_reset_required", "user",
                verified_user["id"], {"username": verified_user["username"]},
            )
            raise PasswordResetRequiredError(
                "Password reset required. Set a new password to continue."
            )
        user = self.get_user(verified_user["id"])
        if user is None or not user["active"]:
            return None
        key = hashlib.sha256(
            f"{username.strip().casefold()}|{client_ip}".encode("utf-8")
        ).hexdigest()
        now = self.now()
        now_text = now.isoformat()
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
        self.session_hours = int(self.get_settings().get("session_hours", self.SESSION_HOURS))
        expires = (now + timedelta(hours=self.session_hours)).isoformat()
        active_session = False
        reset_required = False
        complexity_required_reset = False
        account_active = True
        with self.connection:
            current_state = self.connection.execute(
                "SELECT active, must_change_password FROM auth_users WHERE id=?",
                (user["id"],),
            ).fetchone()
            if current_state is None or not current_state["active"]:
                account_active = False
            elif current_state["must_change_password"]:
                reset_required = True
            else:
                policy = self.connection.execute(
                    "SELECT value_json FROM manager_settings "
                    "WHERE key='require_complex_passwords'"
                ).fetchone()
                if policy and json.loads(policy["value_json"]):
                    try:
                        self.validate_password(password, require_complex=True)
                    except ValueError:
                        self.connection.execute(
                            "UPDATE auth_users SET must_change_password=1, "
                            "updated_at=? WHERE id=?",
                            (now_text, user["id"]),
                        )
                        self.connection.execute(
                            "DELETE FROM auth_sessions WHERE user_id=?", (user["id"],)
                        )
                        reset_required = True
                        complexity_required_reset = True
                if not reset_required:
                    self.connection.execute(
                        "DELETE FROM auth_sessions WHERE expires_at<=? OR last_seen_at<=?",
                        (
                            now_text,
                            (
                                now - timedelta(seconds=self.ACTIVE_SESSION_SECONDS)
                            ).isoformat(),
                        ),
                    )
                    existing_session = self.connection.execute(
                        "SELECT 1 FROM auth_sessions WHERE user_id=? LIMIT 1",
                        (user["id"],),
                    ).fetchone()
                    if existing_session is not None:
                        active_session = True
                    else:
                        self.connection.execute(
                            "INSERT INTO auth_sessions "
                            "(token_hash, user_id, created_at, expires_at, last_seen_at, "
                            "presence_status) VALUES (?, ?, ?, ?, ?, ?)",
                            (
                                token_hash, user["id"], now_text, expires, now_text,
                                user["presence_status"],
                            ),
                        )
                        self.connection.execute(
                            "UPDATE auth_users SET last_login_at=?, updated_at=? WHERE id=?",
                            (now_text, now_text, user["id"]),
                        )
                        self.connection.execute(
                            "DELETE FROM auth_login_failures WHERE username_key=?", (key,)
                        )
        if not account_active:
            return None
        if reset_required:
            if complexity_required_reset:
                self.audit(
                    None, "user_password_reset_required", "user", user["id"],
                    {"username": user["username"], "reason": "complexity"},
                )
            else:
                self.audit(
                    user["id"], "login_password_reset_required", "user", user["id"],
                    {"username": user["username"]},
                )
            raise PasswordResetRequiredError(
                "Password reset required. Set a new password to continue."
            )
        if active_session:
            self.audit(
                user["id"], "login_blocked_active_session", "user", user["id"],
                {"username": user["username"]},
            )
            raise ActiveSessionError(
                "This account is already signed in on another client. "
                "Sign out there before connecting here."
            )
        self.audit(user["id"], "login_succeeded", "user", user["id"], {})
        current = self.get_user(user["id"])
        return token, self.public_user(current)

    def list_online_users(self, active_window_seconds: int = 90) -> list[dict]:
        now = self.now()
        now_text = now.isoformat()
        recent_since = (now - timedelta(seconds=active_window_seconds)).isoformat()
        rows = self.connection.execute(
            "SELECT u.id AS user_id, u.username, u.role, s.last_seen_at, "
            "s.expires_at, s.presence_status AS presence "
            "FROM auth_sessions s JOIN auth_users u ON u.id=s.user_id "
            "WHERE u.active=1 AND s.expires_at>? AND s.last_seen_at>=? "
            "ORDER BY u.username COLLATE NOCASE",
            (now_text, recent_since),
        ).fetchall()
        return [dict(row) for row in rows]

    def list_user_presence(self, active_window_seconds: int = 90) -> list[dict]:
        now = self.now()
        now_text = now.isoformat()
        recent_since = (
            now - timedelta(seconds=active_window_seconds)
        ).isoformat()
        rows = self.connection.execute(
            "SELECT u.id, u.username, u.role, "
            "COALESCE(s.presence_status, 'offline') AS presence "
            "FROM auth_users u LEFT JOIN auth_sessions s ON "
            "s.user_id=u.id AND s.expires_at>? AND s.last_seen_at>=? "
            "WHERE u.active=1 ORDER BY u.username COLLATE NOCASE",
            (now_text, recent_since),
        ).fetchall()
        return [dict(row) for row in rows]

    def list_mentionable_users(
        self, query: str = "", active_window_seconds: int = 90
    ) -> list[dict]:
        needle = query.strip().casefold()
        presence_by_id = {
            row["id"]: row["presence"]
            for row in self.list_user_presence(active_window_seconds)
        }
        rows = self.connection.execute(
            "SELECT u.id, u.username, u.role FROM auth_users u "
            "LEFT JOIN chat_preferences p ON p.user_id=u.id "
            "WHERE u.active=1 AND COALESCE(p.allow_mentions, 1)=1 "
            "ORDER BY u.username COLLATE NOCASE"
        ).fetchall()
        return [
            {
                **dict(row),
                "presence": presence_by_id.get(row["id"], "offline"),
            }
            for row in rows
            if needle in row["username"].casefold()
        ][:100]

    def search_users(
        self,
        query: str,
        active_window_seconds: int = 90,
        *,
        include_inactive: bool = False,
    ) -> list[dict]:
        needle = query.strip().casefold()
        if not needle:
            query = "*"
            needle = "*"
        presence_by_id = {
            row["id"]: row["presence"]
            for row in self.list_user_presence(active_window_seconds)
        }
        active_filter = "" if include_inactive else "WHERE active=1 "
        rows = self.connection.execute(
            "SELECT id, username, role, active FROM auth_users "
            f"{active_filter}ORDER BY username COLLATE NOCASE"
        ).fetchall()
        matches = []
        for row in rows:
            profile_data = self.get_profile(row["id"])
            visible_profile = {
                field: value
                for field, value in profile_data["profile"].items()
                if profile_data["visibility"][field] and value
            }
            searchable = [
                row["username"],
                visible_profile.get("first_name", ""),
                visible_profile.get("middle_name", ""),
                visible_profile.get("last_name", ""),
                visible_profile.get("email", ""),
                visible_profile.get("phone_prefix", ""),
                visible_profile.get("phone_number", ""),
            ]
            if needle != "*" and not any(
                needle in value.casefold() for value in searchable
            ):
                continue
            matches.append({
                "id": row["id"],
                "username": row["username"],
                "role": row["role"],
                "active": bool(row["active"]),
                "presence": presence_by_id.get(row["id"], "offline"),
                **visible_profile,
            })
            if len(matches) == 100:
                break
        return matches

    def set_presence(
        self, token: str, presence: str, *, persist: bool = True
    ) -> None:
        if presence not in self.PRESENCE_STATUSES:
            raise ValueError("Choose Online, Offline, Away, or Do not disturb.")
        try:
            token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
        except UnicodeEncodeError as error:
            raise ValueError("Invalid session token.") from error
        now_text = self.now().isoformat()
        with self.connection:
            result = self.connection.execute(
                "UPDATE auth_sessions SET presence_status=?, last_seen_at=? "
                "WHERE token_hash=? AND expires_at>?",
                (presence, now_text, token_hash, now_text),
            )
            if result.rowcount == 1 and persist:
                self.connection.execute(
                    "UPDATE auth_users SET presence_status=? "
                    "WHERE id=(SELECT user_id FROM auth_sessions WHERE token_hash=?)",
                    (presence, token_hash),
                )
        if result.rowcount != 1:
            raise ValueError("The session is invalid or expired.")

    def resolve_session(self, token: str) -> dict | None:
        if not token or len(token) > 256:
            return None
        try:
            token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
        except UnicodeEncodeError:
            return None
        now_text = self.now().isoformat()
        row = self.connection.execute(
            "SELECT s.expires_at, s.last_seen_at, s.presence_status AS current_presence, "
            "u.id, u.username, u.role, u.manager_id, "
            "u.permissions_json, "
            "u.active, u.must_change_password, u.permission_template_id, "
            "u.presence_status, u.created_at, u.updated_at, "
            "u.last_login_at FROM auth_sessions s "
            "JOIN auth_users u ON u.id=s.user_id "
            "WHERE s.token_hash=?",
            (token_hash,),
        ).fetchone()
        if row is None or not row["active"]:
            return None
        now = self.now()
        last_seen = datetime.fromisoformat(row["last_seen_at"])
        if (
            datetime.fromisoformat(row["expires_at"]) <= now
            or last_seen
            <= now - timedelta(seconds=self.ACTIVE_SESSION_SECONDS)
        ):
            with self.connection:
                self.connection.execute(
                    "DELETE FROM auth_sessions WHERE token_hash=?", (token_hash,)
                )
            return None
        with self.connection:
            self.connection.execute(
                "UPDATE auth_sessions SET last_seen_at=? WHERE token_hash=?",
                (now_text, token_hash),
            )
        return self.public_user(row)

    def logout(self, token: str, actor_id: str | None) -> None:
        try:
            token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
        except UnicodeEncodeError as error:
            raise ValueError("Invalid session token.") from error
        with self.connection:
            self.connection.execute(
                "DELETE FROM auth_sessions WHERE token_hash=?", (token_hash,)
            )
        self.audit(actor_id, "logout", "user", actor_id, {})

    def clear_sessions_for_stopped_server(self) -> int:
        with self.connection:
            cursor = self.connection.execute("DELETE FROM auth_sessions")
        count = cursor.rowcount
        if count:
            self.audit(
                None, "sessions_cleared_server_restart", "session", None,
                {"count": count},
            )
        return count

    def list_users(self, actor_id: str | None = None) -> list[dict]:
        actor = self.get_user(actor_id) if actor_id else None
        if actor is not None and actor["role"] == "manager" and actor["manager_id"] is None:
            rows = self.connection.execute(
                "SELECT id, username, role, manager_id, permissions_json, active, "
                "must_change_password, permission_template_id, created_at, "
                "updated_at, last_login_at FROM auth_users "
                "ORDER BY username COLLATE NOCASE"
            ).fetchall()
        elif actor is not None:
            rows = self.connection.execute(
                "SELECT id, username, role, manager_id, permissions_json, active, "
                "must_change_password, permission_template_id, created_at, "
                "updated_at, last_login_at FROM auth_users WHERE manager_id=? "
                "ORDER BY username COLLATE NOCASE",
                (actor_id,),
            ).fetchall()
        else:
            rows = self.connection.execute(
                "SELECT id, username, role, manager_id, permissions_json, active, "
                "must_change_password, permission_template_id, created_at, "
                "updated_at, last_login_at FROM auth_users "
                "ORDER BY username COLLATE NOCASE"
            ).fetchall()
        return [self.public_user(row) for row in rows]

    def user_actor_metadata(self, user_ids: list[str]) -> dict[str, dict[str, str]]:
        user_ids = list(dict.fromkeys(user_ids))
        if not user_ids:
            return {}
        placeholders = ",".join("?" for _ in user_ids)
        usernames = {
            row["id"]: row["username"]
            for row in self.connection.execute("SELECT id, username FROM auth_users")
        }
        metadata = {
            user_id: {"created_by": "System", "edited_by": "Not recorded"}
            for user_id in user_ids
        }
        rows = self.connection.execute(
            "SELECT entity_id, actor_id, action FROM manager_audit "
            "WHERE entity_type='user' AND entity_id IN (" + placeholders + ") "
            "AND action IN ('user_created', 'user_updated', "
            "'user_password_reset_required', 'password_changed', "
            "'password_reset_completed') ORDER BY id",
            user_ids,
        )
        for row in rows:
            user_id = row["entity_id"]
            if user_id not in metadata:
                continue
            actor_name = (
                usernames.get(row["actor_id"], "Unknown")
                if row["actor_id"] else "System"
            )
            key = (
                "created_by" if row["action"] == "user_created" else "edited_by"
            )
            if key == "created_by":
                if metadata[user_id][key] == "System":
                    metadata[user_id][key] = actor_name
            else:
                metadata[user_id][key] = actor_name
        return metadata

    def can_manage_user(self, actor_id: str, target_id: str) -> bool:
        actor = self.get_user(actor_id)
        target = self.get_user(target_id)
        if actor is None or target is None or actor_id == target_id:
            return False
        return (
            actor["role"] == "manager"
            and actor["manager_id"] is None
        ) or target["manager_id"] == actor_id

    def delete_user(self, user_id: str, actor_id: str) -> None:
        if user_id == actor_id:
            raise ValueError("You cannot delete your own account.")
        target = self.get_user(user_id)
        if target is None:
            raise ValueError("User does not exist.")
        if target["role"] == "manager" and target["manager_id"] is None:
            raise ValueError("The main manager account cannot be deleted.")
        if not self.can_manage_user(actor_id, user_id):
            raise ValueError("You cannot delete this account.")
        username = target["username"]
        with self.connection:
            self.connection.execute("DELETE FROM auth_users WHERE id=?", (user_id,))
        self.audit(
            actor_id, "user_deleted", "user", user_id, {"username": username}
        )

    def update_user(
        self, user_id: str, *, role: str | None = None, active: bool | None = None,
        actor_id: str, permissions: dict | None = None,
        permission_template_id: str | None = None,
    ) -> dict:
        current = self.get_user(user_id)
        if current is None:
            raise ValueError("User does not exist.")
        if current["role"] == "manager" and current["manager_id"] is None:
            raise ValueError("The server manager account cannot be changed.")
        if not self.can_manage_user(actor_id, user_id):
            raise ValueError("You cannot manage this account.")
        new_role = role or current["role"]
        new_active = bool(current["active"]) if active is None else active
        if new_role not in {"manager", "user"}:
            raise ValueError("Role must be 'manager' or 'user'.")
        if new_role == "manager" and current["role"] != "manager":
            raise ValueError("Only the main manager may assign the manager role.")
        if current["role"] == "manager" and actor_id != current["manager_id"]:
            actor = self.get_user(actor_id)
            if actor is None or actor["manager_id"] is not None:
                raise ValueError("You cannot manage this manager account.")
        if permissions is not None and permission_template_id is not None:
            raise ValueError("Choose either a rule set or custom rules.")
        if permission_template_id is not None:
            template = self.get_permission_template(permission_template_id)
            if template is None or template["role"] != new_role:
                raise ValueError("The selected rule set does not exist.")
            new_permissions = template["permissions"]
            new_template_id = permission_template_id
        elif permissions is not None:
            new_permissions = self.validate_permissions(permissions)
            new_template_id = None
        else:
            new_permissions = None
            new_template_id = current["permission_template_id"]
        if new_permissions is not None and not self._permissions_within_actor(
            new_permissions, actor_id
        ):
            raise ValueError("You cannot grant permissions you do not have.")
        if user_id == actor_id and current["role"] != "manager" and new_permissions is not None:
            raise ValueError("You cannot change your own permissions.")
        if user_id == actor_id and (
            new_role != current["role"] or not new_active
        ):
            raise ValueError("You cannot change your own role or disable your account.")
        now = self.now().isoformat()
        with self.connection:
            self.connection.execute(
                "UPDATE auth_users SET role=?, active=?, permissions_json=COALESCE(?, "
                "permissions_json), permission_template_id=?, updated_at=? WHERE id=?",
                (
                    new_role, int(new_active),
                    json.dumps(new_permissions, sort_keys=True)
                    if new_permissions is not None else None,
                    new_template_id, now, user_id,
                ),
            )
            if not new_active:
                self.connection.execute(
                    "DELETE FROM auth_sessions WHERE user_id=?", (user_id,)
                )
        self.audit(
            actor_id, "user_updated", "user", user_id,
            {
                "role": new_role, "active": new_active,
                "permissions_updated": new_permissions is not None,
                "permission_template_id": new_template_id,
            },
        )
        return self.public_user(self.get_user(user_id))

    def list_permission_templates(
        self, role: str | None = None, actor_id: str | None = None
    ) -> list[dict]:
        if role is not None and role not in {"manager", "user"}:
            raise ValueError("Role must be 'manager' or 'user'.")
        actor = self.get_user(actor_id) if actor_id else None
        conditions = []
        params: list[str] = []
        if role is not None:
            conditions.append("role=?")
            params.append(role)
        if actor is not None and not (
            actor["role"] == "manager" and actor["manager_id"] is None
        ):
            conditions.append("(manager_id=? OR manager_id=?)")
            params.extend((actor_id, actor["manager_id"] or ""))
        query = (
            "SELECT id, name, permissions_json, role, manager_id, created_by, "
            "created_at, updated_at FROM permission_templates"
            + (f" WHERE {' AND '.join(conditions)}" if conditions else "")
            + " ORDER BY name COLLATE NOCASE"
        )
        rows = self.connection.execute(query, params).fetchall()
        actor_public = self.public_user(actor) if actor is not None else None
        templates = [
            template for template in ({
                **{key: row[key] for key in (
                    "id", "name", "role", "manager_id",
                    "created_by", "created_at", "updated_at",
                )},
                "permissions": json.loads(row["permissions_json"]),
            }
            for row in rows
            if actor_public is None or self._permissions_within_actor(
                json.loads(row["permissions_json"]), actor_id
            ))
        ]
        templates = self.enrich_permission_template_metadata(templates)
        templates.extend(builtin_permission_templates(role))
        return sorted(
            templates,
            key=lambda template: (
                not template.get("is_builtin", False),
                template["name"].casefold(),
            ),
        )

    def enrich_permission_template_metadata(
        self, templates: list[dict]
    ) -> list[dict]:
        if not templates:
            return templates
        template_ids = [str(template["id"]) for template in templates]
        placeholders = ",".join("?" for _ in template_ids)
        usernames = {
            row["id"]: row["username"]
            for row in self.connection.execute("SELECT id, username FROM auth_users")
        }
        edited_by: dict[str, str] = {}
        rows = self.connection.execute(
            "SELECT entity_id, actor_id FROM manager_audit "
            "WHERE entity_type='permission_template' "
            "AND action='permission_template_updated' "
            f"AND entity_id IN ({placeholders}) ORDER BY id",
            template_ids,
        )
        for row in rows:
            edited_by[row["entity_id"]] = (
                usernames.get(row["actor_id"], "Unknown")
                if row["actor_id"] else "System"
            )
        for template in templates:
            creator_id = template.get("created_by")
            template["created_by"] = (
                usernames.get(creator_id, "Unknown") if creator_id else "System"
            )
            template["edited_by"] = edited_by.get(
                str(template["id"]), "Not recorded"
            )
        return templates

    def get_permission_template(
        self, template_id: str, role: str | None = None,
        manager_id: str | None = None,
    ) -> dict | None:
        builtin = next(
            (
                template for template in builtin_permission_templates()
                if template["id"] == template_id
            ),
            None,
        )
        if builtin is not None:
            if role is not None and builtin["role"] != role:
                return None
            return builtin
        row = self.connection.execute(
            "SELECT id, name, permissions_json, role, manager_id, created_by, "
            "created_at, updated_at "
            "FROM permission_templates WHERE id=?",
            (template_id,),
        ).fetchone()
        if row is None:
            return None
        if role is not None and row["role"] != role:
            return None
        if manager_id is not None and row["manager_id"] not in {
            manager_id,
            self.get_user(manager_id)["manager_id"]
            if self.get_user(manager_id) is not None else None,
        }:
            return None
        template = {
            "id": row["id"],
            "name": row["name"],
            "role": row["role"],
            "manager_id": row["manager_id"],
            "permissions": json.loads(row["permissions_json"]),
            "created_by": row["created_by"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
        return self.enrich_permission_template_metadata([template])[0]

    def save_permission_template(
        self, name: str, permissions: dict, actor_id: str,
        template_id: str | None = None, role: str = "user",
    ) -> dict:
        if not isinstance(name, str):
            raise ValueError("Template name must be text.")
        name = name.strip()
        if not 2 <= len(name) <= 64:
            raise ValueError("Template name must contain between 2 and 64 characters.")
        if template_id is not None and template_id.startswith("builtin-"):
            raise ValueError("Built-in rule sets cannot be edited.")
        if name.casefold() in {
            "read only", "full control", "no permissions"
        }:
            raise ValueError("That name is reserved for a built-in rule set.")
        if role not in {"manager", "user"}:
            raise ValueError("Role must be 'manager' or 'user'.")
        normalized = self.validate_permissions(permissions)
        if not self._permissions_within_actor(normalized, actor_id):
            raise ValueError("You cannot create a template with permissions you do not have.")
        now_text = self.now().isoformat()
        current_actor = self.get_user(actor_id)
        if current_actor is None:
            raise ValueError("The creating manager account does not exist.")
        if role == "manager" and not is_root_manager(self.public_user(current_actor)):
            raise ValueError("Only the main manager may create manager templates.")
        if template_id is None:
            template_id = str(uuid.uuid4())
            try:
                with self.connection:
                    self.connection.execute(
                        "INSERT INTO permission_templates "
                        "(id, name, permissions_json, role, manager_id, created_by, "
                        "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            template_id, name, json.dumps(normalized, sort_keys=True),
                            role, actor_id, actor_id, now_text, now_text,
                        ),
                    )
            except sqlite3.IntegrityError as error:
                raise ValueError("A rule set with that name already exists.") from error
            action = "permission_template_created"
        else:
            try:
                with self.connection:
                    updated = self.connection.execute(
                        "UPDATE permission_templates SET name=?, permissions_json=?, "
                        "role=?, updated_at=? WHERE id=? AND manager_id=?",
                        (
                            name, json.dumps(normalized, sort_keys=True),
                            role, now_text, template_id, actor_id,
                        ),
                    )
                    if updated.rowcount != 1:
                        raise ValueError("Rule set does not exist.")
            except sqlite3.IntegrityError as error:
                raise ValueError("A rule set with that name already exists.") from error
            action = "permission_template_updated"
        self.audit(
            actor_id, action, "permission_template", template_id, {"name": name}
        )
        template = self.get_permission_template(template_id, role)
        if template is None:
            raise RuntimeError("The rule set disappeared unexpectedly.")
        return template

    def delete_permission_template(self, template_id: str, actor_id: str) -> None:
        template = self.get_permission_template(template_id)
        actor = self.get_user(actor_id)
        if template is None:
            raise ValueError("Rule set does not exist.")
        if template.get("is_builtin"):
            raise ValueError("Built-in rule sets cannot be deleted.")
        if actor is None or (
            actor["role"] != "manager" or actor["manager_id"] is not None
        ) and template["manager_id"] != actor_id:
            raise ValueError("You cannot delete this rule set.")
        with self.connection:
            deleted = self.connection.execute(
                "DELETE FROM permission_templates WHERE id=?", (template_id,)
            )
            if deleted.rowcount != 1:
                raise ValueError("Rule set does not exist.")
            self.connection.execute(
                "UPDATE auth_users SET permission_template_id=NULL, updated_at=? "
                "WHERE permission_template_id=?",
                (self.now().isoformat(), template_id),
            )
        self.audit(
            actor_id, "permission_template_deleted", "permission_template",
            template_id, {},
        )

    def force_password_reset(self, user_id: str, actor_id: str) -> None:
        if user_id == actor_id:
            raise ValueError("You cannot require a password reset for your own account.")
        current = self.get_user(user_id)
        if current is None:
            raise ValueError("User does not exist.")
        with self.connection:
            self.connection.execute(
                "UPDATE auth_users SET must_change_password=1, updated_at=? WHERE id=?",
                (self.now().isoformat(), user_id),
            )
            self.connection.execute(
                "DELETE FROM auth_sessions WHERE user_id=?", (user_id,)
            )
        self.audit(
            actor_id, "user_password_reset_required", "user", user_id,
            {"username": current["username"]},
        )

    def complete_required_password_reset(
        self, username: str, current_password: str, new_password: str,
        client_ip: str = "",
    ) -> None:
        verified_user = self.verify_credentials(
            username, current_password, client_ip, reject_active_session=False
        )
        if verified_user is None:
            raise PermissionError("Invalid username or password.")
        if not verified_user["must_change_password"]:
            raise ValueError("A password reset is not required for this account.")
        self.validate_password(
            new_password,
            bool(self.get_settings().get("require_complex_passwords", False)),
        )
        current = self.get_user(verified_user["id"])
        if current is None:
            raise ValueError("User does not exist.")
        try:
            same_password = self.hasher.verify(
                current["password_hash"], new_password
            )
        except VerifyMismatchError:
            same_password = False
        if same_password:
            raise ValueError("Choose a new password different from the current password.")

        now_text = self.now().isoformat()
        key = hashlib.sha256(
            f"{username.strip().casefold()}|{client_ip}".encode("utf-8")
        ).hexdigest()
        with self.connection:
            changed = self.connection.execute(
                "UPDATE auth_users SET password_hash=?, must_change_password=0, "
                "updated_at=? WHERE id=? AND must_change_password=1",
                (self.hasher.hash(new_password), now_text, verified_user["id"]),
            )
            if changed.rowcount != 1:
                raise ValueError("A password reset is not required for this account.")
            self.connection.execute(
                "DELETE FROM auth_login_failures WHERE username_key=?", (key,)
            )
        self.audit(
            verified_user["id"], "password_reset_completed", "user",
            verified_user["id"], {},
        )

    def change_password(
        self, user_id: str, current_password: str, new_password: str, token: str,
    ) -> None:
        self.validate_password(
            new_password,
            bool(self.get_settings().get("require_complex_passwords", False)),
        )
        current = self.get_user(user_id)
        if current is None:
            raise ValueError("User does not exist.")
        try:
            valid = self.hasher.verify(current["password_hash"], current_password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            valid = False
        if not valid:
            raise ValueError("Current password is incorrect.")
        try:
            same_password = self.hasher.verify(
                current["password_hash"], new_password
            )
        except VerifyMismatchError:
            same_password = False
        if same_password:
            raise ValueError("Choose a new password different from the current password.")

        now_text = self.now().isoformat()
        token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
        with self.connection:
            self.connection.execute(
                "UPDATE auth_users SET password_hash=?, updated_at=? WHERE id=?",
                (self.hasher.hash(new_password), now_text, user_id),
            )
            self.connection.execute(
                "DELETE FROM auth_sessions WHERE user_id=? AND token_hash!=?",
                (user_id, token_hash),
            )
        self.audit(user_id, "password_changed", "user", user_id, {})

    def get_settings(self) -> dict:
        settings = {
            row["key"]: json.loads(row["value_json"])
            for row in self.connection.execute(
                "SELECT key, value_json FROM manager_settings ORDER BY key"
            )
        }
        if "telegram_bot_token" in settings:
            settings["telegram_bot_token_configured"] = bool(
                settings.pop("telegram_bot_token", "")
            )
            settings["telegram_bot_token"] = ""
        return settings

    def get_secret_setting(self, key: str) -> str:
        row = self.connection.execute(
            "SELECT value_json FROM manager_settings WHERE key=?",
            (key,),
        ).fetchone()
        if row is None:
            return ""
        try:
            value = json.loads(row["value_json"])
        except (json.JSONDecodeError, TypeError):
            return ""
        return value if isinstance(value, str) else ""

    def set_settings(self, values: dict, actor_id: str) -> dict:
        allowed = {
            "organization_name", "session_hours", "require_complex_passwords",
            "trash_retention_days", "refresh_rate_seconds",
            "login_attempt_limit", "lockout_minutes", "max_upload_mb",
            "audit_retention_days", "allow_public_registration", "require_mfa",
            "telegram_bot_token", "telegram_bot_username",
        }
        invalid = set(values) - allowed
        if invalid:
            raise ValueError(f"Unsupported setting: {sorted(invalid)[0]}")
        if "session_hours" in values and (
            type(values["session_hours"]) is not int
            or not 1 <= values["session_hours"] <= 24
        ):
            raise ValueError("Session duration must be from 1 to 24 hours.")
        if "organization_name" in values and (
            not isinstance(values["organization_name"], str)
            or len(values["organization_name"]) > 120
        ):
            raise ValueError("Organization name must be a string of at most 120 characters.")
        if "require_complex_passwords" in values and (
            type(values["require_complex_passwords"]) is not bool
        ):
            raise ValueError("Complex password requirement must be true or false.")
        if "trash_retention_days" in values and (
            type(values["trash_retention_days"]) is not int
            or not 1 <= values["trash_retention_days"] <= 3650
        ):
            raise ValueError("Trash retention must be from 1 to 3650 days.")
        integer_ranges = (
            ("refresh_rate_seconds", 5, 3600, "Refresh rate"),
            ("login_attempt_limit", 3, 100, "Login attempt limit"),
            ("lockout_minutes", 1, 1440, "Account lockout duration"),
            ("max_upload_mb", 1, 10240, "Maximum upload size"),
            ("audit_retention_days", 1, 3650, "Audit log retention"),
        )
        for key, minimum, maximum, label in integer_ranges:
            if key in values and (
                type(values[key]) is not int
                or not minimum <= values[key] <= maximum
            ):
                raise ValueError(
                    f"{label} must be from {minimum} to {maximum}."
                )
        for key in ("allow_public_registration", "require_mfa"):
            if key in values and type(values[key]) is not bool:
                raise ValueError(f"{key} must be true or false.")
        if "telegram_bot_token" in values:
            token = values["telegram_bot_token"]
            if not isinstance(token, str):
                raise ValueError("Telegram bot token must be a string.")
            if not token.strip():
                values.pop("telegram_bot_token")
            elif "telegram_bot_username" not in values:
                values["telegram_bot_username"] = ""
        if "telegram_bot_username" in values and (
            not isinstance(values["telegram_bot_username"], str)
            or len(values["telegram_bot_username"]) > 64
        ):
            raise ValueError(
                "Telegram bot username must be a string of at most 64 characters."
            )
        with self.connection:
            for key, value in values.items():
                self.connection.execute(
                    "INSERT INTO manager_settings (key, value_json) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                    (key, json.dumps(value)),
                )
        audit_values = dict(values)
        if "telegram_bot_token" in audit_values:
            audit_values["telegram_bot_token"] = "<redacted>"
        self.audit(
            actor_id, "settings_updated", "settings", None, audit_values
        )
        return self.get_settings()

    def audit(
        self, actor_id: str | None, action: str, entity_type: str | None,
        entity_id: str | None, details: dict,
    ) -> None:
        with self.connection:
            self.connection.execute(
                "INSERT INTO manager_audit "
                "(actor_id, action, entity_type, entity_id, details_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    actor_id, action, entity_type, entity_id,
                    json.dumps(details, sort_keys=True), self.now().isoformat(),
                ),
            )

    def list_audit(self, limit: int = 200, offset: int = 0) -> list[dict]:
        rows = self.connection.execute(
            "SELECT a.id, a.actor_id, u.username AS actor, a.action, a.entity_type, "
            "a.entity_id, a.details_json, a.created_at FROM manager_audit a "
            "LEFT JOIN auth_users u ON u.id=a.actor_id "
            "ORDER BY a.id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        return [
            {
                **dict(row),
                "details": json.loads(row["details_json"]),
            }
            for row in rows
        ]
