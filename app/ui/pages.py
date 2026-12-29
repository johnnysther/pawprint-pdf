"""Split and merge. View pages of several files as pictures and move, remove, rotate and save them split."""
import dataclasses
import re
from copy import copy
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QImage, QKeySequence, QPainter, QPen, QPixmap, QShortcut, QTransform
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QFileDialog, QFormLayout, QFrame, QInputDialog, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMenu, QSlider, QStyle, QStyledItemDelegate, QToolButton, QVBoxLayout)

from .. import convert, engine, library, ops
from ..lang import raw, shown, tr, typed
from ..engine import EditError, Info
from ..ops import Leaf
from . import theme
from .tools import FILES, Box, ask_files, attached, covers_ok, drop_files, left_out, natural, page_span, read_any
from .widgets import Dialog, FZ, ask, ask_save, button, dropped_files, label, row, run_job, warn

SIZES = (110, 170, 260)


class Source:
    """One file used in merging."""

    def __init__(self, name, data, info=None, path=None, folder=None):
        self.name, self.data, self.info, self.path, self.folder = name, data, info or Info(), path, folder
        self.known = None  # For a covered document, the attachments chosen to be saved as is
        self.covers, self.sure, self.hid = [], set(), {}  # Covered areas, those among them already asked about saving, and areas covered in an earlier saved file
        self.commit = lambda pages: None  # What to do when saving succeeds. pages is the saved pages
        with FZ:
            self.doc = engine.opened(data)
            self.titles = ops.chapters(data)


class _Paint(QStyledItemDelegate):
    def __init__(self, desk):
        super().__init__(desk)
        self.desk = desk

    def sizeHint(self, *_):
        s = self.desk.side
        return QSize(s + 34, round(s * 1.34) + 64)

    def paint(self, p, opt, idx):
        d, r, n = self.desk, opt.rect, idx.row()
        if n >= len(d.leaves):
            return
        x, s = d.leaves[n], d.side
        p.save()
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        on = bool(opt.state & QStyle.State_Selected)
        if on:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.TINT))
            p.drawRoundedRect(r.adjusted(7, 20, -5, -2), 5, 5)
        k = d.file_at(n)
        if (x.first and n) or (n == 0 and d.count() > 1):
            p.setPen(QPen(QColor(theme.ACCENT), 2))
            p.drawLine(r.left() + 3, r.top() + 4, r.left() + 3, r.bottom() - 4)
            f = p.font()
            f.setBold(True)
            p.setFont(f)
            p.drawText(QRect(r.left() + 9, r.top(), r.width() - 10, 18), Qt.AlignVCenter, f"파일 {k}")
            f.setBold(False)
            p.setFont(f)
        area = QRect(r.left() + 17, r.top() + 26, s, round(s * 1.34))
        pm = d.picture(x)
        if pm:
            w, h = pm.width() / pm.devicePixelRatio(), pm.height() / pm.devicePixelRatio()
            z = min(1, area.width() / w, area.height() / h)
            w, h = w * z, h * z
            to = QRect(round(area.center().x() - w / 2), round(area.center().y() - h / 2), round(w), round(h))
            p.drawPixmap(to, pm)
        else:
            to = area
            p.fillRect(to, Qt.white)
        p.setPen(QColor(theme.ACCENT if on else theme.EDGE))
        p.setBrush(Qt.NoBrush)
        p.drawRect(to)
        t = QRect(r.left() + 10, area.bottom() + 5, r.width() - 16, 17)
        p.setPen(QColor(theme.ACCENT if on else theme.INK))
        p.drawText(t, Qt.AlignCenter, str(n + 1))
        p.setPen(QColor(theme.SUB))
        f = p.font()
        f.setPixelSize(11)
        p.setFont(f)
        tail = f" {x.page + 1}페이지" if x.src >= 0 else ""
        m = QFontMetrics(f)
        p.drawText(t.translated(0, 16), Qt.AlignCenter, raw(m.elidedText(raw(d.sources[x.src].name) if x.src >= 0 else tr("빈 페이지"), Qt.ElideMiddle, t.width() - m.horizontalAdvance(tail)) + tail))
        p.restore()


class Grid(QListWidget):
    moved = Signal(int)
    files = Signal(list, int)

    def __init__(self):
        super().__init__(objectName="pages")
        self.setViewMode(QListWidget.IconMode)
        self.setResizeMode(QListWidget.Adjust)
        self.setMovement(QListWidget.Static)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setUniformItemSizes(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)  # setMovement(Static) turns it off, so without enabling it no drop is received at all
        self.setDropIndicatorShown(False)
        self.setAutoScroll(True)
        self.bar = None

    def page_in(self, r):
        """The part of one item's rectangle r holding the page image and the name below it."""
        return r.adjusted(17, 26, -17, 0)

    def mousePressEvent(self, e):
        """Dragging from a page moves it; dragging from an empty spot selects several pages."""
        at = e.position().toPoint()
        if e.button() == Qt.LeftButton and not ((i := self.indexAt(at)).isValid() and self.page_in(self.visualRect(i)).contains(at)):
            from .pagelist import Band
            Band(self, e, self.page_in)
        super().mousePressEvent(e)

    def spot(self, pos):
        """Drop position. Left half of a page means before it, right half after it."""
        i = self.indexAt(pos)
        if i.isValid():
            return i.row() + (pos.x() > self.visualRect(i).center().x())
        best, far = self.count(), None
        for n in range(self.count()):
            r = self.visualItemRect(self.item(n))
            if r.top() <= pos.y() <= r.bottom():
                k = abs(r.center().x() - pos.x())
                if far is None or k < far:
                    best, far = n + (pos.x() > r.center().x()), k
        return best

    def dragEnterEvent(self, e):
        if e.source() is self:
            e.acceptProposedAction()
        else:
            dropped_files(e)

    def dragMoveEvent(self, e):
        super().dragMoveEvent(e)
        if e.source() is self:
            e.setDropAction(Qt.MoveAction)
            e.accept()
        self.bar = self.spot(e.position().toPoint()) if e.source() is self or dropped_files(e) else None
        self.viewport().update()

    def dragLeaveEvent(self, e):
        super().dragLeaveEvent(e)
        self.bar = None
        self.viewport().update()

    def dropEvent(self, e):
        at, self.bar = self.spot(e.position().toPoint()), None
        self.viewport().update()
        if e.source() is self:
            e.setDropAction(Qt.IgnoreAction)
            e.accept()
            QTimer.singleShot(0, lambda: self.moved.emit(at))
        elif urls := dropped_files(e):
            QTimer.singleShot(0, lambda: self.files.emit(urls, at))

    def startDrag(self, actions):
        from PySide6.QtCore import QMimeData
        from PySide6.QtGui import QDrag
        n = len(self.selectedItems())
        if not n:
            return
        m = QMimeData()
        m.setData("application/x-yorang-pages", b"1")
        d = QDrag(self)
        d.setMimeData(m)
        t = f"페이지 {n}개 이동"
        w = QFontMetrics(self.font()).horizontalAdvance(t) + 20
        r = self.devicePixelRatioF()
        pm = QPixmap(QSize(w, 28) * r)
        pm.setDevicePixelRatio(r)
        pm.fill(QColor(theme.INVERSE))
        p = QPainter(pm)
        p.setFont(self.font())
        p.setPen(QColor(theme.ON_INVERSE))
        p.drawText(QRect(0, 0, w, 28), Qt.AlignCenter, t)
        p.end()
        d.setPixmap(pm)
        d.setHotSpot(QPoint(-10, -10))
        d.exec(Qt.MoveAction)

    def paintEvent(self, e):
        super().paintEvent(e)
        if self.bar is None or not self.count():
            return
        last = self.bar >= self.count()
        r = self.visualItemRect(self.item(self.count() - 1 if last else self.bar))
        x = r.right() + 1 if last else r.left() + 2
        p = QPainter(self.viewport())
        p.fillRect(QRect(x - 1, r.top() + 22, 4, r.height() - 26), QColor(theme.ACCENT))


TOKENS = "{이름}", "{번호}", "{페이지}", "{제목}", "{쪽}"  # What can be put into the names of split files


class SaveMany(Box):
    """Set names and folder when saving as several files."""

    def __init__(self, parent, make, folder, pattern):
        super().__init__(parent, "분할 저장", "저장", width=540)
        self.make = make
        self.name, self.folder = QLineEdit(shown(tr(pattern), TOKENS)), QLineEdit(str(folder))
        f = QFormLayout()
        f.addRow("파일 이름", self.name)
        f.addRow("폴더", row(self.folder, button("선택", self._pick), stretch=0))
        self.body.addLayout(f)
        self.body.addWidget(label("파일 이름에서 {이름}은 원본 파일 이름, {번호}는 저장 순서, {페이지}는 원본 페이지 번호, {제목}은 책갈피 제목으로 바뀝니다.", "sub", True))
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.NoSelection)
        self.list.setMinimumHeight(170)
        self.body.addWidget(label("저장할 파일 미리 보기", "h2"))
        self.body.addWidget(self.list, 1)
        self.name.textChanged.connect(self._show)
        self.check = self._make_folder
        self._show()

    def _make_folder(self):
        p = Path(self.folder.text())
        try:
            if not p.is_absolute():  # If left blank or only a folder name is typed, where to save is unknown
                raise OSError
            p.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise EditError("폴더를 만들 수 없습니다. 폴더 위치를 확인하세요.") from e

    def _show(self):
        self.list.clear()
        self.list.addItems([f"{n}.pdf" for n in self.make(self.pattern())])
        self.yes.setEnabled(bool(self.name.text().strip()))

    def pattern(self):
        return typed(self.name.text(), TOKENS)

    def _pick(self):
        d = QFileDialog.getExistingDirectory(self, "저장 폴더", self.folder.text())
        if d:
            self.folder.setText(d)


class Desk(Dialog):
    def __init__(self, parent, store):
        super().__init__(parent)
        self.setWindowTitle("페이지 분할 및 병합")
        self.setWindowFlag(Qt.WindowMaximizeButtonHint)
        theme.fit(self, 1120, 760)
        self.setAcceptDrops(True)
        self.store, self.sources, self.leaves, self.past, self.next, self.cache, self.queue = store, [], [], [], [], {}, []
        self.saved, self.result_pdf, self.result_name, self.pattern, self.touched = [], None, "", "{이름}_{번호}", False
        self.originals, self.now = [], None  # Files that must not be overwritten and the file being edited
        self.passed = set()  # Documents for which the answer was that adding the file unsaved is fine
        self.side = SIZES[store.get("desk_size", 0)]
        self.grid = Grid()
        self.grid.setItemDelegate(_Paint(self))
        self.grid.setContextMenuPolicy(Qt.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self._menu)
        self.grid.moved.connect(self.move_to)
        self.grid.files.connect(lambda fs, at: self._safe(lambda: self.add_files(fs, at)))
        self.grid.itemSelectionChanged.connect(self._state)
        self.empty = QLabel("파일을 끌어다 놓거나 '파일 추가'를 클릭하세요.", self.grid.viewport(), alignment=Qt.AlignCenter)
        self.empty.setObjectName("sub")

        self.acts = {"cw": button("오른쪽으로 회전", lambda: self.turn(90)), "ccw": button("왼쪽으로 회전", lambda: self.turn(-90)),
                     "del": button("목록에서 제거", self.remove, tip="선택한 페이지를 목록에서 제거합니다. (Delete)"),
                     "cut": button("여기서 분할", self.cut, tip="선택한 페이지를 새 파일의 첫 페이지로 지정합니다. 같은 페이지를 다시 클릭하면 분할이 취소됩니다")}
        split = self._drop("자동 분할", (("한 페이지씩", lambda: self.auto("each")), ("지정한 페이지 수마다", lambda: self.auto("n")), ("페이지 범위", lambda: self.auto("range")), None,
                                        ("원본 파일별", lambda: self.auto("file")), ("책갈피별", lambda: self.auto("mark")),
                                        ("빈 페이지 기준", lambda: self.auto("blank")), ("파일 크기 기준", lambda: self.auto("size")), None, ("모든 분할 취소", lambda: self.auto("none"))))
        pick = self._drop("페이지 선택", (("모두", lambda: self.pick("all")), ("홀수 페이지", lambda: self.pick("odd")), ("짝수 페이지", lambda: self.pick("even")), ("빈 페이지", lambda: self.pick("blank")),
                                    ("같은 파일의 페이지", lambda: self.pick("file")), ("페이지 범위", lambda: self.pick("range")), None, ("선택 반전", lambda: self.pick("other"))))
        order = self._drop("순서 변경", (("역순으로", lambda: self.sort("back")), ("원래 순서로", lambda: self.sort("first")), None,
                                      ("앞면과 뒷면을 번갈아 병합", lambda: self.sort("mix")), ("뒷면을 역순으로 바꿔 앞면과 번갈아 병합", lambda: self.sort("mixback"))))
        self.undo_btn, self.redo_btn = self._tool("undo", self.undo, "실행 취소 (Ctrl+Z)"), self._tool("redo", self.redo, "다시 실행 (Ctrl+Y)")
        size = QSlider(Qt.Horizontal, minimum=0, maximum=2, value=store.get("desk_size", 0), toolTip="미리 보기 크기")
        size.setFixedWidth(80)
        size.setAccessibleName("미리 보기 크기")
        size.valueChanged.connect(self._resize)
        head = QFrame(objectName="bar")
        hl = QVBoxLayout(head)
        hl.setContentsMargins(14, 10, 14, 10)
        hl.setSpacing(8)
        hl.addLayout(row(button("파일 추가", self._pick_files), button("빈 페이지 삽입", self.blank), order, pick, None, label("크기", "sub"), size, self.undo_btn, self.redo_btn, gap=6))
        hl.addLayout(row(*self.acts.values(), split, None, gap=6))
        self.sum, self.warnline = label(""), label("", "warn")
        self.marks = QCheckBox("파일 이름을 책갈피로 추가", toolTip="책갈피를 클릭하면 해당 파일의 첫 페이지로 이동합니다")
        self.open_btn, self.save_btn = button("편집 화면에서 열기", self._open), button("저장", self._save, "main")
        foot = row(self._two(self.sum, self.warnline), None, self.marks, self.open_btn, button("닫기", self.close), self.save_btn, gap=10)
        foot.setContentsMargins(16, 10, 16, 12)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(head)
        lay.addWidget(self.grid, 1)
        lay.addLayout(foot)
        for k, fn in (("Delete", self.remove), ("Ctrl+Z", self.undo), ("Ctrl+Y", self.redo), ("Ctrl+S", self._save)):
            QShortcut(QKeySequence(k), self, activated=lambda fn=fn: self._safe(fn))
        self.timer = QTimer(self, singleShot=True, interval=0, timeout=self._draw)
        self.fill()

    # ----- frame -----
    def _two(self, a, b):
        v = QVBoxLayout()
        v.setSpacing(1)
        v.addWidget(a)
        v.addWidget(b)
        return v

    def _tool(self, ic, fn, tip):
        b = QToolButton(toolTip=tip)
        theme.put_icon(b, ic)
        b.setAccessibleName(tip)
        b.clicked.connect(lambda *_: fn())
        return b

    def _drop(self, text, items):
        b, m = button(text), QMenu(self)
        for it in items:
            m.addAction(it[0], lambda fn=it[1]: self._safe(fn)) if it else m.addSeparator()
        b.setMenu(m)
        return b

    def _safe(self, fn):
        try:
            fn()
        except EditError as e:
            warn(self, str(e))
        except Exception as e:
            library.log_error(e)
            warn(self, "작업을 완료하지 못했습니다. 원본 파일은 변경되지 않았습니다.")

    def _menu(self, pos):
        if not self.grid.selectedItems():
            return
        m = QMenu(self)
        for b in self.acts.values():
            m.addAction(b.text(), b.click)
        m.exec(self.grid.viewport().mapToGlobal(pos))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        QTimer.singleShot(0, lambda: self.empty.resize(self.grid.size()))

    def _resize(self, v):
        self.store.set("desk_size", v)
        self.side = SIZES[v]
        self.cache.clear()
        self.fill(self.picked())

    # ----- files -----
    def add_source(self, src, at=None, pages=None):
        self.sources.append(src)
        self.originals += [src.path] if src.path else []
        n, at = len(self.sources) - 1, len(self.leaves) if at is None else at
        new = [Leaf(n, p) for p in (range(len(src.doc)) if pages is None else pages)]
        self.leaves[at:at] = new
        return len(new)

    def add_files(self, files, at=None, wants=None):
        """wants is the page range to take from each file. If given, add in the order received; otherwise add all pages in name order."""
        main = self.parent()
        if main:  # Even if the saved file is substituted, keep not overwriting the originally opened file
            self.originals += [x for d in main._mine(files) for x in d.originals]
        if main:
            files, ok = main.save_first(files, passed=self.passed)
            if ok is False:
                return
        rows = list(zip(files, wants)) if wants else [(f, "") for f in sorted(files, key=natural)]
        got, bad = [], {}
        for f, want in rows:
            try:
                x = read_any(self, f)
            except convert.FileError as e:
                if wants:  # Can go back to the merge window and remove this file
                    raise
                bad |= e.bad
                continue
            if x:
                s = Source(Path(f).stem, x[0], x[1], f)
                if main:  # For the file of a covered document, ask about attachments on save
                    s.known = main._known([f])
                try:
                    got.append((s, [p for g in ops.ranges(want, len(s.doc)) for p in g] if want else None))
                except EditError as e:
                    raise convert.FileError({f: str(e)}, want) from e
        if bad:
            left_out(self, bad, files)
        if not got:
            return
        self.keep()
        at = len(self.leaves) if at is None else at
        for s, pages in got:
            at += self.add_source(s, at, pages)
        self.fill()

    def _pick_files(self):
        fs = QFileDialog.getOpenFileNames(self, "추가할 파일 선택", self.store.get("open_dir", ""), FILES)[0]
        self._safe(lambda: self.add_files(fs))

    # ----- changes -----
    def keep(self):
        self.past.append(([copy(x) for x in self.leaves], self.pattern))
        self.next.clear()
        self.touched = True

    def _swap(self, a, b):
        if a:
            b.append((self.leaves, self.pattern))
            self.leaves, self.pattern = a.pop()
            self.fill()

    def undo(self):
        self._swap(self.past, self.next)

    def redo(self):
        self._swap(self.next, self.past)

    def picked(self):
        return sorted(self.grid.row(i) for i in self.grid.selectedItems())

    def _need(self):
        ps = self.picked()
        if not ps:
            raise EditError("페이지를 먼저 선택하세요.")
        return ps

    def move_to(self, at):
        ps = self.picked()
        rest = [i for i in range(len(self.leaves)) if i not in set(ps)]
        k = sum(i < at for i in rest)
        order = rest[:k] + ps + rest[k:]
        if order != list(range(len(self.leaves))):
            self.keep()
            self.leaves = [self.leaves[i] for i in order]
            self.fill(range(k, k + len(ps)))

    def turn(self, deg):
        self._safe(lambda: self._turn(deg))

    def _turn(self, deg):
        ps = self._need()
        self.keep()
        for i in ps:
            self.leaves[i].turn = (self.leaves[i].turn + deg) % 360
        self.fill(ps)

    def remove(self):
        self._safe(self._remove)

    def _remove(self):
        ps = set(self._need())
        self.keep()
        out, carry = [], False
        for i, x in enumerate(self.leaves):
            if i in ps:
                carry |= x.first  # Removing a split point makes the next page the first page of the new file
            else:
                x.first |= carry
                carry = False
                out.append(x)
        self.leaves = out
        self.fill()

    def blank(self):
        self.keep()
        ps = self.picked()
        at = ps[-1] + 1 if ps else len(self.leaves)
        near = self.leaves[at - 1] if at else None
        size = near.size if near else (595.28, 841.89)
        if near and near.src >= 0:
            with FZ:
                r = self.sources[near.src].doc[near.page].rect
            size = (r.height, r.width) if near.turn % 180 else (r.width, r.height)
        self.leaves.insert(at, Leaf(-1, size=size))
        self.fill([at])

    def cut(self):
        self._safe(self._cut)

    def _cut(self):
        ps = [p for p in self._need() if p]
        if not ps:
            raise EditError("두 번째 페이지부터 분할할 수 있습니다. 새 파일을 시작할 페이지를 선택하세요.")
        self.keep()
        on = not all(self.leaves[p].first for p in ps)
        for p in ps:
            self.leaves[p].first = on
        self.fill(ps)

    def _ask_ranges(self, title):
        t, ok = QInputDialog.getText(self, title, "분할할 페이지 범위를 입력하세요. (예: 1-3, 4-6, 7)")
        return ops.ranges(t, len(self.leaves)) if ok and t.strip() else None

    def _blanks(self):
        """Position of the blank page."""
        def find(step):
            by = {i: set(ops.blank_pages(s.data, step)) for i, s in enumerate(self.sources) if any(x.src == i for x in self.leaves)}
            return [i for i, x in enumerate(self.leaves) if x.src < 0 or x.page in by[x.src]]
        return run_job(self, "빈 페이지를 찾는 중입니다.", find) or []

    def auto(self, how):
        if not self.leaves:
            raise EditError("파일을 먼저 추가하세요.")
        n, lv, drop, most = len(self.leaves), self.leaves, set(), 0
        pattern = "{번호}_{제목}" if how == "mark" else "{이름}_{페이지}페이지" if how == "range" else "{이름}" if how == "file" else "{이름}_{번호}"
        if how == "none":
            at = []
        elif how == "each":
            at = range(n)
        elif how == "n":
            k, ok = QInputDialog.getInt(self, "지정한 페이지 수마다 분할", "파일당 페이지 수", 2, 1, max(1, n))
            if not ok:
                return
            at = range(0, n, k)
        elif how == "range":
            gs = self._ask_ranges("페이지 범위로 분할")
            if not gs:
                return
            self.keep()
            self.pattern = pattern
            self.leaves = [copy(lv[i]) for g in gs for i in g]
            starts = {sum(map(len, gs[:k])) for k in range(len(gs))}
            for i, x in enumerate(self.leaves):
                x.first, x.most = i in starts, 0
            return self.fill()
        elif how == "file":
            at = [i for i in range(n) if not i or lv[i].src != lv[i - 1].src]
        elif how == "mark":
            at = [i for i, x in enumerate(lv) if x.src >= 0 and x.page in self.sources[x.src].titles]
            if not at:
                raise EditError("이 문서에는 책갈피가 없습니다.")
        elif how == "blank":
            drop = set(self._blanks())
            if not drop:
                raise EditError("빈 페이지를 찾지 못했습니다.")
            at = [i for i in range(n) if i not in drop and (i - 1 in drop or not i)]
        else:
            from .sizepick import ask_size, told
            pick = ask_size(self, self.store.get("split_mb", 10))
            if not pick:
                return
            most = pick.limit()
            self.store.set("split_mb", pick.mb())
            got = self._by_size(most)
            if got is None:
                return
            at, big = got
            if len(at) == 1 and not big:
                return warn(self, f"파일 크기가 이미 {told(most)} 이하라 분할하지 않았습니다.", "파일 크기 기준으로 분할")
            if big:
                warn(self, f"{page_span([i + 1 for i in big])}페이지는 크기가 {told(most)}보다 커서 별도 파일로 저장됩니다.", "파일 크기 기준으로 분할")
        self.keep()
        self.pattern = pattern
        at = set(at)
        for i, x in enumerate(self.leaves):
            x.first, x.most = i in at, most
        self.leaves = [x for i, x in enumerate(self.leaves) if i not in drop]
        self.fill()

    def _by_size(self, most):
        """Split so that no file exceeds most bytes (positions where new files start, positions where a single page alone exceeds it). None if cancelled."""
        from ..sizesplit import split
        data, names, infos = [s.data for s in self.sources], [s.name for s in self.sources], [s.info for s in self.sources]

        def build(srcs, lv):
            """Same content as when saving. Bookmarks are counted as included even if chosen not to include them."""
            used = {x.src for x in lv} - {-1}
            return engine.seal_up(ops.assemble(srcs, lv, names if len(used) > 1 else None), infos[next(iter(used))] if len(used) == 1 else Info())

        def work(step):
            at, big, room = [], [], most - max(2048, most // 500)  # Saving gathers straight from the originals, so the size may differ slightly
            for a, _, b in split(data, self.leaves, room, build, step):
                at.append(a)
                big += [a] if len(b) > most else []
            return at, big
        return run_job(self, "파일 크기를 계산하는 중입니다.", work, True)

    def pick(self, how):
        n, now = len(self.leaves), set(self.picked())
        if how == "range":
            gs = self._ask_ranges("페이지 번호로 선택")
            to = {i for g in gs or [] for i in g}
        elif how == "blank":
            to = set(self._blanks())
            if not to:
                raise EditError("빈 페이지를 찾지 못했습니다.")
        elif how == "file":
            self._need()
            to = {i for i, x in enumerate(self.leaves) if x.src in {self.leaves[k].src for k in now}}
        else:
            to = {"all": set(range(n)), "odd": set(range(0, n, 2)), "even": set(range(1, n, 2)), "other": set(range(n)) - now}[how]
        self._select(to)

    def _select(self, rows):
        self.grid.blockSignals(True)
        self.grid.clearSelection()
        for i in rows:
            self.grid.item(i).setSelected(True)
        self.grid.blockSignals(False)
        self._state()
        if rows:
            self.grid.scrollToItem(self.grid.item(min(rows)))
        self.grid.viewport().update()

    def sort(self, how):
        lv = self.leaves
        if how == "back":
            new = lv[::-1]
        elif how == "first":
            new = sorted(lv, key=lambda x: (x.src < 0, x.src, x.page))
        else:
            order = list(dict.fromkeys(x.src for x in lv if x.src >= 0))
            if len(order) != 2:
                raise EditError("앞면 스캔 파일과 뒷면 스캔 파일을 하나씩 추가하면 두 파일의 페이지를 번갈아 병합할 수 있습니다.")
            own = []  # A directly inserted blank page is treated as belonging to the same file as the page right before it
            for x in lv:
                own.append(x.src if x.src >= 0 else own[-1] if own else order[0])
            a, b = ([x for x, k in zip(lv, own) if k == s] for s in order)
            b = b[::-1] if how == "mixback" else b
            new = [x for i in range(max(len(a), len(b))) for part in (a, b) if i < len(part) for x in (part[i],)]
        self.keep()
        self.leaves = [copy(x) for x in new]
        for x in self.leaves:
            x.first = False
        self.fill()

    # ----- drawing -----
    def fill(self, keep=()):
        g = self.grid
        at = g.verticalScrollBar().value()
        g.blockSignals(True)
        g.clear()
        for x in self.leaves:
            it = QListWidgetItem()
            it.setData(Qt.AccessibleTextRole, tr(f"{raw(self.sources[x.src].name)} {x.page + 1}페이지" if x.src >= 0 else "빈 페이지"))
            g.addItem(it)
        for i in keep:
            g.item(i).setSelected(True)
        g.blockSignals(False)
        g.doItemsLayout()
        g.verticalScrollBar().setValue(at)
        self.empty.setVisible(not self.leaves)
        self._state()
        self.timer.start()

    def file_at(self, n):
        return 1 + sum(x.first for x in self.leaves[1:n + 1])

    def count(self):
        return 1 + sum(x.first for x in self.leaves[1:]) if self.leaves else 0

    def groups(self):
        out = []
        for i, x in enumerate(self.leaves):
            if not i or x.first:
                out.append([])
            out[-1].append(x)
        return out

    def _state(self):
        n, k, some = len(self.leaves), self.count(), bool(self.grid.selectedItems())
        s = f"전체 {n}페이지" + (f", 선택 {len(self.grid.selectedItems())}페이지" if some else "")
        self.sum.setText(s + (f". 파일 {k}개로 분할해 저장합니다." if k > 1 else ". 파일 1개로 저장합니다.") if n else "")
        used = {x.src for x in self.leaves}
        self.warnline.setText("암호로 보호된 파일이 포함되어 있습니다. 병합한 PDF는 암호 없이 저장됩니다." if any(len({x.src for x in g}) > 1 and any(x.src >= 0 and self.sources[x.src].info.encrypted for x in g)
                                                                          for g in self.groups()) else "")
        self.warnline.setVisible(bool(self.warnline.text()))
        self.marks.setVisible(len(used - {-1}) > 1)
        for b in self.acts.values():
            b.setEnabled(some)
        self.save_btn.setEnabled(n > 0)
        self.open_btn.setEnabled(k == 1)
        self.open_btn.setToolTip("" if k < 2 else "파일 하나로 병합할 때만 열 수 있습니다")
        self.undo_btn.setEnabled(bool(self.past))
        self.redo_btn.setEnabled(bool(self.next))

    def picture(self, x):
        """The page image. If there is none yet, it is queued for rendering."""
        k = (x.src, x.page, x.size if x.src < 0 else None)
        pm = self.cache.get(k)
        if pm is None:
            if k not in self.queue:
                self.queue.append(k)
                self.timer.start()
            return None
        return pm.transformed(QTransform().rotate(x.turn)) if x.turn else pm

    def _draw(self):
        if not self.queue:
            return
        if not FZ.acquire(blocking=False):
            return self.timer.start(40)
        try:
            k = self.queue.pop(0)
            r, s = self.devicePixelRatioF(), self.side
            if k[0] < 0:
                w, h = k[2]
                z = min(s / w, s * 1.34 / h) * r
                pm = QPixmap(max(1, int(w * z)), max(1, int(h * z)))
                pm.fill(Qt.white)
            else:
                p = self.sources[k[0]].doc[k[1]]
                z = min(s / p.rect.width, s * 1.34 / p.rect.height) * r
                x = p.get_pixmap(matrix=engine.fitz.Matrix(z, z), alpha=False)
                pm = QPixmap.fromImage(QImage(x.samples, x.width, x.height, x.stride, QImage.Format_RGB888))
            pm.setDevicePixelRatio(r)
            self.cache[k] = pm
        except Exception as e:
            library.log_error(e)
            self.cache[k] = QPixmap(1, 1)
        finally:
            FZ.release()
        self.grid.viewport().update()
        if self.queue:
            self.timer.start(1)

    # ----- Saving -----
    def names(self, pattern):
        out, gs = [], self.groups()
        wide = max(2, len(str(len(gs))))
        for i, g in enumerate(gs):
            x = next((x for x in g if x.src >= 0), None)
            ps = [y.page + 1 for y in g if y.src >= 0]
            title = next((self.sources[y.src].titles[y.page] for y in g if y.src >= 0 and y.page in self.sources[y.src].titles), "")
            v = {"이름": self.sources[x.src].name if x else tr("빈 페이지"), "번호": f"{i + 1:0{wide}d}", "페이지": page_span(ps), "제목": title}
            s = re.sub(r"\{(이름|번호|페이지|제목)\}", lambda m: v[m[1]], pattern.replace("{쪽}", "{페이지}"))
            s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", s).strip(" ._")[:120] or v["번호"]
            n, base = 2, s
            while s.lower() in {o.lower() for o in out}:
                s, n = f"{base} ({n})", n + 1
            out.append(s)
        return out

    def build(self, g):
        """(content, security state) of one page group."""
        data = [s.data for s in self.sources]
        used = {x.src for x in g} - {-1}
        marks = [s.name for s in self.sources] if self.marks.isChecked() and len(used) > 1 else None
        return ops.assemble(data, g, marks), self.sources[next(iter(used))].info if len(used) == 1 else Info()

    def folder(self):
        s = next((s for s in self.sources if s.path), None)
        return Path(s.path).parent if s else Path(next((s.folder for s in self.sources if s.folder), None) or self.store.get("open_dir") or Path.home() / "Documents")

    def _title(self):
        used = list(dict.fromkeys(x.src for x in self.leaves if x.src >= 0))
        return (self.sources[used[0]].name if used else tr("새 문서")) + tr("_합본" if len(used) > 1 else "_수정")

    def _save(self):
        self._safe(self._save_now)

    def _save_now(self):
        """Save. On cancel or failure, the decision about attachments is also reverted so that it is asked again next time."""
        was = [(s, None if s.known is None else set(s.known)) for s in self.sources]
        self.saved = []
        try:
            self._save_all()
        finally:
            for s, known in was if not self.saved else ():
                s.known = known

    def _save_all(self):
        gs = self.groups()
        if not gs:
            return
        if len(gs) == 1:
            path = ask_save(self, "저장", engine.free_path(self.folder() / f"{self._title()}.pdf"), keep=self.originals, now=self.now)
            paths = [path] if path else []
        else:
            b = SaveMany(self, self.names, self.folder(), self.pattern)
            if not b.exec():
                return
            self.pattern = b.pattern()  # the chosen name is kept even if saving fails and the window is reopened
            Path(b.folder.text()).mkdir(parents=True, exist_ok=True)
            paths = [Path(b.folder.text()) / f"{n}.pdf" for n in self.names(b.pattern())]
        if not paths:
            return
        used = {(x.src, x.page) for x in self.leaves}
        covers = [m for k, s in enumerate(self.sources) for m in s.covers if (k, m.page) in used]
        hid = {x: n for k, s in enumerate(self.sources) for x, n in s.hid.items() if (k, n) in used}
        if covers_ok(self, covers, {k for s in self.sources for k in s.sure}, hid) is None:
            return
        drop = self._files_ok(gs)
        if drop is None:
            return
        own, out, over = {str(Path(p).resolve()).lower() for p in self.originals}, [], []

        def work(step):
            for i, (g, p) in enumerate(zip(gs, paths)):
                step(i, len(gs))
                if len(gs) == 1 and str(Path(p).resolve()).lower() in own:
                    raise EditError("원본 파일을 덮어쓸 수 없습니다. 다른 이름으로 저장하세요.")
                data, info = self.build(g)
                if i in drop:
                    data = drop_files(data)
                data = engine.seal_up(data, info)
                step(i, len(gs))  # if canceled while the files were being made, do not write them
                out.append(engine.write(p if len(gs) == 1 else engine.free_path(p), data))
                if len(g) > 1 and 0 < g[0].most < len(data):  # pages were moved or added after splitting by size
                    over.append(Path(out[-1]).name)
            return out
        try:
            run_job(self, "저장하는 중입니다.", work, len(gs) > 1)
        except EditError as e:
            if not out:
                raise
            raise EditError(f"{e}\n\n{self._partly(out, len(gs))}") from e
        if len(out) < len(gs):
            return warn(self, f"저장을 취소했습니다. {self._partly(out, len(gs))}" if out else "저장을 취소했습니다. 저장된 파일이 없습니다.", "저장 취소")
        for s in self.sources:
            s.sure |= {m.mark for m in covers}
            s.commit({p for k, p in used if self.sources[k] is s})
        self.saved, self.touched = out, False
        if over:
            warn(self, f"분할한 뒤 페이지를 변경해 파일 {len(over)}개가 지정한 크기보다 커졌습니다.\n" + "\n".join(over[:10]), "저장 완료")
        self.accept()

    def _known(self):
        """If there are pages from a covered document, the attachments already chosen for saving straight from that document. None otherwise."""
        return next((self.sources[x.src].known for x in self.leaves if x.src >= 0 and self.sources[x.src].known is not None), None)

    def _files_ok(self, gs):
        """If a file receiving pages of a covered document has attachments, ask what to do. Returns the numbers of the files to strip them from. None if canceled."""
        known = self._known()
        if known is None:
            return set()

        def look(step):
            """Attachments of other inserted files come along too, and are dropped when only some pages are used, so look in what will actually be saved."""
            has = {k for k in {x.src for x in self.leaves} - {-1} if attached(self.sources[k].data)}
            out = {}
            for i, g in enumerate(gs):
                step(i, len(gs))
                used = {x.src for x in g} - {-1}
                if used & has and any(self.sources[k].known is not None for k in used):
                    out[i] = attached(self.build(g)[0])
            return out
        got = run_job(self, "첨부 파일을 확인하는 중입니다.", look, len(gs) > 1)
        drop = None if got is None else ask_files(self, [f for fs in got.values() for f in fs], known)
        return None if drop is None else {i for i, fs in got.items() if fs and drop}

    @staticmethod
    def _partly(out, n):
        """How far saving got when it stopped while writing multiple files."""
        names = "\n".join(f"{raw(Path(p).name)}" for p in out[:10]) + (f"\n외 {len(out) - 10}개" if len(out) > 10 else "")
        return f"파일 {n}개 중 {len(out)}개는 이미 저장되었습니다.\n{names}\n\n저장 폴더: {raw(str(Path(out[0]).parent))}"

    def _open(self):
        self._safe(self._open_now)

    def _open_now(self):
        g = self.groups()[0]
        got = run_job(self, "파일을 병합하는 중입니다.", lambda step: self.build(g))
        if not self.parent().may_leave():  # canceling returns to this window, where the work was
            return
        self.result_pdf, self.result_info = got
        self.result_covers = [dataclasses.replace(m, page=i) for i, x in enumerate(g) if x.src >= 0 for m in self.sources[x.src].covers if m.page == x.page]
        self.result_sure = {k for s in self.sources for k in s.sure}
        self.result_hid = {k: i for i, x in enumerate(g) if x.src >= 0 for k, n in self.sources[x.src].hid.items() if n == x.page}
        self.result_known = self._known()
        self.result_name, self.touched = self._title(), False
        self.accept()

    def closeEvent(self, e):
        self.reject()
        e.ignore() if self.isVisible() else e.accept()

    def reject(self):
        if not self.touched or not self.leaves or ask(self, "저장하지 않고 닫을까요?", "닫기"):
            self.touched = False
            super().reject()

    def done(self, r):
        self.timer.stop()
        self.queue.clear()
        super().done(r)
