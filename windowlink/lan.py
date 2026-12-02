"""TLS transport and remembered device credentials."""
import datetime
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import socket
import ssl
import struct
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from . import IDLE_POLL_HZ, TARGET_FPS, clipboard, video
from .frame_encoding import DELTA_TYPE, MAX_FRAME_BYTES, decode_delta, encode_delta, frame_tag

STREAM_TYPE = "application/x-windowlink-stream-v1"
RECORD = struct.Struct("!IBBI")  # payload bytes, codec, flags, host processing microseconds
FRAME_TIMING = struct.Struct("!III")  # lock wait, capture, encoding, all in microseconds
TIMING_HEADER = "X-WindowLink-Frame-Timing"
HEARTBEAT, JPEG, ERROR = 0, 1, 255
CODECS = (None, None, video.SOFTWARE, video.VIDEOTOOLBOX, video.NVENC, video.NVENC_AVC, video.NVENC_HEVC)


def state_directory():
    if os.name == "nt":
        return Path(os.environ["LOCALAPPDATA"]) / "WindowLink" / "state"
    return Path.home() / "Library" / "Application Support" / "WindowLink"


def read_state(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def write_private(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data)
            stream.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def write_state(path, data):
    write_private(path, json.dumps(data, ensure_ascii=False).encode("utf-8"))


class PeerError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class BoundedHTTPServer(ThreadingHTTPServer):
    request_queue_size = 32

    def __init__(self, address, handler):
        self.request_slots = threading.BoundedSemaphore(48)
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        if not self.request_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.request_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.request_slots.release()


class Share:
    def __init__(self, backend, port, address="0.0.0.0", state=None, clipboard_store=None):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID

        self.backend = backend
        self.clipboard_store = clipboard_store
        self.pairings = {}
        state = state_directory() if state is None else Path(state)
        self.grant_file = state / "trusted.json"
        self.grants = read_state(self.grant_file)
        self.metadata = {}
        self.lock = threading.Lock()
        self.capture_locks_guard = threading.Lock()
        self.capture_locks = {}
        self.stream_slots = threading.BoundedSemaphore(16)
        self.active = True
        self.server = BoundedHTTPServer((address, port), self.handler())
        try:
            identity = state / "identity.pem"
            if not identity.exists():
                key = ec.generate_private_key(ec.SECP256R1())
                now = datetime.datetime.now(datetime.timezone.utc)
                name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "WindowLink")])
                cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                        .public_key(key.public_key()).serial_number(x509.random_serial_number())
                        .not_valid_before(now - datetime.timedelta(minutes=5))
                        .not_valid_after(now + datetime.timedelta(days=3650))
                        .sign(key, hashes.SHA256()))
                write_private(identity, cert.public_bytes(serialization.Encoding.PEM) +
                              key.private_bytes(serialization.Encoding.PEM,
                                                serialization.PrivateFormat.PKCS8,
                                                serialization.NoEncryption()))
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(identity)
            # Handshake on the request thread so a slow peer cannot stall accept.
            self.server.finish_request = self.wrap_requests(context)
            self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
            self.thread.start()
        except Exception:
            self.server.server_close()
            raise

    def wrap_requests(self, context):
        finish = self.server.finish_request

        def request(socket, address):
            socket.settimeout(5)
            try:
                with context.wrap_socket(socket, server_side=True) as secure:
                    finish(secure, address)
            except (OSError, TimeoutError):
                pass
        return request

    def prune(self):
        now = time.monotonic()
        self.pairings = {key: value for key, value in self.pairings.items()
                         if value["expires"] > now}

    def trusted_devices(self):
        with self.lock:
            return list(self.grants.items())

    @contextmanager
    def capture_window(self, window):
        with self.capture_locks_guard:
            slot = self.capture_locks.get(window)
            if slot is None:
                slot = self.capture_locks[window] = [threading.Lock(), 0]
            slot[1] += 1
        try:
            with slot[0]:
                yield
        finally:
            with self.capture_locks_guard:
                slot[1] -= 1
                if not slot[1]:
                    del self.capture_locks[window]

    def pending(self):
        with self.lock:
            self.prune()
            requests = []
            for key, entry in self.pairings.items():
                if entry["status"] == "pending" and not entry["shown"]:
                    entry["shown"] = True
                    requests.append((key, entry["name"], entry["address"], entry["pin"], entry["expires"]))
                    break
            return requests

    def cancel_pair(self, key):
        with self.lock:
            entry = self.pairings.get(key)
            if entry and entry["status"] == "pending":
                entry["status"] = "cancelled"

    def pairing_status(self, key):
        with self.lock:
            self.prune()
            return self.pairings.get(key, {}).get("status", "expired")

    def revoke(self):
        with self.lock:
            write_state(self.grant_file, {})
            self.grants.clear()
            self.pairings.clear()
            if self.clipboard_store:
                self.clipboard_store.revoke()

    def window_available(self, window):
        check = getattr(self.backend, "window_available", None)
        if check is not None:
            return check(window)
        return any(item["id"] == window for item in self.backend.windows())

    def pair(self, address, event):
        key = event.get("request")
        if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{64}", key):
            raise ValueError("无效的配对请求")
        with self.lock:
            self.prune()
            entry = self.pairings.get(key)
            if entry:
                if entry["address"] != address:
                    raise ValueError("配对请求来源已变化")
                if entry["status"] == "paired":
                    pin = event.get("pin")
                    if isinstance(pin, str) and hmac.compare_digest(entry["pin"], pin):
                        return {"status": "paired", "token": entry["token"]}
                    return {"status": "expired"}
                if "pin" not in event or entry["status"] != "pending":
                    return {"status": entry["status"]}
                pin = event["pin"]
                if not isinstance(pin, str) or not re.fullmatch(r"[0-9]{4}", pin):
                    raise ValueError("请输入 4 位数字")
                if not hmac.compare_digest(entry["pin"], pin):
                    entry["attempts"] -= 1
                    if entry["attempts"] == 0:
                        entry["status"] = "locked"
                        return {"status": "locked"}
                    return {"status": "incorrect", "attempts": entry["attempts"]}
                if len(self.grants) >= 32:
                    raise ValueError("已配对设备达到上限，请在被控端撤销旧配对")
                token = secrets.token_hex(32)
                grant = {"name": entry["name"], "address": entry["address"]}
                write_state(self.grant_file, {**self.grants, token: grant})
                self.grants[token] = grant
                entry.update(status="paired", token=token)
                return {"status": "paired", "token": token}
            name = event.get("name")
            if name is None:
                return {"status": "expired"}
            if not isinstance(name, str) or not 1 <= len(name) <= 80 or not name.isprintable():
                raise ValueError("无效的设备名称")
            if (not self.active or len(self.pairings) >= 16 or any(
                    row["address"] == address and row["status"] in {"pending", "locked"}
                    for row in self.pairings.values())):
                raise ValueError("已有配对请求或尝试次数过多，请稍后重试")
            self.pairings[key] = dict(address=address, name=name, status="pending",
                                      pin=f"{secrets.randbelow(10000):04d}", attempts=3,
                                      expires=time.monotonic() + 120, shown=False)
            return {"status": "pending"}

    def stop(self):
        with self.lock:
            self.active = False
            self.grants.clear()
            self.pairings.clear()
        self.server.shutdown()
        self.server.server_close()

    def handler(self):
        share = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            disable_nagle_algorithm = True
            previous_frame = None
            video_encoder = None
            video_source = None
            video_failed = False

            def log_message(self, *_):
                pass

            def reply(self, status, data, mime="application/json", tag=None, keyframe=False, encoder=None, headers=None):
                payload = data if isinstance(data, bytes) else json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "no-store")
                if tag is not None:
                    self.send_header("ETag", tag)
                if keyframe:
                    self.send_header(video.KEYFRAME_HEADER, "1")
                if encoder is not None:
                    self.send_header(video.ENCODER_HEADER, encoder)
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):
                self.dispatch()

            def do_POST(self):
                self.dispatch()

            def dispatch(self):
                pairing = self.command == "POST" and self.path == "/pair"
                token = self.headers.get("Authorization", "").removeprefix("Bearer ")
                address = self.client_address[0]
                with share.lock:
                    grant = share.grants.get(token)
                if not pairing and not grant:
                    self.close_connection = True
                    self.reply(401, {"error": "授权已失效，请重新请求连接"})
                    return
                try:
                    if self.command == "POST" and self.path == "/clipboard":
                        self.clipboard_exchange(token, grant)
                        return
                    event = None
                    if self.command == "POST":
                        size = int(self.headers.get("Content-Length", 0))
                        if not 1 <= size <= 4096:
                            self.close_connection = True
                            raise ValueError("Invalid input size")
                        event = json.loads(self.rfile.read(size))
                        if not isinstance(event, dict):
                            raise ValueError("Invalid input")
                    if pairing:
                        self.reply(200, share.pair(address, event))
                        return
                    response = self.route(event, token, grant)
                    if response is not None:
                        self.reply(*response)
                except (BrokenPipeError, ConnectionResetError):
                    return
                except ValueError as error:
                    self.reply(400, {"error": str(error)[:240] or "窗口或输入不可用"})
                except (KeyError, TypeError):
                    self.reply(400, {"error": "窗口或输入不可用"})
                except Exception as error:
                    self.reply(503, {"error": str(error)[:240]})

            def clipboard_exchange(self, token, grant):
                if share.clipboard_store is None:
                    self.close_connection = True
                    self.reply(404, {"error": "对方未提供剪贴板共享"})
                    return
                if not share.clipboard_store.allows(token):
                    self.close_connection = True
                    self.reply(403, {"error": "该设备未获得剪贴板授权"})
                    return
                kind = self.headers.get("Content-Type", "")
                size = int(self.headers["Content-Length"])
                limit = clipboard.MAX_TEXT_BYTES if kind == clipboard.TEXT else clipboard.MAX_BYTES
                if not 0 <= size <= limit or (size and kind not in (clipboard.TEXT, clipboard.PNG)):
                    self.close_connection = True
                    self.reply(413, {"error": "剪贴板内容超出限制"})
                    return
                data = self.rfile.read(size)
                if len(data) != size:
                    self.close_connection = True
                    return
                session = clipboard.read_session(self.headers.get(clipboard.SESSION))
                clock = clipboard.read_clock(self.headers.get(clipboard.CLOCK))
                after_header = self.headers.get(clipboard.AFTER)
                after = clipboard.read_clock(after_header) if after_header is not None else None
                item = clipboard.Item.parse(self.headers.get(clipboard.STAMP), kind, data)
                with share.lock:
                    if not share.active or share.grants.get(token) is not grant:
                        status, revision, clock, item = 401, 0, 0, None
                    else:
                        status, revision, clock, item = share.clipboard_store.exchange(token, session, after, item, clock)
                headers = {clipboard.AFTER: str(revision), clipboard.CLOCK: str(clock)}
                if item:
                    headers[clipboard.STAMP] = item.header()
                self.reply(status, item.data if item else b"", item.kind if item else "application/octet-stream",
                           headers=headers)

            def reply_jpeg(self, data, token):
                if "If-None-Match" not in self.headers:
                    self.reply(200, data, "image/jpeg")
                    return
                tag = frame_tag(data)
                base_tag = self.headers["If-None-Match"]
                if base_tag == tag:
                    self.reply(304, b"", "image/jpeg", tag)
                    return
                if self.headers.get("X-WindowLink-Frame") == "zstd-delta":
                    previous = self.previous_frame
                    self.previous_frame = (token, self.path, tag, data)
                    if previous and previous[:3] == (token, self.path, base_tag):
                        delta = encode_delta(data, previous[3])
                        if delta is not None:
                            self.reply(200, delta, DELTA_TYPE, tag)
                            return
                self.reply(200, data, "image/jpeg", tag)

            def window_frame(self, window, token, grant):
                capture_video = getattr(share.backend, "capture_video", None)
                use_video = (self.headers.get("X-WindowLink-Video") == video.VIDEO_MODE
                             and capture_video is not None and not self.video_failed
                             and video.supports_codec("w"))
                hardware = self.headers.get(video.HARDWARE_HEADER) == "1"
                with share.capture_window(window):
                    if share.grants.get(token) is not grant:
                        return 410, {"error": "共享已停止"}
                    if use_video:
                        try:
                            source = token, self.path, hardware
                            if source != self.video_source:
                                self.video_encoder = video.Encoder(hardware)
                                self.video_source = source
                            base = self.headers.get("If-None-Match", "")
                            data, tag, keyframe = self.video_encoder.encode(capture_video(window), base)
                        except video.VideoCodecError:
                            self.video_failed = True
                            use_video = False
                    if not use_video:
                        self.video_encoder = self.video_source = None
                        data = share.backend.capture(window)
                if share.grants.get(token) is not grant:
                    return 410, {"error": "共享已停止"}
                if use_video:
                    self.previous_frame = None
                    encoder = self.video_encoder.encoder
                    mime = video.HEVC_TYPE if encoder == video.NVENC else video.VIDEO_TYPE
                    self.reply(304 if data is None else 200, data or b"", mime, tag, keyframe, encoder)
                else:
                    self.reply_jpeg(data, token)
                return None

            def stream(self, window, token, grant):
                owner_for = getattr(share.backend, "window_owner", None)
                owner = owner_for(window) if owner_for else None
                if owner_for and owner is None:
                    return 410, {"error": "窗口已关闭或停止共享"}
                self.send_response(200)
                self.send_header("Content-Type", STREAM_TYPE)
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Cache-Control", "no-store")
                detailed_timing = self.headers.get(TIMING_HEADER) == "1"
                if detailed_timing:
                    self.send_header(TIMING_HEADER, "1")
                self.end_headers()
                self.close_connection = True
                self.connection.settimeout(1.5)
                self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 96 * 1024)
                encoder = None
                if (self.headers.get("X-WindowLink-Video") == video.VIDEO_MODE
                        and hasattr(share.backend, "capture_video") and video.supports_codec("w")):
                    profiles = tuple(item for item in self.headers.get(video.DECODE_HEADER, "").split(",")
                                     if item in ("h264", "hevc"))
                    encoder = video.Encoder(profiles=profiles)
                tag = ""
                last_change = last_check = last_sent = 0.0
                due = time.monotonic()
                try:
                    while True:
                        started = time.monotonic()
                        if not share.active or share.grants.get(token) is not grant:
                            raise PeerError(410, "共享已停止")
                        if started - last_check >= 0.25:
                            if not share.window_available(window):
                                raise PeerError(410, "窗口已关闭、最小化或停止共享")
                            last_check = started
                        before_lock = time.monotonic_ns()
                        with share.capture_window(window):
                            capture_started = time.monotonic_ns()
                            if not share.active or share.grants.get(token) is not grant:
                                raise PeerError(410, "共享已停止")
                            if owner_for and owner_for(window) != owner:
                                raise PeerError(410, "目标窗口已关闭或变化")
                            if encoder and encoder.encoder == video.VIDEOTOOLBOX and hasattr(share.backend, "capture_nv12"):
                                try:
                                    source = share.backend.capture_nv12(window)
                                except video.VideoCodecError:
                                    source = share.backend.capture_video(window)
                            else:
                                source = share.backend.capture_video(window) if encoder else share.backend.capture(window)
                            capture_finished = time.monotonic_ns()
                            if encoder:
                                # ScreenCaptureKit may cache the same AVFrame for several viewers.
                                # Encoding sets its PTS, so serialize access to the cached frame.
                                data, tag, keyframe = encoder.encode(source, tag)
                                codec = CODECS.index(encoder.encoder)
                            else:
                                next_tag = frame_tag(source)
                                data = None if next_tag == tag else source
                                tag, keyframe, codec = next_tag, True, JPEG
                            encode_finished = time.monotonic_ns()
                        if not share.active or share.grants.get(token) is not grant:
                            raise PeerError(410, "共享已停止")
                        if data is not None:
                            micros = round((time.monotonic() - started) * 1_000_000)
                            timing = None
                            if detailed_timing:
                                timing = ((capture_started - before_lock) // 1000,
                                          (capture_finished - capture_started) // 1000,
                                          (encode_finished - capture_finished) // 1000 if encoder else 0)
                            self.record(data, codec, int(keyframe), micros, timing)
                            last_sent = last_change = started
                        elif started - last_sent >= 0.75:
                            self.record(b"", HEARTBEAT)
                            last_sent = started
                        rate = TARGET_FPS if started - last_change < 1 else IDLE_POLL_HZ
                        due = max(due + 1 / rate, started)
                        time.sleep(max(0, due - time.monotonic()))
                except Exception as error:
                    status = 422 if isinstance(error, video.VideoCodecError) else getattr(error, "status", 503)
                    details = {"status": status, "error": str(error)[:240]}
                    try:
                        self.record(json.dumps(details).encode(), ERROR)
                        self.wfile.write(b"0\r\n\r\n")
                    except OSError:
                        pass

            def record(self, data, codec, flags=0, micros=0, timing=None):
                if len(data) > MAX_FRAME_BYTES:
                    raise ValueError("画面数据过大")
                header = RECORD.pack(len(data), codec, flags, micros)
                if timing is not None:
                    header += FRAME_TIMING.pack(*timing)
                chunk_size = f"{len(header) + len(data):x}\r\n".encode("ascii")
                self.wfile.write(chunk_size + header + data + b"\r\n")

            def share_metadata(self, item):
                return share.metadata.get((item["id"], item["owner"]), item)

            def window_list(self):
                current = []
                for item in share.backend.windows():
                    original = self.share_metadata(item)
                    public = {field: item[field] for field in ("id", "title")}
                    public["app"] = original["app"]
                    if item.get("untitled"):
                        public["title"] = original["title"]
                    public["icon"] = original.get("icon", "")
                    current.append(public)
                return current

            def route(self, event, token, grant):
                json_type = "application/json"
                if not share.active:
                    return 410, {"error": "共享已停止"}, json_type
                if self.command == "GET" and self.path == "/windows":
                    current = self.window_list()
                    if share.grants.get(token) is not grant:
                        return 410, {"error": "共享已停止"}, json_type
                    return 200, {"system": share.backend.SYSTEM, "windows": current}, json_type
                match = re.fullmatch(r"/windows/(\d+)/(frame|input|stream)", self.path)
                if not match:
                    return 404, {"error": "请求不存在"}, json_type
                window = int(match[1])
                if not share.window_available(window):
                    if match[2] == "stream":
                        return 410, {"error": "窗口已关闭、最小化或停止共享"}, json_type
                    return 404, {"error": "窗口已关闭、最小化或停止共享"}, json_type
                if self.command == "GET" and match[2] == "stream":
                    if not share.stream_slots.acquire(blocking=False):
                        return 503, {"error": "串流数已达上限"}, json_type
                    try:
                        return self.stream(window, token, grant)
                    finally:
                        share.stream_slots.release()
                if self.command == "GET" and match[2] == "frame":
                    return self.window_frame(window, token, grant)
                if self.command == "POST" and match[2] == "input":
                    with share.lock:
                        if share.grants.get(token) is not grant:
                            return 410, {"error": "共享已停止"}, json_type
                        if not share.backend.input_allowed():
                            return 403, {"error": "被控端未获得系统辅助功能权限"}, json_type
                        share.backend.send_input(window, event)
                    return 200, {}, json_type
                return 405, {"error": "请求方法不支持"}, json_type
        return Handler


class Peer:
    def __init__(self, address):
        self.address = address.strip()
        parsed = urlsplit("//" + self.address)
        if not parsed.hostname or parsed.username or parsed.path or parsed.query or parsed.fragment:
            raise ValueError("请输入对方设备的 IP 或主机名，可带端口")
        self.host = parsed.hostname
        self.port = parsed.port or 47680
        self.fingerprint = None
        self.token = ""
        self.pair_request = secrets.token_hex(32)
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.context.check_hostname = False
        self.context.verify_mode = ssl.CERT_NONE
        self.connections = threading.local()

    def begin_pair(self, name):
        return self.request("/pair", {"request": self.pair_request, "name": name})

    def submit_pin(self, pin):
        reply = self.request("/pair", {"request": self.pair_request, "pin": pin})
        if reply["status"] == "paired":
            self.token = reply["token"]
        return reply

    def credentials(self):
        return {"fingerprint": self.fingerprint, "token": self.token}

    def use_credentials(self, saved):
        self.fingerprint, self.token = saved["fingerprint"], saved["token"]

    def request(self, path, data=None, *, frame_tag=None, previous_frame=None, video_decoder=None, hardware=False):
        try:
            return self.exchange(path, data, frame_tag, previous_frame, video_decoder, hardware)
        except (OSError, http.client.HTTPException):
            self.disconnect()
            if data is None:
                try:
                    return self.exchange(path, data, frame_tag, previous_frame, video_decoder, hardware)
                except Exception:
                    self.disconnect()
                    raise
            raise
        except Exception:
            self.disconnect()
            raise

    def disconnect(self):
        conn = getattr(self.connections, "value", None)
        if conn:
            conn.close()
            self.connections.value = None

    def connect(self, conn, path):
        conn.connect()
        conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        actual = hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest()
        if self.fingerprint is None and path == "/pair":
            self.fingerprint = actual
        elif self.fingerprint is None or not hmac.compare_digest(actual, self.fingerprint):
            raise ValueError("对方设备身份已变化，请重新请求连接")

    def connection(self, path):
        # Retire idle connections before the server's 5-second timeout.
        if time.monotonic() - getattr(self.connections, "last_used", 0) >= 4:
            self.disconnect()
        conn = getattr(self.connections, "value", None)
        if not conn or conn.sock is None:
            conn = http.client.HTTPSConnection(self.host, self.port, timeout=3, context=self.context)
            self.connections.value = conn
            self.connect(conn, path)
        return conn

    def exchange(self, path, data, frame_tag, previous_frame, video_decoder=None, hardware=False):
        conn = self.connection(path)
        body = None if data is None else json.dumps(data).encode()
        headers = {"Authorization": "Bearer " + self.token}
        if frame_tag is not None:
            headers["If-None-Match"] = frame_tag
            if previous_frame is not None:
                headers["X-WindowLink-Frame"] = "zstd-delta"
            if video_decoder is not None:
                headers["X-WindowLink-Video"] = video.VIDEO_MODE
                if hardware and video.supports_codec("r", "hevc"):
                    headers[video.HARDWARE_HEADER] = "1"
        conn.request("GET" if data is None else "POST", path, body, headers)
        response = conn.getresponse()
        result = response.read(MAX_FRAME_BYTES + 1)
        self.connections.last_used = time.monotonic()
        if len(result) > MAX_FRAME_BYTES:
            raise ValueError("对方返回的画面过大")
        if response.status == 304 and frame_tag is not None:
            return (None, frame_tag, 0) if previous_frame is not None else (None, frame_tag)
        if response.status != 200:
            raise PeerError(response.status, json.loads(result)["error"])
        if frame_tag is not None:
            tag = response.getheader("ETag", "")
            if previous_frame is not None:
                wire_size = len(result)
                mime = response.getheader("Content-Type")
                if mime in (video.VIDEO_TYPE, video.HEVC_TYPE) and video_decoder is not None:
                    encoder = response.getheader(video.ENCODER_HEADER, video.SOFTWARE)
                    if encoder not in video.LABELS or (encoder == video.NVENC) != (mime == video.HEVC_TYPE):
                        raise video.VideoCodecError("对方返回了未知的视频格式")
                    result = video_decoder.decode(result, response.getheader(video.KEYFRAME_HEADER) == "1", encoder)
                elif mime == DELTA_TYPE:
                    result = decode_delta(result, previous_frame, tag)
                return result, tag, wire_size
            return result, tag
        return result if response.getheader("Content-Type") == "image/jpeg" else json.loads(result)

    def clipboard_exchange(self, session, after, item, clock):
        headers = {"Authorization": "Bearer " + self.token, clipboard.SESSION: session,
                   clipboard.CLOCK: str(clock)}
        if after is not None:
            headers[clipboard.AFTER] = str(after)
            if item is not None:
                headers[clipboard.STAMP] = item.header()
                headers["Content-Type"] = item.kind
        payload = item.data if after is not None and item is not None else b""
        try:
            conn = self.connection("/clipboard")
            conn.request("POST", "/clipboard", payload, headers)
            with conn.getresponse() as response:
                if response.status != 200:
                    raise PeerError(response.status, "剪贴板连接暂不可用")
                data = response.read(clipboard.MAX_BYTES + 1)
                if len(data) > clipboard.MAX_BYTES:
                    raise ValueError("剪贴板内容超出限制")
                self.connections.last_used = time.monotonic()
                return (clipboard.read_clock(response.getheader(clipboard.AFTER)),
                        clipboard.Item.parse(response.getheader(clipboard.STAMP),
                                             response.getheader("Content-Type"), data),
                        clipboard.read_clock(response.getheader(clipboard.CLOCK)))
        except Exception:
            self.disconnect()
            raise


class StreamReader:
    def __init__(self, peer, path):
        self.peer, self.path = peer, path
        self.cancelled = threading.Event()
        self.socket = None

    def close(self):
        self.cancelled.set()
        sock = self.socket
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def frames(self, hardware=False, profiles=None):
        peer = self.peer
        conn = http.client.HTTPSConnection(peer.host, peer.port, timeout=3, context=peer.context)
        if profiles is None:
            profiles = ("h264", "hevc") if hardware else ()
        profiles = tuple(codec for codec in profiles if video.hardware_decoder(codec))
        decoder = video.Decoder(profiles) if video.supports_codec("r") else None
        try:
            peer.connect(conn, self.path)
            self.socket = conn.sock
            if self.cancelled.is_set():
                return
            headers = {"Authorization": "Bearer " + peer.token, TIMING_HEADER: "1"}
            if decoder is not None:
                headers["X-WindowLink-Video"] = video.VIDEO_MODE
                if profiles:
                    headers[video.DECODE_HEADER] = ",".join(profiles)
            conn.request("GET", self.path, headers=headers)
            with conn.getresponse() as response:
                if response.status != 200:
                    error = json.loads(response.read(4096))
                    raise PeerError(response.status, error["error"])
                if response.getheader("Content-Type") != STREAM_TYPE:
                    raise PeerError(404, "对方未提供持续串流")
                detailed_timing = response.getheader(TIMING_HEADER) == "1"
                while not self.cancelled.is_set():
                    header = response.read(RECORD.size)
                    if len(header) != RECORD.size:
                        raise OSError("串流连接已关闭")
                    size, codec, flags, micros = RECORD.unpack(header)
                    if size > MAX_FRAME_BYTES:
                        raise ValueError("对方返回的画面过大")
                    timing = None
                    if detailed_timing and size and JPEG <= codec < len(CODECS):
                        raw_timing = response.read(FRAME_TIMING.size)
                        if len(raw_timing) != FRAME_TIMING.size:
                            raise OSError("串流帧时间信息不完整")
                        timing = tuple(value / 1000 for value in FRAME_TIMING.unpack(raw_timing))
                    data = response.read(size)
                    if len(data) != size:
                        raise OSError("串流画面不完整")
                    if codec == HEARTBEAT and not size:
                        continue
                    if codec == ERROR and size <= 4096:
                        info = json.loads(data)
                        if info["status"] == 422:
                            raise video.VideoCodecError(info["error"])
                        raise PeerError(info["status"], info["error"])
                    if codec == JPEG and size:
                        yield data, "JPEG", size, micros / 1000, timing
                    elif decoder is not None and 2 <= codec < len(CODECS) and size:
                        frame = decoder.decode(data, bool(flags & 1), CODECS[codec])
                        label = video.LABELS[decoder.encoder]
                        if decoder.device:
                            label += " / 硬解"
                        yield frame, label, size, micros / 1000, timing
                    else:
                        raise video.VideoCodecError("对方返回了未知的串流画面格式")
        finally:
            self.socket = None
            conn.close()
