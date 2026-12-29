"""Settings window showing original and result side by side, and 'Enhance scan quality' and 'Save as scanned', which use it. Loaded on first use."""
import copy
import dataclasses
import secrets

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QCheckBox, QComboBox, QFormLayout, QGridLayout, QLineEdit, QSizePolicy, QWidget

from shiboken6 import isValid

from .. import engine, library, ops
from ..engine import EditError
from . import theme
from .tools import Box
from .widgets import _Job, button, label, row

ALL = "예: 1-3, 5 (비워 두면 모든 페이지에 적용)"
_JOBS = []  # keep running jobs from vanishing even if the window is closed before they finish


class Pane(QWidget):
    """View of one page. Draws only the image received, without using the engine."""

    def __init__(self, name):
        super().__init__()
        self.im, self.note = None, ""
        self.setAccessibleName(name)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumSize(220, 200)

    def sizeHint(self):
        return QSize(430, 540)

    def put(self, im, note=""):
        self.im, self.note = im, note
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.CANVAS))
        if self.im is None:
            p.setPen(QColor(theme.INK))
            p.drawText(self.rect().adjusted(12, 12, -12, -12), Qt.AlignCenter | Qt.TextWordWrap, self.note)
            return
        r, k = self.rect().adjusted(8, 8, -8, -8), self.devicePixelRatioF()
        im = self.im.scaled(r.size() * k, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        im.setDevicePixelRatio(k)
        s = im.deviceIndependentSize().toSize()
        x, y = r.x() + (r.width() - s.width()) // 2, r.y() + (r.height() - s.height()) // 2
        p.drawImage(x, y, im)
        p.setPen(QColor(theme.EDGE))
        p.drawRect(x, y, s.width() - 1, s.height() - 1)


def picture(data, n=0, notes=True, most=1400):
    """View of page n."""
    with engine.opened(data) as d:
        k = most / max(d[n].rect.width, d[n].rect.height)
        pm = d[n].get_pixmap(matrix=engine.fitz.Matrix(k, k), alpha=False, annots=notes)
        return QImage(pm.samples, pm.width, pm.height, pm.stride, QImage.Format_RGB888).copy()


def single(data, items, n):
    """Document keeping only page n, and the items on it. Moving a page to a new document turns on hidden layers, so it is made by removing the other pages."""
    return ops.reorder(data, [n]), [dataclasses.replace(i, page=0) for i in items if i.page == n]


def _drop(job):
    """Release the document and images a finished job was holding."""
    job.fn = job.out = None
    _JOBS[:] = [j for j in _JOBS if j is not job]


class Twin(Box):
    """Window showing the original on the left and the result on the right. look(page, step) makes (original, result, notice) in the background."""
    tall = 640

    def __init__(self, parent, title, yes, note, count, at):
        super().__init__(parent, title, yes, note, 940)
        self.count, self.n, self.job, self.kept, self.items = count, at, None, {}, getattr(self, "items", None)
        self.panes = Pane("원본"), Pane("결과")
        g = QGridLayout()
        g.setHorizontalSpacing(12)
        for k, p in enumerate(self.panes):
            g.addWidget(label(p.accessibleName(), "group"), 0, k)
            g.addWidget(p, 1, k)
        g.setRowStretch(1, 1)
        self.body.addLayout(g, 1)
        self.back, self.next = button("이전 페이지", lambda: self.turn(-1)), button("다음 페이지", lambda: self.turn(1))
        self.where, self.told = label(""), label("", "sub")
        self.body.addLayout(row(self.back, self.where, self.next, self.told, None))
        self.form = QFormLayout()
        self.body.addLayout(self.form)
        self.timer = QTimer(self, singleShot=True, interval=120, timeout=self._make)
        self._where()
        self.timer.start()
        self.finished.connect(self._leave)

    def _where(self):
        self.where.setText(f"{self.n + 1} / {self.count}")
        self.back.setEnabled(self.n > 0)
        self.next.setEnabled(self.n < self.count - 1)

    def turn(self, d):
        self.n = min(max(0, self.n + d), self.count - 1)
        self._where()
        self.later()

    def later(self, *_):
        """Settings changed. Abandon what was being made and make it again."""
        if self.job:
            self.job.stop = True
        self.timer.start()

    def picked(self):
        """Pages entered. All pages if empty."""
        text = self.pages.text()
        return sorted({p for g in ops.ranges(text, self.count) for p in g}) if text.strip() else list(range(self.count))

    def look(self):
        raise NotImplementedError

    def _make(self):
        if self.job or not isValid(self):  # call again when what was being made finishes
            return
        self.told.setText("미리 보기를 준비하는 중입니다.")
        job = self.job = _Job(self.look())
        _JOBS.append(job)

        def seen():
            if not isValid(self) or self.job is not job:
                return
            if not job.isFinished():
                return QTimer.singleShot(30, seen)
            self.job, out, err = None, job.out, job.err
            _drop(job)
            if job.stop:
                return None if self.timer.isActive() else self._make()
            self.told.setText("")
            if err is not None:
                if not isinstance(err, EditError):
                    library.log_error(err)
                return self.panes[1].put(None, str(err) if isinstance(err, EditError) else "미리 보기를 만들지 못했습니다.")
            a, b, note = out
            self.panes[0].put(a)
            self.panes[1].put(b)
            self.told.setText(note)
        job.start()
        QTimer.singleShot(30, seen)

    def _leave(self):
        self.timer.stop()
        job, self.job = self.job, None
        if job:
            job.stop = True
            job.finished.connect(lambda: _drop(job))
            if job.isFinished():
                _drop(job)

    def ask(self):
        """Open the window and return the choices (pages, *choice()). None if canceled. A closed window releases images and documents right away."""
        try:
            return (self.picked(), *self.choice()) if self.exec() else None
        finally:
            self._leave()
            self.data, self.items, self.kept = None, None, {}
            for p in self.panes:
                p.im = None
            self.deleteLater()

    def choice(self):
        raise NotImplementedError


def looks():
    """What is chosen in 'Save as scanned' (color, strength, quality)."""
    out = []
    for name, rows, k in (("색상", (("컬러", "color"), ("회색조", "gray"), ("흑백", "mono")), 0), ("세기", (("약하게", "weak"), ("보통", "normal"), ("강하게", "strong")), 1),
                          ("화질", (("150 dpi (작은 파일)", 150), ("200 dpi (보통)", 200), ("300 dpi (고화질)", 300)), 1)):
        c = QComboBox()
        c.setAccessibleName(name)
        for t, v in rows:
            c.addItem(t, v)
        c.setCurrentIndex(k)
        out.append(c)
    return out


class Scanned(Twin):
    """'Save as scanned' window. The preview and the saved file have the same tilt, which changes when the window is reopened."""

    def __init__(self, win, data):
        self.data, self.seed = data, secrets.randbits(32)
        super().__init__(win, "스캔한 것처럼 저장", "저장 위치 선택", "각 페이지를 인쇄한 뒤 스캔한 것처럼 이미지로 바꿔 새 PDF로 저장합니다. 텍스트와 입력란도 이미지로 바뀝니다.", len(win.view.pages), win.view.current())
        self.color, self.level, self.dpi = looks()
        self.pages = QLineEdit(placeholderText="예: 1-3, 5 (비워 두면 모든 페이지 저장)")
        self.pages.setAccessibleName("저장할 페이지")
        for w in (self.color, self.level, self.dpi):
            self.form.addRow(w.accessibleName(), w)
            w.currentIndexChanged.connect(self.later)
        self.form.addRow("저장할 페이지", self.pages)
        if win.doc.info.signed:
            self.form.addRow(label("새 파일에는 기존 전자서명이 포함되지 않습니다.", "sub", True))
        self.check = self.picked

    def choice(self):
        return self.color.currentData(), self.level.currentData(), self.dpi.currentData(), self.seed

    def look(self):
        n, how, kept, data = self.n, (self.color.currentData(), self.level.currentData()), self.kept, self.data
        dpi = self.dpi.currentData() if how[0] == "mono" else min(self.dpi.currentData(), 150)  # in black and white, which characters show depends on the resolution

        def make(step):
            from .. import scanlook
            every, at, was = kept.get("all") or (scanlook.printed(data), None, None)  # the preview and saved file match only if drawn from the same document as when saving
            if at != n:
                step(0, 0)
                was = picture(every, n)
                kept["all"] = every, n, was
            step(0, 0)
            with engine.opened(every) as d:
                im = scanlook.shot(d[n], min(dpi, (9_000_000 / max(1, d[n].rect.width * d[n].rect.height)) ** .5 * 72), *how, self.seed, n)[0].convert("RGB")
            return was, QImage(im.tobytes(), im.width, im.height, im.width * 3, QImage.Format_RGB888).copy(), ""
        return make


class Clean(Twin):
    """'Enhance scan quality' window."""

    def __init__(self, win):
        d = win.doc
        self.data, self.items = d.data, copy.deepcopy(d.items)
        super().__init__(win, "스캔 화질 보정", "적용", "누런 배경과 그림자를 희게, 흐린 텍스트를 진하게 보정합니다. 도장·서명·사진의 색은 유지됩니다.", len(win.view.pages), win.view.current())
        self.level, self.straight, self.pages = QComboBox(), QCheckBox("기울기도 보정"), QLineEdit(placeholderText=ALL)
        for t, k in (("약하게", "weak"), ("보통", "normal"), ("강하게", "strong")):
            self.level.addItem(t, k)
        self.level.setCurrentIndex(1)
        self.level.setAccessibleName("세기")
        self.pages.setAccessibleName("적용할 페이지")
        self.straight.setChecked(True)
        self.form.addRow("세기", self.level)
        self.form.addRow("적용할 페이지", self.pages)
        self.form.addRow("", self.straight)
        self.level.currentIndexChanged.connect(self.later)
        self.straight.toggled.connect(self.later)
        self.check = self.picked

    def choice(self):
        return self.level.currentData(), self.straight.isChecked()

    def look(self):
        n, level, straight, kept, doc = self.n, self.level.currentData(), self.straight.isChecked(), self.kept, (self.data, self.items)

        def make(step):
            from .. import cleanscan
            if n not in kept:
                one = single(*doc, n)
                was = picture(engine.render(*one, draft=True))
                kept.clear()
                kept[n] = *one, was
            data, items, was = kept[n]
            step(0, 0)
            out, done = cleanscan.run(data, items, [0], level, straight, step, most=1400)
            return (was, picture(out), "") if done else (was, was, "이 페이지에는 스캔 보정을 적용할 수 없습니다.")
        return make
