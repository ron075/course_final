import base64
import binascii
import json
import os
from pathlib import Path
from urllib.parse import urlparse


DEFAULT_SHORTCUTS = {
    "search": "Ctrl+F",
    "new_record": "Ctrl+N",
    "edit_record": "Ctrl+E",
    "delete_record": "Delete",
    "settings": "Ctrl+,",
    "next_tab": "Ctrl+Tab",
    "previous_tab": "Ctrl+Shift+Tab",
    "chat_send": "Return",
    "chat_new_line": "Shift+Return",
    "chat_send_later": "Alt+Return",
}
CHAT_SCHEDULE_DEFAULTS = {"at_time", "after"}
NOTIFICATION_SOUNDS = {
    "none", "bell", "message_pop", "positive", "error", "confirmation",
    "tick", "digital_tone", "happy_bells", "doorbell", "doorbell_single",
    "hint", "alarm",
}
# Sounds removed in older releases, mapped to the closest current sound so
# saved settings keep working after a sound library swap.
LEGACY_NOTIFICATION_SOUNDS = {
    "tone": "confirmation",
    "two_tone": "message_pop",
    "three_tone": "happy_bells",
    "low_tone": "error",
    "high_up": "positive",
    "high_down": "digital_tone",
    "power_up": "positive",
    "power_up_alt": "happy_bells",
    "pep": "message_pop",
    "phase_jump": "message_pop",
    "phaser_up": "digital_tone",
    "zap": "error",
    "soft_ping": "hint",
    "select": "tick",
    "select_alt": "tick",
    "toggle": "tick",
    "chime": "bell",
    "bong": "doorbell",
    "bell": "bell",
    "ding_dong": "doorbell",
    "marimba": "happy_bells",
    "radar": "alarm",
    "coin": "message_pop",
    "knock": "error",
    "pop": "message_pop",
    "sparkle": "happy_bells",
    "alert": "alarm",
    "hum": "error",
    "confirmation_alt": "message_pop",
}
NOTIFICATION_TYPES = {
    "chat_messages": "New chat messages",
    "chat_invites": "Chat invitations",
    "inventory_low_stock": "Low stock reminders",
    "inventory_expiring": "Expiring inventory reminders",
    "alarms": "Alarms",
    "timers": "Timers",
}
DEFAULT_NOTIFICATION_PREFERENCES = {
    "chat_messages": {"enabled": True, "volume": 55, "sound": "confirmation"},
    "chat_invites": {"enabled": True, "volume": 55, "sound": "message_pop"},
    "inventory_low_stock": {"enabled": True, "volume": 55, "sound": "positive"},
    "inventory_expiring": {
        "enabled": True, "volume": 55, "sound": "hint",
    },
    "alarms": {"enabled": True, "volume": 55, "sound": "alarm"},
    "timers": {"enabled": True, "volume": 55, "sound": "digital_tone"},
}
DATE_FORMATS = {"yyyy-MM-dd", "dd/MM/yyyy", "MM/dd/yyyy"}
DATE_TIME_FORMATS = {
    "%Y-%m-%d %H:%M": "2026-12-23 20:13",
    "%d/%m/%Y %H:%M": "23/12/2026 20:13",
    "%m/%d/%Y %I:%M %p": "12/23/2026 08:13 PM",
}
TIME_FORMATS = {"%H:%M": "20:13", "%I:%M %p": "08:13 PM"}
DEFAULT_DATE_TIME_FORMAT = "%Y-%m-%d %H:%M"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


class ClientSettings:
    def __init__(
        self, path: str | Path | None = None, *, autoload: bool = True
    ) -> None:
        self.path = Path(path) if path is not None else (
            Path.home() / ".labmanager" / "client-settings.json"
        )
        self.legacy_theme_path = self.path.with_name("theme.json")
        self.data: dict = {
            "version": 1,
            "theme": None,
            "fullscreen": False,
            "tooltips_enabled": True,
            "double_click_to_view": True,
            "desktop_notifications": True,
            "notification_sound": "confirmation",
            "notification_volume": 55,
            "notification_preferences": {
                key: dict(value)
                for key, value in DEFAULT_NOTIFICATION_PREFERENCES.items()
            },
            "master_volume": 100,
            "video_volume": 70,
            "voice_message_volume": 70,
            "mute_all": False,
            "auto_away_enabled": True,
            "auto_away_minutes": 10,
            "chat_enter_sends": True,
            "chat_schedule_enabled": True,
            "chat_schedule_default": "at_time",
            "chat_auto_download_files": False,
            "chat_auto_download_images": False,
            "chat_auto_download_videos": False,
            "chat_show_media_thumbnails": True,
            "chat_link_previews": True,
            "chat_voice_messages_enabled": True,
            "chat_sticker_packs": [],
            "chat_media_tab": -1,
            "chat_recent_stickers": [],
            "emoji_usage": {},
            "date_format": "yyyy-MM-dd",
            "date_time_format": DEFAULT_DATE_TIME_FORMAT,
            "time_format": "%H:%M",
            "keyboard_shortcuts": dict(DEFAULT_SHORTCUTS),
            "record_table_columns": {},
            "saved_servers": [],
            "remembered_logins": [],
            "remember_me": False,
            "remembered_username": "",
        }
        self._fullscreen_configured = False
        self.migrating_legacy_theme = False
        self.loaded = False
        if autoload:
            self.load()

    def load(self) -> None:
        if self.loaded:
            return
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as error:
                raise ValueError(
                    f"Client settings are not valid JSON: {self.path}"
                ) from error
            except OSError as error:
                raise OSError(f"Could not read client settings: {self.path}") from error
            if not isinstance(data, dict) or data.get("version") != 1:
                raise ValueError(f"Unsupported client settings format: {self.path}")
            theme = data.get("theme")
            fullscreen = data.get("fullscreen", False)
            if theme is not None and not isinstance(theme, dict):
                raise ValueError("Client settings theme must be an object.")
            if not isinstance(fullscreen, bool):
                raise ValueError("Client fullscreen preference must be true or false.")
            tooltips_enabled = data.get("tooltips_enabled", True)
            double_click_to_view = data.get("double_click_to_view", True)
            desktop_notifications = data.get("desktop_notifications", True)
            notification_sound = data.get("notification_sound", "confirmation")
            notification_volume = data.get("notification_volume", 55)
            master_volume = data.get("master_volume", 100)
            video_volume = data.get("video_volume", 70)
            voice_message_volume = data.get("voice_message_volume", 70)
            mute_all = data.get("mute_all", False)
            auto_away_enabled = data.get("auto_away_enabled", True)
            auto_away_minutes = data.get("auto_away_minutes", 10)
            chat_enter_sends = data.get("chat_enter_sends", True)
            chat_schedule_enabled = data.get("chat_schedule_enabled", True)
            chat_schedule_default = data.get(
                "chat_schedule_default", "at_time"
            )
            chat_auto_download_files = data.get(
                "chat_auto_download_files", False
            )
            chat_auto_download_images = data.get(
                "chat_auto_download_images", False
            )
            chat_auto_download_videos = data.get(
                "chat_auto_download_videos", False
            )
            chat_show_media_thumbnails = data.get(
                "chat_show_media_thumbnails", True
            )
            chat_link_previews = data.get("chat_link_previews", True)
            chat_voice_messages_enabled = data.get(
                "chat_voice_messages_enabled", True
            )
            chat_sticker_packs = data.get("chat_sticker_packs", [])
            chat_media_tab = data.get("chat_media_tab", -1)
            chat_recent_stickers = self.validate_recent_stickers(
                data.get("chat_recent_stickers", [])
            )
            emoji_usage = data.get("emoji_usage", {})
            date_format = data.get("date_format", "yyyy-MM-dd")
            date_time_format = data.get(
                "date_time_format", DEFAULT_DATE_TIME_FORMAT
            )
            time_format = data.get(
                "time_format",
                "%I:%M %p"
                if isinstance(date_time_format, str)
                and "%I" in date_time_format
                else "%H:%M",
            )
            notification_preferences = self.validate_notification_preferences(
                {
                    key: value
                    for key, value in (
                        data.get("notification_preferences") or {}
                    ).items()
                    if key in NOTIFICATION_TYPES
                },
                legacy_sound=notification_sound,
                legacy_volume=notification_volume,
            )
            shortcuts = data.get("keyboard_shortcuts", DEFAULT_SHORTCUTS)
            record_table_columns = data.get("record_table_columns", {})
            saved_servers = data.get("saved_servers", [])
            remembered_logins = data.get("remembered_logins", [])
            remember_me = data.get("remember_me", False)
            remembered_username = data.get("remembered_username", "")
            if not isinstance(tooltips_enabled, bool):
                raise ValueError("Client tooltip preference must be true or false.")
            if not isinstance(double_click_to_view, bool):
                raise ValueError("Client double-click preference must be true or false.")
            if not isinstance(desktop_notifications, bool):
                raise ValueError(
                    "Client desktop notification preference must be true or false."
                )
            if not isinstance(notification_sound, str):
                raise ValueError("Client notification sound is not supported.")
            notification_sound = LEGACY_NOTIFICATION_SOUNDS.get(
                notification_sound, notification_sound
            )
            if notification_sound not in NOTIFICATION_SOUNDS:
                raise ValueError("Client notification sound is not supported.")
            if (
                type(notification_volume) is not int
                or not 0 <= notification_volume <= 100
            ):
                raise ValueError("Client notification volume must be between 0 and 100.")
            if any(
                type(volume) is not int or not 0 <= volume <= 100
                for volume in (
                    master_volume, video_volume, voice_message_volume
                )
            ):
                raise ValueError("Client audio volumes must be between 0 and 100.")
            if not isinstance(mute_all, bool):
                raise ValueError("Mute all preference must be true or false.")
            if not isinstance(auto_away_enabled, bool):
                raise ValueError("Automatic away setting must be true or false.")
            if (
                type(auto_away_minutes) is not int
                or not 1 <= auto_away_minutes <= 240
            ):
                raise ValueError(
                    "Automatic away timeout must be between 1 and 240 minutes."
                )
            if not isinstance(chat_enter_sends, bool):
                raise ValueError("Enter-to-send setting must be true or false.")
            if not isinstance(chat_schedule_enabled, bool):
                raise ValueError("Scheduled-send setting must be true or false.")
            if any(
                not isinstance(value, bool)
                for value in (
                    chat_auto_download_files,
                    chat_auto_download_images,
                    chat_auto_download_videos,
                    chat_show_media_thumbnails,
                    chat_link_previews,
                    chat_voice_messages_enabled,
                )
            ):
                raise ValueError("Chat media preferences must be true or false.")
            if not isinstance(chat_sticker_packs, list):
                raise ValueError("Saved sticker packs must be a list.")
            if (
                type(chat_media_tab) is not int
                or not -1 <= chat_media_tab <= 2
            ):
                raise ValueError("Saved chat media section is invalid.")
            if not isinstance(emoji_usage, dict):
                raise ValueError("Emoji usage must be an object.")
            if (
                not isinstance(chat_schedule_default, str)
                or chat_schedule_default not in CHAT_SCHEDULE_DEFAULTS
            ):
                raise ValueError("Scheduled-send default is not supported.")
            if not isinstance(date_format, str) or date_format not in DATE_FORMATS:
                raise ValueError("Client date format is not supported.")
            if (
                not isinstance(date_time_format, str)
                or date_time_format not in DATE_TIME_FORMATS
            ):
                raise ValueError("Client date and time format is not supported.")
            if not isinstance(time_format, str) or time_format not in TIME_FORMATS:
                raise ValueError("Client time format is not supported.")
            if not isinstance(shortcuts, dict) or any(
                key not in DEFAULT_SHORTCUTS or not isinstance(value, str)
                for key, value in shortcuts.items()
            ):
                raise ValueError("Client keyboard shortcuts must be a supported object.")
            if not isinstance(record_table_columns, dict) or any(
                not isinstance(kind, str)
                or not isinstance(preference, dict)
                or not isinstance(preference.get("visible", []), list)
                or any(not isinstance(key, str) for key in preference.get("visible", []))
                or not isinstance(preference.get("widths", {}), dict)
                or any(
                    not isinstance(key, str)
                    or type(width) is not int
                    or not 140 <= width <= 10000
                    for key, width in preference.get("widths", {}).items()
                )
                for kind, preference in record_table_columns.items()
            ):
                raise ValueError("Record table column preferences are invalid.")
            if not isinstance(remember_me, bool):
                raise ValueError("Remember me preference must be true or false.")
            if (
                not isinstance(remembered_username, str)
                or len(remembered_username) > 64
            ):
                raise ValueError("Remembered username must be at most 64 characters.")
            saved_servers = self._normalize_saved_servers(saved_servers)
            remembered_logins = self._normalize_remembered_logins(
                remembered_logins
            )
            self.data = {
                "version": 1,
                "theme": theme,
                "fullscreen": fullscreen,
                "tooltips_enabled": tooltips_enabled,
                "double_click_to_view": double_click_to_view,
                "desktop_notifications": desktop_notifications,
                "notification_sound": notification_sound,
                "notification_volume": notification_volume,
                "notification_preferences": notification_preferences,
                "master_volume": master_volume,
                "video_volume": video_volume,
                "voice_message_volume": voice_message_volume,
                "mute_all": mute_all,
                "auto_away_enabled": auto_away_enabled,
                "auto_away_minutes": auto_away_minutes,
                "chat_enter_sends": chat_enter_sends,
                "chat_schedule_enabled": chat_schedule_enabled,
                "chat_schedule_default": chat_schedule_default,
                "chat_auto_download_files": chat_auto_download_files,
                "chat_auto_download_images": chat_auto_download_images,
                "chat_auto_download_videos": chat_auto_download_videos,
                "chat_show_media_thumbnails": chat_show_media_thumbnails,
                "chat_link_previews": chat_link_previews,
                "chat_voice_messages_enabled": chat_voice_messages_enabled,
                "chat_sticker_packs": chat_sticker_packs,
                "chat_media_tab": chat_media_tab,
                "chat_recent_stickers": chat_recent_stickers,
                "emoji_usage": emoji_usage,
                "date_format": date_format,
                "date_time_format": date_time_format,
                "time_format": time_format,
                "keyboard_shortcuts": {
                    **DEFAULT_SHORTCUTS,
                    **shortcuts,
                },
                "record_table_columns": record_table_columns,
                "saved_servers": saved_servers,
                "remembered_logins": remembered_logins,
                "remember_me": remember_me,
                "remembered_username": remembered_username if remember_me else "",
            }
            self._fullscreen_configured = "fullscreen" in data
            self.loaded = True
            return

        if self.legacy_theme_path.exists():
            try:
                legacy_theme = json.loads(
                    self.legacy_theme_path.read_text(encoding="utf-8")
                )
            except json.JSONDecodeError as error:
                raise ValueError(
                    f"Saved theme settings are not valid JSON: {self.legacy_theme_path}"
                ) from error
            except OSError as error:
                raise OSError(
                    f"Could not read saved theme settings: {self.legacy_theme_path}"
                ) from error
            if not isinstance(legacy_theme, dict):
                raise ValueError("Saved theme settings must be a JSON object.")
            self.data["theme"] = legacy_theme
            self.migrating_legacy_theme = True
        self.loaded = True

    def get(self, key: str, default=None):
        self.load()
        return self.data.get(key, default)

    @staticmethod
    def validate_notification_preferences(
        value,
        *,
        legacy_sound: str = "confirmation",
        legacy_volume: int = 55,
    ) -> dict[str, dict[str, object]]:
        if value is not None and not isinstance(value, dict):
            raise ValueError("Notification preferences must be an object.")
        value = value or {}
        if set(value) - set(NOTIFICATION_TYPES):
            raise ValueError("Notification preferences contain an unsupported type.")
        normalized = {
            key: dict(preference)
            for key, preference in DEFAULT_NOTIFICATION_PREFERENCES.items()
        }
        normalized["chat_messages"].update(
            sound=legacy_sound, volume=legacy_volume
        )
        for key, preference in value.items():
            if not isinstance(preference, dict) or set(preference) - {
                "enabled", "volume", "sound",
            }:
                raise ValueError(
                    f"Notification preferences for '{key}' are invalid."
                )
            enabled = preference.get("enabled", True)
            volume = preference.get(
                "volume", normalized[key]["volume"]
            )
            sound = preference.get("sound", normalized[key]["sound"])
            sound = LEGACY_NOTIFICATION_SOUNDS.get(sound, sound)
            if not isinstance(enabled, bool):
                raise ValueError(
                    f"Notification toggle for '{key}' must be true or false."
                )
            if type(volume) is not int or not 0 <= volume <= 100:
                raise ValueError(
                    f"Notification volume for '{key}' must be between 0 and 100."
                )
            if not isinstance(sound, str) or sound not in NOTIFICATION_SOUNDS:
                raise ValueError(
                    f"Notification sound for '{key}' is not supported."
                )
            normalized[key] = {
                "enabled": enabled,
                "volume": volume,
                "sound": sound,
            }
        return normalized

    @staticmethod
    def validate_recent_stickers(value) -> list[dict[str, str]]:
        if not isinstance(value, list) or len(value) > 20:
            raise ValueError("Recently used stickers must be a list of at most 20.")
        normalized = []
        for entry in value:
            if (
                not isinstance(entry, dict)
                or set(entry) != {"pack_id", "emoji", "image_data"}
                or not isinstance(entry["pack_id"], str)
                or len(entry["pack_id"]) > 128
                or not isinstance(entry["emoji"], str)
                or len(entry["emoji"]) > 64
                or not isinstance(entry["image_data"], str)
            ):
                raise ValueError("A recently used sticker entry is invalid.")
            try:
                image_data = base64.b64decode(
                    entry["image_data"], validate=True
                )
            except (ValueError, binascii.Error) as error:
                raise ValueError(
                    "Recently used sticker image data is invalid."
                ) from error
            if not image_data:
                raise ValueError("Recently used sticker image data is empty.")
            normalized.append({
                "pack_id": entry["pack_id"],
                "emoji": entry["emoji"],
                "image_data": entry["image_data"],
            })
        return normalized

    def set(self, key: str, value) -> None:
        self.load()
        if key not in {
            "theme", "fullscreen", "tooltips_enabled",
            "double_click_to_view", "desktop_notifications",
            "notification_sound", "notification_volume",
            "notification_preferences",
            "master_volume", "video_volume", "voice_message_volume", "mute_all",
            "auto_away_enabled", "auto_away_minutes",
            "chat_enter_sends", "chat_schedule_enabled",
            "chat_schedule_default",
            "chat_auto_download_files", "chat_auto_download_images",
            "chat_auto_download_videos", "chat_show_media_thumbnails",
            "chat_link_previews",
            "chat_voice_messages_enabled",
            "date_format", "keyboard_shortcuts",
            "date_time_format",
            "time_format",
            "record_table_columns",
            "saved_servers", "remembered_logins",
            "remember_me", "remembered_username",
            "chat_sticker_packs", "chat_media_tab",
            "chat_recent_stickers",
            "emoji_usage",
        }:
            raise ValueError(f"Unsupported client setting: {key}")
        if key == "theme" and value is not None and not isinstance(value, dict):
            raise ValueError("Client settings theme must be an object.")
        if key == "fullscreen" and not isinstance(value, bool):
            raise ValueError("Client fullscreen preference must be true or false.")
        if key in {
            "tooltips_enabled", "double_click_to_view",
            "desktop_notifications", "auto_away_enabled",
            "chat_enter_sends", "chat_schedule_enabled",
            "chat_auto_download_files", "chat_auto_download_images",
            "chat_auto_download_videos", "chat_show_media_thumbnails",
            "chat_link_previews",
            "chat_voice_messages_enabled",
        } and not isinstance(value, bool):
            raise ValueError(f"Client setting '{key}' must be true or false.")
        if key == "auto_away_minutes" and (
            type(value) is not int or not 1 <= value <= 240
        ):
            raise ValueError(
                "Automatic away timeout must be between 1 and 240 minutes."
            )
        if key == "notification_sound" and (
            not isinstance(value, str)
            or LEGACY_NOTIFICATION_SOUNDS.get(value, value)
            not in NOTIFICATION_SOUNDS
        ):
            raise ValueError("Client notification sound is not supported.")
        if key == "notification_volume" and (
            type(value) is not int or not 0 <= value <= 100
        ):
            raise ValueError("Client notification volume must be between 0 and 100.")
        if key == "notification_preferences":
            value = self.validate_notification_preferences(value)
        if key in {"master_volume", "video_volume", "voice_message_volume"} and (
            type(value) is not int or not 0 <= value <= 100
        ):
            raise ValueError("Client audio volumes must be between 0 and 100.")
        if key == "mute_all" and not isinstance(value, bool):
            raise ValueError("Mute all preference must be true or false.")
        if key == "chat_schedule_default" and (
            not isinstance(value, str) or value not in CHAT_SCHEDULE_DEFAULTS
        ):
            raise ValueError("Scheduled-send default is not supported.")
        if key == "date_format" and (
            not isinstance(value, str) or value not in DATE_FORMATS
        ):
            raise ValueError("Client date format is not supported.")
        if key == "date_time_format" and (
            not isinstance(value, str) or value not in DATE_TIME_FORMATS
        ):
            raise ValueError("Client date and time format is not supported.")
        if key == "time_format" and (
            not isinstance(value, str) or value not in TIME_FORMATS
        ):
            raise ValueError("Client time format is not supported.")
        if key == "keyboard_shortcuts" and (
            not isinstance(value, dict)
            or set(value) != set(DEFAULT_SHORTCUTS)
            or any(not isinstance(shortcut, str) for shortcut in value.values())
        ):
            raise ValueError("Keyboard shortcuts must define every supported action.")
        if key == "record_table_columns" and (
            not isinstance(value, dict)
            or any(
                not isinstance(kind, str)
                or not isinstance(preference, dict)
                or not isinstance(preference.get("visible", []), list)
                or any(not isinstance(column, str) for column in preference.get("visible", []))
                or not isinstance(preference.get("widths", {}), dict)
                or any(
                    not isinstance(column, str)
                    or type(width) is not int
                    or not 140 <= width <= 10000
                    for column, width in preference.get("widths", {}).items()
                )
                for kind, preference in value.items()
            )
        ):
            raise ValueError("Record table column preferences are invalid.")
        if key == "saved_servers":
            value = self._normalize_saved_servers(value)
        if key == "remembered_logins":
            value = self._normalize_remembered_logins(value)
        if key == "remember_me" and not isinstance(value, bool):
            raise ValueError("Remember me preference must be true or false.")
        if key == "remembered_username" and (
            not isinstance(value, str) or len(value) > 64
        ):
            raise ValueError("Remembered username must be at most 64 characters.")
        if key == "chat_sticker_packs" and not isinstance(value, list):
            raise ValueError("Saved sticker packs must be a list.")
        if key == "chat_media_tab" and (
            type(value) is not int or not -1 <= value <= 2
        ):
            raise ValueError("Saved chat media section is invalid.")
        if key == "chat_recent_stickers":
            value = self.validate_recent_stickers(value)
        if key == "emoji_usage" and not isinstance(value, dict):
            raise ValueError("Emoji usage must be an object.")
        snapshot_keys = {key}
        if key == "notification_preferences":
            snapshot_keys.update({"notification_sound", "notification_volume"})
        elif key in {"notification_sound", "notification_volume"}:
            snapshot_keys.add("notification_preferences")
        previous_values = {
            snapshot_key: self.data.get(snapshot_key)
            for snapshot_key in snapshot_keys
        }
        was_configured = self._fullscreen_configured
        self.data[key] = value
        if key in {"notification_sound", "notification_volume"}:
            preferences = {
                name: dict(settings)
                for name, settings in self.data[
                    "notification_preferences"
                ].items()
            }
            preferences["chat_messages"][
                "sound" if key == "notification_sound" else "volume"
            ] = value
            self.data["notification_preferences"] = preferences
        if key == "fullscreen":
            self._fullscreen_configured = True
        try:
            if key == "notification_preferences":
                self.data["notification_sound"] = value["chat_messages"]["sound"]
                self.data["notification_volume"] = value["chat_messages"]["volume"]
            self.save()
        except OSError:
            for snapshot_key, previous in previous_values.items():
                self.data[snapshot_key] = previous
            self._fullscreen_configured = was_configured
            raise

    @property
    def fullscreen_configured(self) -> bool:
        self.load()
        return self._fullscreen_configured

    def reset(self) -> None:
        self.data = {
            "version": 1,
            "theme": None,
            "fullscreen": False,
            "tooltips_enabled": True,
            "double_click_to_view": True,
            "desktop_notifications": True,
            "notification_sound": "confirmation",
            "notification_volume": 55,
            "notification_preferences": {
                key: dict(value)
                for key, value in DEFAULT_NOTIFICATION_PREFERENCES.items()
            },
            "master_volume": 100,
            "video_volume": 70,
            "voice_message_volume": 70,
            "mute_all": False,
            "auto_away_enabled": True,
            "auto_away_minutes": 10,
            "chat_enter_sends": True,
            "chat_schedule_enabled": True,
            "chat_schedule_default": "at_time",
            "chat_auto_download_files": False,
            "chat_auto_download_images": False,
            "chat_auto_download_videos": False,
            "chat_show_media_thumbnails": True,
            "chat_link_previews": True,
            "chat_voice_messages_enabled": True,
            "chat_sticker_packs": [],
            "chat_media_tab": -1,
            "chat_recent_stickers": [],
            "emoji_usage": {},
            "date_format": "yyyy-MM-dd",
            "date_time_format": DEFAULT_DATE_TIME_FORMAT,
            "time_format": "%H:%M",
            "keyboard_shortcuts": dict(DEFAULT_SHORTCUTS),
            "record_table_columns": {},
            "saved_servers": [],
            "remembered_logins": [],
            "remember_me": False,
            "remembered_username": "",
        }
        self._fullscreen_configured = False
        self.migrating_legacy_theme = False
        self.loaded = True

    @staticmethod
    def _normalize_saved_servers(value) -> list[dict]:
        if not isinstance(value, list) or len(value) > 50:
            raise ValueError("Saved servers must be a list of at most 50 entries.")
        names: set[str] = set()
        normalized = []
        for server in value:
            if (
                not isinstance(server, dict)
                or not {"name", "address"} <= set(server)
                or set(server) - {"name", "address", "remember_me", "username"}
                or not isinstance(server["name"], str)
                or not isinstance(server["address"], str)
            ):
                raise ValueError("Each saved server needs a name and address.")
            name = server["name"].strip()
            address = server["address"].strip().rstrip("/")
            remember_me = server.get("remember_me", False)
            username = server.get("username", "")
            if not isinstance(remember_me, bool):
                raise ValueError("Saved server remember-me setting must be true or false.")
            if not isinstance(username, str) or len(username) > 64:
                raise ValueError("Saved server username must be at most 64 characters.")
            parsed = urlparse(address)
            if (
                not name or len(name) > 64 or not address
                or parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment
                or (parsed.scheme == "http" and parsed.hostname not in LOCAL_HOSTS)
            ):
                raise ValueError("A saved server name or address is invalid.")
            key = name.casefold()
            if key in names:
                raise ValueError("Saved server names must be unique.")
            names.add(key)
            normalized.append({
                "name": name,
                "address": address,
                "remember_me": remember_me,
                "username": username if remember_me else "",
            })
        return normalized

    @staticmethod
    def _normalize_remembered_logins(value) -> list[dict]:
        if not isinstance(value, list) or len(value) > 50:
            raise ValueError("Remembered logins must be a list of at most 50 entries.")
        addresses: set[str] = set()
        normalized = []
        for login in value:
            if (
                not isinstance(login, dict)
                or set(login) != {"address", "username"}
                or not isinstance(login["address"], str)
                or not isinstance(login["username"], str)
                or len(login["username"]) > 64
            ):
                raise ValueError(
                    "Each remembered login needs a server address and username."
                )
            address = login["address"].strip().rstrip("/")
            parsed = urlparse(address)
            if (
                not address
                or parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or parsed.query
                or parsed.fragment
                or (
                    parsed.scheme == "http"
                    and parsed.hostname not in LOCAL_HOSTS
                )
            ):
                raise ValueError("A remembered login server address is invalid.")
            key = address.casefold()
            if key in addresses:
                raise ValueError(
                    "Remembered login server addresses must be unique."
                )
            addresses.add(key)
            normalized.append({"address": address, "username": login["username"]})
        return normalized

    def save(self) -> None:
        self.load()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + ".tmp")
        try:
            temporary.write_text(
                json.dumps(self.data, indent=2) + "\n", encoding="utf-8"
            )
            os.replace(temporary, self.path)
        except OSError as error:
            raise OSError(f"Could not save client settings: {self.path}") from error
        if self.migrating_legacy_theme:
            self.legacy_theme_path.unlink(missing_ok=True)
            self.migrating_legacy_theme = False
