"""Decide whether to keep or erase characters that straddle a crop boundary.

A character's rectangle includes line spacing, so it is larger than the actual shape. Going by the rectangle alone leaves characters in the file that are not visible
on screen at all, so take each glyph outline from the font and measure how much of it falls inside the kept area.
"""
from __future__ import annotations

import math

from .engine import fitz
from .lines import _at, _box, _clip

LEAST = .2  # a character showing less than this much of its shape cannot be recognized, so it is not kept as a character
_WAYS = "fill_text", "stroke_text", "clip_text", "clip_stroke_text", "ignore_text"


class _Pen(fitz.mupdf.FzPathWalker2):
    """Convert a glyph outline to polygons."""

    def __init__(self):
        super().__init__()
        self.rings = []
        for k in ("moveto", "lineto", "curveto"):
            getattr(self, f"use_virtual_{k}")()

    def moveto(self, ctx, x, y):
        self.rings.append([(x, y)])

    def lineto(self, ctx, x, y):
        self.rings[-1].append((x, y))

    def curveto(self, ctx, *v):
        g = self.rings[-1][-1], v[:2], v[2:4], v[4:]
        self.rings[-1] += [_at(g, k / 8) for k in range(1, 9)]


def _area(ps):
    return sum(p[0] * q[1] - q[0] * p[1] for p, q in zip(ps, ps[1:] + ps[:1])) / 2


def _apart(a, b):
    """Whether rectangles a and b are apart."""
    return a[0] >= b[2] or b[0] >= a[2] or a[1] >= b[3] or b[1] >= a[3]


def _within(a, b):
    """Whether rectangle a lies entirely inside b."""
    return b[0] <= a[0] and b[1] <= a[1] and a[2] <= b[2] and a[3] <= b[3]


def _share(rings, see):
    """Fraction of the polygons' area, height and width that falls inside rectangle see. The smallest of the three. Some have a large area yet are unrecognizable, as
    when only the top bar of a T shows. Inner holes wind the opposite way and are subtracted from the area."""
    whole = abs(sum(map(_area, rings)))
    if whole < 1e-9:
        return None
    box = _box([p for r in rings for p in r])
    sides = [max(0, min(box[k + 2], see[k + 2]) - max(box[k], see[k])) / (box[k + 2] - box[k]) for k in (0, 1)]
    return min(*sides, abs(sum(_area(q) for r in rings for q in [_clip(r, see)] if q)) / whole)


class _Glyphs(fitz.mupdf.FzDevice2):
    """While drawing the page, collect (position, visible fraction, outline rectangle) of characters near the boundary of rectangle see."""

    def __init__(self, see):
        super().__init__()
        self.see, self.out = see, {}
        for k in _WAYS:
            getattr(self, f"use_virtual_{k}")()

    def _take(self, text, ctm, wide=0):
        m, see = fitz.mupdf, self.see
        span, ctm = text.head, m.FzMatrix(ctm)
        wide *= math.sqrt(abs(ctm.a * ctm.d - ctm.b * ctm.c)) / 2
        while span:
            s = m.FzTextSpan(span)
            font, at = s.font(), m.fz_concat(s.trm(), ctm)
            size = 2 * max(math.hypot(at.a, at.b), math.hypot(at.c, at.d))
            for i in range(s.m_internal.len):
                it = s.items(i)
                x, y = it.x * ctm.a + it.y * ctm.c + ctm.e, it.x * ctm.b + it.y * ctm.d + ctm.f
                deep = min(x - see[0], see[2] - x, y - see[1], see[3] - y)  # distance inward from the boundary. Negative if outside
                if it.gid < 0 or not -size < deep < size:
                    continue
                at.e, at.f = x, y
                box = m.fz_bound_glyph(font, it.gid, at)  # some fonts are larger than the actual shape
                box = box.x0, box.y0, box.x1, box.y1
                if _apart(box, see) or _within(box, see):
                    share = 1 - _apart(box, see)
                else:
                    rings, shape = [[(box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3])]], m.fz_outline_glyph(font, it.gid, at)
                    if shape.m_internal:  # the font has an outline
                        pen = _Pen()
                        m.fz_walk_path(shape, pen, pen.m_internal)
                        rings = pen.rings
                        box = _box([p for r in rings for p in r] or [(x, y)])
                    share = _share(rings, see)
                self.out.setdefault((int(x), int(y)), []).append((x, y, share, (box[0] - wide, box[1] - wide, box[2] + wide, box[3] + wide)))
            span = span.next

    def fill_text(self, ctx, text, ctm, *_):
        self._take(text, ctm)

    clip_text = ignore_text = fill_text

    def stroke_text(self, ctx, text, stroke, ctm, *_):
        self._take(text, ctm, stroke.linewidth)

    clip_stroke_text = stroke_text


class Edge:
    """Characters straddling the boundary when a page is cropped to rectangle see. Erases characters showing less than least of their shape."""

    def __init__(self, page, see, least=LEAST):
        self.page, self.see, self.least, self.shapes = page, tuple(see), least, None

    def _near(self, o):
        """Character drawn starting at position o. Reading fonts takes time, so read only when there are characters near the boundary."""
        if self.shapes is None:
            m, dev = fitz.mupdf, _Glyphs(self.see)
            m.fz_run_page(self.page.this, dev, m.FzMatrix(), m.FzCookie())
            m.fz_close_device(dev)
            self.shapes = dev.out
        return [g for i in (-1, 0, 1) for j in (-1, 0, 1) for g in self.shapes.get((int(o[0]) + i, int(o[1]) + j), ()) if abs(g[0] - o[0]) + abs(g[1] - o[1]) < .2]

    def lost(self, r, o):
        """Whether cropping would erase this character. r is the character's rectangle and o the position where drawing it starts."""
        x0, y0, x1, y1 = r
        w, h = x1 - x0, y1 - y0
        big = x0 - w, y0 - h, x1 + w, y1 + h  # some characters are drawn outside the rectangle because the height written in the font is wrong
        if _within(big, self.see) or _apart(big, self.see):
            return _apart(big, self.see)
        got = [g[2] for g in self._near(o) if g[2] is not None]
        if not got:  # a space, or a character with unknown outline. The top and bottom of the rectangle are usually empty
            x0, y0, x1, y1 = x0 + w * .1, y0 + h * .2, x1 - w * .1, y1 - h * .2
            got = [_share([[(x0, y0), (x1, y0), (x1, y1), (x0, y1)]], self.see) or 0]
        return max(got) < self.least

    def settle(self):
        """Call before modifying the page. If there were no characters near the boundary, nothing more is read."""
        self.shapes, self.page = self.shapes or {}, None

    def slivers(self):
        """Rectangles of the parts where characters to be erased were slightly visible. Joined into one per line."""
        out, see = [], fitz.Rect(self.see)
        for x, y, share, box in (g for gs in self.shapes.values() for g in gs):
            if (share or 0) < self.least and not _apart(box, see):
                r = fitz.Rect(box) + (-.5, -.5, .5, .5)
                for q in [q for q in out if (q + (-9, 0, 9, 0)).intersects(r)]:
                    out.remove(q)
                    r |= q
                out.append(r)
        return [r & see for r in out]
