"""Editing a picture already printed in the document: the frame around it, the tools above it, its task panel and its menu. Loaded when a picture is clicked."""
from PySide6.QtCore import QEvent, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QDoubleSpinBox, QFormLayout, QGraphicsItem, QMenu
from shiboken6 import isValid

from .. import engine, library, pagepics, textedit
from ..engine import MM, EditError, Mask, Patch
from ..lang import tr
from .length import length
from . import picsave, theme
from .shaping import ShapeBar
from .view import GRIPS, area
from .widgets import FZ, _Job, ask, button, label, load_image, row

VEILED = "가리거나 지운 부분과 겹치는 이미지입니다. 문서를 저장한 뒤 저장된 파일을 다시 열어 편집하세요."
LAID = "수정한 텍스트가 있는 이미지입니다. 문서를 저장한 뒤 저장된 파일을 다시 열어 편집하세요."
UNDER = "가리거나 지운 영역에 이미지가 겹쳐 변경 사항을 적용하지 않았습니다."
SEVERAL = "여러 이미지를 선택하면 저장만 할 수 있습니다."
LEAST = 6  # Smallest side a picture can be shrunk to (pt)
LIFT = 1.5  # Longest the look of a picture alone is waited for (seconds). Until it is done nothing else can read the document, so past this it is dragged as a copy of the page


def blocked(items, s, how, box=None):
    """Why picture s must not be changed because of what was added on top of it, or an empty string. Moving it from under a cover would show what was covered."""
    mine = lambda kind: [area(i) for i in items if isinstance(i, kind) and i.page == s.page]
    now = QRectF(*s.box[:2], s.rect.width, s.rect.height)
    if any(r.intersects(now) for r in mine(Patch)):
        return LAID
    if how == "delete":
        return ""
    if any(r.intersects(now) for r in mine(Mask)):
        return VEILED
    return UNDER if box is not None and any(r.intersects(box) for r in mine(Mask)) else ""


class Mate(QGraphicsItem):
    """Frame around another picture selected together."""

    def __init__(self, view, s):
        super().__init__(view.pages[s.page])
        self.view, self.s, self.rect = view, s, QRectF(s.box[0], s.box[1], s.rect.width, s.rect.height)
        self.setZValue(2.5)
        self.setAcceptedMouseButtons(Qt.NoButton)

    def boundingRect(self):
        return self.rect.adjusted(-1, -1, 1, 1)

    def paint(self, p, opt, w=None):
        pen = QPen(QColor(theme.MARK), 1)
        pen.setCosmetic(True)
        p.setPen(pen)
        p.drawRect(self.rect)


class Held(QGraphicsItem):
    """The selected picture. Shows a frame with handles, and the picture itself at its new place while it is being moved."""

    def __init__(self, view, s, more=()):
        super().__init__(view.pages[s.page])
        self.view, self.s, self.mates = view, s, [Mate(view, x) for x in more]
        self.home = QRectF(s.box[0], s.box[1], s.rect.width, s.rect.height)
        self.rect, self.grip, self.look, self.job = QRectF(self.home), None, None, None
        self.told = lambda: None  # Shows the new size in the task panel
        self.setZValue(2.5)  # Things added by the user stay on top
        self.setAcceptedMouseButtons(Qt.NoButton)
        self.why = SEVERAL if more else blocked(view.doc.items, s, "move")
        if not self.why:
            QTimer.singleShot(0, self._lift)

    def all(self):
        """Every selected picture, in the order of the document."""
        return sorted([self.s, *(m.s for m in self.mates)], key=lambda s: (s.page, s.path))

    def _lift(self):
        """Gets the look of the picture alone and of the page without it, in the background."""
        if not isValid(self) or self.view.pic is not self:
            return
        doc, s, z = self.view.fdoc, self.s, self.view.px() * self.view.devicePixelRatioF()
        self.job = job = _Job(lambda step: None if doc.is_closed else pagepics.lifted(doc, s, z, LIFT))

        def done():
            if job.out and isValid(self):
                self.look = [QPixmap.fromImage(QImage(p.samples, p.width, p.height, p.stride, QImage.Format_RGBA8888_Premultiplied if p.alpha else QImage.Format_RGB888)) for p in job.out]
                self.update()
        job.finished.connect(done)
        job.start()

    # ----- drawing -----
    def boundingRect(self):
        k = 10 / self.view.px()
        return (self.rect | self.home).adjusted(-k, -k, k, k)

    def spots(self):
        r = self.rect
        return {"lt": r.topLeft(), "rt": r.topRight(), "lb": r.bottomLeft(), "rb": r.bottomRight()}

    def paint(self, p, opt, w=None):
        p.setRenderHints(p.RenderHint.Antialiasing | p.RenderHint.SmoothPixmapTransform)
        if self.rect != self.home:
            p.save()
            page = self.parentItem()
            p.setClipRect(QRectF(0, 0, page.w, page.h), Qt.IntersectClip)
            if self.look:
                under, own = self.look
                p.drawPixmap(self.home, under, QRectF(under.rect()))
            else:  # Not ready yet: a copy of how it looks on the page
                own = self.view.page_pixmap(self.s.page)
            if own:
                k = own.width() / page.w if not self.look else 1
                p.setOpacity(1 if self.look else .6)
                p.drawPixmap(self.rect, own, QRectF(own.rect()) if self.look else QRectF(self.home.x() * k, self.home.y() * k, self.home.width() * k, self.home.height() * k))
            p.restore()
        pen = QPen(QColor(theme.MARK), 1)
        pen.setCosmetic(True)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawRect(self.rect)
        if not self.why:
            p.setBrush(Qt.white)
            k = 4.5 / self.view.px()
            for q in self.spots().values():
                p.drawRect(QRectF(q.x() - k, q.y() - k, 2 * k, 2 * k))

    # ----- mouse and keys -----
    def over(self, page, pt):
        """The handle at the point, in when inside the picture, or an empty string."""
        if page is not self.parentItem():
            return ""
        near = 7 / self.view.px()
        for k, q in self.spots().items() if not self.why else ():
            if max(abs(q.x() - pt.x()), abs(q.y() - pt.y())) <= near:
                return k
        return "in" if self.rect.contains(pt) else ""

    def cursor_at(self, page, pt):
        k = self.over(page, pt)
        return None if not k else Qt.ArrowCursor if self.why else GRIPS[k]

    def press(self, page, pt):
        """Whether the press was on the picture."""
        k = self.over(page, pt)
        if not k:
            return False
        self.why = SEVERAL if self.mates else blocked(self.view.doc.items, self.s, "move")  # Something may have been added on top since
        self.grip = k, self.mapToScene(pt), QRectF(self.rect)
        return True

    def drag(self, at, mods):
        """at is the mouse position in the scene."""
        (k, start, was), page = self.grip, self.parentItem()
        d = at - start
        if d.manhattanLength() * self.view.px() < QApplication.startDragDistance() and self.rect == was:
            return
        if self.why:
            self.grip = None
            return self.view.said.emit(self.why)
        if k == "in":
            return self.put(was.translated(d))
        x, y = (-1 if "l" in k else 1), (-1 if "t" in k else 1)
        w, h = was.width() + d.x() * x, was.height() + d.y() * y
        if not mods & Qt.ShiftModifier:  # Keeps the proportions unless Shift is held
            f = max(w / was.width(), h / was.height(), LEAST / min(was.width(), was.height()))
            w, h = was.width() * f, was.height() * f
        w, h = max(LEAST, w), max(LEAST, h)
        self.put(QRectF(was.right() - w if x < 0 else was.left(), was.bottom() - h if y < 0 else was.top(), w, h))

    def put(self, r):
        self.prepareGeometryChange()
        self.rect = r
        self.update()
        self.told()
        self.view.live.emit()

    def drop(self):
        """The button was released."""
        self.grip = None
        self.settle()

    def nudge(self, dx, dy):
        if self.why:
            return self.view.said.emit(self.why)
        self.put(self.rect.translated(dx, dy))

    def reset(self):
        self.grip = None
        self.put(QRectF(self.home))

    def settle(self):
        """Puts the picture into the document where it is now shown."""
        if self.grip or self.rect == self.home:
            return
        page, r = self.parentItem(), self.rect
        seen = r & QRectF(0, 0, page.w, page.h)
        if seen.width() < min(4, r.width()) or seen.height() < min(4, r.height()):
            self.reset()
            other = next((p for p in self.view.pages if p is not page and p.isVisible() and p.sceneBoundingRect().contains(page.mapToScene(r.center()))), None)
            return self.view.said.emit("문서의 이미지는 같은 페이지 안에서만 이동할 수 있습니다." if other else "이미지가 페이지를 벗어나 원래 위치로 되돌렸습니다.")
        self.home = QRectF(r)  # So it isn't reported twice
        self.view.put_pic.emit(self.s, r, 0)


# ---------- What the window does ----------
def find(win, n):
    """([Spot], whether the page is a scan) of page n. Read on the first need; pages with long content are read apart so the window does not freeze."""
    v = win.view
    if n not in v.prints:
        with FZ:
            long = pagepics.length(v.fdoc, n)

        def look():
            p = v.fdoc[n]
            got = pagepics.spots(v.fdoc, n)
            paper = abs(p.rect)
            return got, bool(got) and (textedit.is_scan(p) or sum(abs(s.rect) for s in got) > paper * .85 and len("".join(p.get_text().split())) < 5)
        got = win._heavy(look, "이미지를 찾는 중입니다.", slow=long > 200_000)
        if got is None:
            return [], False
        v.prints[n] = got
    return v.prints[n]


def at(win, n, pt, whole=False):
    """The picture at point pt. One that makes up the whole page is returned only with whole."""
    found, scan = find(win, n)
    s = pagepics.at(found, pt.x(), pt.y())
    return s if s and (whole or not scan and not s.whole) else None


def pick(win, n, pt, add=False):
    """Selects the picture at the point. With add, adds it to those selected, or takes it out."""
    s, v = at(win, n, pt), win.view
    if not s:
        return
    if not add or not v.pic:
        return hold(win, s)
    every = v.pic.all()
    left = [x for x in every if x != s] if s in every else [*every, s]
    v.let_pic()
    if left:
        hold(win, left[0], left[1:])


def again(win, s):
    """Selects picture s once more after the document was read again."""
    if s.page < len(win.view.pages) and win.view.pages[s.page].isVisible() and (s := next((x for x in find(win, s.page)[0] if x.path == s.path), None)):
        hold(win, s)


def first(win):
    """Selects a picture on the page in view, preferring a large one that can be seen now."""
    v = win.view
    n = v.current()
    room = v.viewport().rect()

    def shown(s):
        r = v.view_rect(n, s.box) & room
        return max(0, r.width()) * max(0, r.height())
    found = [s for s in find(win, n)[0] if min(s.rect.width, s.rect.height) > 12]
    s = max((s for s in found if not s.whole), key=lambda s: (shown(s), abs(s.rect)), default=None) or (found[-1] if found else None)
    if not s:
        return win.say("이 페이지에는 편집할 수 있는 이미지가 없습니다.")
    hold(win, s)
    if not shown(s):
        v.show_rect(n, s.box)
    win.say("이미지를 선택했습니다. 다른 이미지를 편집하려면 해당 이미지를 클릭하세요.")


def hold(win, s, more=()):
    """Selects picture s, together with more to save them at once."""
    v = win.view
    v.let_pic()
    v.scene().clearSelection()
    v.drop_selection()
    v.pic = Held(v, s, more)
    if not getattr(win, "pic_bar", None):
        win.pic_bar = Bar(win)
    v.picked.emit()
    win.pic_bar.wait.start()


def apply(win, s, how, said, box=None, turn=0, png=b""):
    """Changes picture s. Runs a little later, as with the page text, so what is being clicked finishes first."""
    d, v = win.doc, win.view

    def go():
        if win.doc is not d:
            return
        why = blocked(d.items, s, how, box)
        try:
            if why:
                raise EditError(why)
            if tr("_날인") in d.name and not ask(win, "파일 이름에 '_날인'이 있습니다.\n이미지를 편집하면 날인 후에 변경된 문서로 보일 수 있습니다. 계속 편집할까요?", "계속 편집"):
                return v.pic and v.pic.reset()
            to = box and engine.fitz.Rect(*box.getCoords())
            got = win._heavy(lambda: pagepics.change(d.data, s, how, to, turn, png), slow=True)
        except EditError:
            v.let_pic()
            raise
        if not got:
            return
        data, made = got
        found, was = v.blanks, d.data
        d.push()
        d.data = data
        d.kinds.add(str)
        v.load(d, True)
        win._follow([s.page], found, was)
        win._thumbs([s.page])
        win._changed()
        if made:
            again(win, made)
        win.say(said, "실행 취소", win.undo)
    win.todo = go
    QTimer.singleShot(0, lambda: win.todo and win._safe(lambda: None))


def move(win, s, box, turn=0):
    same = abs(box.width() - s.rect.width) < .01 and abs(box.height() - s.rect.height) < .01
    apply(win, s, "move", "이미지를 회전했습니다." if turn else "이미지를 이동했습니다." if same else "이미지 크기를 변경했습니다.", box, turn)


def turn(win, deg):
    if win.view.pic:
        s, r = win.view.pic.s, win.view.pic.rect
        c, w, h = r.center(), r.height(), r.width()
        move(win, s, QRectF(c.x() - w / 2, c.y() - h / 2, w, h), deg % 360)


def remove(win):
    if win.view.pic and win.view.pic.mates:
        win.say(SEVERAL)
    elif win.view.pic:
        apply(win, win.view.pic.s, "delete", "이미지를 삭제했습니다.")


def _use(win, s, r):
    try:
        png = library.image_bytes(r)
    except OSError as e:
        raise EditError("선택한 이미지가 최근 이미지 목록에 없습니다. 이미지를 다시 불러오세요.") from e
    apply(win, s, "swap", "이미지를 바꿨습니다.", png=png)


def _load(win, s):
    r = load_image(win, win.store)
    if r:
        _use(win, s, r)


def _choices(win, menu, s):
    from .restamp import MOST, _icon
    menu.clear()
    for r in library.recent_images(win.store)[:MOST]:
        name = r["name"] if len(r["name"]) <= 24 else r["name"][:23] + "…"
        try:
            menu.addAction(_icon(r), name.replace("&", "&&"), lambda r=r: win._safe(lambda: _use(win, s, r)))
        except OSError:
            continue
    if menu.actions():
        menu.addSeparator()
    menu.addAction("이미지 불러오기", lambda: win._safe(lambda: _load(win, s)))


def _swaps(win, parent, s):
    m = QMenu("다른 이미지로 바꾸기", parent)
    m.setStyleSheet("QMenu { icon-size: 28px; }")
    m.aboutToShow.connect(lambda: _choices(win, m, s))
    return m


def _below(b, m):
    m.popup(b.mapToGlobal(b.rect().bottomLeft()))


def copy(win):
    if win.view.pic.mates:
        return win.say(SEVERAL)
    picsave.copy(win, win.view.pic.s)


def menu(win, m, n, pt):
    """Adds what can be done with the picture at the point to right-click menu m."""
    v = win.view
    s = v.pic.s if v.pic and v.pic.over(v.pages[n], pt) else at(win, n, pt, True)
    if not s:
        return False
    if v.pic and v.pic.mates:
        many = v.pic.all()
        m.addAction(f"선택한 이미지 {len(many)}개를 이미지로 저장", lambda: win._safe(lambda: picsave.save(win, many)))
        m.addSeparator()
        return True
    if not (v.pic and v.pic.s == s):
        m.addAction("이미지 이동 및 크기 조절", lambda: win._safe(lambda: hold(win, s)))
    m.addMenu(_swaps(win, m, s))
    for t, deg in (("이미지를 오른쪽으로 90도 회전", 90), ("이미지를 왼쪽으로 90도 회전", -90)):
        m.addAction(t, lambda deg=deg: win._safe(lambda: (hold(win, s), turn(win, deg))))
    m.addAction("이미지 삭제", lambda: win._safe(lambda: (hold(win, s), remove(win))))
    m.addAction("이미지로 저장", lambda: win._safe(lambda: picsave.save(win, [s])))
    m.addAction("이미지 복사", lambda: win._safe(lambda: picsave.copy(win, s)))
    m.addSeparator()
    return True


def panel(win, lay):
    """Task panel for the selected picture."""
    v, pic = win.view, win.view.pic
    if pic.mates:
        lay.addWidget(label("Ctrl 키를 누른 채 클릭하면 이미지를 더 선택하거나 선택을 해제할 수 있습니다.", "sub", True))
        lay.addWidget(button("이미지로 저장", lambda: win._safe(lambda: picsave.save(win, pic.all()))))
        return lay.addStretch(1)
    if pic.why:
        lay.addWidget(label(pic.why, "sub", True))
    else:
        wide = length(1, 2000, pic.home.width() / MM)
        wait = QTimer(wide, singleShot=True, interval=700, timeout=lambda: win._safe(lambda: None))  # Wait until typing or clicking is over

        def size(mm):
            if v.pic is pic:
                k = mm * MM / pic.rect.width()
                pic.put(QRectF(pic.rect.x(), pic.rect.y(), pic.rect.width() * k, pic.rect.height() * k))
                wait.start()
        wide.valueChanged.connect(size)

        def live():
            if isValid(wide) and v.pic is pic:
                wide.blockSignals(True)
                wide.setValue(pic.rect.width() / MM)
                wide.blockSignals(False)
        pic.told = live
        f = QFormLayout()
        f.addRow("가로 크기", wide)
        lay.addLayout(f)
        lay.addWidget(label("드래그하거나 방향키를 눌러 이동하세요. 모서리를 드래그하면 크기가 조절되고, Shift를 누르면 비율이 고정되지 않습니다.", "sub", True))
        b = button("다른 이미지로 바꾸기")
        m = _swaps(win, b, pic.s)
        b.clicked.connect(lambda *_: _below(b, m))
        lay.addWidget(b)
        lay.addLayout(row(button("왼쪽으로 회전", lambda: win._safe(lambda: turn(win, -90))), button("오른쪽으로 회전", lambda: win._safe(lambda: turn(win, 90)))))
    lay.addLayout(row(button("이미지로 저장", lambda: win._safe(lambda: picsave.save(win, [pic.s]))), button("이미지 복사", lambda: win._safe(lambda: copy(win)))))
    lay.addWidget(button("삭제", win.delete))
    lay.addStretch(1)


class Bar(ShapeBar):
    """Tools that float above the selected picture."""

    def offer(self):
        v = self.view
        pic = v.pic if v.doc and v.isVisible() else None
        if not pic or self.down or pic.grip or pic.rect != pic.home or not pic.parentItem().isVisible():
            return self.hide()
        while self.lay.count():
            self.lay.takeAt(0).widget().deleteLater()
        icon = lambda k: theme.icon(k, theme.ON_INVERSE)
        if not pic.why and not pic.mates:
            b = self._add("바꾸기", icon("image"), None, True)
            m = _swaps(self.win, b, pic.s)
            b.clicked.connect(lambda: _below(b, m))
            self._add("왼쪽으로 회전", icon("turn_l"), lambda: turn(self.win, -90))
            self._add("오른쪽으로 회전", icon("turn_r"), lambda: turn(self.win, 90))
        self._add("이미지로 저장", icon("save"), lambda: picsave.save(self.win, pic.all()), True)
        if not pic.mates:
            self._add("이미지 복사", icon("copy"), lambda: copy(self.win))
            self._add("삭제", icon("trash"), self.win.delete, True)
        self.adjustSize()
        r, room = v.view_rect(pic.s.page, pic.rect.getCoords()), v.viewport().rect()
        if not r.intersects(room):
            return self.hide()
        y = r.top() - self.height() - 12
        if y < 4:
            y = min(r.bottom() + 12, room.height() - self.height() - 4)
        self.move(int(max(4, min(r.center().x() - self.width() / 2, room.width() - self.width() - 4))), int(max(4, y)))
        self.show()
        self.raise_()

    def eventFilter(self, w, e):
        if e.type() == QEvent.Resize and self.view.pic:
            self.hide()
            self.wait.start()
            return False
        return super().eventFilter(w, e)
