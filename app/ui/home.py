"""Start screen before a document is opened. Greeting, files and recent documents on the left, forms on the right."""
import ctypes
import os
import re
from datetime import date, datetime
from pathlib import Path

from PySide6.QtCore import QRect, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFontMetrics, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractButton, QApplication, QButtonGroup, QFrame, QGridLayout, QHBoxLayout, QLineEdit, QScrollArea, QSizePolicy,
                               QVBoxLayout, QWidget)

from .. import VERSION, engine, forms, lang, library, samples
from . import theme
from .widgets import FZ, Enter, button, label, row

TW, TH = 146, 206  # Preview size
WIDE, SLIM = 432, 292  # Width of the left pane. It narrows along with a narrow window
OFTEN, MINE = "자주 쓰는 양식", forms.MINE
_shots = {}


def shot(f, ratio):
    """First page of a form. Once drawn, it is reused."""
    k = (f["id"], ratio)
    if k not in _shots:
        try:
            with FZ:
                data = forms.make(f, samples.values(f), "맑은 고딕", None, 18, True)
                with engine.opened(data) as d:
                    p = d[0]
                    z = min(TW / p.rect.width, TH / p.rect.height) * ratio
                    pm = p.get_pixmap(matrix=engine.fitz.Matrix(z, z), alpha=False)
                    im = QImage(pm.samples, pm.width, pm.height, pm.stride, QImage.Format_RGB888).copy()
            px = QPixmap.fromImage(im)
            px.setDevicePixelRatio(ratio)
            _keep(f, ratio, px)
        except Exception as e:  # A form must be selectable even if its preview can't be made
            library.log_error(e)
            px = QPixmap()
        _shots[k] = px
    return _shots[k]


def _file(f, ratio):
    """Where the preview of a form that comes with the program is kept. Forms the user added are not kept, as they may hold private contents."""
    return None if f.get("mine") else library.DATA / "home" / f"{VERSION}_{f['id']}_{round(ratio * 100)}.png"


def kept(f, ratio):
    """The preview drawn before, or None. With it the start screen appears complete at once."""
    k = (f["id"], ratio)
    if k not in _shots and (p := _file(f, ratio)):
        px = QPixmap(str(p)) if p.is_file() else QPixmap()
        if px.isNull():
            return None
        px.setDevicePixelRatio(ratio)
        _shots[k] = px
    return _shots.get(k)


def _keep(f, ratio, px):
    """Keep a preview for the next start and drop those of older versions. The start screen works without it, so errors are ignored."""
    p = _file(f, ratio)
    if not p or px.isNull():
        return
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        for old in p.parent.glob("*.png"):
            if not old.name.startswith(f"{VERSION}_"):
                old.unlink()
        part = p.with_suffix(f".{os.getpid()}")
        if px.save(str(part), "PNG"):
            os.replace(part, p)
    except OSError:
        pass


def who():
    """Name of the user logged in to Windows. Empty if it doesn't look like a person's name."""
    buf, n = ctypes.create_unicode_buffer(257), ctypes.c_uint32(257)
    name = buf.value.strip() if ctypes.windll.advapi32.GetUserNameW(buf, ctypes.byref(n)) else ""
    common = re.fullmatch(r"(user|users|admin|administrator|guest|owner|pc|desktop|laptop|test|windows|사용자|관리자|home|office|master|default)[\W\d_]*", name, re.I)
    return "" if common or len(name) > 14 or not re.search(r"[^\W\d_]", name) else name


class Tile(Enter, QAbstractButton):
    """One form. Shows what the real document looks like and its name."""

    def __init__(self, f, fn):
        super().__init__()
        self.f, self.px = f, None
        self.setFixedSize(TW + 6, TH + 50)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName(f["name"])
        self.clicked.connect(lambda *_: fn())

    def load(self):
        self.px = shot(self.f, self.devicePixelRatioF())
        self.update()

    def paintEvent(self, e):
        p, on = QPainter(self), self.underMouse() or self.hasFocus()
        s = self.px.deviceIndependentSize().toSize() if self.px and not self.px.isNull() else QSize(TW, TH)
        r = QRect(3, 3 + TH - s.height(), s.width(), s.height())
        if on:
            p.fillRect(r.adjusted(-3, -3, 3, 3), QColor(theme.FILL))
        p.fillRect(r, Qt.white)
        if self.px and not self.px.isNull():
            p.drawPixmap(r.topLeft(), self.px)
        if theme.dark and not on:  # Keep white paper from glaring on a dark screen
            p.fillRect(r, QColor(18, 24, 32, 34))
        if not on:
            p.setPen(QColor(theme.POP_LINE if theme.dark else theme.EDGE))
            p.drawRect(r.adjusted(0, 0, -1, -1))
        f = self.font()
        f.setPixelSize(14)
        f.setWeight(f.Weight.DemiBold)
        p.setFont(f)
        p.setPen(QColor(theme.INK))
        name = self.f["name"]
        if QFontMetrics(f).horizontalAdvance(name) > TW + 2:  # Break lines at parentheses or spaces
            at = name.find("(") if "(" in name else name.rfind(" ")
            name = name if at < 1 else name[:at].rstrip() + "\n" + name[at:].strip()
        p.drawText(QRect(3, TH + 12, self.width() - 3, 38), Qt.AlignLeft | Qt.AlignTop, name)

    def enterEvent(self, e):
        super().enterEvent(e)
        self.update()

    def leaveEvent(self, e):
        super().leaveEvent(e)
        self.update()


class Shelf(QWidget):
    """Lays out the forms of the chosen tab to the window width, under small headings. Previews are drawn one by one, only for those in view."""
    GAP = 18  # Narrowest horizontal gap

    def __init__(self, pick):
        super().__init__()
        self.pick, self.made, self.heads, self.parts, self.tiles, self.wait, self.cols, self.most = pick, {}, {}, [], [], [], 0, 0
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(self.GAP)
        self.none = label("검색 결과가 없습니다. 다른 이름으로 검색하거나 '빈 문서로 시작'을 선택하세요.", "sub", True)
        self.none.setParent(self)
        self.none.setContentsMargins(3, 10, 0, 0)
        self.none.hide()
        self.timer = QTimer(self, singleShot=True, interval=0, timeout=self._next)

    def show_forms(self, fs):
        self.show_parts([("", fs)] if fs else [])

    def show_parts(self, parts, most=0):
        """parts is [(heading, forms)]. With most, only that many rows are shown."""
        self.setUpdatesEnabled(False)
        try:
            for w in [*self.tiles, *self.heads.values()]:
                self.grid.removeWidget(w)
                w.hide()
            self.parts, self.tiles, self.most = [], [], most
            for name, fs in parts:
                ts = []
                for f in fs:
                    if f["id"] not in self.made:
                        self.made[f["id"]] = Tile(f, lambda f=f: self.pick(f["id"]))
                        self.made[f["id"]].setParent(self)
                    ts.append(self.made[f["id"]])
                if name and name not in self.heads:
                    self.heads[name] = label(name, "group")
                    self.heads[name].setParent(self)
                    self.heads[name].setContentsMargins(3, 0, 0, 0)
                self.parts.append((self.heads.get(name), ts))
                self.tiles += ts
            if self.tiles:
                self.grid.removeWidget(self.none)
            else:
                self.grid.addWidget(self.none, 0, 0, 1, 4)
            self.none.setVisible(not self.tiles)
            self._ready()
            n, self.cols = self.cols, 0
            self.place(n or 4)
        finally:
            self.setUpdatesEnabled(True)
        for a, b in zip(self.tiles, self.tiles[1:]):
            QWidget.setTabOrder(a, b)
        self.timer.start(20)

    def _ready(self):
        """Put up the previews already drawn for the first rows and line up the rest. The others are read from disk when they come into view."""
        for t in self.tiles[:21]:
            t.px = t.px or kept(t.f, self.devicePixelRatioF())
        self.wait = [t for t in self.tiles if t.px is None]

    def seen(self):
        """Part of the shelf in view, a little more than the eye sees."""
        self.grid.activate()  # Places given a moment ago count too
        r = self.visibleRegion().boundingRect()
        return r.adjusted(0, -40, 0, 40) if not r.isEmpty() else r

    def ready(self):
        """Put up kept previews in view. Reading one takes about a millisecond, so they appear together with the forms."""
        r = self.seen()
        for t in [t for t in self.wait if not t.isHidden() and r.intersects(t.geometry())]:
            if px := kept(t.f, self.devicePixelRatioF()):
                t.px = px
                t.update()
                self.wait.remove(t)

    def showEvent(self, e):
        super().showEvent(e)
        self._ready()
        self.timer.start(20)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.timer.start(20)

    def _next(self):
        """Draws one preview. Rests if another window is in use or a document is being viewed, so that screen isn't slowed."""
        top = QApplication.activeWindow()
        self.ready()
        r, shown = self.seen(), self.isVisible()
        near = [t for t in self.wait if not t.isHidden() and r.intersects(t.geometry())] if shown else [t for t in self.tiles[:12] if t in self.wait and not t.isHidden()]
        if near and top is not None and top is not self.window():
            self.timer.start(300)
        elif near and (shown or not self.window().isVisible()):
            if not FZ.acquire(blocking=False):  # other work is using the PDF engine. Waiting for it here would freeze the window
                return self.timer.start(60)
            try:
                self.wait.remove(near[0])
                near[0].load()
            finally:
                FZ.release()
            self.timer.start(0)

    def place(self, cols, room=0):
        """Places cols per row. room is the usable width; leftover width widens the gaps so both ends line up."""
        self.grid.setHorizontalSpacing(max(self.GAP, (room - cols * (TW + 6)) // (cols - 1)) if room and cols > 1 else self.GAP)
        if cols == self.cols:
            return
        for k in range(self.cols + 1):
            self.grid.setColumnStretch(k, 0)
        self.cols, at = cols, 0
        for head, ts in self.parts:
            if head:
                self.grid.addWidget(head, at, 0, 1, max(cols, 1), Qt.AlignLeft | Qt.AlignBottom)
                head.show()
                at += 1
            for i, t in enumerate(ts):
                on = not self.most or i < self.most * cols
                if on:
                    self.grid.addWidget(t, at + i // cols, i % cols, Qt.AlignLeft | Qt.AlignTop)
                else:
                    self.grid.removeWidget(t)
                t.setVisible(on)
            at += -(-len(ts) // cols)
        self.grid.setColumnStretch(cols, 1)
        self.timer.start(20)


def when(changed):
    """Date written beside a recent document. A file modified today shows the time. changed is when the file changed; left empty if not known yet."""
    try:
        t = datetime.fromtimestamp(changed or 0)
    except (OSError, ValueError):
        return ""
    if not changed:
        return ""
    d = (date.today() - t.date()).days
    return f"{t:%H:%M}" if d == 0 else "어제" if d == 1 else f"{t.month}월 {t.day}일" if t.year == date.today().year else f"{t:%Y-%m-%d}"


class Recent(Enter, QAbstractButton):
    """One recent document. Name and date are written on the blue pane."""

    def __init__(self, path, fn, changed=None):
        super().__init__()
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setToolTip(path)
        self.setAccessibleName(lang.raw(Path(path).name))
        self.path, self.at = path, when(changed)
        self.setFixedHeight(38)
        self.clicked.connect(lambda *_: fn(path))

    def paintEvent(self, e):
        p, ink, r = QPainter(self), QColor(theme.ON_BRAND), self.rect()
        line = QColor(ink)
        if self.underMouse() or self.hasFocus():
            line.setAlpha(36)
            p.fillRect(r, line)
        line.setAlpha(255 if self.hasFocus() else 60)
        p.fillRect(0, r.height() - 1, r.width(), 1, line)
        f = self.font()
        p.setPen(ink)
        p.setFont(f)
        w = QFontMetrics(f).horizontalAdvance(self.at)
        p.drawText(r, Qt.AlignVCenter | Qt.AlignRight, self.at)
        f.setPixelSize(14)
        p.setFont(f)
        p.drawText(r, Qt.AlignVCenter | Qt.AlignLeft, QFontMetrics(f).elidedText(lang.raw(Path(self.path).name), Qt.ElideMiddle, r.width() - w - 18))

    def enterEvent(self, e):
        super().enterEvent(e)
        self.update()

    def leaveEvent(self, e):
        super().leaveEvent(e)
        self.update()


class Kind(Enter, QAbstractButton):
    """One form category. The chosen one shows in bold with an underline."""

    def __init__(self, name, count):
        super().__init__()
        self.name = name
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName(f"{name} {count}개" if count else name)
        self.setToolTip(f"양식 {count}개" if count else "")
        self.setFixedSize(QFontMetrics(self._font(True)).horizontalAdvance(name) + 4, Tabs.HIGH)

    def _font(self, on):
        f = self.font()
        f.setFamily(lang.FACES[lang.now])
        f.setPixelSize(15)
        f.setWeight(f.Weight.Bold if on else f.Weight.Normal)
        return f

    def paintEvent(self, e):
        p, on, r = QPainter(self), self.isChecked(), self.rect()
        p.setFont(self._font(on))
        p.setPen(QColor(theme.INK if on or self.underMouse() or self.hasFocus() else theme.SUB))
        p.drawText(r.adjusted(0, 0, 0, -6), Qt.AlignCenter, self.name)
        if on or self.hasFocus():
            p.fillRect(0, r.height() - 2, r.width(), 2, QColor(theme.ACCENT if self.hasFocus() else theme.INK))

    def enterEvent(self, e):
        super().enterEvent(e)
        self.update()

    def leaveEvent(self, e):
        super().leaveEvent(e)
        self.update()


class Tabs(QWidget):
    """Places the categories on one line. In a narrow window the spacing shrinks, and if it still overflows, they are split about evenly across lines."""
    HIGH, GAP, LEAST = 36, 34, 8

    def __init__(self):
        super().__init__()
        self.kinds = []

    def add(self, b):
        b.setParent(self)
        self.kinds.append(b)

    def place(self, room):
        n, wide = len(self.kinds), lambda bs: sum(b.width() + self.LEAST for b in bs) - self.LEAST
        for many in range(1, n + 1):  # Split into equal counts per line so the last line isn't left with just one
            cuts = [n * i // many for i in range(many + 1)]
            rows = [self.kinds[a:b] for a, b in zip(cuts, cuts[1:])]
            if all(wide(bs) <= room for bs in rows):
                break
        for k, bs in enumerate(rows):
            x, spare = 0, room - sum(b.width() for b in bs)
            gap = min(self.GAP, max(self.LEAST, spare // (len(bs) - 1))) if len(bs) > 1 else 0
            for b in bs:
                b.move(x, k * (self.HIGH + 4))
                x += b.width() + gap
        self.setFixedHeight(len(rows) * (self.HIGH + 4) - 4)

    def paintEvent(self, e):
        QPainter(self).fillRect(0, self.height() - 1, self.width(), 1, QColor(theme.LINE))


class Rail(QFrame):
    """Blue pane. If there is room at the bottom, Yorangi is up there. With side, it comes up small at the bottom right."""
    FACE = 236

    def __init__(self, side=False):
        super().__init__(objectName="brandside")
        self.end, self.at_side = None, side  # end means draw below this widget
        self.setProperty("small", side)

    def paintEvent(self, e):
        super().paintEvent(e)
        if self.at_side:
            QPainter(self).drawPixmap(self.width() - 118, self.height() - 66, theme.pixmap(FACE, 92, self.devicePixelRatioF()))
            return
        low = self.end.geometry().bottom() + 26 if self.end else self.height()
        wide = min(self.FACE, self.width() - 80)
        face, room = theme.pixmap(FACE, wide, self.devicePixelRatioF()), self.height() - low
        if room >= wide * .36:  # At least the eyes must show
            up = min(int(wide * .62), room)
            QPainter(self).drawPixmap((self.width() - wide) // 2, self.height() - up, face)


FACE = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="9 11 46 46">{theme.BEAR}</svg>'


class Home(QWidget):
    def __init__(self, recents, acts, open_path, new, used, tab="", keep=lambda tab: None):
        """recents is [(recent document path, modified time)] and acts is a list of (text, icon, function). The first is the biggest button. used is how much each form
        is used, tab the tab chosen last time, and keep remembers the chosen one."""
        super().__init__(objectName="home")
        rail = Rail()
        v = QVBoxLayout(rail)
        v.setSpacing(0)
        name = who()
        v.addWidget(label(f"안녕하세요,\n{lang.raw(name)}님" if name else "안녕하세요", "hello"))
        v.addSpacing(26)
        t, ic, fn = acts[0]
        b = button(t, fn, "open", ic)
        b.setIconSize(QSize(22, 22))
        b.setFixedHeight(54)
        v.addWidget(b)
        v.addSpacing(10)
        v.addWidget(label("PDF·한글·Word·Excel·이미지 파일을 끌어다 놓아도 열립니다.", "sub", True))
        v.addSpacing(28)
        v.addWidget(label("최근 문서", "group"))
        v.addSpacing(6)
        self.open_path, self.recents, self.rows = open_path, None, QVBoxLayout()
        self.rows.setSpacing(0)
        files = QWidget()
        files.setLayout(self.rows)
        self.rows.setContentsMargins(0, 0, 0, 0)
        v.addWidget(files)
        self.show_recents(recents)
        v.addStretch(1)
        rail.end = files
        self.rail, self.side = rail, QScrollArea(widgetResizable=True)
        self.side.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.side.setWidget(rail)

        if not lang.korean():  # No forms in other languages, so what the program does is listed instead
            return self._tasks(acts[1:])
        self.all = [f for f in forms.mine() + forms.FORMS if f is not forms.BLANK]
        often = [f for k in sorted(used, key=used.get, reverse=True) for f in self.all if f["id"] == k]
        often += [f for k in forms.POPULAR for f in self.all if f["id"] == k and f not in often]
        self.groups, own = {OFTEN: [("", often[:max(12, len(forms.POPULAR))])]}, [f for f in self.all if f.get("mine")]
        if own:
            self.groups[MINE] = [("", own)]
        by = {}
        for f in self.all:
            by.setdefault(f["group"], []).append(f)
        self.groups |= {tab: [(g, by[g]) for g in groups] for tab, groups in forms.TABS.items()}
        self.keep = keep
        self.shelf = Shelf(new)
        self.tabs, self.kinds = Tabs(), QButtonGroup(self)
        for g, fs in self.groups.items():
            b = Kind(g, "" if g == OFTEN else str(sum(len(x) for _, x in fs)))
            b.clicked.connect(lambda _=False, g=g: (self.choose(g), self.keep(g)))
            self.kinds.addButton(b)
            self.tabs.add(b)
        self.acts = []
        for t, ic, fn in acts[1:]:
            b = button(t, fn, "act", ic)
            b.setIconSize(QSize(18, 18))
            self.acts.append(b)
        self.search = QLineEdit(placeholderText="양식 검색", objectName="seek")
        self.search.setClearButtonEnabled(True)
        self.search.setFixedHeight(40)
        self.search.setMaximumWidth(400)
        self.search.setAccessibleName("양식 검색")
        self.search.textChanged.connect(self._show)
        self.search.returnPressed.connect(lambda: self.shelf.tiles[0].click() if self.search.text().strip() and self.shelf.tiles else None)
        blank = button("빈 문서로 시작", lambda: new("blank"), "act", "new", "양식 없이 자유롭게 문서를 작성합니다")
        blank.setFixedHeight(40)

        inner = QWidget()
        iv = QVBoxLayout(inner)
        iv.setContentsMargins(0, 22, 0, 20)
        iv.addWidget(self.shelf, 0, Qt.AlignTop)
        iv.addStretch(1)
        inner.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.scroll = QScrollArea(widgetResizable=True)
        self.scroll.setWidget(inner)
        main = QWidget()
        self.box = mv = QVBoxLayout(main)
        mv.setSpacing(0)
        mv.addLayout(row(label("새 문서 만들기", "h0"), None, *self.acts, gap=4))
        self.foot = row(self.search, blank, gap=14, stretch=0)
        self.foot.addStretch(1)
        self.foot.setContentsMargins(3, 14, 0, 12)
        mv.addLayout(self.foot)
        mv.addWidget(self.tabs)
        mv.addWidget(self.scroll, 1)
        main.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.side)
        lay.addWidget(main, 1)
        self.scroll.verticalScrollBar().valueChanged.connect(lambda _: self.shelf.timer.start(0))
        self.choose(tab if tab in self.groups else OFTEN)
        self._fit()

    TOLD = {"split": "페이지 순서를 바꾸고, 여러 파일을 합치거나 나눕니다.", "merge": "여러 PDF와 이미지를 하나의 PDF로 합칩니다.", "find": "폴더 안의 모든 PDF에서 텍스트를 찾습니다.",
            "copy": "여러 파일에 같은 작업을 한 번에 실행합니다.", "full": "작은 창에서 변환, 추출, 회전, 암호 설정을 합니다."}

    def _tasks(self, acts):
        self.acts, self.shelf = [], None
        main = QWidget()
        self.box = v = QVBoxLayout(main)
        v.setSpacing(0)
        v.addWidget(label("PDF 도구", "h0"))
        v.addSpacing(18)
        for t, ic, fn in acts:
            b = button(t, fn, "act", ic)
            b.setIconSize(QSize(18, 18))
            self.acts.append(b)
            v.addWidget(b, 0, Qt.AlignLeft)
            told = label(self.TOLD[ic], "sub", True)
            told.setContentsMargins(31, 0, 0, 0)
            v.addWidget(told)
            v.addSpacing(16)
        v.addStretch(1)
        main.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.side)
        lay.addWidget(main, 1)
        self._fit()

    def show_recents(self, recents):
        """Rewrites the recent documents. If the list is unchanged, only the dates are updated."""
        if self.recents and [p for p, _ in recents] == [r.path for r in self.recents]:
            for r, (_, t) in zip(self.recents, recents):
                if r.at != when(t):
                    r.at = when(t)
                    r.update()
            return
        if self.recents is not None and not recents and not self.recents:
            return
        while self.rows.count():
            w = self.rows.takeAt(0).widget()
            w.hide()
            w.deleteLater()
        self.recents = [Recent(p, self.open_path, t) for p, t in recents]
        for r in self.recents:
            self.rows.addWidget(r)
        if not recents:
            t = label("최근 문서가 없습니다.", "sub")
            self.rows.addWidget(t)

    def choose(self, group):
        self.group = group
        if self.search.text():
            self.search.clear()  # Clearing it calls _show
        else:
            self._show()

    def _show(self, *_):
        word = self.search.text().strip()
        if word:  # The headings say where each form belongs. The best match stays first
            parts = {}
            for f in forms.find(word, self.all):
                parts.setdefault(MINE if f.get("mine") else f"{f['tab']}, {f['group']}", []).append(f)
            self.shelf.show_parts(list(parts.items()))
        else:
            self.shelf.show_parts(self.groups[self.group], 2 if self.group == OFTEN else 0)
        for b in self.kinds.buttons():
            self.kinds.setExclusive(False)
            b.setChecked(not word and b.name == self.group)
            self.kinds.setExclusive(not word)
        self.scroll.verticalScrollBar().setValue(0)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()

    def _fit(self):
        """Fits the left pane width and margins and the form row count to the window width."""
        wide = max(SLIM, min(WIDE, int(self.width() * .3)))
        edge = 40 if wide > 360 else 24
        self.side.setFixedWidth(wide)
        self.rail.layout().setContentsMargins(edge, 38, edge, 20)
        self.box.setContentsMargins(edge, 34, edge - 10, 22)
        if not self.shelf:
            return
        room = self.width() - wide - edge * 2 + 10
        named = room >= 640  # When narrow, drop the name and keep only the icon
        for b in self.acts:
            b.setText(" " + b.accessibleName() if named else "")
            b.setToolTip("" if named else b.accessibleName())
        self.tabs.place(room - 10)
        room -= 14
        self.shelf.place(max(1, (room + Shelf.GAP) // (TW + 6 + Shelf.GAP)), room)
