"""Print layout. A paper-shaped PDF is made first so the preview and actual printing use the same result."""
import io
import re
from dataclasses import dataclass

import pymupdf as fitz
from PIL import Image

from . import fonts, lang
from .engine import LINE, MM, EditError, Mask, Note, Text, dump, mark_layers, opened, over, restore_layers, rgb, sink, stand, upright
from .ops import bake_for_print, page_span, ranges

PAPERS = {"A3": (297, 420), "A4": (210, 297), "A5": (148, 210), "B4": (257, 364), "B5": (182, 257),
          "Letter": (215.9, 279.4), "Legal": (215.9, 355.6), "A2": (420, 594), "A1": (594, 841), "A0": (841, 1189)}
LARGE = "A2", "A1", "A0"  # Drawing paper. Many printers do not support it, so it is used only when chosen explicitly
OTHERS = {"A6": (105, 148), "B3": (364, 515), "B2": (515, 728), "B1": (728, 1030), "B0": (1030, 1456)}  # Names used only to report the original size


@dataclass
class Layout:
    paper: str = "자동"          # If Auto, the paper that fits the document size
    orient: str = "자동"         # Auto, Portrait, Landscape
    scale: str = "맞춤"          # Fit, Shrink only, Actual, Custom
    percent: float = 100
    pages: str = ""              # "1-3, 5". All if empty
    subset: str = "모두"         # All, Odd, Even
    reverse: bool = False
    per: int = 1                 # Number of pages per sheet
    down: bool = False           # Fill vertically first
    booklet: bool = False
    poster: int = 1              # If greater than 1, split horizontally and vertically to print large
    margin: float = 5            # mm
    dx: float = 0
    dy: float = 0
    center: bool = True
    border: bool = False
    footer: str = ""             # Text added only when printing. {page}, {total}, {date}, {file}
    watermark: str = ""
    tile: float | None = None    # Gap (mm) when the watermark repeats over the sheet


@dataclass
class Plan:
    """What goes on one printed sheet and how large."""
    size: tuple    # Paper (width, height) mm
    pages: list    # [(page, original (width, height) mm, scale %)]
    cut: list      # Pages whose content goes beyond the paper or cell and gets cut off

    def real(self):
        """Whether it prints at actual size. Only what shows as 100% on screen counts as actual size."""
        return all(percent(k) == "100" for *_, k in self.pages)

    def text(self):
        paper, ks = f"용지 {paper_name(*self.size)}", sorted({k for *_, k in self.pages})
        if not ks:
            return f"{paper}, 빈 면"
        was = list(dict.fromkeys(paper_name(*wh) for _, wh, _ in self.pages))
        size = percent(ks[0]) if percent(ks[0]) == percent(ks[-1]) else f"{percent(ks[0])}~{percent(ks[-1])}"
        return f"원본 {was[0]}{f' 외 {len(was) - 1}종' if was[1:] else ''}, {paper}, 배율 {size}%"


def percent(k):
    return f"{round(k, 1):g}"


def paper_name(w, h):
    """Paper name and orientation. Sizes without a name are written in mm."""
    a, b = sorted((w, h))
    name = next((n for n, (x, y) in {**PAPERS, **OTHERS}.items() if abs(x - a) <= 1.5 and abs(y - b) <= 1.5), None)
    return f"{name or (f'{round(w / 25.4, 2):g}×{round(h / 25.4, 2):g}in' if lang.inches() else f'{w:.0f}×{h:.0f}mm')} {'가로' if w > h else '세로'}"


def _spills(page, clip, moved=False):
    """Whether there is any non-white content outside clip. Cutting off only empty margins is not reported. moved says whether the print position was moved."""
    r = page.rect
    if clip and all(abs(a - b) < (.001 if moved else .5) for a, b in zip(clip, r)):  # Difference from writing the paper size rounded
        return False
    shown, k = page.get_displaylist(), min(2, 3000 / max(r.width, r.height))

    def ink(q, k, at=(0, 0)):
        """Whether there is content inside rectangle q. Pixel boundaries are aligned to at so inner content touching it does not mix in."""
        if q.width < .01 or q.height < .01:
            return False
        pm = shown.get_pixmap(matrix=fitz.Matrix(k, 0, 0, k, -at[0] * k, -at[1] * k), colorspace=fitz.csGRAY, alpha=0, clip=q)
        return Image.frombytes("L", (pm.width, pm.height), pm.samples).getextrema()[0] < 250
    if not clip:
        return ink(r, k)
    c, far = clip & r, 2 / k  # Look at a larger scale just outside the boundary
    outside = []
    for d, z in ((far, 8), (max(r.width, r.height), k)):
        outside += [(fitz.Rect(c.x1, r.y0, c.x1 + d, r.y1), z, c.br), (fitz.Rect(r.x0, c.y1, r.x1, c.y1 + d), z, c.br)]
        outside += [(fitz.Rect(c.x0 - d, r.y0, c.x0, r.y1), z, c.tl), (fitz.Rect(r.x0, c.y0 - d, r.x1, c.y0), z, c.tl)]
    return any(ink(q & r, z, at) for q, z, at in outside)


def _paper(rect, o):
    name = o.paper
    if name == "자동":
        a, b = sorted((rect.width / MM, rect.height / MM))
        name = min((k for k in PAPERS if k not in LARGE), key=lambda k: abs(PAPERS[k][0] - a) + abs(PAPERS[k][1] - b))
        if o.per > 1 or o.booklet or a > 320:
            name = "A4" if o.per > 1 or o.booklet else "A3"
    return PAPERS[name]


def pick(n, o):
    idx = [i for r in ranges(o.pages, n) for i in r] if o.pages.strip() else list(range(n))
    if o.subset != "모두":
        idx = [i for i in idx if (i % 2 == 0) == (o.subset == "홀수")]
    if not idx:
        raise EditError("인쇄할 페이지가 없습니다.")
    return idx[::-1] if o.reverse else idx


def _place(pg, src, i, cell, o, plan=None):
    """Place a page within cell. Overflow is cut off. Returns the scale actually used. If plan is given, also record whether it gets cut."""
    r = src[i].rect
    fit = min(cell.width / r.width, cell.height / r.height)
    k = {"맞춤": fit, "축소만": min(1, fit), "실제": 1}.get(o.scale, o.percent / 100 * (fit if o.per > 1 or o.booklet else 1))
    w, h = r.width * k, r.height * k
    x, y = ((cell.x0 + cell.x1 - w) / 2, (cell.y0 + cell.y1 - h) / 2) if o.center else (cell.x0, cell.y0)
    box = fitz.Rect(x, y, x + w, y + h) + (o.dx * MM, o.dy * MM) * 2
    see = box & cell if o.per > 1 or o.booklet else box & pg.rect
    if see.is_empty:
        if plan and _spills(src[i], None):
            plan.cut.append(i)
        return k
    clip = fitz.Rect((see.x0 - box.x0) / k, (see.y0 - box.y0) / k, (see.x1 - box.x0) / k, (see.y1 - box.y0) / k)
    if plan and _spills(src[i], clip, bool(o.dx or o.dy)):
        plan.cut.append(i)
    if src[i].get_contents():
        pg.show_pdf_page(see, src, i, clip=clip, keep_proportion=False)
    if o.border:
        pg.draw_rect(see, color=(.6, .6, .6), width=.5)
    return k


_GRID = {1: (1, 1), 2: (2, 1), 4: (2, 2), 6: (3, 2), 8: (4, 2), 9: (3, 3), 16: (4, 4)}


def build(data, o, name="", today="", plans=None, check=lambda: None):
    """(paper-shaped PDF, scale % of the first sheet). If a list is given in plans, a Plan is put in it per sheet. check is called per sheet; to stop, raise
InterruptedError there."""
    with opened(data) as d:
        bake_for_print(d)
        data = d.tobytes()
    src = opened(stand(data))
    layers, known = mark_layers(src), {}
    idx = pick(len(src), o)
    for i in sorted({*idx}):
        upright(src[i], known)
    out, first = fitz.open(), 100.0
    m, gap = o.margin * MM, 6
    with src, out:
        if o.booklet:
            n = (len(idx) + 3) // 4 * 4
            seq, lo, hi = [], 0, n - 1
            while lo < hi:
                seq += [hi, lo, lo + 1, hi - 1]
                lo, hi = lo + 2, hi - 2
            slots, per = [idx[s] if s < len(idx) else None for s in seq], 2
        else:
            slots, per = idx, o.per
        for at in range(0, len(slots), per):
            check()
            group = slots[at:at + per]
            one = src[next(i for i in group if i is not None)].rect if any(i is not None for i in group) else src[idx[0]].rect
            a, b = _paper(one, o)
            W, H = a * MM, b * MM
            tall = one.height >= one.width
            c, r = _GRID[per]
            wide = o.orient == "가로" or o.orient == "자동" and (
                not tall if per in (1, 4, 9, 16) else tall)
            if o.booklet:
                wide = True
            if wide:
                W, H = H, W
            if per in (2, 6, 8) and not o.booklet and W < H:
                c, r = r, c
            if o.poster > 1 and per == 1:
                k = _poster(out, src, group[0], W, H, m, o)
                first = k * 100 if at == 0 else first
                if plans is not None:
                    plans += [Plan((W / MM, H / MM), [(group[0], (one.width / MM, one.height / MM), k * 100)], []) for _ in range(o.poster ** 2)]
                continue
            pg = out.new_page(width=W, height=H)
            plan = None if plans is None else Plan((W / MM, H / MM), [], [])
            if plan:
                plans.append(plan)
            cw, ch = (W - 2 * m - (c - 1) * gap) / c, (H - 2 * m - (r - 1) * gap) / r
            for j, i in enumerate(group):
                if i is None:
                    continue
                col, row = (j // r, j % r) if o.down and per > 1 else (j % c, j // c)
                x, y = m + col * (cw + gap), m + row * (ch + gap)
                k = _place(pg, src, i, fitz.Rect(x, y, x + cw, y + ch), o, plan)
                if plan:
                    plan.pages.append((i, (src[i].rect.width / MM, src[i].rect.height / MM), k * 100))
                if at == 0 and j == (1 if group[0] is None else 0):
                    first = k * 100
        if layers:
            restore_layers(out)
        _notes(out, o, name, today)
        return dump(out), round(first, 1)


def _poster(out, src, i, W, H, m, o):
    """Print one page large, split into o.poster x o.poster sheets. They overlap by 8mm so they can be joined."""
    n, lap, r = o.poster, 8 * MM, src[i].rect
    iw, ih = W - 2 * m, H - 2 * m
    k = min((iw * n - lap * (n - 1)) / r.width, (ih * n - lap * (n - 1)) / r.height)
    for y in range(n):
        for x in range(n):
            pg = out.new_page(width=W, height=H)
            x0, y0 = x * (iw - lap) / k, y * (ih - lap) / k
            clip = fitz.Rect(x0, y0, x0 + iw / k, y0 + ih / k) & r
            if not clip.is_empty:
                pg.show_pdf_page(fitz.Rect(m, m, m + clip.width * k, m + clip.height * k), src, i, clip=clip, keep_proportion=False)
    return k


def _notes(out, o, name, today):
    if o.watermark.strip():
        if o.tile is None:
            for p in out:
                watermark(p, o.watermark.strip())
        else:
            tiled(out, range(len(out)), lambda w, h: words_tile(o.watermark.strip(), w, h), o.tile)
    if o.footer.strip():
        key = fonts.rescue(o.footer)
        for p in out:
            s = o.footer.replace("{쪽}", "{페이지}").replace("{페이지}", str(p.number + 1)).replace("{전체}", str(len(out))).replace("{날짜}", today).replace("{파일}", name)
            s = "".join(" " if c in fonts.missing(s, *key) else c for c in s)
            tw = fitz.TextWriter(p.rect)
            tw.append(((p.rect.width - fonts.width(s, *key) * 8.5) / 2, p.rect.height - max(12, o.margin * MM * .55)), s, fonts.small(s, *key), 8.5)
            tw.write_text(p, color=(.25, .25, .25))


def words_tile(text, w, h, opacity=.16, angle=45):
    """A small PDF page holding text once, turned by angle, for repeating on a page of w by h."""
    key = fonts.rescue(text, True)
    lack = fonts.missing(text, *key)
    if lack:
        raise EditError("워터마크에 넣을 수 없는 문자가 있습니다. 삭제하거나 다른 문자로 바꾸세요: " + " ".join(lack))
    size = min(max(9, (w * w + h * h) ** .5 * .026), w * .8 / max(1, fonts.width(text, *key)))
    long, turn = fonts.width(text, *key) * size, fitz.Matrix(angle)
    box = (fitz.Rect(-long / 2, -size * .6, long / 2, size * .6) * turn)
    d = fitz.open()
    p = d.new_page(width=box.width, height=box.height)
    c, tw = fitz.Point(box.width / 2, box.height / 2), fitz.TextWriter(p.rect)
    tw.append((c.x - long / 2, c.y + size * .35), text, fonts.small(text, *key), size)
    tw.write_text(p, color=(.35, .35, .35), opacity=opacity, morph=(c, turn))
    return d


def tiled(d, ns, make, gap, overlay=True):
    """Repeats what make(width, height) draws all over pages ns of d, gap mm apart. The mark is stored once, and pages of one size share one sheet of it."""
    done = {}
    try:
        for n in ns:
            page = d[n]
            W, H = page.rect.width, page.rect.height
            if (at := (round(W), round(H))) not in done:
                with make(W, H) as one:
                    w, h = one[0].rect.width, one[0].rect.height
                    dx, dy = w + gap * MM, h + gap * MM
                    grow = max(1, (W * H / (dx * dy) / 1500) ** .5)  # Tiny marks on a huge page would take long to draw
                    dx, dy = dx * grow, dy * grow
                    sheet = done[at] = fitz.open()
                    p = sheet.new_page(width=W, height=H)
                    p.show_pdf_page(fitz.Rect(0, 0, w, h), one, 0, keep_proportion=False)
                    x = p.get_contents()[-1]
                    unit = re.search(rb"q\s[^Q]*?Do\s+Q", sheet.xref_stream(x))[0]
                    cols, rows = int(W // dx) + 1, int(H // dy) + 1
                    left, top = (W - (cols - 1) * dx - w) / 2, (H - (rows - 1) * dy - h) / 2  # Even margins; what sticks out is cut by the page
                    sheet.update_stream(x, b"\n".join(b"q 1 0 0 1 %.3f %.3f cm %s Q" % (left + i * dx, -(top + j * dy), unit) for j in range(rows) for i in range(cols)))
            page.show_pdf_page(page.rect, done[at], 0, overlay=overlay)
    finally:
        for s in done.values():
            s.close()


def watermark(page, text, opacity=.16, color=(.35, .35, .35), angle=45):
    key = fonts.rescue(text, True)
    lack = fonts.missing(text, *key)
    if lack:
        raise EditError("워터마크에 넣을 수 없는 문자가 있습니다. 삭제하거나 다른 문자로 바꾸세요: " + " ".join(lack))
    r = page.rect
    size = min(110, (r.width ** 2 + r.height ** 2) ** .5 * .62 / max(1, fonts.width(text, *key)))
    w = fonts.width(text, *key) * size
    c = fitz.Point(r.width / 2, r.height / 2)
    tw = fitz.TextWriter(r)
    low = sink(page)
    tw.append((c.x - w / 2, c.y + size * .35 + low), text, fonts.small(text, *key), size)
    tw.write_text(page, color=color, opacity=opacity, morph=(c + (0, low), fitz.Matrix(angle)))


TOKENS = "{페이지}", "{전체}", "{날짜}", "{파일}", "{쪽}"
LINES = [(up, side) for up in ("머리글", "바닥글") for side in ("왼쪽", "가운데", "오른쪽")]


def tokens(s, page, total, today, name):
    for k, v in (("{페이지}", page), ("{전체}", total), ("{날짜}", today), ("{파일}", name)):
        s = s.replace(k, str(v))
    return s


def roman(n):
    """n written as i, ii, iii."""
    out = ""
    for v, s in ((1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"), (50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")):
        out, n = out + s * (n // v), n % v
    return out


def header(sizes, n, texts, start=1, skip_first=False, name="", today="", font="맑은 고딕", bold=False, size=9.0, color="#404040", gap=12.0, small=False):
    """Header and footer [Text] to add to page n. EditError if they go off the page or overlap each other.
    sizes is the (width, height) of the pages in the document, texts is {position in LINES: text}, gap is the distance from the paper edge (mm). If the first page is
    excluded, numbers and the total page count also start from the next page. With small, page numbers are written as i, ii, iii."""
    (W, H), m, key, out = sizes[n], gap * MM, fonts.by_menu(font, bold), []
    own = roman if small else str
    say = {at: s for at in LINES if (s := tokens(texts.get(at, "").strip(), own(n - skip_first + start), own(len(sizes) - skip_first + start - 1), today, name))}
    if say and (2 * m >= W or (m + size) * len({up for up, _ in say}) > H):
        raise EditError(f"{n + 1}페이지의 '페이지 가장자리와의 간격'이 너무 큽니다. 간격을 줄이세요.")
    for up in ("머리글", "바닥글"):
        last, end = "", 0
        for side, s in [(side, s) for (at, side), s in say.items() if at == up]:
            w = fonts.width(s, *key) * size
            if w > W - 2 * m:
                raise EditError(f"{n + 1}페이지의 {up} {side}에 입력한 내용이 페이지 너비보다 깁니다. 내용을 짧게 입력하거나 글꼴 크기를 줄이세요.")
            x = m if side == "왼쪽" else W - m - w if side == "오른쪽" else (W - w) / 2
            if last and x < end + size / 4:  # Without at least one space of separation, they read as one text
                raise EditError(f"{n + 1}페이지의 {up} {last}{'와' if last == '가운데' else '과'} {side}에 입력한 내용이 서로 겹칩니다. 내용을 짧게 입력하거나 글꼴 크기를 줄이세요.")
            last, end = side, x + w
            y = m + size * .8 if up == "머리글" else H - m
            out.append(Text(n, x, y - fonts.ascent(*key) * size, s, font, size, color, bold))
    return out


def lay(sizes, texts, start=1, skip_first=False, pages=None, **look):
    """{page: header and footer [Text] to add}. pages are the pages to add to, all if absent. If some pages cannot take them, EditError lists all pages sharing the same
reason."""
    if not any(s.strip() for s in texts.values()):
        raise EditError("머리글이나 바닥글에 넣을 내용을 입력하세요.")
    out, bad = {}, {}  # bad is {reason: pages that cannot take them}
    for n in range(len(sizes)) if pages is None else pages:
        if n or not skip_first:
            try:
                out[n] = header(sizes, n, texts, start, skip_first, **look)
            except EditError as e:
                bad.setdefault(str(e).partition("페이지")[2], []).append(n + 1)
    for why, ps in bad.items():
        raise EditError(f"{page_span(ps)}페이지{why}")
    return out


def headers(data, texts, start=1, skip_first=False, pages=None, step=lambda i, n: None, **look):
    """Add headers and footers to the document. The other values are the same as for lay."""
    with opened(stand(data, pages)) as d:
        for n, ts in lay([(p.rect.width, p.rect.height) for p in d], texts, start, skip_first, pages, **look).items():
            step(n, len(d))
            upright(d[n])
            write(d[n], ts)
        return dump(d)


FORMS = "1", "- 1 -", "1쪽", "1 / 10", "i, ii, iii"  # Ways to write a page number, as shown in the list


def numbered(form, k, last):
    """Page number k of last written in form, one of FORMS."""
    return roman(k) if form == FORMS[4] else f"{k} / {last}" if form == FORMS[3] else form.replace("1", str(k))


def numbers(sizes, where="하단 가운데", start=1, total=False, skip_first=False, size=10, pages=None, form="1", font="", bold=False, color="#000000"):
    """{page: page number [Text] to add}. If the first page is excluded, counting starts from the next page. total is the same as the form with the last number."""
    font = font or fonts.home()
    key, out = fonts.by_menu(font, bold), {}
    for n in range(len(sizes)) if pages is None else pages:
        if n or not skip_first:
            (W, H), k = sizes[n], n - skip_first + start
            s = numbered("1 / 10" if total else form, k, len(sizes) - skip_first + start - 1)
            w = fonts.width(s, *key) * size
            if w > W or size * LINE + 24 > H:
                raise EditError(f"{n + 1}페이지에 페이지 번호가 모두 들어가지 않습니다. 글꼴 크기를 줄이세요.")
            x = min(40, (W - w) / 2) if "왼쪽" in where else max(W - w - 40, (W - w) / 2) if "오른쪽" in where else (W - w) / 2
            out[n] = [Text(n, x, (max(34, 24 + size) if "상단" in where else H - 24) - fonts.ascent(*key) * size, s, font, size, color, bold)]
    return out


def number_pages(data, where="하단 가운데", start=1, total=False, skip_first=False, size=10, pages=None, **look):
    """Add page numbers to the document. The values are the same as for numbers."""
    with opened(stand(data, pages)) as d:
        for n, ts in numbers([(p.rect.width, p.rect.height) for p in d], where, start, total, skip_first, size, pages, **look).items():
            upright(d[n])
            write(d[n], ts)
        return dump(d)


def hidden(ts, items):
    """Whether header and footer ts for a page, if written into the page content, would be hidden by items placed on the document. Covering erases characters it barely
grazes, so the surroundings are checked too."""
    rs = [(t.page, fitz.Rect(t.x, t.y, t.x + fonts.width(t.text, *fonts.by_menu(t.font, t.bold)) * t.size, t.y + t.size * LINE) + (-2, -2, 2, 2)) for t in ts]
    on = lambda i, r: r.intersects((i.x, i.y, i.x + i.w, i.y + i.h)) if isinstance(i, Mask) else over(i, r)
    return any(i.page == n and on(i, r) for i in items if not isinstance(i, (Note, Text)) for n, r in rs)  # Notes and text do not hide the content beneath


def write(page, ts):
    """Write header and footer ts on the page."""
    for t in ts:
        x, key = t.x, fonts.by_menu(t.font, t.bold)
        for s, k in fonts.runs(t.text, *key):
            tw = fitz.TextWriter(page.rect)
            tw.append((x, t.y + fonts.ascent(*key) * t.size + sink(page)), s, fonts.small(s, *k), t.size)
            tw.write_text(page, color=rgb(t.color))
            x += fonts.width(s, *k) * t.size


def mark_all(data, text, opacity=.16, angle=45, pages=None, tile=None):
    """Add text faintly to each page. tile is the gap (mm) when it repeats over the page."""
    with opened(stand(data, pages)) as d:
        if tile is not None:
            ns = list(range(len(d)) if pages is None else pages)
            for n in ns:
                upright(d[n])
            tiled(d, ns, lambda w, h: words_tile(text, w, h, opacity, angle), tile)
            return dump(d)
        for n in range(len(d)) if pages is None else pages:
            upright(d[n])
            watermark(d[n], text, opacity, angle=angle)
        return dump(d)


PLACES = {"가운데": (.5, .5), "상단 가운데": (.5, 0), "상단 왼쪽": (0, 0), "상단 오른쪽": (1, 0), "하단 가운데": (.5, 1), "하단 왼쪽": (0, 1), "하단 오른쪽": (1, 1)}


def mark_image(data, png, where="가운데", wide=.4, opacity=.2, behind=False, pages=None, tile=None):
    """Add a faint picture such as a logo to each page. wide is the ratio to the page width; with behind it goes behind the page content. tile is the gap (mm) when it
    repeats over the page."""
    im = Image.open(io.BytesIO(png)).convert("RGBA")
    im.putalpha(im.getchannel("A").point(lambda a: round(a * opacity)))
    if im.width > 1600:
        im = im.resize((1600, round(im.height * 1600 / im.width)), Image.LANCZOS)
    b = io.BytesIO()
    im.save(b, "PNG")
    fx, fy = PLACES[where]

    def one(w, h):
        o, k = fitz.open(), w * wide
        p = o.new_page(width=k, height=k * im.height / im.width)
        p.insert_image(p.rect, stream=b.getvalue())
        return o
    with opened(stand(data, pages)) as d:
        if tile is not None:
            ns = list(range(len(d)) if pages is None else pages)
            for n in ns:
                upright(d[n])
            tiled(d, ns, one, tile, not behind)
            return dump(d)
        x = 0
        for n in range(len(d)) if pages is None else pages:
            p = d[n]
            upright(p)
            W, H, m = p.rect.width, p.rect.height, 24
            w = min(W * wide, (H - 2 * m) * im.width / im.height, W - 2 * m)
            h = w * im.height / im.width
            r = fitz.Rect(0, 0, w, h) + (m + (W - 2 * m - w) * fx, m + (H - 2 * m - h) * fy) * 2
            x = p.insert_image(r, stream=None if x else b.getvalue(), xref=x, overlay=not behind)
        return dump(d)
