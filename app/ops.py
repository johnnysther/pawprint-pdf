"""Operations on the whole document, such as organizing pages, merging, print layout, compression, comparison and table extraction."""
import hashlib
import io
import math
import re
from collections import Counter
from contextlib import suppress
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path

import pymupdf as fitz
from PIL import Image, ImageChops

from .glyphs import trim
from .lang import tr
from .letters import Edge
from .engine import (BAD, TOKEN, WHITE, EditError, _base, _deep, _flags, _holder, _key, _refs, _split, _value, around, as_note, bring_order, clean_text, contents, copy_pages, crossed, dot, drawn, drop_clipped, drop_notes, drop_private_data,
                     drop_shadow_beyond, drop_widgets, dump, erase, fields_on, forget_fields, forget_pages, forms, free_path, is_value, layers_on, mark_layers, merge_notes, number_notes, numbered, opened, origins, own_resources, page_lines,
                     lend, plain, render, restore_layers, said_in, seen_box, settle, stand, stream, tell_apart, to_picture, upright, wipe, write)

A4 = (595.28, 841.89)
UNSEEN = 1e-6  # a character showing less than this much of its shape is cut off and invisible


# ---------- Organizing pages ----------
def reorder(data, order, files=False):
    """Keep only the pages listed in order, in that order. Deletion and duplication are done with this too. Removing pages also drops the document's attached files.
    With files, attachments are kept."""
    if not order:
        raise EditError("문서에는 한 페이지 이상 있어야 합니다. 모든 페이지를 삭제할 수는 없습니다.")
    with opened(data) as d:
        cat, gone = d.pdf_catalog(), [d.page_xref(i) for i in sorted(set(range(len(d))) - set(order))]
        keep = {k: d.xref_get_key(cat, k) for k in ("AcroForm", "Outlines", *(("Names/EmbeddedFiles", "AF") if files or not gone else ()))}
        number_notes(d, dict.fromkeys(order))
        links = []
        for n in set(order):
            page = d.page_xref(n)
            settle(d, page)
            for x in fields_on(d, page) if keep["AcroForm"][0] != "null" else ():  # a field that does not record which page it is on is detached by select from the parent level that holds its value
                d.xref_set_key(x, "P", f"{page} 0 R")
            links += [x for x in map(int, re.findall(r"(\d+) 0 R", _value(d, page, "Annots"))) if _key(d, x, "Subtype")[1] == "/Link"]
        _spell_goals(d, [*links, *d.get_outline_xrefs()])
        d.xref_set_key(cat, "Outlines", "null")  # bookmarks are handled by _trim_marks. When select removes a page at an upper level, it throws away the lower-level bookmarks too
        d.select(list(dict.fromkeys(order)))
        for k, (kind, v) in keep.items():  # put back the lists that select threw away. Fields of removed pages are erased by forget_pages
            if kind != "null":
                d.xref_set_key(cat, k, v)
        _trim_marks(d, gone)
        forget_pages(d, gone)
        if gone:
            own_resources(d)
        first = {}
        for i, n in enumerate(order):
            if first.setdefault(n, i) != i:
                _twin(d, first[n], i)
        if len(first) < len(order):
            _near_links(d, order, {d.page_xref(first[n]): [i for i, k in enumerate(order) if k == n] for n in first if order.count(n) > 1})
        return dump(d)


def _goal(o):
    """(dictionary, key, value) where the destination of link or bookmark o is written. Those going to another file or a web address have no value."""
    m = fitz.mupdf
    v, act = m.pdf_dict_gets(o, "Dest"), m.pdf_dict_gets(o, "A")
    if not m.pdf_is_null(v):
        return o, "Dest", v
    return act, "D", m.pdf_dict_gets(act if m.pdf_to_name(m.pdf_dict_gets(act, "S")) == "GoTo" else m.PdfObj(), "D")


def _spell_goals(d, xs):
    """Rewrite link and bookmark destinations given by name or order so they point to pages directly. select throws away the name list in the catalog and even
    deletes links that go to names from it."""
    m = fitz.mupdf
    pdf, at = m.pdf_document_from_fz_document(d), m.pdf_dict_gets
    olds, names = at(m.pdf_load_object(pdf, d.pdf_catalog()), "Dests"), m.pdf_load_name_tree(pdf, m.pdf_new_name("Dests"))
    for x in xs:
        o, k, v = _goal(m.pdf_load_object(pdf, x))
        named = m.pdf_is_name(v) or m.pdf_is_string(v)
        if named:
            s = m.pdf_to_name(v) if m.pdf_is_name(v) else m.pdf_to_text_string(v)
            v = next((g for a in (olds, names) for g in [at(a, s)] if not m.pdf_is_null(g)), v)
            v = at(v, "D") if m.pdf_is_dict(v) else v
        page = m.pdf_array_get(v, 0)
        if not m.pdf_is_array(v) or not named and not m.pdf_is_int(page):
            continue
        v = _deep(v)
        if m.pdf_is_int(page) and 0 <= m.pdf_to_int(page) < len(d):
            m.pdf_array_put(v, 0, m.pdf_new_indirect(pdf, d.page_xref(m.pdf_to_int(page)), 0))
        m.pdf_dict_puts(o, k, v)


def _trim_marks(d, gone):
    """Remove bookmarks to removed pages (gone). If bookmarks remain at a lower level, keep the title and erase only the destination."""
    m, seen = fitz.mupdf, set()
    pdf, at, put = m.pdf_document_from_fz_document(d), m.pdf_dict_gets, m.pdf_dict_puts

    def trim(up):
        """Tidy the levels below up and return the number of bookmarks visible when up is expanded."""
        kept, shown, x = [], 0, at(up, "First")
        while m.pdf_is_dict(x) and m.pdf_to_num(x) not in seen:
            seen.add(m.pdf_to_num(x))
            below, after = trim(x), at(x, "Next")
            m.pdf_dict_dels(x, "SE")  # points to the document structure that holds text of the removed pages
            dead = m.pdf_to_num(m.pdf_array_get(_goal(x)[2], 0)) in gone
            for k in ("Dest", "A") if dead else ():
                m.pdf_dict_dels(x, k)
            if below or not dead:
                kept.append(x)
                shown += 1 + (below if m.pdf_to_int(at(x, "Count")) > 0 else 0)
            x = after
        for a, b in zip([None, *kept], [*kept, None]):
            for o, k, v in ((a, "Next", b), (b, "Prev", a)):
                if o is not None:
                    put(o, k, v) if v is not None else m.pdf_dict_dels(o, k)
        if kept:
            put(up, "First", kept[0])
            put(up, "Last", kept[-1])
            put(up, "Count", m.pdf_new_int(-shown if m.pdf_to_int(at(up, "Count")) < 0 else shown))
        else:
            for k in ("First", "Last", "Count"):
                m.pdf_dict_dels(up, k)
        return shown
    marks = at(m.pdf_load_object(pdf, d.pdf_catalog()), "Outlines")
    if gone and m.pdf_is_dict(marks) and not trim(marks):
        d.xref_set_key(d.pdf_catalog(), "Outlines", "null")


def _near_links(d, order, spots):
    """Connect links to pages inserted several times to copies of the same set. A link on the second copy of page 1 goes to the second copy of page 2, and if there
    is no second, to the nearest. spots is {number of the originally inserted page: positions where that page was placed, in order}."""
    for i in range(len(d)):
        nth = order[:i].count(order[i])
        for x in map(int, re.findall(r"(\d+) 0 R", _value(d, d.page_xref(i), "Annots"))):
            for k in ("Dest", "A") if _key(d, x, "Subtype")[1] == "/Link" else ():
                v = _value(d, x, k)
                m = re.match(r"\[\s*(\d+) 0 R" if k == "Dest" else r"<<(?:(?!/D\b|<<).)*/D\s*\[\s*(\d+) 0 R", v, re.S)
                if m and int(m[1]) in spots:
                    js = spots[int(m[1])]
                    j = js[nth] if nth < len(js) else min(js, key=lambda j: abs(j - i))
                    if d.page_xref(j) != int(m[1]):  # some documents share an action with other links, so write it anew on this link
                        d.xref_set_key(x, k, f"{v[:m.start(1)]}{d.page_xref(j)} 0 R{v[m.end():]}")


def _twin(d, n, at):
    """Insert a copy of page n at position at. Using the same page object twice would change both when one is edited, so annotations and fields are made separately
    too."""
    notes = _value(d, d.page_xref(n), "Annots")
    d.fullcopy_page(n, at if at < len(d) else -1)
    page, kin, ups = d.page_xref(at), {}, {}
    new = {int(x): d.get_new_xref() for x in re.findall(r"(\d+) 0 R", notes)}

    def enrol(y):
        """Add fields to the form list and number them so names do not collide."""
        a, s = _base(d, y, "Parent") if _key(d, y, "Parent")[0] == "xref" else _base(d, d.pdf_catalog(), "AcroForm")
        k = s + ("Kids" if _key(d, y, "Parent")[0] == "xref" else "Fields")
        if (a, k) not in kin:
            old = re.findall(r"\d+ 0 R", _value(d, a, k))
            kin[a, k] = old, {_key(d, int(o.split()[0]), "T")[1] for o in old}
        refs, names = kin[a, k]
        kind, name = _key(d, y, "T")
        if kind == "string":  # with the same name, a value written in one also appears in the other
            m = next(i for i in range(2, len(names) + 3) if f"{name} {i}" not in names)
            names.add(f"{name} {m}")
            d.xref_set_key(y, "T", fitz.get_pdf_str(f"{name} {m}"))
        refs.append(f"{y} 0 R")
    for x, y in new.items():
        d.update_object(y, d.xref_object(x, compressed=True, ascii=True))
        d.xref_set_key(y, "P", f"{page} 0 R")
    for y in new.values():
        for k in ("Popup", "Parent", "IRT"):  # connect note popups and replies between the copies
            v = _key(d, y, k)[1].split()[0]
            if v.isdigit() and int(v) in new:
                d.xref_set_key(y, k, f"{new[int(v)]} 0 R")
        if _key(d, y, "Subtype")[1] == "/Widget":  # a field must also be added to the form list for its value to stay
            kind, v = _key(d, y, "Parent")
            up = int(v.split()[0]) if kind == "xref" else 0
            if up and _key(d, y, "T")[0] != "string":  # if the name and value are written at a parent level, as with radio buttons, make a separate one of that too
                if up not in ups:
                    ups[up] = q = d.get_new_xref()
                    d.update_object(q, d.xref_object(up, compressed=True, ascii=True))
                    kin[q, "Kids"] = [], set()
                    enrol(q)
                d.xref_set_key(y, "Parent", f"{ups[up]} 0 R")
            enrol(y)
    for (a, k), (refs, _) in kin.items():
        d.xref_set_key(a, k, "[" + " ".join(refs) + "]")
    if new:
        d.xref_set_key(page, "Annots", "[" + " ".join(f"{y} 0 R" for y in new.values()) + "]")


def rotate(data, pages, deg):
    with opened(data) as d:
        for i in pages:
            d[i].set_rotation((d[i].rotation + deg) % 360)
        return dump(d)


def halve(data, pages, down=False, back=False):
    """Split pages that hold two pages on one sheet, like an open book, in half. With down, split top and bottom; with back, the right (bottom) comes first. (new
    contents, {old page: first split page})
    Each split page keeps only the content of its visible half."""
    from .engine import crop
    ps = set(pages)
    with opened(data) as d:
        sizes, order = [(p.rect.width, p.rect.height) for p in d], [i for i in range(len(d)) for _ in range(2 if i in ps else 1)]
    boxes, where = {}, {}
    for at, i in enumerate(order):
        w, h = sizes[i]
        if i in where and i in ps or i not in where:
            second = i in where
            where.setdefault(i, at)
            if i in ps:
                late = second != back
                boxes[at] = (0, h / 2 * late, w, h / 2 * (1 + late)) if down else (w / 2 * late, 0, w / 2 * (1 + late), h)
    with opened(data) as d:
        names = {w.field_name for p in d for w in p.widgets() or []}
    out = crop(reorder(data, order, True), boxes)
    with opened(out) as d:
        _aim_halves(d, [(d.page_xref(where[i]), d.page_xref(where[i] + 1)) for i in sorted(ps)])
        ws = [(w.xref, w.field_name or "") for p in d for w in p.widgets() or []]
        now, back_ = {n for _, n in ws}, {}
        for x, n in ws:  # name numbered while duplicating the page. If the field on the other side was cut off, restore the original name
            m = re.fullmatch(r"(.+) \d+", n)
            if m and n not in names and m[1] in names and m[1] not in now and _key(d, x, "Parent")[0] == "null":  # grouped ones, like radio buttons, lose their grouping if renamed
                back_[x] = n, m[1]
                now.add(m[1])
        if back_:
            rename_fields(d, back_)
        return dump(d), where


def _aim_halves(d, pairs):
    """Redirect links and bookmarks to a page split in half to the side holding the intended position. pairs is [(first half page, second half page)]."""
    m = fitz.mupdf
    pdf, kin = m.pdf_document_from_fz_document(d), {x: pair for pair in pairs for x in pair}
    boxes = {x: [float(v) for v in re.findall(r"-?[\d.]+", _value(d, x, "MediaBox"))] for x in kin}
    links = [x for i in range(len(d)) for x in map(int, re.findall(r"(\d+) 0 R", _value(d, d.page_xref(i), "Annots"))) if _key(d, x, "Subtype")[1] == "/Link"]
    for x in {*links, *d.get_outline_xrefs()}:
        o, k, v = _goal(m.pdf_load_object(pdf, x))
        page = m.pdf_to_num(m.pdf_array_get(v, 0)) if m.pdf_is_array(v) else 0
        got = lambda i: m.pdf_to_real(m.pdf_array_get(v, i)) if m.pdf_is_number(m.pdf_array_get(v, i)) else None
        how = m.pdf_to_name(m.pdf_array_get(v, 1)) if page in kin else ""
        if how == "FitR" and None not in map(got, (2, 3, 4, 5)):
            at = (got(2) + got(4)) / 2, (got(3) + got(5)) / 2
        else:
            at = {"XYZ": (got(2), got(3)), "FitH": (None, got(2)), "FitBH": (None, got(2)), "FitV": (got(2), None), "FitBV": (got(2), None)}.get(how, (None, None))
        if at == (None, None):
            continue
        far = lambda q: sum(max(boxes[q][i] - at[i], at[i] - boxes[q][i + 2], 0) for i in (0, 1) if at[i] is not None)
        to = min(kin[page], key=far)
        if to != page and far(to) < far(page):
            v = _deep(v)
            m.pdf_array_put(v, 0, m.pdf_new_indirect(pdf, to, 0))
            m.pdf_dict_puts(o, k, v)


def margins(data, pages, pad=8):
    """Empty margins (left, top, right, bottom) across the pages. The narrowest is chosen so no page's content is cut, leaving pad. None if all pages are blank."""
    import numpy as np
    out = None
    with opened(data) as d:
        for n in pages:
            p = d[n]
            z = min(1.5, 1600 / max(p.rect.width, p.rect.height))
            pm = p.get_pixmap(matrix=fitz.Matrix(z, z), colorspace=fitz.csGRAY, alpha=False)
            a = np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.stride)[:, :pm.width].astype("int16")
            edge = np.concatenate((a[0], a[-1], a[:, 0], a[:, -1]))
            on = abs(a - int(np.bincount(edge).argmax())) > 12  # the most frequent color at the edges is taken as the background
            ys, xs = np.flatnonzero(on.any(1)), np.flatnonzero(on.any(0))
            if len(ys):
                m = xs[0] / z, ys[0] / z, p.rect.width - (xs[-1] + 1) / z, p.rect.height - (ys[-1] + 1) / z
                out = m if out is None else tuple(map(min, out, m))
    return out and tuple(max(0.0, v - pad) for v in out)


def replace(data, other, pages, take):
    """Replace the pages in pages with the take pages of another document other. If the counts match, replace one by one in order; otherwise insert them all at the
    first page's position. (new contents, {old page: new page})
    Only pages are replaced, so the attached files of the original document are kept."""
    if not take:
        raise EditError("가져올 페이지가 없습니다.")
    part, each = reorder(other, take), len(pages) == len(take)
    with opened(data) as d, opened(part) as o:
        n, new = len(d), range(len(d), len(d) + len(take))
        rest = [i for i in range(n) if i not in pages]
        for i in pages if each else ():
            drop_widgets(d[i], lambda w: True)
        _bring(d, o, files=False)
        if each:
            _overwrite(d, dict(zip(new, pages)))
            forget_fields(d)
        out = dump(d)
    if each:
        return reorder(out, list(range(n)), True), {i: i for i in rest}
    order = rest[:min(pages)] + list(new) + rest[min(pages):]
    return reorder(out, order, True), {i: k for k, i in enumerate(order) if i < n}


def _overwrite(d, spots):
    """Copy the content of another page onto a page. The page object stays the same, so links and bookmarks to it are not broken. spots is {page with the content:
    page to copy onto}."""
    to = {d.page_xref(k): d.page_xref(i) for k, i in spots.items()}
    for k, i in spots.items():
        y, x = d.page_xref(k), d.page_xref(i)
        up, paper = _key(d, x, "Parent")[1], "[%g %g %g %g]" % tuple(d[k].mediabox)
        d.update_object(x, d.xref_object(y, compressed=True, ascii=True))
        d.xref_set_key(x, "Parent", up)
        for key, v in (("MediaBox", paper), ("CropBox", paper), ("Rotate", "0"), ("Resources", "<<>>")):  # if not written, the value of the page tree node is inherited
            if _key(d, x, key)[0] == "null":
                d.xref_set_key(x, key, v)
        d.xref_set_key(y, "Annots", "null")
    for x in to.values():  # connect links between the new pages to the moved pages too
        for a in map(int, re.findall(r"(\d+) 0 R", _value(d, x, "Annots"))):
            d.xref_set_key(a, "P", f"{x} 0 R")
            for k in ("Dest", "A") if _key(d, a, "Subtype")[1] == "/Link" else ():
                v = _value(d, a, k)
                aim = re.sub(r"(?<!\d)(\d+)(?= 0 R)", lambda m: str(to.get(int(m[1]), m[1])), v)
                if aim != v:
                    d.xref_set_key(a, k, aim)


def insert(data, other, at):
    with opened(data) as d, opened(other) as o:
        _bring(d, o, at)
        return dump(d)


def _bring(d, o, at=-1, files=True):
    """Insert pages from another document. Layers turned off in that document stay off. With files, the files attached to the document are moved too."""
    layers, at = mark_layers(o), len(d) if at < 0 else min(at, len(d))
    number_notes(o)
    copy_pages(d, o, start_at=at, links=False)
    _bring_links(d, o, {at + i: i for i in range(len(o))})
    if files:
        _bring_files(d, o)
    if layers:
        restore_layers(d)


def _files(doc):
    """Files attached to the document. {xref of the file specification: name}, all found even if the list is split into several levels."""
    a, s = _base(doc, doc.pdf_catalog(), "Names")
    todo, seen, out = [_base(doc, a, s + "EmbeddedFiles")], set(), {}
    while todo:
        x, s = todo.pop(0)
        for y in numbered(doc, x, s + "Names")[0]:
            name = next((v for k in ("UF", "F") for kind, v in [_key(doc, y, k)] if kind == "string" and v), "")
            try:
                name = name.encode("latin-1").decode("utf-8")  # Korean name written in UTF-8 without a marker
            except UnicodeError:
                pass
            if name:
                out[y] = name
        for y in map(int, re.findall(r"(\d+) 0 R", _value(doc, x, s + "Kids"))):
            if y not in seen:
                seen.add(y)
                todo.append((y, ""))
    return out


def _file_name(d, x, s=""):
    """Name written in the file specification. Also reads Korean names written in UTF-8 or CP949 without a marker. Empty string if none."""
    k, name = next(((k, v) for k in ("UF", "F") for kind, v in [_key(d, x, s + k)] if kind == "string" and v.strip()), ("", ""))
    raw = re.search(rf"/{k}<(?!FEFF|FFFE)([0-9A-F]+)>", d.xref_object(x, compressed=True, ascii=True)) if name else None
    try:
        b = bytes.fromhex(raw[1]) if raw else name.encode("latin-1")
        try:
            return b.decode("utf-8-sig")
        except UnicodeError:
            return b.decode("cp949") if re.search(rb"[\x81-\xfe][\xa1-\xfe]", b) else name
    except UnicodeError:  # the engine read the name correctly
        return name


def _enclosed(d):
    """Where the file specifications attached to the document and pages are. If one has no name, give it the name written in the attachment list."""
    a, s = _base(d, d.pdf_catalog(), "Names")
    todo, out = [_base(d, a, s + "EmbeddedFiles")], []
    for x, s in todo:  # find all even if the list is split into several levels
        names = _value(d, x, s + "Names")[1:]
        for v in _split(names):
            names = names.replace(v, "\n", 1)
        for y, name in zip(numbered(d, x, s + "Names")[0], names.split("\n")):
            name = re.search(r"(<[0-9A-F]+>|\((\\.|[^\\()])+\))\s*$", name)
            if name and not _file_name(d, y):
                d.xref_set_key(y, "UF", name[1])
            out.append((y, ""))
        todo += [(y, "") for y in map(int, re.findall(r"(\d+) 0 R", _value(d, x, s + "Kids"))) if (y, "") not in todo]
    for x in [d.pdf_catalog()] + [d.page_xref(n) for n in range(len(d))]:  # some, like electronic tax invoices, record them separately in AF
        out += [(y, "") for y in numbered(d, x, "AF")[0]]
    number_notes(d)
    return out + [_base(d, x, "FS") for p in d for x, kind, _ in p.annot_xrefs() if kind == fitz.PDF_ANNOT_FILE_ATTACHMENT]


def _attached(d):
    """Attached files [(name, objects holding the content)]. A file listed both in the attachment list and in AF is counted once."""
    return list(dict.fromkeys((_file_name(d, x, s) or "이름 없는 파일", tuple(dict.fromkeys(map(int, re.findall(r"(\d+) 0 R", _value(d, x, s + "EF")))))) for x, s in _enclosed(d)))


def attached(data):
    """Files attached to the document and pages [(name, hash of content)]. Same name but different content means a different file."""
    with opened(data) as d:
        return [(name, hashlib.sha256(b"".join(stream(d, x) for x in at)).hexdigest()) for name, at in _attached(d)]


def drop_files(data):
    """Remove all files attached to the document and pages."""
    with opened(data) as d:
        _drop_files(d)
        return dump(d)


def _drop_files(d):
    files, cat = _enclosed(d), d.pdf_catalog()
    for p in d:
        drop_notes(p, lambda a: a.type[0] == fitz.PDF_ANNOT_FILE_ATTACHMENT)
    for x, s in files:
        if not s:  # make sure no content remains even if it is referenced elsewhere
            d.update_object(x, "<<>>")
    a, s = _base(d, cat, "Names")
    for x, k in [(a, s + "EmbeddedFiles"), (cat, "Collection"), (cat, "AF"), *((d.page_xref(n), "AF") for n in range(len(d)))]:
        if _key(d, x, k)[0] != "null":
            d.xref_set_key(x, k, "null")


def _bring_files(d, o):
    """Move the files attached to a document. On name collisions, add a number and keep both. Entries without content are skipped."""
    have = {*_files(d).values(), *d.embfile_names()}
    for x, name in _files(o).items():
        at = next((int(v.split()[0]) for k in ("EF/F", "EF/UF") for kind, v in [_key(o, x, k)] if kind == "xref"), 0)
        if not at or not o.xref_is_stream(at):
            continue
        show, n, file = name, 2, Path(name)
        while show in have:
            show, n = f"{file.stem} ({n}){file.suffix}", n + 1
        have.add(show)
        d.embfile_add(show, o.xref_stream(at), filename=show, ufilename=show, desc=_key(o, x, "Desc")[1] if _key(o, x, "Desc")[0] == "string" else "")


def _aim(o, x, to):
    """Where link or bookmark x goes, written to match the moved document. to maps the original page's xref to the new page's xref. Empty string if there is nowhere
    to go."""
    kind, v = _key(o, x, "Dest")
    if kind == "null":
        a, s = _base(o, x, "A")
        if _key(o, a, s + "S")[1] != "/GoTo":  # ones going to a web address or another file are moved as is
            v = _value(o, x, "A")
            for _ in range(4):
                v = re.sub(r"(\d+) 0 R", lambda m: o.xref_object(int(m[1]), compressed=True, ascii=True), v)
            return f"/A{v}" if v and " 0 R" not in v else ""
        kind, v = _key(o, a, s + "D")
    if kind == "xref":
        v = o.xref_object(int(v.split()[0]), compressed=True)
    m = re.match(r"\[\s*(\d+)( 0 R)?(.*)\]$", v, re.S)
    if m:
        page, how = int(m[1]) if m[2] else o.page_xref(int(m[1])) if int(m[1]) < len(o) else 0, m[3]
    else:  # position given by name
        g = o.resolve_names().get(v.strip("()") if kind == "xref" else v.removeprefix("/")) or {}
        page = o.page_xref(g["page"]) if g.get("page", -1) >= 0 else 0
        spot = (*g.get("to", (0, 0)), g.get("zoom", 0))
        how = g.get("dest") or ("/XYZ %g %g %g" % spot if any(spot) else "/XYZ null null null")  # the engine returns 0 for unspecified values
    new = to(page)
    return f"/Dest[{new} 0 R{how}]" if new else ""


def _bring_links(d, o, spots):
    """Recreate the links of moved pages. The engine moves only links to pages moved together, and even then only approximates the position. spots is {new page
    number: original page number}."""
    land = {}
    for i, n in spots.items():
        land.setdefault(o.page_xref(n), []).append(i)
    for i, n in spots.items():
        bring_order(d, i, o, n)
        new = []
        for x, kind, _ in o[n].annot_xrefs():
            aim = _aim(o, x, lambda page: min(((abs(j - i), d.page_xref(j)) for j in land.get(page, ())), default=(0, 0))[1]) if x and kind == fitz.PDF_ANNOT_LINK else ""
            if aim:
                new.append(d.get_new_xref())
                look = "".join(f"/{k} {_value(o, x, k)}" for k in ("Rect", "QuadPoints", "Border", "BS", "C", "H", "F") if _value(o, x, k))
                d.update_object(new[-1], f"<</Type/Annot/Subtype/Link{look}{aim}>>")
        if new:
            d.xref_set_key(d.page_xref(i), "Annots", f"[{_value(d, d.page_xref(i), 'Annots')[1:-1]} {' '.join(f'{y} 0 R' for y in new)}]")


def cover(data, other, picture=False):
    """Insert a cover before the first page. An image is centered on paper the same size as the first page."""
    with opened(data) as d, opened(other) as o:
        if picture:
            r = d[0].rect
            for i in range(len(o)):  # a TIFF can hold several pages
                page = d.new_page(i, width=r.width, height=r.height)
                page.show_pdf_page(page.rect, o, i)
        else:
            _bring(d, o, 0)
        return dump(d)


def merge(parts, marks=None):
    """Merge in order. Bookmarks in the files are kept, and with marks, a bookmark with that name is made for each file and they are placed under it."""
    toc, aims = [], []
    with fitz.open() as out:
        for k, p in enumerate(parts):
            with opened(p) as d:
                n = len(out)
                _bring(out, d)
                if marks:
                    toc.append([1, marks[k], n + 1])
                    aims.append("")
                new = {d.page_xref(i): out.page_xref(n + i) for i in range(len(d))}
                for lv, t, pg, v in d.get_toc(simple=False):
                    toc.append([lv + bool(marks), t, max(1, pg) + n, {**{q: v[q] for q in ("color", "bold", "italic") if q in v}, "kind": fitz.LINK_NONE}])
                    aims.append(_aim(d, v["xref"], new.get))
        if toc:
            out.set_toc(toc)
            for x, aim in zip(out.get_outline_xrefs(), aims):  # bookmarks written by the engine lose web addresses and zoom, so put in what was originally written
                if aim:
                    out.xref_set_key(x, *(("Dest", aim[5:]) if aim.startswith("/Dest") else ("A", aim[2:])))
        return dump(out)


def rename_fields(d, new):
    """Rename existing form fields. new is {field xref: (current name, new name)}, and a number is added if the name already exists."""
    names = [w.field_name or "" for p in d for w in p.widgets() or []]
    for old, _ in new.values():  # two fields may swap names, so remove the old names first
        names.remove(old)
    for x, (old, label) in new.items():
        head, n, k = old[:old.rfind(".") + 1], label, 2
        while n in names or head + n in names:
            n, k = f"{label} {k}", k + 1
        names.append(head + n)
        _rename_field(d, x, n, label)


def _change_fields(d, named, gone, filled):
    """Among existing form fields, rename those in named and delete those in gone. filled is fields whose values were put into the page content, so delete only the
    fields covering those values."""
    if not named and not gone and not filled:
        return
    box = fitz.PDF_WIDGET_TYPE_CHECKBOX
    kinds = fitz.PDF_WIDGET_TYPE_TEXT, fitz.PDF_WIDGET_TYPE_COMBOBOX, box  # digital signatures and radio buttons are not touched
    full = lambda w: bool(w.field_value) and not (w.field_type == box and w.field_value == "Off")
    all_ = {p.number: [(fitz.Rect(w.rect), w.xref, w.field_name or "", w.field_label or w.field_name, full(w), w.field_type, bool(w.fill_color)) for w in p.widgets() or []] for p in d}

    def at(b):
        """Fields at the position of input field b."""
        r = fitz.Rect(b.rect)
        return max((f for f in all_[b.page] if f[5] in kinds and abs(f[0] & r) > abs(r) * .3), key=lambda f: abs(f[0] & r), default=None)
    cut = {f[1]: f[4] for b in gone if (f := at(b))}
    cut |= {f[1]: False for b in filled if (f := at(b)) and (f[4] or f[6])}  # A background color or an old value covers the newly filled value
    new = {f[1]: (f[2], b.label) for b in named if (f := at(b)) and f[3] != b.label and f[1] not in cut}
    rename_fields(d, new)
    _keep_look(d, {x for x, keep in cut.items() if keep})
    for n in {b.page for b in [*gone, *filled]}:
        drop_widgets(d[n], lambda w: w.xref in cut)
    if new or cut:
        forget_fields(d)


def _fresh_looks(d):
    """In a document that leaves field appearances for the viewer to redraw, drop the old appearances stored in the file. When flattening, the engine uses what the file
stores, not what is shown on screen."""
    a, s = _base(d, d.pdf_catalog(), "AcroForm")
    if _key(d, a, s + "NeedAppearances")[1] == "true":
        for x in (x for n in range(len(d)) for x in fields_on(d, d.page_xref(n))):
            if _key(d, _holder(d, x, "FT"), "FT")[1] != "/Sig":
                d.xref_set_key(x, "AP", "null")


def _keep_look(d, xs):
    """Put the fields and annotations xs to be deleted into the page content exactly as they looked. Text that overflowed a narrow field and was not visible is not
included."""
    if not xs:
        return
    with opened(d.tobytes()) as o:  # Make a copy that keeps only the appearance of these and overlay it
        listed = lambda n: [int(x) for x in re.findall(r"(\d+) 0 R", _value(o, o.page_xref(n), "Annots"))]
        ps = [n for n in range(len(o)) if not xs.isdisjoint(listed(n))]
        number_notes(o, ps)
        _fresh_looks(o)
        for page in (o[n] for n in ps):
            for a in page.annots(types=[fitz.PDF_ANNOT_STAMP]):  # The engine shrinks the rectangle when drawing a stamp without an appearance
                if _key(o, a.xref, "AP")[0] == "null":
                    o.xref_set_key(a.xref, "Rect", "[%g %g %g %g]" % tuple(seen_box(a) * ~page.transformation_matrix))
        page = a = None  # An already loaded page keeps using the old annotation list even after the list is changed
        for n in range(len(o)):
            mine = [x for x in listed(n) if x in xs and not (_key(o, _holder(o, x, "FT"), "FT")[1] == "/Sig" and _key(o, x, "AP")[0] == "null")]  # For a signature field with no appearance set, the viewer draws a notice text
            mine.sort(key=lambda x: _key(o, x, "Subtype")[1] == "/Widget")  # Fields are drawn above annotations
            o.xref_set_key(o.page_xref(n), "Annots", "[" + " ".join(f"{x} 0 R" for x in mine) + "]")
        for n in ps:
            o.xref_set_key(o.page_xref(n), "Contents", "null")
            o.xref_set_key(o.page_xref(n), "Resources", "<<>>")  # Left as is, the page's images and fonts would be included a second time
        o.bake(annots=True, widgets=True)
        for n in (n for n in ps if o[n].get_contents()):  # If there is nothing to draw, there is nothing to insert
            drop_clipped(o[n])
            page = d[n]
            upright(page)
            page.show_pdf_page(page.rect, o, n)


def _rename_field(d, x, name, label):
    """Rename a field only. Its value and appearance stay as they are. If one field appears in several places, split off just x into a new field."""
    d.xref_set_key(x, "TU", fitz.get_pdf_str(label))
    if _key(d, x, "T")[0] != "string" and _key(d, x, "Parent")[0] == "xref":  # The name and value are stored on the parent level
        up = int(_key(d, x, "Parent")[1].split()[0])
        kids = re.findall(r"\d+ 0 R", _value(d, up, "Kids"))
        if len(kids) < 2:
            x = up
        else:
            for k in set(d.xref_get_keys(up)) - {"T", "Kids", "Parent"}:
                if _key(d, x, k)[0] == "null":
                    kind, v = _key(d, up, k)
                    d.xref_set_key(x, k, fitz.get_pdf_str(v) if kind == "string" else v)
            d.xref_set_key(up, "Kids", "[" + " ".join(r for r in kids if r != f"{x} 0 R") + "]")
            kind, v = _key(d, up, "Parent")
            d.xref_set_key(x, "Parent", v if kind == "xref" else "null")
            a, s = (int(v.split()[0]), "Kids") if kind == "xref" else _base(d, d.pdf_catalog(), "AcroForm")
            s = s if kind == "xref" else s + "Fields"
            d.xref_set_key(a, s, "[" + " ".join([*re.findall(r"\d+ 0 R", _value(d, a, s)), f"{x} 0 R"]) + "]")
    d.xref_set_key(x, "T", fitz.get_pdf_str(name))
    d.xref_set_key(x, "TU", fitz.get_pdf_str(label))


def choices(d, w):
    """The options listed in a choice field. For a field that appears in several places they are stored on the parent level. Empty text if not a choice field or they
cannot be carried over as is."""
    v = _value(d, _holder(d, w.xref, "Opt"), "Opt") if w.field_type == fitz.PDF_WIDGET_TYPE_COMBOBOX else ""
    return v if v.startswith("[") and not re.search(r"\d+ \d+ R\b", v) else ""


def add_fields(data, bl, named=(), gone=(), filled=(), added=(), like=()):
    """For each blank, add a form field that can be filled in with other PDF programs too. An existing field is renamed if it is in named and deleted if it is in gone.
filled holds the fields whose values went into the page content.
    added holds those in bl that the user added by hand, so they are created even if they overlap an existing field. like is [(field, (type, choice options as
    written in the PDF, display, character limit))]; a field of the same type as the one at that position is created."""
    with opened(stand(data, {b.page for b in [*bl, *named, *gone, *filled]})) as d:
        _change_fields(d, named, gone, filled)
        names, taken = set(), {}
        for p in d:
            ws = [(w.field_name, w.rect) for w in p.widgets() or []]
            names |= {n for n, _ in ws}
            taken[p.number] = [r for _, r in ws]

        def put(p, r, label, kind, size):
            b_like = next((x for y, x in like if y is b), None)
            r = fitz.Rect(r)
            if b not in added and any(abs(q & r) > abs(r) * .3 for q in taken[p.number]):
                return
            taken[p.number].append(r)
            n, k = label, 2
            while n in names:
                n, k = f"{label} {k}", k + 1
            names.add(n)
            w = fitz.Widget()
            w.field_name, w.field_label, w.rect = n, label, r
            if kind == "check":
                w.field_type, w.field_value = fitz.PDF_WIDGET_TYPE_CHECKBOX, False
            elif b_like and (b_like[0] == fitz.PDF_WIDGET_TYPE_TEXT or b_like[1]):
                w.field_type, w.field_flags, w.text_maxlen = b_like[0], (b_like[2] or 0) & ~fitz.PDF_FIELD_IS_READ_ONLY, b_like[3] or 0  # A cleared field must be fillable again
                w.choice_values = [" "] if b_like[1] else None  # The original list is copied over as is after the field is created
                w.text_font, w.text_fontsize = "Helv", size
            else:
                w.field_type, w.text_font, w.text_fontsize = fitz.PDF_WIDGET_TYPE_TEXT, "Helv", size
                if r.height > 45:
                    w.field_flags |= fitz.PDF_TX_FIELD_IS_MULTILINE
            x = p.add_widget(w).xref
            if b_like and b_like[1] and kind != "check":
                d.xref_set_key(x, "Opt", b_like[1])
        for b in bl:
            p = d[b.page]
            upright(p)
            size = min(12, max(7, b.size or (b.rect[3] - b.rect[1]) * .6))
            if b.parts:
                for q, n in zip(b.parts, ("년", "월", "일")):
                    if q[2] - q[0] > 3:
                        put(p, q[:4], f"{b.label} {n}", "text", size)
            else:
                put(p, b.rect, b.label, b.kind, size)
        return dump(d)


def blank_pages(data, step=lambda i, n: None):
    """Numbers of the pages that are certainly blank. Also finds scanned blank sheets. A page with a note, field or link is not blank."""
    from .blankpages import find
    return [n for n, (sure, _) in find(data, step).items() if sure]


def chapters(data):
    """Pages where top-level bookmarks start. {page: title}"""
    with opened(data) as d:
        return {p - 1: t.strip() for lv, t, p in reversed(d.get_toc()) if lv == 1 and 1 <= p <= len(d)}


@dataclass
class Leaf:
    """One page handled by split and merge."""
    src: int  # Index of the source file. -1 for a blank page
    page: int = 0
    turn: int = 0
    first: bool = False  # A new file starts here
    most: int = 0  # When split by file size, the maximum size (bytes) of the file containing this page
    size: tuple = (595.28, 841.89)


def _filled(page):
    """Values entered in the fields of a page."""
    return sorted(str(w.field_value or "") for w in page.widgets() or [])


def assemble(sources, leaves, marks=None):
    """Collect the chosen pages in order. sources is a list of PDF contents, marks the bookmark names to add for each file."""
    if not leaves:
        raise EditError("저장할 페이지가 없습니다.")
    used = {x.src for x in leaves}
    if len(used) == 1 and -1 not in used:
        out = reorder(sources[leaves[0].src], [x.page for x in leaves])  # With a single file, fields and bookmarks stay as they are
    else:
        at, order, was = {}, [], []
        with fitz.open() as o:  # Move each file's pages in one go, then fix the order. Moving them in several batches breaks fields that span several pages
            for s in sorted(used - {-1}):
                ps = sorted({x.page for x in leaves if x.src == s})
                with opened(sources[s]) as whole, opened(reorder(sources[s], ps)) as d:  # Unused pages must be removed first so their content does not come along
                    at |= {(s, p): (len(o) + i, _filled(whole[p])) for i, p in enumerate(ps)}
                    _bring(o, d)
            for x in leaves:
                if x.src < 0:
                    o.new_page(width=x.size[0], height=x.size[1])
                n, full = at[x.src, x.page] if x.src >= 0 else (len(o) - 1, [])
                order.append(n)
                was.append(full)
            out = reorder(o.tobytes(), order)
        with opened(out) as o:
            if [_filled(p) for p in o] != was:
                raise EditError("입력란에 있는 내용 중 일부를 새 파일에 넣지 못해 작업을 중단했습니다. 원본 파일은 변경되지 않았습니다.")
            if marks:
                o.set_toc([[1, marks[x.src], i + 1] for i, x in enumerate(leaves) if x.src >= 0 and (not i or leaves[i - 1].src != x.src)])
                out = dump(o)
    if any(x.turn % 360 for x in leaves):
        with opened(out) as d:
            for p, x in zip(d, leaves):
                p.set_rotation((p.rotation + x.turn) % 360)
            out = dump(d)
    return out


def split_by_size(sources, leaves, limit, step=lambda i, n: None, build=assemble):
    """Break the pages so that no file exceeds limit bytes, and return the list of pages where a new file starts. A page larger than limit becomes a file of its own."""
    from .sizesplit import split
    return [a for a, *_ in split(sources, leaves, limit, build, step)]


def export_images(data, folder, stem, kind="jpg", dpi=150, pages=None, gray=False, step=lambda i, n: None):
    """Save pages as images. kind is jpg, png, bmp or tif. A tif holds all pages in one file."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    with opened(data) as d:
        ps = list(range(len(d))) if pages is None else pages

        def shot(k):
            step(k, len(ps))
            pm = d[ps[k]].get_pixmap(dpi=dpi, colorspace=fitz.csGRAY if gray else fitz.csRGB, alpha=False)
            return Image.frombytes("L" if gray else "RGB", (pm.width, pm.height), pm.samples)
        if kind == "tif":
            return [write(free_path(folder / f"{stem}.tif"), lambda f: shot(0).save(
                f, "TIFF", compression="tiff_lzw", dpi=(dpi, dpi), save_all=True, append_images=(shot(k) for k in range(1, len(ps)))))]
        for k, p in enumerate(ps):
            b = io.BytesIO()
            shot(k).save(b, {"jpg": "JPEG"}.get(kind, kind), dpi=(dpi, dpi), **({"quality": 92} if kind == "jpg" else {}))
            _write_image(out, folder / (f"{stem}_{p + 1:0{max(2, len(str(len(d))))}d}.{kind}"), b.getvalue(), len(ps))
    return out


def _write_image(out, path, b, n):
    """Save one of n images and add its path to out. If saving stops partway, also report how many were saved."""
    try:
        out.append(write(free_path(path), b))
    except EditError as e:
        raise EditError(f"{e}" + (f"\n\n이미지 {n}개 중 {len(out)}개는 이미 저장되었습니다." if out else "")) from e


def _image(d, x, mask):
    """One image in the document as (content, extension). Transparent areas and CMYK colors are preserved by converting to PNG."""
    raw = d.extract_image(x)
    b, ext = raw["image"], raw["ext"]
    if mask or ext not in ("jpeg", "jpg", "png") or raw.get("colorspace") == 4:
        pm = fitz.Pixmap(d, x)
        if pm.n - pm.alpha not in (1, 3) or pm.colorspace is None:
            pm = fitz.Pixmap(fitz.csRGB, pm)
        if mask:
            m = fitz.Pixmap(d, mask)
            if (m.width, m.height) != (pm.width, pm.height):  # In a compressed PDF, the image holding the transparency may differ in size
                m = fitz.Pixmap(m, pm.width, pm.height, None)
            pm = fitz.Pixmap(fitz.Pixmap(pm, 0) if pm.alpha else pm, m)
        b, ext = pm.tobytes("png"), "png"
    return b, "jpg" if ext == "jpeg" else ext


def find_images(data, step=lambda i, n: None):
    """Images contained in the document. [(page, content, extension, width, height)] Very small ones like icons and exact duplicates are left out."""
    seen, out = set(), []
    with opened(data) as d:
        for n, p in enumerate(d):
            step(n, len(d))
            for im in p.get_images(full=True):
                x, mask, w, h = im[:4]
                if x in seen or min(w, h) < 24 or _key(d, x, "ImageMask")[1] == "true":
                    continue
                seen.add(x)
                try:
                    b, ext = _image(d, x, mask)
                except (*BAD, KeyError):
                    continue
                same = hashlib.sha256(b).digest()
                if same not in seen:
                    seen.add(same)
                    out.append((n, b, ext, w, h))
    return out


def image_at(data, n, x, y):
    """The image visible at that position (content, extension). None if there is none."""
    with opened(data) as d:
        p = d[n]
        masks = {im[0]: im[1] for im in p.get_images(full=True)}
        for im in reversed(p.get_image_info(xrefs=True)):
            r = fitz.Rect(im["bbox"]) * p.rotation_matrix
            if (x, y) not in r or min(r.width, r.height) < 6:
                continue
            try:
                if im["xref"]:
                    return _image(d, im["xref"], masks.get(im["xref"], 0))
            except (*BAD, KeyError):
                pass
            k = min(4, max(1, im["width"] / max(1, r.width)))
            return p.get_pixmap(matrix=fitz.Matrix(k, k), clip=r, alpha=False).tobytes("png"), "png"
    return None


def extract_images(data, folder, stem, pages=None, step=lambda i, n: None):
    """Extract the images in the document at their original size. Very small images like icons are skipped, and identical images are extracted only once."""
    folder, seen, out = Path(folder), set(), []
    with opened(data) as d:
        ps = range(len(d)) if pages is None else pages
        for k, n in enumerate(ps):
            step(k, len(ps))
            for im in d[n].get_images(full=True):
                x, mask, w, h = im[:4]
                if x in seen or min(w, h) < 40 or _key(d, x, "ImageMask")[1] == "true":
                    continue
                seen.add(x)
                try:
                    b, ext = _image(d, x, mask)
                except (*BAD, KeyError):
                    continue
                same = hashlib.sha256(b).digest()
                if same in seen:
                    continue
                seen.add(same)
                folder.mkdir(parents=True, exist_ok=True)
                out.append(write(free_path(folder / f"{stem}{tr('_이미지')}{len(out) + 1:02d}.{ext}"), b))
    return out


def ranges(text, n):
    """Turn text like "1-3, 5" into [[0,1,2],[4]]."""
    out = []
    for part in re.split(r"[,\s]+", text.strip()):
        m = re.fullmatch(r"(\d+)(?:[-~](\d+))?", part)
        if not m:
            raise EditError("페이지 번호를 입력하세요. (예: 1-3, 5)")
        a, b = int(m[1]), int(m[2] or m[1])
        if a > b:
            raise EditError(f"페이지 범위는 {b}-{a}처럼 작은 번호부터 입력하세요.")
        if not 1 <= a <= b <= n:
            raise EditError(f"1~{n} 사이의 페이지 번호를 입력하세요.")
        out.append(list(range(a - 1, b)))
    return out


def page_span(ps, most=4):
    """Turn page numbers into a short text. The reverse of ranges. Only consecutive numbers are grouped as 1-3, and if there are many gaps only the first four parts are
written."""
    out = []
    for p in ps:
        if out and p == out[-1][1] + 1:
            out[-1][1] = p
        else:
            out.append([p, p])
    s = [str(a) if a == b else f"{a}-{b}" for a, b in out]
    return ", ".join(s[:most]) + "…" * (len(s) > most)


# ---------- Print layout ----------
def _hidden_layers(d):
    """xrefs of hidden layers and of layer groups (OCMD) made up only of hidden layers."""
    every = layers_on(d)
    off = {x for x, on in every.items() if not on}
    for x in range(1, d.xref_length()) if off else ():
        if _key(d, x, "Type")[1] == "/OCMD" and _key(d, x, "VE")[0] == "null" and _key(d, x, "P")[1] in ("null", "/AnyOn"):  # Other methods are drawn differently by each program, so leave them alone
            of = _key(d, x, "OCGs")[1]
            of = {int(n) for t in (of, _value(d, x, "OCGs")) for n in re.findall(r"(\d+) 0 R", t)} & set(every)
            if of and of <= off:
                off = off | {x}
    return off


def _drop_hidden_notes(d):
    """Erase notes and fields on hidden layers. bake ignores layers and draws everything in."""
    off = _hidden_layers(d)
    if not off:
        return
    hid = lambda x: _key(d, x, "OC")[0] == "xref" and int(_key(d, x, "OC")[1].split()[0]) in off
    for p in d:
        drop_widgets(p, lambda w: hid(w.xref))
        drop_notes(p, lambda a: hid(a.xref))
    forget_fields(d)


def bake_for_print(d):
    """Bake notes and fields into the page content. Those set to show on screen but not print are left out."""
    _drop_hidden_notes(d)
    for x in {x for p in d for x, *_ in p.annot_xrefs() if x}:
        d.xref_set_key(x, "F", "4" if _flags(d, x) & 6 == 4 else "2")  # 4 is print, 2 is hidden
    _fresh_looks(d)
    d.bake()


def _flat(data):
    """A copy with notes and fields baked into the page content. Without this they would be missing from multiple-pages-per-sheet printing."""
    with opened(data) as d:
        bake_for_print(d)
        data = d.tobytes()
    d = opened(stand(data))
    d.layers = mark_layers(d)
    for p in d:
        upright(p)
    return d


def nup(data, per, border=False):
    """Several pages per sheet. 2, 4, 6, 8, 9 or 16 pages."""
    grid = {2: (2, 1), 4: (2, 2), 6: (3, 2), 8: (4, 2), 9: (3, 3), 16: (4, 4)}[per]
    with _flat(data) as s, fitz.open() as out:
        tall = s[0].rect.height >= s[0].rect.width
        if (per in (2, 6, 8)) == tall:
            W, H = A4[1], A4[0]
        else:
            W, H = A4
        c, r = grid if W > H or per in (4, 9, 16) else grid[::-1]
        m, g = 18, 8
        cw, ch = (W - 2 * m - (c - 1) * g) / c, (H - 2 * m - (r - 1) * g) / r
        for i in range(len(s)):
            if i % per == 0:
                pg = out.new_page(width=W, height=H)
            x, y = m + (i % per % c) * (cw + g), m + (i % per // c) * (ch + g)
            box = fitz.Rect(x, y, x + cw, y + ch)
            pg.show_pdf_page(box, s, i)
            if border:
                pg.draw_rect(box, color=(.7, .7, .7), width=.5)
        if s.layers:
            restore_layers(out)
        return dump(out)


def booklet(data):
    """The page order that makes an A5 booklet when printed double-sided on A4 (flip on short edge) and folded in half."""
    with _flat(data) as s, fitz.open() as out:
        n = (len(s) + 3) // 4 * 4
        lo, hi = 0, n - 1
        while lo < hi:
            for pair in ((hi, lo), (lo + 1, hi - 1)):
                pg = out.new_page(width=A4[1], height=A4[0])
                for k, i in enumerate(pair):
                    if i < len(s):
                        pg.show_pdf_page(fitz.Rect(A4[1] / 2 * k, 0, A4[1] / 2 * (k + 1), A4[0]) + (8, 8, -8, -8), s, i)
            lo, hi = lo + 2, hi - 2
        if s.layers:
            restore_layers(out)
        return dump(out)


# ---------- Export ----------
def _image_sizes(doc):
    """{image number: largest (width, height) at which it is used (inches)}"""
    out = {}
    for p in doc:
        try:
            found = p.get_image_info(xrefs=True)
        except BAD:  # Pages with a broken image are not downscaled
            continue
        for im in found:
            if im["xref"]:
                a, b, c, e = im["transform"][:4]
                w, h = out.get(im["xref"], (0, 0))
                out[im["xref"]] = max(w, math.hypot(a, b) / 72), max(h, math.hypot(c, e) / 72)
    return out


def _shrink_images(doc, sizes, dpi, quality, seen):
    """Downscale the photos in the document to dpi. The engine's rewrite_images is not used because the program crashes on some PDFs made with Hangul."""
    for x, (wide, tall) in sizes.items():
        def key(k):
            return _key(doc, x, k)
        old = len(doc.xref_stream_raw(x) or b"")
        if old < 4096 or key("ImageMask")[1] == "true" or key("BitsPerComponent")[1] == "1" or key("Mask")[0] == "array":
            continue
        mask = int(key("SMask")[1].split()[0]) if key("SMask")[0] == "xref" else 0
        if mask and _key(doc, mask, "Matte")[0] != "null":
            continue
        try:
            if x in seen:  # Reuse the image already downscaled in an earlier step
                im = seen[x]
            else:
                pm = fitz.Pixmap(doc, x)
                if pm.alpha:
                    pm = fitz.Pixmap(pm, 0)
                if pm.colorspace is None or pm.colorspace.name not in ("DeviceGray", "DeviceRGB"):  # Values written with a color profile, Lab or a spot color are converted to the visible color
                    pm = fitz.Pixmap(fitz.csRGB, pm)
                im = Image.frombytes("L" if pm.n == 1 else "RGB", (pm.width, pm.height), pm.samples)
        except BAD:
            continue
        k = max(wide * dpi / im.width, tall * dpi / im.height)  # An image stretched in one direction is matched to the side that needs the higher density
        if k * 1.15 < 1:
            im = im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.LANCZOS, reducing_gap=2)
        seen[x] = im
        b = io.BytesIO()
        im.save(b, "JPEG", quality=quality, optimize=True)
        if b.tell() >= old * .95:
            continue
        doc.update_stream(x, b.getvalue(), new=True, compress=False)
        for k, v in (("Filter", "/DCTDecode"), ("DecodeParms", "null"), ("Decode", "null"), ("BitsPerComponent", "8"), ("Width", str(im.width)),
                     ("Height", str(im.height)), ("ColorSpace", "/DeviceGray" if im.mode == "L" else "/DeviceRGB")):
            doc.xref_set_key(x, k, v)


def compress(data, target=None, step=lambda i, n: None):
    """The best quality that comes to target bytes or less. Without target, quality is lowered the least. (content, whether the target was met)"""
    levels = [(200, 82), (150, 72), (120, 60), (96, 48), (72, 35)]
    best = data
    with opened(data) as d:
        d.scrub(attached_files=False, clean_pages=False, embedded_files=False, hidden_text=False, javascript=False,
                metadata=False, redactions=False, remove_links=False, reset_fields=False, reset_responses=False,
                thumbnails=True, xml_metadata=False)
        tell_apart(d)
        try:
            plain = d.tobytes(garbage=4, deflate=True, use_objstms=1)
        except BAD:
            plain = d.tobytes(garbage=1, deflate=True, use_objstms=1)
    best = min(best, plain, key=len)
    data = plain  # Duplicates were already cleaned up here, so save lightly below
    if target and len(best) <= target:
        return best, True
    with opened(data) as d:
        sizes, seen = _image_sizes(d), {}
    a3 = 297 / 25.4
    small = {x: (w * k, h * k) for x, (w, h) in sizes.items() for k in [a3 / max(a3, min(w, h))]}
    todo = [(sizes, *v) for v in (levels if target else levels[:1])]
    if target and small != sizes:  # If lowering dpi alone cannot meet the target for a large-paper document, shrink it to as much as would be used when placed on A3
        todo += [(small, *v) for v in levels[1:]]
    for i, (at, dpi, q) in enumerate(todo):
        step(i, len(todo))
        if i == len(levels):
            seen = {}  # Images shrunk too small earlier are downscaled again from the original size
        with opened(data) as d:
            _shrink_images(d, at, dpi, q, seen)
            out = d.tobytes(garbage=1, deflate=True, use_objstms=1)
        best = min(best, out, key=len)
        if target and len(best) <= target:
            return best, True
    return best, not target


def _unseen(page):
    """Whether there is text that is not drawn on screen. Searchable text laid over a scan counts too."""
    return any(s["type"] == 3 and any(chr(c[0]).strip() for c in s["chars"]) for s in page.get_texttrace())


def hidden_info(data):
    """What hidden information there is and how much. {name: count}"""
    with opened(data) as d:
        own_resources(d)  # In a document where all pages share one image list, avoid reading the whole list for every page
        meta = [k for k in ("title", "author", "subject", "keywords", "creator", "producer") if (d.metadata or {}).get(k)]
        notes = sum(a.type[0] != fitz.PDF_ANNOT_FILE_ATTACHMENT for p in d for a in p.annots() or [])
        hidden = sum(not on for on in layers_on(d).values())
        return {"문서 속성": len(meta), "주석": notes, "첨부 파일": len(_attached(d)), "숨겨진 레이어": hidden, "사진 촬영 정보": len(_photo_notes(d)), "보이지 않는 텍스트": sum(map(_unseen, d)),
                "숨겨진 입력란": sum(_veiled_field(w) for p in d for w in p.widgets() or []), "PC 파일 링크": sum(n for _, n in _file_links(d).values()),
                "잘린 영역의 내용": sum(any(_outside(p, _uncrop(p)[0], cut)) for p in d for cut in [_cropped(p)] if cut or _spills(p))}


def _veiled(d, x):
    """Whether an annotation or field is set not to show on screen. Those shown only when printing count too."""
    return bool(_flags(d, x) & 34)  # 2 is hidden, 32 is hidden on screen only


def _veiled_field(w):
    """Whether it is a field that is not visible on screen but holds a value or default value."""
    return _veiled(w.parent.parent, w.xref) and (str(w.field_value or "") not in ("", "Off") or has_default(w))


def has_default(w):
    """Whether it is a text field with a stored value that appears on reset."""
    d = w.parent.parent
    return w.field_type in (fitz.PDF_WIDGET_TYPE_TEXT, fitz.PDF_WIDGET_TYPE_COMBOBOX, fitz.PDF_WIDGET_TYPE_LISTBOX) and any(_key(d, _holder(d, w.xref, k), k)[1].strip() not in ("null", "", "[]") for k in ("DV", "RV"))


def _bare_jpeg(b):
    """A JPEG with only records such as shooting location, device and author removed. Color and quality are unchanged."""
    if b[:2] != b"\xff\xd8":
        return b
    out, at = [b[:2]], 2
    while at + 4 <= len(b) and b[at] == 0xFF and b[at + 1] not in (0xDA, 0xFF):
        n = 2 + int.from_bytes(b[at + 2:at + 4], "big")
        if b[at + 1] not in (0xE1, 0xED, 0xFE):  # Exif and XMP, photo description, comment
            out.append(b[at:at + n])
        at += n
    return b"".join(out) + b[at:]


def _photo(d, x, kinds=("/DCTDecode",)):
    """Content of the JPG file in image x. For a photo compressed a second time, only that compression is undone. b"" if not a JPG."""
    how = re.findall(r"/\w+", _value(d, x, "Filter"))
    if not how or how[-1] not in kinds:
        return b""
    raw = d.xref_stream_raw(x) or b""
    if how[1:]:
        was = {k: _key(d, x, k)[1] for k in ("Filter", "DecodeParms")}
        d.xref_set_key(x, "Filter", f"[{''.join(how[:-1])}]")
        d.xref_set_key(x, "DecodeParms", "null")
        try:
            raw = d.xref_stream(x) or b""
        except BAD:
            raw = b""
        for k, v in was.items():
            d.xref_set_key(x, k, v)
    return raw


def _photo_notes(d):
    """Images that still carry shooting information, and their content with it removed. {number: content}"""
    out = {}
    for x in {im[0] for p in d for im in p.get_images(full=True)}:
        raw = _photo(d, x)
        new = _bare_jpeg(raw)
        if len(new) < len(raw):
            out[x] = new
    return out


def _opens_file(s):
    """Whether what is written as <<...>> is an action that opens a file on the PC."""
    if re.search(rb"/S /(Launch|GoToR|GoToE)\b", s):
        return True
    u = re.search(rb"/(?:URI|Base) (?:\((.{,9})|<([0-9A-Fa-f]+)>)", s, re.S)
    u = u and (u[1] or bytes.fromhex(u[2].decode() + "0" * (len(u[2]) % 2)).replace(b"\0", b"").lstrip(b"\xfe\xff"))
    return bool(u and re.match(rb"\s*(file:|[a-z]:[\\/]|\\\\)", u, re.I))


def _file_links(d):
    """Objects holding actions that open a file on the PC. Includes links, bookmarks, buttons and actions run when the document opens. Folder paths may contain the user
name. {number: (content without the actions, number of actions)}"""
    out = {}
    for x in range(1, d.xref_length()):
        try:
            s = d.xref_object(x, compressed=True)
        except BAD:
            continue
        if not re.search(r"/(Launch|GoToR|GoToE|URI)\b", s):
            continue
        done, starts, n = [], [], 0
        for t in TOKEN.findall(s.encode()):
            if t == b"<<":
                starts.append(len(done))
            done.append(t)
            if t == b">>" and starts:  # Look at them one at a time, starting from the innermost group
                k = starts.pop()
                done[k:] = [b" ".join(done[k:])]
                if _opens_file(done[k]):
                    done[k], n = b"null", n + 1
        if n:
            out[x] = b" ".join(done).decode(), n
    return out


def _drop_file_links(d):
    gone = _file_links(d)
    for p in d if gone else ():
        for ln in p.get_links():
            if ln["xref"] in gone and not re.search(r"/A (<<|\d)|/Dest", gone[ln["xref"]][0]):  # Links with no other action
                p.delete_link(ln)
    for x, (s, _) in _file_links(d).items():
        d.update_object(x, s)


def _changed(a, b, pages, step=lambda i, n: None):
    """Pages that look different in the two documents."""
    out = []
    with opened(a) as x, opened(b) as y:
        for n in pages:
            step(len(pages) - 1, len(pages))  # Allow cancelling
            p, q = (d[n].get_pixmap(dpi=100, alpha=False) for d in (x, y))
            if (p.width, p.height) == (q.width, q.height):
                r, g, k = ImageChops.difference(*(Image.frombytes("RGB", (m.width, m.height), m.samples) for m in (p, q))).split()
                if sum(ImageChops.lighter(ImageChops.lighter(r, g), k).histogram()[24:]) < 4:
                    continue
            out.append(n)
    return out


def _unless_changed(data, fn, step=lambda i, n: None):
    """A document with content erased by fn(document, pages to skip). Pages whose appearance changed after erasing are skipped and it is redone. fn returns the pages it
touched."""
    skip = set()
    while True:
        with opened(data) as d:
            did = fn(d, skip)
            if not did:
                return data
            out = d.tobytes()
        bad = _changed(data, out, did, step)
        if not bad:
            return out
        if skip.issuperset(bad):
            return data
        skip.update(bad)


BLEED = 15  # Some documents extend images into the margin to be trimmed off after printing. Overflow within this width (pt) is not treated as cropped content


def _cropped(p):
    """Whether the page has been cropped. A page whose paper was reduced to the visible size while removing rotation still carries the mark."""
    return p.mediabox.width - p.cropbox.width > 1 or p.mediabox.height - p.cropbox.height > 1 or _key(p.parent, p.xref, "YrCrop")[0] != "null"


def _spread(p):
    """The rectangle that contains everything drawn. The top left of the paper is 0."""
    m, c = p.mediabox, p.cropbox
    big = fitz.Rect(0, 0, m.width, m.height)
    most = big + (-20000, -20000, 20000, 20000)
    for kind, r, *_ in p.get_bboxlog():
        r = fitz.Rect(r) + (c.x0 - m.x0, c.y0, c.x0 - m.x0, c.y0)
        if kind != "fill-shade" and r.is_valid:  # Gradients are sometimes written as infinitely wide
            big |= r & most
    return big


def _spills(p):
    """Whether there may be content outside the paper."""
    big, m = _spread(p), p.mediabox
    return min(big.x0, big.y0, m.width - big.x1, m.height - big.y1) < -1


def _uncrop(p):
    """Expand the page to its size before cropping. If there is content outside the paper too, expand that far. (rectangle of the previously visible part, value to
restore)"""
    d, m, c, big = p.parent, p.mediabox, p.cropbox, _spread(p)
    back = {"MediaBox": "[%g %g %g %g]" % tuple(m), "CropBox": "[%g %g %g %g]" % (c.x0, m.y1 - c.y1, c.x1, m.y1 - c.y0), "Rotate": str(p.rotation)}
    for k in ("MediaBox", "CropBox"):
        d.xref_set_key(p.xref, k, "[%g %g %g %g]" % (m.x0 + big.x0, m.y1 - big.y1, m.x0 + big.x1, m.y1 - big.y0))
    d.xref_set_key(p.xref, "Rotate", "0")
    return fitz.Rect(c.x0 - m.x0, c.y0, c.x1 - m.x0, c.y1) + (-big.x0, -big.y0) * 2, back


def _edge(pics):
    """Width left at the boundary when erasing images. Images are drawn with smooth blending between pixels, so erasing the boundary pixels too would change the visible
part."""
    return 1 + 2 * max(map(dot, pics), default=0)


def _outside(p, see, cut=True):
    """What lies outside the visible part: (text rectangles, images that overflow, whether there are shapes, whether there are lines straddling the boundary that cannot
be erased). cut says whether the page was cropped; if not, even decorations straddling the paper edge are not treated as cropped content."""
    words, edge = [], Edge(p, see, UNSEEN)
    for cs in page_lines(p):
        for out, same in groupby((c for c in cs if c["c"].strip()), key=lambda c: edge.lost(c["r"], c["o"])):
            if out:
                words.append(fitz.Rect())
                for c in same:
                    words[-1] |= c["r"]
    big = see + (-BLEED, -BLEED, BLEED, BLEED)
    shapes = [r for r in (fitz.Rect(b) for kind, b, *_ in p.get_bboxlog() if kind.endswith("path")) if r not in big and min(r.width, r.height) > 2]  # Crop marks and table lines are not counted
    across = [r for r in shapes if r.intersects(see)]
    seen = {}

    def beyond(i):
        """Rectangles where image i overflows outside the visible part."""
        far = max(BLEED, _edge([i]) + 1)
        return [q & fitz.Rect(i["bbox"]) for q in around(p.rect, see + (-far, -far, far, far)) if q.intersects(i["bbox"])]

    def full(i, q):
        """Whether image i is drawn in rectangle q. Some images have their own clipping shape and are invisible even outside the paper, so the image itself is checked
too."""
        m = ~fitz.Matrix(i["transform"])
        flat = min(abs(m.a) + abs(m.d), abs(m.b) + abs(m.c)) < 1e-6
        cells = [q] if flat else [q & fitz.Rect(x, y, x + BLEED, y + BLEED) for x in range(int(q.x0), math.ceil(q.x1), BLEED) for y in range(int(q.y0), math.ceil(q.y1), BLEED)]  # A tilted image must be examined in small pieces so the visible part does not get mixed in
        return plain(p, q) != WHITE or i["xref"] and any(drawn(p.parent, i["xref"], c * m, seen, 40, True) for c in cells)
    pics = [i for i in p.get_image_info(xrefs=True) if fitz.Rect(i["bbox"]) not in big and any(full(i, q) for q in beyond(i))]  # Leave it out if the overflowing part has no text or picture
    return words, pics, len(across) < len(shapes), cut and bool(across) and crossed(p, around(p.rect, big))


def jpegs(d, pages):
    """{page: {xref of an image there: file content if JPG or JPEG2000, otherwise None}}. Passed to back_to_jpeg after erasing parts."""
    raws, has = {}, {n: {i[0] for i in d[n].get_images()} for n in pages}
    for x in set().union(*has.values()):
        raws[x] = _photo(d, x, ("/DCTDecode", "/JPXDecode")) or None
    return {n: {x: raws[x] for x in xs} for n, xs in has.items()}


def back_to_jpeg(d, pages, olds, step=lambda i, n: None):
    """Save JPGs that became lossless through partial erasing as JPG again. Left as is, a scanned document would grow several times in size. olds is what jpegs returned
before erasing. Images that were not JPG to begin with are left alone."""
    every, copies, todo, signs = {x: o for has in olds.values() for x, o in has.items()}, origins(d), {}, {}

    def source(x):
        """Content of the JPG that the edited copy x came from. None if it did not come from a JPG, empty if the engine made it anew so it cannot be told."""
        while x not in every and x in copies:
            x = copies[x]
        return every.get(x, b"")
    if not any(every.values()):
        return
    for n in pages:
        for x in {i[0] for i in d[n].get_images()} - set(todo):
            o = source(x) if _value(d, x, "Filter") in ("", "/FlateDecode", "[/FlateDecode]") else None
            if o is not None:  # An unidentified image is found by comparing pixels between the JPGs that were on that page and the copies made from them
                near = olds.get(n, every)
                todo[x] = [(o, None)] if o else [(v, None) for v in near.values() if v] + [(source(y), y) for y in copies if source(y) and source(y) in near.values()]
    for x in sorted(todo, key=lambda x: bool(source(x))):  # Converting a copy to JPG first would change its pixels and make comparison impossible
        step(0, 0)
        _back_to_jpeg(d, x, todo[x], bool(source(x)), signs)


def _pixels(d, o, copy):
    """(width, height, number of colors, pixels) of the JPG file content o. If copy is given, the pixels are those of that copy. None if it cannot be opened or is an
unsupported image."""
    try:
        pm = fitz.Pixmap(o)
    except BAD:
        return None
    raw = (d.xref_stream(copy) if copy else pm.samples) or b""
    return (pm.width, pm.height, pm.n, raw) if pm.n in (1, 3, 4) and not pm.alpha and len(raw) == pm.width * pm.height * pm.n else None


def _kept(new, old):
    """Pixels that are the same as before erasing."""
    import numpy as np
    same = abs(new - old) < 3
    return max(same, abs(255 - new - old) < 3, key=np.count_nonzero) if new.shape[-1] == 4 else same  # Some CMYK JPGs are stored inverted


def _another(new, old):
    """Whether it is a different image that only has the same size. The engine turns erased pixels white, so if any pixel changed to another color it is a different
image."""
    import numpy as np
    return np.count_nonzero(~_kept(new, old) & (new != (0 if new.shape[-1] == 4 else 255))) > 9


def _back_to_jpeg(d, x, olds, sure, signs):
    """Save image x as JPG, matching the quality of the JPG used before erasing. olds is [(JPG file content, xref of the edited copy of it)]; if not sure, find the one
whose pixels match. If none matches, leave it as is.
    signs keeps only about 4,000 sampled pixels of olds. This quickly filters out other images on pages where a photo is split into small pieces."""
    import numpy as np
    raw = d.xref_stream(x) or b""
    if _key(d, x, "BitsPerComponent")[1] != "8" or _key(d, x, "ImageMask")[1] == "true" or "/Indexed" in _value(d, x, "ColorSpace") or len(raw) > 5e8:  # Very large drawings may run out of memory, so leave them as is
        return
    size = [_key(d, x, k)[1] for k in ("Width", "Height")]

    def few(b, w, h, n):
        return np.frombuffer(b, "uint8").reshape(-1, n)[::w * h // 4096 + 1].astype("int16")
    like = []  # Images to compare against. Check those with similar sampled pixels first
    for o, copy in olds:
        at = id(o), copy
        if at not in signs:
            was = _pixels(d, o, copy)
            signs[at] = was and (*was[:3], few(was[3], *was[:3]))
        if signs[at] and [str(v) for v in signs[at][:2]] == size and len(raw) == math.prod(signs[at][:3]):
            mine = few(raw, *signs[at][:3])
            if sure or not _another(mine, signs[at][3]):
                like.append((np.count_nonzero(~_kept(mine, signs[at][3])), len(like), o, copy))
    for *_, o, copy in sorted(like, key=lambda x: x[:2]):
        w, h, n = signs[id(o), copy][:3]
        new, old = (np.frombuffer(b, "uint8").reshape(h, w, n).astype("int16") for b in (raw, _pixels(d, o, copy)[3]))
        if not sure and _another(new, old):
            continue
        same = _kept(new, old)
        im = Image.fromarray((new[..., 0] if n == 1 else 255 - new if n == 4 else new).astype("uint8"), {1: "L", 3: "RGB", 4: "CMYK"}[n])  # CMYK gets inverted when saved
        ys, xs = np.nonzero((~same).any(2))
        near = np.zeros((h // 16 + 1, w // 16 + 1), bool)
        near[ys // 16, xs // 16] = True
        near = same & near.repeat(16, 0)[:h].repeat(16, 1)[:, :w, None]  # Pixels stored in the same block as the erased area
        for how in (_like(o, im), {"quality": 95, "subsampling": 0}):
            out = io.BytesIO()
            im.save(out, "JPEG", **how)
            if np.count_nonzero((abs(np.asarray(Image.open(out)).astype("int16") - np.asarray(im)).reshape(h, w, n) > 24) & near) < max(4, np.count_nonzero(near) // 1000):  # Raise the quality if the part touching the erased area bleeds
                break
        d.update_stream(x, out.getvalue(), compress=False)
        d.xref_set_key(x, "Filter", "/DCTDecode")
        d.xref_set_key(x, "DecodeParms", "null")
        return


def _like(o, im):
    """How to save image im as a JPG with quality and size similar to file content o."""
    if o[:2] == b"\xff\xd8":
        was = Image.open(io.BytesIO(o))
        from PIL import JpegImagePlugin
        return {"qtables": was.quantization, "subsampling": max(0, JpegImagePlugin.get_sampling(was))}
    for q in (90, 82, 75):  # JPEG2000
        out = io.BytesIO()
        im.save(out, "JPEG", quality=q)
        if out.tell() < len(o) * 1.3:
            break
    return {"quality": q}


def _trim(d, skip, step=lambda i, n: None):
    """Erase text, images and shapes hidden by cropping and reduce the paper to the visible size. Lines straddling the boundary cannot be erased, so such pages keep
their paper and remain in hidden_info."""
    done = []
    for p in d:
        cut = _cropped(p)
        if p.number in skip or not cut and not _spills(p):
            continue
        step(p.number, len(d))
        see, back = _uncrop(p)
        words, pics, shapes, across = _outside(p, see, cut)
        if words or pics or shapes:
            half = {w.xref for w in p.widgets() if w.rect.intersects(see) and not _veiled(d, w.xref) and any(r.intersects(w.rect) for r in words)}  # Fields whose value is partly cut off and not visible
            merge_notes(d, [p.number], half)
            p = d[p.number] if half else p
            olds = jpegs(d, [p.number]) if pics else {}
            drop_widgets(p, lambda w: not w.rect.intersects(see))
            drop_shadow_beyond(p, see)
            erase(p, words, images=False, lines=False, notes=False, see=Edge(p, see, UNSEEN))
            gap = _edge(pics)
            wipe(p, around(p.rect, see + (-gap, -gap, gap, gap)), None, bool(pics), True, text=False)
            back_to_jpeg(d, [p.number], olds)
            if not across:
                back["MediaBox"] = back["CropBox"]
                d.xref_set_key(p.xref, "YrCrop", "null")
            done.append(p.number)
        for k, v in back.items():
            d.xref_set_key(p.xref, k, v)
    return done


def _clean_pages(d, skip):
    """Clean up the content and merge several pieces into one."""
    done = []
    for p in d:
        if p.number not in skip:
            settle(d, p.xref)
            lend(d, p.xref)
            with suppress(*BAD):  # Pages the engine cannot clean are left as is
                p.clean_contents()
                done.append(p.number)
    return done


def _drop_layers(d, skip):
    """Erase the content of hidden layers. Layers that are on are left as they are."""
    off, done = _hidden_layers(d), []
    if not off:
        return done
    inside = {p.number: {f[0] for f in [*p.get_xobjects(), *p.get_images(full=True)]} for p in d}
    for x in range(1, d.xref_length()):  # Forms and images that are wholly in a layer
        kind, v = _key(d, x, "OC")
        if kind == "xref" and int(v.split()[0]) in off and _key(d, x, "Subtype")[1] in ("/Form", "/Image"):
            d.update_object(x, "<</Type/XObject/Subtype/Form/BBox[0 0 0 0]>>")
            d.update_stream(x, b"")
            done += [n for n, xs in inside.items() if x in xs]
    keep = {x for n in skip for x in inside[n]}
    for p in d:
        cut = False
        for x in [p.xref, *forms(p)] if p.number not in skip else ():
            a, s = _base(d, x, "Resources")
            b, t = _base(d, a, s + "Properties")
            text = d.xref_object(b, compressed=True) if not t else _key(d, b, t[:-1])[1]
            names = {n.encode() for n, r in re.findall(r"/([^\s/<>\[\]()]+)\s+(\d+) 0 R", text or "") if int(r) in off}
            for c in (contents(p) if x == p.xref else [x]) if names and x not in keep else ():
                raw = stream(d, c)
                new = _cut_layers(raw, names) if raw else raw
                if new != raw:
                    d.update_stream(c, new)
                    cut = True
        if cut:
            done.append(p.number)
            p.clean_contents()  # Remove images and layer names used only by hidden content from the page
    return sorted(set(done))


def _forget_layers(d):
    """Remove from the layer list the hidden layers whose content was all erased. Those still used somewhere are kept, because removing them from the list would make
them visible. True if anything was removed."""
    off = {x for x, on in layers_on(d).items() if not on}
    if not off:
        return False
    text = {x: d.xref_object(x, compressed=True) for x in range(1, d.xref_length())}
    refs = lambda s: {int(n) for n in re.findall(r"(\d+) 0 R", s)}
    cat = d.pdf_catalog()
    kind, props = _key(d, cat, "OCProperties")
    lists, todo = set(), refs(props)
    while todo:  # Objects holding the layer list
        x = todo.pop()
        if x not in lists and x in text and "/Type/OCG" not in text[x]:
            lists.add(x)
            todo |= refs(text[x])
    text[cat] = text[cat].replace(props, "")
    packs = {x for x, t in text.items() if "/Type/OCMD" in t}
    used = set().union(*(refs(t) for x, t in text.items() if x not in lists | packs))
    used = used.union(*(refs(text[x]) for x in packs & used))
    gone = off - used
    cut = lambda t: re.sub(r"\b(%s) 0 R" % "|".join(map(str, gone)), "", t)
    for x in lists if gone else ():
        if cut(text[x]) != text[x]:
            d.update_object(x, cut(text[x]))
    if gone and kind == "dict":
        d.xref_set_key(cat, "OCProperties", cut(props))
    return bool(gone)


_PATH, _PAINT = (b"m", b"l", b"c", b"v", b"y", b"h", b"re"), (b"f", b"F", b"f*", b"S", b"s", b"B", b"B*", b"b", b"b*", b"n")


def _cut_layers(raw, names):
    """Remove the drawing commands from /OC /name BDC to the matching EMC. Commands setting color, font and position are kept because later content uses them too."""
    out, args, at, pos, depth, cut, path, clip = [], [], 0, 0, 0, None, None, False
    while m := TOKEN.search(raw, pos):
        t, pos, new = m[0], m.end(), None
        if is_value(t):
            args.append(m)
            continue
        start = args[0].start() if args else m.start()
        if t == b"BI":  # Image placed directly inside the stream
            end = re.compile(rb"\sEI(?=\s|$)").search(raw, pos)
            if not end:
                return raw
            pos, new = end.end(), None if cut is None else b""
        elif t in (b"BMC", b"BDC"):
            depth += 1
            if cut is not None:
                new = b"/Yr BMC"  # The properties may hold a copy of the text
            elif t == b"BDC" and len(args) >= 2 and args[-2][0] == b"/OC" and args[-1][0][1:] in names:
                cut, new = depth, b""
        elif t == b"EMC":
            if cut == depth:
                cut, new = None, b""
            depth -= 1
        elif cut is None:
            pass
        elif t in _PATH:
            path = start if path is None else path
        elif t in (b"W", b"W*"):
            clip = True
        elif t in _PAINT:
            if clip or path is None:  # Keep shapes used for clipping
                new = b"n"
            else:
                start, new = path, b""
            path, clip = None, False
        elif t in (b"Tj", b"TJ", b"Do", b"sh", b"MP", b"DP"):
            new = b""
        elif t in (b"'", b'"'):
            new = (args[-3][0] + b" Tw " + args[-2][0] + b" Tc T*") if t == b'"' and len(args) > 2 else b"T*"
        if new is not None:
            out += [raw[at:start], b" ", new, b" "]
            at = pos
        args = []
    if cut is not None:  # If the layer closing mark is missing, it is that layer to the end
        out, at = [*out, raw[at:path] if path is not None else raw[at:]], len(raw)
    return b"".join(out) + raw[at:]


def _drop_unseen(raw):
    """Remove only the text written invisibly (3 Tr) in the content stream."""
    out, args, mode, stack, at = [], [], 0, [], 0
    for m in TOKEN.finditer(raw):
        t = m[0]
        if t == b"BI":  # Pictures placed directly inside the stream are not touched
            return None
        if is_value(t):
            args.append(m)
            continue
        if t == b"q":
            stack.append(mode)
        elif t == b"Q" and stack:
            mode = stack.pop()
        elif t == b"Tr" and args:
            mode = int(float(args[-1][0]))
        elif t in (b"Tj", b"TJ", b"'", b'"') and mode == 3 and args:
            out.append(raw[at:args[0].start()])
            at = m.end()
        args = []
    out.append(raw[at:])
    return b"".join(out)


ICONS = (fitz.PDF_ANNOT_TEXT, fitz.PDF_ANNOT_POPUP, fitz.PDF_ANNOT_FILE_ATTACHMENT, fitz.PDF_ANNOT_SOUND, fitz.PDF_ANNOT_MOVIE)
_KEPT = "/Text", "/FileAttachment", "/Sound", "/Movie"  # Annotations that, merged into the page content, leave only an icon and lose their content


def _readable(d, x):
    try:
        d.xref_object(x)
        return True
    except BAD:
        return False


def clean_hidden(data, text=False, step=lambda i, n: None):
    """Erase information not visible on the surface, such as author names, notes, attachments, hidden layers, values of hidden fields, cropped areas and photo shooting
information. Marks such as highlights keep only their look. With text, invisible text is erased too.
    Pages whose appearance would change when removing layers and cropped areas are left as they are, so the caller checks what remains with hidden_info."""
    with opened(data) as d:
        lost = d.xref_length() < 200_000 and not all(_readable(d, x) for x in range(1, d.xref_length()))
        data = d.tobytes(garbage=1) if lost else data  # The engine stops when it meets an object with an empty number
    with opened(data) as d:
        _drop_hidden_notes(d)
        _drop_file_links(d)
        _drop_files(d)
        for p in d:
            drop_widgets(p, _veiled_field)
            drop_notes(p, lambda a: a.type[0] in ICONS or a.irt_xref or _veiled(d, a.xref))
        borrowed = own_resources(d)
        layered = _hidden_layers(d) or borrowed  # In a document missing a layer closing mark, cleaning the content reveals hidden content, and in one whose form resource lists are incomplete, images may disappear, so clean while checking separately
        d.scrub(attached_files=True, clean_pages=False, embedded_files=True, hidden_text=False, javascript=True,
                metadata=True, redactions=False, remove_links=False, reset_fields=False, reset_responses=True,
                thumbnails=True, xml_metadata=True)
        if any(p.first_annot for p in d):  # Draw the remaining annotations into the page content so author and notes do not travel with them
            d.bake(annots=True, widgets=False)
        for x, b in _photo_notes(d).items():
            parms = _value(d, x, "DecodeParms")
            last = re.search(r"<<[^<>]*>>(?=\s*\]?$)", parms)
            d.update_stream(x, b, new=True, compress=False)
            d.xref_set_key(x, "Filter", "/DCTDecode")
            d.xref_set_key(x, "DecodeParms", last[0] if last else "null")
        data = d.tobytes()
    data = _unless_changed(data, _clean_pages, lambda i, n: step(0, n))  # In some documents the engine changes fonts or positions while cleaning content
    if layered:
        data = _unless_changed(data, _drop_layers, step)
    data = _unless_changed(data, lambda d, skip: _trim(d, skip, step), step)
    with opened(data) as d:
        own_resources(d)
        for p in d if text else ():
            for x in contents(p) + forms(p):
                raw = stream(d, x)
                new = _drop_unseen(raw) if raw and b"Tr" in raw else None
                if new is not None and new != raw:
                    d.update_stream(x, new)
        trim(d)
        drop_private_data(d)
        forget_fields(d)
        d.set_metadata({})
        tell_apart(d)
        out = d.tobytes(garbage=4, deflate=True)
    with opened(out) as d:
        if any(p.first_annot for p in d) or text and any(_unseen(p) for p in d):
            raise EditError("페이지에 보이지 않는 정보를 모두 제거하지 못해 작업을 중단했습니다. 문서는 변경되지 않았습니다.")
        return d.tobytes(garbage=4, deflate=True) if _forget_layers(d) else out


def pictures(data, pages, dpi=200, notes=False, skip=None, looks=None, everywhere=True):
    """Turn whole pages into images. Text is laid underneath invisibly so it can be searched and copied. With notes, fields and annotations are kept.
    skip is {page: rectangles} where no text is laid, and looks is {page: JPG} to use instead of the current appearance. Unless everywhere, tags of other pages and
    the copy of form values (XFA) are kept."""
    from .ocr import _write
    jpgs, words = {}, {}
    with opened(stand(data, pages)) as d:
        number_notes(d, set(pages))
        for n in set(pages):
            p = d[n]
            jpgs[n], words[n] = (looks or {}).get(n) or p.get_pixmap(dpi=dpi, alpha=False, annots=not notes).tobytes("jpg", jpg_quality=90), {}
            if not notes:
                drop_widgets(p, lambda w: True)
                drop_notes(p, lambda a: True)
            for *r, s, block, line, _ in p.get_text("words", flags=fitz.TEXTFLAGS_WORDS | fitz.TEXT_CLIP):
                if not any((fitz.Rect(r) + (-.1, 0, .1, 0)).intersects(q) for q in (skip or {}).get(n, ())):  # Widen slightly so characters written with zero width are caught too
                    words[n].setdefault((block, line), []).append((s, *r))
        data = d.tobytes()
    with opened(data) as d:  # Erased fields hold on to the page, so reopen and then change it
        for n, jpg in jpgs.items():
            to_picture(d[n], jpg)
            d.xref_set_key(d.page_xref(n), "YrFlat", "true")
            if words[n]:
                _write(d[n], list(words[n].values()))
        own_resources(d)
        trim(d)
        drop_private_data(d, None if everywhere else set(pages))
        if everywhere or not notes:
            forget_fields(d)
        return dump(d)


def flat(data):
    """A page turned into an image."""
    with opened(data) as d:
        return {n for n in range(len(d)) if d.xref_get_key(d.page_xref(n), "YrFlat")[1] == "true"}


def _written(a):
    """Text a person wrote on annotation a. Programs sometimes write the stamp name on a stamp, so that is excluded."""
    s = said_in(a)
    return "" if a.type[0] == fitz.PDF_ANNOT_STAMP and s == a.info["name"] else s


def marks(data):
    """(number of fields and annotations, how many of each note text, number of attachments). Notes and attachments that flatten keeps are not counted among the
annotations."""
    with opened(data) as d:
        every = [(p.number, a.type[0], a.flags, _written(a)) for p in d for a in p.annots()]
        fields = sum(1 for p in d for _ in p.widgets() or [])
    said = Counter((n, s) for n, kind, f, s in every if s and kind not in (fitz.PDF_ANNOT_FREE_TEXT, fitz.PDF_ANNOT_FILE_ATTACHMENT) and not f & 34)
    files = sum(kind == fitz.PDF_ANNOT_FILE_ATTACHMENT for _, kind, *_ in every)
    return fields + sum(kind not in ICONS or bool(f & 2) for _, kind, f, _ in every), said, files


def flatten(data):
    """Merge entered form values and annotations into the page content so they can no longer be changed as fields. Those shown only when printing would appear on screen
if merged, and notes and attachments would leave only an icon and lose their content, so they stay as annotations.
    A note written on a stamp is left as a note beside it after the stamp is merged into the page content."""
    said = []  # Notes written on stamps
    with opened(data) as d:
        _drop_hidden_notes(d)
        number_notes(d)
        kept = {}
        for p in d:
            xs = [x for x, *_ in p.annot_xrefs() if x]
            notes = {x for x in xs if _key(d, x, "Subtype")[1] in _KEPT and not _flags(d, x) & 2}
            kept[p.xref] = [x for x in xs if _veiled(d, x) and not _flags(d, x) & 2 or x in notes or notes & {*_refs(d, x, "Parent")}]  # Parent is written on the window where the note text appears
            seals = {a.xref: a for a in p.annots([fitz.PDF_ANNOT_STAMP]) if _written(a) and a.xref not in kept[p.xref] and not a.flags & 2}
            for x in notes:
                for y in {*_refs(d, x, "IRT")} & {*seals}:  # Reconnect after turning into notes
                    d.xref_set_key(x, "YrTo", str(len(said) + [*seals].index(y)))
                if not notes & {*_refs(d, x, "IRT")}:  # Marks such as highlights are merged into the page content, so replies on them are kept separately
                    d.xref_set_key(x, "IRT", "null")
            said += [as_note(p, a, said_in(a), (fitz.Rect(a.rect) * p.rotation_matrix).x1) for a in seals.values()]
            if kept[p.xref]:
                d.xref_set_key(p.xref, "Annots", "[" + " ".join(f"{x} 0 R" for x in xs if x not in kept[p.xref]) + "]")
        _fresh_looks(d)
        d.bake(annots=True, widgets=True)
        for page, xs in kept.items():
            for x in xs:
                if _key(d, x, "Subtype")[1] == "/Widget":
                    for k in ("Parent", "FT", "T", "V", "DV", "AA", "A", "MK"):
                        d.xref_set_key(x, k, "null")
                    d.xref_set_key(x, "Subtype", "/Stamp")
            if xs:
                d.xref_set_key(page, "Annots", f"[{_value(d, page, 'Annots')[1:-1]} {' '.join(f'{x} 0 R' for x in xs)}]")
        data = dump(d)
    if not said:
        return data
    with opened(render(data, said)) as d:
        for n in {i.page for i in said}:
            mine, xs = [k for k, i in enumerate(said) if i.page == n], [a.xref for a in d[n].annots()]
            new = dict(zip(mine, xs[-len(mine):]))  # The inserted notes are at the very end, in order
            for x in xs:
                if (to := _key(d, x, "YrTo")[1]).isdigit():
                    d.xref_set_key(x, "IRT", f"{new[int(to)]} 0 R")
                    d.xref_set_key(x, "YrTo", "null")
        return dump(d)


def to_images(data, folder, stem, wide=1600, pages=None):
    """Make an image of each page at a width convenient for sending by messenger. Save as JPG if it is smaller than half the PNG, otherwise as PNG."""
    out = []
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    with opened(data) as d:
        ps = range(len(d)) if pages is None else pages
        for p in (d[n] for n in ps):
            z = wide / p.rect.width
            pm = p.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False)
            b, j = pm.tobytes("png"), pm.tobytes("jpg", jpg_quality=90)
            jpg = len(j) * 2 < len(b)
            _write_image(out, folder / f"{stem}_{p.number + 1:02d}{tr('_발송용')}.{'jpg' if jpg else 'png'}", j if jpg else b, len(ps))
    return out


_LIT = re.compile(rb"q\s+1 j\s+1 J\s+/fitzca3535 gs\s+(?:[-.\d]+ [-.\d]+ m\s+[-.\d]+ [-.\d]+ l\s+)([.\d]+) w\s+[-. \d]+ RG S\s+Q(?=\s|$)")  # How engine._put writes a highlighter line


def without_notes(data):
    """The document without notes and highlights: annotations of those kinds, and highlighter lines this program wrote into the page."""
    from .engine import contents, drop_notes, number_notes, part_contents, stream
    with opened(data) as d:
        ns = [p.number for p in d if any(kind in (fitz.PDF_ANNOT_TEXT, fitz.PDF_ANNOT_HIGHLIGHT) for _, kind, _ in p.annot_xrefs())]
        number_notes(d, ns)
        for n in ns:
            drop_notes(d[n], lambda a: a.type[0] in (fitz.PDF_ANNOT_TEXT, fitz.PDF_ANNOT_HIGHLIGHT))
        for n in range(len(d)):
            for x in contents(d[n]):
                raw = stream(d, x)
                new = _LIT.sub(lambda m: b"" if float(m[1]) >= 4 else m[0], raw) if b"/fitzca3535 gs" in raw else raw
                if new != raw:
                    part_contents(d, d.page_xref(n))
                    y = d.get_new_xref()  # Another page may share the content
                    d.update_object(y, "<<>>")
                    d.update_stream(y, new)
                    kind, v = d.xref_get_key(d.page_xref(n), "Contents")
                    d.xref_set_key(d.page_xref(n), "Contents", re.sub(rf"(?<!\d){x} 0 R", f"{y} 0 R", v))
        return d.tobytes()


TALLEST = 15000  # Height in pixels a long picture may have. Many viewers and messengers shrink or refuse pictures above 16,384


def long_images(data, folder, stem, kind="jpg", wide=1080, pages=None, gray=False, step=lambda i, n: None):
    """Save the pages one below the other as long pictures wide pixels across. Starts a new file between pages when it would get taller than TALLEST; only a page taller
    than that by itself is cut. Only one file's worth of pixels is held at a time. On cancel, what was made is deleted."""
    folder, out, parts, room = Path(folder), [], [], 0
    folder.mkdir(parents=True, exist_ok=True)
    with opened(data) as d:
        ps = [*range(len(d))] if pages is None else pages
        for n in ps:  # Decide first what goes in which file: [[(page, top, height, whether the page ends there)]]
            high, top = max(1, round(d[n].rect.height * wide / d[n].rect.width)), 0
            while top < high:
                if not parts or high - top > room and room < TALLEST or not room:
                    parts, room = [*parts, []], TALLEST
                h = min(room, high - top)
                parts[-1].append((n, top, h, top + h == high))
                top, room = top + h, room - h
        done, mode = 0, "L" if gray else "RGB"
        try:
            for k, part in enumerate(parts):
                sheet, y = Image.new(mode, (wide, sum(h for _, _, h, _ in part)), "white"), 0
                for n, top, h, last in part:
                    step(done, len(ps))
                    page = d[n]
                    z = wide / page.rect.width
                    pm = page.get_pixmap(matrix=fitz.Matrix(z, z), clip=(0, top / z, page.rect.width, (top + h) / z), colorspace=fitz.csGRAY if gray else fitz.csRGB, alpha=False)
                    sheet.paste(Image.frombytes(mode, (pm.width, pm.height), pm.samples), (0, y))
                    y, pm = y + h, None
                    done += last
                b = io.BytesIO()
                sheet.save(b, "PNG") if kind == "png" else sheet.save(b, "JPEG", quality=90)
                sheet = None
                _write_image(out, folder / f"{stem}{tr('_이미지')}{f'_{k + 1:02d}' if len(parts) > 1 else ''}.{kind}", b.getvalue(), len(parts))
        except InterruptedError:
            for x in out:
                Path(x).unlink(missing_ok=True)
            raise
    return out


def save_images(data, path, step=lambda i, n: None):
    """Save the document in the format of path (JPG or PNG). With several pages, one file per page with the page number after the name. Existing files are not
overwritten, except path itself when overwriting was chosen."""
    from .engine import free_path, write
    path_, out = Path(path), []
    with opened(data) as d:
        n = len(d)
        for p in d:
            z = min(200 / 72, 12000 / max(p.rect.width, p.rect.height))
            pm = p.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False)
            pm.set_dpi(round(72 * z), round(72 * z))
            b = pm.tobytes("png") if path_.suffix.lower() == ".png" else pm.tobytes("jpg", jpg_quality=92)
            to = path if n == 1 else free_path(path_.with_name(f"{path_.stem}_{p.number + 1:0{max(2, len(str(n)))}d}{path_.suffix}"))
            out.append(write(to, b))
            try:
                step(p.number + 1, n)
            except InterruptedError:  # On cancel, do not leave what was made earlier either
                for x in out:
                    Path(x).unlink(missing_ok=True)
                raise
    return out


AMOUNT = r"(?:\d{1,3}(?:,\d{3})+|[1-9]\d{0,14}|0)(?:\.\d{1,10})?"


def _number(s, loss=False):
    """(value, number format) to put into Excel. (text, None) if it cannot be read as a number. In accounting tables, the white triangle sign and parentheses mean
negative. The black triangle means an increase in some tables, so it stays text.
    Parentheses may also be a number like (1), so read as negative only with a comma or with loss (the same column holds amounts)."""
    m = re.fullmatch(rf"([-\u2212\u25b3]?)\s*({AMOUNT})\s*(%?)", s)
    shut = None if m else re.fullmatch(rf"\(\s*({AMOUNT})\s*(%?)\s*\)", s)
    if shut and not (loss or "," in s):
        shut = None
    if not m and not shut:
        return s, None
    sign, body, unit = m.groups() if m else ("-", *shut.groups())
    if sum(ch.isdigit() for ch in body) > 15:  # Excel is accurate only up to 15 digits
        return s, None
    low = len(body.partition(".")[2])
    v = float(body.replace(",", "")) if low else int(body.replace(",", ""))
    v = -v if sign else v
    form = ("#,##0" if "," in body else "0") + ("." + "0" * low if low else "")
    return (round(v / 100, low + 2), form + "%") if unit else (v, form)


def _cell(v):
    return _number(clean_text(v or "").strip())[0]


def _numbers(rows):
    """Turn table cells into [[(value, number format)]]."""
    rows = [[clean_text(c or "").strip() for c in r] for r in rows]
    money = {k for r in rows for k, s in enumerate(r) if re.search(r"\d[,.]\d", s) and _number(s)[1]}
    return [[_number(s, k in money) for k, s in enumerate(r)] for r in rows]


def tables_to_excel(data, dst):
    from . import tablesx
    return tablesx.tables_to_excel(data, dst)


def plain_text(data):
    with opened(data) as d:
        return ["\n".join("".join(c["c"] for c in cs).rstrip() for cs in page_lines(p)) for p in d]


def to_word(data, dst):
    from docx import Document
    doc = Document()
    for i, t in enumerate(plain_text(data)):
        if i:
            doc.add_page_break()
        for s in t.split("\n"):
            doc.add_paragraph(re.sub(r"[\x00-\x08\x0b-\x1f]", "", s))
    doc.save(dst)


# ---------- Compare ----------
def _words(data):
    out = []
    with opened(data) as d:
        for p in d:
            for cs in page_lines(p):
                k = 0
                while k < len(cs):
                    if cs[k]["c"].isspace():
                        k += 1
                        continue
                    j, r = k, fitz.Rect(cs[k]["r"])
                    while j < len(cs) and not cs[j]["c"].isspace():
                        r |= cs[j]["r"]
                        j += 1
                    out.append(("".join(c["c"] for c in cs[k:j]), p.number, tuple(r)))
                    k = j
    return out


def compare(a, b):
    """Changed places [(old text, new text, old words, new words)]. Differences in spacing and line breaks are ignored."""
    A, B = _words(a), _words(b)
    if not A or not B:
        raise EditError("비교할 텍스트를 찾지 못했습니다. 스캔한 문서라면 텍스트 인식(OCR)을 실행한 뒤 다시 비교하세요.")
    out = []
    import difflib
    for op, i, j, k, l in difflib.SequenceMatcher(None, [w[0] for w in A], [w[0] for w in B], autojunk=False).get_opcodes():
        if op == "equal":
            continue
        x, y = A[i:j], B[k:l]
        if "".join(w[0] for w in x) == "".join(w[0] for w in y):
            continue
        out.append((" ".join(w[0] for w in x), " ".join(w[0] for w in y), x, y))
    return out
