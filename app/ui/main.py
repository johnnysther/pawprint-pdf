"""Main screen of Yorangi PDF."""
import copy
import ctypes
import dataclasses
import functools
import importlib
import io
import itertools
import math
import os
import re
import sys
import threading
import time
from collections import OrderedDict
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace

from PIL import Image, ImageColor
from PySide6.QtCore import QByteArray, QEvent, QItemSelectionModel, QLockFile, QMimeData, QPoint, QPointF, QRect, QRectF, QSize, Qt, QThread, QTimer, QUrl, QObject, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QCursor, QDesktopServices, QIcon, QImage, QKeySequence, QPixmap, QShortcut, QTextCursor, QTransform
from PySide6.QtWidgets import (QAbstractButton, QAbstractItemView, QAbstractSpinBox, QApplication, QButtonGroup, QCheckBox, QColorDialog, QComboBox, QDialog, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QFrame, QGraphicsDropShadowEffect, QGridLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMainWindow, QMenu, QMenuBar, QMessageBox, QPlainTextEdit, QScrollArea, QSizePolicy, QSlider, QSpinBox, QStackedWidget, QStyle, QToolButton, QVBoxLayout, QWidget, QStyledItemDelegate, QStyleOptionViewItem)

from .. import VERSION, blanks, convert, early, engine, fonts, forms, lang, library, ocr, openwith, ops, recover, samples, sheets, suggest, textedit
from ..lang import raw, tr
from ..engine import MM, EditError, Info, Ink, Mask, Note, Patch, Picture, Stamp, Text
from . import theme
from ..door import door
from .length import length, sides
from .tabs import Framed, Strip
from .afar import GONE as MISSING, There, aside, far
from .full import LASERS, SIZES, Show
from .reading import read_any
from .view import GONE, LOOK, Frame, PdfView, area, close_to, emptied, pinned, re_label, same_place, shift
from .widgets import by_pause, FZ, Enter, Fields, FontBox, StampPick, _Calm, _Multi, add_image, ask, ask_save, button, dropped_files, end_jobs, finish_word, label, load_image, may_keep, row, run_job, warn


# Windows and tools not used for viewing documents. Loading them at startup delays the first page, so they load on first use. Within this file they are used as _here.name
def _late_home():
    from . import home
    return home


def _late_newdoc():
    from . import newdoc
    return newdoc


def _late_pages():
    from . import pages
    return pages


def _late_printing():
    from . import printing
    return printing


def _late_tools():
    from . import tools
    return tools


_here = sys.modules[__name__]
LATE = {**dict.fromkeys(("Home",), _late_home), **dict.fromkeys(("NewDocument",), _late_newdoc), **dict.fromkeys(("Desk", "Source"), _late_pages), **dict.fromkeys(("PrintDialog",), _late_printing),
        **dict.fromkeys(("FILES", "Box", "Compare", "FolderSearch", "Headers", "Macros", "MarkForm", "Merge", "Numbers", "Photos", "Profile", "ReadText", "Recover", "SwapPages", "beside", "covers_ok", "image_kinds",
                         "no_files", "page_span", "save_picture", "save_text"), _late_tools)}


def __getattr__(name):
    if name == "subprocess":
        import subprocess as got
    elif name == "pagepic":
        from . import pagepic as got
    elif name == "picsave":
        from . import picsave as got
    elif name == "cover":
        from . import cover as got
    elif name in LATE:
        got = getattr(LATE[name](), name)
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = got  # Found directly from then on
    return got


FIXED = " 추가한 항목은 문서에 고정되었습니다."
CLIP = "application/x-yorang-pdf"  # Marks that an item on the document was copied


SIGNS = ("V", "체크(V)", "K"), ("O", "O", "O"), ("X", "X", "X")  # (kind, name, shortcut)


class Document:
    """One open document. data is the decrypted PDF content and items are things not yet put into the PDF."""
    to = None  # Page to go to right after the document is opened

    def __init__(self, data, info=None, src=None, name="새 문서", folder=None, made_from=()):
        self.data, self.info, self.src, self.name, self.folder = data, info or Info(), src, name, folder
        self.originals = list(dict.fromkeys(x for x in (src, *made_from) if x))  # Files that must not be overwritten when saving
        self.extra = {}  # Manually added fields. {page: [Blank]}
        self.stored = []  # Of those, the ones last saved as a form or fillable PDF
        self.native = None, {}  # Content checked for whether fields were originally in the PDF, and the result
        self.twins = []  # [(old content, new content)] where only fields originally in the PDF changed and the page content is the same
        self.moves = []  # [Move] field positions changed by editing page content
        self.draft = {}  # Values typed in 'Fill fields' and not yet applied. {field: typed value}
        self.hands = ()  # Of those values, the ones auto-filled by choosing a person, and the chosen person. The last entry is, per value, what was on that page at the last input [(name, rect)]
        self.strays = {}  # {field: Blank} positions of fields with typed values that weren't found again after a page was cropped or rotated
        self.items, self.kinds, self.undo, self.redo, self.out = [], set(), [], [], None
        self.made = None  # Last made (page content, items, the two combined)
        self.canvas = False  # Whether it is a free-placement document on blank pages
        self.new = False  # Whether it was made in the new document window and has no save location yet
        self.seen, self.looking = None, False  # (modified time, size) of the file seen when opening, and whether it is now being checked for changes in the background
        self.file, self.files_ok = src, set()  # File opened as this document (recorded even if not a PDF), attachments decided to be saved as they are
        self.merged = []  # Covered areas already merged into the page content. Ones deleted with their page have page None
        self.sure, self.hid = set(), {}  # Covered areas already asked about before saving, and {area: page that now holds the content} covered in the last saved file
        self.near = None, {}  # Page content at the last save, and the redactions that were on it {area: whether only text was deleted}
        self.sent = {}, (None, {})  # hid and near for what was exported to other files, as by extraction or compression. Not mixed with the record of saving this document
        self.saved, self.disk, self.asked = None, None, {}  # State last saved or opened, that file's content, input values decided not to be applied
        self.broken = False  # Whether a program file failed to load while editing this document. A recovery copy is kept even if closed without saving
        self.scale = None  # Scale of the drawing. 100 for 1:100
        self.stamp = None
        self.keeper = self.kept = self.spot = self.stale = None  # What writes the recovery copy and what was last written, the position viewed when switching tabs, whether another program changed the file since opening
        self.named = None  # (title, file) already notified that the document title differs from the file name
        if src:
            self.keep_as_saved()

    def keep_as_saved(self):
        self.saved, self.disk = (self.data, copy.deepcopy(self.items), self.info), self.data

    @property
    def stamp(self):
        """engine.stamp of the last saved content (the opened file if never saved). Used to check whether another program changed it. The opened file's may still be
        computing in the background, so it is collected when asked."""
        if isinstance(self._stamp, engine.Seen):
            self._stamp = self._stamp()
        return self._stamp

    @stamp.setter
    def stamp(self, v):
        self._stamp = v

    @property
    def filed(self):
        """Whether the current content is as is in the saved PDF file. Not so, even if clean, when only fields changed and were saved separately as a fillable PDF, or the
        file was deleted or changed by another program."""
        return self.clean and self.data is self.disk and os.path.exists(self.out or self.src or "") and not self.touched

    @property
    def touched(self):
        """Whether another program changed the last saved file (the original if never saved). If it can't be checked because it was unreadable then or now, it counts as
        changed; deletion doesn't count."""
        return self.stamp is not None and engine.stamp(self.out or self.src) not in (None, self.stamp or None)

    @property
    def clean(self):
        """Whether the current content equals the saved file. If it differs after undoing past a save, there is something to save."""
        return self.saved is not None and self.data is self.saved[0] and self.info == self.saved[2] and self.items == self.saved[1]

    @property
    def loose(self):
        """Fields manually added, renamed or deleted and not yet filled. They don't survive saving as PDF. Fields originally in the PDF are excluded, as changes to them stay
        in the PDF."""
        used = {getattr(i, "group", "") for i in self.items}
        return [b for bs in self.extra.values() for b in bs if b.label and PdfView.blank_id(b) not in used and b not in self.stored and not self._built_in(b)]

    def _built_in(self, b):
        """Whether the field was originally in the PDF. Rechecked only when the content changes."""
        if self.native[0] is not self.data:
            self.native = self.data, {}
        k = b.page, b.rect
        if b.own:
            return False
        if k not in self.native[1]:
            with FZ, engine.opened(self.data) as d:
                self.native[1][k] = bool(_fields(d[b.page], b))
        return self.native[1][k]

    @property
    def settled(self):
        """Whether nothing would be lost by closing now."""
        return self.clean and not self.loose

    def fields_saved(self):
        """A document where only fields originally in the PDF changed counts as saved if it was saved as a form or fillable PDF."""
        old = self.data
        while self.saved and old is not self.saved[0]:
            old = next((a for a, b in self.twins if b is old), None)
            if old is None:
                return
        if self.saved and self.items == self.saved[1] and self.info == self.saved[2]:
            self.saved = self.data, *self.saved[1:]

    @property
    def title(self):
        return Path(self.out).stem if self.out else self.name

    def state(self, items=None):
        """Current state. The last entry holds the values the next edit takes out of the panel {field: what take returned}, still empty."""
        return (self.data, copy.deepcopy(self.items) if items is None else items, set(self.kinds), self.info, {n: list(bs) for n, bs in self.extra.items()},
                list(self.merged), {})

    def push(self, items=None):
        """Puts the state before the change onto undo."""
        self.undo.append(self.state(items))
        self.redo.clear()
        while len(self.undo) > 100 or len({id(s[0]) for s in self.undo}) > 3 and sum(len(d) for d in {id(s[0]): s[0] for s in self.undo}.values()) > 500_000_000:
            self.undo.pop(0)

    def swap(self, a, b):
        if not a:
            return False
        now = self.state()
        b.append(now)
        self.data, self.items, self.kinds, self.info, self.extra, self.merged, typed = a.pop()
        for g, was in typed.items():
            if was is None:  # Redo what was filled directly in the document
                now[-1].update(self.take(g))
            elif g not in self.draft:  # If a new value was typed in the panel since then, keep that value
                v, by = was
                self.draft = {**self.draft, g: v}
                self.hands = tuple({**x, **y} for x, y in zip(self.hands or [{}] * len(by), by or [{}] * len(self.hands)))
                now[-1][g] = None
        return True

    def take(self, g):
        """Removes the typed, unapplied value of field g. Returns {g: (value, g's part of hands)} to put back on undo, empty if nothing was typed."""
        out = {g: (self.draft[g], tuple({k: v for k, v in x.items() if k == g} for x in self.hands))} if g in self.draft else {}
        self.draft, self.hands = {k: v for k, v in self.draft.items() if k != g}, tuple({k: v for k, v in x.items() if k != g} for x in self.hands)
        return out

    def baked(self, items=None):
        """Content with the items put into the PDF. If items is given, only those are put in. If nothing changed, the earlier result is reused, and large documents are
        processed separately so the window doesn't freeze."""
        data, items = self.data, self.items if items is None else items
        if self.made and self.made[0] is data and self.made[1] == items:
            return self.made[2]
        keep = copy.deepcopy(items)
        win = QApplication.activeWindow() or next((w for w in QApplication.topLevelWidgets() if isinstance(w, MainWindow) and w.isVisible()), None)
        if items and len(data) > 400_000 and win and not FZ._is_owned() and QThread.currentThread() is QApplication.instance().thread():
            out = run_job(win, "문서를 준비하는 중입니다.", lambda step: engine.render(data, keep))
        else:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                with FZ:
                    out = engine.render(data, items)
            finally:
                QApplication.restoreOverrideCursor()
        self.made = (data, keep, out) if len(data) < 100_000_000 else None
        return out

    @property
    def known(self):
        """For a document with redactions, the attachments decided to be saved as they are; otherwise None. Passed to no_files."""
        return self.files_ok if Mask in self.all_kinds() else None

    def covers(self, pages=None):
        """Covered areas, including those already merged into the page content. If pages is given, returns only those on them."""
        return [m for m in [*(i for i in self.items if isinstance(i, Mask)), *self.merged] if pages is None or m.page in pages]

    def record(self):
        """Records where was covered after saving this document. Records of deleted pages are kept in case of undo."""
        self.hid, self.near = self._covered_now(self.hid, self.near)
        self.sent = {k: n for k, n in self.sent[0].items() if n is None}, (None, {})

    def record_sent(self, pages=None):
        """Records where was covered after exporting to another file. pages are the exported pages; all if absent."""
        self.sent = self._covered_now(*self.sent, pages)

    def _covered_now(self, hid, near, pages=None):
        """hid and near with the current covered areas added. Records for pages are replaced by the current covered areas."""
        here = [m for m in self.covers(pages) if m.page is not None]
        self.sure |= {m.mark for m in here}
        body, spots = near
        return ({**{k: n for k, n in hid.items() if n is None or pages is not None and n not in pages}, **{m.mark: m.page for m in here}},
                (self.data, {**(spots if body is self.data else {}), **{m.mark: _wordy(m) for m in here if any(m is i for i in self.items)}}))

    @property
    def bared(self):
        """{area: page} covered in an earlier saved or exported file that may be exposed now. Areas fully covered by widened or redrawn redactions are left out."""
        return {**self._bared(*self.sent), **self._bared(self.hid, self.near)}

    def bared_at(self, spots):
        """Those in bared that overlap spots [(page, rect)]. If page content changed after covering, positions can't be compared, so all on that page are returned."""
        return {k: n for hid, near in (self.sent, (self.hid, self.near)) for k, n in self._bared(hid, near).items()
                if any(p == n and (near[0] is not self.data or k not in near[1] or QRectF(*k[1:]).intersects(r)) for p, r in spots)}

    def _bared(self, hid, near):
        """{area: page} covered in one file that may be exposed now. hid and near are the records from exporting to that file."""
        body, spots = near

        def over(k, n):
            """Rects of the redactions covering area k. After a page is rotated or cropped, positions can't be compared with the saved ones, so it looks at cases where the page
            content is unchanged or the same redaction was only resized."""
            return [(m.x, m.y, m.x + m.w, m.y + m.h) for m in self.covers([n])
                    if (m.uid == k[0] or body is self.data and k in spots and any(m is i for i in self.items)) and (spots.get(k) or not _wordy(m))]
        return {k: n for k, n in hid.items() if n is None or not _within((k[1], k[2], k[1] + k[3], k[2] + k[4]), over(k, n))}

    def all_kinds(self):
        return self.kinds | {type(i) for i in self.items} | ({Stamp} if any(getattr(i, "stamp", False) for i in self.items) else set())


class Move:
    """Field positions changed by editing page content. On undo or redo, typed values move to the fields of that time."""

    def __init__(self, old, new, where):
        """old and new are the content before and after the change, and where is {old page: new page}."""
        self.old, self.new, self.where = old, new, where
        self.ids = {}  # {old field: new field} whose position within the page changed
        self.pages, self.move = set(), None  # Cropped or rotated pages, and the function returning where a field moved then
        self.lost = {}, ()  # Values typed in fields on deleted pages or cut off, and records of filling by choosing a person
        self.sunk = set()  # Fields that can no longer take the typed value. A redaction, or the value put in that field before, was merged into the page content
        self.gone = {}  # Areas on deleted pages that were covered at an earlier save
        self.halves = {}  # Pages split in half {old page: [(new page, rect remaining on that page)]}
        self.marks = {}  # Covers moved together with the content under them {old mark: new mark}

    def spots(self, n, r, back=False):
        """The new page holding rectangle r (x, y, width, height) of page n before the change, and the rect within it. Two if it straddles the split. With back, where the
        new page's rect used to be."""
        x, y, w, h = r
        if back:
            return [(a, (round(x + q[0], 1), round(y + q[1], 1), w, h)) for a, qs in self.halves.items() for b, q in qs if b == n] or [({b: a for a, b in self.where.items()}.get(n), r)]
        if n not in self.halves:
            return [(self.where.get(n), r)]
        return [(b, (round(x - q[0], 1), round(y - q[1], 1), w, h)) for b, q in self.halves[n] if x < q[2] - .05 and x + w > q[0] + .05 and y < q[3] - .05 and y + h > q[1] + .05] or [(self.where.get(n), r)]

    def beside(self, n, back=False):
        """Pages that fields of page n can move to."""
        if back:
            return [a for a, qs in self.halves.items() for b, _ in qs if b == n] or [n]
        return [b for b, _ in self.halves[n]] if n in self.halves else [n]

    @property
    def news(self):
        """New numbers of the reshaped pages."""
        return {b for n in self.pages for b in self.beside(n)}

    def pair(self, was, now):
        """Records which field on the new page each field of a cropped or rotated page is. was and now are {page: fields} before and after. Returns {field: position} for
        those not found on the new page."""
        key, strays = PdfView.blank_id, {}
        for n, bs in was.items():
            left = [x for t in self.beside(n) for x in now.get(t, ())]
            taken = {key(x) for x in left}
            for b in bs:
                if key(b) in self.sunk:
                    continue
                at = self.move(n, b)
                to = at and next((x for x in left if (x.own == b.own if b.own else x.page == at.page and same_place(x, at.rect))), None)  # Manually added fields are found by unique ID
                if to:
                    left.remove(to)
                elif at and key(at) not in taken:  # Fields aren't found on a rotated page. Rotating back finds them at the same position
                    strays[key(at)] = to = at
                if to:
                    self.ids[key(b)] = key(to)
        return strays

    def carry(self, d, back=False):
        """Moves the values typed into d. With back, returns them from the new fields to the old ones."""
        ids, where = ({b: a for a, b in x.items()} if back else x for x in (self.ids, self.where))
        shaped = self.news if back else self.pages

        def to(k):
            a, _, rest = k.partition(":")
            if k in self.sunk:
                return None
            if k in ids or not a.isdigit() or int(a) not in where or int(a) in shaped:  # On a reshaped page, keeping the value of an unmatched field would put it into another field that moved to that position
                return ids.get(k)
            return f"{where[int(a)]}:{rest}"
        d.strays |= {to(k): dataclasses.replace(b, page=where[b.page]) for k, b in d.strays.items() if k not in ids and to(k)}
        split = lambda x: ({to(k): v for k, v in x.items() if to(k)}, {k: v for k, v in x.items() if not to(k)})
        (draft, gone), hands = split(d.draft), [split(x) for x in d.hands]
        more, people = self.lost
        d.draft = {**more, **draft}
        d.hands = tuple({**a, **b} for a, b in zip(people or [{}] * len(hands), [x for x, _ in hands] or [{}] * len(people)))
        self.lost = gone, tuple(x for _, x in hands)
        gone, marks = {}, {b: a for a, b in self.marks.items()} if back else self.marks

        def turn(hid):
            out = {}
            for k, n in hid.items():
                k = marks.get(k, k)
                if n is None:
                    out[k] = self.gone.get(k)
                    continue
                for to, at in self.spots(n, k[1:], back) if self.halves else [(where.get(n), k[1:])]:
                    out[(k[0], *at)] = to
                    if to is None:
                        gone[k] = n
            return out
        d.hid, d.sent = turn(d.hid), (turn(d.sent[0]), d.sent[1])
        self.gone = gone


def _wordy(m):
    """Whether it is an erase that deletes only text and leaves the background."""
    return bool(m.png) and tuple(m.spot) == (m.x, m.y, m.w, m.h)


def _within(r, rects, slack=.1):
    """Whether rectangle r lies entirely within the union of rects. slack is the difference from rounding positions."""
    x0, y0, x1, y1 = r
    rects = [(a - slack, b - slack, c + slack, d + slack) for a, b, c, d in rects]
    xs, ys = (sorted({lo, hi, *(q[i] for q in rects for i in ks if lo < q[i] < hi)}) for lo, hi, ks in ((x0, x1, (0, 2)), (y0, y1, (1, 3))))
    return all(any(q[0] <= (a + b) / 2 <= q[2] and q[1] <= (c + d) / 2 <= q[3] for q in rects) for a, b in zip(xs, xs[1:]) for c, d in zip(ys, ys[1:]))


def renamed(path, real):
    """Notice to append when a file with the same name appeared during saving, so it was saved under another name."""
    return "" if engine.same_file(path, real) else f" 같은 이름의 파일이 있어 '{raw(Path(real).name)}' 파일로 저장했습니다."


def _fits(kind, v):
    """Whether the typed value v fits the field's kind. A stamp is (image, size), or empty text if none chosen. A field whose kind changed still holds the earlier typed
    value."""
    return isinstance(v, tuple) or v == "" if kind == "stamp" else not isinstance(v, tuple)


def _moved(extra, where):
    """Moves manually added fields to new page numbers. Those on pages not in where are dropped."""
    return {where[n]: [dataclasses.replace(b, page=where[n]) for b in bs] for n, bs in extra.items() if n in where}


def _carried(items, where):
    """Moves items to new page numbers. Those on pages not in where are dropped."""
    out = [i for i in items if i.page in where]
    for i in out:
        i.page = where[i.page]
        if getattr(i, "group", ""):  # The names of filled fields include the page number too
            a, rest = i.group.split(":", 1)
            i.group = f"{where[int(a)]}:{rest}" if a.isdigit() and int(a) in where else ""
    return out


def _turned(b, w, h, deg):
    """Field rotated 90 degrees with its page. w and h are the page size before rotating."""
    def box(r):
        x0, y0, x1, y1 = r[:4]
        return ((h - y1, x0, h - y0, x1) if deg > 0 else (y0, w - x1, y1, w - x0)) + tuple(r[4:])
    return dataclasses.replace(b, rect=box(b.rect), parts=[box(p) for p in b.parts])


def _fields(page, b):
    """The PDF form field originally at field b's position. Digital signatures are excluded."""
    return [w for w in page.widgets() or [] if w.field_type != engine.fitz.PDF_WIDGET_TYPE_SIGNATURE and close_to(w.rect * page.rotation_matrix, b.rect)]


def _refield(data, b, name):
    """If field b was originally in the PDF, the content with its name changed. Without name, deletes it along with the entered value. If it wasn't in the PDF, returns
    data unchanged."""
    if b.own:
        return data
    with engine.opened(data) as d:
        page = d[b.page]
        ws = _fields(page, b)
        if not ws:
            return data
        if name:
            ops.rename_fields(d, {w.xref: (w.field_name or "", name) for w in ws})
        else:
            xs = {w.xref for w in ws}
            engine.drop_widgets(page, lambda w: w.xref in xs)
            engine.forget_fields(d)
        return engine.dump(d)


class Color(QWidget):
    """A few common colors and a picker for other colors."""

    def __init__(self, colors, now, fn, auto=""):
        """auto is the name of the button that leaves the color unset (empty value) and matches it automatically."""
        super().__init__()
        self.fn, self.now = fn, now
        self.bs, self.auto = [], button(auto, lambda: self.set("")) if auto else None
        self.rs, self.lately = [], None  # Buttons for hand-picked colors and their row. Not created when there are none
        for c in colors:
            b = Tool()
            b.setFixedSize(26, 26)
            b.setToolTip(c)
            b.setAccessibleName(f"색 {c}")
            b.clicked.connect(lambda *_, c=c: self.set(c))
            self.bs.append((c, b))
        more, drop = button("사용자 지정 색", self._more), Tool()
        theme.put_icon(drop, "drop")
        drop.setFixedSize(28, 28)
        drop.setToolTip("문서에서 색상 선택")
        drop.setAccessibleName("문서에서 색상 선택")
        drop.clicked.connect(lambda *_: self.window().view.pick_color(self.picked))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        if self.auto:  # Doesn't all fit on one line
            self.auto.setCheckable(True)
            lay.addWidget(self.auto)
        lay.addLayout(row(*[b for _, b in self.bs], more, drop, None, gap=5))
        self.paint_on()

    def showEvent(self, e):
        self.recall()

    def changeEvent(self, e):
        if e.type() == QEvent.ActivationChange:  # Came back after picking a color in another window
            self.recall()
        super().changeEvent(e)

    def recall(self):
        """Shows hand-picked colors on the lower row, most recent first."""
        win = self.window()
        cs = library.recent_colors(win.store, [c for c, _ in self.bs]) if hasattr(win, "store") else []
        if cs == [c for c, _ in self.rs]:
            return
        if self.lately:
            self.lately.hide()
            self.layout().removeWidget(self.lately)
            self.lately.deleteLater()
        self.rs, self.lately = [], None
        if cs:
            self.lately = QWidget()
            for c in cs:
                b = Tool()
                b.setFixedSize(26, 26)
                b.setToolTip(c)
                b.setAccessibleName(f"최근 색상 {c}")
                b.clicked.connect(lambda *_, c=c: self.set(c))
                self.rs.append((c, b))
            self.lately.setLayout(row(label("최근 색상", "sub"), *[b for _, b in self.rs], None, gap=5))
            self.layout().addWidget(self.lately)
            win._share_keys(self.lately)
        self.paint_on()

    def paint_on(self):
        if self.auto:
            self.auto.setChecked(not self.now)
        for c, b in self.bs + self.rs:
            on = c.lower() == self.now.lower()
            b.setStyleSheet(f"background: {c}; border: {2 if on else 1}px solid {theme.ACCENT if on else '#aab3bf'}; border-radius: 13px;")

    retheme = paint_on  # When the screen mode changes, repaint only the borders of the chosen colors. Rebuilding the panel would lose what was being typed

    def set(self, c):
        self.now = c
        self.paint_on()
        self.fn(c)

    def _more(self):
        c = QColorDialog.getColor(QColor(self.now or "#ffffff"), self, "색 선택")
        if c.isValid():
            self.picked(c.name())

    def picked(self, c):
        """A color not on the buttons was chosen. A built-in color isn't added to recent colors."""
        c, win = c.lower(), self.window()
        if hasattr(win, "store") and all(c != x.lower() for x, _ in self.bs):
            library.remember_color(win.store, c)
            for w in win.findChildren(Color):
                w.recall()
        self.set(c)


NOTES = [engine.NOTE_COLOR, "#8fd694", "#8cc6ff", "#ffb3c7"]  # Note colors


class Tool(Enter, QToolButton):
    pass


class Chosen(QStyledItemDelegate):
    """Draws a thick border around the chosen page in the page list."""

    def __init__(self, win):
        super().__init__(win)
        self.win = win

    def paint(self, p, opt, idx):
        super().paint(p, opt, idx)
        pages, n = self.win.view.pages, idx.row()
        if not opt.state & QStyle.State_Selected or n >= len(pages):
            return
        o = QStyleOptionViewItem(opt)
        self.initStyleOption(o, idx)
        r = opt.widget.style().subElementRect(QStyle.SE_ItemViewItemDecoration, o, opt.widget)
        k = min(118 / pages[n].w, 150 / pages[n].h)
        w, h = max(8, round(pages[n].w * k)), max(8, round(pages[n].h * k))
        r = QRect(r.x() + (r.width() - w) // 2, r.y() + (r.height() - h) // 2, w, h)
        for a in (QRect(r.x() - 1, r.y() - 1, w + 2, 3), QRect(r.x() - 1, r.bottom() - 1, w + 2, 3), QRect(r.x() - 1, r.y(), 3, h), QRect(r.right() - 1, r.y(), 3, h)):
            p.fillRect(a, QColor(theme.ACCENT))


class _Bar(QSlider):
    """Slider whose value doesn't change when the task panel is scrolled with the wheel."""

    def wheelEvent(self, e):
        e.ignore()


CHECK = " 인식한 텍스트와 숫자가 원본과 일치하는지 확인하세요."
SAVES = ";;".join(f"{t} (*{e})" for t, e in (("PDF", ".pdf"), ("한글 문서", ".hwpx"), ("Word 문서", ".docx"), ("PowerPoint 프레젠테이션", ".pptx"), ("JPG 이미지", ".jpg"), ("PNG 이미지", ".png"), ("텍스트", ".txt")))  # Formats available in Save as
TIPS = {3: "3초", 5: "5초", 7: "7초", 0: "표시 안 함"}  # Notice display duration


class Notice(QFrame):
    """Notice floating at the top center of the document. Doesn't push the document down."""

    def __init__(self):
        super().__init__(objectName="note")
        self.over = None  # Document view to show this notice over
        shade = QGraphicsDropShadowEffect(self, blurRadius=18, offset=QPointF(0, 3))
        shade.setColor(QColor(20, 32, 48, 60))
        self.setGraphicsEffect(shade)
        self.timer = QTimer(self, singleShot=True, interval=3000, timeout=self._leave)

    def stay(self, brief):
        """With brief, it disappears after a moment. Notices that mustn't be missed stay until closed."""
        self.timer.start() if brief else self.timer.stop()

    def _leave(self):
        """Doesn't disappear while the mouse is over it or another program is in use."""
        if self.underMouse() or not self.isActiveWindow() or self.isAncestorOf(QApplication.focusWidget() or self.window()):
            return self.timer.start()
        self.hide()

    def settle(self):
        """Long text wraps to fit inside the document view."""
        if self.over is None or self.isHidden():
            return
        room, text = self.over.width() - 40, self.findChild(QLabel)
        text.setWordWrap(False)
        self.layout().activate()
        w = self.sizeHint().width()
        if w > room:
            text.setWordWrap(True)
            self.layout().activate()
            w = max(room, self.minimumSizeHint().width())
        h = self.layout().totalHeightForWidth(w) if text.wordWrap() else self.sizeHint().height()
        self.setGeometry(self.over.x() + (self.over.width() - w) // 2, self.over.y() + 12, w, h)
        self.raise_()

    def eventFilter(self, w, e):
        if e.type() in (QEvent.Resize, QEvent.Move):
            self.settle()
        return False


class Picks(QFrame):
    """Tools floating above text selected by dragging. acts is a function returning a list of (name, icon, action)."""

    def __init__(self, view, acts):
        super().__init__(view.viewport(), objectName="picks")
        self.view, self.acts = view, acts
        self.lay = QHBoxLayout(self)
        self.lay.setContentsMargins(4, 4, 4, 4)
        self.lay.setSpacing(1)
        self.hide()
        view.marked.connect(self.offer)
        view.viewport().installEventFilter(self)
        view.verticalScrollBar().valueChanged.connect(self.hide)
        view.horizontalScrollBar().valueChanged.connect(self.hide)

    def offer(self):
        """Shows it above the first line of the selected text. If there is no room above, below the last line."""
        v = self.view
        if not v.sel or v.mode != "select" or not v.selected_text().strip():
            return self.hide()
        self.fill()
        n, rects = v.selected_rects()
        seen, room = [v.view_rect(n, r) for r in rects], v.viewport().rect()
        first, last = seen[0], seen[-1]
        x = (min(r.left() for r in seen) + max(r.right() for r in seen) - self.width()) / 2
        y = first.top() - self.height() - 8
        if y < 4:
            y = min(last.bottom() + 8, room.height() - self.height() - 4)
        self.move(int(max(4, min(x, room.width() - self.width() - 4))), int(max(4, y)))
        self.show()
        self.raise_()

    def fill(self):
        """Makes new buttons for each action."""
        while self.lay.count():
            self.lay.takeAt(0).widget().deleteLater()
        for t, ic, fn in self.acts():
            b = Tool(text=t, toolTip=t, focusPolicy=Qt.NoFocus)
            b.setIcon(theme.icon(ic, theme.ON_INVERSE))
            b.setIconSize(QSize(18, 18))
            b.setAccessibleName(t)
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda *_, fn=fn: (self.hide(), fn()))
            self.lay.addWidget(b)
        self.adjustSize()

    def eventFilter(self, w, e):
        if self.isVisible() and (e.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick, QEvent.Wheel, QEvent.Resize) or e.type() == QEvent.Paint and (not self.view.sel or self.view.mode != "select")):
            QTimer.singleShot(0, self.hide) if e.type() == QEvent.Paint else self.hide()
        return False


SHAPES = {"wide": dict(side=True, panel=False, two=False, cover=False, single=False, fit="width", fit1="page", fit2="page"),
          "tall": dict(side=False, panel=False, two=False, cover=False, single=False, fit="width", fit1="page", fit2="page")}  # Initial state for wide and tall windows


def _asks_again(fn):
    """If it ends without saving, restores what was answered "Don't apply", so it is asked again at the next save or close."""
    @functools.wraps(fn)
    def run(self, *a, **k):
        d = self.doc
        was, saved = d and d.asked, d and d.saved
        self.deep += 1  # Don't delete the dialog temporarily closed while asking
        try:
            return fn(self, *a, **k)
        finally:
            self.deep -= 1
            if d and d.saved is saved:
                d.asked = was
    return run


class MainWindow(Framed, QMainWindow):
    many = True  # Whether several documents open as tabs. The tutorial opens only one
    deep = 0  # Depth of _safe called again inside _safe. Keeps a dialog the outer work is using from being deleted
    TOOLS = [("select", "선택", "V"), ("body", "본문 편집", "D"), ("text", "텍스트", "T"), ("image", "이미지", "I"), ("pen", "펜", "P"), ("marker", "형광펜", "H"), ("erase", "지우기", "E"), ("mask", "가리기", "M"), ("mosaic", "모자이크", "B"), ("snip", "부분 캡처", "Ctrl+Shift+C"), ("drop", "스포이드", "C")]

    def __init__(self, opening=False):
        """opening is whether a file is opened right at startup. If so, the start screen isn't built, so the document appears sooner."""
        super().__init__()
        self.unframe()
        self.opening, self.unread = opening, set()  # unread is files that failed to open while opening the next file in the folder
        self.store, self.vault, self.doc, self.docs = library.Settings(), library.Vault(), None, []  # docs are the documents in tabs and doc the one being viewed. None while viewing the start screen
        theme.apply(QApplication.instance(), self.store.get("mode", "system"), self.store.get("tone", ""))  # Colors must be set before widgets are made so icons aren't drawn twice
        self.normal = None  # Size and position when not maximized. In a window without a title bar, Qt remembers them off by the frame thickness
        back = self.restoreGeometry(QByteArray.fromBase64(self.store.get("window", "").encode()))  # Size and position at last close
        if back and self.isMaximized() and isinstance(r := self.store.get("normal"), list) and len(r) == 4 and all(isinstance(k, int) for k in r):
            self._put(QRect(*r))
        if not back:
            self.resize(1320, 916)
        if not self.isMaximized():
            theme.fit(self, self.width(), self.height())
        area = self.screen().availableGeometry()
        n, self.seat = _seat()
        if back and n and not self.isMaximized():  # Move down and right so it doesn't exactly cover an already open window. If it goes off screen, send it to the top left
            r = self.geometry().translated(30 * n, 30 * n)
            if not area.contains(r):  # For a window nearly filling the screen, shrink if needed so the title bar of the window in front shows
                r.moveTopLeft(area.topLeft() + QPoint(8, 31) + QPoint(30, 30) * (n % 5))
                r = r.intersected(area.adjusted(0, 0, -8, -8))
            self.setGeometry(r)
        self.there = There(self)
        if not opening:  # If answers arrive while the start screen is being built, missing files don't flash up and vanish
            self.there.look(self.store.get("recent", []))
        self.setMinimumSize(min(940, area.width() - 16), min(500, area.height() - 48))
        self.born = self.geometry(), self.isMaximized()
        self.shape_now = self._shape()
        self.shape_timer = QTimer(self, singleShot=True, interval=250, timeout=self._reshape)
        self.place_timer = QTimer(self, singleShot=True, interval=QApplication.doubleClickInterval(), timeout=lambda: self._place_panel(self._busy()))
        self.setAcceptDrops(True)
        self.view = PdfView(self.vault, self.store)
        self.view.lift = self._lift_lit
        v = self.view
        v.two, v.cover, v.single = self.laid("two"), self.laid("cover"), self.laid("single")
        v.noted.connect(self._noted)
        v.read.connect(self._read_memo)
        v.cropped.connect(lambda: self._safe(self.crop_pages))
        v.framed.connect(self._framed)
        v.snipped.connect(self._snipped)
        v.followed.connect(lambda to: self._safe(lambda: self.follow_link(to)))
        v.retraced.connect(lambda back: self._safe(lambda: self.retrace(back)))
        v.changed.connect(self._changed)
        v.traced.connect(self._can_undo)
        v.picked.connect(self._panel)
        v.live.connect(self._live)
        v.paged.connect(self._paged)
        v.zoomed.connect(self._zoomed)
        v.edit_line.connect(self._edit_line)
        v.blank_drawn.connect(self._new_blank)
        v.said.connect(self._said)
        v.dropped.connect(self._dropped)
        v.author = str(self.store.get("note_author", ""))[:40]
        v.used_tool.connect(lambda: self.tool("select"))
        v.menu.connect(self._context)
        v.colored.connect(self._copy_color)
        v.brushed.connect(self._brushed)
        v.filled.connect(self._filled_here)
        v.covered.connect(self._covered)
        v.spotted.connect(self._spotted)
        v.on_paper.connect(lambda n, pt, more: self._safe(lambda: _here.pagepic.pick(self, n, pt, more), True))
        v.put_pic.connect(lambda s, box, deg: _here.pagepic.move(self, s, box, deg))
        v.wrote.connect(lambda: self._safe(lambda: None))
        self.show_window, self.shown, self.showing = None, {}, None  # Full screen, the current page number for each page shown there, and the content shown there
        self.snip_bar = None  # Tools floating over the rectangle dragged in area copy
        self.shape_bar = None  # Tools floating over the selected shape. Made on first selection
        self.fresh_note = None  # Note just inserted or taken out of the file. Cleared when the panel is built
        self.hits, self.hit, self.found, self.found_in, self.search_open, self.thumb_queue = [], -1, [], None, None, []
        self.ticks, self.tint, self.tinted = {}, None, None  # Selection state of personal information results, where to put 'Change the color of the area just covered' and what it shows now
        self.drawn = {}  # Items per page as drawn on the list thumbnails
        self.numbered = 0  # Page last shown in the page number field
        self.toured = 0  # Time the tutorial was last opened
        self.todo, self.still = None, False  # Page content edit not yet applied, and whether to keep the page list selection as is
        self._top()
        self._menus()
        self._build()
        self.toast_timer = QTimer(self, singleShot=True, interval=6000, timeout=lambda: self.toast.hide())
        self.thumb_timer = QTimer(self, singleShot=True, interval=0, timeout=self._thumb)
        self.thumb_base = OrderedDict()  # Page pictures for the list. If only items change, the page isn't redrawn
        self.scan_at, self.scan_timer = None, QTimer(self, singleShot=True, interval=30, timeout=self._seek_scan)  # (document, page) to check for being a scan
        self.choose_timer = QTimer(self, singleShot=True, interval=30, timeout=self._selected)
        self.show_timer = QTimer(self, singleShot=True, interval=200, timeout=self._reshow)
        self.form_drafts, self.form_saved = {}, {}  # Unfinished and saved content from the new document window
        self.keep_timer = QTimer(self, interval=3000, timeout=self._keep)
        self.keep_timer.timeout.connect(self._give_back)
        self.keep_timer.start()
        app = QApplication.instance()
        app.styleHints().colorSchemeChanged.connect(self._system_mode)
        self._refresh()

    # ----- Frame -----
    def _menus(self):
        self.acts = need = {}

        def add(menu, key, text, fn, short=None, doc=True, keep=False):
            """doc is whether the menu needs a document; keep is whether it leaves the document alone, so text being typed is kept."""
            a = QAction(text, self)
            a.triggered.connect(lambda *_: (finish_word(), (key in ("undo", "redo") or self._let_drop()) and self._safe(fn, keep)))  # Undo during a drag reverts what was being dragged too
            if short:
                a.setShortcut(QKeySequence(short))
            a.setProperty("doc", doc)
            menu.addAction(a)
            need[key] = a
            return a
        for i in range(9):
            QShortcut(QKeySequence(f"Alt+{i + 1}"), self, lambda i=i: self._safe(lambda: self.nth_image(i)))
        bar = self.menuBar()
        m = bar.addMenu("파일")
        add(m, "open", "열기", self.open_dialog, "Ctrl+O", False)
        add(m, "new", "새 문서 만들기", self.new_document, "Ctrl+N", False)
        self.recent_menu = m.addMenu("최근 문서")
        self.recent_menu.aboutToShow.connect(self._recent_menu)
        add(m, "last", "이전 문서 다시 열기", self.open_last, "Ctrl+Shift+T", False)
        add(m, "window", "새 창", new_window, "Ctrl+Shift+N", False, True)
        m.addSeparator()
        add(m, "next_file", "폴더의 다음 파일 열기", lambda: self.open_beside(1), "Ctrl+Shift+Right")
        add(m, "prev_file", "폴더의 이전 파일 열기", lambda: self.open_beside(-1), "Ctrl+Shift+Left")
        m.addSeparator()
        add(m, "save", "저장", self.save, "Ctrl+S")
        add(m, "save_as", "다른 이름으로 저장", self.save_as, "Ctrl+Shift+S")
        add(m, "copy_file", "파일 복사", self.copy_file)
        add(m, "recover", "저장하지 않은 작업 복구", self.recover, None, False)
        m.addSeparator()
        add(m, "print", "인쇄", self.print_doc, "Ctrl+P")
        m.addSeparator()
        add(m, "password", "암호 설정", self.password)
        add(m, "meta", "문서 속성", self.meta)
        m.addSeparator()
        add(m, "close", "문서 닫기", self.close_doc, "Ctrl+W")
        add(m, "quit", "종료", self.close, None, False)
        m = bar.addMenu("편집")
        add(m, "undo", "실행 취소", self.undo, "Ctrl+Z")
        add(m, "redo", "다시 실행", self.redo, "Ctrl+Y")
        m.addSeparator()
        add(m, "copy", "복사", self.copy, "Ctrl+C")
        add(m, "paste", "붙여넣기", self.paste, "Ctrl+V")
        add(m, "delete", "삭제", self.delete, "Delete").setAutoRepeat(False)  # Holding the key deletes only one page
        add(m, "snip", "부분 캡처", lambda: self.tool("snip"), "Ctrl+Shift+C")
        m.addSeparator()
        add(m, "body", "본문 편집\tD", lambda: self.press_tool("body"))
        add(m, "brush", "서식 복사", self.copy_style)
        add(m, "print_pic", "문서의 이미지 편집", lambda: (self.tool("select"), _here.pagepic.first(self)))
        add(m, "find", "찾기 및 바꾸기", self.open_find, "Ctrl+F")
        m.addSeparator()
        add(m, "put_erase", "지우기\tE", lambda: self.tool("erase"))
        add(m, "put_mask", "가리기\tM", lambda: self.tool("mask"))
        add(m, "put_mosaic", "모자이크\tB", lambda: self.tool("mosaic"))
        m = bar.addMenu("삽입")  # Same tools as the toolbar. Single-letter shortcuts are only written beside the name so they aren't intercepted while typing text
        add(m, "put_text", "텍스트\tT", lambda: self.tool("text"))
        add(m, "put_image", "도장 또는 이미지\tI", lambda: self.tool("image"))
        add(m, "make_stamp", "도장 만들기", self.make_stamp)
        add(m, "draw_sign", "서명 그리기", self.draw_sign)
        add(m, "seam", "간인 찍기", self.seam)
        m.addSeparator()
        add(m, "put_marker", "형광펜\tH", lambda: self.tool("marker"))
        add(m, "put_under", "밑줄\tU", lambda: self.strike("under"))
        add(m, "put_strike", "취소선\tS", lambda: self.strike("strike"))
        add(m, "put_note", "메모\tN", lambda: self.press_tool("note"))
        m.addSeparator()
        add(m, "put_pen", "펜\tP", lambda: self.draw(""))
        add(m, "put_shape", "도형", lambda: self.draw(self.view.pen["shape"]))
        for k, t, key in SIGNS:
            add(m, "sign_" + k, f"{t} 표시\t{key}", lambda k=k: self.put_sign(k))
        m = bar.addMenu("페이지")
        add(m, "rot_r", "오른쪽으로 회전", lambda: self.turn_pages(90))
        add(m, "rot_l", "왼쪽으로 회전", lambda: self.turn_pages(-90))
        add(m, "copy_page", "선택한 페이지 복제", self.copy_pages, "Ctrl+D").setAutoRepeat(False)
        add(m, "del_page", "선택한 페이지 삭제", self.delete_pages)
        add(m, "extract", "선택한 페이지 추출", self.extract)
        m.addSeparator()
        add(m, "blank_page", "빈 페이지 삽입", self.blank_page)
        add(m, "insert", "파일 삽입", self.insert_file)
        add(m, "front", "표지 삽입", self.insert_cover)
        add(m, "swap_page", "다른 파일의 페이지로 바꾸기", self.swap_pages)
        m.addSeparator()
        add(m, "desk", "페이지 분할 및 병합", self.desk, "Ctrl+M", False)
        add(m, "merge", "파일 병합", self.merge, None, False)
        m.addSeparator()
        add(m, "crop", "페이지 자르기", lambda: self.press_tool("crop"))
        add(m, "halve", "펼친 페이지를 반으로 나누기", self.halve)
        add(m, "fit_size", "페이지 크기 맞추기", self.fit_size)
        add(m, "del_blank", "빈 페이지 삭제", self.drop_blanks)
        m.addSeparator()
        add(m, "number", "페이지 번호 삽입", self.number)
        add(m, "header", "머리글 및 바닥글 삽입", self.header)
        add(m, "watermark", "워터마크 삽입", self.watermark)
        m.addSeparator()
        add(m, "straight", "스캔 기울기 보정", self.straighten)
        add(m, "clean", "스캔 화질 보정", self.clean_scan)
        m = bar.addMenu("도구")
        add(m, "ocr", "텍스트 인식(OCR)", self.read_scan)
        m.addSeparator()
        add(m, "fill", "입력란 채우기", self.fill_panel, "Ctrl+B")
        add(m, "mine", "양식으로 저장", self.save_form)
        add(m, "fillable", "입력 가능한 PDF로 저장", self.save_fillable)
        add(m, "flatten", "입력 내용과 주석을 페이지에 고정", self.flatten)
        m.addSeparator()
        add(m, "private", "개인정보 검색 및 가리기", self.find_private)
        add(m, "hidden", "숨은 정보 제거", self.clean_hidden)
        m.addSeparator()
        add(m, "measure", "길이·넓이 측정", lambda: self.press_tool("measure"))
        add(m, "drop", "스포이드\tC", lambda: self.tool("drop"))
        add(m, "compare", "PDF 텍스트 비교", self.compare)
        m.addSeparator()
        add(m, "folder", "폴더 내 검색", self.folder_search, "Ctrl+Shift+F", False, True)
        add(m, "macro", "일괄 작업", self.macros, None, False)
        add(m, "mini", "요랑이 PDF 도구 열기", lambda: new_window("--tools"), None, False, True)
        m = bar.addMenu("내보내기")
        add(m, "word", "Word로 저장", self.to_word)
        add(m, "ppt", "PowerPoint로 저장", lambda: self.slides())
        add(m, "txt", "텍스트로 저장", lambda: self.export_text("txt"))
        add(m, "tables", "표를 Excel로 내보내기", self.tables)
        add(m, "text", "텍스트 추출", self.show_text)
        m.addSeparator()
        add(m, "images", "페이지를 이미지로 저장", self.images)
        add(m, "photos", "문서 내 이미지 저장", self.photos)
        m.addSeparator()
        add(m, "compress", "PDF 압축", self.compress)
        add(m, "scanned", "스캔한 것처럼 저장", self.save_scanned)
        m = bar.addMenu("보기")
        add(m, "show", "전체 화면 보기", self.present, "F11")
        add(m, "show_first", "첫 페이지부터 전체 화면 보기", lambda: self.present(True), "F5")
        add(m, "laser", "레이저 포인터\tL", lambda: self.press_tool("laser"))
        m.addSeparator()
        add(m, "fit_w", "너비에 맞추기", lambda: self.fit("width"), "Ctrl+0")
        add(m, "fit_p", "페이지에 맞추기", lambda: self.fit("page"), "Ctrl+9")
        add(m, "real", "실제 크기로 보기", lambda: self.view.set_zoom(1), "Ctrl+1")
        add(m, "zoom_in", "확대", lambda: self.view.set_zoom(self.view.zoom * 1.15), "Ctrl+=")
        add(m, "zoom_out", "축소", lambda: self.view.set_zoom(self.view.zoom / 1.15), "Ctrl+-")
        m.addSeparator()
        a = add(m, "single", "한 페이지씩 넘겨 보기", lambda: self.two_pages(single=self.acts["single"].isChecked()), "Ctrl+3")
        a.setCheckable(True)
        a.setChecked(self.view.single)
        a = add(m, "two", "두 페이지 보기", lambda: self.two_pages(), "Ctrl+2")
        a.setCheckable(True)
        a.setChecked(self.view.two)
        a = add(m, "cover", "두 페이지 보기에서 표지만 따로 표시", lambda: self.two_pages(cover=self.acts["cover"].isChecked()))
        a.setCheckable(True)
        a.setChecked(self.view.cover)
        m.addSeparator()
        add(m, "hand", "손 도구\t스페이스바+드래그", lambda: self.press_tool("hand"))
        add(m, "back", "이전 위치로 이동", self.retrace, "Alt+Left")
        add(m, "ahead", "다음 위치로 이동", lambda: self.retrace(False), "Alt+Right")
        m.addSeparator()
        for k, t, key in (("side", "페이지 목록 표시", "F4"), ("panel", "작업 패널 표시", "F6")):
            a = add(m, "show_" + k, t, lambda k=k: self._show_part(k), key)
            a.setCheckable(True)
            a.setChecked(self.laid(k))
        a = add(m, "blanks", "입력란 항상 표시", self.toggle_blanks)
        a.setCheckable(True)
        a.setChecked(self.store.get("always_blanks", False))
        self.view.show_blanks = a.isChecked()
        m.addSeparator()
        sub, group = m.addMenu("화면 모드"), QActionGroup(self)
        for k, t in theme.MODES.items():
            a = add(sub, "mode_" + k, t, lambda k=k: self.screen_mode(k), None, False, True)
            a.setCheckable(True)
            a.setChecked(self.store.get("mode", "system") == k)
            group.addAction(a)
        a = add(m, "night", "문서도 어둡게 보기", self._night, None, False, True)
        a.setCheckable(True)
        a.setChecked(self.store.get("night", False))
        self._night()
        sub, self.tones = m.addMenu("강조색"), QActionGroup(self)
        now = self.store.get("tone", "")
        for k, (t, c) in theme.TONES.items():
            a = add(sub, "tone_" + k, t, lambda c=c: self.pick_tone(c), None, False, True)
            pm = QPixmap(14, 14)
            pm.fill(QColor(c or theme.LIGHT["FILL"]))
            a.setIcon(QIcon(pm))
            a.setCheckable(True)
            a.setChecked(now == c)
            self.tones.addAction(a)
        sub.addSeparator()
        a = add(sub, "tone_own", "색 직접 선택", self.own_tone, None, False, True)
        a.setCheckable(True)
        a.setChecked(all(now != c for _, c in theme.TONES.values()))
        self.tones.addAction(a)
        m = bar.addMenu("설정")
        add(m, "profile", "자동 입력 정보 관리", lambda: _here.Profile(self, self.vault).exec(), None, False, True)
        m.addSeparator()
        add(m, "default", "기본 PDF 프로그램으로 설정", self.set_default, None, False, True)
        a = add(m, "openwith", "연결 프로그램에 표시", self.open_with, None, False, True)
        a.setCheckable(True)
        a.setChecked(self.store.get("openwith", True))
        add(m, "sendto", "Windows '보내기' 메뉴에 추가", lambda: self.shortcut("SendTo"), None, False, True)
        add(m, "shortcut", "바탕 화면에 바로 가기 만들기", self.shortcut, None, False, True)
        m.addSeparator()
        sub, group = m.addMenu("언어 (Language)"), QActionGroup(self)
        for k, t in lang.NAMES.items():
            a = add(sub, "lang_" + k, t, lambda k=k: self.pick_language(k), None, False, True)
            a.setCheckable(True)
            a.setChecked(lang.now == k)
            group.addAction(a)
        if lang.now == "en":
            sub, group = m.addMenu("길이 단위"), QActionGroup(self)
            for k, t in (("in", "인치"), ("mm", "밀리미터")):
                a = add(sub, "unit_" + k, t, lambda k=k: self.pick_unit(k), None, False, True)
                a.setCheckable(True)
                a.setChecked(lang.inches() == (k == "in"))
                group.addAction(a)
        sub, group = m.addMenu("안내 표시 시간"), QActionGroup(self)
        for k, t in TIPS.items():
            a = add(sub, f"tips_{k}", t, lambda k=k: self.tip_time(k), None, False, True)
            a.setCheckable(True)
            a.setChecked(self.tips() == k)
            group.addAction(a)
        m.addSeparator()
        add(m, "tour", "튜토리얼", self.tutorial, None, False, True)
        add(m, "help", "단축키 및 도움말", self.help, "F1", False, True)
        add(m, "palette", "기능 찾기", self.palette, "Ctrl+K", False, True)
        m.addSeparator()
        add(m, "update", "업데이트 확인", self.update_page, None, False, True)
        add(m, "about", "프로그램 정보", self.about, None, False, True)
        if not lang.korean():  # Forms, the tutorial and the details typed into forms exist only in Korean
            for k in ("new", "mine", "profile", "tour"):
                need[k].setVisible(False)
        for a in bar.actions():
            a.menu().aboutToShow.connect(self._settle)
            a.menu().aboutToShow.connect(self._count_pages)

    def _tb(self, text, ic, fn, tip="", check=False):
        b = Tool()
        b.setText(text)
        big = check or bool(text)  # Among named tools, non-toggle ones must be drawn at the same size too so the names line up in height
        b.setProperty("plate", big)
        theme.put_icon(b, ic)
        b.setIconSize(QSize(30, 30) if big else QSize(20, 20))
        b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon if text else Qt.ToolButtonIconOnly)
        b.setCheckable(check)
        b.setToolTip(tip or text)
        b.setAccessibleName(tip or text)
        b.setCursor(Qt.PointingHandCursor)
        b.clicked.connect(lambda *_: (finish_word(), self._safe(fn)))
        return b

    def _top(self):
        """Tabs on the top row of the window and the menu below."""
        top, self.strip, self.menu_bar = QWidget(), Strip(self), QMenuBar()
        lay = QVBoxLayout(top)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.strip)
        lay.addWidget(self.menu_bar)
        self.setMenuWidget(top)
        s = self.strip
        s.picked.connect(lambda d: self._safe(lambda: self.see(d)))
        s.shut.connect(lambda d: self._safe(lambda: self.close_tab(d)))
        s.rest.connect(lambda d: self._safe(lambda: self.close_others(d)))
        s.wanted.connect(lambda: self._safe(self.open_dialog))
        s.files.connect(lambda d: show_file(str(d.out or d.file)))
        s.moved.connect(lambda docs: setattr(self, "docs", docs))
        for keys, by in (("Ctrl+Tab", 1), ("Ctrl+Shift+Tab", -1)):
            QShortcut(QKeySequence(keys), self, lambda by=by: s.step(by))
        s.show_docs([], None)

    def menuBar(self):
        return self.menu_bar

    def _build(self):
        bar = QFrame(objectName="bar")
        self.tool_btns, group = {}, QButtonGroup(self)
        first = [self._tb("열기", "open", self.open_dialog, "열기 (Ctrl+O)"), *([self._tb("새 문서", "new", self.new_document, "새 문서 만들기 (Ctrl+N)")] if lang.korean() else [])]
        for k, t, key in self.TOOLS:
            b = self._tb(t, k, lambda k=k: self.press_tool(k), f"{t} ({key})", True)
            group.addButton(b)
            b.mouseDoubleClickEvent = lambda e: e.accept()  # Keep a double-click from turning it on and straight off
            self.tool_btns[k] = b
        row_of_tools = list(self.tool_btns.values())
        self.laser_btn = self._tb("레이저", "laser", lambda: self.press_tool("laser"), "레이저 포인터 (L)", True)
        group.addButton(self.laser_btn)
        self.laser_btn.mouseDoubleClickEvent = lambda e: e.accept()
        self.tool_btns["laser"] = self.laser_btn
        self.fill_btn = self._tb("입력란", "fill", self.toggle_fill, "입력란 채우기 (Ctrl+B)", True)
        self.sign_btn = self._tb("체크", "check", lambda: self.put_sign(self.view.sign["kind"] if self.view.mode == "sign" else "V"), "체크 표시 (K)", True)
        group.addButton(self.sign_btn)
        self.sign_btn.mouseDoubleClickEvent = lambda e: e.accept()
        self.tool_btns["sign"] = self.sign_btn
        self.undo_btn, self.redo_btn = self._tb("실행 취소", "undo", self.undo, "실행 취소 (Ctrl+Z)"), self._tb("다시 실행", "redo", self.redo, "다시 실행 (Ctrl+Y)")
        self.zoom = Tool(text="100%", toolTip="배율 선택")
        self.zoom.setAccessibleName("배율 선택")
        self.zoom.setFixedWidth(50)
        scales = QMenu(self.zoom)
        scales.addActions([self.acts["fit_w"], self.acts["fit_p"]])
        scales.addSeparator()
        for n in (50, 75, 100, 125, 150, 200, 300):
            scales.addAction(f"{n}%", lambda n=n: self.view.set_zoom(n / 100))
        self.zoom.setMenu(scales)
        self.zoom.setPopupMode(QToolButton.InstantPopup)
        self.page_no, self.page_total = QLineEdit(alignment=Qt.AlignRight), label("/ 0")
        self.reached = False  # Whether a mouse click has just put the cursor in the page number field
        self.page_no.setFixedWidth(46)
        self.page_no.returnPressed.connect(self._go_page)
        self.page_no.focusOutEvent = self._left_number
        self.page_no.focusInEvent, self.page_no.mousePressEvent = self._reach_number, self._pick_number
        self.page_no.setAccessibleName("페이지 번호")
        self.page_no.setToolTip("이동할 페이지 번호를 입력한 뒤 Enter를 누르세요")
        self.steps = [self._tb("", "left", lambda: self.turn(lambda: self.view.step(-1)), "이전 페이지"), self._tb("", "right", lambda: self.turn(lambda: self.view.step(1)), "다음 페이지")]
        paging = row(self.steps[0], self.page_no, self.page_total, self.steps[1], gap=4)
        # The two buttons alternate. To page two at a time, turn both on from the menu
        self.one_btn = self._tb("", "one", lambda: self.two_pages(False, single=self.one_btn.isChecked()), "한 페이지씩 넘겨 보기 (Ctrl+3)", True)
        self.two_btn = self._tb("", "two", lambda: self.two_pages(self.two_btn.isChecked(), single=False), "두 페이지 보기 (Ctrl+2)", True)
        self._show_laid()
        self.full_btn = self._tb("전체 화면", "full", self.present, "전체 화면 보기 (F11)")
        self.minus_btn, self.plus_btn = self._tb("", "minus", lambda: self.view.set_zoom(self.view.zoom / 1.15), "축소"), self._tb("", "plus", lambda: self.view.set_zoom(self.view.zoom * 1.15), "확대")
        self.zooms = [self.one_btn, self.two_btn, self.minus_btn, self.zoom, self.plus_btn]
        self.print_btn, self.save_btn = self._tb("인쇄", "print", self.print_doc, "인쇄 (Ctrl+P)"), self._tb("저장", "save", self.save, "저장 (Ctrl+S)")
        more = QMenu(self.save_btn)
        more.addActions([self.acts["save"], self.acts["save_as"]])
        self.save_btn.setMenu(more)
        self.save_btn.setPopupMode(QToolButton.MenuButtonPopup)

        def gap():
            g = QFrame(objectName="gap")
            g.setFixedSize(1, 22)
            return g
        T = self.tool_btns
        self.gaps = [gap() for _ in range(5)]
        lay = row(*first, self.gaps[0], T["select"], T["body"], T["text"], T["image"], self.fill_btn, self.sign_btn, self.gaps[1], T["pen"], T["marker"], T["erase"], T["mask"], T["mosaic"], T["snip"], T["drop"], self.gaps[2],
                  self.undo_btn, self.redo_btn, None, paging, None, *self.zooms, self.gaps[3], self.laser_btn, self.full_btn, self.gaps[4], self.print_btn, self.save_btn, gap=2)
        lay.setContentsMargins(10, 4, 10, 4)
        bar.setLayout(lay)
        bar.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)  # Don't let named tools keep the window from narrowing. When narrow, _fit_bar hides the names
        self.bar, self.first = bar, first
        self.named = [*first, *row_of_tools, self.fill_btn, self.sign_btn, self.undo_btn, self.redo_btn, self.laser_btn, self.full_btn, self.print_btn, self.save_btn]
        for b in self.named:
            b.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        self.doc_btns = [*row_of_tools, self.fill_btn, self.sign_btn, *self.steps, self.page_no, *self.zooms, self.laser_btn, self.full_btn, self.print_btn, self.save_btn]

        self.note = Notice()
        self.note.timer.setInterval((self.tips() or 3) * 1000)
        self.note_text = label("", wrap=False)
        self.note_btn = button("", lambda: self._safe(self.note_fn), "main")
        shut = self._tb("", "x", self.note.hide, "닫기")
        shut.setObjectName("onnote")
        theme.put_icon(shut, "x")
        nl = row(self.note_text, self.note_btn, shut, gap=10)
        nl.setStretch(0, 1)
        nl.setContentsMargins(16, 6, 8, 6)
        self.note.setLayout(nl)
        self.note.hide()
        for b in self.note.findChildren(QAbstractButton):
            b.clicked.connect(self._to_page)

        self.findbar = QFrame(objectName="bar")
        self.fq, self.fr = QLineEdit(placeholderText="찾을 내용"), QLineEdit(placeholderText="바꿀 내용")
        for w, least, most in (self.fq, 110, 210), (self.fr, 90, 180):  # They give way first in a narrow window
            w.setMinimumWidth(least)
            w.setMaximumWidth(most)
            w.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.fq.returnPressed.connect(lambda: self._safe(self.find_next))
        self.fq.textEdited.connect(lambda *_: setattr(self, "hits", []))
        self.fcount, self.hit_list = label("", "sub"), None
        self.list_btn = button("결과 목록", lambda: self._safe(self.list_hits), tip="검색 결과를 앞뒤 내용과 함께 표시합니다")
        self.list_btn.setCheckable(True)
        fl = row(self.fq, button("이전", lambda: self._safe(lambda: self.find_next(-1))), button("다음", lambda: self._safe(self.find_next)), self.list_btn, self.fcount, gap_w(14), self.fr,
                 button("바꾸고 다음 찾기", lambda: self._safe(self.replace_one)), button("모두 바꾸기", lambda: self._safe(self.replace_all)), gap_w(14),
                 button("모두 가리기", lambda: self._safe(lambda: _here.cover.every_hit(self)), tip="문서 전체의 검색 결과를 모두 가립니다"), None,
                 button("닫기", self.close_find))
        fl.setContentsMargins(12, 7, 12, 7)
        self.findbar.setLayout(fl)
        self.findbar.hide()
        for b in self.findbar.findChildren(QAbstractButton):
            b.installEventFilter(self)

        side = QFrame(objectName="side")
        side.setFixedWidth(178)
        self.thumbs = QListWidget(objectName="thumbs")
        t = self.thumbs
        t.setViewMode(QListWidget.IconMode)
        t.setFlow(QListWidget.TopToBottom)
        t.setWrapping(False)
        t.setIconSize(QSize(118, 150))
        t.setGridSize(QSize(156, 184))
        t.setMovement(QListWidget.Snap)
        t.setDragDropMode(QAbstractItemView.InternalMove)
        t.setDefaultDropAction(Qt.MoveAction)
        t.setSelectionMode(QAbstractItemView.ExtendedSelection)
        t.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        t.setContextMenuPolicy(Qt.CustomContextMenu)
        t.customContextMenuRequested.connect(self._page_menu)
        t.itemClicked.connect(self._chosen)
        t.itemSelectionChanged.connect(self._selected)
        t.currentRowChanged.connect(self._selected)  # When extending with Shift and arrows, the reference row changes after the selection does
        t.setDropIndicatorShown(False)  # pagelist shows the drop position with a line
        t.mousePressEvent, t.keyPressEvent = self._thumb_press, self._thumb_key
        self.drops = None
        t.dragEnterEvent, t.dragMoveEvent = lambda e: self._thumb_drops().over(e, True), lambda e: self._thumb_drops().over(e)
        t.dragLeaveEvent, t.dropEvent = lambda e: self._thumb_drops().leave(e), lambda e: self._thumb_drops().drop(e)
        t.installEventFilter(self)
        t.setItemDelegate(Chosen(self))
        self.page_btns = [self._tb("", ic, self.acts[k].trigger, tip) for k, ic, tip in (("extract", "extract", "선택한 페이지 추출"), ("rot_l", "turn_l", "왼쪽으로 회전"),
                                                                                         ("rot_r", "turn_r", "오른쪽으로 회전"), ("del_page", "trash", "선택한 페이지 삭제"))]
        self.page_btns[-1].mouseDoubleClickEvent = lambda e: e.accept()  # A double-click deletes only one page
        pl = row(None, *self.page_btns, None, gap=4)
        pl.setContentsMargins(0, 0, 0, 4)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(6, 6, 0, 0)
        sl.setSpacing(0)
        sl.addLayout(pl)
        sl.addWidget(t, 1)
        self.side = side

        self.panel = QFrame(objectName="panel")
        self.panel.setFixedWidth(312)
        self.panel_scroll = QScrollArea(widgetResizable=True)
        self.panel_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        pv = QVBoxLayout(self.panel)
        pv.setContentsMargins(0, 0, 0, 0)
        pv.addWidget(self.panel_scroll)
        self.panel_kind, self.filling = None, False  # filling is whether fields are being filled. It continues even if selecting an item changes the panel

        work = QWidget()
        wl = QHBoxLayout(work)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.setSpacing(0)
        self.folds = {k: Tool(objectName=n) for k, n in (("side", "fold"), ("panel", "foldr"))}
        for k, b in self.folds.items():
            b.setFixedWidth(18)
            b.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
            b.setIconSize(QSize(18, 18))
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda *_, k=k: self._safe(lambda: self._fold(k)))
        for x in (side, self.folds["side"], self.view, self.folds["panel"], self.panel):
            wl.addWidget(x, x is self.view)
        side.setVisible(self.laid("side"))  # Calling this before adding to the window pops up a separate small window that then vanishes
        self.stack = QStackedWidget()
        self.stack.addWidget(QWidget())
        self.stack.addWidget(work)
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(0)
        for w in (bar, self.findbar):
            bl.addWidget(w)
        bl.addWidget(self.stack, 1)
        self.note.setParent(work)
        self.note.over = self.view
        self.view.installEventFilter(self.note)
        self.picks = Picks(self.view, lambda: [(t, ic, lambda f=f: self._safe(f)) for t, ic, f in self._selection_acts()])
        self.setCentralWidget(body)

        self.toast = QFrame(self, objectName="toast")
        self.toast_text, self.toast_btn = label(""), button("", None)
        self.toast_btn.clicked.connect(lambda: self._safe(self.toast_fn))
        self.toast_edit = button("내용 수정", lambda: self._safe(self.new_document))
        self.toast_file = ""
        self.toast_copy = button("파일 복사", lambda: self._safe(lambda: self._put_file(self.toast_file)), tip="메신저나 메일에 붙여넣을 수 있도록 저장된 PDF 파일을 복사합니다")
        tl = row(self.toast_text, self.toast_btn, self.toast_copy, self.toast_edit, gap=12)
        tl.setContentsMargins(16, 10, 10, 10)
        self.toast.setLayout(tl)
        self.toast.hide()
        for b in (self.toast_btn, self.toast_copy, self.toast_edit):
            b.clicked.connect(self._to_page)
        self.toast_fn = self.note_fn = lambda: None

    def _home(self):
        """Start screen before a document is opened."""
        w = _here.Home(self._recents(9),
                 (("파일 열기", "open", lambda: self._safe(self.open_dialog)), ("페이지 분할 및 병합", "split", lambda: self._safe(self.desk)),
                  ("파일 병합", "merge", lambda: self._safe(self.merge)), ("폴더 내 검색", "find", lambda: self._safe(self.folder_search)),
                  ("튜토리얼", "tour", lambda: self._safe(self.tutorial)) if lang.korean() else ("일괄 작업", "copy", lambda: self._safe(self.macros)),
                  *[("요랑이 PDF 도구 열기", "full", lambda: self._safe(lambda: new_window("--tools")))] * (not lang.korean())),
                 lambda p: self._safe(lambda: self.open_path(p)), lambda k: self._safe(lambda: self.new_document(k)), self.store.get("form_used", {}),
                 self.store.get("form_tab", ""), lambda tab: self.store.set("form_tab", tab))
        old = self.stack.widget(0)
        self.stack.insertWidget(0, w)
        self.stack.removeWidget(old)
        old.deleteLater()
        self._look_recents()

    def _recents(self, most):
        """Recent documents [(path, modified time)]. Existence isn't checked here; only those the background check found missing are dropped."""
        self.there.take()
        known = self.there.known
        return [(p, (known.get(p) or (None,))[0]) for p in self.store.get("recent", []) if known.get(p) is not MISSING][:most]

    def _look_recents(self):
        """Checks in the background that recent documents exist and removes missing ones from the screen."""
        def seen(now):
            home, menu = self.stack.widget(0), self.recent_menu
            if hasattr(home, "show_recents"):
                home.show_recents(self._recents(9))
            for a in menu.actions() if menu.isVisible() else ():
                if now.get(a.data()) is MISSING:
                    menu.removeAction(a)
        self.there.look(self.store.get("recent", []), seen)

    def screen_mode(self, mode):
        self.store.set("mode", mode)
        self.acts["mode_" + mode].setChecked(True)
        theme.apply(QApplication.instance(), mode)

    def _night(self):
        """Show pages dark too while in dark mode. Files, prints and copies are not affected."""
        on = self.acts["night"].isChecked()
        self.store.set("night", on)
        self.view.set_night(on)
        if on and not theme.dark and self.isVisible():
            self.say("다크 모드에서 문서가 어둡게 표시됩니다.", "다크 모드로 전환", lambda: self.screen_mode("dark"))

    def tips(self):
        """How many seconds to show notices. 0 means don't show."""
        k = self.store.get("tips", 3)
        return k if type(k) is int and k in TIPS else 3

    def tip_time(self, k):
        """Changes only the duration of notices that disappear on their own. Also applies to ones already showing."""
        self.store.set("tips", k)
        self.acts[f"tips_{k}"].setChecked(True)
        n = self.note
        going = n.timer.isActive()
        if k:
            n.timer.setInterval(k * 1000)  # Ones already counting restart with the new duration
        elif going:
            n.timer.stop()
            n.hide()

    def pick_tone(self, color):
        """Changes the accent color used for buttons and selection marks."""
        self.store.set("tone", color)
        theme.apply(QApplication.instance(), self.store.get("mode", "system"), color)

    def own_tone(self):
        now = self.store.get("tone", "")
        c = QColorDialog.getColor(QColor(now or theme.LIGHT["FILL"]), self, "강조색 선택")
        if c.isValid():
            return self.pick_tone(c.name())
        next((a for k, a in self.acts.items() if k.startswith("tone_") and theme.TONES.get(k[5:], ("", None))[1] == now), self.acts["tone_own"]).setChecked(True)  # On cancel, move the check back to the color in use

    def _system_mode(self, *_):
        if self.store.get("mode", "system") == "system":
            theme.apply(QApplication.instance(), "system")

    def _zoomed(self, z):
        self.zoom.setText(f"{z * 100:.0f}%")

    def _fit_bar(self):
        """In a narrow window, reduces spacing; if still narrow, hides names and then removes buttons, starting with those also available by menu or shortcut."""
        spare = [self.laser_btn, self.tool_btns["snip"], self.tool_btns["drop"], self.undo_btn, self.redo_btn, *self.first, self.one_btn, self.two_btn, self.minus_btn, self.plus_btn, self.full_btn, *self.steps]
        for b in (*spare, *self.gaps):
            b.setVisible(True)
        for tight, named, less in ((0, 2, 0), (1, 2, 0), (1, 1, 0), (0, 0, 0), (1, 0, 0), *((1, 0, k + 1) for k in range(len(spare)))):
            if bool(self.bar.property("tight")) != bool(tight):
                self.bar.setProperty("tight", bool(tight))
                for b in (self.bar, *self.bar.findChildren(QToolButton)):
                    b.style().unpolish(b)
                    b.style().polish(b)
            self.bar.layout().setSpacing(1 if tight else 2)
            for b in self.named:
                known = b in (self.undo_btn, self.redo_btn)  # Buttons recognizable from the picture alone
                b.setToolButtonStyle(Qt.ToolButtonTextUnderIcon if named > known else Qt.ToolButtonIconOnly)
            for b in (*self.named, self.one_btn, self.two_btn):
                b.setIconSize(QSize(26, 26) if tight and not named else QSize(30, 30))
            if less:
                spare[less - 1].hide()
                self.gaps[0].setVisible(any(not b.isHidden() for b in self.first))  # Separator with nothing on its left
            for lay in (*self.bar.findChildren(QHBoxLayout), self.bar.layout()):  # Inner layouts also remember previously measured sizes
                lay.invalidate()
            if self.bar.layout().sizeHint().width() <= self.width():
                break
        self.bar.setFixedHeight(self.bar.layout().sizeHint().height())

    def _show_laid(self):
        """Shows the current view mode on the toolbar and menu."""
        self.one_btn.setChecked(self.view.single)
        self.two_btn.setChecked(self.view.two)
        self.acts["single"].setChecked(self.view.single)

    def two_pages(self, on=None, cover=None, single=None):
        on = self.acts["two"].isChecked() if on is None else on
        self.acts["two"].setChecked(on)
        self.view.set_two(on, cover, single)
        self._show_laid()
        self._keep_laid(two=self.view.two, cover=self.view.cover, single=self.view.single)
        self.view.fit(self.how() == "page")

    def how(self):
        """Fit mode used in the current view. Choices in two-page view and single-page paging are remembered separately."""
        return self.laid(self._fit_kind())

    def _fit_kind(self):
        return "fit2" if self.view.two else "fit1" if self.view.single else "fit"

    # ----- State matched to the window shape -----
    def _shape(self):
        """tall for a tall window. State used on a portrait monitor and a landscape monitor is remembered separately."""
        return "tall" if self.width() < self.height() else "wide"

    def laid(self, k):
        """State used in the current window shape. side and panel are whether the side panels are open, two and cover two-page view, single single-page paging, fit the fit
        mode."""
        old = {"side": "show_side", "panel": "show_panel", "two": "two", "cover": "cover"}.get(k)  # Up to 1.4.0 settings were saved without separating window shapes. Those values carry over to wide windows
        first = self.store.get(old, SHAPES["wide"][k]) if old and old != "show_panel" and self.shape_now == "wide" else SHAPES[self.shape_now][k]
        return self.store.get("layout", {}).get(self.shape_now, {}).get(k, first)

    def _keep_laid(self, **new):
        self.store.change("layout", lambda x: {**x, self.shape_now: {**x.get(self.shape_now, {}), **new}}, {})

    def _reshape(self):
        """When the window shape changes, switches to the state used in that shape."""
        if QApplication.mouseButtons():  # If a resize is in progress, change it after the mouse is released
            return self.shape_timer.start()
        if self._shape() == self.shape_now:
            if self.view.hold_fit:
                self.view.hold_fit = False
                self.view.fit_timer.start()
            return
        self.shape_now = self._shape()
        two, cover, single = self.laid("two"), self.laid("cover"), self.laid("single")
        for k, on in (("show_side", self.laid("side")), ("show_panel", self.laid("panel")), ("two", two), ("cover", cover), ("single", single)):
            self.acts[k].setChecked(on)
        self.two_btn.setChecked(two)
        self.one_btn.setChecked(single)
        self._show_list(self.laid("side"))
        self._place_panel(self._busy())
        self.stack.currentWidget().layout() and self.stack.currentWidget().layout().activate()  # Fit just once to the new width
        v, n, free = self.view, self.view.current(), not self.view.fitted
        z, v.hold_fit = v.zoom, False
        if (two, cover, single) != (v.two, v.cover, v.single):
            v.set_two(two, cover, single)
        if not v.pages:
            return
        v.set_zoom(z) if free else v.fit(self.how() == "page")  # Keep a zoom that was set by hand
        v.go(n)

    def fit(self, how):
        self.view.fit(how == "page")
        self._keep_laid(**{self._fit_kind(): how})

    # ----- common -----
    def _safe(self, fn, keep=False):
        """Keep the window from closing on an error and report what went wrong. With keep, leave the editor open without putting the typed text into the document."""
        self.deep += 1
        try:
            if not keep:
                if not self.view.close_editor():  # The typed text could not be put into the field. The reason was already shown, so stop what we were about to do
                    return self._recheck()
                self.view.finish_move()
                todo, self.todo = self.todo, None  # Page content edits are applied a little late, so finish them before doing anything else
                if todo:
                    todo()
            fn()
        except EditError as e:
            warn(self, str(e))
        except (Exception, SystemExit) as e:
            if library.unread(e):
                return self._unread(e)
            if isinstance(e, PermissionError):
                return warn(self, engine.NOT_SAVED)
            library.log_error(e)
            warn(self, "작업을 완료하지 못했습니다. 원본 파일은 변경되지 않았습니다.")
        finally:
            self.deep -= 1
            if not self.deep:
                self._drop_closed()

    def _drop_closed(self):
        """Delete a closed dialog. If kept, it holds that moment's document content and preview until the program exits, so memory grows with use."""
        for b in self.findChildren(QDialog, options=Qt.FindDirectChildrenOnly):
            if b.isHidden() and b is not self.search_open:
                b.deleteLater()

    def _unread(self, e):
        """A program file could not be read. Write the edits aside right away so they can be recovered at next start even if we exit without saving."""
        library.log_error(e)
        t, saving = e.__traceback__, False
        if self.doc:
            self.doc.broken = True
        while t:
            saving, t = saving or t.tb_frame.f_code is MainWindow._write.__code__, t.tb_next
        safe = self._kept_now()
        warn(self, ("프로그램 파일을 읽을 수 없어 저장하지 못했습니다. " + ("다시 시작하면 편집한 내용을 복구할 수 있습니다." if safe else "복구용 사본도 만들지 못했습니다. 프로그램을 종료하지 말고 다시 저장하세요.")) if saving else "프로그램 파일을 읽을 수 없습니다. 저장한 뒤 다시 시작하세요.")

    def _kept_now(self):
        """Write everything edited so far to the recovery copy, and return True if it was all written."""
        try:
            self.keeper.done()
            self._keep()
            return self.keeper.done() and bool(self.keeper.dir) and (self.keeper.dir / "state.json").exists()
        except Exception as e:
            library.log_error(e)
            return False

    def _lost_ok(self):
        """Keep a recovery copy of a document being closed without saving. If it cannot be kept, ask whether to close anyway."""
        d = self.doc
        return not d or not d.broken or d.settled or self._kept_now() or ask(self, "편집한 내용의 복구본을 만들지 못했습니다. 문서를 닫으면 저장하지 않은 내용이 사라집니다.", "닫기", "취소")

    @property
    def keeper(self):
        """Writes the recovery copy of the document being viewed. Each document has its own."""
        d = self.doc or self
        if d is self and not hasattr(self, "_keeper"):
            self._keeper = recover.Keeper(FZ)
        if d is not self and d.keeper is None:
            d.keeper = recover.Keeper(FZ)
        return d._keeper if d is self else d.keeper

    @keeper.setter
    def keeper(self, v):
        if self.doc:
            self.doc.keeper = v

    @property
    def kept(self):
        return self.doc.kept if self.doc else None

    @kept.setter
    def kept(self, v):
        if self.doc:
            self.doc.kept = v

    def _leave_doc(self, d=None):
        """Delete the recovery copy when closing a document. Keep it if the document could not be saved because a program file could not be read."""
        d = d or self.doc
        if d and d is self.doc and d.broken and not d.settled:
            self._kept_now()
        if d and d.keeper:
            d.keeper.leave() if d.broken and not d.settled else d.keeper.clear()
            d.keeper = d.kept = None

    # ----- tabs -----
    def may_leave(self):
        """Whether another document may be shown, leaving this one as is. Put typed text and anything being dragged into the document; return False if that fails."""
        self._safe(lambda: None)
        return self._let_drop() and self.view.close_editor() and not self.view.editor

    def _park(self):
        """Note the position of the current document and take it off the screen. The document stays in its tab."""
        d = self.doc
        self._end_show()
        self._remember_place()
        if d in self.docs and self.view.doc is d and self.view.pages:
            v = self.view
            there = v.verticalScrollBar().value() if d.to is None else None  # If we have not yet moved to the last viewed page, note only that page
            d.spot = v.current() if d.to is None else d.to, v.zoom, v.fitted, v.horizontalScrollBar().value(), there, v.trail, (v.size(), v.two, v.cover, v.single), len(v.pages)
            d.to = None
        self._keep()

    def see(self, doc):
        """Show a document from a tab. None means the start screen."""
        if doc is self.doc or doc is not None and doc not in self.docs or not self.may_leave():
            return self.strip.show_docs(self.docs, self.doc)
        if doc is not None:
            return self.show_doc(doc)
        self._park()
        self._go_home()

    def _go_home(self):
        self.doc = None
        self.view.load(None)
        self.toast.hide()
        self.note.hide()
        self.close_find()
        self._refresh()

    def close_tab(self, doc):
        """Close a document. If it has unsaved changes, show it and ask. Return True if it was closed."""
        if doc not in self.docs:
            return True
        if doc is not self.doc and doc.settled and not doc.draft:
            self._leave_doc(doc)
            self.docs.remove(doc)
            self.strip.show_docs(self.docs, self.doc)
            return True
        self.see(doc)
        if self.doc is not doc or not self.need_ok():
            return False
        at = self.docs.index(doc)
        self._leave_doc()
        self._end_show()
        self._remember_place()
        self.docs.remove(doc)
        self.doc = None
        rest = self.docs[at:at + 1] or self.docs[-1:]
        self.show_doc(rest[0]) if rest else self._go_home()  # Go to the tab on the right, or the one on the left if there is none
        return True

    def close_others(self, doc):
        for d in [d for d in self.docs if d is not doc]:
            if not self.close_tab(d):
                return
        self.see(doc)

    def _recheck(self):
        """When an action is aborted, restore the already changed marks on menus and tool buttons to the actual state."""
        v, get = self.view, self.store.get
        for k, on in (("two", v.two), ("cover", v.cover), ("single", v.single), ("blanks", get("always_blanks", False)), ("show_side", self.laid("side")), ("show_panel", self.laid("panel")),
                      ("openwith", get("openwith", True)), ("mode_" + get("mode", "system"), True), (f"tips_{self.tips()}", True)):
            self.acts[k].setChecked(on)
        self._show_laid()
        self._light(v.mode)

    def say(self, text, action="", fn=None, edit=False, file=""):
        """Notice at the bottom. file is a file just saved, which can then be copied from the notice."""
        self.toast_text.setText(text)
        self.toast_btn.setText(action)
        self.toast_btn.setVisible(bool(action))
        self.toast_edit.setVisible(edit)
        self.toast_copy.setVisible(bool(file))
        self.toast_file = file
        d, do = self.doc, fn or (lambda: None)
        self.toast_fn = lambda: do() if self.doc is d else None  # Pressing 'Undo' after moving to another tab does not touch that document
        self._fit_toast()
        self.toast.show()
        self.toast.raise_()
        self.toast_timer.start()

    def _fit_toast(self):
        """Place the toast at the bottom center. Wrap it if it is wider than the window."""
        self.toast_text.setWordWrap(False)
        self.toast.adjustSize()
        if self.toast.width() > self.width() - 48:
            self.toast_text.setWordWrap(True)
            self.toast.resize(self.width() - 48, self.toast.layout().totalHeightForWidth(self.width() - 48))
        self.toast.move((self.width() - self.toast.width()) // 2, self.height() - self.toast.height() - 28)

    def tell(self, text, action="", fn=None, brief=False):
        """Notice shown above the document. With brief it disappears after a while, and it is hidden if turned off in 'Notice display time'."""
        if brief and not self.tips():
            return
        self.note_text.setText(text)
        self.note_btn.setText(action)
        self.note_btn.setVisible(bool(action))
        self.note_fn = fn or (lambda: None)
        self.note.show()
        self.note.stay(brief)
        self.note.settle()

    def _said(self, s):
        if s == "load_image":
            self.tool("image")
            self._safe(self.pick_image)
        elif s == "scan":
            self.say("스캔한 이미지라 텍스트를 선택할 수 없습니다.", "텍스트 인식", self.read_scan)
        elif s == "select":
            self.tool("select")
        elif s:
            self.say(s)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._mind()
        self._fit_bar()
        self._fit_toast()
        self.view.hold_fit = self._shape() != self.shape_now  # If the shape changes, change the panel too before fitting the zoom
        self.shape_timer.start()

    def _refresh(self):
        """Enable or disable buttons depending on whether there is a document."""
        on = self.doc is not None
        if not on and not self.opening:
            self._home()
        self.stack.setCurrentIndex(1 if on else 0)
        for a in self.acts.values():
            if a.property("doc"):
                a.setEnabled(on)
        for b in self.doc_btns:
            b.setEnabled(on)
        self.bar.setVisible(on)
        self._changed()

    def _changed(self):
        d = self.doc
        if self.snip_bar:  # When the document changes, the content of the marked area changes too
            self.snip_bar.hide()
        self.setWindowTitle(f"{raw(d.title)}{'' if d.settled else " (저장되지 않음)"} - 요랑이 PDF" if d else "요랑이 PDF")
        self.strip.show_docs(self.docs, d)
        self.save_btn.setToolTip(f"'{raw(Path(d.out).name)}' 파일에 저장 (Ctrl+S)" if d and d.out else "저장 (Ctrl+S)")
        if self.hits:  # When the document changes, earlier found positions no longer match, so search again
            self.hits, self.hit = [], -1
            self.fcount.setText("")
            self.view.mark(0, [])
        if self.found and (not d or self.found_in is not d.data):
            self.found = []
            self.view.mark(0, [])
            if d and self.view.mode == "mask":
                self.panel_kind = None
                self._panel()
        now = {}
        for m in d.items if d else ():
            now.setdefault(m.page, []).append((id(m), *(hash(v) if isinstance(v, bytes) else (len(v), *v[:1], *v[-1:]) if isinstance(v, (list, tuple)) else v for v in vars(m).values())))
        was, self.drawn = self.drawn, now
        more = [n for n in {*was, *now} if was.get(n) != now.get(n) and n < self.thumbs.count()]
        if more:
            self.thumb_queue += [n for n in more if n not in self.thumb_queue]
            self.thumb_timer.start()
        self._covered()
        if (memo := self.view.memo) and self.view.under_cover(memo[0], memo[1][0]):  # Close the note being read if it was covered
            self.view._read(None, None)
        if self.show_window and (self.showing[0] is not d.data or self.showing[1] != d.items):
            self.show_timer.start()
        self._can_undo()

    def _can_undo(self):
        """Show on buttons and menus whether undo and redo are available. While drawing by clicking vertices, the last point can be undone."""
        d, c = self.doc, self.view._corners
        for b, a, s in ((self.undo_btn, "undo", d and (d.undo or c and c.points)), (self.redo_btn, "redo", d and d.redo)):
            b.setEnabled(bool(s))
            self.acts[a].setEnabled(bool(s))

    def _typed_ok(self, keep=True):
        """If there are values typed in 'Fill fields' but not applied to the document, ask what to do. Return True if it is fine to continue.
        When keep is False, 'Don't apply' counts only this once. Saving or closing the document asks again."""
        d = self.doc
        far = {n for g in d.draft for n in [g.split(":")[0]] if n.isdigit() and int(n) < len(self.view.pages) and int(n) not in self.view.blanks} if d else ()
        if far:  # The page content was changed, so this page's fields have not been found again yet
            self._look_again(map(int, far), self.view.blanks)
        ids = {self.view.blank_id(b): b.kind for n in range(len(self.view.pages)) for b in self.view.all_blanks(n)} if d and d.draft else {}
        lost = {g: b for g, b in d.strays.items() if g in d.draft and g not in ids and b.page < len(self.view.pages)} if d else {}  # Fields that cannot be found on a rotated page
        ids |= {g: b.kind for g, b in lost.items()}
        now = {g: v for g, v in d.draft.items() if g in ids and _fits(ids[g], v)} if d else {}
        if not now or now == d.asked:
            return True
        m = QMessageBox(QMessageBox.Question, "요랑이 PDF", by_pause(f"입력란 {len(now)}개에 입력한 내용이 아직 문서에 반영되지 않았습니다. 지금 적용할까요?"), parent=self)
        yes, no = m.addButton("문서에 적용", QMessageBox.AcceptRole), m.addButton("적용 안 함", QMessageBox.DestructiveRole)
        m.addButton("취소", QMessageBox.RejectRole)
        m.exec()
        if m.clickedButton() is no:
            if keep:
                d.asked = now
            return True
        if m.clickedButton() is not yes:
            return False
        if not now.keys() <= lost.keys():
            if self.panel_kind != "fill":
                self.fill_panel(False)
            if self.panel_kind != "fill":  # If field detection is cancelled, the panel does not open
                return False
            self._safe(self.put_fill)
        self._safe(lambda: self._put_lost([b for g, b in lost.items() if g in now]))
        return not any(g in d.draft for g in now)

    def _put_lost(self, bl):
        """Put the value typed into field bl, which cannot be found on the rotated page, at its position."""
        d, items = self.doc, list(self.doc.items)
        for b in bl:
            v = d.draft[b.key]
            if b.kind == "stamp":
                got = blanks.items_for(b, None, image=v[0].get("png") or library.image_bytes(v[0]), mm=v[1]) if v else []
            else:
                got = self.view.items_for(b, v)
            at = self._under(b, items, got)
            items[at:at] = got
        items = self.view.settled(items, bl)
        if bl:
            d.push()
            d.items, d.draft = items, {g: v for g, v in d.draft.items() if g not in {b.key for b in bl}}
            self.view.show_items()
            self._changed()

    def _bake_ok(self, pages=None, more=()):
        """Whether items may be merged into the page content. Form fields or covered fields under a stamp or the like keep only their look once merged, so if they hold
        typed values not yet applied, ask first. Without pages, all pages.
        more is the names of fields that will keep only their look even with no item on them."""
        d = self.doc
        typed = self._typed_in({i.page for i in d.items if pages is None or i.page in pages})
        lost = any(k in d.draft for k in more) or any(b.key in d.draft and (area(i).intersects(_net(b.rect)) if isinstance(i, Mask) else engine.over(i, engine.fitz.Rect(b.rect)))
                                                      for i in d.items for b in typed.get(i.page, ()))
        return not lost or self._typed_ok(False)

    @_asks_again
    def need_ok(self, more="", stale=False):
        """Ask if there are unsaved changes. more is an extra notice. With stale, also ask when the saved file lacks the current content. Return True if it is fine to
        continue."""
        self._safe(lambda: None)
        if self.view.editor or not self._typed_ok():  # If the typed text cannot be put into the field, the editor stays open
            return False
        if not self.doc or (self.doc.filed if stale else self.doc.clean):
            return self._blanks_ok()
        m = QMessageBox(QMessageBox.Question, "요랑이 PDF", by_pause(f"'{raw(self.doc.title)}' 문서{'를' if self.doc.clean else '의 변경 내용을'} 저장할까요?" + more), parent=self)
        s, n = m.addButton("저장", QMessageBox.AcceptRole), m.addButton("저장 안 함", QMessageBox.DestructiveRole)
        m.addButton("취소", QMessageBox.RejectRole)
        m.exec()
        if m.clickedButton() is s:
            self._safe(self.save)
            return (self.doc.filed if stale else self.doc.clean) and self._blanks_ok()
        return m.clickedButton() is n and self._lost_ok()

    def _blanks_ok(self):
        """Added, renamed or deleted fields do not survive saving as PDF, so ask about them separately. Return True if it is fine to continue."""
        n = len(self.doc.loose) if self.doc else 0
        if not n:
            return True
        m = QMessageBox(QMessageBox.Question, "요랑이 PDF", by_pause(f"입력란 {n}개에서 바꾼 내용이 저장되지 않았습니다." + "\n\n다시 쓸 양식은 '양식으로 저장', 다른 사람이 채울 PDF는 '입력 가능한 PDF로 저장'을 선택하세요." * lang.korean()), parent=self)
        ways = {m.addButton(t, QMessageBox.AcceptRole): f for t, f in (("양식으로 저장", self.save_form), ("입력 가능한 PDF로 저장", self.save_fillable))[not lang.korean():]}
        no = m.addButton("저장 안 함", QMessageBox.DestructiveRole)
        m.addButton("취소", QMessageBox.RejectRole)
        m.exec()
        for b, f in ways.items():
            if m.clickedButton() is b:
                self._safe(f)
                return len(self.doc.loose) < n and self._blanks_ok()
        return m.clickedButton() is no and self._lost_ok()

    def _let_drop(self):
        """If a shortcut triggers something else mid-drag, drop the dragged object where it is now shown and insert what was being drawn as it looks. Otherwise the
        saved result differs from the screen.
        If it could not be inserted, report why and return False. Saving as is would leave what was meant to be covered in the file."""
        done = []
        self._safe(lambda: done.append(self.view.finish_drag()), True)
        return bool(done)

    def showEvent(self, e):
        super().showEvent(e)
        self._mind()

    after = None  # Called when the window has closed

    def closeEvent(self, e):
        if not self._let_drop():
            return e.ignore()
        for d in [d for d in self.docs if d is not self.doc and not (d.settled and not d.draft)] if self.need_ok() else [None]:  # Show each unsaved document one by one and ask
            if d is not None:
                self.see(d)
            if d is None or self.doc is not d or not self.need_ok():
                return e.ignore()
        if self.form_drafts and not ask(self, "새 문서에 작성하던 내용이 저장되지 않았습니다. 프로그램을 종료하면 사라집니다.", "종료", "계속 작성"):
            return e.ignore()
        self._end_show()
        self._remember_place()
        if (self.geometry(), self.isMaximized()) != self.born:  # Saving the offset position as is would offset the next window again and overlap the one opened first
            self.store.set("window", bytes(self.saveGeometry().toBase64()).decode())
            if self.normal:
                self.store.set("normal", list(self.normal.getRect()))
        self.keep_timer.stop()
        for d in self.docs or [None]:
            self._leave_doc(d)
        if self.seat:
            self.seat.unlock()
        e.accept()
        if self.after:
            self.after()

    # ----- recovery -----
    def _give_back(self):
        """While the user is idle, give back the memory of images and fonts the engine had set aside for reuse."""
        if self.view.resting(2) and not self.view.queue and FZ.acquire(blocking=False):
            try:
                engine.fitz.TOOLS.store_shrink(100)
            finally:
                FZ.release()

    def _keep(self):
        """Write unsaved work aside every few seconds. Do nothing if nothing changed."""
        for d in [*self.docs, *([self.doc] if self.doc and self.doc not in self.docs else [])]:
            self._keep_one(d)

    def _keep_one(self, d):
        if d.settled:
            if d.kept:
                d.keeper.clear()
                d.kept = None
            return
        if d.keeper is None:
            d.keeper = recover.Keeper(FZ)
        k = d.kept
        notes = d.out, d.stamp, dict(d.hid), dict(d.sent[0]), set(d.sure), len(d.merged), d.scale
        if k and not d.keeper.failed and k[0] is d.data and k[1] == d.items and k[2] == d.info and k[3] == d.extra and k[4] == notes:
            return
        items, extra = copy.deepcopy(d.items), {n: list(bs) for n, bs in d.extra.items()}
        marks = {"scale": d.scale, "merged": recover.pack(d.merged), "sure": [list(k) for k in d.sure], **{s: [[list(k), n] for k, n in hid.items()] for s, hid in (("hid", d.hid), ("sent", d.sent[0]))}}
        if d.keeper.keep(d.data, items + [b for bs in extra.values() for b in bs], d.info, d.all_kinds(), d.name, d.src, d.folder, d.originals, d.out and (d.out, d.stamp), marks):
            d.kept = d.data, items, d.info, extra, notes

    def recover(self, quiet=False):
        """Show work left unsaved because the program closed unexpectedly. With quiet, open the window only if there is any."""
        left = recover.leftovers()
        if not left:
            return None if quiet else self.say("복구할 작업이 없습니다.")
        b = _here.Recover(self, left)
        if not b.exec() or not b.picked() or not self.may_leave():
            return
        one, pw = b.picked(), ""
        while True:
            try:
                if one.secret:
                    pw, ok = QInputDialog.getText(self, "암호", f"{raw(one.name)}\n문서를 열려면 암호를 입력하세요.", QLineEdit.Password)
                    if not ok:
                        return
                data, items, info, kinds = self.job("작업을 복구하는 중입니다.", lambda step: one.restore(pw))
                break
            except PermissionError:
                warn(self, "암호가 일치하지 않습니다. 다시 입력하세요.")
        d = Document(data, info, one.state["src"], one.name, one.state["folder"], one.state.get("originals", ()))
        d.items, d.kinds, d.saved = [i for i in items if not isinstance(i, blanks.Blank)], kinds, None
        d.merged = recover.unpack(one.state.get("merged", ()))
        d.sure, d.hid, sent = {tuple(k) for k in one.state.get("sure", ())}, *({tuple(k): n for k, n in one.state.get(s, ())} for s in ("hid", "sent"))
        d.sent, d.scale = (sent, (None, {})), one.state.get("scale")
        path, mark = one.out()
        if mark:  # Keep saving to the last saved file, not to the folder of the original
            d.out, d.stamp = path, mark
        elif path:  # If that file changed or is gone, do not overwrite; save as a new file in the same folder
            d.src, d.folder, d.name = None, str(Path(path).parent), Path(path).stem
        d.new = not (d.src or d.out or d.folder)
        for b in items:
            if isinstance(b, blanks.Blank):
                d.extra.setdefault(b.page, []).append(b)
        self.show_doc(d)
        self._changed()
        self.keeper.take(one, data)
        self.kept = None
        self._keep()
        self.keeper.done(1)  # Unless the document is large, it is all written here
        self.say("작업을 복구했습니다. 내용을 확인한 후 저장하세요.")

    def _put(self, r):
        """Make it maximized, with r as the size it restores to."""
        self.setWindowState(Qt.WindowNoState)
        self.setGeometry(r)
        self.setWindowState(Qt.WindowMaximized)
        self.normal = r

    def _mind(self):
        if not self.stretched() and self.isVisible() and not self.testAttribute(Qt.WA_DontShowOnScreen):
            self.normal = self.geometry()

    def moveEvent(self, e):
        super().moveEvent(e)
        self._mind()

    def lay_out(self):
        """Set only the widget sizes without showing the window. Without this the document zoom is fitted wrong and it draws once more to refit after the window
        appears."""
        self.stack.setCurrentIndex(1)
        big, was = self.isMaximized(), self.normal or self.normalGeometry()
        if big:  # A hidden window does not take its maximized size, so set that size, fit, then restore
            a = self.screen().availableGeometry()
            self.setWindowState(Qt.WindowNoState)
            self.setGeometry(a)
        self.setAttribute(Qt.WA_DontShowOnScreen)
        self.show()
        QApplication.sendPostedEvents()
        self.hide()
        self.setAttribute(Qt.WA_DontShowOnScreen, False)
        if big:
            self._put(was)

    def start(self, files):
        """Open the files passed at startup. If there is work to recover and a document is already open, only notify without opening a window."""
        if files:
            self._safe(lambda: self.open_path(files[0]) if len(files) == 1 else self.merge(files))
        if self.opening:
            self.opening = False
            if not self.doc:  # Could not open, or cancelled
                self._refresh()
        if not self.doc:
            self._safe(lambda: self.recover(True))
        elif recover.leftovers():
            (self.tell if self.note.isHidden() else self.say)("저장하지 않은 작업이 있습니다.", "복구", self.recover)

    def take(self):
        """Take over a file opened from Explorer and open it in a tab. Refuse while a prompt is up or other work is running; it then opens in a new window."""
        while door.waiting:
            a = door.waiting.pop(0)
            if a.answer(not (self.deep or self.opening or QApplication.activeModalWidget() or QApplication.activePopupWidget() or QApplication.mouseButtons() or self.show_window)):
                self.showNormal() if self.isMinimized() and not self.windowState() & Qt.WindowMaximized else self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
                self.raise_()
                self.activateWindow()
                self._safe(lambda: self.open_path(a.path))

    def _remember_place(self):
        """Remember the page being read and show the document from that page when reopened."""
        if self.doc and self.doc.src and len(self.view.pages) > 1:
            n, src = self.view.current() if self.doc.to is None else self.doc.to, self.doc.src
            self.store.change("places", lambda p: dict([(src, n)] + [(k, v) for k, v in p.items() if k != src][:199]), {})

    def show_doc(self, doc):
        """Show a document. If it is not in a tab, make a new tab to the right of the current one."""
        if not self.many:
            self._leave_doc()
            self.docs = []
        self._park()
        if doc not in self.docs:
            self.docs.insert(self.docs.index(self.doc) + 1 if self.doc in self.docs else len(self.docs), doc)
        self.doc = doc
        self.found, self.hits, self.panel_kind, self.filling = [], [], None, False
        self.view.show_blanks = self.store.get("always_blanks", False)
        self.toast.hide()
        self.note.hide()
        self.close_find()
        self._refresh()
        self.tool("select")
        self._see_blanks(self.store.get("always_blanks", False))
        self._fit_bar()  # Set the layout first. If it is set later, the zoom is fitted wrong and refitted, so the screen jumps once
        for w in (self.centralWidget(), self.stack, self.stack.currentWidget()):
            w.layout().invalidate()
            w.layout().activate()
        try:
            self.view.load(doc)
        except engine.BAD as e:  # The first and last pages were read but a middle page was not. Do not leave a blank screen with the document shown as open
            self.docs.remove(doc)
            self.doc = None
            self.view.load(None)
            self._refresh()
            raise EditError("PDF를 열지 못했습니다. PDF 형식인지, 파일이 손상되지 않았는지 확인하세요.") from e
        self.view.fit(self.how() == "page")
        self.view.go(0)
        if doc.spot:
            self._back_to(doc.spot)
        self._thumbs()
        if doc.stale and not doc.out:
            self._tell_changed(doc)
        elif not doc.spot:
            self._notes()
        self.view.touched = 0.0  # For a just opened document, draw the list first without waiting
        self.view.idle.start(30)
        self.view.setFocus()  # If the page list has focus, pressing Delete deletes a page

    def _back_to(self, spot):
        """Return to the position and zoom from when the tab was left. If the window size or view mode changed meanwhile, restore only the page."""
        v, (n, zoom, fitted, x, y, trail, shape, count) = self.view, spot
        v.trail = trail
        if fitted != v.fitted or not fitted:
            v.set_zoom(zoom)
            v.fitted = fitted
        if count == len(v.pages):
            v.go(n)
            if y is not None and shape == (v.size(), v.two, v.cover, v.single):
                v.horizontalScrollBar().setValue(x)
                v.verticalScrollBar().setValue(y)

    def _notes(self):
        self.scan_at = None
        if self.doc.info.signed:
            self.tell("편집해서 저장한 새 파일에서는 전자서명이 무효가 됩니다.")
        elif tr("_날인") in self.doc.name:
            self.tell("도장을 찍은 문서라면 찍기 전 파일을 편집하세요.")
        elif self.doc.info.repaired:
            self.tell("손상된 PDF를 복구했습니다. 내용을 확인하세요.", "저장", self.save_as)
        else:
            self.scan_at = self.doc, 0, False
            self.scan_timer.start()

    def _seek_scan(self):
        """While idle, check one page at a time for scanned pages and notify if there is any. Checking all at open would freeze the screen for long on documents with
        many pages.
        Also preload what editing will need."""
        if not self.scan_at or self.scan_at[0] is not self.doc or self.scan_at[1] >= len(self.view.pages):
            self.scan_at = None
            return
        if any(n in self.view.reading for n in LOOK) or self.view.queue or not self.view.resting(.5) or not FZ.acquire(blocking=False):
            return self.scan_timer.start(120)
        d, n, told = self.scan_at
        found = False
        try:
            found = not told and ocr.needs(self.view.fdoc[n])
            engine.prime(self.view.fdoc, n)
        except Exception as e:  # Check the rest even if some page cannot be read
            library.log_error(e)
            if library.unread(e):  # The remaining pages cannot be checked either
                n = len(self.view.pages)
        finally:
            FZ.release()
        self.scan_at = d, n + 1, told or found
        self.scan_timer.start(5)
        if found and (self.note.isHidden() or self.note_fn == self.fill_panel):
            self.tell("스캔한 이미지라 텍스트를 선택할 수 없습니다.", "텍스트 인식", self.read_scan, brief=True)

    def change(self, data, keep=True, kinds=(), where=None, stay=(), carry=True, shape=None):
        """Replace the whole document content. data is the new content including the items, and where is {old page: new page}. Without it the pages are unchanged.
        stay is what is not put into data and remains as items. If carry is False the caller moves the typed values. shape is a function that records in this edit
        (Move) how pages were split."""
        d, ids = self.doc, {id(i) for i in stay}
        where = {n: n for n in range(len(self.view.pages))} if where is None else where
        d.push()
        if any(getattr(m, "raw", "") for m in stay):
            from .. import calc
            with FZ:
                calc.round_off(d.data, d.items, stay)
        d.merged = [dataclasses.replace(m, page=where.get(m.page)) for m in d.merged] + [
            dataclasses.replace(m, page=where.get(m.page), png=b"") for m in d.items if isinstance(m, Mask) and (id(m) not in ids or m.page not in where)]
        d.items = [i for i in d.items if id(i) not in ids]  # Merged into the page content
        d.kinds = d.all_kinds() | set(kinds)
        used = {getattr(i, "group", "") for i in d.items}  # Refilling a field whose value was merged into the content would overlap two values, so drop it
        d.extra = _moved({n: [b for b in bs if self.view.blank_id(b) not in used] for n, bs in d.extra.items()}, where)
        d.moves = [m for m in d.moves if any(m.old is s[0] for s in d.undo)] + [Move(d.data, data, where)]
        if shape:
            shape(d.moves[-1])
        if d.moves[-1].halves:  # Record a cover spanning two pages on both sides
            back = {b: a for a, b in where.items()}
            d.merged = [dataclasses.replace(m, page=to, x=at[0], y=at[1]) for m in d.merged for to, at in (d.moves[-1].spots(back[m.page], (m.x, m.y, m.w, m.h)) if m.page in back else [(m.page, (m.x, m.y))])]
        if d.draft:
            d.moves[-1].sunk = {b.key for bs in self._typed_in({i.page for i in d.items}).values() for b in bs if b.key in d.draft and self._shut(b, d.items)}
        if carry:
            d.moves[-1].carry(d)
        d.data, d.items = data, _carried(stay, where)
        trail = self.view.trail
        self._renumber(where, d.moves[-1])
        self.view.load(self.doc, keep)
        self.view.trail = trail
        self._thumbs()
        self._changed()
        self._close_fill()

    def _renumber(self, where, move):
        """When page numbers change, renumber the earlier view positions and the pages shown in full screen too. where is {old page: new page} and move is the edit that
        changed them."""
        self.view.trail.follow(where, move)
        self.shown = {a: where[b] for a, b in self.shown.items() if b in where}

    def _close_fill(self):
        """When pages change, the field list made earlier no longer matches, so close the panel."""
        if self.filling:
            self.end_fill()

    def job(self, title, fn, cancel=False):
        return run_job(self, title, fn, cancel)

    def _on_scan(self, ns):
        """Whether there are pages that are scanned images. Measuring the look of nearby text makes this take over 0.3 s even on small documents."""
        with FZ:
            return any(textedit.is_scan(self.view.fdoc[n]) for n in ns)

    def _heavy(self, fn, title="변경 사항을 적용하는 중입니다.", slow=False):
        """Run an edit that rewrites the whole document. Large documents run separately so the window does not freeze, and the progress window shows only if it does not
        finish quickly."""
        if (slow or len(self.doc.data) > 400_000 or len(self.view.pages) > 12) and not FZ._is_owned():
            return run_job(self, title, lambda step: fn())
        with FZ:
            return fn()

    # ----- open -----
    def open_dialog(self):
        path, _ = QFileDialog.getOpenFileName(self, "열기", self.store.get("open_dir", ""), _here.FILES)
        if path:
            self.open_path(path)

    def open_path(self, path, page=0, find=""):
        path = os.path.abspath(path)
        if not self.may_leave():
            return
        if old := self._opened(path):  # If already open, go to that tab
            self.see(old)
            if page:
                self.view.leap(lambda: self.view.go(page))
            return self._find_at(find, page) if find else None
        p, pdf = Path(path), path.lower().endswith(".pdf")

        def look(step=None):  # Look first, so that changes made while reading are also detected
            if pdf:  # Read the file only once
                mark = engine.Seen(path)
                return mark, mark.at
            mark = None
            try:
                st = os.stat(path)
            except OSError:
                return mark, None
            return mark, (st.st_mtime_ns, st.st_size)
        away = far(path)  # On a network, read separately so the screen does not freeze when replies are slow
        try:
            mark, seen = self.job(f"'{raw(p.name)}' 파일을 읽는 중입니다.", look) if away else look()
            got = read_any(self, path, True) if away else read_any(self, path)
        finally:
            engine.Seen.let_go()
        if not got:
            return
        doc, back = Document(got[0], got[1], path if pdf else None, p.stem, str(p.parent), [path]), None
        if got[1].board:
            from .. import board as boards
            kept, got[1].board = got[1].board, None
            back = self.job(f"'{raw(p.name)}' 파일을 읽는 중입니다.", lambda step: boards.restore(got[0], kept))
        if back:  # A document saved earlier with free layout
            doc.data, doc.items = back
            doc.canvas = True
            doc.keep_as_saved()
        self.show_doc(doc)
        self.doc.file, self.doc.stamp, self.doc.seen = path, mark, seen
        self.store.set("open_dir", str(p.parent))
        self._recent(path)
        last = self.store.get("places", {}).get(path, 0)
        if not page and not find and 0 < last < len(self.view.pages):
            page = last
            self.say(f"마지막으로 본 {last + 1}페이지를 열었습니다.", "첫 페이지로 이동", lambda: self.view.leap(lambda: self.view.go(0)))
        if page:
            doc = self.doc
            doc.to = page

            def go():
                if self.doc is doc:  # If another document was opened meanwhile, do not hand over to it
                    doc.to = None
                    self.view.go(page)
            QTimer.singleShot(60, self, go)
        if find:
            self._find_at(find, page)

    def _find_at(self, find, page):
        self.open_find()
        self.fq.setText(find)
        self.find_next(at=page)

    def _opened(self, path):
        """The tabbed document opened from path. If the file changed since opening or was saved under another name, open it anew."""
        for d in self.docs if self.many else ():
            same = lambda p: p and os.path.normcase(p) == os.path.normcase(path)
            if same(d.out) and not d.touched:
                return d
            if same(d.file) and not d.out and not d.stale:
                try:
                    st = os.stat(path)
                except OSError:
                    return None
                if not d.seen or d.seen == (st.st_mtime_ns, st.st_size):
                    return d
        return None

    def open_last(self):
        """Reopen a just closed or previously opened document."""
        doc, now = self.doc, self.doc.file if self.doc else None
        plain = lambda p: os.path.normcase(os.path.abspath(p))
        mine = {plain(p) for p in (now, *(p for d in self.docs for p in (d.file, d.out))) if p}  # Documents in tabs and files saved from them are not previous documents
        ps = [p for p in self.store.get("recent", []) if plain(p) not in mine]
        got, end = self.there.look([*ps, *([now] if now else [])]), time.monotonic() + 1

        def pick(first=False):
            """Open the first one that exists, checking in order. One with no answer after 1 s is tried, and reported then if it is missing."""
            if self.doc is not doc:  # Another document was opened meanwhile
                return
            if not first and (self.deep or QApplication.activeModalWidget()):  # Wait for the current work to finish so the document does not change during saving
                return QTimer.singleShot(50, self, pick)
            self.there.take()
            late = time.monotonic() > end
            for p in ps:
                if p not in got and not late:
                    return QTimer.singleShot(15, self, pick)
                x = got.get(p)
                if x is not MISSING and not (x and x[1] and x[1] == (got.get(now) or (0, 0))[1]):
                    return self._safe(lambda: self.open_path(p))
            self.say("다시 열 문서가 없습니다.")
        pick(True)

    def open_beside(self, step):
        """Open the next or previous PDF in the same folder. Numbers in names are ordered by value."""
        now = self.doc.file
        if not now:
            return self.say("파일을 열어야 이 기능을 사용할 수 있습니다.")
        order = lambda p: [(0, int(x), "") if x.isdecimal() else (1, 0, x.lower()) for x in re.findall(r"\d+|\D+", p.name)]
        try:
            fs = sorted((p for p in Path(now).parent.iterdir() if p.suffix.lower() == ".pdf"), key=order)
        except OSError:
            fs = []
        at = next((i for i, p in enumerate(fs) if engine.same_file(p, now)), None)
        if at is None and Path(now).exists():  # A non-PDF file was opened
            at = sum(order(p) < order(Path(now)) for p in fs) - (step > 0)
        if at is None or not 0 <= at + step < len(fs):
            return self.say("폴더의 마지막 파일입니다." if step > 0 else "폴더의 첫 번째 파일입니다.")
        to = at + step
        own = lambda p: self.doc.out and engine.same_file(p, self.doc.out)  # The file the current document was saved to
        while (str(fs[to]) in self.unread or own(fs[to])) and 0 <= to + step < len(fs):  # Skip files that could not be opened
            to += step
        if own(fs[to]):
            return self.say("폴더의 마지막 파일입니다." if step > 0 else "폴더의 첫 번째 파일입니다.")
        self.unread.add(str(fs[to]))  # On an error it ends here and stays recorded. A file whose password prompt was cancelled is asked again next time
        old = self.doc
        self.open_path(str(fs[to]))
        if self.doc is not old and old in self.docs and old.settled:  # Close the previous document so tabs do not pile up when stepping through a folder's files
            self.close_tab(old)
        self.unread.discard(str(fs[to]))

    def palette(self):
        from .palette import Palette
        self._count_pages()
        Palette(self).open()

    def _outside(self):
        """Notify once if another program changed the opened file. Checked each time this window is returned to."""
        d = self.doc
        if not d or not d.file or not d.seen or d.looking:
            return
        out, d.looking = d.out, True

        def look():
            if out and engine.same_file(out, d.file):
                return None
            st = os.stat(d.file)
            return st.st_mtime_ns, st.st_size

        def then(now, e):  # Errors if it was deleted or is on a disconnected drive
            d.looking = False
            if e or not now or self.doc is not d or d.out != out or now == d.seen or not now[1]:
                return
            d.seen, d.stale = now, True
            self._tell_changed(d)
        aside(self, look, then)

    def _tell_changed(self, d):
        self.tell(f"'{raw(Path(d.file).name)}' 파일이 다른 프로그램에서 변경되었습니다.", "다시 열기", lambda: self._reopen(d, self.view.current()))

    def _reopen(self, d, at):
        """Reread a file changed by another program and show it in the tab at the same position."""
        if d is not self.doc or not self.need_ok():
            return
        self.open_path(d.file, at)
        if self.doc is not d and d in self.docs:
            self._leave_doc(d)
            self.docs.remove(d)
            self._changed()

    def _recent(self, path):
        self.store.change("recent", lambda rs: [path] + [r for r in rs if r != path][:14], [])

    def _recent_menu(self):
        self.recent_menu.clear()
        for p, _ in self._recents(12):
            a = self.recent_menu.addAction(raw(Path(p).name), lambda p=p: self._safe(lambda: self.open_path(p)))
            a.setToolTip(p)
            a.setData(p)
        self._look_recents()
        if self.recent_menu.isEmpty():
            self.recent_menu.addAction("최근 문서 없음").setEnabled(False)
        else:
            self.recent_menu.addSeparator()
            self.recent_menu.addAction("목록 비우기", lambda: (self.store.set("recent", []), None if self.doc else self._refresh()))

    def dragEnterEvent(self, e):
        dropped_files(e)

    dragMoveEvent = dragEnterEvent

    def dropEvent(self, e):
        fs = dropped_files(e)
        if fs:
            self._dropped(fs, (None, None))

    def _dropped(self, files, at):
        page, pt = at
        if len(files) > 1:
            QTimer.singleShot(0, self, lambda: self._ask_dropped(files))  # Finish the drop first so the Explorer window that sent the files does not hang while the menu is up
        elif self.doc and page is not None and Path(files[0]).suffix.lower() in convert.IMG:
            def put():
                r = load_image(self, self.store, files[0])
                if r:
                    self._put_image(r, page.n, pt.x(), pt.y())
            self._safe(put)
        else:
            self._safe(lambda: self.open_path(files[0]))

    def _ask_dropped(self, files):
        """When several files are dropped, show a menu at the drop position asking whether to open them separately or merge them."""
        m = QMenu(self)
        each, one = m.addAction(f"파일 {len(files)}개 따로 열기"), m.addAction("하나로 병합")
        got = m.exec(QCursor.pos())
        m.deleteLater()
        if got is each:
            self._safe(lambda: self.open_each(files))
        elif got is one:
            self._safe(lambda: self.merge(files))

    def open_each(self, files):
        """Open each file in a tab and show the first. Report files that could not be opened all at once."""
        if not self.may_leave() or len(files) > 20 and not ask(self, f"파일 {len(files)}개를 모두 열까요?", "모두 열기"):
            return
        first, bad = None, {}
        for f in files:
            try:
                self.open_path(f)
            except EditError as e:
                bad.update(getattr(e, "bad", None) or {f: str(e)})
                continue
            if d := self._opened(os.path.abspath(f)):
                first = first or d
        if first in self.docs:
            self.see(first)
        if bad:
            raise convert.FileError(bad)

    def close_doc(self):
        self.close_tab(self.doc) if self.doc else self._go_home()

    def new_blank(self):
        """Ask how to create a blank document and open it."""
        from .canvas import Blank
        d = Blank(self, self.store)
        ok, want = d.exec(), d.wants()
        d.deleteLater()
        if ok and want:
            self.open_blank(*want)
        elif ok:
            self.new_document("free")

    def open_blank(self, w, h, n):
        """Open a blank page in the editing view."""
        if not self.may_leave():
            return
        with FZ, engine.fitz.open() as d:
            for _ in range(n):
                d.new_page(width=w, height=h)
            doc = Document(engine.dump(d), name=tr("빈 문서"))
        doc.new = doc.canvas = True
        doc.keep_as_saved()  # If nothing was added, do not ask to save on close
        self.show_doc(doc)
        self.fit("page")
        self.say("텍스트, 이미지, 도형을 추가한 뒤 드래그해 원하는 위치로 옮기세요.")

    def new_document(self, form_id=None):
        if form_id == "blank":
            return self.new_blank()
        d = _here.NewDocument(self, self.vault, self.store, form_id)
        try:
            done = d.exec()
        finally:
            d.deleteLater()  # Keep the closed window from holding on to the preview content
        if done and getattr(d, "canvas", None):
            self.open_blank(*d.canvas)
        elif not done:
            if self.form_drafts:
                self.say("작성하던 내용은 프로그램을 종료할 때까지 보관됩니다.", "이어서 작성", lambda: self.new_document(next(reversed(self.form_drafts))))
            if not self.doc:
                self._refresh()
        else:
            if d.saved_path:
                path = d.saved_path
                self._recent(path)
                if not self.doc:
                    self._refresh()
                self.say(f"'{raw(Path(path).name)}' 파일이 저장되었습니다.", "파일 열기", lambda: self.open_path(path), edit=True)
            else:  # Whether to save the documents that were open was asked before closing the window
                doc = Document(d.result_pdf, name=d.result_name)
                doc.items, doc.new = d.result_items, True
                self.show_doc(doc)

    # ----- save -----
    def _folder(self):
        return Path(self.doc.src).parent if self.doc.src else Path(self.doc.folder or self.store.get("form_dir") or Path.home() / "Documents")

    def _target(self):
        """The file to save to. If the previously saved file was later changed by another program or reinserted into this document, add a number so it is not
        overwritten."""
        d = self.doc
        if d.out:
            return engine.free_path(d.out, d.originals) if d.touched or any(engine.same_file(d.out, s) for s in d.originals) else d.out
        return engine.output_path(d.src, engine.tag_for(d.all_kinds()), d.originals) if d.src else engine.free_path(self._folder() / (d.name + ".pdf"), d.originals)

    def _aim(self):
        """(whether the current content is already in a file, file to save to). The previously saved file is read in full to compare, so run it separately to avoid
        freezing on large files or slow drives."""
        return self.job("파일을 확인하는 중입니다.", lambda step: (self.doc.filed, self._target()))

    def save(self):
        d, old = self.doc, self.doc.asked
        if not self._typed_ok():
            return
        filed, to = self._aim()
        if self.doc is not d:
            return
        done = filed and (d.out or not d.info.repaired)  # Content repaired from a damaged PDF is not in any file yet
        if done and d.loose:
            return self.say("바꾼 입력란은 '입력 가능한 PDF로 저장'을 선택해야 저장됩니다.", "입력 가능한 PDF로 저장", self.save_fillable)
        if done:
            return self.say("변경된 내용이 없습니다.")
        saved, now, d.asked = d.saved, d.asked, old  # If the save does not complete, ask again about what was answered with 'Don't apply'
        path = to
        if d.new and not d.out:
            path = ask_save(self, "저장", path, keep=d.originals)
            if not path:
                return
        self._write(path, d.out and d.stamp)
        if d.saved is not saved:
            d.asked = now

    def copy_file(self):
        """Put the saved PDF itself on the clipboard, to paste as an attachment. Asks to save first when the file lacks what is on screen."""
        d = self.doc
        if not self._typed_ok():
            return
        at, filed = d.out or d.src or "", self._aim()[0]
        if self.doc is not d:
            return
        if not filed or not d.out and d.info.repaired or Path(at).suffix.lower() != ".pdf":
            if not ask(self, "저장하지 않은 변경 사항이 있습니다.\n저장한 뒤 파일을 복사할까요?" if at and not d.clean else "현재 내용이 저장된 PDF 파일이 없습니다.\n저장한 뒤 파일을 복사할까요?", "저장 후 복사"):
                return
            self.save()
            if self.doc is not d or not d.out or not d.filed:  # Cancelled
                return
            at = d.out
        self._put_file(at)

    def _put_file(self, path):
        if not os.path.exists(path):
            raise EditError("저장한 파일을 찾을 수 없습니다. 파일을 옮기거나 삭제했다면 다시 저장하세요.")
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(os.path.abspath(path))])
        QApplication.clipboard().setMimeData(mime)
        self.say(f"'{raw(Path(path).name)}' 파일을 복사했습니다. 메신저나 메일에 붙여넣으세요.")

    @_asks_again
    def save_as(self):
        if not self._typed_ok():
            return
        d = self.doc
        path = ask_save(self, "다른 이름으로 저장", self._aim()[1], SAVES, d.originals)
        if not path or self.doc is not d:
            return
        ext = Path(path).suffix.lower()
        if ext == ".pdf":
            self._write(path)
        else:
            self._convert(path, ext)

    def _convert(self, path, ext):
        """Save the current document as a file of another format. The document being edited stays as is. Whether to apply typed values was asked before choosing the
        destination."""
        if ext == ".txt":
            return self.export_text("txt", path)
        if ext == ".pptx":
            return self.slides(path)
        if not self._bared_ok():
            return
        data, keep, out = self.doc.baked(), self.doc.originals, io.BytesIO()
        if ext in (".jpg", ".jpeg", ".png"):
            real = self.job("이미지로 변환하는 중입니다.", lambda step: ops.save_images(data, path, step), True)
            if real:
                self.say(f"'{raw(Path(real[0]).name)}' 파일이 저장되었습니다." if len(real) == 1 else f"페이지별 이미지 파일을 {len(real)}개 저장했습니다.", "폴더 열기", lambda: show_file(real[0]))
            return
        name = "한글" if ext == ".hwpx" else "Word"
        scans = self._scans(data)
        if scans is None:
            return

        def work(step):
            if ext == ".hwpx":  # Plain imports, so that the packager finds these modules
                from ..hwpx import to_hwpx as make
            else:
                from ..wordx import to_word as make
            return make(data, out, step, scans)
        got = self.job(f"{name} 파일을 만드는 중입니다.", work, True)
        if got is None:
            return
        real = engine.write(path, out.getvalue(), keep)
        self.say(f"'{raw(Path(real).name)}' 파일이 저장되었습니다.{self._as_pictures(got) + CHECK * bool({*scans} - {*got}) or " 글꼴에 따라 줄 길이가 조금 달라질 수 있습니다."}", "파일 열기", lambda: os.startfile(real))

    def _scans(self, data):
        """Pages whose text is to be recognized while saving as another format. None if cancelled."""
        from ..scantext import pages
        found = self.job("스캔한 페이지를 확인하는 중입니다.", lambda step: pages(data, step), True)
        if not found:
            return found
        m = QMessageBox(QMessageBox.Question, "요랑이 PDF", f"스캔한 페이지가 {len(found)}개 있습니다.\n텍스트를 인식해 저장하면 편집할 수 있지만 글꼴과 모양이 원본과 조금 다를 수 있습니다.", parent=self)
        m.setInformativeText("원본 모양을 최대한 유지하려면 '텍스트 인식(OCR)'을 실행한 뒤 요랑이 PDF에서 편집하세요.")
        read, keep = m.addButton("텍스트 인식 후 저장", QMessageBox.AcceptRole), m.addButton("이미지로 저장", QMessageBox.DestructiveRole)
        m.addButton("취소", QMessageBox.RejectRole)
        m.setDefaultButton(read)
        m.exec()
        return found if m.clickedButton() is read else [] if m.clickedButton() is keep else None

    def _as_pictures(self, bad):
        return f" {_here.page_span([n + 1 for n in bad]).replace('-', '~')}페이지는 편집할 수 있는 텍스트가 없어 이미지로 저장했습니다." if bad else ""

    def _write(self, path, mark=None):
        """Save the document to path. mark is the stamp of the content when continuing to save to an earlier saved file; if the file differs from it, save to a new
        file."""
        d = self.doc
        files = None if d.known is None else set(d.files_ok)  # If the save is cancelled, ask about attachments again
        data = _here.no_files(self, d.data, files)
        if data is None:
            return

        marks = _here.covers_ok(self, d.covers(), d.sure, d.bared, " 원본 파일은 변경되지 않습니다." if d.src else "")
        if marks is None:
            return

        def work(step):
            out = engine.render(data, d.items)
            flat = sorted(ops.flat(out) - ops.flat(data)) if marks else []
            title = engine.told(out)["title"]  # The document being edited may still have a covered word in its title
            if board:
                from .. import board as boards
                out = boards.keep(out, data, d.items)
            out = engine.seal_up(out, d.info)
            real = engine.write(path, out, d.originals, mark)
            was = want if want and not any(engine.same_file(want, x) for x in (real, *d.originals)) else None  # A file reinserted into this document is not considered changed
            read = was and engine.stamp(was)
            return real, engine.stamp(out), flat, title, was, read == "" or not seen or read == seen
        board = d.canvas and not marks and not d.bared and Mask not in d.all_kinds()  # Whether to also write layout info so items can be moved after reopening
        want = path if isinstance(path, engine.KnownPath) else d.out if mark is not None else None
        seen = mark if mark is not None else getattr(path, "mark", None)
        real, now, flat, title, was, busy = self.job("저장하는 중입니다.", work)  # busy tells whether a file that was not overwritten was unreadable rather than changed
        d.out, d.stamp = real, now  # Once the file is written, remember it before anything else. If another program took the same name meanwhile, this is the numbered path
        d.files_ok |= files or set()
        if data is not d.data:  # Continue editing with the content minus the attachments
            old = d.data
            self.change(data, stay=d.items)
            d.twins.append((old, data))  # The page content is the same, so keep typed values even on undo
        d.broken = False
        d.record()
        d.keep_as_saved()
        self._changed()
        self._recent(real)
        if d.scale:
            from .measuring import remember
            remember(self)
        more = (f" 가린 내용을 모두 제거하기 위해 {_here.page_span([n + 1 for n in flat])}페이지를 이미지로 변환했습니다." if flat else "") + (
            "" if not was else f" '{raw(Path(was).name)}' 파일이 다른 프로그램에서 열려 있어 새 파일로 저장했습니다." if busy else f" 다른 프로그램에서 '{raw(Path(was).name)}' 파일이 변경되어 덮어쓰지 않았습니다.")
        if not more and title and title != Path(real).stem and (title, real) != d.named and not d.info.signed:  # Viewers and browsers show the title stored in the document instead of the file name
            d.named = title, real
            short = title if len(title) <= 24 else title[:23] + "…"
            return self.say(f"'{raw(Path(real).name)}' 파일이 저장되었습니다. 문서 제목은 '{raw(short)}'입니다.", "파일 이름을 문서 제목으로 사용", lambda: self._rename_title(d, real), file=real)
        self.say(f"'{raw(Path(real).name)}' 파일이 저장되었습니다.{more or (' 원본은 변경되지 않았습니다.' if d.src else '')}", "폴더 열기", lambda: show_file(real), file=real)

    def _rename_title(self, d, real):
        """Change the document title of the just saved file to the file name and save again."""
        if self.doc is not d or d.out != real:  # Another document was opened or saved under another name meanwhile
            return
        data = self._heavy(lambda: engine.set_meta(d.data, {**engine.told(d.data), "title": Path(real).stem}))
        self.change(data, kinds=[str], stay=d.items)
        self.save()

    def password(self):
        i, P = self.doc.info, engine.fitz
        b = _here.Box(self, "암호 설정", "적용", "저장할 파일을 열 때 사용할 암호를 설정합니다. 암호를 잊으면 파일을 열 수 없습니다.", 460)
        a, c, how = QLineEdit(echoMode=QLineEdit.Password), QLineEdit(echoMode=QLineEdit.Password), QComboBox()
        for t, k in ([("기존 암호 유지", "keep"), ("새 암호로 변경", "new"), ("암호 해제", "none")] if i.password else [("사용 안 함", "none"), ("암호 설정", "new")]):
            how.addItem(t, k)
        f = QFormLayout()
        f.addRow("열기 암호", how)
        f.addRow("새 암호", a)
        f.addRow("암호 확인", c)
        b.body.addLayout(f)

        def show(*_):
            for n in (1, 2):
                f.setRowVisible(n, how.currentData() == "new")
            if b.isVisible():
                b.refit()
        how.currentIndexChanged.connect(show)
        show()
        b.body.addWidget(label("제한할 기능", "h2"))
        stop = [(QCheckBox("인쇄"), P.PDF_PERM_PRINT | P.PDF_PERM_PRINT_HQ), (QCheckBox("텍스트 및 이미지 복사"), P.PDF_PERM_COPY),
                (QCheckBox("문서 편집"), P.PDF_PERM_MODIFY | P.PDF_PERM_ANNOTATE | P.PDF_PERM_FORM | P.PDF_PERM_ASSEMBLE)]
        for w, bit in stop:
            w.setChecked(i.encrypted and not i.perms & bit)
            b.body.addWidget(w)
        b.body.addWidget(label("저장한 뒤에는 제한을 해제할 수 없으니 원본을 보관하세요. 일부 프로그램에서는 적용되지 않을 수 있습니다.", "sub", True))
        was = how.currentData(), [w.isChecked() for w, _ in stop]

        def check():
            if how.currentData() == "new" and not a.text():
                raise EditError("새 암호를 입력하세요.")
            if how.currentData() == "new" and a.text() != c.text():
                raise EditError("입력한 암호가 서로 일치하지 않습니다.")
        b.check = check
        if b.exec():
            if was == (how.currentData(), [w.isChecked() for w, _ in stop]):
                return
            pw = {"keep": i.password, "new": a.text(), "none": ""}[how.currentData()]
            bits = [x for w, x in stop if w.isChecked()]
            perms = i.perms if i.encrypted else -1
            for w, x in stop:
                perms = perms & ~x if w.isChecked() else perms | x
            new = Info(bool(pw or bits), pw, perms if pw or bits else -1, i.signed, bool(bits))
            new.repaired = i.repaired
            if new == i:
                return
            self.doc.push()
            self.doc.info = new
            self._changed()
            self.say("설정은 저장할 때 적용됩니다." if pw or bits else "저장할 때 암호를 해제합니다.", "실행 취소", self.undo)

    def print_doc(self):
        if not self._typed_ok(False):
            return
        d = _here.PrintDialog(self, self.doc.baked(), self.doc.name, self.view.current(), self.store, self.doc.info, self.doc.originals, self.doc.out, self._folder())
        d.covers, d.sure, d.hid, d.commit = self.doc.covers(), self.doc.sure, self.doc.bared, self.doc.record_sent
        d.go.setFocus()
        try:
            done = d.exec()
        finally:
            d.deleteLater()  # Keep the closed window from holding on to the print content
        if done:
            self.say(f"'{raw(Path(d.saved).name)}' 파일이 저장되었습니다." if d.saved else "인쇄 작업을 프린터로 보냈습니다.", "폴더 열기" if d.saved else "", (lambda: show_file(d.saved)) if d.saved else None)

    # ----- edit -----
    def _swap(self, a, b):
        d = self.doc
        if d:
            old, extra, found, pic = d.data, d.extra, self.view.blanks, self.view.pic and self.view.pic.s
            shape = pic and (len(self.view.pages), len(self.view.prints.get(pic.page, ((),))[0]))
            to = a[-1][0] if a else old
            m = next((m for m in d.moves if (m.old is old and m.new is to) or (m.new is old and m.old is to)), None)
            typed = self._typed_in(m.news if m.new is old else m.pages) if m else {}
            if d.swap(a, b):
                same = d.data is old or any((x is old and y is d.data) or (y is old and x is d.data) for x, y in d.twins)
                if d.data is old:
                    self.view.show_items()
                else:
                    if m:
                        self._renumber({b: a for a, b in m.where.items()} if m.new is old else m.where, m)
                    self.view.load(d, True)
                    if same:
                        self._look_again([n for n in found if extra.get(n) != d.extra.get(n)], found)
                    elif m:  # Undoing a page content edit returns typed values to the earlier fields
                        self._carry(m, typed, m.new is old)
                    else:
                        d.draft, d.hands = {}, ()
                    self._thumbs()
                self._changed()
                if pic and d.data is not old and not (m and any(a != b for a, b in m.where.items())) and shape == (len(self.view.pages), len(_here.pagepic.find(self, pic.page)[0]) if pic.page < len(self.view.pages) else 0):
                    _here.pagepic.again(self, pic)  # Otherwise another picture may have taken its place
                if not same:
                    self._close_fill()
                elif self.panel_kind == "fill":  # Reflect in the panel the fields removed or changed by undo
                    self._show_fill()

    def undo(self):
        if self.doc and self.view.corners and self.view.corners.back():  # While drawing, undo only the last clicked vertex
            return
        w = self.focusWidget()
        if isinstance(w, QPlainTextEdit) and not isinstance(w, _Multi) and w.document().isRedoAvailable() and not w.document().isUndoAvailable():  # If undoing text in a note is followed by undoing the note itself, make redo bring back the note with its text
            while w.document().isRedoAvailable():
                w.redo()
        self._swap(self.doc.undo, self.doc.redo) if self.doc else None

    def redo(self):
        self._swap(self.doc.redo, self.doc.undo) if self.doc else None

    def copy_flowing(self):
        """Copy the selected text with the lines of each paragraph joined."""
        n, rects = self.view.selected_rects()
        s = self.view.selected_text(True)
        if s and self._bared_ok("복사", at=[(n, QRectF(QPointF(*r[:2]), QPointF(*r[2:]))) for r in rects]):
            QApplication.clipboard().setText(s)
            self.say("줄바꿈 없이 텍스트를 복사했습니다.")

    def copy(self):
        w = self.focusWidget()
        if isinstance(w, QLabel) and w.hasSelectedText():  # Notice text in the panel
            return QApplication.clipboard().setText(w.selectedText().replace("\u2028", "\n").replace("\u2029", "\n"))
        if hasattr(w, "copy") and w is not self.view:
            return w.copy()
        s = self.view.selected_text()
        if s:
            n, rects = self.view.selected_rects()
            if self._bared_ok("복사", at=[(n, QRectF(QPointF(*r[:2]), QPointF(*r[2:]))) for r in rects]):
                QApplication.clipboard().setText(s)
                self.say("텍스트를 복사했습니다.")
        elif self.view.pic:
            _here.pagepic.copy(self)
        elif self.view.selected():
            if not self._bared_ok("복사", at=[(m.page, area(m)) for m in self.view.selected()]):
                return
            mine, self.clip, left = self.view.selected(), [], 0
            for m in mine:
                over = [i for i in self._over(m) if not any(i is x for x in mine)]  # Paste the covers selected together with it
                if isinstance(m, (Picture, Text, Note)) and self._hides(m.page, area(m), over):
                    if not isinstance(m, Picture):  # Text cannot have only the covered part removed
                        left += 1
                        continue
                    m = Picture(m.page, m.x, m.y, m.w, m.h, self._veil(m, over), m.angle, stamp=m.stamp, part=m.part, burnt=True)  # Edited text also carries the covered content as text, so move it only as an image
                got = [m]
                hides = [engine._box(i) for i in self._over(m) if isinstance(i, Mask) and i.page == m.page] if isinstance(m, Ink) else ()
                if hides:  # Pen lines, shapes and measurements move as an image with the covered part cut out, even if the cover was selected too
                    from .. import shapes
                    with FZ:
                        got = shapes.uncovered(m, hides)
                    left += got != [m]
                elif isinstance(m, Mask) and m.png and not m.block and self._hides(m.page, area(m), over):  # An image that fills the background also holds the covered content
                    got = [dataclasses.replace(m, png=self._veil(Picture(m.page, m.x, m.y, m.w, m.h, m.png), over))]
                    left += 1
                self.clip += copy.deepcopy(got)
            if not self.clip:
                QApplication.clipboard().clear()  # Keep previously copied original text from being pasted
                return self.say("가린 내용은 복사할 수 없습니다.")
            self.clip_id, mime = os.urandom(8).hex().encode(), QMimeData()
            mime.setData(CLIP, self.clip_id)
            one = self.view.selected()[0]
            if len(self.clip) == 1 and isinstance(one, Picture):  # Allow pasting into other programs too
                im = QImage.fromData(self._veil(one, self._over(one)))  # Other programs do not receive the angle, so put it in as rotated
                if one.alpha < 1 and not self._hides(one.page, area(one), self._over(one)):
                    im = QImage.fromData(engine.faded(one.png, one.alpha))
                mime.setImageData(im.transformed(QTransform().rotate(one.angle), Qt.SmoothTransformation) if one.angle else im)
            elif len(self.clip) == 1 and isinstance(one, Text) and not self._hides(one.page, area(one), self._over(one)):
                mime.setText(one.text)
            QApplication.clipboard().setMimeData(mime)
            self.say(("가린 내용을 제외하고 복사했습니다." if left else "복사했습니다.") + " 붙여넣으면 현재 페이지에 삽입됩니다.")

    def paste(self, at=None):
        """at is the page to paste into. Without it, paste into the page being viewed."""
        w = self.focusWidget()
        if hasattr(w, "paste") and w is not self.view:
            return w.paste()
        m = QApplication.clipboard().mimeData()
        n = self.view.current() if at is None else at
        page = self.view.pages[n]
        if m is not None and getattr(self, "clip", None) and m.hasFormat(CLIP) and bytes(m.data(CLIP).data()) == self.clip_id:
            new = copy.deepcopy(self.clip)
            for x in new:
                x.page = n
                if hasattr(x, "group"):
                    x.group = ""
                if getattr(x, "block", 0):  # Make the mosaic pattern anew from how it looks where it is placed
                    x.png = b""
                if hasattr(x, "uid"):  # It is a different object from the copied one
                    x.uid = Mask(0, 0, 0, 0, 0).uid
                if isinstance(x, Mask):  # The text-removed look is correct only where it was first erased. Elsewhere cover as shown on screen
                    x.spot = ()
                if isinstance(x, Ink):
                    x.points = [(a + 10, b + 10) for a, b in x.points]
                else:
                    x.x, x.y = x.x + 10, x.y + 10
            self.view.add(new)
            self.clip = copy.deepcopy(new)
            return
        if m is None:
            return self.say("붙여넣을 내용이 없습니다.")
        if m.hasUrls() and m.urls() and Path(m.urls()[0].toLocalFile()).suffix.lower() in convert.IMG:
            r = load_image(self, self.store, m.urls()[0].toLocalFile())
        elif m.hasImage():
            from PIL import Image
            q = QApplication.clipboard().image().convertToFormat(QImage.Format_RGBA8888)
            r = add_image(self, self.store, Image.frombytes("RGBA", (q.width(), q.height()), bytes(q.constBits()), "raw", "RGBA", q.bytesPerLine()), "붙여넣은 이미지")
        elif any(u.isLocalFile() for u in m.urls()):  # Inserting it as text would leave the file path and Windows user name in the document
            return self.say("파일은 붙여넣을 수 없습니다. '파일 삽입'을 사용하세요.", "파일 삽입", self.insert_file)
        elif m.hasText() and m.text().strip():
            st, x = self.view.look, min(60, page.w / 8)
            rows = blanks.wrap(m.text().replace("\r", "").replace("\t", "  ").rstrip(), page.w - 2 * x, st["size"], fonts.by_menu(st["font"], st["bold"]))
            h = len(rows) * st["size"] * engine.LINE
            self.view.add([Text(n, x, max(x, min(page.h / 3, page.h - x - h)), "\n".join(rows), st["font"], st["size"], st["color"], st["bold"])])
            if h > page.h - 2 * x:
                self.say("텍스트가 페이지를 벗어나 일부가 잘립니다.", "실행 취소", self.undo)
            return self.tool("select", True)
        else:
            return self.say("붙여넣을 내용이 없습니다.")
        if r:
            self._put_image(r, n, page.w / 2, page.h / 2)

    def _put_image(self, r, n, x, y):
        png = library.image_bytes(r)
        pm = QPixmap()
        pm.loadFromData(png)
        w = min(r["mm"] * MM, self.view.pages[n].w * .8)
        h = w * pm.height() / pm.width()
        self.tool("select")
        self.view.add([Picture(n, x - w / 2, y - h / 2, w, h, png, stamp=bool(r.get("stamp")))])

    def delete(self):
        ms = self.view.selected()  # Clicking the list clears the document selection, so if there is one it was selected later
        if ms:
            self.view.remove(ms)
        elif self.view.pic:
            _here.pagepic.remove(self)
        elif self.focusWidget() is self.thumbs:
            self.delete_pages()

    def _redraw_ok(self, jobs, data=None, beside=()):
        """When a scanned page means even unchanged text gets redrawn, show what will be redrawn and ask."""
        new = self._heavy(lambda: textedit.redrawn(data or self.doc.data, jobs, beside))
        more = f"\n외 {len(new) - 8}곳" if len(new) > 8 else ""
        return not new or ask(self, "스캔 페이지에서 텍스트를 수정하면 주변 텍스트도 인식해 다시 넣습니다.\n아래 텍스트가 원본과 일치하면 계속하세요.\n\n" + "\n".join(new[:8]) + more, "계속 편집")

    def _edit_line(self, line, new):
        doc, notes, loose = self.doc, [], []

        def go():
            if self.doc is not doc:
                return
            if textedit.hidden_after(self.doc.items, line.page, line.rect, line.rect[2]):
                raise EditError(textedit.LOCKED)
            ln, to, base, gone = line, new, self.doc.data, []  # gone is previously edited text to be merged into one with the new text
            if line.parts:
                from .. import patch
                got = patch.share(line, new)
                if got and isinstance(got[0], Patch):
                    self.view.retext(*got)
                    return self.say("텍스트를 수정했습니다.", "실행 취소", self.undo)
                if got:
                    ln, to = dataclasses.replace(line, index=got[0], text=got[1], parts=()), got[2]
                else:  # If the change spans page content and edited text, merge first
                    gone = [m for m in self.doc.items if isinstance(m, Patch) and any(m is p[0] for p in line.parts)]
                    base = self._heavy(lambda: engine.render(self.doc.data, gone), slow=True)
            beside = [copy.copy(m) for m in self.doc.items if isinstance(m, Patch) and not any(m is g for g in gone)] + [m for m in self.doc.items if isinstance(m, Mask)]
            job = ln.page, ln.index, ln.text, to
            styled = line.look and to.strip()
            if styled:
                box = self._heavy(lambda: textedit.spread(base, ln, to))
                if any(isinstance(m, Mask) and m.page == ln.page and m.x < box[2] and box[0] < m.x + m.w and m.y < box[3] and box[1] < m.y + m.h for m in self.doc.items):
                    raise EditError("새 텍스트가 가리거나 지운 영역과 겹쳐 변경 사항이 적용되지 않았습니다. 텍스트 크기를 줄이거나 내용을 더 짧게 입력하세요.")
            end = [max(line.rect[2], box[2])] if styled else self._heavy(lambda: textedit.reach(base, [job], beside)).values()
            if textedit.hidden_after(self.doc.items, line.page, line.rect, *end):
                raise EditError("가리거나 지운 영역에 새 텍스트가 겹쳐 변경 사항을 적용하지 않았습니다. 텍스트를 더 짧게 입력하세요.")
            if tr("_날인") in self.doc.name and not ask(self, "파일 이름에 '_날인'이 있습니다.\n본문을 편집하면 날인 후에 변경된 문서로 보일 수 있습니다. 계속 편집할까요?", "계속 편집"):
                return
            if not self._redraw_ok([job], base, beside):
                return
            data = self._heavy(lambda: textedit.edit_line(base, ln, to, notes, loose, beside), slow=self._on_scan([line.page]))  # Leave items as they are and fix only the page content
            found, was = self.view.blanks, self.doc.data
            self.doc.push()
            self.doc.data = data
            self.doc.kinds.add(str)
            left = [m for m in self.doc.items if not any(m is g for g in gone)]
            for m, at in zip((m for m in left if isinstance(m, Patch)), beside):
                m.x, m.y = at.x, at.y  # Pushed to the right because the new text is longer
            self.doc.items = left + loose  # Text added to a scanned page is merged on save
            self.view.load(self.doc, True)
            self._follow([line.page], found, was)
            if loose:
                self.view.show_items(loose)
            self._thumbs([line.page])
            self._changed()
            self.say("텍스트를 수정했습니다." + "".join(notes) + ("" if loose or line.exact or "font" in (line.look or {}) else " 원본 글꼴을 사용할 수 없어 비슷한 글꼴을 적용했습니다."), "실행 취소", self.undo)
        self.todo = go
        QTimer.singleShot(0, lambda: self.todo and self._safe(lambda: None))

    # ----- find -----
    def open_find(self):
        self.findbar.show()
        self.fq.setFocus()
        self.fq.selectAll()

    def close_find(self):
        if self.findbar.isVisible():
            self.view.setFocus()  # If focus goes to the page list, pressing Delete deletes a page
        self.findbar.hide()
        if self.hit_list:
            self.hit_list.hide()
        self.list_btn.setChecked(False)
        self.hits, self.hit = [], -1
        self.fcount.setText("")
        self.view.mark(0, [])

    def find_next(self, step=1, at=None):
        q = self.fq.text()
        if not q.strip():
            return
        first = not self.hits  # Only needs to be able to return to where the search started
        if first:
            self.hits = self._find_all(q)
            cur = self.view.current() if at is None else at
            self.hit = next((i for i, h in enumerate(self.hits) if h[0] >= cur), 0) - step
        if not self.hits:
            self.fcount.setText("없음")
            if self.hit_list:
                self.hit_list.clear("검색 결과가 없습니다.")
            scan = self._heavy(lambda: any(ocr.scans(self.doc.data)), "검색하는 중입니다.")
            return self.say("검색 결과가 없습니다." + (" 스캔한 페이지는 검색되지 않습니다." if scan else ""), "텍스트 인식(OCR)" if scan else "", self.read_scan if scan else None)
        self.show_hit((self.hit + step) % len(self.hits), first)

    @property
    def hits(self):
        return self._hits

    @hits.setter
    def hits(self, v):
        """When the found results change, the result list changes too."""
        self._hits = v
        if getattr(self, "hit_list", None):
            self.hit_list.stale(v)

    def list_hits(self):
        """Open or close the search result list. If not searched yet, search first."""
        on, q = self.list_btn.isChecked(), self.fq.text()
        if on and not self.hit_list:
            from .hits import Hits
            self.hit_list = Hits(self)
            self.findbar.parentWidget().layout().insertWidget(2, self.hit_list)
        self.hit_list.setVisible(on)
        if on and q.strip() and not self.hits:
            self.find_next()
        if not on:
            self.hit_list.clear("")
        elif self.hits or not q.strip():
            self.hit_list.stale(self.hits)

    def show_hit(self, k, first=False):
        """Go to the k-th result."""
        self.hit = k
        h = self.hits[k]
        if self.hit_list:
            self.hit_list.at(k)
        self.fcount.setText(f"{self.hit + 1} / {len(self.hits)}")
        self.view.mark(h[0], h[1] if isinstance(h[1], list) else [h[3]])
        if first:  # Note it even if the first result is on the current screen. Otherwise there is nowhere to return to after several searches
            self.view.trail.leave(self.view.place())
        self.view.show_rect(h[0], h[3])

    def gone_fields(self):
        """[(page, rectangle)] of the original values of form fields whose value was changed or cleared."""
        return [(n, r) for n, x in self.view.unseen for y, r, *_ in self.view.fields(n) if x == y]

    def _find_all(self, q):
        """Search the page content and unsaved text. Exclude covered parts. Unsaved text holds (text, line) instead of a line number."""
        def search():
            ns = textedit.noted(self.doc.data)  # Fields and annotations must be searched apart from page content so they do not mix with printed text beside them
            out = textedit.find(self.doc.data, q, split=True, body=ns)
            if ns:
                from .. import fieldedit
                out = sorted(out + fieldedit.find(self.doc.data, q, ns), key=lambda h: (h[0], *getattr(h[1], "spot", fieldedit.spot(h[3]))))
            return out
        out = self._heavy(search, "검색하는 중입니다.")
        gone = self.gone_fields()
        out = [h for h in out if not any(h[0] == n and r.contains(engine.fitz.Point((q[0] + q[2]) / 2, (q[1] + q[3]) / 2)) for n, r in gone for q in [h[3]])]
        rx, ms = textedit.pattern(q), {}
        for m in self.doc.items:
            if isinstance(m, Mask):
                ms.setdefault(m.page, []).append(m)

        def covered(n, r, masks):
            x, y = (r[0] + r[2]) / 2, (r[1] + r[3]) / 2
            return any(m.page == n and m.x <= x <= m.x + m.w and m.y <= y <= m.y + m.h for m in masks)
        out, more = [h for h in out if not any(covered(h[0], r, ms.get(h[0], ())) for r in (h[1] if isinstance(h[1], list) else [h[3]]))], []
        for at, m in enumerate(self.doc.items):
            if isinstance(m, Text):
                key, later = fonts.by_menu(m.font, m.bold), [x for x in self.doc.items[at:] if isinstance(x, Mask)]
                for k, ln in enumerate(m.text.split("\n")):
                    fs = [*rx.finditer(ln)]
                    xs = [0, *itertools.accumulate(fonts.width(c, *key) for c in ln)] if fs else ()  # Position of each character from the start of the line
                    for f in fs:
                        left, y = m.x + engine.rows_of(m)[k][0], m.y + k * m.size * engine.LINE
                        r = engine.turned(m, (left + xs[f.start()] * m.size, y, left + xs[f.end()] * m.size, y + m.size * engine.LINE))
                        if not covered(m.page, r, later):
                            more.append((m.page, (m, k), f.start(), r, ln, f.end()))
            elif isinstance(m, Patch):
                later, fs = [x for x in self.doc.items[at:] if isinstance(x, Mask)], [*rx.finditer(m.text)]
                if fs:
                    from .. import patch
                    xs = [patch.start(m) + v for v in patch.pens(m.text, patch.tuned(m))[0]] + [m.x + m.w]
                for f in fs:
                    a, b = xs[f.start()] if f.start() else m.x, xs[f.end()]
                    if not covered(m.page, r := (a, m.y, b, m.y + m.h), later):
                        more.append((m.page, (m, 0), f.start(), r, m.text, f.end()))
        return sorted(out + more, key=lambda h: (h[0], h[3][1], h[3][0])) if more else out

    def _replace(self, hs):
        """Return the replacement result messages line by line. None if cancelled on a scanned page."""
        hs, typed, veiled, barred, retype = self.view.retyped(hs, self.fr.text())
        inside, data, own = {}, self.doc.data, [h for h in hs if not isinstance(h[1], (int, list, tuple))]
        if own:  # A form field's value is changed in the field, not in the page content
            from .. import fieldedit
            inside, hid, stuck = self._heavy(lambda: fieldedit.plan(self.doc.data, own, self.fr.text(), self.doc.items))
            hs, veiled, barred = [h for h in hs if isinstance(h[1], (int, list, tuple))], veiled + hid, barred + stuck
        new, body, over = self.fr.text(), [h for h in hs if isinstance(h[1], int)], [h for h in hs if isinstance(h[1], tuple)]
        notes, locked = [], []
        beside = [copy.copy(m) for m in self.doc.items if isinstance(m, Patch)] + [m for m in self.doc.items if isinstance(m, Mask)]
        end = self._heavy(lambda: textedit.reach(data, textedit.jobs(body, new), beside)) if any(isinstance(m, Mask) for m in self.doc.items) else {}
        lines = {(h[0], h[1]) for h in body if textedit.hidden_after(self.doc.items, h[0], h[3], end.get((h[0], h[1]), 0))}
        left, apart = [h for h in body if (h[0], h[1]) in lines], len(hs) - len(body) - len(over)
        body, seen = [h for h in body if (h[0], h[1]) not in lines], over
        over = [h for h in over if not self._hides(h[0], area(h[1][0]), self.doc.items if isinstance(h[1][0], Patch) else self._over(h[1][0]))]  # Replacing covered text would push covered characters outside the cover
        left += [h for h in seen if h not in over]
        left += veiled
        none = not (body or over or typed or inside)
        if barred and none:
            s = barred[0][0]
            raise EditError(s if s.endswith((".", ")")) else f"{s}{forms.josa_of(s, '은')} 바꿀 수 없습니다.")
        if left and none:
            raise EditError("가리거나 지운 부분이 있는 줄입니다. 문서를 저장한 뒤 저장된 파일을 다시 열어 수정하세요.")
        if apart and none:
            raise EditError("두 줄이나 여러 셀에 걸친 텍스트는 한 번에 바꿀 수 없습니다. '본문 편집'을 선택한 뒤 수정할 줄을 하나씩 클릭해 편집하세요.")
        if body:
            if not self._redraw_ok(textedit.singles(body, new), data, beside):
                return None
            before, locked = data, []
            data = self._heavy(lambda: textedit.replace(before, body, new, notes, beside, locked), slow=self._on_scan({h[0] for h in body}))
            if locked and len(locked) == len(body) and not (over or typed or inside):
                textedit.replace(before, locked, new, None, beside)  # Raises the reason the line can't be edited
            body = [h for h in body if h not in locked]
        pages = {h[0] for h in body}
        if inside:
            done = data
            data, more = self._heavy(lambda: fieldedit.retext(done, {k: s for k, (s, _) in inside.items()}))
            pages |= more
        items, was = self.doc.items, copy.deepcopy(self.doc.items)
        try:
            for m, at in zip((m for m in items if isinstance(m, Patch)), beside):
                m.x, m.y = at.x, at.y
            for h in sorted(over, key=lambda h: h[2], reverse=True):  # Replace from the back so earlier positions do not shift
                m, k = h[1]
                ls = m.text.split("\n")
                ls[k] = ls[k][:h[2]] + new + ls[k][h[5]:]
                if isinstance(m, Patch):
                    self.view.refit(m, "\n".join(ls))
                else:
                    pinned(m, lambda: setattr(m, "text", "\n".join(ls)))
            self.doc.items = retype(items)
        except EditError:
            for i, old in zip(items, was):  # Found results point to these items, so restore only their content instead of making new ones
                vars(i).update(vars(old))
            self.view.show_items()
            raise
        self.doc.push(was)
        if body or inside:
            found, was = self.view.blanks, self.doc.data
            if not body:  # The page content is unchanged, so keep typed values even on undo
                self.doc.twins = [t for t in self.doc.twins if any(t[0] is s[0] for s in self.doc.undo)] + [(was, data)]
            self.doc.data = data
            self.doc.kinds.add(str)
            self.view.load(self.doc, True)
            self._follow(pages, found, was)
            self._thumbs(sorted(pages))
            if inside and self.panel_kind == "fill":
                self._show_fill()
        else:
            self.view.show_items()
        for g in typed:
            self._filled_here(g)
        self._changed()
        why = [f"가리거나 지운 부분이 있는 줄 {len(left)}개"] * bool(left) + [f"두 줄이나 여러 셀에 걸친 텍스트 {apart}곳"] * bool(apart)
        if locked:
            ps = sorted({h[0] + 1 for h in locked})
            why.append(f"편집할 수 없는 텍스트 {len(locked)}곳({', '.join(map(str, ps[:8]))}페이지{' 등' if len(ps) > 8 else ''})")
        why += [f"{s} {k}개" if not s.endswith((".", ")")) else f"형식에 맞지 않는 입력란 {k}개" for s, k in barred]
        done, kept = len(body) + len(over) + sum(map(len, typed.values())) + sum(len(x) for _, x in inside.values()), len(left) + apart + len(locked) + sum(k for _, k in barred)
        out = [f"{done}곳을 바꿨고 {kept}곳은 바꾸지 않았습니다.", "바꾸지 않은 항목: " + ", ".join(why)] if why else [f"{done}곳을 바꿨습니다."]
        return out + ([notes[0].strip()] if len(notes) == 1 else [f"텍스트 {len(notes)}줄이 길어져 여백이나 표의 선을 넘거나 옆 텍스트와 겹칩니다."] if notes else [])

    def replace_one(self):
        if not self.hits:
            return self.find_next()
        h, i, q = self.hits[self.hit], self.hit, self.fq.text()
        done = self._replace([h])
        if not done:
            return
        self.hits = self._find_all(q)
        self.hit = min(i + len(textedit.pattern(q).findall(self.fr.text())), len(self.hits)) - 1  # If the replacement contains the search term again, skip it
        self.find_next() if self.hits else self.fcount.setText("모두 바꾸기 완료")
        if len(done) > 1:
            self.say("\n".join(done), "실행 취소", self.undo)

    def replace_all(self):
        if not self.hits:
            self.find_next()
        if self.hits and ask(self, f"검색 결과 {len(self.hits)}곳을 모두 바꿀까요?\n바꿀 내용: '{raw(self.fr.text())}'", "모두 바꾸기"):
            done = self._replace(self.hits)
            if not done:
                return
            self.hits = []
            self.fcount.setText("")
            self.say("\n".join(done), "실행 취소", self.undo)

    # ----- page -----
    def _thumbs(self, only=None):
        t, n = self.thumbs, len(self.view.pages)
        if only is None or t.count() != n:
            keep = t.verticalScrollBar().value()
            t.blockSignals(True)  # Keep the selection change from clearing the list from being taken as an arrow-key move to another page
            t.clear()
            t.blockSignals(False)
            blank = QPixmap(118, 150)
            blank.fill(QColor("#f4f6f8"))
            for i in range(n):
                it = QListWidgetItem(QIcon(blank), str(i + 1))
                it.setTextAlignment(Qt.AlignHCenter)
                it.setData(Qt.UserRole, i)
                it.setSizeHint(QSize(156, 184))
                t.addItem(it)
            t.verticalScrollBar().setValue(keep)
            only = range(n)
        if self.page_total.text() != f"/ {n}":
            self.page_total.setText(f"/ {n}")
            self._fit_bar()  # A longer page count pushes buttons outside the window
        self.thumb_queue = list(only)
        self.thumb_timer.start()
        self._paged(self.view.current())

    def _thumb(self):
        if not self.thumb_queue or not self.doc:
            return
        if self.view.queue or not FZ.acquire(blocking=False):  # Draw the large view first
            return self.thumb_timer.start(40)
        try:
            seen = {self.thumbs.row(self.thumbs.itemAt(QPoint(70, y))) for y in range(10, self.thumbs.viewport().height(), 60) if self.thumbs.itemAt(QPoint(70, y))}
            n = next((i for i in self.thumb_queue if i in seen), None)
            if not self.view.resting(.25 if n is not None else .8):  # Drawing while typing or dragging makes the screen stutter. Pages not visible in the list wait longer before drawing
                return self.thumb_timer.start(80)
            n = self.thumb_queue[0] if n is None else n
            self.thumb_queue.remove(n)
            page, r = self.view.pages[n], self.devicePixelRatioF()
            k = min(118 / page.w, 150 / page.h) * r
            im = self._thumb_page(n, k)
            full = QPixmap(int(120 * r), int(152 * r))
            full.fill(Qt.transparent)
            from PySide6.QtGui import QPainter
            q = QPainter(full)
            x, y = (full.width() - im.width()) // 2, (full.height() - im.height()) // 2
            q.drawPixmap(x, y, im)
            q.save()  # Show covers and added items too
            q.setClipRect(x, y, im.width(), im.height())
            q.translate(x, y)
            q.scale(k, k)
            for o in (o for o in self.view.overlays() if o.m.page == n and o is not self.view.ghost and o is not self.view.temp):
                q.save()
                q.translate(o.pos())
                o.draw(q)
                q.restore()
            q.restore()
            q.setPen(QColor(theme.EDGE))
            q.drawRect(x, y, im.width() - 1, im.height() - 1)
            q.end()
            full.setDevicePixelRatio(r)
            ic = QIcon(full)
            ic.addPixmap(full, QIcon.Selected)  # Keep the selected page picture from being tinted blue. Chosen draws the border
            self.thumbs.item(n).setIcon(ic)
        except Exception as e:
            library.log_error(e)
        finally:
            FZ.release()
        self.thumb_timer.start(1)

    def _thumb_page(self, n, k):
        """Page picture for the list. Recently drawn ones are kept and reused."""
        key, old = (self.view.fdoc, self.view.faces.get(n, 0), k), self.thumb_base.pop(n, None)
        if not old or old[0][0] is not key[0] or old[0][1:] != key[1:]:
            pm = self.view.fdoc[n].get_pixmap(matrix=engine.fitz.Matrix(k, k), alpha=False)
            old = key, QPixmap.fromImage(QImage(pm.samples, pm.width, pm.height, pm.stride, QImage.Format_RGB888))
        self.thumb_base[n] = old
        while len(self.thumb_base) > 40:
            self.thumb_base.popitem(last=False)
        return old[1]

    def _selected(self, *_):
        """The list selection or the row that arrow keys start from changed."""
        if self.still:
            return
        if QApplication.mouseButtons():  # If dragging to move or selecting several, sync after it ends
            return self.choose_timer.start()
        self._chosen()

    def _chosen(self, it=None, now=False):
        """Keep the current page always included in the list selection. If they differ, a page not on screen gets deleted.
        it is what was clicked, and now is for just before delete or rotate, when the screen should move as little as possible."""
        t, cur = self.thumbs, self.view.current()
        if self.still or not self.view.pages or t.count() != len(self.view.pages):
            return
        on, row = {t.row(i) for i in t.selectedItems()}, t.row(it) if it else t.currentRow()
        if not on:
            self._only(row if it else cur)
            return self._thumb_go(row) if it else None
        n = next((i for i in ((cur, row) if now else (row, cur)) if i in on), None)
        if n is None:
            n = min(on, key=lambda i: abs(i - row))
        if it or n != cur:
            self._thumb_go(n)
        elif now:
            self._mark(n)
        self._count_pages()

    def _thumb_go(self, n):
        """Go to the page picked in the list. Leave the list selection as is."""
        self.view.let_pic()  # So that Delete is for the page
        if self.view.selected():
            self.view.scene().clearSelection()
        self.still = True
        try:
            if abs(n - self.view.current()) > 1:
                self.view.leap(lambda: self.view.go(n))
            else:
                self.view.go(n)
        finally:
            self.still = False
        self._mark(n)

    def _paged(self, n):
        """The current page changed."""
        if self.still:
            return
        on = [self.thumbs.row(i) for i in self.thumbs.selectedItems()]
        if n < self.thumbs.count() and (on != [n] if self.side.isHidden() else n not in on):  # If several pages were selected and we moved to another page, clear the selection
            self._only(n)
        elif n != self.numbered or not self._typing() or self.focusWidget() is not self.page_no:  # If the cursor is in the number field and the page is the same, do not erase the number being typed
            self._mark(n)

    def _mark(self, n):
        """Match the number and the list row where arrow keys start to the current page."""
        self.page_no.setText(str(n + 1))
        self.numbered = n
        if n < self.thumbs.count() and self.thumbs.currentRow() != n:
            was, self.still = self.still, True
            self.thumbs.setCurrentRow(n, QItemSelectionModel.SelectionFlag.NoUpdate)
            self.still = was

    # ----- number input -----
    def _typing(self):
        """Whether a number was typed but Enter not yet pressed. No longer so once input is cancelled or _mark rewrites the number."""
        return hasattr(self, "page_no") and self.page_no.isModified()

    def _typed(self):
        """The page of the typed number. None if there is no such number."""
        s = self.page_no.text().strip()
        n = int(s[-9:]) if s.isdecimal() and not s[:-9].strip("0") else 0  # A very long digit string cannot be converted with int
        return n - 1 if 1 <= n <= len(self.view.pages) else None

    # A typed number remains only while the cursor is in the number field. Enter or opening a menu goes to that page; clicking elsewhere reverts it.
    # If a half-typed number stayed, menus and buttons would delete different pages.
    def _reach_number(self, e):
        QLineEdit.focusInEvent(self.page_no, e)
        self.reached = e.reason() == Qt.MouseFocusReason

    def _pick_number(self, e):
        """On the first click in the number field, select the whole number so a new one can be typed right away."""
        QLineEdit.mousePressEvent(self.page_no, e)
        if self.reached:
            self.reached = False
            QTimer.singleShot(0, self.page_no.selectAll)

    def _left_number(self, e):
        QLineEdit.focusOutEvent(self.page_no, e)
        if e.reason() == Qt.MenuBarFocusReason:
            self._settle()
        elif self._typing() and e.reason() not in (Qt.ActiveWindowFocusReason, Qt.PopupFocusReason):
            self._mark(self.view.current())

    def changeEvent(self, e):
        """If you click elsewhere before the window is activated, the number field gets no focus-out signal."""
        super().changeEvent(e)
        if e.type() == QEvent.ActivationChange and self.isActiveWindow():
            QTimer.singleShot(0, self, self._outside)  # Not called if the window is gone meanwhile
        if e.type() == QEvent.ActivationChange and self._typing() and self.focusWidget() is not self.page_no:
            self._mark(self.view.current())

    def _settle(self):
        """Go to the page of the number being typed. Called when a menu opens."""
        if self._typing():
            self._go_typed()

    def _go_typed(self):
        n = self._typed()
        if n is None:
            self._mark(self.view.current())
            return self.say(self._no_page())
        self.view.leap(lambda: self.view.go(n))
        self._only(n)

    def _no_page(self):
        return f"1~{len(self.view.pages)} 사이의 페이지 번호를 입력하세요."

    def _go_page(self):
        s = self.page_no.text()
        self.view.setFocus()
        self.page_no.setText(s)
        self._go_typed()

    def turn(self, go):
        """Move pages. Clear a multi-selection in the list so delete and rotate apply to the page moved to."""
        self.view.setFocus()
        go()
        self._only(self.view.current())

    def _only(self, n):
        """Select only this page in the list."""
        self._select([n])
        self._mark(n)

    def _select(self, ps):
        """Select only these pages in the list."""
        t, P, cur = self.thumbs, QItemSelectionModel.SelectionFlag, self.view.current()
        self.still = True
        for i, p in enumerate(p for p in ps if p < t.count()):
            t.setCurrentRow(p, P.Select if i else P.ClearAndSelect)
        if cur in ps:
            t.setCurrentRow(cur, P.NoUpdate)
        self.still = False
        self._count_pages()

    def _count_pages(self):
        """Write in the delete, duplicate, extract and rotate menu names how many pages they apply to."""
        n = 0 if not self.doc else 1 if self.side.isHidden() else max(1, len(self.thumbs.selectedItems()))
        for k, t in (("del_page", "삭제"), ("copy_page", "복제"), ("extract", "추출")):
            self.acts[k].setText(f"선택한 페이지 {n}개 {t}" if n > 1 else f"이 페이지 {t}" if n else f"선택한 페이지 {t}")
        for k, t in (("rot_r", "오른쪽으로 회전"), ("rot_l", "왼쪽으로 회전")):
            self.acts[k].setText(f"선택한 페이지 {n}개 {t}" if n > 1 else t)

    def picked_pages(self):
        """Pages to delete, rotate or extract. The page shown by the on-screen number is always included. If the list is collapsed, only that page."""
        if self._typing():  # If a number was typed without Enter, go to that page first
            if self._typed() is None:
                self._mark(self.view.current())
                raise EditError(self._no_page())
            self._go_page()
        if self.side.isHidden():
            return [self.view.current()]
        self._chosen(now=True)
        return sorted(self.thumbs.row(i) for i in self.thumbs.selectedItems())

    def _selection_acts(self, every=False):
        """Actions available on drag-selected text (name, icon, function). With every, return all, including those for the right-click menu."""
        v = self.view
        k, rects = v.selected_rects()

        def mark():
            st = v.marker
            v.drop_selection()
            v.put_lit([Ink(k, [(r[0], (r[1] + r[3]) / 2), (r[2], (r[1] + r[3]) / 2)], st["color"], (r[3] - r[1]) * .9, True) for r in rects], True)

        def hide():
            v.drop_selection()
            v.mask_over([Mask(k, r[0], r[1], r[2] - r[0], r[3] - r[1]) for r in rects])

        def wipe():
            v.drop_selection()
            v.wipe(k, rects)
        out = [("복사", "copy", self.copy), ("형광펜", "marker", mark), ("밑줄", "under", lambda: v.strike("under")), ("취소선", "strike", lambda: v.strike("strike")), ("가리기", "mask", hide)]
        if len(rects) > 1:
            out.insert(1, ("줄바꿈 없이 복사", "flow", self.copy_flowing))
        return out + [("모자이크", "mosaic", lambda: v.mosaic(k, rects)), ("지우기", "erase", wipe)] if every else out

    def _context(self, n, pt, where):
        """Menu matching what was right-clicked in the document."""
        from PySide6.QtWidgets import QMenu
        m, v = QMenu(self), self.view

        def add(text, fn):
            m.addAction(text, lambda: self._safe(fn))
        ms = v.selected()
        data = self.doc.data
        with FZ:
            pic = None if ms else ops.image_at(data, n, *pt)
        b = v.blank_of(ms[0]) if len(ms) == 1 else None  # For a filled field, clicking the inserted value also works
        if not ms and v.show_blanks and v.mode in ("select", "text"):
            b = next((x for x in v.all_blanks(n) if x.rect[0] <= pt[0] <= x.rect[2] and x.rect[1] <= pt[1] <= x.rect[3]), None)
        if ms:
            add("복사", self.copy)
            if all(isinstance(x, Picture) for x in ms):
                add("이미지로 저장" if len(ms) == 1 else f"선택한 이미지 {len(ms)}개를 이미지로 저장", lambda: _here.picsave.save(self, ms))
            if len(ms) == 1 and isinstance(ms[0], (Text, Patch)):
                add("텍스트 편집", lambda: v.rewrite(ms[0]))
            if len(ms) == 1 and isinstance(ms[0], Text):
                add("서식 복사", self.copy_style)
            if all(type(x) is Picture for x in ms):
                from .restamp import menus
                menus(self, m, ms)
            add("맨 앞으로 가져오기", lambda: self._stack(ms, True))
            add("맨 뒤로 보내기", lambda: self._stack(ms, False))
            add("삭제", self.delete)
            m.addSeparator()
        elif v.selected_text() and v.sees_selection():
            for t, _, f in self._selection_acts(True):
                add(t, f)
            m.addSeparator()
        if not ms and v.mode in ("select", "body") and v._line_under(n, QPointF(*pt), True):
            add("이 줄 편집", lambda: v.edit_at(n, QPointF(*pt)))
            m.addSeparator()
        if not ms and v.mode in ("select", "body"):
            from .gridwork import menu
            menu(self, m, n, pt)
        if pic and not ms and _here.pagepic.menu(self, m, n, QPointF(*pt)):
            pic = None
        if pic:  # One that is not in the page content itself, such as in a stamp annotation
            look = lambda: self._look(*pic, n, self._image_box(n, *pt), self.doc.items)

            def copy_image():
                if self._bared_ok("복사", at=[(n, self._image_box(n, *pt))]):
                    QApplication.clipboard().setImage(QImage.fromData(look()[0]))
                    self.say("이미지를 복사했습니다.")
            add("이미지로 저장", lambda: self._save_image(*look(), n, self._image_box(n, *pt)))
            add("이미지 복사", copy_image)
            m.addSeparator()
        if b:
            add("이름 바꾸기", lambda: self._rename_blank(b))
            if b.kind == "stamp":
                add("텍스트 입력란으로 바꾸기", lambda: self._put_blank(b, f"'{raw(b.label)}'에 텍스트를 입력할 수 있습니다.", kind="text"))
            elif b.kind != "check" and not b.parts:
                add("도장 또는 서명 입력란으로 바꾸기", lambda: self._put_blank(b, f"'{raw(b.label)}'에 도장이나 서명 이미지를 넣을 수 있습니다.", kind="stamp", cell=True))
            add("입력란 삭제", lambda: self._put_blank(b, "입력란을 삭제했습니다.", kind=GONE))
            m.addSeparator()
        add("붙여넣기", lambda: self.paste(n))
        add("부분 캡처", lambda: self.tool("snip"))
        if not ms:
            add("메모 추가", lambda: self.put_note(n, *pt))
        m.addSeparator()
        v._at(n, True)  # The clicked page is the current page
        self._only(n)
        for name in ("rot_r", "rot_l", "copy_page", "crop", "extract", "del_page"):  # The menu above reads k when clicked, so use another name
            m.addAction(self.acts[name])
        m.exec(where)

    def _stack(self, ms, front):
        """Change the front-to-back order of overlapping objects."""
        self.doc.push()
        rest = [i for i in self.doc.items if not any(i is x for x in ms)]
        self.doc.items = rest + ms if front else ms + rest
        if front and self.doc.hands:  # Also above values typed and not yet applied
            *who, lay = self.doc.hands
            self.doc.hands = *who, {g: [x for x in xs if x[0] not in map(_name, ms)] for g, xs in lay.items()}
        self.view.show_items(ms)
        self._changed()

    def _over(self, m):
        """Items placed later than m."""
        return self.doc.items[next(k for k, i in enumerate(self.doc.items) if i is m) + 1:]

    @staticmethod
    def _hides(n, r, items):
        """Whether any cover, mosaic or erase among items overlaps rectangle r on the page."""
        return any(isinstance(m, Mask) and m.page == n and area(m).intersects(r) for m in items)

    def _image_box(self, n, x, y):
        """Rectangle on the page occupied by the image found by ops.image_at."""
        with FZ:
            p = self.view.fdoc[n]
            rs = [engine.fitz.Rect(im["bbox"]) * p.rotation_matrix for im in p.get_image_info()]
        r = next(r for r in reversed(rs) if (x, y) in r and min(r.width, r.height) >= 6)
        return QRectF(r.x0, r.y0, r.width, r.height)

    def _look(self, b, ext, n, r, over):
        """(content, extension) of one image to save or copy. r is the rectangle it occupies on the page and over is the items on top of it.
        If a cover, mosaic or erase overlaps, take that part's look from the edited page instead of the original image."""
        if not self._hides(n, r, over):
            return b, ext
        data, long = self.doc.baked(), max(r.width(), r.height())
        k = min(max(2, max(Image.open(io.BytesIO(b)).size) / long), (36_000_000 / (r.width() * r.height())) ** .5)
        with FZ, engine.opened(data) as d:
            return d[n].get_pixmap(matrix=engine.fitz.Matrix(k, k), clip=(r.left(), r.top(), r.right(), r.bottom()), alpha=False).tobytes("png"), "png"

    def _veil(self, m, over):
        """PNG with the covers, mosaics and erases overlapping image m applied directly onto it. No other page content is included. If there are any, the opacity of m
        is applied too."""
        ms = [i for i in over if isinstance(i, Mask) and i.page == m.page and area(i).intersects(area(m))]
        if not ms:
            return m.png
        from PIL import ImageDraw
        im = Image.open(io.BytesIO(engine.faded(m.png, m.alpha))).convert("RGBA")  # Fade first so that the covers stay solid
        t, c, k = math.radians(-m.angle), (m.x + m.w / 2, m.y + m.h / 2), (im.width / m.w, im.height / m.h)

        def spot(x, y):
            """Which pixel of the rotated image a point on the page is."""
            x, y = x - c[0], y - c[1]
            return (x * math.cos(t) - y * math.sin(t) + m.w / 2) * k[0], (x * math.sin(t) + y * math.cos(t) + m.h / 2) * k[1]
        for i in ms:
            r = area(i)
            at = [spot(*p) for p in ((r.left(), r.top()), (r.right(), r.top()), (r.right(), r.bottom()), (r.left(), r.bottom()))]
            color = Image.open(io.BytesIO(i.png)).convert("RGB").resize((1, 1)).getpixel((0, 0)) if i.png else ImageColor.getrgb(i.color)
            before = im.copy()
            ImageDraw.Draw(im).polygon(at, fill=(*color, 255))
            if i.block:  # The mosaic mixes in the page content that was below, so rebuild it with the same blocks on a page holding only the covered image
                was = io.BytesIO()
                before.save(was, "PNG")
                with FZ, engine.fitz.open() as d:
                    d.new_page(width=self.view.fdoc[m.page].rect.width, height=self.view.fdoc[m.page].rect.height)
                    with engine.opened(engine.render(d.tobytes(), [dataclasses.replace(m, page=0, png=was.getvalue(), alpha=1)])) as o:
                        tiles = engine.mosaic(o[0], r.getCoords(), i.block)[1]
                if not tiles:  # If the mosaic is off the page, cover with a single color
                    continue
                tiles = Image.open(io.BytesIO(tiles)).convert("RGBA")
                a, z = -t, (tiles.width / r.width(), tiles.height / r.height())
                turn = [math.cos(a) / k[0] * z[0], -math.sin(a) / k[1] * z[0], (c[0] - r.left() - m.w / 2 * math.cos(a) + m.h / 2 * math.sin(a)) * z[0],
                        math.sin(a) / k[0] * z[1], math.cos(a) / k[1] * z[1], (c[1] - r.top() - m.w / 2 * math.sin(a) - m.h / 2 * math.cos(a)) * z[1]]
                tiles = tiles.transform(im.size, Image.AFFINE, turn, Image.NEAREST)
                im.paste(tiles, (0, 0), tiles)
        out = io.BytesIO()
        im.save(out, "PNG")
        return out.getvalue()

    def _save_image(self, b, ext, n, r=None):
        """Save one image in rectangle r of page n to a file. The original format is the default; PNG or JPG are also possible."""
        path = ask_save(self, "이미지 저장", engine.free_path(self._folder() / f"{self.doc.name}{tr(f'_{n + 1}페이지_이미지')}.{ext}"), _here.image_kinds(ext), self.doc.originals)
        if path and self._bared_ok(pages=[n], at=r and [(n, r)]):
            path = _here.save_picture(b, ext, path, self.doc.originals)
            self.say(f"'{raw(Path(path).name)}' 파일이 저장되었습니다.", "폴더 열기", lambda: show_file(path))

    def _page_menu(self, pos):
        from PySide6.QtWidgets import QMenu
        m = QMenu(self)
        for k in ("rot_r", "rot_l", "copy_page", "crop", "del_page", None, "blank_page", "insert", "swap_page", None, "extract", "desk"):
            m.addAction(self.acts[k]) if k else m.addSeparator()
        it = self.thumbs.itemAt(pos)
        self._chosen(it if it and it.isSelected() else None)  # Show the right-clicked page
        self._count_pages()
        m.exec(self.thumbs.mapToGlobal(pos))

    def _reorder(self, order, say=""):
        """Change page order. Items follow along."""
        data = self._heavy(lambda: ops.reorder(self.doc.data, order, True))
        self.change(data, kinds=[str], where={old: new for new, old in enumerate(order)}, stay=self.doc.items)
        if say:
            self.say(say, "실행 취소", self.undo)

    def _thumb_press(self, e):
        """Dragging beside or below a page picture selects several pages; dragging on a picture moves the page."""
        t, at = self.thumbs, e.position().toPoint()
        if e.button() == Qt.LeftButton and not ((it := t.itemAt(at)) and abs(at.x() - t.visualItemRect(it).center().x()) <= t.iconSize().width() // 2):
            from .pagelist import Band

            def change(fn):
                was, self.still = self.still, True
                fn()
                self.still = was
            Band(t, e, lambda r: r.adjusted(-r.left(), 8, t.width(), -8), change, self._chosen)  # Dragging on either side selects when the height matches
        QListWidget.mousePressEvent(t, e)

    def _thumb_drops(self):
        if not self.drops:
            from .pagelist import Drops
            self.drops = Drops(self, self._thumb_drop)
        return self.drops

    def _thumb_drop(self, e):
        e.setDropAction(Qt.IgnoreAction)
        e.accept()
        at = self.thumbs.indexAt(QPoint(self.thumbs.viewport().width() // 2, round(e.position().y())))  # Dropping at the side edge of the list still moves to where the line was shown
        n = len(self.view.pages)
        to = at.row() + (e.position().toPoint().y() > self.thumbs.visualRect(at).center().y()) if at.isValid() else n
        move = sorted(self.thumbs.row(i) for i in self.thumbs.selectedItems())
        rest = [i for i in range(n) if i not in move]
        k = sum(i < to for i in rest)
        order = rest[:k] + move + rest[k:]

        def put():
            self._reorder(order, "페이지 순서를 변경했습니다.")
            self._select(range(k, k + len(move)))  # Moved pages appear still selected
            self.view.go(k)
        if order != list(range(n)):
            QTimer.singleShot(0, lambda: self._safe(put))

    def _thumb_key(self, e):
        """Let single-letter tool shortcuts and Esc work in the page list too."""
        if e.key() == Qt.Key_Escape:
            self.tool("select")
        elif not self._tool_key(e):
            QListWidget.keyPressEvent(self.thumbs, e)

    def turn_pages(self, deg):
        """Rotate the chosen pages."""
        ps, sizes = self.picked_pages(), [(p.w, p.h) for p in self.view.pages]
        if not self._bake_ok(ps):
            return

        def make(data):
            return self._heavy(lambda: ops.rotate(data, ps, deg))
        self._reform(ps, make, lambda n, b: _turned(b, *sizes[n], deg))
        self._select(ps)
        if fixed := self._fixed():
            self.say(("페이지를" if len(ps) == 1 else f"페이지 {len(ps)}개를") + " 회전했습니다." + fixed, "실행 취소", self.undo)

    def _fixed(self):
        """Text to add to the toast if the last edit merged items into the page content."""
        was, now = (sum(not emptied(i) for i in xs) for xs in (self.doc.undo[-1][1], self.doc.items))
        return FIXED if was > now else ""

    def _reform(self, ps, make, move):
        """Change the page shape. Items on other pages are left as is, not merged into the content. make is a function that changes the content,
        and move(page, field) is a function that returns the field at its moved position. None if the field is gone."""
        d, typed = self.doc, self._typed_in(ps)
        data = make(self._heavy(lambda: engine.render(d.data, [i for i in d.items if i.page in ps])))
        self.change(data, kinds=[str], stay=[i for i in d.items if i.page not in ps], carry=False)
        d.extra.update({n: [x for b in d.extra[n] for x in [move(n, b)] if x] for n in ps if n in d.extra})
        self.view._refresh_blanks()
        d.moves[-1].pages, d.moves[-1].move = set(ps), move
        self._carry(d.moves[-1], typed)

    def _lying(self, n):
        """Items on page n [(name, rectangle)]. Noted when a value is typed, to tell apart things placed afterwards."""
        return [(_name(i), area(i)) for i in self.doc.items if i.page == n]

    def _over_typed(self, b, items, got=()):
        """Covers and images among items that lie over the value typed into field b [(order, whether placed after the value was typed)]. got is what would insert the
        value. Ones moved or widened afterwards to cover more also count as placed later."""
        at, left, out = [_net(b.rect), *map(area, got)], list(self.doc.hands[-1].get(b.key, ()) if self.doc.hands else ()), []
        for n, i in enumerate(items):
            if isinstance(i, (Mask, Picture)) and i.page == b.page and (on := [q & area(i) for q in at if area(i).intersects(q)]):
                was = next((k for k, (name, r) in enumerate(left) if name == _name(i) and all(r.adjusted(-.1, -.1, .1, .1).contains(q) for q in on)), None)
                if was is not None:
                    del left[was]
                out.append((n, was is None))
        return out

    def _shut(self, b, items):
        """Whether merging items into the content means the value typed into field b can no longer be inserted. It was covered by a cover or image after typing, or an
        earlier value of that field was merged and two values would overlap."""
        r = _net(b.rect)
        on = [i for i in items if i.page == b.page and (area(i).intersects(r) and not area(i).contains(r) if isinstance(i, Mask) else engine.over(i, engine.fitz.Rect(b.rect)))]  # A partly covered field leaves the uncovered value in the page content
        return (any(late and (isinstance(items[n], Mask) or area(items[n]).contains(r)) for n, late in self._over_typed(b, items))
                or any(getattr(i, "group", "") == b.key or isinstance(i, Text) and r.contains(area(i).center()) for i in on)
                or bool(on and self.view.field_value(b)))

    def _under(self, b, items, got):
        """At which index of items to insert the value got typed into field b in 'Fill fields'. Below covers and images placed after typing, and above those placed
        before."""
        on = self._over_typed(b, items, got)
        low = max((n for n, late in on if not late), default=-1)
        return next((n for n, late in on if late and (isinstance(items[n], Mask) or n > low)), len(items))

    def _typed_in(self, ps):
        """Fields on pages among ps that have typed values not yet applied. {page: fields}"""
        d, v = self.doc, self.view
        ns = [n for n in ps if any(k.startswith(f"{n}:") for x in (d.draft, *d.hands) for k in x)]
        lost = [n for n in ns if n not in v.blanks]
        if lost:  # Another page was edited, so this page's fields have not been found again yet
            self._look_again(lost, v.blanks)
        out = {n: v.all_blanks(n) for n in ns}
        have = {v.blank_id(b) for bs in out.values() for b in bs}
        return {n: bs + [b for k, b in d.strays.items() if b.page == n and k in d.draft and k not in have] for n, bs in out.items()}

    def _carry(self, m, typed, back=False):
        """Move typed values along with m, which changed the page content. typed is what _typed_in returned before the change, and back means reverting to before."""
        if typed:
            ns = {t for n in typed for t in m.beside(n, back)}
            self._look_again(ns, {})
            now = {n: self.view.all_blanks(n) for n in ns}
            self.doc.strays |= m.pair(now, typed) if back else m.pair(typed, now)
        m.carry(self.doc, back)

    def copy_pages(self):
        """Make another copy of the selected pages right after them. Unsaved items and manually added fields are duplicated too."""
        d, ps, n = self.doc, self.picked_pages(), len(self.view.pages)
        at, new = ps[-1] + 1, {p: ps[-1] + 1 + i for i, p in enumerate(ps)}
        its, own, key = copy.deepcopy([i for i in d.items if i.page in ps]), itertools.count(time.time_ns()), self.view.blank_id
        more = {new[p]: [dataclasses.replace(b, page=new[p], own=b.own and next(own)) for b in d.extra[p]] for p in ps if p in d.extra}
        ids = {key(a): key(b) for p in ps for a, b in zip(d.extra.get(p, ()), more.get(new[p], ()))}  # Manually added fields differ even in their unique numbers
        merged = [dataclasses.replace(m, page=new[m.page], uid=Mask(0, 0, 0, 0, 0).uid) for m in d.merged if m.page in ps]
        bared = {(Mask(0, 0, 0, 0, 0).uid, *k[1:]): new[p] for k, p in d.bared.items() if p in ps}  # Content revealed after being covered is also on the duplicated page
        data = self._heavy(lambda: ops.reorder(d.data, [*range(at), *ps, *range(at, n)]))
        self.change(data, kinds=[str], where={i: i + len(ps) * (i >= at) for i in range(n)}, stay=d.items)
        for i in its:
            i.page = new[i.page]
            if getattr(i, "group", ""):  # The field name also contains the page number
                i.group = ids.get(i.group) or f"{i.page}:{i.group.split(':', 1)[1]}"
            if hasattr(i, "uid"):
                i.uid = Mask(0, 0, 0, 0, 0).uid
        d.items += its
        d.merged += merged
        d.sent = {**d.sent[0], **bared}, d.sent[1]
        d.extra.update(more)
        self.view.show_items()
        self._changed()
        self.view.go(at)
        self._select(range(at, at + len(ps)))
        self.say(f"{ps[0] + 1}페이지를 복제했습니다." if len(ps) == 1 else f"페이지 {len(ps)}개를 복제했습니다.", "실행 취소", self.undo)

    def swap_pages(self):
        """Replace the selected pages with pages from another file."""
        ps, d = self.picked_pages(), self.doc
        path, _ = QFileDialog.getOpenFileName(self, "가져올 파일 선택", self.store.get("open_dir", ""), _here.FILES)
        (path,), ok = self.save_first([path], "가져올 목록", "을 사용합니다") if path else ([path], False)
        got = ok is not False and read_any(self, path)
        if not got:
            return
        b = _here.SwapPages(self, d.baked(), got[0], ps, Path(path).name)
        if not b.exec():
            return
        old, new = b.picked()
        data, where = self._heavy(lambda: ops.replace(d.data, got[0], old, new))
        self.change(data, kinds=[str], where=where, stay=d.items)
        d.originals.append(path)
        at = old[0]
        self.view.go(at)
        self._select(range(at, at + len(new)) if len(old) != len(new) else old)
        self.say(f"{_here.page_span([p + 1 for p in old])}페이지를 '{raw(Path(path).name)}' 파일의 {_here.page_span([p + 1 for p in new])}페이지로 바꿨습니다.", "실행 취소", self.undo)
        self._unlocked(int(got[1].encrypted), "삽입")

    def header(self):
        """Add headers and footers to the document."""
        b = _here.Headers(self, self.doc.baked(), self.view.current(), self.doc.title, self.store)
        if b.exec():
            (texts, look), d = b.told(), self.doc
            put = sheets.lay([(p.w, p.h) for p in self.view.pages], texts, **look)
            self._write_over(put, lambda ns, step: sheets.headers(d.data, texts, step=step, **{**look, "pages": ns}), "머리글과 바닥글")

    def _write_over(self, put, write, name):
        """Put text on every page. put is {page: [Text] to add}, and write(pages, step) is a function that writes into those pages' content and returns it. On pages
        under a cover or image, place it on top."""
        d = self.doc
        top = {n: ts for n, ts in put.items() if sheets.hidden(ts, d.items)}
        what = f"{name}{forms.josa_of(name, '을')}"
        data = self.job(f"{what} 삽입하는 중입니다.", lambda step: write([n for n in put if n not in top], step))
        self.change(data, kinds=[str], stay=d.items)
        d.items += [t for ts in top.values() for t in ts]
        self.view.show_items()
        self._changed()
        self.say(f"{what} 삽입했습니다.", "실행 취소", self.undo)

    # ----- page cropping -----
    CROPS = ("선택한 페이지", "모든 페이지", "홀수 페이지", "짝수 페이지")

    def _crop_pages(self):
        """Pages the crop applies to."""
        k, n = self.crop_which.currentIndex(), len(self.view.pages)
        ps = self.picked_pages() if k == 0 else [i for i in range(n) if k == 1 or i % 2 == k - 2]
        if not ps:
            raise EditError(f"이 문서에는 {self.CROPS[k]}가 없습니다. 적용할 페이지를 바꾸세요.")
        return ps

    def _p_crop(self, _):
        lay, v = self._new_panel("페이지 자르기"), self.view
        lay.addWidget(label("페이지에서 남길 부분을 드래그해 선택하세요. 크기를 조절하려면 선택 영역의 테두리나 모서리를 드래그하세요.", wrap=True))
        self.crop_size = label("", "sub")
        lay.addWidget(self.crop_size)
        f = QFormLayout()
        self.crop_edges = [length(maximum=2000) for _ in range(4)]  # Same order as view.edges
        for t, i in (("위쪽", 1), ("아래쪽", 3), ("왼쪽", 0), ("오른쪽", 2)):
            f.addRow(t, self.crop_edges[i])
            self.crop_edges[i].valueChanged.connect(lambda *_: v.set_edges([w.value() * MM for w in self.crop_edges]))
        lay.addWidget(label("잘라 낼 여백", "group"))
        lay.addLayout(f)
        lay.addWidget(button("내용에 맞추기", lambda: self._safe(self.crop_to_content), tip="페이지 가장자리의 빈 여백만 잘라 냅니다"))
        self.crop_which = QComboBox()
        self.crop_which.addItems(self.CROPS)
        g = QFormLayout()
        g.addRow("적용할 페이지", self.crop_which)
        lay.addSpacing(4)
        lay.addLayout(g)
        lay.addLayout(row(button("취소", lambda: self.tool("select")), button("자르기", lambda: self._safe(self.crop_pages), "main"), gap=8))
        lay.addWidget(label("잘라 낸 부분은 저장한 파일에 남지 않습니다.", "sub", True))
        lay.addStretch(1)
        self._framed()

    def _framed(self):
        """When the kept area changes, update the numbers in the panel."""
        v = self.view
        if v.mode != "crop" or not v.frame or self.panel_kind != ("crop", ()):
            return
        for w, x in zip(self.crop_edges, v.edges):
            if not w.hasFocus():
                w.blockSignals(True)
                w.setValue(x / MM)
                w.blockSignals(False)
        r = v.frame.rect()
        self.crop_size.setText(f"자른 뒤 크기: {sides(r.width() / MM, r.height() / MM)}")

    def crop_to_content(self):
        ps, data = self._crop_pages(), self.doc.baked()
        m = self._heavy(lambda: ops.margins(data, ps), "여백을 확인하는 중입니다.")
        self.view.setFocus()
        self.view.set_edges(m) if m else self.say("빈 페이지입니다.")

    def crop_pages(self):
        """Cut off what is outside the kept area."""
        v, some, ps = self.view, self.crop_which.currentIndex() == 0, self._crop_pages()
        a, b, c, d = v.edges
        if max(v.edges) < .5:
            return self.say("페이지에서 남길 부분을 드래그해 선택하세요.")
        boxes, least = {}, Frame.LEAST - .5
        for n in ps:
            w, h = v.pages[n].w, v.pages[n].h
            if w - a - c < least or h - b - d < least:
                raise EditError(f"지정한 여백이 {n + 1}페이지에 비해 너무 큽니다. 여백을 줄이거나 적용할 페이지를 바꾸세요.")
            boxes[n] = a, b, w - c, h - d
        fields = {}  # Fields originally in the PDF [(rectangle, whether they remain after cropping)]. If a field with a value straddles the edge, the remaining text is merged into the content
        for n in ps:
            size = v.pages[n].w, v.pages[n].h
            fields[n] = [(r, how != "all" and not (how == "half" and s)) for _, r, s, *_ in v.fields(n) for how in [engine.cut_off(r, size, boxes[n])]]
        half = {x.key for n, xs in self._typed_in(ps).items() for x in xs if v.field_value(x) and engine.cut_off(x.rect, (v.pages[n].w, v.pages[n].h), boxes[n]) == "half"}
        if not self._bake_ok(ps, half):
            return
        flat = []

        def make(data):
            out = self.job("페이지를 자르는 중입니다.", lambda step: engine.crop(data, boxes))
            flat.extend(sorted(ops.flat(out) - ops.flat(data)))
            return out

        def move(n, x):
            r, (x0, y0, x1, y1) = x.rect, boxes[n]
            stays = None if x.own else next((on for q, on in fields[n] if close_to(q, r)), None)
            if stays is None:
                stays = x0 <= (r[0] + r[2]) / 2 <= x1 and y0 <= (r[1] + r[3]) / 2 <= y1
            if not stays:
                return None
            by = lambda q: (q[0] - x0, q[1] - y0, q[2] - x0, q[3] - y0) + tuple(q[4:])
            return dataclasses.replace(x, rect=by(r), parts=[by(p) for p in x.parts])
        n = v.current()
        self._reform(ps, make, move)
        self.tool("select")
        v.go(n)
        self._select(ps) if some else self._only(n)
        more = f" 잘라 낸 부분이 파일에 남지 않도록 {_here.page_span([k + 1 for k in flat])}페이지를 이미지로 변환했습니다." if flat else ""
        self.say((f"{ps[0] + 1}페이지를 잘랐습니다." if len(ps) == 1 else f"페이지 {len(ps)}개를 잘랐습니다.") + self._fixed() + more, "실행 취소", self.undo)

    def delete_pages(self):
        typed, ps, n = self._typing(), self.picked_pages(), len(self.view.pages)
        s = _here.page_span([p + 1 for p in ps], n)
        if len(ps) > 1 and len(ps) < n and not ask(self, f"선택한 페이지 {len(ps)}개를 삭제할까요?\n삭제할 페이지: {s}", "삭제"):
            return
        if typed and len(ps) == 1 and n > 1 and not ask(self, f"{s}페이지를 삭제할까요?", "삭제"):  # A page not yet seen because only its number was typed
            return
        self._reorder([i for i in range(n) if i not in ps], f"{s}페이지를 삭제했습니다." if len(ps) == 1 else f"페이지 {len(ps)}개를 삭제했습니다.")
        self.view.go(min(ps[0], len(self.view.pages) - 1))  # Deleting again deletes the next page

    def drop_blanks(self):
        """Find blank pages and delete them all at once."""
        from .pagework import blanks
        blanks(self)

    def fit_size(self):
        """Make pages of mixed sizes one size."""
        from .pagework import resize
        resize(self)

    def halve(self):
        """Split scans with two pages on one sheet in half."""
        wide = [n for n, p in enumerate(self.view.pages) if p.w > p.h]
        b = _here.Box(self, "펼친 페이지를 반으로 나누기", "나누기", "한 장에 담긴 두 페이지를 나눕니다. 펼친 책을 스캔한 문서에 사용할 수 있습니다.", 440)
        which, how, back = QComboBox(), QComboBox(), QCheckBox("오른쪽 페이지 먼저")
        for t, ps in ((f"가로 페이지 {len(wide)}개", wide), (f"선택한 페이지 {len(self.picked_pages())}개", self.picked_pages()), ("모든 페이지", list(range(len(self.view.pages))))):
            if ps:
                which.addItem(t, ps)
        for t, k in (("왼쪽과 오른쪽", False), ("위와 아래", True)):
            how.addItem(t, k)
        how.currentIndexChanged.connect(lambda: back.setText("아래쪽 페이지 먼저" if how.currentData() else "오른쪽 페이지 먼저"))
        f = QFormLayout()
        f.addRow("나눌 페이지", which)
        f.addRow("나누는 방향", how)
        f.addRow("", back)
        b.body.addLayout(f)
        if not b.exec():
            return
        v, d = self.view, self.doc
        ps, down, late = which.currentData(), how.currentData(), back.isChecked()
        sizes = [(p.w, p.h) for p in v.pages]
        sides = {n: [(0, 0, w, h / 2), (0, h / 2, w, h)] if down else [(0, 0, w / 2, h), (w / 2, 0, w, h)] for n, (w, h) in enumerate(sizes) if n in ps}
        typed = self._typed_in(ps)
        half = {x.key for n, xs in typed.items() for x in xs if engine.cut_off(x.rect, sizes[n], sides[n][0]) == "half"}  # A field straddling the middle keeps only its look
        if not self._bake_ok(ps, half):
            return
        typed, own = self._typed_in(ps), {n: list(d.extra.get(n, ())) for n in ps}
        here, items = [i for i in d.items if i.page in ps], d.items
        data = self._heavy(lambda: engine.render(d.data, here))
        out, where = self.job("페이지를 나누는 중입니다.", lambda step: ops.halve(data, ps, down, late))
        halves = {n: [(where[n] + k, r) for k, r in enumerate(sides[n][::-1] if late else sides[n])] for n in ps}

        def move(n, x):
            r = x.rect
            for to, (x0, y0, x1, y1) in halves[n]:
                if x0 <= (r[0] + r[2]) / 2 <= x1 and y0 <= (r[1] + r[3]) / 2 <= y1:
                    by = lambda q: (max(q[0] - x0, 0), max(q[1] - y0, 0), min(q[2], x1) - x0, min(q[3], y1) - y0) + tuple(q[4:])
                    return dataclasses.replace(x, page=to, rect=by(r), parts=[by(p) for p in x.parts])

        def shape(m):
            m.pages, m.move, m.halves = set(ps), move, halves
        self.change(out, kinds=[str], where=where, stay=[i for i in items if i.page not in ps], carry=False, shape=shape)
        for n in ps:
            d.extra.pop(where[n], None)
        for x in (move(n, b) for n in ps for b in own[n]):
            if x:
                d.extra.setdefault(x.page, []).append(x)
        v._refresh_blanks()
        self._carry(d.moves[-1], typed)
        self.turn(lambda: v.go(where[ps[0]]))
        self.say(f"페이지 {len(ps)}개를 반으로 나눴습니다." + self._fixed(), "실행 취소", self.undo)

    def blank_page(self):
        n = self.picked_pages()[-1]
        p = self.view.pages[n]
        with FZ, engine.fitz.open() as d:
            d.new_page(width=p.w, height=p.h)
            new = d.tobytes()
        data = self._heavy(lambda: ops.insert(self.doc.data, new, n + 1))
        self.change(data, kinds=[str], where={i: i + (i > n) for i in range(len(self.view.pages))}, stay=self.doc.items)
        self.view.go(n + 1)

    def insert_file(self):
        fs = QFileDialog.getOpenFileNames(self, "삽입할 파일 선택", self.store.get("open_dir", ""), _here.FILES)[0]
        n = fs and self.picked_pages()[-1] + 1
        fs, ok = self.save_first(fs, "삽입할 파일 목록", "을 삽입합니다")
        if not fs or ok is False:
            return
        data, old, more, locked = self.doc.data, len(self.view.pages), 0, 0
        for f in reversed(fs):
            got = read_any(self, f)
            if not got:
                return
            locked += got[1].encrypted
            data = self._heavy(lambda: ops.insert(data, got[0], n))
            with FZ, engine.opened(got[0]) as d:
                more += len(d)
        self.change(data, kinds=[str], where={i: i + more * (i >= n) for i in range(old)}, stay=self.doc.items)
        self.doc.originals += fs
        self.view.go(n)
        self._unlocked(locked, "삽입")

    def insert_cover(self):
        """Insert an image or another PDF before the first page."""
        path, _ = QFileDialog.getOpenFileName(self, "표지로 사용할 파일 선택", self.store.get("open_dir", ""), _here.FILES)
        if not path:
            return
        (path,), ok = self.save_first([path], "삽입할 파일 목록", "을 삽입합니다")
        got = ok is not False and read_any(self, path)
        if not got:
            return
        data = self._heavy(lambda: ops.cover(self.doc.data, got[0], Path(path).suffix.lower() in convert.IMG))
        with FZ, engine.opened(data) as d:
            more = len(d) - len(self.view.pages)
        self.change(data, kinds=[str], where={i: i + more for i in range(len(self.view.pages))}, stay=self.doc.items)
        self.doc.originals.append(path)
        self.view.go(0)
        self.say("첫 페이지 앞에 표지를 삽입했습니다.")
        self._unlocked(int(got[1].encrypted), "삽입")

    def _unlocked(self, n, how):
        """Warn if the document that n password-protected files were put into has no password."""
        if n and not self.doc.info.password:
            self.tell(f"암호로 보호된 파일을 {how}했습니다. 저장하면 암호가 없어집니다.", "암호 설정", self.password)

    def _cover_ok(self, pages=None):
        """If content to be saved to another file has newly covered areas, ask whether to save. False if cancelled."""
        return _here.covers_ok(self, self.doc.covers(), self.doc.sure, self.doc.bared, pages=pages) is not None

    def _bared_ok(self, do="저장", pages=None, at=None):
        """If content covered at an earlier save and now revealed would go out, ask whether to continue. False if cancelled. do is the intended action and pages are the
        pages to export (all if absent). When exporting part of a page, pass [(page, rectangle)] in at."""
        return _here.covers_ok(self, (), (), self.doc.bared if at is None else self.doc.bared_at(at), pages=pages, do=do) is not None

    def _save_part(self, order, suffix):
        if not self._typed_ok(False):
            return
        data = self.doc.baked()
        path = ask_save(self, "선택한 페이지 추출", engine.free_path(self._folder() / f"{self.doc.name}_{suffix}.pdf"), keep=self.doc.originals, now=self.doc.out)
        if path and self._cover_ok(order):
            data = self._heavy(lambda: ops.reorder(data, order))
            data = _here.no_files(self, data, self.doc.known)
            if data is None:
                return
            path = self._heavy(lambda: engine.write(path, engine.seal_up(data, self.doc.info), self.doc.originals), "저장하는 중입니다.")
            self.doc.record_sent(order)
            self.say(f"'{raw(Path(path).name)}' 파일이 저장되었습니다.", "폴더 열기", lambda: show_file(path))

    def extract(self):
        ps = self.picked_pages()
        self._save_part(ps, tr(f"{_here.page_span([p + 1 for p in ps])}페이지"))

    @_asks_again
    def desk(self, files=None, originals=(), passed=None):
        """Split and merge. If a document is open, show it first. files is the [(file, page range)] set in the file merge. True if saved or opened.
        passed is the documents answered with 'Don't save' in save_first."""
        d = _here.Desk(self, self.store)
        d.now, d.passed, fixed = self.doc and (self.doc.out or self.doc.file), set() if passed is None else passed, ""
        if files:
            d.add_files([f for f, _ in files], wants=[w for _, w in files])
            d.touched = False
            if not d.leaves:
                return
        elif self.doc:
            if not self._typed_ok(False):
                return
            fixed = FIXED if any(not emptied(i) for i in self.doc.items) else ""
            s, originals = _here.Source(self.doc.name, self.doc.baked(), self.doc.info, self.doc.src, str(self._folder())), self.doc.originals
            doc, s.covers, s.sure, s.hid = self.doc, self.doc.covers(), self.doc.sure, self.doc.bared
            s.known = None if doc.known is None else set(doc.known)  # If the save is cancelled, ask about attachments again

            def commit(pages):
                doc.record_sent(pages)
                doc.files_ok |= s.known or set()
            s.commit = commit
            d.add_source(s)
            d.fill()
        d.originals += originals
        if not d.exec():
            return
        if d.saved:
            n, folder = len(d.saved), str(Path(d.saved[0]).parent)
            if n == 1:
                self.say(f"'{raw(Path(d.saved[0]).name)}' 파일이 저장되었습니다.", "파일 열기", lambda: self.open_path(d.saved[0]))
            else:
                self.say(f"{n}개 파일로 분할해 저장했습니다.", "폴더 열기", lambda: os.startfile(folder))
        elif d.result_pdf:  # Whether to save the documents that were open was asked before closing the window
            self.show_doc(Document(d.result_pdf, d.result_info, name=d.result_name, folder=str(d.folder()), made_from=d.originals))
            self.doc.merged, self.doc.sure, self.doc.sent = d.result_covers, d.result_sure, (d.result_hid, (None, {}))
            if d.result_known is not None:  # If pages came from a covered document, ask about attachments on save
                self.doc.kinds, self.doc.files_ok = {Mask}, d.result_known
            self.say("병합한 문서를 열었습니다. 파일로 저장하려면 '저장'을 클릭하세요." + fixed)
        return True

    def _owners(self, files):
        """Files among files that belong to documents open in tabs [(document, path)]. If there is no saved file, look for the originally opened one. The viewed
        document comes first."""
        docs = [*([self.doc] if self.doc else []), *(d for d in self.docs if d is not self.doc)]
        return [(d, now) for d in docs for now in [next((n for n in (d.out, d.file) if n and any(engine.same_file(f, n) for f in files)), None)] if now]

    def _mine(self, files):
        """Documents opened from files."""
        return [d for d, _ in self._owners(files)]

    def _known(self, files):
        """Attachments chosen to be saved as is if there is a file of a covered document, otherwise None."""
        got = [d.known for d in self._mine(files) if d.known is not None]
        return set().union(*got) if got else None

    def save_first(self, files, where="병합할 파일 목록", do="을 병합합니다", passed=None):
        """If files to be merged, inserted or batch processed include an open document's file whose content differs from the document on screen, ask whether to save.
        For a document in another tab, show that tab and ask. If saved after the file is read, the result keeps the content from before covering.
        Return (files with saved files substituted, answer). The answer is True to continue, False if cancelled, None if not asked. where and do are words for the
        question.
        passed is the documents answered with 'Don't save'. The caller holds it so they are not asked again during the same job."""
        start, said, passed = self.doc, None, set() if passed is None else passed
        rows = sorted(self.thumbs.row(i) for i in self.thumbs.selectedItems())
        owners = [(d, now) for d, now in self._owners(files) if id(d) not in passed]
        twice = next((now for i, (d, now) in enumerate(owners) if any(engine.same_file(now, x) and not (d.clean and e.clean) for e, x in owners[:i])), None)
        if twice:  # Cannot tell which tab's content should be used
            warn(self, f"'{raw(Path(twice).name)}' 파일을 연 탭이 여러 개이고 편집한 내용이 서로 다릅니다. 사용할 문서를 저장한 뒤 저장된 파일을 선택하세요.")
            return files, False
        for d, now in owners:
            if d is not self.doc:
                if d.filed and not d.draft:
                    continue
                self.see(d)
            files, ok = self._save_one(files, now, where, do) if self.doc is d else (files, False)
            said = said if ok is None else ok
            if ok is False:
                break
            if ok and not (d.filed and not d.draft):
                passed.add(id(d))
        if self.doc is not start:
            self.see(start)
            if start and rows:
                self._select(rows)
        return files, said

    def _save_one(self, files, now, where, do):
        """If the viewed document's file now differs from the screen, ask whether to save."""
        if not self._typed_ok():
            return files, False
        if self.doc.filed:
            return files, None
        name = raw(Path(now).name)
        if now == (self.doc.out or self.doc.src) and self.doc.touched:
            why = f"{where}에 있는 '{name}' 파일이 다른 프로그램에서 변경되어 현재 문서와 내용이 다릅니다. '저장'을 선택하면 현재 문서를 새 파일로 저장한 뒤 그 파일{do}. '저장 안 함'을 선택하면 변경된 파일{do}."
        elif now == self.doc.out:
            why = f"{where}에 '{name}' 파일이 이미 있습니다. '저장 안 함'을 선택하면 편집 내용을 저장하지 않고 기존 파일{do}."
        else:
            why = f"{where}에 있는 '{name}' 파일은 원본입니다. '저장'을 선택하면 편집 내용을 저장한 뒤 그 파일{do}. '저장 안 함'을 선택하면 원본{do}."
        ok = self.need_ok("\n\n" + why, True)
        return [self.doc.out if self.doc.filed and engine.same_file(f, now) else f for f in files], ok

    @_asks_again
    def merge(self, files=()):
        now = self.doc and self.doc.clean and (self.doc.out or self.doc.src)
        m = _here.Merge(self, files or ([now] if now else []))
        if files and not m.files():  # The reason it could not be added was already shown
            return
        passed = set()
        while r := m.exec():
            fs, asked = self.save_first(m.files(), passed=passed)
            if fs != m.files():
                m.renew(fs)
            if asked is False:
                continue
            old = [x for d in self._mine(fs) for x in d.originals]  # Files used to make the open documents are still not overwritten either
            try:
                if r == _here.Merge.LOOK:
                    if self.desk(m.wants(), old, passed):
                        return
                    continue
                data = m.result_pdf()
            except EditError as e:  # Reopen the window so the prepared list is not lost even with a wrong page range
                warn(self, m.failed(e))
                continue
            if not data or not self.may_leave():  # Cancelling at the password or save prompt still returns to the merge window
                continue
            f = Path(m.files()[0])
            known = self._known(fs)
            self.show_doc(Document(data, name=f"{f.stem}{tr('_합본')}", folder=str(f.parent), made_from=[*m.files(), *old]))
            if known is not None:  # If a covered document is included, ask about attachments on save
                self.doc.kinds, self.doc.files_ok = {Mask}, known
            self.say(f"{len(m.files())}개 파일을 병합했습니다. 결과를 저장하려면 '저장'을 클릭하세요.")
            self._unlocked(m.locked, "병합")
            return

    def number(self):
        d = self.doc
        b = _here.Numbers(self, d.baked(), self.view.current(), [(p.w, p.h) for p in self.view.pages], self.store)
        if b.exec():
            how = b.told()
            b.keep()
            self._write_over(sheets.numbers(b.sizes, **how), lambda ns, step: sheets.number_pages(d.data, **how, pages=ns), "페이지 번호")

    def _some_pages(self, text):
        """"1-3, 5" to a page list. All pages if empty."""
        n = len(self.view.pages)
        return sorted({p for g in ops.ranges(text, n) for p in g}) if text.strip() else list(range(n))

    def watermark(self):
        b = _here.Box(self, "워터마크 삽입", "삽입", "각 페이지에 워터마크를 삽입합니다. 인쇄물에만 적용하려면 인쇄 창에서 설정하세요.", 460)
        f = _here.MarkForm(self.store, lambda: b.isVisible() and b.refit())
        b.body.addLayout(f)

        def check():
            f.check()
            self._some_pages(f.pages.text())
        b.check = check
        if b.exec():
            put, ps, data = f.maker(), self._some_pages(f.pages.text()), self.doc.data
            self.change(self._heavy(lambda: put(data, ps)), kinds=[str], stay=self.doc.items)

    def meta(self):
        """Title and author. Information that whoever receives the PDF can see in the file properties."""
        with FZ:
            now = engine.told(self.doc.data)
        b = _here.Box(self, "문서 속성", "적용", "문서를 받은 사람은 파일 속성에서 이 정보를 볼 수 있습니다. 비워 둔 항목은 삭제됩니다.")
        f, ws = QFormLayout(), {}
        for k, n in (("title", "제목"), ("author", "작성자"), ("subject", "주제"), ("keywords", "키워드")):
            ws[k] = QLineEdit(now[k])
            name = label(n)
            name.setBuddy(ws[k])  # The name stays linked to the field even with a button beside it
            f.addRow(name, row(ws[k], button("파일 이름 사용", lambda: ws["title"].setText(self.doc.name)), stretch=0) if k == "title" else ws[k])
        b.body.addLayout(f)
        if b.exec():
            told = {k: w.text().strip() for k, w in ws.items()}
            data = self._heavy(lambda: engine.set_meta(self.doc.data, told))
            self.change(data, kinds=[str], stay=self.doc.items)
            self.say("저장하면 새 파일의 문서 속성에 반영됩니다.", "실행 취소", self.undo)

    # ----- tools -----
    def straighten(self):
        if not self._typed_ok(False):  # The page content rotates slightly, so the field being typed in cannot be found again
            return
        from .. import cleanscan
        d, n = self.doc, len(self.view.pages)
        data, items = d.data, copy.deepcopy(d.items)
        got = self.job("페이지 기울기를 확인하는 중입니다.", lambda step: cleanscan.run(data, items, range(n), None, True, step), True)
        if got and got[1]:
            self.change(got[0], kinds=[str], stay=[i for i in d.items if i.page not in got[1]])
            self.say(f"페이지 {len(got[1])}개의 기울기를 보정했습니다." + self._fixed(), "실행 취소", self.undo)
        elif got:
            self.say("기울기를 보정할 스캔 페이지가 없습니다.")

    def clean_scan(self):
        if not self._typed_ok(False):  # After deskewing, the field being typed in cannot be found again
            return
        from .. import cleanscan
        from .twin import Clean
        d, b = self.doc, Clean(self)
        ps, level, straight = b.ask() or (None,) * 3
        if ps is None:
            return
        data, items = d.data, copy.deepcopy(d.items)
        got = self.job("스캔 페이지를 보정하는 중입니다.", lambda step: cleanscan.run(data, items, ps, level, straight, step), True)
        if got and got[1]:
            self.change(got[0], kinds=[str], stay=[i for i in d.items if i.page not in got[1]])
            self.say(f"스캔 페이지 {len(got[1])}개를 보정했습니다." + self._fixed(), "실행 취소", self.undo)
        elif got:
            self.say("보정할 스캔 페이지가 없습니다.")

    def _snipped(self, n, r):
        """A rectangle was dragged in area copy."""
        if not self.snip_bar:
            from .snipping import SnipBar
            self.snip_bar = SnipBar(self)
        self.snip_bar.show_at(n, r)

    def read_scan(self):
        if not self._bake_ok():
            return
        data = self.doc.baked()
        got = self.job("텍스트를 인식하는 중입니다.", lambda step: ocr.add_text(data, step), True)
        if got and got[0] != data:
            self.note.hide()
            self.change(got[0], kinds=[str])
            if got[1]:
                self.say(f"페이지 {len(got[1])}개에서 텍스트를 인식했습니다. 숫자는 원본과 대조하세요." + self._fixed(), "나란히 보기", self.show_text)
            else:
                self.say("스캔 페이지에서 텍스트를 찾지 못했습니다." + self._fixed())
        elif got:
            self.say("텍스트 인식을 실행할 페이지가 없습니다.")

    def show_text(self):
        if not self._typed_ok(False) or not self._bared_ok("추출"):  # Text can also be selected and copied in the window, so ask before opening it
            return
        _here.ReadText(self, self.doc.baked(), str(self._folder() / self.doc.name) + ".pdf", self.view.current(), self.doc.originals, self.doc.out).exec()

    def to_word(self):
        path = self._typed_ok(False) and ask_save(self, "Word로 저장", engine.free_path(self._folder() / f"{self.doc.name}.docx"), "Word (*.docx)", self.doc.originals, self.doc.out)
        if path:
            self._convert(path, ".docx")

    def export_text(self, ext, path=None):
        path = path or self._typed_ok(False) and ask_save(self, "Word로 저장" if ext == "docx" else "텍스트로 저장", engine.free_path(self._folder() / f"{self.doc.name}.{ext}"), f"*.{ext}", self.doc.originals, self.doc.out)
        if path and self._bared_ok():
            data, keep = self.doc.baked(), self.doc.originals
            path = self._heavy(lambda: _here.save_text(data, ext, path, keep), "저장하는 중입니다.")
            self.say(f"'{raw(Path(path).name)}' 파일이 저장되었습니다. 표와 이미지는 제외됩니다.", "폴더 열기", lambda: show_file(path))

    def tables(self):
        path = self._typed_ok(False) and ask_save(self, "표를 Excel로 내보내기", engine.free_path(self._folder() / f"{self.doc.name}{tr('_표')}.xlsx"), "Excel (*.xlsx)", self.doc.originals, self.doc.out)
        if path and self._bared_ok():
            data, out = self.doc.baked(), io.BytesIO()
            n = self.job("표를 찾는 중입니다.", lambda step: ops.tables_to_excel(data, out))
            real = engine.write(path, out.getvalue(), self.doc.originals)
            self.say(f"표 {n}개가 저장되었습니다. 금액은 원본과 대조하세요." + renamed(path, real), "Excel 파일 열기", lambda: os.startfile(real))

    def slides(self, path=None):
        path = path or self._typed_ok(False) and ask_save(self, "PowerPoint로 저장", engine.free_path(self._folder() / f"{self.doc.name}.pptx"), "PowerPoint (*.pptx)", self.doc.originals, self.doc.out)
        if path and self._bared_ok():
            from ..slides import to_slides
            data, out = self.doc.baked(), io.BytesIO()
            scans = self._scans(data)
            if scans is None:
                return
            bad = self.job("PowerPoint 파일을 만드는 중입니다.", lambda step: to_slides(data, out, step, scans), True)
            if bad is None:
                return
            real = engine.write(path, out.getvalue(), self.doc.originals)
            self.say(f"'{raw(Path(real).name)}' 파일이 저장되었습니다.{self._as_pictures(bad) + CHECK * bool({*scans} - {*bad})}", "PowerPoint 파일 열기", lambda: os.startfile(real))

    def clean_hidden(self):
        if not self._bake_ok():
            return
        data = self.doc.baked()
        got = self._heavy(lambda: ops.hidden_info(data), "숨은 정보를 확인하는 중입니다.")
        if not any(got.values()):
            return self.say("이 문서에는 제거할 숨은 정보가 없습니다.")
        b = _here.Box(self, "숨은 정보 제거", "제거", "문서 속성이나 첨부 파일처럼 페이지에 보이지 않는 정보를 제거합니다. 페이지에 표시되는 내용은 변경되지 않습니다.", 460)
        f = QFormLayout()
        for k, unit, more in (("문서 속성", "개", "제목·작성자·작성 프로그램 등"), ("주석", "개", "메모의 내용과 작성자 정보는 삭제됩니다. 형광펜 같은 표시는 화면에 보이는 모양만 남습니다."), ("첨부 파일", "개", ""),
                              ("숨겨진 레이어", "개", "숨겨진 레이어의 텍스트와 이미지"), ("숨겨진 입력란", "개", "화면에 보이지 않는 입력란에 적힌 내용"),
                              ("잘린 영역의 내용", "개", "자르기로 숨긴 영역이나 용지 바깥에 텍스트, 이미지 또는 도형이 남은 페이지"),
                              ("PC 파일 링크", "개", "PC에 있는 파일로 연결되는 링크. 웹 링크는 유지됩니다."), ("사진 촬영 정보", "개", "촬영 위치·기기·작성자")):
            f.addRow(k, label(f"{got[k]}{unit}" + (f"  {more}" if more and got[k] else ""), wrap=True))
        b.body.addLayout(f)
        n = got["보이지 않는 텍스트"]
        text = QCheckBox(f"검색과 복사에 쓰이는 숨은 텍스트도 제거 (페이지 {n}개)")
        if n:
            b.body.addWidget(text)
            b.body.addWidget(label("제거하면 스캔 페이지에서 텍스트를 검색하거나 복사할 수 없습니다.", "sub", True))
        if b.exec():
            wipe = text.isChecked()

            def work(step):
                out = ops.clean_hidden(data, wipe, step)
                return out, ops.hidden_info(out)
            got = self.job("숨은 정보를 제거하는 중입니다.", work, True)
            if not got:
                return
            new, left = got
            self.change(new, kinds=[str])
            self.say("숨은 정보를 제거했습니다. 저장하면 새 파일에 반영됩니다." + self._fixed(), "실행 취소", self.undo)
            left = [f"{k} {left[k]}개" for k in ("숨겨진 레이어", "잘린 영역의 내용") if left[k]]
            if left:
                self.tell(f"{', '.join(left)}는 제거하지 않았습니다.")

    def flatten(self):
        """Merge field values and annotations into the page content so they can no longer be changed as fields. Notes stay, since merging would lose their content."""
        if not self._typed_ok(False):
            return
        data = self.doc.baked()

        def fix():
            was = ops.marks(data)
            out = ops.flatten(data) if was[0] else data
            return was, out, ops.marks(out)
        was, data, now = self._heavy(fix)
        n, lost = was[0] - now[0], (was[1] - now[1]).total()
        if not n:
            return self.say("이 문서에는 페이지에 고정할 입력란이나 주석이 없습니다.")
        self.change(data, kinds=[str])
        left = "와 ".join(["메모"] * bool(now[1]) + ["첨부 파일"] * bool(now[2]))
        more = (f" 형광펜 표시 등에 달린 메모 {lost}개가 삭제되었습니다." if lost else "") + (f" {left}{forms.josa_of(left, '은')} 고정하지 않았습니다." if left else "")
        self.say(f"입력란과 주석 {n}개를 페이지에 고정했습니다. 이제 따로 수정하거나 삭제할 수 없습니다.{more}{self._fixed()}", "실행 취소", self.undo)

    def save_fillable(self):
        """Turn the found fields into form fields that can also be filled in other PDF programs."""
        if not self._typed_ok(False) or len(self.view.blanks) < len(self.view.pages) and not self._find_blanks():
            return
        items = self._as_filled()
        used, key, found = {getattr(m, "group", "") for m in items if not emptied(m)}, self.view.blank_id, self.view.found
        every, own = self._all_blanks(), [b for bs in self.doc.extra.values() for b in bs]
        real = lambda b: b.kind != "stamp" or self.view.on_field(b)  # Renaming a field to 'Signature' makes it a stamp field, but it remains a field in the PDF
        bl, gone, ids = [b for b in every if key(b) not in used and real(b)], [b for b in own if b.kind == GONE], {key(b) for b in own}
        if not bl and not gone and not any(map(self.view.on_field, every)):
            raise EditError("입력란을 찾지 못했습니다. '입력란 채우기'에서 '입력란 직접 추가'를 선택해 입력란을 만든 뒤 다시 저장하세요.")
        path = ask_save(self, "입력 가능한 PDF로 저장", engine.free_path(self._folder() / f"{self.doc.name}{tr('_입력용')}.pdf"), keep=self.doc.originals, now=self.doc.out)
        data = path and self._cover_ok() and _here.no_files(self, self.doc.baked(items), self.doc.known)
        if data:
            bl = self._open_blanks(data, bl, items)
            with FZ:
                like = [(b, (w.field_type, ops.choices(self.view.fdoc, w), w.field_flags, w.text_maxlen)) for b in bl if self.view.on_field(b) for w in _fields(self.view.fdoc[b.page], b)[:1]]  # A field with a cleared value is created anew, so it inherits the choices and character limit
                was = [b for b in every if found(b)]  # A manually added field does not change an existing field even if it overlaps it
                fields = (data, bl, [b for b in was if key(b) in ids], [b for b in gone if found(b)], [b for b in was if key(b) in used and not self.view.rule(b)], [b for b in bl if not found(b)], like)  # For a formatted field, the filled value is held in the field
            out = self._heavy(lambda: ops.add_fields(*fields), "저장하는 중입니다.")
            saved = self._heavy(lambda: engine.write(path, engine.seal_up(out, self.doc.info), self.doc.originals), "저장하는 중입니다.")
            self.doc.record_sent()
            new = [b for b in self.doc.loose if real(b)]
            self.doc.stored = [b for b in own if b in new or b in self.doc.stored]
            self.doc.fields_saved()
            self._changed()
            with FZ, engine.opened(out) as x:  # Count every field in the file, not just the ones not filled this time
                n = sum(w.field_type not in (engine.fitz.PDF_WIDGET_TYPE_SIGNATURE, engine.fitz.PDF_WIDGET_TYPE_BUTTON) and w.field_display not in (1, 3) for p in x for w in p.widgets() or [])
            done = f"입력란 {n}개가 있는 PDF를 저장했습니다. 받은 사람은 PDF 뷰어에서 바로 입력할 수 있습니다." if bl and n else "입력란을 삭제한 PDF를 저장했습니다."
            if not (bl and n) and any(key(b) in used for b in every):
                done = done if gone else f"입력란 {n}개가 있는 PDF를 저장했습니다." if n else "PDF를 저장했습니다."
                done += " 입력한 내용은 PDF 본문에 저장되었습니다."
            self.say((done if every else "입력란을 모두 삭제한 PDF를 저장했습니다.") + renamed(path, saved), "폴더 열기", lambda: show_file(saved))

    def _open_blanks(self, data, bl, items=None):
        """From bl, remove form fields whose values were merged into the content by a stamp or the like on top. Typing there again would overlap two values. data is the
        content with items (the document's items if absent)."""
        empty, at = {m.group for m in (self.doc.items if items is None else items) if emptied(m)}, {}
        with FZ, engine.opened(data) as d:
            for n in {b.page for b in bl}:
                at[n] = [w.rect * d[n].rotation_matrix for w in d[n].widgets() or [] if w.field_type != engine.fitz.PDF_WIDGET_TYPE_SIGNATURE]
        return [b for b in bl if not self.view.field_value(b, True) or self.view.blank_id(b) in empty or any(close_to(r, b.rect) for r in at[b.page])]

    def compare(self):
        path, _ = QFileDialog.getOpenFileName(self, "비교할 PDF 선택", str(self._folder()), _here.FILES)
        got = read_any(self, path) if path else None
        if got:
            docs = [self.doc.baked(), got[0]]
            scans = self._heavy(lambda: [ocr.unread(x) for x in docs], "문서를 비교하는 중입니다.")
            if any(scans) and ask(self, f"스캔한 페이지 {sum(map(len, scans))}개는 텍스트를 인식해야 비교할 수 있습니다. 지금 인식할까요?", "텍스트 인식 후 비교", "제외하고 비교"):
                docs = self.job("텍스트를 인식하는 중입니다.", lambda step: [ocr.add_text(x, step)[0] for x in docs], True)
                if not docs:
                    return
                scans = self._heavy(lambda: [ocr.unread(x) for x in docs], "문서를 비교하는 중입니다.")
            with FZ:
                bare = [ocr.wordless(x) for x in docs]
            diffs, near = self.job("문서를 비교하는 중입니다.", lambda step: (d := ops.compare(*docs), _here.beside(*docs, d)))
            _here.Compare(self, *docs, self.doc.name, Path(path).stem, diffs, near, scans, bare).exec()

    @_asks_again
    def macros(self):
        m = _here.Macros(self, self.store, self.doc and (lambda: self._typed_ok(False) and (self.doc.data, self.doc.items, self.doc.name)))
        if m.exec() and m.use_current:
            data, tag, note = m.use_current
            self.change(data, kinds=[Stamp] if tag == tr("_날인") else [str])
            self.say("일괄 작업을 완료했습니다." + (f" ({note})" if note else "") + self._fixed(), "실행 취소", self.undo)

    def folder_search(self):
        if not self.search_open:
            self.search_open = _here.FolderSearch(self, self.store)
            self.search_open.opened.connect(lambda p, n, q: self._safe(lambda: self.open_path(p, n, q)))
        self.search_open.show()
        self.search_open.raise_()
        self.search_open.q.setFocus()

    def compress(self):
        if not self._typed_ok(False):
            return
        data, sizes = self.doc.baked(), (1, 3, 5, 10, None)
        b = _here.Box(self, "PDF 압축", "저장 위치 선택", "사진과 스캔 이미지의 화질을 낮춰 파일 크기를 줄입니다. 텍스트는 변경되지 않습니다.")
        c = QComboBox(editable=False)
        c.addItems([f"{n}MB 이하" if n else "화질 우선" for n in sizes])
        c.setCurrentIndex(sizes.index(5))
        f = QFormLayout()
        f.addRow("현재 파일 크기", label(size_text(len(data))))
        f.addRow("목표 크기", c)
        b.body.addLayout(f)
        note = label("", "sub", True)
        b.body.addWidget(note)

        def show(*_):
            n = sizes[c.currentIndex()]
            small = bool(n) and len(data) <= n * 1024 * 1024
            note.setText(f"파일이 이미 {n}MB보다 작습니다. 더 줄이려면 {'더 작은 크기나 ' if len(data) > 1024 * 1024 else ''}'화질 우선'을 선택하세요." if small else "")
            note.setVisible(small)
            b.yes.setEnabled(not small)
        c.currentIndexChanged.connect(show)
        show()
        if not b.exec():
            return
        path = ask_save(self, "PDF 압축", engine.free_path(self._folder() / f"{self.doc.name}{tr('_작게')}.pdf"), keep=self.doc.originals, now=self.doc.out)
        if not path:
            return
        mb = sizes[c.currentIndex()]
        data = _here.no_files(self, data, self.doc.known) if self._cover_ok() else None
        if data is None:
            return
        out, ok = self.job("PDF를 압축하는 중입니다.", lambda step: ops.compress(data, mb and mb * 1024 * 1024, step))
        real = self._heavy(lambda: engine.write(path, engine.seal_up(out, self.doc.info), self.doc.originals), "저장하는 중입니다.")
        self.doc.record_sent()
        s = f"파일 크기를 {size_text(len(data))}에서 {size_text(len(out))}로 줄였습니다." if len(out) < len(data) * .98 else f"{'' if mb else '이 화질로는 '}파일 크기를 더 줄일 수 없습니다."
        self.say(s + ("" if ok else f" 목표 크기인 {mb}MB 이하로 줄이지 못했습니다.") + renamed(path, real), "폴더 열기", lambda: show_file(real))

    def save_scanned(self):
        """Save as a new PDF made only of images that look printed and scanned."""
        if not self._typed_ok(False):
            return
        from .. import scanlook
        from .twin import Scanned
        data = self.doc.baked()
        ps, *how = Scanned(self, data).ask() or (None,)
        if ps is None:
            return
        path = ask_save(self, "스캔한 것처럼 저장", engine.free_path(self._folder() / f"{self.doc.name}{tr('_스캔')}.pdf"), keep=self.doc.originals, now=self.doc.out)
        if not path or not self._cover_ok(ps):
            return
        out = self.job("스캔한 문서처럼 변환하는 중입니다.", lambda step: scanlook.build(data, ps, *how, step), True)
        if out is None:  # Cancelled
            return
        real = self._heavy(lambda: engine.write(path, engine.seal_up(out, self.doc.info), self.doc.originals), "저장하는 중입니다.")
        self.doc.record_sent(ps)
        self.say(f"'{raw(Path(real).name)}' 파일이 저장되었습니다." + (" 기존 전자서명은 포함되지 않습니다." if self.doc.info.signed else ""), "폴더 열기", lambda: show_file(real))

    def images(self):
        if not self._typed_ok(False):
            return
        b = _here.Box(self, "페이지를 이미지로 저장", "저장 폴더 선택", width=440)
        kind, dpi, ps, gray = QComboBox(), QComboBox(), QLineEdit(placeholderText="예: 1-3, 5 (비워 두면 모든 페이지에 적용)"), QCheckBox("흑백으로 저장")
        for t, k in (("카카오톡 전송용 (너비 1600픽셀)", None), ("JPG", "jpg"), ("PNG", "png"), ("BMP", "bmp"), ("TIFF (모든 페이지를 한 파일에 저장)", "tif")):
            kind.addItem(t, k)
        for n, t in ((72, "화면용"), (150, "보통"), (200, ""), (300, "인쇄용"), (600, "고화질")):
            dpi.addItem(f"{n} dpi" + (f" ({t})" if t else ""), n)
        dpi.setCurrentIndex(1)
        f = QFormLayout()
        long, wide = QCheckBox("한 장으로 길게 이어서 저장", toolTip="너무 길어지면 여러 파일로 나누어 저장합니다"), QComboBox()
        for n, t in ((720, "작게"), (1080, "보통"), (1600, "크게")):
            wide.addItem(f"{n}픽셀 ({t})", n)
        wide.setCurrentIndex(1)
        f.addRow("형식", kind)
        f.addRow("해상도", dpi)
        f.addRow("이미지 너비", wide)
        f.addRow("저장할 페이지", ps)
        f.addRow("", gray)
        f.addRow("", long)
        b.body.addLayout(f)

        def show(*_):
            on = long.isChecked()
            for i in (0, 3, 4):  # The first has its own width, and messengers can't show the last two
                kind.model().item(i).setEnabled(not on)
            if on and kind.currentIndex() not in (1, 2):
                kind.setCurrentIndex(1)
            f.setRowVisible(1, not on)
            f.setRowVisible(2, on)
            dpi.setEnabled(kind.currentIndex() > 0)
            gray.setEnabled(on or kind.currentIndex() > 0)
        kind.currentIndexChanged.connect(show)
        long.toggled.connect(show)
        show()
        b.check = lambda: self._some_pages(ps.text())
        if not b.exec():
            return
        pages = self._some_pages(ps.text())
        folder = QFileDialog.getExistingDirectory(self, "이미지 저장 폴더 선택", str(self._folder()))
        if folder and self._bared_ok(pages=pages):
            data, name, k, n, g = self.doc.baked(), self.doc.name, kind.currentData(), dpi.currentData(), gray.isChecked()
            if long.isChecked():
                w = wide.currentData()
                fs = self.job("이미지로 변환하는 중입니다.", lambda step: ops.long_images(data, folder, name, k or "jpg", w, pages, g, step), True)
                return fs and self.say(f"'{raw(Path(fs[0]).name)}' 파일이 저장되었습니다." if len(fs) == 1 else f"이미지가 길어 파일 {len(fs)}개로 나누어 저장했습니다.", "폴더 열기", lambda: show_file(fs[0]))
            fs = self.job("이미지로 변환하는 중입니다.", lambda step: ops.export_images(data, folder, name, k, n, pages, g, step) if k else ops.to_images(data, folder, name, pages=pages))
            self.say(f"이미지 파일 {len(fs)}개를 저장했습니다.", "폴더 열기", lambda: show_file(fs[0]))

    def photos(self):
        data = self.doc.baked()
        got = self.job("이미지를 찾는 중입니다.", lambda step: ops.find_images(data, step), True)
        if got:
            if self._bared_ok("추출", {n for n, *_ in got}):
                _here.Photos(self, got, self._folder(), self.doc.name, self.doc.originals).exec()
        elif got is not None:
            self.say("이 문서에 저장할 이미지가 없습니다.")

    def seam(self):
        if len(self.view.pages) < 2:
            raise EditError("간인은 앞뒤 페이지에 걸쳐 찍는 도장이므로 2페이지 이상인 문서에만 찍을 수 있습니다.")
        rs = library.recent_images(self.store)
        b = _here.Box(self, "간인 찍기", "간인 찍기", "앞 페이지의 오른쪽 가장자리와 다음 페이지의 왼쪽 가장자리에 도장이 절반씩 찍힙니다.")
        s = StampPick(self.store, none="도장 이미지 선택")
        mm, y, spread = length(5, 60, 18), QSpinBox(minimum=5, maximum=95, value=50, suffix=" %"), QCheckBox("도장 하나를 나누어 각 페이지의 오른쪽 가장자리에 찍기")
        if rs:
            s.rec, s.mm = rs[0], rs[0]["mm"]
            s.refresh()
            mm.setValue(s.mm)
        s.changed.connect(lambda: mm.setValue(s.mm))
        f = QFormLayout()
        f.addRow("도장", s)
        f.addRow("도장 크기", mm)
        f.addRow("위쪽 여백", y)
        f.addRow("", spread)
        b.body.addLayout(f)

        def check():
            if not s.rec:
                raise EditError("간인에 사용할 도장 이미지를 선택하세요.")
        b.check = check
        if b.exec():
            how = s.png(), mm.value(), y.value(), spread.isChecked()
            items = self._heavy(lambda: engine.seam_stamps(self.doc.data, *how))
            self.view.add(items, select=False)
            self.say(f"{len(items)}곳에 간인을 찍었습니다.", "실행 취소", self.undo)

    def find_private(self):
        self.tool("mask")
        data = self.doc.baked()

        def look():
            with engine.opened(data) as d:
                return textedit.find_items(data, _kinds()), [p.number + 1 for p in d if ocr.needs(p)], any(ocr.was_read(p) for p in d)
        (self.found, scan, read), self.found_in = self._heavy(look, "개인정보를 검색하는 중입니다."), self.doc.data
        self.panel_kind = None
        self._panel()
        check = "스캔한 페이지에는 찾지 못한 번호가 있을 수 있습니다." if read else ""
        if scan:
            self.tell(f"{_here.page_span(scan).replace('-', '~')}페이지는 스캔한 이미지라 개인정보를 찾지 못했습니다.", "텍스트 인식", self._read_and_find)
        elif read:
            self.tell(check)
        if not self.found:
            self.say("개인정보를 찾지 못했습니다. 이름은 검색하지 않으니 직접 확인하세요.")

    def _read_and_find(self):
        """Recognize the text of scanned pages and find personal information again."""
        was = self.doc.data
        self.read_scan()
        if self.doc and self.doc.data is not was:
            self.find_private()

    # ----- blanks and forms -----
    def toggle_blanks(self):
        on = self.acts["blanks"].isChecked()
        self.store.set("always_blanks", on)
        self._see_blanks(on or self.filling)

    def _see_blanks(self, on):
        """Turn field marks on and off. Off at first, and shown only while 'Fill fields' is in use."""
        self.view.show_blanks = on
        self.view._refresh_blanks()
        self.view.idle.start()

    def toggle_fill(self):
        """Start or finish filling fields."""
        if self.panel_kind != "fill":
            return self.fill_panel()
        self.end_fill()

    def end_fill(self):
        self.panel_kind, self.filling = None, False
        self._see_blanks(self.store.get("always_blanks", False))
        self._panel()

    def fill_panel(self, go=True):
        """Open the 'Fill fields' panel. With go, move to a page that has somewhere to type."""
        self.tool("select")
        self.view.scene().clearSelection()
        if self.note_fn == self.fill_panel:
            self.note.hide()
        self._see_blanks(True)
        if self._find_blanks():
            self._adopt()
            self._show_fill()
            bl = self._all_blanks()
            if go and bl and not {b.page for b in bl} & {*self.view.visible_pages()}:  # If the places to type are on another page, show that page
                self.view.point_at(bl[0])
        elif not self.store.get("always_blanks", False):
            self._see_blanks(False)

    def _written_on(self):
        """Text written over fields with the text tool {field: text}."""
        v, new = self.view, {}
        used = {getattr(m, "group", "") for m in self.doc.items if not emptied(m)}
        for m in self.doc.items:
            if isinstance(m, Text) and not m.group and m.text.strip() and not m.angle and m.alpha == 1:  # A field cannot show rotated or faded text
                c = area(m).center()
                b = next((b for b in v.all_blanks(m.page) if b.kind not in ("check", "stamp") and not b.parts and b.rect[0] <= c.x() <= b.rect[2] and b.rect[1] <= c.y() <= b.rect[3]), None)
                if b and v.blank_id(b) not in used and v.blank_id(b) not in new:
                    new[v.blank_id(b)] = m
        return new

    def _as_filled(self):
        """The item list with text written over fields marked as those fields' content. The document is not changed."""
        mine = {id(m): g for g, m in self._written_on().items()}
        return [dataclasses.replace(m, group=mine[id(m)]) if id(m) in mine else m for m in self.doc.items]

    def _adopt(self):
        """Treat text written over a field as that field's content. Otherwise it is saved overlapping the filled value."""
        new = self._written_on()
        for g, m in new.items():
            m.group = g
        if new:
            self.view._refresh_blanks()

    def _spotted(self, n):
        """Notify once when a document with fields is opened. No notice if there are only empty table cells."""
        named = {b.kind for b in self.view.all_blanks(n)} & {"name", "phone", "address", "birth", "email", "company", "dept", "title", "bank", "bizno"}
        if self.note.isHidden() and not self.view.show_blanks and (len(named) > 1 or self.view.fields(n)):
            self.tell("내용을 입력할 수 있는 문서입니다.", "입력란 채우기", self.fill_panel, brief=True)

    def _copy_color(self, c):
        c = c.upper()
        QApplication.clipboard().setText(c)
        self.store.change("colors", lambda cs: [c] + [x for x in cs if x != c][:11], [])
        self.say(f"색상 코드 {c}를 복사했습니다.")
        self.panel_kind = None
        self._panel()

    def present(self, first=False):
        """Show only the document, filling the screen. With first start from the first page, otherwise from the current one."""
        if not self.doc or not self.view.close_editor():
            return
        self._end_show()
        self.show_window = w = Show(*self._now_shown(), 0 if first else self.view.current(), self.store, self)
        w.web.connect(self.open_web)
        w.closed.connect(self._presented)
        w.begin()

    def _now_shown(self):
        """(document content, pages to put on one screen) to show in full screen. Note the current content to know whether the document changed afterwards."""
        d, v = self.doc, self.view
        self.showing, self.shown = (d.data, copy.deepcopy(d.items)), {n: n for n in range(len(v.pages))}
        return d.baked(), [[p.n if p else None for p in r] for r in v.rows()]

    def _reshow(self):
        """If the document is edited while full screen is on, show the edited look in full screen too."""
        w, last = self.show_window, len(self.view.pages) - 1
        if not w:
            return
        if not FZ.acquire(blocking=False):  # If other work is using the PDF, try a bit later
            return self.show_timer.start()
        try:
            n = next((self.shown[k] for k in range(w.page(), len(w.sizes)) if k in self.shown), last)  # If the viewed page was deleted, the next one
            w.load(*self._now_shown(), n)
        except Exception as e:  # End full screen so the look before covering does not stay visible
            library.log_error(e)
            self._end_show()
        finally:
            FZ.release()

    def _presented(self, n):
        """On leaving full screen, go to the last viewed page."""
        self.show_window, n = None, self.shown.get(n)
        if n is not None and n != self.view.current():
            self.turn(lambda: self.view.leap(lambda: self.view.go(n)))
        self.activateWindow()
        self.view.setFocus()

    def _end_show(self):
        """Opening another document or closing the document also ends full screen."""
        w, self.show_window = self.show_window, None
        if w:
            w.closed.disconnect(self._presented)
            w.close()

    def follow_link(self, to):
        """A link in the document was clicked."""
        if isinstance(to, str):
            return self.open_web(to)
        self.turn(lambda: self.view.leap(lambda: self.view.go(*to)))
        self.say(f"{to[0] + 1}페이지로 이동했습니다.", "이전 위치로 이동", self.retrace)

    def retrace(self, back=True):
        """Go back to the previous view position, or return to the one before going back."""
        if not self.doc:
            return
        went = []
        self.turn(lambda: went.append(self.view.retrace(back)))
        if not went[0]:
            self.say("이전 위치가 없습니다." if back else "다음 위치가 없습니다.")

    def open_web(self, uri):
        """Before opening an address in the document, show where it goes. The written address and the real one may differ."""
        if ask(self.show_window or self, f"다음 주소를 열까요?\n\n{uri}", "열기"):
            QDesktopServices.openUrl(QUrl(uri))

    def _p_body(self, _):
        lay = self._new_panel("본문 편집")
        lay.addWidget(label("수정할 텍스트를 클릭하세요. 내용을 바꾸고 Enter를 누르면 적용됩니다.\n\n텍스트 옆에 표시되는 도구 모음에서 글꼴, 크기, 색을 바꾸거나 텍스트를 굵게 표시할 수 있습니다.\n\n편집을 끝내려면 Esc를 누르세요.", wrap=True))
        lay.addWidget(button("찾기 및 바꾸기", lambda: self._safe(self.open_find)))

        def pick():
            from .gridwork import pick
            pick(self)
        lay.addWidget(button("표 편집", lambda: self._safe(pick), tip="표의 행, 열, 셀을 삽입·삭제하거나 나누고 병합"))
        lay.addStretch(1)

    def _p_hand(self, _):
        lay = self._new_panel("손 도구")
        lay.addWidget(label("문서를 드래그하면 화면이 이동합니다.\n\n다른 도구를 쓸 때도 스페이스바를 누른 채 드래그하면 됩니다.", wrap=True))
        lay.addStretch(1)

    def _p_snip(self, _):
        lay = self._new_panel("부분 캡처")
        lay.addWidget(label("복사할 영역을 드래그하세요. 취소하려면 Esc를 누르세요.", wrap=True))
        lay.addStretch(1)

    def _p_laser(self, _):
        lay, laser = self._new_panel("레이저 포인터"), self.view.laser
        color, size = laser.look()
        lay.addWidget(label("마우스로 원하는 곳을 가리키세요. 끄려면 Esc를 누르세요.", wrap=True))
        lay.addWidget(label("색상", "sub"))
        lay.addWidget(Color(LASERS, color, lambda c: laser.set_look(color=c)))
        lay.addWidget(label("크기", "sub"))
        c = QComboBox()
        for t, n in SIZES.items():
            c.addItem(t, n)
        c.setCurrentIndex(max(0, c.findData(size)))
        c.currentIndexChanged.connect(lambda *_: laser.set_look(size=c.currentData()))
        lay.addWidget(c)
        lay.addWidget(button("전체 화면 보기", lambda: self._safe(self.present)))
        lay.addStretch(1)

    def _p_drop(self, _):
        lay = self._new_panel("스포이드")
        lay.addWidget(label("문서에서 색상을 확인할 위치에 마우스 포인터를 올리면 색상 코드가 표시됩니다. 클릭하면 코드가 복사됩니다.", wrap=True))
        cs = self.store.get("colors", [])
        if cs:
            lay.addWidget(label("최근 색상", "group"))
        for c in cs:
            b, pm = button(c, lambda c=c: self._copy_color(c), "nav", tip="색상 코드 복사"), QPixmap(18, 18)
            pm.fill(QColor(c))
            b.setIcon(QIcon(pm))
            b.setIconSize(QSize(18, 18))
            lay.addWidget(b)
        lay.addStretch(1)

    def _find_blanks(self):
        """Find fields on all pages. False if cancelled."""
        data, n = self.doc.data, len(self.view.pages)

        def work(step):
            out = {}
            with engine.opened(data) as d:
                for i in range(n):
                    step(i, n)
                    out[i] = self.view.blanks[i] if i in self.view.blanks else blanks.detect(d[i])
            return out
        got = self.job("입력란을 찾는 중입니다.", work, True)
        if got is None:
            return False
        self.view.blanks.update(got)
        self.view._refresh_blanks()
        return True

    def _look_again(self, ns, found):
        """Find fields again only on the ns pages. Other pages reuse the earlier found."""
        with FZ:
            self.view.blanks = {**found, **{n: blanks.detect(self.view.fdoc[n]) for n in ns}}
        self.view._refresh_blanks()

    def _follow(self, ns, found, was):
        """If editing the page content moved fields, move renamed or deleted fields to the new positions too. found is the fields found before the edit and was is the
        content then."""
        d, v = self.doc, self.view
        if not d.moves or d.moves[-1].old is not was or d.moves[-1].new is not d.data:
            d.moves = [m for m in d.moves if any(m.old is s[0] for s in d.undo)] + [Move(was, d.data, {n: n for n in range(len(v.pages))})]
        every = d.moves[-1].ids  # New positions are added here below
        have = {g.split(":")[0] for g in [*d.draft, *(getattr(m, "group", "") for m in d.items)]}  # Pages with fields that have typed or filled values
        mine = [n for n in ns if n in found and (d.extra.get(n) or str(n) in have)]
        if not mine:
            return
        self._look_again(mine, {n: bs for n, bs in found.items() if n not in ns})
        for n in mine:
            if len(found[n]) != len(v.blanks[n]):  # If the number of fields grew or shrank, we cannot tell which one moved
                continue
            pairs, now = list(zip(found[n], v.blanks[n])), []
            ids = {v.blank_id(a): v.blank_id(b) for a, b in pairs}
            far = {v.blank_id(a): (b.rect[0] - a.rect[0], b.rect[1] - a.rect[1]) for a, b in pairs}
            for x in d.extra.get(n, []):
                b = next((b for a, b in pairs if same_place(x, a.rect)), None)
                now.append(dataclasses.replace(x, rect=b.rect, parts=b.parts, size=b.size, align=b.align, year=b.year) if b else x)
                ids[v.blank_id(x)] = v.blank_id(now[-1])
            if now:
                d.extra[n] = now
            every |= ids
            d.draft = {ids.get(k, k): w for k, w in d.draft.items()}
            d.hands = moved(d.hands, ids)
            for k, m in reversed([*enumerate(d.items)]):
                if g := getattr(m, "group", ""):
                    m.group, (x, y) = ids.get(g, g), far.get(g, (0, 0))
                    if x or y:
                        over = [i for i in d.items[k + 1:] if isinstance(i, Mask) and i.page == m.page and area(i).intersects(area(m))]
                        shift(m, x, y)
                        for i in over:
                            new = dataclasses.replace(i, x=i.x + x, y=i.y + y, spot=())
                            if new not in d.items:
                                d.items.insert(next(j for j, o in enumerate(d.items) if o is i) + 1, new)  # If a filled value was covered, cover the moved position too. The content may have been covered as well, so leave the original cover
        self.view.show_items()
        v._refresh_blanks()
        if self.panel_kind == "fill":
            self._show_fill()

    def _all_blanks(self):
        """All blanks in the document. Same names are told apart with numbers."""
        own = {id(b) for bs in self.doc.extra.values() for b in bs}  # A hand-given name is used as is even if it ends in digits
        return blanks.number([dataclasses.replace(b, label=b.label if id(b) in own else re_label(b.label)) for n in range(len(self.view.pages)) for b in self.view.all_blanks(n)])

    def _filled(self, bl):
        """Values currently filled in fields. {field name: value}"""
        out = {}
        for b in bl:
            ms = [m for m in self.doc.items if getattr(m, "group", "") == self.view.blank_id(b)]
            if b.kind == "check":
                v = bool(ms)
            elif b.kind == "stamp":
                v = next((self._stamp_of(m) for m in ms if isinstance(m, Picture)), "")
            else:
                v = self._date_in(b, ms) if b.parts else self.view.value_of(b)
            if v:
                out[b.label] = v
        return out

    def _stamp_of(self, m):
        """(image record, width) representing stamp m placed in the document like a stamp picked in the panel."""
        def same(r):
            with suppress(OSError):
                return library.image_bytes(r) == m.png
        r = next(filter(same, library.recent_images(self.store)), {"file": "", "name": "문서에 넣은 이미지", "mm": m.w / MM})
        return {**r, "png": m.png}, r["mm"]

    def _date_in(self, b, ms):
        """A date filled split into year, month and day. If the year is printed in the document, read that year."""
        got = [m.text for m in sorted(ms, key=lambda m: m.x)]
        if len(got) == 2:
            x, y0, _, y1 = b.parts[0][:4]
            got.insert(0, "".join(c["c"] for ln in self.view.page_chars(b.page) for c in ln
                                  if c["c"].isdigit() and x - b.size * 3 < c["r"].x0 < x and y0 < (c["r"].y0 + c["r"].y1) / 2 < y1)[-4:])
        d = suggest.parse_date("-".join(got)) if len(got) == 3 else None
        return suggest.date_text(d, self.vault.get("date_style") or suggest.DATE_STYLES[0]) if d else ""

    def _filled_here(self, g):
        """Field g was filled directly in the document. Leaving an unapplied value in the panel would overwrite the document edit when applied later. Note the removed
        value so undo brings it back."""
        self.doc.undo[-1][-1].update(self.doc.take(g))
        if self.panel_kind == "fill":
            self.fill_here(g)

    def _show_fill(self):
        if len(self.view.blanks) < len(self.view.pages) and not self._find_blanks():
            return
        bl, key = self._all_blanks(), self.view.blank_id
        self.panel_kind, self.filling = "fill", True
        if not self.view.show_blanks:
            self._see_blanks(True)
        self._light(self.view.mode)
        self._place_panel(True)
        lay = self._new_panel("입력란 채우기")
        if not bl:
            lay.addWidget(label("이 문서에서 입력란을 찾지 못했습니다.", wrap=True))
            lay.addWidget(label("직접 만들려면 '입력란 직접 추가'를 클릭한 뒤 문서에서 입력할 영역을 드래그하세요.", "sub", True))
        else:
            fs = []
            for b in bl:
                if b.label not in [f.key for f in fs]:
                    fs.append(forms.Field(b.label, b.kind, multi=b.rect[3] - b.rect[1] > 45))
            from .widgets import Popup
            if not hasattr(self, "pop"):
                self.pop = Popup(self)
            have = self._filled(bl)
            w = Fields(fs, {k: v for k, v in have.items() if not isinstance(v, tuple)}, self.vault, self.store, self.pop, "left")
            w.picked({k: v for k, v in have.items() if isinstance(v, tuple)})  # Stamps already placed
            w.settle(False)  # Picking another person also replaces the birth date and address originally in the document with that person's
            read = lambda: {**w.values(), **w.picked()}  # For a stamp, the chosen image and size
            shown = read()
            for b in bl:  # If the panel is rebuilt before applying, keep showing the typed values
                v = self.doc.draft.get(key(b))
                if v is not None and _fits(b.kind, v):  # Drop fields that became or stopped being stamps through renaming
                    w.picked({b.label: v or (None, 18)}) if b.kind == "stamp" else w.put(b.label, v)

            for now, was in zip((w.auto, w.by, w.who, w.of), self.doc.hands if self.doc.draft else ()):  # Also carry over whether the value came from picking a person, so picking another does not leave the previous person's address
                now.update({b.label: was[key(b)] for b in bl if key(b) in was})

            sums, rule = self.view.sums(), {key(b): self.view.rule(b) for b in bl}
            auto = {b.label for b in bl if (f := rule[key(b)]) and f.calc}
            for b in bl:
                if why := self.view.locked(b):
                    w.lock(b.label, why)

            def put_in(label, s):
                """Change a panel item. Block signals so it is not recalculated."""
                w.blockSignals(True)
                w.put(label, s)
                w.blockSignals(False)
            last = w.values()

            def count_up():
                """Update items computed as you type. Unchanged items use the value that was in the document."""
                v = w.values()
                for b in bl:  # If the same field is in several places, change them together
                    if (f := rule[key(b)]) and len(f.places) > 1 and v[b.label] != last[b.label]:
                        for o in bl:
                            if rule[key(o)] is f and v[o.label] != v[b.label]:
                                put_in(o.label, v[b.label])
                                v[o.label] = last[o.label] = v[b.label]
                last.update(v)
                raws, names = sums.raws(self.doc.items), set()
                for b in bl:
                    f = rule[key(b)]
                    if f and not f.calc and v[b.label] != shown[b.label]:
                        names.add(f.name)
                        raws[f.name] = f.read(v[b.label])
                got = sums.run(raws, names)
                for b in bl:
                    f = rule[key(b)]
                    if f and f.calc and v[b.label] != (s := f.show(got[f.name])[0] if f.name in got else shown[b.label]):
                        put_in(b.label, s)

            def check(label):
                """Warn if a finished entry does not fit the format or range."""
                f = next((rule[key(b)] for b in bl if b.label == label), None)
                if f and not f.locked and (s := w.values()[label]) != shown[label]:
                    try:
                        f.read(s, label)
                    except EditError as e:
                        self.say(str(e))
            w.left.connect(check)

            kinds = {key(b): b.kind for b in bl}
            kept = lambda: {g: v for g, v in self.doc.draft.items() if g not in kinds or not _fits(kinds[g], v)}  # Values of fields deleted or turned into stamps. Undo shows them again

            def typed():
                if sums:
                    count_up()
                v, was, lay = read(), self.doc.draft, self.doc.hands[-1] if self.doc.hands else {}
                self.doc.draft = {**kept(), **{key(b): v[b.label] for b in bl if v[b.label] != shown[b.label] and b.label not in auto}}
                ids, page = {b.label: key(b) for b in bl}, {key(b): b.page for b in bl}
                lay = {g: lay.get(g, ()) if g not in page or was.get(g) == x else self._lying(page[g]) for g, x in self.doc.draft.items()}
                self.doc.hands = *({ids[k]: x for k, x in now.items() if k in ids} for now in (w.auto, w.by, w.who, w.of)), lay
            w.changed.connect(typed)

            def here(g):
                """Show values filled directly in the document in the panel too. Values noted in the panel are discarded."""
                f = rule.get(g)
                for b in bl:
                    if key(b) == g or f and (o := rule[key(b)]) and (o.calc or o is f):
                        put_in(b.label, self._filled([b]).get(b.label, ""))
                        shown[b.label] = read()[b.label]
                w.changed.emit()
            self.fill_here = here
            count = label("", wrap=True)
            pages = _here.page_span(sorted({b.page + 1 for b in bl})).replace("-", "~")

            def tell():
                v, mine = read(), [f for f in fs if f.key not in w.shut]
                n, k = len(mine), sum(bool(v[f.key] if not isinstance(v[f.key], tuple) else v[f.key][0]) for f in mine)
                count.setText(f"입력할 항목이 {n}개 있습니다. ({pages}페이지)" if not k else f"입력란 {n}개 중 {k}개를 채웠습니다." if k < n else f"입력란 {n}개를 모두 채웠습니다.")
            if sums and self.doc.draft:
                count_up()
            tell()
            w.changed.connect(tell)
            w.entered.connect(lambda k: next((self.view.point_at(b) for b in bl if b.label == k), None))
            lay.addWidget(count)
            lay.addWidget(label("항목을 클릭하면 문서에서 입력할 위치를 보여 줍니다. 입력을 마치면 '문서에 적용'을 클릭하세요.", "sub", True))
            lay.addWidget(w)

            def put():
                v, gs, items, mine = read(), {}, [], set()  # items is [(field, things to insert)]
                for b in bl:
                    if v[b.label] == shown[b.label] or b.label in auto:  # Leave untouched fields as they are
                        continue
                    if b.kind == "stamp":
                        s = w.w[b.label]
                        got = blanks.items_for(b, None, image=s.png(), mm=s.mm) if s.rec else []
                    else:
                        got = self.view.items_for(b, v[b.label])
                    for m in got:
                        m.group = key(b)
                        if not emptied(m):
                            gs[m.group] = 1
                    items += [(b, got)] if got else []
                    mine.add(key(b))
                old = [m for m in self.doc.items if getattr(m, "group", "") in mine]
                if not items and not old:
                    return self.say("변경된 내용이 없습니다." if any(v.values()) else "입력한 내용이 없습니다.")
                rest = [m for m in self.doc.items if not any(m is x for x in old)]
                at = [(self._under(b, rest, got), got) for b, got in items]
                new = []
                for n, i in enumerate([*rest, None]):
                    new += [m for k, got in at if k == n for m in got] + ([i] if i else [])
                new = self.view.settled(new, [b for b in bl if key(b) in mine])
                self.doc.push()  # Erased fields are erased in the document too
                self.doc.items = new
                for b in bl:
                    if rule[key(b)]:  # Show it as it went into the document, like 1234 changed to 1,234
                        put_in(b.label, self.view.value_of(b))
                last.update(w.values())
                shown.update(v := read())
                self.doc.draft = kept()
                self.view.show_items()
                self._changed()
                full, need = self._filled(bl), [b for b in bl if b.kind not in ("check", "stamp") and b.label not in w.shut] or [b for b in bl if b.kind == "stamp"]
                if gs and not self.store.get("always_blanks", False) and all(b.label in full for b in need):  # When everything is filled, show the finished document
                    QTimer.singleShot(0, self.end_fill)
                self.say(f"입력란 {len(gs)}개를 채웠습니다." if gs else "입력란의 내용을 삭제했습니다.", "실행 취소", self.undo)
                if any(b.kind not in ("stamp", "check") and key(b) in gs for b in bl) and may_keep(self, self.vault):  # If only stamps were placed, there is no information to keep
                    w.remember([self.view.field_value(b) for b in bl] + [v[k] for k in auto])  # Do not save other people's information that was originally in the document
            self.put_fill = put
            lay.addWidget(button("문서에 적용", lambda: self._safe(put), "main"))
        lay.addWidget(button("입력란 직접 추가", lambda: self.tool("blank")))
        if bl:
            lay.addWidget(label("입력란을 마우스 오른쪽 버튼으로 클릭하면 이름이나 종류를 바꾸거나 삭제할 수 있습니다.", "sub", True))
        if bl and lang.korean():
            lay.addWidget(button("양식으로 저장", lambda: self._safe(self.save_form)))
            lay.addWidget(label("이 문서를 자주 작성한다면 양식으로 저장해 두세요. 다음에는 '새 문서'에서 이 양식을 선택하면 됩니다.", "sub", True))
        lay.addStretch(1)
        self._readable()
        self._share_keys(self.panel_scroll.widget())

    def _new_blank(self, n, r):
        name, ok = QInputDialog.getText(self, "입력란 추가", "입력란 이름을 입력하세요.\n'성명', '작성일', '주소', '도장' 등으로 지정하면 항목에 맞는 내용이 추천됩니다.")
        self.tool("select")
        if ok and name.strip():
            self.doc.push()
            self.doc.extra.setdefault(n, []).append(blanks.Blank(n, r, name.strip(), self._kind(name), own=time.time_ns()))
            self._changed()
            self.view._refresh_blanks()
        self._show_fill()

    @staticmethod
    def _kind(name):
        """Field kind decided by name."""
        return "stamp" if name.strip() in ("도장", "인감", "직인", "서명") else suggest.kind_of(name)

    def _rename_blank(self, b):
        name, ok = QInputDialog.getText(self, "입력란 이름 바꾸기", "입력란 이름을 입력하세요.", text=b.label)
        name = name.strip()
        if ok and name and name != b.label:
            seal = b.kind == "stamp" and any(x.kind == "stamp" and close_to(x.rect, b.rect) for x in self.view.blanks.get(b.page, []))  # Found from the seal mark text
            k = b.kind if b.parts or b.kind == "check" or seal else self._kind(name)  # Dates split into year, month and day, check boxes and the seal mark have fixed forms
            self._put_blank(b, f"입력란 이름을 바꿨습니다. 새 이름은 '{raw(name)}'입니다.", label=name, cell=b.cell or k == "stamp" != b.kind, kind="money" if k == "text" and b.kind == "money" else k)

    def _put_blank(self, b, say, **new):
        """Change a field's name or kind. For a field found by the program, put the change separately in extra, and view.all_blanks uses it instead of the found one.
        Fields originally in the PDF are changed in the document too."""
        d, to, ms, found = self.doc, dataclasses.replace(b, **new), self.view.selected(), self.view.blanks
        with FZ:
            data = _refield(d.data, b, "" if to.kind == GONE else to.label)
        d.push()
        bs = d.extra.get(b.page, [])
        d.extra[b.page] = [to if x is b else x for x in bs] if any(x is b for x in bs) else bs + [to]
        if to.kind == GONE:  # Delete the filled value too
            d.items = [m for m in d.items if getattr(m, "group", "") != self.view.blank_id(b)]
        if data is not d.data:
            d.twins = [t for t in d.twins if any(t[0] is s[0] for s in d.undo)] + [(d.data, data)]
            d.data = data
            d.kinds.add(str)
            self.view.load(d, True)
            self._look_again([b.page], found)
            if to.kind == GONE:  # Deleting something that was in a table cell makes the now empty cell be found as a new field
                more = [x for x in self.view.blanks[b.page] if x not in found.get(b.page, []) and engine.fitz.Rect(x.rect).intersects(b.rect)]
                d.extra[b.page] = [x for x in d.extra[b.page] if x is not to] + [dataclasses.replace(x, kind=GONE, label="") for x in (to, *more)]  # Already deleted from the PDF, so blank the name to mark that there is nothing separate to save
            self._thumbs([b.page])
        elif to.kind == GONE and not self.view.found(b) and not any(x.own == b.own if b.own else x.page == b.page and same_place(x, b.rect) for x in d.stored):
            d.extra[b.page].remove(to)  # A field added manually and deleted before saving need not leave a trace
        self.view.show_items(ms)
        self._changed()
        if self.panel_kind == "fill":
            self._show_fill()
        self.say(say, "실행 취소", self.undo)

    def save_form(self):
        if not self._typed_ok(False) or len(self.view.blanks) < len(self.view.pages) and not self._find_blanks():
            return
        bl = self._all_blanks()
        if not bl:
            raise EditError("양식에 저장할 입력란이 없습니다. '입력란 채우기'에서 '입력란 직접 추가'를 선택해 입력란을 만든 뒤 다시 저장하세요.")
        name, ok = QInputDialog.getText(self, "양식으로 저장", f"입력란 {len(bl)}개가 포함된 양식을 저장합니다.\n양식 이름을 입력하세요.", text=self.doc.name)
        if ok:
            over = forms.has_mine(name)
            if over and not ask(self, f"같은 이름의 양식이 있습니다.\n'{name.strip()}' 양식을 현재 문서로 덮어쓸까요?", "덮어쓰기"):
                return
            if self.doc.info.password and not ask(self, "암호로 보호된 문서입니다. 양식은 암호 없이 이 PC에 저장됩니다. 계속할까요?", "양식으로 저장"):
                return
            with FZ:  # Drop values filled into fields; apply covered or erased parts and added text to the form. Clear original values of form fields under a stamp or with changed values
                every = self._as_filled()
                items, now = [i for i in every if not getattr(i, "group", "")], {getattr(i, "group", "") for i in every}
                items += [Text(b.page, b.rect[0], b.rect[1], "", group=self.view.blank_id(b)) for b in bl if self.view.field_value(b, True)
                          and (self.view.blank_id(b) in now or any(engine.over(i, engine.fitz.Rect(b.rect)) for i in items if i.page == b.page))]
                data = engine.render(self.doc.data, items)
            data = _here.no_files(self, data, self.doc.known) if self._cover_ok() else None
            if data is None:
                return
            name = forms.save_mine(name, data, self._open_blanks(data, bl, items), over)  # If another window saved under the same name while asking, this is the numbered name
            self.doc.record_sent()
            self.doc.stored = [b for bs in self.doc.extra.values() for b in bs]
            self.doc.fields_saved()
            self._changed()
            self.say(f"'{name}' 양식을 저장했습니다.", "이 양식으로 새 문서 만들기", lambda: self.new_document("mine:" + name))

    # ----- tools and right-side settings -----
    def tool(self, k, keep=False):
        if not self.doc:
            return
        if not self.view.close_editor():
            return self._recheck()
        self.view.touch()
        self._light(k)
        if self.snip_bar:
            self.snip_bar.hide()
        sel = self.view.selected() if keep else []
        self.view.set_mode(k)
        if k == "blank":
            self.say("문서에서 텍스트를 입력할 영역을 드래그하세요.")
        if k == "image" and not self.view.image:
            rs = library.recent_images(self.store)
            if rs:
                self.use_image(rs[0], False)
        if sel:
            self.view.show_items(sel)
        self.panel_kind = None
        if self.filling and k != "blank":  # Switching to another tool ends field filling
            self.filling = False
            self._see_blanks(self.store.get("always_blanks", False))
            self._light(k)
        self._panel()

    def _light(self, k):
        """Check only the current tool's button. While filling fields check only 'Fields', and uncheck all while using a tool with no button, like crop or hand."""
        g = next(iter(self.tool_btns.values())).group()
        g.setExclusive(False)
        for n, b in self.tool_btns.items():
            b.setChecked(not self.filling and (n == k or n == "select" and k == "blank"))
        g.setExclusive(True)
        self.fill_btn.setChecked(self.filling)

    def draw(self, kind):
        """Draw with the pen tool. kind is the shape; if empty, draw freehand."""
        self.view.pen["kind"] = kind
        self.tool("pen")

    def press_tool(self, k):
        """A toolbar button was clicked. Clicking the active tool again returns to 'Select'. Clicking 'Pen' while drawing shapes switches to the pen."""
        on = self.view.mode == k and not (k == "pen" and self.view.pen["kind"])
        self.pick_tool("select" if on else k)

    def pick_tool(self, k):
        """Tool picked from the toolbar or a shortcut. 'Pen' draws freehand regardless of any shape picked earlier, as in the menu."""
        self.draw("") if k == "pen" else self.tool(k)

    def _tool_key(self, e):
        """If it is a single-letter shortcut, pick that tool and return True."""
        key = {Qt.Key_V: "select", Qt.Key_T: "text", Qt.Key_I: "image", Qt.Key_P: "pen", Qt.Key_H: "marker", Qt.Key_E: "erase", Qt.Key_M: "mask", Qt.Key_B: "mosaic", Qt.Key_C: "drop", Qt.Key_L: "laser", Qt.Key_D: "body",
               Qt.Key_U: "under", Qt.Key_S: "strike", Qt.Key_N: "note"}.get(e.key())
        sign = {Qt.Key_K: "V", Qt.Key_O: "O", Qt.Key_X: "X"}.get(e.key())
        if sign and self.doc and e.modifiers() == Qt.NoModifier:
            self.put_sign(sign)
            return True
        if key and self.doc and e.modifiers() == Qt.NoModifier:
            self.strike(key) if key in ("under", "strike") else self.pick_tool(key)
            return True

    def keyPressEvent(self, e):
        if not self._tool_key(e):
            super().keyPressEvent(e)

    def _new_panel(self, title):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(16, 16, 14, 16)
        lay.setSpacing(10)
        lay.addWidget(label(title, "h2"))
        self.tint = None
        old, on = self.panel_scroll.widget(), self.focusWidget()
        if old:
            self._stop_picking(old)
            for x in old.findChildren(QWidget):  # Keep a disappearing field from changing the document when it loses focus
                x.blockSignals(True)
            if on and old.isAncestorOf(on):
                self.view.setFocus()
            self.panel_scroll.takeWidget().deleteLater()  # If we got here by clicking a list in this panel, that list is still in use
        self.panel_scroll.setWidget(w)
        return lay

    def _stop_picking(self, box):
        """If picking a color for a field in box, stop."""
        w = getattr(self.view.picking, "__self__", None)
        if isinstance(w, QWidget) and box.isAncestorOf(w):
            self.view._picked_color()

    def _panel(self):
        """Show only the settings for the picked tool or selection."""
        if not self.doc:
            return
        ms, mode = self.view.selected(), self.view.mode
        kind = "none"
        self._place_panel(self._busy())
        if ms and mode != "crop":  # While cropping, show the crop settings even if an item is selected
            types = {type(m) for m in ms}
            kind = {Picture: "pic", Patch: "patch", Text: "txt", Mask: "msk", Ink: "ink", Note: "nte"}[types.pop()] if len(types) == 1 else "many"
        elif self.view.pic:
            kind = "print"
        elif mode != "select":
            kind = mode
        elif self.view.memo:
            kind = "memo"
        elif self.panel_kind == "fill":
            return
        if kind == "memo":
            of = self.view.memo
        elif kind == "none":  # Shows page count and size
            of = self.doc.data
        elif kind == "note":  # Lists the notes in the document that are not covered
            of = self.doc.data, copy.deepcopy(self.doc.items)
        elif kind == "print":
            of = self.view.pic
        else:
            of = () if kind == mode else tuple(id(m) for m in ms)
        if kind == "ink" and not self.shape_bar:
            from .shaping import ShapeBar
            self.shape_bar = ShapeBar(self)
            self.shape_bar.wait.start()
        key = kind, of
        if key == self.panel_kind:
            return
        self.panel_kind = key
        self._light(mode)
        getattr(self, "_p_" + kind)(ms)
        self._readable()
        self._share_keys(self.panel_scroll.widget())

    # ----- keys for the document -----
    def _share_keys(self, body):
        """Keep fields in the task panel from stealing the wheel that scrolls the panel and keys meant for the document. Fields where values for fields are typed are
        left alone."""
        form = body.findChild(Fields)
        for w in body.findChildren(QWidget):
            if form and form.isAncestorOf(w):
                continue
            if isinstance(w, (QComboBox, QAbstractSpinBox)):
                _Calm(w)
            if isinstance(w, QAbstractButton) and not isinstance(w, QCheckBox):
                w.clicked.connect(self._to_page)
            if isinstance(w, (QAbstractButton, QComboBox, QAbstractSpinBox, QListWidget, QPlainTextEdit)):
                w.installEventFilter(self)

    @staticmethod
    def _box(w):
        """The field, if text can be typed into w."""
        return w if isinstance(w, (QLineEdit, QPlainTextEdit)) else w.findChild(QLineEdit) if isinstance(w, (QComboBox, QAbstractSpinBox)) else None

    def _to_page(self, *_):
        """Let the keyboard keep navigating the document after a button press. If the action put the cursor in a text field, leave it."""
        if self.doc and not self._box(self.focusWidget()):
            self.view.setFocus()

    def eventFilter(self, w, e):
        """Even when the page list or task panel has focus, keys they do not use go to the document."""
        v = self.view
        if e.type() == QEvent.KeyPress and e.key() == Qt.Key_Space and not e.modifiers() and (w is self.thumbs or v.viewport().underMouse()) and not self._box(w):
            v.setFocus()
            v.keyPressEvent(e)
            return True
        if e.type() == QEvent.ShortcutOverride and (box := self._box(w)):  # With no text to undo, it falls through to the document's undo
            text = box.document() if isinstance(box, QPlainTextEdit) else box
            if e.matches(QKeySequence.Undo) and not text.isUndoAvailable() or e.matches(QKeySequence.Redo) and not text.isRedoAvailable():
                e.ignore()
                return True
        return False

    def _readable(self):
        """Allow panel notice text to be selected with the mouse and copied."""
        for w in self.panel_scroll.widget().findChildren(QLabel):
            if w.wordWrap() and not isinstance(w.parent(), Fields):
                w.setTextInteractionFlags(Qt.TextSelectableByMouse)
                w.setCursor(Qt.IBeamCursor)

    def _show_part(self, k):
        on = self.acts["show_" + k].isChecked()
        self._keep_laid(**{k: on})
        if k == "side":
            self._show_list(on)
            return self._arrows()
        self._place_panel(False)

    def _show_list(self, on):
        self.side.setVisible(on)
        if not on:  # Collapsed, the selection is not visible, so keep only the current page. Leave the number being typed
            self._select([self.view.current()])

    def _fold(self, k):
        """Collapse or expand the side panel. A panel shown briefly for a tool can also be collapsed."""
        self.acts["show_" + k].setChecked((self.side if k == "side" else self.panel).isHidden())
        self._show_part(k)

    def _busy(self):
        """Whether it must be shown even if the task panel is collapsed."""
        return bool(self.view.selected() or self.view.memo or self.view.pic) or self.view.mode not in ("select", "hand", "snip") or self.panel_kind == "fill"

    def _place_panel(self, busy):
        """Show the task panel while a tool is in use, even if it was hidden."""
        on = busy or self.acts["show_panel"].isChecked()
        if on == self.panel.isHidden() and QApplication.mouseButtons():  # If the document width changes, what is being held slides sideways. It may be a double click, so change a bit later
            return self.place_timer.start()
        self.place_timer.stop()
        if not on and self.panel.isAncestorOf(self.focusWidget() or self):  # If the cursor in a panel field moves on to another button, shortcuts stop working
            self.view.setFocus()
        self.panel.setVisible(on)
        self._arrows()

    def _arrows(self):
        """Match the collapse button's arrow to the current state."""
        for k, w, name, ways in (("side", self.side, "페이지 목록", ("left", "right")), ("panel", self.panel, "작업 패널", ("right", "left"))):
            theme.put_icon(self.folds[k], ways[w.isHidden()])
            tip = f"{name} {'표시' if w.isHidden() else '숨기기'} ({'F4' if k == 'side' else 'F6'})"
            self.folds[k].setToolTip(tip)
            self.folds[k].setAccessibleName(tip)

    def _live(self):
        ms = self.view.selected()
        if len(ms) == 1 and isinstance(ms[0], Picture) and getattr(self, "w_mm", None):
            try:
                self.w_mm.blockSignals(True)
                self.w_mm.setValue(ms[0].w / MM)
                self.w_mm.blockSignals(False)
            except RuntimeError:  # The settings field has already changed
                self.w_mm = None

    def _p_none(self, _):
        lay = self._new_panel("이 문서")
        with FZ, engine.opened(self.doc.data) as d:
            r = d[0].rect
            n = len(d)
        lay.addWidget(label(f"{n}페이지, {sides(r.width / MM, r.height / MM)}, {size_text(len(self.doc.data))}", "sub"))
        lay.addWidget(label("이미지를 마우스 오른쪽 버튼으로 클릭하면 따로 저장할 수 있습니다.", wrap=True))
        lay.addSpacing(6)
        lay.addWidget(label("자주 쓰는 작업", "group"))
        acts = QVBoxLayout()
        acts.setContentsMargins(0, 0, 0, 0)
        acts.setSpacing(0)
        for t, ic, f in ((("텍스트 삽입", "text", lambda: self.tool("text")), ("이미지 삽입", "image", lambda: self.tool("image")), ("도형 그리기", "blank", lambda: self.acts["put_shape"].trigger()), ("펜으로 그리기", "pen", lambda: self.tool("pen")))
                         if self.doc.canvas else ()) or (("입력란 채우기", "fill", self.fill_panel), ("도장 또는 이미지 삽입", "image", lambda: self.tool("image")), ("간인 찍기", "seam", self.seam),
                         ("내용 지우기", "erase", lambda: self.tool("erase")), ("개인정보 검색 및 가리기", "mask", self.find_private), ("PDF 압축", "shrink", self.compress)):
            acts.addWidget(button(t, lambda f=f: self._safe(f), "nav", ic))
        lay.addLayout(acts)
        lay.addStretch(1)

    def _p_many(self, ms):
        lay = self._new_panel(f"{len(ms)}개 선택됨")
        from .canvas import tidy_panel
        tidy_panel(self, lay, ms)
        lay.addWidget(button("삭제", self.delete))
        lay.addStretch(1)

    def pick_image(self):
        r = load_image(self, self.store)
        if r:
            self.use_image(r)

    def use_image(self, r, refresh=True):
        self.view.image = (library.image_bytes(r), r["mm"], 0, bool(r.get("stamp")))
        self.image_rec = r
        if refresh:
            self.panel_kind = None
            self._panel()

    def nth_image(self, n):
        """Attach the n-th recent image to the mouse. Clicking puts it there."""
        rs = library.recent_images(self.store)
        if not self.doc or not self._let_drop():
            return
        if n >= len(rs):
            return self.say(f"최근 이미지가 {len(rs)}개 있습니다. 목록에서 사용할 이미지를 선택하세요." if rs else "최근 이미지가 없습니다. 도장이나 이미지를 먼저 추가하세요.", "이미지 추가", lambda: self.tool("image"))
        self.use_image(rs[n], False)
        self.tool("image")

    def make_stamp(self):
        if lang.now == "en":
            from .seal import SealMaker as StampMaker
        elif not lang.korean():
            from .hanko import Hanko as StampMaker
        else:
            from .stampmaker import StampMaker
        people = [p.get("성명", "") for p in self.vault.get("people") or []]
        b = StampMaker(self, self.store, ((people or [""])[0], self.vault.org().get("회사명", "")))
        if b.exec():
            png, name, mm = b.result_()
            library.remember_image(self.store, engine.read_image(png)[0], name, mm, True)
            self.use_image(library.recent_images(self.store)[0], False)
            self.tool("image")
            self.say("도장을 만들었습니다. 도장을 찍을 위치를 클릭하세요.")

    def draw_sign(self):
        from .signpad import SignPad
        b = SignPad(self, self.store)
        if b.exec():
            png, name, mm = b.result_()
            library.remember_image(self.store, png, name, mm, True)
            self.use_image(library.recent_images(self.store)[0], False)
            self.tool("image")
            self.say("서명을 추가했습니다. 서명을 넣을 위치를 클릭하세요.")

    def _make_buttons(self, lay):
        lay.addLayout(row(button("도장 만들기", lambda: self._safe(self.make_stamp)), button("서명 그리기", lambda: self._safe(self.draw_sign)), None))

    def _p_image(self, _):
        lay = self._new_panel("이미지 삽입")
        lay.addLayout(row(button("이미지 불러오기", lambda: self._safe(self.pick_image), "main"), button("붙여넣기", lambda: self._safe(self.paste), tip="캡처 이미지 붙여넣기 (Ctrl+V)"), stretch=0))
        rs = library.recent_images(self.store)
        if not rs:
            lay.addWidget(label("도장·서명·로고 등의 이미지 파일을 선택하세요. 종이에 찍은 도장은 배경을 없애고 넣을 수 있습니다.", "sub", True))
            self._make_buttons(lay)
            return lay.addStretch(1)
        now = getattr(self, "image_rec", rs[0])["file"]
        lay.addWidget(label("최근 이미지", "sub"))
        li = QListWidget()
        li.setIconSize(QSize(34, 34))
        li.setFixedHeight(min(6, len(rs)) * 48 + 6)
        for r in rs:
            pm = QPixmap()
            pm.loadFromData(library.image_bytes(r))
            it = QListWidgetItem(QIcon(pm), raw(r["name"]))
            it.setData(Qt.UserRole, r)
            li.addItem(it)
            if r["file"] == now:
                li.setCurrentItem(it)

        def drop():
            it = li.currentItem()
            if it and ask(self, f"최근 이미지 목록에서 '{raw(it.text())}'을(를) 제거할까요?\n원본 이미지 파일은 삭제되지 않습니다.", "제거"):
                library.forget_image(self.store, it.data(Qt.UserRole)["file"])
                left = library.recent_images(self.store)
                self.view.image = None
                self.image_rec = left[0] if left else None
                if left:
                    self.use_image(left[0])
                else:
                    del self.image_rec
                    self.panel_kind = None
                    self._panel()

        def take(it):
            r = it.data(Qt.UserRole)
            self.use_image(r, False)
            mm.setValue(r["mm"])
            sizes.look(self.view.image[0], r["name"], self.view.image[3])
        li.itemClicked.connect(take)
        lay.addWidget(li)
        lay.addLayout(row(None, button("목록에서 제거", drop)))
        mm, ang = length(2, 400), QDoubleSpinBox(minimum=-180, maximum=180, suffix=" 도", decimals=1)
        mm.setValue(self.view.image[1] if self.view.image else rs[0]["mm"])
        ang.setValue(self.view.image[2] if self.view.image else 0)

        def upd():
            if self.view.image:
                self.view.image = (self.view.image[0], mm.value(), ang.value(), self.view.image[3])
                r = self.image_rec
                r["mm"] = mm.value()
                self.store.change("images", lambda xs: [{**x, "mm": r["mm"]} if x["file"] == r["file"] else x for x in xs], [])
        mm.valueChanged.connect(upd)
        ang.valueChanged.connect(upd)
        f = QFormLayout()
        f.addRow("가로 크기", mm)
        f.addRow("각도", ang)
        lay.addLayout(f)
        from .stampsizes import Sizes
        sizes = Sizes(mm.setValue)
        lay.addWidget(sizes)
        if self.view.image:
            sizes.look(self.view.image[0], self.image_rec["name"], self.view.image[3])
        else:
            sizes.hide()
        lay.addWidget(label("이미지를 넣을 위치를 클릭하세요. 최근 이미지는 Alt+1~9로 선택합니다.", "sub", True))
        self._make_buttons(lay)
        lay.addWidget(button("간인 찍기", lambda: self._safe(self.seam)))
        lay.addStretch(1)

    def _p_pic(self, ms):
        lay = self._new_panel("이미지")
        m = ms[0]
        self.w_mm, ang = length(1, 600), QDoubleSpinBox(minimum=-180, maximum=180, suffix=" 도", decimals=1)
        self.w_mm.setValue(m.w / MM)
        ang.setValue(m.angle)

        def size(v):
            if len(ms) == 1:
                k = v * MM / m.w
                self.view.update_selected(w=m.w * k, h=m.h * k)
        self.w_mm.valueChanged.connect(size)
        ang.valueChanged.connect(lambda v: self.view.update_selected(angle=v))
        f = QFormLayout()
        f.addRow("가로 크기", self.w_mm)
        f.addRow("각도", ang)
        f.addRow("불투명도", self._fade(m.alpha))
        lay.addLayout(f)
        if len(ms) == 1 and not m.part:  # A piece of a seal across pages is not as wide as the stamp
            from .stampsizes import Sizes
            sizes = Sizes(self.w_mm.setValue)
            lay.addWidget(sizes)
            sizes.look(m.png, "", m.stamp)
        lay.addWidget(label("크기를 조절하려면 오른쪽 아래 모서리를 드래그하세요. 위치를 옮기려면 방향키를 누르세요.", "sub", True))
        if len(self.view.pages) > 1 and len(ms) == 1:
            def every():
                png, burnt = self._veil(m, self._over(m)), m.burnt or self._hides(m.page, area(m), self._over(m))  # If part of the image was covered, insert it covered on other pages too
                kin = "" if burnt else m.kin or os.urandom(8).hex()
                new = [dataclasses.replace(m, page=p.n, group="", png=png, kin=kin, burnt=burnt, alpha=m.alpha if png is m.png else 1, uid=os.urandom(16).hex()) for p in self.view.pages if p.n != m.page]
                for x in new:
                    self.view.pull_in([x])
                self.view.add(new, select=False)
                m.kin = kin or m.kin  # Note the previous state before pasting so undo removes it
                self.say("모든 페이지의 같은 위치에 삽입했습니다.", "실행 취소", self.undo)
            lay.addWidget(button("모든 페이지의 같은 위치에 삽입", every))
        from .restamp import buttons
        buttons(self, lay, ms)
        if len(ms) == 1 and engine.solid(m.png):
            lay.addWidget(button("배경 없애기", lambda: self._safe(lambda: self._clear_back(m)), tip="도장이나 서명만 남기고 종이 배경을 없앱니다"))
        lay.addWidget(button("삭제", self.delete))
        lay.addStretch(1)

    def _p_print(self, _):
        """A picture that was already in the document."""
        _here.pagepic.panel(self, self._new_panel(f"이미지 {len(self.view.pic.all())}개 선택됨" if self.view.pic.mates else "문서의 이미지"))

    def _p_patch(self, ms):
        """Text edited on a scanned page. The look is matched to nearby text automatically; expand and adjust only when it looks off."""
        lay = self._new_panel("수정한 텍스트")
        if any(self._hides(m.page, area(m), self.doc.items) for m in ms):
            lay.addWidget(label("가리거나 지운 부분과 겹쳐 편집할 수 없습니다.", "sub", True))
        elif len(ms) == 1:
            m = ms[0]
            lay.addWidget(button("텍스트 편집", lambda: self.view.rewrite(m), tip="텍스트를 두 번 클릭해도 편집할 수 있습니다"))
            auto = label("", "sub", True)
            lay.addWidget(auto)
            more, box = QCheckBox("직접 조절"), QWidget()
            f, bars, wait = QFormLayout(box), {}, QTimer(box, singleShot=True, interval=500, timeout=self.view.finish_move)  # Consecutive adjustments are undone at once
            f.setContentsMargins(0, 0, 0, 0)

            def tell():
                auto.setText("텍스트 모양을 직접 조절했습니다." if m.tune else "주변 텍스트에 맞춰 글꼴과 모양을 자동으로 조정했습니다.")

            def put(**k):
                self.view.tune(m, **k)
                tell()
                wait.start()

            def back():
                for b in bars.values():
                    b.blockSignals(True)
                    b.setValue(0)
                    b.blockSignals(False)
                for w, v in (font, own["font"]), (size, own["size"]):
                    w.blockSignals(True)
                    w.setCurrentText(v) if w is font else w.setValue(v)
                    w.blockSignals(False)
                put(**dict.fromkeys([*bars, "font", "size"], 0))
            own = {"font": (fonts.family(m.look["face"], m.look["idx"]) or ("맑은 고딕",))[0], "size": round(m.look["size"], 1)}
            font, size = FontBox(self.store, m.tune.get("font") or own["font"]), QDoubleSpinBox(minimum=1, maximum=400, decimals=1, singleStep=.5, value=m.tune.get("size") or own["size"], suffix=" pt")
            font.chosen.connect(lambda v: put(font=v if v != own["font"] else 0))
            size.valueChanged.connect(lambda v: put(size=round(v, 1) if round(v, 1) != own["size"] else 0))
            f.addRow("글꼴", font)
            f.addRow("크기", size)
            for t, k in (("굵기", "bold"), ("진하기", "dark"), ("번짐", "blur"), ("자간", "gap"), ("장평", "wide")):
                b = bars[k] = _Bar(Qt.Horizontal, minimum=-10, maximum=10, value=m.tune.get(k, 0))
                b.setAccessibleName(t)
                b.valueChanged.connect(lambda v, k=k: put(**{k: v}))
                f.addRow(t, b)
            f.addRow(button("자동으로 맞추기", back))
            more.setChecked(bool(m.tune))
            box.setVisible(bool(m.tune))
            more.toggled.connect(box.setVisible)
            lay.addWidget(more)
            lay.addWidget(box)
            self.tuning = more, bars
            tell()
        lay.addWidget(button("삭제", self.delete))
        lay.addStretch(1)

    def _clear_back(self, m):
        """Make the image background transparent. Margins are trimmed, but the stamp keeps its position and size."""
        try:
            png, (x, y, w, h) = _cleared(m.png)
        except EditError:
            png = m.png
        if engine.solid(png):
            raise EditError("배경을 구분하지 못했습니다. 밝은 종이에 찍은 도장이나 서명 이미지를 사용하세요.")
        c = QTransform().rotate(m.angle).map(QPointF((x + w / 2 - .5) * m.w, (y + h / 2 - .5) * m.h)) + QPointF(m.x + m.w / 2, m.y + m.h / 2)
        now = c.x() - w * m.w / 2, c.y() - h * m.h / 2, w * m.w, h * m.h
        self.view.update_selected(png=png, stamp=True, x=now[0], y=now[1], w=now[2], h=now[3], was=(m.x, m.y, m.w, m.h, *now, m.page, m.angle) if m.part else ())
        self.panel_kind = None
        self._panel()
        self.say("배경을 없앴습니다.", "실행 취소", self.undo)

    def _fade(self, now):
        """Box for the opacity of the selection."""
        w = QSpinBox(minimum=10, maximum=100, singleStep=10, value=round(now * 100), suffix="%")
        w.setAccessibleName("불투명도")
        w.valueChanged.connect(lambda v: self.view.update_selected(alpha=v / 100))
        return w

    def copy_style(self):
        """Apply the look of one text to others. If inserted text is selected, copy its look; otherwise the first click picks the text to copy from."""
        ms = [m for m in self.view.selected() if isinstance(m, Text)]
        self.tool("brush")
        if self.view.mode == "brush" and ms:
            self.view.pick_brush({k: getattr(ms[0], k) for k in self.view.look})

    def _p_brush(self, _):
        lay, st = self._new_panel("서식 복사"), self.view.brush
        lay.addWidget(label("서식을 적용할 텍스트를 클릭하세요. 마치려면 Esc를 누르세요." if st else "서식을 복사할 텍스트를 클릭하세요.", wrap=True))
        if st:
            f = QFormLayout()
            for name, v in (("글꼴", raw(st["font"])), ("크기", f"{st['size']:g} pt"), ("굵기", "굵게" if st["bold"] else "보통"), ("색", raw(st["color"]))):
                f.addRow(name, label(v))
            lay.addLayout(f)
            lay.addWidget(button("다른 서식 복사", lambda: self.view.pick_brush(None)))
        lay.addStretch(1)

    def _brushed(self):
        self.panel_kind = None
        self._panel()

    def _text_form(self, lay, get, put):
        font, size, bold = FontBox(self.store, get("font")), QDoubleSpinBox(minimum=4, maximum=200, decimals=1, singleStep=.5), QCheckBox("굵게")
        size.setValue(get("size"))
        bold.setChecked(get("bold"))
        def thick(name):
            on = fonts.has_bold(name)
            bold.setEnabled(on)
            bold.setToolTip("" if on else "이 글꼴은 굵게 표시할 수 없습니다.")
        thick(font.currentText())
        font.chosen.connect(lambda v: (thick(v), put(font=v)))
        size.valueChanged.connect(lambda v: put(size=v))
        bold.toggled.connect(lambda v: put(bold=v))
        f = QFormLayout()
        f.addRow("글꼴", font)
        f.addRow("크기", row(size, bold, stretch=0))
        lay.addLayout(f)
        lay.addWidget(Color(["#000000", "#1f3fae", "#d92d20", "#5b6675"], get("color"), lambda c: put(color=c)))

    def _p_text(self, _):
        lay = self._new_panel("텍스트 삽입")
        near = QCheckBox("주변 텍스트에 맞추기", checked=self.view.match_near)
        near.setToolTip("클릭한 위치와 가장 가까운 텍스트의 글꼴, 크기, 색을 적용합니다")

        def put(**k):
            self.view.look.update(k)
            near.setChecked(False)  # A look chosen by hand is what the user wants from now on
        self._text_form(lay, self.view.look.get, put)
        near.toggled.connect(lambda v: setattr(self.view, "match_near", v))
        lay.addWidget(near)
        lay.addWidget(label("텍스트를 넣을 위치를 클릭하세요. 날짜나 성명 입력란에는 내용이 추천됩니다.", "sub", True))
        from datetime import date

        def drop(s):
            n, c = self.view.current(), self.view.middle()
            st = self.view.look
            library.remember_phrase(self.store, s)
            m = Text(n, c.x() - 30, c.y(), s, st["font"], st["size"], st["color"], st["bold"])
            self.view.add([m])
            self.tool("select", True)
            self.say("화면 가운데에 삽입했습니다. 드래그하여 위치를 옮기세요.")
        st = self.vault.get("date_style") or suggest.DATE_STYLES[0 if lang.korean() else 2]
        mine, often, usual = library.phrases(self.store), QVBoxLayout(), QVBoxLayout()
        often.setSpacing(0)
        usual.setSpacing(0)
        if mine:
            lay.addWidget(label("자주 쓰는 문구", "sub"))
        for s in mine:
            b = button(raw(s), lambda s=s: drop(s), "plain", tip="삭제하려면 마우스 오른쪽 버튼으로 클릭하세요")
            b.setContextMenuPolicy(Qt.CustomContextMenu)

            def menu(at, b=b, s=s):
                m = QMenu(b)
                m.addAction("목록에서 삭제", lambda: (library.forget_phrase(self.store, s), b.hide()))
                m.exec(b.mapToGlobal(at))
                m.deleteLater()
            b.customContextMenuRequested.connect(menu)
            often.addWidget(b)
        lay.addLayout(often)
        lay.addWidget(label("기본 문구", "sub"))
        lay.addLayout(usual)
        for s in [suggest.date_text(date.today(), st)] + [x for x in (self.vault.org().get("회사명"), self.vault.org().get("대표자")) if x and x not in mine] + [tr(x) for x in library.PHRASES]:
            usual.addWidget(button(raw(s), lambda s=s: drop(s), "plain"))

        lay.addWidget(label("표시", "sub"))
        lay.addLayout(row(*[button(t, lambda k=k: self.put_sign(k), "plain", tip=f"문서에서 클릭한 곳마다 {t} 표시를 넣습니다 ({key})") for k, t, key in SIGNS], None))
        lay.addStretch(1)

    def put_sign(self, kind):
        """Pick the tool that places check, O and X marks. Picking the active one again returns to 'Select'."""
        same = self.view.mode == "sign" and self.view.sign["kind"] == kind
        self.view.sign["kind"] = kind
        self.tool("select" if same else "sign")

    def _p_sign(self, _):
        st, t = self.view.sign, next(t for k, t, _ in SIGNS if k == self.view.sign["kind"])
        lay = self._new_panel(f"{t} 표시")
        lay.addWidget(label("문서에서 원하는 곳을 클릭할 때마다 표시가 하나씩 들어갑니다. 마치려면 Esc를 누르세요.", "sub", True))
        lay.addLayout(row(*[button(x, lambda k=k: self.put_sign(k) if k != st["kind"] else None, "main" if k == st["kind"] else "plain") for k, x, _ in SIGNS], None))
        size = QDoubleSpinBox(minimum=4, maximum=100, decimals=0, singleStep=1, value=st["size"], suffix=" pt")
        size.valueChanged.connect(lambda v: st.update(size=v))
        f = QFormLayout()
        f.addRow("크기", size)
        lay.addLayout(f)
        lay.addWidget(Color(["#000000", "#1f3fae", "#d92d20", "#5b6675"], st["color"], lambda c: st.update(color=c)))
        lay.addStretch(1)

    def _p_txt(self, ms):
        lay = self._new_panel("텍스트")
        self._text_form(lay, lambda k: getattr(ms[0], k), lambda **k: self.view.update_selected(**k))
        if not any(m.group for m in ms):  # The value of a field stays as the field shows it
            f, line = QFormLayout(), QComboBox()
            for t, k in (("왼쪽", ""), ("가운데", "center"), ("오른쪽", "right")):
                line.addItem(t, k)
            line.setCurrentIndex(line.findData(ms[0].align))
            line.setAccessibleName("맞춤")
            line.setToolTip("여러 줄 텍스트를 맞추는 위치입니다")
            line.currentIndexChanged.connect(lambda *_: self.view.update_selected(align=line.currentData()))
            ang = QDoubleSpinBox(minimum=-180, maximum=180, suffix=" 도", decimals=1, value=ms[0].angle)
            ang.setAccessibleName("각도")
            ang.valueChanged.connect(lambda v: self.view.update_selected(angle=v))
            f.addRow("맞춤", line)
            f.addRow("각도", ang)
            f.addRow("불투명도", self._fade(ms[0].alpha))
            lay.addLayout(f)
        lay.addWidget(button("서식 복사", self.copy_style, tip="선택한 텍스트의 서식을 다른 텍스트에 적용합니다"))
        if len(ms) == 1:
            lay.addWidget(button("텍스트 편집", lambda: self.view.rewrite(ms[0]), tip="텍스트를 두 번 클릭해도 편집할 수 있습니다"))
        lay.addWidget(button("삭제", self.delete))
        lay.addStretch(1)

    def _pen(self, title, st, colors, hint):
        lay = self._new_panel(title)
        w = QDoubleSpinBox(minimum=.3, maximum=60, decimals=1, singleStep=.5, value=st["width"], suffix=" pt")
        w.valueChanged.connect(lambda v: st.update(width=v))
        lay.addWidget(Color(colors, st["color"], lambda c: st.update(color=c)))
        f = QFormLayout()
        if "kind" in st:
            shape = QComboBox()
            from . import shaping
            for t, k in shaping.KINDS:
                shape.addItem(t, k)
            shape.setCurrentIndex(shape.findData(st["kind"]))
            shape.currentIndexChanged.connect(lambda *_: st.update(kind=shape.currentData(), shape=shape.currentData() or st["shape"]))
            f.addRow("모양", shape)
        f.addRow("굵기", row(w, None))
        lay.addLayout(f)
        hint = label(hint, "sub", True)
        if "kind" in st:
            shaping.pen_settings(self, lay, shape, hint)
        lay.addWidget(hint)
        lay.addStretch(1)

    def _p_pen(self, _):
        self._pen("펜과 도형", self.view.pen, ["#d92d20", "#1f3fae", "#000000", "#0b7a4b"], "")

    def _p_measure(self, _):
        from .measuring import Ruler
        self.ruler = Ruler(self)

    def _lift_lit(self, n, gone):
        """Take highlighter strokes saved earlier out of page n, so that they can be changed. False if that is not possible."""
        from .. import lit
        d = self.doc
        try:
            data = self._heavy(lambda: lit.lifted(d.data, n, gone))
        except engine.BAD:
            return False
        if data is None:
            return False
        self.change(data, stay=d.items)
        return True

    def _p_marker(self, _):
        self._pen("형광펜", self.view.marker, ["#ffd400", "#7be07b", "#7cc7ff", "#ff9bc2"], "형광펜은 기본적으로 가로로 그어집니다. 비스듬히 그으려면 Shift 키를 누른 채 드래그하세요.\n\n잘못 그은 부분은 반대 방향으로 드래그해 지울 수 있습니다.")

    def _p_ink(self, ms):
        lay = self._new_panel("형광펜" if all(m.marker for m in ms) else "치수" if all(m.label for m in ms) else "도형" if all(m.kind for m in ms) else "펜")
        w = QDoubleSpinBox(minimum=.3, maximum=60, decimals=1, singleStep=.5, value=ms[0].width, suffix=" pt")
        w.valueChanged.connect(lambda v: self.view.update_selected(width=v))
        lay.addWidget(Color(["#d92d20", "#1f3fae", "#000000", "#ffd400"], ms[0].color, lambda c: self.view.update_selected(color=c)))
        lay.addLayout(row(label("굵기"), w, None))
        from .shaping import ink_settings
        ink_settings(self, lay, ms)
        lay.addWidget(button("삭제", self.delete))
        lay.addStretch(1)

    # ----- underline, strikethrough, note -----
    def strike(self, how):
        """If selected text is on screen, draw right away; otherwise switch to the tool for dragging over text to mark."""
        if self.view.selected_text() and self.view.sees_selection():
            self.view.strike(how)
        else:
            self.press_tool(how)

    def _line_panel(self, title):
        lay = self._new_panel(title)
        lay.addWidget(label(f"{title}을 적용할 텍스트를 드래그하세요. 텍스트를 먼저 선택한 뒤 단축키를 눌러도 됩니다.", wrap=True))
        lay.addWidget(Color(["#d92d20", "#1f3fae", "#000000", "#0b7a4b"], self.view.line, lambda c: setattr(self.view, "line", c)))
        lay.addStretch(1)

    def _p_under(self, _):
        self._line_panel("밑줄")

    def _p_strike(self, _):
        self._line_panel("취소선")

    def put_note(self, n, x, y):
        self.tool("note")
        self.view.put_note(self.view.pages[n], QPointF(x, y))

    def _noted(self, m):
        """Let text be typed right after a note is added."""
        self.tool("select", True)
        self.fresh_note, self.panel_kind = m, None  # Another panel appears once while the tool is being changed
        self._panel()
        self._to_note()

    def _to_note(self):
        """Put the cursor in the note's text field."""
        w = self.panel_scroll.widget().findChild(QPlainTextEdit)
        if w:
            self.activateWindow()
            w.setFocus()
            w.moveCursor(QTextCursor.End)

    def _p_nte(self, ms):
        """The selected note."""
        lay, m = self._new_panel("메모" if len(ms) == 1 else f"메모 {len(ms)}개 선택됨"), ms[0]
        if len(ms) == 1:
            e = QPlainTextEdit(m.text, placeholderText="메모 내용을 입력하세요", tabChangesFocus=True)
            e.setAccessibleName("메모 내용")
            e.setMinimumHeight(170)
            now = lambda: (self.doc.undo[-1] if self.doc.undo else None, self.doc.saved)
            last, self.fresh_note = now() if m is self.fresh_note else None, None  # State at the last typing. The first text typed after adding a note is undone together with the addition

            def typed():
                nonlocal last
                if m.text == e.toPlainText():
                    return
                if not last or any(a is not b for a, b in zip(last, now())):  # Continuous typing is undone at once; if saved, recolored or moved in between, it is undone separately
                    self.doc.push()
                m.text, last = e.toPlainText(), now()
                self._changed()
            e.textChanged.connect(typed)
            who = QLineEdit(m.info.get("title", ""), placeholderText="이름 입력 (선택 사항)", maxLength=40)
            who.setAccessibleName("작성자")

            def named(s):
                nonlocal last
                old, s = m.info.get("title", ""), s.strip()
                if old == s:
                    return
                if not last or any(a is not b for a, b in zip(last, now())):
                    self.doc.push()
                m.info, last = {**{k: v for k, v in m.info.items() if k != "title"}, **({"title": s} if s else {})}, now()
                if m.info.get("own"):  # Used for the next note too. Editing the name of a note that was in the file is not remembered as my name
                    self.view.author = s
                    self.store.set("note_author", s)
                self._changed()
            who.textChanged.connect(named)
            lay.addLayout(row(label("작성자"), who, stretch=1))
            if when := engine.when_said(m.info):
                lay.addWidget(label(when, "sub"))
            lay.addWidget(e)

        def color(c):
            self.view.note_color = c
            self.view.update_selected(color=c)
        lay.addWidget(Color(NOTES, m.color, color))
        lay.addWidget(label("다른 PDF 프로그램에서도 메모를 볼 수 있습니다. 메모는 인쇄되지 않습니다.", "sub", True))
        lay.addWidget(button("삭제", self.delete))
        lay.addStretch(1)

    def _read_memo(self, n, memo):
        self.panel_kind = None
        self._panel()

    def _p_memo(self, _):
        """A note that was in the file."""
        n, (_, _, x, mine, said) = self.view.memo
        lay = self._new_panel("메모")
        lay.addWidget(label(f"{n + 1}페이지", "sub"))
        for info, s in said:
            for line, name in ((engine.signature(info), "sub"), (s or "내용이 없는 메모입니다.", "")):
                if line:
                    t = label("", name, True)
                    t.setTextFormat(Qt.PlainText)
                    t.setText(line)
                    lay.addWidget(t)
        if mine:
            lay.addLayout(row(button("편집", lambda: self._safe(lambda: self.edit_memo(n, x))), button("삭제", lambda: self._safe(lambda: self.edit_memo(n, x, True))), gap=8))
        else:
            lay.addWidget(label("형광펜 표시 등에 달린 메모나 답글이 있는 메모는 이 프로그램에서 편집할 수 없습니다.", "sub", True))
        lay.addStretch(1)

    def edit_memo(self, n, x, drop=False):
        """Lift a note that was in the file so it can be edited again. With drop, delete it."""
        d = self.doc
        data, note = self._heavy(lambda: engine.take_memo(d.data, n, x))
        self.view.show_rect(n, box_of(note))
        self.change(data, stay=([] if drop else [note]) + d.items)  # It was in the file, so place it below covers and added items
        if drop:
            self._panel()
            return self.say("메모를 삭제했습니다.", "실행 취소", self.undo)
        self.fresh_note = note  # Lifting it and the first edit are undone at once
        self.view.show_items([note])
        self._to_note()

    def _all_memos(self):
        """The document's notes [(page, height, author and text, added Note or None, note that was in the file)] in the order placed. Covered notes are left out, as
        saving deletes them."""
        named = lambda info, s: f"{who}: {s}" if (who := engine.said_by(info)) else s
        out = [(m.page, m.y, named(m.info, m.text), m, None) for m in self.doc.items if isinstance(m, Note) and not self._hides(m.page, area(m), self._over(m))]
        with FZ, engine.opened(self.doc.data) as d:
            for p in d:
                got = [(QRectF(r.x0, r.y0, r.width, r.height), *more) for r, *more in engine.memos(p, True)]
                out += [(p.number, memo[0].y(), " / ".join(named(info, s) for info, s in memo[4]), None, memo) for memo in got if not self.view.under_cover(p.number, memo[0])]
        return sorted(out, key=lambda t: t[:2])

    def _p_note(self, _):
        lay, v = self._new_panel("메모"), self.view
        lay.addWidget(label("메모를 추가할 위치를 클릭하세요.", wrap=True))
        lay.addWidget(Color(NOTES, v.note_color, lambda c: setattr(v, "note_color", c)))
        every = self._all_memos()
        if every:
            lay.addSpacing(6)
            lay.addWidget(label(f"전체 메모 {len(every)}개", "group"))
            li = QListWidget()
            li.setWordWrap(True)
            li.setTextElideMode(Qt.ElideRight)
            for n, _, s, *_ in every:
                s = " ".join(s.split())
                li.addItem(f"{n + 1}페이지  {raw(s if len(s) < 60 else s[:59] + '…')}" if s else f"{n + 1}페이지  (내용 없음)")

            def go(i):
                n, _, _, m, memo = every[i]
                self.tool("select")
                r = memo[0] if memo else area(m)
                v.leap(lambda: v.show_rect(n, (r.x(), r.y(), r.right(), r.bottom())))
                if m:
                    return v.show_items([m])
                v._read(v.pages[n], memo)
            li.itemClicked.connect(lambda it: self._safe(lambda i=li.row(it): go(i)))
            li.itemActivated.connect(lambda it: self._safe(lambda i=li.row(it): go(i)))
            lay.addWidget(li, 1)
        else:
            lay.addStretch(1)

    def _p_erase(self, _):
        lay = self._new_panel("지우기")
        lay.addWidget(label("삭제할 영역을 드래그하세요. 삭제한 곳은 주변 배경색으로 채워집니다.", wrap=True))
        lay.addWidget(label("저장하면 새 파일에서 완전히 삭제됩니다.", "sub", True))
        lay.addWidget(label("색상을 직접 선택해 덮으려면 '가리기'를 사용하세요.", "sub", True))
        lay.addWidget(button("가리기 도구로 전환", lambda: self.tool("mask")))
        lay.addStretch(1)

    def _covered(self):
        """Match the button that recolors the just covered area to the current document."""
        if self.tint is None:
            return
        last = self.view.covered_last()
        now = last and (last.uid, last.color, last.page)
        if now == self.tinted:
            return
        self.tinted = now
        self._stop_picking(self.tint.parentWidget())
        while it := self.tint.takeAt(0):
            it.widget().hide()
            it.widget().deleteLater()
        if last:
            def paint(c):
                m = self.view.covered_last()  # Undo recreates what is in the document
                self.tinted = m and (m.uid, c, m.page)
                m and self.view.paint_cover(self.view.covered_together(), color=c)
            self.tint.addWidget(label("방금 가린 영역의 색 바꾸기", "sub"))
            self.tint.addWidget(Color(self.view.near(last), last.color, paint))
            self._share_keys(self.tint.parentWidget())

    def _p_mask(self, _):
        lay = self._new_panel("가리기")
        lay.addWidget(label("가릴 영역을 드래그하세요. 저장하면 가린 내용이 새 파일에서 완전히 삭제됩니다.", wrap=True))
        lay.addWidget(label("가릴 색", "sub"))
        lay.addWidget(Color(["#000000", "#ffffff"], self.view.mask_color, lambda c: setattr(self.view, "mask_color", c), "주변 배경색"))

        def told(s):
            self.view.cover_label = s
            self.view.paint_cover(self.view.covered_together(), label=s)
        lay.addWidget(_here.cover.label_pick(self.view.cover_label, told))
        box = QWidget()
        self.tint, self.tinted = QVBoxLayout(box), None
        self.tint.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(box)
        self._covered()
        lay.addWidget(button("개인정보 검색", lambda: self._safe(self.find_private)))
        if self.found:
            from . import found
            li = found.fill(self, lay)

            def put():
                got = [self.found[i] for i in range(li.count()) if li.item(i).checkState() == Qt.Checked]
                data = self.doc.baked()
                now = self._heavy(lambda: textedit.find_items(data, _kinds()), "개인정보를 검색하는 중입니다.")
                if not all(any(found.same(g, n) for n in now) for g in got):  # If text was moved or erased after the list was made, the wrong place would be covered
                    self.found, self.found_in, self.panel_kind = now, self.doc.data, None
                    self._panel()
                    return self.say("문서가 변경되어 다시 검색했습니다. 가릴 항목을 선택하세요.")
                ms = [copy.deepcopy(m) for g in got for m in g[2]]
                self.found = []
                self.view.mark(0, [])
                if ms:
                    self.view.mask_over(ms)
                self.panel_kind = None
                self._panel()
                self.say(f"항목 {len(got)}개를 가렸습니다. 저장하면 새 파일에서 제거됩니다." if ms else "선택한 항목이 없습니다.", "실행 취소" if ms else "", self.undo)
            lay.addWidget(button("선택 항목 가리기", lambda: self._safe(put), "main"))
        else:
            lay.addWidget(label("주민등록번호·전화번호·계좌번호 등을 찾습니다. 이름은 직접 확인하세요.", "sub", True))
            lay.addStretch(1)

    def _block(self):
        """List for picking the mosaic block size."""
        w, sizes = QComboBox(), (("작게", 6), ("보통", 10), ("크게", 18))
        for t, v in sizes:
            w.addItem(t, v)
        ms = [m for m in self.view.selected() if getattr(m, "block", 0)]
        w.setCurrentIndex(max(0, w.findData(ms[0].block if ms else self.view.block)))
        w.currentIndexChanged.connect(lambda *_: self.view.set_block(w.currentData()))
        return row(label("모자이크 크기"), w, None)

    def _p_mosaic(self, _):
        lay = self._new_panel("모자이크")
        lay.addWidget(label("모자이크할 영역을 마우스로 드래그하세요. 얼굴이나 배경을 흐리게 할 때 사용합니다.", wrap=True))
        lay.addLayout(self._block())
        lay.addWidget(label("저장하면 원래 내용은 새 파일에서 삭제되고 모자이크만 남습니다.", "sub", True))
        lay.addWidget(label("주민등록번호나 계좌번호처럼 중요한 내용은 '가리기'를 사용하세요.", "sub", True))
        lay.addWidget(button("가리기 도구로 전환", lambda: self.tool("mask")))
        lay.addStretch(1)

    def _p_msk(self, ms):
        if all(m.block for m in ms):
            lay = self._new_panel("모자이크한 영역")
            lay.addLayout(self._block())
            lay.addWidget(button("모자이크 취소", self.delete))
            return lay.addStretch(1)
        gone = all(m.erase for m in ms)
        lay = self._new_panel("지운 영역" if gone else "가린 영역")
        near = self.view.near(ms[0])
        lay.addWidget(label("색 바꾸기", "sub"))
        lay.addWidget(Color(near + [c for c in ("#000000", "#ffffff") if c not in near][:max(0, 5 - len(near))], ms[0].color, lambda c: self.view.update_selected(color=c, png=b"", block=0)))
        if not any(m.erase or m.block for m in ms):
            lay.addWidget(_here.cover.label_pick(ms[0].label, lambda s: self.view.update_selected(label=s)))
        lay.addWidget(button("지우기 취소" if gone else "가리기 취소", self.delete))
        lay.addStretch(1)

    def _p_blank(self, _):
        lay = self._new_panel("입력란 추가")
        lay.addWidget(label("텍스트를 입력할 영역을 드래그한 뒤 이름을 지정하세요.", wrap=True))
        lay.addWidget(button("입력란 추가 종료", lambda: self.tool("select")))
        lay.addStretch(1)

    # ----- help -----
    def shortcut(self, where="Desktop"):
        """A PDF dragged onto the shortcut also opens. Added to the Send to menu, files picked in Explorer can be opened or merged by right-clicking."""
        if not getattr(sys, "frozen", False):
            return self.say("바탕 화면에 바로 가기를 만들려면 요랑이 PDF의 실행 파일(.exe)을 여세요.")
        from win32com.client import Dispatch
        sh = Dispatch("WScript.Shell")
        had = os.path.join(sh.SpecialFolders("AllUsersDesktop"), tr("요랑이 PDF") + ".lnk")  # Shortcut made by the installer
        if where == "Desktop" and os.path.exists(had) and os.path.normcase(sh.CreateShortcut(had).TargetPath) == os.path.normcase(sys.executable):
            return self.say("바탕 화면에 바로 가기가 이미 있습니다.")
        s = sh.CreateShortcut(os.path.join(sh.SpecialFolders(where), tr("요랑이 PDF") + ".lnk"))
        s.TargetPath, s.WorkingDirectory = sys.executable, os.path.dirname(sys.executable)
        s.Save()
        self.say("바탕 화면에 바로 가기를 만들었습니다." if where == "Desktop" else
                 "Windows '보내기' 메뉴에 추가했습니다.")

    def open_with(self):
        """Add to or remove from the 'Open with' list shown when right-clicking a PDF."""
        if not getattr(sys, "frozen", False):
            self.acts["openwith"].setChecked(False)
            return self.say("'연결 프로그램'을 설정하려면 요랑이 PDF의 실행 파일(.exe)을 여세요.")
        on = self.acts["openwith"].isChecked()
        self.store.set("openwith", on)
        openwith.add(sys.executable) if on else openwith.remove()
        self.say("'연결 프로그램' 목록에 추가했습니다." if on else "'연결 프로그램' 목록에서 요랑이 PDF를 제거했습니다.")

    def set_default(self):
        if not getattr(sys, "frozen", False):
            return self.say("기본 PDF 프로그램을 설정하려면 요랑이 PDF의 실행 파일(.exe)을 여세요.")
        openwith.add(sys.executable)
        self.acts["openwith"].setChecked(True)
        self.store.set("openwith", True)
        openwith.choose_default()
        self.say("'.pdf'에 연결된 앱을 '요랑이 PDF'로 바꾸세요.")

    def tutorial(self):
        """Open a separate window for learning features with a sample document. Double-clicking opens only one."""
        if time.time() - self.toured > 4:
            self.toured = time.time()
            open_tour()
            self.say("새 창에서 튜토리얼을 여는 중입니다.")

    def help(self):
        """Shortcuts window. Keys in the menus are read from the menus; only keys not in any menu are written here."""
        def menu(*ks):
            for a in (self.acts[k] for k in ks):
                t, _, key = a.text().partition("\t")
                key = key or a.shortcut().toString()
                yield {"Del": "Delete", "Alt+Left": "Alt+←", "Alt+Right": "Alt+→"}.get(key, key), t
        cols = ((("파일", (*menu("open", *["new"] * lang.korean(), "window", "last", "next_file", "prev_file", "save", "save_as", "print", "close"), ("Ctrl+Tab", "다음 탭으로 이동"))),
                 ("편집", menu("palette", "undo", "redo", "copy", "snip", "paste", "delete", "find", "fill", "folder", "sign_V", "sign_O", "sign_X"))),
                (("도구", [("V", "선택"), *menu("body", "put_text", "put_image", "put_pen", "put_marker", "put_under", "put_strike", "put_note", "put_mask", "put_erase", "put_mosaic", "drop", "laser")]),
                 ("항목과 입력란", (("Alt+1~9", "최근 이미지(도장·서명) 바로 선택"), ("Alt+드래그", "맞춤선 없이 옮기기"), ("두 번 클릭", "단어 선택"), ("세 번 클릭", "줄 선택"), ("오른쪽 클릭", "작업 메뉴 열기"), ("방향키", "선택한 항목 이동 (Shift+방향키: 10pt씩)"), ("Tab", "다음 입력란으로 이동"), ("Esc", "선택 도구로 전환")))),
                (("보기", [*menu("show", "show_first", "show_side", "show_panel", "fit_w", "fit_p", "real", "two", "single", "back", "ahead"),
                         ("Ctrl+마우스 휠", "확대·축소 (Ctrl+=, Ctrl+-)"), ("스페이스바+드래그", "화면 이동"), ("Home, End", "첫·마지막 페이지로 이동")]),
                 ("페이지", [("Ctrl+D", "선택한 페이지 복제"), *menu("desk")]),
                 ("전체 화면", (("→, ←", "다음·이전 페이지로 이동"), ("페이지 번호+Enter", "입력한 번호의 페이지로 이동"), ("L", "레이저 포인터"), ("B", "화면 가리기"), ("Esc", "전체 화면 종료")))))
        d = QDialog(self)
        d.setWindowTitle("단축키 및 도움말")
        page = QWidget()
        body = QHBoxLayout(page)
        body.setContentsMargins(24, 20, 24, 8)
        body.setSpacing(34)
        for groups in cols:
            g, r = QGridLayout(), 0
            g.setHorizontalSpacing(14)
            g.setVerticalSpacing(4)
            for title, keys in groups:
                if r:
                    g.setRowMinimumHeight(r, 8)
                g.addWidget(label(title, "h2"), r + 1, 0, 1, 2)
                for r, (k, t) in enumerate(keys, r + 2):
                    g.addWidget(label(k, "group"), r, 0)
                    g.addWidget(label(t), r, 1)
                r += 1
            g.setRowStretch(r, 1)
            g.setColumnStretch(1, 1)
            body.addLayout(g)
        scroll = QScrollArea(widgetResizable=True)
        scroll.setWidget(page)
        lay = QVBoxLayout(d)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(scroll, 1)
        foot = row(label("원본은 변경되지 않으며, 같은 폴더에 새 파일로 저장됩니다.", "sub", True), button("닫기", d.accept, "main"), gap=24, stretch=0)
        foot.setContentsMargins(24, 10, 24, 18)
        lay.addLayout(foot)
        theme.fit(d, page.sizeHint().width(), page.sizeHint().height() + foot.sizeHint().height())
        d.exec()

    def pick_language(self, code):
        """The language is read once at startup, so the change shows after a restart."""
        self.store.set("lang", code)
        if code == lang.now:
            return
        self.acts["lang_" + lang.now].setChecked(True)
        if ask(self, "언어를 변경하려면 프로그램을 다시 시작해야 합니다.\n지금 다시 시작할까요?", "다시 시작", "나중에") and self.close():
            new_window()

    def pick_unit(self, k):
        self.store.set("unit", k)
        lang.unit = k
        if self.doc:
            self.fill_panel()

    def update_page(self):
        """Opens the download page in the browser. The program itself never connects to the internet."""
        if ask(self, f"현재 버전은 {VERSION}입니다.\n웹 브라우저에서 다운로드 페이지를 열어 새 버전이 있는지 확인할까요?", "페이지 열기"):
            QDesktopServices.openUrl(QUrl(lang.SITE + "/releases/latest"))

    def about(self):
        m = QMessageBox(self)
        m.setWindowTitle("프로그램 정보")
        m.setIconPixmap(theme.pixmap(theme.ICON, 56))
        m.setText(f"요랑이 PDF {VERSION} (정식 버전)" if lang.korean() else f"요랑이 PDF {VERSION}")
        web, at = (f"<a href='{u}'>{u.removeprefix('https://')}</a>" for u in (lang.SITE, lang.SITE + "/issues"))
        said = (f"새 버전과 소스 코드는 GitHub에서 받을 수 있습니다.\n{web}", f"오류 신고나 건의 사항은 GitHub Issues에 남기세요.\n{at}", "문서와 입력 내용은 이 PC에서만 처리하며\n인터넷으로 전송하지 않습니다.",
                "GNU AGPL 3.0 라이선스로 배포하는 무료 프로그램입니다.\nPyMuPDF, PySide6, Pretendard 등 공개 소프트웨어를 사용합니다.",
                "프로그램을 수정해 배포할 때는 수정한 버전임을 표시해야 하며,\n'요랑이 PDF' 이름과 로고는 사용할 수 없습니다.", "Special thanks to 에스더 이레 이룬 따랑 ❤️")
        m.setInformativeText("<br><br>".join(map(tr, said)).replace("\n", "<br>"))
        m.setTextInteractionFlags(Qt.TextBrowserInteraction)  # The addresses can also be selected and copied
        m.setDefaultButton(m.addButton("닫기", QMessageBox.AcceptRole))
        m.exec()


def _kinds():
    """Kinds of personal information to look for. Most formats are Korean, so only the ones used everywhere are left in other languages."""
    return None if lang.korean() else ("카드번호", "이메일")


def _name(i):
    """Value that identifies an item. Undo replaces it with a copy and moving changes its position, so identify it by unique number or content."""
    return getattr(i, "uid", "") or getattr(i, "png", b"") or getattr(i, "text", "") or tuple(getattr(i, "points", ()))


def _net(r):
    """Rectangle written as (left, top, right, bottom)."""
    return QRectF(QPointF(r[0], r[1]), QPointF(r[2], r[3]))


def moved(hands, ids):
    """Move the record of values filled by picking a person to the fields' new positions."""
    return tuple({ids.get(k, k): v for k, v in x.items()} for x in hands)


def gap_w(n):
    w = QWidget()
    w.setFixedWidth(n)
    return w


def _cleared(png):
    """The image with its background made transparent, and the (left, top, width, height) it occupied in the original. The original width and height count as 1."""
    im = Image.open(io.BytesIO(png)).convert("RGBA")
    im.thumbnail((1600, 1600), Image.Resampling.LANCZOS)  # A size read_image does not shrink
    w, h = im.size
    for p in ((0, 0), (w - 1, h - 1)):  # If margins are trimmed the original position is lost, so dot two corners and restore them to the neighboring color when done
        im.putpixel(p, (0, 0, 0, 255))
    new = Image.open(io.BytesIO(engine.read_image(im, True)[0]))
    if new.size != im.size:  # The paper is so dark that even the dots were taken as background
        raise EditError("이미지가 비어 있습니다.")
    for x, y, side in ((0, 0, min(1, w - 1)), (w - 1, h - 1, max(0, w - 2))):
        new.putpixel((x, y), new.getpixel((side, y)))
    box = new.getchannel("A").point(lambda v: 255 if v > 60 else 0).getbbox()
    if not box:
        raise EditError("이미지가 비어 있습니다.")
    buf = io.BytesIO()
    new.crop(box).save(buf, "PNG")
    return buf.getvalue(), (box[0] / w, box[1] / h, (box[2] - box[0]) / w, (box[3] - box[1]) / h)


def box_of(m):
    return m.x, m.y, m.x + m.w, m.y + m.h


def size_text(n):
    return f"{n / 1048576:.1f}MB" if n >= 1048576 else f"{max(1, n // 1024)}KB"


def show_file(path):
    _here.subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])


def _seat():
    """Which number this window is, and its marker. Each window runs separately, so count with lock files. Files of windows that died unexpectedly count as free."""
    for n in range(20):
        f = QLockFile(str(library.DATA / f"window{n}.lock"))
        f.setStaleLockTime(0)
        if f.tryLock(0):
            return n, f
    return 0, None


def new_window(*more):
    """Run one more instance of the program. more is the arguments to pass."""
    _here.subprocess.Popen([sys.executable] + ([] if getattr(sys, "frozen", False) else [str(Path(__file__).parents[2] / "yorang.py")]) + [*more])


def open_tour():
    new_window("--tour")


def _register():
    """On first run or after the folder is moved, point the 'Open with' list at the current location."""
    try:
        openwith.add(sys.executable)
    except OSError as e:  # The program works even if PC settings prevent registration
        library.log_error(e)


def start():
    """Preparation before creating a window. Shared by the program and the tutorial."""
    ctypes.windll.kernel32.CreateMutexW(None, False, "YorangPDF")  # Keep the installer from overwriting or deleting the program while it is running
    app = QApplication(sys.argv)
    app.setApplicationName("요랑이 PDF")
    app.aboutToQuit.connect(end_jobs)
    theme.setup(app)

    def hook(t, e, tb):
        library.log_error(e)
        sys.__excepthook__(t, e, tb)
    sys.excepthook = hook
    QTimer.singleShot(3000, early.done)  # The first window is up by then
    return app


# Load what saving needs first of all. After that, saving works even if program files can no longer be read
SAVING = (*LOOK, "app.convert", "app.lines", "app.letters", "app.shapes", "app.shared", "app.calc", "PIL.ImageFile", "PIL.JpegImagePlugin", "PIL.PngImagePlugin",
          "pythoncom", "encodings.cp949", "encodings.utf_16_be", "encodings.utf_32_be", "app.patch", "xml.etree.ElementTree", "fontTools.ttLib", "fontTools.subset")
OTHERS = "app.forms", "app.samples", "app.sheets", "app.openwith", "subprocess", "fontTools.varLib.instancer"


def _read(name):
    """Load modules. Modules that exist in name only are loaded now too, and if another thread is loading one, wait until it finishes."""
    return importlib.import_module(name)


def read_ahead(w):
    """Load modules skipped at startup after the window appears, so first use does not wait. Returns what is not yet loaded.
    Load on another thread so the screen does not freeze while files are read; only windows and tools that inherit Qt widgets are loaded one by one on the GUI
    thread."""
    names = [*dict.fromkeys((*SAVING, *OTHERS) if w.doc else ("app.forms", "app.samples", *SAVING, *OTHERS))]
    windows = ["Box", "app.ui.measuring", "NewDocument", "Desk", "PrintDialog", "Home"]
    first = windows[:2]  # Also used for saving, so load before OTHERS. The two threads must take turns so the screen does not wait
    left, look = [*names, *windows], bool(w.doc)  # Start field detection only after everything it needs is loaded
    w.view.reading = left
    now = SimpleNamespace(beat=time.monotonic(), hold=False, doc=bool(w.doc), stop=False)  # Time the screen last moved, whether another window is up, whether a document is open, whether to stop loading. A thread holding the window could destroy it on that thread and crash, so pass only this
    if look:
        w.view.idle.stop()

    def one(name):
        try:
            getattr(_here, name) if name in LATE else _read(name)
        except (Exception, SystemExit) as e:  # Loaded again when used
            library.log_error(e)
        left.remove(name)

    def run():
        if not now.doc:
            time.sleep(.06)  # If 'New document' was clicked as soon as the start screen appeared, let that window draw first
        for n in names:
            end = time.monotonic() + 10
            while not now.stop and (n not in SAVING or not now.doc) and (now.hold or time.monotonic() - now.beat > .05 or any(k in left for k in first) and not any(k in left for k in SAVING)) and time.monotonic() < end:  # Rest when the screen is busy so it does not slow down too. With a document open, load what saving needs without resting
                time.sleep(.01)
            if now.stop:
                return
            one(n)

    def halt():
        """Keep the program from exiting mid-load. It stops after finishing just the one being loaded."""
        now.stop = True
        job and job.join(2)

    def step():
        nonlocal look
        now.beat, now.hold, now.doc = time.monotonic(), bool(QApplication.activeModalWidget()), bool(w.doc)
        if look and not any(n in left for n in LOOK):
            look = False
            w.view.idle.start()
        if not job and (n := next((n for n in names if n in left), None)):  # The thread could not be created
            one(n)
        elif not any(n in left for n in (SAVING if any(k in left for k in first) else names)) and not w.view.queue and (not w.doc or w.view.resting(.1)) and not now.hold:  # Let the window opened first finish drawing
            if n := next((n for n in windows if n in left), None):
                one(n)
        if left:
            t.start(15)
    job = threading.Thread(target=run, daemon=True)
    try:
        job.start()
    except RuntimeError:
        job = None
    QApplication.instance().aboutToQuit.connect(halt)
    t = QTimer(w, singleShot=True, timeout=step)
    t.start(0)
    return left


class Bell(QObject):
    """Notify the GUI thread of something from another thread."""
    rang = Signal()


def leave(app):
    """Ends the program once every window is closed. Qt misses it when a dialog and the main window close at the same moment, and the program would stay on with no window."""
    left = [x for x in app.topLevelWidgets() if x.isVisible()]
    if any(isinstance(x, MainWindow) for x in left):
        return
    if left:
        QTimer.singleShot(500, app, lambda: leave(app))
    else:
        app.exit()


def main():
    app = start()
    files = [a for a in sys.argv[1:] if far(a) or os.path.exists(a)]  # Ones on a network are checked when opened

    def when_read(fn):
        """Do it after the preloading thread has finished. Calling the same module would freeze the screen until it is loaded."""
        QTimer.singleShot(200, lambda: when_read(fn)) if any(n in w.view.reading for n in (*SAVING, *OTHERS)) else fn()
    w = MainWindow(bool(files))
    ready = len(files) == 1 and files[0].lower().endswith(".pdf")
    if ready:  # Open the document first, then show the window. Drawing an empty window and then the document takes about 0.3 s longer
        w.lay_out()
        w.start(files)
        w.view.draw_now()
    elif not files:  # So clicking 'New document' right on the start screen does not wait. Takes about 0.03 s
        _here.NewDocument, vars(blanks)
    theme.show(w)
    bell = Bell(w)
    bell.rang.connect(w.take)
    door.ring = bell.rang.emit
    QTimer.singleShot(0, w.take)  # Those that arrived during startup
    app.applicationStateChanged.connect(lambda s: s == Qt.ApplicationActive and door.open())  # If the window started first was closed, this one receives
    if ready:
        read_ahead(w)
    if library.MOVED:
        w.tell("등록 정보와 설정을 임시 폴더에 저장합니다. 폴더를 정리하면 삭제됩니다.")
    if getattr(sys, "frozen", False) and w.store.get("openwith", True):
        QTimer.singleShot(1500, lambda: when_read(_register))
    if not ready:
        QTimer.singleShot(0, lambda: (w.start(files), read_ahead(w)))
    else:
        QTimer.singleShot(1500, w, w._look_recents)  # Used when closing a document back to the start screen and in the recent documents menu
    w.after = lambda: QTimer.singleShot(500, app, lambda: leave(app))
    QTimer.singleShot(1200, lambda: when_read(lambda: fonts.warm(FZ)))  # Show the window and first page first
    return app.exec()
