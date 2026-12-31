"""Finds the tables on a page from the pieces read by pageink: where the rules are, which cells they make and which cells are merged. Rules may be lines, thin filled
bars, borders of boxes or edges of colored areas, may be broken into parts or doubled, and the outer ones may be missing."""
from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass, field

NEAR = 2.7  # Positions closer than this (pt) are one rule
THIN = 3.2  # A filled bar up to this thick is a rule
MOST = 4000  # More rules than this is a drawing, not a table


@dataclass
class Bar:
    """A straight piece of rule. With flat, it runs from a to b at height at; otherwise it stands at x = at from a down to b."""
    flat: bool
    at: float
    a: float
    b: float
    piece: int
    sub: int
    soft: bool = False  # Edge of a colored area, not a drawn line


@dataclass
class Cell:
    r0: int
    c0: int
    r1: int
    c1: int


@dataclass
class Table:
    xs: list
    ys: list
    cells: list
    guessed: bool = False  # Whether columns were told from the gaps in the text because there are no upright rules
    grid: list = field(default_factory=list)  # Number of the cell at each row and column

    def __post_init__(self):
        self.grid = [[0] * (len(self.xs) - 1) for _ in self.ys[1:]]
        for k, c in enumerate(self.cells):
            for r in range(c.r0, c.r1):
                for q in range(c.c0, c.c1):
                    self.grid[r][q] = k

    @property
    def rows(self):
        return len(self.ys) - 1

    @property
    def cols(self):
        return len(self.xs) - 1

    @property
    def box(self):
        return self.xs[0], self.ys[0], self.xs[-1], self.ys[-1]

    def rect(self, k):
        c = self.cells[k]
        return self.xs[c.c0], self.ys[c.r0], self.xs[c.c1], self.ys[c.r1]

    def place(self, x, y):
        """(row, column) at the point, or None outside the table."""
        if not (self.xs[0] <= x <= self.xs[-1] and self.ys[0] <= y <= self.ys[-1]):
            return None
        return min(self.rows, bisect_right(self.ys, y)) - 1, min(self.cols, bisect_right(self.xs, x)) - 1

    def at(self, x, y):
        """Number of the cell at the point, or None outside the table."""
        got = self.place(x, y)
        return None if got is None else self.grid[got[0]][got[1]]


def white(fill):
    s = fill.split(b"\n")[-1].split()
    return bool(s) and (s[-1] in (b"g", b"rg", b"sc", b"scn") and s[:-1] and all(re.fullmatch(rb"1(\.0*)?|\.9[89]\d*|0\.9[89]\d*", v) for v in s[:-1]) or s[-1] == b"k" and all(float(v) < .02 for v in s[:-1]))


def upright(sub):
    """Whether an outline has only level and upright sides."""
    ps = [p for _, q in sub for p in q]
    return not any(k == "c" for k, _ in sub) and all(abs(a[0] - b[0]) < .3 or abs(a[1] - b[1]) < .3 for a, b in zip(ps, ps[1:] + ps[:1] if sub[-1][0] == "h" else ps[1:]))


def is_box(sub):
    """Whether an outline is an upright rectangle."""
    ps = [p for _, q in sub for p in q]
    x, y = [p[0] for p in ps], [p[1] for p in ps]
    return len(ps) in (4, 5) and upright(sub) and all(min(abs(p[0] - v) for v in (min(x), max(x))) < .3 and min(abs(p[1] - v) for v in (min(y), max(y))) < .3 for p in ps) and len({(round(p[0]), round(p[1])) for p in ps}) >= 2


def _chains(tiny, dots):
    """Rules drawn as a row of separate dots or dashes. tiny is [(piece, outline, bounds)]. dots receives {(piece, outline): whether the rule it is part of is level}."""
    out = []
    for flat in (True, False):
        i, j = (0, 2) if flat else (1, 3)
        rows = defaultdict(list)
        for p, k, b in tiny:
            wide, high = b[2] - b[0], b[3] - b[1]
            if (p, k) not in dots and (wide >= high if flat else high >= wide):
                rows[round((b[1 - i] + b[3 - i]) * 2)].append((b[i], b[j], p, k, (b[1 - i] + b[3 - i]) / 2))
        for row in rows.values():
            run = []
            for d in [*sorted(row), None]:
                if run and (d is None or d[0] - run[-1][1] > 3):
                    if len(run) > 4 and run[-1][1] - run[0][0] > 8:
                        out.append(Bar(flat, run[0][4], run[0][0], run[-1][1], run[0][2], run[0][3]))
                        dots.update({(q[2], q[3]): flat for q in run})
                    run = []
                if d:
                    run.append(d)
    return out


def drawn_letter(p):
    """Whether a filled shape has curved or slanted parts, like a letter drawn as an outline. Its straight strokes are not rules."""
    return p.op[:1] in b"fF" and len(p.subs) > 1 and not all(map(upright, p.subs))


def bars(pieces, dots=None):
    out, tiny = [], []
    for p in pieces:
        if p.kind != "path" or p.box[2] < p.hole[0] or p.box[0] > p.hole[2] or p.box[3] < p.hole[1] or p.box[1] > p.hole[3]:
            continue
        if drawn_letter(p):
            continue
        for k, sub in enumerate(p.subs):
            ps = [q for _, v in sub for q in v]
            if len(ps) < 2:
                continue
            x0, y0, x1, y1 = min(q[0] for q in ps), min(q[1] for q in ps), max(q[0] for q in ps), max(q[1] for q in ps)
            filled, lined = p.op[:1] in b"fFB", p.op[:1] in b"SB"
            thin = min(x1 - x0, y1 - y0) <= THIN
            if max(x1 - x0, y1 - y0) <= 5 and thin and (lined and len(ps) == 2 or filled and is_box(sub)):
                tiny.append((p.id, k, (x0, y0, x1, y1)))
            if filled and is_box(sub) and thin:
                if max(x1 - x0, y1 - y0) > 5:
                    out.append(Bar(True, (y0 + y1) / 2, x0, x1, p.id, k) if x1 - x0 > y1 - y0 else Bar(False, (x0 + x1) / 2, y0, y1, p.id, k))
                continue
            if lined or filled and is_box(sub) and not white(p.fill):
                ends = ps + (ps[:1] if sub[-1][0] == "h" or not lined else [])
                if any(kind == "c" for kind, _ in sub):
                    continue
                for a, b in zip(ends, ends[1:]):
                    if abs(a[1] - b[1]) < .3 and abs(a[0] - b[0]) > 3:
                        out.append(Bar(True, a[1], min(a[0], b[0]), max(a[0], b[0]), p.id, k, not lined))
                    elif abs(a[0] - b[0]) < .3 and abs(a[1] - b[1]) > 3:
                        out.append(Bar(False, a[0], min(a[1], b[1]), max(a[1], b[1]), p.id, k, not lined))
        if len(out) > MOST:
            return []
    if len(tiny) > 4:
        out += _chains(tiny, {} if dots is None else dots)
    seen = {p.id: p.hole for p in pieces if p.kind == "path"}  # What the edge of the paper cuts off is still part of the table
    for b in out:  # Only what is not clipped away
        s = seen[b.piece]
        b.a, b.b = max(b.a, s[0] if b.flat else s[1]), min(b.b, s[2] if b.flat else s[3])
    return [b for b in out if b.b - b.a > 2]


def groups(bs):
    """Rules that touch each other, gathered."""
    up = list(range(len(bs)))

    def top(i):
        while up[i] != i:
            up[i] = up[up[i]]
            i = up[i]
        return i
    flat, tall = (sorted((i for i, b in enumerate(bs) if b.flat == f), key=lambda i: bs[i].at) for f in (True, False))
    ys = [bs[i].at for i in flat]
    for i in tall:
        v = bs[i]
        for j in flat[bisect_left(ys, v.a - 3):bisect_right(ys, v.b + 3)]:
            if bs[j].a - 3 <= v.at <= bs[j].b + 3:
                up[top(i)] = top(j)
    for line in (flat, tall):
        for k, i in enumerate(line):
            for j in line[k + 1:k + 200]:
                if bs[j].at - bs[i].at > THIN:
                    break
                if bs[j].a <= bs[i].b + 3 and bs[i].a <= bs[j].b + 3:
                    up[top(i)] = top(j)
    out = defaultdict(list)
    for i, b in enumerate(bs):
        out[top(i)].append(b)
    return list(out.values())


def _marks(vs):
    """Positions with near ones joined. vs is [(position, length, whether soft)]. The longest drawn rule decides the place."""
    out = []
    for v in sorted(vs):
        if out and v[0] - out[-1][-1][0] <= NEAR:
            out[-1].append(v)
        else:
            out.append([v])
    best = []
    for g in out:
        size = defaultdict(float)
        for at, n, soft in g:
            size[round(at, 1)] += n * (.1 if soft else 1)
        k = max(size, key=lambda q: size[q])
        best.append(next(at for at, *_ in g if round(at, 1) == k))
    return best


def _covered(spans, a, b):
    """How much of a to b the spans cover, 0 to 1. The gaps between dashes count as covered."""
    n, at = 0, a
    for p, q in sorted(spans):
        p, q = max(p, at) if p > at + 3 else at, min(q, b)
        if q > p:
            n, at = n + q - p, q
    return n / max(b - a, 1e-6)


def _fitting(bs):
    """Rules without the edges of colored areas that do not fit the drawn rules, such as a box laid over part of the table."""
    boxes = defaultdict(list)
    for b in bs:
        if b.soft:
            boxes[b.piece, b.sub].append(b)
    if not boxes:
        return bs
    if all(b.soft for b in bs):  # Areas that lie on each other are not cells
        sides = {k: (min((b.a for b in v if b.flat), default=0), min((b.a for b in v if not b.flat), default=0), max((b.b for b in v if b.flat), default=0), max((b.b for b in v if not b.flat), default=0)) for k, v in boxes.items()}
        bad = {k for k, p in sides.items() if len(sides) < 400 and any(j != k and min(p[2], q[2]) - max(p[0], q[0]) > 3 and min(p[3], q[3]) - max(p[1], q[1]) > 3 for j, q in sides.items())}
        return [b for b in bs if (b.piece, b.sub) not in bad]
    keep = [b for b in bs if not b.soft]
    at = [[b.at for b in keep if b.flat == f] + [v for b in keep if b.flat != f for v in (b.a, b.b)] for f in (False, True)]  # Places of upright and of level rules, and where the others end
    near = lambda v, vs, by=NEAR + .5: any(abs(v - o) <= by for o in vs)
    todo, more = list(boxes.values()), True
    uprights = [[(b.at, b.a, b.b) for b in box if not b.flat] for box in todo]
    while more:
        more = False
        for box in list(todo):
            sides = [[b.at for b in box if b.flat == f] for f in (False, True)]
            mine = [(b.a, b.b) for b in box if not b.flat]
            twin = bool(mine) and any(o and near(min(o)[0], [min(sides[0])], 1.2) and near(max(o)[0], [max(sides[0])], 1.2) and (o[0][1] > mine[0][1] - 3 or o[0][2] < mine[0][0] + 3) for o in uprights)  # One of several, one below another
            fits, close = ([len(s) > 1 and (near(min(s), vs, by) + near(max(s), vs, by)) for s, vs in zip(sides, at)] for by in (NEAR + .5, 1.6))
            if twin or min(fits) == 2 or max(close) == 2 and min(close):  # A cell between rules, or one at the open side of the table
                todo.remove(box)
                keep += box
                more = True
                for s, vs in zip(sides, at):
                    vs += s
    return keep


def _table(bs):
    """The table that connected rules make, or None."""
    bs = _fitting(bs)
    hs, vs = [b for b in bs if b.flat], [b for b in bs if not b.flat]
    if not hs or not vs:
        return None
    xs, ys = _marks([(b.at, b.b - b.a, b.soft) for b in vs]), _marks([(b.at, b.b - b.a, b.soft) for b in hs])
    for marks, others, mine in ((xs, ys, vs), (ys, xs, hs)):  # A rule runs along at least one whole row or column
        if len(others) > 1:
            marks[:] = [at for at in marks if (own := [(b.a, b.b) for b in mine if abs(b.at - at) <= NEAR]) and any(_covered(own, a, b) > .8 for a, b in zip(others, others[1:]))]
    if not xs or not ys:
        return None
    for marks, others in ((xs, hs), (ys, vs)):  # The outer rules may be missing
        lo, hi = min(b.a for b in others), max(b.b for b in others)
        if lo < marks[0] - 4:
            marks.insert(0, lo)
        if hi > marks[-1] + 4:
            marks.append(hi)
    n, m = len(ys) - 1, len(xs) - 1
    if n < 1 or m < 1 or n * m < 2 or n * m > 3000:
        return None
    near = lambda b, at: abs(b.at - at) <= NEAR
    up = list(range(n * m))

    def top(i):
        while up[i] != i:
            i = up[i]
        return i
    for c in range(1, m):
        spans = [(b.a, b.b) for b in vs if near(b, xs[c])]
        for r in range(n):
            if _covered(spans, ys[r], ys[r + 1]) < .5:
                up[top(r * m + c)] = top(r * m + c - 1)
    for r in range(1, n):
        spans = [(b.a, b.b) for b in hs if near(b, ys[r])]
        for c in range(m):
            if _covered(spans, xs[c], xs[c + 1]) < .5:
                up[top(r * m + c)] = top((r - 1) * m + c)
    sets = defaultdict(list)
    for i in range(n * m):
        sets[top(i)].append(divmod(i, m))
    cells = []
    for g in sets.values():
        r0, r1, c0, c1 = min(r for r, _ in g), max(r for r, _ in g) + 1, min(c for _, c in g), max(c for _, c in g) + 1
        cells += [Cell(r0, c0, r1, c1)] if (r1 - r0) * (c1 - c0) == len(g) else [Cell(r, c, r + 1, c + 1) for r, c in g]
    cells.sort(key=lambda c: (c.r0, c.c0))
    return Table(xs, ys, cells) if len(cells) > 1 else None


def _stacks(bs, letters):
    """Tables with level rules only. Columns, and rows between far rules, are told from the text."""
    rules = []
    for b in sorted((b for b in bs if b.flat), key=lambda b: (b.at, b.a)):
        old = next((r for r in reversed(rules[-40:]) if abs(r[0] - b.at) <= NEAR and b.a <= r[2] + 6 and r[1] <= b.b + 6), None)
        if old:
            old[1], old[2] = min(old[1], b.a), max(old[2], b.b)
        else:
            rules.append([b.at, b.a, b.b])
    sets = []
    for r in rules:
        if r[2] - r[1] < 90:
            continue
        g = next((g for g in sets if abs(g[-1][1] - r[1]) < 4 and abs(g[-1][2] - r[2]) < 4), None)
        if g and r[0] - g[-1][0] < 400:
            g.append(r)
        else:
            sets.insert(0, [r])
    out = []
    for g in sets:
        if len(g) < 2:
            continue
        x0, x1 = min(r[1] for r in g), max(r[2] for r in g)
        ys = [r[0] for r in g]
        inside = [o for o in letters if x0 - 2 < o.mid[0] < x1 + 2 and ys[0] < o.mid[1] < ys[-1]]
        spans = []
        for a, b in sorted((o.box[0], o.box[2]) for o in inside if not o.c.isspace()):
            if spans and a <= spans[-1][1] + 7:
                spans[-1][1] = max(spans[-1][1], b)
            else:
                spans.append([a, b])
        xs = [x0, *((a[1] + b[0]) / 2 for a, b in zip(spans, spans[1:])), x1]
        rows = [ys[0]]
        for a, b in zip(ys, ys[1:]):
            lines = defaultdict(list)
            for o in inside:
                if a < o.mid[1] < b and not o.c.isspace():
                    lines[round(o.o[1])].append(o)
            keep = []
            for y in sorted(lines):
                if keep and y - keep[-1][0] < 3:
                    keep[-1][1].extend(lines[y])
                else:
                    keep.append((y, list(lines[y])))
            full = len(keep) > 1 and len(xs) > 2 and all(any(o.mid[0] < xs[1] for o in os) and any(o.mid[0] > xs[1] for o in os) for _, os in keep)
            if full:
                rows += [(max(o.box[3] for o in p[1]) + min(o.box[1] for o in q[1])) / 2 for p, q in zip(keep, keep[1:])]
            rows.append(b)
        tall = max(b - a for a, b in zip(rows, rows[1:]))
        cols, n = len(xs) - 1, len(rows) - 1
        if tall > 90 or n * cols < 2 or not inside or cols < 2 and len(g) < 4 or len(g) == 2 and n < 2 or n * cols > 3000:
            continue
        out.append(Table(xs, rows, [Cell(r, c, r + 1, c + 1) for r in range(n) for c in range(cols)], True))
    return out


def tables(pieces, dots=None):
    """Every table on the page, the smallest first. dots is filled as by _chains."""
    out, rest = [], []
    for g in groups(bars(pieces, dots)):
        t = _table(g)
        if t:
            out.append(t)
        else:
            rest += g
    letters = [o for p in pieces if p.kind == "text" for o in p.glyphs if o.seen]
    size = lambda t: (t.box[2] - t.box[0]) * (t.box[3] - t.box[1])
    for t in _stacks(rest, letters):
        b = t.box
        if not any(b[0] < o.box[2] and o.box[0] < b[2] and b[1] < o.box[3] and o.box[1] < b[3] for o in out):
            out.append(t)
    return sorted(out, key=size)


def at(found, x, y):
    """The smallest table holding the point, or None."""
    return next((t for t in found if t.at(x, y) is not None), None)
