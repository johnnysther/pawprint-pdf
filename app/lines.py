"""Cut lines and shapes passing through covered areas out of the file.

The engine erases only lines and shapes that lie entirely inside a covered area. Here the content stream is read, lines are broken at the area boundary and only the
overlapping part of filled shapes is cut out.
Shapes whose outline does not pass through the area, such as a table background, have nothing to hide and are left as is. All coordinates are converted to those of
the page as shown on screen.
"""
from __future__ import annotations

import math
import re
import secrets
from contextlib import suppress
from dataclasses import dataclass, replace

from .engine import BAD, EDGE, TILES, TOKEN, _deep, _raw, astray, contents, erase, fitz, forms, is_value, placed, repaint, stream, text_under

_PAINT = {b"S": (0, 1), b"s": (0, 1), b"f": (1, 0), b"F": (1, 0), b"f*": (1, 0), b"B": (1, 1), b"B*": (1, 1), b"b": (1, 1), b"b*": (1, 1), b"n": (0, 0)}  # (fill, stroke)
_BUILD = {b"m", b"l", b"c", b"v", b"y", b"h", b"re"}


# ---------- Segments and curves ----------
def _at(seg, t):
    if len(seg) == 2:
        (a, b), (c, d) = seg
        return a + (c - a) * t, b + (d - b) * t
    u = 1 - t
    k = u * u * u, 3 * u * u * t, 3 * u * t * t, t * t * t
    return sum(w * p[0] for w, p in zip(k, seg)), sum(w * p[1] for w, p in zip(k, seg))


def _part(seg, a, b):
    """The part of a segment or curve from a to b."""
    if (a, b) == (0, 1):
        return seg
    if len(seg) == 2:
        return _at(seg, a), _at(seg, b)

    def bloom(*ts):
        ps = list(seg)
        for t in ts:
            ps = [(p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t) for p, q in zip(ps, ps[1:])]
        return ps[0]
    return bloom(a, a, a), bloom(a, a, b), bloom(a, b, b), bloom(b, b, b)


def _box(points):
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def _meets(a, b):
    """Whether rectangles a and b overlap. Lines with no width count too."""
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _length(seg):
    return sum(math.dist(p, q) for p, q in zip(seg, seg[1:]))


def _inside(seg, holes):
    """Parts of a segment or curve inside the area. [(start, end)]"""
    box = _box(seg)
    near = [h for h in holes if _meets(box, h)]
    if not near:
        return []
    out = []
    if len(seg) == 2:
        (ax, ay), (bx, by) = seg
        for h in near:
            t0, t1 = 0.0, 1.0
            for p, d, lo, hi in ((ax, bx - ax, h[0], h[2]), (ay, by - ay, h[1], h[3])):
                if abs(d) > 1e-9:
                    u, v = sorted(((lo - p) / d, (hi - p) / d))
                    t0, t1 = max(t0, u), min(t1, v)
            if t0 < t1:
                out.append((t0, t1))
    else:
        hit = lambda t: any(h[0] < x < h[2] and h[1] < y < h[3] for x, y in [_at(seg, t)] for h in near)
        n = min(600, max(12, int(_length(seg) / .4)))
        flags = [hit(i / n) for i in range(n + 1)]

        def edge(i):
            """Where inside and outside switch between the i-th point and the next."""
            a, b, was = i / n, (i + 1) / n, flags[i]
            for _ in range(24):
                mid = (a + b) / 2
                a, b = (mid, b) if hit(mid) == was else (a, mid)
            return a if was is False else b
        at = 0.0 if flags[0] else None
        for i in range(n):
            if flags[i] != flags[i + 1]:
                if at is None:
                    at = edge(i)
                else:
                    out.append((at, edge(i)))
                    at = None
        if at is not None:
            out.append((at, 1.0))
    out.sort()
    done = []
    for a, b in out:
        if done and a <= done[-1][1] + 1e-9:
            done[-1] = done[-1][0], max(b, done[-1][1])
        else:
            done.append((a, b))
    return done


class _Sub:
    """One continuous line. segs is the segments and curves in screen coordinates and raw is the text as originally written."""

    def __init__(self, start):
        self.start, self.segs, self.closed, self.raw = start, [], False, []

    @property
    def end(self):
        return self.segs[-1][-1] if self.segs else self.start

    def plain(self):
        """Whether it is an upright, axis-aligned rectangle."""
        return len(self.segs) in (3, 4) and all(len(s) == 2 and min(abs(s[0][0] - s[1][0]), abs(s[0][1] - s[1][1])) < .01 for s in self.ring()) and len({(round(x, 1), round(y, 1)) for s in self.ring() for x, y in s}) == 4

    def ring(self):
        """Line joined back to the start point, as when filling."""
        return self.segs + ([(self.end, self.start)] if self.segs and math.dist(self.end, self.start) > 1e-9 else [])


def _runs(sub, holes, join=True):
    """Line pieces outside the area. [(piece, index of the segment where the piece starts, position within it)]. None if nothing was cut."""
    segs = sub.ring() if sub.closed else sub.segs
    cuts = [_inside(s, holes) for s in segs]
    if not any(cuts):
        return None
    runs, going = [], False  # going tells whether the previous segment survived to its end point, so drawing continues
    for i, (s, cut) in enumerate(zip(segs, cuts)):
        at = 0.0
        for a, b in [*cut, (1.0, 1.0)]:
            if a - at > 1e-7:
                piece = _part(s, at, a)
                if going and at == 0:
                    runs[-1][0].append(piece)
                else:
                    runs.append(([piece], i, at))
            at = b
        going = not cut or cut[-1][1] < 1 - 1e-7
    if join and sub.closed and len(runs) > 1 and going and not (cuts[0] and cuts[0][0][0] < 1e-7):  # piece that continues past the start point
        more, i, at = runs.pop()
        runs[0] = more + runs[0][0], i, at
    return runs


def _clip(points, cell):
    """Keep only the part of a polygon inside a rectangle. The winding counts are preserved."""
    for axis, limit, keep in ((0, cell[0], 1), (0, cell[2], -1), (1, cell[1], 1), (1, cell[3], -1)):
        out = []
        for p, q in zip(points, points[1:] + points[:1]):
            a, b = (p[axis] - limit) * keep, (q[axis] - limit) * keep
            if a >= 0:
                out.append(p)
            if (a > 0 > b) or (a < 0 < b):
                t = a / (a - b)
                x = [p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t]
                x[axis] = limit
                out.append(tuple(x))
        points = out
        if len(points) < 3:
            return []
    return points


def _rest(box, holes):
    """The rest of a rectangle minus the areas, split into non-overlapping rectangles."""
    cells = [box]
    for h in holes:
        new = []
        for c in cells:
            if not _meets(c, h):
                new.append(c)
                continue
            y0, y1 = max(c[1], h[1]), min(c[3], h[3])
            new += [q for q in ((c[0], c[1], c[2], y0), (c[0], y1, c[2], c[3]), (c[0], y0, h[0], y1), (h[2], y0, c[2], y1)) if q[2] > q[0] and q[3] > q[1]]
        cells = new
    return cells


def _region(sub, holes):
    """Polygons with the area cut out. None if the outline does not pass through the area."""
    ring = sub.ring()
    if not ring:
        return None
    box = _box([p for s in ring for p in s])
    if not any(_inside(s, holes) for s in ring):
        return None
    points = []
    for s in ring:
        n = 1 if len(s) == 2 else min(400, max(6, int(_length(s) / .3)))
        points += [_at(s, i / n) for i in range(n)]
    return [q for c in _rest((box[0] - 1, box[1] - 1, box[2] + 1, box[3] + 1), holes) for q in [_clip(points, c)] if q]


# ---------- Thick lines ----------
def _way(ps):
    """Direction the points head in. None if they are all the same point."""
    for p in ps[1:]:
        n = math.dist(ps[0], p)
        if n > 1e-9:
            return (p[0] - ps[0][0]) / n, (p[1] - ps[0][1]) / n
    return None


def _dashes(dash, a, b, end):
    """Pieces a dashed line paints between lengths a and b. [(start, end, whether it starts here, whether it ends here)]. Zero-length pieces also show as dots
    depending on the cap style. end tells whether the line ends at b."""
    gaps = [abs(_number(t)) for t in dash[0].split()]
    if not gaps or sum(gaps) <= 0 or (b - a) / sum(gaps) > 5000:
        return [(a, b, a == 0, end)]
    gaps, at, k, out = gaps * (2 if len(gaps) % 2 else 1), -dash[1], 0, []
    whole = sum(gaps)
    at += math.floor((a - at) / whole) * whole
    while at < b:
        far = at + gaps[k]
        if not k % 2 and (far > a or at == far == a):
            out.append((max(a, at), min(b, far), at >= a or a == 0, far <= b or end))
        at, k = far, (k + 1) % len(gaps)
    return out


def _disc(c, r, a=0, turn=2 * math.pi, n=24):
    """Outline of a circle, or of a sector turning by turn from angle a."""
    return [(c[0] + r * math.cos(a + turn * k / n), c[1] + r * math.sin(a + turn * k / n)) for k in range(n + (turn < 6))]


def _corner(v, d, e, half, join, limit):
    """Polygon filling the vertex v where the direction changes from d to e."""
    turn = d[0] * e[1] - d[1] * e[0]
    if abs(turn) < 1e-6:
        return _disc(v, half) if join == 1 and d[0] * e[0] + d[1] * e[1] < 0 else None
    k = -half if turn > 0 else half  # outer side
    p, q = (v[0] - d[1] * k, v[1] + d[0] * k), (v[0] - e[1] * k, v[1] + e[0] * k)
    if join == 1:
        a, b = (math.atan2(w[1] - v[1], w[0] - v[0]) for w in (p, q))
        return [v, *_disc(v, half, a, (b - a + math.pi) % (2 * math.pi) - math.pi)]
    cos = d[0] * e[0] + d[1] * e[1]
    if join == 0 and cos > -.9999 and math.sqrt(2 / (1 + cos)) <= limit:
        t = ((q[0] - p[0]) * e[1] - (q[1] - p[1]) * e[0]) / turn
        return [v, p, (p[0] + d[0] * t, p[1] + d[1] * t), q]
    return [v, p, q]


# ---------- Content streams ----------
def _number(t):
    try:
        return float(t)
    except ValueError:
        return 0.0


def _name(t):
    return re.sub(rb"#([0-9A-Fa-f]{2})", lambda m: bytes([int(m[1], 16)]), t[1:]).decode("utf-8", "surrogateescape")


@dataclass
class _Look:
    """Drawing state. A form inherits the state of its caller."""
    ctm: fitz.Matrix  # transform from stream coordinates to screen coordinates
    clip: tuple = (-1e6, -1e6, 1e6, 1e6)  # visible area
    shapes: tuple = ()  # clips made with non-rectangular shapes. ((lines, whether even-odd rule), ...)
    tint: object = None  # pattern set as the fill color
    tone: tuple = (None, b"")  # (color space, values) of the color to paint the pattern with. Used for patterns without their own color
    pen: object = None  # pattern set as the stroke color
    dash: tuple | None = None  # (dash array, start position) of a dashed line
    width: float = 1
    cap: int = 0
    join: int = 0
    miter: float = 10
    space: bytes = b""  # command that sets the stroke color's color space on the fill color
    ink: bytes = b"0 g"  # command that fills with the stroke color
    clear: tuple = (1, 1)  # transparency of stroke and fill


_DRAWS = {b"Do", b"BI", b"Tj", b"TJ", b"'", b'"', b"sh", *_PAINT} - {b"n"}


class Cutter:
    """Cut the lines and shapes inside rects out of one page."""

    def __init__(self, page, rects, desk=()):
        """desk is the numbers of the work pages where transparency groups are moved to be erased."""
        self.page, self.doc, self.desk = page, page.parent, desk
        self.holes = [tuple(r) for r in rects if not r.is_empty]
        m = fitz.mupdf
        self.pdf, self.at, self.count = m.pdf_document_from_fz_document(self.doc), m.pdf_dict_gets, 0
        self.mark = secrets.token_hex(4)  # put into new names that do not collide with existing ones
        self.whole, self.chain = True, []  # whether all content in the areas was cut out, and the forms currently entered
        self.touched, self.other, self.open = set(), set(), set()  # numbers of patterns that overlap an area, patterns also used for text or strokes, and patterns to remove by expanding into shapes

    def run(self):
        """Cut. False if content inside the areas remains."""
        xs = contents(self.page)
        if not xs:
            return True
        raw = b"\n".join(stream(self.doc, x) for x in xs)
        res = self.at(fitz.mupdf.pdf_load_object(self.pdf, self.page.xref), "Resources")
        look = _Look(self.page.transformation_matrix, tuple(self.page.rect))
        new, made = self._cut(raw, look, res, 0)
        if self.touched:  # if even one use of a pattern stays, its content remains in the file, so expand every shape using the same pattern
            self.whole &= not self.touched & self.other
            self.open = self.touched - self.other
            new, made = self._cut(raw, look, res, 0)
        if new == raw:
            return self.whole
        m, y = fitz.mupdf, self._new(new)  # some documents share part of the content with other pages, so make a new one and swap it in
        m.pdf_dict_puts(m.pdf_load_object(self.pdf, self.page.xref), "Contents", m.pdf_new_indirect(self.pdf, y, 0))
        self._attach(self.page.xref, res, made)
        return self.whole

    def _attach(self, x, res, made):
        """Add newly made objects to the resource list of object x. The list may be shared with other pages, so copy it before changing."""
        if not made:
            return
        m = fitz.mupdf
        copy = lambda o: _deep(o) if m.pdf_is_dict(o) else m.pdf_new_dict(self.pdf, 4)
        new = copy(res)
        for kind in {k for k, _ in made}:
            names = copy(self.at(new, kind))
            for (k, name), o in made.items():
                if k == kind:
                    m.pdf_dict_puts(names, name, o)
            m.pdf_dict_puts(new, kind, names)
        m.pdf_dict_puts(m.pdf_load_object(self.pdf, x), "Resources", new)

    def _call(self, o, made, kind="XObject"):
        """Put o into the resource list and give it a name to call it by. o is an object number or a dictionary."""
        self.count += 1
        name = f"YrCut{self.mark}{self.count}"
        made[kind, name] = fitz.mupdf.pdf_new_indirect(self.pdf, o, 0) if isinstance(o, int) else o
        return f"/{name} ".encode()

    def _parse(self, text):
        """Convert a dictionary written as text into an engine object."""
        y = self.doc.get_new_xref()
        self.doc.update_object(y, text)
        return y

    def _new(self, raw, like=0, text="<<>>"):
        """Number of a new object with content raw. With like, that object's dictionary is copied."""
        y = self.doc.get_new_xref()
        self.doc.update_object(y, text)
        if like:
            self.doc.xref_copy(like, y)
        self.doc.update_stream(y, raw)
        return y

    def _matrix(self, o):
        a = fitz.mupdf.pdf_dict_get_matrix(o, fitz.mupdf.pdf_new_name("Matrix"))
        return fitz.Matrix(a.a, a.b, a.c, a.d, a.e, a.f)

    def _bbox(self, o):
        r = fitz.mupdf.pdf_dict_get_rect(o, fitz.mupdf.pdf_new_name("BBox"))
        return fitz.Rect(r.x0, r.y0, r.x1, r.y1)

    def _near(self, r):
        return any(_meets(tuple(r), h) for h in self.holes)

    def _form(self, o, look, res, deep):
        """For each place a form is called, make a copy cut at that position and return its number. None if there is nothing to cut. Content that is invisible
        because it is outside the form's bounds is still in the file, so it is cut too."""
        m = fitz.mupdf
        x, ctm = m.pdf_to_num(o), self._matrix(o) * look.ctm
        if not x or x in self.chain or len(self.chain) > 60:  # calls itself or is nested too deeply
            self.whole = False
            return None
        own = self.at(o, "Resources")
        own = own if m.pdf_is_dict(own) else res
        raw, box = stream(self.doc, x), self._bbox(o)
        clip = tuple(fitz.Rect(look.clip) & box * ctm) if not box.is_empty else look.clip
        self.chain.append(x)
        new, more = self._cut(raw, replace(look, ctm=ctm, clip=clip), own, deep + 1)
        self.chain.pop()
        if new == raw:
            return None
        y = self._new(new, x)
        self._attach(y, own, more)
        return y

    def _veil(self, o, look, res, deep, made):
        """Name of a new setting with the area content removed from the transparency group attached to transparency setting o. None if there is nothing to remove.
        The engine cannot erase content in a transparency group, so it is moved to a work page and erased."""
        m = fitz.mupdf
        mask = self.at(o, "SMask")
        group = self.at(mask, "G") if m.pdf_is_dict(mask) else mask
        if not m.pdf_is_stream(group) or not self.holes:
            return None
        ctm = self._matrix(group) * look.ctm
        if abs(ctm.a * ctm.d - ctm.b * ctm.c) < 1e-12:
            return None
        if not self.desk:
            self.whole = False
            return None
        y = self._new(stream(self.doc, m.pdf_to_num(group)), m.pdf_to_num(group))
        if m.pdf_is_null(self.at(group, "Resources")):
            m.pdf_dict_puts(m.pdf_load_object(self.pdf, y), "Resources", _deep(res))
        self.whole &= clean(self.doc, y, [fitz.Rect(h) * ~ctm for h in self.holes], self.desk)
        o, mask = _deep(o), _deep(mask)
        m.pdf_dict_puts(mask, "G", m.pdf_new_indirect(self.pdf, y, 0))
        m.pdf_dict_puts(o, "SMask", mask)
        return self._call(o, made, "ExtGState")

    def _image(self, o, look):
        """The engine erases image pixels."""

    def _inline(self, raw, look, res):
        """The engine also erases images written directly in the content stream. raw is what is written between BI and EI."""

    def _tiles(self, o, box, base):
        """Transforms of the tiles that overlap rectangle box when painting a pattern. None if it repeats many times, like a background pattern."""
        m = fitz.mupdf
        at = self._matrix(o) * base
        if abs(at.a * at.d - at.b * at.c) < 1e-12:
            return None
        r, cell = fitz.Rect(box) * ~at, self._bbox(o)
        w, h = (abs(m.pdf_to_real(self.at(o, k))) or n for k, n in (("XStep", cell.width), ("YStep", cell.height)))
        if not w or not h:
            return None
        xs, ys = (range(math.floor((lo - c1) / s) + 1, math.ceil((hi - c0) / s)) for lo, hi, c0, c1, s in ((r.x0, r.x1, cell.x0, cell.x1, w), (r.y0, r.y1, cell.y0, cell.y1, h)))
        return [fitz.Matrix(1, 0, 0, 1, i * w, j * h) * at for j in ys for i in xs] if len(xs) * len(ys) <= TILES else None

    def _unfold(self, o, region, star, box, look, base, res, deep, made):
        """Turn a pattern-filled shape into a form of the same shape. The engine erases text and images in forms, but cannot erase those in patterns."""
        m, x = fitz.mupdf, fitz.mupdf.pdf_to_num(o)
        if m.pdf_to_int(self.at(o, "PatternType")) != 1 or not any(t[0] in _DRAWS for t in TOKEN.finditer(stream(self.doc, x))):
            return None
        tiles = self._tiles(o, box, base)
        color, plain = b"0 g 0 G", m.pdf_to_int(self.at(o, "PaintType")) == 2
        if plain and tiles is not None and look.tone[0] is not None:
            name = self._call(_deep(look.tone[0]), made, "ColorSpace") if m.pdf_is_array(look.tone[0]) else b"/" + m.pdf_to_name(look.tone[0]).encode() + b" "
            color = name + b"cs " + look.tone[1] + b" scn " + name + b"CS " + look.tone[1] + b" SCN"
        elif plain or tiles is None:
            self.whole &= tiles is None and x not in self.open  # a pattern of unknown color, or one that could not be expanded because it repeats elsewhere like a background pattern
            return None
        self.touched.add(x)
        y = self._new(stream(self.doc, x), text="<</Type/XObject/Subtype/Form>>")
        form = m.pdf_new_indirect(self.pdf, y, 0)
        for k in ("BBox", "Resources"):
            m.pdf_dict_puts(form, k, _deep(self.at(o, k)))
        out = [b"q", region, b"W" + star + b" n " + color + b" [] 0 d 1 w 0 J 0 j 10 M"]  # patterns are drawn from the initial state
        for t in tiles:
            out.append(b"q %s cm %sDo Q" % (" ".join(f"{v:.7f}" for v in t * ~look.ctm).encode(), self._call(self._form(form, _Look(t, look.clip), res, deep) or y, made)))
        return b"\n".join([*out, b"Q"])

    def _even(self, o):
        """Whether gradient o follows a rule: along a line, around a point, or by a formula. The other kinds hold a color for every place, as an image does, and can't be cut."""
        m = fitz.mupdf
        kind, f = m.pdf_to_int(self.at(o, "ShadingType")), self.at(o, "Function")
        fs = [m.pdf_array_get(f, i) for i in range(m.pdf_array_len(f))] if m.pdf_is_array(f) else [f]
        return kind in (2, 3) or kind == 1 and all(m.pdf_to_int(self.at(g, "FunctionType")) == 4 for g in fs)

    def _shade(self, o, look, call):
        """Command call, which paints gradient o over all that is visible, changed to paint only outside the areas. None if it paints nothing inside them."""
        box, ctm = look.clip, look.ctm
        if not (box[0] < box[2] and box[1] < box[3]) or not self._near(box) or abs(ctm.a * ctm.d - ctm.b * ctm.c) < 1e-12:
            return None
        self.whole &= self._even(o)
        a, b, c, d, e, f = ~ctm
        digits = min(9, max(3, 4 + math.ceil(math.log10(max(1e-6, *map(abs, tuple(ctm)[:4]))))))
        spell = lambda x, y: b"%.*f %.*f" % (digits, x * a + y * c + e, digits, x * b + y * d + f)
        ring = lambda r: spell(r[0], r[1]) + b" m " + spell(r[2], r[1]) + b" l " + spell(r[2], r[3]) + b" l " + spell(r[0], r[3]) + b" l h"
        cells = _rest((box[0] - 1, box[1] - 1, box[2] + 1, box[3] + 1), self.holes)  # Wider than what is visible, so that no new edge shows at its border
        return b"q " + b" ".join(map(ring, cells)) + b" W n " + call + b" Q" if cells else b""

    def _set(self, o, look):
        """Apply the line style written along with transparency setting o."""
        m = fitz.mupdf
        for k, name, read in (("LW", "width", m.pdf_to_real), ("LC", "cap", m.pdf_to_int), ("LJ", "join", m.pdf_to_int), ("ML", "miter", m.pdf_to_real)):
            v = self.at(o, k)
            if not m.pdf_is_null(v):
                setattr(look, name, read(v))
        look.clear = tuple(m.pdf_to_real(v) if not m.pdf_is_null(v) else was for v, was in zip((self.at(o, "CA"), self.at(o, "ca")), look.clear))
        v = self.at(o, "D")
        if m.pdf_is_array(v):
            gaps = m.pdf_array_get(v, 0)
            gaps = [m.pdf_to_real(m.pdf_array_get(gaps, i)) for i in range(m.pdf_array_len(gaps))]
            look.dash = (" ".join(f"{g:g}" for g in gaps).encode(), m.pdf_to_real(m.pdf_array_get(v, 1))) if gaps else None

    def _cut(self, raw, look, res, deep):
        """Content stream raw with the lines and shapes inside the areas cut out, plus the newly made resources {(kind, name): object}. look is the state when the
        stream starts."""
        m, made, out, done, base = fitz.mupdf, {}, [], 0, look.ctm
        look, stack, args, pos = replace(look), [], [], 0
        subs, start, clip, extra = [], None, None, []  # line being drawn and its start position, clipping command, other commands in between
        named = lambda kind: self.at(self.at(res, kind), _name(args[-1][0])) if args and args[-1][0][:1] == b"/" else None
        while t := TOKEN.search(raw, pos):
            op, pos = t[0], t.end()
            if is_value(op):
                args.append(t)
                continue
            first = args[0].start() if args else t.start()
            if op in _BUILD:
                start = first if start is None else start
                self._add(subs, op, [_number(a[0]) for a in args], look.ctm, raw[first:pos])
            elif op in (b"W", b"W*"):
                clip = op
            elif op in _PAINT:
                if op in (b"s", b"b", b"b*") and subs:
                    subs[-1].closed = True
                    subs[-1].raw.append(b"h")
                new = self._draw(subs, op, clip, look, base, res, deep, made) if subs else None
                if look.pen is not None and _PAINT[op][1]:
                    self.other.add(m.pdf_to_num(look.pen))
                if new is not None:
                    out += [raw[done:start], *extra, b"\n", new, b"\n"]
                    done = pos
                if clip and subs:
                    look.clip = tuple(fitz.Rect(look.clip) & fitz.Rect(_box([p for s in subs for p in [s.start, *(q for g in s.segs for q in g)]])))
                    if len(subs) > 1 or not subs[0].plain():
                        look.shapes = *look.shapes, (subs, clip == b"W*")
                subs, start, clip, extra = [], None, None, []
            else:
                if start is not None:
                    extra += [raw[first:pos], b"\n"]
                if op == b"q":
                    stack.append(replace(look))
                elif op == b"Q":
                    look = stack.pop() if stack else look
                elif op == b"cm" and len(args) >= 6:
                    look.ctm = fitz.Matrix(*(_number(a[0]) for a in args[-6:])) * look.ctm
                elif op in (b"w", b"M") and args:
                    setattr(look, {b"w": "width", b"M": "miter"}[op], _number(args[-1][0]))
                elif op in (b"J", b"j") and args:
                    setattr(look, {b"J": "cap", b"j": "join"}[op], int(_number(args[-1][0])))
                elif op == b"d" and args:
                    gaps = b" ".join(a[0] for a in args[:-1] if a[0] not in b"[]")
                    look.dash = (gaps, _number(args[-1][0])) if gaps else None
                elif op in (b"cs", b"rg", b"g", b"k", b"sc"):
                    o = named("ColorSpace") if op == b"cs" else None
                    look.tint, look.tone = None, (m.pdf_array_get(o, 1) if m.pdf_is_array(o) and m.pdf_array_len(o) == 2 else None, b"") if o is not None else (None, b"")
                elif op in (b"RG", b"G", b"K"):
                    look.pen, look.space, look.ink = None, b"", raw[first:t.start()] + b" " + op.lower()
                elif op == b"CS":
                    look.pen, look.space = None, raw[first:t.start()] + b" cs "
                    look.ink = look.space
                elif op in (b"SC", b"scn", b"SCN"):
                    o = named("Pattern") if op != b"SC" else None
                    if op == b"scn":
                        look.tint, look.tone = o, (look.tone[0], b" ".join(a[0] for a in args[:-1]))
                    else:
                        look.pen, look.ink = o, look.space + raw[first:t.start()] + b" " + op.lower()
                    if o is not None and m.pdf_to_num(o) in self.open:
                        out.append(raw[done:first])
                        done = pos
                elif op == b"Do" and (o := named("XObject")) is not None and m.pdf_is_stream(o):
                    y = self._form(o, look, res, deep) if m.pdf_to_name(self.at(o, "Subtype")) == "Form" else self._image(o, look)
                    if y:
                        out += [raw[done:first], self._call(y, made), b"Do"]
                        done = pos
                elif op == b"gs" and (o := named("ExtGState")) is not None:
                    self._set(o, look)
                    name = self._veil(o, look, res, deep, made)
                    if name:
                        out += [raw[done:first], name, b"gs"]
                        done = pos
                elif op == b"sh" and (o := named("Shading")) is not None and m.pdf_is_dict(o):
                    new = self._shade(o, look, raw[first:pos])
                    if new is not None:
                        out += [raw[done:first], new]
                        done = pos
                elif op in (b"Tj", b"TJ", b"'", b'"'):
                    self.other |= {m.pdf_to_num(o) for o in (look.tint, look.pen) if o is not None}
                elif op == b"BI":  # image embedded directly in the stream
                    end = _IMAGE_END.search(raw, pos)
                    if not end:
                        break
                    y = self._inline(raw[pos:end.start()], look, res)
                    pos = end.end()
                    if y:
                        out += [raw[done:first], self._call(y, made), b"Do"]
                        done = pos
            args = []
        self.last = look
        return b"".join(out) + raw[done:] if done else raw, made

    @staticmethod
    def _add(subs, op, v, ctm, text):
        """Add one line drawing command."""
        a, b, c, d, e, f = ctm
        to = lambda x, y: (x * a + y * c + e, x * b + y * d + f)
        if op == b"re" and len(v) >= 4:
            x, y, w, h = v[-4:]
            ps = [to(x, y), to(x + w, y), to(x + w, y + h), to(x, y + h)]
            s = _Sub(ps[0])
            s.segs, s.closed, s.raw = list(zip(ps, ps[1:])), True, [text]
            subs.append(s)
        elif op == b"m" and len(v) >= 2:
            subs.append(_Sub(to(*v[-2:])))
            subs[-1].raw.append(text)
        elif not subs:
            return
        elif op == b"h":
            subs[-1].closed = True
            subs[-1].raw.append(text)
        else:
            if subs[-1].closed:  # drawing on after closing starts anew from the closing point
                subs.append(_Sub(subs[-1].start))
                subs[-1].raw.append(b"%f %f m" % tuple(fitz.Point(subs[-1].start) * ~ctm))
            s = subs[-1]
            ps = [to(*v[i:i + 2]) for i in range(0, len(v) - 1, 2)]
            if op == b"l" and ps:
                s.segs.append((s.end, ps[-1]))
            elif op == b"c" and len(ps) >= 3:
                s.segs.append((s.end, *ps[-3:]))
            elif op == b"v" and len(ps) >= 2:
                s.segs.append((s.end, s.end, *ps[-2:]))
            elif op == b"y" and len(ps) >= 2:
                s.segs.append((s.end, ps[-2], ps[-1], ps[-1]))
            s.raw.append(text)

    @staticmethod
    def _bands(sub, look, holes, back):
        """Polygons covering the parts where a line's center is inside the area but its thickness sticks out. back converts screen coordinates to stream coordinates."""
        half, segs = look.width / 2, sub.ring() if sub.closed else sub.segs
        cuts = [_inside(s, holes) for s in segs]
        if not any(cuts) or half * math.sqrt(abs(look.ctm.a * look.ctm.d - look.ctm.b * look.ctm.c)) < .2:
            return []
        shapes, last, gone = [], len(segs) - 1, 0.0  # gone is the length traversed so far
        for i, (s, cut) in enumerate(zip(segs, cuts)):
            if look.dash:  # for dashed lines, cover only the pieces actually painted
                n = 1 if len(s) == 2 else 200
                ps = [back(_at(s, k / n)) for k in range(n + 1)]
                far = [0.0]
                for p, q in zip(ps, ps[1:]):
                    far.append(far[-1] + math.dist(p, q))
                at = lambda d: next(((k + (d - far[k]) / (far[k + 1] - far[k])) / n for k in range(n) if far[k] <= d <= far[k + 1] and far[k + 1] > far[k]), 1.0)
                on = [(at(p - gone), at(q - gone), *ends) for p, q, *ends in _dashes(look.dash, gone, gone + far[-1], i == last)]
                cut = [(max(a, c), min(b, d), head and c >= a, tail and d <= b) for a, b in cut for c, d, head, tail in on if min(b, d) - max(a, c) > 1e-6 or c == d and a <= c <= b]
                gone += far[-1]
            else:
                cut = [(a, b, a < 1e-9 and i == 0 and not sub.closed, b > 1 - 1e-9 and i == last and not sub.closed) for a, b in cut]
            for a, b, head, tail in cut:
                piece = _part(s, a, b)
                n = 1 if len(s) == 2 else min(400, max(4, int(_length(piece) / 1.5)))
                ps = [back(_at(piece, k / n)) for k in range(n + 1)]
                ways = [_way(ps[k:k + 2]) for k in range(n)]
                for p, q, d in zip(ps, ps[1:], ways):
                    if d:
                        x, y = -d[1] * half, d[0] * half
                        shapes.append([(p[0] + x, p[1] + y), (q[0] + x, q[1] + y), (q[0] - x, q[1] - y), (p[0] - x, p[1] - y)])
                for v, d, e in zip(ps[1:], ways, ways[1:]):
                    if d and e:
                        shapes.append(_corner(v, d, e, half, 2, 10))
                now = [_way([back(_at(s, t)) for t in ts]) for ts in ((a, min(1, a + 1e-3), 1), (b, max(0, b - 1e-3), 0))]  # direction heading out from the start point and back from the end point
                old = None if a > 1e-9 or head else segs[i - 1] if i or sub.closed else None
                d = _way([back(p) for p in old[::-1]]) if old else None
                if d and now[0]:
                    shapes.append(_corner(ps[0], (-d[0], -d[1]), now[0], half, look.join, look.miter))
                new = None if b < 1 - 1e-9 or tail else segs[(i + 1) % len(segs)] if i < last or sub.closed else None
                e = _way([back(p) for p in new]) if new else None
                if e and now[1]:
                    shapes.append(_corner(ps[-1], (-now[1][0], -now[1][1]), e, half, look.join, look.miter))
                for at, d, end in ((ps[0], now[0] or now[1] and (-now[1][0], -now[1][1]), head), (ps[-1], now[1] or now[0] and (-now[0][0], -now[0][1]), tail)):
                    if end and look.cap == 1:
                        shapes.append(_disc(at, half))
                    elif end and look.cap == 2 and d:
                        x, y = -d[1] * half, d[0] * half
                        far = at[0] - d[0] * half, at[1] - d[1] * half
                        shapes.append([(at[0] + x, at[1] + y), (far[0] + x, far[1] + y), (far[0] - x, far[1] - y), (at[0] - x, at[1] - y)])
        a, b, c, d, e, f = look.ctm
        out = []
        for ps in filter(None, shapes):
            if sum(p[0] * q[1] - q[0] * p[1] for p, q in zip(ps, ps[1:] + ps[:1])) < 0:  # match the winding direction so overlapping spots do not become holes
                ps = ps[::-1]
            ps = [(x * a + y * c + e, x * b + y * d + f) for x, y in ps]
            box = _box(ps)
            if not any(h[0] <= box[0] and h[1] <= box[1] and box[2] <= h[2] and box[3] <= h[3] for h in holes):
                out += [q for cell in _rest((box[0] - 1, box[1] - 1, box[2] + 1, box[3] + 1), holes) for q in [_clip(ps, cell)] if q]
        return out

    def _draw(self, subs, op, clip, look, base, res, deep, made):
        """The command that strokes or fills, changed to draw only outside the areas. None if there is nothing to change."""
        points = [p for s in subs for p in [s.start, *(q for g in s.segs for q in g)]]
        box, (fill, line), ctm, holes = _box(points), _PAINT[op], look.ctm, self.holes
        near, known = self._near((box[0] - 1e-6, box[1] - 1e-6, box[2] + 1e-6, box[3] + 1e-6)), fill and look.tint is not None and fitz.mupdf.pdf_to_num(look.tint) in self.open
        if not near and not known or abs(ctm.a * ctm.d - ctm.b * ctm.c) < 1e-12:
            return None
        for o, used in ((look.tint, fill), (look.pen, line)):  # A gradient set as the color stays in the file whole
            if near and used and o is not None and fitz.mupdf.pdf_to_int(self.at(o, "PatternType")) == 2:
                self.whole &= self._even(self.at(o, "Shading"))
        a, b, c, d, e, f = ~ctm
        digits = min(9, max(3, 4 + math.ceil(math.log10(max(1e-6, *map(abs, tuple(ctm)[:4]))))))

        def number(v):
            s = f"{v:.{digits}f}".rstrip("0").rstrip(".")
            return "0" if s in ("", "-0") else s
        back = lambda p: (p[0] * a + p[1] * c + e, p[0] * b + p[1] * d + f)
        spell = lambda p: " ".join(map(number, back(p))).encode()
        ring = lambda q: spell(q[0]) + b" m " + b" ".join(spell(p) + b" l" for p in q[1:]) + b" h"
        piece = lambda g: spell(g[-1]) + b" l" if len(g) == 2 else b" ".join(map(spell, g[1:])) + b" c"
        run = lambda r: spell(r[0][0][0]) + b" m " + b" ".join(map(piece, r[0]))

        def path(how, say):
            """Shape with each line cut by how. (text, whether changed)"""
            got = [how(s, holes) for s in subs]
            return b"\n".join(b"\n".join(s.raw if g is None else map(say, g)) for s, g in zip(subs, got)).strip(), any(g is not None for g in got)
        out, changed, star = [], False, b"*" if op.endswith(b"*") else b""
        shape, cut = path(_region, ring) if fill or clip else (b"", False)
        if fill:
            tiles = self._unfold(look.tint, shape or b"0 0 0 0 re", star, box, look, base, res, deep, made) if look.tint is not None and fitz.mupdf.pdf_is_stream(look.tint) else None
            changed = cut or tiles is not None
            out += [tiles] if tiles is not None else [shape, b"f" + star] if shape else []
        if line:
            drawn, some = path(_runs, run)
            changed |= some
            if some and look.dash:  # shift the start position of each piece so the dash pattern continues after cutting
                far = lambda g: _length([back(_at(g, k / 200)) for k in range(201)] if len(g) > 2 else [back(q) for q in g])
                gaps = look.dash[0] + (b" " + look.dash[0]) * (len(look.dash[0].split()) % 2)  # with an odd number of dash lengths, the engine counts the start position differently
                for s in subs:
                    segs = s.ring() if s.closed else s.segs
                    got = _runs(s, holes, False)
                    for r in [None] if got is None else got:
                        skip = 0 if r is None else sum(map(far, segs[:r[1]])) + (far(_part(segs[r[1]], 0, r[2])) if r[2] else 0)
                        out += [b"[%s] %.4f d" % (gaps, look.dash[1] + skip), b"\n".join(s.raw) if r is None else run(r), b"S"]
                out.append(b"[%s] %.4f d" % look.dash)
            elif drawn:
                out += [drawn, b"S"]
            bands = [q for s in subs for q in self._bands(s, look, holes, back)] if some else ()
            if bands and (look.pen is None or fitz.mupdf.pdf_to_num(look.pen) not in self.open):
                same = look.clear[0] == look.clear[1]
                fade = [] if same else [self._call(self._parse("<</ca %g>>" % look.clear[0]), made, "ExtGState") + b"gs"]  # paint the fill color with the same transparency as the line
                out += [b"q", look.ink, *fade, *map(ring, bands), b"f Q"]
        if clip:
            if len(subs) == 1 and len(subs[0].segs) <= 4 and all(len(s) == 2 and min(abs(s[0][0] - s[1][0]), abs(s[0][1] - s[1][1])) < .01 for s in subs[0].ring()):  # a rectangular clipping area has nothing to hide
                shape, cut = b"\n".join(subs[0].raw), False
            changed |= cut
            out += [shape or b"0 0 0 0 re", clip, b"n"]
        return b"\n".join(out) if changed else None


# ---------- Image pixels ----------
_SHORT = {b"/BPC": b"/BitsPerComponent", b"/CS": b"/ColorSpace", b"/D": b"/Decode", b"/DP": b"/DecodeParms", b"/F": b"/Filter", b"/H": b"/Height", b"/IM": b"/ImageMask", b"/I": b"/Interpolate", b"/W": b"/Width"}
_NAMES = {b"/G": b"/DeviceGray", b"/RGB": b"/DeviceRGB", b"/CMYK": b"/DeviceCMYK", b"/I": b"/Indexed", b"/AHx": b"/ASCIIHexDecode", b"/A85": b"/ASCII85Decode", b"/LZW": b"/LZWDecode",
          b"/Fl": b"/FlateDecode", b"/RL": b"/RunLengthDecode", b"/CCF": b"/CCITTFaxDecode", b"/DCT": b"/DCTDecode"}


class _Loose(Cutter):
    """Among images written directly in the content stream, pull out those using a color lookup table or a color from the resource list, and stencil-only ones that
    overlap an area. The engine corrupts such images when it rewrites them."""

    def _draw(self, *_):
        return None

    _veil = _shade = _draw

    def _inline(self, raw, look, res):
        words, end = [], 0
        for t in TOKEN.finditer(raw):
            end = t.end()
            if t[0] == b"ID":
                break
            words.append(t[0])
        else:
            return None
        text, deep, key, odd = [b"<</Type/XObject/Subtype/Image"], 0, b"", False
        for t in words:
            if not deep and not key:
                key = _SHORT.get(t, t)
                text.append(key)
                continue
            odd |= key == b"/ColorSpace" and _NAMES.get(t, t) not in (b"/DeviceGray", b"/DeviceRGB", b"/DeviceCMYK") or key == b"/ImageMask" and t == b"true" and self._near(fitz.Rect(0, 0, 1, 1) * look.ctm)
            text.append(_NAMES.get(t, t) if t[:1] != b"(" else b"<" + _raw(t).hex().encode() + b">")
            deep += {b"[": 1, b"<<": 1, b"]": -1, b">>": -1}.get(t, 0)
            key = key if deep else b""
        return self._found((b" ".join(text) + b">>").decode("latin-1"), raw[end + 1:], look, res, odd)

    def _found(self, text, raw, look, res, odd):
        """Number of the pulled-out image. text is the dictionary, raw the pixels, and odd whether the engine would corrupt the image."""
        if not odd:
            return None
        m, y = fitz.mupdf, self._parse(text)
        self.doc.update_stream(y, raw, compress=False)
        self.doc.update_object(y, text)
        o = m.pdf_new_indirect(self.pdf, y, 0)
        space = self.at(o, "ColorSpace")
        named = self.at(self.at(res, "ColorSpace"), m.pdf_to_name(space)) if m.pdf_is_name(space) else None
        if named is not None and not m.pdf_is_null(named):
            m.pdf_dict_puts(o, "ColorSpace", _deep(named))
        return y


def _spills(r, to, w, h):
    """Whether erasing rectangle r would make the engine erase parts visible outside it too. The engine moves the rectangle into image coordinates and erases every
    pixel touching the upright rectangle around it. to is the transform from coordinates where the image's top left is (0, 0) and bottom right (1, 1) to screen
    coordinates, and w and h are the image's pixel counts."""
    if min(w, h) < 1 or abs(to.a * to.d - to.b * to.c) < 1e-9:
        return False
    u = r * ~to
    low, high = (lambda v, n: min(1, max(0, math.floor(v * n + .01) / n))), (lambda v, n: min(1, max(0, math.ceil(v * n - .01) / n)))
    gone = fitz.Rect(low(u.x0, w), low(u.y0, h), high(u.x1, w), high(u.y1, h))
    return not gone.is_empty and gone * to not in r + (-EDGE - .01, -EDGE - .01, EDGE + .01, EDGE + .01)


class _Dots(_Loose):
    """For images where the engine would erase the surroundings too, such as skewed images or ones with large pixels, erase only the pixels inside the areas. The
    edited image is written into an empty form so the engine does not erase it again."""

    def _image(self, o, look):
        m = fitz.mupdf
        sizes = [(m.pdf_to_int(self.at(v, "Width")), m.pdf_to_int(self.at(v, "Height"))) for v in (o, self.at(o, "SMask"), self.at(o, "Mask")) if m.pdf_is_stream(v)]
        to = fitz.Matrix(1, 0, 0, -1, 0, 1) * look.ctm
        if not any(_spills(fitz.Rect(r), to, *size) for r in self.holes for size in sizes):
            return None
        y = repaint(self.doc, m.pdf_to_num(o), lambda w, h: self._hidden(w, h, to))
        return y and self._new(b"", text=f"<</Type/XObject/Subtype/Form/BBox[0 0 1 1]/YrImage {y} 0 R>>")

    def _found(self, text, raw, look, res, odd):
        return self._image(fitz.mupdf.pdf_new_indirect(self.pdf, super()._found(text, raw, look, res, True), 0), look)

    def _hidden(self, w, h, to):
        """Pixels of a w by h image that fall in the areas, and the fill method. Pixels larger than 1pt are erased only if entirely inside an area. A pixel sticking
        out even slightly is visible outside the area."""
        import numpy as np
        gone, back = np.zeros((h, w), bool), ~to
        px, py = (abs(to.a) / w + abs(to.c) / h) / 2, (abs(to.b) / w + abs(to.d) / h) / 2  # half the width and height one pixel occupies
        big = 2 * max(px, py) > EDGE
        points = lambda k0, k1, n, step: ((np.arange(k0, k1)[:, None] + (np.linspace(.001, .999, min(600, math.ceil(step) + 1)) if big else np.array([.5]))).ravel() / n).astype(np.float32)  # for large pixels, look at several points inside
        for r in self.holes:
            u = fitz.Rect(r[0] - px, r[1] - py, r[2] + px, r[3] + py) * back
            i0, i1, j0, j1 = max(0, int(u.x0 * w)), min(w, math.ceil(u.x1 * w)), max(0, int(u.y0 * h)), min(h, math.ceil(u.y1 * h))
            if i0 >= i1 or j0 >= j1:
                continue
            u, v = points(i0, i1, w, math.hypot(to.a, to.b) / w), points(j0, j1, h, math.hypot(to.c, to.d) / h)[:, None]
            x, y = u * to.a + v * to.c + to.e, u * to.b + v * to.d + to.f
            if big:
                near = [q for q in self.holes if _meets(q, (x.min(), y.min(), x.max(), y.max()))]
                part = np.logical_or.reduce([(x >= q[0]) & (x <= q[2]) & (y >= q[1]) & (y <= q[3]) for q in near]).reshape(j1 - j0, -1, i1 - i0, u.size // (i1 - i0)).all((1, 3))
            else:
                part = (x > r[0] - px) & (x < r[2] + px) & (y > r[1] - py) & (y < r[3] + py)
            gone[j0:j1, i0:i1] |= part
        return gone, "near" if big else "white"


def loosen(page, rects):
    """Before fixing images the engine would corrupt, pull them out of the content stream. rects is the areas where images are erased."""
    if any(re.search(rb"(?<!\S)BI\s", stream(page.parent, x)) for x in contents(page) + forms(page)):
        with suppress(BAD):
            _Loose(page, rects).run()


def dots(page, rects):
    """Erase the pixels inside rects from images where the engine would erase the surroundings too, and set them aside briefly. After the engine erases the other
    images, release puts them back. True if anything was set aside."""
    if not any(_spills(r, fitz.Matrix(i["transform"]), *size) for i in placed(page) for r in rects if r.intersects(i["bbox"]) for size in i["sizes"]):
        return False
    try:
        _Dots(page, rects).run()
    except BAD:  # if an image cannot be read, the engine reports it when it reads it again
        return False
    return True


def release(page):
    """Put the images set aside by dots back in place."""
    m, seen = fitz.mupdf, set()
    pdf, at = m.pdf_document_from_fz_document(page.parent), m.pdf_dict_gets

    def go(o):
        xs = at(at(o, "Resources"), "XObject")
        for i in range(m.pdf_dict_len(xs)):
            v = m.pdf_dict_get_val(xs, i)
            image = at(v, "YrImage")
            if m.pdf_is_stream(image):
                m.pdf_dict_put(xs, m.pdf_dict_get_key(xs, i), m.pdf_new_indirect(pdf, m.pdf_to_num(image), 0))
            elif m.pdf_to_name(at(v, "Subtype")) == "Form" and m.pdf_to_num(v) not in seen:
                seen.add(m.pdf_to_num(v))
                go(v)
    go(m.pdf_load_object(pdf, page.xref))


_IMAGE_END = re.compile(rb"[\0\s]EI(?=[\0\s]|$)")


def cut(page, rects, desk=()):
    """Cut the lines and shapes passing inside rects. False if the content could not be read and so was not cut. desk is the work pages made by desks."""
    try:
        return not rects or Cutter(page, rects, desk).run()
    except BAD:
        return False


def desks(doc, n=4):
    """Make empty pages at the end of the document, each used to hold just one form while erasing. Remove them with put_away when done."""
    for _ in range(n):
        doc.new_page()
    return tuple(range(len(doc) - n, len(doc)))


def put_away(doc, desk):
    for n in sorted(desk, reverse=True):
        doc.delete_page(n)


def clean(doc, x, rects, desk, worn=None):
    """Erase the content inside rectangles (in x's coordinates) from form or pattern x. The engine can only erase page content, so place only x on a work page,
    erase, then copy it back. If worn is given, it decides which characters to erase."""
    m = fitz.mupdf
    pdf, table = m.pdf_document_from_fz_document(doc), doc.page_xref(desk[0])
    obj = m.pdf_load_object(pdf, x)

    def new(text, raw):
        y = doc.get_new_xref()
        doc.update_object(y, text)
        doc.update_stream(y, raw)
        return y
    form = new("<</Type/XObject/Subtype/Form>>", stream(doc, x))
    r = m.pdf_dict_get_rect(obj, m.pdf_new_name("BBox"))
    big = fitz.Rect(r.x0, r.y0, r.x1, r.y1)
    for r in rects:
        big |= r
    for k in ("BBox", "Resources"):
        m.pdf_dict_puts(m.pdf_load_object(pdf, form), k, _deep(m.pdf_dict_gets(obj, k)))
    page, res, names = m.pdf_load_object(pdf, table), m.pdf_new_dict(pdf, 1), m.pdf_new_dict(pdf, 1)
    m.pdf_dict_puts(names, "X", m.pdf_new_indirect(pdf, form, 0))
    m.pdf_dict_puts(res, "XObject", names)
    m.pdf_dict_put_rect(page, m.pdf_new_name("MediaBox"), m.FzRect(*(big + (-9, -9, 9, 9))))
    m.pdf_dict_puts(page, "Contents", m.pdf_new_indirect(pdf, new("<<>>", b"/X Do"), 0))
    m.pdf_dict_puts(page, "Resources", res)

    def work(page):
        there, see = [r * page.transformation_matrix for r in rects], worn and worn.on(page)
        ok = cut(page, there, desk[1:])
        erase(page, there, None, notes=False, see=see)
        return ok and not text_under(page, there, see) and not astray(page, there), b"\n".join(stream(doc, c) for c in contents(page))
    ok, raw = work(doc[desk[0]])
    doc.update_stream(x, raw)
    m.pdf_dict_puts(m.pdf_load_object(pdf, x), "Resources", _deep(m.pdf_dict_gets(m.pdf_load_object(pdf, table), "Resources")))
    return ok
