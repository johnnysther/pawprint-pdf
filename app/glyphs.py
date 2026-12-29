"""Erase traces of characters a font no longer uses.

A font embedded in a document holds the shapes, code table and widths of the characters used in the page content. If those of covered characters remain, what was
written can be guessed, so read the content streams, collect the character codes still used by each font and remove the rest. Use inside forms, patterns,
transparency groups, annotations and Type 3 glyphs counts too, not only direct use on pages.
"""
from __future__ import annotations

import io
import re
from contextlib import suppress

from .engine import BAD, TOKEN, _base, _contents, _deep, _holder, _key, _object, _raw, _spelled, fitz, is_value, reach, stream

_SHOWS = b"Tj", b"TJ", b"'", b'"'


def _id(o):
    """Number that identifies an object. If it is written inline in another object and has no number, its address is used."""
    return fitz.mupdf.pdf_to_num(o) or -int(getattr(o.m_internal, "this", o.m_internal) or 0)


class _Font:
    """One font in the document and the text written with it."""

    def __init__(self, doc, o):
        self.doc, self.o, self.said = doc, o, set()
        at = fitz.mupdf.pdf_dict_gets
        self.kind = fitz.mupdf.pdf_to_name(at(o, "Subtype"))
        self.down = fitz.mupdf.pdf_array_get(at(o, "DescendantFonts"), 0) if self.kind == "Type0" else None

    def codes(self):
        """Character codes used. None if how the codes are written cannot be determined."""
        m = fitz.mupdf
        if self.kind != "Type0":
            return {c for s in self.said for c in s}
        way = m.pdf_dict_gets(self.o, "Encoding")
        name = m.pdf_to_name(way)
        if name.startswith("Identity") or "UCS2" in name or "UTF16" in name and not any(0xD8 <= c < 0xE0 for s in self.said for c in s[::2]):  # UTF-16 has characters written in four bytes
            two = lambda c: True
        elif re.search(r"UHC|EUC|GBK|GB-|GBpc|KSC-|KSCms|B5|HKscs|RKSJ", name) and "UTF" not in name:
            two = lambda c: c > 128 and not ("RKSJ" in name and 160 < c < 224)
        elif m.pdf_is_stream(way) and (ranges := self._ranges(way)):
            two = lambda c: any(a <= c <= b for a, b in ranges)
        else:
            return None
        out = set()
        for s in self.said:
            i = 0
            while i < len(s):
                n = 2 if two(s[i]) else 1
                out.add(int.from_bytes(s[i:i + n], "big"))
                i += n
        return out

    def _ranges(self, way):
        """Range of first bytes for two-byte codes in the font's code table. An empty list if codes exceed three bytes or the table builds on another one."""
        raw = stream(self.doc, fitz.mupdf.pdf_to_num(way))
        got = [r for b in re.findall(rb"begincodespacerange(.*?)endcodespacerange", raw, re.S) for r in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", b)]
        if not got or b"usecmap" in raw or not fitz.mupdf.pdf_is_null(fitz.mupdf.pdf_dict_gets(way, "UseCMap")) or any(len(a) not in (2, 4) for a, _ in got):
            return []
        return [(int(a[:2], 16), int(b[:2], 16)) for a, b in got if len(a) == 4] or [(1, 0)]

    def cids(self, codes):
        """Numbers inside the font that the character codes point to. None if unknown."""
        m = fitz.mupdf
        way = m.pdf_dict_gets(self.o, "Encoding")
        if codes is None or m.pdf_to_name(way).startswith("Identity"):
            return codes
        try:
            table = m.pdf_load_embedded_cmap(m.pdf_document_from_fz_document(self.doc), way) if m.pdf_is_stream(way) else m.pdf_load_system_cmap(m.pdf_to_name(way))
            return {c for c in (m.pdf_lookup_cmap(table, k) for k in codes) if c >= 0} | {0}
        except BAD:
            return None


class _Reader:
    """Follow from the pages and collect the text written with each font."""

    def __init__(self, doc):
        m = fitz.mupdf
        self.doc, self.pdf, self.at = doc, m.pdf_document_from_fz_document(doc), m.pdf_dict_gets
        self.fonts, self.loose, self.seen, self.todo, self.inner = {}, set(), set(), [], []  # loose is text whose font is unknown, inner is the content of patterns, transparency groups and Type 3 glyphs [(content, resource list)]
        self.blind = False  # whether some content could not be read to the end
        for n in range(len(doc)):
            x = doc.page_xref(n)
            o, res = m.pdf_load_object(self.pdf, x), self.at(m.pdf_load_object(self.pdf, _holder(doc, x, "Resources")), "Resources")
            self._read(b"\n".join(stream(doc, y) for y in _contents(doc, x)), res)
            self._list(res)
            notes = self.at(o, "Annots")
            for a in (m.pdf_array_get(notes, i) for i in range(m.pdf_array_len(notes))):
                for look in (self.at(self.at(a, "AP"), k) for k in "NRD"):
                    for one in [look] if m.pdf_is_stream(look) else [v for _, v in self._items(look)]:
                        self._add(one, res)
        more = True
        while more:
            while self.todo:
                x, res, deep = self.todo.pop()
                raw = stream(doc, x)
                if deep:
                    self.inner.append((raw, res))
                self._read(raw, res)
                self._list(res, deep)
            for f in [f for f in self.fonts.values() if f.kind == "Type3"]:  # for Type 3 glyph shapes, look only at the ones used
                names = _named(f, {c for s in f.said | self.loose for c in s})
                for name, one in self._items(self.at(f.o, "CharProcs")):
                    if name in names:
                        self._add(one, self.at(f.o, "Resources"), True)
            more = bool(self.todo)
        for f in self.fonts.values():
            f.said |= self.loose

    def _items(self, o):
        m = fitz.mupdf
        return [(m.pdf_to_name(m.pdf_dict_get_key(o, i)), m.pdf_dict_get_val(o, i)) for i in range(m.pdf_dict_len(o))] if m.pdf_is_dict(o) else []

    def _add(self, o, res, deep=False):
        """Queue the content of a form or pattern o for scanning. Without its own resource list, the caller's list res is used. deep tells whether it is inside a
        pattern, transparency group or Type 3 glyph."""
        m = fitz.mupdf
        if not m.pdf_is_stream(o):
            return
        mine = self.at(o, "Resources")
        res = mine if m.pdf_is_dict(mine) else res
        key = m.pdf_to_num(o), 0 if m.pdf_is_dict(mine) else _id(res)
        if key not in self.seen:
            self.seen.add(key)
            self.todo.append((key[0], res, deep))

    def _list(self, res, deep=False):
        """Fonts, forms, patterns and transparency groups in a resource list."""
        m = fitz.mupdf
        for _, v in self._items(self.at(res, "Font")):
            self._font(v)
        for _, v in self._items(self.at(res, "XObject")):
            if m.pdf_to_name(self.at(v, "Subtype")) == "Form":
                self._add(v, res, deep)
        for _, v in self._items(self.at(res, "Pattern")):
            self._add(v, res, True)
        for _, v in self._items(self.at(res, "ExtGState")):
            self._add(self.at(self.at(v, "SMask"), "G"), res, True)

    def _font(self, o):
        return self.fonts.setdefault(_id(o), _Font(self.doc, o)) if fitz.mupdf.pdf_is_dict(o) else None

    def _read(self, raw, res):
        if not any(k in raw for k in _SHOWS):
            return
        font, stack, args, pos = None, [], [], 0
        name = lambda: re.sub(rb"#([0-9A-Fa-f]{2})", lambda m: bytes([int(m[1], 16)]), next((a for a in args if a[:1] == b"/"), b"/")[1:]).decode("utf-8", "surrogateescape")
        while m := TOKEN.search(raw, pos if args else TOKEN.past_lines(raw, pos)):
            t, pos = m[0], m.end()
            if is_value(t):
                args.append(t)
                continue
            if t == b"q":
                stack.append(font)
            elif t == b"Q":
                font = stack.pop() if stack else font
            elif t == b"Tf":
                font = self._font(self.at(self.at(res, "Font"), name()))
            elif t == b"gs":
                pair = self.at(self.at(self.at(res, "ExtGState"), name()), "Font")
                font = self._font(fitz.mupdf.pdf_array_get(pair, 0)) if fitz.mupdf.pdf_is_array(pair) else font
            elif t in _SHOWS:
                (font.said if font else self.loose).update(_raw(a) for a in args if a[:1] in b"(<" and a[:2] != b"<<")
            elif t == b"BI":  # image embedded directly in the stream
                end = re.compile(rb"\sEI(?=\s|$)").search(raw, pos)
                self.blind |= not end
                pos = end.end() if end else len(raw)
            args = []


def _named(f, codes):
    """Glyph names that the codes point to in a simple font."""
    m, out, k = fitz.mupdf, set(), 0
    diff = m.pdf_dict_gets(m.pdf_dict_gets(f.o, "Encoding"), "Differences")
    for v in (m.pdf_array_get(diff, i) for i in range(m.pdf_array_len(diff))):
        if m.pdf_is_name(v):
            out |= {m.pdf_to_name(v)} if k in codes else set()
            k += 1
        else:
            k = m.pdf_to_int(v)
    return out


def _typing(doc):
    """Numbers of the fonts used for characters newly typed into the form."""
    a, s = _base(doc, doc.pdf_catalog(), "AcroForm")
    b, t = _base(doc, a, s + "DR")
    c, u = _base(doc, b, t + "Font")
    table = _object(doc, c) if not u else _key(doc, c, u[:-1])[1]
    return {x for x in map(int, re.findall(r"(\d+) 0 R", table or "")) if "/BaseFont" in _object(doc, x)}


def _samples(doc, read):
    """Make test pages at the end of the document that write all characters used in each font. [(font, page number)]."""
    m, out = fitz.mupdf, []
    pdf = m.pdf_document_from_fz_document(doc)
    for f in read.fonts.values():
        x, codes = m.pdf_to_num(f.o), None if read.blind else f.codes()
        if not x or not codes:
            continue
        name = m.pdf_to_name(m.pdf_dict_gets(f.o, "Encoding"))
        if f.kind != "Type0" or name.startswith("Identity") or "UCS2" in name:
            size, every = (2 if f.kind != "Type0" else 4), sorted(codes)
            lines = ["".join(f"{c:0{size}X}" for c in every[i:i + 60]) for i in range(0, len(every), 60)]
        else:  # for fonts mixing one-byte and two-byte codes, use the text as written in the document
            lines, seen = [], set()
            for s in sorted(f.said, key=lambda s: (-len(s), s)):
                one = _Font(doc, f.o)
                one.said = {s}
                if not (one.codes() or set()) <= seen:
                    seen |= one.codes()
                    lines.append(s.hex())
        page = doc.new_page(width=1400, height=min(14000, 40 + 24 * len(lines)))
        y = doc.get_new_xref()
        doc.update_object(y, "<<>>")
        doc.update_stream(y, "\n".join(f"BT /F 18 Tf 1 0 0 1 20 {page.rect.height - 28 - 24 * i:g} Tm <{s}> Tj ET" for i, s in enumerate(lines)).encode())
        o = m.pdf_load_object(pdf, page.xref)
        m.pdf_dict_puts(o, "Contents", m.pdf_new_indirect(pdf, y, 0))
        doc.xref_set_key(page.xref, "Resources", f"<</Font<</F {x} 0 R>>>>")
        out.append((f, page.number))
    return out


def trim(doc):
    """Remove the shapes, code table and widths of unused characters from fonts. Render the used characters before and after removal, and revert fonts whose
    appearance changed."""
    m, count, read = fitz.mupdf, len(doc), _Reader(doc)
    look = lambda d, n: d[n].get_pixmap(colorspace=fitz.csGRAY, alpha=False)
    try:
        tests = _samples(doc, read)
        before = {n: look(doc, n).samples for _, n in tests}
        raws = {f: {x: (doc.xref_object(x, compressed=True), doc.xref_stream_raw(x) if doc.xref_is_stream(x) else None) for x in reach(doc, [m.pdf_to_num(f.o)])} for f, _ in tests}
    except BAD:
        tests = []
    _trim(doc, read)
    try:
        for last in (False, True) if tests else ():  # first try reverting while keeping the character map as is. The character map may still list the erased characters
            with fitz.open() as d:  # an edited font is read anew only after moving it to another document. Saving the whole document can reach several GB, so move only the test pages
                d.insert_pdf(doc, from_page=count, links=False, annots=False, widgets=False)
                bad = [f for f, n in tests if _other(before[n], look(d, n - count).samples)]
            if not bad:
                break
            for f in bad:
                table = m.pdf_to_num(m.pdf_dict_gets(f.o, "ToUnicode"))
                for x, (text, raw) in raws[f].items():
                    if last or x != table:
                        doc.update_object(x, text)
                        if raw is not None:
                            doc.update_stream(x, raw, compress=False)
                            doc.update_object(x, text)
    finally:
        if len(doc) > count:
            doc.delete_pages(count, len(doc) - 1)


def _other(a, b):
    """Whether the pixels of two renderings differ noticeably."""
    import numpy as np
    if len(a) != len(b):
        return True
    a, b = (np.frombuffer(v, np.uint8).astype(int) for v in (a, b))
    return int((abs(a - b) > 70).sum()) > 5


def _trim(doc, read):
    m, at = fitz.mupdf, fitz.mupdf.pdf_dict_gets
    pdf, typing = m.pdf_document_from_fz_document(doc), _typing(doc)
    keep = {x for x in typing if not re.search(r"/BaseFont/[A-Z]{6}\+", _object(doc, x))}  # trimming a font that holds all characters would make typed characters invisible
    whole = {x: (doc.xref_object(x, compressed=True), doc.xref_stream_raw(x) if doc.xref_is_stream(x) else None) for x in reach(doc, keep)}
    _shapes(doc, read.inner)
    for x, (text, raw) in whole.items():
        if doc.xref_object(x, compressed=True) != text or raw is not None and doc.xref_stream_raw(x) != raw:
            doc.update_object(x, text)
            if raw is not None:
                doc.update_stream(x, raw, compress=False)
                doc.update_object(x, text)
    idle = typing - {m.pdf_to_num(f.o) for f in read.fonts.values() if f.said}
    still = reach(doc, keep | idle)  # do not touch fonts used for typing, or what they share with other fonts
    tables, downs, files, wide = {}, {}, {}, set()  # several fonts may share the same code table, width list or font file. wide is the files of fonts with multibyte codes
    for f in read.fonts.values():
        if m.pdf_to_num(f.o) in still:
            continue
        codes = None if read.blind else f.codes()
        uni = at(f.o, "ToUnicode")
        with suppress(*BAD):  # leave malformed fonts as they are
            if codes is not None and not f.said:  # a font used only by covered text remains in a resource list shared with other pages
                for i in reversed(range(m.pdf_dict_len(f.o))):
                    m.pdf_dict_del(f.o, m.pdf_dict_get_key(f.o, i))
                for k, v in (("Type", "Font"), ("Subtype", "Type1"), ("BaseFont", "Helvetica")):
                    m.pdf_dict_puts(f.o, k, m.pdf_new_name(v))
                continue
            if m.pdf_is_stream(uni):
                tables.setdefault(m.pdf_to_num(uni), []).append(codes)
            if f.kind == "Type0":
                downs.setdefault(_id(f.down), (f.down, []))[1].append(f.cids(codes))
                wide.add(_file(f.down))
            else:
                files.setdefault(_file(f.o), []).append((f, codes))
                if codes is not None:
                    _simple(pdf, f, codes)
    for down, cids in downs.values():
        if m.pdf_is_dict(down) and m.pdf_to_num(down) not in still and None not in cids:
            with suppress(*BAD):
                _cid(doc, pdf, down, set().union(*cids))
    letters = {chr(c[0]) for p in doc for s in p.get_texttrace() for c in s["chars"] if c[0] > 0} if any(None in v for v in tables.values()) else set()
    for x, codes in tables.items():
        if x not in still:
            _table(doc, x, None if None in codes else set().union(*codes), letters)
    for x, users in files.items():
        if x and x not in still | wide and all(codes is not None for _, codes in users):
            _shrink(doc, pdf, x, users)


def by_order(doc):
    """Fix fonts whose character codes are written differently from the order of the glyphs in the font. Documents saved to PDF from Chrome or Windows point to
    characters by order, but the engine looks them up by the numbers written in the font, so it fails to draw them or draws other characters. True if anything was
    fixed.
    All objects are read, so the engine repairs any damage at this point. If skipped, it may repair in the middle of saving and edits can be lost."""
    m, done, files = fitz.mupdf, False, {}
    pdf = m.pdf_document_from_fz_document(doc)
    for x in range(1, doc.xref_length()):
        with suppress(*BAD):  # broken object
            o = m.ll_pdf_load_object(pdf.m_internal, x)  # some documents have hundreds of thousands of objects, so read them the fastest way
            if m.ll_pdf_to_name(m.ll_pdf_dict_gets(o, "Subtype")) != "Type0":
                m.ll_pdf_drop_obj(o)
                continue
            f = _Font(doc, m.PdfObj(o))
            files.setdefault(m.pdf_to_name(m.pdf_dict_gets(f.down, "Subtype")), {}).setdefault(_file(f.down), []).append(f)
    mine = files.pop("CIDFontType2", {})
    for x in mine.keys() - {0}.union(*files.values()):  # changing a file shared with a font that points to glyphs by number would alter that font's characters
        with suppress(Exception):  # leave broken fonts as they are
            head = m.pdf_open_stream_number(pdf, x)  # look at only the first four bytes, so that large fonts are not all decompressed
            if bytes(m.fz_read_byte(head) for _ in range(4)) == b"OTTO" and (raw := _in_order(doc.xref_stream(x), *_told(mine[x]))):
                doc.update_stream(x, raw)
                done = True
    return done


def _told(fonts):
    """{character code: width} and {character code: character} from the PDF's width list and code table. For long runs written as ranges, only the first few
    characters are read."""
    m, out, said = fitz.mupdf, {}, {}
    for f in fonts:
        table, usual = m.pdf_dict_gets(f.o, "ToUnicode"), m.pdf_dict_gets(f.down, "DW")
        for kind, body in re.findall(rb"beginbf(char|range)(.*?)endbf", stream(f.doc, m.pdf_to_num(table)), re.S) if m.pdf_is_stream(table) else ():
            for a, b in re.findall(rb"<([0-9A-Fa-f]{4})>\s*<([0-9A-Fa-f]+)>" + rb"\s*(?:<[^>]*>|\[[^\]]*\])" * (kind == b"range"), body):
                said.update({int(a, 16): int(b, 16)} if kind == b"char" else {})
                out.update(dict.fromkeys(range(int(a, 16), min(int(b, 16), int(a, 16) + 9) + 1 if kind == b"range" else int(a, 16) + 1), 1000 if m.pdf_is_null(usual) else m.pdf_to_real(usual)))
        row, i = m.pdf_dict_gets(f.down, "W"), 0
        while i + 1 < m.pdf_array_len(row):
            a, b = m.pdf_array_get_int(row, i), m.pdf_array_get(row, i + 1)
            if m.pdf_is_array(b):
                out.update({a + k: m.pdf_array_get_real(b, k) for k in range(m.pdf_array_len(b))})
                i += 2
            else:
                out.update(dict.fromkeys(range(a, min(m.pdf_to_int(b), a + 9) + 1), m.pdf_array_get_real(row, i + 2)))
                i += 3
    return out, said


def _in_order(raw, widths=(), said=()):
    """Font file with character codes rewritten to follow glyph order. None if there is nothing to change. widths is {character code: width} from the PDF and said is
    {character code: character}."""
    from fontTools.ttLib import TTFont
    from fontTools.ttLib.sfnt import calcChecksum
    font = TTFont(io.BytesIO(raw), lazy=True)
    top, table = font["CFF "].cff[0], font.reader.tables["CFF "]
    where, count = top.rawDict.get("charset", 0), len(top.charset)
    if not hasattr(top, "ROS") or where < 3 or count < 2 or all(n == f"cid{k:05d}" for k, n in enumerate(top.charset) if k):
        return None
    if widths:  # some documents point to characters by the numbers written in the font. See which reading finds more glyphs that have a shape and matching width
        shapes, scale = top.CharStrings.charStringsIndex, 1000 / font["head"].unitsPerEm
        turn = {int(n[3:]): k for k, n in enumerate(top.charset) if k}
        fits = lambda k, w: 0 if k is None or k >= count else 1 + (abs(font["hmtx"][top.charset[k]][0] * scale - w) < 2) + (len(shapes[k].bytecode) > 5)
        where_is = {u: font.getGlyphID(n) for u, n in (font.getBestCmap() or {}).items()} if "cmap" in font else {}
        same = [(where_is[u] == turn.get(c)) - (where_is[u] == c) for c, u in dict(said).items() if u in where_is]  # compare with the character map written in the font
        if sum(fits(turn.get(c), w) for c, w in widths.items()) + sum(same) > sum(fits(c, w) for c, w in widths.items()):
            return None
    # shortest way to write "in order from 1". It is never longer than the original code table, so it can be written straight over it
    new = b"\0\0\1" if count == 2 else b"\1\0\1" + bytes([count - 2]) if count < 258 else b"\2\0\1" + (count - 2).to_bytes(2, "big")
    out, at = bytearray(raw), table.offset + where
    out[at:at + len(new)] = new
    entry = raw.index(b"CFF ", 12)
    out[entry + 4:entry + 8] = calcChecksum(bytes(out[table.offset:table.offset + table.length])).to_bytes(4, "big")
    return bytes(out)


def _shapes(doc, inner):
    """Remove unused glyph shapes from a font file. The engine counts only characters used in pages and forms, so temporarily turn patterns and transparency groups
    into pages to keep their glyph shapes."""
    m, count = fitz.mupdf, len(doc)
    pdf = m.pdf_document_from_fz_document(doc)
    for raw, res in inner:
        if any(k in raw for k in _SHOWS):
            x, y = doc.new_page().xref, doc.get_new_xref()
            doc.update_object(y, "<<>>")
            doc.update_stream(y, raw)
            o = m.pdf_load_object(pdf, x)
            m.pdf_dict_puts(o, "Contents", m.pdf_new_indirect(pdf, y, 0))
            m.pdf_dict_puts(o, "Resources", res if m.pdf_is_indirect(res) else _deep(res) if m.pdf_is_dict(res) else m.pdf_new_dict(pdf, 1))
    try:
        doc.subset_fonts()
    except BAD:
        pass
    if len(doc) > count:
        doc.delete_pages(count, len(doc) - 1)


def _simple(pdf, f, codes):
    """Width list, glyph names and Type 3 glyph shapes of fonts that write one character in one byte."""
    m, at, o = fitz.mupdf, fitz.mupdf.pdf_dict_gets, f.o
    names, way = _named(f, codes), at(o, "Encoding")
    first, widths = m.pdf_to_int(at(o, "FirstChar")), at(o, "Widths")
    if m.pdf_is_array(widths):
        mine = sorted(c for c in codes if first <= c < first + m.pdf_array_len(widths)) or [first]
        new = m.pdf_new_array(pdf, len(mine))
        for c in range(mine[0], mine[-1] + 1):
            m.pdf_array_push_real(new, m.pdf_to_real(m.pdf_array_get(widths, c - first)) if c in codes else 0)
        m.pdf_dict_puts(o, "Widths", new)
        for k, c in (("FirstChar", mine[0]), ("LastChar", mine[-1])):
            m.pdf_dict_puts(o, k, m.pdf_new_int(c))
    diff = at(way, "Differences")
    if m.pdf_is_array(diff):
        new, k, last = m.pdf_new_array(pdf, 8), 0, -2
        for v in (m.pdf_array_get(diff, i) for i in range(m.pdf_array_len(diff))):
            if not m.pdf_is_name(v):
                k = m.pdf_to_int(v)
                continue
            if k in codes:
                if k != last + 1:
                    m.pdf_array_push_int(new, k)
                m.pdf_array_push(new, v)
                last = k
            k += 1
        way = _deep(way)
        m.pdf_dict_puts(way, "Differences", new)
        m.pdf_dict_puts(o, "Encoding", way)
    if f.kind == "Type3":
        shapes, new = at(o, "CharProcs"), m.pdf_new_dict(pdf, 8)
        for i in range(m.pdf_dict_len(shapes)):
            if m.pdf_to_name(m.pdf_dict_get_key(shapes, i)) in names:
                m.pdf_dict_put(new, m.pdf_dict_get_key(shapes, i), m.pdf_dict_get_val(shapes, i))
        m.pdf_dict_puts(o, "CharProcs", new)
    _forget(o, "CharSet")


def _forget(o, key):
    """List of included characters recorded in the font descriptor."""
    about = fitz.mupdf.pdf_dict_gets(o, "FontDescriptor")
    if fitz.mupdf.pdf_is_dict(about):
        fitz.mupdf.pdf_dict_dels(about, key)


def _cid(doc, pdf, o, cids):
    """Width list of multibyte fonts, and the table mapping character codes to glyph numbers."""
    m, at = fitz.mupdf, fitz.mupdf.pdf_dict_gets
    for key, size in (("W", 1), ("W2", 3)):
        old = at(o, key)
        if not m.pdf_is_array(old):
            continue
        got, i, n = {}, 0, m.pdf_array_len(old)
        real = lambda a, k: m.pdf_to_real(m.pdf_array_get(a, k))
        while i + 1 < n:
            c, more = m.pdf_to_int(m.pdf_array_get(old, i)), m.pdf_array_get(old, i + 1)
            if m.pdf_is_array(more):
                got |= {c + k: [real(more, k * size + j) for j in range(size)] for k in range(m.pdf_array_len(more) // size) if c + k in cids}
                i += 2
            else:
                got |= {k: [real(old, i + 2 + j) for j in range(size)] for k in cids if c <= k <= m.pdf_to_int(more)}
                i += 2 + size
        new, row, last = m.pdf_new_array(pdf, 8), None, -2
        for c in sorted(got):
            if c != last + 1:
                m.pdf_array_push_int(new, c)
                row = m.pdf_new_array(pdf, 4)
                m.pdf_array_push(new, row)
            for v in got[c]:
                m.pdf_array_push_real(row, v)
            last = c
        m.pdf_dict_puts(o, key, new)
    _forget(o, "CIDSet")
    table = m.pdf_to_num(at(o, "CIDToGIDMap")) if m.pdf_is_stream(at(o, "CIDToGIDMap")) else 0
    if table:
        raw = stream(doc, table)
        doc.update_stream(table, b"".join(raw[c * 2:c * 2 + 2] if c in cids else b"\0\0" for c in range(min(len(raw) // 2, max(cids, default=0) + 1))))


def _table(doc, x, codes, letters):
    """Keep only the lines of used codes in the code table x. If the codes are unknown, keep only the lines of characters in letters."""
    raw = re.sub(r"<([0-9A-Fa-f\s]+)>", lambda m: f"<{re.sub(r'\s', '', m[1])}>", stream(doc, x).decode("latin-1"))  # some tables have line breaks inside a code
    ok = lambda c, t: c in codes if codes is not None else _spelled(t) <= letters
    rows = []
    for m in re.finditer(r"beginbf(char|range)(.*?)endbf", raw, re.S):
        if m[1] == "char":
            rows += [(len(a), int(a, 16), re.sub(r"\s", "", t)) for a, t in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f\s]*)>", m[2])]
            continue
        for a, b, to in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(<[0-9A-Fa-f\s]*>|\[[^\]]*\])", m[2]):
            many = re.findall(r"<([0-9A-Fa-f\s]*)>", to) if to[0] == "[" else None
            one = "" if many is not None else re.sub(r"\s", "", to[1:-1])
            for k in range(min(int(b, 16) - int(a, 16), 65535) + 1):
                if many is None and one:
                    rows.append((len(a), int(a, 16) + k, f"{int(one, 16) + k:0{len(one)}X}"))
                elif many and k < len(many):
                    rows.append((len(a), int(a, 16) + k, re.sub(r"\s", "", many[k])))
    rows = [f"<{c:0{n}X}> <{t}>" for n, c, t in rows if t and ok(c, t)]
    body = "\n".join(f"{len(rows[i:i + 100])} beginbfchar\n" + "\n".join(rows[i:i + 100]) + "\nendbfchar" for i in range(0, len(rows), 100))
    parts = re.split(r"\d+\s+beginbf(?:char|range).*?endbf(?:char|range)", raw, flags=re.S)
    if len(parts) > 1:
        doc.update_stream(x, (parts[0] + body + "".join(parts[1:])).encode("latin-1"))


# ---------- Font files ----------
def _file(o):
    """Number of the font file of font o."""
    m, at = fitz.mupdf, fitz.mupdf.pdf_dict_gets
    return next((m.pdf_to_num(v) for k in ("FontFile", "FontFile2", "FontFile3") for v in [at(at(o, "FontDescriptor"), k)] if m.pdf_is_stream(v)), 0)


def _shrink(doc, pdf, x, users):
    """Remove unused glyph shapes and names from font file x. users is [(font writing one character in one byte, codes used)]. Among such fonts, the engine subsets
    only part of the TrueType ones."""
    m, raw, gids, names, codes = fitz.mupdf, stream(doc, x), set(), {".notdef"}, set()
    with suppress(Exception):  # leave malformed font files as they are
        for f, mine in users:
            font = m.ll_pdf_load_font(pdf.m_internal, None, f.o.m_internal)
            try:
                drawn = {m.ll_pdf_font_cid_to_gid(font, c) for c in mine}
                names |= {m.ll_fz_get_glyph_name2(font.font, g) for g in drawn} | _named(f, mine)  # viewers look up characters differently, so also keep the glyphs found by name
            finally:
                m.ll_pdf_drop_font(font)
            gids |= drawn
            codes |= mine if f.kind == "TrueType" else {c for c in mine if not _named(f, {c})}  # a code with a separately assigned name differs from the character written in the font file
        size = [int(v) if v.isdigit() else 0 for k in ("Length1", "Length2") for v in [_key(doc, x, k)[1]]]
        new = _type1(raw, *size, names, codes) if raw[:2] == b"%!" else _outlines(raw, gids, names, codes)
        if new:
            raw, *sizes = new
            doc.update_stream(x, raw)
            for k, v in zip(("Length1", "Length2", "Length3"), sizes):
                doc.xref_set_key(x, k, str(v))


def _outlines(raw, gids, names, codes):
    """(file contents, length) keeping only the used characters in TrueType and CFF fonts. None if there is nothing to remove. gids and names are the numbers and
    names of used glyphs, and codes are the numbers looked up through the table written in the file."""
    from fontTools import subset
    from fontTools.encodings.StandardEncoding import StandardEncoding
    from fontTools.ttLib import TTFont, newTable
    bare = raw[:1] == b"\1"  # CFF only, without other tables
    font = TTFont(None if bare else io.BytesIO(raw), sfntVersion="OTTO", recalcBBoxes=False, recalcTimestamp=False)
    if bare:
        font["CFF "] = newTable("CFF ")
        font["CFF "].decompile(raw, font)
        font.setGlyphOrder(font["CFF "].getGlyphOrder())
    top = font["CFF "].cff[0] if "CFF " in font else None
    own = getattr(top, "Encoding", None) if bare else None  # character for each code as written in the font file
    order, maps = font.getGlyphOrder(), font["cmap"].tables if "cmap" in font else []
    keep = {order[g] for g in gids if g < len(order)} | names & set(order) | {(own if isinstance(own, list) else StandardEncoding)[c] for c in codes if own} & set(order)
    keep |= {n for t in maps if (t.platformID, t.platEncID) != (3, 1) for c, n in t.cmap.items() if c in codes or c >> 8 in (0xF0, 0xF1, 0xF2) and c & 255 in codes}
    if keep >= set(order):
        return None
    opt = subset.Options(layout_features=[], glyph_names=True, notdef_outline=True, legacy_cmap=True, symbol_cmap=True, passthrough_tables=True, name_IDs=["*"], name_languages=["*"])
    cut = subset.Subsetter(opt)
    cut.populate(glyphs=keep, unicodes={c for t in maps for c, n in t.cmap.items() if n in keep})
    cut.subset(font)
    if bare:
        if isinstance(own, list):
            top.Encoding = [n if n in keep else ".notdef" for n in own]
        raw = font["CFF "].compile(font)
        return raw, len(raw)
    b = io.BytesIO()
    font.save(b, reorderTables=False)
    return b.getvalue(), b.tell()


def _type1(raw, start, size, names, codes):
    """(file contents, length of the front part, length of the encrypted part, length of the rest) keeping only the used characters in a Type1 font. None if there is
    nothing to remove. start and size are the position and length of the encrypted part."""
    from fontTools.encodings.StandardEncoding import StandardEncoding
    from fontTools.misc import eexec, psCharStrings
    if not size or not raw[:start].rstrip().endswith(b"eexec"):  # some files state the wrong length
        start = re.search(rb"eexec(?:\r\n|\s)", raw).end()
        size = re.search(rb"(?:0\s*){64,}cleartomark|\Z", raw[start:]).start()
    head, body, tail = raw[:start], raw[start:start + size], raw[start + size:]
    body = bytes.fromhex(body.decode()) if re.fullmatch(rb"[0-9A-Fa-f\s]+", body[:64]) else body
    plain = eexec.decrypt(body, 55665)[0]
    skip = int((re.search(rb"/lenIV\s+(\d+)", plain) or (0, 4))[1])  # number of meaningless bytes in front of each shape

    def walk(pos, what, end):
        """Entries that follow from pos. (name or number, entry start, position where the length is written, shape start, shape end, entry end)"""
        while g := re.compile(what + rb"\s+(\d+)\s+\S+ ").match(plain, pos):
            last = g.end() + int(g[2])
            pos = re.compile(rb"\s*(?:(?:noaccess|readonly)\s+)?" + end + rb"\s*").match(plain, last).end()
            yield g[1].decode("latin-1"), g.start(), g.span(2), g.end(), last, pos
    at, subrs = re.search(rb"/CharStrings\s+(\d+)\s+dict[^/]*", plain), re.search(rb"/Subrs\s+\d+\s+array\s*", plain)
    shapes = {k: v for k, *v in walk(at.end(), rb"/([^\s/]+)", rb"[^\s/]+")}
    parts = {int(k): v for k, *v in walk(subrs.end(), rb"dup\s+(\d+)", rb"\S+")} if subrs else {}  # shape fragments shared by several characters
    keep = names | {g[2].decode("latin-1") for g in re.finditer(rb"dup\s+(\d+)\s*/(\S+)\s+put", head) if int(g[1]) in codes} | {StandardEncoding[c] for c in codes if b"/Encoding StandardEncoding" in head}
    todo, need = [k for k in shapes if k in keep], set()  # need is the numbers of fragments called by the characters to keep
    if len(todo) == len(shapes):
        return None
    for k in todo:
        _, _, a, b, _ = shapes[k] if isinstance(k, str) else parts[k]
        code = psCharStrings.T1CharString(eexec.decrypt(plain[a:b], 4330)[0][skip:])
        code.decompile()
        for i, op in enumerate(code.program):
            if op in ("callsubr", "callothersubr"):  # the fragment number is right before, or further back as a value passed to another fragment
                new = {v for v in code.program[max(0, i - 3):i] if v in parts} - need
                need |= new
                todo += new
            elif op == "seac":  # a character drawn by overlaying two other characters
                new = {StandardEncoding[v] for v in code.program[i - 2:i]} & set(shapes) - keep
                keep |= new
                todo += new
    blank = eexec.encrypt(bytes(skip) + b"\x0b", 4330)[0]
    cuts = [(*at.span(1), b"%d" % len(keep & set(shapes)))] + [(v[0], v[4], b"") for k, v in shapes.items() if k not in keep]
    for k, (_, (c, d), a, b, _) in parts.items():
        if k > 3 and k not in need:  # the first four fragments are the same in every font
            cuts += [(c, d, b"%d" % len(blank)), (a, b, blank)]
    out, done = [], 0
    for a, b, new in sorted(cuts):
        out += [plain[done:a], new]
        done = b
    body = eexec.encrypt(b"".join(out) + plain[done:], 55665)[0]
    head = re.sub(rb"dup\s+\d+\s*/(\S+)\s+put\s*", lambda g: g[0] if g[1].decode("latin-1") in keep else b"", head)
    return head + body + tail, len(head), len(body), len(tail)
