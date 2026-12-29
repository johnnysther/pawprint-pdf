"""Display language. The program is written in Korean; in another language, text is looked up in app/assets/lang/<code>.json at the moment it is put on screen.

In Korean nothing here is installed and no file is read, so it costs nothing. Text shown in templates such as '{0}개' is matched by its fixed parts, and the varying
parts are looked up again on their own. Text that isn't in the list, such as a file name, is shown as it is."""
import ctypes
import json
import os
import re
from functools import lru_cache
from pathlib import Path

NAMES = {"ko": "한국어", "en": "English", "ja": "日本語", "zh": "简体中文"}
SITE = "https://github.com/johnnysther/pawprint-pdf"
FACES = {"ko": "Pretendard", "en": "Pretendard", "ja": "Yu Gothic UI", "zh": "Microsoft YaHei UI"}  # Program screens
QT = {"ko": "qtbase_ko", "ja": "qtbase_ja", "zh": "qtbase_zh_CN"}
now = "ko"
unit = ""  # "in" or "mm" if chosen in the menu
missed = None  # A set here collects the Korean text that has no translation. Used by tests
_KO = re.compile("[ㄱ-ㅎㅏ-ㅣ가-힣]")
_MARKED, _HELD = re.compile("\u2068([^\u2068\u2069]*)\u2069"), re.compile("[\U000f0000-\U000fffff]")
_words, _shapes = {}, []
_ORIGINAL = 0x0100 + 991  # Item data of a list that keeps the Korean name the program works with


def system():
    """Language of Windows if the program has it, else English."""
    k = ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF
    return {0x12: "ko", 0x11: "ja", 0x04: "zh"}.get(k, "en")


def pick(code, screen=True):
    """Decides the language before any window is made. code is the setting, empty to follow Windows. Without screen, only tr works."""
    global now
    code = os.environ.get("YORANG_LANG") or code  # Set by the self-test
    now = code if code in NAMES else system()
    if now != "ko" and not _words:
        load(now)
        if screen:
            install()
    return now


def korean():
    return now == "ko"


def inches():
    """Whether lengths are shown in inches. Only the English program does so, unless mm is chosen in the menu."""
    return now == "en" and (os.environ.get("YORANG_UNIT") or unit) != "mm"


def load(code):
    learn(json.loads((Path(__file__).parent / "assets" / "lang" / f"{code}.json").read_text("utf-8")))


def learn(d):
    """d is {Korean text: translation}."""
    _words.clear()
    _shapes.clear()
    tr_cached.cache_clear()
    more = {}
    for k, v in d.items():
        if "\n" in k and len(ks := k.split("\n")) == len(vs := v.split("\n")):  # Lines are also joined in other ways on screen
            more |= {x: y for x, y in zip(ks, vs) if _KO.search(x) and y.strip() and set(re.findall(r"\{\d\}", y)) <= set(re.findall(r"\{\d\}", x))}
    for k, v in {**more, **d}.items():
        if re.search(r"\{\d\}", k):
            ps = re.split(r"\{(\d)\}", k.strip())  # Spaces around text are put back by _look
            _shapes.append((k, v.strip(), ps[::2], ps[1::2]))
        else:
            _words[k] = v
    for k, v in [*_words.items()]:
        for ends in (None, " :,."):  # Pieces are looked up without what joined them
            if t := k.strip(ends):
                _words.setdefault(t, v.strip(ends))
    _shapes.sort(key=lambda r: -len(re.sub(r"\{\d\}", "", r[0])))  # The most specific one first


class Raw(str):
    """Text that isn't the program's own, such as a file name. The widgets show it as it is, and inside an f-string it carries marks that keep it from being looked up."""
    __slots__ = ()

    def __format__(self, spec):
        return f"\u2068{format(str(self), spec)}\u2069"


def raw(s):
    """Marks text from the user or a document, so that a file called '도장' isn't shown translated."""
    return s if now == "ko" else Raw(s)


def tr(s):
    """Text in the display language. Anything without Korean letters is returned at once."""
    if now == "ko" or type(s) is not str or not s:
        return s
    if "\u2068" in s:
        kept = []
        t = tr(_MARKED.sub(lambda m: kept.append(m[1]) or chr(0xF0000 + len(kept) - 1), s))
        return Raw(_HELD.sub(lambda m: kept[ord(m[0]) - 0xF0000], t))
    return tr_cached(s) if _KO.search(s) else s


def typed(s, names):
    """The names in braces a user typed, such as {페이지}, in the Korean form the program works with."""
    for k in names if now != "ko" else ():
        s = s.replace(tr(k), k)
    return s


def shown(s, names):
    """The opposite of typed, for text put into a box."""
    for k in names if now != "ko" else ():
        s = s.replace(k, tr(k))
    return s


@lru_cache(4000)
def tr_cached(s):
    if len(s) > 3000 or re.match(r"[A-Za-z]:[\\/]|\\\\", s):  # A path stays as it is
        return s
    got, gone = _look(s, 0, {})
    if missed is not None:
        missed.update(gone)
    return got


CUTS = (r"(<[^>]+>|\n+|\t)", r"(?<=[다요]\.)( )", r"(  +|: |, |·)", r"( ?\(|\) ?)", r"(\d[\d,.]*)")


_JOSA = re.compile("(.+?)(을|를|은|는|이|가|과|와|으로|로)", re.S)  # Other languages don't add these to a word


def _look(s, deep, seen):
    """(text, parts left without a translation). Text put together from pieces is tried as each template it fits and then piece by piece, and the way that leaves the
    least untranslated is taken. Words are pieced together only if every one is known."""
    if not _KO.search(s):
        return s, ()
    if s in _words:
        return _words[s], ()
    if (t := s.strip()) != s:
        got, gone = _look(t, deep, seen)
        return s.replace(t, got, 1), gone
    if deep > 6:
        return s, (s,)
    if s in seen:
        return seen[s]
    best = seen[s] = s, (s,)
    left = lambda r: sum(len(_KO.findall(x)) for x in r[1])

    def ways():
        for _, v, fixed, holes in _shapes:
            if (got := _fits(s, fixed, holes)) is not None:
                vals = {n: _look(x, deep + 1, seen) if "{%s}" % n in v else ("", () if not _KO.search(x) or _JOSA.fullmatch("-" + x) else (x,)) for n, x in got.items()}
                yield re.sub(r"\{(\d)\}", lambda g: vals.get(g[1], ("",))[0], v), tuple(x for _, more in vals.values() for x in more)
        for i, cut in enumerate(CUTS):
            ps = re.split(cut, s)
            if len(ps) > 1:
                got = [_look(x, deep + 1, seen) for x in ps]
                if i < 3 or not any(more for _, more in got):
                    yield "".join(x for x, _ in got), tuple(x for _, more in got for x in more)
        if (m := _JOSA.fullmatch(s)) and not (got := _look(m[1], deep + 1, seen))[1]:
            yield got
        for i in [i for i, c in enumerate(s) if c == " "] if len(s) < 200 else ():
            a, b = s[:i], s[i + 1:]
            if a in _words or b in _words:
                (x, p), (y, q) = _look(a, deep + 1, seen), _look(b, deep + 1, seen)
                if not p and not q:
                    yield f"{x} {y}", ()
    for got in ways():
        if left(got) < left(best):
            best = got
        if not best[1]:
            break
    seen[s] = best
    return best


def _fits(s, fixed, holes):
    """What stands in the holes of a template, or None if s isn't made from it. Each hole is as short as possible. Long text goes through hundreds of templates, so the
    fixed parts are looked for one after another instead of trying every split."""
    if not s.startswith(fixed[0]) or not s.endswith(fixed[-1]):
        return None
    at, end, out = len(fixed[0]), len(s) - len(fixed[-1]), {}
    for i, n in enumerate(holes):
        k = end if i == len(holes) - 1 else s.find(fixed[i + 1], at, end)
        if k < at or out.setdefault(n, s[at:k]) != s[at:k]:
            return None
        at = k + len(fixed[i + 1])
    for i, (a, b) in enumerate(zip(holes, holes[1:])):
        if not fixed[i + 1] and not out[a]:  # Two holes in a row are mostly a word and what Korean adds to it
            m = _JOSA.fullmatch(out[b])
            out[a], out[b] = m.groups() if m else (out[b], "")
    return out


def _wrap(cls, *names):
    for n in names:
        old = getattr(cls, n)

        def new(*a, _old=old, **k):
            got = _old(*[tr(x) if type(x) is str else [tr(y) for y in x] if type(x) is list and x and type(x[0]) is str else x for x in a],
                        **{q: tr(x) if type(x) is str else x for q, x in k.items()})
            return Raw(got) if type(got) is str and any(type(x) is Raw for x in a) else got  # Shortened to fit, a file name is still one
        still = isinstance(cls.__dict__.get(n), staticmethod) or type(cls.__dict__.get(n)).__name__ in ("builtin_function_or_method", "staticmethod")
        setattr(cls, n, staticmethod(new) if still else new)


def install():
    """Makes the widgets look up the text they are given. Boxes the user types in keep their content untouched."""
    from PySide6 import QtGui as G
    from PySide6 import QtWidgets as W
    _wrap(W.QWidget, "setWindowTitle", "setToolTip", "setAccessibleName", "setAccessibleDescription", "setStatusTip", "setWhatsThis")
    _wrap(W.QLabel, "__init__", "setText")
    _wrap(W.QAbstractButton, "setText")
    for c in (W.QPushButton, W.QCheckBox, W.QRadioButton, W.QGroupBox, W.QMenu, W.QMessageBox, W.QProgressDialog, W.QToolButton, W.QSlider):
        _wrap(c, "__init__")
    _wrap(W.QGroupBox, "setTitle")
    _wrap(W.QMenu, "addMenu", "addAction", "addSection", "setTitle")
    _wrap(W.QMenuBar, "addMenu", "addAction")
    _wrap(G.QAction, "__init__", "setText", "setToolTip", "setIconText")
    _wrap(W.QMessageBox, "setWindowTitle", "setText", "setInformativeText", "setDetailedText", "addButton", "information", "question", "warning", "critical", "about")
    _wrap(W.QDialogButtonBox, "addButton")
    _wrap(W.QProgressDialog, "setLabelText", "setCancelButtonText")
    _wrap(W.QProgressBar, "setFormat")
    for c in (W.QLineEdit, W.QPlainTextEdit, W.QTextEdit, W.QComboBox):
        _wrap(c, "setPlaceholderText")
    old = W.QLineEdit.__init__

    def line(self, *a, **k):
        old(self, *a, **{q: tr(x) if q in ("placeholderText", "toolTip") else x for q, x in k.items()})
    W.QLineEdit.__init__ = line
    for c in (W.QSpinBox, W.QDoubleSpinBox):
        _wrap(c, "setSuffix", "setPrefix")
        old_box = c.__init__

        def box(self, *a, _old=old_box, **k):
            _old(self, *a, **{q: tr(x) for q, x in k.items()})
        c.__init__ = box
    _wrap(W.QAbstractSpinBox, "setSpecialValueText")
    _wrap(W.QFormLayout, "addRow", "insertRow")
    _wrap(W.QTabWidget, "addTab", "setTabText")
    _wrap(W.QTabBar, "addTab", "setTabText")
    _wrap(W.QTableWidget, "setHorizontalHeaderLabels", "setVerticalHeaderLabels")
    _wrap(W.QTreeWidget, "setHeaderLabels")
    _wrap(W.QListWidgetItem, "__init__", "setText", "setToolTip")
    _wrap(W.QListWidget, "addItem", "addItems", "insertItem")
    _wrap(W.QToolTip, "showText")
    _wrap(W.QFileDialog, "getOpenFileName", "getOpenFileNames", "getSaveFileName", "getExistingDirectory")
    _wrap(W.QStyle, "drawItemText")
    _wrap(G.QPainter, "drawText")
    for c in (G.QFontMetrics, G.QFontMetricsF):
        _wrap(c, "horizontalAdvance", "elidedText", "boundingRect", "size")
    _lists(W.QComboBox)
    for n in ("getText", "getInt"):
        def box(parent, title, text, *a, _old=getattr(W.QInputDialog, n), **k):  # The rest holds what the box starts with
            return _old(parent, tr(title), tr(text), *a, **k)
        setattr(W.QInputDialog, n, staticmethod(box))


def _lists(C):
    """Drop-down lists show the translation but give the program back the Korean name it put in. Item data is never translated."""
    add, insert, text_at, find, choose, current, data, change = C.addItem, C.insertItem, C.itemText, C.findText, C.setCurrentText, C.currentText, C.itemData, C.setItemText

    def said(a):
        """The arguments with the name translated, and the name. An icon can come before it, and its data after it."""
        i = next((i for i, x in enumerate(a[:2]) if isinstance(x, str)), None)
        return (a, "") if i is None else ((*a[:i], tr(a[i]), *a[i + 1:]), a[i])

    def keep(self, i, s):
        if tr(s) != s or data(self, i, _ORIGINAL):
            self.setItemData(i, s if tr(s) != s else None, _ORIGINAL)

    def add_item(self, *a, **k):
        a, s = said(a)
        s = s or k.get("text", "")
        add(self, *a, **{q: tr(x) if q == "text" else x for q, x in k.items()})
        keep(self, self.count() - 1, s)

    def add_items(self, names):
        for s in names:
            add_item(self, s)

    def insert_item(self, i, *a):
        i = min(max(i, 0), self.count())
        a, s = said(a)
        insert(self, i, *a)
        keep(self, i, s)

    def set_item(self, i, s):
        change(self, i, tr(s))
        keep(self, i, s)

    def item_text(self, i):
        return data(self, i, _ORIGINAL) or text_at(self, i)

    def find_text(self, s, *flags):
        for i in range(self.count()) if _KO.search(s) else ():
            if data(self, i, _ORIGINAL) == s:
                return i
        return find(self, s, *flags)

    def current_text(self):
        i, s = self.currentIndex(), current(self)
        return data(self, i, _ORIGINAL) or s if i >= 0 and s == text_at(self, i) else s

    def set_current(self, s):
        i = find_text(self, s)
        self.setCurrentIndex(i) if i >= 0 else choose(self, s)
    C.addItem, C.addItems, C.insertItem, C.setItemText = add_item, add_items, insert_item, set_item
    C.itemText, C.findText, C.currentText, C.setCurrentText = item_text, find_text, current_text, set_current
