"""Window for creating a new document from a form. Pick a form on the left, fill the fields in the middle, and see it on the right at once."""
import io
import os
import re
from functools import cache
from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QBoxLayout, QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout, QHeaderView, QLabel, QLineEdit, QMenu,
                               QMessageBox, QScrollArea, QStyledItemDelegate, QTabWidget, QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import blanks, engine, examples, forms, formset, samples
from ..engine import EditError
from ..suggest import digits, kind_of
from . import theme
from .reading import read_any
from .tools import FILES, ORG, Profile
from .widgets import by_pause, Dialog, FZ, Fields, FontBox, Line, Popup, Roll, _Multi, ask, ask_save, button, label, may_keep, row, run_job, warn


class Sheet(QLabel):
    """Show one page fitted to the window size. Placed in a Board, it can be zoomed."""
    picked = Signal(str)  # Text of the clicked line
    board, scale = None, 0  # scale is the zoom factor. 0 fits the window
    wake = None  # Called when the mouse comes over the page

    def __init__(self):
        super().__init__(alignment=Qt.AlignCenter)
        self.setMinimumSize(260, 320)
        self.setObjectName("sheet")
        self.data, self.n, self.count = None, 0, 0
        self.again = QTimer(self, singleShot=True, interval=30, timeout=self.draw)
        self.note = ""

    def show_pdf(self, data, n=None):
        self.data, self.note = data, ""
        with FZ, engine.opened(data) as d:
            self.count = len(d)
        self.n = min(self.n if n is None else n, self.count - 1)
        self.draw()

    def say(self, text):
        self.data, self.note, self.count = None, text, 0
        self.setPixmap(QPixmap())
        self.setText(text)
        self.setWordWrap(True)
        self.draw()

    def draw(self):
        room = self.board.maximumViewportSize() if self.board else self.size()
        if not self.data:
            return self.resize(room)
        r = self.devicePixelRatioF()
        if not FZ.acquire(blocking=False):  # A PDF is being made in the background. Waiting would freeze the screen, so draw after it finishes
            return self.again.start()
        try:
            self._draw(room, r)
        finally:
            FZ.release()

    def _draw(self, room, r):
        self.again.stop()
        with engine.opened(self.data) as d:
            p = d[self.n]
            fit = min((room.width() - 32) / p.rect.width, (room.height() - 32) / p.rect.height)
            self.scale = min(self.scale, 2.5) if self.scale > fit else 0
            self.k = self.scale or fit
            pm = p.get_pixmap(matrix=engine.fitz.Matrix(self.k * r, self.k * r), alpha=False)
            im = QImage(pm.samples, pm.width, pm.height, pm.stride, QImage.Format_RGB888).copy()
        q = QPainter(im)
        q.setPen(QColor(theme.EDGE))
        q.drawRect(0, 0, im.width() - 1, im.height() - 1)
        q.end()
        px = QPixmap.fromImage(im)
        px.setDevicePixelRatio(r)
        self.setPixmap(px)
        self.resize(px.deviceIndependentSize().toSize() + QSize(32, 32) if self.scale else room)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if not self.board:
            self.draw()

    def enterEvent(self, e):
        super().enterEvent(e)
        if self.wake:
            self.wake()

    def turn(self, d):
        if self.data and 0 <= self.n + d < self.count:
            self.n += d
            self.draw()

    def mouseReleaseEvent(self, e):
        super().mouseReleaseEvent(e)
        if e.button() == Qt.LeftButton and self.data and self.pixmap():
            got = self.line_at(e.position())
            if got:
                self.picked.emit(got)

    def line_at(self, at):
        """The single line at that spot in the window."""
        size = self.pixmap().deviceIndependentSize()
        x, y = at.x() - (self.width() - size.width()) / 2, at.y() - (self.height() - size.height()) / 2
        if not FZ.acquire(timeout=.1):  # A PDF is being made in the background
            return ""
        try:
            return self._line(x, y, size)
        finally:
            FZ.release()

    def _line(self, x, y, size):
        with engine.opened(self.data) as d:
            p = d[self.n]
            q = engine.fitz.Point(x * p.rect.width / size.width(), y * p.rect.height / size.height())
            for cs in engine.page_lines(p):
                r = engine.fitz.Rect(cs[0]["r"])
                for c in cs:
                    r |= c["r"]
                if (r + (-4, -3, 4, 3)).contains(q):
                    return "".join(c["c"] for c in cs).strip()
        return ""


class Board(QScrollArea):
    """Keep the preview fitted to the window, and scroll when zoomed."""

    def __init__(self, sheet):
        super().__init__(alignment=Qt.AlignCenter, objectName="sheet")
        sheet.setMinimumSize(0, 0)
        sheet.board = self
        self.setWidget(sheet)
        self.setMinimumSize(260, 160)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.widget().draw()

    def wheelEvent(self, e):
        if e.modifiers() & Qt.ControlModifier:
            return self.zoom(1.12 if e.angleDelta().y() > 0 else 1 / 1.12, e.position())
        super().wheelEvent(e)

    def zoom(self, by, at=None):
        """Zoom by by. The content at at stays at that position. Without it, the center of the visible area is used."""
        s = self.widget()
        if not s.data:
            return
        at = at or QPointF(self.viewport().rect().center())

        def paper():
            size = s.pixmap().deviceIndependentSize()
            return (s.width() - size.width()) / 2, (s.height() - size.height()) / 2, size.width(), size.height()
        p, (x, y, w, h) = s.mapFrom(self.viewport(), at), paper()
        fx, fy = (p.x() - x) / w, (p.y() - y) / h
        s.scale = s.k * by
        s.draw()
        x, y, w, h = paper()
        self.horizontalScrollBar().setValue(round(x + fx * w - at.x()))
        self.verticalScrollBar().setValue(round(y + fy * h - at.y()))


class Guide(QScrollArea):
    """How to fill it in. If the text is long, scroll instead of enlarging the window."""

    def __init__(self, text):
        super().__init__(widgetResizable=True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setWidget(text)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.fit()

    def fit(self):
        self.setMaximumHeight(self.widget().heightForWidth(self.viewport().width()))


class Pager(QWidget):
    """Document preview and page turning."""

    def __init__(self, *extra, sheet=None):
        super().__init__()
        self.sheet, self.pages = sheet or Sheet(), label("", "sub")
        self.board = Board(self.sheet)
        self.turns = [button("이전 페이지", lambda: self.turn(-1)), button("다음 페이지", lambda: self.turn(1))]
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        for w in extra:
            lay.addWidget(w, 2)
        lay.addWidget(self.board, 3)
        self.foot = row(*self.turns, self.pages, None, gap=6)
        self.foot.setContentsMargins(16, 8, 16, 0)
        lay.addLayout(self.foot)

    def turn(self, d=0):
        self.sheet.turn(d)
        if d:
            self.board.verticalScrollBar().setValue(0)
        n = self.sheet.count
        self.pages.setText(f"{self.sheet.n + 1} / {n}페이지" if n > 1 else "")
        for b in self.turns:
            b.setVisible(n > 1)


@cache
def _seal():
    """Mark showing where to stamp in the filled-in example."""
    from PIL import Image, ImageDraw, ImageFont
    im, b = Image.new("RGBA", (240, 240), (255, 255, 255, 0)), io.BytesIO()
    g = ImageDraw.Draw(im)
    g.ellipse((8, 8, 232, 232), outline=(206, 32, 41, 255), width=12)
    try:
        g.text((120, 120), "예시", fill=(206, 32, 41, 255), font=ImageFont.truetype("malgunbd.ttf", 76), anchor="mm")
    except OSError:
        pass
    im.save(b, "PNG")
    return b.getvalue()


class Words(QWidget):
    """Fields for editing the wording originally printed on the form."""
    changed = Signal()

    def __init__(self, words=None):
        super().__init__()
        self.wait = dict(words or {})  # Wording that was edited but has no field made yet
        self.lay = QGridLayout(self)
        self.lay.setContentsMargins(0, 2, 14, 2)
        self.lay.setHorizontalSpacing(6)
        self.lay.setVerticalSpacing(8)
        self.lay.setColumnStretch(0, 1)
        self.keys, self.w, self.back = [], {}, {}

    def load(self, keys):
        """Lay out fields in the order they appear in the document. Existing fields are reused."""
        keys = list(dict.fromkeys([*keys, *self.wait, *self.w]))
        for k in [k for k in keys if k not in self.w]:
            text = self.wait.pop(k, self.plain(k))
            long = "\n" in text or len(text) > 34
            w = _Multi() if long else Line()
            if long:
                w.setFixedHeight(16 + 19 * min(7, sum(1 + len(x) // 36 for x in text.split("\n"))))
            w.setText(text)
            w.setAccessibleName("문구: " + text[:30])
            w.textChanged.connect(lambda *_, k=k: self._edited(k))
            b = button("원래대로", lambda k=k: self.w[k].setText(self.plain(k)), tip="이 문구를 양식의 기본 문구로 되돌립니다")
            self.w[k], self.back[k] = w, b
        if keys == self.keys:
            return
        self.keys = keys
        for n, k in enumerate(keys):
            for c, w in enumerate((self.w[k], self.back[k])):
                self.lay.removeWidget(w)
                self.lay.addWidget(w, n, c, Qt.AlignTop if c else Qt.Alignment())
            self.back[k].setVisible(self.w[k].text() != self.plain(k))

    @staticmethod
    def plain(k):
        return formset.FORMAL.get(k, k)

    def _edited(self, k):
        self.back[k].setVisible(self.w[k].text() != self.plain(k))
        self.changed.emit()

    def value(self):
        return {**self.wait, **{k: w.text() for k, w in self.w.items() if w.text() != self.plain(k)}}

    def reset(self):
        for k, w in self.w.items():
            if w.text() != self.plain(k):
                w.setText(self.plain(k))


_flat = lambda s: re.sub(r"\s", "", str(s))
_OWN = re.compile(r"홍길동|김하나|이두리|박세찬|최나래|한가람|정다온|홍다온|한다온|김대표|\d{4}년 \d{1,2}월|\d{1,2}월 \d{1,2}일|\d{4}[.-] ?\d{1,2}[.-] ?\d{1,2}|\d[만천억]?\s?원")  # Names, dates and amounts that must be changed in every document
_LEAD = re.compile(r"^\s*(제\d+조|\d{1,2}[.)]|[가-하][.)]|[○ㅇ•*※-])\s*")


class NewDocument(Dialog):
    def __init__(self, parent, vault, store, form_id=None):
        super().__init__(parent)
        self.setWindowTitle("새 문서 만들기")
        self.setWindowFlag(Qt.WindowMaximizeButtonHint, True)
        self.vault, self.store, self.form, self.fields = vault, store, None, None
        self.kept = getattr(parent, "form_drafts", {})  # Content being written per form. Kept until the program exits, even if the window is closed and reopened
        self.saved = getattr(parent, "form_saved", {})  # Saved content. Kept until the program exits so only mistakes can be fixed and saved again
        self.old = set(self.kept)
        self.saved_path, self.result_pdf, self.result_name, self.result_items = None, None, None, []
        self.people, self.cards = [], None  # Photos of identity cards. They live only as long as this window and are in no draft
        self.mover, self.adder = None, None  # Moving things in the preview, and the rows added to the form's table
        self.canvas = None  # (width, height, page count) if free layout on a blank document was chosen
        theme.fit(self, 1280, 860)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setRootIsDecorated(False)
        self.tree.setIndentation(0)  # The selection mark breaks in the indent area, so use the icon width instead
        self.tree.currentItemChanged.connect(self._choose)
        self.tree.itemClicked.connect(self._fold)
        self.tree.itemExpanded.connect(self._arrow)
        self.tree.itemCollapsed.connect(self._arrow)
        self.search = QLineEdit(placeholderText="양식 검색")
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName("양식 검색")
        self.search.textChanged.connect(self._find)
        self.popup = Popup(self)
        self.timer = QTimer(self, singleShot=True, interval=120, timeout=self._preview)
        cols = row(gap=0)
        cols.addWidget(self._list_side())
        cols.addWidget(self._input_side(), 5)
        cols.addWidget(self._view_side(), 6)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.cols = Roll(cols)
        lay.addWidget(self.cols, 1)
        self._fill_tree(form_id or store.get("last_form", "employ"))
        self.tree.setFocus()

    def resizeEvent(self, e):
        """If the window is so small that the three vertically split parts must be scrolled, move the file name and save button to the bottom of the window so they stay
        visible."""
        super().resizeEvent(e)
        small = self.width() < 960 or self.height() < 410
        if small != self.small:
            self.small = small
            self.foot.layout().setDirection(QBoxLayout.LeftToRight if small else QBoxLayout.TopToBottom)
            (self.layout() if small else self.right).addWidget(self.foot)
            self.cols.refresh()

    def _list_side(self):
        side = QFrame(objectName="formlist")
        side.setFixedWidth(204)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(6, 10, 6, 14)
        find = row(self.search)
        find.setContentsMargins(6, 2, 6, 6)
        sl.addLayout(find)
        self.none = label("검색 결과가 없습니다. 다른 이름으로 검색하거나 '빈 문서로 시작'을 선택하세요.", "sub", True)
        self.none.setContentsMargins(8, 0, 8, 0)
        self.none.hide()
        sl.addWidget(self.none)
        sl.addWidget(self.tree, 1)
        self.blank_btn = button("빈 문서로 시작", self._blank, tip="양식 없이 자유롭게 문서를 작성합니다")
        blank = row(self.blank_btn)
        blank.setContentsMargins(8, 8, 8, 0)
        sl.addLayout(blank)
        mine = row(button("회사 양식 등록", self._register_form, tip="회사에서 쓰는 한글, Word, Excel, PDF 양식을 등록합니다"))
        mine.setContentsMargins(8, 6, 8, 0)
        sl.addLayout(mine)
        return side

    def _input_side(self):
        self.title, self.note = label("", "h1"), label("", "sub", True)
        self.edit_btn, self.del_btn = button("양식 수정", self._edit_form, tip="입력란의 이름과 위치, 넣을 내용을 바꿉니다"), button("양식 삭제", self._delete)
        self.line_btn = button("결재란 수정", self._approval, tip="결재란의 칸 수와 이름을 바꿉니다")
        self.again = QWidget()
        self.again_text = label("", "sub")
        self.again.setLayout(row(self.again_text, button("새로 작성", self._fresh), None))
        self.hold, self.hold2 = QScrollArea(widgetResizable=True), QScrollArea(widgetResizable=True)
        for h in (self.hold, self.hold2):
            h.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.font_box, self.money_box = FontBox(self.store, self.store.get("form_font", "맑은 고딕")), QComboBox()
        self.font_box.chosen.connect(self._later)
        self.money_box.addItems(["한글", "한자", "한글과 한자"])
        self.money_box.setCurrentText(self.store.get("money_style", "한글"))
        self.money_box.setToolTip("한글: 일금 일백오십만원정\n한자: 一金 壹百五拾萬원整\n한글과 한자: 일금 일백오십만원정(金 壹百五拾萬원整)")
        self.money_box.currentTextChanged.connect(self._later)
        self.money_row = QWidget()
        self.money_row.setLayout(row(label("금액 표기"), self.money_box))
        self.more = button("기타", tip="빈 양식으로 저장하거나 입력한 내용을 지웁니다")
        menu = QMenu(self)
        self.blank_act = menu.addAction("빈 양식으로 저장 (수기 작성용)", self._save_blank)
        menu.addAction("입력 내용 모두 삭제", self._fresh)
        self.more.setMenu(menu)
        self.many_btn = button("Excel 명단으로 일괄 생성", self._many, tip="Excel 명단에 있는 사람마다 PDF를 하나씩 만듭니다")
        one = QWidget()
        l1 = QVBoxLayout(one)
        l1.setContentsMargins(0, 10, 0, 0)
        l1.setSpacing(8)
        l1.addWidget(label("입력란에 마우스 포인터를 올리면 추천 내용이 표시됩니다. 별표(*)가 붙은 항목은 반드시 입력하세요.", "sub", True))
        l1.addWidget(self.note)
        l1.addWidget(self.again)
        l1.addWidget(self.hold, 1)
        two = QWidget()
        l2 = QVBoxLayout(two)
        l2.setContentsMargins(0, 10, 0, 0)
        l2.setSpacing(8)
        l2.addWidget(label("비워 둔 문구는 인쇄되지 않습니다. { }에는 입력한 내용이 들어갑니다.", "sub", True))
        l2.addWidget(self.hold2, 1)
        self.stay = QCheckBox("다음에도 이 문구 사용")
        self.stay.setToolTip("수정한 문구를 저장하고 이 양식을 열 때마다 적용합니다")
        self.reset_btn = button("모두 원래대로", lambda: self.words.reset())
        l2.addLayout(row(self.stay, None, self.reset_btn))
        self.tabs = QTabWidget()
        self.tabs.addTab(one, "입력")
        self.tabs.addTab(two, "문구 수정")
        self.tabs.currentChanged.connect(lambda *_: self.popup.hide())
        mid = QVBoxLayout()
        mid.setContentsMargins(20, 18, 8, 14)
        mid.setSpacing(8)
        mid.addLayout(row(self.title, None, self.edit_btn, self.del_btn, gap=8))
        mid.addWidget(self.tabs, 1)
        mid.addLayout(row(label("글꼴"), self.font_box, self.money_row, None, gap=8))
        mid.addLayout(row(self.many_btn, self.line_btn, self.more, None, gap=8))
        left = QWidget()
        left.setLayout(mid)
        left.setMinimumWidth(450 if theme.room(self).width() >= 1030 else 340)
        self.font_box.setMinimumWidth(100)  # On a narrow screen, shrink the font list first
        return left

    def _view_side(self):
        self.pager = Pager()
        self.sheet, self.pages, self.turns = self.pager.sheet, self.pager.pages, self.pager.turns
        self.sheet.picked.connect(self._locate)
        self.sheet.wake = self._wake
        self.over_btn = button("업무보고서 양식으로 변경", self._to_brief)
        self.over_btn.hide()
        self.home_btn = button("기본 배치로 복원", self._put_back, "plain", tip="이동한 항목을 모두 기본 위치로 되돌립니다")
        self.home_btn.hide()
        self.pager.foot.addWidget(self.over_btn)
        self.guide = label("", "", True)
        self.guide.setOpenExternalLinks(False)
        self.guide.linkActivated.connect(lambda u: QDesktopServices.openUrl(QUrl(u)))
        self.guide.setContentsMargins(18, 12, 18, 4)
        self.guide_area = Guide(self.guide)
        self.shown = Pager(self.guide_area)
        self.use_btn = button("예시 내용으로 채우기", self._use_sample, tip="비어 있는 항목만 예시 내용으로 채웁니다. 직접 입력한 내용은 변경되지 않습니다.")
        self.shown.foot.addWidget(self.use_btn)
        self.views = QTabWidget()
        self.views.addTab(self.pager, "미리 보기")
        self.views.addTab(self.shown, "작성 예시")
        self.views.currentChanged.connect(lambda i: self._example() if i else None)
        self.views.currentChanged.connect(lambda *_: self._moved())
        zooms = row(button("", lambda: self._pager_zoom(1 / 1.25), "nav", "minus", "축소 (Ctrl+마우스 휠)"), button("", lambda: self._pager_zoom(1.25), "nav", "plus", "확대 (Ctrl+마우스 휠)"), gap=0)
        for i, s in enumerate(("미리 보기 축소", "미리 보기 확대")):
            zooms.itemAt(i).widget().setAccessibleName(s)
        corner = QWidget()
        corner.setLayout(row(self.home_btn, zooms, gap=6))  # Beside the zoom buttons, so that the page keeps its size when it appears
        corner.layout().setContentsMargins(0, 0, 10, 0)
        self.views.setCornerWidget(corner)
        self.name, self.name_mine = QLineEdit(), False
        self.name.setAccessibleName("파일 이름")
        self.name.textEdited.connect(lambda *_: setattr(self, "name_mine", True))
        self.foot, self.small = QWidget(), False
        foot = QBoxLayout(QBoxLayout.TopToBottom, self.foot)
        foot.setContentsMargins(16, 10, 16, 14)
        foot.setSpacing(10)
        foot.addLayout(row(label("파일 이름"), self.name, stretch=1), 1)
        self.open_btn = button("편집 화면에서 열기", self._open, tip="저장하기 전에 텍스트나 이미지를 삽입할 수 있습니다")
        foot.addLayout(row(None, self.open_btn, button("PDF로 저장", self._save, "main")))
        rw = QWidget()
        self.right = QVBoxLayout(rw)
        self.right.setContentsMargins(0, 8, 0, 0)
        self.right.setSpacing(0)
        self.right.addWidget(self.views, 1)
        self.right.addWidget(self.foot)
        return rw

    def _pager_zoom(self, by):
        self.views.currentWidget().board.zoom(by)

    def _fill_tree(self, pick):
        self.tree.blockSignals(True)
        self.tree.clear()
        self.pad = QPixmap(14, 14)
        self.pad.fill(Qt.transparent)
        groups, at, under = {}, None, None
        for f in forms.mine() + forms.FORMS:
            if f is forms.BLANK:
                continue
            tab = f.get("tab") or f["group"]
            if tab not in groups:
                g = groups[tab] = QTreeWidgetItem(self.tree, [tab])
                g.setFlags(Qt.ItemIsEnabled)
                ft = g.font(0)
                ft.setBold(True)
                g.setFont(0, ft)
                g.setForeground(0, QColor(theme.SUB))
            if f["group"] not in (tab, under):  # Small heading inside a tab. It cannot be selected
                under = f["group"]
                it = QTreeWidgetItem(groups[tab], [under])
                it.setFlags(Qt.NoItemFlags)
                it.setIcon(0, self.pad)
                it.setForeground(0, QColor(theme.SUB))
                it.setSizeHint(0, QSize(0, 30))
            it = QTreeWidgetItem(groups[tab], [f["name"]])
            it.setData(0, Qt.UserRole, f)
            it.setIcon(0, self.pad)
            if at is None or f["id"] == pick:
                at = it
            it.setSizeHint(0, QSize(0, 28))
        for g in groups.values():
            g.setExpanded(g is at.parent())
            self._arrow(g)
        self.tree.blockSignals(False)
        if pick == "free":
            self._show(forms.BLANK)
        else:
            self.tree.setCurrentItem(at)

    def _arrow(self, g):
        if not g.data(0, Qt.UserRole):
            g.setIcon(0, theme.icon("open_" if g.isExpanded() else "shut", theme.SUB, 14))

    def _fold(self, it, _=0):
        """Clicking a category name collapses or expands it."""
        if it.childCount():
            it.setExpanded(not it.isExpanded())

    def _find(self, word):
        """Keep only forms containing the search term. When cleared, expand only the category holding the current form."""
        word, now = word.strip(), self.tree.currentItem()
        hits = {f["id"] for f in forms.find(word, forms.mine() + forms.FORMS)}
        for i in range(self.tree.topLevelItemCount()):
            g = self.tree.topLevelItem(i)
            on, head = 0, None
            for k in range(g.childCount()):
                c = g.child(k)
                if not c.data(0, Qt.UserRole):
                    head = c
                    head.setHidden(True)
                    continue
                c.setHidden(c.data(0, Qt.UserRole)["id"] not in hits)
                on += not c.isHidden()
                if head and not c.isHidden():
                    head.setHidden(False)
            g.setHidden(not on)
            g.setExpanded(bool(word) or now is not None and now.parent() is g)
        self.none.setVisible(not hits)

    def _blank(self):
        from .canvas import Blank
        d = Blank(self, self.store)
        ok, want = d.exec(), d.wants()
        d.deleteLater()
        if ok and want:
            if self._photos() and not ask(self, "창을 닫으면 불러온 신분증 이미지가 사라집니다. 저장하지 않고 닫을까요?", "닫기"):
                return
            self.people.clear()
            self._stash()
            self.timer.stop()
            self.canvas = want
            self.accept()
        elif ok:
            self._show(forms.BLANK)

    def _choose(self, it, _=None):
        f = it.data(0, Qt.UserRole) if it else None
        if f:
            self._show(f)

    def _show(self, f):
        if f is forms.BLANK:  # It is in no category, so clear the selection mark in the left list
            self.tree.blockSignals(True)
            self.tree.setCurrentItem(None)
            self.tree.blockSignals(False)
        self.popup.hide()  # Do not leave suggestions for a field about to disappear
        self._stash()
        self.form, mine, id = f, bool(f.get("mine")), f["id"]
        done = id not in self.kept and id in self.saved
        got, start = self.saved[id] if done else self.kept.get(id, {}), forms.start_values(f, self.vault)
        saved = self.store.get("form_words", {}).get(id, {})
        self.name_mine, self.sampled = bool(got.get("name")), dict(got.get("sampled", {}))
        now = {**got["values"], **self._org(f, got["values"], got.get("first", {}), start)} if got.get("values") else start
        self.fields = Fields(f["fields"], now, self.vault, self.store, self.popup, "right", examples.get(f).get("texts", {}), None if self.vault.get("orgs") else self._register, None if f.get("mine") else forms.seals(f))
        self.fields.first, self.fields.wrote = start, {k: list(v) for k, v in got.get("wrote", {}).items()}
        self.fields.mine = mine
        self.fields.picked(got.get("stamps"))
        self.fields.auto, self.fields.by = map(dict, got.get("auto", ({}, {})))
        self.fields.who = dict(got.get("who", {}))
        if done:  # Picking another person in a saved document leaves none of the previous person's information
            self.fields.settle()
        self.fields.changed.connect(self._later)
        if self.name_mine:
            self.name.setText(got["name"])
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 2, 14, 2)
        self.cards = None
        if f.get("cards"):
            from .idcard import Cards
            self.cards = Cards(self.people, lambda: (self.form, self.fields.values()), self.store)
            self.cards.changed.connect(self._later)
            self.fields.changed.connect(self.cards.refresh)
            lay.addWidget(self.cards)
        lay.addWidget(self.fields)
        self.adder, self.kept_rows = None, []
        if any((b[2] if b[0] == "if" else b)[0] in ("table", "sides", "card") for b in f["blocks"]):
            from .placework import Adder
            self.kept_rows = self.store.get("form_rows", {}).get(id, [])
            self.adder = Adder(f, got.get("rows", self.kept_rows), self.vault)
            self.adder.changed.connect(self._later)
            lay.addSpacing(8)
            lay.addWidget(self.adder)
        if f is forms.BLANK:
            from .canvas import Outline
            self.outline = Outline(self.fields.w["내용"], self.store)
            lay.addWidget(self.outline)
        lay.addStretch(1)
        self.hold.setWidget(box)
        self.words = Words(got.get("words", saved))
        self.words.changed.connect(self._later)
        box2 = QWidget()
        lay2 = QVBoxLayout(box2)
        lay2.setContentsMargins(0, 0, 0, 0)
        lay2.addWidget(self.words)
        lay2.addStretch(1)
        self.hold2.setWidget(box2)
        self.stay.setChecked(got.get("stay", bool(saved or self.kept_rows)))
        self.title.setText(f["name"])
        self.note.setText(f.get("note", ""))
        self.note.setVisible(bool(f.get("note")))
        self.again_text.setText("방금 저장한 내용을 불러왔습니다." if done and got.get("made") else "이전에 작성하던 내용을 불러왔습니다.")
        self.again.setVisible(done or id in self.old and bool(got))
        self.base = self._now() if done else None  # Compare whether anything changed since saving
        self.del_btn.setVisible(mine)
        self.edit_btn.setVisible(mine)
        self.line_btn.setVisible(forms.approval(f) is not None)
        self.tabs.setCurrentIndex(0)
        self.tabs.setTabVisible(1, not mine)  # For a form made from my PDF, page content is edited in the editing view
        self.views.setCurrentIndex(0)
        self.views.setTabVisible(1, not mine and f is not forms.BLANK)
        self.many_btn.setVisible(f is not forms.BLANK and not self.cards)
        self.open_btn.setVisible(not self.cards)  # A document being edited has a recovery file, where photos of identity cards must not be kept
        self.blank_act.setVisible(f is not forms.BLANK)
        self.money_row.setVisible(any("한글}" in str(b) or b[0] == "total" for b in f["blocks"]))
        self.sheet.n = self.sheet.scale = self.shown.sheet.scale = 0
        self.can_move = not any(f.get(k) for k in ("mine", "piece", "cards")) and not any(b[0] == "home" for b in f["blocks"])
        self.sheet.setToolTip("미리 보기에서 내용이나 문구를 클릭하면 해당 항목으로 이동해 편집할 수 있습니다" + ("\n항목을 드래그하면 인쇄 위치를 변경할 수 있습니다" if self.can_move else ""))
        if self.mover:
            self.mover.forget()
        self._preview()

    def _now(self):
        """Content to restore when the window is reopened."""
        f = self.fields
        return dict(values=f.values(), stamps=f.picked(), words=self.words.value(), name=self.name.text() if self.name_mine else "", stay=self.stay.isChecked(),
                    auto=(f.auto, f.by), who=f.who, first=f.first, sampled=self.sampled, wrote=f.wrote, rows=self._rows())

    def _rows(self):
        """Rows added to the form's table."""
        return self.adder.value() if self.adder else []

    def _extra(self):
        """What was typed into the added rows."""
        rows = self._rows()
        if not rows:
            return {}
        from .. import placing
        return placing.values(rows)

    def _place(self):
        """How far each part of this form was moved {part: (right, down)}."""
        got = self.store.get("form_place", {}).get(self.form["id"], {}) if self.can_move else {}
        return {k: v for k, v in got.items() if isinstance(v, (list, tuple)) and len(v) == 2 and all(isinstance(x, (int, float)) for x in v)}

    def _form(self):
        """The form with its added rows and moved parts."""
        rows, place = self._rows(), self._place()
        if not rows and not place:
            return self.form
        from .. import placing
        return placing.dress(self.form, rows, place)

    def _wake(self):
        """Get ready to move things once the mouse comes over the preview."""
        if self.mover is None and self.form and self.can_move:
            from .placework import Mover
            self.mover = Mover(self)

    def _moved(self):
        """Offer to put everything back only while something is moved."""
        self.home_btn.setVisible(not self.views.currentIndex() and bool(self._place()))

    def _put_back(self):
        """Move everything back to where the form has it."""
        self._wake()
        self.mover.reset()

    def _same(self):
        """Whether nothing changed since the saved content was loaded."""
        self.fields.commit()
        now = self._now()
        return bool(self.base) and all(now[k] == self.base[k] for k in ("values", "stamps", "words", "name", "rows"))

    def _stash(self):
        """Keep the content being written."""
        if self.form:
            self.fields.commit()
            now = self._now()
            self.kept.pop(self.form["id"], None)  # Put the last used form at the end
            if not self._same() and (self.form["id"] in self.saved or self.fields.touched() or now["words"] != self.store.get("form_words", {}).get(self.form["id"], {}) or self.name_mine or self.adder and self.adder.touched(self.kept_rows)):
                self.kept[self.form["id"]] = now

    def _org(self, form, now, first, start):
        """Fields to fill with newly registered company info. Fill only those empty from the start or filled by the example and unedited; those the user cleared stay
        empty."""
        blank = lambda k: now[k] == self.sampled.get(k) if now.get(k) else not first.get(k)
        got = {f.key: start[f.key] for f in form["fields"] if any("{" + k + "}" in f.default for k in ORG) and start[f.key] and blank(f.key)}
        self.sampled = {k: v for k, v in self.sampled.items() if k not in got}
        return got

    def _register(self):
        """Register the typed company info as autofill info and fill the empty company fields."""
        now, left, org = self.fields.values(), [f.key for f in self._left()], {}
        for f in self.form["fields"]:
            k = f.default.strip("{}")
            if k in ORG and f.default == "{" + k + "}" and f.key not in left and now[f.key].strip():
                org.setdefault(k, now[f.key].strip())
        d = Profile(self, self.vault, org=org)
        ok = d.exec()
        d.deleteLater()
        if ok and self.vault.get("orgs"):
            start = forms.start_values(self.form, self.vault)
            for k, v in self._org(self.form, self.fields.values(), self.fields.first, start).items():
                self.fields.put(k, v)
            self.fields.first = start
            self.fields.org_btn.hide()

    def _photos(self):
        return any(p.front or p.back for p in self.people)

    def reject(self):
        if self._photos() and not ask(self, "창을 닫으면 불러온 신분증 이미지가 사라집니다. 저장하지 않고 닫을까요?", "닫기"):
            return
        self.people.clear()
        self._stash()
        self.timer.stop()
        super().reject()

    def _fresh(self):
        """Clear the input and start over."""
        if (not self._same() and (self.fields.touched() or self.adder and self.adder.touched(self.kept_rows)) or self.cards and self._photos()) and not ask(self, "입력한 내용을 모두 삭제하고 새로 작성할까요?", "모두 삭제"):
            return
        f, self.form = self.form, None
        self.kept.pop(f["id"], None)
        self.saved.pop(f["id"], None)
        if self.cards:
            self.people.clear()
        self._show(f)

    def _later(self, *_):
        self.timer.start()

    def _values(self):
        return {**self.fields.values(), **self._extra(), **self._look(), **({"_신분증": self.people} if self.cards else {})}

    def _look(self):
        """The input, plus the separately set amount notation and approval line."""
        out, lines = {"_금액": self.money_box.currentText()}, self.store.get("approval", {})
        if forms.approval(self.form) is not None and (own := lines.get(self.form["id"], lines.get("all"))) is not None:
            out["_결재"] = own
        return out

    def _approval(self):
        """Change the cells of the approval line. Also used for documents made next."""
        from .formreg import Approval
        id, words = self.form["id"], self.words.value()
        d = Approval(self, self._look().get("_결재", [words.get(n, n) for n in forms.approval(self.form)]))
        if d.exec():
            lines = dict(self.store.get("approval", {}))
            if d.every.isChecked():
                lines = {} if d.reset else {"all": d.names}
            else:
                lines[id] = forms.approval(self.form) if d.reset else d.names
            self.store.set("approval", lines)
            self._preview()
        d.deleteLater()

    def _register_form(self):
        """Pick a form file used by the company, review its fields and register it."""
        path, _ = QFileDialog.getOpenFileName(self, "등록할 양식 선택", self.store.get("open_dir", ""), FILES)
        if not path:
            return
        try:
            got = read_any(self, path)
            if not got or got[1].encrypted and not ask(self, "암호로 보호된 문서입니다. 양식은 암호 없이 이 PC에 저장됩니다. 계속할까요?", "계속"):
                return
            found = run_job(self, "입력란을 찾는 중입니다.", lambda step: blanks.for_form(got[0]))
        except EditError as e:
            return warn(self, str(e))
        if found is not None:
            self.store.set("open_dir", str(Path(path).parent))
            self._ask_form(got[0], Path(path).stem, found)

    def _edit_form(self):
        f = self.form
        try:
            data = Path(f["mine"], "form.pdf").read_bytes()
        except OSError:
            return warn(self, "양식 파일을 열지 못했습니다. 양식을 다시 등록하세요.")
        self._ask_form(data, f["name"], f["blanks"], f)

    def _ask_form(self, data, name, found, old=None):
        """Open the window for reviewing fields, and once registered, show that form."""
        from .formreg import Register
        d = Register(self, data, name, found, old["name"] if old else "")
        ok = d.exec()
        d.deleteLater()
        if ok:
            id, draft = "mine:" + d.saved, None
            if old:
                self._stash()
                draft = self.kept.get(old["id"])
            for k in [k for k in {*self.kept, *self.saved} if k.casefold() == id.casefold() or old and k == old["id"]]:
                self.kept.pop(k, None)
                self.saved.pop(k, None)
            if old or self.form and self.form["id"].casefold() == id.casefold():  # Do not keep again what was typed in the fields from before the change
                self.form = None
            new = next((f for f in forms.mine() if f["id"] == id), None)
            if draft and new:  # Keep what was typed in fields whose name and content are unchanged
                was = {f.key: (f.kind, f.default) for f in old["fields"]}
                keep = {f.key: draft["values"][f.key] for f in new["fields"] if f.key in draft["values"] and was.get(f.key) == (f.kind, f.default)}
                if keep:
                    self.kept[id] = dict(values={**forms.start_values(new, self.vault), **keep})
            self.search.clear()
            self._fill_tree("mine:" + d.saved)

    def _seals(self):
        """Stamp to put in the document. My forms and the certificate of seal in use pick separately for each stamp spot."""
        return self.fields.stamps(), 18

    def _make(self, quick=False, seen=None, values=None):
        png, mm = self._seals() if values is None else (None, 18)  # No stamp on a blank form to be filled by hand
        with FZ:
            return forms.make(self._form(), values or self._values(), self.font_box.currentText(), png, mm, quick, self.words.value(), seen)

    def _preview(self):
        if not self.name_mine:
            self.name.setText(forms.file_name(self.form, self.fields.values()))
        self.seen = {}
        try:
            self.sheet.show_pdf(self._make(True, self.seen))
        except EditError as e:
            self.sheet.say(self._where(e))
        self.words.load(self.seen)
        self._turn(0)
        self._moved()
        if self.mover:
            self.mover.fresh()

    def _turn(self, d):
        self.pager.turn(d)
        if (told := forms.sheets_told(self.form, self._values())) and self.sheet.data:  # How many pieces a sheet holds, so no paper is wasted
            self.pages.setText("   ".join(x for x in (self.pages.text(), told) if x))
        over = bool(self.form.get("one")) and self.sheet.count > 1
        self.over_btn.setVisible(over)
        if over:
            self.pages.setText(f"{self.sheet.n + 1} / {self.sheet.count}페이지. 내용이 한 페이지에 들어가지 않습니다. 내용을 줄이거나 양식을 바꾸세요.")

    def _to_brief(self):
        """Move a report longer than one page to the work report form."""
        self._stash()
        v, f = self.fields.values(), next(f for f in forms.FORMS if f["id"] == "brief")
        if "brief" in self.kept and not ask(self, "작성 중이던 업무보고서가 있습니다. 기존 내용을 현재 입력한 내용으로 덮어쓸까요?", "덮어쓰기"):
            return
        self.kept["brief"] = dict(values={**forms.start_values(f, self.vault), **{x.key: v[x.key] for x in f["fields"] if v.get(x.key)}}, sampled=dict(self.sampled), wrote=self.fields.wrote)
        self._pick(f)

    def _pick(self, f):
        for i in range(self.tree.topLevelItemCount()):
            g = self.tree.topLevelItem(i)
            for k in range(g.childCount()):
                if (g.child(k).data(0, Qt.UserRole) or {}).get("id") == f["id"]:
                    g.setExpanded(True)
                    return self.tree.setCurrentItem(g.child(k))

    def _locate(self, text):
        """Move to the field where the text clicked in the preview can be edited. Returns whether there is one."""
        now, money = self.fields.values(), {f.key for f in self.form["fields"] if f.kind == "money"}
        t = _flat(text)
        if not t or self.form.get("mine"):
            return False
        if self.adder and (w := self.adder.find(t, {_flat(v) for v in now.values() if isinstance(v, str)})):
            self.tabs.setCurrentIndex(0)
            self.hold.ensureWidgetVisible(w)
            w.setFocus()
            return True
        items = [(0, k, _flat(v)) for k, v in now.items() if isinstance(v, str)]
        items += [(0, k, f"{n:,}") for k in money if (n := digits(now[k])) is not None]
        items += [(0, k, _flat(x)) for k, v in now.items() if isinstance(v, list) for r in v for x in r]
        items += [(1, k, _flat(v)) for k, v in self.seen.items()]
        items = [(side, k, v) for side, k, v in items if v]
        best = None
        for s in dict.fromkeys((t, _flat(_LEAD.sub("", text)))):  # Leading numbers and symbols may have been added at print time
            same, longer = [x for x in items if x[2] == s], list(dict.fromkeys((side, k) for side, k, v in items if s and s in v))
            best = best or (same[0][:2] if same else longer[0] if len(longer) == 1 else None)  # If the words appear in several wordings, do not move
        if not best and (part := [x for x in items if x[2] in t and len(x[2]) > 3 - (x[0] == 0)]):
            best = max(part, key=lambda x: len(x[2]))[:2]
        if best:
            side, k = best
            if self.adder:
                self.adder.aim(k)
            if side and len(x := {m.removesuffix("한글") for m in re.findall(r"\{(.+?)\}", k)}) == 1:
                f, bare = next((f for f in self.form["fields"] if f.key in x), None), lambda s: re.sub(r"[\W_]", "", s)
                if f and (f.key in money or bare(re.sub(r"\{.+?\}", "", k)) in ("", bare(f.key), bare(f.label))):  # A line with only the field name and the typed value
                    side, k = 0, f.key
            w = self.words.w.get(k) if side else self.fields.w[k]
            if w:
                area = self.hold2 if side else self.hold
                self.tabs.setCurrentIndex(side)
                for lay in (self.words.lay, area.widget().layout()):  # On a tab opened for the first time field positions are not set yet, so lay it out first
                    lay.activate()
                QApplication.sendEvent(area, QEvent(QEvent.LayoutRequest))
                area.ensureWidgetVisible(w)
                w.setFocus()
                return True
        return False

    def _show_field(self, w):
        """Move to the input w of the form."""
        self.tabs.setCurrentIndex(0)
        self.hold.ensureWidgetVisible(w)
        w.setFocus()
        return True

    # ----- filled-in example -----
    def _example(self):
        e = examples.get(self.form)
        laws = ", ".join(f'<a href="{x["url"]}" style="color:{theme.ACCENT}">{x["name"]}</a>' for x in e.get("law", []))
        lines = "".join(f'<li style="margin-bottom:3px">{x}</li>' for x in e.get("guide", []))
        self.guide.setText(("<b>작성 방법</b>" + f'<ul style="margin:4px 0 0 -22px">{lines}</ul>' if lines else "예시에 나오는 인물과 회사는 가상입니다.") + (f"관련 법령: {laws}" if laws else ""))
        self.guide_area.fit()
        self.guide_area.verticalScrollBar().setValue(0)
        try:
            with FZ:
                self.shown.sheet.show_pdf(forms.make(self.form, {**samples.values(self.form), **self._look()}, self.font_box.currentText(), _seal(), 16, True), 0)
        except EditError as x:
            self.shown.sheet.say(str(x))
        self.shown.turn(0)

    def _use_sample(self):
        """Fill only fields not typed by hand with examples. Auto-inserted company info and today's date are left as is."""
        v, now, first = samples.values(self.form), self.fields.values(), self.fields.first
        for f in self.form["fields"]:
            auto = any("{" + k + "}" in f.default for k in forms.ORG_KEYS)
            if f.kind == "choice" and "동의함" in f.hint:  # Whether to consent is for the person to decide
                continue
            typed = f.kind == "items" and now[f.key] != self.fields.same(f.key, first.get(f.key) or []) and any(x for r in now[f.key] for x in r)
            empty = not typed and not forms._filled(f, now[f.key]) if f.kind == "items" else f.kind != "stamp" and (not str(now[f.key]).strip() or now[f.key] == first.get(f.key) and not auto)
            if empty and v.get(f.key) and v[f.key] != now[f.key]:
                self.fields.put(f.key, self.fields.same(f.key, v[f.key]))
                if f.kind != "choice":
                    self.sampled[f.key] = v[f.key]
        self.views.setCurrentIndex(0)
        self._later()

    def _left(self):
        """Names of fields filled with examples and not edited."""
        now, same = self.fields.values(), self.fields.same
        return [f for f in self.form["fields"] if f.key in self.sampled and same(f.key, now[f.key]) == same(f.key, self.sampled[f.key])]

    def _texts_left(self):
        """Fields where sample sentences with names, dates or amounts were inserted and not edited. Fields filled by the example are excluded."""
        now, left = self.fields.values(), self._left()
        return [f for f in self.form["fields"] if f not in left and any(s in now[f.key] and _OWN.search(s) for s in self.fields.wrote.get(f.key, ()))]

    def _leftover(self, skip=()):
        """Text reporting unedited example content and sample sentences separately. [(field, notice)] skip is fields not to check."""
        both = [(what, [f for f in left if f.key not in skip]) for what, left in (("예시 내용", self._left()), ("예문", self._texts_left()))]
        return [(left[0].key, f"수정하지 않은 {what}이 있습니다: " + ", ".join(f.label for f in left)) for what, left in both if left]

    # ----- save -----
    def _ready(self, yes):
        self.fields.commit()
        v = self.fields.values()
        bad = self._leftover()
        bad += forms.problems(self._form(), {**v, **self._extra()})
        if self.cards:
            if not self._photos():
                return warn(self, "신분증 사진을 먼저 불러오세요.")
            if any(p.front and not p.front.number and self.cards._number(True) for p in self.people):
                from .idcard import UNSURE
                bad.append(("번호 가리기", UNSURE))
        if bad:
            text = "\n".join("- " + m.replace("\n", " ") for _, m in bad[:9]) + (f"\n- 그 밖에 {len(bad) - 9}건" if len(bad) > 9 else "")
            if not ask(self, "저장하기 전에 확인하세요.\n\n" + text, yes, "돌아가서 수정"):
                self.tabs.setCurrentIndex(0)
                w = self.fields.w.get(bad[0][0]) or self.adder.edit(bad[0][0])
                self.hold.ensureWidgetVisible(w)
                w.setFocus()
                return None
        try:
            return self._make()
        except EditError as e:
            warn(self, self._where(e))
            return None

    def _where(self, e):
        """Also report the names of fields with unprintable characters."""
        odd = forms.odd_letters(self._form(), self._values(), self.font_box.currentText())
        return "\n".join(f"현재 글꼴로는 '{lb}' 항목에 있는 일부 문자({' '.join(cs[:8])})를 표시할 수 없습니다." for lb, cs in odd[:5]) + "\n다른 글꼴을 선택하거나 해당 문자를 바꾸세요." if odd else str(e)

    def _done(self):
        """Keep content for next time only after a document is made."""
        id, used = self.form["id"], self.store.get("form_used", {})
        if self.fields.touched() and may_keep(self, self.vault):
            self.fields.remember({x for x in self.sampled.values() if isinstance(x, str)})
        self.store.set("last_form", id)
        used = {k: round(n * .9, 3) for k, n in used.items() if n > .05}  # Older use counts for less and less, so what was used lately and often comes first
        self.store.set("form_used", {**used, id: used.get(id, 0) + 1})
        self.store.set("form_font", self.font_box.currentText())
        self.store.set("money_style", self.money_box.currentText())
        self._keep_words()
        self.kept.pop(id, None)
        self.saved[id] = {**self._now(), "made": bool(self.saved_path)}
        self.people.clear()
        self.form = None  # Do not keep the used content again
        self.timer.stop()
        self.accept()

    def _keep_words(self):
        """If 'Use this wording next time' is checked, save the edited wording. Otherwise use it only this time and leave the previously saved wording."""
        if self.stay.isChecked():
            id, w = self.form["id"], self.words.value()
            words = {k: x for k, x in self.store.get("form_words", {}).items() if k != id}
            self.store.set("form_words", {**words, id: w} if w else words)
            rows = {k: x for k, x in self.store.get("form_rows", {}).items() if k != id}
            names = [{**r, "value": ""} for r in self._rows() if r["label"].strip()]
            if names or len(rows) < len(self.store.get("form_rows", {})):
                self.store.set("form_rows", {**rows, id: names} if names else rows)

    def _file(self):
        s = re.sub(r"\s+", " ", re.sub(r'[\\/:*?"<>|]', " ", self.name.text()))  # Characters not allowed in file names
        return re.sub(r"(\.pdf)+$", "", s.strip(), flags=re.I).strip(" .") or self.form["name"]

    def _ask_path(self, name):
        folder = self.store.get("form_dir") or os.path.join(os.path.expanduser("~"), "Documents")
        return ask_save(self, "PDF로 저장", engine.free_path(Path(folder) / (name + ".pdf")))

    def _write(self, path, data):
        """Save and return the path actually saved. If a file of the same name appeared meanwhile, it is the numbered path. If it cannot be saved, report it and return
        an empty string."""
        try:
            path = engine.write(path, data)
        except EditError as e:
            warn(self, str(e))
            return ""
        self.store.set("form_dir", str(Path(path).parent))
        return path

    def _save(self):
        data = self._ready("이대로 저장")
        path = data and self._ask_path(self._file())
        path = path and self._write(path, data)
        if path:
            self.saved_path = path
            self._done()

    def _open(self):
        data = self._ready("이대로 열기")
        if data and self.parent().may_leave():  # Cancelling returns to the writing window
            self.result_pdf, self.result_items = self._loose(data)
            self.result_name = self._file()
            self._done()

    def _loose(self, data):
        """The PDF without stamps, and the stamp images. So that stamps can be moved or resized in the editing view."""
        png, mm = self._seals()
        if not png:
            return data, []
        if self.form.get("mine"):
            items = [x for b in self.form["blanks"] if b.kind == "stamp" and b.label in png for x in blanks.items_for(b, None, "", *png[b.label])]
        else:  # The only images that go into a form are stamps
            items = []
            for k, (one, _) in png.items():  # With two stamps, build with one at a time to learn which image is where
                with FZ, engine.opened(data if len(png) == 1 else forms.make(self._form(), self._values(), self.font_box.currentText(), {k: png[k]}, mm, False, self.words.value())) as d:
                    items += [engine.Picture(p.number, x0, y0, x1 - x0, y1 - y0, one, stamp=True) for p in d for x0, y0, x1, y1 in (i["bbox"] for i in p.get_image_info())]
        return self._make(values={**self._values(), "_도장": [*png]}), items

    def _save_blank(self):
        """A blank form that can be printed and filled by hand."""
        try:
            data = self._make(values={**forms.blank_values(self.form, self.vault), **(self.adder.blank() if self.adder else {}), **{k: v for k, v in self._look().items() if k == "_결재"}})
        except EditError as e:
            return warn(self, str(e))
        path = self._ask_path(self.form["name"] + "_빈 양식")
        path = path and self._write(path, data)
        if path:
            self._keep_words()
            os.startfile(path)

    def _delete(self):
        if ask(self, f"'{self.form['name']}' 양식을 삭제할까요?\n이미 만든 PDF 파일은 삭제되지 않습니다.", "삭제"):
            forms.delete_mine(self.form)
            self.kept.pop(self.form["id"], None)
            self.saved.pop(self.form["id"], None)
            self.form = None
            self._fill_tree("employ")

    def _many(self):
        self.fields.commit()
        d = Many(self, self._form(), self._values(), self.font_box.currentText(), *self._seals(), self.words.value())
        d.exec()
        f = self.fields
        for k in sorted(d.typed, key=lambda k: k not in f.told):  # Common values typed in the roster window stay on the new document screen too. If the name changed, clear the previous person's info first
            self.adder.put(k, d.v[k]) if k not in f.w else f.put(k, d.v[k])
            if k in f.by and f.by[k] != f._called(k):
                f.fill_person(k)
        d.deleteLater()


class _Same(QStyledItemDelegate):
    """Let values that go identically into every document be typed right in the table."""

    def initStyleOption(self, o, i):
        super().initStyleOption(o, i)
        t = self.parent()
        if t.pick.item(i.row(), 0).checkState() == Qt.Unchecked:
            o.text = ((i.data() or "").strip() or "비어 있음").replace("\n", " ")

    def createEditor(self, parent, o, i):
        f = self.parent().fs[i.row()]
        if f.kind in ("choice", "check"):
            w = QComboBox(parent)
            w.addItems(f.hint.split(",") if f.kind == "choice" else ["", "표시"])
            w.activated.connect(lambda *_: self.commitData.emit(w))
        elif f.multi:
            w = _Multi()
            w.setParent(parent)
            w.setPlaceholderText(f.hint)
        else:
            w = Line(parent, placeholderText=f.hint)
        w.setAccessibleName(f.label)
        return w

    def updateEditorGeometry(self, w, o, i):
        super().updateEditorGeometry(w, o, i)
        if isinstance(w, _Multi):  # Multi-line fields are widened downward
            w.resize(w.width(), 96)
            w.move(w.x(), max(0, min(w.y(), w.parent().height() - 96)))


class Many(Dialog):
    """Make one document for each row of an Excel roster."""

    def __init__(self, parent, form, values, font, png, mm, words):
        super().__init__(parent)
        self.typed = set()  # typed is the common fields typed in this window
        self.form, self.v, self.look, self.words, self.rows, self.plan = form, dict(values), (font, png, mm), words, None, []
        self.setWindowTitle("Excel 명단으로 일괄 생성")
        self.setFocusPolicy(Qt.ClickFocus)  # While typing in the table, clicking an empty spot or a disabled button in the window also ends input
        theme.fit(self, 780, 660)
        self.fs = [f for f in form["fields"] if f.kind != "stamp"]
        own = set(forms.personal(form))
        t = self.pick = QTableWidget(len(self.fs), 2)
        t.setHorizontalHeaderLabels(["명단에서 가져올 항목", "모든 문서에 공통으로 넣을 내용"])
        t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        t.verticalHeader().hide()
        t.verticalHeader().setDefaultSectionSize(28)
        t.setEditTriggers(QAbstractItemView.AllEditTriggers)
        t.setItemDelegateForColumn(1, _Same(self))
        t.setSelectionMode(QAbstractItemView.NoSelection)
        for i, f in enumerate(self.fs):
            it = QTableWidgetItem(f.label + (" *" if f.need else ""))
            it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if f.key in own else Qt.Unchecked)
            t.setItem(i, 0, it)
            t.setItem(i, 1, QTableWidgetItem())
        t.itemChanged.connect(self._chosen)
        r = self.list = QTableWidget(0, 4)
        r.setHorizontalHeaderLabels(["Excel 행", "파일 이름", "금액", "확인할 내용"])
        r.verticalHeader().hide()
        r.setEditTriggers(QAbstractItemView.NoEditTriggers)
        r.setSelectionBehavior(QAbstractItemView.SelectRows)
        r.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)  # Let rows made taller than the list by a long notice be seen to the end
        for c, w in ((0, 74), (1, 230), (2, 150)):
            r.setColumnWidth(c, w)
        r.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        r.horizontalHeader().sectionResized.connect(r.resizeRowsToContents, Qt.QueuedConnection)  # Wrap long notices and show them in full
        self.lock = QCheckBox("생년월일 6자리를 열기 암호로 설정 (예: 900102)")
        self.lock.setVisible(any(f.key in ("생년월일", "주민등록번호") for f in self.fs))
        self.lock.toggled.connect(self._plan)
        self.said, self.go = label("", "sub", True), button("PDF 생성", self._go, "main")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(10)
        lay.addWidget(label(f"{form['name']} 일괄 생성", "h2"))
        lay.addWidget(label("명단에 있는 사람마다 PDF를 하나씩 만듭니다. 명단에서 가져올 항목을 선택하세요.", wrap=True))
        lay.addWidget(t, 3)
        lay.addLayout(row(button("명단 양식 저장 (.xlsx)", self._give), button("작성한 명단 선택", self._take), None))
        lay.addWidget(r, 3)
        lay.addLayout(row(self.lock, None))
        lay.addLayout(row(self.said, button("닫기", self.reject), self.go, stretch=0))
        self._chosen()

    def own(self):
        return [f.key for i, f in enumerate(self.fs) if self.pick.item(i, 0).checkState() == Qt.Checked]

    def _chosen(self, it=None):
        if it is not None and it.column():
            f = self.fs[it.row()]
            self.v[f.key] = it.text() if f.kind == "choice" else it.text().strip()  # The empty value of a choice field is a single space
            self.typed.add(f.key)
        self.pick.blockSignals(True)
        for i, f in enumerate(self.fs):
            v, it = self.v.get(f.key, ""), self.pick.item(i, 1)
            on = self.pick.item(i, 0).checkState() == Qt.Checked
            text = ", ".join(str(r[0]) for r in v if r and r[0]) if isinstance(v, list) else ("표시" if v else "") if isinstance(v, bool) else str(v)
            it.setText("" if on else text)
            it.setForeground(QColor(theme.INK if text.strip() else theme.WARN if f.need is True else theme.FAINT))
            it.setFlags(Qt.ItemIsEnabled if on or f.kind == "items" else Qt.ItemIsEnabled | Qt.ItemIsEditable)
        self.pick.blockSignals(False)
        self._plan()

    def _give(self):
        path = ask_save(self, "명단 양식 저장", engine.free_path(Path.home() / "Documents" / f"{self.form['name']}_명단.xlsx"), "Excel (*.xlsx)")
        if path:
            try:
                path = forms.roster_template(self.form, path, self.v, self.own())
            except EditError as e:
                return warn(self, str(e))
            self._plan()
            self.said.setText(f"'{Path(path).name}' 파일이 저장되었습니다.\n{self.said.text()}")
            os.startfile(path)

    def _take(self):
        path, _ = QFileDialog.getOpenFileName(self, "명단 파일 선택", "", "Excel (*.xlsx *.xlsm)")
        if path:
            try:
                self.rows = forms.read_roster(path)
                forms.plan_many(self.form, self.v, self.rows, self.own())
            except EditError as e:
                self.rows = None
                warn(self, str(e))
            self._plan()

    def _plan(self, *_):
        """Once the roster is read, preview the documents to be made."""
        own, lock = self.own(), self.lock.isChecked()
        self.plan = forms.plan_many(self.form, self.v, self.rows, own, lock) if self.rows else []
        self.list.setRowCount(len(self.plan))
        for i, p in enumerate(self.plan):
            for c, s in enumerate((str(p["row"]), p["name"], p["sum"], "\n".join(p["bad"] + p["note"]))):
                it = QTableWidgetItem(s)
                it.setToolTip(s)
                if p["bad"]:
                    it.setForeground(QColor(theme.WARN if c == 3 else theme.FAINT))
                self.list.setItem(i, c, it)
        self.list.resizeRowsToContents()
        same = forms.common_problems(self.form, self.v, own, lock)
        n, bad = 0 if same else sum(not p["bad"] for p in self.plan), sum(len(p["bad"]) > len(p["gap"]) and not p["total"] for p in self.plan)
        self.go.setEnabled(n > 0)
        self.go.setText(f"PDF {n}개 생성" if n else "PDF 생성")
        more = self._same_note(same)
        if not self.rows:
            more.append("명단 양식을 저장하고 명단을 작성한 뒤 해당 파일을 선택하세요.")
        if bad:
            more.append(f"명단에서 수정이 필요한 행 {bad}개는 PDF를 만들 때 건너뜁니다. 명단을 수정한 뒤 파일을 다시 선택하세요.")
        off = forms.unused_columns(self.form, self.v, self.rows, own) if self.rows else []
        if off:
            more.append(f"문서에 사용하지 않은 열: {', '.join(off[:6])}" + (" 등" if len(off) > 6 else "") + "." + self._table_note(off, own))
        self.said.setText("\n".join(more))

    def _table_note(self, off, own):
        """How to put a column not used in the document into a table. If the column name contains a table's name, point to that table, otherwise the table with amounts.
        Tell not to include total columns."""
        tables = [f for f in self.fs if f.kind == "items" and f.key in own]
        rest = [h for h in off if not any(forms._sum_row(f, h.split(":")[-1]) for f in tables)]
        ways = lambda fs: " 또는 ".join(f"'{f.label}: 항목 이름'" for f in fs) + "으로 바꾸세요."
        named = [(f, hs) for f in tables if (hs := [h for h in rest if f.label in h])]
        money = [f for f in tables if f.cols[1 if f.each else -1][2] in forms.NUMBERS]
        out = [" 합계는 자동으로 계산됩니다."] if money and len(rest) < len(off) else []
        out += [" 표에 넣으려는 열이 있으면 Excel에서 그 열의 이름을 " + ways(money)] if money and sum(len(hs) for _, hs in named) < len(rest) else []
        return "".join(out + [f" Excel에서 {', '.join(f"'{h}'" for h in hs[:3])} 열의 이름을 {ways([f])}" for f, hs in named])

    def _same_note(self, same):
        """Report once what to fix in the values that go identically into every document."""
        empty = [f for f in self.fs if f.key in forms.lacking(self.form, self.v) and f.key in dict(same)]
        text, tables = [f for f in empty if f.kind != "items"], [f for f in empty if f.kind == "items"]
        text = [f.label for f in text] + [f"{f.label}({forms.row_names(ps)})" for f in self.fs if (ps := [p for p in self.plan if f.key in p["gap"] and not p["total"]])]
        out = [f"모든 문서에 공통으로 넣을 내용이 비어 있습니다: {', '.join(text)}. 위 표에 입력하세요."] if text else []
        out += [f"모든 문서에 공통으로 넣을 표가 비어 있습니다: {', '.join(f.label for f in tables)}. 이 창을 닫고 '새 문서 만들기' 창에서 입력하세요."] if tables else []
        return out + ["모든 문서에 공통으로 넣을 내용을 확인하세요. " + m.split("\n")[0] for k, m in same if k not in [f.key for f in empty]]

    def _go(self):
        own = self.own()
        left = self.parent()._leftover({*own, *self.typed})
        if left and not ask(self, "\n".join(m for _, m in left) + "\n이 내용은 모든 문서에 동일하게 적용됩니다. PDF를 생성할까요?", "이대로 생성", "돌아가서 수정"):
            return
        folder = QFileDialog.getExistingDirectory(self, "PDF 저장 폴더 선택", self.parent().store.get("form_dir", ""))
        if not folder:
            return
        plan = [p for p in self.plan if not p["total"]]
        old = [p for p in plan if not p["bad"] and (Path(folder) / (p["name"] + ".pdf")).exists()]
        if old:
            some = self._only_new(len(old), sum(not p["bad"] for p in plan), sum(p["by_row"] for p in old))
            if some is None:
                return
            old = [p["row"] for p in old if not p["by_row"]] if some else []
            plan = [p for p in plan if p["row"] not in old]
        font, png, mm = self.look
        try:
            got = run_job(self, "문서를 생성하는 중입니다.", lambda step: forms.make_many(
                self.form, plan, folder, font, png, mm, step, self.words, self.lock.isChecked()), cancel=True)
        except EditError as e:
            return warn(self, str(e))
        if got is None or got[0]:
            self.parent()._keep_words()
        if got is None:
            return self.said.setText("작업을 취소했습니다. 이미 생성된 파일은 삭제되지 않습니다.")
        made, skip = got
        warn(self, f"PDF {len(made)}개가 생성되었습니다." + (f" 기존 파일 {len(old)}개는 덮어쓰지 않았습니다." if old else "") + (f"\n\n건너뛴 행 {len(skip)}개\n" + "\n".join(skip[:12]) + (f"\n외 {len(skip) - 12}개" if len(skip) > 12 else "") if skip else ""), "일괄 생성")
        if made:
            os.startfile(folder)
            self.accept()

    def _only_new(self, old, n, odd=0):
        """When the folder has files of the same name, ask what to create. True for only missing files, False to create all anew, None if cancelled.
        odd is the number of files in old whose names are told apart by row number. They may be another person's file if the roster order changes, so they are not
        skipped."""
        new = n - old + odd
        what = "같은 이름의 파일이 있는 항목은 건너뛰고 나머지만 생성할까요?" if 0 < new < n else "모두 생성할까요?"
        own, whose = self.own(), forms._whose(self.form)
        alike = any("name" in (f.kind, kind_of(f.key)) and (f.key in own or f.key == whose) for f in self.fs) and any(not (p["no"] or p["by_row"] or p["total"]) for p in self.plan)
        same = "\n같은 이름의 파일이 다른 사람의 문서일 수 있습니다. 기존 파일을 확인한 뒤 선택하세요." if alike else ""
        same += f"\n이름에 Excel 행 번호를 붙여 구분한 파일 {odd}개는 명단과 대조할 수 없어 새로 생성합니다." if odd else ""
        m = QMessageBox(QMessageBox.Question, "요랑이 PDF", by_pause(f"선택한 폴더에 같은 이름의 파일이 {old}개 있습니다.\n{what}\n\n기존 파일은 변경되지 않습니다. 모두 생성하면 파일 이름 뒤에 (2)와 같은 번호가 붙습니다.{same}"), parent=self)
        some = m.addButton(f"건너뛰고 생성 ({new}개)", QMessageBox.AcceptRole) if 0 < new < n else None
        every = m.addButton(f"모두 생성 ({n}개)", QMessageBox.AcceptRole)
        m.addButton("취소", QMessageBox.RejectRole)
        m.exec()
        got = m.clickedButton()
        return False if got is every else True if some and got is some else None
