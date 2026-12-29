"""Calculations for measuring lengths and areas on drawings, and finding the vertices of lines drawn on them.

The page scale (UserUnit) is resolved when a document is opened, so 1 point on screen is always 1/72 inch of paper. The drawing scale is how many mm in reality 1 mm
of paper is.
"""
import math
import re
import time

from . import lang

MM = 72 / 25.4
PYEONG = 121 / 400  # number of pyeong in 1 ㎡
METRIC = {"m": (1000, 3), "cm": (10, 1), "mm": (1, 0)}  # mm per unit and number of decimal places to write
UNITS = METRIC | {"ft": (304.8, 2), "in": (25.4, 2)}
SCALES = (1, 10, 20, 50, 100, 200, 500, 1000)
MOST, SECONDS = 200_000, 4  # stop searching after finding this many vertices or taking this long
CELL = 24  # size of the grid cells that vertices are bucketed into (pt)


def scale_text(v):
    """Text writing the scale like '1:100'. A scale set by two points is written with decimals."""
    def short(x):
        return f"{x:,.2f}".rstrip("0").rstrip(".").replace(",", "") if x >= 10 else f"{x:.4g}"
    return f"1:{short(v)}" if v >= 1 else f"{short(1 / v)}:1"


def read_scale(s):
    """Scale read from '1:100', '1/100' or '100'. None if it cannot be read."""
    m = re.fullmatch(r"(?:([\d.,]+)\s*[:/])?\s*([\d.,]+)", s.strip())
    try:
        a, b = (float((x or "1").replace(",", "")) for x in m.groups())
        v = b / a
    except (AttributeError, ValueError, ZeroDivisionError):
        return None
    return v if 1e-4 <= v <= 1e7 else None


def length(ps, scale, ring=False):
    """Actual length (mm) along the joined points. With ring, the length from the end back to the start is added."""
    ps = [*ps, ps[0]] if ring else ps
    return sum(math.dist(a, b) for a, b in zip(ps, ps[1:])) / MM * scale


def area(ps, scale):
    """Actual area of a polygon (㎡)."""
    from .shapes import twice_area
    return abs(twice_area(ps)) / 2 * (scale / MM / 1000) ** 2


def _wrapped(ps):
    """Area (square pt) of the region the polygon encloses at least once. Slices horizontally at the height of every vertex and line intersection and adds up."""
    es = [(a, b) if a[1] < b[1] else (b, a) for a, b in zip(ps, [*ps[1:], ps[0]]) if a[1] != b[1]]
    way = [1 if a[1] < b[1] else -1 for a, b in zip(ps, [*ps[1:], ps[0]]) if a[1] != b[1]]
    ys = {p[1] for p in ps}
    for i, ((ax, ay), (bx, by)) in enumerate(es):
        for (cx, cy), (dx, dy) in es[i + 1:]:
            k = (bx - ax) * (dy - cy) - (by - ay) * (dx - cx)
            if abs(k) > 1e-12:
                t = ((cx - ax) * (dy - cy) - (cy - ay) * (dx - cx)) / k
                if 0 < t < 1 and cy <= ay + (by - ay) * t <= dy:
                    ys.add(ay + (by - ay) * t)
    ys, out = sorted(ys), 0
    for lo, hi in zip(ys, ys[1:]):
        y, turns = (lo + hi) / 2, 0
        cuts = sorted((a[0] + (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]), w) for (a, b), w in zip(es, way) if a[1] < y < b[1])
        for (x, w), (to, _) in zip(cuts, cuts[1:]):
            turns += w
            out += (to - x) * (hi - lo) if turns else 0
    return out


def crossing(ps):
    """Whether the polygon's edges cross each other. If they cross, one side is subtracted or added twice and the area changes. Also finds crossings at vertices, and
    does not count mere touching."""
    from .shapes import twice_area
    real = _wrapped(ps)
    return abs(abs(twice_area(ps)) / 2 - real) > max(1e-6, real * 1e-6)


def length_text(mm, unit):
    size, n = UNITS[unit]
    return f"{mm / size:,.{n}f} {unit}"


def units():
    """Names of the units offered, the usual one first."""
    return ["ft", "in", *METRIC] if lang.inches() else list(METRIC)


def area_text(m2):
    def short(x):
        return f"{x:,.2f}" if x >= 1 or not x else f"{x:.3g}" if x >= 1e-4 else f"{x:.6f}"
    if not lang.korean():
        both = f"{short(m2)} m²", f"{short(m2 / .3048 ** 2)} ft²"
        return both[::-1] if lang.inches() else both
    return f"{short(m2)} ㎡", f"{short(m2 * PYEONG)}평"


def label(kind, ps, scale, unit):
    """Dimension to write on the drawing."""
    if kind != "area":
        return length_text(length(ps, scale), unit)
    around = f"둘레 {length_text(length(ps, scale, True), unit)}"
    if crossing(ps):
        return around
    m2, pyeong = area_text(area(ps, scale))
    return f"{m2} ({pyeong})\n{around}"


def report(kind, ps, scale):
    """Results to show in the task panel [(name, value)]. Values are written in every unit."""
    long = "\n".join(length_text(length(ps, scale, kind == "area"), u) for u in units())
    if kind != "area":
        return [("길이", long)]
    return [("넓이", "선이 서로 교차해 넓이를 계산할 수 없습니다." if crossing(ps) else "\n".join(area_text(area(ps, scale)))), ("둘레", long)]


# ---------- Vertices in the drawing ----------
_PIECE = re.compile(rb"\((?:\\.|[^\\()])*\)|%[^\r\n]*|<[0-9A-Fa-f\s]*>|/([^\s()<>\[\]{}/%]*)|([-+]?(?:\d+\.?\d*|\.\d+))(?![^\s()<>\[\]{}/%])|([A-Za-z*'\"]+)|.", re.S)


def _times(a, b):
    """Transform that does a and then b."""
    return (a[0] * b[0] + a[1] * b[2], a[0] * b[1] + a[1] * b[3], a[2] * b[0] + a[3] * b[2], a[2] * b[1] + a[3] * b[3],
            a[4] * b[0] + a[5] * b[2] + b[4], a[4] * b[1] + a[5] * b[3] + b[5])


_STROKES = {b"S", b"s", b"B", b"B*", b"b", b"b*"}


def corners(raw, move, forms=None, who=0, until=None, out=None, deep=0, wide=1):
    """Points where lines bend or end in the content stream {point: line width}. move is the transform to screen coordinates and forms is {(caller, name): (number,
    content, transform)}.
    Includes ones that are invisible because they are clipped or on a layer turned off. Check with seen_corner that a point is visible on screen before snapping to
    it."""
    out, until = {} if out is None else out, until or time.monotonic() + SECONDS
    nums, name, kept, ends = [], None, [], []  # wide is the line width
    to = lambda x, y: (round(move[0] * x + move[2] * y + move[4], 3), round(move[1] * x + move[3] * y + move[5], 3))

    def keep(op):
        w = wide * abs(move[0] * move[3] - move[1] * move[2]) ** .5 if op in _STROKES else 0
        for p in ends:
            if w >= out.get(p, 0):
                out[p] = w
    for n, t in enumerate(_PIECE.finditer(raw)):
        if t[2]:
            nums.append(float(t[2]))
            continue
        if t[1] is not None:
            name = t[1]
            continue
        op = t[3]
        if not op:
            continue
        if n % 4096 < 8 and (time.monotonic() > until or len(out) + len(ends) > MOST):  # some documents draw the whole drawing in one go, so include what has been collected so far
            break
        if op == b"q":
            kept.append((move, wide))
        elif op == b"Q":
            move, wide = kept.pop() if kept else (move, wide)
        elif op == b"w" and nums:
            wide = nums[-1]
        elif op == b"cm" and len(nums) >= 6:
            move = _times(nums[-6:], move)
        elif op in (b"m", b"l", b"c", b"v", b"y") and len(nums) >= 2:
            ends.append(to(*nums[-2:]))
        elif op == b"re" and len(nums) >= 4:
            x, y, w, h = nums[-4:]
            ends += [to(x, y), to(x + w, y), to(x, y + h), to(x + w, y + h)]
        elif op in _STROKES or op in (b"f", b"F", b"f*"):
            keep(op)
            ends = []
        elif op == b"n":  # lines used only for clipping
            ends = []
        elif op == b"Do" and forms and deep < 5 and (who, name) in forms:
            x, body, m = forms[who, name]
            corners(body, _times(m, move), forms, x, until, out, deep + 1, wide)
        nums = []
    keep(b"S")
    return out


def _upright(p):
    """Transform from page content coordinates to screen coordinates. The engine's transformation_matrix misses the crop box position on rotated pages."""
    from .engine import fitz
    m, box, to = fitz.mupdf, fitz.mupdf.FzRect(), fitz.mupdf.FzMatrix()
    m.pdf_page_transform(m.pdf_page_from_fz_page(p.this), box, to)
    return to.a, to.b, to.c, to.d, to.e, to.f


def vertices(data, n, lock):
    """Vertices of lines drawn on page n of data, bucketed by cell {(cell, cell): [(point, line width)]}, and the page's display list used to redraw their
    surroundings. The engine is used only while reading, and lock is released during computation so the screen does not freeze."""
    import numpy  # noqa: F401  # used in seen_corner. Loaded here in advance so the screen does not freeze
    from .engine import _nums, _value, opened
    with lock, opened(data) as d:
        p = d[n]
        w, h, raw, move = p.rect.width, p.rect.height, p.read_contents(), _upright(p)
        forms = {}
        for x, name, who, _ in p.get_xobjects():
            m = tuple(_nums(_value(d, x, "Matrix")))
            forms[who, name.encode("utf-8", "surrogateescape")] = x, d.xref_stream(x) or b"", m if len(m) == 6 else (1, 0, 0, 1, 0, 0)
        look = p.get_displaylist()
    out = {}
    for (x, y), wide in corners(raw, move, forms).items():
        if -.05 <= x <= w + .05 and -.05 <= y <= h + .05:
            out.setdefault((int(x // CELL), int(y // CELL)), []).append(((x, y), wide))
    return out, look


def around(cells, x, y, far):
    """[(vertex, line width)] within far of (x, y)."""
    k = range(-math.ceil(far / CELL), math.ceil(far / CELL) + 1)
    i, j = int(x // CELL), int(y // CELL)
    return [p for a in k for b in k for p in cells.get((i + a, j + b), ()) if math.dist(p[0], (x, y)) <= far]


REACH = 7  # distance around a point that seen_corner looks at (pixels)
SIDE = 2 * REACH + 5  # size of the area redrawn around a vertex (pixels)


def close_up(wide):
    """Zoom (pixels per 1pt) for redrawing around a vertex of a line of width wide. It is unrelated to the screen zoom. Thick lines are scaled down so the shape of
    the end can be taken in at a glance."""
    return 3 / max(1, wide)


def seen_corner(a):
    """Whether a line end, bend or junction is visible at the center of the rendering a (height x width x color, side SIDE) with the vertex in the middle.
    Not if the spot is empty or a line just passes straight through. An invisible line overlapping a visible one is screened out too. Told by whether the color
    changes in only one direction or in several."""
    import numpy as np
    p = a[2:-2, 2:-2]
    for _ in range(2):  # blur so that the stair steps of slanted lines do not look like corners
        p = (p[:-2] + 2 * p[1:-1] + p[2:]) / 4
        p = (p[:, :-2] + 2 * p[:, 1:-1] + p[:, 2:]) / 4
    gx, gy = (p[1:-1, 2:] - p[1:-1, :-2]) / 2, (p[2:, 1:-1] - p[:-2, 1:-1]) / 2
    r = np.arange(len(gx)) - len(gx) // 2
    w = np.exp(-(r[:, None] ** 2 + r[None, :] ** 2) / 4.5)[..., None]
    xx, xy, yy = float((w * gx * gx).sum()), float((w * gx * gy).sum()), float((w * gy * gy).sum())
    mid, off = (xx + yy) / 2, math.hypot((xx - yy) / 2, xy)
    return mid + off > 10 and mid - off > .05 * (mid + off)
