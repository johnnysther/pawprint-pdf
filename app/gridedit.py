"""Changes the rows, columns and cells of a table already printed on a page.

The page is taken apart by pageink and the table found by gridfind. A change is worked out as new places for the rules and for what is in each cell, and for everything
below the table. The page content is then written again with those places, so nothing is drawn twice and nothing covered or clipped away comes out. The result is read
back and compared letter by letter with what was planned; if anything differs, the document is left as it was.

Coordinates are those of the page as shown on screen."""
from __future__ import annotations

import re
import traceback
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np

from . import gridfind, pageink
from .engine import _GOAL, BAD, EditError, _deep, _key, _nums, _value, drop_notes, drop_private_data, drop_widgets, dump, fitz, number_notes, opened, own_resources
from .gridfind import NEAR, THIN, is_box, upright
from .pageink import UNSURE, bounds, outline_box, ring, same, shift, unsure
from .pagepics import ONE, Mat, _cap

OPS = {"row_above": (1, 0), "row_below": (1, 1), "col_left": (0, 0), "col_right": (0, 1)}  # (direction, whether after the clicked one)
NO_TABLE = "표를 찾을 수 없습니다. 표 안에서 마우스 오른쪽 버튼을 클릭하세요."
SCAN = "스캔한 표는 구조를 편집할 수 없습니다."
HIDDEN = "편집할 영역이 가리거나 지운 부분과 겹쳐 변경 사항을 적용하지 않았습니다. 문서를 저장한 뒤 그 파일을 다시 열어 편집하세요."
TIGHT = "표의 너비가 부족해 변경 사항을 적용하지 않았습니다."
MIXED = "병합된 셀이 있어 이 방향으로 셀을 이동할 수 없습니다."
PLAIN = "이 셀을 편집할 수 없습니다. 표에 테두리가 없거나 표의 모양이 복잡합니다."
FULL = "페이지에 공간이 부족해 변경 사항을 적용하지 않았습니다."


_IDEOGRAPH = re.compile("[\u3041-\u30ff\u3400-\u9fff]")  # Written without spaces, so a line may break anywhere


class Room(EditError):
    """There is no room below. rows and page tell which ways out there are: lower rows, or carrying the overflow over to a new page."""

    def __init__(self, rows, page):
        super().__init__(FULL)
        self.rows, self.page = rows, page


@dataclass
class New:
    """An empty cell just made."""
    page: int  # 0 for the same page, 1 for the one added after it
    rect: tuple
    look: dict | None  # Font, size, bold and color of the neighboring cell
    align: str
    pad: float


@dataclass
class Done:
    data: bytes
    added: bool  # Whether a page was added after the edited one
    cells: list
    boxes: dict  # {key given: None if removed, or (0 or 1 for the page, rectangle)}
    spot: object = None  # Function giving (page, x, y) after the change for a point before it


# ---------- What is on the page ----------
@dataclass
class Bit:
    """Letters of one text piece that belong together, or one picture, or outlines of one path. key is its piece number, and part the letters (from, to) or outlines."""
    kind: str
    key: object
    part: tuple
    box: tuple
    glyphs: list = field(default_factory=list)


class Fixed(Mat):
    """The transform of what stays on the page it is on, however low it lies."""


class Pinned(list):
    """Outlines that stay on the page they are on."""


class Item:
    """Something outside the table that moves as one."""
    __slots__ = "bit", "box", "dy", "stay", "out"  # out: off the paper

    def __init__(self, bit, paper):
        self.bit, self.box, self.dy, self.stay, self.out = bit, bit.box, 0, False, not _meet(bit.box, paper)


def _mid(b):
    return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2


def _join(bs):
    bs = list(bs)
    return min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs)


def _in(a, b, slack=0.):
    """Whether rectangle a is inside b."""
    return b[0] - slack <= a[0] and b[1] - slack <= a[1] and a[2] <= b[2] + slack and a[3] <= b[3] + slack


def _meet(a, b, slack=0.):
    return a[0] < b[2] - slack and b[0] < a[2] - slack and a[1] < b[3] - slack and b[1] < a[3] - slack


class Axis:
    """Places of the rules in one direction, before and after. up[i] is the new number of rule i for what ends at it, and dn[i] for what begins at it."""

    def __init__(self, at):
        self.at, self.to = list(at), list(at)
        self.up = self.dn = list(range(len(at)))

    def insert(self, k, size):
        n = len(self.at)
        self.up, self.dn = [i + (i > k) for i in range(n)], [i + (i >= k) for i in range(n)]
        self.to = self.at[:k + 1] + [v + size for v in self.at[k:]]

    def delete(self, r):
        size = self.at[r + 1] - self.at[r]
        self.up = self.dn = [i - (i > r) for i in range(len(self.at))]
        self.to = self.at[:r + 1] + [v - size for v in self.at[r + 2:]]

    def fit(self):
        """Scales the new places to the width there was."""
        a, k = self.at[0], (self.at[-1] - self.at[0]) / (self.to[-1] - self.to[0])
        self.to = [a + (v - a) * k for v in self.to]

    def near(self, v, slack=NEAR + .8):
        i = min(bisect_right(self.at, v), len(self.at) - 1)
        i -= i > 0 and v - self.at[i - 1] <= self.at[i] - v
        return i if abs(self.at[i] - v) <= slack else None

    def move(self, v, side):
        """Where v goes. side is up or dn, for what lies on a rule."""
        i = self.near(v)
        if i is not None:
            return self.to[side[i]] + v - self.at[i]
        if v < self.at[0] or v > self.at[-1]:
            return v + (self.to[0] - self.at[0] if v < self.at[0] else self.to[-1] - self.at[-1])
        i = bisect_right(self.at, v) - 1
        a, b, p, q = self.at[i], self.at[i + 1], self.to[self.dn[i]], self.to[self.up[i + 1]]
        return p + (v - a) / (b - a) * (q - p)

    def span(self, a, b):
        return self.move(a, self.dn), self.move(b, self.up)

    @property
    def still(self):
        return len(self.to) == len(self.at) and all(abs(a - b) < 1e-6 for a, b in zip(self.at, self.to))


class Look:
    """The pieces and tables of one page."""

    def __init__(self, doc, n):
        self.sheet = pageink.Sheet(doc, n)
        self.pieces = self.sheet.read()
        self.dots = {}
        self.size = self.sheet.rect[2], self.sheet.rect[3]
        self.tables = [t for t in gridfind.tables(self.pieces, self.dots) if _meet(t.box, (0, 0, *self.size))]  # Marks of the printer lie off the paper


def look(data, n):
    """Tables of page n, for showing which one is under the mouse. An empty list if there are none or the page cannot be read."""
    with opened(data) as d:
        try:
            return Look(d, n).tables
        except (EditError, *BAD):
            return []


# ---------- Text in a cell ----------
class Block:
    """What is in one cell: lines of letters, pictures and drawings."""

    def __init__(self, bits, rect):
        self.bits, self.rect = bits, rect
        ink = [g for b in bits if b.kind == "text" for g in b.glyphs if not (g.c.isspace() or g.lost or g.box[2] - g.box[0] < .01)] or [g for b in bits for g in b.glyphs]
        self.level = all(abs(g.e[1] - g.o[1]) < .05 and g.e[0] >= g.o[0] - .01 for g in ink)
        self.only_text = self.level and all(b.kind == "text" for b in bits)
        self.lines = []  # [(baseline, [(piece, letter number, letter)])]
        if self.only_text:
            gs = sorted(((g.o[1], b.key, b.part[0] + k, g) for b in bits for k, g in enumerate(b.glyphs)), key=lambda t: t[0])
            for y, key, k, g in gs:
                if self.lines and y - self.lines[-1][0] < g.size * .45:
                    self.lines[-1][1].append((key, k, g))
                else:
                    self.lines.append((y, [(key, k, g)]))
            for _, gs in self.lines:
                gs.sort(key=lambda t: (t[2].o[0], t[0], t[1]))
        self.size = max((g.size for g in ink), default=10)
        boxes = [(g.o[0], g.o[1] - g.size * .86, g.e[0], g.o[1] + g.size * .2) if self.level else g.box for g in ink] + [b.box for b in bits if b.kind != "text"]
        self.box = _join(boxes)
        x0, y0, x1, y1 = rect
        a, b = self.box[0] - x0, x1 - self.box[2]
        ends = [self._ends(gs) for _, gs in self.lines] or [(self.box[0], self.box[2])]
        off = max(abs(p + q - x0 - x1) / 2 for p, q in ends)
        self.side = "center" if off < max(2.5, (x1 - x0) * .02) and a > 1 else "right" if -1 < b < a - 4 and max(q for _, q in ends) - min(q for _, q in ends) < 3 else "left"
        self.pad = min(max(1.5, min(a, b)), 8) if self.side == "center" else max(1.5, b if self.side == "right" else a)
        up, low = self.box[1] - y0, y1 - self.box[3]
        self.stand = "center" if abs(up - low) < max(4, (y1 - y0) * .08) else "top" if up < low else "bottom"
        self.off = (up - low) / 2 if self.stand == "center" else 0  # How far from the exact middle
        self.gap = max(1, low if self.stand == "bottom" else up)

    @staticmethod
    def _ends(gs):
        seen = [g for *_, g in gs if not g.c.isspace()] or [g for *_, g in gs]
        return min(g.o[0] for g in seen), max(g.e[0] for g in seen)

    @property
    def tall(self):
        return self.box[3] - self.box[1]

    def fit(self, rect):
        """[(piece, first letter or outlines, end, transform)] placing it in the new cell rect, and the height it needs."""
        x0, y0, x1, y1 = rect
        a0, b0, a1, b1 = self.rect
        wide, high = x1 - x0, y1 - y0
        if abs(wide - a1 + a0) < .05:  # As wide as before: everything moves together
            return self._put(ONE, rect, x0 - a0), self.tall + 2
        pad = min(self.pad, max(1.5, wide * .08)) if self.pad > wide * .3 else self.pad
        room = wide - pad - (min(pad, 3) if self.side != "center" else pad)
        if room < 3:
            raise EditError(TIGHT)
        w = self.box[2] - self.box[0]
        if not self.only_text:
            k = min(1, room / max(w, .1))
            if k < .3:
                raise EditError(TIGHT)
            return self._put(Mat((k, 0, 0, k, 0, 0)), rect, None, pad), self.tall * k + 2
        for k, wrap, grow in ((1, 0, 0), (.93, 0, 0), (.86, 0, 0), (1, 1, 0), (.93, 1, 0), (.86, 1, 0), (.8, 1, 0), (1, 1, 1), (.93, 1, 1), (.86, 1, 1), (.8, 0, 0), (.72, 0, 0), (.65, 0, 0), (.8, 1, 1), (.65, 1, 1)):
            rows = self._rows(room / k, wrap) if k == 1 or self.size * k >= 5 else None  # Smaller could not be read
            if rows and (not wrap or grow or self._deep(rows, k) + 4 <= high):
                break
        else:
            raise EditError(TIGHT)
        return self._lay(rows, k, rect, pad), self._deep(rows, k) + (4 if len(rows) > len(self.lines) else 2)

    def _deep(self, rows, k):
        return self.size * 1.06 * k + sum(d for _, d in rows[1:]) * k

    def _rows(self, room, wrap):
        """[(letters, distance from the line above)] of the lines, broken between words where they are wider than room. None if they do not fit."""
        out, last = [], None
        for y, gs in self.lines:
            down = y - last if last is not None else 0
            last = y
            a, b = self._ends(gs)
            if b - a <= room + .3:
                out.append((gs, down))
                continue
            if not wrap or any("\u0590" <= g.c <= "\u08ff" or "\ufb1d" <= g.c <= "\ufefc" for *_, g in gs):  # Text written from right to left is not wrapped
                return None
            words = []
            for t in gs:
                g = t[2]
                if not words or words[-1][-1][2].c.isspace() and not g.c.isspace() or _IDEOGRAPH.match(g.c or " ") and _IDEOGRAPH.match(words[-1][-1][2].c or " "):
                    words.append([])
                words[-1].append(t)
            row = []
            for w in words:
                if row and self._ends(row + w)[1] - self._ends(row)[0] > room + .3 and any(not t[2].c.isspace() for t in w):
                    out.append((row, down))
                    row, down = [], self.size * 1.25
                row = row + w
                p, q = self._ends(row)
                if q - p > room + .3:
                    return None
            out.append((row, down))
        return out

    def _lay(self, rows, k, rect, pad):
        """Transforms that put the lines into rect at scale k."""
        x0, y0, x1, y1 = rect
        deep, out = self._deep(rows, k), []
        top = {"center": (y0 + y1 - deep) / 2 + (self.off if len(rows) == len(self.lines) else 0), "top": y0 + min(self.gap, max(1, y1 - y0 - deep - 1)), "bottom": y1 - min(self.gap, max(1, y1 - y0 - deep - 1)) - deep}[self.stand]
        base = top + self.size * .86 * k
        for gs, down in rows:
            base += down * k
            a, b = self._ends(gs)
            w = (b - a) * k
            x = {"center": (x0 + x1 - w) / 2, "left": x0 + pad, "right": x1 - pad - w}[self.side]
            if self.side == "left" and len(self.lines) > 1 and len(rows) == len(self.lines):  # Keep the indent of each line if it fits
                x = min(x + (a - self.box[0]) * k, max(x, x1 - 1.5 - w))
            runs = []
            for key, i, g in sorted(gs, key=lambda t: t[:2]):
                if runs and runs[-1][0] == key and runs[-1][2] == i and abs(runs[-1][3] - g.o[1]) < .01:
                    runs[-1][2] = i + 1
                else:
                    runs.append([key, i, i + 1, g.o[1]])
            y = gs[0][2].o[1]
            move = Mat((k, 0, 0, k, x - a * k, base - y * k))
            out += [(key, i, j, move) for key, i, j, _ in runs]
        return out

    def _put(self, scale, rect, dx, pad=0.):
        """Moves everything as one."""
        (x0, y0, x1, y1), k = rect, scale[0]
        a, b, c, d = self.box
        deep = (d - b) * k
        if abs(y1 - y0 - self.rect[3] + self.rect[1]) < .05 and k == 1:
            y = y0 + b - self.rect[1]
        else:
            y = {"center": (y0 + y1 - deep) / 2 + self.off, "top": y0 + min(self.gap, max(1, y1 - y0 - deep - 1)), "bottom": y1 - min(self.gap, max(1, y1 - y0 - deep - 1)) - deep}[self.stand]
        x = a + dx if dx is not None else {"center": (x0 + x1 - (c - a) * k) / 2, "left": x0 + pad, "right": x1 - pad - (c - a) * k}[self.side]
        move = Mat((k, 0, 0, k, x - a * k, y - b * k))
        return [(b.key, *(b.part if b.kind == "text" else (b.part, None)), move) for b in self.bits]


# ---------- One change ----------
class _Job:
    def __init__(self, doc, n, spot, op, boxes, how, high=0.):
        self.doc, self.n, self.op, self.how, self.more_high = doc, n, op, how, high
        self.look = Look(doc, n)
        self.sheet, self.pieces, self.size = self.look.sheet, self.look.pieces, self.look.size
        self.by = {p.id: p for p in self.pieces}
        self.table = t = gridfind.at(self.look.tables, *spot)
        if not t:
            from .textedit import is_scan
            raise EditError(SCAN if is_scan(doc[n]) else NO_TABLE)
        if self.sheet.lost or any(p.blind and _meet(p.box, t.box) for p in self.pieces if p.kind == "text" and p.box) or any(-1 in p.clips for p in self.pieces):
            raise unsure("font or text clip")
        self.row, self.col = t.place(*spot)
        self.cell = t.grid[self.row][self.col]
        self.boxes = boxes  # [(key, rectangle, kind)]
        self.x, self.y = Axis(t.xs), Axis(t.ys)
        self.gone, self.goes, self.fresh = set(), {}, []  # cells whose content is deleted, {cell: cell of the new numbering its content goes to}, [(new cell, cell it is modeled on)]
        self.outer = [o for o in self.look.tables if o is not t and _in(t.box, o.box, 1)]
        self._sort()

    # ----- sorting out what belongs where -----
    def _sort(self):
        """Tells rules, cell contents and everything else apart."""
        t, box = self.table, self.table.box
        self.rules, self.held, self.rest, self.frames = [], defaultdict(list), [], []
        self.backs, self.pixels = set(), {}  # pictures behind the whole page, and what they look like
        holds = lambda b: _in(b, box, 4)
        cells = self._letters()
        for p in self.pieces:
            if p.kind == "text":
                runs = []
                for k, g in enumerate(p.glyphs):
                    c = cells[p.id][k]
                    row = round(g.o[1] / 2) if c is None else 0
                    if runs and runs[-1][0] == (c, row) and not p.blind:
                        runs[-1][2] = k + 1
                    else:
                        runs.append([(c, row), k, k + 1])
                for (c, _), a, b in runs:
                    bit = Bit("text", p.id, (a, b), _join(g.box for g in p.glyphs[a:b]), p.glyphs[a:b])
                    self._keep(bit, c)
            elif p.kind == "image":
                b = tuple(_cap(p.box, p.see))
                if _in(box, b, 2) or (b[2] - b[0]) * (b[3] - b[1]) > self.size[0] * self.size[1] * .6:
                    self.backs.add(p.id)
                    continue  # A background stays
                c = t.at(*_mid(b))
                self._keep(Bit("image", p.id, (), b), c if c is not None and _in(b, t.rect(c), 6) else None)
            elif p.kind == "path":
                loose, letter = [], gridfind.drawn_letter(p)
                for k, sub in enumerate(p.subs):
                    b = outline_box(sub)
                    if holds(b) and not letter and self._ruled(sub, b, (p.id, k)):
                        self.rules.append((p, k, sub, b))
                    elif b[0] <= box[0] + 3 and b[2] >= box[2] - 3 and b[1] <= box[1] + 3 and b[3] >= box[3] - 3 or self._around(sub, b) or not letter and self._behind(p, b):
                        self.frames.append((p, k, sub, b))
                    else:
                        loose.append((k, b))
                sets = [loose] if loose and not p.flat else [[v] for v in loose]
                for g in sets:
                    b = _join(v[1] for v in g)
                    c = t.at(*_mid(b))
                    self._keep(Bit("path", p.id, tuple(v[0] for v in g), b), c if c is not None and _in(b, t.rect(c), 3) else None)
        for key, r, kind in self.boxes:
            c = t.at(*_mid(r))
            bit = Bit("box", (key, kind), (), tuple(r))
            self._keep(bit, c if c is not None and _in(r, t.rect(c), 8) else None)

    def _letters(self):
        """{text piece: cell of each letter, or None outside the table}. Letters written on without a gap belong to one cell, the one that holds most of them."""
        t, cells, level = self.table, {}, []
        for p in self.pieces:
            if p.kind == "text":
                cells[p.id] = own = [None if p.blind else t.at(*g.mid) for g in p.glyphs]
                if any(c is not None for c in own):
                    level += [(round(g.o[1] * 2), g.o[0], p.id, k, g) for k, g in enumerate(p.glyphs) if abs(g.e[1] - g.o[1]) < .05 and g.e[0] >= g.o[0] and not g.c.isspace()]
        run, by = [], self.by
        for at in [*sorted(level, key=lambda q: q[:4]), None]:
            if run and at:
                a, b = run[-1], at
                gap = b[1] - a[4].e[0]
                near = -.5 * b[4].size < gap < .2 * b[4].size if a[2] == b[2] else abs(gap) < .06 * b[4].size and abs(a[4].size - b[4].size) < .1  # Some programs write every letter by itself
                if not near and a[2] == b[2] and 0 < b[3] - a[3] <= 3 and gap < 1.2 * b[4].size:  # Words of one line, with nothing but the space between them
                    near = all(abs(g.pre) < 200 for g in by[a[2]].glyphs[a[3] + 1:b[3] + 1])
            if run and (at is None or at[0] - run[-1][0] not in (0, 1) or not near):
                held = [cells[q[2]][q[3]] for q in run]
                if len({*held}) > 1:
                    most = max(dict.fromkeys(held), key=held.count)
                    for q in run:
                        cells[q[2]][q[3]] = most
                run = []
            if at:
                run.append(at)
        for p in self.pieces:  # A space goes with the letter before it
            for k, g in enumerate(p.glyphs if p.kind == "text" and not p.blind else ()):
                if k and g.c.isspace() and abs(g.o[0] - p.glyphs[k - 1].e[0]) < g.size * .3 and abs(g.o[1] - p.glyphs[k - 1].o[1]) < .1:
                    cells[p.id][k] = cells[p.id][k - 1]
        return cells

    def _around(self, sub, b):
        """Whether an outline is a rule of a table that holds this one."""
        return any(_in(b, o.box, 4) and upright(sub) and (b[3] - b[1] > THIN and b[1] < self.table.ys[-1] and b[3] > self.table.ys[0]) for o in self.outer)

    def _behind(self, p, b):
        """Whether a filled area is the background of the whole table or of columns of it, even if it is a little smaller, as one with round corners."""
        box = self.table.box
        return p.op[:1] in b"fFB" and _in(b, box, 8) and b[3] - b[1] > (box[3] - box[1]) * .85 and b[2] - b[0] > 8

    def _keep(self, bit, c):
        if c is None:
            self.rest.append(Item(bit, (0, 0, *self.size)))
        else:
            self.held[c].append(bit)

    def _ruled(self, sub, b, key):
        """Whether an outline is a rule, border or background of the table's cells."""
        if key in self.look.dots:
            return (self.y if self.look.dots[key] else self.x).near(_mid(b)[1 if self.look.dots[key] else 0]) is not None
        if not upright(sub) or b[2] - b[0] <= THIN and b[3] - b[1] <= THIN and max(b[2] - b[0], b[3] - b[1]) < 1.5:
            return False
        if b[3] - b[1] <= THIN:
            return self.y.near((b[1] + b[3]) / 2) is not None
        if b[2] - b[0] <= THIN:
            return self.x.near((b[0] + b[2]) / 2) is not None
        ps = [p for _, q in sub for p in q]
        xs, ys = {self.x.near(x) for x, _ in ps}, {self.y.near(y) for _, y in ps}
        return None not in xs | ys and len(xs) > 1 and len(ys) > 1

    def filled(self, c):
        """Whether something is written in cell c, even if it does not show, such as recognized text or text on a layer that is switched off."""
        return any(b.kind != "text" or any(g.c.strip() or not g.c and g.code.strip(b"\0 ") for g in b.glyphs) for b in self.held.get(c, ()))

    # ----- the change itself -----
    def plan(self):
        t, op = self.table, self.op
        if op in OPS:
            self._insert(*OPS[op])
        elif op in ("row_delete", "col_delete"):
            self._delete(op == "row_delete")
        elif op in ("cell_down", "cell_right", "cell_up", "cell_left"):
            self._push(op in ("cell_down", "cell_up"), op in ("cell_down", "cell_right"))
        elif op == "row_taller":
            self._grow({self.table.cells[self.cell].r1 - 1: self.more_high})
        elif op in ("split_cols", "split_rows"):
            self._split(op == "split_rows")
        else:
            self._merge(op == "merge_down")
        if len(self.x.to) > 1 and min(b - a for a, b in zip(self.x.to, self.x.to[1:])) < min(8, min(b - a for a, b in zip(t.xs, t.xs[1:])) * .6):
            raise EditError(TIGHT)
        self._contents()

    def _across(self, down):
        """Position of cells along and across the direction of a change: [(first, end, first across, end across)]"""
        return [(c.r0, c.r1, c.c0, c.c1) if down else (c.c0, c.c1, c.r0, c.r1) for c in self.table.cells]

    def _insert(self, down, after):
        ax, ref = (self.y, self.row) if down else (self.x, self.col)
        c = self.table.cells[self.cell]
        ref = ((c.r1 if after else c.r0 + 1) if down else (c.c1 if after else c.c0 + 1)) - 1  # Beside a merged cell, not through it
        k = ref + after
        size = self._height(ref) if down else ax.at[ref + 1] - ax.at[ref]
        ax.insert(k, size)
        self.cut = down, k, ref
        spot = lambda a, b, q0, q1: (a, q0, b, q1) if down else (q0, a, q1, b)
        for n, (a, b, q0, q1) in enumerate(self._across(down)):
            if a <= ref < b and not a < k < b:
                self.fresh.append((spot(k, k + 1, q0, q1), n))
        if not down:
            ax.fit()

    def _height(self, r):
        """How high a row put next to row r becomes: one line of its text with the space around it that rows of one line have in this table."""
        ys = self.table.ys
        high, plain, own = min(ys[c.r1] - ys[c.r0] for c in self.table.cells if c.r0 <= r < c.r1), [], []
        rows = defaultdict(list)
        for n, c in enumerate(self.table.cells):
            if c.r1 - c.r0 == 1 and self.filled(n):
                bits = [b for b in self.held[n] if b.kind in ("text", "image", "path")]
                if any(b.kind == "text" and any(g.c.strip() for g in b.glyphs) for b in bits):
                    rows[c.r0].append(Block(bits, self.table.rect(n)))
        for i, blocks in rows.items():
            size = max(b.size for b in blocks)
            if i == r:
                own = blocks
            if all(b.only_text and len(b.lines) == 1 for b in blocks):
                plain.append((ys[i + 1] - ys[i], size))
        if own:
            line = max(b.size for b in own)
            pads = sorted(h - s for h, s in plain) or [max(4, min(ys[i + 1] - ys[i] - max(b.tall for b in bs) for i, bs in rows.items()))]
            want = line + pads[(len(pads) - 1) // 4]  # Of the ordinary ones, a rather low one: some rows are left tall on purpose
        elif plain:
            want = sorted(h for h, _ in plain)[(len(plain) - 1) // 2]
        else:
            return high
        want = max([want, *([min(h for h, _ in plain)] if plain else [12])])
        return high if high <= want * 1.25 else want

    def _delete(self, down):
        ax, r = (self.y, self.row) if down else (self.x, self.col)
        if len(ax.at) < 3:
            raise EditError("마지막 행은 삭제할 수 없습니다." if down else "마지막 열은 삭제할 수 없습니다.")
        ax.delete(r)
        self.cut = down, -1, r
        self.gone = {n for n, (a, b, *_) in enumerate(self._across(down)) if a == r and b == r + 1}
        if not down:
            ax.fit()

    def _lane(self, down):
        """The clicked cell and those after it in its row or column. EditError if they do not line up one to one."""
        at, own = self._across(down), self.cell
        a, _, q0, q1 = at[own]
        lane = sorted((n for n, c in enumerate(at) if c[0] >= a and c[2] < q1 and q0 < c[3]), key=lambda n: at[n][0])
        if any(at[n][2:] != (q0, q1) for n in lane) or any(at[n][1] - at[n][0] > 1 for n in lane) and down:
            raise EditError(MIXED)
        return lane

    def _push(self, down, into):
        lane = self._lane(down)
        if into and self.filled(lane[-1]):
            raise _More(down)
        self.lane = lane, into
        spot = lambda n: (lambda c: (c.r0, c.c0, c.r1, c.c1))(self.table.cells[n])
        for a, b in zip(lane, lane[1:]) if into else zip(lane[1:], lane):
            self.goes[a] = spot(b)
        if into:
            self.fresh.append((spot(lane[0]), lane[0]))
        else:
            self.gone.add(lane[0])
        self.gone |= {lane[-1]} if into else set()

    def _split(self, down):
        r = self.table.rect(self.cell)
        c = self.table.cells[self.cell]
        if self.table.guessed or not self._lines_of(self.cell):
            raise EditError(PLAIN)
        block = Block(self.held[self.cell], r) if self.filled(self.cell) else None
        if down:
            need = 2 * max(14, (block.tall if block else 8) + 7)
            if c.r1 - c.r0 == 1 and r[3] - r[1] < need:
                self._grow({c.r1 - 1: need - (r[3] - r[1])})
        elif r[2] - r[0] < 24:
            raise EditError(TIGHT)
        self.parts = down
        self.goes[self.cell] = "first"
        self.fresh.append(("second", self.cell))

    def _merge(self, down):
        at, own = self._across(down), self.cell
        a, b, q0, q1 = at[own]
        other = next((n for n, c in enumerate(at) if c[0] == b and c[2:] == (q0, q1)), None)
        if other is None:
            raise EditError("병합할 수 있는 셀이 없습니다. 같은 크기의 셀만 병합할 수 있습니다.")
        if self.table.guessed:
            raise EditError(PLAIN)
        self.pair = own, other
        c, d = self.table.cells[own], self.table.cells[other]
        whole = c.r0, c.c0, d.r1, d.c1
        for n, m in ((own, other), (other, own)):
            if self.filled(n) and not self.filled(m):
                self.goes[n] = whole

    def _grow(self, more):
        """Makes rows higher. more is {row in the new numbering: extra height}."""
        add, out = 0, [self.y.to[0]]
        for i, v in enumerate(self.y.to[1:]):
            add += max(0, more.get(i, 0))
            out.append(v + add)
        self.y.to = out

    def rect(self, spot):
        """Rectangle of a cell in the new numbering (row, column, end row, end column)."""
        if isinstance(spot, str):
            x0, y0, x1, y1 = self.rect(self._home(self.cell))
            m = (y0 + y1) / 2 if self.parts else (x0 + x1) / 2
            first = spot == "first"
            return (x0, y0 if first else m, x1, m if first else y1) if self.parts else (x0 if first else m, y0, m if first else x1, y1)
        r0, c0, r1, c1 = spot
        return self.x.to[c0], self.y.to[r0], self.x.to[c1], self.y.to[r1]

    def _home(self, n):
        c = self.table.cells[n]
        return self.y.dn[c.r0], self.x.dn[c.c0], self.y.up[c.r1], self.x.up[c.c1]

    def _target(self, n):
        return self.goes.get(n) or self._home(n)

    def _contents(self):
        """Fits what is in the cells into their new places, making rows higher where it does not fit."""
        self.blocks = {}
        for n, bits in self.held.items():
            ink = [b for b in bits if b.kind != "box"]
            r, new = self.table.rect(n), self.rect(self._target(n)) if n not in self.gone else (0, 0, 0, 0)
            for b in ink if abs(r[2] - r[0] - new[2] + new[0]) > .05 else ():  # What is clipped away can't be laid out with the rest
                if b.kind == "text" and any(g.lost for g in b.glyphs):
                    self._drop_lost(b)
            ink = [b for b in ink if b.kind != "text" or b.glyphs]
            if n not in self.gone and ink:
                self.blocks[n] = Block(ink, self.table.rect(n))
        for _ in range(4):
            self.put, more = {}, {}
            for n, block in self.blocks.items():
                spot = self._target(n)
                r = self.rect(spot)
                self.put[n], need = block.fit(r)
                changed = n in self.goes or abs(r[2] - r[0] - block.rect[2] + block.rect[0]) > .05 or r[3] - r[1] < block.rect[3] - block.rect[1] - .05
                short = need - (r[3] - r[1]) if changed else 0
                if short > .5 and not (block.tall + 2 > block.rect[3] - block.rect[1] and n not in self.goes and abs(r[3] - r[1] - block.rect[3] + block.rect[1]) < .05 and need <= block.tall + 2):
                    row = self._home(self.cell)[2] - 1 if isinstance(spot, str) else spot[2] - 1
                    more[row] = max(more.get(row, 0), short * (2 if isinstance(spot, str) and self.parts else 1))
            if not more:
                return
            self._grow(more)
        raise EditError(TIGHT)

    def _drop_lost(self, b):
        self.kill |= {(b.key, b.part[0] + k) for k, g in enumerate(b.glyphs) if g.lost}

    kill = frozenset()

    def shaped(self, i, k):
        """Whether cover i is not a plain rectangle: a round area, or a picture that can be seen through."""
        p = self.by[i]
        return not is_box(p.subs[k]) if k is not None else bool(p.xref) and (self.doc.xref_get_key(p.xref, "SMask")[0] != "null" or self.doc.xref_get_key(p.xref, "Mask")[0] != "null")

    def plain(self, i, r):
        """Whether background picture i has one color in rectangle r, so that nothing is told when something over it moves away."""
        p = self.by[i]
        if i not in self.pixels:
            self.pixels[i] = None
            if p.xref and abs(p.mat.size()) > 1e-6:
                try:
                    pm = fitz.Pixmap(self.doc, p.xref)
                    self.pixels[i] = np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.stride)[:, :pm.width * pm.n].reshape(pm.height, pm.width, pm.n).astype(int)
                except BAD:
                    pass
        a = self.pixels[i]
        if a is None:
            return False
        u = p.mat.back().rect(r)
        h, w = a.shape[:2]
        part = a[max(0, int((1 - u.y1) * h)):max(1, int((1 - u.y0) * h) + 1), max(0, int(u.x0 * w)):max(1, int(u.x1 * w) + 1)]
        return bool(part.size) and int((part.max((0, 1)) - part.min((0, 1))).max()) < 14

    def hides_at(self, i, r, hides):
        """What is drawn after piece i over rectangle r: [(piece, outline number, rectangle)]"""
        n = bisect_right(hides.ids, i)
        at = hides.at[n:]
        return [hides.by[n + j] for j in np.flatnonzero((at[:, 0] < r[2] - .5) & (at[:, 1] < r[3] - .5) & (at[:, 2] > r[0] + .5) & (at[:, 3] > r[1] + .5))] if len(at) else []

    # ----- rules -----
    def _level(self, b, down, key=None):
        """Whether a rule lies across the direction of the change. key tells a dash, too short to see its direction."""
        if key in self.look.dots:
            return self.look.dots[key] == down
        return b[3] - b[1] <= THIN if down else b[2] - b[0] <= THIN

    def _spread(self, sub, b, ax, ay):
        """Outline sub with x and y changed. ax and ay map (value, whether it is the far end)."""
        far = lambda v, lo, hi: abs(v - hi) < abs(v - lo) if hi - lo > .01 else False
        return [(k, [(ax(x, far(x, b[0], b[2])), ay(y, far(y, b[1], b[3]))) for x, y in ps]) for k, ps in sub]

    def _base(self, sub, b, stretch=0, key=None):
        """Outline sub in its new place. stretch -1 or 1 carries the near or far end along to the other side of an inserted row or column."""
        down = self.cut[0] if hasattr(self, "cut") else True
        out = []
        for axis, mine, lo, hi in ((self.x, not down, b[0], b[2]), (self.y, down, b[1], b[3])):
            first, last = (axis.up if stretch < 0 and mine else axis.dn), (axis.dn if stretch > 0 and mine else axis.up)
            thin = hi - lo <= THIN
            if self.look.dots.get(key) is (axis is self.x):  # A dash of a rule in this direction stays whole, on its side of the rules it passes
                v = (lo + hi) / 2
                i = axis.near(v)
                by = axis.move(v, axis.up if i is None or v <= axis.at[i] else axis.dn) - v
                out.append(lambda v, far, by=by: v + by)
            elif thin and axis.near((lo + hi) / 2) is not None:  # A rule keeps its thickness
                i = axis.near((lo + hi) / 2)
                side = axis.dn if stretch > 0 and mine else axis.up
                by = axis.to[side[i]] - axis.at[i]
                out.append(lambda v, far, by=by: v + by)
            else:
                out.append(lambda v, far, axis=axis, first=first, last=last: axis.move(v, last if far else first))
        return self._spread(sub, b, *out)

    def rules_now(self):
        """[(piece, outline number, [outlines after the change])]"""
        if self.op in OPS:
            return self._rules_in()
        if self.op in ("row_delete", "col_delete"):
            return self._rules_out()
        out = {(p.id, k): [self._base(sub, b, 0, (p.id, k))] for p, k, sub, b in self.rules}
        if hasattr(self, "lane"):
            self._rules_push(out)
        elif self.op.startswith("merge"):
            self._rules_merge(out)
        elif self.op.startswith("split"):
            self._rules_split(out)
        return out

    def _cross(self, b, down):
        return (b[0], b[2]) if down else (b[1], b[3])

    def _along(self, b, down):
        return (b[1], b[3]) if down else (b[0], b[2])

    def _boxed(self, b):
        """Number of the cell whose edges are those of rectangle b."""
        x, y = _mid(b)
        n = self.table.at(x, y)
        return n if n is not None and all(abs(p - q) < NEAR + 1 for p, q in zip(b, self.table.rect(n))) else None

    def _cut_to(self, sub, b, spans, down):
        """Parts of level rule sub within spans, with the ends it had."""
        lo, hi = self._cross(b, down)
        out = []
        if hi - lo < 3:
            return [sub] if any(p - 1 <= lo and hi <= q + 1 for p, q in spans) else []
        for p, q in spans:
            a, c = (lo if abs(p - lo) < 4 else max(p, lo)), (hi if abs(q - hi) < 4 else min(q, hi))
            if c - a > .5:
                f = lambda v, far, a=a, c=c: c if far else a
                keep = lambda v, far: v
                out.append(self._spread(sub, b, *((f, keep) if down else (keep, f))))
        return out

    def _rules_in(self):
        down, k, ref = self.cut
        ax, cross = (self.y, self.x) if down else (self.x, self.y)
        other = ref if k == ref + 1 else ref + 1
        last = len(ax.at) - 1
        lo, hi = ax.at[ref], ax.at[ref + 1]
        after = k == ref + 1
        spans = sorted((cross.at[c0], cross.at[c1]) for c0, c1 in ({(s[1], s[3]) if down else (s[0], s[2]) for s, _ in self.fresh}))
        joined = []
        for p, q in spans:
            if joined and abs(p - joined[-1][1]) < .5:
                joined[-1] = joined[-1][0], q
            else:
                joined.append((p, q))
        out, lines = {}, defaultdict(list)  # lines: rules across the direction, by number
        size = (ax.to[k + 1] - ax.to[k]) / (hi - lo)
        for p, n, sub, b in self.rules:
            a0, a1 = self._along(b, down)
            key = p.id, n
            if self._level(b, down, key):
                i = ax.near((a0 + a1) / 2)
                lines[i].append((key, sub, b, p))
                out[key] = [self._base(sub, b, 1 if i == k == last else 0, key)]
                continue
            edge = .2 if key in self.look.dots else NEAR + .8
            copy = lambda v, far: ax.to[k] + (v - lo) * size if abs(v - lo) > edge and abs(v - hi) > edge else ax.to[k] + v - lo if abs(v - lo) <= edge else ax.to[k + 1] + v - hi
            still = lambda v, far: v
            clone = lambda: self._spread(sub, b, *((still, copy) if down else (copy, still)))
            if a0 >= lo - edge and a1 <= hi + edge:
                out[key] = [self._base(sub, b, 0, key), clone()]
            elif after and abs(a1 - hi) <= edge or not after and abs(a0 - lo) <= edge:
                if p.op != b"f" and p.op[:1] in b"SB" and self._boxed(b) is not None:
                    ends = lambda v, far: (ax.to[k + 1] + v - a1 if after else ax.to[k + 1] - ax.at[k] + v - (a1 - ax.at[k])) if far else ax.to[k] + (v - a0)
                    out[key] = [self._base(sub, b, 0, key), self._spread(sub, b, *((still, ends) if down else (ends, still)))]
                else:
                    out[key] = [self._base(sub, b, 1 if after else -1, key)]
            else:
                out[key] = [self._base(sub, b, 0, key)]
                p0, p1 = max(a0, lo), min(a1, hi)
                if min(b[2] - b[0], b[3] - b[1]) <= THIN and p1 - p0 > 1 and not a0 < ax.at[k] < a1:  # A broken rule that lies in the row only in part
                    piece = lambda v, far, p0=p0, p1=p1: copy(p1 if far else p0, far)
                    out[key].append(self._spread(sub, b, *((still, piece) if down else (piece, still))))
        reach = lambda rs: [self._cross(b, down) for *_, b, _ in rs]
        full = lambda rs: bool(rs) and all(gridfind._covered(reach(rs), p, q) > .9 for p, q in joined)
        heavy = lambda rs: (len({round(sum(self._along(b, down))) for *_, b, _ in rs}), max(round(p.wide, 1) if p.op == b"S" else round(self._along(b, down)[1] - self._along(b, down)[0], 1) for *_, b, p in rs))
        # The new rule looks like the plainest one inside the table. An outer or doubled rule is used only if there is no other
        near = sorted((i for i in lines if i is not None and 0 < i < last and full(lines[i])), key=lambda i: (*heavy(lines[i]), i != k, i != other))
        pick = near[0] if near else k
        src, at = lines[pick], ax.at[pick]
        goal = ax.to[k] if k == last else ax.to[k + 1]
        still = lambda v, far: v
        # Where no rule was needed at the cut, as below a colored heading, the new row still needs one
        bare = not full(lines.get(k, [])) and not any(p.op[:1] in b"SB" and is_box(sub) and k in map(ax.near, self._along(b, down)) for p, _, sub, b in self.rules)
        open_ = near and 0 < k < last and bare
        colored = any(p.op[:1] in b"fB" and not self._level(b, down) and min(b[2] - b[0], b[3] - b[1]) > THIN and self._along(b, down)[0] < (lo + hi) / 2 < self._along(b, down)[1] and not gridfind.white(p.fill) for p, _, _, b in self.rules)
        if bare and not near and colored:  # Colored rows without rules between them: borrow the look of the rules of the other direction
            like = [(p, b) for p, n, _, b in self.rules if (p.id, n) not in self.look.dots and min(b[2] - b[0], b[3] - b[1]) <= THIN and not self._level(b, down) and cross.near(_mid(b)[0 if down else 1]) not in (None, 0, len(cross.at) - 1)]
            if like:
                p, b = max(like, key=lambda q: q[0].id)
                m, t, (c0, c1) = ax.to[k] if after else ax.to[k + 1], min(b[2] - b[0], b[3] - b[1]) / 2, (joined[0][0], joined[-1][1])
                line = p.op[:1] in b"SB"
                ends = (c0, m - t * (not line), c1, m + t * (not line))
                ends = ends if down else (ends[1], ends[0], ends[3], ends[2])
                self.more = p.id, b"S" if line else p.op, [("m", [ends[:2]]), ("l", [ends[2:]])] if line else ring(ends)
        for by in (goal - at, ax.to[k] - at)[:1 + bool(open_)]:
            go = lambda v, far, by=by: v + by
            for key, sub, b, p in src:
                for part in self._cut_to(sub, b, joined, down):
                    out[key].append(self._spread(part, outline_box(part), *((still, go) if down else (go, still))))
        return out

    def _rules_out(self):
        down, _, r = self.cut
        ax = self.y if down else self.x
        lo, hi, last = ax.at[r], ax.at[r + 1], len(ax.at) - 1
        out, sides = {}, ([], [])
        for p, n, sub, b in self.rules:
            a0, a1 = self._along(b, down)
            key = p.id, n
            if self._level(b, down, key):
                i = ax.near((a0 + a1) / 2)
                if i in (r, r + 1):
                    sides[i - r].append((key, sub, b))
                out[key] = [self._base(sub, b, 0, key)]
            elif a0 >= lo - (edge := .2 if key in self.look.dots else NEAR + .8) and a1 <= hi + edge:
                out[key] = []
            else:
                out[key] = [self._base(sub, b, 0, key)]
        keep, drop = sides if r + 1 < last else sides[::-1]
        for key, _, b in drop:  # Two rules would come to lie on each other
            if gridfind._covered([self._cross(q, down) for *_, q in keep], *self._cross(b, down)) > .95:
                out[key] = []
        return out

    def _rules_push(self, out):
        """Backgrounds and boxes of single cells go along with what is in them."""
        lane, into = self.lane
        where = {n: i for i, n in enumerate(lane)}
        for p, k, sub, b in self.rules:
            i = where.get(self._boxed(b)) if is_box(sub) and min(b[2] - b[0], b[3] - b[1]) > THIN else None
            if i is None:
                continue
            to = [i + (1 if into else -1)] + ([i] if into and i == 0 or not into and i == len(lane) - 1 else [])
            old = self.table.rect(lane[i])
            out[p.id, k] = []
            for j in to:
                if 0 <= j < len(lane):
                    new = self.rect(self._home(lane[j]))
                    fx = lambda v, far, new=new: new[2] + v - old[2] if far else new[0] + v - old[0]
                    fy = lambda v, far, new=new: new[3] + v - old[3] if far else new[1] + v - old[1]
                    out[p.id, k].append(self._spread(sub, b, fx, fy))

    def _rules_merge(self, out):
        down = self.op == "merge_down"
        one, two = (self.table.rect(n) for n in self.pair)
        at = one[3] if down else one[2]
        span = (one[0], one[2]) if down else (one[1], one[3])
        whole = _join((one, two))
        self.bare = {}  # Outlines that can no longer be stroked whole: {(piece, number): lines to stroke}
        found = False
        for p, k, sub, b in self.rules:
            n = self._boxed(b) if is_box(sub) and min(b[2] - b[0], b[3] - b[1]) > THIN else None
            if n in self.pair:
                found = True
                old = self.table.rect(n)
                out[p.id, k] = [] if n == self.pair[1] else [self._spread(sub, b, lambda v, far: whole[2] + v - old[2] if far else v, lambda v, far: whole[3] + v - old[3] if far else v)]
                continue
            if self._level(b, down, (p.id, k)) and abs(_mid(b)[1 if down else 0] - at) <= NEAR + .8:
                lo, hi = self._cross(b, down)
                if lo < span[1] - 1 and span[0] + 1 < hi:
                    found = True
                    out[p.id, k] = self._cut_to(sub, b, [s for s in ((lo, span[0]), (span[1], hi)) if s[1] - s[0] > 1.5], down)
                continue
            if p.op[:1] in b"SB" and not self._level(b, down):  # One outline with several sides
                ps = [q for _, v in sub for q in v]
                ps += ps[:1] if sub[-1][0] == "h" else []
                sides, hit = [], False
                for u, v in zip(ps, ps[1:]):
                    r = bounds((u, v))
                    if self._level(r, down) and self._cross(r, down)[1] - self._cross(r, down)[0] > 1 and abs(_mid(r)[1 if down else 0] - at) <= NEAR + .8:
                        lo, hi = self._cross(r, down)
                        if lo < span[1] - 1 and span[0] + 1 < hi:
                            hit = True
                            line = [("m", [r[:2]]), ("l", [r[2:]])]
                            sides += self._cut_to(line, r, [s for s in ((lo, span[0]), (span[1], hi)) if s[1] - s[0] > 1.5], down)
                            continue
                    sides.append([("m", [u]), ("l", [v])])
                if hit:
                    found = True
                    self.bare[p.id, k] = sides
        if not found:
            raise EditError(PLAIN)

    def _lines_of(self, n):
        """Drawn rules on the edges of cell n, the last drawn one last: [(piece, outline number, outline, bounds)]"""
        r = self.table.rect(n)
        touch = lambda b: b[0] <= r[2] + 4 and b[2] >= r[0] - 4 and b[1] <= r[3] + 4 and b[3] >= r[1] - 4
        return [x for x in self.rules if touch(x[3]) and (x[0].op[:1] in b"SB" or min(x[3][2] - x[3][0], x[3][3] - x[3][1]) <= THIN)]

    def _rules_split(self, out):
        """Adds a rule across the middle of the cell, drawn like one of its edges."""
        down = self.parts
        x0, y0, x1, y1 = self.rect(self._home(self.cell))
        m = (y0 + y1) / 2 if down else (x0 + x1) / 2
        found = self._lines_of(self.cell)
        inner = [x for x in found if not self._outer(x[3])] or found
        p, k, sub, b = max(inner, key=lambda x: (x[0].op[:1] in b"SB", x[0].id))
        last = max((q.id for q, _, s, c in self.rules if q.op[:1] in b"fB" and _in(self.table.rect(self.cell), c, 3)), default=0)  # A background drawn later would hide it
        if p.id < last:
            p, k, sub, b = max(found, key=lambda x: x[0].id)
            if p.id < last:
                raise EditError(PLAIN)
        if p.op[:1] in b"SB":
            self.more = p.id, b"S", [("m", [(x0, m) if down else (m, y0)]), ("l", [(x1, m) if down else (m, y1)])]
        else:
            t = min(b[2] - b[0], b[3] - b[1]) / 2
            self.more = p.id, p.op, ring((x0, m - t, x1, m + t) if down else (m - t, y0, m + t, y1))

    def _outer(self, b):
        t = self.table.box
        return b[3] - b[1] <= THIN and min(abs(b[1] - t[1]), abs(b[3] - t[3])) < 3 or b[2] - b[0] <= THIN and min(abs(b[0] - t[0]), abs(b[2] - t[2])) < 3

    # ----- everything else on the page -----
    def flow(self):
        """Decides how far what is outside the table moves. EditError Room if it does not fit and nothing was chosen."""
        t, (w, h) = self.table, self.size
        ys, more = self.y.at, self.y.to[-1] - self.y.at[-1]
        self.squeeze, self.brk = [], None
        if self.y.still:
            return
        self._sides()
        bottom = ys[-1]
        low = [i for i in self.rest if not i.stay and not i.out and _mid(i.box)[1] > bottom - 1 and i.box[1] > bottom - i.bit.box[3] + i.bit.box[1]]
        foot = self._footer([i for i in low], h)
        for i in foot:
            i.stay = True
        self.low = low = [i for i in low if not i.stay]
        end = max([bottom, *(i.box[3] for i in low)])
        self.pinned = [f for f in self.frames if f[3][3] - f[3][1] > h * .6 and f[3][3] > h * .85]
        tight = [f for f in self.frames if not any(f is q for q in self.pinned)]
        end = min(h, max([end, *(f[3][3] for f in tight if f[3][3] < h * .97)]))
        limit = max(h - 36, end)
        limit = min([limit, *(i.box[1] - 5 for i in foot), *(f[3][3] - 5 for f in self.pinned)])
        limit = max(limit, end)
        if more <= 0:
            if self._clash():
                for i in self.rest:
                    i.stay = True
                self.held_low = True
            return
        self.limit, over = limit, end + more - limit
        if over > .01 and self.how != "page":
            gaps = self._gaps(low, bottom)
            room = [(a, b, max(0, (b - a) - max(6, (b - a) * .3))) for a, b in gaps]
            all_ = sum(r[2] for r in room)
            k = min(1, over / all_) if all_ else 0
            self.squeeze = [(a, b, r * k) for a, b, r in room]
            over -= all_ * k
            if over > .01:
                spare = self._spare()
                rows, page = sum(spare.values()) >= over, self._break(more) is not None
                if self.how != "rows" or not rows:
                    raise Room(rows, page) if (rows or page) and not self.how else EditError(FULL)
                k, take, out = over / sum(spare.values()), 0, [self.y.to[0]]
                for i, v in enumerate(self.y.to[1:]):
                    take += spare.get(i, 0) * k
                    out.append(v - take)
                self.y.to = out
                self._lower()
        elif over > .01:
            self.brk = self._break(more)
            if self.brk is None:
                raise EditError(FULL)
        if self._clash():
            for i in self.rest:
                i.stay = i.stay and i in foot

    def _lower(self):
        """Puts contents into rows made lower."""
        self.put = {n: b.fit(self.rect(self._target(n)))[0] for n, b in self.blocks.items()}

    def _spare(self):
        """How much lower each row of the new table can be made: {row: height}"""
        n = len(self.y.to) - 1
        need = [12.] * n
        for k, block in self.blocks.items():
            spot = self._target(k)
            if not isinstance(spot, str) and spot[2] - spot[0] == 1:
                r = self.rect(spot)
                deep = block.fit(r)[1] + 2.5
                if abs(r[2] - r[0] - block.rect[2] + block.rect[0]) < .05:
                    deep = block.tall + 4.5
                need[spot[0]] = max(need[spot[0]], deep)
        for spot, k in self.fresh:
            if not isinstance(spot, str) and spot[2] - spot[0] == 1:
                size = next((b.size for m, b in self.blocks.items() if m == k), 10)
                need[spot[0]] = max(need[spot[0]], size * 1.35 + 2)
        for k, bits in self.held.items():
            c = self._home(k)
            if c[2] - c[0] == 1 and k not in self.gone:
                need[c[0]] = max([need[c[0]], *(b.box[3] - b.box[1] for b in bits if b.kind == "box")])
        for c in self.table.cells:  # Rows crossed by merged cells keep their height, so what is in those still fits
            if c.r1 - c.r0 > 1:
                for r in range(self.y.dn[c.r0], self.y.up[c.r1]):
                    need[r] = 1e9
        return {i: v for i in range(n) if (v := self.y.to[i + 1] - self.y.to[i] - need[i]) > .3}

    def _sides(self):
        """Keeps what stands beside the table in place, unless it begins lower than the change."""
        t = self.table
        first = next((a for a, i in zip(self.y.at, range(len(self.y.at))) if abs(self.y.to[self.y.up[i]] - a) > 1e-6 or abs(self.y.to[self.y.dn[i]] - a) > 1e-6), self.y.at[-1])
        if self.op == "row_delete":
            first = self.y.at[self.cut[2]]
        slack = lambda i: max(1, min(5, (i.box[2] - i.box[0]) * .15)) if i.bit.kind == "path" else 1  # A pattern behind the page may reach a little into the table
        by_side = lambda i: i.box[2] < t.box[0] + slack(i) or i.box[0] > t.box[2] - slack(i)
        beside = [i for i in self.rest if by_side(i)]
        beside.sort(key=lambda i: i.box[1])
        cells = [(o, k, o.rect(k)) for o in self.outer for k in range(len(o.cells))]
        sets = []
        for i in beside:
            home = next((r for o, k, r in cells if o.at(*_mid(i.box)) == k), None)
            if home:  # In a cell of a table around this one
                i.stay = home[1] < t.ys[-1] - 1
                continue
            on = []
            for g in sets:
                if i.box[1] < g[1] + 14:
                    g[3] = [b for b in g[3] if b[3] > i.box[1] - 14]  # Those that reach down to here. The rest come from above
                    if any(i.box[0] < b[2] + 40 and b[0] < i.box[2] + 40 for b in g[3]):
                        on.append(g)
            if on:
                g = max(on, key=lambda g: len(g[2]))
                for o in on:
                    if o is not g:
                        g[0], g[1] = min(g[0], o[0]), max(g[1], o[1])
                        g[2] += o[2]
                        g[3] += o[3]
                sets = [q for q in sets if q is g or not any(q is o for o in on)] if len(on) > 1 else sets
                g[0], g[1] = min(g[0], i.box[1]), max(g[1], i.box[3])
                g[2].append(i)
                g[3].append(i.box)
            else:
                sets.append([i.box[1], i.box[3], [i], [i.box]])
        end = t.ys[-1] - 1
        below = [i.box for i in self.rest if i.box[1] >= end and not by_side(i)]
        cut = hasattr(self, "cut") and self.cut[0] and self.op == "row_delete" and self.y.at[self.cut[2] + 1]
        for a, b, g, _ in sets:
            low = [i for i in g if i.box[1] >= end]
            joined = a < end and any(q[1] < i.box[3] - 1 and i.box[1] < q[3] - 1 and q[0] < i.box[2] + 30 and i.box[0] < q[2] + 30 for i in low for q in below)  # It begins the lines of what is below the table
            if joined:
                b = max((i.box[3] for i in g if i.box[1] < end), default=b)
            for i in g:
                if joined and i.box[1] >= end:
                    continue
                i.stay = a < first - .5 and b > first or a < end and b > t.ys[-1] + 1 or bool(cut) and first <= a < cut - 1
                if not i.stay and first <= a < end:
                    i.dy = self.y.move(a, self.y.dn) - a

    @staticmethod
    def _footer(low, h):
        """Page number or address line at the bottom, which stays."""
        low = sorted(low, key=lambda i: i.box[1])
        best, seen = [], 0
        for k, i in enumerate(low):
            if k and i.box[1] > h * .9 and i.box[1] - seen > 9:
                best = low[k:]
            elif not k and i.box[1] > h * .92:
                best = low
            seen = max(seen, i.box[3])
        return best

    @staticmethod
    def _gaps(low, start):
        out, at = [], start
        for a, b in sorted((i.box[1], i.box[3]) for i in low):
            if a > at + 1:
                out.append((at, a))
            at = max(at, b)
        return out

    def down(self, y):
        """Where height y below the table goes."""
        return y + self.y.to[-1] - self.y.at[-1] - sum(r * min(1, max(0, (y - a) / (b - a))) for a, b, r in self.squeeze)

    def drop(self, i):
        """How far down item i goes."""
        if i.stay or self.y.still:
            return 0
        if i.dy:
            return i.dy
        y = _mid(i.box)[1]
        if y >= self.y.at[-1]:
            return self.down(y) - y
        return self.y.move(y, self.y.dn) - y if y > self.y.at[0] else 0

    def _clash(self):
        """Whether what moves would come to lie on what stays."""
        stay, go = [i for i in self.rest if i.stay and i.bit.kind != "path"], [i for i in self.rest if not i.stay and i.bit.kind != "path" and abs(self.drop(i)) > .1]
        for i in go:
            d = self.drop(i)
            now = i.box[0], i.box[1] + d, i.box[2], i.box[3] + d
            if any(_meet(now, j.box, 1) and not _meet(i.box, j.box, 1) for j in stay):
                return True
        return False

    def _break(self, more):
        """Where the page is cut, in the new places, so that what is above fits. None if there is no such place."""
        t, y = self.table, self.y
        cuts = []
        for i in range(1, len(y.to) - 1):
            if not any(c[0] < i < c[2] for c in (self._home(n) for n in range(len(t.cells)))) and not any(isinstance(s, tuple) and s[0] < i < s[2] for s, _ in self.fresh):
                cuts.append(y.to[i])
        at = t.ys[-1]
        for a, b in sorted((i.box[1], i.box[3]) for i in self.low):
            if a > at + 1:
                cuts.append((at + a) / 2 + more)
            at = max(at, b)
        cuts = [c for c in cuts if c <= self.limit + .01 and c > y.to[0] + 5]
        if not cuts or self.outer:
            return None
        best = max(cuts)
        top = self._top()
        return best if at + more - best + top <= self.size[1] - 20 else None

    def _top(self):
        """Top margin of the page added."""
        tops = [i.box[1] for i in self.rest if not i.out] + [self.table.ys[0]]
        return min(max(30, min(tops)), 72)

    # ----- writing it down -----
    def places(self):
        """New places of everything as {piece: [...]}: text and pictures with their transforms, paths and clips with their outlines."""
        texts, moves, paths = defaultdict(list), {}, defaultdict(dict)
        self.ways = {}  # {(path, outline number): its transform}, for what is not a rule
        for i in self.rest:  # What lies off the paper stays there
            i.stay = i.stay or i.out
        for p in self.pieces:
            if p.kind == "image":
                moves[p.id] = ONE
        for n, bits in self.held.items():
            for b in bits:
                if n in self.gone:
                    if b.kind == "text":
                        texts[b.key].append((*b.part, None))
                    elif b.kind == "image":
                        moves[b.key] = None
                    elif b.kind == "path":
                        paths[b.key].update({k: [] for k in b.part})
        for n, put in self.put.items():
            for key, a, b, move in put:
                p = self.by[key]
                if p.kind == "text":
                    texts[key].append((a, b, move))
                elif p.kind == "image":
                    moves[key] = move
                else:
                    for k in a:
                        self.ways[key, k] = move
                        paths[key][k] = [[(c, [move.at(*q) for q in ps]) for c, ps in p.subs[k]]]
        for i in self.rest:
            b, move = i.bit, Fixed(ONE) if i.stay else shift(0, self.drop(i))
            if b.kind == "text":
                texts[b.key].append((*b.part, move))
            elif b.kind == "image":
                moves[b.key] = move
            elif b.kind == "path":
                for k in b.part:
                    self.ways[b.key, k] = move
                    paths[b.key][k] = (Pinned if i.stay else list)([[(c, [move.at(*q) for q in ps]) for c, ps in self.by[b.key].subs[k]]])
        for (key, k), subs in self.rules_now().items():
            paths[key][k] = subs
        for p, k, sub, b in self.frames:
            held = any(q[0] is p and q[1] == k for q in getattr(self, "pinned", ()))
            paths[p.id][k] = (Pinned if held else list)([self._framed(sub, b, held)])
        for key, k in self.kill:
            texts[key] = [part for a, b, m in texts[key] for part in ((a, min(b, k), m), (k, k + 1, None) if a <= k < b else (0, 0, None), (max(a, k + 1), b, m)) if part[1] > part[0]]
        for key in texts:
            texts[key].sort(key=lambda t: t[0])
        return texts, moves, paths

    def _framed(self, sub, b, pinned):
        """An outline around the table: what is below the change moves, the rest stays."""
        y = self.y
        if y.still or pinned:
            return sub

        inner = b[1] >= y.at[0] - 1 and b[3] <= y.at[-1] + 1
        end = 14 if inner and y.at[-1] - y.at[0] > 40 else 0  # Round corners keep their shape

        def go(v):
            if v <= y.at[0] or v < b[1] + end:
                return v
            if end and v > b[3] - end:
                return self.down(y.at[-1]) - y.at[-1] + v
            return self.down(v) if v >= y.at[-1] - NEAR else y.move(v, y.dn)
        return [(k, [(q[0], go(q[1])) for q in ps]) for k, ps in sub]

    def clips(self, texts, moves, paths):
        """New outlines of clips and forms' edges: {piece: outlines}. A clip goes along with what is drawn under it."""
        under, out, spread = defaultdict(list), {}, {}
        for p in self.pieces:
            for c in p.clips:
                under[c].append(p)
        spots = {(b.key, b.part): n for n, bits in self.held.items() for b in bits if b.kind != "box"}
        home = defaultdict(set)
        for (key, _), n in spots.items():
            home[key].add(n)
        for i in self.rest:
            if i.bit.kind != "box":
                home[i.bit.key].add(("down", round(self.drop(i), 4)))
        for key in [*(p.id for p, *_ in [*self.rules, *self.frames]), *(p.id for p in self.pieces if p.kind == "shade")]:
            home[key].add("rule")
        for p in self.pieces:
            if not (p.kind == "clip" or p.kind == "form" or p.kind == "path" and p.extra):
                continue
            owners = set().union(*(home[q.id] for q in under[p.id])) if under[p.id] else set()
            box = outline_box([c for s in p.subs for c in s])
            box = box if p.kind != "form" else p.box
            page = 0, 0, *self.size
            if _in(page, box, 1) or not owners:
                continue
            if len(owners) == 1:
                own = next(iter(owners))
                if isinstance(own, tuple):
                    out[p.id] = self._shifted(p.subs, own[1])
                    continue
                if isinstance(own, int):
                    if own in self.gone:
                        continue
                    r = self.table.rect(own)
                    if _in(box, r, 4):
                        new = self.rect(self._target(own))
                        if abs(new[2] - new[0] - r[2] + r[0]) < .05 and abs(new[3] - new[1] - r[3] + r[1]) < .05 and own not in self.goes:
                            out[p.id] = [[(c, [(x + new[0] - r[0], y + new[1] - r[1]) for x, y in ps]) for c, ps in s] for s in p.subs]
                        else:
                            out[p.id] = [ring(new)]
                        continue
            out[p.id] = [self._clip(s) for s in p.subs]
            if not p.odd and len(p.subs) == 1 and is_box(p.subs[0]):
                out[p.id] = [ring(self._holding(outline_box(out[p.id][0]), box, under[p.id], texts, moves, paths, spread))]
        for p in self.pieces:  # A gradient fills its clip, so it takes the new shape of it
            clip = p.kind == "shade" and next((c for c in reversed(p.clips) if c in out), None)
            if clip:
                a, b = (outline_box([c for s in subs for c in s]) for subs in (self.by[clip].subs, out[clip]))
                k, m = ((b[i + 2] - b[i]) / max(a[i + 2] - a[i], .01) for i in (0, 1))
                moves[p.id] = Mat((k, 0, 0, m, b[0] - a[0] * k, b[1] - a[1] * m)) if min(k, m) > .001 else None
        return out

    @staticmethod
    def _holding(new, old, inside, texts, moves, paths, spread):
        """Clip new made as large as it takes to hold what clip old let be seen. Letters that were clipped away and come out by this are found later and left out."""
        boxes = [new] if new[2] - new[0] > .5 and new[3] - new[1] > .5 else []
        for p in inside:
            if p.id not in spread:
                spread[p.id] = None
                seen = tuple(_cap(p.box, p.see))
                if p.kind == "text":
                    bs = []
                    for a, b, m in texts.get(p.id) or [(0, len(p.glyphs), ONE)]:
                        for g in p.glyphs[a:b] if m else ():
                            if not g.lost:  # Of a letter that is cut, only the part that shows, less the margin given below
                                x0, y0, x1, y1 = m.rect(tuple(_cap(g.box, p.hole)))
                                k = 0 if _in(g.box, p.hole) else .5
                                bs.append((x0 + .5 - k, y0 + .5 - k, x1 - .5 + k, y1 - .5 + k))
                    spread[p.id] = _join(bs) if bs else None
                elif p.kind == "image" and moves.get(p.id, ONE):
                    spread[p.id] = tuple(moves.get(p.id, ONE).rect(seen))
                elif p.kind == "path":
                    if _in(p.box, p.see, 1):
                        bs = [outline_box(s) for k, sub in enumerate(p.subs) for s in paths.get(p.id, {}).get(k, [sub])]
                        spread[p.id] = _join(bs) if bs else None
                    elif not all(map(is_box, p.subs)):  # More of a drawing would be seen
                        spread[p.id] = False
            if spread[p.id] is False:
                return new
            if spread[p.id]:
                b = spread[p.id]
                boxes.append((b[0] - .5, b[1] - .5, b[2] + .5, b[3] + .5))
        return _join(boxes) if boxes else new

    def edges(self, r):
        """Where the edges of rectangle r, the part of the page that shows, go with the rules at the same places."""
        x, y = self.x, self.y
        a, c = (x.move(v, s) if x.at[0] < v < x.at[-1] else v for v, s in ((r[0], x.dn), (r[2], x.up)))
        go = lambda v, s: v if y.still or v <= y.at[0] else self.down(v) if v >= y.at[-1] else y.move(v, s)
        return a, go(r[1], y.dn), c, go(r[3], y.up)

    def _shifted(self, subs, dy):
        return [[(c, [(x, y + dy) for x, y in ps]) for c, ps in s] for s in subs]

    def _clip(self, sub):
        """A clip over several things: its edges go where the rules at the same place go."""
        b, t = outline_box(sub), self.table.box
        grow = 0
        if self.op in OPS:
            down, k, ref = self.cut
            ax, (a0, a1) = (self.y if down else self.x), self._along(b, down)
            grow = 1 if k == ref + 1 and ax.near(a1) == k else -1 if k == ref and ax.near(a0) == k else 0
        if _in(b, t, 6) and upright(sub):
            return self._base(sub, b, grow)
        y = self.y

        def go(v, far):
            if y.still or v <= y.at[0] - NEAR:
                return v
            if v >= y.at[-1] - NEAR:
                return self.down(v)
            return y.move(v, (y.dn if grow > 0 else y.up) if far else (y.up if grow < 0 else y.dn))
        return self._spread(sub, b, lambda v, far: v, go)

    def where(self):
        """{key of a box: None or (0 or 1, rectangle)}, and the same for places on the page."""
        out = {}
        for n, bits in self.held.items():
            for b in bits:
                if b.kind == "box":
                    off = b.key[1] != "mask" and not _meet(b.box, (0, 0, *self.size))  # What lies off the paper stays there
                    out[b.key[0]] = b.box if off else None if n in self.gone else self._box_in(n, b)
        for i in self.rest:
            if i.bit.kind == "box":
                key, kind = i.bit.key
                r = i.box
                if kind != "mask" and i.out:
                    out[key] = r
                elif kind in ("mask", "cover") and _meet(r, self.table.box, 1):  # A cover over several cells stretches with them
                    a, b = self.y.span(r[1], r[3]) if r[3] <= self.y.at[-1] + NEAR else (self.y.move(r[1], self.y.dn) if r[1] > self.y.at[0] else r[1], self.down(r[3]))
                    c, d = self.x.span(r[0], r[2]) if _in((r[0], 0, r[2], 0), (self.x.at[0], 0, self.x.at[-1], 0), 3) else (r[0], r[2])
                    out[key] = c, a, d, b
                else:
                    d = self.drop(i)
                    out[key] = r[0], r[1] + d, r[2], r[3] + d
        return out

    def _box_in(self, n, bit):
        r, old, new = bit.box, self.table.rect(n), self.rect(self._target(n))
        kind = bit.key[1]
        if abs(new[2] - new[0] - old[2] + old[0]) < .05 and abs(new[3] - new[1] - old[3] + old[1]) < .05:
            dx, dy = new[0] - old[0], new[1] - old[1]
        elif kind in ("mask", "cover"):
            fx, fy = (lambda v: new[0] + (v - old[0]) * (new[2] - new[0]) / (old[2] - old[0])), (lambda v: new[1] + (v - old[1]) * (new[3] - new[1]) / (old[3] - old[1]))
            return fx(r[0]), fy(r[1]), fx(r[2]), fy(r[3])
        else:
            w, h = r[2] - r[0], r[3] - r[1]
            if kind == "field" and w > new[2] - new[0] + 1:  # A field cannot be made narrower without changing how its value looks
                raise EditError(TIGHT)
            off = abs(sum(_mid(r)[:1]) - _mid(old)[0]) < 3
            x = _mid(new)[0] - w / 2 if off else new[0] + r[0] - old[0]
            x = max(new[0] + min(0, r[0] - old[0]), min(x, new[2] - w - max(0, min(2, old[2] - r[2])))) if w < new[2] - new[0] else new[0] + (new[2] - new[0] - w) / 2
            y = _mid(new)[1] - h / 2 if abs(_mid(r)[1] - _mid(old)[1]) < 4 else min(new[1] + r[1] - old[1], max(new[1], new[3] - h))
            dx, dy = x - r[0], y - r[1]
        return r[0] + dx, r[1] + dy, r[2] + dx, r[3] + dy


class _More(Exception):
    """The last cell of the row or column is not empty, so another is needed first."""

    def __init__(self, down):
        self.down = down


# ---------- Pages ----------
class _Side:
    """The part of the page that stays (first) or goes to the page added."""

    def __init__(self, brk, first, top):
        self.brk, self.first, self.dy = brk, first, 0 if first else top - brk if brk is not None else 0

    def here(self, y, fixed=False):
        return self.brk is None or (fixed or y <= self.brk) == self.first

    def outline(self, sub, fixed=False, slack=.6):
        """Outline sub cut to this part. None if nothing of it is here. slack is how near the break it may end and still leave its edge on the other side, as rules do."""
        if self.brk is None or fixed:
            return sub if self.brk is None or self.first else None
        b = outline_box(sub)
        if (b[1] > self.brk + slack if self.first else b[3] < self.brk - slack):
            return None
        f = (lambda y: min(y, self.brk) if b[3] > self.brk + .6 else y) if self.first else (lambda y: (max(y, self.brk) if b[1] < self.brk - .6 else y) + self.dy)
        return [(k, [(x, f(y)) for x, y in ps]) for k, ps in sub]


def _plan(job, side, texts, moves, paths, clips):
    """The Plan for one page, and the letters expected on it [(code, x, y, letter)]."""
    plan, want = pageink.Plan(), []
    down = shift(0, side.dy)
    paper = 0, 0, *job.size

    def edge(p, way):
        """Rectangle that must hold what is written of piece p, None if nothing of it is cut off now, or an empty one if none of it shows. way is None for rules."""
        half = p.wide / 2 if p.op[:1] in b"SB" and p.kind == "path" else 0
        b = p.box[0] - half, p.box[1] - half, p.box[2] + half, p.box[3] + half
        by_paper = not _in(tuple(_cap(b, p.hole)), paper, .5)
        if not by_paper and (way is None or _in(b, p.hole, .5 + half) or not any(c in clips for c in p.clips)):
            return None
        if not _meet(b, p.see):
            return ()
        r = way.rect(tuple(p.see)) if way else job.edges(p.see)
        return r[0], r[1] + side.dy, r[2], r[3] + side.dy
    bare, more = getattr(job, "bare", {}), getattr(job, "more", None)
    for p in job.pieces:
        if p.kind == "text":
            parts = []
            for a, b, move in texts.get(p.id) or [(0, len(p.glyphs), ONE)]:
                for g0, g1, m in _by_side(p.glyphs, a, b, move, side):
                    m = m and m * down
                    parts.append((g0, g1, m))
                    if m is not None:
                        want += [(g.code, *m.at(*g.o), g) for g in p.glyphs[g0:g1]]
            if any(m is None or not same(m, ONE) for *_, m in parts):
                if len({m and tuple(m) for *_, m in parts}) == 1:
                    plan.move[p.id] = parts[0][2]
                else:
                    plan.text[p.id] = parts
        elif p.kind == "image":
            move = moves.get(p.id, ONE)
            seen = tuple(_cap(p.box, p.see))
            if move is not None and not side.here(_mid(move.rect(seen))[1], isinstance(move, Fixed)) and not (side.first and _in(job.table.box, seen, 2)):
                move = None
            move = move and move * down
            hold = edge(p, moves.get(p.id, ONE)) if move is not None else None
            if hold == ():
                move = None
            if move is None or not same(move, ONE) or hold and any(c in clips for c in p.clips):
                plan.move[p.id] = move
                if hold and move is not None:
                    plan.crop[p.id] = hold
        elif p.kind == "shade":
            if p.id in moves or side.dy:
                move = moves.get(p.id, ONE)
                plan.move[p.id] = move and move * down
        elif p.kind == "path":
            subs, sides, changed = [], [], False
            for k, sub in enumerate(p.subs):
                goal = paths[p.id].get(k, [sub]) if p.id in paths else [sub]
                b = outline_box(sub)
                slack = .6 if p.op[:1] == b"S" or min(b[2] - b[0], b[3] - b[1]) <= THIN else .05  # A filled shape would leave a line of its color
                new = [s for s in (side.outline(s, isinstance(goal, Pinned), slack) for s in goal) if s is not None]
                if (p.id, k) in bare:
                    changed = True
                    if p.op[:1] == b"B":
                        sides.append((k, new))
                    subs += [("bare", s) for s in map(side.outline, bare[p.id, k]) if s is not None]
                    continue
                changed |= len(new) != 1 or not all(abs(u - v) < 1e-6 for (_, a), (_, b) in zip(new[0], sub) for q, r in zip(a, b) for u, v in zip(q, r))
                subs += [("whole", s) for s in new]
            if more and more[0] == p.id:
                line = side.outline(more[2])
                changed |= line is not None
            if changed:
                if p.pattern:
                    raise unsure("pattern")
                fill = b"f*" if p.op.endswith(b"*") else b"f"
                jobs = [(fill, [s for _, new in sides for s in new])] if sides else []
                jobs += [(p.op, [s for how, s in subs if how == "whole"]), (b"S", [s for how, s in subs if how == "bare"])]
                if more and more[0] == p.id and line is not None:
                    jobs.append((more[1], [line]))
                plan.path[p.id] = [j for j in jobs if j[1]]
                ways = {tuple(w) if (w := job.ways.get((p.id, k))) else None for k in range(len(p.subs))}
                lines = None in ways and (p.op == b"S" or all(min(b[2] - b[0], b[3] - b[1]) <= THIN for b in map(outline_box, p.subs)))  # Rules hold nothing to hide
                hold = edge(p, Mat(ways.pop()) if len(ways) == 1 and None not in ways else None) if not lines else None
                if hold == ():
                    plan.path[p.id] = []
                elif hold:
                    plan.crop[p.id] = hold
        if p.id in clips or side.brk is not None and (p.kind in ("clip", "form") or p.kind == "path" and p.extra):
            subs = [[(c, [(x, y + side.dy) for x, y in ps]) for c, ps in s] for s in clips.get(p.id, p.subs)]
            if p.kind == "form" and subs and all(same(a, b) for s, q in zip(subs, p.subs) for (_, u), (_, v) in zip(s, q) for a, b in zip(u, v)):
                continue
            plan.clip[p.id] = subs
        if p.kind == "path" and p.extra and p.id in plan.path and p.id not in plan.clip:
            plan.clip[p.id] = p.subs
    _masks(job, plan)
    job.sheet.forget(plan)
    _forms(job, plan)
    return plan, want


def _by_side(gs, a, b, move, side):
    """Letters a to b in groups that are on this page or not."""
    if move is None or side.brk is None:
        return [(a, b, move)]
    out = []
    for k in range(a, b):
        here = side.here(move.at(*gs[k].mid)[1], isinstance(move, Fixed))
        if out and (out[-1][2] is not None) == here:
            out[-1][1] = k + 1
        else:
            out.append([k, k + 1, move if here else None])
    return [tuple(x) for x in out]


def _masks(job, plan):
    """A soft mask goes along with what is drawn through it. If that is moved in different ways, the change is not made."""
    for m in (p for p in job.pieces if p.kind == "mask"):
        ways = []
        for p in job.pieces:
            if m.id in p.masks and p.kind in ("text", "image", "path", "shade") and plan.path.get(p.id) != []:
                if p.id in plan.text or p.id in plan.path and not _slid(p, plan.path[p.id]):
                    raise unsure("mask fine")
                ways.append(plan.move.get(p.id, _slid(p, plan.path[p.id]) if p.id in plan.path else ONE))
        ways = [w for w in ways if w is not None]
        if any(not same(w, ways[0]) for w in ways):
            raise unsure("mask ways")
        if ways and not same(ways[0], ONE):
            plan.move[m.id] = ways[0]


def _slid(p, jobs):
    """The shift, if a path was only moved."""
    if len(jobs) != 1 or len(jobs[0][1]) != len(p.subs):
        return None
    a, b = outline_box(p.subs[0]), outline_box(jobs[0][1][0])
    dx, dy = b[0] - a[0], b[1] - a[1]
    ok = all(abs(x + dx - u) < 1e-6 and abs(y + dy - v) < 1e-6 for s, t in zip(p.subs, jobs[0][1]) for (_, q), (_, r) in zip(s, t) for (x, y), (u, v) in zip(q, r))
    return shift(dx, dy) if ok else None


def _forms(job, plan):
    """A form that moves as a whole is drawn elsewhere instead of being copied."""
    for f in (p for p in job.pieces if p.kind == "form"):
        inside = [p for p in job.pieces if f.id < p.id <= f.end]
        ways = []
        for p in inside:
            if p.kind in ("form", "clip"):
                continue
            if p.id in plan.text:
                break
            way = plan.move.get(p.id, ONE) if p.id not in plan.path else _slid(p, plan.path[p.id]) or False
            if way is False or ways and (way is None) != (ways[0] is None) or ways and way is not None and not same(way, ways[0]):
                break
            ways.append(way)
        else:
            if ways and (ways[0] is None or not same(ways[0], ONE)):
                for k in range(f.id, f.end + 1):
                    for d in (plan.move, plan.path, plan.text, plan.clip, plan.crop):
                        d.pop(k, None)
                plan.move[f.id] = ways[0]
                paper = 0, 0, *job.size
                if ways[0] and any(not _in(tuple(_cap(p.box, p.hole)), paper, .5) for p in inside if p.box):
                    plan.crop[f.id] = tuple(ways[0].rect(paper))


# ---------- Covers ----------
class _Hides:
    """What hides things drawn before it: pictures and filled areas. Rules are too thin to, and the bounds of a letter drawn as an outline tell nothing."""

    def __init__(self, pieces):
        self.by = []  # [(number, outline number or None, rectangle)]
        for p in pieces:
            if p.kind == "image":
                self.by.append((p.id, None, tuple(_cap(p.box, p.see))))
            elif p.kind == "path" and p.op[:1] in b"fFB" and p.solid:
                self.by += [(p.id, k, tuple(_cap(outline_box(s), p.see))) for k, s in enumerate(p.subs) if is_box(s) or not p.flat and len(s) < 16 and min(p.box[2] - p.box[0], p.box[3] - p.box[1]) > 8]
        self.by = [h for h in self.by if h[2][2] - h[2][0] > 2 and h[2][3] - h[2][1] > 2]
        self.ids = [h[0] for h in self.by]
        self.at = np.array([h[2] for h in self.by] or np.zeros((0, 4)), float)

    def over(self, k, b, slack):
        """Those drawn after piece k that hold rectangle b."""
        i = bisect_right(self.ids, k)
        at = self.at[i:]
        return [self.by[i + j] for j in np.flatnonzero((at[:, 0] <= b[0] + slack) & (at[:, 1] <= b[1] + slack) & (at[:, 2] >= b[2] - slack) & (at[:, 3] >= b[3] - slack))] if len(at) else []

    def near(self, k, b):
        """Rectangles of those drawn after piece k that meet rectangle b."""
        at = self.at[bisect_right(self.ids, k):]
        return at[(at[:, 0] < b[2]) & (at[:, 1] < b[3]) & (at[:, 2] > b[0]) & (at[:, 3] > b[1])] if len(at) else at


class _Seen:
    """Where the things on the page and what covers them went. Rectangles are those before the page is cut in two; the page (0 or 1) is told apart."""

    def __init__(self, job, texts, moves, paths, side, where):
        self.job, self.texts, self.moves, self.paths, self.side, self.where = job, texts, moves, paths, side, where
        self.ruled = {(p.id, k) for p, k, *_ in [*job.rules, *job.frames]}

    def page(self, r, fixed=False):
        return 0 if self.side.here(_mid(r)[1], fixed) else 1

    def things(self):
        """(piece number, what is seen of it, its transform or None if it is taken out) of pictures and drawings."""
        for p in self.job.pieces:
            if p.kind == "image":
                move = self.moves.get(p.id, ONE)
                yield p.id, tuple(_cap(p.box, p.see)), Fixed(ONE) if p.id in self.job.backs else move
        for bits in [*self.job.held.values(), [i.bit for i in self.job.rest]]:
            for b in bits:
                if b.kind == "path" and not (p := self.job.by[b.key]).op[:1] == b"f" or b.kind == "path" and not gridfind.white(p.fill):  # Nothing is told by a white area
                    yield b.key, tuple(_cap(b.box, self.job.by[b.key].see)), self.job.ways.get((b.key, b.part[0]))

    def backgrounds(self):
        """(piece number, what is seen of it, where it goes) of the colored areas that belong to cells."""
        for p, k, _, b in self.job.rules:
            if p.op[:1] in b"fB" and min(b[2] - b[0], b[3] - b[1]) > THIN:
                yield p.id, tuple(_cap(b, p.see)), self.cover(p.id, k)

    def letters(self, p):
        """(what is seen of a letter, its transform, its bounds without the edge of the paper) for the letters of text p that stay."""
        for a, b, move in self.texts.get(p.id) or [(0, len(p.glyphs), ONE)]:
            for g in p.glyphs[a:b] if move else ():
                if g.c.strip() and not g.lost:
                    yield tuple(_cap(g.box, p.see)), move, tuple(_cap(g.box, p.hole))

    def cover(self, i, k):
        """Rectangles [(page, rectangle)] a picture or a filled area is at after the change."""
        p = self.job.by[i]
        if k is None:
            move = self.moves.get(i, ONE)
            return [(self.page(q, isinstance(move, Fixed)), q) for q in [tuple(move.rect(tuple(_cap(p.box, p.see))))]] if move else []
        subs, way = self.paths.get(i, {}).get(k, [p.subs[k]]), self.job.ways.get((i, k))
        out = [(self.page(q, isinstance(subs, Pinned)), q) for q in map(outline_box, subs)]
        if not _in(p.box, p.see, .5):  # It is cut where the paper ended
            hold = tuple(way.rect(tuple(p.see))) if way else self.job.edges(p.see)
            out = [(n, tuple(_cap(q, hold))) for n, q in out]
        return out


def _holds(covers, page, r):
    """Whether rectangle r of a page is under covers [(page, rectangle)]."""
    near = [c for n, c in covers if n == page and _meet(c, r)]
    if any(_in(r, c, .1) for c in near):
        return True
    if len(near) < 2:
        return False
    xs, ys = ([lo + .1 + (hi - lo - .2) * k / 16 for k in range(17)] for lo, hi in ((r[0], r[2]), (r[1], r[3])))
    return all(any(c[0] <= x <= c[2] and c[1] <= y <= c[3] for c in near) for x in xs for y in ys)


def _inside(q, r, how):
    """The part of annotation rectangle q that is filled. r is what it was before, and how is (width of the empty rim at each side, whether it is round or the like)."""
    if not how:
        return tuple(q)
    a, b, c, d = how[0]
    x, y = (q[2] - q[0]) / max(r[2] - r[0], .01), (q[3] - q[1]) / max(r[3] - r[1], .01)
    return q[0] + a * x, q[1] + b * y, q[2] - c * x, q[3] - d * y


def _rim(part, cover, move):
    """Where part, which was under cover, went, with some of the rim there was around it. Without any, its edge would show through."""
    a, b, c, d = move.rect(part)
    m = [max(0, min(.6, v)) for v in (part[0] - cover[0], part[1] - cover[1], cover[2] - part[2], cover[3] - part[3])]
    return a - m[0], b - m[1], c + m[2], d + m[3]


def _still_hidden(seen):
    """Whatever was under a picture, a filled area, a cover of the user or an annotation must be under it after the change, and nothing else may come under a cover."""
    job, hides = seen.job, _Hides(seen.job.pieces)
    size = lambda r: r[2] - r[0] > .5 and r[3] - r[1] > .5
    masks = [(k, r) for k, r, kind in job.boxes if kind == "mask"]
    top = masks + [(k, r) for k, r, _ in job.boxes if k in job.solid]
    top = [(k, r, [(seen.page(q, k in job.stuck), q)] if (q := seen.where[k]) else []) for k, r in top]
    top = [(k, _inside(r, r, job.solid.get(k)), [(n, _inside(q, r, job.solid.get(k))) for n, q in new]) for k, r, new in top]
    shaped = {k for k, how in job.solid.items() if how[1]}
    middle = lambda new: [(n, (q[0] + (q[2] - q[0]) * .15, q[1] + (q[3] - q[1]) * .15, q[2] - (q[2] - q[0]) * .15, q[3] - (q[3] - q[1]) * .15)) for n, q in new]  # What a circle holds for sure
    along = lambda new, c, move: any(max(abs(a - b) for a, b in zip(q, move.rect(c))) < .2 for _, q in new)  # The cover went the same way as the thing under it
    kinds = {k for k, _ in masks}
    known = {}

    def check(i, r, move, whole=None):
        """i is the number of the thing, None for what lies above the page content. whole is a letter that the edge of the paper may cut: all of it may show after the change."""
        cut = whole and not _in(whole, r, .3)
        if not size(r):
            return
        fixed = isinstance(move, Fixed)
        if job.brk is not None and move and not fixed and (now := move.rect(r))[1] < job.brk - .3 and now[3] > job.brk + .3 and (i is not None and job.hides_at(i, r, hides) or any(_meet(r, c) for _, c, _ in top)):
            raise unsure("cover cut in two")
        if i is not None and move:
            at = job.hides_at(i, r, hides)
            for j, k, c in at:
                part = tuple(_cap(r, c))
                if not size(part):
                    continue
                now = tuple(move.rect(whole)) if cut else _rim(part, c, move)
                if (j, k) not in known:
                    known[j, k] = seen.cover(j, k)
                covers = known[j, k]
                if job.shaped(j, k):
                    if not cut and along(covers, c, move):
                        continue
                    covers = known[j, k] = middle(covers)
                if not _holds(covers, seen.page(now, fixed), now):
                    if not (i in job.backs and job.plain(i, part)) and not _holds([q for a, b, _ in at for q in known.setdefault((a, b), seen.cover(a, b))], seen.page(now, fixed), now):
                        raise unsure("picture shows")
        for k, c, new in top:
            part = tuple(_cap(r, c))
            if size(part) and move:
                now = tuple(move.rect(whole)) if cut else _rim(part, c, move)
                if not cut and k in shaped and along(new, c, move):
                    continue
                if not _holds(middle(new) if k in shaped else new, seen.page(now, fixed), now) and not _holds([q for a, _, q in top for q in (middle(q) if a in shaped else q)], seen.page(now, fixed), now):
                    raise EditError(HIDDEN)
            if k in kinds and move and new:
                box = tuple(move.rect(r))
                on = tuple(_cap(box, new[0][1])) if new[0][0] == seen.page(box, fixed) else (0, 0, 0, 0)
                if on[2] - on[0] > 1.2 and on[3] - on[1] > 1.2 and not (size(part) and _in(on, tuple(move.rect(part)), 1.2)):  # Something would be covered, and so erased on saving
                    raise EditError(HIDDEN)
    for i, r, move in seen.things():
        check(i, r, move)
    for i, r, new in seen.backgrounds():  # One that is hidden whole stays hidden
        over = [(j, k) for j, k, c in job.hides_at(i, r, hides) if _in(r, c, .1)] if size(r) else ()
        if over and not all(_holds([q for a in over for q in seen.cover(*a)], n, tuple(_cap(q, (0, -1e6, job.size[0], 1e6)))) for n, q in new):
            raise unsure("picture shows")
        for k, c, now in top if size(r) else ():
            if _in(r, c, .1) and not all(_holds(now, n, q) for n, q in new):
                raise EditError(HIDDEN)
    if top or len(hides.ids):
        for p in job.pieces:
            if p.kind == "text" and p.glyphs and (top or len(hides.near(p.id, p.box))):
                for r, move, whole in seen.letters(p):
                    check(p.id, r, move, whole)
    for k, r, kind in job.boxes if masks else ():
        if kind != "mask" and k not in job.solid:
            new = seen.where[k]
            check(None, r, new and shift((new[0] + new[2] - r[0] - r[2]) / 2, (new[1] + new[3] - r[1] - r[3]) / 2))


def _covered(pieces):
    """For each letter, whether something drawn later hides it."""
    hides, out = _Hides(pieces), []
    for p in pieces:
        if p.kind == "text" and p.glyphs:
            later = [tuple(r) for r in hides.near(p.id, p.box)]
            out += [any(r[0] <= x <= r[2] and r[1] <= y <= r[3] for r in later) for x, y in (g.mid for g in p.glyphs)] if later else [False] * len(p.glyphs)
    return out


def _share(b, see):
    """How much of box b shows through see, from 0 to 1."""
    w, h = b[2] - b[0], b[3] - b[1]
    c = _cap(b, see)
    return (c[2] - c[0]) * (c[3] - c[1]) / (w * h) if w > .01 and h > .01 else 1


def _check(doc, n, want, job):
    """Reads the written page back and compares it with what was planned. Returns letters that would come out from behind a clip."""
    sheet = pageink.Sheet(doc, n)
    pieces = sheet.read()
    now = [g for p in pieces if p.kind == "text" for g in p.glyphs]
    share = lambda ps: (_share(g.box, p.hole) if g.c.strip() else 1 for p in ps if p.kind == "text" for g in p.glyphs)
    was = dict(zip((id(g) for p in job.pieces if p.kind == "text" for g in p.glyphs), share(job.pieces)))
    if len(now) != len(want) or sheet.lost:
        raise unsure("letters count")
    before = dict(zip((id(g) for p in job.pieces if p.kind == "text" for g in p.glyphs), job.hidden))
    bad = set()
    for g, hid, part, (code, x, y, old) in zip(now, _covered(pieces), share(pieces), want):
        if g.code != code or abs(g.o[0] - x) + abs(g.o[1] - y) > .3:
            raise unsure("letter moved")
        if hid != before[id(old)]:
            raise unsure("letter hidden")
        if old.lost and not g.gone:
            bad.add(id(old))
        elif g.gone and not old.lost and g.c.strip():
            raise unsure("letter clipped")
        elif not old.lost and part > was[id(old)] + .2:
            raise unsure("letter uncovered")
    return bad


# ---------- Annotations, fields, links and bookmarks ----------
def _notes(page):
    """[(key, rectangle on screen, kind)] of what lies on the page without being part of its content, and {key: (width of the empty rim at each side, whether
    it is round or the like)} of those that hide what is under them."""
    from .engine import _flags, covers
    doc, out, solid = page.parent, [], {}
    turn = page.rotation_matrix
    for x, kind, _ in page.annot_xrefs():
        v = _nums(_value(doc, x, "Rect"))[:4]
        if x and len(v) == 4 and kind != fitz.PDF_ANNOT_POPUP:
            r = (fitz.Rect(v).normalize() * page.transformation_matrix * turn).normalize()
            if page.rotation and page.cropbox != page.mediabox:
                r = pageink._Page(doc, page.number).to.rect(fitz.Rect(v).normalize())
            shows, known = not _flags(doc, x) & 2, lambda k: _nums(_value(doc, x, k))
            filled = bool(known("IC")) and (known("CA") or [1])[0] > .99
            if shows and (kind in (fitz.PDF_ANNOT_SQUARE, fitz.PDF_ANNOT_CIRCLE, fitz.PDF_ANNOT_POLYGON) and filled or kind in (fitz.PDF_ANNOT_STAMP, fitz.PDF_ANNOT_FREE_TEXT)):
                rim = known("RD")
                rim = (max(rim),) * 4 if len(rim) == 4 else (0, 0, 0, 0)  # The same all round, whichever way the page is turned
                solid["note", x] = rim, kind not in (fitz.PDF_ANNOT_SQUARE, fitz.PDF_ANNOT_FREE_TEXT)
            if kind in (fitz.PDF_ANNOT_SQUARE, fitz.PDF_ANNOT_CIRCLE):
                out.append((("note", x), tuple(r), "cover"))
                continue
            out.append((("note", x), tuple(r), "field" if kind == fitz.PDF_ANNOT_WIDGET else "link" if kind == fitz.PDF_ANNOT_LINK else "note"))
    if any(kind == "field" for *_, kind in out):
        solid |= {("note", w.xref): ((0, 0, 0, 0), False) for w in page.widgets() or [] if covers(w)}
    return out, solid


def _slide(doc, x, by):
    """Moves annotation x. by is (right, up) in the coordinates of the file."""
    dx, dy = by
    spell = lambda v: " ".join(f"{a + (dy if k % 2 else dx):.4f}" for k, a in enumerate(v))
    for k in ("Rect", "QuadPoints", "InkList", "L", "Vertices", "CL"):
        v = _value(doc, x, k)
        if v.startswith("[") and "R" not in v:
            doc.xref_set_key(x, k, re.sub(r"\[([^\[\]]+)\]", lambda g: "[" + spell(_nums(g[1])) + "]", v))


def _move_notes(doc, n, to, job, where):
    """Moves annotations, fields and links of page n, taking those of the lower part to page object to. Removed ones are deleted."""
    page = doc[n]
    gone = {k[1] for k, v in where.items() if v is None and k[0] == "note"}
    if gone:
        drop_widgets(page, lambda w: w.xref in gone)
        drop_notes(page, lambda a: a.xref in gone)
    page = None
    xs = [x for a in re.findall(r"(\d+) 0 R", _value(doc, doc.page_xref(n), "Annots")) for x in [int(a)] if x not in gone]
    others = {int(a) for k in range(len(doc)) if k != n for a in re.findall(r"(\d+) 0 R", _value(doc, doc.page_xref(k), "Annots"))} if xs else set()
    back = job.sheet.to.back()
    mine, next_page, made, popups = [], [], {}, {}
    for x in xs:
        spot = where.get(("note", x))
        new = x
        if x in others:  # Used on another page too
            new = doc.get_new_xref()
            doc.update_object(new, doc.xref_object(x))
        made[x] = new
        if spot:
            k, (r, old) = spot[0], (spot[1], job.note_at[x])
            dx, dy = (r[0] + r[2] - old[0] - old[2]) / 2, (r[1] + r[3] - old[1] - old[3]) / 2
            by = back[0] * dx + back[2] * dy, back[1] * dx + back[3] * dy
            if abs(r[2] - r[0] - old[2] + old[0]) > .05 or abs(r[3] - r[1] - old[3] + old[1]) > .05:  # A box over several cells. Its look is stretched with it
                doc.xref_set_key(new, "Rect", "[%.4f %.4f %.4f %.4f]" % tuple(back.rect(r)))
            elif max(map(abs, by)) > .001:
                _slide(doc, new, by)
            for y in map(int, re.findall(r"(\d+) 0 R", _key(doc, x, "Popup")[1] or "")):
                popups[y] = k, by
            (next_page if k else mine).append(new)
        elif _key(doc, x, "Subtype")[1] == "/Popup":
            continue
        else:
            mine.append(new)
    for x in xs:
        if where.get(("note", x)) is None and _key(doc, x, "Subtype")[1] == "/Popup":
            k, by = popups.get(x, (0, (0, 0)))
            if any(by):
                _slide(doc, made[x], by)
            (next_page if k else mine).append(made[x])
    if xs:
        doc.xref_set_key(doc.page_xref(n), "Annots", "[" + " ".join(f"{x} 0 R" for x in mine) + "]")
    if to and next_page:
        doc.xref_set_key(to, "Annots", "[" + " ".join(f"{x} 0 R" for x in next_page) + "]")
        for x in next_page:
            doc.xref_set_key(x, "P", f"{to} 0 R")


def _goals(doc, x, to, job, spot):
    """Moves destinations of links and bookmarks that point into page object x. spot(x, y) is where a place on the page went."""
    go, back = job.sheet.to, job.sheet.to.back()

    def one(g):
        how, v = g[2], g[3].split()
        if int(g[1]) != x or how[-1] == "V":
            return g[0]
        turned = abs(go[1]) > .5
        num = lambda t, d=0.: d if t == "null" else float(t)
        if how == "FitR":
            if len(v) < 4:
                return g[0]
            r = go.rect([float(t) for t in v[:4]])
            k, _, y = spot(r[0], r[1])
            r = back.rect((r[0], y, r[2], y + r[3] - r[1]))
            return f"[{to if k else x} 0 R/FitR {r[0]:g} {r[1]:g} {r[2]:g} {r[3]:g}]"
        if turned and how != "XYZ" or how == "XYZ" and (len(v) < 2 or v[1 if not turned else 0] == "null"):
            return g[0]
        a, b = (num(v[0]), num(v[1])) if how == "XYZ" else (0., num(v[0]) if v else 0.)
        p, q = go.at(a, b)
        k, p2, q2 = spot(p, q)
        a2, b2 = back.at(p, q2)
        if how != "XYZ":
            return f"[{to if k else x} 0 R/{how} {b2:g}]"
        return f"[{to if k else x} 0 R/XYZ {v[0] if v[0] == 'null' else f'{a2:g}'} {v[1] if v[1] == 'null' else f'{b2:g}'} {v[2] if len(v) > 2 else 'null'}]"
    for y in range(1, doc.xref_length()):
        try:
            old = "" if doc.xref_is_stream(y) else doc.xref_object(y, compressed=True, ascii=True)
            if f"{x} 0 R/" in old and (new := _GOAL.sub(one, old)) != old:
                doc.update_object(y, new)
        except BAD:
            continue


# ---------- Doing it ----------
def _one(data, n, spot, op, boxes, how, high=0., kill=()):
    with opened(data) as d:
        number_notes(d, [n])
        page = d[n]
        notes, solid = _notes(page)
        job = _Job(d, n, spot, op, [*boxes, *notes], how, high)
        page = None
        job.kill, job.solid = set(kill), solid
        job.note_at = {k[1]: r for k, r, _ in notes}
        job.hidden = _covered(job.pieces)
        job.plan()
        looks = _looks_of(d, n, job) if job.fresh else {}
        job.flow()
        texts, moves, paths = job.places()
        clips = job.clips(texts, moves, paths)
        if out := _coming_out(job, texts, clips) - job.kill:  # Leave them out now rather than after reading the written page
            job.kill |= out
            texts, moves, paths = job.places()
            clips = job.clips(texts, moves, paths)
        top = job._top()
        sides = [_Side(job.brk, True, top)] + ([_Side(job.brk, False, top)] if job.brk is not None else [])
        job.stuck = {i.bit.key[0] for i in job.rest if i.bit.kind == "box" and (i.stay or i.out)}
        spots = job.where()
        _still_hidden(_Seen(job, texts, moves, paths, sides[0], spots))
        plans = [_plan(job, s, texts, moves, paths, clips) for s in sides]
        where = _final(job, sides, spots)
        _edge_ok(job, where, sides)
        made = 0
        if len(sides) > 1:
            made = _page_after(d, n)
        drop = bool(job.gone or job.kill or made)
        if made:
            job.sheet.write(plans[1][0], made)
        job.sheet.write(plans[0][0])
        bad = set().union(*(_check(d, n + k, want, job) for k, (_, want) in enumerate(plans)))
        if bad:  # Letters that were clipped away stay out of sight: leave them out
            return _Again({(p.id, k) for p in job.pieces if p.kind == "text" for k, g in enumerate(p.glyphs) if id(g) in bad})
        x = d.page_xref(n)
        _move_notes(d, n, made, job, where)
        place = _spot(job, sides)
        _goals(d, x, made, job, place)
        if drop:
            drop_private_data(d, [n] + [n + 1] * bool(made))
            own_resources(d, [n] + [n + 1] * bool(made))
        else:
            d.xref_set_key(x, "Thumb", "null")
        for y in filter(None, (x, made)):
            d.xref_set_key(y, "YrOrder", "null")
        cells = _new_cells(job, sides, looks)
        return Done(dump(d), bool(made), cells, {k: v for k, v in where.items() if k[0] != "note" or not notes or k[1] not in job.note_at}, place)


def _coming_out(job, texts, clips):
    """Letters that do not show now but probably would after the change, as {(piece number, letter number)}. What is missed here is found by _check."""
    out, room = set(), {}
    if job.brk is not None:
        paper = 0, -1e6, job.size[0], 1e6
    else:
        paper = 0, 0, *job.size
    for p in job.pieces:
        if p.kind != "text" or not any(g.lost for g in p.glyphs):
            continue
        if p.clips not in room:
            r = paper
            for c in p.clips:
                q = job.by.get(c)
                subs = clips.get(c, q.subs if q else None)
                if subs:
                    r = _cap(r, outline_box([c for s in subs for c in s]))
                elif q and q.box:
                    r = _cap(r, q.box)
            room[p.clips] = r
        r = room[p.clips]
        for a, b, move in texts.get(p.id) or ():
            for k in range(a, b) if move else ():
                g = p.glyphs[k]
                if g.lost and g.c.strip():
                    q = move.rect(g.box)
                    if min(q[2], r[2]) - max(q[0], r[0]) >= .4 and min(q[3], r[3]) - max(q[1], r[1]) >= .4:
                        out.add((p.id, k))
    return out


class _Again:
    def __init__(self, kill):
        self.kill = kill


def _final(job, sides, spots):
    """Places of boxes, with the page each is on."""
    out, fixed = {}, job.stuck
    for k, r in spots.items():
        if r is None:
            out[k] = None
            continue
        page = 0 if sides[0].here(_mid(r)[1], k in fixed) else 1
        dy = sides[page].dy
        out[k] = page, (r[0], r[1] + dy, r[2], r[3] + dy)
    return out


def _edge_ok(job, where, sides):
    """Annotations and fields cut by the edge of the paper may not show more than they did."""
    paper = 0, 0, *job.size
    for k, r, kind in job.boxes:
        new = where.get(k)
        if k[0] == "note" and new and not _in(r, paper, .5) and _meet(r, paper):
            q, dx, dy = new[1], new[1][0] - r[0], new[1][1] - r[1]
            was = _cap(r, paper)
            if not _in(tuple(_cap(q, paper)), (was[0] + dx, was[1] + dy, was[2] + dx, was[3] + dy), 1):
                raise EditError(HIDDEN)


def _spot(job, sides):
    """Function giving (page, x, y) after the change of a point before it."""
    tops = sorted((i.box[1], job.drop(i)) for i in job.rest if i.bit.kind != "box")
    y = job.y

    def go(px, py):
        if y.still or py < y.at[0] - 12:
            d = 0
        elif py < y.at[-1] - 1:
            q = min(max(py + 6, y.at[0]), y.at[-1])
            d = y.move(q, y.dn) - q
        else:
            d = next((d for t, d in tops if t >= py - 6), y.to[-1] - y.at[-1])
        page = 0 if sides[0].here(py + d + 4) else 1
        return page, px, py + d + sides[page].dy
    return go


def _page_after(doc, n):
    """An empty page like page n, put after it. Returns its number in the file."""
    old = doc.page_xref(n)
    p = doc[n]
    w, h = p.mediabox.width, p.mediabox.height
    p = None
    doc.new_page(n + 1, width=w, height=h)
    new = doc.page_xref(n + 1)
    m = fitz.mupdf
    pdf = m.pdf_document_from_fz_document(doc)
    a, b = m.pdf_load_object(pdf, old), m.pdf_load_object(pdf, new)
    for k in ("MediaBox", "CropBox", "Rotate", "UserUnit", "Resources", "Group", "TrimBox", "BleedBox", "ArtBox"):
        v = m.pdf_dict_gets_inheritable(a, k)
        if not m.pdf_is_null(v):
            m.pdf_dict_puts(b, k, _deep(v))
    return new


def _looks_of(d, n, job):
    """{cell: letters written in it as the engine tells them, with their fonts}"""
    from .engine import page_lines
    t, cs = job.table, defaultdict(list)
    for ln in page_lines(d[n]):
        for c in ln:
            if c["seen"] and not c["c"].isspace():
                k = t.at((c["r"].x0 + c["r"].x1) / 2, (c["r"].y0 + c["r"].y1) / 2)
                if k is not None:
                    cs[k].append(c)
    return {k: v for k, v in cs.items() if any(b.kind == "text" and any(g.seen and g.c.strip() for g in b.glyphs) for b in job.held.get(k, ()))}


def _look(cs):
    from .textedit import style_of
    try:
        return style_of(cs)
    except (*BAD, KeyError, IndexError):
        return None


def _new_cells(job, sides, looks):
    out, t = [], job.table
    blocks, styles = {}, {}
    for spot, src in sorted(job.fresh, key=lambda f: (f[0][:2] if isinstance(f[0], tuple) else (0, 0))):
        r, c = job.rect(spot), t.cells[src]
        like = src if src in looks else None
        if like is None:  # The nearest written cell of the same column, else of the same row, else any
            far = lambda k: (abs(t.cells[k].c0 - c.c0) * 100 + abs(t.cells[k].r0 - c.r0) if job.op != "col_left" and job.op != "col_right" else abs(t.cells[k].r0 - c.r0) * 100 + abs(t.cells[k].c0 - c.c0))
            near = [k for k in looks if t.cells[k].c0 == c.c0 or t.cells[k].r0 == c.r0] or list(looks)
            like = min(near, key=far) if near else None
        if like is not None and like not in blocks:
            blocks[like], styles[like] = Block([b for b in job.held[like] if b.kind == "text"], t.rect(like)), _look(looks[like])
        b = blocks.get(like)
        page = 0 if sides[0].here(_mid(r)[1]) else 1
        dy = sides[page].dy
        shown = tuple(_cap((r[0], r[1] + dy, r[2], r[3] + dy), (0, 0, *job.size)))
        if (shown[2] - shown[0]) * (shown[3] - shown[1]) < (r[2] - r[0]) * (r[3] - r[1]) * .6:  # Off the paper
            continue
        out.append(New(page, shown, styles.get(like), b.side if b else "left", min(b.pad, 12) if b else 4))
    return out


def act(data, n, spot, op, boxes=(), how="", high=0.):
    """Changes the table at spot (x, y) on page n and returns a Done. op is one of
    row_above, row_below, row_delete, col_left, col_right, col_delete: a whole row or column,
    cell_down, cell_right: a new cell, pushing the rest of the column down or of the row to the right,
    cell_up, cell_left: deletes the cell and closes the gap,
    split_cols, split_rows, merge_right, merge_down,
    row_taller: the row of the cell becomes higher by high.
    boxes is [(key, rectangle, kind)] of things lying on the page outside the file, with kind mask for covers. how is what was chosen after Room was raised: rows or page.
    The content given is not changed. EditError says why nothing was done."""
    try:
        try:
            return _careful(data, n, spot, op, boxes, how, high)
        except _More as more:  # Add an empty row or column at the end, then push
            down = more.down
        return _two(data, n, spot, op, boxes, how, down)
    except EditError as e:
        why, cause = e, getattr(e, "cause", "")
    except (*BAD, AttributeError, ZeroDivisionError, KeyError, IndexError, TypeError, OverflowError, RecursionError) as e:
        why, cause = EditError(UNSURE), "".join(traceback.format_exception(e, limit=-3))
    # The traceback would hold on to the closed document until long after, perhaps while another thread is using the engine
    why.__traceback__ = why.__cause__ = why.__context__ = None
    why.cause = cause
    raise why


def _careful(data, n, spot, op, boxes, how, high=0.):
    got = _one(data, n, spot, op, boxes, how, high)
    if isinstance(got, _Again):  # Leave out the letters no one can see
        got = _one(data, n, spot, op, boxes, how, high, got.kill)
        if isinstance(got, _Again):
            raise unsure("twice")
    return got


def _two(data, n, spot, op, boxes, how, down):
    """Adds an empty row or column at the end of the table and pushes the cells into it."""
    with opened(data) as d:
        t = gridfind.at(Look(d, n).tables, *spot)
    if t.guessed:
        raise EditError(PLAIN)
    x0, y0, x1, y1 = t.box
    end = (spot[0], (t.ys[-2] + y1) / 2) if down else ((t.xs[-2] + x1) / 2, spot[1])
    try:
        one = _careful(data, n, end, "row_below" if down else "col_right", boxes, how)
    except Room as e:  # The new row would be on another page than the cells pushed into it
        if not e.rows:
            raise EditError(FULL) from None
        raise Room(True, False) from None
    kinds = {k: kind for k, _, kind in boxes}
    if one.added and any(v and v[0] for v in one.boxes.values()):
        raise EditError(FULL)
    left = [(k, v[1], kinds[k]) for k, v in one.boxes.items() if v]
    if down:
        page, x, y = one.spot(*spot)
        if one.added:
            raise EditError(FULL)
        now = x, y
    else:
        with opened(one.data) as d:
            t2 = gridfind.at(Look(d, n).tables, x0 + 1, spot[1])
        if not t2:
            raise EditError(PLAIN)
        r, c = t.place(*spot)
        now = (t2.xs[c] + t2.xs[c + 1]) / 2, spot[1]
    try:
        two = _careful(one.data, n, now, op, left, how)
    except _More:
        raise EditError(MIXED) from None
    return Done(two.data, one.added or two.added, two.cells, {**{k: None for k in one.boxes}, **two.boxes}, lambda x, y: two.spot(*one.spot(x, y)[1:]))
