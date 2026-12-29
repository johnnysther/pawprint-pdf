"""Shapes and dimensions drawn by clicking points one by one. How shapes look while drawn on screen is here too. Loaded on first use."""
import math
import threading
import time

from PySide6.QtCore import QLineF, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QGraphicsItem, QWidget

from .. import engine, measure, shapes
from ..engine import Ink, Mask
from . import theme
from .widgets import FZ


def outline(m):
    """Appearance of pen drawings."""
    p = QPainterPath()
    p.setFillRule(Qt.WindingFill)
    for op, *ps in shapes.steps(m):
        qs = [QPointF(*q) for q in ps]
        if op == "h":
            p.closeSubpath()
        else:
            {"m": p.moveTo, "l": p.lineTo, "c": p.cubicTo}[op](*qs)
    return p


def words(m):
    """Appearance of dimension text."""
    from .view import glyphs
    x, y, *_ = shapes.label_box(m)
    return glyphs(m.label, "맑은 고딕", m.size, False).translated(x, y)


def paint_fill(p, m, path, pen):
    """Filled shape. A translucent shape is drawn separately first and then made translucent at once, so overlaps of line and fill don't darken. The saved PDF looks this
    way too."""
    pen.setColor(QColor(m.color))

    def draw(q):
        q.setPen(pen)
        q.setBrush(QColor(m.fill))
        q.drawPath(path)
    if m.alpha >= 1:
        return draw(p)
    k, to, dev = m.width / 2 + 1, p.deviceTransform(), p.device()
    dev = dev.window() if isinstance(dev, QWidget) else dev
    ratio = dev.devicePixelRatioF()
    whole = QRectF(0, 0, dev.width() * ratio, dev.height() * ratio) if isinstance(dev, QWidget) else QRectF(0, 0, dev.width(), dev.height())
    box = to.mapRect(path.boundingRect().adjusted(-k, -k, k, k)).toAlignedRect().intersected(whole.toAlignedRect())  # Even when zoomed far in, draw only the visible part
    if box.isEmpty():
        return
    im = QImage(box.size(), QImage.Format_ARGB32_Premultiplied)
    im.fill(Qt.transparent)
    q = QPainter(im)
    q.setRenderHint(QPainter.Antialiasing)
    q.translate(-box.topLeft())
    q.setTransform(to, True)
    draw(q)
    q.end()
    p.save()
    p.setWorldTransform(to.inverted()[0] * p.worldTransform())  # Transfer the pixels as they are
    p.setOpacity(p.opacity() * m.alpha)
    p.drawImage(box.topLeft(), im)
    p.restore()


class Sketch(QGraphicsItem):
    """The shape being drawn, and measurements not put into the document. They aren't items on the document, so they can't be selected and aren't saved."""

    def __init__(self, page):
        super().__init__(page)
        self.m, self.path, self.text, self.hit, self.box = None, None, None, None, QRectF()
        self.setZValue(4)
        self.setAcceptedMouseButtons(Qt.NoButton)

    def show_as(self, m, hit, px):
        """Shows m. hit is the vertex the mouse has snapped to."""
        self.prepareGeometryChange()
        self.m, self.hit = m, hit
        self.path, self.text = (outline(m), words(m) if m.label else None) if m else (None, None)
        k = 8 / px
        self.box = QRectF()
        if m:
            x0, y0, x1, y1 = shapes.bounds(m)
            self.box = QRectF(x0, y0, x1 - x0, y1 - y0).adjusted(-m.width - k, -m.width - k, m.width + k, m.width + k)
        if hit:
            self.box |= QRectF(hit[0] - k, hit[1] - k, 2 * k, 2 * k)
        self.update()

    def boundingRect(self):
        return self.box

    def paint(self, p, opt, w=None):
        p.setRenderHint(QPainter.Antialiasing)
        m = self.m
        if m:
            c = QColor(m.color)
            c.setAlphaF(m.alpha)
            pen = QPen(c, m.width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            if shapes.filled(m):
                paint_fill(p, m, self.path, pen)
            else:
                p.strokePath(self.path, pen)
            if self.text:
                p.fillPath(self.text, c)
        if self.hit:
            pen, k = QPen(QColor(theme.MARK), 2), 5 / p.worldTransform().m11()
            pen.setCosmetic(True)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawRect(QRectF(self.hit[0] - k, self.hit[1] - k, 2 * k, 2 * k))


class Corners:
    """Draws on the document by clicking vertices one by one. Double-click or click the first point to finish, Esc to cancel, Backspace to remove the last point."""

    def __init__(self, view):
        self.view, self.page, self.points, self.now = view, None, [], None
        self.sketch, self.hit = None, None
        self.found = {}  # {page: (vertices of lines drawn on the drawing, drawing list)}
        self.looks = {}  # {(page, vertex, scale): redrawn look of its surroundings}
        self.base = None  # Which content found belongs to
        self.ruler = None  # What to do while measuring. kind, most (number of points), make(page, points), done(page, points), moved(page, points)
        self.kept = None  # (page number, points) left on screen after finishing

    # ----- What is being drawn -----
    def kind(self):
        return self.ruler.kind if self.view.mode == "measure" and self.ruler else self.view.pen["kind"]

    def make(self, ps):
        v, n = self.view, self.page.n
        if v.mode == "measure":
            return self.ruler.make(n, ps)
        st = v.pen
        return Ink(n, ps, st["color"], st["width"], kind=st["kind"], fill=st["fill"], alpha=st["alpha"])

    # ----- Mouse and keyboard -----
    def press(self, pos, mods):
        v, (page, _) = self.view, self.view.at(pos)
        if v.mode == "measure" and not self.ruler:
            return
        if not self.points:
            self.clear()
            if not page:
                return
            self.page = page
        elif not self.on_page(pos):
            return v.said.emit("작업을 시작한 페이지 안에서 클릭하세요.")
        q = self.fit(pos, mods)
        ps = self.points
        if self.closes(q):
            return self.finish(True)
        if ps and math.dist(ps[-1], q) * v.px() < 2:
            return
        ps.append(q)
        v.traced.emit()
        if v.mode == "measure" and len(ps) == self.ruler.most:
            return self.finish()
        self.now = q
        self.draw()

    def on_page(self, pos):
        """Whether it points inside the page being drawn on. Slightly past the edge counts as the end of the page."""
        v, page = self.view, self.page
        k, other = 7 / v.px(), v.at(pos)[0]
        return other is page or not other and QRectF(-k, -k, page.w + 2 * k, page.h + 2 * k).contains(page.mapFromScene(v.mapToScene(pos)))

    def closes(self, q):
        """Whether clicking q returns to the first point and finishes."""
        most = self.ruler.most if self.view.mode == "measure" else 0
        return most != 2 and len(self.points) > 2 and math.dist(self.points[0], q) <= 7 / self.view.px()

    def move(self, pos, mods):
        page = self.view.at(pos)[0]
        if self.kept or not self.points and not page:
            return self.hint(None)
        if self.points and not self.on_page(pos):  # Over another page, show only up to the clicked points
            self.now, self.hit, self.view.guides = None, None, []
            return self.draw()
        self.page = self.page if self.points else page
        self.now = self.fit(pos, mods)
        if self.points:
            return self.draw()
        self.hint(self.hit)

    def double(self, pos):
        if self.points and self.on_page(pos):
            self.finish()

    def key(self, k):
        """If it is a key used while drawing, handles it and returns True."""
        if k == Qt.Key_Escape and (self.points or self.kept):
            self.clear()
            if self.view.mode == "measure":
                self.ruler.moved(None, ())
            return True
        if k in (Qt.Key_Return, Qt.Key_Enter) and self.points:
            self.finish()
            return True
        return k == Qt.Key_Backspace and self.back()

    def back(self):
        """Removes the last clicked point. False if there is none to remove."""
        if not self.points:
            return False
        self.points.pop()
        if self.points:
            self.draw()
        else:
            self.clear()
            self.view.traced.emit()
        return True

    def finish(self, ring=False):
        """Finishes with the points clicked so far. If there aren't enough points, drawing continues."""
        ps, kind, v = list(self.points), self.kind(), self.view
        if len(ps) < (3 if kind in shapes.CLOSED else 2):
            return
        if ring and kind not in shapes.CLOSED:
            ps.append(ps[0])
        page, m = self.page, None if v.mode == "measure" else self.make(ps)
        self.clear()
        if m:
            return v.add([m], select=False)
        self.page = page
        self.ruler.done(page.n, ps)

    def keep(self, n, ps):
        """Shows the measurement on screen only, without putting it into the document."""
        self.clear()
        self.kept, self.page = (n, ps), self.view.pages[n]
        self._sketch().show_as(self.ruler.make(n, ps), None, self.view.px())

    def redraw(self):
        """The unit or drawing scale changed."""
        if self.kept:
            self._sketch().show_as(self.ruler.make(*self.kept), None, self.view.px())
        elif self.points:
            self.draw()

    # ----- Drawing -----
    def _sketch(self):
        if self.sketch and self.sketch.parentItem() is not self.page:
            self.view.scene().removeItem(self.sketch)
            self.sketch = None
        self.sketch = self.sketch or Sketch(self.page)
        return self.sketch

    def draw(self):
        ps = [*self.points, *([self.now] if self.now and self.now != self.points[-1] else [])]
        if len(ps) == 1:
            ps = [ps[0], (ps[0][0] + .01, ps[0][1])]
        if self.view.mode == "measure":
            self.ruler.moved(self.page.n, ps)
        m = self.make(ps)
        if len(ps) == 2 and m.kind == "area" or math.dist(ps[0], ps[1]) < .02:
            m.label = ""
        self._sketch().show_as(m, self.hit, self.view.px())
        self.view.viewport().update()

    def hint(self, hit):
        """Before anything is clicked, shows only the vertex it would snap to."""
        if self.kept or not (hit or self.sketch):
            return
        self._sketch().show_as(None, hit, self.view.px())
        self.view.viewport().update()

    def clear(self):
        if self.sketch:
            self.view.scene().removeItem(self.sketch)
        if self.points or self.sketch:
            self.view.guides = []
            self.view.viewport().update()
        self.sketch = self.hit = self.now = self.kept = self.page = None
        had, self.points = self.points, []
        if had:
            self.view.traced.emit()

    # ----- Snapping -----
    def fit(self, pos, mods):
        """The point snapped from the mouse position. Snaps to a nearby vertex if there is one; otherwise, as when dragging, aligns horizontally or vertically with other
        things and shows guide lines.
        Shift goes horizontally or vertically from the last point (shapes in 45 degree steps), and Alt turns snapping off."""
        v, page = self.view, self.page
        to, free = page.mapFromScene(v.mapToScene(pos)), bool(mods & Qt.AltModifier)
        x, y = min(max(to.x(), 0), page.w), min(max(to.y(), 0), page.h)
        had, self.hit, v.guides = bool(v.guides), None, []
        near = None if free else self._vertex(x, y, 7 / v.px())
        lock = mods & Qt.ShiftModifier and self.points and self.points[-1]
        if lock and v.mode != "measure":
            n, t = math.hypot(x - lock[0], y - lock[1]), round(math.atan2(y - lock[1], x - lock[0]) / (math.pi / 4)) * math.pi / 4
            return lock[0] + n * math.cos(t), lock[1] + n * math.sin(t)
        if near and not lock:
            self.hit = near
            return near
        flat = lock and abs(x - lock[0]) >= abs(y - lock[1])
        q = [x, y]
        for k in (0, 1):
            if lock and flat == bool(k):  # The direction already locked
                q[k] = lock[k]
            elif near:  # Go only as far as the vertex position while staying horizontal or vertical
                q[k], self.hit = near[k], near
        if not free and not near:
            self._line_up(q, [k for k in (0, 1) if not lock or flat != bool(k)])
        if had or v.guides:
            v.viewport().update()
        return tuple(q)

    def _line_up(self, q, axes):
        """Aligns q with other points of this shape, the edges or centers of items on the page, and the center of the page."""
        from .view import Overlay
        v, page, near = self.view, self.page, 5 / self.view.px()
        lay = [o for o in page.childItems() if isinstance(o, Overlay) and o is not v.ghost]
        rs = [o.mapRectToParent(o.look()).getCoords() if not isinstance(o.m, Ink) else shapes.bounds(o.m) for o in lay]  # Shapes are aligned without the line thickness
        for k in axes:
            ends = [(p[k], p, p) for p in self.points] + [((page.w, page.h)[k] / 2, (0, 0), (page.w, page.h))]
            for r in rs:
                a, b = r[:2], r[2:]
                ends += [(t, a, b) for t in (a[k], (a[k] + b[k]) / 2, b[k])]
            t, a, b = min(ends, key=lambda e: abs(e[0] - q[k]))
            if abs(t - q[k]) > near:
                continue
            q[k] = t
            lo, hi = min(a[1 - k], b[1 - k], q[1 - k]), max(a[1 - k], b[1 - k], q[1 - k])
            v.guides.append(QLineF(page.mapToScene(QPointF(*((t, lo) if not k else (lo, t)))), page.mapToScene(QPointF(*((t, hi) if not k else (hi, t))))))

    def _vertex(self, x, y, far):
        """The nearest vertex. Searches the shape being drawn, shapes already placed and lines in the drawing, leaving out invisible ones."""
        far_from = lambda p: math.dist(p, (x, y))
        own = [p for p in (self.points if self.view.mode == "measure" or self.closes((x, y)) else ()) if far_from(p) <= far]
        mine = [m for m in self.view.doc.items if m.page == self.page.n]
        ps = [(p, w, mine) for p, w in measure.around(self._drawn()[0], x, y, far)]  # (vertex, line thickness, what is placed on top of it)
        for i, m in enumerate(mine):
            if isinstance(m, Ink) and m.kind and m.kind != "oval":
                ps += [(p, m.width, mine[i + 1:]) for p in shapes.corners(m) if far_from(p) <= far]
        hid = lambda p, over: any(isinstance(m, Mask) and m.x <= p[0] <= m.x + m.w and m.y <= p[1] <= m.y + m.h for m in over)
        ps = sorted((q for q in ps if not hid(q[0], q[2])), key=lambda q: far_from(q[0]))
        near, start = None, time.monotonic()
        for p, w, _ in ps[:40]:
            if self._seen(p, w):
                near = p
                break
            if time.monotonic() - start > .1:  # Keep the screen from freezing on drawings that are slow to redraw. What has been drawn is used right away next time
                break
        return min([*own, *([near] if near else [])], key=far_from, default=None)

    def _seen(self, p, wide):
        """Whether vertex p is visible. Checked by redrawing just its surroundings at a fixed size, regardless of the screen zoom."""
        import numpy as np
        from .view import Overlay
        page, look, k, n = self.page, self._drawn()[1], measure.close_up(wide), measure.SIDE
        if look is None or not FZ.acquire(blocking=False):  # Still reading, or other work is using the PDF
            return False
        at = page.n, p, k
        try:
            if at not in self.looks:
                r = (p[0] - n / k, p[1] - n / k, p[0] + n / k, p[1] + n / k)
                pm = look.get_pixmap(matrix=engine.fitz.Matrix(k, 0, 0, k, n / 2 - p[0] * k, n / 2 - p[1] * k), clip=r)
                self.looks[at] = im = QImage(n, n, QImage.Format_RGB32)
                im.fill(Qt.white)
                q = QPainter(im)
                q.drawImage(pm.x, pm.y, QImage(pm.samples, pm.width, pm.height, pm.stride, QImage.Format_RGB888))
                q.end()
        finally:
            FZ.release()
        im = self.looks[at].copy()
        q = QPainter(im)
        q.translate(n / 2 - p[0] * k, n / 2 - p[1] * k)
        q.scale(k, k)
        spot = QRectF(p[0] - n / k, p[1] - n / k, 2 * n / k, 2 * n / k)
        for o in page.childItems():
            if isinstance(o, Overlay) and o is not self.view.ghost and o.mapRectToParent(o.look()).intersects(spot):
                q.save()
                q.translate(o.pos())
                o.draw(q)
                q.restore()
        q.end()
        return measure.seen_corner(np.frombuffer(im.constBits(), np.uint8).reshape(n, n, 4)[:, :, :3].astype(float))

    def _drawn(self):
        """Vertices of the lines drawn on the page and the drawing list. The first time, reading starts separately, and it is empty until done."""
        data, n = self.view.doc.data, self.page.n
        if self.base is not data:
            self.base, self.found, self.looks = data, {}, {}
        if n not in self.found:
            found = self.found
            found[n] = {}, None

            def read():
                try:
                    found[n] = measure.vertices(data, n, FZ)
                except Exception as e:  # On an unreadable page it just doesn't snap to vertices
                    from .. import library
                    library.log_error(e)
            threading.Thread(target=read, daemon=True, name="꼭짓점").start()
        return self.found[n]
