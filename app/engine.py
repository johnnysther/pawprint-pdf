"""Opening PDFs, applying items placed on screen (images, text, covers, pen) and saving.

The original file is only read. Coordinates are in points (1/72 inch) with 0 at the top left of the page as shown on screen.
"""
from __future__ import annotations

import hashlib
import html
import io
import itertools
import math
import os
import re
import secrets
import threading
import time
import urllib.parse
import zlib
from bisect import bisect
from collections import Counter
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from functools import cmp_to_key, lru_cache
from dataclasses import dataclass, field, replace
from itertools import groupby
from pathlib import Path
from uuid import uuid4

import pymupdf as fitz
from PIL import Image, ImageChops

from . import early, fonts
from .lang import tr

fitz.TOOLS.mupdf_display_errors(False)
fitz.no_recommend_layout()
fitz.TOOLS.set_graphics_min_line_width(.75)  # Lines thinner than 1 pixel get faint, so lines in drawings and tables are hard to see
_put_stream = fitz.JM_update_stream


def _plain_stream(doc, o, buf, compress):
    """Replaces the content of object o. The engine recompresses the content but leaves the previous compression setting (DecodeParms), which would break reading the
    new content if left."""
    fitz.mupdf.pdf_dict_dels(o, "DecodeParms")
    _put_stream(doc, o, buf, compress)


def _pressed(buf):
    """Compressed buffer. The engine compresses for the smallest size, taking several seconds on documents with many pages. Normal compression gives almost the same
    size."""
    m = fitz.mupdf
    return m.fz_new_buffer_from_copied_data(zlib.compress(m.fz_buffer_extract_copy(buf), 6))


fitz.JM_update_stream, fitz.JM_compress_buffer = _plain_stream, _pressed
_slow_output = fitz.JM_new_output_fileptr


class _Memory(fitz.mupdf.FzOutput):
    """Where a PDF is written in memory. The engine writes a few bytes at a time over a hundred thousand times, calling Python each time. Write it all to the
    engine's buffer and move it at once. What gets written is the same.
    Attaching a function that points to itself would keep the used buffer until the next memory cleanup, so this is made a class."""

    def __init__(self, bio):
        self.buf, self.bio = fitz.mupdf.fz_new_buffer(1 << 16), bio
        super().__init__(self.buf)

    def fz_close_output(self):
        super().fz_close_output()
        self.bio.write(fitz.mupdf.fz_buffer_extract_copy(self.buf))


def _quick_output(bio):
    return _Memory(bio) if type(bio) is io.BytesIO and not bio.tell() and not bio.getbuffer().nbytes else _slow_output(bio)


fitz.JM_new_output_fileptr = _quick_output


def _name(k):
    """Object with name k recorded. Old Hangul programs write names in non-UTF-8 characters, which the engine does not accept as text, so it is written as bytes to
    be read."""
    m = fitz.mupdf
    raw = b"/" + b"".join(b"#%02X" % c for c in k.encode("utf-8", "surrogateescape")) + b" "
    return m.pdf_parse_stm_obj(m.PdfDocument(), m.fz_open_buffer(m.fz_new_buffer_from_copied_data(raw)), m.PdfLexbuf(256))


def _any_name(by_text, by_name):
    """Engine function by_text, which takes a name as text, changed to accept non-UTF-8 names too."""
    def call(o, k, *v):
        try:
            k.encode("utf-8")
        except UnicodeEncodeError:
            return by_name(o, _name(k), *v)
        return by_text(o, k, *v)
    return call


for _k in ("get", "put", "del"):
    setattr(fitz.mupdf, f"pdf_dict_{_k}s", _any_name(getattr(fitz.mupdf, f"pdf_dict_{_k}s"), getattr(fitz.mupdf, f"pdf_dict_{_k}")))
_new_name = fitz.mupdf.pdf_new_name
fitz.mupdf.pdf_new_name = lambda k: _new_name(k) if k.isascii() else _name(k)
MM = 72 / 25.4
LINE = 1.35


BAD = (RuntimeError, ValueError, fitz.mupdf.FzErrorBase)  # Errors the engine raises on a broken PDF


class EditError(Exception):
    """Error that can be shown to the user as is."""


@dataclass
class Picture:
    page: int
    x: float
    y: float
    w: float
    h: float
    png: bytes
    angle: float = 0
    group: str = ""  # Items put in one blank share the same name
    stamp: bool = False  # Whether it is a stamp or signature rather than a photo
    kin: str = ""  # Items inserted in several places at once share a group number. Target of 'Replace all'. Not given to copies made while covered
    part: tuple = ()  # For a seal across pages, from where to where across the stamp's width (0~1) and the page edge it is attached to (0 left, 1 right)
    burnt: bool = False  # Whether it was copied with the covered part burned into the image. Replacing could reveal the covered content, so it is not allowed
    was: tuple = ()  # Rectangle before the image was replaced or its background removed, and the (x, y, w, h, page, angle) after. The next replacement fits the former only if the latter matches the current one
    uid: str = field(default_factory=lambda: uuid4().hex, compare=False)  # Unique number that identifies it as the same item even after the image is replaced
    alpha: float = 1  # Opacity


@dataclass
class Patch(Picture):
    """Text edited on a scanned page. png is its look drawn to match the surrounding text; deciding the appearance and drawing are done in patch.py."""
    text: str = ""
    look: dict = field(default_factory=dict)  # Font, size, weight and smearing measured from surrounding text
    tune: dict = field(default_factory=dict)  # Manually adjusted values. Automatic if empty
    ax: float = 0  # From the top left of the image to where the first character starts
    ay: float = 0


@dataclass
class Text:
    page: int
    x: float
    y: float
    text: str
    font: str = "맑은 고딕"
    size: float = 11
    color: str = "#000000"
    bold: bool = False
    group: str = ""
    raw: str = ""  # Value to store in a form field with a format. 1234 for the 1,234 on screen
    align: str = ""  # How several lines line up. Empty is left, otherwise center or right
    angle: float = 0  # Clockwise around the middle of the text, like an image
    alpha: float = 1  # Opacity


@dataclass
class Mask:
    page: int
    x: float
    y: float
    w: float
    h: float
    color: str = "#000000"
    erase: bool = False  # Whether it is a part erased by filling with the background color
    png: bytes = b""     # Picture to cover with when the background is not one color. For a mosaic, its pattern
    block: float = 0     # Size of one mosaic cell (pt). 0 means not a mosaic
    spot: tuple = ()     # Position when png is the look with only the text removed. If not moved, do not cover, just delete the text
    label: str = ""      # Text shown inside a cover of one color
    uid: str = field(default_factory=lambda: uuid4().hex, compare=False)  # Unique number that distinguishes it from other redactions

    @property
    def mark(self):
        """Value that identifies a place already asked about saving. Same after pages are reordered or rotated, and differs if the covered position or size changes
        or it moves to another page."""
        return self.uid, *(round(v, 1) for v in (self.x, self.y, self.w, self.h))


NOTE, NOTE_COLOR = 16, "#ffd84d"  # Note icon size (pt) and default color. The engine reverts other sizes to 16pt


@dataclass
class Note:
    """Note. When saved, it becomes an annotation that other PDF programs can read too."""
    page: int
    x: float
    y: float
    text: str = ""
    color: str = NOTE_COLOR
    w: float = NOTE
    h: float = NOTE
    info: dict = field(default_factory=dict)  # Author, title and date carried over when editing a note that was in the file


@dataclass
class Ink:
    page: int
    points: list = field(default_factory=list)
    color: str = "#d92d20"
    width: float = 1.5
    marker: bool = False
    group: str = ""
    kind: str = ""  # Empty is a freehand line. line, arrow, rect and oval are drawn from the first and last points. The rest are drawn by shapes
    fill: str = ""  # Color filling the inside of a shape. Empty means no fill
    alpha: float = 1  # Opacity. Not used for highlighter, which has its own fixed value
    label: str = ""  # Text of a dimension
    size: float = 10  # Size of that text
    spot: tuple = ()  # (x, y) from the first point to the center of that text


PLAIN = {"", "line", "arrow", "rect", "oval"}  # Kinds drawn directly from points alone. The rest load shapes when used


def _around(i):
    """Rectangle occupied by a pen drawing. Excludes line width."""
    if i.kind not in PLAIN or i.label:
        from .shapes import bounds
        return bounds(i)
    xs, ys = zip(*i.points)
    return min(xs), min(ys), max(xs), max(ys)


def arrow_head(p0, p1, width):
    """The two ends of an arrowhead."""
    a, n = math.atan2(p1[1] - p0[1], p1[0] - p0[0]), max(7, width * 4)
    return [(p1[0] - n * math.cos(a + s), p1[1] - n * math.sin(a + s)) for s in (.45, -.45)]


class Stamp:
    """Mark that there is a stamp already put into the PDF."""


@dataclass
class Info:
    """Whether the original has a password, permissions and a digital signature. The password and permissions are set again on save."""
    encrypted: bool = False
    password: str = ""
    perms: int = -1
    signed: bool = False
    lock: bool = False  # Whether this program blocked printing, copying and editing
    repaired: bool = field(default=False, compare=False)
    board: bytes = field(default=None, compare=False, repr=False)  # Layout information that was recorded in the file


# ---------- Opening ----------
class Seen:
    """Content of an opened file and its (modified time, size) at that moment. While this is held, load does not read the file again. Calling it returns the same
    value as stamp.
    For a large file computing that value takes time too, so it is computed on another thread while the document is shown."""
    held = None  # (path, content)

    def __init__(self, path):
        self.at, self.value, self.job = None, None, None
        got = early.taken(path)
        if got:
            self.raw, self.at = got
        else:
            with suppress(OSError):  # Stat first so a change during reading can be detected too
                st = os.stat(path)
                self.at = st.st_mtime_ns, st.st_size
            try:
                self.raw = Path(path).read_bytes()
            except OSError as e:  # load reports why reading failed
                self.raw, self.value = None, None if isinstance(e, FileNotFoundError) else ""
        if self.raw is not None:
            Seen.held = path, self.raw
            with suppress(RuntimeError):  # If a thread cannot be created, compute when asked
                job = threading.Thread(target=self._count, daemon=True, name="파일 견줄 값")
                job.start()
                self.job = job

    def _count(self):
        self.value = stamp(self.raw)
        self.raw = None

    def __call__(self):
        if self.job:
            self.job.join()
        if self.raw is not None:
            self._count()
        return self.value

    @staticmethod
    def let_go():
        Seen.held = None


def load(path, password=""):
    held = Seen.held
    try:
        raw = held[1] if held and held[0] == path else Path(path).read_bytes()
    except FileNotFoundError as e:
        raise EditError("파일을 찾을 수 없습니다. 파일을 옮겼거나 이름을 바꿨다면 '열기'에서 다시 선택하세요.") from e
    except OSError as e:
        raise EditError("파일을 읽지 못했습니다. 파일이 있는 폴더를 열 수 있는지 확인하세요. 외장 드라이브에 저장된 파일이라면 드라이브 연결도 확인하세요.") from e
    return load_bytes(raw, password)


def _reused(raw):
    """Whether there is a reused number of a deleted object ("12 1 obj"). Almost all objects are "12 0 obj", so only the others are examined closely."""
    at = raw.find(b" obj")
    while at >= 0:
        if raw[max(0, at - 2):at] != b" 0" and re.search(rb"\d [1-9]\d* obj\b", raw[max(0, at - 24):at + 5]):
            return True
        at = raw.find(b" obj", at + 4)
    return False


def _false_index(raw, at):
    """Positions of the tile list (TLM) in the JPEG 2000 image starting at at in raw. Empty if the list matches the actual tiles."""
    num, p, found, said, n = lambda a, b: int.from_bytes(raw[a:b], "big"), at + 2, [], {}, 0
    while (kind := raw[p:p + 2])[:1] == b"\xff" and kind != b"\xff\x90" and (size := num(p + 2, p + 4)) >= 2:
        if kind == b"\xff\x55":
            found.append(p)
            how, end = raw[p + 5:p + 6], p + 2 + size
            wide = (how[0] >> 4 & 3) if how else 0  # Byte count of the tile number. 0 means written in order without numbers
            for q in range(p + 6, end, wide + (4 if how and how[0] >> 6 & 1 else 2)):
                k = num(q, q + wide) if wide else n
                said[k], n = said.get(k, 0) + 1, n + 1
        p += 2 + size
    real = {}
    while found and raw[p:p + 2] == b"\xff\x90":
        k, size = num(p + 4, p + 6), num(p + 6, p + 10)
        real[k] = real.get(k, 0) + 1
        if size < 12:  # 0 means it is the last tile
            break
        p += size
    return found if said != real else []


def _calm(raw):
    """If a JPEG 2000 image's tile list differs from reality, the image decoding component writes past memory and the program crashes.
    The list is only used for fast seeking and is optional, so in such an image it is turned into a comment (COM) of the same length so it is not read. File length
    and other content are unchanged."""
    out, at = None, raw.find(b"\xff\x4f\xff\x51")
    while at >= 0:
        for p in _false_index(raw, at):
            out = out or bytearray(raw)
            out[p:p + 2] = b"\xff\x64"
        at = raw.find(b"\xff\x4f\xff\x51", at + 4)
    return raw if out is None else bytes(out)


LONG_FILE = 4_000_000  # If the file is larger than this, before scanning it from start to end, first see whether looking only where the objects are is possible


HEAD = re.compile(rb"\s*(\d+)\s+(\d+)\s+obj(?=[\s\0<\[(/%])")


def in_place(doc, raw):
    """(number, which reuse of the number) of objects written directly in the file (not compressed in bundles). If the object is not where it is recorded, the
    document is damaged, so raises ValueError."""
    get, pdf = fitz.mupdf.ll_pdf_get_xref_entry, fitz.mupdf.pdf_document_from_fz_document(doc)
    for x in range(1, doc.xref_length()):
        e = get(pdf.m_internal, x)
        if e.type == "n":
            at = e.ofs
            head = HEAD.match(raw, at, at + 64)
            if not head or int(head[1]) != x:
                raise ValueError(x)
            yield x, int(head[2])


def _glance(doc, raw):
    """Without scanning all of a large file, looks only at the start of each object and returns (whether any deleted number was reused, positions of bad tile lists).
    None if there are many objects or anything is even slightly odd."""
    m, old, bad = fitz.mupdf, False, []
    if doc.is_repaired or doc.xref_length() * 5000 > len(raw):  # With many objects, scanning is faster
        return None
    try:
        pdf = m.pdf_document_from_fz_document(doc)
        for x, again in in_place(doc, raw):
            old = old or again > 0
            way = _value(doc, x, "Filter") if doc.xref_is_stream(x) else ""
            if re.search(r"\d+ \d+ R", way):  # The compression method is recorded in yet another object
                return None
            if "JPX" in way or "#" in way:
                at = m.ll_pdf_get_xref_entry(pdf.m_internal, x).stm_ofs
                size = _nums(_value(doc, x, "Length"))
                if not at or not size or size[0] <= 0 or not raw[at + int(size[0]):at + int(size[0]) + 12].startswith((b"endstream", b"\nendstream", b"\r\nendstream", b"\rendstream")):  # The recorded length differs from the actual one
                    return None
                end, at = at + int(size[0]), raw.find(b"\xff\x4f\xff\x51", at, at + int(size[0]))
                while at >= 0:
                    bad += _false_index(raw, at)
                    at = raw.find(b"\xff\x4f\xff\x51", at + 4, end)
    except BAD:  # Broken object
        return None
    return old, bad


def load_bytes(raw, password=""):
    """Opens from file content already read. Returns the same as load."""
    big = len(raw) > LONG_FILE
    if not big:
        raw = _calm(raw)
    try:
        doc = fitz.open(stream=raw, filetype="pdf")
    except Exception as e:
        raise EditError("PDF를 열지 못했습니다. PDF 형식인지, 파일이 손상되지 않았는지 확인하세요.") from e
    from .glyphs import by_order
    with doc:
        if not doc.is_pdf:  # The engine also opens images and web pages that are PDF in name only
            raise EditError("PDF를 열지 못했습니다. PDF 형식인지, 파일이 손상되지 않았는지 확인하세요.")
        enc = bool(doc.needs_pass or doc.metadata.get("encryption"))
        if doc.needs_pass and not doc.authenticate(password):
            raise PermissionError("password")
        try:
            if len(doc) == 0:
                raise EditError("페이지가 없는 PDF입니다.")
            doc.page_xref(0), doc.page_xref(len(doc) - 1)
        except BAD as e:
            raise EditError("PDF를 열지 못했습니다. PDF 형식인지, 파일이 손상되지 않았는지 확인하세요.") from e
        if not doc.permissions & fitz.PDF_PERM_MODIFY:
            raise EditError("편집이 제한된 PDF라 열 수 없습니다. 다른 PDF 프로그램에서 여세요.")
        if big:
            seen = None if enc else _glance(doc, raw)
            if seen is None or seen[1]:
                calm = _calm(raw)
                if calm is not raw:
                    return load_bytes(calm, password)
        info = Info(enc, password, doc.permissions, doc.get_sigflags() in (1, 3), repaired=bool(doc.is_repaired))
        loose, crop, unit, note = _part_pages(doc), *_doubts(doc)  # Most documents have nothing to fix. Examining every page in detail would make documents with many pages open slowly
        loose = loose | (crop and _fit_crop(doc)) | (note and _loose_notes(doc)) | by_order(doc)
        if doc.xref_get_key(doc.pdf_catalog(), "PieceInfo/YorangPDF")[0] != "null":  # Editing would make it stale, so it is always removed from the document
            from .board import take
            info.board, loose = take(doc), True
        old = seen[0] if big and seen and not doc.is_repaired else _reused(raw)  # A document that reused numbers of deleted objects. Renumbering lets objects be found by a single number
        if unit and _real_size(doc) or doc.is_repaired or old or loose:  # Replacing with the repaired content means it need not be repaired again next time
            raw = doc.tobytes(garbage=2 if old else 1, encryption=fitz.PDF_ENCRYPT_NONE)
        elif enc:
            raw = doc.tobytes(encryption=fitz.PDF_ENCRYPT_NONE)
        return (_calm(raw) if enc else raw), info  # In an encrypted document, images are visible only after decryption


def opened(data):
    return fitz.open(stream=data, filetype="pdf")


def _doubts(doc):
    """A quick one-pass check for whether (crop area, scale, unnumbered annotations) may need fixing. If anything is even slightly odd, answers True so it is
    examined in detail."""
    m, crop, unit, note = fitz.mupdf, False, False, False
    at, num, size, of = m.ll_pdf_dict_gets, m.ll_pdf_array_get_real, m.ll_pdf_array_len, m.ll_pdf_dict_gets_inheritable
    try:
        pdf = m.pdf_document_from_fz_document(doc)
        for n in range(len(doc)):
            o = m.ll_pdf_lookup_page_obj(pdf.m_internal, n)
            if not crop and (cut := of(o, "CropBox")):
                paper = of(o, "MediaBox")
                if size(cut) == size(paper) == 4:
                    (a, b, c, d), (x, y, z, w) = ([num(v, i) for i in range(4)] for v in (cut, paper))
                    crop = not (x <= a < c <= z and y <= b < d <= w)
                else:
                    crop = True
            unit = unit or bool(at(o, "UserUnit"))
            if not note and (v := at(o, "Annots")):
                note = not m.ll_pdf_is_array(v) or any(not m.ll_pdf_is_indirect(m.ll_pdf_array_get(v, i)) for i in range(size(v)))
    except BAD:  # Broken document
        return True, True, True
    return crop, unit, note


def sizes(doc):
    """(width, height) of each page as shown on screen. Several times faster than opening pages one by one."""
    m, out = fitz.mupdf, []
    pdf, box, turn = m.pdf_document_from_fz_document(doc), m.fz_rect(), m.fz_matrix()
    for n in range(len(doc)):
        m.ll_pdf_page_obj_transform(m.ll_pdf_lookup_page_obj(pdf.m_internal, n), box, turn)
        r = m.ll_fz_transform_rect(box, turn)
        out.append((r.x1 - r.x0, r.y1 - r.y0))
    return out


def _fit_crop(doc):
    """A page whose crop area is larger than the paper is fitted to the paper. The engine shows only the overlap, but counting beyond the paper when undoing rotation
    puts the covered position on screen out of step with that in the file. True if any page was fixed."""
    done = False
    for x in _pages(doc):
        paper, cut = (_quad(doc, _holder(doc, x, k), k) for k in ("MediaBox", "CropBox"))
        if len(paper) == len(cut) == 4:
            paper, cut = fitz.Rect(paper).normalize(), fitz.Rect(cut).normalize()
            if cut not in paper + (-.01, -.01, .01, .01):
                doc.xref_set_key(x, "CropBox", "[%g %g %g %g]" % tuple(cut & paper if cut.intersects(paper) else paper))
                done = True
    return done


def _part_pages(doc):
    """In a document that inserts the same page object several times, makes a separate object per page. Sharing would change other pages too when one is removed,
    rotated or covered. True if any were split."""
    xs, first = list(_pages(doc)), {}
    if len(set(xs)) == len(xs):
        return False
    from .ops import _twin
    pdf = fitz.mupdf.pdf_document_from_fz_document(doc)
    for i, x in enumerate(xs):
        if first.setdefault(x, i) != i:
            _twin(doc, first[x], i)
            fitz.mupdf.pdf_delete_page(pdf, i + 1)
    return True


def _loose_notes(doc):
    """Numbers the fields and annotations written directly inside a page. Without a number the engine cannot edit or delete them. True if any were numbered."""
    ns = [n for n, x in enumerate(_pages(doc)) if "<<" in _value(doc, x, "Annots")]
    number_notes(doc, ns)
    return bool(ns)


def _pages(doc):
    try:
        return [doc.page_xref(n) for n in range(len(doc))]
    except BAD:  # Document with a broken page list
        return []


def _real_size(doc):
    """Removes the scale (UserUnit) recorded on a page by multiplying it into the content and paper. The engine miscalculates positions of redactions and text on
    scaled pages. True if any page was fixed."""
    moves, done = {}, set()
    try:
        units = {n: v[0] for n in range(len(doc)) for v in [_nums(_value(doc, doc.page_xref(n), "UserUnit"))] if v and v[0] > 0 and v[0] != 1}
    except BAD:  # Document with a broken page list
        return False
    number_notes(doc, units)
    for n, k in units.items():
        x, p, move = doc.page_xref(n), doc[n], fitz.Matrix(k, k)
        if max(p.mediabox.width, p.mediabox.height) * k > 14400:  # Largest paper that can be written in a PDF
            raise EditError(f"{n + 1}페이지가 너무 커서 열 수 없습니다. 다른 PDF 프로그램에서 여세요.")
        for box in ("MediaBox", "CropBox", "BleedBox", "TrimBox", "ArtBox"):
            v = _quad(doc, _holder(doc, x, box), box)
            if len(v) == 4:
                doc.xref_set_key(x, box, "[%g %g %g %g]" % tuple(k * i for i in v))
        doc.xref_set_key(x, "UserUnit", "null")
        part_contents(doc, x)
        p.wrap_contents()
        fitz.TOOLS._insert_contents(p, b"q %g 0 0 %g 0 0 cm\n" % (k, k), False)
        fitz.TOOLS._insert_contents(p, b"\nQ\n", True)
        _move_patterns(doc, x, move)
        for y in {y for y, *_ in p.annot_xrefs() if y} - done:  # A field shared by several pages is moved only once
            _turn_note(doc, y, move, 0, {})
            done.add(y)
        moves[x] = tuple(move)
    if moves:
        _turn_goals(doc, moves)
    return bool(moves)


def tell_apart(doc):
    """Puts a distinct mark into layers with the same name. Saving merges identically written objects into one, so otherwise a turned-on layer and a turned-off one
    merge and pictures vanish."""
    xs = list(doc.get_ocgs() or ())
    names = [_key(doc, x, "Name")[1] for x in xs]
    for i, x in enumerate(xs):
        if names.count(names[i]) > 1:
            doc.xref_set_key(x, "YrLayer", str(i))


def dump(doc, garbage=3):
    if fonts.QUICK:
        return doc.tobytes()
    tell_apart(doc)
    if doc.xref_length() > 3000:  # Finding and merging identical objects takes time proportional to the square of the object count: 0.4 s for 6 thousand, nearly 1 minute for 30 thousand. Merging barely reduces the size
        garbage = min(garbage, 2)
    bare = _key(doc, doc.pdf_catalog(), "Metadata")[0] == "null"
    try:
        return doc.tobytes(garbage=garbage, deflate=True)
    except BAD:  # For documents with wrongly recorded numbers, do not renumber; just remove unused objects
        if bare:
            doc.xref_set_key(doc.pdf_catalog(), "Metadata", "null")
        return doc.tobytes(garbage=1, deflate=True)


# ---------- Images ----------
def read_image(src, drop_white=False):
    """Converts an image to PNG without transparent margins. src is a path, bytes or PIL image."""
    try:
        im = src if isinstance(src, Image.Image) else Image.open(io.BytesIO(src) if isinstance(src, bytes) else src)
        im.load()
    except Exception as e:
        raise EditError("이미지 파일을 읽지 못했습니다.") from e
    im = im.convert("RGBA")
    if drop_white:
        r, g, b, a = im.split()
        ink = ImageChops.invert(ImageChops.darker(ImageChops.darker(r, g), b))
        low, k = _paper_level(ink, a)
        im.putalpha(ImageChops.darker(a, ink.point(lambda v: max(0, min(255, int((v - low) * k))))))
    box = im.getchannel("A").point(lambda v: 255 if v > 60 else 0).getbbox()
    if not box:
        raise EditError("이미지가 비어 있습니다.")
    im = im.crop(box)
    im.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue(), im.width / im.height


def _paper_level(ink, a):
    """(darkness to make transparent, value to multiply by where darker than that). Separates stamp from background by how much darker than the paper color it is."""
    ink, (w, h) = ImageChops.darker(ink, a), ink.size
    edge = sorted(b"".join(ink.crop(box).tobytes() for box in ((0, 0, w, 1), (0, h - 1, w, h), (0, 0, 1, h), (w - 1, 0, w, h))))
    whole = sorted(ink.resize((48, 48), Image.Resampling.BOX).tobytes())
    low = min(edge[len(edge) // 2], whole[len(whole) * 2 // 5]) + 45  # An image cropped tight to the stamp does not have paper color at its edges
    deep = [v for v in whole if v > low]
    return low, max(2.2, 255 / max(40, deep[len(deep) * 9 // 10] - low)) if deep else 2.2


def faded(png, alpha):
    """png with its opacity multiplied by alpha."""
    if alpha >= 1:
        return png
    im = Image.open(io.BytesIO(png)).convert("RGBA")
    im.putalpha(im.getchannel("A").point(lambda v: round(v * alpha)))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def solid(png):
    """Whether the image has no transparent areas."""
    return Image.open(io.BytesIO(png)).convert("RGBA").getchannel("A").getextrema()[0] > 250


def mark_of(png):
    """Value for recognizing the same image. Same as the file name in recent images."""
    return hashlib.sha256(png).hexdigest()[:20]


def cut(png, a, b):
    """Cuts out only the horizontal a~b (0~1) part of an image. png is a PNG or an image already read."""
    im = png if isinstance(png, Image.Image) else Image.open(io.BytesIO(png))
    x = min(round(im.width * a), im.width - 1)  # Even when split into more pieces than the image has pixels, no piece is empty
    im = im.crop((x, 0, max(x + 1, round(im.width * b)), im.height))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def seam_stamps(data, png, mm, ypct=50, spread=False):
    """Seal across pages. By default, half on the right edge of the front and half on the left edge of the back; spread divides it over the right edge of all pages."""
    im = Image.open(io.BytesIO(png))
    w, h, kin = mm * MM, mm * MM * im.height / im.width, uuid4().hex
    left, right = (None, None) if spread else (cut(im, 0, .5), cut(im, .5, 1))
    out = []
    with opened(data) as doc:
        n = len(doc)
        if n < 2:
            raise EditError("간인은 앞뒤 페이지에 걸쳐 찍는 도장이므로 2페이지 이상인 문서에만 찍을 수 있습니다.")
        for i, p in enumerate(doc):
            y = p.rect.height * ypct / 100 - h / 2
            if spread:
                s = w / n
                out.append(Picture(i, p.rect.width - s, y, s, h, cut(im, i / n, (i + 1) / n), stamp=True, kin=kin, part=(i / n, (i + 1) / n, 1)))
                continue
            if i < n - 1:
                out.append(Picture(i, p.rect.width - w / 2, y, w / 2, h, left, stamp=True, kin=kin, part=(0, .5, 1)))
            if i:
                out.append(Picture(i, 0, y, w / 2, h, right, stamp=True, kin=kin, part=(.5, 1, 0)))
    return out


# ---------- Applying ----------
def rgb(h):
    return tuple(int(h[i:i + 2], 16) / 255 for i in (1, 3, 5))


def stand(data, pages=None):
    """PDF with pages that have a rotation flag changed to rotation 0, keeping how they look. pages is the pages to change; all if not given."""
    with opened(data) as d:
        todo = [n for n in (range(len(d)) if pages is None else sorted(set(pages))) if d[n].rotation]
        if not todo:
            return data
        made, moves = {}, {}
        number_notes(d, todo)
        for n in todo:
            p = d[n]
            part_contents(d, p.xref)
            m, c, turn = p.mediabox, p.cropbox, p.rotation
            _turn_order(p)
            box = c.x0, m.y1 - c.y1, c.x1, m.y1 - c.y0  # A cropped page must take only the visible part as the paper so coordinates do not shift
            if max(m.width - c.width, m.height - c.height) > 1:
                d.xref_set_key(p.xref, "YrCrop", "true")  # Content of the cropped-off area remains outside the paper
            for k in ("MediaBox", "CropBox"):
                d.xref_set_key(p.xref, k, "[%g %g %g %g]" % box)
            # The function that removes rotation loses positions and fonts while redrawing annotations and fields. Take them out for a moment, move only the coordinates and put them back
            kind, notes = d.xref_get_key(p.xref, "Annots")
            mine = [x for x, *_ in p.annot_xrefs() if x]
            if mine:
                d.xref_set_key(p.xref, "Annots", "null")
                p = d.reload_page(p)
            p.remove_rotation()
            new = d.xref_get_key(p.xref, "MediaBox")[1]
            d.xref_set_key(p.xref, "CropBox", new)
            X0, _, _, Y1 = _nums(new)
            x0, y0, x1, y1 = box
            moves[p.xref] = move = {90: (0, -1, 1, 0, X0 - y0, Y1 + x0), 180: (-1, 0, 0, -1, X0 + x1, Y1 + y0), 270: (0, 1, -1, 0, X0 + y1, Y1 - x1)}[turn]
            _move_patterns(d, p.xref, fitz.Matrix(*move))
            if mine:
                for x in mine:
                    _turn_note(d, x, fitz.Matrix(*move), turn, made)
                d.xref_set_key(p.xref, "Annots", notes)
        _turn_goals(d, moves)
        return d.tobytes()


_GOAL = re.compile(r"\[\s*(\d+) 0 R\s*/(XYZ|FitR|FitB?[HV])([^\[\]]*)\]")


def _turn_goals(doc, moves):
    """Moves the destinations of links and bookmarks pointing to turned pages along with the page. moves is {page xref: coordinate transform}."""
    def one(g):
        page, how, v = int(g[1]), g[2], g[3].split()
        if page not in moves or how == "FitR" and len(v) < 4:
            return g[0]
        if how == "FitR":
            return "[%d 0 R/FitR %g %g %g %g]" % (page, *(fitz.Rect(*map(float, v[:4])) * fitz.Matrix(*moves[page])).normalize())
        x, y, zoom = [*(["null"] if how[-1] == "H" else []), *v, "null", "null", "null"][:3]  # FitH records only the height, FitV only the horizontal position
        a, b, c, d, e, f = moves[page]
        put = lambda k, t, m: "null" if t == "null" else "%g" % (k * float(t) + m)
        x, y = (put(c, y, e), put(b, x, f)) if b else (put(a, x, e), put(d, y, f))  # Turning sideways swaps width and height
        side = how[-1] if not b else "V" if how[-1] == "H" else "H"
        return f"[{page} 0 R/" + (f"XYZ {x} {y} {zoom}]" if how == "XYZ" else f"{how[:-1]}{side} {x if side == 'V' else y}]")
    for x in range(1, doc.xref_length()):
        try:
            old = "" if doc.xref_is_stream(x) else doc.xref_object(x, compressed=True, ascii=True)
            new = _GOAL.sub(one, old)
            if new != old:
                doc.update_object(x, new)
        except BAD:
            continue


def _deep(o):
    """A copy of engine dictionary o, including the dictionaries inside it. Copying only the outside and sharing the inside would renumber it twice on save so it
    points to other objects."""
    return fitz.mupdf.pdf_deep_copy_obj(fitz.mupdf.pdf_resolve_indirect(o))


def settle(doc, x):
    """Writes the resource list inherited from upper levels onto page x. The engine does not see inherited ones when writing text, and when reordering pages it makes
    pages share them, so the original content disappears."""
    m, up = fitz.mupdf, _holder(doc, x, "Resources")
    if up != x and _key(doc, up, "Resources")[0] != "null":
        page, old = (m.pdf_load_object(m.pdf_document_from_fz_document(doc), y) for y in (x, up))
        m.pdf_dict_puts(page, "Resources", _deep(m.pdf_dict_gets(old, "Resources")))


def _move_patterns(doc, x, move):
    """Moves the patterns and gradients of page x along with the content. Pattern positions do not follow the transform applied to the content. Copies are made
    because some are shared with other pages."""
    m, name = fitz.mupdf, fitz.mupdf.pdf_new_name
    pdf = m.pdf_document_from_fz_document(doc)
    settle(doc, x)
    page = m.pdf_load_object(pdf, x)
    res = m.pdf_dict_gets(page, "Resources")
    old = m.pdf_dict_gets(res, "Pattern")
    if not m.pdf_dict_len(old):
        return
    res, new = _deep(res), _deep(old)
    for i in range(m.pdf_dict_len(old)):
        k, one = m.pdf_dict_get_key(old, i), m.pdf_dict_get_val(old, i)
        at = m.pdf_dict_get_matrix(one, name("Matrix"))
        at = fitz.Matrix(at.a, at.b, at.c, at.d, at.e, at.f) * move
        if m.pdf_is_stream(one):
            y = doc.get_new_xref()
            doc.update_object(y, "<<>>")
            doc.xref_copy(m.pdf_to_num(one), y)
            one = m.pdf_new_indirect(pdf, y, 0)
        else:
            one = _deep(one)
        m.pdf_dict_put_matrix(one, name("Matrix"), m.FzMatrix(*at))
        m.pdf_dict_put(new, k, one)
    m.pdf_dict_puts(res, "Pattern", new)
    m.pdf_dict_puts(page, "Resources", res)


def _nums(s):
    return [float(v) for v in re.findall(r"[-+]?\d*\.?\d+", s)]


def _value(doc, x, key):
    """Value recorded at key. If it points to another object, that object's content."""
    kind, v = _key(doc, x, key)
    return doc.xref_object(int(v.split()[0]), compressed=True) if kind == "xref" else "" if kind == "null" else v


def _quad(doc, x, key):
    """The four numbers that record the paper size. Read even if the numbers are in another object."""
    s = _value(doc, x, key)
    for _ in range(4):
        s = re.sub(r"(\d+) \d+ R", lambda m: _object(doc, int(m[1])), s)
    return _nums(s)


def _object(doc, x):
    try:
        return doc.xref_object(x, compressed=True)
    except BAD:
        return ""


def _flags(doc, x):
    """Flags recorded on annotations and fields (hidden, print, no rotate)."""
    v = _nums(_value(doc, x, "F"))
    return int(v[0]) if v else 0


def _holder(doc, x, key):
    """Object where the key used by page x is written. If not on the page, it is inherited from upper levels."""
    for _ in range(50):
        if _key(doc, x, key)[0] != "null" or _key(doc, x, "Parent")[0] != "xref":
            break
        x = int(_key(doc, x, "Parent")[1].split()[0])
    return x


def _turn_note(doc, x, move, turn, made):
    """Turns one annotation, field or link along with the page. The appearance is not redrawn; only the direction changes."""
    r = _nums(_value(doc, x, "Rect"))[:4]
    if len(r) < 4:  # Broken annotation that has no position and is not drawn
        return
    r = fitz.Rect(r).normalize()
    fixed = turn and _flags(doc, x) & 16  # A note icon that stays upright even when the page is turned
    if fixed:
        q = fitz.Point(r.x0, r.y1) * move
        r = fitz.Rect(q.x, q.y - r.height, q.x + r.width, q.y)
    else:
        r = (r * move).normalize()
    doc.xref_set_key(x, "Rect", "[%g %g %g %g]" % tuple(r))

    def points(g):
        v = _nums(g[1])
        return "[" + " ".join("%g %g" % tuple(fitz.Point(v[i], v[i + 1]) * move) for i in range(0, len(v) - 1, 2)) + "]"
    for k in ("QuadPoints", "InkList", "L", "Vertices", "CL"):
        v = _value(doc, x, k)
        if v.startswith("[") and "R" not in v:
            doc.xref_set_key(x, k, re.sub(r"\[([^\[\]]+)\]", points, v))
    if fixed:
        return
    v = _nums(_value(doc, x, "RD"))
    if len(v) == 4:
        doc.xref_set_key(x, "RD", "[%g %g %g %g]" % tuple(v[-(turn // 90):] + v[:-(turn // 90)]))
    kind = _key(doc, x, "Subtype")[1]
    if kind == "/Widget" and _key(doc, x, "MK")[0] in ("null", "dict") or kind == "/FreeText":
        k = "MK/R" if kind == "/Widget" else "Rotate"
        doc.xref_set_key(x, k, str(int((_nums(_value(doc, x, k)) or [0])[0] - turn) % 360))

    def look(old):
        """A turned copy of the object that records the appearance. Some are shared by several fields, so the original is kept and a new one made."""
        if (old, turn) not in made:
            made[old, turn] = new = doc.get_new_xref()
            doc.update_object(new, "<<>>")
            doc.xref_copy(old, new)
            now = fitz.Matrix(*(_nums(_value(doc, old, "Matrix")) or (1, 0, 0, 1, 0, 0)))
            doc.xref_set_key(new, "Matrix", "[%g %g %g %g %g %g]" % tuple(now * fitz.Matrix(*tuple(move)[:4], 0, 0)))
        return made[old, turn]
    a, s = _base(doc, x, "AP")
    parts = ""
    for k in ("N", "R", "D"):
        kind, v = _key(doc, a, s + k)
        if kind == "xref" and doc.xref_is_stream(int(v.split()[0])):
            parts += f"/{k} {look(int(v.split()[0]))} 0 R"
        elif kind != "null":  # A check box has a separate appearance per state
            parts += f"/{k}<<" + "".join(f"/{name} {look(int(old)) if doc.xref_is_stream(int(old)) else old} 0 R" for name, old in re.findall(r"/([^\s/<>\[\]()]+)\s+(\d+) 0 R", _value(doc, a, s + k))) + ">>"
    if parts:
        doc.xref_set_key(x, "AP", f"<<{parts}>>")


def to_picture(page, jpg):
    """Replaces page content with a single image. The page is not recreated, so links and bookmarks to this page remain. Rotation is removed first with stand."""
    doc = page.parent
    doc.xref_set_key(page.xref, "Contents", "null")
    doc.xref_set_key(page.xref, "Resources", "<<>>")
    page = doc.reload_page(page)
    page.insert_image(page.rect, stream=jpg)


def contents(page):
    """Numbers of the content streams. Some documents list empty entries or missing objects, so only those that exist are returned. A piece used twice is listed
    twice."""
    return _contents(page.parent, page.xref)


def _contents(doc, x):
    kind, v = _key(doc, x, "Contents")
    if kind == "xref" and not _streams(doc, [int(v.split()[0])]):  # The list is written separately
        v = _value(doc, x, "Contents")
    xs = [int(n) for n in re.findall(r"(\d+) \d+ R", v)]
    real = {*_streams(doc, xs)}
    return [x for x in xs if x in real]


def forms(page):
    """Numbers of the forms (XObject) used on the page."""
    return _streams(page.parent, [f[0] for f in page.get_xobjects()])


def part_contents(doc, x):
    """Writes a content stream list recorded outside the page onto page x. When several pages share one list, what is put on one page appears on all of them."""
    v = _value(doc, x, "Contents")
    if _key(doc, x, "Contents")[0] == "xref" and v.startswith("["):
        doc.xref_set_key(x, "Contents", v)


def _streams(doc, xs):
    return [x for x in dict.fromkeys(xs) if 0 < x < doc.xref_length() and _is_stream(doc, x)]


def _is_stream(doc, x):
    try:
        return doc.xref_is_stream(x)
    except BAD:
        return False


def stream(doc, x, bad=b""):
    """Content of object x. bad if unreadable."""
    try:
        return doc.xref_stream(x) or b""
    except BAD:
        return bad


def reach(doc, xs, kids=None):
    """Objects reached by following objects xs. Does not climb back to upper levels. When calling repeatedly without changing the document, pass the same dictionary
    as kids so an object once read is not read again."""
    todo, seen, up, most, kids = list(xs), set(), {}, doc.xref_length(), {} if kids is None else kids

    def back(y):
        """Whether what Parent or P points to is an upper level. Some documents have an image or transparency setting named P."""
        if y not in up:
            try:
                up[y] = not _is_stream(doc, y) and "/SMask" not in doc.xref_object(y, compressed=True)
            except BAD:
                up[y] = True
        return up[y]
    while todo:
        x = todo.pop()
        if x in seen or not 0 < x < most:
            continue
        seen.add(x)
        if x not in kids:
            try:
                kids[x] = [int(y) for k, y in re.findall(r"(/(?:Parent|P) )?(?<!\d)(\d+) \d+ R", doc.xref_object(x, compressed=True)) if not (k and back(int(y)))]
            except BAD:
                kids[x] = []
        todo += kids[x]
    return seen


def _looks(doc, x):
    """Streams that record the appearance of annotations and fields attached to page x."""
    m, at = fitz.mupdf, fitz.mupdf.pdf_dict_gets
    xs = at(m.pdf_load_object(m.pdf_document_from_fz_document(doc), x), "Annots")
    for a in [m.pdf_array_get(xs, i) for i in range(m.pdf_array_len(xs))]:
        for v in [at(at(a, "AP"), k) for k in "NRD"]:
            yield from [v] if m.pdf_is_stream(v) else [s for i in range(m.pdf_dict_len(v)) for s in [m.pdf_dict_get_val(v, i)] if m.pdf_is_stream(s)]


def noted(doc, x, kids=None):
    """Objects used in the appearance of annotations and fields attached to page x. Other pages pointed to by links or notes are not appearance, so they are not
    followed."""
    return reach(doc, [fitz.mupdf.pdf_to_num(o) for o in _looks(doc, x)], kids)


def painted(doc, x, kids=None):
    """Objects used to draw page x. kids is the same as in reach."""
    return reach(doc, [*_contents(doc, x), *_refs(doc, _holder(doc, x, "Resources"), "Resources")], kids) | noted(doc, x, kids)


_USES = {"XObject": rb"Do", "Pattern": rb"(?:scn|SCN)", "ExtGState": rb"gs", "Properties": rb"(?:BDC|DP)", "Font": rb"[-+.\d]+\s+Tf"}


_CALLED = {}  # Found earlier. Documents with many pages take long, rereading every page's content on each edit


def _called(raw):
    """Names invoked in a content stream. {kind: names}. The returned value must not be modified."""
    key = hashlib.sha1(raw).digest()
    if key not in _CALLED:
        if len(_CALLED) > 20000:
            _CALLED.clear()
        _CALLED[key] = _calls(raw)
    return _CALLED[key]


def prime(doc, n):
    """Finds in advance the names page n invokes. Keeps the first edit from reading all pages at once."""
    raws = [stream(doc, y, None) for y in _contents(doc, doc.page_xref(n))]
    if None not in raws:
        _called(b"\n".join(raws))


def _calls(raw):
    """Names invoked in a content stream. {kind: names}. Names appearing inside text are not counted."""
    name = lambda k: re.sub(rb"#([0-9A-Fa-f]{2})", lambda m: bytes([int(m[1], 16)]), k).decode("utf-8", "surrogateescape")
    if re.search(rb"BI(?<!\SBI)\s", raw):  # With an image embedded inline, its data cannot be told from commands, so all names are considered used
        every = {name(k) for k in {*re.findall(rb"/([^\0\s()<>\[\]{}/%]+)", raw)}}
        return dict.fromkeys(_USES, every)
    whole, raw = raw, _TALK.sub(lambda m: b" " if m[0][:1] == b"%" else b"()", raw.replace(b"\0", b" "))  # Remove text and comments in order from the front
    if raw.count(b"()") * 2 != raw.count(b"(") + raw.count(b")"):  # Parentheses are nested several times, so there is no telling where the text ends
        return dict.fromkeys(_USES, {name(k) for k in {*re.findall(rb"/([^\0\s()<>\[\]{}/%]+)", whole)}})
    return {kind: {name(k) for k in {*re.findall(rb"/([^\0\s()<>\[\]{}/%]+)\s+" + end + rb"(?![^\s()<>\[\]{}/%])", raw)}} for kind, end in _USES.items()}


KINDS = "XObject", "Pattern", "ExtGState", "Properties"


def part_resources(doc, x):
    """If page x shares its resource list with other pages, gives it its own. When shared, what is put on this page is also listed for other pages and remains in the
    file even after covering."""
    if v := _value(doc, _holder(doc, x, "Resources"), "Resources"):
        doc.xref_set_key(x, "Resources", v)
        for k in ("Font", *KINDS):
            if _key(doc, x, "Resources/" + k)[0] == "xref":
                doc.xref_set_key(x, "Resources/" + k, _value(doc, x, "Resources/" + k))


def own_resources(doc, pages=None):
    """Keeps in the resource lists of pages and forms only the images, forms and patterns actually invoked. In documents where several pages share one list, content
    of removed pages and images from before covering stay in the file by way of other pages.
    With pages, only those pages are examined. True if some form invokes a name not in its own list."""
    m, every, words, borrowed = fitz.mupdf, pages is None, {}, []
    pdf, at, num = m.pdf_document_from_fz_document(doc), m.pdf_dict_gets, m.pdf_to_num
    items = lambda o: [(m.pdf_to_name(m.pdf_dict_get_key(o, i)), m.pdf_dict_get_val(o, i)) for i in range(m.pdf_dict_len(o))]

    def called(x):
        """x is a stream number; page content may be several pieces, so it is a group of numbers. Some documents put a name and its command in different pieces, so
        they are read joined."""
        if x not in words:
            raws = [stream(doc, y, None) for y in (x if isinstance(x, tuple) else (x,))]
            words[x] = None if None in raws else _called(b"\n".join(raws))
        return words[x]

    def used(res, xs, more=()):
        """Names that content xs, and the forms, patterns and glyphs it invokes, look up in resource list res. {kind: names}. Names not in a form's own list are
        looked up in the list of whoever invoked the form. None if some content could not be read, since what it invokes is unknown."""
        got, seen, lists, todo = {k: set() for k in KINDS}, set(), {}, [(x, ()) for x in xs]

        def go(o, chain, xs=None):
            """Queues the content of form or font o to be examined."""
            mine, key = at(o, "Resources"), num(o)
            if key and m.pdf_is_dict(mine) and key not in chain:
                lists[key], chain = mine, (key, *chain)
            todo.extend((x, chain) for x in ([key] if xs is None else xs))
        for o in more:
            go(o, ())
        while todo:
            x, chain = todo.pop()
            if (x, chain) in seen:
                continue
            seen.add((x, chain))
            names = called(x)
            if names is None:
                return None
            for kind, ks in names.items():
                for k in ks:
                    c, v = next(((c, v) for c in chain for v in [at(at(lists[c], kind), k)] if not m.pdf_is_null(v)), (None, None))
                    if v is None:
                        v = at(at(res, kind), k)
                        if m.pdf_is_null(v):
                            continue
                        got.setdefault(kind, set()).add(k)
                    if chain and c != chain[0]:
                        borrowed.append(k)
                    if kind == "ExtGState":
                        v = at(at(v, "SMask"), "G")
                    if kind == "Font" and m.pdf_to_name(at(v, "Subtype")) == "Type3":
                        go(v, chain, [num(s) for _, s in items(at(v, "CharProcs")) if m.pdf_is_stream(s)])
                    elif m.pdf_is_stream(v) and (kind != "XObject" or m.pdf_to_name(at(v, "Subtype")) == "Form"):
                        go(v, chain)
        return got

    def trim(x, xs, page=False):
        o, up = m.pdf_load_object(pdf, x), _holder(doc, x, "Resources") if page else x
        res = at(o if up == x else m.pdf_load_object(pdf, up), "Resources")
        got = used(res, xs, _looks(doc, x) if page else ()) if any(m.pdf_dict_len(at(res, k)) for k in KINDS) else None
        if got is None:
            return settle(doc, x) if page else None
        new, cut = m.pdf_new_dict(pdf, 8), up != x
        for k, v in items(res):
            if k in KINDS and m.pdf_is_dict(v):
                mine = m.pdf_new_dict(pdf, 8)
                for name in sorted(got[k]):
                    one = m.pdf_dict_gets(v, name)
                    m.pdf_dict_puts(mine, name, one if m.pdf_is_indirect(one) else _deep(one))
                cut |= m.pdf_dict_len(mine) < m.pdf_dict_len(v)
                v = mine
            elif not m.pdf_is_indirect(v):
                v = _deep(v)
            m.pdf_dict_puts(new, k, v)
        if cut:
            m.pdf_dict_puts(o, "Resources", new)
    ups = set()
    for n in range(len(doc)) if every else pages:
        x = doc.page_xref(n)
        trim(x, [tuple(_contents(doc, x))], True)
        while _key(doc, x, "Parent")[0] == "xref" and x not in ups:
            x = int(_key(doc, x, "Parent")[1].split()[0])
            ups.add(x)
    for x in ups if every else ():
        if _key(doc, x, "Resources")[0] != "null":
            doc.xref_set_key(x, "Resources", "null")
    for x in reach(doc, map(doc.page_xref, range(len(doc)) if every else pages)):
        if _is_stream(doc, x) and (_key(doc, x, "Subtype")[1] == "/Form" or _key(doc, x, "PatternType")[1] == "1"):
            trim(x, [x])
    return bool(borrowed)


def upright(page, known=None):
    """Wraps the content so positions do not shift when more is drawn. Rotation is removed first with stand. known is the same as in lend."""
    part_contents(page.parent, page.xref)
    if not page.is_wrapped:
        page.wrap_contents()
    settle(page.parent, page.xref)
    lend(page.parent, page.xref, known)


def lend(doc, x, known=None):
    """Writes in the resources needed by forms and Type 3 fonts that have no resource list and borrow page x's. When rewriting content the engine cannot find
    borrowed resources and drops settings such as highlighter transparency.
    known is a dictionary for holding content already read. Passing it when going through several pages without changing form and font content avoids rereading the
    same font on every page."""
    m, at = fitz.mupdf, fitz.mupdf.pdf_dict_gets
    known = {} if known is None else known
    pdf = m.pdf_document_from_fz_document(doc)

    def needs(res, xs):
        """Copy of resource list res keeping only what content xs invokes. Including images not invoked would carry covered content along."""
        if (k := tuple(xs)) not in known:
            raw = b"\n".join(stream(doc, y) or b"" for y in xs)
            known[k] = raw, _called(raw)
        new, (raw, called) = _deep(res), known[k]
        for kind, names in called.items():
            mine = at(new, kind)
            if m.pdf_is_dict(mine):
                mine = _deep(mine)
                for k in [m.pdf_to_name(m.pdf_dict_get_key(mine, i)) for i in range(m.pdf_dict_len(mine))]:
                    if k not in names:
                        m.pdf_dict_dels(mine, k)
                m.pdf_dict_puts(new, kind, mine)
        return new, raw

    def fill(res, deep):
        for kind, sub in (("XObject", "Form"), ("Font", "Type3")):
            table = at(res, kind)
            for i in range(m.pdf_dict_len(table)):
                k, one = m.pdf_dict_get_key(table, i), m.pdf_dict_get_val(table, i)
                if m.pdf_to_name(at(one, "Subtype")) != sub or m.pdf_is_dict(at(one, "Resources")) or not m.pdf_to_num(one):
                    continue
                shapes = at(one, "CharProcs")
                xs = [m.pdf_to_num(one)] if sub == "Form" else [m.pdf_to_num(m.pdf_dict_get_val(shapes, j)) for j in range(m.pdf_dict_len(shapes))]
                new, raw = needs(res, [y for y in xs if y])
                if not re.search(rb"/", raw):  # Invokes no resources
                    continue
                y = doc.get_new_xref()  # Written to a copy because some is shared with other pages
                doc.update_object(y, "<<>>")
                doc.xref_copy(m.pdf_to_num(one), y)
                m.pdf_dict_puts(m.pdf_load_object(pdf, y), "Resources", new)
                m.pdf_dict_put(table, k, m.pdf_new_indirect(pdf, y, 0))
                if deep < 5:
                    fill(at(m.pdf_load_object(pdf, y), "Resources"), deep + 1)
    with suppress(*BAD):
        fill(at(m.pdf_load_object(pdf, x), "Resources"), 0)


# ---------- Layers ----------
def layers_on(doc):
    """{layer xref: whether it is on}. get_ocgs's on reports every layer with no creating program recorded as on, so the document settings are read directly."""
    got = doc.get_ocgs() or {}
    now = got and doc.get_layer() or {}  # Some documents record the layer information empty
    on, off = ({*now.get(k, ())} for k in ("on", "off"))
    return {x: x not in off and (x in on or now.get("basestate") != "OFF") for x in got}


def mark_layers(doc):
    """Leaves a mark on turned-off layers, because moving to another document loses the on and off states and hidden content shows. True if there are layers."""
    got = layers_on(doc)
    for x, on in got.items():
        if not on:
            doc.xref_set_key(x, "YrOff", "true")
    return bool(got)


def restore_layers(doc):
    """Puts moved layers back into the layer list and turns off the marked ones among them. The existing list is left as is."""
    al = [x for x in range(1, doc.xref_length()) if _key(doc, x, "Type")[1] == "/OCG"]
    off = [x for x in al if _key(doc, x, "YrOff")[1] == "true"]
    refs = lambda xs: " ".join(f"{x} 0 R" for x in xs)
    a, s = _base(doc, doc.pdf_catalog(), "OCProperties")
    b, t = _base(doc, a, s + "D")
    have = {int(n) for n in re.findall(r"(\d+) 0 R", _value(doc, a, s + "OCGs"))}
    new = [x for x in al if x not in have]
    if not have:
        doc.xref_set_key(doc.pdf_catalog(), "OCProperties", f"<</OCGs[{refs(al)}]/D<</ON[{refs([x for x in al if x not in off])}]/OFF[{refs(off)}]/Order[{refs(al)}]>>>>")
    for y, k, xs in ((a, s + "OCGs", new), (b, t + "Order", new), (b, t + "ON", [x for x in new if x not in off]), (b, t + "OFF", [x for x in new if x in off])) if have else ():
        now = _value(doc, y, k)
        if xs and (now or not k.endswith("Order")):
            doc.xref_set_key(y, k, f"[{now[1:-1]} {refs(xs)}]")
    for x in off:
        doc.xref_set_key(x, "YrOff", "null")


def clean_text(s):
    """Replaces characters, from PDFs with broken character information, that cannot be saved to a file."""
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "\ufffd", s)


_ALL_TEXT = fitz.TEXT_PRESERVE_WHITESPACE | fitz.TEXT_CID_FOR_UNKNOWN_UNICODE  # Also read characters that are cropped off and invisible


def _written(page, flags=_ALL_TEXT):
    """Lines written on the page. For vertical writing lines the engine fits each character's rectangle and position to where the next character starts, so they are
    moved to where the character was drawn."""
    read = lambda clip=None: [ln for b in page.get_text("rawdict", flags=flags, clip=clip)["blocks"] for ln in b.get("lines", ())]
    out = read()
    if not any(ln["wmode"] for ln in out):
        return _lower(page, out)
    out, at, paper = read(fitz.INFINITE_RECT()), {}, page.rect * page.derotation_matrix  # A character straddling the paper edge is missing because the next character's position is off the paper
    for s in page.get_texttrace():
        for c in s["chars"] if s["wmode"] else ():
            at.setdefault(chr(c[0]), []).append(c[2])
    for ln in out:
        x, y = ln["dir"]
        for s in ln["spans"]:
            for c in s["chars"] if ln["wmode"] else ():
                ox, oy = c["origin"]
                near = [(ox - px) * x + (oy - py) * y for px, py in at.get(c["c"], ()) if abs((ox - px) * y - (oy - py) * x) < .1]
                k = min((v for v in near if v > .01), default=s["size"])  # Distance from where a character was drawn to the next character
                low = k - s["size"] * .12  # The bottom of a character reaches slightly below the baseline
                c["origin"], c["bbox"] = (ox - x * k, oy - y * k), tuple(fitz.Rect(c["bbox"]) - (x * low, y * low) * 2)
            s["chars"] = [c for c in s["chars"] if fitz.Rect(c["bbox"]).intersects(paper)]
    return _lower(page, out)


TALL = 1.6  # A font whose recorded glyph height exceeds this multiple of the size is taken to overstate the real shapes


def _lower(page, lines):
    """When the height recorded in the font is about twice the real glyphs, trim character boxes to the height that has shape. Otherwise selecting or covering one line
    also catches the untouched lines above and below."""
    tall = [(ln["dir"], s) for ln in lines if not ln["wmode"] and min(map(abs, ln["dir"])) < .02 for s in ln["spans"] if s["ascender"] - s["descender"] > TALL]
    if not tall:
        return lines
    seen = _starts(page, [fitz.Rect(-1e6, -1e6, 1e6, 1e6)])
    for (x, y), s in tall:
        up, low = s["size"] * .75, s["size"] * .15  # Distance from the baseline to the top and bottom of the glyphs
        for ox, oy in (c["origin"] for c in s["chars"]):
            for ink in (ink for ink, _ in seen((ox, oy)) if not ink.is_empty):
                ends = [(p.x - ox) * y - (p.y - oy) * x for p in (ink.tl, ink.br)]
                up, low = max(up, *ends), max(low, *(-e for e in ends))
        for c in s["chars"]:
            r, (ox, oy) = fitz.Rect(c["bbox"]), c["origin"]
            band = fitz.Rect(ox + y * up, oy - x * up, ox - y * low, oy + x * low).normalize()
            new = r & (fitz.Rect(r.x0, band.y0, r.x1, band.y1) if abs(x) > abs(y) else fitz.Rect(band.x0, r.y0, band.x1, r.y1))
            if not new.is_empty:
                c["bbox"] = tuple(new)
    return lines


def page_lines(page, but=None):
    """List of characters per line, with positions converted to screen coordinates. Lines are split and joined in coordinates rotated so text runs rightward. With but,
    characters in but.lost are left out."""
    m = page.rotation_matrix
    out = []
    for ln in _written(page):
        cs = []
        for s in ln["spans"]:
            for c in s["chars"]:
                if but and but.lost(c["bbox"], c["origin"]):
                    continue
                cs.append({"c": clean_text(c["c"]), "r": fitz.Rect(c["bbox"]), "o": fitz.Point(c["origin"]),
                           "font": s["font"], "size": s["size"], "color": "#%06x" % s["color"],
                           "flags": s["flags"], "dir": ln["dir"], "made": c.get("synthetic", False), "seen": bool(s["char_flags"] & 48)})
        if cs:
            _move(cs, _level(ln["dir"]))
            out.append(_tidy(cs) if _straight(cs) else cs)
    wall = _walls(page)
    out = _order(page, _join(_open(_cells(out, wall)), wall))
    for cs in out:
        _move(cs, ~_level(cs[0]["dir"]) * m)
    return out


def _move(cs, m):
    if m != fitz.Matrix(1, 1):
        for c in cs:
            c["r"], c["o"] = c["r"] * m, c["o"] * m


def _level(d):
    """Transform that rotates direction d of a straight horizontal or vertical line to point right. Slanted lines are not rotated."""
    c, s = round(d[0]), round(d[1])
    return fitz.Matrix(c, -s, s, c, 0, 0) if abs(d[0] - c) + abs(d[1] - s) < .01 else fitz.Matrix(1, 1)


def _straight(cs, o=None):
    """Whether the line is written straight, horizontally or vertically. With o, also check that the direction matches."""
    d = cs[0]["dir"]
    return max(abs(d[0]), abs(d[1])) > .99 and (o is None or abs(d[0] - o[0]["dir"][0]) + abs(d[1] - o[0]["dir"][1]) < .02)


def spacing(cs):
    """Spacing added or removed between neighbouring characters. Takes the median, ignoring gaps around spaces and between
    the dots of a leader."""
    v = sorted(b["r"].x0 - a["r"].x1 for a, b in zip(cs, cs[1:]) if not a["c"].isspace() and not b["c"].isspace() and (a["c"] != b["c"] or a["c"].isalnum()))
    return v[len(v) // 2] if v else 0


def _glue(left, right):
    """Join two pieces, inserting a space if there is a gap."""
    a, b, size = left[-1], right[0], max(left[-1]["size"], 1)
    gap, r = b["r"].x0 - a["r"].x1, a["r"]
    if gap <= .18 * size or a["c"].isspace() or b["c"].isspace():
        return left + right
    return left + [{**a, "c": " ", "r": fitz.Rect(r.x1, r.y0, r.x1 + gap, r.y1), "o": fitz.Point(r.x1, a["o"].y), "made": True}] + right


def _tidy(cs):
    """After the last line of a page is edited, the engine reads the edited characters as a continuation of that line's end. If they do not overlap when laid out left to
    right, reorder them that way."""
    if all(a["o"].x <= b["o"].x for a, b in zip(cs, cs[1:])):
        return cs
    real = sorted((c for c in cs if not c["made"]), key=lambda c: c["o"].x)
    if real[0] is not cs[0] or any(b["r"].x0 - a["r"].x1 < -.25 * a["size"] for a, b in zip(real, real[1:])):
        return cs
    out = real[:1]
    for c in real[1:]:
        out = _glue(out, [c])
    return out


class _Bands:
    """Bucket lines by height. On pages like drawings with thousands of short texts, only nearby lines are pulled so the UI does not freeze comparing every line with
    every other."""
    TALL = 4

    def __init__(self, rows):
        """rows is [(order, line)]"""
        self.at, self.odd = {}, []  # odd holds lines whose height cannot be computed; they are always returned too
        for k, cs in rows:
            self.add(k, cs)

    def _band(self, cs):
        y = cs[0]["o"].y
        return self.at.setdefault(int(y // self.TALL), []) if math.isfinite(y) else self.odd

    def add(self, k, cs):
        self._band(cs).append((k, cs))

    def drop(self, k, cs):
        self._band(cs)[:] = [x for x in self._band(cs) if x[0] != k]

    def near(self, y, far):
        """Lines that may be within far of height y, in order."""
        if math.isfinite(y) and far < 400:
            rows = [x for b in range(int((y - far) // self.TALL), int((y + far) // self.TALL) + 1) for x in self.at.get(b, ())] + self.odd
        else:
            rows = [x for b in self.at.values() for x in b] + self.odd
        return sorted(rows, key=lambda x: x[0])


def _open(lines):
    """If a piece sits exactly in a gap in the middle of a line, split the line there. In a gap left by erasing characters for an edit, the engine inserts spaces and
    joins both sides into one line."""
    bands = _Bands(((i,), cs) for i, cs in enumerate(lines))
    for o in [cs for cs in lines if _straight(cs)]:
        x0, x1, y, size = o[0]["r"].x0, o[-1]["r"].x1, o[0]["o"].y, max(o[0]["size"], 1)
        for i, cs in bands.near(y, size * .15):
            if abs(cs[0]["o"].y - y) > size * .15 or not cs[0]["r"].x0 < x0 < x1 < cs[-1]["r"].x1 or not _straight(cs, o):
                continue
            left, right = [], []
            for c in cs:
                (left if c["r"].x0 + c["r"].x1 < x0 + x1 else right).append(c)
            while left and left[-1]["made"]:
                left.pop()
            while right and right[0]["made"]:
                right.pop(0)
            if left and right:
                a, b = left[-1]["r"].x1, right[0]["r"].x0
                if a - .25 * size < x0 and x1 < b + .25 * size and b - a > spacing(max(left, right, key=len)) + (x1 - x0) * .4:  # Measure letter spacing without the gap being examined
                    bands.drop(i, cs)
                    bands.add((*i, 0), left)  # Keep the split lines side by side at their original position
                    bands.add((*i, 1), right)
                    break
    return [cs for _, cs in bands.near(math.inf, 0)]


def _walls(page):
    """Function that tells whether there is a vertical rule between two x coordinates at that height, seen in the direction of line cs. Rules are read once, on first
    need, and pages with too many lines, like drawings, are skipped."""
    got, turned = [], {}

    def between(cs, y, a, b):
        if not got:
            got.append([(fitz.Rect(k[1], k[2]).normalize() if k[0] == "l" else fitz.Rect(k[1]), k[0] == "re" and "s" in g["type"])
                        for g in (page.get_drawings() if len(page.read_contents() or b"") < 400_000 else ()) for k in g["items"] if k[0] in ("l", "re")])
        m = _level(cs[0]["dir"])
        if tuple(m) not in turned:
            rs = [(r * m, boxed) for r, boxed in got[0]]
            turned[tuple(m)] = [(x, r.y0, r.y1) for r, boxed in rs if r.height > 6 for x in ([r.x0] if r.width < 2 else [r.x0, r.x1] if boxed else [])]
        return any(a - .5 < x < b + .5 and y0 <= y <= y1 for x, y0, y1 in turned[tuple(m)])
    return between


def _cells(lines, wall):
    """Split narrow table cells that the engine read as one line at the vertical rules."""
    out = []
    for cs in lines:
        at = 0
        for i, j in (itertools.pairwise(k for k, c in enumerate(cs) if not c["made"])) if _straight(cs) else ():
            a, b = cs[i], cs[j]
            gap = b["r"].x0 - a["r"].x1
            if gap > .07 * max(a["size"], 1) and not a["c"].isspace() and not b["c"].isspace() and wall(cs, a["o"].y - a["size"] * .3, a["r"].x1, b["r"].x0):
                out.append(cs[at:i + 1])
                at = j
        out.append(cs[at:])
    return out


def _join(lines, wall):
    """Merge directly adjoining pieces at the same height into one line, nearest first, because edited characters are stored separately at the end of the file. A
    vertical table rule between them (wall) means different cells."""
    done, out, bands = set(), [], _Bands(enumerate(lines))
    for i, cs in enumerate(lines):
        if i in done:
            continue
        while _straight(cs):
            size, best = max(cs[-1]["size"], 1), None
            for j, o in bands.near(cs[-1]["o"].y, size * .15):
                if j <= i or j in done or abs(o[0]["o"].y - cs[-1]["o"].y) > size * .15 or not _straight(o, cs):
                    continue
                for left, right in ((cs, o), (o, cs)):
                    gap = right[0]["r"].x0 - left[-1]["r"].x1
                    if -.25 * size < gap < .6 * size and (best is None or abs(gap) < abs(best[0])) and not (gap > .07 * size and wall(cs, left[-1]["o"].y - size * .3, left[-1]["r"].x1, right[0]["r"].x0)):
                        best = gap, j, left, right
            if best is None:
                break
            cs = _glue(*best[2:])
            done.add(best[1])
        out.append(cs)
    return out


def place(lines, p, slack=1):
    """Index of the line starting closest to the point. If several are overprinted, the last one."""
    far, i = min(((abs(cs[0]["o"] - p), -i) for i, cs in enumerate(lines)), default=(slack, 0))
    return -i if far < slack else None


def kept(page):
    """[right edge of the page content, x and y of line 1, x and y of line 2, ...] recorded on the page"""
    return _nums(page.parent.xref_get_key(page.xref, "YrOrder")[1])


def _order(page, lines):
    """Restore the original order of edited lines stored at the end of the file. Stored positions alone cannot give the order in two-column documents and tables, so the
    order of all lines is recorded when editing."""
    v = kept(page)[1:]
    if not v:
        return lines
    rows, out, last = {}, [], -1
    for turn in {tuple(_level(cs[0]["dir"])) for cs in lines}:
        at = rows[turn] = {}
        for n, p in enumerate(zip(v[::2], v[1::2])):
            x, y = fitz.Point(p) * fitz.Matrix(*turn)
            at.setdefault(round(y), []).append((x, y, n))
    for cs in lines:
        o, at = cs[0]["o"], rows[tuple(_level(cs[0]["dir"]))]  # A line whose start was covered is the one that began just to the left at the same height
        near = [(abs(o.x - x), n) for j in (-1, 0, 1) for x, y, n in at.get(round(o.y) + j, ()) if abs(y - o.y) < .5 and x < o.x + .5]
        k = min(near)[1] if near else None
        if k is None or k >= last:
            out.append((k, cs))
            last = last if k is None else k
            continue
        top = next(i for i, (n, _) in enumerate(out) if n is not None and n > k)  # If a later-ordered line came first, this is an edited line; insert it next to the nearest remaining line
        low = next((i for i in range(top - 1, -1, -1) if out[i][0] is not None), None)
        out.insert(top if low is None or out[top][0] - k < k - out[low][0] else low + 1, (k, cs))
    return [cs for _, cs in out]


def keep_order(page, lines, edge):
    """Record the line order and the right edge of the page content. Later erasing or covering other lines leaves the rest read in this order."""
    page.parent.xref_set_key(page.xref, "YrOrder", "[%s]" % " ".join(f"{n:.2f}" for n in (edge, *(v for cs in lines for v in cs[0]["o"]))))


def bring_order(d, i, o, n):
    """Carry the line order over when page n of another document o is moved to position i of d."""
    kind, v = _key(o, o.page_xref(n), "YrOrder")
    if kind == "array":
        d.xref_set_key(d.page_xref(i), "YrOrder", v)


def _turn_order(page):
    """Before removing rotation, move the recorded line positions to the visible orientation. The right edge is measured again at the next edit."""
    v = kept(page)[1:]
    if v:
        page.parent.xref_set_key(page.xref, "YrOrder", "[0 %s]" % " ".join("%.2f %.2f" % tuple(fitz.Point(p) * page.rotation_matrix) for p in zip(v[::2], v[1::2])))


_PAREN = rb"\((?:\\.|[^\\()]|\((?:\\.|[^\\()]|\((?:\\.|[^\\()])*\))*\))*\)"  # Strings with parentheses nested up to twice
_TALK = re.compile(_PAREN + rb"|%[^\r\n]*", re.S)
_ACTUAL = re.compile(rb"/(?:ActualText|Alt|E)\s*(?:<[0-9A-Fa-f\s]*>|" + _PAREN + rb")", re.S)
_COPIES = ("ActualText", "Alt", "E")


def _base(doc, x, key):
    """(number, "") if key of x points to another object, (x, key + "/") if written inline."""
    kind, v = _key(doc, x, key)
    return (int(v.split()[0]), "") if kind == "xref" else (x, key + "/")


def _drop_named(doc, x):
    """Delete alternate description text written inside the Resources/Properties of a page or form."""
    a, s = _base(doc, x, "Resources")
    b, t = _base(doc, a, s + "Properties")
    text = doc.xref_object(b, compressed=True) if not t else _key(doc, b, t[:-1])[1]
    for name in set(re.findall(r"/([^\s/<>\[\]()]+)\s*<<", text or "")):
        for k in ("Alt", "E"):
            if _key(doc, b, f"{t}{name}/{k}")[0] not in ("null", "xref"):
                doc.xref_set_key(b, f"{t}{name}/{k}", "null")


def _copies(doc):
    """Copies of text in the document structure: [(number, key, text without spaces)]. Marks called from the page content use the same names, but only structure elements
    have a type (S)."""
    if not hasattr(doc, "_copied"):
        doc._copied = []
        for x in range(1, doc.xref_length()):
            try:
                s = doc.xref_object(x, compressed=True)
                doc._copied += [(x, k, "".join(v.split())) for k in _COPIES if f"/{k}" in s for kind, v in [doc.xref_get_key(x, k)] if kind == "string" and _key(doc, x, "S")[0] != "null"]
            except BAD:
                continue
    return doc._copied


def _own_shadow(page):
    """Make content, forms and marks holding copies of text info (ActualText, Alt, E) private to this page. Changing ones shared with other pages would also change the
    text copied there."""
    from .lines import Cutter
    doc, one, made = page.parent, Cutter(page, []), {}
    m, at = fitz.mupdf, one.at
    items = lambda o: [(m.pdf_to_name(m.pdf_dict_get_key(o, i)), m.pdf_dict_get_val(o, i)) for i in range(m.pdf_dict_len(o))]

    def inside(res, chain):
        """What to replace in resource list res. {(type, name): new object}"""
        new = {("Properties", k): _deep(v) for k, v in items(at(res, "Properties")) if any(m.pdf_is_string(at(v, c)) for c in _COPIES)}
        for k, v in items(at(res, "XObject")):
            if m.pdf_is_stream(v) and m.pdf_to_name(at(v, "Subtype")) == "Form" and (x := form(v, chain)):
                new["XObject", k] = m.pdf_new_indirect(one.pdf, x, 0)
        return new

    def form(o, chain):
        """Number of a newly made form, if form o or a form it calls holds a copy."""
        x = m.pdf_to_num(o)
        if x not in made and x not in chain and len(chain) < 60:
            raw, new = stream(doc, x), inside(at(o, "Resources"), (*chain, x))
            made[x] = one._new(raw, x) if new or _ACTUAL.search(raw) else 0
            one._attach(made[x], at(o, "Resources"), new)
        return made.get(x, 0)
    res, xs = at(m.pdf_load_object(one.pdf, _holder(doc, page.xref, "Resources")), "Resources"), contents(page)
    one._attach(page.xref, res, inside(res, ()))
    mine = {x: one._new(raw) for x in dict.fromkeys(xs) for raw in [stream(doc, x)] if _ACTUAL.search(raw)}
    if mine:
        doc.xref_set_key(page.xref, "Contents", "[" + " ".join(f"{mine.get(x, x)} 0 R" for x in xs) + "]")


def _drop_shadow_near(page, rects):
    """Remove only the ActualText of characters in rects. Temporarily giving each span a different character and reading it back shows which span is there."""
    _own_shadow(page)
    for _ in range(9):  # Nested spans show up one at a time from the outermost
        if not _drop_shadow_once(page, rects):
            break
    doc = page.parent
    if _copies(doc):  # Positions of entries in the document structure are unknown, so delete only those containing the edited line's text
        row = ["".join(c["c"] for c in cs if not c["c"].isspace()) for cs in page_lines(page) if any(r.intersects(c["r"]) for c in cs for r in rects)]
        for x, k, v in _copies(doc):
            if v and any(v in s or s in v for s in row if s):
                doc.xref_set_key(x, k, "null")


def drop_shadow_beyond(page, see, everywhere=True):
    """Keep only the invisible but copyable text info (ActualText) that contains no characters outside rectangle see; delete the rest and all alternate text (Alt).
    Instead of see, something that picks the characters to erase, like letters.Edge, may be passed. Unless everywhere, entries in the document structure are left
    alone."""
    from .letters import Edge
    doc, edge = page.parent, see if hasattr(see, "lost") else Edge(page, see)
    _own_shadow(page)
    for x in contents(page) + forms(page):
        raw = stream(doc, x)
        new = _ACTUAL.sub(lambda g: g[0] if g[0].startswith(b"/ActualText") else b"", raw)
        if new != raw:
            doc.update_stream(x, new)
    for x in {page.xref, *forms(page)}:
        _drop_named(doc, x)
    _drop_shadow_once(page, (), edge)
    if everywhere:
        for x, k, _ in _copies(doc):
            doc.xref_set_key(x, k, "null")
        doc._copied = []


def _drop_shadow_once(page, rects, see=None):
    """True if something was deleted. With see, deletes entries that contain characters outside see, or no characters, instead of using rects."""
    doc, m, n = page.parent, fitz.mupdf, 0
    raws = {x: raw for x in contents(page) + forms(page) for raw in [stream(doc, x)] if b"/ActualText" in raw}
    pdf, at, named = m.pdf_document_from_fz_document(doc), m.pdf_dict_gets, {}
    for x in [_holder(doc, page.xref, "Resources"), *forms(page)]:
        props = at(at(m.pdf_load_object(pdf, x), "Resources"), "Properties")
        for i in range(m.pdf_dict_len(props)):
            one = m.pdf_dict_get_val(props, i)
            if m.pdf_is_string(at(one, "ActualText")):
                named[m.pdf_to_num(one) or (x, i)] = one, at(one, "ActualText")

    def each(fn):
        """Write the text returned by fn(order) for each span. None keeps the original text, an empty string removes it."""
        nonlocal n
        n = 0

        def put(g):
            nonlocal n
            n += 1
            new = fn(n) if g[0].startswith(b"/ActualText") else "" if see else None
            return g[0] if new is None else b"/ActualText<FEFF%s>" % new.encode("utf-16-be").hex().encode() if new else b""
        for x, raw in raws.items():
            doc.update_stream(x, _ACTUAL.sub(put, raw))
        for one, was in named.values():
            n += 1
            new = fn(n)
            if new:
                m.pdf_dict_put_text_string(one, m.pdf_new_name("ActualText"), new)
            elif new is None:
                m.pdf_dict_puts(one, "ActualText", was)
            else:
                m.pdf_dict_dels(one, "ActualText")
    if raws or named:
        size, full = {}, True
        while full:  # If there are too few recorded characters, the span for later ones is unknown, so write a longer run
            each(lambda n: chr(0xE000 + n % 6400) * size.get(n % 6400, 300))
            cs = [c for ln in _written(page, fitz.TEXTFLAGS_RAWDICT & ~fitz.TEXT_PRESERVE_IMAGES) for s in ln["spans"] for c in s["chars"] if "\ue000" <= c["c"] <= "\uf8ff"]
            count = Counter(ord(c["c"]) - 0xE000 for c in cs if not fitz.Rect(c["bbox"]).is_empty)
            full = [k for k, v in count.items() if v > size.get(k, 300) / 2]
            size.update({k: size.get(k, 300) * 8 for k in full})
        spots, turn = {}, page.derotation_matrix
        for c in cs:
            if fitz.Rect(c["bbox"]).is_empty:  # A glyph recorded with zero width, or one left over after filling the spans
                spots.setdefault(tuple(round(v) for v in c["origin"]), []).append(c)
        close = [fitz.Rect(x - 4, y - 4, x + 4, y + 4) for x, y in spots if see or any(r.x0 - 30 < x < r.x1 + 30 and r.y0 - 30 < y < r.y1 + 30 for r in rects)]
        if len(close) > 50:
            close = [fitz.Rect(min(r.x0 for r in close), min(r.y0 for r in close), max(r.x1 for r in close), max(r.y1 for r in close))]
        for ink, _, o, adv, _ in _inks(page, [r * page.rotation_matrix for r in close]) if close else ():
            if adv < .001 and not ink.is_empty:
                o = fitz.Point(o) * turn
                for c in (c for i in (-1, 0, 1) for j in (-1, 0, 1) for c in spots.get((round(o.x) + i, round(o.y) + j), ())):
                    if abs(c["origin"][0] - o.x) + abs(c["origin"][1] - o.y) < .3:
                        c["bbox"] = tuple(ink * turn)
        if see:
            here = [(ord(c["c"]) - 0xE000, see.lost(c["bbox"], c["origin"])) for c in cs if not fitz.Rect(c["bbox"]).is_empty]
            stay = {k for k, out in here if not out} - {k for k, out in here if out}
            each(lambda n: None if n % 6400 in stay else "")
            return False
        hit = {ord(c["c"]) - 0xE000 for c in cs if any(r.intersects(c["bbox"]) for r in rects)}
        each(lambda n: "" if n % 6400 in hit else None)
        return bool(hit)
    return False


def _key(doc, x, key):
    """xref_get_key that does not stop on a broken object."""
    try:
        return doc.xref_get_key(x, key)
    except BAD:
        return "null", "null"


def _refs(doc, x, key):
    return [int(n) for n in re.findall(r"(\d+) 0 R", _key(doc, x, key)[1] or "") if 0 < int(n) < doc.xref_length()]


def _drop_deep(o, key):
    """Remove key from object o and from dictionaries written directly inside it."""
    m = fitz.mupdf
    table = m.pdf_is_dict(o)
    if table:
        m.pdf_dict_dels(o, key)
    for i in range(m.pdf_dict_len(o) if table else m.pdf_array_len(o) if m.pdf_is_array(o) else 0):
        v = m.pdf_dict_get_val(o, i) if table else m.pdf_array_get(o, i)
        if not m.pdf_is_indirect(v) and (m.pdf_is_dict(v) or m.pdf_is_array(v)):
            _drop_deep(v, key)


def _untag(doc, pages):
    """Delete only the description text on document structure (tag) entries for pages. Text at higher levels may also hold that page's content, so it is deleted too."""
    m = fitz.mupdf
    pdf, todo, seen = m.pdf_document_from_fz_document(doc), [], set()
    for x in range(1, doc.xref_length()):
        s = _object(doc, x)
        if "/S/" in s and "/P " in s and {int(n) for n in re.findall(r"/Pg (\d+) 0 R", s)} & pages:
            todo.append(x)
    while todo:
        x = todo.pop()
        if x not in seen:
            seen.add(x)
            todo += _refs(doc, x, "P")
            for k in ("Alt", "ActualText", "E", "T"):
                _drop_deep(m.pdf_load_object(pdf, x), k)


def drop_private_data(doc, only=None):
    """Delete information holding copies of page content, such as Illustrator source, page thumbnails, placed image info and alternate text. With only, just for those
    pages."""
    cat, m = doc.pdf_catalog(), fitz.mupdf
    pdf = m.pdf_document_from_fz_document(doc)
    pages = {doc.page_xref(n) for n in only or ()}
    if only is None:
        for k in ("StructTreeRoot", "MarkInfo"):
            doc.xref_set_key(cat, k, "null")
    else:
        _untag(doc, pages)
    for x in range(1, doc.xref_length()) if only is None else pages.union(*(painted(doc, x) for x in pages)):
        try:
            s = doc.xref_object(x, compressed=True)
            for k in ("PieceInfo", "Thumb", *(["Metadata"] if x != cat else [])):  # Document-wide information is recorded in the catalog
                if f"/{k}" in s:
                    _drop_deep(m.pdf_load_object(pdf, x), k)
        except BAD:
            continue
    xml = doc.get_xml_metadata()
    if "GImg:" in xml and (only is None or 0 in only):  # Illustrator also puts a preview of the first page into the document info
        new = re.sub(r"<(\w+):Thumbnails\b[^>]*(?<!/)>.*?</\1:Thumbnails>", "", xml, flags=re.S)
        doc.del_xml_metadata() if "GImg:image" in new else doc.set_xml_metadata(new)


def forget_fields(doc):
    """Delete values left on entries whose fields were all erased, and the other copy of the form values (XFA)."""
    for x in range(1, doc.xref_length()):
        if _key(doc, x, "Kids")[1].replace(" ", "") == "[]" and _key(doc, x, "T")[0] != "null":
            for k in ("V", "DV", "RV", "Opt", "I", "TI"):
                doc.xref_set_key(x, k, "null")
    a, s = _base(doc, doc.pdf_catalog(), "AcroForm")
    if _key(doc, a, s + "XFA")[0] != "null":
        doc.xref_set_key(a, s + "XFA", "null")


def forget_pages(doc, gone):
    """Keep removed pages from staying in the file. gone is the xrefs of removed pages. They are not deleted on save if the structure info or field list points to
    them."""
    if not gone:
        return
    cat = doc.pdf_catalog()
    for k in ("StructTreeRoot", "MarkInfo"):
        doc.xref_set_key(cat, k, "null")
    notes = lambda x: {int(n) for n in re.findall(r"(\d+) 0 R", _value(doc, x, "Annots"))}
    dead = {a for x in gone for a in notes(x) if _key(doc, a, "Subtype")[0] != "null"}
    dead -= {a for n in range(len(doc)) for a in notes(doc.page_xref(n))} if dead else set()  # Fields also used by remaining pages

    def empty(x, depth=0):
        if x in dead:
            return True
        kids = _refs(doc, x, "Kids") if depth < 20 else []
        left = [k for k in kids if not empty(k, depth + 1)]
        if kids and not left:
            dead.add(x)
            return True
        if len(left) < len(kids):  # Among fields sharing a value, those that were on removed pages
            doc.xref_set_key(x, "Kids", "[" + " ".join(f"{k} 0 R" for k in left) + "]")
        return False
    kind, form = doc.xref_get_key(cat, "AcroForm")
    if kind != "null":
        a, s = _base(doc, cat, "AcroForm")
        if _key(doc, a, s + "XFA")[0] != "null":  # The other copy of the form values; it also holds values entered on removed pages
            doc.xref_set_key(a, s + "XFA", "null")
        text = doc.xref_get_key(int(form.split()[0]), "Fields")[1] if kind == "xref" else doc.xref_get_key(cat, "AcroForm/Fields")[1]
        fields = [int(n) for n in re.findall(r"(\d+) 0 R", text or "")]
        keep = " ".join(f"{f} 0 R" for f in fields if not empty(f))
        if kind == "xref":
            doc.xref_set_key(int(form.split()[0]), "Fields", f"[{keep}]")
        else:
            doc.xref_set_key(cat, "AcroForm/Fields", f"[{keep}]")
    for x in dead | set(gone):
        doc.update_object(x, "<<>>")


_SECRET = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+|\d(?:[-.)~]?\d){6,}")  # Email addresses and numbers of seven or more digits


def secrets_in(words):
    """Email addresses and numbers such as phone or resident registration numbers in covered or erased text."""
    return {x for w in words for x in _SECRET.findall(w)}


def _spelled(h):
    """Characters written in hexadecimal in the mapping table."""
    h = re.sub(r"[^0-9A-Fa-f]", "", h)
    try:
        return set(bytes.fromhex(h).decode("utf-16-be"))
    except ValueError:
        return set()


def _raw(s):
    """Convert one PDF string to bytes. It may be written in parentheses or in hexadecimal."""
    if s[:1] == b"<":
        h = re.sub(rb"[^0-9A-Fa-f]", b"", s)
        return bytes.fromhex((h + b"0" * (len(h) % 2)).decode())
    code = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f"}
    return re.sub(rb"\\([0-7]{1,3}|\r\n|.)", lambda m: bytes([int(m[1], 8) & 255]) if m[1][0] in b"01234567" else code.get(m[1], b"" if m[1][0] in b"\r\n" else m[1]), s[1:-1], flags=re.S)


def _readings(s):
    """Text meant by one PDF string in an object. A string with no declared encoding is returned in every readable way."""
    raw = _raw(s.encode("latin-1") if max(s) < "\u0100" else s.encode("utf-8"))
    for mark, name in ((b"\xfe\xff", "utf-16-be"), (b"\xff\xfe", "utf-16-le"), (b"\xef\xbb\xbf", "utf-8")):
        if raw.startswith(mark):
            return [raw[len(mark):].decode(name, "replace")]
    out = []
    for name in ("utf-8", "cp949", "latin-1"):
        with suppress(UnicodeDecodeError):
            out.append(raw.decode(name))
    return list(dict.fromkeys(out))


def _read_string(s):
    """Convert one PDF string in an object to text."""
    return _readings(s)[0]


_STRING = re.compile(r"\((?:\\.|[^\\()]|\((?:\\.|[^\\()])*\))*\)|(?<!<)<[0-9A-Fa-f\s]*>", re.S)
_APART = re.compile(r"[\s:：,，;()\[\]{}<>/|\"'“”‘’]+")
_WORD = re.compile(_APART.pattern.replace("[", "[^", 1))
_DAY = re.compile(r"(?:(?:19|20)\d\d(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]))+")  # Dates written without separators look like eight-digit numbers


def _numbers(t):
    """Numbers and email addresses in text t, excluding dates."""
    return [g for g in _SECRET.finditer(t) if not _DAY.fullmatch(re.sub(r"\D", "", g[0]))]


def _xml_words(xml, joined=False):
    """Text and attribute values in XML. With joined, text split by differing formatting is also read as one line."""
    from xml.etree import ElementTree
    try:
        root = ElementTree.fromstring(xml)
    except (ElementTree.ParseError, ValueError):  # Malformed XML
        text = xml.decode("utf-8", "replace")
        if "<" not in text:
            return [html.unescape(text)]
        return [html.unescape(v) for v in re.findall(r">([^<>]+)<", text) + re.findall(r"=[\"']([^\"'<>]+)[\"']", text)]
    return ["".join(root.itertext())] if joined else [v for e in root.iter() for v in (e.text, e.tail, *e.attrib.values()) if v and v.strip()]


def _strings(o, said, key=""):
    """For each string written directly in object o: (outermost name that refers to it, text as written). said is the strings written in o."""
    m = fitz.mupdf
    for i in range(m.pdf_dict_len(o) or m.pdf_array_len(o)):
        k, v = (m.pdf_to_name(m.pdf_dict_get_key(o, i)), m.pdf_dict_get_val(o, i)) if m.pdf_is_dict(o) else ("", m.pdf_array_get(o, i))
        if m.pdf_is_string(v) and not m.pdf_is_indirect(v):
            yield key or k, next(said)
        elif not m.pdf_is_indirect(v):
            yield from _strings(v, said, key or k)


def _on_pages(doc):
    """Text of all visible notes and fields on the pages joined, and the numbers of the objects making up hidden notes and fields."""
    m, said, shown, dark = fitz.mupdf, [], set(), set()
    pdf = m.pdf_document_from_fz_document(doc)
    for n in range(len(doc)):
        for a in map(int, re.findall(r"(\d+) 0 R", _value(doc, doc.page_xref(n), "Annots"))):
            kind, hidden, x = _key(doc, a, "Subtype")[1], _flags(doc, a) & 34, a
            keys = ("V", "RV", "Opt", "MK") if kind == "/Widget" else () if kind in ("/Link", "/Popup") else ("Contents", "RC", "T", "Subj")
            for _ in range(50):  # The value may be written on a parent level grouping the fields
                (dark if hidden else shown).add(x)
                far = [(k, y) for k in keys for y in _refs(doc, x, k) if not hidden and _key(doc, x, k)[0] == "xref"]  # Text stored separately
                got = [] if hidden else [*_strings(m.pdf_load_object(pdf, x), iter(_STRING.findall(_object(doc, x)))), *((k, g) for k, y in far for g in _STRING.findall(_object(doc, y)))]
                said += [w for k, g in got if k in keys for t in _readings(g) for w in (_rich(t) if k in ("RC", "RV") else [t])]
                said += [w for _, y in far if _is_stream(doc, y) for w in _xml_words(stream(doc, y), True)]
                up = _refs(doc, x, "Parent") if kind == "/Widget" else ()
                if not up:
                    break
                x = up[0]
    return "\n".join(said), dark - shown


def _rich(t):
    """Text t, which includes formatting, joined without the formatting."""
    return _xml_words(re.sub(r"^\s*<\?xml[^>]*\?>", "", t).encode(), True)


class _Told:
    """Find whether covered, erased or cropped-off text is also written in other text.

    words is the covered text joined without spaces; up to two characters it matches only when identical. gone is the removed lines with spaces intact; only lines
    and words no longer visible in the page content are searched.
    halves is fragments where only part of a longer word was removed, cut says whether the text was cropped off, and notes is the text visible in notes and fields.
    """

    def __init__(self, doc, words, gone, halves, cut, notes):
        self.doc, self.halves, self.cut, self.notes, self.shown, self.known = doc, halves, cut, notes, [], {}
        lines = {w for w in gone if w.strip()}
        self.words = {w for w in words if w}
        self.lines = {"".join(s.split()) for s in lines}
        self.parts = {w for s in lines for w in _APART.split(s) if len(w) > 1 and not re.fullmatch(r"\W+|\d{1,3}", w)}
        self.nums = {}
        for w in secrets_in(self.words) | secrets_in(lines) | {w for w in self.words if _SECRET.fullmatch(w)}:  # If 'Phone: 010-...' was covered, also erase it where only the number is written
            self.nums[w if "@" in w else self.flat(w)] = w
        self.every = self.parts | {w for w in self.words | self.lines if len(w) > 2}

    @staticmethod
    def flat(s):
        return re.sub(r"[-.)~\s]", "", s)

    def _whole(self, w):
        """Whether it is a short Latin word or number easily confused with part of another, like INC in INCOME. Such words are matched only when standing alone."""
        return len(w) < 5 and w.isascii() and w.isalnum() and w not in self.halves

    @staticmethod
    def _alone(w):
        return r"(?<![A-Za-z0-9])" + r"\s*".join(w) + r"(?![A-Za-z0-9])"

    def seen(self, w, notes=False):
        """Whether the word is still visible on a page. With notes, also check text in notes and fields. Text is read once, when needed."""
        if not self.shown:
            page = "\n".join(p.get_text() for p in self.doc)
            self.shown = [(t, "".join(t.split()), self.flat(t)) for t in (page, f"{page}\n{self.notes}")]
        if (w, notes) not in self.known:
            text, joined, _ = self.shown[notes]
            self.known[w, notes] = bool(re.search(self._alone(w), text)) if self._whole(w) else w in joined
        return self.known[w, notes]

    def find(self, t, loud=False):
        """(start, end) of matches in text t. Words still visible on a page, note or field are not matched. Numbers and email addresses that were even partly covered are
    matched if they remain only in notes and fields. With loud, covered words are matched even if still visible."""
        at = [i for i, c in enumerate(t) if not c.isspace()]
        s, every = "".join(t[i] for i in at), [(0, len(t))]
        if not s or re.fullmatch(r"D:\d{4}[\d+\-'Z]*", s):
            return []
        if s in self.words and (loud or not self.seen(s, True)) or 1 < len(s) < 200 and any(s in w for w in self.lines) and not self.seen(s, not loud):
            return every
        out, secret = [], [g.span() for g in _numbers(t) if self.halves and not self.seen(g[0])]  # secret is numbers not fully visible on the pages

        def look(w, s=s, at=at):
            k = s.find(w)
            while k >= 0:
                yield at[k], at[k + len(w) - 1] + 1
                k = s.find(w, k + 1)
        for w in self.every:
            if w not in s:
                continue
            if not (loud and w in self.words and len(w) > 2) and self.seen(w, not loud):
                if w in self.halves and not self.seen(w):
                    out += [(a, b) for a, b in look(w) if any(c <= a and b <= d for c, d in secret)]
            elif len(w) == 2:
                out += [g.span() for g in _WORD.finditer(t) if g[0] == w]
            elif self._whole(w):
                out += [g.span() for g in re.finditer(self._alone(w), t)]
            else:
                out += look(w)
        near = [i for i in at if t[i] not in "-.)~"]
        flat = "".join(t[i] for i in near)
        for n, w in self.nums.items():
            text, day = (s, at) if "@" in n else (flat, near), bool(_DAY.fullmatch(n))
            notes = day and not loud  # Dates, like ordinary words, are kept if visible in notes or fields
            if n in text[0] and (loud and not self.cut and not day or not self.seen(w, notes) and n not in self.shown[notes][2]):
                out += look(n, *text)
        return out

    def veil(self, t, loud):
        """Text t with only the matches replaced by (cover)."""
        out, end = "", 0
        for a, b in sorted(self.find(t, loud)):
            if b > end:
                out += t[end:a] + "(가림)" if a >= end else ""
                end = b
        out += t[end:]
        return "(가림)" if self.find(out.replace("(가림)", " "), loud) else out


_LABELS = {"Title", "Contents", "Subj", "Name", "P", "TU", "CA", "AC", "RC", "Desc", "Author", "Subject", "Keywords"}  # Text that is only read. The other strings are names that other places use for lookup
_FIXED = {"DA", "DS", "Lang", "Registry", "Ordering", "CharSet", "Panose"}  # Strings holding settings, not text
_OPENS = {"URI", "GoToR", "GoToE", "Launch", "SubmitForm", "ImportData", "JavaScript"}


def forget_words(doc, words, gone=(), halves=(), cut=False, memos=(), only=None):
    """Where covered, erased or cropped-off text is also written outside the page content, such as in bookmarks, document info, notes, links, and names of pages, layers
    and destinations, erase it there too.
    Bookmarks, document info, destination names, and hidden notes and fields lose every covered word; elsewhere words still visible on a page, note or field stay.
    With cut, the text was cropped off, so visible notes, links and field values are untouched, but the default value (DV) shown on reset is checked. memos is the
    numbers of notes written on partly cropped annotations; cropped text is erased there as in hidden notes.
    With only, just the notes and fields with those numbers are examined."""
    notes, dark = _on_pages(doc)
    dark |= {*memos}
    apart = {y for x in memos for k in ("Contents", "RC") if _key(doc, x, k)[0] == "xref" for y in _refs(doc, x, k)}  # Objects that store the note text separately
    told = _Told(doc, words, gone, halves, cut, notes)
    if not told.words and not told.lines:
        return
    m, new = fitz.mupdf, fitz.mupdf.pdf_new_text_string
    pdf, at = m.pdf_document_from_fz_document(doc), m.pdf_dict_gets
    texts = {x: _object(doc, x) for x in range(1, doc.xref_length())}
    info = _key(doc, -1, "Info")
    own = [t for g in _STRING.findall(texts.get(int(info[1].split()[0]), "") if info[0] == "xref" else "") for t in _readings(g)]  # Entries that each program writes in its own way
    xmp = [v for x in _refs(doc, doc.pdf_catalog(), "Metadata")[:1] for v in _xml_words(stream(doc, x))]
    if only is None and any(told.find(v, True) for v in [*own, *xmp, *(v for k, v in (doc.metadata or {}).items() if v and k not in ("format", "encryption"))]):
        doc.set_metadata({})
        doc.del_xml_metadata()
    names, trees = {}, False  # trees says whether a name in a name tree was changed
    taken = {t for s in texts.values() if "AC00B9BC" in s for g in _STRING.findall(s) for t in _readings(g)}  # Names changed by an earlier cover

    def alias(t):
        """Replacement for a name that others look up. The same name is always replaced the same way, with a number added so it does not collide with other names.
    Attachments keep their extension so they can be opened."""
        if t not in names:
            end = re.search(r"\.[A-Za-z][A-Za-z0-9]{1,4}$", t)
            end = end[0] if end and not told.find(end[0][1:]) else ""
            names[t] = next(v for k in itertools.count(1) for v in [f"(가림{f' {k}' if k > 1 else ''}){end}"] if v not in taken)
            taken.add(names[t])
        return names[t]

    def faces(o, depth=0):
        """Remove the appearance rendered from the value."""
        m.pdf_dict_dels(o, "AP")
        kids = at(o, "Kids")
        for i in range(m.pdf_array_len(kids) if depth < 20 else 0):
            faces(m.pdf_array_get(kids, i), depth + 1)

    def tidy(o, key, said, goal, hidden):
        """Clean object o and the dictionaries and arrays written directly inside it. key is the name referring to o, said is the strings written in o, goal says whether
    this collects destination names, and hidden whether it is a hidden note or field. True if the enclosing action must be removed too."""
        nonlocal trees
        a_dict = m.pdf_is_dict(o)
        name = lambda k: m.pdf_to_name(at(o, k)) if a_dict else ""
        kind, how, hits, drop = name("Subtype"), name("S"), [], False
        quiet = a_dict and (name("Type") in ("Font", "FontDescriptor", "OutputIntent") or not m.pdf_is_null(at(o, "ByteRange"))) or not a_dict and m.pdf_to_name(m.pdf_array_get(o, 0)) in ("Indexed", "I")
        for i in range(m.pdf_dict_len(o) if a_dict else m.pdf_array_len(o)):
            k, v = (m.pdf_to_name(m.pdf_dict_get_key(o, i)), m.pdf_dict_get_val(o, i)) if a_dict else (key, m.pdf_array_get(o, i))
            if m.pdf_is_indirect(v):
                if k in ("JS", "RC", "RV") and m.pdf_is_stream(v) and (hidden or not cut):
                    raw = stream(doc, m.pdf_to_num(v))
                    if any(told.find(t, hidden) for t in ([raw.decode("utf-8", "replace")] if k == "JS" else _xml_words(raw, True))):
                        hits.append((i, k, ""))
            elif m.pdf_is_string(v):
                ts = _readings(next(said))
                aim = k == "Dest" or k == "D" and how == "GoTo" or goal and k in ("Names", "Limits")
                if quiet or k in _FIXED or cut and not (hidden or aim or k in ("Title", "P", "DV") or k == "Name" and name("Type") == "OCG"):
                    continue
                loud = hidden or aim or k == "Title"
                for t in ts:
                    same = _rich(t) if k in ("RC", "RV") else [re.sub(r"^\w+:/*", "", w) for w in {t, urllib.parse.unquote(t), urllib.parse.unquote(t, "cp949")}] if k == "URI" else [t]
                    if any(told.find(w, loud) for w in same):
                        hits.append((i, k, t))
                        trees |= k in ("Names", "Limits")
                        break
            elif m.pdf_is_dict(v) or m.pdf_is_array(v):
                drop |= tidy(v, k, said, goal or k == "Dests", hidden) and a_dict
        if not a_dict:
            for i, k, t in hits:
                m.pdf_array_put(o, i, new(alias(t)))
            return False
        got = {k for _, k, *_ in hits}
        if how in _OPENS and (drop or got & {"URI", "F", "UF", "JS", "D"}):  # Changing only part of an address or file name would open the wrong place, so remove the action
            for k in [m.pdf_to_name(m.pdf_dict_get_key(o, i)) for i in range(m.pdf_dict_len(o))]:
                m.pdf_dict_dels(o, k)
            return False
        for _, k, t in hits:
            if k in ("RC", "RV"):
                m.pdf_dict_dels(o, k)
                got |= {"Contents"} if k == "RC" else {"V"}
            elif k == "Contents":
                m.pdf_dict_puts(o, k, new(told.veil(t, hidden)))
                m.pdf_dict_dels(o, "RC")
            else:
                label = k in _LABELS or k == "T" and kind not in ("", "Widget") or k in ("V", "DV") and m.pdf_is_null(at(o, "Opt"))
                m.pdf_dict_puts(o, k, new("(가림)" if label else alias(t)))
        if "V" in got or kind == "FreeText" and "Contents" in got:
            faces(o)
        return bool(got & {"F", "UF"})
    goals, todo = set(), [at(at(m.pdf_load_object(pdf, doc.pdf_catalog()), "Names"), "Dests")]
    while todo:  # Objects that hold destination names
        o = todo.pop()
        if m.pdf_to_num(o) not in goals:
            goals.add(m.pdf_to_num(o))
            kids = at(o, "Kids")
            todo += [m.pdf_array_get(kids, i) for i in range(m.pdf_array_len(kids))]
            goals |= {m.pdf_to_num(at(o, k)) for k in ("Names", "Limits")}
    called = {}  # Names that refer to objects storing only an array or string
    for s in texts.values() if any(s[:2] != "<<" and _STRING.search(s) for s in texts.values()) else ():
        called.update({int(x): k for k, x in re.findall(r"/([^\s/<>\[\]()]+) (\d+) 0 R", s)})
    for x, s in texts.items() if only is None else [(x, texts[x]) for x in {*only, *apart} if x in texts]:
        got = _STRING.findall(s)
        if s[:2] == "<<" or s[:1] == "[":
            if got or re.search(r"/(?:JS|RC|RV) \d+ 0 R", s):
                read = bool(told.shown)
                tidy(m.pdf_load_object(pdf, x), called.get(x, ""), iter(got), x in goals, x in dark)
                if told.shown and not read:  # On first reading page text, the engine redraws fields without an appearance and replaces objects fetched earlier with copies, so fetch again to clean them
                    tidy(m.pdf_load_object(pdf, x), called.get(x, ""), iter(_STRING.findall(_object(doc, x))), x in goals, x in dark)
        elif x in apart:
            for t in [t for t in _readings(got[0]) if told.find(t, True)][:1] if got else ():
                doc.update_object(x, "<FEFF" + told.veil(t, True).encode("utf-16-be").hex() + ">")
        elif got and called.get(x) not in (None, *_FIXED) and (not cut or called[x] in ("Title", "P", "DV")) and any(told.find(t, called[x] == "Title") for t in _readings(got[0])):
            doc.update_object(x, "<FEFF" + "(가림)".encode("utf-16-be").hex() + ">")
    if only is None:
        _rename_goals(doc, told)
    if trees:
        _sort_names(doc)


def _rename_goals(doc, told):
    """In documents that keep destinations in a dictionary rather than a name tree, rename names containing removed text. Some viewers cannot find non-Latin names, so
    use Latin ones."""
    m = fitz.mupdf
    pdf, x = m.pdf_document_from_fz_document(doc), doc.pdf_catalog()
    goals = m.pdf_dict_gets(m.pdf_load_object(pdf, x), "Dests")
    old = [m.pdf_to_name(m.pdf_dict_get_key(goals, i)) for i in range(m.pdf_dict_len(goals))]
    free = (v for i in itertools.count(1) for v in [f"hidden{i}"] if v not in old)
    names = {k: next(free) for k in old if told.find(k, True)}
    for k, v in names.items():
        one = m.pdf_dict_gets(goals, k)
        m.pdf_dict_puts(goals, v, one if m.pdf_is_indirect(one) else _deep(one))
        m.pdf_dict_dels(goals, k)

    def go(o):
        for i in range(m.pdf_dict_len(o) or m.pdf_array_len(o)):
            k, v = (m.pdf_to_name(m.pdf_dict_get_key(o, i)), m.pdf_dict_get_val(o, i)) if m.pdf_is_dict(o) else ("", m.pdf_array_get(o, i))
            if m.pdf_is_indirect(v):
                continue
            if k in ("Dest", "D") and m.pdf_is_name(v) and m.pdf_to_name(v) in names:
                m.pdf_dict_puts(o, k, m.pdf_new_name(names[m.pdf_to_name(v)]))
            go(v)
    for y in range(1, doc.xref_length()) if names else ():
        if re.search(r"/(?:Dest|D)\s*/", _object(doc, y)):
            go(m.pdf_load_object(pdf, y))


def _sort_names(doc):
    """Rewrite the name tree in name order. Viewers search assuming the names are sorted, so leaving renamed entries in place breaks navigation."""
    m = fitz.mupdf
    pdf, at = m.pdf_document_from_fz_document(doc), m.pdf_dict_gets
    roots = at(m.pdf_load_object(pdf, doc.pdf_catalog()), "Names")

    def leaves(o, depth=0):
        xs, kids = at(o, "Names"), at(o, "Kids")
        for i in range(0, m.pdf_array_len(xs) - 1, 2):
            yield m.pdf_array_get(xs, i), m.pdf_array_get(xs, i + 1)
        for i in range(m.pdf_array_len(kids) if depth < 50 else 0):
            yield from leaves(m.pdf_array_get(kids, i), depth + 1)
    for root in [m.pdf_dict_get_val(roots, i) for i in range(m.pdf_dict_len(roots))]:
        pairs = sorted(leaves(root), key=cmp_to_key(lambda a, b: m.pdf_objcmp(a[0], b[0])))
        if not pairs:
            continue
        xs = m.pdf_new_array(pdf, 2 * len(pairs))
        for pair in pairs:
            for v in pair:
                m.pdf_array_push(xs, v if m.pdf_is_indirect(v) else _deep(v))
        for k in ("Kids", "Limits"):
            m.pdf_dict_dels(root, k)
        m.pdf_dict_puts(root, "Names", xs)


def _split(s):
    """Split array items up to the closing ]. Text inside parentheses is left alone. "<</A 1>> 5 0 R]" -> ["<</A 1>>", "5 0 R"]"""
    out, at, deep, i = [], 0, 0, 0
    while i < len(s) and (deep or s[i] != "]"):
        if s[i] == "(":
            n = 0
            while i < len(s):
                n += (s[i] == "(") - (s[i] == ")")
                if not n:
                    break
                i += 2 if s[i] == "\\" else 1
        elif s[i] == "<" and s[i:i + 2] != "<<":  # Text written in hexadecimal
            i = s.index(">", i)
        elif s[i:i + 2] in ("<<", ">>"):
            if s[i] == "<" and not deep:
                out += re.findall(r"\d+ \d+ R", s[at:i])
                at = i
            deep += 1 if s[i] == "<" else -1
            i += 1
            if not deep:
                out.append(s[at:i + 1])
                at = i + 1
        i += 1
    return out + re.findall(r"\d+ \d+ R", s[at:i])


def fields_on(doc, x):
    """Numbers of the fields on page x."""
    return [n for n in map(int, re.findall(r"(\d+) 0 R", _value(doc, x, "Annots"))) if _key(doc, n, "Subtype")[1] == "/Widget"]


def copy_pages(d, o, from_page=0, to_page=-1, **where):
    """Insert pages of another document o into d. The engine empties o's field list while moving fields, so restore it. Otherwise the next pages moved from the same
    document lose their fields."""
    a, s = _base(o, o.pdf_catalog(), "AcroForm")
    if not o.is_form_pdf:  # If the list is empty but the page has fields, the engine does not move them
        loose = [f"{x} 0 R" for n in range(from_page, to_page + 1 if to_page >= 0 else len(o)) for x in fields_on(o, o.page_xref(n))]
        if loose:
            o.xref_set_key(a, s + "Fields", f"[{' '.join(loose)}]")
    kind, was = _key(o, a, s + "Fields")
    old = {d.page_xref(n) for n in range(len(d))}
    d.insert_pdf(o, from_page=from_page, to_page=to_page, **where)
    for x in [x for n in range(len(d)) for x in [d.page_xref(n)] if x not in old]:  # Values not written on the moved page would be inherited from d's page tree, cropping or rotating the page
        for k in ("CropBox", "Rotate"):
            if _key(d, x, k)[0] == "null" and _key(d, _holder(d, x, k), k)[0] != "null":
                d.xref_set_key(x, k, "0" if k == "Rotate" else _value(d, x, "MediaBox"))
    if kind != "null":
        o.xref_set_key(a, s + "Fields", was)


def numbered(doc, x, key):
    """xrefs of the array items. Inline items are pulled out and numbered, and items pointing to nothing are dropped. (xref list, whether unchanged)"""
    kind, v = _key(doc, x, key)
    if kind not in ("xref", "array"):
        return [], True
    s, at = doc.xref_object(int(v.split()[0]) if kind == "xref" else x, compressed=True, ascii=True), 0
    for k in key.split("/") if kind == "array" else ():
        at = s.index("/" + k, at) + len(k) + 1
    got, new = _split(s[at + 1:]), []
    for s in got:
        if s.startswith("<<"):
            new.append(doc.get_new_xref())
            doc.update_object(new[-1], s)
        elif 0 < int(s.split()[0]) < doc.xref_length() and doc.xref_object(int(s.split()[0]), compressed=True).startswith("<<"):
            new.append(int(s.split()[0]))
    return new, [f"{y} 0 R" for y in new] == got


def number_notes(doc, pages=None):
    """Give numbers to links and notes written inline in the page. Without one the engine cannot delete or move them. Ones shared by several pages are made separately
    for each page."""
    made, old = [], doc.xref_length()
    for n in range(len(doc)) if pages is None else pages:
        x = doc.page_xref(n)
        new, same = numbered(doc, x, "Annots")
        if not same:
            doc.xref_set_key(x, "Annots", "[" + " ".join(f"{y} 0 R" for y in new) + "]" if new else "null")
            made += [y for y in new if y >= old and _key(doc, y, "Subtype")[1] == "/Widget"]
    if made:
        _adopt(doc, made)
    _part_notes(doc, pages)


def _part_notes(doc, pages=None):
    """If links, notes or fields on pages are shared with other pages, replace the other pages' ones with copies. Deleting or moving on one page then leaves the others
    as they were.
    Saving merges identical objects into one, so repeated items such as footer links end up shared even if they started out separate."""
    every = {x: [int(y) for y in re.findall(r"(\d+) 0 R", _value(doc, x, "Annots"))] for x in _pages(doc)}
    on = {}  # {object: pages using it}
    for x, ys in every.items():
        for y in ys:
            on.setdefault(y, {})[x] = True
    m, mine, new, tied = fitz.mupdf, dict.fromkeys(every if pages is None else [doc.page_xref(n) for n in pages]), {}, set()
    pdf = m.pdf_document_from_fz_document(doc)
    for y in dict.fromkeys(y for x in mine for y in every.get(x, ()) if len(on[y]) > 1):
        own, *others = [x for x in mine if x in on[y]]
        rest, blank = [x for x in on[y] if x not in mine], _key(doc, y, "Subtype")[1] == "/Widget"
        if blank:
            _lift(doc, y)
        m.pdf_dict_dels(m.pdf_load_object(pdf, y), "P")
        s = doc.xref_object(y, compressed=True, ascii=True)
        if re.search(r"/(?:Popup|Parent|IRT) ", s):
            tied.add(y)
        for xs in [*([x] for x in others), rest] if rest else [[x] for x in others]:  # Pages not in pages keep sharing a single copy among themselves
            z = doc.get_new_xref()
            doc.update_object(z, f"<</P {xs[0]} 0 R{s[2:]}" if len(xs) == 1 else s)
            for x in xs:
                new.setdefault(x, {})[y] = z
        doc.xref_set_key(y, "P", f"{own} 0 R")
        if blank and _key(doc, y, "Parent")[0] == "xref":
            a, k = _base(doc, y, "Parent")
            _relist(doc, a, k + "Kids", y, [y, *(new[x][y] for x in (*others, *rest))])
    for x, twin in new.items():
        for z in (twin[y] for y in twin if y in tied):
            for k in ("Popup", "Parent", "IRT"):  # Link note popups and replies to the copies on the same page
                kind, v = _key(doc, z, k)
                if kind == "xref" and int(v.split()[0]) in twin:
                    doc.xref_set_key(z, k, f"{twin[int(v.split()[0])]} 0 R")
        doc.xref_set_key(x, "Annots", "[" + " ".join(f"{twin.get(y, y)} 0 R" for y in every[x]) + "]")


def _lift(doc, y):
    """Move the name and value of field y to a new parent. Fields of several pages placed under it share the value as one field."""
    m = fitz.mupdf
    if _key(doc, y, "T")[0] == "null":  # The name is already written on the parent
        return
    pdf, q = m.pdf_document_from_fz_document(doc), doc.get_new_xref()
    a, s = _base(doc, y, "Parent") if _key(doc, y, "Parent")[0] == "xref" else _base(doc, doc.pdf_catalog(), "AcroForm")
    _relist(doc, a, s + ("Kids" if _key(doc, y, "Parent")[0] == "xref" else "Fields"), y, [q])
    doc.update_object(q, f"<</Kids[{y} 0 R]>>")
    one, up = m.pdf_load_object(pdf, y), m.pdf_load_object(pdf, q)
    for k in ("Parent", "T", "TU", "TM", "FT", "V", "DV", "RV", "DS", "Ff", "MaxLen", "Opt", "I", "TI", "Lock", "SV"):
        v = m.pdf_dict_gets(one, k)
        if not m.pdf_is_null(v):
            m.pdf_dict_puts(up, k, v if m.pdf_is_indirect(v) else _deep(v))
            m.pdf_dict_dels(one, k)
    doc.xref_set_key(y, "Parent", f"{q} 0 R")


def _relist(doc, a, key, old, new):
    """Put new where old was in list key of object a."""
    xs = [int(x) for x in re.findall(r"(\d+) 0 R", _value(doc, a, key))]
    xs = [z for x in xs for z in (new if x == old else [x])] if old in xs else [*xs, *new]
    doc.xref_set_key(a, key, "[" + " ".join(f"{x} 0 R" for x in dict.fromkeys(xs)) + "]")


def _adopt(doc, made):
    """Swap a field that was written inline on the page and has now been numbered with the same field in the form list. Leaving the listed one would keep the old value
    in the file after it is changed or erased."""
    a, s = _base(doc, doc.pdf_catalog(), "AcroForm")
    shown = {int(n) for p in _pages(doc) for n in re.findall(r"(\d+) 0 R", _value(doc, p, "Annots"))}
    lists, seen, loose = [(a, s + "Fields")], set(), {}
    while lists:
        x, k = lists.pop()
        for y in map(int, re.findall(r"(\d+) 0 R", _value(doc, x, k))):
            if y in seen or not 0 < y < doc.xref_length():
                continue
            seen.add(y)
            if _key(doc, y, "Kids")[0] != "null":
                lists.append((y, "Kids"))
            elif y not in shown:
                loose.setdefault((_key(doc, y, "T"), tuple(_nums(_value(doc, y, "Rect")))), (y, x, k))
    for y in made:
        old = loose.pop((_key(doc, y, "T"), tuple(_nums(_value(doc, y, "Rect")))), None)
        if old:
            z, x, k = old
            doc.xref_set_key(x, k, re.sub(rf"\b{z} 0 R", f"{y} 0 R", _value(doc, x, k)))
            doc.update_object(z, "<<>>")
        elif y not in seen and _key(doc, y, "Parent")[0] == "null" and _key(doc, y, "T")[0] != "null":
            doc.xref_set_key(a, s + "Fields", f"[{_value(doc, a, s + 'Fields')[1:-1]} {y} 0 R]")


def _over(r, q):
    """Whether rectangle q covers rectangle r of a field or annotation. Merely grazing where edges touch does not count."""
    s = r & q
    return r.intersects(q) and min(s.width, s.height) > min(.5, min(r.width, r.height, q.width, q.height) / 2)


def _half(r, rects):
    """Whether the rectangles cover only part of rectangle r."""
    from .lines import _rest
    near = [tuple(q) for q in rects if _over(r, q)]
    return bool(near) and any(min(c[2] - c[0], c[3] - c[1]) > .5 for c in _rest(tuple(r), near))


def cut_off(r, page, see):
    """What happens to a field in rectangle r when a page of size page is cropped to rectangle see. "all" if cut off entirely, "half" if it straddles the edge and only
    part remains, empty string if untouched."""
    r, see = fitz.Rect(r), fitz.Rect(see)
    return "all" if not _over(r, see) else "half" if _half(r, around(fitz.Rect(0, 0, *page) | r, see)) else ""


def notes_on(page):
    """Annotations of the page. The engine's annots() searches from the start for each one, which is slow on pages with many annotations."""
    a = page.first_annot
    while a:
        after = a.next
        if a.type[0] not in (fitz.PDF_ANNOT_UNKNOWN, fitz.PDF_ANNOT_POPUP, fitz.PDF_ANNOT_LINK):
            yield a
        a = after


def seen_box(a):
    """Visible rectangle of an annotation. The engine resets the rectangle when drawing one without an appearance, but editing the page reverts to the one in the file,
    so set it once more."""
    fitz.mupdf.pdf_update_annot(a.this)
    return a.rect


def _boxes(page):
    """[(number, type, rectangle)] of the fields and annotations on the page. Opening fields one by one is slow, so read the rectangles in the file and open only those
    in covered areas."""
    doc, m, seen = page.parent, page.transformation_matrix, {a.xref: seen_box(a) for a in notes_on(page)}
    return [(x, kind, seen.get(x) or (fitz.Rect(v[:4] if len(v) >= 4 else (0, 0, 0, 0)) * m).normalize()) for x, kind, _ in page.annot_xrefs() if x for v in [_quad(doc, x, "Rect")]]


def _fields(page, rects):
    """Numbers of the fields covered by the rectangles."""
    return {x for x, kind, r in _boxes(page) if kind == fitz.PDF_ANNOT_WIDGET and any(_over(r, q) for q in rects)}


def _partly(doc, holes, off=(), dim=False):
    """Numbers of fields and annotations only partly covered by the rectangles. holes is {page: rectangles} and off is the numbers of layers turned off.
    Ones whose text is not visible on paper, such as note icons, are excluded. So are ones hidden on screen, but with dim only the hidden ones are returned."""
    from .ops import ICONS
    out = set()
    for page, rects in ((doc[n], rects) for n, rects in holes.items()):
        for x, kind, r in _boxes(page):
            if kind in (*ICONS, fitz.PDF_ANNOT_REDACT, fitz.PDF_ANNOT_LINK) or not any(_over(r, q) for q in rects) or bool(_flags(doc, x) & 34 or _on_layer(doc, x, off)) != dim:
                continue
            if _half(r, rects):
                out.add(x)
    return out


def _swapped(a, b):
    """Whether swapping the drawing order of images a and b, annotations or fields alone rendered at 2x, changes how the overlap looks. Takes (image, is highlighter). A
    neighbouring cell touching only at the border does not count even if the border line changes."""
    import numpy as np
    r = fitz.IRect(a[0].irect) & fitz.IRect(b[0].irect)
    if r.is_empty:
        return False
    a, b = ((np.frombuffer(p.samples, np.uint8).reshape(p.height, p.width, 4)[r.y0 - p.y:r.y1 - p.y, r.x0 - p.x:r.x1 - p.x].astype(int), pen) for p, pen in (a, b))

    def drawn(*looks):
        """Draw in order on white paper. A highlighter multiplies with the colour underneath."""
        out = np.full(looks[0][0].shape[:2] + (3,), 255)
        for p, pen in looks:
            ink, bare = p[..., :3], 255 - p[..., 3:]
            out = out * (ink + bare) // 255 if pen else ink + out * bare // 255
        return out
    far = abs(drawn(a, b) - drawn(b, a)).max(2) > 12
    if min(far.shape) <= 5:  # Overlaps narrower than 2.5pt
        far = far if far.shape[0] >= far.shape[1] else far.T
        far = far[:, far.mean(0) < .7]
    return int(far.sum()) > 4


def _below(doc, pages, xs, off=()):
    """Numbers of those lying under the fields and annotations xs to be merged into the page content, which must be merged too. Page content is drawn below annotations,
    so leaving the lower ones would raise them over the merged ones or reveal what a background colour hid.
    Merging makes them no longer fillable or selectable, so merge only those whose appearance changes when the drawing order changes."""
    from .ops import ICONS
    out = set()
    for page in map(doc.__getitem__, pages if xs else ()):
        rows, top = sorted(_boxes(page), key=lambda b: b[1] == fitz.PDF_ANNOT_WIDGET), []  # Fields are drawn above annotations
        notes = {a.xref: a for a in notes_on(page)} if any(x in xs for x, *_ in rows) else {}
        looks = {}

        def look(x, kind):
            if x not in looks:
                looks[x] = (page.load_widget(x)._annot if kind == fitz.PDF_ANNOT_WIDGET else notes[x]).get_pixmap(matrix=fitz.Matrix(2, 2), alpha=True), kind == fitz.PDF_ANNOT_HIGHLIGHT
            return looks[x]
        for x, kind, r in reversed(rows):  # Later entries are on top
            if x not in xs and (_flags(doc, x) & 34 or _on_layer(doc, x, off) or kind in (*ICONS, fitz.PDF_ANNOT_LINK, fitz.PDF_ANNOT_REDACT) or kind != fitz.PDF_ANNOT_WIDGET and x not in notes):
                continue
            near = [(y, k) for y, k, q in top if _over(r, q)]
            if x in xs or any(_swapped(look(x, kind), look(y, k)) for y, k in near):
                top.append((x, kind, r))
                out.add(x)
    return out - xs


def _on_layer(doc, x, off):
    """Whether field or annotation x is in a layer in off."""
    return bool(off) and _key(doc, x, "OC")[0] == "xref" and int(_key(doc, x, "OC")[1].split()[0]) in off


def merge_notes(doc, pages, xs, off=()):
    """Merge fields and annotations xs on pages into the page content as they looked. After that only the covered characters can be erased, like other page text. off is
    the numbers of layers turned off."""
    from .ops import _keep_look
    xs = xs | _below(doc, pages, xs, off)
    _keep_look(doc, xs)
    for n in pages if xs else ():
        drop_widgets(doc[n], lambda w: w.xref in xs)
        drop_notes(doc[n], lambda a: a.xref in xs)


def _with_replies(page, want):
    """Numbers of notes where want is true, their replies and replies to replies. Other shapes merely grouped, though written like replies, are excluded."""
    every = list(notes_on(page))
    gone, to = [a.xref for a in every if want(a)], {a.xref: a.irt_xref for a in every if _key(page.parent, a.xref, "RT")[1] != "/Group"}
    for x in gone:
        gone += [y for y in to if to[y] == x and y not in gone]
    return gone


def drop_notes(page, want):
    """Delete notes where want is true, including replies. The engine deletes only direct replies and leaves replies to replies, so follow them to the end. Check they
    still exist before deleting, so touching deleted ones does not crash the program.
    Ones referenced elsewhere in the document stay in the file even after the engine deletes them, so empty their content."""
    doc, gone = page.parent, _with_replies(page, want)
    for a in notes_on(page) if gone else ():
        if a.irt_xref in gone and a.xref not in gone:  # Unless ungrouped, the engine treats it as a reply and deletes it too
            for k in ("IRT", "RT"):
                doc.xref_set_key(a.xref, k, "null")
    for x in gone:
        if any(x == y for y, *_ in page.annot_xrefs()):
            page.delete_annot(page.load_annot(x))
    for x in {*gone} - {int(n) for y in _pages(doc) for n in re.findall(r"(\d+) 0 R", _value(doc, y, "Annots"))} if gone else ():
        doc.update_object(x, "<<>>")


def _states(doc, x):
    """Names of the selected states of radio button or checkbox x."""
    a, s = _base(doc, x, "AP")
    b, t = _base(doc, a, s + "N")
    return {k for k in re.findall(r"/([^\s/<>\[\]()]+)\s*(?:\d+ 0 R|<<)", _object(doc, b) if not t else _key(doc, b, t[:-1])[1])} - {"Off"}


def drop_widgets(page, want):
    """Erase fields where want is true, including values and signature info. Fields referenced by calculation order or button actions stay in the file even after the
    engine deletes them, so empty their content. True if anything was erased."""
    doc, gone, signs, groups = page.parent, [], set(), {}  # groups is {parent of radio buttons and checkboxes: states of the erased buttons}
    sign = lambda x: set(_refs(doc, _holder(doc, x, "V"), "V"))  # Object holding the signature info
    for w in list(page.widgets() or []):
        if want(w):
            if not hasattr(doc, "_sharing"):  # Some documents share one object across several pages
                doc._sharing = Counter(x for n in range(len(doc)) for x in fields_on(doc, doc.page_xref(n)))
            gone.append(w.xref)
            signs |= sign(w.xref) if w.field_type == fitz.PDF_WIDGET_TYPE_SIGNATURE else set()
            for up in _refs(doc, w.xref, "Parent") if w.field_type in (fitz.PDF_WIDGET_TYPE_RADIOBUTTON, fitz.PDF_WIDGET_TYPE_CHECKBOX) else ():
                groups.setdefault(up, set()).update(_states(doc, w.xref))
            page.delete_widget(w)
    for x in gone:
        doc._sharing[x] -= 1
        if doc._sharing[x] < 1:
            doc.update_object(x, "<<>>")
    for x in signs - {v for n in range(len(doc)) for y in fields_on(doc, doc.page_xref(n)) for v in sign(y)} if signs else ():  # The signer's name and certificate are also referenced by the document permissions and validation info
        doc.update_object(x, "<<>>")
    for k in ("Perms", "DSS") if signs else ():
        doc.xref_set_key(doc.pdf_catalog(), k, "null")
    for up, was in groups.items():  # The group records that the erased button was selected, and that button's name
        was -= {s for x in _refs(doc, up, "Kids") if x not in gone for s in _states(doc, x)}
        for k in ("V", "DV"):
            if _key(doc, up, k)[1].lstrip("/") in was:
                doc.xref_set_key(up, k, "/Off")
        names = fitz.mupdf.pdf_dict_gets(fitz.mupdf.pdf_load_object(fitz.mupdf.pdf_document_from_fz_document(doc), up), "Opt")
        for i in (int(s) for s in was if s.isdigit() and int(s) < fitz.mupdf.pdf_array_len(names)):
            fitz.mupdf.pdf_array_put(names, i, fitz.mupdf.pdf_new_text_string(""))
    a, s = _base(doc, doc.pdf_catalog(), "AcroForm")
    order = re.findall(r"(\d+) 0 R", _value(doc, a, s + "CO")) if gone else []
    if any(int(x) in gone for x in order):
        doc.xref_set_key(a, s + "CO", "[" + " ".join(f"{x} 0 R" for x in order if int(x) not in gone) + "]")
    return bool(gone)


class _Under:
    """Characters to erase because they are inside the rectangles. Queried the same way as letters.Edge."""

    def __init__(self, rects, wide=False):
        """With wide, erase only when the character's centre is inside a rectangle. Otherwise erase even if slightly outside."""
        self.rects, self.slack = rects, (0, 0) if wide else (.3, .2)

    def lost(self, r, o):
        x0, y0, x1, y1 = r
        cx, cy, dx, dy = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) * self.slack[0], (y1 - y0) * self.slack[1]
        return any(r.x0 < cx + dx and cx - dx < r.x1 and r.y0 < cy + dy and cy - dy < r.y1 for r in self.rects)


def _touched(a, rects):
    """Whether erasing the rectangles also deletes annotation a. A note icon is deleted even if barely grazed."""
    from .ops import ICONS
    box = seen_box(a)
    return any((box.intersects(r) if a.type[0] in ICONS else _over(box, r)) for r in rects)


def said_under(page, rects, part=()):
    """Lines of text in notes, replies and fields that would disappear when the rectangles are erased. ([note lines], [field lines]).
    part is the numbers of partly covered ones; text boxes and fields among them also hold uncovered text, so they are left out. Text overflowing a narrow field and
    not visible is still all in the value."""
    from .ops import _written as told
    doc, xs = page.parent, _with_replies(page, lambda a: _touched(a, rects))
    notes = [told(a) or " ".join(w for k, v in [_key(doc, a.xref, "RC")] if k == "string" for w in _rich(v)) for a in notes_on(page) if a.xref in xs and not (a.type[0] == fitz.PDF_ANNOT_FREE_TEXT and a.xref in part) and not a.flags & 34]
    kinds = fitz.PDF_WIDGET_TYPE_TEXT, fitz.PDF_WIDGET_TYPE_COMBOBOX, fitz.PDF_WIDGET_TYPE_LISTBOX
    fields = [str(w.field_value or "") for w in map(page.load_widget, _fields(page, rects) - {*part}) if w.field_type in kinds and not unseen(w)]
    return [[ln.strip() for t in ts for ln in clean_text(t).splitlines() if ln.strip()] for ts in (notes, fields)]


def erase(page, rects, fill=None, images=True, lines=True, notes=True, text=True, see=None):
    """Erase the content inside the rectangles from the file. text, images and lines say whether to erase text, images and lines, and fill is the cover colour. With
    notes False, overlapping fields, notes, links and text info of other lines are kept.
    see is the letters.Edge or shared.Worn that picks characters to erase when cropping a page."""
    if notes:  # Fields and notes are stored separately from the page content
        drop_shadow_beyond(page, _Under(rects))
        fields = _fields(page, rects)
        if fields:
            drop_widgets(page, lambda w: w.xref in fields)
        drop_notes(page, lambda a: _touched(a, rects))
    elif text:
        _drop_shadow_near(page, rects)
    wait = {a.xref: "Redact" for a in page.annots(types=[fitz.PDF_ANNOT_REDACT])}  # Keep redactions only marked by another program from being applied here
    wait |= {a.xref: "FreeText" for a in page.annots(types=[fitz.PDF_ANNOT_FREE_TEXT])}  # The engine also deletes text boxes barely grazed by an erase rectangle
    if not notes:  # The engine also deletes links over erased characters
        wait |= {x: "Link" for x, kind, _ in page.annot_xrefs() if x and kind == fitz.PDF_ANNOT_LINK}
    for x, kind in wait.items():
        page.parent.xref_set_key(x, "Subtype", "/Yr" + kind)
    try:
        wipe(page, rects, fill, images, lines, text, see)
    finally:
        for x, kind in wait.items():
            page.parent.xref_set_key(x, "Subtype", "/" + kind)


def wipe(page, rects, fill, images, lines, text=True, see=None):
    """Erase text, images and lines inside the rectangles from the page content. see is as in erase."""
    from .lines import dots, loosen, release
    loosen(page, rects if images else ())
    for wide in (.1, .4, .5) if text else ():  # If characters remain because the engine sees their width differently, erase just those again with a wider band
        words, restore = _written(page), _true_widths(page, rects)
        try:
            strips = _strips(page, rects, wide, see, words)
            if not strips:
                break
            for r in strips:
                page.add_redact_annot(r, fill=False, cross_out=False)
            back = _guard(page)
            try:
                page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE, text=fitz.PDF_REDACT_TEXT_REMOVE)
            finally:
                back()
        finally:
            restore()
    if not (fill or images or lines):
        return
    held = images and dots(page, rects)
    if images:
        _plain_colors(page, rects)
    for r in rects:
        page.add_redact_annot(r, fill=rgb(fill) if fill else False, cross_out=False)
    back = _guard(page)
    try:
        page.apply_redactions(
            images=fitz.PDF_REDACT_IMAGE_PIXELS if images else fitz.PDF_REDACT_IMAGE_NONE,
            graphics=fitz.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED if lines else fitz.PDF_REDACT_LINE_ART_NONE,
            text=fitz.PDF_REDACT_TEXT_NONE)
    except BAD as e:
        raise EditError(f"{page.number + 1}페이지의 이미지는 일부만 가리거나 지울 수 없어 파일을 저장하지 않았습니다. 이미지 전체가 들어가도록 선택 영역을 넓히세요.") from e
    finally:
        back()
    if held:
        release(page)


def _true_widths(page, rects):
    """If characters near the rectangles have font file widths differing from the widths in the PDF, make the engine use the PDF widths, and return a function that
    restores it.
    The engine finds characters to erase by font file widths, so with a font whose units are misread and widths doubled it erases neighbouring characters too."""
    if not any(odd for *_, odd in _inks(page, [r + (-99, -99, 99, 99) for r in rects])):
        return lambda: None
    m, fonts = fitz.mupdf, _Fonts()
    m.fz_empty_store()  # Widths are read once per font and reused, so discard fonts already loaded
    m.fz_run_page_contents(page.this, fonts, m.FzMatrix(), m.FzCookie())
    m.fz_close_device(fonts)
    for font in (f.m_internal for f in fonts.out.values()):
        if font.ft_face and font.width_table and not font.flags.ft_substitute:  # A substitute font used because the PDF has no file has different glyph numbers, so widths cannot be found
            font.flags.ft_stretch = 1  # Marked this way, the PDF widths are read. Left marked, the glyph shapes are also squeezed to those widths
            for g in range(0, font.glyph_count, 256):  # Widths are cached 256 glyphs at a time
                m.ll_fz_advance_glyph(font, g, 0)
            font.flags.ft_stretch = 0
    return m.fz_empty_store


def _guard(page):
    """Temporarily rewrite what the engine carries over wrongly when rewriting content, and return a function that restores it.
    Erasing the last character of a clipping text (Tr 4~7) also drops the drawing painted inside it, hiding the remaining characters.
    Calling a form or transparency group after changing character spacing and width applies the previous spacing to text inside it."""
    doc, was, sets = page.parent, {}, {b"Tc": b"0", b"Tw": b"0", b"Tz": b"100", b"Ts": b"0"}

    def rewrite(xs, back):
        """Read on through xs. mode is the text rendering mode, clip says whether there was clipping text, and now and sent are the spacing set and the spacing used for the
    last text."""
        mode, now, sent, stack, clip = 0, sets, sets, [], False
        for x in xs:
            raw, out, at, pos, args = not back and was.get(x) or stream(doc, x), [], 0, 0, []  # A page may use the same fragment twice
            while m := TOKEN.search(raw, pos if args else TOKEN.past_lines(raw, pos)):
                t, pos, new = m[0], m.end(), None
                if is_value(t):
                    args.append(m)
                    continue
                start, last = args[0].start() if args else m.start(), args[-1][0] if args else b""
                if t == b"q":
                    stack.append((mode, now, sent))
                elif t == b"Q":
                    mode, now, sent = stack.pop() if stack else (mode, now, sent)
                elif t == b"BI":  # Image placed directly inside the stream
                    end = re.compile(rb"\sEI(?=\s|$)").search(raw, pos)
                    pos = end.end() if end else len(raw)
                elif t in sets and last:
                    now = {**now, t: last}
                elif t == b"Tr" and last:
                    mode = int((_nums(last.decode("latin-1")) or [0])[0])
                    if mode < 0 if back else mode > 3:
                        new = b" %d Tr" % -mode  # The engine treats a negative value as non-clipping text
                elif t in (b"Tj", b"TJ", b"'", b'"'):
                    now = {**now, b"Tw": args[0][0], b"Tc": args[1][0]} if t == b'"' and len(args) > 2 else now
                    sent, clip = now, clip or (mode < 0 if back else mode > 3)
                elif t == b"ET" and clip and not back:
                    new, clip = b" ET /YrClip MP ", False
                elif t in (b"Do", b"gs") and now != sent and not back:
                    new = b" /YrText%s MP " % b"_".join(now.values()) + raw[start:pos]
                elif t == b"MP" and last == b"/YrClip":
                    new, clip = b" " if clip else b" 0 0 0 0 re W n ", False  # If all clipping text was erased, the drawing inside it must not show either
                elif t == b"MP" and last[:7] == b"/YrText":
                    new = b" " + b" ".join(v + b" " + k for k, v in zip(sets, last[7:].split(b"_"))) + b" "
                if new is not None:
                    out += [raw[at:start], new]
                    at = pos
                args = []
            if out:
                was.setdefault(x, raw)
                doc.update_stream(x, b"".join(out) + raw[at:])

    def each(back):
        rewrite(contents(page), back)
        for x in forms(page):
            rewrite([x], back)

    def undo():
        if was:
            old = dict(was)
            each(True)
            for x, raw in old.items():  # Leave ones shared with other pages as they were
                if x not in {*contents(page), *forms(page)}:
                    doc.update_stream(x, raw)
    if any(re.search(rb"[4-7](?:\.0*)?\s+Tr(?!\w)", raw) or re.search(rb"\s(?:Do|gs)(?!\w)", raw) and re.search(rb"\sT[cwzs](?!\w)", raw) for x in contents(page) + forms(page) for raw in [stream(doc, x)]):
        each(False)
    return undo


def _plain_colors(page, rects):
    """Convert spot-colour images overlapping the rectangles to CMYK or RGB of the visible colour. The engine cannot erase part of a spot-colour image."""
    doc = page.parent
    for x, kind in {i[0]: i[5] for i in page.get_images(full=True)}.items():
        try:
            if kind not in ("Separation", "DeviceN", "Indexed") or _key(doc, x, "Mask")[0] == "array" or not any(q.intersects(r) for q in page.get_image_rects(x) for r in rects):
                continue
            pm = fitz.Pixmap(doc, x)
            if pm.colorspace.name.startswith(("Separation", "DeviceN")):
                pm = fitz.Pixmap(fitz.csCMYK if "DeviceCMYK" in pm.colorspace.name else fitz.csRGB, pm)
                doc.update_stream(x, pm.samples, new=True)
                for k, v in (("DecodeParms", "null"), ("Decode", "null"), ("BitsPerComponent", "8"), ("ColorSpace", "/DeviceCMYK" if pm.n == 4 else "/DeviceRGB")):
                    doc.xref_set_key(x, k, v)
        except BAD:
            continue


class _Placed(fitz.mupdf.FzDevice2):
    """Count the images drawn on the page."""
    def __init__(self):
        super().__init__()
        self.out = []
        for k in ("fill_image", "fill_image_mask", "clip_image_mask"):
            getattr(self, "use_virtual_" + k)()

    def fill_image(self, ctx, image, ctm, *_):
        m = fitz.Matrix(ctm.a, ctm.b, ctm.c, ctm.d, ctm.e, ctm.f)
        self.out.append({"bbox": fitz.Rect(0, 0, 1, 1) * m, "width": image.w, "height": image.h, "transform": tuple(m), "sizes": [(i.w, i.h) for i in (image, image.mask) if i]})

    fill_image_mask = clip_image_mask = fill_image


def placed(page):
    """Rectangle, pixel count and orientation of images placed on the page. sizes also includes pixel counts of images that set transparency. get_image_info misses
    translucent watermarks."""
    m, dev = fitz.mupdf, _Placed()
    try:
        m.fz_run_page_contents(page.this, dev, m.FzMatrix(), m.FzCookie())
        m.fz_close_device(dev)
    except BAD:  # With a broken image, only what is placed before it is known
        pass
    return dev.out


def dot(i):
    """The larger of the width and height covered by one pixel of image i placed on the page."""
    a, b, c, d = (abs(v) for v in i["transform"][:4])
    if not (i["width"] and i["height"]):  # Image wrongly recorded with size 0
        return 0
    return max(a / i["width"] + c / i["height"], b / i["width"] + d / i["height"])


def around(whole, r):
    """Rectangles covering the part of whole outside rectangle r."""
    a, b, c, d = whole
    return [q for q in map(fitz.Rect, ((a, b, c, r.y0), (a, r.y1, c, d), (a, b, r.x0, d), (r.x1, b, c, d))) if q.width > 1 and q.height > 1]


def _one_color(doc, x, seen):
    """Whether image x is a single colour."""
    if x and x not in seen:
        try:
            pm = fitz.Pixmap(doc, x)
            seen[x] = pm.is_unicolor and _key(doc, x, "SMask")[0] == _key(doc, x, "Mask")[0] == "null"
        except BAD:
            seen[x] = False
    return seen.get(x, False)


def _wipe_beyond(doc, masks, desk):
    """If an image to be covered is also used on other pages where that part is off the paper or cropped away and invisible, erase it. This keeps covered content out of
    the file in documents that show one long image split over several pages. masks is {page: rectangles} and desk is the working pages. Returns the changed pages."""
    has = {}
    for n in set(range(len(doc))) - set(desk):
        try:
            has[n] = {i[0] for i in doc.get_page_images(n)}
        except BAD:
            has[n] = set()
    many, spots, seen, flat, plain, done = Counter(x for xs in has.values() for x in xs), {}, {}, {}, {}, set()  # plain is the already examined rectangles with nothing to erase
    for n, rects in masks.items():
        shown = _shown(doc[n]) if has[n] else []
        twice = Counter(i["xref"] for i in shown)
        for i in shown:
            tiny = i["width"] * i["height"]
            x = 0 if tiny <= 16 or tiny < 400 and _one_color(doc, i["xref"], flat) else i["xref"]  # Images of a few pixels or a single colour, used to paint glyphs or cells, have nothing to hide
            for r in (r & fitz.Rect(i["bbox"]) for r in rects if r.intersects(i["bbox"])) if x and max(many[x], twice[x]) > 1 else ():
                r = r * ~fitz.Matrix(i["transform"])
                if any(r in q + (-.001, -.001, .001, .001) for q in (*spots.get(x, ()), *plain.get(x, ()))):  # On a page that places the same icon hundreds of times, the same rectangle repeats
                    continue
                (spots if drawn(doc, x, r, seen) else plain).setdefault(x, []).append(r)
    looks = {}
    for n in [n for n in has if has[n] & set(spots)]:
        page = doc[n]
        turn, shot = page.rotation, None
        page.set_rotation(0)
        paper, shown = page.rect, _shown(page)
        for x in sorted(has[n] & set(spots)):
            mine, now = [i for i in shown if i["xref"] == x], x  # Places it sits on this page, and the number of the copy with that part blanked
            for r in spots[x]:
                hid = {}  # For each invisible part: (rectangles in the image, order numbers of the places where that part is invisible)
                for k, i in enumerate(mine):
                    m = fitz.Matrix(i["transform"])
                    q = r * m
                    shot = shot or _shot(page)
                    far = [o * ~m for o in (q & o for o in around(q | paper, paper + (-1, -1, 1, 1))) if not o.is_empty]  # Off the paper
                    near = [(q & paper) * ~m] if not (q & paper).is_empty and not _visible(shot, q & paper, seen[x][0], i, looks) else []
                    for part in filter(None, (far, near)):
                        hid.setdefault(tuple(round(v, 3) for u in part for v in u), (part, []))[1].append(k)
                for part, ks in hid.values():
                    was = _close(page, mine, part)
                    pale = not _buried(seen[x][0], part, [v for vs in was for v in vs])  # If there is hidden text, erase even if faint lines get broken

                    def kept(undo):
                        """True if what was just blanked did not change the appearance. If it did, revert. Visible places are removed from ks."""
                        nonlocal page, ks
                        page = doc.reload_page(page)
                        bad = [k for k, (v, w) in enumerate(zip(was, _close(page, mine, part))) if _changed(v, w, pale)]
                        if not bad and not _differ(shot, _shot(page)):
                            done.add(n)
                            return True
                        undo()
                        page, ks = doc.reload_page(page), [k for k in ks if k not in bad]
                        return False
                    undo = _blot(doc, page, now, part)
                    if undo and kept(undo):
                        now = undo.x  # The next part to blank in the same image is blanked in the copy just made
                        continue
                    todo = [ks]  # For images that cannot be replaced by a copy or are placed several times on a page, erase only those pixels. If any shows, try by halves
                    while todo:
                        some = [k for k in todo.pop() if k in ks]
                        if some and not kept(_redact_there(page, [u * fitz.Matrix(mine[k]["transform"]) for k in some for u in part])) and len(some) > 1:
                            todo += [some[:len(some) // 2], some[len(some) // 2:]]
        page.set_rotation(turn)
    return done


def _redact_there(page, rects):
    """Erase only the image pixels inside the rectangle, and return a function that restores them."""
    doc, at = page.parent, page.xref
    was, raws, count = doc.xref_object(at), {x: stream(doc, x) for x in contents(page)}, doc.xref_length()

    def undo():
        doc.update_object(at, was)
        for x, raw in raws.items():
            doc.update_stream(x, raw)
        for x in range(count, last):  # Images made during trial erasing are uncompressed and would pile up to several GB if left
            if doc.xref_is_stream(x):
                doc.update_stream(x, b" ", compress=False)
    last = count
    try:
        erase(page, rects, lines=False, notes=False, text=False)
        last = doc.xref_length()
    except EditError:
        last = doc.xref_length()
        undo()
    return undo


def _close(page, places, part):
    """For each image placed at places, the given parts (rectangles with width and height as 1) enlarged until pixels show, so that thin things like faint table rules
    are not missed."""
    import numpy as np
    out, view = [], page.get_displaylist(annots=False)
    for i in places:
        k = i["width"] / max(1, abs(fitz.Rect(i["bbox"]).width))
        out.append([])
        for r in (u * fitz.Matrix(i["transform"]) & page.rect for u in part):
            if not r.is_empty:
                z = min(6, max(1.5, k), 3000 / max(r.width, r.height, 1))
                pm = view.get_pixmap(matrix=fitz.Matrix(z, z), clip=r, alpha=False)
                out[-1].append(np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.width, pm.n)[1:-1, 1:-1])
    return out


def _buried(a, part, was):
    """Whether the rectangles of image a hold dark text that is not visible in page appearance was."""
    import numpy as np
    dark = lambda v: v.size and abs(v.astype(int) - np.median(v.reshape(-1, v.shape[-1]), 0)).max() > 60
    if a is None:
        return False
    h, w, _ = a.shape
    return any(dark(a[max(0, int(u.y0 * h)):math.ceil(u.y1 * h), max(0, int(u.x0 * w)):math.ceil(u.x1 * w)]) for u in part) and not any(dark(v) for v in was)


def _changed(a, b, pale=True):
    """Whether it changed noticeably. Without pale, only dark changes count. Faint table rules change each pixel only slightly but run long, so the average of 16
    neighbouring pixels is checked too. Paper stains vanish when averaged."""
    import numpy as np
    for x, y in zip(a, b):
        if x.shape != y.shape:
            return True
        d = x.astype(int) - y
        if d.size and (abs(d) > 16).any():
            return True
        if not pale:
            continue
        m = (abs(d) > 6).any(2) if d.ndim == 3 else abs(d) > 6
        for k in (0, 1):
            if d.shape[k] >= 24 and (m.mean(k) > max(.2, 4 * m.mean())).any():  # A faint dotted line has a small average but is concentrated in one row
                return True
            n = min(16, d.shape[k])
            if d.size and n:
                s = np.cumsum(np.insert(d, 0, 0, k), k)
                if (abs(np.take(s, range(n, s.shape[k]), k) - np.take(s, range(s.shape[k] - n), k)) > 6 * n).any():
                    return True
    return False


def _shown(page):
    """Images placed on the page. If a broken image prevents reading, treat as none; it is reported when read again while covering."""
    try:
        return page.get_image_info(xrefs=True)
    except BAD:
        return []


def drawn(doc, x, r, seen, least=12, inner=False):
    """Whether rectangle r (width and height as 1) of image x holds text or drawing. With inner, only pixels fully inside are checked. A single colour means nothing to
    erase. A signature drawn with transparency has its shape in the transparency."""
    import numpy as np
    if x not in seen:
        seen[x] = []
        for y in [x, *(int(v.split()[0]) for k in ("SMask", "Mask") for kind, v in [_key(doc, x, k)] if kind == "xref")]:
            try:
                pm = fitz.Pixmap(doc, y)
                seen[x].append(np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.stride)[:, :pm.width * pm.n].reshape(pm.height, pm.width, pm.n))
            except BAD:
                seen[x].append(None)
    for a in seen[x]:
        if a is None:
            return True
        h, w, _ = a.shape
        low, high = (math.ceil, int) if inner else (int, math.ceil)
        part = a[max(0, low(r.y0 * h)):max(0, high(r.y1 * h)), max(0, low(r.x0 * w)):max(0, high(r.x1 * w))]
        if part.size and (part.max((0, 1)).astype(int) - part.min((0, 1))).max() > least:
            return True
    return False


def _shot(page):
    """Appearance of the page. (scale, pixels)"""
    import numpy as np
    z = min(1, 3000 / max(page.rect.width, page.rect.height, 1))
    pm = page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False, annots=False)
    return z, np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.width, pm.n)


def _visible(shot, r, a, i, looks):
    """Whether image a placed as i shows unchanged in rectangle r of page appearance shot. False if unsure, and then blank it and compare whether the appearance changes.
    looks stores the fully visible appearance for reuse."""
    import numpy as np
    z, page = shot
    x0, y0, x1, y1 = math.ceil(r.x0 * z), math.ceil(r.y0 * z), int(r.x1 * z), int(r.y1 * z)
    part = page[y0:y1, x0:x1].mean(2)
    if a is None or min(part.shape) < 2:
        return False
    key = i["xref"], *(round(v, 2) for v in i["transform"]), x0, y0, *part.shape, z
    if key not in looks:
        looks[key] = _full_look(a, i, looks, (x0, y0, x0 + part.shape[1], y0 + part.shape[0]), z)
    want = looks[key]
    far = abs(want - np.median(want))
    ink = far > 12  # Compare only pixels differing from the background; most are background, so comparing all would look similar even with no text showing
    if ink.any() and part.max() - part.min() > 12 and (abs(want - part)[ink].mean() < far[ink].mean() * .5 or (abs(want - part) < far * .5)[ink].mean() > .6):  # Some pages also write different text over the background
        return True
    if a.shape[2] == 4:  # CMYK brightness varies with the colour profile, so compare only the pattern
        return _alike(want, part) > .9
    calm = abs(part - np.median(part)) < 24  # What is left after excluding text written over the background
    return not ink.any() and calm.mean() > .3 and _alike(*((v - np.median(v)).clip(-12, 12) for v in (want[calm], part[calm]))) > .5  # Blanking a faint pattern like paper grain is not noticeable, so check whether the pattern matches


def _alike(a, b):
    """How alike the light and dark patterns of two appearances are. 1 if identical, near 0 if unrelated."""
    import numpy as np
    a, b = a - a.mean(), b - b.mean()
    return float((a * b).mean() / (a.std() * b.std())) if min(a.std(), b.std()) > .2 else 0


def _full_look(a, i, looks, box, z):
    """Brightness that appears in page pixels box when image a placed as i is fully visible."""
    import numpy as np
    m = ~fitz.Matrix(i["transform"])
    small = max(1, int(min(a.shape[1] * math.hypot(m.a, m.c), a.shape[0] * math.hypot(m.b, m.d)) / z / 2))  # If one page pixel holds several image pixels, downscale first
    if (i["xref"], small) not in looks:
        gray = 255 - (a[..., :3] @ np.array([.3, .59, .11]) + a[..., 3]).clip(0, 255) if a.shape[2] == 4 else a.mean(2)
        looks[i["xref"], small] = np.asarray(Image.fromarray(gray.astype(np.float32)).reduce(small))
    gray = looks[i["xref"], small]
    x, y = (np.arange(lo * 3, hi * 3) / 3 / z + 1 / 6 / z for lo, hi in ((box[0], box[2]), (box[1], box[3])))
    u, v = x[None] * m.a + y[:, None] * m.c + m.e, x[None] * m.b + y[:, None] * m.d + m.f
    at = gray[(v * a.shape[0] / small).astype(int).clip(0, gray.shape[0] - 1), (u * a.shape[1] / small).astype(int).clip(0, gray.shape[1] - 1)]
    return at.reshape(len(y) // 3, 3, len(x) // 3, 3).mean((1, 3))


def repaint(doc, x, marks, veils=True, veil=False):
    """Number of a copy of image x with the content of the marked pixels removed. x if no pixel is marked, None if unreadable.
    marks(width, height) returns (array giving each pixel 0 or the number of the part to erase, fill method). Fill methods are listed in _Pixels.blank; a function
    that makes the pixels itself also works.
    With veils, the same part is also removed from images that set shape and transparency. veil says whether x is such an image."""
    try:
        px = _Pixels(doc, x)
        gone, fill = marks(*px.a.shape[1::-1])
        new = {k: repaint(doc, y, marks, False, True) for k in (("SMask", "Mask") if veils else ()) if _key(doc, x, k)[0] == "xref" for y in _refs(doc, x, k)}
        if None in new.values():
            return None
        if not gone.any() and all(_refs(doc, x, k) == [y] for k, y in new.items()):
            return x
        y = doc.get_new_xref()
        doc.update_object(y, "<<>>")
        doc.xref_copy(x, y)
        if callable(fill) and (veil or px.stencil):
            fill = "white"
        px.write(y, fill(px, gone) if callable(fill) else px.blank(px.a, gone, fill, px.pale(veil)))
        if px.clear is not None:
            new = {"SMask": doc.get_new_xref()}
            doc.update_object(new["SMask"], f"<</Type/XObject/Subtype/Image/Width {gone.shape[1]}/Height {gone.shape[0]}/BitsPerComponent 8/ColorSpace/DeviceGray>>")
            doc.update_stream(new["SMask"], px.blank(px.clear, gone, "white" if callable(fill) else fill, 0).tobytes())
            _drop_keys(doc, y, "Mask")
        for k, v in new.items():
            doc.xref_set_key(y, k, f"{v} 0 R")
        _drop_keys(doc, y, "Alternates", "OPI", "Metadata")  # An image attached separately for printing still shows the pre-erase appearance
    except (*BAD, AttributeError, KeyError, IndexError):
        return None
    origins(doc)[y] = x
    return y


def _drop_keys(doc, x, *keys):
    """Remove entries from object x."""
    o = fitz.mupdf.pdf_load_object(fitz.mupdf.pdf_document_from_fz_document(doc), x)
    for k in keys:
        fitz.mupdf.pdf_dict_dels(o, k)


def origins(doc):
    """{modified copy of an image: original image}"""
    if not hasattr(doc, "_origins"):
        doc._origins = {}
    return doc._origins


class _Pixels:
    """Pixels of image x. Losslessly compressed images keep their colour encoding; JPG is decoded and stored as 8-bit.
    a is (height, width, bytes or bits per pixel), and clear is the transparency when an image with one colour set transparent was decoded."""

    def __init__(self, doc, x):
        import numpy as np
        m, self.doc, self.x, self.clear = fitz.mupdf, doc, x, None
        w, h = (int(_nums(_value(doc, x, k))[0]) for k in ("Width", "Height"))
        self.space, self.stencil, self.keep = _value(doc, x, "ColorSpace"), _key(doc, x, "ImageMask")[1] == "true", False  # keep says whether the colour encoding is kept as is
        if not re.search(r"/(?:DCT|JPX)", _value(doc, x, "Filter")):
            self.n = 1 if self.stencil else m.fz_colorspace_n(m.pdf_load_colorspace(m.pdf_dict_gets(m.pdf_load_object(m.pdf_document_from_fz_document(doc), x), "ColorSpace")))
            self.bits = 1 if self.stencil else int((_nums(_value(doc, x, "BitsPerComponent")) or [1])[0])
            raw, row = stream(doc, x), (w * self.n * self.bits + 7) // 8
            self.keep = len(raw) >= row * h
        if self.keep:
            a = np.frombuffer(raw[:row * h], np.uint8).reshape(h, row)
            self.a = (np.unpackbits(a, axis=1)[:, :w * self.n * self.bits] if self.bits < 8 else a).reshape(h, w, -1)
            return
        pm = fitz.Pixmap(doc, x)
        read = lambda pm: np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.stride)[:, :pm.width * pm.n].reshape(pm.height, pm.width, pm.n)
        if pm.alpha:
            self.clear, pm = read(pm)[..., -1:], fitz.Pixmap(pm, 0)
        if pm.n not in (1, 3, 4) or pm.colorspace.name.startswith(("Separation", "DeviceN", "Lab", "Indexed")):
            pm, self.space = fitz.Pixmap(fitz.csRGB, pm), ""
        self.a, self.n, self.bits = read(pm), pm.n, 8

    def write(self, y, a):
        """Write pixels a into image y."""
        import numpy as np
        a = a.reshape(len(a), -1)
        raw = (np.packbits(a, axis=1) if self.bits < 8 else a).tobytes()
        self.doc.yr_loose = getattr(self.doc, "yr_loose", 0) + len(raw)
        self.doc.update_stream(y, raw, new=True, compress=self.doc.yr_loose > 3e8)  # Compressed on save; compressing scans here takes seconds. Once much piles up memory runs short, so compress then
        _drop_keys(self.doc, y, "Filter", "DecodeParms", *([] if self.keep else ["Decode", "SMaskInData"]))
        if not self.keep:
            self.doc.xref_set_key(y, "BitsPerComponent", "8")
        if not self.keep and not self.space:
            self.doc.xref_set_key(y, "ColorSpace", {1: "/DeviceGray", 3: "/DeviceRGB", 4: "/DeviceCMYK"}[self.n])

    def pale(self, veil):
        """The pixel closest to white. With veil, the pixel that shows nothing."""
        import numpy as np
        if self.stencil:
            return int(_nums(_value(self.doc, self.x, "Decode"))[:1] != [1])
        if not self.keep:
            return 0 if veil or self.n == 4 else 255
        if self.n == 1 and self.bits <= 8:
            every = np.arange(1 << self.bits, dtype=np.uint8)[:, None]
            every = np.unpackbits(every, axis=1)[:, -self.bits:] if self.bits < 8 else every
        else:  # Smallest and largest values, and the value with only brightness largest
            every = np.array([[0] * self.a.shape[2], [255] * self.a.shape[2], [255] * (self.bits // 8) + [128] * (self.a.shape[2] - self.bits // 8)], np.uint8)
        y = self.doc.get_new_xref()  # Have the engine read what colour each pixel value shows as
        self.doc.update_object(y, "<<>>")
        self.doc.xref_copy(self.x, y)
        self.write(y, every[None])
        _drop_keys(self.doc, y, "SMask", "Mask")
        self.doc.xref_set_key(y, "Width", str(len(every)))
        self.doc.xref_set_key(y, "Height", "1")
        light = np.frombuffer(fitz.Pixmap(fitz.csRGB, fitz.Pixmap(self.doc, y)).samples, np.uint8).reshape(len(every), 3).astype(int).sum(1)
        return every[light.argmin() if veil else light.argmax()]

    def blank(self, a, gone, fill, pale):
        """Erase the parts of pixels a marked in gone. fill white uses pale, flat uses each part's background colour, near uses the colour of the nearest remaining pixel.
        Erasing an image with large pixels in white would make the viewer's smoothing whiten the visible part next to it."""
        import numpy as np
        a, left = a.copy(), gone > 0
        if fill == "white" or left.all():
            a[left] = pale
            return a
        for k in np.unique(gone[left]) if fill == "flat" else ():
            part = a[gone == k]
            if self.bits == 8 and "/Indexed" not in self.space:
                a[gone == k] = np.median(part, 0)
            else:  # Colour indexes and bits cannot be compared by size, so use the most frequent
                values, counts = np.unique(part, axis=0, return_counts=True)
                a[gone == k] = values[counts.argmax()]
        while fill == "near" and left.any():
            ys, xs = np.nonzero(left)
            far, sy, sx = np.full(len(ys), 1 << 30), ys.copy(), xs.copy()  # Distance to the nearest remaining pixel and its position
            for axis, here, to in ((0, ys, sy), (1, xs, sx)):
                at = np.arange(left.shape[axis]).reshape((-1, 1) if axis == 0 else (1, -1))
                before = np.maximum.accumulate(np.where(left, -1 << 29, at), axis)[ys, xs]
                after = np.flip(np.minimum.accumulate(np.flip(np.where(left, 1 << 29, at), axis), axis), axis)[ys, xs]
                for one in (before, after):
                    ok = abs(one - here) < np.minimum(far, 1 << 28)
                    far[ok] = abs(one - here)[ok]
                    sy[ok], sx[ok] = ys[ok], xs[ok]
                    to[ok] = one[ok]
            ok = far < 1 << 30
            a[ys[ok], xs[ok]] = a[sy[ok], sx[ok]]
            left[ys[ok], xs[ok]] = False  # Pixels with no remaining pixel in the row or column are filled in the next round
        return a


def _blot(doc, page, x, spots):
    """Replace image x used on the page with a copy that has the rectangles (width and height as 1) blanked. spots may also be a function to pass to repaint. Other pages
    using the image and text at that place are unchanged. Returns a restore function, or None if it cannot be replaced."""
    import numpy as np

    def marks(w, h):
        out = np.zeros((h, w), np.int32)
        for k, r in enumerate(spots, 1):
            out[max(0, int(r.y0 * h)):math.ceil(r.y1 * h), max(0, int(r.x0 * w)):math.ceil(r.x1 * w)] = k
        return out, "flat"  # It must be filled with that part's background colour so the background seen on other pages stays the same
    new = repaint(doc, x, spots if callable(spots) else marks)
    return None if new in (None, x) else swap_image(doc, page, x, new)


def swap_image(doc, page, x, new):
    """Make the page use new instead of image x. Other pages using the image are unchanged. Returns a restore function, or None if it cannot be replaced."""
    m, gets = fitz.mupdf, fitz.mupdf.pdf_dict_gets
    pdf, copies = m.pdf_document_from_fz_document(doc), {}

    def swap(o, depth=0):
        """Replace image x, and forms containing x, with copies in o's resource list. True if anything was replaced."""
        xs, put = gets(gets(o, "Resources"), "XObject"), []
        for i in range(m.pdf_dict_len(xs)):
            v = m.pdf_dict_get_val(xs, i)
            n = m.pdf_to_num(v)
            if n == x:
                put.append((i, new))
            elif n and depth < 12 and m.pdf_is_stream(v) and m.pdf_to_name(gets(v, "Subtype")) == "Form":
                if n not in copies:
                    copies[n], g = 0, doc.get_new_xref()
                    doc.update_object(g, "<<>>")
                    doc.xref_copy(n, g)
                    copies[n] = g if swap(m.pdf_load_object(pdf, g), depth + 1) else 0
                if copies[n]:
                    put.append((i, copies[n]))
        if put:
            res = _deep(gets(o, "Resources"))
            mine = _deep(xs)
            for i, y in put:
                m.pdf_dict_put(mine, m.pdf_dict_get_key(xs, i), m.pdf_new_indirect(pdf, y, 0))
            m.pdf_dict_puts(res, "XObject", mine)
            m.pdf_dict_puts(o, "Resources", res)
        return bool(put)
    settle(doc, page.xref)
    one = m.pdf_load_object(pdf, page.xref)
    old = _deep(m.pdf_dict_gets(one, "Resources"))
    if not swap(one):
        return None

    def undo():
        m.pdf_dict_puts(one, "Resources", old)
    undo.x = new
    return undo


def _differ(a, b):
    """Whether two appearances differ. Rereading even the same image shifts glyph edge pixels slightly, so compare averages of 8-pixel blocks."""
    if a[1].shape != b[1].shape:
        return True
    h, w = (n // 8 * 8 for n in a[1].shape[:2])
    small = [s[:h, :w].reshape(h // 8, 8, w // 8, 8, -1).mean((1, 3)) for _, s in (a, b)]
    return bool((abs(small[0] - small[1]) > 12).any())


def plain(page, r):
    """The colour if the rectangle looks like a single colour, else None."""
    z = min(1, 1500 / max(r.width, r.height, 1))
    pm = page.get_pixmap(matrix=fitz.Matrix(z, z), clip=r, alpha=False)
    return WHITE if pm.width * pm.height == 0 else pm.pixel(0, 0) if pm.is_unicolor else None


def _clear_of(kept):
    """In documents with overlapping lines, when the centre of a character to erase also touches characters to keep (kept), function that finds a position touching only
    the character to erase. None if erasing at the centre is fine, False if there is no such position.
    The engine erases characters touching the inside of the character box minus a tenth of its border."""
    import numpy as np
    k = np.array(kept, float).reshape(-1, 4)
    w, h = (k[:, 2] - k[:, 0]) * .08, (k[:, 3] - k[:, 1]) * .08
    k = k + np.stack((w, h, -w, -h), 1)

    def aim(x0, y0, x1, y1, flat):
        near = k[(k[:, 0] < x1) & (k[:, 2] > x0) & (k[:, 1] < y1) & (k[:, 3] > y0)]
        free = lambda x, y: ~((near[:, 0] < x + .1) & (near[:, 2] > x - .1) & (near[:, 1] < y + .1) & (near[:, 3] > y - .1)).any(-1)
        cx, cy, w, h = (x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0
        if free(cx, cy):
            return None
        most = .35 if flat else .15  # For slanted characters the box corners lie outside the glyph

        def tries(c, size, sides):
            """Positions evenly spaced around centre c, and right beside the characters to keep. With tight letter spacing the gap to avoid the neighbour is very narrow."""
            v = np.concatenate([c + size * most * np.arange(-4, 5) / 4, sides[abs(sides - c) < size * .38][:40] if flat else []])
            return v[np.argsort(abs(v - c), kind="stable")]
        xs, ys = (tries(c, size, np.concatenate([near[:, i] - .12, near[:, i + 2] + .12])) for c, size, i in ((cx, w, 0), (cy, h, 1)))
        gx, gy = (v.ravel() for v in np.meshgrid(xs, ys))
        ok = np.flatnonzero(free(gx[:, None], gy[:, None]))
        if len(ok):
            i = ok[np.argmin(abs(gx[ok] - cx) / w + abs(gy[ok] - cy) / h)]
            return float(gx[i]), float(gy[i])
        return False
    return aim


def _strips(page, rects, wide=.1, see=None, lines=None):
    """Thin band passing only through the centres of characters in the rectangle. The engine erases even characters barely touching a rectangle, so this keeps the lines
    above and below from being erased too.
    If wide exceeds .1, only characters whose centre is inside are picked and widened on both sides by that fraction of the width. With see, see.lost decides which
    characters to erase instead of the rectangle.
    lines is the result of _written read beforehand."""
    out, lines, cut, see = [], _written(page) if lines is None else lines, see, see or _Under(rects, wide > .1)
    gone = lambda c: any(see.lost(r, c["origin"]) for r in (c["bbox"], c.get("ink")) if r)  # Whether this character is to be erased
    every = [c for ln in lines for s in ln["spans"] for c in s["chars"]]
    seen = _starts(page, [r + (-99, -99, 99, 99) for r in rects])
    for c in every:  # The engine finds characters to erase using boxes it computes itself; misread font units can make width and height about double
        ink, c["full"] = next(((tuple(ink), tuple(cell)) for ink, cell in seen(c["origin"])), (None, c.get("full", c["bbox"])))
        if ink and not cut and c["c"].strip() and fitz.Rect(c["bbox"]).is_empty:  # For glyphs recorded with zero width, also check where the shape is
            c["ink"] = ink
    aim = _clear_of([c["full"] for c in every if c["c"].strip() and not gone(c)]) if wide == .1 else None
    for ln in lines:
        flat, run = min(abs(ln["dir"][0]), abs(ln["dir"][1])) < .02, None
        for s in ln["spans"]:
            for c in s["chars"]:
                x0, y0, x1, y1 = c["full"]
                cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
                if gone(c) and (wide == .1 or c["c"].strip()):
                    w, h = (.1, .1) if wide == .1 else ((x1 - x0) * wide, (y1 - y0) * wide / 2)
                    spot = aim and aim(x0, y0, x1, y1, flat)
                    if spot is False and not c["c"].strip():  # A space may remain, so choose to protect the neighbouring character
                        run = None
                        continue
                    if spot:
                        out.append(fitz.Rect(spot[0] - .1, spot[1] - .1, spot[0] + .1, spot[1] + .1))
                        run = None
                        continue
                    me = fitz.Rect(cx - w, cy - h, cx + w, cy + h)
                    if run is None or not flat:
                        run = me
                        out.append(run)
                    else:
                        run |= me
                        out[-1] = run
                else:
                    run = None
    return out


WHITE = (255, 255, 255)
EDGE = 1  # Extra width (pt) covered around when erasing over an image
BIG = 2  # Images whose pixels appear larger than this (pt) are checked pixel by pixel for visibility


def bent(page):
    """Rectangles of things drawn with curves or slanted lines. Includes signatures and shapes, not table rules. Pages with many lines are slow, so counted once."""
    if not hasattr(page, "_bent"):
        slant = lambda k: k[0] == "c" or k[0] == "l" and min(abs(k[1].x - k[2].x), abs(k[1].y - k[2].y)) > 1
        page._bent = [fitz.Rect(g["rect"]) * page.rotation_matrix for g in page.get_drawings() if any(map(slant, g["items"]))]
    return page._bent


def text_only(page, rect):
    """Whether it is a place with text and no image. Deleting only text leaves background colour and lines intact. If drawings like signatures were enclosed to erase
    them too, they must be covered as well, so no."""
    r, m = fitz.Rect(rect), page.rotation_matrix
    return not any((fitz.Rect(i["bbox"]) * m).intersects(r) for i in page.get_image_info()) and bool(text_under(page, [r])) and not any(abs(s & r) > abs(s) * .5 for s in bent(page))


def alone(page):
    """Copy used for inspection while leaving the document untouched. (content, number of page within it)"""
    doc, n = page.parent, page.number
    if doc.get_ocgs():  # With layers, moving one page would reveal content that is turned off, so copy the whole document
        return doc.tobytes(), n
    with fitz.open() as one:
        copy_pages(one, doc, from_page=n, to_page=n)
        return one.tobytes(), 0


def _without_text(page, r, z):
    """Appearance without the text inside r. The document is left untouched; erase in a copy."""
    data, n = alone(page)
    with opened(stand(data, [n])) as d:
        from .ops import _hidden_layers
        off = _hidden_layers(d)
        merge_notes(d, [n], _partly(d, {n: [r]}, off), off)
        upright(d[n])
        erase(d[n], [r], images=False, lines=False)
        return d[n].get_pixmap(matrix=fitz.Matrix(z, z), clip=r + (-EDGE, -EDGE, EDGE, EDGE), alpha=False)


def links(page):
    """Links on the page [(rectangle, target)]. The target is (page, height within it) for a page of this document, or the address for web or email.
    Links that open other files or programs are not included."""
    out, ln = [], page.first_link
    while ln:
        uri, r = ln.uri or "", fitz.Rect(ln.rect)
        if uri.startswith("#"):
            try:
                n, _, y = page.parent.resolve_link(uri)
            except BAD:
                n, y = -1, 0
            if 0 <= n < len(page.parent):
                out.append((r, (int(n), 0.0 if y != y else float(y))))
        else:
            uri = re.sub(r"^file://(?=www\.)", "http://", uri)  # Address written without http
            if re.match(r"(?:https?://|mailto:)\S", uri, re.I):
                out.append((r, uri))
        ln = ln.next
    return out


def link_at(page, pt):
    """Target of the link at position pt on the page. If overlapping, the top one. None if there is none."""
    return next((to for r, to in reversed(links(page)) if pt in r), None)


def surround(page, rect):
    """Background to fill an erased part with. (colour, b"") if the colour is even, otherwise with an image to cover too. For text only, the appearance without text; for
    photos or blotchy scans, an image made by extending surrounding colours inward."""
    import numpy as np
    z, m = 3, 2
    r = fitz.Rect(rect) & page.rect
    if text_only(page, r):
        big = min(4, (2e7 / (r.width * r.height)) ** .5)
        try:
            pm, c = _without_text(page, r, big), math.ceil(EDGE * big)
            a = np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.stride)[:, :pm.width * 3].reshape(pm.height, pm.width, 3)[c:-c, c:-c].reshape(-1, 3)
            return "#%02x%02x%02x" % tuple(np.median(a, axis=0).astype(int)), b"" if (np.ptp(a, axis=0) <= 2).all() else pm.tobytes("png")
        except BAD:  # Documents that cannot be copied are covered with the surrounding colour
            pass
    pm = page.get_pixmap(matrix=fitz.Matrix(z, z), clip=r + (-m, -m, m, m), alpha=False)
    a = np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.stride)[:, :pm.width * 3].reshape(pm.height, pm.width, 3).astype(int)
    e = min(m * z - 1, max(1, min(a.shape[:2]) // 3))
    ring = np.concatenate([a[:e].reshape(-1, 3), a[-e:].reshape(-1, 3), a[:, :e].reshape(-1, 3), a[:, -e:].reshape(-1, 3)])
    key = (ring // 8) @ (1024, 32, 1)
    ks, n = np.unique(key, return_counts=True)
    color = np.median(ring[key == ks[n.argmax()]], axis=0).astype(int)
    hexa = "#%02x%02x%02x" % tuple(color)
    if (abs(ring - color).max(axis=1) <= 12).mean() >= .55:
        return hexa, b""

    def soft(v):  # Smooth so characters caught on the edge do not cause streaks
        for k, fn in ((61, np.median), (15, np.mean)):
            pad = np.pad(v, ((k // 2, k // 2), (0, 0)), "edge")
            v = fn(np.lib.stride_tricks.sliding_window_view(pad, k, axis=0), axis=-1)
        return v
    left, right, top, low = (soft(np.median(x, axis=ax)) for x, ax in ((a[:, :e], 1), (a[:, -e:], 1), (a[:e], 0), (a[-e:], 0)))
    h, w = a.shape[:2]
    y, x = np.mgrid[0:h, 0:w]
    ws = [1 / (x + 1), 1 / (w - x), 1 / (y + 1), 1 / (h - y)]
    got = sum(k[..., None] * v for k, v in zip(ws, (left[:, None], right[:, None], top[None], low[None]))) / sum(ws)[..., None]
    c = (m - EDGE) * z
    buf = io.BytesIO()
    Image.fromarray(got[c:h - c, c:w - c].clip(0, 255).astype(np.uint8)).save(buf, "PNG")
    return hexa, buf.getvalue()


def near_colors(page, rect, most=5):
    """Colours around the rectangle. Picks only distinguishable ones, widest first. The first is the surrounding background colour."""
    import numpy as np
    r = fitz.Rect(rect)
    for m in (3, 14):  # If there is no paper right beside it, look a little wider
        big = (r + (-m, -m, m, m)) & page.rect
        z = min(2, (2e6 / max(1, big.width * big.height)) ** .5)
        if big.is_empty:
            return ["#ffffff"]
        out = []
        for q in around(big, r):
            pm = page.get_pixmap(matrix=fitz.Matrix(z, z), clip=q, alpha=False)
            if pm.width and pm.height:
                out.append(np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.stride)[:, :pm.width * 3].reshape(-1, 3).astype(int))
        got = _main_colors(np.concatenate(out), most) if out else []
        if m == 3:
            first = got[:1]
    return (first + [c for c in got if not first or _far(c, first[0])])[:most] or ["#ffffff"]


def _far(a, b, d=26):
    """Whether two colours can be told apart by eye."""
    return max(abs(int(a[i:i + 2], 16) - int(b[i:i + 2], 16)) for i in (1, 3, 5)) >= d


def _main_colors(a, most):
    import numpy as np
    ks, at, n = np.unique((a // 8) @ (1024, 32, 1), return_inverse=True, return_counts=True)
    out = []
    for i in n.argsort()[::-1][:60]:
        if n[i] < len(a) * .004 and out:
            break
        c = "#%02x%02x%02x" % tuple(np.median(a[at.ravel() == i], axis=0).astype(int))
        if all(_far(c, x) for x in out):
            out.append(c)
        if len(out) == most:
            break
    return out


def mosaic(page, rect, block):
    """(average colour, PNG) of the rectangle turned into a mosaic. Cells smaller than glyphs stay readable, so enlarge cells for big text. A cell over text takes the
    colour behind the text and is darkened by chance: cells made from the ink of the glyphs narrow a short number in a known font down to a few guesses."""
    import numpy as np
    whole = fitz.Rect(rect)
    r = whole & page.rect
    if r.is_empty:  # Off the page
        return "#808080", b""
    chars = [c for cs in page_lines(page) for c in cs if c["c"].strip() and c["r"].intersects(r)]
    tall = max((c["size"] for c in chars if (c["r"].tl + c["r"].br) / 2 in r), default=0)
    block = min(max(block, tall * .7), max(whole.width, whole.height))
    pm = page.get_pixmap(matrix=fitz.Matrix(2, 2), clip=r, alpha=False)
    im = Image.new("RGB", (max(1, round(whole.width * 2)), max(1, round(whole.height * 2))), "white")  # Parts extending off the page are left white
    im.paste(Image.frombytes("RGB", (pm.width, pm.height), pm.samples), (round((r.x0 - whole.x0) * 2), round((r.y0 - whole.y0) * 2)))
    nx, ny = max(1, round(whole.width / block)), max(1, round(whole.height / block))
    a, rng = np.asarray(im.resize((nx, ny), Image.Resampling.BOX)).astype(float), np.random.default_rng()
    on = np.zeros((ny, nx), bool)
    for q in ((c["r"] + (-k, -k, k, k)) & r for c in chars for k in [c["size"] * .15]):  # Strokes reach a little beyond the recorded rectangle
        on[max(0, int((q.y0 - whole.y0) / whole.height * ny)):max(0, math.ceil((q.y1 - whole.y0) / whole.height * ny)),
           max(0, int((q.x0 - whole.x0) / whole.width * nx)):max(0, math.ceil((q.x1 - whole.x0) / whole.width * nx))] = True
    if on.any():
        px = np.asarray(im).astype(float)
        light = px @ (.299, .587, .114)
        h, w = light.shape
        tiles = {(i, j): (slice(i * h // ny, max(i * h // ny + 1, (i + 1) * h // ny)), slice(j * w // nx, max(j * w // nx + 1, (j + 1) * w // nx))) for i, j in zip(*np.nonzero(on))}
        every = np.concatenate([light[t].ravel() for t in tiles.values()])
        pale = np.median(every) >= every.mean()  # The background is what most of it is; the text is on the darker or the lighter side of that
        bare = a.copy()
        for k, t in tiles.items():  # The third of the cell farthest from the colour of the text. Glyphs do not fill two thirds of a cell
            order = np.argsort(light[t], axis=None)
            n = max(1, order.size * 3 // 10)
            bare[k] = px[t].reshape(-1, 3)[order[-n:] if pale else order[:n]].mean(axis=0)
        ink = (a - bare)[on].mean(axis=0)  # Only the colour of the text is taken from it
        a = bare + on[..., None] * ink / max(1, abs(ink).max()) * rng.uniform(20, 70, (ny, nx, 1))
    a = (a + rng.integers(-7, 8, (ny, nx, 1))).clip(0, 255).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(a).resize((nx * 8, ny * 8), Image.Resampling.NEAREST).save(buf, "PNG")  # Upscale so the viewer does not blur cell borders
    return "#%02x%02x%02x" % tuple(a.reshape(-1, 3).mean(axis=0).astype(int)), buf.getvalue()


def _under(c, rects, see=None):
    """Whether character c from page_lines is inside the rectangles. With see, whether it is to be erased when cropping."""
    if see:
        return see.lost(c["r"], c["o"])
    x, y = (c["r"].x0 + c["r"].x1) / 2, (c["r"].y0 + c["r"].y1) / 2
    return any(r.x0 <= x < r.x1 and r.y0 <= y < r.y1 for r in rects)


def text_under(page, rects, see=None):
    return "".join(c["c"] for cs in page_lines(page) for c in cs if c["c"].strip() and _under(c, rects, see))


class _Inks(fitz.mupdf.FzDevice2):
    """For each character drawn on the page, collect (inked rectangle, rectangle the engine checks when erasing, draw start position, width in the PDF, whether the font
    file width differs). Only those touching rects."""
    def __init__(self, rects):
        super().__init__()
        self.rects, self.out = rects, []
        for k in ("fill_text", "stroke_text", "clip_text", "clip_stroke_text", "ignore_text"):
            getattr(self, "use_virtual_" + k)()

    def _take(self, text, ctm):
        m = fitz.mupdf
        box = lambda r: fitz.Rect(r.x0, r.y0, r.x1, r.y1)
        whole = box(m.ll_fz_bound_text(text, None, ctm))
        near = [r for r in self.rects if whole.is_empty or r.intersects(whole)]  # Characters without shape are judged by their width
        span = text.head if near else None
        while span:
            t, items = span.trm, m.FzTextSpan(span)
            top, low = m.ll_fz_font_ascender(span.font), m.ll_fz_font_descender(span.font)
            top, low = (.9, -.1) if top < .001 else (top, low)
            for i in map(items.items, range(span.len)):
                at = m.ll_fz_concat(m.ll_fz_make_matrix(t.a, t.b, t.c, t.d, i.x, i.y), ctm)
                ink = box(m.ll_fz_bound_glyph(span.font, i.gid, at)) if i.gid >= 0 else fitz.Rect()
                if span.wmode or i.gid < 0:
                    continue
                wide = m.ll_fz_advance_glyph(span.font, i.gid, 0)  # Width in the font file; may differ from the PDF width (adv)
                cell = fitz.Rect(0, low, wide, top) * fitz.Matrix(at.a, at.b, at.c, at.d, at.e, at.f)
                see = (ink, cell) if wide > i.adv / 2 else (ink, cell, fitz.Rect(0, low, i.adv, top) * fitz.Matrix(at.a, at.b, at.c, at.d, at.e, at.f))
                if any(r.intersects(q) for r in near for q in see):
                    self.out.append((ink, cell, (at.e, at.f), i.adv, i.adv > .05 and abs(wide - i.adv) > .15 * i.adv))
            span = span.next

    def fill_text(self, ctx, text, ctm, *_):
        self._take(text, ctm)

    def stroke_text(self, ctx, text, stroke, ctm, *_):
        self._take(text, ctm)

    clip_text, clip_stroke_text, ignore_text = fill_text, stroke_text, fill_text


class _Fonts(fitz.mupdf.FzDevice2):
    """Collect into out the fonts used in the page text."""
    def __init__(self):
        super().__init__()
        self.out = {}
        for k in ("fill_text", "stroke_text", "clip_text", "clip_stroke_text", "ignore_text"):
            getattr(self, "use_virtual_" + k)()

    def fill_text(self, ctx, text, *_):
        m, span = fitz.mupdf, text.head
        while span:
            if int(span.font.this) not in self.out:
                self.out[int(span.font.this)] = m.FzFont(m.ll_fz_keep_font(span.font))
            span = span.next

    stroke_text = clip_text = clip_stroke_text = ignore_text = fill_text


def _inks(page, rects):
    """What _Inks collected from the page. Empty list if the page cannot be read."""
    m, inks = fitz.mupdf, _Inks(rects)
    try:
        m.fz_run_page_contents(page.this, inks, m.FzMatrix(), m.FzCookie())
        m.fz_close_device(inks)
    except BAD:
        return []
    return inks.out


def _starts(page, rects):
    """Function that takes a glyph draw start position (in text reading coordinates) and returns [(inked rectangle, rectangle the engine sees)] of the glyphs drawn
    there."""
    at, turn = {}, page.derotation_matrix
    for ink, cell, o, *_ in _inks(page, rects):
        o = fitz.Point(o) * turn
        at.setdefault((round(o.x), round(o.y)), []).append((o, ink * turn, cell * turn))

    def near(p):
        return [(ink, cell) for i in (-1, 0, 1) for j in (-1, 0, 1) for o, ink, cell in at.get((round(p[0]) + i, round(p[1]) + j), ()) if abs(o.x - p[0]) + abs(o.y - p[1]) < .3]
    return near


def astray(page, rects, see=None):
    """Rectangles of characters visible inside rects but not erased. The engine sees glyphs of zero width or drawn below the baseline as being elsewhere and cannot erase
    them. With see, characters touching that rectangle count as kept."""
    return [cell for ink, cell, _, adv, _ in _inks(page, rects) if not ink.is_empty and (adv < .001 or abs(ink & cell) < abs(ink) * .5) and any((ink.tl + ink.br) / 2 in r for r in rects) and not (see and ink.intersects(see))]


class _Clipped:
    """Characters cropped away and invisible. Passed to wipe instead of letters.Edge."""

    def __init__(self, page):
        read = lambda flags: {self._at(c["bbox"], c["origin"]) for ln in _written(page, flags) for s in ln["spans"] for c in s["chars"]}
        self.gone = read(_ALL_TEXT) - read(_ALL_TEXT | fitz.TEXT_CLIP)

    @staticmethod
    def _at(r, o):
        return tuple(round(v, 1) for v in (*o, r[0], r[2]))

    def lost(self, r, o):
        return self._at(r, o) in self.gone


def drop_clipped(page):
    """Erase characters that are cropped away and invisible."""
    see = _Clipped(page)
    if see.gone:
        wipe(page, [page.rect], None, False, False, see=see)


def _said_lines(page, rects):
    """page_lines without characters that overflow a field or annotation rectangle and are not visible on screen. Covering where they would be does not cover them. Page
    content characters are erased when covered even if invisible, so they are included."""
    but = _Clipped(page) if page.annot_xrefs() else None
    if but and but.gone:
        own = {tuple(round(v, 1) for v in at) for _, _, at, *_ in _inks(page, rects)}
        but.gone = {c for c in but.gone if c[:2] not in own}
    return page_lines(page, but)


def _across(lines, rects, see=None):
    """[(text, whether part of one number)] joining only the characters to remove from numbers and names split over several cells or lines, like a resident registration
    number written one digit per cell. Fewer than seven digits are taken as table figures and not joined."""
    from .textedit import _box, _str, cells, split_numbers
    hit = lambda c: _under(c, rects, see)
    some = [cs for cs in lines if len(s := _str(cs).strip()) == 1 or re.search(r"\d", s)]
    ys, out = sorted(cs[0]["o"].y for cs in some if any(c["c"].strip() and hit(c) for c in cs)), []
    if not ys:
        return out

    def near(cs):
        """Whether it is on the same line as the characters to remove, or the line just above or below."""
        y, i = cs[0]["o"].y, bisect(ys, cs[0]["o"].y)
        return min(abs(y - v) for v in ys[max(0, i - 1):i + 1]) < cs[0]["size"] * 4
    lines = [cs for cs in lines if near(cs)]
    for run in (*([c for cs in row for c in cs if c["c"].strip()] for row in cells(lines)), *split_numbers([(cs, _str(cs), _box(cs)) for cs in lines])):
        digits = sum(c["c"].isdigit() for c in run)
        if 0 < digits < 7:
            continue
        got = [(gone, "".join(c["c"] for c in cs).strip("-")) for gone, cs in groupby(run, key=hit)]
        out += [(s, digits > 0 and len(got) > 1 and not any("gap" in c for c in run)) for gone, s in got if gone and len(s) > 1]
    return out


def lines_under(page, rects, see=None, lines=None):
    """The characters to remove, joined per line with spaces intact. lines is the result of page_lines read beforehand."""
    lines = page_lines(page) if lines is None else lines
    out = {s for s, _ in _across(lines, rects, see)}
    for cs in lines:
        s = "".join(c["c"] if not c["c"].strip() or _under(c, rects, see) else "\n" for c in cs)
        out |= {w.strip() for w in s.split("\n") if w.strip()}
    return out


def halves_under(page, rects, see=None, lines=None):
    """Those characters to remove that are part of a Latin word, number or email address. Removing only SECRET from SECRET777 gives SECRET."""
    lines = page_lines(page) if lines is None else lines
    out = {s for s, half in _across(lines, rects, see) if half}
    for cs in lines:
        got = [(t, _under(c, rects, see)) for c in cs for t in c["c"]]
        text = "".join(t for t, _ in got)
        for g in [*re.finditer(r"[A-Za-z0-9]+", text), *_numbers(text)]:
            part = got[g.start():g.end()]
            if not all(hit for _, hit in part):
                out |= {"".join(t for t, _ in run) for hit, run in groupby(part, key=lambda v: v[1]) if hit}
    return out


def words_under(page, rects, lines=None):
    """Covered words. If several places on one line were covered, returns both each rectangle's text and the neighbouring ones joined."""
    lines = page_lines(page) if lines is None else lines
    out = {s for s, _ in _across(lines, rects)}
    for cs in lines:
        cs = [(c["c"], (c["r"].tl + c["r"].br) / 2) for c in cs if c["c"].strip()]
        got = [[mid in r for r in rects] for _, mid in cs]
        parts = ["".join(c for (c, _), g in zip(cs, got) if g[k]) for k in dict.fromkeys(g.index(True) for g in got if any(g))]  # From the leftmost rectangle
        out |= {"".join(parts[i:j]) for i in range(len(parts)) for j in range(i + 1, min(len(parts), i + 8) + 1)}
        out |= {"".join(c for (c, _), g in zip(cs, got) if g[k]) for k in range(len(rects))} | {"".join(c for (c, _), g in zip(cs, got) if any(g))}
    return out - {""}


def _put_picture(page, s):
    r, png = fitz.Rect(s.x, s.y, s.x + s.w, s.y + s.h), faded(s.png, s.alpha)
    if s.angle % 360:
        im = Image.open(io.BytesIO(png)).convert("RGBA")
        w0, h0 = im.size
        im = im.rotate(-s.angle, expand=True, resample=Image.Resampling.BICUBIC)
        c, w, h = (r.tl + r.br) / 2, s.w * im.width / w0, s.h * im.height / h0
        r = fitz.Rect(c.x - w / 2, c.y - h / 2, c.x + w / 2, c.y + h / 2)
        buf = io.BytesIO()
        im.save(buf, "PNG")
        png = buf.getvalue()
    page.insert_image(r, stream=png, keep_proportion=False)


def sink(page):
    """Height to add when writing text on a page cropped at top and bottom. The engine writes only text at a height off by the cropped amount."""
    m, c = page.mediabox, page.cropbox
    return c.y0 + c.y1 + m.y0 - m.y1


# Note icon: draws a speech bubble and three text lines sized to NOTE
_BUBBLE = ("q 0.888889 0 0 0.888889 0 0 cm .8 w 1 j 1 J .32 .32 .3 RG %g %g %g rg 3 5 m 4.2 5 l 4.2 1.4 l 8 5 l 15 5 l 16.2 5 17 5.8 17 7 c 17 15 l 17 16.2 16.2 17 15 17 c 3 17 l 1.8 17 1 16.2 1 15 c 1 7 l "
           "1 5.800 1.8 5 3 5 c b 4.5 13.600 m 13.5 13.600 l 4.5 11 m 13.5 11 l 4.5 8.400 m 10 8.400 l S Q")


@lru_cache(64)
def bubble(color):
    """Image of the note icon, used for on-screen drawing."""
    with fitz.open() as d:
        p = d.new_page(width=NOTE, height=NOTE)
        p.insert_text((0, 0), " ")
        d.update_stream(p.get_contents()[0], (_BUBBLE % rgb(color)).encode())
        return p.get_pixmap(matrix=fitz.Matrix(8, 8), alpha=True).tobytes()


def _put_note(page, i):
    """Add a note as an annotation readable in other PDF programs, and return its number. Shown on screen but not printed."""
    doc, a = page.parent, page.add_text_annot((i.x, i.y), i.text, icon="Comment")
    a.set_info(**{k: v for k, v in i.info.items() if k != "own"})  # own marks a note added directly by this program
    a.set_colors(stroke=rgb(i.color))
    a.update()
    a.set_flags(fitz.PDF_ANNOT_IS_NO_ZOOM | fitz.PDF_ANNOT_IS_NO_ROTATE)
    x = int(_key(doc, a.xref, "AP/N")[1].split()[0])
    doc.update_stream(x, (_BUBBLE % rgb(i.color)).encode())
    doc.xref_set_key(x, "BBox", f"[0 0 {NOTE} {NOTE}]")
    doc.xref_set_key(x, "Matrix", "[1 0 0 1 0 0]")
    return a.xref


def said_in(a):
    """Text written in annotation a."""
    return clean_text(a.info.get("content") or "").replace("\r\n", "\n").replace("\r", "\n").strip()


def sign_note(author):
    """Author and time to record on a new note. The engine's get_pdf_now writes Korea's time zone, which once used daylight saving, off by one hour."""
    z = f"{datetime.now().astimezone():%Y%m%d%H%M%S%z}"
    now = f"D:{z[:17]}'{z[17:19]}'"
    return {**({"title": author} if author else {}), "creationDate": now, "modDate": now, "own": "1"}


def when_said(info):
    """Time the note was written, converted to this PC's time zone. Includes the year if not this year. Empty string if missing or malformed."""
    m = re.match(r"D:(\d{4})(\d\d)(\d\d)(\d\d)(\d\d)(?:\d\d)?(?:(Z)|([+-])(\d\d)'?(\d\d)?)?", info.get("creationDate") or info.get("modDate") or "")
    if not m:
        return ""
    try:
        t = datetime(*map(int, m.groups()[:5]))
        if m[6] or m[7]:
            t = t.replace(tzinfo=timezone((-1 if m[7] == "-" else 1) * timedelta(hours=int(m[8] or 0), minutes=int(m[9] or 0)))).astimezone()
    except (ValueError, OverflowError, OSError):
        return ""
    return (f"{t.year}년 " if t.year != datetime.now().year else "") + f"{t.month}월 {t.day}일 {'오후' if t.hour > 11 else '오전'} {t.hour % 12 or 12}:{t.minute:02d}"


def said_by(info):
    """Author of the note."""
    return " ".join(clean_text(info.get("title") or "").split())[:60]


def signature(info):
    """Author and time shown above the note text."""
    return ", ".join(x for x in (said_by(info), when_said(info)) if x)


def memos(page, signed=False):
    """Notes on the page [(rectangle, text, xref, whether editable)]. Includes text written on other marks such as highlights. Replies are appended below the original
    note's text.
    With signed, [(annotation info, text)] is added at the end."""
    every, out = {a.xref: a for a in page.annots()}, {}
    to = {x: a.irt_xref for x, a in every.items() if a.irt_xref in every}  # {reply: note replied to}. A reply may be stored before the original note

    def top(x):
        """The very first note, found by following replies back."""
        seen = [x]
        while to.get(seen[-1], x) not in seen:
            seen.append(to[seen[-1]])
        return min(seen) if seen[-1] in to else seen[-1]  # Some broken documents record notes as replies to each other
    for x, a in sorted(every.items(), key=lambda i: i[0] in to):
        if a.type[0] == fitz.PDF_ANNOT_FREE_TEXT or a.flags & (fitz.PDF_ANNOT_IS_HIDDEN | fitz.PDF_ANNOT_IS_NO_VIEW):
            continue
        s = said_in(a)
        one = out.setdefault(top(x), (a, [], []))
        one[1].extend([s] if s else [])
        one[2].extend([(a.info, s)] if s or a.type[0] == fitz.PDF_ANNOT_TEXT else [])
    tied = {*to, *to.values()}  # An original note with replies, even hidden ones, cannot be edited
    return [(fitz.Rect(a.rect) * page.rotation_matrix, "\n\n".join(ss), a.xref, a.type[0] == fitz.PDF_ANNOT_TEXT and a.xref not in tied, *([said] if signed else [])) for a, ss, said in out.values() if ss or a.type[0] == fitz.PDF_ANNOT_TEXT]


def as_note(page, a, text, x, color=NOTE_COLOR):
    """Note that can re-add text written in annotation a as a note. x is the horizontal position to place it on screen."""
    info = {k: v for k in ("title", "subject", "creationDate", "modDate") if (v := a.info[k])}
    y = (fitz.Rect(a.rect) * page.rotation_matrix).y0
    return Note(page.number, max(0, min(x, page.rect.width - NOTE)), max(0, min(y, page.rect.height - NOTE)), text, color, info=info)


def take_memo(data, n, x):
    """Content of page n without note x, and a Note that can be placed again."""
    with opened(data) as d:
        number_notes(d, [n])
        p = d[n]
        a = next(a for a in p.annots() if a.xref == x)
        c = a.colors.get("stroke") or ()
        color = "#%02x%02x%02x" % tuple(round(v * 255) for v in c) if len(c) == 3 else NOTE_COLOR
        note = as_note(p, a, next(s for _, s, y, _ in memos(p) if y == x), (fitz.Rect(a.rect) * p.rotation_matrix).x0, color)
        drop_notes(p, lambda a: a.xref == x)
        return dump(d), note


def _put(page, i, small):
    """Draw one item other than a cover on the page."""
    if isinstance(i, Picture):
        if isinstance(i, Patch):
            from .patch import burn, say
            if not burn(page, i):
                _put_picture(page, i)
            say(page, i)
        else:
            _put_picture(page, i)
    elif isinstance(i, Note):
        _put_note(page, i)
    elif isinstance(i, Ink) and len(i.points) > 1:
        sh, a, b = page.new_shape(), i.points[0], i.points[-1]
        box = fitz.Rect(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
        ring, alpha = i.kind in ("rect", "oval"), .35 if i.marker else i.alpha
        if i.kind not in PLAIN:
            from . import shapes
            ring = shapes.joined(i)
            shapes.put(sh, i)
        elif i.kind == "rect":
            sh.draw_rect(box)
        elif i.kind == "oval":
            sh.draw_oval(box)
        elif i.kind == "arrow":
            p, q = arrow_head(a, b, i.width)
            sh.draw_polyline([fitz.Point(p) for p in (a, b)])
            sh.draw_polyline([fitz.Point(x) for x in (p, b, q)])
        else:
            sh.draw_polyline([fitz.Point(p) for p in i.points])
        sh.finish(color=rgb(i.color), fill=rgb(i.fill) if i.fill and ring else None, width=i.width, lineCap=1, lineJoin=1, closePath=ring and i.kind not in PLAIN,
                  stroke_opacity=alpha, fill_opacity=alpha)
        sh.commit()
    elif isinstance(i, Text):
        k = fonts.by_menu(i.font, i.bold)
        tw, low, c = fitz.TextWriter(page.rect), sink(page), middle(i)
        for j, (dx, line) in enumerate(rows_of(i)):
            x = i.x + dx
            for s, key in fonts.runs(line, *k) if line else ():
                tw.append((x, i.y + (fonts.ascent(*k) + j * LINE) * i.size + low), s, small[key], i.size)
                x += fonts.width(s, *key) * i.size
        tw.write_text(page, color=rgb(i.color), opacity=i.alpha if i.alpha < 1 else -1, morph=(c + (0, low), fitz.Matrix(-i.angle)) if i.angle % 360 else None)


def worded(m):
    """The Text to draw inside cover m for its label. None if there is none or the cover is too small. Its size depends only on the cover, never on what was covered."""
    s = m.label.strip()
    if not s or m.erase or m.png or m.block:
        return None
    key = fonts.by_menu("맑은 고딕", True)
    wide = fonts.width(s, *key)
    size = min(14, m.h * .62, (m.w - 4) / max(wide, .1))
    if size < 5:
        return None
    r, g, b = rgb(m.color)
    return Text(m.page, m.x + (m.w - wide * size) / 2, m.y + (m.h - size * LINE) / 2, s, "맑은 고딕", size, "#000000" if .299 * r + .587 * g + .114 * b > .5 else "#ffffff", True)


def _box(m):
    return fitz.Rect(m.x, m.y, m.x + m.w, m.y + m.h)


def _outside(i, rects):
    """On save, keep only the parts of pen lines outside rectangles covered later. Shapes are added as they are and then cut along with the page content. When copying,
    shapes.uncovered makes an image."""
    big = [r + (-i.width / 2, -i.width / 2, i.width / 2, i.width / 2) for r in rects]
    if i.kind not in ("", "line") or not any(p in r for r in big for p in _dense(i.points)):
        return [i]
    out, run = [], []
    for p in _dense(i.points):
        if any(p in r for r in big):
            out, run = out + [run], []
        else:
            run.append(p)
    return [replace(i, points=r) for r in [*out, run] if len(r) > 1]


def _dense(points):
    """Fill in so points are no more than 2pt apart."""
    out = list(points[:1])
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        k = max(1, int(max(abs(x1 - x0), abs(y1 - y0)) / 2))
        out += [(x0 + (x1 - x0) * j / k, y0 + (y1 - y0) * j / k) for j in range(1, k + 1)]
    return out


def _touches(a, b, r):
    """Whether the line segment passes through the rectangle."""
    t0, t1 = 0, 1
    for p, d, lo, hi in ((a.x, b.x - a.x, r.x0, r.x1), (a.y, b.y - a.y, r.y0, r.y1)):
        if abs(d) < 1e-6:
            if not lo < p < hi:
                return False
            continue
        u, v = sorted(((lo - p) / d, (hi - p) / d))
        t0, t1 = max(t0, u), min(t1, v)
    return t0 < t1


def _bent(k):
    """Whether it is a curve or slanted line. Scanned tables have slightly tilted rules, so judge relative to length."""
    if k[0] != "l":
        return k[0] == "c"
    x, y = abs(k[1].x - k[2].x), abs(k[1].y - k[2].y)
    return min(x, y) > .05 * max(x, y)


def _segments(k):
    """Line segments making up one drawing element."""
    if k[0] == "c":
        a, b, c, d = k[1:5]
        ps = [a * (1 - t) ** 3 + b * 3 * t * (1 - t) ** 2 + c * 3 * t * t * (1 - t) + d * t ** 3 for t in (i / 16 for i in range(17))]
        return list(zip(ps, ps[1:]))
    return [(k[1], k[2])] if k[0] == "l" else []


TILES = 64  # A tile repeated more than this many times is a background pattern that shows the same content outside the covered area


def _lines(page):
    """Lines and shapes drawn on the page. Background patterns such as hatching or dots are excluded. The engine reports one tile of a pattern at a page corner
    regardless of where it was painted."""
    doc, was = page.parent, {}
    for x in reach(doc, map(int, re.findall(r"(\d+) 0 R", _value(doc, _holder(doc, page.xref, "Resources"), "Resources")))):
        if _key(doc, x, "PatternType")[1] == "1" and _is_stream(doc, x):
            w, h = ((_nums(_value(doc, x, k)) or [0])[0] for k in ("XStep", "YStep"))
            a, b, c, d = (_nums(_value(doc, x, "Matrix")) or (1, 0, 0, 1))[:4]
            if abs(w * h * (a * d - b * c)) * TILES < abs(page.rect):
                was[x] = doc.xref_object(x, compressed=True), doc.xref_stream_raw(x)
                doc.update_stream(x, b" ")
    try:
        return page.get_drawings()
    finally:
        for x, (text, raw) in was.items():
            doc.update_object(x, text)
            doc.update_stream(x, raw, compress=False)
            doc.update_object(x, text)


def crossed(page, rects):
    """Whether a signature or shape line crosses the rectangle. Table rules are ignored."""
    for g in _lines(page):
        near = [r for r in rects if fitz.Rect(g["rect"]).intersects(r)]
        if near and any(map(_bent, g["items"])) and any(_touches(a, b, r) for k in g["items"] for a, b in _segments(k) for r in near):
            return True
    return False


def _covered(items):
    """Rectangles of covers that paint with colour or pattern rather than only deleting text."""
    bare = _bare(items)
    return [_box(m) for k, m in enumerate(items) if isinstance(m, Mask) and k not in bare]


def _bare(items):
    """Order numbers of erases that only need text deleted. If moved, or over an earlier added image or line, cover as shown on screen."""
    out, low = set(), []
    for k, i in enumerate(items):
        if isinstance(i, Text):
            continue
        if isinstance(i, Ink):
            (x0, y0, x1, y1), w = _around(i), i.width
            r = fitz.Rect(x0 - w, y0 - w, x1 + w, y1 + w)
        else:
            w = max(i.w, i.h) if getattr(i, "angle", 0) else 0
            r = _box(i) + (-w, -w, w, w)
        if getattr(i, "png", b"") and tuple(getattr(i, "spot", ())) == (i.x, i.y, i.w, i.h) and not any(r.intersects(q) for q in low):
            out.add(k)
        else:
            low.append(r)
    return out


def unseen(w):
    """Whether it is a form field hidden from view on screen."""
    return bool(_flags(w.parent.parent, w.xref) & 34)


def _solid(w):
    """Whether it is a form field with a background colour or a value. Digital signatures are excluded."""
    return w.field_type != fitz.PDF_WIDGET_TYPE_SIGNATURE and bool(w.fill_color or w.field_value not in (None, "", "Off", False))


def covers(w):
    """Whether it is a form field that hides what was added to the page content. Fields are drawn above page content."""
    return _solid(w) and not unseen(w)


def refilled(r, items):
    """Whether the value of a form field in rectangle r was newly filled or cleared. A manually added input overlapping the field does not count."""
    at = [map(float, i.group.split(":")[1:]) for i in items if getattr(i, "group", "").count(":") == 2]  # Top left of the filled field
    return any(abs(r.x0 - x) < 1.5 and abs(r.y0 - y) < 1.5 for x, y in at)


def rows_of(i):
    """[(distance from the left edge, line)] of added text i."""
    ls, k = i.text.split("\n"), {"center": .5, "right": 1}.get(i.align, 0)
    if not k or len(ls) < 2:
        return [(0, s) for s in ls]
    key = fonts.by_menu(i.font, i.bold)
    wide = [fonts.width(s, *key) * i.size for s in ls]
    return [((max(wide) - w) * k, s) for w, s in zip(wide, ls)]


def text_size(i):
    """(width, height) of added text i before it is rotated."""
    ls, key = i.text.split("\n"), fonts.by_menu(i.font, i.bold)
    return max(4, max(fonts.width(s, *key) for s in ls) * i.size), len(ls) * i.size * LINE


def middle(i):
    """Point that added text i turns around."""
    w, h = text_size(i)
    return fitz.Point(i.x + w / 2, i.y + h / 2)


def turned(i, r):
    """Bounds of rectangle r after it turns together with text i. r is where it would be if i were not rotated."""
    return tuple(fitz.Rect(r).quad.morph(middle(i), fitz.Matrix(i.angle)).rect) if i.angle % 360 else r


def _text_box(i):
    """Rectangle occupied by added text i."""
    ls, key = i.text.split("\n"), fonts.by_menu(i.font, i.bold)
    return fitz.Rect(turned(i, (i.x, i.y, i.x + max(fonts.width(s, *key) for s in ls) * i.size, i.y + len(ls) * i.size * LINE)))


def over(i, r):
    """Whether what goes into the page content touches rectangle r. For pens and shapes, only where lines pass; filled shapes include the filled area. Covers that erase
    page content, and notes placed above it like fields, count as not touching."""
    if isinstance(i, (Mask, Note)):
        return False
    if isinstance(i, Ink):
        from . import shapes
        runs, k = shapes.strands(i), i.width / 2
        if shapes.filled(i) and shapes.inside(runs[0], (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2):
            return True
        return any(p in r + (-k, -k, k, k) for ps in runs for p in _dense(ps))
    if isinstance(i, Text):
        if not r.intersects(_text_box(i)):
            return False
        back = fitz.Rect(r).quad.morph(middle(i), fitz.Matrix(-i.angle)).rect  # Two rectangles are apart only if they are apart along the sides of one of them
        return not i.angle % 360 or back.intersects(_text_box(replace(i, angle=0)))
    b = _box(i)
    return r.intersects(b.quad.morph((b.tl + b.br) / 2, fitz.Matrix(i.angle)).rect) and _inked(i, r)


@lru_cache(8)
def _solid_part(png):
    """Pixels of the image that are not fully transparent. None if there are no transparent pixels."""
    with Image.open(io.BytesIO(png)) as im:
        a = im.convert("RGBA").getchannel("A").point(lambda v: 255 if v else 0)
    return a if a.getextrema()[0] == 0 else None


def _inked(i, r):
    """Whether non-transparent pixels of image i touch rectangle r."""
    a = _solid_part(i.png)
    if a is None:
        r = fitz.Rect(r).quad.morph(fitz.Point(i.x + i.w / 2, i.y + i.h / 2), fitz.Matrix(-i.angle)).rect
        return r.intersects(_box(i))
    from PIL import ImageDraw
    c, back, kx, ky = fitz.Point(i.x + i.w / 2, i.y + i.h / 2), fitz.Matrix(-i.angle), a.width / i.w, a.height / i.h
    q = fitz.Rect(r).quad.morph(c, back)
    at = [((p.x - i.x) * kx, (p.y - i.y) * ky) for p in (q.ul, q.ur, q.lr, q.ll)]
    xs, ys = zip(*at)
    box = max(0, math.floor(min(xs))), max(0, math.floor(min(ys))), min(a.width, math.ceil(max(xs))), min(a.height, math.ceil(max(ys)))
    if box[0] >= box[2] or box[1] >= box[3]:
        return False
    spot = Image.new("L", (box[2] - box[0], box[3] - box[1]))
    ImageDraw.Draw(spot).polygon([(x - box[0], y - box[1]) for x, y in at], fill=255)
    return bool(ImageChops.darker(a.crop(box), spot).getbbox())


def _opaque(a):
    """Whether it is an annotation that hides what was added to the page content, such as a text box with a background, a shape or a stamp. Shapes and stamps with a memo
    are excluded so the memo is not lost."""
    kind, c = a.type[0], a.colors
    return not a.flags & 2 and (kind == fitz.PDF_ANNOT_FREE_TEXT and bool(c["stroke"]) or not a.info["content"]
                                and (kind == fitz.PDF_ANNOT_STAMP or kind in (fitz.PDF_ANNOT_SQUARE, fitz.PDF_ANNOT_CIRCLE, fitz.PDF_ANNOT_POLYGON) and bool(c["fill"])))


def _strayed(i, r):
    """Whether text filled into a field and then moved touches field r, which is not its own. Slightly grazing an adjoining cell does not count."""
    if not isinstance(i, Text) or i.group.count(":") != 2 or refilled(r, [i]):
        return False
    q = r & _text_box(i)
    return not q.is_empty and q.height > i.size * .25 and q.width > 2


def _uncover(doc, items, off=(), part=()):
    """Remove newly filled fields and fields and annotations hiding added items. Where a stamp or pen line crosses them or only part is covered, first put their
    appearance into the page content. True if a field was removed. off is the numbers of layers turned off; fields and annotations in them are invisible and left
    alone. part is the numbers of partly covered ones."""
    hid = lambda x: _on_layer(doc, x, off)
    gone, keep = {}, set()
    number_notes(doc, {i.page for i in items})
    for n in {i.page for i in items}:
        mine, page = [i for i in items if i.page == n], doc[n]
        laid = [i for i in mine if not isinstance(i, (Mask, Note)) and not (isinstance(i, Text) and not i.text.strip())]  # Notes sit above the page content like fields and annotations
        free = [i for i in laid if not (isinstance(i, Text) and i.group)]
        written = [(r.tl + r.br) / 2 for r in (_text_box(i) for i in free if isinstance(i, Text))]  # Centre of text written with the text tool; if written on a field, it is that field's value
        for w in page.widgets() or []:
            old = _solid(w) and w.field_type in (fitz.PDF_WIDGET_TYPE_TEXT, fitz.PDF_WIDGET_TYPE_COMBOBOX) and refilled(w.rect, [i for i in mine if isinstance(i, Text)])
            full = w.field_type != fitz.PDF_WIDGET_TYPE_SIGNATURE and refilled(w.rect, laid)  # If even empty fields stay, what the recipient types there would overlap the value in the page content
            full |= w.field_type in (fitz.PDF_WIDGET_TYPE_TEXT, fitz.PDF_WIDGET_TYPE_COMBOBOX) and any(p in w.rect for p in written) and not unseen(w) and not hid(w.xref)
            if old or full or covers(w) and not hid(w.xref) and (any(over(i, w.rect) for i in free) or any(_strayed(i, w.rect) for i in laid)):
                gone.setdefault(n, set()).add(w.xref)
                keep |= set() if old or hid(w.xref) or not _solid(w) and not w.border_color else {w.xref}
            elif w.xref in part:
                gone.setdefault(n, set()).add(w.xref)
                keep.add(w.xref)
        if laid:
            said = {a.irt_xref for a in notes_on(page)}  # Removing an annotation with replies also removes the replies
            keep |= {a.xref for a in notes_on(page) if a.xref and a.xref not in said and _opaque(a) and not hid(a.xref) and any(over(i, seen_box(a)) for i in laid)}
        keep |= {a.xref for a in notes_on(page) if a.xref in part}
        low = _below(doc, [n], part, off) - keep
        for a in [a for a in notes_on(page) if a.xref in low]:
            _leave_memo(page, a, page.rect)
        if low:
            gone.setdefault(n, set()).update(low & {x for x, kind, _ in _boxes(page) if kind == fitz.PDF_ANNOT_WIDGET})
            keep |= low
    if keep:
        from .ops import _keep_look
        _keep_look(doc, keep)
    for n in {i.page for i in items} if gone or keep else ():
        page = doc[n]
        drop_widgets(page, lambda w: w.xref in gone.get(n, ()))
        drop_notes(page, lambda a: a.xref in keep)
    return bool(gone)


class _Tokens:
    """Split a content stream into strings, numbers, names and operators. Comments are skipped, and strings with multiply nested parentheses count as one."""
    _one = re.compile(rb"\((?:\\.|[^\\()])*\)|%[^\r\n]*|<<|>>|<[0-9A-Fa-f\0\s]*>|\[|\]|/[^\0\s()<>\[\]{}/%]*|[^\0\s()<>\[\]{}/%]+|\(", re.S)
    _paren = re.compile(rb"\\.|[()]", re.S)
    _lines = re.compile(rb"(?:\s*+(?:[-+.\d]++\s++)*+(?:re|cm|rg|RG|f\*|W\*|[BbfW]\*|[mlcvyhSsfFBbnWwJjMigGkK])(?=\s))++")

    class Piece:
        def __init__(self, raw, a, b):
            self.a, self.b, self.raw = a, b, raw[a:b]

        def __getitem__(self, k):
            return self.raw

        def start(self):
            return self.a

        def end(self):
            return self.b

    def past_lines(self, raw, pos):
        """Where the run from pos of only lines, colours and positions ends. When looking only for text, skip content with very many lines, like drawings, without reading
    each one. Not called while reading operands of an operator."""
        m = self._lines.match(raw, pos)
        return m.end() if m else pos

    def search(self, raw, pos=0):
        while m := self._one.search(raw, pos):
            t = m[0]
            if t[:1] == b"%":
                pos = m.end()
                continue
            if t != b"(":
                return m
            deep, end = 0, len(raw)
            for p in self._paren.finditer(raw, m.start()):
                deep += {b"(": 1, b")": -1}.get(p[0], 0)
                if not deep:
                    end = p.end()
                    break
            return self.Piece(raw, m.start(), end)
        return None

    def finditer(self, raw):
        pos = 0
        while m := self.search(raw, pos):
            yield m
            pos = m.end()

    def findall(self, raw):
        return [m[0] for m in self.finditer(raw)]


TOKEN = _Tokens()
_NUMBER = re.compile(rb"[-+.\d]+")
_STATE = {b"cm", b"gs", b"cs", b"CS", b"sc", b"scn", b"SC", b"SCN", b"rg", b"RG", b"ri", b"g", b"G", b"k", b"K", b"w", b"J", b"j", b"M", b"d", b"i",
          b"m", b"l", b"c", b"v", b"y", b"h", b"re", b"W", b"W*", b"n", b"BT", b"ET", b"Tf", b"Td", b"TD", b"Tm", b"T*", b"Tc", b"Tw", b"Tz", b"TL", b"Ts", b"Tr"}  # Operators that only set colour, transparency, position or clip shape and draw nothing


def is_value(t):
    """Whether it is an operand rather than an operator. Called hundreds of thousands of times on drawings, so operators starting with a letter are filtered out
    first."""
    a = t[:1]
    return t in (b"true", b"false", b"null") if a.isalpha() else a in b"(<[]/>" or bool(_NUMBER.fullmatch(t))


def _drop_idle(raw, empty, sets):
    """Remove parts of the content stream that draw nothing. empty is the names of forms with empty content, and sets is the entries each transparency setting defines.
    If names of patterns and transparency groups used by fully covered shapes remain in the content, they are not dropped from the resource list."""
    cut, swap, args, pos, stack, idle = [], {}, [], 0, [], []  # stack is [start, whether drawn inside, previous idle] for unclosed q; idle is transparency settings with nothing drawn since they were set
    while m := TOKEN.search(raw, pos):
        t, pos = m[0], m.end()
        if is_value(t):
            args.append(m)
            continue
        start = args[0].start() if args else m.start()
        name = args[-1][0][1:] if args and args[-1][0][:1] == b"/" else None
        if t == b"q":
            stack.append([start, False, idle])
            idle = []
        elif t == b"Q":
            if stack:
                begin, drew, idle = stack.pop()
                if not drew:
                    cut.append((begin, pos))
                else:
                    idle = []
                    if stack:
                        stack[-1][1] = True
        elif t == b"Do" and name in empty:
            cut.append((start, pos))
        elif t == b"gs" and name in sets:
            cut += [(a, b) for a, b, k in idle if sets[k] <= sets[name]]  # Set again before being used
            swap |= {(a, b): k for a, b, k in idle if not sets[k] <= sets[name] and "SMask" in sets[k] & sets[name]}  # If other entries such as opacity are set too, switch to a setting without just the transparency group
            idle = [i for i in idle if not sets[i[2]] <= sets[name]] + [(start, pos, name)]
        elif t not in _STATE:
            if t == b"BI":  # Image placed directly inside the stream
                end = re.compile(rb"\sEI(?=\s|$)").search(raw, pos)
                if not end:
                    return raw
                pos = end.end()
            idle = []
            if stack:
                stack[-1][1] = True
        args = []
    out, at = [], 0
    for a, b in sorted({*cut, *swap}):
        if a >= at:
            out += [raw[at:a], b" " if (a, b) in cut else b"/Yr" + swap[a, b] + b" gs"]
        at = max(at, b)
    return b"".join(out) + raw[at:]


def _forget_shown(doc, was, pages):
    """Empty those images, forms and patterns used by covered pages (was) that no page uses any more, so the pre-cover content does not stay in the file even if
    referenced elsewhere."""
    m = fitz.mupdf
    pdf, at = m.pdf_document_from_fz_document(doc), m.pdf_dict_gets
    for page in [doc[n] for n in pages]:
        res = at(m.pdf_load_object(pdf, _holder(doc, page.xref, "Resources")), "Resources")
        empty = {f[1].encode("utf-8", "surrogateescape") for f in page.get_xobjects() if not f[2] and f[0] in _streams(doc, [f[0]]) and not stream(doc, f[0]).strip()}
        sets = {}
        for gs in [at(res, "ExtGState")]:
            for i in range(m.pdf_dict_len(gs)):
                one = m.pdf_dict_get_val(gs, i)
                sets[m.pdf_to_name(m.pdf_dict_get_key(gs, i)).encode("utf-8", "surrogateescape")] = {m.pdf_to_name(m.pdf_dict_get_key(one, k)) for k in range(m.pdf_dict_len(one))} - {"Type"}
        if empty or sets or m.pdf_dict_len(at(res, "Pattern")):
            for x in contents(page):
                raw = stream(doc, x)
                new = _drop_idle(raw, empty, sets)
                if new != raw:
                    doc.update_stream(x, new)
                    settle(doc, page.xref)
                    mine = at(m.pdf_load_object(pdf, page.xref), "Resources")
                    for k in sets:
                        if b"/Yr" + k + b" gs" in new:
                            one = _deep(at(at(mine, "ExtGState"), k.decode("utf-8", "surrogateescape")))
                            m.pdf_dict_dels(one, "SMask")
                            m.pdf_dict_puts(at(mine, "ExtGState"), "Yr" + k.decode("utf-8", "surrogateescape"), one)
    own_resources(doc, pages)
    for x in was - reach(doc, map(doc.page_xref, range(len(doc)))):
        if _key(doc, x, "Subtype")[1] in ("/Image", "/Form") or _key(doc, x, "PatternType")[0] != "null":
            doc.update_object(x, "<<>>")
            if _is_stream(doc, x):
                doc.update_stream(x, b"")


def render(data, items, draft=False):
    """Return PDF content with the added items applied in the order added. A cover also erases text and images added before it, and leaves later ones on top.
    With draft, the result is only used to read on-screen colours and is not saved, so images are not recompressed."""
    if any(isinstance(i, Text) and i.group.count(":") == 2 for i in items):
        from .calc import keep
        data, items = keep(data, items)
    if any(getattr(i, "label", "") for i in items if isinstance(i, Ink)):  # Dimensions are added split into lines and text
        from .shapes import spread
        items = spread(items)
    if any(isinstance(i, Mask) for i in items):
        with opened(data) as doc:
            form = _key(doc, doc.pdf_catalog(), "AcroForm")[0] != "null"
        if form:
            from .calc import veil
            data = veil(data, items)
    given, items = items, [i for i in items if not isinstance(i, Text) or i.text.strip()]
    if not items and not any(i.group for i in given):  # Empty text put in a field marks that the form field's value was cleared
        return data
    masks = [i for i in items if isinstance(i, Mask)]
    data, layers = stand(data, {i.page for i in given}), None
    base = data
    with opened(data) as doc:
        from .ops import _hidden_layers
        off = _hidden_layers(doc)
    if masks:
        with opened(data) as doc:  # Temporarily turn all layers on so characters in hidden layers can be found and erased too
            kind, layers = doc.xref_get_key(doc.pdf_catalog(), "OCProperties")
            if kind == "null":
                layers = None
            else:
                doc.xref_set_key(doc.pdf_catalog(), "OCProperties", "null")
                data = doc.tobytes()
    with opened(data) as doc:
        n, sums = len(doc), None
        for x in {doc.page_xref(i.page) for i in given}:
            part_resources(doc, x)
        form = _key(doc, doc.pdf_catalog(), "AcroForm")[0] != "null"
        if form:
            from .calc import counted, uncount
            sums = counted(doc)
        used, small, hidden, gone, halves, shown, left, also, stray, part = {}, {}, set(), set(), set(), set(), set(), set(), {}, set()  # left is pages where covered content could not be cut out, and stray, among those, the rectangles of characters the engine failed to erase
        if masks:
            from .glyphs import trim
            from .lines import cut, desks, put_away
            from .ops import back_to_jpeg, jpegs
            from .shared import clear
            drop_private_data(doc)
            number_notes(doc, {m.page for m in masks})
            own_resources(doc)
            olds = jpegs(doc, {m.page for m in masks} | {i.page for i in items if isinstance(i, Patch)})
            shown = reach(doc, {doc.page_xref(m.page) for m in masks})
            spots = {n: rects for n in sorted({m.page for m in masks}) for rects in [_covered([i for i in items if i.page == n])] if rects}
            desk = desks(doc)
            for num in spots:  # Erasing shared content first would make it impossible to read what was covered
                page, under = doc[num], [i for i in items if i.page == num and isinstance(i, Mask)]
                lines = _said_lines(page, [_box(i) for i in under])
                hidden |= words_under(page, [_box(i) for i in under if not i.erase], lines)
                gone |= lines_under(page, [_box(i) for i in under], lines=lines)
                halves |= halves_under(page, [_box(i) for i in under], lines=lines)
            page = None
            holes = {n: [_box(m) for m in masks if m.page == n] for n in {m.page for m in masks}}
            part = _partly(doc, holes, off)
            for num in holes:
                for bare in {m.erase for m in masks if m.page == num}:
                    notes, fields = said_under(doc[num], [_box(m) for m in masks if m.page == num and m.erase == bare], part)
                    hidden |= {g[0] for s in notes for g in _numbers(s)} if bare else {"".join(s.split()) for s in notes}
                    gone |= {*notes, *fields}
            also, left = clear(doc, spots, desk) if spots else (set(), set())
            also |= _wipe_beyond(doc, spots, desk)
        for t in [*items, *(worded(i) for i in items if isinstance(i, Mask))]:
            if isinstance(t, Text):
                for s, k in fonts.runs(t.text.replace("\n", ""), *fonts.by_menu(t.font, t.bold)):
                    used.setdefault(k, set()).update(s)
        for k, chars in used.items():
            small[k] = fonts.small(chars, *k)
        cleared = _uncover(doc, given, off, part)
        fixed = {i.page for i in items if isinstance(i, Patch)}
        if fixed and not masks:  # Edited text is drawn into the scanned image's pixels
            from .ops import back_to_jpeg, jpegs
            olds = jpegs(doc, fixed)
        for num in sorted({i.page for i in items}):
            page = doc[num]
            upright(page)
            mine, at = [i for i in items if i.page == num], 0
            if any(isinstance(i, Picture) and not isinstance(i, Patch) for i in mine):  # Remove the 'recognition done' page mark so text in newly added images can be recognised too
                doc.xref_set_key(page.xref, "YrRead", "null")
            bare = _bare(mine)
            while at < len(mine):
                if not isinstance(mine[at], Mask):
                    late = [_box(m) for m in mine[at:] if isinstance(m, Mask)]
                    for i in _outside(mine[at], late) if late and isinstance(mine[at], Ink) else [mine[at]]:
                        _put(page, i, small)
                    at += 1
                    continue
                masks = []
                while at < len(mine) and isinstance(mine[at], Mask):  # Erase consecutive covers in one go
                    masks.append((mine[at], at in bare))
                    at += 1
                lines = _said_lines(page, [_box(m) for m, _ in masks])
                wiped = words_under(page, [_box(m) for m, _ in masks if m.erase], lines)
                hidden |= words_under(page, [_box(m) for m, _ in masks if not m.erase], lines) | {g[0] for w in wiped for g in _numbers(w)}
                gone |= lines_under(page, [_box(m) for m, _ in masks], lines=lines)
                halves |= halves_under(page, [_box(m) for m, _ in masks], lines=lines)
                if any(isinstance(i, Note) for i in mine[:at]):  # Newly added notes that were covered
                    notes = said_under(page, [_box(m) for m, _ in masks])[0]
                    hidden |= {"".join(s.split()) for s in notes}
                    gone |= {*notes}
                if not cut(page, [_box(m) for m, only in masks if not only], desk):  # Cutting adjoining areas separately would leave a little of a thick line spanning both at the boundary
                    left.add(num)
                for (color, _, only), same in groupby(masks, key=lambda m: (m[0].color, bool(m[0].png), m[1])):  # Paint in the order added so the later cover colour stays where they overlap
                    same = [m for m, _ in same]
                    rects = [_box(m) for m in same]
                    erase(page, rects, None if only else color, images=not only, lines=not only)
                    if not only and crossed(page, [r + (.5, .5, -.5, -.5) for r in rects if min(r.width, r.height) > 1]):
                        left.add(num)
                    lost = astray(page, rects)
                    if lost or text_under(page, rects):
                        left.add(num)
                        stray.setdefault(num, []).extend(lost)
                    pics = [i["bbox"] for i in placed(page)] if any(m.erase for m in same) else []
                    for m in same if not only else ():
                        r = _box(m)
                        big = r + (-EDGE, -EDGE, EDGE, EDGE)  # Images are erased by whole pixels, leaving a white edge, so cover slightly wider
                        if m.png:
                            page.insert_image(big, stream=m.png, keep_proportion=False)
                        elif m.erase and any(p.intersects(r) for p in pics):
                            page.draw_rect(big, color=None, fill=rgb(m.color))
                    for m in same if not only else ():
                        t = worded(m)
                        k = next(k for k, i in enumerate(mine) if i is m)
                        if t and not any(isinstance(i, Mask) and _box(i).intersects(_text_box(t)) for i in mine[k + 1:]):  # A later cover on top would have to erase it again
                            _put(page, t, small)
        if any(isinstance(i, Mask) for i in items):
            page = None
            put_away(doc, desk)
            if not draft:
                back_to_jpeg(doc, {i.page for i in items if isinstance(i, Mask)} | also | fixed, olds)
        elif fixed and not draft:
            page = None
            back_to_jpeg(doc, fixed, olds)
        if shown:
            _forget_shown(doc, shown, {i.page for i in items if isinstance(i, Mask)} | also)
        if layers:
            doc.xref_set_key(doc.pdf_catalog(), "OCProperties", layers)
        forget_words(doc, hidden, gone, halves)
        if gone:
            trim(doc)
        if cleared or any(isinstance(i, Mask) for i in items):
            forget_fields(doc)
        out = dump(doc)
    with opened(out) as chk:
        if len(chk) != n:
            raise EditError("저장할 문서의 페이지 수가 원본과 다릅니다.")
    looks, covered = {}, {i.page for i in items if isinstance(i, Mask)}
    if covered and not part and not fonts.QUICK:  # Some documents change appearance outside covered areas when the engine rewrites the content
        looks = _spoiled(base, out, items, covered)
    if left or looks:  # If content is drawn in a way that cannot be cut out, turn the page into an image if need be so nothing remains
        from .ops import pictures
        pages = left | set(looks)
        out = pictures(out, pages, notes=True, skip={n: [_box(i) for i in items if isinstance(i, Mask) and i.page == n] + stray.get(n, []) for n in pages}, looks=looks)
    return uncount(out, sums) if sums else out


def _spoiled(base, out, items, pages):
    """Pages of covered document out whose appearance outside covered areas changed from the original base, and the appearance to use. {page: JPG}. Covered areas and
    characters touching them use out's appearance, the rest base's."""
    import numpy as np
    others, looks = [i for i in items if not isinstance(i, Mask) and i.page in pages], {}
    if others:
        base = render(base, others)
    with opened(base) as x, opened(out) as y:
        for n in pages:
            p, q, spots = x[n], y[n], [_box(i) for i in items if isinstance(i, Mask) and i.page == n]
            far = [r + (-4, -4, 4, 4) for r in spots]
            for line in page_lines(p):
                for c in line:
                    r = fitz.Rect(c["r"]).normalize()
                    if any(r.intersects(s + (-1, -1, 1, 1)) for s in spots):
                        k = max(6, c["size"] * .6)
                        far.append(r + (-k, -k, k, k))
            far += [r + (-6, -6, 6, 6) for *_, r in _boxes(p) if any(r.intersects(s) for s in spots)]

            def shot(page, z, notes):
                pm = page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False, annots=notes)
                a = np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.width, pm.n)[:, :, :3].copy()
                return a

            def cells(a, z):
                for r in far:
                    yield a[max(0, int(r.y0 * z)):max(0, int(r.y1 * z) + 1), max(0, int(r.x0 * z)):max(0, int(r.x1 * z) + 1)]
            z = min(1, 2000 / max(p.rect.width, p.rect.height, 1))
            a, b = shot(p, z, True), shot(q, z, True)
            if a.shape != b.shape:
                continue
            for v in (*cells(a, z), *cells(b, z)):
                v[:] = 0
            h, w = (v // 8 * 8 for v in a.shape[:2])
            if not h or not w:
                continue
            small = [v[:h, :w].reshape(h // 8, 8, w // 8, 8, 3).mean((1, 3)) for v in (a, b)]
            if (abs(small[0] - small[1]).max(-1) > 40).sum() < 3:
                continue
            z = min(200 / 72, 5000 / max(p.rect.width, p.rect.height, 1))
            a, b = shot(p, z, False), shot(q, z, False)
            for v, new in zip(cells(a, z), cells(b, z)):
                v[:] = new
            buf = io.BytesIO()
            Image.fromarray(a).save(buf, "JPEG", quality=90)
            looks[n] = buf.getvalue()
    return looks


def _empty(w):
    """Whether it is a field with no value and no written text or drawing. Even straddling the edge there is nothing to cut off."""
    m, doc, at = fitz.mupdf, w.parent.parent, fitz.mupdf.pdf_dict_gets
    if w.field_type in (fitz.PDF_WIDGET_TYPE_SIGNATURE, fitz.PDF_WIDGET_TYPE_BUTTON, fitz.PDF_WIDGET_TYPE_LISTBOX) or w.field_value not in (None, "", "Off", False):
        return False
    o = m.pdf_load_object(m.pdf_document_from_fz_document(doc), w.xref)
    look = at(at(o, "AP"), "N")
    look = look if m.pdf_is_stream(look) else at(look, m.pdf_to_name(at(o, "AS")) or "Off")
    return not m.pdf_is_stream(look) or not any(t in (b"Tj", b"TJ", b"'", b'"', b"Do", b"BI") for t in TOKEN.findall(stream(doc, m.pdf_to_num(look))))


def _leave_memo(page, a, r):
    """Move the memo on shape or stamp a, about to be merged into page content, into a note inside rectangle r and return its number. Replies attach to the moved note.
    None if there is no memo."""
    from .ops import _written as told
    text, answers, new = told(a) if a.type[0] != fitz.PDF_ANNOT_FREE_TEXT else "", [b.xref for b in page.annots() if b.irt_xref == a.xref], None
    if text:
        i = as_note(page, a, text, 0)
        i.x, i.y = (max(lo, min(v, hi - NOTE)) for v, lo, hi in ((a.rect.x0, r.x0, r.x1), (i.y, r.y0, r.y1)))
        new = _put_note(page, i)
    for x in answers:
        page.parent.xref_set_key(x, "IRT", f"{new} 0 R" if new else "null")
    return new


def _cut_notes(data, boxes):
    """Content with fields and annotations straddling the crop edge merged into the page as they looked, and the numbers of annotations that still hold their memos.
    Memos of merged shapes and stamps move into notes in the kept part.
    Highlights and underlines stay, keeping only the kept part. Empty fields stay so they can still be filled. Hidden ones are removed whole since how far they get
    cut cannot be seen."""
    from .lines import desks, put_away
    from .ops import _hidden_layers
    pens = fitz.PDF_ANNOT_HIGHLIGHT, fitz.PDF_ANNOT_UNDERLINE, fitz.PDF_ANNOT_SQUIGGLY, fitz.PDF_ANNOT_STRIKE_OUT
    with opened(data) as doc:
        number_notes(doc, set(boxes))
        sees, holes, off = {n: r for n, b in boxes.items() for r in [fitz.Rect(b) & doc[n].rect] if not r.is_empty}, {}, _hidden_layers(doc)
        for n, r in sees.items():
            page = doc[n]
            whole = fitz.Rect(page.rect)
            for _, _, q in _boxes(page):  # Some extend off the paper
                whole |= q
            holes[n] = around(whole, r)
        xs, dim = (_partly(doc, holes, off, d) for d in (False, True))
        for page in (doc[n] for n in sees):
            bare = {x for x, kind, _ in _boxes(page) if x in xs | dim and kind == fitz.PDF_ANNOT_WIDGET and _empty(page.load_widget(x))}
            xs, dim = xs - bare, dim - {x for x in bare if _key(doc, _holder(doc, x, "DV"), "DV")[0] == "null"}
        if not xs | dim:
            return data, set()
        for page in (doc[n] for n in sees if dim):
            drop_widgets(page, lambda w: w.xref in dim)
            drop_notes(page, lambda a: a.xref in dim)
        desk, lines, memos = desks(doc), set(), set()
        low = _below(doc, sees, {x for x in xs if doc.xref_get_key(x, "Subtype")[1] not in ("/Highlight", "/Underline", "/Squiggly", "/StrikeOut")}, off)
        for n, r in sees.items():
            page = doc[n]
            memos |= {*_with_replies(page, lambda a: a.xref in xs | low)}  # Replies hold the same text
            for a in [a for a in page.annots() if a.xref in xs | low]:
                if a.type[0] in pens and a.xref not in low:
                    lines.add(a.xref)
                    _trim_pen(page, a.xref, r, desk)
                else:
                    memos.add(_leave_memo(page, a, r))
        page = a = None
        put_away(doc, desk)
        merge_notes(doc, sees, xs - lines | low, off)
        return doc.tobytes(), memos - {None}


def _trim_pen(page, x, r, desk):
    """Remove the parts of highlight or underline x outside rectangle r."""
    from .lines import _rest, clean
    m, doc, at = fitz.mupdf, page.parent, fitz.mupdf.pdf_dict_gets
    box, see = fitz.Rect(_quad(doc, x, "Rect")[:4]).normalize(), (r * ~page.transformation_matrix).normalize()
    new, v = box & see, _quad(doc, x, "QuadPoints")
    spots = [q for q in (v[i:i + 8] for i in range(0, len(v) - 7, 8)) if fitz.Rect(min(q[::2]), min(q[1::2]), max(q[::2]), max(q[1::2])).intersects(new)]
    doc.xref_set_key(x, "QuadPoints", "[" + " ".join("%g" % max(new[k % 2], min(p, new[2 + k % 2])) for q in spots for k, p in enumerate(q)) + "]")
    look = at(at(m.pdf_load_object(m.pdf_document_from_fz_document(doc), x), "AP"), "N")
    ok = False
    if m.pdf_is_stream(look):
        y, name = doc.get_new_xref(), m.pdf_new_name
        doc.update_object(y, "<<>>")
        doc.xref_copy(m.pdf_to_num(look), y)
        form = m.pdf_load_object(m.pdf_document_from_fz_document(doc), y)
        turn, old = (f(form, name(k)) for f, k in ((m.pdf_dict_get_matrix, "Matrix"), (m.pdf_dict_get_rect, "BBox")))
        turn, old = fitz.Matrix(turn.a, turn.b, turn.c, turn.d, turn.e, turn.f), fitz.Rect(old.x0, old.y0, old.x1, old.y1)
        was = (old * turn).normalize()
        if not was.is_empty and min(abs(turn.a) + abs(turn.d), abs(turn.b) + abs(turn.c)) < 1e-6:
            w, h = box.width / was.width, box.height / was.height
            back = ~(turn * fitz.Matrix(w, 0, 0, h, box.x0 - was.x0 * w, box.y0 - was.y0 * h))
            m.pdf_dict_put_rect(form, name("BBox"), m.FzRect(*(new * back).normalize()))
            ok = clean(doc, y, [fitz.Rect(q) * back for q in _rest(tuple(box + (-99, -99, 99, 99)), [tuple(see)])], desk)  # Line thickness can put it slightly outside the rectangle
    doc.xref_set_key(x, "AP", f"<</N {y} 0 R>>" if ok else "null")  # Without an appearance the viewer draws from QuadPoints
    doc.xref_set_key(x, "Rect", "[%g %g %g %g]" % tuple(new))


def crop(data, boxes, everywhere=True, step=lambda i, n: None):
    """Crop pages down to the rectangles. boxes is {page: rectangle as shown on screen}. Content cut off is also erased from the file.
    With everywhere, the same text in bookmarks, document info and other pages' notes is erased too; otherwise only cropped pages change. step(0, 0) checks for
    cancellation."""
    from .glyphs import trim
    from .letters import Edge
    from .lines import cut, desks, put_away
    from .ops import _uncrop, back_to_jpeg, jpegs
    from .shared import clear
    data, boxes = stand(data, set(boxes)), dict(boxes)
    count = lambda d: sum(len(fields_on(d, d.page_xref(k))) for k in boxes)
    with opened(data) as doc:
        had = count(doc)
    data, memos = _cut_notes(data, boxes)
    given = data
    with opened(data) as doc:  # Temporarily turn all layers on so characters in hidden layers can be found and erased too
        kind, layers = doc.xref_get_key(doc.pdf_catalog(), "OCProperties")
        if kind == "null":
            layers = None
        else:
            doc.xref_set_key(doc.pdf_catalog(), "OCProperties", "null")
            data = doc.tobytes()
    with opened(data) as doc:
        drop_private_data(doc, None if everywhere else set(boxes))
        number_notes(doc, set(boxes))
        own_resources(doc)
        n, left, olds = len(doc), set(), jpegs(doc, boxes)
        gone, halves, beyond, gaps, edges, sizes, moved = set(), set(), {}, {}, {}, {}, {}
        for num, r in boxes.items():
            step(0, 0)
            page = doc[num]
            r = fitz.Rect(r) & page.rect
            if r.is_empty:  # Nothing to crop if the rectangle is off the page
                continue
            see = _uncrop(page)[0]  # Uncrop so content off the paper can be erased too
            boxes[num], moved[num] = r + (see.x0, see.y0) * 2, r.tl
            r = boxes[num]
            pics = [i for i in placed(page) if i["bbox"].intersects(r) and dot(i) <= BIG]  # For images with large pixels, erase handles each pixel separately
            gap = EDGE + max(map(dot, pics), default=0)  # Images are drawn with smoothed pixels, so erasing up to the edge pixels would change the visible part
            m = page.mediabox
            sizes[num] = m.x0 + r.x0, m.y1 - r.y1, m.x0 + r.x1, m.y1 - r.y0
            rects = around(page.rect, r)
            if rects:
                beyond[num], gaps[num], edges[num] = rects, around(page.rect, r + (-gap, -gap, gap, gap)), Edge(page, r)
                lines = _said_lines(page, rects)
                gone |= lines_under(page, rects, edges[num], lines)
                halves |= halves_under(page, rects, edges[num], lines)
                edges[num].settle()
        desk = desks(doc)
        also, bad = clear(doc, beyond, desk, gaps, edges, step) if beyond else (set(), set())
        left |= bad
        also |= _wipe_beyond(doc, gaps, desk)
        for num, rects in beyond.items():
            step(0, 0)
            page, see, edge = doc[num], boxes[num], edges[num]
            upright(page)
            drop_shadow_beyond(page, edge, everywhere)
            for told in said_under(page, rects, {x for x, _, r in _boxes(page) if _over(r, see)}):
                gone |= {*told}
            fields = {x for x, kind, r in _boxes(page) if kind == fitz.PDF_ANNOT_WIDGET and not _over(r, see)}
            if fields:
                drop_widgets(page, lambda w: w.xref in fields)
            drop_notes(page, lambda a: not _touched(a, [see]))
            for x in list(_far_links(page, see, edge)):
                _forget_note(doc, page.xref, x)
            if not cut(page, around(page.rect, see + (-EDGE, -EDGE, EDGE, EDGE)), desk):
                left.add(num)
            erase(page, rects, None, images=False, lines=False, notes=False, see=edge)
            erase(page, gaps[num], None, notes=False, text=False)
            if text_under(page, rects, edge) or astray(page, rects, see) or crossed(page, [r + (.5, .5, -.5, -.5) for r in gaps[num]]):
                left.add(num)
        page = None
        put_away(doc, desk)
        back_to_jpeg(doc, {*boxes, *also}, olds, step)
        for num, box in sizes.items():
            x = doc.page_xref(num)
            for k in ("MediaBox", "CropBox"):
                doc.xref_set_key(x, k, "[%g %g %g %g]" % box)
            for k in ("BleedBox", "TrimBox", "ArtBox", "YrCrop"):
                doc.xref_set_key(x, k, "null")
        if layers:
            doc.xref_set_key(doc.pdf_catalog(), "OCProperties", layers)
        if everywhere or count(doc) < had:  # XFA also records values of erased fields, and they cannot be removed selectively
            forget_fields(doc)
        only = None if everywhere else {x for num in boxes for x, kind, _ in doc[num].annot_xrefs() if kind != fitz.PDF_ANNOT_LINK}
        forget_words(doc, (), gone, halves, cut=True, memos=memos, only=only)
        trim(doc)
        out = dump(doc)
    with opened(out) as chk:
        if len(chk) != n:
            raise EditError("저장할 문서의 페이지 수가 원본과 다릅니다.")
    out = _mend(given, out, {k: (moved[k], [r + (-boxes[k].x0, -boxes[k].y0) * 2 for r in e.slivers()]) for k, e in edges.items() if k not in left}, step)
    if left:
        from .ops import pictures
        out = pictures(out, left, notes=True, everywhere=everywhere)
    return out


def _far_links(page, see, edge):
    """Numbers of links removed by cropping: those outside rectangle see, and straddling ones whose text there will all be erased."""
    cs = None
    for ln in page.get_links():
        r, mine = fitz.Rect(ln["from"]), []
        if r.intersects(see) and r not in see:
            cs = cs or [c for cs in page_lines(page) for c in cs if c["c"].strip()]
            mine = [edge.lost(c["r"], c["o"]) for c in cs if (c["r"].tl + c["r"].br) / 2 in r]
        if ln["xref"] and (not r.intersects(see) or mine and all(mine)):
            yield ln["xref"]


def _mend(was, now, spots, step=lambda i, n: None):
    """Keep as an image the slivers of erased characters that showed at the crop edge. Places whose appearance changed because overlapping things seemed erased together
    are also patched with images. was is the pre-crop document and spots is {page: (top left of kept part, rectangles on the cropped page)}."""
    import numpy as np
    from .shared import Grid

    def shot(page, r, z):
        """Render only rectangle r, with pixels fitted exactly to it so the cut-off part does not mix in."""
        w, h = max(1, math.ceil(r.width * z)), max(1, math.ceil(r.height * z))
        a, d = w / r.width, h / r.height
        pm = page.get_pixmap(matrix=fitz.Matrix(a, 0, 0, d, -r.x0 * a, -r.y0 * d), clip=r, alpha=False, annots=False)
        return pm, np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.width, 3).astype(np.int16)

    def changed(old, new, at):
        """Rectangles whose appearance changed. Glyph edge pixels shift slightly when redrawn, so compare averages of 8-pixel blocks."""
        r = new.rect
        z = min(2, 3000 / max(r.width, r.height))
        d = shot(old, r + (at.x, at.y) * 2, z)[1] - shot(new, r, z)[1]
        h, w = (math.ceil(v / 8) for v in d.shape[:2])
        d = np.pad(d, ((0, h * 8 - d.shape[0]), (0, w * 8 - d.shape[1]), (0, 0))).reshape(h, 8, w, 8, 3).mean((1, 3))
        return Grid((0, 0, w * 8 / z, h * 8 / z), (w, h)).rects((abs(d) > 12).any(2)) if (abs(d) > 12).any() else []
    with opened(was) as old, opened(now) as doc:
        done = False
        for n, (at, rects) in spots.items():
            step(0, 0)
            for some in (rects, None):  # Patch the slivers of characters first, then compare the rest
                for r in changed(old[n], doc[n], at) if some is None else some:
                    r = fitz.Rect(fitz.Rect(r).irect) & doc[n].rect  # If an image edge falls mid-pixel, the viewer draws it slightly wider
                    if r.is_empty:
                        continue
                    (pm, a), (_, b) = shot(old[n], r + (at.x, at.y) * 2, 6), shot(doc[n], r, 6)
                    if (abs(a - b) > 24).any():
                        doc[n].insert_image(r, stream=pm.tobytes("png"), keep_proportion=False)
                        done = True
        return dump(doc) if done else now


def _forget_note(doc, page, x):
    """Remove x from the page's annotation list and empty its content."""
    doc.xref_set_key(page, "Annots", re.sub(rf"(?<!\d){x} 0 R\s*", "", _value(doc, page, "Annots")))
    doc.update_object(x, "<<>>")


# ---------- Save ----------
def tag_for(kinds):
    """Suffix added to the file name on save. Only stamped documents get _nalin (sealed)."""
    return tr("_날인" if Stamp in kinds else "_가림" if Mask in kinds else "_수정")


class FreePath(str):
    """Name chosen by free_path. Another program may save the same name before we do, so write checks once more."""
    first = ""  # Path before numbering


class KnownPath(str):
    """Path of a file chosen for overwrite. Remembers its content at selection (mark), so write does not overwrite if another program changed it before saving, or if it
    could not be read then and a change cannot be ruled out."""
    mark = None


def known_path(path):
    out = KnownPath(path)
    out.mark = stamp(path)
    return out


def free_path(path, keep=()):
    """Add a number if the name exists. keep is the original's path; its name is not used even if the original was deleted or moved and no file is there."""
    p = Path(path)
    out, n = p, 2
    while os.path.lexists(out) or any(same_file(out, k) for k in keep):
        out, n = p.with_name(f"{p.stem} ({n}){p.suffix}"), n + 1
    out = FreePath(out)
    out.first = str(p)
    return out


def move_in(tmp, at):
    """Move a finished temp file or folder to the name at chosen by free_path and return the path. If another program took the name meanwhile, do not overwrite; use the
    next number."""
    while True:
        try:
            os.rename(tmp, at)  # Raises an error if the name exists
            return str(at)
        except FileExistsError:
            at = free_path(at.first)


def stamp(x):
    """Value for checking whether a file's content is unchanged. x is the content written or the file path. None if the file is missing, empty string if it exists but
    cannot be read.
    Cloud folders and external drives can change modification times with identical content, so compare by content."""
    if isinstance(x, bytes):
        return hashlib.sha256(x).hexdigest()
    try:
        with open(x, "rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()
    except FileNotFoundError:
        return None
    except OSError:
        return ""


def output_path(src, tag, keep=()):
    p = Path(src)
    return free_path(p.with_name((p.stem if p.stem.endswith(tag) else p.stem + tag) + ".pdf"), keep)


def free(info):
    """Whether the file restricts none of printing, copying or editing."""
    P = fitz
    every = P.PDF_PERM_PRINT | P.PDF_PERM_PRINT_HQ | P.PDF_PERM_COPY | P.PDF_PERM_MODIFY | P.PDF_PERM_ANNOTATE | P.PDF_PERM_FORM | P.PDF_PERM_ASSEMBLE
    return info.perms & every == every


def seal_up(data, info):
    """Reapply the original's password and restrictions."""
    if not info.encrypted:
        return data
    limited = info.lock or not free(info)  # With restrictions and two identical passwords, anyone opening with that password is not restricted
    with opened(data) as d:
        return d.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw=info.password,
                         owner_pw=secrets.token_urlsafe(24) if limited or not info.password else info.password, permissions=info.perms)


def set_meta(data, fields):
    """Change title, author, subject and keywords. The separately stored XML copy is deleted so old information does not remain."""
    with opened(data) as d:
        d.set_metadata({**{k: v for k, v in (d.metadata or {}).items() if k in ("creator", "producer", "creationDate", "modDate") and v}, **fields})
        d.del_xml_metadata()
        return dump(d)


def told(data):
    """Document properties {title, author, subject, keywords}. Missing ones are empty strings."""
    with opened(data) as d:
        now = d.metadata or {}
        return {k: (now.get(k) or "").strip() for k in ("title", "author", "subject", "keywords")}


def same_file(a, b):
    if os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b)):
        return True
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


NOT_SAVED = "파일을 저장하지 못했습니다. 다른 프로그램에서 이 파일을 열어 두었다면 닫고 다시 저장하세요. 다른 폴더에 저장할 수도 있습니다."


def not_saved(e):
    """Turn error e raised while writing a file into one that explains the reason."""
    full = getattr(e, "winerror", 0) in (39, 112) or e.errno == 28
    return EditError("저장 공간이 부족합니다. 필요 없는 파일을 정리하거나 다른 드라이브에 저장하세요." if full else NOT_SAVED)


def write(dst, data, src=None, mark=None):
    """Save the file and return the path actually saved. data is the content, or a function that takes an open temp file and writes to it. src is one or more original
    paths that must not be overwritten.
    A name chosen by free_path is not overwritten. mark is the stamp of what was last saved to dst; if dst is a KnownPath, the one recorded there is used. If the
    current file differs or could not be read then (empty string), save with a number instead of overwriting."""
    if any(same_file(dst, s) for s in ([src] if isinstance(src, (str, Path)) else src or ()) if s):
        raise EditError("원본 파일을 덮어쓸 수 없습니다. 다른 이름으로 저장하세요.")
    tmp = Path(dst).with_name(f"~{os.getpid()}{time.time_ns() % 10 ** 9}.tmp")  # Use a short name so it works even if the file name is long
    try:  # Rename after writing completely, so a save that stops midway does not break the previous file
        if callable(data):
            with open(tmp, "w+b") as f:  # Close here even on a write error, so the temp file can be deleted
                data(f)
        else:
            tmp.write_bytes(data)
        with open(tmp, "r+b") as f:
            os.fsync(f.fileno())  # On the disk before it takes the place of the previous file, in case the power goes out
        mark = getattr(dst, "mark", None) if mark is None else mark
        if mark is not None and not isinstance(dst, FreePath) and (not mark or stamp(dst) != mark):
            dst = free_path(dst)
        if isinstance(dst, FreePath):
            return move_in(tmp, dst)
        os.replace(tmp, dst)
        return str(dst)
    except InterruptedError:  # The operation was cancelled
        raise
    except OSError as e:
        raise not_saved(e) from e
    finally:
        with suppress(OSError):
            tmp.unlink(missing_ok=True)


def save(data, items, info, src, dst):
    return write(dst, seal_up(render(data, items), info), src)
