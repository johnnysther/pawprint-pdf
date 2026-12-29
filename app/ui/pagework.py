"""Delete blank pages and Match page sizes from the Page menu. Called when the menu item is chosen."""
import dataclasses

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QAbstractItemView, QComboBox, QFormLayout, QListWidget, QListWidgetItem

from .. import blankpages, ops, pagesize
from ..engine import MM
from . import theme
from .tools import Box, page_span
from .length import sides
from .view import GONE
from .widgets import button, label, row


# ---------- Delete blank pages ----------
class Blanks(Box):
    """Show the blank pages found and choose which to delete."""
    LOOK = QSize(132, 176)

    def __init__(self, parent, found, total):
        """found is {page: (whether certain, JPG)}, total is the number of pages in the document."""
        super().__init__(parent, "빈 페이지 삭제", "삭제", width=700)
        self.total, doubt = total, sum(not sure for sure, _ in found.values())
        self.body.addWidget(label(f"빈 페이지 {len(found)}개를 찾았습니다. 삭제하지 않을 페이지는 선택을 해제하세요." if doubt < len(found)
                                  else f"비어 있는 것으로 보이는 페이지가 {len(found)}개 있습니다. 삭제할 페이지를 선택하세요.", wrap=True))
        if doubt:
            self.body.addWidget(label("'확인 필요'로 표시된 페이지는 흐린 내용이나 보이지 않는 내용이 있을 수 있어 선택하지 않았습니다.", "sub", True))
        self.list = t = QListWidget()
        t.setAccessibleName("빈 페이지")
        t.setViewMode(QListWidget.IconMode)
        t.setMovement(QListWidget.Static)
        t.setResizeMode(QListWidget.Adjust)
        t.setSelectionMode(QAbstractItemView.SingleSelection)
        t.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        t.setUniformItemSizes(True)
        t.setIconSize(self.LOOK)
        t.setGridSize(self.LOOK + QSize(28, 44))
        t.setMinimumHeight(self.LOOK.height() + 60 if len(found) < 5 else 2 * self.LOOK.height() + 110)
        for n, (sure, jpg) in found.items():
            it = QListWidgetItem(QIcon(self._look(jpg)), f"{n + 1}페이지" + ("" if sure else " (확인 필요)"))
            it.setData(Qt.UserRole, n)
            it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if sure else Qt.Unchecked)
            t.addItem(it)
        self.was = None
        t.itemPressed.connect(lambda it: setattr(self, "was", (it, it.checkState())))
        t.itemClicked.connect(self._flip)
        t.itemChanged.connect(self._count)
        self.told = label("", "sub", True)
        self.body.addLayout(row(button("모두 선택", lambda: self._all(True)), button("모두 해제", lambda: self._all(False)), None))
        self.body.addWidget(t, 1)
        self.body.addWidget(self.told)
        self._count()

    def _look(self, jpg):
        """Draw a border so that even a white page stands out from the background."""
        r, box = self.devicePixelRatioF(), self.LOOK
        pm, im = QPixmap(box * r), QPixmap()
        pm.setDevicePixelRatio(r)
        pm.fill(Qt.transparent)
        im.loadFromData(jpg)
        size = im.size().scaled(box - QSize(4, 4), Qt.KeepAspectRatio)
        at = QRect((box.width() - size.width()) // 2, (box.height() - size.height()) // 2, size.width(), size.height())
        p = QPainter(pm)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawPixmap(at, im)
        p.setPen(QColor(theme.FAINT))
        p.drawRect(at)
        p.end()
        return pm

    def _flip(self, it):
        """Clicking the image, not only the checkbox, also toggles the selection."""
        if self.was and self.was[0] is it and self.was[1] == it.checkState():
            it.setCheckState(Qt.Unchecked if it.checkState() == Qt.Checked else Qt.Checked)
        self.was = None

    def _all(self, on):
        self.list.blockSignals(True)  # recounting after every single change would stall for a long time on documents with many pages
        for i in range(self.list.count()):
            self.list.item(i).setCheckState(Qt.Checked if on else Qt.Unchecked)
        self.list.blockSignals(False)
        self.list.viewport().update()
        self._count()

    def picked(self):
        """Pages to delete. If every page is selected, the first page is left out."""
        ps = [it.data(Qt.UserRole) for i in range(self.list.count()) for it in [self.list.item(i)] if it.checkState() == Qt.Checked]
        return ps[1:] if len(ps) == self.total else ps

    def _count(self, *_):
        n, on = len(self.picked()), sum(self.list.item(i).checkState() == Qt.Checked for i in range(self.list.count()))
        self.yes.setText(f"페이지 {n}개 삭제" if n else "삭제")
        self.yes.setEnabled(n > 0)
        self.told.setText("문서에는 한 페이지 이상 있어야 하므로 1페이지는 삭제하지 않습니다." if on > n else "")


def blanks(win):
    d, n = win.doc, len(win.view.pages)
    keep = {i.page for i in d.items} | {p for p, bs in d.extra.items() if any(b.kind != GONE for b in bs)} | {b.page for b in d.strays.values()}
    keep |= {int(p) for g in d.draft for p in [g.split(":")[0]] if p.isdigit()}  # pages that have items or fields
    data = d.data
    found = win.job("빈 페이지를 찾는 중입니다.", lambda step: blankpages.find(data, step, keep, True), True)
    if found is None:
        return
    if not found:
        return win.say("빈 페이지가 없습니다.")
    b = Blanks(win, found, n)
    if not b.exec():
        return
    ps = b.picked()
    now = win.view.current()
    win._reorder([i for i in range(n) if i not in ps], f"빈 페이지 {len(ps)}개를 삭제했습니다.")
    win.turn(lambda: win.view.go(min(now - sum(p < now for p in ps), len(win.view.pages) - 1)))


# ---------- Match page sizes ----------
class Fit(Box):
    WAYS = ("각 페이지의 방향 유지", pagesize.KEEP), ("모두 세로", pagesize.TALL), ("모두 가로", pagesize.WIDE)

    def __init__(self, parent, sizes, picked):
        """sizes is the visible (width, height) of each page, and picked is the pages selected in the list."""
        super().__init__(parent, "페이지 크기 맞추기", "적용", "내용의 비율을 유지하면서 페이지 가운데에 맞춥니다.", 460)
        self.sizes, n = sizes, len(sizes)
        self.size, self.way, self.which = QComboBox(), QComboBox(), QComboBox()
        a, b = sorted(sizes[0])
        self.size.addItem(f"첫 페이지와 같게 ({sides(a / MM, b / MM)})", sizes[0])
        for name, w, h in pagesize.SIZES:
            self.size.addItem(f"{name} ({sides(w, h, False)})", (w * MM, h * MM))
        for t, k in self.WAYS:
            self.way.addItem(t, k)
        for t, ps in (("모든 페이지", list(range(n))), (f"선택한 페이지 {len(picked)}개", picked), ("홀수 페이지", list(range(0, n, 2))), ("짝수 페이지", list(range(1, n, 2)))):
            if ps:
                self.which.addItem(t, ps)
        if len(picked) > 1:  # if opened with multiple pages selected, apply to those pages
            self.which.setCurrentIndex(1)
        f = QFormLayout()
        for t, w in (("페이지 크기", self.size), ("방향", self.way), ("적용할 페이지", self.which)):
            f.addRow(t, w)
            w.currentIndexChanged.connect(self._show)
        self.body.addLayout(f)
        self.told = label("", "sub", True)
        self.body.addWidget(self.told)
        self._show()

    def plan(self):
        """{page to resize: new size}"""
        return pagesize.plan(self.sizes, self.size.currentData(), self.way.currentData(), self.which.currentData())

    def _show(self, *_):
        ps = [*self.plan()]
        self.told.setText(f"크기가 변경되는 페이지: {page_span([p + 1 for p in ps])} ({len(ps)}개)" if ps else "선택한 페이지의 크기가 이미 같습니다.")
        self.yes.setEnabled(bool(ps))


class _Stopped(Exception):
    pass


def resize(win):
    v, d, picked = win.view, win.doc, win.picked_pages()
    sizes = [(p.w, p.h) for p in v.pages]
    b = Fit(win, sizes, picked)
    if not b.exec():
        return
    todo, flat, kept = b.plan(), [], []
    if not win._bake_ok([*todo]):
        return

    def make(data):
        out = win.job("페이지 크기를 변경하는 중입니다.", lambda step: pagesize.fit(data, todo, step), True)
        if out is None:
            raise _Stopped
        flat.extend(sorted(ops.flat(out) - ops.flat(data)))
        return out

    def move(n, x):
        by = lambda r: pagesize.moved(r, sizes[n], todo[n]) + tuple(r[4:])
        return dataclasses.replace(x, rect=by(x.rect), parts=[by(p) for p in x.parts], size=x.size * pagesize.spot(sizes[n], todo[n])[0])
    n = v.current()
    while todo:
        ps = [*todo]
        try:
            win._reform(ps, make, move)
            break
        except _Stopped:
            return
        except pagesize.Changed as e:  # leave out the pages whose appearance would change and try again
            kept += e.pages
            todo = {k: to for k, to in todo.items() if k not in e.pages}
    kept = f"{page_span([k + 1 for k in sorted(kept)])}페이지는 내용의 모양이 달라질 수 있어 크기를 변경하지 않았습니다." if kept else ""
    if not todo:
        return win.say(kept)
    v.go(n)
    win._select(picked)
    more = f" 잘린 내용이 파일에 남지 않도록 {page_span([k + 1 for k in flat])}페이지를 이미지로 변환했습니다." if flat else ""
    more += " 측정하려면 축척을 다시 설정하세요." if d.scale not in (None, 1) else ""
    win.say((f"{ps[0] + 1}페이지의 크기를 변경했습니다." if len(ps) == 1 else f"페이지 {len(ps)}개의 크기를 변경했습니다.") + win._fixed() + more + (f" {kept}" if kept else ""), "실행 취소", win.undo)
