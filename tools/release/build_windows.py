"""Build an offline x64 installer using the checkout's Windows virtualenv."""
import argparse
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path

from payload import clean_metadata, copy_notices, verify_payload

PROJECT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT))
from windowlink.install_desktop import build_windows_launcher, compile_windows_launcher


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("makensis", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--online", action="store_true", help="Download the pinned runtime during setup")
    parser.add_argument("--version", default="0.1.1")
    args = parser.parse_args()
    if sysconfig.get_platform() != "win-amd64":
        parser.error("Run with the Windows x64 build environment.")

    python = Path(sys.base_prefix)
    site = Path(sysconfig.get_path("purelib"))
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "site-packages", "test", "tests", ".DS_Store")
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="WindowLink-release-") as build:
        payload = Path(build) / "app"
        runtime = payload / ".venv" / "Scripts"
        runtime.mkdir(parents=True)
        nsis_options = []
        if args.online:
            compile_windows_launcher(runtime / "WindowLink.exe", "x64")
            (runtime / "WindowLink.python").write_text("python314.dll", encoding="ascii")
            nsis_options.append(f"/DONLINE={Path(__file__).with_name('online').resolve()}")
        else:
            for item in python.iterdir():
                if item.suffix.lower() in (".dll", ".exe") or item.name.startswith("LICENSE"):
                    shutil.copy2(item, runtime / item.name)
            shutil.copytree(python / "DLLs", runtime / "DLLs", ignore=ignore)
            shutil.copytree(python / "Lib", runtime / "Lib", ignore=ignore)
            bundled_site = runtime / "Lib" / "site-packages"
            shutil.copytree(site, bundled_site, ignore=ignore)
            clean_metadata(bundled_site)
        shutil.copytree(PROJECT / "windowlink", payload / "windowlink", ignore=ignore)
        copy_notices(PROJECT, payload / "windowlink" / "licenses")
        if args.online:
            compiler = args.makensis.resolve().parent
            notice = next(p for p in (compiler / "COPYING", compiler.parent / "COPYING") if p.is_file())
            shutil.copy2(notice, payload / "windowlink" / "licenses" / "NSIS-COPYING.txt")
        if not args.online:
            build_windows_launcher(payload, portable=True)
        verify_payload(payload)
        subprocess.run([str(args.makensis.resolve()), "/V2", "/INPUTCHARSET", "UTF8",
                        *nsis_options,
                        f"/DPAYLOAD={payload}", f"/DOUTPUT={output}", f"/DVERSION={args.version}",
                        str(Path(__file__).with_name("windows.nsi"))], check=True)
    print(output)


if __name__ == "__main__":
    main()
