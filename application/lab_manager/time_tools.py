from __future__ import annotations

import ctypes
import platform
import sys
import time
import uuid
from datetime import datetime
from typing import Callable

from PySide6.QtCore import QDateTime, QPoint, QTime, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QGuiApplication, QIcon, QMouseEvent, QPainter, QPen
)
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QApplication,
    QPushButton,
    QSystemTrayIcon,
    QScrollArea,
    QStyle,
    QTabWidget,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)


class DesktopTimeWidget(QFrame):
    closed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._drag_offset: QPoint | None = None
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self.setToolTip("Drag to move this desktop widget")
        self.setObjectName("timeToolDesktopWidget")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        self.setStyleSheet(
            "#timeToolDesktopWidget { "
            "background: rgba(18, 28, 48, 245); "
            "border: 1px solid rgba(255, 255, 255, 70); "
            "border-radius: 22px; }"
        )

    def apply_desktop_window_type(self) -> None:
        system = platform.system().casefold()
        hwnd = int(self.winId())
        if system == "windows":
            try:
                user32 = ctypes.windll.user32
                HWND_BOTTOM = 1
                SWP_NOMOVE = 0x0002
                SWP_NOSIZE = 0x0001
                SWP_NOACTIVATE = 0x0010
                GWL_EXSTYLE = -20
                WS_EX_TOOLWINDOW = 0x00000080
                get_window_long = getattr(
                    user32, "GetWindowLongPtrW", user32.GetWindowLongW
                )
                get_window_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
                get_window_long.restype = ctypes.c_ssize_t
                set_window_long = getattr(
                    user32, "SetWindowLongPtrW", user32.SetWindowLongW
                )
                set_window_long.argtypes = [
                    ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t
                ]
                set_window_long.restype = ctypes.c_ssize_t
                set_window_pos = user32.SetWindowPos
                set_window_pos.argtypes = [
                    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
                    ctypes.c_int, ctypes.c_int, ctypes.c_int,
                    ctypes.c_uint,
                ]
                set_window_pos.restype = ctypes.c_int
                ex_style = get_window_long(ctypes.c_void_p(hwnd), GWL_EXSTYLE)
                set_window_long(
                    ctypes.c_void_p(hwnd),
                    GWL_EXSTYLE,
                    ex_style | WS_EX_TOOLWINDOW,
                )
                set_window_pos(
                    ctypes.c_void_p(hwnd),
                    ctypes.c_void_p(HWND_BOTTOM),
                    0,
                    0,
                    0,
                    0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                )
            except (AttributeError, OSError):
                pass
        elif system == "linux":
            if QGuiApplication.platformName().casefold() != "xcb":
                return
            try:
                x11 = ctypes.CDLL("libX11.so.6")
                x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
                x11.XOpenDisplay.restype = ctypes.c_void_p
                x11.XInternAtom.argtypes = [
                    ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int
                ]
                x11.XInternAtom.restype = ctypes.c_ulong
                x11.XChangeProperty.argtypes = [
                    ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
                    ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
                    ctypes.c_void_p, ctypes.c_int,
                ]
                x11.XChangeProperty.restype = ctypes.c_int
                x11.XFlush.argtypes = [ctypes.c_void_p]
                x11.XFlush.restype = ctypes.c_int
                x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
                x11.XCloseDisplay.restype = ctypes.c_int
                display = x11.XOpenDisplay(None)
                if not display:
                    return
                atom_name = b"_NET_WM_WINDOW_TYPE_DESKTOP"
                atom = x11.XInternAtom(display, atom_name, False)
                x11.XChangeProperty(
                    display,
                    ctypes.c_ulong(hwnd),
                    x11.XInternAtom(
                        display, b"_NET_WM_WINDOW_TYPE", False
                    ),
                    x11.XInternAtom(display, b"ATOM", False),
                    32,
                    0,
                    ctypes.byref(ctypes.c_ulong(atom)),
                    1,
                )
                x11.XFlush(display)
                x11.XCloseDisplay(display)
            except (AttributeError, OSError):
                pass
        elif system == "darwin":
            # Qt's macOS NSView can be raised to the desktop window level,
            # below normal application windows, through the Cocoa NSObject
            # bridge exposed by the system Objective-C runtime.
            try:
                objc = ctypes.cdll.LoadLibrary(
                    "/usr/lib/libobjc.A.dylib"
                )
                objc.objc_getClass.restype = ctypes.c_void_p
                objc.sel_registerName.restype = ctypes.c_void_p
                send = objc.objc_msgSend
                send.restype = ctypes.c_void_p
                view = ctypes.c_void_p(hwnd)
                window = send(view, objc.sel_registerName(b"window"))
                if window:
                    send(
                        ctypes.c_void_p(window),
                        objc.sel_registerName(b"setLevel:"),
                        ctypes.c_int(-2147483620),
                    )
            except (AttributeError, OSError):
                pass

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = (
                event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            )
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if (
            self._drag_offset is not None
            and event.buttons() & Qt.MouseButton.LeftButton
        ):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = None
        super().mouseReleaseEvent(event)

    def closeEvent(self, event) -> None:
        self.closed.emit()
        super().closeEvent(event)


class AnalogClock(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(108, 108)
        self.setAccessibleName("Current local time, analog clock")

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        side = min(self.width(), self.height())
        painter.translate(self.width() / 2, self.height() / 2)
        painter.scale(side / 108, side / 108)
        text_color = self.palette().color(self.foregroundRole())
        painter.setPen(QPen(text_color, 2))
        painter.setBrush(self.palette().color(self.backgroundRole()))
        painter.drawEllipse(-50, -50, 100, 100)
        for tick in range(12):
            painter.save()
            painter.rotate(tick * 30)
            painter.setPen(QPen(text_color, 2 if tick % 3 == 0 else 1))
            painter.drawLine(0, -43, 0, -47)
            painter.restore()
        now = QTime.currentTime()
        painter.setPen(QPen(text_color, 4))
        painter.save()
        painter.rotate((now.hour() % 12 + now.minute() / 60) * 30)
        painter.drawLine(0, 3, 0, -25)
        painter.restore()
        painter.setPen(QPen(QColor("#3b82f6"), 2))
        painter.save()
        painter.rotate((now.minute() + now.second() / 60) * 6)
        painter.drawLine(0, 4, 0, -37)
        painter.restore()
        painter.setPen(QPen(QColor("#3b82f6"), 1))
        painter.save()
        painter.rotate(now.second() * 6)
        painter.drawLine(0, 8, 0, -42)
        painter.restore()


class TimeToolsWidget(QWidget):
    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        on_complete: Callable[[str, str], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.on_complete = on_complete or (lambda _kind, _name: None)
        self.records: dict[str, list[dict]] = {
            "Alarm": [],
            "Timer": [],
            "Stopwatch": [],
        }
        self.card_layouts: dict[str, QVBoxLayout] = {}
        self.add_buttons: list[QPushButton] = []
        self.clock = QTimer(self)
        self.clock.setInterval(250)
        self.clock.timeout.connect(self.refresh_displays)
        self.tray_icon: QSystemTrayIcon | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        title = QLabel("Alarms, timers, and stopwatches")
        title.setObjectName("section_title")
        root.addWidget(title)
        clock_panel = QFrame()
        clock_panel.setObjectName("timeToolClock")
        clock_panel.setProperty("panel", "true")
        clock_layout = QHBoxLayout(clock_panel)
        clock_layout.addWidget(AnalogClock())
        clock_text = QVBoxLayout()
        self.clock_display = QLabel()
        self.clock_display.setObjectName("timeToolClockDisplay")
        self.clock_date = QLabel()
        self.clock_date.setObjectName("caption")
        clock_text.addWidget(self.clock_display)
        clock_text.addWidget(self.clock_date)
        clock_text.addStretch()
        clock_layout.addLayout(clock_text, 1)
        root.addWidget(clock_panel)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)
        self._create_tray_icon()
        for kind in self.records:
            page = QWidget()
            page_layout = QVBoxLayout(page)
            header = QHBoxLayout()
            add_button = QPushButton(f"Add {kind.lower()}")
            add_button.setObjectName("primary")
            self.add_buttons.append(add_button)
            add_button.clicked.connect(
                lambda _checked=False, selected_kind=kind:
                self.create_record(selected_kind)
            )
            header.addStretch()
            header.addWidget(add_button)
            page_layout.addLayout(header)
            scroll = QScrollArea(page)
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            host = QWidget()
            card_layout = QVBoxLayout(host)
            card_layout.setContentsMargins(2, 2, 2, 2)
            card_layout.setSpacing(8)
            card_layout.addStretch()
            scroll.setWidget(host)
            page_layout.addWidget(scroll, 1)
            self.card_layouts[kind] = card_layout
            self.tabs.addTab(page, kind)
        self.clock.start()

    def _create_tray_icon(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        icon = QIcon()
        parent_window = self.window()
        app_icon = getattr(parent_window, "app_icon", None)
        if isinstance(app_icon, QIcon) and not app_icon.isNull():
            icon = app_icon
        if icon.isNull():
            icon = parent_window.windowIcon()
        if icon.isNull():
            icon = self.style().standardIcon(
                QStyle.StandardPixmap.SP_ComputerIcon
            )
        self.tray_icon = QSystemTrayIcon(
            icon, self
        )
        self.tray_icon.setToolTip(
            "LabManager — alarms, timers, and stopwatches"
        )
        self.tray_icon.activated.connect(self._tray_activated)
        self.tray_icon.setContextMenu(QMenu(self))
        self.tray_icon.contextMenu().aboutToShow.connect(
            self._populate_tray_menu
        )

    def _tray_activated(
        self, reason: QSystemTrayIcon.ActivationReason
    ) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            for records in self.records.values():
                for record in records:
                    if record.get("floating"):
                        self._show_record_window(record)
                        return
            self.show()
            self.raise_()
            self.activateWindow()

    def _populate_tray_menu(self) -> None:
        if self.tray_icon is None:
            return
        menu = self.tray_icon.contextMenu()
        menu.clear()
        for kind, records in self.records.items():
            for record in records:
                status = str(record.get("display").text()) if record.get(
                    "display"
                ) is not None else record["name"]
                row = menu.addMenu(f"{kind}: {record['name']} — {status}")
                row.menuAction().setObjectName("timeToolTrayRow")
                row.menuAction().triggered.connect(
                    lambda _checked=False, selected=record:
                        self._show_record_window(selected)
                )
                if kind == "Alarm":
                    label = "Disable" if record["active"] else "Enable"
                    toggle = row.addAction(label)
                    toggle.triggered.connect(
                        lambda _checked=False, selected=record:
                            self._toggle_alarm_from_tray(selected)
                    )
                elif kind == "Timer":
                    label = (
                        "Pause"
                        if record["active"]
                        else "Resume" if record["remaining"] > 0 else "Finished"
                    )
                    toggle = row.addAction(label)
                    toggle.setEnabled(record["remaining"] > 0)
                    toggle.triggered.connect(
                        lambda _checked=False, selected=record:
                            self._toggle_timer_from_tray(selected)
                    )
                else:
                    label = "Pause" if record["started_at"] else "Start"
                    toggle = row.addAction(label)
                    toggle.triggered.connect(
                        lambda _checked=False, selected=record:
                            self._toggle_stopwatch_from_tray(selected)
                    )
                cancel = row.addAction("Cancel")
                cancel.triggered.connect(
                    lambda _checked=False, selected=record, type_name=kind:
                        self.remove_record(type_name, selected)
                )
        if not menu.actions():
            menu.addAction("No active time tools").setEnabled(False)

    def _show_record_window(self, record: dict) -> None:
        panel = record.get("floating")
        if panel is not None:
            panel.show()
            panel.raise_()
            panel.activateWindow()
            return
        self.tabs.setCurrentIndex(list(self.records).index(
            next(
                kind for kind, records in self.records.items()
                if record in records
            )
        ))
        self.show()
        self.raise_()
        self.activateWindow()

    def _toggle_alarm_from_tray(self, record: dict) -> None:
        record["active"] = not record["active"]
        record["fired"] = False
        control = record["card"].findChild(QPushButton, "timeToolControl")
        if control is not None:
            control.setText("Disable" if record["active"] else "Enable")
        self.refresh_displays()

    def _toggle_timer_from_tray(self, record: dict) -> None:
        button = record["card"].findChild(QPushButton, "timeToolControl")
        if button is not None:
            self._toggle_timer(record, button)

    def _toggle_stopwatch_from_tray(self, record: dict) -> None:
        button = record["card"].findChild(QPushButton, "timeToolControl")
        if button is not None:
            self._toggle_stopwatch(record, button)

    def set_create_enabled(self, enabled: bool) -> None:
        for button in self.add_buttons:
            button.setEnabled(enabled)

    def create_record(self, kind: str) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Add {kind.lower()}")
        dialog.setMinimumSize(420, 220)
        form = QFormLayout(dialog)
        name = QLineEdit(f"{kind} {len(self.records[kind]) + 1}")
        form.addRow("Name", name)
        scheduled_date: QDateEdit | None = None
        scheduled_time: QTimeEdit | None = None
        duration: QTimeEdit | None = None
        repeat: QComboBox | None = None
        if kind == "Alarm":
            default_due = QDateTime.currentDateTime().addSecs(3600)
            app = QApplication.instance()
            date_format = (
                app.property("labmanager_date_format")
                if app is not None else "yyyy-MM-dd"
            )
            time_format_setting = (
                app.property("labmanager_time_format")
                if app is not None else "%H:%M"
            )
            scheduled_date = QDateEdit(default_due.date())
            scheduled_date.setObjectName("alarmDate")
            scheduled_date.setDisplayFormat(
                str(date_format or "yyyy-MM-dd")
                .replace("MM", "MM")
            )
            scheduled_date.setCalendarPopup(True)
            scheduled_date.setKeyboardTracking(False)
            form.addRow("Date", scheduled_date)
            scheduled_time = QTimeEdit(QTime(
                default_due.time().hour(),
                default_due.time().minute(),
            ))
            scheduled_time.setObjectName("alarmTime")
            scheduled_time.setDisplayFormat(
                "hh:mm AP"
                if str(time_format_setting) == "%I:%M %p"
                else "HH:mm"
            )
            scheduled_time.setButtonSymbols(
                QAbstractSpinBox.ButtonSymbols.UpDownArrows
            )
            scheduled_time.setKeyboardTracking(False)
            scheduled_time.setToolTip(
                "Select the hour or minute, then type or use the arrows."
            )
            form.addRow("Time", scheduled_time)
            repeat = QComboBox()
            repeat.addItem("Never", "none")
            repeat.addItem("Every day", "day")
            repeat.addItem("Every week", "week")
            repeat.addItem("Every month", "month")
            repeat.addItem("Every year", "year")
            form.addRow("Repeat every", repeat)
        elif kind == "Timer":
            duration = QTimeEdit(QTime(0, 1, 0))
            duration.setDisplayFormat("HH:mm:ss")
            duration.setKeyboardTracking(False)
            duration.setMinimumTime(QTime(0, 0, 1))
            duration.setMaximumTime(QTime(23, 59, 59))
            form.addRow("Duration", duration)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel
            | QDialogButtonBox.StandardButton.Ok
        )
        buttons.rejected.connect(dialog.reject)
        buttons.accepted.connect(dialog.accept)
        form.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        record = {
            "id": uuid.uuid4().hex,
            "name": name.text().strip() or kind,
            "active": True,
            "fired": False,
            "elapsed": 0.0,
            "started_at": None,
            "due_at": None,
            "remaining": 0.0,
            "repeat": str(repeat.currentData()) if repeat is not None else "none",
            "floating": None,
            "display": None,
        }
        if kind == "Alarm":
            assert scheduled_date is not None and scheduled_time is not None
            selected_time = scheduled_time.time()
            due_at = QDateTime(
                scheduled_date.date(),
                QTime(selected_time.hour(), selected_time.minute()),
            )
            record["due_at"] = due_at.toSecsSinceEpoch()
        elif kind == "Timer":
            assert duration is not None
            duration_time = duration.time()
            record["remaining"] = float(
                duration_time.hour() * 3600
                + duration_time.minute() * 60
                + duration_time.second()
            )
            record["started_at"] = time.monotonic()
        self.records[kind].append(record)
        self._add_card(kind, record)
        if not self.clock.isActive():
            self.clock.start()
        if self.tray_icon is not None:
            self.tray_icon.show()
        self.refresh_displays()

    def _add_card(self, kind: str, record: dict) -> None:
        card = QFrame()
        card.setObjectName("timeToolCard")
        card.setProperty("panel", "true")
        row = QHBoxLayout(card)
        row.setContentsMargins(12, 8, 12, 8)
        details = QVBoxLayout()
        name = QLabel(record["name"])
        name.setObjectName("subsection_title")
        display = QLabel()
        display.setObjectName("caption")
        details.addWidget(name)
        details.addWidget(display)
        row.addLayout(details, 1)
        record["display"] = display
        float_toggle = QCheckBox("Floating")
        float_toggle.toggled.connect(
            lambda enabled, selected=record:
            self._toggle_floating(selected, enabled)
        )
        row.addWidget(float_toggle)
        record["floating_toggle"] = float_toggle
        if kind == "Stopwatch":
            control = QPushButton("Start")
            control.setObjectName("timeToolControl")
            control.clicked.connect(
                lambda _checked=False, selected=record, button=control:
                self._toggle_stopwatch(selected, button)
            )
            reset = QPushButton("Reset")
            reset.clicked.connect(
                lambda _checked=False, selected=record:
                self._reset_stopwatch(selected)
            )
            row.addWidget(control)
            row.addWidget(reset)
        elif kind == "Timer":
            control = QPushButton("Pause")
            control.setObjectName("timeToolControl")
            control.clicked.connect(
                lambda _checked=False, selected=record, button=control:
                self._toggle_timer(selected, button)
            )
            row.addWidget(control)
        else:
            control = QPushButton("Disable")
            control.setObjectName("timeToolControl")
            control.clicked.connect(
                lambda _checked=False, selected=record, button=control:
                self._toggle_alarm(selected, button)
            )
            row.addWidget(control)
        remove = QPushButton("Remove")
        remove.setObjectName("danger")
        remove.clicked.connect(
            lambda _checked=False, selected=record, target_kind=kind:
            self.remove_record(target_kind, selected)
        )
        row.addWidget(remove)
        self.card_layouts[kind].insertWidget(
            self.card_layouts[kind].count() - 1, card
        )
        record["card"] = card

    def _toggle_floating(self, record: dict, enabled: bool) -> None:
        floating = record.get("floating")
        if enabled and floating is None:
            floating = QDialog(self.window())
            floating.setWindowTitle(record["name"])
            floating.setWindowFlags(
                Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint
            )
            floating.setMinimumSize(220, 90)
            layout = QVBoxLayout(floating)
            label = QLabel()
            label.setObjectName("section_title")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(label)
            floating.resize(240, 100)
            record["floating"] = floating
            record["floating_label"] = label
            floating.finished.connect(
                lambda _result, selected=record, panel=floating:
                self._floating_closed(selected, panel)
            )
        if enabled and record.get("floating") is not None:
            record["floating"].show()
        elif floating is not None:
            record["floating"] = None
            record.pop("floating_label", None)
            floating.close()
        self.refresh_displays()

    def _floating_closed(self, record: dict, floating: QDialog) -> None:
        if record.get("floating") is not floating:
            return
        record["floating"] = None
        record.pop("floating_label", None)
        toggle = record.get("floating_toggle")
        if toggle is not None:
            toggle.blockSignals(True)
            toggle.setChecked(False)

    def _toggle_stopwatch(self, record: dict, button: QPushButton) -> None:
        if record["started_at"] is None:
            record["started_at"] = time.monotonic()
            button.setText("Pause")
        else:
            record["elapsed"] += time.monotonic() - record["started_at"]
            record["started_at"] = None
            button.setText("Start")
        self.refresh_displays()

    def _reset_stopwatch(self, record: dict) -> None:
        record["elapsed"] = 0.0
        if record["started_at"] is not None:
            record["started_at"] = time.monotonic()
        self.refresh_displays()

    def _toggle_timer(self, record: dict, button: QPushButton) -> None:
        if record["active"]:
            record["remaining"] = max(
                0.0,
                record["remaining"]
                - (time.monotonic() - record["started_at"]),
            )
            record["active"] = False
            record["started_at"] = None
            button.setText("Resume")
        elif record["remaining"] > 0:
            record["active"] = True
            record["started_at"] = time.monotonic()
            button.setText("Pause")
        self.refresh_displays()

    def _toggle_alarm(self, record: dict, button: QPushButton) -> None:
        record["active"] = not record["active"]
        record["fired"] = False
        button.setText("Disable" if record["active"] else "Enable")
        self.refresh_displays()

    def remove_record(self, kind: str, record: dict) -> None:
        self.records[kind].remove(record)
        floating = record.get("floating")
        if floating is not None:
            floating.close()
        card = record.get("card")
        if card is not None:
            card.deleteLater()
        if self.tray_icon is not None and not any(self.records.values()):
            self.tray_icon.hide()

    def refresh_displays(self) -> None:
        now = time.monotonic()
        wall_now = time.time()
        current_time = datetime.now().astimezone()
        self.clock_display.setText(current_time.strftime("%H:%M:%S"))
        self.clock_date.setText(current_time.strftime("%A, %d %B %Y"))
        for kind, records in self.records.items():
            for record in records:
                if kind == "Stopwatch":
                    elapsed = record["elapsed"]
                    if record["started_at"] is not None:
                        elapsed += now - record["started_at"]
                    value = self._format_duration(elapsed)
                    status = f"Elapsed: {value}"
                elif kind == "Timer":
                    remaining = record["remaining"]
                    if record["active"]:
                        remaining -= now - record["started_at"]
                    remaining = max(0.0, remaining)
                    value = self._format_duration(remaining)
                    if remaining <= 0 and record["active"]:
                        record["active"] = False
                        record["started_at"] = None
                        record["fired"] = True
                        self.on_complete("timers", record["name"])
                    status = (
                        f"Timer finished — {value}"
                        if record["fired"]
                        else f"Remaining: {value}"
                    )
                else:
                    due_at = float(record["due_at"])
                    if record["active"] and wall_now >= due_at:
                        self.on_complete("alarms", record["name"])
                        repeat = record.get("repeat", "none")
                        if repeat == "none":
                            record["active"] = False
                            record["fired"] = True
                        else:
                            next_due = QDateTime.fromSecsSinceEpoch(
                                int(due_at)
                            )
                            while next_due.toSecsSinceEpoch() <= wall_now:
                                if repeat == "day":
                                    next_due = next_due.addDays(1)
                                elif repeat == "week":
                                    next_due = next_due.addDays(7)
                                elif repeat == "month":
                                    next_due = next_due.addMonths(1)
                                elif repeat == "year":
                                    next_due = next_due.addYears(1)
                                else:
                                    raise ValueError(
                                        f"Unsupported alarm repeat: {repeat}"
                                    )
                            record["due_at"] = next_due.toSecsSinceEpoch()
                            record["fired"] = False
                    status = (
                        "Alarm time reached"
                        if record["fired"]
                        else datetime.fromtimestamp(due_at).strftime(
                            "Scheduled for %Y-%m-%d %H:%M"
                        )
                    )
                    if record.get("repeat", "none") != "none" and record["active"]:
                        status = (
                            f"Repeats every {record['repeat']} — "
                            f"next at {datetime.fromtimestamp(record['due_at']).strftime('%Y-%m-%d %H:%M')}"
                        )
                display = record.get("display")
                if display is not None:
                    display.setText(status)
                floating_label = record.get("floating_label")
                if floating_label is not None:
                    floating_label.setText(status)

    @staticmethod
    def _format_duration(seconds: float) -> str:
        total = max(0, int(seconds))
        hours, remainder = divmod(total, 3600)
        minutes, seconds_left = divmod(remainder, 60)
        return (
            f"{hours:02}:{minutes:02}:{seconds_left:02}"
            if hours
            else f"{minutes:02}:{seconds_left:02}"
        )

