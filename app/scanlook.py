"""Save as if scanned. Replaces each page with a single image looking as if printed and scanned on a multifunction printer. The original text, fields, notes and
hidden information are not in the result. Loaded when used."""
import collections
import functools
import io
import math
import os
import secrets

import numpy as np
import pymupdf as fitz
from PIL import Image, ImageChops, ImageFilter

from . import engine, ops

# Tilt (degrees), shift distance (mm), how much glyphs bleed and darken
LEVELS = {"weak": ((.10, .30), .6, .35), "normal": ((.2, .6), 1.2, .62), "strong": ((.5, 1.0), 1.8, .66)}
MOST = 25_000_000  # Pixel limit for one page. Large drawings get a lower resolution
TILE, CHUNK = 512, 1 << 15  # Size of one pattern tile and number of pixels computed at a time
ROOM = 20_000_000  # Pixel limit for pages built together. Large pages use much memory, so they are built one at a time
ASIDE = {"/Text", "/Popup", "/FileAttachment", "/Sound", "/Movie", "/Screen", "/Widget", "/Link", "/Highlight", "/Underline", "/StrikeOut", "/Squiggly", "/Caret"}  # Annotations not used to cover content


@functools.lru_cache(16)
def _tile(cell, k):
    """Even blotches that change every cell pixels. No seams when tiled. Mean 0, standard deviation close to 1."""
    n = max(4, round(TILE / cell))
    a = np.random.default_rng([k, n]).standard_normal((n, n), "float32")
    if n >= TILE:
        return a[:TILE, :TILE].copy()
    size, edge = TILE / n, 3
    a = np.pad(a, edge, "wrap")
    return np.array(Image.fromarray(a).resize((TILE, TILE), Image.BICUBIC, (edge, edge, edge + n, edge + n)))


def _slow(rng, w, h, nx, ny):
    """Blotches that change slowly across the page. 1/8 size."""
    a = rng.standard_normal((ny, nx), "float32")
    return np.asarray(Image.fromarray(a).resize((w // 8 + 1, h // 8 + 1), Image.BICUBIC)).ravel()


def _thick(a):
    """The darkest color within one pixel around."""
    b = a.copy()
    np.minimum(b[1:], a[:-1], out=b[1:])
    np.minimum(b[:-1], a[1:], out=b[:-1])
    c = b.copy()
    np.minimum(c[:, 1:], b[:, :-1], out=c[:, 1:])
    np.minimum(c[:, :-1], b[:, 1:], out=c[:, :-1])
    return c


def _least(im):
    """The darkest of the three color values."""
    r, g, b = im.split()
    return ImageChops.darker(ImageChops.darker(r, g), b)


def _inked(im, most):
    """Indices of pixels that are not white paper, a portion at a time."""
    on, k = (np.asarray(_least(im)) < most).ravel(), CHUNK * 2
    for i in range(0, len(on), k):
        at = np.flatnonzero(on[i:i + k]) + i
        for j in range(0, len(at), CHUNK):
            yield at[j:j + CHUNK]


def _placed(im, turn, shift, pad):
    """The part with content in the tilted and shifted image, and its position. If content goes off the paper, shrink a little or shift less. None for a blank page."""
    w, h = im.size
    box = _least(im).point(lambda v: 255 * (v < 250)).getbbox()
    if not box:
        return None
    t, edge = math.radians(turn), min(max(2, round(min(w, h) * .004)), min(w, h) // 8)
    cos, sin = math.cos(t), math.sin(t)
    xs, ys = zip(*(((x - w / 2) * cos - (y - h / 2) * sin, (x - w / 2) * sin + (y - h / 2) * cos) for x in box[::2] for y in box[1::2]))
    k = max(.01, min(1, (w - 2 * edge) / (max(xs) - min(xs)), (h - 2 * edge) / (max(ys) - min(ys))))
    fit = lambda d, a, b, n: min(max(d, edge - n / 2 - a * k), n / 2 - edge - b * k)
    dx, dy = fit(shift[0], min(xs), max(xs), w), fit(shift[1], min(ys), max(ys), h)
    x0, y0 = w / 2 + dx, h / 2 + dy
    left, top = max(0, math.floor(x0 + min(xs) * k - pad)), max(0, math.floor(y0 + min(ys) * k - pad))
    right, low = min(w, math.ceil(x0 + max(xs) * k + pad)), min(h, math.ceil(y0 + max(ys) * k + pad))
    # Where in the original image each result pixel comes from
    a, b, x0, y0 = cos / k, sin / k, x0 - left, y0 - top
    return im.transform((max(1, right - left), max(1, low - top)), Image.AFFINE, (a, b, w / 2 - a * x0 - b * y0, -b, a, h / 2 + b * x0 - a * y0), Image.BILINEAR, fillcolor="white"), left, top


def _ink(im, dpi, punch, rng):
    """Printed ink. Strokes bleed and thicken unevenly, dark areas get darker, and stamps are pale in places."""
    w, h = im.size
    mm = dpi / 25.4
    tiles = [np.roll(_tile(round(max(1, c * mm), 1), k), tuple(int(v) for v in rng.integers(0, TILE, 2)), (0, 1)).ravel() for k, c in enumerate((.22, .13, .5, 3, 0))]
    spread, wide = _slow(rng, w, h, 24, 33), _slow(rng, w, h, 8, 11)
    row = w // 8 + 1

    def spots(at):
        y, x = np.divmod(at, w)
        return (y % TILE) * TILE + x % TILE, (y >> 3) * row + (x >> 3)

    halo = im.reduce(2).filter(ImageFilter.GaussianBlur(max(.1, .115 * mm))).resize((w, h), Image.BILINEAR, (0, 0, w / 2, h / 2))
    dim = np.asarray(halo.convert("L")).ravel()
    # Ink soaks into paper and thickens strokes. It bleeds less in narrow gaps between strokes so small glyphs do not smear together
    a = np.array(im)
    t = _thick(a)
    every, a, t = _inked(Image.fromarray(t), 254), a.reshape(-1, 3), t.reshape(-1, 3)
    for at in every:
        near, far = spots(at)
        much = np.clip(.62 + .30 * tiles[0][near] + .16 * spread[far], .05, 1) * min(1, punch * dpi / 200)
        much *= np.clip((dim[at] - 80.) / 90, .1, 1)
        v = a[at].astype("float32")
        a[at] = v + (t[at] - v) * much[:, None]
    im = Image.fromarray(a.reshape(h, w, 3))
    around = im.reduce(8).filter(ImageFilter.GaussianBlur(.15 * mm)).resize((w // 8 + 1, h // 8 + 1), Image.BILINEAR)
    back = halo
    base, halo, around = (np.asarray(x).reshape(-1, 3) for x in (im, halo, around))
    out = np.full((h * w, 3), 255, "uint8")
    top = np.maximum(np.arange(1024, dtype="float32"), 4) / 1023
    dark = top ** (1 + 1.1 * punch)
    tone = (dark + (top - dark) * np.clip((top - .4) / .45, 0, 1)) / top  # How much to darken at each brightness
    k = max(1, round(mm))
    full = np.asarray(ImageChops.invert(_least(im.reduce(k))).filter(ImageFilter.GaussianBlur(4)).resize((w // 8 + 1, h // 8 + 1), Image.BILINEAR)).ravel()  # How widely ink is spread
    for at in _inked(back, 253):
        near, far = spots(at)
        grain, mott, blot, dust = (t[near] for t in tiles[1:])
        v, g, r = (x[i].astype("float32") / 255 for x, i in ((base, at), (halo, at), (around, far)))
        v = np.minimum(v, v + (g - v) * .3 * punch)
        ink = 1 - v
        top, low = v.max(1), v.min(1)
        dye = np.clip((top - low - .12) / .3, 0, 1)
        red = dye * (v[:, 0] > v[:, 2] + .15)
        mark = red * np.clip((top - low - .5) / .12, 0, 1) * np.clip((150 - full[far].astype("float32")) / 35, 0, 1)  # Stamps and red text. No blotches on widely spread color
        ink = ink * (1 + .008 * grain + .02 * wide[far])[:, None] + np.clip(3.5 * np.abs(v - g), 0, 1) * (.07 * grain + .06 * mott)[:, None]
        ink *= (1 - dye * np.clip(.01 + .01 * mott, 0, .2) - mark * np.clip(.05 + .13 * mott + .10 * blot, 0, .45))[:, None]
        ink[:, 0] += .08 * mark
        v = 1 - ink
        v += .30 * punch * (v - g) + .18 * punch * (v - r)
        v = np.clip((v - .02) / .94, 0, 1)
        top = np.maximum(v.max(1), .004)[:, None]  # Measure on the brightest color and multiply all three by it so the hue does not change
        v = np.maximum(top - (top - v) * (1 + .12 * dye)[:, None], 0)
        v *= tone[(top * 1023 + .5).astype("int32")]
        v = .03 + .97 * v + (.010 * dust * (.35 + ink.max(1)))[:, None]
        out[at] = np.clip(v * 255 + .5, 0, 255)
    return out.reshape(h, w, 3)


def _edges(a, mm, turn, rng):
    """Thin shadow at the paper edge and dust on the glass."""
    h, w = a.shape[:2]
    lean = math.tan(math.radians(turn))
    for side, much, at in ((int(rng.integers(2)), rng.uniform(.16, .28), rng.uniform(.2, .9)), (2, rng.uniform(.08, .2), rng.uniform(.1, .6))):
        b = a[:, ::-1] if side == 1 else a if side == 0 else a[::-1].swapaxes(0, 1)  # View it so the edge with the shadow is column 0
        n, tall = min(b.shape[1], math.ceil(5 * mm)), b.shape[0]
        along = (np.arange(tall, dtype="float32") - tall / 2) / mm * lean * (1 if side == 0 else -1)
        d = np.arange(n, dtype="float32")[None, :] / mm - np.clip(at + along, 0, 2.5)[:, None]
        k = 1 - much * np.where(d > 0, np.exp(-np.maximum(d, 0) / .35), .35 + .65 * np.exp(np.minimum(d, 0) / .5))
        b[:, :n] = b[:, :n] * k[..., None]
    if rng.random() < .45:  # Faint vertical line made by dust on the glass
        x = int(rng.uniform(.1, .9) * w)
        x = slice(x, x + max(1, round(.1 * mm)))
        a[:, x] = a[:, x] * .96
    for _ in range(int(rng.integers(3, 9))):
        x, y, r, long, dark = rng.uniform(.01, .98), rng.uniform(.01, .98), rng.uniform(.06, .2) * mm, rng.uniform(.6, 1.6), rng.uniform(.35, .8)
        x, y = int(x * w), int(y * h)
        x, y = slice(x, x + max(1, round(r * long))), slice(y, y + max(1, round(r)))
        a[y, x] = a[y, x] * dark


def _dots(gray, mm):
    """Black and white. Text on white paper is made crisp, and mid tones are shown as dot patterns like a multifunction printer so that both shaded cells and the text in
them remain."""
    y, x = np.mgrid[:6, :6] * (math.pi / 3)
    wave = np.argsort(np.argsort((np.cos(x + y) + np.cos(x - y) + .01 * x + .003 * y).ravel())).reshape(6, 6) * 178 / 35 + 60  # Evenly from 60 to 238. Darker areas are all black even if the ink is uneven
    a = np.asarray(gray.filter(ImageFilter.UnsharpMask(1.6, 130, 0)))
    h, w = a.shape
    k = max(1, round(mm / 2))
    around = gray.reduce(k).filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(1)).point(lambda v: 150 * min(1, max(0, v - 190) / 40)).resize((w, h), Image.BILINEAR)
    return Image.fromarray(a > np.maximum(np.tile(wave.astype("uint8"), (h // 6 + 1, w // 6 + 1))[:h, :w], np.asarray(around)))


def worn(im, dpi, color="color", level="normal", rng=None):
    """Image of the page appearance im (RGB) changed as if printed and scanned on a multifunction printer. color is color, gray or mono."""
    rng = rng or np.random.default_rng()
    tilt, far, punch = LEVELS[level]
    mm = dpi / 25.4
    long, short = max(im.size), min(im.size)
    turn = min(rng.uniform(*tilt), math.degrees(math.atan(.03 * short / long))) * rng.choice((-1, 1))  # A long page must be tilted less so it does not shrink when fitted to the width
    a = np.full((im.height, im.width, 3), 255, "uint8")
    if got := _placed(im, turn, rng.uniform(-far, far, 2) * mm, mm + 3):
        part, x, y = got
        a[y:y + part.height, x:x + part.width] = _ink(part, dpi, punch, rng)
    if color != "mono":
        _edges(a, mm, turn, rng)
    im = Image.fromarray(a)
    if color == "color":
        return im
    gray = im.convert("L")
    if color == "gray":
        return gray
    return _dots(gray, mm)


def _jpg(im, most):
    """A JPG with quality chosen so it does not exceed most bytes."""
    for q in (84, 76, 68, 58):
        b = io.BytesIO()
        im.save(b, "JPEG", quality=q, optimize=True)
        if b.tell() <= most:
            break
    return b.getvalue()


def _drawn(page, dpi):
    """Page appearance and actual resolution."""
    r = page.rect
    dpi = min(dpi, (MOST / max(1, r.width * r.height)) ** .5 * 72)
    pm = page.get_pixmap(matrix=fitz.Matrix(dpi / 72, dpi / 72), colorspace=fitz.csRGB, alpha=False)
    return Image.frombytes("RGB", (pm.width, pm.height), pm.samples), dpi


def shot(page, dpi, color, level, seed, n):
    """One page as scanned. n is its number in the document. (image, actual resolution)"""
    im, dpi = _drawn(page, dpi)
    return worn(im, dpi, color, level, np.random.default_rng([seed, n])), dpi


def _made(im, dpi, color, level, seed, n, area):
    """The image file to save. It does not touch the document, so several pages can be built together."""
    im = worn(im, dpi, color, level, np.random.default_rng([seed, n]))
    if color != "mono":
        return _jpg(im, 470_000 * (area / 501_000) * (dpi / 200) ** 1.6)
    b = io.BytesIO()
    im.save(b, "PNG", optimize=True)
    return b.getvalue()


def printed(data):
    """Content baked as it looks when printed. Note icons and non-printing marks are left out and entered values are included. Shapes and text boxes added by other
programs are kept even if set not to print, so the content beneath is not revealed."""
    with engine.opened(data) as d:
        for x in {x for p in d for x, *_ in p.annot_xrefs() if x}:
            f = ops._flags(d, x)
            if not f & 39 and engine._key(d, x, "Subtype")[1] not in ASIDE:  # Those hidden or set not to show on screen are left as is
                d.xref_set_key(x, "F", str(f | 4))
        ops.bake_for_print(d)
        return d.tobytes()


def build(data, pages=None, color="color", level="normal", dpi=200, seed=None, step=lambda i, n: None):
    """Make the chosen pages into a new image-only PDF. With the same seed, tilt and grain are the same too."""
    seed = secrets.randbits(32) if seed is None else seed
    from concurrent.futures import ThreadPoolExecutor, wait as concurrent_wait
    many = max(1, min(4, (os.cpu_count() or 2) // 2))
    with engine.opened(printed(data)) as d, fitz.open() as out:
        ps = list(range(len(d))) if pages is None else pages
        wait, done, load = collections.deque(), 0, 0
        pool = ThreadPoolExecutor(many)

        def take():
            nonlocal done, load
            size, job, area = wait.popleft()
            while not job.done():  # Allow cancelling while building
                step(done, len(ps))
                concurrent_wait([job], .05)
            raw = job.result()
            new = out.new_page(width=size[0], height=size[1])
            new.insert_image(new.rect, stream=raw, keep_proportion=False)
            done, load = done + 1, load - area
        try:
            for n in ps:
                step(done, len(ps))
                r = d[n].rect
                area = min(MOST, r.width * r.height * dpi * dpi / 5184)
                while wait and (len(wait) >= many + 1 or load + area > ROOM):
                    take()
                im, real = _drawn(d[n], dpi)
                wait.append(((r.width, r.height), pool.submit(_made, im, real, color, level, seed, n, r.width * r.height), area))
                load += area
                del im
            while wait:
                take()
        finally:
            pool.shutdown(cancel_futures=True)
        out.set_metadata({})
        return out.tobytes(garbage=1, deflate=True)
