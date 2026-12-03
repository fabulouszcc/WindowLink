"""Install the platform lock into a freshly staged, private CPython runtime."""
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import sysconfig
import tempfile
from urllib.parse import urlsplit


def download(wheel, directory):
    url = urlsplit(wheel["url"])
    name = wheel["name"]
    if (url.scheme != "https" or url.hostname != "files.pythonhosted.org"
            or Path(name).name != name or not name.endswith(".whl")):
        raise ValueError(f"Invalid wheel entry: {name}")
    dest = directory / name
    curl = (Path(os.environ["SystemRoot"]) / "System32" / "curl.exe"
            if sys.platform == "win32" else "/usr/bin/curl")
    print(f"Downloading {name}", flush=True)
    command = [str(curl), "--fail", "--silent", "--show-error", "--location",
               "--proto", "=https", "--proto-redir", "=https", "--http1.1",
               "--connect-timeout", "20", "--max-time", "360",
               "--speed-time", "45", "--speed-limit", "1024",
               "--continue-at", "-", "--output", str(dest), wheel["url"]]
    for attempt in range(5):
        result = subprocess.run(command)
        if result.returncode == 0:
            break
        if attempt == 4 or result.returncode not in {5, 6, 7, 18, 28, 35, 52, 55, 56}:
            result.check_returncode()
        print(f"Retrying {name} from the last received byte", flush=True)
    with dest.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != wheel["sha256"]:
            raise ValueError(f"SHA-256 mismatch: {name}")
    return dest


def main():
    manifest = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="WindowLink-wheels-") as temp:
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            wheels = list(pool.map(lambda wheel: download(wheel, Path(temp)), manifest["wheels"]))
        pip_wheel, = (path for path in wheels if path.name.startswith("pip-"))
        sys.path.insert(0, str(pip_wheel))
        site = sysconfig.get_path("purelib")
        sys.argv = ["pip", "--isolated", "--disable-pip-version-check", "install",
                    "--no-index", "--no-deps", "--no-compile", "--target", site,
                    *(str(path) for path in wheels if path != pip_wheel)]
        runpy.run_module("pip", run_name="__main__")


if __name__ == "__main__":
    main()
