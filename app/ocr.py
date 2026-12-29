"""Korean OCR built into Windows. Documents are not sent off the PC."""
import ctypes
import itertools
import re
from functools import cache

import pymupdf as fitz
from PIL import Image

from . import fonts, lang
from .engine import BAD, EditError, _key, _nums, _turn_note, _value, dump, number_notes, opened, stand, upright
from .ops import _unseen
from .textedit import covered, is_scan

DPI = 180  # resolution of images for text recognition. This value is the most accurate between 120 and 300


@cache
def _stay():
    """Keep Windows from unloading the recognition feature when a task ends. If it is unloaded, the program can crash at the next recognition."""
    ctypes.windll.ole32.CoIncrementMTAUsage(ctypes.byref(ctypes.c_void_p()))


def _engine():
    from winrt.windows.globalization import Language
    from winrt.windows.media.ocr import OcrEngine
    tags = {"en": ("en-US", "en-GB"), "ja": ("ja",), "zh": ("zh-Hans-CN",)}
    want = ["ko"] if lang.korean() else [*tags.get(lang.system(), ("ko",)), *tags[lang.now]]  # Documents are more often in the language of Windows than in that of the screen
    e = next(filter(None, (OcrEngine.try_create_from_language(Language(k)) for k in want)), None)
    if not e and not lang.korean():
        e = OcrEngine.try_create_from_user_profile_languages()
    if not e:
        raise EditError("Windows에 한국어 텍스트 인식 기능이 설치되어 있지 않습니다. Windows 설정에서 한국어를 추가하세요.")
    return e


def read(im):
    """Return (list of lines, skew). A line is [(word, x0, y0, x1, y1)] with coordinates in pixels, and skew is in degrees. If skew is not 0, the coordinates are of
    the deskewed image, and rotating by that much around the image center gives the original position."""
    import asyncio  # loading this at startup makes the window appear late

    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.storage.streams import DataWriter
    _stay()
    r, g, b = im.convert("RGB").split()
    w = DataWriter()
    w.write_bytes(Image.merge("RGBA", (b, g, r, Image.new("L", im.size, 255))).tobytes())
    bmp = SoftwareBitmap.create_copy_from_buffer(w.detach_buffer(), BitmapPixelFormat.BGRA8, im.width, im.height)
    eng = _engine()

    async def go():
        return await eng.recognize_async(bmp)
    out, got = [], asyncio.run(go())
    for ln in got.lines:
        row = [(x.text, x.bounding_rect.x, x.bounding_rect.y, x.bounding_rect.x + x.bounding_rect.width,
                x.bounding_rect.y + x.bounding_rect.height) for x in ln.words]
        if row:
            out.append(row)
    return out, got.text_angle or 0


def page_image(page, dpi=DPI, notes=True):
    dpi = min(dpi, int(9000 * 72 / max(page.rect.width, page.rect.height)))
    pm = page.get_pixmap(dpi=dpi, alpha=False, annots=notes)
    return Image.frombytes("RGB", (pm.width, pm.height), pm.samples), 72 / dpi


def without_lines(im):
    """Image with the long lines of tables erased. Keeps the lines from being read as joined to characters."""
    import numpy as np
    a = np.array(im.convert("L"))
    dark, k = a < 150, max(30, int(im.width * .035))
    for m, turned in ((dark, False), (dark.T.copy(), True)):
        if m.shape[1] <= k:
            continue
        c = np.cumsum(np.pad(m.astype("int32"), ((0, 0), (1, 0))), 1)
        full = (c[:, k:] - c[:, :-k]) == k
        out = np.zeros_like(m)
        for r in np.where(full.any(1))[0]:
            for x in np.where(np.diff(np.concatenate(([0], full[r].astype("int8"), [0]))))[0].reshape(-1, 2):
                out[r, x[0]:x[1] + k - 1] = True
        a[out.T if turned else out] = 255
    return Image.fromarray(a).convert("RGB")


BARE = "YrRead"  # mark left on a page that was recognized but had no text found. It is so that photo-only pages are not suggested for recognition again


def bare(page):
    """Whether the page was recognized but no text was found."""
    return _key(page.parent, page.xref, BARE)[1] == "true"


def _outlined(page):
    """Whether this is a page with characters converted to curves. An empty table of only lines, or a form with only fields, has no text to recognize."""
    if page.get_xobjects():  # reading the inner content too takes long. Assume there may be text
        return True
    return sum(1 for _ in itertools.islice(re.finditer(rb"[\d.]\s+[cvy](?=\s)", page.read_contents()), 40)) == 40


def needs(page):
    """Whether the page needs text recognition. It is a page with content visible only as images that has not been recognized yet. It counts as a scanned page even
    with a footer or directly added text."""
    if bare(page):
        return False
    n = len(page.get_text().strip())
    if n < 10:
        kinds = {kind for kind, *_ in page.get_bboxlog()}
        if any(k.startswith(("fill-im", "fill-sh")) for k in kinds):  # images, image masks, gradients
            return not _unseen(page)
        return any("path" in k for k in kinds) and not _unseen(page) and _outlined(page)
    return covered(page) > .4 and not _unseen(page) and _written(page, 4 if n < 200 else 60)


def was_read(page):
    """Whether this is a scanned page with recognized text."""
    return bare(page) or _unseen(page) and bool(page.get_image_info())


def scans(data):
    """Yield, page by page, whether each needs text recognition."""
    with opened(data) as d:
        for p in d:
            yield needs(p)


def unread(data):
    """List of pages needing text recognition."""
    with opened(data) as d:
        return [p.number for p in d if needs(p)]


def wordless(data):
    """List of pages that were recognized but had no text found."""
    with opened(data) as d:
        return [p.number for p in d if bare(p)]


def _paper(page, dpi, least):
    """(page rendered in gray, paper color). None for a photo where the even background is less than least."""
    import numpy as np
    pm = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY, alpha=False)
    a = np.frombuffer(pm.samples, "uint8").reshape(pm.height, pm.stride)[:, :pm.width].astype(int)
    paper = np.bincount(a.ravel()).argmax()
    return (a, paper) if paper >= 130 and (abs(a - paper) < 40).mean() >= least else None


def _written(page, least):
    """Whether there is text inside the images. It is so that slides with a photo or color as background are not treated as scanned pages. Tables and shapes are not
    images, so they are left out.
    A pixel row that text runs through changes brightness many times. least is the number of such rows, and one line of text is about 8 rows."""
    import numpy as np
    if not _paper(page, 18, .5):  # photos that do not look like paper are filtered out first with a small rendering
        return False
    try:
        with fitz.open() as d:
            d.insert_pdf(page.parent, from_page=page.number, to_page=page.number, links=False, annots=False, widgets=False)
            p = d[0]
            p.set_rotation(0)
            p.add_redact_annot(p.rect, fill=False, cross_out=False)
            p.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED, text=fitz.PDF_REDACT_TEXT_REMOVE)
            p.set_rotation(page.rotation)
            got = _paper(p, 72, .62)
    except BAD:  # a broken page that cannot be moved is looked at as is
        got = _paper(page, 72, .62)
    if not got:
        return False
    a, paper = got
    for w in page.get_text("words"):
        x0, y0, x1, y1 = (max(0, int(v)) for v in fitz.Rect(w[:4]) * page.rotation_matrix)
        a[y0:y1 + 1, x0:x1 + 1] = paper
    return bool(((abs(np.diff(a)) > 25).sum(1) >= 12).sum() >= least)


def _only_scan(page):
    """Whether the page is only a scanned image. It is taken as such if fewer than 10 characters are visible on screen. Invisible text added by recognition is not
    counted."""
    return len(page.get_text().strip()) < 10 or is_scan(page) and sum(len(s["chars"]) for s in page.get_texttrace() if s["type"] != 3) < 10


def skew(im):
    """Skew angle (degrees). Finds the angle at which horizontal lines line up most sharply."""
    import numpy as np
    g = im.convert("L")
    g.thumbnail((900, 900))
    g = g.point(lambda v: 255 if v < 140 else 0)

    def score(a):
        s = np.asarray(g.rotate(a, resample=Image.Resampling.BILINEAR), dtype="float32").sum(axis=1)
        return float(((s[1:] - s[:-1]) ** 2).sum())
    best = max((x * .5 for x in range(-10, 11)), key=score)
    best = max((best + x * .1 for x in range(-5, 6)), key=score)
    return round(best, 1)


def scanned(page):
    """Whether the page can be deskewed. A scanned image must cover the page, with hardly any other text."""
    return covered(page) > .7 and _only_scan(page)


def _colors(page):
    import numpy as np
    pm = page.get_pixmap(dpi=72, colorspace=fitz.csRGB, alpha=False, annots=False)
    return np.frombuffer(pm.samples, "uint8").reshape(pm.height, pm.stride)[:, :pm.width * 3].reshape(pm.height, pm.width, 3)


def _marks(a, edges=False):
    """Pixels with text or pictures. Some, like yellow text, cannot be told from paper by brightness, so each color is checked. Without edges, shadows that gradually
    darken at the borders are excluded."""
    import numpy as np
    from PIL import ImageFilter

    from .cleanscan import _flood
    out = np.zeros(a.shape[:2], bool)
    edge = out.copy()
    edge[[0, -1]] = edge[:, [0, -1]] = True
    for a in np.moveaxis(a, 2, 0):
        im = Image.fromarray(np.ascontiguousarray(a))
        near = lambda f, n: np.asarray(im.filter(f(n))).astype(int)
        deep = np.asarray(im.filter(ImageFilter.MaxFilter(15)).filter(ImageFilter.MinFilter(15))).astype(int) - a
        mid = np.median(deep)
        mark = deep > np.clip(mid + 6 * 1.48 * np.median(abs(deep - mid)), 10, 45)  # the paper grain is not counted
        mark |= a < np.median(a) - 25
        out |= mark if edges else mark & ~_flood(edge, near(ImageFilter.MaxFilter, 3) - near(ImageFilter.MinFilter, 3) <= 12)
    return out


def _beyond(page):
    """Whether there is anything outside the visible area. A scanned image about 1pt larger than the paper does not count."""
    import numpy as np

    from .ops import _uncrop
    d = page.parent
    see, back = _uncrop(page)
    page = d.reload_page(page)
    z = min(1.5, 3000 / max(page.rect.width, page.rect.height))
    pm = page.get_pixmap(matrix=fitz.Matrix(z, z), colorspace=fitz.csRGB, alpha=False, annots=False)
    a = np.frombuffer(pm.samples, "uint8").reshape(pm.height, pm.width, 3).copy()
    r = (see + (-1, -1, 1, 1)) * z
    a[max(0, int(r.y0)):int(r.y1) + 1, max(0, int(r.x0)):int(r.x1) + 1] = 255
    for k, v in back.items():
        d.xref_set_key(page.xref, k, v)
    d.reload_page(page)
    return bool((a < 252).any())


def _spots(page):
    """(four corners of characters written in the page content (invisible ones too), centers of links, notes and fields). Notes are only moved, not rotated."""
    d, up, x = page.parent, page.transformation_matrix, page.xref
    notes = [fitz.Rect(_nums(_value(d, x, "Rect"))[:4]) * up for x, *_ in page.annot_xrefs() if x]
    kept = d.xref_get_key(x, "Annots")[1]
    d.xref_set_key(x, "Annots", "null")  # values shown in fields are not counted
    page = d.reload_page(page)
    words = [fitz.Rect(c[3]) for s in page.get_texttrace() for c in s["chars"] if chr(c[0]).strip()]
    d.xref_set_key(x, "Annots", kept)
    d.reload_page(page)
    return [p for r in words for p in (r.tl, r.tr, r.bl, r.br)], [(r.tl + r.br) / 2 for r in notes]


def _empty(a, r, spots):
    """Whether there is nothing under the field rectangle r in the page rendering a (1pt is one pixel). Only then does nothing get exposed or covered when the field
    moves separately from the page content."""
    import numpy as np
    big = r + (-1, -1, 1, 1)
    part = a[max(0, int(big.y0)):int(big.y1) + 1, max(0, int(big.x0)):int(big.x1) + 1]
    far = abs(part.reshape(-1, 3).astype(int) - np.median(part, axis=(0, 1))) if part.size else np.full((1, 3), 255)
    grain = np.median(far, 0) * 1.48  # paper grain. A pixel far outside this means something is there
    return bool(((far.max(0) <= 7) | (grain <= 8) & (far.max(0) <= 6 * np.maximum(grain, 1.48))).all()) and not any(p in big for p in spots)


def _same_after(was, now, spots, rect, turn):
    """Whether no content leaves the paper and disappears, or comes in from outside the paper, when rotating."""
    import numpy as np
    if not all(p in rect + (-1, -1, 1, 1) for p in spots):  # an invisible character is outside the paper
        return False
    here = Image.new("L", (was.shape[1], was.shape[0]), 255)
    out, new = (np.asarray(here.rotate(k, Image.Resampling.NEAREST, fillcolor=0)) == 0 for k in (-turn, turn))
    few = 7  # a few speck pixels left at the boundary are not treated as content
    if np.count_nonzero(_marks(was) & out) > few or now.shape != was.shape or np.count_nonzero(_marks(now, True) & new) > few:
        return False
    mid, m = (rect.tl + rect.br) / 2, fitz.Matrix(turn)
    return all((p in rect) == ((p - mid) * fitz.Matrix(m.a, -m.b, -m.c, m.d, 0, 0) + mid in rect) for p in spots)


def straighten(data, pages=None, step=lambda i, n: None):
    """Deskew pages covered by a scanned image (scanned) if they are tilted. The content is drawn rotated without recreating the image, so quality is unchanged.
    Recognized text, links and notes are moved by the skew and kept. Pages where rotating would hide or newly reveal content are left as is. (contents, list of
    deskewed pages)"""
    lean = {}
    with opened(data) as d:
        todo = [i for i in (pages if pages is not None else range(len(d))) if scanned(d[i])]
        for k, i in enumerate(todo):
            step(k, len(todo))
            a = skew(page_image(d[i], notes=False)[0])
            if .3 <= abs(a) <= 5:
                lean[i] = a
    while lean:
        out, done = _turned(data, lean, step)
        if len(done) == len(lean):
            return out, done
        lean = {i: lean[i] for i in done}  # leave no trace of changes on pages that were decided not to be deskewed
    return data, []


def _turned(data, lean, step):
    """(contents, deskewed pages) with the pages in lean {page: skew} deskewed. Pages with content that would disappear or newly show are left out."""
    done = []
    with opened(stand(data, lean)) as d:
        number_notes(d, lean)  # saving merges links with identical content, so split them to keep other pages' links from being moved too
        for i, a in lean.items():
            step(0, 0)
            p, turn = d[i], fitz.Matrix(a)
            if any(kind not in (fitz.PDF_ANNOT_LINK, fitz.PDF_ANNOT_TEXT, fitz.PDF_ANNOT_POPUP, fitz.PDF_ANNOT_WIDGET) for x, kind, _ in p.annot_xrefs() if x) or _beyond(p):  # shapes and stamps do not rotate with the page content, so what they covered gets exposed
                continue
            p = d[i]
            was, (words, mids) = _colors(p), _spots(p)
            p = d[i]
            fields = [(fitz.Rect(_nums(_value(d, x, "Rect"))[:4]) * p.transformation_matrix).normalize() for x, kind, _ in p.annot_xrefs() if x and kind == fitz.PDF_ANNOT_WIDGET]
            if not all(_empty(was, r, words) for r in fields):
                continue
            upright(p)
            box, old = p.cropbox, d.xref_get_key(p.xref, "Contents")[1]
            c = fitz.Point((box.x0 + box.x1) / 2, p.mediabox.y1 - (box.y0 + box.y1) / 2)
            m = fitz.Matrix(1, 0, 0, 1, -c.x, -c.y) * turn * fitz.Matrix(1, 0, 0, 1, c.x, c.y)
            fitz.TOOLS._insert_contents(p, b"q %f %f %f %f %f %f cm\n" % tuple(m), False)
            fitz.TOOLS._insert_contents(p, b"\nQ\n", True)
            p = d.reload_page(p)
            now, mid = _colors(p), (p.rect.tl + p.rect.br) / 2
            spin = lambda q: (q - mid) * fitz.Matrix(turn.a, -turn.b, -turn.c, turn.d, 0, 0) + mid
            fields = [r + (go.x, go.y, go.x, go.y) for r in fields for go in [spin((r.tl + r.br) / 2) - (r.tl + r.br) / 2]]
            if not _same_after(was, now, words + mids, p.rect, a) or not all(r in p.rect and _empty(now, r, map(spin, words)) for r in fields):
                d.xref_set_key(p.xref, "Contents", old)
                continue
            for x in [x for x, *_ in p.annot_xrefs() if x]:
                r = fitz.Rect(_nums(_value(d, x, "Rect"))[:4])
                m = (r.tl + r.br) / 2
                go = (m - c) * turn + c - m
                _turn_note(d, x, fitz.Matrix(1, 0, 0, 1, go.x, go.y), 0, {})
            done.append(i)
        return dump(d), done


def _squeeze(im, gap=2):
    """Narrow wide gaps between characters. (image, left position of the first character)"""
    import numpy as np
    a = np.array(im.convert("L"))
    dark = np.where((a < 150).any(0))[0]
    if not len(dark):
        return im, 0
    keep, run = [], 0
    ink = set(dark.tolist())
    for i in range(dark[0], dark[-1] + 1):
        run = 0 if i in ink else run + 1
        if run <= gap:
            keep.append(i)
    return Image.fromarray(a[:, keep]).convert("RGB"), int(dark[0])


def _missed_cells(page, within=None):
    """Crop large just the table cells missed at first and read them once more. Short, spaced-apart characters, like a spread-out 'Address' label, are often missed.
    Coordinates are in page pt."""
    from .blanks import _scan_lines, has_ink
    ls = _scan_lines(page)
    if not 4 <= len(ls) <= 400:
        return []
    out, mids = [], [fitz.Point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2) for w in page.get_text("words")]
    for t in page.find_tables(add_lines=ls).tables:
        for b in [c for c in t.cells if c][:200]:
            b = fitz.Rect(b)
            if b.width < 24 or b.height < 10 or b.height > 60 or within and (b.tl + b.br) / 2 not in within or any(m in b for m in mids) or not has_ink(page, b):
                continue
            for dpi, gap in ((110, 2), (140, 2), (130, 6)):  # depending on the size it may or may not be read
                pm = page.get_pixmap(clip=b + (2, 2, -2, -2), dpi=dpi, alpha=False)
                im, x0 = _squeeze(Image.frombytes("RGB", (pm.width, pm.height), pm.samples), gap)
                big = Image.new("RGB", (im.width + 80, im.height + 80), "white")
                big.paste(im, (40, 40))
                k, left, top = 72 / dpi, b.x0 + 2 + x0 * 72 / dpi, b.y0 + 2
                got = [r for r in read(big)[0] if sum("가" <= c <= "힣" for w in r for c in w[0]) >= 2]
                out += [[(w[0], (w[1] - 40) * k + left, (w[2] - 40) * k + top, (w[3] - 40) * k + left, (w[4] - 40) * k + top) for w in r] for r in got]
                if got:
                    break
    return out


def _write(page, rows, angle=0):
    """Lay the read characters invisibly. Coordinates (pt) are in place after rotating by angle around the page center. Each word is stretched to the width seen in
    the image,
    and places that already have text are skipped. True if any word was added."""
    text = "".join(w[0] for r in rows for w in r)
    path = fonts.rescue(text)
    font = fonts.small(text, *path)
    there = [fitz.Rect(w[:4]) for w in page.get_text("words")]
    mid, turn, up, out = page.rect.br / 2, fitz.Matrix(angle), ~page.transformation_matrix, []
    put = lambda x, y: (fitz.Point(x, y) - mid) * turn + mid
    for row in rows:
        low, h = max(w[4] for w in row), max(w[4] - w[2] for w in row)
        for n, (s, x0, y0, x1, y1) in enumerate(row):
            c, half = put((x0 + x1) / 2, (y0 + y1) / 2), fitz.Point(x1 - x0, y1 - y0) / 2
            r = fitz.Rect(c - half, c + half)
            if any(abs(r & q) > .5 * min(abs(r), abs(q)) for q in there):
                continue
            wide = fonts.width(s, *path) or 1
            size = max(2, h * .85, min((x1 - x0) / wide, h * 1.1))
            k, o = (x1 - x0) / wide / size, put(x0, (low if low - y1 < h * .25 else y1) - h * .16) * up
            out.append("%.2f Tf %.5f %.5f %.5f %.5f %.2f %.2f Tm <%s> Tj" % (
                size, k * turn.a, -k * turn.b, turn.b, turn.a, o.x, o.y, "".join("%04x" % font.has_glyph(ord(c)) for c in s + " " * (n < len(row) - 1))))
    if out:
        name = f"Yr{page.parent.xref_length()}"
        page.insert_font(fontname=name, fontbuffer=font.buffer)
        fitz.TOOLS._insert_contents(page, ("\nq BT 3 Tr\n" + "\n".join(f"/{name} {x}" for x in out) + "\nET Q\n").encode(), True)
    return bool(out)


def _recognize(p, im, z, within=None):
    """Read the characters in im, the rendering of page p, and lay them invisibly. z is the size of one pixel (pt), and with within, only table cells inside that
    rectangle are looked at. True if any text was added."""
    a = skew(im)
    if abs(a) >= .3:  # deskew only for reading. The page is left as is and the read characters are inserted rotated by the skew
        im = im.rotate(a, resample=Image.Resampling.BICUBIC, expand=True, fillcolor="white")
    else:
        a = 0
    rows, more = read(without_lines(im))
    x, y = p.rect.width / 2 - im.width / 2 * z, p.rect.height / 2 - im.height / 2 * z
    new = _write(p, [[(w[0], w[1] * z + x, w[2] * z + y, w[3] * z + x, w[4] * z + y) for w in r] for r in rows], a + more) if rows else False
    if new:
        _write(p, _missed_cells(p, within))  # tables can be found only after the characters are laid
    return new


def add_text(data, step=lambda i, n: None):
    """Lay invisible characters on scanned pages so that find, copy and cover work. Pages where no text was found are marked. (contents, list of pages read)"""
    done = []
    todo = unread(data)
    with opened(stand(data, todo)) as d:
        for k, i in enumerate(todo):
            step(k, len(todo))
            p = d[i]
            upright(p)
            im, z = page_image(p)
            if _recognize(p, im, z):
                done.append(i)
            else:
                d.xref_set_key(p.xref, BARE, "true")
        return (dump(d) if todo else data), done
