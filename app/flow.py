"""Joins the lines of a paragraph into one when copying text. Breaks between paragraphs, list items and table cells are kept."""
import re

from pymupdf import Matrix

MARK = re.compile(r"\s*(?:[•·‣▪◦※○●□■◇◆▶▷►✓✔*]|[-–—](?=\s*[^\s\d])|[ㅇㅁo](?=\s)|[①-⑳㉠-㉻❶-❿]|\(?\d{1,3}[.)](?=\s*[^\s\d.)])|\(?[가나다라마바사아자차카타파하][.)](?=\s)|\(?[ivxIVX]{1,4}[.)](?=\s)|[ⅰ-ⅹⅠ-Ⅻ][.)]?(?=\s)"
                  r"|\(?[A-Za-z][.)](?=\s)|제\s?\d+\s?[장절조항관편](?=[\s(]|$))")
CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uff00-\uff60\u3000-\u303f]")
HANGUL = re.compile(r"[가-힣]")
TAIL = re.compile(r"(?:은|는|을|를|의|에|에서|에게|에는|으로|로|로서|로써|와|과|까지|부터|처럼|보다|이며|이고|이나|이다|입니다|합니다|됩니다|습니다|니다|한다|된다|하며|하고|하여|하는|되는|된|된다)(?=$|[\s.,)\]」』])")  # Word endings that never begin a word


def _text(cs):
    return "".join(c["c"] for c in cs)


def _ends(cs):
    """(left, right, baseline, font size) of what is visible in a line. None if it is blank."""
    on = [c for c in cs if c["c"].strip()]
    return on and (min(c["r"].x0 for c in on), max(c["r"].x1 for c in on), on[0]["o"].y, max(c["size"] for c in on)) or None


def _level(cs):
    """Whether the line runs to the right as seen on screen, also on a turned page."""
    a, b = cs[0]["o"], cs[-1]["o"]
    return b.x >= a.x and abs(b.y - a.y) <= .03 * (b.x - a.x) + .5


def _word(cs):
    """Width of the first word."""
    on = [i for i, c in enumerate(cs) if c["c"].strip()]
    end = next((i for i in range(on[0], len(cs)) if not cs[i]["c"].strip()), len(cs))
    return cs[end - 1]["r"].x1 - cs[on[0]]["r"].x0


def _heavy(cs):
    on = [c for c in cs if c["c"].strip()]
    return sum(bool(c["flags"] & 16) for c in on) > len(on) / 2


class _Page:
    """What the lines of the page tell about how it was laid out."""

    def __init__(self, lines):
        self.rows = [(cs, e) for cs in lines if _level(cs) for e in [_ends(cs)] if e]
        self.words = " ".join(_text(cs) for cs, _ in self.rows)
        self.spaced = {}

    def beside(self, e):
        """Lines in the same column as e, set in the same size."""
        return [(cs, o) for cs, o in self.rows if abs(o[3] - e[3]) < e[3] * .15 and min(o[1], e[1]) - max(o[0], e[0]) > .5 * min(o[1] - o[0], e[1] - e[0]) and abs(o[0] - e[0]) < 6 * e[3]]

    def right(self, e):
        return max((o[1] for _, o in self.beside(e)), default=e[1])

    def keeps_spaces(self, e):
        """Whether lines of this column end with the space that was typed there. Then a line without one was cut inside a word."""
        k = round(e[0]), round(e[3])
        if k not in self.spaced:
            self.spaced[k] = any(cs[-1]["c"].isspace() and not cs[-1]["made"] for cs, _ in self.beside(e))
        return self.spaced[k]


def _apart(page, a, b, para):
    """Whether line b begins something new after line a. para is the left edges of the paragraph so far."""
    if not (_level(a) and _level(b)):
        return True
    e, f = _ends(a), _ends(b)
    if not e or not f or abs(e[3] - f[3]) > .15 * e[3] or _heavy(a) != _heavy(b) and len(para) == 1:
        return True
    size, lead = e[3], f[2] - e[2]
    if MARK.match(_text(b)):
        return True
    if lead < 0:  # Goes on at the top of the next column, or on the left again
        if f[0] < e[1] or -lead < 3 * size:
            return True
    elif lead < .5 * size or lead > 2.4 * size:  # Beside it as a table cell, or too far below
        return True
    else:
        near = sorted(o[2] - p[2] for (_, p), (_, o) in zip(page.beside(e), page.beside(e)[1:]) if .5 * size < o[2] - p[2] < 2.4 * size)
        if near and lead > near[len(near) // 4] * 1.35:
            return True
        left = para[-1] if len(para) > 1 else para[0]
        if len(para) > 1 and abs(f[0] - left) > .7 * size:
            return True
        if len(para) == 1 and f[0] - left > (4.5 if MARK.match(_text(a)) else .7) * size or left - f[0] > 4 * size:
            return True
    return page.right(e) - e[1] > _word(b) + .3 * size  # The next word would have fitted, so the line was ended on purpose


def _gap(page, a, b, e):
    """(characters to drop from the end of a, what to put between a and b)"""
    s, t = _text(a).rstrip(), _text(b).lstrip()
    x, y = s[-1:], t[:1]
    if x == "\u00ad":
        return 1, ""
    if x in "-\u2010" and len(s) > 1:
        return (1, "") if s[-2].isalpha() and s[-2].isascii() and y.islower() else (0, "")
    if x in "([{<「『“‘/" or y in ")]}>」』”’,.;:!?%/" or CJK.match(x) and CJK.match(y) or re.search(r",$", s) and s[-2:-1].isdigit() and re.match(r"\d{3}(?!\d)", t):
        return 0, ""
    last, first = s.split()[-1], t.split()[0]
    if re.search(r"://|@|^www\.", last) and not HANGUL.match(y):
        return 0, ""
    if a[-1]["c"].isspace() and not a[-1]["made"] or b[0]["c"].isspace() and not b[0]["made"]:
        return 0, " "
    if HANGUL.match(x) and HANGUL.match(y) or HANGUL.match(x) and y.isalnum() or x.isalnum() and HANGUL.match(y):
        if page.keeps_spaces(e):
            return 0, ""
        if len(last) + len(first) > 2 and last + first in page.words:
            return 0, ""
        if f"{last} {first}" in page.words:
            return 0, " "
        return 0, "" if TAIL.match(t) else " "
    return 0, " "


def _stood(rows, lines):
    """rows and lines turned so that text written sideways or upside down on the page runs to the right."""
    long = max((ln for _, ln in rows), key=len, default=None)
    if not long or _level(long):
        return rows, lines
    dx, dy = long[-1]["o"].x - long[0]["o"].x, long[-1]["o"].y - long[0]["o"].y
    m = Matrix(-1, 0, 0, -1, 0, 0) if abs(dx) > abs(dy) else Matrix(0, -1, 1, 0, 0, 0) if dy > 0 else Matrix(0, 1, -1, 0, 0, 0)
    new = {id(c): {**c, "r": c["r"] * m, "o": c["o"] * m} for ln in lines for c in ln}
    same = {id(ln): [new[id(c)] for c in ln] for ln in lines}
    return [([new[id(c)] for c in cs], same[id(ln)]) for cs, ln in rows], [same[id(ln)] for ln in lines]


def joined(rows, lines):
    """Text of the picked lines with paragraphs on one line each. rows is [(picked characters, whole line)] and lines is every line of the page."""
    rows, lines = _stood(rows, lines)
    page, out, para, was = _Page(lines), [], [], None
    for part, whole in rows:
        s = _text(part)
        if not s.strip():
            if out and was is not None:
                was = None
            continue
        e = _ends(whole)
        if was is None or part[0] is not whole[0] and _text(whole[:next(i for i, c in enumerate(whole) if c is part[0])]).strip() or _apart(page, was, whole, para):
            out.append(s.strip())
            para = [e[0]] if e else [0]
        else:
            drop, gap = _gap(page, was, whole, _ends(was))
            out[-1] = (out[-1][:-1] if drop else out[-1]) + gap + s.strip()
            para = [*para[:1], e[0]]
        was = whole
    return "\n".join(out)
