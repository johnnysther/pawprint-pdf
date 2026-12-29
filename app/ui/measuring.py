"""Length and area measurement. The task panel and remembering scales. Loaded on first use."""
import math

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QVBoxLayout

from .. import measure
from ..engine import Ink
from ..shapes import place
from .widgets import Dialog, button, by_line, label, row, warn

WAYS = (("길이", "dim", 2), ("여러 구간의 길이", "dim", 0), ("넓이와 둘레", "area", 0))
COLOR = "#d92d20"


# ---------- scale ----------
def scale_of(win):
    """This document's scale. 1:1 if never set."""
    d = win.doc
    if d.scale is None:
        kept = win.store.get("scales", {})
        d.scale = next((kept[p] for p in (d.out, d.src) if p and p in kept), None)
    return d.scale or 1.0


def remember(win):
    """Tie the scale to the original and saved files. Keep only the 200 most recently used."""
    d = win.doc
    paths = [p for p in (d.src, d.out) if p]
    if d.scale and paths:
        win.store.change("scales", lambda kept: dict([(p, d.scale) for p in paths] + [(k, v) for k, v in kept.items() if k not in paths][:199]), {})


class Known(Dialog):
    """Window for typing the real length between two points clicked on a drawing."""

    def __init__(self, win, unit):
        super().__init__(win)
        self.setWindowTitle("축척 설정")
        self.long, self.unit = QDoubleSpinBox(minimum=0, maximum=1e7, decimals=3), QComboBox()
        self.long.setAccessibleName("실제 길이")
        self.unit.setAccessibleName("단위")
        self.unit.addItems(measure.units())
        self.unit.setCurrentText(unit)
        ok = button("적용", self.accept, "main")
        ok.setDefault(True)
        ok.setEnabled(False)
        self.long.valueChanged.connect(lambda v: ok.setEnabled(v > 0))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(14)
        lay.addWidget(label("선택한 두 점 사이의 실제 길이를 입력하세요."))
        lay.addLayout(row(self.long, self.unit, None))
        lay.addLayout(row(None, button("취소", self.reject), ok))
        self.long.setFocus()
        self.long.selectAll()

    def mm(self):
        return self.long.value() * measure.UNITS[self.unit.currentText()][0]


def ask_length(win, unit):
    """Real length (mm). None if cancelled."""
    d = Known(win, unit)
    return d.mm() if d.exec() else None


# ---------- task panel ----------
class Ruler:
    """Settings and task panel of the measure tool."""

    def __init__(self, win):
        self.win, self.c = win, win.view.corners
        st = win.store.get("measure", {})
        self.way = min(max(0, st.get("way", 0)), len(WAYS) - 1)
        self.unit = st.get("unit") if st.get("unit") in measure.units() else measure.units()[0]
        self.keep, self.sizing, self.seen = False, False, None  # Whether to put it into the document, whether two points for setting the scale are being clicked, and the (kind, points) now shown
        lay = win._new_panel("길이·넓이 측정")
        self.what, self.scale, self.units = QComboBox(), QComboBox(editable=True, insertPolicy=QComboBox.NoInsert), QComboBox()
        self.what.addItems([t for t, *_ in WAYS])
        self.what.setCurrentIndex(self.way)
        self.what.currentIndexChanged.connect(self._way)
        self.scale.addItems([measure.scale_text(v) for v in measure.SCALES])
        self._show_scale()
        self.scale.activated.connect(self._typed)
        self.scale.lineEdit().editingFinished.connect(self._typed)
        self.units.addItems(measure.units())
        self.units.setCurrentText(self.unit)
        self.units.currentTextChanged.connect(self._unit)
        f = QFormLayout()
        for t, w in (("측정 항목", self.what), ("축척", self.scale), ("표시 단위", self.units)):
            w.setAccessibleName(t)
            f.addRow(t, w)
        lay.addLayout(f)
        self.two = button("두 점으로 축척 설정", self._size)
        lay.addWidget(self.two)
        self.add = QCheckBox("측정 결과를 문서에 추가")
        self.add.setChecked(win.store.get("measure_add", False))
        self.add.toggled.connect(lambda on: win.store.set("measure_add", on))
        lay.addWidget(self.add)
        lay.addSpacing(6)
        lay.addWidget(label("측정 결과", "group"))
        self.out = label("", wrap=True)
        self.out.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.out)
        self.hint = label("", "sub", True)
        lay.addWidget(self.hint)
        lay.addStretch(1)
        self.c.ruler = self
        self._say()

    # ----- used by Corners -----
    @property
    def kind(self):
        return "dim" if self.sizing else WAYS[self.way][1]

    @property
    def most(self):
        return 2 if self.sizing else WAYS[self.way][2]

    def make(self, n, ps):
        page = self.win.view.pages[n]
        size = max(9, round(min(page.w, page.h) / 60))  # On large drawings the measurement must be written large too to be readable
        text = "" if self.sizing or len(ps) < 2 else measure.label(self.kind, ps, scale_of(self.win), self.unit)
        m = Ink(n, list(ps), COLOR, max(1, size / 10), kind=self.kind, label=text, size=size)
        if text:
            m.spot = place(m, (page.w, page.h))
        return m

    def moved(self, n, ps):
        """Result while the mouse moves."""
        self.seen = None if self.sizing or len(ps) < (3 if self.kind == "area" else 2) else (self.kind, list(ps))
        self._say()

    def done(self, n, ps):
        if self.sizing:
            return self.win._safe(lambda: self._sized(ps))
        self.seen = self.kind, ps
        if self.add.isChecked():
            self.win.view.add([self.make(n, ps)], select=False)
        else:
            self.c.keep(n, ps)
        self._say()

    # ----- settings -----
    def _say(self):
        self.out.setText(by_line("\n\n".join(f"{t}\n{v}" for t, v in measure.report(*self.seen, scale_of(self.win))) if self.seen else "측정 결과가 없습니다."))
        self.hint.setText(by_line("실제 길이를 아는 구간의 양쪽 끝을 클릭하세요." if self.sizing else
                          "Shift를 누르면 가로나 세로로 맞춰지고, Alt를 누르면 꼭짓점에 붙지 않습니다." if self.most else
                          "두 번 클릭하거나 Enter를 누르면 측정이 끝납니다. Shift를 누르면 가로나 세로로 맞춰집니다."))

    def _store(self):
        self.win.store.set("measure", {"way": self.way, "unit": self.unit})

    def _fresh(self):
        """Erase what is being drawn and the previous result."""
        self.c.clear()
        self.seen = None
        self._say()

    def _way(self, k):
        self.way, self.sizing = k, False
        self._store()
        self._fresh()

    def _unit(self, u):
        self.unit = u
        self._store()
        self.c.redraw()

    def _show_scale(self):
        self.scale.setEditText(measure.scale_text(scale_of(self.win)))

    def _typed(self, *_):
        now, text = scale_of(self.win), self.scale.currentText()
        if text != measure.scale_text(now):  # Do not replace a scale with many decimals by the value shown on screen
            v = measure.read_scale(text)
            if v:
                self.set_scale(v)
            else:
                self.win.say("축척을 '1:100'처럼 입력하세요.")
        self._show_scale()

    def set_scale(self, v):
        self.win.doc.scale = v
        remember(self.win)
        self._show_scale()
        self.c.redraw()
        self._say()

    def _size(self):
        self.sizing = True
        self._fresh()

    def _sized(self, ps):
        self.sizing = False
        mm = ask_length(self.win, self.unit)
        paper = math.dist(*ps) / measure.MM
        if mm:
            v = mm / paper
            if not 1e-4 <= v <= 1e7:
                warn(self.win, "축척을 설정할 수 없습니다. 두 점의 위치와 실제 길이를 확인하세요.")
            else:
                self.set_scale(v)
                self.win.say(f"축척을 {measure.scale_text(v)}로 설정했습니다.")
        self._fresh()
