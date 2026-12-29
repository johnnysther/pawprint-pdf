"""Tool windows: merge, split, compare, text recognition results, folder search, batch actions, auto-fill info."""
import io
import os
import re
from bisect import bisect_left
from datetime import date, datetime
from html import escape
from pathlib import Path

from PySide6.QtCore import QEvent, QRect, QRectF, Qt, QSize, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGridLayout, QHBoxLayout,
                               QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QScrollArea, QSpinBox, QSplitter,
                               QTabWidget, QTextBrowser, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import convert, engine, fonts, library, ops, recover, sheets
from ..lang import raw, shown, tr, typed
from ..engine import EditError
from ..ops import attached, drop_files, page_span
from . import theme
from .reading import read_any
from .length import length
from .widgets import Dialog, FZ, FontBox, Roll, StampPick, ask, ask_save, button, by_pause, dropped_files, label, row, run_job, warn

FILES = "지원하는 파일 (" + " ".join("*" + e for e in sorted(convert.ALL)) + ")"


def natural(s):
    return [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", os.path.basename(s))]


def left_out(parent, bad, files):
    """Report at once, grouped by reason, the files that could not be added. bad is {file: reason}."""
    warn(parent, f"파일 {len(bad)}개를 추가하지 못했습니다.\n\n" + convert.reasons(bad, files))


def cover_text(ms, gone=0, do="저장"):
    """Text asked before saving a document with covered areas. gone is the number of areas covered in a previously saved file but not covered now, and do is the
    intended action."""
    kinds = [("모자이크", sum(bool(m.block) for m in ms)), ("가리기", sum(not m.block and not m.erase for m in ms)), ("지우기", sum(not m.block and m.erase for m in ms))]
    new = (f"{', '.join(f'{k} {n}곳' for k, n in kinds if n)}을 적용하여 저장할까요?" +
           "\n\n저장한 파일에서는 해당 영역의 원래 내용을 복구할 수 없습니다.") if ms else ""
    back = (f"이전에 가려서 저장한 영역 중 {gone}곳이 지금은 가려져 있지 않습니다.\n\n"
            + ("저장하면 해당 영역의 원래 내용이 파일에 다시 포함됩니다." if do == "저장" else f"{do}하면 해당 영역의 원래 내용도 {do}됩니다.") + ("" if ms else f" {do}할까요?")) if gone else ""
    return "\n\n".join(x for x in (new, back) if x)


def covers_ok(parent, covers, sure, hid=None, more="", pages=None, do="저장"):
    """Ask whether the covered areas may be saved. covers are the covered areas, sure those already asked about, hid the {area: page} covered in previously saved
    files, pages the pages to save (all if none).
    do is the action's name when copying or printing instead of saving. Returns the values to add to sure once saving succeeds, or None if canceled."""
    here = [m for m in covers if m.page is not None and (pages is None or m.page in pages)]
    now, gone = {m.mark for m in here}, {k for k, n in (hid or {}).items() if n is not None and (pages is None or n in pages)} - {m.mark for m in covers}
    if (now - set(sure) or gone) and not ask(parent, cover_text(here if now - set(sure) else (), len(gone), do) + more, do):
        return None
    return now


def ask_files(parent, files, known):
    """Ask what to do with attachments in a covered document. True to strip them, False to save them as is, None if canceled. files is the list returned by attached.
    known is the attachments already chosen to be saved as is, which are not asked about again."""
    if known.issuperset(files):
        return False
    cut = lambda s: s if len(s) <= 60 else s[:59] + "…"
    show = "\n".join(cut(" ".join(n.split())) for n, _ in files[:8]) + (f"\n외 {len(files) - 8}개" if len(files) > 8 else "")
    m = QMessageBox(QMessageBox.Warning, "요랑이 PDF", f"이 PDF에 첨부 파일 {len(files)}개가 들어 있습니다. 페이지에서 가리거나 지운 내용이 첨부 파일에 남아 있을 수 있습니다.\n\n{show}", parent=parent)
    m.setText(by_pause(raw(m.text())))
    m.setTextFormat(Qt.PlainText)
    drop, same = m.addButton("첨부 파일 제외", QMessageBox.AcceptRole), m.addButton("그대로 저장", QMessageBox.DestructiveRole)
    m.addButton("취소", QMessageBox.RejectRole)
    m.setDefaultButton(drop)
    m.exec()
    if m.clickedButton() is same:
        known.update(files)
        return False
    return True if m.clickedButton() is drop else None


def no_files(parent, data, known):
    """Content to save to file. If a covered document has attachments, ask what to do. None if canceled. known is passed to ask_files, and is None if the document is
    not covered."""
    if known is None:
        return data
    with FZ:
        files = attached(data)
    drop = ask_files(parent, files, known)
    if drop:
        return run_job(parent, "첨부 파일을 제외하는 중입니다.", lambda step: drop_files(data))
    return data if drop is False else None


class Box(Dialog):
    """Small window with OK and Cancel."""
    tall = 0  # open at least this tall even with little content
    picks = True

    def __init__(self, parent, title, yes="확인", note="", width=420):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(min(width, theme.room(self).width()))
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(24, 20, 24, 18)
        self.lay.setSpacing(12)
        if note:
            self.lay.addWidget(label(note, wrap=True))
        self.body = QVBoxLayout()
        self.body.setSpacing(9)
        self.roll = Roll(self.body)
        self.lay.addWidget(self.roll, 1)
        self.yes, self.no = button(yes, self.accept, "main"), button("취소", self.reject)
        self.yes.setDefault(True)
        self.lay.addLayout(row(None, self.no, self.yes))
        self.check = lambda: None  # called first when the main button is pressed. Raises EditError if anything is entered wrong

    def setVisible(self, on):
        """Fit the window to its content before it is first shown. Qt grows it only up to two thirds of the screen."""
        if on and not self.testAttribute(Qt.WA_Resized):
            self.refit()
        super().setVisible(on)

    def showEvent(self, e):
        """The buttons were made first, so move them to the end of the Tab order and focus the first field. Without a field, focus the main button."""
        super().showEvent(e)
        if self.focusWidget():
            return
        last = self.previousInFocusChain()
        while last.focusPolicy() == Qt.NoFocus:  # focus cannot be moved to come after text
            last = last.previousInFocusChain()
        if last is not self.yes:
            self.setTabOrder(last, self.yes)
            self.setTabOrder(last, self.no)
        w = self.nextInFocusChain()
        while w is not self.no and (isinstance(w, QPushButton) or not w.focusPolicy() & Qt.TabFocus or not w.isVisible() or not w.isEnabled()):
            w = w.nextInFocusChain()
        (self.yes if w is self.no else w).setFocus(Qt.TabFocusReason)

    def event(self, e):
        """Keep the buttons from going off screen even when a notice appears and the window grows by itself."""
        high = self.height()
        done = super().event(e)
        if e.type() == QEvent.LayoutRequest and self.height() > high and self.isVisible():
            theme.inside(self)
        return done

    def refit(self):
        """Refit the window height when fields appear or disappear. Otherwise the fields get squashed and text is clipped."""
        self.roll.refresh()
        self.lay.activate()
        w = self.width() if self.isVisible() else max(self.minimumWidth(), self.sizeHint().width())
        theme.fit(self, w, max(self.tall, self.lay.totalHeightForWidth(w) if self.lay.hasHeightForWidth() else self.sizeHint().height()))
        if self.isVisible():
            theme.inside(self)

    def accept(self):
        """If anything is entered wrong, report it and leave the window and input as they are."""
        try:
            self.check()
        except EditError as e:
            return warn(self, str(e))
        super().accept()


class Look(QLabel):
    """Cell showing one page in small size."""

    def __init__(self, w, h):
        super().__init__(alignment=Qt.AlignCenter)
        self.setFixedSize(w, h)
        self.setObjectName("look")

    def show_page(self, data, n=0):
        with FZ, engine.opened(data) as d:
            self.draw(d[n])

    def draw(self, page):
        r, k = page.rect, self.devicePixelRatioF()
        z = min((self.width() - 2) / r.width, (self.height() - 2) / r.height) * k
        pm = page.get_pixmap(matrix=engine.fitz.Matrix(z, z), alpha=False)
        im = QPixmap.fromImage(QImage(pm.samples, pm.width, pm.height, pm.stride, QImage.Format_RGB888))
        p = QPainter(im)
        p.setPen(QColor("#c5ccd5"))
        p.drawRect(0, 0, im.width() - 1, im.height() - 1)
        p.end()
        im.setDevicePixelRatio(k)
        self.setPixmap(im)


class SwapPages(Box):
    """Replace pages of the current document with pages of another file."""

    def __init__(self, parent, data, other, pages, name):
        super().__init__(parent, "다른 파일의 페이지로 바꾸기", "바꾸기", width=560)
        with FZ, engine.opened(data) as d, engine.opened(other) as o:
            self.sizes = len(d), len(o)
        n = self.sizes[1]
        take = pages if self.sizes[0] == n else list(range(min(len(pages), n)))  # same page count means it is treated as an edited copy of the same document, so take the same numbers
        self.files, self.edits, self.looks = (data, other), [], []
        cols = QHBoxLayout()
        cols.setSpacing(24)
        for t, s, ps, k in (("현재 문서에서 바꿀 페이지", "현재 문서", pages, 0), ("가져올 페이지", raw(name), take, 1)):
            box, e, look = QVBoxLayout(), QLineEdit(page_span([p + 1 for p in ps], 999), placeholderText="1-3, 5"), Look(250, 300)
            box.setSpacing(7)
            file = label(s, "sub")
            file.setText(file.fontMetrics().elidedText(s, Qt.ElideMiddle, 240))
            file.setToolTip(s)
            e.setAccessibleName(t)
            for w in (label(t, "h2"), file, e, look):
                box.addWidget(w)
            cols.addLayout(box)
            self.edits.append(e)
            self.looks.append(look)
            e.textChanged.connect(self._show)
        self.told = label("", "sub", True)
        self.body.addLayout(cols)
        self.body.addWidget(self.told)
        self.check = self.picked
        self._show()

    def picked(self):
        """(pages to replace, pages to bring in). Raises EditError if entered wrong."""
        old, new = ([p for g in ops.ranges(e.text(), n) for p in g] if e.text().strip() else [] for e, n in zip(self.edits, self.sizes))
        if not old or not new:
            raise EditError("현재 문서에서 바꿀 페이지와 가져올 페이지의 번호를 입력하세요(예: 1-3, 5).")
        old = list(dict.fromkeys(old))
        return old if len(old) == len(new) else sorted(old), new  # when replacing one by one, pair them in the order entered

    def _show(self, *_):
        try:
            got = self.picked()
        except EditError as e:
            return self.told.setText(str(e))
        for look, data, ps in zip(self.looks, self.files, got):
            look.show_page(data, ps[0])
        a, b = map(len, got)
        self.told.setText(f"선택한 페이지 {a}개를 가져온 페이지로 순서대로 한 장씩 바꿉니다." if a == b else f"{page_span([p + 1 for p in got[0]])}페이지를 삭제한 뒤 기존 {got[0][0] + 1}페이지가 있던 위치에 가져온 페이지 {b}개를 삽입합니다.")


def colors(now=""):
    """List of colors for text put on every page."""
    w = QComboBox()
    for t, c in (("진한 회색", "#404040"), ("검은색", "#000000"), ("회색", "#808080"), ("파란색", "#1f3fae")):
        w.addItem(t, c)
    w.setCurrentIndex(max(0, w.findData(now)))
    return w


class Numbers(Box):
    """Insert page numbers."""

    def __init__(self, parent, data, n, sizes, store):
        super().__init__(parent, "페이지 번호 삽입", "삽입", width=680)
        self.n, self.sizes, self.store = n, sizes, store
        old = store.get("number", {})
        with FZ, engine.opened(data) as d, engine.fitz.open() as one:
            engine.copy_pages(one, d, from_page=n, to_page=n)
            self.one = one.tobytes()
        self.where, self.form, self.start = QComboBox(), QComboBox(), QSpinBox(minimum=1, maximum=9999)
        self.where.addItems(["하단 가운데", "하단 오른쪽", "하단 왼쪽", "상단 가운데", "상단 오른쪽", "상단 왼쪽"])
        self.form.addItems(sheets.FORMS)
        self.form.setCurrentText(old.get("form", "1"))
        self.font = FontBox(store, old.get("font", fonts.home()))
        self.size, self.bold = QDoubleSpinBox(minimum=5, maximum=72, decimals=1, singleStep=.5, value=old.get("size", 10)), QCheckBox("굵게", checked=old.get("bold", False))
        self.color, self.skip = colors(old.get("color", "#000000")), QCheckBox("첫 페이지(표지) 제외")
        f = QFormLayout()
        f.setVerticalSpacing(9)
        for t, w in (("위치", self.where), ("형식", self.form), ("시작 번호", self.start), ("글꼴", self.font), ("크기", row(self.size, self.bold, None)), ("색상", self.color), ("", self.skip)):
            f.addRow(t, w)
        small = theme.room(self).height() < 600
        self.look, self.warn = Look(*((250, 333) if small else (300, 400))), label("", "warn", True)
        right = QVBoxLayout()
        for w in (label("미리 보기", "sub"), self.look, self.warn):
            right.addWidget(w)
        right.addStretch(1)
        both = QHBoxLayout()
        both.setSpacing(24)
        both.addLayout(f, 1)
        both.addLayout(right)
        self.body.addLayout(both)
        self.timer = QTimer(self, singleShot=True, interval=120, timeout=self._show)
        self.font.chosen.connect(lambda *_: self.timer.start())
        for s in (self.where.currentIndexChanged, self.form.currentIndexChanged, self.start.valueChanged, self.size.valueChanged, self.bold.toggled, self.color.currentIndexChanged, self.skip.toggled):
            s.connect(lambda *_: self.timer.start())
        self.check = lambda: sheets.numbers(self.sizes, **self.told())
        self._show()

    def told(self):
        """What to pass to sheets.numbers."""
        look = dict(form=self.form.currentText(), font=self.font.currentText(), size=self.size.value(), bold=self.bold.isChecked(), color=self.color.currentData())
        return dict(where=self.where.currentText(), start=self.start.value(), skip_first=self.skip.isChecked(), **look)

    def keep(self):
        """Offer the same look next time."""
        self.store.set("number", {k: v for k, v in self.told().items() if k in ("form", "font", "size", "bold", "color")})

    def _show(self):
        """How it looks on the page being viewed."""
        try:
            put = sheets.numbers(self.sizes, **self.told(), pages=[self.n])
            with FZ, engine.opened(engine.stand(self.one)) as d:
                if put:
                    engine.upright(d[0])
                    sheets.write(d[0], put[self.n])
                self.look.draw(d[0])
            self.warn.setText("" if put else "현재 페이지에는 적용되지 않습니다.")
        except EditError as e:
            self.warn.setText(str(e))


class Headers(Box):
    """Insert headers and footers."""
    KEYS = (("페이지 번호", "{페이지}"), ("전체 페이지 수", "{전체}"), ("날짜", "{날짜}"), ("파일 이름", "{파일}"))

    def __init__(self, parent, data, n, name, store):
        super().__init__(parent, "머리글 및 바닥글 삽입", "삽입", width=860)
        self.data, self.n, self.name, self.store = data, n, name, store
        old = store.get("header", {})
        with FZ, engine.opened(data) as d, engine.fitz.open() as one:
            self.count, self.sizes = len(d), [(p.rect.width, p.rect.height) for p in d]
            engine.copy_pages(one, d, from_page=n, to_page=n)
            self.one = one.tobytes()
        self.at, left, grid = None, QVBoxLayout(), QGridLayout()
        left.setSpacing(10)
        self.edits = {}
        for c, side in enumerate(("왼쪽", "가운데", "오른쪽")):
            grid.addWidget(label(side, "sub"), 0, c + 1)
            for r, up in enumerate(("머리글", "바닥글")):
                e = self.edits[up, side] = QLineEdit(shown(old.get("texts", {}).get(f"{up} {side}", ""), sheets.TOKENS))
                e.setAccessibleName(f"{up} {side}")
                e.installEventFilter(self)
                e.textChanged.connect(self._later)
                grid.addWidget(e, r + 1, c + 1)
        for r, up in enumerate(("머리글", "바닥글")):
            grid.addWidget(label(up), r + 1, 0)
        left.addLayout(grid)
        adds = [button(t, lambda k=k: self._add(tr(k)), tip=f"커서 위치에 {t}{'를' if t in ('전체 페이지 수', '날짜') else '을'} 삽입합니다") for t, k in self.KEYS]
        left.addWidget(label("추가할 항목", "sub"))
        left.addLayout(row(*adds, None, gap=6))
        self.font = FontBox(store, old.get("font", fonts.home()))
        self.size, self.bold = QDoubleSpinBox(minimum=5, maximum=40, decimals=1, singleStep=.5, value=old.get("size", 9)), QCheckBox("굵게", checked=old.get("bold", False))
        self.gap, self.start = length(3, 60, old.get("gap", 12)), QSpinBox(minimum=1, maximum=9999, value=1)
        self.color, self.skip, self.form = colors(old.get("color")), QCheckBox("첫 페이지(표지) 제외"), QComboBox()
        self.form.addItems(["1, 2, 3", "i, ii, iii"])
        self.form.setCurrentIndex(bool(old.get("small")))
        self.pages = QLineEdit(placeholderText="예: 1-3, 5 (비워 두면 모든 페이지에 적용)")
        f = QFormLayout()
        f.setVerticalSpacing(9)
        for t, w in (("글꼴", self.font), ("크기", row(self.size, self.bold, None)), ("색상", self.color), ("페이지 가장자리와의 간격", self.gap), ("페이지 번호 형식", self.form), ("시작 번호", self.start), ("적용할 페이지", self.pages), ("", self.skip)):
            f.addRow(t, w)
        left.addLayout(f)
        left.addStretch(1)
        small = theme.room(self).height() < 600  # on laptop screens, shrink the preview so it shows without scrolling where possible
        self.look, self.warn = Look(*((250, 333) if small else (330, 440))), label("", "warn", True)
        right = QVBoxLayout()
        right.addWidget(label("미리 보기", "sub"))
        right.addWidget(self.look)
        right.addWidget(self.warn)
        right.addStretch(1)
        both = QHBoxLayout()
        both.setSpacing(24)
        both.addLayout(left, 1)
        both.addLayout(right)
        self.body.addLayout(both)
        self.timer = QTimer(self, singleShot=True, interval=120, timeout=self._show)
        self.font.chosen.connect(self._later)
        for s in (self.size.valueChanged, self.gap.valueChanged, self.start.valueChanged, self.bold.toggled, self.skip.toggled, self.color.currentIndexChanged, self.form.currentIndexChanged, self.pages.textChanged):
            s.connect(self._later)
        self.check = self._check
        self._show()

    def eventFilter(self, w, e):
        if e.type() == QEvent.FocusIn and w in self.edits.values():
            self.at = w
        return super().eventFilter(w, e)

    def _add(self, k):
        e = self.at or self.edits["바닥글", "가운데"]
        e.setFocus()
        e.deselect()
        e.insert(tr(k))

    def _later(self, *_):
        self.timer.start()

    def told(self):
        """(text to put at each position, the rest to pass to sheets.headers)"""
        ps = self.pages.text().strip()
        return {k: typed(e.text(), sheets.TOKENS) for k, e in self.edits.items()}, dict(
            start=self.start.value(), skip_first=self.skip.isChecked(), pages=sorted({p for g in ops.ranges(ps, self.count) for p in g}) if ps else None, name=self.name,
            today=date.today().isoformat(), font=self.font.currentText(), bold=self.bold.isChecked(), size=self.size.value(), color=self.color.currentData(), gap=self.gap.value(), small=self.form.currentIndex() == 1)

    def _check(self):
        texts, look = self.told()
        if not any(s.strip() for s in texts.values()):
            raise EditError("머리글이나 바닥글에 넣을 내용을 입력하세요.")
        if look["skip_first"] and (look["pages"] or list(range(self.count))) == [0]:
            raise EditError("첫 페이지를 제외하면 적용할 페이지가 없습니다. 페이지 범위를 확인하세요.")
        sheets.lay(self.sizes, texts, **look)  # if some page cannot take it, report before closing the window
        self.store.set("header", {"texts": {" ".join(k): s for k, s in texts.items() if s.strip()}, **{k: look[k] for k in ("font", "bold", "size", "color", "gap", "small")}})

    def _show(self):
        """How it looks inserted on the page being viewed."""
        try:
            texts, k = self.told()
            on = (k["pages"] is None or self.n in k["pages"]) and not (k["skip_first"] and self.n == 0)
            with FZ, engine.opened(engine.stand(self.one)) as d:
                if on:
                    engine.upright(d[0])
                    sheets.write(d[0], sheets.header(self.sizes, self.n, texts, **{x: v for x, v in k.items() if x != "pages"}))
                self.look.draw(d[0])
            self.warn.setText("" if on else "현재 페이지에는 적용되지 않습니다.")
        except EditError as e:
            self.warn.setText(str(e))


class Recover(Box):
    """Pick unsaved work."""

    def __init__(self, parent, left):
        super().__init__(parent, "저장하지 않은 작업", "복구", "작업을 저장하기 전에 프로그램이 종료되었습니다. 복구할 작업을 선택하세요.", 500)
        self.list = QListWidget()
        for x in left:
            t = datetime.fromtimestamp(x.when)
            it = QListWidgetItem(f"{raw(x.name)}\n{t.month}월 {t.day}일 {t:%H:%M}까지의 작업")
            it.setData(Qt.UserRole, x)
            self.list.addItem(it)
        self.list.setCurrentRow(0)
        self.list.itemDoubleClicked.connect(lambda *_: self.accept())
        self.body.addWidget(self.list)
        self.body.addLayout(row(button("이 작업 삭제", self._drop), None))
        self.body.addWidget(label(f"지금 취소해도 작업은 {recover.DAYS}일 동안 보관됩니다. 파일 메뉴의 '저장하지 않은 작업 복구'에서 다시 열 수 있습니다.", "sub", True))

    def picked(self):
        it = self.list.currentItem()
        return it.data(Qt.UserRole) if it else None

    def _drop(self):
        x = self.picked()
        if x and ask(self, f"'{raw(x.name)}' 작업을 삭제할까요?\n삭제한 작업은 복구할 수 없습니다.", "삭제"):
            x.drop()
            self.list.takeItem(self.list.currentRow())
            if not self.list.count():
                self.reject()


class Merge(Box):
    """Merge in file order. The pages to use can be set per file."""
    LOOK = 7  # value exec returns when 'edit while viewing pages' was pressed
    tall = 500

    def __init__(self, parent, files=()):
        super().__init__(parent, "파일 병합", "병합", "여러 파일을 PDF 하나로 병합합니다. 드래그해 순서를 바꾸고, 일부 페이지만 넣으려면 '병합할 페이지'에 번호를 입력하세요. (예: 1-3, 5)", 640)
        t = self.list = QTreeWidget()
        t.setColumnCount(3)
        t.setHeaderLabels(["파일", "페이지 수", "병합할 페이지"])
        t.setRootIsDecorated(False)
        t.setDragDropMode(QAbstractItemView.InternalMove)
        t.setSelectionMode(QAbstractItemView.ExtendedSelection)
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.header().setStretchLastSection(False)
        t.header().setSectionResizeMode(0, QHeaderView.Stretch)
        t.setColumnWidth(1, 60)
        t.setColumnWidth(2, 170)
        t.setMinimumHeight(250)
        t.itemClicked.connect(lambda it, c: t.editItem(it, 2) if c == 2 else None)
        t.itemDoubleClicked.connect(lambda it, c: t.editItem(it, 2))
        self.body.addWidget(t, 1)
        self.body.addLayout(row(button("파일 추가", self.pick), button("목록에서 제거", self.drop), button("이름순으로 정렬", self.sort), None,
                                button("페이지 편집", lambda: self.done(self.LOOK), tip="미리 보기에서 페이지 순서를 바꾸거나 페이지를 제거하고, 문서를 여러 파일로 나눌 수도 있습니다")))
        self.per, self.paper, self.names = QComboBox(), QComboBox(), QCheckBox("이미지 아래에 파일 이름 표시")
        for n in convert.GRID:
            self.per.addItem(f"한 페이지에 {n}개", n)
        self.paper.addItems(["A4에 맞추기", "이미지 크기 그대로"])
        self.per.currentIndexChanged.connect(lambda i: self.paper.setEnabled(i == 0))
        self.pics = QWidget()
        self.pics.setLayout(row(label("이미지"), self.per, self.paper, self.names, None))
        self.body.addWidget(self.pics)
        self.marks, self.locked = QCheckBox("파일마다 책갈피 추가"), 0
        self.marks.setChecked(True)
        self.marks.setToolTip("병합한 문서에서 책갈피를 클릭하면 해당 파일의 첫 페이지로 이동합니다")
        self.warnline = label("암호나 사용 제한이 설정된 파일이 포함되어 있습니다. 병합한 PDF는 암호와 제한 없이 저장됩니다.", "warn", True)
        self.body.addWidget(self.marks)
        self.body.addWidget(self.warnline)
        self.setAcceptDrops(True)
        self.add(files)

    def _item(self, f, pages=""):
        n, sealed = "", False
        if Path(f).suffix.lower() == ".pdf":
            try:
                with FZ, engine.fitz.open(f) as d:
                    n, sealed = "암호" if d.needs_pass else str(len(d)), bool(d.needs_pass or d.metadata.get("encryption"))
            except Exception:
                n = "?"
        it = QTreeWidgetItem([Path(f).name, n, pages])
        it.setData(0, Qt.UserRole, f)
        it.setData(1, Qt.UserRole, sealed)  # some files have no open password but block printing or copying
        it.setToolTip(0, f)
        it.setTextAlignment(1, Qt.AlignCenter)
        it.setFlags((it.flags() | Qt.ItemIsEditable) & ~Qt.ItemIsDropEnabled)
        self.list.addTopLevelItem(it)

    def _state(self):
        n = self.list.topLevelItemCount()
        self.yes.setEnabled(n > 0)
        self.pics.setVisible(any(Path(f).suffix.lower() in convert.IMG for f in self.files()))
        self.marks.setVisible(n > 1)
        self.warnline.setVisible(any(it.data(1, Qt.UserRole) for it in self._rows()))

    def add(self, files):
        bad = {}
        for f in sorted(files, key=natural):
            try:
                convert.check(f)
                self._item(f)
            except convert.FileError as e:
                bad |= e.bad
        self._state()
        if bad:
            left_out(self if self.isVisible() else self.parent(), bad, files)

    def pick(self):
        self.add(QFileDialog.getOpenFileNames(self, "병합할 파일 선택", "", FILES)[0])

    def drop(self):
        for it in self.list.selectedItems():
            self.list.takeTopLevelItem(self.list.indexOfTopLevelItem(it))
        self._state()

    def _rows(self):
        return [self.list.topLevelItem(i) for i in range(self.list.topLevelItemCount())]

    def files(self):
        return [it.data(0, Qt.UserRole) for it in self._rows()]

    def wants(self):
        """[(file, pages to merge)] in the order shown in the list."""
        return [(it.data(0, Qt.UserRole), it.text(2).strip()) for it in self._rows()]

    def failed(self, e):
        """Select the file that stopped the merge and return the notice text. The selected file can be removed from the list right away."""
        bad, want, files = getattr(e, "bad", {}), getattr(e, "want", None), self.files()
        for it in self._rows():
            it.setSelected(it.data(0, Qt.UserRole) in bad and want in (None, it.text(2).strip()))
        if not bad:
            return str(e)
        rest = want is None and set(files) - set(bad)
        return convert.reasons(bad, files) + ("\n\n나머지 파일만 병합하려면 선택된 파일을 목록에서 제거하세요." if rest else "")

    def sort(self):
        rows = sorted(((it.data(0, Qt.UserRole), it.text(2)) for it in self._rows()), key=lambda r: natural(r[0]))
        self.list.clear()
        for r in rows:
            self._item(*r)
        self._state()

    def renew(self, files):
        """Replace the files in the list with files. Order and page ranges are kept."""
        rows = [(f, want) for f, (_, want) in zip(files, self.wants())]
        self.list.clear()
        for r in rows:
            self._item(*r)
        self._state()

    def dragEnterEvent(self, e):
        dropped_files(e)

    dragMoveEvent = dragEnterEvent

    def dropEvent(self, e):
        fs = dropped_files(e)
        if fs:
            self.add(fs)

    def result_pdf(self):
        parts, names_, rows, i, self.locked = [], [], self.wants(), 0, 0
        per, actual, names = self.per.currentData(), self.paper.currentIndex() == 1, self.names.isChecked()
        while i < len(rows):
            f, want = rows[i]
            k = 1
            if Path(f).suffix.lower() in convert.IMG and not want:  # consecutive images are laid out together
                while i + k < len(rows) and Path(rows[i + k][0]).suffix.lower() in convert.IMG and not rows[i + k][1]:
                    k += 1
                fs = [r[0] for r in rows[i:i + k]]
                data = run_job(self, "이미지를 배치하는 중입니다.", lambda step, fs=fs: convert.images(fs, per, actual, names))
            else:
                got = read_any(self, f, True)
                if not got:
                    return None
                data = got[0]
                self.locked += got[1].encrypted
                if want:
                    try:
                        data = run_job(self, "페이지를 추출하는 중입니다.", lambda step, data=data: ops.reorder(data, [p for g in ops.ranges(want, engine.opened(data).page_count) for p in g]))
                    except EditError as e:
                        raise convert.FileError({f: str(e)}, want) from e
            parts.append(data)
            names_.append(Path(f).stem)
            i += k
        marks = names_ if self.marks.isChecked() and len(parts) > 1 else None
        return run_job(self, "파일을 병합하는 중입니다.", lambda step: ops.merge(parts, marks))


class PageView(QScrollArea):
    """Show pages one after another and color the marked spots."""

    def __init__(self, data, color):
        super().__init__(widgetResizable=True, alignment=Qt.AlignHCenter)
        self.data, self.color, self.z = data, QColor(color), 1.0
        box = QWidget()
        self.lay = QVBoxLayout(box)
        self.setWidget(box)
        self.labels, self.boxes, self.hot = [], {}, None
        self.near = {}  # where to show when a part not in this document is chosen. {list number: (page, rectangle)}
        with FZ, engine.opened(data) as d:
            self.sizes = [(p.rect.width, p.rect.height) for p in d]
        for w, h in self.sizes:
            q = QLabel(alignment=Qt.AlignHCenter)
            q.setFixedHeight(int(h * self.z))
            self.labels.append(q)
            self.lay.addWidget(q)
        self.done = set()
        self.verticalScrollBar().valueChanged.connect(self.draw)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        z = max(.3, (self.viewport().width() - 30) / max(w for w, _ in self.sizes))
        if abs(z - self.z) > .01:
            self.z = z
            self.done.clear()
            for q, (w, h) in zip(self.labels, self.sizes):
                q.setFixedHeight(int(h * z))
            if self.hot is not None:
                QTimer.singleShot(0, lambda: self.window()._show(self.hot))
        self.draw()

    def draw(self, *_):
        top = self.verticalScrollBar().value()
        r, y, near = self.devicePixelRatioF(), self.lay.contentsMargins().top(), []
        for n, q in enumerate(self.labels):  # positions are unknown before the window appears, so calculate them from heights. Otherwise every page is drawn at once
            if n not in self.done and y <= top + self.viewport().height() * 1.5 and y + q.minimumHeight() >= top - 100:
                near.append((n, q))
            y += q.minimumHeight() + self.lay.spacing()
        if not near:
            return
        with FZ, engine.opened(self.data) as d:
            for n, q in near:
                pm = d[n].get_pixmap(matrix=engine.fitz.Matrix(self.z * r, self.z * r), alpha=False)
                im = QImage(pm.samples, pm.width, pm.height, pm.stride, QImage.Format_RGB888).copy()
                p = QPainter(im)
                p.setPen(Qt.NoPen)
                for key, b in self.boxes.get(n, []):
                    c = QColor(self.color)
                    c.setAlpha(120 if key == self.hot else 55)
                    p.setBrush(c)
                    p.drawRect(QRectF(b[0], b[1], b[2] - b[0], b[3] - b[1]).adjusted(-1, -1, 1, 1).toRect() if False else
                               QRectF((b[0] - 1) * self.z * r, (b[1] - 1) * self.z * r, (b[2] - b[0] + 2) * self.z * r, (b[3] - b[1] + 2) * self.z * r))
                p.end()
                px = QPixmap.fromImage(im)
                px.setDevicePixelRatio(r)
                q.setPixmap(px)
                self.done.add(n)

    def show_at(self, key):
        self.hot = key
        self.done.clear()
        self.lay.activate()  # page heights changed to fit the window width must be applied first for positions to be right
        self.widget().resize(self.widget().width(), self.lay.sizeHint().height())
        n, b = next(((n, b) for n, bs in self.boxes.items() for k, b in bs if k == key), self.near.get(key, (0, None)))
        if b:
            self.verticalScrollBar().setValue(int(self.labels[n].y() + b[1] * self.z - self.viewport().height() / 3))
        self.draw()


def beside(a, b, diffs):
    """For each part found in only one document, where to look side by side in the other. (a's {list number: (page, rectangle)}, b's)
    Removing the changed parts leaves the same text in both documents, so the same preceding word is found by the length of the remaining text before. If none
    precedes, it is the very first word."""
    if all(d[2] and d[3] for d in diffs):
        return {}, {}
    same, ahead = ([], []), ({}, {})  # per document, the remaining words [(length of text before it, word)], and the changed words {word: length of remaining text before it}
    for me, data in enumerate((a, b)):
        gone, n = {w for d in diffs for w in d[2 + me]}, 0
        for w in ops._words(data):
            if w in gone:
                ahead[me].setdefault(w, n)
            else:
                same[me].append((n, w))
                n += len(w[0])
    out = {}, {}
    for k, d in enumerate(diffs):
        me = 0 if not d[2] else 1
        if not d[2 + me] and same[me]:
            n = ahead[1 - me][d[3 - me][0]]
            out[me][k] = same[me][max(0, bisect_left(same[me], n, key=lambda x: x[0]) - 1)][1][1:]
    return out


class Compare(Dialog):
    def __init__(self, parent, a, b, na, nb, diffs, near=({}, {}), scans=((), ()), bare=((), ())):
        """Pages of the two documents that could not be compared. scans are pages without text recognition, and bare are pages recognized but with no text found."""
        super().__init__(parent)
        self.setWindowTitle("PDF 텍스트 비교")
        self.setWindowFlag(Qt.WindowMaximizeButtonHint, True)
        theme.fit(self, 1300, 860)
        self.va, self.vb = PageView(a, "#d92d20"), PageView(b, "#0b7a4b")
        self.va.near, self.vb.near = near
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        for k, (_, _, wx, wy) in enumerate(diffs):
            for v, ws in ((self.va, wx), (self.vb, wy)):
                for w in ws:
                    v.boxes.setdefault(w[1], []).append((k, w[2]))
        self.list.setFixedWidth(270)
        left = QVBoxLayout()
        for text, pages in (("스캔 페이지는 비교하지 못했습니다. 텍스트 인식(OCR)을 실행한 후 다시 비교하세요.", scans), ("텍스트를 찾지 못한 페이지는 비교에서 제외했습니다.", bare)):
            if any(pages):
                left.addWidget(label(text + "\n" + "\n".join(
                    f"{raw(n)}: {', '.join(str(i + 1) for i in ps[:5])}페이지" + (f" 등 {len(ps)}개" if len(ps) > 5 else "") for n, ps in ((na, pages[0]), (nb, pages[1])) if ps), wrap=True))
        left.addWidget(label(f"변경된 부분 {len(diffs)}곳" if diffs else "비교할 수 있는 텍스트에는 차이가 없습니다" if any(scans) or any(bare) else "비교한 텍스트에 차이가 없습니다", "h2", True))
        left.addWidget(label("공백과 줄바꿈의 차이는 무시합니다. 이미지와 서식은 비교하지 않습니다.", "sub", True))
        left.addWidget(self.list, 1)
        left.addWidget(button("두 문서의 위치 바꾸기", self.swap, tip="변경 전 문서와 변경 후 문서의 위치를 서로 바꿉니다"))
        self.together = QCheckBox("두 문서 함께 스크롤")
        self.together.setChecked(True)
        left.addWidget(self.together)
        self.moving = False
        for a_, b_ in ((self.va, self.vb), (self.vb, self.va)):
            a_.verticalScrollBar().valueChanged.connect(lambda _, a_=a_, b_=b_: self._follow(a_, b_))
        lay = QHBoxLayout(self)
        lay.addLayout(left)
        self.heads = []  # [(title, document name)] in before, after order
        for v, n in ((self.va, na), (self.vb, nb)):
            col = QVBoxLayout()
            t = label("", "h2")
            t.setToolTip(raw(n))
            t.setMinimumWidth(50)
            self.heads.append((t, n))
            col.addWidget(t)
            col.addWidget(v, 1)
            lay.addLayout(col, 1)
        self.diffs = diffs
        self._fill()
        self.list.currentRowChanged.connect(self._show)
        if diffs:
            self.list.setCurrentRow(0)

    def _fill(self):
        for (t, n), when in zip(self.heads, ("변경 전", "변경 후")):
            t.setText(f"{when}: {raw(n)}")
        cut = lambda s: re.sub(r"(\S{16})(?=\S)", "\\1\u200b", s if len(s) < 70 else s[:69] + "…")  # lines break only at spaces, so insert invisible spaces into long words
        self.list.clear()
        self.list.ensurePolished()
        for x, y, wx, wy in self.diffs:
            it = QListWidgetItem(f"{(wx or wy)[0][1] + 1}페이지\n" + (f"변경 전: {raw(cut(x))}\n변경 후: {raw(cut(y))}" if x and y else f"삭제: {raw(cut(x))}" if x else f"추가: {raw(cut(y))}"))
            it.setSizeHint(QSize(230, self.list.fontMetrics().boundingRect(QRect(0, 0, 230, 9999), Qt.TextWordWrap, raw(it.text())).height() + 14))  # the list wraps lines without subtracting the item's inner padding, so the ends get clipped
            self.list.addItem(it)

    def swap(self):
        """Swap the before and after documents. The before document is always on the left."""
        k = self.list.currentRow()
        self.diffs = [(y, x, wy, wx) for x, y, wx, wy in self.diffs]
        self.va, self.vb = self.vb, self.va
        self.va.color, self.vb.color = self.vb.color, self.va.color
        self.heads.reverse()
        self.layout().addLayout(self.layout().takeAt(1), 1)
        self.list.blockSignals(True)
        self._fill()
        self.list.setCurrentRow(k)
        self.list.blockSignals(False)
        self._show(k)

    def _show(self, k):
        """Show the changed part in both documents. Meanwhile neither side is allowed to drag the other along."""
        self.moving = True
        self.va.show_at(k)
        self.vb.show_at(k)
        self.moving = False

    def _follow(self, a, b):
        """Scrolling one side moves the other to the same height of the same page."""
        if self.moving or not self.together.isChecked():
            return
        y = a.verticalScrollBar().value()
        n = next((i for i, q in enumerate(a.labels) if q.y() + q.height() > y), 0)
        if n >= len(b.labels):
            return
        self.moving = True
        b.verticalScrollBar().setValue(int(b.labels[n].y() + (y - a.labels[n].y()) * b.z / a.z))
        self.moving = False


IMAGES = {"png": "PNG (*.png)", "jpg": "JPG (*.jpg)"}


def image_kinds(ext):
    """File types in the image save window. The original format comes first."""
    return ";;".join([IMAGES[ext]] + [v for k, v in IMAGES.items() if k != ext])


def save_picture(b, ext, path, keep=()):
    """Save image content to match the path's extension. If the format is the same, write the original as is. keep is the original that must not be overwritten.
    Returns the path actually saved."""
    import io
    from PIL import Image
    want = Path(path).suffix.lower().lstrip(".").replace("jpeg", "jpg") or ext
    if want != ext:
        im, buf = Image.open(io.BytesIO(b)), io.BytesIO()
        if want == "jpg":
            if im.mode in ("RGBA", "LA", "P"):  # transparent parts become white
                im = im.convert("RGBA")
                back = Image.new("RGBA", im.size, "white")
                back.alpha_composite(im)
                im = back
            im.convert("RGB").save(buf, "JPEG", quality=95)
        else:
            im.save(buf, "PNG")
        b = buf.getvalue()
    return engine.write(path, b, keep)


class Photos(Dialog):
    """Show the images contained in the document and save only the chosen ones."""

    def __init__(self, parent, found, folder, name, keep=()):
        super().__init__(parent)
        self.keep = keep  # original that must not be overwritten
        self.setWindowTitle("문서 내 이미지 저장")
        theme.fit(self, 760, 560)
        self.found, self.folder, self.name = found, folder, name
        li = self.list = QListWidget()
        li.setViewMode(QListWidget.IconMode)
        li.setResizeMode(QListWidget.Adjust)
        li.setMovement(QListWidget.Static)
        li.setSelectionMode(QAbstractItemView.ExtendedSelection)
        li.setIconSize(QSize(150, 130))
        li.setGridSize(QSize(174, 178))
        for n, b, ext, w, h in found:
            pm = QPixmap()
            pm.loadFromData(b)
            it = QListWidgetItem(QIcon(pm.scaled(300, 260, Qt.KeepAspectRatio, Qt.SmoothTransformation)), f"{n + 1}페이지\n{w} x {h}, {ext.upper()}")
            it.setTextAlignment(Qt.AlignHCenter)
            li.addItem(it)
        li.itemSelectionChanged.connect(self._state)
        li.itemDoubleClicked.connect(lambda *_: self.one())
        self.said = label("", "sub")
        self.pick_btn = button("선택한 이미지 저장", self.save, "main")
        self.copy_btn = button("복사", self.copy)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(12)
        lay.addWidget(label(f"이미지 {len(found)}개를 찾았습니다. 저장할 이미지를 선택하세요.", wrap=True))
        lay.addWidget(li, 1)
        lay.addLayout(row(self.said, None, button("모두 선택", li.selectAll), self.copy_btn, self.pick_btn))
        li.setCurrentRow(0)
        self._state()

    def picked(self):
        return sorted(self.list.row(i) for i in self.list.selectedItems())

    def _state(self):
        n = len(self.picked())
        self.pick_btn.setEnabled(n > 0)
        self.copy_btn.setEnabled(n == 1)

    def copy(self):
        from PySide6.QtWidgets import QApplication
        QApplication.clipboard().setImage(QImage.fromData(self.found[self.picked()[0]][1]))
        self.said.setText("이미지를 복사했습니다.")

    def one(self):
        n, b, ext, *_ = self.found[self.picked()[0]]
        path = ask_save(self, "이미지 저장", engine.free_path(self.folder / f"{self.name}{tr(f'_{n + 1}페이지_이미지')}.{ext}"), image_kinds(ext), self.keep)
        if path:
            self._write([(b, ext, path)])

    def save(self):
        ps = self.picked()
        if len(ps) == 1:
            return self.one()
        folder = QFileDialog.getExistingDirectory(self, "이미지 저장 폴더 선택", str(self.folder))
        if folder:
            out, used = [], set()
            for k in ps:
                n, b, ext, *_ = self.found[k]
                i, p = 1, None
                while p is None or p in used or p.exists():
                    p, i = Path(folder) / f"{self.name}{tr(f'_{n + 1}페이지_이미지')}{i:02d}.{ext}", i + 1
                used.add(p)
                out.append((b, ext, engine.free_path(p)))
            self._write(out)

    def _write(self, jobs):
        for k, j in enumerate(jobs):
            try:
                path = save_picture(*j, self.keep)
            except EditError as e:
                return warn(self, f"{e}" + (f"\n\n이미지 {len(jobs)}개 중 {k}개는 이미 저장되었습니다." if k else ""))
        self.said.setText(f"'{raw(Path(path).name)}' 파일이 저장되었습니다." if len(jobs) == 1 else f"이미지 {len(jobs)}개를 저장했습니다.")


class MarkForm(QFormLayout):
    """Watermark settings. Shared by the main window and the tool window. changed is called when switching the type changes the fields."""

    def __init__(self, store, changed=lambda: None):
        super().__init__()
        self.changed = changed
        self.kind = kind = QComboBox()
        kind.addItems(["텍스트", "이미지"])
        self.text, self.tilt, self.dark = QLineEdit(placeholderText="사본, 대외비, 견본"), QSpinBox(minimum=-90, maximum=90, value=45, suffix="도"), QSpinBox(minimum=5, maximum=60, value=16, suffix=" %")
        self.pic, self.where, self.wide, self.dim, self.behind = StampPick(store, none="이미지 선택"), QComboBox(), QSpinBox(minimum=5, maximum=100, value=40, suffix=" %"), QSpinBox(minimum=5, maximum=100, value=20, suffix=" %"), QCheckBox("본문 뒤에 배치")
        self.where.addItems(sheets.PLACES)
        self.pages = QLineEdit(placeholderText="예: 1-3, 5 (비워 두면 모든 페이지에 적용)")
        self.setVerticalSpacing(9)
        self.addRow("종류", kind)
        self.tile, self.gap = QComboBox(), length(maximum=200, value=30, whole=True)
        self.tile.addItems(["한 번만 표시", "바둑판식으로 반복"])
        self.tile.currentIndexChanged.connect(lambda *_: self._show(self.kind.currentIndex()))
        for a, x in (("텍스트", self.text), ("회전 각도", self.tilt), ("불투명도", self.dark), ("이미지", self.pic), ("위치", self.where), ("크기 (페이지 너비 기준)", self.wide), ("불투명도", self.dim), ("", self.behind),
                     ("배치", self.tile), ("간격", self.gap), ("적용할 페이지", self.pages)):
            self.addRow(a, x)
        kind.currentIndexChanged.connect(self._show)
        self._show(0)

    def _show(self, k):
        for n in range(1, 9):
            self.setRowVisible(n, (n < 4) == (k == 0))
        tiled = self.tile.currentIndex() == 1
        self.setRowVisible(5, k == 1 and not tiled)  # The place is only for a single one
        self.setRowVisible(10, tiled)
        self.changed()

    def check(self):
        if self.kind.currentIndex() == 0 and not self.text.text().strip():
            raise EditError("워터마크 텍스트를 입력하세요.")
        if self.kind.currentIndex() == 1 and not self.pic.rec:
            raise EditError("워터마크로 사용할 이미지를 선택하세요.")

    def maker(self):
        """Function that adds the watermark with the current settings (content, page list) -> content."""
        tile = self.gap.value() if self.tile.currentIndex() == 1 else None
        if self.kind.currentIndex() == 0:
            words, k, deg = self.text.text().strip(), self.dark.value() / 100, self.tilt.value()
            return lambda data, ps: sheets.mark_all(data, words, k, deg, ps, tile)
        how = self.pic.png(), self.where.currentText(), self.wide.value() / 100, self.dim.value() / 100, self.behind.isChecked()
        return lambda data, ps: sheets.mark_image(data, *how, ps, tile)


def save_text(data, ext, path, keep=(), texts=None):
    """Save only the text to a Word or text file. Returns the path actually saved. texts is the per-page text already read."""
    with FZ:
        if ext == "docx":
            out = io.BytesIO()
            ops.to_word(data, out)
            out = out.getvalue()
        else:
            out = "\n\n".join(ops.plain_text(data) if texts is None else texts).replace("\n", os.linesep).encode("utf-8-sig")
    return engine.write(path, out, keep)


class ReadText(Dialog):
    """View the original and the recognized text side by side. Digits are easy to get wrong, so they get a different color."""

    def __init__(self, parent, data, name, page=0, keep=(), now=None):
        super().__init__(parent)
        self.setWindowTitle("텍스트 추출")
        self.setWindowFlag(Qt.WindowMaximizeButtonHint, True)
        theme.fit(self, 1160, 840)
        self.data, self.name, self.keep, self.now = data, name, keep, now
        self.texts = run_job(parent, "텍스트를 추출하는 중입니다.", lambda step: ops.plain_text(data))
        self.view = PageView(data, "#2350c8")
        self.box = QTextBrowser()
        html = []
        for i, t in enumerate(self.texts):
            s = re.sub(r"\d[\d,.\-]*", lambda m: f"<span style='color:{theme.WARN};font-weight:600'>{m[0]}</span>", escape(t)).replace("\n", "<br>")
            html.append(f"<p><a name='p{i}'></a><b>{i + 1}페이지</b></p><p style='line-height:155%'>{s}</p>")
        self.box.setHtml("".join(html))
        sp = QSplitter()
        for name, w in (("원본", self.view), ("추출한 텍스트", self.box)):
            side = QWidget()
            col = QVBoxLayout(side)
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(6)
            col.addWidget(label(name, "h2"))
            col.addWidget(w, 1)
            sp.addWidget(side)
        sp.setSizes([560, 560])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.addWidget(label("스캔본의 텍스트가 잘못 인식되었을 수 있습니다. 빨간색으로 표시된 숫자는 왼쪽 원본과 대조하세요.", "sub"))
        lay.addWidget(sp, 1)
        self.said = label("", "sub")
        lay.addLayout(row(self.said, None, button("모두 복사", self.copy), button("텍스트로 저장", lambda: self.save("txt")), button("Word로 저장", lambda: self.save("docx"), "main")))
        self.box.scrollToAnchor(f"p{page}")

    def copy(self):
        from PySide6.QtWidgets import QApplication
        QApplication.clipboard().setText("\n\n".join(self.texts))
        self.said.setText("복사했습니다.")

    def save(self, ext):
        path = ask_save(self, "저장", engine.free_path(Path(self.name).with_suffix("." + ext)), f"*.{ext}", self.keep, self.now)
        if path:
            try:
                path = run_job(self, "저장하는 중입니다.", lambda step: save_text(self.data, ext, path, self.keep))
                self.said.setText(f"'{raw(Path(path).name)}' 파일이 저장되었습니다.")
            except EditError as e:
                warn(self, str(e))


class FolderSearch(Dialog):
    opened = Signal(str, int, str)

    def __init__(self, parent, store):
        super().__init__(parent)
        self.setWindowTitle("폴더 내 검색")
        theme.fit(self, 760, 620)
        self.store, self.index = store, library.Index()
        self.folders = QListWidget()
        self.folders.setFixedHeight(92)
        self.folders.addItems(store.get("folders", []))
        self.q = QLineEdit(placeholderText="검색어 (입력한 단어가 모두 들어 있는 페이지만 표시)")
        self.q.returnPressed.connect(self.search)
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.itemDoubleClicked.connect(self._open)
        self.said = label(f"검색 대상 파일 {self.index.count()}개", "sub")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        lay.addWidget(label("폴더에 있는 PDF·DOCX·XLSX·TXT 파일의 내용을 검색합니다. 스캔 PDF도 검색할 수 있습니다.", wrap=True))
        lay.addLayout(row(self.folders, self._col(button("폴더 추가", self.add), button("목록에서 제거", self.drop)), stretch=0))
        lay.addLayout(row(button("검색 대상 새로 고침", self.update_index), self.said, None))
        lay.addLayout(row(self.q, button("찾기", self.search, "main"), stretch=0))
        lay.addWidget(self.list, 1)
        self.long_text = label("", "sub", True)
        self.long_btn = button("페이지가 많은 스캔 PDF도 검색", lambda: self.update_index(True), tip="페이지 수가 많으면 오래 걸릴 수 있습니다")
        lay.addLayout(row(self.long_text, self.long_btn, stretch=0))
        self._skipped()

    def _skipped(self):
        n = len(self.index.skipped())
        self.long_text.setText(f"{self.index.LONG}페이지가 넘는 스캔 PDF {n}개는 텍스트 인식과 검색에서 제외됩니다.")
        for w in (self.long_text, self.long_btn):
            w.setVisible(n > 0)

    @staticmethod
    def _col(*ws):
        c = QVBoxLayout()
        for w in ws:
            c.addWidget(w)
        c.addStretch(1)
        return c

    def _paths(self):
        return [self.folders.item(i).text() for i in range(self.folders.count())]

    def add(self):
        d = QFileDialog.getExistingDirectory(self, "검색할 폴더 선택")
        if d and d not in self._paths():
            self.folders.addItem(d)
            self.store.set("folders", self._paths())
            self.update_index()

    def drop(self):
        for it in self.folders.selectedItems():
            self.folders.takeItem(self.folders.row(it))
        self.store.set("folders", self._paths())
        self.index.prune(self._paths())  # delete right away so content of removed folders does not stay searchable
        self.list.clear()
        self.said.setText(f"검색 대상 파일 {self.index.count()}개" if self._paths() else "검색할 폴더를 추가하세요.")
        self._skipped()

    def update_index(self, long=False):
        fs = self._paths()
        if not fs:
            return self.said.setText("검색할 폴더를 추가하세요.")
        try:
            got = run_job(self, "검색 대상을 새로 고치는 중입니다.", lambda step: self.index.update(fs, step, long=long), cancel=True)
        except EditError as e:
            return warn(self, str(e))
        bad = got[1] if got else []
        self.said.setText(f"검색 대상 파일 {self.index.count()}개" + (f", 암호 설정 또는 손상으로 읽지 못한 파일 {len(bad)}개" if bad else ""))
        self.said.setToolTip("\n".join(bad[:30]))
        self._skipped()

    def search(self):
        self.list.clear()
        hits = self.index.search(self.q.text())
        for path, page, text in hits:
            it = QListWidgetItem(f"{raw(Path(path).name)}" + (f"  {page + 1}페이지" if path.lower().endswith(".pdf") else "") + f"\n{raw(text)}")
            it.setData(Qt.UserRole, (path, page))
            it.setToolTip(path)
            self.list.addItem(it)
        self.said.setText(f"{len(hits)}곳을 찾았습니다. 항목을 두 번 클릭하면 해당 파일이 열립니다." if hits else "검색 결과가 없습니다. 최근에 추가하거나 수정한 파일이 있으면 '검색 대상 새로 고침'를 클릭하세요.")

    def _open(self, it):
        path, page = it.data(Qt.UserRole)
        if path.lower().endswith(".pdf"):
            self.opened.emit(path, page, (self.q.text().split() or [""])[0])
        else:
            os.startfile(path)


class Macros(Dialog):
    """Bundle frequent tasks and run them on multiple files at once."""

    def __init__(self, parent, store, current=None):
        """current is a function returning (content, items, name) of the current document. Returns False if canceled in the prompt about unapplied input values."""
        super().__init__(parent)
        self.setWindowTitle("일괄 작업")
        theme.fit(self, 700, 480)
        self.store, self.current, self.use_current, self.macros = store, current, None, store.get("macros", [])
        self.list = QListWidget()
        self.list.setFixedWidth(190)
        self.list.currentRowChanged.connect(self._show)
        self.name = QLineEdit(placeholderText="계약서 날인")
        self.stamp = StampPick(store, none="이미지 삽입 안 함")
        self.where = QComboBox()
        self.where.addItems(["마지막 검색 결과에만 삽입", "모든 검색 결과에 삽입", "페이지 사이에 간인 찍기"])
        self.find = QLineEdit(placeholderText="(인)")
        self.number, self.clean, self.small = QCheckBox("페이지 번호 삽입"), QCheckBox("숨은 정보 제거"), QCheckBox("PDF 압축")
        self.mb = QDoubleSpinBox(minimum=.2, maximum=100, value=5, suffix=" MB 이하", decimals=1)
        self.tag = QLineEdit()
        self.stamp.changed.connect(self._tagged)
        f = QFormLayout()
        f.setVerticalSpacing(9)
        f.addRow("이름", self.name)
        f.addRow("삽입할 이미지", self.stamp)
        f.addRow("삽입 위치", self.where)
        f.addRow("찾을 내용", self.find)
        f.addRow("", self.number)
        f.addRow("", self.clean)
        f.addRow("", row(self.small, self.mb, None))
        f.addRow("파일 이름 뒤에 추가할 문구", self.tag)
        f.addRow("", label("'여러 파일에 적용'을 선택한 경우에만 사용됩니다.", "sub"))
        right = QVBoxLayout()
        right.addLayout(f)
        right.addStretch(1)
        right.addLayout(row(button("저장", self.save), button("삭제", self.delete), None))
        end = row(None, button("현재 문서에 적용", lambda: self.run(True)), button("여러 파일에 적용", lambda: self.run(False), "main"))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(14)
        lay.addWidget(label("저장한 작업을 여러 PDF에 한 번에 적용합니다. 원본은 변경되지 않습니다.", wrap=True))
        lay.addWidget(Roll(row(self._left(), right, gap=20, stretch=1)), 1)
        lay.addLayout(end)
        end.itemAt(1).widget().setEnabled(bool(current))
        self._reload(0)

    def _left(self):
        c = QVBoxLayout()
        c.addWidget(label("저장한 작업", "h2"))
        c.addWidget(self.list, 1)
        c.addWidget(button("새로 만들기", lambda: self._show(-1)))
        return c

    def _reload(self, i):
        self.list.clear()
        self.list.addItems([m["name"] for m in self.macros])
        self.list.setCurrentRow(min(i, len(self.macros) - 1))
        if not self.macros:  # with no action to select, _show is never called and the initial values are not filled in
            self._show(-1)

    def _show(self, i):
        if i < 0:
            self.list.clearSelection()
            self.list.setCurrentRow(-1) if self.list.currentRow() >= 0 else None
        m = self.macros[i] if 0 <= i < len(self.macros) else {}
        st = m.get("stamp") or {}
        self.name.setText(m.get("name", ""))
        self.stamp.rec = next((r for r in library.recent_images(self.store) if r["file"] == st.get("file")), None)
        self.stamp.lost = st if st and not self.stamp.rec else None
        self.stamp.refresh()
        self.where.setCurrentIndex({"마지막 한 곳": 0, "모두": 1, "간인": 2}.get(st.get("where"), 0))
        self.find.setText(st.get("find", "(인)"))
        self.number.setChecked(bool(m.get("number")))
        self.clean.setChecked(bool(m.get("clean")))
        self.small.setChecked(bool(m.get("target_mb")))
        self.mb.setValue(m.get("target_mb") or 5)
        self.tag.setText(m.get("tag", ""))
        if self.tag.text() != tr("_수정"):
            self._tagged()

    def _tagged(self):
        """Add '_stamped' to the file name only when inserting an image. Text typed by the user is not changed."""
        if self.tag.text() in ("", tr("_날인"), tr("_수정")):
            self.tag.setText(tr("_날인") if self.stamp.rec or self.stamp.lost else tr("_수정"))

    def now(self):
        r = self.stamp.rec or self.stamp.lost
        return dict(name=self.name.text().strip() or "이름 없는 작업", number=self.number.isChecked(), clean=self.clean.isChecked(),
                    target_mb=self.mb.value() if self.small.isChecked() else None, tag=re.sub(r'[\\/:*?"<>|]', "", self.tag.text()) or (tr("_날인") if r else tr("_수정")),
                    stamp=dict(file=r["file"], mm=r["mm"], where=("마지막 한 곳", "모두", "간인")[self.where.currentIndex()], find=self.find.text()) if r else None)

    def save(self):
        m, i = self.now(), self.list.currentRow()
        if i >= 0:
            self.macros[i] = m
        else:
            self.macros.append(m)
            i = len(self.macros) - 1
        self.store.set("macros", self.macros)
        self._reload(i)

    def delete(self):
        i = self.list.currentRow()
        if i >= 0 and ask(self, f"'{raw(self.macros[i]['name'])}' 작업을 삭제할까요?", "삭제"):
            del self.macros[i]
            self.store.set("macros", self.macros)
            self._reload(0)

    def run(self, here):
        m, imgs = self.now(), library.recent_images(self.store)
        try:
            library.macro_image(m, imgs)
        except EditError as e:
            return warn(self, str(e))
        if here:
            now = self.current()
            if not now:
                return
            data, items, name = now
            try:
                data, _, note = run_job(self, "일괄 작업을 실행하는 중입니다.", lambda step: library.run_macro(m, engine.render(data, items), name, imgs))
            except EditError as e:
                return warn(self, str(e))
            self.use_current = data, tr("_날인") if m["stamp"] else tr("_수정"), note  # the typed text is used only when applying to multiple files
            return self.accept()
        files = QFileDialog.getOpenFileNames(self, "작업할 PDF 선택", "", "PDF (*.pdf)")[0]
        files, ok = self.parent().save_first(files, "작업할 파일", "에 적용합니다")
        if not files or ok is False:
            return
        bad, made = [], []

        def work(step):
            for i, f in enumerate(files):
                step(i, len(files))
                name = Path(f).name
                try:
                    data, info = engine.load(f)
                    data, tag, note = library.run_macro(m, data, name, imgs)
                    p = engine.write(engine.output_path(f, tag), engine.seal_up(data, info), f)
                    made.append((Path(p).name, note))
                except PermissionError:
                    bad.append((name, "암호로 보호되어 건너뜀"))
                except EditError as e:
                    bad.append((name, str(e).removeprefix(f"{raw(name)}: ")))
                except Exception as e:  # keep one file from stopping the rest
                    library.log_error(e)
                    bad.append((name, "작업을 완료하지 못했습니다."))
        try:
            run_job(self, "일괄 작업을 실행하는 중입니다.", work, cancel=True)
        except EditError as e:
            return warn(self, str(e))
        left = len(files) - len(bad) - len(made)
        warn(self, self._result(bad, made, left), "작업 취소" if left else "작업 결과")
        if made and not left:
            os.startfile(str(Path(files[0]).parent))

    @staticmethod
    def _result(bad, made, left):
        """Result of the batch. Files that failed are listed first, and shrunk ones are given as a count. left is the number of files not processed due to cancel."""
        def part(title, rows, most):
            return title + "".join(f"\n{raw(a)}  {b}" for a, b in rows[:most]) + (f"\n외 {len(rows) - most}개" if len(rows) > most else "")
        made = sorted(made, key=lambda x: "(" not in x[1])  # put files with something to check, such as exceeding the target size, first
        return "\n\n".join(x for x in (f"작업을 취소했습니다. 파일 {left}개는 처리하지 않았습니다." if left else "", bad and part(f"적용하지 못한 파일 {len(bad)}개", bad, 20),
                                       part(f"새로 저장한 파일 {len(made)}개", made, 10)) if x)


ORG = ["회사명", "대표자", "사업자번호", "법인번호", "주소", "전화", "팩스", "이메일", "계좌"]
PERSON = ["성명", "생년월일", "주소", "연락처", "소속", "직위", "입사일", "이메일"]


class _Cards(QWidget):
    """Edit multiple entries with the list on the left and fields on the right."""

    def __init__(self, vault, key, names, hint, first=None):
        """first is the content to prefill when nothing has been registered."""
        super().__init__()
        self.vault, self.key, self.names = vault, key, names
        self.rows = [dict(r) for r in vault.get(key, [])] or [dict(first or {})]  # if there is nothing, provide one empty entry so it can be used right away
        self.was = [dict(r) for r in self.rows]
        self.list = QListWidget()
        self.list.setFixedWidth(180)
        self.w = {n: QLineEdit() for n in names}
        f = QFormLayout()
        f.setVerticalSpacing(8)
        self.lack = label("회사 또는 단체 이름을 입력하세요." if key == "orgs" else "성명을 입력하세요.", "warn")
        self.lack.hide()
        for n, w in self.w.items():
            f.addRow({"회사명": "회사 또는 단체 이름", "사업자번호": "사업자등록번호", "법인번호": "법인등록번호"}.get(n, n) + (" *" if n == names[0] else ""), w)
            if n == names[0]:
                f.addRow("", self.lack)
            w.textEdited.connect(self._edit)
        left = QVBoxLayout()
        left.addWidget(self.list, 1)
        left.addLayout(row(button("추가", self._add), button("삭제", self._del)))
        right = QVBoxLayout()
        self.hint = label(hint, "sub", True)
        right.addWidget(self.hint)
        right.addLayout(f)
        right.addStretch(1)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 14, 0, 0)
        lay.setSpacing(18)
        lay.addLayout(left)
        lay.addLayout(right, 1)
        self.list.currentRowChanged.connect(self._show)
        self.fill(vault.get("org", 0) if key == "orgs" else 0)

    def fill(self, at=0):
        self.list.blockSignals(True)
        self.list.clear()
        for r in self.rows:
            self.list.addItem(self._title(r))
        self.list.setCurrentRow(at)
        self.list.blockSignals(False)
        self._show(self.list.currentRow())

    def _title(self, r):
        s = r.get(self.names[0]) or "새 항목"
        same = [x for x in self.rows if x.get(self.names[0]) == s]
        more = r.get("소속") or r.get("생년월일") if len(same) > 1 else ""
        return f"{s} ({more})" if more else s

    def _lack(self, on):
        """Notice to enter a name. Shown in place of the top description so the window does not grow."""
        self.lack.setVisible(on)
        self.hint.setVisible(not on)

    def _show(self, i):
        self._lack(False)
        for n, w in self.w.items():
            w.setText(self.rows[i].get(n, "") if 0 <= i < len(self.rows) else "")
            w.setEnabled(0 <= i < len(self.rows))

    def _edit(self, _):
        i = self.list.currentRow()
        if i >= 0:
            self.rows[i] = {n: w.text().strip() for n, w in self.w.items() if w.text().strip()}  # edited by hand, so drop the automatically-saved mark
            self.list.item(i).setText(self._title(self.rows[i]))
            if self.rows[i].get(self.names[0]):
                self._lack(False)

    def edited(self):
        return [r for r in self.rows if r] != [r for r in self.was if r]

    def ready(self):
        """If an entry has no name, show that entry and return False."""
        i = next((i for i, r in enumerate(self.rows) if r and not r.get(self.names[0])), None)
        if i is None:
            return True
        self.list.setCurrentRow(i)
        self._lack(True)
        return False

    def _add(self):
        self.rows.append({})
        self.list.addItem("새 항목")
        self.list.setCurrentRow(len(self.rows) - 1)
        next(iter(self.w.values())).setFocus()

    def _del(self):
        i = self.list.currentRow()
        if i >= 0:
            del self.rows[i]
            self.list.takeItem(i)
            self._show(self.list.currentRow())

    def store(self):
        self.vault.set(self.key, [r for r in self.rows if r.get(self.names[0])])
        if self.key == "orgs":  # entries without a name are not saved, so shift the numbers down accordingly
            self.vault.set("org", sum(bool(r.get(self.names[0])) for r in self.rows[:max(0, self.list.currentRow())]))


class Profile(Box):
    def __init__(self, parent, vault, tab=0, org=None):
        """org is the company info to prefill when no company is registered."""
        super().__init__(parent, "자동 입력 정보 관리", "저장", "자주 사용하는 회사 정보와 개인 정보를 등록하면 양식을 작성할 때 자동으로 입력됩니다.", 700)
        self.vault = vault
        self.orgs = _Cards(vault, "orgs", ORG, "왼쪽 목록에서 회사나 단체를 선택하면 증명서나 견적서에 해당 정보가 자동으로 입력됩니다.", org)
        self.people = _Cards(vault, "people", PERSON, "이름을 선택하면 나머지 입력란도 채워집니다. 이름이 같은 사람은 생년월일이나 소속을 함께 등록해 구분하세요.")
        etc = QWidget()
        lay = QVBoxLayout(etc)
        lay.setContentsMargins(0, 16, 0, 0)
        self.keep = QCheckBox("입력 내용 저장 및 추천")
        self.keep.setToolTip("입력한 이름·주소 등을 이 PC에 저장하고 다음 문서를 작성할 때 추천합니다")
        self.keep.setChecked(bool(vault.get("keep")))
        from datetime import date
        from ..suggest import DATE_STYLES, date_text
        self.style = QComboBox()
        for s in DATE_STYLES:
            self.style.addItem(date_text(date.today(), s), s)
        self.style.setCurrentIndex(max(0, self.style.findData(vault.get("date_style") or DATE_STYLES[0])))
        self.wiped = label("", "sub", True)
        lay.addWidget(self.keep)
        lay.addLayout(row(label("날짜 형식"), self.style, None))
        lay.addLayout(row(button("저장된 입력 내용 삭제", self._wipe), None))
        lay.addWidget(self.wiped)
        about = label("", "sub", True)
        about.setText("이 PC에만 암호화 없이 저장됩니다. 공용 PC에서는 사용하지 마세요.")  # written run together so it all fits on a laptop screen
        lay.addWidget(about)
        lay.addStretch(1)
        self.asked = self.keep.isChecked(), self.style.currentData()  # save only the changed settings
        t = self.tabs = QTabWidget()
        t.addTab(self.orgs, "회사·단체")
        t.addTab(self.people, "개인")
        t.addTab(etc, "설정")
        t.setCurrentIndex(tab)
        self.body.addWidget(t)
        self.accepted.connect(self._save)

    def _wipe(self):
        self.vault.wipe()
        for c in (self.people,):  # must also be removed from the list shown in the window, or it comes back on save
            c.rows, c.was = [r for r in c.rows if not r.get("자동")] or [{}], [r for r in c.was if not r.get("자동")]
            c.fill()
        self.wiped.setText("저장한 입력 내용과 문서를 만들 때 자동으로 등록된 개인정보를 삭제했습니다. 직접 등록한 정보는 유지됩니다.")

    def accept(self):
        for i, c in enumerate((self.orgs, self.people)):
            if not c.ready():
                self.tabs.setCurrentIndex(i)
                return c.w[c.names[0]].setFocus()
        super().accept()

    def reject(self):
        if (self.orgs.edited() or self.people.edited()) and not ask(self, "입력한 내용을 저장하지 않고 닫을까요?", "저장 안 함", "계속 작성"):
            return
        super().reject()

    def _save(self):
        self.orgs.store()
        self.people.store()
        for k, old, now in zip(("keep", "date_style"), self.asked, (self.keep.isChecked(), self.style.currentData())):
            if now != old:
                self.vault.set(k, now)
