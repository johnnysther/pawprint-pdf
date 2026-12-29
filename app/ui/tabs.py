"""The window's top row. Shows open documents as tabs, and also handles dragging, minimizing, maximizing and closing the window.

The Windows title bar is removed and the program draws that area. So that dragging the window, resizing by the edges and screen snapping work as Windows always did,
it only tells Windows which part of the window the mouse is over."""
import ctypes
from ctypes import wintypes

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QAbstractButton, QApplication, QMenu, QWidget

from ..lang import raw
from . import theme
from .widgets import Enter

HIGH, TOP = 42, 7  # row height and the empty space above the tabs. The window is dragged by the empty space
WIDE, SLIM, LOGO = 216, 84, 52  # widest and narrowest tab widths, and the width of the start screen tab
NAME = "요랑이 PDF"
EDGE = 5  # grabbing this far inside the window edge resizes it


class _Look(Enter, QAbstractButton):
    def __init__(self, parent, name):
        super().__init__(parent)
        self.setAccessibleName(name)
        self.setToolTip(name)
        self.setFocusPolicy(Qt.TabFocus)
        self.hot, self.ring = False, False  # ring is whether the focus outline is drawn

    def focusInEvent(self, e):
        """The outline is drawn only when focus was moved with the keyboard. At startup the first tab has focus, so drawing it always would show a rectangle right away."""
        if e.reason() not in (Qt.ActiveWindowFocusReason, Qt.PopupFocusReason):  # coming back from another window or a menu leaves it as before
            self.ring = e.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason)
        super().focusInEvent(e)

    def enterEvent(self, e):
        self.hot = True
        self.update()

    def leaveEvent(self, e):
        self.hot = False
        self.update()

    def ink(self, a=255):
        c = QColor(theme.ON_BRAND)
        c.setAlpha(a)
        return c


class Tab(_Look):
    """One document. If doc is None, it is the start screen."""

    def __init__(self, strip, doc):
        super().__init__(strip, "첫 화면")
        self.dirty = False  # whether there is anything unsaved
        self.strip, self.doc, self.on, self.lit, self.line = strip, doc, False, False, False  # lit is whether the close spot is hovered, line is whether a divider is drawn on the right
        self.start = None  # where the drag started
        self.setMouseTracking(True)
        self.clicked.connect(lambda *_: strip.picked.emit(self.doc))  # when chosen with the keyboard or a screen reader
        if doc is not None:
            self.setContextMenuPolicy(Qt.CustomContextMenu)
            self.customContextMenuRequested.connect(lambda p: strip.menu(self, self.mapToGlobal(p)))

    def show_state(self, on):
        self.on = on
        self.setAccessibleDescription("선택됨" if on else "")
        if self.doc:
            self.dirty = not self.doc.settled or bool(self.doc.draft) and self.doc.draft != self.doc.asked
            name = f"{raw(self.doc.title)}" + (" (저장되지 않음)" if self.dirty else "")
            self.setAccessibleName(name)
            self.setToolTip(str(self.doc.out or self.doc.file or "") or name)
        self.update()

    def face(self):
        """Font for the name."""
        f = self.font()
        f.setPixelSize(13)
        f.setWeight(f.Weight.DemiBold if self.on else f.Weight.Normal)
        return f

    def shut(self):
        """Rectangle of the close spot. On narrow tabs only the selected tab has one."""
        return QRect(self.width() - 30, (self.height() - 22) // 2, 22, 22) if self.doc and (self.on or self.width() >= 110) else QRect()

    def paintEvent(self, e):
        p, w, h = QPainter(self), self.width(), self.height()
        p.setRenderHint(QPainter.Antialiasing)
        r = 9
        ink = QColor(theme.INK) if self.on else self.ink()
        if self.on:
            s = QPainterPath(QPointF(0, h))  # both bottom corners flare outward so the tab looks joined to the toolbar
            s.quadTo(r - 2, h, r - 2, h - r)
            s.lineTo(r - 2, r)
            s.quadTo(r - 2, 0, 2 * r - 2, 0)
            s.lineTo(w - 2 * r + 2, 0)
            s.quadTo(w - r + 2, 0, w - r + 2, r)
            s.lineTo(w - r + 2, h - r)
            s.quadTo(w - r + 2, h, w, h)
            p.fillPath(s, QColor(theme.SURFACE))
        else:
            if self.hot:
                p.setPen(Qt.NoPen)
                p.setBrush(self.ink(38))
                p.drawRoundedRect(QRectF(r - 4, 2, w - 2 * r + 8, h - 6), 7, 7)
            elif self.line:
                p.fillRect(QRectF(w - 1, h / 2 - 9, 1, 16), self.ink(90))
        if self.hasFocus() and self.ring:
            p.setPen(QPen(ink, 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(r, 4, w - 2 * r, h - 8), 5, 5)
        if self.doc is None:
            named = w > LOGO  # with no open document, write the name next to the logo too
            p.drawPixmap(18 if named else (w - 22) // 2, (h - 22) // 2, theme.pixmap(theme.ICON, 22, self.devicePixelRatioF()))
            if named:
                p.setFont(self.face())
                p.setPen(ink)
                p.drawText(QRect(47, 0, w - 47, h - 1), Qt.AlignVCenter | Qt.AlignLeft, NAME)
            return
        f = self.face()
        p.setFont(f)
        p.setPen(ink)
        x = self.shut()
        room = QRect(18, 0, (x.left() - 4 if not x.isNull() else w - 12) - 18, h - 1)
        p.drawText(room, Qt.AlignVCenter | Qt.AlignLeft, QFontMetrics(f).elidedText(raw(self.doc.title), Qt.ElideRight, room.width()))
        if x.isNull():
            return
        if self.lit:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.HOVER) if self.on else self.ink(56))
            p.drawEllipse(x)
        c = QPointF(x.center()) + QPointF(.5, .5)
        if self.dirty and not self.lit:  # an unsaved document is marked with a dot, which turns into close on hover
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.ACCENT) if self.on else ink)
            p.drawEllipse(c, 4, 4)
        else:
            p.setPen(QPen(ink, 1.4, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(c + QPointF(-4, -4), c + QPointF(4, 4))
            p.drawLine(c + QPointF(4, -4), c + QPointF(-4, 4))

    def leaveEvent(self, e):
        self.lit = False
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        at = e.position().toPoint()
        if e.button() == Qt.LeftButton and not self.shut().contains(at):
            self.start = at
            self.strip.picked.emit(self.doc)  # switches the moment it is pressed
        elif e.button() == Qt.LeftButton:
            self.start = "shut"
        e.accept()

    def mouseMoveEvent(self, e):
        at = e.position().toPoint()
        if (lit := self.shut().contains(at)) != self.lit:
            self.lit = lit
            self.update()
        if isinstance(self.start, QPoint) and self.doc and e.buttons() & Qt.LeftButton:
            if self.strip.held is not self and abs(at.x() - self.start.x()) < QApplication.startDragDistance():
                return
            self.strip.drag(self, self.mapToParent(at).x() - self.start.x())

    def mouseReleaseEvent(self, e):
        at, start, self.start = e.position().toPoint(), self.start, None
        self.strip.drop()
        if e.button() == Qt.MiddleButton and self.doc and self.rect().contains(at) or start == "shut" and self.shut().contains(at):
            self.strip.shut.emit(self.doc)

    def mouseDoubleClickEvent(self, e):
        self.mousePressEvent(e)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Delete and self.doc:
            return self.strip.shut.emit(self.doc)
        if e.key() in (Qt.Key_Left, Qt.Key_Right):
            row = [self.strip.home, *(t for t in self.strip.tabs if not t.isHidden())]
            return row[(row.index(self) + (1 if e.key() == Qt.Key_Right else -1)) % len(row)].setFocus(Qt.TabFocusReason)
        super().keyPressEvent(e)


class Small(_Look):
    """Small button in the row. kind is plus, more, min, max or close."""

    def __init__(self, parent, name, kind, fn):
        super().__init__(parent, name)
        self.kind = kind
        self.clicked.connect(lambda *_: fn())

    def paintEvent(self, e):
        p, r, own = QPainter(self), self.rect(), self.kind in ("plus", "more")
        ink = self.ink()
        if self.hot or self.isDown():
            if own:
                p.setRenderHint(QPainter.Antialiasing)
                p.setPen(Qt.NoPen)
                p.setBrush(self.ink(38))
                p.drawEllipse(QRectF(r).adjusted(2, 2, -2, -2))
            else:
                p.fillRect(r, QColor(theme.SHUT) if self.kind == "close" else self.ink(38))
                ink = QColor(Qt.white) if self.kind == "close" else ink
        if self.hasFocus() and self.ring:
            p.setPen(self.ink())
            p.setBrush(Qt.NoBrush)
            p.drawRect(r.adjusted(3, 3, -4, -4))
        c = QPointF(r.center()) + QPointF(.5, .5)
        x, y = round(c.x()), round(c.y())
        p.setRenderHint(QPainter.Antialiasing, self.kind in ("close", "more"))
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(ink, 1.6 if own else 1, Qt.SolidLine, Qt.RoundCap if own else Qt.FlatCap))
        if self.kind == "plus":
            p.drawLine(x - 5, y, x + 5, y)
            p.drawLine(x, y - 5, x, y + 5)
        elif self.kind == "more":
            p.drawPolyline([c + QPointF(-4, -2), c + QPointF(0, 2), c + QPointF(4, -2)])
        elif self.kind == "min":
            p.drawLine(x - 5, y, x + 5, y)
        elif self.kind == "close":
            p.drawLine(c + QPointF(-5, -5), c + QPointF(5, 5))
            p.drawLine(c + QPointF(5, -5), c + QPointF(-5, 5))
        elif self.window().isMaximized():
            p.drawRect(x - 5, y - 3, 8, 8)
            p.drawPolyline([QPoint(x - 3, y - 3), QPoint(x - 3, y - 5), QPoint(x + 5, y - 5), QPoint(x + 5, y + 3), QPoint(x + 3, y + 3)])
        else:
            p.drawRect(x - 5, y - 5, 10, 10)


class Strip(QWidget):
    """Row holding the tabs and window buttons."""
    picked, shut, wanted, moved = Signal(object), Signal(object), Signal(), Signal(list)  # selected document (None for the start screen), document to close, open new, changed order
    rest, files = Signal(object), Signal(object)  # close all but this document, open the folder containing the file

    def __init__(self, win):
        super().__init__(win)
        self.setFixedHeight(HIGH)
        self.setAccessibleName("열려 있는 문서")
        self.plain = ""  # text shown instead of the tabs. Used by the tutorial
        self.tabs, self.held, self.now, self.first = [], None, None, 0  # held is the tab being dragged, first is the first visible tab when space runs short
        self.home = Tab(self, None)
        self.plus = Small(self, "파일 열기 (Ctrl+O)", "plus", self.wanted.emit)
        self.more = Small(self, "열려 있는 문서 모두 보기", "more", self._list)
        self.least = Small(self, "최소화", "min", win.showMinimized)
        self.most = Small(self, "최대화", "max", self.toggle)
        self.end = Small(self, "닫기", "close", win.close)
        for b in (self.least, self.most, self.end):  # window buttons are not reachable with the Tab key in Windows either
            b.setFocusPolicy(Qt.NoFocus)

    def toggle(self):
        w = self.window()
        w.showNormal() if w.isMaximized() else w.showMaximized()

    def show_docs(self, docs, now):
        """Match the tabs to docs. now is the document being viewed, None for the start screen."""
        old, self.now = {id(t.doc): t for t in self.tabs}, now
        self.tabs = [old.pop(id(d), None) or Tab(self, d) for d in docs]
        for t in old.values():
            if t is self.held:  # closed while being dragged
                self.held = None
            t.hide()
            t.deleteLater()
        for t in (self.home, *self.tabs):
            t.show_state(t.doc is now)
        self.place()

    def place(self):
        w, right = self.width(), 0
        for b in (self.end, self.most, self.least):
            right += 46
            b.setGeometry(w - right, 0, 46, 34)
        high, x = self.height() - TOP, 6
        for b in (self.home, self.plus, self.more, *self.tabs):
            b.setVisible(not self.plain)
        if self.plain:
            return
        logo = LOGO if self.tabs else 47 + QFontMetrics(self.home.face()).horizontalAdvance(NAME) + 20
        self.home.setGeometry(x, TOP, logo, high)
        x += logo - 9
        n, room = len(self.tabs), w - right - x - 36 - 44  # the 44 on the right is always left empty so the window can be dragged
        fit = max(1, room // (SLIM - 9))
        many = n > fit
        if many:
            room -= 32
            fit = max(1, room // (SLIM - 9))
            at = next((i for i, t in enumerate(self.tabs) if t.doc is self.now), self.first)
            self.first = max(0, min(max(self.first, at - fit + 1), at, n - fit))
        else:
            self.first, fit = 0, max(1, n)
        wide = min(WIDE, room // min(fit, max(1, n)) + 9)
        seen = self.tabs[self.first:self.first + fit]
        for t in self.tabs:
            t.setVisible(t in seen)
        for i, t in enumerate(seen):
            if t is not self.held:
                t.setGeometry(x, TOP, wide, high)
            after = seen[i + 1] if i + 1 < len(seen) else None
            t.line = not t.on and after is not None and not after.on
            t.update()
            x += wide - 9
        self.wide = wide
        for t in (self.home, *seen):
            if t.on:
                t.raise_()
        if self.held:
            self.held.raise_()
        x += 12
        self.more.setVisible(many)
        if many:
            self.more.setGeometry(x, TOP + 3, 28, 28)
            x += 32
        self.plus.setGeometry(x, TOP + 3, 28, 28)
        for a, b in zip((row := (self.home, *seen, self.more, self.plus)), row[1:]):
            QWidget.setTabOrder(a, b)

    def drag(self, t, x):
        """Move other tabs out of the way while a tab is dragged."""
        self.held = t
        lo, hi = self.home.x() + LOGO - 9, self.plus.x() - self.wide
        t.move(max(lo, min(x, max(lo, hi))), TOP)
        to = self.first + round((t.x() - lo) / (self.wide - 9))
        to, at = max(0, min(to, len(self.tabs) - 1)), self.tabs.index(t)
        if to != at:
            self.tabs.insert(to, self.tabs.pop(at))
            self.moved.emit([t.doc for t in self.tabs])
        self.place()

    def drop(self):
        if self.held:
            self.held = None
            self.place()

    def step(self, by):
        """The neighboring document. At an end it wraps to the other end."""
        docs = [t.doc for t in self.tabs]
        if docs:
            at = docs.index(self.now) + by if self.now in docs else 0 if by > 0 else -1
            self.picked.emit(docs[at % len(docs)])

    def menu(self, t, at):
        m, d = QMenu(self), t.doc
        m.addAction("닫기", lambda: self.shut.emit(d))
        a = m.addAction("다른 문서 모두 닫기", lambda: self.rest.emit(d))
        a.setEnabled(len(self.tabs) > 1)
        m.addSeparator()
        a = m.addAction("파일이 있는 폴더 열기", lambda: self.files.emit(d))
        a.setEnabled(bool(d.out or d.file))
        m.exec(at)
        m.deleteLater()  # leaving it would hold on to the closed document

    def _list(self):
        m = QMenu(self)
        for t in self.tabs:
            a = m.addAction(raw(t.accessibleName().replace("&", "&&")), lambda d=t.doc: self.picked.emit(d))
            a.setCheckable(True)
            a.setChecked(t.on)
        m.exec(self.more.mapToGlobal(QPoint(0, self.more.height() + 2)))
        m.deleteLater()

    def resizeEvent(self, e):
        self.place()

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.BRAND))
        if self.plain:
            p.drawPixmap(14, 10, theme.pixmap(theme.ICON, 22, self.devicePixelRatioF()))
            p.setPen(QColor(theme.ON_BRAND))
            p.drawText(self.rect().adjusted(46, 0, 0, 0), Qt.AlignVCenter | Qt.AlignLeft, self.plain)

    def retheme(self):
        for w in self.findChildren(QAbstractButton):
            w.update()

    def mouseDoubleClickEvent(self, e):
        """Double-clicking maximizes even in places Windows cannot treat as the window's title bar."""
        if e.button() == Qt.LeftButton:
            self.toggle()


# ----- What is reported to Windows -----
U, D = ctypes.windll.user32, ctypes.windll.dwmapi
_P = ctypes.c_void_p
for fn, args, back in (("GetWindowLongPtrW", (_P, ctypes.c_int), ctypes.c_ssize_t), ("SetWindowLongPtrW", (_P, ctypes.c_int, ctypes.c_ssize_t), ctypes.c_ssize_t),
                       ("SetWindowPos", (_P, _P, *[ctypes.c_int] * 4, ctypes.c_uint), ctypes.c_int), ("IsZoomed", (_P,), ctypes.c_int), ("IsIconic", (_P,), ctypes.c_int),
                       ("GetWindowRect", (_P, _P), ctypes.c_int), ("GetSystemMetricsForDpi", (ctypes.c_int, ctypes.c_uint), ctypes.c_int), ("GetDpiForWindow", (_P,), ctypes.c_uint)):
    f = getattr(U, fn)
    f.argtypes, f.restype = args, back
CAPTION, CLIENT, MOST = 2, 1, 9
CALC, HIT, NC_MOVE, NC_DOWN, NC_UP, NC_TWICE, NC_LEAVE = 0x83, 0x84, 0xA0, 0xA1, 0xA2, 0xA3, 0x2A2


class _Bar(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("win", wintypes.HWND), ("msg", wintypes.UINT), ("edge", wintypes.UINT), ("rect", wintypes.RECT), ("more", wintypes.LPARAM)]


def _hidden_taskbar():
    """The side with an auto-hiding taskbar (left 0, top 1, right 2, bottom 3). None if there is none."""
    b = _Bar(size=ctypes.sizeof(_Bar))
    call = ctypes.windll.shell32.SHAppBarMessage
    call.restype = ctypes.c_size_t
    if not call(4, ctypes.byref(b)) & 1:
        return None
    call(5, ctypes.byref(b))
    return b.edge


class Framed:
    """Mixed into QMainWindow. Removes the title bar and uses strip in its place."""
    strip, native = None, False

    def unframe(self):
        """Called before the window is first shown."""
        self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint | Qt.WindowSystemMenuHint | Qt.WindowMinMaxButtonsHint | Qt.WindowCloseButtonHint)
        if QGuiApplication.platformName() != "windows":
            return
        h = int(self.winId())
        self.native = True
        U.SetWindowLongPtrW(h, -16, U.GetWindowLongPtrW(h, -16) | 0x00C00000 | 0x00040000 | 0x00080000 | 0x00020000 | 0x00010000)  # CAPTION, THICKFRAME, SYSMENU, MINIMIZEBOX, MAXIMIZEBOX. Needed so that screen snapping, animations and the shadow stay as they are
        U.SetWindowPos(h, None, 0, 0, 0, 0, 0x37)  # recalculate only the frame
        D.DwmExtendFrameIntoClientArea(_P(h), ctypes.byref((ctypes.c_int * 4)(0, 0, 1, 0)))

    def stretched(self):
        """Whether maximized or minimized. When Windows maximizes, Qt learns of it only after the size has changed."""
        return bool(self.native and (U.IsZoomed(int(self.winId())) or U.IsIconic(int(self.winId()))) or self.windowState() & (Qt.WindowMaximized | Qt.WindowMinimized | Qt.WindowFullScreen))

    def nativeEvent(self, kind, message):
        if not self.native:
            return False, 0
        m = wintypes.MSG.from_address(int(message))
        n = m.message
        if n == HIT:
            return True, self._hit(m)
        if n == CALC:
            return self._calc(m)
        if NC_MOVE <= n <= NC_TWICE:
            b = self.strip.most
            on = m.wParam == MOST
            if n == NC_MOVE and b.hot != on:
                b.hot = on
                b.update()
            if on and n != NC_MOVE:  # the maximize button was reported as part of the window so Windows can show screen snapping, so its clicks are handled here too
                if n == NC_UP and b.isDown():
                    self.strip.toggle()
                b.setDown(n != NC_UP)
                return True, 0
        elif n == NC_LEAVE and (self.strip.most.hot or self.strip.most.isDown()):
            self.strip.most.hot = False
            self.strip.most.setDown(False)
        return False, 0

    def _calc(self, m):
        if not m.wParam or not U.IsZoomed(m.hWnd):
            return (True, 0) if m.wParam else (False, 0)
        r = wintypes.RECT.from_address(m.lParam)  # a maximized window is larger than the screen by the frame, so use the area that much inside
        dpi = U.GetDpiForWindow(m.hWnd) or 96
        x, y = (U.GetSystemMetricsForDpi(k, dpi) + U.GetSystemMetricsForDpi(92, dpi) for k in (32, 33))
        r.left, r.right, r.top, r.bottom = r.left + x, r.right - x, r.top + y, r.bottom - y
        edge = _hidden_taskbar()  # leave a little space on that edge so the hidden taskbar can be called up
        if edge is not None:
            k = ("left", "top", "right", "bottom")[edge]
            setattr(r, k, getattr(r, k) + (2 if edge < 2 else -2))
        return True, 0

    def _hit(self, m):
        x, y = ctypes.c_short(m.lParam & 0xFFFF).value, ctypes.c_short(m.lParam >> 16 & 0xFFFF).value
        r, k = wintypes.RECT(), self.devicePixelRatioF()
        U.GetWindowRect(m.hWnd, ctypes.byref(r))
        if not U.IsZoomed(m.hWnd):
            e = round(EDGE * k)
            side = (x < r.left + e) - (x >= r.right - e)
            up = (y < r.top + e) - (y >= r.bottom - e)
            if side or up:
                return {(1, 1): 13, (0, 1): 12, (-1, 1): 14, (1, 0): 10, (-1, 0): 11, (1, -1): 16, (0, -1): 15, (-1, -1): 17}[side, up]
        s = self.strip
        at = s.mapFromGlobal(self._place(x, y))
        if not s.isVisible() or not s.rect().contains(at):
            return CLIENT
        w = s.childAt(at)
        return CAPTION if w is None else MOST if w is s.most else CLIENT

    def _place(self, x, y):
        """Screen pixel position to Qt position."""
        p = wintypes.POINT(x, y)
        U.ScreenToClient(_P(int(self.winId())), ctypes.byref(p))
        k = self.devicePixelRatioF()
        return self.mapToGlobal(QPoint(int(p.x / k), int(p.y / k)))
