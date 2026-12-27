import argparse
import asyncio
import io
import getpass
import json
import logging
import mimetypes
import os
import re
import sqlite3
import shutil
import smtplib
import secrets
import tempfile
import time
import uuid
import urllib.parse
import urllib.request
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Literal

from .bootstrap import ensure_server_dependencies

ensure_server_dependencies()

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
import uvicorn

from .auth_store import (
    ActiveSessionError,
    AuthStore,
    LINKABLE_ENTITY_TYPES,
    PasswordResetRequiredError,
    is_root_manager,
)
from .database import Database


AUTH_DB_ENV = "LABMANAGER_AUTH_DB"
LAB_DB_ENV = "LABMANAGER_LAB_DB"
UNPROCESSABLE_STATUS = getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422)
bearer_scheme = HTTPBearer(auto_error=False)


def default_auth_path() -> Path:
    return Path(os.environ.get(AUTH_DB_ENV, Path.home() / ".labmanager" / "auth.sqlite3"))


def default_lab_path() -> Path:
    return Path(os.environ.get(LAB_DB_ENV, Path.home() / ".labmanager" / "lab.sqlite3"))


def get_auth_store(request: Request):
    store = AuthStore(request.app.state.auth_path)
    try:
        yield store
    finally:
        store.close()


def get_database(request: Request):
    database = Database(str(request.app.state.lab_path))
    try:
        yield database
    finally:
        database.close()


class NetworkActivityCounters:
    def __init__(self) -> None:
        self.uploaded_bytes = 0
        self.downloaded_bytes = 0

    def snapshot(self) -> dict[str, int]:
        return {
            "uploaded_bytes": self.uploaded_bytes,
            "downloaded_bytes": self.downloaded_bytes,
        }


class NetworkActivityMiddleware:
    def __init__(self, app: Any, counters: NetworkActivityCounters) -> None:
        self.app = app
        self.counters = counters

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Any,
        send: Any,
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def count_received() -> dict[str, Any]:
            message = await receive()
            if message["type"] == "http.request":
                self.counters.downloaded_bytes += len(
                    message.get("body", b"")
                )
            return message

        async def count_sent(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.body":
                self.counters.uploaded_bytes += len(
                    message.get("body", b"")
                )
            await send(message)

        await self.app(scope, count_received, count_sent)


def send_account_token_email(
    config_path: Path | None,
    recipient: str,
    username: str,
    token: str,
    *,
    password_reset: bool,
) -> tuple[bool, str | None]:
    if config_path is None or not config_path.is_file():
        return False, "Server email is not configured; provide the token manually."
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError("Could not read the server email configuration.") from error
    smtp_host = config.get("smtp_host", "")
    sender = config.get("smtp_sender", "")
    if not smtp_host or not sender:
        return False, "Server email is not configured; provide the token manually."
    port = config.get("smtp_port", 587)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise RuntimeError("Configured email server port is invalid.")
    starttls = config.get("smtp_starttls", True)
    if type(starttls) is not bool:
        raise RuntimeError("Configured email STARTTLS value is invalid.")
    username_setting = config.get("smtp_username", "")
    password_environment = config.get(
        "smtp_password_environment", "LABMANAGER_SMTP_PASSWORD"
    )
    if username_setting and not starttls:
        raise RuntimeError("Authenticated email requires STARTTLS.")
    password = None
    if username_setting:
        if not isinstance(password_environment, str) or not password_environment:
            raise RuntimeError("Configured SMTP password environment variable is invalid.")
        password = os.environ.get(password_environment)
        if not password:
            return False, (
                f"SMTP password environment variable '{password_environment}' "
                "is not set; provide the token manually."
            )
    message = EmailMessage()
    message["Subject"] = (
        "Your LabManager password reset token"
        if password_reset else "Your LabManager sign-in token"
    )
    message["From"] = sender
    message["To"] = recipient
    if password_reset:
        message.set_content(
            f"Hello {username},\n\n"
            f"Your one-time LabManager password reset token is:\n\n{token}\n\n"
            "Enter this token as your password when signing in. "
            "You will then be asked to choose a new password."
        )
    else:
        message.set_content(
            f"Hello {username},\n\n"
            f"Your one-time LabManager sign-in token is:\n\n{token}\n\n"
            "You will be asked to change it the first time you sign in."
        )
    try:
        with smtplib.SMTP(smtp_host, port, timeout=15) as smtp:
            if starttls:
                smtp.starttls()
            if username_setting:
                smtp.login(username_setting, password)
            refused = smtp.send_message(message)
            if refused:
                return False, "Email recipient was rejected; provide the token manually."
    except (OSError, smtplib.SMTPException) as error:
        logging.warning("Could not deliver a LabManager sign-in token: %s", error)
        return False, "Email delivery failed; provide the token manually."
    return True, None


def send_initial_password_email(
    config_path: Path | None, recipient: str, username: str, token: str
) -> tuple[bool, str | None]:
    return send_account_token_email(
        config_path, recipient, username, token, password_reset=False
    )


def send_password_reset_email(
    config_path: Path | None, recipient: str, username: str, token: str
) -> tuple[bool, str | None]:
    return send_account_token_email(
        config_path, recipient, username, token, password_reset=True
    )


def current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    auth: AuthStore = Depends(get_auth_store),
) -> dict:
    if credentials is None or credentials.scheme.casefold() != "bearer":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Authentication required.")
    user = auth.resolve_session(credentials.credentials)
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session is invalid or expired.")
    return user


def manager_user(user: dict = Depends(current_user)) -> dict:
    if user["role"] != "manager":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Manager access is required.")
    return user


def enforce_permission(user: dict, group: str, action: str) -> None:
    if is_root_manager(user):
        return
    permissions = user.get("permissions", {})
    if group == "admin":
        if permissions.get("admin_actions", {}).get(action, {}).get("read", False):
            return
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "You do not have permission to do this.",
        )
    if not permissions.get(group, {}).get(action, False):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "You do not have permission to do this.",
        )


def enforce_revert_permission(user: dict, group: str) -> None:
    if is_root_manager(user):
        return
    permissions = user.get("permissions", {}).get(group, {})
    if not all(
        permissions.get(action, False)
        for action in ("revert", "edit", "history")
    ):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Reverting a version requires revert, edit, and history permissions.",
        )


def enforce_admin_permission(user: dict, capability: str, action: str) -> None:
    if is_root_manager(user):
        return
    if not user.get("permissions", {}).get("admin_actions", {}).get(
        capability, {}
    ).get(action, False):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "You do not have permission to do this.",
        )


def enforce_journal_access(
    database: Database, user: dict, journal_id: int, action: str
) -> dict:
    access = database.journal_access(journal_id, user["id"])
    if access is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Journal entry does not exist.")
    if access["owner"]:
        return access
    if user["role"] == "manager":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Journal entry does not exist.")
    if not user.get("permissions", {}).get("journal", {}).get("read", False):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Journal read permission is required.")
    if not access["can_view"]:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Journal entry does not exist.")
    if action == "edit":
        if not user.get("permissions", {}).get("journal", {}).get("edit", False):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Journal edit permission is required.")
        if not access["can_edit"]:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Journal edit access was not shared.")
    return access


def enforce_journal_owner(
    database: Database, user: dict, journal_id: int
) -> None:
    access = database.journal_access(journal_id, user["id"])
    if access is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Journal entry does not exist.")
    if not access["owner"]:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Only the journal creator can manage its sharing or archive it.",
        )


def enforce_chat_access(auth: AuthStore, user: dict, room_id: str) -> sqlite3.Row:
    room = auth.connection.execute(
        "SELECT * FROM chat_rooms WHERE id=?", (room_id,)
    ).fetchone()
    if room is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Chat not found.")
    member = auth.connection.execute(
        "SELECT 1 FROM chat_members WHERE room_id=? AND user_id=?",
        (room_id, user["id"]),
    ).fetchone()
    if not room["is_public"] and member is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Chat not found.")
    if not user.get("permissions", {}).get("chat", {}).get("read", False):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Chat access is not permitted.")
    return room


def chat_mute_state(
    auth: AuthStore, room_id: str, user_id: str
) -> tuple[bool, str | None]:
    row = auth.connection.execute(
        "SELECT muted_until FROM chat_mutes WHERE room_id=? AND user_id=?",
        (room_id, user_id),
    ).fetchone()
    if row is None:
        return False, None
    muted_until = row["muted_until"]
    if muted_until is None:
        return True, None
    if datetime.fromisoformat(muted_until) <= datetime.now(timezone.utc):
        auth.connection.execute(
            "DELETE FROM chat_mutes WHERE room_id=? AND user_id=?",
            (room_id, user_id),
        )
        auth.connection.commit()
        return False, None
    return True, muted_until


def chat_member_capability(
    auth: AuthStore, room: sqlite3.Row, user_id: str, capability: str
) -> bool:
    if room["created_by"] == user_id:
        return True
    member = auth.connection.execute(
        f"SELECT {capability} FROM chat_members WHERE room_id=? AND user_id=?",
        (room["id"], user_id),
    ).fetchone()
    if member is None:
        return bool(room["is_public"] and capability == "can_send")
    return bool(member[capability])


def can_manage_chat_settings(user: dict, room: sqlite3.Row) -> bool:
    return room["created_by"] == user["id"] or bool(
        user.get("permissions", {})
        .get("admin_actions", {})
        .get("manage_chats", {})
        .get("edit", False)
    )


def chat_capability_allowances(user: dict) -> dict[str, bool]:
    chat_permissions = user.get("permissions", {}).get("chat", {})
    can_create = bool(chat_permissions.get("create", False))
    return {
        "can_send_allowed": can_create,
        "can_attach_files_allowed": can_create,
        "can_send_voice_messages_allowed": can_create,
        "can_invite_allowed": bool(chat_permissions.get("edit", False)),
        "can_manage_members_allowed": bool(chat_permissions.get("delete", False)),
    }


def normalize_chat_permissions(permissions: dict) -> dict[str, bool]:
    can_send = bool(permissions.get("can_send", True))
    can_attach_files = bool(
        permissions.get("can_attach_files")
        if permissions.get("can_attach_files") is not None
        else can_send
    )
    can_send_voice_messages = bool(
        permissions.get("can_send_voice_messages")
        if permissions.get("can_send_voice_messages") is not None
        else can_send
    )
    can_link = bool(permissions.get("can_link", False))
    can_manage_members = bool(permissions.get("can_manage_members", False))
    return {
        "can_send": can_send or can_attach_files
        or can_send_voice_messages or can_link,
        "can_attach_files": can_attach_files,
        "can_send_voice_messages": can_send_voice_messages,
        "can_invite": bool(permissions.get("can_invite", False))
        or can_manage_members,
        "can_manage_members": can_manage_members,
        "can_link": can_link,
    }


def builtin_chat_permission_templates() -> list[dict]:
    presets = []
    for slug, name, permissions in (
        (
            "read-only",
            "Read only",
            {
                "can_send": False,
                "can_attach_files": False,
                "can_send_voice_messages": False,
                "can_invite": False,
                "can_manage_members": False,
                "can_link": False,
            },
        ),
        (
            "text-only",
            "Text only",
            {
                "can_send": True,
                "can_attach_files": False,
                "can_send_voice_messages": False,
                "can_invite": False,
                "can_manage_members": False,
                "can_link": False,
            },
        ),
        (
            "participant",
            "Participant",
            {
                "can_send": True,
                "can_attach_files": True,
                "can_send_voice_messages": True,
                "can_invite": False,
                "can_manage_members": False,
                "can_link": False,
            },
        ),
        (
            "full-control",
            "Full control",
            {
                "can_send": True,
                "can_attach_files": True,
                "can_send_voice_messages": True,
                "can_invite": True,
                "can_manage_members": True,
                "can_link": True,
            },
        ),
    ):
        presets.append({
            "id": f"builtin-chat-{slug}",
            "name": name,
            "permissions": permissions,
            "created_at": "",
            "updated_at": "",
            "is_builtin": True,
        })
    return presets


def get_chat_permission_template(
    auth: AuthStore, template_id: str
) -> dict | None:
    builtin = next(
        (
            template for template in builtin_chat_permission_templates()
            if template["id"] == template_id
        ),
        None,
    )
    if builtin is not None:
        return builtin
    row = auth.connection.execute(
        "SELECT id, name, permissions_json, created_at, updated_at "
        "FROM chat_permission_templates WHERE id=?",
        (template_id,),
    ).fetchone()
    if row is None:
        return None
    return {
        "id": row["id"],
        "name": row["name"],
        "permissions": normalize_chat_permissions(
            json.loads(row["permissions_json"])
        ),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "is_builtin": False,
    }


def chat_permissions_from_payload(payload) -> dict[str, bool]:
    return normalize_chat_permissions(payload.model_dump())


def chat_permissions_within_account(
    permissions: dict[str, bool], account_permissions: dict
) -> bool:
    return (
        (permissions["can_send"] and not account_permissions.get("create"))
        or (
            permissions["can_attach_files"]
            and not account_permissions.get("create")
        )
        or (
            permissions["can_send_voice_messages"]
            and not account_permissions.get("create")
        )
        or (permissions["can_invite"] and not account_permissions.get("edit"))
        or (
            permissions["can_manage_members"]
            and not account_permissions.get("delete")
        )
        or (permissions["can_link"] and not account_permissions.get("create"))
    )


def chat_reference(
    database: Database, user: dict, kind: str | None, entity_id: int | None
) -> dict | None:
    if kind is None and entity_id is None:
        return None
    if kind not in ENTITY_TABLES or entity_id is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Choose a valid record to reference.",
        )
    if kind in LINKABLE_ENTITY_TYPES:
        enforce_permission(user, kind, "link")
    if kind == "journal":
        enforce_journal_access(database, user, entity_id, "read")
    else:
        enforce_permission(user, kind, "read")
    record = read_entity(database, kind, entity_id)
    entity = record.get("entity", record)
    return {
        "entity_type": kind, "entity_id": entity_id,
        "name": entity.get("name", entity.get("title", "Record")),
    }


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class PasswordResetRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    email: str = Field(min_length=3, max_length=254)


class CreateUserRequest(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str | None = Field(default=None, min_length=4, max_length=128)
    role: str = "user"
    permissions: dict[str, Any] | None = None
    permission_template_id: str | None = None
    profile: dict[str, Any] | None = None


class UpdateUserRequest(BaseModel):
    role: str | None = None
    active: bool | None = None
    permissions: dict[str, Any] | None = None
    permission_template_id: str | None = None


class UpdateProfileRequest(BaseModel):
    profile: dict[str, Any]
    visibility: dict[str, Any] | None = None


class PermissionTemplateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=64)
    permissions: dict[str, Any]
    role: str = "user"


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=4, max_length=128)


class PresenceRequest(BaseModel):
    status: str
    automatic: bool = False


class ChatPreferenceRequest(BaseModel):
    auto_accept_invites: bool | None = None
    allow_mentions: bool | None = None
    sticker_pack_urls: list[str] | None = Field(default=None, max_length=100)


def normalize_sticker_pack_urls(urls: list[str]) -> list[str]:
    normalized = []
    seen: set[str] = set()
    for url in urls:
        parsed = urllib.parse.urlsplit(url.strip())
        segments = parsed.path.strip("/").split("/")
        if (
            parsed.scheme != "https"
            or parsed.netloc.casefold() != "t.me"
            or parsed.query
            or parsed.fragment
            or len(segments) != 2
            or segments[0] != "addstickers"
            or re.fullmatch(r"[A-Za-z0-9_-]{2,128}", segments[1]) is None
        ):
            raise HTTPException(
                422,
                "Sticker packs must use a valid https://t.me/addstickers/ URL.",
            )
        pack_id = segments[1]
        key = pack_id.casefold()
        if key not in seen:
            seen.add(key)
            normalized.append(f"https://t.me/addstickers/{pack_id}")
    return normalized


def stored_sticker_pack_urls(value: str | None) -> list[str] | None:
    if value is None:
        return None
    try:
        urls = json.loads(value)
    except json.JSONDecodeError as error:
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "Saved sticker-pack preferences are invalid.",
        ) from error
    if not isinstance(urls, list) or any(
        not isinstance(url, str) for url in urls
    ):
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "Saved sticker-pack preferences are invalid.",
        )
    return urls


class ChatMuteRequest(BaseModel):
    duration: Literal["1h", "1d", "1w", "always", "unmute"]


class ChatArchiveRequest(BaseModel):
    archived: bool


class ChatReadRequest(BaseModel):
    message_id: int = Field(ge=0)


class CompletePasswordResetRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=4, max_length=128)


class JournalShareRequest(BaseModel):
    can_view: bool
    can_edit: bool


class ChatRoomRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    is_public: bool = False


class ChatMemberPermissionRequest(BaseModel):
    user_id: str = Field(min_length=1, max_length=64)
    can_send: bool
    can_attach_files: bool | None = None
    can_send_voice_messages: bool | None = None
    can_invite: bool
    can_manage_members: bool
    can_link: bool = False
    permission_template_id: str | None = None


class ChatSettingsRequest(BaseModel):
    members: list[ChatMemberPermissionRequest]


class ChatInvitationEditRequest(BaseModel):
    can_send: bool = True
    can_attach_files: bool | None = None
    can_send_voice_messages: bool | None = None
    can_invite: bool = False
    can_manage_members: bool = False
    can_link: bool = False
    permission_template_id: str | None = None
    expires_in: Literal["never", "1h", "1d", "1w"] = "never"


class ChatInvitationRequest(BaseModel):
    can_send: bool = True
    can_attach_files: bool | None = None
    can_send_voice_messages: bool | None = None
    can_invite: bool = False
    can_manage_members: bool = False
    can_link: bool = False
    permission_template_id: str | None = None
    expires_in: Literal["never", "1h", "1d", "1w"] = "never"


class ChatPermissionTemplateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=64)
    can_send: bool = True
    can_attach_files: bool | None = None
    can_send_voice_messages: bool | None = None
    can_invite: bool = False
    can_manage_members: bool = False
    can_link: bool = False


class ChatInlineReference(BaseModel):
    start: int = Field(ge=0, le=10000)
    end: int = Field(ge=1, le=10000)
    entity_type: str
    entity_id: int = Field(gt=0)


class ChatMessageRequest(BaseModel):
    content: str = Field(default="", max_length=10000)
    entity_type: str | None = None
    entity_id: int | None = None
    references: list[ChatInlineReference] = Field(default_factory=list)
    attachment_ids: list[int] = Field(default_factory=list)
    mention_ids: list[str] = Field(default_factory=list)
    sticker_pack: str | None = Field(default=None, max_length=128)
    sticker_emoji: str | None = Field(default=None, max_length=64)


class ChatScheduledMessageRequest(BaseModel):
    content: str = Field(min_length=1, max_length=10000)
    scheduled_at: datetime


ENTITY_TABLES = {
    "reagent": "reagents",
    "mixture": "mixtures",
    "protocol": "protocols",
    "inventory": "inventory_items",
    "journal": "journal_entries",
}
SYSTEM_COLUMNS = {"id", "created_at", "modified_at", "archived"}


def json_row(row: sqlite3.Row | None) -> dict | None:
    return dict(row) if row is not None else None


def read_entity(database: Database, kind: str, entity_id: int) -> dict:
    table = ENTITY_TABLES[kind]
    row = database.fetchone(f"SELECT * FROM {table} WHERE id=?", (entity_id,))
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Record not found.")
    if row["archived"]:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "Record is unavailable."
        )
    if kind in {"reagent", "mixture", "protocol"}:
        return database.capture_entity_snapshot(kind, entity_id)
    result = dict(row)
    if kind == "inventory":
        result["transactions"] = [
            dict(item) for item in database.fetchall(
                "SELECT transaction_type, delta, unit, reason, created_at "
                "FROM inventory_transactions WHERE inventory_id=? ORDER BY id",
                (entity_id,),
            )
        ]
    elif kind == "journal":
        result["references"] = [
            dict(item) for item in database.fetchall(
                "SELECT entity_type, entity_id, entity_name, entity_version, snapshot_json "
                "FROM journal_references WHERE journal_id=? ORDER BY entity_type",
                (entity_id,),
            )
        ]
    return result


def entity_actor_names(
    database: Database, auth: AuthStore, entity_type: str, entity_ids: list[int]
) -> dict[int, dict[str, str]]:
    if not entity_ids:
        return {}
    placeholders = ",".join("?" for _ in entity_ids)
    audit_rows = database.fetchall(
        "SELECT entity_id, actor_id, action FROM audit_log "
        f"WHERE entity_type=? AND action IN ('created', 'updated', 'stock_adjusted') "
        f"AND entity_id IN ({placeholders}) "
        "ORDER BY id",
        (entity_type, *entity_ids),
    )
    actor_by_entity: dict[int, dict[str, str | None]] = {
        entity_id: {"created_by": None, "edited_by": None}
        for entity_id in entity_ids
    }
    for row in audit_rows:
        entity_id = int(row["entity_id"])
        actor_id = row["actor_id"]
        if row["action"] == "created":
            if actor_by_entity[entity_id]["created_by"] is None:
                actor_by_entity[entity_id]["created_by"] = actor_id
        else:
            actor_by_entity[entity_id]["edited_by"] = actor_id
    usernames = {user["id"]: user["username"] for user in auth.list_users()}
    result = {}
    for entity_id in entity_ids:
        actors = actor_by_entity[entity_id]
        result[entity_id] = {
            "created_by": (
                usernames.get(actors["created_by"], "Unknown")
                if actors["created_by"] else "System"
            ),
            "edited_by": (
                usernames.get(actors["edited_by"], "Unknown")
                if actors["edited_by"] else "Not recorded"
            ),
        }
    return result


def can_view_creators(user: dict) -> bool:
    return user.get("role") == "manager" or bool(
        user.get("permissions", {}).get("admin", {}).get("view_tracking", False)
    )


def validate_references(
    database: Database, references: list[dict],
    allowed_archived: set[tuple[str, int]] | None = None,
) -> None:
    allowed_archived = allowed_archived or set()
    tables = {"reagent": "reagents", "mixture": "mixtures", "inventory": "inventory_items"}
    for reference in references:
        if not isinstance(reference, dict):
            raise ValueError("Each protocol reference must be an object.")
        entity_type = reference.get("entity_type")
        if not isinstance(entity_type, str) or entity_type not in tables:
            raise ValueError(f"Unsupported reference type: {entity_type}")
        raw_entity_id = reference.get("entity_id")
        if isinstance(raw_entity_id, bool) or not isinstance(raw_entity_id, (int, str)):
            raise ValueError("Protocol reference IDs must be integers.")
        try:
            entity_id = int(raw_entity_id)
        except ValueError as error:
            raise ValueError("Protocol reference IDs must be integers.") from error
        row = database.fetchone(
            f"SELECT archived FROM {tables[entity_type]} WHERE id=?",
            (entity_id,),
        )
        if row is None or (
            row["archived"] and (entity_type, entity_id) not in allowed_archived
        ):
            raise ValueError(f"Selected {entity_type} does not exist or is archived.")


def save_protocol(database: Database, entity_id: int | None, payload: dict) -> int:
    fields = (
        "name", "protocol_format", "description", "purpose", "materials", "equipment",
        "safety", "requires_booking", "estimated_duration", "difficulty", "author",
        "content", "tags",
    )
    name = str(payload.get("name", "")).strip()
    protocol_format = payload.get("protocol_format", "steps")
    if not name or not str(payload.get("description", "")).strip():
        raise ValueError("Protocol name and description are required.")
    if protocol_format not in {"steps", "markdown"}:
        raise ValueError("Protocol format must be 'steps' or 'markdown'.")
    references = payload.get("references", [])
    steps = payload.get("steps", [])
    if not isinstance(references, list) or not isinstance(steps, list):
        raise ValueError("Protocol steps and references must be lists.")
    if any(not isinstance(step, dict) for step in steps):
        raise ValueError("Each protocol step must be an object.")
    values = {key: payload.get(key) for key in fields}
    values["name"] = name
    values["protocol_format"] = protocol_format
    before = None
    allowed_archived: set[tuple[str, int]] = set()
    if entity_id is not None:
        row = database.fetchone("SELECT * FROM protocols WHERE id=? AND archived=0", (entity_id,))
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Protocol not found.")
        before = database.capture_entity_snapshot("protocol", entity_id)
        allowed_archived = {
            (reference["entity_type"], int(reference["entity_id"]))
            for reference in before.get("references", [])
        }
    validate_references(database, references, allowed_archived)
    if entity_id is None:
        placeholders = ", ".join("?" for _ in fields)
        cursor = database.execute(
            f"INSERT INTO protocols ({', '.join(fields)}) VALUES ({placeholders})",
            tuple(values[key] for key in fields),
        )
        entity_id = database.inserted_id(cursor)
        action = "created"
    else:
        database.create_protocol_version(entity_id)
        assignments = ", ".join(f"{key}=?" for key in fields)
        database.execute(
            f"UPDATE protocols SET {assignments}, version=version+1, "
            "modified_at=CURRENT_TIMESTAMP WHERE id=?",
            (*(values[key] for key in fields), entity_id),
        )
        action = "updated"

    database.execute("DELETE FROM protocol_steps WHERE protocol_id=?", (entity_id,))
    for step_number, step in enumerate(steps, 1):
        instructions = str(step.get("instructions", "")).strip()
        if instructions:
            database.execute(
                "INSERT INTO protocol_steps "
                "(protocol_id, step_number, instructions, equipment, requires_booking, duration, "
                "reagent_name, reagent_quantity, reagent_unit, temperature, quantity, notes, warnings) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    entity_id, step_number, instructions, step.get("equipment"),
                    step.get("requires_booking"), step.get("duration"),
                    step.get("reagent_name"), step.get("reagent_quantity"),
                    step.get("reagent_unit"), step.get("temperature"),
                    step.get("quantity"), step.get("notes"), step.get("warnings"),
                ),
            )
    database.replace_protocol_references(entity_id, references)
    database.audit(
        "protocol", entity_id, action, name,
        before=before, after=database.capture_entity_snapshot("protocol", entity_id),
    )
    return entity_id


def write_entity(database: Database, kind: str, entity_id: int | None, payload: dict) -> int:
    if not isinstance(payload, dict):
        raise ValueError("Request body must be an object.")
    if kind == "mixture":
        components = payload.get("components")
        if not isinstance(components, list):
            raise ValueError("Mixture components must be a list.")
        values = {key: value for key, value in payload.items() if key != "components"}
        return database.save_mixture(entity_id, values, components)
    if kind == "inventory":
        values = payload.get("values", payload)
        if not isinstance(values, dict):
            raise ValueError("Inventory values must be an object.")
        if entity_id is None:
            return database.create_inventory_item(values)
        database.update_inventory_item(entity_id, values)
        return entity_id
    if kind == "journal":
        return database.save_journal_entry(entity_id, payload)
    if kind == "protocol":
        return save_protocol(database, entity_id, payload)

    table = ENTITY_TABLES[kind]
    columns = {
        row["name"] for row in database.fetchall(f"PRAGMA table_info({table})")
    } - SYSTEM_COLUMNS - {"version"}
    values = {key: value for key, value in payload.items() if key in columns}
    if not str(values.get("name", "")).strip():
        raise ValueError("Reagent name is required.")
    if entity_id is None:
        keys = list(values)
        cursor = database.execute(
            f"INSERT INTO {table} ({', '.join(keys)}) "
            f"VALUES ({', '.join('?' for _ in keys)})",
            tuple(values[key] for key in keys),
        )
        entity_id = database.inserted_id(cursor)
        database.audit(
            kind, entity_id, "created", values["name"],
            after=database.snapshot_row(table, entity_id),
        )
    else:
        before_row = database.fetchone(f"SELECT * FROM {table} WHERE id=? AND archived=0", (entity_id,))
        if before_row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Reagent not found.")
        database.create_reagent_version(entity_id)
        keys = list(values)
        database.execute(
            f"UPDATE {table} SET "
            + ", ".join(f"{key}=?" for key in keys)
            + ", version=version+1, modified_at=CURRENT_TIMESTAMP WHERE id=?",
            (*(values[key] for key in keys), entity_id),
        )
        database.audit(
            kind, entity_id, "updated", values["name"],
            before=dict(before_row), after=database.snapshot_row(table, entity_id),
        )
    return entity_id


def deliver_due_scheduled_messages(auth_path: str | Path) -> int:
    auth = AuthStore(auth_path)
    delivered = 0
    try:
        now = auth.now()
        due = auth.connection.execute(
            "SELECT id, room_id, user_id, content FROM chat_scheduled_messages "
            "WHERE status='pending' "
            "AND datetime(scheduled_at)<=datetime(?) "
            "ORDER BY scheduled_at, created_at LIMIT 100",
            (now.isoformat(),),
        ).fetchall()
        for scheduled in due:
            with auth.connection:
                pending = auth.connection.execute(
                    "SELECT status FROM chat_scheduled_messages WHERE id=?",
                    (scheduled["id"],),
                ).fetchone()
                if pending is None or pending["status"] != "pending":
                    continue
                user_row = auth.connection.execute(
                    "SELECT * FROM auth_users WHERE id=?",
                    (scheduled["user_id"],),
                ).fetchone()
                room = auth.connection.execute(
                    "SELECT * FROM chat_rooms WHERE id=?",
                    (scheduled["room_id"],),
                ).fetchone()
                allowed = False
                if user_row is not None and room is not None and user_row["active"]:
                    user = auth.public_user(user_row)
                    allowed = (
                        user["permissions"].get("chat", {}).get("read", False)
                        and user["permissions"].get("chat", {}).get("create", False)
                        and chat_member_capability(
                            auth, room, scheduled["user_id"], "can_send"
                        )
                        and (
                            room["is_public"]
                            or auth.connection.execute(
                                "SELECT 1 FROM chat_members "
                                "WHERE room_id=? AND user_id=?",
                                (scheduled["room_id"], scheduled["user_id"]),
                            ).fetchone() is not None
                        )
                    )
                if not allowed:
                    auth.connection.execute(
                        "UPDATE chat_scheduled_messages SET status='cancelled' "
                        "WHERE id=? AND status='pending'",
                        (scheduled["id"],),
                    )
                    continue
                changed = auth.connection.execute(
                    "UPDATE chat_scheduled_messages SET status='sending' "
                    "WHERE id=? AND status='pending'",
                    (scheduled["id"],),
                )
                if changed.rowcount != 1:
                    continue
                cursor = auth.connection.execute(
                    "INSERT INTO chat_messages "
                    "(room_id, user_id, content, created_at) VALUES (?, ?, ?, ?)",
                    (
                        scheduled["room_id"], scheduled["user_id"],
                        scheduled["content"], auth.now().isoformat(),
                    ),
                )
                auth.connection.execute(
                    "UPDATE chat_scheduled_messages SET status='sent', "
                    "sent_message_id=? WHERE id=?",
                    (cursor.lastrowid, scheduled["id"]),
                )
                delivered += 1
        return delivered
    finally:
        auth.close()


async def _scheduled_message_worker(
    auth_path: str | Path, lab_path: str | Path
) -> None:
    logger = logging.getLogger(__name__)
    next_trash_sweep = 0.0
    while True:
        try:
            deliver_due_scheduled_messages(auth_path)
            if time.monotonic() >= next_trash_sweep:
                blocked_count = purge_expired_trash(auth_path, lab_path)
                if blocked_count:
                    logger.warning(
                        "%d expired Trash item(s) remain because of dependencies.",
                        blocked_count,
                    )
                next_trash_sweep = time.monotonic() + 3600
        except (OSError, RuntimeError, sqlite3.Error, ValueError):
            logger.exception("Could not process scheduled chat messages.")
        await asyncio.sleep(2)


def purge_expired_trash(auth_path: str | Path, lab_path: str | Path) -> int:
    auth = AuthStore(auth_path)
    try:
        database = Database(lab_path)
        try:
            retention_days = auth.get_settings().get("trash_retention_days", 30)
            blocked = database.purge_expired_trash(retention_days)
            return len(blocked)
        finally:
            database.close()
    finally:
        auth.close()


def create_app(
    auth_path: str | Path | None = None, lab_path: str | Path | None = None,
    config_path: str | Path | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        worker = asyncio.create_task(
            _scheduled_message_worker(app.state.auth_path, app.state.lab_path)
        )
        try:
            yield
        finally:
            worker.cancel()
            try:
                await worker
            except asyncio.CancelledError:
                pass

    app = FastAPI(
        title="LabManager API", version="1.0", lifespan=lifespan
    )
    network_activity = NetworkActivityCounters()
    app.state.network_activity = network_activity
    app.add_middleware(
        NetworkActivityMiddleware,
        counters=network_activity,
    )
    app.state.auth_path = Path(auth_path or default_auth_path())
    app.state.lab_path = Path(lab_path or default_lab_path())
    app.state.config_path = Path(config_path) if config_path is not None else None

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.post("/auth/login")
    def login(
        payload: LoginRequest, request: Request,
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        client_ip = request.client.host if request.client else ""
        try:
            result = auth.login(payload.username, payload.password, client_ip)
        except PasswordResetRequiredError as error:
            raise HTTPException(
                status.HTTP_428_PRECONDITION_REQUIRED, str(error)
            ) from error
        except ActiveSessionError as error:
            raise HTTPException(
                status.HTTP_409_CONFLICT, str(error)
            ) from error
        if result is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid username or password.")
        token, user = result
        return {
            "access_token": token,
            "token_type": "bearer",
            "expires_in": auth.session_hours * 3600,
            "user": user,
        }

    @app.post("/auth/password-reset/request")
    def request_password_reset(
        payload: PasswordResetRequest,
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        response = {
            "message": (
                "If the username and email match an active account, a reset "
                "token has been sent to its registered address. If it does "
                "not arrive, contact a server manager."
            )
        }
        target = auth.password_reset_target(payload.username, payload.email)
        if target is None or not auth.reserve_password_reset(target["id"]):
            return response
        token = secrets.token_urlsafe(24)
        try:
            sent, _notice = send_password_reset_email(
                app.state.config_path,
                target["email"],
                target["username"],
                token,
            )
        except RuntimeError as error:
            logging.exception("Could not send a LabManager password reset token.")
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Password recovery is unavailable. Contact a server manager.",
            ) from error
        if sent:
            auth.activate_password_reset(target["id"], token)
        return response

    @app.post("/auth/logout")
    def logout(
        credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        if credentials:
            auth.logout(credentials.credentials, user["id"])
        return {"status": "ok"}

    @app.get("/auth/me")
    def me(
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        user.update(auth.user_actor_metadata([user["id"]])[user["id"]])
        return user

    @app.get("/auth/profile")
    def own_profile(
        user: dict = Depends(current_user), auth: AuthStore = Depends(get_auth_store)
    ) -> dict:
        try:
            return auth.get_profile(user["id"])
        except ValueError as error:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from error

    @app.patch("/auth/profile")
    def update_own_profile(
        payload: UpdateProfileRequest, user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        try:
            return auth.update_profile(
                user["id"], payload.profile, payload.visibility
            )
        except ValueError as error:
            raise HTTPException(UNPROCESSABLE_STATUS, str(error)) from error

    @app.get("/api/users/{user_id}/profile")
    def view_user_profile(
        user_id: str, user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        target = auth.get_user(user_id)
        if target is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "User profile not found.")
        can_manage_users = user.get("permissions", {}).get(
            "admin_actions", {}
        ).get("manage_users", {}).get("read", False)
        try:
            profile = auth.profile_for_viewer(user_id, user["id"])
        except ValueError as error:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from error
        if (
            user["id"] != user_id
            and not can_manage_users
            and not any(profile["profile"].values())
        ):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This profile is not available.")
        return {
            "id": target["id"],
            "username": target["username"],
            "role": target["role"],
            **profile,
        }

    @app.post("/auth/heartbeat")
    def heartbeat(
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        return {
            "status": "ok",
            "user_id": user["id"],
            "server_time": auth.now().isoformat(),
            "timeout_seconds": auth.ACTIVE_SESSION_SECONDS,
        }

    @app.post("/auth/presence")
    def update_presence(
        payload: PresenceRequest,
        credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        if credentials is None:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED, "Authentication required."
            )
        try:
            auth.set_presence(
                credentials.credentials,
                payload.status,
                persist=not payload.automatic,
            )
        except ValueError as error:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, str(error)
            ) from error
        return {
            "status": payload.status,
            "user_id": user["id"],
            "automatic": payload.automatic,
        }

    @app.get("/auth/chat-preferences")
    def get_chat_preferences(
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        row = auth.connection.execute(
            "SELECT auto_accept_invites, allow_mentions, sticker_pack_urls "
            "FROM chat_preferences WHERE user_id=?",
            (user["id"],),
        ).fetchone()
        return {
            "auto_accept_invites": bool(row["auto_accept_invites"]) if row else False,
            "allow_mentions": bool(row["allow_mentions"]) if row else True,
            "sticker_pack_urls": (
                stored_sticker_pack_urls(row["sticker_pack_urls"])
                if row else None
            ),
        }

    @app.put("/auth/chat-preferences")
    def update_chat_preferences(
        payload: ChatPreferenceRequest,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        current = auth.connection.execute(
            "SELECT auto_accept_invites, allow_mentions, sticker_pack_urls "
            "FROM chat_preferences WHERE user_id=?",
            (user["id"],),
        ).fetchone()
        auto_accept = (
            payload.auto_accept_invites
            if payload.auto_accept_invites is not None
            else bool(current["auto_accept_invites"]) if current else False
        )
        allow_mentions = (
            payload.allow_mentions
            if payload.allow_mentions is not None
            else bool(current["allow_mentions"]) if current else True
        )
        sticker_pack_urls = (
            normalize_sticker_pack_urls(payload.sticker_pack_urls)
            if payload.sticker_pack_urls is not None
            else stored_sticker_pack_urls(
                current["sticker_pack_urls"] if current else None
            )
        )
        auth.connection.execute(
            "INSERT INTO chat_preferences "
            "(user_id, auto_accept_invites, allow_mentions, sticker_pack_urls) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(user_id) DO UPDATE SET "
            "auto_accept_invites=excluded.auto_accept_invites, "
            "allow_mentions=excluded.allow_mentions, "
            "sticker_pack_urls=excluded.sticker_pack_urls",
            (
                user["id"], int(auto_accept), int(allow_mentions),
                json.dumps(sticker_pack_urls) if sticker_pack_urls is not None
                else None,
            ),
        )
        auth.connection.commit()
        return {
            "auto_accept_invites": auto_accept,
            "allow_mentions": allow_mentions,
            "sticker_pack_urls": sticker_pack_urls,
        }

    @app.get("/api/users/presence")
    def user_presence(
        _user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> list[dict]:
        return auth.list_user_presence()

    @app.get("/api/users/mentionable")
    def mentionable_users(
        q: str = Query("", max_length=64),
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> list[dict]:
        enforce_permission(user, "chat", "read")
        return auth.list_mentionable_users(q)

    @app.get("/api/users/search")
    def search_users(
        q: str = Query("", min_length=0, max_length=128),
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> list[dict]:
        can_manage_users = user.get("permissions", {}).get(
            "admin_actions", {}
        ).get("manage_users", {}).get("read", False)
        return auth.search_users(q, include_inactive=can_manage_users)

    @app.get("/api/chats")
    def list_chats(
        archived: bool = Query(False),
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> list[dict]:
        enforce_permission(user, "chat", "read")
        rows = auth.connection.execute(
            "SELECT r.id, r.name, r.is_public, r.created_by, r.created_at, "
            "COALESCE((SELECT cr.last_read_message_id FROM chat_reads cr "
            "WHERE cr.room_id=r.id AND cr.user_id=?), 0) "
            "AS last_read_message_id, "
            "(SELECT COUNT(*) FROM chat_messages m WHERE m.room_id=r.id "
            "AND m.user_id!=? AND m.id>COALESCE((SELECT cr.last_read_message_id "
            "FROM chat_reads cr WHERE cr.room_id=r.id AND cr.user_id=?), 0)) "
            "AS unread_count, "
            "(SELECT COUNT(*) FROM chat_messages m WHERE m.room_id=r.id "
            "AND m.user_id!=? AND m.id>COALESCE((SELECT cr.last_read_message_id "
            "FROM chat_reads cr WHERE cr.room_id=r.id AND cr.user_id=?), 0) "
            "AND ((m.mention_all=1 AND COALESCE((SELECT "
            "cp.allow_mentions FROM chat_preferences cp WHERE "
            "cp.user_id=?), 1)=1) OR EXISTS (SELECT 1 "
            "FROM chat_message_mentions cm WHERE cm.message_id=m.id "
            "AND cm.user_id=?))) AS mention_count, "
            "(SELECT MAX(m.id) FROM chat_messages m WHERE m.room_id=r.id) "
            "AS latest_message_id, "
            "(SELECT u.username FROM chat_messages m "
            "JOIN auth_users u ON u.id=m.user_id WHERE m.room_id=r.id "
            "ORDER BY m.id DESC LIMIT 1) AS latest_sender, "
            "(SELECT ca.archived_at FROM chat_archives ca "
            "WHERE ca.room_id=r.id AND ca.user_id=?) AS archived_at, "
            "EXISTS (SELECT 1 FROM chat_archives ca "
            "WHERE ca.room_id=r.id AND ca.user_id=?) AS archived "
            "FROM chat_rooms r WHERE r.is_public=1 OR EXISTS "
            "(SELECT 1 FROM chat_members m WHERE m.room_id=r.id AND m.user_id=?) "
            "ORDER BY r.is_public DESC, r.name COLLATE NOCASE",
            (
                user["id"], user["id"], user["id"], user["id"],
                user["id"], user["id"], user["id"], user["id"], user["id"],
                user["id"],
            ),
        ).fetchall()
        chats = []
        for row in rows:
            chat = dict(row)
            chat["archived"] = bool(chat["archived"])
            if bool(chat["archived"]) != archived:
                continue
            muted, muted_until = chat_mute_state(
                auth, chat["id"], user["id"]
            )
            chat["muted"] = muted
            chat["muted_until"] = muted_until
            if muted or archived:
                chat["unread_count"] = 0
            if archived:
                chat["mention_count"] = 0
            chats.append(chat)
        return chats

    @app.post("/api/chats/{room_id}/mute")
    def set_chat_mute(
        room_id: str,
        payload: ChatMuteRequest,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_permission(user, "chat", "read")
        enforce_chat_access(auth, user, room_id)
        if payload.duration == "unmute":
            auth.connection.execute(
                "DELETE FROM chat_mutes WHERE room_id=? AND user_id=?",
                (room_id, user["id"]),
            )
            auth.connection.commit()
            return {"muted": False, "muted_until": None}
        now = datetime.now(timezone.utc).replace(microsecond=0)
        duration = {
            "1h": timedelta(hours=1),
            "1d": timedelta(days=1),
            "1w": timedelta(weeks=1),
        }.get(payload.duration)
        muted_until = (
            (now + duration).isoformat() if duration is not None else None
        )
        auth.connection.execute(
            "INSERT INTO chat_mutes (room_id, user_id, muted_until) "
            "VALUES (?, ?, ?) ON CONFLICT(room_id, user_id) "
            "DO UPDATE SET muted_until=excluded.muted_until",
            (room_id, user["id"], muted_until),
        )
        auth.connection.commit()
        return {"muted": True, "muted_until": muted_until}

    @app.put("/api/chats/{room_id}/archive")
    def set_chat_archive(
        room_id: str,
        payload: ChatArchiveRequest,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_permission(user, "chat", "read")
        enforce_chat_access(auth, user, room_id)
        if payload.archived:
            auth.connection.execute(
                "INSERT OR IGNORE INTO chat_archives "
                "(room_id, user_id, archived_at) VALUES (?, ?, ?)",
                (room_id, user["id"], datetime.now(timezone.utc).isoformat()),
            )
        else:
            auth.connection.execute(
                "DELETE FROM chat_archives WHERE room_id=? AND user_id=?",
                (room_id, user["id"]),
            )
        auth.connection.commit()
        return {"archived": payload.archived}

    @app.get("/api/chat-invitations")
    def list_chat_invitations(
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> list[dict]:
        enforce_permission(user, "chat", "read")
        now = datetime.now(timezone.utc).isoformat()
        auth.connection.execute(
            "DELETE FROM chat_invitations WHERE expires_at IS NOT NULL "
            "AND expires_at<=?",
            (now,),
        )
        auth.connection.commit()
        rows = auth.connection.execute(
            "SELECT i.room_id, r.name AS room_name, u.username AS invited_by, "
            "i.created_at, i.expires_at, i.permission_template_id, "
            "t.name AS rule_set_name FROM chat_invitations i "
            "JOIN chat_rooms r ON r.id=i.room_id "
            "LEFT JOIN auth_users u ON u.id=i.invited_by "
            "LEFT JOIN chat_permission_templates t "
            "ON t.id=i.permission_template_id "
            "WHERE i.user_id=? ORDER BY i.created_at",
            (user["id"],),
        ).fetchall()
        return [dict(row) for row in rows]

    @app.get("/api/chat-invitations/outgoing")
    def list_outgoing_chat_invitations(
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> list[dict]:
        enforce_permission(user, "chat", "read")
        now = datetime.now(timezone.utc).isoformat()
        auth.connection.execute(
            "DELETE FROM chat_invitations WHERE expires_at IS NOT NULL "
            "AND expires_at<=?",
            (now,),
        )
        auth.connection.commit()
        rows = auth.connection.execute(
            "SELECT i.room_id, r.name AS room_name, i.user_id, "
            "u.username AS invitee, i.created_at, i.expires_at, "
            "i.permission_template_id, t.name AS rule_set_name "
            "FROM chat_invitations i "
            "JOIN chat_rooms r ON r.id=i.room_id "
            "JOIN auth_users u ON u.id=i.user_id "
            "LEFT JOIN chat_permission_templates t "
            "ON t.id=i.permission_template_id "
            "WHERE i.invited_by=? ORDER BY i.created_at DESC",
            (user["id"],),
        ).fetchall()
        return [dict(row) for row in rows]

    @app.put("/api/chat-invitations/{room_id}/{target_user_id}")
    def edit_chat_invitation(
        room_id: str,
        target_user_id: str,
        payload: ChatInvitationEditRequest,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_permission(user, "chat", "edit")
        room = auth.connection.execute(
            "SELECT * FROM chat_rooms WHERE id=?", (room_id,)
        ).fetchone()
        if room is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Chat not found.")
        if room["created_by"] != user["id"] and not chat_member_capability(
            auth, room, user["id"], "can_invite"
        ):
            enforce_admin_permission(user, "manage_chats", "edit")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        now_text = now.isoformat()
        cursor = auth.connection.execute(
            "DELETE FROM chat_invitations WHERE room_id=? AND user_id=?",
            (room_id, target_user_id),
        )
        if not cursor.rowcount:
            auth.connection.commit()
            raise HTTPException(
                status.HTTP_404_NOT_FOUND,
                "Pending invitation is unavailable or no longer pending.",
            )
        target = auth.get_user(target_user_id)
        if target is None or not target["active"]:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "Only active accounts can be invited to a private chat.",
            )
        permissions = chat_permissions_from_payload(payload)
        if payload.permission_template_id is not None:
            template = get_chat_permission_template(
                auth, payload.permission_template_id
            )
            if template is None:
                raise HTTPException(
                    status.HTTP_404_NOT_FOUND,
                    "Chat rule set not found.",
                )
            permissions = template["permissions"]
        target_permissions = auth.public_user(target)["permissions"]["chat"]
        if chat_permissions_within_account(permissions, target_permissions):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                f"Chat capabilities exceed {target['username']}'s permissions.",
            )
        expiry_delta = {
            "1h": timedelta(hours=1),
            "1d": timedelta(days=1),
            "1w": timedelta(weeks=1),
        }.get(payload.expires_in)
        expires_at = (
            (now + expiry_delta).isoformat()
            if expiry_delta is not None else None
        )
        auth.connection.execute(
            "INSERT INTO chat_invitations "
            "(room_id, user_id, invited_by, created_at, expires_at, can_send, "
            "can_attach_files, can_send_voice_messages, "
            "can_invite, can_manage_members, can_link, permission_template_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                room_id, target_user_id, user["id"], now_text, expires_at,
                int(permissions["can_send"]),
                int(permissions["can_attach_files"]),
                int(permissions["can_send_voice_messages"]),
                int(permissions["can_invite"]),
                int(permissions["can_manage_members"]),
                int(permissions.get("can_link", False)),
                payload.permission_template_id,
            ),
        )
        auth.connection.commit()
        return {"status": "updated", "expires_at": expires_at}

    @app.delete("/api/chat-invitations/{room_id}/{target_user_id}")
    def cancel_outgoing_chat_invitation(
        room_id: str,
        target_user_id: str,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_permission(user, "chat", "read")
        cursor = auth.connection.execute(
            "DELETE FROM chat_invitations "
            "WHERE room_id=? AND user_id=? AND invited_by=?",
            (room_id, target_user_id, user["id"]),
        )
        auth.connection.commit()
        if not cursor.rowcount:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND,
                "Outgoing invitation is unavailable or no longer pending.",
            )
        return {"status": "cancelled"}

    @app.get("/api/chats/{room_id}/invitations")
    def list_room_chat_invitations(
        room_id: str,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> list[dict]:
        enforce_permission(user, "chat", "edit")
        room = auth.connection.execute(
            "SELECT * FROM chat_rooms WHERE id=?", (room_id,)
        ).fetchone()
        if room is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Chat not found.")
        if room["created_by"] != user["id"] and not chat_member_capability(
            auth, room, user["id"], "can_invite"
        ):
            enforce_admin_permission(user, "manage_chats", "edit")
        now = datetime.now(timezone.utc).isoformat()
        auth.connection.execute(
            "DELETE FROM chat_invitations WHERE room_id=? AND expires_at IS NOT NULL "
            "AND expires_at<=?",
            (room_id, now),
        )
        auth.connection.commit()
        rows = auth.connection.execute(
            "SELECT i.user_id, u.username, i.created_at, i.expires_at, "
            "i.permission_template_id, t.name AS rule_set_name "
            "FROM chat_invitations i JOIN auth_users u ON u.id=i.user_id "
            "LEFT JOIN chat_permission_templates t "
            "ON t.id=i.permission_template_id "
            "WHERE i.room_id=? ORDER BY u.username COLLATE NOCASE",
            (room_id,),
        ).fetchall()
        invitations = []
        for row in rows:
            invitation = dict(row)
            if not invitation["rule_set_name"] and invitation[
                "permission_template_id"
            ]:
                template = get_chat_permission_template(
                    auth, invitation["permission_template_id"]
                )
                if template is not None:
                    invitation["rule_set_name"] = template["name"]
            invitations.append(invitation)
        return invitations

    @app.post("/api/chat-invitations/{room_id}/accept")
    def accept_chat_invitation(
        room_id: str,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_permission(user, "chat", "read")
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        with auth.connection:
            pending = auth.connection.execute(
                "SELECT expires_at FROM chat_invitations "
                "WHERE room_id=? AND user_id=?",
                (room_id, user["id"]),
            ).fetchone()
            if (
                pending is not None
                and pending["expires_at"] is not None
                and pending["expires_at"] <= now
            ):
                auth.connection.execute(
                    "DELETE FROM chat_invitations WHERE room_id=? AND user_id=?",
                    (room_id, user["id"]),
                )
                auth.connection.commit()
                raise HTTPException(
                    status.HTTP_410_GONE, "This chat invitation has expired."
                )
            invitation = auth.connection.execute(
                "DELETE FROM chat_invitations WHERE room_id=? AND user_id=? "
                "RETURNING invited_by, can_send, can_attach_files, "
                "can_send_voice_messages, can_invite, can_manage_members, "
                "can_link, permission_template_id",
                (room_id, user["id"]),
            ).fetchone()
            if invitation is None:
                member = auth.connection.execute(
                    "SELECT 1 FROM chat_members WHERE room_id=? AND user_id=?",
                    (room_id, user["id"]),
                ).fetchone()
                if member is not None:
                    return {"status": "already_member"}
                raise HTTPException(
                    status.HTTP_404_NOT_FOUND, "Invitation not found."
                )
            auth.connection.execute(
                "INSERT OR IGNORE INTO chat_members "
                "(room_id, user_id, added_by, created_at, can_send, "
                "can_attach_files, can_send_voice_messages, can_invite, "
                "can_manage_members, can_link, permission_template_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    room_id, user["id"], invitation["invited_by"], now,
                    invitation["can_send"], invitation["can_attach_files"],
                    invitation["can_send_voice_messages"],
                    invitation["can_invite"],
                    invitation["can_manage_members"], invitation["can_link"],
                    invitation["permission_template_id"],
                ),
            )
        return {"status": "accepted"}

    @app.post("/api/chat-invitations/{room_id}/decline")
    def decline_chat_invitation(
        room_id: str,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_permission(user, "chat", "read")
        pending = auth.connection.execute(
            "SELECT expires_at FROM chat_invitations "
            "WHERE room_id=? AND user_id=?",
            (room_id, user["id"]),
        ).fetchone()
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        if (
            pending is not None
            and pending["expires_at"] is not None
            and pending["expires_at"] <= now
        ):
            auth.connection.execute(
                "DELETE FROM chat_invitations WHERE room_id=? AND user_id=?",
                (room_id, user["id"]),
            )
            auth.connection.commit()
            raise HTTPException(
                status.HTTP_410_GONE, "This chat invitation has expired."
            )
        cursor = auth.connection.execute(
            "DELETE FROM chat_invitations WHERE room_id=? AND user_id=?",
            (room_id, user["id"]),
        )
        auth.connection.commit()
        if not cursor.rowcount:
            member = auth.connection.execute(
                "SELECT 1 FROM chat_members WHERE room_id=? AND user_id=?",
                (room_id, user["id"]),
            ).fetchone()
            if member is not None:
                return {"status": "already_member"}
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Invitation not found.")
        return {"status": "declined"}

    @app.get("/api/chats/users")
    def list_chat_users(
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> list[dict]:
        if not any(
            user.get("permissions", {}).get("chat", {}).get(action, False)
            for action in ("create", "edit")
        ):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "Chat creation or member invitation is not permitted.",
            )
        presence = {
            row["id"]: row for row in auth.list_user_presence()
        }
        rows = auth.connection.execute(
            "SELECT id, username, role FROM auth_users "
            "WHERE active=1 AND id!=? ORDER BY username COLLATE NOCASE",
            (user["id"],),
        ).fetchall()
        return [
            {
                **dict(row),
                "presence": presence.get(row["id"], {}).get(
                    "presence", "offline"
                ),
            }
            for row in rows
        ]

    @app.post("/api/chats", status_code=status.HTTP_201_CREATED)
    def create_chat(
        payload: ChatRoomRequest,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_permission(user, "chat", "create")
        if payload.is_public:
            enforce_admin_permission(user, "manage_chats", "create")
        room_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        try:
            with auth.connection:
                auth.connection.execute(
                    "INSERT INTO chat_rooms (id, name, is_public, created_by, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (room_id, payload.name.strip(), int(payload.is_public), user["id"], now),
                )
                auth.connection.execute(
                    "INSERT INTO chat_members (room_id, user_id, added_by, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    (room_id, user["id"], user["id"], now),
                )
        except sqlite3.IntegrityError as error:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "Could not create this chat."
            ) from error
        auth.audit(user["id"], "chat_created", "chat", room_id, {"name": payload.name.strip()})
        return {
            "id": room_id, "name": payload.name.strip(),
            "is_public": payload.is_public, "created_by": user["id"],
            "created_at": now,
        }

    @app.post("/api/chats/{room_id}/files", status_code=status.HTTP_201_CREATED)
    async def upload_chat_file(
        room_id: str,
        request: Request,
        user: dict = Depends(current_user),
    ) -> dict:
        auth = AuthStore(request.app.state.auth_path)
        try:
            enforce_chat_access(auth, user, room_id)
            enforce_permission(user, "chat", "create")
            room = auth.connection.execute(
                "SELECT * FROM chat_rooms WHERE id=?", (room_id,)
            ).fetchone()
            if room is None:
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN,
                    "This attachment type is not permitted in this chat.",
                )
            filename = Path(
                request.query_params.get("filename", "").replace("\\", "/")
            ).name.strip()
            if not filename or filename in {".", ".."}:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_ENTITY, "A file name is required."
                )
            is_sticker = (
                filename.lower().startswith("sticker-")
                and Path(filename).suffix.lower() == ".png"
            )
            capability = (
                "can_send_voice_messages"
                if filename.lower().startswith("voice-")
                else "can_send"
                if room["is_public"] and is_sticker
                else "can_attach_files"
            )
            if not chat_member_capability(auth, room, user["id"], capability):
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN,
                    "This attachment type is not permitted in this chat.",
                )
            content = await request.body()
            if not content or len(content) > 20 * 1024 * 1024:
                raise HTTPException(
                    status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    "Chat files must be between 1 byte and 20 MB.",
                )
            if is_sticker and not content.startswith(b"\x89PNG\r\n\x1a\n"):
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_ENTITY,
                    "Sticker attachments must be PNG images.",
                )
            mime_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
            now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
            cursor = auth.connection.execute(
                "INSERT INTO chat_attachments "
                "(room_id, uploader_id, file_name, mime_type, content, "
                "created_at, attachment_kind) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    room_id, user["id"], filename, mime_type, content, now,
                    "voice" if filename.lower().startswith("voice-")
                    else "sticker" if is_sticker else "file",
                ),
            )
            auth.connection.commit()
            return {
                "id": cursor.lastrowid,
                "file_name": filename,
                "mime_type": mime_type,
            }
        finally:
            auth.close()

    @app.get("/api/chats/{room_id}/files/{attachment_id}")
    def download_chat_file(
        room_id: str,
        attachment_id: int,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> Response:
        enforce_chat_access(auth, user, room_id)
        row = auth.connection.execute(
            "SELECT file_name, mime_type, content FROM chat_attachments "
            "WHERE id=? AND room_id=? AND message_id IS NOT NULL",
            (attachment_id, room_id),
        ).fetchone()
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Chat file not found.")
        return Response(
            content=row["content"],
            media_type=row["mime_type"],
            headers={
                "Content-Disposition": (
                    "attachment; filename*=UTF-8''"
                    + urllib.parse.quote(row["file_name"], safe="")
                )
            },
        )

    @app.get("/api/chats/{room_id}/messages")
    def list_chat_messages(
        room_id: str, after_id: int = Query(0, ge=0),
        before_id: int = Query(0, ge=0),
        limit: int = Query(0, ge=0, le=500),
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
        database: Database = Depends(get_database),
    ) -> list[dict]:
        enforce_chat_access(auth, user, room_id)
        batch = limit if limit > 0 else 200
        read_row = auth.connection.execute(
            "SELECT last_read_message_id FROM chat_reads "
            "WHERE room_id=? AND user_id=?",
            (room_id, user["id"]),
        ).fetchone()
        last_read_message_id = (
            int(read_row["last_read_message_id"]) if read_row else 0
        )
        muted, _muted_until = chat_mute_state(
            auth, room_id, user["id"]
        )
        mention_preference = auth.connection.execute(
            "SELECT allow_mentions FROM chat_preferences WHERE user_id=?",
            (user["id"],),
        ).fetchone()
        allow_mentions = (
            bool(mention_preference["allow_mentions"])
            if mention_preference else True
        )
        if before_id > 0 and after_id > 0:
            rows = auth.connection.execute(
                "SELECT m.id, m.user_id, u.username, m.content, m.entity_type, "
                "m.entity_id, m.mention_all, m.sticker_pack, m.sticker_emoji, m.created_at FROM chat_messages m "
                "JOIN auth_users u ON u.id=m.user_id "
                "WHERE m.room_id=? AND m.id>? AND m.id<? "
                "ORDER BY m.id ASC LIMIT ?",
                (room_id, after_id, before_id, batch),
            ).fetchall()
        elif before_id > 0:
            rows = auth.connection.execute(
                "SELECT m.id, m.user_id, u.username, m.content, m.entity_type, "
                "m.entity_id, m.mention_all, m.sticker_pack, m.sticker_emoji, m.created_at FROM chat_messages m "
                "JOIN auth_users u ON u.id=m.user_id "
                "WHERE m.room_id=? AND m.id<? ORDER BY m.id DESC LIMIT ?",
                (room_id, before_id, batch),
            ).fetchall()
            rows = list(reversed(rows))
        elif after_id == 0 and last_read_message_id:
            latest_row = auth.connection.execute(
                "SELECT MAX(id) AS message_id FROM chat_messages WHERE room_id=?",
                (room_id,),
            ).fetchone()
            latest_id = int(latest_row["message_id"] or 0)
            if latest_id > last_read_message_id:
                anchor = auth.connection.execute(
                    "SELECT m.id, m.user_id, u.username, m.content, m.entity_type, "
                    "m.entity_id, m.mention_all, m.sticker_pack, m.sticker_emoji, m.created_at FROM chat_messages m "
                    "JOIN auth_users u ON u.id=m.user_id "
                    "WHERE m.room_id=? AND m.id<=? ORDER BY m.id DESC LIMIT 1",
                    (room_id, last_read_message_id),
                ).fetchall()
                unread_rows = auth.connection.execute(
                    "SELECT m.id, m.user_id, u.username, m.content, m.entity_type, "
                    "m.entity_id, m.mention_all, m.sticker_pack, m.sticker_emoji, m.created_at FROM chat_messages m "
                    "JOIN auth_users u ON u.id=m.user_id "
                    "WHERE m.room_id=? AND m.id>? ORDER BY m.id ASC LIMIT ?",
                    (
                        room_id,
                        last_read_message_id,
                        max(0, batch - len(anchor)),
                    ),
                ).fetchall()
                rows = [*anchor, *unread_rows]
            else:
                rows = auth.connection.execute(
                    "SELECT m.id, m.user_id, u.username, m.content, m.entity_type, "
                    "m.entity_id, m.mention_all, m.sticker_pack, m.sticker_emoji, m.created_at FROM chat_messages m "
                    "JOIN auth_users u ON u.id=m.user_id "
                    "WHERE m.room_id=? ORDER BY m.id DESC LIMIT ?",
                    (room_id, batch),
                ).fetchall()
                rows = list(reversed(rows))
        else:
            rows = auth.connection.execute(
                "SELECT m.id, m.user_id, u.username, m.content, m.entity_type, "
                "m.entity_id, m.mention_all, m.sticker_pack, m.sticker_emoji, m.created_at FROM chat_messages m "
                "JOIN auth_users u ON u.id=m.user_id "
                "WHERE m.room_id=? AND m.id>? ORDER BY m.id DESC LIMIT ?",
                (room_id, after_id, batch),
            ).fetchall()
            rows = list(reversed(rows))
        messages = []
        for row in rows:
            message = dict(row)
            mention_ids = [
                mention_row["user_id"]
                for mention_row in auth.connection.execute(
                    "SELECT user_id FROM chat_message_mentions "
                    "WHERE message_id=?",
                    (row["id"],),
                ).fetchall()
            ]
            message["mentions"] = (
                ["*", *mention_ids]
                if row["mention_all"] else mention_ids
            )
            message["unread_mention"] = bool(
                not muted
                and row["user_id"] != user["id"]
                and int(row["id"]) > last_read_message_id
                and (
                    (row["mention_all"] and allow_mentions)
                    or user["id"] in mention_ids
                )
            )
            message["reference"] = None
            if row["entity_type"] is not None and row["entity_id"] is not None:
                try:
                    message["reference"] = chat_reference(
                        database, user, row["entity_type"], row["entity_id"]
                    )
                except HTTPException as error:
                    if error.status_code not in {
                        status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND,
                    }:
                        raise
            references = auth.connection.execute(
                "SELECT start_offset, end_offset, entity_type, entity_id "
                "FROM chat_message_references WHERE message_id=? "
                "ORDER BY start_offset",
                (row["id"],),
            ).fetchall()
            message["references"] = []
            for reference_row in references:
                try:
                    reference = chat_reference(
                        database,
                        user,
                        reference_row["entity_type"],
                        reference_row["entity_id"],
                    )
                except HTTPException as error:
                    if error.status_code not in {
                        status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND,
                    }:
                        raise
                    reference = None
                message["references"].append({
                    "start": reference_row["start_offset"],
                    "end": reference_row["end_offset"],
                    "reference": reference,
                })
            message["attachments"] = [
                {
                    "id": attachment["id"],
                    "file_name": attachment["file_name"],
                    "mime_type": attachment["mime_type"],
                    "attachment_kind": attachment["attachment_kind"],
                    "size_bytes": int(attachment["size_bytes"] or 0),
                }
                for attachment in auth.connection.execute(
                    "SELECT id, file_name, mime_type, attachment_kind, "
                    "LENGTH(content) "
                    "AS size_bytes FROM chat_attachments "
                    "WHERE message_id=? ORDER BY id",
                    (row["id"],),
                ).fetchall()
            ]
            messages.append(message)
        if not muted:
            unread_message = next(
                (
                    message for message in messages
                    if message["user_id"] != user["id"]
                    and int(message["id"]) > last_read_message_id
                ),
                None,
            )
            if unread_message is not None:
                unread_message["unread_start"] = True
        return messages

    @app.get("/api/chats/messages/search")
    def search_chat_messages(
        q: str = Query("", max_length=120),
        from_user: str = Query("", max_length=64),
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> list[dict]:
        enforce_permission(user, "chat", "read")
        needle = q.strip()
        sender = from_user.strip().casefold()
        if len(needle) < 2 and not sender:
            return []
        sql = (
            "SELECT m.id, m.room_id, r.name AS room_name, "
            "m.user_id, u.username AS username, m.content, "
            "m.entity_type, m.entity_id, m.created_at "
            "FROM chat_messages m "
            "JOIN chat_rooms r ON r.id=m.room_id "
            "JOIN auth_users u ON u.id=m.user_id "
        )
        conditions = []
        params: list = []
        if needle:
            conditions.append("m.content LIKE ? ESCAPE '\\'")
            params.append(
                "%"
                + needle.replace("\\", "\\\\").replace("%", "\\%")
                .replace("_", "\\_") + "%"
            )
        conditions.append(
            "(r.is_public=1 OR EXISTS ("
            "SELECT 1 FROM chat_members cm "
            "WHERE cm.room_id=m.room_id AND cm.user_id=?))"
        )
        params.append(user["id"])
        if sender:
            conditions.append("LOWER(u.username)=?")
            params.append(sender)
        sql += "WHERE " + " AND ".join(conditions) + " ORDER BY m.id DESC LIMIT 200"
        rows = auth.connection.execute(sql, params).fetchall()
        attachments_by_message: dict[int, list[dict]] = {}
        if rows:
            message_ids = [int(row["id"]) for row in rows]
            placeholders = ",".join("?" for _ in message_ids)
            attachment_rows = auth.connection.execute(
                "SELECT message_id, id, file_name, mime_type, "
                "LENGTH(content) AS size_bytes "
                f"FROM chat_attachments WHERE message_id IN ({placeholders}) "
                "ORDER BY message_id, id",
                message_ids,
            ).fetchall()
            for attachment in attachment_rows:
                attachments_by_message.setdefault(
                    int(attachment["message_id"]), []
                ).append({
                    "id": attachment["id"],
                    "file_name": attachment["file_name"],
                    "mime_type": attachment["mime_type"],
                    "size_bytes": int(attachment["size_bytes"] or 0),
                })
        return [
            {
                "id": row["id"],
                "room_id": row["room_id"],
                "room_name": row["room_name"],
                "user_id": row["user_id"],
                "username": row["username"],
                "content": row["content"],
                "entity_type": row["entity_type"],
                "entity_id": row["entity_id"],
                "created_at": row["created_at"],
                "attachments": attachments_by_message.get(
                    int(row["id"]), []
                ),
            }
            for row in rows
        ]

    @app.post("/api/chats/{room_id}/messages/read")
    def mark_chat_messages_read(
        room_id: str,
        payload: ChatReadRequest,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_chat_access(auth, user, room_id)
        current_row = auth.connection.execute(
            "SELECT last_read_message_id FROM chat_reads "
            "WHERE room_id=? AND user_id=?",
            (room_id, user["id"]),
        ).fetchone()
        current_id = int(current_row["last_read_message_id"]) if current_row else 0
        visible_row = auth.connection.execute(
            "SELECT MAX(id) AS message_id FROM chat_messages "
            "WHERE room_id=? AND id<=?",
            (room_id, payload.message_id),
        ).fetchone()
        read_id = max(current_id, int(visible_row["message_id"] or 0))
        auth.connection.execute(
            "INSERT INTO chat_reads (room_id, user_id, last_read_message_id) "
            "VALUES (?, ?, ?) ON CONFLICT(room_id, user_id) DO UPDATE SET "
            "last_read_message_id=MAX(last_read_message_id, excluded.last_read_message_id)",
            (room_id, user["id"], read_id),
        )
        unread_count = auth.connection.execute(
            "SELECT COUNT(*) FROM chat_messages WHERE room_id=? AND user_id!=? AND id>?",
            (room_id, user["id"], read_id),
        ).fetchone()[0]
        mention_count = auth.connection.execute(
            "SELECT COUNT(*) FROM chat_messages m WHERE m.room_id=? "
            "AND m.user_id!=? AND m.id>? AND (m.mention_all=1 OR EXISTS "
            "(SELECT 1 FROM chat_message_mentions cm "
            "WHERE cm.message_id=m.id AND cm.user_id=?))",
            (room_id, user["id"], read_id, user["id"]),
        ).fetchone()[0]
        auth.connection.commit()
        return {
            "last_read_message_id": read_id,
            "unread_count": int(unread_count),
            "mention_count": int(mention_count),
        }

    @app.post(
        "/api/chats/{room_id}/scheduled-messages",
        status_code=status.HTTP_202_ACCEPTED,
    )
    def schedule_chat_message(
        room_id: str,
        payload: ChatScheduledMessageRequest,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_chat_access(auth, user, room_id)
        enforce_permission(user, "chat", "create")
        room = auth.connection.execute(
            "SELECT * FROM chat_rooms WHERE id=?", (room_id,)
        ).fetchone()
        if room is None or not chat_member_capability(
            auth, room, user["id"], "can_send"
        ):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "Sending messages is not permitted in this chat.",
            )
        if not payload.content.strip():
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "A chat message cannot be empty.",
            )
        if payload.scheduled_at.tzinfo is None:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "Scheduled time must include a timezone.",
            )
        now = datetime.now(timezone.utc).replace(microsecond=0)
        scheduled_at = payload.scheduled_at.astimezone(timezone.utc)
        if scheduled_at <= now or scheduled_at > now + timedelta(days=365):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "Choose a scheduled time within the next year.",
            )
        pending_count = auth.connection.execute(
            "SELECT COUNT(*) FROM chat_scheduled_messages "
            "WHERE user_id=? AND status='pending'",
            (user["id"],),
        ).fetchone()[0]
        if pending_count >= 100:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "You already have 100 scheduled messages pending.",
            )
        schedule_id = str(uuid.uuid4())
        auth.connection.execute(
            "INSERT INTO chat_scheduled_messages "
            "(id, room_id, user_id, content, scheduled_at, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                schedule_id, room_id, user["id"], payload.content,
                scheduled_at.replace(microsecond=0).isoformat(), now.isoformat(),
            ),
        )
        auth.connection.commit()
        return {
            "status": "scheduled",
            "id": schedule_id,
            "scheduled_at": scheduled_at.replace(microsecond=0).isoformat(),
        }

    @app.get("/api/scheduled-messages")
    def list_scheduled_chat_messages(
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> list[dict]:
        enforce_permission(user, "chat", "read")
        now = datetime.now(timezone.utc).isoformat()
        rows = auth.connection.execute(
            "SELECT s.id, s.room_id, COALESCE(r.name, 'Unavailable chat') "
            "AS room_name, s.content, s.scheduled_at, s.created_at "
            "FROM chat_scheduled_messages s LEFT JOIN chat_rooms r "
            "ON r.id=s.room_id WHERE s.user_id=? AND s.status='pending' "
            "AND datetime(s.scheduled_at)>datetime(?) "
            "ORDER BY s.scheduled_at, s.created_at",
            (user["id"], now),
        ).fetchall()
        return [dict(row) for row in rows]

    @app.delete("/api/scheduled-messages/{schedule_id}")
    def cancel_scheduled_chat_message(
        schedule_id: str,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_permission(user, "chat", "read")
        cursor = auth.connection.execute(
            "UPDATE chat_scheduled_messages SET status='cancelled' "
            "WHERE id=? AND user_id=? AND status='pending'",
            (schedule_id, user["id"]),
        )
        auth.connection.commit()
        if not cursor.rowcount:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND,
                "Scheduled message is unavailable or no longer pending.",
            )
        return {"status": "cancelled"}

    @app.post("/api/chats/{room_id}/messages", status_code=status.HTTP_201_CREATED)
    def send_chat_message(
        room_id: str, payload: ChatMessageRequest,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
        database: Database = Depends(get_database),
    ) -> dict:
        enforce_chat_access(auth, user, room_id)
        enforce_permission(user, "chat", "create")
        room = auth.connection.execute(
            "SELECT * FROM chat_rooms WHERE id=?", (room_id,)
        ).fetchone()
        if room is None:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "Sending messages is not permitted in this chat.",
            )
        content = payload.content
        sticker_pack = (payload.sticker_pack or "").strip()[:128] or None
        sticker_emoji = (payload.sticker_emoji or "").strip()[:64] or None
        if content.strip() and not chat_member_capability(
            auth, room, user["id"], "can_send"
        ):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "Sending messages is not permitted in this chat.",
            )
        if not content.strip() and not payload.attachment_ids:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "A chat message cannot be empty.",
            )
        reference = chat_reference(
            database, user, payload.entity_type, payload.entity_id
        )
        references: list[tuple[int, int, str, int]] = []
        previous_end = 0
        for item in sorted(payload.references, key=lambda ref: ref.start):
            if (
                item.start < previous_end
                or item.end <= item.start
                or item.end > len(content)
            ):
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_ENTITY,
                    "Inline item links must select a valid, non-overlapping part of the message.",
                )
            linked_record = chat_reference(
                database, user, item.entity_type, item.entity_id
            )
            if content[item.start:item.end] != linked_record["name"]:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_ENTITY,
                    "The inline item link text does not match the selected record.",
                )
            references.append((
                item.start, item.end, item.entity_type, item.entity_id
            ))
            previous_end = item.end
        mention_all = "*" in payload.mention_ids
        requested_mentions = set(payload.mention_ids) - {"*"}
        mention_rows = []
        if mention_all and "@all" not in content.casefold():
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "An everyone mention must appear in the message text.",
            )
        for target_id in requested_mentions:
            if room["is_public"]:
                target = auth.connection.execute(
                    "SELECT u.username FROM auth_users u "
                    "LEFT JOIN chat_preferences p ON p.user_id=u.id "
                    "WHERE u.id=? AND u.active=1 "
                    "AND COALESCE(p.allow_mentions, 1)=1",
                    (target_id,),
                ).fetchone()
            else:
                target = auth.connection.execute(
                    "SELECT u.username FROM chat_members cm "
                    "JOIN auth_users u ON u.id=cm.user_id "
                    "LEFT JOIN chat_preferences p ON p.user_id=u.id "
                    "WHERE cm.room_id=? AND cm.user_id=? AND u.active=1 "
                    "AND COALESCE(p.allow_mentions, 1)=1",
                    (room_id, target_id),
                ).fetchone()
            if target is None or f"@{target['username']}".casefold() not in content.casefold():
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_ENTITY,
                    "A mentioned user must allow mentions and appear in the message.",
                )
            mention_rows.append(target_id)
        attachment_ids = payload.attachment_ids
        if len(attachment_ids) != len(set(attachment_ids)):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "An attachment cannot be included more than once.",
            )
        if attachment_ids:
            placeholders = ",".join("?" for _ in attachment_ids)
            owned_attachments = auth.connection.execute(
                "SELECT id, attachment_kind FROM chat_attachments WHERE room_id=? "
                "AND uploader_id=? AND message_id IS NULL "
                f"AND id IN ({placeholders})",
                (room_id, user["id"], *attachment_ids),
            ).fetchall()
            if len(owned_attachments) != len(attachment_ids):
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_ENTITY,
                    "One or more chat attachments are unavailable.",
                )
            for attachment in owned_attachments:
                is_public_sticker = (
                    room["is_public"]
                    and attachment["attachment_kind"] == "sticker"
                    and sticker_pack is not None
                )
                if (
                    room["is_public"]
                    and attachment["attachment_kind"] == "sticker"
                    and not sticker_pack
                ):
                    raise HTTPException(
                        status.HTTP_422_UNPROCESSABLE_ENTITY,
                        "A public-chat sticker must include its pack metadata.",
                    )
                capability = (
                    "can_send_voice_messages"
                    if attachment["attachment_kind"] == "voice"
                    else "can_send"
                    if is_public_sticker
                    else "can_attach_files"
                )
                if not chat_member_capability(
                    auth, room, user["id"], capability
                ):
                    raise HTTPException(
                        status.HTTP_403_FORBIDDEN,
                        "One or more attachment types are not permitted in this chat.",
                    )
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        cursor = auth.connection.execute(
            "INSERT INTO chat_messages "
            "(room_id, user_id, content, entity_type, entity_id, mention_all, "
            "sticker_pack, sticker_emoji, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                room_id, user["id"], content,
                reference["entity_type"] if reference else None,
                reference["entity_id"] if reference else None,
                int(mention_all), sticker_pack, sticker_emoji, now,
            ),
        )
        message_id = cursor.lastrowid
        auth.connection.executemany(
            "INSERT INTO chat_message_mentions (message_id, user_id) "
            "VALUES (?, ?)",
            [(message_id, target_id) for target_id in mention_rows],
        )
        auth.connection.executemany(
            "INSERT INTO chat_message_references "
            "(message_id, start_offset, end_offset, entity_type, entity_id) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (message_id, start, end, kind, entity_id)
                for start, end, kind, entity_id in references
            ],
        )
        if attachment_ids:
            placeholders = ",".join("?" for _ in attachment_ids)
            updated = auth.connection.execute(
                "UPDATE chat_attachments SET message_id=? "
                f"WHERE room_id=? AND uploader_id=? AND message_id IS NULL "
                f"AND id IN ({placeholders})",
                (message_id, room_id, user["id"], *attachment_ids),
            )
            if updated.rowcount != len(attachment_ids):
                auth.connection.rollback()
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    "One or more chat attachments were already used.",
                )
        attachments = [
            {
                "id": attachment["id"],
                "file_name": attachment["file_name"],
                "mime_type": attachment["mime_type"],
            }
            for attachment in auth.connection.execute(
                "SELECT id, file_name, mime_type FROM chat_attachments "
                "WHERE message_id=? ORDER BY id",
                (message_id,),
            ).fetchall()
        ]
        auth.connection.commit()
        auth.audit(
            user["id"], "chat_message_sent", "chat", room_id,
            {
                "message_id": message_id,
                "reference": reference,
                "references": len(references),
                "attachments": len(attachments),
            },
        )
        return {
            "id": message_id, "user_id": user["id"],
            "username": user["username"], "content": content,
            "created_at": now, "reference": reference,
            "references": [
                {
                    "start": start,
                    "end": end,
                    "reference": chat_reference(database, user, kind, entity_id),
                }
                for start, end, kind, entity_id in references
            ],
            "attachments": attachments,
        }

    @app.get("/api/chats/{room_id}/members")
    def list_chat_members(
        room_id: str, user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> list[dict]:
        enforce_chat_access(auth, user, room_id)
        presence = {
            row["id"]: row for row in auth.list_user_presence()
        }
        return [
            {
                **dict(row),
                "presence": presence.get(row["id"], {}).get("presence", "offline"),
            }
            for row in auth.connection.execute(
                "SELECT u.id, u.username, m.can_send, m.can_attach_files, "
                "m.can_send_voice_messages, m.can_invite, "
                "m.can_manage_members, m.can_link, m.permission_template_id "
                "FROM chat_members m "
                "JOIN auth_users u ON u.id=m.user_id WHERE m.room_id=? "
                "ORDER BY u.username COLLATE NOCASE",
                (room_id,),
            ).fetchall()
        ]

    @app.post("/api/chats/{room_id}/members/{target_user_id}")
    def add_chat_member(
        room_id: str, target_user_id: str,
        payload: ChatInvitationRequest | None = None,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_permission(user, "chat", "edit")
        room = auth.connection.execute(
            "SELECT * FROM chat_rooms WHERE id=?", (room_id,)
        ).fetchone()
        if room is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Chat not found.")
        if room["created_by"] != user["id"] and not chat_member_capability(
            auth, room, user["id"], "can_invite"
        ):
            enforce_admin_permission(user, "manage_chats", "edit")
        target = auth.get_user(target_user_id)
        if target is None or not target["active"]:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "Only active accounts can be invited to a private chat.",
            )
        existing_member = auth.connection.execute(
            "SELECT 1 FROM chat_members WHERE room_id=? AND user_id=?",
            (room_id, target_user_id),
        ).fetchone()
        if existing_member:
            return {"status": "already_member"}
        now = datetime.now(timezone.utc).replace(microsecond=0)
        now_text = now.isoformat()
        existing_invitation = auth.connection.execute(
            "SELECT expires_at FROM chat_invitations "
            "WHERE room_id=? AND user_id=?",
            (room_id, target_user_id),
        ).fetchone()
        if existing_invitation is not None:
            expires_at = existing_invitation["expires_at"]
            if expires_at is None or expires_at > now_text:
                return {
                    "status": "already_invited",
                    "expires_at": expires_at,
                }
            auth.connection.execute(
                "DELETE FROM chat_invitations WHERE room_id=? AND user_id=?",
                (room_id, target_user_id),
            )
        permission_template_id = (
            payload.permission_template_id if payload is not None else None
        )
        permissions = (
            chat_permissions_from_payload(payload)
            if payload is not None else normalize_chat_permissions({})
        )
        if permission_template_id is not None:
            template = get_chat_permission_template(
                auth, permission_template_id
            )
            if template is None:
                raise HTTPException(
                    status.HTTP_404_NOT_FOUND,
                    "Chat rule set not found.",
                )
            permissions = template["permissions"]
        target_permissions = auth.public_user(target)["permissions"]["chat"]
        if chat_permissions_within_account(permissions, target_permissions):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                f"Chat capabilities exceed {target['username']}'s permissions.",
            )
        preference = auth.connection.execute(
            "SELECT auto_accept_invites FROM chat_preferences WHERE user_id=?",
            (target_user_id,),
        ).fetchone()
        if preference and preference["auto_accept_invites"]:
            auth.connection.execute(
                "INSERT OR IGNORE INTO chat_members "
                "(room_id, user_id, added_by, created_at, can_send, "
                "can_attach_files, can_send_voice_messages, can_invite, "
                "can_manage_members, can_link, permission_template_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    room_id, target_user_id, user["id"], now_text,
                    int(permissions["can_send"]),
                    int(permissions["can_attach_files"]),
                    int(permissions["can_send_voice_messages"]),
                    int(permissions["can_invite"]),
                    int(permissions["can_manage_members"]),
                    int(permissions["can_link"]),
                    permission_template_id,
                ),
            )
            result = "joined"
            expires_at = None
        else:
            expiry_delta = {
                "1h": timedelta(hours=1),
                "1d": timedelta(days=1),
                "1w": timedelta(weeks=1),
            }.get(payload.expires_in if payload is not None else "never")
            expires_at = (
                (now + expiry_delta).isoformat()
                if expiry_delta is not None else None
            )
            insert = auth.connection.execute(
                "INSERT OR IGNORE INTO chat_invitations "
                "(room_id, user_id, invited_by, created_at, expires_at, can_send, "
                "can_attach_files, can_send_voice_messages, can_invite, "
                "can_manage_members, can_link, "
                "permission_template_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    room_id, target_user_id, user["id"], now_text, expires_at,
                    int(permissions["can_send"]),
                    int(permissions["can_attach_files"]),
                    int(permissions["can_send_voice_messages"]),
                    int(permissions["can_invite"]),
                    int(permissions["can_manage_members"]),
                    int(permissions["can_link"]),
                    permission_template_id,
                ),
            )
            if insert.rowcount:
                result = "invited"
            else:
                result = "already_invited"
                existing = auth.connection.execute(
                    "SELECT expires_at FROM chat_invitations "
                    "WHERE room_id=? AND user_id=?",
                    (room_id, target_user_id),
                ).fetchone()
                expires_at = existing["expires_at"] if existing else None
        auth.connection.commit()
        return {"status": result, "expires_at": expires_at}

    @app.get("/api/chats/{room_id}/settings")
    def get_chat_settings(
        room_id: str, user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_permission(user, "chat", "read")
        room = auth.connection.execute(
            "SELECT * FROM chat_rooms WHERE id=?", (room_id,)
        ).fetchone()
        if room is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Chat not found.")
        is_member = auth.connection.execute(
            "SELECT 1 FROM chat_members WHERE room_id=? AND user_id=?",
            (room_id, user["id"]),
        ).fetchone() is not None
        if (
            not is_member and not room["is_public"]
            and not can_manage_chat_settings(user, room)
        ):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Chat not found.")
        if not is_member and room["is_public"]:
            enforce_permission(user, "chat", "read")
        members = []
        rows = auth.connection.execute(
            "SELECT u.id, u.username, m.can_send, m.can_attach_files, "
            "m.can_send_voice_messages, m.can_invite, "
            "m.can_manage_members, m.can_link, m.permission_template_id, "
            "COALESCE(p.allow_mentions, 1) AS allow_mentions "
            "FROM chat_members m "
            "JOIN auth_users u ON u.id=m.user_id "
            "LEFT JOIN chat_preferences p ON p.user_id=u.id "
            "WHERE m.room_id=? "
            "ORDER BY u.username COLLATE NOCASE",
            (room_id,),
        ).fetchall()
        for row in rows:
            target = auth.public_user(auth.get_user(row["id"]))
            allowances = chat_capability_allowances(target)
            is_owner = row["id"] == room["created_by"]
            members.append({
                "id": row["id"],
                "username": row["username"],
                "is_owner": is_owner,
                "permission_template_id": row["permission_template_id"],
                "allow_mentions": bool(row["allow_mentions"]),
                "can_send": (
                    True if is_owner
                    else bool(row["can_send"] and allowances["can_send_allowed"])
                ),
                "can_attach_files": (
                    True if is_owner else bool(
                        row["can_attach_files"]
                        and allowances["can_attach_files_allowed"]
                    )
                ),
                "can_send_voice_messages": (
                    True if is_owner else bool(
                        row["can_send_voice_messages"]
                        and allowances["can_send_voice_messages_allowed"]
                    )
                ),
                "can_invite": bool(
                    is_owner
                    or (row["can_invite"] and allowances["can_invite_allowed"])
                ),
                "can_manage_members": bool(
                    is_owner
                    or (
                        row["can_manage_members"]
                        and allowances["can_manage_members_allowed"]
                    )
                ),
                "can_link": bool(
                    is_owner or row["can_link"]
                ),
                **allowances,
            })
        return {
            "name": room["name"],
            "can_configure": can_manage_chat_settings(user, room),
            "members": members,
        }

    @app.put("/api/chats/{room_id}/settings")
    def update_chat_settings(
        room_id: str, payload: ChatSettingsRequest,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        room = auth.connection.execute(
            "SELECT * FROM chat_rooms WHERE id=?", (room_id,)
        ).fetchone()
        if room is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Chat not found.")
        if room["created_by"] == user["id"]:
            enforce_permission(user, "chat", "edit")
        else:
            enforce_admin_permission(user, "manage_chats", "edit")
        try:
            with auth.connection:
                for member in payload.members:
                    target = auth.get_user(member.user_id)
                    if target is None:
                        raise HTTPException(
                            status.HTTP_404_NOT_FOUND, "Chat member not found."
                        )
                    member_permissions = chat_permissions_from_payload(member)
                    if member.user_id == room["created_by"]:
                        if not (
                            member_permissions["can_send"]
                            and member_permissions["can_attach_files"]
                            and member_permissions["can_send_voice_messages"]
                            and member.can_invite
                            and member.can_manage_members
                        ):
                            raise HTTPException(
                                status.HTTP_422_UNPROCESSABLE_ENTITY,
                                "Chat owner permissions cannot be changed.",
                            )
                        continue
                    permissions = auth.public_user(target)["permissions"]["chat"]
                    if chat_permissions_within_account(
                        member_permissions, permissions
                    ):
                        raise HTTPException(
                            status.HTTP_403_FORBIDDEN,
                            f"Chat capabilities exceed {target['username']}'s permissions.",
                        )
                    if member.permission_template_id is not None:
                        template = get_chat_permission_template(
                            auth, member.permission_template_id
                        )
                        if template is None:
                            raise HTTPException(
                                status.HTTP_404_NOT_FOUND,
                                "Chat rule set not found.",
                            )
                    cursor = auth.connection.execute(
                        "UPDATE chat_members SET can_send=?, can_attach_files=?, "
                        "can_send_voice_messages=?, can_invite=?, "
                        "can_manage_members=?, can_link=?, "
                        "permission_template_id=? "
                        "WHERE room_id=? AND user_id=? AND user_id!=?",
                        (
                            int(member_permissions["can_send"]),
                            int(member_permissions["can_attach_files"]),
                            int(member_permissions["can_send_voice_messages"]),
                            int(member.can_invite),
                            int(member.can_manage_members),
                            int(member.can_link),
                            member.permission_template_id,
                            room_id,
                            member.user_id,
                            room["created_by"],
                        ),
                    )
                    if not cursor.rowcount:
                        raise HTTPException(
                            status.HTTP_422_UNPROCESSABLE_ENTITY,
                            "Chat owner permissions cannot be changed.",
                        )
        except sqlite3.IntegrityError as error:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "Chat settings could not be saved."
            ) from error
        return {"status": "updated"}

    @app.post("/api/chats/{room_id}/leave")
    def leave_chat(
        room_id: str,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_chat_access(auth, user, room_id)
        room = auth.connection.execute(
            "SELECT created_by, is_public FROM chat_rooms WHERE id=?",
            (room_id,),
        ).fetchone()
        if room is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Chat not found.")
        if room["is_public"] or room["created_by"] == user["id"]:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "The public chat and chat creator cannot leave.",
            )
        auth.connection.execute(
            "DELETE FROM chat_members WHERE room_id=? AND user_id=?",
            (room_id, user["id"]),
        )
        auth.connection.commit()
        return {"status": "left"}

    @app.delete("/api/chats/{room_id}")
    def delete_chat(
        room_id: str,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_permission(user, "chat", "delete")
        room = auth.connection.execute(
            "SELECT name, is_public, created_by FROM chat_rooms WHERE id=?",
            (room_id,),
        ).fetchone()
        if room is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Chat not found.")
        if room["is_public"] or room["created_by"] != user["id"]:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "Only the creator can delete a private chat.",
            )
        with auth.connection:
            auth.connection.execute(
                "DELETE FROM chat_invitations WHERE room_id=?",
                (room_id,),
            )
            auth.connection.execute(
                "DELETE FROM chat_rooms WHERE id=?",
                (room_id,),
            )
        auth.audit(
            user["id"], "chat_deleted", "chat", room_id,
            {"name": room["name"]},
        )
        return {"status": "deleted"}

    @app.delete("/api/chats/{room_id}/members/{target_user_id}")
    def remove_chat_member(
        room_id: str, target_user_id: str,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_permission(user, "chat", "delete")
        room = auth.connection.execute(
            "SELECT * FROM chat_rooms WHERE id=?", (room_id,)
        ).fetchone()
        if room is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Chat not found.")
        if room["created_by"] != user["id"] and not chat_member_capability(
            auth, room, user["id"], "can_manage_members"
        ):
            enforce_admin_permission(user, "manage_chats", "delete")
        target = auth.get_user(target_user_id)
        if target_user_id == room["created_by"] or (
            target is not None and target["role"] == "manager"
        ):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "The chat creator and server manager cannot be removed.",
            )
        cursor = auth.connection.execute(
            "DELETE FROM chat_members WHERE room_id=? AND user_id=?",
            (room_id, target_user_id),
        )
        auth.connection.commit()
        if not cursor.rowcount:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Chat member not found.")
        return {"status": "removed"}

    @app.patch("/auth/password")
    def change_password(
        payload: ChangePasswordRequest,
        credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        if credentials is None:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED, "Authentication required."
            )
        try:
            auth.change_password(
                user["id"], payload.current_password,
                payload.new_password, credentials.credentials,
            )
        except ValueError as error:
            raise HTTPException(
                UNPROCESSABLE_STATUS, str(error)
            ) from error
        return {"status": "password_changed"}

    @app.post("/auth/complete-required-password-reset")
    def complete_required_password_reset(
        payload: CompletePasswordResetRequest,
        request: Request,
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        client_ip = request.client.host if request.client else ""
        try:
            auth.complete_required_password_reset(
                payload.username, payload.current_password,
                payload.new_password, client_ip,
            )
        except PermissionError as error:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(error)) from error
        except ValueError as error:
            raise HTTPException(UNPROCESSABLE_STATUS, str(error)) from error
        return {"status": "password_reset_completed"}

    @app.get("/manager/users")
    def users(
        user: dict = Depends(current_user), auth: AuthStore = Depends(get_auth_store)
    ) -> list[dict]:
        enforce_admin_permission(user, "manage_users", "read")
        rows = auth.list_users(user["id"])
        metadata = auth.user_actor_metadata([row["id"] for row in rows])
        return [{**row, **metadata[row["id"]]} for row in rows]

    @app.post("/manager/users", status_code=status.HTTP_201_CREATED)
    def create_user(
        payload: CreateUserRequest, user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_admin_permission(user, "manage_users", "create")
        try:
            created = auth.create_user(
                payload.username, payload.password, payload.role,
                actor_id=user["id"], permissions=payload.permissions,
                permission_template_id=payload.permission_template_id,
                profile=payload.profile,
            )
            recipient = (payload.profile or {}).get("email", "").strip()
            token = created.get("initial_password")
            if recipient and token:
                try:
                    sent, delivery_notice = send_initial_password_email(
                        app.state.config_path, recipient,
                        created["username"], token,
                    )
                except RuntimeError as error:
                    sent, delivery_notice = False, str(error)
                created["email_sent"] = sent
                if delivery_notice:
                    created["email_notice"] = delivery_notice
            return created
        except ValueError as error:
            raise HTTPException(UNPROCESSABLE_STATUS, str(error)) from error

    @app.post("/manager/users/{user_id}/require-password-reset")
    def require_user_password_reset(
        user_id: str, user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_admin_permission(user, "manage_users", "edit")
        target = auth.get_user(user_id)
        if (
            target is not None
            and target["role"] == "manager"
            and user["role"] != "manager"
        ):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "Only a manager can require a password reset for another manager.",
            )
        try:
            auth.force_password_reset(user_id, user["id"])
        except ValueError as error:
            raise HTTPException(UNPROCESSABLE_STATUS, str(error)) from error
        return {"status": "password_reset_required"}

    @app.get("/manager/permission-templates")
    def list_permission_templates(
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
        role: str = Query("user"),
    ) -> list[dict]:
        enforce_admin_permission(user, "manage_permission_templates", "read")
        try:
            return auth.list_permission_templates(role, user["id"])
        except ValueError as error:
            raise HTTPException(UNPROCESSABLE_STATUS, str(error)) from error

    @app.post(
        "/manager/permission-templates",
        status_code=status.HTTP_201_CREATED,
    )
    def create_permission_template(
        payload: PermissionTemplateRequest,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_admin_permission(user, "manage_permission_templates", "create")
        try:
            return auth.save_permission_template(
                payload.name, payload.permissions, user["id"], role=payload.role
            )
        except ValueError as error:
            raise HTTPException(UNPROCESSABLE_STATUS, str(error)) from error

    @app.put("/manager/permission-templates/{template_id}")
    def update_permission_template(
        template_id: str, payload: PermissionTemplateRequest,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_admin_permission(user, "manage_permission_templates", "edit")
        try:
            return auth.save_permission_template(
                payload.name, payload.permissions, user["id"], template_id,
                role=payload.role,
            )
        except ValueError as error:
            raise HTTPException(UNPROCESSABLE_STATUS, str(error)) from error

    @app.delete("/manager/permission-templates/{template_id}")
    def delete_permission_template(
        template_id: str, user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_admin_permission(user, "manage_permission_templates", "delete")
        try:
            auth.delete_permission_template(template_id, user["id"])
        except ValueError as error:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from error
        return {"status": "deleted"}

    @app.get("/api/chat-permission-templates")
    def list_chat_permission_templates(
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> list[dict]:
        enforce_permission(user, "chat", "read")
        templates = [
            {
                "id": row["id"],
                "name": row["name"],
                "permissions": normalize_chat_permissions(
                    json.loads(row["permissions_json"])
                ),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "is_builtin": False,
            }
            for row in auth.connection.execute(
                "SELECT id, name, permissions_json, created_at, updated_at "
                "FROM chat_permission_templates "
                "ORDER BY name COLLATE NOCASE"
            ).fetchall()
        ]
        return builtin_chat_permission_templates() + templates

    @app.post(
        "/api/chat-permission-templates",
        status_code=status.HTTP_201_CREATED,
    )
    def create_user_chat_permission_template(
        payload: ChatPermissionTemplateRequest,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_permission(user, "chat", "edit")
        name = payload.name.strip()
        if not name:
            raise HTTPException(UNPROCESSABLE_STATUS, "Template name is required.")
        if name.casefold() in {
            template["name"].casefold()
            for template in builtin_chat_permission_templates()
        }:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "That name is reserved for a built-in chat rule set.",
            )
        template_id = uuid.uuid4().hex
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        permissions = chat_permissions_from_payload(payload)
        try:
            with auth.connection:
                auth.connection.execute(
                    "INSERT INTO chat_permission_templates "
                    "(id, name, permissions_json, created_by, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        template_id, name,
                        json.dumps(permissions, sort_keys=True),
                        user["id"], now, now,
                    ),
                )
        except sqlite3.IntegrityError as error:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "A chat rule set with that name already exists.",
            ) from error
        auth.audit(
            user["id"], "chat_permission_template_created",
            "chat_permission_template", template_id, {"name": name},
        )
        return {
            "id": template_id, "name": name, "permissions": permissions,
            "created_at": now, "updated_at": now, "is_builtin": False,
        }

    @app.get("/manager/chat-permission-templates")
    def list_manager_chat_permission_templates(
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> list[dict]:
        enforce_admin_permission(user, "manage_permission_templates", "read")
        templates = [
            {
                "id": row["id"],
                "name": row["name"],
                "permissions": normalize_chat_permissions(
                    json.loads(row["permissions_json"])
                ),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "is_builtin": False,
            }
            for row in auth.connection.execute(
                "SELECT id, name, permissions_json, created_at, updated_at "
                "FROM chat_permission_templates ORDER BY name COLLATE NOCASE"
            ).fetchall()
        ]
        return builtin_chat_permission_templates() + templates

    @app.post(
        "/manager/chat-permission-templates",
        status_code=status.HTTP_201_CREATED,
    )
    def create_chat_permission_template(
        payload: ChatPermissionTemplateRequest,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_admin_permission(user, "manage_permission_templates", "create")
        name = payload.name.strip()
        if not name:
            raise HTTPException(UNPROCESSABLE_STATUS, "Template name is required.")
        if name.casefold() in {
            template["name"].casefold()
            for template in builtin_chat_permission_templates()
        }:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "That name is reserved for a built-in chat rule set.",
            )
        template_id = uuid.uuid4().hex
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        permissions = chat_permissions_from_payload(payload)
        try:
            with auth.connection:
                auth.connection.execute(
                    "INSERT INTO chat_permission_templates "
                    "(id, name, permissions_json, created_by, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        template_id, name,
                        json.dumps(permissions, sort_keys=True),
                        user["id"], now, now,
                    ),
                )
        except sqlite3.IntegrityError as error:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "A chat rule set with that name already exists.",
            ) from error
        auth.audit(
            user["id"], "chat_permission_template_created",
            "chat_permission_template", template_id, {"name": name},
        )
        return {
            "id": template_id, "name": name, "permissions": permissions,
            "created_at": now, "updated_at": now, "is_builtin": False,
        }

    @app.put("/manager/chat-permission-templates/{template_id}")
    def update_chat_permission_template(
        template_id: str, payload: ChatPermissionTemplateRequest,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_admin_permission(user, "manage_permission_templates", "edit")
        if template_id.startswith("builtin-chat-"):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "Built-in chat rule sets cannot be edited.",
            )
        name = payload.name.strip()
        if not name:
            raise HTTPException(UNPROCESSABLE_STATUS, "Template name is required.")
        if name.casefold() in {
            template["name"].casefold()
            for template in builtin_chat_permission_templates()
        }:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "That name is reserved for a built-in chat rule set.",
            )
        permissions = chat_permissions_from_payload(payload)
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        try:
            with auth.connection:
                cursor = auth.connection.execute(
                    "UPDATE chat_permission_templates SET name=?, permissions_json=?, "
                    "updated_at=? WHERE id=?",
                    (name, json.dumps(permissions, sort_keys=True), now, template_id),
                )
                if cursor.rowcount == 0:
                    raise HTTPException(
                        status.HTTP_404_NOT_FOUND, "Chat rule set not found."
                    )
        except sqlite3.IntegrityError as error:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "A chat rule set with that name already exists.",
            ) from error
        auth.audit(
            user["id"], "chat_permission_template_updated",
            "chat_permission_template", template_id, {"name": name},
        )
        return {
            "id": template_id, "name": name, "permissions": permissions,
            "updated_at": now,
        }

    @app.delete("/manager/chat-permission-templates/{template_id}")
    def delete_chat_permission_template(
        template_id: str, user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_admin_permission(user, "manage_permission_templates", "delete")
        if template_id.startswith("builtin-chat-"):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "Built-in chat rule sets cannot be deleted.",
            )
        with auth.connection:
            cursor = auth.connection.execute(
                "DELETE FROM chat_permission_templates WHERE id=?", (template_id,)
            )
            if cursor.rowcount == 0:
                raise HTTPException(
                    status.HTTP_404_NOT_FOUND, "Chat rule set not found."
                )
            auth.connection.execute(
                "UPDATE chat_members SET permission_template_id=NULL "
                "WHERE permission_template_id=?",
                (template_id,),
            )
            auth.connection.execute(
                "UPDATE chat_invitations SET permission_template_id=NULL "
                "WHERE permission_template_id=?",
                (template_id,),
            )
        auth.audit(
            user["id"], "chat_permission_template_deleted",
            "chat_permission_template", template_id, {},
        )
        return {"status": "deleted"}

    @app.patch("/manager/users/{user_id}")
    def update_user(
        user_id: str, payload: UpdateUserRequest,
        user: dict = Depends(current_user), auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_admin_permission(user, "manage_users", "edit")
        try:
            return auth.update_user(
                user_id, role=payload.role, active=payload.active,
                actor_id=user["id"], permissions=payload.permissions,
                permission_template_id=payload.permission_template_id,
            )
        except ValueError as error:
            raise HTTPException(UNPROCESSABLE_STATUS, str(error)) from error

    @app.delete("/manager/users/{user_id}")
    def delete_user(
        user_id: str, user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_admin_permission(user, "manage_users", "delete")
        try:
            auth.delete_user(user_id, user["id"])
        except ValueError as error:
            raise HTTPException(UNPROCESSABLE_STATUS, str(error)) from error
        except sqlite3.IntegrityError as error:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Delete this manager's subordinate accounts before deleting the manager.",
            ) from error
        return {"status": "deleted"}

    @app.get("/manager/settings")
    def manager_settings(
        user: dict = Depends(current_user), auth: AuthStore = Depends(get_auth_store)
    ) -> dict:
        enforce_admin_permission(user, "manage_settings", "read")
        return auth.get_settings()

    def verify_telegram_bot_token(token: str) -> dict:
        try:
            result = telegram_api_request(token, "getMe")
        except urllib.error.HTTPError as error:
            if error.code == 404:
                detail = (
                    "Telegram rejected the bot token (HTTP 404 Not Found). "
                    "Check that the complete token from @BotFather is "
                    "correct and has not been revoked."
                )
            else:
                detail = str(error).replace(token, "[redacted]")
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY,
                f"Telegram connection test failed: {detail}",
            ) from error
        except (
            OSError,
            RuntimeError,
            json.JSONDecodeError,
            urllib.error.URLError,
        ) as error:
            detail = str(error).replace(token, "[redacted]")
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY,
                f"Telegram connection test failed: {detail}",
            ) from error
        username = result.get("username")
        return {
            "connected": True,
            "username": username if isinstance(username, str) else "",
        }

    @app.post("/manager/settings/telegram/test")
    def test_telegram_bot(
        payload: dict[str, Any],
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_admin_permission(user, "manage_settings", "read")
        requested_token = payload.get("token", "")
        if not isinstance(requested_token, str) or len(requested_token) > 256:
            raise HTTPException(
                UNPROCESSABLE_STATUS,
                "Telegram bot token must be text of at most 256 characters.",
            )
        token = requested_token.strip() or telegram_bot_token(auth)
        if not token:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "Enter a bot token or save one before testing the connection.",
            )
        return verify_telegram_bot_token(token)

    @app.post("/manager/settings/telegram/connect")
    def connect_telegram_bot(
        payload: dict[str, Any],
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_admin_permission(user, "manage_settings", "edit")
        token = payload.get("token", "")
        if not isinstance(token, str) or len(token) > 256:
            raise HTTPException(
                UNPROCESSABLE_STATUS,
                "Telegram bot token must be text of at most 256 characters.",
            )
        token = token.strip()
        if not token:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "Enter a bot token before connecting.",
            )
        result = verify_telegram_bot_token(token)
        try:
            auth.set_settings(
                {
                    "telegram_bot_token": token,
                    "telegram_bot_username": result["username"],
                },
                user["id"],
            )
        except ValueError as error:
            raise HTTPException(
                UNPROCESSABLE_STATUS, str(error)
            ) from error
        return {**result, "configured": True}

    def telegram_bot_token(auth: AuthStore) -> str:
        return (
            auth.get_secret_setting("telegram_bot_token")
            or os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        )

    def telegram_api_request(
        token: str, method: str, params: dict[str, Any] | None = None
    ) -> dict:
        url = f"https://api.telegram.org/bot{token}/{method}"
        data = None
        if params:
            url += "?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(url, data=data)
        request.add_header("User-Agent", "LabManager")
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if not payload.get("ok"):
            raise RuntimeError(payload.get("description") or "Telegram API error")
        return payload["result"]

    @app.get("/api/sticker-packs/{name}")
    def get_sticker_pack(
        name: str,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        token = telegram_bot_token(auth)
        if not token:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Telegram sticker integration is not configured.",
            )
        try:
            pack = telegram_api_request(
                token, "getStickerSet", {"name": name}
            )
        except (OSError, RuntimeError, json.JSONDecodeError, urllib.error.URLError) as error:
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY,
                f"Could not load Telegram sticker pack: {error}",
            ) from error
        stickers = pack.get("stickers") or []
        return {
            "id": name,
            "title": pack.get("title") or name,
            "emojis": [str(sticker.get("emoji") or "") for sticker in stickers],
            "stickers": [
                {
                    "file_id": sticker.get("file_id"),
                    "emoji": sticker.get("emoji") or "",
                    "is_animated": bool(sticker.get("is_animated")),
                    "is_video": bool(sticker.get("is_video")),
                }
                for sticker in stickers
            ],
            "images": [
                f"/api/sticker-packs/{urllib.parse.quote(name, safe='')}/files/"
                f"{urllib.parse.quote(str(sticker['file_id']), safe='')}"
                for sticker in stickers
                if sticker.get("file_id")
            ],
        }

    @app.get("/api/sticker-packs/{name}/files/{file_id}")
    def download_sticker_file(
        name: str,
        file_id: str,
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> Response:
        token = telegram_bot_token(auth)
        if not token:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Telegram sticker integration is not configured.",
            )
        try:
            file_info = telegram_api_request(
                token, "getFile", {"file_id": file_id}
            )
            file_path = str(file_info.get("file_path") or "")
            if not file_path:
                raise RuntimeError("Telegram did not return a file path.")
            download_url = (
                f"https://api.telegram.org/file/bot{token}/{file_path}"
            )
            request = urllib.request.Request(download_url)
            request.add_header("User-Agent", "LabManager")
            with urllib.request.urlopen(request, timeout=30) as response:
                data = response.read()
                content_type = response.headers.get_content_type()
        except (OSError, RuntimeError, json.JSONDecodeError, urllib.error.URLError) as error:
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY,
                f"Could not download Telegram sticker: {error}",
            ) from error
        return Response(
            content=data,
            media_type=content_type or mimetypes.guess_type(file_path)[0]
            or "application/octet-stream",
        )

    @app.put("/manager/settings")
    def update_settings(
        payload: dict[str, Any], user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_admin_permission(user, "manage_settings", "edit")
        try:
            return auth.set_settings(payload, user["id"])
        except ValueError as error:
            raise HTTPException(UNPROCESSABLE_STATUS, str(error)) from error

    @app.get("/manager/audit")
    def manager_audit(
        user: dict = Depends(current_user), auth: AuthStore = Depends(get_auth_store),
        database: Database = Depends(get_database),
        limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0),
    ) -> list[dict]:
        enforce_admin_permission(user, "view_tracking", "read")
        account_rows = auth.list_audit(limit, offset)
        private_journal_filter = (
            "WHERE entity_type!='journal' " if user["role"] == "manager" else ""
        )
        lab_rows = database.fetchall(
            "SELECT id, actor_id, entity_type, entity_id, action, details, before_json, "
            "after_json, created_at FROM audit_log "
            f"{private_journal_filter}ORDER BY id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        )
        usernames = {
            account["id"]: account["username"] for account in auth.list_users()
        }
        records = [
            {
                **dict(row),
                "actor": (
                    usernames.get(row["actor_id"], "Unknown")
                    if row["actor_id"] else "System"
                ),
                "source": "lab",
                "before": json.loads(row["before_json"]) if row["before_json"] else None,
                "after": json.loads(row["after_json"]) if row["after_json"] else None,
            }
            for row in lab_rows
        ]
        records.extend({**row, "source": "account"} for row in account_rows)
        return sorted(records, key=lambda row: row["created_at"], reverse=True)[:limit]

    @app.get("/manager/sessions")
    def manager_sessions(
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> list[dict]:
        enforce_admin_permission(user, "view_tracking", "read")
        return auth.list_online_users()

    @app.get("/manager/network-activity")
    def manager_network_activity(
        user: dict = Depends(current_user),
    ) -> dict:
        enforce_admin_permission(user, "view_statistics", "read")
        return app.state.network_activity.snapshot()

    @app.get("/manager/statistics")
    def manager_statistics(
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
        database: Database = Depends(get_database),
    ) -> dict:
        enforce_admin_permission(user, "view_statistics", "read")
        usage = shutil.disk_usage(app.state.lab_path.parent)
        auth_bytes = (
            app.state.auth_path.stat().st_size
            if app.state.auth_path.exists() else 0
        )
        lab_bytes = (
            app.state.lab_path.stat().st_size
            if app.state.lab_path.exists() else 0
        )
        record_tables = {
            "reagents": "reagents",
            "mixtures": "mixtures",
            "protocols": "protocols",
            "inventory": "inventory_items",
            "journal_entries": "journal_entries",
        }
        record_counts = {
            label: int(database.fetchone(
                f"SELECT COUNT(*) AS count FROM {table} WHERE archived=0"
            )["count"])
            for label, table in record_tables.items()
        }
        archived_count = sum(
            int(database.fetchone(
                f"SELECT COUNT(*) AS count FROM {table} e "
                "WHERE e.archived=1 AND NOT EXISTS ("
                "SELECT 1 FROM lab_trash t "
                "WHERE t.entity_type=? AND t.entity_id=e.id)",
                (kind,),
            )["count"])
            for kind, table in (
                ("reagent", "reagents"),
                ("mixture", "mixtures"),
                ("protocol", "protocols"),
                ("inventory", "inventory_items"),
                ("journal", "journal_entries"),
            )
        )
        user_counts = auth.connection.execute(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN active=1 THEN 1 ELSE 0 END) AS active "
            "FROM auth_users"
        ).fetchone()
        login_count = auth.connection.execute(
            "SELECT COUNT(*) AS count FROM manager_audit "
            "WHERE action='login_succeeded'"
        ).fetchone()["count"]
        presence_rows = auth.list_user_presence()
        presence_statuses = ("online", "away", "do_not_disturb", "offline")
        all_user_presence = {status: 0 for status in presence_statuses}
        online_user_presence = {status: 0 for status in presence_statuses}
        for presence_row in presence_rows:
            presence = presence_row.get("presence", "offline")
            if presence not in all_user_presence:
                presence = "offline"
            all_user_presence[presence] += 1
            if presence != "offline":
                online_user_presence[presence] += 1
        total_users = int(user_counts["total"] or 0)
        all_user_presence["offline"] += max(0, total_users - len(presence_rows))
        online_users = sum(online_user_presence.values())
        chat_counts = auth.connection.execute(
            "SELECT SUM(CASE WHEN is_public=0 THEN 1 ELSE 0 END) AS private, "
            "SUM(CASE WHEN is_public=1 THEN 1 ELSE 0 END) AS public "
            "FROM chat_rooms"
        ).fetchone()
        chat_messages = auth.connection.execute(
            "SELECT COUNT(*) AS count FROM chat_messages"
        ).fetchone()["count"]
        pending_invitations = auth.connection.execute(
            "SELECT COUNT(*) AS count FROM chat_invitations"
        ).fetchone()["count"]
        today = datetime.now(timezone.utc).date()
        activity_dates = [
            (today - timedelta(days=offset)).isoformat()
            for offset in range(6, -1, -1)
        ]
        activity_start = activity_dates[0]
        workload_by_date = {
            day: {
                "date": day,
                "workspace_changes": 0,
                "chat_messages": 0,
                "successful_logins": 0,
            }
            for day in activity_dates
        }
        lab_activity_rows = database.connection.execute(
            "SELECT substr(created_at, 1, 10) AS activity_date, COUNT(*) AS count "
            "FROM audit_log WHERE created_at>=? GROUP BY activity_date",
            (activity_start,),
        ).fetchall()
        for row in lab_activity_rows:
            if row["activity_date"] in workload_by_date:
                workload_by_date[row["activity_date"]]["workspace_changes"] = int(
                    row["count"]
                )
        chat_activity_rows = auth.connection.execute(
            "SELECT substr(created_at, 1, 10) AS activity_date, COUNT(*) AS count "
            "FROM chat_messages WHERE created_at>=? GROUP BY activity_date",
            (activity_start,),
        ).fetchall()
        for row in chat_activity_rows:
            if row["activity_date"] in workload_by_date:
                workload_by_date[row["activity_date"]]["chat_messages"] = int(
                    row["count"]
                )
        login_activity_rows = auth.connection.execute(
            "SELECT substr(created_at, 1, 10) AS activity_date, COUNT(*) AS count "
            "FROM manager_audit WHERE action='login_succeeded' AND created_at>=? "
            "GROUP BY activity_date",
            (activity_start,),
        ).fetchall()
        for row in login_activity_rows:
            if row["activity_date"] in workload_by_date:
                workload_by_date[row["activity_date"]]["successful_logins"] = int(
                    row["count"]
                )
        week_ago = (
            datetime.now(timezone.utc) - timedelta(days=7)
        ).replace(microsecond=0).isoformat()
        manager_activity = auth.connection.execute(
            "SELECT COUNT(*) AS count FROM manager_audit WHERE created_at>=?",
            (week_ago,),
        ).fetchone()["count"]
        lab_activity = database.fetchone(
            "SELECT COUNT(*) AS count FROM audit_log WHERE created_at>=?",
            (week_ago,),
        )["count"]
        return {
            "disk_total_bytes": usage.total,
            "disk_used_bytes": usage.used,
            "disk_available_bytes": usage.free,
            "auth_database_bytes": auth_bytes,
            "lab_database_bytes": lab_bytes,
            "database_bytes": auth_bytes + lab_bytes,
            "statistics": {
                **record_counts,
                "archived_records": archived_count,
                "total_users": int(user_counts["total"] or 0),
                "active_users": int(user_counts["active"] or 0),
                "login_count": int(login_count),
                "online_users": online_users,
                "private_chats": int(chat_counts["private"] or 0),
                "public_chats": int(chat_counts["public"] or 0),
                "chat_messages": int(chat_messages),
                "pending_invitations": int(pending_invitations),
                "activity_last_7_days": (
                    int(manager_activity) + int(lab_activity)
                ),
                "inventory_transactions": int(database.fetchone(
                    "SELECT COUNT(*) AS count FROM inventory_transactions"
                )["count"]),
            },
            "presence_statistics": {
                "all_users": all_user_presence,
                "online_users": online_user_presence,
            },
            "workload_activity": list(workload_by_date.values()),
        }

    @app.get("/manager/archived")
    def manager_archived(
        user: dict = Depends(current_user), database: Database = Depends(get_database),
        auth: AuthStore = Depends(get_auth_store),
    ) -> list[dict]:
        enforce_admin_permission(user, "restore_archived", "restore")
        rows = database.archived_entities()
        rows = [
            row for row in rows
            if row["entity_type"] != "journal"
            or row.get("owner_id") == user["id"]
        ]
        grouped: dict[str, list[dict]] = {}
        for row in rows:
            grouped.setdefault(row["entity_type"], []).append(row)
        for kind, entities in grouped.items():
            names = entity_actor_names(
                database, auth, kind, [int(entity["id"]) for entity in entities]
            )
            for entity in entities:
                entity.update(names[int(entity["id"])])
        return rows

    @app.get("/manager/trash")
    def manager_trash(
        user: dict = Depends(current_user), database: Database = Depends(get_database),
        auth: AuthStore = Depends(get_auth_store),
    ) -> list[dict]:
        enforce_admin_permission(user, "restore_archived", "restore")
        settings = auth.get_settings()
        retention_days = settings.get("trash_retention_days", 30)
        database.purge_expired_trash(retention_days)
        rows = database.trash_entities(
            user["id"], include_all=user["role"] == "manager"
        )
        rows = [
            row for row in rows
            if row["entity_type"] != "journal"
            or row.get("owner_id") == user["id"]
        ]
        expired = {
            (row["entity_type"], row["entity_id"])
            for row in database.fetchall(
                "SELECT entity_type, entity_id FROM lab_trash "
                "WHERE deleted_at < datetime('now', ?)",
                (f"-{retention_days} days",),
            )
        }
        for row in rows:
            row["expired"] = (row["entity_type"], row["id"]) in expired
        return rows

    @app.post("/manager/trash/{kind}/{entity_id}/restore")
    def restore_from_trash(
        kind: str, entity_id: int, user: dict = Depends(current_user),
        database: Database = Depends(get_database),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_admin_permission(user, "restore_archived", "restore")
        if kind not in ENTITY_TABLES:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unsupported record type.")
        retention_days = auth.get_settings().get("trash_retention_days", 30)
        database.purge_expired_trash(retention_days)
        deleted = database.fetchone(
            "SELECT deleted_by, deleted_at FROM lab_trash "
            "WHERE entity_type=? AND entity_id=?",
            (kind, entity_id),
        )
        if deleted is not None and database.fetchone(
            "SELECT 1 WHERE ? < datetime('now', ?)",
            (deleted["deleted_at"], f"-{retention_days} days"),
        ):
            raise HTTPException(
                status.HTTP_410_GONE, "This Trash item has passed its retention period."
            )
        if deleted is None or (
            user["role"] != "manager" and deleted["deleted_by"] != user["id"]
        ):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Trash item not found.")
        if kind == "journal":
            enforce_journal_owner(database, user, entity_id)
        database.actor_id = user["id"]
        try:
            database.restore_trash_entity(kind, entity_id)
        except ValueError as error:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from error
        return {"status": "restored"}

    @app.post("/manager/trash/empty")
    def empty_trash(
        user: dict = Depends(current_user),
        database: Database = Depends(get_database),
    ) -> dict:
        enforce_admin_permission(user, "restore_archived", "restore")
        database.actor_id = user["id"]
        return database.empty_trash(
            None if user["role"] == "manager" else user["id"],
            journal_owner_id=user["id"],
        )

    @app.get("/manager/backup")
    def backup_server(
        user: dict = Depends(current_user),
        auth: AuthStore = Depends(get_auth_store),
    ) -> StreamingResponse:
        enforce_admin_permission(user, "backup", "create")
        archive = io.BytesIO()
        with tempfile.TemporaryDirectory(prefix="labmanager-backup-") as temporary:
            temporary_path = Path(temporary)
            snapshots = []
            for name, source_path in (
                ("auth.sqlite3", app.state.auth_path),
                ("lab.sqlite3", app.state.lab_path),
            ):
                source = sqlite3.connect(source_path, timeout=30)
                snapshot_path = temporary_path / name
                destination = sqlite3.connect(snapshot_path)
                try:
                    source.backup(destination)
                    if name == "lab.sqlite3":
                        destination.executescript(
                            """
                            DELETE FROM journal_entries;
                            DELETE FROM journal_versions;
                            DELETE FROM journal_shares;
                            DELETE FROM attachments WHERE entity_type='journal';
                            DELETE FROM audit_log WHERE entity_type='journal';
                            UPDATE inventory_transactions SET journal_id=NULL;
                            """
                        )
                        destination.commit()
                finally:
                    destination.close()
                    source.close()
                snapshots.append((name, snapshot_path))
            config = app.state.config_path
            if config is not None and config.is_file():
                snapshots.append((config.name, config))
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
                for name, path in snapshots:
                    bundle.write(path, name)
        archive.seek(0)
        auth.audit(
            user["id"], "backup_created", "backup", None,
            {"filename": "labmanager-backup.zip"},
        )
        return StreamingResponse(
            archive,
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="labmanager-backup.zip"'},
        )

    @app.post("/manager/archived/{kind}/{entity_id}/restore")
    def restore_archived(
        kind: str, entity_id: int, user: dict = Depends(current_user),
        database: Database = Depends(get_database),
    ) -> dict:
        enforce_admin_permission(user, "restore_archived", "restore")
        if kind not in ENTITY_TABLES:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unsupported record type.")
        if kind == "journal":
            enforce_journal_owner(database, user, entity_id)
        database.actor_id = user["id"]
        try:
            database.restore_entity(kind, entity_id)
        except ValueError as error:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from error
        return {"status": "restored"}

    @app.post("/manager/archived/{kind}/{entity_id}/trash")
    def move_archived_to_trash(
        kind: str, entity_id: int, user: dict = Depends(current_user),
        database: Database = Depends(get_database),
    ) -> dict:
        enforce_admin_permission(user, "restore_archived", "restore")
        if kind not in ENTITY_TABLES:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unsupported record type.")
        if kind == "journal":
            enforce_journal_owner(database, user, entity_id)
        entity = database.fetchone(
            f"SELECT archived FROM {ENTITY_TABLES[kind]} WHERE id=?",
            (entity_id,),
        )
        already_trashed = database.fetchone(
            "SELECT 1 FROM lab_trash WHERE entity_type=? AND entity_id=?",
            (kind, entity_id),
        )
        if entity is None or not entity["archived"] or already_trashed:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Archived item not found.")
        database.actor_id = user["id"]
        try:
            database.trash_entity(kind, entity_id, user["id"])
        except ValueError as error:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from error
        return {"status": "trashed"}

    @app.delete("/manager/archived/{kind}/{entity_id}")
    def delete_archived(
        kind: str, entity_id: int, user: dict = Depends(current_user),
        database: Database = Depends(get_database),
    ) -> dict:
        enforce_admin_permission(user, "restore_archived", "restore")
        if kind not in ENTITY_TABLES:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unsupported record type.")
        if kind == "journal":
            enforce_journal_owner(database, user, entity_id)
        database.actor_id = user["id"]
        try:
            database.delete_archived_entity(kind, entity_id)
        except ValueError as error:
            status_code = (
                status.HTTP_409_CONFLICT
                if "Cannot permanently delete" in str(error)
                else status.HTTP_404_NOT_FOUND
            )
            raise HTTPException(status_code, str(error)) from error
        return {"status": "deleted"}

    @app.get("/api/lab/{kind}")
    def list_lab_entities(
        kind: str, user: dict = Depends(current_user),
        database: Database = Depends(get_database),
        auth: AuthStore = Depends(get_auth_store),
        limit: int = Query(500, ge=1, le=1000),
        include_archived: bool = False,
    ) -> list[dict]:
        table = ENTITY_TABLES.get(kind)
        if table is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unsupported record type.")
        clauses = []
        parameters: list[Any] = []
        if not include_archived:
            clauses.append("archived=0")
        if kind == "journal":
            if user["role"] == "manager" or not user.get(
                "permissions", {}
            ).get("journal", {}).get("read", False):
                clauses.append("owner_id=?")
                parameters.append(user["id"])
            else:
                clauses.append(
                    "(owner_id=? OR id IN (SELECT journal_id FROM journal_shares "
                    "WHERE user_id=? AND can_view=1))"
                )
                parameters.extend((user["id"], user["id"]))
        else:
            enforce_permission(user, kind, "read")
        where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
        parameters.append(limit)
        rows = [
            dict(row) for row in database.fetchall(
                f"SELECT * FROM {table} {where}ORDER BY modified_at DESC LIMIT ?",
                parameters,
            )
        ]
        if can_view_creators(user):
            names = entity_actor_names(
                database, auth, kind, [int(row["id"]) for row in rows]
            )
            for row in rows:
                row.update(names[int(row["id"])])
        return rows

    @app.get("/api/lab/{kind}/{entity_id}")
    def get_lab_entity(
        kind: str, entity_id: int, user: dict = Depends(current_user),
        database: Database = Depends(get_database),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        if kind not in ENTITY_TABLES:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unsupported record type.")
        if kind == "journal":
            enforce_journal_access(database, user, entity_id, "read")
        else:
            enforce_permission(user, kind, "read")
        record = read_entity(database, kind, entity_id)
        if can_view_creators(user):
            record.update(entity_actor_names(
                database, auth, kind, [entity_id]
            )[entity_id])
        return record

    @app.get("/api/lab/{kind}/{entity_id}/dependencies")
    def get_lab_dependencies(
        kind: str, entity_id: int, user: dict = Depends(current_user),
        database: Database = Depends(get_database),
    ) -> list[dict]:
        if kind not in ENTITY_TABLES:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unsupported record type.")
        if kind == "journal":
            enforce_journal_access(database, user, entity_id, "read")
        else:
            enforce_permission(user, kind, "read")
        return database.entity_dependencies(kind, entity_id)

    @app.get("/api/lab/{kind}/{entity_id}/history")
    def get_lab_history(
        kind: str, entity_id: int, user: dict = Depends(current_user),
        database: Database = Depends(get_database),
        auth: AuthStore = Depends(get_auth_store),
    ) -> list[dict]:
        if kind not in ENTITY_TABLES:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unsupported record type.")
        enforce_permission(user, kind, "history")
        if kind == "journal":
            enforce_journal_access(database, user, entity_id, "read")
        version_table = {
            "reagent": ("reagent_versions", "reagent_id"),
            "mixture": ("mixture_versions", "mixture_id"),
            "protocol": ("protocol_versions", "protocol_id"),
            "journal": ("journal_versions", "journal_id"),
        }.get(kind)
        if version_table is None:
            rows = database.fetchall(
                "SELECT id, action AS version, created_at, actor_id, "
                "before_json, after_json "
                "FROM audit_log WHERE entity_type=? AND entity_id=? "
                "AND (before_json IS NOT NULL OR after_json IS NOT NULL) "
                "ORDER BY id DESC LIMIT 100",
                (kind, entity_id),
            )
            return [
                {
                    "version": row["version"],
                    "created_at": row["created_at"],
                    "edited_by": (
                        (auth.get_user(row["actor_id"]) or {}).get("username")
                        if row["actor_id"] else None
                    ) or "Unknown",
                    "snapshot": {
                        "before": json.loads(row["before_json"])
                        if row["before_json"] else None,
                        "after": json.loads(row["after_json"])
                        if row["after_json"] else None,
                    },
                }
                for row in rows
            ]

        table, key = version_table
        rows = database.fetchall(
            f"SELECT version, snapshot_json, created_at, created_by FROM {table} "
            f"WHERE {key}=? ORDER BY version DESC LIMIT 100",
            (entity_id,),
        )
        actor_names: dict[str, str] = {}
        result = []
        for row in rows:
            actor_id = row["created_by"]
            if actor_id and actor_id not in actor_names:
                actor = auth.get_user(actor_id)
                actor_names[actor_id] = (
                    actor["username"] if actor is not None else "Unknown"
                )
            result.append({
                "version": row["version"],
                "created_at": row["created_at"],
                "edited_by": actor_names.get(actor_id, "Unknown"),
                "snapshot": json.loads(row["snapshot_json"]),
            })
        return result

    @app.post("/api/lab/{kind}/{entity_id}/history/{version}/revert")
    def revert_lab_history(
        kind: str, entity_id: int, version: int,
        user: dict = Depends(current_user),
        database: Database = Depends(get_database),
    ) -> dict:
        if kind not in {"reagent", "mixture", "protocol", "journal"}:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND,
                "This record type does not support version reverts.",
            )
        enforce_revert_permission(user, kind)
        if kind == "journal":
            enforce_journal_access(database, user, entity_id, "edit")
        database.actor_id = user["id"]
        try:
            database.revert_entity_version(kind, entity_id, version)
        except ValueError as error:
            if "history version is unavailable" in str(error):
                raise HTTPException(
                    status.HTTP_404_NOT_FOUND, str(error)
                ) from error
            raise HTTPException(UNPROCESSABLE_STATUS, str(error)) from error
        except sqlite3.IntegrityError as error:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "The historical version could not be restored.",
            ) from error
        return {"status": "reverted", "version": version}

    @app.get("/api/lab/{kind}/{entity_id}/files")
    def list_entity_files(
        kind: str, entity_id: int, user: dict = Depends(current_user),
        database: Database = Depends(get_database),
    ) -> list[dict]:
        if kind not in ENTITY_TABLES:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unsupported record type.")
        if kind == "journal":
            enforce_journal_access(database, user, entity_id, "read")
        else:
            enforce_permission(user, kind, "read")
        return [
            {
                "id": row["id"], "file_name": row["file_name"],
                "mime_type": row["mime_type"], "created_at": row["created_at"],
            }
            for row in database.attachments_for(kind, entity_id)
        ]

    @app.post("/api/lab/{kind}/{entity_id}/files", status_code=status.HTTP_201_CREATED)
    async def upload_entity_file(
        kind: str, entity_id: int, request: Request,
        user: dict = Depends(current_user),
    ) -> dict:
        if kind not in ENTITY_TABLES:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unsupported record type.")
        if kind == "journal":
            enforce_journal_access(database, user, entity_id, "edit")
        else:
            enforce_permission(user, kind, "edit")
        filename = Path(
            request.query_params.get("filename", "").replace("\\", "/")
        ).name.strip()
        if not filename or filename in {".", ".."}:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, "A file name is required."
            )
        content = await request.body()
        if not content or len(content) > 50 * 1024 * 1024:
            raise HTTPException(
                status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                "Files must be between 1 byte and 50 MB.",
            )
        database = Database(str(request.app.state.lab_path))
        try:
            database.actor_id = user["id"]
            with tempfile.TemporaryDirectory(prefix="labmanager-upload-") as temporary:
                source = Path(temporary) / filename
                source.write_bytes(content)
                try:
                    attachment_id = database.add_attachment(kind, entity_id, str(source))
                except ValueError as error:
                    raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from error
            row = database.fetchone(
                "SELECT id, file_name, mime_type, created_at FROM attachments WHERE id=?",
                (attachment_id,),
            )
            return dict(row)
        finally:
            database.close()

    @app.get("/api/lab/{kind}/{entity_id}/files/{attachment_id}")
    def download_entity_file(
        kind: str, entity_id: int, attachment_id: int,
        user: dict = Depends(current_user),
        database: Database = Depends(get_database),
    ) -> FileResponse:
        if kind not in ENTITY_TABLES:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unsupported record type.")
        if kind == "journal":
            enforce_journal_access(database, user, entity_id, "read")
        else:
            enforce_permission(user, kind, "read")
        row = database.fetchone(
            "SELECT file_name, file_path, mime_type FROM attachments "
            "WHERE id=? AND entity_type=? AND entity_id=?",
            (attachment_id, kind, entity_id),
        )
        if row is None or not Path(row["file_path"]).is_file():
            raise HTTPException(status.HTTP_404_NOT_FOUND, "File not found.")
        return FileResponse(
            row["file_path"], media_type=row["mime_type"] or "application/octet-stream",
            filename=row["file_name"],
        )

    @app.delete("/api/lab/{kind}/{entity_id}/files/{attachment_id}")
    def delete_entity_file(
        kind: str, entity_id: int, attachment_id: int,
        user: dict = Depends(current_user),
        database: Database = Depends(get_database),
    ) -> dict:
        if kind not in ENTITY_TABLES:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unsupported record type.")
        if kind == "journal":
            enforce_journal_access(database, user, entity_id, "edit")
        else:
            enforce_permission(user, kind, "edit")
        database.actor_id = user["id"]
        if not database.remove_attachment(attachment_id, kind, entity_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "File not found.")
        return {"status": "removed"}

    @app.get("/api/lab/journal/{entity_id}/shares")
    def get_journal_shares(
        entity_id: int, user: dict = Depends(current_user),
        database: Database = Depends(get_database),
        auth: AuthStore = Depends(get_auth_store),
    ) -> list[dict]:
        enforce_journal_owner(database, user, entity_id)
        users = {
            account["id"]: account for account in auth.list_users()
            if account["role"] != "manager"
        }
        shares = []
        for row in database.journal_shares(entity_id):
            account = users.get(row["user_id"])
            if account is None:
                continue
            shares.append({
                "user_id": row["user_id"],
                "username": account["username"],
                "can_view": bool(row["can_view"]),
                "can_edit": bool(row["can_edit"]),
                "shared_by": row["shared_by"],
                "created_at": row["created_at"],
                "modified_at": row["modified_at"],
            })
        return shares

    @app.put("/api/lab/journal/{entity_id}/shares/{target_user_id}")
    def update_journal_share(
        entity_id: int, target_user_id: str, payload: JournalShareRequest,
        user: dict = Depends(current_user),
        database: Database = Depends(get_database),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_journal_owner(database, user, entity_id)
        target = auth.get_user(target_user_id)
        if target is None or not target["active"]:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Active account not found.")
        if target["role"] == "manager":
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "The server manager cannot be added to a private journal share.",
            )
        if target_user_id == user["id"]:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "The journal creator keeps permanent access and cannot be modified as a share.",
            )
        database.set_journal_share(
            entity_id, target_user_id, payload.can_view, payload.can_edit,
            user["id"],
        )
        database.audit(
            "journal", entity_id, "journal_share_updated",
            f"Sharing updated for {target['username']}.",
        )
        return {"status": "updated"}

    @app.delete("/api/lab/journal/{entity_id}/shares/{target_user_id}")
    def delete_journal_share(
        entity_id: int, target_user_id: str,
        user: dict = Depends(current_user),
        database: Database = Depends(get_database),
        auth: AuthStore = Depends(get_auth_store),
    ) -> dict:
        enforce_journal_owner(database, user, entity_id)
        if target_user_id == user["id"]:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "The journal creator keeps permanent access.",
            )
        target = auth.get_user(target_user_id)
        if target is not None and target["role"] == "manager":
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "The server manager's permissions cannot be removed.",
            )
        if not database.remove_journal_share(entity_id, target_user_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Journal share not found.")
        database.audit(
            "journal", entity_id, "journal_share_removed",
            f"Sharing removed for {target['username'] if target else target_user_id}.",
        )
        return {"status": "removed"}

    @app.post("/api/lab/{kind}", status_code=status.HTTP_201_CREATED)
    def create_lab_entity(
        kind: str, payload: dict[str, Any], user: dict = Depends(current_user),
        database: Database = Depends(get_database),
    ) -> dict:
        if kind not in ENTITY_TABLES:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unsupported record type.")
        enforce_permission(user, kind, "create")
        database.actor_id = user["id"]
        try:
            entity_id = write_entity(database, kind, None, payload)
            return read_entity(database, kind, entity_id)
        except ValueError as error:
            raise HTTPException(UNPROCESSABLE_STATUS, str(error)) from error

    @app.post(
        "/api/lab/{kind}/{entity_id}/duplicate",
        status_code=status.HTTP_201_CREATED,
    )
    def duplicate_lab_entity(
        kind: str,
        entity_id: int,
        user: dict = Depends(current_user),
        database: Database = Depends(get_database),
    ) -> dict:
        if kind not in {"reagent", "mixture", "protocol", "journal"}:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND,
                "This record type cannot be duplicated.",
            )
        enforce_permission(user, kind, "duplicate")
        if kind == "journal":
            enforce_journal_access(database, user, entity_id, "read")
        else:
            enforce_permission(user, kind, "read")
        snapshot = read_entity(database, kind, entity_id)
        source = snapshot.get("entity", snapshot)
        name_field = "title" if kind == "journal" else "name"
        original_name = str(source.get(name_field, "")).strip()
        if not original_name:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "The source record has no name to duplicate.",
            )
        table = ENTITY_TABLES[kind]
        candidate = None
        for suffix in range(1, 10000):
            candidate = f"{original_name} ({suffix})"
            if database.fetchone(
                f"SELECT 1 FROM {table} WHERE {name_field}=?",
                (candidate,),
            ) is None:
                break
        else:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Could not choose a unique duplicate name.",
            )
        database.actor_id = user["id"]
        payload = {
            key: value for key, value in source.items()
            if key not in {
                "id", "created_at", "modified_at", "archived", "version",
                "owner_id",
            }
        }
        payload[name_field] = candidate
        if kind == "mixture":
            components = []
            index_by_id = {
                int(component["id"]): index
                for index, item in enumerate(snapshot.get("components", []))
                if (component := item["component"]).get("id") is not None
            }
            for item in snapshot.get("components", []):
                component = item["component"]
                parent_id = component.get("parent_component_id")
                payload_component = {
                    "component_type": component["component_type"],
                    "component_id": component["component_id"],
                    "quantity": component["quantity"],
                    "unit": component.get("unit") or "",
                    "concentration": component.get("concentration") or "",
                    "step_notes": component.get("step_notes") or "",
                    "parent_component_index": (
                        index_by_id.get(int(parent_id)) if parent_id is not None else None
                    ),
                }
                components.append(payload_component)
            payload["components"] = components
        elif kind == "protocol":
            payload["steps"] = snapshot.get("steps", [])
            payload["references"] = [
                {
                    "entity_type": item["entity_type"],
                    "entity_id": item["entity_id"],
                }
                for item in snapshot.get("references", [])
            ]
        try:
            duplicate_id = write_entity(database, kind, None, payload)
        except ValueError as error:
            raise HTTPException(UNPROCESSABLE_STATUS, str(error)) from error
        database.audit(
            kind, entity_id, "duplicated",
            f"Duplicated as {candidate} (ID {duplicate_id}).",
        )
        database.audit(
            kind, duplicate_id, "duplicated_from",
            f"Duplicated from {original_name} (ID {entity_id}).",
        )
        return read_entity(database, kind, duplicate_id)

    @app.put("/api/lab/{kind}/{entity_id}")
    def update_lab_entity(
        kind: str, entity_id: int, payload: dict[str, Any],
        user: dict = Depends(current_user), database: Database = Depends(get_database),
    ) -> dict:
        if kind not in ENTITY_TABLES:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unsupported record type.")
        if kind == "journal":
            enforce_journal_access(database, user, entity_id, "edit")
        else:
            enforce_permission(user, kind, "edit")
        database.actor_id = user["id"]
        try:
            write_entity(database, kind, entity_id, payload)
            return read_entity(database, kind, entity_id)
        except ValueError as error:
            raise HTTPException(UNPROCESSABLE_STATUS, str(error)) from error

    @app.post("/api/lab/{kind}/{entity_id}/archive")
    def archive_lab_entity(
        kind: str, entity_id: int,
        user: dict = Depends(current_user),
        database: Database = Depends(get_database),
    ) -> dict:
        if kind not in ENTITY_TABLES:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unsupported record type.")
        if kind == "journal":
            enforce_journal_owner(database, user, entity_id)
        enforce_permission(user, kind, "delete")
        database.actor_id = user["id"]
        if database.fetchone(
            "SELECT 1 FROM lab_trash WHERE entity_type=? AND entity_id=?",
            (kind, entity_id),
        ):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Items in Trash cannot be archived.",
            )
        try:
            database.archive_entity(kind, entity_id)
            return {"status": "archived"}
        except ValueError as error:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from error

    @app.delete("/api/lab/{kind}/{entity_id}")
    def trash_lab_entity(
        kind: str, entity_id: int, confirm_dependencies: bool = False,
        user: dict = Depends(current_user),
        database: Database = Depends(get_database),
    ) -> dict:
        if kind not in ENTITY_TABLES:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unsupported record type.")
        if kind == "journal":
            enforce_journal_owner(database, user, entity_id)
        enforce_permission(user, kind, "delete")
        database.actor_id = user["id"]
        try:
            dependencies = database.entity_dependencies(kind, entity_id)
            if dependencies and not confirm_dependencies:
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    detail={
                        "message": "Dependent records will remain linked and may show archived data.",
                        "dependencies": dependencies,
                    },
                )
            database.trash_entity(kind, entity_id, user["id"])
            return {"status": "trashed", "dependencies": dependencies}
        except HTTPException:
            raise
        except ValueError as error:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from error

    return app


def create_manager(auth_path: Path, username: str) -> None:
    auth = AuthStore(auth_path)
    try:
        if auth.connection.execute(
            "SELECT 1 FROM auth_users WHERE role='manager' AND active=1 LIMIT 1"
        ).fetchone():
            raise RuntimeError("An active manager already exists.")
        first = getpass.getpass("Password (at least 4 characters): ")
        second = getpass.getpass("Confirm password: ")
        if first != second:
            raise ValueError("Passwords do not match.")
        user = auth.create_user(username, first, "manager")
        print(f"Created manager account '{user['username']}' ({user['id']}).")
    finally:
        auth.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the LabManager hosted API.")
    parser.add_argument("command", nargs="?", choices=("run", "create-manager"), default="run")
    parser.add_argument("--auth-db", type=Path, default=default_auth_path())
    parser.add_argument("--lab-db", type=Path, default=default_lab_path())
    parser.add_argument("--username", default="manager")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--ssl-certfile", type=Path)
    parser.add_argument("--ssl-keyfile", type=Path)
    args = parser.parse_args()
    if args.command == "create-manager":
        try:
            create_manager(args.auth_db, args.username)
        except (RuntimeError, ValueError) as error:
            parser.error(str(error))
        return 0
    if (args.ssl_certfile is None) != (args.ssl_keyfile is None):
        parser.error("Provide both --ssl-certfile and --ssl-keyfile to enable TLS.")
    if args.host not in {"127.0.0.1", "::1", "localhost"} and not args.ssl_certfile:
        parser.error("Non-localhost binds require TLS certificate and key arguments.")
    uvicorn.run(
        create_app(args.auth_db, args.lab_db),
        host=args.host,
        port=args.port,
        ssl_certfile=str(args.ssl_certfile) if args.ssl_certfile else None,
        ssl_keyfile=str(args.ssl_keyfile) if args.ssl_keyfile else None,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
