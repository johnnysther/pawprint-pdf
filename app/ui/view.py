"""View that shows the PDF pages continuously and places text and images on top."""
import contextlib
import copy
import dataclasses
import math
import re
import time
from collections import OrderedDict
from html import escape

import pymupdf as fitz
from PySide6.QtCore import QEvent, QLineF, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QImage, QMouseEvent, QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QRawFont, QRegion, QTextCursor, QTransform
from PySide6.QtWidgets import QApplication, QFrame, QGraphicsItem, QGraphicsScene, QGraphicsView, QHBoxLayout, QLabel, QPlainTextEdit, QVBoxLayout

from .. import blanks, engine, fonts, library, suggest, textedit
from ..lang import raw
from ..engine import MM, Ink, Mask, Note, Patch, Picture, Text, text_size
from . import theme
from .full import Laser
from .widgets import FZ, Popup, dropped_files, finish_word

_WORD = re.compile(r"\w")

GAP = 16
GONE = "gone"  # kind for a deleted field. The position is kept so a field found by the program does not reappear
_raw = {}


def glyphs(text, font, size, bold, starts=None):
    """Draw text in the same place as in the saved result. Uses the font file's widths directly instead of the screen font engine. starts is how far from the left each
    line begins."""
    path, idx = fonts.by_menu(font, bold)
    k = size / 100
    out = QPainterPath()
    asc = fonts.ascent(path, idx)
    from PySide6.QtGui import QTransform
    for j, line in enumerate(text.split("\n")):
        x, y = starts[j] if starts else 0.0, (asc + j * engine.LINE) * size
        for part, (p, i) in fonts.runs(line, path, idx) if line else ():
            own = i or fonts.varied(p, i)  # Qt reads only the first font of a collection and the thinnest instance of a variable font
            if p not in _raw and not own:
                _raw[p] = QRawFont(p, 100, QFont.PreferNoHinting)
            for c in part:
                shape = QPainterPath() if own else next((_raw[p].pathForGlyph(g) for g in _raw[p].glyphIndexesForString(c)[:1]), QPainterPath())
                if shape.isEmpty():  # Qt cannot read the outlines of some fonts
                    out.addPath(QTransform(size, 0, 0, -size, x, y).map(_drawn(c, p, i)))
                else:
                    out.addPath(QTransform(k, 0, 0, k, x, y).map(shape))
                x += fonts.width(c, p, i) * size
    return out


def _drawn(c, path, idx):
    """Shape of one glyph read from the font file."""
    out = QPainterPath()
    out.setFillRule(Qt.WindingFill)
    for op, ps in fonts.outline(c, path, idx):
        if op == "moveTo":
            out.moveTo(*ps[0])
        elif op == "lineTo":
            out.lineTo(*ps[0])
        elif op == "curveTo" and len(ps) == 3:
            out.cubicTo(*(QPointF(*p) for p in ps))
        elif op == "qCurveTo":  # the midpoint between consecutive control points is a point on the curve
            if ps[-1] is None:
                ps = ps[:-1]
                start = ((ps[-1][0] + ps[0][0]) / 2, (ps[-1][1] + ps[0][1]) / 2)
                out.moveTo(*start)
                ps = [*ps, start]
            for a, b in zip(ps, ps[1:]):
                end = b if b is ps[-1] else ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
                out.quadTo(*a, *end)
        elif op in ("closePath", "endPath"):
            out.closeSubpath()
    return out


def pinned(m, change):
    """Run change, which alters the width or height of text m, and keep the edge its lines line up on where it is seen."""
    k, t = {"center": .5, "right": 1}.get(m.align, 0), math.radians(m.angle)

    def edge():
        w, h = text_size(m)
        x, y = (k - .5) * w, -h / 2
        return m.x + w / 2 + x * math.cos(t) - y * math.sin(t), m.y + h / 2 + x * math.sin(t) + y * math.cos(t)
    if not k and not m.angle % 360:
        return change()
    was = edge()
    change()
    now = edge()
    m.x, m.y = m.x + was[0] - now[0], m.y + was[1] - now[1]


def area(m):
    """Rectangle an item takes up on the page. For a rotated image or text, the bounds of its rotated shape."""
    if isinstance(m, Ink):
        (x0, y0, x1, y1), k = engine._around(m), m.width / 2
        return QRectF(x0, y0, x1 - x0, y1 - y0).adjusted(-k, -k, k, k)
    w, h = text_size(m) if isinstance(m, Text) else (m.w, m.h)
    r = QRectF(-w / 2, -h / 2, w, h)
    return (QTransform().rotate(m.angle).mapRect(r) if getattr(m, "angle", 0) else r).translated(m.x + w / 2, m.y + h / 2)


def shift(m, dx, dy):
    if isinstance(m, Ink):
        m.points = [(x + dx, y + dy) for x, y in m.points]
    else:
        m.x, m.y = m.x + dx, m.y + dy


def emptied(m):
    """Whether this marks that a form field's original value was cleared. The field is removed on save."""
    return isinstance(m, Text) and not m.text.strip()


def piles(ms):
    """Group overlapping items together. If a photo and the cover over it moved separately, covered content would show."""
    rs, out = {id(m): area(m) for m in ms}, []
    for m in ms:
        on = [any(x.page == m.page and rs[id(x)].intersects(rs[id(m)]) for x in g) for g in out]
        out = [g for g, k in zip(out, on) if not k] + [[x for g, k in zip(out, on) if k for x in g] + [m]]
    return out


LOOK = "app.ops", "app.textedit", "app.suggest", "app.blanks", "app.ocr", "encodings.raw_unicode_escape", "numpy"  # parts used to find fields and scanned pages while the user is idle

class PageItem(QGraphicsItem):
    def __init__(self, view, n, w, h):
        super().__init__()
        self.view, self.n, self.w, self.h = view, n, w, h
        self.setFlag(QGraphicsItem.ItemUsesExtendedStyleOption)

    def boundingRect(self):
        return QRectF(-1, -1, self.w + 4, self.h + 5)

    def paint(self, p, opt, widget=None):
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 26))
        p.drawRect(QRectF(1, 1.5, self.w, self.h + 1.2))  # light shadow
        p.fillRect(QRectF(0, 0, self.w, self.h), Qt.white)
        pm = self.view.page_pixmap(self.n)
        if pm:
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawPixmap(QRectF(0, 0, self.w, self.h), pm, QRectF(pm.rect()))
        pen = QPen(QColor(theme.EDGE), 1)
        pen.setCosmetic(True)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawRect(QRectF(0, 0, self.w, self.h))
        for color, rects in self.view.marks.get(self.n, []):
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(color))
            for r in rects:
                p.drawRect(QRectF(r[0], r[1], r[2] - r[0], r[3] - r[1]))


class BlankItem(QGraphicsItem):
    """Mark for a fillable blank field."""

    def __init__(self, b, parent):
        super().__init__(parent)
        self.b, self.hot = b, False
        self.setZValue(1)

    def rect(self):
        r = self.b.rect
        return QRectF(r[0], r[1], r[2] - r[0], r[3] - r[1])

    def boundingRect(self):
        return self.rect().adjusted(-1, -1, 1, 1)

    def paint(self, p, opt, w=None):
        c = QColor(theme.MARK)
        c.setAlpha(58 if self.hot else 35)
        p.fillRect(self.rect(), c)
        c.setAlpha(255 if self.hot else 175)  # even without hover, show the position with a border differing from white paper by more than 3:1
        pen = QPen(c, 1)
        pen.setCosmetic(True)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawRect(self.rect())


class Overlay(QGraphicsItem):
    """One placed image, text, cover or pen item."""
    m, view, w, h, box, text, bent = None, None, 0, 0, QRectF(), None, None  # Qt asks for the size even while this is being constructed

    def __init__(self, m, view, parent):
        super().__init__(parent)
        self.m, self.view, self.size_from, self.path = m, view, None, None
        self.setZValue(3)  # as when saving, what was added later goes on top
        self.setAcceptHoverEvents(True)
        self.setFlags(QGraphicsItem.ItemIsSelectable | QGraphicsItem.ItemIsMovable | QGraphicsItem.ItemSendsGeometryChanges)
        self.setCursor(Qt.SizeAllCursor)
        self.sync()

    def sync(self):
        """Update the view after model values change."""
        self.prepareGeometryChange()
        m = self.m
        if isinstance(m, Text):
            self.path = glyphs(m.text, m.font, m.size, m.bold, [x for x, _ in engine.rows_of(m)])
            self.w, self.h = text_size(m)
        elif isinstance(m, Ink):
            x0, y0, x1, y1 = engine._around(m)
            a, b = m.points[0], m.points[-1]
            self.path, self.text = QPainterPath(QPointF(*a)), None
            if m.kind not in engine.PLAIN:
                from . import drawing
                self.path, self.text = drawing.outline(m), drawing.words(m) if m.label else None
            elif m.kind in ("rect", "oval"):
                box = QRectF(QPointF(*a), QPointF(*b)).normalized()
                self.path = QPainterPath()
                self.path.addRect(box) if m.kind == "rect" else self.path.addEllipse(box)
            else:
                for q in m.points[1:]:
                    self.path.lineTo(*q)
            pad = m.width / 2 + 1
            if m.kind == "arrow":
                p, q = engine.arrow_head(a, b, m.width)
                self.path.moveTo(*p)
                self.path.lineTo(*b)
                self.path.lineTo(*q)
                pad += max(7, m.width * 4) / 2
            self.box = QRectF(x0 - pad, y0 - pad, x1 - x0 + 2 * pad, y1 - y0 + 2 * pad)
        else:
            self.w, self.h = m.w, m.h
            if isinstance(m, Mask):
                t = engine.worded(m) if m.label else None
                self.path = t and (glyphs(t.text, t.font, t.size, t.bold).translated(t.x - m.x, t.y - m.y), QColor(t.color))
        self.setPos(0, 0) if isinstance(m, Ink) else self.setPos(m.x, m.y)
        self.update()

    def rect(self):
        return self.box if isinstance(self.m, Ink) else QRectF(0, 0, self.w, self.h)

    def turn(self):
        """From the item before it is rotated to how it is seen."""
        c = self.rect().center()
        return QTransform().translate(c.x(), c.y()).rotate(getattr(self.m, "angle", 0)).translate(-c.x(), -c.y())

    def look(self):
        """For a rotated image or text, the rectangle around the shape seen on screen."""
        return self.turn().mapRect(self.rect()) if getattr(self.m, "angle", 0) else self.rect()

    def handle(self):
        s = 9 / self.view.px()
        r = self.rect()
        return QRectF(r.right() - s / 2, r.bottom() - s / 2, s, s)

    def can_size(self):
        m = self.m
        if isinstance(m, Ink):  # dimensions are not changed because they are measured lengths, highlighter because it is fitted to the text
            return not m.label and not m.marker and not m.group
        return isinstance(m, Text) and not m.group and bool(m.text.strip()) or isinstance(m, (Picture, Mask)) and not isinstance(m, Patch)

    def stretch(self, at):
        """Resize a shape or text by how far its bottom right was dragged. For text the font size changes."""
        m, (start, was) = self.m, self.size_from
        dx, dy = at.x() - start.x(), at.y() - start.y()
        if isinstance(m, Text):  # start is already before rotation here
            size, w, h = was
            m.size = min(max(round(size * max((w + dx) / w, (h + dy) / h) * 2) / 2, 4), 300)
            self._pin(*text_size(m))
            return self.sync()
        x0, y0 = min(x for x, _ in was), min(y for _, y in was)
        w, h = max(x for x, _ in was) - x0, max(y for _, y in was) - y0

        def to(v, v0, size, d, last):
            if size >= 1:
                return v0 + (v - v0) * max(3, size + d) / size
            return v + (d if last and abs(d) > 3 else 0)  # horizontal and vertical lines are tilted only when dragged far enough
        m.points = [(to(x, x0, w, dx, i == len(was) - 1), to(y, y0, h, dy, i == len(was) - 1)) for i, (x, y) in enumerate(was)]
        self.sync()

    def boundingRect(self):
        if self.view is None:
            return QRectF()
        r, m = self.rect(), self.m
        if getattr(m, "angle", 0) % 180:
            d = math.hypot(r.width(), r.height()) / 2
            c = r.center()
            r = r.united(QRectF(c.x() - d, c.y() - d, 2 * d, 2 * d))
        k = 8 / self.view.px()
        return r.adjusted(-k, -k, k, k)

    def sheet(self):
        """Rectangle of the page it lies on. Anything outside the page is lost on save, so on screen it also does not cover the neighboring page."""
        return QRectF(-self.x(), -self.y(), self.parentItem().w, self.parentItem().h)

    def shape(self):
        p = QPainterPath()
        p.setFillRule(Qt.WindingFill)  # make overlapping corners clickable too
        k = 3 / self.view.px()
        if getattr(self.m, "angle", 0):
            p.addRect(self.rect().adjusted(-k, -k, k, k))
            page = QPainterPath()
            page.addRect(self.sheet())
            p = self.turn().map(p) & page
        else:
            p.addRect(self.rect().adjusted(-k, -k, k, k) & self.sheet())
        if self.isSelected() and self.can_size():
            p.addPolygon(self.turn().map(QPolygonF(self.handle().adjusted(-k, -k, k, k))))
            p.closeSubpath()
        return p

    def draw(self, p):
        """Appearance without the selection marks. Also used for the list thumbnails."""
        m, r = self.m, self.rect()
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        if getattr(m, "block", 0):  # mosaic cell edges must stay crisp even when zoomed in
            p.setRenderHint(QPainter.SmoothPixmapTransform, False)
        p.save()
        if self.view.held is None or not self.isSelected():  # while moving, show it over other pages too
            p.setClipRect(self.sheet(), Qt.IntersectClip)
        if isinstance(m, Picture):
            p.save()
            p.setOpacity(p.opacity() * m.alpha)
            p.translate(r.center())
            p.rotate(m.angle)
            p.drawPixmap(QRectF(-r.width() / 2, -r.height() / 2, r.width(), r.height()),
                         *self.view.picture(m.png, r.width() * self.view.px() * self.view.devicePixelRatioF()))
            p.restore()
        elif isinstance(m, Note):
            p.drawPixmap(r, *self.view.picture(engine.bubble(m.color), r.width() * self.view.px() * self.view.devicePixelRatioF()))
        elif isinstance(m, Text):
            p.setOpacity(p.opacity() * m.alpha)
            if m.angle:
                p.setTransform(self.turn(), True)
            p.fillPath(self.path, QColor(m.color))
        elif isinstance(m, Mask):
            p.fillRect(r, QColor(m.color))
            if m.png:
                pm, src = self.view.picture(m.png)
                p.drawPixmap(r.adjusted(-engine.EDGE, -engine.EDGE, engine.EDGE, engine.EDGE), pm, src)
            elif self.path:
                p.fillPath(*self.path)
        else:
            c = QColor(m.color)
            c.setAlphaF(.35 if m.marker else m.alpha)
            pen, inside = QPen(c, m.width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin), False
            if m.fill:
                from .. import shapes
                inside = shapes.filled(m)
            if inside:
                from . import drawing
                drawing.paint_fill(p, m, self.path, pen)
            else:
                p.setPen(pen)
                p.setBrush(Qt.NoBrush)
                p.drawPath(self.path)
            if self.text:
                p.fillPath(self.text, QColor(m.color))
        p.restore()

    def paint(self, p, opt, w=None):
        m, r = self.m, self.rect()
        self.draw(p)
        if self.isSelected() or isinstance(m, Mask) and self.isUnderMouse() and self.view.mode == "select":  # covered areas are not normally marked; their position shows only on hover to select
            pen = QPen(QColor(theme.MARK if self.isSelected() else "#9fa9b6"), 1, Qt.SolidLine if self.isSelected() else Qt.DashLine)
            pen.setCosmetic(True)
            p.save()
            if getattr(m, "angle", 0):
                p.setRenderHint(QPainter.Antialiasing)
                p.setTransform(self.turn(), True)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawRect(r)
            if self.isSelected() and self.can_size():
                p.setBrush(Qt.white)
                p.drawRect(self.handle())
            p.restore()

    def hoverEnterEvent(self, e):
        self.update()

    hoverLeaveEvent = hoverEnterEvent

    def _pin(self, w, h):
        """While a rotated item is resized to w by h, keep its first corner where it was seen when the drag began."""
        if self.bent:
            c = self.bent[1] + QTransform().rotate(self.m.angle).map(QPointF(w / 2, h / 2))
            self.m.x, self.m.y = c.x() - w / 2, c.y() - h / 2

    def _spot(self, e):
        """Position of the mouse in the item before it is rotated."""
        return self.bent[0].map(self.mapToParent(e.pos())) if self.bent else e.pos()

    def mousePressEvent(self, e):
        self.bent = None
        if getattr(self.m, "angle", 0):  # The item moves while it is resized, so measure from the shape it had when the drag began
            to = self.turn() * QTransform.fromTranslate(self.x(), self.y())
            self.bent = to.inverted()[0], to.map(QPointF(0, 0))
        if self.isSelected() and self.can_size() and self.handle().adjusted(-2, -2, 2, 2).contains(self._spot(e)):
            at = self._spot(e)
            self.size_from = (at, list(self.m.points)) if isinstance(self.m, Ink) else (at, (self.m.size, max(1, self.w), max(1, self.h))) if isinstance(self.m, Text) else (self.m.w, self.m.h)
            self.view.hold()
            e.accept()
            return
        self.view.hold()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self.size_from and isinstance(self.m, (Ink, Text)):
            self.stretch(self._spot(e))
            return self.view.live.emit()
        if self.size_from:
            w0, h0 = self.size_from
            if isinstance(self.m, Picture):
                at = self._spot(e)
                k = max(.05, max(at.x() / w0, at.y() / h0))
                self.m.w, self.m.h = w0 * k, h0 * k
                self._pin(self.m.w, self.m.h)
            else:
                self.m.w, self.m.h = max(3, e.pos().x()), max(3, e.pos().y())
            self.sync()
            self.view.live.emit()
            return
        super().mouseMoveEvent(e)
        if self.view.held is not None and (e.screenPos() - e.buttonDownScreenPos(Qt.LeftButton)).manhattanLength() >= QApplication.startDragDistance():  # a slight shake while clicking does not move it
            self.view.snap(self, bool(e.modifiers() & Qt.AltModifier))

    def mouseReleaseEvent(self, e):
        super().mouseReleaseEvent(e)
        self.size_from = None
        if self.view.held is not None:  # if the document changed during the drag, there is nothing to drop
            self.view.settle()
            self.view.commit_hold()

    def settle(self, page):
        """Write the dragged position to the model. page is the page it moves to; without it, it stays on its page."""
        d, m = self.pos(), self.m
        if isinstance(m, Ink):
            if page and page.n != m.page:
                to = [page.mapFromScene(self.mapToScene(QPointF(*q))) for q in m.points]
                m.page, m.points = page.n, [(q.x(), q.y()) for q in to]
                self.setParentItem(page)
                self.sync()
            elif d.x() or d.y():
                m.points = [(x + d.x(), y + d.y()) for x, y in m.points]
                self.sync()
            return
        if page and page.n != m.page:
            top = page.mapFromScene(self.mapToScene(QPointF(0, 0)))
            m.page, m.x, m.y = page.n, top.x(), top.y()
            if isinstance(m, Mask):  # moving to another page makes it a newly covered area, and the text-only removal appearance is right only on the page first erased
                was, m.uid, m.spot = m.uid, Mask(0, 0, 0, 0, 0).uid, ()
                if self.view.last_cover == was:
                    self.view.last_cover = m.uid
            self.setParentItem(page)
            self.setPos(top)
        else:
            m.x, m.y = d.x(), d.y()


class Frame(QGraphicsItem):
    """Area to keep when cropping a page. Darkens what will be cut off, and is resized by dragging the edges and corners."""
    LEAST = 24  # smallest size that can be kept (pt)

    def __init__(self, view):
        super().__init__()
        self.view = view
        self.setZValue(1e6)
        self.setAcceptedMouseButtons(Qt.NoButton)

    def page(self):
        return self.parentItem()

    def rect(self):
        """Area to keep. Fixes the margins and subtracts that much on each page."""
        a, b, c, d = self.view.edges
        p = self.page()
        w, h = max(self.LEAST, p.w - a - c), max(self.LEAST, p.h - b - d)
        return QRectF(min(a, p.w - w), min(b, p.h - h), w, h)

    def boundingRect(self):
        m, p = 12 / self.view.px(), self.page()
        return QRectF(-m, -m, p.w + 2 * m, p.h + 2 * m) if p else QRectF()

    def spots(self):
        """Draggable spots {name: center}. The name is the sides that move."""
        r, c = self.rect(), self.rect().center()
        return {"lt": r.topLeft(), "rt": r.topRight(), "lb": r.bottomLeft(), "rb": r.bottomRight(),
                "t": QPointF(c.x(), r.y()), "b": QPointF(c.x(), r.bottom()), "l": QPointF(r.x(), c.y()), "r": QPointF(r.right(), c.y())}

    def grip(self, pt):
        """What moves when dragging from pt. Corners and edges give the side names, inside gives in, and outside or with no crop area set yet gives an empty string."""
        near, r = 9 / self.view.px(), self.rect()
        for k, q in self.spots().items():
            if max(abs(q.x() - pt.x()), abs(q.y() - pt.y())) <= near:
                return k
        x, y = r.x() - near <= pt.x() <= r.right() + near, r.y() - near <= pt.y() <= r.bottom() + near
        for k, on in (("l", abs(pt.x() - r.x()) <= near and y), ("r", abs(pt.x() - r.right()) <= near and y), ("t", abs(pt.y() - r.y()) <= near and x), ("b", abs(pt.y() - r.bottom()) <= near and x)):
            if on:
                return k
        return "in" if r.contains(pt) and any(v > .5 for v in self.view.edges) else ""

    def paint(self, p, opt, w=None):
        r, page, k = self.rect(), self.page(), self.view.px()
        dark = QPainterPath()
        dark.addRect(QRectF(0, 0, page.w, page.h))
        keep = QPainterPath()
        keep.addRect(r)
        p.fillPath(dark - keep, QColor(15, 23, 42, 130))
        p.setPen(QPen(QColor(theme.ACCENT), 1.6 / k))
        p.setBrush(Qt.NoBrush)
        p.drawRect(r)
        p.setBrush(QColor("#ffffff"))
        for q in self.spots().values():
            p.drawRect(QRectF(q.x() - 4 / k, q.y() - 4 / k, 8 / k, 8 / k))


GRIPS = {"lt": Qt.SizeFDiagCursor, "rb": Qt.SizeFDiagCursor, "rt": Qt.SizeBDiagCursor, "lb": Qt.SizeBDiagCursor, "l": Qt.SizeHorCursor, "r": Qt.SizeHorCursor,
         "t": Qt.SizeVerCursor, "b": Qt.SizeVerCursor, "in": Qt.SizeAllCursor, "": Qt.CrossCursor}  # mouse cursor for each draggable spot of the crop area


class Editor(QPlainTextEdit):
    """Text box for typing directly on the page."""
    done = Signal(str, bool)  # text written, whether to go to the next field
    spot = None  # (page, x, y) position in the document
    bar = None  # StyleBar when the look of the line can be changed
    keys = None  # Function given each key first. True if it used the key

    def __init__(self, view, one_line):
        super().__init__(view.viewport())
        self.one, self.over, self.touch = one_line, False, view.touch
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.document().setDocumentMargin(1)
        self.textChanged.connect(view.touch)

    def inputMethodEvent(self, e):
        self.touch()  # textChanged does not arrive while Hangul is being composed
        super().inputMethodEvent(e)

    def finish(self, keep=True, following=False):
        if not self.over:
            if keep:
                finish_word()
            self.over = True
            if self.bar:
                self.bar.close_()
            self.done.emit(self.toPlainText() if keep else "\0", following)
            self.hide()
            self.deleteLater()

    def keyPressEvent(self, e):
        if self.keys and self.keys(e):
            return
        if e.key() == Qt.Key_Escape:
            return self.finish(False)
        if e.key() == Qt.Key_Tab:
            return self.finish(True, True)
        if e.key() in (Qt.Key_Return, Qt.Key_Enter) and (self.one or e.modifiers() & Qt.ControlModifier):
            return self.finish()
        super().keyPressEvent(e)

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        if e.reason() not in (Qt.PopupFocusReason, Qt.ActiveWindowFocusReason):
            QTimer.singleShot(0, self._left)

    def _left(self):
        if not self.over and not (self.bar and (self.bar.asking or self.hasFocus() or self.bar.owns(QApplication.focusWidget()))):
            self.finish()


class Lens(QFrame):
    """Magnified view and color code shown beside the eyedropper."""
    R = 5  # how many pixels from the center to show

    def __init__(self, parent):
        super().__init__(parent, objectName="tip")
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFixedSize(206, 80)  # keep the size from changing with each code, and the text from being clipped at first
        self.zoomed, self.code, self.rgb = QLabel(), QLabel(objectName="h2"), QLabel(objectName="sub")
        words = QVBoxLayout()
        words.setSpacing(2)
        for w in (self.code, self.rgb):
            words.addWidget(w)
        words.addStretch(1)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 6, 10, 6)
        lay.setSpacing(8)
        lay.addWidget(self.zoomed)
        lay.addLayout(words, 1)
        self.hide()

    def show_at(self, pos, code, im):
        n, side = 2 * self.R + 1, 66
        pm = QPixmap.fromImage(im).scaled(side, side, Qt.IgnoreAspectRatio, Qt.FastTransformation)
        pm.setDevicePixelRatio(1)
        p, cell = QPainter(pm), side / n
        c = QColor(code)
        p.setPen(QPen(QColor("#000000" if c.lightness() > 128 else "#ffffff"), 1.5))
        p.drawRect(QRectF(self.R * cell, self.R * cell, cell, cell))
        p.end()
        self.zoomed.setPixmap(pm)
        self.code.setText(code.upper())
        self.rgb.setText(f"RGB {c.red()}, {c.green()}, {c.blue()}")
        area, w, h = self.parentWidget().rect(), self.width(), self.height()
        x = pos.x() + 18 if pos.x() + 18 + w < area.width() else pos.x() - 18 - w
        y = pos.y() + 18 if pos.y() + 18 + h < area.height() else pos.y() - 18 - h
        self.move(x, y)
        self.show()
        self.raise_()


class Trail:
    """Previously viewed positions [(page, height within it, edit that removed the page)]. Numbers change along when pages are moved or deleted.
    Positions on deleted pages are skipped, but kept with the pre-deletion number so they can be visited again after undo. The last value is None if the page
    exists."""

    def __init__(self):
        self.past, self.ahead = [], []

    def leave(self, at):
        """Go elsewhere from at. The same spot is not recorded twice."""
        if not self.past or self.past[-1][2] or not self._same(self.past[-1], at):
            self.past = self.past[-99:] + [(*at, None)]
        self.ahead = []

    def step(self, at, back):
        """The recorded position before or after. at is the position now viewed; None if there is nowhere further."""
        a, b = (self.past, self.ahead) if back else (self.ahead, self.past)
        k = next((k for k in reversed(range(len(a))) if not a[k][2] and not self._same(a[k], at)), None)
        if k is None:
            return None
        to = a[k]
        b += [(*at, None)] + [x for x in reversed(a[k + 1:]) if x[2]]
        del a[k:]
        return to[:2]

    @staticmethod
    def _same(a, b):
        return a[0] == b[0] and abs(a[1] - b[1]) < 24

    def follow(self, where, move):
        """where is {old page: new page} and move is the edit that changed it so. The same move is passed on undo."""
        def to(n, y, gone):
            if gone:
                return n, y, None if gone is move else gone  # undoing the removing edit brings back the previous number
            return (where[n], y, None) if n in where else (n, y, move)
        self.past, self.ahead = ([to(*x) for x in xs] for xs in (self.past, self.ahead))


class PdfView(QGraphicsView):
    changed = Signal()            # items changed
    covered = Signal()            # covered with the cover tool
    live = Signal()               # dragging in progress
    traced = Signal()             # started or finished drawing by clicking corner points
    picked = Signal()             # the selection changed
    brushed = Signal()            # the look to copy was picked or dropped
    colored = Signal(str)         # color clicked with the eyedropper
    spotted = Signal(int)         # while fields are not marked, the page on which fields were found if found on the first visible page
    paged = Signal(int)
    zoomed = Signal(float)
    edit_line = Signal(object, str)
    blank_drawn = Signal(int, tuple)
    said = Signal(str)
    dropped = Signal(list, object)
    used_tool = Signal()
    marked = Signal()             # text was selected with the mouse
    snipped = Signal(int, tuple)  # page and rectangle dragged in area copy
    retraced = Signal(bool)       # the mouse Back (True) or Forward button was pressed
    noted = Signal(object)        # a note was inserted
    read = Signal(int, object)    # a note already in the document was clicked. None when clicking elsewhere
    cropped = Signal()            # Enter was pressed while cropping a page
    framed = Signal()             # the area to keep when cropping a page changed
    followed = Signal(object)     # a link in the document was clicked. The destination is as in engine.links
    menu = Signal(int, object, object)  # right-clicked page, position in the page, screen position
    filled = Signal(str)          # field given a value directly on the document
    on_paper = Signal(int, object, bool)  # the page itself was clicked where there is no text: page, position, whether to add the picture there to those selected
    put_pic = Signal(object, object, int)  # a picture printed in the document was moved or resized: the picture, its new rectangle, how far it was turned
    wrote = Signal()              # the document was pressed. If text in the editor has not been put into the document yet, put it in now

    def __init__(self, vault, store):
        super().__init__()
        self.vault, self.store = vault, store
        self.setScene(QGraphicsScene(self))
        self.scene().setItemIndexMethod(QGraphicsScene.NoIndex)  # item bounds vary with the zoom. With the index on, deleted items stay at their old positions and the program crashes
        self.setBackgroundBrush(QColor(theme.CANVAS))
        self.setFrameShape(QGraphicsView.NoFrame)
        self.setViewportUpdateMode(QGraphicsView.SmartViewportUpdate)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        self.doc, self.fdoc, self.pages, self.marks = None, None, [], {}
        self.lit = self.twice = None
        self.zoom, self.mode, self.editor, self.held = 1.0, "select", None, None
        self.cache, self.queue, self.pics = OrderedDict(), [], {}
        self.blanks, self.blank_items, self.show_blanks, self.peeked = {}, {}, False, False  # peeked is whether the document was already checked once for having fields
        self.picking, self.lens = None, Lens(self.viewport())  # function to hand one picked color to, the color code shown beside the eyedropper
        self.rules = None, None  # document from which auto calculations and input formats were read, and what was read
        self.wids, self.unseen = {}, {}  # original form fields per page, fields hidden from view and their display settings from before hiding
        self.printed = {}
        self.chars, self.sel, self.drag, self.temp, self.ghost, self.hot = {}, None, None, None, None, None
        self.look = {"font": fonts.home(), "size": 11.0, "color": "#000000", "bold": False}
        self.match_near, self.brush = True, None  # whether inserted text takes the look of the text around it, the look being copied to other text
        self.rub, self.lift = ((), ()), None  # Strokes hidden and shown while clearing, and the function that takes saved ones out of the page
        self.pen, self.marker = {"color": "#d92d20", "width": 1.5, "kind": "", "shape": "rect", "fill": "", "alpha": 1.0}, {"color": "#ffd400", "width": 12.0}
        self.sign = {"kind": "V", "size": 13.0, "color": "#000000"}  # check, O and X marks
        self.last_cover, self.batch = "", set()  # unique id of the last covered area, and of all covered together with it
        self.cover_label = ""  # text shown inside new covers
        self.mask_color, self.block, self.image = "", store.get("mosaic", 10), None  # image = (png, width mm, angle, whether it is a stamp)
        self.popup, self.laser = Popup(self.viewport()), Laser(self.viewport(), store)
        self.paint_timer = QTimer(self, singleShot=True, interval=0, timeout=self._render_next)
        self.ahead = QTimer(self, singleShot=True, interval=60, timeout=self._render_ahead)
        self.reading = ()  # those not yet read among the parts another thread is preloading
        self.idle = QTimer(self, singleShot=True, interval=220, timeout=lambda: self._find_blanks() if self.resting(.2) and not self.queue else self.idle.start())
        self.hover = QTimer(self, singleShot=True, interval=110, timeout=self._hover_blank)
        self.two, self.cover, self.single, self.hold_fit = False, False, False, False  # single is whether to flip row by row instead of scrolling continuously, hold_fit whether the window shape is changing
        self.frame, self.edges = None, [0.0] * 4  # area to keep when cropping a page and its outer margins [left, top, right, bottom] (pt)
        self.trail, self.linked, self.memos, self.memo = Trail(), {}, {}, None  # previously viewed positions, links and notes per page, the note being read
        self.line, self.note_color, self.author = "#d92d20", engine.NOTE_COLOR, ""  # color of underline and strikeout, color and author of notes
        self.palm, self.towing, self.spun = False, None, 0  # whether the spacebar is held, (start position, horizontal and vertical scroll then) if dragging the document, wheel amount turned to flip pages
        self.went = False  # whether a link or note was just opened by a click
        self.aim = None  # (mouse position, page, position within it, window size) being pointed at during continuous wheel zoom. Cleared if anything else happens in between
        self.seen = 0  # how much of the current page was last visible
        self.page, self.clicked, self.hushed = 0, False, 0  # current page (shown in the page number; delete and rotate apply to it), whether it was clicked directly, whether to keep it while scrolling changes
        self.fitted = "width"  # how to refit when the window size changes. width, page, or an empty string if the zoom was set by hand
        self.fit_timer = QTimer(self, singleShot=True, interval=40, timeout=self._refit)
        self._corners = None  # tool for drawing by clicking corner points. Created on first use
        self.band = None  # rectangle dragged to select multiple items
        self.guides = []  # lines to show when what is dragged aligns with another item
        self.touched = 0.0  # when the mouse or keyboard was last used
        self.night, self.true_colors, self.bright, self.solid = False, False, {}, {}  # whether pages are shown dark, whether they are painted as they are just now, photos per page, whether an added picture has no see-through parts
        self.pic, self.prints = None, {}  # selected picture printed in the document (pagepic.Held), and the pictures found per page
        self.faces = {}  # number of times a page's appearance changed by hiding or showing form fields
        self.scene().selectionChanged.connect(self.picked)
        self.verticalScrollBar().valueChanged.connect(self._scrolled)
        self.horizontalScrollBar().valueChanged.connect(self._scrolled)

    def touch(self):
        self.touched = time.monotonic()

    def resting(self, sec):
        """Whether nothing is being dragged or typed and sec seconds have passed since the last input. Non-urgent work is done then."""
        return not (self.drag or self.held is not None or self.towing) and time.monotonic() - self.touched >= sec

    @property
    def corners(self):
        """Tool used while a shape or length measurement drawn by clicking corner points one by one is selected. None while another tool is in use."""
        if self.mode != "measure" and (self.mode != "pen" or self.pen["kind"] not in ("path", "curve", "poly", "cloudpoly")):
            return None
        if self._corners is None:
            from .drawing import Corners
            self._corners = Corners(self)
        return self._corners

    def retheme(self):
        self.setBackgroundBrush(QColor(theme.CANVAS))
        self.viewport().update()

    # ----- Pages -----
    def px(self):
        return max(.01, self.transform().m11())

    def load(self, doc, keep=False):
        """Reread when the document content changes. With keep, the viewing position is kept."""
        at, cur = self.verticalScrollBar().value(), self.current()
        self.close_editor(False)
        self.popup.hide()
        self.held = None  # keep a move record from the previous document from getting into the new document's undo
        self.put_down()
        if self.towing:
            self._let_go()
        self.doc = doc
        with FZ:
            if self.fdoc:
                self.fdoc.close()
                self.fdoc.stream = None  # the closed document is kept a little longer to compare which document thumbnails belong to, so drop the content right away
            self.fdoc = engine.opened(doc.data) if doc else None
            sizes = engine.sizes(self.fdoc) if doc else []
        self.cache.clear()
        self.queue.clear()
        self.wids, self.unseen, self.linked, self.memos, self.memo = {}, {}, {}, {}, None
        self.rules = None, None
        if not keep:
            self.trail = Trail()
        self.peeked, self.picking = keep, None
        self.printed = {}
        self.chars, self.sel, self.marks, self.blanks, self.blank_items, self.hot, self.ghost = {}, None, {}, {}, {}, None, None
        self.pic, self.prints, self.bright = None, {}, {}
        self.lit = self.twice = None  # lit is the line marked in 'Edit page text', twice the time and position of a double-click
        self.scene().blockSignals(True)
        self.frame = None
        self.scene().clear()
        self.scene().blockSignals(False)
        self.pages = []
        for n, (w, h) in enumerate(sizes):
            it = PageItem(self, n, w, h)
            self.scene().addItem(it)
            self.pages.append(it)
        with self._hush():
            self._arrange()
            self.show_items()
            if keep:
                self.verticalScrollBar().setValue(at)
        if keep and self.pages:
            self._stay(min(cur, len(self.pages) - 1))
        else:
            self._at(0)
            self.go(0)
        self.picked.emit()
        self.idle.start()

    def rows(self):
        """Pages to put in one row. In two-page view with the cover set apart, the first page sits alone on the right."""
        if not self.two:
            return [[p] for p in self.pages]
        k = 1 if self.cover else 0
        return ([[None, self.pages[0]]] if k and self.pages else []) + [self.pages[i:i + 2] for i in range(k, len(self.pages), 2)]

    def _arrange(self):
        self.aim = None
        y, wide = GAP, max([p.w for p in self.pages], default=600)
        for r in self.rows():
            h = max(p.h for p in r if p)
            for i, p in enumerate(r):
                if p:
                    x = (wide - p.w) / 2 if not self.two else wide - p.w if i == 0 else wide + GAP / 2
                    p.setPos(x, y + (h - p.h) / 2)
            y += h + GAP
        self.scene().setSceneRect(-GAP, 0, (wide * 2 + GAP / 2 if self.two else wide) + 2 * GAP, y)
        self.setAlignment(Qt.AlignCenter if self.single else Qt.AlignHCenter | Qt.AlignTop)
        self._bring(self.current(), True)

    def _bring(self, n, always=False):
        """In page-by-page view, keep only the row containing n and hide the rest. always is for when the layout was just redone."""
        if not self.pages or not always and (not self.single or self.pages[n].isVisible()):
            return
        row = next(r for r in self.rows() if self.pages[n] in r) if self.single else self.pages
        self._leave_hidden({p.n for p in row if p})
        for p in self.pages:
            p.setVisible(p in row)
        if self.single:
            on, r = [p for p in row if p], self.sceneRect()
            y0, y1 = min(p.y() for p in on), max(p.y() + p.h for p in on)
            self.scene().setSceneRect(r.x(), y0 - GAP / 2, r.width(), y1 - y0 + GAP)

    def _leave_hidden(self, shown):
        """Pages not in shown are no longer visible on screen. Drop what was being dragged and close the text selected and note being read there, so invisible pages
        are not edited."""
        self.put_down()
        if self.sel and self.sel[0] not in shown:
            self.drop_selection()
        if self.memo and self.memo[0] not in shown:
            self._read(None, None)
        if self.pic and any(s.page not in shown for s in self.pic.all()):
            self.let_pic()

    def set_two(self, two=None, cover=None, single=None):
        """Change whether a row holds one or two pages, and whether to flip row by row."""
        n = self.current()
        if not self.close_editor():
            return
        self.two, self.cover, self.single = (b if a is None else a for a, b in ((two, self.two), (cover, self.cover), (single, self.single)))
        if self.pages:
            with self._hush():
                self._arrange()
                self.fit(self.two)
            self.go(n)

    def show_items(self, select=()):
        """Redraw the items to match the model."""
        self.guides = []
        self.held = None  # undo or delete during a drag removes what was dragged, so it cannot be dropped. Keep the old record from entering undo later
        self.put_down()
        if select:  # keys go to one or the other
            self.let_pic()
        self.scene().blockSignals(True)
        for p in self.pages:
            for c in p.childItems():
                if isinstance(c, Overlay):
                    self.scene().removeItem(c)
        for m in self.doc.items if self.doc else []:
            if m.page < len(self.pages) and not emptied(m):
                o = Overlay(m, self, self.pages[m.page])
                self._can_move(o)
                o.setSelected(any(m is s for s in select))
        self.scene().blockSignals(False)
        self._hide_fields()
        self._refresh_blanks()
        self.picked.emit()

    def overlays(self):
        return [c for p in self.pages for c in p.childItems() if isinstance(c, Overlay)]

    def selected(self):
        """Selected items in the order they were placed. Qt returns them unordered, and pasting as is would bring a covered image above its cover."""
        on = {id(i.m) for i in self.scene().selectedItems() if isinstance(i, Overlay)}
        return [m for m in self.doc.items if id(m) in on] if on else []

    def let_pic(self):
        """Lets go of the selected picture of the document."""
        pic, self.pic = self.pic, None
        if pic:
            for i in (pic, *pic.mates):
                self.scene().removeItem(i)
            self.picked.emit()

    def picture(self, png, wide=0):
        """wide is the width shown on screen (pixels). Drawing a large picture shrunk as is makes stamp edges look rough, so shrink it beforehand."""
        k = (hash(png), 0)
        if k not in self.pics:
            pm = QPixmap()
            pm.loadFromData(png)
            self.pics[k] = pm
        pm = self.pics[k]
        if 0 < wide < pm.width() * .8:
            s = (k[0], max(8, round(wide)))
            if s not in self.pics:
                if len(self.pics) > 200:
                    self.pics = {q: v for q, v in self.pics.items() if q[1] == 0}
                self.pics[s] = pm.scaledToWidth(s[1], Qt.SmoothTransformation)
            pm = self.pics[s]
        return pm, QRectF(pm.rect())

    def page_pixmap(self, n):
        k = (n, round(self.px() * self.devicePixelRatioF(), 3))
        if k in self.cache:
            self.cache.move_to_end(k)
            return self.cache[k]
        if k not in self.queue:
            self.queue.append(k)
            self.paint_timer.start()
        old = next((v for (m, _), v in reversed(self.cache.items()) if m == n), None)
        return old

    def draw_now(self):
        """Draw the visible pages right away. Keeps white pages from showing when the window first appears."""
        for n in self.visible_pages()[:3]:
            self.page_pixmap(n)
        for _ in range(3):
            if self.queue:
                self._render_next()

    def _render_next(self):
        seen = self.visible_pages()
        self.queue = [k for k in self.queue if k[0] in seen and k not in self.cache]
        now = round(self.px() * self.devicePixelRatioF(), 3)
        self.queue = [k for k in self.queue if k[1] == now]
        if not self.queue:
            return
        if not FZ.acquire(blocking=False):  # if another task is using the PDF, try again shortly
            self.paint_timer.start(40)
            return
        try:
            self._draw(self.queue.pop(0))
        finally:
            FZ.release()
        self._tidy()
        if self.queue:
            self.paint_timer.start(0)
        else:
            self.ahead.start()

    def _room(self, now):
        """Memory for rendered pages. Normally 80MB; when one page is large because of a big screen or zoom, room for four pages."""
        p = self.pages[self.current()]
        return min(300_000_000, max(80_000_000, round(p.w * p.h * now * now * 16)))

    def _tidy(self):
        """When many pages are cached, discard the oldest first. Pages visible on screen are not discarded, or rendering and discarding would repeat."""
        now, seen = round(self.px() * self.devicePixelRatioF(), 3), set(self.visible_pages())
        used, most = sum(p.width() * p.height() * 4 for p in self.cache.values()), self._room(now)
        for k in list(self.cache):
            if used <= most:
                break
            if k[0] not in seen or k[1] != now and (k[0], now) in self.cache:
                p = self.cache.pop(k)
                used -= p.width() * p.height() * 4

    def _render_ahead(self):
        """Render the next two pages and the previous page in advance, so no blank screen shows when flipping."""
        if not self.pages or self.queue or not self.resting(.12):
            return self.ahead.start() if self.pages and not self.queue else None
        now, seen = round(self.px() * self.devicePixelRatioF(), 3), self.visible_pages()
        if not seen:
            return
        near = [n for n in (seen[-1] + 1, seen[-1] + 2, seen[0] - 1) if 0 <= n < len(self.pages) and (n, now) not in self.cache]
        used = sum(p.width() * p.height() * 4 for p in self.cache.values())
        if not near or used + self.pages[near[0]].w * self.pages[near[0]].h * now * now * 4 > self._room(now) + 20_000_000:
            return
        if FZ.acquire(blocking=False):
            try:
                self._draw((near[0], now))
            finally:
                FZ.release()
            self._tidy()
        self.ahead.start()

    def _draw(self, k):
        """Render a page into cache. k is (page, zoom)."""
        try:
            page = self.fdoc[k[0]]
            z = min(k[1], (36_000_000 / max(1, page.rect.width * page.rect.height)) ** .5)
            pm = page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False)
            im = QImage(pm.samples, pm.width, pm.height, pm.stride, QImage.Format_RGB888)
            self.cache[k] = QPixmap.fromImage(im)
        except Exception as e:  # show the rest even if some page cannot be drawn
            library.log_error(e)
            self.cache[k] = QPixmap()
        self.pages[k[0]].update()

    def visible_pages(self):
        r = self.mapToScene(self.viewport().rect()).boundingRect()
        return [p.n for p in self.pages if p.isVisible() and p.sceneBoundingRect().intersects(r)]

    # the current page is remembered only in self.page. It changes only on going to a page, clicking, or the user scrolling,
    # and every change is reported through paged so the on-screen number and list selection always point at the same page.
    def current(self):
        return min(self.page, max(0, len(self.pages) - 1))

    def _at(self, n, clicked=False):
        """Make n the current page and report it."""
        self.aim = None
        self.page, self.clicked = n, clicked
        self.seen = self._shown(n) if self.pages else 0
        self._put_frame()
        self.paged.emit(n)

    @contextlib.contextmanager
    def _hush(self):
        """Do not change the current page even if scrolling moves while the zoom or layout is changing."""
        self.hushed += 1
        try:
            yield
        finally:
            self.hushed -= 1

    def _stay(self, n):
        """Keep the viewed page as the current page. If pushed off screen, go to it. If it was only slightly visible from the start, keep the reading position."""
        s = self._shown(n)
        if s <= 0 or s < .5 <= self.seen:
            self.go(n)
        else:
            self._at(n, self.clicked)

    def _by_scroll(self):
        """Page at the scroll position. A clicked page is kept while more than half visible."""
        n, bar, rows = self.current(), self.verticalScrollBar(), [[p for p in r if p] for r in self.rows() if any(p and p.isVisible() for p in r)]
        if self.clicked and self._shown(n) >= .5:
            return n, True
        y = self.mapToScene(self.viewport().rect().center()).y()

        def far(r):
            a, b = min(p.y() for p in r), max(p.y() + p.h for p in r)
            return 0 if a - GAP <= y <= b else min(abs(a - y), abs(b - y))
        seen = {*self.visible_pages()}  # after zooming and panning sideways, pages in the middle row can be off screen
        rows = [r for r in rows if any(p.n in seen for p in r)] or rows
        row = [p.n for p in (rows[0] if bar.value() <= bar.minimum() else min(rows, key=far))]  # at the very top it is the first page even if several are visible
        return n if n in row and self._shown(n) >= .5 else max(row, key=self._shown), False  # of two side-by-side pages, keep the one being viewed

    def go(self, n, y=0):
        """Go to page n. y is the position within the page to put at the top of the screen."""
        if 0 <= n < len(self.pages):
            p, bar, side = self.pages[n], self.verticalScrollBar(), self.horizontalScrollBar()
            with self._hush():
                self._bring(n)
                bar.setValue(int(self.mapFromScene(0, p.y() + y - GAP / 2).y() + bar.value()))
                if y and self._shown(n) < .02:  # the zoom or page size changed meanwhile and it ended up off screen
                    bar.setValue(int(self.mapFromScene(0, p.y() - GAP / 2).y() + bar.value()))
                if self._shown(n) < .5:  # page pushed sideways by zooming
                    side.setValue(int(self.mapFromScene(p.x() - GAP / 2, 0).x() + side.value()))
            self._at(n)

    def show_rect(self, n, r):
        if n < len(self.pages):
            with self._hush():
                self._bring(n)
                self.ensureVisible(self.pages[n].mapRectToScene(QRectF(r[0], r[1], r[2] - r[0], r[3] - r[1])), 80, 140)
            self._at(n, True)

    def place(self):
        """Position now viewed (page, height within the page at the top of the screen)."""
        n = self.current()
        return n, self.mapToScene(0, 0).y() - self.pages[n].y() + GAP / 2 if self.pages else 0

    def leap(self, go):
        """Go to a distant spot. The current position is recorded so 'Previous view position' can return to it."""
        was, trail = self.place(), self.trail
        go()
        if trail is self.trail and self.pages and not trail._same(was, self.place()):
            trail.leave(was)

    def retrace(self, back=True):
        """Return to the previously viewed position, or go again to the one before returning. False if there is nowhere to go."""
        to = self.trail.step(self.place(), back) if self.pages else None
        if to:
            self.go(*to)
        return bool(to)

    def middle(self):
        """Center of the on-screen part of the current page."""
        p = self.pages[self.current()]
        return p.mapFromScene((p.sceneBoundingRect() & self.mapToScene(self.viewport().rect()).boundingRect()).center())

    def _scrolled(self):
        self.touch()
        self.ahead.start()
        self.popup.hide()
        self.laser.cover()
        self.idle.start()
        if self.pages and not self.hushed:
            self._at(*self._by_scroll())

    def set_zoom(self, z, center=None):
        """center is the mouse position that must stay still while zooming. Without it, zoom around the screen center."""
        z = max(.2, min(5, z))
        if not self.close_editor():
            return
        self.zoom, self.fitted = z, ""
        self.popup.hide()
        # spot that stays still when zooming. Left to QGraphicsView, the page under the mouse changes when pinned at the document end
        at = self.viewport().rect().center() if center is None else center
        spot, under, aim = self.mapToScene(at), None, None
        if center is not None:  # when viewing small there is nowhere to scroll, so it is off at first. Remember the spot first pointed at and align once possible
            aim = self.aim
            if not aim or (aim[0] - center).manhattanLength() > 3:
                p = self.at(center)[0]
                aim = center, p, p.mapFromScene(spot) if p else spot, self.size()
            under = aim[1]
            spot = under.mapToScene(aim[2]) if under else aim[2]
        self.setTransformationAnchor(QGraphicsView.NoAnchor)
        with self._hush():
            self.setTransform(QTransform.fromScale(z * 96 / 72, z * 96 / 72))
            d = self.mapFromScene(spot) - at
            for bar, k in ((self.horizontalScrollBar(), d.x()), (self.verticalScrollBar(), d.y())):
                bar.setValue(bar.value() + k)
        for o in self.overlays():
            o.prepareGeometryChange()
        self.zoomed.emit(z)
        self.idle.start()
        if self.pages and not self.hushed:
            n = self.current()
            if center is None:
                self._stay(n)
            elif self._shown(n) >= .5 or under and under.n == n and self._shown(n) > 0:
                self._at(n, self.clicked)
            elif under and self._shown(under.n) > 0:  # zoomed while pointing at another page with the mouse
                self._at(under.n, True)
            else:
                self._at(*self._by_scroll())
        self.aim = aim

    def _fit_zoom(self, whole):
        p = self.pages[self.current()]
        z = (self.width() - self.verticalScrollBar().sizeHint().width() - 4) / (self.sceneRect().width() * 96 / 72)
        if whole:
            h = max(q.h for r in self.rows() if p in r for q in r if q)
            z = min(z, (self.height() - 4) / ((h + GAP) * 96 / 72) if self.single else (self.height() - 24) / (h * 96 / 72))  # in page-by-page view, no scroll range may remain so that flipping works right away
        return max(.2, min(5, z))

    def fit(self, whole=False):
        if self.pages:
            with self._hush():
                self.set_zoom(self._fit_zoom(whole))
                self.fitted = "page" if whole else "width"
                self.go(self.current())
                self._center()

    def _center(self):
        bar = self.horizontalScrollBar()
        bar.setValue((bar.minimum() + bar.maximum()) // 2)

    def resizeEvent(self, e):
        aim = self.aim if self.aim and self.aim[3] == self.size() else None  # if only a scroll bar appeared while zooming, keep it
        with self._hush():
            super().resizeEvent(e)
        self.laser.cover()
        if self.pages:
            self._stay(self.current())
        self.aim = aim
        self._place_editor()
        self.fit_timer.start()

    def _place_editor(self):
        """When the window size changes, fit the editor to its position in the document."""
        if self.editor and self.editor.spot:
            n, x, y = self.editor.spot
            top = self.mapFromScene(self.pages[n].mapToScene(x, y))
            self.editor.move(top.x() - 2, top.y() - 2)
            if self.editor.bar:
                self.editor.bar.place()

    def _refit(self):
        """When the window or side panel size changes, refit the fitted zoom. The viewing position is kept."""
        how = self.fitted
        if not how or not self.pages or self.editor or self.hold_fit:  # called again when the editor closes
            return
        if QApplication.mouseButtons():  # positions go off if the zoom changes during a drag
            return self.fit_timer.start(120)
        z = self._fit_zoom(how == "page")
        if abs(z - self.zoom) < .002:
            return
        n, y = self.current(), self.mapToScene(0, 0).y()
        whole = how == "page" and self.seen > .99
        with self._hush():
            self.set_zoom(z)
            self.fitted = how
            self.verticalScrollBar().setValue(int(self.mapFromScene(0, y).y() + self.verticalScrollBar().value()))
            self._center()
        self.go(n) if whole and self._shown(n) < .99 else self._stay(n)  # a page that was fully visible stays fully visible

    def _shown(self, n):
        """How much of a page is visible on screen. 1 if the whole page shows or it fills the screen."""
        if not self.pages[n].isVisible():
            return 0
        see, p = self.mapToScene(self.viewport().rect()).boundingRect(), self.pages[n].sceneBoundingRect()
        both = see & p
        return both.width() / max(1, min(see.width(), p.width())) * both.height() / max(1, min(see.height(), p.height()))

    def step(self, d):
        """Go to the previous or next page. In two-page view, flip two pages at a time."""
        rows, n = [[p.n for p in r if p] for r in self.rows()], self.current()
        i = next((i for i, r in enumerate(rows) if n in r), 0) + d
        if 0 <= i < len(rows):
            self.go(rows[i][0])
            return True

    def _over(self, d):
        """In page-by-page view, once the end of a page is reached, flip to the previous (-1) or next (1) page. True if flipped or there is nowhere further."""
        bar = self.verticalScrollBar()
        if not self.single or not self.pages or bar.value() != (bar.maximum() if d > 0 else bar.minimum()):
            return False
        if self.dragging():  # keep what is being dragged from being hidden
            return True
        if self.close_editor() and self.step(d) and d < 0:
            with self._hush():
                bar.setValue(bar.maximum())
        return True

    def wheelEvent(self, e):
        d = e.angleDelta().y()
        if e.modifiers() & Qt.ControlModifier:
            self.set_zoom(self.zoom * (1.12 if d > 0 else 1 / 1.12), e.position().toPoint())
            return
        bar = self.verticalScrollBar()
        if self.single and self.pages and d and bar.value() == (bar.maximum() if d < 0 else bar.minimum()):
            self.spun = d + (self.spun if self.spun * d > 0 else 0)  # touchpads send small amounts many times
            if abs(self.spun) >= 120:
                self.spun = 0
                self._over(1 if d < 0 else -1)
            return e.accept()
        self.spun = 0
        super().wheelEvent(e)

    # ----- Edit history -----
    def hold(self):
        """Remember the state when a drag starts, and add it to undo only if something actually changed."""
        if self.held is None and self.doc:
            self.held = copy.deepcopy(self.doc.items)

    def snap(self, o, free=False):
        """If an edge or center of what is dragged nearly lines up with another item on the same page or the page center, snap to it and show a line. Dragging with
        Alt does not snap."""
        ms, r = [i for i in self.scene().selectedItems() if isinstance(i, Overlay)], QRectF()
        self.guides = []
        for i in ms:
            r |= i.mapRectToScene(i.look())
        page = next((q for q in self.pages if q.isVisible() and q.sceneBoundingRect().contains(r.center())), o.parentItem())  # if moving to another page, snap to that page
        if not free and ms and page:
            whole = page.mapRectToScene(QRectF(0, 0, page.w, page.h))
            rest = [i.mapRectToScene(i.look()) for i in page.childItems() if isinstance(i, Overlay) and not i.isSelected() and i is not self.ghost and i is not self.temp]
            near, move = 5 / self.px(), [0.0, 0.0]
            for k in (0, 1):
                ends = (lambda q: (q.left(), q.center().x(), q.right())) if k == 0 else (lambda q: (q.top(), q.center().y(), q.bottom()))
                to = [(ends(whole)[1], whole)] + [(v, q) for q in rest for v in ends(q)]
                best = min(((abs(v - a), v - a, v, q) for a in ends(r) for v, q in to), key=lambda x: x[0], default=None)
                if best and best[0] <= near:
                    move[k] = best[1]
                    q = best[3] if best[3] is whole else best[3] | r.translated(move[0], move[1])
                    self.guides.append(QLineF(best[2], q.top(), best[2], q.bottom()) if k == 0 else QLineF(q.left(), best[2], q.right(), best[2]))
            if any(move):
                for i in ms:
                    i.moveBy(*move)
        self.viewport().update()

    def arrange(self, how):
        """Align or evenly space the selection. Overlapping ones move together, so a photo and its cover do not separate. Items on different pages are aligned per page."""
        self.finish_move()
        its, by = {id(o.m): o for o in self.overlays()}, {}
        for g in piles(self.selected()):
            r = QRectF()
            for m in g:
                r |= area(m)
            by.setdefault(g[0].page, []).append((g, r))
        k = how in ("top", "middle", "bottom", "down")  # 0 moves horizontally, 1 vertically
        low, long = (lambda r: r.y() if k else r.x()), (lambda r: r.height() if k else r.width())
        self.hold()
        for gs in by.values():
            a, b = min(low(r) for _, r in gs), max(low(r) + long(r) for _, r in gs)
            if how in ("across", "down"):
                gs.sort(key=lambda x: low(x[1]) + long(x[1]) / 2)
                gap = (b - a - sum(long(r) for _, r in gs)) / max(1, len(gs) - 1)
            for g, r in gs:
                to = a if how in ("left", "top", "across", "down") else b - long(r) if how in ("right", "bottom") else (a + b - long(r)) / 2
                if how in ("across", "down"):
                    a += long(r) + gap
                for m in g:
                    its[id(m)].moveBy(*((0, to - low(r)) if k else (to - low(r), 0)))
        self.settle()
        self.commit_hold()

    def set_night(self, on):
        """Whether pages are shown dark while the screen is in dark mode. Only what is painted on screen changes."""
        self.night = on
        self.viewport().update()

    def _photos(self, n):
        """Rectangles of the photos on page n that keep their colors in the dark. Scans and pictures with see-through parts turn dark with the paper."""
        if n not in self.bright and FZ.acquire(blocking=False):
            try:
                page = self.fdoc[n]
                got = page.get_image_info() if page.get_images() else ()
                rs = [fitz.Rect(i["bbox"]) * page.rotation_matrix & page.rect for i in got if not i.get("has-mask")]
                rs = [r for r in rs if min(r.width, r.height) > 24 and abs(r) < abs(page.rect) * .6]
                self.bright[n] = [QRectF(r.x0, r.y0, r.width, r.height) for r in rs] if len(rs) <= 60 else []
            except engine.BAD:
                self.bright[n] = []
            finally:
                FZ.release()
        return self.bright.get(n, ())

    def _darken(self, p):
        """Turns the colors of the visible pages around, right where they are painted. Nothing is drawn or stored again, so scrolling stays as fast."""
        t, room = self.viewportTransform(), p.clipBoundingRect() if p.hasClipping() else None
        for n in self.visible_pages():
            page = self.pages[n]
            box = t.mapRect(page.mapRectToScene(QRectF(0, 0, page.w, page.h))).toAlignedRect()
            area_ = QRegion(box)
            for r in self._photos(n):
                area_ -= QRegion(t.mapRect(page.mapRectToScene(r)).toAlignedRect())
            for m in self.doc.items if self.doc else ():
                if type(m) is Picture and m.page == n and not m.stamp and not m.angle and self.held is None and self._full(m.png):
                    area_ -= QRegion(t.mapRect(page.mapRectToScene(area(m))).toAlignedRect())
            p.save()
            p.resetTransform()
            for r in area_ if room is None else area_ & t.mapRect(room).toAlignedRect().adjusted(-1, -1, 1, 1):
                p.setCompositionMode(QPainter.CompositionMode_Difference)
                p.fillRect(r, Qt.white)
                p.setCompositionMode(QPainter.CompositionMode_Lighten)  # Not quite black, which is easier on the eyes
                p.fillRect(r, QColor(theme.NIGHT))
            p.restore()

    def _full(self, png):
        """Whether an added picture has no see-through parts."""
        k = hash(png)
        if k not in self.solid:
            self.solid[k] = engine.solid(png)
        return self.solid[k]

    def drawForeground(self, p, rect):
        if self.night and theme.dark and not self.true_colors and self.pages:
            self._darken(p)
        if self.band:
            c = QColor(theme.ACCENT)
            pen = QPen(c, 1)
            pen.setCosmetic(True)
            p.setPen(pen)
            c.setAlpha(30)
            p.setBrush(c)
            p.drawRect(self.band)
        if self.guides:
            pen = QPen(QColor(theme.MARK), 1)
            pen.setCosmetic(True)
            p.setPen(pen)
            p.drawLines(self.guides)

    def settle(self):
        """Write the positions of moved items to the model. Overlapping ones move together to the page holding the center of the whole."""
        its = {id(o.m): o for o in self.scene().selectedItems()}
        for g in piles(self.selected()):
            r = QRectF()
            for m in g:
                r |= its[id(m)].mapRectToScene(its[id(m)].rect())
            page = next((p for p in self.pages if p.isVisible() and p.sceneBoundingRect().contains(r.center())), None)
            for m in g:
                its[id(m)].settle(page)

    def _restack(self):
        """Match the on-screen page and stacking order with doc.items, which is used when saving."""
        by, last = {id(o.m): o for o in self.overlays()}, {}
        for m in reversed(self.doc.items):
            o = by.get(id(m))
            if not o:
                continue
            if o.parentItem() is not self.pages[m.page]:
                o.setParentItem(self.pages[m.page])
            if m.page in last:
                o.stackBefore(last[m.page])
            last[m.page] = o

    def commit_hold(self):
        """Commit moved or resized items at their current position. If any went completely off the page, put all of them, including those moved along, back where
        they were; mosaics rebuild their pattern at the new position."""
        if self.held is not None and self.held != self.doc.items:
            moved = [(m, old) for m, old in zip(self.doc.items, self.held) if m != old]
            if any(all(map(self.outside, g)) for g in piles([m for m, _ in moved])):  # a cover on a visible photo follows the photo even if it is outside
                self._take_back(moved)
            elif went := [m for m, old in moved if m.page != old.page]:  # what moved to another page goes on top of what was there. Saving does the same
                self.doc.items = [m for m in self.doc.items if not any(m is x for x in went)] + went
                for m, old in moved:  # text detached from a field. Keep it from linking to a field on the page it moved to
                    g = getattr(m, "group", "")
                    if g and m.page != old.page:
                        m.group = ""
                        if g.count(":") == 2 and not any(getattr(i, "group", "") == g for i in self.doc.items):  # leave a cleared mark so the old value of the original field does not reappear
                            x, y = map(float, g.split(":")[1:])
                            if any((v or h) and abs(r.x0 - x) < 1.5 and abs(r.y0 - y) < 1.5 for _, r, v, _, h in self.fields(old.page)):
                                self.doc.items.append(Text(old.page, x, y, "", m.font if isinstance(m, Text) else fonts.home(), group=g))
                self._restack()
                self._hide_fields()
            if self.held:
                self._tuck([m for m, _ in moved], self.doc.items)
            self.blur(self.doc.items, True)
        self.guides = []
        self.viewport().update()  # erase what was drawn beyond the page while moving
        old, self.held = self.held, None
        if old is not None and old != self.doc.items:
            self.doc.push(old)
            self._refresh_blanks()
            self.changed.emit()

    def _tuck(self, ms, every):
        """If a moved dimension's line is on the page but its text is cut off outside, move only the text inward. If a cover straddles it, leave it, as covered text
        could show."""
        for m in ms:
            if not (isinstance(m, Ink) and m.label):
                continue
            from .. import shapes
            (x, y, w, h), page = shapes.label_box(m), self.pages[m.page]
            if (x < 0 or y < 0 or x + w > page.w or y + h > page.h) and not self.outside(m) and not any(isinstance(i, Mask) and i.page == m.page and area(i).intersects(area(m)) for i in every):
                m.spot = shapes.place(m, (page.w, page.h))
                for o in self.overlays():
                    if o.m is m:
                        o.sync()

    def put_down(self, back=False):
        """If dragging can no longer continue because the tool or document changed, end it before the button is released. What was moving is dropped where it is, and
        areas being drawn or selected are discarded. With back, what was moving also returns to its original position."""
        if self._corners:
            self._corners.clear()
        if self.pic and (self.pic.grip or back):
            self.pic.reset()
        self.drag, t, self.temp = None, self.temp, None
        self._end_rub()
        if t:
            self.scene().removeItem(t)
        if self.scene().mouseGrabberItem():
            if back and self.held is not None:
                self._take_back(zip(self.doc.items, self.held))
            at = QCursor.pos()  # report it as a button release. Otherwise the next drag starts from where this one was
            super().mouseReleaseEvent(QMouseEvent(QEvent.MouseButtonRelease, QPointF(self.viewport().mapFromGlobal(at)), QPointF(at), Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
        self.finish_move()

    def finish_drag(self):
        """End the drag as if the button were released. What was moving is dropped where it is, and what was being drawn goes into the document as it now looks.
        Drawings that are too small are discarded."""
        if not self.drag:
            return self.put_down() if self.dragging() else None
        (kind, page, *_), t = self.drag, self.temp
        self.drag = self.temp = self.band = None
        self.viewport().update()
        if kind == "sel":
            return self.strike(self.mode) if self.sel and self.mode != "select" else None
        if kind == "crop":
            return
        m = t.m
        self._end_rub()
        self.scene().removeItem(t)
        if kind in ("pen", "marker"):
            if math.dist(m.points[0], m.points[-1]) > (4 if m.kind else 1) or len(m.points) > 3:
                m.points = thin(m.points)
                self.put_lit([m]) if m.marker else self.add([m], select=False)
        elif m.w > 3 and m.h > 3:
            if kind == "mask":
                self.mask_over([m])
                self.covered.emit()
            elif kind == "erase":
                self.wipe(m.page, [(m.x, m.y, m.x + m.w, m.y + m.h)])
            elif kind == "mosaic":
                self.mosaic(m.page, [(m.x, m.y, m.x + m.w, m.y + m.h)])
            elif kind == "snip":
                self.snipped.emit(m.page, (m.x, m.y, m.x + m.w, m.y + m.h))
            else:
                self.blank_drawn.emit(page.n, (m.x, m.y, m.x + m.w, m.y + m.h))

    def _take_back(self, moved):
        """Put [(moved item, state before moving)] back to before the move."""
        for m, old in moved:
            vars(m).update(copy.deepcopy(vars(old)))
        self._restack()
        for o in self.overlays():
            o.sync()

    def finish_move(self):
        """Commit what was being moved with arrow keys. If a mouse drag is in progress, commit when the button is released."""
        if self.pic:
            self.pic.settle()
        if self.held is not None and not self.scene().mouseGrabberItem():
            self.settle()
            self.commit_hold()

    def outside(self, m):
        """Whether it is off the page and barely visible. Saved as is, it would vanish from the screen and remain only in the file."""
        r = area(dataclasses.replace(m, label="") if isinstance(m, Ink) and m.label else m)  # a dimension counts as out when its line is out
        seen = r & QRectF(0, 0, self.pages[m.page].w, self.pages[m.page].h)
        return seen.width() < min(1, r.width()) * .9 or seen.height() < min(1, r.height()) * .9

    def pull_in(self, ms):
        """If items copied from a large page land outside a smaller one, move them all inward by the same amount. Those still outside are moved together with what
        they overlap."""
        def pull(g):
            r, p = QRectF(), self.pages[g[0].page]
            for m in g:
                r |= area(m)
            for m in g:
                shift(m, max(-r.x(), min(0, p.w - r.right())), max(-r.y(), min(0, p.h - r.bottom())))
        if any(map(self.outside, ms)):
            pull(ms)
            for g in piles(ms):
                if all(map(self.outside, g)):
                    pull(g)
        self._tuck(ms, [*self.doc.items, *ms])

    def add(self, items, select=True):
        if select:  # covers placed to fit the document's text or images must not be moved
            self.pull_in(items)
        self.doc.push()
        self.doc.items.extend(items)
        try:
            self.blur([m for m in items if getattr(m, "block", 0) and not m.png])  # pasted mosaics arrive without a pattern
            self.show_items(items if select else ())
        except Exception:  # if something that cannot be drawn stays in the document, saving fails too
            self.doc.swap(self.doc.undo, [])
            self.show_items()
            raise
        self.changed.emit()

    def put_lit(self, ms, toggle=False):
        """Draw highlighter strokes. Over earlier ones they clear when drawn the other way, and never add up to a darker colour. With toggle, they also clear when all of
        it was highlighted already."""
        from .. import lit
        if not ms:
            return
        n, old = ms[0].page, []
        if self.lift and any(map(lit.flat, ms)):  # Strokes saved into the page earlier take part too
            with FZ:
                old = [w for w in lit.written(self.fdoc[n]) if any(lit._under(w[0], m) for m in ms)]
        old = [] if old and not self.lift(n, [w[1] for w in old]) else old
        if not old:
            self.doc.push()
        items = [*(w[0] for w in old), *self.doc.items]  # What was in the page lies below everything
        for m in toggle and lit.again(items, ms) or ms:
            items = lit.draw(items, m)
        self.doc.items = items
        self.show_items()
        self.changed.emit()

    def _show_rub(self):
        """While dragging back over highlighter strokes, show them already shortened."""
        from .. import lit
        m = self.temp.m
        gone = lit.rubbed([i for i in self.doc.items if i.page == m.page], m)
        kept = [i for i in lit.draw(gone, m) if i is not m] if gone else []
        self._end_rub()
        if gone:
            page = self.pages[m.page]
            self.rub = [o for o in self.overlays() if any(o.m is i for i in gone)], [Overlay(i, self, page) for i in kept]
            for o in self.rub[0]:
                o.setVisible(False)
        self.temp.setVisible(not gone)

    def _end_rub(self):
        for o in self.rub[0]:
            o.setVisible(True)
        for o in self.rub[1]:
            self.scene().removeItem(o)
        self.rub = (), ()

    def remove(self, items):
        gone = [m for m in self.doc.items if any(m is x or m.__dict__.get("group") and m.__dict__.get("group") == x.__dict__.get("group") for x in items)]
        if gone:
            left = [m for m in self.doc.items if not any(m is g for g in gone)]
            if any(isinstance(m, Text) and m.group for m in gone) and (s := self.sums()):  # deleting an entered value also changes what was calculated from it
                try:
                    left = s.drop(self.doc.items, gone, self.look["font"])
                except engine.EditError as e:
                    return self.said.emit(str(e))
                if len(left) == len(self.doc.items) and all(a is b for a, b in zip(left, self.doc.items)):
                    return self.said.emit("자동 계산되는 항목은 삭제할 수 없습니다.")
            self.doc.push()
            self.doc.items = left
            self.show_items()
            for g in {m.group for m in gone if isinstance(m, Text) and m.group} if self.rules[1] else ():
                if g in self.rules[1].keys:
                    self.filled.emit(g)
            self.changed.emit()

    def update_selected(self, **k):
        """Apply a value changed in the settings on the right to the selection."""
        ms = [m for m in self.selected() if all(hasattr(m, a) for a in k)]
        if ms and any(getattr(m, a) != v for m in ms for a, v in k.items()):
            self.doc.push()
            for m in ms:
                change = lambda: vars(m).update(k)
                pinned(m, change) if isinstance(m, Text) and k.keys() & {"font", "size", "bold"} else change()
            for o in self.scene().selectedItems():
                o.sync()
            self.changed.emit()

    def set_block(self, v):
        """Mosaic cell size. Selected mosaics are rebuilt."""
        self.block = v
        self.store.set("mosaic", v)
        ms = [m for m in self.selected() if getattr(m, "block", 0) and m.block != v]
        if ms:
            self.doc.push()
            for m in ms:
                m.block = v
            self.blur(ms)
            self.viewport().update()
            self.changed.emit()

    # ----- Blank fields -----
    def _find_blanks(self):
        """Find blank fields to fill on the visible pages. Done one page at a time when idle."""
        if any(n in self.reading for n in LOOK):  # another thread is reading it. Calling here would freeze the screen until it finishes
            return self.idle.start(100)
        if not self.doc or not self.show_blanks and self.peeked and self.mode != "text" or not FZ.acquire(blocking=False):
            return
        try:
            n = next((n for n in self.visible_pages() if n not in self.blanks), None)
            if n is None:
                return
            try:
                self.blanks[n] = blanks.detect(self.fdoc[n])
            except Exception as e:
                library.log_error(e)
                self.blanks[n] = []
        finally:
            FZ.release()
        if not self.show_blanks:
            first, self.peeked = not self.peeked, True
            return self.spotted.emit(n) if first else self.idle.start(30)
        self._refresh_blanks()
        self.idle.start(30)

    @staticmethod
    def blank_id(b):
        return b.key

    def all_blanks(self, n):
        """Fields of a page. A found field that was renamed or deleted is in extra, so that is used in place of the found one."""
        mine, out = list(self.doc.extra.get(n, [])) if self.doc else [], []
        for b in self.blanks.get(n, []):
            i = next((i for i, x in enumerate(mine) if same_place(x, b.rect)), None)
            out.append(b if i is None else mine.pop(i))
        return [b for b in out + mine if b.kind != GONE]

    def found(self, b):
        """Whether the program found this field. It is still a found field after renaming or deleting, and one added by hand is not."""
        return any(same_place(b, x.rect) for x in self.blanks.get(b.page, [b]))

    def fields(self, n):
        """[(number, rectangle on screen, value, whether it covers what was put into page content, value not visible on screen)] of the form fields originally on the
        page."""
        if n not in self.wids:
            with FZ:
                p = self.fdoc[n]
                try:
                    self.wids[n] = [(w.xref, w.rect * p.rotation_matrix, "" if engine.unseen(w) else str(w.field_value or ""), engine.covers(w), engine.unseen(w) and str(w.field_value or "")) for w in p.widgets() or []]
                except engine.BAD as e:  # a page with broken field info is treated as having no fields. Otherwise every mouse move raises an error
                    library.log_error(e)
                    self.wids[n] = []
        return self.wids[n]

    def on_field(self, b):
        """Whether the field was found from a form field already in the PDF."""
        return not b.own and any(close_to(r, b.rect) for _, r, *_ in self.fields(b.page))

    def field_value(self, b, hidden=False):
        """If the field is a form field already in the PDF, the value it originally held. With hidden, also returns values of hidden fields."""
        return "" if b.own else next(((v or hidden and h or "").replace("\r\n", "\n").replace("\r", "\n") for _, r, v, _, h in self.fields(b.page) if close_to(r, b.rect)), "")

    def sums(self):
        """The document's auto calculations and input formats (calc.Form). None if there are none. Read first when a field is filled, not when the document is opened."""
        if self.rules[0] is not self.doc.data:
            from .. import calc
            got = None
            try:
                with FZ, engine.opened(self.doc.data) as d:  # in fdoc, filled fields are hidden and cannot be told apart from originally hidden ones
                    got = calc.read(d)
            except Exception as e:  # fields can be filled even if the form info is broken
                library.log_error(e)
            self.rules = self.doc.data, got
        return self.rules[1]

    def rule(self, b):
        """Auto calculation and input format (calc.Field) of field b. None if there is none."""
        s = None if b.own or b.kind in ("stamp", "check") else self.sums()
        return s.keys.get(self.blank_id(b)) if s else None

    def locked(self, b):
        """If field b cannot be typed into directly, the text explaining why."""
        f = self.rule(b)
        return {"calc": "다른 입력란의 값으로 자동 계산되는 항목입니다.", "read": "읽기 전용 입력란입니다."}.get(f.locked, "") if f else ""

    def settled(self, items, bs):
        """List of items with new values in fields bs, plus the automatically calculated values."""
        keys = [self.blank_id(b) for b in bs if self.rule(b)]
        return self.sums().settle(items, keys, self.look["font"]) if keys else items

    def value_of(self, b):
        """Text now shown in a field. Lines wrapped because of narrow width are joined again."""
        ms = [m for m in self.doc.items if isinstance(m, Text) and m.group == self.blank_id(b)]
        if ms and (f := self.rule(b)) and b.key in f.hidden:  # text put in an invisible field records only the value
            return f.show(self.sums().raws(self.doc.items)[f.name])[0]
        return blanks.unwrap("\n".join(m.text for m in ms).split("\n"), b.rect[2] - b.rect[0], ms[0].size, fonts.by_menu(ms[0].font, ms[0].bold)) if ms else f.show(f.raw)[0] if self.field_value(b) and (f := self.rule(b)) else self.field_value(b)

    def _hide_fields(self):
        """Hide form fields that were newly filled or cleared. They are removed on save, and if left, the old value would show overlapping the new one."""
        ms = [m for m in self.doc.items if isinstance(m, Text) and m.group and m.page < len(self.pages)] if self.doc else []
        want = {(n, x) for n in {m.page for m in ms} for x, r, _, covers, _ in self.fields(n) if covers and engine.refilled(r, [m for m in ms if m.page == n])}
        new = want ^ set(self.unseen)
        if not new:
            return
        with FZ:
            for k in new:
                old = self.unseen.pop(k, None)
                if old is None:
                    old = self.unseen[k] = self.fdoc.xref_get_key(k[1], "F")[1]
                    old = str(int(old) | 2) if old.isdigit() else "2"
                self.fdoc.xref_set_key(k[1], "F", old)
        for n in {n for n, _ in new}:  # show what was drawn before until redrawn
            self.faces[n] = self.faces.get(n, 0) + 1
            for k in [k for k in self.cache if k[0] == n]:
                self.cache[n, 0] = self.cache.pop(k)
            self.chars.pop(n, None)
            self.pages[n].update()

    def _refresh_blanks(self):
        for its in self.blank_items.values():
            for it in its:
                self.scene().removeItem(it)
        self.blank_items, self.hot = {}, None
        if not self.show_blanks or not self.doc:
            return
        used = {getattr(m, "group", "") for m in self.doc.items if not emptied(m)}
        for p in self.pages:
            self.blank_items[p.n] = [BlankItem(b, p) for b in self.all_blanks(p.n) if self.blank_id(b) not in used]
        self._show_hot(self.mode in ("select", "text"))

    def _show_hot(self, on):
        for its in self.blank_items.values():
            for it in its:
                it.setVisible(on)

    def blank_at(self, page, pt):
        return next((it for it in self.blank_items.get(page.n, []) if it.isVisible() and it.rect().contains(pt)), None) if page else None

    def view_rect(self, page, r):
        return self.mapFromScene(self.pages[page].mapRectToScene(QRectF(r[0], r[1], r[2] - r[0], r[3] - r[1]))).boundingRect()

    def _hover_blank(self):
        if not self.hot or self.editor or self.locked(self.hot.b):
            return
        b = self.hot.b
        self.offer(b, self.view_rect(b.page, b.rect), "")

    def offer(self, b, anchor, typed):
        if b.kind == "stamp":
            rs = library.recent_images(self.store)[:5]
            self.popup.show_for(b, [] if rs else [suggest.Choice("이미지 불러오기", "도장 또는 서명")],
                                lambda r: self.fill(b, r) if isinstance(r, dict) else self.said.emit("load_image"), anchor,
                                images=[(r["name"], library.image_bytes(r), r) for r in rs])
        elif b.kind == "check":
            self.popup.show_for(b, [suggest.Choice("체크 표시 추가")], lambda _: self.fill(b, True), anchor)
        else:
            self.popup.show_for(b, suggest.suggest(re_label(b.label), b.kind, self.vault, typed, self._person()), lambda v: self._picked(b, v), anchor)

    def _person(self):
        """People whose names are already filled in. Used to suggest that person's date of birth and address."""
        for m in self.doc.items:
            if isinstance(m, Text) and m.group and (p := self.vault.person(m.text)):
                return p
        return None

    def _picked(self, b, v):
        typed = ""
        if self.editor:
            typed = self.editor.toPlainText()
            self.editor.over = True
            self.editor.hide()
            self.editor.deleteLater()
            self.editor = None
        self.fill(b, v, typed)

    def items_for(self, b, v):
        """What is needed to put a value into a field. Clearing a form field's original value puts an empty text as the mark."""
        if f := self.rule(b):
            return f.items(next(p for p in f.places if p[2] == self.blank_id(b)), f.read(v, b.label), self.look["font"])
        if b.parts and v and not blanks.split_date(v):
            raise engine.EditError("날짜는 YYYY-MM-DD 형식으로 입력하세요. (예: 2026-12-23)")
        font = self.look["font"]
        return blanks.items_for(b, v, font) or ([Text(b.page, b.rect[0], b.rect[1], "", font)] if b.kind != "check" and self.field_value(b) else [])

    def fill(self, b, v, typed=""):
        """Put a value into a blank field. Replaces what was put before. If it cannot be put, report why, and reopen the editor with the text being written (typed),
        if any."""
        self.finish_move()
        if s := self.locked(b):
            return self.said.emit(s)
        g = self.blank_id(b)
        if b.kind == "stamp":
            items = blanks.items_for(b, None, image=library.image_bytes(v), mm=v["mm"])
        else:
            try:
                items = self.items_for(b, v)
                for m in items:
                    m.group = g
                new = self.settled([m for m in self.doc.items if getattr(m, "group", "") != g] + items, [b])
            except engine.EditError as e:
                self.said.emit(str(e))
                return self.write_blank(b, typed) if typed.strip() else None
            if isinstance(v, str) and b.kind != "date":
                self.vault.used(re_label(b.label), v)
        if b.kind == "stamp":
            for m in items:
                m.group = g
            new = [m for m in self.doc.items if getattr(m, "group", "") != g] + items
        self.doc.push()
        self.doc.items = new
        self.show_items()
        self.filled.emit(g)
        self.changed.emit()

    def dragging(self):
        """Whether a mouse drag is in progress. Grabbing and dragging the document is excluded."""
        return bool(self.drag or self.scene().mouseGrabberItem() or self.pic and self.pic.grip)

    def blank_of(self, m):
        """The field that text m fills."""
        if not getattr(m, "group", ""):
            return None
        b = next((b for b in self.all_blanks(m.page) if self.blank_id(b) == m.group), None)
        if not b and isinstance(m, Text) and (s := self.sums()) and (f := s.keys.get(m.group)):  # keep calculations and formats even if this page's fields have not been found yet
            b = blanks.Blank(m.page, next(p[1] for p in f.places if p[2] == m.group), f.name.split(".")[-1], "text")
        return b

    def retyped(self, hs, new):
        """When replacing found spots hs with new, fields with a calculation or format are changed exactly as when typed.
        (spots not in such fields, {name of field to change: spots found}, spots not changed because covered, [(reason not changed, number of spots)], function
        making the list after the change)."""
        s, mine, rest = self.sums(), {}, []
        for h in hs:
            g = None
            if s and isinstance(h[1], tuple):
                g = g if (g := getattr(h[1][0], "group", "")) in s.keys else None
            elif s and (f := s.fields.get(getattr(h[1], "name", None))):
                g = next(p[2] for p in f.places if p[2] not in f.hidden)
            mine.setdefault(g, []).append(h) if g else rest.append(h)
        texts, bad, ok, veiled = {}, {}, {}, []
        for g, own in mine.items():
            f, ms = s.keys[g], [m for m in self.doc.items if getattr(m, "group", "") == g]
            n, r, *_ = next(p for p in f.places if p[2] == g)
            r, at = fitz.Rect(r), max((k for k, m in enumerate(self.doc.items) if any(m is x for x in ms)), default=0)
            if any(isinstance(m, Mask) and m.page == n and r.intersects((m.x, m.y, m.x + m.w, m.y + m.h)) for m in self.doc.items[at:]):
                veiled += own  # changing covered text would push covered characters outside
                continue
            b = next((x for x in self.all_blanks(n) if self.blank_id(x) == g), blanks.Blank(n, tuple(r), f.name.split(".")[-1], "text"))
            why = "자동 계산되거나 읽기 전용인 입력란" if f.locked else ""
            if not why:
                from ..fieldedit import InField, swap
                value = self.value_of(b)
                spots = [k for k, c in enumerate(value) if not c.isspace()]

                def place(h):
                    """Which character of the value a spot found in placed text corresponds to. Spaces may differ from line wrapping, so they are not counted."""
                    m, k = h[1]
                    k = len("".join("".join([*(x.text for x in ms[:next(i for i, x in enumerate(ms) if x is m)]), *m.text.split("\n")[:k], h[4][:h[2]]]).split()))
                    return (*h[:1], InField(f.name, value, spots[k], spots[k + len("".join(h[4][h[2]:h[5]].split())) - 1] + 1), *h[2:])
                text = swap([place(h) if isinstance(h[1], tuple) else h for h in own], new)
                try:
                    if text is None:
                        why = "일부만 따로 바꿀 수 없는 입력란"
                    else:
                        f.read(text, b.label)
                        texts[g], ok[g] = (text, b.label), own
                except engine.EditError as e:
                    why = str(e)
            if why:
                bad[why] = bad.get(why, 0) + len(own)
        return rest, ok, veiled, [*bad.items()], lambda items: s.retype(items, texts, self.look["font"]) if texts else items

    # ----- Writing -----
    def close_editor(self, keep=True):
        """Close the editor. False if the typed text could not be put into the field and the editor opened again."""
        if self.editor:
            self.editor.finish(keep)
            self.fit_timer.start()  # if the window was resized while typing, fit to it now
        return self.editor is None

    def _done_writing(self):
        """On a click in the document, close the editor and put the typed text in. That rebuilds the page, so do it before looking at what was clicked. True to go on
        with the click."""
        down = QApplication.mouseButtons()
        if not self.close_editor():
            return False
        self.wrote.emit()
        return QApplication.mouseButtons() == down  # if the button was released while the question window was up, do not drag

    def open_editor(self, page, x, y, w, h, text, size, one_line, done, blank=None, font=None, bold=False, color="#000000", style=None):
        if not self.close_editor():
            return
        self.let_pic()  # Otherwise finishing both at once would drop one of the two changes
        ed = Editor(self, one_line)
        self.editor = ed
        k = self.px()

        def dress(name, size, bold, color):
            path, idx = fonts.by_menu(name, bold)
            fam = name if idx or fonts.varied(path, idx) else QRawFont(path, 12).familyName()
            f = QFont(fam)
            f.setPixelSize(max(9, round(size * k)))
            f.setBold(bold)
            ed.setFont(f)
            back = "#000000" if style and QColor(color).lightness() > 190 else "#ffffff"  # White text would be invisible on white
            ed.setStyleSheet(f"QPlainTextEdit {{ font-family: '{fam}'; font-size: {f.pixelSize()}px; font-weight: {700 if bold else 400}; color: {color};"
                             f" background: {back}; border: 1px solid {theme.MARK}; border-radius: 0; padding: 0; }}")
        if style:
            from .stylebar import StyleBar
            bar = ed.bar = StyleBar(self, ed, style)
            dress(style["font"], size, style["bold"], style["color"])

            def redress():
                now = bar.now
                dress(now["font"], size * now["size"] / style["size"], now["bold"], now["color"])
                grow()
            bar.changed.connect(redress)
        else:
            dress(font or self.look["font"], size, bold, color)
        ed.setPlainText(text)
        top = self.mapFromScene(self.pages[page].mapToScene(x, y))

        def grow():
            fm, ls = ed.fontMetrics(), ed.toPlainText().split("\n")
            ed.resize(int(max(w * k, max(fm.horizontalAdvance(raw(s)) for s in ls) + 24, 60)), int(max(h * k, len(ls) * fm.lineSpacing() + 8)))
            if blank:
                self.offer(blank, ed.geometry(), ed.toPlainText())
            if ed.bar:
                ed.bar.place()
        ed.move(top.x() - 2, top.y() - 2)
        ed.spot = page, x, y
        ed.textChanged.connect(grow)

        def end(s, following):
            if self.editor is ed:
                self.editor = None
            self.popup.hide()
            if s != "\0":
                done(s)
            if following and blank and not self.editor:
                self.next_blank(blank)
        ed.done.connect(end)
        ed.show()
        ed.setFocus()
        ed.selectAll() if text else None
        grow()
        if ed.bar:
            ed.bar.show()

    def next_blank(self, b):
        rest = [it.b for p in self.pages for it in sorted(self.blank_items.get(p.n, []), key=lambda i: (round(i.b.rect[1] / 6), i.b.rect[0]))
                if it.b.kind not in ("stamp", "check") and not self.locked(it.b) and (p.n, round(it.b.rect[1] / 6), it.b.rect[0]) > (b.page, round(b.rect[1] / 6), b.rect[0])]
        if rest:
            self.show_rect(rest[0].page, rest[0].rect)
            self.write_blank(rest[0])

    def write_blank(self, b, typed=""):
        """Type directly into the field. typed is the text that could not be put in, to be kept in the reopened editor."""
        if s := self.locked(b):
            return self.said.emit(s)
        if b.kind == "check":
            return self.fill(b, True)
        if b.kind == "stamp":
            return self.offer(b, self.view_rect(b.page, b.rect), "")
        old = "" if b.parts else self.value_of(b)
        r = b.rect
        size = b.size or max(8, min(11, (r[3] - r[1]) * .62))
        self.open_editor(b.page, r[0], r[1], r[2] - r[0], r[3] - r[1], typed or old, size, r[3] - r[1] < size * 2.6,
                         lambda s: self.fill(b, s, s) if s.strip() != old.strip() else None, blank=b)
        if typed:  # clear the selection so that further typing does not replace the text
            self.editor.moveCursor(QTextCursor.End)

    def look_near(self, n, x, y):
        """Look (font, size, bold, color) of the printed text nearest to (x, y), or None if there is none close by. Text recognized on a scanned page has no look of
        its own."""
        best = None
        for ln in self.page_chars(n):
            cs = [c for c in ln if c["seen"] and not c["c"].isspace() and c["dir"][0] > .99]
            if not cs:
                continue
            far = lambda c: math.hypot(max(c["r"].x0 - x, x - c["r"].x1, 0) / 2, max(c["r"].y0 - y, y - c["r"].y1, 0))  # what is on the same line counts as closer
            k = min(range(len(cs)), key=lambda i: far(cs[i]))
            if far(cs[k]) < (best[0] if best else 72) and not self.under_cover(n, QRectF(cs[k]["r"].x0, cs[k]["r"].y0, cs[k]["r"].width, cs[k]["r"].height)):
                best = far(cs[k]), cs[max(0, k - 6):k + 7]
        if not best:
            return None
        st = textedit.style_of(best[1])
        if QColor(st["color"]).lightness() > 150:  # light text from a dark heading would be invisible on white paper
            at = self.mapFromScene(self.pages[n].mapToScene(x, y))
            if abs(QColor(self.color_at(at)[0]).lightness() - QColor(st["color"]).lightness()) < 80:
                st["color"] = self.look["color"]
        return st

    def write_text(self, page, x, y):
        """Open the text box where the page was clicked. Its first line is centered on y."""
        st = dict(self.look) | (self.match_near and self.look_near(page, x, y) or {})
        y -= st["size"] * .7

        def done(s):
            if s.strip():
                library.remember_phrase(self.store, s)
                self.add([Text(page, x, y, s.rstrip(), st["font"], st["size"], st["color"], st["bold"])])
        near = blanks.Blank(page, (x, y, x + 200, y + st["size"] * 1.4), lb := self.label_near(page, x, y + st["size"] / 2), suggest.kind_of(lb) if lb else "text")
        self.open_editor(page, x, y, 90, st["size"] * 1.4, "", st["size"], False, done, font=st["font"], bold=st["bold"], color=st["color"], blank=None)
        if lb:
            ed = self.editor

            def tell():
                if self.editor is ed:
                    cs = suggest.suggest(lb, near.kind, self.vault, ed.toPlainText(), self._person())
                    self.popup.show_for(ed, cs, lambda v: (ed.setPlainText(v), ed.finish()), ed.geometry())
            ed.textChanged.connect(tell)
            tell()

    def label_near(self, page, x, y):
        """Label of the cell to the left of where the user is about to write."""
        s, last = "", None
        for ln in self.page_chars(page):
            cs = [c for c in ln if c["r"].y0 - 3 < y < c["r"].y1 + 3 and c["r"].x1 <= x + 4 and x - c["r"].x1 < 170]
            for c in cs:
                if last is not None and c["r"].x0 - last > c["size"] * 2.5:
                    s = ""
                s, last = s + c["c"], c["r"].x1
        return s.strip(" :：")[-12:]

    def rewrite(self, m):
        b = self.blank_of(m)
        if b:
            return self.write_blank(b)
        if isinstance(m, Patch):
            return self._rewrite_patch(m)
        w, h = text_size(m)

        def done(s):
            if not s.strip():
                self.remove([m])
            elif s != m.text:
                self.doc.push()
                pinned(m, lambda: setattr(m, "text", s.rstrip()))
                self.show_items([m])
                self.changed.emit()
        self.open_editor(m.page, m.x, m.y, w, h, m.text, m.size, False, done, font=m.font, bold=m.bold, color=m.color)

    # ----- selecting page content text -----
    def _rewrite_patch(self, m):
        """Edit again the text that was modified on a scanned page."""
        from .. import patch
        if patch.held(m, self.doc.items):
            return self.said.emit(textedit.LOCKED)
        size = m.look["size"]

        def done(s):
            try:
                self.retext(m, s.strip())
            except engine.EditError as e:
                self.said.emit(str(e))
        self.open_editor(m.page, m.x + m.ax, m.y + m.ay - size, patch.pens(m.text, m.look)[1], size * 1.3, m.text, size, True, done)

    def retext(self, m, s):
        """Change the content of the modified text m to s. An empty string deletes it."""
        if not s.strip():
            return self.remove([m])
        if s != m.text:
            was = copy.deepcopy(self.doc.items)
            self.refit(m, s)
            self.doc.push(was)
            self.show_items([m])
            self.changed.emit()

    def refit(self, m, s):
        """Change the content of m and fit it to the same line. If it does not fit, leave it unchanged and raise EditError."""
        from .. import patch
        ms = [i for i in self.doc.items if isinstance(i, Patch)]
        was = [dict(vars(i)) for i in ms]
        try:
            patch.refit(m, s, self.page_chars(m.page), self.doc.items, self.pages[m.page].w)
        except engine.EditError:
            for i, v in zip(ms, was):
                vars(i).update(v)
            raise

    def tune(self, m, **k):
        """Adjust the look of modified text and redraw at once. A run of adjustments is committed together in commit_hold. Text touching a redaction is not changed if
        its width would differ, since that would expose covered characters."""
        from .. import patch
        if patch.held(m, self.doc.items):
            return self.said.emit(textedit.LOCKED)
        if k.get("font"):
            face = fonts.by_menu(k["font"])
            if lack := fonts.missing("".join(m.text.split()), *face):
                return self.said.emit(f"선택한 글꼴에 일부 문자가 없습니다({' '.join(lack)}). 다른 글꼴을 선택하세요.")
        self.hold()
        m.tune = {a: v for a, v in {**m.tune, **k}.items() if v}
        patch.draw(m)
        for o in self.overlays():
            if o.m is m:
                o.sync()

    def page_chars(self, n):
        if n not in self.chars:
            with FZ:
                self.chars[n] = engine.page_lines(self.fdoc[n])
        return self.chars[n]

    def body_chars(self, n):
        """page_chars without the text of fields and annotations. Used when editing page content."""
        if n not in self.printed:
            with FZ:
                self.printed[n] = textedit.body_lines(self.doc.data, n) if self.fdoc[n].annot_xrefs() else None
        return self.page_chars(n) if self.printed[n] is None else self.printed[n]

    def _char_at(self, n, pt):
        best = None
        for i, ln in enumerate(self.page_chars(n)):
            y0, y1 = min(c["r"].y0 for c in ln), max(c["r"].y1 for c in ln)
            dy = 0 if y0 <= pt.y() <= y1 else min(abs(pt.y() - y0), abs(pt.y() - y1))
            for j, c in enumerate(ln):
                d = (dy, abs((c["r"].x0 + c["r"].x1) / 2 - pt.x()))
                if best is None or d < best[0]:
                    best = (d, i, j)
        return best[1:] if best else None

    def _mark_selection(self):
        n, a, b = self.sel
        a, b = min(a, b), max(a, b)
        rects = []
        for i, ln in enumerate(self.page_chars(n)):
            part = [c for j, c in enumerate(ln) if a <= (i, j) <= b]
            if part:
                rects.append((min(c["r"].x0 for c in part), min(c["r"].y0 for c in part), max(c["r"].x1 for c in part), max(c["r"].y1 for c in part)))
        self.marks = {n: [("#592350c8", rects)]}
        self.pages[n].update()

    def selected_text(self, flowing=False):
        """Text selected by dragging. Leaves out text in covered or erased areas, which is deleted on save. With flowing, the lines of a paragraph are joined."""
        if not self.sel:
            return ""
        n, a, b = self.sel
        a, b = min(a, b), max(a, b)
        masks = [area(m) for m in self.doc.items if isinstance(m, Mask) and m.page == n]

        def seen(r):  # same criterion as engine._strips
            return not any(m.intersects(QRectF(r.x0 + r.width * .2, r.y0 + r.height * .3, r.width * .6, r.height * .4)) for m in masks)
        rows = [(cs, ln) for i, ln in enumerate(self.page_chars(n)) if a[0] <= i <= b[0] and (cs := [c for j, c in enumerate(ln) if a <= (i, j) <= b and seen(c["r"])])]
        if flowing:
            from .. import flow
            return flow.joined(rows, self.page_chars(n))
        return "\n".join("".join(c["c"] for c in cs) for cs, _ in rows)

    def selected_rects(self):
        """(page, rectangle per line) of the characters selected by dragging."""
        return (self.sel[0], [r for _, rs in self.marks.get(self.sel[0], []) for r in rs]) if self.sel else (0, [])

    def sees_selection(self):
        """Whether the drag-selected text is visible on screen. The user may have scrolled to another page after selecting."""
        n, rects = self.selected_rects()
        return any(self.view_rect(n, r).intersects(self.viewport().rect()) for r in rects)

    def drop_selection(self):
        self.sel, self.marks = None, {}
        self.viewport().update()

    def wipe(self, n, rects):
        """Erase with the same color as the background."""
        out, left = [], False
        with FZ:
            page = self.fdoc[n]
            for r in rects:
                color, png = engine.surround(page, r)
                box = r[0], r[1], r[2] - r[0], r[3] - r[1]
                out.append(Mask(n, *box, color, True, png, spot=box if png and engine.text_only(page, r) else ()))
                left = left or bool(out[-1].spot) and any(s.intersects(r) and fitz.Rect(r) not in s for s in engine.bent(page))
        self.add(out, select=False)
        if left:
            self.said.emit("텍스트만 삭제했습니다. 선으로 그린 서명이나 도형도 삭제하려면 전체가 선택 영역에 들어오도록 드래그하세요.")

    def tint_covers(self, ms, step=lambda i, n: None):
        """Give covers their color. If no color is set, use the surrounding background color of each spot."""
        by = {}
        for m in ms:
            by.setdefault(m.page, []).append(m)
        for k, n in enumerate(sorted(by)):
            step(k, len(by))
            mine = by[n]
            got = [[self.mask_color]] * len(mine) if self.mask_color else self._near(n, self.doc.items, mine, 1)
            for m, colors in zip(mine, got):
                m.color = colors[0]

    def mask_over(self, ms, tinted=False):
        """Cover with a single color. tinted tells whether the covers already have their color."""
        if not tinted:
            self.tint_covers(ms)
        for m in ms:
            m.label = self.cover_label
        self.last_cover, self.batch = ms[-1].uid, {m.uid for m in ms}
        self.add(ms, select=False)

    @contextlib.contextmanager
    def _seen_page(self, n, items):
        """Page n including items. Used to read the colors shown on screen."""
        under = [dataclasses.replace(i, page=0) for i in items if i.page == n]
        with FZ:
            if not under:
                yield self.fdoc[n]
                return
            with engine.fitz.open() as d:
                engine.copy_pages(d, self.fdoc, from_page=n, to_page=n)
                data = engine.render(d.tobytes(), under, draft=True)
            with engine.opened(data) as d:
                yield d[0]

    def covered_last(self):
        """The redaction just made. None if it is gone because of undo or deletion."""
        return next((i for i in self.doc.items if isinstance(i, Mask) and i.uid == self.last_cover), None) if self.doc else None

    def covered_together(self):
        """The redactions made in the last step that are still there."""
        return [i for i in self.doc.items if isinstance(i, Mask) and i.uid in self.batch] if self.doc and self.covered_last() else []

    def near(self, m):
        """Color around the covered area."""
        at = next((k for k, i in enumerate(self.doc.items) if i is m), len(self.doc.items))
        return self._near(m.page, self.doc.items[:at], [m])[0]

    def _near(self, n, items, ms, *most):
        """Surrounding color for each of ms on page n including items."""
        find = lambda page: [engine.near_colors(page, (m.x, m.y, m.x + m.w, m.y + m.h), *most) for m in ms]
        try:
            with self._seen_page(n, items) as page:
                return find(page)
        except (engine.EditError, *engine.BAD) as e:
            library.log_error(e)
            with FZ:
                return find(self.fdoc[n])

    def point_at(self, b):
        """Scroll the field into view and highlight it."""
        if not self.viewport().rect().contains(self.view_rect(b.page, b.rect)):
            self.show_rect(b.page, b.rect)
        elif b.page != self.current():  # a field on the facing page was picked in two-page view
            self._at(b.page, True)
        for it in (it for its in self.blank_items.values() for it in its):
            on = self.blank_id(it.b) == self.blank_id(b)
            if it.hot != on:
                it.hot = on
                it.update()
            if on:
                self.hot = it

    def paint_cover(self, ms, **new):
        """Change the color or label of redactions."""
        if any(getattr(m, k) != v for m in ms for k, v in new.items()):
            self.doc.push()
            picked = self.selected()
            for m in ms:
                vars(m).update(new, **{"png": b"", "block": 0} if "color" in new else {})
            self.show_items(picked)
            self.changed.emit()

    def mosaic(self, n, rects):
        """Cover with mosaic."""
        out = [Mask(n, r[0], r[1], r[2] - r[0], r[3] - r[1], block=self.block) for r in rects]
        self.blur(out)
        self.add(out, select=False)

    def blur(self, ms, moved=False):
        """Rebuild the mosaic pattern from how the covered spot looks now. With moved, rebuild only those that were moved or resized."""
        for m in ms:
            if not getattr(m, "block", 0):
                continue
            at = next((k for k, i in enumerate(self.doc.items) if i is m), len(self.doc.items))
            if moved and self.held and at < len(self.held) and all(getattr(self.held[at], a, None) == getattr(m, a) for a in ("page", "x", "y", "w", "h")):
                continue
            try:
                with self._seen_page(m.page, self.doc.items[:at]) as page:  # pixelate text and images placed earlier too
                    m.color, m.png = engine.mosaic(page, (m.x, m.y, m.x + m.w, m.y + m.h), m.block)
            except (engine.EditError, *engine.BAD) as e:  # if the pattern cannot be made, cover with a single color; do not keep the pattern from the previous position
                library.log_error(e)
                m.color, m.png = "#808080", b""

    def mark(self, n, rects, color="#66ffb300"):
        old = list(self.marks)
        self.marks = {n: [(color, rects)]} if rects else {}
        for k in {n, *old}:
            if k < len(self.pages):
                self.pages[k].update()

    # ----- mouse -----
    # ----- eyedropper -----
    def pick_color(self, fn):
        """Pass the color at the next click to fn. The current tool and selection do not change."""
        self.picking = fn
        self.setFocus()  # lets Esc cancel
        self.viewport().setCursor(Qt.CrossCursor)
        self._show_hot(False)

    def _picked_color(self, c=None):
        """Return to the previous tool once a color is picked or the pick is cancelled."""
        fn, self.picking = self.picking, None
        self.lens.hide()
        self.viewport().setCursor(self._cursor())
        self._show_hot(self.mode in ("select", "text"))
        if c and fn:
            fn(c)

    def color_at(self, pos):
        """The color shown on screen and the view around it."""
        r = Lens.R
        if self.lens.isVisible() and self.lens.geometry().adjusted(-r, -r, r, r).contains(pos):  # keep the magnifier shown earlier from being captured
            self.lens.hide()
        self.true_colors = True  # The color in the document, not the one shown in the dark
        try:
            im = self.viewport().grab(QRect(pos.x() - r, pos.y() - r, 2 * r + 1, 2 * r + 1)).toImage()
        finally:
            self.true_colors = False
        k = im.devicePixelRatio()
        return im.pixelColor(int((r + .5) * k), int((r + .5) * k)).name(), im

    def _look_color(self, pos):
        if not self.at(pos)[0]:
            return self.lens.hide()
        self.lens.show_at(pos, *self.color_at(pos))

    def put_sign(self, page, pt):
        """Insert a check (V), O or X mark centered on the clicked point. The tool stays active so marks can be added one after another."""
        s, k, x, y = self.sign, self.sign["size"] / 2, pt.x(), pt.y()
        ps = {"V": [(-1, -.1), (-.3, .8), (1, -.9)], "O": [(-1, -1), (1, 1)], "X": [(-.9, -.9), (.9, .9), (0, 0), (.9, -.9), (-.9, .9)]}[s["kind"]]
        self.add([Ink(page.n, [(x + a * k, y + b * k) for a, b in ps], s["color"], max(1, s["size"] * .13), kind="oval" if s["kind"] == "O" else "")], select=False)

    def set_mode(self, mode):
        self.put_down()
        self.let_pic()
        self._corners = None
        self.laser.off()
        self.close_editor(True)
        self.picking = self.memo = self.brush = None
        self.lens.hide()
        if self.lit or mode == "body" and self.sel:  # the line to edit cannot be highlighted while a selected word remains
            self.sel, self.lit, self.marks = None, None, {}
            self.viewport().update()
        self.mode = mode
        self.edges = [0.0] * 4
        self._put_frame()
        self.popup.hide()
        self.scene().clearSelection()
        self._drop_ghost()
        self.towing = None
        self._tip(None)
        self.viewport().setCursor(self._cursor())
        for o in self.overlays():
            self._can_move(o)
        self._show_hot(mode in ("select", "text"))

    def _can_move(self, o):
        on = self.mode == "select" or self.mode == "body" and isinstance(o.m, Patch) or isinstance(o.m, {"image": Picture, "text": Text, "note": Note}.get(self.mode, ()))
        o.setFlag(QGraphicsItem.ItemIsMovable, on)
        o.setFlag(QGraphicsItem.ItemIsSelectable, on)
        o.setAcceptedMouseButtons(Qt.LeftButton if on else Qt.NoButton)

    def at(self, pos):
        s = self.mapToScene(pos)
        page = next((p for p in self.pages if p.isVisible() and p.sceneBoundingRect().contains(s)), None)
        return page, page.mapFromScene(s) if page else None

    # ----- page cropping -----
    def _put_frame(self):
        """While cropping, show the area to keep on the current page. The margins stay the same on other pages but the remaining size depends on the page size, so
        report it again."""
        if self.mode != "crop" or not self.pages:
            if self.frame:
                self.scene().removeItem(self.frame)
                self.frame = None
            return
        page = self.pages[self.current()]
        self.frame = self.frame or Frame(self)
        if self.frame.parentItem() is not page:
            self.put_down()
            self.frame.setParentItem(page)
        self.frame.prepareGeometryChange()
        self.frame.update()
        self.framed.emit()

    def set_edges(self, edges):
        self.edges = [max(0.0, float(v)) for v in edges]
        self._put_frame()

    def _drag_frame(self, how, was, start, pt):
        """Drag the area to keep. how is what Frame.grip returned and was is the area before the drag."""
        page, n = self.frame.page(), Frame.LEAST
        x0, y0, x1, y1 = was.x(), was.y(), was.right(), was.bottom()
        x, y = min(max(pt.x(), 0), page.w), min(max(pt.y(), 0), page.h)
        if how == "in":
            dx, dy = (min(max(d, -a), top - b) for d, a, b, top in ((pt.x() - start.x(), x0, x1, page.w), (pt.y() - start.y(), y0, y1, page.h)))
            x0, y0, x1, y1 = x0 + dx, y0 + dy, x1 + dx, y1 + dy
        elif how:
            x0, x1 = min(x, x1 - n) if "l" in how else x0, max(x, x0 + n) if "r" in how else x1
            y0, y1 = min(y, y1 - n) if "t" in how else y0, max(y, y0 + n) if "b" in how else y1
        else:
            a, b = min(max(start.x(), 0), page.w), min(max(start.y(), 0), page.h)
            if abs(x - a) < n or abs(y - b) < n:  # too small: treat as an accidental drag
                return self.set_edges([was.x(), was.y(), page.w - was.right(), page.h - was.bottom()])
            x0, x1, y0, y1 = *sorted((a, x)), *sorted((b, y))
        self.set_edges([x0, y0, page.w - x1, page.h - y1])

    # ----- links and drag-to-move -----
    def _look_up(self, page):
        """Read and keep the links and notes on the page. True if read."""
        if page.n not in self.linked:
            if not FZ.acquire(blocking=False):  # if another task is using the PDF, read next time
                return False
            box = lambda r: QRectF(r.x0, r.y0, r.width, r.height)
            self.linked[page.n], self.memos[page.n] = [], []
            try:
                self.linked[page.n] = [(box(r), to) for r, to in engine.links(self.fdoc[page.n])]
                self.memos[page.n] = [(box(r), *more) for r, *more in engine.memos(self.fdoc[page.n], True)]
            except engine.BAD:
                pass
            finally:
                FZ.release()
        return True

    def link_at(self, page, pt):
        """Target of the link at this position in the document. None if there is none."""
        return next((to for r, to in reversed(self.linked[page.n]) if r.contains(pt)), None) if page and self._look_up(page) else None

    def memo_at(self, page, pt):
        """The note at this position among those already in the document."""
        return next((m for m in reversed(self.memos[page.n]) if m[0].contains(pt) and not self.under_cover(page.n, m[0])), None) if page and self._look_up(page) else None

    def under_cover(self, n, r):
        """Whether a redaction, mosaic or erasure overlaps rectangle r on the page. Notes there are deleted on save, so they must not be readable or editable."""
        return any(isinstance(m, Mask) and m.page == n and area(m).intersects(r) for m in self.doc.items)

    def _tip(self, to):
        """Text shown next to the mouse. to is the link target or the note text, or None."""
        s = "" if not to else to if isinstance(to, str) else f"{to[0] + 1}페이지로 이동"
        s = s and f"<p style='white-space:pre-wrap'>{escape(s if len(s) < 1500 else s[:1500] + '…')}</p>"
        if self.viewport().toolTip() != s:
            self.viewport().setToolTip(s)

    @staticmethod
    def _said(notes):
        """Text shown when hovering over a note. Each reply has its author and time above the text."""
        return "\n\n".join(x for info, s in notes if (x := "\n".join(filter(None, (engine.signature(info), s)))))

    def put_note(self, page, pt):
        """Insert an empty note at position pt on the page."""
        k = engine.NOTE
        m = Note(page.n, min(max(0, pt.x() - k / 2), page.w - k), min(max(0, pt.y() - k / 2), page.h - k), "", self.note_color, info=engine.sign_note(self.author))
        self.add([m])
        self.noted.emit(m)

    def _read(self, page, memo):
        self.memo = memo and (page.n, memo)
        self.read.emit(page.n if page else 0, memo)

    def strike(self, how):
        """Draw an underline (under) or strikethrough (strike) on the selected text."""
        n, rects = self.selected_rects()
        self.drop_selection()
        if rects:
            if n != self.current():  # picked, with two pages visible, on the one not shown in the page number
                self._at(n, True)
            y = lambda r: r[1] + (r[3] - r[1]) * (.94 if how == "under" else .55)
            self.add([Ink(n, [(r[0], y(r)), (r[2], y(r))], self.line, max(.6, (r[3] - r[1]) * .055), kind="line") for r in rects], select=False)

    def _cursor(self):
        """Mouse cursor for the current tool."""
        if self.towing:
            return Qt.ClosedHandCursor
        if self.palm or self.mode == "hand":
            return Qt.OpenHandCursor
        return {"select": Qt.ArrowCursor, "text": Qt.IBeamCursor, "under": Qt.IBeamCursor, "strike": Qt.IBeamCursor, "brush": Qt.IBeamCursor, "laser": Qt.BlankCursor}.get(self.mode, Qt.CrossCursor)

    def _take(self, pos):
        """Start dragging the document to pan."""
        self.popup.hide()
        self.laser.off()
        self._drop_ghost()
        self.lens.hide()
        self.towing = pos, self.horizontalScrollBar().value(), self.verticalScrollBar().value()
        self.viewport().setCursor(self._cursor())

    def _let_go(self):
        self.towing = None
        self.viewport().setCursor(self._cursor())

    def _overlay_at(self, pos):
        return next((i for i in self.items(pos) if isinstance(i, Overlay) and (self.mode in ("body", "brush") or i.acceptedMouseButtons() != Qt.NoButton)), None)

    def _drop_ghost(self):
        if self.ghost:
            self.scene().removeItem(self.ghost)
            self.ghost = None

    def _move_ghost(self, page, pt):
        if not self.image or not page:
            return self._drop_ghost()
        png, mm, ang, stamp = self.image
        pm, _ = self.picture(png)
        w = mm * MM
        h = w * pm.height() / max(1, pm.width())
        m = Picture(page.n, pt.x() - w / 2, pt.y() - h / 2, w, h, png, ang, stamp=stamp)
        self._drop_ghost()
        self.ghost = Overlay(m, self, page)
        self.ghost.setOpacity(.55)
        self.ghost.setAcceptedMouseButtons(Qt.NoButton)
        self.ghost.setFlag(QGraphicsItem.ItemIsSelectable, False)

    def mousePressEvent(self, e):
        self.touch()
        if e.button() == Qt.RightButton:  # passing it on would clear a multiple selection; the menu is opened in contextMenuEvent
            return e.accept()
        if self.towing or e.button() != Qt.LeftButton and self.dragging():  # pressing another button keeps the current drag going
            return e.accept()
        self.went = False
        if e.button() in (Qt.BackButton, Qt.ForwardButton):
            self.retraced.emit(e.button() == Qt.BackButton)
            return e.accept()
        if self.pages and (e.button() == Qt.MiddleButton or e.button() == Qt.LeftButton and (self.palm or self.mode == "hand")):
            if self._done_writing():
                self.setFocus()
                self._take(e.position().toPoint())
            return e.accept()
        if not self.doc or e.button() != Qt.LeftButton:
            return super().mousePressEvent(e)
        if self.picking or self.mode == "drop":
            pos = e.position().toPoint()
            if self.at(pos)[0]:
                self.lens.hide()  # keep the color code shown alongside from being captured
                c = self.color_at(pos)[0]
                self._picked_color(c) if self.picking else self.colored.emit(c)
            return e.accept()
        if self.mode == "laser":  # while pointing, clicking changes nothing
            return e.accept()
        had = self.editor is not None
        if not self._done_writing():
            return
        self.setFocus()
        pos = e.position().toPoint()
        page, pt = self.at(pos)
        if page and not (self._corners and self._corners.points):  # the clicked page becomes the current page; while drawing, stay on the page being drawn on
            self._at(page.n, True)
        o = self._overlay_at(pos)
        third = self.twice and self.mode == "select" and time.monotonic() - self.twice[0] < QApplication.doubleClickInterval() / 1000 and (pos - self.twice[1]).manhattanLength() < 8
        self.twice = None
        if self.sel or self.lit:
            self.sel, self.marks, self.lit = None, {}, None
            self.viewport().update()
        if self.memo:
            self._read(None, None)
        if self.pic:
            if not o and page and e.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier) and self.pic.over(page, pt) in ("", "in"):
                self.on_paper.emit(page.n, pt, True)
                return e.accept()
            if not o and not self.pic.mates and self.pic.press(page, pt):
                return e.accept()
            self.let_pic()
        if o and (self.mode in ("select", "text", "image", "note") or self.mode == "body" and isinstance(o.m, Patch)):
            return super().mousePressEvent(e)
        self.scene().clearSelection()
        if self.corners:
            return self.corners.press(pos, e.modifiers())
        if not page:
            return
        if self.mode == "brush":
            return self.use_brush(page.n, pt, o and o.m)
        if self.mode == "body":
            if not o:
                if not self._line_under(page.n, pt, True):
                    self.on_paper.emit(page.n, pt, False)
                if not self.pic:
                    self.edit_at(page.n, pt)
            elif isinstance(o.m, Text):
                self.rewrite(o.m)
            return
        if third and not o:
            return self.pick_word(page.n, pt, True)
        if self.mode == "crop":
            how = self.frame.grip(pt)
            self.drag = ("crop", page, pt, (how, self.frame.rect()))
            return self.viewport().setCursor(GRIPS[how])
        if self.mode in ("select", "text"):
            it = self.blank_at(page, pt)
            if it:
                return self.write_blank(it.b)
        if self.mode == "text" and not self.show_blanks:
            used = {getattr(m, "group", "") for m in self.doc.items if not emptied(m)}
            b = next((b for b in self.all_blanks(page.n) if b.kind not in ("check", "stamp") and QRectF(b.rect[0], b.rect[1], b.rect[2] - b.rect[0], b.rect[3] - b.rect[1]).contains(pt) and self.blank_id(b) not in used), None)
            if b:
                return self.write_blank(b)
        if self.mode == "text":
            if not had:
                self.write_text(page.n, pt.x(), pt.y())
        elif self.mode == "image":
            if not self.image:
                return self.said.emit("load_image")
            self._move_ghost(page, pt)  # place it where clicked even if the preview is on another page
            m = self.ghost.m if self.ghost else None
            self._drop_ghost()
            if m:
                self.add([m])
                self.used_tool.emit()
        elif self.mode == "note":
            self.put_note(page, pt)
        elif self.mode == "sign":
            self.put_sign(page, pt)
        elif self.mode in ("select", "under", "strike"):
            c = self._char_at(page.n, pt) if self.page_chars(page.n) else None
            self.drag = ("sel", page, pt, c)
        else:
            self.drag = (self.mode, page, pt, None)
            if self.mode in ("pen", "marker"):
                st = self.pen if self.mode == "pen" else self.marker
                self.temp = Overlay(Ink(page.n, [(pt.x(), pt.y())] * 2, st["color"], st["width"], self.mode == "marker", kind=st.get("kind", ""), fill=st.get("fill", ""), alpha=st.get("alpha", 1)), self, page)
            else:
                color = self.mask_color if self.mode == "mask" and self.mask_color else "#9db4ea"
                self.temp = Overlay(Mask(page.n, pt.x(), pt.y(), 1, 1, color), self, page)
                self.temp.setOpacity(1 if self.mode == "mask" and self.mask_color else .5)
                if self.mode in ("erase", "mosaic"):
                    self.temp.m.erase = True

    def mouseMoveEvent(self, e):
        pos = e.position().toPoint()
        if self.towing:
            at, x, y = self.towing
            self.horizontalScrollBar().setValue(x + at.x() - pos.x())
            self.verticalScrollBar().setValue(y + at.y() - pos.y())
            return
        if self.palm or self.mode == "hand":
            return
        if self.picking or self.mode == "drop":
            return self._look_color(pos)
        if self.mode == "laser":
            return self.laser.aim(pos)
        if self.pic and self.pic.grip:
            return self.pic.drag(self.mapToScene(pos), e.modifiers())
        if not self.drag:
            super().mouseMoveEvent(e)
            if self.corners:
                return self.corners.move(pos, e.modifiers())
            page, pt = self.at(pos)
            if self.mode == "crop" and self.frame and not e.buttons():
                self.viewport().setCursor(GRIPS[self.frame.grip(self.frame.mapFromScene(self.mapToScene(pos)))])
            if self.mode == "image" and not e.buttons():
                self._move_ghost(page, pt) if not self._overlay_at(pos) else self._drop_ghost()
            elif self.mode in ("body", "brush") and not e.buttons() and not self.editor:
                o = self._overlay_at(pos)
                self._light_line(None if o else page, pt)
                if o and isinstance(o.m, Text):
                    self.viewport().setCursor(Qt.IBeamCursor)
            elif self.mode in ("select", "text") and not e.buttons() and not self.editor:
                it = None if self._overlay_at(pos) else self.blank_at(page, pt)
                if it is not self.hot:
                    if self.hot:
                        self.hot.hot = False
                        self.hot.update()
                    self.hot = it
                    if it:
                        it.hot = True
                        it.update()
                        self.hover.start()
                    else:
                        self.hover.stop()
                        self.popup.leave_soon()
                if self.mode == "select":
                    o = self._overlay_at(pos)
                    memo = None if it or o else self.memo_at(page, pt)
                    to = None if it or o or memo else self.link_at(page, pt)
                    self._tip(self._said(memo[4] if memo else [(o.m.info, o.m.text)]) if memo or o and isinstance(o.m, Note) else to)
                    self.viewport().setCursor(Qt.PointingHandCursor if it or to or memo else Qt.ArrowCursor)
            if self.pic and not e.buttons() and not self._overlay_at(pos) and page and (shape := self.pic.cursor_at(page, pt)) is not None:
                self.viewport().setCursor(shape)
            return
        kind, page, start, c = self.drag
        pt = page.mapFromScene(self.mapToScene(pos))
        if kind == "crop":
            return self._drag_frame(*c, start, pt)
        if kind == "sel":
            if c and (pt - start).manhattanLength() * self.px() > 4:
                end = self._char_at(page.n, pt)
                self.sel = (page.n, tuple(c), tuple(end))
                self._mark_selection()
            elif not c and self.mode == "select" and any(o.m.page == page.n for o in self.overlays()):  # on a page without text, select the items inside the dragged rectangle
                self.band = QRectF(page.mapToScene(start), self.mapToScene(pos)).normalized()
                self.viewport().update()
            return
        x, y = min(max(pt.x(), 0), page.w), min(max(pt.y(), 0), page.h)
        m = self.temp.m
        if kind == "pen" and m.kind:
            a = m.points[0]
            if e.modifiers() & Qt.ShiftModifier:  # lines snap to 45 degrees, shapes get equal width and height
                dx, dy = x - a[0], y - a[1]
                if m.kind in ("line", "arrow"):
                    n, t = math.hypot(dx, dy), round(math.atan2(dy, dx) / (math.pi / 4)) * math.pi / 4
                    x, y = a[0] + n * math.cos(t), a[1] + n * math.sin(t)
                else:
                    n = max(abs(dx), abs(dy))
                    x, y = a[0] + math.copysign(n, dx), a[1] + math.copysign(n, dy)
            m.points = [a, (x, y)]
        elif kind == "pen":
            if e.modifiers() & Qt.ShiftModifier:
                m.points = [m.points[0], (x, y)]
            else:
                m.points.append((x, y))
        elif kind == "marker":
            m.points = [m.points[0], (x, y if e.modifiers() & Qt.ShiftModifier else m.points[0][1])]
        else:
            m.x, m.y, m.w, m.h = min(start.x(), x), min(start.y(), y), abs(x - start.x()), abs(y - start.y())
        self.temp.sync()
        if kind == "marker":
            self._show_rub()

    def mouseReleaseEvent(self, e):
        self.touch()
        if self.towing:
            if e.button() in (Qt.LeftButton, Qt.MiddleButton):
                self._let_go()
            return e.accept()
        if e.button() != Qt.LeftButton and self.dragging():
            return e.accept()
        if self.pic and self.pic.grip:
            return self.pic.drop()
        if not self.drag:
            return super().mouseReleaseEvent(e)
        (kind, page, start, c), dragged, band = self.drag, bool(self.sel), self.band
        self.finish_drag()
        if band and band.width() * self.px() + band.height() * self.px() > 8:
            for o in self.overlays():
                o.setSelected(o.m.page == page.n and band.contains(o.mapRectToScene(o.look())))
            return
        if kind != "sel" or dragged:
            return self.marked.emit() if kind == "sel" and self.sel and self.mode == "select" else None
        if self.mode == "select" and not self.page_chars(page.n) and (self.mapToScene(e.position().toPoint()) - page.mapToScene(start)).manhattanLength() > 40 / max(.1, self.px()):
            from .. import ocr
            with FZ:
                scan = ocr.needs(self.fdoc[page.n])
            return self.said.emit("scan") if scan else None  # dragged to select text on an image-only page
        if self.mode != "select":
            return None if c or self.page_chars(page.n) else self.said.emit("이 페이지에는 선택할 수 있는 텍스트가 없습니다. 직접 선을 그리려면 '도형'에서 직선을 선택하세요.")
        memo = self.memo_at(page, start)
        if memo and self.memo_at(*self.at(e.position().toPoint())) == memo:
            self.went = True
            return self._read(page, memo)
        to = self.link_at(page, start)
        if to and self.link_at(*self.at(e.position().toPoint())) == to:  # open only if released over the link that was pressed
            self.went = True
            return self.followed.emit(to)
        if self.mode == "select" and not to and not self._line_under(page.n, start):
            self.on_paper.emit(page.n, start, False)

    def mouseDoubleClickEvent(self, e):
        if e.button() != Qt.LeftButton or self.towing or self.palm or self.mode == "hand":  # the second press of two quick drags also arrives here
            return self.mousePressEvent(e)
        if self.went:  # do not edit the text that was under the mouse on the page a link jumped to
            return e.accept()
        if self.doc and self.corners:
            return self.corners.double(e.position().toPoint())
        pos = e.position().toPoint()
        o = self._overlay_at(pos) if self.doc else None
        if not self.doc or self.mode not in ("select", "text") and not (self.mode == "body" and o and isinstance(o.m, Patch)) or self.pic and not o and self.pic.over(*self.at(pos)):
            return super().mouseDoubleClickEvent(e)
        if o:
            if isinstance(o.m, (Text, Patch)):
                self.rewrite(o.m)
            return
        page, pt = self.at(pos)
        if page and self.mode == "select":
            self.drag = None
            self.pick_word(page.n, pt)
            self.marked.emit()
            self.twice = time.monotonic(), pos

    def _line_under(self, n, pt, body=False):
        """Index of the line under the mouse. None where there is no text. With body, look only at page content lines, excluding fields and annotations."""
        for i, ln in enumerate(self.body_chars(n) if body else self.page_chars(n)):
            r = [min(c["r"].x0 for c in ln), min(c["r"].y0 for c in ln), max(c["r"].x1 for c in ln), max(c["r"].y1 for c in ln)]
            if r[0] - 1 <= pt.x() <= r[2] + 1 and r[1] - 1 <= pt.y() <= r[3] + 1 and any(c["c"].strip() for c in ln):
                return i, r
        return None

    def pick_word(self, n, pt, whole=False):
        """Select the word under the mouse. With whole, select the line."""
        self.sel, self.marks = None, {}
        self.viewport().update()
        if not self._line_under(n, pt):
            return
        i, j = self._char_at(n, pt)
        ln = self.page_chars(n)[i]
        a = b = j
        if whole:
            a, b = 0, len(ln) - 1
        elif not ln[j]["c"].strip():
            return
        else:
            kind = lambda k: _WORD.match(ln[k]["c"]) is not None
            digit = lambda k: 0 <= k < len(ln) and ln[k]["c"].isdigit()

            def joined(k, m):
                """Whether the adjacent characters k and m belong to the same word. Characters that are apart, like neighboring table cells, are split."""
                p, q = sorted((k, m))
                if ln[q]["r"].x0 - ln[p]["r"].x1 > ln[p]["r"].height * .6 or not ln[m]["c"].strip():
                    return False
                return kind(k) == kind(m) or digit(k + (k - m) if not kind(k) else k) and digit(m + (m - k) if not kind(m) else m)  # a phone number, date or amount is one word, including the symbols inside it
            while a and joined(a, a - 1):
                a -= 1
            while b < len(ln) - 1 and joined(b, b + 1):
                b += 1
        self.sel = n, (i, a), (i, b)
        self._mark_selection()

    def _line_for_edit(self, n, pt):
        """The page content line under the mouse. If it cannot be edited, says why and returns None."""
        self.sel, self.marks, self.lit = None, {}, None
        with FZ:
            ln = textedit.line_at(self.doc.data, n, pt.x(), pt.y())
            if ln and any(isinstance(m, Patch) and m.page == n for m in self.doc.items):  # edit as one line including text modified before saving
                from .. import patch
                got = patch.join(self.body_chars(n), ln.index, [m for m in self.doc.items if isinstance(m, (Patch, Mask))], n)
                ln.text, ln.parts = got or (ln.text, ())
        if not (ln and any(c["r"].contains(fitz.Point(pt.x(), pt.y())) for c in self.body_chars(n)[ln.index])) and self._line_under(n, pt) and any(v and r.contains(fitz.Point(pt.x(), pt.y())) for _, r, v, *_ in self.fields(n)):
            self.said.emit("입력란의 내용은 '입력란 채우기'에서 수정하세요.")
            return None
        if not ln:
            if not self.page_chars(n):
                self.said.emit("이 페이지에는 편집할 수 있는 텍스트가 없습니다. 스캔한 문서라면 먼저 '텍스트 인식(OCR)'을 실행하세요.")
            return None
        r = ln.rect
        if textedit.hidden_after(self.doc.items, n, r, r[2]):  # tell the user before opening the editor, so they are not blocked after finishing typing
            self.said.emit(textedit.LOCKED)
            return None
        return ln

    def edit_at(self, n, pt):
        """Open the page content line under the mouse for editing."""
        ln = self._line_for_edit(n, pt)
        if not ln:
            return
        r = ln.rect
        size, name = (r[3] - r[1]) / engine.LINE * 1.02, fonts.shown(ln.font)
        self.said.emit("" if ln.exact else f"원본 글꼴{f'({name})' * bool(name)}이 이 PC에 설치되어 있지 않습니다. 수정한 텍스트에는 비슷한 글꼴이 적용됩니다.")

        def done(s):
            ln.look = ed.bar.look if ed.bar else None
            if s != ln.text or ln.look:
                self.edit_line.emit(ln, s)
        if self.close_editor():
            self.open_editor(n, r[0], r[1], r[2] - r[0], r[3] - r[1], ln.text, size, True, done, style=None if ln.parts else ln.style)
            ed = self.editor

    def pick_brush(self, look):
        """look is what 'Copy formatting' applies from now on. None to pick it anew."""
        self.brush = look
        self.brushed.emit()

    def use_brush(self, n, pt, m):
        """The page was clicked while copying a look: pick the look there, or apply the one picked before. m is the item clicked."""
        keys = tuple(self.look)
        if isinstance(m, Text):
            now = {k: getattr(m, k) for k in keys}
            if not self.brush:
                return self.pick_brush(now)
            if self.under_cover(n, area(m)):  # Larger text could come out from under the cover
                return self.said.emit(textedit.LOCKED)
            if now != self.brush:
                self.doc.push()
                pinned(m, lambda: vars(m).update(self.brush))
                self.show_items()
                self.changed.emit()
            return
        if m:
            return self.said.emit("서식을 복사할 수 없는 항목입니다. 텍스트를 클릭하세요.")
        ln = self._line_for_edit(n, pt)
        if not ln:
            return
        if ln.parts or not ln.style:
            return self.said.emit("스캔 페이지의 텍스트에는 서식을 복사할 수 없습니다.")
        if not self.brush:
            return self.pick_brush({k: ln.style[k] for k in keys})
        ln.look = {k: v for k, v in self.brush.items() if ln.style[k] != v}
        if ln.look:
            self.edit_line.emit(ln, ln.text)

    def _light_line(self, page, pt):
        """In 'Edit page content', highlight the line a click would edit."""
        got = page and self._line_under(page.n, pt, True)
        lit = got and (page.n, got[0])
        self.viewport().setCursor(Qt.IBeamCursor if lit else Qt.ArrowCursor)
        if lit != self.lit and (self.lit or not self.marks):  # if search hits are highlighted, leave them
            self.lit, self.marks = lit, {page.n: [("#592350c8", [got[1]])]} if lit else {}
            self.viewport().update()

    def contextMenuEvent(self, e):
        if self.mode == "laser" or self.dragging():
            return e.accept()
        if not self.doc or not self.at(e.pos())[0] or not self._done_writing():
            return
        page, pt = self.at(e.pos())
        if not page:
            return
        self.popup.hide()
        o = next((i for i in self.items(e.pos()) if isinstance(i, Overlay)), None)
        if o and not o.isSelected():
            self.scene().clearSelection()
            o.setFlag(QGraphicsItem.ItemIsSelectable, True)
            o.setSelected(True)
        elif not o:
            self.scene().clearSelection()
        if self.pic and (o or not self.pic.over(page, pt) and not any(m.parentItem() is page and m.rect.contains(pt) for m in self.pic.mates)):
            self.let_pic()
        self.menu.emit(page.n, (pt.x(), pt.y()), e.globalPos())

    def leaveEvent(self, e):
        self.laser.off()
        self._drop_ghost()
        self.lens.hide()
        if self.lit:
            self.lit, self.marks = None, {}
            self.viewport().update()
        if not self.editor:
            self.popup.leave_soon()
        super().leaveEvent(e)

    def keyPressEvent(self, e):
        self.touch()
        if self.corners and self.corners.key(e.key()):
            return
        step = 10 if e.modifiers() & Qt.ShiftModifier else 1
        d = {Qt.Key_Left: (-step, 0), Qt.Key_Right: (step, 0), Qt.Key_Up: (0, -step), Qt.Key_Down: (0, step)}.get(e.key())
        ms = self.selected()
        if d and self.pic:
            self.pic.nudge(*d)
        elif d and ms:
            self.hold()  # while the key is held only move, and commit once on release
            for m in ms:
                shift(m, *d)
            for o in self.scene().selectedItems():
                o.sync()
        elif e.key() in (Qt.Key_Return, Qt.Key_Enter) and self.mode == "crop":
            self.cropped.emit()
        elif e.key() == Qt.Key_Space and self.pages:
            if not self.palm and not self.drag and not self.scene().mouseGrabberItem() and not e.isAutoRepeat():
                self.palm = True
                self.popup.hide()
                self.laser.off()
                self._drop_ghost()
                self.lens.hide()
                self.viewport().setCursor(self._cursor())
        elif e.key() in (Qt.Key_Home, Qt.Key_End):
            self.leap(lambda: self.go(0 if e.key() == Qt.Key_Home else len(self.pages) - 1))
        elif self.single and e.modifiers() in (Qt.NoModifier, Qt.KeypadModifier) and self._turned_by(e.key()):
            pass
        elif e.key() == Qt.Key_Escape and self.picking:
            self._picked_color()
        elif e.key() == Qt.Key_Escape:
            self.popup.hide()
            self.put_down(back=True)
            self.let_pic()
            self.scene().clearSelection()
            self.said.emit("select")
        else:
            super().keyPressEvent(e)

    def _turned_by(self, key):
        """In single-page view, turn pages with the arrow keys and PageUp, PageDown. False if there is still room to scroll."""
        d = {Qt.Key_PageDown: 1, Qt.Key_Down: 1, Qt.Key_Right: 1, Qt.Key_PageUp: -1, Qt.Key_Up: -1, Qt.Key_Left: -1}.get(key)
        if d is None:
            return False
        if key in (Qt.Key_Left, Qt.Key_Right):
            side = self.horizontalScrollBar()
            return side.maximum() == side.minimum() and (self.step(d) or True)
        return self._over(d)

    def _palm_off(self):
        if self.palm:
            self.palm = False
            self.viewport().setCursor(self._cursor())

    def keyReleaseEvent(self, e):
        if not e.isAutoRepeat():
            self.finish_move()
            if e.key() == Qt.Key_Space:
                self._palm_off()
        super().keyReleaseEvent(e)

    def focusOutEvent(self, e):  # switching to another window with a key held means its release is never seen
        self.finish_move()
        self._palm_off()
        super().focusOutEvent(e)

    def dragEnterEvent(self, e):
        dropped_files(e)

    dragMoveEvent = dragEnterEvent

    def dropEvent(self, e):
        fs = dropped_files(e)
        if fs:
            self.dropped.emit(fs, self.at(e.position().toPoint()))


def close_to(a, b):
    """Whether two rectangles are in almost the same position."""
    return max(abs(p - q) for p, q in zip(a, b)) < 4


def same_place(x, r):
    """Whether the renamed or deleted field x is the field found at rectangle r. Editing content or rotating the page shifts the found position, so check for more
    than half overlap.
    A field the user added (own) is distinct even if it overlaps a detected one, and an original PDF form field has no font size (size), so it matches only if the
    position is almost identical."""
    if x.own:
        return False
    if not x.size:
        return close_to(x.rect, r)
    a, b = fitz.Rect(x.rect), fitz.Rect(r)
    small, big = sorted((abs(a), abs(b)))
    return abs(a & b) > small * .5 and big < small * 3


def re_label(s):
    """Turn a numbered split cell label (Name 2) back into the original label."""
    import re
    return re.sub(r" \d+$", "", s)


def thin(pts, tol=.35):
    """Drop unneeded points from a pen stroke."""
    if len(pts) < 3:
        return pts
    (x0, y0), (x1, y1) = pts[0], pts[-1]
    d = math.hypot(x1 - x0, y1 - y0) or 1e-9
    far, at = max((abs((y1 - y0) * x - (x1 - x0) * y + x1 * y0 - y1 * x0) / d if d > 1e-6 else math.hypot(x - x0, y - y0), i)
                  for i, (x, y) in enumerate(pts[1:-1], 1))
    if far <= tol:
        return [pts[0], pts[-1]]
    return thin(pts[:at + 1], tol)[:-1] + thin(pts[at:], tol)
