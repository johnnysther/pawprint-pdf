"""Highlighter strokes that meet. A stroke drawn back over an earlier one clears what it passes, and one drawn over it again does not get darker. Imported when used."""
import dataclasses
import re

import pymupdf as fitz

from .engine import Ink, contents, opened, part_contents, stream

SAME = .35  # Share of the width by which two strokes on one line may differ in height
_TOKEN = re.compile(rb"\((?:[^()\\]|\\.)*\)|<<|>>|<[0-9A-Fa-f\s]*>|/[^\s()<>\[\]{}/%]*|%[^\r\n]*|[\[\]{}]|[^\s()<>\[\]{}/%]+", re.S)
MOST = 4_000_000  # Longest page content that is searched for saved strokes


def flat(i):
    """Whether it is a highlighter stroke lying straight along a line of text."""
    return isinstance(i, Ink) and i.marker and not i.kind and not i.group and len(i.points) == 2 and abs(i.points[0][1] - i.points[1][1]) < .5


def _ends(i):
    return sorted((i.points[0][0], i.points[1][0]))


def _way(i):
    return 1 if i.points[1][0] >= i.points[0][0] else -1


def _level(i, m):
    """Whether two strokes lie on the same line of text."""
    return abs(i.points[0][1] - m.points[0][1]) <= SAME * max(i.width, m.width)


def _under(i, m):
    """Whether stroke m passes over i: on the same page, at its height and with some length in common."""
    if i is m or not flat(i) or i.page != m.page:
        return False
    (a, b), (c, d), r = _ends(i), _ends(m), i.width / 2
    return abs(i.points[0][1] - m.points[0][1]) <= r and c < b + r and d > a - r


def rubbed(items, m):
    """The strokes that m clears: drawn the other way, and m starts on them or mostly covers them. Empty when m is a new stroke."""
    if not flat(m) or m.points[0][0] == m.points[1][0]:
        return []
    x, (c, d), out = m.points[0][0], _ends(m), []
    for i in items:
        if _under(i, m) and _way(i) != _way(m):
            (a, b), r = _ends(i), i.width / 2
            if a - r - 3 <= x <= b + r + 3 or min(b + r, d) - max(a - r, c) >= (d - c) / 2:
                out.append(i)
    return out


def without(i, a, b):
    """What is left of stroke i when nothing of it may show between a and b."""
    (p, q), r, y, out = _ends(i), i.width / 2, i.points[0][1], []
    for u, v in ((p, min(q, a - r)), (max(p, b + r), q)):
        if v - u > 1:
            ps = [(u, y), (v, y)]
            out.append(dataclasses.replace(i, points=ps if _way(i) > 0 else ps[::-1]))
    return out if p < b + r and q > a - r else [i]


def _replace(items, old, new):
    return [x for i in items for x in (new if i is old else [i])]


def draw(items, m):
    """The items after stroke m is drawn. Items that do not change stay the same objects."""
    items = list(items)
    if not flat(m):
        return [*items, m]
    c, d = _ends(m)
    if gone := rubbed(items, m):
        for i in gone:
            (a, b), r = _ends(i), i.width / 2
            c0, d0 = (c, b + r) if c > a and m.points[0][0] >= b - r and _way(m) < 0 else (a - r, d) if d < b and m.points[0][0] <= a + r and _way(m) > 0 else (c, d)  # Started at its end, so the end goes too
            items = _replace(items, i, without(i, c0, d0))
            for o in [o for o in items if _under(o, m) and _level(o, i)]:  # Others lying on it, drawn before strokes were put together
                items = _replace(items, o, without(o, c0, d0))
        return items
    at = None
    for i in [i for i in items if _under(i, m)]:
        if not _level(i, m):
            continue  # It lies on the edge of the line above or below
        if i.color == m.color and i.width / m.width < 1.3 and m.width / i.width < 1.3:
            (a, b), y = _ends(i), i.points[0][1]
            ps = [(min(a, c), y), (max(b, d), y)]
            m = dataclasses.replace(i, points=ps if _way(i) > 0 else ps[::-1])
            k = next(k for k, x in enumerate(items) if x is i)
            at = k if at is None else min(at, k)  # It keeps its place among the rest, so it does not rise above covers
            (c, d), items = _ends(m), _replace(items, i, [])
        else:  # Another colour or a much wider pen takes the place of what was there
            items = _replace(items, i, without(i, c - m.width / 2, d + m.width / 2))
    items.insert(len(items) if at is None else at, m)
    return items


def again(items, ms):
    """Strokes ms turned so that they clear, if every one of them already lies under a stroke of the same colour. None otherwise."""
    out = []
    for m in ms:
        (c, d), r = _ends(m), m.width / 2
        on = next((i for i in items if _under(i, m) and i.color == m.color and _ends(i)[0] <= c + r / 2 and _ends(i)[1] >= d - r / 2), None)
        if not on:
            return None
        ps = sorted([(c - r, m.points[0][1]), (d + r, m.points[0][1])], reverse=_way(on) > 0)
        out.append(dataclasses.replace(m, points=ps))
    return out


def written(page):
    """[(stroke, [(object number, start, end)])] of the strokes this program saved into the page, and where their path is in the content. Coordinates and widths are
    those of the page as seen, whatever was done to the page since."""
    doc, xs = page.parent, contents(page)
    raws = {x: stream(doc, x) for x in dict.fromkeys(xs)}
    if len(raws) != len(xs) or not any(b"/fitzca3535" in r for r in raws.values()) or sum(map(len, raws.values())) > MOST:
        return []
    out, base, saved = [], page.transformation_matrix * page.rotation_matrix, []
    now = [fitz.Matrix(1, 1), 1., (0., 0., 0.), b""]  # Matrix, line width, line colour, transparency setting
    args, path, spans, start = [], [], [], None
    for x in xs:
        raw, skip = raws[x], 0
        for t in _TOKEN.finditer(raw):
            w = t[0]
            if t.start() < skip or w[:1] == b"%":
                continue
            if w[:1] in b"/(<[]>{}" or w[:1] in b"0123456789+-.":
                start = start or (x, t.start())
                args.append(w)
                continue
            at, start = start or (x, t.start()), None
            try:
                if w == b"q":
                    saved.append(list(now))
                elif w == b"Q":
                    now = saved.pop() if saved else now
                elif w == b"cm":
                    now[0] = fitz.Matrix(*map(float, args[-6:])) * now[0]
                elif w == b"w":
                    now[1] = float(args[-1])
                elif w == b"RG":
                    now[2] = tuple(map(float, args[-3:]))
                elif w == b"gs":
                    now[3] = args[-1]
                elif w in (b"G", b"K", b"SC", b"SCN", b"CS"):
                    now[2] = None
                elif w == b"BI":
                    end = re.compile(rb"\sEI(?=\s|$)").search(raw, t.end())
                    skip = end.end() if end else len(raw)
                elif w in (b"m", b"l", b"c", b"v", b"y", b"re", b"h", b"W", b"W*", b"n", b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*", b"S", b"s", b"sh"):
                    if w == b"m":
                        path.append(tuple(map(float, args[-2:])))
                        spans.append((*at, t.end()) if at[0] == x else None)
                    elif w == b"l" and len(path) == 1:
                        path.append(tuple(map(float, args[-2:])))
                        spans.append((*at, t.end()) if at[0] == x else None)
                    elif w == b"S":
                        if len(path) == 2 and None not in path and None not in spans and now[3] == b"/fitzca3535" and now[2]:
                            m, k = now[0], abs(now[0].a * now[0].d - now[0].b * now[0].c) ** .5
                            a, b = (fitz.Point(p) * m * base for p in path)
                            if now[1] * k >= 1:
                                color = "#" + "".join(f"{round(min(1, max(0, c)) * 255):02x}" for c in now[2])
                                out.append((Ink(page.number, [(a.x, a.y), (b.x, b.y)], color, now[1] * k, True), [*spans, (x, t.start(), t.end())]))
                        path, spans = [], []
                    elif w in (b"l", b"c", b"v", b"y", b"re", b"h", b"W", b"W*"):
                        path.append(None)
                    else:
                        path, spans = [], []
            except (ValueError, TypeError):
                path, spans = [None], []
            args = []
        start = None
    return out


def lifted(data, n, gone):
    """The document without the strokes gone, each given as its [(object number, start, end)], on page n."""
    with opened(data) as d:
        take_out(d, n, gone)
        return d.tobytes()


def take_out(d, n, gone):
    by = {}
    for spans in gone:
        for x, a, b in spans:
            by.setdefault(x, []).append((a, b))
    page = d.page_xref(n)
    for x, cuts in by.items():
        raw = stream(d, x)
        for a, b in sorted(cuts, reverse=True):
            raw = raw[:a] + b" " + raw[b:]
        part_contents(d, page)
        y = d.get_new_xref()  # Another page may share the content
        d.update_object(y, "<<>>")
        d.update_stream(y, raw)
        kind, v = d.xref_get_key(page, "Contents")
        d.xref_set_key(page, "Contents", re.sub(rf"(?<!\d){x} 0 R", f"{y} 0 R", v))
