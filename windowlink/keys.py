"""Platform key codes for key presses that go through the host's input method."""

_MAC_LETTERS = (0, 11, 8, 2, 14, 3, 5, 4, 34, 38, 40, 37, 46,
                45, 31, 35, 12, 15, 1, 17, 32, 9, 13, 7, 16, 6)
_MAC_DIGITS = (29, 18, 19, 20, 21, 23, 22, 26, 28, 25)
MAC_KEYS = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", _MAC_LETTERS + _MAC_DIGITS))
WIN_KEYS = {key: ord(key) for key in MAC_KEYS}

# Shifted symbols use the same base key. Modifiers are sent independently.
for base, shifted, mac, win in (
    ("-", "_", 27, 0xBD), ("=", "+", 24, 0xBB), ("[", "{", 33, 0xDB),
    ("]", "}", 30, 0xDD), ("\\", "|", 42, 0xDC), (";", ":", 41, 0xBA),
    ("'", '"', 39, 0xDE), (",", "<", 43, 0xBC), (".", ">", 47, 0xBE),
    ("/", "?", 44, 0xBF), ("`", "~", 50, 0xC0),
):
    MAC_KEYS.update({base: mac, shifted: mac})
    WIN_KEYS.update({base: win, shifted: win})
for digit, symbol in zip("1234567890", "!@#$%^&*()"):
    MAC_KEYS[symbol] = MAC_KEYS[digit]
    WIN_KEYS[symbol] = WIN_KEYS[digit]
for name, mac, win in (
    ("Space", 49, 32), ("Return", 36, 13), ("BackSpace", 51, 8), ("Tab", 48, 9),
    ("Escape", 53, 27), ("Left", 123, 37), ("Right", 124, 39),
    ("Up", 126, 38), ("Down", 125, 40), ("Delete", 117, 46),
    ("Home", 115, 36), ("End", 119, 35), ("PageUp", 116, 33), ("PageDown", 121, 34),
):
    MAC_KEYS[name] = mac
    WIN_KEYS[name] = win
for index, mac in enumerate((122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111), 1):
    MAC_KEYS[f"F{index}"] = mac
    WIN_KEYS[f"F{index}"] = 0x6F + index

MODIFIERS = {"shift", "control", "alt", "meta"}


def validate(event):
    key = event.get("key")
    modifiers = event.get("modifiers", [])
    if (not isinstance(key, str) or key not in MAC_KEYS or not isinstance(modifiers, list)
            or len(modifiers) > 4
            or any(not isinstance(modifier, str) or modifier not in MODIFIERS for modifier in modifiers)):
        raise ValueError("不支持的远程按键")
    return key, set(modifiers)
