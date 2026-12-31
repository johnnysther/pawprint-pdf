"""Editing the rows, columns and cells of a table printed in the document: the menu, the outline of what a command will act on, and typing into new cells.
Loaded when the menu of a page is opened over text or a table."""
import dataclasses

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QMenu, QMessageBox

from .. import blanks, fonts, gridedit, gridfind, pagepics
from ..engine import BAD, LINE, EditError, Mask, Picture, Text, text_size
from ..lang import tr
from .view import area, emptied, same_place, shift
from .widgets import FZ, ask, by_pause

LONG = 600_000  # Content longer than this (bytes) is a drawing. It is not searched for tables while the mouse moves or a menu opens
LIT = "#592350c8"
ACTS = (("row_above", "위에 행 삽입"), ("row_below", "아래에 행 삽입"), ("col_left", "왼쪽에 열 삽입"), ("col_right", "오른쪽에 열 삽입"), None,
        ("row_delete", "행 삭제"), ("col_delete", "열 삭제"), None,
        ("cell_down", "셀 삽입 (아래로 밀기)"), ("cell_right", "셀 삽입 (오른쪽으로 밀기)"), ("cell_up", "셀 삭제 (위로 당기기)"), ("cell_left", "셀 삭제 (왼쪽으로 당기기)"), None,
        ("split_cols", "셀을 좌우로 나누기"), ("split_rows", "셀을 상하로 나누기"), ("merge_right", "오른쪽 셀과 병합"), ("merge_down", "아래쪽 셀과 병합"))
SAID = {"row_above": "행을 삽입했습니다.", "row_below": "행을 삽입했습니다.", "col_left": "열을 삽입했습니다.", "col_right": "열을 삽입했습니다.", "row_delete": "행을 삭제했습니다.", "col_delete": "열을 삭제했습니다.",
        "cell_down": "셀을 삽입했습니다.", "cell_right": "셀을 삽입했습니다.", "cell_up": "셀을 삭제했습니다.", "cell_left": "셀을 삭제했습니다.",
        "split_cols": "셀을 나누었습니다.", "split_rows": "셀을 나누었습니다.", "merge_right": "셀을 병합했습니다.", "merge_down": "셀을 병합했습니다."}


# ---------- Finding ----------
def tables(win, n):
    """Tables of page n. Looked for again only when the content changes."""
    data = win.doc.data
    kept = getattr(win, "_grids", None)
    if not kept or kept[0] is not data:
        kept = win._grids = data, {}
    if n not in kept[1]:
        with FZ:
            try:
                short = pagepics.length(win.view.fdoc, n) < LONG
            except BAD:
                short = False
            kept[1][n] = gridedit.look(data, n) if short else []
    return kept[1][n]


def at(win, n, x, y):
    return gridfind.at(tables(win, n), x, y)


def reach(t, x, y, op):
    """Rectangles of the cells a command acts on."""
    row, col = t.place(x, y)
    k = t.grid[row][col]
    c = t.cells[k]
    x0, y0, x1, y1 = t.box
    if op.startswith("row"):
        rows = (row, row + 1) if op == "row_delete" else (c.r1 - 1, c.r1) if op == "row_below" else (c.r0, c.r0 + 1)
        return [(x0, t.ys[rows[0]], x1, t.ys[rows[1]])]
    if op.startswith("col"):
        cols = (col, col + 1) if op == "col_delete" else (c.c1 - 1, c.c1) if op == "col_right" else (c.c0, c.c0 + 1)
        return [(t.xs[cols[0]], y0, t.xs[cols[1]], y1)]
    other = beside(t, k, op == "merge_down") if op.startswith("merge") else None
    return [t.rect(k)] + ([t.rect(other)] if other is not None else [])


def beside(t, k, down):
    """The cell right of or below cell k that it can be merged with, or None."""
    c = t.cells[k]
    return next((i for i, o in enumerate(t.cells) if (o.r0 == c.r1 and (o.c0, o.c1) == (c.c0, c.c1) if down else o.c0 == c.c1 and (o.r0, o.r1) == (c.r0, c.r1))), None)


def able(t, x, y, op):
    """Whether a command can be used here, as far as the shape of the table tells."""
    row, col = t.place(x, y)
    k = t.grid[row][col]
    c = t.cells[k]
    if op == "row_delete":
        return t.rows > 1
    if op == "col_delete":
        return t.cols > 1
    if op.startswith("merge"):
        return not t.guessed and beside(t, k, op == "merge_down") is not None
    if op.startswith("split"):
        return not t.guessed
    if op in ("cell_down", "cell_up"):
        return all((o.c0, o.c1) == (c.c0, c.c1) and o.r1 - o.r0 == 1 for o in t.cells if o.r0 >= c.r0 and o.c0 < c.c1 and c.c0 < o.c1)
    if op in ("cell_right", "cell_left"):
        return all((o.r0, o.r1) == (c.r0, c.r1) for o in t.cells if o.c0 >= c.c0 and o.r0 < c.r1 and c.r0 < o.r1)
    return True


# ---------- Menu ----------
def show(win, n, rects):
    win.view.mark(n, list(rects), LIT)


def fill(win, m, n, pt, t):
    """Puts the commands into menu m. What each acts on is outlined while the mouse is over it."""
    v = win.view
    old = []

    def leave():
        if old:
            v.marks = old.pop()
            v.viewport().update()

    def enter(op):
        if not old:
            old.append(dict(v.marks))
        show(win, n, reach(t, *pt, op))
    m.aboutToShow.connect(lambda: enter("cell"))
    m.aboutToHide.connect(leave)
    for one in ACTS:
        if not one:
            m.addSeparator()
            continue
        op, name = one
        a = m.addAction(name, lambda op=op: (leave(), win._safe(lambda: apply(win, n, pt, op))))
        a.setEnabled(able(t, *pt, op))
        a.hovered.connect(lambda op=op: enter(op))


def menu(win, m, n, pt):
    """Adds the table commands to the menu of a page, if there is a table under the mouse."""
    t = at(win, n, *pt)
    if t:
        fill(win, m.addMenu("표 편집"), n, pt, t)
        m.addSeparator()


class Picker(QObject):
    """After the button in the task panel: outlines the cell under the mouse, and opens the commands where the page is clicked."""

    def __init__(self, win):
        super().__init__(win.view)
        self.win, self.view, self.mode, self.lit = win, win.view, win.view.mode, None
        self.view.viewport().installEventFilter(self)
        self.view.installEventFilter(self)

    def stop(self):
        self.view.viewport().removeEventFilter(self)
        self.view.removeEventFilter(self)
        self._light(None)
        if getattr(self.win, "_picker", None) is self:
            self.win._picker = None
        self.deleteLater()

    def _light(self, new, rects=()):
        if new != self.lit:
            self.lit = new
            if self.view.doc:
                show(self.win, new[0] if new else 0, rects)

    def _under(self, pos):
        page, pt = self.view.at(pos)
        t = page and at(self.win, page.n, pt.x(), pt.y())
        return page, pt, t

    def eventFilter(self, w, e):
        kind = e.type()
        if not self.view.doc or self.view.mode != self.mode:
            if kind != QEvent.Paint:
                self.stop()
            return False
        if kind == QEvent.KeyPress and e.key() == Qt.Key_Escape:
            self.stop()
            return True
        if w is not self.view.viewport():
            return False
        if kind == QEvent.MouseMove and not e.buttons():
            page, pt, t = self._under(e.position().toPoint())
            self._light((page.n, id(t), t.at(pt.x(), pt.y())) if t else None, reach(t, pt.x(), pt.y(), "cell") if t else ())
            w.setCursor(Qt.PointingHandCursor if t else Qt.ArrowCursor)
            return True
        if kind == QEvent.MouseButtonPress and e.button() == Qt.LeftButton:
            (page, pt, t), where = self._under(e.position().toPoint()), e.globalPosition().toPoint()  # The event is gone when the menu opens
            self.stop()
            if t:
                QTimer.singleShot(0, lambda: popup(self.win, page.n, (pt.x(), pt.y()), t, where))
            else:
                self.win.say(gridedit.SCAN if self._scanned(page) else "선택한 위치에 표가 없습니다. 표 안의 셀을 클릭하세요.")
            return True
        return False

    def _scanned(self, page):
        from ..textedit import is_scan
        with FZ:
            return bool(page) and is_scan(self.view.fdoc[page.n])


def popup(win, n, pt, t, where=None):
    m = QMenu(win)
    fill(win, m, n, pt, t)
    m.exec(where or QCursor.pos())


def pick(win):
    """The button in the task panel."""
    if not win.view.close_editor():
        return
    if old := getattr(win, "_picker", None):
        old.stop()
    win._picker = Picker(win)
    win.say("편집할 셀을 클릭하세요.")


# ---------- Doing it ----------
def _roomy(win, room):
    """Asks what to do when there is no room below. rows, page, or an empty string to stop."""
    text = "페이지 아래쪽에 공간이 부족합니다."
    if not room.rows:
        return "page" if ask(win, text + "\n페이지에 들어가지 않는 내용을 새 페이지로 옮길까요?", "새 페이지로 이동") else ""
    if not room.page:
        return "rows" if ask(win, text + "\n표의 행 높이를 줄일까요?", "행 높이 줄이기") else ""
    m = QMessageBox(QMessageBox.Question, "요랑이 PDF", by_pause(text + "\n표의 행 높이를 줄이거나 페이지에 들어가지 않는 내용을 새 페이지로 옮길 수 있습니다."), parent=win)
    ways = {m.addButton("행 높이 줄이기", QMessageBox.AcceptRole): "rows", m.addButton("새 페이지로 이동", QMessageBox.AcceptRole): "page"}
    m.addButton("취소", QMessageBox.RejectRole)
    m.exec()
    return next((v for b, v in ways.items() if m.clickedButton() is b), "")


def _rect(m):
    r = area(m)
    return r.x(), r.y(), r.right(), r.bottom()


def apply(win, n, pt, op):
    """Changes the table at pt of page n and opens the first new cell for typing."""
    d, v = win.doc, win.view
    if tr("_날인") in d.name and not ask(win, "파일 이름에 '_날인'이 있습니다.\n본문을 편집하면 날인 후에 변경된 문서로 보일 수 있습니다. 계속 편집할까요?", "계속 편집"):
        return
    got = change(win, n, pt, op)
    if not got:
        return
    win.say(tr(SAID[op]) + (" " + tr("페이지에 들어가지 않는 내용을 새 페이지로 옮겼습니다.") if got.added else ""), "실행 취소", win.undo)
    if got.cells:
        win._typist = Typist(win, n, got.cells)
        win._typist.open(0)


def change(win, n, pt, op, high=0., asks=True):
    """Changes the table and carries along everything that lies on the page. Returns what gridedit did, None if the user stopped it. Without asks, Room is raised instead."""
    d, v = win.doc, win.view
    typed = win._typed_in([n])
    mine = [m for m in d.items if m.page == n]
    known = {b.key: b for b in [*(v.all_blanks(n) if n in v.blanks else d.extra.get(n, [])), *(b for bs in typed.values() for b in bs)]}
    boxes = [(("item", k), _rect(m), "mask" if isinstance(m, Mask) else "item") for k, m in enumerate(mine) if not emptied(m)]
    boxes += [(("blank", k), tuple(b.rect), "item") for k, b in known.items()]
    how, data = "", d.data
    while True:
        try:
            got = win._heavy(lambda: gridedit.act(data, n, pt, op, boxes, how, high), slow=len(data) > 2_000_000)
            break
        except gridedit.Room as e:
            if not asks:
                raise
            how = _roomy(win, e)
            if not how or win.doc is not d or d.data is not data:
                return None
    for k, m in enumerate(mine):  # The picture a cover is made of cannot be stretched
        new = got.boxes.get(("item", k))
        if isinstance(m, Mask) and m.png and new and (abs(new[1][2] - new[1][0] - m.w) > .5 or abs(new[1][3] - new[1][1] - m.h) > .5):
            raise EditError(gridedit.HIDDEN)
    redo, last = list(d.redo), d.undo[-1] if d.undo else None
    try:
        _carry(win, n, got, mine, known, typed)
    except BaseException:  # Never leave half a change
        if d.undo and d.undo[-1] is not last:
            win._swap(d.undo, d.redo)
        d.redo[:] = redo
        raise
    return got


def _carry(win, n, got, mine, known, typed):
    """Puts the changed content into the document and moves what lies on the page along."""
    d, v = win.doc, win.view
    where = {i: i + (i > n) * got.added for i in range(len(v.pages))}
    marks = {}
    win.change(got.data, kinds=[str], where=where, stay=d.items, carry=False)
    move = d.moves[-1]
    gone = set()
    for k, m in enumerate(mine):
        new = got.boxes.get(("item", k), 0)
        if new is None:
            gone.add(id(m))
        elif new:
            was = m.mark if isinstance(m, Mask) else None
            _place(m, new[1])
            m.page = n + new[0]
            if was:
                marks[was] = m.mark
    d.items = [m for m in d.items if id(m) not in gone]
    d.sure |= {b for a, b in marks.items() if a in d.sure}
    move.marks = marks

    def moved(k, b):
        new = got.boxes.get(("blank", b.key))
        if not new:
            return None
        dx, dy = new[1][0] - b.rect[0], new[1][1] - b.rect[1]
        by = lambda q: (q[0] + dx, q[1] + dy, q[2] + dx, q[3] + dy) + tuple(q[4:])
        return dataclasses.replace(b, page=n + new[0], rect=by(b.rect), parts=[by(p) for p in b.parts])
    extra = d.extra.pop(n, [])
    for b in extra:
        if to := moved(n, b):
            d.extra.setdefault(to.page, []).append(to)
    move.pages, move.move = {n}, moved
    win._carry(move, typed)
    _regroup(win, [m for m in mine if id(m) not in gone and getattr(m, "group", "")], known, moved, n, got.added)
    v.show_items()
    win._thumbs()
    win._changed()


def _place(m, r):
    """Puts item m into rectangle r. Covers take its size, other things only move."""
    old = _rect(m)
    if isinstance(m, Mask):
        wordy = m.spot and tuple(m.spot) == (m.x, m.y, m.w, m.h)
        m.x, m.y = r[0], r[1]
        if not m.png:
            m.w, m.h = r[2] - r[0], r[3] - r[1]
        m.spot = (m.x, m.y, m.w, m.h) if wordy else m.spot
        return
    dx, dy = (r[0] + r[2] - old[0] - old[2]) / 2, (r[1] + r[3] - old[1] - old[3]) / 2
    if dx or dy:
        shift(m, dx, dy)
        if isinstance(m, Picture) and m.was:
            m.was = ()


def _regroup(win, ms, known, moved, n, added):
    """Values filled into fields stay values of the same fields, which are named after their place."""
    if not ms:
        return
    v = win.view
    win._look_again([n] + [n + 1] * added, {k: b for k, b in v.blanks.items() if k not in (n, n + 1)})
    now = {k: v.all_blanks(k) for k in ([n] + [n + 1] * added)}
    for m in ms:
        b = known.get(m.group)
        to = b and moved(n, b)
        new = to and next((x for x in now.get(to.page, ()) if (x.own == b.own if b.own else same_place(x, to.rect))), None)
        if new:
            m.group = new.key
        elif not (v.sums() and m.group in v.sums().keys):
            m.group = ""


# ---------- Typing into new cells ----------
class Typist:
    """Opens the new cells one after another. Tab and Shift+Tab go to the next and the previous one, Esc and Enter finish."""

    def __init__(self, win, n, cells):
        self.win, self.doc, self.n, self.cells, self.made, self.step = win, win.doc, n, cells, {}, 0

    def _style(self, c):
        st = c.look or dict(self.win.view.look)
        high = c.rect[3] - c.rect[1]
        return {**st, "size": min(st["size"], max(5, high / LINE))}

    def open(self, k):
        v = self.win.view
        if self.win.doc is not self.doc or not 0 <= k < len(self.cells):
            return self._over()
        c, m = self.cells[k], self.made.get(k)
        if m and not any(m is x for x in self.doc.items):  # Taken back by undo
            m = None
        st, (x0, y0, x1, y1) = self._style(c), c.rect
        high = st["size"] * LINE
        page = self.n + c.page
        v.show_rect(page, (x0, y0, x1, y1)) if not self._visible(page, c.rect) else None
        show(self.win, page, [c.rect])
        text = blanks.unwrap(m.text.split("\n"), self._wide(c), m.size, fonts.by_menu(m.font, m.bold)) if m else ""
        one = y1 - y0 < high * 2.4
        v.open_editor(page, x0 + min(c.pad, 6), max(y0 + 1, (y0 + y1 - high) / 2 if one else y0 + 2), max(20, x1 - x0 - 2 * min(c.pad, 6)), min(high, y1 - y0 - 2) if one else y1 - y0 - 4, text, st["size"], one,
                      lambda s: self._done(k, s), font=st["font"], bold=st["bold"], color=st["color"])
        ed = v.editor
        if ed:
            self.step, ed.keys = 0, self._key

    def _visible(self, page, r):
        v = self.win.view
        q = v.view_rect(page, r)
        return v.viewport().rect().contains(q.toRect() if hasattr(q, "toRect") else q)

    @staticmethod
    def _wide(c):
        return max(5, c.rect[2] - c.rect[0] - min(c.pad, 8) - 3)

    def _key(self, e):
        """Tab, Shift+Tab or Esc was pressed in the editor. True if the key is used up."""
        if e.key() not in (Qt.Key_Tab, Qt.Key_Backtab, Qt.Key_Escape):
            return False
        back = e.key() == Qt.Key_Backtab or e.modifiers() & Qt.ShiftModifier
        self.step = 0 if e.key() == Qt.Key_Escape else -1 if back else 1
        self.win.view.editor.finish(True)
        return True

    def _done(self, k, s):
        """The editor of cell k was closed with text s."""
        v, step, m = self.win.view, self.step, self.made.get(k)
        if self.win.doc is not self.doc:
            return
        if m and not any(m is x for x in self.doc.items):
            m = None
        if s.strip():
            grown = self._grow(k, s.strip())
            new = self.laid(self.cells[k], s.strip())
            if not m:
                self.made[k] = new
                v.add([new], False)
            elif grown or (new.text, new.size) != (m.text, m.size):
                self.doc.push()
                vars(m).update(vars(new))
                v.show_items()
                v.changed.emit()
            if grown:  # The row got higher only for this text, so both are undone at once
                self.doc.undo.pop()
        elif m:
            v.remove([m])
            self.made.pop(k)
        go = k + step
        if step and 0 <= go < len(self.cells):
            QTimer.singleShot(0, lambda: self.win._safe(lambda: self.open(go)))
        else:
            self._over()

    def _grow(self, k, s):
        """Makes the row of cell k high enough for text s. Returns whether it did."""
        c, st = self.cells[k], self._style(self.cells[k])
        x0, y0, x1, y1 = c.rect
        more = len(blanks.wrap(s, self._wide(c), st["size"], fonts.by_menu(st["font"], st["bold"]))) * st["size"] * LINE + 3 - (y1 - y0)
        if more < 1 or not at(self.win, self.n + c.page, (x0 + x1) / 2, (y0 + y1) / 2):
            return False
        try:
            got = change(self.win, self.n + c.page, ((x0 + x1) / 2, (y0 + y1) / 2), "row_taller", more, False)
        except EditError:  # No room. The text is made smaller instead
            return False
        for o in self.cells:
            a, b, e, f = o.rect
            if o.page == c.page:
                o.rect = (a, b, e, f + more) if b < y1 - 1 and f > y1 - 1 else (a, b + more, e, f + more) if b >= y1 - 1 else o.rect
        return bool(got)

    def _over(self):
        if self.win.view.doc is self.doc and self.doc:
            self.win.view.mark(0, [])
        if getattr(self.win, "_typist", None) is self:
            self.win._typist = None

    def laid(self, c, s):
        """Text s as an item that fits the cell, looking like the neighboring one."""
        st, (x0, y0, x1, y1), wide = self._style(c), c.rect, self._wide(c)
        key, size = fonts.by_menu(st["font"], st["bold"]), st["size"]
        while True:
            rows = blanks.wrap(s, wide, size, key)
            if len(rows) * size * LINE <= y1 - y0 + .5 or size <= st["size"] * .6:
                break
            size = max(size - .25, st["size"] * .6)
        m = Text(self.n + c.page, 0, 0, "\n".join(rows), st["font"], round(size, 2), st["color"], st["bold"], align=c.align if len(rows) > 1 and c.align != "left" else "")
        w, h = text_size(m)
        m.x = {"center": (x0 + x1 - w) / 2, "right": x1 - c.pad - w}.get(c.align, x0 + c.pad)
        m.y = (y0 + y1 - h) / 2
        return m
