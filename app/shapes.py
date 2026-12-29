"""Geometry of shapes drawn with the pen tool. Computed only here so the screen (ui/drawing.py) and saving (engine._put) use the same shapes.

Coordinates are in points with 0 at the top left of the page.
"""
import math
from dataclasses import replace

CLICKED = {"path", "curve", "poly", "cloudpoly"}  # Those drawn by clicking vertices one at a time
CLOSED = {"rect", "oval", "poly", "cloud", "cloudpoly", "area"}
K = .5522847498  # Distance to the control point when drawing a quarter ellipse as one curve


def joined(m):
    """Whether the shape is closed from end to start. Polylines and curves are closed when finished by clicking the first point again."""
    return m.kind in CLOSED or m.kind in ("path", "curve") and len(m.points) > 3 and tuple(m.points[0]) == tuple(m.points[-1])


def filled(m):
    """Whether the fill color is actually visible."""
    return bool(m.fill) and joined(m)


def corners(m):
    """The four corners of a rectangle drawn by dragging. Other shapes are the clicked points."""
    if m.kind not in ("rect", "oval", "cloud"):
        return [tuple(p) for p in m.points]
    (a, b), (c, d) = m.points[0], m.points[-1]
    x0, x1, y0, y1 = *sorted((a, c)), *sorted((b, d))
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def twice_area(ps):
    """Twice the polygon area. Positive if it runs clockwise on screen."""
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ps, [*ps[1:], ps[0]]))


def _cloud(ps, width):
    """Join outward-bulging arcs along each edge."""
    out, side, size = [("m", ps[0])], 1 if twice_area(ps) >= 0 else -1, max(9, width * 6)
    for a, b in zip(ps, [*ps[1:], ps[0]]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        long = math.hypot(dx, dy)
        if long < .01:
            continue
        n = max(1, round(long / size))
        up = .62 * side / n
        for i in range(n):
            p, q = ((a[0] + dx * t / n, a[1] + dy * t / n) for t in (i, i + 1))
            out.append(("c", (p[0] + dy * up, p[1] - dx * up), (q[0] + dy * up, q[1] - dx * up), b if i == n - 1 else q))
    return [*out, ("h",)]


def _curve(ps, ring):
    """A smooth curve through all clicked points. It bends according to the distance between points, so uneven points do not create loops."""
    ps = [p for i, p in enumerate(ps) if not i or math.dist(p, ps[i - 1]) > .01]
    n = len(ps)
    if n < 3 or ring and n < 4:
        return [("m", ps[0]), *(("l", p) for p in ps[1:])]
    way = [ps[-2], *ps, ps[1]] if ring else [ps[0], *ps, ps[-1]]

    def lean(i):
        """Direction in which the curve heads at point i."""
        a, p, b = way[i:i + 3]
        far = math.dist(a, p) + math.dist(p, b)
        return (b[0] - a[0]) / far, (b[1] - a[1]) / far
    out = [("m", ps[0])]
    for i, (p, q) in enumerate(zip(ps, ps[1:])):
        d, u, v = math.dist(p, q) / 3, lean(i), lean(i + 1)
        out.append(("c", (p[0] + u[0] * d, p[1] + u[1] * d), (q[0] - v[0] * d, q[1] - v[1] * d), q))
    return [*out, ("h",)] if ring else out


def _oval(x0, y0, x1, y1):
    x, y, a, b = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2 * K, (y1 - y0) / 2 * K
    return [("m", (x0, y)), ("c", (x0, y - b), (x - a, y0), (x, y0)), ("c", (x + a, y0), (x1, y - b), (x1, y)),
            ("c", (x1, y + b), (x + a, y1), (x, y1)), ("c", (x - a, y1), (x0, y + b), (x0, y)), ("h",)]


def steps(m):
    """Drawing order of the shape [("m", point), ("l", point), ("c", control, control, point), ("h",)]."""
    ps = corners(m)
    if m.kind == "oval":
        return _oval(*ps[0], *ps[2])
    if m.kind in ("cloud", "cloudpoly"):
        return _cloud(ps, m.width)
    if m.kind == "curve":
        return _curve(ps, joined(m))
    out = [("m", ps[0]), *(("l", p) for p in ps[1:])]
    if joined(m):
        return [*out, ("h",)]
    if m.kind == "arrow":
        from .engine import arrow_head
        p, q = arrow_head(ps[0], ps[-1], m.width)
        return [*out, ("m", p), ("l", ps[-1]), ("l", q)]
    if m.kind == "dim":  # Draw short lines at both ends to show from where to where
        n = 3 + m.width * 1.5
        for a, b in ((ps[0], ps[1]), (ps[-1], ps[-2])):
            d = math.dist(a, b) or 1
            x, y = (b[1] - a[1]) / d * n, (a[0] - b[0]) / d * n
            out += [("m", (a[0] - x, a[1] - y)), ("l", (a[0] + x, a[1] + y))]
    return out


def _bend(a, b, c, d, t):
    """The point t (0~1) along the curve with control points b and c."""
    return tuple(a[k] * (1 - t) ** 3 + 3 * b[k] * t * (1 - t) ** 2 + 3 * c[k] * t * t * (1 - t) + d[k] * t ** 3 for k in (0, 1))


def _peaks(a, b, c, d):
    """Points where the curve reaches farthest horizontally or vertically. Where the slope is 0."""
    out = []
    for k in (0, 1):
        p, q, r = b[k] - a[k], c[k] - b[k], d[k] - c[k]
        u, v = p - 2 * q + r, 2 * (q - p)  # u*t*t + v*t + p = 0
        root = v * v - 4 * u * p
        ts = [-p / v] if abs(u) < 1e-9 and v else [(-v + s * root ** .5) / (2 * u) for s in (1, -1)] if u and root >= 0 else []
        out += [_bend(a, b, c, d, t) for t in ts if 0 < t < 1]
    return out


def strands(m):
    """Lines actually drawn [[point]]. Curves are split so they differ from the real shape by no more than 0.1pt. Separate lines such as arrowheads and dimension end
ticks are split separately."""
    out = []
    for op, *ps in steps(m):
        if op == "m":
            out.append([ps[0]])
        elif op == "h":
            out[-1].append(out[-1][0])
        elif op == "l":
            out[-1].append(ps[0])
        else:
            a, (b, c, d) = out[-1][-1], ps
            far = max(math.hypot(p[0] - 2 * q[0] + r[0], p[1] - 2 * q[1] + r[1]) for p, q, r in ((a, b, c), (b, c, d)))
            n = max(2, math.ceil((far * 7.5) ** .5))
            out[-1] += [_bend(a, b, c, d, i / n) for i in range(1, n + 1)]
    return out


def bounds(m):
    """The rectangle occupied (left, top, right, bottom). Excludes line width and includes dimension text."""
    ps, at = [], None
    for op, *qs in steps(m):
        if op == "c":
            ps += _peaks(at, *qs)
        if qs:
            at = qs[-1]
            ps.append(at)
    if m.label:
        x, y, w, h = label_box(m)
        ps = [*ps, (x, y), (x + w, y + h)]
    xs, ys = zip(*ps)
    return min(xs), min(ys), max(xs), max(ys)


def inside(ps, x, y):
    """Whether a point is inside a polygon. Even for self-crossing shapes, every place the outline wraps at least once is inside, as when filling."""
    turns = 0
    for (ax, ay), (bx, by) in zip(ps, [*ps[1:], ps[0]]):
        if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
            turns += 1 if by > ay else -1
    return turns != 0


# ---------- Uncovered parts ----------
def uncovered(m, rects):
    """Images [Picture] keeping only the visible parts of a shape that a later cover rectangle in rects overlaps even slightly. [m] if not overlapped, an empty list if
nothing is visible.
    It is drawn exactly as when saving and then the rectangles are cut out, so there is no need to compute each shape separately."""
    import io
    from PIL import Image
    from .engine import Picture, fitz, opened, render
    k = m.width / 2 + 1
    x0, y0, x1, y1 = bounds(m)
    x0, y0, w, h = x0 - k, y0 - k, x1 - x0 + 2 * k, y1 - y0 + 2 * k
    if not any(r.x0 < x0 + w and r.x1 > x0 and r.y0 < y0 + h and r.y1 > y0 for r in rects):
        return [m]
    z = min(4, (4_000_000 / (w * h)) ** .5)
    with fitz.open() as d:
        d.new_page(width=max(w, 1), height=max(h, 1))
        with opened(render(d.tobytes(), [replace(m, page=0, group="", points=[(x - x0, y - y0) for x, y in m.points])])) as q:
            im = Image.open(io.BytesIO(q[0].get_pixmap(matrix=fitz.Matrix(z, z), alpha=True).tobytes("png"))).convert("RGBA")
    cut = False
    for r in rects:
        at = tuple(max(0, min(v, top)) for v, top in zip((math.floor((r.x0 - x0) * z), math.floor((r.y0 - y0) * z), math.ceil((r.x1 - x0) * z), math.ceil((r.y1 - y0) * z)), im.size * 2))
        if at[0] < at[2] and at[1] < at[3] and im.crop(at).getchannel("A").getbbox():
            cut = True
            im.paste((0, 0, 0, 0), at)
    box = im.getchannel("A").getbbox()
    if not cut or not box:
        return [] if cut else [m]
    out = io.BytesIO()
    im.crop(box).save(out, "PNG", compress_level=1)
    return [Picture(m.page, x0 + box[0] / z, y0 + box[1] / z, (box[2] - box[0]) / z, (box[3] - box[1]) / z, out.getvalue(), burnt=True)]


def _middle(ps):
    """Centroid of a polygon. If it is concave and the center is outside, move to the middle of the widest inside span at the center's height."""
    k = twice_area(ps)
    if abs(k) < 1e-6:
        return sum(p[0] for p in ps) / len(ps), sum(p[1] for p in ps) / len(ps)
    pairs = [(a, b, a[0] * b[1] - b[0] * a[1]) for a, b in zip(ps, [*ps[1:], ps[0]])]
    x, y = (sum((a[i] + b[i]) * c for a, b, c in pairs) / (3 * k) for i in (0, 1))
    if not inside(ps, x, y):
        cuts = sorted((b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) + a[0] for a, b, _ in pairs if (a[1] > y) != (b[1] > y))
        x = max(((b - a, (a + b) / 2) for a, b in zip(cuts[::2], cuts[1::2])), default=(0, x))[1]
    return x, y


def _label_size(m):
    from . import fonts
    from .engine import LINE, Text
    ls, key = m.label.split("\n"), fonts.by_menu(Text.font, False)
    return max(fonts.width(s, *key) for s in ls) * m.size, len(ls) * m.size * LINE


def label_box(m):
    """The rectangle (left, top, width, height) where dimension text goes. The position set when measuring (spot) follows the line, so covered text does not come out of
the cover even when moved or pasted."""
    w, h = _label_size(m)
    x, y = m.spot or place(m)
    return m.points[0][0] + x - w / 2, m.points[0][1] + y - h / 2, w, h


def place(m, room=(math.inf, math.inf)):
    """Where to put dimension text: (horizontal, vertical) from the first point to the text center. Length goes beside the longest line and area in the middle of the
shape, staying within the page of size room."""
    w, h = _label_size(m)
    ps = [tuple(p) for p in m.points]
    if m.kind == "area":
        at = _middle(ps)
    else:
        a, b = max(zip(ps, ps[1:]), key=lambda s: math.dist(*s))
        d = math.dist(a, b) or 1
        nx, ny = (b[1] - a[1]) / d, (a[0] - b[0]) / d
        if ny > 1e-9 or abs(ny) <= 1e-9 and nx < 0:  # Put it above, or to the right for a vertical line
            nx, ny = -nx, -ny
        x, y = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
        off = w / 2 * abs(nx) + h / 2 * abs(ny) + m.width / 2 + 2
        ways = [(x + nx * off * k, y + ny * off * k) for k in (1, -1)]
        at = next((q for q in ways if all(n / 2 - 1e-6 <= v <= top - n / 2 + 1e-6 for v, n, top in zip(q, (w, h), room))), ways[0])  # If it goes off the page, put it on the opposite side
    at = [max(n / 2, min(v, top - n / 2)) for v, n, top in zip(at, (w, h), room)]
    return at[0] - ps[0][0], at[1] - ps[0][1]


def spread(items):
    """List with the dimension split into lines and text. When saving, lines and text are inserted and covered like everything else."""
    from .engine import Ink, Text
    if not any(isinstance(i, Ink) and i.label for i in items):  # Covers have labels too
        return items
    out = []
    for i in items:
        if isinstance(i, Ink) and i.label:
            x, y, *_ = label_box(i)
            out += [replace(i, label=""), Text(i.page, x, y, i.label, size=i.size, color=i.color)]
        else:
            out.append(i)
    return out


def put(shape, m):
    """Draw the shape on the engine's Shape. The caller sets color and width."""
    at = None
    for op, *ps in steps(m):
        if op == "l":
            shape.draw_polyline([at, ps[0]])
        elif op == "c":
            shape.draw_bezier(at, *ps)
        at = ps[-1] if ps else at
