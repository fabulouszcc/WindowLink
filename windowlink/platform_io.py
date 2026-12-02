"""Window capture and discrete input for the interactive desktop."""
import ctypes
from ctypes import wintypes
import hashlib
import io
import os
import subprocess
import sys
import tempfile
import time

from . import aspect, keys
from .video import MAX_HEIGHT, MAX_WIDTH

from PIL import Image

IS_MAC = sys.platform == "darwin"
SYSTEM = "macOS" if IS_MAC else "Windows"
if IS_MAC:
    import objc
    import Quartz as q
    from . import mac_background, mac_capture
    from AppKit import NSApplicationActivateIgnoringOtherApps, NSRunningApplication

    application_services = ctypes.CDLL(
        "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
    application_services.AXIsProcessTrusted.argtypes = []
    application_services.AXIsProcessTrusted.restype = ctypes.c_bool
    application_services.AXUIElementCreateSystemWide.argtypes = []
    application_services.AXUIElementCreateSystemWide.restype = ctypes.c_void_p
    application_services.AXUIElementCopyElementAtPosition.argtypes = [
        ctypes.c_void_p, ctypes.c_float, ctypes.c_float, ctypes.POINTER(ctypes.c_void_p)]
    application_services.AXUIElementCopyElementAtPosition.restype = ctypes.c_int
    application_services.AXUIElementGetPid.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
    application_services.AXUIElementGetPid.restype = ctypes.c_int
    core_foundation = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    core_foundation.CFRelease.argtypes = [ctypes.c_void_p]
    core_foundation.CFRelease.restype = None
elif sys.platform == "win32":
    from . import win_background
    import win32api
    import win32con
    import win32gui
    import win32ui
    import win32process

    VIEWER_PROCESSES = set()
    user32 = ctypes.windll.user32
    user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
    user32.GetAncestor.restype = wintypes.HWND
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except OSError:
        pass


def set_mac_content_aspect(handle, size):
    view = objc.objc_object(c_void_p=handle)
    host_window = view.window()
    if host_window is not None:
        host_window.setContentAspectRatio_(size)


def constrain_windows_sizing(event, ratio, width_drives):
    rect = wintypes.RECT.from_address(event.lParam)
    proposed = rect.left, rect.top, rect.right, rect.bottom
    current = win32gui.GetWindowRect(event.hWnd)
    _, _, width, height = win32gui.GetClientRect(event.hWnd)
    bounds, width_drives = aspect.windows_sizing_rect(
        proposed, current, (width, height), event.wParam, ratio, width_drives)
    rect.left, rect.top, rect.right, rect.bottom = bounds
    return width_drives


def windows(window=None):
    if IS_MAC:
        scope = q.kCGWindowListOptionAll if window is None else q.kCGWindowListOptionIncludingWindow
        options = scope | q.kCGWindowListExcludeDesktopElements
        result = []
        for item in q.CGWindowListCopyWindowInfo(options, window or q.kCGNullWindowID) or []:
            bounds = item["kCGWindowBounds"]
            owner = item["kCGWindowOwnerPID"]
            title = item.get("kCGWindowName") or ""
            if owner == os.getpid() or bounds["Width"] < 64 or bounds["Height"] < 48:
                continue
            running = NSRunningApplication.runningApplicationWithProcessIdentifier_(owner)
            onscreen = item.get("kCGWindowIsOnscreen", False)
            layer = item["kCGWindowLayer"]
            if not running or (layer != 0 and not (title and onscreen and
                                                   running.activationPolicy() == 0)):
                continue
            if not title and not onscreen:
                continue
            app = running.localizedName() or item.get("kCGWindowOwnerName") or "macOS"
            url = running.bundleURL()
            result.append(dict(icon_path=str(url.path()) if url else "",
                               id=item["kCGWindowNumber"], owner=owner, app=str(app),
                               title=str(title or app)))
        return result

    result = []

    def add(hwnd, _):
        if window is not None and hwnd != window:
            return
        if not win32gui.IsWindowVisible(hwnd):
            return
        try:
            _, owner = win32process.GetWindowThreadProcessId(hwnd)
            if owner == os.getpid() or owner in VIEWER_PROCESSES:
                return
            title = win32gui.GetWindowText(hwnd)
            app = win32gui.GetClassName(hwnd)
            styles = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            if not title and (styles & win32con.WS_EX_TOOLWINDOW or
                              right - left < 64 or bottom - top < 48 or
                              win32gui.GetWindow(hwnd, win32con.GW_OWNER)):
                return
            result.append(dict(id=hwnd, owner=owner, app=app, title=title or app,
                               untitled=not bool(title)))
        except win32gui.error:
            # A window can disappear while EnumWindows is walking the desktop.
            return

    win32gui.EnumWindows(add, None)
    return result


def window_available(window):
    return bool(window and windows(window))


def window_owner(window):
    if IS_MAC:
        items = q.CGWindowListCopyWindowInfo(q.kCGWindowListOptionIncludingWindow, window)
        return items[0]["kCGWindowOwnerPID"] if items else None
    try:
        return win32process.GetWindowThreadProcessId(window)[1] or None
    except win32gui.error:
        return None


def icon_path(window):
    if IS_MAC:
        return window.get("icon_path", "")
    kernel = ctypes.windll.kernel32
    try:
        process = win32api.OpenProcess(0x1000, False, window["owner"])
    except Exception:
        return ""
    try:
        path = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(path))
        if kernel.QueryFullProcessImageNameW(ctypes.c_void_p(int(process)), 0, path,
                                             ctypes.byref(size)):
            return path.value
        return ""
    finally:
        process.Close()


def set_window_group(handle, host, app, title):
    if IS_MAC:
        return
    import pythoncom
    from win32com.propsys import propsys, pscon

    digest = hashlib.sha256(f"{host}/{app}".encode()).hexdigest()[:24]
    store = propsys.SHGetPropertyStoreForWindow(handle, propsys.IID_IPropertyStore)
    store.SetValue(pscon.PKEY_AppUserModel_RelaunchDisplayNameResource,
                   propsys.PROPVARIANTType(title, pythoncom.VT_LPWSTR))
    store.SetValue(pscon.PKEY_AppUserModel_ID,
                   propsys.PROPVARIANTType(f"WindowLink.Remote.{digest}", pythoncom.VT_LPWSTR))
    store.Commit()


def set_application_identity(app_id):
    set_id = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
    set_id.argtypes = (wintypes.LPCWSTR,)
    set_id.restype = ctypes.c_long
    set_id(app_id)


def input_allowed():
    return not IS_MAC or application_services.AXIsProcessTrusted()


def windows_frame_rect(window, full):
    rect = wintypes.RECT()
    result = ctypes.windll.dwmapi.DwmGetWindowAttribute(
        wintypes.HWND(window), 9, ctypes.byref(rect), ctypes.sizeof(rect))
    if result != 0:
        return full
    left, top, right, bottom = full
    visible = max(left, rect.left), max(top, rect.top), min(right, rect.right), min(bottom, rect.bottom)
    return visible if visible[0] < visible[2] and visible[1] < visible[3] else full


def capture_video(window):
    return capture(window, video=True)


def capture_nv12(window):
    return capture(window, video=True, nv12=IS_MAC)


def capture(window, *, video=False, nv12=False):
    if IS_MAC:
        if hasattr(mac_capture.sc, "SCScreenshotManager"):
            items = q.CGWindowListCopyWindowInfo(q.kCGWindowListOptionIncludingWindow, window)
            if not items:
                raise ValueError("窗口已关闭")
            return mac_capture.capture_session.capture(items[0], video=video, nv12=nv12)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "frame.png")
            subprocess.run(["/usr/sbin/screencapture", "-x", "-o", "-a", "-t", "png",
                            f"-l{window}", path], check=True, timeout=2,
                           capture_output=True)
            with Image.open(path) as frame:
                frame.load()
                return resize_rgb(frame) if video else jpeg(frame)
    if win32gui.IsIconic(window):
        raise OSError("请在 Windows 上恢复此窗口后查看画面")
    full = win32gui.GetWindowRect(window)
    visible = windows_frame_rect(window, full)
    frame = win_image(window, full, visible)
    candidate = win_background.ime_panel(window, visible)
    if candidate is not None:
        handle, rectangle = candidate
        try:
            panel = win_image(handle, rectangle, rectangle)
            x = max(0, min(rectangle[0] - visible[0], frame.width - panel.width))
            y = max(0, min(rectangle[1] - visible[1], frame.height - panel.height))
            frame.paste(panel, (x, y))
        except (OSError, ValueError, win32gui.error):
            pass  # The candidate panel can disappear mid-frame.
    return resize_rgb(frame) if video else jpeg(frame)


def win_image(window, full, visible):
    left, top, right, bottom = full
    width, height = right - left, bottom - top
    if width < 1 or height < 1 or width * height > 32_000_000:
        raise ValueError("窗口尺寸不可用")
    handle = win32gui.GetWindowDC(window)
    source = win32ui.CreateDCFromHandle(handle)
    memory = source.CreateCompatibleDC()
    bitmap = win32ui.CreateBitmap()
    try:
        bitmap.CreateCompatibleBitmap(source, width, height)
        memory.SelectObject(bitmap)
        if not ctypes.windll.user32.PrintWindow(ctypes.c_void_p(window),
                                                ctypes.c_void_p(memory.GetSafeHdc()), 2):
            raise OSError("应用不支持窗口捕获")
        frame = Image.frombytes("RGB", (width, height), bitmap.GetBitmapBits(True), "raw", "BGRX")
        crop = (visible[0] - left, visible[1] - top, visible[2] - left, visible[3] - top)
        return frame.crop(crop)
    finally:
        memory.DeleteDC()
        win32gui.DeleteObject(bitmap.GetHandle())
        win32gui.ReleaseDC(window, handle)


def resize_rgb(frame):
    if frame.width > MAX_WIDTH or frame.height > MAX_HEIGHT:
        frame.thumbnail((MAX_WIDTH, MAX_HEIGHT))
    return frame if frame.mode == "RGB" else frame.convert("RGB")


def jpeg(frame):
    output = io.BytesIO()
    resize_rgb(frame).save(output, "JPEG", quality=88, subsampling=0)
    return output.getvalue()


SPECIAL_KEYS = {"BackSpace", "Return", "Tab", "Escape", "Left", "Right", "Up", "Down", "Delete"}


def mac_element_pid(point):
    system = application_services.AXUIElementCreateSystemWide()
    if not system:
        return None
    element = ctypes.c_void_p()
    try:
        status = application_services.AXUIElementCopyElementAtPosition(
            system, point[0], point[1], ctypes.byref(element))
        if status != 0 or not element.value:
            return None
        pid = ctypes.c_int()
        if application_services.AXUIElementGetPid(element, ctypes.byref(pid)) == 0:
            return pid.value
        return None
    finally:
        if element.value:
            core_foundation.CFRelease(element)
        core_foundation.CFRelease(system)


def mac_window_at(point, target):
    options = q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements
    for item in q.CGWindowListCopyWindowInfo(options, q.kCGNullWindowID) or []:
        rect = item["kCGWindowBounds"]
        layer = item["kCGWindowLayer"]
        is_target = item["kCGWindowNumber"] == target
        if (item.get("kCGWindowAlpha", 1) > 0 and (is_target or 0 <= layer <= 3) and
                rect["X"] <= point[0] < rect["X"] + rect["Width"] and
                rect["Y"] <= point[1] < rect["Y"] + rect["Height"]):
            return item["kCGWindowNumber"]
    return None


def mac_popup_at(point, target, owner):
    """Accept a native menu over the shared window from that window's own app."""
    options = q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements
    popup = False
    for row in q.CGWindowListCopyWindowInfo(options, q.kCGNullWindowID) or ():
        rect = row["kCGWindowBounds"]
        if (row.get("kCGWindowAlpha", 1) <= 0 or
                not (rect["X"] <= point[0] < rect["X"] + rect["Width"] and
                     rect["Y"] <= point[1] < rect["Y"] + rect["Height"])):
            continue
        if row["kCGWindowNumber"] == target:
            return popup and row["kCGWindowOwnerPID"] == owner
        if row["kCGWindowLayer"] <= 3:
            return False
        if not popup:
            if row["kCGWindowOwnerPID"] != owner:
                return False
            popup = True
    return False


def mac_pointer(window, info, event, x, y):
    kind = event["kind"]
    right_click = event.get("right") is True
    direction = 1 if event.get("up") else -1
    double = event.get("double") is True
    pid = info["kCGWindowOwnerPID"]
    background = event.get("background") is True
    activate = kind == "click" and event.get("activate") is True and not background
    rect = info["kCGWindowBounds"]
    point = (rect["X"] + x * rect["Width"], rect["Y"] + y * rect["Height"])
    if background:
        return mac_background.pointer(info, point, kind, right_click, direction > 0, double)
    focused = mac_background.application_is_focused(pid)
    popup = focused and mac_popup_at(point, window, pid)
    if activate and not popup:
        info = activate_mac_window(window, info)
        rect = info["kCGWindowBounds"]
        point = (rect["X"] + x * rect["Width"], rect["Y"] + y * rect["Height"])
        focused = mac_background.application_is_focused(pid)
        popup = focused and mac_popup_at(point, window, pid)
    if not popup and (mac_window_at(point, window) != window or not focused or
                      mac_element_pid(point) not in (None, pid)):
        if activate:
            raise ValueError("Mac 窗口已激活，但点击位置仍被遮挡")
        mac_background.pointer(info, point, kind, right_click, direction > 0, double)
        return
    if kind == "scroll":
        action = q.CGEventCreateScrollWheelEvent(None, q.kCGScrollEventUnitLine, 1, direction * 3)
        q.CGEventSetLocation(action, point)
        q.CGEventPost(q.kCGHIDEventTap, action)
        return
    button = q.kCGMouseButtonRight if right_click else q.kCGMouseButtonLeft
    types = ((q.kCGEventRightMouseDown, q.kCGEventRightMouseUp) if right_click
             else (q.kCGEventLeftMouseDown, q.kCGEventLeftMouseUp))
    for event_type in types:
        action = q.CGEventCreateMouseEvent(None, event_type, point, button)
        q.CGEventSetIntegerValueField(action, q.kCGMouseEventClickState, 2 if double else 1)
        q.CGEventPost(q.kCGHIDEventTap, action)


def mac_focused_window(pid):
    options = q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements
    rows = q.CGWindowListCopyWindowInfo(options, q.kCGNullWindowID) or []
    return mac_background.focused_window(pid, rows)


def activate_mac_window(window, info):
    pid = info["kCGWindowOwnerPID"]
    if mac_focused_window(pid) != window:
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if app is None:
            raise ValueError("Mac 应用已关闭")
        ax = mac_background.ax
        try:
            application, target = mac_background.target_window(info)
        except ValueError:
            application = ax.AXUIElementCreateApplication(pid)
            target = None
        app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)
        ax.AXUIElementSetAttributeValue(application, "AXFrontmost", True)
        if target is not None:
            if mac_background.attribute(target, "AXMinimized"):
                ax.AXUIElementSetAttributeValue(target, "AXMinimized", False)
            ax.AXUIElementPerformAction(target, "AXRaise")
            ax.AXUIElementSetAttributeValue(target, "AXMain", True)
        deadline = time.monotonic() + 0.5
        while mac_focused_window(pid) != window:
            if time.monotonic() >= deadline:
                raise ValueError("Mac 未能激活目标窗口，请检查它所在的桌面或是否有弹窗")
            time.sleep(0.03)

    # Activation can restore or move a window. Map the click using its current bounds.
    rows = q.CGWindowListCopyWindowInfo(q.kCGWindowListOptionIncludingWindow, window)
    if not rows or rows[0]["kCGWindowOwnerPID"] != pid:
        raise ValueError("Mac 窗口已关闭")
    return rows[0]


def activate_windows_window(window):
    if win32gui.GetForegroundWindow() == window:
        return
    if win32gui.IsIconic(window):
        win32gui.ShowWindow(window, win32con.SW_RESTORE)
    foreground = win32gui.GetForegroundWindow()
    try:
        win32gui.SetForegroundWindow(window)
    except win32gui.error:
        pass
    if win32gui.GetForegroundWindow() == window or not foreground:
        return

    # The request worker has a different input queue from the foreground app.
    current = win32api.GetCurrentThreadId()
    front_thread, _ = win32process.GetWindowThreadProcessId(foreground)
    message = wintypes.MSG()
    user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)
    attached = current != front_thread and user32.AttachThreadInput(current, front_thread, True)
    try:
        if attached:
            win32gui.BringWindowToTop(window)
            win32gui.SetForegroundWindow(window)
    except win32gui.error:
        pass
    finally:
        if attached:
            user32.AttachThreadInput(current, front_thread, False)


def send_host_key(window, event):
    key, modifiers = keys.validate(event)
    switch = event.get("kind") == "switch_ime"
    if IS_MAC:
        rows = q.CGWindowListCopyWindowInfo(q.kCGWindowListOptionIncludingWindow, window)
        if not rows:
            raise ValueError("窗口已关闭")
        pid = rows[0]["kCGWindowOwnerPID"]
        if switch:
            activate_mac_window(window, rows[0])
        if mac_focused_window(pid) != window:
            raise ValueError("请先点击远程画面激活 Mac 窗口，再使用被控端输入法")
        flags = {"shift": q.kCGEventFlagMaskShift, "control": q.kCGEventFlagMaskControl,
                 "alt": q.kCGEventFlagMaskAlternate, "meta": q.kCGEventFlagMaskCommand}
        if switch:
            key, modifiers = "Space", {"control"}
        for pressed in (True, False):
            action = q.CGEventCreateKeyboardEvent(None, keys.MAC_KEYS[key], pressed)
            q.CGEventSetFlags(action, sum(flags[modifier] for modifier in modifiers))
            q.CGEventPost(q.kCGHIDEventTap, action)
        return
    if switch:
        activate_windows_window(window)
    deadline = time.monotonic() + 0.2
    while win32gui.GetForegroundWindow() != window and time.monotonic() < deadline:
        time.sleep(0.015)
    if win32gui.GetForegroundWindow() != window:
        raise ValueError("请先点击远程画面激活 Windows 窗口，再使用被控端输入法")
    win_background.note_ime(window)
    win_modifiers = {"shift": 0x10, "control": 0x11, "alt": 0x12, "meta": 0x5B}
    if switch:
        key, modifiers = "Space", {"meta"}
    chord = [vk for name, vk in win_modifiers.items() if name in modifiers]
    vk = keys.WIN_KEYS[key]
    extended = int(key in {"Left", "Right", "Up", "Down", "Home", "End", "PageUp", "PageDown", "Delete"})
    strokes = [(value, 0, 0) for value in chord] + [(vk, 0, extended), (vk, 0, extended | 2)]
    strokes.extend((value, 0, 2) for value in reversed(chord))
    send_windows_keys(strokes)


def send_input(window, event):
    kind = event.get("kind")
    background = event.get("background") is True
    if kind in {"host_key", "switch_ime"}:
        return send_host_key(window, event)
    if kind not in {"click", "scroll", "key", "text"}:
        raise ValueError("不支持的输入")
    keyboard = kind in {"key", "text"}
    if keyboard:
        key = event.get("key") if kind == "key" else event.get("text")
        if not isinstance(key, str):
            raise ValueError("输入格式无效")
        if kind == "key" and key not in SPECIAL_KEYS:
            if len(key) == 1 and key.isprintable():
                kind = "text"  # Accept clients sending the original single-character event.
            else:
                raise ValueError("不支持的按键")
        if kind == "text" and (not 1 <= len(key) <= 256 or not key.isprintable()):
            raise ValueError("文本过长或含有控制字符")
        units = key.encode("utf-16-le") if kind == "text" else b""
    else:
        x, y = float(event["x"]), float(event["y"])
        if not 0 <= x < 1 or not 0 <= y < 1:
            raise ValueError("坐标超出窗口")
        right_click = event.get("right") is True
        direction = 1 if event.get("up") else -1
    if IS_MAC:
        items = q.CGWindowListCopyWindowInfo(q.kCGWindowListOptionIncludingWindow, window)
        if not items:
            raise ValueError("窗口已关闭")
        item = items[0]
        pid = item["kCGWindowOwnerPID"]
        if keyboard:
            if background and (kind == "text" or key in {"BackSpace", "Delete"}):
                return mac_background.edit_text(item, kind, key)
            if mac_focused_window(pid) != window:
                if kind == "text":
                    return mac_background.edit_text(item, kind, key)
                mac_background.keyboard_target(item)
                if background:
                    raise ValueError("此编辑键需要前台操作")
            special = {"BackSpace": 51, "Return": 36, "Tab": 48, "Escape": 53,
                       "Left": 123, "Right": 124, "Down": 125, "Up": 126, "Delete": 117}
            for pressed in (True, False):
                action = q.CGEventCreateKeyboardEvent(None, special.get(key, 0), pressed)
                if kind == "text":
                    q.CGEventKeyboardSetUnicodeString(action, len(units) // 2, key)
                q.CGEventPostToPid(pid, action)
            return
        mac_pointer(window, item, event, x, y)
        return

    if keyboard:
        foreground = win32gui.GetForegroundWindow()

        special = {"BackSpace": 8, "Return": 13, "Tab": 9, "Escape": 27,
                   "Left": 37, "Up": 38, "Right": 39, "Down": 40, "Delete": 46}
        if background or foreground != window:
            return win_background.keyboard(window, kind, key, units, special)
        strokes = [(special[key], 0, 0)] if kind == "key" else [
            (0, int.from_bytes(units[index:index + 2], "little"), 4)
            for index in range(0, len(units), 2)
        ]
        send_windows_keys([(vk, scan, flags | released)
                           for vk, scan, flags in strokes for released in (0, 2)])
        return

    activate = kind == "click" and event.get("activate") is True and not background
    if activate:
        activate_windows_window(window)
    full = win32gui.GetWindowRect(window)
    left, top, right, bottom = windows_frame_rect(window, full)
    point = (int(left + x * (right - left)), int(top + y * (bottom - top)))
    if background:
        return win_background.pointer(window, point, kind, right_click,
                                      direction > 0, event.get("double") is True)
    hit = win32gui.WindowFromPoint(point)
    if activate and user32.GetAncestor(hit, 2) != window:
        raise ValueError("Windows 上点击位置仍被遮挡，请检查目标窗口前方是否有弹窗")
    if not activate and (user32.GetAncestor(hit, 2) != window or win32gui.GetForegroundWindow() != window):
        return win_background.pointer(window, point, kind, right_click,
                                      direction > 0, event.get("double") is True)
    win32api.SetCursorPos(point)
    if kind == "scroll":
        ctypes.windll.user32.mouse_event(0x0800, 0, 0, direction * 120, 0)
    else:
        down, up = (0x0008, 0x0010) if right_click else (0x0002, 0x0004)
        ctypes.windll.user32.mouse_event(down, 0, 0, 0, 0)
        ctypes.windll.user32.mouse_event(up, 0, 0, 0, 0)


def send_windows_keys(strokes):
    class Keyboard(ctypes.Structure):
        _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD),
                    ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("extra", ctypes.c_size_t)]

    class Mouse(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG),
                    ("data", wintypes.DWORD), ("flags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]

    class Payload(ctypes.Union):
        _fields_ = [("keyboard", Keyboard), ("mouse", Mouse)]

    class Input(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("payload", Payload)]

    events = (Input * len(strokes))(*(
        Input(1, Payload(keyboard=Keyboard(vk, scan, flags)))
        for vk, scan, flags in strokes
    ))
    if user32.SendInput(len(events), events, ctypes.sizeof(Input)) != len(events):
        raise OSError("Windows 拒绝输入，请确认共享窗口未以管理员权限运行")
