import base64
import os
import tempfile
import gc
import hashlib
import json
import socket
import sys
import threading
import time
import urllib.error
import wave
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import (
    QByteArray, QBuffer, QCoreApplication, QDate, QEvent, QIODevice,
    QItemSelectionModel, QPoint, QPointF, QTime, QSize, QStandardPaths,
    QTimer, Qt, QUrl,
)
from PySide6.QtGui import (
    QColor, QDesktopServices, QEnterEvent, QImage, QPalette, QTextCursor,
    QTextDocument, QTextImageFormat,
)
from PySide6.QtTest import QTest
from PySide6.QtMultimedia import QMediaRecorder
from PySide6.QtPrintSupport import QPrintDialog
from PySide6.QtWebEngineCore import QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDateEdit,
    QFormLayout,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QSizePolicy,
    QStyle,
    QTabWidget,
    QTimeEdit,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QSystemTrayIcon,
    QToolButton,
    QTreeWidget,
)

from lab_manager.database import Database
from lab_manager.auth_store import (
    AuthStore,
    default_user_permissions,
    empty_user_permissions,
)
from lab_manager.details import EntityDetailsDialog, JournalDetailsDialog
from lab_manager.pages import (
    ArchivedPage,
    InventoryDialog,
    JournalDialog,
    MixtureDialog,
    ProtocolDialog,
    ReagentDialog,
    ReagentsPage,
    TrashPage,
    VersionHistoryDialog,
)
from lab_manager.main_window import MainWindow, SettingsDialog, ThemeColorsDialog
from lab_manager.client_settings import ClientSettings
from lab_manager.client import (
    AccountDialog,
    CHAT_INLINE_ATTACHMENT_MAX_BYTES,
    ChatMessageBrowser,
    ChatComposer,
    ChatInvitationCard,
    ChatInviteUserTable,
    ChatInvitationEditDialog,
    ChatVideoPlayerDialog,
    ChatAudioPlayerDialog,
    ChatAudioAttachmentCard,
    SharedChatItemsDialog,
    chat_embed_target,
    ChatPermissionTemplateEditorDialog,
    ChatSettingsDialog,
    HelpWikiDialog,
    ManagedUserDialog,
    OfflineClientWindow,
    OfflineWorkspacePickerDialog,
    OnlineClientLauncher,
    OnlineManagerClient,
    OnlineUserClient,
    PermissionGrid,
    PermissionTemplateEditorDialog,
    PresencePieChart,
    RemoteMixtureDialog,
    RequiredPasswordResetDialog,
    SavedServerMenuRow,
    ServerClientWindow,
    UserDialog,
)
from lab_manager import client as client_module
from lab_manager.server_host import ServerConfig
from lab_manager.theme import ThemeManager
from lab_manager.theme import CHAT_COLOR_KEYS, DARK_THEME, LIGHT_THEME
from lab_manager.time_tools import TimeToolsWidget
from lab_manager.widgets import (
    ClickableLabel, DateEdit, EqualWidthTableWidget, SearchTable,
    SidebarNavigationButton, StickerPackManager, ToggleCheckBox, WrappedHeaderView,
    RECORD_TYPE_COLORS,
    add_record_export_button, add_table_export_button,
    configure_wrapped_header, current_time_format, format_datetime,
)

APP = QApplication.instance() or QApplication([])


def wait_for_login_completion(client, timeout: float = 15) -> None:
    deadline = time.monotonic() + timeout
    while (
        not client.login_loading_overlay.isHidden()
        and time.monotonic() < deadline
    ):
        QTest.qWait(10)
    assert client.login_loading_overlay.isHidden()


def trigger_active_menu_action(index: int) -> None:
    menu = QApplication.activePopupWidget()
    assert isinstance(menu, QMenu)
    menu.actions()[index].trigger()
    menu.close()


@pytest.fixture(autouse=True)
def cleanup_qt_widgets():
    yield
    APP.processEvents()
    for widget in QApplication.topLevelWidgets():
        widget.close()
        widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    APP.processEvents()
    gc.collect()


def test_chat_composer_enter_shift_enter_and_alt_enter_actions():
    composer = ChatComposer()
    sent = []
    scheduled = []
    composer.sendRequested.connect(lambda: sent.append(True))
    composer.sendLaterRequested.connect(lambda: scheduled.append(True))
    try:
        QTest.keyClick(composer, Qt.Key.Key_Return)
        assert sent == [True]
        assert composer.toPlainText() == ""

        QTest.keyClick(
            composer, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier
        )
        assert composer.toPlainText() == "\n"
        assert sent == [True]

        QTest.keyClick(
            composer, Qt.Key.Key_Return, Qt.KeyboardModifier.AltModifier
        )
        QTest.keyClick(
            composer, Qt.Key.Key_Enter, Qt.KeyboardModifier.AltModifier
        )
        assert scheduled == [True, True]
        assert composer.toPlainText() == "\n"
    finally:
        composer.close()


def test_sidebar_navigation_button_height_and_icon_alignment():
    button = SidebarNavigationButton(
        "Reagents",
        APP.style().standardIcon(QStyle.StandardPixmap.SP_DirIcon),
    )
    button.resize(220, button.sizeHint().height())
    button.show()
    APP.processEvents()

    assert button.height() >= 42
    assert button.layout().geometry() == button.contentsRect()
    assert (
        button.icon_label.geometry().center().y()
        == button.rect().center().y()
    )

    button.set_collapsed(True)
    assert (
        button.icon_label.geometry().center().y()
        == button.rect().center().y()
    )
    button.close()


def test_clickable_username_label_activates_without_a_popup():
    label = ClickableLabel("manager")
    activations = []
    label.clicked.connect(lambda: activations.append("opened"))
    label.resize(180, 32)
    label.show()
    APP.processEvents()

    QTest.mouseClick(label, Qt.MouseButton.LeftButton)
    QTest.keyClick(label, Qt.Key.Key_Return)

    assert activations == ["opened", "opened"]
    label.close()


def test_chat_send_button_sends_left_click_and_opens_menu_on_right(
    monkeypatch,
):
    sent = []
    menus = []
    monkeypatch.setattr(
        ServerClientWindow,
        "send_chat_message",
        lambda _client: sent.append("sent"),
    )
    client = ServerClientWindow()
    try:
        assert client.chat_send_button.menu() is None
        client.chat_send_button.click()
        assert sent == ["sent"]

        monkeypatch.setattr(
            QMenu,
            "popup",
            lambda menu, _position: menus.append(
                [action.text() for action in menu.actions()]
            ),
        )
        client.chat_send_button.customContextMenuRequested.emit(QPoint(2, 2))
        assert menus == [["Send now", "Send later…"]]
    finally:
        client.close()


def test_table_row_selection_is_visible_and_selects_whole_row():
    client = ServerClientWindow()
    themes = ThemeManager(APP)
    original_stylesheet = APP.styleSheet()
    try:
        themes.apply()
        table = client.users
        table.setRowCount(1)
        table.setItem(0, 0, QTableWidgetItem("selected user"))
        table.setCurrentCell(0, 0)
        assert table.selectionBehavior() == QTableWidget.SelectionBehavior.SelectRows
        assert table.selectionModel().isRowSelected(0, table.rootIndex())
        assert "QTableWidget::item:selected" in APP.styleSheet()
        assert "QTabBar::tab {" in APP.styleSheet()
        assert "QTabBar::tab + QTabBar::tab" in APP.styleSheet()
        assert "border-left: 1px solid" in APP.styleSheet()
    finally:
        APP.setStyleSheet(original_stylesheet)
        client.close()


def test_auto_away_restores_only_automatically_changed_presence(
    monkeypatch, tmp_path
):
    client = ServerClientWindow()
    try:
        client.client_settings = ClientSettings(tmp_path / "settings.json")
        client.tabs.addTab(client.chat_tab, "Chat")
        client.tabs.setCurrentWidget(client.chat_tab)
        client.stack.setCurrentWidget(client.workspace)
        client.show()
        APP.processEvents()
        client.token = "session"
        client.current_presence = "online"
        requests = []
        monkeypatch.setattr(
            client,
            "request",
            lambda method, path, payload=None: requests.append(
                (method, path, payload)
            ) or {},
        )

        assert client.update_sidebar_presence("away", automatic=True)
        assert client._automatic_away is True
        QTest.keyClick(client.chat_entry, Qt.Key.Key_A)
        assert client.current_presence == "online"
        assert client._automatic_away is False
        assert [request[2] for request in requests] == [
            {"status": "away", "automatic": True},
            {"status": "online", "automatic": True},
        ]

        client.update_sidebar_presence("away")
        requests.clear()
        QTest.keyClick(client.chat_entry, Qt.Key.Key_B)
        assert client.current_presence == "away"
        assert client._automatic_away is False
        assert requests == []
    finally:
        client.token = ""
        client.auto_away_timer.stop()
        client.close()


def test_chat_invitation_cards_fit_the_list_view(monkeypatch):
    client = ServerClientWindow()
    try:
        client.token = "session"
        client.chat_invites.resize(250, 300)
        def request_list(path):
            if path == "/api/chat-invitations":
                return [{
                    "room_id": "room",
                    "room_name": "A very long private chat room name that needs to wrap",
                    "invited_by": "Casey",
                    "rule_set_name": "Participant",
                    "expires_at": None,
                }]
            if path == "/api/chat-invitations/outgoing":
                return []
            raise AssertionError(f"Unexpected endpoint: {path}")

        monkeypatch.setattr(client, "request_list", request_list)
        client.refresh_chat_invitations()
        APP.processEvents()
        item = client.chat_invites.item(0)
        card = client.chat_invites.itemWidget(item)
        assert card is not None
        assert item.sizeHint().width() <= client.chat_invites.viewport().width()
        assert card.maximumWidth() <= client.chat_invites.viewport().width()
        assert card.findChildren(QLabel)[0].wordWrap()
    finally:
        client.token = ""
        client.close()


def test_login_can_save_and_select_named_server_profiles(tmp_path, monkeypatch):
    client = ServerClientWindow()
    secrets = {}
    monkeypatch.setattr(
        "lab_manager.client.keyring.get_keyring",
        lambda: type("Vault", (), {"priority": 1})(),
    )
    monkeypatch.setattr(
        "lab_manager.client.keyring.set_password",
        lambda service, username, password: secrets.__setitem__(
            (service, username), password
        ),
    )
    monkeypatch.setattr(
        "lab_manager.client.keyring.get_password",
        lambda service, username: secrets.get((service, username)),
    )
    monkeypatch.setattr(
        "lab_manager.client.keyring.delete_password",
        lambda service, username: secrets.pop((service, username), None),
    )
    try:
        client.client_settings = ClientSettings(tmp_path / "settings.json")
        client.server.setText("https://lab.example.org:9443")
        monkeypatch.setattr(
            "lab_manager.client.QInputDialog.getText",
            lambda *_args, **_kwargs: ("Research server", True),
        )
        client.save_current_server()
        assert client.saved_server_button.icon().isNull() is False
        assert client.add_server_button.text() == "Save server"
        assert client.login_button.parentWidget().layout().count() > 0
        profile_action = client.saved_server_actions["Research server"]
        assert profile_action.text() == (
            "Research server (https://lab.example.org:9443)"
        )
        profile_action.trigger()
        assert client.server.text() == "https://lab.example.org:9443"
        assert client.selected_server_name == "Research server"

        client.username.setText("alice")
        client.remember_me.setChecked(True)
        client.persist_successful_login("alice", "secret")
        assert secrets[
            ("LabManager saved server: https://lab.example.org:9443", "credentials")
        ] == "secret"
        assert "secret" not in client.client_settings.path.read_text(
            encoding="utf-8"
        )
        client.password.clear()
        client.select_saved_server("Research server")
        assert client.password.text() == "secret"
        client.remember_me.setChecked(False)
        assert secrets == {}
        assert client.saved_server_profile()["remember_me"] is False

        client.select_saved_server("Research server")
        client.username.setText("alice")
        client.password.setText("temporary")
        client.server.setFocus()
        client.server.setCursorPosition(len(client.server.text()))
        QTest.keyClick(client.server, Qt.Key.Key_0)
        assert client.selected_server_name is None
        assert client.remember_me.isEnabled() is False
        assert client.username.text() == "alice"
        assert client.password.text() == "temporary"
    finally:
        client.close()


def test_saved_server_overwrite_and_delete_require_confirmation(tmp_path, monkeypatch):
    client = ServerClientWindow()
    try:
        client.client_settings = ClientSettings(tmp_path / "settings.json")
        client.server.setText("https://old.example.org")
        monkeypatch.setattr(
            "lab_manager.client.QInputDialog.getText",
            lambda *_args, **_kwargs: ("Lab server", True),
        )
        client.save_current_server()

        client.server.setText("https://new.example.org")
        answers = iter([
            QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        ])
        monkeypatch.setattr(
            "lab_manager.client.QMessageBox.question",
            lambda *_args, **_kwargs: next(answers),
        )
        client.save_current_server()
        assert client.client_settings.get("saved_servers")[0]["address"] == (
            "https://old.example.org"
        )
        client.save_current_server()
        assert client.client_settings.get("saved_servers")[0]["address"] == (
            "https://new.example.org"
        )

        monkeypatch.setattr(
            "lab_manager.client.QMessageBox.question",
            lambda *_args, **_kwargs: QMessageBox.StandardButton.No,
        )
        client.delete_saved_server("Lab server")
        assert len(client.client_settings.get("saved_servers")) == 1

        monkeypatch.setattr(
            "lab_manager.client.QMessageBox.question",
            lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
        )
        client.delete_saved_server("Lab server")
        assert client.client_settings.get("saved_servers") == []
    finally:
        client.close()


def test_remember_me_checkbox_click_saves_preference(tmp_path):
    client = ServerClientWindow()
    try:
        client.client_settings = ClientSettings(tmp_path / "settings.json")
        client.client_settings.set(
            "saved_servers",
            [{
                "name": "Lab server",
                "address": "https://lab.example.org",
                "remember_me": False,
                "username": "",
            }],
        )
        client.reload_saved_servers()
        client.select_saved_server("Lab server")
        client.show_online_page()
        client.show()
        APP.processEvents()

        assert client.remember_me.isEnabled()
        QTest.mouseClick(
            client.remember_me,
            Qt.MouseButton.LeftButton,
            pos=QPoint(10, 11),
        )
        APP.processEvents()

        assert client.remember_me.isChecked()
        assert client.saved_server_profile()["remember_me"] is True
        assert "saved after a successful sign-in" in client.login_error.text()
    finally:
        client.close()


def test_remember_me_works_for_a_custom_server(tmp_path, monkeypatch):
    client = ServerClientWindow()
    secrets = {}
    monkeypatch.setattr(
        "lab_manager.client.keyring.get_keyring",
        lambda: type("Vault", (), {"priority": 1})(),
    )
    monkeypatch.setattr(
        "lab_manager.client.keyring.set_password",
        lambda service, username, password: secrets.__setitem__(
            (service, username), password
        ),
    )
    monkeypatch.setattr(
        "lab_manager.client.keyring.get_password",
        lambda service, username: secrets.get((service, username)),
    )
    try:
        settings_path = tmp_path / "settings.json"
        client.client_settings = ClientSettings(settings_path)
        client.server.setText("https://custom.example.org")
        client.username.setText("alice")
        client.show_online_page()
        client.show()
        APP.processEvents()

        assert client.remember_me.isEnabled()
        QTest.mouseClick(
            client.remember_me,
            Qt.MouseButton.LeftButton,
            pos=QPoint(10, 11),
        )
        APP.processEvents()
        assert client.remember_me.isChecked()
        client.persist_successful_login("alice", "test-secret")
        assert secrets[
            ("LabManager saved server: https://custom.example.org", "credentials")
        ] == "test-secret"
        assert "test-secret" not in settings_path.read_text(encoding="utf-8")
    finally:
        client.close()

    next_client = ServerClientWindow()
    try:
        next_client.client_settings = ClientSettings(settings_path)
        next_client.server.setText("https://custom.example.org")
        next_client.show_online_page()
        assert next_client.remember_me.isChecked()
        assert next_client.username.text() == "alice"
        assert next_client.password.text() == "test-secret"
    finally:
        next_client.close()


def test_save_server_keeps_and_stores_entered_password(tmp_path, monkeypatch):
    client = ServerClientWindow()
    secrets = {}
    monkeypatch.setattr(
        "lab_manager.client.keyring.get_keyring",
        lambda: type("Vault", (), {"priority": 1})(),
    )
    monkeypatch.setattr(
        "lab_manager.client.keyring.set_password",
        lambda service, username, password: secrets.__setitem__(
            (service, username), password
        ),
    )
    monkeypatch.setattr(
        "lab_manager.client.keyring.get_password",
        lambda service, username: secrets.get((service, username)),
    )
    try:
        client.client_settings = ClientSettings(tmp_path / "settings.json")
        client.server.setText("https://lab.example.org")
        client.use_custom_server()
        client.username.setText("alice")
        client.password.setText("test-secret")
        client.remember_me.setChecked(True)
        monkeypatch.setattr(
            "lab_manager.client.QInputDialog.getText",
            lambda *_args, **_kwargs: ("Lab server", True),
        )

        client.save_current_server()

        assert client.username.text() == "alice"
        assert client.password.text() == "test-secret"
        assert client.saved_server_profile()["remember_me"] is True
        assert client.saved_server_profile()["username"] == "alice"
        assert secrets[
            ("LabManager saved server: https://lab.example.org", "credentials")
        ] == "test-secret"
    finally:
        client.close()


def test_save_server_needs_only_an_address(tmp_path, monkeypatch):
    client = ServerClientWindow()
    try:
        client.client_settings = ClientSettings(tmp_path / "settings.json")
        client.server.setText("https://lab.example.org")
        client.use_custom_server()
        monkeypatch.setattr(
            "lab_manager.client.QInputDialog.getText",
            lambda *_args, **_kwargs: ("", True),
        )

        client.save_current_server()

        assert client.client_settings.get("saved_servers")[0]["name"] == (
            "lab.example.org"
        )
        assert client.username.text() == ""
        assert client.password.text() == ""
        assert client.login_error.text() == "Saved server 'lab.example.org'."
    finally:
        client.close()


def test_login_password_visibility_can_be_toggled():
    client = ServerClientWindow()
    try:
        client.password.setText("test-secret")
        assert client.password.echoMode() == QLineEdit.EchoMode.Password
        client.show_password.setChecked(True)
        assert client.password.echoMode() == QLineEdit.EchoMode.Normal
        client.show_password.setChecked(False)
        assert client.password.echoMode() == QLineEdit.EchoMode.Password
    finally:
        client.close()


def test_login_shows_translucent_loading_overlay_until_auth_finishes(
    monkeypatch,
):
    client = ServerClientWindow()
    request_started = threading.Event()
    release_request = threading.Event()
    request_calls = []
    try:
        client.server.setText("https://lab.example.org")
        client.username.setText("alice")
        client.password.setText("secret")
        client.login_stack.setCurrentWidget(client.online_page)

        def request(method, path, payload=None):
            request_calls.append((method, path, payload))
            request_started.set()
            release_request.wait(3)
            raise RuntimeError("Invalid username or password.")

        monkeypatch.setattr(client, "request", request)
        client.show()
        client.start_login()

        assert request_started.wait(1)
        assert not client.login_loading_overlay.isHidden()
        assert not client.online_page_content.isHidden()
        assert "rgba(0, 0, 0, 34)" in (
            client.login_loading_overlay.styleSheet()
        )
        assert not client.username.isEnabled()
        initial_text = client.login_loading_overlay.label.text()
        QTest.qWait(350)
        assert client.login_loading_overlay.label.text() != initial_text
        release_request.set()

        deadline = time.monotonic() + 3
        while (
            not client.login_loading_overlay.isHidden()
            and time.monotonic() < deadline
        ):
            QTest.qWait(10)
        assert client.login_loading_overlay.isHidden()
        assert client.login_error.text() == "Invalid username or password."
        assert client.username.isEnabled()
        assert request_calls == [(
            "POST",
            "/auth/login",
            {"username": "alice", "password": "secret"},
        )]
    finally:
        release_request.set()
        client.close()


def test_chat_tag_completion_popup_and_composer_button_layout():
    client = ServerClientWindow()
    try:
        client.show()
        client.activateWindow()
        client.stack.setCurrentWidget(client.workspace)
        if client.tabs.indexOf(client.chat_tab) < 0:
            client.tabs.addTab(client.chat_tab, "Chat")
        client.tabs.setCurrentWidget(client.chat_tab)
        APP.processEvents()
        client._chat_available_tags = ["buffer", "butter", "reagent"]
        client.chat_entry.setFocus()
        client.chat_entry.setPlainText("#bu")
        cursor = client.chat_entry.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        client.chat_entry.setTextCursor(cursor)
        client.update_chat_tag_suggestions()
        assert client.chat_tag_popup.isVisible()
        assert client.chat_entry.hasFocus()
        QTest.keyClicks(client.chat_entry, "f")
        assert client.chat_entry.toPlainText() == "#buf"
        assert [
            client.chat_tag_list.item(index).text()
            for index in range(client.chat_tag_list.count())
        ] == ["#buffer"]
        QTest.keyClick(client.chat_entry, Qt.Key.Key_Backspace)
        assert client.chat_entry.toPlainText() == "#bu"
        assert client.chat_entry.hasFocus()
        assert [
            client.chat_tag_list.item(index).text()
            for index in range(client.chat_tag_list.count())
        ] == ["#buffer", "#butter"]
        client.chat_tag_list.setCurrentRow(1)
        QTest.keyClick(client.chat_entry, Qt.Key.Key_Return)
        assert client.chat_entry.toPlainText() == "#butter "
        assert not client.chat_tag_popup.isVisible()

        wrapper = client.chat_entry.parentWidget()
        assert wrapper.objectName() == "composerWrapper"
        assert client.chat_plus_button.parentWidget().parentWidget() is wrapper
        assert client.chat_attach_button.parentWidget().parentWidget() is wrapper
        assert client.chat_media_button.parentWidget().parentWidget() is wrapper
        assert isinstance(client.chat_send_button, QToolButton)
        assert isinstance(client.chat_voice_button, QToolButton)
        for button in (
            client.chat_media_button,
            client.chat_voice_button,
            client.chat_send_button,
        ):
            assert button.objectName() == "circleControl"
            assert button.size() == client.chat_media_button.size()
            parent = button.parentWidget()
            assert button.geometry().left() >= 0
            assert button.geometry().top() >= 0
            assert button.geometry().right() < parent.width()
            assert button.geometry().bottom() < parent.height()
    finally:
        client.close()


def test_chat_reference_is_an_inline_link_and_members_show_presence(monkeypatch):
    client = ServerClientWindow()
    try:
        def request_list(path):
            if "/messages?after_id=0" in path:
                return [{
                    "id": 1,
                    "created_at": "2026-12-23T00:00:00+00:00",
                    "username": "alice",
                    "content": "Please check",
                    "reference": {
                        "entity_type": "reagent",
                        "entity_id": 7,
                        "name": "Sodium chloride",
                    },
                }]
            if "/messages?after_id=" in path:
                return []
            if path.endswith("/members"):
                return [{
                    "id": "alice-id",
                    "username": "alice",
                    "presence": "away",
                }]
            if path == "/api/chat-invitations":
                return []
            if path == "/api/chat-invitations/outgoing":
                return []
            if path == "/api/chats":
                return [{
                    "id": "room-1",
                    "name": "Private lab",
                    "is_public": False,
                    "unread_count": 0,
                }]
            raise AssertionError(f"Unexpected endpoint: {path}")

        monkeypatch.setattr(client, "request_list", request_list)
        client.stack.setCurrentWidget(client.workspace)
        if client.tabs.indexOf(client.chat_tab) < 0:
            client.tabs.addTab(client.chat_tab, "Chat")
        client.tabs.setCurrentWidget(client.chat_tab)
        client.token = "session"
        chat = client.chat_rooms_list.item(0)
        if chat is None:
            chat = QListWidgetItem("Private lab")
            chat.setData(Qt.ItemDataRole.UserRole, "room-1")
            client.chat_rooms_list.addItem(chat)
        else:
            chat.setText("Private lab")
            chat.setData(Qt.ItemDataRole.UserRole, "room-1")
        client.chat_rooms_list.setCurrentItem(chat)
        deadline = time.monotonic() + 3
        while (
            not client.chat_initial_loading_overlay.isHidden()
            and time.monotonic() < deadline
        ):
            QTest.qWait(10)

        assert isinstance(client.chat_messages, QTextBrowser)
        rendered = client.chat_messages.toHtml()
        assert 'href="labmanager://reference/reagent/7"' in rendered
        assert "Sodium chloride" in rendered
        assert "alice:" in client.chat_messages.toPlainText()
        assert "text-decoration: underline" in rendered
        assert "Please check" in client.chat_messages.toPlainText()
        deadline = time.monotonic() + 3
        while client.chat_members.count() == 0 and time.monotonic() < deadline:
            QTest.qWait(10)
        assert client.chat_members.item(0).text() == ""
        member_row = client.chat_members.itemWidget(client.chat_members.item(0))
        assert member_row.select_button.text() == "alice"
        assert member_row.row.itemAt(0).widget().text() == "●"
    finally:
        client.token = ""
        client.close()


def test_send_message_opens_existing_one_to_one_chat(monkeypatch):
    client = ServerClientWindow()
    try:
        client.user = {"id": "current-user"}
        monkeypatch.setattr(client, "has_permission", lambda *_args: True)
        rooms = [
            {"id": "group-chat", "is_public": False},
            {
                "id": "existing-direct-chat",
                "is_public": False,
                "latest_message_id": 25,
            },
            {"id": "public-chat", "is_public": True},
        ]
        members_by_room = {
            "group-chat": [
                {"id": "current-user"},
                {"id": "target-user"},
                {"id": "another-user"},
            ],
            "existing-direct-chat": [
                {"id": "current-user"},
                {"id": "target-user"},
            ],
        }
        requested = []

        def request_list(path):
            requested.append(path)
            if path == "/api/chats":
                return rooms
            room_id = path.split("/")[3]
            return members_by_room[room_id]

        monkeypatch.setattr(client, "request_list", request_list)
        monkeypatch.setattr(
            client,
            "request",
            lambda *args, **kwargs: pytest.fail(
                "An existing direct chat should not create or invite."
            ),
        )
        client.chat_rooms_list.blockSignals(True)

        def refresh_rooms():
            item = QListWidgetItem("Existing direct chat")
            item.setData(
                Qt.ItemDataRole.UserRole, "existing-direct-chat"
            )
            client.chat_rooms_list.clear()
            client.chat_rooms_list.addItem(item)

        monkeypatch.setattr(client, "refresh_chat_rooms", refresh_rooms)
        client.start_direct_chat({
            "id": "target-user",
            "username": "alice",
        })

        assert requested == [
            "/api/chats",
            "/api/chats/group-chat/members",
            "/api/chats/existing-direct-chat/members",
        ]
        assert client.chat_rooms_list.currentItem().data(
            Qt.ItemDataRole.UserRole
        ) == "existing-direct-chat"
    finally:
        client.chat_rooms_list.blockSignals(False)
        client.close()


def test_chat_reference_picker_is_a_searchable_popup(monkeypatch):
    client = ServerClientWindow()
    try:
        client.chat_member_can_link_now = True
        monkeypatch.setattr(
            client,
            "has_permission",
            lambda kind, action: (
                kind in {"reagent", "mixture"} and action in {"read", "link"}
            ),
        )
        requested = []

        def request_list(path):
            requested.append(path)
            if path == "/api/lab/reagent":
                return [
                    {"id": 7, "name": "Sodium chloride"},
                    {"id": 8, "name": "Copper sulfate"},
                ]
            if path == "/api/lab/mixture":
                return [{"id": 12, "name": "Buffer solution"}]
            raise AssertionError(f"Unexpected endpoint: {path}")

        monkeypatch.setattr(client, "request_list", request_list)
        client.choose_chat_reference()

        assert client.chat_reference_popup.isVisible()
        assert client.chat_reference_popup.windowFlags() & Qt.WindowType.Popup
        assert client.chat_reference_kind.count() == 2
        client.chat_reference_search.setText("sodium")
        assert client.chat_reference_list.count() == 1
        client.chat_reference_list.setCurrentRow(0)
        client.chat_reference_insert.click()

        assert client.chat_entry.toPlainText() == "Sodium chloride "
        assert "labmanager://reference/reagent/7" in (
            client.chat_entry.document().toHtml()
        )
        assert requested == ["/api/lab/reagent"]
    finally:
        client.close()


def test_chat_search_cards_show_sender_context_and_media_previews(monkeypatch):
    client = ServerClientWindow()
    image = QImage(16, 12, QImage.Format.Format_ARGB32)
    image.fill(QColor("blue"))
    image_buffer = QBuffer()
    assert image_buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(image_buffer, "PNG")
    image_data = bytes(image_buffer.data())
    results = [
        {
            "id": 11,
            "room_id": "room-1",
            "room_name": "Safety chat",
            "username": "riley",
            "created_at": "2026-12-24T11:00:00+00:00",
            "content": "Video details",
            "attachments": [{
                "id": 8,
                "file_name": "clip.mp4",
                "mime_type": "video/mp4",
            }],
        },
        {
            "id": 10,
            "room_id": "room-1",
            "room_name": "Safety chat",
            "username": "casey",
            "created_at": "2026-12-24T10:00:00+00:00",
            "content": "<b>Image details</b>",
            "attachments": [{
                "id": 7,
                "file_name": "preview.gif",
                "mime_type": "image/gif",
            }],
        },
    ]
    try:
        client.has_permission = lambda *_args: True
        client.token = "session"
        monkeypatch.setattr("threading.Thread.start", lambda _thread: None)
        monkeypatch.setattr(
            client, "request_list", lambda *_args, **_kwargs: results
        )
        client.chat_search_bar.setText("preview")
        client.chat_search_debounce.stop()
        client.run_chat_search()

        assert client.chat_search_results.count() == 2
        video_card = client.chat_search_results.itemWidget(
            client.chat_search_results.item(0)
        )
        video_preview = video_card.findChild(
            QLabel, "chatSearchMediaPreview"
        )
        assert video_preview is not None
        assert not video_preview.pixmap().isNull()
        assert "Video" in video_preview.toolTip()

        image_card = client.chat_search_results.itemWidget(
            client.chat_search_results.item(1)
        )
        sender = image_card.findChild(QLabel, "chatSearchSender")
        context = image_card.findChild(QLabel, "caption")
        image_preview = image_card.findChild(
            QLabel, "chatSearchMediaPreview"
        )
        message = image_card.findChild(QLabel, "chatSearchMessage")
        assert sender.text() == "From: casey"
        assert "Safety chat" in context.text()
        assert "Sent:" in context.text()
        assert image_preview.text() == "GIF preview"
        assert message.textFormat() == Qt.TextFormat.PlainText
        assert message.text() == "<b>Image details</b>"
        client._on_chat_search_thumbnail_loaded(
            1, 10, 7, image_data, ""
        )
        assert not image_preview.pixmap().isNull()
    finally:
        client.token = ""
        client.close()


def test_chat_colors_use_theme_palette_and_balance_user_assignments():
    client = ServerClientWindow()
    palette = ["#123456", "#234567", "#345678"]
    previous_palette = APP.property("labmanager_chat_user_colors")
    try:
        client.user = {"username": "self"}
        APP.setProperty("labmanager_chat_user_colors", palette)
        assert client.chat_user_color("self") == "#ffffff"
        assert client.chat_user_color("alice") == palette[0]
        assert client.chat_user_color("bob") == palette[1]
        assert client.chat_user_color("charlie") == palette[2]
        assert client.chat_user_color("david") == palette[0]
        assert client.chat_user_color("ALICE") == palette[0]
    finally:
        APP.setProperty("labmanager_chat_user_colors", previous_palette)
        client.close()


def test_chat_settings_dialog_disables_capabilities_not_granted_by_account():
    dialog = ChatSettingsDialog(
        {
            "name": "Lab chat",
            "members": [{
                "id": "member-1",
                "username": "alice",
                "can_send": True,
                "can_attach_files": False,
                "can_send_voice_messages": False,
                "can_invite": False,
                "can_manage_members": False,
                "can_send_allowed": True,
                "can_invite_allowed": False,
                "can_manage_members_allowed": False,
            }],
        },
        None,
    )
    try:
        member = dialog.member_rows[0]
        assert member["can_send"].isEnabled()
        assert not member["can_invite"].isEnabled()
        assert not member["can_manage_members"].isEnabled()
        assert dialog.permissions() == [{
            "user_id": "member-1",
            "permission_template_id": None,
            "can_send": True,
            "can_attach_files": False,
            "can_send_voice_messages": False,
            "can_invite": False,
            "can_manage_members": False,
            "can_link": False,
        }]
    finally:
        dialog.close()


def test_chat_permission_dependencies_toggle_text_with_file_and_voice_access():
    dialog = ChatSettingsDialog(
        {
            "members": [{
                "id": "member-1",
                "username": "alice",
                "can_send": True,
                "can_attach_files": True,
                "can_send_voice_messages": True,
                "can_invite": False,
                "can_manage_members": False,
                "can_link": True,
                "can_send_allowed": True,
                "can_attach_files_allowed": True,
                "can_send_voice_messages_allowed": True,
                "can_invite_allowed": True,
                "can_manage_members_allowed": True,
            }],
        },
        None,
    )
    try:
        member = dialog.member_rows[0]
        member["can_send"].setChecked(False)
        assert not member["can_attach_files"].isChecked()
        assert not member["can_send_voice_messages"].isChecked()
        assert not member["can_link"].isChecked()
        member["can_attach_files"].setChecked(True)
        assert member["can_send"].isChecked()
    finally:
        dialog.close()


def test_custom_chat_rules_revert_selection_when_editor_is_cancelled(monkeypatch):
    class CancelCustomRules:
        def __init__(self, _template, _parent, *, show_name):
            assert show_name is False

        @staticmethod
        def setWindowTitle(_title):
            pass

        @staticmethod
        def exec():
            return QDialog.DialogCode.Rejected

    monkeypatch.setattr(
        "lab_manager.client.ChatPermissionTemplateEditorDialog",
        CancelCustomRules,
    )
    dialog = ChatSettingsDialog(
        {
            "name": "Lab chat",
            "members": [{
                "id": "member-1",
                "username": "alice",
                "permission_template_id": "read-only",
                "can_send": True,
                "can_invite": False,
                "can_manage_members": False,
                "can_link": False,
                "can_send_allowed": True,
                "can_invite_allowed": True,
                "can_manage_members_allowed": True,
            }],
        },
        None,
        [{
            "id": "read-only",
            "name": "Read only",
            "permissions": {
                "can_send": True,
                "can_invite": False,
                "can_manage_members": False,
                "can_link": False,
            },
        }],
    )
    try:
        row = dialog.member_rows[0]
        row["template"].setCurrentIndex(0)
        assert row["template"].currentData() == "read-only"
        assert row["template"].currentText() == "Read only"
        assert row["can_send"].isChecked()
        assert not row["can_invite"].isChecked()
    finally:
        dialog.close()


def test_activating_current_custom_chat_rules_opens_permission_editor(monkeypatch):
    class AcceptCustomRules:
        def __init__(self, _template, _parent, *, show_name):
            assert show_name is False

        @staticmethod
        def setWindowTitle(_title):
            pass

        @staticmethod
        def exec():
            return QDialog.DialogCode.Accepted

        @staticmethod
        def permissions():
            return {
                "can_send": True,
                "can_attach_files": True,
                "can_send_voice_messages": True,
                "can_invite": True,
                "can_manage_members": False,
                "can_link": True,
            }

    monkeypatch.setattr(
        "lab_manager.client.ChatPermissionTemplateEditorDialog",
        AcceptCustomRules,
    )
    dialog = ChatSettingsDialog(
        {
            "name": "Lab chat",
            "members": [{
                "id": "member-1",
                "username": "alice",
                "permission_template_id": None,
                "can_send": True,
                "can_invite": False,
                "can_manage_members": False,
                "can_link": False,
                "can_send_allowed": True,
                "can_invite_allowed": True,
                "can_manage_members_allowed": True,
            }],
        },
        None,
    )
    try:
        row = dialog.member_rows[0]
        row["template"].activated.emit(0)
        assert row["template"].currentText() == "Custom rules"
        assert row["can_invite"].isChecked()
        assert row["can_link"].isChecked()
    finally:
        dialog.close()


def test_configure_chat_is_disabled_for_public_chat_even_for_owner():
    client = ServerClientWindow()
    try:
        client.selected_chat_id = lambda: "public-room"
        client.chat_rooms_by_id = {
            "public-room": {
                "id": "public-room",
                "name": "Public",
                "is_public": True,
                "created_by": "owner-id",
            }
        }
        client.user = {"id": "owner-id", "role": "manager"}
        client.has_admin_action = lambda *_args: True

        client.configure_chat_room_controls([])

        assert not client.chat_configure_button.isEnabled()
        assert "Public chats" in client.chat_configure_button.toolTip()
        client.configure_chat()
        assert client.chat_status.text() == "Public chats cannot be configured."
    finally:
        client.token = ""
        client.close()


def test_chat_table_dropdowns_fit_rows_and_show_selected_values():
    theme_properties = (
        "labmanager_chat_user_colors",
        "labmanager_status_colors",
        "labmanager_theme_colors",
        "labmanager_date_format",
        "labmanager_time_format",
    )
    previous_stylesheet = APP.styleSheet()
    previous_properties = {
        name: APP.property(name) for name in theme_properties
    }
    theme = ThemeManager(APP)
    theme.colors = DARK_THEME
    theme.theme_name = "Dark"
    theme.apply()
    settings = {
        "name": "Lab chat",
        "members": [
            {
                "id": "member-1",
                "username": "chemist",
                "permission_template_id": None,
                "can_send": True,
                "can_invite": True,
                "can_manage_members": True,
                "can_send_allowed": True,
                "can_invite_allowed": True,
                "can_manage_members_allowed": True,
            },
            {
                "id": "member-2",
                "username": "manager",
                "permission_template_id": "read-only",
                "can_send": True,
                "can_invite": True,
                "can_manage_members": True,
                "can_send_allowed": True,
                "can_invite_allowed": True,
                "can_manage_members_allowed": True,
            },
        ],
    }
    templates = [{"id": "read-only", "name": "Read only"}]
    dialog = ChatSettingsDialog(settings, None, templates)
    invite_table = ChatInviteUserTable(
        [{"id": "member-1", "username": "chemist", "role": "user"}],
        templates,
        [],
    )
    try:
        configure_combos = [
            row["template"] for row in dialog.member_rows
        ]
        assert [combo.currentText() for combo in configure_combos] == [
            "Custom rules",
            "Read only",
        ]
        assert all(
            combo.sizeHint().height() <= dialog.table.rowHeight(row)
            for row, combo in enumerate(configure_combos)
        )
        assert all(
            combo.minimumWidth() >= combo.sizeHint().width()
            for combo in configure_combos
        )

        invite_combos = [
            invite_table.cellWidget(0, column) for column in (3, 4)
        ]
        assert [combo.currentText() for combo in invite_combos] == [
            "Participant (send, attach and voice)",
            "No expiration",
        ]
        assert all(
            combo.sizeHint().height() <= invite_table.rowHeight(0)
            for combo in invite_combos
        )
        assert all(
            combo.minimumWidth() >= combo.sizeHint().width()
            for combo in invite_combos
        )
    finally:
        dialog.close()
        invite_table.close()
        APP.setStyleSheet(previous_stylesheet)
        for name, value in previous_properties.items():
            APP.setProperty(name, value)


def test_manager_records_defaults_to_compound_general_columns_and_sidebar_presence():
    client = ServerClientWindow()
    try:
        visible_headers = {
            client.records.horizontalHeaderItem(column).text()
            for column in range(client.records.columnCount())
            if not client.records.isColumnHidden(column)
        }
        assert {"Name", "Aliases", "Form", "Storage temperature",
                "Description", "Tags", "Notes"} <= visible_headers
        assert client.manager_sidebar_username.text() == "User"
        assert client.manager_sidebar_presence.objectName() == "presenceControl"
        assert client.manager_sidebar_search.placeholderText() == "Search all records…"
        assert client.manager_sidebar_search_help.accessibleName() == (
            "Search syntax help"
        )
        for username_button in (
            client.user_sidebar_username,
            client.manager_sidebar_username,
        ):
            assert isinstance(username_button, ClickableLabel)
            assert username_button.objectName() == "brand"
            assert username_button.accessibleName() == "Open user account"
            assert username_button.alignment() & Qt.AlignmentFlag.AlignLeft
        assert all(
            button.text() != "User"
            for button in (
                *client.online_sidebar_buttons,
                *client.manager_sidebar_controls,
            )
        )
        assert not hasattr(client, "backup_tab")
        assert hasattr(client, "statistics_tab")
        manager_record_types = [
            client.entity_type.itemData(index)
            for index in range(client.entity_type.count())
        ]
        assert manager_record_types == ["compound", "protocol", "inventory"]
        permission_types = [
            client.permission_template_role.itemData(index)
            for index in range(client.permission_template_role.count())
        ]
        assert permission_types == ["user", "chat"]
        assert not isinstance(client.permission_categories, QTabWidget)
        client.permission_template_role.setCurrentIndex(
            client.permission_template_role.findData("chat")
        )
        assert client.permission_categories.currentWidget() is (
            client.chat_permission_templates_tab
        )
        client.permission_template_role.setCurrentIndex(
            client.permission_template_role.findData("user")
        )
        assert client.permission_categories.currentWidget() is (
            client.account_permission_templates_page
        )
        assert isinstance(client.manager_fullscreen, ToggleCheckBox)
        assert isinstance(client.manager_tooltips, ToggleCheckBox)
        assert isinstance(client.manager_double_click, ToggleCheckBox)
        assert isinstance(client.require_complex_passwords, QCheckBox)
        for button in (
            *client.online_sidebar_buttons,
            *client.manager_nav_buttons.values(),
            *client.manager_sidebar_controls,
        ):
            assert button.layout().itemAt(0).widget() is button.icon_label
            assert button.layout().itemAt(1).widget() is button.text_label
            assert button.icon_label.width() == button.icon_label.height() == 36
            assert button.iconSize().width() == 32
            assert button.text_label.alignment() & Qt.AlignmentFlag.AlignLeft
            if button.badge is not None:
                assert button.badge.parentWidget() is button
            button.resize(220, max(42, button.sizeHint().height()))
            button.show()
            APP.processEvents()
            assert (
                button.icon_label.geometry().center().y()
                == button.rect().center().y()
            )
    finally:
        client.close()


def test_manager_users_table_shows_full_color_coded_presence(monkeypatch):
    client = ServerClientWindow()
    try:
        monkeypatch.setattr(
            client,
            "request_list",
            lambda path: (
                [{
                    "id": "manager-1",
                    "username": "manager",
                    "role": "manager",
                    "active": True,
                    "must_change_password": False,
                    "permission_template_id": "read-only",
                    "created_at": "2026-12-24T00:00:00+00:00",
                }]
                if path == "/manager/users"
                else [{
                    "id": "manager-1",
                    "presence": "do_not_disturb",
                }]
            ),
        )
        client.permission_templates = [{
            "id": "read-only",
            "name": "Read only",
        }]
        client.refresh_users()

        assert client.users.item(0, 1).text() == "manager"
        status_cell = client.users.item(0, 4)
        assert status_cell.text() == "● Do Not Disturb"
        assert status_cell.foreground().color() == client.presence_color(
            "do_not_disturb"
        )
    finally:
        client.close()


def test_statistics_populate_both_presence_pie_charts(monkeypatch):
    client = ServerClientWindow()
    try:
        client.token = "session"
        monkeypatch.setattr(
            client,
            "request",
            lambda _method, _path: {
                "statistics": {"total_users": 4, "online_users": 2},
                "disk_total_bytes": 100,
                "disk_used_bytes": 60,
                "disk_available_bytes": 40,
                "database_bytes": 20,
                "auth_database_bytes": 8,
                "lab_database_bytes": 12,
                "presence_statistics": {
                    "all_users": {
                        "online": 1,
                        "away": 1,
                        "do_not_disturb": 0,
                        "offline": 2,
                    },
                    "online_users": {
                        "online": 1,
                        "away": 1,
                        "do_not_disturb": 0,
                        "offline": 0,
                    },
                },
                "workload_activity": [
                    {
                        "date": f"2026-03-{day:02d}",
                        "workspace_changes": day,
                        "chat_messages": day + 1,
                        "successful_logins": day + 2,
                    }
                    for day in range(1, 8)
                ],
            },
        )
        client.refresh_statistics()

        assert client.all_users_presence_chart.counts["offline"] == 2
        assert sum(client.online_users_presence_chart.counts.values()) == 2
        assert client.workload_activity_chart is not None
        assert len(client.workload_activity_chart.entries) == 7
        assert client.workload_activity_chart.entries[-1] == {
            "date": "2026-03-07",
            "workspace_changes": 7,
            "chat_messages": 8,
            "successful_logins": 9,
        }
        client.workload_activity_chart.resize(700, 144)
        chart_image = QImage(700, 144, QImage.Format.Format_ARGB32)
        client.workload_activity_chart.render(chart_image)
        assert client.statistics_storage_panel.isAncestorOf(
            client.all_users_presence_chart
        )
        assert client.statistics_storage_panel.isAncestorOf(
            client.online_users_presence_chart
        )
        storage_layout = client.statistics_storage_panel.layout()
        assert isinstance(storage_layout, QGridLayout)
        all_users_host = client.all_users_presence_chart.parentWidget()
        online_users_host = client.online_users_presence_chart.parentWidget()
        assert storage_layout.getItemPosition(
            storage_layout.indexOf(all_users_host)
        ) == (0, 0, 1, 1)
        assert storage_layout.getItemPosition(
            storage_layout.indexOf(online_users_host)
        ) == (0, 1, 1, 1)
        assert storage_layout.getItemPosition(
            storage_layout.indexOf(client.storage_chart.parentWidget())
        ) == (1, 0, 1, 2)
        assert sum(
            frame.frameShape() == QFrame.Shape.VLine
            for frame in client.statistics_storage_panel.findChildren(QFrame)
        ) == 0
        assert client.storage_chart.parentWidget().parentWidget() is (
            client.statistics_storage_panel
        )
        responsive_chart = PresencePieChart("Chart")
        responsive_chart.resize(388, 300)
        square_bounds = responsive_chart.chart_bounds()
        assert square_bounds.width() == square_bounds.height()
        storage_bounds = client.storage_chart.rect().adjusted(
            34, 34, -34, -34
        )
        assert square_bounds.width() == storage_bounds.width()
        statistics_layout = client.statistics_content_layout
        storage_panel_item = statistics_layout.itemAt(
            statistics_layout.indexOf(client.statistics_storage_panel)
        )
        assert storage_panel_item.alignment() & Qt.AlignmentFlag.AlignTop
        assert statistics_layout.itemAt(
            statistics_layout.count() - 1
        ).spacerItem() is not None
        assert (
            client.statistics_storage_panel.sizePolicy().verticalPolicy()
            == QSizePolicy.Policy.Fixed
        )
        metric_cards = [
            frame for frame in client.statistics_tab.findChildren(QFrame)
            if frame is not client.statistics_storage_panel
            and frame.property("panel") == "true"
        ]
        assert metric_cards
        assert all(
            card.minimumHeight() >= 68
            and any(
                label.wordWrap()
                for label in card.findChildren(QLabel)
                if label.objectName() == "section_subtitle"
            )
            for card in metric_cards
        )
        for chart_host in (all_users_host, online_users_host):
            chart_item = storage_layout.itemAt(
                storage_layout.indexOf(chart_host)
            )
            assert chart_item.alignment() & Qt.AlignmentFlag.AlignTop
        client.statistics_storage_panel.resize(520, 620)
        storage_layout.activate()
        for chart in (
            client.all_users_presence_chart,
            client.online_users_presence_chart,
        ):
            chart_position = chart.mapTo(
                client.statistics_storage_panel, QPoint(0, 0)
            )
            assert chart_position.x() >= 0
            assert chart_position.x() + chart.width() <= (
                client.statistics_storage_panel.width()
            )
        assert client.statistics_scroll_area.widgetResizable()
        assert client.statistics_metric_groups == {
            "Accounts": ["Total users", "Active users", "Logins"],
            "Laboratory records": [
                "Reagents", "Mixtures", "Protocols", "Inventory items",
            ],
            "Activity": [
                "Archived records", "Inventory transactions",
                "Activity in last 7 days",
            ],
        }
        assert not {
            "online_users", "private_chats", "public_chats", "chat_messages",
            "pending_invitations", "journal_entries",
        } & set(client.statistics_metric_keys.values())
    finally:
        client.close()


def test_manager_global_search_uses_aliases_and_can_open_result(monkeypatch):
    client = ServerClientWindow()
    requests = []
    try:
        client.manager_sidebar_search.setText("$salt")
        client.token = "test-token"
        client.user = {
            "id": "manager-id",
            "role": "manager",
            "permissions": default_user_permissions(),
        }
        monkeypatch.setattr(client, "has_permission", lambda _kind, _action: True)

        def request_list(path):
            requests.append(path)
            if "/reagent?" in path:
                return [{
                    "id": 3,
                    "name": "Sodium chloride",
                    "alternative_names": "salt, table salt",
                }]
            if path == "/api/lab/reagent":
                return [{"id": 3, "name": "Sodium chloride"}]
            if path == "/api/lab/mixture":
                return [{"id": 4, "name": "Buffer"}]
            return [{"id": 4, "name": "Buffer", "alternative_names": "buffer"}]

        monkeypatch.setattr(client, "request_list", request_list)

        client.run_manager_global_search()
        assert requests == [
            "/api/lab/reagent?limit=1000",
            "/api/lab/mixture?limit=1000",
        ]
        assert client.tabs.currentWidget() is client.search_results_tab
        assert client._search_results_matches == [
            ("reagent", "Sodium chloride", 3, "", {})
        ]

        if client.entity_type.findData("compound") < 0:
            client.entity_type.addItem("Compounds", "compound")
        client.open_manager_search_result("reagent", 3)
        assert client.tabs.currentWidget() is client.data_tab
        assert client.records.currentRow() >= 0
        assert client.records.item(
            client.records.currentRow(), 0
        ).data(Qt.ItemDataRole.UserRole) == 3
    finally:
        client.token = ""
        client.close()


def test_online_user_global_search_queries_only_permitted_record_types(
    monkeypatch,
):
    client = ServerClientWindow()
    requests = []
    try:
        client.online_global_search.setText("wash")
        monkeypatch.setattr(
            client,
            "has_permission",
            lambda kind, action: action == "read"
            and kind in {"reagent", "journal"},
        )

        def request_list(path):
            requests.append(path)
            if path == "/api/users/search?q=wash":
                return []
            if "/reagent?" in path:
                return [{"id": 3, "name": "Wash reagent"}]
            if "/journal?" in path:
                return [{"id": 8, "title": "Wash record"}]
            raise AssertionError(f"Unexpected endpoint: {path}")

        monkeypatch.setattr(client, "request_list", request_list)

        client.run_online_global_search()

        assert requests == [
            "/api/users/search?q=wash",
            "/api/lab/reagent?limit=1000",
            "/api/lab/journal?limit=1000",
        ]
        assert client._search_results_matches == [
            ("reagent", "Wash reagent", 3, "", {}),
            ("journal", "Wash record", 8, "", {}),
        ]
        assert client.tabs.currentWidget() is client.search_results_tab
    finally:
        client.close()


def test_global_search_includes_chats_and_double_click_opens_selected_chat(
    monkeypatch,
):
    client = ServerClientWindow()
    requests = []
    selected_rooms = []
    room = {
        "id": "room-1",
        "name": "Project lab",
        "is_public": True,
    }
    try:
        client.user = {"id": "manager-id", "role": "manager"}
        if client.tabs.indexOf(client.chat_tab) < 0:
            client.tabs.addTab(client.chat_tab, "Chat")
        client.manager_sidebar_search.setText("project")
        monkeypatch.setattr(
            client,
            "has_permission",
            lambda kind, action: kind == "chat" and action == "read",
        )

        def request_list(path):
            requests.append(path)
            if path == "/api/users/search?q=project":
                return []
            if path == "/api/chats":
                return [room]
            raise AssertionError(f"Unexpected endpoint: {path}")

        def refresh_rooms():
            client.chat_rooms_by_id = {"room-1": room}
            client.chat_rooms_list.clear()
            item = QListWidgetItem(room["name"])
            item.setData(Qt.ItemDataRole.UserRole, room["id"])
            client.chat_rooms_list.addItem(item)

        monkeypatch.setattr(client, "request_list", request_list)
        monkeypatch.setattr(client, "refresh_chat_rooms", refresh_rooms)
        monkeypatch.setattr(
            client,
            "select_chat_room",
            lambda item: selected_rooms.append(
                item.data(Qt.ItemDataRole.UserRole)
            ),
        )
        monkeypatch.setattr(
            client,
            "show_error",
            lambda title, message: (_ for _ in ()).throw(
                AssertionError(f"{title}: {message}")
            ),
        )

        client.run_manager_global_search()

        assert requests == ["/api/users/search?q=project", "/api/chats"]
        assert client._search_results_matches == [
            ("chat", "Project lab", "room-1", "", room)
        ]
        assert client.search_results_type_filter.findData("chat") >= 0
        card = client.search_results_cards_layout.itemAt(0).widget()
        assert RECORD_TYPE_COLORS["chat"] in card.styleSheet()
        assert RECORD_TYPE_COLORS["chat"] != RECORD_TYPE_COLORS["protocol"]
        assert "Public chat" in [
            label.text() for label in card.findChildren(QLabel)
        ]

        card.doubleClicked.emit()

        assert client.tabs.currentWidget() is client.chat_tab
        assert client.chat_lists_tabs.currentIndex() == 0
        assert client.chat_rooms_list.currentItem().data(
            Qt.ItemDataRole.UserRole
        ) == "room-1"
        assert selected_rooms == ["room-1"]
    finally:
        client.close()


def test_online_global_search_finds_usernames_with_at_prefix(monkeypatch):
    client = ServerClientWindow()
    try:
        client.online_global_search.setText("@chem")
        requests = []

        def request_list(path):
            requests.append(path)
            return [
                {
                    "id": "user-1",
                    "username": "chemist",
                    "role": "user",
                    "active": True,
                    "presence": "online",
                    "email": "chemist@example.test",
                    "phone_prefix": "+1",
                    "phone_number": "555-0100",
                },
            ]

        monkeypatch.setattr(client, "request_list", request_list)

        client.run_online_global_search()
        assert requests == ["/api/users/search?q=chem"]
        assert len(client._search_results_matches) == 1
        user_match = client._search_results_matches[0]
        assert user_match[0:3] == ("user", "chemist", "user-1")
        assert user_match[4]["email"] == "chemist@example.test"
        assert user_match[4]["phone_number"] == "555-0100"
        card = client.search_results_cards_layout.itemAt(0).widget()
        assert card is not None
        assert "User" in [label.text() for label in card.findChildren(QLabel)]
        assert client.tabs.currentWidget() is client.search_results_tab
    finally:
        client.close()


def test_unprefixed_search_includes_users_and_filters_results_in_grid(
    monkeypatch,
):
    client = ServerClientWindow()
    try:
        client.online_global_search.setText("test")
        monkeypatch.setattr(
            client,
            "has_permission",
            lambda kind, action: action == "read" and kind == "reagent",
        )

        def request_list(path):
            if path == "/api/users/search?q=test":
                return [{
                    "id": "test-user",
                    "username": "test_user",
                    "role": "user",
                    "active": True,
                    "presence": "away",
                }]
            if path == "/api/lab/reagent?limit=1000":
                return [{"id": 31, "name": "Test reagent"}]
            raise AssertionError(f"Unexpected endpoint: {path}")

        monkeypatch.setattr(client, "request_list", request_list)

        client.run_online_global_search()

        assert [match[0] for match in client._search_results_matches] == [
            "user",
            "reagent",
        ]
        assert [
            client.search_results_type_filter.itemData(index)
            for index in range(client.search_results_type_filter.count())
        ] == ["all", "user", "reagent"]
        assert client.search_results_cards_layout.count() == 2
        assert client.search_results_cards_layout.spacing() == 4
        assert client.search_results_cards_layout.getItemPosition(0) == (0, 0, 1, 1)
        assert client.search_results_cards_layout.getItemPosition(1) == (0, 1, 1, 1)

        user_card = client.search_results_cards_layout.itemAt(0).widget()
        assert user_card.layout().contentsMargins().left() == 8
        presence_dot = user_card.findChild(QLabel, "searchResultPresenceDot")
        assert presence_dot is not None
        assert presence_dot.accessibleName() == "Presence: Away"
        client.search_results_type_filter.setCurrentIndex(
            client.search_results_type_filter.findData("user")
        )
        assert client.search_results_cards_layout.count() == 1
        assert "test_user" in [
            label.text() for label in
            client.search_results_cards_layout.itemAt(0).widget().findChildren(QLabel)
        ]
    finally:
        client.close()


def test_global_tag_search_shows_matching_tag(monkeypatch):
    client = ServerClientWindow()
    try:
        client.manager_sidebar_search.setText("#safe")
        monkeypatch.setattr(client, "has_permission", lambda _kind, _action: True)

        def request_list(path):
            if "/reagent?" in path:
                return [{
                    "id": 3,
                    "name": "Sodium chloride",
                    "tags": ["safety", "buffer"],
                }]
            return []

        monkeypatch.setattr(client, "request_list", request_list)

        client.run_manager_global_search()
        assert client._search_results_matches[0][3] == "safety"
        labels = client.search_results_cards_layout.itemAt(0).widget().findChildren(
            QLabel
        )
        assert any("Matched tag: safety" in label.text() for label in labels)
    finally:
        client.close()


def test_chat_composer_has_two_lines_and_matching_send_buttons():
    client = ServerClientWindow()
    try:
        assert client.chat_entry.minimumHeight() >= 52
        assert isinstance(client.chat_send_button, QToolButton)
        assert isinstance(client.chat_voice_button, QToolButton)
        assert client.chat_send_button.objectName() == "circleControl"
        assert client.chat_voice_button.objectName() == "circleControl"
        assert (
            client.chat_send_button.iconSize()
            == client.chat_voice_button.iconSize()
            == QSize(20, 20)
        )
    finally:
        client.close()


def test_chat_composer_grows_with_text_and_shrinks_when_cleared():
    client = ServerClientWindow()
    try:
        assert client.chat_entry.height() == 52

        client.chat_entry.setPlainText("first\nsecond\nthird")
        APP.processEvents()
        assert client.chat_entry.height() > 52

        client.chat_entry.clear()
        APP.processEvents()
        assert client.chat_entry.height() == 52
    finally:
        client.close()


def test_global_search_results_show_four_cards_per_row():
    client = ServerClientWindow()
    try:
        matches = [
            ("reagent", f"Reagent {index}", index, "", {})
            for index in range(5)
        ]
        client.show_global_search_results(
            matches, "reagent", client.online_global_search
        )

        assert client.search_results_cards_layout.count() == 5
        assert [
            client.search_results_cards_layout.getItemPosition(index)[:2]
            for index in range(5)
        ] == [(0, 0), (0, 1), (0, 2), (0, 3), (1, 0)]
    finally:
        client.close()


def test_chat_mentions_filter_as_you_type_and_replace_the_at_token(monkeypatch):
    client = ServerClientWindow()
    try:
        client.show()
        client.activateWindow()
        client.stack.setCurrentWidget(client.workspace)
        if client.tabs.indexOf(client.chat_tab) < 0:
            client.tabs.addTab(client.chat_tab, "Chat")
        client.tabs.setCurrentWidget(client.chat_tab)
        APP.processEvents()
        client.chat_entry.setFocus()
        client.user = {"id": "self"}
        client.chat_members_data = [
            {
                "id": "alice-id",
                "username": "alice",
                "allow_mentions": True,
            },
            {
                "id": "alex-id",
                "username": "alex",
                "allow_mentions": False,
            },
        ]
        client.chat_rooms_by_id = {"room": {"is_public": False}}
        monkeypatch.setattr(client, "selected_chat_id", lambda: "room")
        client.chat_entry.setPlainText("@a")
        cursor = client.chat_entry.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        client.chat_entry.setTextCursor(cursor)
        client.update_chat_mention_suggestions()
        assert client.chat_mention_popup.isVisible()
        assert client.chat_entry.hasFocus()
        QTest.keyClicks(client.chat_entry, "l")
        assert client.chat_entry.toPlainText() == "@al"
        suggestion_names = [
            client.chat_mention_list.item(index).text()
            for index in range(client.chat_mention_list.count())
        ]
        assert any(value.startswith("@alice") for value in suggestion_names)
        assert any(value == "@all" for value in suggestion_names)
        assert not any(value.startswith("@alex") for value in suggestion_names)
        client.insert_chat_mention("alice-id")
        assert client.chat_entry.toPlainText() == "@alice "
        assert client.pending_chat_mentions == {"alice-id"}
    finally:
        client.close()


def test_chat_message_grouping_and_date_separator():
    client = ServerClientWindow()
    try:
        client.user = {"id": "alice-id", "username": "alice"}
        messages = (
            (1, "2025-01-01T10:00:00+00:00", "First"),
            (2, "2025-01-01T10:01:00+00:00", "Second"),
            (3, "2025-01-01T10:04:00+00:00", "Third"),
            (4, "2025-01-02T10:05:00+00:00", "Next day"),
        )
        for message_id, created_at, content in messages:
            client.append_chat_message(
                {
                    "id": message_id,
                    "user_id": "alice-id",
                    "username": "alice",
                    "content": content,
                    "created_at": created_at,
                    "attachments": [],
                    "references": [],
                },
                "public",
            )
        plain_text = client.chat_messages.toPlainText()
        markup = client.chat_messages.document().toHtml()
        assert plain_text.count("alice:") == 3
        assert markup.count("________________________________") == 4
        assert "First" in plain_text and "Second" in plain_text
        assert "Third" in plain_text and "Next day" in plain_text
    finally:
        client.close()


def test_record_double_click_opens_edit_when_permitted(monkeypatch):
    client = ServerClientWindow()
    opened = []
    try:
        client.theme_manager = None
        client.records.setRowCount(1)
        name = QTableWidgetItem("Salt")
        name.setData(Qt.ItemDataRole.UserRole, 8)
        name.setData(Qt.ItemDataRole.UserRole + 2, "reagent")
        client.records.setItem(0, 0, name)
        monkeypatch.setattr(
            client, "request",
            lambda method, path, payload=None: (
                opened.append((method, path)) or {"entity": {"name": "Salt"}}
            ),
        )
        monkeypatch.setattr(
            client, "has_permission",
            lambda kind, action: kind == "reagent" and action == "edit",
        )
        monkeypatch.setattr(
            client, "open_record_editor",
            lambda kind, entity_id, record: opened.append(
                (kind, entity_id, record["entity"]["name"])
            ),
        )

        assert client.archive_record_button.text() == "Archive"
        assert client.trash_record_button.text() == "Move to Trash"
        client.show_record(0, 0)
        assert opened == [
            ("GET", "/api/lab/reagent/8"),
            ("reagent", 8, "Salt"),
        ]
    finally:
        client.close()


def test_new_chat_rule_set_defaults_to_send_permission():
    dialog = ChatPermissionTemplateEditorDialog(None, None)
    try:
        assert isinstance(dialog.permission_grid, QTableWidget)
        assert [
            dialog.permission_grid.item(row, 0).text()
            for row in range(dialog.permission_grid.rowCount())
        ] == [
            "Send messages",
            "Attach files",
            "Send voice messages",
            "Invite members",
            "Manage members",
            "Post record links",
        ]
        assert dialog.can_send.isChecked()
        assert dialog.permissions()["can_send"] is True
        dialog.can_send.setChecked(False)
        assert not dialog.can_attach_files.isChecked()
        assert not dialog.can_send_voice_messages.isChecked()
        dialog.can_send_voice_messages.setChecked(True)
        assert dialog.can_send.isChecked()
    finally:
        dialog.close()


def test_manager_compounds_view_combines_readable_reagents_and_mixtures(monkeypatch):
    client = ServerClientWindow()
    calls = []
    try:
        client.user = {
            "role": "user",
            "permissions": default_user_permissions(),
        }
        client.token = "session"
        client.entity_type.addItem("Compounds", "compound")
        client.entity_type.setCurrentIndex(
            client.entity_type.findData("compound")
        )

        def request_list(path):
            calls.append(path)
            if path == "/api/lab/reagent":
                return [{"id": 11, "name": "Salt", "formula": "NaCl"}]
            if path == "/api/lab/mixture":
                return [{"id": 22, "name": "Buffer"}]
            raise AssertionError(f"Unexpected endpoint: {path}")

        monkeypatch.setattr(client, "request_list", request_list)
        client.refresh_records()

        assert calls == ["/api/lab/reagent", "/api/lab/mixture"]
        assert client.records.rowCount() == 2
        assert client.records.item(0, 0).data(Qt.ItemDataRole.UserRole + 2) == "mixture"
        assert client.records.item(1, 0).data(Qt.ItemDataRole.UserRole + 2) == "reagent"

        calls.clear()
        client.mixture_filter_button.setChecked(False)
        assert calls == ["/api/lab/reagent"]
        assert client.records.rowCount() == 1

        calls.clear()
        client.reagent_filter_button.setChecked(False)
        assert calls == ["/api/lab/reagent", "/api/lab/mixture"]
        assert client.records.rowCount() == 2

        opened = []
        monkeypatch.setattr(
            client,
            "open_record_editor",
            lambda kind, entity_id, record: opened.append(kind),
        )
        client.reagent_filter_button.setChecked(True)
        client.mixture_filter_button.setChecked(False)
        client.create_record()
        assert opened == ["reagent"]
        client.entity_type.setCurrentIndex(
            client.entity_type.findData("compound")
        )
        client.create_mixture_button.click()
        assert opened == ["reagent", "mixture"]
        assert client.create_record_button.isHidden()
        assert not client.create_reagent_button.isHidden()
        assert not client.create_mixture_button.isHidden()
        for button in client.online_nav_buttons.values():
            assert button.iconSize().width() >= 32
            assert "text-align: left" in button.styleSheet()
    finally:
        client.token = ""
        client.close()


def test_manager_activity_type_filter_shares_search_toolbar_without_a_label():
    client = ServerClientWindow()
    try:
        assert client.tracking_filters.indexOf(client.tracking_search) == 0
        assert client.tracking_filters.indexOf(client.tracking_category) == 1
        assert client.tracking_filters.count() == 3
        assert client.tracking_category.currentData() == "all"
    finally:
        client.close()


def test_manager_settings_are_tabbed_and_backup_is_under_settings():
    client = ServerClientWindow()
    try:
        client.user = {"role": "manager", "manager_id": None}
        client.tabs.addTab(client.settings_tab, "Settings")
        client.tabs.addTab(client.statistics_tab, "Statistics")
        client.configure_manager_sidebar()
        client.configure_manager_settings()
        client.has_admin_action = lambda action, permission: (
            action == "manage_settings" and permission == "read"
        )
        client.configure_manager_sidebar()
        assert not client.manager_server_config_button.isHidden()
        sidebar_layout = client.manager_sidebar.layout()
        assert sidebar_layout.indexOf(
            client.manager_server_config_button
        ) < sidebar_layout.indexOf(client.manager_sidebar_settings_button)
        client.has_admin_action = lambda *_args: False
        client.configure_manager_sidebar()
        assert client.manager_server_config_button.isHidden()
        client.has_admin_action = lambda action, permission: (
            action == "manage_settings" and permission == "read"
        )
        client.configure_manager_sidebar()
        assert any(
            button.text() == "Move to Trash"
            for button in client.archived_tab.findChildren(QPushButton)
        )
        assert [
            client.manager_settings_tabs.tabText(index)
            for index in range(client.manager_settings_tabs.count())
        ] == [
            "UI", "Sound", "Shortcuts", "Chat", "Sticker packs",
            "Notifications",
        ]
        assert client.manager_settings_save_button.text() == "Save"
        assert client.manager_notification_sound.itemData(0) == "none"
        assert client.manager_master_volume.value() == 100
        assert client.manager_video_volume.value() == 70
        assert isinstance(client.manager_notification_volume, QSlider)
        assert client.manager_mute_all.isCheckable()
        notification_sound = client.manager_notifications_page.findChild(
            QComboBox, "managerNotificationChatMessagesSound"
        )
        notification_volume = client.manager_notifications_page.findChild(
            QSlider, "managerNotificationChatMessagesVolume"
        )
        notification_test = client.manager_notifications_page.findChild(
            QPushButton, "managerTestChatMessagesSound"
        )
        assert notification_sound is None
        assert notification_volume is None
        assert notification_test is None
        assert not client.manager_notifications_page.findChildren(QSlider)
        assert not client.manager_notifications_page.findChildren(QComboBox)
        sound_tab = next(
            client.manager_settings_tabs.widget(index)
            for index in range(client.manager_settings_tabs.count())
            if client.manager_settings_tabs.tabText(index) == "Sound"
        )
        sound_control = sound_tab.findChild(
            QComboBox, "managerSoundNotificationChatMessagesSound"
        )
        sound_test = sound_tab.findChild(
            QPushButton, "managerSoundTestChatMessagesSound"
        )
        assert sound_control is not None
        assert sound_test is not None
        sound_control.setCurrentIndex(sound_control.findData("hint"))
        assert client.manager_notification_sound.currentData() == "hint"
        sound_calls = []
        client.play_notification_sound = (
            lambda name, volume, **kwargs:
                sound_calls.append((name, volume, kwargs))
        )
        sound_test.click()
        assert sound_calls == [(
            client.manager_notification_sound.currentData(),
            client.manager_notification_volume.value(),
            {"notification_type": "chat_messages", "force": True},
        )]
        manager_setting_buttons = client.settings_tab.findChildren(QPushButton)
        assert any(button.text() == "Close" for button in manager_setting_buttons)
        assert any(button.text() == "Save" for button in manager_setting_buttons)
        saves = []

        def save_manager_preferences():
            saves.append(True)
            client.manager_settings_status.setText("Settings saved.")

        client.save_manager_client_settings = save_manager_preferences
        client.manager_settings_tabs.setCurrentIndex(
            client.manager_settings_tabs.indexOf(
                next(
                    client.manager_settings_tabs.widget(index)
                    for index in range(client.manager_settings_tabs.count())
                    if client.manager_settings_tabs.tabText(index) == "Sound"
                )
            )
        )
        client.save_current_manager_settings()
        assert saves == [True]
        assert client.tabs.currentWidget() is client.data_tab
        client.tabs.setCurrentWidget(client.settings_tab)
        next(
            button for button in manager_setting_buttons
            if button.text() == "Close"
        ).click()
        assert client.tabs.currentWidget() is client.data_tab
        assert client.manager_sidebar_navigation_scroll.widget() is not None
        assert all(
            not client.manager_sidebar_navigation_scroll.widget().isAncestorOf(control)
            for control in client.manager_sidebar_controls
        )
        assert not hasattr(client, "backup_tab")
    finally:
        client.close()


def test_manager_record_columns_are_saved_per_record_type(tmp_path):
    client = ServerClientWindow()
    try:
        settings_path = tmp_path / "table-columns.json"
        client.client_settings = ClientSettings(settings_path)
        client.apply_record_table_preferences("compound")
        for key in ("name", "alternative_names", "physical_state", "description", "tags"):
            assert not client.records.isColumnHidden(
                client.record_column_keys.index(key)
            )
        for kind in ("reagent", "mixture"):
            client.apply_record_table_preferences(kind)
            assert client._active_record_table_type == kind
        client.apply_record_table_preferences("protocol")
        for key in (
            "name", "description", "equipment", "requires_booking",
            "estimated_duration", "author", "tags",
        ):
            assert not client.records.isColumnHidden(
                client.record_column_keys.index(key)
            )
        equipment_column = client.record_column_keys.index("equipment")
        quantity_column = client.record_column_keys.index("quantity")
        content_column = client.record_column_keys.index("content")
        assert client.record_search_table.column_actions[
            equipment_column
        ].isVisible()
        assert not client.record_search_table.column_actions[
            quantity_column
        ].isVisible()
        assert not client.record_search_table.column_actions[
            content_column
        ].isVisible()
        client.apply_record_table_preferences("inventory")
        for key in ("name", "category", "quantity", "unit", "storage_location"):
            assert not client.records.isColumnHidden(
                client.record_column_keys.index(key)
            )
        assert not client.record_search_table.column_actions[
            equipment_column
        ].isVisible()
        assert client.record_search_table.column_actions[
            quantity_column
        ].isVisible()
        client.client_settings.set("record_table_columns", {
            "inventory": {
                "visible": ["name", "quantity", "date_received"],
                "widths": {"name": 240, "quantity": 180, "date_received": 220},
            },
        })
        client.apply_record_table_preferences("inventory")
        client.records.horizontalHeader().resizeSection(
            client.record_column_keys.index("quantity"), 300
        )
        assert "date_received" in client.client_settings.get(
            "record_table_columns"
        )["inventory"]["visible"]
        client.apply_record_table_preferences("journal")
        for key in ("entry_type", "title", "content"):
            assert not client.records.isColumnHidden(
                client.record_column_keys.index(key)
            )
        assert not client.record_search_table.column_actions[
            equipment_column
        ].isVisible()
        assert not client.record_search_table.column_actions[
            quantity_column
        ].isVisible()
        assert client.record_search_table.column_actions[
            content_column
        ].isVisible()
        assert not client.record_search_table.column_group_actions[
            "Inventory"
        ].isVisible()
        client.client_settings.set("record_table_columns", {
            "compound": {
                "visible": ["name", "physical_state"],
                "widths": {"name": 240, "physical_state": 220},
            },
            "protocol": {
                "visible": ["name", "equipment"],
                "widths": {"name": 600, "equipment": 280},
            },
        })

        client.apply_record_table_preferences("compound")
        form_column = client.record_column_keys.index("physical_state")
        equipment_column = client.record_column_keys.index("equipment")
        assert not client.records.isColumnHidden(form_column)
        assert client.records.isColumnHidden(equipment_column)
        assert client.records.columnWidth(
            client.record_column_keys.index("name")
        ) == 240

        client.apply_record_table_preferences("protocol")
        assert client.records.isColumnHidden(form_column)
        assert not client.records.isColumnHidden(equipment_column)
        client.records.horizontalHeader().resizeSection(equipment_column, 320)
        saved = client.client_settings.get("record_table_columns")
        assert saved["protocol"]["widths"]["equipment"] >= 320
        assert saved["compound"]["visible"] == ["name", "physical_state"]
        reloaded = ClientSettings(settings_path)
        assert reloaded.get("record_table_columns") == saved
    finally:
        client.close()


def test_record_type_switch_resets_horizontal_scroll_and_available_columns():
    client = ServerClientWindow()
    try:
        client.records.resize(360, 240)
        client.apply_record_table_preferences("compound")
        client.record_search_table._adjusting_column_widths = True
        for index, key in enumerate(client.record_column_keys):
            if key in client.record_column_keys_by_type["compound"]:
                client.records.setColumnWidth(index, 400)
        client.record_search_table._adjusting_column_widths = False
        APP.processEvents()
        scrollbar = client.records.horizontalScrollBar()
        assert scrollbar.maximum() > 0
        scrollbar.setValue(scrollbar.maximum())
        assert scrollbar.value() > 0

        client.apply_record_table_preferences("journal")
        APP.processEvents()

        assert scrollbar.value() == 0
        visible_headers = {
            client.records.horizontalHeaderItem(index).text()
            for index in range(client.records.columnCount())
            if not client.records.isColumnHidden(index)
        }
        assert visible_headers <= {
            client.records.horizontalHeaderItem(index).text()
            for index, key in enumerate(client.record_column_keys)
            if key in client.record_column_keys_by_type["journal"]
        }
    finally:
        client.close()


def test_offline_record_type_switch_limits_column_menu_to_journal_fields(
    tmp_path,
):
    database = Database(tmp_path / "offline-record-columns.sqlite3")
    themes = ThemeManager(
        APP, settings_path=tmp_path / "offline-record-columns-theme.json"
    )
    window = OfflineClientWindow(database, themes)
    try:
        journal_index = window.entity_type.findData("journal")
        assert journal_index >= 0
        window.entity_type.setCurrentIndex(journal_index)

        assert window._active_record_table_type == "journal"
        for key in ("entry_type", "title", "content", "tags"):
            index = window.record_column_keys.index(key)
            assert window.record_search_table.column_actions[index].isVisible()
        for key in ("equipment", "quantity"):
            index = window.record_column_keys.index(key)
            assert not window.record_search_table.column_actions[
                index
            ].isVisible()
    finally:
        window.close()
        database.close()


def test_chat_item_mentions_insert_at_cursor_and_auto_accept_is_in_settings(
    monkeypatch, tmp_path
):
    old_date_format = APP.property("labmanager_date_format")
    old_time_format = APP.property("labmanager_time_format")
    client = ServerClientWindow()
    try:
        client.user = {"permissions": default_user_permissions(), "role": "user"}
        client.chat_member_can_link_now = True
        monkeypatch.setattr(
            client,
            "has_permission",
            lambda kind, action: (
                kind in {"chat", "reagent"} and action in {"read", "link"}
            ),
        )
        client.chat_entry.setPlainText("Check this item please.")
        cursor = client.chat_entry.textCursor()
        cursor.setPosition(11)
        client.chat_entry.setTextCursor(cursor)
        monkeypatch.setattr(
            client,
            "request_list",
            lambda path: (
                [{"id": 7, "name": "Sodium chloride"}]
                if path == "/api/lab/reagent" else []
            ),
        )
        client.choose_chat_reference()
        client.chat_reference_search.setText("#7")
        client.chat_reference_list.setCurrentRow(0)
        client.chat_reference_insert.click()
        content, references = client.extract_chat_composer_message()
        assert content == "Check this Sodium chloride item please."
        assert references == [{
            "start": 11,
            "end": 26,
            "entity_type": "reagent",
            "entity_id": 7,
        }]
        assert not hasattr(client, "auto_accept_chat_invites")

        client.client_settings = ClientSettings(tmp_path / "settings.json")
        client.theme_manager = None
        preference_controls = []
        dialog_state = {}

        def save_preferences():
            dialog = APP.activeModalWidget()
            dialog_state["dialog"] = dialog
            preference_controls.extend(
                dialog.findChildren(QCheckBox, "autoAcceptChatInvites")
            )
            time_format = dialog.findChild(QComboBox, "timeFormat")
            assert time_format is not None
            time_format.setCurrentIndex(
                (time_format.currentIndex() + 1) % time_format.count()
            )
            dialog.findChild(QCheckBox, "desktopNotifications").setChecked(False)
            for controls in (
                client.user_notification_controls,
                client.user_sound_notification_controls,
            ):
                for event_controls in controls.values():
                    assert event_controls["enabled"].isChecked()
                    assert not event_controls["enabled"].isEnabled()
            invite_enabled = dialog.findChild(
                QCheckBox, "userNotificationChatInvites"
            )
            invite_volume = dialog.findChild(
                QSlider, "userSoundNotificationChatInvitesVolume"
            )
            invite_sound = dialog.findChild(
                QComboBox, "userSoundNotificationChatInvitesSound"
            )
            sound_invite_enabled = dialog.findChild(
                QCheckBox, "userSoundNotificationChatInvites"
            )
            assert (
                invite_enabled is not None
                and invite_volume is not None
                and invite_sound is not None
                and sound_invite_enabled is not None
            )
            invite_enabled.setChecked(False)
            assert not sound_invite_enabled.isChecked()
            invite_volume.setValue(37)
            invite_sound.setCurrentIndex(invite_sound.findData("message_pop"))
            sound_duplicate = dialog.findChild(
                QComboBox,
                "userSoundNotificationChatMessagesSound",
            )
            notifications_sound = dialog.findChild(
                QComboBox,
                "userNotificationChatMessagesSound",
            )
            sound_volume_duplicate = dialog.findChild(
                QSlider,
                "userSoundNotificationChatMessagesVolume",
            )
            notifications_volume = dialog.findChild(
                QSlider,
                "userNotificationChatMessagesVolume",
            )
            assert (
                sound_duplicate is not None
                and notifications_sound is None
                and sound_volume_duplicate is not None
                and notifications_volume is None
            )
            assert not sound_volume_duplicate.isHidden()
            sound_duplicate.setCurrentIndex(
                sound_duplicate.findData("hint")
            )
            sound_volume_duplicate.setValue(42)
            auto_files = dialog.findChild(
                QCheckBox, "chat_auto_download_files"
            )
            show_thumbnails = dialog.findChild(
                QCheckBox, "chat_show_media_thumbnails"
            )
            link_previews = dialog.findChild(
                QCheckBox, "chat_link_previews"
            )
            voice_messages = dialog.findChild(
                QCheckBox, "chat_voice_messages_enabled"
            )
            assert (
                auto_files is not None
                and show_thumbnails is not None
                and link_previews is not None
                and voice_messages is not None
            )
            auto_files.setChecked(True)
            show_thumbnails.setChecked(False)
            link_previews.setChecked(False)
            voice_messages.setChecked(False)
            dialog.findChild(QPushButton, "primary").click()

        QTimer.singleShot(0, save_preferences)
        client.open_client_preferences()
        assert dialog_state["dialog"].result() == QDialog.DialogCode.Accepted
        assert len(preference_controls) == 1
        assert client.client_settings.get("time_format") != "%H:%M"
        assert client.client_settings.get("desktop_notifications") is False
        assert client.client_settings.get("chat_auto_download_files") is True
        assert client.client_settings.get("chat_show_media_thumbnails") is False
        assert client.client_settings.get("chat_link_previews") is False
        assert client.client_settings.get("chat_voice_messages_enabled") is False
        assert client.client_settings.get("notification_preferences")[
            "chat_invites"
        ] == {"enabled": False, "volume": 37, "sound": "message_pop"}
    finally:
        client.close()
        APP.setProperty("labmanager_date_format", old_date_format)
        APP.setProperty("labmanager_time_format", old_time_format)


def test_client_preferences_are_tabbed_and_close_discards_theme_preview(tmp_path):
    client = ServerClientWindow()
    try:
        client.client_settings = ClientSettings(tmp_path / "settings.json")
        client.theme_manager = None
        dialog_state = {}

        def discard_preview():
            dialog = APP.activeModalWidget()
            tabs = dialog.findChild(QTabWidget)
            dialog_state["tabs"] = [
                tabs.tabText(index) for index in range(tabs.count())
            ]
            theme = dialog.findChild(QComboBox, "themeSelection")
            assert theme is not None
            theme.setCurrentText("Dark")
            assert client.theme_manager.theme_name == "Dark"
            next(
                button for button in dialog.findChildren(QPushButton)
                if button.text() == "Close"
            ).click()

        QTimer.singleShot(0, discard_preview)
        client.open_client_preferences()

        assert dialog_state["tabs"] == [
            "UI", "Sound", "Shortcuts", "Chat", "Sticker packs",
                "Notifications",
        ]
        assert client.theme_manager.theme_name == "Light"
        assert client.client_settings.get("theme") is None
    finally:
        client.close()


def test_chat_history_displays_attached_images_without_duplicate_label(monkeypatch):
    client = ServerClientWindow()
    image = QImage(400, 300, QImage.Format.Format_ARGB32)
    image.fill(QColor("red"))
    image_data = QByteArray()
    buffer = QBuffer(image_data)
    assert buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buffer, "PNG")
    buffer.close()
    monkeypatch.setattr(client, "request_bytes", lambda _path: bytes(image_data))
    try:
        client.append_chat_message(
            {
                "id": 5,
                "username": "alice",
                "created_at": "2026-12-23T12:00:00+00:00",
                "content": "Here is an image. [Image: sample.png]",
                "attachments": [{
                    "id": 9,
                    "file_name": "sample.png",
                    "mime_type": "image/png",
                }],
            },
            "room-1",
        )
        assert "[Image: sample.png]" not in client.chat_messages.toPlainText()
        assert "sample.png" not in client.chat_messages.toPlainText()
        assert "chat-attachment://room-1/9" in client.chat_messages.toHtml()
        displayed_image = client.chat_messages.document().resource(
            QTextDocument.ResourceType.ImageResource,
            QUrl("chat-attachment://room-1/9"),
        )
        assert displayed_image.size() == QSize(160, 120)
    finally:
        client.close()


def test_large_chat_attachment_download_card_shows_progress_and_saves_file(
    tmp_path, monkeypatch
):
    client = ServerClientWindow()
    payload = b"attachment-data" * (
        CHAT_INLINE_ATTACHMENT_MAX_BYTES // 15 + 1
    )
    payload = payload[:CHAT_INLINE_ATTACHMENT_MAX_BYTES + 1]

    class FakeResponse:
        headers = {"Content-Length": str(len(payload))}

        def __init__(self):
            self.offset = 0

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self, size):
            chunk = payload[self.offset:self.offset + size]
            self.offset += len(chunk)
            return chunk

    requests = []
    monkeypatch.setattr(
        QStandardPaths, "writableLocation", lambda _location: str(tmp_path)
    )
    monkeypatch.setattr(
        client_module.urllib.request,
        "urlopen",
        lambda request, timeout: (
            requests.append((request, timeout)) or FakeResponse()
        ),
    )
    monkeypatch.setattr(client, "save_download_history", lambda: None)
    monkeypatch.setattr(
        client,
        "request_bytes",
        lambda _path: (_ for _ in ()).throw(
            AssertionError("large attachments should not load inline")
        ),
    )
    try:
        client.client_settings.set("chat_auto_download_files", False)
        client.client_settings.set("chat_auto_download_images", False)
        client.client_settings.set("chat_auto_download_videos", False)
        client.token = "session-token"
        client.base_url = "https://lab.example"
        client.append_chat_message(
            {
                "id": 80,
                "username": "alice",
                "created_at": "2026-12-23T12:00:00+00:00",
                "content": "Large file",
                "attachments": [{
                    "id": 91,
                    "file_name": "large.bin",
                    "mime_type": "application/octet-stream",
                    "size_bytes": len(payload),
                }],
            },
            "room-1",
        )

        key = ("room-1", 91)
        card = client.chat_attachment_download_cards[key]
        assert card.action_button.text() == "Download"
        assert card.status_label.text() == "1.0 MB"
        assert card.progress_bar.isHidden()
        card.begin_download()
        card.update_progress(512 * 1024, len(payload))
        assert card.progress_bar.value() == 50
        assert "50%" in card.status_label.text()
        assert "512.0 KB of 1.0 MB" in card.status_label.text()
        card.mark_failed("temporary network error")
        assert card.action_button.text() == "Retry download"

        card.action_button.click()
        worker = client.chat_attachment_download_workers[key]
        assert worker.wait(5000)
        APP.processEvents()

        target = client.chat_attachment_download_path(
            "room-1", 91, "large.bin"
        )
        assert target.read_bytes() == payload
        assert card.progress_bar.value() == 100
        assert card.action_button.text() == "Open"
        assert card.status_label.text().startswith("Downloaded")
        assert len(requests) == 1
        request, timeout = requests[0]
        assert request.full_url == (
            "https://lab.example/api/chats/room-1/files/91"
        )
        assert request.get_header("Authorization") == "Bearer session-token"
        assert timeout == 5
    finally:
        client.token = ""
        client.close()


def test_downloaded_large_image_card_shows_image_inline(tmp_path):
    client = ServerClientWindow()
    image = QImage(320, 180, QImage.Format.Format_ARGB32)
    image.fill(QColor("blue"))
    path = tmp_path / "large.png"
    assert image.save(str(path), "PNG")
    try:
        client.append_chat_message(
            {
                "id": 81,
                "username": "alice",
                "created_at": "2026-12-23T12:00:00+00:00",
                "content": "Large image",
                "attachments": [{
                    "id": 92,
                    "file_name": "large.png",
                    "mime_type": "image/png",
                    "size_bytes": CHAT_INLINE_ATTACHMENT_MAX_BYTES + 1,
                }],
            },
            "room-1",
        )
        card = client.chat_attachment_download_cards[("room-1", 92)]
        card.mark_downloaded(path)
        slot = next(
            slot for slot in client.chat_messages._audio_cards
            if slot["card"] is card
        )
        assert card.preview.pixmap() is not None
        assert not card.preview.pixmap().isNull()
        assert card.action_button.text() == "Open"
        assert slot["height"] > 104
    finally:
        client.close()


def test_chat_media_auto_download_saves_each_enabled_attachment(
    tmp_path, monkeypatch
):
    client = ServerClientWindow()
    image = QImage(4, 4, QImage.Format.Format_ARGB32)
    image.fill(QColor("blue"))
    image_data = QByteArray()
    buffer = QBuffer(image_data)
    assert buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buffer, "PNG")
    buffer.close()
    requests = []
    try:
        for key in (
            "chat_auto_download_files",
            "chat_auto_download_images",
            "chat_auto_download_videos",
        ):
            client.client_settings.set(key, True)
        monkeypatch.setattr(
            QStandardPaths, "writableLocation", lambda _location: str(tmp_path)
        )
        monkeypatch.setattr(
            client,
            "request_bytes",
            lambda path: requests.append(path) or bytes(image_data),
        )
        monkeypatch.setattr(client, "save_download_history", lambda: None)
        client.append_chat_message(
            {
                "id": 6,
                "username": "alice",
                "created_at": "2026-12-23T12:00:00+00:00",
                "content": "Attachments",
                "attachments": [
                    {"id": 10, "file_name": "sample.png", "mime_type": "image/png"},
                    {"id": 11, "file_name": "sample.mp4", "mime_type": "video/mp4"},
                    {"id": 12, "file_name": "sample.txt", "mime_type": "text/plain"},
                ],
            },
            "room-1",
        )

        assert len(requests) == 3
        assert all(
            (tmp_path / "LabManager" / "Chat" / "room-1" / f"{index}_{name}").exists()
            for index, name in (
                (10, "sample.png"),
                (11, "sample.mp4"),
                (12, "sample.txt"),
            )
        )
        message_text = client.chat_messages.toPlainText()
        assert "sample.png" not in message_text
        assert "sample.mp4" not in message_text
    finally:
        client.close()


def test_stickers_render_without_auto_saving_to_downloads(
    tmp_path, monkeypatch
):
    client = ServerClientWindow()
    client.client_settings = ClientSettings(tmp_path / "settings.json")
    client.client_settings.set("chat_auto_download_images", True)
    image = QImage(8, 8, QImage.Format.Format_ARGB32)
    image.fill(QColor("yellow"))
    image_buffer = QBuffer()
    assert image_buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(image_buffer, "PNG")
    image_data = bytes(image_buffer.data())
    requests = []
    saved_files = []
    monkeypatch.setattr(
        QStandardPaths, "writableLocation", lambda _location: str(tmp_path)
    )
    monkeypatch.setattr(
        client,
        "request_bytes",
        lambda path: requests.append(path) or image_data,
    )
    monkeypatch.setattr(
        client,
        "save_chat_attachment_data",
        lambda *args: saved_files.append(args),
    )
    try:
        client.append_chat_message(
            {
                "id": 7,
                "username": "alice",
                "created_at": "2026-12-23T12:00:00+00:00",
                "content": "",
                "sticker_pack": "sample_pack",
                "sticker_emoji": "🙂",
                "attachments": [{
                    "id": 15,
                    "file_name": "sticker.png",
                    "mime_type": "image/png",
                    "attachment_kind": "sticker",
                    "size_bytes": CHAT_INLINE_ATTACHMENT_MAX_BYTES + 1,
                }],
            },
            "room-1",
        )

        target = client.chat_attachment_download_path(
            "room-1", 15, "sticker.png"
        )
        assert requests == ["/api/chats/room-1/files/15"]
        assert not target.exists()
        assert saved_files == []
        assert ("room-1", 15) not in client.chat_attachment_download_cards
        assert client.chat_messages.attachment_links[
            "chat-attachment://room-1/15"
        ] == "labmanager://sticker/sample_pack"
    finally:
        client.close()


def test_chat_attachment_link_opens_with_safe_download_path(
    tmp_path, monkeypatch
):
    client = ServerClientWindow()
    opened = []
    requests = []
    saved_history = []
    try:
        monkeypatch.setattr(
            QStandardPaths, "writableLocation", lambda _location: str(tmp_path)
        )
        monkeypatch.setattr(
            QDesktopServices,
            "openUrl",
            lambda url: opened.append(url.toLocalFile()) or True,
        )
        monkeypatch.setattr(
            client,
            "request_bytes",
            lambda path: requests.append(path) or b"attachment-content",
        )
        monkeypatch.setattr(
            client, "save_download_history", lambda: saved_history.append(True)
        )
        client.open_chat_reference_link(
            "labmanager://chatfile/room-1/9?name=..%2Fsecret.txt"
        )

        expected_path = (
            tmp_path / "LabManager" / "Chat" / "room-1" / "9_secret.txt"
        )
        assert requests == ["/api/chats/room-1/files/9"]
        assert expected_path.read_bytes() == b"attachment-content"
        assert [Path(path) for path in opened] == [expected_path]
        assert saved_history == [True]
    finally:
        client.close()


def test_chat_attachment_context_menu_saves_to_selected_path(
    tmp_path, monkeypatch
):
    client = ServerClientWindow()
    requests = []
    try:
        target = tmp_path / "saved.txt"
        monkeypatch.setattr(
            QFileDialog,
            "getSaveFileName",
            lambda *_args: (str(target), ""),
        )
        monkeypatch.setattr(
            client,
            "request_bytes",
            lambda path: requests.append(path) or b"saved attachment",
        )
        monkeypatch.setattr(client, "save_download_history", lambda: None)
        client.save_chat_attachment_as(
            "labmanager://chatfile/room-1/9?name=notes.txt"
        )

        assert requests == ["/api/chats/room-1/files/9"]
        assert target.read_bytes() == b"saved attachment"
        assert client.recent_downloads[0]["path"] == str(target.resolve())
    finally:
        client.close()


def test_chat_click_on_inline_image_resolves_attachment_link():
    browser = ChatMessageBrowser()
    browser.resize(240, 160)
    resource_url = QUrl("chat-attachment://room-1/9")
    image = QImage(64, 48, QImage.Format.Format_ARGB32)
    image.fill(QColor("blue"))
    browser.document().addResource(
        QTextDocument.ResourceType.ImageResource, resource_url, image
    )
    attachment_link = (
        "labmanager://chatfile/room-1/9?name=sample.png"
    )
    cursor = QTextCursor(browser.document())
    cursor.insertHtml(
        f'<a href="{attachment_link}">'
        '<img src="chat-attachment://room-1/9" width="64" height="48"></a>'
    )
    browser.attachment_links[resource_url.toString()] = attachment_link
    opened = []
    browser.setOpenLinks(False)
    browser.anchorClicked.connect(lambda url: opened.append(url.toString()))
    browser.show()
    APP.processEvents()

    QTest.mouseClick(
        browser.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QPoint(10, 10),
    )

    assert opened == [attachment_link]
    browser.close()


def test_chat_attachment_links_dispatch_gif_and_video_playback(monkeypatch):
    client = ServerClientWindow()
    opened = []
    try:
        monkeypatch.setattr(
            client,
            "play_chat_gif",
            lambda room, attachment, name:
                opened.append(("gif", room, attachment, name)),
        )
        monkeypatch.setattr(
            client,
            "play_chat_video",
            lambda room, attachment, name:
                opened.append(("video", room, attachment, name)),
        )
        client.chat_attachment_mime_types[("room-1", 8)] = "image/gif"
        client.chat_attachment_mime_types[("room-1", 9)] = "video/mp4"

        client.open_chat_reference_link(
            "labmanager://chatfile/room-1/8?name=loop.gif"
        )
        client.open_chat_reference_link(
            "labmanager://chatfile/room-1/9?name=clip.mp4"
        )

        assert opened == [
            ("gif", "room-1", 8, "loop.gif"),
            ("video", "room-1", 9, "clip.mp4"),
        ]
    finally:
        client.close()


def test_chat_messages_linkify_urls_and_ctrl_click_opens_them():
    client = ServerClientWindow()
    try:
        client.append_chat_message(
            {
                "id": 1,
                "username": "alice",
                "created_at": "2026-12-23T12:00:00+00:00",
                "content": "Read https://example.org/docs?a=1&b=2.",
            },
            "room-1",
        )
        rendered = client.chat_messages.toHtml()
        assert 'href="https://example.org/docs?a=1&amp;b=2"' in rendered
        assert "https://example.org/docs?a=1&amp;b=2" in rendered

        browser = ChatMessageBrowser()
        browser.resize(320, 100)
        browser.setOpenLinks(False)
        browser.setHtml(
            '<a href="https://example.org/docs">example link</a>'
        )
        opened = []
        browser.externalLinkRequested.connect(opened.append)
        browser.show()
        APP.processEvents()
        QTest.mouseClick(
            browser.viewport(),
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.ControlModifier,
            QPoint(10, 10),
        )
        assert opened == ["https://example.org/docs"]
        browser.close()
    finally:
        client.close()


def test_chat_external_link_context_menu_copies_or_opens(monkeypatch):
    client = ServerClientWindow()
    link = "https://example.org/docs?a=1&b=2"
    menus = []
    opened = []
    try:
        client.chat_messages.anchorAt = lambda _position: link

        def choose_action(action_index):
            menu = QApplication.activePopupWidget()
            assert isinstance(menu, QMenu)
            menus.append(menu)
            menu.actions()[action_index].trigger()
            menu.close()

        monkeypatch.setattr(
            QDesktopServices,
            "openUrl",
            lambda url: opened.append(url.toString()) or True,
        )

        QTimer.singleShot(0, lambda: choose_action(0))
        client.show_chat_message_context_menu(QPoint(1, 1))
        assert QApplication.clipboard().text() == link
        QTimer.singleShot(0, lambda: choose_action(1))
        client.show_chat_message_context_menu(QPoint(1, 1))

        assert [action.text() for action in menus[0].actions()] == [
            "Copy link",
            "Open link",
        ]
        assert opened == [link]
    finally:
        client.close()


def test_chat_embed_targets_and_link_preview_toggle(monkeypatch):
    assert chat_embed_target(
        "https://youtu.be/dQw4w9WgXcQ?t=10"
    ) == ("youtube", "dQw4w9WgXcQ")
    assert chat_embed_target(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    ) == ("youtube", "dQw4w9WgXcQ")
    assert chat_embed_target(
        "https://x.com/example/status/123456789"
    ) == ("x", "https://x.com/example/status/123456789")
    assert chat_embed_target("https://youtube.com.evil.example/video") is None

    client = ServerClientWindow()
    opened = []
    try:
        client.client_settings.set("chat_link_previews", True)
        client.append_chat_message(
            {
                "id": 1,
                "username": "alice",
                "created_at": "2026-12-23T12:00:00+00:00",
                "content": "Video: https://youtu.be/dQw4w9WgXcQ",
            },
            "room-1",
        )
        rendered_chat = client.chat_messages.toHtml()
        assert "https://youtu.be/dQw4w9WgXcQ" in rendered_chat
        assert "Open embedded YouTube video" not in rendered_chat
        assert len(client.chat_messages.inline_embed_slots) == 1
        assert (
            client.chat_messages.inline_embed_slots[0]["provider"]
            == "youtube"
        )
        client.client_settings.set("chat_link_previews", False)
        client.append_chat_message(
            {
                "id": 2,
                "username": "alice",
                "created_at": "2026-12-23T12:01:00+00:00",
                "content": "No preview: https://youtu.be/dQw4w9WgXcQ",
            },
            "room-1",
        )
        assert "Open embedded YouTube video" not in client.chat_messages.toHtml()
        assert len(client.chat_messages.inline_embed_slots) == 1
        youtube_html, youtube_base = (
            client.chat_messages._inline_embed_document(
                "youtube", "dQw4w9WgXcQ"
            )
        )
        assert "<iframe" in youtube_html
        assert youtube_base.toString() == "https://www.youtube-nocookie.com/"
        assert "border-left:3px solid #3390ec" in youtube_html
        assert "background:transparent" in youtube_html
        assert "preview-title" in youtube_html
        assert "onYouTubeIframeAPIReady" in youtube_html
        assert "autoplay=0&amp;mute=0" in youtube_html
        assert "allow='accelerometer; autoplay;" not in youtube_html
        assert "playVideo()" not in youtube_html
        assert "setPreviewVisible" in youtube_html
        assert (
            ChatMessageBrowser._youtube_page_description(
                '<meta property="og:description" '
                'content="A short &quot;video&quot; description.">'
            )
            == 'A short "video" description.'
        )
        x_html, _x_base = client.chat_messages._inline_embed_document(
            "x", "https://x.com/example/status/123456789"
        )
        assert "twitter-tweet" in x_html
        assert "<div class='site'>X (formerly Twitter)</div>" in x_html
        assert "border-left:3px solid #3390ec" in x_html
        assert "background:transparent" in x_html
        assert "data-theme='light'" in x_html
        dark_x_html, _dark_x_base = (
            client.chat_messages._inline_embed_document(
                "x",
                "https://x.com/example/status/123456789",
                text_color="#edf2f7",
            )
        )
        assert "data-theme='dark'" in dark_x_html
        inline_browser = ChatMessageBrowser()
        inline_browser.resize(600, 400)
        monkeypatch.setattr(
            inline_browser,
            "_request_youtube_metadata",
            lambda *_args: None,
        )
        placeholder_url = QUrl("chat-embed-slot://room-1/1/test")
        placeholder_image = QImage(
            320, 180, QImage.Format.Format_ARGB32_Premultiplied
        )
        placeholder_image.fill(Qt.GlobalColor.transparent)
        inline_browser.document().addResource(
            QTextDocument.ResourceType.ImageResource,
            placeholder_url,
            placeholder_image,
        )
        placeholder_format = QTextImageFormat()
        placeholder_format.setName(placeholder_url.toString())
        placeholder_format.setWidth(320)
        placeholder_format.setHeight(180)
        QTextCursor(inline_browser.document()).insertImage(placeholder_format)
        loaded_documents = []
        monkeypatch.setattr(
            QWebEngineView,
            "setHtml",
            lambda _view, content, base=None:
                loaded_documents.append((content, base)),
        )
        inline_browser.show()
        APP.processEvents()
        inline_browser.add_inline_embed(
            0, "youtube", "dQw4w9WgXcQ", 320, 180, placeholder_url
        )
        deadline = time.monotonic() + 1
        while not loaded_documents and time.monotonic() < deadline:
            QTest.qWait(20)
        inline_slot = inline_browser.inline_embed_slots[0]
        if sys.platform == "win32":
            assert not inline_slot["view"].isVisible()
            assert not inline_slot["view"].testAttribute(
                Qt.WidgetAttribute.WA_TranslucentBackground
            )
            assert inline_slot["view"].testAttribute(
                Qt.WidgetAttribute.WA_OpaquePaintEvent
            )
            assert (
                inline_slot["view"].page().backgroundColor().alpha()
                == 255
            )
            assert inline_slot["view"].page().backgroundColor() == QColor(
                inline_browser._inline_embed_colors()[0]
            )
            inline_slot["view"].loadFinished.emit(True)
            APP.processEvents()
        assert inline_slot["view"].isVisible()
        assert inline_slot["view"].size() == QSize(320, 180)
        assert (
            inline_slot["view"].page().backgroundColor()
            == QColor(inline_browser._inline_embed_colors()[0])
        )
        assert not inline_slot["view"].page().settings().testAttribute(
            QWebEngineSettings.WebAttribute.ShowScrollBars
        )
        assert "<iframe" in loaded_documents[0][0]
        inline_browser.resize_inline_embed(inline_slot, 260)
        assert inline_slot["height"] == 260
        image_cursor = QTextCursor(inline_browser.document())
        image_cursor.movePosition(
            QTextCursor.MoveOperation.NextCharacter,
            QTextCursor.MoveMode.KeepAnchor,
        )
        assert image_cursor.charFormat().toImageFormat().height() == 260
        inline_browser.close()

        monkeypatch.setattr(
            client,
            "show_chat_embed",
            lambda provider, value: opened.append((provider, value)),
        )
        client.open_chat_reference_link(
            "labmanager://embed/youtube?url=dQw4w9WgXcQ"
        )
        assert opened == [("youtube", "dQw4w9WgXcQ")]
    finally:
        client.close()


def test_shared_chat_items_are_grouped_and_openable(monkeypatch):
    client = ServerClientWindow()
    requests = []
    opened = []
    messages = [
        {
            "id": 20,
            "username": "alice",
            "created_at": "2026-12-23T12:00:00+00:00",
            "content": "See https://example.org/report.",
            "attachments": [
                {"id": 30, "file_name": "photo.png", "mime_type": "image/png"},
                {"id": 31, "file_name": "notes.txt", "mime_type": "text/plain"},
            ],
        },
        {
            "id": 21,
            "username": "bob",
            "created_at": "2026-12-23T12:01:00+00:00",
            "content": "Video attached",
            "attachments": [
                {"id": 32, "file_name": "clip.mp4", "mime_type": "video/mp4"},
            ],
        },
    ]
    try:
        monkeypatch.setattr(
            client,
            "request_list",
            lambda path: requests.append(path) or messages,
        )
        monkeypatch.setattr(
            client, "open_chat_attachment_link", opened.append
        )
        monkeypatch.setattr(
            client, "open_external_chat_link", opened.append
        )
        dialog = SharedChatItemsDialog(client, "room-1", client)
        try:
            assert requests == [
                "/api/chats/room-1/messages"
                "?before_id=9223372036854775807&limit=50"
            ]
            assert dialog.lists["media"].count() == 2
            assert dialog.lists["files"].count() == 1
            assert dialog.lists["links"].count() == 1

            dialog.open_item(dialog.lists["media"].item(0))
            dialog.open_item(dialog.lists["links"].item(0))
            assert opened == [
                "labmanager://chatfile/room-1/32?name=clip.mp4",
                "https://example.org/report",
            ]
        finally:
            dialog.close()
    finally:
        client.close()


def test_shared_items_scroll_window_pins_newest_and_reloads_neighbors(
    monkeypatch,
):
    client = ServerClientWindow()
    requests = []

    def request_list(path):
        requests.append(path)
        if "before_id=9223372036854775807" in path:
            start = 201
        elif "before_id=" in path:
            boundary = int(path.split("before_id=", 1)[1].split("&", 1)[0])
            start = boundary - 50
        else:
            boundary = int(path.split("after_id=", 1)[1].split("&", 1)[0])
            start = boundary + 1
        return [
            {
                "id": message_id,
                "username": "alice",
                "created_at": "2026-12-23T12:00:00+00:00",
                "content": f"https://example.org/{message_id}",
                "attachments": [],
            }
            for message_id in range(start, start + 50)
        ]

    monkeypatch.setattr(client, "request_list", request_list)
    try:
        dialog = SharedChatItemsDialog(client, "room-1", client)
        dialog._visible_page_sequence = lambda: 0
        try:
            for sequence in range(1, 6):
                scrollbar = dialog.lists["links"].verticalScrollBar()
                scrollbar.setRange(0, 100)
                dialog.shared_list_scrolled("links", 100)
                dialog._visible_page_sequence = (
                    lambda current=sequence: current
                )

            assert set(dialog.page_items) == {0, 3, 4, 5}
            assert 0 in dialog.page_items
            assert len(dialog.page_items) <= 4
            assert dialog.lists["links"].count() == 200
            assert any("before_id=1&limit=50" in path for path in requests)

            dialog._visible_page_sequence = lambda: 3
            dialog.lists["links"].verticalScrollBar().setRange(0, 100)
            dialog.shared_list_scrolled("links", 0)
            assert 2 in dialog.page_items
            assert any(
                "after_id=100&before_id=201&limit=50" in path
                for path in requests
            )
            assert len(dialog.page_items) <= 4
        finally:
            dialog.close()
    finally:
        client.close()


def test_shared_items_sticker_click_and_context_menu_open_pack(monkeypatch):
    client = ServerClientWindow()
    image = QImage(8, 8, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.yellow)
    image_buffer = QBuffer()
    assert image_buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(image_buffer, "PNG")
    image_data = bytes(image_buffer.data())
    opened_packs = []
    monkeypatch.setattr(
        client,
        "request_list",
        lambda _path: [{
            "id": 20,
            "username": "alice",
            "created_at": "2026-12-23T12:00:00+00:00",
            "sticker_pack": "sample_pack",
            "sticker_emoji": "🙂",
            "attachments": [{
                "id": 30,
                "file_name": "sticker-pack.png",
                "mime_type": "image/png",
                "attachment_kind": "sticker",
            }],
        }],
    )
    monkeypatch.setattr(client, "request_bytes", lambda _path: image_data)
    monkeypatch.setattr(client, "view_online_sticker_pack", opened_packs.append)
    copied_packs = []
    monkeypatch.setattr(client, "copy_sticker_pack_link", copied_packs.append)
    try:
        dialog = SharedChatItemsDialog(client, "room-1", client)
        assert dialog.lists["stickers"].count() == 1
        dialog.lists["stickers"].itemClicked.emit(
            dialog.lists["stickers"].item(0)
        )
        assert opened_packs == ["sample_pack"]
        dialog.show()
        APP.processEvents()
        item = dialog.lists["stickers"].item(0)
        position = dialog.lists["stickers"].visualItemRect(item).center()
        QTimer.singleShot(0, lambda: trigger_active_menu_action(1))
        dialog.show_sticker_context_menu(position)
        assert copied_packs == ["sample_pack"]
        dialog.close()
    finally:
        client.close()


def test_download_history_is_scoped_to_logged_in_user_and_server():
    client = ServerClientWindow()
    try:
        client.base_url = "https://lab.example.org"
        alice_history = client.download_history_path_for_user("alice-id")
        bob_history = client.download_history_path_for_user("bob-id")
        client.base_url = "https://other.example.org"
        other_server_history = client.download_history_path_for_user("alice-id")
        assert alice_history != bob_history
        assert alice_history != other_server_history
        assert alice_history.parent.name == "downloads"
    finally:
        client.close()


def test_downloads_tab_search_type_filter_and_file_context_menu(
    tmp_path, monkeypatch
):
    client = ServerClientWindow()
    image_path = tmp_path / "figure.png"
    video_path = tmp_path / "clip.mp4"
    image_path.write_bytes(b"image")
    video_path.write_bytes(b"video")
    try:
        client.download_history_path = tmp_path / "downloads.json"
        client.download_history_path.write_text(
            json.dumps([
                {
                    "name": image_path.name,
                    "path": str(image_path),
                    "downloaded_at": "2026-12-26T10:00:00+00:00",
                },
                {
                    "name": video_path.name,
                    "path": str(video_path),
                    "downloaded_at": "2026-12-26T11:00:00+00:00",
                },
            ]),
            encoding="utf-8",
        )
        client.refresh_download_history()

        assert [
            client.downloads_table.horizontalHeaderItem(column).text()
            for column in range(client.downloads_table.columnCount())
        ] == ["File", "Type", "Downloaded", "Saved to"]
        downloads_layout = client.downloads_tab.layout()
        assert downloads_layout.indexOf(
            client.downloads_filter_layout
        ) < downloads_layout.indexOf(client.downloads_table)
        assert downloads_layout.indexOf(
            client.downloads_action_bar
        ) > downloads_layout.indexOf(client.downloads_table)
        assert [
            client.downloads_type_filter.itemData(index)
            for index in range(client.downloads_type_filter.count())
        ] == ["all", "MP4", "PNG"]

        client.downloads_search.setText("figure")
        assert not client.downloads_table.isRowHidden(0)
        assert client.downloads_table.isRowHidden(1)
        client.downloads_search.clear()
        client.downloads_type_filter.setCurrentIndex(
            client.downloads_type_filter.findData("MP4")
        )
        assert client.downloads_table.isRowHidden(0)
        assert not client.downloads_table.isRowHidden(1)

        client.downloads_table.show()
        APP.processEvents()
        video_menu = client.create_download_context_menu(1)
        assert video_menu is not None
        assert video_menu.actions()[0].text() == "Play video"
        video_menu.close()
        image_menu = client.create_download_context_menu(0)
        assert image_menu is not None
        assert image_menu.actions()[0].text() == "Preview image"
        image_menu.close()

        previewed = []
        monkeypatch.setattr(
            client, "preview_downloaded_image", previewed.append
        )
        client.open_downloaded_file(0)
        assert previewed == [image_path]
    finally:
        client.close()


def test_chat_video_player_exposes_transport_and_audio_controls(tmp_path):
    video_path = tmp_path / "clip.mp4"
    video_path.write_bytes(b"")
    client = ServerClientWindow()
    player = ChatVideoPlayerDialog(video_path, client)
    try:
        assert player.findChild(QSlider, "videoPosition") is not None
        assert player.findChild(QSlider, "videoVolume") is not None
        assert player.findChild(QPushButton, "videoPlayPause") is not None
        player.volume_slider.setValue(25)
        assert player.audio_output.volume() == pytest.approx(0.25)
    finally:
        player.close()
        client.close()


def test_hold_to_record_voice_message_sends_and_cleans_up(tmp_path, monkeypatch):
    class StoppedRecorder:
        def stop(self):
            return None

        def recorderState(self):
            return QMediaRecorder.RecorderState.StoppedState

    client = ServerClientWindow()
    recording = tmp_path / "voice.m4a"
    recording.write_bytes(b"recorded voice data")
    sent_requests = []
    try:
        client.selected_chat_id = lambda: "room-1"
        client._voice_recorder = StoppedRecorder()
        client._voice_recording_path = recording
        client._voice_recording_active = True
        monkeypatch.setattr(
            client,
            "upload_chat_attachment",
            lambda attachment: (
                17
                if attachment["mime_type"] == "audio/mp4"
                and attachment["temporary"]
                else 0
            ),
        )
        monkeypatch.setattr(
            client,
            "request",
            lambda method, path, payload=None:
                sent_requests.append((method, path, payload)),
        )
        monkeypatch.setattr(client, "refresh_chat_messages", lambda **_kwargs: None)

        client.stop_chat_voice_recording()

        assert len(sent_requests) == 1
        assert sent_requests[0][0:2] == (
            "POST",
            "/api/chats/room-1/messages",
        )
        assert sent_requests[0][2]["attachment_ids"] == [17]
        assert not recording.exists()
        assert client.pending_chat_attachments == []
        assert client.chat_voice_button.text() == ""
        assert client.chat_voice_button.toolTip() == (
            "Hold to record a voice message; release to send"
        )
    finally:
        client.close()


def test_selected_gif_and_sticker_send_as_standalone_messages(
    tmp_path, monkeypatch
):
    client = ServerClientWindow()
    sent_requests = []
    uploaded = []
    try:
        client.selected_chat_id = lambda: "room-1"
        client.chat_entry.setPlainText("draft text")
        pending_voice = {
            "file_name": "voice.m4a",
            "path": str(tmp_path / "voice.m4a"),
            "temporary": True,
        }
        client.pending_chat_attachments.append(pending_voice)
        monkeypatch.setattr(
            "lab_manager.client.QStandardPaths.writableLocation",
            lambda _location: str(tmp_path),
        )
        monkeypatch.setattr(
            "threading.Thread.start", lambda thread: thread.run()
        )
        monkeypatch.setattr(
            client,
            "_fetch_online_bytes",
            lambda _url: b"downloaded gif data",
        )
        monkeypatch.setattr(
            client,
            "upload_chat_attachment",
            lambda attachment, *, room_id: (
                uploaded.append((attachment, room_id)) or 20 + len(uploaded)
            ),
        )
        monkeypatch.setattr(
            client,
            "request",
            lambda method, path, payload=None:
                sent_requests.append((method, path, payload)),
        )
        monkeypatch.setattr(
            client, "refresh_chat_messages", lambda **_kwargs: None
        )

        client.queue_online_media("https://media.example.test/loop.gif")
        sticker_path = tmp_path / "sticker.webp"
        sticker_path.write_bytes(b"sticker image data")
        client.send_sticker_path(str(sticker_path))
        sticker_image = QImage(8, 8, QImage.Format.Format_ARGB32)
        sticker_image.fill(Qt.GlobalColor.yellow)
        sticker_buffer = QBuffer()
        assert sticker_buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        assert sticker_image.save(sticker_buffer, "PNG")
        client.send_pack_sticker_image(
            "sad_pack", "😢", bytes(sticker_buffer.data())
        )

        assert len(sent_requests) == 3
        assert all(
            method == "POST"
            and path == "/api/chats/room-1/messages"
            and payload["references"] == []
            and payload["content"] == ""
            for method, path, payload in sent_requests
        )
        assert [
            request[2]["attachment_ids"] for request in sent_requests
        ] == [[21], [22], [23]]
        pack_payload = sent_requests[2][2]
        assert pack_payload["sticker_pack"] == "sad_pack"
        assert pack_payload["sticker_emoji"] == "😢"
        assert [room_id for _attachment, room_id in uploaded] == [
            "room-1",
            "room-1",
            "room-1",
        ]
        assert uploaded[2][0]["mime_type"] == "image/png"
        assert uploaded[2][0]["data"].startswith(b"\x89PNG")
        assert client.chat_entry.toPlainText() == "draft text"
        assert client.pending_chat_attachments == [pending_voice]
    finally:
        client.close()


def test_sticker_message_renders_media_without_marker_text(tmp_path):
    client = ServerClientWindow()
    client.client_settings = ClientSettings(tmp_path / "settings.json")
    try:
        client.append_chat_message(
            {
                "id": 1,
                "user_id": "manager-id",
                "username": "manager",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "content": "[sticker:😢]",
                "sticker_pack": "sad_pack",
                "sticker_emoji": "😢",
                "attachments": [],
            },
            "room-1",
        )
        rendered = client.chat_messages.toPlainText()
        assert "[sticker:" not in rendered
        assert "😢" in rendered
        assert client._saved_sticker_packs() == []
    finally:
        client.close()


def test_sticker_attachment_click_opens_pack_details(monkeypatch):
    client = ServerClientWindow()
    image = QImage(8, 8, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.yellow)
    image_buffer = QBuffer()
    assert image_buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(image_buffer, "PNG")
    image_data = bytes(image_buffer.data())
    opened_packs = []
    monkeypatch.setattr(
        client, "request_bytes", lambda _path: image_data
    )
    monkeypatch.setattr(client, "view_online_sticker_pack", opened_packs.append)
    try:
        client.append_chat_message(
            {
                "id": 1,
                "user_id": "manager-id",
                "username": "manager",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "content": "",
                "sticker_pack": "sad_pack",
                "sticker_emoji": "😢",
                "attachments": [{
                    "id": 11,
                    "file_name": "sticker-sad.png",
                    "mime_type": "image/png",
                    "attachment_kind": "sticker",
                    "size_bytes": len(image_data),
                }],
            },
            "room-1",
        )

        assert client.chat_messages.attachment_links[
            "chat-attachment://room-1/11"
        ] == "labmanager://sticker/sad_pack"
        client.open_chat_reference_link("labmanager://sticker/sad_pack")
        assert opened_packs == ["sad_pack"]
    finally:
        client.close()


def test_sticker_pack_details_show_images_and_add_or_remove_action(tmp_path):
    from lab_manager.client import StickerPackDetailsDialog

    image = QImage(8, 8, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.magenta)
    image_buffer = QBuffer()
    assert image_buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(image_buffer, "PNG")
    image_data = bytes(image_buffer.data())
    pack = {
        "id": "sample_pack",
        "title": "Sample pack",
        "images": ["first.webp", "second.webp"],
        "emojis": ["🙂", "😎"],
    }
    client = ServerClientWindow()
    client.client_settings = ClientSettings(tmp_path / "settings.json")
    dialog = StickerPackDetailsDialog(
        client,
        "sample_pack",
        False,
        client,
        pack_fetcher=lambda _pack_id: pack,
        image_fetcher=lambda _url: image_data,
    )
    actions = []
    dialog.packActionRequested.connect(
        lambda *args: actions.append(args)
    )
    try:
        deadline = time.monotonic() + 5
        while (
            dialog._loaded_count + dialog._failed_count < 2
            and time.monotonic() < deadline
        ):
            APP.processEvents()
            time.sleep(0.01)

        assert dialog.pack_name.text() == "Sample pack"
        assert dialog.stickers_grid.count() == 2
        assert not dialog.pack_icon.pixmap().isNull()
        assert dialog.pack_action_button.text() == "Add to my stickers"
        assert dialog.pack_action_button.isEnabled()
        dialog.pack_action_button.click()
        assert actions == [("sample_pack", "Sample pack", True)]

        dialog.set_pack_saved(True)
        assert dialog.pack_action_button.text() == "Remove pack"
        dialog.pack_action_button.click()
        assert actions[-1] == ("sample_pack", "Sample pack", False)

        assert client.set_chat_sticker_pack_saved(
            "sample_pack", "Sample pack", True
        )
        assert client.is_chat_sticker_pack_saved("sample_pack")
        saved_pack = client._saved_sticker_packs()[0]
        assert saved_pack["url"] == (
            "https://t.me/addstickers/sample_pack"
        )
        assert client.set_chat_sticker_pack_saved(
            "sample_pack", "Sample pack", False
        )
        assert not client.is_chat_sticker_pack_saved("sample_pack")
    finally:
        dialog.close()
        client.close()


def test_chat_sticker_context_menu_copies_pack_link():
    client = ServerClientWindow()
    QApplication.clipboard().clear()
    try:
        QTimer.singleShot(0, lambda: trigger_active_menu_action(2))
        client.open_sticker_pack_menu(
            "labmanager://sticker/sample_pack", QPoint(0, 0)
        )
        assert QApplication.clipboard().text() == (
            "https://t.me/addstickers/sample_pack"
        )
        assert client.chat_status.text() == "Sticker pack link copied."
    finally:
        client.close()


def test_sticker_picker_waits_for_selected_sticker_image():
    from lab_manager.client import StickerGridDialog

    image = QImage(8, 8, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.yellow)
    image_buffer = QBuffer()
    assert image_buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(image_buffer, "PNG")
    image_data = bytes(image_buffer.data())
    picker = StickerGridDialog()
    selected = []
    fallback_metadata = []
    try:
        picker.stickerDataPicked.connect(
            lambda pack_id, emoji, data:
                selected.append((pack_id, emoji, data))
        )
        picker.packStickerRequested.connect(
            lambda pack_id, emoji:
                fallback_metadata.append((pack_id, emoji))
        )
        picker._show_pack(
            {
                "id": "sample_pack",
                "title": "Sample pack",
                "images": ["/files/sticker"],
                "emojis": ["😢"],
            },
            "",
        )
        picker._sticker_buttons[0].click()
        assert selected == []
        assert fallback_metadata == []
        picker._apply_sticker_image(0, image_data, "")

        assert selected == [("sample_pack", "😢", image_data)]
        assert fallback_metadata == []
    finally:
        picker.close()


def test_received_sticker_renders_from_chat_attachment(monkeypatch):
    client = ServerClientWindow()
    image = QImage(8, 8, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.yellow)
    image_buffer = QBuffer()
    assert image_buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(image_buffer, "PNG")
    image_data = bytes(image_buffer.data())
    monkeypatch.setattr(
        client,
        "request_bytes",
        lambda _path: image_data,
    )
    try:
        client.append_chat_message(
            {
                "id": 1,
                "user_id": "sender-id",
                "username": "sender",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "content": "",
                "sticker_pack": "sad_pack",
                "sticker_emoji": "😢",
                "attachments": [{
                    "id": 91,
                    "file_name": "sticker.png",
                    "mime_type": "image/png",
                    "size_bytes": len(image_data),
                }],
            },
            "room-1",
        )

        assert client.chat_messages.attachment_links[
            "chat-attachment://room-1/91"
        ] == "labmanager://sticker/sad_pack"
        assert "[sticker:" not in client.chat_messages.toPlainText()
    finally:
        client.close()


def test_chat_stickers_have_a_separate_shared_items_tab(monkeypatch):
    client = ServerClientWindow()
    image = QImage(8, 8, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.yellow)
    image_buffer = QBuffer()
    assert image_buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(image_buffer, "PNG")
    image_data = bytes(image_buffer.data())
    alternate_image = QImage(8, 8, QImage.Format.Format_ARGB32)
    alternate_image.fill(Qt.GlobalColor.blue)
    alternate_buffer = QBuffer()
    assert alternate_buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert alternate_image.save(alternate_buffer, "PNG")
    alternate_image_data = bytes(alternate_buffer.data())
    messages = [
        {
            "id": 1,
            "sticker_pack": "sample_pack",
            "sticker_emoji": "🙂",
            "attachments": [{
                "id": 11,
                "file_name": "sticker-pack.png",
                "mime_type": "image/png",
                "attachment_kind": "sticker",
            }],
        },
        {
            "id": 2,
            "attachments": [{
                "id": 12,
                "file_name": "sticker-local.png",
                "mime_type": "image/png",
                "attachment_kind": "sticker",
            }],
        },
        {
            "id": 3,
            "attachments": [{
                "id": 13,
                "file_name": "photo.png",
                "mime_type": "image/png",
                "attachment_kind": "file",
            }],
        },
        {
            "id": 4,
            "sticker_pack": "sample_pack",
            "sticker_emoji": "🙂",
            "attachments": [{
                "id": 14,
                "file_name": "sticker-pack.png",
                "mime_type": "image/png",
                "attachment_kind": "sticker",
            }],
        },
        {
            "id": 5,
            "sticker_pack": "sample_pack",
            "sticker_emoji": "🙂",
            "attachments": [{
                "id": 15,
                "file_name": "sticker-pack.png",
                "mime_type": "image/png",
                "attachment_kind": "sticker",
            }],
        },
    ]
    monkeypatch.setattr(client, "selected_chat_id", lambda: "room-1")
    monkeypatch.setattr(client, "request_list", lambda _path: messages)
    monkeypatch.setattr(
        client,
        "request_bytes",
        lambda path: (
            alternate_image_data if path.endswith("/15") else image_data
        ),
    )
    opened_packs = []
    monkeypatch.setattr(client, "view_online_sticker_pack", opened_packs.append)
    try:
        client.refresh_chat_shared_side_tabs()

        media_tab_index = client.chat_side_tabs.indexOf(
            client.chat_shared_side_lists["media"]
        )
        stickers_tab_index = client.chat_side_tabs.indexOf(
            client.chat_shared_side_lists["stickers"]
        )
        assert client.chat_side_tabs.tabText(stickers_tab_index) == "Stickers"
        assert stickers_tab_index == media_tab_index + 1
        assert client.chat_shared_side_lists["stickers"].count() == 3
        assert client.chat_shared_side_lists["media"].count() == 1
        sticker_items = [
            client.chat_shared_side_lists["stickers"].item(index)
            for index in range(
                client.chat_shared_side_lists["stickers"].count()
            )
        ]
        latest_sticker = next(
            item for item in sticker_items
            if item.data(Qt.ItemDataRole.UserRole)["id"] == 14
        )
        assert [item.data(Qt.ItemDataRole.UserRole)["id"] for item in sticker_items] == [
            12, 14, 15
        ]
        assert not latest_sticker.icon().isNull()
        latest_details = latest_sticker.data(Qt.ItemDataRole.UserRole)
        assert latest_details["pack_id"] == "sample_pack"
        assert latest_details["message_id"] == 4
        assert latest_details["sticker_id"] == hashlib.sha256(
            image_data
        ).hexdigest()
        assert any(
            item.data(Qt.ItemDataRole.UserRole)["id"] == 15
            for item in sticker_items
        )
        sticker_item = latest_sticker
        client.chat_shared_side_lists["stickers"].itemClicked.emit(sticker_item)
        assert opened_packs == ["sample_pack"]
    finally:
        client.close()


def test_sticker_without_image_data_is_not_sent_as_emoji_only(monkeypatch):
    client = ServerClientWindow()
    requests = []
    monkeypatch.setattr(
        client,
        "request",
        lambda method, path, payload=None:
            requests.append((method, path, payload)),
    )
    try:
        client.send_pack_sticker("sad_pack", "😢")

        assert requests == []
        assert "still loading" in client.chat_status.text()
    finally:
        client.close()


def test_chat_attachment_upload_retries_transient_connection_reset(
    tmp_path, monkeypatch
):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return b'{"id": 42}'

    client = ServerClientWindow()
    attempts = []
    try:
        client.base_url = "https://lab.example.test"
        client.token = "session-token"
        monkeypatch.setattr("time.sleep", lambda _seconds: None)

        def reset(_request, timeout):
            attempts.append(timeout)
            if len(attempts) < 3:
                raise urllib.error.URLError(
                    ConnectionResetError(104, "Connection reset by peer")
                )
            return Response()

        monkeypatch.setattr(
            "lab_manager.client.urllib.request.urlopen", reset
        )
        attachment_id = client.upload_chat_attachment(
            {
                "file_name": "sample.gif",
                "mime_type": "image/gif",
                "data": b"GIF89a",
            },
            room_id="room-1",
        )
        assert attachment_id == 42
        assert attempts == [60, 60, 60]
    finally:
        client.close()


def test_voice_recording_uses_voice_message_permission(tmp_path):
    client = ServerClientWindow()
    try:
        client.client_settings = ClientSettings(tmp_path / "settings.json")
        client.selected_chat_id = lambda: "room-1"
        client.chat_rooms_by_id = {
            "room-1": {
                "created_by": "owner-id",
                "is_public": False,
            }
        }
        client.user = {"id": "member-id"}
        client.has_permission = lambda _resource, action: action == "create"
        client.has_admin_action = lambda *_args: False

        client.configure_chat_room_controls([
            {
                "id": "member-id",
                "can_send": True,
                "can_send_voice_messages": False,
            }
        ])
        assert not client.chat_voice_button.isEnabled()

        client.configure_chat_room_controls([
            {
                "id": "member-id",
                "can_send": False,
                "can_send_voice_messages": True,
            }
        ])
        assert client.chat_voice_button.isEnabled()

        client.client_settings.set("chat_voice_messages_enabled", False)
        client.configure_chat_room_controls([
            {
                "id": "member-id",
                "can_send_voice_messages": True,
            }
        ])
        assert not client.chat_voice_button.isEnabled()
    finally:
        client.close()


def test_chat_audio_attachments_open_in_player(tmp_path):
    audio_path = tmp_path / "voice.wav"
    with wave.open(str(audio_path), "wb") as audio_file:
        audio_file.setnchannels(1)
        audio_file.setsampwidth(2)
        audio_file.setframerate(44_100)
        audio_file.writeframes(b"\0\0" * 4_410)
    client = ServerClientWindow()
    player = ChatAudioPlayerDialog(audio_path, client)
    try:
        assert player.findChild(QSlider, "audioPosition") is not None
        assert player.findChild(QPushButton, "audioPlayPause") is not None
    finally:
        player.close()
        client.close()


def test_voice_message_attachment_is_playable_from_chat(tmp_path, monkeypatch):
    client = ServerClientWindow()
    opened = []
    try:
        client.client_settings = ClientSettings(tmp_path / "settings.json")
        client.append_chat_message(
            {
                "id": 5,
                "username": "alice",
                "created_at": "2026-12-23T12:00:00+00:00",
                "content": "Earlier text",
                "attachments": [{
                    "id": 8,
                    "file_name": "voice-recording.m4a",
                    "mime_type": "audio/mp4",
                }],
            },
            "room-1",
        )
        rendered = client.chat_messages.toHtml()
        plain_text = client.chat_messages.toPlainText()
        assert len(client.chat_messages._audio_cards) == 1
        card = client.chat_messages._audio_cards[0]["card"]
        assert isinstance(card, ChatAudioAttachmentCard)
        assert card.play_button.text() == "▶"
        assert card.position_slider.orientation() == Qt.Orientation.Horizontal
        assert "border-radius: 12px" in card.styleSheet()
        assert "Earlier text" in plain_text
        monkeypatch.setattr(
            client,
            "play_chat_audio",
            lambda room, attachment, filename:
                opened.append((room, attachment, filename)),
        )
        client.open_chat_reference_link(
            "labmanager://chatfile/room-1/8?name=voice-recording.m4a"
        )
        assert opened == [("room-1", 8, "voice-recording.m4a")]
    finally:
        client.close()


def test_print_dialog_opens_nonblocking_and_is_reused(monkeypatch):
    client = ServerClientWindow()
    host = QFrame(client)
    layout = QHBoxLayout(host)
    button = add_table_export_button(
        host, layout, client.users, "Users"
    )
    opened = []
    try:
        monkeypatch.setattr(
            QPrintDialog,
            "open",
            lambda dialog: opened.append(dialog),
        )
        monkeypatch.setattr(
            QPrintDialog,
            "exec",
            lambda *_args: pytest.fail(
                "Printing should not block in a nested dialog loop"
            ),
        )
        action = next(
            action for action in button.menu().actions()
            if action.text() == "Print…"
        )
        action.trigger()
        assert len(opened) == 1
        assert button._active_print_dialog is opened[0]
        action.trigger()
        assert len(opened) == 1
        opened[0].reject()
        assert button._active_print_dialog is None
    finally:
        client.close()


def test_chat_user_headers_have_stable_colors_and_right_aligned_times():
    client = ServerClientWindow()
    try:
        message = {
            "id": 1,
            "created_at": "2026-12-23T12:00:00+00:00",
            "content": "Hello",
            "attachments": [],
        }
        client.append_chat_message({**message, "username": "alice"}, "room-1")
        alice_color = client.chat_user_colors["alice"]
        client.append_chat_message({**message, "id": 2, "username": "bob"}, "room-1")
        client.append_chat_message({**message, "id": 3, "username": "alice"}, "room-1")
        rendered = client.chat_messages.toHtml()
        alice_start = rendered.index("alice:")
        alice_close = rendered.index("</span>", alice_start)
        display_time = datetime.fromisoformat(
            message["created_at"]
        ).astimezone().strftime(current_time_format())
        timestamp = rendered.index(f"({display_time})", alice_close)
        username_style = rendered.rfind("<span", 0, alice_start)
        assert alice_color in rendered
        assert client.chat_user_colors["alice"] == alice_color
        assert client.chat_user_colors["bob"] != alice_color
        assert "color:" in rendered[username_style:alice_start]
        assert "text-decoration" not in rendered[alice_close:timestamp]
        assert 'align="right"' in rendered
    finally:
        client.close()


def test_chat_groups_close_messages_and_add_centered_date_boundaries():
    client = ServerClientWindow()
    try:
        client.user = {"username": "self"}
        messages = [
            {
                "id": 1,
                "username": "alice",
                "created_at": "2026-12-23T12:00:00+00:00",
                "content": "first part",
            },
            {
                "id": 2,
                "username": "alice",
                "created_at": "2026-12-23T12:02:00+00:00",
                "content": "second part",
            },
            {
                "id": 3,
                "username": "alice",
                "created_at": "2026-12-23T12:10:00+00:00",
                "content": "later part",
            },
            {
                "id": 4,
                "username": "alice",
                "created_at": "2026-12-24T00:01:00+00:00",
                "content": "next day",
            },
        ]
        for message in messages:
            client.append_chat_message(message, "room-1")

        plain_text = client.chat_messages.toPlainText()
        rendered = client.chat_messages.toHtml()
        assert plain_text.count("alice:") == 3
        assert all(
            content in plain_text
            for content in (
                "first part", "second part", "later part", "next day"
            )
        )
        first_time = datetime.fromisoformat(
            messages[0]["created_at"]
        ).astimezone().strftime(current_time_format())
        grouped_time = datetime.fromisoformat(
            messages[1]["created_at"]
        ).astimezone().strftime(current_time_format())
        assert first_time not in rendered
        assert grouped_time in rendered
        date_one = datetime.fromisoformat(
            messages[0]["created_at"]
        ).astimezone().date().isoformat()
        date_two = datetime.fromisoformat(
            messages[3]["created_at"]
        ).astimezone().date().isoformat()
        assert plain_text.count(date_one) == 1
        assert plain_text.count(date_two) == 1
        assert date_one in rendered and date_two in rendered
        first_to_second = plain_text[
            plain_text.index("first part") + len("first part"):
            plain_text.index("second part")
        ]
        assert "\n" in first_to_second
    finally:
        client.close()


def test_edit_pending_chat_invitation_updates_rule_set_and_expiry(monkeypatch):
    templates = [
        {
            "id": "rules-a",
            "name": "Rules A",
            "permissions": {"can_send": True, "can_invite": False,
                            "can_manage_members": False},
        },
        {
            "id": "rules-b",
            "name": "Rules B",
            "permissions": {"can_send": True, "can_invite": True,
                            "can_manage_members": False},
        },
    ]
    dialog = ChatInvitationEditDialog(
        templates,
        rule_set_id="rules-a",
        rule_set_name="Rules A",
        expires_at=None,
    )
    try:
        combo = dialog.template_combo
        assert combo.currentData() == "rules-a"
        combo.setCurrentIndex(combo.findData("rules-b"))
        expiry = dialog.expires_combo
        expiry.setCurrentIndex(expiry.findData("1d"))
        assert dialog.payload() == {
            "can_send": True,
            "can_attach_files": True,
            "can_send_voice_messages": True,
            "can_invite": True,
            "can_manage_members": False,
            "can_link": False,
            "permission_template_id": "rules-b",
            "expires_in": "1d",
        }
    finally:
        dialog.close()

    client = ServerClientWindow()
    request_calls = []
    monkeypatched_incoming = [{
        "room_id": "room-1",
        "room_name": "Lab chat",
        "invited_by": "Casey",
        "expires_at": None,
    }]
    monkeypatched_outgoing = [{
        "room_id": "room-2",
        "room_name": "Shared chat",
        "user_id": "user-2",
        "invitee": "Jordan",
        "expires_at": None,
        "permission_template_id": None,
        "rule_set_name": None,
    }]
    monkeypatched_room_invitations = [{
        "user_id": "user-2",
        "username": "Jordan",
        "created_at": "2026-12-25T00:00:00+00:00",
        "expires_at": None,
        "permission_template_id": None,
        "rule_set_name": None,
    }]
    def request_list_impl(path):
        if path == "/api/chat-invitations":
            return monkeypatched_incoming
        if path == "/api/chat-invitations/outgoing":
            return monkeypatched_outgoing
        if path == "/api/chats/room-2/invitations":
            return monkeypatched_room_invitations
        if path == "/api/chat-permission-templates":
            return templates
        raise RuntimeError(f"Unexpected endpoint: {path}")

    loaded_endpoints = []
    def recording_request_list(path):
        loaded_endpoints.append(path)
        return request_list_impl(path)

    monkeypatch.setattr(client, "request_list", recording_request_list)
    monkeypatch.setattr(
        client,
        "request",
        lambda method, path, payload=None: (
            request_calls.append((method, path, payload))
            or {"status": "updated"}
        ),
    )
    monkeypatch.setattr(
        client, "show_error",
        lambda title, error: request_calls.append(("ERROR", title)),
    )
    try:
        client.token = "session"
        client.refresh_chat_invitations()
        row = client.chat_outgoing_invites.itemWidget(
            client.chat_outgoing_invites.item(0)
        )
        edit_buttons = [
            button for button in row.findChildren(QPushButton)
            if button.accessibleName() == "Edit invitation"
        ]
        assert len(edit_buttons) == 1
        assert any(
            label.text() == "Rule set: Participant (send, attach and voice)"
            for label in row.findChildren(QLabel)
        )

        opened = []
        accepted = []

        def confirm_dialog(self):
            opened.append(self)
            accepted.append(self.payload())
            return 1

        monkeypatch.setattr(
            ChatInvitationEditDialog, "exec", confirm_dialog
        )
        client.edit_chat_invitation("room-2", "user-2")
        assert len(opened) == 1
        assert "/api/chats/room-2/invitations" in loaded_endpoints
        puts = [call for call in request_calls if call[0] == "PUT"]
        assert len(puts) == 1
        method, path, payload = puts[0]
        assert path == "/api/chat-invitations/room-2/user-2"
        assert payload == {
            "can_send": True,
            "can_attach_files": True,
            "can_send_voice_messages": True,
            "can_invite": False,
            "can_manage_members": False,
            "can_link": False,
            "permission_template_id": None,
            "expires_in": "never",
        }
    finally:
        client.token = ""
        client.close()


def test_chat_unread_separator_badges_and_jump_to_latest_controls():
    client = ServerClientWindow()
    try:
        client.user = {"id": "reader", "username": "reader"}
        client.chat_read_boundary = 1
        client.chat_initial_history = True
        client.current_chat_muted = False
        client.append_chat_message(
            {
                "id": 2,
                "user_id": "sender",
                "username": "sender",
                "unread_start": True,
                "created_at": "2026-12-23T12:00:00+00:00",
                "content": "\n".join(f"Message {index}" for index in range(30)),
                "attachments": [],
            },
            "room-1",
        )
        client.chat_initial_history = False
        client.append_chat_message(
            {
                "id": 3,
                "user_id": "sender",
                "username": "sender",
                "created_at": "2026-12-23T12:01:00+00:00",
                "content": "Another message",
                "attachments": [],
            },
            "room-1",
        )
        rendered = client.chat_messages.toHtml()
        assert rendered.count("Unread messages") == 1
        assert rendered.count("border-top-color:") == 2
        assert "font-weight:800" in rendered
        client.remove_chat_unread_marker()
        assert "Unread messages" not in client.chat_messages.toHtml()

        scrollbar = client.chat_messages.verticalScrollBar()
        scrollbar.setRange(0, 100)
        scrollbar.setValue(0)
        client.update_chat_scroll_button()
        assert not client.chat_scroll_to_bottom.isHidden()
        client.scroll_chat_to_bottom()
        assert client.chat_scroll_to_bottom.isHidden()

        room_item = QListWidgetItem("Lab chat")
        room_item.setData(Qt.ItemDataRole.UserRole, "room-1")
        client.chat_rooms_list.addItem(room_item)
        badge = client.make_unread_badge(client.chat_rooms_list)
        client.chat_room_badges["room-1"] = badge
        room = {
            "id": "room-1",
            "name": "Lab chat",
            "is_public": False,
            "unread_count": 4,
            "muted": False,
            "muted_until": None,
        }
        client.update_chat_unread_badges([room])
        assert badge.text() == "4"
        assert client.online_nav_badges["chat"].text() == "1"
        assert client.manager_nav_badges["chat"].text() == "1"
        room.update({"muted": True, "unread_count": 0})
        client.update_chat_unread_badges([room])
        assert badge.isHidden()
        assert client.online_nav_badges["chat"].isHidden()
    finally:
        client.close()


def test_chat_invitation_rows_show_inviter_expiry_and_distinct_actions():
    ruleset_id = "moderator"
    table = ChatInviteUserTable(
        [
            {"id": "member-1", "username": "Casey", "presence": "online"},
            {
                "id": "member-2",
                "username": "Riley",
                "presence": "offline",
                "role": "manager",
            },
        ],
        [{
            "id": ruleset_id,
            "name": "Moderator",
            "permissions": {
                "can_send": True,
                "can_invite": True,
                "can_manage_members": False,
            },
        }],
        [{
            "user_id": "member-2",
            "permission_template_id": ruleset_id,
            "rule_set_name": "Moderator",
            "expires_at": (
                datetime.now(timezone.utc) + timedelta(days=1)
            ).isoformat(),
        }],
    )
    try:
        assert table.horizontalHeaderItem(2).text() == "Role"
        assert table.horizontalHeaderItem(3).text() == "Chat rule set"
        assert table.horizontalHeaderItem(5).text() == "Invitation status"
        assert table.item(1, 1).text() == "Riley"
        assert table.item(1, 2).text() == "Manager"
        assigned = table.cellWidget(1, 3)
        assert assigned.currentData() == ruleset_id
        assert assigned.isEnabled()
        assert table.cellWidget(1, 4).currentData() == "1d"
        assert "Active" in table.item(1, 5).text()
        assert table.cellWidget(1, 0).isEnabled()

        table.filter_rows("manager")
        assert table.isRowHidden(0)
        assert not table.isRowHidden(1)
        table.filter_rows("")

        check = table.cellWidget(0, 0).findChild(QCheckBox)
        check.setChecked(True)
        template = table.cellWidget(0, 3)
        template.setCurrentIndex(template.findData(ruleset_id))
        expiry = table.cellWidget(0, 4)
        expiry.setCurrentIndex(expiry.findData("1d"))
        invitation = table.selected_invitations()[0]
        assert invitation["permission_template_id"] == ruleset_id
        assert invitation["expires_in"] == "1d"
        assert invitation["can_invite"] is True
        pending_check = table.cellWidget(1, 0).findChild(QCheckBox)
        pending_check.setChecked(True)
        existing_invitation = next(
            item
            for item in table.selected_invitations()
            if item["user_id"] == "member-2"
        )
        assert existing_invitation["update_existing"] is True
        assert existing_invitation["expires_in"] == "1d"
    finally:
        table.close()

    calls = []
    card = ChatInvitationCard(
        "Lab chat",
        "Casey",
        "2030-01-02T03:04:05+00:00",
        LIGHT_THEME,
        lambda: calls.append("accept"),
        lambda: calls.append("decline"),
    )
    try:
        assert "border-radius: 9px" not in card.styleSheet()
        buttons = card.findChildren(QPushButton)
        assert [button.objectName() for button in buttons] == [
            "primary", "danger",
        ]
        assert all(
            "Rule set" not in label.text()
            for label in card.findChildren(QLabel)
        )
        assert all(
            button.text() == "" and not button.icon().isNull()
            for button in buttons
        )
        buttons[0].click()
        buttons[1].click()
        assert calls == ["accept", "decline"]
    finally:
        card.close()


def test_add_chat_members_replaces_active_invitation(monkeypatch):
    client = ServerClientWindow()
    calls = []
    try:
        client.token = "session"
        chat_item = QListWidgetItem("Lab chat")
        chat_item.setData(Qt.ItemDataRole.UserRole, "room-1")
        client.chat_rooms_list.addItem(chat_item)
        client.chat_rooms_list.setCurrentItem(chat_item)

        def request_list(path):
            if path == "/api/chats/users":
                return [{"id": "member-2", "username": "Riley"}]
            if path == "/api/chat-permission-templates":
                return []
            if path == "/api/chats/room-1/invitations":
                return [{"user_id": "member-2"}]
            raise AssertionError(f"Unexpected endpoint: {path}")

        class AcceptedInvitationDialog:
            def __init__(self, *_args):
                pass

            def exec(self):
                return QDialog.DialogCode.Accepted

            @staticmethod
            def selected_invitations():
                return [{
                    "user_id": "member-2",
                    "update_existing": True,
                    "permission_template_id": None,
                    "can_send": True,
                    "can_invite": False,
                    "can_manage_members": False,
                    "can_link": False,
                    "expires_in": "1d",
                }]

        monkeypatch.setattr(client, "request_list", request_list)
        monkeypatch.setattr(
            "lab_manager.client.SelectChatMembersDialog",
            AcceptedInvitationDialog,
        )
        monkeypatch.setattr(
            client,
            "request",
            lambda method, path, payload=None:
                calls.append((method, path, payload))
                or {"status": "updated"},
        )
        monkeypatch.setattr(client, "refresh_chat_members", lambda: None)
        monkeypatch.setattr(client, "refresh_chat_invitations", lambda: None)
        client.add_chat_members()
        assert calls == [(
            "PUT",
            "/api/chat-invitations/room-1/member-2",
            {
                "can_send": True,
                "can_invite": False,
                "can_manage_members": False,
                "can_link": False,
                "permission_template_id": None,
                "expires_in": "1d",
            },
        )]
        assert client.chat_status.text() == "Chat invitations sent."
    finally:
        client.token = ""
        client.close()


def test_chat_invite_table_applies_a_custom_rule_set_after_save(monkeypatch):
    class CustomRuleSetDialog:
        def __init__(self, _template, _parent):
            self.name = QLineEdit("Custom lab access")

        def exec(self):
            return QDialog.DialogCode.Accepted

        @staticmethod
        def permissions():
            return {
                "can_send": True,
                "can_invite": True,
                "can_manage_members": False,
            }

    monkeypatch.setattr(
        "lab_manager.client.ChatPermissionTemplateEditorDialog",
        CustomRuleSetDialog,
    )
    saved_payloads = []

    def save_rule_set(payload):
        saved_payloads.append(payload)
        return {
            "id": "custom-rule-set",
            "name": payload["name"],
            "permissions": {
                "can_send": payload["can_send"],
                "can_invite": payload["can_invite"],
                "can_manage_members": payload["can_manage_members"],
            },
        }

    table = ChatInviteUserTable(
        [{"id": "user-1", "username": "Jordan", "presence": "online"}],
        [],
        [],
        save_custom_rule_set=save_rule_set,
    )
    try:
        checkbox = table.cellWidget(0, 0).findChild(QCheckBox)
        rule_set = table.cellWidget(0, 3)
        checkbox.setChecked(True)
        rule_set.setCurrentIndex(rule_set.findData("__create_custom__"))

        selected = table.selected_invitations()[0]
        assert rule_set.currentText() == "Custom lab access"
        assert selected["permission_template_id"] == "custom-rule-set"
        assert selected["can_invite"] is True
        assert selected["can_manage_members"] is False
        assert saved_payloads == [{
            "name": "Custom lab access",
            "can_send": True,
            "can_invite": True,
            "can_manage_members": False,
        }]
    finally:
        table.close()


def test_chat_invite_page_splits_incoming_and_outgoing_and_updates_badges(
    monkeypatch,
):
    client = ServerClientWindow()
    request_calls = []
    incoming = [{
        "room_id": "room-1",
        "room_name": "Lab chat",
        "invited_by": "Casey",
        "expires_at": None,
    }]
    outgoing = [{
        "room_id": "room-2",
        "room_name": "Shared chat",
        "user_id": "user-2",
        "invitee": "Jordan",
        "expires_at": None,
        "permission_template_id": None,
        "rule_set_name": None,
    }]

    def request_list(path):
        if path == "/api/chat-invitations":
            return incoming
        if path == "/api/chat-invitations/outgoing":
            return outgoing
        if path == "/api/chats/room-2/invitations":
            return [{
                "user_id": "user-2",
                "username": "Jordan",
                "created_at": "2026-12-25T00:00:00+00:00",
                "expires_at": None,
                "permission_template_id": None,
                "rule_set_name": None,
            }]
        if path == "/api/chat-permission-templates":
            return []
        raise AssertionError(f"Unexpected endpoint: {path}")

    monkeypatch.setattr(client, "request_list", request_list)
    monkeypatch.setattr(
        client,
        "request",
        lambda method, path, payload=None: request_calls.append(
            (method, path, payload)
        ),
    )
    try:
        client.token = "session"
        client.refresh_chat_invitations()

        assert client.chat_invites.count() == 1
        assert client.chat_outgoing_invites.count() == 1
        assert any(
            client.chat_lists_tabs.tabText(index) == "Invites"
            for index in range(client.chat_lists_tabs.count())
        )
        assert client.chat_invites_badge.text() == "1"
        assert client.online_nav_invite_badges["chat"].text() == "1"
        client.set_unread_badge(
            client.chat_invites_badge, 100, "pending chat invitations"
        )
        assert client.chat_invites_badge.text() == "99+"
        incoming_card = client.chat_invites.itemWidget(
            client.chat_invites.item(0)
        )
        assert "Does not expire" in [
            label.text() for label in incoming_card.findChildren(QLabel)
        ]
        outgoing_row = client.chat_outgoing_invites.itemWidget(
            client.chat_outgoing_invites.item(0)
        )
        cancel = next(
            button
            for button in outgoing_row.findChildren(QPushButton)
            if button.accessibleName() == "Cancel invitation"
        )
        assert cancel is not None
        cancel.click()
        assert request_calls == [
            ("DELETE", "/api/chat-invitations/room-2/user-2", None)
        ]
        edit_buttons = [
            button for button in outgoing_row.findChildren(QPushButton)
            if button.accessibleName() == "Edit invitation"
        ]
        assert len(edit_buttons) == 1
        assert [
            label.text() for label in outgoing_row.findChildren(QLabel)
            if "Rule set" in label.text()
        ] == ["Rule set: Participant (send, attach and voice)"]
        cancelled_edits = []
        monkeypatch.setattr(
            ChatInvitationEditDialog, "exec",
            lambda self: cancelled_edits.append(self) or 0,
        )
        edit_buttons[0].click()
        assert len(cancelled_edits) == 1
        assert request_calls == [
            ("DELETE", "/api/chat-invitations/room-2/user-2", None)
        ]
    finally:
        client.token = ""
        client.close()


def test_chat_read_marker_advances_only_through_visible_messages(monkeypatch):
    client = ServerClientWindow()
    calls = []
    try:
        client.token = "session"
        client.user = {"id": "reader", "username": "reader"}
        client.chat_rooms_list.addItem(QListWidgetItem("Lab chat"))
        item = client.chat_rooms_list.item(0)
        item.setData(Qt.ItemDataRole.UserRole, "room-1")
        client.chat_rooms_list.blockSignals(True)
        client.chat_rooms_list.setCurrentItem(item)
        client.chat_rooms_list.blockSignals(False)
        client.chat_rooms_by_id = {
            "room-1": {
                "id": "room-1",
                "name": "Lab chat",
                "is_public": False,
                "last_read_message_id": 10,
                "unread_count": 3,
                "muted": False,
            }
        }
        client.chat_last_marked_read_id = 10
        client.chat_message_positions = [(11, 10), (12, 20), (13, 30)]
        client.chat_messages.cursorForPosition = lambda _point: SimpleNamespace(
            position=lambda: 25
        )
        client.isActiveWindow = lambda: True
        client.tabs.addTab(client.chat_tab, "Chat")
        client.tabs.setCurrentWidget(client.chat_tab)
        monkeypatch.setattr(
            client,
            "request",
            lambda method, path, payload=None: (
                calls.append((method, path, payload))
                or {"last_read_message_id": 12, "unread_count": 1}
            ),
        )

        client.update_chat_read_state()

        assert calls == [(
            "POST",
            "/api/chats/room-1/messages/read",
            {"message_id": 12},
        )]
        assert client.chat_read_boundary == 12
        assert client.chat_rooms_by_id["room-1"]["unread_count"] == 1
    finally:
        client.token = ""
        client.close()


def test_chat_desktop_notifications_respect_mute_and_setting(
    tmp_path, monkeypatch
):
    client = ServerClientWindow()
    notified = []
    sounds = []
    try:
        client.client_settings = ClientSettings(tmp_path / "settings.json")
        client.user = {"username": "reader"}
        client.chat_notification_message_ids = {"room-1": 10}
        monkeypatch.setattr(
            client,
            "show_desktop_chat_notification",
            lambda room: notified.append(room["id"]),
        )
        monkeypatch.setattr(
            client,
            "play_notification_sound",
            lambda **kwargs: sounds.append(kwargs),
        )
        client.process_chat_notification_updates([{
            "id": "room-1",
            "name": "Lab chat",
            "latest_message_id": 11,
            "latest_sender": "alice",
            "muted": False,
        }])
        assert notified == ["room-1"]
        assert sounds == [{"notification_type": "chat_messages"}]

        client.process_chat_notification_updates([{
            "id": "room-1",
            "name": "Lab chat",
            "latest_message_id": 12,
            "latest_sender": "alice",
            "muted": True,
        }])
        assert notified == ["room-1"]

        preferences = client.client_settings.get("notification_preferences")
        preferences["chat_messages"]["enabled"] = False
        client.client_settings.set("notification_preferences", preferences)
        client.process_chat_notification_updates([{
            "id": "room-1",
            "name": "Lab chat",
            "latest_message_id": 13,
            "latest_sender": "alice",
            "muted": False,
        }])
        assert notified == ["room-1"]
        assert sounds == [{"notification_type": "chat_messages"}]

        client.client_settings.set("desktop_notifications", False)
        client.process_chat_notification_updates([{
            "id": "room-1",
            "name": "Lab chat",
            "latest_message_id": 14,
            "latest_sender": "alice",
            "muted": False,
        }])
        assert notified == ["room-1"]
    finally:
        client.close()


def test_scheduled_chat_cards_use_compact_chat_style_and_cancel_action(
    monkeypatch,
):
    client = ServerClientWindow()
    canceled = []
    try:
        client.token = "session"
        monkeypatch.setattr(
            client,
            "request_list",
            lambda path: (
                [{
                    "id": "scheduled-1",
                    "room_name": "Lab chat",
                    "content": "Check the results",
                    "scheduled_at": "2026-12-24T10:00:00+00:00",
                }]
                if path == "/api/scheduled-messages" else []
            ),
        )
        monkeypatch.setattr(
            client, "cancel_scheduled_message", canceled.append
        )

        client.refresh_scheduled_chat_messages()

        item = client.chat_scheduled_list.item(0)
        card = client.chat_scheduled_list.itemWidget(item)
        title = next(
            label for label in card.findChildren(QLabel)
            if label.text() == "Lab chat"
        )
        cancel = next(
            button for button in card.findChildren(QPushButton)
            if button.text() == "Cancel"
        )
        assert "font-weight: 700" in title.styleSheet()
        cancel.click()
        assert canceled == ["scheduled-1"]
    finally:
        client.token = ""
        client.close()


def test_chat_initial_history_restores_last_read_position(monkeypatch):
    client = ServerClientWindow()
    try:
        client.show()
        client.stack.setCurrentWidget(client.workspace)
        if client.tabs.indexOf(client.chat_tab) < 0:
            client.tabs.addTab(client.chat_tab, "Chat")
        client.tabs.setCurrentWidget(client.chat_tab)
        room = {
            "id": "room-1",
            "name": "Lab chat",
            "is_public": False,
            "last_read_message_id": 40,
            "unread_count": 30,
        }
        client.token = "session"
        client.user = {"id": "reader"}
        client.chat_rooms_by_id = {"room-1": room}
        client.chat_read_boundary = 40
        client.chat_initial_history = True
        client.chat_last_id = 0
        monkeypatch.setattr(client, "selected_chat_id", lambda: "room-1")
        monkeypatch.setattr(
            client, "refresh_chat_invitations", lambda: None
        )
        monkeypatch.setattr(client, "refresh_chat_members", lambda: None)
        append_update_states = []
        append_chat_message = client.append_chat_message

        def append_with_update_guard(message, room_id):
            append_update_states.append(client._updating_chat_history)
            append_chat_message(message, room_id)

        monkeypatch.setattr(
            client, "append_chat_message", append_with_update_guard
        )
        messages = [
            {
                "id": message_id,
                "user_id": "alice",
                "username": "alice",
                "content": f"Message {message_id}",
                "created_at": (
                    datetime(2026, 1, 1, tzinfo=timezone.utc)
                    + timedelta(minutes=5 * message_id)
                ).isoformat(),
            }
            for message_id in range(1, 71)
        ]

        def request_list(path):
            if path == (
                "/api/chats/room-1/messages?after_id=0&limit=50"
            ):
                return messages
            if path == "/api/chats":
                return [room]
            raise AssertionError(f"Unexpected endpoint: {path}")

        monkeypatch.setattr(client, "request_list", request_list)
        client.refresh_chat_messages()
        APP.processEvents()

        scrollbar = client.chat_messages.verticalScrollBar()
        assert scrollbar.maximum() > 0
        assert 0 < scrollbar.value() < scrollbar.maximum()
        assert append_update_states and all(append_update_states)
    finally:
        client.token = ""
        client.close()


def test_chat_history_loading_waits_for_complete_initial_and_older_batches(
    monkeypatch,
):
    client = ServerClientWindow()
    initial_started = threading.Event()
    release_initial = threading.Event()
    older_started = threading.Event()
    release_older = threading.Event()
    room = {
        "id": "room-1",
        "name": "Lab chat",
        "is_public": False,
        "last_read_message_id": 0,
        "unread_count": 0,
    }
    initial_messages = [
        {
            "id": message_id,
            "user_id": "alice",
            "username": "alice",
            "content": f"Initial message {message_id}",
            "created_at": "2026-01-01T12:00:00+00:00",
            "attachments": [],
        }
        for message_id in (2, 3)
    ]
    try:
        client.user = {"id": "reader", "username": "reader"}
        client.chat_rooms_by_id = {"room-1": room}
        monkeypatch.setattr(client, "selected_chat_id", lambda: "room-1")
        monkeypatch.setattr(client, "refresh_chat_invitations", lambda: None)
        monkeypatch.setattr(client, "refresh_chat_members", lambda: None)
        monkeypatch.setattr(client, "refresh_chat_shared_side_tabs", lambda: None)
        client.stack.setCurrentWidget(client.workspace)
        if client.tabs.indexOf(client.chat_tab) < 0:
            client.tabs.addTab(client.chat_tab, "Chat")
        client.tabs.setCurrentWidget(client.chat_tab)
        client.token = "session"

        def request_list(path):
            if path == "/api/chats/room-1/messages?after_id=0&limit=50":
                initial_started.set()
                assert release_initial.wait(3)
                return initial_messages
            if path == "/api/chats/room-1/messages?before_id=2&limit=50":
                older_started.set()
                assert release_older.wait(3)
                return [{
                    "id": 1,
                    "user_id": "alice",
                    "username": "alice",
                    "content": "Earlier message",
                    "created_at": "2026-01-01T11:00:00+00:00",
                    "attachments": [],
                }]
            if path == "/api/chats":
                return [room]
            raise AssertionError(f"Unexpected endpoint: {path}")

        monkeypatch.setattr(client, "request_list", request_list)
        item = QListWidgetItem("Lab chat")
        item.setData(Qt.ItemDataRole.UserRole, "room-1")
        client.chat_rooms_list.blockSignals(True)
        client.chat_rooms_list.addItem(item)
        client.chat_rooms_list.setCurrentItem(item)
        client.chat_rooms_list.blockSignals(False)

        client.select_chat_room(item)
        assert initial_started.wait(1)
        assert not client.chat_initial_loading_overlay.isHidden()
        assert client.chat_messages.isHidden()
        initial_indicator_text = client.chat_initial_loading_overlay.label.text()
        QTest.qWait(350)
        assert (
            client.chat_initial_loading_overlay.label.text()
            != initial_indicator_text
        )
        release_initial.set()

        deadline = time.monotonic() + 3
        while (
            not client.chat_initial_loading_overlay.isHidden()
            and time.monotonic() < deadline
        ):
            QTest.qWait(10)
        assert client.chat_initial_loading_overlay.isHidden()
        assert not client.chat_messages.isHidden()
        assert all(
            f"Initial message {message_id}" in client.chat_messages.toPlainText()
            for message_id in (2, 3)
        )

        client.chat_history_exhausted = False
        original_text = client.chat_messages.toPlainText()
        client.load_older_chat_messages(asynchronous=True)
        assert older_started.wait(1)
        assert not client.chat_batch_loading_indicator.isHidden()
        assert client.chat_messages.toPlainText() == original_text
        batch_indicator_text = client.chat_batch_loading_indicator.label.text()
        QTest.qWait(350)
        assert (
            client.chat_batch_loading_indicator.label.text()
            != batch_indicator_text
        )
        release_older.set()

        deadline = time.monotonic() + 3
        while (
            not client.chat_batch_loading_indicator.isHidden()
            and time.monotonic() < deadline
        ):
            QTest.qWait(10)
        assert client.chat_batch_loading_indicator.isHidden()
        assert "Earlier message" in client.chat_messages.toPlainText()
    finally:
        release_initial.set()
        release_older.set()
        for worker in tuple(client._chat_history_workers):
            worker.wait(2000)
        client.token = ""
        client.close()


def test_chat_room_cards_show_mute_icon_and_duration_menu(monkeypatch):
    client = ServerClientWindow()
    request_calls = []
    try:
        client.token = "session"
        client.user = {
            "id": "reader",
            "username": "reader",
            "permissions": {"chat": {"read": True, "delete": False}},
        }
        room = {
            "id": "room-1",
            "name": "Lab chat",
            "is_public": False,
            "created_by": "alice",
            "unread_count": 0,
            "last_read_message_id": 3,
            "latest_message_id": 3,
            "latest_sender": "alice",
            "muted": True,
            "muted_until": None,
        }

        def request_list(path):
            if path == "/api/chats":
                return [room]
            if path in {"/api/chat-invitations", "/api/chat-invitations/outgoing",
                        "/api/chats/room-1/messages?after_id=0&limit=50",
                        "/api/chats/room-1/members"}:
                return []
            raise AssertionError(f"Unexpected request: {path}")

        monkeypatch.setattr(client, "request_list", request_list)
        client.refresh_chat_rooms()

        card = client.chat_rooms_list.itemWidget(
            client.chat_rooms_list.item(0)
        )
        assert client.chat_rooms_list.item(0).text() == ""
        assert card.select_button.text() == "Lab chat"
        assert card.objectName() == "chatRoomCard"
        assert card.property("selected") is True
        assert (
            f"background: {client.theme_colors()['panel_alt']};"
            in card.styleSheet()
        )
        assert "border: 2px solid" not in card.styleSheet()
        assert "border-radius: 8px" not in card.styleSheet()
        assert (
            card.row.alignment() & Qt.AlignmentFlag.AlignVCenter
        ) == Qt.AlignmentFlag.AlignVCenter
        assert client.chat_rooms_list.spacing() == 4
        assert "background: transparent" in card.select_button.styleSheet()
        assert client.chat_splitter.widget(1).minimumWidth() == 100
        assert client.chat_workspace_splitter.count() == 2
        assert client.chat_workspace_splitter.handleWidth() > 0
        assert client.chat_lists_tabs.cornerWidget() is None
        assert client.new_chat_button.text() == "Create chat"
        chats_rooms_layout = client.chats_list_container.widget().layout()
        assert (
            chats_rooms_layout.indexOf(client.chat_room_action_layout)
            == chats_rooms_layout.indexOf(client.new_chat_button) + 1
        )
        assert [
            client.chat_room_action_layout.itemAt(index).widget()
            for index in range(client.chat_room_action_layout.count())
        ] == [
            client.chat_configure_button,
            client.chat_archive_button,
            client.chat_delete_button,
        ]
        assert not client.chat_configure_button.isEnabled()
        assert client.chat_archive_button.isEnabled()
        assert client.chat_delete_button.isEnabled()
        assert client.chat_delete_button.text() == "Leave chat"
        client.chat_workspace_splitter.resize(1000, 600)
        client.chat_splitter.resize(800, 500)
        client.initialize_chat_splitters()
        outer_sizes = client.chat_workspace_splitter.sizes()
        member_sizes = client.chat_splitter.sizes()
        assert 0.22 <= outer_sizes[0] / sum(outer_sizes) <= 0.28
        assert 0.22 <= member_sizes[1] / sum(member_sizes) <= 0.28
        client.chat_splitter.setSizes([600, 200])
        custom_member_sizes = client.chat_splitter.sizes()
        client.initialize_chat_splitters()
        assert client.chat_splitter.sizes() == custom_member_sizes
        mute_button = client.chat_room_mute_buttons["room-1"]
        assert mute_button.objectName() == "chatMuteButton"
        assert not mute_button.icon().isNull()
        assert mute_button.iconSize() == QSize(24, 24)
        assert card.row.itemAt(card.row.count() - 1).widget() is mute_button
        assert mute_button.toolTip() == "Muted always"
        assert [action.text() for action in mute_button.menu().actions()] == [
            "Mute for 1 hour",
            "Mute for 1 day",
            "Mute for 1 week",
            "Mute always",
            "Unmute",
        ]
        assert client.chat_room_badges["room-1"].isHidden()
        assert card.contextMenuPolicy() == Qt.ContextMenuPolicy.CustomContextMenu
        assert (
            card.select_button.contextMenuPolicy()
            == Qt.ContextMenuPolicy.CustomContextMenu
        )
        shown_menus = []
        shown_actions = []
        monkeypatch.setattr(
            QMenu,
            "popup",
            lambda menu, _position: (
                shown_menus.append(
                    [action.text() for action in menu.actions()]
                ),
                shown_actions.extend(menu.actions()),
            ),
        )
        card.select_button.customContextMenuRequested.emit(QPoint(2, 2))
        assert shown_menus == [
            ["Configure chat…", "", "Archive chat", "", "Leave chat"]
        ]
        assert not shown_actions[0].isEnabled()
        assert shown_actions[2].isEnabled()
        assert shown_actions[4].isEnabled()
        room["unread_count"] = 2
        client.update_chat_unread_badges([room])
        room_badge = client.chat_room_badges["room-1"]
        sidebar_badge = client.online_nav_buttons["chat"].badge
        assert not room_badge.isHidden()
        assert room_badge.parentWidget() is card
        assert "background:" in room_badge.styleSheet()
        assert sidebar_badge is not None and not sidebar_badge.isHidden()
        assert sidebar_badge.parentWidget() is client.online_nav_buttons["chat"]
        archived_room = {**room, "unread_count": 0, "mention_count": 0}
        client.update_chat_unread_badges(
            [archived_room], active_rooms=[room]
        )
        assert room_badge.isHidden()
        assert not sidebar_badge.isHidden()

        monkeypatch.setattr(
            client,
            "request",
            lambda method, path, payload=None: request_calls.append(
                (method, path, payload)
            ),
        )
        monkeypatch.setattr(client, "refresh_chat_rooms", lambda: None)
        shown_actions[2].trigger()
        assert request_calls == [
            ("PUT", "/api/chats/room-1/archive", {"archived": True})
        ]
        request_calls.clear()
        mute_button.menu().actions()[2].trigger()
        assert request_calls == [
            ("POST", "/api/chats/room-1/mute", {"duration": "1w"})
        ]
        client.toggle_chat_archive_view()
        assert client.showing_archived_chats is True
        assert client.chat_archive_mode_button.text() == "Back to chats"
        assert client.new_chat_button.isHidden()
        client.toggle_chat_archive_view()
        assert client.showing_archived_chats is False
        assert client.chat_archive_mode_button.text() == "Archived chats"
        assert not client.new_chat_button.isHidden()
        assert client.chat_send_button.menu() is None
        assert (
            client.chat_send_button.contextMenuPolicy()
            == Qt.ContextMenuPolicy.CustomContextMenu
        )
    finally:
        client.token = ""
        client.close()


def test_chat_room_action_buttons_follow_selected_room_permissions():
    client = ServerClientWindow()
    try:
        client.user = {
            "id": "owner",
            "role": "user",
            "permissions": {"chat": {"read": True, "delete": False}},
        }
        rooms = {
            "owned": {
                "id": "owned",
                "name": "Owned",
                "is_public": False,
                "created_by": "owner",
            },
            "member": {
                "id": "member",
                "name": "Member",
                "is_public": False,
                "created_by": "someone-else",
                "archived": True,
            },
            "public": {
                "id": "public",
                "name": "Public",
                "is_public": True,
                "created_by": "someone-else",
            },
        }
        client.chat_rooms_by_id = rooms
        client.chat_rooms_list.blockSignals(True)
        items = {}
        for room_id, room in rooms.items():
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, room_id)
            client.chat_rooms_list.addItem(item)
            items[room_id] = item

        for room_id in ("owned", "member", "public"):
            client.chat_rooms_list.setCurrentItem(items[room_id])
            client.configure_chat_room_controls([])
            assert client.chat_archive_button.isEnabled()

            if room_id == "owned":
                assert client.chat_configure_button.isEnabled()
                assert not client.chat_delete_button.isEnabled()
                assert client.chat_delete_button.text() == "Delete chat"
            elif room_id == "member":
                assert not client.chat_configure_button.isEnabled()
                assert client.chat_archive_button.text() == "Unarchive chat"
                assert client.chat_delete_button.isEnabled()
                assert client.chat_delete_button.text() == "Leave chat"
            else:
                assert not client.chat_configure_button.isEnabled()
                assert not client.chat_delete_button.isEnabled()

        client.chat_rooms_list.blockSignals(False)
    finally:
        client.close()


def test_chat_history_window_keeps_newest_and_nearby_batches(monkeypatch):
    client = ServerClientWindow()
    try:
        page_text = {
            sequence: f"batch-{sequence}"
            for sequence in range(4, -1, -1)
        }
        client.chat_messages.setPlainText("\n".join(page_text.values()))
        positions = {}
        for sequence, text in page_text.items():
            cursor = client.chat_messages.document().find(text)
            positions[sequence] = cursor.selectionStart()
        client.chat_message_positions = [
            (sequence, positions[sequence])
            for sequence in range(4, -1, -1)
        ]
        client.chat_message_rows = {
            sequence: index
            for index, sequence in enumerate(range(4, -1, -1))
        }
        client.chat_mention_positions = []
        client.chat_message_count = 5
        client.chat_history_pages = {}
        for sequence in range(5):
            start = positions[sequence]
            end = (
                positions[sequence - 1]
                if sequence > 0
                else client.chat_messages.document().characterCount() - 1
            )
            client.chat_history_pages[sequence] = {
                "start": start,
                "end": end,
                "message_ids": [sequence],
                "attachment_ids": [],
                "min_id": sequence,
                "max_id": sequence,
                "loaded": True,
            }
        monkeypatch.setattr(
            client, "capture_chat_scroll_anchor", lambda: (3, 0)
        )

        client.update_chat_history_window()

        assert {
            sequence
            for sequence, page in client.chat_history_pages.items()
            if page["loaded"]
        } == {0, 2, 3, 4}
        assert client.chat_history_pages[0]["loaded"]
        assert client.chat_message_count == 4
        assert "batch-1" not in client.chat_messages.toPlainText()
        assert all(
            f"batch-{sequence}" in client.chat_messages.toPlainText()
            for sequence in (0, 2, 3, 4)
        )
    finally:
        client.close()


def test_chat_history_page_insertion_preserves_message_positions(monkeypatch):
    client = ServerClientWindow()
    try:
        client.chat_messages.setPlainText("batch-3\nbatch-0")
        document = client.chat_messages.document()
        newest_start = document.find("batch-0").selectionStart()
        client.chat_message_positions = [(3, 0), (0, newest_start)]
        client.chat_message_count = 2
        client.chat_history_pages = {
            3: {
                "start": 0,
                "end": newest_start,
                "message_ids": [3],
                "attachment_ids": [],
                "min_id": 30,
                "max_id": 30,
                "loaded": True,
            },
            0: {
                "start": newest_start,
                "end": document.characterCount() - 1,
                "message_ids": [0],
                "attachment_ids": [],
                "min_id": 0,
                "max_id": 0,
                "loaded": True,
            },
        }

        def append_message(message, _room_id):
            cursor = QTextCursor(document)
            cursor.movePosition(QTextCursor.MoveOperation.End)
            position = cursor.position()
            cursor.insertText(message["content"])
            client.chat_message_positions.append(
                (int(message["id"]), position)
            )
            client.chat_message_count += 1
            client._last_shown_message_id = int(message["id"])

        monkeypatch.setattr(client, "append_chat_message", append_message)
        client._insert_chat_messages_page(
            [{"id": 20, "content": "batch-2\n"}],
            "room-1",
            newest_start,
            2,
        )

        assert client.chat_messages.toPlainText() == (
            "batch-3\nbatch-2\nbatch-0"
        )
        assert client.chat_history_pages[2]["loaded"]
        assert client.chat_message_positions == [
            (3, 0),
            (20, newest_start),
            (0, newest_start + len("batch-2\n")),
        ]
    finally:
        client.close()


def test_chat_history_reloads_newer_page_into_gap(monkeypatch):
    client = ServerClientWindow()
    try:
        client.token = "session"
        monkeypatch.setattr(client, "selected_chat_id", lambda: "room-1")
        monkeypatch.setattr(
            client,
            "capture_chat_scroll_anchor",
            lambda: (20, 0),
        )
        client.chat_messages.setPlainText("batch-2\nbatch-0")
        document = client.chat_messages.document()
        newest_start = document.find("batch-0").selectionStart()
        client.chat_message_positions = [(20, 0), (40, newest_start)]
        client.chat_message_count = 2
        client.chat_last_id = 40
        client.chat_history_pages = {
            2: {
                "start": 0,
                "end": newest_start,
                "message_ids": [20],
                "attachment_ids": [],
                "min_id": 20,
                "max_id": 20,
                "loaded": True,
            },
            0: {
                "start": newest_start,
                "end": document.characterCount() - 1,
                "message_ids": [40],
                "attachment_ids": [],
                "min_id": 40,
                "max_id": 40,
                "loaded": True,
            },
        }

        def append_message(message, _room_id):
            cursor = QTextCursor(document)
            cursor.movePosition(QTextCursor.MoveOperation.End)
            position = cursor.position()
            cursor.insertText(message["content"])
            message_id = int(message["id"])
            client.chat_message_positions.append((message_id, position))
            client.chat_message_count += 1
            client._last_shown_message_id = message_id

        monkeypatch.setattr(client, "append_chat_message", append_message)
        requests = []
        monkeypatch.setattr(
            client,
            "request_list",
            lambda path: requests.append(path) or [{
                "id": 30,
                "content": "batch-1\n",
            }],
        )

        client.load_newer_chat_messages(2)

        assert requests == [
            "/api/chats/room-1/messages"
            "?after_id=20&before_id=40&limit=50"
        ]
        assert client.chat_messages.toPlainText() == (
            "batch-2\nbatch-1\nbatch-0"
        )
        assert client.chat_history_pages[1]["loaded"]
        assert client.chat_last_id == 40
    finally:
        client.token = ""
        client.close()


def test_chat_room_select_button_does_not_pass_checked_state_as_item(monkeypatch):
    client = ServerClientWindow()
    client.token = "session"
    client.user = {"id": "alice-id", "permissions": default_user_permissions()}

    def request_list(path):
        if path == "/api/chats":
            return [
                {
                    "id": "room-1",
                    "name": "First",
                    "is_public": False,
                    "created_by": "alice-id",
                    "unread_count": 0,
                },
                {
                    "id": "room-2",
                    "name": "Second",
                    "is_public": False,
                    "created_by": "alice-id",
                    "unread_count": 0,
                },
            ]
        if path == "/api/chat-invitations":
            return []
        if path == "/api/chat-invitations/outgoing":
            return []
        if path.endswith("/members") or "/messages?after_id=" in path:
            return []
        raise AssertionError(f"Unexpected endpoint: {path}")

    monkeypatch.setattr(client, "request_list", request_list)
    try:
        client.refresh_chat_rooms()
        second = client.chat_rooms_list.item(1)
        row_widget = client.chat_rooms_list.itemWidget(second)
        row_widget.select_button.click()
        assert client.selected_chat_id() == "room-2"
    finally:
        client.token = ""
        client.close()


def test_leaving_private_chat_confirms_then_removes_member(monkeypatch):
    client = ServerClientWindow()
    request_calls = []
    refreshes = []
    try:
        client.token = "session"
        client.user = {
            "id": "reader",
            "permissions": {"chat": {"read": True}},
        }
        client.chat_rooms_by_id = {
            "room-1": {"id": "room-1", "created_by": "alice"}
        }
        monkeypatch.setattr(
            QMessageBox,
            "question",
            lambda *_args: QMessageBox.StandardButton.No,
        )
        monkeypatch.setattr(
            client,
            "request",
            lambda method, path, payload=None: request_calls.append(
                (method, path, payload)
            ),
        )
        monkeypatch.setattr(
            client, "refresh_chat_rooms", lambda: refreshes.append(True)
        )

        client.remove_chat_from_list("room-1")
        assert not request_calls
        assert not refreshes

        monkeypatch.setattr(
            QMessageBox,
            "question",
            lambda *_args: QMessageBox.StandardButton.Yes,
        )
        client.remove_chat_from_list("room-1")

        assert request_calls == [
            ("POST", "/api/chats/room-1/leave", None)
        ]
        assert refreshes == [True]
    finally:
        client.token = ""
        client.close()


def test_deleting_private_chat_refreshes_invitation_lists(monkeypatch):
    client = ServerClientWindow()
    request_calls = []
    refreshes = []
    try:
        client.token = "session"
        client.user = {
            "id": "owner",
            "permissions": {"chat": {"delete": True}},
        }
        client.chat_rooms_by_id = {
            "room-1": {
                "id": "room-1",
                "created_by": "owner",
                "is_public": False,
            }
        }
        monkeypatch.setattr(
            QMessageBox,
            "question",
            lambda *_args: QMessageBox.StandardButton.Yes,
        )
        monkeypatch.setattr(
            client,
            "request",
            lambda method, path, payload=None: request_calls.append(
                (method, path, payload)
            ),
        )
        monkeypatch.setattr(
            client,
            "refresh_chat_invitations",
            lambda: refreshes.append("invitations"),
        )
        monkeypatch.setattr(
            client,
            "refresh_chat_rooms",
            lambda: refreshes.append("rooms"),
        )

        client.remove_chat_from_list("room-1")

        assert request_calls == [
            ("DELETE", "/api/chats/room-1", None)
        ]
        assert refreshes == ["invitations", "rooms"]
    finally:
        client.token = ""
        client.close()


def test_accepting_chat_invite_posts_room_id_and_refreshes_rooms(monkeypatch):
    client = ServerClientWindow()
    calls = []
    try:
        client.token = "session"
        client.user = {"id": "reader", "username": "reader"}
        monkeypatch.setattr(
            client,
            "request",
            lambda method, path, payload=None: calls.append(
                (method, path, payload)
            ),
        )
        refreshed = []
        monkeypatch.setattr(
            client, "refresh_chat_invitations", lambda: refreshed.append("invites")
        )
        monkeypatch.setattr(
            client, "refresh_chat_rooms", lambda: refreshed.append("rooms")
        )

        client.respond_to_chat_invitation("room/with space", True)

        assert calls == [(
            "POST",
            "/api/chat-invitations/room%2Fwith%20space/accept",
            None,
        )]
        assert refreshed == ["invites", "rooms"]
    finally:
        client.token = ""
        client.close()


def test_chat_cards_mark_rooms_user_can_manage_and_configure_button_disables(
    monkeypatch,
):
    client = ServerClientWindow()
    try:
        client.token = "session"
        client.user = {"id": "owner", "username": "owner"}
        room = {
            "id": "room-1",
            "name": "Owned chat",
            "is_public": False,
            "created_by": "owner",
            "unread_count": 0,
            "last_read_message_id": 0,
            "latest_message_id": 0,
            "muted": False,
            "muted_until": None,
        }

        def request_list(path):
            if path == "/api/chats":
                return [room]
            if path in {
                "/api/chat-invitations",
                "/api/chat-invitations/outgoing",
                "/api/chats/room-1/messages?after_id=0&limit=50",
                "/api/chats/room-1/members",
            }:
                return []
            raise AssertionError(f"Unexpected request: {path}")

        monkeypatch.setattr(client, "request_list", request_list)
        client.refresh_chat_rooms()
        card = client.chat_rooms_list.itemWidget(client.chat_rooms_list.item(0))

        assert card.findChild(QToolButton, "chatControlMarker").text() == "★"
        assert client.chat_configure_button.isEnabled()
        client.user = {"id": "other", "username": "other"}
        client.configure_chat_room_controls([])
        assert not client.chat_configure_button.isEnabled()
    finally:
        client.token = ""
        client.close()


def test_table_export_includes_rich_text_cell_contents(tmp_path, monkeypatch):
    table = QTableWidget(1, 2)
    table.setHorizontalHeaderLabels(["User", "Message"])
    table.setItem(0, 0, QTableWidgetItem("alice"))
    message = QLabel('<a href="labmanager://reference/reagent/7">Salt</a>')
    message.setTextFormat(Qt.TextFormat.RichText)
    table.setCellWidget(0, 1, message)
    parent = QDialog()
    layout = QFormLayout(parent)
    button = add_table_export_button(parent, layout, table, "Messages")
    assert button.text() == "↓"
    assert "menu-indicator { image: none" in button.styleSheet()
    assert [action.text() for action in button.menu().actions()] == [
        "Export JSON…",
        "Save as PDF…",
        "Print…",
    ]
    destination = tmp_path / "messages.json"
    monkeypatch.setattr(
        "lab_manager.widgets.QFileDialog.getSaveFileName",
        lambda *_args, **_kwargs: (str(destination), "JSON files (*.json)"),
    )
    try:
        button.menu().actions()[0].trigger()
        assert json.loads(destination.read_text(encoding="utf-8")) == [
            {"User": "alice", "Message": "Salt"}
        ]
    finally:
        parent.close()


def test_record_export_menu_includes_print():
    parent = QDialog()
    layout = QHBoxLayout(parent)
    button = add_record_export_button(
        parent, layout, "Sample record", lambda: {"name": "Sample"}
    )
    try:
        assert [action.text() for action in button.menu().actions()] == [
            "Export JSON…",
            "Save as PDF…",
            "Print…",
        ]
    finally:
        parent.close()


def test_root_manager_can_grant_scoped_manager_permissions():
    dialog = UserDialog(
        None,
        [
            {"id": "user-template", "name": "User scope", "role": "user",
             "permissions": empty_user_permissions()},
            {"id": "manager-template", "name": "Manager scope", "role": "manager",
             "permissions": empty_user_permissions()},
        ],
        allow_manager=True,
        permission_ceiling=None,
    )
    try:
        user_areas = {
            dialog.permission_grid.item(row, 0).text()
            for row in range(dialog.permission_grid.rowCount())
        }
        assert "User management" not in user_areas
        assert dialog.role.findData("manager") >= 0
        dialog.role.setCurrentIndex(dialog.role.findData("manager"))
        assert dialog.template.findData("manager-template") >= 0
        assert dialog.template.findData("user-template") < 0
        assert dialog.permission_grid.cells[("reagent", "read")].isEnabled()
        manager_areas = {
            dialog.permission_grid.item(row, 0).text()
            for row in range(dialog.permission_grid.rowCount())
        }
        assert "User management" in manager_areas
        assert dialog.permission_grid.horizontalHeaderItem(0).text() == "Area"
        assert all(
            dialog.permission_grid.horizontalHeaderItem(column) is not None
            and dialog.permission_grid.horizontalHeaderItem(column).text() != "Admin"
            for column in range(dialog.permission_grid.columnCount())
        )
    finally:
        dialog.close()


def test_permission_templates_actions_below_list_and_area_column_fits():
    client = ServerClientWindow()
    user_grid = PermissionGrid(role="user")
    manager_grid = PermissionGrid(role="manager")
    editor = PermissionTemplateEditorDialog(
        None, client, allow_manager=True
    )
    try:
        user_areas = {
            user_grid.item(row, 0).text() for row in range(user_grid.rowCount())
        }
        manager_areas = {
            manager_grid.item(row, 0).text()
            for row in range(manager_grid.rowCount())
        }
        assert "User management" not in user_areas
        assert "User management" in manager_areas
        assert manager_grid.horizontalHeader().sectionResizeMode(0) == (
            QHeaderView.ResizeMode.ResizeToContents
        )
        longest_area = max(manager_areas, key=len)
        assert manager_grid.columnWidth(0) >= (
            manager_grid.fontMetrics().horizontalAdvance(longest_area)
        )

        list_layout = client.permission_template_list.parentWidget().layout()
        list_index = list_layout.indexOf(client.permission_template_list)
        create_index = list_layout.indexOf(client.create_permission_template_button)
        edit_index = list_layout.indexOf(client.edit_permission_template_button)
        delete_index = list_layout.indexOf(client.delete_permission_template_button)
        assert list_index < create_index < edit_index < delete_index

        assert all(
            "User management" != editor.permission_grid.item(row, 0).text()
            for row in range(editor.permission_grid.rowCount())
        )
        editor.role.setCurrentIndex(editor.role.findData("manager"))
        assert any(
            editor.permission_grid.item(row, 0).text() == "User management"
            for row in range(editor.permission_grid.rowCount())
        )
    finally:
        client.close()
        user_grid.close()
        manager_grid.close()
        editor.close()


def test_permission_rules_preserve_dependencies_and_reuse_rule_sets():
    client = ServerClientWindow()
    grid = PermissionGrid(empty_user_permissions(), role="user")
    source_permissions = empty_user_permissions()
    source_permissions["reagent"]["read"] = True
    source_permissions["reagent"]["edit"] = True
    editor = PermissionTemplateEditorDialog(
        None,
        client,
        available_templates=[{
            "id": "buffer-access",
            "name": "Buffer access",
            "role": "user",
            "permissions": source_permissions,
        }],
    )
    chat_editor = ChatPermissionTemplateEditorDialog(None, client)
    try:
        edit = grid.cells[("reagent", "edit")]
        read = grid.cells[("reagent", "read")]
        history = grid.cells[("reagent", "history")]
        revert = grid.cells[("reagent", "revert")]
        link = grid.cells[("reagent", "link")]
        assert ("inventory", "revert") not in grid.cells
        assert grid.horizontalHeaderItem(
            PermissionGrid.ACTION_COLUMNS["link"]
        ).text() == "Link"
        assert grid.horizontalHeaderItem(
            PermissionGrid.ACTION_COLUMNS["revert"]
        ).text() == "Revert"
        revert.setChecked(True)
        assert edit.isChecked() and history.isChecked() and read.isChecked()
        history.setChecked(False)
        assert not revert.isChecked()
        link.setChecked(True)
        assert read.isChecked()
        edit.setChecked(True)
        assert read.isChecked()
        read.setChecked(False)
        assert not edit.isChecked()
        assert not link.isChecked()

        assert editor.preset.itemText(0) == "Custom"
        assert editor.preset.findData("none") >= 0
        assert editor.preset.findData("read_only") >= 0
        assert editor.preset.findData("full_control") >= 0
        assert editor.preset.findData("template:buffer-access") >= 0
        editor.preset.setCurrentIndex(editor.preset.findData("full_control"))
        assert editor.permission_grid.cells[("reagent", "edit")].isChecked()
        editor.preset.setCurrentIndex(editor.preset.findData("none"))
        assert not editor.permission_grid.cells[("reagent", "read")].isChecked()
        editor.preset.setCurrentIndex(editor.preset.findData("template:buffer-access"))
        assert editor.permission_grid.cells[("reagent", "edit")].isChecked()
        assert editor.permission_grid.cells[("reagent", "read")].isChecked()

        chat_editor.can_link.setChecked(True)
        assert chat_editor.can_send.isChecked()
        chat_editor.can_send.setChecked(False)
        assert not chat_editor.can_link.isChecked()
        chat_editor.can_manage_members.setChecked(True)
        assert chat_editor.can_invite.isChecked()
    finally:
        client.close()
        grid.close()
        editor.close()
        chat_editor.close()


def test_saved_history_version_opens_in_read_only_item_view():
    client = ServerClientWindow()
    captured = {}

    class ViewDialog:
        def setWindowTitle(self, title):
            captured["title"] = title

        def exec(self):
            captured["opened"] = True

    snapshot = {
        "id": 13,
        "name": "Historical mix",
        "components": [{
            "component_type": "reagent",
            "component_id": 4,
            "quantity": 2,
            "unit": "g",
        }],
    }

    def make_editor(kind, record, read_only=False):
        captured.update(kind=kind, record=record, read_only=read_only)
        return ViewDialog()

    client.make_editor = make_editor
    try:
        client.open_saved_record_version("mixture", snapshot, "3")
        assert captured["kind"] == "mixture"
        assert captured["record"]["entity"] == snapshot
        assert captured["record"]["components"] == snapshot["components"]
        assert captured["read_only"] is True
        assert captured["title"] == "Historical mix — Mixture version 3"
        assert captured["opened"] is True
    finally:
        client.close()


def test_local_history_double_click_opens_a_saved_item_view(monkeypatch):
    database = Database(":memory:")
    reagent_id = database.execute(
        "INSERT INTO reagents (name) VALUES ('Historical reagent')"
    ).lastrowid
    snapshot = {"id": reagent_id, "name": "Historical reagent", "formula": "A"}
    database.execute(
        "INSERT INTO reagent_versions "
        "(reagent_id, version, snapshot_json, created_by) "
        "VALUES (?, 2, ?, ?)",
        (reagent_id, json.dumps(snapshot), "editor"),
    )
    opened = {}

    class HistoricalView:
        def __init__(
            self, _database, kind, entity_id, *, snapshot, version_label
        ):
            opened.update(
                kind=kind, entity_id=entity_id,
                snapshot=snapshot, version=version_label,
            )

        def exec(self):
            opened["viewed"] = True

    monkeypatch.setattr(
        "lab_manager.pages.EntityDetailsDialog", HistoricalView
    )
    dialog = VersionHistoryDialog(
        database, "reagent", reagent_id, "Historical reagent",
        database.fetchall(
            "SELECT version, snapshot_json, created_at, created_by "
            "FROM reagent_versions WHERE reagent_id=?",
            (reagent_id,),
        ),
    )
    try:
        assert dialog.table.horizontalHeaderItem(2).text() == "Edited by"
        assert dialog.table.item(0, 2).text() == "editor"
        dialog.table.selectRow(0)
        dialog.table.doubleClicked.emit(dialog.table.model().index(0, 0))
        assert opened == {
            "kind": "reagent",
            "entity_id": reagent_id,
            "snapshot": snapshot,
            "version": "2",
            "viewed": True,
        }
    finally:
        dialog.close()
        database.close()


def test_server_configuration_opens_as_main_tab(monkeypatch):
    client = ServerClientWindow()
    try:
        client.user = {"role": "manager", "manager_id": None}
        client.stack.setCurrentWidget(client.workspace)
        client.manager_sidebar.show()
        client.user_sidebar.hide()
        client.show()
        APP.processEvents()
        assert client.server_config_dialog.isHidden()
        monkeypatch.setattr(
            client, "has_admin_action", lambda *_args: True
        )
        monkeypatch.setattr(client, "load_settings", lambda: None)
        monkeypatch.setattr(
            QDialog,
            "exec",
            lambda _dialog: pytest.fail("Server config should not open a dialog"),
        )
        client.open_server_configuration()
        APP.processEvents()
        assert client.tabs.currentWidget() is client.server_config_dialog
        assert not client.server_config_dialog.isHidden()
        assert client.tabs.tabText(client.tabs.currentIndex()) == (
            "Server configuration"
        )
        assert [
            client.server_config_tabs.tabText(index)
            for index in range(client.server_config_tabs.count())
        ] == ["General", "Telegram"]
        telegram_index = next(
            index
            for index in range(client.server_config_tabs.count())
            if client.server_config_tabs.tabText(index) == "Telegram"
        )
        telegram_page = client.server_config_tabs.widget(telegram_index)
        assert telegram_page is not None
        assert telegram_page.isAncestorOf(client.telegram_bot_token)
        assert "@BotFather" in client.telegram_bot_walkthrough.text()
        assert not telegram_page.findChild(QPushButton, "telegramBotTest")
        for control in client.manager_sidebar_controls:
            if not control.isHidden():
                position = control.mapTo(client.manager_sidebar, QPoint(0, 0))
                assert position.y() >= 0
                assert position.y() + control.height() <= (
                    client.manager_sidebar.height()
                )
        assert not client.manager_server_config_button.isHidden()
        assert client.manager_settings_tabs.indexOf(
            client.server_config_dialog
        ) == -1
        assert not any(
            button.isChecked()
            for button in client.manager_nav_group.buttons()
        )
        assert not client.manager_sidebar_settings_button.isChecked()
        assert client.manager_server_config_button.icon().cacheKey() != (
            client.manager_sidebar_settings_button.icon().cacheKey()
        )
    finally:
        client.server_config_dialog.close()
        client.close()


def test_telegram_bot_config_replaces_test_button_with_setup_walkthrough():
    client = ServerClientWindow()
    try:
        walkthrough = client.telegram_bot_walkthrough.text()
        for expected in (
            "/newbot",
            "unique username",
            "ending in",
            "Keep it private",
            "Connect",
            "Sticker packs",
            "Telegram URL",
        ):
            assert expected in walkthrough
        assert not hasattr(client, "telegram_bot_test_button")
        assert not hasattr(client, "test_telegram_bot_connection")
    finally:
        client.close()


def test_telegram_bot_connect_saves_token_and_shows_bot_card(monkeypatch):
    client = ServerClientWindow()
    token = "12345:telegram-secret"
    calls = []
    try:
        monkeypatch.setattr(
            client,
            "has_admin_action",
            lambda action, permission: (
                action == "manage_settings" and permission == "edit"
            ),
        )

        def request(method, path, payload=None):
            calls.append((method, path, payload))
            return {
                "connected": True,
                "username": "lab_sticker_bot",
                "configured": True,
            }

        monkeypatch.setattr(client, "request", request)
        client.telegram_bot_token.setText(token)
        assert client.telegram_bot_connect_button.isEnabled()
        client.telegram_bot_connect_button.click()

        assert calls == [(
            "POST",
            "/manager/settings/telegram/connect",
            {"token": token},
        )]
        assert client.telegram_bot_token.text() == ""
        assert client.telegram_bot_token.placeholderText() == (
            "Configured — leave blank to keep"
        )
        assert not client.telegram_bot_card.isHidden()
        assert client.telegram_bot_card_status.text() == (
            "Connected as @lab_sticker_bot · token stored securely"
        )
        assert token not in client.telegram_bot_card_status.text()
        assert not client.telegram_bot_connect_button.isEnabled()
    finally:
        client.close()


def test_saved_telegram_bot_is_shown_as_a_secret_free_card(monkeypatch):
    client = ServerClientWindow()
    try:
        monkeypatch.setattr(
            client,
            "request",
            lambda _method, _path: {
                "telegram_bot_token_configured": True,
                "telegram_bot_username": "lab_sticker_bot",
            },
        )
        client.load_settings()

        assert not client.telegram_bot_card.isHidden()
        assert client.telegram_bot_card_status.text() == (
            "Connected as @lab_sticker_bot · token stored securely"
        )
        assert client.telegram_bot_token.text() == ""
        assert "telegram-secret" not in client.telegram_bot_card_status.text()
    finally:
        client.close()


def test_saving_server_settings_preserves_telegram_bot_identity(monkeypatch):
    client = ServerClientWindow()
    token = "12345:telegram-secret"
    try:
        monkeypatch.setattr(
            client,
            "has_admin_action",
            lambda action, permission: (
                action == "manage_settings" and permission == "edit"
            ),
        )

        def request(method, path, payload=None):
            if path == "/manager/settings/telegram/connect":
                return {
                    "connected": True,
                    "username": "lab_sticker_bot",
                    "configured": True,
                }
            if method == "PUT" and path == "/manager/settings":
                return {
                    "telegram_bot_token_configured": True,
                    "telegram_bot_username": "lab_sticker_bot",
                }
            raise AssertionError(f"Unexpected request: {method} {path}")

        monkeypatch.setattr(client, "request", request)
        monkeypatch.setattr(client, "refresh_tracking", lambda: None)
        client.telegram_bot_token.setText(token)
        client.connect_telegram_bot()
        client.save_settings()

        assert not client.telegram_bot_card.isHidden()
        assert client.telegram_bot_card_status.text() == (
            "Connected as @lab_sticker_bot · token stored securely"
        )
        assert client.telegram_bot_status.text() == (
            "Connected to Telegram bot @lab_sticker_bot."
        )
        assert token not in client.telegram_bot_card_status.text()
    finally:
        client.close()


def test_online_user_workspace_uses_offline_style_sidebar(monkeypatch):
    client = ServerClientWindow()
    try:
        client.server.setText("https://lab.example.org")
        client.username.setText("alice")
        client.password.setText("password")
        client.show()
        APP.processEvents()

        def request(method, path, payload=None):
            if method == "POST" and path == "/auth/login":
                return {
                    "access_token": "test-token",
                    "user": {
                        "id": "alice-id",
                        "username": "alice",
                        "role": "user",
                        "permissions": default_user_permissions(),
                    },
                }
            if path == "/api/users/presence":
                return [{
                    "id": "alice-id",
                    "username": "alice",
                    "role": "user",
                    "presence": "online",
                }]
            if path == "/auth/chat-preferences":
                return {"auto_accept_invites": False}
            if path.startswith("/api/lab/") or path in {
                "/api/chats", "/api/chat-invitations",
                "/api/chat-invitations/outgoing", "/auth/logout",
            }:
                return []
            raise AssertionError(f"Unexpected request: {method} {path}")

        monkeypatch.setattr(client, "request", request)
        client.login()

        assert isinstance(client.role_client, OnlineUserClient)
        assert client.stack.currentWidget() is client.workspace
        assert client.user_sidebar.isVisible()
        assert client.manager_header.isHidden()
        assert client.tabs.tabBar().isHidden()
        assert not client.online_nav_buttons["downloads"].isHidden()
        assert not client.online_nav_buttons["chat"].isHidden()
        assert list(client.online_nav_buttons) == [
            "records", "chat",
            "downloads", "time_tools", "archived", "trash",
        ]
        assert client.user_sidebar_navigation_scroll.widget() is not None
        assert client.sidebar_settings_button.isVisible()
        assert client.sidebar_logout_button.text() == "Log out"
        assert client.presence_count_label.text() == "Online 1"
        client.navigate_online_section("records")
        assert client.entity_type.isVisible()
        client.entity_type.setCurrentIndex(
            client.entity_type.findData("compound")
        )
        assert client.compound_filters.isVisible()
        client.entity_type.setCurrentIndex(
            client.entity_type.findData("protocol")
        )
        assert client.create_record_button.isVisible()
    finally:
        client.token = ""
        client.close()


def test_online_window_applies_saved_fullscreen_preference(tmp_path):
    client = ServerClientWindow()
    try:
        client.client_settings = ClientSettings(tmp_path / "settings.json")
        client.client_settings.set("fullscreen", True)
        client.show()
        APP.processEvents()
        assert client.isFullScreen()
    finally:
        client.showNormal()
        client.close()


def test_saved_server_delete_button_only_shows_on_hover():
    row = SavedServerMenuRow("Lab server (https://lab.example.org)")
    try:
        assert row.delete_button.text() == ""
        assert row.delete_button.isEnabled() is False
        assert row.delete_button.width() == 22
        assert row.delete_button.objectName() == "danger"
        row.enterEvent(QEnterEvent(QPointF(), QPointF(), QPointF()))
        assert row.delete_button.text() == "✕"
        assert row.delete_button.isEnabled() is True
        row.leaveEvent(QEvent(QEvent.Type.Leave))
        assert row.delete_button.text() == ""
        assert row.delete_button.isEnabled() is False
    finally:
        row.deleteLater()


def test_main_window_smoke():
    app = APP
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "smoke.sqlite3"))
        themes = ThemeManager(
            app, settings_path=Path(directory) / "client-settings.json"
        )
        themes.apply_saved_theme()
        database.actor_id = "offline"
        trashed_id = database.execute(
            "INSERT INTO reagents (name) VALUES ('Offline trash item')"
        ).lastrowid
        database.trash_entity("reagent", trashed_id, "offline")
        window = MainWindow(database, themes)
        window.show()
        app.processEvents()
        assert window.windowTitle() == "LabManager"
        assert isinstance(window, OfflineClientWindow)
        assert window.stack.currentWidget() is window.workspace
        assert [window.tabs.tabText(i) for i in range(window.tabs.count())] == [
            "Compounds", "Statistics", "Time tools",
            "Archived", "Trash", "Settings",
        ]
        assert window.records.rowCount() == 0
        assert window.trash.rowCount() == 1
        assert [
            key for key, button in window.manager_nav_buttons.items()
            if not button.isHidden()
        ] == [
            "compounds", "protocols", "inventory", "journal",
            "statistics", "time_tools", "archived", "trash",
        ]
        window.request(
            "POST", f"/manager/trash/reagent/{trashed_id}/restore"
        )
        window.refresh_trash()
        assert database.fetchone(
            "SELECT archived FROM reagents WHERE id=?", (trashed_id,)
        )["archived"] == 0
        window.close()
        database.close()


def test_offline_settings_opens_as_workspace_page(tmp_path):
    database = Database(tmp_path / "offline-settings-page.sqlite3")
    themes = ThemeManager(APP, settings_path=tmp_path / "settings-page.json")
    themes.apply_saved_theme()
    window = OfflineClientWindow(database, themes)
    try:
        window.navigate_manager_section("time_tools")
        previous_page = window.tabs.currentWidget()
        window.manager_sidebar_settings_button.click()

        assert window.tabs.currentWidget() is window.settings_tab
        assert window.manager_sidebar_settings_button.isChecked()
        window.close_manager_settings()
        assert window.tabs.currentWidget() is window.data_tab
        assert previous_page is window.time_tools_tab
        assert not window.manager_sidebar_settings_button.isChecked()
    finally:
        window.close()


def test_offline_shortcuts_hide_chat_actions_and_preserve_saved_values(
    tmp_path,
):
    database = Database(tmp_path / "offline-shortcuts.sqlite3")
    themes = ThemeManager(
        APP, settings_path=tmp_path / "offline-shortcuts-theme.json"
    )
    window = OfflineClientWindow(database, themes)
    settings = ClientSettings(tmp_path / "offline-shortcuts.json")
    shortcuts = settings.get("keyboard_shortcuts")
    shortcuts["chat_send"] = "Alt+Shift+Return"
    shortcuts["chat_new_line"] = "Ctrl+Alt+Return"
    shortcuts["chat_send_later"] = "Ctrl+Shift+Alt+Return"
    settings.set("keyboard_shortcuts", shortcuts)
    window.client_settings = settings
    try:
        assert not any(
            key.startswith("chat_")
            for key in window.manager_shortcut_edits
        )

        window.save_manager_client_settings()
        saved = settings.get("keyboard_shortcuts")
        assert saved["chat_send"] == "Alt+Shift+Return"
        assert saved["chat_new_line"] == "Ctrl+Alt+Return"
        assert saved["chat_send_later"] == "Ctrl+Shift+Alt+Return"
    finally:
        window.close()
        database.close()


def test_offline_sidebar_uses_manager_navigation_layout(tmp_path):
    database = Database(tmp_path / "offline-sidebar.sqlite3")
    themes = ThemeManager(APP, settings_path=tmp_path / "sidebar-settings.json")
    themes.apply_saved_theme()
    manager = ServerClientWindow(themes)
    offline = OfflineClientWindow(database, themes)
    try:
        assert isinstance(offline, OnlineClientLauncher)
        assert offline.entity_type.currentData() == "compound"
        assert offline.create_record_button.isHidden()
        assert not offline.create_reagent_button.isHidden()
        assert not offline.create_mixture_button.isHidden()
        offline.navigate_manager_section("protocols")
        assert not offline.create_record_button.isHidden()
        offline.navigate_manager_section("compounds")
        assert offline.create_record_button.isHidden()
        assert type(offline.data_tab) is type(manager.data_tab)
        assert type(offline.downloads_tab) is type(manager.downloads_tab)
        assert type(offline.statistics_tab) is type(manager.statistics_tab)
        assert type(offline.archived_tab) is type(manager.archived_tab)
        assert type(offline.trash_tab) is type(manager.trash_tab)
        assert type(offline.settings_tab) is type(manager.settings_tab)
        assert offline.archived_footer.indexOf(
            offline.archived_restore_button
        ) == 1
        assert offline.archived_footer.indexOf(
            offline.archived_move_to_trash_button
        ) == 2
        assert offline.archived_footer.itemAt(0).spacerItem() is not None
        assert manager.archived_footer.indexOf(
            manager.archived_restore_button
        ) == 0
        assert "downloads" not in offline.manager_nav_buttons
        assert offline.tabs.indexOf(offline.downloads_tab) == -1
        manager_layout = manager.manager_sidebar.layout()
        offline_layout = offline.manager_sidebar.layout()
        assert manager.manager_sidebar.objectName() == (
            offline.manager_sidebar.objectName()
        ) == "sidebar"
        assert manager.manager_sidebar.minimumWidth() == (
            offline.manager_sidebar.minimumWidth()
        ) == 246
        assert manager_layout.contentsMargins() == offline_layout.contentsMargins()
        assert manager_layout.spacing() == offline_layout.spacing()
        assert [
            key for key, button in offline.manager_nav_buttons.items()
            if not button.isHidden()
        ] == [
            "compounds", "protocols", "inventory", "journal",
            "statistics", "time_tools", "archived", "trash",
        ]
        assert offline.statistics_metric_groups.keys() == {
            "Laboratory records", "Activity",
        }
        assert not {"Total users", "Active users", "Logins"}.intersection(
            offline.statistics_values
        )
        assert offline.all_users_presence_chart is None
        assert offline.online_users_presence_chart is None
        assert offline.workload_activity_chart is None
        assert offline.manager_notification_controls.keys() == {
            "inventory_low_stock", "inventory_expiring", "alarms", "timers",
        }
        assert offline.manager_sound_notification_controls.keys() == {
            "inventory_low_stock", "inventory_expiring", "alarms", "timers",
        }
        assert not hasattr(offline, "manager_packs_manager")
        settings_labels = [
            offline.manager_settings_tabs.tabText(index)
            for index in range(offline.manager_settings_tabs.count())
            if offline.manager_settings_tabs.isTabVisible(index)
        ]
        assert "Sticker packs" not in settings_labels
        assert "Chat" not in settings_labels
        assert offline.manager_video_volume.parentWidget().isHidden()
        assert offline.manager_voice_message_volume.parentWidget().isHidden()
        assert all(
            button.badge is not None
            for button in offline.manager_nav_buttons.values()
        )
        assert offline.manager_sidebar_search.placeholderText() == (
            manager.manager_sidebar_search.placeholderText()
        )
        for section, record_type in (
            ("compounds", "compound"),
            ("protocols", "protocol"),
            ("inventory", "inventory"),
            ("journal", "journal"),
        ):
            offline.navigate_manager_section(section)
            assert offline.entity_type.currentData() == record_type
            assert offline.tabs.currentWidget() is offline.data_tab
            assert offline.manager_nav_buttons[section].isChecked()
    finally:
        manager.close()
        offline.close()


def test_offline_download_history_does_not_load_chat_downloads(
    tmp_path, monkeypatch,
):
    home = tmp_path / "home"
    download_dir = home / ".labmanager" / "downloads"
    download_dir.mkdir(parents=True)
    (download_dir / "anonymous.json").write_text(
        json.dumps([{
            "name": "sticker.png",
            "downloaded_at": "2026-12-26T19:58:00+00:00",
            "path": str(home / "Downloads" / "LabManager" / "Chat" / "sticker.png"),
        }]),
        encoding="utf-8",
    )
    monkeypatch.setattr(Path, "home", lambda: home)
    database = Database(tmp_path / "offline-downloads.sqlite3")
    themes = ThemeManager(APP, settings_path=tmp_path / "downloads-settings.json")
    themes.apply_saved_theme()
    window = OfflineClientWindow(database, themes)
    try:
        assert window.download_history_path == download_dir / "offline.json"
        assert window.downloads_table.rowCount() == 0
        assert window.recent_downloads == []
    finally:
        window.close()


def test_offline_global_search_opens_workspace_page_with_record_colors(
    tmp_path,
):
    database = Database(tmp_path / "offline-search.sqlite3")
    themes = ThemeManager(
        APP, settings_path=tmp_path / "offline-search-settings.json"
    )
    themes.apply_saved_theme()
    database.execute(
        "INSERT INTO reagents (name) VALUES ('Sodium chloride')"
    )
    window = MainWindow(database, themes)
    try:
        window.manager_sidebar_search.setText("sodium")
        window.run_manager_global_search()

        assert window.tabs.currentWidget() is window.search_results_tab
        assert window._search_results_matches[0][1] == "Sodium chloride"
    finally:
        window.close()


def test_offline_workspace_caption_does_not_start_global_search(tmp_path):
    database = Database(tmp_path / "offline-caption-search.sqlite3")
    themes = ThemeManager(
        APP, settings_path=tmp_path / "offline-caption-search-settings.json"
    )
    themes.apply_saved_theme()
    window = OfflineClientWindow(database, themes)
    try:
        window.show()
        APP.processEvents()
        assert window.manager_sidebar_caption.text() == "OFFLINE WORKSPACE"
        assert window.manager_sidebar_caption.cursor().shape() == (
            Qt.CursorShape.ArrowCursor
        )

        QTest.mouseClick(
            window.manager_sidebar_caption, Qt.MouseButton.LeftButton
        )

        assert window.manager_sidebar_search.text() == ""
        assert window.tabs.currentWidget() is not window.search_results_tab
    finally:
        window.close()


def test_offline_search_help_omits_online_only_search_fields(
    tmp_path, monkeypatch
):
    database = Database(tmp_path / "offline-search-help.sqlite3")
    themes = ThemeManager(
        APP, settings_path=tmp_path / "offline-search-help-settings.json"
    )
    themes.apply_saved_theme()
    window = OfflineClientWindow(database, themes)
    shown_text = []
    try:
        def capture_help(dialog):
            shown_text.append(dialog.findChild(QLabel).text())
            return QDialog.DialogCode.Accepted

        monkeypatch.setattr(QDialog, "exec", capture_help)
        window.manager_sidebar_search_help.click()

        assert len(shown_text) == 1
        assert "email" not in shown_text[0].lower()
        assert "phone" not in shown_text[0].lower()
        assert "username" not in shown_text[0].lower()
        assert "@chemist" not in shown_text[0]
        assert "#safety" in shown_text[0]
    finally:
        window.close()


def test_offline_record_table_preferences_match_online_client_settings(
    tmp_path,
):
    settings_path = tmp_path / "shared-client-settings.json"
    first_database = Database(tmp_path / "offline-table-first.sqlite3")
    first_themes = ThemeManager(APP, settings_path=settings_path)
    first_themes.apply_saved_theme()
    first_window = MainWindow(first_database, first_themes)
    try:
        description_index = first_window.record_column_keys.index("description")
        name_index = first_window.record_column_keys.index("name")
        visible = {
            first_window.records.horizontalHeaderItem(index).text()
            for index in range(first_window.records.columnCount())
            if not first_window.records.isColumnHidden(index)
        }
        visible.discard(
            first_window.records.horizontalHeaderItem(description_index).text()
        )
        first_window.record_search_table.set_visible_columns(visible)
        first_window.records.setColumnWidth(name_index, 260)
        first_window.save_record_table_preferences()
        saved = first_themes.client_settings.get("record_table_columns")
        assert "description" not in saved["compound"]["visible"]
        assert saved["compound"]["widths"]["name"] == 260
    finally:
        first_window.close()

    second_database = Database(tmp_path / "offline-table-second.sqlite3")
    second_themes = ThemeManager(APP, settings_path=settings_path)
    second_themes.apply_saved_theme()
    second_window = MainWindow(second_database, second_themes)
    try:
        description_index = second_window.record_column_keys.index("description")
        name_index = second_window.record_column_keys.index("name")
        assert second_window.records.isColumnHidden(description_index)
        assert second_window.records.columnWidth(name_index) == 260
    finally:
        second_window.close()


def test_archived_page_context_menu_restores_clicked_item(
    tmp_path, monkeypatch
):
    database = Database(tmp_path / "archive-context-menu.sqlite3")
    archived_id = database.execute(
        "INSERT INTO reagents (name) VALUES ('Archived reagent')"
    ).lastrowid
    database.archive_entity("reagent", archived_id)
    page = ArchivedPage(database)
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )
    try:
        assert page.table.table.rowCount() == 1
        def trigger_restore_action():
            menu = QApplication.activePopupWidget()
            assert isinstance(menu, QMenu)
            menu.actions()[0].trigger()
            menu.close()

        QTimer.singleShot(0, trigger_restore_action)
        page.show_context_menu(QPoint(5, 5))

        assert database.fetchone(
            "SELECT archived FROM reagents WHERE id=?", (archived_id,)
        )["archived"] == 0
        assert page.table.table.rowCount() == 0
    finally:
        page.close()
        database.close()


def test_archived_page_moves_selected_item_to_trash(tmp_path, monkeypatch):
    database = Database(tmp_path / "archive-trash.sqlite3")
    archived_id = database.execute(
        "INSERT INTO reagents (name) VALUES ('Archived reagent')"
    ).lastrowid
    database.archive_entity("reagent", archived_id)
    page = ArchivedPage(database)
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )
    try:
        assert page.table.table.rowCount() == 1
        page.table.table.selectRow(0)

        page.move_selected_to_trash()

        assert database.fetchone(
            "SELECT entity_id FROM lab_trash "
            "WHERE entity_type='reagent' AND entity_id=?",
            (archived_id,),
        ) is not None
        assert page.table.table.rowCount() == 0
    finally:
        page.close()
        database.close()


def test_local_archive_and_trash_actions_process_all_selected_rows(
    tmp_path, monkeypatch
):
    database = Database(tmp_path / "multi-select.sqlite3")
    database.actor_id = "offline"
    ids = [
        database.execute(
            "INSERT INTO reagents (name) VALUES (?)", (name,)
        ).lastrowid
        for name in ("First archived", "Second archived")
    ]
    for entity_id in ids:
        database.archive_entity("reagent", entity_id)
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )
    archived_page = ArchivedPage(database)
    trash_page = None
    try:
        table = archived_page.table.table
        assert table.selectionMode() == (
            QTableWidget.SelectionMode.ExtendedSelection
        )
        for row in range(table.rowCount()):
            table.selectionModel().select(
                table.model().index(row, 0),
                QItemSelectionModel.SelectionFlag.Select
                | QItemSelectionModel.SelectionFlag.Rows,
            )
        archived_page.restore_selected()
        assert all(
            database.fetchone(
                "SELECT archived FROM reagents WHERE id=?", (entity_id,)
            )["archived"] == 0
            for entity_id in ids
        )

        for entity_id in ids:
            database.trash_entity("reagent", entity_id, "offline")
        trash_page = TrashPage(database)
        table = trash_page.table.table
        assert table.selectionMode() == (
            QTableWidget.SelectionMode.ExtendedSelection
        )
        for row in range(table.rowCount()):
            table.selectionModel().select(
                table.model().index(row, 0),
                QItemSelectionModel.SelectionFlag.Select
                | QItemSelectionModel.SelectionFlag.Rows,
            )
        trash_page.restore_selected()
        assert not database.trash_entities(
            actor_id="offline", include_all=False
        )
    finally:
        archived_page.close()
        if trash_page is not None:
            trash_page.close()
        database.close()


def test_local_archive_and_trash_type_filters_color_items():
    rows_by_page = {
        "archived": [
            {
                "entity_type": "reagent", "id": 1, "name": "Buffer",
                "modified_at": "2026-01-01T00:00:00Z",
            },
            {
                "entity_type": "protocol", "id": 2, "name": "Titration",
                "modified_at": "2026-01-02T00:00:00Z",
            },
        ],
        "trash": [
            {
                "entity_type": "mixture", "id": 3, "name": "Old buffer",
                "deleted_at": "2026-01-03T00:00:00Z", "expired": False,
            },
            {
                "entity_type": "inventory", "id": 4, "name": "Glassware",
                "deleted_at": "2026-01-04T00:00:00Z", "expired": False,
            },
        ],
    }
    database = SimpleNamespace(
        archived_entities=lambda: rows_by_page["archived"],
        get_setting=lambda *_args: 30,
        purge_expired_trash=lambda *_args: [],
        actor_id=None,
        trash_entities=lambda **_kwargs: rows_by_page["trash"],
    )
    archived_page = ArchivedPage(database)
    trash_page = TrashPage(database)
    try:
        for page, selected_type in (
            (archived_page, "protocol"),
            (trash_page, "inventory"),
        ):
            table = page.table.table
            type_filter = page.type_filter
            assert type_filter.itemData(0) == "all"
            type_filter.setCurrentIndex(type_filter.findData(selected_type))
            assert table.isRowHidden(0)
            assert not table.isRowHidden(1)
            type_cell = table.item(1, 0)
            assert type_cell.font().bold()
            assert type_cell.foreground().color().name() == (
                RECORD_TYPE_COLORS[selected_type]
            )
    finally:
        archived_page.close()
        trash_page.close()


def test_manager_archive_and_trash_type_filters_color_items(monkeypatch):
    client = ServerClientWindow()
    client.token = "session"
    records = {
        "/manager/archived": [
            {
                "entity_type": "reagent", "id": 1, "name": "Buffer",
                "modified_at": "2026-01-01T00:00:00Z",
            },
            {
                "entity_type": "protocol", "id": 2, "name": "Titration",
                "modified_at": "2026-01-02T00:00:00Z",
            },
        ],
        "/manager/trash": [
            {
                "entity_type": "mixture", "id": 3, "name": "Old buffer",
                "deleted_at": "2026-01-03T00:00:00Z", "expired": False,
            },
            {
                "entity_type": "inventory", "id": 4, "name": "Glassware",
                "deleted_at": "2026-01-04T00:00:00Z", "expired": False,
            },
        ],
    }
    monkeypatch.setattr(
        client, "request_list", lambda path: records[path]
    )
    try:
        for refresh, table, type_filter, selected_type in (
            (
                client.refresh_archived, client.archived,
                client.archived_type_filter, "protocol",
            ),
            (
                client.refresh_trash, client.trash,
                client.trash_type_filter, "inventory",
            ),
        ):
            refresh()
            assert type_filter.itemData(0) == "all"
            type_filter.setCurrentIndex(type_filter.findData(selected_type))
            assert table.isRowHidden(0)
            assert not table.isRowHidden(1)
            type_cell = table.item(1, 0)
            assert type_cell.font().bold()
            assert type_cell.foreground().color().name() == (
                RECORD_TYPE_COLORS[selected_type]
            )
    finally:
        client.token = ""
        client.close()


def test_archived_chats_appear_in_archive_tab_and_restore_from_there(
    monkeypatch,
):
    client = ServerClientWindow()
    client.token = "session"
    archived_chats = [{
        "id": "room-1",
        "name": "Archived room",
        "archived_at": "2026-01-05T00:00:00Z",
    }]
    requests = []
    try:
        monkeypatch.setattr(
            client,
            "has_permission",
            lambda kind, action: kind == "chat" and action == "read",
        )

        def request_list(path):
            if path == "/manager/archived":
                return []
            if path == "/api/chats?archived=true":
                return list(archived_chats)
            raise AssertionError(f"Unexpected endpoint: {path}")

        def request(method, path, payload=None):
            requests.append((method, path, payload))
            if method == "PUT":
                archived_chats.clear()
            return {"archived": False}

        monkeypatch.setattr(client, "request_list", request_list)
        monkeypatch.setattr(client, "request", request)
        monkeypatch.setattr(client, "refresh_chat_rooms", lambda: None)
        monkeypatch.setattr(client, "refresh_records", lambda: None)
        monkeypatch.setattr(client, "refresh_tracking", lambda: None)
        monkeypatch.setattr(
            QMessageBox, "question",
            lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
        )

        client.refresh_archived()

        assert client.archived.rowCount() == 1
        assert client.archived.item(0, 0).text() == "Chat"
        assert client.archived.item(0, 1).text() == "Archived room"
        assert client.archived.item(0, 0).foreground().color().name() == (
            RECORD_TYPE_COLORS["chat"]
        )
        assert client.archived_type_filter.findData("chat") >= 0

        def trigger_restore_action():
            menu = QApplication.activePopupWidget()
            assert isinstance(menu, QMenu)
            menu.actions()[0].trigger()
            menu.close()

        QTimer.singleShot(0, trigger_restore_action)
        client.show_archived_context_menu(QPoint(5, 5))

        assert requests == [
            ("PUT", "/api/chats/room-1/archive", {"archived": False})
        ]
        assert client.archived.rowCount() == 0
    finally:
        client.token = ""
        client.close()


def test_manager_archive_and_trash_actions_process_all_selected_rows(
    monkeypatch,
):
    client = ServerClientWindow()
    client.token = "session"
    records = {
        "/manager/archived": [
            {
                "entity_type": "reagent", "id": 1, "name": "First archived",
                "modified_at": "2026-01-01T00:00:00Z",
            },
            {
                "entity_type": "protocol", "id": 2, "name": "Second archived",
                "modified_at": "2026-01-02T00:00:00Z",
            },
        ],
        "/manager/trash": [
            {
                "entity_type": "mixture", "id": 3, "name": "First trashed",
                "deleted_at": "2026-01-03T00:00:00Z", "expired": False,
            },
            {
                "entity_type": "inventory", "id": 4, "name": "Second trashed",
                "deleted_at": "2026-01-04T00:00:00Z", "expired": False,
            },
        ],
    }
    request_calls = []
    monkeypatch.setattr(
        client, "request_list", lambda path: records[path]
    )
    monkeypatch.setattr(
        client, "request",
        lambda method, path, payload=None: request_calls.append(
            (method, path, payload)
        ),
    )
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )
    monkeypatch.setattr(client, "refresh_records", lambda: None)
    monkeypatch.setattr(client, "refresh_tracking", lambda: None)

    def select_all_rows(table):
        table.clearSelection()
        for row in range(table.rowCount()):
            table.selectionModel().select(
                table.model().index(row, 0),
                QItemSelectionModel.SelectionFlag.Select
                | QItemSelectionModel.SelectionFlag.Rows,
            )

    try:
        client.refresh_archived()
        assert client.archived.selectionMode() == (
            QTableWidget.SelectionMode.ExtendedSelection
        )
        select_all_rows(client.archived)
        client.restore_archived()
        assert [path for _method, path, _payload in request_calls] == [
            "/manager/archived/reagent/1/restore",
            "/manager/archived/protocol/2/restore",
        ]

        request_calls.clear()
        client.refresh_archived()
        select_all_rows(client.archived)
        client.move_archived_to_trash()
        assert [path for _method, path, _payload in request_calls] == [
            "/manager/archived/reagent/1/trash",
            "/manager/archived/protocol/2/trash",
        ]

        request_calls.clear()
        client.refresh_trash()
        assert client.trash.selectionMode() == (
            QTableWidget.SelectionMode.ExtendedSelection
        )
        select_all_rows(client.trash)
        client.restore_from_trash()
        assert [path for _method, path, _payload in request_calls] == [
            "/manager/trash/mixture/3/restore",
            "/manager/trash/inventory/4/restore",
        ]
    finally:
        client.token = ""
        client.close()


def test_checkbox_checked_and_unchecked_states_render_symbols(tmp_path):
    theme = ThemeManager(APP, settings_path=tmp_path / "theme-settings.json")
    theme.apply()
    checked = QCheckBox()
    unchecked = QCheckBox()
    toggle = ToggleCheckBox()
    checked.setChecked(True)
    toggle.setChecked(True)
    for checkbox in (checked, unchecked):
        checkbox.resize(24, 24)
        checkbox.show()
    toggle.resize(50, 24)
    toggle.show()
    APP.processEvents()

    def rendered_pixels(widget):
        image = QImage(
            widget.width(), widget.height(), QImage.Format.Format_ARGB32
        )
        image.fill(Qt.GlobalColor.transparent)
        widget.render(image)
        return [
            image.pixelColor(x, y)
            for y in range(image.height())
            for x in range(image.width())
        ]

    checked_white = sum(
        color.red() > 235 and color.green() > 235 and color.blue() > 235
        for color in rendered_pixels(checked)
    )
    unchecked_red = sum(
        color.red() > 160 and color.green() < 140 and color.blue() < 140
        for color in rendered_pixels(unchecked)
    )
    toggle_white = sum(
        color.red() > 235 and color.green() > 235 and color.blue() > 235
        for color in rendered_pixels(toggle)
    )
    try:
        assert checked_white >= 5
        assert unchecked_red >= 5
        assert toggle_white >= 5
    finally:
        checked.close()
        unchecked.close()
        toggle.close()


def test_compounds_filter_shows_both_when_both_or_none_selected(tmp_path):
    database = Database(tmp_path / "compounds.sqlite3")
    database.execute(
        "INSERT INTO reagents (name) VALUES (?)", ("Reagent A",)
    )
    database.execute(
        "INSERT INTO mixtures (name) VALUES (?)", ("Mixture A",)
    )
    page = ReagentsPage(database)
    try:
        assert page.new_reagent_button.text() == "+ New reagent"
        assert page.new_mixture_button.text() == "+ New mixture"
        assert page.table.table.rowCount() == 2
        page.show_reagents.setChecked(False)
        assert page.table.table.rowCount() == 1
        assert page.table.table.item(0, 0).text() == "Mixture A"
        assert page.table.table.item(0, 0).data(Qt.ItemDataRole.UserRole) == ("mixture", 1)
        page.show_mixtures.setChecked(False)
        assert page.table.table.rowCount() == 2
        page.show_reagents.setChecked(True)
        assert page.table.table.rowCount() == 1
        assert page.table.table.item(0, 0).text() == "Reagent A"
    finally:
        database.close()


def test_unified_client_offers_online_offline_and_server_modes():
    from lab_manager.client import MainWindow as SharedMainWindow

    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "unified-client.sqlite3"))
        themes = ThemeManager(APP)
        themes.persist_active_theme = lambda: None
        local_window = MainWindow(database, themes)
        client = ServerClientWindow(themes, local_window=local_window)
        try:
            assert SharedMainWindow is MainWindow
            assert SharedMainWindow.__module__ == "lab_manager.client"
            assert ServerClientWindow.__module__ == "lab_manager.client"
            assert client.windowTitle() == "LabManager"
            assert set(client.mode_buttons) == {"Online", "Offline", "Server"}
            assert client.mode_buttons["Server"].text() == "Create server"
            assert client.load_server_button.text() == "Load config…"
            assert client.load_offline_database_button.text() == "Choose workspace…"
            assert client.server.placeholderText() == "https://lab.example.org"
            assert client.server_folder.text()
            assert client.client_address.text() == "http://127.0.0.1:8000"
            assert client.theme_button.text() == "Switch to dark theme"
            assert local_window.themes is client.theme_manager
            for online_sidebar in (
                client.user_sidebar,
                client.manager_sidebar,
            ):
                assert local_window.sidebar.minimumWidth() == (
                    online_sidebar.minimumWidth()
                )
                assert local_window.sidebar.maximumWidth() == (
                    online_sidebar.maximumWidth()
                )
                assert local_window.sidebar.layout().contentsMargins() == (
                    online_sidebar.layout().contentsMargins()
                )
            assert (
                local_window.workspace.layout().contentsMargins()
                == client.workspace.layout().contentsMargins()
            )
            for key, button in local_window.manager_nav_buttons.items():
                if button.isHidden():
                    continue
                assert button.iconSize().width() >= 32
                assert "text-align: left" in button.styleSheet()
            client.show_online_page()
            assert client.login_stack.currentWidget() is client.online_page
            client.show_server_page()
            assert client.login_stack.currentWidget() is client.server_page
            local_window.show()
            client.show()
            client.open_offline_mode()
            assert not client.isVisible()
            assert local_window.isVisible()
        finally:
            client.close()
            local_window.close()


def test_help_wiki_has_pages_and_availability_for_each_feature():
    client = ServerClientWindow()
    dialog = HelpWikiDialog(client, LIGHT_THEME)
    try:
        assert client.login_help_button.text() == "?"
        assert client.workspace_help_button.text() == "?"
        assert client.login_help_button.accessibleName()
        assert client.workspace_help_button.accessibleName()
        assert dialog.page_list.count() == len(HelpWikiDialog.PAGES)
        assert all(
            availability and online_roles and offline_roles
            for _page, _summary, features in HelpWikiDialog.PAGES
            for _name, availability, online_roles, offline_roles, _description
            in features
        )

        chat_page = next(
            index
            for index, (title, _summary, _features)
            in enumerate(HelpWikiDialog.PAGES)
            if title == "Chats & media"
        )
        dialog.page_list.setCurrentRow(chat_page)
        page_text = dialog.page_view.toPlainText()
        assert "Chat search" in page_text
        assert "Available: Online only" in page_text
        assert "Online access: User and manager" in page_text
        assert "Offline access: Not available" in page_text
        assert "Live voice/video calls and screen sharing" in page_text
        assert dialog.page_count_label.text() == (
            f"Page {chat_page + 1} of {len(HelpWikiDialog.PAGES)}"
        )
    finally:
        dialog.close()
        client.close()


def test_server_setup_page_has_detailed_walkthrough_tab():
    client = ServerClientWindow()
    try:
        assert [
            client.server_setup_tabs.tabText(index)
            for index in range(client.server_setup_tabs.count())
        ] == ["Configuration", "Setup walkthrough"]
        configuration_page = client.server_setup_tabs.widget(0)
        assert configuration_page.isAncestorOf(client.server_folder)
        guide_text = " ".join(
            label.text()
            for label in client.server_setup_guide.findChildren(QLabel)
        )
        for expected in (
            "server data folder",
            "TLS certificate",
            "STARTTLS",
            "first manager",
            "roles and permissions",
            "audit history",
        ):
            assert expected.lower() in guide_text.lower()
    finally:
        client.close()


def test_main_client_windows_enforce_workspace_minimum_size():
    client = ServerClientWindow()
    try:
        assert client.minimumWidth() == 840
        assert client.minimumHeight() == 580
        client.resize(600, 400)
        assert client.width() >= 840
        assert client.height() >= 580
    finally:
        client.close()


def test_offline_workspace_returns_to_mode_selection_without_server_connect(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    themes = ThemeManager(APP, settings_path=tmp_path / "client-settings.json")
    client = ServerClientWindow(themes)
    try:
        client.show()
        client.open_offline_mode()
        window = client.offline_window
        assert window is not None
        assert not client.isVisible()
        assert window.manager_sidebar_logout_button.text() == "Back to options"
        assert not any(
            button.text() == "Connect to server"
            for button in window.findChildren(QPushButton)
        )
        window.manager_sidebar_logout_button.click()
        assert not window.isVisible()
        assert client.isVisible()
        assert client.offline_window is None
        assert client.stack.currentWidget() is client.login_page
        assert client.login_stack.currentWidget() is client.mode_page
    finally:
        client.close()
        if client.offline_window is not None:
            client.offline_window.close()


def test_loading_offline_demo_opens_a_persistent_user_copy(tmp_path, monkeypatch):
    demo_database = (
        Path(__file__).resolve().parents[2]
        / "demo_server"
        / "offline_demo.sqlite3"
    )
    assert demo_database.is_file()
    original_contents = demo_database.read_bytes()
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(
        OfflineWorkspacePickerDialog,
        "exec",
        lambda dialog: _open_bundled_demo_in_picker(dialog),
    )
    themes = ThemeManager(APP, settings_path=tmp_path / "client-settings.json")
    client = ServerClientWindow(themes)
    try:
        client.load_offline_database_button.click()
        assert client.offline_database is not None
        assert client.offline_database.path == (
            home / ".labmanager" / "offline-demo.sqlite3"
        )
        assert client.offline_database.path.is_file()
        assert client.offline_database.fetchone(
            "SELECT name FROM mixtures WHERE name='Tris buffer'"
        ) is not None
        assert demo_database.read_bytes() == original_contents
    finally:
        client.close()
        if client.offline_window is not None:
            client.offline_window.close()


def _open_bundled_demo_in_picker(dialog):
    item = next(
        dialog.workspace_list.item(index)
        for index in range(dialog.workspace_list.count())
        if dialog.workspace_list.item(index).text()
        == "Bundled offline demo (copy)"
    )
    dialog.workspace_list.setCurrentItem(item)
    dialog.open_selected()
    return QDialog.DialogCode.Accepted


def test_offline_picker_imports_and_exports_portable_database(tmp_path, monkeypatch):
    source = tmp_path / "source-workspace.sqlite3"
    database = Database(str(source))
    database.execute("INSERT INTO reagents (name) VALUES ('Transfer sample')")
    database.close()

    exported = tmp_path / "exported-workspace.sqlite3"
    monkeypatch.setattr(
        "lab_manager.client.QFileDialog.getOpenFileName",
        lambda *_args, **_kwargs: (str(source), ""),
    )
    monkeypatch.setattr(
        "lab_manager.client.QFileDialog.getSaveFileName",
        lambda *_args, **_kwargs: (str(exported), ""),
    )
    monkeypatch.setattr(
        "lab_manager.client.QInputDialog.getText",
        lambda *_args, **_kwargs: ("Shared copy", True),
    )
    dialog = OfflineWorkspacePickerDialog(
        current_workspace=tmp_path / "current.sqlite3",
        workspace_directory=tmp_path / "workspaces",
        demo_database=tmp_path / "missing-demo.sqlite3",
    )
    try:
        dialog.import_workspace()
        imported = tmp_path / "workspaces" / "Shared-copy.sqlite3"
        assert dialog.selected_database_path == imported
        dialog.export_workspace()
        exported_database = Database(str(exported))
        try:
            assert exported_database.fetchone(
                "SELECT name FROM reagents WHERE name='Transfer sample'"
            ) is not None
        finally:
            exported_database.close()
        exported_contents = exported.read_bytes()
        with pytest.raises(ValueError, match="different file"):
            OfflineWorkspacePickerDialog._copy_database(exported, exported)
        assert exported.read_bytes() == exported_contents

        monkeypatch.setattr(
            "lab_manager.client.QInputDialog.getText",
            lambda *_args, **_kwargs: ("Second lab", True),
        )
        dialog.create_workspace()
        assert dialog.selected_database_path == (
            tmp_path / "workspaces" / "Second-lab.sqlite3"
        )
        assert len(list((tmp_path / "workspaces").glob("*.sqlite3"))) == 2
    finally:
        dialog.close()


def test_loading_invalid_offline_database_shows_error(tmp_path, monkeypatch):
    invalid_database = tmp_path / "not-a-database.sqlite3"
    invalid_database.write_text("not a SQLite database", encoding="utf-8")
    client = ServerClientWindow()
    try:
        client.open_offline_mode(invalid_database)
        assert "Could not open the offline workspace" in client.login_error.text()
    finally:
        client.close()
        if client.offline_window is not None:
            client.offline_window.close()


def test_online_log_out_returns_to_mode_selection():
    client = ServerClientWindow()
    try:
        client.stack.setCurrentWidget(client.workspace)
        client.login_stack.setCurrentWidget(client.online_page)
        assert client.logout_button.text() == "Log out"
        client.logout_button.click()
        assert client.stack.currentWidget() is client.login_page
        assert client.login_stack.currentWidget() is client.mode_page
    finally:
        client.close()


def test_manager_sidebar_navigates_pages_and_keeps_controls_outside_scroll():
    client = ServerClientWindow()
    try:
        navigation = client.manager_sidebar_navigation_scroll.widget()
        assert navigation is not None
        navigation_layout = navigation.layout()
        ordered_keys = []
        for index in range(navigation_layout.count()):
            button = navigation_layout.itemAt(index).widget()
            ordered_keys.extend(
                key for key, candidate in client.manager_nav_buttons.items()
                if candidate is button
            )
        assert ordered_keys[-4:] == [
            "statistics", "time_tools", "archived", "trash",
        ]

        client.tabs.clear()
        client.tabs.addTab(client.data_tab, "Lab records")
        client.tabs.addTab(client.downloads_tab, "Downloads")
        client.configure_manager_sidebar()

        assert client.tabs.tabBar().isHidden()
        assert not client.manager_nav_buttons["records"].isHidden()
        assert not client.manager_nav_buttons["downloads"].isHidden()
        assert client.manager_nav_buttons["logs"].isHidden()
        assert "settings" not in client.manager_nav_buttons
        assert client.manager_sidebar_shutdown_button.isHidden()

        for control in client.manager_sidebar_controls:
            assert not navigation.isAncestorOf(control)

        client.manager_nav_buttons["downloads"].click()
        assert client.tabs.currentWidget() is client.downloads_tab
        assert client.manager_nav_buttons["downloads"].isChecked()
    finally:
        client.close()


def test_shutdown_server_signs_out_before_stopping():
    client = ServerClientWindow()
    events = []
    try:
        client.token = "active-token"
        client.logout = lambda: events.append("logout")
        client.stop_embedded_server = lambda: events.append("stop") or True
        client.show_mode_selection = lambda: events.append("mode")

        client.shutdown_server_mode()

        assert events == ["logout", "stop", "mode"]
    finally:
        client.token = ""
        client.close()


def test_heartbeat_logs_out_after_connection_timeout(monkeypatch):
    client = ServerClientWindow()
    try:
        client.token = "active-token"
        client.user = {"username": "reader", "role": "user"}
        client._last_successful_heartbeat_at = time.monotonic()
        client.session_heartbeat.start()

        def disconnected(*_args, **_kwargs):
            raise RuntimeError("Could not connect to the server.")

        monkeypatch.setattr(
            client,
            "request",
            disconnected,
        )

        client.heartbeat_session()

        assert client.token == "active-token"
        assert client.session_heartbeat.isActive()
        assert "retrying" in client.identity.text()

        client._last_successful_heartbeat_at = (
            time.monotonic() - client.HEARTBEAT_TIMEOUT_SECONDS - 1
        )
        client.heartbeat_session()

        assert not client.token
        assert not client.session_heartbeat.isActive()
        assert client.stack.currentWidget() is client.login_page
        assert client.login_stack.currentWidget() is client.online_page
        assert "signed out" in client.login_error.text()
    finally:
        client.token = ""
        client.close()


def test_server_screen_creates_and_loads_non_secret_config(tmp_path, monkeypatch):
    class FakeServer:
        def __init__(self):
            self.starts = []
            self._running = False

        @property
        def running(self):
            return self._running

        def start(self, config, username="", password=""):
            self.starts.append((config, username, password))
            self._running = True

        def stop(self):
            self._running = False
            return None

    client = ServerClientWindow()
    fake_server = FakeServer()
    client.embedded_server = fake_server
    client.mode_buttons["Server"].click()
    assert client.login_stack.currentWidget() is client.server_page
    assert not client.server_folder.isReadOnly()
    assert not client.start_server_button.isHidden()
    client.server_folder.setText(str(tmp_path))
    client.server_port.setValue(8765)
    client.client_address.setText("http://127.0.0.1:8765")
    client.request = lambda method, path, payload=None: (
        {
            "access_token": "test-token",
            "user": {
                "id": "test-user",
                "username": payload["username"],
                "role": "user",
                "permissions": empty_user_permissions(),
            },
        }
        if path == "/auth/login"
        else {"status": "ok"}
    )
    client.server_is_reachable = lambda _address: False
    try:
        client.start_server_button.click()
        config_path = tmp_path / "labmanager-server.json"
        assert config_path.exists()
        assert client.login_stack.currentWidget() is client.online_page
        assert not client.username.text()
        assert not client.password.text()
        assert not fake_server.starts
        client.username.setText("manager")
        client.password.setText("first-manager-password")
        client.login_button.click()
        wait_for_login_completion(client)
        assert fake_server.starts[0][1:] == (
            "manager", "first-manager-password"
        )
        assert isinstance(client.role_client, OnlineUserClient)
        assert client.stack.currentWidget() is client.workspace
        assert not hasattr(client, "connect_server_button")
        assert client.stop_server_button.text() == "Shut down server"
        client.logout()
        assert client.role_client is None
        client.mode_buttons["Server"].click()
        assert client.server_config.config_path == config_path
        assert all(
            field.isReadOnly() for field in client.server_configuration_fields
        )
        client.start_server_button.click()
        client.username.setText("manager")
        client.password.setText("first-manager-password")
        client.login_button.click()
        wait_for_login_completion(client)
        assert client.stack.currentWidget() is client.workspace
        assert len(fake_server.starts) == 1
        client.logout()
        client.mode_buttons["Server"].click()
        client.stop_server_button.click()
        assert not fake_server.running
        assert client.login_stack.currentWidget() is client.mode_page
        assert client.stack.currentWidget() is client.login_page

        auth = AuthStore(config_path.parent / "auth.sqlite3")
        auth.create_user("manager", "existing-manager-password", "manager")
        auth.close()
        second_client = ServerClientWindow()
        second_fake_server = FakeServer()
        second_client.embedded_server = second_fake_server
        second_client.request = client.request
        second_client.server_is_reachable = lambda _address: False
        try:
            monkeypatch.setattr(
                "lab_manager.client.QFileDialog.getOpenFileName",
                lambda *_args: (str(config_path), ""),
            )
            second_client.load_server_button.click()
            assert second_client.server_config.config_path == config_path
            assert second_client.server.text() == "http://127.0.0.1:8765"
            assert second_client.login_stack.currentWidget() is second_client.server_page
            assert all(
                field.isReadOnly()
                for field in second_client.server_configuration_fields
            )
            assert all(
                not button.isEnabled()
                for button in second_client.server_configuration_browse_buttons
            )
            assert not hasattr(second_client, "manager_username")
            assert not hasattr(second_client, "manager_password")
            assert not second_client.start_server_button.isHidden()
            assert not second_client.username.text()
            assert not second_client.password.text()
            second_client.start_server_button.click()
            assert second_client.login_stack.currentWidget() is second_client.online_page
            second_client.username.setText("manager")
            second_client.password.setText("wrong-password")
            running_server_requests = []
            def reject_running_server_login(method, path, payload=None):
                running_server_requests.append((method, path))
                raise RuntimeError("Invalid username or password.")

            second_client.request = reject_running_server_login
            second_client.server_is_reachable = lambda _address: True
            second_client.login_button.click()
            wait_for_login_completion(second_client)
            assert running_server_requests == [("POST", "/auth/login")]
            assert not second_fake_server.starts
            assert second_client.login_error.text() == "Invalid username or password."
            second_client.server_is_reachable = lambda _address: False
            second_client.login_button.click()
            wait_for_login_completion(second_client)
            assert not second_fake_server.starts
            assert second_client.login_error.text() == "Invalid username or password."
            second_client.request = client.request
            second_client.password.setText("existing-manager-password")
            second_client.login_button.click()
            wait_for_login_completion(second_client)
            assert second_fake_server.starts[0][0].config_path == config_path
            assert second_fake_server.starts[0][1:] == ("", "")
            assert second_client.stack.currentWidget() is second_client.workspace
        finally:
            second_client.close()
    finally:
        client.close()


def test_each_server_window_has_app_and_tray_icon(tmp_path, monkeypatch):
    client = ServerClientWindow()
    config = ServerConfig.create(
        tmp_path, "127.0.0.1", 8765, "http://127.0.0.1:8765"
    )
    try:
        assert not client.windowIcon().isNull()
        monkeypatch.setattr(
            QSystemTrayIcon,
            "isSystemTrayAvailable",
            staticmethod(lambda: True),
        )
        client.show_server_tray_icon(config)
        assert client.server_tray_icon is not None
        assert client.server_tray_icon.toolTip() == (
            "LabManager server running at http://127.0.0.1:8765"
        )
        client.hide_server_tray_icon()
        assert client.server_tray_icon is None
    finally:
        client.close()


def test_logs_are_categorized_and_show_current_online_users():
    client = ServerClientWindow()
    activity_rows = [
        {
            "source": "account", "action": "login_succeeded",
            "created_at": "2026-01-01T10:00:00+00:00", "actor": "manager",
            "entity_type": "user", "entity_id": "user-1", "details": {},
        },
        {
            "source": "lab", "action": "created",
            "created_at": "2026-01-01T09:00:00+00:00", "actor": "chemist",
            "entity_type": "reagent", "entity_id": 7,
            "details": {},
            "after": {
                "tags": "safety",
                "alternative_names": "salt, table salt",
            },
        },
    ]
    client.request_list = lambda path: (
        activity_rows if path.startswith("/manager/audit") else [{
            "username": "chemist",
            "role": "user",
            "last_seen_at": "2026-01-01T10:00:00+00:00",
            "expires_at": "2026-01-01T18:00:00+00:00",
        }]
    )
    try:
        assert not client.tracking_tab.findChildren(QTabWidget)
        client.refresh_tracking()
        assert client.tracking.item(0, 0).text() == "Sign-in and sessions"
        assert client.tracking.item(1, 0).text() == "Lab records"
        auth_category = client.tracking_category.findData("authentication")
        client.tracking_category.setCurrentIndex(auth_category)
        assert not client.tracking.isRowHidden(0)
        assert client.tracking.isRowHidden(1)
        client.tracking_category.setCurrentIndex(
            client.tracking_category.findData("all")
        )
        client.tracking_search.setText("@chem")
        assert client.tracking.isRowHidden(0)
        assert not client.tracking.isRowHidden(1)
        client.tracking_search.setText("#safety")
        assert client.tracking.isRowHidden(0)
        assert not client.tracking.isRowHidden(1)
        client.tracking_search.setText("$salt")
        assert client.tracking.isRowHidden(0)
        assert not client.tracking.isRowHidden(1)
        client.tracking_search.clear()
        client.refresh_online_users()
        assert client.online_users.rowCount() == 1
        assert client.online_users.item(0, 0).text() == "chemist"
    finally:
        client.close()


def test_offline_config_start_requires_valid_existing_credentials(
    tmp_path, monkeypatch
):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    config = ServerConfig.create(
        tmp_path, "127.0.0.1", port, f"http://127.0.0.1:{port}"
    )
    config.save()
    auth = AuthStore(config.auth_path)
    auth.create_user("manager", "existing-manager-password", "manager")
    technician = auth.create_user(
        "technician", "technician-password-123", "user",
        permissions=default_user_permissions(),
    )
    auth.login("manager", "existing-manager-password")
    auth.close()

    client = ServerClientWindow()
    second_client = ServerClientWindow()
    duplicate_client = ServerClientWindow()
    try:
        assert client.load_server_config(str(config.config_path))
        client.start_server_button.click()
        client.username.setText("manager")
        client.password.setText("wrong-password")
        client.login_button.click()
        wait_for_login_completion(client)
        assert not client.embedded_server.running
        assert client.login_error.text() == "Invalid username or password."
        auth = AuthStore(config.auth_path)
        assert auth.connection.execute(
            "SELECT COUNT(*) FROM auth_sessions"
        ).fetchone()[0] == 1
        auth.close()

        client.password.setText("existing-manager-password")
        client.login_button.click()
        wait_for_login_completion(client)
        assert client.embedded_server.running
        assert client.user["role"] == "manager"
        assert isinstance(client.role_client, OnlineManagerClient)
        assert client.stack.currentWidget() is client.workspace
        assert not client.manager_sidebar.isHidden()
        assert client.tabs.tabBar().isHidden()
        assert not client.manager_sidebar_shutdown_button.isHidden()

        client.request(
            "POST",
            f"/manager/users/{technician['id']}/require-password-reset",
        )
        reset_password = "NewTechnicianPassword123!"

        def complete_reset(dialog):
            dialog.new_password.setText(reset_password)
            dialog.confirm_password.setText(reset_password)
            return QDialog.DialogCode.Accepted

        monkeypatch.setattr(RequiredPasswordResetDialog, "exec", complete_reset)
        second_client.show_online_page()
        second_client.server.setText(config.address)
        second_client.username.setText("technician")
        second_client.password.setText("technician-password-123")
        second_client.login_button.click()
        wait_for_login_completion(second_client)
        assert isinstance(second_client.role_client, OnlineUserClient)
        assert second_client.stack.currentWidget() is second_client.workspace
        assert second_client.user["must_change_password"] is False
        assert not second_client.embedded_server.running
        client.refresh_online_users()
        assert client.online_users.rowCount() == 2

        duplicate_client.show_online_page()
        duplicate_client.server.setText(config.address)
        duplicate_client.username.setText("manager")
        duplicate_client.password.setText("existing-manager-password")
        duplicate_client.login_button.click()
        wait_for_login_completion(duplicate_client)
        assert duplicate_client.stack.currentWidget() is duplicate_client.login_page
        assert "already signed in" in duplicate_client.login_error.text().lower()
    finally:
        duplicate_client.close()
        second_client.close()
        client.close()


def test_server_backup_copies_whole_folder_and_restarts_running_server(
    tmp_path, monkeypatch
):
    source = tmp_path / "hosted"
    destination_parent = tmp_path / "backups"
    destination_parent.mkdir()
    config = ServerConfig.create(
        source, "127.0.0.1", 8765, "http://127.0.0.1:8765"
    )
    config.save()
    config.auth_path.write_bytes(b"separate user database")
    config.lab_path.write_bytes(b"separate lab database")

    client = ServerClientWindow()

    class FakeServer:
        running = True

        def __init__(self):
            self.stops = 0
            self.starts = 0

        def stop(self):
            self.stops += 1
            self.running = False

        def start(self, _config):
            self.starts += 1
            self.running = True

    fake_server = FakeServer()
    client.embedded_server = fake_server
    client.server_config = config
    monkeypatch.setattr(
        "lab_manager.client.QFileDialog.getExistingDirectory",
        lambda *_args, **_kwargs: str(destination_parent),
    )
    try:
        client.backup_server_folder()
        backup = next(destination_parent.iterdir())
        assert (backup / "labmanager-server.json").is_file()
        assert (backup / "auth.sqlite3").read_bytes() == b"separate user database"
        assert (backup / "lab.sqlite3").read_bytes() == b"separate lab database"
        assert fake_server.stops == 1
        assert fake_server.starts == 1
        assert fake_server.running
        assert "copied to" in client.server_status.text()
    finally:
        client.close()


def test_login_theme_toggle_persists_and_updates_theme_button():
    themes = ThemeManager(APP)
    persisted = []
    themes.persist_active_theme = lambda: persisted.append(themes.theme_name)
    client = ServerClientWindow(themes)
    try:
        client.toggle_login_theme()
        assert themes.theme_name == "Dark"
        assert client.theme_button.text() == "Switch to light theme"
        client.toggle_login_theme()
        assert themes.theme_name == "Light"
        assert client.theme_button.text() == "Switch to dark theme"
        assert persisted == ["Dark", "Light"]
    finally:
        client.close()


def test_account_dialog_displays_role_permissions_without_editable_username():
    request_calls = []

    def request(method, path, payload=None):
        request_calls.append((method, path, payload))
        return {"status": "password_changed"}

    dialog = AccountDialog(
        {
            "id": "user-1",
            "username": "scientist",
            "role": "user",
            "active": True,
            "created_at": "2026-01-01",
            "updated_at": "2026-02-01",
            "last_login_at": "2026-02-01",
            "created_by": "manager",
            "edited_by": "manager",
        },
        request,
        None,
        {
            "profile": {
                "first_name": "Ada",
                "last_name": "Scientist",
                "email": "ada@example.test",
            },
            "visibility": {"first_name": True, "last_name": True},
        },
    )
    try:
        username_label = next(
            label
            for label in dialog.tabs.widget(0).findChildren(QLabel)
            if label.text() == "scientist"
        )
        assert isinstance(username_label, QLabel)
        assert username_label.text() == "scientist"
        assert not hasattr(dialog, "username_edit")
        displayed_labels = {
            label.text()
            for label in dialog.findChildren(QLabel)
        }
        assert {"Account created", "Last updated", "Last sign-in"} <= displayed_labels
        assert "Profile" in [
            dialog.tabs.tabText(index) for index in range(dialog.tabs.count())
        ]
        assert "Profile visibility" in [
            dialog.tabs.tabText(index) for index in range(dialog.tabs.count())
        ]
        assert "manager" in displayed_labels
        permissions = dialog.permission_grid
        permission_labels = {
            permissions.item(row, 0).text()
            for row in range(permissions.rowCount())
        }
        assert "Reagents" in permission_labels
        assert "User management" not in permission_labels
        assert "Server backups" not in permission_labels
        dialog_buttons = [
            button.text() for button in dialog.findChildren(QPushButton)
        ]
        assert dialog_buttons[-2:] == ["Close", "Save"]
        assert not any(
            label in dialog_buttons
            for label in ("Save profile", "Save visibility", "Save password")
        )
        dialog.current_password.setText("current-password")
        dialog.new_password.setText("a-new-secure-password")
        dialog.confirm_password.setText("a-new-secure-password")
        assert dialog.change_password()
        assert request_calls[0][0:2] == ("PATCH", "/auth/password")
    finally:
        dialog.close()


def test_account_dialog_general_save_persists_profile_and_visibility():
    request_calls = []

    def request(method, path, payload=None):
        request_calls.append((method, path, payload))
        return {"status": "saved"}

    dialog = AccountDialog(
        {"id": "user-1", "username": "scientist", "role": "user", "active": True},
        request,
        None,
        {"profile": {}, "visibility": {}},
    )
    try:
        dialog.profile_fields["first_name"].setText("Ada")
        dialog.profile_visibility["email"].setChecked(True)

        dialog.save_changes()

        assert request_calls == [(
            "PATCH",
            "/auth/profile",
            {
                "profile": {
                    "first_name": "Ada",
                    "middle_name": "",
                    "last_name": "",
                    "email": "",
                    "department": "",
                    "room": "",
                    "phone_prefix": "+1",
                    "phone_number": "",
                    "image_data": "",
                },
                "visibility": {
                    "first_name": True,
                    "middle_name": False,
                    "last_name": True,
                    "email": True,
                    "department": False,
                    "room": False,
                    "phone_prefix": False,
                    "phone_number": False,
                    "image_data": False,
                },
            },
        )]
        assert dialog.result() == QDialog.DialogCode.Accepted
    finally:
        dialog.close()


def test_user_creation_collects_profile_name_and_email():
    dialog = UserDialog(None)
    try:
        dialog.show()
        APP.processEvents()
        assert dialog.initial_password_note.isVisible()
        assert (
            dialog.initial_password_note.geometry().top()
            > dialog.role.geometry().bottom()
        )
        assert (
            dialog.initial_password_note.geometry().height()
            >= dialog.initial_password_note.sizeHint().height()
        )
        dialog.first_name.setText("Ada")
        dialog.middle_name.setText("M")
        dialog.last_name.setText("Scientist")
        dialog.email.setText("ada@example.test")
        assert dialog.profile() == {
            "first_name": "Ada",
            "middle_name": "M",
            "last_name": "Scientist",
            "email": "ada@example.test",
        }
    finally:
        dialog.close()


def test_trash_has_its_own_sidebar_page_and_configurable_retention():
    client = ServerClientWindow()
    try:
        assert client.trash_tab is not client.archived_tab
        assert client.online_nav_buttons["trash"].text() == "Trash"
        assert client.manager_nav_pages["trash"] is client.trash_tab
        assert client.trash_retention_days.minimum() == 1
        assert client.trash_retention_days.maximum() == 3650
    finally:
        client.close()


@pytest.mark.parametrize("read_only", [False, True])
def test_record_dialog_shows_metadata_in_view_and_edit_modes(read_only):
    dialog = ReagentDialog(
        {
            "id": 8,
            "name": "Salt",
            "created_at": "2026-01-01T10:00:00+00:00",
            "modified_at": "2026-02-01T10:00:00+00:00",
            "user_created": "chemist",
            "user_modified": "manager",
        },
        read_only=read_only,
    )
    try:
        displayed_labels = {
            label.text()
            for label in dialog.findChildren(QLabel)
        }
        assert {
            "Created", "Last edited", "Created by", "Edited by",
        } <= displayed_labels
        assert "created_at" not in dialog.fields
        assert dialog.name.isReadOnly() is read_only
    finally:
        dialog.close()


def test_managed_user_account_active_uses_toggle():
    request_calls = []

    def request(method, path, payload=None):
        request_calls.append((method, path, payload))
        return {}

    dialog = ManagedUserDialog(
        {
            "id": "user-2",
            "username": "scientist",
            "role": "user",
            "active": True,
            "permissions": {},
            "created_at": "2026-01-01T10:00:00+00:00",
            "updated_at": "2026-02-01T10:00:00+00:00",
            "last_login_at": "2026-02-01T11:00:00+00:00",
            "created_by": "manager",
            "edited_by": "manager",
        },
        request,
        None,
        actor_id="manager-1",
        can_edit=True,
        can_view_permissions=False,
        can_delete=False,
        permission_templates=[],
        permission_ceiling=None,
    )
    try:
        assert isinstance(dialog.active, ToggleCheckBox)
        displayed_labels = {
            label.text()
            for label in dialog.findChildren(QLabel)
        }
        assert {
            "Account created", "Last updated", "Last sign-in",
            "Created by", "Edited by",
        } <= displayed_labels
        dialog.active.setChecked(False)
        dialog.save()
        assert request_calls == [
            ("PATCH", "/manager/users/user-2", {"active": False})
        ]
    finally:
        dialog.close()


def test_table_headers_wrap_and_grow_for_long_column_names():
    tables = [
        QTableWidget(0, 2),
        EqualWidthTableWidget(0, 2),
    ]
    try:
        for table in tables:
            table.setHorizontalHeaderLabels([
                "Name",
                "Requires additional equipment authorization",
            ])
            table.setColumnWidth(0, 140)
            table.setColumnWidth(1, 140)
            if not isinstance(table.horizontalHeader(), WrappedHeaderView):
                configure_wrapped_header(table)
            table.horizontalHeader().update_wrapped_height()
            APP.processEvents()
            assert isinstance(table.horizontalHeader(), WrappedHeaderView)
            assert table.horizontalHeader().height() > 46
    finally:
        for table in tables:
            table.close()


def test_replaced_wrapped_header_disconnects_model_callback(monkeypatch):
    table = QTableWidget(0, 1)
    callbacks = []
    destroyed = []
    monkeypatch.setattr(
        WrappedHeaderView,
        "update_wrapped_height",
        lambda header: callbacks.append(header),
    )
    header = configure_wrapped_header(table)
    header.destroyed.connect(lambda: destroyed.append(True))
    callbacks.clear()

    table.setHorizontalHeader(QHeaderView(Qt.Orientation.Horizontal, table))
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    table.model().headerDataChanged.emit(Qt.Orientation.Horizontal, 0, 0)

    assert destroyed == [True]
    assert callbacks == []
    table.close()


def test_manager_password_policy_controls_and_required_reset_dialog():
    client = ServerClientWindow()
    requests = []

    def request(method, path, payload=None):
        requests.append((method, path, payload))
        if path == "/manager/settings":
            return {"organization_name": "Lab", "session_hours": 8,
                    "require_complex_passwords": True}
        if path == "/auth/profile":
            return {"profile": {}, "visibility": {}}
        return []

    client.request = request
    try:
        client.load_settings()
        assert client.require_complex_passwords.isChecked()
        client.require_complex_passwords.setChecked(False)
        client.save_settings()
        saved = next(
            call for call in requests
            if call[0] == "PUT" and call[1] == "/manager/settings"
        )
        assert saved[2]["require_complex_passwords"] is False

        reset_dialog = RequiredPasswordResetDialog(client)
        assert reset_dialog.new_password.echoMode() == QLineEdit.EchoMode.Password
        assert not hasattr(reset_dialog, "current_password")
        reset_dialog.close()
    finally:
        client.close()


def test_theme_color_editor_opens():
    previews = []
    dialog = ThemeColorsDialog(LIGHT_THEME, previews.append)
    assert dialog.windowTitle() == "Edit Theme Colors"
    assert set(dialog.color_buttons) == set(LIGHT_THEME)
    assert [
        dialog.color_tabs.tabText(index)
        for index in range(dialog.color_tabs.count())
    ] == ["Interface", "Status and feedback", "Chat"]
    assert set(CHAT_COLOR_KEYS) <= dialog.color_buttons.keys()
    assert len({LIGHT_THEME[key] for key in CHAT_COLOR_KEYS}) == len(CHAT_COLOR_KEYS)
    dialog.preview_picker_color("accent", QColor("#123456"))
    dialog._apply_pending_preview()
    assert previews[-1]["accent"] == "#123456"
    assert dialog.color_buttons["accent"].text() == "#123456"
    duplicated_chat_colors = dict(LIGHT_THEME)
    duplicated_chat_colors[CHAT_COLOR_KEYS[0]] = duplicated_chat_colors[
        CHAT_COLOR_KEYS[1]
    ]
    with pytest.raises(ValueError, match="Chat participant colors must be distinct"):
        ThemeManager(APP).validate_theme({
            "name": "Duplicate palette",
            "colors": duplicated_chat_colors,
        })


def test_theme_settings_keep_builtins_simple_and_preview_selected_colors():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "theme-settings.sqlite3"))
        themes = ThemeManager(APP)
        themes.themes_dir = Path(directory) / "themes"
        themes.themes_dir.mkdir()
        themes.persist_active_theme = lambda: None
        themes.create_theme("Soft Lab", LIGHT_THEME)
        settings = SettingsDialog(themes, database)
        assert settings.theme_combo.currentText() == "Soft Lab"
        assert settings.theme_management_buttons["Edit colors"].isEnabled()

        settings.theme_combo.setCurrentText("Dark")
        assert not settings.theme_management_buttons["Edit colors"].isEnabled()
        assert settings.theme_preview.swatches["accent"].toolTip().endswith(
            themes.colors["accent"]
        )
        themes.set_theme("Light")
        database.close()


def test_sticker_pack_manager_defers_previews_until_visible(monkeypatch):
    class Settings:
        def get(self, key, default=None):
            return [{
                "id": "sample_pack",
                "name": "Sample pack",
            }] if key == "chat_sticker_packs" else default

        def set(self, _key, _value):
            pass

    started = []
    monkeypatch.setattr(
        "threading.Thread.start",
        lambda thread: started.append(thread),
    )
    manager = StickerPackManager(Settings())
    try:
        assert started == []
        manager.show()
        APP.processEvents()
        assert len(started) == 1
    finally:
        manager.close()


def test_sticker_pack_manager_saves_urls_previews_and_opens_one_drawer(
    monkeypatch,
):
    class Settings:
        def __init__(self):
            self.values = {
                "chat_sticker_packs": [
                    {"id": "first_pack", "name": "First"},
                    {"id": "second_pack", "name": "Second"},
                ]
            }

        def get(self, key, default=None):
            return self.values.get(key, default)

        def set(self, key, value):
            self.values[key] = value

    monkeypatch.setattr("threading.Thread.start", lambda _thread: None)
    settings = Settings()
    manager = StickerPackManager(
        settings,
        sticker_image_fetcher=lambda _url: b"preview image data",
    )
    manager.show()
    APP.processEvents()
    packs = settings.get("chat_sticker_packs")
    assert packs[0]["url"] == "https://t.me/addstickers/first_pack"
    assert packs[1]["url"] == "https://t.me/addstickers/second_pack"

    image = QImage(4, 4, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.red)
    image_buffer = QBuffer()
    assert image_buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(image_buffer, "PNG")
    image_data = bytes(image_buffer.data())
    pack = {"title": "First pack", "images": ["https://example.test/first.webp"]}
    manager._on_pack_loaded("first_pack", (pack, [image_data], False), "")
    first_button = manager._rows["first_pack"]["button"]
    assert not first_button.icon().isNull()

    manager._on_pack_loaded("first_pack", (pack, [image_data], True), "")
    manager._on_pack_loaded(
        "second_pack",
        ({"title": "Second pack", "images": ["https://example.test/second.webp"]},
         [image_data], True),
        "",
    )
    manager.toggle_pack("first_pack")
    manager.toggle_pack("second_pack")
    assert manager._open_pack_id == "second_pack"
    QTest.qWait(220)
    assert not manager._rows["first_pack"]["drawer"].isVisible()
    assert manager._rows["second_pack"]["drawer"].isVisible()


def test_sticker_pack_manager_context_menu_copies_pack_link(monkeypatch):
    class Settings:
        def get(self, key, default=None):
            return [{
                "id": "sample_pack",
                "name": "Sample pack",
            }] if key == "chat_sticker_packs" else default

        def set(self, _key, _value):
            pass

    monkeypatch.setattr("threading.Thread.start", lambda _thread: None)
    manager = StickerPackManager(Settings())
    try:
        button = manager._rows["sample_pack"]["button"]
        QTimer.singleShot(0, lambda: trigger_active_menu_action(0))
        manager._show_pack_menu(
            button,
            QPoint(0, 0),
            "https://t.me/addstickers/sample_pack",
        )

        assert QApplication.clipboard().text() == (
            "https://t.me/addstickers/sample_pack"
        )
        assert manager.status_label.text() == "Sticker pack link copied."
    finally:
        manager.close()


def test_sticker_pack_manager_opens_drawer_on_first_click_after_loading(
    monkeypatch,
):
    class Settings:
        def get(self, key, default=None):
            return [{
                "id": "sample_pack",
                "name": "Sample pack",
            }] if key == "chat_sticker_packs" else default

        def set(self, _key, _value):
            pass

    monkeypatch.setattr("threading.Thread.start", lambda _thread: None)
    manager = StickerPackManager(Settings())
    manager.show()
    APP.processEvents()
    row = manager._rows["sample_pack"]
    pack = {
        "id": "sample_pack",
        "title": "Sample pack",
        "images": ["first.webp", "second.webp"],
    }
    monkeypatch.setattr(
        manager,
        "_fetch_pack",
        lambda pack_id, _load_all: manager._on_pack_loaded(
            pack_id, (pack, [b"", b""], True), ""
        ),
    )
    monkeypatch.setattr(
        "threading.Thread.start", lambda thread: thread.run()
    )
    try:
        manager.toggle_pack("sample_pack")
        QTest.qWait(220)
        APP.processEvents()
        assert row["loaded"]
        assert row["drawer"].isVisible()
        assert row["drawer"].maximumHeight() > 0
    finally:
        manager.close()


def test_sticker_pack_manager_tolerates_individual_preview_failures(
    monkeypatch,
):
    class Settings:
        def __init__(self):
            self.values = {
                "chat_sticker_packs": [{
                    "id": "sample_pack",
                    "name": "Sample pack",
                }]
            }

        def get(self, key, default=None):
            return self.values.get(key, default)

        def set(self, key, value):
            self.values[key] = value

    class ImmediateExecutor:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def map(self, function, values):
            return [function(value) for value in values]

    pack = {
        "id": "sample_pack",
        "title": "Sample pack",
        "images": ["/first.webp", "/second.webp"],
    }
    image = QImage(4, 4, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.blue)
    image_buffer = QBuffer()
    assert image_buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(image_buffer, "PNG")
    image_data = bytes(image_buffer.data())

    def fetch_image(url):
        if url == "/second.webp":
            raise RuntimeError("temporary network reset")
        return image_data

    monkeypatch.setattr("threading.Thread.start", lambda thread: thread.run())
    monkeypatch.setattr(
        "lab_manager.widgets.ThreadPoolExecutor", ImmediateExecutor
    )
    manager = StickerPackManager(
        Settings(),
        sticker_fetcher=lambda _pack_id: pack,
        sticker_image_fetcher=fetch_image,
    )
    manager.show()
    APP.processEvents()
    try:
        manager.toggle_pack("sample_pack")
        assert manager._rows["sample_pack"]["loaded"]
        assert manager._rows["sample_pack"]["drawer"].isVisible()
        assert "1 previews unavailable" in manager.status_label.text()
    finally:
        manager.close()


def test_sticker_pack_manager_validates_the_entered_telegram_url(
    tmp_path, monkeypatch
):
    settings = ClientSettings(tmp_path / "settings.json")
    manager = StickerPackManager(
        settings,
        sticker_image_fetcher=lambda _url: b"preview image data",
    )
    monkeypatch.setattr(
        "threading.Thread.start", lambda thread: thread.run()
    )
    monkeypatch.setattr(
        "lab_manager.online_media.fetch_sticker_pack",
        lambda pack_id: {
            "id": pack_id,
            "title": "Sample pack",
            "images": ["/api/sticker-packs/sample_pack/first.webp"],
        },
    )
    monkeypatch.setattr(manager, "refresh", lambda: None)
    try:
        manager.pack_input.setText(
            "https://t.me/addstickers/sample_pack"
        )
        manager.add_pack_button.click()

        assert settings.get("chat_sticker_packs") == [{
            "id": "sample_pack",
            "name": "Sample pack",
            "url": "https://t.me/addstickers/sample_pack",
        }]
        assert manager.pack_input.text() == ""
        assert manager.status_label.text() == "Added Sample pack."
    finally:
        manager.close()


def test_added_sticker_pack_shows_icon_and_opens_on_first_click(
    monkeypatch,
):
    class Settings:
        def __init__(self):
            self.values = {"chat_sticker_packs": []}

        def get(self, key, default=None):
            return self.values.get(key, default)

        def set(self, key, value):
            self.values[key] = value

    image = QImage(4, 4, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.red)
    image_buffer = QBuffer()
    assert image_buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(image_buffer, "PNG")
    image_data = bytes(image_buffer.data())
    pack = {
        "id": "sample_pack",
        "title": "Sample pack",
        "images": ["/api/sticker-packs/sample_pack/first.webp"],
    }
    monkeypatch.setattr("threading.Thread.start", lambda thread: thread.run())
    manager = StickerPackManager(
        Settings(),
        sticker_fetcher=lambda _pack_id: pack,
        sticker_image_fetcher=lambda _url: image_data,
    )
    monkeypatch.setattr(
        manager,
        "_fetch_pack",
        lambda pack_id, load_all: manager.packLoaded.emit(
            pack_id, (pack, [image_data], load_all), ""
        ),
    )
    try:
        manager.show()
        APP.processEvents()
        manager.pack_input.setText(
            "https://t.me/addstickers/sample_pack"
        )
        manager.add_pack()
        APP.processEvents()

        row = manager._rows["sample_pack"]
        assert not row["button"].icon().isNull()
        manager.toggle_pack("sample_pack")
        APP.processEvents()
        assert manager._open_pack_id == "sample_pack"
        assert row["drawer"].isVisible()
        assert row["loaded"]
    finally:
        manager.close()


def test_sticker_pack_manager_uses_hosted_proxy_for_all_sticker_images(
    monkeypatch,
):
    class Settings:
        def get(self, key, default=None):
            return [{"id": "sample_pack", "name": "Sample pack"}] if (
                key == "chat_sticker_packs"
            ) else default

        def set(self, _key, _value):
            pass

    image = QImage(4, 4, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.blue)
    image_buffer = QBuffer()
    assert image_buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(image_buffer, "PNG")
    image_data = bytes(image_buffer.data())
    image_paths = [
        f"/api/sticker-packs/sample_pack/files/file_{index}"
        for index in range(25)
    ]
    requested_paths = []
    fetched_packs = []
    original_thread_start = threading.Thread.start
    monkeypatch.setattr(threading.Thread, "start", lambda _thread: None)
    manager = StickerPackManager(
        Settings(),
        sticker_fetcher=lambda pack_id: (
            fetched_packs.append(pack_id),
            {
                "id": pack_id,
                "title": "Sample pack",
                "images": image_paths,
            },
        )[-1],
        sticker_image_fetcher=lambda path: (
            requested_paths.append(path),
            image_data,
        )[-1],
    )
    monkeypatch.setattr(
        threading.Thread, "start", original_thread_start
    )
    try:
        manager._fetch_pack("sample_pack", load_all=True)

        assert fetched_packs == ["sample_pack"]
        assert sorted(requested_paths) == sorted(image_paths)
        assert manager._rows["sample_pack"]["loaded"]
        assert manager.status_label.text() == (
            "25 stickers loaded for Sample pack."
        )
    finally:
        manager.close()


def test_hosted_settings_fetch_sticker_pack_through_server_proxy(monkeypatch):
    client = ServerClientWindow()
    calls = []
    try:
        client.token = "session-token"
        pack = {"id": "sample_pack", "images": ["file-path"]}
        monkeypatch.setattr(
            client,
            "request",
            lambda method, path: (calls.append((method, path)), pack)[-1],
        )

        assert client.fetch_sticker_pack_for_settings("sample_pack") == pack
        assert calls == [("GET", "/api/sticker-packs/sample_pack")]
    finally:
        client.close()


def test_sticker_picker_loads_saved_packs_when_packs_tab_opens(monkeypatch):
    from lab_manager.client import StickerGridDialog

    monkeypatch.setattr("threading.Thread.start", lambda _thread: None)
    dialog = StickerGridDialog(
        saved_packs=[
            {
                "id": "saved_pack",
                "name": "Saved pack",
                "url": "https://t.me/addstickers/saved_pack",
            }
        ]
    )
    dialog.section_tabs.setCurrentIndex(1)
    assert dialog._packs_loaded
    dialog._show_packs([], "")
    assert dialog.pack_list.count() == 2
    assert dialog.pack_list.item(0).data(
        Qt.ItemDataRole.UserRole
    ) == {"kind": "recent"}
    assert dialog.pack_list.item(1).data(
        Qt.ItemDataRole.UserRole
    ) == "saved_pack"
    assert dialog.pack_list.item(1).text() == ""
    assert dialog.pack_list.item(1).toolTip() == "Saved pack"


def test_login_preferences_restore_server_sticker_packs(tmp_path, monkeypatch):
    monkeypatch.setattr("threading.Thread.start", lambda _thread: None)
    themes = ThemeManager(APP, settings_path=tmp_path / "sticker-prefs.json")
    client = ServerClientWindow(theme_manager=themes)
    settings = themes.client_settings
    settings.set("chat_sticker_packs", [{
        "id": "saved_pack",
        "name": "Saved pack",
        "url": "https://t.me/addstickers/saved_pack",
    }])
    client.token = "session-token"
    requested = []

    def request(method, path, payload=None):
        requested.append((method, path, payload))
        return {
            "auto_accept_invites": False,
            "allow_mentions": True,
            "sticker_pack_urls": [
                "https://t.me/addstickers/saved_pack",
                "https://t.me/addstickers/another_pack",
            ],
        }

    monkeypatch.setattr(client, "request", request)
    try:
        client.refresh_chat_invite_preference()

        packs = settings.get("chat_sticker_packs")
        assert [pack["id"] for pack in packs] == [
            "saved_pack",
            "another_pack",
        ]
        assert packs[0]["name"] == "Saved pack"
        assert packs[1]["url"] == (
            "https://t.me/addstickers/another_pack"
        )
        assert requested == [("GET", "/auth/chat-preferences", None)]
    finally:
        client.close()


def test_first_login_migrates_local_sticker_packs_to_account(
    tmp_path, monkeypatch
):
    monkeypatch.setattr("threading.Thread.start", lambda _thread: None)
    themes = ThemeManager(APP, settings_path=tmp_path / "sticker-migration.json")
    client = ServerClientWindow(theme_manager=themes)
    settings = themes.client_settings
    settings.set("chat_sticker_packs", [{
        "id": "legacy_pack",
        "name": "Legacy pack",
    }])
    client.token = "session-token"
    requests = []

    def request(method, path, payload=None):
        requests.append((method, path, payload))
        if method == "GET":
            return {
                "auto_accept_invites": False,
                "allow_mentions": True,
                "sticker_pack_urls": None,
            }
        return payload

    monkeypatch.setattr(client, "request", request)
    try:
        client.refresh_chat_invite_preference()

        assert requests == [
            ("GET", "/auth/chat-preferences", None),
            (
                "PUT",
                "/auth/chat-preferences",
                {"sticker_pack_urls": [
                    "https://t.me/addstickers/legacy_pack",
                ]},
            ),
        ]
    finally:
        client.close()


def test_sticker_picker_pack_context_menu_copies_pack_link(monkeypatch):
    from lab_manager.client import StickerGridDialog

    monkeypatch.setattr("threading.Thread.start", lambda _thread: None)
    dialog = StickerGridDialog(
        saved_packs=[{
            "id": "sample_pack",
            "name": "Sample pack",
            "url": "https://t.me/addstickers/sample_pack",
        }]
    )
    try:
        dialog.section_tabs.setCurrentIndex(1)
        dialog.show()
        APP.processEvents()
        item = dialog.pack_strip.item(1)
        position = dialog.pack_strip.visualItemRect(item).center()
        QTimer.singleShot(0, lambda: trigger_active_menu_action(0))
        dialog.show_saved_pack_context_menu(position)

        assert dialog.pack_strip.contextMenuPolicy() == (
            Qt.ContextMenuPolicy.CustomContextMenu
        )
        assert QApplication.clipboard().text() == (
            "https://t.me/addstickers/sample_pack"
        )
        assert dialog.pack_status.text() == "Sticker pack link copied."
    finally:
        dialog.close()


def test_sticker_picker_fetches_images_off_gui_thread():
    from lab_manager.client import StickerGridDialog

    image = QImage(4, 4, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.red)
    image_buffer = QBuffer()
    assert image_buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(image_buffer, "PNG")
    image_data = bytes(image_buffer.data())
    main_thread_id = threading.get_ident()
    image_thread_ids = []
    requested = []
    fetched = threading.Event()
    preview_loaded = threading.Event()
    dialog = StickerGridDialog(
        sticker_fetcher=lambda _path: {
            "id": "sample_pack",
            "title": "Sample pack",
            "images": ["/api/sticker-packs/sample_pack/files/file_0"],
            "emojis": ["🙂"],
        },
        sticker_image_fetcher=lambda path: (
            requested.append(path),
            image_thread_ids.append(threading.get_ident()),
            image_data,
        )[-1],
    )
    dialog.stickerPackFinished.connect(
        lambda *_args: fetched.set()
    )
    dialog.stickerImageFinished.connect(
        lambda *_args: preview_loaded.set()
    )
    item = QListWidgetItem("Sample pack")
    item.setData(Qt.ItemDataRole.UserRole, "sample_pack")
    try:
        dialog._load_selected_pack(item)
        deadline = time.monotonic() + 5
        while (
            not fetched.is_set() or not preview_loaded.is_set()
        ) and time.monotonic() < deadline:
            APP.processEvents()
            time.sleep(0.01)

        assert fetched.is_set() and preview_loaded.is_set()
        assert requested == ["/api/sticker-packs/sample_pack/files/file_0"]
        assert image_thread_ids and image_thread_ids[0] != main_thread_id
        assert dialog.pack_grid.count() == 1
        sticker_button = dialog.pack_grid.itemAt(0).widget()
        assert not sticker_button.icon().isNull()
        assert dialog.pack_status.text() == "Sample pack — 1 stickers"
    finally:
        dialog.close()


def test_sticker_pack_link_is_saved_only_after_validation(monkeypatch):
    from lab_manager.client import StickerGridDialog

    monkeypatch.setattr("threading.Thread.start", lambda _thread: None)
    dialog = StickerGridDialog()
    added = []
    dialog.addPackRequested.connect(added.append)
    url = "https://t.me/addstickers/sample_pack"

    dialog._pending_pack_add = url
    dialog._show_packs([], "Sticker pack was not found.")
    assert added == []
    assert "Sticker pack was not found." in dialog.pack_status.text()

    dialog._pending_pack_add = url
    dialog._show_packs([{"id": "sample_pack", "name": "Sample pack"}], "")
    assert added == [url]
    dialog.close()


def test_sticker_picker_accepts_telegram_url_from_search_field(monkeypatch):
    from lab_manager.client import StickerGridDialog

    dialog = StickerGridDialog()
    loads = []
    try:
        monkeypatch.setattr(
            dialog, "load_packs", lambda query="": loads.append(query)
        )
        url = "https://t.me/addstickers/sample_pack"
        dialog.pack_search_input.setText(url)
        dialog.search_stickers()

        assert loads == [url]
        assert dialog._pending_pack_add == url
    finally:
        dialog.close()


def test_sticker_picker_searches_saved_stickers_and_uses_pack_icons(
    monkeypatch,
):
    from lab_manager.client import StickerGridDialog

    image = QImage(4, 4, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.blue)
    image_buffer = QBuffer()
    assert image_buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(image_buffer, "PNG")
    image_data = bytes(image_buffer.data())
    monkeypatch.setattr("threading.Thread.start", lambda thread: thread.run())
    dialog = StickerGridDialog()
    try:
        monkeypatch.setattr(dialog, "_fetch_pack_icons", lambda *_args: None)
        dialog._saved_packs_data = [
            {"id": "dog_pack", "name": "Dog pack"}
        ]
        dialog.populate_saved_packs()
        pack_item = dialog._pack_items["dog_pack"]
        assert pack_item.text() == ""
        dialog._on_pack_icon_finished(
            dialog._pack_icon_generation, "dog_pack", image_data
        )
        assert not pack_item.icon().isNull()

        def finish_search(query, _saved_packs, generation):
            assert query == "canine"
            dialog.stickerSearchFinished.emit(
                generation,
                [{
                    "pack_id": "dog_pack",
                    "title": "Dog pack",
                    "emoji": "🐶",
                    "image_data": image_data,
                }],
                "",
            )

        monkeypatch.setattr(dialog, "_fetch_sticker_search", finish_search)
        dialog.pack_search_input.setText("canine")
        dialog.pack_search_input.returnPressed.emit()

        assert dialog.pack_grid.count() == 1
        assert dialog.pack_grid.itemAtPosition(0, 0) is not None
        assert dialog.pack_status.text() == "1 matching stickers."
    finally:
        dialog.close()


def test_sticker_picker_recent_stickers_are_in_pack_strip_and_capped_at_twenty():
    from lab_manager.client import StickerGridDialog

    image_data = []
    for index in range(21):
        image = QImage(2, 2, QImage.Format.Format_ARGB32)
        image.fill(QColor(index, 0, 0))
        image_buffer = QBuffer()
        assert image_buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        assert image.save(image_buffer, "PNG")
        image_data.append(bytes(image_buffer.data()))

    entries = [
        {
            "pack_id": f"pack-{index}",
            "emoji": "🙂",
            "image_data": image_data[index],
        }
        for index in range(19, -1, -1)
    ]
    dialog = StickerGridDialog(recent_stickers=entries)
    selected = []
    dialog.stickerDataPicked.connect(
        lambda *args: selected.append(args)
    )
    try:
        assert [
            dialog.section_tabs.tabText(index)
            for index in range(dialog.section_tabs.count())
        ] == ["Emoji", "Stickers", "GIFs"]
        assert dialog.pack_strip.item(0).toolTip() == "Recently used"
        assert not dialog.pack_strip.item(0).icon().isNull()
        assert dialog.pack_strip.flow() == QListWidget.Flow.LeftToRight
        assert dialog.pack_grid.count() == 20

        dialog.pack_grid.itemAtPosition(0, 0).widget().click()
        assert selected == [("pack-19", "🙂", image_data[19])]

        dialog._remember_sticker("pack-20", "🙂", image_data[20])
        assert len(dialog._recent_stickers) == 20
        assert dialog._recent_stickers[0]["pack_id"] == "pack-20"
        assert "pack-0" not in {
            entry["pack_id"] for entry in dialog._recent_stickers
        }

        dialog._remember_sticker("pack-20", "✨", image_data[20])
        assert sum(
            entry["sticker_id"]
            == hashlib.sha256(image_data[20]).hexdigest()
            and entry["pack_id"] == "pack-20"
            for entry in dialog._recent_stickers
        ) == 1
        assert dialog._recent_stickers[0]["emoji"] == "✨"

        dialog._remember_sticker("other-pack", "✨", image_data[20])
        assert any(
            entry["pack_id"] == "other-pack"
            and entry["sticker_id"]
            == hashlib.sha256(image_data[20]).hexdigest()
            for entry in dialog._recent_stickers
        )
    finally:
        dialog.close()


def test_chat_media_picker_is_cached_as_a_popup(monkeypatch):
    client = ServerClientWindow()
    try:
        monkeypatch.setattr(client, "selected_chat_id", lambda: "room-1")
        client.open_sticker_center()
        picker = client.chat_media_picker
        assert picker.windowFlags() & Qt.WindowType.Popup
        assert picker.windowFlags() & Qt.WindowType.FramelessWindowHint
        initial_icon = client.chat_media_button.icon().cacheKey()
        next_tab = 0 if picker.section_tabs.currentIndex() != 0 else 2
        picker.section_tabs.setCurrentIndex(next_tab)
        assert client.chat_media_button.icon().cacheKey() != initial_icon
        picker.close()

        client.open_sticker_center()
        assert client.chat_media_picker is picker
        assert picker.section_tabs.currentIndex() == next_tab
        picker.close()
    finally:
        client.close()


def test_chat_gifs_animate_inline_and_in_picker_without_global_search(
    monkeypatch,
):
    from PySide6.QtGui import QMovie
    from lab_manager.emoji_library import CATEGORY_ORDER
    from lab_manager.client import StickerGridDialog

    gif_data = base64.b64decode(
        "R0lGODlhAgACAIEAAP8AAAAAAAAAAAAAACH/C05FVFNDQVBFMi4wAwEAAAAh+"
        "QQACAAAACwAAAAAAgACAAAIBgABCAQQEAAh+QQACAAAACwAAAAAAgACAIEA"
        "AP8AAAAAAAAAAAAIBgABCAQQEAA7"
    )
    browser = ChatMessageBrowser()
    cursor = QTextCursor(browser.document())
    assert browser.insert_animated_image(
        cursor,
        gif_data,
        QUrl("chat-attachment://room-1/1"),
        "labmanager://chatfile/room-1/1?name=sample.gif",
    )
    movie, _buffer = browser._animated_images[0]
    assert movie.state() == QMovie.MovieState.Running
    initial_frame = movie.currentFrameNumber()
    QTest.qWait(110)
    assert movie.currentFrameNumber() != initial_frame
    image_position = browser._animated_image_positions[0]["position"]
    browser.discard_overlays_in_range(
        image_position, image_position + 1
    )
    assert browser._animated_images == []
    assert browser.attachment_links == {}

    picker = StickerGridDialog()
    try:
        picker.show()
        APP.processEvents()
        assert picker.emoji_tabs.count() == len(CATEGORY_ORDER)
        assert picker.search_input.parentWidget() is picker.emoji_page
        assert picker.pack_search_input.parentWidget() is picker.packs_page
        assert picker.gif_query_input.parentWidget() is picker.gif_page
        assert [
            picker.section_tabs.tabText(index)
            for index in range(picker.section_tabs.count())
        ] == ["Emoji", "Stickers", "GIFs"]
        assert all(
            not picker.section_tabs.tabIcon(index).isNull()
            for index in range(picker.section_tabs.count())
        )
        picker.search_input.setText("fire")
        emoji_buttons = dict(picker.grid_buttons)
        assert "🔥" in emoji_buttons
        assert "😀" not in emoji_buttons
        search_positions = [
            (row, column)
            for row in range(picker.emoji_search_grid.rowCount())
            for column in range(picker.emoji_search_grid.columnCount())
            if picker.emoji_search_grid.itemAtPosition(row, column) is not None
        ]
        assert search_positions == [
            (index // 8, index % 8)
            for index in range(picker.emoji_search_grid.count())
        ]
        assert StickerGridDialog.sticker_matches_search(
            "fire", "Sample pack", "🔥"
        )
        assert not StickerGridDialog.sticker_matches_search(
            "fire", "Sample pack", "😂"
        )
        assert StickerGridDialog.sticker_matches_search(
            "sad", "Sample pack", "😢"
        )
        assert StickerGridDialog.sticker_matches_search(
            "sad", "Sample pack", "🙁"
        )
        monkeypatch.setattr("threading.Thread.start", lambda _thread: None)
        picker._show_gifs(
            [{"url": "https://example.test/preview.gif", "title": "Sample"}],
            "",
        )
        assert picker._gif_buttons[0].set_preview_data(gif_data)
        assert picker._gif_buttons[0].size() == QSize(220, 180)
        assert picker._gif_buttons[0]._movie is not None
        assert picker._gif_buttons[0]._movie.state() == QMovie.MovieState.Running
        scaled_size = picker._gif_buttons[0]._movie.scaledSize()
        assert scaled_size.width() == scaled_size.height()
        assert scaled_size.width() <= 212
        assert scaled_size.height() <= 172
    finally:
        browser.clear_animated_images()
        browser.close()
        picker.close()


def test_offline_settings_save_time_format_preference(tmp_path):
    old_date_format = APP.property("labmanager_date_format")
    old_time_format = APP.property("labmanager_time_format")
    database = Database(str(tmp_path / "date-time.sqlite3"))
    themes = ThemeManager(APP, settings_path=tmp_path / "client-settings.json")
    settings = SettingsDialog(themes, database)
    try:
        assert [
            settings.settings_tabs.tabText(index)
            for index in range(settings.settings_tabs.count())
        ] == ["UI", "Data", "Sound", "Shortcuts", "Chat", "Notifications"]
        sound_tab = next(
            settings.settings_tabs.widget(index)
            for index in range(settings.settings_tabs.count())
            if settings.settings_tabs.tabText(index) == "Sound"
        )
        assert sound_tab.findChild(QScrollArea) is not None
        sound_alarm = settings.sound_notification_controls["alarms"]
        notification_alarm = settings.notification_controls["alarms"]
        settings.desktop_notifications.setChecked(False)
        assert all(
            preference["enabled"]
            for preference in themes.client_settings.get(
                "notification_preferences"
            ).values()
        )
        assert not sound_alarm["volume"].isHidden()
        assert set(notification_alarm) == {"enabled"}
        for event_type in settings.notification_controls:
            assert settings.notification_controls[event_type][
                "enabled"
            ].isChecked()
            assert not settings.notification_controls[event_type][
                "enabled"
            ].isEnabled()
            assert settings.sound_notification_controls[event_type][
                "enabled"
            ].isChecked()
            assert not settings.sound_notification_controls[event_type][
                "enabled"
            ].isEnabled()
        settings.desktop_notifications.setChecked(True)
        assert all(
            controls["enabled"].isEnabled()
            for controls in settings.notification_controls.values()
        )
        assert all(
            controls["enabled"].isChecked()
            for controls in settings.notification_controls.values()
        )
        settings.desktop_notifications.setChecked(False)
        sound_scroll = sound_tab.findChild(QScrollArea)
        sound_layout = sound_tab.layout()
        assert sound_layout.indexOf(sound_scroll) < sound_layout.indexOf(
            settings.mute_all_toggle
        )
        notifications_tab = next(
            settings.settings_tabs.widget(index)
            for index in range(settings.settings_tabs.count())
            if settings.settings_tabs.tabText(index) == "Notifications"
        )
        assert not notifications_tab.findChildren(QSlider)
        assert not notifications_tab.findChildren(QComboBox)
        assert not any(
            button.text() == "Test"
            for button in notifications_tab.findChildren(QPushButton)
        )
        for tab in (sound_tab, notifications_tab):
            assert not any(
                label.text() in {"Notification sounds", "Notification types"}
                for label in tab.findChildren(QLabel)
            )
        sound_alarm["volume"].setValue(37)
        sound_alarm["sound"].setCurrentIndex(
            sound_alarm["sound"].findData("hint")
        )
        selected = "%I:%M %p"
        settings.time_format_combo.setCurrentIndex(
            settings.time_format_combo.findData(selected)
        )
        settings.trash_retention_days.setValue(14)
        assert themes.client_settings.get("time_format") == selected
        assert APP.property("labmanager_time_format") == selected
        buttons = {
            button.text(): button
            for button in settings.findChildren(QPushButton)
            if button.text() in {"Close", "Save"}
        }
        assert set(buttons) == {"Close", "Save"}
        buttons["Save"].click()
        assert settings.result() == QDialog.DialogCode.Accepted
        assert database.get_setting("trash_retention_days") == 14
        assert themes.client_settings.get(
            "notification_preferences"
        )["alarms"] == {
            "enabled": True,
            "volume": 37,
            "sound": "hint",
        }
    finally:
        settings.close()
        database.close()
        APP.setProperty("labmanager_date_format", old_date_format)
        APP.setProperty("labmanager_time_format", old_time_format)


def test_manager_notification_cards_follow_desktop_toggle():
    client = ServerClientWindow()
    try:
        notification_enabled = {
            key: controls["enabled"].isChecked()
            for key, controls in client.manager_notification_controls.items()
        }
        client.manager_desktop_notifications.setChecked(False)
        sound_tab = next(
            client.manager_settings_tabs.widget(index)
            for index in range(client.manager_settings_tabs.count())
            if client.manager_settings_tabs.tabText(index) == "Sound"
        )
        notification_tab = next(
            client.manager_settings_tabs.widget(index)
            for index in range(client.manager_settings_tabs.count())
            if client.manager_settings_tabs.tabText(index) == "Notifications"
        )
        sound_scroll = sound_tab.findChild(QScrollArea)
        sound_layout = sound_tab.layout()
        assert sound_scroll is not None
        assert sound_layout.indexOf(sound_scroll) < sound_layout.indexOf(
            client.manager_mute_all
        )
        for controls in (
            client.manager_notification_controls,
            client.manager_sound_notification_controls,
        ):
            for key, event_controls in controls.items():
                assert (
                    event_controls["enabled"].isChecked()
                    == notification_enabled[key]
                )
                assert not event_controls["enabled"].isEnabled()
        client.manager_desktop_notifications.setChecked(True)
        for controls in (
            client.manager_notification_controls,
            client.manager_sound_notification_controls,
        ):
            for key, event_controls in controls.items():
                assert (
                    event_controls["enabled"].isChecked()
                    == notification_enabled[key]
                )
                assert event_controls["enabled"].isEnabled()
        for tab in (sound_tab, notification_tab):
            assert not any(
                label.text() in {"Notification sounds", "Notification types"}
                for label in tab.findChildren(QLabel)
            )
    finally:
        client.close()


def test_reagent_form_tabs_and_binary_fields_are_checkboxes():
    dialog = ReagentDialog()
    assert dialog.scroll_area.widget() is dialog.body
    assert isinstance(dialog.fields["light_sensitivity"], QCheckBox)
    assert not dialog.fields["ph_min"].isEnabled()
    dialog.fields["has_ph"].setChecked(True)
    assert dialog.fields["ph_min"].isEnabled()
    assert not dialog.fields["ph_max"].isEnabled()
    assert dialog.ph_mode.currentData() == "single"
    dialog.ph_mode.setCurrentIndex(dialog.ph_mode.findData("range"))
    assert dialog.fields["ph_max"].isEnabled()
    assert dialog.fields["ph_min"].placeholderText() == "0–14"
    dialog.ph_min.setText("7")
    dialog.ph_mode.setCurrentIndex(dialog.ph_mode.findData("single"))
    assert dialog.values()["ph_min"] == dialog.values()["ph_max"] == "7"
    assert dialog.values()["ph"] == "7"
    dialog.fields["light_sensitivity"].setChecked(True)
    assert dialog.values()["light_sensitivity"] == "Yes"
    dialog.fields["light_sensitivity"].setChecked(False)
    assert dialog.values()["light_sensitivity"] == "No"
    dialog.show()
    APP.processEvents()
    assert [dialog.tabs.tabText(index) for index in range(dialog.tabs.count())] == [
        "General", "Chemical", "Storage", "Safety",
    ]
    assert dialog.tabs.currentIndex() == 0


def test_tokens_required_labels_and_select_only_dropdowns(tmp_path):
    database = Database(str(tmp_path / "tokens.sqlite3"))
    database.execute(
        "INSERT INTO reagents (name, tags) VALUES ('Salt', 'buffer,stain')"
    )
    reagent = ReagentDialog(database=database)
    mixture = MixtureDialog(database)
    protocol = ProtocolDialog(database=database)
    inventory = InventoryDialog(database=database)
    try:
        general = reagent.tabs.widget(0).layout()
        required_name = general.itemAt(
            0, QFormLayout.ItemRole.LabelRole
        ).widget()
        assert "<u>Name</u>" in required_name.text()
        assert "#c62828" in required_name.text()

        reagent.fields["alternative_names"].editor.setText("table salt")
        QTest.keyClick(reagent.fields["alternative_names"].editor, Qt.Key.Key_Return)
        reagent.tags.editor.setText("buff")
        reagent.tags.refresh_suggestions()
        assert [
            reagent.tags.suggestions.item(i).text()
            for i in range(reagent.tags.suggestions.count())
        ] == ["buffer"]
        QTest.keyClick(reagent.tags.editor, Qt.Key.Key_Return)
        assert reagent.values()["alternative_names"] == "table salt"
        assert reagent.values()["tags"] == "buff"

        assert not reagent._form_fields[0].isEditable()
        assert not mixture.state.isEditable()
        assert not mixture.batch_unit.isEditable()
        assert not protocol.difficulty.isEditable()
        assert not hasattr(protocol, "category")
        assert not hasattr(inventory, "category")
        assert not inventory.unit.isEditable()
        for dialog in (reagent, mixture, protocol, inventory):
            tabs = dialog.tabs if hasattr(dialog, "tabs") else dialog.details_tabs
            assert tabs.currentIndex() == 0
    finally:
        for dialog in (reagent, mixture, protocol, inventory):
            dialog.close()
        database.close()


def test_form_tabs_switch_with_keyboard_shortcuts():
    dialog = ReagentDialog()
    try:
        dialog.show()
        APP.processEvents()
        QTest.keyClick(dialog, Qt.Key.Key_Right, Qt.KeyboardModifier.AltModifier)
        APP.processEvents()
        assert dialog.tabs.currentIndex() == 1
        QTest.keyClick(
            dialog,
            Qt.Key.Key_Left,
            Qt.KeyboardModifier.AltModifier,
        )
        APP.processEvents()
        assert dialog.tabs.currentIndex() == 0
    finally:
        dialog.close()


def test_table_search_syntax_group_visibility_and_header_width():
    table = SearchTable(
        ["Name", "Aliases", "Tags"],
        column_groups={"General": [0], "Details": [1, 2]},
    )
    table.resize(800, 320)
    table.set_rows([
        ["Sodium chloride", "table salt", "buffer"],
        ["Water", "aqua", "solvent"],
    ])
    table.show()
    APP.processEvents()
    table.search.setText("$table")
    APP.processEvents()
    assert not table.table.isRowHidden(0)
    assert table.table.isRowHidden(1)
    table.search.setText("#solv")
    APP.processEvents()
    assert table.table.isRowHidden(0)
    assert not table.table.isRowHidden(1)
    general_action = table.columns_menu.actions()[0]
    general_action.setChecked(False)
    APP.processEvents()
    assert table.table.isColumnHidden(0)
    general_action.setChecked(True)
    APP.processEvents()
    assert not table.table.isColumnHidden(0)
    assert all(
        table.table.columnWidth(index) >= 140
        for index in range(table.table.columnCount())
    )
    assert sum(
        table.table.columnWidth(index)
        for index in range(table.table.columnCount())
    ) >= table.table.viewport().width()
    table.close()


def test_date_edit_displays_selected_format_but_persists_iso():
    old_format = APP.property("labmanager_date_format")
    APP.setProperty("labmanager_date_format", "dd/MM/yyyy")
    try:
        date_edit = DateEdit("2026-03-04")
        assert date_edit.calendarPopup()
        assert date_edit.lineEdit().text() == "04/03/2026"
        assert date_edit.text() == "2026-03-04"
        date_edit.close()
    finally:
        APP.setProperty("labmanager_date_format", old_format)


def test_datetime_format_preference_formats_date_and_time_separately():
    old_date_format = APP.property("labmanager_date_format")
    old_time_format = APP.property("labmanager_time_format")
    APP.setProperty("labmanager_date_format", "dd/MM/yyyy")
    APP.setProperty("labmanager_time_format", "%H:%M")
    value = "2026-03-04T15:06:00+00:00"
    try:
        local = datetime.fromisoformat(value).astimezone()
        expected = f"{local:%d/%m/%Y %H:%M}"
        assert format_datetime(value) == expected
        naive_utc = datetime.fromisoformat("2026-03-04 15:06:00").replace(
            tzinfo=timezone.utc
        )
        expected_naive = f"{naive_utc.astimezone():%d/%m/%Y %H:%M}"
        assert format_datetime("2026-03-04 15:06:00") == expected_naive
        assert format_datetime("2026-03-04") == "2026-03-04"
    finally:
        APP.setProperty("labmanager_date_format", old_date_format)
        APP.setProperty("labmanager_time_format", old_time_format)


def test_time_tool_completion_uses_alarm_and_timer_preferences(
    monkeypatch, tmp_path
):
    client = ServerClientWindow()
    sounds = []
    try:
        client.client_settings = ClientSettings(
            tmp_path / "time-tool-settings.json"
        )
        client.client_settings.set("desktop_notifications", True)
        monkeypatch.setattr(
            client,
            "play_notification_sound",
            lambda **kwargs: sounds.append(kwargs),
        )
        monkeypatch.setattr(
            QSystemTrayIcon,
            "isSystemTrayAvailable",
            staticmethod(lambda: False),
        )
        client.notify_time_tool("alarms", "Daily alarm")
        assert sounds == [{"notification_type": "alarms"}]

        widget = client.time_tools_tab
        widget.records["Timer"].append({
            "name": "Tea timer",
            "remaining": 0.0,
            "started_at": time.monotonic() - 1,
            "active": True,
            "fired": False,
        })
        widget.refresh_displays()
        assert sounds[-1] == {"notification_type": "timers"}
        widget.records["Alarm"].append({
            "name": "Daily alarm",
            "due_at": time.time() - 1,
            "active": True,
            "fired": False,
            "repeat": "none",
        })
        widget.refresh_displays()
        assert sounds[-1] == {"notification_type": "alarms"}

        preferences = client.client_settings.get("notification_preferences")
        preferences["timers"]["enabled"] = False
        client.client_settings.set("notification_preferences", preferences)
        client.notify_time_tool("timers", "Tea timer")
        assert sounds == [
            {"notification_type": "alarms"},
            {"notification_type": "timers"},
            {"notification_type": "alarms"},
        ]

        client.client_settings.set("desktop_notifications", False)
        client.notify_time_tool("alarms", "Daily alarm")
        assert len(sounds) == 3
    finally:
        client.close()


def test_inventory_low_stock_notifies_on_each_low_stock_transition(
    monkeypatch, tmp_path
):
    client = ServerClientWindow()
    notified = []
    sounds = []
    notify_low_stock = client.notify_inventory_low_stock
    try:
        client.client_settings = ClientSettings(
            tmp_path / "inventory-notification-settings.json"
        )
        client.token = "session"
        client.entity_type.setCurrentIndex(
            client.entity_type.findData("inventory")
        )
        monkeypatch.setattr(
            client, "has_record_type_permission", lambda *_args: True
        )
        monkeypatch.setattr(client, "has_permission", lambda *_args: True)
        records = [{
            "id": 17,
            "name": "Buffer",
            "quantity": 2,
            "critical_threshold": 5,
        }]
        monkeypatch.setattr(
            client,
            "request_list",
            lambda path: records if path == "/api/lab/inventory" else [],
        )
        monkeypatch.setattr(
            client,
            "notify_inventory_low_stock",
            lambda name: notified.append(name),
        )

        client.refresh_records()
        client.refresh_records()
        assert notified == ["Buffer"]

        records[0]["quantity"] = 8
        client.refresh_records()
        records[0]["quantity"] = 4
        client.refresh_records()
        assert notified == ["Buffer", "Buffer"]
        monkeypatch.setattr(
            client, "notify_inventory_low_stock", notify_low_stock
        )
        monkeypatch.setattr(
            client,
            "play_notification_sound",
            lambda **kwargs: sounds.append(kwargs),
        )
        monkeypatch.setattr(
            QSystemTrayIcon,
            "isSystemTrayAvailable",
            staticmethod(lambda: False),
        )
        client.notify_inventory_low_stock("Buffer")
        assert sounds == [
            {"notification_type": "inventory_low_stock"}
        ]
    finally:
        client.token = ""
        client.close()


def test_time_tool_tray_menu_can_disable_and_cancel_records(monkeypatch):
    monkeypatch.setattr(
        QSystemTrayIcon,
        "isSystemTrayAvailable",
        staticmethod(lambda: True),
    )
    monkeypatch.setattr(
        QDialog,
        "exec",
        lambda _dialog: QDialog.DialogCode.Accepted,
    )
    widget = TimeToolsWidget()
    try:
        widget.create_record("Alarm")
        alarm = widget.records["Alarm"][0]
        menu = widget.tray_icon.contextMenu()
        widget._populate_tray_menu()
        show_row = menu.actions()[0]
        assert show_row.objectName() == "timeToolTrayRow"
        opened = []
        monkeypatch.setattr(
            widget,
            "_show_record_window",
            lambda record: opened.append(record),
        )
        show_row.trigger()
        assert opened == [alarm]
        alarm_menu = menu.actions()[0].menu()
        assert alarm_menu is not None
        assert [action.text() for action in alarm_menu.actions()] == [
            "Disable",
            "Cancel",
        ]

        alarm_menu.actions()[0].trigger()
        assert alarm["active"] is False
        widget._populate_tray_menu()
        alarm_menu = menu.actions()[0].menu()
        assert alarm_menu.actions()[0].text() == "Enable"
        alarm_menu.actions()[-1].trigger()
        assert widget.records["Alarm"] == []
    finally:
        if widget.tray_icon is not None:
            widget.tray_icon.hide()
        widget.close()


def test_chat_member_mentions_and_time_tools(monkeypatch):
    client = ServerClientWindow()
    notifications = []
    widget = TimeToolsWidget(
        on_complete=lambda kind, name: notifications.append((kind, name))
    )
    original_exec = QDialog.exec
    try:
        client.user = {"id": "self", "role": "user"}
        client.chat_members_data = [
            {"id": "self", "username": "Self"},
            {"id": "member-1", "username": "Bob"},
        ]
        monkeypatch.setattr(client, "selected_chat_id", lambda: "room-1")
        client.chat_entry.setPlainText("@")
        cursor = client.chat_entry.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        client.chat_entry.setTextCursor(cursor)
        client.update_chat_mention_suggestions()
        assert client._chat_mention_start == 0
        assert client._chat_mention_end == 1
        assert client._chat_mention_candidates == [
            {"id": "member-1", "username": "Bob"}
        ]
        client.insert_chat_mention("member-1")
        assert client.chat_entry.toPlainText() == "@Bob "
        assert client.pending_chat_mentions == {"member-1"}

        def accept_time_tool_dialog(dialog):
            assert not dialog.findChildren(QSlider)
            if dialog.windowTitle() == "Add alarm":
                alarm_date = dialog.findChild(QDateEdit, "alarmDate")
                alarm_time = dialog.findChild(QTimeEdit, "alarmTime")
                repeat = dialog.findChild(QComboBox)
                assert alarm_date is not None
                assert alarm_time is not None
                assert alarm_date.displayFormat() == "yyyy-MM-dd"
                assert alarm_time.displayFormat() == "HH:mm"
                alarm_date.setDate(QDate(2026, 12, 24))
                alarm_time.setTime(QTime(14, 37))
                assert repeat is not None
                repeat.setCurrentIndex(repeat.findData("week"))
            return QDialog.DialogCode.Accepted

        monkeypatch.setattr(QDialog, "exec", accept_time_tool_dialog)
        widget.create_record("Timer")
        widget.create_record("Timer")
        widget.create_record("Stopwatch")
        assert len(widget.records["Timer"]) == 2
        assert len(widget.records["Stopwatch"]) == 1
        assert widget.tabs.count() == 3
        assert widget.clock_display.text()

        timer = widget.records["Timer"][0]
        timer["remaining"] = 0
        timer["started_at"] = time.monotonic() - 1
        widget.refresh_displays()
        assert notifications == [("timers", "Timer 1")]

        widget.create_record("Alarm")
        alarm = widget.records["Alarm"][0]
        assert alarm["repeat"] == "week"
        scheduled = datetime.fromtimestamp(alarm["due_at"]).astimezone()
        assert (scheduled.hour, scheduled.minute) == (14, 37)
        alarm["due_at"] = time.time() - 1
        widget.refresh_displays()
        assert notifications[-1] == ("alarms", "Alarm 1")
        assert alarm["active"] is True
        assert alarm["due_at"] > time.time()

        floating_toggle = timer["card"].findChild(QCheckBox)
        floating_toggle.setChecked(True)
        assert timer["floating"].isVisible()
        floating_toggle.setChecked(False)
        assert timer["floating"] is None
        assert [checkbox.text() for checkbox in timer["card"].findChildren(
            QCheckBox
        )] == ["Floating"]
    finally:
        QDialog.exec = original_exec
        widget.clock.stop()
        widget.close()


def test_files_tab_separates_field_files_and_removes_only_extra_files(tmp_path):
    database = Database(str(tmp_path / "files.sqlite3"))
    database.attachments_dir = tmp_path / "attachments"
    reagent_id = database.execute(
        "INSERT INTO reagents (name) VALUES ('Salt')"
    ).lastrowid
    field_file = tmp_path / "sds.pdf"
    field_file.write_text("Safety data", encoding="utf-8")
    extra_file = tmp_path / "certificate.txt"
    extra_file.write_text("Certificate", encoding="utf-8")
    dialog = ReagentDialog(
        dict(database.fetchone("SELECT * FROM reagents WHERE id=?", (reagent_id,))),
        database,
    )
    try:
        dialog.fields["sds_path"].setText(str(field_file))
        files = dialog.files_tab
        files.refresh()
        field_item = files.files.item(0)
        assert field_item.text().startswith("Field: Safety Data Sheet")
        files.files.setCurrentItem(field_item)
        assert not files.remove_button.isEnabled()

        files.pending_adds.append(str(extra_file))
        files.refresh()
        extra_item = files.files.item(1)
        assert extra_item.text().startswith("Extra file (pending)")
        files.files.setCurrentItem(extra_item)
        assert files.remove_button.isEnabled()
        files.save_changes(reagent_id)
        attachment = database.attachments_for("reagent", reagent_id)[0]
        copied_path = Path(attachment["file_path"])
        assert copied_path.is_file()

        for index in range(files.files.count()):
            item = files.files.item(index)
            if item.text().startswith("Extra file"):
                files.files.setCurrentItem(item)
                break
        files.remove_selected()
        files.save_changes(reagent_id)
        assert database.attachments_for("reagent", reagent_id) == []
        assert not copied_path.exists()
        assert files.files.count() == 1
    finally:
        dialog.close()
        database.close()


def test_creation_forms_show_requested_general_fields():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "forms.sqlite3"))
        forms = (
            (ReagentDialog(), 7),
            (MixtureDialog(database), 7),
            (ProtocolDialog(database=database), 7),
            (JournalDialog(database), 2),
        )
        inventory = InventoryDialog(database=database)
        forms += ((inventory, 5),)
        try:
            for dialog, required_rows in forms:
                tabs = dialog.tabs if hasattr(dialog, "tabs") else dialog.details_tabs
                general = tabs.widget(0)
                assert general.layout().rowCount() == required_rows
        finally:
            for dialog, _ in forms:
                dialog.close()
            database.close()


def test_reagent_and_mixture_tabs_share_fields_and_persist_ordered_steps(tmp_path):
    database = Database(tmp_path / "chemical-forms.sqlite3")
    first_id = database.execute(
        "INSERT INTO reagents (name, physical_state) VALUES ('Water', 'Liquid')"
    ).lastrowid
    second_id = database.execute(
        "INSERT INTO reagents (name, physical_state) VALUES ('Salt', 'Solid')"
    ).lastrowid
    reagent = ReagentDialog(database=database)
    reagent.name.setText("Buffer")
    reagent.fields["physical_state"].setCurrentText("Liquid")
    reagent.fields["storage_temperature"].setText("4")
    reagent.fields["has_ph"].setChecked(True)
    reagent.ph_mode.setCurrentIndex(reagent.ph_mode.findData("range"))
    reagent.fields["ph_min"].setText("6.5")
    reagent.fields["ph_max"].setText("7.5")
    reagent.fields["tags"].setText("Buffers, pH")
    reagent_values = reagent.values()
    assert reagent._form_fields[0].currentText() == "Liquid"
    assert reagent._temperature_fields[0].text() == "4"
    assert reagent_values["ph"] == "6.5–7.5"
    assert reagent_values["tags"] == "Buffers, pH"
    columns = list(reagent_values)
    reagent_id = database.inserted_id(database.execute(
        f"INSERT INTO reagents ({', '.join(columns)}) "
        f"VALUES ({', '.join('?' for _ in columns)})",
        tuple(reagent_values[column] for column in columns),
    ))
    assert database.fetchone(
        "SELECT physical_state, storage_temperature, ph_min, ph_max FROM reagents WHERE id=?",
        (reagent_id,),
    )["ph_max"] == "7.5"

    mixture = MixtureDialog(database)
    mixture.name.setText("Working buffer")
    mixture.state_chemical.setCurrentText("Liquid")
    mixture.temperature_storage.setText("4")
    mixture.has_ph.setChecked(True)
    mixture.ph_mode.setCurrentIndex(mixture.ph_mode.findData("range"))
    mixture.ph_min.setText("6.8")
    mixture.ph_max.setText("7.2")
    editor = mixture.steps_editor
    editor.kind.setCurrentIndex(editor.kind.findData("reagent"))
    editor.record.setCurrentIndex(editor.record.findData(first_id))
    assert [editor.unit.itemText(index) for index in range(editor.unit.count())] == [
        "nL", "uL", "mL", "L",
    ]
    editor.quantity.setValue(90)
    editor.unit.setCurrentText("mL")
    editor.save_step.click()
    editor.kind.setCurrentIndex(editor.kind.findData("reagent"))
    editor.record.setCurrentIndex(editor.record.findData(second_id))
    assert [editor.unit.itemText(index) for index in range(editor.unit.count())] == [
        "ng", "ug", "mg", "g",
    ]
    editor.quantity.setValue(10)
    editor.unit.setCurrentText("g")
    editor.note.setPlainText("Add slowly")
    editor.save_step.click()
    editor.kind.setCurrentIndex(editor.kind.findData("note"))
    editor.note.setPlainText("Mix until dissolved")
    editor.save_step.click()
    editor.step_selector.setCurrentRow(0)
    editor.quantity.setValue(95)
    editor.save_step.click()
    assert editor.step_selector.currentRow() == 3
    editor.step_selector.setCurrentRow(2)
    editor.remove_step.click()
    assert editor.step_selector.currentRow() == 2
    assert editor.step_selector.count() == 3
    editor.kind.setCurrentIndex(editor.kind.findData("note"))
    editor.note.setPlainText("Mix until dissolved")
    editor.save_step.click()
    assert [step["component_type"] for step in mixture.component_values()] == [
        "reagent", "reagent", "note",
    ]
    assert mixture.component_values()[0]["quantity"] == 95
    assert mixture.state.currentText() == "Liquid"
    assert mixture.storage_temperature.text() == "4"
    page = ReagentsPage(database)
    page.save_mixture_dialog(mixture)
    saved = database.fetchone(
        "SELECT id, physical_state, storage_temperature, ph, tags FROM mixtures WHERE name=?",
        ("Working buffer",),
    )
    assert saved["physical_state"] == "Liquid"
    assert saved["storage_temperature"] == "4"
    assert saved["ph"] == "6.8–7.2"
    links = database.mixture_components(saved["id"])
    assert links[1]["parent_component_id"] is None
    assert links[1]["step_notes"] == "Add slowly"
    assert links[2]["component_type"] == "note"
    assert links[2]["component_id"] is None
    assert links[2]["step_notes"] == "Mix until dissolved"
    database.close()


def test_protocol_general_fields_and_extended_step_fields_persist(tmp_path):
    database = Database(tmp_path / "protocol-fields.sqlite3")
    dialog = ProtocolDialog(database=database)
    dialog.name.setText("Prepare buffer")
    dialog.description.setPlainText("Mix the solution.")
    dialog.equipment.setPlainText("Beaker")
    dialog.requires_booking.setChecked(True)
    dialog.steps.setItem(0, 0, QTableWidgetItem("Dissolve the salt"))
    dialog.steps.setItem(0, 1, QTableWidgetItem("Balance"))
    dialog.steps.item(0, 2).setCheckState(Qt.CheckState.Checked)
    dialog.steps.setItem(0, 3, QTableWidgetItem("5 min"))
    dialog.steps.setItem(0, 4, QTableWidgetItem("Sodium chloride"))
    dialog.steps.setItem(0, 5, QTableWidgetItem("5 g"))
    dialog.steps.setItem(0, 6, QTableWidgetItem("g"))
    protocol_id = database.inserted_id(database.execute(
        "INSERT INTO protocols (name, protocol_format, description, equipment, requires_booking) "
        "VALUES (?, ?, ?, ?, ?)",
        (dialog.name.text(), "steps", dialog.description.toPlainText(),
         dialog.equipment.toPlainText(), "Yes"),
    ))
    from lab_manager.pages import ProtocolsPage
    ProtocolsPage(database).save_steps(protocol_id, dialog)
    step = database.fetchone(
        "SELECT equipment, requires_booking, duration, reagent_name, reagent_quantity, reagent_unit "
        "FROM protocol_steps WHERE protocol_id=?",
        (protocol_id,),
    )
    assert dict(step) == {
        "equipment": "Balance",
        "requires_booking": "Yes",
        "duration": "5 min",
        "reagent_name": "Sodium chloride",
        "reagent_quantity": "5 g",
        "reagent_unit": "g",
    }
    dialog.format.setCurrentIndex(dialog.format.findData("markdown"))
    assert not dialog.content_panel.isHidden()
    assert dialog.steps.isHidden()
    dialog.format.setCurrentIndex(dialog.format.findData("steps"))
    assert dialog.content_panel.isHidden()
    assert not dialog.steps.isHidden()
    database.close()


def test_remote_protocol_editor_round_trips_booking_and_step_details():
    window = ServerClientWindow()
    record = {
        "entity": {
            "name": "Rinse",
            "protocol_format": "steps",
            "description": "Rinse the sample.",
            "requires_booking": "Yes",
        },
        "steps": [{
            "step_number": 1,
            "instructions": "Add buffer",
            "equipment": "Pipette",
            "requires_booking": "Yes",
            "duration": "2 min",
            "reagent_name": "Buffer",
            "reagent_quantity": "5",
            "reagent_unit": "mL",
            "temperature": "20 C",
            "notes": "Mix gently",
            "warnings": "",
        }],
    }
    dialog = window.make_editor("protocol", record)
    try:
        payload = window.record_payload("protocol", dialog)
        assert payload["protocol_format"] == "steps"
        assert payload["requires_booking"] == "Yes"
        assert payload["steps"][0]["equipment"] == "Pipette"
        assert payload["steps"][0]["requires_booking"] == "Yes"
        assert payload["steps"][0]["reagent_name"] == "Buffer"
        assert payload["steps"][0]["reagent_quantity"] == "5"
    finally:
        dialog.close()
        window.close()


def test_table_headers_wrap_and_sidebar_collapses_to_icons():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "navigation.sqlite3"))
        themes = ThemeManager(APP, settings_path=Path(directory) / "settings.json")
        themes.apply_saved_theme()
        window = MainWindow(database, themes)
        try:
            window.show()
            window.tabs.setCurrentWidget(window.data_tab)
            QTest.qWait(50)
            table = window.records
            header = table.horizontalHeader()
            assert header.minimumSectionSize() >= 140
            assert table.horizontalScrollBarPolicy() == (
                Qt.ScrollBarPolicy.ScrollBarAsNeeded
            )
            long_header = next(
                index for index in range(table.columnCount())
                if len(table.horizontalHeaderItem(index).text()) > 28
            )
            table.setColumnHidden(long_header, False)
            header.resizeSection(long_header, 140)
            header.update_wrapped_height()
            assert header.height() > 46
            window.toggle_manager_sidebar()
            QTest.qWait(260)
            assert window.manager_sidebar.width() < 100
            assert all(
                not button.text() and not button.icon().isNull()
                for key, button in window.manager_nav_buttons.items()
                if not button.isHidden()
            )
            window.toggle_manager_sidebar()
            QTest.qWait(260)
            assert window.manager_sidebar.width() > 200
        finally:
            window.close()


def test_reagent_mixture_and_protocol_dialogs_share_export_controls(tmp_path):
    database = Database(tmp_path / "print-export.sqlite3")
    dialogs = [
        ReagentDialog(database=database),
        MixtureDialog(database),
        ProtocolDialog(database=database),
    ]
    try:
        for dialog in dialogs:
            export_button = next(
                button for button in dialog.findChildren(QToolButton)
                if button.menu() is not None
            )
            assert [action.text() for action in export_button.menu().actions()] == [
                "Export JSON…",
                "Save as PDF…",
                "Print…",
            ]
            footer_buttons = [
                button.text()
                for button in dialog.findChildren(QPushButton)
                if button.text() in {"Close", "Save"}
            ]
            assert footer_buttons[-2:] == ["Close", "Save"]
    finally:
        for dialog in dialogs:
            dialog.close()
        database.close()


def test_remote_mixture_edit_preserves_hidden_metadata():
    window = ServerClientWindow()
    dialog = RemoteMixtureDialog(
        lambda _method, _path, _payload=None: [],
        {
            "id": 7,
            "name": "Buffer",
            "ghs_classification": "Existing safety details",
            "storage_location": "Cold room",
        },
    )
    try:
        export_button = next(
            button for button in dialog.findChildren(QToolButton)
            if button.menu() is not None
        )
        assert [action.text() for action in export_button.menu().actions()] == [
            "Export JSON…",
            "Save as PDF…",
            "Print…",
        ]
        assert dialog.scroll_area.widget().layout().indexOf(dialog.tabs) >= 0
        assert dialog.tabs.count() == 5
        components_index = next(
            index
            for index in range(dialog.tabs.count())
            if dialog.tabs.tabText(index) == "Components"
        )
        assert dialog.tabs.widget(components_index).isAncestorOf(
            dialog.ph_editor
        )
        assert dialog.width() <= 960
        assert dialog.height() <= 760
        payload = window.record_payload("mixture", dialog)
        assert payload["ghs_classification"] == "Existing safety details"
        assert payload["storage_location"] == "Cold room"
    finally:
        dialog.close()
        window.close()


def test_hosted_record_view_uses_read_only_form_fields():
    window = ServerClientWindow()
    dialog = window.make_editor(
        "reagent",
        {
            "entity": {
                "name": "Salt",
                "formula": "NaCl",
                "created_at": "2026-01-01T10:00:00+00:00",
                "modified_at": "2026-02-01T10:00:00+00:00",
            },
            "created_by": "chemist",
            "edited_by": "manager",
        },
        read_only=True,
    )
    try:
        assert dialog.name.text() == "Salt"
        assert dialog.fields["formula"].text() == "NaCl"
        assert dialog.name.isReadOnly()
        displayed_labels = {
            label.text()
            for label in dialog.findChildren(QLabel)
        }
        assert {
            "Created", "Last edited", "Created by", "Edited by",
        } <= displayed_labels
        assert all(
            button.isHidden()
            for button in dialog.findChildren(QPushButton)
            if button.text().startswith("Save")
        )
    finally:
        dialog.close()
        window.close()


def test_remote_mixture_exposes_shared_fields_and_sequential_steps():
    records = {
        "reagent": [
            {"id": 3, "name": "Salt", "archived": False, "tags": "salt,buffer",
             "physical_state": "Solid"},
            {"id": 4, "name": "Water", "archived": False, "tags": "water",
             "physical_state": "Liquid"},
        ],
        "mixture": [],
    }
    dialog = RemoteMixtureDialog(
        lambda _method, path, _payload=None: records[
            "reagent" if "/reagent?" in path else "mixture"
        ],
        {"id": 7, "name": "Buffer", "ph_min": "6.8", "ph_max": "7.2"},
        [
            {
                "id": 101, "component_type": "reagent", "component_id": 3,
                "quantity": 2, "unit": "g",
            },
            {
                "id": 102, "component_type": "reagent", "component_id": 4,
                "quantity": 10, "unit": "mL", "parent_component_id": 101,
                "step_notes": "Dissolve",
            },
        ],
    )
    try:
        dialog.physical_state.setCurrentText("Liquid")
        dialog.storage_temperature_storage.setText("4")
        dialog.tags.setText("buffer")
        values = dialog.values()
        components = values["components"]
        assert dialog.physical_state_chemical.currentText() == "Liquid"
        assert values["storage_temperature"] == "4"
        assert values["tags"] == "buffer"
        assert dialog.final_ph.text() == "6.8–7.2"
        dialog.ph_mode.setCurrentIndex(dialog.ph_mode.findData("single"))
        dialog.ph_min.setText("7")
        values = dialog.values()
        assert values["ph_min"] == values["ph_max"] == values["ph"] == "7"
        assert dialog.final_ph.text() == "7"
        assert components[1]["step_notes"] == "Dissolve"
        assert components[0]["unit"] == "g"
        export_button = next(
            button for button in dialog.findChildren(QToolButton)
            if button.menu() is not None
        )
        assert [action.text() for action in export_button.menu().actions()] == [
            "Export JSON…",
            "Save as PDF…",
            "Print…",
        ]
    finally:
        dialog.close()


def test_remote_mixture_creation_requires_two_selected_components():
    dialog = RemoteMixtureDialog(
        lambda _method, path, _payload=None: (
            [{"id": 3, "name": "Salt", "archived": False},
             {"id": 4, "name": "Water", "archived": False}]
            if "/reagent?" in path else []
        )
    )
    try:
        dialog.name.setText("Buffer")
        dialog.validate_and_accept()
        assert dialog.result() != QDialog.DialogCode.Accepted
        assert "at least two" in dialog.error.text()

        editor = dialog.steps_editor
        editor.kind.setCurrentIndex(editor.kind.findData("reagent"))
        editor.record.setCurrentIndex(editor.record.findData(3))
        editor.save_step.click()
        editor.kind.setCurrentIndex(editor.kind.findData("reagent"))
        editor.record.setCurrentIndex(editor.record.findData(4))
        editor.save_step.click()
        dialog.validate_and_accept()
        assert dialog.result() == QDialog.DialogCode.Accepted
        assert len(dialog.components()) == 2
    finally:
        dialog.close()


def test_remote_inventory_editor_populates_typed_links_for_create_and_edit(monkeypatch):
    window = ServerClientWindow()
    window.user = {"role": "manager"}
    records = {
        "reagent": [
            {"id": 3, "name": "Buffer", "archived": False},
            {"id": 4, "name": "Old buffer", "archived": True},
        ],
        "mixture": [
            {"id": 8, "name": "Working mixture", "archived": False},
        ],
    }
    monkeypatch.setattr(
        window,
        "request_list",
        lambda path: records[
            "reagent" if "/reagent?" in path else "mixture"
        ],
    )
    try:
        new_dialog = window.make_editor("inventory", None)
        assert new_dialog.entity.itemData(0) == (None, None)
        assert new_dialog.entity.itemData(1) == ("reagent", 3)
        assert new_dialog.entity.itemData(2) == ("mixture", 8)

        edit_dialog = window.make_editor(
            "inventory",
            {
                "name": "Archived lot",
                "entity_type": "reagent",
                "entity_id": 4,
            },
        )
        archived_index = next(
            index for index in range(edit_dialog.entity.count())
            if edit_dialog.entity.itemData(index) == ("reagent", 4)
        )
        assert archived_index >= 0
        assert edit_dialog.entity.currentData() == ("reagent", 4)
        assert edit_dialog.entity.currentText() == "Reagent: Old buffer (archived)"
        mixture_index = next(
            index for index in range(edit_dialog.entity.count())
            if edit_dialog.entity.itemData(index) == ("mixture", 8)
        )
        edit_dialog.entity.setCurrentIndex(mixture_index)
        payload = window.record_payload("inventory", edit_dialog)
        assert payload["entity_type"] == "mixture"
        assert payload["entity_id"] == 8
    finally:
        if "new_dialog" in locals():
            new_dialog.close()
        if "edit_dialog" in locals():
            edit_dialog.close()
        window.close()


def test_inventory_editor_preserves_existing_linked_entity():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "linked-inventory.sqlite3"))
        reagent_id = database.execute(
            "INSERT INTO reagents (name) VALUES ('Linked buffer')"
        ).lastrowid
        dialog = InventoryDialog(
            {"name": "Linked stock", "entity_type": "reagent", "entity_id": reagent_id},
            database=database,
        )
        try:
            assert dialog.entity.currentData() == ("reagent", reagent_id)
            assert dialog.values()["entity_id"] == reagent_id
        finally:
            dialog.close()
            database.close()


def test_server_client_table_filter_hides_nonmatching_rows():
    table = QTableWidget(3, 2)
    for row, values in enumerate(
        (("R-1", "Buffer"), ("P-2", "Wash protocol"), ("R-3", "Salt"))
    ):
        for column, value in enumerate(values):
            table.setItem(row, column, QTableWidgetItem(value))

    ServerClientWindow.filter_table(table, "buffer")
    assert not table.isRowHidden(0)
    assert table.isRowHidden(1)
    assert table.isRowHidden(2)

    ServerClientWindow.filter_table(table, "")
    assert all(not table.isRowHidden(row) for row in range(table.rowCount()))


def test_tag_suggestions_filter_and_preserve_existing_tags():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "tag-suggestions.sqlite3"))
        database.execute(
            "INSERT INTO protocols (name, protocol_format, tags) VALUES (?, ?, ?)",
            ("Wash", "steps", "Buffer, Assay"),
        )
        database.execute(
            "INSERT INTO journal_entries (title, tags) VALUES (?, ?)",
            ("Run", "Assay, Growth"),
        )
        dialog = ProtocolDialog(database=database)
        try:
            dialog.tags.setText("Assay")
            dialog.tags.editor.setText("gro")
            dialog.tags.refresh_suggestions()
            suggestions = [
                dialog.tags.suggestions.item(index).text()
                for index in range(dialog.tags.suggestions.count())
            ]
            assert suggestions == ["Growth"]
            dialog.tags.apply_suggestion(dialog.tags.suggestions.item(0))
            assert dialog.tags.text() == "Assay, Growth"
            dialog.tags.editor.setText("Safety")
            QTest.keyClick(dialog.tags.editor, Qt.Key.Key_Return)
            assert dialog.tags.text() == "Assay, Growth, Safety"
        finally:
            dialog.close()
            database.close()


def test_fullscreen_setting_persists_without_resizing_main_window():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "fullscreen.sqlite3"))
        themes = ThemeManager(
            APP, settings_path=Path(directory) / "client-settings.json"
        )
        window = MainWindow(database, themes)
        settings = SettingsDialog(themes, database, window)
        settings.fullscreen_checkbox.setChecked(True)
        assert themes.client_settings.get("fullscreen") is True
        assert database.get_setting("fullscreen") is None
        assert not window.isFullScreen()
        settings.fullscreen_checkbox.setChecked(False)
        assert themes.client_settings.get("fullscreen") is False
        assert not window.isFullScreen()
        window.close()
        database.close()


def test_offline_manager_record_table_uses_shared_preferences():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "table-settings.sqlite3"))
        themes = ThemeManager(
            APP, settings_path=Path(directory) / "client-settings.json"
        )
        window = MainWindow(database, themes)
        settings = SettingsDialog(themes, database, window)
        try:
            settings.save_double_click_setting(False)
            assert window.client_settings.get("double_click_to_view") is False
            name_index = window.record_column_keys.index("name")
            description_index = window.record_column_keys.index("description")
            window.client_settings.set(
                "record_table_columns",
                {
                    "compound": {"visible": ["name"]},
                },
            )
            window.apply_record_table_preferences("compound")
            assert not window.records.isColumnHidden(name_index)
            assert window.records.isColumnHidden(description_index)
        finally:
            settings.close()
            window.close()
            database.close()


def test_theme_and_fullscreen_preferences_share_one_pc_settings_file(tmp_path):
    legacy_theme = tmp_path / "theme.json"
    settings_path = tmp_path / "client-settings.json"
    legacy_theme.write_text(
        json.dumps({"name": "Dark", "colors": DARK_THEME}), encoding="utf-8"
    )
    themes = ThemeManager(APP, settings_path=settings_path)
    themes.apply_saved_theme()
    assert themes.theme_name == "Dark"
    assert settings_path.is_file()
    assert not legacy_theme.exists()

    themes.client_settings.set("fullscreen", True)
    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    assert saved["theme"]["name"] == "Dark"
    assert saved["fullscreen"] is True

    reloaded = ThemeManager(APP, settings_path=settings_path)
    reloaded.apply_saved_theme()
    assert reloaded.theme_name == "Dark"
    assert reloaded.client_settings.get("fullscreen") is True


def test_invalid_client_settings_can_fall_back_to_light_theme(tmp_path):
    settings_path = tmp_path / "client-settings.json"
    settings_path.write_text("{ invalid json", encoding="utf-8")
    themes = ThemeManager(APP, settings_path=settings_path)
    with pytest.raises(ValueError, match="not valid JSON"):
        themes.apply_saved_theme()

    themes.recover_to_light_theme()
    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    assert saved["theme"]["name"] == "Light"


def test_invalid_saved_theme_fallback_preserves_client_preferences(tmp_path):
    settings_path = tmp_path / "client-settings.json"
    settings_path.write_text(
        json.dumps({
            "version": 1,
            "theme": {"name": "Broken", "colors": {}},
            "chat_link_previews": False,
            "time_format": "%I:%M %p",
        }),
        encoding="utf-8",
    )
    themes = ThemeManager(APP, settings_path=settings_path)
    with pytest.raises(ValueError, match="Missing color keys"):
        themes.apply_saved_theme()

    themes.recover_to_light_theme()

    reloaded = ThemeManager(APP, settings_path=settings_path)
    reloaded.apply_saved_theme()
    assert reloaded.theme_name == "Light"
    assert reloaded.client_settings.get("chat_link_previews") is False
    assert reloaded.client_settings.get("time_format") == "%I:%M %p"


def test_version_history_dialog_lists_saved_snapshots():
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "version-history.sqlite3"))
        dialog = VersionHistoryDialog(
            database,
            "protocol",
            1,
            "Wash",
            [{
                "version": 1,
                "snapshot_json": '{"name": "Wash"}',
                "created_at": "2026-01-01",
                "created_by": "alice",
            }],
        )
        try:
            assert dialog.table.rowCount() == 1
            assert dialog.table.item(0, 0).text() == "1"
            assert dialog.table.item(0, 2).text() == "alice"
        finally:
            dialog.close()
            database.close()


def test_mixture_editor_uses_ordered_steps_and_rejects_cycles():
    app = APP
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "composition.sqlite3"))
        water = database.execute("INSERT INTO reagents (name) VALUES ('Water')").lastrowid
        salt = database.execute("INSERT INTO reagents (name) VALUES ('Salt')").lastrowid
        stock = database.save_mixture(
            None,
            {"name": "Stock", "batch_amount": 100, "batch_unit": "mL"},
            [
                {"component_type": "reagent", "component_id": water, "quantity": 90, "unit": "mL"},
                {"component_type": "reagent", "component_id": salt, "quantity": 10, "unit": "g"},
            ],
        )
        working = database.save_mixture(
            None,
            {"name": "Working", "batch_amount": 100, "batch_unit": "mL"},
            [
                {"component_type": "mixture", "component_id": stock, "quantity": 20, "unit": "mL"},
                {"component_type": "reagent", "component_id": water, "quantity": 80, "unit": "mL"},
            ],
        )

        dialog = MixtureDialog(database, dict(database.fetchone(
            "SELECT * FROM mixtures WHERE id=?", (working,)
        )))
        assert len(dialog.component_values()) == 2
        assert dialog.steps_editor.step_selector.count() == 3
        assert isinstance(dialog.steps_editor.step_selector, QListWidget)
        assert not dialog.findChildren(QTreeWidget)
        dialog.validate_and_accept()
        assert dialog.result() == QDialog.DialogCode.Accepted

        stock_dialog = MixtureDialog(database, dict(database.fetchone(
            "SELECT * FROM mixtures WHERE id=?", (stock,)
        )))
        stock_editor = stock_dialog.steps_editor
        stock_editor.step_selector.setCurrentRow(0)
        stock_editor.kind.setCurrentIndex(stock_editor.kind.findData("mixture"))
        working_index = stock_editor.record.findData(working)
        assert working_index >= 0
        stock_editor.record.setCurrentIndex(working_index)
        stock_editor.save_step.click()
        stock_dialog.validate_and_accept()
        assert stock_dialog.result() != QDialog.DialogCode.Accepted
        assert "circular" in stock_dialog.error_label.text().lower()
        database.close()


def test_mixture_pH_can_be_saved_as_single_value_or_range(tmp_path):
    database = Database(tmp_path / "mixture-ph.sqlite3")
    salt_id = database.execute(
        "INSERT INTO reagents (name) VALUES ('Salt')"
    ).lastrowid
    water_id = database.execute(
        "INSERT INTO reagents (name) VALUES ('Water')"
    ).lastrowid
    components = [
        {"component_type": "reagent", "component_id": salt_id, "quantity": 1, "unit": "g"},
        {"component_type": "reagent", "component_id": water_id, "quantity": 10, "unit": "mL"},
    ]
    single = MixtureDialog(database)
    page = ReagentsPage(database)
    try:
        single.name.setText("Single pH buffer")
        assert not single.ph_editor.display_value()
        assert single.ph_mode.isHidden()
        assert single.ph_min.isHidden()
        assert single.details_tabs.tabText(
            single.details_tabs.indexOf(single.ph_editor.parentWidget())
        ) == "Components"
        single.has_ph.setChecked(True)
        assert not single.ph_mode.isHidden()
        assert not single.ph_min.isHidden()
        single.ph_min.setText("7.1")
        assert single.ph_mode.currentData() == "single"
        assert single.ph_max.isHidden()
        assert single.ph_editor.is_valid()
        single.has_ph.setChecked(False)
        assert not single.ph_editor.display_value()
        assert single.ph_mode.isHidden()
        single.has_ph.setChecked(True)
        editor = single.steps_editor
        editor.kind.setCurrentIndex(editor.kind.findData("reagent"))
        editor.record.setCurrentIndex(editor.record.findData(salt_id))
        editor.save_step.click()
        editor.kind.setCurrentIndex(editor.kind.findData("reagent"))
        editor.record.setCurrentIndex(editor.record.findData(water_id))
        editor.save_step.click()
        page.save_mixture_dialog(single)
        saved = database.fetchone(
            "SELECT id, name, ph, ph_min, ph_max, has_ph FROM mixtures WHERE name=?",
            ("Single pH buffer",),
        )
        assert (saved["ph"], saved["ph_min"], saved["ph_max"], saved["has_ph"]) == (
            "7.1", "7.1", "7.1", "Yes",
        )

        edited = MixtureDialog(database, dict(saved))
        try:
            assert edited.ph_mode.currentData() == "single"
            edited.ph_mode.setCurrentIndex(edited.ph_mode.findData("range"))
            edited.ph_min.setText("6.8")
            edited.ph_max.setText("7.2")
            assert edited.ph_editor.is_valid()
            assert edited.ph_editor.stored_values() == ("6.8", "7.2", "6.8–7.2")
            edited.ph_max.clear()
            assert not edited.ph_editor.is_valid()
        finally:
            edited.close()
    finally:
        single.close()
        page.close()
        database.close()


def test_journal_dialog_validates_inventory_use_before_accepting():
    app = APP
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "journal-validation.sqlite3"))
        reagent_id = database.execute(
            "INSERT INTO reagents (name) VALUES ('Buffer')"
        ).lastrowid
        database.create_inventory_item({
            "entity_type": "reagent",
            "entity_id": reagent_id,
            "quantity": 0.5,
            "unit": "mL",
            "critical_threshold": 0,
        })
        dialog = JournalDialog(database)
        dialog.title.setText("Preparation")
        dialog.apply_stock_usage.setChecked(True)
        dialog.add_usage_row()
        dialog.usage_rows[0]["item"].setCurrentIndex(1)
        dialog.validate_and_accept()
        assert dialog.result() != QDialog.DialogCode.Accepted
        assert "insufficient stock" in dialog.error_label.text().lower()
        database.close()


def test_entity_reference_details_are_read_only():
    app = APP
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "details.sqlite3"))
        reagent_id = database.execute(
            "INSERT INTO reagents (name, formula) VALUES ('Sodium chloride', 'NaCl')"
        ).lastrowid
        details = EntityDetailsDialog(database, "reagent", reagent_id)
        assert [details.tabs.tabText(i) for i in range(details.tabs.count())] == [
            "General", "Chemical", "Storage", "Safety", "Files",
        ]
        assert details.view_form.fields["formula"].isReadOnly()
        assert details.view_form.name.isReadOnly()
        assert not any(
            button.isVisible() and button.text().startswith("Save")
            for button in details.view_form.findChildren(QPushButton)
        )
        database.close()


def test_mixture_and_protocol_view_reuse_read_only_editor_tabs(tmp_path):
    database = Database(str(tmp_path / "detail-forms.sqlite3"))
    reagent_a = database.execute(
        "INSERT INTO reagents (name) VALUES ('Salt')"
    ).lastrowid
    reagent_b = database.execute(
        "INSERT INTO reagents (name) VALUES ('Water')"
    ).lastrowid
    mixture_id = database.save_mixture(
        None,
        {"name": "Buffer"},
        [
            {"component_type": "reagent", "component_id": reagent_a, "quantity": 1, "unit": "g"},
            {"component_type": "reagent", "component_id": reagent_b, "quantity": 10, "unit": "mL"},
        ],
    )
    protocol_id = database.execute(
        "INSERT INTO protocols (name, protocol_format, description) "
        "VALUES ('Wash', 'steps', 'Rinse the sample')"
    ).lastrowid
    mixture_view = EntityDetailsDialog(database, "mixture", mixture_id)
    protocol_view = EntityDetailsDialog(database, "protocol", protocol_id)
    try:
        assert [
            mixture_view.tabs.tabText(index)
            for index in range(mixture_view.tabs.count())
        ] == ["General", "Chemical", "Storage", "Safety", "Components", "Files"]
        assert mixture_view.view_form.name.isReadOnly()
        assert mixture_view.view_form.details_tabs.currentIndex() == 0
        assert [
            protocol_view.tabs.tabText(index)
            for index in range(protocol_view.tabs.count())
        ] == ["General", "Steps", "Files"]
        assert protocol_view.view_form.name.isReadOnly()
        assert protocol_view.view_form.description.isReadOnly()
        assert protocol_view.view_form.tabs.currentIndex() == 0
    finally:
        mixture_view.close()
        protocol_view.close()
        database.close()


def test_historical_reagent_reference_details_show_captured_data():
    import json

    app = APP
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "snapshot.sqlite3"))
        reagent_id = database.execute(
            "INSERT INTO reagents (name, formula) VALUES ('Salt', 'NaCl')"
        ).lastrowid
        snapshot = database.capture_entity_snapshot("reagent", reagent_id)
        database.execute(
            "UPDATE reagents SET formula='Not the saved formula' WHERE id=?",
            (reagent_id,),
        )
        details = EntityDetailsDialog(database, "reagent", reagent_id, snapshot)
        info = details.tabs.widget(1)
        assert info.isReadOnly()
        assert "NaCl" in info.toPlainText()
        assert "Not the saved formula" not in info.toPlainText()
        database.close()


def test_protocol_editor_has_explicit_steps_and_material_references():
    app = APP
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "protocol-editor.sqlite3"))
        reagent_id = database.execute(
            "INSERT INTO reagents (name) VALUES ('Buffer')"
        ).lastrowid
        dialog = ProtocolDialog(database=database)
        assert dialog.reference_values() == []
        dialog.reference_rows[0]["entity"].setCurrentIndex(
            dialog.reference_rows[0]["entity"].findData(reagent_id)
        )
        assert dialog.reference_values() == [
            {"entity_type": "reagent", "entity_id": reagent_id}
        ]
        dialog.add_step()
        dialog.steps.setItem(0, 0, QTableWidgetItem("First"))
        dialog.steps.setItem(1, 0, QTableWidgetItem("Second"))
        dialog.steps.setCurrentCell(1, 0)
        dialog.move_step(-1)
        assert dialog.steps.item(0, 0).text() == "Second"
        dialog.format.setCurrentIndex(dialog.format.findData("markdown"))
        assert dialog.steps.isHidden()
        database.close()


def test_custom_theme_lifecycle_and_validation():
    app = APP
    with tempfile.TemporaryDirectory() as directory:
        manager = ThemeManager(app)
        manager.themes_dir = Path(directory) / "themes"
        manager.themes_dir.mkdir()
        manager.persist_active_theme = lambda: None

        manager.create_theme("Lab Blue", LIGHT_THEME)
        manager.duplicate_theme("Lab Blue", "Lab Blue Copy")
        manager.rename_theme("Lab Blue Copy", "Lab Copy")
        assert manager.custom_theme_names() == ["Lab Blue", "Lab Copy"]
        manager.update_custom_theme("Lab Copy", {**LIGHT_THEME, "accent": "#123456"})
        manager.set_theme("Lab Copy")
        assert manager.colors["accent"] == "#123456"
        manager.preview_colors({**LIGHT_THEME, "accent": "#654321"})
        assert manager.colors["accent"] == "#654321"
        assert json.loads(manager.theme_path("Lab Copy").read_text())["colors"]["accent"] == "#123456"
        manager.delete_theme("Lab Copy")
        assert manager.custom_theme_names() == ["Lab Blue"]

        invalid = {**LIGHT_THEME, "accent": "not-a-color"}
        try:
            manager.validate_theme({"name": "Bad", "colors": invalid})
        except ValueError as error:
            assert "Invalid color" in str(error)
        else:
            raise AssertionError("Invalid theme color was accepted.")


def test_journal_detail_view_is_read_only():
    app = APP
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "journal-details.sqlite3"))
        journal_id = database.save_journal_entry(None, {
            "title": "Run",
            "entry_type": "General activity",
            "entry_date": "2026-12-20",
            "content": "Observed clear solution.",
        })
        details = JournalDetailsDialog(database, journal_id)
        assert details.view_form.title.isReadOnly()
        assert details.view_form.content.isReadOnly()
        assert [details.tabs.tabText(i) for i in range(details.tabs.count())] == [
            "General", "Entry details", "Files",
        ]
        database.close()


def test_read_only_entity_details_expose_attachments():
    app = APP
    with tempfile.TemporaryDirectory() as directory:
        database = Database(os.path.join(directory, "attachment-details.sqlite3"))
        database.attachments_dir = Path(directory) / "attachments"
        reagent_id = database.execute(
            "INSERT INTO reagents (name) VALUES ('Salt')"
        ).lastrowid
        source = Path(directory) / "sds.txt"
        source.write_text("SDS reference", encoding="utf-8")
        database.add_attachment("reagent", reagent_id, str(source))
        details = EntityDetailsDialog(database, "reagent", reagent_id)
        assert "Files" in [
            details.tabs.tabText(index) for index in range(details.tabs.count())
        ]
        database.close()
