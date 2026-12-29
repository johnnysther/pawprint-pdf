"""Move, resize, turn, replace or delete a picture already printed on a page. Only the one drawing command of that picture is changed.

The content stream is read once to learn how each picture is drawn. To move one, its drawing command is taken out, together with the clips and settings it was drawn with,
and put back at the same place in the order under a new position. Clips around the content being skipped over are closed for a moment and set again.
A picture inside a form gets its own copy of that form, because other pages may use the same one.
Coordinates outside this file are those of the page as shown on screen.
"""
import io
import math
import re
import threading
import time
import zlib
from collections import namedtuple
from dataclasses import dataclass

from PIL import Image

from .engine import BAD, TOKEN, EditError, _deep, _holder, _is_stream, contents, copy_pages, dump, fitz, is_value, opened, own_resources, part_resources, placed, reach, settle, stream
from .lines import _IMAGE_END, _name, _number



class Mat(tuple):
    """Transform with full precision. The engine's own rounds to 32 bits, which shifts a picture moved away and back."""

    def __mul__(self, o):
        a, b, c, d, e, f = self
        p, q, r, s, t, u = o
        return Mat((a * p + b * r, a * q + b * s, c * p + d * r, c * q + d * s, e * p + f * r + t, e * q + f * s + u))

    def size(self):
        return self[0] * self[3] - self[1] * self[2]

    def back(self):
        """The reverse."""
        a, b, c, d, e, f = self
        k = self.size()
        if abs(k) < 1e-12:
            raise EditError(NOT_SAFE)
        return Mat((d / k, -b / k, -c / k, a / k, (c * f - d * e) / k, (b * e - a * f) / k))

    def at(self, x, y):
        a, b, c, d, e, f = self
        return x * a + y * c + e, x * b + y * d + f

    def rect(self, r):
        """The upright rectangle around r (x0, y0, x1, y1) once transformed."""
        xs, ys = zip(*(self.at(x, y) for x in (r[0], r[2]) for y in (r[1], r[3])))
        return fitz.Rect(min(xs), min(ys), max(xs), max(ys))


def _cap(a, b):
    """The part of rectangle a inside b, kept at full precision. An empty one at the corner if they are apart."""
    x0, y0, x1, y1 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    return fitz.Rect(x0, y0, max(x0, x1), max(y0, y1))


ONE, UNIT = Mat((1, 0, 0, 1, 0, 0)), (0, 0, 1, 1)
FAR = fitz.Rect(-1e6, -1e6, 1e6, 1e6)
SMALL = 6  # Pictures seen smaller than this (pt) are not offered
MOST = 4000  # Pictures looked at on one page
LONG = 12_000_000  # Content longer than this (bytes) is not read
NOT_SAFE = "이 이미지는 다른 내용을 바꾸지 않고 편집할 수 없어 변경 사항을 적용하지 않았습니다."
VEILED = "투명 효과로 묶인 이미지는 이동하거나 크기를 바꿀 수 없습니다. 삭제하거나 다른 이미지로 바꿀 수는 있습니다."
GONE = "이미지를 찾지 못했습니다. 다시 선택하세요."
_LIMIT = threading.local()  # until: the time after which content is no longer read, set while a look is made only for dragging

_PATH = re.compile(rb"(?:(?:\s*+(?:[-+.\d]++\s++)*+(?:re|[mlcvyh])(?=\s))++\s*+(?:f\*|B\*|b\*|[SsfFBbn])(?=\s))++")  # Shapes drawn without setting a clip
_BUILD = {b"m", b"l", b"c", b"v", b"y", b"h", b"re"}
_PAINT = {b"S", b"s", b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*", b"n"}
_KEEP = {b"w", b"J", b"j", b"M", b"d", b"ri", b"i", b"Tf", b"Tc", b"Tw", b"Tz", b"TL", b"Ts", b"Tr"}  # Settings where only the last value counts
_FILL, _LINE = {b"g", b"rg", b"k", b"cs"}, {b"G", b"RG", b"K", b"CS"}
_IDLE = {b"BT", b"ET", b"Td", b"TD", b"Tm", b"T*", b"BX", b"EX"}  # Draw nothing by themselves

Call = namedtuple("Call", "name a b ctm clip odd")  # name is None for an image written in the stream itself. a to b is the command with its operands


@dataclass(frozen=True)
class Spot:
    """One picture as placed on a page. path is which drawing command it is, one number for each form entered."""
    page: int
    path: tuple
    mat: tuple  # From a unit square to the page as shown
    box: tuple  # The part that is seen
    full: tuple  # The same without cutting it at the edge of the paper
    xref: int = 0
    whole: bool = False  # Whether it covers most of the page, as a scan or a background does

    @property
    def rect(self):
        return fitz.Rect(self.box)


class _Level:
    """What was set since one q."""
    __slots__ = "start", "ops", "drew", "ctm", "clip", "odd", "tied"

    def __init__(self, start, ctm, clip, odd):
        self.start, self.ops, self.drew, self.ctm, self.clip, self.odd, self.tied = start, {}, False, ctm, clip, odd, False  # tied: text was used as a clip, which can't be set again

    @property
    def cuts(self):
        return any(k[0] == "clip" for k in self.ops if isinstance(k, tuple))


def _read(raw, want=None):
    """(calls, open levels, positions of Q without q, whether inside text). With want, stops at that call, and the levels are those open there."""
    levels, calls, args, pos, text = [_Level(0, ONE, FAR, False)], [], [], 0, False
    path, start, clip, spare, count, mode, clipping = [], None, None, [], 0, 0, False
    until = getattr(_LIMIT, "until", None)
    while True:
        if until and not args and time.monotonic() > until:
            raise EditError(NOT_SAFE)
        if not args and start is None and (m := _PATH.match(raw, pos)):
            pos, levels[-1].drew = m.end(), True
            continue
        t = TOKEN.search(raw, pos)
        if not t:
            break
        op, pos = t[0], t.end()
        if is_value(op):
            args.append(t)
            continue
        first, top = args[0].start() if args else t.start(), levels[-1]
        if op in _BUILD:
            start = first if start is None else start
            v = [_number(a[0]) for a in args]
            if op == b"re" and len(v) >= 4:
                x, y, w, h = v[-4:]
                path += [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
            else:
                path += list(zip(v[::2], v[1::2]))
                if op in (b"c", b"v", b"y"):
                    path.append(None)
        elif op in (b"W", b"W*"):
            clip, start = (op, t.start()), first if start is None else start
        elif op in _PAINT:
            if clip:
                count += 1
                top.ops["clip", count] = raw[start:clip[1]] + b" " + clip[0] + b" n"
                ps = [top.ctm.at(*p) for p in path if p]
                xs, ys = [p[0] for p in ps] or [0], [p[1] for p in ps] or [0]
                box = fitz.Rect(min(xs), min(ys), max(xs), max(ys))
                top.odd |= None in path or not _upright(ps, box)
                top.clip = _cap(top.clip, box)
            top.drew |= op != b"n"
            path, start, clip = [], None, None
        elif op == b"q":
            levels.append(_Level(t.start(), top.ctm, top.clip, top.odd))
        elif op == b"Q":
            if len(levels) > 1:
                gone = levels.pop()
                levels[-1].drew |= gone.drew
            else:
                spare.append((t.start(), pos))
        elif op == b"cm" and len(args) >= 6:
            m = Mat(_number(a[0]) for a in args[-6:])
            count += 1
            top.ops["cm", count] = m
            top.ctm = m * top.ctm
        elif op in (b"Do", b"BI"):
            name, inside = _name(args[-1][0]) if op == b"Do" and args else None, op == b"BI"
            if inside:
                end = _IMAGE_END.search(raw, pos)
                if not end:
                    break
                pos = end.end()
            if inside or name is not None:
                calls.append(Call(name, first, pos, top.ctm, top.clip, top.odd))
                if want == len(calls) - 1:
                    return calls, levels, spare, text
            top.drew = True
        elif op == b"gs" and args:
            top.ops.pop(("gs", args[-1][0]), None)
            top.ops["gs", args[-1][0]] = raw[first:pos]
        elif op in _FILL or op in _LINE or op in (b"sc", b"scn", b"SC", b"SCN"):
            side = "fill" if op.islower() else "line"
            more = op in (b"sc", b"scn", b"SC", b"SCN")
            top.ops.pop(side + "color", None)
            if not more:
                top.ops.pop(side, None)
            top.ops[side + "color" * more] = raw[first:pos]
        elif op in _KEEP:
            top.ops.pop(op, None)
            top.ops[op] = raw[first:pos]
            if op == b"Tr" and args:
                mode = int(_number(args[-1][0]))
        elif op in (b"TD", b'"') and len(args) >= 2:  # These also set the line height or the spacing
            for k, v in ((b"TL", b"%g" % -_number(args[-1][0])),) if op == b"TD" else ((b"Tw", args[0][0]), (b"Tc", args[1][0])):
                top.ops.pop(k, None)
                top.ops[k] = v + b" " + k
            top.drew |= op == b'"'
            clipping |= op == b'"' and mode > 3
        elif op not in _IDLE:
            top.drew = True
            clipping |= op in (b"Tj", b"TJ", b"'") and mode > 3
        if op in (b"BT", b"ET"):
            text = op == b"BT"
            if clipping:
                top.tied, clipping = True, False
        args = []
    return calls, levels, spare, text


def _upright(ps, box):
    """Whether the points are the corners of an upright rectangle."""
    return 4 <= len(ps) <= 5 and all(min(abs(x - box.x0), abs(x - box.x1)) < .02 and min(abs(y - box.y0), abs(y - box.y1)) < .02 for x, y in ps)


def _num(v):
    s = f"{v:.9f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def _cm(m):
    return b"" if max(abs(a - b) for a, b in zip(m, ONE)) < 1e-9 else " ".join(map(_num, m)).encode() + b" cm "


def _again(levels, clips=True, rest=True, move=ONE):
    """Commands that set again what levels set, after move. Moves following each other are written as one."""
    out = []
    for lv in levels:
        for k, v in lv.ops.items():
            if k[0] == "cm":
                move = v * move
            elif clips if k[0] == "clip" else rest:
                if move is not ONE:
                    out.append(_cm(move))
                    move = ONE
                out.append(v + b" ")
    return b"".join(out) + _cm(move)


def _tidy(raw):
    """Content without the Q that close nothing. Readers skip them, but they would close what is put around."""
    spare = _read(raw)[2]
    for a, b in reversed(spare):
        raw = raw[:a] + b" " + raw[b:]
    return raw


def _swap(raw, k, body, move=None, free=False):
    """raw with its drawing command k replaced by body. move is a transform, in the coordinates raw starts with, for the command and everything it was clipped by. With free,
    the clips are left out instead."""
    calls, levels, _, text = _read(raw, k)
    if len(calls) <= k:
        raise EditError(GONE)
    c = calls[k]
    a, b = c.a, c.b
    body = raw[a:b] if body is None else body
    if move is None and not free:
        if not body.strip():  # Deleting: also take out what was set only for it
            while len(levels) > 1 and not levels[-1].drew and (t := TOKEN.search(raw, b)) and t[0] == b"Q":
                a, b = levels.pop().start, t.end()
        return raw[:a] + b" " + body + b" " + raw[b:]
    if text or any(lv.tied for lv in levels):
        raise EditError(NOT_SAFE)
    if levels[0].cuts:  # A clip set at the very start can only be undone when wrapped
        return _swap(b"q\n" + raw + b"\n" + b"Q " * (len(_read(raw)[1])), k, body, move, free)
    own = []  # Levels that hold nothing but this picture
    while len(levels) > 1 and not levels[-1].drew and (t := TOKEN.search(raw, b)) and t[0] == b"Q":
        own.insert(0, levels.pop())
        a, b = own[0].start, t.end()
    at = next((i for i, lv in enumerate(levels) if lv.cuts), len(levels))
    shut, base = levels[at:], levels[at - 1].ctm
    head = base * move * base.back() if move else ONE
    new = b"\n" + b"Q " * len(shut) + b"q " + _again(shut + own, not free, True, head) + body + b" Q\n" + b"".join(b"q " + _again([lv]) for lv in shut)
    return raw[:a] + new + raw[b:]


def _only(raw, k, body):
    """Nothing but drawing command k, with everything set before it."""
    calls, levels, _, text = _read(raw, k)
    return _again(levels) + (raw[calls[k].a:calls[k].b] if body is None else body)


def _matrix(o):
    a = fitz.mupdf.pdf_dict_get_matrix(o, fitz.mupdf.pdf_new_name("Matrix"))
    return Mat((a.a, a.b, a.c, a.d, a.e, a.f))


class _Page:
    def __init__(self, doc, n):
        self.doc, self.n, self.page = doc, n, doc[n]
        m = fitz.mupdf
        self.pdf, self.at = m.pdf_document_from_fz_document(doc), m.pdf_dict_gets
        to, box = self.page.transformation_matrix, self.page.cropbox
        if self.page.rotation:  # The engine leaves out what was cropped off when the page is also turned
            to = 1, 0, 0, -1, -box.x0, self.page.mediabox.y1 - box.y0
        self.to = Mat(to) * Mat(self.page.rotation_matrix)  # From the content to the page as shown
        self.known = {}

    def raw(self):
        return b"\n".join(stream(self.doc, x) for x in contents(self.page))

    def resources(self):
        settle(self.doc, self.page.xref)
        return self.at(fitz.mupdf.pdf_load_object(self.pdf, self.page.xref), "Resources")

    def find(self, res, name):
        """(kind, object) of the thing called name."""
        o = self.at(self.at(res, "XObject"), name)
        return (fitz.mupdf.pdf_to_name(self.at(o, "Subtype")), o) if fitz.mupdf.pdf_is_stream(o) else ("", o)

    def bbox(self, o):
        r = fitz.mupdf.pdf_dict_get_rect(o, fitz.mupdf.pdf_new_name("BBox"))
        return fitz.Rect(r.x0, r.y0, r.x1, r.y1).normalize()

    def own(self, o, res):
        mine = self.at(o, "Resources")
        return mine if fitz.mupdf.pdf_is_dict(mine) else res

    def spots(self):
        """Every picture drawn on the page, in order."""
        raw, out = self.raw(), []
        if len(raw) > LONG or not re.search(rb"\bDo\b|\bBI\b", raw):
            return []
        paper = self.page.rect

        def go(raw, key, res, ctm, clip, path, chain):
            if key not in self.known:
                self.known[key] = _read(raw)[0]
            for k, c in enumerate(self.known[key]):
                if len(out) >= MOST:
                    return
                mat, see = c.ctm * ctm, _cap(clip, ctm.rect(c.clip)) if c.clip != FAR else clip
                kind, o = self.find(res, c.name) if c.name is not None else ("Image", None)
                if kind == "Image":
                    box = mat.rect(UNIT)
                    full = _cap(box, see)
                    seen = _cap(full, paper)
                    out.append(Spot(self.n, (*path, k), tuple(mat), tuple(seen), tuple(full), fitz.mupdf.pdf_to_num(o) if o is not None else 0, abs(seen) > abs(paper) * .7))
                elif kind == "Form" and (x := fitz.mupdf.pdf_to_num(o)) not in chain and len(chain) < 20:
                    inner = _matrix(o) * mat
                    go(stream(self.doc, x), x, self.own(o, res), inner, _cap(see, inner.rect(self.bbox(o))), (*path, k), (*chain, x))
        go(raw, 0, self.resources(), self.to, FAR, (), ())
        return out

    def _make(self, raw, like):
        """Number of a new stream. With like, it gets the settings of that one."""
        m, y = fitz.mupdf, self.doc.get_new_xref()
        self.doc.update_object(y, "<<>>")
        if like:
            o = _deep(m.pdf_load_object(self.pdf, like))
            for k in ("Filter", "DecodeParms", "Length", "F", "FFilter", "FDecodeParms"):
                m.pdf_dict_dels(o, k)
            m.pdf_update_object(self.pdf, y, o)
        self.doc.update_stream(y, raw)
        return y

    def _list(self, holder, res, x):
        """Gives object holder its own resource list, res with x added. Returns the name x got."""
        m = fitz.mupdf
        new = _deep(res) if m.pdf_is_dict(res) else m.pdf_new_dict(self.pdf, 2)
        xs = self.at(new, "XObject")
        xs = _deep(xs) if m.pdf_is_dict(xs) else m.pdf_new_dict(self.pdf, 2)
        k = 1
        while not m.pdf_is_null(self.at(xs, f"YrPic{k}")):
            k += 1
        m.pdf_dict_puts(xs, f"YrPic{k}", m.pdf_new_indirect(self.pdf, x, 0))
        m.pdf_dict_puts(new, "XObject", xs)
        m.pdf_dict_puts(m.pdf_load_object(self.pdf, holder), "Resources", new)
        return f"/YrPic{k} Do".encode()

    def _masked(self, levels, res):
        """Whether a soft mask is on."""
        on = False
        for lv in levels:
            for k in lv.ops:
                if k[0] == "gs":
                    v = self.at(self.at(self.at(res, "ExtGState"), _name(k[1])), "SMask")
                    on = fitz.mupdf.pdf_is_dict(v) or on and fitz.mupdf.pdf_is_null(v)
        return on

    def change(self, path, how, move=None, box=None, new=0, fit=None):
        """how is move, delete, swap, or alone to leave nothing but the picture. move is a transform on the page as shown and box where the picture is seen after it.
        new is the number of the image to use instead, and fit gives its transform from a unit square to the page as shown."""
        m, raw, res, total, x = fitz.mupdf, _tidy(self.raw()), self.resources(), self.to, 0
        free = how == "move" and len(path) > 1 and not self._roomy(raw, res, path, move)  # Whether what surrounds the forms would cut the picture at its new place
        parts = []  # (content, resource list, which command, number of the form, transform to the page as shown), from the page inward
        for k in path[:-1]:
            calls, levels, _, text = _read(raw, k)
            kind, o = self.find(res, calls[k].name) if len(calls) > k else ("", None)
            if kind != "Form":
                raise EditError(GONE)
            if how == "move" and self._masked(levels, res):
                raise EditError(VEILED)
            if free and (text or any(lv.tied for lv in levels)):
                raise EditError(NOT_SAFE)
            parts.append((raw, res, k, x, total))
            x, own, to = m.pdf_to_num(o), _matrix(o), _matrix(o) * calls[k].ctm
            total, raw, res = to * total, _tidy(stream(self.doc, x)), self.own(o, res)
            if free:  # The form is drawn without the clips around it, so everything else in it is clipped here
                r = self.bbox(o)
                edge = " ".join(map(_num, (r.x0, r.y0, r.width, r.height))).encode() + b" re W n\n"
                raw = b"q " + _cm(to.back()) + _again(levels, True, False) + _cm(own) + edge + raw + b"\n" + b"Q " * len(_read(raw)[1])
        parts.append((raw, res, path[-1], x, total))
        child = new
        for i, (raw, res, k, x, total) in reversed([*enumerate(parts)]):  # Write from the innermost form out to the page
            holder = self._make(b"", x) if i else self.page.xref
            inner = i < len(parts) - 1
            if inner or how == "swap":
                body = self._list(holder, res, child)
            else:
                body = b"" if how == "delete" else None
                if i:
                    m.pdf_dict_puts(m.pdf_load_object(self.pdf, holder), "Resources", _deep(res) if m.pdf_is_dict(res) else m.pdf_new_dict(self.pdf, 1))
            if how == "alone":
                raw = _only(raw, k, body)
            elif inner:
                raw = _swap(raw, k, body, None, free)
            elif how == "swap":
                raw = _swap(raw, k, b"q " + _cm(fit * (_read(raw, k)[0][k].ctm * total).back()) + body + b" Q")
            else:
                raw = _swap(raw, k, body, total * move * total.back() if move else None)
            if not i:
                m.pdf_dict_puts(m.pdf_load_object(self.pdf, holder), "Contents", m.pdf_new_indirect(self.pdf, self._make(raw, 0), 0))
                return
            self.doc.update_stream(holder, raw)
            if free:
                o = m.pdf_load_object(self.pdf, holder)
                m.pdf_dict_put_rect(o, m.pdf_new_name("BBox"), m.FzRect(*((self.bbox(o) | total.back().rect(box)) + (-2, -2, 2, 2))))
            child = holder

    def _roomy(self, raw, res, path, move):
        """Whether what clips the forms along path neither cuts the picture now nor would after move."""
        total, around = self.to, []
        for k in path[:-1]:
            calls = _read(raw, k)[0]
            if len(calls) <= k:
                raise EditError(GONE)
            c = calls[k]
            o = self.find(res, c.name)[1]
            if c.odd:
                return False
            if c.clip != FAR:
                around.append(total.rect(c.clip))
            total = _matrix(o) * c.ctm * total
            around.append(total.rect(self.bbox(o)))
            raw, res = _tidy(stream(self.doc, fitz.mupdf.pdf_to_num(o))), self.own(o, res)
        c = _read(raw, path[-1])[0][path[-1]]
        now = _cap((c.ctm * total).rect(UNIT), total.rect(c.clip))
        return all(q in r + (-.01, -.01, .01, .01) for q in (now, move.rect(now)) for r in around)


def length(doc, n):
    """How long the content of page n is, counted only up to LONG. A few bytes can unpack to gigabytes, so it is not unpacked whole."""
    size = 0
    for x in contents(doc[n]):
        try:
            raw = doc.xref_stream_raw(x) or b""
        except BAD:
            continue
        for kind in re.findall(r"/(\w+)", doc.xref_get_key(x, "Filter")[1]):
            if kind in ("JBIG2Decode", "DCTDecode", "JPXDecode", "CCITTFaxDecode"):  # Never used for real content, only to take up memory
                return LONG + 1
            if kind not in ("FlateDecode", "Fl"):
                break
            try:
                raw = zlib.decompressobj().decompress(raw, LONG + 1)
            except zlib.error:
                break
        size += len(raw)
        if size > LONG:
            break
    return size


def spots(doc, n):
    """[Spot] of the pictures seen on page n of an open document, from the bottom up."""
    try:
        page = doc[n]
        if length(doc, n) > LONG:
            return []
        if not page.get_images() and not any(re.search(rb"\bBI\b", stream(doc, x)) for x in contents(page)) and not page.get_xobjects():
            return []
        shown = [fitz.Rect(i["bbox"]) for i in placed(page)]  # What is on a hidden layer is not drawn
        grid = {}
        for r in shown:
            grid.setdefault((round(r.x0), round(r.y0)), []).append(r)

        def near(s):
            a = Mat(s.mat).rect(UNIT)
            return any(max(abs(p - q) for p, q in zip(r, a)) < .6 for x in (-1, 0, 1) for y in (-1, 0, 1) for r in grid.get((round(a.x0) + x, round(a.y0) + y), ()))
        return [s for s in _Page(doc, n).spots() if min(s.rect.width, s.rect.height) >= SMALL and near(s)]
    except BAD:
        return []


def at(found, x, y):
    """The topmost of the pictures found at that point."""
    return next((s for s in reversed(found) if s.rect.contains(fitz.Point(x, y)) and _on(s, x, y)), None)


def _on(s, x, y):
    m = Mat(s.mat)
    if abs(m.size()) < 1e-9:
        return False
    x, y = m.back().at(x, y)
    return -.01 <= x <= 1.01 and -.01 <= y <= 1.01


def moving(old, new, turn=0):
    """Transform that brings rectangle old onto rectangle new, turned clockwise by turn degrees first."""
    a, b, c, d = old
    p, q, r, s = new
    w, h = (d - b, c - a) if turn % 180 else (c - a, d - b)
    m = Mat((1, 0, 0, 1, -(a + c) / 2, -(b + d) / 2)) * Mat({0: (1, 0, 0, 1, 0, 0), 90: (0, 1, -1, 0, 0, 0), 180: (-1, 0, 0, -1, 0, 0), 270: (0, -1, 1, 0, 0, 0)}[turn % 360])
    return m * Mat(((r - p) / w, 0, 0, (s - q) / h, (p + r) / 2, (q + s) / 2))


def _fitted(s, w, h):
    """Transform for a new image of w by h pixels: upright, keeping its proportions, in the middle of where the old one is seen."""
    a, b, c, d, e, f = s.mat
    if min(abs(a) + abs(d), abs(b) + abs(c)) < .01 * (abs(a) + abs(b) + abs(c) + abs(d)):
        r = s.rect
        k = min(r.width / w, r.height / h)
        return Mat((w * k, 0, 0, -h * k, (r.x0 + r.x1 - w * k) / 2, (r.y0 + r.y1 + h * k) / 2))
    if a * d - b * c > 0:  # Kept as a mirror image
        c, d, e, f = -c, -d, e + c, f + d
    u, v = math.hypot(a, b), math.hypot(c, d)
    k = min(u / w, v / h)
    p, q = w * k / u, h * k / v
    return Mat((a * p, b * p, c * q, d * q, e + (a * (1 - p) + c * (1 - q)) / 2, f + (b * (1 - p) + d * (1 - q)) / 2))


def _shot(page, z):
    pm = page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False, annots=False)
    import numpy as np
    return np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.width, pm.n)[:, :, :3].astype(np.int16)


def _same(was, now, rects):
    """Whether both pages look the same outside rects and hold the same text."""
    said = lambda p: "".join(p.get_text(flags=fitz.TEXTFLAGS_TEXT | fitz.mupdf.FZ_STEXT_IGNORE_ACTUALTEXT).split())  # Text kept as a description of a picture goes with it
    if said(was) != said(now):
        return False
    for size in (2_000_000, 12_000_000):  # A shrunk picture can come out a little different when another use of it on the page is gone, so look again closer
        z = (size / max(1, abs(was.rect))) ** .5
        a, b = _shot(was, z), _shot(now, z)
        if a.shape != b.shape:
            return False
        d = abs(a - b).max(-1)
        for r in rects:
            d[max(0, int(r.y0 * z) - 2):max(0, int(r.y1 * z) + 3), max(0, int(r.x0 * z) - 2):max(0, int(r.x1 * z) + 3)] = 0
        if not (d > 24).any():
            return True
    return False


def change(data, s, how, box=None, turn=0, png=b"", sure=True):
    """(content, the picture's Spot after the change or None) with picture s changed. how is move (to rectangle box, turned by turn), delete, or swap (for the image png).
    The Spot's object number is that of before saving, so find the picture again to read its data. EditError if anything else on the page would change. Without sure that is not looked at, for what is only shown while dragging."""
    try:
        with opened(data) as was, opened(data) as d:
            p = _Page(d, s.page)
            old = next((x for x in p.spots() if x.path == s.path and max(abs(a - b) for a, b in zip(x.mat, s.mat)) < .01), None)
            if not old:
                raise EditError(GONE)
            m, want, new, fit = None, None, 0, None
            if how == "move":
                if min(s.rect.width, s.rect.height) < .1 or min(fitz.Rect(box).width, fitz.Rect(box).height) < 1:
                    raise EditError(NOT_SAFE)
                m = moving(s.box, box, turn)
                want = Mat(s.mat) * m
            elif how == "swap":
                desk = d.new_page()
                new = desk.insert_image(desk.rect, stream=png)
                pm = fitz.Pixmap(d, new)
                desk = None
                d.delete_page(len(d) - 1)
                p = _Page(d, s.page)
                fit = _fitted(s, pm.width, pm.height)
                want = fit
            part_resources(d, p.page.xref)
            p.change(s.path, how, m, box, new, fit)
            if how != "move" or len(s.path) > 1:  # The old image or the old copy of the form is no longer drawn here
                own_resources(d, [s.page])
            if how != "move":
                _forget(d, old.xref)
            p = None
            page = d[s.page]
            made = None
            if want:
                made = next((x for x in _Page(d, s.page).spots() if x.path == s.path and max(abs(a - b) for a, b in zip(x.mat, want)) < .05), None)
                if not made or how == "move" and max(abs(a - b) for a, b in zip(made.box, _cap(m.rect(s.full), d[s.page].rect))) > .5:
                    raise EditError(NOT_SAFE)
                if min(made.rect.width, made.rect.height) < 1:
                    raise EditError("이미지가 페이지 밖으로 나가 변경 사항을 적용하지 않았습니다.")
            if len(d) != len(was) or sure and not _same(was[s.page], page, [s.rect] + ([fitz.Rect(made.box)] if made else [])):
                raise EditError(NOT_SAFE)
            page = None
            return dump(d), made
    except BAD as e:
        raise EditError(NOT_SAFE) from e


def _forget(d, x):
    """Empties image x, and what only it uses, when no page draws it any more."""
    if not x:
        return
    pages = [*map(d.page_xref, range(len(d)))]
    pages = {*pages, *(_holder(d, y, "Resources") for y in pages)}  # A page without a list of its own draws with the one of the level above
    if x in reach(d, pages):
        own_resources(d)  # Pages may list an image they do not draw
    left = reach(d, pages)
    for y in reach(d, [x]) - left:
        if _is_stream(d, y) and d.xref_get_key(y, "Subtype")[1] == "/Image":
            d.update_object(y, "<<>>")
            d.update_stream(y, b"")


def taken(doc, s, exact=False):
    """Picture s as a file of its own (content, extension). The original data when it is shown whole and upright, else PNG of how it looks on the page with its see-through
    parts. The size in pixels is kept. Nothing else on the page is included. A picture sticking out a little stays whole, unless exact asks for just the part that is seen,
    so that positions on the page can be found in it."""
    from .ops import _image
    m, whole = s.mat, Mat(s.mat).rect(UNIT)
    level = abs(m[1]) + abs(m[2]) < .001 * (abs(m[0]) + abs(m[3])), abs(m[0]) + abs(m[3]) < .001 * (abs(m[1]) + abs(m[2]))
    least = .9999 if exact else .97
    cut = s.rect.width < least * whole.width or s.rect.height < least * whole.height
    info = min(placed(doc[s.page]), key=lambda i: max(abs(a - b) for a, b in zip(i["bbox"], whole)), default=None)
    wide = max(1, info["width"] if info else 1)
    b = None
    if s.xref and any(level) and doc.xref_get_key(s.xref, "ImageMask")[1] != "true":
        try:
            b, ext = _image(doc, s.xref, next((im[1] for im in doc[s.page].get_images(full=True) if im[0] == s.xref), 0))
            im = Image.open(io.BytesIO(b))
            im.load()
            lain = im.getexif().get(0x112, 1) not in (0, 1)  # Image programs would turn it by this, which a page does not
        except (*BAD, KeyError, OSError, Image.DecompressionBombError):  # One that image programs can't read is saved as it is drawn
            b = None
    if b:
        if lain or not (level[0] and m[0] > 0 > m[3] and not cut):
            im = im.convert("RGBA" if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info else "RGB")
            if level[1]:  # Stored lying down: its width runs down the page
                im = im.transpose(Image.Transpose.TRANSPOSE)
                right, down = m[2] < 0, m[1] > 0
            else:
                right, down = m[0] > 0, m[3] < 0
            if not right:
                im = im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            if not down:
                im = im.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
            if cut:
                kx, ky, r = im.width / whole.width, im.height / whole.height, s.rect
                x0, y0 = round((r.x0 - whole.x0) * kx), round((r.y0 - whole.y0) * ky)
                im = im.crop((x0, y0, max(x0 + 1, round((r.x1 - whole.x0) * kx)), max(y0 + 1, round((r.y1 - whole.y0) * ky))))
            im.info.pop("exif", None)
            out = io.BytesIO()
            im.save(out, "PNG")
            b, ext = out.getvalue(), "png"
        if _looks_like(doc, s, b):
            return b, ext
    z = wide / max(.1, math.hypot(m[0], m[1]))
    pm = _alone(doc, s, max(min(z, (36_000_000 / max(1, abs(s.rect))) ** .5), 1))
    if not pm:
        raise EditError("이 이미지는 따로 저장할 수 없습니다. '부분 캡처'를 사용하세요.")
    return pm.tobytes("png"), "png"


def _looks_like(doc, s, b):
    """Whether file b looks as the picture does on the page. Some documents change the colors or fade a picture while drawing it."""
    import numpy as np
    pm = _alone(doc, s, 240 / max(s.rect.width, s.rect.height))
    if not pm:
        return True
    shown = Image.frombytes("RGBa", (pm.width, pm.height), pm.samples).convert("RGBA")
    im, small = Image.open(io.BytesIO(b)).convert("RGBA"), tuple(max(1, n // 12) for n in shown.size)  # Only the overall colors count; fine lines come out differently at another size
    for back in "white", "black":
        u, v = (np.asarray(Image.alpha_composite(Image.new("RGBA", i.size, back), i).convert("RGB").resize(small, Image.Resampling.BOX)).astype(int) for i in (shown, im))
        if abs(u - v).mean() > 9:
            return False
    return True


def _alone(doc, s, z):
    """Pixmap of picture s and nothing else, with transparency. None if it can't be told apart."""
    try:
        with fitz.open() as d:
            copy_pages(d, doc, from_page=s.page, to_page=s.page)
            _Page(d, 0).change(s.path, "alone")
            return d[0].get_pixmap(matrix=fitz.Matrix(z, z), clip=s.rect, alpha=True, annots=False)
    except (EditError, *BAD):
        return None


def lifted(doc, s, z, most=None):
    """(pixmap of the page under the picture, pixmap of only the picture with transparency), both of the rectangle where it is seen, at zoom z. None if it can't be told apart,
    or if reading the content of the page takes longer than most seconds."""
    _LIMIT.until = most and time.monotonic() + most
    try:
        with fitz.open() as d:
            copy_pages(d, doc, from_page=s.page, to_page=s.page)
            one, clip = Spot(0, *(getattr(s, k) for k in ("path", "mat", "box", "full", "xref", "whole"))), s.rect
            bare = change(d.tobytes(), one, "delete", sure=False)[0]
            z = min(z, (8_000_000 / max(1, abs(clip))) ** .5)
            with opened(bare) as b:
                under = b[0].get_pixmap(matrix=fitz.Matrix(z, z), clip=clip, alpha=False, annots=False)
        own = _alone(doc, s, z)
        return own and (under, own)
    except (EditError, *BAD):
        return None
    finally:
        _LIMIT.until = None
