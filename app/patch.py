"""When editing text on a scanned page, fill the erased area with paper texture and draw the new text to resemble the surrounding text. Not loaded at startup, only
when a scanned page is edited."""
import io
import math
import os
import re
import time
from functools import lru_cache

import numpy as np
import pymupdf as fitz
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from . import fonts
from .engine import BAD, TOKEN, EditError, Mask, Patch, _blot, _deep, contents, is_value, origins, rgb, settle, sink, stream

FINE = 4  # Number of subdivisions of a pixel in each direction when drawing glyphs
CALM = .8  # How much less noise there is on strokes than on paper
SLOW = .3  # Time (seconds) to spend looking for a similar font
_L = np.array([.3, .59, .11])


# ---------- Paper and table lines ----------
def _flat(a, known, order=1):
    """A smooth background fitted to the known pixels. Outlier pixels such as text are repeatedly removed while fitting."""
    h, w = a.shape[:2]
    y, x = np.mgrid[0:h, 0:w]
    y, x = (y / max(h, 1) - .5).ravel(), (x / max(w, 1) - .5).ravel()
    m = np.stack([np.ones_like(x), x, y] + ([x * x, y * y, x * y] if order > 1 else []), 1)
    v = a.reshape(h * w, -1)
    light, ok = v.mean(1), np.flatnonzero(known.ravel())
    ok = ok[::len(ok) // 20000 + 1]
    if len(ok) < 30:
        return np.broadcast_to(np.median(v, 0), v.shape).reshape(a.shape)
    mid = np.median(light[ok])
    use = ok[abs(light[ok] - mid) <= max(6, 2.5 * np.median(abs(light[ok] - mid)))]
    for _ in range(4):
        k = np.linalg.lstsq(m[use], light[use], rcond=None)[0]
        far = light[ok] - m[ok] @ k
        s = max(1, 1.48 * np.median(abs(far - np.median(far))))
        new = ok[abs(far) < 2.5 * s]
        if len(new) < 30:
            break
        use = new
    return (m @ np.linalg.lstsq(m[use], v[use], rcond=None)[0]).reshape(a.shape)


def _noise(d, known):
    v = d[known]
    return float(1.48 * np.median(abs(v - np.median(v)))) if v.size else 0.


def _runs(m, n):
    """Parts running more than n pixels horizontally. Shifts of about one pixel up or down still count as continuous."""
    if m.shape[1] <= n:
        return np.zeros_like(m)
    fat = m.copy()
    fat[1:] |= m[:-1]
    fat[:-1] |= m[1:]
    c = np.cumsum(np.pad(fat.astype(np.int32), ((0, 0), (1, 0))), 1)
    full = (c[:, n:] - c[:, :-n]) >= n
    d = np.zeros((m.shape[0], m.shape[1] + 1), np.int32)
    d[:, :full.shape[1]] += full
    d[:, n:] -= full
    return (np.cumsum(d, 1)[:, :-1] > 0) & m


def _rules(ink, em):
    """Pixels of (horizontal lines, vertical lines). Only those longer than glyph strokes count as lines."""
    return _runs(ink, int(em * 2.2)), _runs(ink.T, int(em * 1.45)).T


def _grown(m, n):
    return np.asarray(Image.fromarray(m).convert("L").filter(ImageFilter.MaxFilter(2 * n + 1))) > 0 if n > 0 else m


def _keep_rules(out, a, line, ink, gone, soft):
    """Restore into out the pixels that horizontal lines pass through. Where erased text touched a line, bridge it with the clean line beside it."""
    rows = np.flatnonzero(line.any(1))
    for band in np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1) if len(rows) else ():
        y0, y1 = band[0], band[-1] + 1
        part = line[y0:y1]
        cols = np.flatnonzero(part.any(0))
        n = part[:, cols].sum(0)
        k = np.polyfit(cols, (part[:, cols] * np.arange(y0, y1)[:, None]).sum(0) / n, 1 if len(cols) > 9 else 0)
        half, xs = np.median(n) / 2 + soft, np.arange(max(cols[0] - 1, 0), min(cols[-1] + 2, a.shape[1]))
        mid = np.polyval(k, xs)
        at = lambda off, x: np.clip(np.round(np.polyval(k, x) + off).astype(int), 0, len(a) - 1)
        dirty = np.zeros(len(xs), bool)
        for off in range(1, 4):  # Text directly above or below the line is considered touching it
            for side in (-1, 1):
                dirty |= ink[at(side * (half + off), xs), xs]
        dirty |= gone[at(0, xs), xs] & ~line[np.clip(np.round(mid).astype(int), y0, y1 - 1), xs]
        dirty = np.convolve(dirty, np.ones(2 * int(soft) + 3), "same") > 0
        clean = xs[~dirty]
        if not len(clean):
            continue
        near = clean[np.clip(np.searchsorted(clean, xs), 0, len(clean) - 1)]
        left = clean[np.clip(np.searchsorted(clean, xs) - 1, 0, len(clean) - 1)]
        near = np.where(abs(left - xs) < abs(near - xs), left, near)
        for i, d in zip(np.flatnonzero(dirty), range(10 ** 9)):  # Stretching a single pixel creates stripes, so use nearby clean pixels in turn
            j = np.searchsorted(clean, near[i])
            near[i] = clean[(j + d % 7) % len(clean)] if len(clean) > 7 else near[i]
        for off in range(-math.ceil(half), math.ceil(half) + 1):
            to, src = at(off, xs), at(off, near)
            on = gone[to, xs]
            out[to[on], xs[on]] = a[src[on], near[on]]


def heal(a, gone, em):
    """Pixels a with gone filled from the shading and grain of the surrounding paper and the table lines. Values of the erased pixels are not used. em is the text size
(pixels)."""
    ys, xs = np.nonzero(gone)
    if not len(ys):
        return a
    px, py = int(em * 4) + 8, int(em * 1.1) + 6
    y0, y1, x0, x1 = max(0, ys.min() - py), min(len(a), ys.max() + py + 1), max(0, xs.min() - px), min(a.shape[1], xs.max() + px + 1)
    whole, a, gone = a, a[y0:y1, x0:x1].astype(np.float32), gone[y0:y1, x0:x1]
    base = _flat(a, ~gone, 2)
    d = (a - base).mean(2)
    s = _noise(d, ~gone)
    ink = abs(d) > max(4 * s, 10)
    flat, tall = _rules(ink, em)
    letters = ink & ~_grown(flat | tall, 1)
    dirty = _grown(ink, max(2, round(em * .07))) | gone
    grain, out = a - base, base.copy()
    out[~gone] = a[~gone]
    _weave(out, base, grain, gone, dirty, em, s)
    soft = max(1, round(em * .04))
    _keep_rules(out, a, flat, letters | tall, gone, soft)
    t = lambda v: v.swapaxes(0, 1)
    _keep_rules(t(out), t(a), tall.T, (letters | flat).T, gone.T, soft)
    whole = whole.copy()
    whole[y0:y1, x0:x1][gone] = out[gone].clip(0, 255).round().astype(np.uint8)
    return whole


def _weave(out, base, grain, gone, dirty, em, s):
    """Fill gone with patches taken from clean paper. Choose the patch that best continues what is already filled."""
    rng, (h, w), n = np.random.default_rng(7), gone.shape, int(np.clip(em / 3, 6, 20))
    c = np.pad(dirty.astype(np.int32).cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    while n >= 3:
        bad = c[n:, n:] - c[:-n, n:] - c[n:, :-n] + c[:-n, :-n] if min(h, w) >= n else np.ones((1, 1))
        spots = np.argwhere(bad == 0)
        if len(spots) > 20:
            break
        n -= 2
    else:
        out[gone] = base[gone] + rng.normal(0, s, (np.count_nonzero(gone), 1))
        return
    todo, lap = gone.copy(), max(1, n // 3)
    ys, xs = np.nonzero(gone)
    know = ~dirty
    for y in range(max(0, ys.min() - lap), ys.max() + 1, n - lap):
        for x in range(max(0, xs.min() - lap), xs.max() + 1, n - lap):
            y, x = min(y, h - n), min(x, w - n)
            box = np.s_[y:y + n, x:x + n]
            if not todo[box].any():
                continue
            pick = spots[rng.integers(0, len(spots), 60)]
            tiles = np.stack([grain[i:i + n, j:j + n] for i, j in pick])
            near = know[box]
            if near.any():
                miss = ((tiles - (out[box] - base[box]))[:, near] ** 2).mean((1, 2))
                tile = tiles[miss.argmin()]
            else:
                tile = tiles[0]
            put = todo[box]
            out[box][put] = (base[box] + tile)[put]
            know[box] |= put
            todo[box] = False


def _fill(em):
    """The fill function to pass to repaint."""
    def fill(px, gone):
        a, gone = px.a, gone > 0
        if px.bits == 8 and "/Indexed" not in px.space:
            return heal(a, gone, em)
        if px.bits == 1 and a.shape[2] == 1:  # Images scanned in black and white only
            return (heal(a * 255, gone, em) > 127).astype(np.uint8)
        return px.blank(a, gone.astype(np.int32), "flat", 0)
    return fill


def _spots(page, near):
    """Read the page content in drawing order and find images placed in the same rectangle as near. [(image number, [(where the content is, position of the name,
resource list)] passed through to reach it)], {where the content is: content}, and the names used when drawing.
    The number the engine returns is not used because, when several images have identical content, it may be that of another one."""
    doc, m, found, drawn = page.parent, fitz.mupdf, [], []
    pdf, get = m.pdf_document_from_fz_document(doc), m.pdf_dict_gets
    raws = {page.xref: b"\n".join(stream(doc, c) for c in contents(page))}
    same = lambda t: all(abs(u - v) < .05 for u, v in zip(fitz.Matrix(1, 0, 0, -1, 0, 1) * t * page.transformation_matrix, near))

    def walk(at, res, path, ctm):
        xs, args, stack = get(res, "XObject"), [], []
        for t in TOKEN.finditer(raws[at]):
            op = t[0]
            if is_value(op):
                args.append(t)
                continue
            if op == b"q":
                stack.append(ctm)
            elif op == b"Q" and stack:
                ctm = stack.pop()
            elif op == b"cm" and len(args) > 5:
                ctm = fitz.Matrix(*(float(v[0]) for v in args[-6:])) * ctm
            elif op == b"Do" and args and args[-1][0][:1] == b"/":
                name = re.sub(rb"#([0-9A-Fa-f]{2})", lambda h: bytes([int(h[1], 16)]), args[-1][0][1:])
                name = name.decode("utf-8", "surrogateescape")
                drawn.append(name)
                v = get(xs, name)
                n, here, kind = m.pdf_to_num(v), [*path, (at, args[-1].start(), args[-1].end(), res)], m.pdf_to_name(get(v, "Subtype"))
                if n and kind == "Image" and same(ctm):
                    found.append((n, here))
                elif n and kind == "Form" and len(path) < 12 and m.pdf_is_stream(v):
                    raws.setdefault(n, stream(doc, n))
                    form = m.pdf_load_object(pdf, n)
                    own, turn = get(form, "Resources"), get(form, "Matrix")
                    turn = fitz.Matrix(*(m.pdf_to_real(m.pdf_array_get(turn, i)) for i in range(6))) if m.pdf_array_len(turn) == 6 else fitz.Matrix(1, 1)
                    walk(n, own if m.pdf_is_dict(own) else res, here, turn * ctm)  # A form without a resource list uses the outer one
            args = []
    settle(doc, page.xref)
    walk(page.xref, get(m.pdf_load_object(pdf, page.xref), "Resources"), [], fitz.Matrix(1, 1))
    return found, raws, drawn


def _own(page, near):
    """Replace the image placed in rectangle near (the transform from get_image_info) with a copy used only here and return its number. EditError if it cannot be
narrowed to one."""
    found, raws, drawn = _spots(page, near)
    if len(found) != 1:  # Drawn as a pattern or stacked in the same place
        raise EditError("이 줄은 편집할 수 없습니다. '지우기'로 삭제한 뒤 새 텍스트를 삽입하세요.")
    (x, path), = found
    doc, m = page.parent, fitz.mupdf
    pdf, get = m.pdf_document_from_fz_document(doc), m.pdf_dict_gets
    y = child = doc.get_new_xref()
    doc.update_object(y, "<<>>")
    doc.xref_copy(x, y)
    origins(doc)[y] = x
    olds = {x, *(p[0] for p in path)}  # This image and the forms that contain it
    for at, a, b, res in reversed(path):
        here = re.sub(rb"#([0-9A-Fa-f]{2})", lambda h: bytes([int(h[1], 16)]), raws[at][a + 1:b]).decode("utf-8", "surrogateescape")
        name, res, new = f"YrOne{child}", _deep(res), doc.get_new_xref()  # Something is shared with other pages, so write the content anew
        xs = _deep(get(res, "XObject"))
        for old in [m.pdf_to_name(m.pdf_dict_get_key(xs, i)) for i in range(m.pdf_dict_len(xs)) if m.pdf_to_num(m.pdf_dict_get_val(xs, i)) in olds]:
            if drawn.count(old) <= (old == here):  # Leaving it in the list would keep the pre-erase image in the file
                m.pdf_dict_dels(xs, old)
        m.pdf_dict_puts(xs, name, m.pdf_new_indirect(pdf, child, 0))
        m.pdf_dict_puts(res, "XObject", xs)
        doc.update_object(new, "<<>>")
        if at != page.xref:
            doc.xref_copy(at, new)
        doc.update_stream(new, raws[at][:a] + b"/" + name.encode() + raws[at][b:])
        if at == page.xref:
            doc.xref_set_key(at, "Contents", f"{new} 0 R")
        m.pdf_dict_puts(m.pdf_load_object(pdf, page.xref if at == page.xref else new), "Resources", res)
        child = new
    return y


def clean(page, quad, em):
    """Fill inside the rectangle (x0, y0, x1, y1, tilt) in the page image. False if the image cannot be changed."""
    x0, y0, x1, y1, slope = quad
    box = fitz.Rect(x0, min(y0, y0 + slope * (x1 - x0)), x1, max(y1, y1 + slope * (x1 - x0)))
    seen = [i for i in page.get_image_info(xrefs=True) if fitz.Rect(i["bbox"]).intersects(box)]
    if not seen or not all(i["xref"] for i in seen):
        return False
    for i in seen:
        m = fitz.Matrix(i["transform"])
        if not m.a * m.d - m.b * m.c:
            continue
        r = fitz.Rect(box) * ~m

        def marks(w, h, m=m, r=r):
            out = np.zeros((h, w), np.int32)
            a, b, c, d = max(0, int(r.x0 * w) - 1), max(0, int(r.y0 * h) - 1), min(w, math.ceil(r.x1 * w) + 1), min(h, math.ceil(r.y1 * h) + 1)
            if a < c and b < d:
                u, v = (np.arange(a, c) + .5) / w, (np.arange(b, d)[:, None] + .5) / h
                x, y = u * m.a + v * m.c + m.e, u * m.b + v * m.d + m.f
                y = y - slope * (x - x0)
                out[b:d, a:c] = (x >= x0) & (x <= x1) & (y >= y0) & (y <= y1)
            return out, _fill(em * max(w / math.hypot(m.a, m.b), h / math.hypot(m.c, m.d)))
        try:
            if _blot(page.parent, page, _own(page, i["transform"]), marks) is None and marks(i["width"], i["height"])[0].any():
                return False
        except BAD:
            return False
    return True


# ---------- Fonts ----------
@lru_cache(256)
def _face(path, idx, px):
    f = ImageFont.truetype(path, px, index=idx % fonts.THICK, layout_engine=ImageFont.Layout.BASIC)
    try:
        axes = f.get_variation_axes()
    except (OSError, NotImplementedError):
        return f
    f.set_variation_by_axes([min(max(700 if idx >= fonts.THICK else 400, a["minimum"]), a["maximum"]) if (a["name"] or b"").lower() in (b"weight", b"wght") else a["default"] for a in axes])
    return f


@lru_cache(20000)
def _shape(c, path, idx):
    """(width, left, top, right, bottom) with 1em as 1, and the shape reduced to 24 x 24. The baseline is 0. None if the font lacks the character."""
    f, k = _face(path, idx, 64), 64
    im = Image.new("L", (160, 160))
    ImageDraw.Draw(im).text((48, 104), c, font=f, fill=255, anchor="ls")
    r = im.getbbox()
    if not r:
        return (f.getlength(c) / k, 0, 0, 0, 0), None
    if c != "\uffff" and (none := _shape("\uffff", path, idx)) and none[1] is not None:
        got = np.asarray(im.crop(r).resize((24, 24), Image.Resampling.BOX), np.float32)
        if none[0][1:] == tuple((v - o) / k for v, o in zip(r, (48, 104, 48, 104))) and abs(got - none[1]).max() < 1:
            return None
    return (f.getlength(c) / k, *((v - o) / k for v, o in zip(r, (48, 104, 48, 104)))), np.asarray(im.crop(r).resize((24, 24), Image.Resampling.BOX), np.float32)


@lru_cache(20000)
def _hazy(c, path, idx, haze, edge):
    """Like _shape, but to be comparable with measurements from blurry scans, it is blurred by haze (em) and then the extent darker than edge times the darkest spot is
measured."""
    one = _shape(c, path, idx)
    if one is None or one[1] is None:
        return one
    im = Image.new("L", (160, 160))
    ImageDraw.Draw(im).text((48, 104), c, font=_face(path, idx, 64), fill=255, anchor="ls")
    im = im.filter(ImageFilter.GaussianBlur(haze * 64))
    a = np.asarray(im)
    top = np.percentile(a[a > 25], 90) if (a > 25).any() else 255
    on = a > top * edge
    xs, ys = np.flatnonzero(on.any(0)), np.flatnonzero(on.any(1))
    r = int(xs[0]), int(ys[0]), int(xs[-1]) + 1, int(ys[-1]) + 1
    small = np.asarray(im.crop(r).resize((24, 24), Image.Resampling.BOX), np.float32)
    return (one[0][0], *((v - o) / 64 for v, o in zip(r, (48, 104, 48, 104)))), (small * 255 / top).clip(0, 255)


def _thick(path, idx):
    return bool(re.search("bold|heavy|black|bd$", f"{' '.join(filter(None, _face(path, idx, 64).getname()))} {os.path.splitext(path)[0]}", re.I)) or idx >= fonts.THICK


def _faces():
    """Fonts to compare. Commonly used ones come first."""
    out = [k for name in fonts.menu() for k in dict.fromkeys((fonts.by_menu(name), fonts.by_menu(name, True)))]
    if fonts.ready():  # Do not wait if the font list has not been built yet
        every = fonts.installed()
        for n in sorted(every, key=lambda n: (not every[n]["ko"], n)):
            out += [tuple(k) for k in (every[n]["r"], every[n]["b"]) if k]
    return list(dict.fromkeys(out))


def _mean(v):
    """Mean with outliers removed. The median of values measured in pixels jumps in steps of 1 pixel."""
    return float(np.mean(v[abs(v - np.median(v)) <= max(.04 * np.median(v), 1.5 * np.median(abs(v - np.median(v))))]))


def _fit(cells, key, haze=0, edge=.35):
    """(size, width scale, baseline, mismatch) of a font fitted to the measured glyphs (character, x0, y0, x1, y1). In pixels."""
    ms = [_hazy(c[0], *key, haze, edge) for c in cells]
    if any(m is None or m[1] is None for m in ms):
        return None
    m = np.array([m[0] for m in ms])
    o = np.array([c[1:5] for c in cells], float)
    tall, broad = m[:, 4] - m[:, 2], m[:, 3] - m[:, 1]
    h, w = o[:, 3] - o[:, 1], o[:, 2] - o[:, 0]
    if (use := tall > .3).any():
        size = _mean(h[use] / tall[use])
    else:
        size = np.median(h / np.maximum(tall, .02))
    use = broad > min(.3, broad.max())
    wide = _mean(w[use] / broad[use]) / size if use.any() else 1
    base = np.median(np.concatenate([o[:, 3] - m[:, 4] * size, o[:, 1] - m[:, 2] * size]))
    off = np.concatenate([o[:, 3] - m[:, 4] * size - base, o[:, 1] - m[:, 2] * size - base, w - broad * size * wide]) / size
    return float(size), float(wide), float(base), float(np.minimum(abs(off), .3).mean())


def _alike(a, b):
    a, b = a - a.mean(), b - b.mean()
    return float((a * b).sum() / math.sqrt((a * a).sum() * (b * b).sum() + 1e-9))


def find_face(cells, crops, new, haze, edge):
    """Fonts on the PC with similar shapes [(score, font, fitted size)]. Up to two similar ones and two non-bold ones. Blurry glyphs look similar in shape to bold fonts.
After SLOW seconds, choose among those seen so far."""
    end, out = time.perf_counter() + SLOW, []
    sort = lambda c: "가" if "가" <= c <= "힣" else "0" if c.isdigit() else "a"
    kinds = {sort(c) for c in new if not c.isspace()}
    weigh = np.array([1 if sort(c[0]) in kinds else .3 for c in cells])
    soft = lambda a, n: np.asarray(Image.fromarray(a.clip(0, 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(n)), np.float32)
    seen = [soft(c, .7) for c in crops]
    for key in _faces():
        if out and time.perf_counter() > end:
            break
        try:
            fit = _fit(cells, key, haze, edge)
            if not fit or any(_shape(c, *key) is None for c in set(new) if not c.isspace()):
                continue
            like = np.array([_alike(a, soft(_hazy(c[0], *key, haze, edge)[1], .7)) for a, c in zip(seen, cells)])
        except (OSError, ValueError):  # A font that is broken or cannot be opened
            continue
        score = float((like * weigh).sum() / weigh.sum()) - 2 * fit[3] - .3 * abs(math.log(max(fit[1], .1)))
        out.append((score - .0001 * len(out), key, fit))  # If there is almost no difference, use the commonly used font
    out.sort(key=lambda x: -x[0])
    light = [x for x in out[:40] if not _thick(*x[1])]
    return list({x[1]: x for x in (*out[:2], *light[:2])}.values())


# ---------- Measuring ----------
def _view(page, box):
    """Rendering at the same resolution as the scanned image. (scale, top-left pixel, pixels, whether scanned in black and white only)"""
    z, bits = 1, False
    for i in page.get_image_info():
        r, t = fitz.Rect(i["bbox"]), i["transform"]
        if r.contains((box.tl + box.br) / 2) and i["width"] and i["height"]:
            z = max(z, i["width"] / max(math.hypot(t[0], t[1]), 1), i["height"] / max(math.hypot(t[2], t[3]), 1))
            bits = i["bpc"] == 1
    z = min(z, 5.6)
    pm = page.get_pixmap(matrix=fitz.Matrix(z, z), clip=box & page.rect, alpha=False)
    return z, pm.x, pm.y, np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.stride)[:, :pm.width * 3].reshape(pm.height, pm.width, 3).astype(np.float32), bits


def _shear(a, dy):
    """Straighten a tilted line by shifting each column up by dy pixels."""
    y = np.clip(np.arange(len(a))[:, None] + np.round(dy).astype(int)[None], 0, len(a) - 1)
    return a[y, np.arange(a.shape[1])[None]]


def _band(rows, mid, em):
    """Vertical extent of the text. Start in the middle and widen until empty rows continue."""
    on = np.flatnonzero(rows[max(0, int(mid - em * .3)):int(mid + em * .3) + 1])
    if not len(on):
        return None
    ends = [max(0, int(mid - em * .3)) + on[0], max(0, int(mid - em * .3)) + on[-1]]
    for k, step in ((0, -1), (1, 1)):
        y = last = ends[k]
        while 0 <= y + step < len(rows) and abs(y + step - mid) < em * .85 and abs(y - last) < em * .13:
            y += step
            last = y if rows[y] else last
        ends[k] = last
    return ends[0], ends[1] + 1


def measure(page, words, new, slope):
    """Appearance measured from the surrounding text. words is [(characters, boundaries)] with the word to edit first. None if it cannot be measured.
    cells receives, for each character of the word to edit, the (left, top, right, bottom) it occupies in the image, in page coordinates."""
    size = sorted(c["size"] for c in words[0][0])[len(words[0][0]) // 2]
    box = fitz.Rect(min(w[1][0] for w in words), min(c["r"].y0 for w in words for c in w[0]), max(w[1][-1] for w in words), max(c["r"].y1 for w in words for c in w[0]))
    z, left, top, s, bits = _view(page, box + (-size, -size * .6, size, size * .6))
    em, x0 = size * z, words[0][1][0]
    base = _flat(s, np.ones(s.shape[:2], bool))
    d = (base - s) @ _L
    noise = _noise(d, np.ones(d.shape, bool))
    line = max(4 * noise, 14)
    if np.count_nonzero(d < -line) > np.count_nonzero(d > line) * 1.5:  # Light text on a dark background
        d = -d
    flat, tall = _rules(d > line, em)
    d = np.where(_grown(flat | tall, 2), 0, d)
    level = slope * ((np.arange(d.shape[1]) + left) / z - x0) * z
    s, base, d = (_shear(v, level) for v in (s, base, d))
    mid = np.median([(c["r"].y0 + c["r"].y1) / 2 - slope * ((c["r"].x0 + c["r"].x1) / 2 - x0) for w in words for c in w[0]]) * z - top
    peak = np.percentile(d[d > line], 90) if (d > line).any() else 0
    if not peak:
        return None
    edge, cells, own = max(line, peak * .33), [], []
    cols = np.zeros(d.shape[1], bool)
    for _, cut in words:
        cols[max(0, int(cut[0] * z - left)):max(0, int(cut[-1] * z - left))] = True
    band = _band((d > edge)[:, cols].any(1), mid, em)
    if not band:
        return None
    y0, y1 = band
    for k, (cs, cut) in enumerate(words):
        for i, c in enumerate(cs):
            a, b = max(0, round(cut[i] * z - left)), round(cut[i + 1] * z - left)
            on = d[y0:y1, a:b] > edge
            xs, ys = np.flatnonzero(on.any(0)), np.flatnonzero(on.any(1))
            got = None if c["c"].isspace() or len(xs) < 2 or len(ys) < 2 else (a + xs[0], y0 + ys[0], a + xs[-1] + 1, y0 + ys[-1] + 1)
            if k == 0:
                own.append(got)
            if got and c["c"].isalnum():
                cells.append((c["c"], *got, k))
    if not cells:
        return None
    # Look at about ten characters, starting with those of the same kind as the ones being edited
    same = lambda c: any(c.isdigit() == n.isdigit() and ("가" <= c <= "힣") == ("가" <= n <= "힣") for n in new if not n.isspace())
    cells = sorted(cells, key=lambda c: (not same(c[0]), c[5]))[:12]
    crops = [np.asarray(Image.fromarray((d[c[2]:c[4], c[1]:c[3]] * 255 / peak).clip(0, 255).astype(np.uint8)).resize((24, 24), Image.Resampling.BOX), np.float32) for c in cells]
    grain = _grain(d, line, noise)
    first = fonts.rescue("".join(c[0] for c in cells) + new)
    fit = _fit(cells, first)
    haze = _stroke(s, base, d, cells, first, *fit[:2], grain, noise, band, edge / peak, (0,))[4] / fit[0] if fit else .02  # Estimate the blur, blur by the same amount and compare shapes
    haze, part = round(haze, 3), round(edge / peak, 2)
    got = find_face(cells, crops, new, haze, part)
    if not got:
        return None
    mine, tries = [c for c in cells if same(c[0])], []
    for score, key, fit in got:  # Fonts differing only in weight are hard to tell apart by shape, so compare strokes too when choosing
        if len(mine) >= 2 and len(mine) < len(cells):  # Some documents print Hangul and digits at different sizes
            fit = _fit(mine, key, haze, part)
        far, *looks, grow = _stroke(s, base, d, cells, key, *fit[:2], grain, noise, band, edge / peak)
        tries.append((far + .01 * _thick(*key) - .4 * score, key, fit, looks, grow))
    _, key, (px, wide, _, _), (ink, paper, bold, blur), (high, broad) = min(tries, key=lambda t: t[0])
    px, wide = px * high, wide * broad / high  # Correct for having measured too large by the amount of bleed
    wide = 1. if abs(wide - 1) < .045 else min(max(wide, .5), 1.6)
    _, ink, paper, bold, blur, _ = _stroke(s, base, d, cells, key, px, wide, grain, noise, band, edge / peak)  # Correcting the size also changes the stroke weight
    if bits:
        blur = 0.
    ms = [_shape(c[0], *key)[0] for c in mine or cells]
    low = float(np.median([(c[2] + c[4]) / 2 - (m[2] + m[4]) / 2 * px for c, m in zip(mine or cells, ms)]))
    pens = [(i, o[0] - _shape(c["c"], *key)[0][1] * px * wide) if o and _shape(c["c"], *key) else None for i, (c, o) in enumerate(zip(words[0][0], own))]
    gaps = [b[1] - a[1] - _shape(words[0][0][a[0]]["c"], *key)[0][0] * px * wide for a, b in zip(pens, pens[1:]) if a and b]
    gap = float(np.median(gaps)) if gaps else 0
    at = lambda x: (x + left) / z
    return {"face": key[0], "idx": key[1], "size": float(px / z), "wide": float(wide), "gap": float(min(max(gap / z, -size * .25), size * .5)), "ink": ink, "paper": paper, "bold": bold, "blur": blur,
            "noise": min(noise, 12), "slope": slope, "z": z,
            "base": (low + top) / z, "band": ((y0 + top) / z, (y1 + top) / z), "x0": x0,
            "cells": [o and (at(o[0]), (o[1] + top) / z, at(o[2]), (o[3] + top) / z) for o in own], "pens": [p and at(p[1]) for p in pens]}


def _fat(im, d):
    """Stroke edges widened or narrowed by d pixels."""
    if not d:
        return im
    whole, pick, a = im, np.maximum if d > 0 else np.minimum, np.asarray(im)

    def step(a):
        for v in (0, 1):
            b = a.copy()
            one, two = (np.s_[1:], np.s_[:-1]) if v == 0 else (np.s_[:, 1:], np.s_[:, :-1])
            pick(b[one], a[two], out=b[one])
            pick(b[two], a[one], out=b[two])
            a = b
        return a
    for _ in range(int(abs(d))):
        a = step(a)
    part = abs(d) % 1
    im = Image.fromarray(a)
    im = Image.blend(im, Image.fromarray(step(a)), part) if part > .02 else im
    return im if d > 0 else Image.blend(whole, im, .8)  # Keep thin strokes from breaking up and disappearing


def _glyph(im, c, key, px, wide, x, y):
    """Draw one character on im starting at (x, y) on the baseline. Position and size are in pixels of im."""
    f = _face(*key, max(4, round(px)))
    k, pad = px / f.size, int(px * .4) + 2
    one = Image.new("L", (int(f.getlength(c)) + 2 * pad, int(f.size * 1.9)))
    ImageDraw.Draw(one).text((pad, int(f.size * 1.3)), c, font=f, fill=255, anchor="ls")
    r = one.getbbox()
    if not r:
        return
    r = max(0, r[0] - 1), max(0, r[1] - 1), min(one.width, r[2] + 1), min(one.height, r[3] + 1)
    x0, y0 = x + (r[0] - pad) * k * wide, y + (r[1] - int(f.size * 1.3)) * k
    a, b = math.floor(x0), math.floor(y0)
    w, h = math.ceil((r[2] - r[0]) * k * wide) + 2, math.ceil((r[3] - r[1]) * k) + 2
    one = one.transform((w, h), Image.Transform.AFFINE, (1 / (k * wide), 0, r[0] - (x0 - a) / (k * wide), 0, 1 / k, r[1] - (y0 - b) / k), Image.Resampling.BILINEAR)
    im.paste(255, (a, b), one)


def _soft(im, blur):
    """The finely drawn glyph reduced to scan resolution and blurred. Ranges 0~1."""
    im = im.reduce(FINE)
    if blur <= .05:
        return (np.asarray(im) > 127).astype(np.float32)
    return np.asarray(im.filter(ImageFilter.GaussianBlur(blur)), np.float32) / 255


def _grain(d, line, noise):
    """A function that imitates paper noise. Neighboring pixels in scanned paper grain are alike, so smooth it by that much."""
    calm = abs(d) < line
    steep = lambda a, on: abs(np.diff(a, axis=1))[on[:, 1:] & on[:, :-1]].mean() if (on[:, 1:] & on[:, :-1]).any() else 0
    want, rng, best = steep(d, calm) / max(noise, .01), np.random.default_rng(3), None
    test = rng.normal(0, 1, (80, 200))

    def smooth(a, k):
        for v in (0, 1):
            a = a + k * (np.roll(a, 1, v) + np.roll(a, -1, v))
        return a / (1 + 2 * k * k)
    for k in (0, .1, .2, .35, .5, .7, 1):
        a = smooth(test, k)
        far = abs(steep(a, np.ones(a.shape, bool)) / a.std() - want)
        best = min(best or (far, k), (far, k))
    return lambda shape: smooth(rng.normal(0, max(noise, .01), shape), best[1])


def _stroke(s, base, d, cells, key, px, wide, grain, noise, band, edge, fats=(-.03, -.02, -.01, 0, .01, .02, .035, .05)):
    """(difference from the image, stroke color, paper color, weight, blur, size correction ratio). Draw the measured characters in the same place with several weights
and blurs, and pick the one whose darkness and edge distribution is closest to the image.
    Taking the darkest pixel as the text color misjudges the color of thin or blurry glyphs."""
    y0, y1 = max(0, band[0] - 3), min(len(d), band[1] + 3)
    im, seen, spans, at = Image.new("L", (sum(c[3] - c[1] + 8 for c in cells) * FINE, (y1 - y0) * FINE)), [], [], 0
    for c in cells:
        m = _shape(c[0], *key)[0]
        a, b = c[1] - 4, c[3] + 4
        part = d[y0:y1, max(a, 0):b]
        part = np.pad(part, ((0, 0), (max(0, -a), b - a - max(0, -a) - part.shape[1])))
        part[:, :2] = part[:, -2:] = 0
        spans.append((at, at + b - a))
        seen.append(part)
        mid = (c[1] + c[3]) / 2 - a + at
        _glyph(im, c[0], key, px * FINE, wide, (mid - (m[1] + m[3]) / 2 * px * wide) * FINE, ((c[2] + c[4]) / 2 - y0 - (m[2] + m[4]) / 2 * px) * FINE)
        at += b - a
    seen = np.concatenate(seen, 1)
    rough = grain(seen.shape)
    slope = lambda a: np.sort((abs(np.diff(a, axis=1))[1:] + abs(np.diff(a, axis=0))[:, 1:]).ravel())
    want, steep, best = np.sort(seen.ravel()), slope(seen), None
    on = d[y0:y1] > max(4 * noise, 14)
    paper = np.median(base[y0:y1][on], 0) if on.any() else np.median(base, (0, 1))
    light, whole = paper @ _L, (base - s)[y0:y1][on].sum(0)
    most = light if whole @ _L > 0 else 255 - light  # Nothing can be darker than black. If it falls short, make the strokes bolder
    k = px / 40  # The same blur is larger in pixels at higher resolution
    fat = {b: _fat(im, b * px * FINE) for b in fats}
    for b, one in fat.items():
        for blur in (0, .4, .55, .7, .85, 1, 1.2, 1.45, 1.7, 2, 2.4, 3):
            blur *= max(1, k)
            got = _soft(one, blur)
            v = np.sort(got.ravel())
            c = min(float((v * want).sum() / max((v * v).sum(), 1e-6)), most)
            if c <= 0:
                continue
            made = got * c + rough * (1 - CALM * got)
            far = abs(np.sort(made.ravel()) - want).mean() + 1.5 * abs(slope(made) - steep).mean() + abs(b) * c * .4
            if best is None or far < best[0]:
                best = far, b, blur, c, got
    far, bold, blur, c, got = best
    few = max(20, np.count_nonzero(got > .1) // 12)  # Match the brightness of the darkest part too. Matching only the distribution leaves stroke centers slightly pale
    c = float(min(c * np.clip(want[-few:].mean() / max(np.sort((got * c + rough * (1 - CALM * got)).ravel())[-few:].mean(), 1), 1, 1.2), most))
    turn = whole / (whole @ _L or 1)  # How much each color changes when brightness changes by 1
    color = (paper - turn * (c if whole @ _L > 0 else -c)).clip(0, 255)
    top = np.percentile(got[got > .1], 90) if (got > .1).any() else 1
    made = [(np.flatnonzero(one.any(1)), np.flatnonzero(one.any(0))) for a, b in spans for one in [got[:, a:b] > top * edge]]
    grow = [float(np.clip(_mean(np.array([(o[j] - o[i]) / (np.ptp(m[n]) + 1) for m, o in zip(made, cells) if len(m[n])] or [1.])), .85, 1.1)) for n, (i, j) in enumerate(((2, 4), (1, 3)))]
    code = lambda v: "#%02x%02x%02x" % tuple(int(round(float(t))) for t in v)
    return far / c, code(color), code(paper.clip(0, 255)), bold, float(blur), grow


# ---------- Drawing ----------
def tuned(m):
    """The appearance including manually adjusted values."""
    k, t = dict(m.look), m.tune
    if name := t.get("font"):
        face = fonts.by_menu(name, _thick(k["face"], k["idx"]))
        if face != (k["face"], k["idx"]) and all(c.isspace() or _shape(c, *face) for c in m.text):  # Text typed later may not be in the chosen font
            (k["face"], k["idx"]), k["wide"] = face, 1
    if pt := t.get("size"):
        k["gap"], k["size"] = k["gap"] * pt / k["size"], pt
    k["bold"] += t.get("bold", 0) * (.005 if t.get("bold", 0) > 0 else .003)
    k["blur"] = max(0, k["blur"] + t.get("blur", 0) * .15 * max(1, k["size"] * k["z"] / 40))
    k["gap"] += t.get("gap", 0) * .015 * k["size"]
    k["wide"] = max(.3, k["wide"] * (1 + t.get("wide", 0) * .03))
    k["dark"] = 1 + t.get("dark", 0) * .06
    return k


def pens(text, k):
    """Start position (pt) of each character and the total width."""
    out, x, key = [], 0, (k["face"], k["idx"])
    for c in text:
        out.append(x)
        x += (_shape(c, *key) or _shape("?", *key))[0][0] * k["size"] * k["wide"] + k["gap"]
    return out, x - (k["gap"] if text else 0)


def _ink(m, z, ox, oy):
    """(darkness 0~1, color, top-left pixel) when 1pt is z pixels and the first character starts at pixel (ox, oy)."""
    k = tuned(m)
    if not _exists(k["face"], k["idx"]):  # Recovered on another PC, or the font was removed
        k["face"], k["idx"] = fonts.rescue(m.text)
    px, blur = k["size"] * z, k["blur"] * z / k["z"]
    at, width = pens(m.text, k)
    deg = math.degrees(math.atan(k["slope"]))
    pad = math.ceil(px * .35 + 3 * blur + 2)
    fall = k["slope"] * width * z
    x0, y0 = math.floor(ox) - pad, math.floor(oy + min(0, fall) - px * 1.1) - pad
    w, h = math.ceil(width * z) + 2 * pad + 1, math.ceil(px * 1.6 + abs(fall)) + 2 * pad
    im, sx, sy = Image.new("L", (w * FINE, h * FINE)), (ox - x0) * FINE, (oy - y0) * FINE
    for c, x in zip(m.text, at):
        if not c.isspace():
            _glyph(im, c, (k["face"], k["idx"]), px * FINE, k["wide"], sx + x * z * FINE, sy)
    if abs(deg) > .02:
        im = im.rotate(-deg, Image.Resampling.BICUBIC, center=(sx, sy))
    a = _soft(_fat(im, k["bold"] * px * FINE), blur)
    ys, xs = np.flatnonzero(a.any(1)), np.flatnonzero(a.any(0))
    if len(ys):  # Keep only as much as the text occupies so the selection rectangle does not cover the lines above and below
        t, l = max(0, ys[0] - 1), max(0, xs[0] - 1)
        a, x0, y0 = a[t:ys[-1] + 2, l:xs[-1] + 2], x0 + int(l), y0 + int(t)
    ink, paper = (np.array(rgb(k[n])) * 255 for n in ("ink", "paper"))
    color = paper + (ink - paper) * k["dark"]
    if k["dark"] < 1:
        a, color = a * k["dark"], ink
    grain = np.random.default_rng(5).normal(0, k["noise"] * .4, (*a.shape, 1)) if blur > .05 else 0
    return a, (color + grain * np.ones((*a.shape, 3))).clip(0, 255), x0, y0


def draw(m):
    """Redraw the image of m. Where the first character starts is kept."""
    z = m.look["z"]
    a, color, x0, y0 = _ink(m, z, (m.x + m.ax) * z, (m.y + m.ay) * z)
    out = np.concatenate([color, a[..., None] * 255], 2).round().astype(np.uint8)
    out[out[..., 3] == 0] = 0
    buf = io.BytesIO()
    Image.fromarray(out, "RGBA").save(buf, "PNG", compress_level=1)
    m.ax, m.ay = float(m.x + m.ax - x0 / z), float(m.y + m.ay - y0 / z)
    m.x, m.y, m.w, m.h, m.png = x0 / z, y0 / z, a.shape[1] / z, a.shape[0] / z, buf.getvalue()
    return m


def burn(page, m):
    """Draw m directly onto the pixels of the scanned image. If laid on top separately, the viewer resamples the image and it looks paler and blurrier than its
surroundings. False if it cannot be drawn on the image."""
    doc, r = page.parent, fitz.Rect(m.x, m.y, m.x + m.w, m.y + m.h)
    on = [i for i in page.get_image_info(xrefs=True) if fitz.Rect(i["bbox"]).intersects(r)]
    if len(on) != 1 or m.angle or not on[0]["xref"] or not (fitz.Rect(on[0]["bbox"]) + (-.01, -.01, .01, .01)).contains(r):
        return False
    log, i = page.get_bboxlog(), on[0]
    last = max((n for n, (kind, box) in enumerate(log) if kind == "fill-image" and fitz.Rect(box).intersects(r)), default=len(log))
    if last == len(log) or any("text" not in kind and fitz.Rect(box).intersects(r) for kind, box, *_ in log[last + 1:]):  # If something covers the image, it would be hidden and not visible
        return False
    a, b, c, d, e, f = i["transform"]
    turned = abs(a) + abs(d) < 1e-3 * (abs(b) + abs(c))
    if not turned and abs(b) + abs(c) > 1e-3 * (abs(a) + abs(d)):  # An image placed at a tilt
        return False
    box, ok = fitz.Rect(i["bbox"]), []
    look = page.get_pixmap(clip=r, dpi=144, alpha=False)
    seen = np.median(np.frombuffer(look.samples, np.uint8).reshape(look.height, look.stride)[:, :look.width * 3].reshape(look.height, look.width, 3), (0, 1))

    def fill(px, gone):
        out = px.a.copy()
        v = out.swapaxes(0, 1) if turned else out  # Pixels viewed in the on-screen orientation
        v = v[::-1 if (b if turned else d) < 0 else 1, ::-1 if (c if turned else a) < 0 else 1]
        zx, zy = v.shape[1] / box.width, v.shape[0] / box.height
        if abs(zx / zy - 1) > .02 or not (px.bits == 1 and px.n == 1 or px.bits == 8 and px.n in (1, 3) and "/Indexed" not in px.space):
            return out
        ink, color, x0, y0 = _ink(m, (zx * zy) ** .5, (m.x + m.ax - box.x0) * zx, (m.y + m.ay - box.y0) * zy)
        t, l = max(0, -y0), max(0, -x0)
        to = v[y0 + t:y0 + len(ink), x0 + l:x0 + ink.shape[1]]
        ink, color = ink[t:t + len(to), l:l + to.shape[1], None], color[t:t + len(to), l:l + to.shape[1]]
        if px.bits == 1:
            pale, dark = int(np.ravel(px.pale(False))[0]), color.mean() < 128
            to[ink > .5] = 1 - pale if dark else pale
        elif abs(np.median(to, (0, 1)) - (seen if px.n == 3 else seen @ _L)).max() > 10:  # An image whose pixel values differ from the visible colors
            return out
        else:
            color = color if px.n == 3 else (color @ _L)[..., None]
            to[:] = (to * (1 - ink) + color * ink).round().clip(0, 255)
        ok.append(1)
        return out

    def marks(w, h):
        gone = np.zeros((h, w), np.int32)
        gone[:1, :1] = 1  # With nothing to erase, repaint returns the original image
        return gone, fill
    try:
        x = _own(page, i["transform"])
        if any(doc.xref_get_key(x, k)[0] != "null" for k in ("SMask", "Mask")) or doc.xref_get_key(x, "ImageMask")[1] == "true":
            return False
        undo = _blot(doc, page, x, marks)
    except (*BAD, EditError):
        return False
    if undo and not ok:
        undo()
    return bool(undo and ok)


@lru_cache(64)
def _exists(path, idx):
    try:
        return bool(_face(path, idx, 64))
    except OSError:
        return False


def say(page, m):
    """Put invisible text in the same place so text drawn as an image can be searched and copied."""
    if not m.text.strip():
        return
    k = tuned(m)
    at, width = pens(m.text, k)
    few = min(1, k.get("span", width) / width, pens(m.text, m.look)[1] / width if m.tune.get("size") or m.tune.get("font") else 1)  # Enlarged text would be read mixed with what follows
    lay(page, m.text, [m.x + m.ax + x * few for x in at] + [m.x + m.ax + width * few], m.y + m.ay + k.get("low", 0), k.get("body", k["size"]), k["slope"])


def lay(page, text, xs, y, size, slope):
    """Insert invisible text character by character at the positions xs. y is the baseline of the first character."""
    key = fonts.rescue(text)
    real = fonts.width(text, *key) * size
    if not text.strip() or real <= 0:
        return
    wide, low = min(max((xs[-1] - xs[0]) / real, .3), 3), sink(page)
    tw, f = fitz.TextWriter(page.rect), fonts.small(text, *key)
    for c, x in zip(text, xs):
        tw.append((xs[0] + (x - xs[0]) / wide, y + low), c, f, size)
    n = math.hypot(1, slope)
    tw.write_text(page, morph=(fitz.Point(xs[0], y + low), fitz.Matrix(wide, 0, 0, 1, 0, 0) * fitz.Matrix(1 / n, -slope / n, slope / n, 1 / n, 0, 0)), render_mode=3)


# ---------- Editing ----------
def around(page, lines, cs, p, q, cut, cuts):
    """[(characters, boundaries)]. The word to edit and nearby words on the same line. With few characters the appearance is hard to measure."""
    out, seen, spans, k = [(cs[p:q], cut)], q - p, [], 0
    while k < len(cs):
        j = k
        while j < len(cs) and not cs[j]["c"].isspace():
            j += 1
        if j > k and (j <= p or k >= q):
            spans.append((min(abs(k - q), abs(p - j)), k, j))
        k = max(j, k + 1)
    for _, a, b in sorted(spans):
        if seen >= 14:
            break
        stop = next((c["r"].x0 for c in cs[b:] if not c["c"].isspace()), None)
        out.append((cs[a:b], cuts(page, cs[a:b], stop)))
        seen += b - a
    return out


def start(m):
    """Where the first character starts."""
    return m.x + m.ax


def stop(m):
    """Where the last character ends."""
    return start(m) + pens(m.text, tuned(m))[1]


def level(ms, n, c):
    """Items on page n on the same line as character c, listed from the left."""
    slope = c["dir"][1] / c["dir"][0] if abs(c["dir"][0]) > .5 else 0
    return sorted((m for m in ms if isinstance(m, Patch) and m.page == n and m.text.strip() and abs(m.y + m.ay + m.look.get("low", 0) - c["o"].y - slope * (start(m) - c["o"].x)) < c["size"] * .4), key=start)


def held(m, items):
    """Whether a covered or erased area touches m at all. If the content or width changes, covered characters would come out."""
    return any(isinstance(k, Mask) and k.page == m.page and min(k.x + k.w, m.x + m.w) > max(k.x, m.x) and min(k.y + k.h, m.y + m.h) > max(k.y, m.y) for k in items)


def _row(lines, items, n, x, y, slope, size):
    """What is on the tilted line through (x, y) on page n. ((left, right) of page content characters and covered areas, whether there is a covered or erased area). A
covered area counts even if it only touches a band more generous than the text height."""
    at = lambda v: y + slope * (v - x)
    dark = [(k.x, k.x + k.w) for k in items if isinstance(k, Mask) and k.page == n and k.y < max(at(k.x), at(k.x + k.w)) + size * .45 and k.y + k.h > min(at(k.x), at(k.x + k.w)) - size * 1.1]
    return sorted([(c["r"].x0, c["r"].x1) for ln in lines for c in ln if not c["c"].isspace() and abs(c["o"].y - at(c["o"].x)) < size * .4] + dark), bool(dark)


def _after(row, cs, i):
    """_row with everything before character i of line cs left out, since it will be edited."""
    return ([w for w in row[0] if not i or w[0] > cs[i - 1]["r"].x0 + .1], row[1])


def _base(m):
    """The line of m to pass to _row."""
    return m.page, start(m), m.y + m.ay + m.look.get("low", 0), m.look["slope"], m.look["size"]


def _spare(ms, i, words, edge):
    """The distance item i can be pushed to the right. It is not pushed if text follows immediately."""
    size, end = ms[i].look["size"], stop(ms[i])
    body = min((a for a, _ in words if a > end - size * .3), default=1e9)
    if i + 1 < len(ms) and start(ms[i + 1]) < body:
        gap = start(ms[i + 1]) - end
        return 0 if gap < size * .15 else max(0, gap - size * .28 + _spare(ms, i + 1, words, edge))
    return max(0, min(body, edge - size * .7) - end - size * .28)


def _push(ms, i, d):
    """Push item i right by d, and also push whatever it then collides with."""
    if d <= 0:
        return
    ms[i].x, ms[i].y = float(ms[i].x + d), float(ms[i].y + d * ms[i].look["slope"])
    if i + 1 < len(ms) and (over := stop(ms[i]) + ms[i].look["size"] * .28 - start(ms[i + 1])) > 0:
        _push(ms, i + 1, over)


def _until(ms, end, size, row, edge):
    """Limits to which text ending at end can be extended. (limit when leaving things in place, limit when pushing what is behind, order of items to push). The order is
None if there is nothing to push.
    row is what _row returned. If the line has any covered or erased area, nothing is pushed, because pushed characters would come out of or go under the cover."""
    words, still = row
    body = min((a for a, _ in words if a > end - size * .3), default=None)
    i = next((i for i, m in enumerate(ms) if start(m) > end - size * .3), None)
    at = [v for v in (body, i is not None and start(ms[i])) if v not in (None, False)]
    if not at:
        return edge, edge, None
    near = min(at) - min(size * .28, max(size * .03, min(at) - end))  # Text that was touching stays touching
    if still or i is None or body is not None and body <= start(ms[i]):
        return near, near, None
    return near, near + _spare(ms, i, words, edge), i


def reach(ms, n, lines, cs, i, edge):
    """When editing up to character i of line cs, the limit to extend to if there is previously edited text or a covered area on the line. Otherwise edge."""
    c = cs[0]
    row, words = level(ms, n, c), _row(lines, ms, n, *c["o"], c["dir"][1] / c["dir"][0], c["size"])
    words = _after(words, cs, i)
    return _until(row, cs[i - 1]["r"].x1 if i else c["r"].x0, c["size"], words, edge)[1] if row or words[1] else edge


def _squeeze(k, text, room):
    """Fit the width into room by reducing the letter spacing of k first, and the width scale if that is not enough."""
    from .textedit import TOO_LONG
    width, n = pens(text, k)[1], len(text) - 1
    if width <= room:
        return
    k["gap"] = float(k["gap"] - min((width - room) / n, max(0, k["gap"] + k["size"] * .05))) if n else k["gap"]
    glyphs = pens(text, k)[1] - k["gap"] * n
    if glyphs + k["gap"] * n > room:
        part = (room - k["gap"] * n) / glyphs
        if part < .5:
            raise EditError(TOO_LONG)
        k["wide"] = float(k["wide"] * part)


def refit(m, text, lines, others, edge):
    """Change text before saving. Push what follows, or reduce letter spacing and width scale, so it does not overlap page content, previously edited text or covered
areas (others) on the same line."""
    from .textedit import LOCKED
    if held(m, others):
        raise EditError(LOCKED)
    size, end = m.look["size"], stop(m)
    words = _row(lines, others, *_base(m))
    row = level([x for x in others if x is not m], m.page, {"o": fitz.Point(start(m), m.y + m.ay + m.look.get("low", 0)), "dir": (1, m.look["slope"]), "size": size})
    near, far, i = _until(row, end, size, words, edge)
    m.text = text
    look = {k: v for k, v in m.look.items() if k != "span"}
    look["wide"], look["gap"] = look.get("own", (look["wide"], look["gap"]))
    if not all(_shape(c, look["face"], look["idx"]) for c in set(text) if not c.isspace()):
        look["face"], look["idx"] = fonts.rescue(text)
        if any(_shape(c, look["face"], look["idx"]) is None for c in set(text) if not c.isspace()):
            raise EditError("PDF에 넣을 수 없는 문자가 있습니다. 삭제하거나 다른 문자로 바꾸세요.")
    m.look = look
    more = stop(m) - near
    if more > 0 and i is not None:
        _push(row, i, min(more, far - near))
    if stop(m) > far:
        room = far - start(m) - (stop(m) - start(m) - pens(text, look)[1])  # Fit excluding the amount added by manual adjustment
        _squeeze(look, text, room)
    elif 0 < near - stop(m) < size * .5 and near - end < size * .1:  # Keep it from drifting apart from the text that immediately follows
        look["gap"] += (near - stop(m)) / len(text)
    return draw(m)


def join(lines, index, patches, n):
    """Line index joined with previously edited text and viewed as one line. (text, location of each character). None if there is nothing to join.
    A character location is (line number, character number) for page content, or (Patch, character number) for edited text."""
    cs = lines[index]
    if abs(cs[0]["dir"][0] - 1) > .01:  # Rotated text is not edited
        return None
    size, row = cs[0]["size"], []
    for m in level(patches, n, cs[0]):  # Items moved onto the page content and covers are not joined
        if not held(m, patches) and not any(a + (b - a) * .3 < stop(m) and b - (b - a) * .3 > start(m) for a, b in _row(lines, (), *_base(m))[0]):
            row.append(m)
    span = lambda k: (min(c["r"].x0 for c in lines[k]), max(c["r"].x1 for c in lines[k]))
    beside = [k for k in range(len(lines)) if abs(lines[k][0]["dir"][0] - cs[0]["dir"][0]) < .01 and abs(lines[k][0]["o"].y - cs[0]["o"].y - cs[0]["dir"][1] / cs[0]["dir"][0] * (lines[k][0]["o"].x - cs[0]["o"].x)) < size * .4]
    mine, got, grown = [index], [], True
    close = lambda a, b, c, d: a - d < size * 1.2 and c - b < size * 1.2
    while grown:
        spans = [span(k) for k in mine] + [(start(m), stop(m)) for m in got]
        new = [m for m in row if not any(m is x for x in got) and any(close(start(m), stop(m), *s) for s in spans)]
        got += new
        more = [k for k in beside if k not in mine and any(close(*span(k), start(m), stop(m)) for m in got)]
        mine += more
        grown = new or more
    if not got:
        return None
    text, parts, got = "", [], sorted(got, key=start)

    def put(m):
        nonlocal text
        text += m.text
        parts.extend((m, i) for i in range(len(m.text)))
    for k in sorted(mine, key=span):
        for i, c in enumerate(lines[k]):
            while got and start(got[0]) - size * .1 <= c["o"].x:
                put(got.pop(0))
            text += c["c"]
            parts.append((k, i))
    for m in got:
        put(m)
    return text, tuple(parts)


def share(line, new):
    """Where the change is in the joined line. (Patch, new text), or (page content line number, original line, new line), or None if it spans several places."""
    from .textedit import _diff
    a, b = _diff(line.text, new)
    e, parts = len(line.text) - b, line.parts
    add = new[a:len(new) - b]
    if a == e:  # Inserted text is joined to the adjacent edited text, or put into the page content if there is none
        side = [i for i in (a - 1, a) if 0 <= i < len(parts)]
        side.sort(key=lambda i: (line.text[i].isspace(), not isinstance(parts[i][0], Patch)))
        at, k = parts[side[0]]
        cut = k + (side[0] < a)
        first = last = None
    else:
        at = parts[a][0]
        if any(p[0] is not at and p[0] != at for p in parts[a:e]):
            return None
        first, last = parts[a][1], parts[e - 1][1] + 1
    was = at.text if isinstance(at, Patch) else "".join(t for t, p in zip(line.text, parts) if p[0] == at and not isinstance(p[0], Patch))
    first, last = (cut, cut) if first is None else (first, last)
    text = was[:first] + add + was[last:]
    return (at, text) if isinstance(at, Patch) else (at, was, text)


def make(page, lines, cs, new, spot, cuts, beside=()):
    """Erase the changed part of a scanned line from the image and return a Patch to put there. spot is the result of textedit._patch.
    (Patch or None, rectangle to erase, whether the image was filled). If the appearance of the surrounding text cannot be measured, return None and change
    nothing."""
    a, b, p, q, cut, _, _ = spot
    e = len(cs) - b
    if p >= q:
        return None
    text = new[a:len(new) - b]
    slope = cs[0]["dir"][1] / cs[0]["dir"][0]
    k = measure(page, around(page, lines, cs, p, q, cut, cuts), text if text.strip() else _said(cs[p:q]), slope)
    if not k:
        return None
    cells, starts, band, x0 = k.pop("cells"), k.pop("pens"), k.pop("band"), k.pop("x0")
    size, base = k["size"], k.pop("base")
    m = None
    if a < e:  # Fill only as much as the characters to erase occupy in the image. Do not cross the boundary with neighboring characters
        gone, far = [c for c in cells[a - p:e - p] if c], max(3, 2.6 * k["blur"] + 2) / k["z"]
        l, r = cut[a - p], cut[e - p]
        if len(gone) == sum(not c["c"].isspace() for c in cs[a:e]) and gone:
            l, r = (max(l, gone[0][0] - far) if a > p else gone[0][0] - far), (min(r, gone[-1][2] + far) if e < q else gone[-1][2] + far)
        l, r = max(l, _side(cs, a, -1)), min(r, _side(cs, e, 1))
        done = clean(page, (l, band[0] - far + slope * (l - x0), r, band[1] + far + slope * (l - x0), slope), size)
    else:
        done = True
    if text.strip():
        k["own"] = [float(k["wide"]), k["gap"]]  # If edited again before saving, fitting starts from here
        at = next((s for s in starts[a - p:e - p][:1] if s is not None), None) if a < e else None
        at = cut[a - p] if at is None else at
        width = pens(text, k)[1]
        if e < q and e - p < len(starts) and starts[e - p]:  # Fit to the width up to the characters remaining behind
            slack = starts[e - p] - at - width - k["gap"]
            if slack < 0:
                _squeeze(k, text, width + slack)
            elif slack < size * .5:
                k["gap"] += slack / len(text)
        else:
            limit = min((v for v, _ in _row(lines, (), page.number, *cs[0]["o"], slope, size)[0] if v > cs[q - 1]["r"].x0 + .1), default=page.rect.x1)
            row = level(beside, page.number, cs[0])
            end = next((c[2] for c in reversed(cells[:e - p]) if c), cs[q - 1]["r"].x1)
            words = _after(_row(lines, beside, page.number, *cs[0]["o"], slope, size), cs, q)
            near, far, i = _until(row, end, size, words, page.rect.x1) if row or words[1] else (0, 0, None)
            if not row and not words[1]:
                near = far = limit - size * .28
            elif i is not None and at + width > near:
                _push(row, i, min(at + width, far) - near)
            _squeeze(k, text, far - at)
            if q < len(cs) and all(start(m) < at or cs[q]["r"].x0 < start(m) for m in row):  # Overlapping a space in the recognized text would make it read as a different line
                k["span"] = float(max(size * .3, cs[q]["r"].x0 + size * .1 - at))
        ref = cs[min(a, len(cs) - 1)]
        k["low"] = ref["o"].y - (base + slope * (ref["o"].x - x0))
        k["body"] = ref["size"]
        m = Patch(page.number, at, base + slope * (at - x0), 0, 0, b"", text=text, look=k)
        draw(m)
    return m, done


def _said(cs):
    return "".join(c["c"] for c in cs)


def _side(cs, i, way):
    """A blocking position so the word beside the part to erase is not touched."""
    near = [c for c in (cs[:i] if way < 0 else cs[i:]) if not c["c"].isspace()]
    if not near:
        return way * 1e6
    c = near[-1 if way < 0 else 0]
    return c["r"].x1 - c["r"].width * .5 if way < 0 else c["r"].x0 + c["r"].width * .5
