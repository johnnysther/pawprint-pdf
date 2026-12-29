"""Records the layout information inside the PDF so that items in a document freely arranged on blank pages can still be moved after saving and reopening.
It is written where the PDF standard sets aside space for each program (PieceInfo), so other viewers see an ordinary PDF."""
import base64
import hashlib
import json
import math
import re
import zlib

import pymupdf as fitz
from PIL import Image, ImageChops

from . import library
from .engine import BAD, Ink, Mask, Note, Picture, Stamp, Text, dump, opened, render

KEY = "PieceInfo/YorangPDF/Private"
MOST = 40_000_000  # Not written if larger than this


def keep(out, data, items):
    """The content out to be saved, with the background data and the items on it recorded. Not recorded if there are redactions, because the covered content could
    remain."""
    from .recover import pack
    if not items or len(data) > MOST or any(isinstance(i, Mask) or getattr(i, "group", "") for i in items):
        return out
    with opened(data) as d:
        if d.is_form_pdf:  # Old values that were in fields would remain in the background
            return out
    raw = zlib.compress(json.dumps({"v": 1, "mark": _mark(out), "base": base64.b64encode(data).decode(), "items": pack(items)}, ensure_ascii=False).encode("utf-8"), 6)
    with opened(out) as d:
        x = d.get_new_xref()
        d.update_object(x, "<<>>")
        d.update_stream(x, raw, new=True, compress=False)
        d.xref_set_key(d.pdf_catalog(), "PieceInfo", f"<</YorangPDF<</LastModified({fitz.get_pdf_now()})/Private {x} 0 R>>>>")
        return dump(d)


def _mark(data):
    """Value for recognizing the saved content. It changes if another program edits text, links or titles."""
    h = hashlib.sha256()
    with opened(data) as d:
        said = {k: v for k, v in (d.metadata or {}).items() if k in ("title", "author", "subject", "keywords")}
        h.update(repr((len(d), said, d.get_toc(), d.get_page_labels(), d.embfile_names())).encode("utf-8", "replace"))
        for p in d:
            h.update(p.read_contents())
            h.update(repr((tuple(p.rect), p.rotation, [(a.type, {k: a.info[k] for k in ("content", "title")}, [round(v) for v in a.rect]) for a in p.annots()],
                           [(k["kind"], k.get("uri"), k.get("page"), [round(v) for v in k["from"]]) for k in p.get_links()], len(list(p.widgets())))).encode("utf-8", "replace"))
    return h.hexdigest()


def _sound(items, n):
    """Whether the values of the items read from the file are usable."""
    num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and abs(v) < 1e5
    for i in items:
        if type(i) not in (Text, Ink, Note, Picture, Stamp) or type(i.page) is not int or not 0 <= i.page < n:
            return False
        for k, v in vars(i).items():
            if k in ("x", "y", "w", "h", "size", "width", "alpha", "angle") and not num(v) or k in ("w", "h", "size", "width") and v < 0 or k in ("text", "font", "label", "kind") and not isinstance(v, str):
                return False
            if k == "color" and not re.fullmatch("#[0-9a-fA-F]{6}", str(v)) or k == "fill" and not re.fullmatch("(#[0-9a-fA-F]{6})?", str(v)):
                return False
            if k == "points" and not (isinstance(v, list) and v and all(len(q) == 2 and all(map(num, q)) for q in v)):
                return False
    return True


def take(doc):
    """Takes out the layout information recorded in the document and deletes it from the document. None if there is none."""
    kind, v = doc.xref_get_key(doc.pdf_catalog(), KEY)
    if kind != "xref":
        return None
    try:
        raw = doc.xref_stream(int(v.split()[0])) or b""
    except (*BAD, OSError):  # The file may have been altered to point at something else
        raw = b""
    m = fitz.mupdf
    root = m.pdf_dict_gets(m.pdf_trailer(m.pdf_document_from_fz_document(doc)), "Root")
    m.pdf_dict_dels(m.pdf_dict_gets(root, "PieceInfo"), "YorangPDF")
    if not m.pdf_dict_len(m.pdf_dict_gets(root, "PieceInfo")):
        m.pdf_dict_dels(root, "PieceInfo")
    return raw


def _alike(a, b):
    """Whether the two documents look identical and no extra annotation or link missing from the layout information is present."""
    with opened(a) as p, opened(b) as q:
        if len(p) != len(q) or p.get_toc() != q.get_toc() or p.embfile_count() != q.embfile_count():
            return False
        for x, y in zip(p, q):
            if x.rect != y.rect or x.rotation != y.rotation or [(i.type[0], i.info["content"], i.info["title"]) for i in x.annots()] != [(i.type[0], i.info["content"], i.info["title"]) for i in y.annots()]:
                return False
            if len(x.get_links()) != len(y.get_links()) or len(list(x.widgets())) != len(list(y.widgets())):
                return False
            k = min(1, 700 / max(x.rect.width, x.rect.height))
            one, two = (Image.frombytes("RGB", (m.width, m.height), m.samples) for m in (z.get_pixmap(matrix=fitz.Matrix(k, k), alpha=False) for z in (x, y)))
            if one.size != two.size or max(hi for _, hi in ImageChops.difference(one, two).getextrema()) > 12:
                return False
    return True


def restore(data, raw):
    """(background, items). None if the document rebuilt from the layout information looks different from the file: it was edited by another program or the
    information is corrupt."""
    from .recover import unpack
    try:
        z = zlib.decompressobj()
        text = z.decompress(raw, MOST * 3)
        if z.unconsumed_tail:
            return None
        got = json.loads(text)
        base, items = base64.b64decode(got["base"]), unpack(got["items"])
        with opened(base) as d:
            if not items or not _sound(items, len(d)) or got["mark"] != _mark(data):
                return None
        return (base, items) if _alike(render(base, items), data) else None
    except Exception as e:  # Read from a file of unknown origin, so there is no telling what it contains
        library.log_error(e)
        return None
