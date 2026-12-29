"""Fixing typos in page content, find and replace, and finding personal information."""
import math
import re
from bisect import bisect_right
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass

import pymupdf as fitz

from . import fonts
from .engine import EditError, Mask, _level, dump, erase, keep_order, kept, number_notes, opened, page_lines, _put as _place, place, rgb, sink, spacing, stand, upright
from .ops import _unseen, back_to_jpeg, jpegs


@dataclass
class Line:
    page: int
    index: int
    text: str
    rect: tuple
    exact: bool  # Whether the PC has the same font
    font: str
    parts: tuple = ()  # Where each character is, in the line joined with text edited before saving. Recorded by patch.join
    style: dict = None  # Font name, size, bold and color of the line as shown in the editor. None for a scanned line, whose look is matched to the image
    look: dict = None  # Only the ones of style the user changed


def _box(cs):
    r = fitz.Rect(cs[0]["r"])
    for c in cs[1:]:
        r |= c["r"]
    return r


def _str(cs):
    return "".join(c["c"] for c in cs)


@contextmanager
def bare(d, pages):
    """Detaches fields and annotations from pages for the duration. They read as one line with the printed text beside them, so leaving them would write field values
    into the content when it is edited.
    Pages must be reloaded inside this block, and saving must happen after it ends so the detached ones aren't lost."""
    was, d._beside = {}, {}  # _beside holds the rects, among the detached ones, that must not overlap content text {page: [rect]}
    for n in pages:
        page = d[n]
        if page.annot_xrefs():
            d._beside[n] = [a.rect * page.rotation_matrix for a in (*page.widgets(), *page.annots(types=[fitz.PDF_ANNOT_FREE_TEXT]))]
    page = None
    for x in map(d.page_xref, pages):
        kind, v = d.xref_get_key(x, "Annots")
        if kind != "null":
            was[x] = v
            d.xref_set_key(x, "Annots", "null")
    yield
    for x, v in was.items():
        d.xref_set_key(x, "Annots", v)


def noted(data):
    """Pages that have fields or annotations. Links don't count."""
    with opened(data) as d:
        return [p.number for p in d if any(kind != fitz.PDF_ANNOT_LINK for _, kind, _ in p.annot_xrefs())]


def body_lines(data, page):
    """Lines of the page content, excluding fields and annotations."""
    with opened(stand(data, [page])) as d, bare(d, [page]):
        return page_lines(d[page])


def line_at(data, page, x, y):
    with opened(stand(data, [page])) as d, bare(d, [page]):
        at, lines = fitz.Point(x, y), page_lines(d[page])
        for i, cs in enumerate(lines):
            if at in _box(cs) + (-1, -1, 1, 1) and _str(cs).strip():
                p = d[page]
                if copies := _twins(lines, cs):  # Open the one on top, not its shadow
                    cs = _drawn(p, [ln for ln in (cs, *copies) if ln[0]["seen"]] or [cs])[-1]
                    i = next(k for k, ln in enumerate(lines) if ln is cs)
                _outlines(p, cs)
                c = _main(cs)
                return Line(page, i, _str(cs), tuple(_box(cs)), fonts.match(c["font"], c["flags"])[2], c["font"], style=None if not _printed(p, cs) and is_scan(p) else _style(c))
    return None


def covered(page):
    """Fraction of the area covered by images. A scanned page is sometimes split into several pieces, so they are all added up."""
    seen, w, h = [0] * 100, page.rect.width / 100, page.rect.height / 100  # Divide the page into 100 x 100 cells and record covered cells as bits per row
    for i in page.get_image_info():
        r = fitz.Rect(i["bbox"]) * page.rotation_matrix & page.rect
        a, b = (min(100, max(0, round(x / w))) for x in (r.x0, r.x1))
        for y in range(max(0, round(r.y0 / h)), min(100, round(r.y1 / h))) if a < b else ():
            seen[y] |= (1 << b) - (1 << a)
    return sum(x.bit_count() for x in seen) / 10000


def is_scan(page):
    """A page mostly covered by a single picture is treated as a scan. Pictures in several pieces or with margins may be a document of arranged photos, so they count as
    a scan only when recognized text is laid under them."""
    area = abs(page.rect)
    return any(abs(fitz.Rect(i["bbox"]) * page.rotation_matrix & page.rect) > area * .7 for i in page.get_image_info()) or covered(page) > .4 and _unseen(page)


def _paper_ink(page, r):
    """Reads the surrounding paper color and the text color from the picture."""
    pm = page.get_pixmap(clip=r + (-2, -2, 2, 2), dpi=144, alpha=False)
    px = sorted((pm.pixel(x, y) for x in range(pm.width) for y in range(pm.height)), key=sum)
    if not px:
        return "#ffffff", "#000000"
    paper, ink = px[int(len(px) * .7)], px[int(len(px) * .02)]
    return "#%02x%02x%02x" % paper, "#%02x%02x%02x" % ink


def _shape(cs, st, path, idx):
    """Horizontal scale and letter spacing of a line. (glyph width scale, extra gap between characters, width of one space)"""
    mid = lambda v, d: sorted(v)[len(v) // 2] if v else d
    wide = mid([c["r"].width / c["size"] / w for c in cs if c["font"] == st["font"] and not c["c"].isspace() and (w := fonts.width(c["c"], path, idx))], 1)
    wide, gap = 1 if abs(wide - 1) < .01 else min(max(wide, .5), 1.5), spacing(cs)
    return wide, gap, mid([b["o"].x - a["o"].x for a, b in zip(cs, cs[1:]) if a["c"] == " "], fonts.width(" ", path, idx) * st["size"] * wide + gap)


def _face(c):
    """PC font for rewriting character c. (path, index, whether it is the same font). Fonts without a Unicode character map, like symbol fonts, can't be used."""
    path, idx, same = fonts.match(c["font"], c["flags"])
    return (path, idx, same) if fonts.tt(path, idx).getBestCmap() else (*fonts.by_menu("맑은 고딕", bool(c["flags"] & 16)), False)


def _main(cs):
    """A character in the style most of the line is written in."""
    cs = [c for c in cs if not c["c"].isspace()] or cs
    key = lambda c: (c["font"], round(c["size"], 1), c["color"])
    most = Counter(map(key, cs)).most_common(1)[0][0]
    return next(c for c in cs if key(c) == most)


def _style(c):
    """Style of character c in the terms of the font list. If the PC lacks the font, the name is the one used instead."""
    path, idx, _ = _face(c)
    name, bold = fonts.family(path, idx) or (fonts.shown(c["font"]) or "맑은 고딕", bool(c["flags"] & 16))
    return {"font": name, "size": round(c["size"], 1), "bold": bold or bool(_fat(c)[0]) and _fat(c)[1] is None, "color": c["color"]}


def style_of(cs):
    """Style of characters cs for newly added text. A font that added text can't use is replaced by the default one."""
    st = _style(_main(cs))
    f = fonts.installed().get(st["font"])
    if st["font"] not in fonts.menu() and (not f or f["no"]):
        st["font"] = fonts.home()
    return {**st, "size": min(max(st["size"], 4), 200)}


_FAT = 1 / 30  # Outline width for making a font without a bold file bold, relative to the font size. The value office programs use


def _fat(c):
    """Outline to draw when rewriting character c, (width relative to the font size, color or None for the text color). Width 0 if the font itself is enough."""
    if c.get("edge", c["color"]) != c["color"]:
        return c["line"], c["edge"]
    return c.get("line", _FAT) if fonts.thickened(c["font"], c["flags"]) or "line" in c and "bold" not in fonts.real_name(c["font"]).lower() else 0, None


def _outlines(page, cs):
    """Records on the characters of a line the width and color of the outline drawn over them, if there is one. That is how a font without a bold file is made bold."""
    box = _box(cs)
    if not any(kind == "stroke-text" and box.intersects(r) for kind, r in page.get_bboxlog()):
        return
    m, at, full = page.rotation_matrix, {}, set()
    spot = lambda p: (round(p.x), round(p.y))
    for s in page.get_texttrace():
        for c in s["chars"] if s["type"] in (0, 1) and s["size"] else ():
            if s["type"]:
                at[spot(fitz.Point(c[2]) * m)] = (s["linewidth"] or 0) / s["size"], "#%02x%02x%02x" % tuple(round(v * 255) for v in s["color"]) if len(s["color"]) == 3 else None
            else:
                full.add(spot(fitz.Point(c[2]) * m))
    for c in cs:
        if (k := spot(c["o"])) in at and k in full:
            width, color = at[k]
            c["edge"] = c["color"] if color is None or all(abs(x - y) < .02 for x, y in zip(rgb(color), rgb(c["color"]))) else color
            c["line"] = width if width <= (.1 if c["edge"] == c["color"] else .2) else _FAT  # The width is given before page scaling, so on a scaled page it can come out far too big


def _fitted(cs, path, idx, wide):
    """Groups characters to be rewritten in another font by the same scale needed to fit the original width. [(width scale, characters)]. Writing a narrow font at the
    original positions spreads words apart, and they read as broken.
    If no character leaves a gap, don't split; write them all as wide. Parentheses and commas look bold when stretched, so stretch them only when the gap would break
    the word."""
    def loose(c):
        return not c["c"].isspace() and c["r"].width - fonts.width(c["c"], path, idx) * c["size"] * wide > c["size"] * (.08 if c["c"].isalnum() else .2)
    if not any(map(loose, cs)):
        return [(wide, cs)]
    out, end = [], len(_str(cs).rstrip())
    for i, c in enumerate(cs):
        w = fonts.width(c["c"], path, idx) * c["size"]
        k = min(max(c["r"].width / w, .4), 2) if w and c["r"].width and (c["c"].isalnum() or c["c"].isspace() or loose(c)) and not fonts.missing(c["c"], path, idx) else wide
        k = 1 if abs(k - 1) < .02 else k
        if out and (abs(out[-1][0] - k) < .02 or i >= end):  # Attach trailing spaces to the preceding character
            out[-1][1].append(c)
        else:
            out.append((k, [c]))
    return out


def _printed(page, cs):
    """Whether the line is text printed over a background image. Text laid under a scan is invisible or below the image."""
    r, log = next((c["r"] for c in cs if not c["c"].isspace()), cs[0]["r"]), page.get_bboxlog()
    r = r + (r.width * .3, r.height * .3, -r.width * .3, -r.height * .3)
    last = lambda kind: max((i for i, (k, box) in enumerate(log) if k == kind and r.intersects(box)), default=-1)
    return all(c["seen"] for c in cs) and last("fill-text") > last("fill-image")


def _diff(old, new):
    """(number of matching characters at the start, number of matching characters at the end)"""
    a = b = 0
    while a < min(len(old), len(new)) and old[a] == new[a]:
        a += 1
    while b < min(len(old), len(new)) - a and old[-1 - b] == new[-1 - b]:
        b += 1
    return a, b


def _kind(c):
    return " " if c.isspace() else "0" if c.isdigit() or c in ",." else "가" if "가" <= c <= "힣" else "a" if c.isalpha() else c


def _cuts(page, cs, stop):
    """Character boundaries of one word in a scanned image. Recognized positions are estimates, so find spots that are blank in the image and best match the glyph
    widths. stop is the start of the next word to the right, or None."""
    import numpy as np
    z, size, box = 3, cs[0]["size"], _box(cs)
    left, right = box.x0 - size * .4, min(box.x1 + size * 2, page.rect.x1) if stop is None else max(stop - size * .1, box.x1)
    pm = page.get_pixmap(matrix=fitz.Matrix(z, z), clip=(left, box.y0 - size * .3, right, box.y1 + size * .3), colorspace=fitz.csGRAY, alpha=False)
    px = np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.stride)[:, :pm.width].astype(int)
    px = px < np.percentile(px, 70) - 60
    tail, edge = max(1, int((box.x1 - size * .6 - left) * z)), int(size * .45 * z)
    wall = next((k for k in range(tail, pm.width) if px[:, k].all()), pm.width)  # A vertical line taller than the characters is a table line
    ink = px[edge:-edge, :wall].mean(0)
    dark = [k for k in range(wall) if ink[k] > .02] or [wall]
    end = next((k for k, n in zip(dark, dark[1:]) if stop is None and k > tail and n - k > size * z), dark[-1])
    fit = max(.8, min((end / z - size * .4) / box.width, 1.5))  # Fit the recognized width to the actual word width
    ink = np.maximum(ink, (ink > .02) * .3)
    ink += .3 * np.convolve(ink, [1, 1, 1], "same")
    x = (np.arange(len(ink)) + .5) / z / size
    gap = x[None] - x[:, None]
    cost, back = ink + (x - .4) ** 2, []
    for c in cs:
        m = cost[:, None] + np.where(gap > 0, (gap - c["r"].width / size * fit) ** 2, 9)
        back.append(m.argmin(0))
        cost = m.min(0) + ink
    out = [int((cost + (x - .4 - box.width / size * fit) ** 2).argmin())]
    for b in reversed(back):
        out.append(int(b[out[-1]]))
    return [left + float(x[k]) * size for k in reversed(out)]


def _patch(page, lines, cs, new, beside=()):
    """Range to redraw in a scanned line. (count kept at the start, count kept at the end, word start, word end, character boundaries of the word, font size, width
    scale)
    Cut at digits, parentheses and symbols to keep it as narrow as possible, and widen to the whole word if the new text doesn't fit. beside holds Patches edited
    earlier and not yet put into the document; words are treated as broken there."""
    old, key = _str(cs), fonts.rescue(_str(cs) + new)
    n, (a, b), size = len(old), _diff(old, new), sorted(c["size"] for c in cs)[len(cs) // 2] * 1.05
    e = n - b
    walls, free = set(), lambda i: page.rect.x1
    if beside:
        from . import patch
        walls = {sum(c["o"].x < patch.start(m) - size * .1 for c in cs) for m in patch.level(beside, page.number, cs[0])}
        free = lambda i: patch.reach(beside, page.number, lines, cs, i, page.rect.x1)
    apart = lambda i: old[i - 1].isspace() or i in walls
    same = lambda i: 0 < i < n and i not in walls and _kind(old[i - 1]) == _kind(old[i]) != " "
    for word in (False, True):
        if not word and not (old[a:e] + new[a:len(new) - b]).strip():  # When only spacing changes, both the preceding and following words must be redrawn
            continue
        if a == e and a and not apart(a):
            a -= 1
        elif a == e < n and not old[e].isspace():
            e += 1
        while a and (not apart(a) if word else same(a)):
            a -= 1
        while e < n and (not (old[e].isspace() or e in walls) if word else same(e)):
            e += 1
        p, q = a, e
        while p and not apart(p):
            p -= 1
        while q < n and not old[q].isspace() and (q == a or q not in walls):
            q += 1
        stop = min((c["r"].x0 for ln in lines for c in ln if abs(c["o"].y - cs[0]["o"].y) < size * .5 and not c["c"].isspace() and c["r"].x0 > cs[max(q, 1) - 1]["r"].x0), default=None)
        cut = _cuts(page, cs[p:q], stop) if p < q else [cs[a]["r"].x0 if a < n else cs[-1]["r"].x1]
        x0, x1 = cut[a - p], cut[e - p]
        need = fonts.width(new[a:len(new) - n + e], *key) * size
        room = (x1 if e < q else page.rect.x1 if stop is None else stop - size * .2) - x0
        if e == q:
            room = min(room, free(q) - x0)
        if not word and need <= room / .75 and (e == q or x1 - x0 - need < size * .5):
            break
    if need > room / .6:
        raise EditError(TOO_LONG)
    return a, n - e, p, q, cut, size, min(1, room / need) if need else 1


def redrawn(data, jobs, beside=()):
    """Text where even unchanged characters get redrawn because the page is a scan. jobs is [(page, line number, original line, new line)]."""
    out = []
    with opened(stand(data, ns := {j[0] for j in jobs})) as d, bare(d, ns):
        for p, i, old, new in jobs:
            lines = page_lines(d[p])
            cs = lines[_line(lines, i, old)]
            if old != new and abs(cs[0]["dir"][0] - 1) < .01 and is_scan(d[p]) and not _printed(d[p], cs):
                a, b = _patch(d[p], lines, cs, new, beside)[:2]
                if (a, b) != _diff(old, new):
                    out.append(new[a:len(new) - b].strip())
    return out


def _line(lines, index, text):
    """Number of the line holding that text. If numbering changed because of an earlier edit, find it again by text."""
    for k in [index, *range(len(lines))]:
        if k < len(lines) and _str(lines[k]) == text:
            return k
    raise EditError("편집할 텍스트를 찾지 못했습니다. '본문 편집'을 선택한 뒤 수정할 텍스트를 클릭하세요.")


TOO_LONG = "텍스트가 한 줄에 들어가지 않아 변경 사항을 적용하지 않았습니다. 텍스트를 줄인 뒤 다시 시도하세요."


def _change(page, index, old, new, loose=None, beside=(), look=None):
    """Edits one line and reads it back to check that the new text landed in its proper order. If the line grew and overflowed, returns a notice.
    If loose is given, text newly drawn on a scanned page (Patch) is put there instead of into the document."""
    lines = page_lines(page)
    at = _line(lines, index, old)
    note = _edit(page, lines, lines[at], old, new, loose=loose, beside=beside, look=look)
    if loose:
        keep_order(page, lines, _edge(page, lines))
        return note
    now, first = page_lines(page), lines[at][0]
    i = place(now, first["o"], first["size"] * .5)
    # With a wide gap, the edited text reads as a separate line. Join new fragments from the left and treat them as one line
    part = sorted((cs for k, cs in enumerate(now) if k != i and abs(cs[0]["o"].y - first["o"].y) < first["size"] * .3 and place(lines, cs[0]["o"]) is None), key=lambda cs: cs[0]["r"].x0)
    part = ([now[i]] if i is not None else []) + part
    near = [cs for cs in now if abs(cs[0]["o"].y - first["o"].y) < first["size"] * .5]
    if not any("".join(new.split()) in "".join("".join(_str(cs).split()) for cs in v) for v in (part, near)):
        raise EditError("이 줄은 편집할 수 없습니다. '지우기'로 삭제한 뒤 새 텍스트를 삽입하세요.")
    keep_order(page, [*lines[:at], *part, *lines[at + 1:]], _edge(page, lines))
    return note


def _edit(page, lines, cs, old, new, dry=False, loose=None, beside=(), look=None):
    """Edits only the changed part of a line. Unchanged characters before and after are kept original where possible. With dry, returns the x coordinate where the new
    text would end, without editing."""
    if abs(cs[0]["dir"][0] - 1) > .01:
        raise EditError("회전된 텍스트나 세로쓰기 텍스트는 편집할 수 없습니다.")
    if old == new and not look:
        return ""
    scan = not _printed(page, cs) and is_scan(page)
    whole = scan or look or look is not None and _twins(lines, cs)  # Every character is written again
    if any(0xE000 <= ord(c) <= 0xF8FF or 0xD7B0 <= ord(c) <= 0xDFFF or c == "\ufffd" for c in (old if whole else old[_diff(old, new)[0]:])):  # Characters before the change are left as they are, such as a bullet that can't be read
        raise EditError("텍스트 정보가 손상되어 본문을 편집할 수 없습니다. '지우기'로 삭제한 뒤 새 텍스트를 삽입하세요.")
    if not scan:
        _outlines(page, cs)
        if whole and new.strip():
            return _restyle(page, lines, cs, old, new, look, dry)
    if scan:
        a, b, p, q, cut, size, wide = _patch(page, lines, cs, new, beside)
    else:
        a, b = _diff(old, new)
    mid, tail = new[a:len(new) - b], cs[len(old) - b:]
    st = cs[min(a, len(cs) - 1)]
    path, idx, exact = _face(st) if not scan else (*fonts.rescue(new), False)
    lack = fonts.missing(mid, path, idx)
    if lack:
        (path, idx), exact = fonts.rescue(mid, bool(st["flags"] & 16)), False
        lack = fonts.missing(mid, path, idx)
        if lack:
            raise EditError("PDF에 넣을 수 없는 문자가 있습니다. 삭제하거나 다른 문자로 바꾸세요: " + " ".join(lack))
    gone, core = cs[a:len(cs) - b], _core
    if scan:
        ref = _box(gone or [st])
        size = min(size, ref.height * .82)
        if dry:
            return cut[a - p] + sum(fonts.width(c, path, idx) for c in mid) * size * wide
        from . import patch
        spot = a, b, p, q, cut, size, wide
        got = patch.make(page, lines, cs, new, spot, _cuts, beside)
        paper, color = (None, "#000000") if got and got[1] else _paper_ink(page, _box(cs))
        dead = [core(c) for i, c in enumerate(cs[p:q], p) if not c["r"].is_empty and (not c["seen"] or a <= i < len(cs) - b)]
        if dead:  # In the image, erase only where we redraw. Characters left in the word are laid again, invisibly, at the same spot as in the image
            erase(page, dead, images=False, lines=False, notes=False)
            if paper:  # If the image can't be filled in, cover it with the surrounding background color
                erase(page, [fitz.Rect(cut[a - p], ref.y0 - 1, cut[len(cs) - b - p], ref.y1 + 1)], paper, lines=False, notes=False)
            slope = cs[0]["dir"][1] / cs[0]["dir"][0]
            for i, j in (p, a), (len(cs) - b, q):
                part, x, k = cs[i:j], cut[i - p], (cut[j - p] - cut[i - p]) / (_box(cs[i:j]).width or 1) if i < j else 1
                if part and slope:
                    patch.lay(page, _str(part), [x + (c["r"].x0 - part[0]["r"].x0) * k for c in part] + [cut[j - p]], part[0]["o"].y, cs[p]["size"], slope)
                else:
                    _put(page, [(c["c"], x + (c["r"].x0 - part[0]["r"].x0) * k, c["o"].y) for c in part if not c["seen"]], path, idx, cs[p]["size"], color, k, False, 3)
        if got:
            if got[0] and loose is not None:
                loose.append(got[0])
            elif got[0]:
                _place(page, got[0], {})
            return ""
        put, x = [], cut[a - p]
        for c in mid:
            put.append((c, x, ref.y1 - ref.height * .16))
            x += fonts.width(c, path, idx) * size * wide
        _put(page, put, path, idx, size, color, wide, False)
        return ""
    size, (wide, gap, space) = st["size"], _shape(cs, st, path, idx)
    put, end = [], cs[a]["o"].x if a < len(cs) else cs[-1]["r"].x1 + gap
    for c in mid:
        put.append((c, end, st["o"].y))
        end += space if c == " " else fonts.width(c, path, idx) * size * wide + gap
    shift = end - gap * tail[0]["made"] - tail[0]["o"].x if tail else 0  # Spaces made by the engine sit right against the preceding character
    moved, right = [c for c in tail if not c["made"]] if abs(shift) > .4 else [], tail[-1]["r"].x1 + shift if tail else end - gap
    if dry:
        return right
    if any("dingbats" in c["font"].lower() and "!" <= c["c"] <= "~" for c in moved):  # Symbols that read as Latin letters would turn into letters if rewritten
        raise EditError("이 줄은 편집할 수 없습니다. '지우기'로 삭제한 뒤 새 텍스트를 삽입하세요.")
    note = _spill(page, lines, cs, right)
    # Erase by touching only the center of each character. With tight spacing, glyph boxes overlap and neighbors would be erased too
    copies = _twins(lines, cs) if look is not None and not new.strip() else []  # Deleting a line deletes its shadow too
    dead = [core(c) for c in [*gone, *moved, *(c for ln in copies for c in ln)] if not c["r"].is_empty]
    _wipe(page, lines, [cs, *copies], dead)
    _put(page, put, path, idx, size, st["color"], wide, exact, fat=_fat(st))
    k = 0
    while k < len(moved):  # Following characters are grouped by identical style and moved with their original spacing
        c, j = moved[k], k
        while j < len(moved) and all(moved[j].get(q) == c.get(q) for q in ("font", "size", "color", "line", "edge")):
            j += 1
        p2, i2, same = _face(c)
        if fonts.missing(_str(moved[k:j]), p2, i2):
            (p2, i2), same = fonts.rescue(_str(moved[k:j]), bool(c["flags"] & 16)), False
        wide = _shape(cs, c, p2, i2)[0]
        parts = [(wide, moved[k:j])] if same else _fitted(moved[k:j], p2, i2, wide)
        for wide, part in parts:
            _put(page, [(x["c"], x["o"].x + shift, x["o"].y) for x in part], p2, i2, c["size"], c["color"], wide, same, blank=len(parts) > 1, fat=_fat(c))  # Space-only parts must be written too, so the words around them read as before
        k = j
    return note


def _core(c):
    """Center of a character. Erasing by the whole box would take neighbors with it where spacing is tight."""
    r = c["r"]
    return fitz.Rect(r.x0 + r.width * .4, r.y0 + r.height * .3, r.x1 - r.width * .4, r.y1 - r.height * .3)


def _dressed(c, look):
    """(path, index, whether the shape is the original one, outline as in _fat) for writing character c in the changed look."""
    path, idx, same = _face(c)
    if "font" not in look and "bold" not in look:
        return path, idx, same, _fat(c)
    now = _style(c)
    bold, name = look.get("bold", now["bold"]), look.get("font", now["font"])
    rim = _fat(c)
    if "font" not in look and not fonts.family(path, idx):  # Not in the list, so it can only be thickened
        return path, idx, same, rim if rim[1] else (_FAT if bold else 0, None)
    got = fonts.by_menu(name, bold)
    return *got, same and got == (path, idx), rim if rim[1] else (_FAT if bold and not fonts.has_bold(name) else 0, None)


def _lean(lines, cs):
    """Where a line keeps its place when its width changes. 0 at the left, .5 at the center, 1 at the right. Judged by which edge the lines above and below share."""
    x0, x1, size, y = cs[0]["r"].x0, _end(cs), cs[0]["size"], cs[0]["o"].y
    hit = [0, 0, 0]
    for ln in lines:
        a, b = ln[0]["r"].x0, _end(ln)
        if ln is cs or not _str(ln).strip() or abs(ln[0]["dir"][0] - 1) > .01 or abs(ln[0]["o"].y - y) < size * .5 or abs(ln[0]["o"].y - y) > size * 12 or abs((b - a) - (x1 - x0)) < size * .3:
            continue  # A line of the same width shares every edge and tells nothing
        for k, d in enumerate((a - x0, (a + b - x0 - x1) / 2, b - x1)):
            hit[k] += abs(d) < size * .12
    k = max((2, 0, 1), key=lambda k: hit[k])
    return k / 2 if hit[k] > 1 and hit[k] > hit[0] else 0


def _twins(lines, cs):
    """Other copies of a line written almost on top of it, such as a shadow."""
    s, o, size = _str(cs).strip(), cs[0]["o"], cs[0]["size"]
    return [ln for ln in lines if ln is not cs and abs(ln[0]["o"].y - o.y) < size * .25 and abs(ln[0]["o"].x - o.x) < size * .25 and _str(ln).strip() == s and abs(ln[0]["size"] - size) < size * .1]


def _drawn(page, lines):
    """The lines in the order they are drawn, bottom first."""
    m, at = page.rotation_matrix, {}
    for s in page.get_texttrace():
        for c in s["chars"]:
            p = fitz.Point(c[2]) * m
            at.setdefault((chr(c[0]), round(p.x), round(p.y)), []).append((s["seqno"], tuple(round(v * 255) for v in s["color"]) if len(s["color"]) == 3 else None))

    def when(cs):
        c = next((c for c in cs if not c["c"].isspace()), cs[0])
        got = at.get((c["c"], round(c["o"].x), round(c["o"].y)), [])
        mine = [n for n, color in got if color is None or "#%02x%02x%02x" % color == c["color"]] or [n for n, _ in got]
        return max(mine, default=-1)
    return sorted(lines, key=when)


def _wipe(page, lines, own, dead):
    """Erases the characters at dead, then writes back characters of other lines that lie under them and went with them. own is the lines being edited."""
    if not dead:
        return
    area = fitz.Rect(dead[0])
    for r in dead[1:]:
        area |= r
    mine = {id(c) for cs in own for c in cs}
    near = [(cs, c) for cs in lines for c in cs if not c["made"] and not c["c"].isspace() and id(c) not in mine and c["r"].intersects(area)]
    for cs in {id(cs): cs for cs, _ in near}.values():
        _outlines(page, cs)
    erase(page, dead, images=False, lines=False, notes=False)
    if not near:
        return
    spot = lambda c: (c["c"], round(c["o"].x), round(c["o"].y))
    left = {(ch, x + i, y + j) for cs in page_lines(page) for ch, x, y in map(spot, cs) for i in (-1, 0, 1) for j in (-1, 0, 1)}
    lost = [(cs, c) for cs, c in near if spot(c) not in left]
    for cs, c in lost:
        path, idx, same = _face(c)
        if abs(c["dir"][0] - 1) > .01 or fonts.missing(c["c"], path, idx):
            raise EditError("다른 텍스트와 겹쳐 있어 이 줄은 편집할 수 없습니다.")
        for wide, part in [(_shape(cs, c, path, idx)[0], [c])] if same else _fitted([c], path, idx, 1):
            _put(page, [(x["c"], x["o"].x, x["o"].y) for x in part], path, idx, c["size"], c["color"], wide, same, 0 if c["seen"] else 3, fat=_fat(c))


def _laid(cs, old, new, look, ratio):
    """Characters of a line in the changed look, starting where the line starts. ([(style, [(character, x, y)])], right edge)"""
    (a, b), n = _diff(old, new), len(old)
    st, src = cs[min(a, n - 1)], [*range(a), *[None] * (len(new) - a - b), *range(n - b, n)]
    faces, shapes, rows = {}, {}, []
    for k, (ch, i) in enumerate(zip(new, src)):
        c = st if i is None else cs[i]
        key = c["font"], c["flags"], c["color"], c["size"], c.get("line"), c.get("edge")
        if key not in faces:
            faces[key] = _dressed(c, look)
            shapes[key] = _shape(cs, c, *_face(c)[:2])
        (path, idx, same, fat), (wide, gap, space) = faces[key], shapes[key]
        first = _face(c)
        near = same or first[2] or (path, idx) == first[:2]
        wide = wide if near else 1  # The measured scale is the document's own only if it was measured with the same font
        if fonts.missing(ch, path, idx):
            (path, idx), same = fonts.by_menu("맑은 고딕", bool(c["flags"] & 16) or bool(look.get("bold"))), False
            if lack := fonts.missing(ch, path, idx):
                raise EditError("PDF에 넣을 수 없는 문자가 있습니다. 삭제하거나 다른 문자로 바꾸세요: " + " ".join(lack))
        size = c["size"] * ratio
        if i is not None and not first[2] and "font" not in look and (w := fonts.width(ch, path, idx) * c["size"]) and c["r"].width:  # A stand-in font is fitted to the original widths
            k2 = min(max(c["r"].width / w, .4), 2)
            wide = rows[-1][5] if rows and abs(rows[-1][5] - k2) < .02 else 1 if abs(k2 - 1) < .02 else k2
            broad = c["r"].width * ratio
        else:
            broad = c["r"].width * ratio if i is not None and same else fonts.width(ch, path, idx) * size * wide
        if i is not None and i + 1 < n and k + 1 < len(new) and src[k + 1] == i + 1:  # Still followed by the same character, so keep the gap between them
            step = cs[i + 1]["o"].x - c["o"].x
            step = step * ratio if ch.isspace() else broad + (step - c["r"].width) * ratio
        else:
            step = space * ratio if ch == " " else broad + gap * ratio
        rows.append([ch, step, broad, (path, idx, size, look.get("color", c["color"])), c["o"].y, wide, first[2] and wide != 1, fat])
    if any(not k.isalnum() and not k.isspace() and k * 5 in old for k in set(old)):
        _fill_leader(rows, _end(cs) - cs[0]["o"].x)
    x, right, out = cs[0]["o"].x, 0, []
    for ch, step, broad, style, y, wide, exact, fat in rows:
        style = *style, wide, exact, fat
        if out and out[-1][0] == style and abs(out[-1][1][-1][2] - y) < .01:
            out[-1][1].append((ch, x, y))
        else:
            out.append((style, [(ch, x, y)]))
        right = right if ch.isspace() else x + broad
        x += step
    return out, right


def _fill_leader(rows, width):
    """In a line with dot leaders, such as a table of contents, stretches or tightens the dots so the line ends where it did."""
    run, best = [], []
    for k, r in enumerate(rows):
        run = [*run, k] if run and rows[run[-1]][0] == r[0] else [k]
        if len(run) > len(best) and not r[0].isalnum() and not r[0].isspace():
            best = run
    if len(best) < 5:
        return
    last = max(k for k, r in enumerate(rows) if not r[0].isspace())
    if last == best[-1]:
        return
    end = sum(r[1] for r in rows[:last]) + rows[last][2]
    more = (width - end) / len(best)
    for k in best:
        r = rows[k]
        step = max(r[1] + more, r[3][2] * .1)
        if r[2] > step > 0:  # Squeeze dots of a font whose dots are as wide as a letter
            r[5] = max(r[5] * step / r[2], .2)
            r[2] = step
        r[1] = step


def _restyle(page, lines, cs, old, new, look, dry):
    """Rewrites a whole line in another font, size, weight or color. Styles not in look stay as they were for each character, and so does the spacing."""
    if any("dingbats" in c["font"].lower() and "!" <= c["c"] <= "~" for c in cs):
        raise EditError("이 줄은 편집할 수 없습니다. '지우기'로 삭제한 뒤 새 텍스트를 삽입하세요.")
    ratio = look["size"] / round(_main(cs)["size"], 1) if "size" in look else 1
    out, right = _laid(cs, old, new, look, ratio)
    left, end = cs[0]["r"].x0, _end(cs)
    move = max((end - right) * _lean(lines, cs), min(0, page.rect.x0 + 2 - left))
    right += move
    big, y = max(c["size"] for c in cs), cs[0]["o"].y
    if dry:
        return fitz.Rect(left + move, y - big * ratio * .85, right, y + big * ratio * .2)
    copies = _twins(lines, cs)
    own = [cs, *copies]
    rest = [ln for ln in lines if not any(ln is o for o in own)]
    note = _spill(page, [*rest, cs], cs, right)
    if move < -1 and not note and any(abs(ln[0]["o"].y - y) < big * .5 and left + move < _end(ln) and ln[0]["r"].x0 < left for ln in rest if _str(ln).strip()):
        note = " 줄이 길어져 옆 텍스트와 겹칩니다."
    if ratio > 1:
        top, low = fitz.Rect(left + move, y - big * ratio * .8, right, y - big * .8), fitz.Rect(left + move, y + big * .15, right, y + big * ratio * .15)
        if top.y0 < page.rect.y0:
            raise EditError("텍스트가 페이지를 벗어나 변경 사항이 적용되지 않았습니다. 텍스트 크기를 줄이고 다시 시도하세요.")
        if not note and any((q := _core(c)).intersects(top) or q.intersects(low) for ln in rest for c in ln if not c["c"].isspace()):
            note = " 텍스트 크기가 커져 위아래 텍스트와 겹칩니다."
    todo = []
    for ln in _drawn(page, own) if copies else own:
        if ln is cs:
            todo.append((out, 0))
        else:  # A copy keeps its own color
            _outlines(page, ln)
            was = _str(ln)
            todo.append((_laid(ln, was, was.replace(old.strip(), new.strip(), 1), {k: v for k, v in look.items() if k != "color"}, ratio)[0], 0 if ln[0]["seen"] else 3))
    _wipe(page, lines, own, [_core(c) for ln in own for c in ln if not c["r"].is_empty])
    for out, mode in todo:
        for (path, idx, size, color, wide, exact, fat), part in out:
            _put(page, [(c, x + move, y) for c, x, y in part], path, idx, size, color, wide, exact, mode, len(out) > 1, fat)
    return note


def _end(cs):
    return max((c["r"].x1 for c in cs if not c["c"].isspace()), default=0)


def _edge(page, lines):
    """Right edge of the page content. An earlier edit may already have overflowed, so use the value recorded at the first edit if there is one."""
    flat = [cs for cs in lines if abs(cs[0]["dir"][0] - 1) < .01 and _str(cs).strip()]
    return next(iter(kept(page)), 0) or max(max(map(_end, flat), default=0), page.rect.x1 - min((cs[0]["r"].x0 for cs in flat), default=0))


def _spill(page, lines, cs, right):
    """Notice about where the edited line grew and overflowed. Raises an error if it goes off the paper."""
    was, size, y = _end(cs), cs[-1]["size"], cs[-1]["o"].y
    if right < was + 2:
        return ""
    if right > page.rect.x1:
        raise EditError(TOO_LONG)
    if any(q.y0 < y - size * .3 < q.y1 and was - size * .3 < q.x0 < right for q in getattr(page.parent, "_beside", {}).get(page.number, ())):
        return " 줄이 길어져 옆 입력란과 겹칩니다."
    if any(abs(ln[0]["o"].y - y) < size * .5 and was - size * .3 < ln[0]["r"].x0 < right for ln in lines if ln is not cs and abs(ln[0]["dir"][0] - 1) < .01 and _str(ln).strip()):
        return " 줄이 길어져 옆 텍스트와 겹칩니다."
    if right > _edge(page, lines) + 2:
        return " 줄이 길어져 오른쪽 여백을 넘었습니다."
    return " 줄이 길어져 표의 선을 넘었습니다." if any(was < x < right for x in _bars(page, y - size * .3)) else ""


def _bars(page, y):
    """x coordinates of vertical lines crossing that height. Pages with too many lines, like drawings, are not examined."""
    out = []
    for g in page.get_drawings() if len(page.read_contents() or b"") < 400_000 else ():
        for k in g["items"]:
            r = fitz.Rect(k[1], k[2]).normalize() if k[0] == "l" else k[1] if k[0] == "re" else None
            if r and r.y0 <= y <= r.y1:
                out += [r.x0] if r.width < 2 else [r.x0, r.x1] if k[0] == "re" and "s" in g["type"] else []
    return out


def _put(page, cs, path, idx, size, color, wide, exact, mode=0, blank=False, fat=(0, None)):
    """Writes each character at its own position. cs is [(char, x, y)]. The size the engine reports is the mean of horizontal and vertical, so for the same font restore
    the height by the horizontal scale too. fat is the outline to add, as in _fat."""
    if not blank and not "".join(c for c, _, _ in cs).strip():
        return
    tw, font, (_, x0, y0) = fitz.TextWriter(page.rect), fonts.small("".join(c for c, _, _ in cs), path, idx), cs[0]
    low = sink(page)
    for c, x, y in cs:
        tw.append((x0 + (x - x0) / wide, y + low), c, font, size)
    tw.write_text(page, color=rgb(color), morph=(fitz.Point(x0, y0 + low), fitz.Matrix(wide, 1 / wide if exact else 1)) if wide != 1 else None, render_mode=2 if fat[0] and not mode else mode)
    if fat[0] and not mode:  # The library always writes the same outline width, in the text color
        doc, x = page.parent, page.get_contents()[-1]
        s = re.sub(rb"(?m)^[\d.]+ w$", b"%.4f w" % (size * fat[0]), doc.xref_stream(x))
        doc.update_stream(x, re.sub(rb"(?m)^[\d. ]+ (RG|G|K)$", b"%.4f %.4f %.4f RG" % tuple(rgb(fat[1])), s) if fat[1] else s)


def edit_line(data, line, new, notes=None, loose=None, beside=()):
    """The PDF with one line edited. If the line overflows, a notice goes into notes. If loose is given, text newly drawn on a scanned page is put there instead of the
    document, so it can be edited again until saved.
    beside holds the Patches and Masks put there earlier. A later Patch may be moved so the new text doesn't overlap it, but those touching a Mask are not moved."""
    new = new.replace("\n", " ")
    with opened(stand(data, [line.page])) as d:
        number_notes(d, [line.page])
        with bare(d, [line.page]):
            upright(d[line.page])
            p = d[line.page]
            olds = jpegs(d, [line.page]) if is_scan(p) else {}
            note = _change(p, line.index, line.text, new, loose, beside, line.look or {})
            if olds:
                back_to_jpeg(d, [line.page], olds)
            p = None
        if note and notes is not None:
            notes.append(note)
        return dump(d)


def pattern(query, case=False):
    """Matches even if spacing and letter case differ."""
    return re.compile(r"\s*".join(re.escape(c) for c in query if not c.isspace()) if len(query) > 1 else re.escape(query), 0 if case else re.I)


def cells(lines):
    """Neighboring cells for each line written one character per cell."""
    row = []
    for cs in lines:
        a, b, size = (row or [cs])[-1], cs, cs[0]["size"]
        one = len(_str(cs).strip()) == 1 and abs(cs[0]["dir"][0] - 1) < .01
        if row and not (one and abs(a[0]["o"].y - b[0]["o"].y) < size * .3 and 0 < b[0]["r"].x0 - a[-1]["r"].x1 < size * 4):
            yield row
            row = []
        row = row + [cs] if one else []
    yield row


def _chains(lines):
    """Lines to read on together when looking for words split at a line end or between cells. Two lines where the first fills to the right edge and continues below, and
    lines written one character per cell."""
    yield from cells(lines)
    for i, (a, b) in enumerate(zip(lines, lines[1:])):
        size, r, q = a[0]["size"], _box(a), _box(b)
        if abs(a[0]["dir"][0] - 1) + abs(b[0]["dir"][0] - 1) < .01 and abs(b[0]["size"] - size) < 1 and 0 < b[0]["o"].y - a[0]["o"].y < size * 3 and r.width > size * 8 and min(r.x1, q.x1) - max(r.x0, q.x0) > min(r.width, q.width) * .5:
            full = max(_box(cs).x1 for cs in lines[max(i - 1, 0):i + 3] if abs(cs[0]["size"] - size) < 1 and abs(cs[0]["r"].x0 - r.x0) < size * 2 and abs(cs[0]["o"].y - a[0]["o"].y) < size * 4)
            word = b[:len(_str(b).split(" ")[0]) or 1]  # If there is room left for the next line's first word, it isn't a continuation
            if r.x1 + _box(word).width > full:
                yield [a, b]


def find(data, query, case=False, split=False, body=()):
    """Pages in body are searched without fields and annotations. [(page, line, start position, screen rect, full line text, end position)]. With split, also finds words
    split over two lines or several cells, and stores a list of rects instead of the line number."""
    out = []
    if not query:
        return out
    rx = pattern(query, case)
    with opened(stand(data)) as d, bare(d, body):
        for p in d:
            lines = page_lines(p)
            for i, cs in enumerate(lines):
                s = _str(cs)
                for m in rx.finditer(s):
                    if m.end() > m.start():
                        out.append((p.number, i, m.start(), tuple(_box(cs[m.start():m.end()])), s, m.end()))
            for part in _chains(lines) if split else ():
                cs = [(k, c) for k, ln in enumerate(part) for c in ln]
                s = _str([c for _, c in cs])
                for m in rx.finditer(s):
                    got = [[c for k, c in cs[m.start():m.end()] if k == n and not c["c"].isspace()] for n in range(len(part))]
                    rects = [tuple(_box(g)) for g in got if g]
                    if len(rects) > 1:
                        out.append((p.number, rects, m.start(), rects[0], s, m.end()))
    return sorted(out, key=lambda h: (h[0], h[3][1], h[3][0])) if any(isinstance(h[1], list) for h in out) else out


def jobs(hits, new):
    """Lines to change [(page, line number, original line, new line)]. Within a line, replace from the back so earlier positions don't shift."""
    rows = {}
    for h in hits:
        rows.setdefault((h[0], h[1], h[4]), []).append(h)
    out = []
    for (p, i, s), hs in sorted(rows.items(), reverse=True):
        t = s
        for h in sorted(hs, key=lambda h: h[2], reverse=True):
            t = t[:h[2]] + new + t[h[5]:]
        out.append((p, i, s, t))
    return out


def singles(hits, new):
    """jobs split into one per replacement. Used to see what gets redrawn on a scanned page."""
    return [j for h in hits for j in jobs([h], new)]


def _steps(hits, new):
    """[(page, line number, [original line, line with one spot replaced, with two spots replaced, ...])]. Replaces one spot at a time from the back, leaving the
    characters in between untouched."""
    rows = {}
    for h in hits:
        rows.setdefault((h[0], h[1], h[4]), []).append(h)
    out = []
    for (p, i, s), hs in sorted(rows.items(), reverse=True):
        ls = [s]
        for h in sorted(hs, key=lambda h: h[2], reverse=True):
            ls.append(ls[-1][:h[2]] + new + ls[-1][h[5]:])
        out.append((p, i, ls))
    return out


LOCKED = "가리거나 지운 부분이 있는 줄입니다. 문서를 저장한 뒤 저장된 파일을 다시 열어 편집하세요."


def hidden_after(items, n, r, end):
    """Whether the line has a covered part to the right of the edit. If characters shift, covered content is exposed. end is the right edge of the line; covered cells
    beyond it don't shift."""
    return any(isinstance(m, Mask) and m.page == n and r[0] - m.w < m.x < end and min(m.y + m.h, r[3]) - max(m.y, r[1]) > min(r[3] - r[1], m.h) * .15 for m in items)


def reach(data, jobs, beside=()):
    """{(page, line number): right edge of the line after the change}. Used to check in advance whether a longer line would reach a neighboring covered area."""
    out = {}
    with opened(stand(data, ns := {j[0] for j in jobs})) as d, bare(d, ns):
        for p, i, old, new in jobs:
            lines = page_lines(d[p])
            cs = lines[_line(lines, i, old)]
            try:
                right = _edit(d[p], lines, cs, old, new, True, beside=beside) or 0
            except EditError:  # Lines that can't be edited are reported when actually editing
                right = 0
            out[p, i] = max(_box(cs).x1, right)
    return out


def spread(data, line, new):
    """Rectangle a line would take after being rewritten in line.look. Raises EditError if it cannot be."""
    with opened(stand(data, [line.page])) as d, bare(d, [line.page]):
        lines = page_lines(d[line.page])
        return tuple(_edit(d[line.page], lines, lines[_line(lines, line.index, line.text)], line.text, new, True, look=line.look or {}))


def _squeeze(s):
    return "".join(s.split())


def _again(page, index, want, step):
    """(line number, its text, its text after the next step) of a line changed a moment ago. An edit can make a gap read as a space, so spaces are ignored. Other lines
    can hold the same text, so the nearest one is taken."""
    ts, key = [_str(cs) for cs in page_lines(page)], _squeeze(want)
    k = min((k for k, t in enumerate(ts) if _squeeze(t) == key), key=lambda k: (abs(k - index), ts[k] != want), default=None)
    if k is None or ts[k] == want:
        return index if k is None else k, want, step
    a, b = _diff(want, step)
    gone, t = want[a:len(want) - b], ts[k]
    at = [i for i, c in enumerate(t) if not c.isspace()]
    p, q = len(_squeeze(want[:a])), len(at) - len(_squeeze(want[len(want) - b:]))  # Letters p to q are replaced
    i = at[p - 1] + 1 if p and gone[:1].isspace() else at[p] if p < len(at) else len(t)
    j = (at[q] if q < len(at) else len(t)) if gone[-1:].isspace() else at[q - 1] + 1 if q else 0
    return k, t, t[:i] + step[a:len(step) - b] + t[max(i, j):]


def replace(data, hits, new, notes=None, beside=(), skipped=None):
    """Replaces only the chosen spots. If lines overflow, notes gets a notice for each. If skipped is given, lines that can't be edited are left as they are and their
    hits are put there. Otherwise one such line stops the whole replacement."""
    if skipped is None:
        return _replace(data, hits, new, notes, beside)
    while hits:
        bad, said = {}, []
        out = _replace(data, hits, new, said, beside, bad)
        skipped += [h for h in hits if (h[0], h[1], h[4]) in bad]
        hits = [h for h in hits if (h[0], h[1], h[4]) not in bad]
        if hits and not any(bad.values()):  # If a line was left half changed, start over without it
            if notes is not None:
                notes += said
            return out
    return data


def _replace(data, hits, new, notes, beside, bad=None):
    """Does the work of replace. If bad is given, lines that can't be edited are put there with whether the page
    was touched before failing, and the rest is still tried."""
    ns = {h[0] for h in hits}
    with opened(stand(data, ns)) as d:
        number_notes(d, ns)
        with bare(d, ns):
            olds = jpegs(d, {n for n in ns if is_scan(d[n])})
            for p in ns:
                upright(d[p])
            for p, i, ls in _steps(hits, new):
                was = d[p].read_contents() if bad is not None else b""
                try:
                    note = ""
                    for k, (old, s) in enumerate(zip(ls, ls[1:])):
                        at, old, s = _again(d[p], i, old, s) if k else (i, old, s)
                        note = _change(d[p], at, old, s, beside=beside) or note
                except EditError as e:
                    if bad is not None:
                        bad[p, i, ls[0]] = d[p].read_contents() != was
                        continue
                    raise EditError(f"{p + 1}페이지에서 텍스트를 바꾸지 못했습니다. {e}") from e
                if note and notes is not None:
                    notes.append(note)
            if olds:
                back_to_jpeg(d, list(olds), olds)
        return dump(d)


_DASH = r"\s*[-‐-―−~]\s*"
_SEP = r"(?:\s*[-‐-―−~.)]\s*|\s)"  # Separators in phone numbers: hyphen, period, parenthesis, space
PII = {
    "주민번호": re.compile(r"(?<!\d)\d{6}\s*[-‐-―−~]?\s*([1-8]\d{6})(?!\d)"),
    "카드번호": re.compile(r"(?<!\d)([3-6]\d{3}%s?\d{4}%s?\d{4}%s?\d{4})(?!\d)" % (_SEP, _SEP, _SEP)),
    "전화번호": re.compile(r"(?<!\d)(0(?:1[016-9]|2|[3-6]\d|[78]0|50\d)%s\d{3,4}%s\d{4}|01[016-9]\d{7,8}|\+82%s?\(?0?\)?1[016-9]%s?\d{3,4}%s?\d{4})(?!\d)" % ((_SEP,) * 5)),
    "계좌번호": re.compile(r"(?<![\d-])(\d{2,6}(?:%s\d{2,8}){2,3}|\d{2,6}(?:\s\d{2,8}){2,3}|\d{10,16})(?![\d-])" % _DASH),
    "이메일": re.compile(r"([A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)"),
}
_BANK = re.compile("계좌|은행|농협|축협|신협|수협|뱅크|새마을금고|우체국|예금주|입금|송금|이체")
_NEAR = {"주민번호": re.compile("주민|외국인"), "카드번호": re.compile("카드"), "전화번호": re.compile("전화|연락|휴대|핸드폰|팩스|TEL|FAX", re.I), "계좌번호": _BANK}
_OWNER = re.compile("(법인등록번호|법인번호|법인등록)|주민|외국인|생년월일|성명|이름|대표")
_NOT_ACCOUNT = re.compile(r"^(\d{3}-\d{2}-\d{5}|(19|20)\d{2}-\d{1,2}-\d{1,2}|0\d{1,2}-\d{3,4}-\d{4}|\d{6}-\d{7})$")


def _luhn(s):
    """Check-digit test for card numbers."""
    t = 0
    for i, c in enumerate(reversed(s)):
        n = int(c) * (2 if i % 2 else 1)
        t += n - 9 if n > 9 else n
    return t % 10 == 0


def _is_company(lines, before, r):
    """Whether it is a corporate registration number. Looks for the nearest label: text before the number on the same line, then the cell to the left, then the cell
    above."""
    mid = (r.y0 + r.y1) / 2
    left = sorted(((q.x1, t) for _, t, q in lines if q.x1 <= r.x0 + 1 and q.y0 <= mid <= q.y1), reverse=True)
    left = left[:next((i for i, (_, t) in enumerate(left) if re.search(r"\d{6}\s*[-‐-―−~]?\s*\d{7}", t)), len(left))]  # Anything left of a cell holding another number is that number's label
    over = sorted(((q.y1, t) for _, t, q in lines if q.y1 <= r.y0 + 2 and q.x0 < r.x1 and r.x0 < q.x1), reverse=True)
    for t in (before, *(t for _, t in left + over if len(t) < 25)):  # A long sentence is not a field label
        t = "".join(re.split(r"\d{5,}", t)[-1].split())
        got = [*_OWNER.finditer(t)]
        if got:
            return bool(got[-1][1]) and "주민" not in t[max(0, got[-1].start() - 8):]  # A field labelled with both, like "Resident registration number (corporate registration number)", is treated as a resident number
    return False


_MISREAD = [(re.compile(r"(?<![^\s\d이)-])\(\)(?=[\d(_-])"), "0"), (re.compile(r"(?<!\w)이(?=[016-9][-_])|(?<=[\d-])이(?=[\d_-])"), "01"), (re.compile(r"(?<=\d)[_·•ㅡ=¯](?=\d)"), "-"),
            # Text recognition may misread a hyphen in an email address as a dash or underscore, or '.c' as a degree Celsius sign, or insert a nonexistent symbol after @
            (re.compile(r"(?<=[A-Za-z0-9])[‐-―−¯ㅡ·](?=[A-Za-z0-9])|(?<=[A-Za-z0-9])_(?=[A-Za-z0-9])(?!\S*@)"), "-"),
            (re.compile(r"(?<=@)[^\sA-Za-z0-9가-힣](?=[A-Za-z0-9])"), ""), (re.compile(r"(?<=[A-Za-z0-9])℃(?=[A-Za-z])"), ".c")]


def _tidy(cs):
    """Corrects numbers and email addresses in recognized lines where a hyphen was misread as an underscore, 01 as a Korean syllable, or 0 as a parenthesis, and removes
    the space that splits one number into two words."""
    for rx, to in _MISREAD:
        for m in reversed([*rx.finditer(_str(cs))]):
            r = _box(cs[m.start():m.end()])
            cs = cs[:m.start()] + [{**cs[m.start()], "c": c, "r": r} for c in to] + cs[m.end():]
    out = []
    for k, c in enumerate(cs):
        a, b = out[-1] if out else c, next((x for x in cs[k + 1:] if not x["c"].isspace()), c)
        if c["c"].isspace() and re.fullmatch(r"[\d-]{2}", a["c"] + b["c"]):
            if b["r"].x0 - a["r"].x1 < max(a["size"], b["size"]) * (.3 + .13 * (a["c"] + b["c"]).count("1")):  # A 1 has blank space on both sides, so it looks farther apart
                continue
        out.append(c)
    return out


def _whole(s, a, b, own):
    """If the middle of a number is misread as another character, only the rest is found, so widen the position to the adjoining parts of the same number. own is the set
    of characters used in the number."""
    odd = rf"[^\s:{own}]"
    left = re.search(rf"(?:(?<!\S){odd})?(?:[{own}]+{odd}{{1,2}})*[{own}]*$", s[:a])
    right = re.match(rf"[{own}]*(?:{odd}{{1,2}}[{own}]+)*(?:{odd}(?!\S))?", s[b:])
    return left.start(), b + right.end()


def _bleed(page, lines, r, side):
    """Extra width to cover outward from the end character r of a number (to the left if side is -1). If an unrecognized glyph appears to be attached, cover up to it; if
    a recognized character is right beside it, cover only so far that its center isn't cut."""
    import numpy as np
    mid, em = (r.y0 + r.y1) / 2, r.height * .75
    far = [r.x0 - q["r"].x1 if side < 0 else q["r"].x0 - r.x1 for cs, *_ in lines for q in cs if q["r"].y0 <= mid <= q["r"].y1 and not q["c"].isspace()]
    free = max(0, min([8 * em, *(v for v in far if v > -1)]))
    far = max(free, em * .6)
    box = fitz.Rect(r.x0 - far if side < 0 else r.x0, r.y0 - 2, r.x1 if side < 0 else r.x1 + far, r.y1 + 2) & page.rect
    if box.is_empty:
        return 0
    pm = page.get_pixmap(clip=box, dpi=144, colorspace=fitz.csGRAY, alpha=False)
    a = np.frombuffer(pm.samples, "uint8").reshape(pm.height, pm.stride)[:, :pm.width].astype(int)
    paper = np.bincount(a.ravel()).argmax()
    dark = a < paper - max(30, (paper - a.min()) * .4)
    ink = (dark[len(dark) // 4:-len(dark) // 4].any(0) & (dark.mean(0) < .95))[::side]  # Look only at the middle so underlines aren't included, and leave out table lines that fill top to bottom
    at = last = int(r.width * 2)
    for k in range(at, len(ink)):
        if ink[k]:
            last = k + 1
        elif k - last >= (em * .7 if k < at + free * 2 else 0):
            break
    return (last - at) / 2


def split_numbers(lines):
    """Character list joining numbers separated across cells or lines. Spots that may be a different number, such as an amount or negative value beside a date, are
    marked gap; the first character on the next line is marked next."""
    bits, solid = [], lambda cs: [c for c in cs if not c["c"].isspace()]
    for cs, s, _ in lines:
        for m in re.finditer(r"(?<!\S)[\d-](?:\s+[\d-](?!\S)){9,}|^[\s\d]*[-‐-―−~]?[\s\d]*$", s):  # Numbers spaced out one digit at a time, or cells holding only digits
            if m[0].strip():
                bits.append(solid(cs[m.start():m.end()]))
    bits.sort(key=lambda b: b[0]["r"].x0)
    used, rows = set(), {}  # rows is {height: order indices listed from the left}. Avoids comparing against every cell of other lines in number-heavy tables
    for k, b in enumerate(bits):
        rows.setdefault(round(b[0]["r"].y1), []).append(k)

    def after(k, a):
        """Order indices of the cells after k at the same height as character a."""
        far = a["size"] * .4
        near = (ks for y in range(math.floor(a["r"].y1 - far), math.ceil(a["r"].y1 + far) + 1) for ks in [rows.get(y, ())])
        return sorted(i for ks in near for i in ks[bisect_right(ks, k):] if i not in used and abs(a["r"].y1 - bits[i][0]["r"].y1) <= far)
    for k, run in enumerate(bits):
        if k in used:
            continue
        wide, todo = len(run) > 1, after(k, run[-1])
        while todo:
            k = todo.pop(0)
            a, b = run[-1], bits[k]
            c = b[0]
            if c["r"].x0 < a["r"].x1 - 1:
                continue
            if c["r"].x0 - a["r"].x1 > 5 * a["size"]:
                break
            used.add(k)
            if wide or len(b) > 1:  # If each cell holds several digits, join them with a hyphen
                run = run + [{**a, "c": "-"}] * (a["c"] + c["c"]).isdigit() + [{**c, "gap": True}] + b[1:]
            else:
                run = run + b
            wide = len(b) > 1
            todo = after(k, run[-1])
        yield run
    tops = sorted((q.y0, q.x0, k) for k, (_, _, q) in enumerate(lines))
    for cs, s, r in lines:
        a = re.search(r"\d[\d\s‐-―−~-]*$", s)
        near = tops[bisect_right(tops, ((r.y0 + r.y1) / 2, math.inf, 0)):] if a else ()
        under = next((k for *_, k in near if lines[k][2].x0 < r.x1 and r.x0 < lines[k][2].x1), None)
        if under is not None and lines[under][2].y0 - r.y0 <= 3 * r.height:
            o, t, _ = lines[under]
            b = re.match(r"\s*[‐-―−~-]?\s*\d[\d\s‐-―−~-]*", t)
            if b and (not a[0].rstrip()[-1].isdigit() or not b[0].lstrip()[0].isdigit() or re.search(r"(?<!\d)\d{6}\s*[‐-―−~-]\s*\d{1,6}\s*$", a[0])):  # Numbers split at a hyphen, and resident numbers split partway through the back half
                x, y = solid(cs[a.start():]), solid(o[:b.end()])
                yield x + [{**y[0], "next": True, **({"gap": True} if x[-1]["c"].isdigit() and not y[0]["c"].isdigit() else {})}] + y[1:]


def _level_lines(lines):
    """For each text direction, (lines rotated so text runs rightward [(character list, text, rect)], transform back to place). Lets vertical text find the neighboring
    cell and the line below just like horizontal text."""
    groups = {}
    for cs in lines:
        groups.setdefault(tuple(_level(cs[0]["dir"])), []).append(cs)
    for key, part in groups.items():
        m = fitz.Matrix(*key)
        if m != fitz.Matrix(1, 1):
            part = [[{**c, "r": c["r"] * m, "o": c["o"] * m, "dir": (1, 0)} for c in cs] for cs in part]
        yield [(cs, _str(cs), _box(cs)) for cs in part], ~m


def find_items(data, kinds=None):
    """[(kind, found text, [Mask])]. Business registration numbers and dates are excluded from account numbers. Account numbers without separators are found only when a
    word for bank or account is at the same height.
    A number or address split over two lines is one item, with one Mask per line."""
    from . import private
    out, kinds = [], kinds or private.KINDS
    kinds = sorted(kinds, key=lambda k: k != "이메일")  # Finding a number inside an email first would leave the rest of the email uncovered
    with opened(stand(data)) as d:
        for p in d:
            read = _unseen(p)
            scan = is_scan(p) or read
            for lines, back in _level_lines([_tidy(cs) if scan else cs for cs in page_lines(p)]):
                out += _find_in(p, lines, back, kinds, read, scan)
    return out


def find_private(data, kinds=None):
    """What find_items found, one entry per spot to cover [(kind, found text, Mask)]."""
    return [(k, s, m) for k, s, ms in find_items(data, kinds) for m in ms]


def _find_in(p, lines, back, kinds, read, scan):
    """find_items results from lines with the same direction. back is the transform from line coordinates to page coordinates."""
    from . import private
    out, taken = [], set()
    wide = (-1.5, -.5, 1.5, 1) if scan else (.3, 0, -.3, 0)  # Recognized text positions are estimates, so cover a little wider

    def level(r):
        """Text at the same height as rectangle r."""
        return " ".join(t for _, t, q in lines if q.y0 - 2 <= (r.y0 + r.y1) / 2 <= q.y1 + 2)

    def note(kind, text, parts, left=True, bleed=False):
        """parts is a character list per line. With bleed, unrecognized glyphs attached alongside are covered too. If left is False, don't widen to the left."""
        ms = []
        for part in parts:
            r = _box(part) + wide
            if bleed and read and back == fitz.Matrix(1, 1) and part[0]["dir"][0] > .9:
                r += (-_bleed(p, lines, part[0]["r"], -1) if left else 0, 0, _bleed(p, lines, part[-1]["r"], 1), 0)
            r = r * back
            ms.append(Mask(p.number, r.x0, r.y0, r.width, r.height))
        out.append((kind, text, ms))

    def halves(cs, a, b):
        """The number cut where it is split over two lines."""
        cut = next((i for i in range(a + 1, b) if "next" in cs[i]), b)
        return (cs[a:cut], cs[cut:b])[:1 + (cut < b)]
    rules = []  # Horizontal and vertical table lines. Read only when something split was found

    def ruled():
        if not rules:
            m, flat, tall = ~back, [], []
            for g in p.get_drawings() if len(p.read_contents() or b"") < 400_000 else ():
                for it in g["items"]:
                    if it[0] == "l":
                        boxes = [fitz.Rect(it[1], it[2]).normalize()]
                    elif it[0] == "re":
                        x = fitz.Rect(it[1])
                        boxes = [x] if min(x.width, x.height) < 2 else [fitz.Rect(x.x0, y, x.x1, y) for y in (x.y0, x.y1)] + [fitz.Rect(v, x.y0, v, x.y1) for v in (x.x0, x.x1)] if "s" in g["type"] else []
                    else:
                        boxes = []
                    for x in boxes:
                        x = fitz.Rect(fitz.Point(x.x0, x.y0) * m, fitz.Point(x.x1, x.y1) * m).normalize()
                        (flat if x.width > x.height else tall).append(x)
            rules.append((flat, tall))
        return rules[0]

    def filled(r):
        """Whether the line fills up to the table's right border."""
        return any(v.y0 <= (r.y0 + r.y1) / 2 <= v.y1 and 0 <= v.x0 - r.x1 < r.height for v in ruled()[1])

    def parted(r, q):
        """Whether two vertically adjacent lines are in different cells or paragraphs. Underlines and ruled fields don't meet vertical lines, so they don't separate cells.
        Lines more than three line heights apart count as continuous only if in the same cell."""
        flat, tall = ruled()
        a, b = min(r.x0, q.x0), max(r.x1, q.x1)
        for x in flat:
            if (r.y0 + r.y1) / 2 < x.y0 < (q.y0 + q.y1) / 2 and x.x0 < b and a < x.x1 and any(v.y0 - 2 <= x.y0 <= v.y1 + 2 and (v.x0 <= a + 1 or v.x0 >= b - 1) and x.x0 - 2 <= v.x0 <= x.x1 + 2 for v in tall):
                return True
        return q.y0 - r.y0 > 3 * r.height and not any(v.y0 <= (r.y0 + r.y1) / 2 and (q.y0 + q.y1) / 2 <= v.y1 for v in tall)
    for sure, text, parts in private.emails(lines, PII["이메일"], parted, filled) if "이메일" in kinds else ():
        if sure:
            taken.update(id(c) for part in parts for c in part)
        note("이메일" if sure else "이메일 조각", text, parts, bleed=True)
    for cs, apart in [(x[0], False) for x in lines] + [(cs, True) for cs in split_numbers(lines)]:
        s, beside = _str(cs), None
        for k in kinds:
            for a, b in private.numbers(k, s, lambda a, b: _box(cs[a:b]), level, lines) if k in private.RULES else ():
                if any(id(c) in taken for c in cs[a:b]) or any("gap" in c for c in cs[a:b]) and not private.NEAR[k].search(level(_box(cs[a:b]))):
                    continue
                taken.update(id(c) for c in cs[a:b])
                note(k, s[a:b], halves(cs, a, b))
            for m in PII[k].finditer(s) if k in PII else ():
                a, b = m.span(1)
                num, r = re.sub(r"\D", "", m.group(1)), _box(cs[a:b])
                if any(id(c) in taken for c in cs[a:b]) or k == "카드번호" and (apart or num == m.group(1)) and not _luhn(num):
                    continue
                first = _box(cs[m.start():next((i for i in range(m.start() + 1, b) if "next" in cs[i]), b)])  # If the number is split over two lines, the part on the first line
                if beside is None:
                    mids = [(q.y0 + q.y1) / 2 for q in (first, r)]
                    beside = "".join(t for _, t, q in lines if any(q.y0 - 2 <= mid <= q.y1 + 2 for mid in mids))
                if any("gap" in c for c in cs[m.start():m.end()]) and not _NEAR[k].search(beside):  # Keep tables full of digits from being mistaken for numbers
                    continue
                if k == "주민번호" and apart and not re.match(r"\d\d(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])", m.group(0)):
                    continue
                if k == "계좌번호":
                    if _NOT_ACCOUNT.match(re.sub(_DASH, "-", m.group(1))) or not 10 <= len(num) <= 16:
                        continue
                    if not re.search(r"[-‐-―−~]", m.group(1)) and not _BANK.search(beside):
                        continue
                if read and k in ("계좌번호", "이메일") and not apart:
                    a, b = _whole(s, a, b, r"\d-" if k == "계좌번호" else "A-Za-z0-9._%+-")
                taken.update(id(c) for c in cs[a:b])
                name = "법인등록번호" if k == "주민번호" and _is_company(lines, s[:m.start()], first) else k
                note(name, m.group(0), halves(cs, a, b), k != "주민번호", True)  # Keep the front half of the resident number
    for text, parts in private.addresses(lines, parted) if "주소" in kinds else ():
        note("주소", text, parts)
    return out
