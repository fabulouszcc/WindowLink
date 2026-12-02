"""Synchronize the system clipboard while WindowLink is running."""
import sys
from concurrent.futures import ThreadPoolExecutor
from secrets import token_hex

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QObject, QTimer, Signal
from PySide6.QtGui import QImage

from . import clipboard
from .lan import PeerError

MAC_MARKER = "org.windowlink.remote-clipboard"
if sys.platform == "win32":
    from . import windows_clipboard


class ClipboardSync(QObject):
    exchange_finished = Signal()

    def __init__(self, parent, allowed):
        super().__init__(parent)
        self.store = clipboard.Store()
        self.allowed = set(allowed)
        self.store.set_permissions(self.allowed)
        self.pasteboard = None
        if sys.platform == "darwin":
            from AppKit import NSPasteboard
            self.pasteboard = NSPasteboard.generalPasteboard()
        self.change_count = self.sequence_number()
        self.pending_write = None
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.peer = self.task = None
        self.reset_session()
        self.applying = False
        self.closed = False
        self.exchange_finished.connect(self.finish_exchange)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(220)

    def reset_session(self):
        self.session = token_hex(16)
        self.after = None
        self.sent = 0
        self.retry_ticks = 0

    def set_peer(self, peer):
        if peer and clipboard.device_key("out", peer.token) not in self.allowed:
            peer = None
        if peer is None and self.peer is None:
            return
        if peer and self.peer and (peer.address, peer.token, peer.fingerprint) == (
                self.peer.address, self.peer.token, self.peer.fingerprint):
            return
        self.peer = peer
        self.reset_session()

    def set_permissions(self, allowed, peer):
        self.allowed = set(allowed)
        self.store.set_permissions(self.allowed)
        self.set_peer(peer)
        self.reset_session()
        self.change_count = self.sequence_number()
        self.pending_write = None

    def sequence_number(self):
        if self.pasteboard is not None:
            return self.pasteboard.changeCount()
        return windows_clipboard.change_count()

    def changed(self):
        count = self.sequence_number()
        if count == self.change_count:
            return
        if self.applying or (self.after is None and not self.store.connected()):
            self.change_count = count
            return
        if self.pasteboard is not None:
            self.change_count = count
            self.read_pasteboard()
        else:
            try:
                kind, data = windows_clipboard.read()
            except windows_clipboard.pywintypes.error:
                return  # Another desktop app has the clipboard open. Retry next tick.
            self.change_count = count
            if kind is False:
                return
            self.pending_write = None
            if kind == windows_clipboard.win32con.CF_UNICODETEXT and self.copy_text(data):
                return
            if kind == windows_clipboard.PNG:
                png = data
            elif kind is not None:
                png = windows_clipboard.bitmap_png(data)
            else:
                png = None
            if png and self.copy_image(QImage.fromData(png, "PNG")):
                return
            self.store.copy(None, None)

    def copy_text(self, text):
        data = text.encode("utf-8")
        if not 0 < len(data) <= clipboard.MAX_TEXT_BYTES:
            return False
        self.store.copy(clipboard.TEXT, data)
        self.send()
        return True

    def copy_image(self, image):
        if image.isNull() or image.width() * image.height() > clipboard.MAX_PIXELS:
            return False
        data = QByteArray()
        buffer = QBuffer(data)
        if not buffer.open(QIODevice.OpenModeFlag.WriteOnly) or not image.save(buffer, "PNG"):
            return False
        if data.size() > clipboard.MAX_BYTES:
            return False
        self.store.copy(clipboard.PNG, bytes(data))
        self.send()
        return True

    def read_pasteboard(self):
        kinds = self.pasteboard.types() or ()
        if MAC_MARKER in kinds:
            return
        # Qt only refreshes the Cocoa clipboard when the app activates. Read the
        # pasteboard matching the change count even while the menu bar app is hidden.
        for kind in ("public.png", "public.tiff", "public.jpeg"):
            if kind in kinds:
                data = self.pasteboard.dataForType_(kind)
                if data and len(data) <= clipboard.MAX_BYTES and self.copy_image(QImage.fromData(bytes(data))):
                    return
        if "public.file-url" not in kinds:
            text = self.pasteboard.stringForType_("public.utf8-plain-text")
            if text and self.copy_text(text):
                return
        self.store.copy(None, None)

    def apply_pending(self):
        item = self.store.take() or self.pending_write
        if item is None:
            return
        if self.pasteboard is not None:
            self.write_pasteboard(item)
        else:
            try:
                windows_clipboard.write(int(self.parent().winId()), item)
            except windows_clipboard.pywintypes.error:
                self.pending_write = item
                return
        self.pending_write = None
        self.change_count = self.sequence_number()

    def write_pasteboard(self, item):
        from AppKit import NSPasteboardItem, NSPasteboardTypePNG, NSPasteboardTypeString
        from Foundation import NSData

        entry = NSPasteboardItem.alloc().init()
        if item.kind == clipboard.PNG:
            png = NSData.dataWithBytes_length_(item.data, len(item.data))
            entry.setData_forType_(png, NSPasteboardTypePNG)
        else:
            entry.setString_forType_(item.data.decode("utf-8"), NSPasteboardTypeString)
        entry.setString_forType_("1", MAC_MARKER)
        self.applying = True
        try:
            self.pasteboard.clearContents()
            self.pasteboard.writeObjects_([entry])
            self.change_count = self.pasteboard.changeCount()
        finally:
            self.applying = False

    def tick(self):
        self.changed()
        self.apply_pending()
        if self.retry_ticks:
            self.retry_ticks -= 1
        self.send()

    def finish_exchange(self):
        if self.task is None:
            return
        session, sent, task = self.task
        self.task = None
        if session != self.session:
            return
        try:
            self.after, item, clock = task.result()
        except PeerError as error:
            if error.status in (401, 403, 404, 405, 409):
                self.reset_session()
            self.retry_ticks = 14 if error.status != 409 else 0
        except Exception:
            self.retry_ticks = 6
        else:
            self.sent = sent
            self.changed()
            self.store.receive(item, clock)
            self.apply_pending()

    def send(self):
        if not self.retry_ticks and self.task is None and self.peer is not None:
            revision, item, clock = self.store.snapshot()
            outgoing = item if self.after is not None and revision > self.sent else None
            future = self.pool.submit(self.peer.clipboard_exchange, self.session, self.after, outgoing, clock)
            self.task = self.session, revision, future
            future.add_done_callback(self.notify)

    def notify(self, _):
        if not self.closed:
            self.exchange_finished.emit()

    def close(self):
        self.closed = True
        self.timer.stop()
        self.store.set_permissions(())
        self.pool.shutdown(wait=False, cancel_futures=True)
