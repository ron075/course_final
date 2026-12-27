import json
import re
from pathlib import Path

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication

from .client_settings import ClientSettings


CHAT_COLOR_KEYS = tuple(f"chat_user_{index}" for index in range(1, 9))


LIGHT_THEME = {
    "window": "#f4f7fb",
    "panel": "#ffffff",
    "panel_alt": "#edf2f7",
    "border": "#d8e0ea",
    "text": "#172033",
    "text_secondary": "#657187",
    "accent": "#2457a6",
    "accent_hover": "#1b478c",
    "input": "#ffffff",
    "selection": "#dce8fb",
    "success": "#237a57",
    "warning": "#ad7411",
    "error": "#b33a3a",
    "status_online": "#237a57",
    "status_offline": "#7b8189",
    "status_away": "#ad7411",
    "status_do_not_disturb": "#b33a3a",
    "scrollbar_track": "#edf2f7",
    "scrollbar_handle": "#b8c2d0",
    "scrollbar_handle_hover": "#657187",
    "chat_user_1": "#006d77",
    "chat_user_2": "#5a189a",
    "chat_user_3": "#c44536",
    "chat_user_4": "#0077b6",
    "chat_user_5": "#8a5a00",
    "chat_user_6": "#2d6a4f",
    "chat_user_7": "#c2185b",
    "chat_user_8": "#5c4d7d",
}

DARK_THEME = {
    "window": "#151922",
    "panel": "#1d2430",
    "panel_alt": "#242d3a",
    "border": "#394556",
    "text": "#edf2f7",
    "text_secondary": "#aab6c6",
    "accent": "#78a7f4",
    "accent_hover": "#98bafa",
    "input": "#252d39",
    "selection": "#304c75",
    "success": "#72c69a",
    "warning": "#e0b46b",
    "error": "#ef8a8a",
    "status_online": "#72c69a",
    "status_offline": "#7d899a",
    "status_away": "#e0b46b",
    "status_do_not_disturb": "#ef8a8a",
    "scrollbar_track": "#1d2430",
    "scrollbar_handle": "#536174",
    "scrollbar_handle_hover": "#aab6c6",
    "chat_user_1": "#58c4d0",
    "chat_user_2": "#c792ea",
    "chat_user_3": "#ff7a90",
    "chat_user_4": "#63b3ed",
    "chat_user_5": "#f6c76b",
    "chat_user_6": "#79d6a8",
    "chat_user_7": "#f48fb1",
    "chat_user_8": "#b8a1e3",
}


class ThemeManager:
    def __init__(
        self, app: QApplication, settings_path: str | Path | None = None
    ) -> None:
        self.app = app
        self.themes_dir = Path.home() / ".labmanager" / "themes"
        self.themes_dir.mkdir(parents=True, exist_ok=True)
        self.client_settings = ClientSettings(settings_path, autoload=False)
        self.theme_name = "Light"
        self.colors = LIGHT_THEME

    def apply_saved_theme(self) -> None:
        data = self.client_settings.get("theme")
        if data is not None:
            if not isinstance(data, dict):
                raise ValueError("Saved theme settings must be a JSON object.")
            if data.get("name") == "Dark":
                self.theme_name = "Dark"
                self.colors = DARK_THEME
            elif data.get("name") == "Light":
                self.theme_name = "Light"
                self.colors = LIGHT_THEME
            else:
                theme = self.validate_theme(data)
                self.theme_name = theme["name"]
                self.colors = {**LIGHT_THEME, **theme["colors"]}
        self.apply()
        if self.client_settings.migrating_legacy_theme:
            self.client_settings.save()

    def recover_to_light_theme(self) -> None:
        if self.client_settings.loaded:
            self.client_settings.set("theme", None)
        else:
            self.client_settings.reset()
        self.set_theme("Light")

    def apply(self) -> None:
        c = self.colors
        self.app.setProperty(
            "labmanager_chat_user_colors",
            [c[key] for key in CHAT_COLOR_KEYS],
        )
        self.app.setProperty(
            "labmanager_status_colors",
            {
                "online": c["status_online"],
                "offline": c["status_offline"],
                "away": c["status_away"],
                "do_not_disturb": c["status_do_not_disturb"],
            },
        )
        self.app.setProperty("labmanager_theme_colors", dict(c))
        checkbox_checked_icon = (
            Path(__file__).parent / "assets" / "checkbox-checked.svg"
        ).resolve().as_posix()
        checkbox_unchecked_icon = (
            Path(__file__).parent / "assets" / "checkbox-unchecked.svg"
        ).resolve().as_posix()
        self.app.setProperty(
            "labmanager_date_format",
            self.client_settings.get("date_format", "yyyy-MM-dd"),
        )
        self.app.setProperty(
            "labmanager_date_format",
            self.client_settings.get("date_format", "yyyy-MM-dd"),
        )
        self.app.setProperty(
            "labmanager_time_format",
            self.client_settings.get("time_format", "%H:%M"),
        )
        primary_text = "#172033" if QColor(c["accent"]).lightnessF() > 0.62 else "#ffffff"
        self.app.setStyleSheet(
            f"""
            QWidget {{
                background: transparent;
                color: {c["text"]};
                font-size: 13px;
            }}
            QMainWindow, QDialog {{
                background: {c["window"]};
            }}
            QLabel, QCheckBox {{
                background: transparent;
            }}
            QFrame#panel, QFrame[panel="true"] {{
                background: {c["panel"]};
                border: 1px solid {c["border"]};
                border-radius: 12px;
            }}
            QFrame#sidebar {{
                background: {c["panel"]};
                border: 1px solid {c["border"]};
                border-radius: 14px;
            }}
            QFrame#login_hero {{
                background: {c["panel_alt"]};
                border: 1px solid {c["border"]};
                border-radius: 16px;
            }}
            QFrame#login_form_panel {{
                background: {c["panel"]};
                border: 1px solid {c["border"]};
                border-radius: 16px;
            }}
            QLabel#login_eyebrow, QLabel#login_feature_title {{
                color: {c["accent"]};
                font-size: 11px;
                font-weight: 700;
                letter-spacing: 1px;
            }}
            QLabel#login_hero_title {{
                color: {c["text"]};
                font-size: 31px;
                font-weight: 700;
            }}
            QLabel#login_hero_copy {{
                color: {c["text_secondary"]};
                font-size: 14px;
            }}
            QLabel#brand {{
                font-size: 23px;
                font-weight: 750;
            }}
            QLabel#eyebrow {{
                color: {c["text_secondary"]};
                font-size: 11px;
                font-weight: 700;
                letter-spacing: 1px;
            }}
            QLabel#caption, QLabel#subtitle {{
                color: {c["text_secondary"]};
            }}
            QLabel#section_title {{
                font-size: 23px;
                font-weight: 700;
            }}
            QLabel#timeToolClockDisplay {{
                font-size: 36px;
                font-weight: 600;
            }}
            QLabel#subsection_title {{
                font-size: 16px;
                font-weight: 700;
            }}
            QLabel#pane_header {{
                font-size: 11px;
                font-weight: 700;
                letter-spacing: 1px;
                color: {c["text_secondary"]};
                padding: 4px 2px 2px 2px;
            }}
            QLabel#section_subtitle {{
                color: {c["text_secondary"]};
                font-size: 13px;
            }}
            QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateEdit {{
                background: {c["input"]};
                border: 1px solid {c["border"]};
                border-radius: 9px;
                padding: 9px 11px;
                selection-background-color: {c["selection"]};
            }}
            QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus,
            QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
                border: 2px solid {c["accent"]};
                padding: 8px 10px;
            }}
            QComboBox::drop-down {{
                border: none;
                width: 28px;
            }}
            QTableWidget QComboBox {{
                padding: 2px 6px;
            }}
            QComboBox QAbstractItemView {{
                background: {c["panel"]};
                border: 1px solid {c["border"]};
                selection-background-color: {c["selection"]};
                outline: none;
            }}
            QMenu {{
                background: {c["panel"]};
                color: {c["text"]};
                border: 1px solid {c["border"]};
                padding: 4px;
            }}
            QMenu::item {{
                background: transparent;
                color: {c["text"]};
                padding: 6px 28px 6px 10px;
            }}
            QMenu::item:selected {{
                background: {c["selection"]};
                color: {c["text"]};
            }}
            QMenu::separator {{
                height: 1px;
                background: {c["border"]};
                margin: 4px 6px;
            }}
            QPushButton {{
                background: {c["panel"]};
                border: 1px solid {c["border"]};
                border-radius: 9px;
                padding: 9px 15px;
                min-height: 22px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background: {c["panel_alt"]};
                border-color: {c["accent"]};
            }}
            QPushButton:pressed {{
                background: {c["selection"]};
                padding-top: 10px;
                padding-bottom: 8px;
            }}
            QPushButton:checked {{
                background: {c["selection"]};
                color: {c["accent"]};
                border-color: {c["selection"]};
            }}
            QPushButton:disabled {{
                background: {c["panel_alt"]};
                color: {c["text_secondary"]};
                border-color: {c["border"]};
            }}
            QPushButton#primary {{
                background: {c["accent"]};
                color: {primary_text};
                border: none;
            }}
            QPushButton#primary:hover {{
                background: {c["accent_hover"]};
                color: {primary_text};
            }}
            QPushButton#primary:pressed {{
                background: {c["accent_hover"]};
                color: {primary_text};
            }}
            QPushButton#danger {{
                color: {c["error"]};
                border-color: {c["error"]};
            }}
            QPushButton#danger:hover {{
                background: {c["error"]};
                color: {c["panel"]};
            }}
            QPushButton#gifButton {{
                background: transparent;
                border: none;
                border-radius: 6px;
                padding: 0;
                min-height: 0;
            }}
            QPushButton#gifButton:hover {{
                background: {c["panel_alt"]};
                border: none;
            }}
            QToolButton#emojiButton,
            QToolButton#packStickerButton {{
                background: transparent;
                border: none;
                border-radius: 6px;
                padding: 2px;
            }}
            QToolButton#emojiButton:hover,
            QToolButton#packStickerButton:hover {{
                background: {c["panel_alt"]};
                border: none;
            }}
            QToolButton#emojiButton:pressed,
            QToolButton#packStickerButton:pressed {{
                background: {c["selection"]};
                border: none;
            }}
            QToolButton#danger {{
                color: {c["error"]};
                border: none;
                border-radius: 6px;
                font-size: 15px;
                font-weight: 700;
            }}
            QToolButton#danger:hover {{
                background: {c["error"]};
                color: {c["panel"]};
            }}
            QToolButton#danger:disabled {{
                color: transparent;
                background: transparent;
            }}
            QCheckBox {{ spacing: 9px; }}
            QCheckBox::indicator {{
                width: 18px;
                height: 18px;
                border: 1px solid {c["border"]};
                border-radius: 5px;
                background: {c["input"]};
            }}
            QCheckBox::indicator:hover {{ border-color: {c["accent"]}; }}
            QCheckBox::indicator:checked {{
                background: {c["accent"]};
                border-color: {c["accent"]};
                image: url("{checkbox_checked_icon}");
            }}
            QCheckBox::indicator:unchecked {{
                image: url("{checkbox_unchecked_icon}");
            }}
            QCheckBox[toggle="true"]::indicator {{
                width: 38px;
                height: 20px;
                border: 1px solid {c["border"]};
                border-radius: 10px;
                background: {c["panel_alt"]};
            }}
            QCheckBox[toggle="true"]::indicator:checked {{
                background: {c["accent"]};
                border-color: {c["accent"]};
            }}
            QTableWidget {{
                background: {c["panel"]};
                alternate-background-color: {c["panel_alt"]};
                border: 1px solid {c["border"]};
                border-radius: 9px;
                gridline-color: {c["border"]};
                selection-background-color: {c["selection"]};
                selection-color: {c["text"]};
                outline: none;
            }}
            QTableWidget::item:selected, QTableView::item:selected {{
                background: {c["selection"]};
                color: {c["text"]};
            }}
            QHeaderView::section {{
                background: {c["panel_alt"]};
                border: 1px solid {c["border"]};
                border-top: none;
                border-left: none;
                padding: 10px 12px;
                font-weight: 600;
            }}
            QTableWidget::item {{
                padding: 5px 8px;
                border-bottom: 1px solid {c["border"]};
                border-right: 1px solid {c["border"]};
            }}
            QTabWidget::pane {{
                border: 1px solid {c["border"]};
                border-radius: 10px;
                top: -1px;
                background: {c["panel"]};
            }}
            QTabBar::tab {{
                background: transparent;
                border: none;
                border-bottom: 2px solid transparent;
                padding: 10px 15px;
                margin-right: 4px;
                font-weight: 600;
            }}
            QTabBar::tab + QTabBar::tab {{
                border-left: 1px solid {c["border"]};
            }}
            QTabBar::tab:hover {{
                color: {c["accent"]};
            }}
            QTabBar::tab:selected {{
                color: {c["accent"]};
                border-bottom-color: {c["accent"]};
            }}
            QToolButton {{
                border: 1px solid transparent;
                border-radius: 9px;
                padding: 11px 13px;
                text-align: left;
                font-weight: 600;
            }}
            QToolButton#circleControl {{
                border: 1px solid {c["border"]};
                border-radius: 15px;
                padding: 0;
                text-align: center;
            }}
            QWidget#composerButtons {{
                background: transparent;
                border: none;
            }}
            QFrame#composerWrapper {{
                background: transparent;
                border: none;
            }}
            QToolButton#tableColumns {{
                border: 1px solid {c["border"]};
                border-radius: 9px;
                padding: 7px 12px;
            }}
            QToolButton#tableColumns::menu-indicator {{
                image: none;
            }}
            QToolButton:hover {{
                background: {c["panel_alt"]};
                border-color: {c["border"]};
            }}
            QToolButton:checked {{
                background: {c["selection"]};
                color: {c["accent"]};
                border-color: {c["selection"]};
            }}
            QScrollArea, QScrollArea > QWidget > QWidget {{
                border: none;
            }}
            QScrollBar:vertical {{
                width: 10px;
                background: {c["scrollbar_track"]};
                margin: 2px;
                border-radius: 6px;
            }}
            QScrollBar:horizontal {{
                height: 10px;
                background: {c["scrollbar_track"]};
                margin: 2px;
                border-radius: 6px;
            }}
            QScrollBar::handle:vertical {{
                background: {c["scrollbar_handle"]};
                min-height: 32px;
                border-radius: 5px;
            }}
            QScrollBar::handle:horizontal {{
                background: {c["scrollbar_handle"]};
                min-width: 32px;
                border-radius: 5px;
            }}
            QScrollBar::handle:vertical:hover,
            QScrollBar::handle:horizontal:hover {{
                background: {c["scrollbar_handle_hover"]};
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
            QLabel#warning {{ color: {c["warning"]}; font-weight: 600; }}
            QLabel#error {{ color: {c["error"]}; font-weight: 600; }}
            QToolTip {{
                background: {c["panel"]};
                color: {c["text"]};
                border: 1px solid {c["border"]};
                padding: 6px 8px;
            }}
            """
        )

    def preview_colors(self, colors: dict[str, str]) -> None:
        theme = self.validate_theme({"name": self.theme_name, "colors": colors})
        self.colors = {**LIGHT_THEME, **theme["colors"]}
        self.apply()

    def preview_theme(self, name: str) -> None:
        if name == "Dark":
            self.theme_name = "Dark"
            self.colors = DARK_THEME
        elif name == "Light":
            self.theme_name = "Light"
            self.colors = LIGHT_THEME
        else:
            path = self.theme_path(name)
            theme = self.validate_theme(json.loads(path.read_text(encoding="utf-8")))
            if theme["name"] != name:
                raise ValueError(f"Theme file name does not match theme name '{name}'.")
            self.theme_name = name
            self.colors = {**LIGHT_THEME, **theme["colors"]}
        self.apply()

    def set_theme(self, name: str) -> None:
        self.preview_theme(name)
        self.persist_active_theme()

    def validate_theme(self, data: dict) -> dict:
        if not isinstance(data, dict):
            raise ValueError("Theme JSON must contain a JSON object.")
        name = data.get("name")
        colors = data.get("colors")
        name = self.validate_theme_name(name)
        if not isinstance(colors, dict):
            raise ValueError("Theme must contain a 'colors' object.")
        optional_colors = {
            "status_online", "status_offline", "status_away",
            "status_do_not_disturb", "scrollbar_track",
            "scrollbar_handle", "scrollbar_handle_hover",
        }
        missing = sorted(
            set(LIGHT_THEME) - set(CHAT_COLOR_KEYS) - optional_colors - set(colors)
        )
        if missing:
            raise ValueError("Missing color keys: " + ", ".join(missing))
        for key, value in colors.items():
            if key not in LIGHT_THEME:
                raise ValueError(f"Unknown color key: {key}")
            if (
                not isinstance(value, str)
                or not re.fullmatch(r"#[0-9A-Fa-f]{3}(?:[0-9A-Fa-f]{3})?", value)
                or not QColor(value).isValid()
            ):
                raise ValueError(f"Invalid color for {key}: {value}")
        merged_colors = {**LIGHT_THEME, **colors}
        chat_palette = [merged_colors[key].casefold() for key in CHAT_COLOR_KEYS]
        if len(set(chat_palette)) != len(chat_palette):
            raise ValueError("Chat participant colors must be distinct.")
        return {"name": name.strip(), "colors": merged_colors}

    def import_theme(self, path: str) -> str:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        theme = self.validate_theme(data)
        if theme["name"] in {"Light", "Dark"}:
            raise ValueError("Imported themes cannot replace the built-in Light or Dark theme.")
        target = self.theme_path(theme["name"])
        target.write_text(json.dumps(theme, indent=2), encoding="utf-8")
        self.theme_name = theme["name"]
        self.colors = {**LIGHT_THEME, **theme["colors"]}
        self.apply()
        self.persist_active_theme()
        return str(target)

    def export_theme(self, path: str) -> str:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps({"name": self.theme_name, "colors": self.colors}, indent=2),
            encoding="utf-8",
        )
        return str(target)

    def persist_active_theme(self) -> None:
        self.client_settings.set(
            "theme", {"name": self.theme_name, "colors": self.colors}
        )

    def custom_theme_names(self) -> list[str]:
        names = []
        for path in sorted(self.themes_dir.glob("*.json")):
            theme = self.validate_theme(json.loads(path.read_text(encoding="utf-8")))
            if path.stem != theme["name"]:
                raise ValueError(f"Theme file '{path.name}' has a mismatched theme name.")
            names.append(theme["name"])
        return names

    def save_custom_theme(self, name: str, colors: dict) -> str:
        theme = self.validate_theme({"name": name, "colors": colors})
        if theme["name"] in {"Light", "Dark"}:
            raise ValueError("Built-in themes cannot be overwritten.")
        target = self.theme_path(theme["name"])
        target.write_text(json.dumps(theme, indent=2), encoding="utf-8")
        return str(target)

    def create_theme(self, name: str, colors: dict | None = None) -> str:
        if name in {"Light", "Dark"} or name in self.custom_theme_names():
            raise ValueError(f"A theme named '{name}' already exists.")
        saved_path = self.save_custom_theme(name, colors or LIGHT_THEME)
        self.set_theme(name)
        return saved_path

    def duplicate_theme(self, source_name: str, new_name: str) -> str:
        if source_name == "Light":
            colors = LIGHT_THEME
        elif source_name == "Dark":
            colors = DARK_THEME
        else:
            source = self.validate_theme(json.loads(self.theme_path(source_name).read_text(encoding="utf-8")))
            colors = source["colors"]
        return self.create_theme(new_name, colors)

    def rename_theme(self, old_name: str, new_name: str) -> str:
        if old_name in {"Light", "Dark"}:
            raise ValueError("Built-in themes cannot be renamed.")
        if new_name in {"Light", "Dark"} or new_name in self.custom_theme_names():
            raise ValueError(f"A theme named '{new_name}' already exists.")
        old_path = self.theme_path(old_name)
        theme = self.validate_theme(json.loads(old_path.read_text(encoding="utf-8")))
        new_path = Path(self.save_custom_theme(new_name, theme["colors"]))
        old_path.unlink()
        if self.theme_name == old_name:
            self.set_theme(new_name)
        return str(new_path)

    def delete_theme(self, name: str) -> None:
        if name in {"Light", "Dark"}:
            raise ValueError("Built-in themes cannot be deleted.")
        path = self.theme_path(name)
        path.unlink()
        if self.theme_name == name:
            self.set_theme("Light")

    def update_custom_theme(self, name: str, colors: dict) -> None:
        if name in {"Light", "Dark"}:
            raise ValueError("Built-in themes cannot be edited; duplicate them first.")
        self.save_custom_theme(name, colors)
        if self.theme_name == name:
            self.set_theme(name)

    @staticmethod
    def validate_theme_name(name: object) -> str:
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9 _-]{1,60}", name.strip()):
            raise ValueError("Theme name must be 1-60 letters, numbers, spaces, '_' or '-'.")
        return name.strip()

    def theme_path(self, name: str) -> Path:
        return self.themes_dir / f"{self.validate_theme_name(name)}.json"
