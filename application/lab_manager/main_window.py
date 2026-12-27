import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import (
    QEasingCurve, QParallelAnimationGroup, QPropertyAnimation, QSize, Qt,
    QTimer,
)
from PySide6.QtGui import QColor, QDesktopServices, QKeySequence, QShortcut
from PySide6.QtCore import QUrl
from .multimedia_config import configure_qt_multimedia_backends

configure_qt_multimedia_backends()

from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QDialog,
    QFrame,
    QFormLayout,
    QGridLayout,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QFileDialog,
    QColorDialog,
    QInputDialog,
    QMessageBox,
    QPushButton,
    QSlider,
    QSpinBox,
    QKeySequenceEdit,
    QSystemTrayIcon,
    QStyle,
    QTabWidget,
    QScrollArea,
    QToolButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .database import Database
from .client_settings import (
    DEFAULT_NOTIFICATION_PREFERENCES, DEFAULT_SHORTCUTS, NOTIFICATION_TYPES,
    TIME_FORMATS,
)
from .theme import CHAT_COLOR_KEYS, ThemeManager
from .widgets import (
    ToggleCheckBox,
    add_default_tooltips,
    add_table_export_button,
    configure_wrapped_header,
    make_sidebar_icon,
    show_search_help,
)


def _play_notification_sound(
    owner: Any,
    event_type: str,
    sound_name: str | None = None,
    volume: int | None = None,
    *,
    force: bool = False,
) -> None:
    settings = owner.themes.client_settings
    preferences = settings.get("notification_preferences", {})
    event_preferences = preferences.get(event_type, {})
    if not force and not event_preferences.get("enabled", True):
        return
    selected_sound = (
        sound_name
        if sound_name is not None
        else event_preferences.get("sound", "none")
    )
    selected_volume = (
        event_preferences.get("volume", 55) if volume is None else volume
    )
    master = int(getattr(
        owner,
        "_notification_master_volume",
        settings.get("master_volume", 100),
    ))
    if (
        selected_sound == "none"
        or selected_volume <= 0
        or master <= 0
        or settings.get("mute_all", False)
    ):
        return
    assets = {
        "bell": "notification-bell.mp3",
        "message_pop": "notification-message_pop.mp3",
        "positive": "notification-positive.mp3",
        "error": "notification-error.mp3",
        "confirmation": "notification-confirmation.mp3",
        "tick": "notification-tick.mp3",
        "digital_tone": "notification-digital_tone.mp3",
        "happy_bells": "notification-happy_bells.mp3",
        "doorbell": "notification-doorbell.mp3",
        "doorbell_single": "notification-doorbell_single.mp3",
        "hint": "notification-hint.mp3",
        "alarm": "notification-alarm.mp3",
    }
    asset_name = assets.get(selected_sound)
    if asset_name is None:
        QMessageBox.warning(
            owner,
            "Could not play notification sound",
            "The selected notification sound is not supported.",
        )
        return
    path = Path(__file__).parent / "assets" / "sounds" / asset_name
    if not path.is_file():
        QMessageBox.warning(
            owner,
            "Could not play notification sound",
            f"Notification sound asset is missing: {path}",
        )
        return
    effects = owner.notification_sound_effects
    player_and_output = effects.get(selected_sound)
    if player_and_output is None:
        player = QMediaPlayer(owner)
        output = QAudioOutput(owner)
        player.setAudioOutput(output)
        player.setSource(QUrl.fromLocalFile(str(path)))
        player.errorOccurred.connect(
            lambda _error, message: QMessageBox.warning(
                owner, "Could not play notification sound", message
            )
        )
        player_and_output = player, output
        effects[selected_sound] = player_and_output
    player, output = player_and_output
    output.setVolume(selected_volume / 100 * master / 100)
    owner._notification_sound_playback[selected_sound] = (
        event_type, selected_volume
    )
    player.stop()
    player.setPosition(0)
    player.play()


class ThemeColorsDialog(QDialog):
    COLOR_GROUPS = (
        ("Interface", {
            "window", "panel", "panel_alt", "border", "text",
            "text_secondary", "accent", "accent_hover", "input", "selection",
        }),
        ("Status and feedback", {
            "success", "warning", "error", "status_online", "status_away",
            "status_do_not_disturb", "status_offline", "scrollbar_track",
            "scrollbar_handle", "scrollbar_handle_hover",
        }),
        ("Chat", set(CHAT_COLOR_KEYS)),
    )

    def __init__(
        self,
        colors: dict[str, str],
        on_change: Callable[[dict[str, str]], None] | None = None,
    ) -> None:
        super().__init__()
        self.setWindowTitle("Edit Theme Colors")
        self.setMinimumSize(720, 520)
        self.resize(860, 680)
        self.colors = dict(colors)
        self.on_change = on_change
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(120)
        self._preview_pending: dict[str, str] | None = None
        self._preview_timer.timeout.connect(self._apply_pending_preview)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 22, 22, 18)
        layout.setSpacing(12)
        title = QLabel("Theme colors")
        title.setObjectName("section_title")
        layout.addWidget(title)
        helper = QLabel("Choose a color to preview it throughout LabManager. Apply to keep the changes.")
        helper.setObjectName("section_subtitle")
        helper.setWordWrap(True)
        layout.addWidget(helper)

        self.color_buttons: dict[str, QPushButton] = {}
        self.color_tabs = QTabWidget()
        grouped_keys: set[str] = set()
        groups = list(self.COLOR_GROUPS)
        for label, keys in self.COLOR_GROUPS:
            grouped_keys.update(keys)
        additional_keys = set(self.colors) - grouped_keys
        if additional_keys:
            groups.append(("Additional", additional_keys))
        for group_name, group_keys in groups:
            keys = [key for key in self.colors if key in group_keys]
            if not keys:
                continue
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            panel = QFrame()
            panel.setProperty("panel", "true")
            grid = QGridLayout(panel)
            grid.setContentsMargins(16, 12, 16, 12)
            grid.setHorizontalSpacing(12)
            grid.setVerticalSpacing(10)
            for index, key in enumerate(keys):
                button = QPushButton()
                button.setMinimumWidth(150)
                button.clicked.connect(
                    lambda _checked=False, color_key=key:
                    self.pick_color(color_key)
                )
                self.color_buttons[key] = button
                self.set_swatch(key, self.colors[key])
                grid.addWidget(
                    QLabel(key.replace("_", " ").title()),
                    index // 3 * 2,
                    index % 3,
                )
                grid.addWidget(
                    button, index // 3 * 2 + 1, index % 3
                )
                grid.setColumnStretch(index % 3, 1)
            scroll.setWidget(panel)
            self.color_tabs.addTab(scroll, group_name)
        layout.addWidget(self.color_tabs, 1)

        actions = QHBoxLayout()
        reset = QPushButton("Reset")
        reset.clicked.connect(self.reset_colors)
        actions.addWidget(reset)
        actions.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        save = QPushButton("Apply")
        save.setObjectName("primary")
        save.clicked.connect(self.accept)
        actions.addWidget(cancel)
        actions.addWidget(save)
        layout.addLayout(actions)

    def reset_colors(self) -> None:
        from .theme import DARK_THEME, LIGHT_THEME

        reset_colors = (
            DARK_THEME if str(self.colors.get("name", "")).casefold() == "dark"
            else LIGHT_THEME
        )
        self.colors = {**reset_colors}
        for key, color in self.colors.items():
            if key != "name":
                self.set_swatch(key, color)
        if self.on_change:
            self.on_change(self.colors.copy())

    def set_swatch(self, key: str, color: str) -> None:
        button = self.color_buttons.get(key)
        if button is None:
            return
        text_color = "#172033" if QColor(color).lightnessF() > 0.62 else "#ffffff"
        button.setText(color.upper())
        button.setStyleSheet(
            f"background: {color}; color: {text_color}; "
            f"border: 1px solid {color}; border-radius: 8px; font-weight: 700;"
        )

    def pick_color(self, key: str) -> None:
        picker = QColorDialog(QColor(self.colors[key]), self)
        picker.setWindowTitle(f"Choose {key}")
        picker.currentColorChanged.connect(
            lambda color: self.preview_picker_color(key, color)
        )
        if picker.exec() == QDialog.DialogCode.Accepted:
            selected = picker.currentColor().name()
            if self.chat_color_conflicts(key, selected):
                QMessageBox.information(
                    self,
                    "Choose a distinct chat color",
                    "Each chat participant color must be different.",
                )
                self.set_swatch(key, self.colors[key])
                if self.on_change:
                    self.on_change(self.colors.copy())
                return
            self.colors[key] = selected
            self.set_swatch(key, self.colors[key])
            if self.on_change:
                self.on_change(self.colors.copy())
        elif self.on_change:
            self.set_swatch(key, self.colors[key])
            self.on_change(self.colors.copy())

    def preview_picker_color(self, key: str, color: QColor) -> None:
        if (
            self.on_change
            and color.isValid()
            and not self.chat_color_conflicts(key, color.name())
        ):
            preview = self.colors.copy()
            preview[key] = color.name()
            self.set_swatch(key, preview[key])
            self._preview_pending = preview
            self._preview_timer.start()

    def _apply_pending_preview(self) -> None:
        if self._preview_pending is not None and self.on_change:
            self.on_change(self._preview_pending)

    def chat_color_conflicts(self, key: str, selected: str) -> bool:
        return key in CHAT_COLOR_KEYS and any(
            other_key != key
            and self.colors.get(other_key, "").casefold() == selected.casefold()
            for other_key in CHAT_COLOR_KEYS
        )


class ThemeSwatchesWidget(QWidget):
    SWATCHES = (
        ("window", "Window"),
        ("panel", "Panel"),
        ("accent", "Accent"),
        ("status_online", "Online"),
        ("status_away", "Away"),
        ("status_do_not_disturb", "Do not disturb"),
        ("status_offline", "Offline"),
        ("scrollbar_handle", "Scrollbar"),
        ("success", "Success"),
        ("warning", "Warning"),
        ("error", "Error"),
    )

    def __init__(self) -> None:
        super().__init__()
        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(8)
        layout.setVerticalSpacing(7)
        self.swatches: dict[str, QLabel] = {}
        self.swatch_labels: dict[str, QLabel] = {}
        for index, (key, label_text) in enumerate(self.SWATCHES):
            preview = QWidget()
            preview_layout = QVBoxLayout(preview)
            preview_layout.setContentsMargins(0, 0, 0, 0)
            preview_layout.setSpacing(3)
            swatch = QLabel()
            swatch.setFixedSize(42, 18)
            swatch.setStyleSheet("border-radius: 5px;")
            label = QLabel(label_text)
            label.setObjectName("caption")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.swatches[key] = swatch
            self.swatch_labels[key] = label
            preview_layout.addWidget(
                swatch, 0, Qt.AlignmentFlag.AlignHCenter
            )
            preview_layout.addWidget(label)
            layout.addWidget(preview, index // 6, index % 6)
        for column in range(6):
            layout.setColumnStretch(column, 1)

    def set_colors(self, colors: dict[str, str]) -> None:
        for key, swatch in self.swatches.items():
            color = colors[key]
            swatch.setStyleSheet(
                f"background: {color}; border: 1px solid {colors['border']}; "
                "border-radius: 6px;"
            )
            swatch.setToolTip(f"{self.swatch_labels[key].text()}: {color}")


class SettingsDialog(QDialog):
    def __init__(
        self, themes: ThemeManager, database: Database, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.resize(760, 700)
        self.setMinimumSize(620, 560)
        self.themes = themes
        self.database = database
        self.original_theme_name = themes.theme_name
        self.notification_sound_effects: dict[str, tuple[QMediaPlayer, QAudioOutput]] = {}
        self._notification_sound_playback: dict[str, tuple[str, int]] = {}
        self._notification_master_volume = int(
            themes.client_settings.get("master_volume", 100)
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(14)

        title = QLabel("Settings")
        title.setObjectName("section_title")
        layout.addWidget(title)

        self.settings_tabs = QTabWidget()
        self.settings_tabs.setObjectName("settingsTabs")
        self.settings_tabs.tabBar().setObjectName("settingsTabBar")
        self.settings_tabs.tabBar().setStyleSheet(
            "QTabBar::tab { padding: 6px 10px; }"
            "QTabBar::tab + QTabBar::tab {"
            "  border-left: 1px solid palette(mid);"
            "}"
        )
        appearance_page = QWidget()
        appearance_layout = QVBoxLayout(appearance_page)
        appearance_layout.setContentsMargins(14, 14, 14, 14)
        appearance_layout.setSpacing(14)
        appearance_help = QLabel("Choose a built-in look or manage your own color themes.")
        appearance_help.setObjectName("section_subtitle")
        appearance_layout.addWidget(appearance_help)
        theme_heading = QLabel("Theme")
        theme_heading.setObjectName("pane_header")
        appearance_layout.addWidget(theme_heading)
        theme_row = QHBoxLayout()
        theme_label = QLabel("Active theme")
        theme_row.addWidget(theme_label)
        self.theme_combo = QComboBox()
        self.theme_combo.setMinimumWidth(190)
        self.refresh_theme_list()
        self.theme_combo.setCurrentText(themes.theme_name)
        self.theme_combo.currentTextChanged.connect(self.change_theme)
        theme_row.addWidget(self.theme_combo)
        theme_row.addStretch()
        appearance_layout.addLayout(theme_row)
        self.theme_preview = ThemeSwatchesWidget()
        self.theme_preview.set_colors(themes.colors)
        appearance_layout.addWidget(self.theme_preview)

        theme_management = QHBoxLayout()
        theme_management.setSpacing(8)
        self.theme_management_buttons: dict[str, QPushButton] = {}
        for text, callback in (
            ("Create", self.create_theme),
            ("Duplicate", self.duplicate_theme),
            ("Rename", self.rename_theme),
            ("Edit colors", self.edit_theme),
            ("Delete", self.delete_theme),
        ):
            button = QPushButton(text)
            if text == "Delete":
                button.setObjectName("danger")
            button.clicked.connect(callback)
            self.theme_management_buttons[text] = button
            theme_management.addWidget(button)
        appearance_layout.addLayout(theme_management)
        self.update_theme_controls()

        import_export = QHBoxLayout()
        import_theme = QPushButton("Import theme…")
        import_theme.clicked.connect(self.import_theme)
        export_theme = QPushButton("Export current theme…")
        export_theme.clicked.connect(self.export_theme)
        import_export.addWidget(import_theme)
        import_export.addWidget(export_theme)
        import_export.addStretch()
        appearance_layout.addLayout(import_export)
        appearance_separator = QFrame()
        appearance_separator.setFrameShape(QFrame.Shape.HLine)
        appearance_separator.setFrameShadow(QFrame.Shadow.Sunken)
        appearance_layout.addWidget(appearance_separator)
        display_heading = QLabel("Display")
        display_heading.setObjectName("pane_header")
        appearance_layout.addWidget(display_heading)
        self.fullscreen_checkbox = ToggleCheckBox("Open LabManager in fullscreen")
        self.fullscreen_checkbox.setChecked(
            bool(themes.client_settings.get("fullscreen", False))
        )
        self.fullscreen_checkbox.toggled.connect(self.save_fullscreen_setting)
        appearance_layout.addWidget(self.fullscreen_checkbox)
        date_format_row = QHBoxLayout()
        date_format_row.addWidget(QLabel("Date format"))
        self.date_format_combo = QComboBox()
        for label, value in (
            ("YYYY-MM-DD", "yyyy-MM-dd"),
            ("DD/MM/YYYY", "dd/MM/yyyy"),
            ("MM/DD/YYYY", "MM/dd/yyyy"),
        ):
            self.date_format_combo.addItem(label, value)
        selected_format = themes.client_settings.get(
            "date_format", "yyyy-MM-dd"
        )
        selected_index = self.date_format_combo.findData(selected_format)
        self.date_format_combo.setCurrentIndex(max(0, selected_index))
        self.date_format_combo.currentIndexChanged.connect(self.save_date_format)
        date_format_row.addWidget(self.date_format_combo)
        date_format_row.addStretch()
        appearance_layout.addLayout(date_format_row)
        time_format_row = QHBoxLayout()
        time_format_row.addWidget(QLabel("Time format"))
        self.time_format_combo = QComboBox()
        self.time_format_combo.setObjectName("timeFormat")
        for value, example in TIME_FORMATS.items():
            self.time_format_combo.addItem(example, value)
        selected_time_format = themes.client_settings.get("time_format", "%H:%M")
        self.time_format_combo.setCurrentIndex(
            max(0, self.time_format_combo.findData(selected_time_format))
        )
        self.time_format_combo.currentIndexChanged.connect(
            self.save_time_format
        )
        time_format_row.addWidget(self.time_format_combo)
        time_format_row.addStretch()
        appearance_layout.addLayout(time_format_row)
        self.settings_tabs.addTab(appearance_page, "UI")

        data_page = QWidget()
        data_layout = QVBoxLayout(data_page)
        data_layout.setContentsMargins(14, 14, 14, 14)
        data_help = QLabel(
            "Create a copy of your local database, or restore a previous backup."
        )
        data_help.setObjectName("section_subtitle")
        data_help.setWordWrap(True)
        data_layout.addWidget(data_help)
        backup_button = QPushButton("Create database backup")
        backup_button.clicked.connect(self.create_backup)
        data_layout.addWidget(backup_button, 0, Qt.AlignmentFlag.AlignLeft)
        restore_button = QPushButton("Restore database backup")
        restore_button.setObjectName("danger")
        restore_button.clicked.connect(self.restore_backup)
        data_layout.addWidget(restore_button, 0, Qt.AlignmentFlag.AlignLeft)
        retention_form = QFormLayout()
        self.trash_retention_days = QSpinBox()
        self.trash_retention_days.setRange(1, 3650)
        self.trash_retention_days.setSuffix(" days")
        self.trash_retention_days.setValue(
            int(database.get_setting("trash_retention_days", 30))
        )
        retention_form.addRow("Trash retention", self.trash_retention_days)
        data_layout.addLayout(retention_form)
        data_layout.addStretch()
        data_title = QLabel("Local data")
        data_title.setObjectName("section_title")
        data_layout.insertWidget(0, data_title)
        self.settings_tabs.addTab(data_page, "Data")
        notification_preferences = themes.client_settings.get(
            "notification_preferences", DEFAULT_NOTIFICATION_PREFERENCES
        )

        sound_page = QWidget()
        sound_layout = QVBoxLayout(sound_page)
        sound_layout.setContentsMargins(14, 14, 14, 14)
        sound_layout.addWidget(
            QLabel("Master volume")
        )
        self.master_volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.master_volume_slider.setRange(0, 100)
        self.master_volume_slider.setValue(
            int(themes.client_settings.get("master_volume", 100))
        )
        self.master_volume_slider.valueChanged.connect(
            self.update_notification_master_volume
        )
        sound_layout.addWidget(self.master_volume_slider)
        sound_layout.addWidget(QLabel("Video volume"))
        self.video_volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.video_volume_slider.setRange(0, 100)
        self.video_volume_slider.setValue(
            int(themes.client_settings.get("video_volume", 70))
        )
        sound_layout.addWidget(self.video_volume_slider)
        self.mute_all_toggle = ToggleCheckBox("Mute all")
        self.mute_all_toggle.setChecked(
            bool(themes.client_settings.get("mute_all", False))
        )
        sound_separator = QFrame()
        sound_separator.setFrameShape(QFrame.Shape.HLine)
        sound_separator.setFrameShadow(QFrame.Shadow.Sunken)
        sound_layout.addWidget(sound_separator)
        sound_notification_scroll = QScrollArea(sound_page)
        sound_notification_scroll.setWidgetResizable(True)
        sound_notification_scroll.setFrameShape(QFrame.Shape.NoFrame)
        sound_notification_host = QWidget()
        sound_notification_layout = QVBoxLayout(sound_notification_host)
        (
            self.sound_notification_controls,
            self.sound_notification_container,
        ) = self.add_notification_controls(
            sound_notification_layout, notification_preferences, "sound"
        )
        sound_notification_scroll.setWidget(sound_notification_host)
        sound_layout.addWidget(sound_notification_scroll, 1)
        sound_layout.addWidget(
            self.mute_all_toggle, 0, Qt.AlignmentFlag.AlignLeft
        )
        self.settings_tabs.addTab(sound_page, "Sound")

        notifications_page = QWidget()
        notifications_layout = QVBoxLayout(notifications_page)
        notifications_layout.setContentsMargins(14, 14, 14, 14)
        notifications_help = QLabel("Set which reminders LabManager should show.")
        notifications_help.setObjectName("section_subtitle")
        notifications_layout.addWidget(notifications_help)
        self.desktop_notifications = ToggleCheckBox(
            "Show notifications on desktop"
        )
        self.desktop_notifications.setObjectName("desktopNotifications")
        self.desktop_notifications.setToolTip(
            "Controls OS notification popups; configured sounds still play."
        )
        self.desktop_notifications.setChecked(
            bool(database.get_setting("desktop_notifications", True))
        )
        self.desktop_notifications.toggled.connect(self.save_notification_settings)
        notifications_layout.addWidget(self.desktop_notifications)
        notification_separator = QFrame()
        notification_separator.setFrameShape(QFrame.Shape.HLine)
        notification_separator.setFrameShadow(QFrame.Shadow.Sunken)
        notifications_layout.addWidget(notification_separator)
        expiration_row = QHBoxLayout()
        expiration_row.addWidget(QLabel("Expiration warning (days)"))
        self.expiration_days = QSpinBox()
        self.expiration_days.setRange(0, 3650)
        self.expiration_days.setValue(int(database.get_setting("expiration_warning_days", 30)))
        self.expiration_days.valueChanged.connect(self.save_notification_settings)
        expiration_row.addWidget(self.expiration_days)
        expiration_row.addStretch()
        notifications_layout.addLayout(expiration_row)
        (
            self.notification_controls,
            _notification_container,
        ) = self.add_notification_controls(
            notifications_layout, notification_preferences, "notifications",
            include_sound_controls=False,
        )
        self.link_notification_controls(
            self.notification_controls, self.sound_notification_controls
        )
        self.desktop_notifications.toggled.connect(
            self.handle_desktop_notifications_toggled
        )
        self.update_notification_controls_enabled(
            self.desktop_notifications.isChecked()
        )
        notifications_layout.addStretch()
        self.settings_tabs.addTab(notifications_page, "Notifications")

        general_page = QWidget()
        general_layout = QVBoxLayout(general_page)
        general_layout.setContentsMargins(14, 14, 14, 14)
        general_help = QLabel("Choose how LabManager behaves when you work with records.")
        general_help.setObjectName("section_subtitle")
        general_layout.addWidget(general_help)
        interface_heading = QLabel("Interface")
        interface_heading.setObjectName("pane_header")
        general_layout.addWidget(interface_heading)
        self.tooltips_checkbox = ToggleCheckBox("Show hover tooltips")
        self.tooltips_checkbox.setChecked(
            bool(themes.client_settings.get("tooltips_enabled", True))
        )
        self.tooltips_checkbox.toggled.connect(self.save_tooltip_setting)
        general_layout.addWidget(self.tooltips_checkbox)
        self.double_click_checkbox = ToggleCheckBox(
            "Open an item in view mode on double-click"
        )
        self.double_click_checkbox.setChecked(
            bool(themes.client_settings.get("double_click_to_view", True))
        )
        self.double_click_checkbox.toggled.connect(self.save_double_click_setting)
        general_layout.addWidget(self.double_click_checkbox)
        general_layout.addStretch()
        appearance_layout.insertWidget(
            max(0, appearance_layout.count() - 3), general_page
        )

        shortcuts_page = QWidget()
        shortcuts_layout = QVBoxLayout(shortcuts_page)
        shortcuts_layout.setContentsMargins(14, 14, 14, 14)
        shortcuts_help = QLabel("Customize keyboard shortcuts for common actions.")
        shortcuts_help.setObjectName("section_subtitle")
        shortcuts_layout.addWidget(shortcuts_help)
        self.shortcut_edits: dict[str, QKeySequenceEdit] = {}
        shortcut_form = QFormLayout()
        shortcut_labels = {
            "search": "Focus global search",
            "new_record": "Create on current page",
            "edit_record": "Edit selected item",
            "delete_record": "Archive selected item",
            "settings": "Open settings",
            "next_tab": "Switch to next page",
            "previous_tab": "Switch to previous page",
            "chat_send": "Send chat message",
            "chat_new_line": "Insert a new chat line",
            "chat_send_later": "Schedule chat message",
        }
        shortcuts = themes.client_settings.get(
            "keyboard_shortcuts", DEFAULT_SHORTCUTS
        )

        def shortcut_group(text):
            header = QLabel(text.upper())
            header.setObjectName("pane_header")
            shortcuts_layout.addWidget(header)
            line = QFrame()
            line.setFrameShape(QFrame.Shape.HLine)
            line.setStyleSheet("QFrame { border: none; background: palette(mid); }")
            line.setFixedHeight(1)
            shortcuts_layout.addWidget(line)

        shortcuts_layout.addLayout(shortcut_form)
        shortcut_group("General")
        for action, label in shortcut_labels.items():
            if action.startswith("chat_"):
                continue
            editor = QKeySequenceEdit(QKeySequence(shortcuts[action]))
            self.shortcut_edits[action] = editor
            shortcut_form.addRow(label, editor)
        shortcut_group("Chat")
        for action, label in shortcut_labels.items():
            if not action.startswith("chat_"):
                continue
            editor = QKeySequenceEdit(QKeySequence(shortcuts[action]))
            self.shortcut_edits[action] = editor
            shortcut_form.addRow(label, editor)
        shortcuts_layout.addStretch()
        self.settings_tabs.addTab(shortcuts_page, "Shortcuts")

        chat_page = QWidget()
        chat_layout = QVBoxLayout(chat_page)
        chat_layout.setContentsMargins(14, 14, 14, 14)
        chat_help = QLabel(
            "Chat features are available in online mode; these preferences "
            "will be used when connected."
        )
        chat_help.setObjectName("section_subtitle")
        chat_help.setWordWrap(True)
        chat_layout.addWidget(chat_help)

        def add_group_header(layout, text):
            header = QLabel(text.upper())
            header.setObjectName("pane_header")
            layout.addWidget(header)
            line = QFrame()
            line.setFrameShape(QFrame.Shape.HLine)
            line.setStyleSheet("QFrame { border: none; background: palette(mid); }")
            line.setFixedHeight(1)
            layout.addWidget(line)

        add_group_header(chat_layout, "Messages")
        self.chat_enter_sends = ToggleCheckBox(
            "Press Enter to send chat messages"
        )
        self.chat_enter_sends.setChecked(
            bool(themes.client_settings.get("chat_enter_sends", True))
        )
        chat_layout.addWidget(self.chat_enter_sends)
        self.chat_schedule_enabled = ToggleCheckBox(
            "Enable scheduled chat messages"
        )
        self.chat_schedule_enabled.setChecked(
            bool(themes.client_settings.get("chat_schedule_enabled", True))
        )
        chat_layout.addWidget(self.chat_schedule_enabled)
        self.chat_schedule_default = QComboBox()
        self.chat_schedule_default.addItem("At a specific time", "at_time")
        self.chat_schedule_default.addItem("After a delay", "after")
        self.chat_schedule_default.setCurrentIndex(
            max(
                0,
                self.chat_schedule_default.findData(
                    themes.client_settings.get("chat_schedule_default", "at_time")
                ),
            )
        )
        chat_layout.addWidget(QLabel("Send later default"))
        chat_layout.addWidget(self.chat_schedule_default)
        add_group_header(chat_layout, "Attachments & media")
        self.chat_media_settings: dict[str, ToggleCheckBox] = {}
        for key, label in (
            ("chat_auto_download_files", "Automatically save file attachments"),
            ("chat_auto_download_images", "Automatically save image attachments"),
            ("chat_auto_download_videos", "Automatically save video attachments"),
            ("chat_show_media_thumbnails", "Show media thumbnails"),
            ("chat_link_previews", "Show supported link previews"),
            ("chat_voice_messages_enabled", "Enable press-and-hold voice messages"),
        ):
            checkbox = ToggleCheckBox(label)
            checkbox.setChecked(
                bool(themes.client_settings.get(key, key == "chat_show_media_thumbnails"))
            )
            chat_layout.addWidget(checkbox)
            self.chat_media_settings[key] = checkbox
        chat_layout.addStretch()
        self.settings_tabs.addTab(chat_page, "Chat")

        desired_tabs = [
            "UI", "Data", "Sound", "Shortcuts", "Chat", "Notifications"
        ]
        for target_index, tab_name in enumerate(desired_tabs):
            current_index = next(
                index for index in range(self.settings_tabs.count())
                if self.settings_tabs.tabText(index) == tab_name
            )
            self.settings_tabs.tabBar().moveTab(current_index, target_index)
        layout.addWidget(self.settings_tabs, 1)

        close_button = QPushButton("Close")
        close_button.clicked.connect(self.reject)
        save_button = QPushButton("Save")
        save_button.setObjectName("primary")
        save_button.clicked.connect(self.save_and_close)
        footer = QHBoxLayout()
        reset_button = QPushButton("Reset settings")
        reset_button.clicked.connect(self.reset_settings)
        footer.addWidget(reset_button)
        footer.addStretch()
        footer.addWidget(close_button)
        footer.addWidget(save_button)
        layout.addLayout(footer)
        self.rejected.connect(self.restore_theme_preview)
        add_default_tooltips(self)

    def add_notification_controls(
        self,
        layout: QVBoxLayout,
        preferences: dict,
        prefix: str,
        *,
        include_sound_controls: bool = True,
    ) -> tuple[dict[str, dict[str, QWidget]], QWidget]:
        container = QWidget()
        container_layout = QVBoxLayout(container)
        container_layout.setContentsMargins(0, 0, 0, 0)
        controls: dict[str, dict[str, QWidget]] = {}
        for event_type, label in NOTIFICATION_TYPES.items():
            saved = preferences.get(
                event_type, DEFAULT_NOTIFICATION_PREFERENCES[event_type]
            )
            card = QFrame()
            card.setObjectName("notificationPreferenceCard")
            card_layout = QVBoxLayout(card)
            enabled = ToggleCheckBox(label)
            enabled.setChecked(bool(saved.get("enabled", True)))
            card_layout.addWidget(enabled)

            event_controls: dict[str, QWidget] = {"enabled": enabled}
            if include_sound_controls:
                volume_row = QHBoxLayout()
                volume_row.addWidget(QLabel("Volume"))
                volume = QSlider(Qt.Orientation.Horizontal)
                volume.setRange(0, 100)
                volume.setValue(int(saved.get("volume", 55)))
                volume_row.addWidget(volume, 1)
                volume_label = QLabel(f"{volume.value()}%")
                volume.valueChanged.connect(
                    lambda value, target=volume_label:
                        target.setText(f"{value}%")
                )
                volume.valueChanged.connect(
                    lambda value, selected_event=event_type:
                        self.update_notification_sound_volume(
                            selected_event, value
                        )
                )
                volume_row.addWidget(volume_label)
                card_layout.addLayout(volume_row)

                sound = QComboBox()
                for sound_label, sound_value in (
                    ("Off", "none"),
                    ("Bell", "bell"),
                    ("Message pop", "message_pop"),
                    ("Positive", "positive"),
                    ("Error", "error"),
                    ("Confirmation", "confirmation"),
                    ("Tick", "tick"),
                    ("Digital tone", "digital_tone"),
                    ("Happy bells", "happy_bells"),
                    ("Doorbell", "doorbell"),
                    ("Doorbell single", "doorbell_single"),
                    ("Hint", "hint"),
                    ("Alarm", "alarm"),
                ):
                    sound.addItem(sound_label, sound_value)
                sound.setCurrentIndex(
                    max(0, sound.findData(saved.get("sound", "confirmation")))
                )
                sound_row = QHBoxLayout()
                sound_row.addWidget(QLabel("Notification sound"))
                sound_row.addWidget(sound, 1)
                test = QPushButton("Test")
                test.setObjectName(
                    f"{prefix}Test{event_type.title().replace('_', '')}Sound"
                )
                test.clicked.connect(
                    lambda _checked=False, event=event_type,
                    sound_combo=sound, volume_slider=volume:
                        self.play_notification_sound(
                            event,
                            sound_combo.currentData(),
                            volume_slider.value(),
                            force=True,
                        )
                )
                sound_row.addWidget(test)
                card_layout.addLayout(sound_row)
                event_controls.update({"volume": volume, "sound": sound})
            container_layout.addWidget(card)
            controls[event_type] = event_controls
        container_layout.addStretch()
        layout.addWidget(container)
        return controls, container

    def link_notification_controls(
        self,
        first: dict[str, dict[str, QWidget]],
        second: dict[str, dict[str, QWidget]],
    ) -> None:
        for event_type, first_controls in first.items():
            second_controls = second[event_type]
            for control_key, signal_name, setter_name in (
                ("enabled", "toggled", "setChecked"),
            ):
                for source, target in (
                    (first_controls[control_key], second_controls[control_key]),
                    (second_controls[control_key], first_controls[control_key]),
                ):
                    signal = getattr(source, signal_name)
                    setter = getattr(target, setter_name)

                    def update(value, target=target, setter=setter) -> None:
                        was_blocked = target.blockSignals(True)
                        setter(value)
                        target.blockSignals(was_blocked)

                    signal.connect(update)

    def save_and_close(self) -> None:
        sequences = {
            action: editor.keySequence().toString()
            for action, editor in self.shortcut_edits.items()
        }
        configured = [sequence for sequence in sequences.values() if sequence]
        if len(configured) != len(set(configured)):
            QMessageBox.warning(
                self, "Duplicate shortcuts", "Each keyboard shortcut must be unique."
            )
            return
        try:
            self.database.set_setting(
                "trash_retention_days", self.trash_retention_days.value()
            )
            self.themes.set_theme(self.theme_combo.currentText())
            self.themes.client_settings.set("keyboard_shortcuts", sequences)
            self.themes.client_settings.set(
                "desktop_notifications", self.desktop_notifications.isChecked()
            )
            preferences = {
                event_type: {
                    "enabled": controls["enabled"].isChecked(),
                    "volume": self.sound_notification_controls[
                        event_type
                    ]["volume"].value(),
                    "sound": self.sound_notification_controls[
                        event_type
                    ]["sound"].currentData(),
                }
                for event_type, controls in self.notification_controls.items()
            }
            self.themes.client_settings.set(
                "notification_preferences", preferences
            )
            self.themes.client_settings.set(
                "master_volume", self.master_volume_slider.value()
            )
            self.themes.client_settings.set(
                "video_volume", self.video_volume_slider.value()
            )
            self.themes.client_settings.set(
                "mute_all", self.mute_all_toggle.isChecked()
            )
            self.themes.client_settings.set(
                "chat_enter_sends", self.chat_enter_sends.isChecked()
            )
            self.themes.client_settings.set(
                "chat_schedule_enabled",
                self.chat_schedule_enabled.isChecked(),
            )
            self.themes.client_settings.set(
                "chat_schedule_default", self.chat_schedule_default.currentData()
            )
            for key, checkbox in self.chat_media_settings.items():
                self.themes.client_settings.set(key, checkbox.isChecked())
            self.themes.client_settings.save()
            self.database.set_setting(
                "desktop_notifications", self.desktop_notifications.isChecked()
            )
            self.database.set_setting(
                "expiration_warning_days", self.expiration_days.value()
            )
        except (OSError, ValueError, json.JSONDecodeError, sqlite3.Error) as error:
            QMessageBox.critical(self, "Settings could not be saved", str(error))
            return
        parent = self.parentWidget()
        from .client import MainWindow

        if isinstance(parent, MainWindow):
            parent.configure_shortcuts()
        self.accept()

    def reset_settings(self) -> None:
        confirmation = QMessageBox.question(
            self,
            "Reset settings",
            "Restore LabManager preferences to their defaults? This will not change lab data or backups.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirmation != QMessageBox.StandardButton.Yes:
            return
        try:
            self.database.set_setting("desktop_notifications", True)
            self.database.set_setting("expiration_warning_days", 30)
            self.database.set_setting("trash_retention_days", 30)
            self.themes.client_settings.reset()
            self.themes.client_settings.save()
            self.themes.client_settings.set("fullscreen", False)
            self.themes.set_theme("Light")
            self.date_format_combo.blockSignals(True)
            self.date_format_combo.setCurrentIndex(
                self.date_format_combo.findData(
                    self.themes.client_settings.get("date_format", "yyyy-MM-dd")
                )
            )
            self.date_format_combo.blockSignals(False)
            self.time_format_combo.blockSignals(True)
            self.time_format_combo.setCurrentIndex(
                self.time_format_combo.findData("%H:%M")
            )
            self.time_format_combo.blockSignals(False)
        except (OSError, ValueError, json.JSONDecodeError, sqlite3.Error) as error:
            QMessageBox.critical(self, "Settings could not be reset", str(error))
            return

        for checkbox, value in (
            (self.desktop_notifications, True),
            (self.fullscreen_checkbox, False),
            (self.tooltips_checkbox, True),
            (self.double_click_checkbox, True),
        ):
            checkbox.blockSignals(True)
            checkbox.setChecked(value)
            checkbox.blockSignals(False)
        self.expiration_days.setValue(30)
        self.trash_retention_days.setValue(30)
        self.master_volume_slider.setValue(100)
        self.video_volume_slider.setValue(70)
        self.mute_all_toggle.setChecked(False)
        for event_type, controls in self.notification_controls.items():
            saved = DEFAULT_NOTIFICATION_PREFERENCES[event_type]
            controls["enabled"].setChecked(saved["enabled"])
            sound_controls = self.sound_notification_controls[event_type]
            sound_controls["volume"].setValue(saved["volume"])
            sound_controls["sound"].setCurrentIndex(
                max(0, sound_controls["sound"].findData(saved["sound"]))
            )
        self.update_notification_controls_enabled(
            self.desktop_notifications.isChecked()
        )
        self.chat_enter_sends.setChecked(True)
        self.chat_schedule_enabled.setChecked(True)
        self.chat_schedule_default.setCurrentIndex(
            max(0, self.chat_schedule_default.findData("at_time"))
        )
        for key, checkbox in self.chat_media_settings.items():
            checkbox.setChecked(
                key in {
                    "chat_show_media_thumbnails",
                    "chat_link_previews",
                    "chat_voice_messages_enabled",
                }
            )
        for action, sequence in DEFAULT_SHORTCUTS.items():
            self.shortcut_edits[action].setKeySequence(QKeySequence(sequence))
        self.refresh_theme_list()
        self.theme_preview.set_colors(self.themes.colors)
        parent = self.parentWidget()
        if isinstance(parent, MainWindow):
            parent.showNormal()
            parent.configure_shortcuts()
            for page in parent.all_pages:
                table = getattr(page, "table", None)
                if table is not None and hasattr(table, "double_click_to_view"):
                    table.double_click_to_view = True
        QMessageBox.information(self, "Settings reset", "Preferences were restored to defaults.")

    def create_backup(self) -> None:
        target, _ = QFileDialog.getSaveFileName(
            self, "Create Database Backup", str(Path.home() / "lab_manager_backup.sqlite3"),
            "SQLite database (*.sqlite3)"
        )
        if target:
            try:
                path = self.database.backup(target)
                QMessageBox.information(self, "Backup complete", f"Database saved to:\n{path}")
            except OSError as error:
                QMessageBox.critical(self, "Backup failed", str(error))

    def restore_backup(self) -> None:
        source, _ = QFileDialog.getOpenFileName(
            self, "Restore Database Backup", "", "SQLite database (*.sqlite3 *.db)"
        )
        if not source:
            return
        confirmation = QMessageBox.question(
            self,
            "Replace application data?",
            "Restoring replaces the current database. Continue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirmation != QMessageBox.StandardButton.Yes:
            return
        try:
            backup_path = (
                Path.home() / ".labmanager"
                / f"pre-restore-{datetime.now().strftime('%Y%m%d-%H%M%S')}.sqlite3"
            )
            backup = self.database.backup(str(backup_path))
            self.database.restore(source)
            parent = self.parent()
            if parent and hasattr(parent, "pages"):
                for page in getattr(parent, "all_pages", parent.pages):
                    if hasattr(page, "refresh"):
                        page.refresh()
            QMessageBox.information(
                self, "Restore complete",
                f"Database restored. Previous data was backed up to:\n{backup}",
            )
        except (OSError, ValueError) as error:
            QMessageBox.critical(self, "Restore failed", str(error))

    def save_notification_settings(self, *_args) -> None:
        try:
            self.themes.client_settings.set(
                "desktop_notifications", self.desktop_notifications.isChecked()
            )
            self.database.set_setting(
                "desktop_notifications", self.desktop_notifications.isChecked()
            )
            self.database.set_setting(
                "expiration_warning_days", self.expiration_days.value()
            )
        except (OSError, ValueError) as error:
            QMessageBox.critical(self, "Settings could not be saved", str(error))

    def update_notification_controls_enabled(self, enabled: bool) -> None:
        for event_controls in self.notification_controls.values():
            event_controls["enabled"].setEnabled(enabled)
        for event_controls in self.sound_notification_controls.values():
            event_controls["enabled"].setEnabled(True)

    def handle_desktop_notifications_toggled(self, enabled: bool) -> None:
        self.update_notification_controls_enabled(enabled)
        if enabled:
            return
        preferences = {
            event_type: {
                "enabled": controls["enabled"].isChecked(),
                "volume": self.sound_notification_controls[
                    event_type
                ]["volume"].value(),
                "sound": self.sound_notification_controls[
                    event_type
                ]["sound"].currentData(),
            }
            for event_type, controls in self.notification_controls.items()
        }
        try:
            self.themes.client_settings.set(
                "notification_preferences", preferences
            )
            self.themes.client_settings.save()
        except (OSError, ValueError) as error:
            QMessageBox.critical(
                self, "Notification settings could not be saved", str(error)
            )

    def update_notification_sound_volume(
        self, event_type: str, volume: int
    ) -> None:
        for sound_name, (playing_event, _previous_volume) in list(
            self._notification_sound_playback.items()
        ):
            if playing_event != event_type:
                continue
            self._notification_sound_playback[sound_name] = (
                playing_event, volume
            )
            player_and_output = self.notification_sound_effects.get(sound_name)
            if player_and_output is not None:
                player_and_output[1].setVolume(
                    volume / 100 * self._notification_master_volume / 100
                )

    def update_notification_master_volume(self, volume: int) -> None:
        self._notification_master_volume = volume
        for sound_name, (_event_type, event_volume) in (
            self._notification_sound_playback.items()
        ):
            player_and_output = self.notification_sound_effects.get(sound_name)
            if player_and_output is not None:
                player_and_output[1].setVolume(
                    event_volume / 100 * volume / 100
                )

    def play_notification_sound(
        self,
        event_type: str,
        sound_name: str | None = None,
        volume: int | None = None,
        *,
        force: bool = False,
    ) -> None:
        _play_notification_sound(
            self, event_type, sound_name, volume, force=force
        )

    def save_fullscreen_setting(self, enabled: bool) -> None:
        try:
            self.themes.client_settings.set("fullscreen", enabled)
        except (OSError, ValueError) as error:
            QMessageBox.critical(self, "Fullscreen setting could not be saved", str(error))
            self.fullscreen_checkbox.blockSignals(True)
            self.fullscreen_checkbox.setChecked(not enabled)
            self.fullscreen_checkbox.blockSignals(False)

    def save_date_format(self, index: int) -> None:
        date_format = self.date_format_combo.itemData(index)
        try:
            self.themes.client_settings.set("date_format", date_format)
        except (OSError, ValueError) as error:
            QMessageBox.critical(self, "Date format could not be saved", str(error))
            self.date_format_combo.blockSignals(True)
            previous = self.themes.client_settings.get("date_format", "yyyy-MM-dd")
            self.date_format_combo.setCurrentIndex(
                max(0, self.date_format_combo.findData(previous))
            )
            self.date_format_combo.blockSignals(False)
            return
        self.themes.app.setProperty("labmanager_date_format", date_format)

    def save_time_format(self, index: int) -> None:
        time_format = self.time_format_combo.itemData(index)
        try:
            self.themes.client_settings.set("time_format", time_format)
        except (OSError, ValueError) as error:
            QMessageBox.critical(
                self, "Time format could not be saved", str(error)
            )
            self.time_format_combo.blockSignals(True)
            previous = self.themes.client_settings.get("time_format", "%H:%M")
            self.time_format_combo.setCurrentIndex(
                max(0, self.time_format_combo.findData(previous))
            )
            self.time_format_combo.blockSignals(False)
            return
        self.themes.app.setProperty(
            "labmanager_time_format", time_format
        )

    def save_tooltip_setting(self, enabled: bool) -> None:
        try:
            self.themes.client_settings.set("tooltips_enabled", enabled)
        except (OSError, ValueError) as error:
            QMessageBox.critical(self, "Tooltip setting could not be saved", str(error))
            self.tooltips_checkbox.blockSignals(True)
            self.tooltips_checkbox.setChecked(not enabled)
            self.tooltips_checkbox.blockSignals(False)

    def save_double_click_setting(self, enabled: bool) -> None:
        try:
            self.themes.client_settings.set("double_click_to_view", enabled)
        except (OSError, ValueError) as error:
            QMessageBox.critical(self, "Control setting could not be saved", str(error))
            self.double_click_checkbox.blockSignals(True)
            self.double_click_checkbox.setChecked(not enabled)
            self.double_click_checkbox.blockSignals(False)
            return
        parent = self.parent()
        if parent and hasattr(parent, "pages"):
            for page in getattr(parent, "all_pages", parent.pages):
                search_table = getattr(page, "table", None)
                if search_table is not None and hasattr(search_table, "double_click_to_view"):
                    search_table.double_click_to_view = enabled

    def save_shortcuts(self) -> None:
        sequences = {
            action: editor.keySequence().toString()
            for action, editor in self.shortcut_edits.items()
        }
        configured = [sequence for sequence in sequences.values() if sequence]
        if len(configured) != len(set(configured)):
            QMessageBox.warning(
                self, "Duplicate shortcuts", "Each keyboard shortcut must be unique."
            )
            return
        try:
            self.themes.client_settings.set("keyboard_shortcuts", sequences)
        except (OSError, ValueError) as error:
            QMessageBox.critical(self, "Shortcuts could not be saved", str(error))
            return
        parent = self.parent()
        if isinstance(parent, MainWindow):
            parent.configure_shortcuts()
        QMessageBox.information(self, "Shortcuts saved", "Keyboard shortcuts were updated.")

    def import_theme(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import Theme", "", "Theme JSON (*.json)")
        if not path:
            return
        try:
            self.themes.import_theme(path)
            self.refresh_theme_list()
            self.theme_preview.set_colors(self.themes.colors)
            QMessageBox.information(self, "Theme imported", "The theme was validated and applied.")
        except (ValueError, json.JSONDecodeError, OSError) as error:
            QMessageBox.critical(self, "Invalid theme", str(error))

    def export_theme(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Theme", str(Path.home() / "lab-theme.json"), "Theme JSON (*.json)"
        )
        if path:
            try:
                self.themes.export_theme(path)
                QMessageBox.information(self, "Theme exported", "Theme JSON saved successfully.")
            except OSError as error:
                QMessageBox.critical(self, "Export failed", str(error))

    def refresh_theme_list(self) -> None:
        if not hasattr(self, "theme_combo"):
            return
        self.theme_combo.blockSignals(True)
        self.theme_combo.clear()
        self.theme_combo.addItems(["Light", "Dark", *self.themes.custom_theme_names()])
        self.theme_combo.setCurrentText(self.themes.theme_name)
        self.theme_combo.blockSignals(False)
        self.update_theme_controls()

    def change_theme(self, name: str) -> None:
        if not name:
            return
        try:
            self.themes.preview_theme(name)
            self.theme_preview.set_colors(self.themes.colors)
            self.update_theme_controls()
        except (ValueError, json.JSONDecodeError, OSError) as error:
            QMessageBox.critical(self, "Could not apply theme", str(error))
            self.refresh_theme_list()

    def save_selected_theme(self) -> None:
        try:
            self.themes.set_theme(self.theme_combo.currentText())
        except (ValueError, json.JSONDecodeError, OSError) as error:
            QMessageBox.critical(self, "Could not save theme", str(error))
            return
        self.original_theme_name = self.themes.theme_name
        self.theme_preview.set_colors(self.themes.colors)

    def discard_theme_preview(self) -> None:
        self.theme_combo.blockSignals(True)
        self.theme_combo.setCurrentText(self.original_theme_name)
        self.theme_combo.blockSignals(False)
        self.restore_theme_preview()

    def restore_theme_preview(self) -> None:
        try:
            self.themes.preview_theme(self.original_theme_name)
        except (ValueError, json.JSONDecodeError, OSError) as error:
            QMessageBox.critical(self, "Could not restore theme", str(error))
            return
        self.theme_preview.set_colors(self.themes.colors)

    def update_theme_controls(self) -> None:
        if not hasattr(self, "theme_management_buttons"):
            return
        selected = self.theme_combo.currentText()
        is_custom = bool(selected) and selected not in {"Light", "Dark"}
        for label in ("Rename", "Edit colors", "Delete"):
            self.theme_management_buttons[label].setEnabled(is_custom)
        self.theme_management_buttons["Rename"].setToolTip(
            "" if is_custom else "Built-in themes cannot be renamed."
        )
        self.theme_management_buttons["Edit colors"].setToolTip(
            "" if is_custom else "Duplicate a built-in theme to edit its colors."
        )
        self.theme_management_buttons["Delete"].setToolTip(
            "" if is_custom else "Built-in themes cannot be deleted."
        )

    def create_theme(self) -> None:
        name, accepted = QInputDialog.getText(self, "Create Theme", "Theme name")
        if not accepted:
            return
        try:
            self.themes.create_theme(name, self.themes.colors)
            self.refresh_theme_list()
        except (ValueError, OSError) as error:
            QMessageBox.critical(self, "Could not create theme", str(error))

    def duplicate_theme(self) -> None:
        source = self.theme_combo.currentText()
        name, accepted = QInputDialog.getText(
            self, "Duplicate Theme", "New theme name", text=f"{source} Copy"
        )
        if not accepted:
            return
        try:
            self.themes.duplicate_theme(source, name)
            self.refresh_theme_list()
        except (ValueError, json.JSONDecodeError, OSError) as error:
            QMessageBox.critical(self, "Could not duplicate theme", str(error))

    def rename_theme(self) -> None:
        source = self.theme_combo.currentText()
        name, accepted = QInputDialog.getText(
            self, "Rename Theme", "New theme name", text=source
        )
        if not accepted:
            return
        try:
            self.themes.rename_theme(source, name)
            self.refresh_theme_list()
        except (ValueError, json.JSONDecodeError, OSError) as error:
            QMessageBox.critical(self, "Could not rename theme", str(error))

    def edit_theme(self) -> None:
        name = self.theme_combo.currentText()
        if name in {"Light", "Dark"}:
            QMessageBox.information(
                self, "Built-in theme", "Duplicate the built-in theme before editing its colors."
            )
            return
        original_name = self.themes.theme_name
        original_colors = dict(self.themes.colors)
        dialog = ThemeColorsDialog(self.themes.colors, self.preview_theme_colors)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                self.themes.update_custom_theme(name, dialog.colors)
                self.theme_preview.set_colors(self.themes.colors)
            except (ValueError, OSError) as error:
                self.themes.theme_name = original_name
                self.themes.colors = original_colors
                self.themes.apply()
                self.theme_preview.set_colors(original_colors)
                QMessageBox.critical(self, "Could not update theme", str(error))
        else:
            self.themes.theme_name = original_name
            self.themes.colors = original_colors
            self.themes.apply()
            self.theme_preview.set_colors(original_colors)

    def preview_theme_colors(self, colors: dict[str, str]) -> None:
        self.themes.preview_colors(colors)
        self.theme_preview.set_colors(self.themes.colors)

    def delete_theme(self) -> None:
        name = self.theme_combo.currentText()
        if name in {"Light", "Dark"}:
            return
        answer = QMessageBox.question(
            self,
            "Delete custom theme",
            f"Delete the theme '{name}'? This cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.themes.delete_theme(name)
            self.refresh_theme_list()
            self.theme_preview.set_colors(self.themes.colors)
        except (ValueError, OSError) as error:
            QMessageBox.critical(self, "Could not delete theme", str(error))


def __getattr__(name: str):
    if name == "MainWindow":
        from .client import MainWindow

        return MainWindow
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
