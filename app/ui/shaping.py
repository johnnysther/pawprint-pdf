"""Fill and opacity settings for shapes, and the tools that float above the selected shape. Loaded on first use."""
from PySide6.QtCore import QEvent, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QDoubleSpinBox, QFormLayout, QMenu, QSpinBox

from .. import shapes
from ..engine import Ink
from . import theme
from .main import Color, Picks, Tool
from .view import area
from .widgets import by_line, label

KINDS = (("자유롭게 그리기", ""), ("직선", "line"), ("화살표", "arrow"), ("꺾은선", "path"), ("곡선", "curve"), ("사각형", "rect"), ("타원", "oval"), ("다각형", "poly"),
         ("구름 모양 사각형", "cloud"), ("구름 모양 다각형", "cloudpoly"))
COLORS = (("빨강", "#d92d20"), ("파랑", "#1f3fae"), ("검정", "#000000"), ("초록", "#0b7a4b"), ("노랑", "#ffd400"))
FILLS = [c for _, c in COLORS if c != "#0b7a4b"]
DRAG = "Shift를 누른 채 드래그하면 직선·정사각형·원을 그릴 수 있습니다."
CLICK = "꼭짓점을 차례로 클릭하세요. 두 번 클릭하거나 시작점을 다시 클릭하면 도형이 완성됩니다. 취소하려면 Esc를 누르세요."


def settings(lay, now, put, can_fill=True, can_fade=True):
    """Fill color and opacity. now(name) returns the current value and put(name=value) changes it. Returns a function that hides and shows the fill."""
    head, fill = label("채우기", "group"), Color(FILLS, now("fill"), lambda c: put(fill=c), "채우기 없음")
    warn = label("도형으로 덮은 내용은 저장한 파일에 남습니다. 내용을 삭제하려면 '가리기'를 사용하세요.", "sub", True)
    fade = QSpinBox(minimum=10, maximum=100, singleStep=10, value=round(now("alpha") * 100), suffix="%")
    fade.setAccessibleName("불투명도")
    fade.valueChanged.connect(lambda v: put(alpha=v / 100))
    f = QFormLayout()
    if can_fade:
        f.addRow("불투명도", fade)
        lay.addLayout(f)
    for w in (head, fill, warn):
        lay.addWidget(w)

    def show(on):
        for w in (head, fill, warn):
            w.setVisible(on)
    show(can_fill)
    return show


def pen_settings(win, lay, shape, hint):
    """Add shape settings to the pen tool's task panel. shape is the box for choosing the shape and hint is the notice below."""
    st = win.view.pen
    show = settings(lay, st.get, lambda **k: st.update(k))

    def turn(*_):
        if win.view._corners:  # keep the shape kind from changing partway through drawing
            win.view._corners.clear()
        show(st["kind"] in shapes.CLOSED)
        hint.setText(by_line(CLICK if st["kind"] in shapes.CLICKED else DRAG))
    shape.currentIndexChanged.connect(turn)
    turn()


def ink_settings(win, lay, ms):
    """Settings added to the selected shape's task panel."""
    v = win.view
    if any(m.label for m in ms):
        size = QDoubleSpinBox(minimum=4, maximum=200, decimals=0, value=next(m.size for m in ms if m.label), suffix=" pt")
        size.setAccessibleName("텍스트 크기")
        size.valueChanged.connect(lambda n: v.update_selected(size=n))
        f = QFormLayout()
        f.addRow("텍스트 크기", size)
        lay.addLayout(f)
    settings(lay, lambda k: getattr(ms[0], k), lambda **k: v.update_selected(**k), any(map(shapes.joined, ms)), not any(m.marker for m in ms))


def dot(color, on=False):
    """Color dot placed on the bar."""
    k = 3
    pm = QPixmap(18 * k, 18 * k)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(k, k)
    p.setPen(QPen(QColor(theme.INVERSE_ACCENT if on else theme.ON_INVERSE), 2 if on else 1))
    if color:
        p.setBrush(QColor(color))
    p.drawEllipse(2, 2, 14, 14)
    if not color:  # no fill
        p.drawLine(5, 13, 13, 5)
    p.end()
    pm.setDevicePixelRatio(k)
    return QIcon(pm)


class ShapeBar(Picks):
    """Tools that float above the selected shape. Hidden while dragging or scrolling."""

    def __init__(self, win):
        super().__init__(win.view, None)
        self.win, self.down = win, bool(QApplication.mouseButtons())
        self.view.marked.disconnect(self.offer)
        self.wait = QTimer(self, singleShot=True, interval=0, timeout=self.offer)
        self.view.picked.connect(self.wait.start)
        self.view.changed.connect(self.wait.start)
        self.view.live.connect(self.hide)
        self.view.zoomed.connect(self.hide)

    def offer(self):
        v = self.view
        ms = v.selected() if v.doc and v.mode == "select" and v.isVisible() else []
        if not ms or self.down or v.held is not None or not all(isinstance(m, Ink) for m in ms):
            return self.hide()
        while self.lay.count():
            self.lay.takeAt(0).widget().deleteLater()
        now = {m.color for m in ms}
        for t, c in COLORS:
            self._add(t, dot(c, now == {c}), lambda c=c: v.update_selected(color=c))
        if any(map(shapes.joined, ms)):
            fills = {m.fill for m in ms if shapes.joined(m)}
            b = self._add("채우기", dot(next(iter(fills)) if len(fills) == 1 else ""), None, True)
            menu = QMenu(b)
            for t, c in (("채우기 없음", ""), *COLORS):
                menu.addAction(_swatch(c), t, lambda c=c: self.win._safe(lambda: v.update_selected(fill=c)))
            b.clicked.connect(lambda: menu.popup(b.mapToGlobal(b.rect().bottomLeft())))
        self._add("삭제", theme.icon("trash", theme.ON_INVERSE), self.win.delete, True)
        self.adjustSize()
        rs = [v.view_rect(m.page, area(m).getCoords()) for m in ms if v.pages[m.page].isVisible()]
        room = v.viewport().rect()
        rs = [r for r in rs if r.intersects(room)]
        if not rs:
            return self.hide()
        top, low = min(r.top() for r in rs), max(r.bottom() for r in rs)
        x, y = (min(r.left() for r in rs) + max(r.right() for r in rs) - self.width()) / 2, top - self.height() - 8
        if y < 4:
            y = min(low + 8, room.height() - self.height() - 4)
        self.move(int(max(4, min(x, room.width() - self.width() - 4))), int(max(4, y)))
        self.show()
        self.raise_()

    def _add(self, name, icon, fn, text=False):
        b = Tool(text=name, toolTip=name, focusPolicy=Qt.NoFocus)
        b.setIcon(icon)
        b.setIconSize(QSize(18, 18))
        b.setAccessibleName(name)
        b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon if text else Qt.ToolButtonIconOnly)
        b.setCursor(Qt.PointingHandCursor)
        if fn:
            b.clicked.connect(lambda *_: self.win._safe(fn))
        self.lay.addWidget(b)
        return b

    def eventFilter(self, w, e):
        k = e.type()
        if k in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick):
            self.down = True
            self.hide()
        elif k == QEvent.MouseButtonRelease:
            self.down = False
            self.wait.start()
        elif k == QEvent.Wheel:
            self.hide()
        elif k == QEvent.Resize and self.view.selected():  # selecting brings up the task panel, which narrows the document view
            self.hide()
            self.wait.start()
        return False


def _swatch(c):
    pm = QPixmap(14, 14)
    pm.fill(QColor(c) if c else Qt.transparent)
    return QIcon(pm)
