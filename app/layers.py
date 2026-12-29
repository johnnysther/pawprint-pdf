"""Split a page into text, tables, photos and background so it can be converted to another file format. Shared by saving as Hangul and as Word."""
from dataclasses import dataclass

import pymupdf as fitz

from .blanks import _cells
from .slides import DPI, HURT, _apart, _packed, _shot, lift, lines_of, snapshot


@dataclass
class Layers:
    rect: fitz.Rect
    texts: list  # text that did not go into a table
    tables: list  # [(vertical boundaries, horizontal boundaries, [(rectangle, text, background color, column, row, end column, end row)])]. No rectangle means empty in the original
    photos: list  # [(number, rectangle, file contents, extension)]
    back: tuple  # (image, extension) with the remaining lines and shapes drawn. None if there are none

    @property
    def flat(self):
        """Whether the page has no editable text and is converted only as an image."""
        return not self.texts and not self.tables and bool(self.back or self.photos)


def _marks(vs):
    """Cell boundaries, with nearly identical positions merged into one."""
    out = []
    for v in sorted(vs):
        if not out or v - out[-1] > 2.5:
            out.append(v)
    return out


def _grid(boxes):
    """Fit cells to a grid. (vertical boundaries, horizontal boundaries, [(rectangle, column, row, end column, end row)]). Overlapping cells are dropped and empty
    spots filled without a rectangle. None if it cannot be made into a table."""
    xs, ys = _marks([v for b in boxes for v in (b.x0, b.x1)]), _marks([v for b in boxes for v in (b.y0, b.y1)])
    near = lambda vs, v: min(range(len(vs)), key=lambda i: abs(vs[i] - v))
    full, out = set(), []
    for b in sorted(boxes, key=abs):
        c0, c1, r0, r1 = near(xs, b.x0), near(xs, b.x1), near(ys, b.y0), near(ys, b.y1)
        on = {(r, c) for r in range(r0, r1) for c in range(c0, c1)}
        if on and not on & full:
            full |= on
            out.append((b, c0, r0, c1, r1))
    if len(out) < 2 or (len(xs) - 1) * (len(ys) - 1) > 5000:
        return None
    return xs, ys, out + [(None, c, r, c + 1, r + 1) for r in range(len(ys) - 1) for c in range(len(xs) - 1) if (r, c) not in full]


def lines(ps):
    """Gather the text in a cell into lines. Between pieces that were apart on one line, insert that much space."""
    out, rows = [], []
    for p in sorted(ps, key=lambda p: p[0]["o"].y):
        if rows and abs(rows[-1][0][0]["o"].y - p[0]["o"].y) < p[0]["size"] * .5:
            rows[-1].append(p)
        else:
            rows.append([p])
    for p, first in ((p, i == 0) for r in rows for i, p in enumerate(sorted(r, key=lambda p: p[0]["o"].x))):
        a = out[-1][-1] if out else None
        if not first:
            n = max(1, min(80, round((p[0]["r"].x0 - a["r"].x1) / (p[0]["size"] * .3))))
            wide = (p[0]["o"].x - a["r"].x1) / n
            out[-1] += [{**a, "c": " ", "o": fitz.Point(a["r"].x1 + wide * i, a["o"].y)} for i in range(n)] + p
        else:
            out.append(list(p))
    return out


def step(ps):
    """Line spacing inside a cell."""
    size = max((c["size"] for p in ps for c in p), default=10)
    return max(size, (ps[-1][0]["o"].y - ps[0][0]["o"].y) / (len(ps) - 1)) if len(ps) > 1 else size * 1.2


def side(ps, r):
    """Side of rectangle r where the text sits."""
    if not ps:
        return "CENTER"
    a, b = min(p[0]["r"].x0 for p in ps) - r.x0, r.x1 - max(p[-1]["r"].x1 for p in ps)
    mid = [abs((p[0]["r"].x0 + p[-1]["r"].x1 - r.x0 - r.x1) / 2) for p in ps]
    return "CENTER" if max(mid) < max(3, r.width * .03) and min(a, b) > 1 else "RIGHT" if b < a and max(p[-1]["r"].x1 for p in ps) - min(p[-1]["r"].x1 for p in ps) < 3 else "LEFT"


def _paint(shot, b, z):
    """Background color of a cell. Empty string if white. Looks at the color just inside the four corners, where characters do not reach."""
    d = min(3, b.width / 4, b.height / 4)
    got = [shot.getpixel((min(max(int(x * z), 0), shot.width - 1), min(max(int(y * z), 0), shot.height - 1))) for x in (b.x0 + d, b.x1 - d) for y in (b.y0 + d, b.y1 - d)]
    one = max(set(got), key=got.count)
    return "" if got.count(one) < 3 or min(one) > 250 else "#%02X%02X%02X" % one


def _plain(shot, box, cells, z):
    """Whether no table cell has an area of uneven color. If there is a photo or pattern, it is left in the background instead of becoming a Hangul table."""
    for b, *_ in cells:
        if b and b.width > 8 and b.height > 8:
            at = tuple(int(v * z) for v in (b.x0 + 2.5, b.y0 + 2.5, b.x1 - 2.5, b.y1 - 2.5))
            if at[2] > at[0] and at[3] > at[1] and any(hi - lo > 40 for lo, hi in shot.crop(at).getextrema()):
                return False
    return True


def split(doc, scans=()):
    """Split pages one by one. scans are the pages whose text is read from the picture. Each is detached separately so that removing images does not change other pages."""
    for i in range(len(doc)):
        try:
            with fitz.open() as one:
                one.insert_pdf(doc, from_page=i, to_page=i)
                page = read(one, one[0], i in scans)
        except HURT:  # insert a broken page as an image and carry on converting the remaining pages
            back, r = snapshot(doc, i)
            page = Layers(r, [], [], [], back)
        yield page


def read(one, page, scan=False):
    """A table with patterns or unusual borders in its cells is not converted to a table and stays in the background."""
    z = min(DPI / 72, 4000 / max(page.rect.width, page.rect.height))
    found = sorted(_cells(page), key=len, reverse=True)
    ps, bare = lift(page, lines_of(page), z, scan)
    used, taken, tables = [], set(), []
    for cells in found if ps else ():
        got = _grid([c[0] for c in cells if c[0].height < page.rect.height * .4])  # a border around the whole page content is not treated as a table
        if not got or got[0][-1] - got[0][0] < 20:
            continue
        xs, ys, at = got
        box = fitz.Rect(xs[0], ys[0], xs[-1], ys[-1])
        if any(abs(box & u) > 0 for u in used) or not _plain(bare, box, at, z):
            continue
        mid = lambda p: ((p[0]["r"].x0 + p[-1]["r"].x1) / 2, (p[0]["r"].y0 + p[0]["r"].y1) / 2)
        own, inside = [], [p for p in ps if p[0]["dir"] == (1, 0) and box.contains(mid(p))]
        for b, *place in at:
            on = [p for p in inside if b and id(p) not in taken and b.contains(mid(p))]
            taken |= {id(p) for p in on}
            own.append((b, on, _paint(bare, b, z) if b else "", *place))
        used.append(box)
        tables.append((xs, ys, own))
    photos = [] if scan else _apart(one, page, bare, z)
    back = _shot(page, z) if photos else bare
    for u in used:  # remove from the background the areas redrawn as tables
        back.paste((255, 255, 255), tuple(round(v * z) for v in (u.x0 - 1, u.y0 - 1, u.x1 + 1, u.y1 + 1)))
    return Layers(fitz.Rect(page.rect), [p for p in ps if id(p) not in taken], tables, photos, _packed(back))


def side_gaps(ps, b):
    """Side where the text sits inside cell b, and the (left, right) margins."""
    how = side(ps, b) if b else "LEFT"
    left = max(0, min(p[0]["r"].x0 for p in ps) - b.x0) if ps and b and how == "LEFT" else 0
    right = max(0, b.x1 - max(p[-1]["r"].x1 for p in ps)) if ps and b and how == "RIGHT" else 0
    return how, left, right
