"""Fit page size. Brings a document with mixed sizes to one size. Content is shrunk or enlarged keeping proportions and centered, and fields, links and notes move
with it. Called when used."""
import html
import math
import re

import pymupdf as fitz

from .engine import (EditError, _boxes, _forget_note, _key, _move_patterns, _nums, _turn_goals, _turn_note, _value, crop, drop_notes, drop_widgets, dump, forget_fields, number_notes, opened, stand, upright)
from .ops import BLEED, flat
from .sheets import PAPERS

SIZES = [(k, *PAPERS[k]) for k in ("A4", "A3", "B5", "B4", "A5", "Letter", "Legal")]
KEEP, TALL, WIDE = "keep", "tall", "wide"
SAME = .75  # Differences smaller than this (pt) count as the same size


def goal(size, base, way=KEEP):
    """Size when fitting a page of size size to base (width, height). way is the orientation."""
    a, b = sorted(base)
    return (b, a) if way == WIDE or way == KEEP and size[0] > size[1] else (a, b)


def plan(sizes, base, way=KEEP, pages=None):
    """{page: new size} for pages whose size changes. sizes is the visible size of each page."""
    out = {}
    for n in range(len(sizes)) if pages is None else pages:
        to = goal(sizes[n], base, way)
        if max(abs(a - b) for a, b in zip(to, sizes[n])) > SAME:
            out[n] = to
    return out


def spot(size, to):
    """(scale, left margin, top margin) when fitting a page of size size to to."""
    k = min(to[0] / size[0], to[1] / size[1])
    return k, (to[0] - size[0] * k) / 2, (to[1] - size[1] * k) / 2


def moved(r, size, to):
    """Where the on-screen rectangle r moves to."""
    k, x, y = spot(size, to)
    return r[0] * k + x, r[1] * k + y, r[2] * k + x, r[3] * k + y


class Changed(EditError):
    """There are pages (pages) whose appearance would change if resized."""

    def __init__(self, pages):
        super().__init__("페이지 크기를 변경하면 내용의 모양이 달라질 수 있어 작업을 중단했습니다. 문서는 변경되지 않았습니다.")
        self.pages = pages


def _hidden(data, pages):
    """Pages where things outside the visible part must be cut off. All layers are turned on for the check so hidden layer content is seen too."""
    with opened(data) as d:
        d.xref_set_key(d.pdf_catalog(), "OCProperties", "null")
        with opened(d.tobytes()) as o:
            return [n for n in pages if _sticks_out(o[n])]


def _away(r, see):
    """Whether rectangle r does not overlap see. Lines with zero width or height are checked too."""
    return r.x1 <= see.x0 or r.x0 >= see.x1 or r.y1 <= see.y0 or r.y0 >= see.y1


def _sticks_out(p):
    """Anything not overlapping the visible part is counted, and anything straddling it is counted if it sticks out even 1pt. Only straddling shapes are not counted up
to BLEED, since many are backgrounds extended into the trim margin. Notes and links entirely outside are erased by _drop_far."""
    see = p.rect
    big, wide = see + (-1, -1, 1, 1), see + (-BLEED, -BLEED, BLEED, BLEED)
    for kind, r, *_ in p.get_bboxlog():
        r = fitz.Rect(r)
        if kind != "fill-shade" and (_away(r, see) or r not in (wide if kind.endswith("path") else big)):  # Gradients are sometimes written as infinitely wide
            return True
    return any(kind not in (fitz.PDF_ANNOT_LINK, fitz.PDF_ANNOT_POPUP) and r not in big and not _away(r, see) for _, kind, r in _boxes(p))


def _drop_far(p):
    """Erase notes, fields and links that are only outside the visible part, and keep only the visible part of links that straddle it."""
    d, see = p.parent, p.rect
    far = {x for x, kind, r in _boxes(p) if kind != fitz.PDF_ANNOT_POPUP and _away(r, see)}
    if far:
        if drop_widgets(p, lambda w: w.xref in far):
            forget_fields(d)
        drop_notes(p, lambda a: a.xref in far)
    for x, kind, r in _boxes(p):
        if kind == fitz.PDF_ANNOT_LINK and r not in see:
            if x in far:
                _forget_note(d, p.xref, x)
            else:
                d.xref_set_key(x, "Rect", "[%.5f %.5f %.5f %.5f]" % tuple(((r & see) * ~p.transformation_matrix).normalize()))
                d.xref_set_key(x, "QuadPoints", "null")


def _changed(was, now, sizes, step):
    """Resized pages whose rendering with annotations and fields differs from the original, or that show something in the new margins."""
    import numpy as np
    out = []
    with opened(was) as a, opened(now) as b:
        for n, to in sizes.items():
            step(0, 0)
            for d in (a, b):  # Note icons are drawn at a fixed size regardless of page size, so compare without them
                for x in map(int, re.findall(r"(\d+) 0 R", _value(d, d.page_xref(n), "Annots"))):
                    if _key(d, x, "Subtype")[1] in ("/Text", "/FileAttachment"):
                        d.xref_set_key(x, "F", "2")
            z = min(1.5, 1000 / max(to))
            k, x, y = spot((a[n].rect.width, a[n].rect.height), to)
            w, h = math.ceil(to[0] * z / 8) * 8, math.ceil(to[1] * z / 8) * 8
            got = []
            for p, m in ((a[n], fitz.Matrix(k * z, 0, 0, k * z, x * z, y * z)), (b[n], fitz.Matrix(z, z))):
                pm = p.get_pixmap(matrix=m, alpha=False)
                v, X, Y = np.full((h, w, 3), 255, np.float32), max(0, pm.x), max(0, pm.y)
                raw = np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.width, 3)[:h - Y, :w - X]
                v[Y:Y + raw.shape[0], X:X + raw.shape[1]] = raw
                got.append(v.reshape(h // 8, 8, w // 8, 8, 3).mean((1, 3)))
            if (abs(got[0] - got[1]).max(2) > 40).sum() > 3:
                out.append(n)
    return out


def fit(data, sizes, step=lambda i, n: None):
    """Change sizes according to sizes {page: (width, height)}. Content that was cropped out of view is erased from the file so it does not show up in the margins.
    If any page would look different, nothing is changed and Changed is raised."""
    if not sizes:
        return data
    given = data
    data = stand(data, set(sizes))  # Rotated pages are also fitted based on how they appear
    hid, most, ticks = _hidden(data, sizes), len(sizes), 0
    step(0, most)
    long = most * 4 // 5 if hid else 0  # Erasing the cropped content takes almost all of the time

    def tick(*_):
        """Called about six times per page while erasing."""
        nonlocal ticks
        ticks += 1
        step(min(long, ticks * long // (6 * len(hid))), most)
    if hid:
        with opened(data) as d:
            boxes = {n: (0, 0, d[n].rect.width, d[n].rect.height) for n in hid}
        data = crop(data, boxes, False, tick)
        if flat(data) - flat(given) - set(sizes):  # Even other pages sharing the content were turned into images
            raise Changed(hid)
    with opened(data) as d:
        number_notes(d, set(sizes))
        moves, done = {}, set()
        for i, (n, to) in enumerate(sizes.items()):
            step(long + i * (most - long) // most, most)
            p = d[n]
            _drop_far(p)
            m, c, x = p.mediabox, p.cropbox, p.xref
            k, left, top = spot((c.width, c.height), to)
            x0, y0, y1 = c.x0, m.y1 - c.y1, m.y1 - c.y0  # The visible part written in file coordinates
            move = fitz.Matrix(k, 0, 0, k, left - x0 * k, to[1] - top - y1 * k)
            upright(p)
            fitz.TOOLS._insert_contents(p, b"q %.6f 0 0 %.6f %.5f %.5f cm %.5f %.5f %.5f %.5f re W n\n" % (k, k, move.e, move.f, x0, y0, c.width, y1 - y0), False)
            fitz.TOOLS._insert_contents(p, b"\nQ\n", True)
            _move_patterns(d, x, move)
            for y in {y for y, *_ in p.annot_xrefs() if y} - done:  # A field shared by several pages is moved only once
                _turn_note(d, y, move, 0, {})
                _scale_note(d, y, k)
                done.add(y)
            for key in ("MediaBox", "CropBox"):
                d.xref_set_key(x, key, "[0 0 %.6g %.6g]" % tuple(to))
            for key in ("BleedBox", "TrimBox", "ArtBox", "Thumb"):
                d.xref_set_key(x, key, "null")
            _drop_view(d, x, k)
            moves[x] = tuple(move)
        p = None
        _turn_goals(d, moves)
        out = dump(d)
    bad = _changed(given, out, sizes, step)
    if bad:
        raise Changed(bad)
    return out


_TAG, _STYLE = re.compile(r"<\w[^<>]*>"), re.compile(r"""(\bstyle\s*=\s*(["']))(.*?)\2""", re.S)


def _css(s, k):
    """The style with only the font size setting scaled by k. Numbers in quoted font names are left as is."""
    size = lambda m: "%.4g" % (float(m[1]) * k) if m[1] else m[0]
    return re.sub(r"(?<![\w-])(?:font|font-size|line-height)\s*:(?:\"[^\"]*\"|'[^']*'|[^;\"'])*", lambda m: re.sub(r"\"[^\"]*\"|'[^']*'|(?<![\w.])(\d*\.?\d+)(?=pt\b)", size, m[0]), s)


_SIZE = re.compile(r"(?<![\w.#/-])(\d*\.?\d+)(\s+Tf\b)")


def _scale_note(d, x, k):
    """Scale the text size and border width of fields and text boxes too. Otherwise they are drawn at the original size when edited again."""
    kind = _key(d, x, "Subtype")[1]
    if kind in ("/Widget", "/FreeText"):
        was, up = _key(d, x, "DA"), x
        for _ in range(20):  # Text size may also be inherited from a parent field
            if was[0] == "string" or kind != "/Widget" or _key(d, up, "Parent")[0] != "xref":
                break
            up = int(_key(d, up, "Parent")[1].split()[0])
            was = _key(d, up, "DA")
        if was[0] != "string" and kind == "/Widget":
            was = _key(d, d.pdf_catalog(), "AcroForm/DA")
        if was[0] == "string":
            new = _SIZE.sub(lambda m: "%.4g%s" % (float(m[1]) * k, m[2]), was[1])  # 0 means the size is chosen automatically, so it stays
            if new != was[1]:
                d.xref_set_key(x, "DA", fitz.get_pdf_str(new))
    if kind == "/FreeText":
        for key in ("DS", "RC"):
            t, v = _key(d, x, key)
            if t == "string":
                d.xref_set_key(x, key, fitz.get_pdf_str(_css(v, k) if key == "DS" else _TAG.sub(lambda m: _STYLE.sub(lambda s: s[1] + html.escape(_css(html.unescape(s[3]), k)) + s[2], m[0]), v)))
    bs = _value(d, x, "BS")
    w = re.search(r"(?<=/W)\s*(\d*\.?\d+)", bs)
    if w:
        d.xref_set_key(x, "BS", f"{bs[:w.start()]} {float(w[1]) * k:.4g}{bs[w.end():]}")
    elif bs.endswith(">>"):  # If not written, it is 1pt
        d.xref_set_key(x, "BS", f"{bs[:-2]}/W {k:.4g}>>")
    b = _value(d, x, "Border")
    if b.startswith("[") and "R" not in b:
        d.xref_set_key(x, "Border", re.sub(r"[-+]?\d*\.?\d+", lambda m: "%.4g" % (float(m[0]) * k), b))
    elif not bs and kind in ("/Line", "/Square", "/Circle", "/Ink", "/Polygon", "/PolyLine", "/Widget", "/FreeText"):
        d.xref_set_key(x, "BS", f"<</W {k:.4g}>>")
    r = _nums(_value(d, x, "RD"))
    if len(r) == 4:
        d.xref_set_key(x, "RD", "[%.6g %.6g %.6g %.6g]" % tuple(v * k for v in r))


def _drop_view(d, x, k):
    """Measurement information for drawings (VP). The scale would be wrong after resizing, so it is removed."""
    if k != 1 and _key(d, x, "VP")[0] != "null":
        d.xref_set_key(x, "VP", "null")
