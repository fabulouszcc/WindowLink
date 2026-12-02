"""Address controls in a specific window through macOS Accessibility."""
from collections import OrderedDict

import ApplicationServices as ax


EDITORS = {"AXTextField", "AXTextArea", "AXComboBox", "AXSearchField"}
editors = OrderedDict()


def attribute(element, name):
    status, value = ax.AXUIElementCopyAttributeValue(element, name, None)
    return value if status == 0 else None


def bounds(element):
    position = attribute(element, "AXPosition")
    size = attribute(element, "AXSize")
    if position and size:
        ok_point, p = ax.AXValueGetValue(position, ax.kAXValueCGPointType, None)
        ok_size, s = ax.AXValueGetValue(size, ax.kAXValueCGSizeType, None)
        if ok_point and ok_size:
            return p.x, p.y, s.width, s.height
    return None


def target_window(info):
    app = ax.AXUIElementCreateApplication(info["kCGWindowOwnerPID"])
    ax.AXUIElementSetMessagingTimeout(app, 0.2)
    # Chromium enables native accessibility when a client asks for AXRole.
    attribute(app, "AXRole")
    rect = info["kCGWindowBounds"]
    geometry = [rect[key] for key in ("X", "Y", "Width", "Height")]
    windows = attribute(app, "AXWindows") or ()
    matches = []
    for window in windows:
        frame = bounds(window)
        if frame and all(abs(a - b) <= 2 for a, b in zip(frame, geometry)):
            matches.append(window)
    if len(matches) != 1:
        title = info.get("kCGWindowName")
        if title:
            matches = [w for w in (matches or windows) if attribute(w, "AXTitle") == title]
    if len(matches) != 1:
        raise ValueError("无法定位此应用的后台窗口，请在 Mac 上显示该窗口")
    return app, matches[0]


def element_path(window, point):
    # Descend only through containers covering the point. Some AXGroup nodes
    # have no geometry of their own.
    stack = [(window, ())]
    budget = 256
    while stack and budget:
        element, parents = stack.pop()
        budget -= 1
        if len(parents) > 20:
            continue
        role = attribute(element, "AXRole")
        frame = bounds(element)
        inside = False
        if frame:
            x, y, w, h = frame
            inside = x <= point[0] < x + w and y <= point[1] < y + h
            if not inside and role not in {"AXGroup", "AXWebArea", "AXScrollArea"}:
                continue
        path = parents + (element,)
        children = attribute(element, "AXChildren") or attribute(element, "AXVisibleChildren") or ()
        if inside and element != window:
            yield path
        stack.extend((child, path) for child in reversed(children[:budget]))


def pointer(info, point, kind, right, up, double):
    app, window = target_window(info)
    nodes = []
    status, hit = ax.AXUIElementCopyElementAtPosition(app, *point, None)
    if status == 0 and hit != window and belongs_to_window(hit, window):
        nodes.append(hit)
    for path in sorted(element_path(window, point), key=len, reverse=True):
        if path[-1] not in nodes:
            nodes.append(path[-1])
    action = ("AXScrollUpByPage" if up else "AXScrollDownByPage") if kind == "scroll" else (
        "AXShowMenu" if right else ("AXOpen" if double else "AXPress"))
    for element in nodes:
        if attribute(element, "AXEnabled") is False:
            continue
        if kind == "click" and not right and attribute(element, "AXRole") in EDITORS:
            if writable(element, "AXValue") or writable(element, "AXSelectedText"):
                identity = window_identity(info)
                editors[identity] = element
                editors.move_to_end(identity)
                if len(editors) > 32:
                    editors.popitem(last=False)
                if application_is_focused(identity[0]) and attribute(window, "AXFocused") is True:
                    ax.AXUIElementSetAttributeValue(element, "AXFocused", True)
                return
        status, actions = ax.AXUIElementCopyActionNames(element, None)
        if status == 0 and action in (actions or ()):
            if ax.AXUIElementPerformAction(element, action) == 0:
                return
        if kind == "scroll" and attribute(element, "AXRole") == "AXScrollArea":
            bar = attribute(element, "AXVerticalScrollBar")
            if bar and ax.AXUIElementPerformAction(bar, "AXDecrement" if up else "AXIncrement") == 0:
                return
    raise ValueError("此控件没有公开对应的后台操作，可关闭「后台控制」后使用前台操作")


def window_identity(info):
    return info["kCGWindowOwnerPID"], info["kCGWindowNumber"]


def belongs_to_window(element, window):
    if element is not None and attribute(element, "AXWindow") == window:
        return True
    for _ in range(24):
        if element is None:
            return False
        if element == window:
            return True
        element = attribute(element, "AXParent")
    return False


def writable(element, name):
    status, allowed = ax.AXUIElementIsAttributeSettable(element, name, None)
    return status == 0 and allowed


def keyboard_target(info):
    app, window = target_window(info)
    remembered = editors.get(window_identity(info))
    if belongs_to_window(remembered, window) and attribute(remembered, "AXEnabled") is not False:
        return remembered
    focused = attribute(app, "AXFocusedUIElement")
    if not belongs_to_window(focused, window) or attribute(focused, "AXRole") not in EDITORS:
        raise ValueError("请先点击目标窗口中的后台编辑框")
    return focused


def edit_text(info, kind, key):
    editor = keyboard_target(info)
    selected = attribute(editor, "AXSelectedTextRange")
    position = ax.AXValueGetValue(selected, ax.kAXValueCFRangeType, None)[1] if selected else None
    value = attribute(editor, "AXValue")
    if kind == "text" and position is not None and writable(editor, "AXSelectedText"):
        if ax.AXUIElementSetAttributeValue(editor, "AXSelectedText", key) == 0:
            return
    if not isinstance(value, str) or not writable(editor, "AXValue"):
        raise ValueError("此编辑框不接受后台文本，请关闭「后台控制」后输入")
    raw = value.encode("utf-16-le")
    size = len(raw) // 2
    start, length = position if position is not None else (size, 0)
    if not 0 <= start <= start + length <= size:
        raise ValueError("编辑框的选区已变化，请重新点击后输入")
    before = raw[:start * 2].decode("utf-16-le")
    after = raw[(start + length) * 2:].decode("utf-16-le")
    if kind == "key":
        if key == "BackSpace" and not length:
            before = before[:-1]
        elif key == "Delete" and not length:
            after = after[1:]
        elif key not in {"BackSpace", "Delete"}:
            raise ValueError("此编辑键需要前台操作")
        key = ""
    if ax.AXUIElementSetAttributeValue(editor, "AXValue", before + key + after) != 0:
        raise ValueError("无法写入后台编辑框")
    if position is not None:
        caret = len((before + key).encode("utf-16-le")) // 2
        cursor = ax.AXValueCreate(ax.kAXValueCFRangeType, (caret, 0))
        ax.AXUIElementSetAttributeValue(editor, "AXSelectedTextRange", cursor)


def focused_application_pid():
    application = attribute(ax.AXUIElementCreateSystemWide(), "AXFocusedApplication")
    if application is not None:
        status, pid = ax.AXUIElementGetPid(application, None)
        if status == 0:
            return pid
    return None


def application_is_focused(pid):
    focused = focused_application_pid()
    if focused is not None:
        return focused == pid
    # The system-wide query can fail while the app still reports AXFrontmost.
    app = ax.AXUIElementCreateApplication(pid)
    ax.AXUIElementSetMessagingTimeout(app, 0.15)
    return attribute(app, "AXFrontmost") is True


def focused_window(pid, rows):
    if not application_is_focused(pid):
        return None
    windows = [row for row in rows if row["kCGWindowOwnerPID"] == pid and row["kCGWindowLayer"] == 0]
    app = ax.AXUIElementCreateApplication(pid)
    ax.AXUIElementSetMessagingTimeout(app, 0.15)
    focused = attribute(app, "AXFocusedWindow")
    frame = bounds(focused) if focused is not None else None
    if frame is not None:
        for row in windows:
            box = row["kCGWindowBounds"]
            if all(abs(value - box[axis]) <= 2 for value, axis in zip(frame, ("X", "Y", "Width", "Height"))):
                return row["kCGWindowNumber"]
    return windows[0]["kCGWindowNumber"] if len(windows) == 1 else None
