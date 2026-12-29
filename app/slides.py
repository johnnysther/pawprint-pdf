"""Convert a PDF to a PowerPoint file. One slide per page; text becomes text boxes at the original positions and photos become images. Lines and shapes go into the
background image."""
import io
import math
import re
import unicodedata
import zipfile
from functools import lru_cache
from xml.sax.saxutils import escape

import pymupdf as fitz
from PIL import Image, ImageChops

from . import fonts
from .engine import BAD, EditError, opened, page_lines

EMU = 12700  # 1 point
DPI = 180  # Background resolution
_NS = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
_TREE = '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'


def _odd(c):
    """Things that cannot be carried over as characters, such as symbols not in the character map. Left in the background."""
    return c == "\ufffd" or unicodedata.category(c[0]) in ("Co", "Cn", "Cs", "Cc") if c else True


def _pieces(cs):
    """Split a line where it is spaced apart, so table cells or distant text do not end up in one text box."""
    def apart(a, c):
        """Gap from the end of character a to c."""
        return math.hypot(c["o"].x - a["o"].x, c["o"].y - a["o"].y) - (a["r"].height if abs(a["dir"][1]) > .5 else a["r"].width)
    gaps = sorted(apart(a, c) for a, c in zip(cs, cs[1:]))
    out, now, usual = [], [], max(0, gaps[len(gaps) // 2]) if gaps else 0
    for c in cs:
        if not c["c"].isspace() and (not c["seen"] or _odd(c["c"])):
            if now:
                out.append(now)
            now = []
            continue
        if now:
            a = now[-1]
            gap = apart(a, c)
            if gap - usual > a["size"] * .18 and gap < a["size"] * 1.2 and not a["c"].isspace() and not c["c"].isspace():  # A word space made only by widening the gap, without a space character
                now.append({**a, "c": " ", "o": fitz.Point(a["o"].x + (c["o"].x - a["o"].x) * .75, a["o"].y + (c["o"].y - a["o"].y) * .75)})
            if gap > a["size"] * 1.2 or a["c"].isspace() and c["c"].isspace() or abs(a["size"] - c["size"]) > max(a["size"], c["size"]) * .6:
                out.append(now)
                now = []
        now.append(c)
    out.append(now)
    trim = []
    for p in out:
        while p and p[-1]["c"].isspace():
            p = p[:-1]
        while p and p[0]["c"].isspace():
            p = p[1:]
        if p:
            trim.append(p)
    return trim


def _strip(page, p):
    """Narrow bands passing through text p only. Characters caught in these bands are erased."""
    if p[0]["dir"] == (1, 0):
        out, parts = [], []
        for c in p:  # Characters with a different height or size, such as superscripts, are erased only if passed through separately
            if parts and abs(parts[-1][-1]["o"].y - c["o"].y) < c["size"] * .05 and abs(parts[-1][-1]["size"] - c["size"]) < c["size"] * .1:
                parts[-1].append(c)
            else:
                parts.append([c])
        for q in parts:
            mid, h = q[0]["o"].y - q[0]["size"] * .3, q[0]["size"] * .06
            out.append(fitz.Rect(q[0]["r"].x0 + q[0]["r"].width * .4, mid - h, q[-1]["r"].x1 - q[-1]["r"].width * .4, mid + h))
        return out
    return [fitz.Rect(c["r"].x0 + c["r"].width * .4, c["r"].y0 + c["r"].height * .4, c["r"].x1 - c["r"].width * .4, c["r"].y1 - c["r"].height * .4) for c in p]


def _shot(page, k):
    pm = page.get_pixmap(matrix=fitz.Matrix(k, k), alpha=False, annots=False)
    return Image.frombytes("RGB", (pm.width, pm.height), pm.samples)


def _beneath(page, lines, chars):
    """(numbers of characters overwritten by other text, numbers of characters crossed by shapes or images drawn after them). When characters are covered with a
rectangle or image and written over, the picture at that spot does not tell whether the lower ones are hidden, so the drawing order is checked."""
    log, at = page.get_bboxlog(), {}
    cover = [(i, *r) for i, (kind, r) in enumerate(log) if kind in ("fill-path", "fill-image", "fill-shade", "fill-imgmask")]
    if not cover or not chars:
        return set(), set()
    import numpy as np
    spans = [(t["seqno"], chr(c[0]), *c[2], *c[3]) for t in page.get_texttrace() for c in t["chars"]]
    for n, c, x, y, *_ in spans:
        at.setdefault((c, round(x), round(y)), []).append(n)
    cover, back, out, under = np.array(cover, float), page.derotation_matrix, set(), set()
    late = np.array([(n, *r) for n, _, _, _, *r in spans], float).reshape(-1, 5)
    of, twin = {}, {}
    for c in chars:
        o = c["o"] * back
        if ns := {n for dx in (0, -1, 1) for dy in (0, -1, 1) for n in at.get((c["c"], round(o.x) + dx, round(o.y) + dy), ())}:
            (of if len(ns) == 1 else twin)[id(c)] = max(ns) if len(ns) == 1 else ns
    for cs in lines if twin else ():  # If the same character is in the same spot, like a 0 in a rewritten amount, treat it as drawn together with the characters around it
        for way in (cs, cs[::-1]):
            last = None
            for c in way:
                if id(c) in twin and last in twin[id(c)]:
                    of.setdefault(id(c), last)
                last = of.get(id(c), last)
    for c in chars:
        r, n = c["r"] * back, of[id(c)] if id(c) in of else max(twin.get(id(c), {-1}))
        if n < 0:
            continue
        x, y = (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2
        over = cover[(cover[:, 0] > n) & (cover[:, 1] <= x) & (cover[:, 3] >= x) & (cover[:, 2] <= y) & (cover[:, 4] >= y), 0]
        if len(over):
            under.add(id(c))
            w = r.width * .2
            if ((late[:, 0] > over.min()) & (late[:, 1] < r.x1 - w) & (late[:, 3] > r.x0 + w) & (late[:, 2] < y) & (late[:, 4] > y)).any():
                out.add(id(c))
    return out, under


HURT = *BAD, TypeError, KeyError, IndexError, OSError  # Errors raised by the engine and the table-finding parts when reading a broken page


def snapshot(doc, n):
    """(image, extension) and page rectangle to use in place of an unreadable page. If it cannot even be drawn, report what the problem is."""
    try:
        page = doc[n]
        im, b = _shot(page, min(DPI / 72, 4000 / max(page.rect.width, page.rect.height))), io.BytesIO()
        im.save(b, "JPEG", quality=90)
        return (b.getvalue(), "jpeg"), fitz.Rect(page.rect)
    except HURT as e:
        raise EditError(f"{n + 1}페이지가 손상되어 저장할 수 없습니다. 이 페이지를 삭제한 뒤 다시 저장하세요.") from e


def flatten(doc):
    """Merge field values and annotations into the page content. Notes and hidden annotations are removed so they are not carried over."""
    try:
        _flatten(doc)
    except HURT as e:
        raise EditError("문서가 손상되어 이 형식으로 저장할 수 없습니다. PDF로 저장한 뒤 다시 시도하세요.") from e


def _flatten(doc):
    for p in doc:
        for a in list(p.annots()):
            if a.type[0] in (fitz.PDF_ANNOT_TEXT, fitz.PDF_ANNOT_POPUP) or a.flags & (fitz.PDF_ANNOT_IS_HIDDEN | fitz.PDF_ANNOT_IS_NO_VIEW):
                p.delete_annot(a)
    doc.bake()


def lines_of(page):
    """Lines of the page. Direction as well as character positions is converted to how it appears on screen."""
    m, lines = page.rotation_matrix, page_lines(page)
    for c in (c for cs in lines for c in cs):
        x, y = c["dir"]
        c["dir"] = round(x * m.a + y * m.c, 4), round(x * m.b + y * m.d, 4)
    return lines


def lift(page, lines, z, scan=False):
    """What _lift gives, and with scan also the text read from the picture itself."""
    ps, bare = _lift(page, lines, z)
    if scan:
        from .scantext import read
        more, bare = read(bare, z)
        ps = ps + more
    return ps, bare


def _lift(page, lines, z):
    """Strip the text from a page. (visible texts, picture of the page without text). Characters that are covered by something or off the page, so stripping them leaves
the look unchanged, are not carried over. If only part of a text is covered, only the covered characters are left out."""
    full, chars = _shot(page, z), [c for cs in lines for c in cs if c["seen"] and not c["c"].isspace() and not _odd(c["c"])]
    if not chars:
        return [], full
    lost, under = _beneath(page, lines, chars)
    back, at = page.derotation_matrix * ~page.transformation_matrix, []
    for r in (r for cs in lines for p in _pieces(cs) for r in _strip(page, p)):
        r = r * back
        at += [r.x0, r.y1, r.x1, r.y1, r.x0, r.y0, r.x1, r.y0]
    a = page.add_redact_annot(page.rect * page.derotation_matrix, fill=False, cross_out=False)  # Adding one per text takes nearly a minute on drawings with lots of text
    page.parent.xref_set_key(a.xref, "QuadPoints", "[" + " ".join(f"{v:.3f}" for v in at) + "]")
    page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE, text=fitz.PDF_REDACT_TEXT_REMOVE)
    import numpy as np
    bare = _shot(page, z)
    diff = np.asarray(ImageChops.difference(full, bare))
    diff = (diff[..., 0] > 3) | (diff[..., 1] > 3) | (diff[..., 2] > 3)
    high, wide = diff.shape
    total = np.zeros((high + 1, wide + 1), np.int32)  # Precomputed sums so the number of changed pixels in a rectangle is known at once
    np.cumsum(np.cumsum(diff, 0, np.int32), 1, out=total[1:, 1:])
    for c in chars:
        r = c["r"]
        w = r.width * .1 if id(c) in under and r.width > 2 / z else 0  # For partly covered text, look only inside so neighboring characters are not caught. If nothing covers it, look at everything so small characters with strokes only at the edges are not missed
        x0, x1, y0, y1 = max(0, int((r.x0 + w) * z)), math.ceil((r.x1 - w) * z) + 1, max(0, int(r.y0 * z)), math.ceil(r.y1 * z) + 1
        x0, x1, y0, y1 = min(x0, wide), min(max(x1, 0), wide), min(y0, high), min(max(y1, 0), high)
        if x1 <= x0 or y1 <= y0 or not total[y1, x1] - total[y0, x1] - total[y1, x0] + total[y0, x0]:
            lost.add(id(c))
    return [p for cs in lines for p in _pieces([c for c in cs if id(c) not in lost])], bare


def _photos(doc, page):
    """Photos to take out so they can be moved separately [(number, rectangle, file content, extension)]. Tilted or flipped ones and backgrounds covering almost the
whole page are not taken out."""
    out = []
    for i in page.get_image_info(xrefs=True):
        a, b, c, d, *_ = fitz.Matrix(i["transform"]) * page.rotation_matrix
        r = fitz.Rect(i["bbox"]) * page.rotation_matrix
        if not i["xref"] or min(a, d) <= 0 or abs(b) + abs(c) > .01 * (a + d) or r.width < 8 or r.height < 8 or not page.rect.contains(r) or abs(r) > abs(page.rect) * .7 or any(x == i["xref"] for x, *_ in out):
            continue
        try:
            got = doc.extract_image(i["xref"])
            if got.get("smask") or got["ext"] not in ("jpeg", "jpg", "png"):
                pm = fitz.Pixmap(doc, i["xref"])
                if pm.colorspace is None:
                    continue  # A stamp-shaped image whose color is set separately
                if pm.colorspace.n > 3:
                    pm = fitz.Pixmap(fitz.csRGB, pm)
                im = Image.open(io.BytesIO(pm.tobytes("png"))).convert("RGB")
                if got.get("smask"):  # The picture holding transparency may differ in size
                    im.putalpha(Image.open(io.BytesIO(fitz.Pixmap(doc, got["smask"]).tobytes("png"))).convert("L").resize(im.size))
                b = io.BytesIO()
                im.save(b, "PNG")
                got = {"image": b.getvalue(), "ext": "png"}
            elif got.get("colorspace", 3) > 3:
                continue
        except (*BAD, OSError, KeyError):
            continue
        out.append((i["xref"], r, got["image"], "png" if got["ext"] == "png" else "jpeg"))
    return out


def _apart(doc, page, full, k):
    """Switch to the page with photos removed and return the removed photos. A photo that looks even slightly different from the original when removed and placed back
stays in the background. If something covers part of it, the photo file still contains the covered part."""
    got = _photos(doc, page)
    while got:
        with fitz.open() as one:
            one.insert_pdf(doc, from_page=page.number, to_page=page.number)
            p = one[0]
            to = dict(zip((i["xref"] for i in page.get_image_info(xrefs=True)), (i["xref"] for i in p.get_image_info(xrefs=True))))  # The placement order is the same in the copy
            for x, *_ in got:
                p.delete_image(to[x])
            again = _shot(p, k)
        for _, r, png, _ in got:
            im = Image.open(io.BytesIO(png)).convert("RGBA").resize((max(1, round(r.width * k)), max(1, round(r.height * k))), Image.BOX if r.width * k < 4000 else Image.BILINEAR)
            again.paste(im, (round(r.x0 * k), round(r.y0 * k)), im)
        fine = [g for g in got if _same_look(full, again, g[1], k)]
        if len(fine) == len(got):
            break
        got = fine
    for x, *_ in got:
        page.delete_image(x)
    return got


def _same_look(a, b, r, k):
    """Whether two pictures look the same in rectangle r. Compare the average color of each small cell. Edges may differ slightly because images are downscaled
differently, so they are excluded."""
    at = (round(r.x0 * k) + 3, round(r.y0 * k) + 3, round(r.x1 * k) - 3, round(r.y1 * k) - 3)
    if at[2] - at[0] < 6 or at[3] - at[1] < 6:
        return False
    n = max(3, round(k * 3.2))
    x, y = (im.crop(at).resize((max(1, (at[2] - at[0]) // n), max(1, (at[3] - at[1]) // n)), Image.BOX) for im in (a, b))
    return max(hi for _, hi in ImageChops.difference(x, y).getextrema()) < 40


@lru_cache(512)
def _font(name, flags):
    """(path, index) of a PC font. If the same font is missing, only those with Myeongjo in the name use Batang and the rest use Malgun Gothic. The serif flag written in
PDFs is often wrong."""
    path, idx, same = fonts.match(name, flags)
    if (same or name.lower().startswith(("helvetica", "times", "courier", "arial"))) and fonts.tt(path, idx).getBestCmap():  # Those without a Unicode character map, like symbol fonts, cannot be used
        return path, idx
    serif = re.search(r"batang|myung|myeong|mj|명조|바탕|serif|roman|garamond|georgia|song", name, re.I) and not re.search("sans", name, re.I)
    thick = flags & 16 or re.search(r"bold|heavy|black|head|gyeongothic|견고딕|헤드", name, re.I)
    return fonts.by_menu("바탕" if serif else "맑은 고딕", bool(thick))


@lru_cache(256)
def _name(path, idx):
    """Font name registered in Windows and whether it is a bold font. PowerPoint finds fonts by this name."""
    t = fonts.tt(path, idx)["name"]
    return t.getDebugName(1) or "Malgun Gothic", "bold" in (t.getDebugName(2) or "").lower()


def _runs(p):
    """[(text, style, letter spacing)] grouping characters written in the same style. Letter spacing is the gap added to match the original width."""
    out, main = [], max(p, key=lambda c: c["size"])
    for i, c in enumerate(p):
        up = (main["o"].y - c["o"].y) / main["size"] if c["dir"] == (1, 0) and c["size"] < main["size"] * .8 else 0  # Superscripts and subscripts
        key = c["font"], max(.5, round(c["size"] * 2) / 2), c["color"], bool(c["flags"] & 16), bool(c["flags"] & 2), round(up, 1) if abs(up) > .12 else 0
        if not out or out[-1][0] != key and not c["c"].isspace():
            out.append((key, []))
        out[-1][1].append(i)
    res = []
    for key, ids in out:
        path, idx = _font(key[0], p[ids[0]]["flags"])
        s, end = "".join(p[i]["c"] for i in ids), min(ids[-1] + 1, len(p) - 1)
        across = math.hypot(p[end]["o"].x - p[ids[0]]["o"].x, p[end]["o"].y - p[ids[0]]["o"].y)
        some = s if end == ids[-1] + 1 else s[:-1]
        gap = (across - fonts.width(some, path, idx) * p[ids[0]]["size"]) / len(some) if some else 0
        name, heavy = _name(path, idx)
        res.append((s, (*key[:3], key[3] or heavy, *key[4:]), name, max(-key[1] * .25, min(key[1] * .5, gap))))
    return res


def _titled(ps):
    """Join a title spaced out letter by letter, like 'Q  U  O  T  E', into one. Joined only when spaced one character at a time, so table cells are not merged."""
    out = []
    for p in ps:
        a, size = out[-1][-1] if out else None, p[0]["size"]
        if a and min(len(p), len(out[-1])) == 1 and size >= 14 and p[0]["dir"] == a["dir"] == (1, 0) and abs(a["o"].y - p[0]["o"].y) < 1 and abs(a["size"] - size) < .5 and 0 < (gap := p[0]["r"].x0 - a["r"].x1) < size * 2:
            n = max(1, round(gap / size / .3))
            out[-1] = out[-1] + [{**a, "c": " ", "o": fitz.Point(a["r"].x1 + gap * i / n, a["o"].y)} for i in range(n)] + p
        else:
            out.append(p)
    return out


def _boxes(ps):
    """Group consecutive lines into one text box. Only lines with the same size and left edge and even line spacing are grouped."""
    out = []
    for p in _titled(ps):
        for box in reversed(out[-12:]):
            a = box[-1]
            step, size = p[0]["o"].y - a[0]["o"].y, a[0]["size"]
            same = abs(p[0]["size"] - size) < .3 and p[0]["dir"] == a[0]["dir"] == (1, 0) and abs(p[0]["o"].x - box[-1][0]["o"].x) < size * .25 and size * .9 < step < size * 2.2
            if same and (len(box) == 1 or abs(step - (box[1][0]["o"].y - box[0][0]["o"].y)) < size * .08) and a[-1]["r"].x1 - a[0]["r"].x0 > size * 12:
                box.append(p)
                break
        else:
            out.append([p])
    return out


def _shape(n, box, k, dx, dy):
    """One text box. k is the scale to fit the slide."""
    first, size = box[0], max(c["size"] for c in box[0]) * k
    step = min((box[1][0]["o"].y - box[0][0]["o"].y) * k if len(box) > 1 else size * 1.2, 1584)  # Line spacing and text size must not exceed the largest values PowerPoint accepts
    d, o = first[0]["dir"], first[0]["o"]
    w = max(math.hypot(p[-1]["o"].x - p[0]["o"].x, p[-1]["o"].y - p[0]["o"].y) + p[-1]["size"] for p in box) * k + size * .3
    h, turn = step * len(box), math.atan2(d[1], d[0])
    up = step * .8  # With a fixed line spacing, the baseline falls at 80% from the top
    x, y = o.x * k + dx, o.y * k + dy
    cx, cy = x + math.cos(turn) * w / 2 - math.sin(turn) * (h / 2 - up), y + math.sin(turn) * w / 2 + math.cos(turn) * (h / 2 - up)
    e = lambda v: round(v * EMU)
    lines = []
    for p in box:
        rs = "".join(f'<a:r><a:rPr lang="ko-KR" altLang="en-US" sz="{min(max(100, round(key[1] * k * (150 if key[5] else 100))), 400000)}"{f" baseline={chr(34)}{round(key[5] * 100000)}{chr(34)}" if key[5] else ""} b="{key[3]:d}" i="{key[4]:d}" spc="{round(gap * k * 100)}" dirty="0"><a:solidFill><a:srgbClr val="{key[2][1:]}"/></a:solidFill>'
                     f'<a:latin typeface="{escape(name, {chr(34): "&quot;"})}"/><a:ea typeface="{escape(name, {chr(34): "&quot;"})}"/></a:rPr><a:t>{escape(s)}</a:t></a:r>' for s, key, name, gap in _runs(p))
        lines.append(f'<a:p><a:pPr><a:lnSpc><a:spcPts val="{round(step * 100)}"/></a:lnSpc><a:spcBef><a:spcPts val="0"/></a:spcBef></a:pPr>{rs}</a:p>')
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="{n}" name="텍스트 {n}"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr><p:spPr><a:xfrm{f" rot={chr(34)}{round(math.degrees(turn) % 360 * 60000)}{chr(34)}" if abs(turn) > .001 else ""}>'
            f'<a:off x="{e(cx - w / 2)}" y="{e(cy - h / 2)}"/><a:ext cx="{e(w)}" cy="{e(h)}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:noFill/></p:spPr>'
            f'<p:txBody><a:bodyPr wrap="none" lIns="0" tIns="0" rIns="0" bIns="0" anchor="t"><a:noAutofit/></a:bodyPr><a:lstStyle/>{"".join(lines)}</p:txBody></p:sp>')


def _picture(n, rid, r, k, dx, dy, name="이미지"):
    e = lambda v: round(v * EMU)
    return (f'<p:pic><p:nvPicPr><p:cNvPr id="{n}" name="{name} {n}"/><p:cNvPicPr><a:picLocks noChangeAspect="1"/></p:cNvPicPr><p:nvPr/></p:nvPicPr><p:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></p:blipFill>'
            f'<p:spPr><a:xfrm><a:off x="{e(r.x0 * k + dx)}" y="{e(r.y0 * k + dy)}"/><a:ext cx="{e(r.width * k)}" cy="{e(r.height * k)}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>')


def _packed(im):
    """Background image. None for a white page with nothing on it."""
    if min(lo for lo, _ in im.getextrema()) > 250:
        return None
    out, plain = io.BytesIO(), im.resize((max(1, im.width // 4), max(1, im.height // 4)), Image.NEAREST).getcolors(2000)
    if plain:  # PNG is smaller and faster for pictures made of lines and color areas, JPG for photos
        im.save(out, "PNG", compress_level=4)
    else:
        im.save(out, "JPEG", quality=90, subsampling=0)
    return out.getvalue(), "png" if plain else "jpeg"


def _slide(doc, page, size, scan=False):
    """(objects, [(file content, extension)], whether there is a background, whether there is text) of one slide. With scan, the text in the picture is read too."""
    W, H = size
    k = min(W / page.rect.width, H / page.rect.height)
    dx, dy = (W - page.rect.width * k) / 2, (H - page.rect.height * k) / 2
    z = min(DPI / 72, 4000 / max(page.rect.width, page.rect.height))
    ps, bare = lift(page, lines_of(page), z, scan)
    photos = [] if scan else _apart(doc, page, bare, z)
    back = _packed(_shot(page, z) if photos else bare)
    files, shapes = [], []
    if back:
        files.append(back)
        shapes.append(_picture(2, "rId2", page.rect, k, dx, dy, "배경"))
    for _, r, data, ext in photos:
        files.append((data, ext))
        shapes.append(_picture(len(shapes) + 3, f"rId{len(files) + 1}", r, k, dx, dy))
    for box in _boxes(ps):
        shapes.append(_shape(len(shapes) + 3, box, k, dx, dy))
    return "".join(shapes), files, bool(ps)


def _rels(rows):
    return _HEAD + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + "".join(f'<Relationship Id="{i}" Type="{_REL}{t}" Target="{to}"/>' for i, t, to in rows) + "</Relationships>"


_COLORS = "".join(f'<a:{n}><a:srgbClr val="{c}"/></a:{n}>' for n, c in (("dk1", "000000"), ("lt1", "FFFFFF"), ("dk2", "44546A"), ("lt2", "E7E6E6"), ("accent1", "1556D1"), ("accent2", "ED7D31"), ("accent3", "A5A5A5"),
                                                                       ("accent4", "FFC000"), ("accent5", "5B9BD5"), ("accent6", "70AD47"), ("hlink", "0563C1"), ("folHlink", "954F72")))
_FACE = '<a:latin typeface="맑은 고딕"/><a:ea typeface="맑은 고딕"/><a:cs typeface=""/>'
_FILL = '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
_THEME = (f'{_HEAD}<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="Office"><a:themeElements><a:clrScheme name="Office">{_COLORS}</a:clrScheme><a:fontScheme name="Office"><a:majorFont>{_FACE}</a:majorFont>'
          f'<a:minorFont>{_FACE}</a:minorFont></a:fontScheme><a:fmtScheme name="Office"><a:fillStyleLst>{_FILL * 3}</a:fillStyleLst><a:lnStyleLst>' + f'<a:ln w="6350">{_FILL}</a:ln>' * 3
          + f'</a:lnStyleLst><a:effectStyleLst>{"<a:effectStyle><a:effectLst/></a:effectStyle>" * 3}</a:effectStyleLst><a:bgFillStyleLst>{_FILL * 3}</a:bgFillStyleLst></a:fmtScheme></a:themeElements></a:theme>')
_MAP = '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
_WHITE = '<p:bg><p:bgPr><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill><a:effectLst/></p:bgPr></p:bg>'


def to_slides(data, dst, step=lambda i, n: None, scans=()):
    """Write a PowerPoint file to dst and return the numbers of pages whose text could not be carried over. Mostly scanned pages. scans are the pages whose text is
    read from the picture."""
    kind, bad = "application/vnd.openxmlformats-officedocument.presentationml.", []
    with opened(data) as doc, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
        n = len(doc)
        if not n:
            raise EditError("저장할 페이지가 없습니다.")
        flatten(doc)
        r = doc[0].rect
        f = min(max(1, 72 / min(r.width, r.height)), 4032 / max(r.width, r.height))  # A slide side ranges from 1 inch to 56 inches
        size = W, H = r.width * f, r.height * f
        for i in range(n):
            try:
                with fitz.open() as one:  # Removing an image used on several pages from one page removes it from the others too, so split the page off before changing it
                    one.insert_pdf(doc, from_page=i, to_page=i)
                    shapes, files, said = _slide(one, one[0], size, i in scans)
            except HURT:
                back, r = snapshot(doc, i)
                k = min(W / r.width, H / r.height)
                shapes, files, said = _picture(2, "rId2", r, k, (W - r.width * k) / 2, (H - r.height * k) / 2, "페이지"), [back], False
            if not said:
                bad.append(i)
            z.writestr(f"ppt/slides/slide{i + 1}.xml", f'{_HEAD}<p:sld {_NS}><p:cSld>{_WHITE}<p:spTree>{_TREE}{shapes}</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>')
            for j, (b, ext) in enumerate(files):
                z.writestr(zipfile.ZipInfo(f"ppt/media/image{i + 1}_{j + 1}.{ext}", (2026, 1, 1, 0, 0, 0)), b)
            z.writestr(f"ppt/slides/_rels/slide{i + 1}.xml.rels", _rels([("rId1", "slideLayout", "../slideLayouts/slideLayout1.xml")] + [(f"rId{j + 2}", "image", f"../media/image{i + 1}_{j + 1}.{ext}") for j, (_, ext) in enumerate(files)]))
            step(i + 1, n)
        z.writestr("[Content_Types].xml", _HEAD + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/><Default Extension="jpeg" ContentType="image/jpeg"/>'
                   f'<Override PartName="/ppt/presentation.xml" ContentType="{kind}presentation.main+xml"/><Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="{kind}slideMaster+xml"/>'
                   f'<Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="{kind}slideLayout+xml"/><Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>'
                   + "".join(f'<Override PartName="/ppt/slides/slide{i + 1}.xml" ContentType="{kind}slide+xml"/>' for i in range(n)) + "</Types>")
        z.writestr("_rels/.rels", _rels([("rId1", "officeDocument", "ppt/presentation.xml")]))
        z.writestr("ppt/presentation.xml", f'{_HEAD}<p:presentation {_NS}><p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst><p:sldIdLst>'
                   + "".join(f'<p:sldId id="{256 + i}" r:id="rId{i + 3}"/>' for i in range(n)) + f'</p:sldIdLst><p:sldSz cx="{round(W * EMU)}" cy="{round(H * EMU)}"/><p:notesSz cx="6858000" cy="9144000"/></p:presentation>')
        z.writestr("ppt/_rels/presentation.xml.rels", _rels([("rId1", "slideMaster", "slideMasters/slideMaster1.xml"), ("rId2", "theme", "theme/theme1.xml")] + [(f"rId{i + 3}", "slide", f"slides/slide{i + 1}.xml") for i in range(n)]))
        z.writestr("ppt/theme/theme1.xml", _THEME)
        z.writestr("ppt/slideMasters/slideMaster1.xml", f'{_HEAD}<p:sldMaster {_NS}><p:cSld>{_WHITE}<p:spTree>{_TREE}</p:spTree></p:cSld>{_MAP}<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst></p:sldMaster>')
        z.writestr("ppt/slideMasters/_rels/slideMaster1.xml.rels", _rels([("rId1", "slideLayout", "../slideLayouts/slideLayout1.xml"), ("rId2", "theme", "../theme/theme1.xml")]))
        z.writestr("ppt/slideLayouts/slideLayout1.xml", f'{_HEAD}<p:sldLayout {_NS} type="blank" preserve="1"><p:cSld name="빈 화면"><p:spTree>{_TREE}</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>')
        z.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels", _rels([("rId1", "slideMaster", "../slideMasters/slideMaster1.xml")]))
    return bad
