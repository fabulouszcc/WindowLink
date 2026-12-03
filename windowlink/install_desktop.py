"""Install a desktop entry for this WindowLink checkout and its virtual environment."""
import filecmp
import os
import plistlib
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from contextlib import contextmanager
from pathlib import Path


PROJECT = Path(__file__).resolve().parent.parent
ASSETS = PROJECT / "windowlink" / "assets"
BUNDLE_ID = "org.windowlink.desktop"


def install_mac(desktop, support):
    python = PROJECT / ".venv" / "bin" / "python"
    if not os.access(python, os.X_OK):
        raise RuntimeError(f"找不到 WindowLink 的 Python 环境：{python}")
    app = desktop / "WindowLink.app"
    contents = app / "Contents"
    info = {
        "CFBundleDisplayName": "WindowLink",
        "CFBundleName": "WindowLink",
        "CFBundleExecutable": "WindowLink",
        "CFBundleIconFile": "windowlink.icns",
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundlePackageType": "APPL",
        "CFBundleVersion": "1",
        "NSHighResolutionCapable": True,
    }
    version = sysconfig.get_config_var("VERSION")
    library = Path(sys.base_prefix) / "lib" / f"libpython{version}{sys.abiflags}.dylib"
    if not library.is_file():
        raise RuntimeError(f"找不到当前 Python 的动态库：{library}")
    info["WindowLinkPythonLibrary"] = str(library.resolve())
    info["WindowLinkRuntime"] = str(support / "desktop-runtime")
    info["NSScreenCaptureUsageDescription"] = "经你配对的设备可查看所选 Mac 窗口。"
    if app.exists():
        plist = contents / "Info.plist"
        if not plist.is_file() or plistlib.loads(plist.read_bytes()).get("CFBundleIdentifier") != BUNDLE_ID:
            raise FileExistsError(f"桌面已有同名应用：{app}")

    # Finder may not read a developer checkout under Documents. Keep the
    # desktop runtime in Application Support alongside, but outside, peer state.
    support.mkdir(parents=True, mode=0o700, exist_ok=True)
    runtime = support / "desktop-runtime"
    with tempfile.TemporaryDirectory(dir=support) as work, tempfile.TemporaryDirectory(dir=desktop) as build:
        staged = Path(build) / "WindowLink.app"
        macos = staged / "Contents" / "MacOS"
        resources = staged / "Contents" / "Resources"
        macos.mkdir(parents=True)
        resources.mkdir()
        (staged / "Contents" / "Info.plist").write_bytes(plistlib.dumps(info))
        subprocess.run(["/usr/bin/xcrun", "clang", "-Os", "-arch", os.uname().machine,
                        "-framework", "AppKit", "-framework", "ApplicationServices",
                        str(PROJECT / "windowlink" / "mac_launcher.m"), "-o", str(macos / "WindowLink")],
                       check=True)
        shutil.copyfile(ASSETS / "windowlink.icns", resources / "windowlink.icns")
        subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", "--timestamp=none", str(staged)],
                       check=True, capture_output=True)
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(staged)], check=True)
        installed_launcher = contents / "MacOS" / "WindowLink"
        # A Python-only update should keep the installed bundle and its TCC identity.
        keep_bundle = (installed_launcher.is_file()
                       and filecmp.cmp(installed_launcher, macos / "WindowLink", shallow=False)
                       and subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(app)],
                                          capture_output=True).returncode == 0)
        new_runtime = Path(work) / "runtime"
        new_runtime.mkdir()
        shutil.copytree(PROJECT / "windowlink", new_runtime / "windowlink",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copytree(PROJECT / ".venv", new_runtime / ".venv", symlinks=True)

        old_runtime = Path(work) / "previous"
        old_app = Path(build) / "previous"
        if runtime.exists():
            runtime.rename(old_runtime)
        try:
            new_runtime.rename(runtime)
            if not keep_bundle:
                if app.exists():
                    app.rename(old_app)
                staged.rename(app)
        except OSError:
            if old_app.exists():
                old_app.rename(app)
            if runtime.exists():
                runtime.rename(new_runtime)
            if old_runtime.exists():
                old_runtime.rename(runtime)
            raise
    return app


@contextmanager
def windows_staging_file(destination):
    # Staging beside the destination keeps its inherited ACL. On Windows,
    # Python's private temporary directories can leave elevated installs
    # accessible only to administrators after a same-volume move.
    with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".WindowLink-",
                                     suffix=destination.suffix, delete=False) as file:
        path = Path(file.name)
    try:
        yield path
    finally:
        path.unlink(missing_ok=True)


def compile_windows_launcher(output, platform):
    frameworks = Path(os.environ["WINDIR"]) / "Microsoft.NET"
    compiler = next((path for folder in ("Framework64", "Framework")
                     if (path := frameworks / folder / "v4.0.30319" / "csc.exe").is_file()), None)
    if compiler is None:
        raise RuntimeError("找不到 Windows 自带的 .NET Framework C# 编译器")
    subprocess.run([str(compiler), "/nologo", "/target:winexe", f"/platform:{platform}",
                    "/optimize+", "/reference:System.Windows.Forms.dll", f"/out:{output}",
                    f"/win32icon:{ASSETS / 'windowlink.ico'}",
                    str(PROJECT / "windowlink" / "windows_launcher.cs")], check=True)


def build_windows_launcher(project=PROJECT, portable=False):
    scripts = project / ".venv" / "Scripts"
    python = scripts / "pythonw.exe"
    if not python.is_file():
        raise RuntimeError(f"找不到 WindowLink 的 Python 环境：{python}")
    version = f"{sys.version_info.major}{sys.version_info.minor}"
    dll = (scripts if portable else Path(sys.base_prefix)) / f"python{version}.dll"
    if not dll.is_file():
        raise RuntimeError(f"找不到当前 Python 的动态库：{dll}")
    platform = {"win-amd64": "x64", "win32": "x86"}.get(sysconfig.get_platform(), "anycpu")
    launcher = scripts / "WindowLink.exe"
    runtime = scripts / "WindowLink.python"
    with windows_staging_file(launcher) as staged, windows_staging_file(runtime) as staged_runtime:
        compile_windows_launcher(staged, platform)
        staged_runtime.write_text(dll.name if portable else str(dll), encoding="utf-8")
        staged.replace(launcher)
        staged_runtime.replace(runtime)
    subprocess.run([str(launcher), "--check-runtime"], check=True, timeout=20)
    return launcher


def install_windows_shortcut(folder, launcher):
    import pythoncom
    from win32com.client import Dispatch
    from win32com.propsys import propsys, pscon
    from win32com.shell import shell, shellcon

    destination = folder / "WindowLink.lnk"
    shortcuts = Dispatch("WScript.Shell")
    description = "WindowLink · 局域网窗口远控"
    existed = destination.exists()
    if existed:
        previous = shortcuts.CreateShortcut(str(destination))
        old = PROJECT / ".venv" / "Scripts" / "pythonw.exe"
        if previous.Description != description and (
                Path(previous.TargetPath) not in (old, launcher) or
                previous.Arguments not in ("-m windowlink", "--show")):
            raise FileExistsError(f"已有同名快捷方式：{destination}")

    with windows_staging_file(destination) as staged:
        link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER,
                                          shell.IID_IShellLink)
        link.SetPath(str(launcher))
        link.SetArguments("--show")
        link.SetWorkingDirectory(str(PROJECT))
        link.SetIconLocation(str(launcher), 0)
        link.SetDescription(description)
        store = link.QueryInterface(propsys.IID_IPropertyStore)
        store.SetValue(pscon.PKEY_AppUserModel_ID, propsys.PROPVARIANTType(BUNDLE_ID, pythoncom.VT_LPWSTR))
        store.Commit()
        link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(staged), 0)
        staged.replace(destination)
    event = shellcon.SHCNE_UPDATEITEM if existed else shellcon.SHCNE_CREATE
    shell.SHChangeNotify(event, shellcon.SHCNF_PATHW, str(destination), None)
    shell.SHChangeNotify(shellcon.SHCNE_UPDATEDIR, shellcon.SHCNF_PATHW, str(folder), None)
    return destination


def windows_shortcut_locations():
    from win32com.shell import shell, shellcon

    return tuple(Path(shell.SHGetFolderPath(0, folder, None, 0))
                 for folder in (shellcon.CSIDL_DESKTOPDIRECTORY, shellcon.CSIDL_PROGRAMS))


def install_windows_shortcuts(launcher):
    desktop, programs = windows_shortcut_locations()
    result = install_windows_shortcut(desktop, launcher)
    install_windows_shortcut(programs, launcher)
    return result


def remove_windows_shortcuts(launcher):
    from win32com.client import Dispatch

    from . import startup

    shortcuts = Dispatch("WScript.Shell")
    for folder in windows_shortcut_locations():
        path = folder / "WindowLink.lnk"
        if path.is_file() and Path(shortcuts.CreateShortcut(str(path)).TargetPath) == launcher:
            path.unlink()
    if startup.registered():
        startup.set_registered(False)


def main():
    if sys.platform == "darwin":
        support = Path.home() / "Library" / "Application Support" / "WindowLink"
        result = install_mac(Path.home() / "Desktop", support)
        subprocess.run(["/usr/bin/open", str(result)], check=True)
    elif sys.platform == "win32":
        launcher = PROJECT / ".venv" / "Scripts" / "WindowLink.exe"
        if sys.argv[1:] == ["--remove-shortcuts"]:
            remove_windows_shortcuts(launcher)
            return
        if sys.argv[1:] != ["--shortcuts-only"]:
            launcher = build_windows_launcher()
        result = install_windows_shortcuts(launcher)
    else:
        raise SystemExit("WindowLink 当前支持 macOS 和 Windows。")
    print(result)


if __name__ == "__main__":
    main()
