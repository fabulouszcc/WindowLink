import http.client
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from contextlib import closing
from unittest.mock import patch

from windowlink import clipboard, lan


class Backend:
    SYSTEM = "Test"

    @staticmethod
    def windows():
        return [{"id": 1, "owner": 1, "app": "Test", "title": "Test window"}]

    @staticmethod
    def capture(window):
        return b"test jpeg"


class ShareTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = clipboard.Store()
        self.share = lan.Share(Backend, 0, address="127.0.0.1", state=Path(self.temp.name),
                               clipboard_store=self.store)
        self.addCleanup(self.share.stop)
        self.port = self.share.server.server_port

    def pair(self):
        peer = lan.Peer(f"127.0.0.1:{self.port}")
        self.addCleanup(peer.disconnect)
        self.assertEqual(peer.begin_pair("Test")["status"], "pending")
        _, _, _, pin, _ = self.share.pending()[0]
        self.assertEqual(peer.submit_pin(pin)["status"], "paired")
        return peer

    def test_pair_and_revoke(self):
        peer = self.pair()
        self.assertEqual(peer.request("/windows")["windows"][0]["id"], 1)
        self.share.revoke()
        with self.assertRaises(lan.PeerError) as error:
            peer.request("/windows")
        self.assertEqual(error.exception.status, 401)

    def test_clipboard_requires_per_peer_consent_and_starts_after_current_item(self):
        first = self.pair()
        second = self.pair()
        session = "a" * 32
        with self.assertRaises(lan.PeerError) as error:
            first.clipboard_exchange(session, None, None, 0)
        self.assertEqual(error.exception.status, 403)

        self.store.set_permissions({clipboard.device_key("in", first.token)})
        self.store.copy(clipboard.TEXT, b"already copied")
        baseline, payload, clock = first.clipboard_exchange(session, None, None, 0)
        self.assertIsNone(payload)
        self.store.copy(clipboard.TEXT, b"new copy")
        latest, payload, _ = first.clipboard_exchange(session, baseline, None, clock)
        self.assertEqual(payload.data, b"new copy")
        with self.assertRaises(lan.PeerError) as error:
            second.clipboard_exchange(session, None, None, 0)
        self.assertEqual(error.exception.status, 403)

        self.store.set_permissions(set())
        with self.assertRaises(lan.PeerError) as error:
            first.clipboard_exchange(session, latest, None, clock)
        self.assertEqual(error.exception.status, 403)

    def test_stream_negotiates_timing_and_reads_older_streams(self):
        peer = self.pair()
        path = "/windows/1/stream"
        with closing(lan.StreamReader(peer, path).frames(profiles=())) as frames:
            data, codec, size, elapsed, timing = next(frames)
            self.assertEqual((data, codec, size), (b"test jpeg", "JPEG", 9))
            self.assertEqual(len(timing), 3)
            self.assertGreaterEqual(elapsed, sum(timing))

        request = http.client.HTTPSConnection.request

        def legacy_request(connection, method, path, *, headers):
            headers.pop(lan.TIMING_HEADER)
            return request(connection, method, path, headers=headers)

        with patch.object(http.client.HTTPSConnection, "request", legacy_request):
            with closing(lan.StreamReader(peer, path).frames(profiles=())) as frames:
                self.assertEqual(next(frames), (b"test jpeg", "JPEG", 9, unittest.mock.ANY, None))

    def test_window_capture_locks_are_independent(self):
        locked = threading.Event()
        released = threading.Event()
        other_window = threading.Event()

        def capture_first():
            with self.share.capture_window(1):
                locked.set()
                released.wait(3)

        def capture_other():
            with self.share.capture_window(2):
                other_window.set()

        first = threading.Thread(target=capture_first)
        second = threading.Thread(target=capture_other)
        first.start()
        try:
            self.assertTrue(locked.wait(1))
            second.start()
            self.assertTrue(other_window.wait(1), "another window waited on the first window's lock")
        finally:
            released.set()
            first.join()
            if second.ident is not None:
                second.join()
        self.assertFalse(self.share.capture_locks)

    def test_connection_capacity_applies_before_tls_handshake(self):
        slots = self.share.server.request_slots
        for _ in range(48):
            self.assertTrue(slots.acquire(blocking=False))
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=2) as conn:
                self.assertEqual(conn.recv(1), b"")
        finally:
            for _ in range(48):
                slots.release()
        self.pair()


if __name__ == "__main__":
    unittest.main()
