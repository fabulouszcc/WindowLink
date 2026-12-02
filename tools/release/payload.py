"""Remove installer provenance and check the staged payload before packaging."""
import csv
import io
import os
import re
import shutil
from pathlib import Path, PurePosixPath, PureWindowsPath

STATE_FILES = {"identity.pem", "trusted.json", "connections.json", "desktop.lock",
               ".env", "id_rsa", "id_ed25519"}
PRIVATE_KEY = re.compile(rb"(?m)^-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----\r?\n[A-Za-z0-9+/=]{24,}")
TOKEN = re.compile(rb"\b(?:gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{60,})\b")
BUILD_PATH = re.compile(rb"(?:/Users/|[A-Za-z]:[\\/]Users[\\/])[^\\/\s\x00\r\n:]+[\\/]", re.I)


def copy_notices(project, destination):
    destination.mkdir(parents=True, exist_ok=True)
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        shutil.copy2(project / name, destination / name)


def clean_metadata(site):
    for directory in site.glob("*.dist-info"):
        (directory / "direct_url.json").unlink(missing_ok=True)
        record = directory / "RECORD"
        if not record.is_file():
            continue
        with record.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.reader(stream))
        with record.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            for row in rows:
                if not row:
                    continue
                path = PurePosixPath(row[0].replace("\\", "/"))
                if (PureWindowsPath(row[0]).anchor or path.anchor or ".." in path.parts or
                        not (site / path).is_file()):
                    continue
                writer.writerow(row)


def verify_payload(root):
    paths = [str(Path.home()), str(root.resolve()), str(Path.cwd())]
    prefixes = [prefix.encode(encoding).lower()
                for path in paths if len(path) > 4
                for prefix in {path, path.replace("\\", "/")}
                for encoding in ("utf-8", "utf-16le")]
    resolved_root = root.resolve()
    for directory, subdirectories, filenames in os.walk(root):
        for name in subdirectories + filenames:
            path = Path(directory) / name
            if path.is_symlink():
                target = path.readlink()
                if target.is_absolute() or not path.resolve().is_relative_to(resolved_root):
                    raise ValueError(f"External link in payload: {path.relative_to(root)}")
                continue
            if name.casefold() in STATE_FILES or path.suffix == ".pyc":
                raise ValueError(f"Unexpected local file: {path.relative_to(root)}")
            if name in subdirectories:
                continue
            first_party = "windowlink" in path.relative_to(root).parts
            with path.open("rb") as stream:
                tail = b""
                while chunk := stream.read(1024 * 1024):
                    data = tail + chunk
                    lower = data.lower()
                    if (any(prefix in lower for prefix in prefixes)
                            or (first_party and BUILD_PATH.search(data)
                                and path.suffix in {".py", ".json", ".txt", ".plist"})
                            or PRIVATE_KEY.search(data) or TOKEN.search(data)):
                        raise ValueError(f"Local path or credential marker: {path.relative_to(root)}")
                    tail = data[-256:]
