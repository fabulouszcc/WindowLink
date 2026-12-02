"""Current-user startup registration for the installed WindowLink application."""
import plistlib
import subprocess
import sys
from pathlib import Path

from .install_desktop import BUNDLE_ID, PROJECT
from .lan import write_private

NAME = "WindowLink"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def launcher():
    return PROJECT / ".venv" / "Scripts" / "WindowLink.exe"


def windows_command():
    return subprocess.list2cmdline([str(launcher())])


def mac_item():
    return Path.home() / "Library" / "LaunchAgents" / f"{BUNDLE_ID}.plist"


def mac_bundle():
    from Foundation import NSBundle

    bundle = NSBundle.mainBundle()
    if bundle.bundleIdentifier() == BUNDLE_ID:
        return Path(bundle.bundlePath())
    return Path.home() / "Desktop" / "WindowLink.app"


def registered():
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
                command, _ = winreg.QueryValueEx(key, NAME)
        except FileNotFoundError:
            return False
        return command == windows_command()
    try:
        entry = plistlib.loads(mac_item().read_bytes())
    except FileNotFoundError:
        return False
    return entry.get("Label") == BUNDLE_ID and entry.get("RunAtLoad") is True


def set_registered(enabled):
    if sys.platform == "win32":
        import winreg

        if enabled and not launcher().is_file():
            raise OSError("请先安装 WindowLink 桌面版")
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as key:
            try:
                command, _ = winreg.QueryValueEx(key, NAME)
            except FileNotFoundError:
                command = None
            if command is not None and command != windows_command():
                raise OSError("Windows 已有同名的启动项")
            if enabled:
                winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, windows_command())
            elif command is not None:
                winreg.DeleteValue(key, NAME)
        return

    path = mac_item()
    if path.exists() and not registered():
        raise OSError("macOS 已有同名的启动项")
    if enabled:
        bundle = mac_bundle()
        if not (bundle / "Contents" / "MacOS" / NAME).is_file():
            raise OSError("请先安装 WindowLink 桌面版")
        entry = {"Label": BUNDLE_ID, "RunAtLoad": True, "LimitLoadToSessionType": "Aqua",
                 "ProgramArguments": ["/usr/bin/open", "-g", str(bundle)]}
        write_private(path, plistlib.dumps(entry))
    else:
        path.unlink(missing_ok=True)
