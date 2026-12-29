"""Selecting several pages by dragging in the page list, and inserting files dropped on the list at that position. Called on a mouse press or when files are dragged
in."""
from pathlib import Path

from PySide6.QtCore import QEvent, QItemSelection, QItemSelectionModel, QObject, QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtWidgets import QAbstractItemView, QApplication, QFrame, QListWidget, QRubberBand

from .. import convert, engine, ops
from .tools import left_out, natural, read_any
from .widgets import FZ, dropped_files

EDGE = 24  # Scroll when within this distance of the top or bottom edge of the list


def nudge(t, y):
    """Scroll a little if the cursor is at the edge of the list."""
    b, h = t.verticalScrollBar(), t.viewport().height()
    far = min(0, y - EDGE) or max(0, y - h + EDGE)
    if far:
        b.setValue(b.value() + round(max(-40, min(40, far))))


class Band(QObject):
    """From pressing on an empty spot until release. Pressing and releasing alone is the same as a click."""

    def __init__(self, t, e, spot, change=None, done=None):
        """spot(rectangle) is the part of an item's rectangle that must be touched to select it. change(function) calls the function that changes the selection, and
        done is what to do after it ends."""
        super().__init__(t)
        self.t, self.start, self.at, self.on, self.rows = t, e.position().toPoint(), e.position().toPoint(), False, None
        self.change, self.done = change or (lambda fn: fn()), done
        self.base = {t.row(i) for i in t.selectedItems()} if e.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier) else set()
        top = self._top()
        self.rects = [spot(t.visualItemRect(t.item(i))).translated(-top) for i in range(t.count())]
        self.start -= top
        self.box = QRubberBand(QRubberBand.Rectangle, t.viewport())
        self.timer = QTimer(self, interval=30, timeout=self._scroll)
        t.viewport().installEventFilter(self)

    def _top(self):
        """Position of the first item, moved by the amount the list is scrolled."""
        return self.t.visualItemRect(self.t.item(0)).topLeft() if self.t.count() else QPoint()

    def eventFilter(self, w, e):
        k = e.type()
        if k == QEvent.MouseMove:
            self.at = e.position().toPoint()
            if not self.on and (self.at - self.start - self._top()).manhattanLength() >= QApplication.startDragDistance():
                self.on = True
                self.box.show()
                self.timer.start()
            if self.on:
                self._pick()
            return True  # Passing it to the list would start dragging pages to move them
        if k == QEvent.MouseButtonRelease and e.button() == Qt.LeftButton:
            on = self.on
            self._end()
            if on:
                self.t.setState(QAbstractItemView.State.NoState)
                if self.done:
                    self.done()
            return on
        if k in (QEvent.MouseButtonPress, QEvent.Hide):  # The release was not received
            self._end()
        return False

    def _end(self):
        self.timer.stop()
        self.box.hide()
        self.t.viewport().removeEventFilter(self)
        self.box.deleteLater()
        self.deleteLater()

    def _scroll(self):
        nudge(self.t, self.at.y())
        self._pick()

    def _pick(self):
        top = self._top()
        r = QRect(self.start + top, self.at).normalized()
        self.box.setGeometry(r & self.t.viewport().rect().adjusted(-2, -2, 2, 2))
        r.translate(-top)
        r.setSize(r.size().expandedTo(QSize(1, 1)))
        rows = self.base | {i for i, q in enumerate(self.rects) if q.intersects(r)}
        if rows == self.rows:
            return
        self.rows, m, out, run = rows, self.t.model(), QItemSelection(), []
        for i in [*sorted(rows), None]:  # Consecutive pages are selected at once
            if run and i != run[-1] + 1:
                out.select(m.index(run[0], 0), m.index(run[-1], 0))
                run = []
            run.append(i)
        self.change(lambda: self.t.selectionModel().select(out, QItemSelectionModel.SelectionFlag.ClearAndSelect))


class Drops:
    """Drag and drop onto the main window's page list. A page from the list is moved; a file is inserted."""

    def __init__(self, win, put):
        self.win, self.t, self.put = win, win.thumbs, put
        self.line = QFrame(self.t.viewport(), objectName="dropline")
        self.line.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.line.hide()

    def spot(self, y):
        """Position where it goes if dropped at height y."""
        t = self.t
        at = t.indexAt(QPoint(t.viewport().width() // 2, round(y)))
        return at.row() + (y > t.visualRect(at).center().y()) if at.isValid() else 0 if y < 0 else t.count()

    def _show(self, k):
        t, n = self.t, self.t.count()
        r = t.visualItemRect(t.item(min(k, n - 1)))
        y = r.bottom() if k == n else r.top()
        self.line.setGeometry(8, max(0, min(y - 1, t.viewport().height() - 3)), t.viewport().width() - 16, 3)
        self.line.show()
        self.line.raise_()

    def over(self, e, enter=False):
        t, mine = self.t, e.source() is self.t
        if mine:
            (QListWidget.dragEnterEvent if enter else QListWidget.dragMoveEvent)(t, e)
        elif dropped_files(e):
            nudge(t, e.position().y())
        else:
            return self.line.hide()
        self._show(self.spot(e.position().y()))

    def leave(self, e):
        self.line.hide()
        QListWidget.dragLeaveEvent(self.t, e)

    def drop(self, e):
        self.line.hide()
        if e.source() is self.t:
            return self.put(e)
        fs, at, doc = dropped_files(e), self.spot(e.position().y()), self.win.doc
        if not fs:
            return
        QTimer.singleShot(0, lambda: self.win.doc is doc and self.win._safe(lambda: insert(self.win, sorted(fs, key=natural), at)))  # Keep Explorer from hanging while asking for a password


def insert(win, files, at):
    """Insert the files in order at position at. Files that cannot be read are left out and the reason reported."""
    files, ok = win.save_first(files, "삽입할 파일 목록", "을 삽입합니다")
    if ok is False:
        return
    data, old, more, locked, bad, got = win.doc.data, len(win.view.pages), 0, 0, {}, []
    for f in files:
        try:
            x = read_any(win, f, True)
        except convert.FileError as e:
            bad |= e.bad
            continue
        if x:
            got.append((f, x))
    if bad:
        left_out(win, bad, files)
    if not got:
        return
    for f, (new, info) in got:
        data = win._heavy(lambda: ops.insert(data, new, at + more))
        with FZ, engine.opened(new) as d:
            more += len(d)
        locked += info.encrypted
    win.change(data, kinds=[str], where={i: i + more * (i >= at) for i in range(old)}, stay=win.doc.items)
    win.doc.originals += [str(Path(f)) for f, _ in got]
    win._select(range(at, at + more))
    win.view.go(at)
    win.say(f"페이지 {more}개를 삽입했습니다.", "실행 취소", win.undo)
    win._unlocked(locked, "삽입")
