"""Company seal as used in English-speaking countries: a ring of teeth, the name around the top, the state around the bottom and SEAL in the middle. The English program
offers this instead of the stamps with a person's name. Shown only in English, so its text is not looked up."""
import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPainterPath, QPixmap, QPolygonF, QTransform
from PySide6.QtWidgets import QComboBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QVBoxLayout

from ..engine import EditError
from .length import INCH, length
from .stampmaker import INK, inked, png
from .tools import Box
from .widgets import button, label, row

SIZE = 1000  # Side of the image made (pixels)
FACES = {"Serif": "Times New Roman", "Sans Serif": "Arial"}
MIDDLES = "SEAL", "CORPORATE SEAL", "OFFICIAL SEAL", "COMPANY SEAL", "CERTIFIED TRUE COPY"
COLORS = {"Black": "#000000", "Blue": "#1f3fae", "Red": "#c8161d"}
SIZES = {"1 5/8 in": 1.625 * INCH, "2 in": 2 * INCH}


def _font(face, size):
    f = QFont(face)
    f.setPixelSize(max(1, round(size)))
    f.setBold(True)
    return f


def _around(p, text, face, size, r, most, below=False):
    """Writes text along a circle of radius r (to the middle of its capitals), centered at the top, or at the bottom with letters still upright. Uses at most the angle
    most. Returns the angle used."""
    if not text:
        return 0
    wide = lambda z: [QFontMetricsF(_font(face, z)).horizontalAdvance(c) + z * .09 for c in text]
    ws = wide(size)
    if sum(ws) / r > most:
        size *= most * r / sum(ws)
        ws = wide(size)
    f, up = _font(face, size), QFontMetricsF(_font(face, size)).capHeight() / 2
    at = -sum(ws) / 2
    for c, w in zip(text, ws):
        a = (at + w / 2) / r
        path = QPainterPath()
        path.addText(-(w - size * .09) / 2, up, f, c)
        t = QTransform().translate(SIZE / 2, SIZE / 2).rotateRadians(-a if below else a).translate(0, r if below else -r)
        p.drawPath(t.map(path))
        at += w
    return sum(ws) / r


def _ring(p, r, tall, wide, gap):
    """Teeth standing around a circle, r to their outer ends."""
    n = round(math.tau * r / gap)
    for i in range(n):
        p.drawPath(QTransform().translate(SIZE / 2, SIZE / 2).rotateRadians(math.tau * i / n).map(_tooth(r, tall, wide)))


def _tooth(r, tall, wide):
    q = QPainterPath()
    q.addRoundedRect(QRectF(-wide / 2, -r, wide, tall), wide * .4, wide * .4)
    return q


def _star(p, x, y, k):
    p.drawPolygon(QPolygonF([QPointF(x + (k if i % 2 == 0 else k * .4) * math.sin(math.pi * i / 5), y - (k if i % 2 == 0 else k * .4) * math.cos(math.pi * i / 5)) for i in range(10)]))


def draw(name, state="", middle="SEAL", year="", face="Times New Roman", color="#000000", ink=0):
    """Seal image with a transparent background."""
    name, state, middle, year = (" ".join(s.split()) for s in (name, state, middle, year))
    im = QImage(SIZE, SIZE, QImage.Format_ARGB32)
    im.fill(Qt.transparent)
    p = QPainter(im)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    half = SIZE / 2
    _ring(p, half - 6, 40, 12, 22)
    inner = half * .6
    _ring(p, inner, 22, 8, 16)
    low = _around(p, state, face, 82, half * .755, 1.9, True)
    _around(p, name, face, 92, half * .755, math.tau - low - (.5 if low else .75))
    if not low:
        _star(p, half, half + half * .755, 34)
    rows, room = middle.split(" ") if len(middle) > 8 else [middle], inner - 40
    while len(rows) > 3:
        rows[-2:] = [" ".join(rows[-2:])]
    rows = [r for r in rows if r]
    all_ = [(r, 1) for r in rows] + ([(year, .62)] if year else [])
    if all_:
        tall = min(1.25 * room / sum(k for _, k in all_), room * .62)
        y = half - tall * sum(k for _, k in all_) / 2
        for text, k in all_:
            h, mid = tall * k, y + tall * k / 2
            path = QPainterPath()
            path.addText(0, 0, _font(face, 200), text)
            r = path.boundingRect()
            far = abs(mid - half) + h * .32
            wide = 2 * math.sqrt(max(1, room * room - far * far)) * .96
            z = min(wide / max(1, r.width()), h * .68 / max(1, r.height()))
            p.drawPath(QTransform().translate(half, mid).scale(z, z).translate(-r.center().x(), -r.center().y()).map(path))
            y += h
    p.end()
    return inked(im, ink, name + state, True)


class SealMaker(Box):
    def __init__(self, parent, store, names=()):
        """names is whichever of (name, company name) are registered."""
        super().__init__(parent, "Create Seal", "Create Seal", "Creates a company seal. The seal is added to 'Recent Images'.", 640)
        self.name, self.state, self.middle, self.year = QLineEdit((*names, "", "")[1], maxLength=60), QLineEdit(maxLength=40, placeholderText="Delaware"), QComboBox(editable=True), QLineEdit(maxLength=12, placeholderText="2026")
        self.middle.addItems(MIDDLES)
        self.middle.lineEdit().setMaxLength(30)
        self.face, self.color, self.ink, self.mm, self.look = QComboBox(), QComboBox(), QComboBox(), length(10, 150, SIZES["1 5/8 in"]), QLabel(alignment=Qt.AlignCenter)
        for box, rows in (self.face, FACES), (self.color, COLORS), (self.ink, dict(zip(("None", "Low", "Medium", "High"), INK.values()))):
            for t, v in rows.items():
                box.addItem(t, v)
        self.ink.setCurrentIndex(1)
        self.look.setFixedSize(230, 230)
        f = QFormLayout()
        for t, w in (("Company Name", self.name), ("State or Country", self.state), ("Center Text", self.middle), ("Year", self.year), ("Font", self.face), ("Color", self.color), ("Ink Texture", self.ink), ("Width", self.mm)):
            f.addRow(t, w)
        f.addRow("Common Sizes", row(*(button(t, lambda v=v: self.mm.setValue(v)) for t, v in SIZES.items()), None, gap=4))
        right = QVBoxLayout()
        right.addWidget(label("Preview", "sub"))
        right.addWidget(self.look)
        right.addStretch(1)
        top = QHBoxLayout()
        top.setSpacing(24)
        top.addLayout(f, 1)
        top.addLayout(right)
        self.body.addLayout(top)
        for w in (self.name, self.state, self.year):
            w.textChanged.connect(self.show_)
        self.middle.currentTextChanged.connect(self.show_)
        for w in (self.face, self.color, self.ink):
            w.currentIndexChanged.connect(self.show_)
        self.check = self._check
        self.show_()

    def _check(self):
        if not self.name.text().strip():
            raise EditError("Enter the company name.")

    def image(self):
        return draw(self.name.text().upper(), self.state.text().upper(), self.middle.currentText(), self.year.text(), self.face.currentData(), self.color.currentData(), self.ink.currentData())

    def show_(self, *_):
        r = self.devicePixelRatioF()
        pm = QPixmap.fromImage(self.image().scaledToHeight(round(224 * r), Qt.SmoothTransformation))
        pm.setDevicePixelRatio(r)
        self.look.setPixmap(pm)

    def result_(self):
        """(PNG, name, width mm)"""
        return png(self.image()), f"{self.name.text().strip()} seal", self.mm.value()
