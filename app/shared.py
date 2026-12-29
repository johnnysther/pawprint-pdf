"""Erase covered content that is also used elsewhere in the document but is not visible anywhere.

Some PDFs, such as a document made by splitting one large page in two, use the same content in several places and show a different part in each. Even if covered on
one page,
if the same content sits in an invisible part elsewhere, it stays in the file. So each form, pattern, transparency group, image and content stream used in several
places gets a fine grid, and
visible and covered cells anywhere in the document are marked. Content of cells that were covered and are visible nowhere is erased from the original object. Content
visible elsewhere was not hidden, so it is left.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import replace


from .engine import BAD, BIG, TOKEN, _deep, _differ, _holder, _is_stream, _key, _shot, contents, erase, fitz, noted, origins, painted, reach, repaint, settle, stream
from .lines import _BUILD, _DRAWS, _PAINT, Cutter, _box, _Look, _rest, clean, cut


class _Numpy:
    """Imports numpy on first use. Importing at startup would delay the window."""

    def __getattr__(self, k):
        import numpy
        return getattr(numpy, k)


np = _Numpy()

_FINE = 2  # How many cells 1pt is divided into when examining a clipping shape
_CELLS = 700  # Number of cells dividing the long side of one object


class Seen:
    """Visible area of a page. Made up of one rectangle and clips with non-rectangular shapes."""

    def __init__(self, page, holes, desk):
        self.page, self.holes, self.desk, self.shapes = page, holes, desk, {}

    def _mask(self, shape):
        """A picture obtained by having the engine draw the clipping shape. Whatever the rule or shape, it matches what is seen on screen."""
        if id(shape) not in self.shapes:
            doc, m = self.page.parent, fitz.mupdf
            r, (subs, star) = self.page.rect, shape
            spell = lambda p: f"{p[0]:.3f} {p[1]:.3f}"
            path = " ".join(f"{spell(s.start)} m " + " ".join(" ".join(map(spell, g[1:])) + (" l" if len(g) == 2 else " c") for g in s.segs) + " h" for s in subs)
            obj = m.pdf_load_object(m.pdf_document_from_fz_document(doc), doc.page_xref(self.desk[-1]))
            y = Cutter(self.page, [])._new(f"1 0 0 -1 0 {r.height:.3f} cm 0 g {path} f{'*' if star else ''}".encode())
            m.pdf_dict_put_rect(obj, m.pdf_new_name("MediaBox"), m.FzRect(0, 0, r.width, r.height))
            m.pdf_dict_puts(obj, "Contents", m.pdf_new_indirect(m.pdf_document_from_fz_document(doc), y, 0))
            pm = doc[self.desk[-1]].get_pixmap(matrix=fitz.Matrix(_FINE, _FINE), colorspace=fitz.csGRAY, alpha=False)
            a = np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.stride)[:, :pm.width] < 250
            self.shapes[id(shape)] = a | np.roll(a, 1, 0) | np.roll(a, -1, 0) | np.roll(a, 1, 1) | np.roll(a, -1, 1), shape
        return self.shapes[id(shape)][0]

    def look(self, x, y, clip, shapes):
        """Whether the screen coordinates are (visible, covered)."""
        on = (x >= clip[0]) & (x <= clip[2]) & (y >= clip[1]) & (y <= clip[3])
        for s in shapes:
            a = self._mask(s)
            i, j = np.clip((y * _FINE).astype(int), 0, a.shape[0] - 1), np.clip((x * _FINE).astype(int), 0, a.shape[1] - 1)
            on &= a[i, j]
        under = np.zeros(on.shape, bool)
        for r in self.holes:
            under |= (x > r.x0) & (x < r.x1) & (y > r.y0) & (y < r.y1)
        return on & ~under, on & under


class Finder(Cutter):
    """Find every place on a page that uses a form, pattern, transparency group or image.

    calls is [(number, transform from object coordinates to screen coordinates, visible rectangle, clipping shapes, (horizontal step, vertical step) if a pattern)].
    """

    def __init__(self, page):
        super().__init__(page, [])
        self.calls, self.plain = [], set()  # plain holds objects whose visible extent cannot be determined, so all of them counts as visible

    def _note(self, x, look, clip, step=None):
        self.calls.append((x, look.ctm, clip, look.shapes, step))

    def _form(self, o, look, res, deep):
        x = fitz.mupdf.pdf_to_num(o)
        if not x or x in self.chain or len(self.chain) > 60:
            self.plain |= reach(self.doc, [x]) if x else set()
            return None
        ctm, box = self._matrix(o) * look.ctm, self._bbox(o)
        clip = tuple(fitz.Rect(look.clip) & box * ctm) if not box.is_empty else look.clip
        self._note(x, replace(look, ctm=ctm), clip)
        return super()._form(o, look, res, deep)

    def _image(self, o, look):
        m = fitz.mupdf
        for v in (o, self.at(o, "SMask"), self.at(o, "Mask")):
            if m.pdf_is_stream(v):
                self._note(m.pdf_to_num(v), look, tuple(fitz.Rect(look.clip) & fitz.Rect(0, 0, 1, 1) * look.ctm))

    def _veil(self, o, look, res, deep, made):
        m = fitz.mupdf
        mask = self.at(o, "SMask")
        group = self.at(mask, "G") if m.pdf_is_dict(mask) else mask
        if m.pdf_is_stream(group):
            self._form(group, _Look(look.ctm, look.clip, shapes=look.shapes), res, deep)
        return None

    def _draw(self, subs, op, clip, look, base, res, deep, made):
        m = fitz.mupdf
        if look.pen is not None and _PAINT[op][1]:
            self.plain |= reach(self.doc, [m.pdf_to_num(look.pen)])
        if look.tint is not None and _PAINT[op][0] and m.pdf_is_stream(look.tint):
            o, x = look.tint, m.pdf_to_num(look.tint)
            seen = tuple(fitz.Rect(look.clip) & fitz.Rect(_box([p for s in subs for p in [s.start, *(q for g in s.segs for q in g)]])))
            shapes = look.shapes if len(subs) == 1 and subs[0].plain() else (*look.shapes, (subs, op.endswith(b"*")))
            cell = self._bbox(o)
            step = tuple(abs(m.pdf_to_real(self.at(o, k))) or n for k, n in (("XStep", cell.width), ("YStep", cell.height)))
            at, tiles = self._matrix(o) * base, self._tiles(o, seen, base) if not fitz.Rect(seen).is_empty else []
            self._note(x, replace(look, ctm=at, shapes=shapes), seen, step)
            own = self.at(o, "Resources")
            if tiles is None or x in self.chain:  # Forms and images inside appear repeated countless times
                self.plain |= reach(self.doc, [x]) - {x}
            else:
                self.chain.append(x)
                for t in tiles:
                    self._cut(stream(self.doc, x), _Look(t, tuple(fitz.Rect(seen) & cell * t), shapes=shapes), own if m.pdf_is_dict(own) else res, 0)
                self.chain.pop()
        return None

    def run(self):
        super().run()
        self.plain |= reach(self.doc, self.other) if self.other else set()  # Pattern that painted text
        return self

    def start(self, raw):
        """Drawing state after passing the preceding piece raw. The page may have been rotated or clipped."""
        res = self.at(fitz.mupdf.pdf_load_object(self.pdf, _holder(self.doc, self.page.xref, "Resources")), "Resources")
        self._cut(raw, _Look(self.page.transformation_matrix, tuple(self.page.rect)), res, 0)
        return self.last


class Grid:
    """One object divided into fine cells. Visible cells (seen) and covered cells (under) are marked."""

    def __init__(self, box, size=None):
        self.box = fitz.Rect(box)
        k = max(self.box.width, self.box.height) / _CELLS
        self.w, self.h = size or (max(1, math.ceil(self.box.width / k)), max(1, math.ceil(self.box.height / k)))
        self.seen, self.under = np.zeros((self.h, self.w), bool), np.zeros((self.h, self.w), bool)
        self.rough = False  # Whether one cell appears so large that only part of it may be visible

    def place(self, seen, ctm, clip, shapes, step):
        """Add one place where the object is placed."""
        if abs(ctm.a * ctm.d - ctm.b * ctm.c) < 1e-12 or fitz.Rect(clip).is_empty:
            return
        b = self.box
        if step:
            return self._tile(seen, ctm, clip, shapes, step)
        wide, high = math.hypot(ctm.a, ctm.b) * b.width / self.w, math.hypot(ctm.c, ctm.d) * b.height / self.h
        if max(wide, high) <= BIG:
            x, y = (np.arange(self.w) + .5) / self.w, (np.arange(self.h) + .5) / self.h
        else:  # A background made by stretching a few-pixel image wide checks several places per cell
            self.rough = True
            x, y = (((np.arange(n)[:, None] + np.linspace(.001, .999, min(600, math.ceil(step) + 1))) / n).ravel() for n, step in ((self.w, wide), (self.h, high)))
        x, y = np.meshgrid(b.x0 + x * b.width, b.y0 + y * b.height)
        for mine, got in zip((self.seen, self.under), seen.look(x * ctm.a + y * ctm.c + ctm.e, x * ctm.b + y * ctm.d + ctm.f, clip, shapes)):
            mine |= got.reshape(self.h, y.shape[0] // self.h, self.w, -1).any((1, 3))

    def _tile(self, seen, ctm, clip, shapes, step):
        """A pattern cell repeats countless times, so work backwards from each screen point to find which pattern cell it is."""
        r, inv, b = fitz.Rect(clip), ~ctm, self.box
        k = max(1 / _FINE, (r.width * r.height / 1_500_000) ** .5)
        x, y = np.meshgrid(np.arange(r.x0 + k / 2, r.x1, k), np.arange(r.y0 + k / 2, r.y1, k))
        on, under = seen.look(x, y, clip, shapes)
        u, v = x * inv.a + y * inv.c + inv.e, x * inv.b + y * inv.d + inv.f
        for i in range(math.ceil(b.width / step[0]) if step[0] else 1):
            for j in range(math.ceil(b.height / step[1]) if step[1] else 1):
                p, q = b.x0 + (u - b.x0) % step[0] + i * step[0], b.y0 + (v - b.y0) % step[1] + j * step[1]
                ok = (p < b.x1) & (q < b.y1)
                a, c = ((p - b.x0) / b.width * self.w).astype(int).clip(0, self.w - 1), ((q - b.y0) / b.height * self.h).astype(int).clip(0, self.h - 1)
                gap = max(1, math.ceil(k * math.sqrt(abs(inv.a * inv.d - inv.b * inv.c)) * self.w / b.width))
                self.seen |= _grow(_put(self.seen.shape, c[ok & on], a[ok & on]), gap)
                self.under |= _grow(_put(self.seen.shape, c[ok & under], a[ok & under]), gap)

    def left(self):
        """Cells covered and visible nowhere. At boundaries, leave a generous margin on the visible side."""
        return self.under & ~self.seen if self.rough or not self.under.any() else _grow(self.under, 1) & ~_grow(self.seen, 1)

    def rects(self, hidden):
        """Rectangles covering the cells (object coordinates). Vertically consecutive ones of the same width are merged."""
        out, live, b = [], {}, self.box
        kx, ky = b.width / self.w, b.height / self.h
        for i in range(self.h + 1):
            now = set()
            if i < self.h and hidden[i].any():
                d = np.diff(np.concatenate(([0], hidden[i].astype(np.int8), [0])))
                now = set(zip(np.flatnonzero(d == 1).tolist(), np.flatnonzero(d == -1).tolist()))
            for run in [r for r in live if r not in now]:
                out.append(fitz.Rect(b.x0 + run[0] * kx, b.y0 + live.pop(run) * ky, b.x0 + run[1] * kx, b.y0 + i * ky))
            for run in now:
                live.setdefault(run, i)
        return out


class Worn:
    """Decide which characters of a shared object to erase when cropping. A character visible enough to be recognized in even one place is kept."""

    def __init__(self, places, edges, seen, back=None):
        """places is the (page, transform from object coordinates to screen coordinates, visible rectangle, clipping shapes) of each place the object is put, edges the
letters.Edge of the pages being cropped, seen the Seen of each page."""
        self.places, self.edges, self.seen, self.back = places, edges, seen, back

    def on(self, page):
        """Queries in the coordinates of the work page the object was placed on."""
        return Worn(self.places, self.edges, self.seen, ~page.transformation_matrix)

    def lost(self, r, o):
        x0, y0, x1, y1 = r
        x, y = np.meshgrid(x0 + (x1 - x0) * _INNER, y0 + (y1 - y0) * np.linspace(.2, .8, 7))  # The top and bottom of a glyph box are usually empty
        for n, ctm, clip, shapes in self.places:
            m = self.back * ctm
            here, cut = self.seen[n].look(x * m.a + y * m.c + m.e, x * m.b + y * m.d + m.f, clip, shapes)
            if here.any() or n in self.edges and cut.any():
                if n not in self.edges or not self.edges[n].lost(fitz.Rect(r) * m, fitz.Point(o) * m):
                    return False
        return True


_INNER = np.linspace(.1, .9, 7)


def _put(shape, i, j):
    a = np.zeros(shape, bool)
    a[i, j] = True
    return a


def _grow(a, n):
    """Widen true cells by n cells in all directions."""
    for _ in range(n):
        b = a.copy()
        b[1:] |= a[:-1]
        b[:-1] |= a[1:]
        a = b.copy()
        a[:, 1:] |= b[:, :-1]
        a[:, :-1] |= b[:, 1:]
    return a


def _blank(doc, x, hidden, rough):
    """Erase the pixels of the marked cells from image x. If rough, pixels are large, so they are changed to the color of a visible neighbor. The transparency image is
erased separately. False if it cannot be read."""
    pick = lambda n, k: ((np.arange(n) + .5) * k / n).astype(int)  # The cell containing an image pixel
    y = repaint(doc, x, lambda w, h: (hidden[pick(h, hidden.shape[0])][:, pick(w, hidden.shape[1])], "near" if rough else "white"), veils=False)
    if y:
        doc.xref_copy(y, x)
    return bool(y)


def clear(doc, masks, desk, images=None, edges=None, step=lambda i, n: None):
    """If the content of masks ({page: covered rectangles}) exists in an invisible part elsewhere, erase it. Returns (pages changed, pages that could not be erased).
desk is the work pages. images and edges are used when cropping pages. Only the image pixels in the rectangles of images are erased, and characters straddling a
boundary are decided by edges ({page: letters.Edge})."""
    every = {n: contents(doc[n]) for n in range(len(doc)) if n not in desk}
    kind = {}

    def drawn(x):
        """The kind of x if it is an object that draws on screen."""
        if x not in kind:
            sub = _key(doc, x, "Subtype")[1] if _is_stream(doc, x) else ""
            kind[x] = "form" if sub == "/Form" else "image" if sub == "/Image" else "tile" if sub == "null" and _key(doc, x, "PatternType")[1] == "1" else ""
        return kind[x]
    kids = {}
    uses = {n: {x for x in painted(doc, doc.page_xref(n), kids) if drawn(x)} for n in every}
    mine = {x for n in masks for x in (*every[n], *uses[n])}
    # Copies with identical content are treated as one. {number: representative number}
    same, sizes = {}, defaultdict(list)
    for x in {x for n in every for x in (*every[n], *uses[n])}:
        same[x] = x
        sizes[kind.get(x, ""), *(_key(doc, x, k)[1] for k in ("Length", "BBox", "Matrix", "Width", "Height", "ColorSpace"))].append(x)
    for xs in sizes.values():
        if len(xs) > 1 and mine & set(xs):
            raws = {}
            for x in sorted(xs):
                same[x] = raws.setdefault(doc.xref_stream_raw(x) if _is_stream(doc, x) else b"", x)
    mine = {x for x in {same[x] for x in mine} if kind.get(x) or not _idle(stream(doc, x))}
    near = [n for n in every if n in masks or mine & {same[x] for x in (*every[n], *uses[n])}]
    turned = {n: doc[n].rotation for n in near if doc[n].rotation}
    for n in turned:
        doc[n].set_rotation(0)
    try:
        return _clear(doc, masks, every, uses, kind, same, mine, near, desk, images or masks, edges, lambda: step(0, 0))
    finally:
        for n, r in turned.items():
            doc[n].set_rotation(r)


def _idle(raw):
    """Whether a piece only sets color, position or a rectangular clip and draws nothing. Adding a header creates pieces holding just q and Q on every page, and they
have nothing to erase."""
    open_ = False  # Whether an unpainted rectangle remains and carries into the next piece
    for t in TOKEN.finditer(raw):
        if t[0] in _DRAWS or t[0] in _BUILD - {b"re"}:
            return False
        open_ = t[0] == b"re" or open_ and t[0] != b"n"
    return not open_


def _clear(doc, masks, every, uses, kind, same, mine, near, desk, images, edges, halt):
    changed, bad, plain, places, members = set(), set(), set(), defaultdict(list), defaultdict(set)
    seen, spots = ({n: Seen(doc[n], holes.get(n, ()), desk) for n in near} for holes in (masks, images))
    for n in near:
        halt()
        try:
            one = Finder(doc[n]).run()
            plain |= one.plain
            for x, *rest in one.calls:
                places[same.get(x, x)].append((n, *rest))
                members[same.get(x, x)].add(x)
        except BAD:
            plain |= uses[n]
        plain |= noted(doc, doc.page_xref(n))
    plain = {same[x] for x in plain if x in same}

    streams, tied = Counter(same[x] for n in near for x in every[n]), defaultdict(list)
    for x in [x for x, k in streams.items() if k > 1 and x in mine]:
        for n, rects in _stream(doc, x, every, same, near, seen, masks, desk, changed, edges).items():
            tied[n] += rects
    for n, rects in tied.items():  # Merge only after all other pieces are changed, so nothing is missed even if one page shares several pieces
        changed.add(n)
        if not _untie(doc, n, rects, masks, desk, Worn([(n, doc[n].transformation_matrix, tuple(doc[n].rect), ())], edges, seen) if edges else None):
            bad.add(n)

    now = {}  # Current appearance of pages. What was rendered for comparison earlier is reused for the next object
    for x, here in places.items():
        halt()
        if x in plain or len(here) < 2 and not here[0][-1] or not any(n in masks for n, *_ in here):
            continue
        image = kind[x] == "image"
        r = None if image else Cutter(doc[near[0]], [])._bbox(fitz.mupdf.pdf_load_object(fitz.mupdf.pdf_document_from_fz_document(doc), x))
        if not image and r.is_empty:
            continue
        size = tuple(int(_key(doc, x, k)[1]) for k in ("Width", "Height")) if image else None
        if image and size[0] * size[1] > (2 * _CELLS) ** 2:
            size = tuple(max(1, round(v * 2 * _CELLS / max(size))) for v in size)
        if not image and max(abs(v) for v in r) > 20000:  # A form with no bounds set is examined only as far as the page it is placed on
            r = r & _reach_box(here, seen)
        g = Grid((0, 0, 1, 1) if image else r, size)
        once, looks = set(), spots if image else seen  # once holds placements already seen. For a background laid identically on every page, one uncovered page is enough
        for n, ctm, clip, shapes, step in here:
            halt()
            how = None if shapes or looks[n].holes else (tuple(ctm), tuple(clip), step)
            if how is None or how not in once:
                g.place(looks[n], ctm, clip, shapes, step)
                once.add(how)
        hidden = g.left()
        if not hidden.any():
            continue
        pages = {n for n, *_ in here}
        was, shots = {y: (doc.xref_object(y, compressed=True), doc.xref_stream_raw(y)) for y in members[x]}, {n: now.get(n) or _masked(doc, n, masks) for n in pages}
        worn = Worn([how[:4] for how in here], edges, seen) if edges and not here[0][-1] else None
        if image:
            first, *others = sorted(members[x], key=lambda y: not any(y in uses[n] for n in masks))
            ok = all([_blank(doc, y, hidden[::-1], g.rough) for y in (first, *others)])
            origins(doc).update(dict.fromkeys(others, first))  # A copy with identical content is treated as having edited the image of the covered page
        else:
            ok = all([clean(doc, y, g.rects(hidden), desk, worn) for y in members[x]])
        after = {n: _masked(doc, n, masks) for n in pages}
        if any(_differ(shots[n], after[n]) for n in pages):  # Revert if the visible appearance changed
            for y, (text, raw) in was.items():
                doc.update_object(y, text)
                doc.update_stream(y, raw, compress=False)
                doc.update_object(y, text)
            ok, after = False, shots
        now = {**now, **after} if len(near) <= 60 else {}  # Many pages use a lot of memory
        changed |= pages
        bad |= set() if ok else pages
    return changed, bad


def _reach_box(here, seen):
    """Rectangle collecting which parts of the object the page corresponds to at each placement."""
    out = fitz.Rect()
    for n, ctm, clip, *_ in here:
        if abs(ctm.a * ctm.d - ctm.b * ctm.c) > 1e-12:
            out |= seen[n].page.rect * ~ctm
    return out


def _stream(doc, x, every, same, near, seen, masks, desk, changed, edges):
    """In content stream x shared by several pages, erase covered parts visible nowhere. Pages whose state carries across preceding and following pieces, so they cannot
be split off, are returned as {page: rectangles to erase}."""
    m, at = fitz.mupdf, []
    pdf = m.pdf_document_from_fz_document(doc)
    for n in near:
        for i, y in enumerate(every[n]):
            if same[y] == x:
                one = Finder(doc[n])
                begin = one.start(b"\n".join(stream(doc, z) for z in every[n][:i]))
                end = one.start(b"\n".join(stream(doc, z) for z in every[n][:i + 1]))
                even = tuple(begin.ctm) == tuple(end.ctm) and begin.clip == end.clip and len(begin.shapes) == len(end.shapes)
                at.append((n, i, begin, even))
    box = _reach_box([(n, b.ctm, b.clip) for n, _, b, _ in at], seen)
    g = Grid(box)
    for n, _, b, _ in at:
        g.place(seen[n], b.ctm, b.clip, b.shapes, None)
    hidden = g.left()
    if not hidden.any():
        return {}
    rects, tied = g.rects(hidden), {}
    for n, i, b, even in at:
        page = doc[n]
        settle(doc, page.xref)
        shot, obj, good = _masked(doc, n, masks), m.pdf_load_object(pdf, page.xref), False
        was = _deep(m.pdf_dict_gets(obj, "Resources")), [y for y in every[n]]
        if even:
            one = Cutter(page, [])
            form = one._new(stream(doc, every[n][i]), text="<</Type/XObject/Subtype/Form/BBox[%g %g %g %g]>>" % tuple(box + (-9, -9, 9, 9)))
            m.pdf_dict_puts(m.pdf_load_object(pdf, form), "Resources", _deep(m.pdf_dict_gets(obj, "Resources")))
            good = clean(doc, form, rects, desk, Worn([(k, c.ctm, c.clip, c.shapes) for k, _, c, _ in at], edges, seen) if edges else None)
            made = {}
            call = one._new(one._call(form, made) + b"Do")
            one._attach(page.xref, m.pdf_dict_gets(obj, "Resources"), made)
            every[n][i] = same[call] = call
            _write_contents(doc, page.xref, every[n])
            changed.add(n)
        if not good or _differ(shot, _masked(doc, n, masks)):
            m.pdf_dict_puts(obj, "Resources", was[0])
            every[n][:] = was[1]
            _write_contents(doc, page.xref, every[n])
            tied.setdefault(n, []).extend(r * b.ctm for r in rects)
    return tied


def _untie(doc, n, rects, masks, desk, worn):
    """Merge content tied to preceding and following pieces into one belonging only to this page, and erase the content of rectangles outside the paper (screen
coordinates). Areas covered inside the paper are erased the next time this page is covered.
    False if something could not be erased."""
    m, page, shot = fitz.mupdf, doc[n], _masked(doc, n, masks)
    load = lambda: m.pdf_load_object(m.pdf_document_from_fz_document(doc), page.xref)
    was = _deep(m.pdf_dict_gets(load(), "Resources")), contents(page)
    _own(page)
    ok = _erase_beyond(doc, n, [r * ~page.transformation_matrix for r in rects], desk, worn)
    if _differ(shot, _masked(doc, n, masks)):  # Revert if the visible appearance changed
        m.pdf_dict_puts(load(), "Resources", was[0])
        _write_contents(doc, page.xref, was[1])
        return False
    under = [tuple(r + (-2, -2, 2, 2)) for r in masks.get(n, ())]
    return ok and not any(min(q[2] - q[0], q[3] - q[1]) > .01 for r in rects for q in _rest(tuple(r & doc[n].rect), under) if not (r & doc[n].rect).is_empty)


def _write_contents(doc, x, ys):
    m = fitz.mupdf
    pdf = m.pdf_document_from_fz_document(doc)
    xs = m.pdf_new_array(pdf, len(ys))
    for y in ys:
        m.pdf_array_push(xs, m.pdf_new_indirect(pdf, y, 0))
    m.pdf_dict_puts(m.pdf_load_object(pdf, x), "Contents", xs)


def _own(page):
    """Replace a content stream shared with other pages with one belonging only to this page."""
    doc, one = page.parent, Cutter(page, [])
    _write_contents(doc, page.xref, [one._new(b"\n".join(stream(doc, x) for x in contents(page)))])


def _erase_beyond(doc, n, rects, desk, worn):
    """Erase rectangles outside the paper (content stream coordinates). The engine does not look outside the paper, so widen the paper for a moment."""
    m, big = fitz.mupdf, fitz.Rect(doc[n].mediabox)
    page, paper = m.pdf_load_object(m.pdf_document_from_fz_document(doc), doc.page_xref(n)), doc[n].rect * ~doc[n].transformation_matrix
    was = {k: _deep(v) for k in ("MediaBox", "CropBox") for v in [m.pdf_dict_gets(page, k)] if not m.pdf_is_null(v)}
    out = [fitz.Rect(q) for r in rects for q in _beyond(r, paper)]
    if not out:
        return True
    for r in out:
        big |= r
    m.pdf_dict_dels(page, "CropBox")
    m.pdf_dict_put_rect(page, m.pdf_new_name("MediaBox"), m.FzRect(*(big + (-9, -9, 9, 9))))

    def work(page):
        there = [r * page.transformation_matrix for r in out]
        ok = cut(page, there, desk)
        erase(page, there, None, notes=False, see=worn and worn.on(page))
        return ok
    try:
        return work(doc[n])
    finally:
        m.pdf_dict_dels(page, "MediaBox")
        for k, v in was.items():
            m.pdf_dict_puts(page, k, v)


def _beyond(r, paper):
    return [q for q in _rest(tuple(r), [tuple(paper)]) if min(q[2] - q[0], q[3] - q[1]) > .01]


def _masked(doc, n, masks):
    """Page appearance excluding areas to be covered. Characters straddling a covered area are erased whole, so a generous margin around is excluded too."""
    z, a = _shot(doc[n])
    a = a.copy()
    for r in masks.get(n, ()):
        r = r + (-24, -24, 24, 24)
        a[max(0, int(r.y0 * z)):max(0, int(r.y1 * z)), max(0, int(r.x0 * z)):max(0, int(r.x1 * z))] = 0
    return z, a
