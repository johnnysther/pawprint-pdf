"""Finds blank pages. Specks, show-through, yellowed paper and edge shadows on a scanned empty sheet count as blank; faint writing or a page number does not.
Imported when used."""
import io

import numpy as np
import pymupdf as fitz
from PIL import Image, ImageFilter

from .engine import BAD, contents, opened

DPI, CELL = 100, 4  # Render at 100dpi and look at it in groups of four pixels (1mm)
MM = DPI / 25.4
THUMB = 220


def find(data, step=lambda i, n: None, skip=(), thumbs=False):
    """{blank page: (whether it is certain, JPG of the small image or None)}. skip is the pages not to look at."""
    out = {}
    with opened(data) as d:
        layered = _layers(d)
        for n in range(len(d)):
            step(n, len(d))
            if n in skip:
                continue
            got = look(d[n], layered)
            if got:
                sure, im = got
                b = io.BytesIO()
                if thumbs:
                    im.thumbnail((THUMB, THUMB))
                    im.save(b, "JPEG", quality=85)
                out[n] = sure, b.getvalue() or None
    return out


def _layers(d):
    """Whether the document has layers. Some layers are hidden on screen and appear only in print, so whether they are on is not considered."""
    try:
        return bool(d.get_ocgs())
    except BAD:
        return True


def look(page, layered=False):
    """(whether it is certain, rendered image) if the page is empty, otherwise None. layered is whether the document has layers."""
    if page.annot_xrefs():  # Notes, fields, links
        return None
    log, big = page.get_bboxlog(), page.rect + (-1, -1, 1, 1)
    sure = all((fitz.Rect(r) * page.rotation_matrix).normalize() in big for _, r, *_ in log) and not (layered and contents(page))  # There may be content in the cropped-off area or in a layer
    said = _said(page)
    if said is None:
        return None
    z = min(DPI / 72, 1800 / max(page.rect.width, page.rect.height, 1))
    fitz.TOOLS.reset_mupdf_warnings()
    pm = page.get_pixmap(matrix=fitz.Matrix(z, z), colorspace=fitz.csRGB, alpha=False)
    sure &= not fitz.TOOLS.mupdf_warnings()  # A broken image is not drawn, so the page looks blank
    im = Image.frombytes("RGB", (pm.width, pm.height), pm.samples)
    if not log:
        return sure and not said, im
    clean = marks(im)
    return None if clean is None else (bool(sure and not said and clean), im)


def _said(page):
    """None if there is visible text, True if there is only invisible or off-page text, False if there is none."""
    hid = False
    for t in page.get_texttrace():
        if not any(chr(c[0]).strip() for c in t["chars"] if 0 < c[0] < 0x110000):
            continue
        color = t["color"] if isinstance(t["color"], (tuple, list)) else (t["color"],)
        white = min(color, default=0) >= .99 if len(color) != 4 else max(color) <= .01
        if t["type"] == 3 or t["opacity"] <= .01 or white or not (fitz.Rect(t["bbox"]) * page.rotation_matrix).normalize().intersects(page.rect):  # Text laid under a scan, or white text
            hid = True
        else:
            return None
    return hid


def _paper(v):
    """Paper color at each position. Takes the brighter values from 16mm squares and joins them evenly with their neighbors, so it follows yellowed paper and widely
    spread stains."""
    s, (h, w) = 64, v.shape
    r, c = max(1, round(h / s)), max(1, round(w / s))
    ys, xs = np.linspace(0, h, r + 1).astype(int), np.linspace(0, w, c + 1).astype(int)
    a = np.array([[np.percentile(v[ys[i]:ys[i + 1]:2, xs[j]:xs[j + 1]:2], 70) for j in range(c)] for i in range(r)], np.float32)
    p = np.pad(a, 1, mode="edge")
    a = np.median([p[i:i + r, j:j + c] for i in range(3) for j in range(3)], 0).astype(np.float32)  # A single square with a black border or a picture follows its neighbors
    return np.asarray(Image.fromarray(a).resize((w, h), Image.BILINEAR))


def _groups(on):
    """[(array of cell numbers)] grouping connected cells. Diagonal neighbors also count as connected."""
    left, out = set(zip(*(a.tolist() for a in np.nonzero(on)))), []
    while left:
        todo = [left.pop()]
        got = list(todo)
        while todo:
            y, x = todo.pop()
            for q in ((y - 1, x - 1), (y - 1, x), (y - 1, x + 1), (y, x - 1), (y, x + 1), (y + 1, x - 1), (y + 1, x), (y + 1, x + 1)):
                if q in left:
                    left.remove(q)
                    todo.append(q)
                    got.append(q)
        out.append(np.array(got))
    return out


def _bands(diff, ink, low):
    """Removes from ink the shadows and black borders running along the four sides. Only a band that covers more than half a side and changes evenly in depth is a
    shadow. False if something like writing inside the band makes it uncertain."""
    sure, done = True, []
    for turn in range(4):
        a, v = np.rot90(ink, turn), np.rot90(diff, turn)  # Rotate so the side is on top
        h, w = a.shape
        top = a[:6] | (np.cumsum(a[:6], 0) == 0) & a[:6].any(0)  # The few outermost pixel rows may also be bright
        on = np.concatenate((top, a[6:], np.zeros((1, w), bool)))
        deep = np.argmin(on, 0)
        far = _middle(deep, round(3 * MM))
        have = far > 0
        cut = np.flatnonzero(np.diff(np.concatenate(([0], have.astype(int), [0]))))
        for x0, x1 in zip(cut[::2], cut[1::2]):
            run = far[x0:x1]
            thin = run <= 35 * MM  # Corners where it meets the band of the adjacent side run all the way to the end
            if thin.sum() < w * .5:
                continue
            most = run[thin].max()
            run[~thin] = most
            rows, edge = np.arange(int(most) + 3)[:, None], run + 2
            box = (slice(0, len(rows)), slice(x0, x1))
            inside = rows[:min(len(rows), h)] < edge
            done.append((turn, box, inside))
            part = v[box]
            near = inside[:, 2:] & inside[:, :-2] & (abs(rows[:len(part)] - run[2:]) > 3)
            if (near & (abs(part[:, 2:] - part[:, :-2]) > max(14, 3 * low))).sum() > 8:  # Brightness is even along the band, and changes where there is writing
                sure = False
            if most > 11 * MM and ((abs(part[2:] - part[:-2]) > 22) & inside[2:]).sum() > 12:  # A wide shadow brightens slowly toward the inside
                sure = False
    for turn, box, inside in done:
        np.rot90(ink, turn)[box][inside] = False
    return sure


def _middle(a, n):
    """Median of up to n values before and after."""
    return np.median(np.lib.stride_tricks.sliding_window_view(np.pad(a, n, mode="edge"), 2 * n + 1), 1)


def _specks(core):
    """Whether it is two or three specks lying close together."""
    if core.sum() > 400:
        return False
    ps = _groups(core)
    return 1 < len(ps) <= 4 and all(max(np.ptp(q[:, 0]), np.ptp(q[:, 1])) + 1 < 1.4 * MM for q in ps)


def _disc(a):
    """Whether it is a completely filled circle."""
    h, w = a.shape
    y, x = np.ogrid[:h, :w]
    r = ((y - (h - 1) / 2) / (h / 2)) ** 2 + ((x - (w - 1) / 2) / (w / 2)) ** 2
    return .85 < h / w < 1.18 and a[r < .7].all() and not a[r > 1.35].any()


def _punched(at, size):
    """Whether the circles are punch holes. At least two must line up parallel to a side, within 25mm of it."""
    return len(at) > 1 and any(np.ptp(at[:, k]) < 2 * MM and (at[:, k].max() < 25 * MM or at[:, k].min() > size[k] - 25 * MM) for k in (0, 1))


def marks(im):
    """Whether the rendered page has marks. None if there is text or a picture, False if uncertain, True if it is blank paper."""
    rgb = np.asarray(im)
    if min(im.size) < 40 * MM:  # A page smaller than a business card is not large enough to estimate the paper color
        return True if np.ptp(rgb.reshape(-1, 3), 0).max() < 6 and rgb.min() > 150 else None
    planes = [im.convert("L"), Image.fromarray(rgb.min(2))]  # Bright colors like a yellow pen show up only in the darkest color channel
    diff, sure = None, True
    for p in planes:
        v = np.asarray(p.filter(ImageFilter.BoxBlur(1)), np.float32)  # Suppress the fine grain of the paper
        tone = _paper(v)
        if diff is None:
            mid, wide = float(np.median(tone)), float(np.ptp(tone[::16, ::16]))
            if mid < 130 or wide > 90:  # A page filled with color or a photo
                return None
            sure = mid > 185 and wide < 45
        elif mid - float(np.median(tone)) > 45:  # A color darker than yellowed paper
            return None
        k = abs(tone - v)
        diff = k if diff is None else np.maximum(diff, k)
    noise = 1.4826 * float(np.median(diff))
    low = 2.5 if noise < .3 else max(4.5, 5 * noise)
    H, W = diff.shape[0] // CELL, diff.shape[1] // CELL
    diff = diff[:H * CELL, :W * CELL]
    ink = diff > low
    was = ink.copy()
    sure &= _bands(diff, ink, low)
    band = Image.fromarray((was & ~ink).reshape(H, CELL, W, CELL).any((1, 3)).astype(np.uint8)).filter(ImageFilter.MaxFilter(5))
    beside = np.asarray(band) > 0
    on = ink.reshape(H, CELL, W, CELL).sum((1, 3)) >= 3
    in_ = round(20 * MM / CELL)
    strong = (ink & (diff > max(25, low))).reshape(H, CELL, W, CELL).sum((1, 3)) >= 3
    if strong[in_:-in_, in_:-in_].sum() > 1500:
        return None
    dust, faint, holes = 0, 0, []
    edge = np.minimum(np.minimum.outer(np.arange(H), np.arange(W)), np.minimum.outer(np.arange(H)[::-1], np.arange(W)[::-1]))
    for g in _groups(on):
        gy, gx = g[:, 0], g[:, 1]
        depth = edge[gy, gx]
        y0, x0, y1, x1 = gy.min() * CELL, gx.min() * CELL, (gy.max() + 1) * CELL, (gx.max() + 1) * CELL
        part, m = diff[y0:y1, x0:x1], ink[y0:y1, x0:x1]
        ys, xs = np.flatnonzero(m.any(1)), np.flatnonzero(m.any(0))
        h, w = (ys[-1] - ys[0] + 1) / MM, (xs[-1] - xs[0] + 1) / MM
        peak = float(np.percentile(part[m], 90))
        steep = max(float(np.percentile(abs(part[:, 2:] - part[:, :-2])[m[:, 1:-1]], 90)) if m[:, 1:-1].any() else 0,
                    float(np.percentile(abs(part[2:] - part[:-2])[m[1:-1]], 90)) if m[1:-1].any() else 0) / peak
        core = m & (part > peak / 2)
        cy, cx = np.flatnonzero(core.any(1)), np.flatnonzero(core.any(0))
        ch, cw = cy[-1] - cy[0] + 1, cx[-1] - cx[0] + 1
        full = core[cy[0]:cy[-1] + 1, cx[0]:cx[-1] + 1].mean()  # How much of the rectangle is filled. A circle is 0.79
        most = max(h, w)
        if beside[gy, gx].any() or depth.min() <= 1 and most >= 1.9:  # May be writing that overlaps a shadow or the paper edge
            sure = False
        if most < 1.9 or most < 7 and _specks(core):  # Speck
            dust += 1
            sure &= max(ch, cw) < 1.4 * MM or _specks(core)  # A single connected shape may be a small number
        elif steep < .3 and peak < 45:  # A stain with blurred edges
            sure = False
        elif 4 <= max(ch, cw) / MM < 9 and _disc(core[cy[0]:cy[-1] + 1, cx[0]:cx[-1] + 1]):
            holes.append((y0 + cy[0] + ch / 2, x0 + cx[0] + cw / 2))
        elif .68 < full < .9 and .75 < ch / cw < 1.33 and most < 9:  # A dot, or a digit with its holes filled in
            sure = False
        elif full > .6 and min(h, w) > 5:  # A large filled mark
            if most > 40 and peak > 25:
                return None
            sure = False
        elif peak >= 24 or peak >= 8.5 and steep > .5:
            return None
        else:  # Cannot tell whether it is show-through from the back or faint writing
            faint += 1
    if faint or dust > 80 or holes and not _punched(np.array(holes), diff.shape):
        sure = False
    return sure
