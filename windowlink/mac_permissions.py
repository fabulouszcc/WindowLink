"""Guide a Mac user from each privacy setting to the bundle they can grant."""
from pathlib import Path

import ApplicationServices as ax
import Quartz
from AppKit import NSWorkspace
from Foundation import NSBundle, NSDistributedNotificationCenter, NSOperationQueue, NSURL
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QIcon
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from .install_desktop import BUNDLE_ID

PERMISSIONS = {
    "screen": ("屏幕录制", "让已配对的设备看到共享窗口", "Privacy_ScreenCapture"),
    "input": ("辅助功能", "让远端鼠标和键盘操作共享窗口", "Privacy_Accessibility"),
}
SETTINGS_URL = "x-apple.systempreferences:com.apple.preference.security?"


def appearance():
    dark = QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
    surface, edge, dim, accent = (
        ("#27272b", "#48484e", "#b5b6bf", "#85d9ba") if dark else
        ("#ffffff", "#dedfe2", "#555964", "#18775e")
    )
    return f"""
        QFrame#permissionsList {{background: {surface}; border: 1px solid {edge};
                                                  border-radius: 13px;}}
        QFrame#permissionDivider {{background: {edge}; border: none;}}
        QLabel#permissionTitle {{font-size: 22px; font-weight: bold;}}
        QLabel#permissionName {{font-weight: bold;}}
        QLabel#permissionHint {{color: {dim};}}
        QLabel#permissionAdded {{color: {accent}; font-weight: bold;}}
    """


def detail(text, wrap=False):
    label = QLabel(text)
    label.setObjectName("permissionHint")
    label.setWordWrap(wrap)
    return label


def granted():
    return {"screen": bool(Quartz.CGPreflightScreenCaptureAccess()),
            "input": bool(ax.AXIsProcessTrusted())}


class PermissionState(QObject):
    changed = Signal(dict)

    def __init__(self, parent):
        super().__init__(parent)
        self.current = granted()
        self.has_app_identity = NSBundle.mainBundle().bundleIdentifier() == BUNDLE_ID

        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()

        # The Accessibility trust result can lag the system notification.
        self.settle = QTimer(self)
        self.settle.setSingleShot(True)
        self.settle.setInterval(500)
        self.settle.timeout.connect(self.refresh)
        self.center = NSDistributedNotificationCenter.defaultCenter()
        self.observer = self.center.addObserverForName_object_queue_usingBlock_(
            "com.apple.accessibility.api", None, NSOperationQueue.mainQueue(),
            lambda _notification: self.settle.start())
        QGuiApplication.instance().applicationStateChanged.connect(self.refresh)

    def refresh(self):
        current = granted()
        if current != self.current:
            self.current = current
            self.changed.emit(current)

    def stop(self):
        self.center.removeObserver_(self.observer)
        self.settle.stop()
        self.timer.stop()


class PermissionDialog(QDialog):
    def __init__(self, parent, settings, state):
        super().__init__(parent)
        self.settings = settings
        self.state = state
        self.setWindowTitle("Mac 共享权限")
        self.setMinimumWidth(510)
        self.setStyleSheet(appearance())
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 19, 24, 19)
        layout.setSpacing(14)
        header = QHBoxLayout()
        header.setSpacing(12)
        logo = QLabel()
        logo.setPixmap(QIcon(str(Path(__file__).with_name("assets") / "windowlink.png")).pixmap(48, 48))
        header.addWidget(logo)
        description = QVBoxLayout()
        description.setSpacing(3)
        title = QLabel("启用 Mac 窗口共享")
        title.setObjectName("permissionTitle")
        description.addWidget(title)
        description.addWidget(detail("只查看对方窗口时，可以稍后设置。"))
        header.addLayout(description, 1)
        layout.addLayout(header)

        group = QFrame()
        group.setObjectName("permissionsList")
        rows = QVBoxLayout(group)
        rows.setContentsMargins(13, 1, 13, 1)
        rows.setSpacing(0)
        self.states = {}
        for key, (name, purpose, _) in PERMISSIONS.items():
            if self.states:
                divider = QFrame()
                divider.setObjectName("permissionDivider")
                divider.setFixedHeight(1)
                rows.addWidget(divider)
            holder = QWidget()
            row = QHBoxLayout(holder)
            row.setContentsMargins(1, 10, 1, 10)
            row.setSpacing(9)
            copy = QVBoxLayout()
            copy.setSpacing(3)
            label = QLabel(name)
            label.setObjectName("permissionName")
            copy.addWidget(label)
            copy.addWidget(detail(purpose))
            row.addLayout(copy, 1)
            status = detail("")
            row.addWidget(status)
            self.states[key] = status
            button = QPushButton("打开系统设置")
            button.setAccessibleName("打开" + name + "设置")
            button.setAutoDefault(False)
            button.clicked.connect(lambda checked=False, k=key: self.open_pane(k))
            row.addWidget(button)
            rows.addWidget(holder)
        layout.addWidget(group)
        self.tip = detail(
            "在系统设置中开启 WindowLink。录屏授权后，按系统提示退出并重新打开应用。"
            if state.has_app_identity else "请从桌面打开 WindowLink.app，再申请共享权限。", True)
        layout.addWidget(self.tip)
        footer = QHBoxLayout()
        footer.addStretch()
        self.finish_button = QPushButton()
        self.finish_button.setAutoDefault(False)
        self.finish_button.clicked.connect(self.accept)
        footer.addWidget(self.finish_button)
        layout.addLayout(footer)
        self.finished.connect(self.remember_dismissal)
        self.state.changed.connect(self.update_status)
        self.update_status(self.state.current)

    def present(self):
        self.state.refresh()
        self.show()
        self.raise_()
        self.activateWindow()

    def open_pane(self, key):
        self.state.refresh()
        if self.state.has_app_identity and not self.state.current[key]:
            if key == "input":
                ax.AXIsProcessTrustedWithOptions({ax.kAXTrustedCheckOptionPrompt: True})
            else:
                Quartz.CGRequestScreenCaptureAccess()

        name, _, pane = PERMISSIONS[key]
        if not NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(SETTINGS_URL + pane)):
            self.tip.setText(f"请在「系统设置 → 隐私与安全性」中打开{name}。")

    def update_status(self, current):
        for key, allowed in current.items():
            label = self.states[key]
            label.setText("已添加" if allowed else "待授权")
            label.setObjectName("permissionAdded" if allowed else "permissionHint")
            label.style().unpolish(label)
            label.style().polish(label)
        self.finish_button.setText("完成" if all(current.values()) else "稍后设置")

    def remember_dismissal(self, _result):
        self.settings.setValue("permissions/guide_dismissed", True)
