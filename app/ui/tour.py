"""Tutorial. Opens a sample document in a new window and has the user try features one by one, lighting up only where to click.

Lessons are in the lessons folder; here is only the part that darkens the screen, shows speech bubbles and moves to the next step.
The user's settings and registered info are neither read nor changed. A temporary folder serves as the data folder, and only the names of finished lessons are
written to tour.json in the original data folder.
"""
import copy
import json
import math
import os
import shutil
import tempfile
import time
from contextlib import suppress
from html import escape
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QDesktopServices, QDrag, QFont, QFontMetrics, QGuiApplication, QKeySequence, QPainter, QPainterPath, QPen, QPolygonF, QWindow
from PySide6.QtPrintSupport import QPrinterInfo
from PySide6.QtWidgets import (QAbstractItemView, QAbstractScrollArea, QAbstractSlider, QAbstractSpinBox, QApplication, QComboBox, QDialog, QFileDialog, QFrame, QLineEdit, QMenu,
                               QPushButton, QScrollArea, QScrollBar, QTabBar, QVBoxLayout, QWidget)
from shiboken6 import isValid

from .. import library, openwith, tourdoc
from . import lessons, main as program, printing, theme, widgets
from .full import Show
from .widgets import Roll, button, by_pause, finish_word, label, row

KEEP = {"deep", "over", "shape_now", "hit_list", "drops"}  # what is not reset to initial values even when a lesson restarts
WIDE = 1250        # if the window is narrower than this, start with the page list collapsed so the document looks wider
PAD, ROUND = 5, 8  # margin and corners around the lit spot
E = QEvent.Type
PRESS, DOUBLE, RELEASE, MOVE = E.MouseButtonPress, E.MouseButtonDblClick, E.MouseButtonRelease, E.MouseMove
WATCH = {PRESS, DOUBLE, RELEASE, MOVE, E.Wheel, E.ContextMenu, E.KeyPress, E.KeyRelease, E.Shortcut, E.ShortcutOverride, E.InputMethod, E.Show, E.WindowActivate, E.DragEnter}
GONE = RuntimeError, LookupError, AttributeError, TypeError, StopIteration  # errors raised when the window, list or document being pointed at is gone
EDITING = {Qt.Key_Backspace, Qt.Key_Delete, Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down, Qt.Key_Home, Qt.Key_End, Qt.Key_Shift, Qt.Key_Control, Qt.Key_Hangul, Qt.Key_Hangul_Hanja}


class Shade(QWidget):
    """Darkens one window. Only the spot to stay lit (hole) is cut out, and the mouse passes through this widget to what is below. Blocking is done by
    Tour.eventFilter."""

    def __init__(self, top):
        super().__init__(top)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)
        self.hole, self.bare, self.hand, self.trail, self.px = None, None, None, (), None

    def set(self, hole, bare, hand=None, trail=()):
        """bare is where not to cover (left list), hand is where to draw the hand shape, trail is the path the hand has taken."""
        top = self.parentWidget()
        if self.geometry() != top.rect():
            self.setGeometry(top.rect())
        if top.children()[-1] is not self:  # a toast or suggestion window came up on top
            self.raise_()
        if (hole, bare) != (self.hole, self.bare):
            self.hole, self.bare = hole, bare
            self.update()
        if hand != self.hand:
            was, self.hand, self.trail = self._moving(), hand, trail
            self.update(was | self._moving())
        self.show()

    def _moving(self):
        """Rectangle taken up by the hand and its path."""
        ps = [*self.trail, *([self.hand] if self.hand else [])]
        r = QPolygonF([QPointF(p) for p in ps]).boundingRect().toAlignedRect() if ps else QRect()
        return r.adjusted(-20, -20, 40, 44) if ps else r

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        whole, cut = QPainterPath(), QPainterPath()
        whole.addRect(QRectF(self.rect()))
        if self.bare:
            cut.addRect(QRectF(self.bare))
        if self.hole:
            cut.addRoundedRect(QRectF(self.hole), ROUND, ROUND)
        p.fillPath(whole - cut, QColor(*theme.DIM))
        if self.hole:
            p.setPen(QPen(QColor(theme.INVERSE_ACCENT if not theme.dark else theme.ACCENT), 2))
            p.drawRoundedRect(QRectF(self.hole).adjusted(1, 1, -1, -1), ROUND, ROUND)
        if self.hand:
            if len(self.trail) > 1:
                p.setPen(QPen(QColor(theme.MARK), 2.5, Qt.DotLine, Qt.RoundCap))
                p.drawPolyline(QPolygonF([QPointF(q) for q in self.trail]))
            self.px = self.px or theme.pixmap(theme.HAND, 34, self.devicePixelRatioF())
            p.drawPixmap(self.hand - QPoint(14, 3), self.px)


class Bubble(QWidget):
    """Speech bubble stating what to do. Floated separately so it can sit over menus or other windows, and clicking it does not take the cursor from where the user
    was typing."""
    WIDE, TAIL = 296, 10

    def __init__(self, win):
        super().__init__(win, Qt.Tool | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setObjectName("tourbubble")
        self.now, self.tail = None, None  # content now shown, tail (direction, tip position)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(self.TAIL + 16, self.TAIL + 12, self.TAIL + 16, self.TAIL + 13)
        self.lay.setSpacing(8)
        self.box = None

    def say(self, head, text, *buttons, small=None, foot=""):
        """buttons is (text, function, whether main button), small is (text, function) placed small beside the title, foot is small text at the very bottom."""
        now = head, text, tuple(b[0] for b in buttons), small and small[0], foot
        if now == self.now:
            return
        self.now, old = now, self.box
        self.box = QWidget(self)
        v = QVBoxLayout(self.box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        again = [button(*small, "link")] if small else []
        v.addLayout(row(label(head, "sub"), None, *again))
        f = QFont(self.font())
        f.setPixelSize(14)
        t = label("<p style='line-height: 140%; margin: 0'>" + escape(by_pause(text, self.WIDE - 2 * self.TAIL - 34, f), False).replace("\n", "<br>") + "</p>")
        t.setStyleSheet("font-size: 14px;")
        t.setAccessibleName(text)
        v.addWidget(t)
        if foot:
            f.setPixelSize(12)
            v.addWidget(label(by_pause(foot, self.WIDE - 2 * self.TAIL - 34, f), "sub"))
        if buttons:
            v.addSpacing(4)
            v.addLayout(row(None, *(button(s, fn, "main" if big else "") for s, fn, big in buttons)))
        for b in self.box.findChildren(QPushButton):
            b.setFocusPolicy(Qt.NoFocus)
        self.lay.addWidget(self.box)
        self.box.show()
        if old:
            old.hide()
            old.deleteLater()
        self.lay.activate()
        self.setFixedSize(self.WIDE, self.sizeHint().height())

    def put(self, spot, room, keep, over=QRect()):
        """Place beside spot (what is pointed at). room is the rectangle to stay within, keep the rectangles not to cover, over the dialogs to cover as little as
        possible. All in global coordinates."""
        w, h, gap = self.width(), self.height(), 4
        inside = lambda x, y: QPoint(max(room.left(), min(int(x), room.right() - w)), max(room.top(), min(int(y), room.bottom() - h)))
        if not spot:  # if already shown, leave it in place and move it only by as much as longer text pushed it out
            at, side = inside(self.x(), self.y()) if self.isVisible() else inside(keep[0].right() + 28, room.top() + 70), None
        else:
            near = keep[-1] if len(keep) > 1 else spot  # for a menu item, avoid the whole menu
            c = spot.center()
            ways = {"right": (near.right() + gap, c.y() - h // 2), "left": (near.left() - gap - w, c.y() - h // 2), "below": (c.x() - w // 2, near.bottom() + gap), "above": (c.x() - w // 2, near.top() - gap - h)}
            spots = [(k, inside(*v)) for k, v in ways.items()]
            if spot.bottom() < keep[0].top() + 8:  # placing it beside the menu or the left toolbar button covers the list. Raise it above the list or move it right of the list
                spots += [("right", inside(near.right() + gap, keep[0].top() + self.TAIL + 2 - h)), (None, inside(keep[0].right() + gap, near.bottom() + gap))]
            spots += [(None, inside(x, y)) for x in (room.left(), room.right()) for y in (room.bottom(), room.top())]
            own = QRect(self.TAIL, self.TAIL, w - 2 * self.TAIL, h - 2 * self.TAIL - 2)  # overlapping the bottom 2 pixels does not hide any text

            def cost(s):
                hid = [r & own.translated(s[1]) for r in (spot, *keep)]
                return sum(r.width() * r.height() * (6 if i < 2 else 1) for i, r in enumerate(hid) if not r.isEmpty())

            def rank(s):
                r = over & own.translated(s[1])
                return cost(s), s[0] is None, r.width() * r.height()
            side, at = min(spots, key=rank)
            if cost((side, at)) and cost((side, at)) > .3 * spot.width() * spot.height():
                side = None
        tail = None
        if side:
            c = spot.center() - at
            y, x = max(30, min(c.y(), h - 30)), max(34, min(c.x(), w - 34))
            tail = {"right": ("right", 0, y), "left": ("left", w, y), "below": ("below", x, 0), "above": ("above", x, h)}[side]
        self.point(tail)
        if self.pos() != at:
            self.move(at)
        if not self.isVisible():
            self.show()

    def point(self, tail):
        if tail != self.tail:
            self.tail = tail
            self.update()

    def paintEvent(self, _):
        p, k = QPainter(self), self.TAIL
        p.setRenderHint(QPainter.Antialiasing)
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(self.rect()).adjusted(k, k, -k, -k), 8, 8)
        if self.tail:
            side, x, y = self.tail
            dx, dy = {"right": (k + 1, 0), "left": (-k - 1, 0), "below": (0, k + 1), "above": (0, -k - 1)}[side]
            a, b = (QPointF(x + dx, y - 9), QPointF(x + dx, y + 9)) if dx else (QPointF(x - 9, y + dy), QPointF(x + 9, y + dy))
            tip = QPainterPath()
            tip.addPolygon(QPolygonF([QPointF(x, y), a, b, QPointF(x, y)]))
            shape = shape.united(tip)
        p.setPen(QPen(QColor(theme.POP_LINE), 1))
        p.setBrush(QColor(theme.POP))
        p.drawPath(shape)


class Row(QPushButton):
    """One lesson in the list. Finished lessons say 'Done' on the right."""

    def __init__(self, title, fn):
        super().__init__(objectName="kind")
        self.title, self.done = title, False
        self.setCheckable(True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(30)
        self.setAccessibleName(title)
        self.clicked.connect(lambda *_: fn())

    def mark(self, now, done):
        self.done = done
        self.setChecked(now)
        self.setAccessibleName(self.title + (" 완료" if done else ""))
        self.update()

    def paintEvent(self, e):
        super().paintEvent(e)
        p, r, on = QPainter(self), self.rect().adjusted(10, 0, -10, 0), self.isChecked()
        m, w = QFontMetrics(self.font()), 0
        if self.done:
            w = m.horizontalAdvance("완료") + 8
            p.setPen(QColor(theme.ACCENT if on else theme.SUB))
            p.drawText(r, Qt.AlignVCenter | Qt.AlignRight, "완료")
        f = QFont(self.font())
        f.setWeight(f.Weight.DemiBold if on else f.Weight.Normal)
        p.setFont(f)
        p.setPen(QColor(theme.ACCENT if on else theme.INK))
        p.drawText(r, Qt.AlignVCenter | Qt.AlignLeft, QFontMetrics(f).elidedText(self.title, Qt.ElideRight, r.width() - w))


class Contents(QFrame):
    """Left list. Shows lessons by group, and clicking goes straight to that lesson."""

    def __init__(self, tour):
        super().__init__(objectName="rail")
        self.setFixedWidth(222)
        self.rows, self.count = {}, label("", "sub")
        self.all, self.stop = button("남은 기능 이어서 보기", tour.play_all, "main"), button("그만하기", tour.leave)
        for b in (self.all, self.stop):
            b.setFocusPolicy(Qt.NoFocus)
        top = QVBoxLayout()
        top.setContentsMargins(14, 14, 14, 10)
        top.setSpacing(8)
        top.addLayout(row(label("튜토리얼", "h2"), None, self.count))
        top.addWidget(self.all)
        top.addWidget(self.stop)
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(8, 0, 6, 12)
        v.setSpacing(1)
        group = None
        for x in tour.lessons:
            if x.group != group:
                group = x.group
                t = label(group, "group")
                t.setContentsMargins(10, 10, 0, 4)
                v.addWidget(t)
            self.rows[x.key] = Row(x.title, lambda x=x: tour.play(x))
            v.addWidget(self.rows[x.key])
        v.addStretch(1)
        self.scroll = QScrollArea(widgetResizable=True, focusPolicy=Qt.NoFocus)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setWidget(box)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addLayout(top)
        lay.addWidget(self.scroll, 1)

    def mark(self, now, done):
        """now is the name of the lesson in progress, done the names of finished lessons."""
        for k, r in self.rows.items():
            r.mark(k == now, k in done)
        self.count.setText(f"{sum(k in done for k in self.rows)} / {len(self.rows)} 완료")
        if now:
            self.scroll.ensureWidgetVisible(self.rows[now], 0, 60)


class Stage(Show):
    """Full screen opened in the tutorial. Fills only the area right of the left list so the list stays visible."""

    def __init__(self, data, rows, at, store, parent=None):
        super().__init__(data, rows, at, store, parent)
        self.owner = parent

    def begin(self):
        self.setGeometry(self.owner.tour.room())
        self.show()
        self.activateWindow()
        self.setFocus()
        self.bar.show()

    def _rest(self):
        """Keep showing the bottom buttons so the button to point at does not disappear."""


class TourWindow(program.MainWindow):
    """Program window with the lesson list on the left. It does not ask to save, and menus that change this PC's settings are not run."""

    def __init__(self, tour):
        self.tour, self.deep, self.over = tour, 0, False  # deep is the number of tasks not finished yet, over is whether it may close
        super().__init__()
        theme.fit(self, 1480, 900)
        self.setAcceptDrops(False)
        self.view.setAcceptDrops(False)
        body = self.centralWidget().layout()
        body.removeWidget(self.stack)
        body.addLayout(row(tour.list, self.stack, gap=0, stretch=1), 1)

    def _safe(self, fn, *a):
        self.deep += 1
        try:
            super()._safe(fn, *a)
        finally:
            self.deep -= 1

    def _context(self, *a):
        self.deep += 1
        try:
            super()._context(*a)
        finally:
            self.deep -= 1

    many = False

    def _top(self):
        super()._top()
        self.strip.plain = "요랑이 PDF 튜토리얼"
        self.strip.place()

    def need_ok(self, *a, **k):
        self._safe(lambda: None)  # put the text being written into the document and carry on
        return True

    def tell(self, *a, **k):
        if self.tour.lesson and self.tour.lesson.notes:
            super().tell(*a, **k)

    def _fit_toast(self):
        """Place toasts at the center of the area right of the list so they do not cover the left list."""
        super()._fit_toast()
        t, left = self.toast, self.tour.list.width()
        room = self.width() - left
        if t.width() > room - 48:
            self.toast_text.setWordWrap(True)
            t.resize(room - 48, t.layout().totalHeightForWidth(room - 48))
        t.move(left + (room - t.width()) // 2, self.height() - t.height() - 28)

    def _changed(self):
        super()._changed()
        self.setWindowTitle(self.windowTitle() + " 튜토리얼")

    def closeEvent(self, e):
        if not self.over:  # close after cleaning up open windows and ongoing work
            e.ignore()
            return QTimer.singleShot(0, self.tour.leave)  # closing again while already closing does nothing
        self.keep_timer.stop()
        self.keeper.clear()
        if self.seat:
            self.seat.unlock()
        e.accept()

    def shortcut(self, where="Desktop"):
        self.say("튜토리얼에서는 바로 가기를 만들지 않습니다.")

    def open_with(self):
        self.acts["openwith"].setChecked(True)
        self.say("튜토리얼에서는 연결 프로그램 설정을 변경하지 않습니다.")

    def set_default(self):
        self.say("튜토리얼에서는 기본 프로그램을 변경하지 않습니다.")


def _plain(v):
    return isinstance(v, (int, float, str, bytes, type(None))) or isinstance(v, (list, tuple, set)) and all(map(_plain, v)) or isinstance(v, dict) and all(_plain(x) for kv in v.items() for x in kv)


def _values(o):
    """Those values in an object that can be restored as they are, such as numbers, text and lists."""
    return {k: copy.deepcopy(v) for k, v in vars(o).items() if k not in KEEP and _plain(v)}


def _names(v):
    """Names of finished lessons written in tour.json. If the file is broken and holds other values, they are dropped."""
    return [k for k in v if isinstance(k, str)] if isinstance(v, list) else []


class Tour(QObject):
    """One tutorial. It is passed to lessons as t, and what lessons can use is under 'What lessons use' below."""
    WAIT = 1  # if the spot to point at is not on screen for this long (seconds), go back to the previous step

    def __init__(self):
        super().__init__()
        widgets.QUIET = 0
        self.home, self.own, self.swapped = library.DATA, Path(tempfile.mkdtemp(prefix="yorang_tour_")), []
        try:
            self._make()
        except BaseException:  # if the window fails to open, main cannot call stop
            self.stop()
            raise

    def _make(self):
        self.folder = self.own / "예제 파일"  # folder holding the sample files and files saved in the tutorial
        with suppress(OSError):
            shutil.copy(self.home / "fonts.json", self.own)  # rebuilding the font list takes a few seconds
        self.memory = library.Settings(self.home / "tour.json")
        self.done = set(_names(self.memory.get("done")))  # names of finished lessons
        library.DATA = self.own
        self._shut_outside()
        self.lessons = lessons.ALL
        self.lesson, self.steps, self.i, self.ended, self.all = None, [], 0, False, False
        self.next, self.due = None, 0        # what to do after cleanup, and when to start the next lesson under continue watching
        self.down, self.start, self.far, self.twice = "", QPoint(), 0, False  # where the mouse was pressed (mine, hot, free), that position, distance moved since, whether double-click
        self.hit, self.since, self.lost, self.seen_at = False, 0, 0, 0
        self.typed_at, self.preedit = 0, ""  # time of last typing, the Hangul being composed
        self.tried, self.hint = 0, ""        # time the mouse was released after a drag or click, text to show instead of the task
        self.placed = None, QRect(), 0       # (window, position, time it was put there) to see whether the user is moving it, before moving back an off-screen window
        self.hot, self.free, self.opened, self.shades = None, None, [], {}
        self.was, self.begun = SimpleNamespace(), {}  # state when the current step started, and per step number the (document, number of undo records) at its start
        self.where = {}  # for each pointing target (at) in a dialog, that dialog's type. So that after it closes, a same-named button in the window behind is not pointed at
        self.list = Contents(self)
        self.win = TourWindow(self)
        self.first = [(o, _values(o)) for o in (self.win, self.win.view)]
        self.bubble = Bubble(self.win)
        QApplication.instance().installEventFilter(self)
        self.timer = QTimer(self, interval=30, timeout=self._tick)
        self.timer.start()

    # ---------- What lessons use ----------
    @property
    def view(self):
        return self.win.view

    @property
    def doc(self):
        return self.win.doc

    @property
    def step(self):
        return self.steps[self.i] if self.lesson and not self.ended and self.i < len(self.steps) else None

    def open(self, name=tourdoc.MAIN, page=0):
        """Open a sample file. page is the page to show first."""
        self.win.open_path(str(self.folder / name))
        if page:
            self.view.go(page)
            self.win._only(page)

    def close_doc(self):
        """Close the document and show the start screen."""
        self.win.close_doc()

    def add(self, *items):
        """Put text or images into the document beforehand."""
        self.view.add(list(items), select=False)

    def items(self, kind=object):
        """Those of type kind among what was inserted into the document."""
        return [m for m in self.doc.items if isinstance(m, kind)] if self.doc else []

    def give_people(self):
        """Register sample companies and people in 'Auto-fill info'."""
        self.win.vault.set("orgs", [{"회사명": "가나다 주식회사", "대표자": "홍길동", "주소": "서울시 중구 세종대로 1", "전화": "02-000-0000"}])
        self.win.vault.set("people", [{"성명": "홍길동", "생년월일": "1990년 1월 2일", "연락처": "010-0000-0000", "주소": "서울시 중구 세종대로 1"}])

    def saved(self):
        """Files saved in the tutorial."""
        return sorted(p for p in self.folder.iterdir() if p.name not in tourdoc.FILES)

    def boxes(self):
        """Open dialogs and full screens. Later ones are windows nearer the front. Closed windows are released in _tick, not here."""
        return [b for b in self.opened if isValid(b) and b.isVisible()]

    def front(self):
        """The frontmost open window."""
        return self.boxes()[-1] if self.boxes() else self.win

    def menus(self):
        """Open menus."""
        return [w for w in QApplication.topLevelWidgets() if isinstance(w, QMenu) and w.isVisible()]

    def look(self, kind=QWidget, ok=lambda w: True, root=None):
        """Visible widgets in the frontmost open window (inside root if given)."""
        return next((w for w in (root or self.front()).findChildren(kind) if w.isVisible() and not self.list.isAncestorOf(w) and w is not self.list and ok(w)), None)

    def answer(self, kind, start=""):
        """Answers instead of the Windows file dialog. Answers as written in the lesson's answers, otherwise picks the sample file or sample folder.
        open is one file (names to answer in turn when opened several times), files the files to select together, save the name to save as, folder the folder
        name."""
        a = self.answers.get(kind)
        if kind == "open":
            return str(self.folder / ((a.pop(0) if len(a) > 1 else a[0]) if a else tourdoc.STAMP if "이미지" in start else tourdoc.MAIN))
        if kind == "files":
            return [str(self.folder / n) for n in a or [tourdoc.MORE]]
        if kind == "folder":
            (self.folder / (a or "저장한 파일")).mkdir(exist_ok=True)
            return str(self.folder / (a or "저장한 파일"))
        return str(self.folder / (a or Path(start).name))

    # ---------- Progress ----------
    def begin(self):
        """Show the first notice."""
        self.next = self._intro
        self.win.show()
        self.win.activateWindow()

    def play(self, lesson, all_=False):
        """Start this lesson from the beginning at any time."""
        self.all, self.due = all_, 0
        self.next = lambda: self._begin(lesson)
        self._tick()

    def play_all(self):
        """Continue in order from the first unfinished lesson. If all are finished, start over."""
        self.play(next((x for x in self.lessons if x.key not in self.done), self.lessons[0]), True)

    def again(self):
        self.play(self.lesson, self.all)

    def after(self):
        """The lesson after the current one."""
        i = self.lessons.index(self.lesson) + 1
        return self.lessons[i] if i < len(self.lessons) else None

    def leave(self):
        """Clean up open windows and end the tutorial."""
        self.next = self._quit
        self._tick()

    def _quit(self):
        self.win.over = True
        self.timer.stop()
        QApplication.instance().removeEventFilter(self)
        self.bubble.hide()
        self.win.close()

    def stop(self):
        """Restore what was changed and delete the temporary folder. Called after the window is closed."""
        while self.swapped:
            setattr(*self.swapped.pop())
        library.DATA = self.home
        widgets.QUIET = .4
        shutil.rmtree(self.own, ignore_errors=True)

    def _intro(self):
        self._reset()
        self.lesson = None
        self.open()
        self.win.toast.hide()
        self.list.mark(None, self.done)

    def _begin(self, lesson):
        self.lesson, self.ended, self.steps, self.where, self.begun = lesson, False, [], {}, {}
        self.answers = {k: list(v) if isinstance(v, (list, tuple)) else v for k, v in lesson.answers.items()}
        self._reset(lesson.side)
        lesson.setup(self) if lesson.setup else self.open()
        self.win.toast.hide()
        self.steps = [s for x in lesson.steps for s in (x.steps(self) if hasattr(x, "steps") else [x])]
        self.list.mark(lesson.key, self.done)
        self._enter(0)

    def _reset(self, side=False):
        """Reset settings, registered info, sample files and the screen to their initial state."""
        w, v = self.win, self.win.view
        mode = w.store.get("mode", "system")
        v.load(None)
        w.keeper.clear()
        w.close_find()
        for f in self.own.iterdir():
            if f.name != "fonts.json" and f.suffix not in (".lock", ".log"):
                with suppress(OSError):  # files another program holds open for a moment are deleted next time
                    shutil.rmtree(f, ignore_errors=True) if f.is_dir() else f.unlink(missing_ok=True)
        library.removed.clear()
        tourdoc.put(self.folder)
        shape, here = {"side": side or w.width() >= WIDE, "panel": True, "two": False, "cover": False, "single": False}, str(self.folder)
        (self.own / "settings.json").write_text(json.dumps({"layout": {"wide": shape, "tall": shape}, "recent": [str(self.folder / n) for n in (tourdoc.MAIN, tourdoc.MORE)],
                                                            "open_dir": here, "image_dir": here, "form_dir": here}, ensure_ascii=False), "utf-8")
        (self.own / "people.json").write_text(json.dumps({"keep": False}), "utf-8")
        for o, first in self.first:
            for k in _values(o).keys() - first.keys():
                delattr(o, k)
            vars(o).update(copy.deepcopy(first))
        w.shape_now = w._shape()
        for e in (w.fq, w.fr):
            e.clear()
        w._recheck()
        w.side.setVisible(w.laid("side"))
        w._place_panel(False)
        w.toast.hide()
        w.note.hide()
        if mode != "system":
            theme.apply(QApplication.instance(), "system")

    def _enter(self, i, hint=""):
        self.i, self.hit, self.lost, self.tried, self.seen_at, self.since, self.hint = i, False, 0, 0, 0, time.monotonic(), hint
        d, v = self.doc, self.view
        self.was = SimpleNamespace(zoom=v.zoom, page=v.current(), y=v.verticalScrollBar().value(), items=len(d.items) if d else 0, data=d and d.data, undo=len(d.undo) if d else 0,
                                   made=copy.deepcopy(d.items) if d else [], chosen=[i for i, m in enumerate(d.items) if any(m is x for x in v.selected())] if d else [])
        self.begun[i] = d, self.was.undo
        if self.step.do == "type" and (got := self._target(self.step.at)):
            self._focus(got[0])

    @staticmethod
    def _focus(w):
        """Put the cursor in w, so that typing right away replaces the old text."""
        w.setFocus()
        if isinstance(w, (QLineEdit, QAbstractSpinBox)):
            w.selectAll()

    @staticmethod
    def _held(w):
        """Whether w has the cursor. While another program is in use, the field last used in the window stays the same."""
        return w.window().focusWidget() is w

    def passed(self):
        """Whether the current step is done."""
        s = self.step
        return self._did(s) if s.done or s.typed and not s.keys else self.hit

    def _did(self, s):
        """Whether the result of step s is on screen now. For one-off steps the result cannot be known, so it is False."""
        try:
            return bool(s.done(self)) if s.done else s.do == "type" and not s.keys and self._typed(s)
        except GONE:
            return False

    def _typed(self, s):
        """Whether the text to type in s has been typed exactly."""
        got = self._target(s.at)
        return bool(got) and self._written(got[0]) == s.typed

    def _written(self, w):
        """Text written in w. The Hangul being composed is counted too, inserted at the cursor."""
        if isinstance(w, QAbstractSpinBox):
            return w.cleanText()
        s, at = (w.toPlainText(), w.textCursor().position()) if hasattr(w, "toPlainText") else (w.text(), w.cursorPosition())
        return s[:at] + self.preedit + s[at:]

    def _wrong(self):
        """Whether typing has paused and typing further cannot produce the requested text."""
        s = self.step
        if s.do != "type" or not self.since < self.typed_at < time.monotonic() - 1:
            return False
        got = self._target(s.at)
        return bool(got) and not s.typed.startswith(self._written(got[0]))

    def _forward(self):
        if self.step.do == "type":  # move on only after the character being composed is put into the field
            finish_word()
        self.preedit = ""
        if self.i + 1 < len(self.steps):
            return self._enter(self.i + 1)
        self.ended = True
        self.done.add(self.lesson.key)
        with suppress(OSError, ValueError):  # if the account cannot write to the data folder, remember only for this session
            self.memory.change("done", lambda ks: list(dict.fromkeys([*_names(ks), self.lesson.key])))
        self.list.mark(self.lesson.key, self.done)
        self.due = time.monotonic() + 2.2 + len(self.lesson.end) * .035 if self.all and self.after() else 0

    def _back(self, hint=""):
        """If a menu or window closed so there is nothing to point at, or what an earlier step prepared has changed, go to an earlier step that can be redone. The
        document is also restored to how it was when that step started, so nothing half-done remains.
        hint is the text to show there."""
        for i in range(self.i - 1, -1, -1):
            if self._target(self.steps[i].at) and not self._did(self.steps[i]):
                if self.begun[i][0] is self.doc:
                    self._rewind(self.begun[i][1])
                return self._enter(i, hint)
        self.again()

    def _rewind(self, n):
        """Close the editor and revert the document to when there were n undo records."""
        self.view.close_editor(False)
        if self.doc and len(self.doc.undo) > n:
            while len(self.doc.undo) > n:
                self.win.undo()
            self.doc.redo.clear()

    def _redo(self):
        """If the drag result falls short, revert to the start of this step and have it redone. Leaving the short result would make the next drag select and move it.
        After a slow double-click, only explain how."""
        d, v, w, s, self.tried = self.doc, self.view, self.was, self.step, 0
        if s.do == "double":
            self.hint = f"더 빠르게 두 번 클릭하세요.\n{s.text}"
            return
        self.hint = s.retry if s.retry and (self.far > 12 or len(d.undo) > w.undo or "드래그" not in s.text) else f"마우스 왼쪽 버튼을 누른 채 드래그하세요.\n{s.text}"
        self._rewind(w.undo)
        if v.mode == "crop":
            v.set_edges([0] * 4)
        v.drop_selection()
        v.show_items([d.items[i] for i in w.chosen])
        if v.current() != w.page:
            v.go(w.page)
        self.win._only(w.page)
        self.win._changed()

    def _let_go(self):
        """The mouse was released. For a drag or double-click step, note when to check the result."""
        if self.down == "hot" and self.step and (self.step.do == "drag" or self.step.do == "double" and not self.twice):
            self.tried = time.monotonic()
        self.down = ""

    def _settled(self):
        """Close open menus and windows before moving to another lesson. True once even the tasks that opened the windows have all finished."""
        if p := QApplication.activePopupWidget():
            p.close()
            return False
        if QApplication.mouseButtons():
            QDrag.cancel()
        if b := self.boxes():
            b = b[-1]
            if b.objectName() != "job":  # wait until the running task finishes
                QDialog.done(b, 0) if isinstance(b, QDialog) else b.close()
            return False
        return not self.win.deep

    def _tick(self):
        now, held, self.opened = time.monotonic(), bool(QApplication.mouseButtons()), self.boxes()
        if self.down and not held:  # if released over another program, or a page was dragged, no release signal arrives
            self._let_go()
        if self.next:
            if self._settled():
                go, self.next = self.next, None
                go()
        elif self.due and now > self.due:
            self.play(self.after(), True)
        elif self.step and not held and self.passed():
            self._forward()
        elif self.step and not held and self.tried and now - self.tried > (.2 if self.step.do == "drag" else .7) and not self.win.deep:  # some changes apply a little after release, and there may be one more click
            self._redo()
        if not self.win.over:
            self._draw()

    # ---------- Screen ----------
    def room(self):
        """Global rectangle right of the list and below the menu."""
        p = self.win.stack.mapToGlobal(QPoint(0, 0))
        return QRect(QPoint(p.x(), self.win.centralWidget().mapToGlobal(QPoint(0, 0)).y()), self.win.mapToGlobal(self.win.rect().bottomRight()))

    def _kind(self, w):
        """Type of the dialog containing w. None if it is in the main window."""
        top = w.window()
        return (type(top), top.windowTitle()) if top in self.opened else None

    def _target(self, at):
        """(widget, rectangle within it, widgets to light up together) pointed at by at. None if not on screen."""
        try:
            got = at(self)
        except GONE:
            return None
        w, r, lit = (*got, None)[:3] if isinstance(got, tuple) else (got, None, None)
        if w is None or not isValid(w) or not w.isVisible() or self.where.get(at, self._kind(w)) != self._kind(w):
            return None
        return w, w.rect() if r is None else r, lit

    def _spot(self, at, path=()):
        """(window, rectangle in the window, rectangle to light) where the spot pointed at by at is actually visible. If hidden by scrolling or off screen, moves it
        into view.
        path is the path to drag. It is also moved if the path falls outside."""
        got = self._target(at)
        if not got:
            return None
        w, whole, lit = got
        top, see, p = w.window(), w.rect(), w
        while p is not top:
            see = see.translated(p.pos()) & p.parentWidget().rect()
            p = p.parentWidget()
        at, size, now = w.mapTo(top, QPoint(0, 0)), lambda x: max(0, x.width()) * max(0, x.height()), time.monotonic()
        r, way = whole.translated(at) & see, QPolygonF([QPointF(w.mapFromGlobal(q)) for q in path]).boundingRect().toAlignedRect()
        if (size(r) < .7 * size(whole) or path and not see.contains(way.translated(at))) and not QApplication.mouseButtons() and now - self.seen_at > .4:
            self.seen_at = now
            self._reveal(w, way if path else whole)
        areas = [s.availableGeometry() for s in QApplication.screens()]
        shown = max((r & QRect(top.mapFromGlobal(a.topLeft()), a.size()) for a in areas), key=size)
        if size(shown) < .7 * size(r) and isinstance(top, (QDialog, program.MainWindow)):
            if self.placed[:2] != (top, top.geometry()):  # may be in the middle of being moved by its title bar
                self.placed = top, top.geometry(), now
            elif now - self.placed[2] > .6:
                theme.fit(top, top.width(), top.height())
                theme.inside(top)
        r = shown
        if r.isEmpty():
            return None
        toast = self.win.toast
        if w is toast or toast.isAncestorOf(w):
            self.win.toast_timer.start()  # keep the toast being pointed at from disappearing by itself
        elif top is self.win and toast.isVisible() and toast.geometry().intersects(r):  # the toast covered the spot to point at
            toast.hide()
        hole = r | QRect(lit.mapTo(top, QPoint(0, 0)), lit.size()) if lit else r
        return top, r, hole.adjusted(-PAD, -PAD, PAD, PAD) & top.rect()

    def _reveal(self, w, r):
        """Scroll so that rectangle r inside w is visible."""
        if w is self.view.viewport():
            return self.view.ensureVisible(self.view.mapToScene(r).boundingRect(), 30, 50)
        p = w.parentWidget()
        if p is self.win.thumbs:  # the rectangle may span two pages
            bar, low = p.verticalScrollBar(), r.bottom() + 8 - w.height()
            bar.setValue(bar.value() + (r.top() - 8 if r.top() < 8 else max(0, low)))
        elif isinstance(p, QAbstractItemView):
            p.scrollTo(p.indexAt(r.center()))
        while p:
            if isinstance(p, QScrollArea) and p.widget() and p.widget().isAncestorOf(w):
                c = w.mapTo(p.widget(), r.center())
                p.ensureVisible(c.x(), c.y(), r.width() // 2 + 14, r.height() // 2 + 14)
            p = p.parentWidget()

    def _draw(self):
        """Match the window to darken, the spot to light and the speech bubble to the current state."""
        boxes, menus, popup, s, held = [*self.boxes()], self.menus(), QApplication.activePopupWidget(), self.step, bool(QApplication.mouseButtons())
        busy = bool(self.next) or any(b.objectName() == "job" for b in boxes)
        at = s.at if s else self.lesson and (self.lesson.show or self.steps[-1].at) if self.ended else None
        got = self._spot(at, self._path(s)) if at and not busy else None
        if got:
            got[0].setProperty("met", True)
            if kind := self._kind(got[0]):
                self.where.setdefault(at, kind)
        self.lost, self.free = 0 if got or busy or not s else self.lost or time.monotonic(), None
        if s and not busy and not held:  # if a window other than the one pointed at is in front, have it closed first
            top, front = got and got[0], boxes[-1] if boxes else None
            odd = lambda w: got or not w.property("met") and time.monotonic() - self.lost > self.WAIT / 2  # if it is a window used in an earlier step, go back to that step instead of closing it. In a just-opened window the target may appear a little later
            if popup and popup is not top and top not in menus:
                if front and front is not top:  # a list opened from that window
                    self.free = popup if odd(popup) else None
                elif odd(popup):
                    popup.close()
            elif front and top is not front and not (popup and popup is top) and odd(front):
                self.free, got = front, None
        self.hot = got and s and s.do not in ("read", "press") and (got[0], QRect(got[0].mapToGlobal(got[1].topLeft()), got[1].size())) or None
        if self.lost and time.monotonic() - self.lost > self.WAIT and not self.free:
            return self._back()
        hand, trail = self._hand(s, got) if got and s and s.do == "drag" and not self.down else (None, ())
        mine = QRect(self.list.mapTo(self.win, QPoint(0, 0)), self.list.size())
        tops = [self.win, *boxes, *menus, *([popup] if popup and popup not in menus else [])]
        for t in [t for t in self.shades if t not in tops]:
            if isValid(self.shades[t]):
                self.shades[t].deleteLater()
            del self.shades[t]
        for t in tops:
            if t is self.free or t.objectName() == "job":
                if t in self.shades:
                    self.shades[t].hide()
                continue
            if t not in self.shades:
                self.shades[t] = Shade(t)
                self.bubble.raise_()
            on = got and got[0] is t
            self.shades[t].set(got[2] if on else None, mine if t is self.win else None, hand if on else None, trail if on else ())
        self._talk(s, got)

    def _path(self, s):
        """Global coordinates of the drag path. Empty if this is not a drag step."""
        with suppress(*GONE):
            return s.path(self) if s and s.do == "drag" and not self.down else ()
        return ()

    def _hand(self, s, got):
        """Position of the hand showing the drag path, and the path taken. In window coordinates."""
        ps = [QPointF(got[0].mapFromGlobal(p)) for p in self._path(s)]
        if ps:
            far = [math.dist(a.toTuple(), b.toTuple()) for a, b in zip(ps, ps[1:])]
            last = max(.7, min(1.8, sum(far) / 260))
            now = time.monotonic() % (last + .9) - .25
            left, trail = max(0, min(1, now / last)) * sum(far), [ps[0].toPoint()]
            for a, b, d in zip(ps, ps[1:], far):
                k = min(1, left / d) if d else 1
                trail.append((a + (b - a) * k).toPoint())
                left -= d
                if left <= 0:
                    break
            return trail[-1], tuple(trail)
        return None, ()

    def _talk(self, s, got):
        """Write the task in the speech bubble and place it beside the spot pointed at."""
        b, x = self.bubble, self.lesson
        if self.next:
            pass  # while the previous lesson is being cleaned up, leave the current speech bubble
        elif not x:
            b.say("요랑이 PDF 튜토리얼", "왼쪽에서 원하는 기능을 선택하거나 '남은 기능 이어서 보기'를 클릭하세요.", ("남은 기능 이어서 보기", self.play_all, True),
                  foot="사용 중인 문서와 설정은 변경되지 않습니다.")
        elif self.ended:
            to = self.after()
            more = [] if self.all and to else [("다시 보기", self.again, False), ("다음 기능", lambda: self.play(self.after()), True) if to else ("튜토리얼 종료", self.leave, True)]
            b.say(f"{x.title} 완료", x.end, *more, foot=f"다음: {to.title}" if to else "마지막 기능입니다.")
        elif self.free and self.free.isWindow() and isinstance(self.free, QDialog):
            b.say(x.title, "창에 표시된 내용을 확인한 뒤 닫으세요.")
        elif s and any(d.objectName() == "job" for d in self.boxes()):
            b.say(x.title, "처리 중입니다.")
        elif s:
            b.say(f"{x.title}  {self.i + 1} / {len(self.steps)}", self.hint or s.text, *([("계속", self._read, True)] if s.do == "read" else []), small=("처음부터", self.again),
                  foot="입력한 내용이 다릅니다. 띄어쓰기까지 똑같이 입력하세요." if self._wrong() else "")
        if not x and not self.next:  # the first notice points at the button in the list
            return b.put(QRect(self.list.all.mapToGlobal(QPoint(0, 0)), self.list.all.size()), self._screen(self.win.geometry()), [self._listed()] * 2)
        spot = got and QRect(got[0].mapToGlobal(got[2].topLeft()), got[2].size())
        if spot is None and x and not self.free:  # wait until the next spot to point at appears
            return b.put(None, self._screen(self.win.geometry()), [self._listed()])
        top = self.free or got and got[0] or self.win
        whole = self.win.geometry() if top is self.win or isinstance(top, QMenu) else self.win.geometry() | top.geometry()
        b.put(spot or self.free and self.free.geometry(), self._screen(whole), [self._listed(), *([top.geometry()] if top is not self.win and not isinstance(top, (QDialog, Show)) else [])],
              top.geometry() if isinstance(top, QDialog) else QRect())

    def _screen(self, r):
        """Rectangle without the part that is off screen."""
        s = r & self.win.screen().availableGeometry()
        return s if s.width() > 500 and s.height() > 300 else r

    def _listed(self):
        return QRect(self.list.mapToGlobal(QPoint(0, 0)), self.list.size())

    def _read(self):
        self.hit = True

    # ---------- Blocking input ----------
    def eventFilter(self, o, e):
        k = e.type()
        if k not in WATCH:
            return False
        if k == E.Show:
            if isinstance(o, (QDialog, Show)) and o.isWindow():
                self._seat(o)
            return False
        if k == E.WindowActivate:
            if isinstance(o, QWidget) and o.isWindow():
                QTimer.singleShot(0, self._activated)
            return False
        if k == E.InputMethod:
            return self._compose(o, e)
        if k == E.Shortcut:
            return not self._allowed(e.key().toString())
        if k in (E.ShortcutOverride, E.KeyRelease):  # even tapping the Alt key alone lets the menu bar take the cursor, and the text being written is treated as finished
            return isinstance(o, QWindow) and e.key() == Qt.Key_Alt
        if k == E.ContextMenu:
            return not (self.free or self.step and self.step.do == "right" and self.hot and self.hot[1].contains(e.globalPos()))
        if not isinstance(o, QWindow):
            return False
        if k == E.DragEnter:
            if e.mimeData().hasUrls():  # the user's files are not opened in the tutorial
                e.ignore()
                return True
            return False
        return self._key(e) if k == E.KeyPress else self._mouse(o, e, k)

    def _activated(self):
        """Another window was activated. Releasing a closed window while Qt is switching the active window deletes it right then and crashes the program, so call
        after the switch is done."""
        w = QApplication.activeWindow()
        if w is self.bubble or w is self.win and self.boxes() and not self.next:  # keep the front window receiving the keyboard even if the bubble or a window behind is clicked
            self.front().activateWindow()
        elif w:
            self.bubble.raise_()  # the clicked window comes up above the speech bubble

    def _mouse(self, o, e, k):
        """Return True to discard unless it is an allowed spot."""
        at, popup = e.globalPosition().toPoint(), QApplication.activePopupWidget()
        over = lambda w: not any(m.geometry().contains(at) for m in (popup, *self.menus())) if popup else w.windowHandle() == o  # while a menu is open, clicks on other windows also go to the menu
        mine = self.bubble.geometry().contains(at) and over(self.bubble) or self._listed().contains(at) and over(self.win)
        if mine and k == E.Wheel or self.free and self.free.geometry().contains(at):
            self.down = "free" if k in (PRESS, DOUBLE) else self.down if k != RELEASE else ""
            return False
        if not popup and self._scrolls(o, at, e, k):
            self.down = self.down if k == E.Wheel else "free"
            return False
        if k in (PRESS, DOUBLE):
            self.start, self.far, self.twice = at, 0, k == DOUBLE
            if mine:
                if popup:
                    self._poke(at)
                    self.down = ""
                    return True
                self.down = "mine"
                return False
            self._catch_up()
            self.down = "hot" if self._reach(at, e, k) else ""
            if not self.down and popup is not None and popup is self.free:
                popup.close()
            if not self.down and self.step and self.step.do == "drag" and over(self.win):
                inside = self.hot and self.hot[1].contains(at)
                self.hint = f"{'마우스 왼쪽 버튼을 누른 채 드래그하세요' if inside else '밝게 표시된 부분에서 드래그를 시작하세요'}.\n{self.step.text}"
            return not self.down
        if k == MOVE:
            if self.down:
                self.far = max(self.far, (at - self.start).manhattanLength())
                return self.down == "hot" and not (self.step and self.step.do == "drag")  # keep objects or pages from being dragged even if the hand moves while clicking
            return not (mine and not popup or self.hot and self.hot[1].contains(at))  # if the open menu receives it, another menu covered by the speech bubble opens
        if k == RELEASE:
            was, s = self.down, self.step
            self._let_go()
            if was == "hot" and s and s.do != "drag":
                inside = bool(self.hot) and self.hot[1].contains(at)
                self.hit = self.hit or inside and (s.do != "double" or self.twice)
                if popup and not inside:  # the menu was held down, moved to another item and released
                    return True
            return not was
        return True

    def _scrolls(self, o, at, e, k):
        """Whether this scrolls a dialog's content. So that content that does not fit can be read, it is not blocked even outside the lit spot. It is blocked over
        things whose value changes with the wheel."""
        d = self.front()
        if not isinstance(d, QDialog) or d.windowHandle() != o or k not in (E.Wheel, PRESS, DOUBLE) or e.modifiers():
            return False
        w = d.childAt(d.mapFromGlobal(at))
        if k != E.Wheel:
            return isinstance(w, QScrollBar) and e.button() == Qt.LeftButton
        while w and not isinstance(w, (QAbstractScrollArea, QComboBox, QAbstractSpinBox, QTabBar, QAbstractSlider)):
            w = w.parentWidget()
        return isinstance(w, (QAbstractScrollArea, QScrollBar))

    def _catch_up(self):
        """With quick successive presses, the previous step may be done but not yet advanced. Judge after advancing, so this press is not applied to the previous
        step again."""
        if self.step and self.passed():
            self._forward()

    def _reach(self, at, e, k):
        """Whether this spot can be pressed in the current step."""
        s = self.step
        if not s or self.next or s.do in ("read", "press"):
            return False
        got = self._spot(s.at)
        if s.do == "type" and got and self._held(self._target(s.at)[0]):  # if the cursor is already there, keep a click from clearing the selection
            return False
        self.hot = got and (got[0], QRect(got[0].mapToGlobal(got[1].topLeft()), got[1].size()))
        if e.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier | Qt.AltModifier):  # it would select multiple pages or change the shape
            return False
        return bool(self.hot) and self.hot[1].contains(at) and e.button() == (Qt.RightButton if s.do == "right" else Qt.LeftButton) and (k == PRESS or s.do != "click")

    def _poke(self, at):
        """While an open menu holds the mouse, press the button clicked in the list or speech bubble on its behalf."""
        for root in (self.bubble, self.list):
            w = root.childAt(root.mapFromGlobal(at))
            while w and not isinstance(w, QPushButton):
                w = w.parentWidget()
            if w:
                return QTimer.singleShot(0, w.click)

    def _allowed(self, keys):
        """Whether this is the key to press in the current step. If what an earlier step prepared has changed so pressing is useless, go back to that step."""
        self._catch_up()
        s = self.step
        if self.next or not s or keys.replace("Num+", "").replace("Enter", "Return") not in s.keys or s.typed and not self._typed(s):
            return False
        if s.can and not s.can(self):
            self._back(s.retry)
            return False
        if self.preedit:  # keep the last character from being left out of text searched or saved with Enter
            finish_word()
        self.hit = True
        return True

    def _compose(self, o, e):
        """Receive composing Hangul. If this is not a typing step, do not receive it, and clear what was being composed."""
        s = self.step
        if self.free or s and s.do == "type" and (got := self._target(s.at)) and got[0] is o:
            self.typed_at, self.preedit = time.monotonic(), e.preeditString()
            return False
        if e.preeditString() or e.commitString():
            QTimer.singleShot(0, lambda: QGuiApplication.inputMethod().reset())
        return True

    def _key(self, e):
        if self.free or self._allowed(QKeySequence(e.keyCombination()).toString()):
            return False
        s = self.step
        got = self._target(s.at) if s and s.do == "type" and not self.next else None
        if not got:
            return True
        if not self._held(got[0]):  # make input go to the requested spot even if the cursor is elsewhere
            self._focus(got[0])
        self.typed_at = time.monotonic()
        if e.text() == " " and not self._written(got[0]):  # a spacebar press carried on from the previous field is invisible, so the mistake goes unnoticed
            return True
        ctrl = e.modifiers() & (Qt.ControlModifier | Qt.AltModifier)
        return not (e.key() in EDITING or (e.key() in (Qt.Key_A, Qt.Key_C, Qt.Key_X, Qt.Key_V, Qt.Key_Z) if ctrl else e.text().isprintable() and e.text() != "" or e.key() == Qt.Key_unknown))

    def _seat(self, d):
        """Place the dialog so it does not cover the list. Windows with scrolling content are narrowed to fit right of the list. Other windows are not blocked, so
        the list can be clicked while it is open."""
        self.opened = [b for b in self.opened if b is not d] + [d]
        if not isinstance(d, QDialog):
            return
        d.setAttribute(Qt.WA_ShowModal, False)
        room, see = self.room(), self._screen(self.win.screen().availableGeometry())
        w = min(d.width(), max(see.right() - room.left() - 8, 0 if d.findChild(Roll) else d.minimumSizeHint().width()))
        d.setMinimumWidth(min(d.minimumWidth(), w))
        d.resize(w, d.height())
        x = max(room.left() + 8, room.center().x() - w // 2)
        y = max(see.top() + 32, min(room.center().y() - d.height() // 2, see.bottom() - d.height() - 8))
        d.move(max(see.left(), min(x, see.right() - w - 8)), y)

    # ---------- Blocking what goes outside ----------
    def _shut_outside(self):
        """File dialogs are answered with sample files, and printing, web pages, Explorer and Windows settings are not run."""
        def swap(owner, name, new):
            self.swapped.append((owner, name, getattr(owner, name)))
            setattr(owner, name, new)
        self.answers = {}
        not_here = lambda *a, **k: self.win.say("튜토리얼에서는 다른 프로그램이나 웹 페이지를 열지 않습니다.")
        swap(QFileDialog, "getOpenFileName", staticmethod(lambda p=None, title="", start="", kinds="", *a, **k: (self.answer("open", kinds), kinds)))
        swap(QFileDialog, "getOpenFileNames", staticmethod(lambda p=None, title="", start="", kinds="", *a, **k: (self.answer("files"), kinds)))
        swap(QFileDialog, "getSaveFileName", staticmethod(lambda p=None, title="", start="", kinds="", *a, **k: (self.answer("save", start), kinds)))
        swap(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: self.answer("folder")))
        for owner, name in ((os, "startfile"), (program, "show_file"), (program, "open_tour")):
            swap(owner, name, not_here)
        swap(program, "new_window", lambda *a: self.win.say("튜토리얼에서는 새 창을 열지 않습니다."))
        swap(QDesktopServices, "openUrl", staticmethod(not_here))
        swap(printing, "send", lambda *a, **k: True)
        swap(program, "Show", Stage)
        swap(QPrinterInfo, "availablePrinterNames", staticmethod(lambda: ["예제 프린터"]))
        swap(QPrinterInfo, "defaultPrinterName", staticmethod(lambda: "예제 프린터"))
        for name in ("add", "remove", "choose_default"):
            swap(openwith, name, lambda *a, **k: None)


def main():
    app = program.start()
    t = Tour()
    t.begin()
    out = app.exec()
    t.stop()
    return out
