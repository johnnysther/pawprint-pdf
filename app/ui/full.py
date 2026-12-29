"""Full-screen view and laser pointer."""
import ctypes

import sys
import time
from collections import OrderedDict, deque

import pymupdf as fitz
from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QToolButton, QWidget

from .. import engine, library
from . import theme
from .widgets import FZ

LASERS = ["#ff2d20", "#12c94a", "#2f7bff"]
SIZES = {"작게": 5, "보통": 8, "크게": 13}
_MOST = 40_000_000  # Largest number of pixels drawn at once


class Laser(QWidget):
    """Laser pointer. Draws a bright dot and its trail over the parent window. The window below still receives the mouse."""
    LAST = .38  # How long the trail lasts (seconds)

    def __init__(self, parent, store):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.store, self.trail = store, deque()
        self.timer = QTimer(self, interval=16, timeout=self._fade)
        self.hide()

    def look(self):
        """(color, size)"""
        s = self.store.get("laser", {})
        return s.get("color", LASERS[0]), s.get("size", SIZES["보통"])

    def set_look(self, **new):
        self.store.change("laser", lambda s: {**s, **new}, {})

    def cover(self):
        """Covers the parent window exactly. When the document scrolls, things on top of it move along."""
        self.setGeometry(self.parentWidget().rect())

    def aim(self, pos):
        self.cover()
        self.trail.append((QPointF(pos), time.monotonic()))
        while len(self.trail) > 90:
            self.trail.popleft()
        if not self.isVisible():
            self.show()
        self.raise_()
        self.update()
        self.timer.start()

    def off(self):
        self.trail.clear()
        self.timer.stop()
        self.hide()

    def _fade(self):
        now = time.monotonic()
        while len(self.trail) > 1 and now - self.trail[0][1] > self.LAST:
            self.trail.popleft()
        if len(self.trail) < 2:
            self.timer.stop()
        self.update()

    def paintEvent(self, _):
        if not self.trail:
            return
        (color, r), now = self.look(), time.monotonic()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        ps = list(self.trail)
        for (a, t), (b, _) in zip(ps, ps[1:]):
            k = max(0, 1 - (now - t) / self.LAST)
            if k:
                c = QColor(color)
                c.setAlphaF(.55 * k)
                p.setPen(QPen(c, max(1, 1.7 * r * k), Qt.SolidLine, Qt.RoundCap))
                p.drawLine(a, b)
        at, glow = ps[-1][0], QRadialGradient(ps[-1][0], r * 2.6)
        for stop, alpha in ((0, .85), (.4, .5), (1, 0)):
            c = QColor(color)
            c.setAlphaF(alpha)
            glow.setColorAt(stop, c)
        p.setPen(Qt.NoPen)
        p.setBrush(glow)
        p.drawEllipse(at, r * 2.6, r * 2.6)
        p.setBrush(QColor(color))
        p.drawEllipse(at, r, r)
        p.setBrush(QColor(255, 255, 255, 215))
        p.drawEllipse(at, r * .38, r * .38)


def awake(on):
    """Keeps the screen from turning off while presenting."""
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | (0x3 if on else 0))


class Show(QWidget):
    """Full screen. Fills the screen with just the document, and can be advanced with a presentation remote.

    rows lists the pages shown together on one screen. In two-page view they come in pairs like [[None, 0], [1, 2]], and None is a side left empty.
    """
    closed = Signal(int)  # Last page viewed
    web = Signal(str)  # Clicked web address

    def __init__(self, data, rows, n, store, parent=None):
        super().__init__(None, Qt.Window | Qt.FramelessWindowHint)
        self.setWindowTitle("요랑이 PDF 전체 화면")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.store, self.fdoc = store, None
        self.cache = OrderedDict()  # {(index, scale): picture}
        self.zoom, self.mid = 1.0, QPointF(.5, .5)  # mid is the spot at the center of the screen, as a fraction of the full size
        self.black, self.typed, self.spun, self.press, self.moved = False, "", 0, None, False
        self.went = False  # Whether a click just opened a link
        self.laser, self.pointing = Laser(self, store), False
        self._build()
        self.idle = QTimer(self, singleShot=True, interval=2500, timeout=self._rest)
        self.ahead = QTimer(self, singleShot=True, interval=60, timeout=self._ready_next)
        self.typing = QTimer(self, singleShot=True, interval=3000, timeout=self._forget_number)
        s = (parent.screen() if parent else None) or self.screen()
        self.load(data, rows, n)
        self.setGeometry(s.geometry())

    def load(self, data, rows, n):
        """Shows from page n. If the document is edited while shown, it is called again with the new content, keeping the zoomed position."""
        with FZ:
            if self.fdoc:
                self.fdoc.close()
            self.fdoc = engine.opened(data)
            self.sizes = [(p.rect.width, p.rect.height) for p in self.fdoc]
        self.rows, self.n = rows, n
        self.at = self._row(n)  # Index of the current screen
        self.cache.clear()
        self._label()
        self.update()

    # ----- Bottom buttons -----
    def _build(self):
        self.bar = QFrame(self, objectName="showbar")
        self.bar.setStyleSheet("#showbar { background: rgba(24, 28, 34, 235); border: 1px solid rgba(255, 255, 255, 40); border-radius: 10px; }"
                               "#showbar QToolButton { border: 0; border-radius: 6px; padding: 7px 9px; color: #ffffff; background: transparent; }"
                               "#showbar QToolButton:hover { background: rgba(255, 255, 255, 36); }"
                               "#showbar QToolButton:checked { background: " + theme.DARK["FILL"] + "; }"
                               "#showbar QLabel { color: #ffffff; font-size: 14px; padding: 0 6px; }")
        lay = QHBoxLayout(self.bar)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(4)

        def tool(ic, tip, fn, text="", check=False):
            b = QToolButton(self.bar, toolTip=tip, checkable=check, focusPolicy=Qt.NoFocus)
            b.setIcon(QIcon(theme.icon(ic, "#ffffff").pixmap(QSize(20, 20), self.devicePixelRatioF())))
            b.setIconSize(QSize(20, 20))
            b.setText(text)
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon if text else Qt.ToolButtonIconOnly)
            b.setAccessibleName(tip)
            b.clicked.connect(lambda *_: fn())
            lay.addWidget(b)
            return b
        self.back_btn = tool("left", "이전 페이지 (←)", lambda: self.step(-1))
        self.count = QLabel()
        self.count.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.count)
        self.next_btn = tool("right", "다음 페이지 (→)", lambda: self.step(1))
        self.laser_btn = tool("laser", "레이저 포인터 (L)", self.toggle_laser, "레이저 포인터", True)
        self.black_btn = tool("black", "화면 가리기 (B)", self.toggle_black, "화면 가리기", True)
        self.exit_btn = tool("x", "전체 화면 종료 (Esc)", self.close, "전체 화면 종료")
        self.told = QLabel(self)
        self.told.setStyleSheet("background: rgba(24, 28, 34, 225); color: #ffffff; font-size: 15px; padding: 9px 16px; border-radius: 8px;")
        self.told.hide()
        self.told_timer = QTimer(self, singleShot=True, timeout=self.told.hide)
        for w in (self.bar, *self.bar.findChildren(QWidget)):
            w.setCursor(Qt.ArrowCursor)
            w.installEventFilter(self)
        self.bar.hide()

    def tell(self, s, ms=1600):
        self.told.setText(s)
        self._place_told()
        self.told.show()
        self.told.raise_()
        self.told_timer.start(ms)

    def _place_told(self):
        self.told.adjustSize()
        self.told.move((self.width() - self.told.width()) // 2, 36)

    def _label(self):
        ns = [str(n + 1) for n in self.rows[self.at] if n is not None]
        self.count.setText(f"{'-'.join(ns)} / {len(self.sizes)}")
        self.back_btn.setEnabled(self.at > 0)
        self.next_btn.setEnabled(self.at < len(self.rows) - 1)
        self.bar.adjustSize()
        self.bar.move((self.width() - self.bar.width()) // 2, self.height() - self.bar.height() - 26)

    def _wake(self, bar=True):
        """Shows the buttons when the mouse moves and hides them again when it stops."""
        if bar:
            self.bar.show()
            self.bar.raise_()
        self._cursor()
        self.idle.start()

    def _rest(self):
        if self.bar.isVisible() and self.bar.underMouse():
            return self.idle.start()
        self.bar.hide()
        self.setCursor(Qt.BlankCursor)

    def _cursor(self, pos=None):
        if self.pointing or self.black:
            return self.setCursor(Qt.BlankCursor)
        if self.zoom > 1:
            return self.setCursor(Qt.ClosedHandCursor if self.press else Qt.OpenHandCursor)
        self.setCursor(Qt.PointingHandCursor if pos is not None and self.link_at(pos) else Qt.ArrowCursor)

    # ----- Drawing -----
    def _span(self, i):
        """What goes on screen i [(page, x, y, width, height)] and the total size (pt). Two pages are centered vertically on each other."""
        row = self.rows[i]
        if len(row) == 1:
            w, h = self.sizes[row[0]]
            return [(row[0], 0, 0, w, h)], w, h
        half = max(self.sizes[n][0] for n in row if n is not None)
        high = max(self.sizes[n][1] for n in row if n is not None)
        out = []
        for k, n in enumerate(row):
            if n is not None:
                w, h = self.sizes[n]
                out.append((n, half - w if k == 0 else half, (high - h) / 2, w, h))
        return out, half * 2, high

    def scale(self, i=None):
        """How many screen pixels 1pt of the document takes."""
        _, w, h = self._span(self.at if i is None else i)
        return min(self.width() / w, self.height() / h) * self.zoom

    def corner(self):
        """Where the document starts on the current screen. In directions where it is smaller than the screen, it is centered."""
        _, w, h = self._span(self.at)
        k, out = self.scale(), []
        for size, room, mid in ((w * k, self.width(), self.mid.x()), (h * k, self.height(), self.mid.y())):
            out.append((room - size) / 2 if size <= room + .5 else min(0, max(room - size, room / 2 - size * mid)))
        return QPointF(*out)

    def picture(self, i):
        places, w, h = self._span(i)
        dpr = self.devicePixelRatioF()
        k = min(min(self.width() / w, self.height() / h) * (self.zoom if i == self.at else 1) * dpr, (_MOST / max(1, w * h)) ** .5)
        key = i, round(k, 4)
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        im = QPixmap(max(1, round(w * k)), max(1, round(h * k)))
        im.fill(Qt.black)
        q = QPainter(im)
        for n, x, y, pw, ph in places:
            try:
                with FZ:
                    pm = self.fdoc[n].get_pixmap(matrix=fitz.Matrix(k, k), alpha=False)
                q.drawImage(QRectF(x * k, y * k, pw * k, ph * k), QImage(pm.samples, pm.width, pm.height, pm.stride, QImage.Format_RGB888))
            except Exception as e:  # The presentation goes on even if a page can't be drawn
                library.log_error(e)
                q.setPen(QColor("#ffffff"))
                q.drawText(QRectF(x * k, y * k, pw * k, ph * k), Qt.AlignCenter, f"{n + 1}페이지를 표시하지 못했습니다.")
        q.end()
        self.cache[key] = im
        while len(self.cache) > 6:
            self.cache.popitem(last=False)
        return im

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), Qt.black)
        if self.black:
            return
        _, w, h = self._span(self.at)
        k = self.scale()
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        im = self.picture(self.at)
        p.drawPixmap(QRectF(self.corner(), QSize(1, 1)).adjusted(0, 0, w * k - 1, h * k - 1), im, QRectF(im.rect()))
        self.ahead.start()

    def _ready_next(self):
        """Draws the next screen ahead of time so advancing is instant."""
        if self.fdoc and self.zoom == 1 and self.at + 1 < len(self.rows):
            self.picture(self.at + 1)

    # ----- Paging -----
    def step(self, d):
        if self.black:  # A blanked screen is shown again instead of advancing
            return self.toggle_black()
        if not 0 <= self.at + d < len(self.rows):
            return self.tell("마지막 페이지입니다." if d > 0 else "첫 페이지입니다.")
        self.go(self.at + d)

    def go(self, i, n=None):
        """Goes to screen i. When two pages show together, n tells which of them was targeted; without it, the first."""
        self.at, self.zoom, self.mid = i, 1.0, QPointF(.5, .5)
        self.n = next(p for p in self.rows[i] if p is not None) if n is None else n
        self._label()
        self._cursor()
        self.update()

    def go_page(self, n):
        self.go(self._row(n), n)

    def _row(self, n):
        return next(i for i, r in enumerate(self.rows) if n in r)

    def page(self):
        """Current page. It is selected when full screen ends."""
        return self.n

    def _forget_number(self):
        self.typed = ""

    def _number(self, s):
        """Type a number and press Enter to go to that page."""
        self.typed = (self.typed + s)[-5:]
        self.tell(f"{self.typed}페이지로 이동하려면 Enter를 누르세요.", 3000)
        self.typing.start()

    # ----- Presentation tools -----
    def toggle_laser(self):
        self.pointing = not self.pointing
        self.laser_btn.setChecked(self.pointing)
        if not self.pointing:
            self.laser.off()
        else:
            self.laser.aim(self.mapFromGlobal(self.cursor().pos()))
        self._cursor()

    def toggle_black(self):
        self.black = not self.black
        self.black_btn.setChecked(self.black)
        self.laser.off()
        self._cursor()
        self.update()

    def set_zoom(self, z, at=None):
        """at is the screen position to keep in place."""
        z = min(6, max(1, z))
        if z < 1.02:
            z = 1.0
        if z == self.zoom or self.black:
            return
        at = QPointF(self.rect().center()) if at is None else QPointF(at)
        _, w, h = self._span(self.at)
        k, c = self.scale(), self.corner()
        x, y = (at.x() - c.x()) / k, (at.y() - c.y()) / k  # Document position being pointed at
        self.zoom = z
        k = self.scale()
        self.mid = QPointF((x * k + self.width() / 2 - at.x()) / (w * k), (y * k + self.height() / 2 - at.y()) / (h * k))
        self._keep_inside()
        self._cursor()
        self.update()

    def _keep_inside(self):
        _, w, h = self._span(self.at)
        k = self.scale()
        half = [min(.5, room / 2 / (size * k)) for room, size in ((self.width(), w), (self.height(), h))]
        self.mid = QPointF(*(min(1 - a, max(a, v)) for a, v in zip(half, (self.mid.x(), self.mid.y()))))

    # ----- Links -----
    def spot(self, pos):
        """(page, position within the page) at a screen position."""
        c, k = self.corner(), self.scale()
        x, y = (pos.x() - c.x()) / k, (pos.y() - c.y()) / k
        for n, px, py, w, h in self._span(self.at)[0]:
            if px <= x < px + w and py <= y < py + h:
                return n, fitz.Point(x - px, y - py)
        return None, None

    def link_at(self, pos):
        n, pt = self.spot(pos)
        return None if n is None else engine.link_at(self.fdoc[n], pt)

    # ----- Input -----
    def eventFilter(self, w, e):
        if e.type() in (QEvent.Enter, QEvent.MouseMove):
            self.laser.off()
            self.idle.start()
        return False

    def mouseMoveEvent(self, e):
        pos = e.position()
        if self.press and self.zoom > 1:
            d = pos - self.press
            if self.moved or d.manhattanLength() > 4:
                _, w, h = self._span(self.at)
                k = self.scale()
                self.mid -= QPointF(d.x() / (w * k), d.y() / (h * k))
                self._keep_inside()
                self.press, self.moved = pos, True
                self.update()
        if self.pointing and not self.black:
            self.laser.aim(pos)
        self._wake(not self.black and (not self.pointing or pos.y() > self.height() - 110))  # While pointing, show the buttons only when the pointer goes to the bottom
        if not self.press:
            self._cursor(pos)

    def mousePressEvent(self, e):
        self.press, self.moved, self.went = e.position(), False, False
        self._cursor(e.position())

    def mouseDoubleClickEvent(self, e):
        if not self.went:  # When a link is double-clicked, don't advance once more on the page it jumped to
            self.mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        was, self.press = self.press, None
        self._cursor(e.position())
        if was is None or self.moved:
            return
        if e.button() == Qt.RightButton:
            return self.step(-1)
        if e.button() != Qt.LeftButton:
            return
        link = None if self.black else self.link_at(e.position())
        if link:
            self.went = True
            return self.web.emit(link) if isinstance(link, str) else self.go_page(link[0])
        if self.zoom == 1 or self.black:  # While zoomed in, don't advance on an accidental click
            self.step(1)

    def leaveEvent(self, e):
        self.laser.off()
        super().leaveEvent(e)

    def wheelEvent(self, e):
        d = e.angleDelta().y()
        if e.modifiers() & Qt.ControlModifier:
            return self.set_zoom(self.zoom * 1.0018 ** d, e.position())
        self.spun = d if self.spun * d < 0 else self.spun + d  # Touchpads send many small steps
        if abs(self.spun) >= 120:
            self.step(-1 if self.spun > 0 else 1)
            self.spun = 0

    def keyPressEvent(self, e):
        k, ctrl, shift = e.key(), e.modifiers() & Qt.ControlModifier, e.modifiers() & Qt.ShiftModifier
        if k in (Qt.Key_Escape, Qt.Key_F11):
            return self.close()
        if k in (Qt.Key_Return, Qt.Key_Enter) and self.typed:
            n, self.typed = int(self.typed), ""
            self.told.hide()
            return self.go_page(n - 1) if 1 <= n <= len(self.sizes) else self.tell(f"1~{len(self.sizes)} 사이의 페이지 번호를 입력하세요.", 2200)
        if ctrl and k in (Qt.Key_Plus, Qt.Key_Equal, Qt.Key_Minus, Qt.Key_0):
            return self.set_zoom(1 if k == Qt.Key_0 else self.zoom * (1 / 1.25 if k == Qt.Key_Minus else 1.25))
        if ctrl or e.modifiers() & Qt.AltModifier:
            return super().keyPressEvent(e)
        if e.text().isdigit() and e.text().isascii():
            return self._number(e.text())
        if k in (Qt.Key_Right, Qt.Key_Down, Qt.Key_PageDown, Qt.Key_Return, Qt.Key_Enter, Qt.Key_N) or k == Qt.Key_Space and not shift:
            self.step(1)
        elif k in (Qt.Key_Left, Qt.Key_Up, Qt.Key_PageUp, Qt.Key_Backspace, Qt.Key_P, Qt.Key_Space):
            self.step(-1)
        elif k in (Qt.Key_Home, Qt.Key_End):
            self.go_page(0 if k == Qt.Key_Home else len(self.sizes) - 1)
        elif k in (Qt.Key_B, Qt.Key_Period):  # The blank-screen button on presentation remotes sends a period
            self.toggle_black()
        elif k == Qt.Key_L:
            self.toggle_laser()
        else:
            super().keyPressEvent(e)

    # ----- Opening and closing -----
    def begin(self):
        awake(True)
        self.showFullScreen()
        self.activateWindow()
        self.setFocus()
        self.tell("전체 화면을 종료하려면 Esc를 누르세요.", 3500)
        self.idle.start()

    def resizeEvent(self, e):
        self.cache.clear()
        self.laser.cover()
        self._label()
        self._place_told()
        super().resizeEvent(e)

    def closeEvent(self, e):
        if self.fdoc:
            for t in (self.idle, self.ahead, self.typing, self.told_timer, self.laser.timer):
                t.stop()
            awake(False)
            n = self.page()
            with FZ:
                self.fdoc.close()
            self.fdoc = None
            self.closed.emit(n)
        super().closeEvent(e)
