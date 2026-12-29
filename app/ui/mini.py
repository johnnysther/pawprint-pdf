"""Yorang PDF tools. A small window that merges or splits files and converts them to images and text without opening a document. Originals are unchanged; results are
saved as new files."""
import os
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QEvent, QSize, Qt, QTimer
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QLabel, QLineEdit, QListWidget, QScrollArea, QSizePolicy, QSpinBox,
                               QStackedWidget, QVBoxLayout, QWidget)

from .. import convert, engine, library, ops
from ..lang import raw, tr
from ..engine import EditError
from . import theme
from .home import Rail
from .tools import FILES, MarkForm, Merge, page_span, read_any, save_text
from .widgets import Dialog, ask, button, by_pause, dropped_files, label, row, run_job, warn

ALL_PAGES = "예: 1-3, 5 (비워 두면 모든 페이지에 적용)"
TIPS = {"merge": "여러 파일을 PDF 하나로 합칩니다. 한글·Word·Excel·이미지 파일도 넣을 수 있습니다", "split": "PDF를 여러 파일로 나눕니다. 예를 들어 10페이지 문서를 한 페이지씩 파일 10개로 만들거나, 메일에 첨부할 수 있게 파일당 10MB 이하로 나눕니다",
        "extract": "필요한 페이지만 선택해 새 PDF로 저장합니다. 예: 1-3, 5", "turn": "옆으로 누웠거나 뒤집힌 페이지를 바로 세웁니다", "to_pdf": "사진이나 스캔 이미지를 모아 PDF 하나로 만듭니다",
        "to_image": "페이지를 JPG나 PNG 이미지로 저장합니다. 메신저로 보내거나 다른 문서에 넣을 때 사용합니다", "scanned": "도장이나 서명을 넣은 문서를 인쇄해서 스캔한 것 같은 PDF로 저장합니다", "photos": "PDF에 들어 있는 사진과 로고만 따로 저장합니다", "text": "PDF의 텍스트만 TXT나 Word 파일로 저장합니다",
        "cover": "PDF 맨 앞에 표지로 쓸 파일을 넣습니다", "mark": "페이지마다 '사본', '대외비' 같은 텍스트나 로고를 흐리게 넣습니다", "lock": "파일을 열 때 암호를 입력하게 하거나, 걸려 있는 암호를 해제합니다",
        "props": "파일 이름은 바꿨는데 뷰어나 브라우저에 예전 제목이 보일 때 사용합니다. 작성자도 바꿀 수 있습니다", "mend": "손상된 PDF에서 읽을 수 있는 페이지만 새 PDF로 저장합니다"}  # Description shown on mouse hover
SIZE = 457, 395  # 473x434 including the window frame. Opens small so files are easy to drag in from the desktop
PIECE = 40  # When splitting a long document, first cut it into pieces of this size. Reading the whole document for each saved page takes long


def some(text, n):
    """Typed page numbers to a page list. All pages if empty."""
    return sorted({p for g in ops.ranges(text, n) for p in g}) if text.strip() else list(range(n))


def short(path):
    """File name to write in a notice. If long, shorten the middle so the window does not grow."""
    s = Path(path).name
    return raw(s if len(s) <= 30 else s[:16] + "…" + s[-13:])


def pieces(data, groups):
    """Make a new PDF from each group of pages in groups and yield them in order."""
    k = 0
    while k < len(groups):
        j, ps = k + 1, set(groups[k])
        while j < len(groups) and len(ps | set(groups[j])) <= PIECE:
            ps |= set(groups[j])
            j += 1
        ps = sorted(ps)
        part, at = ops.reorder(data, ps), {p: i for i, p in enumerate(ps)}
        for g in groups[k:j]:
            yield part if g == ps else ops.reorder(part, [at[p] for p in g])
        k = j


class Files(Merge):
    """File list placed inside the window. The column for choosing each file's pages to merge shows only when merging."""

    def __init__(self, parent):
        self.kind, self.win = "merge", parent
        super().__init__(parent)
        self.setWindowFlags(Qt.Widget)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.itemAt(0).widget().hide()
        body = self.roll.takeWidget()
        body.removeEventFilter(self.roll)
        self.lay.insertWidget(1, body, 1)  # The frame that scrolls to fit the window size is used only in the separate window
        self.lay.removeWidget(self.roll)
        self.roll.hide()
        for b in (self.yes, self.no, *(b for b in self.findChildren(type(self.yes)) if b.text() == tr("페이지 편집"))):
            b.hide()
        self.setMinimumWidth(0)
        self.lay.setSpacing(6)
        self.body.setSpacing(6)
        self.list.setMinimumHeight(28)
        self.list.setColumnWidth(2, 110)
        self.pics.layout().removeWidget(self.names)  # Move to the next line to fit a narrow window
        self.body.insertWidget(self.body.indexOf(self.pics) + 1, self.names)
        self.hint = QLabel("파일을 끌어다 놓거나 '파일 추가'를 클릭하세요.", self.list.viewport(), alignment=Qt.AlignCenter, objectName="sub")
        self.hint.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.list.viewport().installEventFilter(self)
        self._state()

    def show_for(self, kind):
        self.kind = kind
        self.list.setColumnHidden(2, kind != "merge")
        self._state()

    def eventFilter(self, o, e):
        if e.type() == QEvent.Resize and o is self.list.viewport():
            self.hint.resize(o.size())
        return super().eventFilter(o, e)

    def _state(self):
        super()._state()
        if hasattr(self, "hint"):
            self.hint.setVisible(not self.files())
        self.names.setVisible(self.pics.isVisibleTo(self) and self.kind in ("merge", "to_pdf"))
        join = self.kind in ("merge", "to_pdf")
        for w in (self.pics, self.marks, self.warnline):
            if not join or self.kind == "to_pdf" and w is not self.pics:
                w.hide()
        self.win.renew()

    def refit(self):
        """The size is decided by the window holding this list."""

    def showEvent(self, e):
        QDialog.showEvent(self, e)

    def event(self, e):
        return QDialog.event(self, e)

    def accept(self):
        """It is inside a window, so keep Enter or Esc from closing it."""

    reject = accept


class Mini(Dialog):
    def __init__(self, files=(), store=None):
        super().__init__(None, Qt.Window | Qt.WindowMinimizeButtonHint | Qt.WindowMaximizeButtonHint | Qt.WindowCloseButtonHint)
        self.setWindowTitle("요랑이 PDF 도구")
        self.store, self.folder, self.saved, self.busy = store or library.Settings(), None, [], False
        self.setAcceptDrops(True)
        self.kinds = QListWidget(objectName="kinds")
        self.kinds.setAccessibleName("작업 선택")
        self.kinds.setFlow(QListWidget.TopToBottom)  # Arrange in two rows so every task is visible at a glance
        self.kinds.setWrapping(True)
        self.kinds.setUniformItemSizes(True)
        self.kinds.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.kinds.viewport().installEventFilter(self)
        self.kinds.installEventFilter(self)
        self.pages = QStackedWidget()
        self.roll = QScrollArea(widgetResizable=True, focusPolicy=Qt.NoFocus)  # When there is a lot to set, as with watermarks, only this part scrolls
        self.roll.setWidget(self.pages)
        self.note, self.told = label("", "sub", True), label("", "hello", True)
        self.go = button("실행", self.run, "main")
        self.files = None
        self.ways = {}  # Per task (description, button text, action)
        for key, name, what, do, fn in (
                ("merge", "PDF 병합", "순서를 바꾸려면 파일을 드래그하세요. 일부 페이지만 병합하려면 '병합할 페이지'를 클릭해 번호를 입력하세요. (예: 1-3, 5)", "병합", self._merge),
                ("split", "PDF 분할", "PDF를 페이지 수나 파일 크기 기준으로 분할해 새 폴더에 저장합니다.", "분할", self._split),
                ("extract", "PDF 페이지 추출", "필요한 페이지만 새 PDF로 저장합니다.", "추출", self._extract),
                ("turn", "PDF 페이지 회전", "지정한 페이지를 회전한 뒤 문서 전체를 새 PDF로 저장합니다.", "회전", self._turn),
                ("to_pdf", "이미지를 PDF로 변환", "목록의 이미지를 순서대로 하나의 PDF로 변환합니다.", "변환", self._merge),
                ("to_image", "PDF를 이미지로 변환", "", "변환", self._to_image),
                ("scanned", "스캔한 것처럼 저장", "각 페이지를 인쇄한 뒤 스캔한 것처럼 이미지로 바꿉니다.", "저장", self._scanned),
                ("photos", "PDF 이미지 추출", "PDF에 포함된 이미지를 원래 크기로 추출해 새 폴더에 저장합니다.", "추출", self._photos),
                ("text", "PDF 텍스트 추출", "PDF의 텍스트를 TXT나 Word 파일로 저장합니다. 스캔한 문서는 텍스트 인식(OCR)을 먼저 실행하세요.", "추출", self._text),
                ("cover", "PDF 표지 삽입", "선택한 표지를 PDF 맨 앞에 삽입합니다.", "삽입", self._cover),
                ("mark", "PDF 워터마크 삽입", "", "삽입", self._mark),
                ("lock", "PDF 암호 설정", "암호를 잊으면 새 파일을 열 수 없습니다.", "저장", self._lock),
                ("props", "PDF 문서 속성 변경", "제목은 뷰어와 브라우저에 파일 이름 대신 표시됩니다.", "변경", self._props),
                ("mend", "PDF 복구", "손상된 PDF에서 읽을 수 있는 페이지를 새 PDF로 저장합니다.", "복구", self._mend)):
            self.ways[key] = what, do, fn
            self.kinds.addItem(name)
            self.kinds.item(self.kinds.count() - 1).setToolTip(by_pause(TIPS[key], 360))
            self.pages.addWidget(self._page(key))
        self.files = Files(self)
        self.where, self.back = label("", "sub"), button("원본 폴더 사용", lambda: self._to(None))
        self.where.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)  # A long folder name does not widen the window
        self.name, self.said = label("", "h2"), label("", wrap=True)
        self.open_btn, self.show_btn = button("파일 열기", self._open), button("폴더 열기", lambda: self._show_file())
        first, work = QWidget(), QWidget()
        a = QVBoxLayout(first)
        a.setContentsMargins(0, 0, 0, 0)
        a.setSpacing(0)
        self.head = Rail(side=True)
        h = QVBoxLayout(self.head)
        h.setContentsMargins(20, 14, 128, 14)
        h.addWidget(self.told)
        self.head.setFixedHeight(82)
        a.addWidget(self.head)
        inner = QVBoxLayout()
        inner.setContentsMargins(10, 10, 10, 10)
        inner.addWidget(self.kinds)
        a.addLayout(inner, 1)
        b = QVBoxLayout(work)
        b.setContentsMargins(12, 8, 12, 10)
        b.setSpacing(6)
        b.addLayout(row(button("이전", self._first), self.name, None, self.open_btn, self.show_btn, gap=6))
        b.addWidget(self.note)
        b.addWidget(self.files, 1)
        b.addWidget(self.roll)
        b.addWidget(self.said)
        b.addLayout(row(label("저장 위치"), self.where, self.back, button("폴더 변경", self._pick), self.go, stretch=1, gap=6))
        self.steps = QStackedWidget()
        self.steps.addWidget(first)
        self.steps.addWidget(work)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.steps)
        self.go.setDefault(True)
        self.kinds.currentRowChanged.connect(self._choose)
        self.kinds.itemClicked.connect(self._work)
        self.kinds.itemActivated.connect(self._work)
        self.kinds.setCurrentRow(0)
        self._to(None)
        self._say("")
        self._first()
        self.resize(*SIZE)
        if files:
            self.files.add(files)

    def eventFilter(self, o, e):
        if o is self.kinds and e.type() == QEvent.KeyPress and e.key() in (Qt.Key_Up, Qt.Key_Down, Qt.Key_Left, Qt.Key_Right) and not self.kinds.selectedItems():
            self.kinds.currentItem().setSelected(True)  # The first arrow key press selects starting from the first task
            return True
        if e.type() == QEvent.Resize and o is self.kinds.viewport():  # Split in half into two rows
            half = (self.kinds.count() + 1) // 2
            cell = QSize(o.width() // 2, max(30, o.height() // half))
            for i in range(self.kinds.count()):
                self.kinds.item(i).setSizeHint(cell - QSize(6, 4))
            self.kinds.setGridSize(cell)
        return super().eventFilter(o, e)

    def _first(self):
        """Screen for choosing a task."""
        self.steps.setCurrentIndex(0)
        self.kinds.setFocus()
        self.kinds.clearSelection()  # Do not look as if the first task is already chosen on open. Shown once an arrow key is pressed
        self.renew()

    def _work(self, *_):
        """Screen for adding files for the chosen task and running it."""
        self._say("")
        self.steps.setCurrentIndex(1)
        self._fit()
        self.files.list.setFocus()

    # ----- settings per task -----
    def _page(self, key):
        w, f = QWidget(), QFormLayout()
        if key == "mark":
            f = self.mark = MarkForm(self.store, lambda: self._fit())
        elif key == "extract":
            self.ext_pages, self.ext_how = QLineEdit(placeholderText="예: 1-3, 5"), QComboBox()
            self.ext_how.addItems(["한 파일로 저장", "쉼표로 구분한 항목마다 저장"])
            f.addRow("추출할 페이지", self.ext_pages)
            f.addRow("저장 방법", self.ext_how)
        elif key == "split":
            self.per = QSpinBox(minimum=1, maximum=9999, value=1, suffix="페이지씩")
            from .sizepick import SizePick
            self.split_how, self.split_size = QComboBox(), SizePick()
            self.split_how.addItems(["페이지 수", "파일 크기"])
            f.addRow("분할 기준", self.split_how)
            f.addRow("분할 단위", self.per)
            f.addRow("파일당 최대 크기", self.split_size)

            def turn(i):
                f.setRowVisible(self.per, i == 0)
                f.setRowVisible(self.split_size, i == 1)
                self._fit()
            self.split_how.currentIndexChanged.connect(turn)
            f.setRowVisible(self.split_size, False)
        elif key == "turn":
            self.deg, self.turn_pages = QComboBox(), QLineEdit(placeholderText=ALL_PAGES)
            for t, d in (("오른쪽으로 90도", 90), ("왼쪽으로 90도", 270), ("180도", 180)):
                self.deg.addItem(t, d)
            f.addRow("회전 각도", self.deg)
            f.addRow("회전할 페이지", self.turn_pages)
        elif key == "props":
            self.told_how, self.told_text = {}, {}
            for k, t, ways in (("title", "제목", ("파일 이름을 제목으로 사용", "직접 입력", "삭제", "변경 안 함")), ("author", "작성자", ("변경 안 함", "직접 입력", "삭제"))):
                c, e = QComboBox(), QLineEdit(enabled=False)
                c.addItems(ways)
                c.currentIndexChanged.connect(lambda _, c=c, e=e: e.setEnabled(c.currentText() == "직접 입력"))
                self.told_how[k], self.told_text[k] = c, e
                f.addRow(t, row(c, e, stretch=1))
        elif key == "lock":
            self.lock_how, self.pw, self.pw2 = QComboBox(), QLineEdit(echoMode=QLineEdit.Password), QLineEdit(echoMode=QLineEdit.Password)
            self.lock_how.addItems(["암호 설정", "암호 해제"])
            f.addRow("작업", self.lock_how)
            f.addRow("새 암호", self.pw)
            f.addRow("암호 확인", self.pw2)
            self.lock_how.currentIndexChanged.connect(lambda i: [w.setEnabled(i == 0) for w in (self.pw, self.pw2)])
        elif key == "cover":
            self.cover_path = QLineEdit(readOnly=True, placeholderText="PDF나 이미지 파일")
            f.addRow("표지 파일", row(self.cover_path, button("선택", self._pick_cover), stretch=0))
        elif key == "to_image":
            self.shape, self.dpi, self.gray, self.image_pages = QComboBox(), QComboBox(), QCheckBox("흑백으로 저장"), QLineEdit(placeholderText=ALL_PAGES)
            for t, k in (("JPG", "jpg"), ("PNG", "png"), ("BMP", "bmp"), ("TIFF (변환할 페이지를 한 파일에 저장)", "tif")):
                self.shape.addItem(t, k)
            for n, t in ((72, "화면용"), (150, "보통"), (300, "인쇄용"), (600, "고화질")):
                self.dpi.addItem(f"{n} dpi ({t})", n)
            self.dpi.setCurrentIndex(1)
            f.addRow("형식", self.shape)
            f.addRow("해상도", row(self.dpi, self.gray, stretch=0))
            f.addRow("변환할 페이지", self.image_pages)
        elif key == "scanned":
            from .twin import looks
            self.scan_how, self.scan_pages = looks(), QLineEdit(placeholderText="예: 1-3, 5 (비워 두면 모든 페이지 저장)")
            color, level, dpi = self.scan_how
            f.addRow("색상", row(color, label("세기"), level, stretch=0))
            f.addRow("화질", dpi)
            f.addRow("저장할 페이지", self.scan_pages)
        elif key == "text":
            self.text_kind = QComboBox()
            self.text_kind.addItem("텍스트 파일 (.txt)", "txt")
            self.text_kind.addItem("Word 문서 (.docx)", "docx")
            f.addRow("형식", self.text_kind)
        f.setContentsMargins(0, 0, 0, 0)
        f.setVerticalSpacing(6)
        w.setLayout(f)
        return w

    @property
    def kind(self):
        return list(self.ways)[self.kinds.currentRow()]

    def _choose(self, i):
        what, do, _ = self.ways[self.kind]
        self.note.setText(what)
        self.note.setVisible(bool(what))
        self.name.setText(raw(self.kinds.currentItem().text()))
        self.go.setText(do)
        self.pages.setCurrentIndex(i)
        self.roll.setVisible(self.kind not in ("merge", "to_pdf", "photos", "mend"))
        self._fit()
        self.files.show_for(self.kind)
        self._say("")

    def _fit(self):
        """Fit the height of the settings area to the current task. The file list takes the remaining height."""
        if w := self.pages.currentWidget():
            w.layout().activate()
            high = w.sizeHint().height()
            self.pages.setFixedHeight(high)
            self.roll.setFixedHeight(min(high, 104))

    def renew(self):
        n = len(self.files.files()) if self.files else 0
        self.go.setEnabled(n > 0)
        self.told.setText(f"파일 {n}개를 선택했습니다. 실행할 작업을 선택하세요." if n else "작업을 선택하세요. 파일을 이 창에 먼저 끌어다 놓아도 됩니다.")

    def _to(self, folder):
        self.folder = folder
        self.where.setText(str(folder) if folder else "원본과 같은 폴더")
        self.where.setToolTip(str(folder or ""))
        self.back.setVisible(bool(folder))

    def _pick(self):
        d = QFileDialog.getExistingDirectory(self, "저장 폴더 선택", str(self.folder or self._home(self.files.files())))
        if d:
            self._to(Path(d))

    def _pick_cover(self):
        f = QFileDialog.getOpenFileName(self, "표지로 사용할 파일 선택", "", FILES)[0]
        if f:
            self.cover_path.setText(f)

    @staticmethod
    def _home(files):
        return Path(files[0]).parent if files else ""

    def _say(self, text, saved=()):
        self.saved = [str(p) for p in saved]
        self.said.setText(text)
        self.said.setVisible(bool(text))
        self.show_btn.setVisible(bool(saved))
        self.open_btn.setVisible(len(saved) == 1 and self.saved[0].lower().endswith(".pdf"))

    def _show_file(self):
        subprocess.Popen(["explorer", "/select,", os.path.normpath(self.saved[0])])

    def _open(self):
        from .main import new_window
        new_window(self.saved[0])

    def dragEnterEvent(self, e):
        dropped_files(e)

    dragMoveEvent = dragEnterEvent

    def dropEvent(self, e):
        """Accept files even if dropped before a task is chosen."""
        self.files.dropEvent(e)

    # ----- run -----
    def run(self):
        if self.busy:
            return
        self.busy = True
        self._say("")
        try:
            self.ways[self.kind][2]()
        except EditError as e:
            warn(self, str(e))
        except Exception as e:
            library.log_error(e)
            warn(self, "작업을 완료하지 못했습니다. 원본 파일은 변경되지 않았습니다.")
        finally:
            self.busy = False

    def _place(self, f):
        return self.folder or Path(f).parent

    def _merge(self):
        fs = self.files.files()
        if self.kind == "to_pdf" and (other := {f: "이미지 파일이 아닙니다." for f in fs if Path(f).suffix.lower() not in convert.IMG}):
            raise EditError(self.files.failed(convert.FileError(other)))
        try:
            was = self.files.wants()
            if self.kind == "to_pdf":  # The hidden column may hold page numbers typed during merge
                self.files.wants = lambda: [(f, "") for f, _ in was]
            data = self.files.result_pdf()
        except EditError as e:
            raise EditError(self.files.failed(e)) from e
        finally:
            self.files.__dict__.pop("wants", None)
        if data is None:
            return
        path = engine.free_path(self._place(fs[0]) / f"{Path(fs[0]).stem}{tr('_합본') if len(fs) > 1 else ''}.pdf")
        path = run_job(self, "저장하는 중입니다.", lambda step: engine.write(path, data, fs))
        more = " 새 PDF는 암호와 제한 없이 저장했습니다." if self.files.locked else ""
        self._say(f"파일 {len(fs)}개를 '{short(path)}' 파일로 저장했습니다.{more}", [path])

    def _each(self, title, make, check=lambda data: None):
        """Run make(content, info, original path, step) for each file in the list. make returns a list of saved paths. A failure on one file does not stop the rest.
        check is a function that validates the input before running."""
        files, saved, bad, signed, stopped, done = self.files.files(), [], {}, 0, False, 0
        self.keep = files
        for f in files:
            if any(engine.same_file(f, p) for p in saved):  # The original vanished while running and a new file was saved under its name
                bad[f] = "파일을 찾을 수 없습니다."
                continue
            self.fresh, self.dirs = [], []  # Results saved for this file and folders newly created
            try:
                got = read_any(self, f, True)
                if not got:  # Cancelled at the password prompt
                    bad[f] = "암호를 입력하지 않았습니다."
                    continue
                check(got[0])
                name = f"'{short(f)}' 파일을 " if len(files) > 1 else ""
                new = run_job(self, name + title, lambda step: self._try(make, got, Path(f), step), True)
            except convert.FileError as e:
                bad |= e.bad
                continue
            except EditError as e:
                bad[f] = str(e)
                if self.fresh:
                    saved += self.fresh
                    bad[f] = bad[f].split("\n\n")[0] + f" 이 파일로 만든 파일 {len(self.fresh)}개는 이미 저장되었습니다."
                continue
            if new is None:  # If cancelled while writing a file, stop after the save completes
                self._undo()
                stopped = True
                break
            done += 1
            signed += got[1].signed and any(str(p).lower().endswith(".pdf") for p in new)
            saved += new
        text = "작업을 취소했습니다." if stopped else ""
        if saved:
            text += f"{' ' if text else ''}" + (f"'{short(saved[0])}' 파일이 저장되었습니다." if len(saved) == 1 else f"새 파일 {len(saved)}개를 저장했습니다.")
            if signed:
                text += " 새 파일에서는 기존 전자서명이 유효하지 않습니다."
        self._say(text, saved)
        if bad:
            left = len(files) - len(bad)
            warn(self, f"파일 {len(bad)}개를 처리하지 못했습니다." + (f" 나머지 {left}개는 처리했습니다." if left and left == done else "") + "\n\n" + convert.reasons(bad, files))

    def _try(self, make, got, f, step):
        """Run make. If cancelled midway, leave no results saved for this file."""
        self.step = step
        try:
            out = make(got[0], got[1], f, step)
            self.fresh = list({str(p): p for p in (*self.fresh, *out)}.values())
            return out
        except InterruptedError:
            self._undo()
            raise

    def _undo(self):
        """Delete the results saved for the cancelled file."""
        for p in self.fresh:
            Path(p).unlink(missing_ok=True)
        for d in self.dirs:
            shutil.rmtree(d, ignore_errors=True)  # The folder was just made, so it holds only files saved this time
        self.fresh, self.dirs = [], []

    def _pdf(self, f, tail, data, info):
        """Reapply the original password and restrictions and save."""
        out = engine.seal_up(data, info)
        self.step(0, 0)  # Check for cancellation before saving
        self.fresh.append(engine.write(engine.free_path(self._place(f) / f"{f.stem}{tail}.pdf", self.keep), out, self.keep))
        return self.fresh[-1]

    def _new_folder(self, f, tail):
        p = engine.free_path(self._place(f) / f"{f.stem}{tail}")
        try:
            os.mkdir(p)
        except OSError as e:
            raise EditError("폴더를 만들 수 없습니다. '폴더 변경'을 클릭해 다른 저장 위치를 선택하세요.") from e
        self.dirs.append(Path(str(p)))
        return self.dirs[-1]

    def _many(self, f, tail, make):
        """Save several files into a new folder. If none could be saved or it is cancelled midway, leave no folder either."""
        d = self._new_folder(f, tail)
        try:
            out = make(d)
            self.step(0, 0)
            return out
        except InterruptedError:  # The folder was just made, so it holds only files saved this time
            shutil.rmtree(d, ignore_errors=True)
            raise
        except Exception:
            self.fresh += sorted(d.iterdir())  # Even if stopped for lack of disk space, show the files saved earlier in the results
            raise
        finally:
            try:
                os.rmdir(d)  # Removed only if empty
            except OSError:
                pass

    def _extract(self):
        text, apart = self.ext_pages.text(), self.ext_how.currentIndex() == 1
        if not text.strip():
            self.ext_pages.setFocus()
            raise EditError("추출할 페이지 번호를 입력하세요. (예: 1-3, 5)")
        ops.ranges(text, 99999)  # Report bad input before reading files

        def make(data, info, f, step):
            with engine.opened(data) as d:
                groups = ops.ranges(text, len(d))
            if not apart:
                groups = [[p for g in groups for p in g]]
            out = []
            for i, (g, new) in enumerate(zip(groups, pieces(data, groups))):
                step(i, len(groups))
                out.append(self._pdf(f, f"_{page_span([p + 1 for p in g])}페이지", new, info))
            return out
        self._each("추출하는 중입니다.", make)

    def _split_size(self):
        """Split so that no file exceeds the set size."""
        from ..sizesplit import split
        from .sizepick import told
        most, big = self.split_size.limit(), {}

        def make(data, info, f, step):
            build = lambda srcs, lv: engine.seal_up(ops.assemble(srcs, lv), info)
            with engine.opened(data) as d:
                n = len(d)
            if len(engine.seal_up(data, info)) <= most:
                raise EditError(f"파일 크기가 이미 {told(most)} 이하입니다.")
            if n < 2:
                raise EditError("1페이지 문서는 분할할 수 없습니다.")

            def save(folder):
                out, wide, alone = [], 3 if len(data) / most > 60 else 2, []
                for a, b, new in split([data], [ops.Leaf(0, i) for i in range(n)], most, build, step):
                    out.append(engine.write(engine.free_path(folder / f"{f.stem}_{len(out) + 1:0{wide}d}.pdf"), new))
                    alone += [a + 1] if len(new) > most else []
                step(0, 0)
                if alone:
                    big[f] = alone
                return out
            return self._many(f, tr("_분할"), save)
        self._each("분할하는 중입니다.", make)
        if big and self.saved:
            many = len(self.files.files()) > 1
            self.said.setText(self.said.text() + "".join(f" {f'{short(f)} 파일의 ' if many else ''}{page_span(ps)}페이지는 {told(most)}보다 커서 따로 저장했습니다." for f, ps in big.items()))

    def _split(self):
        if self.split_how.currentIndex() == 1:
            return self._split_size()
        per = self.per.value()

        def make(data, info, f, step):
            with engine.opened(data) as d:
                n = len(d)
            if n <= per:
                raise EditError(f"이 PDF는 {n}페이지입니다. '분할 단위'에 {n}보다 작은 숫자를 입력하세요." if n > 1 else "1페이지 문서는 분할할 수 없습니다.")
            groups = [list(range(i, min(i + per, n))) for i in range(0, n, per)]

            def save(folder):
                out, wide = [], len(str(len(groups)))
                for i, new in enumerate(pieces(data, groups)):
                    step(i, len(groups))
                    out.append(engine.write(engine.free_path(folder / f"{f.stem}_{i + 1:0{max(2, wide)}d}.pdf"), engine.seal_up(new, info)))
                return out
            return self._many(f, tr("_분할"), save)
        self._each("분할하는 중입니다.", make)

    def _turn(self):
        deg, text = self.deg.currentData(), self.turn_pages.text()

        def make(data, info, f, step):
            with engine.opened(data) as d:
                ps = some(text, len(d))
            return [self._pdf(f, tr("_회전"), ops.rotate(data, ps, deg), info)]
        self._each("회전하는 중입니다.", make)

    def _cover(self):
        c = self.cover_path.text()
        if not c:
            raise EditError("표지로 사용할 파일을 선택하세요.")
        got = read_any(self, c, True)
        if got and (not got[1].encrypted or ask(self, "표지로 선택한 파일에 암호나 사용 제한이 설정되어 있습니다. 표지의 암호와 제한은 새 PDF에 적용되지 않습니다.\n계속할까요?")):
            pic = Path(c).suffix.lower() in convert.IMG
            self._each("표지를 삽입하는 중입니다.", lambda data, info, f, step: [self._pdf(f, tr("_표지"), ops.cover(data, got[0], pic), info)])

    def _mark(self):
        self.mark.check()
        put, text = self.mark.maker(), self.mark.pages.text()

        def make(data, info, f, step):
            with engine.opened(data) as d:
                ps = some(text, len(d))
            return [self._pdf(f, tr("_워터마크"), put(data, ps), info)]
        self._each("워터마크를 삽입하는 중입니다.", make)

    def _lock(self):
        off, pw = self.lock_how.currentIndex() == 1, self.pw.text()
        if not off and not pw:
            self.pw.setFocus()
            raise EditError("새 암호를 입력하세요.")
        if not off and pw != self.pw2.text():
            self.pw2.setFocus()
            raise EditError("입력한 암호가 서로 일치하지 않습니다.")

        def make(data, info, f, step):
            if off and not info.password:
                raise EditError("열기 암호가 설정되어 있지 않습니다.")
            new = replace(info, encrypted=True, password="" if off else pw, perms=info.perms if info.encrypted else -1)  # Keep print and copy restrictions
            if off and engine.free(new):
                new = engine.Info(signed=info.signed)
            return [self._pdf(f, tr("_암호해제") if off else tr("_암호"), data, new)]
        self._each("저장하는 중입니다.", make)
        for w in (self.pw, self.pw2):
            w.clear()

    def _props(self):
        want = {k: (c.currentText(), self.told_text[k].text().strip()) for k, c in self.told_how.items()}
        for k, (how, text) in want.items():
            if how == "직접 입력" and not text:
                self.told_text[k].setFocus()
                raise EditError("제목을 입력하세요." if k == "title" else "작성자를 입력하세요.")
        if all(how == "변경 안 함" for how, _ in want.values()):
            raise EditError("변경할 항목을 선택하세요.")

        def make(data, info, f, step):
            tail = "" if self.folder and Path(self.folder) != f.parent else tr("_속성")
            name = Path(engine.free_path(self._place(f) / f"{f.stem}{tail}.pdf", self.keep)).stem  # Name of the file to be newly saved
            new = {k: {"파일 이름을 제목으로 사용": name, "직접 입력": text, "삭제": ""}[how] for k, (how, text) in want.items() if how != "변경 안 함"}
            return [self._pdf(f, tail, engine.set_meta(data, {**engine.told(data), **new}), info)]
        self._each("변경하는 중입니다.", make)

    def _to_image(self):
        kind, dpi, gray, text = self.shape.currentData(), self.dpi.currentData(), self.gray.isChecked(), self.image_pages.text()

        def make(data, info, f, step):
            with engine.opened(data) as d:
                ps = some(text, len(d))
            if kind == "tif":
                self.fresh += ops.export_images(data, self._place(f), f.stem, kind, dpi, ps, gray, step)
                step(0, 0)
                return self.fresh
            return self._many(f, tr("_이미지"), lambda d: ops.export_images(data, d, f.stem, kind, dpi, ps, gray, step))
        self._each("이미지로 변환하는 중입니다.", make)

    def _scanned(self):
        (color, level, dpi), text = (c.currentData() for c in self.scan_how), self.scan_pages.text()

        def make(data, info, f, step):
            from .. import scanlook
            with engine.opened(data) as d:
                ps = some(text, len(d))
            return [self._pdf(f, tr("_스캔"), scanlook.build(data, ps, color, level, dpi, step=step), info)]
        self._each("스캔한 문서처럼 변환하는 중입니다.", make)

    def _photos(self):
        def make(data, info, f, step):
            out = self._many(f, tr("_이미지"), lambda d: ops.extract_images(data, d, f.stem, step=step))
            if not out:
                raise EditError("PDF에 추출할 이미지가 없습니다.")
            return out
        self._each("이미지를 추출하는 중입니다.", make)

    def _text(self):
        ext = self.text_kind.currentData()

        def make(data, info, f, step):
            texts = ops.plain_text(data)
            if not any(t.strip() for t in texts):
                raise EditError("추출할 텍스트가 없습니다. 스캔한 문서라면 요랑이 PDF에서 텍스트 인식(OCR)을 실행한 뒤 다시 추출하세요.")
            step(0, 0)
            self.fresh.append(save_text(data, ext, engine.free_path(self._place(f) / f"{f.stem}.{ext}", self.keep), self.keep, texts))
            step(0, 0)
            return self.fresh
        self._each("텍스트를 추출하는 중입니다.", make)

    def _mend(self):
        def make(data, info, f, step):
            if not info.repaired:
                raise EditError("손상된 부분을 찾지 못했습니다.")
            with engine.opened(data) as d:
                new = engine.dump(d)
            return [self._pdf(f, tr("_복구"), new, info)]
        self._each("복구하는 중입니다.", make)


def main(files=()):
    from .main import start
    app = start()
    s = library.Settings()
    theme.apply(app, s.get("mode", "system"), s.get("tone", ""))
    w = Mini(store=s)
    w.show()
    if files:
        QTimer.singleShot(0, lambda: w.files.add(files))
    return app.exec()
