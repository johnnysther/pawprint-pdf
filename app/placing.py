"""Moving the parts of a form around on the paper, and adding rows to its tables.

A form that was changed is handed to forms.make as a copy (dress). Its layout is worked out as always, but what every block draws is noted instead of drawn at once, so
the parts a person sees as one thing can be shifted right before the PDF is written. A form that was not changed never comes here."""
import copy
import re

import pymupdf as fitz

from . import fonts, forms
from .forms import M, _Maker

TABLES = ("table", "sides", "card")  # Blocks holding rows of a name and a value
COMPANY = {"회사명", "상호"}  # Row names that take the registered company name
_FIXED = {"open", "close"}
_EXACT = {"pieces", "cards", "home"}  # Drawn at an exact size
_WHOLE = {"title", "text", "honor", "para", "head", "table", "cell", "sides", "items", "approval", "note", "body", "section", "letter", "lines", "attach", "docno", "prose", "bodies",
          "part", "card", "notice3", "agree", "settle", "cut", "given", "photos", "total", "right", "who", "facts", "seals", "packing", "choose", "tail", "week", "boxes"}


def can_move(form):
    """Whether the parts of this form may be moved. Forms made from the user's own PDF and pieces of an exact size stay as they are."""
    return not form.get("mine") and not form.get("piece") and not form.get("cards") and not any(b[0] in _EXACT for b in map(_bare, form["blocks"]))


def _bare(b):
    return b[2] if b[0] == "if" else b


def _first(x):
    """First text written in a block definition."""
    if isinstance(x, str):
        return "" if x.startswith("{_") else x.lstrip("?").strip()
    return next((s for y in x if (s := _first(y))), "") if isinstance(x, (list, tuple)) else ""


def block_names(form):
    """A name for every block that stays the same whatever is typed in."""
    out, n = [], {}
    for b in map(_bare, form["blocks"]):
        s = f"{b[0]}:{_first(b[1:])[:40]}"
        n[s] = n.get(s, 0) + 1
        out.append(s + (f"#{n[s]}" if n[s] > 1 else ""))
    return out


# ---------- Added rows ----------
def _spots(form):
    """[(table name, rows)] for every table a row can be added to. The lists are the ones in the form."""
    out = []
    for name, b in zip(block_names(form), map(_bare, form["blocks"])):
        if b[0] == "sides":
            out += [(f"{name}/{i}", g[1]) for i, g in enumerate(b[1])]
        elif b[0] in TABLES:
            out.append((name, b[1]))
    return out


def _label(row):
    return row[0][0].lstrip("?")


def anchors(form):
    """[(table, row name)] below which a row can be added, from top to bottom."""
    return [(t, _label(r)) for t, rows in _spots(form) for r in rows]


def home(form, row):
    """The spot an added row belongs to. If the form no longer has it, the last row of the table, or of the last table."""
    at = anchors(form)
    want = row.get("table"), row.get("after")
    if want in at or want[1] == "" and any(t == want[0] for t, _ in at):
        return want
    return next((a for a in reversed(at) if a[0] == want[0]), at[-1] if at else None)


def ordered(form, rows):
    """Added rows in the order they are printed."""
    at = [x for t, _ in _spots(form) for x in [(t, "")] + [a for a in anchors(form) if a[0] == t]]
    return sorted(rows, key=lambda r: at.index(h) if (h := home(form, r)) in at else len(at))


def move(form, rows, i, d):
    """Move the added row i up or down by one line, past the rows of the form too. rows must be ordered. Returns the new list and where the row is now."""
    rows, r = list(rows), dict(rows[i])
    here = home(form, r)
    mates = [k for k, x in enumerate(rows) if home(form, x) == here]
    near = i + d
    if near in mates:
        rows[i], rows[near] = rows[near], rows[i]
        return rows, near
    at = [x for t, _ in _spots(form) for x in [(t, "")] + [a for a in anchors(form) if a[0] == t]]
    k = at.index(here) + d
    if not 0 <= k < len(at):
        return rows, i
    r["table"], r["after"] = at[k]
    del rows[i]
    there = [n for n, x in enumerate(rows) if home(form, x) == at[k]]
    rows.insert((there[-1] + 1 if d < 0 else there[0]) if there else i, r)
    rows = ordered(form, rows)
    return rows, next(n for n, x in enumerate(rows) if x is r)


def key(i):
    return f"추가 항목 {i + 1}"


def values(rows, blank=False):
    """What was typed into the added rows. In a blank form only the company name stays."""
    return {key(i): "" if blank and r["label"].strip() not in COMPANY else r["value"] for i, r in enumerate(rows)}


def dress(form, rows=(), place=None):
    """Copy of the form with the added rows and the moved parts. The form itself is not changed."""
    out = dict(form)
    if place and can_move(form):
        out["place"] = place
    if not any(r["label"].strip() or r["value"].strip() for r in rows):
        return out
    names, own, fields, more = {x for f in form["fields"] for x in (f.key, f.label)}, {}, [], {}
    for i, r in enumerate(rows):
        s = r["label"].strip()
        at = home(form, r)
        if at and (s or r["value"].strip()):
            own["{_row%d}" % i] = s
            title = s if s and s not in names else f"{s} ({key(i)})" if s else key(i)  # Told apart in a roster
            names.add(title)
            fields.append(forms.Field(key(i), "text", each=False, label=title))
            more.setdefault(at, []).append([("{_row%d}" % i, key(i))])

    def grown(name, rs):
        new = list(more.get((name, ""), ()))
        for r in rs:
            new += [r, *more.pop((name, _label(r)), ())]
        return new
    blocks = []
    for name, b in zip(block_names(form), form["blocks"]):
        x = _bare(b)
        if x[0] == "sides":
            x = ("sides", [(g[0], grown(f"{name}/{i}", g[1])) for i, g in enumerate(x[1])], *x[2:])
        elif x[0] in TABLES:
            x = (x[0], grown(name, x[1]), *x[2:])
        blocks.append(("if", b[1], x) if b[0] == "if" else x)
    return {**out, "blocks": blocks, "fields": [*form["fields"], *fields], "own words": own}


# ---------- Moved parts ----------
class _Mark:
    """Something a block drew."""
    __slots__ = "kind", "block", "group", "page", "box", "at", "size", "src", "base", "wrap"

    def __init__(self, kind, block, group, page, box, at, size=0, src="", base=0, wrap=None):
        self.kind, self.block, self.group, self.page, self.box, self.at, self.size, self.src, self.base, self.wrap = kind, block, group, page, box, at, size, src, base, wrap


class Piece:
    """What a person sees as one thing. box is where it is now, and dx, dy how far it was moved."""

    def __init__(self, name, page, marks):
        self.name, self.page, self.marks, self.dx, self.dy = name, page, marks, 0, 0
        solid = [m for m in marks if m.kind != "stamp"]
        self.box, self.solid = _around(marks), _around(solid or marks)
        text = [m for m in marks if m.kind == "text"]
        self.base = min((m.base for m in text), default=None) if len(text) == len(solid) else None  # Baseline of the first line, for text without a table


def _around(marks):
    bs = [m.box for m in marks]
    return min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs)


def kept_in(box, dx, dy, w, h):
    """The offset, made smaller if the box would leave the paper."""
    x0, y0, x1, y1 = box
    return min(max(dx, min(0, -x0)), max(0, w - x1)), min(max(dy, min(0, -y0)), max(0, h - y1))


class _Paper:
    """Page that hands its drawing calls to the maker."""

    def __init__(self, maker, page):
        self.maker, self.real, self.xref = maker, page, page.xref

    @property
    def number(self):
        return self.real.number

    def __getattr__(self, k):
        if k.startswith("draw_"):
            return lambda *a, **q: self.maker._drew(self.xref, k, a, q)
        return getattr(self.real, k)


def _numbers(x):
    return isinstance(x, (tuple, list, fitz.Rect, fitz.Point)) and len(x) in (2, 4) and all(isinstance(v, (int, float)) for v in x)


def _shifted(x, dx, dy):
    """Points and rectangles among the arguments of a drawing call, moved."""
    if _numbers(x):
        return fitz.Point(x[0] + dx, x[1] + dy) if len(x) == 2 else fitz.Rect(x[0] + dx, x[1] + dy, x[2] + dx, x[3] + dy)
    return [_shifted(y, dx, dy) for y in x] if isinstance(x, (list, tuple, fitz.Quad)) else x


def _corners(x):
    if _numbers(x):
        return [(x[0], x[1]), (x[-2], x[-1])]
    return [p for y in x for p in _corners(y)] if isinstance(x, (list, tuple, fitz.Quad)) else []


def _together(name):
    """Everything drawn during one call of this method is one thing."""
    old = getattr(_Maker, name)

    def new(self, *a, **k):
        if self.group or self._art():
            return old(self, *a, **k)
        self.count += 1
        was, self.group = self.lead, self.count
        self.lead = was or self._source(next((x for x in a if isinstance(x, str)), ""))
        try:
            return old(self, *a, **k)
        finally:
            self.group, self.lead = 0, was
    return new


class Maker(_Maker):
    """Notes what each block draws and where."""

    def __init__(self, form, values, words=None, **k):
        self.marks, self.block, self.group, self.count, self.lead, self.src, self.wrap = [], None, 0, 0, "", {}, {}
        self.names, self.next, self.done, self.article = block_names(form), 0, None, 0
        super().__init__(form, values, words, **k)

    page = property(lambda self: self._page, lambda self, p: setattr(self, "_page", p if isinstance(p, _Paper) else _Paper(self, p)))
    center, flow, para, outline, grid = map(_together, ("center", "flow", "para", "outline", "grid"))

    def begin(self, b):
        self.group, self.lead, self.block, self.wrap, self.article = 0, "", None, {}, 0
        blocks = self.form["blocks"]
        while b is not None and self.next < len(blocks):
            self.next += 1
            if _bare(blocks[self.next - 1]) is b:
                self.block = self.next - 1, b[0]
                break

    # ----- where a text comes from, to name the parts -----
    def _know(self, s, out):
        if out.strip():
            self.src[out] = s
        return out

    def t(self, s):
        return self._know(s, super().t(s))

    def w(self, s):
        return self._know(s, super().w(s))

    def gaps(self, s):
        return self._know(s, super().gaps(s))

    def rows(self, s, *a, **k):
        got = super().rows(s, *a, **k)
        for r in got if len(got) > 1 else ():
            self.wrap[r] = s
        return got

    def _source(self, s):
        if s in self.src:
            return self.src[s]
        s = self.wrap.get(s, s)
        return self.src.get(s) or self.src.get(max((o for o in self.src if len(o) > 1 and o in s), key=len, default=""), "")

    # ----- drawing -----
    def new(self):
        was, self.block = self.block, None  # A frame closed at the end of a page is not part of the block that ran over
        super().new()
        self.block = was

    def _group(self, s, x, bold):
        if self.block and self.block[1] == "articles" and s and bold and abs(x - M) < .1 and not self.group and re.match(r"제?\d+[조.]", s):
            self.count += 1
            self.article = self.count
        return self.group

    def put(self, x, y, s, size=10.5, bold=False, color=(0, 0, 0)):
        n = len(self.ops)
        group = self._group(s, x, bold)
        super().put(x, y, s, size, bold, color)
        if len(self.ops) > n:
            a, b = self.ops[n], self.ops[-1]
            box = a[1], a[2] - a[4] * .88, b[1] + fonts.width(b[3].rstrip(), *b[5]) * b[4], a[2] + a[4] * .24
            self.marks.append(_Mark("text", self.block, group or self._art(), None, box, (n, len(self.ops)), a[4], self.lead or self._source(s), a[2], self.wrap.get(s)))

    def _art(self):
        return self.article if self.block and self.block[1] == "articles" else 0

    def _drew(self, xref, k, a, q):
        ps = [p for x in a for p in _corners(x)]
        if ps:
            xs, ys = [p[0] for p in ps], [p[1] for p in ps]
            self.marks.append(_Mark("line", self.block, self.group or self._art(), xref, (min(xs), min(ys), max(xs), max(ys)), (k, a, q)))

    def put_stamp(self, *a, **k):
        n = len(getattr(self, "late", ()))
        super().put_stamp(*a, **k)
        for i in range(n, len(getattr(self, "late", ()))):
            p, r = self.late[i][:2]
            self.marks.append(_Mark("stamp", self.block, self._art(), None, tuple(r), i))

    # ----- pieces -----
    def pieces(self):
        """Everything that can be moved, moved as the form says."""
        if self.done is not None:
            return self.done
        self.pages = {p.xref: n for n, p in enumerate(self.doc)}
        blocks, taken, self.done = {}, {}, []
        for m in self.marks:
            m.page = self.pages[m.page] if m.kind == "line" else self.ops[m.at[0]][0] if m.kind == "text" else self.late[m.at][0]
            if m.block and m.block[1] not in _FIXED:
                blocks.setdefault(m.block, []).append(m)
        for (n, kind), marks in blocks.items():
            for name, page, ms in self._parts(kind, marks):
                name = f"{self.names[n]}|{name}" if name else self.names[n]
                taken[name] = k = taken.get(name, 0) + 1
                self.done.append(Piece(name + (f"~{k}" if k > 1 else ""), page, ms))
        for p in self.done:
            if d := (self.form.get("place") or {}).get(p.name):
                p.dx, p.dy = kept_in(p.solid, *d, self.W, self.H)
                p.box = p.box[0] + p.dx, p.box[1] + p.dy, p.box[2] + p.dx, p.box[3] + p.dy
                p.base = p.base and p.base + p.dy
        return self.done

    def _parts(self, kind, marks):
        pages = {}
        for m in marks:
            pages.setdefault(m.page, []).append(m)
        if kind in _WHOLE:
            return [("", p, ms) for p, ms in sorted(pages.items())]
        out, title = [], {}
        for m in marks if kind == "articles" else ():
            title[m.group] = title.get(m.group) or m.src
        for p, ms in sorted(pages.items()):
            if kind == "articles":
                got = {}
                for m in ms:
                    got.setdefault(m.group, []).append(m)
                out += [(title[k][:40], p, g) for k, g in got.items()]
            else:
                out += [(next((m.src for m in g if m.src), "-")[:40], p, g) for g in self._seen(kind, ms)]
        return out

    def _seen(self, kind, marks):
        """Divide what one block drew on a page into tables, paragraphs and single lines."""
        up = {}

        def top(m):
            while up.get(id(m), m) is not m:
                m = up[id(m)]
            return m

        def tie(a, b):
            a, b = top(a), top(b)
            if a is not b:
                up[id(b)] = a
        boxes, rules, small, border = [], [], [], set()
        for m in marks:
            if m.kind == "line":
                x0, y0, x1, y1 = m.box
                if x1 - x0 > .8 * self.W and y1 - y0 > .8 * self.H:  # Border of the paper
                    border.add(id(m))
                    continue
                (rules if min(x1 - x0, y1 - y0) <= 7.5 else small if max(x1 - x0, y1 - y0) < 20 else boxes).append(m)
        text, stamps = [m for m in marks if m.kind == "text"], [m for m in marks if m.kind == "stamp"]
        tables = []  # [box, one of its marks]
        for m in boxes:
            near = [t for t in tables if _touch(t[0], m.box, .6)]
            for t in near:
                tie(near[0][1], t[1])
            tie(near[0][1], m) if near else None
            box = tuple(f(x) for f, x in zip((min, min, max, max), zip(m.box, *(t[0] for t in near))))
            tables = [t for t in tables if t not in near] + [[box, near[0][1] if near else m]]
        loose, first = [], {}
        for m in text:
            cx, cy = (m.box[0] + m.box[2]) / 2, (m.box[1] + m.box[3]) / 2
            if t := next((t for t in tables if t[0][0] <= cx <= t[0][2] and t[0][1] <= cy <= t[0][3]), None):
                tie(t[1], m)
            else:
                loose.append(m)
        columns = self._columns(kind, rules, loose)
        side = lambda m: next((i for i, (a, b) in enumerate(columns) if a <= (m.box[0] + m.box[2]) / 2 <= b), -1)
        for m in loose:
            for k in ([("group", m.group)] if m.group else []) + ([("wrap", m.wrap, side(m))] if m.wrap else []):
                tie(first.setdefault(k, m), m)
        for i, m in enumerate(loose):
            for o in loose[i + 1:i + 12]:
                if abs(m.base - o.base) < .6 * max(m.size, o.size) and side(m) == side(o):
                    tie(m, o)
        for i, m in enumerate(rules):  # A double rule is one
            for o in rules[i + 1:i + 3]:
                if _touch(m.box, o.box, 4) and side(m) == side(o):
                    tie(m, o)
        for m in rules + small:
            x0, y0, x1, y1 = m.box
            if t := next((t for t in tables if _touch(t[0], m.box, 1)), None):
                tie(t[1], m)
                continue
            level = [o for o in loose if o.box[1] - 2 <= (y0 + y1) / 2 <= o.box[3] + 1 and side(o) == side(m)]
            if level:
                tie(min(level, key=lambda o: max(o.box[0] - x1, x0 - o.box[2])), m)
                continue
            over = [o for o in loose if o.box[0] < x1 and o.box[2] > x0]
            gaps = [(y0 - o.box[3], o) for o in over if o.box[3] <= y0 + 2], [(o.box[1] - y1, o) for o in over if o.box[1] >= y1 - 2]
            above, below = (min((t for t in g if t[0] <= 14), key=lambda t: t[0], default=None) for g in gaps)
            if above:
                tie(above[1], m)
            if below and (not above or m.at[2].get("dashes")):  # Dotted lines hold a list together
                tie(below[1], m)
        for m in loose + rules if kind == "pair" else ():  # The recipient and the lines under it
            tie(loose[0], m)
        for m in stamps:
            cy, cx = (m.box[1] + m.box[3]) / 2, (m.box[0] + m.box[2]) / 2
            far = lambda b: (max(b[1] - cy, cy - b[3], 0) * 3 + max(b[0] - cx, cx - b[2], 0))
            near = [(far(t[0]), n, t[1]) for n, t in enumerate(tables)] + [(far(o.box), len(tables) + n, o) for n, o in enumerate(loose)]
            if near:
                tie(min(near)[2], m)
        out = {}
        for m in marks:
            if id(m) not in border:
                out.setdefault(id(top(m)), []).append(m)
        return list(out.values())

    def _columns(self, kind, rules, text):
        """Left and right edge of parts standing side by side, such as the two parties of a contract, known from the rules under their names."""
        if kind == "worship":
            return [(0, self.W / 2), (self.W / 2, self.W)]
        for m in rules:
            level = sorted((o.box[0], o.box[2]) for o in rules if abs(o.box[1] - m.box[1]) < 1 and o.box[3] - o.box[1] < 2)
            if len(level) > 1 and all(a[1] < b[0] for a, b in zip(level, level[1:])) and not any(o.box[1] < m.box[1] < o.box[3] for o in text):
                return [(a - 2, b + 2) for a, b in level]
        return []

    # ----- output -----
    def finish(self):
        self.pieces()
        if self.form.get("look"):
            return self
        self._shift()
        return super().finish()

    def _shift(self, only=None, but=None, page=None):
        """Draw the noted lines at their final place, and move the texts and stamps there. With only or but, a single piece, or all the rest of a page."""
        mine = {id(m): p for p in self.done for m in p.marks}
        ops, late = [], []
        for m in self.marks:
            p = mine.get(id(m))
            if page is not None and (m.page != page or only and p is not only or but and p is but):
                continue
            dx, dy = (p.dx, p.dy) if p else (0, 0)
            if m.kind == "text":
                ops += [((0 if page is not None else o[0]), o[1] + dx, o[2] + dy, *o[3:]) for o in self.ops[slice(*m.at)]]
            elif m.kind == "stamp":
                n, r, *more = self.late[m.at]
                late.append((0 if page is not None else n, r + (dx, dy, dx, dy), *more))
            else:
                k, a, q = m.at
                getattr(self.doc[0 if page is not None else m.page], k)(*[_shifted(x, dx, dy) if dx or dy else x for x in a], **q)
        self.ops, self.late = ops, late

    def picture(self, page, only=None, but=None):
        """One page as a PDF, with only that piece on it, or without it."""
        one = copy.copy(self)
        one.doc = fitz.open()
        one.doc.new_page(width=self.W, height=self.H)
        fonts.QUICK = True
        try:
            one._shift(only, but, page)
            return _Maker.finish(one)
        finally:
            fonts.QUICK = False


def _touch(a, b, by):
    return a[0] <= b[2] + by and b[0] <= a[2] + by and a[1] <= b[3] + by and b[1] <= a[3] + by


def look(form, values, font, stamp, mm, words=None):
    """The pieces of the document in the preview, as a Maker that also draws pictures of them. None if nothing can be moved."""
    return forms.make({**form, "place": form.get("place") or {}, "look": True}, values, font, stamp, mm, True, words) if can_move(form) else None
