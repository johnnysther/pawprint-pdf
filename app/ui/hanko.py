"""Stamps as used in Japan and China, offered by the Japanese and Chinese programs instead of the Korean ones. Names of kinds are written in the language itself, so they
are not looked up.

A company's stamp in China may only be made by registered engravers, so only name stamps are offered there."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QComboBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QVBoxLayout

from .. import lang
from ..engine import EditError
from ..lang import raw, tr
from .length import length, said
from .stampmaker import INK, LINES, draw, letters, png
from .tools import Box
from .widgets import button, label, row

# Outline, what usually follows the name, whether it takes the company name, usual sizes in mm with the first one filled in
KINDS = {
    "ja": {"認印（個人・名字）": ("round", "", False, (10.5, 12)), "実印（個人・氏名）": ("round", "", False, (15, 13.5, 16.5, 18)), "角印（会社）": ("square", "之印", True, (21, 24)),
           "代表者印（会社）": ("ring", "", True, (18, 21)), "銀行印（会社）": ("ring", "", True, (16.5, 18))},
    "zh": {"姓名章（方形）": ("square", "印", False, (18, 16, 20, 22)), "姓名章（圆形）": ("round", "印", False, (18, 16, 20)), "姓名章（椭圆形）": ("oval", "", False, (18, 15, 20))}}
ENDS = {"ja": {"なし": "", "印": "印", "之印": "之印"}, "zh": {"不加": "", "印": "印", "之印": "之印"}}
MIDDLE = {"代表者印（会社）": "代表取締役印", "銀行印（会社）": "銀行之印"}
NOTE = {"ja": "", "zh": "公司公章须由公安机关备案的刻章单位制作，因此这里只能制作姓名章。使用公司公章时，请将实物印章盖在白纸上，拍照后添加。"}
FACES = {"ja": ("HG正楷書体-PRO", "HG行書体", "Yu Mincho Demibold", "Yu Mincho", "MS Mincho", "Yu Gothic"), "zh": ("STLiti", "LiSu", "KaiTi", "STKaiti", "SimSun", "Microsoft YaHei")}


class Hanko(Box):
    def __init__(self, parent, store, names=()):
        """names is whichever of (name, company name) are registered."""
        super().__init__(parent, "도장 만들기", "도장 만들기", "이름이나 회사명으로 도장 이미지를 만듭니다. 만든 도장은 '최근 이미지'에 추가됩니다.", 620)
        self.names, self.kinds = (*names, "", "")[:2], KINDS[lang.now]
        self.kind, self.name, self.inner, self.seal = QComboBox(), QLineEdit(self.names[0], maxLength=60), QLineEdit(maxLength=9), QComboBox()
        self.way, self.line, self.ink, self.mm, self.look = QComboBox(), QComboBox(), QComboBox(), length(2, 400), QLabel(alignment=Qt.AlignCenter)
        for box, rows in (self.kind, self.kinds), (self.seal, ENDS[lang.now]), (self.way, {"세로로 (오른쪽부터)": True, "가로로 (왼쪽부터)": False}), (self.line, LINES), (self.ink, INK):
            for t, v in rows.items():
                box.addItem(t, v)
        self.line.setCurrentIndex(1)
        self.ink.setCurrentIndex(1)
        self.look.setFixedSize(210, 210)
        f = self.form = QFormLayout()
        for t, w in (("모양", self.kind), ("이름 또는 회사명", self.name), ("끝에 넣을 글", self.seal), ("가운데 문구", self.inner), ("글 방향", self.way), ("선 굵기", self.line), ("인주 자국", self.ink), ("가로 크기", self.mm)):
            f.addRow(t, w)
        self.usual = [button("", lambda k=k: self.mm.setValue(self.kinds[self.kind.currentText()][3][k])) for k in range(4)]
        f.addRow("자주 쓰는 크기", row(*self.usual, None, gap=4))
        right = QVBoxLayout()
        right.addWidget(label("미리 보기", "sub"))
        right.addWidget(self.look)
        right.addStretch(1)
        top = QHBoxLayout()
        top.setSpacing(24)
        top.addLayout(f, 1)
        top.addLayout(right)
        self.body.addLayout(top)
        if NOTE[lang.now]:
            self.body.addWidget(label(NOTE[lang.now], "sub", True))
        self.kind.currentIndexChanged.connect(self._turned)
        for w in (self.seal, self.way, self.line, self.ink):
            w.currentIndexChanged.connect(self.show_)
        self.name.textChanged.connect(self.show_)
        self.inner.textChanged.connect(self.show_)
        self.check = self._check
        self._turned()

    def _turned(self, *_):
        """Another kind was chosen. Start with what such a stamp usually has."""
        _, end, firm, sizes = self.kinds[self.kind.currentText()]
        if self.name.text() in ("", *self.names):
            self.name.setText(self.names[firm])
        self.seal.setCurrentIndex(list(ENDS[lang.now].values()).index(end))
        self.inner.setText(MIDDLE.get(self.kind.currentText(), ""))
        self.mm.setValue(sizes[0])
        for k, b in enumerate(self.usual):
            b.setVisible(k < len(sizes))
            if k < len(sizes):
                b.setText(said(sizes[k]))
        self.show_()

    def _check(self):
        if not letters(self.name.text()):
            raise EditError("도장에 넣을 이름이나 회사명을 입력하세요.")

    def image(self):
        shape, name = self.kind.currentData()[0], self.name.text()
        return draw(name + (self.seal.currentData() if shape != "ring" and letters(name) else ""), shape, self.inner.text() if shape == "ring" else "",
                    bold=self.line.currentData(), ink=self.ink.currentData(), down=self.way.currentData())

    def show_(self, *_):
        ring = self.kind.currentData()[0] == "ring"
        self.form.setRowVisible(self.inner, ring)
        self.form.setRowVisible(self.seal, not ring)
        r = self.devicePixelRatioF()
        pm = QPixmap.fromImage(self.image().scaledToHeight(round(196 * r), Qt.SmoothTransformation))
        pm.setDevicePixelRatio(r)
        self.look.setPixmap(pm)

    def result_(self):
        """(PNG, name, width mm)"""
        return png(self.image()), str(tr(f"{raw(self.name.text().strip())} 도장")), self.mm.value()
