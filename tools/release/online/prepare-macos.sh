#!/bin/sh
# The signed app passes its version-specific runtime directory as the only argument.
set -eu
umask 077
online=$(dirname "$0")
lock="$online/macos-arm64.json"
target=$1
if [ -f "$target/.ready" ]; then exit 0; fi
mkdir -p "$(dirname "$target")"
work=$(/usr/bin/mktemp -d "$(dirname "$target")/.install.XXXXXXXX")
trap '/bin/rm -rf "$work"' EXIT
url=$(/usr/bin/plutil -extract runtime.url raw -o - "$lock")
digest=$(/usr/bin/plutil -extract runtime.sha256 raw -o - "$lock")
/usr/bin/curl -fsSL --proto '=https' --proto-redir '=https' --retry 3 --connect-timeout 20 --max-time 900 "$url" -o "$work/runtime.tar.gz"
actual=$(/usr/bin/shasum -a 256 "$work/runtime.tar.gz")
[ "${actual%% *}" = "$digest" ] || { echo "CPython SHA-256 mismatch" >&2; exit 1; }
/usr/bin/tar -xzf "$work/runtime.tar.gz" -C "$work"
python="$work/python/bin/python3"
"$python" -I -B "$online/install_wheels.py" "$lock"
"$python" -I -B -c 'import av, Quartz, ScreenCaptureKit, cryptography, zstandard; from PIL import Image; from PySide6 import QtWidgets'
touch "$work/python/.ready"
# Another copy of the app can finish the same download first.
"$python" -I -B -c '
import os, pathlib, sys
try:
    os.rename(sys.argv[1], sys.argv[2])
except OSError:
    if not (pathlib.Path(sys.argv[2]) / ".ready").is_file():
        raise
' "$work/python" "$target"
