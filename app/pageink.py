"""Everything drawn on a page as separate pieces (letters, lines, shapes, pictures, clips), and writing the page content again with some of them moved, reshaped or
left out. Nothing is copied or drawn anew, so text keeps its font and is in the file only once.

Coordinates are those of the page as shown on screen, whatever its rotation or crop. Pieces are numbered in drawing order, and a second pass over the same content
gives them the same numbers, which is how a Plan says what to do with each. Forms are followed, and one whose inside changes gets its own copy."""
from __future__ import annotations

import copy
import re
from bisect import bisect_right

from .engine import _ACTUAL, _COPIES, TOKEN, EditError, _deep, _nums, _raw, _value, fitz, is_value, settle, stream
from .glyphs import _Font
from .lines import _BUILD, _IMAGE_END, _PAINT, _name, _number
from .pagepics import FAR, ONE, UNIT, Mat, _cap, _matrix, _num, _Page

LONG = 3_000_000  # Content longer than this (bytes) is not read
UNSURE = "이 페이지의 내용은 안전하게 옮길 수 없어 변경 사항을 적용하지 않았습니다."
_SHOW = b"Tj", b"TJ", b"'", b'"'


def unsure(why):
    """The error for content that cannot be handled safely. cause tells which, for tests and reports."""
    e = EditError(UNSURE)
    e.cause = why
    return e


def shift(dx, dy):
    return Mat((1, 0, 0, 1, dx, dy))


def same(a, b, slack=1e-6):
    return max(abs(p - q) for p, q in zip(a, b)) < slack


def bounds(ps):
    xs, ys = zip(*ps)
    return min(xs), min(ys), max(xs), max(ys)


class Face:
    """Codes and widths of one font."""

    def __init__(self, doc, o):
        m, at = fitz.mupdf, fitz.mupdf.pdf_dict_gets
        self.blind, self.down, self.wide, self.rest, self.unit, self.table, self.two = False, False, {}, 0, .001, None, None
        kind = m.pdf_to_name(at(o, "Subtype"))
        real = lambda v: m.pdf_to_real(v)
        if kind == "Type0":
            f = _Font(doc, o)
            way = at(o, "Encoding")
            name = m.pdf_to_name(way) or m.pdf_to_name(at(way, "CMapName"))
            self.down = name.endswith("V") or m.pdf_to_int(at(way, "WMode")) == 1
            self.two = self._pairs(f, name, way)
            self.blind = self.two is None
            if not name.startswith("Identity") and not self.blind:
                self.table = m.pdf_load_embedded_cmap(m.pdf_document_from_fz_document(doc), way) if m.pdf_is_stream(way) else m.pdf_load_system_cmap(name)
            self.rest = real(at(f.down, "DW")) if not m.pdf_is_null(at(f.down, "DW")) else 1000
            w, i = at(f.down, "W"), 0
            n = m.pdf_array_len(w) if m.pdf_is_array(w) else 0
            while i < n:
                a, b = m.pdf_to_int(m.pdf_array_get(w, i)), m.pdf_array_get(w, i + 1)
                if m.pdf_is_array(b):
                    self.wide.update({a + k: real(m.pdf_array_get(b, k)) for k in range(m.pdf_array_len(b))})
                    i += 2
                else:
                    v = real(m.pdf_array_get(w, i + 2))
                    self.wide.update(dict.fromkeys(range(a, min(m.pdf_to_int(b), 65535) + 1), v))
                    i += 3
            return
        first, ws = m.pdf_to_int(at(o, "FirstChar")), at(o, "Widths")
        if m.pdf_is_array(ws):
            self.wide = {first + k: real(m.pdf_array_get(ws, k)) for k in range(m.pdf_array_len(ws))}
            self.rest = real(at(at(o, "FontDescriptor"), "MissingWidth"))
            if kind == "Type3":
                self.unit = m.pdf_dict_get_matrix(o, m.pdf_new_name("FontMatrix")).a
            return
        try:
            f = fitz.Font(m.pdf_to_name(at(o, "BaseFont")))
            self.wide = {k: f.glyph_advance(ord(bytes([k]).decode("cp1252", "replace"))) * 1000 for k in range(256)}
        except Exception:  # A font the engine does not know
            self.blind = True

    @staticmethod
    def _pairs(f, name, way):
        """Tells from the first byte whether a code has two. None if codes cannot be told apart."""
        if name.startswith("Identity") or "UCS2" in name or "UTF16" in name:
            return lambda c: True
        if re.search(r"UHC|EUC|GBK|GB-|GBpc|KSC-|KSCms|B5|HKscs|RKSJ", name) and "UTF" not in name:
            return lambda c: c > 128 and not ("RKSJ" in name and 160 < c < 224)
        if fitz.mupdf.pdf_is_stream(way) and (ranges := f._ranges(way)):
            return lambda c: any(a <= c <= b for a, b in ranges)
        return None

    def split(self, s):
        """[(code as written, width in thousandths scaled to the size, whether word spacing applies)]"""
        out, i = [], 0
        while i < len(s):
            n = 2 if self.two and self.two(s[i]) else 1
            code = int.from_bytes(s[i:i + n], "big")
            cid = max(0, fitz.mupdf.pdf_lookup_cmap(self.table, code)) if self.table else code
            out.append((s[i:i + n], self.wide.get(cid, self.rest) * self.unit, n == 1 and code == 32))
            i += n
        return out


class Glyph:
    __slots__ = "code", "pre", "tm", "o", "e", "size", "c", "seen", "lost", "gone"  # lost: clipped away, or off the paper but for a sliver. gone: nothing of it shows

    def __init__(self, code, pre, tm, o, e, size, seen):
        self.code, self.pre, self.tm, self.o, self.e, self.size, self.seen, self.c, self.lost, self.gone = code, pre, tm, o, e, size, seen, "", False, False

    @property
    def mid(self):
        """Middle of the letter, about half its height above the baseline."""
        (x, y), (p, q) = self.o, self.e
        n = max(1e-6, ((p - x) ** 2 + (q - y) ** 2) ** .5)
        k = self.size * .33
        return ((x + p) / 2 + (q - y) / n * k, (y + q) / 2 - (p - x) / n * k) if n > 1e-5 else (x, y - k)

    @property
    def box(self):
        """Rough bounds of the letter."""
        (x, y), (p, q), s = self.o, self.e, self.size
        n = max(1e-6, ((p - x) ** 2 + (q - y) ** 2) ** .5)
        ux, uy = ((p - x) / n, (q - y) / n) if n > 1e-5 else (1, 0)
        return bounds([(a + uy * k, b - ux * k) for a, b in ((x, y), (p, q)) for k in (.85 * s, -.2 * s)])


class Piece:
    """kind is text, path, clip, image, shade, form or mask. clips are the numbers of the clips it is drawn under, and hole is the upright rectangle they leave, and see
    the part of it on the paper."""
    glyphs, subs, op, mat, line, fill, wide, solid, pattern, end, flat, odd, blind, extra, xref = (), (), b"", ONE, b"", b"", 0, False, False, 0, True, False, False, b"", 0

    def __init__(self, id, kind, g, box):
        self.id, self.kind, self.clips, self.see, self.hole, self.odd, self.masks, self.box = id, kind, g.clips, g.clip, g.hole, g.odd, g.masks, box


class Plan:
    """What to do with each piece. move is {number: transform, or None to leave the piece out}. text is {number: [(first letter, after the last, transform or None)]},
    path {number: [(operator, outlines)]} and clip {number: outlines}. crop is {number: rectangle outside which nothing of the
    piece may show}. strip is the numbers of the marks whose
    text, kept as a description of what is drawn, is dropped."""

    def __init__(self):
        self.move, self.text, self.path, self.clip, self.crop, self.strip = {}, {}, {}, {}, {}, set()


class _Now:
    """Drawing state."""
    ctm, clip, hole, clips, odd, masks = ONE, FAR, FAR, (), False, ()
    fill, line, tint, pen, wide, solid = b"0 g", b"0 G", False, False, 1, True
    face, size, tc, tw, tz, tl, ts, tr = None, 0, 0, 0, 1, 0, 0, 0


def outline_box(sub):
    return bounds([p for _, ps in sub for p in ps] or [(0, 0)])


def ring(r):
    x0, y0, x1, y1 = r
    return [("m", [(x0, y0)]), ("l", [(x1, y0)]), ("l", [(x1, y1)]), ("l", [(x0, y1)]), ("h", [])]


class Sheet(_Page):
    """One page taken apart."""

    def __init__(self, doc, n):
        super().__init__(doc, n)
        self.faces, self.pieces, self.plan, self.count, self.names, self.tidied, self.ends, self.raws, self.said = {}, [], None, 0, 0, {}, {}, {}, []
        self.rect, self.x, self.turn, self.body = tuple(self.page.rect), self.page.xref, self.page.rotation_matrix, None

    def _parts(self, key, raw):
        """The commands of content raw. Kept, because it is read a second time while writing."""
        if key not in self.tidied:
            self.tidied[key] = commands(raw)
        return self.tidied[key]

    def read(self):
        """The pieces. EditError if the content is too long or cannot be read safely."""
        raw = self.body = self.raw()
        if len(raw) > LONG:
            raise unsure("long")
        settle(self.doc, self.x)
        self._walk(raw, self._parts(0, raw), self._list_of(self.x), self._start(), (), {})
        self._name_glyphs()
        return self.pieces

    def _list_of(self, x):
        return self.at(fitz.mupdf.pdf_load_object(self.pdf, x), "Resources")

    def _start(self):
        g = _Now()
        g.ctm, g.clip = self.to, fitz.Rect(self.rect)
        return g

    def _name_glyphs(self):
        """Matches the letters with those the engine draws, to learn what they say. Letters found elsewhere than expected are noted in lost."""
        at, self.lost = {}, []
        for p in self.pieces:
            for g in p.glyphs:
                at.setdefault((round(g.o[0]), round(g.o[1])), []).append(g)
        turn = self.turn
        notes = [fitz.Rect(_nums(_value(self.doc, x, "Rect"))[:4] or (0, 0, 0, 0)).normalize() for x, *_ in self.page.annot_xrefs() if x]
        notes = [self.to.rect(r) + (-3, -3, 3, 3) for r in notes]  # The engine also tells the letters in these
        for s in self.page.get_texttrace():
            for c in s["chars"]:
                x, y = fitz.Point(c[2]) * turn
                near = [g for i in (-1, 0, 1) for j in (-1, 0, 1) for g in at.get((round(x) + i, round(y) + j), ()) if abs(g.o[0] - x) + abs(g.o[1] - y) < .7]
                if near:
                    best = min(near, key=lambda g: (bool(g.c), abs(g.o[0] - x) + abs(g.o[1] - y)))
                    best.c = best.c or (chr(c[0]) if c[0] > 0 else "")
                elif c[0] > 0 and not any(r.x0 < x < r.x1 and r.y0 < y < r.y1 for r in notes):
                    self.lost.append((x, y))

    def forget(self, plan):
        """Has the descriptions dropped that also describe something left out by plan."""
        gone = sorted([k for k, v in plan.move.items() if v is None] + [k for k, v in plan.text.items() if any(t[2] is None for t in v)] + [k for k, v in plan.path.items() if not v])
        plan.strip = {a for a, b in self.said if (i := bisect_right(gone, a)) < len(gone) and gone[i] <= b}

    def write(self, plan, xref=0):
        """Writes the content again as plan says, onto this page or the page object xref."""
        self.plan, self.count = plan, 0
        made, raw, res = {}, self.body, self._list_of(self.x)
        new = self._walk(raw, self._parts(0, raw), res, self._start(), (), made)
        m, x = fitz.mupdf, xref or self.x
        self.plan = None
        m.pdf_dict_puts(m.pdf_load_object(self.pdf, x), "Contents", m.pdf_new_indirect(self.pdf, self._make(raw if new is None else new, 0), 0))
        self._attach(x, res, made, bool(xref))

    def _attach(self, x, res, made, always=False):
        """Gives object x its own resource list with what was made in it."""
        if not made and not always:
            return
        m = fitz.mupdf
        own = lambda o: _deep(o) if m.pdf_is_dict(o) else m.pdf_new_dict(self.pdf, 4)
        new = own(res)
        if made:
            xs = own(self.at(new, "XObject"))
            for name, y in made.items():
                m.pdf_dict_puts(xs, name, m.pdf_new_indirect(self.pdf, y, 0))
            m.pdf_dict_puts(new, "XObject", xs)
        m.pdf_dict_puts(m.pdf_load_object(self.pdf, x), "Resources", new)

    def _add(self, kind, g, box):
        """The next piece. While writing, only its number is needed."""
        self.count += 1
        p = Piece(self.count, kind, g, box)
        if self.plan is None:
            self.pieces.append(p)
        return p

    # ----- reading and writing -----
    def _walk(self, raw, cmds, res, g, chain, made):
        """Goes through content raw. Returns the new content while writing, None if nothing changed."""
        out, done, stack, plan, marks = [], 0, [], self.plan, []
        subs, start, clip, extra, now = [], None, None, [], (0, 0)
        tm = tlm = ONE
        dirty, tied = False, False  # dirty: positions in this text block are written out for every show. tied: text is being gathered as a clip
        named = lambda kind: self.at(self.at(res, kind), _name(args[-1])) if args and args[-1][:1] == b"/" else None

        def put(a, b, new):
            nonlocal done
            out.extend((raw[done:a], b"\n", new))  # What comes before may have ended without a space
            done = b

        def cm(t, ctm):
            """Transform t of the screen, as an operator inside coordinates ctm."""
            return " ".join(map(_num, ctm * t * ctm.back())).encode() + b" cm "

        for op, args, first, pos in cmds:
            v = [_number(a) for a in args] if op not in _SHOW else ()
            if op in _BUILD:
                start = first if start is None else start
                at = g.ctm.at
                if op == b"re" and len(v) >= 4:
                    x, y, w, h = v[-4:]
                    subs.append([("m", [at(x, y)]), ("l", [at(x + w, y)]), ("l", [at(x + w, y + h)]), ("l", [at(x, y + h)]), ("h", [])])
                    now = x, y
                elif op == b"m" and len(v) >= 2:
                    subs.append([("m", [at(*v[-2:])])])
                    now = v[-2:]
                elif op == b"h" and subs:
                    subs[-1].append(("h", []))
                elif subs and len(v) >= 2:
                    if subs[-1][-1][0] == "h":  # Drawing on after closing starts anew from the closing point
                        subs.append([subs[-1][0]])
                    ps = list(zip(v[::2], v[1::2]))
                    ps = [now, *ps] if op == b"v" else [*ps, ps[-1]] if op == b"y" else ps
                    now = ps[-1]
                    subs[-1].append(("l" if op == b"l" else "c", [at(*p) for p in ps[-3:]]))
            elif op in (b"W", b"W*"):
                clip = op
            elif op in _PAINT:
                if op in (b"s", b"b", b"b*") and subs:
                    subs[-1].append(("h", []))
                    op = {b"s": b"S", b"b": b"B", b"b*": b"B*"}[op]
                if subs:
                    new = self._paint(subs, op, clip, g)
                    if new is not None:
                        put(start, pos, b"".join(extra) + new)
                elif plan is None and clip:  # A clip without an outline hides everything after it
                    g.clip = g.hole = fitz.Rect(0, 0, 0, 0)
                subs, start, clip, extra = [], None, None, []
            else:
                if start is not None:
                    extra.append(raw[first:pos] + b"\n")
                if op == b"q":
                    stack.append(copy.copy(g))
                elif op == b"Q":
                    g = stack.pop() if stack else g
                elif op == b"cm" and len(v) >= 6:
                    g.ctm = Mat(v[-6:]) * g.ctm
                elif op == b"BT":
                    tm = tlm = ONE
                    dirty, tied = False, False
                elif op == b"ET":
                    if tied:
                        g.odd = True
                        g.clips = (*g.clips, -1)
                elif op in (b"Td", b"TD", b"Tm", b"T*") or op in _SHOW:
                    if op == b"Tm" and len(v) >= 6:
                        tm = tlm = Mat(v[-6:])
                    elif op in (b"Td", b"TD") and len(v) >= 2:
                        g.tl = -v[-1] if op == b"TD" else g.tl
                        tm = tlm = shift(*v[-2:]) * tlm
                    elif op == b"T*" or op in (b"'", b'"'):
                        tm = tlm = shift(0, -g.tl) * tlm
                    if op not in _SHOW:
                        if dirty:
                            put(first, pos, (_num(g.tl).encode() + b" TL ") if op == b"TD" else b"")
                    else:
                        if op == b'"' and len(args) > 2:
                            g.tw, g.tc = _number(args[0]), _number(args[1])
                        p, tm = self._show(args, op, g, tm)
                        tied |= g.tr > 3
                        if plan is not None:
                            parts = plan.text.get(p.id) or ([(0, len(p.glyphs), plan.move[p.id])] if p.id in plan.move else None)
                            if (parts or dirty) and p.glyphs:
                                if parts and g.tr > 3:
                                    raise unsure("clip text")
                                dirty = True
                                head = b"%s Tw %s Tc " % (args[0], args[1]) if op == b'"' else b""
                                put(first, pos, head + self._shows(p, parts or [(0, len(p.glyphs), ONE)], g.ctm))
                elif op == b"Tf" and args:
                    g.face, g.size = self._face(named_font(self, res, args)), v[-1]
                elif op in (b"Tc", b"Tw", b"Ts", b"TL") and v:
                    setattr(g, op.decode().lower(), v[-1])
                elif op == b"Tz" and v:
                    g.tz = v[-1] / 100
                elif op == b"Tr" and v:
                    g.tr = int(v[-1])
                elif op == b"w" and v:
                    g.wide = v[-1]
                elif op in (b"g", b"rg", b"k", b"cs", b"sc", b"scn", b"G", b"RG", b"K", b"CS", b"SC", b"SCN"):
                    side, low = ("fill", "tint") if op.islower() else ("line", "pen")
                    more = op.lower() in (b"sc", b"scn")
                    setattr(g, side, (getattr(g, side).split(b"\n")[0] + b"\n" if more else b"") + b" ".join(args) + b" " + op)
                    setattr(g, low, more and bool(args) and args[-1][:1] == b"/" and not self._smooth(res, args[-1]))
                elif op == b"gs" and (o := named("ExtGState")) is not None:
                    new = self._set(o, g, res)
                    if new:
                        put(first, pos, cm(new, g.ctm) + raw[first:pos] + b" " + cm(new.back(), g.ctm))
                elif op == b"Do" and (o := named("XObject")) is not None and fitz.mupdf.pdf_is_stream(o):
                    if fitz.mupdf.pdf_to_name(self.at(o, "Subtype")) == "Form":
                        new = self._form(o, res, g, chain, made, raw[first:pos])
                    else:
                        p = self._add("image", g, g.ctm.rect(UNIT))
                        p.xref = fitz.mupdf.pdf_to_num(o)
                        new = self._picture(p, g, raw[first:pos])
                    if new is not None:
                        put(first, pos, new)
                elif op == b"BI":
                    new = self._picture(self._add("image", g, g.ctm.rect(UNIT)), g, raw[first:pos])
                    if new is not None:
                        put(first, pos, new)
                elif op == b"sh":
                    new = self._picture(self._add("shade", g, g.clip), g, raw[first:pos])
                    if new is not None:
                        put(first, pos, new)
                elif op in (b"BDC", b"BMC"):  # Text may be kept with it as a description of what is drawn inside
                    said = op == b"BDC" and bool(args)
                    props = named("Properties") if said else None
                    kept = props is not None and any(fitz.mupdf.pdf_is_string(self.at(props, k)) for k in _COPIES)
                    if kept or said and _ACTUAL.search(raw[first:pos]):
                        self.count += 1
                        marks.append(self.count)
                        if plan and self.count in plan.strip:
                            put(first, pos, args[0] + b" BMC" if kept else _ACTUAL.sub(b"", raw[first:pos]))
                    else:
                        marks.append(0)
                elif op == b"EMC" and marks and (k := marks.pop()) and plan is None:
                    self.said.append((k, self.count))
        return b"".join(out) + raw[done:] if done else None

    def _smooth(self, res, name):
        """Whether the pattern is a gradient, which holds nothing but colors."""
        return fitz.mupdf.pdf_to_int(self.at(self.at(self.at(res, "Pattern"), _name(name)), "PatternType")) == 2

    def _face(self, o):
        if o is None or not fitz.mupdf.pdf_is_dict(o):
            return None
        key = fitz.mupdf.pdf_to_num(o) or id(o)
        if key not in self.faces:
            self.faces[key] = Face(self.doc, o)
        return self.faces[key]

    def _show(self, args, op, g, tm):
        """One command that writes text, as (piece, text position after it)."""
        parts, pre, glyphs, blind = [], 0, [], g.face is None or g.face.blind or g.face.down
        for a in args if op == b"TJ" else args[-1:]:
            s = a
            if s[:1] in b"(<" and s[:2] != b"<<":
                parts.append(_raw(s))
            elif s not in (b"[", b"]"):
                parts.append(_number(s))
        p = self._add("text", g, None)
        down = g.face is not None and g.face.down and not g.face.blind  # Written from top to bottom
        for s in parts:
            if isinstance(s, float):
                pre += s
                tm = (shift(0, -s / 1000 * g.size) if down else shift(-s / 1000 * g.size * g.tz, 0)) * tm
                continue
            for code, wide, space in g.face.split(s) if not blind or down else [(s, len(s) / 2, False)]:
                there = tm * g.ctm
                step = wide * g.size * g.tz
                if self.plan is None:
                    k = (abs(there.size()) ** .5) * g.size
                    x0, y0 = (-step / 2, g.ts - .88 * g.size) if down else (0, g.ts)
                    o = Glyph(code, pre, tm, there.at(x0, y0), there.at(x0 + step, y0), abs(k), True)
                    x, y = o.mid
                    o.seen = g.clip.x0 <= x <= g.clip.x1 and g.clip.y0 <= y <= g.clip.y1
                    if not o.seen:  # A letter cut at the edge still shows in part
                        a, b, c, d = o.box
                        o.gone = min(c, g.clip.x1) - max(a, g.clip.x0) < .4 or min(d, g.clip.y1) - max(b, g.clip.y0) < .4
                        page = self.rect  # Of a letter off the paper but for a sliver, nothing can be read
                        o.lost = o.gone or min(c, page[2]) - max(a, page[0]) < (c - a) * .25 or min(d, page[3]) - max(b, page[1]) < (d - b) * .25
                    o.seen = o.seen and g.tr != 3
                else:
                    o = Glyph(code, pre, tm, None, None, 0, True)
                glyphs.append(o)
                pre = 0
                tm = (shift(0, g.tc + g.tw * space - g.size) if down else shift(step + (g.tc + g.tw * space) * g.tz, 0)) * tm
        p.glyphs, p.blind, p.fill, p.op = glyphs, blind, g.fill, b"Tr%d" % g.tr
        if self.plan is None and not glyphs:  # An empty text
            p.box = (*(tm * g.ctm).at(0, 0),) * 2
        if self.plan is None and glyphs:
            boxes = [o.box for o in glyphs]
            p.box = min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)
        return p, tm

    @staticmethod
    def _shows(p, parts, ctm):
        """Commands that write the letters of p in groups, each with its own transform."""
        out = []
        for a, b, move in parts:
            if move is None or a >= b:
                continue
            gs = p.glyphs[a:b]
            at = gs[0].tm if same(move, ONE) else gs[0].tm * ctm * move * ctm.back()
            text, run = [], b""
            for k, o in enumerate(gs):
                if k and o.pre:
                    text.append(b"<%s>%s" % (run.hex().encode(), _num(o.pre).encode()))
                    run = b""
                run += o.code
            text.append(b"<%s>" % run.hex().encode())
            out.append(" ".join(map(_num, at)).encode() + b" Tm [" + b"".join(text) + b"] TJ")
        return b"\n".join(out) + b"\n"

    def _spell(self, subs, ctm):
        back, out = ctm.back(), []
        for sub in subs:
            for op, ps in sub:
                out.append(" ".join(_num(v) for p in ps for v in back.at(*p)).encode() + b" " + op.encode())
        return b"\n".join(out) + b"\n"

    def _paint(self, subs, op, clip, g):
        """A finished outline. Returns what to write in its place, None to keep it."""
        plan, new = self.plan, None
        p = self._add("clip" if op == b"n" else "path", g, None)
        if plan is None:
            box = bounds([q for s in subs for _, ps in s for q in ps])
            p.subs, p.op, p.fill, p.line, p.box = subs, op, g.fill, g.line, box
            p.wide, p.solid, p.pattern = g.wide * abs(g.ctm.size()) ** .5, g.solid, g.tint and op != b"S" or g.pen and op[:1] in b"SB"
            p.flat = not any(k == "c" for s in subs for k, _ in s)
            if clip:
                g.clip, g.hole, g.clips = _cap(g.clip, box), _cap(g.hole, box), (*g.clips, p.id)
                g.odd |= not (len(subs) == 1 and p.flat and all(min(abs(x - box[0]), abs(x - box[2])) < .05 and min(abs(y - box[1]), abs(y - box[3])) < .05 for _, ps in subs[0] for x, y in ps))
                p.extra = clip
            return None
        moved = p.id in plan.move or p.id in plan.path or p.id in plan.clip
        if not moved:
            return None
        there = lambda t: [[(k, [t.at(*q) for q in ps]) for k, ps in s] for s in subs]
        move = plan.move.get(p.id, ONE)
        out = []
        if op != b"n":
            jobs = plan.path[p.id] if p.id in plan.path else [] if move is None else [(op, there(move))]
            drawn = [self._spell(ss, g.ctm) + how + b"\n" for how, ss in jobs if ss]
            out += [self._crop(p.id, g), *drawn, b"Q\n"] if p.id in plan.crop and drawn else drawn
        if clip:
            hole = plan.clip[p.id] if p.id in plan.clip else there(move or ONE)
            out.append((self._spell(hole, g.ctm) if hole else b"0 0 0 0 re\n") + clip + b" n\n")
        return b"".join(out)

    def _crop(self, k, g):
        return b"q " + self._spell([ring(self.plan.crop[k])], g.ctm) + b"W n\n"

    def _picture(self, p, g, call):
        """A picture or gradient. Returns what to write in its place, None to keep it."""
        p.mat = g.ctm
        plan = self.plan
        if plan is None or p.id not in plan.move:
            return None
        move = plan.move[p.id]
        if move is None:
            return b" "
        return (self._crop(p.id, g) if p.id in plan.crop else b"q ") + " ".join(map(_num, g.ctm * move * g.ctm.back())).encode() + b" cm " + call + b" Q"

    def _set(self, o, g, res):
        """A transparency setting. Returns the transform to set a soft mask with, if it moves."""
        m, v = fitz.mupdf, self.at(o, "SMask")
        w = self.at(o, "LW")
        g.wide = m.pdf_to_real(w) if not m.pdf_is_null(w) else g.wide
        pair = self.at(o, "Font")
        if m.pdf_is_array(pair):
            g.face, g.size = self._face(m.pdf_array_get(pair, 0)), m.pdf_to_real(m.pdf_array_get(pair, 1))
        if not m.pdf_is_null(self.at(o, "ca")):
            g.solid = m.pdf_to_real(self.at(o, "ca")) > .99
        if m.pdf_is_dict(v):
            p = self._add("mask", g, g.clip)
            g.masks = (p.id,)
            return self.plan.move.get(p.id) if self.plan else None
        if m.pdf_is_name(v):
            g.masks = ()
        return None

    def _form(self, o, res, g, chain, made, call):
        """A form. Returns the command that draws it instead, None to keep it."""
        m, x, plan = fitz.mupdf, fitz.mupdf.pdf_to_num(o), self.plan
        if not x or x in chain or len(chain) > 20:
            raise unsure("form loop")
        inner, r = copy.copy(g), self.bbox(o)
        inner.ctm = _matrix(o) * g.ctm
        if abs(inner.ctm.size()) < 1e-9:
            return None
        edge = [[(k, [inner.ctm.at(*q) for q in ps]) for k, ps in ring((r.x0, r.y0, r.x1, r.y1))]]
        p = self._add("form", g, outline_box(edge[0]))
        p.subs, p.extra = edge, b"W"
        whole = plan and p.id in plan.move
        inner.clip, inner.hole, inner.clips = _cap(g.clip, p.box), _cap(g.hole, p.box), (*g.clips, p.id)
        if x not in self.raws:
            self.raws[x] = stream(self.doc, x)
        raw = self.raws[x]
        if whole:
            move, self.count = plan.move[p.id], self.ends[p.id]
            return b" " if move is None else (self._crop(p.id, g) if p.id in plan.crop else b"q ") + " ".join(map(_num, g.ctm * move * g.ctm.back())).encode() + b" cm " + call + b" Q"
        own, more = self.own(o, res), {}
        new = self._walk(raw, self._parts(x, raw), own, inner, (*chain, x), more)
        if plan is None:
            p.end = self.count
            self.ends[p.id] = p.end
            return None
        hole = plan.clip.get(p.id)
        if new is None and hole is None:
            return None
        new = raw if new is None else new
        y = self._make(b"", x)
        if hole is not None:
            new = self._spell(hole, inner.ctm) + b"W n\n" + new
            m.pdf_dict_put_rect(m.pdf_load_object(self.pdf, y), m.pdf_new_name("BBox"), m.FzRect(-30000, -30000, 30000, 30000))
        self.doc.update_stream(y, new)
        self._attach(y, own, more, True)
        self.names += 1
        while not m.pdf_is_null(self.at(self.at(res, "XObject"), f"YrGrid{self.names}")):
            self.names += 1
        made[f"YrGrid{self.names}"] = y
        return f"/YrGrid{self.names} Do".encode()


# A command with nothing but numbers before it, as nearly all are in pages with many lines
_PLAIN = re.compile(rb"\s*+((?:[-+.\d]++\s++)*+)([A-Za-z]++[*]?+)(?=[\s/\[(<]|$)")
_VALUES = {b"true", b"false", b"null"}


def commands(raw):
    """[(operator, its operands, where it starts with them, where it ends)] of content raw. An image written in the content is one command, BI."""
    out, args, pos, first = [], [], 0, 0
    plain, search = _PLAIN.match, TOKEN.search
    while True:
        if not args and (m := plain(raw, pos)) and m[2] not in _VALUES:
            op, vs, first, pos = m[2], m[1].split(), m.start(1), m.end()
        else:
            t = search(raw, pos)
            if not t:
                return out
            pos = t.end()
            if not args:
                first = t.start()
            if is_value(t[0]):
                args.append(t[0])
                continue
            op, vs, args = t[0], args, []
        if op == b"BI":
            end = _IMAGE_END.search(raw, pos)
            if not end:
                return out
            pos = end.end()
        out.append((op, vs, first, pos))


def named_font(sheet, res, args):
    name = next((a for a in args if a[:1] == b"/"), None)
    return None if name is None else sheet.at(sheet.at(res, "Font"), _name(name))
