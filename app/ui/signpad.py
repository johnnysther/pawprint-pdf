"""Draw a signature by hand with a mouse, finger or pen. Called on first use."""
import math

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import QButtonGroup, QRadioButton, QSizePolicy, QSlider, QWidget

from .. import engine, stampsize
from ..engine import EditError
from ..lang import tr
from .stampmaker import png
from .tools import Box
from .widgets import button, label, row

THICK = ("얇게", 5), ("보통", 8), ("굵게", 12)  # Width of the line on the pad (px). At the usual size on paper, 30 mm, about 0.3, 0.5 and 0.7 mm
COLORS = ("검정", "#000000"), ("파랑", "#1f3fae")
SIDE = 1500  # Longer side of the image made (pixels)


def trace(points, thick):
    """The stroke as closely spaced (x, y, width). points is [(x, y, how thick there)]. It curves through the middles between the points and gets thin at the ends."""
    if len(points) == 1:
        x, y, _ = points[0]
        return [(x, y, thick * 1.2)]
    mids = [points[0]] + [tuple((p + q) / 2 for p, q in zip(a, b)) for a, b in zip(points, points[1:])] + [points[-1]]
    out = [points[0]]
    for a, c, b in zip(mids, [points[0], *points[1:-1], points[-1]], mids[1:]):
        n = max(1, math.ceil((math.dist(a[:2], c[:2]) + math.dist(c[:2], b[:2])) / 1.5))
        for i in range(1, n + 1):
            t = i / n
            out.append(tuple((1 - t) ** 2 * p + 2 * t * (1 - t) * q + t * t * r for p, q, r in zip(a, c, b)))
    run, far = 0, [0]
    for a, b in zip(out, out[1:]):
        run += math.dist(a[:2], b[:2])
        far.append(run)
    end = min(thick * 3, run / 3) or 1
    return [(x, y, thick * w * (.4 + .6 * min(1, d / end, (run - d) / end))) for (x, y, w), d in zip(out, far)]


def ink(p, points, thick, color):
    """Draw one stroke with painter p."""
    p.setRenderHint(QPainter.Antialiasing)
    way = trace(points, thick)
    for (x0, y0, w0), (x1, y1, w1) in zip(way, way[1:] or way):
        p.setPen(QPen(QColor(color), (w0 + w1) / 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawLine(QPointF(x0, y0), QPointF(x1 + .01, y1))


class Pad(QWidget):
    def __init__(self, changed):
        super().__init__()
        self.strokes, self.now, self.thick, self.color, self.changed = [], None, THICK[1][1], COLORS[0][1], changed
        self.done = None  # Picture of the finished strokes, so that only the current one is drawn while signing
        self.last = self.pen = None  # (time, position) of the last point, whether a pen that reports pressure is in use
        self.setFixedHeight(240)
        self.setMinimumWidth(320)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setCursor(Qt.CrossCursor)
        self.setAccessibleName("서명 입력 영역")

    def restyle(self, thick=None, color=None):
        self.thick, self.color, self.done = thick or self.thick, color or self.color, None
        self.update()

    def back(self):
        if self.strokes and not self.now:
            self.strokes.pop()
            self._redo()

    def clear(self):
        self.strokes, self.now = [], None
        self._redo()

    def _redo(self):
        """The strokes changed."""
        self.done = None
        self.update()
        self.changed()

    # ----- drawing -----
    def _down(self, at, when, press=None):
        self._up()  # The end of the last stroke may never have arrived, as when a pen is pulled away
        self.now = [(at.x(), at.y(), self._width(press) if press is not None else 1)]
        self.last = when, at
        self.update()

    def _go(self, at, when, press=None):
        x, y, w = self.now[-1]
        long = math.dist((x, y), (at.x(), at.y()))
        if long < 1.2:
            return
        fast = long / max(1, when - self.last[0])  # px per ms
        want = self._width(press) if press is not None else 1.25 - .8 * min(1, fast / 2.5)
        self.now.append((at.x(), at.y(), w + (want - w) * .35))
        self.last = when, at
        self.update()

    def _up(self):
        if self.now:
            self.strokes.append(self.now)
            self.now = None
            self._redo()

    @staticmethod
    def _width(press):
        return .35 + 1.1 * press

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.pen = None
            self._down(e.position(), e.timestamp())

    def mouseMoveEvent(self, e):
        if self.now and not self.pen:
            self._go(e.position(), e.timestamp())

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and not self.pen:
            self._up()

    mouseDoubleClickEvent = mousePressEvent  # Two quick strokes are two strokes

    def tabletEvent(self, e):
        press = e.pressure() if e.pressure() > 0 else None
        if e.type() == QEvent.TabletPress and e.button() == Qt.LeftButton:
            self._down(e.position(), e.timestamp(), press)
            self.pen = True
        elif e.type() == QEvent.TabletMove and self.now and self.pen:
            self._go(e.position(), e.timestamp(), press)
        elif e.type() == QEvent.TabletRelease and self.pen:
            self._up()
            self.pen = None
        e.accept()  # Otherwise the same stroke arrives again as a mouse event

    def paintEvent(self, e):
        p, r = QPainter(self), self.devicePixelRatioF()
        p.fillRect(self.rect(), Qt.white)
        p.setPen(QPen(QColor("#c5ccd5"), 1))
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        y = round(self.height() * .74)
        p.drawLine(24, y, self.width() - 24, y)
        if not self.strokes and not self.now:
            p.setPen(QColor("#5b6675"))
            p.drawText(self.rect(), Qt.AlignCenter, "여기에 서명하세요")
        if self.done is None or self.done.size() != self.size() * r:
            self.done = QPixmap(self.size() * r)
            self.done.setDevicePixelRatio(r)
            self.done.fill(Qt.transparent)
            q = QPainter(self.done)
            for s in self.strokes:
                ink(q, s, self.thick, self.color)
            q.end()
        p.drawPixmap(0, 0, self.done)
        if self.now:
            ink(p, self.now, self.thick, self.color)

    def image(self):
        """The strokes drawn anew at print size on a transparent background."""
        box = QRectF()
        for s in self.strokes:
            for x, y, w in trace(s, self.thick):
                box |= QRectF(x - w / 2 - 1, y - w / 2 - 1, w + 2, w + 2)
        k = SIDE / max(box.width(), box.height())
        k = min(k, 12)
        im = QImage(math.ceil(box.width() * k), math.ceil(box.height() * k), QImage.Format_ARGB32)
        im.fill(Qt.transparent)
        p = QPainter(im)
        p.scale(k, k)
        p.translate(-box.topLeft())
        for s in self.strokes:
            ink(p, s, self.thick, self.color)
        p.end()
        return im


class SignPad(Box):
    def __init__(self, parent, store):
        super().__init__(parent, "서명 그리기", "서명 추가", "마우스, 손가락 또는 펜으로 서명하세요. 추가한 서명은 '최근 이미지'에서 다시 사용할 수 있습니다.", 720)
        self.store, was = store, store.get("sign_pen", {})
        self.pad = Pad(self._ready)
        self.body.addWidget(self.pad)
        self.undo, self.wipe = button("마지막 획 취소", self.pad.back, tip="마지막으로 그은 선을 취소합니다 (Ctrl+Z)"), button("모두 삭제", self.pad.clear)
        self.thick = QButtonGroup(self)
        self.slide = QSlider(Qt.Horizontal, minimum=20, maximum=200)
        self.slide.setAccessibleName("선 굵기")
        self.slide.setFixedWidth(120)
        picks = []
        for t, w in THICK:
            b = QRadioButton(t)
            b.clicked.connect(lambda _=0, w=w: self.slide.setValue(round(w * 10)))
            self.thick.addButton(b, round(w * 10))
            picks.append(b)
        self.body.addLayout(row(label("굵기"), *picks, self.slide, None, self.undo, self.wipe))
        self.colors, picks = QButtonGroup(self), []
        for i, (t, c) in enumerate(COLORS):
            b = QRadioButton(t)
            b.toggled.connect(lambda on, c=c: on and self.pad.restyle(color=c))
            self.colors.addButton(b, i)
            picks.append(b)
        self.body.addLayout(row(label("색"), *picks, None))
        self.slide.valueChanged.connect(self._thick)
        self.slide.setValue(min(200, max(20, int(was.get("thick", 80)))))
        self._thick(self.slide.value())
        self.colors.button(1 if was.get("blue") else 0).setChecked(True)
        QShortcut(QKeySequence.Undo, self, self.pad.back)
        self._ready()
        self.check = self._check

    def _thick(self, v):
        self.pad.restyle(v / 10)
        self.thick.setExclusive(False)  # Between the three choices none of them is on
        for b in self.thick.buttons():
            b.setChecked(self.thick.id(b) == v)
        self.thick.setExclusive(True)

    def _ready(self):
        for b in (self.undo, self.wipe):
            b.setEnabled(bool(self.pad.strokes))

    def _check(self):
        if not self.pad.strokes:
            raise EditError("서명을 입력하세요.")

    def result_(self):
        """(PNG, name, width mm)"""
        self.store.set("sign_pen", {"thick": self.slide.value(), "blue": self.pad.color == COLORS[1][1]})
        got, name = engine.read_image(png(self.pad.image()))[0], str(tr("서명"))
        return got, name, stampsize.guess(got, "서명")[1]
