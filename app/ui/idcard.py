"""Choosing photos of identity cards for a copy at true size: loading, corners, covers and copying to other programs. The photos are held by the window that is open
and are never written to a file, the recent images or a draft."""
import io
import struct

from PySide6.QtCore import QMimeData, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QImage, QKeySequence, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QApplication, QFileDialog, QHBoxLayout, QSizePolicy, QSpinBox, QVBoxLayout, QWidget

from .. import convert, idcard
from ..engine import EditError
from . import theme
from .widgets import Dialog, ask, button, dropped_files, label, row, warn

SUFFIXES = {*convert.IMG, ".pdf"}
FILES = "이미지와 PDF (" + " ".join("*" + e for e in sorted(SUFFIXES)) + ")"
SIDES = "앞면", "뒷면"
UNSURE = "주민등록번호를 찾지 못해 뒷자리가 있을 만한 위치를 가렸습니다. 미리 보기에서 뒷자리가 모두 가려졌는지 확인하세요."


def image(im):
    im = im.convert("RGB")
    return QImage(im.tobytes(), im.width, im.height, im.width * 3, QImage.Format_RGB888).copy()


def pil(q):
    from PIL import Image
    q = q.convertToFormat(QImage.Format_RGBA8888)
    return Image.frombytes("RGBA", (q.width(), q.height()), bytes(q.constBits()), "raw", "RGBA", q.bytesPerLine())


def mime(im):
    """The picture for the clipboard, with its size in mm: as an image with its resolution, and as formatted text with the size written out. Windows is asked not to
    put it in the clipboard history or on other devices."""
    out, q = QMimeData(), image(im)
    for put in (q.setDotsPerMeterX, q.setDotsPerMeterY):
        put(round(idcard.DPI / .0254))
    out.setImageData(q)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=93, subsampling=0, dpi=(idcard.DPI, idcard.DPI))
    w, h = (round(n / idcard.DPI * 1440) for n in im.size)
    out.setData("text/rtf", (rf"{{\rtf1\ansi{{\pict\jpegblip\picw{im.width}\pich{im.height}\picwgoal{w}\pichgoal{h} " + buf.getvalue().hex() + "}}").encode())
    for name in ("CanIncludeInClipboardHistory", "CanUploadToCloudClipboard", "ExcludeClipboardContentFromMonitorProcessing"):
        out.setData(f'application/x-qt-windows-mime;value="{name}"', struct.pack("<I", 0))
    return out


class Photo(QWidget):
    """The photo with four corners to drag. The wheel zooms, dragging elsewhere moves the photo, and the arrow keys nudge the corner chosen last."""
    moved = Signal()

    def __init__(self, card):
        super().__init__()
        self.card, self.scale, self.off, self.held, self.last, self.from_ = card, 1., QPointF(), None, 0, None
        self.setMinimumSize(300, 260)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.setAccessibleName("신분증 사진")
        self.setToolTip("파란색 점을 드래그해 신분증의 네 모서리에 맞추세요. 마우스 휠로 확대하고, 선택한 점은 방향키로 조금씩 옮길 수 있습니다.")
        self.load()

    def load(self):
        self.px, self.scale, self.off = QPixmap.fromImage(image(self.card.photo)), 1., QPointF()
        self.update()

    def _place(self):
        """(pixels of the widget per pixel of the photo, where the photo's top left is)"""
        w, h = self.card.photo.size
        z = min((self.width() - 40) / w, (self.height() - 40) / h) * self.scale
        return z, QPointF((self.width() - w * z) / 2, (self.height() - h * z) / 2) + self.off

    def corners(self):
        z, at = self._place()
        return [QPointF(x * z, y * z) + at for x, y in self.card.quad]

    def zoom(self, by, at=None):
        at = QPointF(at if at is not None else self.rect().center())
        z, p = self._place()
        self.scale = max(1., min(12., self.scale * by))
        z2, q = self._place()
        self.off = self.off + at - (at - p) * (z2 / z) - q if self.scale > 1 else QPointF()
        self.update()

    def wheelEvent(self, e):
        self.zoom(1.2 if e.angleDelta().y() > 0 else 1 / 1.2, e.position())
        e.accept()

    def _near(self, p):
        ds = [(c - p).manhattanLength() for c in self.corners()]
        i = ds.index(min(ds))
        return i if ds[i] < 26 else None

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.held, self.from_ = self._near(e.position()), e.position()
            self.last = self.held if self.held is not None else self.last
            self.update()

    def mouseMoveEvent(self, e):
        p = e.position()
        if self.from_ is None:
            return self.setCursor(Qt.CrossCursor if self._near(p) is not None else Qt.ArrowCursor)
        d, self.from_ = p - self.from_, p
        if self.held is None:
            if self.scale > 1:
                self.off += d
                self.update()
        else:
            z, _ = self._place()
            self.nudge(self.held, d.x() / z, d.y() / z)

    def mouseReleaseEvent(self, e):
        self.held = self.from_ = None
        self.update()

    def nudge(self, i, dx, dy):
        """Moves a corner, a little beyond the photo too for a card that was cut off. The four corners stay in order around the card."""
        (w, h), q = self.card.photo.size, list(self.card.quad)
        q[i] = min(1.1 * w, max(-.1 * w, q[i][0] + dx)), min(1.1 * h, max(-.1 * h, q[i][1] + dy))
        turns = [(b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]) for a, b, c in zip(q, q[1:] + q[:1], q[2:] + q[:2])]
        if min(turns) > 100:
            self.card.quad = q
            self.moved.emit()
            self.update()

    def keyPressEvent(self, e):
        way = {Qt.Key_Left: (-1, 0), Qt.Key_Right: (1, 0), Qt.Key_Up: (0, -1), Qt.Key_Down: (0, 1)}.get(e.key())
        if not way:
            return super().keyPressEvent(e)
        k = 10 if e.modifiers() & Qt.ShiftModifier else 1
        self.nudge(self.last, way[0] * k, way[1] * k)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        p.fillRect(self.rect(), QColor(theme.CANVAS))
        z, at = self._place()
        w, h = self.card.photo.size
        p.drawPixmap(QRectF(at.x(), at.y(), w * z, h * z), self.px, QRectF(self.px.rect()))
        cs, blue = self.corners(), QColor(theme.ACCENT)
        shade = QPainterPath()
        shade.addRect(QRectF(self.rect()))
        inner = QPainterPath()
        inner.addPolygon(QPolygonF(cs + cs[:1]))
        p.fillPath(shade.subtracted(inner), QColor(0, 0, 0, 90))
        p.setPen(QPen(blue, 2))
        p.drawPolygon(QPolygonF(cs))
        for i, c in enumerate(cs):
            p.setPen(QPen(Qt.white, 2))
            p.setBrush(blue)
            p.drawEllipse(c, 8, 8) if i != self.held else None
        if self.held is not None:  # The finger or pointer hides the corner, so show it enlarged in the far corner of the view
            c, r = cs[self.held], 62
            to = QPointF(r + 12 if c.x() > self.width() / 2 else self.width() - r - 12, r + 12)
            x, y = self.card.quad[self.held]
            part = r / max(z * 3, 1.5)
            ring = QPainterPath()
            ring.addEllipse(to, r, r)
            p.save()
            p.setClipPath(ring)
            p.fillRect(ring.boundingRect(), QColor(theme.CANVAS))
            p.drawPixmap(QRectF(to.x() - r, to.y() - r, 2 * r, 2 * r), self.px, QRectF(x - part, y - part, 2 * part, 2 * part))
            p.restore()
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(blue, 2))
            p.drawEllipse(to, r, r)
            p.drawLine(to - QPointF(12, 0), to + QPointF(12, 0))
            p.drawLine(to - QPointF(0, 12), to + QPointF(0, 12))


class Result(QWidget):
    """The straightened card with the parts to cover, which can be moved and resized."""
    changed = Signal()

    def __init__(self, card, size, number):
        super().__init__()
        self.card, self.size_mm, self.number, self.at, self.from_, self.grow = card, size, number, None, None, False
        self.setMinimumSize(300, 200)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName("보정 결과")
        self.setToolTip("가릴 영역을 드래그해 옮기고 오른쪽 아래 점을 드래그해 크기를 바꾸세요. Delete 키를 누르면 삭제됩니다.")
        self.redraw()

    def redraw(self):
        self.px = QPixmap.fromImage(image(idcard.flat(self.card, self.size_mm, 200)))
        self.update()

    def rects(self):
        """Parts to cover. The first is the registration number, if it is to be covered."""
        return ([self.card.number or self.number] if self.number else []) + list(self.card.covers)

    def _set(self, i, r):
        if self.number and i == 0:
            self.card.number = r
        else:
            self.card.covers[i - bool(self.number)] = r
        self.changed.emit()
        self.update()

    def _area(self):
        w, h = self.px.width(), self.px.height()
        z = min((self.width() - 16) / w, (self.height() - 16) / h)
        return QRectF((self.width() - w * z) / 2, (self.height() - h * z) / 2, w * z, h * z)

    def _box(self, r):
        a = self._area()
        return QRectF(a.x() + r[0] * a.width(), a.y() + r[1] * a.height(), (r[2] - r[0]) * a.width(), (r[3] - r[1]) * a.height())

    def add(self):
        self.card.covers.append((.35, .4, .65, .55))
        self.at = len(self.rects()) - 1
        self.changed.emit()
        self.update()

    def delete(self):
        if self.at is not None and self.at >= bool(self.number):
            self.card.covers.pop(self.at - bool(self.number))
            self.at = None
            self.changed.emit()
            self.update()

    def mousePressEvent(self, e):
        self.at, self.from_ = None, None
        for i, r in reversed(list(enumerate(self.rects()))):
            b = self._box(r)
            self.grow = (b.bottomRight() - e.position()).manhattanLength() < 16
            if self.grow or b.adjusted(-3, -3, 3, 3).contains(e.position()):
                self.at, self.from_ = i, (e.position(), r)
                break
        self.changed.emit()
        self.update()

    def mouseMoveEvent(self, e):
        if self.from_:
            (p, (x0, y0, x1, y1)), a = self.from_, self._area()
            dx, dy = (e.position().x() - p.x()) / a.width(), (e.position().y() - p.y()) / a.height()
            if self.grow:
                self._set(self.at, (x0, y0, min(1, max(x0 + .02, x1 + dx)), min(1, max(y0 + .02, y1 + dy))))
            else:
                dx, dy = min(1 - x1, max(-x0, dx)), min(1 - y1, max(-y0, dy))
                self._set(self.at, (x0 + dx, y0 + dy, x1 + dx, y1 + dy))

    def mouseReleaseEvent(self, e):
        self.from_ = None

    def keyPressEvent(self, e):
        way = {Qt.Key_Left: (-1, 0), Qt.Key_Right: (1, 0), Qt.Key_Up: (0, -1), Qt.Key_Down: (0, 1)}.get(e.key())
        if e.key() == Qt.Key_Delete:
            self.delete()
        elif way and self.at is not None:
            x0, y0, x1, y1 = self.rects()[self.at]
            dx, dy = min(1 - x1, max(-x0, way[0] * .005)), min(1 - y1, max(-y0, way[1] * .005))
            self._set(self.at, (x0 + dx, y0 + dy, x1 + dx, y1 + dy))
        else:
            super().keyPressEvent(e)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        a = self._area()
        clip = QPainterPath()
        round_ = idcard.RADIUS / min(self.size_mm) * min(a.width(), a.height()) if idcard.rounded(self.size_mm) else 0
        clip.addRoundedRect(a, round_, round_)
        p.save()
        p.setClipPath(clip)
        p.drawPixmap(a, self.px, QRectF(self.px.rect()))
        for r in self.rects():
            p.fillRect(self._box(r), QColor(40, 40, 40))
        p.restore()
        p.setPen(QPen(QColor(theme.LINE), 1))
        p.drawPath(clip)
        for i, r in enumerate(self.rects()):
            if i == self.at:
                p.setPen(QPen(QColor(theme.ACCENT), 2))
                p.drawRect(self._box(r))
                p.setBrush(QColor(theme.ACCENT))
                p.drawEllipse(self._box(r).bottomRight(), 5, 5)
                p.setBrush(Qt.NoBrush)


class Edit(Dialog):
    """Window for correcting the corners, turning the card and choosing what to cover."""

    def __init__(self, parent, card, size, number, front, src=None, pages=1):
        super().__init__(parent)
        self.setWindowTitle(f"신분증 {SIDES[not front]} 조정")
        self.card, self.size_mm, self.number, self.src = card, size, number, src
        theme.fit(self, 1080, 680)
        self.photo, self.result = Photo(card), Result(card, size, number)
        self.photo.moved.connect(self._moved)
        self.result.changed.connect(self._state)
        self.result.changed.connect(self._keep)
        self._keep()
        self.said = label("", "sub", True)
        self.page = QSpinBox(minimum=1, maximum=pages, prefix="페이지 ", suffix=f" / {pages}")
        self.page.setVisible(pages > 1)
        self.page.valueChanged.connect(self._page)
        self.del_btn = button("선택한 영역 삭제", self.result.delete)
        left, right = QVBoxLayout(), QVBoxLayout()
        left.addWidget(self.photo, 1)
        left.addLayout(row(button("90도 회전", self._turn, icon="turn_r"), button("모서리 자동 맞춤", self._find, tip="사진에서 신분증의 네 모서리를 다시 찾습니다"), self.page, None,
                           button("", lambda: self.photo.zoom(1 / 1.25), "nav", "minus", "축소 (마우스 휠)"), button("", lambda: self.photo.zoom(1.25), "nav", "plus", "확대 (마우스 휠)")))
        right.addWidget(label("보정 결과"))
        right.addWidget(self.result, 1)
        right.addLayout(row(button("가릴 영역 추가", self.result.add, tip="인쇄하지 않을 정보를 가립니다"), self.del_btn, None))
        right.addWidget(self.said)
        right.addLayout(row(None, button("취소", self.reject), button("적용", self.accept, "main")))
        lay = QHBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(18)
        lay.addLayout(left, 3)
        lay.addLayout(right, 2)
        self._state()

    def _state(self):
        self.del_btn.setEnabled(self.result.at is not None and self.result.at >= bool(self.number))
        lines = [] if self.card.found else ["신분증의 모서리를 자동으로 찾지 못했습니다. 파란색 점을 드래그해 네 모서리에 맞추세요."]
        if self.number and not self.card.number:
            lines.append("주민등록번호를 찾지 못했습니다. 검은색 영역을 뒷자리 위로 옮기세요.")
        self.said.setText("\n".join(lines or ["제출에 필요하지 않은 정보는 가리세요."]))

    def _keep(self):
        """Remember what the covers lie on. When the corners move, the covers stay over it."""
        self.was = list(self.card.quad), self.card.number, list(self.card.covers)

    def _moved(self):
        idcard.follow(self.card, self.was)
        self.result.redraw()

    def _again(self):
        self._keep()
        self.photo.load()
        self.result.redraw()
        self._state()

    def _turn(self):
        idcard.turn(self.card)
        self._again()

    def _find(self):
        with busy():
            self.card.quad, self.card.found = idcard.find(self.card.photo, max(self.size_mm) / min(self.size_mm))
            idcard.follow(self.card, self.was)
            if self.number and self.card.found and not self.card.number:
                idcard.seek_number(self.card, self.size_mm)
        self._again()

    def _page(self, n):
        try:
            with busy():
                self.card.photo = idcard.opened(self.src, n - 1)[0]
                fresh(self.card, self.size_mm, bool(self.number))
        except EditError as e:
            warn(self, str(e))
        self._again()


class busy:
    def __enter__(self):
        QGuiApplication.setOverrideCursor(Qt.WaitCursor)

    def __exit__(self, *_):
        QGuiApplication.restoreOverrideCursor()


def fresh(card, size, number):
    """Finds the corners, lays the card the way it is read and finds the registration number."""
    card.quad, card.found = idcard.find(card.photo, max(size) / min(size))
    card.number, card.covers, card.sought = None, [], False
    if size[0] > size[1] and card.found and not idcard.lies(card):
        idcard.turn(card)
    if card.found and not (number and idcard.seek_number(card, size)):
        idcard.seek_way(card, size)


class Slot(QWidget):
    """One side of a card: click to load a photo, or to adjust the one that is there. Files and pictures can be dropped or pasted."""

    def __init__(self, panel, person, front):
        super().__init__()
        self.panel, self.person, self.front, self.over = panel, person, front, False
        self.setFixedHeight(104)
        self.setMinimumWidth(120)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setContextMenuPolicy(Qt.NoContextMenu)
        self.px = None
        self.show_card()

    @property
    def card(self):
        return self.person.front if self.front else self.person.back

    def put(self, card):
        setattr(self.person, "front" if self.front else "back", card)
        self.show_card()
        self.panel.touched()

    def show_card(self):
        side = SIDES[not self.front]
        self.setAccessibleName(f"신분증 {side}")
        self.setToolTip("클릭하면 모서리와 가릴 영역을 조정할 수 있습니다" if self.card else "클릭해 파일을 선택하거나 파일을 끌어다 놓으세요. 복사한 이미지는 Ctrl+V로 붙여넣을 수 있습니다.")
        self.px = None
        if self.card:
            try:
                self.px = QPixmap.fromImage(image(self.panel.printed(self.card, self.front)).scaled(480, 200, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            except EditError:  # The typed size cannot be used. The preview says why
                pass
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if self.px:
            z = min((r.width() - 12) / self.px.width(), (r.height() - 12) / self.px.height())
            w, h = self.px.width() * z, self.px.height() * z
            p.drawPixmap(QRectF(r.center().x() - w / 2, r.center().y() - h / 2, w, h), self.px, QRectF(self.px.rect()))
        else:
            p.setPen(QColor(theme.SUB))
            p.drawText(r, Qt.AlignCenter | Qt.TextWordWrap, f"{SIDES[not self.front]} 불러오기" + ("" if self.front else "\n(선택)"))
        p.setPen(QPen(QColor(theme.ACCENT if self.over or self.hasFocus() else theme.LINE), 1.5 if self.over or self.hasFocus() else 1, Qt.SolidLine if self.px else Qt.DashLine))
        p.drawRoundedRect(r, 6, 6)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.click()

    def keyPressEvent(self, e):
        if e.matches(QKeySequence.Paste):
            self.paste()
        elif e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.click()
        elif e.key() == Qt.Key_Delete and self.card:
            self.put(None)
        else:
            super().keyPressEvent(e)

    def focusInEvent(self, e):
        self.panel.now = self
        self.update()
        super().focusInEvent(e)

    def focusOutEvent(self, e):
        self.update()
        super().focusOutEvent(e)

    def dragEnterEvent(self, e):
        m = e.mimeData()
        if m.hasUrls() or m.hasImage():
            self.over = True
            self.update()
            e.acceptProposedAction()

    def dragLeaveEvent(self, e):
        self.over = False
        self.update()

    def dropEvent(self, e):
        self.over = False
        self.update()
        if fs := dropped_files(e) if e.mimeData().hasUrls() else []:
            self.panel.load_files(self, fs)
        elif e.mimeData().hasImage():
            e.acceptProposedAction()
            self.panel.load(self, pil(QImage(e.mimeData().imageData())))

    def click(self):
        if self.card:
            self.panel.adjust(self)
        else:
            self.panel.choose(self)

    def paste(self):
        m = QApplication.clipboard().mimeData()
        fs = [u.toLocalFile() for u in m.urls() if u.isLocalFile()] if m is not None and m.hasUrls() else []
        if fs:
            self.panel.load_files(self, fs)
        elif m is not None and m.hasImage():
            self.panel.load(self, pil(QApplication.clipboard().image()))
        else:
            warn(self, "클립보드에 이미지가 없습니다.")


class Cards(QWidget):
    """Photos of the cards of one or more people. people is the list the document is made from."""
    changed = Signal()

    def __init__(self, people, values, store):
        """values gives what is typed in the form now."""
        super().__init__()
        self.people, self.values, self.store, self.now, self.slots, self.look = people, values, store, None, [], None
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 6)
        self.lay.setSpacing(8)
        self.lay.addWidget(label("불러온 이미지는 PDF로 저장할 때까지만 메모리에 두고 이 PC에 따로 저장하지 않습니다. 제출에 필요하지 않은 정보는 가리세요.", "sub", True))
        self.rows = QVBoxLayout()
        self.rows.setSpacing(8)
        self.lay.addLayout(self.rows)
        self.lay.addLayout(row(button("사람 추가", self.add, tip="다른 사람의 신분증을 넣을 페이지를 추가합니다"), None))
        self.build()

    def build(self):
        while self.rows.count():
            w = self.rows.takeAt(0).widget()
            w.hide()
            w.deleteLater()
        if not self.people:
            self.people.append(idcard.Person())
        self.slots, self.now = [], None
        for n, p in enumerate(self.people):
            box = QWidget()
            lay = QVBoxLayout(box)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(6)
            two = [Slot(self, p, True), Slot(self, p, False)]
            self.slots += two
            lay.addLayout(row(*two))
            more = [button("붙여넣기", lambda two=two: (self.now if self.now in two else two[0] if not two[0].card else two[1]).paste(), tip="복사한 이미지를 선택한 면에 붙여넣습니다. 선택한 면이 없으면 비어 있는 면에 붙여넣습니다."),
                    button("이미지로 복사", lambda p=p: self.copy(p), tip="한글이나 Word에 붙여넣을 수 있도록 실제 크기의 이미지로 복사합니다"),
                    button("이미지 삭제", lambda n=n: self.remove(n))]
            lay.addLayout(row(*([label(f"{n + 1}번째 사람", "sub")] if len(self.people) > 1 else []), *more, None))
            self.rows.addWidget(box)

    def size(self):
        from ..pieces import size
        form, v = self.values()
        return size(form, v)

    def printed(self, card, front):
        return idcard.printed(card, self.values()[1], self.size(), front)

    def refresh(self):
        """Redraws the cards if the kind, size or look was changed in the form."""
        look = [self.values()[1].get(k) for k in ("크기", "가로", "세로", "번호 가리기", "색상", "그림자 보정")]
        if look != self.look:
            self.look = look
            for s in self.slots:  # A photo loaded when no number was to be covered has not been searched for one yet
                if s.card and s.card.found and not s.card.number and not s.card.sought and self._number(s.front):
                    try:
                        with busy():
                            idcard.seek_number(s.card, self.size())
                    except EditError:  # The typed size cannot be used
                        pass
                s.show_card()

    def touched(self):
        self.changed.emit()

    def add(self):
        self.people.append(idcard.Person())
        self.build()
        self.changed.emit()
        self.slots[-2].setFocus()

    def remove(self, n):
        self.people.pop(n)
        self.build()
        self.changed.emit()

    def choose(self, slot):
        path, _ = QFileDialog.getOpenFileName(self, f"신분증 {SIDES[not slot.front]} 불러오기", self.store.get("open_dir", ""), FILES)
        if path:
            self.load(slot, path)

    def load_files(self, slot, fs):
        """The first file goes into this side and a second one into the other side if that is empty."""
        from pathlib import Path
        good = [f for f in fs if Path(f).suffix.lower() in SUFFIXES]
        if not good:
            return warn(self, "JPG, PNG, HEIC 같은 이미지 파일이나 PDF를 불러오세요.")
        self.load(slot, good[0])
        other = next(s for s in self.slots if s.person is slot.person and s is not slot)
        if len(good) > 1 and not other.card:
            self.load(other, good[1])

    def _number(self, front):
        kind = idcard.kind_of(self.values()[1])
        return idcard.USUAL[kind] if front and kind and self.values()[1].get("번호 가리기") != "가리지 않기" else None

    def load(self, slot, src):
        try:
            size = self.size()
            with busy():
                photo, pages = idcard.opened(src)
                card = idcard.Card(photo, [])
                fresh(card, size, bool(self._number(slot.front)))
        except (EditError, OSError) as e:
            return warn(self, str(e) if isinstance(e, EditError) else "이미지 파일을 읽지 못했습니다.")
        self._edit(slot, card, size, src, pages)

    def adjust(self, slot):
        import dataclasses
        try:
            size = self.size()
        except EditError as e:
            return warn(self, str(e))
        self._edit(slot, dataclasses.replace(slot.card, covers=list(slot.card.covers), baked={}), size)

    def _edit(self, slot, card, size, src=None, pages=1):
        d = Edit(self, card, size, self._number(slot.front), slot.front, src, pages)
        ok = d.exec()
        d.deleteLater()
        if ok:
            slot.put(card)

    def copy(self, person):
        if not (person.front or person.back):
            return warn(self, "복사할 이미지가 없습니다. 신분증 사진을 먼저 불러오세요.")
        if person.front and not person.front.number and self._number(True) and not ask(self, UNSURE.replace("미리 보기에서 ", ""), "복사"):
            return
        try:
            im = idcard.together(person, self.values()[1], self.size())
        except EditError as e:
            return warn(self, str(e))
        QApplication.clipboard().setMimeData(mime(im))
