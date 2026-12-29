"""Widgets shared by several screens: running long tasks, the suggestion popup, form fields."""
import csv
import functools
import gc
import io
import os
import re
import threading

from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QObject, QPoint, QRect, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QCursor, QFont, QFontDatabase, QFontMetrics, QGuiApplication, QIcon, QKeySequence, QPainter, QPixmap, QTextCursor
from PySide6.QtWidgets import (QAbstractItemDelegate, QAbstractItemView, QApplication, QCheckBox, QComboBox, QCompleter, QDialog, QDoubleSpinBox, QFileDialog, QFrame, QGridLayout,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
                               QScrollArea, QSizePolicy, QStyledItemDelegate, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from shiboken6 import isValid

from .. import engine, fonts, forms, lang, library, suggest
from ..lang import raw, tr
from ..engine import EditError
from . import theme
from .length import length

FZ = threading.RLock()  # the PDF engine can be used from only one place at a time


def tidy_here(app):
    """Run garbage collection only on the UI thread. If a worker thread destroys a UI object, the program crashes."""
    gc.disable()
    gc.freeze()  # the program's own objects live until exit; scanning them on every collection would stall the UI briefly each time
    t = QTimer(app, interval=2500)
    t.timeout.connect(gc.collect)
    t.start()


def by_line(s):
    """Notice text with a line break after each sentence. Run together on one line, the last word or two of a sentence wraps to the next line and is hard to read."""
    return re.sub(r"(?<=[다요]\.) (?=[^\s(])", "\n", s)  # an example in parentheses stays with the preceding sentence


# words checked when breaking lines; a word ending without a particle or ending ('task' in 'task panel') reads as one with the next word, so do not break there
_STICK = re.compile(r"^(수|것|때|때는|때만|때마다|먼저|뒤|뒤에|후|채|중|등|및|또는|이상|이하|동안|만큼|대로|적|줄|번|개|곳|곳이|곳을|키|키를|키로|키나|위|위에|위로|위까지|있|없|않|못|마세요|주세요|됩니다|합니다|하세요|놓|보세요|둡니다|싶|하나씩|한꺼번에|모두|따로|함께|다시|완전히)")
_ALONE = re.compile(r"^(이|그|저|각|새|첫|한|두|세|네|빈|맨|다른|모든|여러|바로|다시|더|안|못|꼭|잘|현재|다음|이전|예제|이런|그런|어떤|\S*[0-9]+)$")
_MODIFY = re.compile(r"(한|된|할|될|던|[하있없되맞쓰보이르]는|[작같넣많높낮찍받남않담놓]은|있을|없을|누른|바꾼|만든|연|쓴|쓸|넣을|열린|[가-힣]의)$")  # words that modify the following word
_REST = re.compile(r"(?P<a>[,.)…:])$|(?P<b>면|고|며|거나|지만|려면|므로|어서|아서|해서|여서|는데|때|때마다|뒤|후|채|드래그해|눌러)$|(?P<c>에|에서|에는|에도|에만|로|부터|까지|은|는|과|와|도|만|나|마다|보다|처럼|씩|해|아|어|위치|부분|경우)$|(?P<d>이|가|을|를)$")  # places to pause when reading; a is the best, d reads on into the following verb


def folded(line, room, wide, more=100):
    """Split a sentence that does not fit on one line at readable points. Use the fewest lines, and never break between words read together or leave a word alone.
    room is the line width and wide is a function that measures text width. more is the cost of one extra line. Where height is not fixed, pass a small value so an
    extra line is preferred over an awkward break."""
    ws = line.split(" ")
    if room <= 0 or len(ws) < 3 or len(ws) > 80 or wide(line) <= room:
        return line
    inside, on = [], False  # for each space, whether it is inside quotes
    for w in ws:
        on ^= w.count("'") % 2 == 1
        inside.append(on)

    def cut(i):  # awkwardness of breaking before ws[i]
        a, b = ws[i - 1], ws[i]
        rest = None if _MODIFY.search(a) else _REST.search(a)
        return 2 * bool(_STICK.match(b)) + 1.4 * bool(_ALONE.match(a)) + 1.5 * inside[i - 1] + (dict(a=-.9, b=-.6, c=0, d=.9)[rest.lastgroup] if rest else 1.5 if _MODIFY.search(a) else 2.2)
    n, best = len(ws), [(0, 0)]
    for j in range(1, n + 1):
        got = []
        for i in range(j - 1, -1, -1):
            w = wide(" ".join(ws[i:j]))
            if w > room and i < j - 1:
                break
            free = max(0, 1 - w / room)
            got.append((best[i][0] + more + free * free * (1.8 if j < n else .5) + (cut(i) if i else 0) + (1 if j == n and i == j - 1 else 0), i))
        best.append(min(got))
    out, j = [], n
    while j:
        i = best[j][1]
        out.append(" ".join(ws[i:j]))
        j = i
    return "\n".join(reversed(out))


class Lines(QLabel):
    """Notice text. When wrapping to the width, break at readable points rather than wherever Qt runs out of space. The line count is the same, so keep the size Qt chose."""
    seen = None  # (text, width, font) and the split text

    def setText(self, text):
        text = tr(text)
        super().setText(raw(by_line(text) if self.wordWrap() else text))

    def paintEvent(self, e):
        text = self.text()
        if not self.wordWrap() or not text or self.textFormat() == Qt.RichText or re.search(r"<\/?[a-z]", text):
            return super().paintEvent(e)
        m = self.margin()
        r = self.contentsRect().adjusted(m, m, -m, -m)
        key = text, r.width(), self.font().key()
        if self.seen is None or self.seen[0] != key:
            fm = self.fontMetrics()
            self.seen = key, "\n".join(folded(s, r.width(), lambda x: fm.horizontalAdvance(raw(x))) for s in text.split("\n"))
            high = lambda s: fm.boundingRect(QRect(0, 0, r.width(), 9999), Qt.TextWordWrap.value, raw(s)).height()
            if high(self.seen[1]) > high(text):  # if it does not fit the height Qt chose, leave the wrapping to Qt
                self.seen = key, text
        p = QPainter(self)
        self.drawFrame(p)
        self.style().drawItemText(p, r, self.alignment().value | Qt.TextWordWrap.value, self.palette(), self.isEnabled(), raw(self.seen[1]), self.foregroundRole())


def by_pause(text, room=460, font=None):
    """Split the text of question or message windows and tooltips at readable points to fit the width room."""
    text, fm = tr(text), QFontMetrics(font or QApplication.font())
    return raw("\n".join(folded(s, room, lambda x: fm.horizontalAdvance(raw(x)), 1.2) for s in by_line(text).split("\n")))


def label(text, name="", wrap=False):
    w = Lines()
    w.setObjectName(name)
    w.setWordWrap(wrap)
    w.setText(text)
    return w


class Dialog(QDialog):
    """A window whose title bar is the same color as the program."""
    picks = False  # a window that chooses its own initial focus

    def showEvent(self, e):
        theme.caption(self)
        super().showEvent(e)
        if not self.picks and not e.spontaneous() and not self.focusWidget():
            self._calm()

    def _calm(self):
        """On opening, focus goes to the first button, which looks pressed. If that would be a button other than the primary one, leave focus on the window. Tab then
        starts from that button."""
        w = self.nextInFocusChain()
        while w is not self and not (w.focusPolicy() & Qt.TabFocus and w.isEnabled() and w.isVisibleTo(self)):
            w = w.nextInFocusChain()
        if isinstance(w, QPushButton) and w.objectName() != "main":
            self.setFocus()


class Enter:
    """Mixin for buttons. Pressing Enter while focused clicks that button, not the window's primary button.
    A button that appears in place after the first click changes the screen is not pressed by the second click."""
    hit = False  # whether this button has ever been pressed

    def mousePressEvent(self, e):
        self.hit = True
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e):
        if self.hit:
            super().mouseDoubleClickEvent(e)

    def keyPressEvent(self, e):
        self.click() if e.key() in (Qt.Key_Return, Qt.Key_Enter) else super().keyPressEvent(e)


class Button(Enter, QPushButton):
    pass


def dropped_files(e):
    """Accept dragged files as a copy. Accepting as a move could let the source program delete the original, so if copy is not allowed, refuse and return an empty list."""
    fs = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
    if fs and e.possibleActions() & Qt.CopyAction:
        e.setDropAction(Qt.CopyAction)
        if e.dropAction() == Qt.CopyAction:
            e.accept()
            return fs
    e.setDropAction(Qt.IgnoreAction)
    e.ignore()
    return []


def finish_word():
    """Commit the Hangul being composed into the input. Clicking a toolbar button or menu, or zooming with the wheel, leaves the cursor in the input, so without this
    the last character is lost."""
    im = QGuiApplication.inputMethod()
    im.commit()
    im.reset()


def button(text, fn=None, name="", icon=None, tip=""):
    b = Button(text)
    b.setObjectName(name)
    b.setCursor(Qt.PointingHandCursor)
    b.setAutoDefault(False)
    if icon:
        theme.put_icon(b, icon)
        b.setText(" " + text)  # add space between the icon and the text
        b.setAccessibleName(text)
    if tip:
        b.setToolTip(tip)
    if fn:
        b.clicked.connect(lambda *_: fn())
    return b


def row(*ws, gap=8, stretch=None):
    box = QHBoxLayout()
    box.setContentsMargins(0, 0, 0, 0)
    box.setSpacing(gap)
    for i, w in enumerate(ws):
        if w is None:
            box.addStretch(1)
        elif isinstance(w, QWidget):
            box.addWidget(w, 1 if i == stretch else 0)
        else:
            box.addLayout(w, 1 if i == stretch else 0)
    return box


class Roll(QScrollArea):
    """Window content without the buttons. Normally all visible without scrolling; only this part scrolls when the screen is too small for the window. Add it straight
    to the window layout."""

    def __init__(self, inner):
        """inner is the layout to hold."""
        super().__init__(widgetResizable=True, focusPolicy=Qt.NoFocus)
        box = QWidget()
        box.setLayout(inner)
        inner.setContentsMargins(0, 0, 0, 0)
        self.setWidget(box)

    def refresh(self):
        """If the content grew or shrank, have the window recompute its size too."""
        self.widget().layout().activate()
        self.updateGeometry()

    def eventFilter(self, o, e):
        if e.type() == QEvent.LayoutRequest:
            self.refresh()
        return super().eventFilter(o, e)

    def hasHeightForWidth(self):
        return self.widget().hasHeightForWidth()

    def heightForWidth(self, w):
        return self.widget().heightForWidth(w)

    def sizeHint(self):
        return self.widget().sizeHint()

    def minimumSizeHint(self):
        win = self.window()
        lay, room, m = win.layout(), theme.room(win), self.widget().minimumSizeHint()
        edge, w = lay.contentsMargins(), win.width()
        rest = [x for x in map(lay.itemAt, range(lay.count())) if x.widget() is not self and not x.isEmpty()]
        w -= edge.left() + edge.right()
        high = room.height() - edge.top() - edge.bottom() - sum(lay.spacing() + (x.heightForWidth(w) if x.hasHeightForWidth() else x.minimumSize().height()) for x in rest)
        if m.height() > high:
            m += QSize(self.verticalScrollBar().sizeHint().width(), 0)
        return QSize(min(m.width(), room.width() - edge.left() - edge.right()), max(40, min(m.height(), high)))


def _roll_text(m):
    """If the text of a QMessageBox is taller than the screen, make only the text scroll."""
    t = m.findChild(QLabel, "qt_msgbox_label")
    high = theme.room(m).height() - (m.sizeHint().height() - t.sizeHint().height())
    if t.sizeHint().height() > high:
        lay, area = m.layout(), QScrollArea(widgetResizable=True, focusPolicy=Qt.NoFocus)
        at = lay.getItemPosition(lay.indexOf(t))
        area.setMinimumSize(t.sizeHint().width() + 24, high)
        area.setWidget(t)
        lay.addWidget(area, *at)
    return m


def warn(parent, text, title="요랑이 PDF"):
    text = by_pause(text)
    if text.count("\n") < 10:
        return QMessageBox.warning(parent, title, text)
    m = QMessageBox(QMessageBox.Warning, title, text, parent=parent)
    m.addButton("확인", QMessageBox.AcceptRole)
    _roll_text(m).exec()


def ask(parent, text, yes="계속", no="취소"):
    m = QMessageBox(QMessageBox.Question, "요랑이 PDF", by_pause(text), parent=parent)
    y = m.addButton(yes, QMessageBox.AcceptRole)
    m.addButton(no, QMessageBox.RejectRole)
    _roll_text(m).exec()
    return m.clickedButton() is y


def ask_save(parent, title, start, kind="PDF (*.pdf)", keep=(), now=None):
    """Let the user choose a save path. Adds the extension if omitted; if the original (keep) or the file being edited (now) is chosen, say so and ask again. Empty
    string on cancel.
    A name that does not exist yet is returned via free_path, a file chosen to overwrite via known_path. If another program saves under that name or changes the file
    before saving, write will not overwrite it."""
    ext = re.search(r"\*(\.\w+)", kind)[1]
    known = {*re.findall(r"\*(\.\w+)", kind)} | ({".jpeg"} if ".jpg" in kind else set())
    while True:
        path, used = QFileDialog.getSaveFileName(parent, title, str(start), kind)
        want = re.search(r"\*(\.\w+)", used or "") if ";;" in kind else None
        if path and want and os.path.splitext(path)[1].lower() == ext != want[1]:  # changing only the file type and keeping the name leaves the previous type's extension
            path = os.path.splitext(path)[0] + want[1]
            if os.path.exists(path) and not ask(parent, f"'{raw(os.path.basename(path))}' 파일이 이미 있습니다.\n기존 파일을 덮어쓸까요?", "덮어쓰기"):
                start = path
                continue
        if path and os.path.splitext(path)[1].lower() not in known:
            path += want[1] if want else ext
            if os.path.exists(path) and not ask(parent, f"'{raw(os.path.basename(path))}' 파일이 이미 있습니다.\n기존 파일을 덮어쓸까요?", "덮어쓰기"):
                start = path
                continue
        bad = path and ("원본 파일을" if any(engine.same_file(path, s) for s in keep if s) else "현재 편집 중인 파일은" if now and engine.same_file(path, now) else "")
        if bad:
            warn(parent, f"{bad} 덮어쓸 수 없습니다. 다른 이름을 입력하거나 다른 폴더를 선택하세요.")
            start = engine.free_path(path, [s for s in (*keep, now) if s])
            continue
        return path and (engine.known_path(path) if os.path.exists(path) else engine.free_path(path))


def may_keep(parent, vault):
    """Whether the typed content may be kept on this PC. Asked only the first time. In other languages the window that manages and deletes it isn't there, so nothing is
    kept."""
    if not lang.korean():
        return False
    if vault.get("keep") is None:
        vault.set("keep", ask(parent, "입력한 이름·주소 등을 저장해 다음 문서에서 추천할까요?\n이 PC에만 저장되며 '자동 입력 정보 관리'에서 삭제할 수 있습니다.",
                              "저장하고 추천", "저장 안 함"))
    return bool(vault.get("keep"))


class _Job(QThread):
    moved = Signal(int, int)
    kept = []  # running jobs

    def __init__(self, fn):
        super().__init__()
        self.fn, self.out, self.err, self.stop = fn, None, None, False

    def run(self):
        try:
            import pythoncom
        except BaseException as e:  # the program file could not be read
            self.err = e
            return
        pythoncom.CoInitializeEx(pythoncom.COINIT_MULTITHREADED)  # text recognition and HWP conversion hang unless initialized this way
        try:
            with FZ:
                self.out = self.fn(self.step)
        except InterruptedError:
            self.stop = True
        except BaseException as e:  # hand over to the UI side to report
            self.err = e
        finally:
            pythoncom.CoUninitialize()

    def start(self):
        """Keep a reference so a running job does not vanish if the window is closed midway, and end_jobs can stop it at program exit."""
        self.kept[:] = [j for j in self.kept if not j.isFinished()] + [self]
        super().start()

    def step(self, i, n):
        """Report which step is in progress. Stops if cancelled. If n is 0, only check for cancellation."""
        if self.stop:
            raise InterruptedError
        if not n:
            return
        self.moved.emit(i, n)


def end_jobs():
    """Stop background jobs and wait for them to finish. If the program exits with a QThread still running, Qt force-terminates it (0xc0000409)."""
    for j in _Job.kept:
        j.stop = True
    for j in _Job.kept:
        j.wait()


class _Deaf(QObject):
    """Discard clicks and key presses while waiting without a progress window. Otherwise a double click does the same task twice.
    Releases of buttons or keys pressed before waiting, and Hangul being composed, are held and sent afterwards. Discarding them would leave buttons stuck down and
    lose characters."""
    HEARD = {QEvent.MouseButtonPress, QEvent.MouseButtonDblClick, QEvent.KeyPress, QEvent.Shortcut, QEvent.ShortcutOverride,
             QEvent.Wheel, QEvent.ContextMenu, QEvent.DragEnter, QEvent.Drop, QEvent.TouchBegin, QEvent.TouchEnd}

    def __init__(self):
        super().__init__()
        self.dropped, self.later = set(), []  # discarded buttons and keys, events to send afterwards

    def eventFilter(self, w, e):
        k = e.type()
        if k == QEvent.Close:
            e.ignore()
            return True
        if k in (QEvent.MouseButtonRelease, QEvent.KeyRelease, QEvent.InputMethod):
            what = None if k == QEvent.InputMethod else e.button() if k == QEvent.MouseButtonRelease else e.key()
            if what is not None and what in self.dropped:
                self.dropped.discard(what)
            elif k != QEvent.KeyRelease or not e.isAutoRepeat():
                self.later.append((w, e.clone()))
            return True
        if k in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick):
            self.dropped.add(e.button())
        elif k == QEvent.KeyPress and not e.isAutoRepeat():
            self.dropped.add(e.key())
        return k in self.HEARD

    def pass_on(self):
        """Send what was held."""
        for w, e in self.later:
            if isValid(w):
                QCoreApplication.postEvent(w, e)
        self.later = []


QUIET = .4  # no progress window for tasks done within this time (seconds); the tutorial relies on the window to detect processing, so it sets this to 0


def run_job(parent, title, fn, cancel=False):
    """Run a long task separately and show a progress bar until it finishes. No bar if done within QUIET seconds. None on cancel or failure."""
    if FZ._is_owned() and QThread.currentThread() is QApplication.instance().thread():  # in the middle of using the engine, running separately would deadlock as each waits for the other
        return fn(lambda i, n: None)
    job, box = _Job(fn), QDialog(parent, Qt.Dialog | Qt.CustomizeWindowHint | Qt.WindowTitleHint)
    box.setWindowTitle("요랑이 PDF")
    box.setObjectName("job")
    lay = QVBoxLayout(box)
    lay.setContentsMargins(24, 20, 24, 20)
    lay.setSpacing(12)
    msg, bar = label(title), QProgressBar()
    bar.setRange(0, 0)
    bar.setTextVisible(False)
    bar.setFixedWidth(320)
    lay.addWidget(msg)
    lay.addWidget(bar)

    def moved(i, n):
        if not isValid(box):
            return
        bar.setRange(0, max(n, 1))
        bar.setValue(i)
        msg.setText(f"{title} ({i + 1} / {n})")
    job.moved.connect(moved)
    if cancel:
        def halt():
            job.stop = True
            msg.setText("작업을 취소하는 중입니다.")
        lay.addLayout(row(None, button("작업 취소", halt)))
    box.reject = lambda: None  # keep Esc from closing just the window
    job.finished.connect(lambda: isValid(box) and QDialog.accept(box))  # if the window went away during the task, the progress window was destroyed with it
    quiet = QUIET
    if quiet:  # keeps the progress window from flashing on short tasks
        job.start()
        wait = QEventLoop()
        job.finished.connect(wait.quit)
        QTimer.singleShot(int(quiet * 1000), wait.quit)
        deaf, app = _Deaf(), QApplication.instance()
        QGuiApplication.setOverrideCursor(Qt.WaitCursor)
        app.installEventFilter(deaf)
        try:
            if not job.isFinished():
                wait.exec()
        finally:
            app.removeEventFilter(deaf)
            deaf.pass_on()
            QGuiApplication.restoreOverrideCursor()
    else:
        QTimer.singleShot(0, job.start)
    if not (quiet and job.isFinished()):
        box.exec()
    job.wait()
    if job.err is not None:
        if isinstance(job.err, (EditError, PermissionError)) or library.unread(job.err):
            raise job.err
        library.log_error(job.err)
        raise EditError("작업을 완료하지 못했습니다. 원본 파일은 변경되지 않았습니다.") from job.err
    return None if job.stop else job.out


# ---------- suggestion popup ----------
class Popup(QFrame):
    """Suggestion list shown next to a field. Clicking one inserts it right away."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("pop")
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(4, 4, 4, 4)
        self.lay.setSpacing(0)
        self.chosen = None  # the suggestion just picked
        self.owner, self.timer = None, QTimer(self, singleShot=True, interval=280)
        self.timer.timeout.connect(self._maybe_hide)
        self.hide()

    def show_for(self, owner, choices, pick, anchor, side="below", images=()):
        """choices are suggestion texts, images are (name, PNG, value). anchor is a rectangle relative to the parent."""
        self._clear()
        if not choices and not images:
            self.hide()
            return
        self.owner = owner

        def go(v, c=None):
            self.hide()
            self.chosen = c
            pick(v)
        for name, png, v in images:
            b = button(name, lambda v=v: go(v), "plain")
            pm = QPixmap()
            pm.loadFromData(png)
            b.setIcon(QIcon(pm))
            b.setIconSize(QSize(34, 34))
            self.lay.addWidget(b)
        for c in choices:
            b = button("", lambda v=c.text, c=c: go(v, c), "plain")
            b.setFocusPolicy(Qt.NoFocus)
            t, n = label(c.text if len(c.text) <= 42 else c.text[:41] + "…"), label(c.note, "sub")
            inner = row(t, None, n, gap=18)
            inner.setContentsMargins(8, 5, 8, 5)
            b.setLayout(inner)
            for w in (t, n):
                w.setAttribute(Qt.WA_TransparentForMouseEvents)
            b.setMinimumSize(inner.sizeHint())
            b.setAccessibleName(c.text)
            self.lay.addWidget(b)
        self._place(anchor, side, 190)

    def _clear(self):
        while self.lay.count():
            w = self.lay.takeAt(0).widget()
            w.hide()
            w.deleteLater()
        self.timer.stop()

    def _place(self, anchor, side, least):
        for i in range(self.lay.count()):  # if the list is already open, newly added buttons appear a bit later; measuring before that flattens the list
            self.lay.itemAt(i).widget().show()
        self.lay.activate()
        self.adjustSize()
        self.resize(max(least, self.sizeHint().width()), self.sizeHint().height())
        area = self.parentWidget().rect()
        x, y = (anchor.left(), anchor.bottom() + 3) if side == "below" else (anchor.right() + 8, anchor.top()) if side == "right" else (
            anchor.left() - self.width() - 8, anchor.top())
        if side == "below" and y + self.height() > area.bottom():
            y = anchor.top() - self.height() - 3
        self.move(max(4, min(x, area.right() - self.width() - 4)), max(4, min(y, area.bottom() - self.height() - 4)))
        self.show()
        self.raise_()

    def show_texts(self, owner, items, pick, anchor):
        """List of sample texts. Shows both the name and the content."""
        self._clear()
        self.owner = owner
        for x in items:
            b = button("", lambda s=x["text"]: (self.hide(), pick(s)), "plain")
            b.setAccessibleName(x["name"])
            t, s = label(x["name"], "h2"), x.get("see", x["text"]).replace("\n", " ")
            body = label(s if len(s) <= 96 else s[:95] + "…", "sub", True)
            body.setFixedWidth(330)
            box = QVBoxLayout(b)
            box.setContentsMargins(10, 7, 10, 8)
            box.setSpacing(3)
            box.addWidget(t)
            box.addWidget(body)
            for w in (t, body):
                w.setAttribute(Qt.WA_TransparentForMouseEvents)
            self.lay.addWidget(b)
            b.ensurePolished()  # if the minimum height from the shared button style applies later, the content gets clipped
            b.setMinimumSize(354, t.sizeHint().height() + body.heightForWidth(330) + 20)
        self._place(anchor, "right", 362)

    def leave_soon(self):
        self.timer.start()

    def _maybe_hide(self):
        if self.isVisible() and self.rect().adjusted(-6, -8, 6, 8).contains(self.mapFromGlobal(QCursor.pos())):
            self.timer.start()
        elif not (isinstance(self.owner, QWidget) and self.owner.hasFocus()):
            self.hide()

    def leaveEvent(self, e):
        self.leave_soon()


# ---------- picking images ----------
def load_image(parent, store, path=None):
    """Choose a picture file and add it to recent images. If the background is white, ask whether to make it transparent."""
    if not path:
        path, _ = QFileDialog.getOpenFileName(parent, "이미지 불러오기", store.get("image_dir", ""), "이미지 (*.png *.jpg *.jpeg *.bmp *.gif *.webp *.tif *.tiff)")
        if not path:
            return None
        from pathlib import Path
        store.set("image_dir", str(Path(path).parent))
    from pathlib import Path
    return add_image(parent, store, path, Path(path).stem)


def _red_stamp(im):
    """Treat it as a stamp if the background is transparent and what remains is mostly red."""
    s = im.resize((48, 48))
    ps = [s.getpixel((x, y)) for x in range(48) for y in range(48)]
    ink = [p for p in ps if p[3] > 60]
    return 0 < len(ink) < len(ps) * .85 and sum(p[0] > 130 and p[0] > max(p[1], p[2]) * 1.6 for p in ink) > len(ink) * .7


def _back(im):
    """Name of a background worth making transparent. The edges must be evenly bright and, if not white, the rest must be a single ink color. Empty string for scenery
    or ID photos."""
    n, im, (w, h) = 64, im.convert("RGB"), im.size
    pixels = lambda x: (b := x.tobytes()) and [tuple(b[i:i + 3]) for i in range(0, len(b), 3)]
    edge = [p for box in ((0, 0, w, 1), (0, h - 1, w, h), (0, 0, 1, h), (w - 1, 0, w, h)) for p in pixels(im.crop(box).resize((n, 1) if box[2] - box[0] > 1 else (1, n)))]
    paper = [sorted(p[c] for p in edge)[len(edge) // 2] for c in range(3)]
    far = lambda p: max(abs(x - y) for x, y in zip(p, paper))
    if min(paper) < 130 or max(paper) - min(paper) > 70 or sum(far(p) < 45 for p in edge) < len(edge) * .88:
        return ""
    if min(paper) > 225:
        return "흰색"
    ps = pixels(im.resize((n, n)))
    ink = sorted((p for p in ps if far(p) > 45), key=far)
    if not 4 < len(ink) < len(ps) * .6 or sum(sum(p) > sum(paper) + 75 for p in ps) > len(ps) * .02:  # many areas brighter than the paper mean it is a photo
        return ""
    deep = ink[-max(1, len(ink) // 5):]
    way = [sum(p[c] for p in deep) / len(deep) - paper[c] for c in range(3)]  # direction from the paper color to the ink color
    odd = 0
    for p in ink:
        d = [x - y for x, y in zip(p, paper)]
        k = sum(x * y for x, y in zip(d, way)) / sum(y * y for y in way)
        odd += max(abs(x - k * y) for x, y in zip(d, way)) > 32
    return "종이색" if sum(way) < 0 and odd < len(ink) * .15 else ""


def _usual(png, name, stamp=True):
    """Usual width (mm) of the kind of stamp or signature in the image. 0 if it does not look like one."""
    from ..stampsize import guess
    return guess(png, name, stamp)[1]


def add_image(parent, store, src, name):
    from PIL import Image, ImageOps
    from ..convert import picture, unread
    try:
        im = src if isinstance(src, Image.Image) else picture(src)
        im.load()
        rgba = ImageOps.exif_transpose(im).convert("RGBA")  # phone photos only record rotation info while the pixels are lying sideways
    except Exception as e:
        raise unread(src, e) from e
    w, h = rgba.size
    edge = [rgba.getpixel(p) for p in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1), (w // 2, 0), (0, h // 2))]
    back = _back(rgba) if all(p[3] > 250 for p in edge) else ""
    drop = bool(back) and ask(parent, f"이미지에 {back} 배경이 있습니다.\n도장이나 서명만 남기고 배경을 없앨까요?", "배경 없애기", "그대로 사용")
    png, ratio = engine.read_image(rgba, drop)
    stamp = drop or _red_stamp(rgba) or library.stamp_name(name)
    photo = max(w, h) >= 900 and all(p[3] > 250 for p in edge) and not (stamp or isinstance(parent, StampPick))
    # stamps are 18mm wide, photos 80mm on the long side; a tall capture widens up to 18mm only as far as its height stays within 200mm
    wide = max(80 * min(1, w / h), min(18, 200 * w / h)) if photo else (stamp or not engine.solid(png)) and _usual(png, name, stamp) or 18
    library.remember_image(store, png, name, wide, stamp)
    return library.recent_images(store)[0]


class _FontLook(QStyledItemDelegate):
    """Show each name in the font list in that font."""

    def initStyleOption(self, o, i):
        super().initStyleOption(o, i)
        name = i.data() or ""
        if QFontDatabase.hasFamily(name):
            o.font = QFont(name)
            o.font.setPixelSize(14)

    def sizeHint(self, o, i):
        return QSize(280, 28)  # measuring every name would load all fonts on the PC and freeze the screen


class FontBox(QComboBox):
    """List of fonts installed on the PC. Searchable by typing a name, with recently used fonts on top."""
    chosen = Signal(str)

    def __init__(self, store, now):
        super().__init__(editable=True, insertPolicy=QComboBox.NoInsert)
        self.store, all_ = store, fonts.names()
        late = [n for n in store.get("fonts", []) if n in all_][:5]
        self.addItems(late + [n for n in all_ if n not in late])
        if late:
            self.insertSeparator(len(late))
        for n, f in fonts.installed().items():
            if f["no"] and (i := self.findText(n)) >= 0:
                self.model().item(i).setEnabled(False)
                self.setItemData(i, "글꼴 제작사가 PDF에 포함하도록 허용하지 않은 글꼴입니다. 다른 글꼴을 선택하세요.", Qt.ToolTipRole)
        find = QCompleter(self.model(), self, caseSensitivity=Qt.CaseInsensitive, filterMode=Qt.MatchContains)
        self.setCompleter(find)
        self.setMaxVisibleItems(16)
        self.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(8)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        for v in (self.view(), find.popup()):
            v.setUniformItemSizes(True)
            v.setItemDelegate(_FontLook(v))
            v.setMinimumWidth(280)
        self.lineEdit().setPlaceholderText("글꼴 이름으로 검색")
        self.setAccessibleName("글꼴")
        self.setCurrentText(now)
        self.currentIndexChanged.connect(self._pick)
        self.lineEdit().editingFinished.connect(lambda: self.setEditText(tr(self.currentText())))  # if a name not in the list was typed, revert to the previous font

    def currentText(self):
        """The chosen font. While a name is being typed it is the previously chosen one."""
        return self.itemText(self.currentIndex()) or fonts.home()

    def setCurrentText(self, name):
        self.setCurrentIndex(max(0, self.findText(name) if self.findText(name) >= 0 else self.findText(fonts.home())))

    def _pick(self, i):
        name = self.itemText(i)
        if name:
            self.store.change("fonts", lambda ns: [name] + [n for n in ns if n != name][:4], [])
            self.chosen.emit(name)


class _Calm(QObject):
    """Keep the values of lists and sizes that pass under the mouse from changing while scrolling inputs with the wheel. Size responds to the wheel only after a click
    puts the cursor in it."""

    def __init__(self, w):
        super().__init__(w)
        w.setFocusPolicy(Qt.StrongFocus)  # with the default, merely turning the wheel puts the cursor in
        w.installEventFilter(self)

    def eventFilter(self, w, e):
        if e.type() == QEvent.Wheel and not (isinstance(w, QDoubleSpinBox) and w.hasFocus()):
            e.ignore()
            return True
        return False


class StampPick(QWidget):
    changed = Signal()

    def __init__(self, store, size=False, none="없음"):
        """With size, also set the stamp size. none is the text shown when no image is selected."""
        super().__init__()
        self.store, self.rec, self.mm, self.sized, self.none = store, None, 18, size, none
        self.lost = None  # saved image settings; kept only while that image is not in the recent images list
        self.combo = QComboBox()
        self.combo.setIconSize(QSize(22, 22))
        self.combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo.setMinimumWidth(84)  # so the side button stays fully visible in the main window's narrow panel too
        self.combo.setMinimumContentsLength(5)
        self.combo.setPlaceholderText("이미지를 찾을 수 없음")
        self.combo.activated.connect(self._pick)
        self.mm_name, self.mm_box = label("도장 크기"), length(5, 60, 18)
        self.mm_box.setAccessibleName("도장 크기")
        self.mm_box.valueChanged.connect(self._resize)
        for w in (self.combo, self.mm_box):
            _Calm(w)
        self.clear = button("배경 없애기", self._clear, tip="도장이나 서명만 남기고 종이 배경을 없앱니다")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        lay.addLayout(row(self.combo, button("불러오기", self._load), stretch=0))
        lay.addLayout(row(self.mm_name, self.mm_box, self.clear, None))
        self.refresh()

    def refresh(self):
        self.combo.clear()
        self.combo.addItem(self.none, None)
        rs = library.recent_images(self.store)
        if self.rec and "png" in self.rec and self.rec["file"] not in library.removed and all(r["file"] != self.rec["file"] for r in rs):
            rs.append(self.rec)  # a stamp pushed out of the recent images list after being picked
        for r in rs:
            pm = QPixmap()
            pm.loadFromData(r.get("png") or library.image_bytes(r))
            self.combo.addItem(QIcon(pm), raw(r["name"]), r)
        i = next((i for i in range(1, self.combo.count()) if self.rec and self.combo.itemData(i)["file"] == self.rec["file"]), 0)
        self.combo.setCurrentIndex(i or (-1 if self.lost else 0))
        self.rec = self.rec if i else None  # a stamp removed from the recent images list
        self._fit()

    def _fit(self):
        """Show the size for the chosen image, and offer the make-transparent button only when there is a background."""
        self.mm_box.blockSignals(True)
        self.mm_box.setValue(self.mm)
        self.mm_box.blockSignals(False)
        for w in (self.mm_name, self.mm_box):
            w.setVisible(self.sized and bool(self.rec))
        if self.sized and self.rec:
            self.mm = self.mm_box.value()
        self.clear.setVisible(bool(self.rec) and engine.solid(self.png()))

    def _pick(self, i):
        was, self.rec = self.rec, self.combo.itemData(i)
        try:
            self.png()
        except OSError:  # pushed out of the list by a new image loaded in another window; keep the previously selected image
            self.rec = was
            self.refresh()
            return warn(self, "선택한 이미지가 최근 이미지 목록에 없습니다. 이미지를 다시 불러오세요.")
        self.mm, self.lost = self.rec["mm"] if self.rec else 18, None
        self._fit()
        self.changed.emit()

    def _resize(self, v):
        """Remember the size of each stamp and insert it at that size next time."""
        self.mm = v
        self.rec = {**self.rec, "mm": v}
        self.combo.setItemData(self.combo.currentIndex(), self.rec)
        self.store.change("images", lambda xs: [{**x, "mm": v} if x["file"] == self.rec["file"] else x for x in xs], [])
        self.changed.emit()

    def _clear(self):
        try:
            png, _ = engine.read_image(self.png(), True)
        except EditError:
            return warn(self, "배경을 구분하지 못했습니다. 밝은 종이에 도장이나 서명이 있는 이미지를 불러오세요.")
        library.remember_image(self.store, png, self.rec["name"], _usual(png, self.rec["name"]) or 18, True)  # the margins are gone, so set the size again
        self._use(library.recent_images(self.store)[0])

    def _load(self):
        try:
            r = load_image(self, self.store)
        except (EditError, OSError) as e:
            return warn(self, str(e) if isinstance(e, EditError) else "이미지 파일을 읽지 못했습니다.")
        if r:
            self._use(r)

    def _use(self, r):
        self.rec, self.mm, self.lost = r, r["mm"], None
        for s in {self, *self.window().findChildren(StampPick)}:  # rebuild the lists of the other stamp inputs too
            s.refresh()
        self.changed.emit()

    def png(self):
        """The chosen image. Its file is deleted once pushed out of the recent images list, so keep using what was read the first time."""
        if self.rec and "png" not in self.rec:
            self.rec = {**self.rec, "png": library.image_bytes(self.rec)}
        return self.rec["png"] if self.rec else None


# ---------- form fields ----------
_QUOTED = re.compile(r'(?<![^\t\n])"((?:[^"\t\n]|"")(?:[^"\t]|"")*+)"(?![^\t\n])')


def _sheet(text):
    """Split text copied from Excel into rows and cells."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
    text = _QUOTED.sub(lambda m: re.sub(r"\s*\n\s*", " ", m[1]).replace('""', '"') if "\n" in m[1] else m[0], text)  # Excel quotes only the cells that contain line breaks
    return [[x.strip() for x in r] for r in csv.reader(io.StringIO(text), delimiter="\t", quoting=csv.QUOTE_NONE)]


class _Cell(QStyledItemDelegate):
    """Input cell of a table. Clicking a cell starts typing at once, so table paste and Tab are handled here."""

    def eventFilter(self, ed, e):
        t = self.parent()
        if e.type() == QEvent.KeyPress:
            if e.matches(QKeySequence.Paste) and re.search(r"[\t\n]", QApplication.clipboard().text().rstrip("\r\n")):
                t.paste()  # paste after committing the typed text to the table, so Ctrl+Z can undo it
                return True
            if e.matches(QKeySequence.Undo) and not ed.isUndoAvailable():  # if nothing was changed in this cell, undo the table
                self.closeEditor.emit(ed, QAbstractItemDelegate.NoHint)
                t.undo()
                return True
            if e.key() == Qt.Key_Tab and t.at_end():  # at the last cell or the end of an empty row, move out of the table
                t.commit()
                t.leave()
                return True
        if e.type() == QEvent.ContextMenu:
            t.menu(ed).exec(e.globalPos())
            return True
        return super().eventFilter(ed, e)


class ItemsTable(QTableWidget):
    changed = Signal()
    said = Signal(str)  # notice to show below the table

    def __init__(self, cols, rows=()):
        super().__init__(max(5, len(rows) + 1), len(cols))
        self.cols, self.busy = cols, False
        self.setHorizontalHeaderLabels([c[0] for c in cols])
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(28)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch if len(cols) < 7 else QHeaderView.Interactive)
        if len(cols) > 6:  # with many columns, scroll horizontally instead of squeezing them
            self.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
            for i, c in enumerate(cols):
                self.setColumnWidth(i, max(c[1], self.fontMetrics().horizontalAdvance(c[0]) + 20))
        self.setEditTriggers(QAbstractItemView.AllEditTriggers)
        self.setItemDelegate(_Cell(self))
        self.setFixedHeight(28 * 6 + 6)
        for r in range(self.rowCount()):
            self._lock(r)
        for r, line in enumerate(rows):
            for c, v in enumerate(line[:len(cols)]):
                if v:
                    it = QTableWidgetItem(str(v))
                    if cols[c][2] not in ("글", "중"):
                        it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                    if cols[c][2] in forms.AUTO:
                        it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                    self.setItem(r, c, it)
        self.cellChanged.connect(self._edited)
        if any(c[2] in ("수", "금", "주") for c in cols) and rows:
            self._calc()
        self.past, self.now = [], self.lines()  # contents for Ctrl+Z to restore

    def lines(self):
        """All rows, including empty ones."""
        return [self.line(r) for r in range(self.rowCount())]

    def _note(self):
        """Save the contents from before the change."""
        now = self.lines()
        if [r for r in now if any(r)] != [r for r in self.now if any(r)]:
            self.past = [*self.past[-49:], self.now]
        self.now = now

    def undo(self):
        if self.past:
            rows, left, r, c = self.past[-1], self.past[:-1], self.currentRow(), self.currentColumn()
            self.fill(rows)
            self.past = left
            if r >= 0:  # so that pasting right after an undo starts at the same cell
                self.setCurrentCell(min(r, self.rowCount() - 1), c)
            self.said.emit("")

    def fill(self, rows):
        """Replace the table contents."""
        while rows and not any(rows[-1]):
            rows = rows[:-1]
        self.busy = True
        self.setRowCount(0)
        self.setRowCount(max(5, len(rows) + 1))
        for r in range(self.rowCount()):
            self._lock(r)
            for c, v in enumerate(rows[r][:len(self.cols)] if r < len(rows) else ()):
                if self.cols[c][2] not in forms.AUTO:
                    self.setItem(r, c, QTableWidgetItem(str(v)))
        self.busy = False
        self._calc()
        self._note()
        self.changed.emit()

    def _calc(self):
        """Recalculate and show amounts and ownership percentages."""
        from ..forms import calc_rows
        self.busy = True
        try:
            got, _ = calc_rows([self.line(r) for r in range(self.rowCount())], self.cols, True)
            for r, line in enumerate(got):
                for i, col in enumerate(self.cols):
                    if col[2] not in ("글", "중"):
                        it = self.item(r, i)
                        if it is None:
                            if not line[i]:
                                continue
                            it = QTableWidgetItem()
                            self.setItem(r, i, it)
                        it.setText(line[i])
                        it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        finally:
            self.busy = False

    def _lock(self, r):
        for c, col in enumerate(self.cols):
            if col[2] in forms.AUTO:
                it = QTableWidgetItem("")
                it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                self.setItem(r, c, it)

    def _edited(self, r, c):
        if self.busy:
            return
        self._done()

    def _done(self):
        """Recalculate, and add an empty row if the last row has been used."""
        self._calc()
        if any(self.line(self.rowCount() - 1)):
            self.busy = True
            self.insertRow(self.rowCount())
            self._lock(self.rowCount() - 1)
            self.busy = False
        self._note()
        self.changed.emit()

    def _spots(self, rows, c0):
        """Target column for each pasted cell. If the copied table lacks the automatically computed columns, skip those columns."""
        cs = list(range(c0, len(self.cols)))
        at = next((c for c in cs if self.cols[c][2] in forms.AUTO), None)
        got = [] if at is None else [x for r in rows for x in r[at - c0:at - c0 + 1] if x]
        if not got:
            return cs if at is None or max(map(len, rows)) != len(cs) - 1 else [c for c in cs if c != at]
        share = self.cols[at][2] == "율" and max(map(len, rows)) < len(cs)  # with too few columns, treat it as ownership percentage only if written with % or summing to 100; certificate numbers can be numeric too
        whole = share and all(re.fullmatch(r"\d+(\.\d+)?", x) for x in got) and abs(sum(map(float, got)) - 100) <= 1
        there = whole or any(re.fullmatch(r"(?!0\d)[\d.,]+\s*" + ("%" if share else "[%원]?"), x) or "".join(x.split()) == self.cols[at][0] for x in got)
        return cs if there else [c for c in cs if c != at]

    def paste(self):
        """Paste a table copied from Excel starting at the current cell. Totals are computed automatically, so total rows are left out."""
        self.commit()
        r0, c0, rows = max(0, self.currentRow()), max(0, self.currentColumn()), _sheet(QApplication.clipboard().text())
        sums = any(c[2] in forms.NUMBERS for c in self.cols)
        off = [r for r in rows if sums and forms.is_total(r)]
        rows = [r for r in rows if r not in off]
        self.busy = True  # recalculating per cell takes long with many rows
        try:
            spots = self._spots(rows, c0) if rows else []
            for i, cells in enumerate(rows):
                while r0 + i >= self.rowCount():
                    self.insertRow(self.rowCount())
                    self._lock(self.rowCount() - 1)
                for c, v in zip(spots, cells):
                    if self.cols[c][2] not in forms.AUTO:
                        self.setItem(r0 + i, c, QTableWidgetItem(v))
        finally:
            self.busy = False
        self._done()
        part = [x for r in off if forms.part_total(x := next(c for c in r if c.strip()))]  # items added into '4 major insurances total' may not be in the table
        self.said.emit(f"합계 행 {len(off)}개는 붙여넣지 않았습니다. 합계는 자동으로 계산됩니다." + (f" {', '.join(f"'{x}'" for x in part[:3])}에 합산한 항목이 표에 없으면 따로 입력하세요." if part else "") if off else "")

    def edit_row(self, how):
        """Insert, delete or move the selected rows."""
        self.commit()
        r, c, ls = self.currentRow(), max(0, self.currentColumn()), self.lines()
        self.said.emit("")
        if r < 0 and how not in ("above", "below"):
            return self.said.emit("표에서 행을 선택하세요.")
        if r < 0:  # with no row selected, insert below the last row that has content
            r, how = max((i + 1 for i, x in enumerate(ls) if any(x)), default=0), "above"
        if how in ("above", "below"):
            r += how == "below"
            ls.insert(r, [""] * len(self.cols))
        elif how == "delete":
            gone = {i.row() for i in self.selectedIndexes()} | {r}
            ls = [x for i, x in enumerate(ls) if i not in gone]
            r = min(gone)
        else:
            to = r + (1 if how == "down" else -1)
            if not 0 <= to < len(ls):
                return
            ls[r], ls[to], r = ls[to], ls[r], to
        self.fill(ls)
        self.setCurrentCell(min(r, self.rowCount() - 1), c)

    def menu(self, ed=None):
        """Right-click menu. ed is the cell being edited."""
        m = QMenu(self)
        if ed:
            m.addAction("잘라내기", ed.cut).setEnabled(ed.hasSelectedText())
            m.addAction("복사", ed.copy).setEnabled(ed.hasSelectedText())
            m.addAction("붙여넣기", lambda: self.paste() if re.search(r"[\t\n]", QApplication.clipboard().text().rstrip("\r\n")) else ed.paste())
            m.addSeparator()
        for text, how in (("위에 행 삽입", "above"), ("아래에 행 삽입", "below"), ("행 삭제", "delete"), ("위로 이동", "up"), ("아래로 이동", "down")):
            m.addAction(text, lambda how=how: self.edit_row(how))
        return m

    def contextMenuEvent(self, e):
        self.menu().exec(e.globalPos())

    def commit(self):
        """Commit the text of the cell being edited to the table and end editing."""
        for ed in self.viewport().findChildren(QLineEdit):
            if ed.isVisible():
                self.commitData(ed)
                self.closeEditor(ed, QAbstractItemDelegate.NoHint)

    def _free(self):
        return [i for i, c in enumerate(self.cols) if c[2] not in forms.AUTO]

    def at_end(self):
        r = self.currentRow()
        ed = next((x for x in self.viewport().findChildren(QLineEdit) if x.isVisible()), None)
        return self.currentColumn() >= self._free()[-1] and (r >= self.rowCount() - 1 or not any(self.line(r)) and not (ed and ed.text()))

    def leave(self):
        """Go to the field after the table."""
        w = self.nextInFocusChain()
        while w is not self and (self.isAncestorOf(w) or not w.focusPolicy() & Qt.TabFocus or not w.isVisible() or not w.isEnabled()):
            w = w.nextInFocusChain()
        w.setFocus(Qt.TabFocusReason)

    def moveCursor(self, how, mods):
        """Tab moves only to cells that are typed by hand."""
        if how not in (QAbstractItemView.MoveNext, QAbstractItemView.MovePrevious):
            return super().moveCursor(how, mods)
        free, n = self._free(), max(0, self.currentRow()) * len(self.cols) + self.currentColumn()
        cells = [r * len(self.cols) + c for r in range(self.rowCount()) for c in free]
        n = next((x for x in cells if x > n), n) if how == QAbstractItemView.MoveNext else next((x for x in reversed(cells) if x < n), n)
        return self.model().index(n // len(self.cols), n % len(self.cols))

    def keyPressEvent(self, e):
        if e.matches(QKeySequence.Paste):
            return self.paste()
        if e.matches(QKeySequence.Undo):
            return self.undo()
        if e.key() == Qt.Key_Tab and self.at_end():
            return self.leave()
        if e.key() == Qt.Key_Delete:
            self.busy = True  # lets several cells be undone at once
            for it in self.selectedItems():
                it.setText("")
            self.busy = False
            return self._done()
        super().keyPressEvent(e)

    def line(self, r):
        return [self.item(r, c).text() if self.item(r, c) else "" for c in range(self.columnCount())]

    def value(self):
        return [x for r in range(self.rowCount()) if any(x := self.line(r))]


class _Multi(QPlainTextEdit):
    def __init__(self):
        super().__init__()
        self.setTabChangesFocus(True)

    def text(self):
        return self.toPlainText()

    def setText(self, s):
        self.setPlainText(s)


class Line(QLineEdit):
    """Single-line input. Removes the line break that trails text copied from an Excel cell."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.textChanged.connect(self._flat)

    def _flat(self, s):
        new = forms.one_line(s)
        if new != s:
            at = len(forms.one_line(s[:self.cursorPosition()]))
            self.undo()  # undo to before the paste and then insert, so one Ctrl+Z reverts it
            self.selectAll()
            self.insert(new)
            self.setCursorPosition(at)


_DATE = re.compile(r"\s*(\d{4}|\d{2})\s*[년./-]\s*\d{1,2}\s*[월./-]\s*\d{1,2}\s*[일.]?\s*|\s*(\d{6}|\d{8})\s*")
_TITLE = r"(대표이사|대표|이사장|이사|감사|고문|부?회장|부?사장|전무|상무|원장|소장|센터장|관장|교장|총장|단장|지점장|본부장|파트장|팀장|실장|국장|부장|과장|차장|위원장|위원|대리|주임|계장|반장|조장|기사|사원|인턴|(선임|책임|수석)?연구원|선임|책임|수석|매니저|교수|교사|강사|박사|선생|목사|회원|조합원|님|씨|귀하|외\s?\d+\s?[명인])"
_TITLED = re.compile(_TITLE + r"(\W.*)?")
_MATES = {"birth": "생년월일", "address": "주소", "phone": "연락처", "dept": "소속", "title": "직위", "join": "입사일", "email": "이메일", "rrn": ""}  # items paired with a name; resident registration numbers are not stored, so they are only cleared
_PAYEE = {"변제 계좌": "대여인", "입금 계좌": "받는 사람"}  # account of the person receiving the money
_ALSO = {"위임자": ("법인등록번호", "사업자번호", "팩스번호", "대표자", "도장"), "발신인": ("발신 대표자",), "보호자 성명": ("관계", "건강 정보 이용 동의"), "영문 회사명": ("영문 회사 주소", "영문 대표자")}  # items with different names that belong to that person or company
_CORP = re.compile(r"주식회사|유한회사|유한책임회사|합자회사|합명회사|사단법인|재단법인|[(（][주유사재][)）]|[㈜㈔㈖]")
_SHORT = {"주": "주식회사", "유": "유한회사", "사": "사단법인", "재": "재단법인", "㈜": "주식회사", "㈔": "사단법인", "㈖": "재단법인"}


def same_company(a, b):
    """Whether two company names differ only in notation, such as the short mark and the spelled-out form of 'Co., Ltd.'. Different types, such as an incorporated
    association and a foundation, are different organizations."""
    (x, m), (y, n) = (("".join(_CORP.sub("", s).split()), {_SHORT.get(k.strip("()（）"), k) for k in _CORP.findall(s)}) for s in (a, b))
    return bool(x) and x == y and (not m or not n or m == n)



@functools.cache
def _org():
    return forms.ORG_KEYS - {"회사명", "오늘", "오늘 영문"}


class Fields(QWidget):
    """The fields of a form. Hovering over or clicking a field shows suggestions."""
    changed = Signal()
    entered = Signal(str)  # item that received the cursor
    left = Signal(str)  # item the cursor left after input was finished
    mine = False  # whether the form was made from the user's own PDF

    def __init__(self, fields, values, vault, store, popup, side="right", texts=None, org=None, seals=None):
        """texts is {item: [{"name": sample name, "text": sample}]}; items with samples get a 'Samples' button next to the name. org is called when 'Register company
        info' is clicked. seals are the name fields of people who stamp."""
        super().__init__()
        self.seals = None if seals is None else set(seals)  # None for the user's own form, since whose stamp it is cannot be known
        self.vault, self.store, self.popup, self.side, self.fields, self.w, self.dirty = vault, store, popup, side, fields, {}, set()
        self.who = {}  # person picked from suggestions per name field, to tell apart people with the same name
        self.auto, self.by = {}, {}  # values auto-filled by picking a person {item: value}, and the name at that time {name field: name}
        self.told, self.lost = {}, {}  # line reporting items cleared by a name change {name field: line}, and the cleared values {name field: {item: value}}
        self.past, self.of = {}, {}  # values present before a name change {(name field, name): {item: value}}, and the saved info of the person per name field
        self.first = {f.key: values.get(f.key, "") for f in fields}  # initially filled values
        self.shut = set()  # items that cannot be typed into
        self.wrote, self.org_btn, self.asis = {}, None, set()  # inserted sample texts {item: [text]}, the register company info button, dates picked together with their format
        g = QGridLayout(self)
        g.setContentsMargins(0, 0, 0, 0)
        g.setHorizontalSpacing(10)
        g.setVerticalSpacing(8)
        g.setColumnStretch(1, 1)
        for i, f in enumerate(fields):
            v = values.get(f.key, "")
            if f.kind == "items":
                w = ItemsTable(f.cols, v or [])
                w.changed.connect(self.changed)
            elif f.kind == "stamp":
                w = StampPick(store, side == "right")
                w.changed.connect(self.changed)
            elif f.kind == "check":
                w = QCheckBox("표시")
                w.setChecked(bool(v))
                w.toggled.connect(self.changed)
            elif f.kind == "choice":
                w = QComboBox()
                w.addItems(map(raw, f.hint.split(",")))  # What the document lets one choose
                _Calm(w)
                w.setCurrentText(v)
                w.currentTextChanged.connect(self.changed)
                if f.key == "지급 당사자":
                    w.currentTextChanged.connect(self._turned)
            else:
                w = _Multi() if f.multi else Line()
                if f.multi:
                    w.setFixedHeight(170 if f.key == "내용" else 78)
                w.setText(str(v or ""))
                w.setPlaceholderText(f.hint)
                w.textChanged.connect(lambda *_, k=f.key: self._typed(k))
                w.installEventFilter(self)
                w.setProperty("key", f.key)
            w.setAccessibleName(f.label)
            self.w[f.key] = w
            for x in ([w] if f.kind == "check" else w.findChildren(QWidget) if f.kind == "stamp" else [w.viewport()] if isinstance(w, _Multi) else ()):
                x.setProperty("key", f.key)
                x.installEventFilter(self)
            name, more = label(f.label + (" *" if f.need is True else ""), wrap=True), None
            name.setFixedWidth(92 if side == "right" else 72)
            if f.kind == "stamp":  # align to the first line even if there is another sizing row below
                name.setFixedHeight(w.combo.sizeHint().height())
            if (texts or {}).get(f.key):
                more = button("예문", tip="상황에 맞는 예문을 선택해 입력합니다")
                more.setAccessibleName(f.label + " 예문")
                more.clicked.connect(lambda *_, k=f.key, b=more: self.texts(k, texts[k], b))
            elif org and f.default == "{회사명}" and not self.org_btn:
                more = self.org_btn = button("회사 정보 등록", org, tip="회사 정보를 등록하면 다음 문서부터 자동으로 입력됩니다")
            if f.kind == "items" or f.multi and f.key in ("내용", "회의 내용", "의안 및 결의 내용"):
                name.setFixedWidth(200)
                edits = []
                if f.kind == "items":
                    name.setFixedWidth(120)
                    edits = [button("행 삽입", lambda w=w: w.edit_row("above"), tip="선택한 행 위에 빈 행을 삽입합니다"), button("행 삭제", lambda w=w: w.edit_row("delete"), tip="선택한 행을 삭제합니다")]
                    for b in edits:  # keep the selected table row when clicked
                        b.setFocusPolicy(Qt.NoFocus)
                g.addLayout(row(name, None, *([more] if more else []), *edits), g.rowCount(), 0, 1, 2)
                g.addWidget(w, g.rowCount(), 0, 1, 2)
                if f.kind == "items":
                    said = label("", "sub", True)
                    said.hide()
                    w.said.connect(lambda s, x=said: (x.setText(s), x.setVisible(bool(s))))
                    g.addWidget(said, g.rowCount(), 0, 1, 2)
            else:
                r = g.rowCount()
                if more and f.multi:  # multi-line fields go below the label, single-line fields to its right
                    box = QVBoxLayout()
                    box.setSpacing(4)
                    box.addWidget(name)
                    box.addWidget(more, 0, Qt.AlignLeft)
                    box.addStretch(1)
                    g.addLayout(box, r, 0)
                    g.addWidget(w, r, 1)
                else:
                    g.addWidget(name, r, 0, Qt.AlignTop if f.multi or f.kind == "stamp" else Qt.AlignVCenter)
                    g.addLayout(row(w, more, stretch=0), r, 1) if more else g.addWidget(w, r, 1)
            if f.key in self._names() and (self._mates(f.key) or self._own(f.key)):
                told = self.told[f.key] = QWidget()
                told.setLayout(row(label("", "sub", True), button("실행 취소", lambda k=f.key: self._back(k), tip="비운 내용을 다시 입력합니다"), stretch=0))
                told.hide()
                g.addWidget(told, g.rowCount(), 1)

    def field(self, key):
        return next(f for f in self.fields if f.key == key)

    def lock(self, key, why):
        """Make auto-computed or read-only items non-editable. Their values can still be selected and copied."""
        w = self.w[key]
        self.shut.add(key)
        w.setReadOnly(True)
        w.setFocusPolicy(Qt.ClickFocus)
        w.setToolTip(why)
        w.setPlaceholderText("자동 계산" if "계산" in why else "읽기 전용")

    def texts(self, key, items, by):
        """Show the list of samples and insert the chosen one."""
        from ..forms import josa
        top, now = by.mapTo(self.popup.parentWidget(), QPoint(0, 0)), self.values()
        see = lambda s: josa(re.sub(r"\{(.+?)\}", lambda m: str(now[m[1]] or f"({m[1]})") if m[1] in now else m[0], s))  # show words like {job title} as the entered value
        items = [{**x, "see": see(x["text"])} for x in items]
        self.popup.show_texts(by, items, lambda s: self.write(key, s), QRect(top, by.size()))

    def write(self, key, s):
        """Replace if empty or still the initial value; if something was typed, append on the next line. Can be undone with Ctrl+Z."""
        w, now = self.w[key], self.w[key].text().strip()
        if isinstance(w, QPlainTextEdit):
            c = w.textCursor()
            if now and now != str(self.first.get(key, "")).strip():
                c.movePosition(QTextCursor.End)
                s = "\n" + s
            else:
                c.select(QTextCursor.Document)
            c.insertText(s)
        else:
            w.selectAll()
            w.insert(s)
        self.wrote.setdefault(key, []).append(s.strip())
        w.setFocus()

    def put(self, key, v):
        """Set a value. For a table, rows are replaced entirely."""
        w, f = self.w[key], self.field(key)
        self.picked({key: v or (None, 18)}) if f.kind == "stamp" else w.fill(v) if f.kind == "items" else w.setChecked(bool(v)) if f.kind == "check" else w.setCurrentText(v) if f.kind == "choice" else w.setText(str(v))

    def same(self, key, v):
        """The form values() would return if v were put in this field. Dates are converted to the set format."""
        from ..forms import calc_rows
        f = self.field(key)
        return calc_rows(v, f.cols)[0] if f.kind == "items" else self._dated(key, v) if isinstance(v, str) else v

    def _typed(self, key):
        self.dirty.add(key)
        self.changed.emit()
        if self.w[key].hasFocus():
            self.offer(key)

    def eventFilter(self, w, e):
        k = w.property("key")
        if k in self.w:
            if e.type() in (QEvent.FocusIn, QEvent.MouseButtonPress):
                self.entered.emit(k)
            if w is not self.w[k] or isinstance(w, QCheckBox):  # stamp and checkbox items, which have no suggested values
                return super().eventFilter(w, e)
            if e.type() in (QEvent.Enter, QEvent.FocusIn):
                self.offer(k)
            elif e.type() in (QEvent.Leave, QEvent.FocusOut):
                self.popup.leave_soon()
                if e.type() == QEvent.FocusOut and e.reason() not in (Qt.PopupFocusReason, Qt.ActiveWindowFocusReason):
                    self._neat(k)
                    self.left.emit(k)
                    if k in self.by and self.by[k] != self._called(k):  # the name was edited by hand into a different person
                        self.fill_person(k)
            elif e.type() == QEvent.KeyPress and e.key() == Qt.Key_Escape and self.popup.isVisible():
                self.popup.hide()
                return True
        return False

    def _called(self, key):
        """Name of the person written in a name field. If a title was appended to the picked name, or other words added after a space, it is the picked name."""
        s, was = self.w[key].text().strip(), self.by.get(key)
        if self.field(key).kind == "company":  # 'Hanbit' and 'Hanbit Construction' are different companies; party A or recipient may be a person, so a mere title as in 'Kim Hana, CEO' is the same person
            bare = [re.sub(r"\s*(귀중|귀하|님)$", "", x or "") for x in (s, was)]
            chief = any(self.w[k].text().strip() for k in self.w if "대표" in k and (k.startswith(key + " ") or k in _ALSO.get(key, ())))  # having a representative means it is a company
            person = was and not chief and not _CORP.search(was) and not re.search("회사|기관|상호|단체|업체", key) and s.startswith(was)
            title = person and re.fullmatch(r"(\s*)" + _TITLE + r"\s*(님|씨|귀하)?", s[len(was):])
            return was if was and (same_company(*bare) or title and (title[1] or re.fullmatch("[가-힣]{3}", was))) else "".join(s.split())
        flat, same = "".join(s.split()), was and re.match(r"\s*".join(map(re.escape, was)), s)
        if not same or not re.fullmatch(r"\W.*", s[same.end():]) and not _TITLED.fullmatch(s[same.end():]):
            return flat
        others = {"".join((p.get("성명") or "").split()) for p in self.vault.get("people", [])} - {was, ""}
        return flat if any(n in flat[len(was):] or n == flat for n in others) else was  # if the added words are another saved person's name, it is not the picked person

    def _dated(self, key, s):
        """If the whole text is a date, convert it to the set date format. Leave it if other words are attached or its format was picked from suggestions."""
        f = self.field(key)
        d = suggest.parse_date(s) if self.side == "right" and f.kind in ("date", "join", "birth") and not f.multi and s not in self.asis and _DATE.fullmatch(s) and not (self.mine and re.fullmatch(r"\s*\d{6}\s*", s)) else None
        if d and f.kind == "birth":
            d = forms._born(s) or d  # read birth dates with two-digit years, like 45. 3. 2. or 450302, the same way as in the roster
        return suggest.date_text(d, self.vault.get("date_style") or suggest.DATE_STYLES[0]) if d else s

    def _neat(self, key):
        w = self.w[key]
        if key in self.dirty and (s := self._dated(key, w.text())) != w.text():
            w.selectAll()
            w.insert(s)

    def _names(self, *kinds):
        """Fields for the name of a person or company. Representatives are excluded since that is information belonging to a company."""
        return [f.key for f in self.fields if (f.kind in (kinds or ("name", "company")) or f.key == "영문 성명" and all(g.key != "성명" for g in self.fields) or f.key == "영문 회사명" and not kinds) and "대표" not in f.key and not (f.kind == "name" and self._ours(f))]

    def _owner(self, key):
        """The name field that decides whose this field is. 'Borrower address' follows the name in 'Borrower', 'Recipient address' the one in 'Recipient name'."""
        if m := re.fullmatch(r"(.+)( \d+)", key):  # the user's form numbers fields that share a name; 'Address 2' belongs to 'Name 2'
            n = self._owner(m[1])
            return n + m[2] if n and n + m[2] in self._names() else None
        head = lambda k: k.rsplit(" ", 1)[0] if " " in k else ""
        near = [n for n in self._names() if key.startswith(n + " ")]
        return max(near, key=len) if near else next((n for n in self._names("name") if head(n) == head(key)), None)

    def person(self, key):
        """The person paired with this field."""
        n = key if key in self._names() else self._owner(key)
        if not n:
            return None
        p, flat = self.vault.again(self.who.get(n)), self._called(n)
        return p if p and "".join(p.get("성명", "").split()) == flat else self.vault.person(flat)

    def offer(self, key):
        if key in self.shut:
            return
        w, f = self.w[key], self.field(key)
        typed = w.text()
        if typed and key not in self.dirty and not w.hasFocus():
            typed = ""
        elif typed and any(c.text == typed for c in suggest.suggest(key, f.kind, self.vault, "")):
            typed = "" if f.kind == "date" else typed
        cs = suggest.suggest(key, f.kind, self.vault, typed, self.person(key))
        cs = [c for c in cs if c.text != w.text()]
        top = w.mapTo(self.popup.parentWidget(), QPoint(0, 0))
        self.popup.show_for(w, cs, lambda v: self.pick(key, v), QRect(top, w.size()), self.side)

    def pick(self, key, v):
        w, c = self.w[key], self.popup.chosen
        self.who[key] = c.who if c and c.text == v else None
        if c and c.text == v and c.note == "오늘":
            self.asis.add(v)
        w.setText(v)
        w.setFocus()
        self.popup.hide()
        self.fill_person(key)

    def fill_person(self, key):
        """Picking a name also fills birth date, address and affiliation. Hand-typed values are kept; values filled from the previously picked person are replaced
        with the new person's."""
        if key not in self.told:
            return
        flat, p, lost, held, mates, old = self._called(key), self.person(key), {}, self._held(), self._mates(key), self.by.get(key)
        p = p if p and "".join(p.get("성명", "").split()) == flat else None
        same = flat == old and not (p and self.of.get(key) and p != self.of[key])  # the same person was picked again
        tag = lambda q, name: (q or {}).get("id") or name  # people with the same name are told apart by their registered ID
        unsure = same or not p and len(self.vault.persons(flat)) > 1
        (past, loose), left = ({}, False) if unsure else self.past.get((key, tag(p, flat)), ({}, False)), {}
        for f in mates + [f for f in self._own(key) if f.key in self.auto and not same]:  # items like the previous person's employee number or salary are cleared only in a document that was already saved
            now, was, none = held.get(f.key, self._none(f)), self.auto.get(f.key), self._none(f)
            if now != none and now != was and not (f.kind == "stamp" and was and now[0]["file"] == was[0]["file"]):
                continue
            new = (self._dated(f.key, p.get(_MATES[f.kind], "")) if p else none) if f in mates else past.get(f.key, none)  # if picked wrongly and then switched back to the original person, restore the cleared salary or table
            if new != now:
                self.put(f.key, new)
            if now != none:
                left[f.key] = now
                if new == none:
                    lost[f.key] = now
            self.auto[f.key] = new
        if old and not same and left:
            self.past[key, tag(self.of.get(key), old)] = left, key in self.of and not self.of[key]  # birth date and address of an unregistered person exist only here
        if past:  # back to the original person; what was just cleared is another person's values, so undo restores the original person's birth date and address
            lost = {f.key: past[f.key] for f in mates if loose and f.key in past and self.auto.get(f.key) == self._none(f)}
        self.by[key], self.of[key] = flat, p
        if p or lost:  # it may be only a typo fix in the name, so report what was cleared and allow restoring it
            self.lost[key] = lost
            self.told[key].findChild(QLabel).setText(f"이름이 바뀌어 이전 사람의 {(s := ', '.join(self.field(k).label for k in lost))}{forms.josa_of(s, '을')} 삭제했습니다. 새로 입력하세요." if lost else "")
            self.told[key].setVisible(bool(lost))
            self.changed.emit()

    def _mates(self, key):
        """Fields paired with a name field. If several name fields share a prefix, only the first has partners."""
        return [f for f in self.fields if f.kind in _MATES and not self._ours(f) and self._owner(f.key) == key]

    def _ours(self, f):
        """Whether this field in a registered form was set to take our company info. Picking a person does not replace it with that person's address or phone."""
        return self.mine and any("{" + k + "}" in f.default for k in _org())

    def _own(self, key):
        """Fields to clear along with their partners when a name changes in a saved document. If the document's owner changes, clear every per-person roster item and table.
        If one of several people in the document changes, such as 'Borrower', clear only that person's."""
        if n := re.search(r" \d+$", key):  # when 'Name 2' changes in the user's form, clear 'Phone 2' and 'Employee no. 2'
            return [f for f in self.fields if f.key.endswith(n[0]) and f.key not in self._names() and f not in self._mates(key) and self._owner(f.key) in (None, key)]
        fields = [f for f in self.fields if not ((n := re.search(r" \d+$", f.key)) and key + n[0] in self._names())]  # if there is a 'Name 2', 'Phone 2' belongs to that person
        head, names = key.rsplit(" ", 1)[0] + " " if key.endswith(" 성명") else key + " ", self._names("name")
        mates, near = self._mates(key), [f for f in fields if f.key != key and (f.key.startswith(head) or key in self._payees(f.key) or f.key in _ALSO.get(key, ()) or f.kind == "stamp" and key in (self.seals or ()))]
        others = [n for n in names if n.endswith(" 성명") and not n.startswith(head)] if key.endswith(" 성명") else []  # with both 'Applicant name' and 'Guardian name', neither is treated as the document's owner
        if self.field(key).default == "{회사명}":  # when the company changes, clear its business registration number and representative too
            near += [f for f in self.fields if f not in near and f.key != key and any("{" + k + "}" in f.default for k in _org())]
        apart = [f for f in fields if f.key.startswith(key + " ") or key in self._payees(f.key)]
        main = key in ("성명", "영문 성명") or mates and not others and not apart and "성명" not in self._names() and key in names
        if not main:
            return [f for f in near if f not in mates]
        each, org = forms.personal({"fields": self.fields}), any(f.key == "대표자" for f in self.fields)
        others = {n for f in self.fields for n in self._payees(f.key) if n != key}  # keep another person who receives money, like the payee of a payment pledge, and their account
        out = [f for f in fields if f not in mates and f.key != key and "대표" not in f.key and not f.key.startswith(("영문 회사", "영문 직함")) and f.key not in others and not (others and self._payees(f.key))
               and (f.kind == "items" or f.key in each and f.kind != "stamp" or f.kind == "choice" and "동의" in f.key)]
        if not org if not self.seals else self.seals & {key, *(f.key for f in out)}:  # also clear the stamp of the person whose name is cleared; in a form with a representative, the stamp is the company's
            out += [f for f in fields if f.kind == "stamp"]
        return out

    def _payees(self, key):
        """For the account of a money recipient, that person's name field."""
        w = self.w.get("지급 당사자")
        if key == "입금 계좌" and any(f.key == "지급 당사자" and f.kind == "choice" for f in self.fields):
            return [n for n in ("갑", "을") if not w or w.currentText().endswith(n + "에게")] or ["갑", "을"]
        return [_PAYEE[key]] if any(f.key == _PAYEE.get(key) for f in self.fields) else []

    def _turned(self):
        """When the payment direction changes, clear the account of the previous money recipient. Only in a saved document."""
        now, old = self.w["입금 계좌"].text().strip() if "입금 계좌" in self.w else "", self.auto.get("입금 계좌")
        who = next((n for n in self._payees("입금 계좌") if n in self.told), None)
        if now and now == old and who:
            self.put("입금 계좌", "")
            self.auto["입금 계좌"], self.lost[who] = "", {"입금 계좌": now}
            self.told[who].findChild(QLabel).setText("받는 사람이 바뀌어 기존 입금 계좌를 삭제했습니다. 새 계좌를 입력하세요.")
            self.told[who].show()
            self.changed.emit()

    def _none(self, f):
        """Value of a field left empty."""
        return self.same(f.key, f.rows) if f.kind == "items" else f.hint.split(",")[0] if f.kind == "choice" else False if f.kind == "check" else ""

    def _held(self):
        """Current value of each field. For a stamp, the chosen image and width."""
        now = self.values()
        bare = lambda f, v: self.same(f.key, v) if f.kind == "items" else v if f.kind in ("choice", "check") else v.strip()
        return {**{f.key: bare(f, now[f.key]) for f in self.fields}, **self.picked()}

    def _back(self, key):
        """Put back the values cleared by a name change."""
        self.told[key].hide()
        held = self._held()
        for k, v in self.lost.pop(key, {}).items():
            if held[k] == self._none(self.field(k)):
                self.put(k, v)
                self.auto[k] = v
        self.changed.emit()

    def settle(self, own=True):
        """Treat the current values as belonging to the person in the name field. Changing to another person changes or clears them too. If own is False, only
        partners like birth date and address are treated so."""
        held = self._held()
        for f in self.fields:
            if f.key in self.told and held[f.key]:
                self.by[f.key], self.of[f.key] = self._called(f.key), self.person(f.key)
                self.auto.update({m.key: held.get(m.key, self._none(m)) for m in self._mates(f.key) + (self._own(f.key) if own else [])})

    def values(self):
        out = {}
        for f in self.fields:
            w = self.w[f.key]
            out[f.key] = (w.value() if f.kind == "items" else "" if f.kind == "stamp" else w.isChecked() if f.kind == "check"
                          else w.currentText() if f.kind == "choice" else w.text())
        return out

    def stamp(self):
        s = next((self.w[f.key] for f in self.fields if f.kind == "stamp"), None)
        return (s.png(), s.mm) if s else (None, 18)

    def stamps(self):
        """{stamp field: (image, width)}. The user's own form may have several stamp fields."""
        return {f.key: (self.w[f.key].png(), self.w[f.key].mm) for f in self.fields if f.kind == "stamp" and self.w[f.key].rec}

    def picked(self, put=None):
        """Chosen stamps {field: (image record, width)}. If put is given, restore it as is."""
        for k, (rec, mm) in (put or {}).items():
            if k in self.w:
                self.w[k].rec, self.w[k].mm = rec, mm
                self.w[k].refresh()
        return {f.key: (self.w[f.key].rec, self.w[f.key].mm) for f in self.fields if f.kind == "stamp" and self.w[f.key].rec}

    def commit(self):
        """Commit the field being edited."""
        for f in self.fields:
            if f.kind == "items":
                self.w[f.key].commit()
            elif f.kind in ("date", "join", "birth"):
                self._neat(f.key)

    def touched(self):
        """Whether the user changed anything from the initial values."""
        bare = lambda x: x.strip() if isinstance(x, str) else x
        return bool(self.picked()) or any(bare(v) != bare(self.first.get(k, "")) and (v or self.first.get(k)) for k, v in self.values().items())

    def remember(self, skip=()):
        """Keep the used values for future suggestions. skip holds values not to keep (example entries)."""
        if not self.vault.get("keep"):
            return
        v = {k: "" if isinstance(x, str) and self.same(k, x.strip()) in {self.same(k, s) for s in skip} else x for k, x in self.values().items()}
        for f in self.fields:
            if isinstance(v[f.key], str) and f.kind not in ("choice", "stamp", "date", "rrn") and not f.multi:
                self.vault.used(f.key, v[f.key])
        keep = {"birth": "생년월일", "address": "주소", "phone": "연락처", "dept": "소속", "title": "직위", "join": "입사일", "email": "이메일"}
        for n in [f.key for f in self.fields if f.kind == "name" and f.key.endswith("성명") and v[f.key].strip()]:
            head = n[:-2]
            near = [f for f in self.fields if (f.key.rsplit(" ", 1)[0] + " " if " " in f.key else "") == head]
            got = {keep[f.kind]: v[f.key].strip() for f in near if f.kind in keep and v[f.key].strip()}
            if got:
                p = self.person(n) if self._called(n) != "".join(v[n].split()) else None  # do not register a name with a title appended as a separate person
                born = suggest.number_birth(next((v[f.key] for f in near if f.kind == "rrn"), ""))  # the resident registration number is not passed on
                self.who[n] = self.vault.save_person({"성명": p["성명"] if p else v[n].strip(), **got}, self.who.get(n), born)
