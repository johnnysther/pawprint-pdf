"""Surrounding text to show in the search result list. Text from covered or erased parts is not included. Called when the result list opens."""
import itertools
import re

from . import fonts
from .engine import LINE, Mask, Patch, opened, page_lines, rows_of, stand, turned
from .textedit import bare

HID = "■"  # Character shown in place of covered parts. A run is shown as just one so the number of characters cannot be told
BEFORE, AFTER = 28, 90


def touches(r, q):
    """Whether character r enters the redaction rectangle q even slightly. Characters merely grazed are also erased on save, so judge generously."""
    return min(r[2], q[2]) - max(r[0], q[0]) > .2 and min(r[3], q[3]) - max(r[1], q[1]) > .2


def cut(s, a, b, dark=()):
    """(before, found word, after) for the word [a, b) found in text s. dark is the positions of covered characters in s."""
    lo, hi = max(0, a - BEFORE), min(len(s), b + AFTER)

    def part(x, y):
        if not dark:
            return " ".join(s[x:y].split()) if x == a else re.sub(r"\s", " ", s[x:y])
        out = ""
        for i in range(x, y):
            if i not in dark:
                out += " " if s[i].isspace() else s[i]
            elif not (i > x and i - 1 in dark):
                out += HID
        return out
    return ("…" if lo else "") + part(lo, a).lstrip(), part(a, b), part(b, hi).rstrip() + ("…" if hi < len(s) else "")


def _dark(s, boxes, masks):
    """Positions of covered characters in text s. boxes is the rectangle of each character."""
    dark = {i for i, r in enumerate(boxes) if any(touches(r, q) for q in masks)}
    return dark - {i for i in dark if s[i].isspace() and (i and i - 1 not in dark or i + 1 < len(s) and i + 1 not in dark)}  # Spaces attached to covered words must be shown so the surrounding words do not run together


def rows(data, hits, items, gone=()):
    """[(page, before, found word, after)] for each of hits (search results). items are those placed on the document, gone is [(page, rectangle)] of form fields
    hidden because their value changed."""
    masks, order = {}, {id(m): i for i, m in enumerate(items)}
    for m in items:
        if isinstance(m, Mask):
            masks.setdefault(m.page, []).append((m.x, m.y, m.x + m.w, m.y + m.h))
    for n, r in gone:
        masks.setdefault(n, []).append(tuple(r))
    need = {h[0] for h in hits if h[0] in masks and isinstance(h[1], (int, list))}
    dark, lines = {}, {}  # dark is {line: positions of covered characters}. Computed only once per line even with many results on a line
    if need:
        with opened(stand(data, need)) as d, bare(d, need):
            for n in need:
                lines[n] = page_lines(d[n])
    out = []
    for h in hits:
        n, at, a, _, s, b = h
        if isinstance(at, tuple):  # Text not saved yet. Only redactions placed above it are considered
            m, k = at
            if (id(m), k) in dark:
                out.append((n, *cut(s, a, b, dark[id(m), k])))
                continue
            over = [(x.x, x.y, x.x + x.w, x.y + x.h) for x in items[order.get(id(m), 0):] if isinstance(x, Mask) and x.page == n]
            dark[id(m), k] = ()
            if over and isinstance(m, Patch):
                from . import patch
                at, _ = patch.pens(s, patch.tuned(m))
                xs = [m.x, *(patch.start(m) + x for x in at[1:]), m.x + m.w]  # Look as far as slanted or smeared edges
                dark[id(m), k] = _dark(s, [(x, m.y, z, m.y + m.h) for x, z in zip(xs, xs[1:])], over)
            elif over:
                key, y = fonts.by_menu(m.font, m.bold), m.y + k * m.size * LINE
                left = m.x + rows_of(m)[k][0]
                xs = [left, *(left + w * m.size for w in itertools.accumulate(fonts.width(c, *key) for c in s))]
                dark[id(m), k] = _dark(s, [turned(m, (x, y, z, y + m.size * LINE)) for x, z in zip(xs, xs[1:])], over)
            out.append((n, *cut(s, a, b, dark[id(m), k])))
        elif n not in masks:
            out.append((n, *cut(s, a, b)))
        elif not isinstance(at, int):  # For a word split across two lines or several cells, and for field values, covered characters cannot be picked out, so no surrounding text is shown
            hid = any(touches(r, q) for r in (at if isinstance(at, list) else [h[3]]) for q in masks[n])
            out.append((n, "", HID if hid else " ".join(s[a:b].split()), ""))
        else:
            if (n, at) not in dark:
                cs = lines[n][at] if at < len(lines[n]) else []
                dark[n, at] = _dark(s, [c["r"] for c in cs], masks[n]) if "".join(c["c"] for c in cs) == s else range(len(s))
            out.append((n, *cut(s, a, b, dark[n, at])))
    return out
