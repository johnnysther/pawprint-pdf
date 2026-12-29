"""Print window. Sends to the printer exactly the sheets shown in the preview."""
import os
from dataclasses import replace
from datetime import date
from pathlib import Path

from PySide6.QtCore import QMarginsF, QRectF, QSizeF, Qt, QTimer
from PySide6.QtGui import QFont, QFontMetrics, QImage, QPageLayout, QPageSize, QPainter
from PySide6.QtPrintSupport import QPrinter, QPrinterInfo
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLineEdit, QScrollArea,
                               QSpinBox, QVBoxLayout, QWidget)

from shiboken6 import isValid

from .. import engine, library, ops, sheets
from ..lang import raw, tr, typed
from ..engine import EditError
from .newdoc import Sheet
from .tools import covers_ok
from .length import length
from .widgets import Dialog, FZ, _Job, ask_save, button, label, row, run_job, warn


def send(data, printer, copies=1, step=lambda i, n: None):
    """Send a PDF laid out as sheets to the printer. No margins are added; drawing is relative to the very edges of the paper."""
    if os.environ.get("YORANG_DATA") and printer.outputFormat() == QPrinter.NativeFormat:  # never send to a real printer during tests
        raise EditError("테스트 중에는 프린터로 인쇄하지 않습니다.")
    printer.setFullPage(True)
    dpi = min(300, max(150, printer.resolution()))
    with engine.opened(data) as d:
        def paper(p):
            w, h = p.rect.width, p.rect.height
            size = QPageSize(QSizeF(min(w, h), max(w, h)), QPageSize.Point, "", QPageSize.FuzzyMatch)
            return QPageLayout(size, QPageLayout.Landscape if w > h else QPageLayout.Portrait, QMarginsF(0, 0, 0, 0))
        printer.setPageLayout(paper(d[0]))
        printer.setFullPage(True)
        q = QPainter()
        if not q.begin(printer):
            raise EditError("인쇄를 시작하지 못했습니다. 프린터의 전원과 연결 상태를 확인하세요.")
        try:
            for c in range(copies):
                for p in d:
                    step(c * len(d) + p.number, copies * len(d))
                    if c or p.number:
                        printer.setPageLayout(paper(p))
                        printer.setFullPage(True)
                        if not printer.newPage():
                            raise EditError("인쇄를 완료하지 못했습니다. 프린터 상태를 확인하세요.")
                    pm = p.get_pixmap(dpi=dpi, alpha=False)
                    im = QImage(pm.samples, pm.width, pm.height, pm.stride, QImage.Format_RGB888)
                    if printer.colorMode() == QPrinter.GrayScale:
                        im = im.convertToFormat(QImage.Format_Grayscale8)
                    k = printer.resolution() / 72
                    q.drawImage(QRectF(0, 0, p.rect.width * k, p.rect.height * k), im)
        except InterruptedError:
            printer.abort()
            raise
        finally:
            q.end()
    return True


def paper_sizes(name):
    """[(width, height) mm] of the paper sizes the printer reports as supported. Empty list if unknown. Only queries the driver, prints nothing. Network printers
    answer slowly, so run this separately."""
    if os.environ.get("YORANG_DATA"):  # do not query a real printer during tests
        return []
    import ctypes
    ask = ctypes.WinDLL("winspool.drv").DeviceCapabilitiesW
    ask.argtypes, ask.restype = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_ushort, ctypes.c_void_p, ctypes.c_void_p], ctypes.c_int
    n = ask(name, None, 3, None, None)  # DC_PAPERSIZE. width and height in units of 0.1mm
    if n <= 0:
        return []
    out = (ctypes.c_long * (2 * n))()
    n = min(n, ask(name, None, 3, out, None))
    return [(out[2 * i] / 10, out[2 * i + 1] / 10) for i in range(max(0, n))]


def takes(sizes, w, h):
    """Whether (w, h) is among the supported paper sizes."""
    return any(max(abs(p - q) for p, q in zip(sorted(s), sorted((w, h)))) <= 2 for s in sizes)


def grayed(data):
    """A PDF with only the colors turned to gray. Text and lines are left as they are, not turned into images."""
    with engine.opened(data) as d:
        d.recolor(components=1)
        ops._shrink_images(d, ops._image_sizes(d), 600, 90, {})  # recolored photos are left uncompressed, which makes the file large
        return engine.dump(d)


class PrintDialog(Dialog):
    def __init__(self, parent, data, name, page, store, info=None, src=None, now=None, folder=None):
        super().__init__(parent)
        self.setWindowTitle("인쇄")
        self.setWindowFlag(Qt.WindowMaximizeButtonHint, True)
        self.data, self.name, self.page, self.store, self.out, self.saved = data, name, page, store, None, None
        self.lock, self.src, self.now = info, src, now  # now is the file being edited
        self.folder = folder or store.get("form_dir") or Path.home() / "Documents"  # folder first shown when saving as PDF
        self.commit = lambda pages: None  # what to do after saving as PDF. pages are the saved pages
        self.covers, self.sure, self.hid = [], set(), {}  # covered areas, those already asked about saving, and areas covered in previously saved files
        self.plans, self.known, self.asking = [], {}, None  # paper and zoom per sheet, {printer: supported paper sizes}, the thread querying paper sizes
        self.token, self.making = 0, None  # number of the current settings, the one being made in the background
        self.flip = None  # two-sided setting from before booklet was selected
        area = self.screen().availableGeometry()
        self.resize(min(1080, area.width() - 60), min(860, area.height() - 70))
        with FZ, engine.opened(data) as d:
            self.count = len(d)
        old = store.get("print", {})
        self.printer = QComboBox()
        names = QPrinterInfo.availablePrinterNames()
        self.printer.addItems(map(raw, names))
        want = old.get("printer") if old.get("printer") in names else QPrinterInfo.defaultPrinterName()
        self.printer.setCurrentText(want)
        self.copies = QSpinBox(minimum=1, maximum=999)
        self.pages = QComboBox()
        self.pages.addItems(["전체", f"현재 페이지 ({page + 1}페이지)", "홀수 페이지만", "짝수 페이지만", "페이지 지정"])
        self.range = QLineEdit(placeholderText="1-3, 5")
        self.reverse, self.clear = QCheckBox("역순으로 인쇄"), QCheckBox("메모와 형광펜 제외")
        self.whole, self.cleared = data, None  # the document as it is, and without notes and highlights once that was asked for
        self.paper = QComboBox()
        for t in ("문서에 맞게 자동 선택", *sheets.PAPERS):
            self.paper.addItem(t, t)  # for unsupported paper sizes only the displayed name changes
        self.paper.view().setMinimumWidth(190)
        self.orient = QComboBox()
        self.orient.addItems(["자동", "세로", "가로"])
        self.scale = QComboBox()
        self.scale.addItems(["용지에 맞춤", "큰 페이지만 축소", "실제 크기 (100%)", "사용자 지정 배율"])
        self.percent = QSpinBox(minimum=10, maximum=400, value=100, suffix=" %")
        self.arrange = QComboBox()
        self.arrange.addItems(["한 장에 1페이지", "한 장에 2페이지", "한 장에 4페이지", "한 장에 6페이지", "한 장에 8페이지", "한 장에 9페이지", "한 장에 16페이지",
                               "소책자 (반으로 접기)", "포스터 (4장에 나눠 인쇄)", "포스터 (9장에 나눠 인쇄)"])
        self.down = QCheckBox("위에서 아래 순서로 배치")
        self.border = QCheckBox("페이지 테두리 인쇄")
        self.duplex = QComboBox()
        self.duplex.addItems(["단면", "양면 (긴 가장자리로 넘기기)", "양면 (짧은 가장자리로 넘기기)"])
        self.gray = QCheckBox("흑백으로 인쇄")
        self.margin = length(maximum=50, value=5)
        self.dx, self.dy = (length(-50, 50) for _ in range(2))
        self.footer, self.mark = QLineEdit(placeholderText="{페이지} / {전체}"), QLineEdit(placeholderText="사본")
        self.footer.setToolTip("인쇄할 때 {페이지}는 페이지 번호, {전체}는 전체 페이지 수, {날짜}는 오늘 날짜, {파일}은 파일 이름으로 바뀝니다")
        for w, k in ((self.paper, "paper"), (self.scale, "scale"), (self.duplex, "duplex")):
            if old.get(k) in [w.itemText(i) for i in range(w.count())]:
                w.setCurrentText(old[k])
        self.percent.setValue(old.get("percent", 100))
        self.margin.setValue(old.get("margin", 5))
        self.gray.setChecked(old.get("gray", False))

        form = QFormLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(9)

        def head(t):
            w = label(t, "h2")
            w.setContentsMargins(0, 10, 0, 0)
            form.addRow(w)
        form.addRow("프린터", self.printer)
        if not names:
            form.addRow(label("연결된 프린터가 없습니다. Windows 설정에서 프린터를 추가하거나 'PDF로 저장'을 사용하세요.", "warn", True))
        form.addRow("매수", self.copies)
        head("페이지")
        form.addRow("인쇄 범위", self.pages)
        form.addRow("", self.range)
        form.addRow("", self.reverse)
        form.addRow("", self.clear)
        head("용지 및 배율")
        form.addRow("배율", row(self.scale, self.percent, stretch=0))
        form.addRow("용지", row(self.paper, self.orient, stretch=0))
        form.addRow("여백", self.margin)
        head("배치")
        form.addRow("한 장당 페이지 수", self.arrange)
        form.addRow("", self.down)
        form.addRow("", self.border)
        form.addRow("양면", self.duplex)
        form.addRow("", self.gray)
        head("인쇄물에만 표시")
        form.addRow("바닥글", self.footer)
        form.addRow("워터마크", self.mark)
        self.tile, self.gap = QCheckBox("바둑판식으로 반복"), length(maximum=200, value=30, whole=True)
        self.gap.setEnabled(False)
        self.tile.toggled.connect(self.gap.setEnabled)
        form.addRow("", self.tile)
        form.addRow("워터마크 간격", self.gap)
        head("인쇄 위치 조정")
        form.addRow("오른쪽으로", self.dx)
        form.addRow("아래로", self.dy)
        form.addRow(label("이미 인쇄된 양식에 맞춰 인쇄 위치를 조정합니다. 왼쪽이나 위쪽으로 옮기려면 음수(예: -5)를 입력하세요.", "sub", True))
        box = QWidget()
        box.setLayout(form)
        box.layout().setContentsMargins(20, 16, 18, 16)
        scroll = QScrollArea(widgetResizable=True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(box)
        scroll.setFixedWidth(392)
        self.sheet = Sheet()
        self.sheet.setMinimumSize(260, 200)  # keep the zoom and the bottom buttons on screen even on small screens
        self.info = label("", "sub")
        self.go = button("인쇄", self._print, "main")
        self.go.setEnabled(bool(names))
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        right.addWidget(scroll, 1)
        end = row(button("PDF로 저장", self._save, tip="현재 인쇄 설정으로 PDF를 저장합니다"), None, button("취소", self.reject), self.go)
        end.setContentsMargins(18, 12, 18, 14)
        right.addLayout(end)
        left = QVBoxLayout()
        left.setSpacing(0)
        name = label("인쇄 미리 보기", "h2")
        name.setContentsMargins(16, 14, 16, 10)
        left.addWidget(name)
        left.addWidget(self.sheet, 1)
        self.fact, self.cut = label("", "fact", True), label("", "warn", True)
        self.real = button("실제 크기(100%)로 인쇄", lambda: self.scale.setCurrentIndex(2), tip="원본과 같은 크기로 인쇄합니다")
        self.fact.setMinimumWidth(QFontMetrics(self.font()).horizontalAdvance("용지 A4 세로, 배율 100.0%") + 30)  # if the window is narrow, show the original and the paper on two lines
        now = row(self.fact, self.real, None, gap=12)
        now.setStretch(0, 1)
        now.setStretch(2, 0)
        now.setContentsMargins(16, 10, 16, 0)
        self.cut.setContentsMargins(16, 6, 16, 0)
        self.fact.setMinimumHeight(self.real.sizeHint().height())  # keep the preview size from changing when the button disappears
        self.real.hide()
        self.cut.hide()
        left.addLayout(now)
        left.addWidget(self.cut)
        nav = row(button("이전 장", lambda: self._turn(-1)), button("다음 장", lambda: self._turn(1)), self.info, None, gap=6)
        nav.setContentsMargins(16, 10, 16, 12)
        left.addLayout(nav)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addLayout(left, 1)
        lay.addLayout(right)
        self.timer = QTimer(self, singleShot=True, interval=160, timeout=self._build)
        for w in (self.pages, self.paper, self.orient, self.scale, self.arrange):
            w.currentIndexChanged.connect(self._later)
        for w in (self.percent, self.margin, self.dx, self.dy, self.gap):
            w.valueChanged.connect(self._later)
        for w in (self.reverse, self.clear, self.down, self.border, self.tile):
            w.toggled.connect(self._later)
        for w in (self.range, self.footer, self.mark):
            w.textChanged.connect(self._later)
        self.arrange.currentIndexChanged.connect(self._booklet)
        self.printer.currentTextChanged.connect(self._ask_papers)
        self._ask_papers()
        if self.count > 20:  # show the first sheet right away instead of waiting for all sheets to be made
            self._first()
            self.timer.start(1)
        else:
            self._build()

    def _first(self):
        """Make and show only the first sheet. _build makes the content to print after the window appears."""
        self.go.setEnabled(False)
        self.info.setText("미리 보기를 준비하는 중입니다.")
        plans = []
        try:
            with FZ:
                out, _ = sheets.build(self.data, replace(self.layout_now(), pages="1"), self.name, date.today().isoformat(), plans)
            self.sheet.show_pdf(out)
        except Exception as e:  # the reason is reported when all sheets are made
            if not isinstance(e, EditError):
                library.log_error(e)

    def _booklet(self, i):
        """A booklet must be flipped on the short edge. Switching to another layout restores the original setting."""
        if i == 7:
            self.flip = self.duplex.currentIndex()
            self.duplex.setCurrentIndex(2)
        elif self.flip is not None:
            self.duplex.setCurrentIndex(self.flip)
            self.flip = None

    def layout_now(self):
        i, a = self.pages.currentIndex(), self.arrange.currentIndex()
        return sheets.Layout(
            paper="자동" if self.paper.currentIndex() == 0 else self.paper.currentData(), orient=self.orient.currentText(),
            scale=("맞춤", "축소만", "실제", "지정")[self.scale.currentIndex()], percent=self.percent.value(),
            pages=str(self.page + 1) if i == 1 else self.range.text() if i == 4 else "", subset={2: "홀수", 3: "짝수"}.get(i, "모두"),
            reverse=self.reverse.isChecked(), per=(1, 2, 4, 6, 8, 9, 16, 1, 1, 1)[a], booklet=a == 7, poster={8: 2, 9: 3}.get(a, 1),
            down=self.down.isChecked(), margin=self.margin.value(), dx=self.dx.value(), dy=self.dy.value(),
            border=self.border.isChecked(), footer=typed(self.footer.text(), sheets.TOKENS), watermark=self.mark.text(),
            tile=self.gap.value() if self.tile.isChecked() else None)

    def source(self, clear):
        """The document to lay out. Runs apart from the screen, as taking out notes reads every page."""
        if clear and self.cleared is None:
            self.cleared = ops.without_notes(self.whole)
        return self.cleared if clear else self.whole

    def _ask_papers(self, *_):
        """Find out in the background which paper sizes the printer supports."""
        name = self.printer.currentText()
        if name in self.known or not name:
            return self._mark_papers()
        if self.asking:  # ask next, once the answer for the previously chosen printer arrives
            return
        import threading
        got = []

        def work():
            try:
                got.append(paper_sizes(name))
            except Exception as e:
                library.log_error(e)
                got.append([])
        self.asking = threading.Thread(target=work, daemon=True)
        self.asking.start()

        def look():
            if not isValid(self):
                return
            if not got:
                return QTimer.singleShot(60, look)
            self.asking, self.known[name] = None, got[0]
            self._ask_papers()
        QTimer.singleShot(0, look)

    def _mark_papers(self):
        sizes = self.known.get(self.printer.currentText())
        for i in range(1, self.paper.count()):
            t = self.paper.itemData(i)
            self.paper.setItemText(i, t if not sizes or takes(sizes, *sheets.PAPERS[t]) else f"{t} (지원 안 함)")
        self._tell()

    def _tell(self):
        """Show the original paper, print paper and zoom of the sheet being viewed."""
        p = self.plans[self.sheet.n] if self.out and self.sheet.n < len(self.plans) else None
        real = not p or p.real()
        self.fact.setText(p.text() if p else "")
        bold = QFont(self.fact.font())
        bold.setBold(True)
        self.fact.setMaximumWidth(max(self.fact.minimumWidth(), QFontMetrics(bold).horizontalAdvance(self.fact.text()) + 26))  # keep the color from filling the remaining width
        if self.fact.property("odd") != (not real):  # show in the accent color if not 100%
            self.fact.setProperty("odd", not real)
            self.fact.style().unpolish(self.fact)
            self.fact.style().polish(self.fact)
        self.real.setVisible(not real and self.scale.currentIndex() != 2 and self.arrange.currentIndex() < 8)  # posters are always enlarged
        out, sizes = [], self.known.get(self.printer.currentText())
        if p and p.cut:
            out.append(f"{ops.page_span([i + 1 for i in p.cut])}페이지의 일부 내용이 잘립니다.")
        more = {i for x in self.plans if x is not p for i in x.cut} if p else ()
        if more:
            out.append(f"{'다른 장에도' if p.cut else '다른 장에'} 잘리는 페이지가 {len(more)}개 있습니다.")
        if p and sizes and not takes(sizes, *p.size):
            out.append(f"선택한 프린터는 {sheets.paper_name(*p.size).split()[0]} 용지를 지원하지 않습니다.")
        self.cut.setText(" ".join(out))
        self.cut.setVisible(bool(out))

    def _later(self, *_):
        self.timer.start(160)

    def _make(self, how):
        """Make the content to print in the background. If settings change meanwhile, discard the result and make it again with the new settings."""
        self.out = None
        self.go.setEnabled(False)
        self.info.setText("미리 보기를 준비하는 중입니다.")  # keep the old paper and zoom until the new ones are made. Clearing and rewriting them makes the screen jitter
        if self.making:
            return
        plans = []
        clear = self.clear.isChecked()
        token, job = self.token, _Job(lambda step: sheets.build(self.source(clear), *how, plans, lambda: step(0, 0)))
        self.making = job

        def look():
            if not isValid(self) or self.making is not job:
                return
            if not job.isFinished() or not FZ.acquire(blocking=False):  # if another task is using the PDF, do not wait; check again
                return QTimer.singleShot(30, look)
            try:
                made()
            finally:
                FZ.release()

        def made():
            self.making = None
            if token != self.token:
                return None if self.out else self._build()
            if job.err is not None:
                self.sheet.say(str(job.err) if isinstance(job.err, EditError) else "미리 보기를 만들지 못했습니다.")
                return self._turn(0)
            (self.out, self.k), job.out, self.plans = job.out, None, plans
            self.sheet.show_pdf(self.out)
            self.go.setEnabled(self.printer.count() > 0)
            self._turn(0)
        job.start()
        QTimer.singleShot(30, look)

    def _build(self, wait=False):
        self.range.setVisible(self.pages.currentIndex() == 4)
        self.percent.setVisible(self.scale.currentIndex() == 3)
        if self.making:
            self.making.stop = True
        self.token, self.out = self.token + 1, None  # do not use what was made or is being made before. The same applies when bad settings prevent making a new one
        try:
            if self.pages.currentIndex() == 4 and not self.range.text().strip():  # do not treat an empty value as all pages and print them
                raise EditError("인쇄할 페이지를 입력하세요. (예: 1-3, 5)")
            plans, how, clear = [], (self.layout_now(), self.name, date.today().isoformat()), self.clear.isChecked()
            if self.making or self.count > 20 or len(self.data) > 1_000_000 or self.scale.currentIndex() > 1:  # if the previous one is still being made, or for large documents and scale options that need a check for clipped content, make it separately so the window does not freeze
                if self.isVisible() and not wait:  # do not wait, so that settings can keep being entered
                    return self._make(how)
                self.out, self.k = run_job(self if self.isVisible() else self.parentWidget(), "인쇄할 내용을 준비하는 중입니다.", lambda step: sheets.build(self.source(clear), *how, plans))
            else:
                with FZ:
                    self.out, self.k = sheets.build(self.source(clear), *how, plans)
            self.plans = plans
            self.sheet.show_pdf(self.out)
        except Exception as e:
            self.out = None
            if not isinstance(e, EditError):
                library.log_error(e)
            self.sheet.say(str(e) if isinstance(e, EditError) else "미리 보기를 만들지 못했습니다.")
        self.go.setEnabled(bool(self.out) and self.printer.count() > 0)
        self._turn(0)

    def done(self, r):
        """Closing the window also abandons the preview being made."""
        self.timer.stop()
        if self.making:
            self.making.stop, self.making = True, None
        super().done(r)

    def _turn(self, d):
        self.sheet.turn(d)
        if self.out or not (self.making or self.timer.isActive()):  # while preparing, leave the text saying it is being prepared
            self.info.setText(f"{self.sheet.n + 1} / {self.sheet.count}장" if self.out else "")
        self._tell()

    def _ready(self):
        """Whether there is print content that includes the settings just changed."""
        if self.timer.isActive() or self.making:
            self.timer.stop()
            self._build(True)
        return bool(self.out)

    def _print(self):
        if not self._ready() or covers_ok(self, (), (), self.hid, pages=set(sheets.pick(self.count, self.layout_now())), do="인쇄") is None:
            return
        p = QPrinter(QPrinterInfo.printerInfo(self.printer.currentText()), QPrinter.HighResolution)
        p.setDocName(self.name)
        p.setColorMode(QPrinter.GrayScale if self.gray.isChecked() else QPrinter.Color)
        p.setDuplex((QPrinter.DuplexNone, QPrinter.DuplexLongSide, QPrinter.DuplexShortSide)[self.duplex.currentIndex()])
        self.store.set("print", dict(printer=self.printer.currentText(), paper=self.paper.currentData(), scale=self.scale.currentText(),
                                     duplex=self.duplex.itemText(self.duplex.currentIndex() if self.flip is None else self.flip), percent=self.percent.value(), margin=self.margin.value(), gray=self.gray.isChecked()))
        try:
            done = run_job(self, "인쇄 작업을 프린터로 보내는 중입니다.", lambda step: send(self.out, p, self.copies.value(), step), cancel=True)
        except EditError as e:
            return warn(self, str(e))
        if done is None:  # sheets already handed to the printer cannot be stopped
            return warn(self, "인쇄를 취소했습니다. 이미 프린터로 보낸 페이지는 인쇄될 수 있습니다.", "인쇄 취소")
        self.accept()

    def _save(self):
        if not self._ready():
            return
        path = ask_save(self, "PDF로 저장", engine.free_path(Path(self.folder) / f"{self.name}{tr('_인쇄용')}.pdf"), keep=self.src or (), now=self.now)
        if path:
            try:
                used = set(sheets.pick(self.count, self.layout_now()))
                now = covers_ok(self, self.covers, self.sure, self.hid, pages=used)
                if now is None:
                    return
                out = run_job(self, "흑백으로 변환하는 중입니다.", lambda step: grayed(self.out)) if self.gray.isChecked() else self.out
                with FZ:  # a password-protected document gets the same password on the print PDF
                    self.saved = engine.write(path, engine.seal_up(out, self.lock) if self.lock else out, self.src)
                self.sure |= now
                self.commit(used)
                self.accept()
            except EditError as e:
                warn(self, str(e))
