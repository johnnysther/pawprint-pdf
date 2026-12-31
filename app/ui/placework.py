"""Moving things in the preview of the new document window, and adding rows to a form's table."""
import time

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QComboBox, QGridLayout, QScrollArea, QToolTip, QVBoxLayout, QWidget

from .. import engine, placing
from ..engine import EditError
from ..forms import M
from ..lang import raw
from . import theme
from .widgets import FZ, Line, _Calm, button, row

NEAR = 5  # Distance on screen within which a dragged part snaps
ARROWS = {Qt.Key_Left: (-1, 0), Qt.Key_Right: (1, 0), Qt.Key_Up: (0, -1), Qt.Key_Down: (0, 1)}


def snap(piece, others, dx, dy, near, w, h):
    """Offset of a dragged part once it snaps to the paper, the margins or another part, and the lines to show [("x" or "y", where)]. dx and dy are counted from the
    place the part has now."""
    x0, y0, x1, y1 = piece.box
    boxes = [o.box for o in others] + [piece.box]  # Its own place too, so that it can be put straight back
    if piece.dx or piece.dy:
        boxes.append((x0 - piece.dx, y0 - piece.dy, x1 - piece.dx, y1 - piece.dy))
    across = [((x0 + x1) / 2, [w / 2]), (x0, [M] + [b[0] for b in boxes]), (x1, [w - M] + [b[2] for b in boxes]), (x0, [b[2] for b in boxes]), (x1, [b[0] for b in boxes]), ((x0 + x1) / 2, [(b[0] + b[2]) / 2 for b in boxes])]
    down = [((y0 + y1) / 2, [h / 2]), (y0, [y for b in boxes for y in (b[1], b[3])]), (y1, [y for b in boxes for y in (b[1], b[3])])]
    if piece.base:
        down.append((piece.base, [o.base for o in others if o.base]))

    def best(mine, d):
        """The nearest one. The middle of the paper and the same edge of another part win over others that are a little nearer, and its middle comes last."""
        got = min(((abs(t - (a + d)) - (near / 3 if i < 2 else -near / 3 if i == 5 else 0), i, t - a, t) for i, (a, ts) in enumerate(mine) for t in ts if abs(t - (a + d)) <= near), default=None)
        return got[2:] if got else (d, None)
    (dx, x), (dy, y) = best(across, dx), best(down, dy)
    return dx, dy, [(k, v) for k, v in (("x", x), ("y", y)) if v is not None]


def _drawn(data, k, r, clip=None):
    """First page of a PDF as a picture. With clip, only that part on a clear ground."""
    m = engine.fitz.Matrix(k * r, k * r)
    with engine.opened(data) as d:
        pm = d[0].get_pixmap(matrix=m, alpha=clip is not None, clip=clip)
        im = QImage(pm.samples, pm.width, pm.height, pm.stride, QImage.Format_RGBA8888_Premultiplied if clip is not None else QImage.Format_RGB888).copy()
    px = QPixmap.fromImage(im)
    px.setDevicePixelRatio(r)
    return px, QPointF(pm.x / r, pm.y / r)


class _Marks(QWidget):
    """Lines and the dragged part over the preview."""

    def __init__(self, mover, sheet):
        super().__init__(sheet)
        self.mover = mover
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setGeometry(sheet.rect())
        self.show()

    def paintEvent(self, _):
        q = QPainter(self)
        self.mover.paint(q)
        q.end()


class Mover(QObject):
    """Lets the parts of the document be dragged in the preview."""

    def __init__(self, win):
        super().__init__(win)
        self.win, self.sheet = win, win.sheet
        self.of, self.seen, self.over, self.chosen, self.held, self.pics = None, None, None, "", None, None
        self.past, self.next, self.nudged = [], [], (0, "")
        self.sheet.setMouseTracking(True)
        self.marks = _Marks(self, self.sheet)
        self.sheet.installEventFilter(self)

    # ----- what is on the page -----
    def look(self):
        """What the preview shows, worked out once per preview. None if nothing can be moved, or while a PDF is being made in the background."""
        s, win = self.sheet, self.win
        if not s.data or not win.form or not win.can_move:
            return None
        if self.of is not s.data:
            if not FZ.acquire(blocking=False):
                return None
            try:
                png, mm = win._seals()
                self.seen = placing.look(win._form(), win._values(), win.font_box.currentText(), png, mm, win.words.value())
            except EditError:
                self.seen = None
            finally:
                FZ.release()
            self.of = s.data
        return self.seen

    def parts(self):
        """Parts on the page being shown."""
        m = self.look()
        return [p for p in m.pieces() if p.page == self.sheet.n] if m else []

    def corner(self):
        """Top left corner of the paper inside the widget."""
        size = self.sheet.pixmap().deviceIndependentSize()
        return QPointF((self.sheet.width() - size.width()) / 2, (self.sheet.height() - size.height()) / 2)

    def at(self, pos):
        """The part under the mouse. Where parts overlap, the smaller one."""
        p = (pos - self.corner()) / self.sheet.k
        by = max(2, 3 / self.sheet.k)
        hit = [o for o in self.parts() if o.box[0] - by <= p.x() <= o.box[2] + by and o.box[1] - by <= p.y() <= o.box[3] + by]
        return min(hit, key=lambda o: (o.box[2] - o.box[0]) * (o.box[3] - o.box[1]), default=None)

    def part(self, name):
        return next((p for p in self.parts() if p.name == name), None)

    # ----- mouse and keyboard -----
    def eventFilter(self, w, e):
        k = e.type()
        if k == QEvent.Resize:
            self.marks.setGeometry(self.sheet.rect())
        elif not self.win.can_move:
            return False
        elif k == QEvent.MouseMove:
            return self._moved(e)
        elif k == QEvent.MouseButtonPress and e.button() == Qt.LeftButton and self.sheet.data:
            self._pressed(e)
        elif k == QEvent.MouseButtonPress and self.pics:
            return True
        elif k == QEvent.MouseButtonRelease and e.button() == Qt.LeftButton:
            return self._released(e)
        elif k == QEvent.Leave and not self.held:
            self._hover(None)
        elif k in (QEvent.FocusIn, QEvent.FocusOut):
            self.marks.update()
        elif k in (QEvent.ShortcutOverride, QEvent.KeyPress):
            return self._key(e, k == QEvent.KeyPress)
        elif k == QEvent.Hide and self.held:
            self._drop_all()
        return False

    def _hover(self, p):
        if p is not self.over:
            self.over = p
            self.sheet.setCursor(Qt.SizeAllCursor) if p else self.sheet.unsetCursor()
            self.marks.update()

    def _pressed(self, e):
        p = self.at(e.position())
        self.held = (p, self._paper(e)) if p else None
        self.pics, self.delta, self.lines = None, (0, 0), []

    def _paper(self, e):
        """Where the mouse is on the paper, in points. Zooming while dragging does not change it."""
        return (e.position() - self.corner()) / self.sheet.k

    def _moved(self, e):
        if not self.held:
            if not e.buttons():
                self._hover(self.at(e.position()) if self.sheet.data else None)
            return False
        if not e.buttons() & Qt.LeftButton:  # The button was let go outside the program
            self._drop_all()
            return False
        p, start = self.held
        d = self._paper(e) - start
        if not self.pics and (d * self.sheet.k).manhattanLength() < QApplication.startDragDistance():
            return False
        if (not self.pics or self.lifted != self.sheet.k) and not self._lift(p):
            self._drop_all()
            return False
        self._to(d.x(), d.y(), not e.modifiers() & Qt.AltModifier)
        if self.sheet.scale:
            at = e.position().toPoint()
            self.sheet.board.ensureVisible(at.x(), at.y(), 16, 16)
        return True

    def _lift(self, p):
        """Make the pictures of the part and of the page without it."""
        m, k, r = self.look(), self.sheet.k, self.sheet.devicePixelRatioF()
        if not m or not FZ.acquire(timeout=.3):
            return False
        try:
            b = engine.fitz.Rect(p.box) + (-6, -8, 6, 8)
            page, _ = _drawn(m.picture(p.page, but=p), k, r)
            self.pics = page, *_drawn(m.picture(p.page, only=p), k, r, b & engine.fitz.Rect(0, 0, m.W, m.H))
        except (EditError, *engine.BAD):
            return False
        finally:
            FZ.release()
        self.others, self.lifted = [o for o in self.parts() if o is not p], k
        self.win.popup.hide()
        QToolTip.hideText()
        self.over = None
        return True

    def _to(self, dx, dy, snapping=True):
        p, m, lines = self.held[0], self.seen, []
        if snapping:
            dx, dy, lines = snap(p, self.others, dx, dy, NEAR / self.sheet.k, m.W, m.H)
        x, y = placing.kept_in(p.box, dx, dy, m.W, m.H)
        self.delta, self.lines = (x, y), [n for n in lines if (x == dx if n[0] == "x" else y == dy)]
        self.marks.update()

    def _released(self, e):
        held, self.held = self.held, None
        if self.pics:
            p, d = held[0], self.delta
            self.chosen = p.name
            self.sheet.setFocus()
            if any(abs(v) >= .05 for v in d):
                self._put(p, p.dx + d[0], p.dy + d[1])
            self.pics = None
            self.marks.update()
            self._hover(self.at(e.position()))
            return True
        if held:
            if e.modifiers() & Qt.ControlModifier:  # Only choose it
                self.chosen = held[0].name
                self.sheet.setFocus()
                self.marks.update()
                return True
            if self.win.adder:
                self._aim(held[0], (e.position() - self.corner()) / self.sheet.k)
            text = self.sheet.line_at(e.position())
            field = held[0].name.startswith("firm:") and self.win.fields.w.get(held[0].name.split("|")[-1])  # A row of one field, whose label is printed letter by letter
            if not (self.win._show_field(field) if field else text and self.win._locate(text)):  # It leads to no field, so the arrow keys move it
                self.chosen = held[0].name
                self.sheet.setFocus()
            self.marks.update()
            return True
        self.chosen = ""
        self.marks.update()
        return False

    def _aim(self, p, at):
        """Tell which row of a table was clicked."""
        text = [m for m in p.marks if m.kind == "text" and m.src]
        if text:
            y = min((abs(m.base + p.dy - m.size * .35 - at.y()), m.base) for m in text)[1]
            self.win.adder.aim(*(m.src for m in text if abs(m.base - y) < m.size))

    def _drop_all(self):
        """Give up a drag."""
        self.held = self.pics = None
        self.marks.update()

    def _key(self, e, press):
        k, ctrl, shift = e.key(), bool(e.modifiers() & Qt.ControlModifier), bool(e.modifiers() & Qt.ShiftModifier)
        what = None
        if self.pics:
            what = self._drop_all if k == Qt.Key_Escape else lambda: None  # Nothing else while dragging
        elif ctrl and k in (Qt.Key_Z, Qt.Key_Y):
            what = lambda: self.step(k == Qt.Key_Y or shift)
        elif self.chosen and k == Qt.Key_Escape:
            what = lambda: (setattr(self, "chosen", ""), self.marks.update())
        elif self.chosen and k in ARROWS and not ctrl:
            what = lambda: self.nudge(*(v * (10 if shift else 1) for v in ARROWS[k]))
        if not what:
            return False
        e.accept()
        if press:
            what()
        return True

    # ----- changing the placement -----
    def nudge(self, dx, dy):
        if (p := self.part(self.chosen)) and self.seen:
            dx, dy = placing.kept_in(p.box, dx, dy, self.seen.W, self.seen.H)
            if dx or dy:
                last, self.nudged = self.nudged, (time.monotonic(), p.name)
                self._put(p, p.dx + dx, p.dy + dy, last[1] == p.name and time.monotonic() - last[0] < .8 and bool(self.past))
                self.nudged = time.monotonic(), p.name

    def _put(self, p, dx, dy, same=False):
        """Move a part. With same, it is undone together with the change before."""
        place = {k: list(v) for k, v in self.win._place().items() if k != p.name}
        if abs(dx) >= .05 or abs(dy) >= .05:
            place[p.name] = [round(dx, 2), round(dy, 2)]
        self._set(place, same)

    def _set(self, place, same=False):
        if not same:
            self.past.append(self.win._place())
        self.next, self.nudged = [], (0, "")
        self._store(place)

    def _store(self, place):
        id, every = self.win.form["id"], dict(self.win.store.get("form_place", {}))
        every.pop(id, None)
        self.win.store.set("form_place", {**every, id: place} if place else every)
        self.win.timer.stop()
        self.win._preview()

    def step(self, forward=False):
        """Undo or redo."""
        a, b = (self.next, self.past) if forward else (self.past, self.next)
        if a:
            b.append(self.win._place())
            self.nudged = 0, ""
            self._store(a.pop())

    def reset(self):
        if self.win._place():
            self._set({})
        self.sheet.setFocus()

    def forget(self):
        """Another form is shown."""
        self._drop_all()
        self.past, self.next, self.chosen, self.of, self.seen, self.over = [], [], "", None, None, None
        self.sheet.unsetCursor()

    def fresh(self):
        """The preview was drawn again."""
        self.over = None
        self.marks.raise_()
        self.marks.update()

    # ----- drawing -----
    def paint(self, q):
        if not self.sheet.data or not self.win.can_move or not self.sheet.pixmap():
            return
        k, c = self.sheet.k, self.corner()
        out = lambda b, by=3: QRectF(c.x() + b[0] * k - by, c.y() + b[1] * k - by, (b[2] - b[0]) * k + 2 * by, (b[3] - b[1]) * k + 2 * by)
        q.setPen(QPen(QColor(theme.MARK), 1))
        if self.pics:
            page, piece, at = self.pics
            d = QPointF(*self.delta) * k
            size = page.deviceIndependentSize()
            q.drawPixmap(c, page)
            q.save()
            q.setPen(QColor(theme.EDGE))
            q.drawRect(QRectF(c.x(), c.y(), size.width() - 1, size.height() - 1))
            q.restore()
            q.setClipRect(QRectF(c, size))
            q.drawPixmap(c + at + d, piece)
            q.setClipping(False)
            for way, v in self.lines:
                v = round(v * k + (c.x() if way == "x" else c.y())) + .5
                q.drawLine(QPointF(v, c.y()), QPointF(v, c.y() + size.height())) if way == "x" else q.drawLine(QPointF(c.x(), v), QPointF(c.x() + size.width(), v))
            b = self.held[0].box
            return q.drawRect(out((b[0] + self.delta[0], b[1] + self.delta[1], b[2] + self.delta[0], b[3] + self.delta[1])))
        if self.over and self.over.page == self.sheet.n and self.of is self.sheet.data:
            q.drawRect(out(self.over.box))
        if self.chosen and self.sheet.hasFocus() and (p := self.part(self.chosen)):
            q.setPen(QPen(QColor(theme.MARK), 2))
            q.drawRect(out(p.box, 4))


class Adder(QWidget):
    """Rows the user adds to the table of a form."""
    changed = Signal()

    def __init__(self, form, rows, vault):
        super().__init__()
        self.form, self.vault = form, vault
        clean = [{k: str(r.get(k) or "") for k in ("table", "after", "label", "value")} for r in rows if isinstance(r, dict)]
        self.rows = placing.ordered(form, clean)
        for r in self.rows:
            r["value"] = r["value"] or self._own(r)
        self.where = QComboBox()
        self.where.setAccessibleName("추가할 위치")
        self.where.setToolTip("새 항목을 추가할 위치를 선택합니다")
        _Calm(self.where)
        self.where.setMinimumContentsLength(10)
        self.where.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.spots = []
        for name, rs in placing._spots(form):
            for r in rs:
                self.spots.append((name, placing._label(r)))
                names = ", ".join(" ".join(placing.forms.FORMAL.get(x := c[0].lstrip("?"), x).split()) for c in r)
                self.where.addItem(f"'{raw(names)}' 아래")
        self.where.setCurrentIndex(len(self.spots) - 1)
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(2)
        self.grid.setVerticalSpacing(8)
        self.grid.setColumnMinimumWidth(1, 2)
        self.grid.setColumnStretch(2, 1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        lay.addLayout(self.grid)
        self.add_btn = button("항목 추가", self.add, tip="표에 새 항목을 추가합니다")
        lay.addLayout(row(self.add_btn, self.where, stretch=1))
        self._lay()

    def value(self):
        return [dict(r) for r in self.rows]

    def blank(self):
        return placing.values(self.rows, True)

    def touched(self, first):
        """Whether anything differs from the remembered rows."""
        bare = lambda rs: [(r.get("table"), r.get("after"), r.get("label")) for r in rs]
        return bare(self.rows) != bare(first) or any(r["value"].strip() and r["value"] != self._own(r) for r in self.rows)

    def _own(self, r):
        """Registered company name for a row that asks for it."""
        return str(self.vault.org().get("회사명") or "") if r["label"].strip() in placing.COMPANY else ""

    def _lay(self, at=None, side=0):
        form = self.form
        while it := self.grid.takeAt(0):
            it.widget().hide()
            it.widget().deleteLater()
        self.boxes = []
        for i, r in enumerate(self.rows):
            a, b = Line(r["label"], placeholderText="항목 이름"), Line(r["value"], placeholderText="내용")
            a.setFixedWidth(98)
            a.setAccessibleName("추가한 항목의 이름")
            b.setAccessibleName("추가한 항목의 내용")
            a.textChanged.connect(lambda s, r=r, b=b: self._named(r, s, b))
            b.textChanged.connect(lambda s, r=r: self._typed(r, s))
            tools = [button("", lambda i=i, d=d: self.shift(i, d), "nav", icon, tip) for icon, d, tip in (("up", -1, "위로 이동"), ("down", 1, "아래로 이동"))]
            tools.append(button("", lambda i=i: self.drop(i), "nav", "trash", "항목 삭제"))
            for t, tip in zip(tools, ("위로 이동", "아래로 이동", "항목 삭제")):
                t.setAccessibleName(tip)
                t.setFixedSize(30, 32)
                t.setStyleSheet("padding: 0; text-align: center")
            for c, w in zip((0, 2, 3, 4, 5), (a, b, *tools)):
                self.grid.addWidget(w, i, c)
                w.show()  # A widget not shown yet takes no cursor
            self.boxes.append((a, b, *tools))
            for t, d in zip(tools, (-1, 1)):
                t.setEnabled(placing.move(form, self.rows, i, d)[0] != self.rows)
        for x, y in zip(self.boxes, self.boxes[1:]):
            QWidget.setTabOrder(x[-1], y[0])
        if at is not None and self.boxes:
            self.boxes[at][side].setFocus()
            QTimer.singleShot(0, self, self._reveal)

    def _reveal(self):
        """Scroll to the row being edited once the rows have their place."""
        area, w = self.parentWidget(), QApplication.focusWidget()
        while area and not isinstance(area, QScrollArea):
            area = area.parentWidget()
        if area and w and self.isAncestorOf(w):
            QApplication.sendEvent(area, QEvent(QEvent.LayoutRequest))
            area.ensureWidgetVisible(w)
            area.ensureWidgetVisible(self.add_btn)

    def _named(self, r, s, box):
        was, r["label"] = self._own(r), s
        if not r["value"] or r["value"] == was:  # Not typed by hand
            r["value"] = self._own(r)
            box.setText(r["value"])
        self.changed.emit()

    def _typed(self, r, s):
        r["value"] = s
        self.changed.emit()

    def add(self):
        table, after = self.spots[self.where.currentIndex()]
        r = dict(table=table, after=after, label="", value="")
        self.rows = placing.ordered(self.form, [*self.rows, r])
        self._lay(next(i for i, x in enumerate(self.rows) if x is r))
        self.changed.emit()

    def drop(self, i):
        del self.rows[i]
        self._lay()
        (self.boxes[min(i, len(self.boxes) - 1)][0] if self.boxes else self.add_btn).setFocus()
        self.changed.emit()

    def shift(self, i, d):
        self.rows, at = placing.move(self.form, self.rows, i, d)
        self._lay(at, 2 if d < 0 else 3)
        self.changed.emit()

    def aim(self, *keys):
        """The row clicked in the preview, known by its names and fields. New rows go below it."""
        near = lambda r: sum(k in (c[0].lstrip("?"), c[1]) or "{%s}" % k in c[1] for k in set(keys) for c in r)
        hits = [near(r) for _, rs in placing._spots(self.form) for r in rs]
        for i, r in enumerate(self.rows):  # A new row below an added one belongs to the same spot
            if placing.key(i) in keys and (at := placing.home(self.form, r)) in self.spots:
                hits[self.spots.index(at)] += 1
        if max(hits):
            self.where.setCurrentIndex(hits.index(max(hits)))

    def find(self, text, known=()):
        """Box of the added row with this text in the document. known holds text that belongs to the fields of the form."""
        flat = lambda s: "".join(s.split())
        for (a, b, *_), r in zip(self.boxes, self.rows):
            if text and text in (flat(r["label"]), flat(r["label"] + r["value"])):
                return a
            if text and text == flat(r["value"]) and text not in known:
                return b
        return None

    def _index(self, key):
        return next((i for i in range(len(self.rows)) if placing.key(i) == key), None)

    def edit(self, key):
        """Box of the value with this name."""
        return self.boxes[self._index(key)][1]

    def put(self, key, v):
        if (i := self._index(key)) is not None:
            self.boxes[i][1].setText(v)
