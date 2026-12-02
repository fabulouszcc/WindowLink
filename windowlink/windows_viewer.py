"""Run a remote window under an executable with its own Windows shell icon."""
import ctypes
import hashlib
import io
import json
import os
import re
import shutil
import struct
import sys
import threading

import win32api
import win32con
from PIL import Image
from PySide6.QtCore import QObject, QProcess, QSettings, QTimer, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from .install_desktop import windows_staging_file
from .lan import Peer
from .platform_io import VIEWER_PROCESSES


def encode_message(value):
    return json.dumps(value, separators=(",", ":")).encode("ascii") + b"\n"


def set_executable_icon(path, icon):
    image = icon.pixmap(64, 64).toImage().convertToFormat(QImage.Format.Format_RGBA8888)
    pixels = Image.frombytes("RGBA", (image.width(), image.height()), bytes(image.constBits()))
    buffer = io.BytesIO()
    pixels.save(buffer, format="ICO")
    contents = buffer.getvalue()
    group = bytearray(contents[:6])
    count = struct.unpack_from("<H", contents, 4)[0]
    module = win32api.LoadLibraryEx(str(path), 0, 2)  # LOAD_LIBRARY_AS_DATAFILE
    try:
        group_name, = win32api.EnumResourceNames(module, win32con.RT_GROUP_ICON)
        language, = win32api.EnumResourceLanguages(module, win32con.RT_GROUP_ICON, group_name)
    finally:
        win32api.FreeLibrary(module)

    update = win32api.BeginUpdateResource(str(path), False)
    discard = True
    try:
        for index in range(count):
            start = 6 + 16 * index
            length, offset = struct.unpack_from("<II", contents, start + 8)
            resource = 100 + index
            win32api.UpdateResource(update, win32con.RT_ICON, resource,
                                    contents[offset:offset + length], language)
            group.extend(contents[start:start + 12] + struct.pack("<H", resource))
        win32api.UpdateResource(update, win32con.RT_GROUP_ICON, group_name, bytes(group), language)
        discard = False
    finally:
        win32api.EndUpdateResource(update, discard)


def viewer_executable(launcher, peer, entry, system, icon):
    group = encode_message([peer.host, peer.port, peer.fingerprint, entry["app"], system])
    folder = launcher.parent / "WindowLinkViews" / hashlib.sha256(group).hexdigest()[:24]
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", entry["app"]).strip(" .")[:50] or "WindowLink"
    variant = hashlib.sha256(launcher.read_bytes() + entry.get("icon", "").encode()).hexdigest()[:12]
    path = folder / f"{name} · {system} · {variant}.exe"
    if not path.is_file():
        folder.mkdir(parents=True, exist_ok=True)
        with windows_staging_file(path) as staged:
            shutil.copyfile(launcher, staged)
            set_executable_icon(staged, icon)
            staged.replace(path)
        for previous in folder.glob("*.exe"):
            if previous != path:
                try:
                    previous.unlink()
                except OSError:
                    pass  # A window may still be using the preceding icon.
    return path


def reveal_window(view):
    if view.isMinimized():
        view.showNormal()
    view.show()
    view.raise_()
    view.activateWindow()


class RemoteView(QObject):
    finished = Signal(int)

    def __init__(self, launcher, peer, entry, system, icon, host_ime, hardware, parent):
        super().__init__(parent)
        try:
            executable = viewer_executable(launcher, peer, entry, system, icon)
        except win32api.error as error:
            raise OSError(str(error)) from error
        self.icon = icon
        self.title = f'{entry["title"]} · {system}'
        self.frame_codec = "—"
        self.last_frame_ms = None
        self.frame_timing = None
        self.stream_available = True
        self.group_error = ""
        self.fps = 0
        self.mbps = 0
        self.output = bytearray()
        self.closing = False
        self.pid = 0
        self.process = QProcess(self)
        self.process.setStandardErrorFile(QProcess.nullDevice())
        self.process.readyReadStandardOutput.connect(self.read_status)
        self.process.finished.connect(self.process_finished)
        self.process.start(str(executable), ["--viewer"])
        if not self.process.waitForStarted(500):
            error = self.process.errorString()
            self.deleteLater()
            raise OSError(error)
        self.pid = self.process.processId()
        if self.pid:
            VIEWER_PROCESSES.add(self.pid)
        self.allow_activation()
        self.send(["open", peer.address, peer.credentials(), entry, system, host_ime, hardware])

    def read_status(self):
        self.output.extend(bytes(self.process.readAllStandardOutput()))
        while (end := self.output.find(b"\n")) >= 0:
            line = bytes(self.output[:end])
            del self.output[:end + 1]
            try:
                (self.frame_codec, self.last_frame_ms, self.stream_available,
                 self.group_error, self.fps, self.mbps, self.frame_timing) = json.loads(line)
            except (TypeError, ValueError):
                continue

    def process_finished(self, status, exit_status):
        VIEWER_PROCESSES.discard(self.pid)
        failed = status or exit_status == QProcess.ExitStatus.CrashExit
        self.finished.emit(int(bool(failed) and not self.closing))
        self.deleteLater()

    def send(self, message):
        self.process.write(encode_message(message))

    def allow_activation(self):
        pid = self.process.processId()
        if pid:
            ctypes.windll.user32.AllowSetForegroundWindow(pid)

    def reveal(self):
        self.allow_activation()
        self.send(["reveal"])

    def set_host_ime(self, enabled):
        self.send(["host_ime", enabled])

    def set_hardware(self, enabled):
        self.send(["hardware", enabled])

    def windowTitle(self):
        return self.title

    def windowIcon(self):
        return self.icon

    def frames_per_second(self):
        return self.fps

    def video_mbps(self):
        return self.mbps

    def close(self):
        self.closing = True
        self.send(["close"])
        self.process.closeWriteChannel()
        if not self.process.waitForFinished(350):
            self.process.kill()


def receive_messages():
    buffer = b""
    while chunk := os.read(sys.stdin.fileno(), 8192):
        lines = (buffer + chunk).split(b"\n")
        buffer = lines.pop()
        for line in lines:
            yield json.loads(line)


class ViewerCommands(QObject):
    received = Signal(list)

    def read(self, messages):
        try:
            for message in messages:
                self.received.emit(message)
        finally:
            self.received.emit(["close"])


def run_viewer(view_class):
    messages = receive_messages()
    _, address, credentials, entry, system, host_ime, hardware = next(messages)
    peer = Peer(address)
    peer.use_credentials(credentials)
    app = QApplication([sys.argv[0]])
    app.setApplicationName("WindowLink")
    settings = QSettings("WindowLink", "WindowLink")
    view = view_class(peer, entry, system, host_ime, settings, hardware)
    commands = {
        "close": view.close,
        "reveal": lambda: reveal_window(view),
        "host_ime": view.set_host_ime,
        "hardware": view.set_hardware,
    }
    channel = ViewerCommands()
    channel.received.connect(lambda message: commands[message[0]](*message[1:]))
    threading.Thread(target=channel.read, args=(messages,), daemon=True).start()

    def publish():
        status = [view.frame_codec, view.last_frame_ms, view.stream_available, view.group_error,
                  view.frames_per_second(), view.video_mbps(), view.frame_timing]
        try:
            sys.stdout.buffer.write(encode_message(status))
            sys.stdout.buffer.flush()
        except OSError:
            view.close()

    timer = QTimer(view)
    timer.timeout.connect(publish)
    timer.start(250)
    reveal_window(view)
    return app.exec()
