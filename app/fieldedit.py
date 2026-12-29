"""Change values of fields already in the PDF with Find and Replace. Text in fields and annotations shows up in Find but is not part of the page content, so page
content editing does not change it."""
import re
from dataclasses import dataclass, replace
from itertools import groupby

import pymupdf as fitz

from . import blanks, calc, fonts
from .engine import EditError, LINE, Mask, Text, _box, _key, _nums, _value, dump, forget_fields, opened, page_lines
from .textedit import pattern

COMBO, EDIT, COMB = 1 << 17, 1 << 18, 1 << 24  # Flags set on a field (drop-down list, also accepts values not in the list, one character per cell)
FULL = "입력란에 내용이 모두 들어가지 않습니다. 내용을 줄여서 입력하세요."
LOCKED = "자동 계산되거나 읽기 전용인 입력란"


@dataclass(frozen=True)
class InField:
    """Held in place of a line number when a match is inside a field or annotation. Characters a to b of value text. text is None if the position in the value is
    unknown, and name is also None for annotations."""
    name: str | None
    text: str | None = None
    a: int = 0
    b: int = 0
    spot: tuple = ()  # Order for placing results. Matches in one field follow reading order, even if the text appears upside down on screen


def spot(r):
    """Order for placing rectangle r top to bottom, left to right. Slightly different font sizes count as the same line."""
    return round((r[1] + r[3]) / 12), r[0]


def find(data, query, pages):
    """Search the fields and annotations of pages. Returns the same as textedit.find, with InField where the line number would be."""
    rx, out = pattern(query), []
    with opened(data) as d:
        every = calc._all(d)[0]
        whose = {x: f for f in every.values() for x in f.kids}
        for n in pages:
            d.xref_set_key(d.page_xref(n), "Contents", "null")  # Read without page content so it does not mix with text printed alongside
        for n in pages:
            page = d[n]
            boxes, lines = [(w.xref, w.rect * page.rotation_matrix) for w in page.widgets() or []][::-1], {}  # With overlapping fields, the later one shows on top
            for ln in page_lines(page):
                for x, cs in groupby(ln, lambda c: next((x for x, r in boxes if (c["r"].tl + c["r"].br) / 2 in r), 0)):
                    lines.setdefault(x, []).append([*cs])
            for x, rows in lines.items():
                f = whose.get(x)
                texts = [t for t in (f.show(f.raw)[0], f.raw, *(k for k, v in _options(d, f).items() if v == f.raw)) if t] if f and f.kind in ("Tx", "Ch") else []
                for part in [rows] if x else [[ln] for ln in rows]:
                    seen = lambda ls: "".join("".join(c["c"] for ln in ls for c in ln).split())
                    text = next((t for ls in (part, part[::-1]) for t in texts if (part := ls) and "".join(t.split()).startswith(seen(ls))), None)  # Upside-down text may be read from the bottom line first
                    s = "\n".join("".join(c["c"] for c in ln) for ln in part)
                    cs = [c for ln in part for c in [*ln, None]]
                    at, got = [k for k, c in enumerate(text or "") if not c.isspace()], []
                    for m in rx.finditer(s):
                        own = [c["r"] for c in cs[m.start():m.end()] if c and not c["c"].isspace()]
                        k = len("".join(s[:m.start()].split()))
                        if own:
                            r = own[0]
                            for q in own[1:]:
                                r = r | q
                            got.append((InField(f.name if f else "" if x else None, text, *((at[k], at[k + len(own) - 1] + 1) if text else ())), m.start(), tuple(r), s, m.end()))
                    out += [(n, replace(i, spot=min(spot(g[2]) for g in got)), *g) for i, *g in got]
    return out


def swap(hits, new):
    """Value with the matches replaced by the new text. A field shown in several places finds the same characters several times, so replace once. None if the position is
    unknown."""
    text = hits[0][1].text
    if any(h[1].text != text for h in hits) or text is None:
        return None
    for a, b in sorted({(h[1].a, h[1].b) for h in hits}, reverse=True):
        text = text[:a] + new + text[b:]
    return text


def _places(d, every):
    """{field name: [(page, rectangle on screen, number)]}."""
    whose, out = {x: f.name for f in every.values() for x in f.kids}, {}
    for x, (n, r, _) in calc._spots(d, whose.keys()).items():
        out.setdefault(whose[x], []).append((n, r, x))
    return out


def _low(d, x, key):
    """Value of key written on field x, its parents or the whole form."""
    for _ in range(30):
        if v := calc._told(d, x, key)[1] or (_value(d, x, key) if key != "DA" else ""):
            return v
        kind, up = _key(d, x, "Parent")
        if kind != "xref":
            break
        x = int(up.split()[0])
    a, s = calc._base(d, d.pdf_catalog(), "AcroForm")
    return calc._told(d, a, s + key)[1] if key == "DA" else ""


def _options(d, f):
    """{displayed text: stored value} of a choice field."""
    if "Opt" not in f.own:
        return {}
    m = fitz.mupdf
    o = m.pdf_dict_gets(m.pdf_load_object(m.pdf_document_from_fz_document(d), f.own["Opt"]), "Opt")
    same = [m.pdf_to_text_string(x) for x in (m.pdf_array_get(o, i) for i in range(m.pdf_array_len(o))) if m.pdf_is_string(x)]
    return {**{s: s for s in same}, **calc._choices(d, f.own["Opt"])}


def _write(d, f, x, text):
    """(rectangle placed so text is upright, texts, rotation angle) to draw at place x of field f. Font size, colour and alignment follow the field."""
    deg = int((_nums(_value(d, x, "MK/R")) or [0])[0]) % 360
    box = fitz.Rect(_nums(_value(d, x, "Rect"))[:4]).normalize()
    w, h = (box.height, box.width) if deg % 180 else (box.width, box.height)
    look, font = _low(d, x, "DA"), "맑은 고딕"
    key, m = fonts.by_menu(font), re.search(r"([\d.]+)\s+Tf", look)
    size, color = float(m[1]) if m else 0, "#000000"
    if m := re.search(r"((?:[\d.]+\s+){1,4})(g|rg|k)\b", look):
        v = _nums(m[1])
        if len(v) == {"g": 1, "rg": 3, "k": 4}[m[2]]:
            v = v * 3 if len(v) == 1 else [(1 - c) * (1 - v[3]) for c in v[:3]] if len(v) == 4 else v
            color = "#" + "".join(f"{round(min(max(c, 0), 1) * 255):02x}" for c in v)
    wide = lambda s: fonts.width(s, *key)
    put = lambda s, x, y: Text(0, x, y, s, font, size, color)
    most = int((_nums(_low(d, x, "MaxLen")) or [0])[0])
    if f.flags & COMB and most and not f.flags & (calc.MULTI | COMBO):
        size = size or min(12, h * .7)
        gap = {"right": most - len(text), "center": (most - len(text)) // 2}.get(f.align, 0)
        ms = [put(c, (gap + k + .5) * w / most - wide(c) * size / 2, (h - size * LINE) / 2) for k, c in enumerate(text)]
    elif f.flags & calc.MULTI:
        size = size or 11
        while len(rows := blanks.wrap(text, w - 4, size, key)) * size * LINE > h - 2 and size > 6:
            size -= .5
        if len(rows) * size * LINE > h:
            raise EditError(FULL)
        side = lambda s: {"right": w - 2 - wide(s) * size, "center": (w - wide(s) * size) / 2}.get(f.align, 2)
        ms = [put(s, side(s), 2 + k * size * LINE) for k, s in enumerate(rows)]
    else:
        if wide(text) * calc.LEAST > w - 4:  # A truncated value reads as a different value
            raise EditError(FULL)
        size = max(calc.LEAST, min(size or max(8, min(11, h * .62)), (w - 4) / wide(text) * .99 if wide(text) else 99))
        ms = [put(text, {"right": w - 2 - wide(text) * size, "center": (w - wide(text) * size) / 2}.get(f.align, 2), (h - size * LINE) / 2)]
    return fitz.Rect(0, 0, w, h), ms, deg


def plan(data, hits, new, items):
    """Plan for replacing matches hits in fields and annotations with new. items is what was added to the document. ({field to change: (new value, places)}, places
    skipped because covered, [(reason not changed, number of places)])."""
    own, bad, veiled, out = {}, {}, [], {}
    for h in hits:
        own.setdefault(h[1].name, []).append(h)
    with opened(data) as d:
        every = calc._all(d)[0]
        places = _places(d, every)

        def why(name, hs):
            """Reason it cannot be changed. If it can, add it to out."""
            if not name:
                return "주석에 있는 텍스트" if name is None else "바꿀 수 없는 입력란"
            f, opts, text = every[name], _options(d, every[name]), swap(hs, new)
            most = int((_nums(_low(d, f.x, "MaxLen")) or [0])[0])
            if f.flags & calc.RO:
                return LOCKED
            if f.kind != "Tx" and not (f.kind == "Ch" and f.flags & COMBO):
                return "목록이나 버튼에 있는 텍스트"
            if text is None:
                return "일부만 따로 바꿀 수 없는 입력란"
            if opts and text not in opts and not f.flags & EDIT:
                return "목록에 없는 값이 되는 입력란"
            if f.kind == "Tx" and most and len(text) > most:
                return "문자 수 제한을 넘는 입력란"
            try:
                for _, _, x in places[name]:
                    _write(d, f, x, text)
            except EditError:
                return "내용이 모두 들어가지 않는 입력란"
            out[name] = text, hs
        for name, hs in own.items():
            if any(isinstance(m, Mask) and m.page == n and r.intersects(_box(m)) for n, r, _ in places.get(name, ()) for m in items):
                veiled += hs  # Changing covered text would push the covered characters out
            elif s := why(name, hs):
                bad[s] = bad.get(s, 0) + len(hs)
    return out, veiled, [*bad.items()]


def retext(data, texts):
    """(content, changed pages) with field values and appearances changed to the new text. texts is {field: new text}."""
    with opened(data) as d:
        tree = calc._all(d)[0]
        places, jobs, turns = _places(d, tree), [], {}
        for name, text in texts.items():
            f = tree[name]
            calc.set_value(d, f, _options(d, f).get(text, text))
            for n, _, x in places[name]:
                r, ms, turns[x] = _write(d, f, x, text)
                jobs.append(((n, tuple(r), "", x), ms))
        calc._draw(d, jobs, turns)
        forget_fields(d)
        return dump(d), {n for name in texts for n, *_ in places[name]}
