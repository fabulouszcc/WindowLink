"""Latest clipboard updates, exchanged only inside authenticated peer sessions."""
import hashlib
import re
import struct
import threading
import time
from dataclasses import dataclass
from secrets import token_hex

TEXT, PNG = "text/plain; charset=utf-8", "image/png"
MAX_BYTES = 24 * 1024 * 1024
MAX_TEXT_BYTES = 1024 * 1024
MAX_PIXELS = 16_777_216
SESSION = "X-WindowLink-Clipboard-Session"
AFTER = "X-WindowLink-Clipboard-After"
STAMP = "X-WindowLink-Clipboard-Stamp"
CLOCK = "X-WindowLink-Clipboard-Clock"
SESSION_TIMEOUT = 12
ZERO = (0, "")


def read_clock(value):
    if not value or not re.fullmatch(r"[0-9]{1,16}", value):
        raise ValueError("剪贴板版本无效")
    return int(value)


def read_session(value):
    if not value or not re.fullmatch(r"[0-9a-f]{32}", value):
        raise ValueError("剪贴板会话无效")
    return value


def device_key(direction, token):
    return direction + "-" + hashlib.sha256(token.encode()).hexdigest()


@dataclass(frozen=True)
class Item:
    stamp: tuple
    kind: str
    data: bytes

    @classmethod
    def parse(cls, header, kind, data):
        if not data:
            return None
        clock, _, origin = (header or "").partition("-")
        if kind == TEXT and len(data) <= MAX_TEXT_BYTES:
            data.decode("utf-8")
        elif kind == PNG and len(data) <= MAX_BYTES and data.startswith(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR"):
            if len(data) < 33:
                raise ValueError("剪贴板 PNG 不完整")
            width, height = struct.unpack_from("!II", data, 16)
            if not width or not height or width * height > MAX_PIXELS:
                raise ValueError("剪贴板图片尺寸过大")
        else:
            raise ValueError("不支持的剪贴板内容")
        return cls((read_clock(clock), read_session(origin)), kind, data)

    def header(self):
        return f"{self.stamp[0]}-{self.stamp[1]}"


class Store:
    def __init__(self):
        self.lock = threading.Lock()
        self.origin = token_hex(16)
        self.clock = self.revision = 0
        self.allowed = set()
        self.local = self.pending = None
        self.latest = ZERO
        self.sessions = {}

    def set_permissions(self, allowed):
        with self.lock:
            self.allowed = set(allowed)
            self.local = self.pending = None
            self.sessions.clear()

    def allows(self, token):
        with self.lock:
            return device_key("in", token) in self.allowed

    def revoke(self):
        with self.lock:
            self.sessions.clear()
            self.pending = None

    def connected(self):
        with self.lock:
            now = time.monotonic()
            return any(expires > now for _, expires, _ in self.sessions.values())

    def copy(self, kind, data):
        with self.lock:
            self.clock += 1
            self.revision += 1
            self.latest = self.clock, self.origin
            self.local = Item(self.latest, kind, data) if data else None
            self.pending = None

    def snapshot(self):
        with self.lock:
            return self.revision, self.local, self.clock

    def receive(self, item, clock):
        with self.lock:
            self.accept(item, clock)

    def accept(self, item, clock):
        self.clock = max(self.clock, clock, item.stamp[0] if item else 0)
        if item and item.stamp > self.latest:
            self.latest, self.pending = item.stamp, item

    def take(self):
        with self.lock:
            item, self.pending = self.pending, None
            return item

    def exchange(self, token, session, after, item, clock):
        with self.lock:
            if device_key("in", token) not in self.allowed:
                return 403, self.revision, self.clock, None
            now = time.monotonic()
            self.sessions = {key: value for key, value in self.sessions.items() if value[1] > now}
            current = self.sessions.get(token)
            if after is not None and (current is None or current[0] != session or after < current[2]):
                return 409, self.revision, self.clock, None
            baseline = self.revision if after is None else current[2]
            self.sessions[token] = session, now + SESSION_TIMEOUT, baseline
            if after is None:
                # The first exchange acknowledges existing clipboard history without sending it.
                self.accept(None, clock)
                return 200, self.revision, self.clock, None
            self.accept(item, clock)
            return 200, self.revision, self.clock, self.local if after < self.revision else None
