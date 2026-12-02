"""Route repeated launches to this user's existing WindowLink panel."""
import ctypes
import hashlib
import sys
import time

from PySide6.QtCore import QLockFile
from PySide6.QtNetwork import QLocalServer, QLocalSocket


class DesktopInstance:
    def __init__(self, directory):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.lock = QLockFile(str(directory / "desktop.lock"))
        self.lock.setStaleLockTime(0)
        # A local socket name must also fit the macOS Unix socket path limit.
        digest = hashlib.sha256(str(directory.resolve()).encode()).hexdigest()[:20]
        self.name = "WindowLink-" + digest
        self.server = QLocalServer()
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)

    def start(self):
        deadline = time.monotonic() + 3
        while not self.lock.tryLock(0):
            if self.lock.error() != QLockFile.LockError.LockFailedError:
                raise OSError("无法访问 WindowLink 的本机启动锁")
            if sys.platform == "win32":
                pid, _, _ = self.lock.getLockInfo()
                if pid > 0:
                    ctypes.windll.user32.AllowSetForegroundWindow(pid)
            client = QLocalSocket()
            client.connectToServer(self.name)
            if client.waitForConnected(120):
                client.disconnectFromServer()
                return False
            if time.monotonic() >= deadline:
                raise OSError("正在运行的 WindowLink 未响应，请稍后重试。")
            time.sleep(0.05)
        # Only the lock owner can retire an endpoint left over from a crash.
        QLocalServer.removeServer(self.name)
        if not self.server.listen(self.name):
            self.lock.unlock()
            raise OSError(self.server.errorString())
        return True

    def watch(self, reveal):
        def on_launch():
            while self.server.hasPendingConnections():
                client = self.server.nextPendingConnection()
                client.close()
                client.deleteLater()
            reveal()

        self.server.newConnection.connect(on_launch)
        if self.server.hasPendingConnections():
            on_launch()

    def close(self):
        self.server.close()
        self.lock.unlock()
