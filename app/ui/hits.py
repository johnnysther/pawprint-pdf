"""Find result list. Called when 'Result list' is clicked on the find bar."""
from PySide6.QtCore import QAbstractListModel, QEvent, QModelIndex, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import QFrame, QListView, QStyle, QStyledItemDelegate, QVBoxLayout

from .. import context
from ..engine import Mask
from ..lang import raw, tr
from . import theme
from .widgets import label


class _Rows(QAbstractListModel):
    def __init__(self, view):
        super().__init__(view)
        self.rows = []

    def put(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, i, role=Qt.DisplayRole):
        if role in (Qt.DisplayRole, Qt.AccessibleTextRole) and i.isValid():
            n, a, b, c = self.rows[i.row()]
            return tr(f"{n + 1}페이지  {raw(a + b + c)}")
        return None


class _Look(QStyledItemDelegate):
    """One line with the page number on the left and, on the right, the found words in bold."""

    def paint(self, p, o, i):
        n, a, b, c = i.model().rows[i.row()][0], *map(raw, i.model().rows[i.row()][1:])
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        on, r = bool(o.state & QStyle.State_Selected), o.rect.adjusted(6, 1, -6, -1)
        if on or o.state & QStyle.State_MouseOver:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.TINT if on else theme.HOVER))
            p.drawRoundedRect(r, 5, 5)
        f, bold = QFont(o.font), QFont(o.font)
        bold.setBold(True)
        fm, bm = QFontMetrics(f), QFontMetrics(bold)
        p.setFont(f)
        p.setPen(QColor(theme.SUB))
        wide = fm.horizontalAdvance(f"{i.model().rows[-1][0] + 1}페이지")
        p.drawText(r.adjusted(8, 0, 0, 0), Qt.AlignVCenter | Qt.AlignLeft, f"{n + 1}페이지")
        x, end = r.left() + 8 + wide + 16, r.right() - 8
        a = fm.elidedText(a, Qt.ElideLeft, max(0, (end - x) // 3))
        for s, m, font, ink in ((a, fm, f, theme.INK), (b, bm, bold, theme.ACCENT), (c, fm, f, theme.INK)):
            if s and x < end:
                p.setFont(font)
                p.setPen(QColor(ink))
                p.drawText(x, r.top(), end - x, r.height(), Qt.AlignVCenter | Qt.AlignLeft | Qt.TextSingleLine, m.elidedText(s, Qt.ElideRight, end - x))
                x += m.horizontalAdvance(s)
        p.restore()

    def sizeHint(self, o, i):
        return QSize(100, 28)


class Hits(QFrame):
    """Result list. Cleared as soon as the document changes, and refilled when results are settled again."""

    def __init__(self, win):
        super().__init__(objectName="hits")
        self.win, self.shown = win, None  # shown is the results filled into the list
        self.list = QListView(uniformItemSizes=True)
        self.list.setObjectName("hitlist")
        self.list.setLayoutMode(QListView.SinglePass)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setMouseTracking(True)
        self.model = _Rows(self.list)
        self.list.setModel(self.model)
        self.list.setItemDelegate(_Look(self.list))
        self.list.selectionModel().currentChanged.connect(self._went)
        self.list.clicked.connect(lambda i: self._go(i.row()))
        self.list.installEventFilter(self)
        self.list.setAccessibleName("검색 결과")
        self.none = label("", "sub")
        self.none.setAlignment(Qt.AlignCenter)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.addWidget(self.none)
        lay.addWidget(self.list)
        self.setFixedHeight(196)
        self.setting = False
        self.timer = QTimer(self, singleShot=True, interval=0, timeout=self.fill)
        self.clear("")

    def clear(self, why):
        """Clears right away so previously found text doesn't linger even briefly after covering."""
        self.shown = None
        self.setting = True
        self.model.put([])
        self.setting = False
        self.list.hide()
        self.none.setText(why)
        self.none.show()

    def stale(self, hits):
        """The find results changed."""
        if hits is not self.shown or not hits:
            self.clear("" if hits else "Enter를 누르면 다시 검색합니다." if self.win.fq.text().strip() else "찾을 내용을 입력하세요.")
            if hits and self.isVisible():
                self.timer.start()

    def fill(self):
        win, hits = self.win, self.win.hits
        if not hits or not win.doc or not self.isVisible():
            return
        if hits is not self.shown:
            data, items = win.doc.data, list(win.doc.items)
            gone = win.gone_fields()
            make = lambda: context.rows(data, hits, items, gone)
            rows = win._heavy(make, "검색하는 중입니다.") if gone or any(isinstance(m, Mask) for m in items) else make()  # If nothing is covered, don't reread the document
            if hits is not win.hits or not rows:  # The document or the search term changed while waiting
                return
            self.setting = True
            self.model.put(rows)
            self.setting = False
            self.shown = hits
            self.none.hide()
            self.list.show()
        self.at(win.hit)

    def at(self, k):
        """Selects in the list the result currently being viewed."""
        if self.shown is self.win.hits and 0 <= k < len(self.model.rows):
            self.setting = True
            self.list.setCurrentIndex(self.model.index(k, 0))
            self.setting = False

    def _went(self, i, _=None):
        if not self.setting and i.isValid():
            self._go(i.row())

    def _go(self, k):
        if self.shown is self.win.hits and k < len(self.shown):
            self.win._safe(lambda: self.win.show_hit(k))

    def eventFilter(self, w, e):
        if e.type() == QEvent.KeyPress and e.key() == Qt.Key_Escape:
            self.win.close_find()
            return True
        return False
