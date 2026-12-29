"""Make a stamp image from a person or company name. Called on first use."""
import math
import unicodedata

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QTransform
from PySide6.QtWidgets import QComboBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QVBoxLayout

from .. import lang, stampsize
from ..engine import EditError
from ..lang import korean, raw, tr
from .length import length
from .stampsizes import Sizes
from .tools import Box
from .widgets import label

SIZE = 720  # side length of the image made (pixels)
KINDS = {"원형": "round", "사각형 (회사 직인)": "square", "원형 (법인 인감)": "ring", "타원형": "oval"}
INK = {"없음": 0, "약하게": .55, "보통": 1, "강하게": 1.6}
ENDS = {"인": "인", "의인": "의인", "직인": "직인", "넣지 않음": ""}
LINES = {"얇게": .6, "보통": 1, "굵게": 1.6}
RED = "#c8161d"


def _glyph(c, font):
    p = QPainterPath()
    p.addText(0, 0, font, c)
    return p


def letters(s):
    """The characters of s that are cut into a stamp. Spaces and characters without a shape of their own are left out, and Hangul typed in pieces is put together."""
    return "".join(c for c in unicodedata.normalize("NFC", s) if not c.isspace() and unicodedata.category(c) not in ("Cc", "Cf", "Mn", "Me"))


def _put(p, path, box, em, bend=None):
    """Draw the glyph outline path so that it fills box. em is the size of the font. bend is as in _seal."""
    r = path.boundingRect()
    if r.isEmpty():
        return
    if max(r.width(), r.height()) < em * .5:  # A period or hyphen stays small and keeps its height above the line
        side = min(box.width(), box.height())
        t = QTransform().translate(box.center().x(), box.center().y() + side * .45).scale(side / em / .6, side / em / .6).translate(-r.center().x(), 0)
    else:
        kx, ky = box.width() / r.width(), box.height() / r.height()
        kx, ky = min(kx, ky * 1.8), min(ky, kx * 1.8)  # do not overstretch narrow or flat glyphs such as 'i' or 'il'
        t = QTransform().translate(box.center().x(), box.center().y()).scale(kx, ky).translate(-r.center().x(), -r.center().y())
    path = t.map(path)
    if bend:
        from .sealtype import dense
        flat = QPainterPath()
        flat.setFillRule(path.fillRule())
        for ring in path.toSubpathPolygons():
            flat.addPolygon(QPolygonF([QPointF(*bend(*q)) for q in dense([(q.x(), q.y()) for q in ring], 6)]))
        path = flat
    p.drawPath(path)


def _seal(p, text, box, color, bend=None, bold=1, most=0, down=False):
    """Jeonseo letters filling box (QRectF). bend moves each point, to follow a round edge. most is the greatest thickness of the strokes. Returns the smallest one."""
    from . import sealtype as s
    b = box.left(), box.top(), box.right(), box.bottom()
    cells, thick = s.place(text, b, (most or min(box.width(), box.height()) * .078), down, column=lang.now == "ja")
    thin, f = [thick], None
    p.save()
    for t, cell in cells:
        if not s.known(t):  # Letters other than Hangul come from a font
            f = f or _face()
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(color))
            _put(p, _glyph(t, f), QRectF(cell[0], cell[1], cell[2] - cell[0], cell[3] - cell[1]), 400, bend)
            thin.append(min(cell[2] - cell[0], cell[3] - cell[1]) * .05)
            continue
        own = min(thick, s.widest(t, cell))  # Letters with many strokes are cut finer
        wide = min(own * {.6: .78, 1.6: 1.2}.get(bold, 1), s.fits(t, cell, .25))  # Bold strokes must not run together either
        p.setPen(QPen(QColor(color), wide, Qt.SolidLine, Qt.FlatCap if not bend else Qt.SquareCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        thin.append(wide)
        for line, soft in s.letter(t, cell, own):
            line = _reach(line, own / 2) if not bend else line
            line = s.smooth(line) if soft == "curve" else s.turned(line, own * (1.9 if soft else .75))
            closed = math.dist(line[0], line[-1]) < .01  # Joined all around, without a seam where it starts
            (p.drawPolygon if closed else p.drawPolyline)([QPointF(*(bend(*q) if bend else q)) for q in (s.dense(line, 9) if bend else line)])
    p.restore()
    return min(thin)


def _face():
    """Font for letters that are not drawn from strokes."""
    name = "맑은 고딕"
    if lang.now in ("ja", "zh"):
        from .hanko import FACES
        have = set(QFontDatabase.families())
        name = next((n for n in FACES[lang.now] if n in have), name)
    f = QFont(name)
    f.setPixelSize(400)
    f.setBold(True)
    return f


def _latin(text):
    """Words of a name written in Latin letters, joined into at most three rows. None for other names."""
    words = text.split()
    if not text.isascii() or not any(c.isalpha() for c in text) or not words:
        return None
    while len(words) > 3:  # Join the shortest neighbours
        i = min(range(len(words) - 1), key=lambda i: len(words[i]) + len(words[i + 1]))
        words[i:i + 2] = [f"{words[i]} {words[i + 1]}"]
    return words


def _words(p, rows, box, color, bow):
    """Rows of words filling box (QRectF). With bow, each row is as wide as the round border leaves room for. Returns the thickness of a stroke, about."""
    f = QFont("맑은 고딕")
    f.setPixelSize(400)
    f.setBold(True)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    n, c, tall, thin = len(rows), box.center(), box.height() / (2.8 if bow and len(rows) == 2 else max(len(rows), 1.6)), box.height()
    for i, s in enumerate(rows):
        path, y = _glyph(s, f), (i - (n - 1) / 2) * tall
        far = min(1, (abs(y) + tall * .36) / (box.height() / 2))
        wide, r = box.width() * (math.sqrt(1 - far * far) if bow else 1), path.boundingRect()
        if r.isEmpty():
            continue
        kx, ky = wide * .95 / r.width(), tall * .78 / r.height()
        kx, ky = min(kx, ky * 1.15), min(ky, kx * 1.7)
        p.drawPath(QTransform().translate(c.x(), c.y() + y).scale(kx, ky).translate(-r.center().x(), -r.center().y()).map(path))
        thin = min(thin, 50 * kx)
    return thin


def _reach(line, more):
    """The line with both ends longer by more, so that they are square and meet the edge of the cell."""
    if math.dist(line[0], line[-1]) < .01:
        return line
    out = list(line)
    for i, j in ((0, 1), (-1, -2)):
        (x, y), (a, b) = line[i], line[j]
        d = math.dist((x, y), (a, b)) or 1
        out[i] = x + (x - a) / d * more, y + (y - b) / d * more
    return out


def inked(im, much, seed="", fine=False):
    """The stamp as pressed on paper: edges not quite sharp, ink a little uneven, small spots left white. The same text always gives the same picture. With fine, edges
    are softened less, so that strokes a few pixels wide do not fade away."""
    if not much:
        return im
    import numpy as np
    im = im.convertToFormat(QImage.Format_ARGB32)
    h, w = im.height(), im.width()
    px = np.frombuffer(im.bits(), np.uint8).reshape(h, im.bytesPerLine() // 4, 4)[:, :w]
    rnd = np.random.default_rng(sum(ord(c) * (i + 7) for i, c in enumerate(seed or "x")))

    def noise(cell):
        """Smooth noise, about -1 to 1, with spots cell pixels wide."""
        a = rnd.standard_normal((h // cell + 3, w // cell + 3)).astype("float32")
        for n in (h, w):  # One direction after the other. The second turns the picture back
            at = np.arange(n) / cell
            i = at.astype(int)
            u = at - i
            u = (u * u * (3 - 2 * u)).astype("float32")[:, None]
            a = (a[i] * (1 - u) + a[i + 1] * u).T
        return a.ravel()[on]
    m = px[..., 3].astype("float32") / 255
    for ax in (0, 1):  # Soften, then cut again at a wandering height, so the edge gets slightly rough
        m = (np.roll(m, 1, ax) + m + np.roll(m, -1, ax) + (0 if fine else np.roll(m, 2, ax) + np.roll(m, -2, ax))) / (3 if fine else 5)
    on = np.flatnonzero(m > 1e-6)  # The rest is bare paper
    soft = m.ravel()[on]
    m = np.clip((soft - .5 + much * (.05 * noise(5) + .1 * noise(19))) * 3.2 + .5, 0, 1) * np.clip(soft * 6, 0, 1)
    even = 1 - much * (.04 + .1 * np.clip(noise(90) + .2, 0, 2) + .05 * np.clip(noise(9), 0, 2))  # Where less ink came off
    spots = np.clip((noise(6) + .35 * noise(60) - 2.55 + .35 * much) * 2.5, 0, 1) * min(1, much)
    out = px.copy()
    out[..., 3] = 0
    out.reshape(-1, 4)[on, 3] = np.clip(m * even * (1 - .85 * spots), 0, 1) * 255
    return QImage(out.tobytes(), w, h, w * 4, QImage.Format_ARGB32).copy()


def draw(name, kind="round", inner="", color=RED, bold=1, ink=0, down=False):
    """Stamp image. The background is transparent. bold multiplies the thickness of the border and ink is how much it looks pressed by hand."""
    latin = _latin(inner if kind == "ring" else name)
    name, inner = letters(name), letters(inner)
    wide = round(SIZE * .74) if kind == "oval" else SIZE
    im = QImage(wide, SIZE, QImage.Format_ARGB32)
    im.fill(Qt.transparent)
    p = QPainter(im)
    p.setRenderHint(QPainter.Antialiasing)
    thin = [SIZE]
    line = SIZE * (.042 if kind != "ring" else .034) * bold
    edge = max(SIZE * .03, line / 2 + 1)
    p.setPen(QPen(QColor(color), line, Qt.SolidLine, Qt.SquareCap, Qt.MiterJoin))
    p.setBrush(Qt.NoBrush)
    whole = QRectF(edge, edge, wide - 2 * edge, SIZE - 2 * edge)
    (p.drawRect if kind == "square" else p.drawEllipse)(whole)
    if kind == "ring":
        r, out = SIZE * .285, SIZE / 2 - edge - line / 2
        p.setPen(QPen(QColor(color), line * .55))
        p.drawEllipse(QPointF(SIZE / 2, SIZE / 2), r, r)
        gap, tall = SIZE * .016, out - r - line * .275
        lo, hi, n = r + line * .275 + gap, out - gap * .5, max(1, len(name))
        star = math.radians(26)  # Room for the star at the top
        step, first = (math.tau - star) / n, -math.pi / 2 + star / 2
        if name:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(color))
            x, y, k = SIZE / 2, SIZE / 2 - (lo + hi) / 2, tall * .34
            p.drawPolygon(QPolygonF([QPointF(x + (k if i % 2 == 0 else k * .42) * math.sin(math.pi * i / 5), y - (k if i % 2 == 0 else k * .42) * math.cos(math.pi * i / 5)) for i in range(10)]))
        rows = [(name, lo, hi)]
        if step * (lo + hi) / 2 < .5 * (hi - lo):  # Too many letters for one row would be squeezed until nothing can be read
            half, mid = math.ceil(n * .55), (lo + hi) / 2
            rows = [(name[:half], mid + gap / 2, hi), (name[half:], lo, mid - gap / 2)]
        for text, lo, hi in rows:
            step, far = (math.tau - star) / max(1, len(text)), (lo + hi) / 2
            w = step * far
            own = min(w - gap * (1.1 if len(rows) < 2 else .6), 1.3 * (hi - lo))  # Few letters keep their shape and stand apart

            def around(x, y):
                """From along the ring (x) and inwards (y) to the picture."""
                a, d = first + x / far, hi - y
                return SIZE / 2 + d * math.cos(a), SIZE / 2 + d * math.sin(a)
            thin += [_seal(p, c, QRectF(i * w + (w - own) / 2, 0, own, hi - lo), color, around, bold, SIZE * .02) for i, c in enumerate(text)]
        name = inner
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    if name:
        if kind == "square":
            gap = line * .5 + SIZE * .012
            box = whole.adjusted(gap, gap, -gap, -gap)
            thin.append(_words(p, latin, box, color, False) if latin else _seal(p, name, box, color, None, bold, 0, down))
        else:
            a, b = (r, r) if kind == "ring" else (whole.width() / 2, whole.height() / 2)
            k, c = .82, (wide / 2, SIZE / 2)  # The corners run into the border
            clip = QPainterPath()
            clip.addEllipse(QPointF(*c), a, b)
            p.setClipPath(clip)
            thin.append(_words(p, latin, QRectF(c[0] - a * .95, c[1] - b * .95, a * 1.9, b * 1.9), color, True) if latin else _seal(p, name, QRectF(c[0] - a * k, c[1] - b * k, 2 * a * k, 2 * b * k), color, None, bold, 0, down))
    p.end()
    return inked(im, ink, name + inner, min(thin) < 4.5)


def png(im):
    b = QBuffer()
    b.open(QIODevice.WriteOnly)
    im.save(b, "PNG")
    return bytes(b.data())


class StampMaker(Box):
    def __init__(self, parent, store, names=()):
        """names is whichever of (name, company name) are registered."""
        super().__init__(parent, "도장 만들기", "도장 만들기", "이름이나 회사명으로 도장 이미지를 만듭니다. 만든 도장은 '최근 이미지'에 추가됩니다.", 620)
        person, firm = (*names, "", "")[:2]
        self.names = person, firm
        self.kind, self.name, self.inner, self.seal = QComboBox(), QLineEdit(person or firm, maxLength=60), QLineEdit("대표이사" if korean() else "", maxLength=9), QComboBox()
        self.way, self.line, self.ink, self.look = QComboBox(), QComboBox(), QComboBox(), QLabel(alignment=Qt.AlignCenter)
        for box, rows in (self.kind, KINDS), (self.seal, ENDS), (self.way, {"가로로 (왼쪽부터)": False, "세로로 (오른쪽부터)": True}), (self.line, LINES), (self.ink, INK):
            for t, v in rows.items():
                box.addItem(t, v)
        self.line.setCurrentIndex(1)
        self.ink.setCurrentIndex(1)
        self.mm = length(2, 400)
        self.look.setFixedSize(210, 210)
        f = self.form = QFormLayout()
        for t, w in (("모양", self.kind), ("이름 또는 회사명", self.name), ("끝에 넣을 글", self.seal), ("가운데 문구", self.inner), ("글 방향", self.way), ("선 굵기", self.line), ("인주 자국", self.ink),
                     ("가로 크기", self.mm)):
            f.addRow(t, w)
        right = QVBoxLayout()
        right.addWidget(label("미리 보기", "sub"))
        right.addWidget(self.look)
        right.addStretch(1)
        top = QHBoxLayout()
        top.setSpacing(24)
        top.addLayout(f, 1)
        top.addLayout(right)
        self.body.addLayout(top)
        self.sizes = Sizes(self._sized, True)
        self.body.addWidget(self.sizes)
        self.kind.currentIndexChanged.connect(self._turned)
        for w in (self.seal, self.way, self.line, self.ink):
            w.currentIndexChanged.connect(self.show_)
        self.name.textChanged.connect(self.show_)
        self.inner.textChanged.connect(self.show_)
        self.check = self._check
        self._turned()

    def _turned(self, *_):
        """Another outline was chosen. Start with what such a stamp usually has."""
        k, (person, firm) = self.kind.currentData(), self.names
        if k in ("ring", "square") and firm and self.name.text() == person:
            self.name.setText(firm)
        elif k in ("round", "oval") and person and self.name.text() == firm:
            self.name.setText(person)
        self.seal.setCurrentIndex(list(ENDS.values()).index("" if not korean() else "직인" if k == "square" else "인"))
        self.mm.setValue(stampsize.LIKELY[k])
        self.sizes.show_kinds(stampsize.FITS[k], stampsize.LIKELY[k])
        self.sizes._fill(True)
        self.show_()

    def _sized(self, mm):
        """A usual size was chosen. That of a company stamp or a registered seal brings its outline along."""
        kind, now = self.sizes.taken, self.kind.currentData()
        want = {"square": "square", "corp": "ring"}.get(kind, "round" if now in ("square", "ring") and kind != "used" else now)
        if kind != "sign" and want != now:
            self.kind.setCurrentIndex(self.kind.findData(want))
        self.mm.setValue(mm)

    def _check(self):
        if not letters(self.name.text()):
            raise EditError("도장에 넣을 이름이나 회사명을 입력하세요.")

    def image(self):
        ring, name = self.kind.currentData() == "ring", self.name.text()
        return draw(name + (self.seal.currentData() if not ring and letters(name) else ""), self.kind.currentData(), self.inner.text() if ring else "",
                    bold=self.line.currentData(), ink=self.ink.currentData(), down=self.way.currentData())

    def show_(self, *_):
        ring = self.kind.currentData() == "ring"
        self.form.setRowVisible(self.inner, ring)
        self.form.setRowVisible(self.seal, not ring and korean())  # Korean words for seal
        r = self.devicePixelRatioF()
        pm = QPixmap.fromImage(self.image().scaledToHeight(round(196 * r), Qt.SmoothTransformation))
        pm.setDevicePixelRatio(r)
        self.look.setPixmap(pm)

    def result_(self):
        """(PNG, name, width mm)"""
        return png(self.image()), str(tr(f"{raw(self.name.text().strip())} 도장")), self.mm.value()
