"""Self-test. YorangPDF.exe --self-test result.txt [folder with real PDFs]
With the built executable, uses every menu function, every tool window task and every form once, then reopens the saved files to check them. Not imported in normal
use.
Adding a menu or task without adding it here fails as 'no test'. No screen is shown (offscreen), and the real printer, clipboard, registry and user data folder are
not used."""
import gc
import io
import os
import shutil
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

from . import lang
from .lang import korean, tr

MOST, LONG = 285, 90  # Time (seconds) allowed for the whole run and for one test. Past it, treat as hung, record the results so far and exit
ACTS, MORE, MINI = {}, [], {}  # {menu: test}, [(name, test)], {tool window task: test}


def act(*keys):
    """Function that checks menu keys. If one test uses several menus in turn, list them together."""
    def put(fn):
        ACTS.update(dict.fromkeys(keys, fn))
        return fn
    return put


def more(name):
    return lambda fn: MORE.append((name, fn)) or fn


def tool(key):
    return lambda fn: MINI.setdefault(key, fn)


def flat(s):
    return "".join(s.split())


class Registry:
    """Dictionary used in place of the registry. Has only what openwith uses from winreg."""
    HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE, REG_SZ, KEY_ALL_ACCESS, KEY_SET_VALUE = 1, 2, 1, 1, 1

    def __init__(self):
        self.keys = {}

    class _Key(str):
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

    def OpenKey(self, root, key, *_):
        if not any(k == key or k.startswith(key + "\\") for k in self.keys):
            raise FileNotFoundError(key)
        return self._Key(key)

    def CreateKey(self, root, key):
        self.keys.setdefault(key, {})
        return self._Key(key)

    def CloseKey(self, key):
        pass

    def SetValueEx(self, key, name, _, kind, value):
        self.keys[key][name] = value

    def QueryValueEx(self, key, name):
        if name not in self.keys.get(key, {}):
            raise FileNotFoundError(name)
        return self.keys[key][name], 1

    def _kids(self, key):
        return sorted({k[len(key) + 1:].split("\\")[0] for k in self.keys if k.startswith(key + "\\")})

    def QueryInfoKey(self, key):
        return len(self._kids(key)), len(self.keys.get(key, {})), 0

    def EnumKey(self, key, i):
        return self._kids(key)[i]

    def DeleteKey(self, root, key):
        self.keys.pop(key, None)

    def DeleteValue(self, key, name):
        if name not in self.keys.get(key, {}):
            raise FileNotFoundError(name)
        del self.keys[key][name]


class Bench:
    """The window and hands used by the tests. Everything that goes outside is blocked here and recorded in ran."""

    def __init__(self, tmp):
        from PySide6.QtCore import QTimer
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtPrintSupport import QPrinter
        from PySide6.QtWidgets import QApplication, QFileDialog
        import subprocess
        import win32com.client
        from . import library, openwith, tourdoc
        from .ui import main, printing
        self.tmp, self.n, self.ran, self.files, self.hands, self.broken, self.busy = tmp, 0, [], [], [], [], []
        self.app = main.start()
        tourdoc.put(tmp / "예제")
        self.sample = lambda name: str(tmp / "예제" / name)
        self.main, self.reg, bench = main, Registry(), self
        pick = lambda *a, **k: (bench._file(), "")
        QFileDialog.getOpenFileName = QFileDialog.getSaveFileName = pick
        QFileDialog.getOpenFileNames = lambda *a, **k: (bench._file(), "")
        QFileDialog.getExistingDirectory = lambda *a, **k: bench._file()
        os.startfile = lambda p, *a: self.ran.append(str(p))
        QDesktopServices.openUrl = lambda u: self.ran.append(u.toString())
        fake = type(sys)("subprocess")  # Leave the Popen that other components inherit, and block only what the program uses
        fake.__dict__.update(subprocess.__dict__)
        fake.Popen = lambda cmd, *a, **k: self.ran.append(" ".join(map(str, cmd)))
        from .ui import mini
        main.subprocess = mini.subprocess = fake
        openwith.winreg, openwith.ROOT, openwith._tell = self.reg, 1, lambda: None
        openwith.is_default = lambda: False
        real, folder = win32com.client.Dispatch, tmp / "바로 가기"
        folder.mkdir()

        class Shell:
            """Shortcuts are really created, but in the test folder instead of on the desktop."""

            def __init__(self):
                self.sh = real("WScript.Shell")

            def SpecialFolders(self, where):
                (folder / where).mkdir(exist_ok=True)
                return str(folder / where)

            def CreateShortcut(self, at):
                assert str(folder) in at
                return self.sh.CreateShortcut(at)
        win32com.client.Dispatch = lambda name, *a: Shell() if name == "WScript.Shell" else real(name, *a)
        self.links = folder

        class Printer(QPrinter):
            """Prints to a PDF file instead of a printer."""

            def __init__(self, info=None, mode=QPrinter.HighResolution):
                super().__init__(mode)
                self.setOutputFormat(QPrinter.PdfFormat)
                self.setOutputFileName(str(tmp / "인쇄.pdf"))

        class Printers:
            availablePrinterNames = staticmethod(lambda: ["점검용 프린터"])
            defaultPrinterName = staticmethod(lambda: "점검용 프린터")
            printerInfo = staticmethod(lambda name: None)
        printing.QPrinter, printing.QPrinterInfo, printing.paper_sizes = Printer, Printers, lambda name: []
        if not getattr(sys, "frozen", False):  # Also exercise what the executable does when testing from source
            sys.frozen = True
        self.log = library.DATA / "error.log"
        self.renew()
        self.look = QTimer.singleShot
        self.look(10, self._look)
        self.qapp = QApplication

    def renew(self):
        """Opens a new window."""
        w = self.w = self.main.MainWindow()
        w.vault.set("keep", True)
        w.vault.set("orgs", [{"회사명": "주식회사 가나다", "대표자": "김대표"}])
        w.vault.set("people", [{"성명": "홍길동", "생년월일": "1990년 1월 2일", "주소": "서울시 중구 1"}])
        w.resize(1300, 900)
        w.show()
        self.view = w.view

    # ----- Dialogs and file picking -----
    def _file(self):
        assert self.files, "예상하지 않은 파일 선택 창이 열렸습니다."
        f = self.files.pop(0)
        return [str(x) for x in f] if isinstance(f, list) else str(f)

    def _look(self):
        """Uses what is in hands, in turn, for each dialog that appears. If it is a string, that button is pressed. Schedules itself again first so it keeps watching
        even when another dialog opens inside one."""
        self.look(10, self._look)
        b = self.qapp.activeModalWidget()
        if not b or b.objectName() == "job" or any(b is x for x in self.busy):
            return
        from PySide6.QtWidgets import QAbstractButton, QDialog, QMessageBox
        self.busy.append(b)
        try:
            if not self.hands:
                raise AssertionError(f"예상하지 않은 창: {b.windowTitle()} {b.text() if isinstance(b, QMessageBox) else ''}")
            hand = self.hands.pop(0)
            if isinstance(hand, str):
                hit = next((x for x in b.findChildren(QAbstractButton) if flat(x.text()).replace("&", "") == flat(tr(hand))), None)
                assert hit, f"'{hand}' 버튼이 없습니다: {b.windowTitle()} {b.text() if isinstance(b, QMessageBox) else ''} {[x.text() for x in b.findChildren(QAbstractButton)]}"
                hit.click()
            else:
                hand(b)
        except BaseException as e:
            self.broken.append(e)
            QDialog.done(b, 0)
        finally:
            self.busy.pop()

    def calm(self):
        """Reports what failed in dialogs meanwhile and the errors the program logged."""
        if self.broken:
            raise self.broken.pop(0)
        if self.log.exists():
            s = self.log.read_text("utf-8")
            self.log.unlink()
            raise AssertionError("오류 기록: " + s)
        assert not self.hands, f"창이 {len(self.hands)}개 덜 열렸습니다."
        assert not self.files, "파일 선택 창이 열리지 않았습니다."

    def clear(self):
        """Keeps one test's leftovers out of the next."""
        self.hands, self.files, self.broken, self.ran, self.pushed = [], [], [], [], []
        self.log.unlink(missing_ok=True)
        w = self.w
        w._end_show()
        w.close_find()
        if w.search_open:
            w.search_open.hide()
        if w.doc:
            self.drop()
            w.tool("select")
        for d in [d for d in w.docs if d is not w.doc]:  # Tabs from the previous test
            self.drop(d)
            w.close_tab(d)

    def drop(self, d=None):
        d = d or self.w.doc
        d.keep_as_saved()
        d.draft, d.extra, d.hands = {}, {}, ()

    def do(self, key, *hands, files=()):
        """Triggers a menu. hands is what to do in turn in the dialogs that appear, files what to pick in turn in the file dialogs."""
        self.pushed.append((key, time.time()))
        assert self.w.acts[key].isEnabled(), "메뉴를 쓸 수 없습니다."
        self.call(self.w.acts[key].trigger, *hands, files=files)

    def call(self, fn, *hands, files=()):
        self.hands, self.files = list(hands), list(files)
        fn()
        self.wait(1)
        self.calm()

    def wait(self, ms):
        from PySide6.QtCore import QEventLoop, QTimer
        q = QEventLoop()
        QTimer.singleShot(ms, q.quit)
        q.exec()

    def until(self, fn, what="", ms=8000):
        end = time.time() + ms / 1000
        while not fn():
            assert time.time() < end, f"{what or '화면'}이 바뀌지 않았습니다."
            self.wait(10)

    # ----- Documents -----
    def folder(self):
        self.n += 1
        p = self.tmp / f"{self.n}"
        p.mkdir()
        return p

    def put(self, data, name="문서.pdf"):
        p = self.folder() / name
        p.write_bytes(data)
        return str(p)

    def open(self, data=None, name="문서.pdf"):
        """Opens a file made in a new folder in the window. Without data it is the sample document."""
        from . import tourdoc
        if self.w.doc:
            self.drop()
        self.src, self.data = self.put(data or tourdoc.data(tourdoc.MAIN), name), data or tourdoc.data(tourdoc.MAIN)
        self.call(lambda: self.w.open_path(self.src))
        assert self.w.doc and self.w.doc.src == self.src, "문서를 열지 못했습니다."
        return self.src

    def save(self, *hands, pw=""):
        """Saves, checks that the original is unchanged, then reopens the saved file."""
        self.do("save", *hands)
        out = self.w.doc.out
        assert out and out != self.src and Path(self.src).read_bytes() == self.data, "원본을 바꾸었거나 저장하지 않았습니다."
        assert self.w.doc.clean
        return Paper(out, pw)

    def edited(self, page, *hands, pw=""):
        """Checks that only page changed in the saved file and returns it."""
        out = self.save(*hands, pw=pw)
        old = Paper(self.data)
        assert len(out) == len(old), f"페이지가 {len(old)}개에서 {len(out)}개로 바뀌었습니다."
        assert [n for n in range(len(old)) if out.shot(n) != old.shot(n)] == [page], "바꾼 페이지만 달라져야 합니다."
        return out

    # ----- Mouse -----
    def _mouse(self, kind, n, x, y, down=True):
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        v, p = self.view.viewport(), QPointF(self.view.mapFromScene(self.view.pages[n].mapToScene(x, y)))
        left = Qt.NoButton if kind == QEvent.MouseMove else Qt.LeftButton
        self.app.sendEvent(v, QMouseEvent(kind, p, QPointF(v.mapToGlobal(p.toPoint())), left, Qt.LeftButton if down else Qt.NoButton, Qt.NoModifier))

    def click(self, n, x, y):
        self.drag(n, (x, y), (x, y))

    def drag(self, n, a, b):
        from PySide6.QtCore import QEvent
        self.view.show_rect(n, (min(a[0], b[0]) - 5, min(a[1], b[1]) - 5, max(a[0], b[0]) + 5, max(a[1], b[1]) + 5))
        self.wait(1)
        self._mouse(QEvent.MouseButtonPress, n, *a)
        if a != b:
            for k in (1, 2, 3, 4):
                self._mouse(QEvent.MouseMove, n, a[0] + (b[0] - a[0]) * k / 4, a[1] + (b[1] - a[1]) * k / 4)
        self._mouse(QEvent.MouseButtonRelease, n, *b, down=False)
        self.wait(1)
        self.calm()

    def press(self, text):
        """Presses a button on the task panel."""
        from PySide6.QtWidgets import QPushButton
        next(b for b in self.w.panel_scroll.widget().findChildren(QPushButton) if b.text() == tr(text)).click()
        self.wait(1)
        self.calm()

    def write(self, text):
        """Types into the open editor and finishes."""
        assert self.view.editor, "편집기가 열리지 않았습니다."
        self.view.editor.setPlainText(text)
        self.view.close_editor()
        self.wait(20)
        self.calm()

    def stamp(self):
        """Puts a stamp image into 'Recent images'."""
        from . import engine, library, tourdoc
        library.remember_image(self.w.store, engine.read_image(tourdoc.data(tourdoc.STAMP), True)[0], "도장", 18, True)


class Paper:
    """The reopened PDF."""

    def __init__(self, src, pw="", made=True):
        """made is whether the file was saved by the program. A received document may be damaged."""
        from . import engine
        self.data, self.info = engine.load_bytes(src, pw) if isinstance(src, bytes) else engine.load(src, pw)
        assert not made or not self.info.repaired, "저장한 파일이 손상되었습니다."
        self.raw = src if isinstance(src, bytes) else Path(src).read_bytes()
        self.d = engine.opened(self.data)

    def __len__(self):
        return len(self.d)

    def text(self, n=None):
        return flat("".join(p.get_text() for p in (self.d if n is None else [self.d[n]])))

    def shot(self, n):
        return self.d[n].get_pixmap(dpi=50).samples

    def none(self, s):
        """Whether s remains neither as characters nor in the decompressed bytes."""
        assert flat(s) not in self.text(), f"'{s}'이 남아 있습니다."
        bits = [self.d.xref_object(x).encode() + (self.d.xref_stream(x) or b"" if self.d.xref_is_stream(x) else b"") for x in range(1, self.d.xref_length())]
        assert not any(s.encode(e) in b for e in ("utf-8", "utf-16-be") for b in bits), f"'{s}'이 파일에 남아 있습니다."


# ---------- File ----------
@act("open", "close", "last", "next_file", "prev_file")
def files(b):
    w = b.w
    if w.doc:
        b.drop()
        b.do("close")
    d = b.folder()
    from . import tourdoc
    for n in ("1", "2", "10"):
        (d / f"{n}.pdf").write_bytes(tourdoc.data(tourdoc.MORE))
    b.do("open", files=[d / "1.pdf"])
    assert w.doc.name == "1" and len(b.view.pages) == 2
    b.do("next_file")
    assert w.doc.name == "2"
    b.do("next_file")
    assert w.doc.name == "10"
    b.do("prev_file")
    assert w.doc.name == "2"
    b.do("close")
    assert not w.doc
    b.do("last")
    b.until(lambda: w.doc and w.doc.name == "2", "이전 문서 다시 열기로 연 문서")


@act("new")
def new(b):
    from . import forms
    f = next(f for f in forms.FORMS if f["id"] == "confirm")
    if b.w.doc:
        b.drop()
        b.do("close")
    out = b.folder() / "확인서.pdf"

    def fill(d):
        d._show(f)
        d._use_sample()
        d._save()
    b.do("new", fill, "이대로 저장", files=[out])
    assert "확인서" in Paper(out).text()

    def show(d):
        d._show(f)
        d._use_sample()
        d._open()
    b.do("new", show, "이대로 열기")
    assert "확인서" in flat(b.view.fdoc[0].get_text())
    b.drop()
    # Make a document with a changed approval line, register it as a company form, then delete it
    from . import blanks
    from .ui.formreg import Approval, Register
    pay = next(f for f in forms.FORMS if f["name"] == "지출결의서")

    def register(d):
        a = Approval(d, ["담당", "본부장"])
        assert len(a.edits) == 2
        d._show(pay)
        data = forms.make(pay, {**forms.blank_values(pay, d.vault), "_결재": a.names})
        assert "본부장" in Paper(data).text()
        r = Register(d, data, "점검용 양식", blanks.for_form(data))
        r._done()
        mine = next(f for f in forms.mine() if f["name"] == r.saved)
        assert "홍길동" in Paper(forms.make(mine, {"작성자": "홍길동"})).text()
        forms.delete_mine(mine)
        d.reject()
    b.do("new", register)


@act("window", "mini", "tour")
def windows(b):
    b.w.toured = 0
    for k, s in (("window", ""), ("mini", "--tools"), ("tour", "--tour")):
        if not b.w.acts[k].isVisible():  # The tutorial exists only in Korean
            continue
        b.ran.clear()
        b.do(k)
        assert len(b.ran) == 1 and Path(sys.executable).name in b.ran[0] and b.ran[0].endswith(s), b.ran


@act("save", "put_text")
def text(b):
    b.open()
    b.do("put_text")
    b.click(0, 90, 720)
    b.write("새로 넣은 글")
    assert "새로넣은글" in b.edited(0).text(0)
    b.do("undo")
    assert "새로넣은글" not in b.save().text()


@act("save_as")
def save_as(b):
    b.open()
    out = b.folder() / "다른 이름.pdf"
    b.do("save_as", files=[out])
    assert Paper(out).text() == Paper(b.data).text()
    import zipfile
    d = b.folder()
    for ext, inside in (("hwpx", "Contents/section0.xml"), ("pptx", "ppt/presentation.xml"), ("docx", "word/document.xml")):
        b.do("save_as", "이미지로 저장" if ext == "pptx" else "텍스트 인식 후 저장", files=[d / f"문서.{ext}"])  # The example has a scanned page
        with zipfile.ZipFile(d / f"문서.{ext}") as z:
            assert z.testzip() is None and inside in z.namelist(), ext
    b.do("save_as", files=[d / "페이지.png"])
    assert list(d.glob("페이지*.png"))


@act("password")
def password(b):
    from PySide6.QtWidgets import QComboBox, QLineEdit
    b.open()

    def fill(d):
        how = next(c for c in d.findChildren(QComboBox))
        how.setCurrentIndex(how.findData("new"))
        for e in d.findChildren(QLineEdit):
            e.setText("비밀1!")
        d.yes.click()
    b.do("password", fill)
    b.do("save")
    out = b.w.doc.out
    try:
        Paper(out)
        raise AssertionError("암호 없이 열립니다.")
    except PermissionError:
        pass
    assert Paper(out, "비밀1!").text() == Paper(b.data).text()


@act("meta")
def meta(b):
    from PySide6.QtWidgets import QLineEdit
    b.open()

    def fill(d):
        d.findChildren(QLineEdit)[0].setText("점검 제목")
        d.yes.click()
    b.do("meta", fill)
    assert b.save().d.metadata["title"] == "점검 제목"


@act("print")
def prints(b):
    b.open()
    out, paper = b.folder() / "인쇄용.pdf", b.tmp / "인쇄.pdf"

    def two(d):
        d.arrange.setCurrentIndex(1)
        d._save()
    b.do("print", two, files=[out])
    assert len(Paper(out)) == 3 and Paper(out).text(0), "한 장에 두 페이지씩 놓지 못했습니다."
    b.do("print", lambda d: d.go.click())
    from .engine import fitz
    with fitz.open(paper) as d:
        assert len(d) == 5 and len(set(d[0].get_pixmap(dpi=30).samples)) > 5, "빈 종이가 인쇄됩니다."


@act("recover")
def recovers(b):
    from . import recover
    from .engine import Text
    w = b.w
    b.open()
    b.view.add([Text(0, 90, 720, "복구할 글")])
    w._keep()
    assert w.keeper.done(20)
    w.keeper.lock.close()  # Just release the lock, as if the program had suddenly quit
    w.keeper.dir.rename(w.keeper.dir.with_name("0_old"))
    w.keeper, w.kept = recover.Keeper(w.keeper.gate), None
    b.drop()
    b.do("close")
    b.do("recover", lambda d: d.yes.click())
    assert "복구할글" in b.save().text(0)


# ---------- Edit ----------
@act("undo", "redo", "delete")
def undo(b):
    from .engine import Text
    b.open()
    b.view.add([Text(0, 90, 720, "지울 글")])
    b.do("delete")
    assert not b.w.doc.items
    b.do("undo")
    assert len(b.w.doc.items) == 1
    b.do("undo")
    b.do("redo")
    assert "지울글" in b.edited(0).text(0)


@act("copy", "paste")
def clip(b):
    from .engine import Text
    b.open()
    board = b.qapp.clipboard()
    b.view.add([Text(0, 90, 720, "옮길 글")])
    b.do("copy")
    b.view.go(3)
    b.do("paste")
    assert [m.page for m in b.w.doc.items] == [0, 3]
    b.do("undo")
    b.do("undo")
    x0, y0, x1, y1 = place("제출 기한")
    b.drag(1, (x0 + 1, (y0 + y1) / 2), (x1 - 1, (y0 + y1) / 2))
    b.do("copy")
    got = board.text()
    assert len(got) > 5 and flat(got) in Paper(b.data).text(1), got
    board.setText("밖에서 복사한 글")
    b.view.go(0)
    b.do("paste")
    assert "밖에서복사한글" in b.save().text(0)
    board.clear()


def place(name):
    from . import tourdoc
    return tourdoc.PLACES[name][1]


@act("body")
def body(b):
    b.open()
    x0, y0, x1, y1 = place("음식물 문장")
    b.do("body")
    b.click(1, x0 + 40, (y0 + y1) / 2)
    old = b.view.editor and b.view.editor.toPlainText()
    b.write("고친 문장입니다.")
    out = b.edited(1)
    assert "고친문장입니다." in out.text(1) and flat(old) not in out.text(1)


@more("본문 글꼴과 크기 바꾸기")
def restyle(b):
    """The bar shown while editing must change the font, size and weight of the line, and only that line."""
    from . import textedit
    b.open()
    x0, y0, x1, y1 = place("음식물 문장")
    b.do("body")
    b.click(1, x0 + 40, (y0 + y1) / 2)
    ed = b.view.editor
    old, bar = ed.toPlainText(), ed.bar
    size = round(bar.was["size"] * .8, 1)
    bar.size_.setValue(size)
    bar.font_.setCurrentText("바탕")
    b.view.close_editor()
    out = b.edited(1)
    assert flat(old) in out.text(1)
    now = textedit.line_at(out.data, 1, x0 + 20, (y0 + y1) / 2)
    assert now.style["font"] == "바탕" and abs(now.style["size"] - size) < .11


@act("find")
def find(b):
    b.open()
    w, n = b.w, Paper(b.data).text().count("강의실")
    b.do("find")
    w.fq.setText("강의실")
    b.call(w.find_next)
    assert n and w.hits
    w.fr.setText("회의실")
    b.call(lambda: w._safe(w.replace_all), "모두 바꾸기")
    out = b.save()
    got = flat("".join(p.get_text(sort=True) for p in out.d))  # Characters missing from the original font are written separately, so read in visual order
    assert "강의실" not in got and got.count("회의실") >= n, (n, got.count("강의실"), got.count("회의실"))


# ---------- Insert ----------
@act("draw_sign")
def signature(b):
    """A signature drawn in the window goes into the page, half transparent if set so."""
    b.open()
    b.do("draw_sign", lambda d: (d.pad.strokes.append([(60, 120, 1), (140, 40, .8), (260, 170, 1), (420, 60, .7)]), d.yes.click()))
    b.click(0, 420, 720)
    m, = b.w.doc.items
    b.view.show_items([m])
    b.view.update_selected(alpha=.5)
    out = b.edited(0).d[0]
    assert m.stamp and len(out.get_images()) == len(Paper(b.data).d[0].get_images()) + 1
    assert min(out.get_pixmap(clip=(m.x, m.y, m.x + m.w, m.y + m.h), colorspace="gray").samples) > 100, "불투명도가 적용되지 않았습니다."


@act("brush")
def brush(b):
    """Copies the look of added text to a line of the page."""
    from . import textedit
    from .engine import Text
    b.open()
    x0, y0, x1, y1 = place("음식물 문장")
    b.view.add([Text(1, 90, 720, "서식이 있는 글", "바탕", 9)])
    b.do("brush")
    assert b.view.brush["font"] == "바탕"
    b.click(1, x0 + 40, (y0 + y1) / 2)
    b.wait(20)
    now = textedit.line_at(b.edited(1).data, 1, x0 + 20, (y0 + y1) / 2)
    assert now.style["font"] == "바탕" and abs(now.style["size"] - 9) < .11


@act("put_image", "make_stamp")
def image(b):
    b.stamp()
    b.open()
    b.do("put_image")
    b.click(0, 300, 720)
    assert len(b.w.doc.items) == 1
    b.do("make_stamp", lambda d: (d.name.setText("홍길동"), d.yes.click()))
    b.click(0, 420, 720)
    assert len(b.edited(0).d[0].get_images()) == len(Paper(b.data).d[0].get_images()) + 2


@act("print_pic")
def printed_picture(b):
    """A picture already in the document moves, comes back and disappears, and nothing else changes."""
    from . import pagepics, tourdoc
    n, (x0, y0, x1, y1) = tourdoc.PLACES["사진"]
    b.open()
    b.view.go(n)
    b.do("print_pic")
    b.until(lambda: b.view.pic, "선택 표시")
    was, one = b.view.pic.s.box, b.folder() / "사진.jpg"
    b.call(lambda: b.w.pic_bar.win._safe(lambda: b.main.pagepic.picsave.save(b.w, b.view.pic.all())), files=[one])
    with Paper(b.data).d as d:
        assert one.read_bytes() == d.extract_image(d[n].get_images()[0][0])["image"], "원본 이미지와 다르게 저장했습니다."
    b.drag(n, ((x0 + x1) / 2, (y0 + y1) / 2), ((x0 + x1) / 2 + 30, (y0 + y1) / 2 + 200))
    b.until(lambda: b.w.doc.undo, "문서")
    assert abs(b.view.pic.s.box[1] - was[1] - 200) < 2, b.view.pic.s.box
    out = b.edited(n)
    assert out.text(n) == Paper(b.data).text(n)
    b.do("delete")
    out = b.edited(n)
    assert out.text(n) == Paper(b.data).text(n) and not pagepics.spots(out.d, n)


@act("put_pen", "put_marker", "put_shape", "sign_V", "sign_O", "sign_X", "put_under", "put_strike")
def ink(b):
    x0, y0, x1, y1 = place("제출 기한")
    for k in ("put_pen", "put_marker", "put_shape", "sign_V", "sign_O", "sign_X", "put_under", "put_strike"):
        line = k in ("put_under", "put_strike")
        b.open()
        b.do(k)
        if line:
            b.drag(1, (x0 + 1, (y0 + y1) / 2), (x1 - 1, (y0 + y1) / 2))
        elif k.startswith("sign"):
            b.click(1, 300, 700)
        else:
            b.drag(1, (200, 680), (300, 730))
        assert b.w.doc.items, f"{k}: 아무것도 들어가지 않았습니다."
        assert b.edited(1).text(1) == Paper(b.data).text(1)


@act("put_note")
def note(b):
    from PySide6.QtWidgets import QLineEdit, QPlainTextEdit
    b.open()
    b.do("put_note")
    b.click(1, 300, 700)
    b.w.panel_scroll.widget().findChild(QPlainTextEdit).setPlainText("메모 내용")
    b.w.panel_scroll.widget().findChild(QLineEdit).setText("홍길동")
    assert any("메모 내용" in a.info["content"] and a.info["title"] == "홍길동" for a in b.save().d[1].annots())


@act("put_mask", "put_erase", "put_mosaic")
def hide(b):
    """Covered characters must be nowhere in the saved file, and the other characters must remain."""
    x0, y0, x1, y1 = place("전화번호")
    for k in ("put_mask", "put_erase", "put_mosaic"):
        b.open()
        was, tel = Paper(b.data).text(1), Paper(b.data).d[1].get_textbox((x0, y0, x1, y1)).strip()
        assert any(c.isdigit() for c in tel), tel
        b.do(k)
        b.drag(1, (x0 - 3, y0), (x1 + 6, y1))
        out = b.edited(1, "저장")
        out.none(tel)
        assert out.text(1)[:20] == was[:20] and len(out.text(1)) >= len(was) - len(tel) - 3


# ---------- Page ----------
def orders(b, out, want):
    """Whether the pages of the saved document match pages number want of the original. None is a newly inserted page."""
    old = Paper(b.data)
    assert len(out) == len(want), (len(out), want)
    for n, k in enumerate(want):
        assert k is None or out.text(n) == old.text(k), f"{n + 1}페이지의 내용이 다릅니다."


@act("rot_r", "rot_l", "copy_page", "del_page", "blank_page")
def pages(b):
    w = b.w
    b.open()
    b.view.go(1)
    w._select([1])
    b.do("rot_r")
    out = b.save()
    assert out.d[1].rotation == 90 and out.d[0].rotation == out.d[2].rotation == 0
    orders(b, out, range(5))
    w._select([1])
    b.do("rot_l")
    assert b.save().d[1].rotation == 0
    w._select([1, 2])
    b.do("copy_page")
    orders(b, b.save(), [0, 1, 2, 1, 2, 3, 4])
    w._select([3, 4])
    b.do("del_page", "삭제")
    orders(b, b.save(), range(5))
    w._select([0])
    b.do("blank_page")
    out = b.save()
    orders(b, out, [0, None, 1, 2, 3, 4])
    assert not out.text(1)


@act("crop", "halve")
def cuts(b):
    from PySide6.QtWidgets import QComboBox
    from .engine import Text
    b.open()
    b.view.add([Text(0, 90, 40, "잘릴 글")])
    b.do("crop")
    b.view.set_edges([60, 130, 0, 0])
    b.press("자르기")
    out = b.save()
    r = out.d[0].rect
    assert abs(r.width - 535) < 2 and abs(r.height - 712) < 2 and out.d[1].rect.width > 590, r
    out.none("잘릴 글")
    b.open()

    def half(d):
        a, _ = d.findChildren(QComboBox)[:2]
        a.setCurrentIndex(a.count() - 1)
        d.yes.click()
    b.do("halve", half)
    out = b.save()
    assert len(out) == 10 and abs(out.d[0].rect.width - 297.5) < 2


@act("insert", "front", "swap_page")
def inserts(b):
    from . import tourdoc
    other = b.sample(tourdoc.MORE)
    b.open()
    b.w._select([0])
    b.do("insert", files=[[other]])
    out = b.save()
    orders(b, out, [0, None, None, 1, 2, 3, 4])
    assert out.text(1) == Paper(other).text(0)
    b.open()
    b.do("front", files=[b.sample(tourdoc.COVER)])
    out = b.save()
    orders(b, out, [None, 0, 1, 2, 3, 4])
    assert out.text(0) == Paper(b.sample(tourdoc.COVER)).text(0)
    b.open()
    b.w._select([2])
    b.do("swap_page", lambda d: (d.edits[0].setText("3"), d.edits[1].setText("2"), d.yes.click()), files=[other])
    out = b.save()
    orders(b, out, [0, 1, None, 3, 4])
    assert out.text(2) == Paper(other).text(1)


@act("extract")
def extract(b):
    b.open()
    b.w._select([1, 3])
    out = b.folder() / "추출.pdf"
    b.do("extract", files=[out])
    orders(b, Paper(out), [1, 3])


@act("desk")
def desk(b):
    from . import tourdoc
    b.open()
    out = b.folder()

    def split(d):
        d.add_files([b.sample(tourdoc.MORE)])
        assert len(d.leaves) == 7
        for k in ("back", "first", "mix", "mixback", "first"):
            d.sort(k)
        for k, n in (("all", 7), ("odd", 4), ("even", 3), ("other", 4), ("range", 3)):
            d.pick(k)
            assert len(d.picked()) == n, k
        d._select([0])
        d.pick("file")
        assert len(d.picked()) == 5
        d._select([1])
        d.blank()
        d.pick("blank")
        assert d.picked() == [2]
        d.auto("blank")
        assert [len(g) for g in d.groups()] == [2, 5]
        d.undo()
        d.undo()
        d.auto("n")
        assert [len(g) for g in d.groups()] == [3, 3, 1]
        d.auto("size")  # The actual splitting is checked below in 'Split by file size'
        d.auto("range")
        assert [len(g) for g in d.groups()] == [2, 1]
        d.undo()
        d._select([0])
        d.turn(90)
        d._select([6])
        d.remove()
        d.undo()
        for k, n in (("file", 2), ("none", 1), ("each", 7)):
            d.auto(k)
            assert len(d.groups()) == n, k
        d._save()

    def where(d):
        d.folder.setText(str(out))
        d.yes.click()
    def answer(v):
        return lambda x: ((x.setIntValue if isinstance(v, int) else x.setTextValue)(v), x.accept())
    b.do("desk", split, answer("1-3"), answer(3), "취소", answer("1-2, 4"), where)
    fs = sorted(out.glob("*.pdf"))
    old, new = Paper(b.data), Paper(b.sample(tourdoc.MORE))
    assert [Paper(f).text() for f in fs if len(Paper(f)) == 1] == [*map(old.text, range(5)), *map(new.text, range(2))]
    assert sum(Paper(f).d[0].rotation == 90 for f in fs) == 1

    def look(d):
        d.add_files([b.sample(tourdoc.MORE)])
        d._open()
    b.do("desk", look)
    b.src, b.data = b.put(b.w.doc.data), b.w.doc.data
    assert len(b.view.pages) == 7
    b.drop()


@act("del_blank")
def blanks_out(b):
    """Pages with content stay and only blank pages are deleted."""
    from . import tourdoc
    from .engine import opened
    with opened(tourdoc.data(tourdoc.MAIN)) as d:
        for at in (5, 2, 0):
            d.new_page(at)
        b.open(d.tobytes())

    def go(d):
        assert d.picked() == [0, 3, 7], d.picked()
        d.yes.click()
    b.do("del_blank", go)
    orders(b, b.save(), [1, 2, 4, 5, 6])
    b.do("undo")
    orders(b, b.save(), range(8))


@act("fit_size")
def sizes(b):
    """Even after fitting a document of mixed sizes to A4, the text must be unchanged and all inside the page."""
    from .engine import fitz
    with fitz.open() as d:
        for n, (w, h) in enumerate(((595, 842), (1191, 842), (612, 792), (300, 400))):
            p = d.new_page(width=w, height=h)
            p.insert_text((20, 40), f"TOP{n}", fontsize=14)
            p.insert_text((w - 80, h - 20), f"END{n}", fontsize=14)
        b.open(d.tobytes())

    def go(d):
        d.size.setCurrentIndex(next(i for i in range(1, d.size.count()) if d.size.itemText(i).startswith("A4 ")))
        d.way.setCurrentIndex(1)
        d.yes.click()
    b.do("fit_size", go)
    out = b.save()
    orders(b, out, range(4))
    for n, p in enumerate(out.d):
        assert abs(p.rect.width - 595.3) < 1 and abs(p.rect.height - 841.9) < 1, p.rect
        assert all(p.rect.contains(r) for s in (f"TOP{n}", f"END{n}") for r in p.search_for(s)) and len(p.search_for(f"END{n}")) == 1


@more("파일 크기 기준으로 분할")
def by_size(b):
    """No split file may exceed the set size, and joined together they must match the original page order."""
    import numpy as np
    from PIL import Image
    from .engine import fitz
    from .ui.sizepick import SizePick
    rng = np.random.default_rng(3)
    with fitz.open() as d:
        for n in range(6):
            f = io.BytesIO()
            Image.fromarray(rng.integers(0, 255, (400, 500, 3), "uint8")).save(f, "JPEG", quality=90)
            p = d.new_page()
            p.insert_image((50, 100, 550, 500), stream=f.getvalue())
            p.insert_text((72, 72), f"PAGE{n}")
        b.open(d.tobytes())
    out, most = b.folder(), .5

    def limit(d):
        d.findChild(SizePick).set(most)
        d.yes.click()

    def split(d):
        d.auto("size")
        assert 1 < len(d.groups()) < 6, len(d.groups())
        d._save()
    b.call(lambda: b.w.acts["desk"].trigger(), split, limit, lambda d: (d.folder.setText(str(out)), d.yes.click()))
    fs = sorted(out.glob("*.pdf"))
    assert len(fs) > 1 and all(f.stat().st_size <= most * 1024 * 1024 for f in fs), [f.stat().st_size for f in fs]
    assert "".join(Paper(f).text() for f in fs) == "".join(f"PAGE{n}" for n in range(6))


@act("merge")
def merge(b):
    from . import tourdoc
    if b.w.doc:
        b.drop()
        b.do("close")

    def go(d):
        d.add([b.sample(n) for n in (tourdoc.MAIN, tourdoc.MORE, tourdoc.PHOTO)])
        next(it for it in d._rows() if it.text(0) == tourdoc.MAIN).setText(2, "2-3")
        d.yes.click()
    b.do("merge", go)
    out = b.folder() / "합본.pdf"
    b.do("save_as", files=[out])
    got, main_, side = Paper(out), Paper(b.sample(tourdoc.MAIN)), Paper(b.sample(tourdoc.MORE))
    assert len(got) == 5 and {got.text(n) for n in range(5)} == {main_.text(1), main_.text(2), side.text(0), side.text(1), ""}
    assert len(got.d.get_toc()) == 3


@act("number", "header", "watermark")
def marks(b):
    b.open()
    b.do("number", lambda d: d.yes.click())
    out = b.save()
    assert all(str(n + 1) in out.text(n) for n in range(5)) and out.text(4) == "5"
    b.open()
    b.do("header", lambda d: (d.edits["머리글", "왼쪽"].setText("점검 머리글"), d.yes.click()))
    out = b.save()
    assert all("점검머리글" in out.text(n) for n in range(5))
    b.open()

    def mark(d):
        from .ui.tools import MarkForm
        f = d.findChild(MarkForm)
        f.text.setText("대외비")
        f.pages.setText("2")
        d.yes.click()
    b.do("watermark", mark)
    b.edited(1)


def scan(deg=0):
    """A document that has its characters only as images."""
    from . import tourdoc
    from .engine import fitz, opened
    with opened(tourdoc.data(tourdoc.MAIN)) as d, fitz.open() as o:
        o.new_page(width=595, height=842)
        pm = d[1].get_pixmap(dpi=200)
        from PIL import Image
        im = Image.frombytes("RGB", (pm.width, pm.height), pm.samples).rotate(deg, fillcolor="white")
        f = io.BytesIO()
        im.save(f, "PNG")
        o[0].insert_image(o[0].rect, stream=f.getvalue())
        return o.tobytes()


def gray(p, dpi=40):
    """Brightness table of a page."""
    import numpy as np
    from .engine import fitz
    pm = p.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY, alpha=False)
    return np.frombuffer(pm.samples, "uint8").reshape(pm.height, pm.stride)[:, :pm.width].astype(float)


def alike(a, b):
    """How similar two pages look. 1 means identical. Compared blurred to tolerate slight skew or smearing."""
    import numpy as np
    from PIL import Image
    x, y = (np.asarray(Image.fromarray(gray(p)).resize((30, 42), Image.BOX)).ravel() for p in (a, b))
    return float(np.corrcoef(x, y)[0, 1])


def shown(d):
    """Waits until the original and the result appear in the side-by-side window."""
    end = time.time() + 40
    while d.panes[1].im is None:
        assert time.time() < end and not d.panes[1].note, d.panes[1].note or "미리 보기가 나오지 않습니다."
        Bench.wait(None, 20)
    assert d.panes[0].im != d.panes[1].im, "미리 보기에서 원본과 결과가 같습니다."


# ---------- Tools ----------
@act("clean")
def clean(b):
    """A yellowed background must turn white while the characters remain, and non-scanned pages must be unchanged."""
    import numpy as np
    from PIL import Image
    from . import tourdoc
    from .engine import fitz, opened
    with opened(tourdoc.data(tourdoc.MAIN)) as d, fitz.open() as o:
        o.insert_pdf(d, from_page=0, to_page=0)
        pm = d[1].get_pixmap(dpi=200)
        a = np.frombuffer(pm.samples, "uint8").reshape(pm.height, pm.width, 3) * np.linspace(.78, .97, pm.width)[None, :, None] * np.array([1, .96, .84])
        f = io.BytesIO()
        Image.fromarray(a.astype("uint8")).save(f, "JPEG", quality=92)
        o.new_page(width=595, height=842).insert_image((0, 0, 595, 842), stream=f.getvalue())
        b.open(o.tobytes())
    b.view.go(1)
    b.do("clean", lambda d: (shown(d), d.reject()))
    assert not b.w.doc.undo, "취소했는데 문서가 바뀌었습니다."
    b.do("clean", lambda d: (shown(d), d.yes.click()))
    out, old = b.edited(1), Paper(b.data)
    was, now = gray(old.d[1]), gray(out.d[1])
    assert np.median(was) < 235 and np.median(now) > 250, (np.median(was), np.median(now))
    assert now.min() < 150 and alike(out.d[1], Paper(tourdoc.data(tourdoc.MAIN)).d[1]) > .9
    b.do("undo")
    assert b.save().shot(1) == old.shot(1)


def as_scan(out, old, pages):
    """File out saved as if scanned. Each page has just one image and no characters remain, and reading the text from the images must match pages of old."""
    from . import ocr
    assert len(out) == len(pages) and not out.text(), "텍스트가 남아 있습니다."
    pairs, read = lambda s: {s[i:i + 2] for i in range(len(s) - 1)}, Paper(ocr.add_text(out.data)[0])
    for k, n in enumerate(pages):
        p, q = out.d[k], old.d[n]
        assert len(p.get_images()) == 1 and abs(p.rect.width - q.rect.width) < 2 and abs(p.rect.height - q.rect.height) < 2 and out.shot(k) != old.shot(n)
        want = pairs(old.text(n))
        same = len(want & pairs(read.text(k))) / len(want)
        assert same > .5, f"{n + 1}페이지에서 읽은 글이 원본과 {same:.0%}만 같습니다."


@act("scanned")
def scanned(b):
    """Covered content must not be in the image either."""
    from .engine import Mask, Text
    b.open()
    x0, y0, x1, y1 = place("전화번호")
    b.view.add([Mask(1, x0 - 3, y0, x1 - x0 + 9, y1 - y0, "#000000"), Text(0, 90, 720, "넣은 글")])
    data = b.w.doc.baked()
    out = b.folder() / "스캔.pdf"
    b.do("scanned", lambda d: (shown(d), d.pages.setText("1-2, 4"), d.yes.click()), "저장", files=[out])
    as_scan(Paper(out), Paper(data), [0, 1, 3])
    spot = Paper(out).d[1].get_pixmap(dpi=72, clip=(x0 + 8, y0 + 5, x1 - 8, y1 - 5))
    assert max(spot.samples) < 140, "가린 곳이 검게 나오지 않습니다."
    assert b.w.doc.items and Path(b.src).read_bytes() == b.data


@act("snip")
def snip(b):
    from PIL import Image
    from PySide6.QtWidgets import QAbstractButton
    from .engine import Mask, fitz, opened
    b.open()
    board, out = b.qapp.clipboard(), b.folder() / "영역.png"

    def press(name, n, r, *hands, files=()):
        b.do("snip")
        b.drag(n, r[:2], r[2:])
        bar = b.w.snip_bar
        assert bar and not bar.isHidden(), "도구가 뜨지 않았습니다."
        b.call(next(x for x in bar.findChildren(QAbstractButton) if flat(x.text() or x.accessibleName()) == flat(tr(name))).click, *hands, files=files)
        assert b.view.mode == "select"
    x0, y0, x1, y1 = place("제출 기한")
    r = x0 - 4, y0 - 2, x1 + 4, y1 + 2
    press("텍스트로 복사", 1, r)
    with opened(b.data) as d:
        want = flat(d[1].get_textbox(r))
    assert len(want) > 5 and flat(board.text()) == want, (board.text(), want)
    press("이미지로 복사", 1, r)
    im = board.image()
    assert abs(im.width() / im.height() / ((r[2] - r[0]) / (r[3] - r[1])) - 1) < .08 and im.width() > 300
    press("이미지로 저장", 1, r, files=[out])
    with Image.open(out) as im, opened(b.data) as d:
        pm = d[1].get_pixmap(matrix=fitz.Matrix(im.width / (r[2] - r[0]), im.width / (r[2] - r[0])), clip=r, alpha=False)
        a, c = (sum(x.convert("L").resize((20, 4)).tobytes()) for x in (im, Image.frombytes("RGB", (pm.width, pm.height), pm.samples)))
        assert abs(a - c) < 80 * 12, (a, c)
    x0, y0, x1, y1 = place("전화번호")  # Covered text does not go out
    b.view.add([Mask(1, x0 - 3, y0, x1 - x0 + 9, y1 - y0, "#000000")])
    board.clear()
    press("텍스트로 복사", 1, (x0 - 80, y0 - 2, x1 + 10, y1 + 2))
    assert "전화번호" in flat(board.text()) and not any(c.isdigit() for c in board.text()), board.text()
    board.clear()


@more("표 편집")
def printed_table(b):
    """A row goes into a printed table, what is typed lands in it, and one undo takes the row back."""
    from . import forms, gridedit, samples
    from .engine import opened
    from .ui import gridwork
    f = next(x for x in forms.FORMS if x["id"] == "seal")
    b.open(forms.make(f, samples.values(f)))
    old = b.w.doc.data
    b.call(lambda: b.w._safe(lambda: gridwork.apply(b.w, 0, (300, 330), "row_below")))
    ed = b.view.editor
    assert ed, "새 셀에 입력창이 열리지 않았습니다."
    ed.setPlainText("새 항목")
    ed.finish()
    data = b.w.doc.data
    with opened(old) as x, opened(data) as y:
        assert sorted(x[0].get_text().split()) == sorted(y[0].get_text().split()), "표를 편집한 뒤 텍스트가 바뀌었습니다."
    assert sum(t.rows for t in gridedit.look(data, 0)) == sum(t.rows for t in gridedit.look(old, 0)) + 1
    out = b.save()
    assert "새항목" in out.text(0)
    b.do("undo")
    b.do("undo")
    assert b.w.doc.data == old


@more("문서 탭")
def tabs(b):
    """Switching tabs, each document keeps its redactions, added text and current page, and only the closed tab disappears."""
    from . import tourdoc
    from .engine import Mask, Text
    b.open()
    w = b.w
    first, n = w.doc, len(w.docs)
    w.view.add([Mask(0, 60, 80, 120, 30)])
    w.open_path(b.sample(tourdoc.MORE))
    second = w.doc
    w.view.add([Text(0, 90, 300, "탭")])
    assert len(w.docs) == n + 1 and second is not first and [type(m) for m in first.items] == [Mask]
    w.strip.picked.emit(first)
    assert w.doc is first and [type(m) for m in w.doc.items] == [Mask] and len(second.items) == 1
    w.strip.picked.emit(None)
    assert w.doc is None and len(w.docs) == n + 1
    w.open_path(b.sample(tourdoc.MORE))
    assert w.doc is second and len(w.docs) == n + 1
    b.drop(second)
    w.close_tab(second)
    assert w.docs and second not in w.docs and w.doc is first


@more("켜져 있는 창에 파일 넘기기")
def handed(b):
    """A file opened from Explorer must arrive as a tab in the running window."""
    import threading
    from . import tourdoc
    from .door import Door, hand_over
    from .ui import main
    b.open()
    w, got, old = b.w, [], main.door
    main.door = d = Door()
    try:
        assert d.open(), "다른 요랑이 PDF가 켜져 있어 확인하지 못했습니다."
        bell = main.Bell(w)
        bell.rang.connect(w.take)
        d.ring = bell.rang.emit
        t = threading.Thread(target=lambda: got.append(hand_over(b.sample(tourdoc.MORE))))
        t.start()
        b.until(lambda: not t.is_alive())
        assert got == [True]
        b.until(lambda: w.doc and w.doc.file and w.doc.file.endswith(tourdoc.MORE))
    finally:
        main.door = old


@more("도장 바꾸기")
def restamps(b):
    """Replacing just one, and replacing all that were stamped together. The previous stamp must not remain in the saved file."""
    from PySide6.QtWidgets import QMenu
    from . import library, tourdoc
    from .engine import Picture, read_image
    from .ui import restamp
    b.stamp()
    b.open()
    b.do("seam", lambda d: d.yes.click())
    before = b.save()
    library.remember_image(b.w.store, read_image(tourdoc.data(tourdoc.SIGN), True)[0], "새 도장", 18, True)
    pics = [m for m in b.w.doc.items if type(m) is Picture]
    assert len(pics) > 4 and all(m.png for m in pics)
    old = [m.png for m in pics]

    def change(k, m):
        top = QMenu(b.w)
        restamp.menus(b.w, top, [m])
        menu = [a.menu() for a in top.actions() if a.menu()][k]  # Another stamp in its place, or in every place it was used
        menu.aboutToShow.emit()
        b.call(next(a for a in menu.actions() if a.text() == tr("새 도장")).trigger)
        top.deleteLater()
    change(0, pics[0])
    now = [m.png for m in b.w.doc.items if type(m) is Picture]
    assert sum(x != y for x, y in zip(old, now)) == 1, "하나만 바뀌어야 합니다."
    b.do("undo")
    change(1, next(m for m in b.w.doc.items if type(m) is Picture))
    now = [m for m in b.w.doc.items if type(m) is Picture]
    assert len(now) == len(old) and not {m.png for m in now} & {*old} and all(m.stamp for m in now)
    out = b.save()
    pixels = lambda p: {p.d.extract_image(i[0])["image"] for q in p.d for i in q.get_images()}
    first = pixels(Paper(b.data))
    assert not (pixels(before) - first) & pixels(out), "이전 도장이 파일에 남아 있습니다."
    assert all(out.shot(n) != before.shot(n) and out.text(n) == before.text(n) for n in range(5))


@more("최근에 쓴 색")
def lately(b):
    """A color picked directly in Cover must also appear in the pen, and what is drawn in that color must be in the saved file."""
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QAbstractButton
    from .ui.main import Color
    b.open()
    b.do("put_mask")
    c = next(c for c in b.w.panel_scroll.widget().findChildren(Color) if not c.isHidden())
    b.call(c._more, lambda d: (d.setCurrentColor(QColor("#12ab34")), d.accept()))
    assert b.view.mask_color == "#12ab34"
    b.do("put_pen")
    c = next(c for c in b.w.panel_scroll.widget().findChildren(Color) if not c.isHidden())
    b.until(lambda: any(x == "#12ab34" for x, _ in c.rs), "최근 색상")
    b.call(next(x for x in c.findChildren(QAbstractButton) if x.accessibleName() == tr("최근 색상 #12ab34")).click)
    b.view.pen["width"] = 6
    b.drag(1, (200, 680), (300, 730))
    pm = b.edited(1).d[1].get_pixmap(dpi=100)
    assert any(abs(p[0] - 0x12) + abs(p[1] - 0xAB) + abs(p[2] - 0x34) < 12 for p in zip(pm.samples[::3], pm.samples[1::3], pm.samples[2::3])), "선택한 색이 파일에 없습니다."


@act("straight", "ocr")
def scans(b):
    from . import tourdoc
    b.open(scan(3))
    b.do("straight")
    out = b.save()
    assert out.shot(0) != Paper(b.data).shot(0), "기울기를 보정하지 않았습니다."
    b.open(scan())
    b.do("ocr")
    out = b.save()
    want = Paper(tourdoc.data(tourdoc.MAIN)).text(1)
    got = out.text(0)
    assert sum(got[i:i + 3] in want for i in range(0, len(got) - 3, 3)) > 20, got[:200]
    import io
    import re
    import zipfile
    from . import hwpx, scantext, slides, wordx
    data = scan()
    pages = scantext.pages(data)
    assert pages, "스캔한 페이지를 찾지 못했습니다."
    for make, tag in ((hwpx.to_hwpx, "hp:t"), (wordx.to_word, "w:t"), (slides.to_slides, "a:t")):
        file = io.BytesIO()
        make(data, file, scans=pages)
        with zipfile.ZipFile(file) as z:
            got = flat("".join(re.findall(f"<{tag}(?: [^>]*)?>(.*?)</{tag}>", "".join(z.read(n).decode("utf-8") for n in z.namelist() if n.endswith(".xml")))))
        assert sum(got[i:i + 3] in want for i in range(0, len(got) - 3, 3)) > 20, f"{tag} {got[:200]}"


@act("text", "word", "ppt", "txt", "tables")
def exports(b):
    import docx
    import openpyxl
    b.open()
    d, main_ = b.folder(), Paper(b.data).text(0)

    def read(w):
        w.copy()
        w.save("txt")
        w.accept()
    b.do("text", read, files=[d / "추출.txt"])
    assert flat((d / "추출.txt").read_text("utf-8-sig")).startswith(main_[:20])
    b.qapp.clipboard().clear()
    b.do("txt", files=[d / "글.txt"])
    assert flat((d / "글.txt").read_text("utf-8-sig")).startswith(main_[:20])
    b.do("word", "텍스트 인식 후 저장", files=[d / "글.docx"])
    b.do("ppt", "텍스트 인식 후 저장", files=[d / "발표.pptx"])
    import zipfile
    with zipfile.ZipFile(d / "발표.pptx") as z:
        assert z.testzip() is None and "<a:t>" in "".join(z.read(n).decode("utf-8") for n in z.namelist() if n.startswith("ppt/slides/slide"))
    x = docx.Document(str(d / "글.docx"))
    assert main_[:8] in flat("".join(t.text or "" for t in x.element.body.iter() if t.tag.endswith("}t")))  # The text is in text boxes
    b.do("tables", files=[d / "표.xlsx"])
    x = openpyxl.load_workbook(d / "표.xlsx")
    got = {flat(str(c)) for s in x for r in s.iter_rows(values_only=True) for c in r if c is not None}
    assert "성명" in got and len(got) > 10, got
    x.close()


@act("fill", "fillable", "flatten", "mine")
def fills(b):
    from PySide6.QtWidgets import QInputDialog
    from . import forms, lang
    from .ui.widgets import Fields
    b.open()
    b.do("fill")
    f = b.w.panel_scroll.widget().findChild(Fields)
    key = next(k for k in f.values() if "성명" in k)
    f.put(key, "임꺽정")
    b.press("문서에 적용")
    assert "임꺽정" in b.edited(0).text(0)

    b.open()
    out = b.folder() / "입력용.pdf"
    b.do("fillable", files=[out])
    got = Paper(out)
    n = sum(len(list(p.widgets())) for p in got.d)
    assert n > 3 and got.shot(4) == Paper(b.data).shot(4), n

    b.open(out.read_bytes())
    b.do("flatten")
    assert not any(list(p.widgets()) for p in b.save().d)

    if not lang.korean():  # Forms exist only in Korean
        return
    b.open()
    b.do("mine", lambda d: (d.setTextValue("점검 양식"), d.accept()) if isinstance(d, QInputDialog) else None)
    f = next(f for f in forms.mine() if f["name"] == "점검 양식")
    v = forms.start_values(f, b.w.vault)
    key = next(x.key for x in f["fields"] if "성명" in x.key)
    assert "임꺽정" in Paper(forms.make(f, {**v, key: "임꺽정"})).text(0)
    forms.delete_mine(f)
    assert not forms.has_mine("점검 양식")


@act("private")
def private(b):
    from . import lang
    b.open()
    tel = Paper(b.data).d[1].get_textbox(place("전화번호")).strip()
    b.do("private")
    if not korean():  # Korean phone numbers aren't looked for
        return
    assert b.w.found
    if lang.korean():  # Korean phone numbers aren't looked for in other languages
        b.press("선택 항목 가리기")
        b.save("저장").none(tel)


@act("hidden")
def hidden(b):
    from .engine import opened
    from . import tourdoc
    with opened(tourdoc.data(tourdoc.MAIN)) as d:
        d.set_metadata({"author": "SECRETAUTHOR"})
        d.embfile_add("a.txt", b"SECRETFILE")
        d[0].insert_text((100, 760), "SECRETTEXT", render_mode=3)
        data = d.tobytes()
    b.open(data)

    def go(d):
        from PySide6.QtWidgets import QCheckBox
        d.findChild(QCheckBox).setChecked(True)
        d.yes.click()
    b.do("hidden", go)
    out = b.save()
    for s in ("SECRETAUTHOR", "SECRETFILE", "SECRETTEXT"):
        out.none(s)
    assert not out.d.embfile_count() and out.shot(0) == Paper(data).shot(0)


@act("seam")
def seam(b):
    b.stamp()
    b.open()
    b.do("seam", lambda d: d.yes.click())
    out, old = b.save(), Paper(b.data)
    assert all(len(out.d[n].get_images()) > len(old.d[n].get_images()) for n in range(5))


@act("measure")
def measure(b):
    from PySide6.QtWidgets import QCheckBox
    b.open()
    b.do("measure")
    next(c for c in b.w.panel_scroll.widget().findChildren(QCheckBox) if c.text() == tr("측정 결과를 문서에 추가")).setChecked(True)
    b.click(1, 100, 700)
    b.click(1, 100 + 72 / 25.4 * 50, 700)
    said = "0.16ft" if lang.inches() else "50"
    assert said in b.edited(1).text(1)[-20:], (said, b.edited(1).text(1)[-40:])


@act("compare")
def compare(b):
    from . import tourdoc
    b.open()
    seen = []

    def look(d):
        seen.append(d.windowTitle())
        for k in range(3):
            d._show(k)
        d.swap()
        d.reject()
    b.do("compare", "제외하고 비교", look, files=[b.sample(tourdoc.CHANGED)])
    from . import ops
    assert seen and len(ops.compare(b.data, tourdoc.data(tourdoc.CHANGED))) > 1


@act("macro")
def macro(b):
    b.stamp()
    b.open()

    def here(d):
        d.number.setChecked(True)
        d.run(True)
    b.do("macro", here)
    assert b.save().text(4) == "5"
    d = b.folder()
    for n in "가나":
        (d / f"{n}.pdf").write_bytes(b.data)

    def many(m):
        m.name.setText("점검")
        m.number.setChecked(True)
        m.clean.setChecked(True)
        m.save()
        m.run(False)
        m.reject()
    b.do("macro", many, "확인", files=[[d / "가.pdf", d / "나.pdf"]])
    assert [Paper(d / f"{n}{tr('_수정')}.pdf").text(4) for n in "가나"] == ["5", "5"] and b.ran


@act("folder")
def folder(b):
    b.open()
    b.do("folder", files=[])
    s = b.w.search_open
    b.call(s.add, files=[Path(b.src).parent])
    s.q.setText("이용 수칙")
    b.call(s.search)
    assert s.list.count()
    b.call(lambda: s._open(s.list.item(0)))
    assert b.w.findbar.isVisible() and b.w.hits
    s.folders.selectAll()
    b.call(s.drop)


# ---------- Export ----------
@act("compress")
def compress(b):
    from PIL import Image
    import numpy as np
    from .engine import fitz
    pic = np.random.default_rng(1).integers(0, 255, (40, 30, 3), "uint8")
    f = io.BytesIO()
    Image.fromarray(pic).resize((3000, 4000), Image.BICUBIC).save(f, "JPEG", quality=97)
    with fitz.open() as d:
        for n in range(2):
            p = d.new_page()
            p.insert_image((0, 0, 595, 700), stream=f.getvalue() + bytes(n))
            p.insert_text((72, 760), f"page {n}")
        b.open(d.tobytes())

    def go(d):
        from PySide6.QtWidgets import QComboBox
        c = d.findChild(QComboBox)
        c.setCurrentIndex(c.count() - 1)
        d.yes.click()
    out = b.folder() / "작게.pdf"
    b.do("compress", go, files=[out])
    assert len(out.read_bytes()) < len(b.data) * .8 and Paper(out).text() == Paper(b.data).text()


@act("night")
def dark_paper(b):
    """Pages turn dark on screen only. Colors picked from the page and the saved file stay the same."""
    from .engine import Text
    b.open()
    v, pt = b.view, (300, 20)
    at = v.mapFromScene(v.pages[0].mapToScene(*pt))
    b.w.screen_mode("dark")
    b.do("night")
    b.wait(300)
    shade = lambda: v.viewport().grab().toImage().pixelColor(at).lightness()
    assert shade() < 80 and v.color_at(at)[0] == "#ffffff", (shade(), v.color_at(at)[0])
    v.add([Text(1, 90, 760, "넣은 글")])
    b.edited(1)
    b.do("night")
    b.wait(50)
    assert shade() > 240
    b.w.screen_mode("system")


@act("copy_file")
def copied_file(b):
    """What is put on the clipboard is the saved file, after saving when something changed."""
    from .engine import Text
    b.open()
    b.do("copy_file")
    at = lambda: [Path(u.toLocalFile()) for u in b.qapp.clipboard().mimeData().urls()]
    assert at() == [Path(b.src)], at()
    b.view.add([Text(0, 90, 720, "넣은 글")])
    b.do("copy_file", "저장 후 복사")
    assert at() == [Path(b.w.doc.out)] and "넣은글" in Paper(at()[0]).text(0), at()


@act("images", "photos")
def images(b):
    from PIL import Image
    from PySide6.QtWidgets import QCheckBox, QComboBox, QLineEdit
    b.open()
    for k, (kind, n) in enumerate(((None, 5), ("jpg", 2), ("png", 2), ("bmp", 2), ("tif", 1))):
        d = b.folder()

        def go(x):
            x.findChildren(QComboBox)[0].setCurrentIndex(k)
            next(e for e in x.findChildren(QLineEdit) if e.placeholderText()).setText("1-2" if k else "")
            x.yes.click()
        b.do("images", go, files=[d])
        fs = sorted(d.iterdir())
        assert len(fs) == n, (kind, fs)
        for f in fs:
            with Image.open(f) as im:
                assert im.width > 500 and (kind != "tif" or im.n_frames == 2)
    d = b.folder()
    b.do("images", lambda x: (next(c for c in x.findChildren(QCheckBox) if c.text() == tr("한 장으로 길게 이어서 저장")).setChecked(True), x.yes.click()), files=[d])
    with Image.open(*d.iterdir()) as im:
        assert im.width == 1080 and im.height > 5 * 1500, im.size
    d = b.folder()

    def pick(x):
        x.list.selectAll()
        n.append(len(x.picked()))
        x.save()
        x.accept()
    n = []
    b.do("photos", pick, files=[d])
    assert n[0] and len(list(d.iterdir())) == n[0]
    for f in d.iterdir():
        Image.open(f).close()


# ---------- View ----------
@act("show", "show_first")
def show(b):
    b.open()
    b.view.go(2)
    b.do("show")
    s = b.w.show_window
    assert s and s.isVisible() and s.page() == 2
    b.w._end_show()
    b.do("show_first")
    assert b.w.show_window.page() == 0
    b.w._end_show()
    assert not b.w.show_window


@act("laser", "hand", "drop")
def pointers(b):
    b.open()
    for k in ("laser", "hand"):
        b.do(k)
        assert b.view.mode == k
        b.drag(0, (200, 300), (260, 360))
        b.do(k)
        assert b.view.mode == "select"
    b.do("drop")
    b.click(0, 80, 145)  # Color painted in a table cell
    assert b.qapp.clipboard().text().startswith("#")
    b.qapp.clipboard().clear()
    assert not b.w.doc.items


@act("show_side", "show_panel", "blanks", "single", "two", "cover")
def toggles(b):
    b.open()
    w, v = b.w, b.view
    for k, now in (("show_side", lambda: not w.side.isHidden()), ("show_panel", lambda: not w.panel.isHidden()), ("blanks", lambda: v.show_blanks), ("single", lambda: v.single), ("two", lambda: v.two), ("cover", lambda: v.cover)):
        was = now()
        b.do(k)
        assert now() != was == (not w.acts[k].isChecked()), f"{w.acts[k].text()}: 바뀌지 않습니다."
        if k in ("single", "two"):  # Pages must still turn in the changed layout
            v.go(3)
            assert 3 in v.visible_pages()
        b.do(k)
        assert now() == was


@act("fit_w", "fit_p", "real", "zoom_in", "zoom_out")
def zoom(b):
    b.open()
    v = b.view
    b.do("real")
    assert v.zoom == 1
    b.do("zoom_in")
    assert v.zoom > 1.1
    b.do("zoom_out")
    assert abs(v.zoom - 1) < .01
    b.do("fit_w")
    wide = v.zoom
    b.do("fit_p")
    assert v.zoom < wide


@act("back", "ahead")
def trail(b):
    b.open()
    v = b.view
    x0, y0, x1, y1 = place("요금표 링크")
    b.click(1, (x0 + x1) / 2, (y0 + y1) / 2)
    assert v.current() == 2, "링크를 따라가지 않았습니다."
    b.do("back")
    assert v.current() == 1
    b.do("ahead")
    assert v.current() == 2


@act("tips_3", "tips_5", "tips_7", "tips_0")
def tips(b):
    b.open()
    n = b.w.note
    for k in (5, 7, 3):
        b.do(f"tips_{k}")
        b.w.tell("안내", brief=True)
        assert n.isVisible() and n.timer.interval() == k * 1000 and b.w.store.get("tips") == k
    b.do("tips_0")
    assert n.isHidden()
    b.w.tell("안내", brief=True)
    assert n.isHidden()
    b.w.tell("안내")
    assert n.isVisible()
    b.do("tips_3")


@act("mode_system", "mode_light", "mode_dark", "tone_own", *(f"tone_{k}" for k in ("blue", "sky", "mint", "green", "violet", "pink", "orange", "red", "gray")))
def colors(b):
    from PySide6.QtGui import QColor
    from .ui import theme
    b.open()
    w = b.w
    looks = {}
    for k in ("mode_dark", "mode_light"):
        b.do(k)
        looks[k] = w.grab().toImage().pixelColor(5, 300).lightness()
    assert looks["mode_dark"] < 100 < looks["mode_light"], looks
    for k in theme.TONES:
        b.do("tone_" + k)
        assert w.store.get("tone", "") == theme.TONES[k][1]
    b.do("tone_own", lambda d: (d.setCurrentColor(QColor("#123456")), d.accept()))
    assert w.store.get("tone") == "#123456"
    b.do("tone_" + next(iter(theme.TONES)))
    b.do("mode_system")
    assert w.store.get("mode") == "system"


# ---------- Settings ----------
@act("profile")
def profile(b):
    def fill(d):
        d.people._add()
        d.people.w["성명"].setText("새사람")
        d.people._edit("")
        d.accept() if not hasattr(d, "yes") else d.yes.click()
    b.do("profile", fill)
    assert "새사람" in [p.get("성명") for p in b.w.vault.get("people")]


@act("shortcut", "sendto")
def links(b):
    for k, where in (("shortcut", "Desktop"), ("sendto", "SendTo")):
        b.do(k)
        assert [f.suffix for f in (b.links / where).iterdir()] == [".lnk"]


@act("openwith", "default")
def openwith(b):
    from . import openwith as o
    a = b.w.acts["openwith"]
    a.setChecked(True)
    b.do("openwith")
    assert not a.isChecked() and not any(o.ID in k for k in b.reg.keys)
    b.do("openwith")
    assert a.isChecked() and (Path(sys.executable).is_relative_to(tempfile.gettempdir()) or any(o.ID in k for k in b.reg.keys))
    b.do("default")
    assert b.ran and b.ran[-1].startswith("ms-settings:")


@act("unit_in", "unit_mm")
def units(b):
    b.open()
    for k in ("mm", "in"):
        b.do("unit_" + k)
        assert b.w.store.get("unit") == k and lang.inches() == (k == "in") and b.w.acts["unit_" + k].isChecked()


@act("lang_ko", "lang_en", "lang_ja", "lang_zh")
def languages(b):
    from . import lang
    b.open()
    try:
        for k in lang.NAMES:
            b.do("lang_" + k, *["나중에"] * (k != lang.now))
            assert b.w.store.get("lang") == k and b.w.acts["lang_" + lang.now].isChecked() and b.w.doc
    finally:
        b.w.store.set("lang", "")


@act("update")
def update(b):
    from . import lang
    b.do("update", "취소")
    assert not b.ran or lang.SITE not in str(b.ran[-1])
    b.do("update", "페이지 열기")
    assert str(b.ran[-1]).startswith(lang.SITE)


@act("help", "about", "palette")
def helps(b):
    b.open()
    b.do("help", "닫기")
    b.do("about", "닫기")

    def run(d):
        d.edit.setText(tr("오른쪽으로 회전"))
        d._find(d.edit.text())
        d._run(0)
    b.pushed.append(("palette", time.time()))
    b.hands = [run]
    b.w.acts["palette"].trigger()
    b.until(lambda: b.broken or b.view.fdoc[0].rotation == 90, "기능 찾기로 회전한 페이지")
    b.calm()


@act("quit")
def quits(b):
    from . import recover
    from .engine import Text
    b.open()
    b.view.add([Text(0, 90, 720, "종료할 때 저장할 글")])
    b.w._keep()
    b.do("quit", "저장")
    assert not b.w.isVisible() and "종료할때저장할글" in Paper(b.w.doc.out).text(0)
    b.w.keeper.done()
    assert recover.leftovers() == [], "정상으로 종료했는데 복구할 작업이 남았습니다."
    b.w.deleteLater()
    b.w = None


# ---------- Not in the menus ----------
@more("회전, 자르기, 암호가 있는 문서")
def odd(b):
    """On pages rotated 90, 180 or 270 degrees and on cropped pages, added text must show and covered characters must not remain. A password-protected document must
    be saved with the same password."""
    from PySide6.QtWidgets import QInputDialog
    from .engine import Info, Mask, Text, fitz, opened, seal_up
    with fitz.open() as d:
        for n in range(5):
            p = d.new_page()
            p.insert_text((200, 300), "KEEPME")
            p.insert_text((200, 400), "HIDEME")
            if n == 4:
                p.set_cropbox((100, 100, 500, 700))
            p.set_rotation(90 * n % 360)
        data = seal_up(d.tobytes(), Info(True, "1234"))
    b.src, b.data = b.put(data), data
    b.call(lambda: b.w.open_path(b.src), lambda x: (x.setTextValue("1234"), x.accept()) if isinstance(x, QInputDialog) else None)
    with opened(b.w.doc.data) as d:
        spots = [p.search_for("HIDEME")[0] * p.rotation_matrix for p in d]
    b.view.add([x for n, r in enumerate(spots) for x in (Mask(n, r.x0 - 1, r.y0 - 1, r.width + 2, r.height + 2, "#000000"), Text(n, 30, 30, "ADDED"))])
    out = b.save("저장", pw="1234")
    out.none("HIDEME")
    assert all("KEEPME" in out.text(n) and "ADDED" in out.text(n) for n in range(5))


@more("Excel 명단으로 문서 만들기")
def roster(b):
    import openpyxl
    from . import forms, samples
    f = next(f for f in forms.FORMS if f["id"] == "confirm")
    d, v = b.folder(), samples.values(f)
    x = forms.roster_template(f, d / "명단.xlsx", v)
    book = openpyxl.load_workbook(x)
    s = book.active
    row = next(r for r in s.iter_rows() if any(c.value and "성명" in str(c.value) for c in r))
    for i, name in enumerate(("가나다", "라마바")):
        for c in row:
            if c.value:
                s.cell(row[0].row + 1 + i, c.column, name if "성명" in str(c.value) else "2026-12-27" if "일" in str(c.value)[-2:] else "서울시 중구 1")
    book.save(x)
    book.close()
    plan = forms.plan_many(f, v, forms.read_roster(x))
    made, skip = forms.make_many(f, plan, d)
    assert len(made) == 2, (skip, plan)
    assert all(any(n in Paper(p).text() for p in d.glob("*.pdf")) for n in ("가나다", "라마바"))


@more("다른 파일을 PDF로 열기")
def converts(b):
    from . import convert, tourdoc
    d = b.folder()
    (d / "a.txt").write_text("안녕하세요", "utf-8")
    assert "안녕하세요" in Paper(convert.to_pdf(d / "a.txt")).text()
    b.call(lambda: b.w.open_path(b.sample(tourdoc.PHOTO)))
    assert len(b.view.pages) == 1
    if os.environ.get("YORANG_HWP"):
        convert.to_pdf(os.environ["YORANG_HWP"])


@more("가린 텍스트의 글꼴 정보 제거")
def shrink(b):
    """Whether covered and cropped characters are removed from both page content and fonts. Covering itself works even if the font subsetting component is missing,
    so the font file size is checked too."""
    from . import engine, fonts
    F = engine.fitz
    with F.open() as d:
        p = d.new_page()
        for k, f in enumerate((F.Font("helv").buffer, Path(fonts.by_menu("맑은 고딕")[0]).read_bytes())):
            p.insert_font(fontname=f"F{k}", fontbuffer=f, set_simple=True)
            p.insert_text((72, 100 + 40 * k), "SECRET BODY", fontname=f"F{k}")
        size, data, spots = [len(d.extract_font(f[0])[3]) for f in p.get_fonts()], d.tobytes(), p.search_for("SECRET")
    for out, want in ((engine.render(data, [engine.Mask(0, r.x0, r.y0, r.width, r.height, "#000000") for r in spots]), "BODYBODY"), (engine.crop(data, {0: F.Rect(0, 115, 595, 842)}), "SECRETBODY")):
        with engine.opened(out) as d:
            left = [len(d.extract_font(f[0])[3]) for f in d[0].get_fonts()]
            assert flat(d[0].get_text()) == want and max(left) < min(size) / 2, (d[0].get_text(), size, left)


@more("켜기 전 준비")
def soon(b):
    """Graphics driver and font preparation done on another thread during startup."""
    from . import early
    early.start()
    for t in early._jobs:
        t.join(30)
    assert len(early._jobs) == 2 and early._kept, early._kept
    early.done()
    b.until(lambda: not early._kept, "준비한 것을 놓기")


@more("늦게 읽는 부품")
def late(b):
    """Whether the components not read at startup are missing from the executable."""
    from . import blanks, convert, forms, ocr, openwith, ops, samples, sheets, suggest, textedit
    for n in (*b.main.LATE, "subprocess"):
        getattr(b.main, n)
    for m in (blanks, convert, forms, ocr, openwith, ops, samples, sheets, suggest, textedit):
        assert vars(m)
    todo = b.main.read_ahead(b.w)
    b.until(lambda: not todo, "뒤에서 읽는 부품", 20000)


@more("튜토리얼 예제와 수업")
def lessons(b):
    from . import lang
    from .ui import lessons as x
    assert x.ALL and (not lang.korean() or not x.uncovered(b.w)), x.uncovered(b.w)


# ---------- Tool window ----------
def files_of(b, *data):
    d = b.folder()
    out = []
    for n, x in enumerate(data):
        out.append(str(d / f"{'가나다'[n]}.pdf"))
        Path(out[-1]).write_bytes(x)
    return out


def ran(b, key, files, *hands, set_=lambda w: None):
    """Picks task key in the tool window and runs it. Returns the saved files."""
    from .ui import mini
    was = {f: Path(f).read_bytes() for f in files}
    w = mini.Mini(files)
    w.show()
    try:
        w.kinds.setCurrentRow(list(w.ways).index(key))
        w._work()
        set_(w)
        b.call(w.go.click, *hands)
        assert w.saved and all(Path(p).stat().st_size for p in w.saved), "저장한 파일이 없습니다."
        assert all(Path(f).read_bytes() == x for f, x in was.items()), "원본이 바뀌었습니다."
        return list(w.saved)
    finally:
        w.close()
        w.deleteLater()


def two(b):
    from . import tourdoc
    return files_of(b, tourdoc.data(tourdoc.MAIN), tourdoc.data(tourdoc.MORE))


@tool("merge")
def m_merge(b):
    fs = two(b)
    (out,) = ran(b, "merge", fs)
    assert Paper(out).text() == Paper(fs[0]).text() + Paper(fs[1]).text()


@tool("split")
def m_split(b):
    fs = two(b)[:1]
    out = [Paper(p) for p in ran(b, "split", fs, set_=lambda w: w.per.setValue(2))]
    assert [len(p) for p in out] == [2, 2, 1] and "".join(p.text() for p in out) == Paper(fs[0]).text()


@tool("extract")
def m_extract(b):
    fs = two(b)[:1]
    (out,) = ran(b, "extract", fs, set_=lambda w: w.ext_pages.setText("2, 4"))
    old = Paper(fs[0])
    assert [Paper(out).text(n) for n in range(2)] == [old.text(1), old.text(3)]


@tool("turn")
def m_turn(b):
    fs = two(b)
    for f, p in zip(fs, ran(b, "turn", fs, set_=lambda w: w.turn_pages.setText("2"))):
        assert [x.rotation for x in Paper(p).d][:2] == [0, 90] and Paper(p).text() == Paper(f).text()


@tool("to_pdf")
def m_pdf(b):
    from . import tourdoc
    d = b.folder()
    fs = [shutil.copy(b.sample(n), d) for n in (tourdoc.PHOTO, tourdoc.STAMP)]
    (out,) = ran(b, "to_pdf", fs)
    assert len(Paper(out)) == 2 and all(p.get_images() for p in Paper(out).d)


@tool("to_image")
def m_image(b):
    from PIL import Image
    fs = two(b)[1:]
    for k, n in ((0, 2), (1, 2), (2, 2), (3, 1)):
        out = ran(b, "to_image", fs, set_=lambda w: w.shape.setCurrentIndex(k))
        assert len(out) == n
        for p in out:
            with Image.open(p) as im:
                assert im.width > 1000


@tool("scanned")
def m_scanned(b):
    fs = two(b)
    outs = ran(b, "scanned", fs, set_=lambda w: w.scan_pages.setText("1-2"))
    assert len(outs) == 2
    for f, p in zip(fs, outs):
        as_scan(Paper(p), Paper(f), [0, 1])


@tool("photos")
def m_photos(b):
    from PIL import Image
    out = ran(b, "photos", two(b)[:1])
    for p in out:
        Image.open(p).close()


@tool("text")
def m_text(b):
    fs = two(b)[:1]
    (out,) = ran(b, "text", fs)
    assert flat(Path(out).read_text("utf-8-sig")).startswith(Paper(fs[0]).text(0)[:20])
    ran(b, "text", fs, set_=lambda w: w.text_kind.setCurrentIndex(1))


@tool("cover")
def m_cover(b):
    from . import tourdoc
    fs = two(b)[:1]
    (out,) = ran(b, "cover", fs, set_=lambda w: w.cover_path.setText(b.sample(tourdoc.COVER)))
    assert len(Paper(out)) == 6 and Paper(out).text(0) == Paper(b.sample(tourdoc.COVER)).text(0)


@tool("mark")
def m_mark(b):
    fs = two(b)[:1]
    (out,) = ran(b, "mark", fs, set_=lambda w: w.mark.text.setText("대외비"))
    a, c = Paper(out), Paper(fs[0])
    assert len(a) == 5 and all(a.shot(n) != c.shot(n) for n in range(5))


@tool("lock")
def m_lock(b):
    from PySide6.QtWidgets import QInputDialog
    fs = two(b)[:1]
    (out,) = ran(b, "lock", fs, set_=lambda w: (w.pw.setText("77"), w.pw2.setText("77")))
    assert Paper(out, "77").info.password == "77"
    (free,) = ran(b, "lock", [out], lambda x: (x.setTextValue("77"), x.accept()) if isinstance(x, QInputDialog) else None, set_=lambda w: w.lock_how.setCurrentIndex(1))
    assert Paper(free).text() == Paper(fs[0]).text()


@tool("props")
def m_props(b):
    (out,) = ran(b, "props", two(b)[:1], set_=lambda w: (w.told_how["author"].setCurrentText("직접 입력"), w.told_text["author"].setText("점검자")))
    m = Paper(out).d.metadata
    assert (m["title"], m["author"]) == (Path(out).stem, "점검자")


@tool("mend")
def m_mend(b):
    from . import tourdoc
    raw = tourdoc.data(tourdoc.MORE)
    fs = files_of(b, raw[:raw.rindex(b"startxref")])
    (out,) = ran(b, "mend", fs)
    assert Paper(out).text() == Paper(raw).text()


# ---------- Running ----------
def every_form(b, one):
    """Makes every form with sample content and reopens it."""
    from . import forms, samples
    for f in forms.FORMS:
        def make(f=f):
            v = samples.values(f)
            p = Paper(forms.make(f, v))
            typed = [flat(str(v[x.key])) for x in f["fields"] if x.kind in ("name", "address", "company", "text") and isinstance(v[x.key], str) and v[x.key] and x.key not in ("가로", "세로", "인쇄 여백")]  # Sizes are not printed
            assert len(p) and p.text() and (not typed or any(t in p.text() for t in typed)), "입력한 내용이 문서에 없습니다."
        one("양식", f["name"], make)


def real_files(b, folder, one, end=float("inf")):
    """For each real document, scans it from start to end, adds text, rotates, makes a print preview, saves and reopens. Other pages must be unchanged. Stops once
    end has passed and returns the number of documents left."""
    from .engine import Text
    fs = sorted(Path(folder).glob("*.pdf"))
    for at, f in enumerate(fs):
        if time.time() > end:
            return len(fs) - at
        def go(f=f):
            b.open(f.read_bytes(), f.name)
            n = len(b.view.pages)
            for k in sorted({k * (n - 1) // 7 for k in range(8)}):
                b.view.go(k)
                b.view.draw_now()
                b.wait(5)
            b.view.go(0)
            for z in (3, 1):
                b.view.set_zoom(z)
                b.view.draw_now()
            b.view.add([Text(0, 20, 20, "점검")])
            paper = b.folder() / "인쇄용.pdf"
            b.do("print", lambda d: d._save(), files=[paper])
            assert len(Paper(paper)) == n
            b.w._select([n - 1])
            b.do("rot_r")
            b.do("undo")
            out, old = b.save(), Paper(b.data, made=False)
            assert len(out) == n and ("점검" in out.text(0) or min(old.d[0].rect.width, old.d[0].rect.height) < 100), "넣은 글이 없습니다."
            assert all(out.text(k) == old.text(k) for k in range(1, min(n, 30))), "다른 페이지가 바뀌었습니다."
        one("실제 문서", f.name, go)


def missing(acts, ways):
    """Menus and tool window tasks that have no test."""
    return sorted(set(acts) - set(ACTS)), sorted(set(ways) - set(MINI))


def run(out, folder=None):
    """Runs the tests and writes the results to out. Returns 0 if all pass, otherwise 1."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    tmp = Path(tempfile.mkdtemp(prefix="yorang_check_"))
    os.environ["YORANG_DATA"] = str(tmp / "data")
    began, rows, now = time.time(), [], ["준비", time.time()]

    def tell(end=""):
        bad = sum(r.startswith("실패") for r in rows)
        Path(out).write_text("\n".join([*rows, "", f"{'실패 ' + str(bad) + '개, ' if bad else ''}정상 {sum(r.startswith('정상') for r in rows)}개, {time.time() - began:.0f}초{end}"]), "utf-8")
        return bad

    def watch():
        """If it hangs, records where it hung and exits."""
        while time.time() - began < MOST and time.time() - now[1] < LONG:
            time.sleep(1)
        where = "".join(traceback.format_stack(sys._current_frames().get(threading.main_thread().ident)))
        rows.append(f"실패  {now[0]}  멈춤  {time.time() - now[1]:.0f}초\n{where}")
        tell(" (끝까지 점검하지 못했습니다)")
        import ctypes
        ctypes.windll.kernel32.TerminateProcess(ctypes.c_void_p(-1), 2)  # os._exit sometimes does not finish because Qt waits for a thread that no longer exists
    threading.Thread(target=watch, daemon=True).start()

    def one(kind, name, fn):
        """Runs one test and returns the error. If name is {menu: name}, writes one line per menu."""
        t, many = time.time(), isinstance(name, dict)
        now[:] = f"{kind}  {', '.join(name.values()) if many else name}", t
        why = ""
        try:
            fn()
        except BaseException as e:
            why = f"  {type(e).__name__}: {str(e).strip()[-1500:]}\n{''.join(traceback.format_tb(e.__traceback__)[-4:])}"
        if many:
            pushed, spent = [(k, x) for k, x in bench[0].pushed if k in name], dict.fromkeys(name, 0)
            for (k, a), (_, z) in zip(pushed, [*pushed[1:], ("", time.time())]):
                spent[k] += z - a
            for k, x in name.items():
                if k not in dict(pushed):
                    rows.append(f"실패  {kind}  {x}  앞의 오류 때문에 확인하지 못했습니다." if why else f"실패  {kind}  {x}  점검에서 이 메뉴를 쓰지 않았습니다.")
                else:
                    bad = why if k == pushed[-1][0] else ""  # Hung at the last menu triggered
                    rows.append(f"{'실패' if bad else '정상'}  {kind}  {x}  {spent[k]:.1f}초{bad}")
        else:
            rows.append(f"{'실패' if why else '정상'}  {kind}  {name}  {time.time() - t:.1f}초{why}")
        gc.collect()  # The program cleans up every few seconds
    bench = []
    one("준비", "프로그램 시작", lambda: bench.append(Bench(tmp)))
    if bench:
        b = bench[0]
        from .ui import mini
        names = {k: a.text().split("\t")[0] for k, a in b.w.acts.items() if a.isVisible()}
        acts = {k: fn for k, fn in ACTS.items() if k in names or k not in b.w.acts and (lang.now == "en" or not k.startswith("unit_"))}  # Some menus are hidden in other languages
        w = mini.Mini()
        ways = {k: w.kinds.item(i).text() for i, k in enumerate(w.ways)}
        w.deleteLater()
        for k in missing(names, ways)[0]:
            rows.append(f"실패  메뉴  {names[k]}  점검 없음 (app/check.py에 '{k}'의 점검을 추가하세요)")
        for k in missing(names, ways)[1]:
            rows.append(f"실패  도구 창  {ways[k]}  점검 없음 (app/check.py에 '{k}'의 점검을 추가하세요)")

        shut = {"new", "mine", "profile", "tour"} if not korean() else set()  # Not offered in other languages

        def clean(fn):
            b.clear()
            fn(b)
            b.calm()
        for kind, jobs in (("메뉴", {fn: {k: names.get(k, f"없는 메뉴 {k}") for k, x in acts.items() if x is fn} for fn in dict.fromkeys(acts.values()) if fn is not quits}),
                           ("도구 창", {fn: ways.get(k, f"없는 작업 {k}") for k, fn in MINI.items()}), ("그 밖", {fn: n for n, fn in MORE})):
            for fn, name in jobs.items():
                if not name or not korean() and fn is lessons:
                    continue
                one(kind, name, lambda: clean(fn))
        if korean():
            every_form(b, one)
        if folder:
            if left := real_files(b, folder, one, began + MOST - 60):
                rows.append(f"생략  실제 문서  시간이 모자라 {left}개는 확인하지 않았습니다.")
        one("메뉴", {"quit": names["quit"]}, lambda: clean(quits))
        b.look = lambda *a: None
        b.app.clipboard().clear()  # On the offscreen platform it crashes while emptying the clipboard after Python has finished
    bad = tell()
    shutil.rmtree(tmp, ignore_errors=True)
    return int(bad > 0)
