import pytest

from lab_manager.client_settings import ClientSettings
from lab_manager.client_settings import DATE_TIME_FORMATS


def test_saved_server_profiles_and_remembered_username_persist(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings = ClientSettings(settings_path)
    settings.set(
        "saved_servers",
        [
            {"name": "Demo lab", "address": "http://127.0.0.1:8765"},
            {"name": "Team lab", "address": "https://lab.example.org"},
        ],
    )
    settings.set("remembered_username", "scientist")
    settings.set("remember_me", True)

    loaded = ClientSettings(settings_path)
    assert loaded.get("saved_servers") == [
        {
            "name": "Demo lab", "address": "http://127.0.0.1:8765",
            "remember_me": False, "username": "",
        },
        {
            "name": "Team lab", "address": "https://lab.example.org",
            "remember_me": False, "username": "",
        },
    ]
    assert loaded.get("remember_me") is True
    assert loaded.get("remembered_username") == "scientist"
    assert "password" not in settings_path.read_text(encoding="utf-8").casefold()


@pytest.mark.parametrize(
    "servers",
    [
        [{"name": "bad", "address": "http://lab.example.org"}],
        [{"name": "bad", "address": "http://user:pass@127.0.0.1"}],
        [
            {"name": "same", "address": "https://a.example.org"},
            {"name": "SAME", "address": "https://b.example.org"},
        ],
    ],
)
def test_saved_server_profiles_reject_unsafe_or_duplicate_entries(tmp_path, servers):
    settings = ClientSettings(tmp_path / "settings.json")
    with pytest.raises(ValueError):
        settings.set("saved_servers", servers)


def test_disabling_remember_me_clears_remembered_username_on_reload(tmp_path):
    path = tmp_path / "settings.json"
    settings = ClientSettings(path)
    settings.set("remembered_username", "scientist")
    settings.set("remember_me", True)
    settings.set("remembered_username", "")
    settings.set("remember_me", False)

    loaded = ClientSettings(path)
    assert loaded.get("remember_me") is False
    assert loaded.get("remembered_username") == ""


def test_saved_server_credentials_metadata_is_per_profile(tmp_path):
    settings = ClientSettings(tmp_path / "settings.json")
    settings.set(
        "saved_servers",
        [
            {
                "name": "Research",
                "address": "https://research.example.org",
                "remember_me": True,
                "username": "alice",
            },
            {
                "name": "Teaching",
                "address": "https://teaching.example.org",
                "remember_me": False,
                "username": "",
            },
        ],
    )
    saved_settings = settings.path.read_text(encoding="utf-8")
    loaded = ClientSettings(settings.path)
    profiles = loaded.get("saved_servers")

    assert profiles[0]["username"] == "alice"
    assert profiles[0]["remember_me"] is True
    assert profiles[1]["username"] == ""
    assert profiles[1]["remember_me"] is False
    assert "password" not in saved_settings.casefold()
    assert "secret" not in saved_settings.casefold()


def test_custom_server_remembered_login_metadata_persists_without_password(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings = ClientSettings(settings_path)
    settings.set(
        "remembered_logins",
        [{
            "address": "https://custom.example.org/",
            "username": "alice",
        }],
    )

    loaded = ClientSettings(settings_path)
    assert loaded.get("remembered_logins") == [{
        "address": "https://custom.example.org",
        "username": "alice",
    }]
    assert "password" not in settings_path.read_text(encoding="utf-8").casefold()


def test_custom_server_remembered_logins_reject_non_tls_remote_http(tmp_path):
    settings = ClientSettings(tmp_path / "settings.json")
    with pytest.raises(ValueError):
        settings.set(
            "remembered_logins",
            [{"address": "http://lab.example.org", "username": "alice"}],
        )


def test_date_time_format_setting_persists_and_rejects_unsupported_values(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings = ClientSettings(settings_path)
    selected_format = next(iter(DATE_TIME_FORMATS))
    settings.set("date_time_format", selected_format)

    loaded = ClientSettings(settings_path)
    assert loaded.get("date_time_format") == selected_format
    with pytest.raises(ValueError, match="date and time format"):
        loaded.set("date_time_format", "%Y%m%d")


def test_chat_and_auto_away_controls_persist_and_validate(tmp_path):
    settings_path = tmp_path / "settings.json"
    settings = ClientSettings(settings_path)
    settings.set("auto_away_enabled", False)
    settings.set("auto_away_minutes", 25)
    settings.set("chat_enter_sends", False)
    settings.set("chat_schedule_enabled", False)
    settings.set("chat_schedule_default", "after")
    shortcuts = settings.get("keyboard_shortcuts")
    shortcuts["chat_send"] = "Ctrl+Return"
    settings.set("keyboard_shortcuts", shortcuts)

    loaded = ClientSettings(settings_path)
    assert loaded.get("auto_away_enabled") is False
    assert loaded.get("auto_away_minutes") == 25
    assert loaded.get("chat_enter_sends") is False
    assert loaded.get("chat_schedule_enabled") is False
    assert loaded.get("chat_schedule_default") == "after"
    assert loaded.get("keyboard_shortcuts")["chat_send"] == "Ctrl+Return"
    with pytest.raises(ValueError, match="between 1 and 240"):
        loaded.set("auto_away_minutes", 241)
    with pytest.raises(ValueError, match="Scheduled-send default"):
        loaded.set("chat_schedule_default", "immediately")


def test_chat_media_download_preferences_persist_and_validate(tmp_path):
    settings = ClientSettings(tmp_path / "settings.json")
    settings.set("chat_auto_download_files", True)
    settings.set("chat_auto_download_images", True)
    settings.set("chat_auto_download_videos", True)
    settings.set("chat_show_media_thumbnails", False)

    loaded = ClientSettings(settings.path)
    assert loaded.get("chat_auto_download_files") is True
    assert loaded.get("chat_auto_download_images") is True
    assert loaded.get("chat_auto_download_videos") is True
    assert loaded.get("chat_show_media_thumbnails") is False
    with pytest.raises(ValueError):
        loaded.set("chat_auto_download_files", "yes")


def test_recent_stickers_persist_with_existing_sticker_preferences(tmp_path):
    settings = ClientSettings(tmp_path / "settings.json")
    sticker_packs = [{"id": "sample", "url": "https://t.me/addstickers/sample"}]
    recent_stickers = [{
        "pack_id": "sample",
        "emoji": "🙂",
        "image_data": "aW1hZ2U=",
    }]
    settings.set("chat_sticker_packs", sticker_packs)
    settings.set("chat_media_tab", 2)
    settings.set("emoji_usage", {"🙂": 3})
    settings.set("chat_recent_stickers", recent_stickers)

    loaded = ClientSettings(settings.path)
    assert loaded.get("chat_sticker_packs") == sticker_packs
    assert loaded.get("chat_media_tab") == 2
    assert loaded.get("emoji_usage") == {"🙂": 3}
    assert loaded.get("chat_recent_stickers") == recent_stickers

    with pytest.raises(ValueError, match="at most 20"):
        loaded.set("chat_recent_stickers", recent_stickers * 21)
    with pytest.raises(ValueError, match="image data is invalid"):
        loaded.set(
            "chat_recent_stickers",
            [{**recent_stickers[0], "image_data": "not-base64"}],
        )


def test_notification_sound_library_and_volume_persist_and_validate(tmp_path):
    settings = ClientSettings(tmp_path / "settings.json")
    settings.set("notification_sound", "hint")
    settings.set("notification_volume", 35)
    settings.set("master_volume", 85)
    settings.set("video_volume", 40)
    settings.set("voice_message_volume", 25)
    settings.set("mute_all", True)

    loaded = ClientSettings(settings.path)
    assert loaded.get("notification_sound") == "hint"
    assert loaded.get("notification_volume") == 35
    assert loaded.get("master_volume") == 85
    assert loaded.get("video_volume") == 40
    assert loaded.get("voice_message_volume") == 25
    assert loaded.get("mute_all") is True
    with pytest.raises(ValueError, match="notification sound"):
        loaded.set("notification_sound", "missing")
    with pytest.raises(ValueError, match="between 0 and 100"):
        loaded.set("notification_volume", 101)
    with pytest.raises(ValueError, match="between 0 and 100"):
        loaded.set("video_volume", 101)
    with pytest.raises(ValueError, match="between 0 and 100"):
        loaded.set("voice_message_volume", 101)
    with pytest.raises(ValueError, match="Mute all"):
        loaded.set("mute_all", 1)


def test_notification_preferences_are_independent_and_legacy_chat_settings_sync(
    tmp_path,
):
    settings_path = tmp_path / "settings.json"
    settings = ClientSettings(settings_path)
    settings.set(
        "notification_preferences",
        {
            "chat_messages": {
                "enabled": False, "volume": 24, "sound": "message_pop",
            },
            "chat_invites": {
                "enabled": True, "volume": 73, "sound": "hint",
            },
        },
    )

    loaded = ClientSettings(settings_path)
    preferences = loaded.get("notification_preferences")
    assert preferences["chat_messages"] == {
        "enabled": False, "volume": 24, "sound": "message_pop",
    }
    assert preferences["chat_invites"] == {
        "enabled": True, "volume": 73, "sound": "hint",
    }
    assert preferences["inventory_low_stock"]["enabled"] is True

    loaded.set("notification_sound", "confirmation")
    loaded.set("notification_volume", 41)
    assert loaded.get("notification_preferences")["chat_messages"] == {
        "enabled": False, "volume": 41, "sound": "confirmation",
    }
    reloaded = ClientSettings(settings_path)
    assert reloaded.get("notification_preferences")["chat_messages"] == {
        "enabled": False, "volume": 41, "sound": "confirmation",
    }
