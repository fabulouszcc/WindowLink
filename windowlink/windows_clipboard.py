"""Read and write Windows clipboard data without delayed OLE image conversion."""
import ctypes
import io
import struct

from PIL import Image
import pywintypes
import win32clipboard as native
import win32con
from PySide6.QtGui import QImage

from . import clipboard

PNG = native.RegisterClipboardFormat("PNG")
MARKER = native.RegisterClipboardFormat("WindowLink.RemoteClipboard")
CF_DIBV5 = 17


def change_count():
    return ctypes.windll.user32.GetClipboardSequenceNumber()


def read():
    native.OpenClipboard()
    try:
        if native.IsClipboardFormatAvailable(MARKER):
            return False, None
        for format_id in (PNG, CF_DIBV5, win32con.CF_DIB):
            if native.IsClipboardFormatAvailable(format_id):
                data = native.GetClipboardData(format_id)
                if isinstance(data, bytes) and len(data) <= clipboard.MAX_PIXELS * 4 + 4096:
                    return format_id, data
        if native.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT) and not native.IsClipboardFormatAvailable(win32con.CF_HDROP):
            return win32con.CF_UNICODETEXT, native.GetClipboardData(win32con.CF_UNICODETEXT)
        return None, None
    finally:
        native.CloseClipboard()


def bitmap_png(data):
    try:
        with Image.open(io.BytesIO(data), formats=("DIB",)) as image:
            if not 0 < image.width * image.height <= clipboard.MAX_PIXELS:
                return None
            output = io.BytesIO()
            image.save(output, "PNG")
            return output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


def write(hwnd, item):
    if item.kind == clipboard.PNG:
        image = QImage.fromData(item.data, "PNG")
        if image.isNull():
            return
        image = image.convertToFormat(QImage.Format.Format_ARGB32)
        pixels = bytes(image.constBits())
        header = bytearray(124)
        struct.pack_into("<IiiHHII", header, 0, len(header), image.width(), -image.height(), 1, 32, 3, len(pixels))
        struct.pack_into("<IIIII", header, 40, 0x00ff0000, 0x0000ff00, 0x000000ff, 0xff000000, 0x73524742)
        struct.pack_into("<I", header, 108, 4)
        entries = ((PNG, item.data), (CF_DIBV5, bytes(header) + pixels))
    else:
        entries = ((win32con.CF_UNICODETEXT, item.data.decode("utf-8")),)
    native.OpenClipboard(hwnd)
    try:
        native.EmptyClipboard()
        native.SetClipboardData(MARKER, b"1\0")
        for fmt, value in entries:
            native.SetClipboardData(fmt, value)
    finally:
        native.CloseClipboard()
