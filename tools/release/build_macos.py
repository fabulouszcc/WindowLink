"""Build a macOS disk image from a prepared standalone ARM64 Python runtime."""
import argparse
import plistlib
import shutil
import subprocess
import tempfile
from pathlib import Path

from payload import clean_metadata, copy_notices, verify_payload

PROJECT = Path(__file__).resolve().parents[2]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("python", type=Path, help="Stand-alone Python directory with requirements installed")
    parser.add_argument("output", type=Path)
    parser.add_argument("--version", default="0.1.1")
    args = parser.parse_args()
    python = args.python.resolve()
    library, = (python / "lib").glob("libpython3.*.dylib")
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
        runtime = resources / "python"
        shutil.copytree(python, runtime, ignore=ignore, symlinks=True)
        for entry in (runtime / "bin").iterdir():
            if entry.name not in ("python", "python3", "python3" + library.stem.removeprefix("libpython3")):
                entry.unlink()
        for site in runtime.glob("lib/python3.*/site-packages"):
            clean_metadata(site)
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
            "WindowLinkPythonLibrary": f"python/lib/{library.name}",
            "WindowLinkPythonExecutable": "python/bin/python3",
        }
        (contents / "Info.plist").write_bytes(plistlib.dumps(info))
        subprocess.run(["/usr/bin/xcrun", "clang", "-Os", "-arch", "arm64", "-mmacosx-version-min=13.0",
                        "-DWINDOWLINK_PACKAGED", "-framework", "AppKit", "-framework", "ApplicationServices",
                        str(PROJECT / "windowlink" / "mac_launcher.m"), "-o", str(executable)], check=True)
        subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", "--timestamp=none", str(app)], check=True)
        subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)], check=True)
        subprocess.run([str(executable), "--check-runtime"], check=True)
        verify_payload(app)
        (volume / "Applications").symlink_to("/Applications", target_is_directory=True)
        subprocess.run(["/usr/bin/hdiutil", "create", "-volname", "WindowLink",
                        "-format", "UDZO", "-srcfolder", str(volume), str(output)], check=True)
    print(output)


if __name__ == "__main__":
    main()
