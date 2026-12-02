"""Client-area geometry for proportional window resizing."""


def proportional_size(width, height, ratio, width_drives):
    if width_drives:
        width = max(1, width)
        return width, max(1, round(width / ratio))
    height = max(1, height)
    return max(1, round(height * ratio)), height


def matches_aspect(width, height, ratio):
    # A live resize must round one dimension to a whole pixel.
    return abs(width - height * ratio) <= max(1, ratio) / 2 + 0.01


def matches_viewport_aspect(width, height, ratio):
    # Native physical pixels and Qt logical pixels can each round independently.
    return abs(width - height * ratio) <= (1 + ratio) / 2 + 0.01


def windows_sizing_rect(proposed, current, client_size, edge, ratio, width_drives=None):
    left, top, right, bottom = proposed
    l0, t0, r0, b0 = current
    cw, ch = client_size
    border_w, border_h = r0 - l0 - cw, b0 - t0 - ch
    width, height = right - left - border_w, bottom - top - border_h
    if width_drives is None:
        if edge in (1, 2):
            width_drives = True
        elif edge in (3, 6):
            width_drives = False
        else:
            width_drives = abs(width - cw) >= abs(height - ch) * ratio
    width, height = proportional_size(width, height, ratio, width_drives)
    width += border_w
    height += border_h
    if edge in (1, 4, 7):
        left = right - width
    else:
        right = left + width
    if edge in (3, 4, 5):
        top = bottom - height
    else:
        bottom = top + height
    return (left, top, right, bottom), width_drives
