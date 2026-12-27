import html
import json
import re
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Iterable
from difflib import SequenceMatcher

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PySide6.QtCore import (
    QDate,
    QEasingCurve,
    QEvent,
    QObject,
    QPropertyAnimation,
    QRect,
    QSize,
    Qt,
    QTimer,
    Signal,
    QUrl,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QDesktopServices,
    QIcon,
    QKeyEvent,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QResizeEvent,
    QShortcut,
    QTextDocument,
    QPixmap,
)
from PySide6.QtPrintSupport import QPrintDialog, QPrinter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDateEdit,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QMessageBox,
    QSizePolicy,
    QScrollArea,
    QStyle,
    QStyleOptionHeader,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .client_settings import DATE_FORMATS, TIME_FORMATS


RECORD_TYPE_COLORS = {
    "reagent": "#1971c2",
    "mixture": "#0c8599",
    "protocol": "#7048e8",
    "inventory": "#2f9e44",
    "journal": "#e67700",
    "user": "#c2255c",
    "chat": "#9c7a00",
}

RECORD_TYPE_LABELS = {
    "reagent": "Reagent",
    "mixture": "Mixture",
    "protocol": "Protocol",
    "inventory": "Inventory",
    "journal": "Journal",
    "user": "User",
    "chat": "Chat",
}


def style_record_type_item(item: QTableWidgetItem, entity_type: str) -> None:
    color = RECORD_TYPE_COLORS.get(entity_type.casefold())
    if color is None:
        return
    item.setForeground(QBrush(QColor(color)))
    font = item.font()
    font.setBold(True)
    item.setFont(font)


def selected_table_rows(table: QTableWidget) -> list[int]:
    return sorted({
        index.row()
        for index in table.selectionModel().selectedRows()
        if not table.isRowHidden(index.row())
    })


def populate_record_type_filter(
    combo: QComboBox, entity_types: Iterable[str]
) -> None:
    selected_type = combo.currentData()
    types = list(dict.fromkeys(
        str(entity_type).casefold() for entity_type in entity_types
    ))
    combo.blockSignals(True)
    combo.clear()
    combo.addItem("All types", "all")
    for entity_type in types:
        combo.addItem(
            RECORD_TYPE_LABELS.get(
                entity_type, entity_type.replace("_", " ").title()
            ),
            entity_type,
        )
    selected_index = combo.findData(selected_type)
    combo.setCurrentIndex(max(0, selected_index))
    combo.blockSignals(False)


class StickerPackManager(QWidget):
    """Manage the sticker packs a user has saved (by URL, @name or id)."""

    packsChanged = Signal()
    packLoaded = Signal(str, object, str)
    packValidationFinished = Signal(str, object, str)

    def __init__(
        self,
        client_settings,
        parent: QWidget | None = None,
        sticker_fetcher: Callable[[str], dict] | None = None,
        sticker_image_fetcher: Callable[[str], bytes] | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings = client_settings
        self._sticker_fetcher = sticker_fetcher
        self._sticker_image_fetcher = sticker_image_fetcher
        self._rows: dict[str, dict[str, Any]] = {}
        self._validated_previews: dict[str, tuple[dict, bytes | None, str]] = {}
        self._open_pack_id: str | None = None
        self._animations: dict[str, QPropertyAnimation] = {}
        self._previews_pending = False
        self._workers_cancelled = threading.Event()
        self.destroyed.connect(
            lambda _obj=None, cancelled=self._workers_cancelled:
                cancelled.set()
        )
        self.packLoaded.connect(self._on_pack_loaded)
        self.packValidationFinished.connect(
            self._on_pack_validation_finished
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        help_label = QLabel(
            "Sticker packs you add here are available in the emoji / sticker "
            "picker. Add a pack by pasting a t.me/addstickers/… URL, an "
            "@name or a pack id."
        )
        help_label.setObjectName("section_subtitle")
        help_label.setWordWrap(True)
        layout.addWidget(help_label)
        row = QHBoxLayout()
        self.pack_input = QLineEdit()
        self.pack_input.setPlaceholderText(
            "https://t.me/addstickers/packname, @name or pack id"
        )
        self.pack_input.setClearButtonEnabled(True)
        add_button = QPushButton("Add pack")
        self.add_pack_button = add_button
        add_button.clicked.connect(self.add_pack)
        remove_button = QPushButton("Remove open pack")
        remove_button.setObjectName("danger")
        remove_button.clicked.connect(self.remove_selected)
        row.addWidget(self.pack_input, 1)
        row.addWidget(add_button)
        row.addWidget(remove_button)
        layout.addLayout(row)
        self.pack_scroll = QScrollArea()
        self.pack_scroll.setWidgetResizable(True)
        self.pack_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.pack_rows = QWidget()
        self.pack_rows_layout = QVBoxLayout(self.pack_rows)
        self.pack_rows_layout.setContentsMargins(0, 0, 0, 0)
        self.pack_rows_layout.setSpacing(6)
        self.pack_rows_layout.addStretch()
        self.pack_scroll.setWidget(self.pack_rows)
        layout.addWidget(self.pack_scroll, 1)
        self.status_label = QLabel("")
        self.status_label.setObjectName("caption")
        layout.addWidget(self.status_label)
        self.refresh()

    def _packs(self) -> list[dict]:
        raw = self._settings.get("chat_sticker_packs", [])
        return [
            entry for entry in raw
            if isinstance(entry, dict) and str(entry.get("id", "")).strip()
        ] if isinstance(raw, list) else []

    def refresh(self) -> None:
        for animation in self._animations.values():
            animation.stop()
        self._animations.clear()
        self._open_pack_id = None
        while self.pack_rows_layout.count() > 1:
            row = self.pack_rows_layout.takeAt(0)
            widget = row.widget()
            if widget is not None:
                widget.deleteLater()
        self._rows.clear()
        from . import online_media

        packs = self._packs()
        self._previews_pending = False
        urls_changed = False
        for entry in packs:
            pack_id = str(entry.get("id", "")).strip()
            if not pack_id:
                continue
            name = str(entry.get("name") or pack_id)
            pack_url = str(entry.get("url") or online_media.sticker_pack_url(pack_id))
            if entry.get("url") != pack_url:
                urls_changed = True
            entry["url"] = pack_url
            row = QWidget()
            row_layout = QVBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(0)
            header = QPushButton(name)
            header.setObjectName("stickerPackHeader")
            header.setIconSize(QSize(36, 36))
            header.setMinimumHeight(48)
            header.setToolTip(pack_url)
            header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            header.customContextMenuRequested.connect(
                lambda position, button=header, url=pack_url:
                    self._show_pack_menu(button, position, url)
            )
            header.clicked.connect(
                lambda _checked=False, pid=pack_id:
                    self.toggle_pack(pid)
            )
            row_layout.addWidget(header)
            drawer = QFrame()
            drawer.setObjectName("stickerPackDrawer")
            drawer_layout = QVBoxLayout(drawer)
            drawer_layout.setContentsMargins(10, 8, 10, 8)
            loading_label = QLabel("Open this pack to load its stickers.")
            drawer_layout.addWidget(loading_label)
            drawer.setVisible(False)
            drawer.setMaximumHeight(0)
            row_layout.addWidget(drawer)
            self.pack_rows_layout.insertWidget(
                max(0, self.pack_rows_layout.count() - 1), row
            )
            self._rows[pack_id] = {
                "button": header,
                "drawer": drawer,
                "drawer_layout": drawer_layout,
                "loaded": False,
                "name": name,
                "loading_label": loading_label,
            }
            preview = self._validated_previews.pop(pack_id, None)
            if preview is None:
                if self.isVisible():
                    threading.Thread(
                        target=self._fetch_pack,
                        args=(pack_id, False),
                        daemon=True,
                    ).start()
                else:
                    self._previews_pending = True
            else:
                pack, image_data, _error_text = preview
                self._on_pack_loaded(
                    pack_id,
                    (pack, [image_data] if image_data else [], False),
                    "",
                )
        if urls_changed:
            self._settings.set("chat_sticker_packs", packs)
        count = len(self._rows)
        self.status_label.setText(
            f"{count} saved pack{'' if count == 1 else 's'}."
        )

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._previews_pending:
            self.refresh()

    def _emit_if_alive(self, signal, *args) -> None:
        if self._workers_cancelled.is_set():
            return
        try:
            signal.emit(*args)
        except RuntimeError:
            if not self._workers_cancelled.is_set():
                raise

    def add_pack(self) -> None:
        value = self.pack_input.text().strip()
        if not value:
            self.status_label.setText(
                "Enter a Telegram sticker-pack URL, @name or pack id."
            )
            self.pack_input.setFocus()
            return
        from . import online_media

        pack_id = online_media._extract_pack_id(value)
        if pack_id is None:
            candidate = value.lstrip("@")
            if re.fullmatch(r"[A-Za-z0-9_-]{2,}", candidate):
                pack_id = candidate.lower()
        if pack_id is None:
            self.status_label.setText(
                "That is not a valid Telegram sticker-pack URL or name."
            )
            return
        if any(
            str(entry.get("id", "")).casefold() == pack_id.casefold()
            for entry in self._packs()
        ):
            self.status_label.setText(
                f"Pack {pack_id!r} is already saved."
            )
            return
        self.pack_input.setEnabled(False)
        self.add_pack_button.setEnabled(False)
        self.status_label.setText(f"Validating sticker pack {pack_id!r}…")
        threading.Thread(
            target=self._validate_and_add_pack,
            args=(pack_id,),
            daemon=True,
        ).start()

    def _validate_and_add_pack(self, pack_id: str) -> None:
        from . import online_media

        try:
            pack = (
                self._sticker_fetcher(pack_id)
                if self._sticker_fetcher is not None
                else online_media.fetch_sticker_pack(pack_id)
            )
            image_urls = pack.get("images") or []
            if not image_urls:
                raise ValueError("The sticker pack contains no images.")
        except (OSError, ValueError, RuntimeError) as error:
            self._emit_if_alive(
                self.packValidationFinished, pack_id, None, str(error)
            )
            return
        try:
            preview_data = self._download_sticker_image(image_urls[0])
            preview_error = ""
        except (OSError, RuntimeError, ValueError) as error:
            preview_data = None
            preview_error = str(error)
        self._emit_if_alive(
            self.packValidationFinished,
            pack_id, (pack, preview_data, preview_error), "",
        )

    def _on_pack_validation_finished(
        self, pack_id: str, pack, error_text: str
    ) -> None:
        self.pack_input.setEnabled(True)
        self.add_pack_button.setEnabled(True)
        if pack is None:
            self.status_label.setText(
                f"Could not add {pack_id!r}: {error_text}"
            )
            return
        from . import online_media

        pack, preview_data, preview_error = pack
        packs = self._packs()
        if any(
            str(entry.get("id", "")).casefold() == pack_id.casefold()
            for entry in packs
        ):
            self.status_label.setText(
                f"Pack {pack_id!r} is already saved."
            )
            return
        name = str(pack.get("title") or pack_id)
        packs.append({
            "id": pack_id,
            "name": name,
            "url": online_media.sticker_pack_url(pack_id),
        })
        self._settings.set("chat_sticker_packs", packs)
        self._validated_previews[pack_id] = (
            pack, preview_data, preview_error
        )
        self.pack_input.clear()
        self.refresh()
        self.status_label.setText(
            f"Added {name}."
            + (
                f" Icon preview unavailable: {preview_error}"
                if preview_error else ""
            )
        )
        self.packsChanged.emit()

    def remove_selected(self) -> None:
        if self._open_pack_id is None:
            self.status_label.setText("Open the pack you want to remove first.")
            return
        pack_id = self._open_pack_id
        packs = [
            entry for entry in self._packs()
            if str(entry.get("id")) != pack_id
        ]
        self._settings.set("chat_sticker_packs", packs)
        self._open_pack_id = None
        self.refresh()
        self.packsChanged.emit()

    def _show_pack_menu(self, button, position, pack_url: str) -> None:
        from PySide6.QtWidgets import QMenu

        menu = QMenu(self)
        copy_url = menu.addAction("Copy link")
        copy_url.triggered.connect(
            lambda _checked=False:
                QApplication.clipboard().setText(pack_url)
        )
        copy_url.triggered.connect(
            lambda _checked=False:
                self.status_label.setText("Sticker pack link copied.")
        )
        menu.exec(button.mapToGlobal(position))

    def toggle_pack(self, pack_id: str) -> None:
        row = self._rows.get(pack_id)
        if row is None:
            return
        if self._open_pack_id == pack_id:
            self._animate_drawer(pack_id, False)
            self._open_pack_id = None
            return
        if self._open_pack_id is not None:
            self._animate_drawer(self._open_pack_id, False)
        self._open_pack_id = pack_id
        row["drawer"].setVisible(True)
        if row["loaded"]:
            self._animate_drawer(pack_id, True)
            return
        row["loading_label"].setText("Loading stickers…")
        self._animate_drawer(pack_id, True)
        self.status_label.setText(f"Loading {row['name']}…")
        threading.Thread(
            target=self._fetch_pack,
            args=(pack_id, True),
            daemon=True,
        ).start()

    def _fetch_pack(self, pack_id: str, load_all: bool) -> None:
        from . import online_media

        try:
            pack = (
                self._sticker_fetcher(pack_id)
                if self._sticker_fetcher is not None
                else online_media.fetch_sticker_pack(pack_id)
            )
            images = []
            image_errors = []
            image_urls = pack.get("images") or []
            urls_to_fetch = image_urls if load_all else image_urls[:1]
            if urls_to_fetch:
                def download(url: str) -> tuple[bytes, str]:
                    try:
                        return self._download_sticker_image(url), ""
                    except (OSError, RuntimeError, ValueError) as error:
                        return b"", str(error)

                with ThreadPoolExecutor(max_workers=4) as executor:
                    fetched = list(executor.map(download, urls_to_fetch))
                images = [image for image, _error in fetched]
                image_errors = [error for _image, error in fetched]
            pack["image_errors"] = image_errors
            self._emit_if_alive(
                self.packLoaded, pack_id, (pack, images, load_all), ""
            )
        except Exception as error:
            self._emit_if_alive(self.packLoaded, pack_id, None, str(error))

    def _download_sticker_image(self, url: str) -> bytes:
        from . import online_media

        if (
            self._sticker_image_fetcher is not None
            and str(url).startswith("/")
        ):
            return self._sticker_image_fetcher(str(url))
        request = urllib.request.Request(
            str(url), headers={"User-Agent": online_media.USER_AGENT}
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.read()

    def _on_pack_loaded(self, pack_id: str, payload, error_text: str) -> None:
        row = self._rows.get(pack_id)
        if row is None:
            return
        if not payload:
            self.status_label.setText(
                f"Could not load {row['name']}: {error_text}"
            )
            if self._open_pack_id != pack_id:
                row["drawer"].setVisible(False)
            return
        pack, images, loaded_all = payload
        name = str(pack.get("title") or row["name"])
        row["name"] = name
        button: QPushButton = row["button"]
        button.setText(name)
        image_urls = pack.get("images") or []
        if images:
            pixmap = self._scaled_sticker_pixmap(
                images[0], button, QSize(36, 36)
            )
            if pixmap is not None:
                button.setIcon(QIcon(pixmap))
        if loaded_all:
            self._fill_drawer(row, pack, images)
            row["loaded"] = True
            if self._open_pack_id == pack_id:
                self._animate_drawer(pack_id, True)
        status = (
            f"{len(image_urls)} stickers {'loaded' if loaded_all else 'available'} "
            f"for {name}."
        )
        unavailable = sum(
            bool(error) for error in pack.get("image_errors", [])
        )
        if unavailable:
            status += f" {unavailable} previews unavailable."
        self.status_label.setText(status)

    @staticmethod
    def _scaled_sticker_pixmap(
        image_data: bytes, widget: QWidget, logical_size: QSize
    ) -> QPixmap | None:
        pixmap = QPixmap()
        if not pixmap.loadFromData(image_data):
            return None
        device_pixel_ratio = widget.devicePixelRatioF()
        pixel_size = QSize(
            round(logical_size.width() * device_pixel_ratio),
            round(logical_size.height() * device_pixel_ratio),
        )
        scaled = pixmap.scaled(
            pixel_size,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        scaled.setDevicePixelRatio(device_pixel_ratio)
        return scaled

    def _fill_drawer(self, row: dict, pack: dict, images: list[bytes]) -> None:
        drawer_layout = row["drawer_layout"]
        while drawer_layout.count():
            item = drawer_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        image_urls = pack.get("images") or []
        image_errors = pack.get("image_errors") or []
        if not image_urls:
            drawer_layout.addWidget(QLabel("This pack has no stickers."))
            return
        content = QWidget()
        grid = QGridLayout(content)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(6)
        for index, image_data in enumerate(images):
            thumbnail = QLabel()
            thumbnail.setAlignment(Qt.AlignmentFlag.AlignCenter)
            thumbnail.setFixedSize(72, 72)
            pixmap = self._scaled_sticker_pixmap(
                image_data, thumbnail, QSize(72, 72)
            )
            if pixmap is not None:
                thumbnail.setPixmap(pixmap)
            else:
                thumbnail.setText(
                    "Preview unavailable"
                    if index < len(image_errors) and image_errors[index]
                    else "Sticker"
                )
            grid.addWidget(thumbnail, index // 5, index % 5)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setMaximumHeight(230)
        scroll.setWidget(content)
        drawer_layout.addWidget(scroll)
        drawer_layout.addWidget(QLabel(f"{len(image_urls)} stickers"))
        drawer_layout.activate()

    def _animate_drawer(self, pack_id: str, opening: bool) -> None:
        row = self._rows.get(pack_id)
        if row is None:
            return
        previous_animation = self._animations.get(pack_id)
        if previous_animation is not None:
            previous_animation.stop()
        drawer = row["drawer"]
        animation = QPropertyAnimation(drawer, b"maximumHeight", self)
        animation.setDuration(180)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        animation.setStartValue(drawer.maximumHeight())
        if opening:
            drawer_layout = drawer.layout()
            if drawer_layout is not None:
                drawer_layout.activate()
            target_height = max(
                drawer.sizeHint().height(),
                drawer_layout.sizeHint().height()
                if drawer_layout is not None
                else 0,
            )
        else:
            target_height = 0
        animation.setEndValue(target_height)
        if not opening:
            animation.finished.connect(
                lambda target=drawer:
                    target.setVisible(self._open_pack_id is not None
                                      and self._rows.get(
                                          self._open_pack_id, {}
                                      ).get("drawer") is target)
            )
        self._animations[pack_id] = animation
        animation.start()


class ToggleCheckBox(QCheckBox):
    def __init__(self, text: str = "", parent=None) -> None:
        super().__init__(text, parent)
        self.setProperty("toggle", "true")


class ToolTipVisibilityFilter(QObject):
    def __init__(self, settings, parent=None) -> None:
        super().__init__(parent)
        self.settings = settings

    def eventFilter(self, watched, event) -> bool:
        if (
            event.type() == QEvent.Type.ToolTip
            and not self.settings.get("tooltips_enabled", True)
        ):
            return True
        return super().eventFilter(watched, event)


class Panel(QFrame):
    def __init__(self) -> None:
        super().__init__()
        self.setProperty("panel", "true")


class ClickableLabel(QLabel):
    clicked = Signal()

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def mouseReleaseEvent(self, event) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self.rect().contains(event.position().toPoint())
        ):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (
            Qt.Key.Key_Return,
            Qt.Key.Key_Enter,
            Qt.Key.Key_Space,
        ):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)


def make_sidebar_icon(name: str, color: str) -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(
        QPen(
            QColor(color),
            2.2,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
    )
    painter.setBrush(Qt.BrushStyle.NoBrush)

    if name == "star":
        path = QPainterPath()
        path.moveTo(16, 3)
        path.lineTo(19.5, 12)
        path.lineTo(29, 12.5)
        path.lineTo(21.5, 18.5)
        path.lineTo(24, 28)
        path.lineTo(16, 22.5)
        path.lineTo(8, 28)
        path.lineTo(10.5, 18.5)
        path.lineTo(3, 12.5)
        path.lineTo(12.5, 12)
        path.closeSubpath()
        painter.drawPath(path)
    elif name in {"compounds", "records"}:
        path = QPainterPath()
        path.moveTo(4, 10)
        path.lineTo(4, 7)
        path.quadTo(4, 5, 6, 5)
        path.lineTo(12, 5)
        path.lineTo(15, 8)
        path.lineTo(26, 8)
        path.quadTo(28, 8, 28, 10)
        path.lineTo(28, 25)
        path.quadTo(28, 27, 26, 27)
        path.lineTo(6, 27)
        path.quadTo(4, 27, 4, 25)
        path.closeSubpath()
        painter.drawPath(path)
        painter.drawLine(4, 12, 28, 12)
    elif name == "logs":
        for y in (8, 15, 22):
            painter.drawEllipse(5, y - 1, 2, 2)
            painter.drawLine(11, y, 27, y)
    elif name == "protocols":
        painter.drawRoundedRect(6, 4, 20, 24, 2, 2)
        painter.drawLine(11, 11, 21, 11)
        painter.drawLine(11, 17, 21, 17)
        painter.drawLine(11, 23, 18, 23)
        painter.drawLine(7, 11, 9, 13)
        painter.drawLine(9, 13, 12, 9)
    elif name == "users":
        painter.drawEllipse(12, 4, 8, 8)
        painter.drawEllipse(3, 8, 7, 7)
        painter.drawEllipse(22, 8, 7, 7)
        path = QPainterPath()
        path.moveTo(7, 27)
        path.quadTo(7, 17, 16, 17)
        path.quadTo(25, 17, 25, 27)
        path.moveTo(2, 26)
        path.quadTo(2, 18, 8, 17)
        path.moveTo(30, 26)
        path.quadTo(30, 18, 24, 17)
        painter.drawPath(path)
    elif name == "rules":
        for y in (8, 16, 24):
            painter.drawRect(5, y - 2, 4, 4)
            painter.drawLine(13, y, 27, y)
        painter.drawLine(5, 16, 6, 17)
        painter.drawLine(6, 17, 8, 14)
    elif name == "settings":
        for y, x in ((8, 12), (16, 21), (24, 15)):
            painter.drawLine(5, y, 27, y)
            painter.setBrush(QColor(color))
            painter.drawEllipse(x - 2, y - 2, 4, 4)
            painter.setBrush(Qt.BrushStyle.NoBrush)
    elif name == "server":
        for y in (5, 14, 23):
            painter.drawRoundedRect(5, y, 22, 7, 1, 1)
            painter.setBrush(QColor(color))
            painter.drawEllipse(8, y + 2, 2, 2)
            painter.drawEllipse(12, y + 2, 2, 2)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawLine(19, y + 3, 24, y + 3)
    elif name == "chat":
        path = QPainterPath()
        path.addRoundedRect(4, 4, 24, 19, 4, 4)
        path.moveTo(10, 23)
        path.lineTo(8, 28)
        path.lineTo(16, 23)
        painter.drawPath(path)
        painter.setBrush(QColor(color))
        for x in (11, 16, 21):
            painter.drawEllipse(x - 1, 12, 2, 2)
        painter.setBrush(Qt.BrushStyle.NoBrush)
    elif name in {"volume", "muted"}:
        path = QPainterPath()
        path.moveTo(4, 12)
        path.lineTo(10, 12)
        path.lineTo(18, 6)
        path.lineTo(18, 26)
        path.lineTo(10, 20)
        path.lineTo(4, 20)
        path.closeSubpath()
        painter.drawPath(path)
        if name == "muted":
            painter.drawLine(22, 12, 28, 20)
            painter.drawLine(28, 12, 22, 20)
        else:
            path = QPainterPath()
            path.moveTo(21, 11)
            path.quadTo(27, 16, 21, 21)
            path.moveTo(24, 7)
            path.quadTo(32, 16, 24, 25)
            painter.drawPath(path)
    elif name == "inventory":
        painter.drawRect(4, 6, 11, 10)
        painter.drawRect(17, 6, 11, 10)
        painter.drawRect(4, 18, 11, 10)
        painter.drawRect(17, 18, 11, 10)
        painter.drawLine(9, 6, 9, 10)
        painter.drawLine(22, 6, 22, 10)
    elif name == "journal":
        painter.drawRoundedRect(5, 4, 22, 24, 2, 2)
        painter.drawLine(11, 4, 11, 28)
        for y in (11, 16, 21):
            painter.drawLine(15, y, 23, y)
    elif name == "downloads":
        painter.drawLine(16, 4, 16, 19)
        painter.drawLine(10, 14, 16, 20)
        painter.drawLine(16, 20, 22, 14)
        painter.drawLine(5, 23, 5, 28)
        painter.drawLine(5, 28, 27, 28)
        painter.drawLine(27, 28, 27, 23)
    elif name == "archived":
        painter.drawRoundedRect(4, 8, 24, 19, 2, 2)
        painter.drawLine(3, 5, 29, 5)
        painter.drawLine(4, 12, 28, 12)
        painter.drawLine(12, 16, 20, 16)
    elif name == "trash":
        painter.drawLine(7, 8, 25, 8)
        painter.drawLine(12, 5, 20, 5)
        painter.drawLine(9, 8, 11, 27)
        painter.drawLine(23, 8, 21, 27)
        painter.drawLine(11, 27, 21, 27)
        painter.drawLine(14, 12, 14, 23)
        painter.drawLine(18, 12, 18, 23)
    elif name == "statistics":
        painter.drawLine(4, 28, 28, 28)
        painter.drawLine(5, 28, 5, 17)
        painter.drawLine(12, 28, 12, 11)
        painter.drawLine(19, 28, 19, 6)
        painter.drawLine(26, 28, 26, 14)
    elif name == "timer":
        painter.drawEllipse(5, 7, 22, 22)
        painter.drawLine(16, 11, 16, 17)
        painter.drawLine(16, 17, 21, 20)
        painter.drawLine(13, 3, 19, 3)
        painter.drawLine(16, 3, 16, 7)
    elif name == "logout":
        painter.drawRoundedRect(4, 4, 15, 24, 2, 2)
        painter.drawLine(13, 16, 28, 16)
        painter.drawLine(22, 10, 28, 16)
        painter.drawLine(28, 16, 22, 22)
    elif name == "close_server":
        painter.drawRoundedRect(4, 5, 24, 22, 3, 3)
        painter.drawLine(10, 11, 22, 21)
        painter.drawLine(22, 11, 10, 21)
    elif name == "plus":
        painter.drawLine(16, 6, 16, 26)
        painter.drawLine(6, 16, 26, 16)
    elif name == "paperclip":
        path = QPainterPath()
        path.moveTo(22, 10)
        path.lineTo(12, 20)
        path.quadTo(9, 23, 12, 26)
        path.quadTo(16, 29, 20, 25)
        path.lineTo(28, 15)
        path.quadTo(31, 10, 26, 6)
        path.quadTo(20, 2, 15, 8)
        path.lineTo(6, 19)
        path.quadTo(3, 25, 8, 28)
        painter.drawPath(path)
    elif name == "smiley":
        painter.drawEllipse(5, 5, 22, 22)
        painter.setBrush(QColor(color))
        painter.drawEllipse(11, 12, 2, 2)
        painter.drawEllipse(19, 12, 2, 2)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        path = QPainterPath()
        path.moveTo(11, 19)
        path.quadTo(16, 24, 21, 19)
        painter.drawPath(path)
    elif name == "sticker":
        path = QPainterPath()
        path.moveTo(7, 5)
        path.lineTo(20, 5)
        path.lineTo(27, 12)
        path.lineTo(27, 24)
        path.quadTo(27, 27, 24, 27)
        path.lineTo(7, 27)
        path.quadTo(4, 27, 4, 24)
        path.lineTo(4, 8)
        path.quadTo(4, 5, 7, 5)
        path.closeSubpath()
        painter.drawPath(path)
        painter.drawLine(20, 5, 20, 12)
        painter.drawLine(20, 12, 27, 12)
        painter.drawEllipse(10, 15, 2, 2)
        painter.drawEllipse(18, 15, 2, 2)
        painter.drawArc(10, 16, 10, 7, 205 * 16, 130 * 16)
    elif name == "gif":
        painter.drawRoundedRect(4, 6, 24, 20, 2, 2)
        for y in (9, 23):
            for x in (8, 13, 18, 23):
                painter.drawLine(x, y, x + 2, y)
        path = QPainterPath()
        path.moveTo(13, 12)
        path.lineTo(21, 16)
        path.lineTo(13, 20)
        path.closeSubpath()
        painter.drawPath(path)
    elif name == "send":
        path = QPainterPath()
        path.moveTo(5, 16)
        line = QPainterPath()
        line.moveTo(5, 16)
        line.lineTo(27, 7)
        line.lineTo(21, 27)
        line.lineTo(16, 18)
        line.closeSubpath()
        painter.drawPath(line)
        painter.drawLine(16, 18, 27, 7)
    elif name in {"microphone", "mic"}:
        painter.drawRoundedRect(12, 4, 8, 16, 4, 4)
        path = QPainterPath()
        path.moveTo(8, 15)
        path.quadTo(8, 29, 16, 29)
        path.quadTo(24, 29, 24, 15)
        painter.drawPath(path)
        painter.drawLine(16, 29, 16, 31)
        painter.drawLine(11, 31, 21, 31)
    else:
        painter.drawEllipse(5, 5, 22, 22)
    painter.end()
    return QIcon(pixmap)


class SidebarNavigationButton(QPushButton):
    def __init__(
        self,
        label: str,
        icon: QIcon,
        parent: QWidget | None = None,
        *,
        show_badge: bool = False,
        show_secondary_badge: bool = False,
        show_tertiary_badge: bool = False,
    ) -> None:
        super().__init__(parent)
        self._navigation_text = label
        self._accessible_label = label
        self._navigation_icon = icon
        self._navigation_icon_size = QSize(32, 32)
        self._collapsed = False
        super().setText("")
        super().setIcon(QIcon())
        self.setObjectName("sidebarNavCard")
        self.setAccessibleName(label)
        self.setMinimumHeight(50)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.setStyleSheet(
            "QPushButton#sidebarNavCard { min-height: 42px; padding: 0; "
            "text-align: left; }"
        )

        self.row_layout = QHBoxLayout(self)
        self.row_layout.setContentsMargins(12, 0, 10, 0)
        self.row_layout.setSpacing(10)
        self.icon_label = QLabel(self)
        self.icon_label.setFixedSize(36, 36)
        self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.icon_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents
        )
        self.row_layout.addWidget(
            self.icon_label, 0, Qt.AlignmentFlag.AlignVCenter
        )
        self.text_label = QLabel(label, self)
        self.text_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.text_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents
        )
        self.row_layout.addWidget(self.text_label, 1)

        self.badge: QLabel | None = None
        if show_badge:
            self.badge = QLabel(self)
            self.badge.setObjectName("unreadBadge")
            self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.badge.setFixedSize(24, 24)
            self.badge.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents
            )
            self.badge.hide()
            self.row_layout.addWidget(
                self.badge, 0, Qt.AlignmentFlag.AlignVCenter
            )
        else:
            self.badge = None
        self.secondary_badge: QLabel | None = None
        if show_secondary_badge:
            self.secondary_badge = QLabel(self)
            self.secondary_badge.setObjectName("inviteBadge")
            self.secondary_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.secondary_badge.setFixedSize(24, 24)
            self.secondary_badge.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents
            )
            self.secondary_badge.hide()
            self.row_layout.addWidget(
                self.secondary_badge, 0, Qt.AlignmentFlag.AlignVCenter
            )
        self.tertiary_badge: QLabel | None = None
        if show_tertiary_badge:
            self.tertiary_badge = QLabel(self)
            self.tertiary_badge.setObjectName("mentionBadge")
            self.tertiary_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.tertiary_badge.setFixedSize(24, 24)
            self.tertiary_badge.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents
            )
            self.tertiary_badge.hide()
            self.row_layout.addWidget(
                self.tertiary_badge, 0, Qt.AlignmentFlag.AlignVCenter
            )
        if (
            not show_badge
            and not show_secondary_badge
            and not show_tertiary_badge
        ):
            self.row_layout.addStretch(1)
        self._refresh_icon()

    def text(self) -> str:
        return self._navigation_text

    def setText(self, text: str) -> None:
        self._navigation_text = text
        if text:
            self._accessible_label = text
        self.setAccessibleName(self._accessible_label)
        super().setText("")
        self.text_label.setText(text)
        self.text_label.setVisible(bool(text) and not self._collapsed)
        self._layout_children()

    def icon(self) -> QIcon:
        return self._navigation_icon

    def setIcon(self, icon: QIcon) -> None:
        self._navigation_icon = icon
        super().setIcon(QIcon())
        self._refresh_icon()

    def iconSize(self) -> QSize:
        return QSize(self._navigation_icon_size)

    def setIconSize(self, size: QSize) -> None:
        self._navigation_icon_size = QSize(size)
        self._refresh_icon()

    def set_collapsed(self, collapsed: bool) -> None:
        self._collapsed = collapsed
        self.row_layout.setContentsMargins(
            3 if collapsed else 12, 0, 3 if collapsed else 10, 0
        )
        self.row_layout.setSpacing(4 if collapsed else 10)
        self.text_label.setVisible(bool(self._navigation_text) and not collapsed)
        self._layout_children()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._layout_children()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._layout_children()

    def _layout_children(self) -> None:
        if hasattr(self, "row_layout"):
            self.row_layout.setGeometry(self.contentsRect())

    def _refresh_icon(self) -> None:
        if hasattr(self, "icon_label"):
            self.icon_label.setPixmap(
                self._navigation_icon.pixmap(self._navigation_icon_size)
            )


class EqualWidthTableWidget(QTableWidget):
    def __init__(self, rows: int = 0, columns: int = 0, parent=None) -> None:
        super().__init__(rows, columns, parent)
        self._initial_column_widths_set = False
        configure_wrapped_header(self)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.horizontalHeader().setStretchLastSection(False)
        self.verticalHeader().setDefaultSectionSize(38)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setWordWrap(True)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._initial_column_widths_set:
            QTimer.singleShot(0, self._set_initial_column_widths)

    def _set_initial_column_widths(self) -> None:
        visible_columns = [
            index for index in range(self.columnCount())
            if not self.isColumnHidden(index)
        ]
        viewport_width = self.viewport().width()
        if not visible_columns or viewport_width <= 0:
            return
        section_width = max(140, viewport_width // len(visible_columns))
        for index in visible_columns:
            self.setColumnWidth(index, section_width)
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        self._initial_column_widths_set = True


def add_table_export_button(
    parent: QWidget,
    layout: QHBoxLayout,
    table: QTableWidget,
    title: str,
) -> QToolButton:
    button = QToolButton(parent)
    button.setText("↓")
    button.setToolTip("Export or print visible table rows")
    button.setAccessibleName(f"Export {title} table")
    button.setObjectName("circleControl")
    button.setFixedSize(30, 30)
    button.setStyleSheet(
        "QToolButton::menu-indicator { image: none; width: 0px; }"
    )
    menu = QMenu(button)
    export_json = menu.addAction("Export JSON…")
    export_pdf = menu.addAction("Save as PDF…")
    print_action = menu.addAction("Print…")
    button.setMenu(menu)
    button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)

    def records() -> tuple[list[str], list[dict[str, str]]]:
        columns = [
            column for column in range(table.columnCount())
            if not table.isColumnHidden(column)
        ]
        headers = [
            table.horizontalHeaderItem(column).text()
            if table.horizontalHeaderItem(column) else f"Column {column + 1}"
            for column in columns
        ]

        def cell_text(row: int, column: int) -> str:
            item = table.item(row, column)
            if item is not None:
                return item.text()
            widget = table.cellWidget(row, column)
            if isinstance(widget, QLabel):
                document = QTextDocument()
                if widget.textFormat() == Qt.TextFormat.RichText:
                    document.setHtml(widget.text())
                else:
                    document.setPlainText(widget.text())
                return document.toPlainText()
            return ""

        rows = []
        for row in range(table.rowCount()):
            if table.isRowHidden(row):
                continue
            rows.append({
                headers[index]: cell_text(row, column)
                for index, column in enumerate(columns)
            })
        return headers, rows

    def save_json() -> None:
        path, _ = QFileDialog.getSaveFileName(
            parent, f"Export {title}", f"{title.lower().replace(' ', '-')}.json",
            "JSON files (*.json)",
        )
        if not path:
            return
        try:
            Path(path).write_text(
                json.dumps(records()[1], indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError as error:
            QMessageBox.critical(parent, "Export failed", str(error))

    def create_document() -> QTextDocument:
        headers, rows = records()
        header_html = "".join(f"<th>{html.escape(value)}</th>" for value in headers)
        row_html = "".join(
            "<tr>" + "".join(
                f"<td>{html.escape(record[header])}</td>" for header in headers
            ) + "</tr>"
            for record in rows
        )
        document = QTextDocument()
        document.setHtml(
            "<html><head><style>body{font-family:sans-serif;font-size:9pt}"
            "table{border-collapse:collapse;width:100%}th,td{border:1px solid "
            "#888;padding:4px;text-align:left}th{background:#eee}</style></head>"
            f"<body><h2>{html.escape(title)}</h2><table><thead><tr>{header_html}"
            f"</tr></thead><tbody>{row_html}</tbody></table></body></html>"
        )
        return document

    def save_pdf() -> None:
        path, _ = QFileDialog.getSaveFileName(
            parent, f"Export {title} as PDF",
            f"{title.lower().replace(' ', '-')}.pdf", "PDF files (*.pdf)",
        )
        if not path:
            return
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
        printer.setOutputFileName(path)
        try:
            create_document().print_(printer)
        except (OSError, RuntimeError) as error:
            QMessageBox.critical(parent, "PDF export failed", str(error))

    def print_table() -> None:
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        dialog = QPrintDialog(printer, parent)

        def print_after_accept() -> None:
            try:
                create_document().print_(printer)
            except (OSError, RuntimeError) as error:
                QMessageBox.critical(parent, "Print failed", str(error))

        _open_print_dialog(button, dialog, print_after_accept)

    export_json.triggered.connect(lambda _checked=False: save_json())
    export_pdf.triggered.connect(lambda _checked=False: save_pdf())
    print_action.triggered.connect(lambda _checked=False: print_table())
    layout.addWidget(button)
    return button


def _open_print_dialog(
    owner: QWidget,
    dialog: QPrintDialog,
    print_after_accept: Callable[[], None],
) -> None:
    active_dialog = getattr(owner, "_active_print_dialog", None)
    if active_dialog is not None:
        active_dialog.raise_()
        active_dialog.activateWindow()
        return
    dialog.setWindowModality(Qt.WindowModality.WindowModal)
    dialog.accepted.connect(print_after_accept)
    dialog.finished.connect(
        lambda _result: setattr(owner, "_active_print_dialog", None)
    )
    owner._active_print_dialog = dialog
    dialog.open()


def add_record_export_button(
    parent: QWidget,
    layout: QHBoxLayout,
    title: str,
    get_data: Callable[[], dict],
) -> QToolButton:
    button = QToolButton(parent)
    button.setText("↓")
    button.setToolTip("Export or print this item")
    button.setAccessibleName(f"Export {title}")
    button.setObjectName("circleControl")
    button.setFixedSize(30, 30)
    button.setStyleSheet(
        "QToolButton::menu-indicator { image: none; width: 0px; }"
    )
    menu = QMenu(button)
    export_json = menu.addAction("Export JSON…")
    export_pdf = menu.addAction("Save as PDF…")
    print_action = menu.addAction("Print…")
    button.setMenu(menu)
    button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)

    def save_json() -> None:
        path, _ = QFileDialog.getSaveFileName(
            parent, f"Export {title}", f"{title.lower().replace(' ', '-')}.json",
            "JSON files (*.json)",
        )
        if not path:
            return
        try:
            Path(path).write_text(
                json.dumps(get_data(), indent=2, ensure_ascii=False, default=str),
                encoding="utf-8",
            )
        except (OSError, ValueError, TypeError) as error:
            QMessageBox.critical(parent, "Export failed", str(error))

    def create_document() -> QTextDocument:
        values = get_data()
        rows = "".join(
            "<tr><th>" + html.escape(str(key)) + "</th><td>"
            + html.escape(str(value)) + "</td></tr>"
            for key, value in values.items()
        )
        document = QTextDocument()
        document.setHtml(
            "<html><head><style>body{font-family:sans-serif;font-size:10pt}"
            "table{border-collapse:collapse;width:100%}th,td{border:1px solid "
            "#888;padding:5px;text-align:left;vertical-align:top}"
            "th{background:#eee}</style></head><body>"
            f"<h2>{html.escape(title)}</h2><table>{rows}</table></body></html>"
        )
        return document

    def save_pdf() -> None:
        path, _ = QFileDialog.getSaveFileName(
            parent, f"Export {title} as PDF",
            f"{title.lower().replace(' ', '-')}.pdf", "PDF files (*.pdf)",
        )
        if not path:
            return
        try:
            printer = QPrinter(QPrinter.PrinterMode.HighResolution)
            printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
            printer.setOutputFileName(path)
            create_document().print_(printer)
        except (OSError, ValueError, TypeError, RuntimeError) as error:
            QMessageBox.critical(parent, "PDF export failed", str(error))

    def print_record() -> None:
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        dialog = QPrintDialog(printer, parent)

        def print_after_accept() -> None:
            try:
                create_document().print_(printer)
            except (OSError, ValueError, TypeError, RuntimeError) as error:
                QMessageBox.critical(parent, "Print failed", str(error))

        _open_print_dialog(button, dialog, print_after_accept)

    export_json.triggered.connect(lambda _checked=False: save_json())
    export_pdf.triggered.connect(lambda _checked=False: save_pdf())
    print_action.triggered.connect(lambda _checked=False: print_record())
    layout.addWidget(button)
    return button


class WrappedHeaderView(QHeaderView):
    def __init__(self, orientation: Qt.Orientation, parent=None) -> None:
        super().__init__(orientation, parent)
        self.setMinimumSectionSize(140)
        self.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.sectionResized.connect(self._on_section_resized)

    def _on_section_resized(self, *_args) -> None:
        self.update_wrapped_height()

    def _on_header_data_changed(self, *_args) -> None:
        self.update_wrapped_height()

    def setSectionHidden(self, logical_index: int, hide: bool) -> None:
        super().setSectionHidden(logical_index, hide)
        self.update_wrapped_height()

    def paintSection(self, painter: QPainter, rect, logical_index: int) -> None:
        if not rect.isValid():
            return
        option = QStyleOptionHeader()
        self.initStyleOption(option)
        option.section = logical_index
        option.rect = rect
        option.text = ""
        painter.save()
        self.style().drawControl(QStyle.ControlElement.CE_Header, option, painter, self)
        label = str(self.model().headerData(
            logical_index, self.orientation(), Qt.ItemDataRole.DisplayRole
        ) or "")
        text_rect = rect.adjusted(8, 3, -8, -3)
        painter.setPen(option.palette.color(QPalette.ColorRole.ButtonText))
        painter.drawText(
            text_rect,
            int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap),
            label,
        )
        painter.restore()

    def update_wrapped_height(self) -> None:
        font_metrics = self.fontMetrics()
        height = 46
        for section in range(self.count()):
            if self.isSectionHidden(section):
                continue
            label = str(self.model().headerData(
                section, self.orientation(), Qt.ItemDataRole.DisplayRole
            ) or "")
            bounds = font_metrics.boundingRect(
                0, 0, max(1, self.sectionSize(section) - 16), 1000,
                int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap),
                label,
            )
            height = max(height, bounds.height() + 16)
        self.setFixedHeight(height)


def configure_wrapped_header(table: QTableWidget) -> WrappedHeaderView:
    table.verticalHeader().setDefaultSectionSize(38)
    header = WrappedHeaderView(Qt.Orientation.Horizontal, table)
    table.setHorizontalHeader(header)
    table.model().headerDataChanged.connect(header._on_header_data_changed)
    header.update_wrapped_height()
    return header


class FlowLayout(QLayout):
    def __init__(self, parent=None, spacing: int = 4) -> None:
        super().__init__(parent)
        self._items = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientations:
        return Qt.Orientations()

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(margins.left() + margins.right(), margins.top() + margins.bottom())
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        margins = self.contentsMargins()
        effective = rect.adjusted(
            margins.left(), margins.top(), -margins.right(), -margins.bottom()
        )
        x = effective.x()
        y = effective.y()
        line_height = 0
        spacing = self.spacing()
        for item in self._items:
            item_size = item.sizeHint()
            next_x = x + item_size.width() + spacing
            if next_x - spacing > effective.right() + 1 and line_height:
                x = effective.x()
                y += line_height + spacing
                next_x = x + item_size.width() + spacing
                line_height = 0
            if not test_only:
                item.setGeometry(
                    QRect(x, y, item_size.width(), item_size.height())
                )
            x = next_x
            line_height = max(line_height, item_size.height())
        return y + line_height - rect.y() + margins.bottom()


class SearchTable(Panel):
    def __init__(
        self, headers: list[str], column_groups: dict[str, list[int]] | None = None,
        visible_columns: set[str] | None = None,
    ) -> None:
        super().__init__()
        self.content_layout = QVBoxLayout(self)
        self.content_layout.setContentsMargins(12, 12, 12, 12)

        toolbar = QHBoxLayout()
        self.toolbar = toolbar
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search...")
        toolbar.addWidget(self.search, 1)
        search_help = QToolButton()
        search_help.setText("?")
        search_help.setObjectName("circleControl")
        search_help.setFixedSize(30, 30)
        search_help.setToolTip("Search syntax")
        search_help.setAccessibleName("Search syntax help")
        search_help.clicked.connect(lambda: show_search_help(self))
        toolbar.addWidget(search_help)
        self.columns_button = QToolButton()
        self.columns_button.setObjectName("tableColumns")
        self.columns_button.setText("Columns ▾")
        self.columns_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.columns_menu = QMenu(self.columns_button)
        self.column_actions = {}
        self.column_group_actions = {}
        self.column_group_children = {}
        self._available_headers = set(headers)
        hidden_columns = []
        groups = column_groups or {
            "General": [0],
            "Details": list(range(1, len(headers))),
        }
        for group, indexes in groups.items():
            submenu = self.columns_menu.addMenu(group)
            group_action = submenu.menuAction()
            self.column_group_actions[group] = group_action
            group_action.setCheckable(True)
            group_actions = []
            for index in indexes:
                if 0 <= index < len(headers):
                    action = submenu.addAction(headers[index])
                    action.setCheckable(True)
                    visible = visible_columns is None or headers[index] in visible_columns
                    action.setChecked(visible)
                    self.column_actions[index] = action
                    if not visible:
                        hidden_columns.append(index)
                    group_actions.append(action)
                    action.toggled.connect(
                        lambda visible, column=index:
                        self.set_column_visible(column, visible)
                    )
            self.column_group_children[group] = group_actions

            def update_group_state(
                _checked: bool = False,
                action=group_action,
                children=group_actions,
            ) -> None:
                available_children = [
                    child for child in children if child.isVisible()
                ]
                all_checked = bool(available_children) and all(
                    child.isChecked() for child in available_children
                )
                action.blockSignals(True)
                action.setChecked(all_checked)
                action.blockSignals(False)

            def set_group_visibility(
                visible: bool,
                children=group_actions,
            ) -> None:
                for child in children:
                    if child.isVisible():
                        child.setChecked(visible)

            group_action.toggled.connect(set_group_visibility)
            for action in group_actions:
                action.toggled.connect(update_group_state)
            update_group_state()
        self.columns_button.setMenu(self.columns_menu)
        toolbar.addWidget(self.columns_button)
        toolbar.addStretch()
        self.content_layout.addLayout(toolbar)

        self.table = EqualWidthTableWidget(0, len(headers))
        self.table.setHorizontalHeader(WrappedHeaderView(Qt.Orientation.Horizontal, self.table))
        self.table.setHorizontalHeaderLabels(headers)
        for index in range(len(headers)):
            self.table.setColumnWidth(index, 140)
        for index in hidden_columns:
            self.table.setColumnHidden(index, True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(False)
        self.table.horizontalHeader().update_wrapped_height()
        self._adjusting_column_widths = False
        self.table.horizontalHeader().sectionResized.connect(
            self.ensure_header_fills_viewport
        )
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(True)
        self.double_click_to_view = True
        self.content_layout.addWidget(self.table)
        self.search.textChanged.connect(self.filter_rows)

    def set_column_visible(self, column: int, visible: bool) -> None:
        header_item = self.table.horizontalHeaderItem(column)
        if (
            header_item is None
            or header_item.text() not in self._available_headers
        ):
            self.table.setColumnHidden(column, True)
            return
        self.table.setColumnHidden(column, not visible)
        QTimer.singleShot(0, self.ensure_header_fills_viewport)

    def set_available_columns(self, headers: set[str]) -> None:
        self._available_headers = set(headers)
        for column, action in self.column_actions.items():
            header_item = self.table.horizontalHeaderItem(column)
            available = (
                header_item is not None
                and header_item.text() in self._available_headers
            )
            action.setVisible(available)
            if not available:
                action.blockSignals(True)
                action.setChecked(False)
                action.blockSignals(False)
                self.table.setColumnHidden(column, True)
        for group, children in self.column_group_children.items():
            group_action = self.column_group_actions[group]
            available_children = [
                child for child in children
                if child.isVisible()
            ]
            group_action.setVisible(bool(available_children))
            group_action.blockSignals(True)
            group_action.setChecked(
                bool(available_children)
                and all(child.isChecked() for child in available_children)
            )
            group_action.blockSignals(False)
        self.table.horizontalScrollBar().setValue(0)

    def set_visible_columns(self, headers: set[str]) -> None:
        for column, action in self.column_actions.items():
            header_item = self.table.horizontalHeaderItem(column)
            available = (
                header_item is not None
                and header_item.text() in self._available_headers
            )
            if not available:
                continue
            action.setChecked(header_item.text() in headers)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        QTimer.singleShot(0, self.ensure_header_fills_viewport)

    def ensure_header_fills_viewport(self, *_args) -> None:
        if self._adjusting_column_widths:
            return
        visible = [
            index for index in range(self.table.columnCount())
            if not self.table.isColumnHidden(index)
        ]
        if not visible:
            return
        available = self.table.viewport().width()
        used = sum(
            self.table.columnWidth(index) for index in visible
        )
        if available <= used:
            return
        last_visible = visible[-1]
        self._adjusting_column_widths = True
        self.table.setColumnWidth(
            last_visible,
            self.table.columnWidth(last_visible) + available - used,
        )
        self._adjusting_column_widths = False

    def set_rows(self, rows: Iterable[Iterable[str]]) -> None:
        rows = [
            tuple(format_datetime(value) for value in row)
            for row in rows
        ]
        self.table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            for column_index, value in enumerate(row):
                item = QTableWidgetItem(value)
                item.setTextAlignment(Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(row_index, column_index, item)

    def filter_rows(self, text: str) -> None:
        text = text.strip()
        target_header = None
        if text.startswith("$"):
            target_header, text = "aliases", text[1:].strip()
        elif text.startswith("#"):
            target_header, text = "tags", text[1:].strip()
        text = text.casefold()
        columns = [
            index for index in range(self.table.columnCount())
            if target_header is None
            or target_header in self.table.horizontalHeaderItem(index).text().casefold()
        ]
        for row in range(self.table.rowCount()):
            visible = False
            for column in columns:
                item = self.table.item(row, column)
                if item is not None and text in item.text().casefold():
                    visible = True
                    break
            self.table.setRowHidden(row, not visible)


def wrap_tab_pages(tabs: QTabWidget) -> None:
    index = 0
    current_index = tabs.currentIndex()
    while index < tabs.count():
        label = tabs.tabText(index)
        page = tabs.widget(index)
        if page is None:
            raise RuntimeError("A tab is missing its content page.")
        tabs.removeTab(index)
        page_scroll = QScrollArea()
        page_scroll.setWidgetResizable(True)
        page_scroll.setFrameShape(QFrame.Shape.NoFrame)
        page_scroll.setWidget(page)
        tabs.insertTab(index, page_scroll, label)
        index += 1
    if 0 <= current_index < tabs.count():
        tabs.setCurrentIndex(current_index)


class FormDialog(QDialog):
    def __init__(self, title: str) -> None:
        super().__init__()
        self.setWindowTitle(title)
        self.setMinimumSize(700, 500)
        screen = QApplication.primaryScreen()
        geometry = screen.availableGeometry() if screen else None
        available_width = geometry.width() if geometry else 1280
        available_height = geometry.height() if geometry else 840
        maximum_width = max(700, available_width - 60)
        maximum_height = max(560, available_height - 70)
        self.setMaximumSize(maximum_width, maximum_height)
        self.resize(min(960, maximum_width), min(760, maximum_height))

        self.root_layout = QVBoxLayout(self)
        self.root_layout.setContentsMargins(14, 14, 14, 14)
        self.root_layout.setSpacing(10)
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.body = QFrame()
        self.body.setProperty("panel", "true")
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(12)
        self.scroll_area.setWidget(self.body)
        self.root_layout.addWidget(self.scroll_area, 1)
        self.button_layout = QHBoxLayout()
        self.root_layout.addLayout(self.button_layout)

        self.error_label = QLabel()
        self.error_label.setObjectName("error")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        self._tabs_pinned = False
        self._tab_shortcuts: list[QShortcut] = []

    def showEvent(self, event) -> None:
        if not self._tabs_pinned:
            for tabs in self.findChildren(QTabWidget):
                self.pin_tabs(tabs)
            self._tabs_pinned = True
            self._configure_tab_shortcuts()
        add_default_tooltips(self)
        super().showEvent(event)

    def _configure_tab_shortcuts(self) -> None:
        tabs = self.findChildren(QTabWidget)
        if not tabs:
            return
        active_tabs = tabs[0]
        for key, step in (
            ("Alt+Right", 1), ("Ctrl+PageDown", 1),
            ("Alt+Left", -1), ("Ctrl+PageUp", -1),
        ):
            shortcut = QShortcut(key, self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(
                lambda delta=step, widget=active_tabs: widget.setCurrentIndex(
                    (widget.currentIndex() + delta) % widget.count()
                )
            )
            self._tab_shortcuts.append(shortcut)

    def pin_tabs(self, tabs) -> None:
        root_layout = self.root_layout
        if root_layout.indexOf(self.scroll_area) < 0:
            return
        self.body_layout.removeWidget(tabs)
        self.body_layout.removeWidget(self.error_label)
        insert_at = root_layout.indexOf(self.scroll_area)
        root_layout.insertWidget(insert_at, self.error_label)
        wrap_tab_pages(tabs)
        tab_panel = QFrame()
        tab_panel.setProperty("panel", "true")
        tab_layout = QVBoxLayout(tab_panel)
        tab_layout.setContentsMargins(8, 8, 8, 8)
        tab_layout.addWidget(tabs)
        root_layout.insertWidget(insert_at + 1, tab_panel)
        if self.body_layout.count() == 0:
            self.scroll_area.hide()
            root_layout.setStretch(root_layout.indexOf(tab_panel), 1)


def open_file_path(path: str, parent: QWidget) -> None:
    value = path.strip()
    if not value:
        return
    url = QUrl(value) if "://" in value else QUrl.fromLocalFile(value)
    if not QDesktopServices.openUrl(url):
        QMessageBox.warning(parent, "Could not open file", value)


class FileLinkLineEdit(QLineEdit):
    def mouseDoubleClickEvent(self, event) -> None:
        open_file_path(self.text(), self)
        super().mouseDoubleClickEvent(event)


class EntityFilesTab(QWidget):
    def __init__(
        self,
        database,
        entity_type: str,
        entity_id: int | None,
        field_paths: dict[str, tuple[str, Callable[[], str]]],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.database = database
        self.entity_type = entity_type
        self.entity_id = entity_id
        self.field_paths = field_paths
        self.pending_adds: list[str] = []
        self.pending_removes: list[int] = []
        layout = QVBoxLayout(self)
        self.files = QListWidget()
        self.files.itemDoubleClicked.connect(self.open_selected)
        layout.addWidget(self.files)
        actions = QHBoxLayout()
        self.add_button = QPushButton("Add extra files…")
        self.add_button.clicked.connect(self.choose_files)
        self.remove_button = QPushButton("Remove extra file")
        self.remove_button.setEnabled(False)
        self.remove_button.clicked.connect(self.remove_selected)
        self.files.currentItemChanged.connect(self.update_remove_button)
        actions.addWidget(self.add_button)
        actions.addWidget(self.remove_button)
        actions.addStretch()
        layout.addLayout(actions)
        for _label, (_source_label, getter) in field_paths.items():
            owner = getattr(getter, "__self__", None)
            if isinstance(owner, QLineEdit):
                owner.textChanged.connect(self.refresh)
        self.refresh()

    def _append(self, label: str, path: str, metadata: dict[str, Any]) -> None:
        item = QListWidgetItem(f"{label} — {Path(path).name or path}")
        item.setData(Qt.ItemDataRole.UserRole, {"path": path, **metadata})
        self.files.addItem(item)

    def refresh(self, *_args) -> None:
        selected = self.files.currentItem()
        selected_data = selected.data(Qt.ItemDataRole.UserRole) if selected else None
        self.files.clear()
        for key, (label, getter) in self.field_paths.items():
            path = getter().strip()
            if path:
                self._append(f"Field: {label}", path, {"field": key})
        if self.entity_id is not None:
            for attachment in self.database.attachments_for(
                self.entity_type, self.entity_id
            ):
                if attachment["id"] in self.pending_removes:
                    continue
                self._append(
                    "Extra file",
                    attachment["file_path"],
                    {"attachment_id": attachment["id"]},
                )
        for path in self.pending_adds:
            self._append("Extra file (pending)", path, {"pending_path": path})
        if selected_data:
            for index in range(self.files.count()):
                item = self.files.item(index)
                data = item.data(Qt.ItemDataRole.UserRole)
                if data == selected_data:
                    self.files.setCurrentItem(item)
                    break
        self.update_remove_button()

    def choose_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Add extra files")
        for path in paths:
            if path not in self.pending_adds:
                self.pending_adds.append(path)
        self.refresh()

    def update_remove_button(self, *_args) -> None:
        item = self.files.currentItem()
        data = item.data(Qt.ItemDataRole.UserRole) if item else {}
        self.remove_button.setEnabled(
            bool(data and ("attachment_id" in data or "pending_path" in data))
        )

    def remove_selected(self) -> None:
        item = self.files.currentItem()
        if item is None:
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        if "pending_path" in data:
            self.pending_adds.remove(data["pending_path"])
        elif "attachment_id" in data:
            self.pending_removes.append(int(data["attachment_id"]))
        self.refresh()

    def open_selected(self, item: QListWidgetItem) -> None:
        open_file_path(item.data(Qt.ItemDataRole.UserRole)["path"], self)

    def save_changes(self, entity_id: int) -> None:
        for attachment_id in self.pending_removes:
            self.database.remove_attachment(
                attachment_id, self.entity_type, entity_id
            )
        for path in self.pending_adds:
            self.database.add_attachment(self.entity_type, entity_id, path)
        self.entity_id = entity_id
        self.pending_adds.clear()
        self.pending_removes.clear()
        self.refresh()

    def set_read_only(self, read_only: bool) -> None:
        self.add_button.setVisible(not read_only)
        self.remove_button.setVisible(not read_only)


class TagLineEdit(QWidget):
    textChanged = Signal(str)

    def __init__(
        self, tags_provider: Callable[[], list[str]] | None = None, parent=None
    ) -> None:
        super().__init__(parent)
        self.tags_provider = tags_provider or (lambda: [])
        self._tokens: list[str] = []
        self._read_only = False
        self.setObjectName("token_input")
        self.setStyleSheet(
            "#token_input { border: 1px solid palette(mid); border-radius: 5px; }"
            "#token_input QPushButton { border: 0; border-radius: 8px; "
            "padding: 2px 6px; background: palette(alternate-base); }"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 5, 6, 5)
        layout.setSpacing(4)
        self.chips_widget = QWidget()
        self.chips_layout = FlowLayout(self.chips_widget, spacing=4)
        layout.addWidget(self.chips_widget)
        self.editor = QLineEdit()
        self.editor.setFrame(False)
        self.editor.setPlaceholderText("Type and press Enter")
        layout.addWidget(self.editor)
        self.suggestions = QListWidget()
        self.suggestions.setMaximumHeight(120)
        self.suggestions.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.suggestions.itemClicked.connect(self.apply_suggestion)
        self.suggestions.hide()
        layout.addWidget(self.suggestions)
        self.editor.returnPressed.connect(self.commit_current)
        self.editor.textEdited.connect(self.refresh_suggestions)
        self.editor.installEventFilter(self)
        self._render_chips()

    def eventFilter(self, watched, event) -> bool:
        if watched is self.editor:
            if event.type() == QEvent.Type.FocusIn:
                QTimer.singleShot(0, self.refresh_suggestions)
            elif (
                isinstance(event, QKeyEvent)
                and event.type() == QEvent.Type.KeyPress
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            ):
                self.commit_current()
                return True
        return super().eventFilter(watched, event)

    def text(self) -> str:
        return ", ".join(self._tokens)

    def setText(self, text: str | None) -> None:
        text = text or ""
        self._tokens = []
        for token in text.replace(";", ",").replace("\n", ",").split(","):
            self._add_token(token)
        self.editor.clear()
        self._render_chips()
        self.refresh_suggestions()
        self.textChanged.emit(self.text())

    def setReadOnly(self, read_only: bool) -> None:
        self._read_only = read_only
        self.editor.setReadOnly(read_only)
        self.suggestions.hide()
        self._render_chips()

    def setPlaceholderText(self, text: str) -> None:
        self.editor.setPlaceholderText(text)

    def setFocus(self, reason=Qt.FocusReason.OtherFocusReason) -> None:
        self.editor.setFocus(reason)

    def _add_token(self, value: str) -> None:
        token = value.strip()
        if token and token.casefold() not in {item.casefold() for item in self._tokens}:
            self._tokens.append(token)

    def _render_chips(self) -> None:
        while self.chips_layout.count():
            item = self.chips_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        for index, token in enumerate(self._tokens):
            chip = QPushButton(token if self._read_only else f"{token}  ×")
            chip.setFlat(True)
            chip.setCursor(
                Qt.CursorShape.ArrowCursor
                if self._read_only else Qt.CursorShape.PointingHandCursor
            )
            chip.setToolTip(token)
            chip.setEnabled(not self._read_only)
            if not self._read_only:
                chip.clicked.connect(
                    lambda _checked=False, value=token: self.remove_token(value)
                )
            chip.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            self.chips_layout.addWidget(chip)
        self.chips_widget.setVisible(bool(self._tokens))

    def remove_token(self, token: str) -> None:
        self._tokens = [
            item for item in self._tokens if item.casefold() != token.casefold()
        ]
        self._render_chips()
        self.refresh_suggestions()
        self.textChanged.emit(self.text())

    def commit_current(self, value: str | None = None) -> None:
        token = (self.editor.text() if value is None else value).strip()
        if token:
            self._add_token(token)
            self.editor.clear()
            self._render_chips()
            self.refresh_suggestions()
            self.textChanged.emit(self.text())

    def refresh_suggestions(self, text: str | None = None) -> None:
        query = (self.editor.text() if text is None else text).strip().casefold()
        selected = {token.casefold() for token in self._tokens}
        candidates = [
            tag for tag in self.tags_provider()
            if tag.casefold() not in selected
        ]
        if query:
            candidates = [
                tag for tag in candidates
                if query in tag.casefold()
                or SequenceMatcher(None, query, tag.casefold()).ratio() >= 0.3
            ]
            candidates.sort(
                key=lambda tag: (
                    0 if tag.casefold().startswith(query) else
                    1 if query in tag.casefold() else 2,
                    -SequenceMatcher(None, query, tag.casefold()).ratio(),
                    tag.casefold(),
                )
            )
        self.suggestions.clear()
        self.suggestions.addItems(candidates[:5])
        self.suggestions.setVisible(
            bool(candidates) and not self._read_only and self.editor.hasFocus()
        )

    def apply_suggestion(self, item) -> None:
        self.commit_current(item.text())


def current_date_format() -> str:
    app = QApplication.instance()
    value = app.property("labmanager_date_format") if app is not None else None
    return (
        value
        if isinstance(value, str) and value in DATE_FORMATS
        else "yyyy-MM-dd"
    )


def format_date(value: object) -> str:
    text = str(value or "")
    parsed = QDate.fromString(text, Qt.DateFormat.ISODate)
    if not parsed.isValid():
        return text
    return parsed.toString(current_date_format())


def current_time_format() -> str:
    app = QApplication.instance()
    value = app.property("labmanager_time_format") if app is not None else None
    return (
        value
        if isinstance(value, str) and value in TIME_FORMATS
        else "%H:%M"
    )


def format_datetime(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        if not text or ("T" not in text and " " not in text):
            return text
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return text
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    local = parsed.astimezone()
    date_text = QDate(local.year, local.month, local.day).toString(
        current_date_format()
    )
    return f"{date_text} {local.strftime(current_time_format())}"


class DateEdit(QDateEdit):
    def __init__(self, value: str | None = "", parent=None) -> None:
        super().__init__(parent)
        self._empty_date = QDate(1900, 1, 1)
        self.setDisplayFormat(current_date_format())
        self.setCalendarPopup(True)
        self.setMinimumDate(self._empty_date)
        self.setMaximumDate(QDate(9999, 12, 31))
        self.setSpecialValueText("—")
        self.setText(value)

    def text(self) -> str:
        if self.date() == self._empty_date:
            return ""
        return self.date().toString(Qt.DateFormat.ISODate)

    def setText(self, value: str | None) -> None:
        text = (value or "").strip()
        if not text:
            self.setDate(self._empty_date)
            return
        parsed = QDate.fromString(text, Qt.DateFormat.ISODate)
        if not parsed.isValid():
            parsed = QDate.fromString(text, self.displayFormat())
        self.setDate(parsed if parsed.isValid() else self._empty_date)

    def clear(self) -> None:
        self.setDate(self._empty_date)


def show_search_help(parent: QWidget) -> None:
    dialog = QDialog(parent)
    dialog.setWindowTitle("Search help")
    dialog.setMinimumSize(360, 180)
    layout = QVBoxLayout(dialog)
    if getattr(parent.window(), "_offline_database", None) is not None:
        help_text = (
            "Search names with plain text. Prefix a search with $ to search "
            "aliases, or # to search tags in the offline workspace."
            "\n\nExamples:\n  buffer\n  $tris\n  #safety"
        )
    else:
        help_text = (
            "Search names with plain text. Prefix a search with $ to search aliases, "
            "# to search tags, or @ to search usernames and visible email/phone "
            "details in an online workspace."
            "\n\nExamples:\n  buffer\n  $tris\n  #safety\n  @chemist\n  @example.org"
        )
    explanation = QLabel(help_text)
    explanation.setWordWrap(True)
    layout.addWidget(explanation)
    close = QPushButton("Close")
    close.clicked.connect(dialog.accept)
    layout.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
    dialog.resize(380, 190)
    dialog.exec()


def add_default_tooltips(root: QWidget) -> None:
    for button in root.findChildren(QPushButton):
        if button.text() and not button.toolTip():
            button.setToolTip(button.text().replace("&", ""))
    for field in root.findChildren(QLineEdit):
        if field.placeholderText() and not field.toolTip():
            field.setToolTip(field.placeholderText())
