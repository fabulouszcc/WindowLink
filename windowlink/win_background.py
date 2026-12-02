"""Deliver client-area input in window coordinates without moving the system mouse."""
import ctypes
import time
from collections import OrderedDict
from ctypes import wintypes

import win32con as wc
import win32gui
import win32process


clicked_targets = OrderedDict()


def packed(x, y):
    return (x & 0xFFFF) | ((y & 0xFFFF) << 16)


def pointer(window, point, kind, right, up, double):
    target = window
    while True:
        x, y = win32gui.ScreenToClient(target, point)
        left, top, end_x, end_y = win32gui.GetClientRect(target)
        if not (left <= x < end_x and top <= y < end_y):
            raise ValueError("后台操作仅支持窗口内容区域")
        child = win32gui.ChildWindowFromPointEx(target, (x, y), 7)
        if not child or child == target:
            break
        target = child
    if target != window and not win32gui.IsChild(window, target):
        raise ValueError("目标子窗口已变化")
    if kind == "scroll":
        win32gui.PostMessage(target, wc.WM_MOUSEWHEEL, packed(0, 120 if up else -120),
                             packed(*point))
        return
    if right:
        down, up_msg, flag = wc.WM_RBUTTONDOWN, wc.WM_RBUTTONUP, wc.MK_RBUTTON
        double_msg = wc.WM_RBUTTONDBLCLK
    else:
        down, up_msg, flag = wc.WM_LBUTTONDOWN, wc.WM_LBUTTONUP, wc.MK_LBUTTON
        double_msg = wc.WM_LBUTTONDBLCLK
    pos = packed(x, y)
    win32gui.PostMessage(target, wc.WM_MOUSEMOVE, 0, pos)
    win32gui.PostMessage(target, double_msg if double else down, flag, pos)
    win32gui.PostMessage(target, up_msg, 0, pos)
    if not right:
        clicked_targets[window] = target, win32process.GetWindowThreadProcessId(window)
        clicked_targets.move_to_end(window)
        if len(clicked_targets) > 32:
            clicked_targets.popitem(last=False)


class GUIThreadInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("active", wintypes.HWND), ("focus", wintypes.HWND),
                ("capture", wintypes.HWND), ("menu", wintypes.HWND),
                ("move", wintypes.HWND), ("caret", wintypes.HWND), ("rect", wintypes.RECT)]


def keyboard(window, kind, key, units, special):
    thread, pid = win32process.GetWindowThreadProcessId(window)
    info = GUIThreadInfo()
    info.size = ctypes.sizeof(info)
    focused = None
    if ctypes.windll.user32.GetGUIThreadInfo(thread, ctypes.byref(info)) and info.focus:
        if info.focus == window or win32gui.IsChild(window, info.focus):
            focused = info.focus
    remembered = clicked_targets.get(window)
    if remembered and remembered[1] == (thread, pid):
        child = remembered[0]
        if child != window and win32gui.IsChild(window, child) and win32gui.IsWindowEnabled(child):
            if not focused or focused == window or not win32gui.IsChild(child, focused):
                focused = child
        elif child == window and focused is None:
            focused = window
    if focused is None:
        raise ValueError("请先点击后台窗口的编辑框")
    if kind == "text":
        for i in range(0, len(units), 2):
            win32gui.PostMessage(focused, wc.WM_CHAR, int.from_bytes(units[i:i+2], "little"), 1)
    else:
        vk = special[key]
        scan = ctypes.windll.user32.MapVirtualKeyW(vk, 0)
        bits = 1 | (scan << 16)
        win32gui.PostMessage(focused, wc.WM_KEYDOWN, vk, bits)
        win32gui.PostMessage(focused, wc.WM_KEYUP, vk, bits | (3 << 30))


_ime_target = None


def note_ime(window):
    global _ime_target
    _ime_target = window, time.monotonic() + 30


def ime_panel(window, bounds):
    target = _ime_target
    if not target or target[0] != window or target[1] <= time.monotonic():
        return None
    if win32gui.GetForegroundWindow() != window:
        return None

    # Microsoft IMEs and common TSF implementations use dedicated candidate classes.
    classes = {"microsoft.ime.uimanager.candidatewindow.host", "microsoft.ime.candidatewindow",
               "imecandidatewindow", "mscanduiwindow", "msctfime候选窗"}
    matches = []

    def inspect(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return
        try:
            if win32gui.GetClassName(hwnd).casefold() not in classes:
                return
            box = win32gui.GetWindowRect(hwnd)
            left, top, right, bottom = box
            if (25 <= right - left <= 1000 and 15 <= bottom - top <= 600
                    and bounds[0] - 20 <= left <= bounds[2]
                    and bounds[1] - 20 <= top <= bounds[3] + 60):
                matches.append((hwnd, box))
        except win32gui.error:
            return
    win32gui.EnumWindows(inspect, None)
    return matches[0] if matches else None
