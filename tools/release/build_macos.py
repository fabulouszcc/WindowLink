"""Build a macOS disk image from a prepared standalone ARM64 Python runtime."""
import argparse
import hashlib
import plistlib
import shutil
import subprocess
import tempfile
from pathlib import Path

from payload import clean_metadata, copy_notices, verify_payload

PROJECT = Path(__file__).resolve().parents[2]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("python", type=Path, nargs="?", help="Stand-alone Python directory for offline builds")
    parser.add_argument("output", type=Path)
    parser.add_argument("--online", action="store_true", help="Download the pinned runtime on first launch")
    parser.add_argument("--version", default="0.1.1")
    args = parser.parse_args()
    if args.online == bool(args.python):
        parser.error("Supply either --online or an offline Python directory")
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "test", "tests", ".DS_Store")

    with tempfile.TemporaryDirectory(prefix="WindowLink-release-") as work:
        volume = Path(work) / "image"
        app = volume / "WindowLink.app"
        contents = app / "Contents"
        resources = contents / "Resources"
        executable = contents / "MacOS" / "WindowLink"
        executable.parent.mkdir(parents=True)
        runtime_info = {}
        if args.online:
            online = resources / "online"
            online.mkdir(parents=True)
            digest = hashlib.sha256()
            for name in ("macos-arm64.json", "install_wheels.py", "prepare-macos.sh"):
                asset = Path(__file__).with_name("online") / name
                shutil.copy2(asset, online)
                digest.update(asset.read_bytes())
            runtime_info["WindowLinkOnlineRuntime"] = "arm64-" + digest.hexdigest()[:20]
            library_path = "lib/libpython3.13.dylib"
            python_path = "bin/python3"
        else:
            python = args.python.resolve()
            library, = (python / "lib").glob("libpython3.*.dylib")
            runtime = resources / "python"
            shutil.copytree(python, runtime, ignore=ignore, symlinks=True)
            for entry in (runtime / "bin").iterdir():
                if entry.name not in ("python", "python3", "python3" + library.stem.removeprefix("libpython3")):
                    entry.unlink()
            for site in runtime.glob("lib/python3.*/site-packages"):
                clean_metadata(site)
            library_path = f"python/lib/{library.name}"
            python_path = "python/bin/python3"
        shutil.copytree(PROJECT / "windowlink", resources / "app" / "windowlink", ignore=ignore)
        shutil.copy2(PROJECT / "windowlink" / "assets" / "windowlink.icns", resources)
        copy_notices(PROJECT, resources / "licenses")
        info = {
            "CFBundleDisplayName": "WindowLink", "CFBundleName": "WindowLink",
            "CFBundleIdentifier": "org.windowlink.desktop", "CFBundleExecutable": "WindowLink",
            "CFBundleIconFile": "windowlink.icns", "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": args.version, "CFBundleVersion": args.version,
            "LSMinimumSystemVersion": "13.0", "NSHighResolutionCapable": True,
            "NSScreenCaptureUsageDescription": "经你配对的设备可查看所选 Mac 窗口。",
            "WindowLinkRuntime": "app",
            "WindowLinkPythonLibrary": library_path,
            "WindowLinkPythonExecutable": python_path,
            **runtime_info,
        }
        (contents / "Info.plist").write_bytes(plistlib.dumps(info))
        subprocess.run(["/usr/bin/xcrun", "clang", "-Os", "-arch", "arm64", "-mmacosx-version-min=13.0",
                        "-DWINDOWLINK_PACKAGED", "-framework", "AppKit", "-framework", "ApplicationServices",
                        str(PROJECT / "windowlink" / "mac_launcher.m"), "-o", str(executable)], check=True)
        subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", "--timestamp=none", str(app)], check=True)
        subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)], check=True)
        if not args.online:
            subprocess.run([str(executable), "--check-runtime"], check=True)
        verify_payload(app)
        (volume / "Applications").symlink_to("/Applications", target_is_directory=True)
        subprocess.run(["/usr/bin/hdiutil", "create", "-volname", "WindowLink",
                        "-format", "UDZO", "-srcfolder", str(volume), str(output)], check=True)
    print(output)


if __name__ == "__main__":
    main()
