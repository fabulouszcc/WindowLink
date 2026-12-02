"""Visual components for the local WindowLink control panel."""
from PySide6.QtCore import QPointF, QRect, QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFrame, QHeaderView, QLabel, QListWidget, QScrollArea,
    QStackedWidget, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)


OVERVIEW, REMOTE, LOCAL, STREAMS, SETTINGS = range(5)
NAV_ITEMS = ("概览", "对方设备", "本机共享", "串流诊断", "设置")

STYLE = """
QWidget#dashboard { background: #1c181c; }
QWidget#dashboard QLabel, QWidget#dashboard QCheckBox { color: #f0e4e1; }
QFrame#toolbar, QFrame#rail { background: #292227; }
QFrame#toolbar { border-bottom: 1px solid #3d3139; }
QFrame#rail { border-right: 1px solid #3d3139; }
QLabel#brand { font-size: 18px; font-weight: bold; }
QToolButton { color: #ddc8ca; background: transparent; border: 1px solid transparent;
              border-radius: 13px; padding: 6px; font-size: 12px; }
QToolButton:hover { background: #3c3037; }
QToolButton:checked { color: #ffe5de; background: #533b48; font-weight: bold; }
QToolButton:focus { border-color: #e6a8ad; }
QLabel#pageTitle { font-size: 29px; font-weight: bold; }
QLabel#sectionTitle { font-size: 16px; font-weight: bold; }
QLabel#metric { font-size: 30px; font-weight: bold; color: #fff0e9; }
QLabel#caption, QLabel#empty, QLabel#status { color: #cbb7bd; }
QFrame[tile="true"], QFrame#windowList, QTableWidget {
    background: #2b2329; border: 1px solid #44363f; border-radius: 19px;
}
QFrame#heroTile { background: #503846; border-color: #714e5d; }
QFrame#quickActions { background: #282026; border: 1px solid #3b3039; border-radius: 21px; }
QFrame#footer { background: #211b20; border-top: 1px solid #3d3139; }
QLabel#empty { background: transparent; padding: 12px; }
QLineEdit, QPushButton { background: #362b33; color: #f0e0dd; border: 1px solid #4e3d48;
                         border-radius: 12px; padding: 7px 13px; min-height: 20px; }
QLineEdit { selection-background-color: #e2a8ae; selection-color: #35212e; }
QLineEdit:focus, QPushButton:focus { border-color: #e6a8ad; }
QLineEdit#windowSearch { border-radius: 17px; }
QPushButton:hover { border-color: #896274; background: #44333d; }
QPushButton:pressed { background: #513945; }
QPushButton#primary { color: #2e1c29; background: #eeb2b3; border-color: #eeb2b3; font-weight: bold; }
QPushButton#primary:hover, QPushButton#primary:focus { background: #ffcdca; border-color: #ffded7; }
QPushButton:disabled, QPushButton#primary:disabled { color: #a8959b; background: #2b242a; border-color: #42343d; }
QPushButton#revoke { color: #f4b4b2; }
QListWidget { background: #2b2329; color: #f1e1e0; border: none; outline: none; }
QListWidget::item { border-radius: 8px; }
QListWidget::item:hover { background: #3b2d36; }
QListWidget::item:selected { background: #513b48; color: #fff0e9; }
QListWidget:focus { border: 1px solid #885f71; }
QTableWidget { color: #f0e4e1; gridline-color: #493b44; }
QHeaderView { background: #342730; }
QHeaderView::section { background: #342730; color: #e4cdd0; border: none; padding: 9px; }
QTableCornerButton::section { background: #342730; border: none; }
QCheckBox:focus { color: #ffd6ca; }
"""


def tile(title, highlight=False):
    frame = QFrame()
    frame.setProperty("tile", True)
    if highlight:
        frame.setObjectName("heroTile")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(17, 14, 17, 14)
    layout.setSpacing(5)
    layout.addWidget(label(title, "sectionTitle"))
    return frame, layout


def overview():
    scroll = QScrollArea()
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setStyleSheet("QScrollArea, QWidget#overview {background: #1c181c;}")
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    page = QWidget()
    page.setObjectName("overview")
    layout = QVBoxLayout(page)
    layout.setContentsMargins(25, 19, 25, 23)
    layout.setSpacing(13)
    layout.addWidget(label("概览", "pageTitle"))
    scroll.setWidget(page)
    return scroll, layout


def label(text, name="", wrap=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(wrap)
    if name:
        widget.setObjectName(name)
    return widget


def page(title):
    widget = QWidget()
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(25, 19, 25, 19)
    layout.setSpacing(10)
    layout.addWidget(label(title, "pageTitle"))
    layout.addSpacing(3)
    return widget, layout


def nav_icon(index):
    pixmap = QPixmap(44, 44)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor("#e9c6ca"), 1.6, Qt.PenStyle.SolidLine,
               Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    if index == OVERVIEW:
        painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in ((2, 10), (11, 3), (20, 10))]))
        painter.drawRoundedRect(5, 9, 12, 10, 1, 1)
    elif index == REMOTE:
        painter.drawRoundedRect(2, 3, 17, 12, 2, 2)
        painter.drawLine(11, 15, 11, 18)
        painter.drawLine(7, 18, 15, 18)
    elif index == LOCAL:
        painter.drawRoundedRect(2, 8, 12, 11, 2, 2)
        painter.drawLine(7, 4, 18, 4)
        painter.drawLine(18, 4, 18, 14)
    elif index == STREAMS:
        points = [(2, 13), (6, 13), (9, 5), (13, 17), (16, 10), (20, 10)]
        painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in points]))
    else:
        for y, x in ((5, 8), (11, 14), (17, 10)):
            painter.drawLine(3, y, 19, y)
            painter.drawLine(x, y - 2, x, y + 2)
    painter.end()
    return QIcon(pixmap)


class WindowRow(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(80, max(46, 2 * option.fontMetrics.height() + 10))

    def paint(self, painter, option, index):
        info = QStyleOptionViewItem(option)
        self.initStyleOption(info, index)
        icon, title = QIcon(info.icon), info.text
        info.icon, info.text = QIcon(), ""
        style = info.widget.style() if info.widget else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, info, painter, info.widget)
        bounds = info.rect.adjusted(10, 2, -10, -2)
        if not icon.isNull():
            side = 30
            icon.paint(painter, QRect(bounds.x(), bounds.center().y() - side // 2, side, side))
            bounds.setLeft(bounds.x() + side + 10)
        app_name = (index.data(Qt.ItemDataRole.UserRole) or {}).get("app", "")
        selected = bool(info.state & QStyle.StateFlag.State_Selected)
        painter.save()
        painter.setFont(info.font)
        painter.setPen(QColor("#fff1e9" if selected else "#f0e1e1"))
        flags = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        title_height = info.fontMetrics.height()
        title_rect = QRect(bounds)
        if app_name and app_name.casefold() != title.casefold():
            title_rect.setHeight(title_height)
            title_rect.moveTop(bounds.center().y() - title_height + 1)
        painter.drawText(title_rect, flags, info.fontMetrics.elidedText(title, Qt.TextElideMode.ElideRight, bounds.width()))
        if title_rect != bounds:
            font = painter.font()
            if font.pointSizeF() > 0:
                font.setPointSizeF(max(8.0, font.pointSizeF() - 1.0))
            painter.setFont(font)
            painter.setPen(QColor("#f0c9cc" if selected else "#cbb7bd"))
            bounds.setTop(title_rect.bottom() + 1)
            painter.drawText(bounds, flags, QFontMetrics(font).elidedText(app_name, Qt.TextElideMode.ElideRight, bounds.width()))
        painter.restore()


class WindowList(QFrame):
    def __init__(self, empty_text):
        super().__init__()
        self.setObjectName("windowList")
        box = QVBoxLayout(self)
        box.setContentsMargins(4, 4, 4, 4)
        self.stack = QStackedWidget()
        self.list = QListWidget()
        self.list.setItemDelegate(WindowRow(self.list))
        self.list.setUniformItemSizes(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.empty = label(empty_text, "empty", True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.stack.addWidget(self.empty)
        self.stack.addWidget(self.list)
        box.addWidget(self.stack)

    def show_rows(self, available, empty_text=None):
        if empty_text is not None:
            self.empty.setText(empty_text)
        self.stack.setCurrentWidget(self.list if available else self.empty)


class StreamsTable(QTableWidget):
    def __init__(self):
        super().__init__(0, 5)
        self.setHorizontalHeaderLabels(["远端窗口", "编码", "实际帧率", "画面码率", "单帧处理"])
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.verticalHeader().hide()
        self.setShowGrid(False)
        header = self.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, 5):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.verticalHeader().setDefaultSectionSize(36)

    def show_streams(self, views):
        self.setRowCount(len(views))
        for row, view in enumerate(views):
            values = [view.windowTitle(), view.frame_codec, "等待画面", "—", "—"]
            details = None
            if view.last_frame_ms is not None:
                timing = "主机" if view.stream_available else "请求"
                values[2:] = [f"{view.frames_per_second()} FPS", f"{view.video_mbps():.2f} Mbps",
                              f"{timing} {view.last_frame_ms} ms"]
                if view.frame_timing is not None:
                    queue, capture, encode = view.frame_timing
                    details = (f"等待 {queue:.1f} ms · 采集 {capture:.1f} ms" if view.frame_codec == "JPEG"
                               else f"等待 {queue:.1f} ms · 采集 {capture:.1f} ms · 编码 {encode:.1f} ms")
                    if view.frame_codec == "JPEG":
                        details += "（包含 JPEG 压缩）"
            for column, value in enumerate(values):
                cell = self.item(row, column)
                if cell is None:
                    cell = QTableWidgetItem()
                    self.setItem(row, column, cell)
                if value != cell.text():
                    cell.setText(value)
                tooltip = details if column == 4 and details else value
                if tooltip != cell.toolTip():
                    cell.setToolTip(tooltip)
