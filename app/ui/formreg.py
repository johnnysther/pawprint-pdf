"""Two windows opened from the new document window: one for setting the cells of the approval line, one for registering forms used at the company."""
import dataclasses
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import QAbstractItemView, QCheckBox, QComboBox, QFrame, QGridLayout, QHeaderView, QLineEdit, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget

from .. import blanks, forms
from ..suggest import kind_of
from . import theme
from .newdoc import Pager, Sheet
from .widgets import Dialog, ask, button, label, row, warn

# Content to put in a field. (name, kind, value to fill automatically). A value of "-" means don't fill automatically
WAYS = [("직접 입력", "text", "-"),
        ("성명", "name", "-"), ("생년월일", "birth", "-"), ("연락처", "phone", "-"), ("주소", "address", "-"), ("이메일", "email", "-"), ("소속", "dept", "-"), ("직위", "title", "-"), ("입사일", "join", "-"),
        ("주민등록번호", "rrn", "-"), ("계좌", "bank", "-"),
        ("우리 회사 이름", "company", "{회사명}"), ("우리 회사 대표자", "name", "{대표자}"), ("우리 회사 사업자등록번호", "bizno", "{사업자번호}"), ("우리 회사 법인등록번호", "corpno", "{법인번호}"),
        ("우리 회사 주소", "address", "{주소}"), ("우리 회사 전화", "phone", "{전화}"), ("우리 회사 팩스", "fax", "{팩스}"), ("우리 회사 이메일", "email", "{이메일}"), ("우리 회사 계좌", "bank", "{계좌}"),
        ("오늘 날짜", "date", "{오늘}"), ("날짜 직접 입력", "date", "-"), ("금액", "money", "-"), ("도장 또는 서명", "stamp", "-"), ("체크 표시", "check", "-")]
_OTHER = {"company": "다른 회사 이름", "bizno": "사업자등록번호 직접 입력", "corpno": "법인등록번호 직접 입력", "fax": "팩스 직접 입력"}
_OURS = {"회사명": "{회사명}", "사업체명": "{회사명}", "대표자": "{대표자}", "대표자명": "{대표자}", "대표이사": "{대표자}", "사업자번호": "{사업자번호}", "사업자등록번호": "{사업자번호}", "법인번호": "{법인번호}", "법인등록번호": "{법인번호}",
         "회사주소": "{주소}", "사업장소재지": "{주소}", "회사전화": "{전화}", "대표전화": "{전화}", "작성일": "{오늘}", "작성일자": "{오늘}", "신청일": "{오늘}", "날짜": "{오늘}"}


def guess(b):
    """Fields with content guessed from their names. Ones already decided are left as they are. The user checks and changes them in the window."""
    fill = b.fill or (_OURS.get("".join(b.label.split()), "-") if b.kind not in ("stamp", "check") else "-")
    kind = next((k for _, k, v in WAYS if v == fill), b.kind) if fill != "-" else b.kind
    return dataclasses.replace(b, fill="-" if b.parts and kind != "date" else fill, kind=b.kind if b.parts else kind)


class Approval(Dialog):
    """Sets the number and names of approval line cells. Cells are laid side by side like a real approval line."""

    def __init__(self, parent, names):
        super().__init__(parent)
        self.setWindowTitle("결재란 수정")
        self.names, self.reset = list(names), False
        self.show_it = QCheckBox("결재란 표시")
        self.show_it.setChecked(bool(names))
        self.show_it.toggled.connect(self._shown)
        self.every = QCheckBox("결재란이 있는 모든 양식에 적용")
        self.every.setChecked(True)
        self.box = QFrame(objectName="approval")
        self.grid = QGridLayout(self.box)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(6)
        self.more = button("칸 추가", self._add)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(12)
        lay.addWidget(label("결재란에 표시할 직책이나 이름을 입력하세요. 결재란은 최대 8칸입니다.", wrap=True))
        lay.addWidget(self.show_it)
        lay.addLayout(row(self.box, None))
        lay.addLayout(row(self.more, None))
        lay.addWidget(self.every)
        lay.addSpacing(6)
        lay.addLayout(row(button("기본 결재란 사용", self._default), None, button("취소", self.reject), button("적용", self._done, "main"), gap=8))
        self.setMinimumWidth(560)
        self._draw()

    def _draw(self, at=None):
        while it := self.grid.takeAt(0):
            it.widget().hide()
            it.widget().deleteLater()
        self.edits = []
        for i, n in enumerate(self.names):
            e = QLineEdit(n, maxLength=8, alignment=Qt.AlignCenter)
            e.setAccessibleName(f"결재란 {i + 1}번째 칸")
            e.setFixedWidth(84)
            e.textChanged.connect(lambda s, i=i: self.names.__setitem__(i, s))
            seal = QFrame(objectName="sealbox")
            seal.setFixedSize(84, 54)
            off = button("삭제", lambda _=0, i=i: self._drop(i), tip=f"{i + 1}번째 칸 삭제")
            off.setFixedWidth(84)
            off.setEnabled(len(self.names) > 1)
            for r, w in enumerate((e, seal, off)):
                self.grid.addWidget(w, r, i)
            self.edits.append(e)
        self._shown()
        if at is not None:
            self.edits[at].setFocus()
            self.edits[at].selectAll()

    def _shown(self, *_):
        on = self.show_it.isChecked()
        if on and not self.names:
            self.names = ["담당", "검토", "승인"]
            return self._draw()
        self.box.setEnabled(on)
        self.more.setEnabled(on and len(self.names) < 8)

    def _add(self):
        self.names.append("")
        self._draw(len(self.names) - 1)

    def _drop(self, i):
        del self.names[i]
        self._draw(min(i, len(self.names) - 1))

    def _default(self):
        self.reset = True
        self.accept()

    def _done(self):
        self.names = [" ".join(n.split()) for n in self.names]
        if self.show_it.isChecked() and "" in self.names:
            warn(self, "비어 있는 칸이 있습니다. 직책이나 이름을 입력하거나 그 칸을 삭제하세요.")
            return self.edits[self.names.index("")].setFocus()
        if not self.show_it.isChecked():
            self.names = []
        self.accept()


class _Form(Sheet):
    """Marks the fields on the form. Click a field to select it, drag on empty space to add one."""
    chosen = Signal(object)
    drawn = Signal(int, tuple)
    blanks, now, start, end = (), (), None, None  # now holds the selected fields

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)

    def _corner(self):
        size = self.pixmap().deviceIndependentSize()
        return QPointF((self.width() - size.width()) / 2, (self.height() - size.height()) / 2), size

    def _at(self, pos):
        """Position on the page. Outside the page, it is the nearest edge."""
        o, size = self._corner()
        p = pos - o
        return QPointF(min(max(p.x(), 0), size.width()) / self.k, min(max(p.y(), 0), size.height()) / self.k)

    def _hit(self, pt):
        got = [b for b in self.blanks if b.page == self.n and QRectF(b.rect[0], b.rect[1], b.rect[2] - b.rect[0], b.rect[3] - b.rect[1]).adjusted(-2, -2, 2, 2).contains(pt)]
        return min(got, key=lambda b: (b.rect[2] - b.rect[0]) * (b.rect[3] - b.rect[1])) if got else None

    def paintEvent(self, e):
        super().paintEvent(e)
        if not self.data or not self.pixmap():
            return
        q, (o, _) = QPainter(self), self._corner()
        q.setRenderHint(QPainter.Antialiasing)
        q.translate(o)
        q.scale(self.k, self.k)
        c = QColor(theme.ACCENT)
        for b in self.blanks:
            if b.page != self.n:
                continue
            r, on = QRectF(b.rect[0], b.rect[1], b.rect[2] - b.rect[0], b.rect[3] - b.rect[1]), any(b is x for x in self.now)
            c.setAlpha(96 if on else 36)
            q.fillRect(r, c)
            c.setAlpha(255)
            q.setPen(QPen(c, (2 if on else 1) / self.k))
            q.drawRect(r)
            if r.width() > 24 and r.height() > 7 and not b.parts and (b.kind != "stamp" or b.cell):  # Don't write the name over printed text
                f = q.font()
                f.setPixelSize(max(1, round(min(9, r.height() * .7))))
                q.setFont(f)
                q.setPen(QColor(theme.ACCENT).darker(190))
                q.drawText(r.adjusted(2, 0, -2, 0), Qt.AlignVCenter | Qt.AlignLeft, q.fontMetrics().elidedText(b.label, Qt.ElideRight, int(r.width() - 4)))
        if self.start is not None:
            q.setPen(QPen(c, 1.5 / self.k, Qt.DashLine))
            q.drawRect(QRectF(self.start, self.end).normalized())
        q.end()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.data and self.pixmap():
            pt = self._at(e.position())
            if b := self._hit(pt):
                return self.chosen.emit(b)
            self.start = self.end = pt

    def mouseMoveEvent(self, e):
        if not self.data or not self.pixmap():
            return
        pt = self._at(e.position())
        if self.start is None:
            return self.setCursor(Qt.PointingHandCursor if self._hit(pt) else Qt.CrossCursor)
        self.end = pt
        self.update()

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.LeftButton or self.start is None:
            return
        r, self.start = QRectF(self.start, self._at(e.position())).normalized(), None
        self.update()
        if r.width() >= 8 and r.height() >= 6:
            self.drawn.emit(self.n, (r.left(), r.top(), r.right(), r.bottom()))


class _Way(QComboBox):
    """Combo box whose value doesn't change when the list is scrolled with the wheel."""

    def wheelEvent(self, e):
        e.ignore()


class Register(Dialog):
    """Sets each field's name and content while viewing the form, then registers it."""

    def __init__(self, parent, data, name, found, old=""):
        """old is the name when editing an already registered form."""
        super().__init__(parent)
        self.setWindowTitle("회사 양식 수정" if old else "회사 양식 등록")
        self.setWindowFlag(Qt.WindowMaximizeButtonHint, True)
        self.data, self.old, self.saved = data, old, ""
        self.blanks = [guess(b) if not old else dataclasses.replace(b, fill=b.fill or ("{오늘}" if b.label == "날짜" else "-")) for b in found]  # For a form already in use, don't change what was decided
        self.refused = False  # Whether the name just typed was unusable and got reverted
        self.start = self._state(name)
        theme.fit(self, 1180, 820)
        self.name = QLineEdit(name)
        self.name.setAccessibleName("양식 이름")
        self.sheet = _Form()
        self.sheet.chosen.connect(self._pick)
        self.sheet.drawn.connect(self._add)
        self.pager = Pager(sheet=self.sheet)
        self.pager.setObjectName("sheet")
        self.pager.setAttribute(Qt.WA_StyledBackground)
        t = self.list = QTableWidget(0, 2)
        t.setHorizontalHeaderLabels(["입력란 이름", "넣을 내용"])
        t.verticalHeader().hide()
        t.verticalHeader().setDefaultSectionSize(36)
        t.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        t.setColumnWidth(1, 210)
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.setSelectionMode(QAbstractItemView.ExtendedSelection)
        t.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        t.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.SelectedClicked | QAbstractItemView.EditKeyPressed)
        t.itemChanged.connect(self._named)
        t.itemSelectionChanged.connect(self._shown)
        QShortcut(QKeySequence(Qt.Key_Delete), t, self._drop, context=Qt.WidgetShortcut)
        self.count, self.off = label("", "sub", True), button("선택한 입력란 삭제", self._drop, tip="Ctrl이나 Shift를 누르고 클릭하면 여러 개를 선택할 수 있습니다 (Delete)")
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(20, 18, 20, 16)
        rl.setSpacing(10)
        rl.addLayout(row(label("양식 이름"), self.name, stretch=1))
        rl.addWidget(label("각 입력란의 이름과 넣을 내용을 확인하세요. '우리 회사'로 시작하는 항목에는 등록한 회사 정보가 자동으로 들어갑니다. 이름이 같은 입력란에는 같은 내용이 들어갑니다.", "sub", True))
        rl.addWidget(t, 1)
        rl.addWidget(self.count)
        rl.addLayout(row(self.off, None, button("취소", self.reject), button("저장" if old else "등록", self._done, "main"), gap=8))
        lay = row(gap=0)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.pager, 6)
        lay.addWidget(right, 5)
        self.setLayout(lay)
        self.sheet.show_pdf(data, 0)
        self.pager.turn()
        self._fill()

    def _state(self, name):
        return name.strip(), [dataclasses.asdict(b) for b in self.blanks]

    def _fill(self, now=None):
        """Rebuilds the list. The order is the order on the page."""
        self.blanks.sort(key=lambda b: (b.page, round(b.rect[1] / 6), b.rect[0]))
        t = self.list
        t.blockSignals(True)
        t.setRowCount(0)
        t.setRowCount(len(self.blanks))
        for i, b in enumerate(self.blanks):
            t.setItem(i, 0, QTableWidgetItem(b.label))
            c = _Way()
            c.setAccessibleName(f"{b.label}에 넣을 내용")
            for n, k, v in self._ways(b):
                c.addItem(n, (k, v))
            c.setCurrentIndex(next((j for j in range(c.count()) if tuple(c.itemData(j)) == (b.kind, b.fill)), 0))
            c.setEnabled(c.count() > 1)
            c.currentIndexChanged.connect(lambda _, c=c, b=b: self._way(b, *c.currentData()))
            c.activated.connect(lambda _, b=b: self._pick(b))
            t.setCellWidget(i, 1, c)
        t.blockSignals(False)
        self.sheet.blanks = self.blanks
        self.count.setText(f"입력란 {len(self.blanks)}개. 왼쪽 양식에서 원하는 영역을 드래그해 입력란을 추가하세요." if self.blanks else
                           "입력란을 찾지 못했습니다. 왼쪽 양식에서 원하는 영역을 드래그해 입력란을 추가하세요.")
        self._pick(now)

    @staticmethod
    def _ways(b):
        """Content that can be chosen for this field. Dates split into year, month and day, and empty checkboxes, have a fixed form."""
        if b.kind == "check" and b.rect[2] - b.rect[0] < 24 or b.parts:
            return [w for w in WAYS if w[1] == ("check" if b.kind == "check" else "date")]
        return WAYS + ([(_OTHER[b.kind], b.kind, "-")] if b.kind in _OTHER else [])

    def _pick(self, b):
        """Shows the same field selected in the list and on the form."""
        i = next((i for i, x in enumerate(self.blanks) if x is b), -1)
        self.list.clearSelection()
        if i >= 0:
            self.list.setCurrentCell(i, 0)
            self.list.scrollToItem(self.list.item(i, 0))
        self._shown()

    def _chosen(self):
        return [self.blanks[i] for i in sorted({x.row() for x in self.list.selectedIndexes()}) if i < len(self.blanks)]

    def _shown(self):
        """Highlights on the form the field selected in the list."""
        now = self._chosen()
        self.sheet.now = now
        self.off.setEnabled(bool(now))
        if now and all(b.page != self.sheet.n for b in now):
            self.pager.turn(now[0].page - self.sheet.n)
        self.sheet.update()

    def _again(self, b):
        """Rebuilds the list a little later so the cell that sent the signal isn't deleted on the spot."""
        QTimer.singleShot(0, self, lambda: self._fill(b))

    def _named(self, it):
        if it.column():
            return
        b, s = self.blanks[it.row()], " ".join(it.text().split())
        if not s:  # If the name is emptied, restore the previous one
            self.list.blockSignals(True)
            it.setText(b.label)
            self.list.blockSignals(False)
            return
        flat, plain, k = "".join(s.split()), b.kind == "text" and b.fill == "-", kind_of(s)
        same = next((x for x in self.blanks if x is not b and "".join(x.label.split()) == flat), None)
        if same:  # Same name, same content
            if not any(w[1:] == (same.kind, same.fill) for w in self._ways(b)):
                self.refused = True
                warn(self, f"'{same.label}'{forms.josa_of(same.label, '은')} 내용의 종류가 다른 입력란에서 이미 쓰는 이름입니다. 다른 이름을 입력하세요.")
                return self._again(b)
            b.label, b.kind, b.fill = same.label, same.kind, same.fill
            b.cell = b.cell or b.kind == "stamp"
            return self._again(b)
        b.label = s
        if plain and k != "text":  # Changing just the name also selects suitable content
            g = guess(dataclasses.replace(b, kind=k, fill=""))
            b.kind, b.fill = g.kind, g.fill
            return self._again(b)
        self.sheet.update()

    def _way(self, b, kind, fill):
        """Fields with the same name are changed together."""
        for x in [x for x in self.blanks if x.label == b.label]:
            if any(w[1:] == (kind, fill) for w in self._ways(x)):
                x.cell = x.cell or kind == "stamp" != x.kind
                x.kind, x.fill = kind, fill
            else:
                x.label = self._free(x.label)
        self._again(b)

    def _add(self, n, r):
        b = blanks.Blank(n, r, self._free("입력란"), "text", own=time.time_ns(), fill="-")
        self.blanks.append(b)
        self._fill(b)
        self.list.setFocus()
        self.list.editItem(self.list.item(self.blanks.index(b), 0))

    def _free(self, name):
        got, n = {"".join(b.label.split()) for b in self.blanks}, 1
        while "".join((s := f"{name} {n}").split()) in got:
            n += 1
        return s

    def _drop(self):
        now = self._chosen()
        if now:
            self.blanks = [x for x in self.blanks if not any(x is b for b in now)]
            self._fill()

    def reject(self):
        if self._state(self.name.text()) != self.start and not ask(self, "변경한 내용을 저장하지 않고 닫을까요?", "저장하지 않고 닫기", "계속 편집"):
            return
        super().reject()

    def _done(self):
        self.refused = False
        if e := self.list.viewport().findChild(QLineEdit):  # Commit the name being typed
            self.list.commitData(e)
        self.setFocus()
        if self.refused:
            return
        name = self.name.text().strip()
        if not self.blanks:
            return warn(self, "양식에 입력란이 없습니다. 왼쪽 양식에서 원하는 영역을 드래그해 입력란을 추가하세요.")
        same = forms.same_mine(name, self.old)
        if forms.has_mine(name) and not same and not ask(self, f"같은 이름의 양식이 있습니다.\n기존 '{name}' 양식을 덮어쓸까요?", "덮어쓰기"):
            return
        try:
            self.saved = forms.save_mine(name, self.data, self.blanks)
        except (forms.EditError, OSError) as e:
            return warn(self, str(e) if isinstance(e, forms.EditError) else "양식을 저장하지 못했습니다. 디스크 공간을 확인한 뒤 다시 시도하세요.")
        if self.old and not same:
            forms.delete_mine({"mine": str(forms._mine_dir() / forms._mine_name(self.old))})
        self.accept()
