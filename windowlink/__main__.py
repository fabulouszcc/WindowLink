"""WindowLink desktop application."""
import base64
import hashlib
import json
import math
import socket
import sys
import threading
import time
from collections import deque
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

if sys.platform not in {"darwin", "win32"}:
    raise SystemExit("WindowLink 当前支持 macOS 和 Windows。")

from PySide6.QtCore import QByteArray, QBuffer, QFileInfo, QIODevice, QPoint, QRect, QSettings, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileIconProvider, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QInputDialog, QListWidget, QListWidgetItem, QMainWindow, QMenu, QPushButton, QStackedWidget, QSystemTrayIcon,
    QToolButton, QVBoxLayout, QWidget,
)

from . import IDLE_POLL_HZ, TARGET_FPS, aspect, clipboard, dashboard, keys, platform_io, startup, video
from .clipboard_sync import ClipboardSync
from .lan import Peer, PeerError, Share, StreamReader, read_state, state_directory, write_state

if platform_io.IS_MAC:
    from AppKit import (NSApplication, NSApplicationActivationPolicyAccessory,
                        NSApplicationActivationPolicyRegular)
    from . import mac_permissions
else:
    from .windows_viewer import RemoteView, run_viewer

ROLE = Qt.ItemDataRole.UserRole
QT_KEYS = {
    Qt.Key.Key_Backspace: "BackSpace", Qt.Key.Key_Return: "Return", Qt.Key.Key_Enter: "Return",
    Qt.Key.Key_Tab: "Tab", Qt.Key.Key_Backtab: "Tab", Qt.Key.Key_Escape: "Escape",
    Qt.Key.Key_Left: "Left", Qt.Key.Key_Right: "Right", Qt.Key.Key_Up: "Up", Qt.Key.Key_Down: "Down",
    Qt.Key.Key_Delete: "Delete", Qt.Key.Key_Space: "Space", Qt.Key.Key_Home: "Home",
    Qt.Key.Key_End: "End", Qt.Key.Key_PageUp: "PageUp", Qt.Key.Key_PageDown: "PageDown",
}
QT_KEYS.update({getattr(Qt.Key, f"Key_F{n}"): f"F{n}" for n in range(1, 13)})
QT_MODIFIERS = {
    Qt.KeyboardModifier.ShiftModifier: "shift",
    Qt.KeyboardModifier.AltModifier: "alt",
    Qt.KeyboardModifier.ControlModifier: "meta" if sys.platform == "darwin" else "control",
    Qt.KeyboardModifier.MetaModifier: "control" if sys.platform == "darwin" else "meta",
}


def source_icon(system, encoded=""):
    canvas = QPixmap(64, 64)
    canvas.fill(Qt.GlobalColor.transparent)
    app_icon = QPixmap()
    if encoded:
        try:
            app_icon.loadFromData(base64.b64decode(encoded, validate=True), "PNG")
        except ValueError:
            pass
    painter = QPainter(canvas)
    if not app_icon.isNull():
        painter.drawPixmap(QRect(0, 0, 59, 59), app_icon)
        painter.translate(36, 36)
        painter.scale(28 / 64, 28 / 64)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#0876bf" if system == "Windows" else "#252a30"))
    painter.drawRoundedRect(0, 0, 64, 64, 13, 13)
    painter.setBrush(Qt.GlobalColor.white)
    if system == "Windows":
        for x in (15, 34):
            for y in (15, 34):
                painter.drawRect(x, y, 15, 15)
    else:
        painter.drawEllipse(17, 23, 21, 27)
        painter.drawEllipse(28, 23, 21, 27)
        painter.save()
        painter.translate(34, 20)
        painter.rotate(-35)
        painter.drawEllipse(-1, -4, 13, 6)
        painter.restore()
        painter.setBrush(QColor("#252a30"))
        painter.drawEllipse(41, 22, 15, 14)
    painter.end()
    return QIcon(canvas)


class View(QWidget):
    work_finished = Signal()

    def __init__(self, peer, entry, system, host_ime=True, settings=None, hardware=True):
        super().__init__()
        self.frame_ratio = 0.0
        self.native_sizing = False
        self.native_sizing_axis = None
        self.native_sizing_start = None
        self.width_drives_resize = True
        self.settings = settings
        self.size_key = None
        self.app_size_key = None
        if settings is not None:
            app_key = json.dumps([peer.fingerprint or peer.address, entry["app"]])
            self.app_size_key = "window_sizes/" + hashlib.sha256(app_key.encode()).hexdigest()
            self.size_key = self.app_size_key + "/" + hashlib.sha256(entry["title"].encode()).hexdigest()
        self.restoring_size = False
        self.size_timer = QTimer(self)
        self.size_timer.setSingleShot(True)
        self.size_timer.timeout.connect(self.save_size)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.resize_timer = QTimer(self)
        self.resize_timer.setSingleShot(True)
        self.resize_timer.timeout.connect(self.correct_resize)
        self.setWindowTitle(f'{entry["title"]} · {system}')
        self.setWindowIcon(source_icon(system, entry.get("icon", "")))
        self.group_error = ""
        if sys.platform == "win32":
            try:
                platform_io.set_window_group(int(self.winId()), peer.host, entry["app"],
                                             entry["app"] + " · " + system)
            except Exception as error:
                self.group_error = f"任务栏分组不可用 · {error}"
        self.resize(880, 580)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.composition = ""
        self.set_host_ime(host_ime)
        self.ime_switch = QShortcut(QKeySequence("Ctrl+Alt+Space"), self)
        self.ime_switch.activated.connect(self.switch_host_ime)
        self.caret = QRect(16, 16, 1, self.fontMetrics().height())
        self.peer = peer
        self.remote_system = system
        self.path = f'/windows/{entry["id"]}'
        self.reader = ThreadPoolExecutor(max_workers=1)
        self.writer = ThreadPoolExecutor(max_workers=1)
        self.frame_task = None
        self.stream = None
        self.stream_available = True
        self.stream_lock = threading.Lock()
        self.stream_frame = None
        self.stream_traffic = deque(maxlen=TARGET_FPS * 2)
        self.frame_started = 0
        self.frame_deadline = 0
        self.closed = False
        self.last_frame_ms = None
        self.frame_timing = None
        self.frame_tag = ""
        self.frame_jpeg = b""
        self.video_decoder = video.Decoder() if video.supports_codec("r") else None
        self.hardware = hardware
        self.hardware_failed = False
        self.frame_codec = "—"
        # Statistics cover one second, even if diagnostics are never opened.
        self.frame_times = deque(maxlen=TARGET_FPS * 2)
        self.frame_traffic = deque(maxlen=TARGET_FPS * 2)
        self.last_frame_change = time.monotonic()
        self.retry_after = 0
        self.input_task = None
        self.pending = []
        self.frame = QPixmap()
        self.area = QRect()
        self.message = "正在读取窗口…"
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.tick)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.work_finished.connect(self.tick, Qt.ConnectionType.QueuedConnection)
        self.timer.start(0)

    def wake_on_completion(self, _future):
        if not self.closed:
            self.work_finished.emit()

    def tick(self):
        if self.closed:
            return
        if self.input_task and self.input_task.done():
            try:
                self.input_task.result()
            except Exception as error:
                self.pending.clear()
                self.message = str(error)
                self.update()
            self.input_task = None
        if not self.input_task and self.pending:
            self.input_task = self.writer.submit(self.peer.request, self.path + "/input",
                                                 self.pending.pop(0))
            self.input_task.add_done_callback(self.wake_on_completion)
        if self.native_sizing:
            # Let the OS draw the last complete frame throughout the drag.
            return
        if self.stream_available:
            self.tick_stream()
            return
        if self.frame_task and not self.frame_task.done():
            return
        if self.frame_task:
            redraw = False
            try:
                self.frame_tag, image, jpeg, codec, sent_bytes, finished = self.frame_task.result()
                self.last_frame_ms = round((finished - self.frame_started) * 1000)
                if image is not None:
                    self.frame = QPixmap.fromImage(image)
                    self.frame_jpeg = jpeg
                    self.frame_codec = codec
                    self.frame_times.append(finished)
                    self.frame_traffic.append((finished, sent_bytes))
                    self.last_frame_change = finished
                    self.set_frame_aspect()
                    redraw = True
                if self.message == "正在读取窗口…" or self.message.startswith("画面中断"):
                    self.message = ""
                    redraw = True
            except Exception as error:
                self.last_frame_ms = None
                self.frame_tag = ""
                self.frame_jpeg = b""
                self.frame_codec = "—"
                self.frame_times.clear()
                self.frame_traffic.clear()
                self.pending.clear()
                if isinstance(error, PeerError) and error.status in (401, 403, 404, 410):
                    self.frame = QPixmap()
                    self.area = QRect()
                self.message = f"画面中断，正在重试 · {error}"
                self.retry_after = time.monotonic() + 1
                redraw = True
            if redraw:
                self.update()
            self.frame_task = None
        now = time.monotonic()
        rate = IDLE_POLL_HZ if now - self.last_frame_change >= 1.0 else TARGET_FPS
        due = max(self.retry_after, self.frame_deadline + 1 / rate)
        if now < due:
            self.timer.start(math.ceil((due - now) * 1000))
            return
        # Keep the 60 Hz phase across the timer's millisecond rounding. If a
        # request runs long, start a fresh period instead of issuing a burst.
        self.frame_deadline = due if now - due < 0.002 else now
        self.frame_started = now
        self.frame_task = self.reader.submit(self.read_frame)
        self.frame_task.add_done_callback(self.wake_on_completion)

    def read_frame(self):
        path = self.path + "/frame"
        try:
            payload, tag, sent_bytes = self.peer.request(
                path, frame_tag=self.frame_tag, previous_frame=self.frame_jpeg,
                video_decoder=self.video_decoder)
        except video.VideoCodecError:
            self.video_decoder = None
            payload, tag, sent_bytes = self.peer.request(path, frame_tag="", previous_frame=b"")
        jpeg = b""
        codec = "—"
        if isinstance(payload, bytes):
            jpeg = payload
            codec = "JPEG"
        elif payload is not None:
            codec = video.LABELS[self.video_decoder.encoder]
        return tag, self.frame_image(payload), jpeg, codec, sent_bytes, time.monotonic()

    @staticmethod
    def frame_image(payload):
        image = None
        if isinstance(payload, bytes):
            image = QImage.fromData(payload, "JPEG")
        elif payload is not None:
            plane = payload.planes[0]
            image = QImage(memoryview(plane), payload.width, payload.height,
                           plane.line_size, QImage.Format.Format_RGB888).copy()
        if image is not None and image.isNull():
            raise ValueError("无法解码窗口画面")
        return image

    def receive_stream(self, stream, hardware):
        for payload, codec, sent_bytes, server_ms, timing in stream.frames(hardware):
            image = self.frame_image(payload)
            finished = time.monotonic()
            with self.stream_lock:
                if stream.cancelled.is_set():
                    return
                notify = self.stream_frame is None
                self.stream_frame = image, codec, finished, server_ms, timing
                self.stream_traffic.append((finished, sent_bytes))
            if notify and not self.closed:
                self.work_finished.emit()

    def tick_stream(self):
        with self.stream_lock:
            received, self.stream_frame = self.stream_frame, None
            self.frame_traffic.extend(self.stream_traffic)
            self.stream_traffic.clear()
        if received:
            image, self.frame_codec, finished, server_ms, self.frame_timing = received
            self.frame = QPixmap.fromImage(image)
            self.last_frame_ms = round(server_ms)
            self.frame_times.append(finished)
            self.set_frame_aspect()
            if self.message == "正在读取窗口…" or self.message.startswith("画面中断"):
                self.message = ""
            self.update()
        if self.frame_task and not self.frame_task.done():
            return
        if self.frame_task:
            task, self.frame_task = self.frame_task, None
            stream, self.stream = self.stream, None
            if not stream.cancelled.is_set():
                try:
                    task.result()
                    raise OSError("串流连接已关闭")
                except PeerError as error:
                    if error.status in (404, 405):
                        self.stream_available = False
                        self.timer.start(0)
                        return
                    if error.status in (401, 403, 410):
                        self.frame = QPixmap()
                        self.area = QRect()
                    self.stream_interrupted(error)
                except video.VideoCodecError as error:
                    if self.hardware and not self.hardware_failed:
                        self.hardware_failed = True
                    else:
                        self.stream_available = False
                    self.stream_interrupted(error)
                except Exception as error:
                    self.stream_interrupted(error)
        wait = self.retry_after - time.monotonic()
        if wait > 0:
            self.timer.start(math.ceil(wait * 1000))
        else:
            self.stream = StreamReader(self.peer, self.path + "/stream")
            self.frame_task = self.reader.submit(self.receive_stream, self.stream,
                                                 self.hardware and not self.hardware_failed)
            self.frame_task.add_done_callback(self.wake_on_completion)

    def stream_interrupted(self, error):
        self.last_frame_ms = None
        self.frame_timing = None
        self.pending.clear()
        self.frame_times.clear()
        self.frame_traffic.clear()
        self.retry_after = time.monotonic() + 1
        self.message = f"画面中断，正在重试 · {error}"
        self.update()

    def set_hardware(self, enabled):
        self.hardware = enabled
        self.hardware_failed = False
        if self.stream:
            self.stream.close()
            with self.stream_lock:
                self.stream_frame = None

    def frames_per_second(self):
        cutoff = time.monotonic() - 1
        while self.frame_times and self.frame_times[0] < cutoff:
            self.frame_times.popleft()
        return len(self.frame_times)

    def video_mbps(self):
        cutoff = time.monotonic() - 1
        while self.frame_traffic and self.frame_traffic[0][0] < cutoff:
            self.frame_traffic.popleft()
        return sum(n for _, n in self.frame_traffic) * 8 / 1_000_000

    def set_host_ime(self, enabled):
        self.host_ime = enabled
        self.composition = ""
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, not enabled)
        if self.hasFocus():
            QApplication.inputMethod().reset()
            QApplication.inputMethod().update(Qt.InputMethodQuery.ImEnabled)
        self.update()

    def switch_host_ime(self):
        if self.host_ime:
            self.enqueue(dict(kind="switch_ime", key="Space"))

    def set_frame_aspect(self):
        width, height = self.frame.width(), self.frame.height()
        if self.frame_ratio and aspect.matches_aspect(width, height, self.frame_ratio):
            return
        first = not self.frame_ratio
        self.frame_ratio = width / height
        if platform_io.IS_MAC:
            platform_io.set_mac_content_aspect(int(self.winId()), (width, height))
        screen = self.screen().availableGeometry()
        preferred_width = width if first else self.width()
        max_width, max_height = int(screen.width() * 0.9), int(screen.height() * 0.85)
        if first and self.size_key:
            saved_size = self.settings.value(self.size_key)
            if saved_size is None:
                saved_size = self.settings.value(self.app_size_key + "/last")
            if isinstance(saved_size, QSize) and not saved_size.isEmpty():
                preferred_width = saved_size.width()
                outer = self.frameGeometry()
                max_width = screen.width() - (outer.width() - self.width())
                max_height = screen.height() - (outer.height() - self.height())
        max_width = min(preferred_width, max_width)
        self.restoring_size = True
        try:
            self.resize(*aspect.proportional_size(
                max_width, max_height, self.frame_ratio, max_width <= max_height * self.frame_ratio))
        finally:
            self.restoring_size = False

    def nativeEvent(self, event_type, message):
        if sys.platform == "win32" and getattr(self, "frame_ratio", 0):
            event = platform_io.wintypes.MSG.from_address(int(message))
            if event.message == 0x0231:  # WM_ENTERSIZEMOVE
                self.native_sizing = True
                self.native_sizing_axis = None
                self.native_sizing_start = self.size()
                self.resize_timer.stop()
            elif event.message == 0x0214 and event.wParam in range(1, 9) and event.lParam:
                drive = platform_io.constrain_windows_sizing(
                    event, self.frame_ratio, self.native_sizing_axis)
                if self.native_sizing:
                    self.native_sizing_axis = drive
                return True, 1
            elif event.message == 0x0232:  # WM_EXITSIZEMOVE
                self.native_sizing = False
                self.native_sizing_axis = None
                self.resize_timer.start(0)
                if self.size_key and self.native_sizing_start != self.size():
                    self.size_timer.start(200)
                self.native_sizing_start = None
                self.update()
                self.timer.start(0)
        return super().nativeEvent(event_type, message)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.native_sizing:
            return
        size = event.size()
        ratio = getattr(self, "frame_ratio", 0)
        if not ratio or size.isEmpty():
            return
        if self.size_key and not self.restoring_size and not self.isMinimized():
            self.size_timer.start(200)
        if aspect.matches_viewport_aspect(size.width(), size.height(), ratio):
            return
        old = event.oldSize()
        self.width_drives_resize = abs(size.width() - old.width()) >= abs(size.height() - old.height()) * ratio
        self.resize_timer.start(90)

    def save_size(self):
        if (self.size_key and self.frame_ratio and not self.native_sizing
                and not (self.isMinimized() or self.isMaximized() or self.isFullScreen())
                and aspect.matches_viewport_aspect(self.width(), self.height(), self.frame_ratio)):
            self.settings.setValue(self.size_key, self.size())
            self.settings.setValue(self.app_size_key + "/last", self.size())
            self.settings.sync()

    def correct_resize(self):
        ratio = self.frame_ratio
        if (self.native_sizing or self.isMinimized()
                or aspect.matches_viewport_aspect(self.width(), self.height(), ratio)):
            return
        if self.isMaximized() or self.isFullScreen():
            screen = self.screen().availableGeometry()
            self.showNormal()
            frame = self.frameGeometry()
            width = screen.width() - (frame.width() - self.width())
            height = screen.height() - (frame.height() - self.height())
            self.resize(*aspect.proportional_size(width, height, ratio, width <= height * ratio))
            frame = self.frameGeometry()
            self.move(screen.center() - QPoint(frame.width() // 2, frame.height() // 2))
        else:
            self.resize(*aspect.proportional_size(
                self.width(), self.height(), ratio, self.width_drives_resize))

    def paintEvent(self, _):
        painter = QPainter(self)
        if not self.frame.isNull():
            if self.native_sizing or aspect.matches_viewport_aspect(self.width(), self.height(), self.frame_ratio):
                self.area = self.rect()
            else:
                size = self.frame.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
                self.area = QRect((self.width() - size.width()) // 2,
                                  (self.height() - size.height()) // 2,
                                  size.width(), size.height())
            if self.area != self.rect():
                painter.fillRect(self.rect(), QColor("#15191d"))
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(self.area, self.frame)
        else:
            painter.fillRect(self.rect(), QColor("#15191d"))
        if self.composition:
            metrics = painter.fontMetrics()
            preview = QRect(self.caret.x(), self.caret.y(),
                            min(self.width(), metrics.horizontalAdvance(self.composition) + 14),
                            metrics.height() + 8)
            preview.moveLeft(max(0, min(preview.left(), self.width() - preview.width())))
            preview.moveTop(max(0, min(preview.top(), self.height() - preview.height())))
            painter.fillRect(preview, QColor("#252a30"))
            painter.setPen(Qt.GlobalColor.white)
            painter.drawText(preview.adjusted(7, 0, -7, 0),
                             Qt.AlignmentFlag.AlignVCenter, self.composition)
        if self.message:
            painter.fillRect(0, self.height() - 30, self.width(), 30, QColor("#252a30"))
            painter.setPen(Qt.GlobalColor.white)
            painter.drawText(10, self.height() - 10, self.message)

    def enqueue(self, event):
        if (not self.frame.isNull() and not self.message.startswith("画面中断")
                and len(self.pending) < 24):
            self.last_frame_change = time.monotonic()
            self.message = ""
            self.pending.append(event)
            self.tick()

    def pointer(self, event, kind, **details):
        point = event.position()
        if not self.area.isEmpty():
            x = (point.x() - self.area.x()) / self.area.width()
            y = (point.y() - self.area.y()) / self.area.height()
            if 0 <= x < 1 and 0 <= y < 1:
                self.enqueue(dict(kind=kind, x=x, y=y, **details))

    def mousePressEvent(self, event):
        self.click(event, double=False)

    def mouseDoubleClickEvent(self, event):
        self.click(event, double=True)

    def click(self, event, double):
        if event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            self.setFocus()
            self.caret.moveTopLeft(event.position().toPoint())
            QApplication.inputMethod().update(Qt.InputMethodQuery.ImCursorRectangle)
            self.pointer(event, "click", right=event.button() == Qt.MouseButton.RightButton,
                         double=double, activate=self.host_ime, background=not self.host_ime)

    def wheelEvent(self, event):
        if event.angleDelta().y():
            self.pointer(event, "scroll", up=event.angleDelta().y() > 0, background=not self.host_ime)

    def inputMethodQuery(self, query):
        if query == Qt.InputMethodQuery.ImEnabled:
            return not self.host_ime
        if query == Qt.InputMethodQuery.ImCursorRectangle:
            return self.caret
        if query in (Qt.InputMethodQuery.ImSurroundingText, Qt.InputMethodQuery.ImCurrentSelection):
            return ""
        if query in (Qt.InputMethodQuery.ImCursorPosition, Qt.InputMethodQuery.ImAnchorPosition):
            return 0
        return super().inputMethodQuery(query)

    def inputMethodEvent(self, event):
        if self.host_ime:
            event.ignore()
            return
        self.composition = event.preeditString()
        self.send_text(event.commitString())
        self.update()
        event.accept()

    def focusOutEvent(self, event):
        self.composition = ""
        self.update()
        super().focusOutEvent(event)

    def send_text(self, text):
        if text and text.isprintable():
            for start in range(0, len(text), 256):
                self.enqueue(dict(kind="text", text=text[start:start + 256], background=not self.host_ime))

    def keyPressEvent(self, event):
        key = QT_KEYS.get(event.key())
        if self.host_ime:
            if key is None and 32 <= event.key() < 127:
                key = chr(event.key())
            if key in keys.MAC_KEYS:
                modifiers = [name for flag, name in QT_MODIFIERS.items() if event.modifiers() & flag]
                remote_mac = self.remote_system == "macOS"
                if remote_mac != platform_io.IS_MAC and key in {"C", "V", "X"}:
                    source, target = ("meta", "control") if platform_io.IS_MAC else ("control", "meta")
                    if source in modifiers and target not in modifiers:
                        modifiers[modifiers.index(source)] = target
                self.enqueue(dict(kind="host_key", key=key, modifiers=modifiers))
            return
        if self.composition or event.modifiers() & (Qt.KeyboardModifier.ControlModifier |
                                                    Qt.KeyboardModifier.MetaModifier):
            return
        if key and key in platform_io.SPECIAL_KEYS:
            self.enqueue(dict(kind="key", key=key, background=True))
        else:
            self.send_text(event.text())

    def focusNextPrevChild(self, next_child):
        # This standalone viewer forwards Tab to the remote application.
        return False

    def closeEvent(self, event):
        self.closed = True
        if self.size_timer.isActive():
            self.resize_timer.stop()
            self.correct_resize()
            self.size_timer.stop()
            self.save_size()
        self.timer.stop()
        self.pending.clear()
        if self.stream:
            self.stream.close()
        self.reader.shutdown(wait=False, cancel_futures=True)
        self.writer.shutdown(wait=False, cancel_futures=True)
        super().closeEvent(event)


class Main(QMainWindow):
    def __init__(self):
        super().__init__()
        self.share = None
        self.views = {}
        self.peer = None
        self.system = None
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.connect_task = None
        self.pin_dialog = None
        self.saved_path = state_directory() / "connections.json"
        self.saved = read_state(self.saved_path)
        self.approval = None
        self.permission_dialog = None
        self.tray = None
        self.quitting = False
        self.setWindowTitle("WindowLink")
        self.resize(1110, 720)
        self.setMinimumSize(720, 510)
        self.settings = QSettings("WindowLink", "WindowLink")
        self.clipboard_sync = ClipboardSync(self, self.settings.value("clipboard_devices", [], type=list))
        controls = QWidget()
        controls.setObjectName("dashboard")
        controls.setStyleSheet(dashboard.STYLE)
        self.setCentralWidget(controls)
        shell = QVBoxLayout(controls)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)

        toolbar = QFrame()
        toolbar.setObjectName("toolbar")
        top = QHBoxLayout(toolbar)
        top.setContentsMargins(18, 9, 18, 9)
        top.setSpacing(10)
        mark = QLabel()
        mark.setPixmap(QApplication.windowIcon().pixmap(30, 30))
        top.addWidget(mark)
        top.addWidget(dashboard.label("WindowLink", "brand"))
        top.addStretch(1)
        self.search = QLineEdit()
        self.search.setObjectName("windowSearch")
        self.search.setPlaceholderText("搜索远端窗口或应用")
        self.search.setAccessibleName("搜索远端窗口")
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(340)
        self.search.textEdited.connect(self.search_remote)
        self.search.textChanged.connect(self.filter_remote)
        self.search.returnPressed.connect(self.open_first_visible)
        top.addWidget(self.search, 2)
        self.button(top, "连接设备", self.focus_address).setObjectName("primary")
        shell.addWidget(toolbar)

        body = QHBoxLayout()
        body.setSpacing(0)
        shell.addLayout(body, 1)
        rail = QFrame()
        rail.setFixedWidth(91)
        rail.setObjectName("rail")
        nav = QVBoxLayout(rail)
        nav.setContentsMargins(7, 13, 7, 12)
        nav.setSpacing(5)
        self.tabs = QStackedWidget()
        self.nav_group = QButtonGroup(self)
        for index, name in enumerate(dashboard.NAV_ITEMS):
            button = QToolButton()
            button.setText(name)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            button.setIcon(dashboard.nav_icon(index))
            button.setCheckable(True)
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            button.setFixedSize(75, 56)
            button.setIconSize(QSize(21, 21))
            self.nav_group.addButton(button, index)
            nav.addWidget(button)
        self.nav_group.idClicked.connect(self.tabs.setCurrentIndex)
        self.tabs.currentChanged.connect(lambda i: self.nav_group.button(i).setChecked(True))
        self.tabs.currentChanged.connect(self.settings_page_changed)
        nav.addStretch()
        body.addWidget(rail)
        content = QVBoxLayout()
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(0)
        content.addWidget(self.tabs, 1)
        body.addLayout(content, 1)

        footer = QFrame()
        footer.setObjectName("footer")
        footer_box = QHBoxLayout(footer)
        footer_box.setContentsMargins(19, 8, 19, 8)
        self.status = dashboard.label("首次连接时，输入对方设备显示的四位配对码。", "status", True)
        footer_box.addWidget(self.status)
        content.addWidget(footer)

        self.build_overview()
        device_page, device = dashboard.page("对方设备")
        self.tabs.addWidget(device_page)
        address_row = QHBoxLayout()
        self.address = QLineEdit()
        address_label = dashboard.label("设备地址")
        address_label.setBuddy(self.address)
        self.address.setPlaceholderText("IP 地址或主机名")
        self.address.returnPressed.connect(self.connect_peer)
        address_row.addWidget(address_label)
        address_row.addWidget(self.address, 1)
        self.connect_button = self.button(address_row, "连接 / 刷新窗口", self.connect_peer)
        self.connect_button.setObjectName("primary")
        device.addLayout(address_row)
        device.addSpacing(9)
        device.addWidget(dashboard.label("远端窗口", "sectionTitle"))
        self.remote_box = dashboard.WindowList("连接设备后，这里会列出可打开的窗口。")
        self.remote = self.remote_box.list
        self.remote.itemDoubleClicked.connect(self.open_window)
        device.addWidget(self.remote_box, 1)
        actions = QHBoxLayout()
        actions.addStretch()
        self.open_button = self.button(actions, "打开所选窗口", lambda: self.open_window(self.remote.currentItem()))
        self.open_button.setEnabled(False)
        self.remote.currentItemChanged.connect(self.update_open_button)
        device.addLayout(actions)

        share_page, share = dashboard.page("本机共享")
        self.tabs.addWidget(share_page)
        self.local_box = dashboard.WindowList("当前没有可共享的窗口。")
        self.local = self.local_box.list
        share.addWidget(self.local_box, 1)
        row = QHBoxLayout()
        self.refresh = self.button(row, "刷新本机窗口", self.refresh_local)
        row.addStretch()
        share.addLayout(row)

        diag_page, diagnostics = dashboard.page("串流诊断")
        self.tabs.addWidget(diag_page)
        diagnostics.addWidget(dashboard.label(f"目标 {TARGET_FPS} FPS  ·  JPEG / 无损帧差分", "sectionTitle"))
        self.diagnostics = dashboard.StreamsTable()
        diagnostics.addWidget(self.diagnostics, 1)
        self.diag_note = dashboard.label("打开一个远端窗口即可查看串流数据。", "caption", True)
        diagnostics.addWidget(self.diag_note)
        self.build_settings()

        self.dock_menu = None
        if platform_io.IS_MAC:
            self.dock_menu = QMenu(self)
            self.dock_menu.setAsDockMenu()
            self.dock_menu.aboutToShow.connect(self.refresh_dock_menu)
        shortcut = QShortcut(QKeySequence("Ctrl+Shift+O"), self)
        shortcut.activated.connect(self.focus_remote)
        search_key = QShortcut(QKeySequence("Ctrl+K"), self)
        search_key.activated.connect(self.focus_remote)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh_status)
        self.timer.start(100)
        if platform_io.IS_MAC:
            self.permissions = mac_permissions.PermissionState(self)
            self.permissions.changed.connect(self.refresh_local)
            self.capture_timer = QTimer(self)
            self.capture_timer.timeout.connect(platform_io.mac_capture.capture_session.reap)
            self.capture_timer.start(2000)
        try:
            self.share = Share(platform_io, 47680, clipboard_store=self.clipboard_sync.store)
        except OSError as error:
            self.status.setText(f"无法接收连接 · {error}")
        self.refresh_local()
        recent = self.settings.value("clipboard_peer", next(reversed(self.saved), ""), type=str)
        self.address.setText(recent)
        self.clipboard_sync.set_peer(self.saved_clipboard_peer())
        self.update_overview()

    def install_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(QApplication.windowIcon(), self)
        self.tray.setToolTip("WindowLink")
        menu = QMenu(self)
        menu.addAction("打开 WindowLink", lambda: self.reveal(self))
        self.tray_views = menu.addMenu("远端窗口")
        self.tray_views.aboutToShow.connect(lambda: self.refresh_view_menu(self.tray_views))
        menu.addAction("设置", self.open_settings)
        menu.addSeparator()
        menu.addAction("退出 WindowLink", self.quit_application)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self.tray_activated)
        self.tray.show()
        QApplication.instance().setQuitOnLastWindowClosed(False)
        self.update_activation_policy()

    def tray_activated(self, reason):
        if not platform_io.IS_MAC and reason in (QSystemTrayIcon.ActivationReason.Trigger,
                                                 QSystemTrayIcon.ActivationReason.DoubleClick):
            self.reveal(self)

    def build_settings(self):
        page, layout = dashboard.page("设置")
        general, general_box = dashboard.tile("常规")
        self.launch_at_login = QCheckBox("开机自启动")
        general_box.addWidget(self.launch_at_login)
        general_box.addWidget(dashboard.label("登录系统后在托盘启动。", "caption", True))
        try:
            self.launch_at_login.setChecked(startup.registered())
        except (OSError, ValueError) as error:
            self.status.setText(f"无法读取启动项 · {error}")
        self.launch_at_login.toggled.connect(self.update_startup)
        layout.addWidget(general)

        stream, stream_box = dashboard.tile("串流与输入")
        self.background_control = QCheckBox("后台控制")
        self.background_control.setChecked(not self.settings.value("host_ime", True, type=bool))
        self.background_control.toggled.connect(self.update_background_control)
        stream_box.addWidget(self.background_control)
        switch = "⌘⌥Space" if platform_io.IS_MAC else "Ctrl+Alt+Space"
        stream_box.addWidget(dashboard.label(f"开启后使用本机输入法。前台控制时可按 {switch} 切换被控端输入源。",
                                             "caption", True))
        self.hardware_encoding = QCheckBox("自动选编码")
        self.hardware_encoding.setChecked(self.settings.value("hardware_encoding", True, type=bool))
        self.hardware_encoding.toggled.connect(self.update_hardware_encoding)
        stream_box.addWidget(self.hardware_encoding)
        stream_box.addWidget(dashboard.label("关闭后使用 RGB 4:4:4，保留彩色小字细节。", "caption", True))
        layout.addWidget(stream)

        sharing, sharing_box = dashboard.tile("共享与权限")
        clipboard_row = QHBoxLayout()
        self.clipboard_device = QComboBox()
        self.clipboard_device.setAccessibleName("剪贴板设备")
        self.clipboard_device.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.clipboard_device.setMinimumContentsLength(15)
        clipboard_row.addWidget(self.clipboard_device, 1)
        self.clipboard_checkbox = QCheckBox("共享剪贴板")
        self.clipboard_checkbox.setEnabled(False)
        self.clipboard_checkbox.toggled.connect(self.set_clipboard_shared)
        self.clipboard_device.currentIndexChanged.connect(self.update_clipboard_checkbox)
        clipboard_row.addWidget(self.clipboard_checkbox)
        sharing_box.addLayout(clipboard_row)
        sharing_box.addWidget(dashboard.label("双方都为这次连接开启共享后，会同步新复制的文字和图片。", "caption", True))
        buttons = QHBoxLayout()
        if platform_io.IS_MAC:
            self.permission_hint = dashboard.label("", "caption", True)
            sharing_box.addWidget(self.permission_hint)
            self.button(buttons, "检查系统权限", self.check_permissions)
        self.button(buttons, "撤销所有入站配对", self.revoke_sharing).setObjectName("revoke")
        buttons.addStretch()
        sharing_box.addLayout(buttons)
        layout.addWidget(sharing)
        layout.addStretch()
        self.tabs.addWidget(page)

    def open_settings(self):
        self.tabs.setCurrentIndex(dashboard.SETTINGS)
        self.reveal(self)

    def settings_page_changed(self, index):
        if index == dashboard.SETTINGS:
            self.refresh_clipboard_devices()

    def saved_clipboard_peer(self):
        address = self.settings.value("clipboard_peer", "", type=str)
        if address in self.saved:
            try:
                peer = Peer(address)
                peer.use_credentials(self.saved[address])
                return peer
            except (KeyError, ValueError):
                pass
        return None

    def refresh_clipboard_devices(self):
        devices = []
        for address, saved in self.saved.items():
            token = saved.get("token")
            if token:
                devices.append((f"本机连接 · {address}", clipboard.device_key("out", token)))
        if self.share:
            for token, grant in self.share.trusted_devices():
                suffix = grant.get("address") or clipboard.device_key("in", token)[-6:]
                devices.append((f"对方连接 · {grant['name']} ({suffix})", clipboard.device_key("in", token)))
        current = self.clipboard_device.currentData()
        self.clipboard_device.blockSignals(True)
        self.clipboard_device.clear()
        for label, key in devices:
            self.clipboard_device.addItem(label, key)
        index = self.clipboard_device.findData(current, Qt.ItemDataRole.UserRole) if current else -1
        if index >= 0:
            self.clipboard_device.setCurrentIndex(index)
        if not devices:
            self.clipboard_device.addItem("暂无已配对设备")
        self.clipboard_device.setEnabled(bool(devices))
        self.clipboard_device.blockSignals(False)
        self.update_clipboard_checkbox()

    def update_clipboard_checkbox(self):
        key = self.clipboard_device.currentData()
        self.clipboard_checkbox.blockSignals(True)
        self.clipboard_checkbox.setEnabled(key is not None)
        self.clipboard_checkbox.setChecked(key in self.clipboard_sync.allowed)
        self.clipboard_checkbox.blockSignals(False)

    def update_startup(self, enabled):
        try:
            startup.set_registered(enabled)
        except (OSError, ValueError) as error:
            self.launch_at_login.blockSignals(True)
            self.launch_at_login.setChecked(not enabled)
            self.launch_at_login.blockSignals(False)
            self.status.setText(f"无法更新启动项 · {error}")
        else:
            self.status.setText("已开启开机自启动。" if enabled else "已关闭开机自启动。")

    def set_clipboard_shared(self, enabled):
        key = self.clipboard_device.currentData()
        if key is None:
            return
        allowed = set(self.clipboard_sync.allowed)
        if enabled:
            allowed.add(key)
        else:
            allowed.discard(key)
        self.save_clipboard_permissions(allowed)

    def save_clipboard_permissions(self, allowed):
        self.settings.setValue("clipboard_devices", sorted(allowed))
        self.clipboard_sync.set_permissions(allowed, self.peer or self.saved_clipboard_peer())

    def update_activation_policy(self):
        if not platform_io.IS_MAC or not self.tray or self.quitting:
            return
        visible = self.isVisible() or any(view.isVisible() for view in self.views.values())
        visible = visible or any(dialog and dialog.isVisible() for dialog in (
            self.permission_dialog, self.pin_dialog, self.approval[0] if self.approval else None))
        policy = NSApplicationActivationPolicyRegular if visible else NSApplicationActivationPolicyAccessory
        NSApplication.sharedApplication().setActivationPolicy_(policy)

    def quit_application(self):
        self.shutdown()
        QApplication.instance().quit()

    def shutdown(self):
        if self.quitting:
            return
        self.quitting = True
        self.close()

    def build_overview(self):
        page, layout = dashboard.overview()
        self.tabs.addWidget(page)
        first = QHBoxLayout()
        first.setSpacing(13)
        host, host_box = dashboard.tile("本机共享", highlight=True)
        self.host_state = dashboard.label("", "metric")
        self.host_detail = dashboard.label("", "caption", True)
        host_box.addWidget(self.host_state)
        host_box.addWidget(self.host_detail)
        host_box.addStretch()
        row = QHBoxLayout()
        self.button(row, "管理共享", lambda: self.tabs.setCurrentIndex(dashboard.LOCAL))
        row.addStretch()
        host_box.addLayout(row)
        first.addWidget(host, 5)

        peers, peer_box = dashboard.tile("已配对设备")
        self.peer_count = dashboard.label("", "metric")
        peer_box.addWidget(self.peer_count)
        peer_box.addWidget(dashboard.label("本机保存的远端设备", "caption", True))
        peer_box.addStretch()
        first.addWidget(peers, 3)

        streams, stream_box = dashboard.tile("远端串流")
        self.stream_count = dashboard.label("", "metric")
        stream_box.addWidget(self.stream_count)
        stream_box.addWidget(dashboard.label(f"活动目标 {TARGET_FPS} FPS", "caption"))
        stream_box.addStretch()
        first.addWidget(streams, 3)
        layout.addLayout(first)

        actions = QFrame()
        actions.setObjectName("quickActions")
        row = QHBoxLayout(actions)
        row.setContentsMargins(14, 8, 9, 8)
        row.addWidget(dashboard.label("快捷操作", "sectionTitle"))
        self.button(row, "连接设备", self.focus_address)
        self.button(row, "搜索窗口", self.focus_remote)
        self.button(row, "查看串流", lambda: self.tabs.setCurrentIndex(dashboard.STREAMS))
        row.addStretch(1)
        layout.addWidget(actions)

        row = QHBoxLayout()
        row.setSpacing(13)
        remote, remote_box = dashboard.tile("对方设备")
        self.peer_state = dashboard.label("", "metric")
        self.peer_detail = dashboard.label("", "caption", True)
        remote_box.addWidget(self.peer_state)
        remote_box.addWidget(self.peer_detail)
        remote_box.addStretch()
        action = QHBoxLayout()
        self.button(action, "查看远端窗口", lambda: self.tabs.setCurrentIndex(dashboard.REMOTE))
        action.addStretch()
        remote_box.addLayout(action)
        row.addWidget(remote, 5)
        local, local_box = dashboard.tile("本机系统")
        local_box.addWidget(dashboard.label(platform_io.SYSTEM, "metric"))
        self.local_detail = dashboard.label("", "caption", True)
        local_box.addWidget(self.local_detail)
        local_box.addStretch()
        row.addWidget(local, 4)
        layout.addLayout(row)
        layout.addStretch()

    def update_overview(self):
        values = (
            (self.host_state, "正在监听" if self.share else "共享未启动"),
            (self.host_detail, f"{self.local.count()} 个本机窗口 · TCP 47680" if self.share else "请查看底部状态"),
            (self.peer_count, str(len(self.saved))),
            (self.stream_count, str(len(self.views))),
            (self.peer_state, self.system if self.peer else "未连接"),
            (self.peer_detail, f"{self.peer.address} · {self.remote.count()} 个窗口" if self.peer
             else "输入局域网地址并连接"),
            (self.local_detail, self.permission_hint.text() if platform_io.IS_MAC
             and not self.permission_hint.isHidden() else "局域网窗口共享"),
        )
        for label, value in values:
            if label.text() != value:
                label.setText(value)

    def update_background_control(self, enabled):
        self.settings.setValue("host_ime", not enabled)
        for view in self.views.values():
            view.set_host_ime(not enabled)

    def update_hardware_encoding(self, enabled):
        self.settings.setValue("hardware_encoding", enabled)
        for view in self.views.values():
            view.set_hardware(enabled)

    def focus_address(self):
        self.tabs.setCurrentIndex(dashboard.REMOTE)
        self.address.setFocus()
        self.address.selectAll()

    def focus_remote(self):
        self.tabs.setCurrentIndex(dashboard.REMOTE)
        self.search.setFocus()
        self.search.selectAll()

    def search_remote(self, text):
        if text:
            self.tabs.setCurrentIndex(dashboard.REMOTE)

    def filter_remote(self, text):
        query = text.strip().casefold()
        visible = 0
        for row in range(self.remote.count()):
            item = self.remote.item(row)
            entry = item.data(ROLE)
            item.setHidden(query not in f'{entry["app"]} {entry["title"]}'.casefold())
            visible += not item.isHidden()
        empty = "没有匹配的窗口。" if query else "对方当前没有可共享的窗口。"
        self.remote_box.show_rows(visible, empty if self.peer else "连接设备后，这里会列出可打开的窗口。")
        self.update_open_button()

    def update_open_button(self):
        item = self.remote.currentItem()
        self.open_button.setEnabled(item is not None and not item.isHidden())

    def open_first_visible(self):
        for row in range(self.remote.count()):
            item = self.remote.item(row)
            if not item.isHidden():
                self.open_window(item)
                return

    def refresh_dock_menu(self):
        self.refresh_view_menu(self.dock_menu)

    def refresh_view_menu(self, menu):
        menu.clear()
        for view in self.views.values():
            item = menu.addAction(view.windowIcon(), view.windowTitle())
            item.triggered.connect(lambda checked=False, target=view: self.reveal(target))
        if not self.views:
            menu.addAction("没有打开的远端窗口").setEnabled(False)

    def refresh_status(self):
        self.finish_connect()
        if self.share:
            if self.approval:
                dialog, key = self.approval
                if self.share.pairing_status(key) != "pending":
                    dialog.close()
            else:
                for request in self.share.pending():
                    self.display_pairing(*request)
        if self.tabs.currentIndex() == dashboard.OVERVIEW:
            self.update_overview()
        if self.tabs.currentIndex() == dashboard.STREAMS:
            self.diagnostics.show_streams(self.views.values())
            notes = [view.group_error for view in self.views.values() if view.group_error]
            if not self.views:
                notes.append("打开一个远端窗口即可查看串流数据。")
            self.diag_note.setText("\n".join(notes))
            self.diag_note.setVisible(bool(notes))

    @staticmethod
    def button(row, label, action):
        button = QPushButton(label)
        button.clicked.connect(action)
        row.addWidget(button)
        return button

    def refresh_local(self):
        try:
            if platform_io.IS_MAC:
                missing = [mac_permissions.PERMISSIONS[key][0] for key, allowed
                           in self.permissions.current.items() if not allowed]
                self.permission_hint.setText("待授权 · " + "、".join(missing))
                self.permission_hint.setVisible(bool(missing))
            self.local.clear()
            windows = platform_io.windows()
            for window in windows:
                if not platform_io.IS_MAC:
                    executable = platform_io.icon_path(window)
                    if executable:
                        window["icon_path"] = executable
                        window["app"] = Path(executable).stem
                        if window.get("untitled"):
                            window["title"] = window["app"]
            if self.share:
                self.load_icons(windows)
                self.share.metadata = {(window["id"], window["owner"]): window for window in windows}
            for window in windows:
                item = QListWidgetItem(source_icon(platform_io.SYSTEM, window.get("icon", "")), window["title"])
                item.setData(ROLE, window)
                self.local.addItem(item)
            self.local_box.show_rows(bool(windows))
        except Exception as error:
            self.status.setText(str(error))

    def check_permissions(self, checked=False, *, automatic=False):
        if self.permission_dialog is not None:
            self.reveal(self.permission_dialog)
            return
        self.permissions.refresh()
        if automatic and (all(self.permissions.current.values()) or
                          self.settings.value("permissions/guide_dismissed", False, type=bool)):
            return
        dialog = mac_permissions.PermissionDialog(self, self.settings, self.permissions)
        self.permission_dialog = dialog

        def finished(_):
            self.permission_dialog = None
            dialog.deleteLater()
            self.refresh_local()
            QTimer.singleShot(0, self.update_activation_policy)

        dialog.finished.connect(finished)
        dialog.present()
        self.update_activation_policy()

    def revoke_sharing(self):
        if self.share:
            try:
                self.share.revoke()
                self.save_clipboard_permissions(
                    {key for key in self.clipboard_sync.allowed if not key.startswith("in-")})
                self.refresh_clipboard_devices()
            except OSError as error:
                self.status.setText(f"撤销失败 · {error}")
                return
        if self.approval:
            self.approval[0].close()
        self.status.setText("已撤销所有入站配对。")

    def display_pairing(self, key, name, address, pin, expires):
        dialog = QDialog(self)
        self.approval = dialog, key
        dialog.setWindowTitle("首次设备配对")
        layout = QVBoxLayout(dialog)
        description = QLabel(f"{name}（{address}）请求配对。配对后可查看和操作本机窗口。剪贴板共享可在设置中为该连接单独开启。")
        description.setTextFormat(Qt.TextFormat.PlainText)
        description.setWordWrap(True)
        layout.addWidget(description)
        code = QLabel(pin)
        font = code.font()
        font.setPointSize(28)
        code.setFont(font)
        code.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(code)
        layout.addWidget(QLabel("请在发起连接的设备输入此码，有效期 2 分钟。"))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消配对")
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        def finish(_):
            self.approval = None
            if self.share:
                self.share.cancel_pair(key)
            if self.tabs.currentIndex() == dashboard.SETTINGS:
                self.refresh_clipboard_devices()
            dialog.deleteLater()
            QTimer.singleShot(0, self.update_activation_policy)

        dialog.finished.connect(finish)
        dialog.open()
        self.update_activation_policy()
        dialog.raise_()
        dialog.activateWindow()
        QApplication.alert(dialog, 5000)

    def enter_pin(self, peer, hint="请输入对方 WindowLink 显示的 4 位配对码。"):
        dialog = QInputDialog(self)
        self.pin_dialog = dialog
        dialog.setWindowTitle("输入配对码")
        dialog.setLabelText(hint)
        dialog.setOkButtonText("配对")
        dialog.setCancelButtonText("取消")
        field = dialog.findChild(QLineEdit)
        if field:
            field.setMaxLength(4)
            field.setInputMethodHints(Qt.InputMethodHint.ImhDigitsOnly)

        def finish(result):
            self.pin_dialog = None
            if result == QDialog.DialogCode.Accepted:
                pin = dialog.textValue()
                if len(pin) == 4 and pin.isascii() and pin.isdecimal():
                    self.connect_task = (peer, "pin", self.pool.submit(peer.submit_pin, pin))
                else:
                    QTimer.singleShot(0, lambda: self.enter_pin(peer, "请输入 4 位数字。"))
            else:
                self.connect_button.setEnabled(True)
                self.status.setText("已取消配对。")
            dialog.deleteLater()

        dialog.finished.connect(finish)
        dialog.open()

    @staticmethod
    def load_icons(allowed):
        provider = QFileIconProvider()
        for window in allowed:
            path = window.get("icon_path") or platform_io.icon_path(window)
            if path:
                pixmap = provider.icon(QFileInfo(path)).pixmap(64, 64)
                data = QByteArray()
                buffer = QBuffer(data)
                if buffer.open(QIODevice.OpenModeFlag.WriteOnly) and pixmap.save(buffer, "PNG"):
                    window["icon"] = base64.b64encode(bytes(data)).decode("ascii")

    def connect_peer(self):
        if self.connect_task or self.pin_dialog:
            return
        try:
            peer = Peer(self.address.text())
        except ValueError as error:
            self.status.setText(str(error))
            return
        self.connect_button.setEnabled(False)
        saved = self.saved.get(peer.address)
        if saved:
            peer.use_credentials(saved)
            self.connect_task = (peer, "refresh", self.pool.submit(peer.request, "/windows"))
        else:
            self.request_pairing(peer)

    def request_pairing(self, peer):
        self.status.setText("正在发送配对请求…")
        name = "".join(char for char in socket.gethostname() if char.isprintable())[:80] or "WindowLink"
        self.connect_task = (peer, "start", self.pool.submit(peer.begin_pair, name))

    def finish_connect(self):
        if not self.connect_task or not self.connect_task[2].done():
            return
        peer, action, task = self.connect_task
        self.connect_task = None
        try:
            result = task.result()
            if action == "start":
                self.status.setText("请输入对方设备显示的配对码。")
                self.enter_pin(peer)
                return
            if action == "pin":
                status = result["status"]
                if status == "incorrect":
                    self.enter_pin(peer, f'配对码错误，还可尝试 {result["attempts"]} 次。')
                    return
                if status != "paired":
                    raise ValueError("配对已取消、过期或尝试次数过多")
                credentials = {**self.saved, peer.address: peer.credentials()}
                write_state(self.saved_path, credentials)
                self.saved = credentials
                self.connect_task = (peer, "list", self.pool.submit(peer.request, "/windows"))
                return
            self.peer, self.system = peer, result["system"]
            self.settings.setValue("clipboard_peer", peer.address)
            self.clipboard_sync.set_peer(peer)
            if self.tabs.currentIndex() == dashboard.SETTINGS:
                self.refresh_clipboard_devices()
            self.remote.clear()
            for window in result["windows"]:
                item = QListWidgetItem(source_icon(self.system, window.get("icon", "")), window["title"])
                item.setData(ROLE, window)
                self.remote.addItem(item)
            self.filter_remote(self.search.text())
            self.status.setText(f'已连接 · {self.system} · {self.remote.count()} 个共享窗口')
        except Exception as error:
            if action == "refresh" and isinstance(error, (PeerError, ValueError)):
                if isinstance(error, PeerError) and error.status != 401:
                    self.status.setText(f"连接失败 · {error}")
                    self.connect_button.setEnabled(True)
                    return
                self.peer = None
                self.clipboard_sync.set_peer(None)
                self.remote.clear()
                self.filter_remote(self.search.text())
                self.request_pairing(Peer(peer.address))
                return
            self.status.setText(f"连接失败 · {error}")
        self.connect_button.setEnabled(True)

    def open_window(self, item):
        if not item or item.isHidden():
            return
        entry = item.data(ROLE)
        identity = (self.peer.host, self.peer.port, self.peer.token, entry["id"])
        if identity not in self.views:
            host_ime = not self.background_control.isChecked()
            hardware = self.hardware_encoding.isChecked()

            def forget_view(failed=0):
                self.views.pop(identity, None)
                if failed:
                    self.status.setText("远端窗口进程意外退出，请重新打开窗口。")
                QTimer.singleShot(0, self.update_activation_policy)

            launcher = startup.launcher()
            view = None
            icon_error = ""
            if not platform_io.IS_MAC and launcher.is_file():
                try:
                    view = RemoteView(launcher, self.peer, entry, self.system, item.icon(),
                                      host_ime, hardware, self)
                    view.finished.connect(forget_view)
                except (OSError, ValueError) as error:
                    icon_error = f"MyDockFinder 图标不可用 · {error}"
            if view is None:
                view = View(self.peer, entry, self.system, host_ime, self.settings, hardware)
                if icon_error:
                    view.group_error = icon_error
                view.destroyed.connect(lambda: forget_view())
            self.views[identity] = view
        self.reveal(self.views[identity])

    def reveal(self, view):
        if platform_io.IS_MAC and self.tray:
            NSApplication.sharedApplication().setActivationPolicy_(NSApplicationActivationPolicyRegular)
        elif not platform_io.IS_MAC and isinstance(view, RemoteView):
            view.reveal()
            return
        if view.isMinimized():
            view.showNormal()
        view.show()
        view.raise_()
        view.activateWindow()

    def closeEvent(self, event):
        if self.tray is not None and not self.quitting:
            event.ignore()
            self.hide()
            self.update_activation_policy()
            return
        self.quitting = True
        if self.tray:
            self.tray.hide()
        self.timer.stop()
        self.clipboard_sync.close()
        if self.permission_dialog:
            self.permission_dialog.reject()
        if self.approval:
            self.approval[0].reject()
        if self.pin_dialog:
            self.pin_dialog.reject()
        for view in list(self.views.values()):
            view.close()
        if self.share:
            self.share.stop()
        if platform_io.IS_MAC:
            self.permissions.stop()
            self.capture_timer.stop()
            platform_io.mac_capture.capture_session.close()
        self.pool.shutdown(wait=False, cancel_futures=True)
        super().closeEvent(event)


def main():
    from PySide6.QtWidgets import QMessageBox
    from .desktop_instance import DesktopInstance

    show_panel = "--show" in sys.argv[1:]
    if not platform_io.IS_MAC:
        platform_io.set_application_identity(startup.BUNDLE_ID)
        if "--viewer" in sys.argv[1:]:
            return run_viewer(View)
    app = QApplication(sys.argv)
    app.setApplicationName("WindowLink")
    app.setWindowIcon(QIcon(str(Path(__file__).with_name("assets") / "windowlink.png")))
    try:
        instance = DesktopInstance(state_directory())
        if not instance.start():
            return 0
    except OSError as error:
        QMessageBox.warning(None, "WindowLink", str(error))
        return 1
    try:
        main_window = Main()
        main_window.install_tray()
        if main_window.tray is None or show_panel:
            main_window.reveal(main_window)
        app.aboutToQuit.connect(main_window.shutdown)
        instance.watch(lambda: main_window.reveal(main_window.permission_dialog or main_window))
        if platform_io.IS_MAC:
            QTimer.singleShot(0, lambda: main_window.check_permissions(automatic=True))
        return app.exec()
    finally:
        instance.close()


if __name__ == "__main__":
    sys.exit(main())
