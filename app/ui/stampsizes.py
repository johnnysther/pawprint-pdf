"""Buttons with the usual sizes of stamps and signatures, shown beside the box for the size. Loaded when the size of an image is chosen."""
from PySide6.QtWidgets import QVBoxLayout, QWidget

from .. import stampsize
from .length import said
from .widgets import button, label, row

RULE = "등기소에 등록하는 법인 인감은 10 mm보다 크고 가로세로 24 mm 안에 들어가야 합니다."


class Sizes(QWidget):
    def __init__(self, pick, wide=False):
        """pick receives the chosen width (mm). With wide, the names go beside the buttons instead of above them."""
        super().__init__()
        self.pick, self.wide, self.grid, self.taken = pick, wide, None, ""
        self.rule, self.rest = label(RULE, "sub", True), button("다른 크기 보기", lambda: self._fill(True), "plain")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        lay.addWidget(label("자주 쓰는 크기", "sub"))
        self.room = QVBoxLayout()
        lay.addLayout(self.room)
        lay.addWidget(self.rule)
        lay.addWidget(self.rest)

    def look(self, png, name="", stamp=True):
        """Offer the sizes for this picture. A photo is not offered any. Call it once this is in a window, or it would open as a window of its own."""
        self.show_kinds(*stampsize.guess(png, name, stamp), stamp)

    def show_kinds(self, kinds, mm, stamp=True):
        self.setVisible(bool(kinds or stamp))
        self.kinds, self.mm = kinds, mm
        self._fill(not kinds)

    def _fill(self, every):
        if self.grid:
            self.room.removeWidget(self.grid)
            self.grid.hide()
            self.grid.deleteLater()  # it may be the click in it that got us here
        self.grid = QWidget()
        g = QVBoxLayout(self.grid)
        g.setContentsMargins(0, 0, 0, 0)
        g.setSpacing(3)
        kinds = [*self.kinds, *(k for k in stampsize.kinds() if every and k not in self.kinds and not (self.wide and k == "sign"))]
        for k in kinds:
            (name, sizes), bs = stampsize.kinds()[k], []
            head = label(name)
            for v in sizes:
                likely = k == kinds[0] and v == self.mm
                b = button(f"{said(v)} (추천)" if likely else said(v), lambda v=v, k=k: self._take(v, k), tip=f"{name} {said(v)}")
                b.setAccessibleName(f"{name} {said(v)}")
                bs.append(b)
            if self.wide:
                head.setFixedWidth(max([120, *(label(stampsize.kinds()[x][0]).sizeHint().width() + 8 for x in kinds)]))
                g.addLayout(row(head, *bs, None, gap=4))
            else:
                g.addWidget(head)
                g.addLayout(row(*bs, None, gap=4))
        self.room.addWidget(self.grid)
        self.rest.setVisible(not every)
        self.rule.setVisible(bool(self.kinds) and self.kinds[0] == "corp")

    def _take(self, v, kind):
        self.taken = kind
        self.rule.setVisible(kind == "corp")
        self.pick(v)
