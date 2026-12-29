"""Scan cleanup. Whitens yellowed paper and shadows and darkens faint text. Keeps the colors of stamps, signatures, highlighter and photos. Imported when used."""
import dataclasses
import io
import math

import numpy as np
import pymupdf as fitz
from PIL import Image, ImageFilter

from . import engine, ocr, ops
from .engine import BAD, Mask, _key
from .textedit import covered

LEVELS = {"weak": (.96, .35, 0, 1.0, 1), "normal": (.90, .60, .5, 1.15, 2), "strong": (.82, .70, 1, 1.3, 3)}  # Brighter than this is white, brightness limit counted as black, how much to darken mid tones, how much to intensify colors, and by what factor to boost faint text
LONG, CELL = 1170, 3  # Pixels on the long side when reading paper color (100dpi on A4) and pixels per cell


# ---------- Paper color ----------
def _box(a, r):
    """Average over up to r surrounding cells."""
    for axis in (0, 1):
        k = min(r, a.shape[axis] - 1)
        if k < 1:
            continue
        wide = [(0, 0)] * a.ndim
        wide[axis] = (k + 1, k)
        c = np.cumsum(np.pad(a, wide, "edge"), axis, dtype="float64")
        n = c.shape[axis]
        a = ((np.take(c, range(2 * k + 1, n), axis) - np.take(c, range(n - 2 * k - 1), axis)) / (2 * k + 1)).astype("float32")
    return a


def _near(m, n=1):
    """Grows the marked cells by n cells."""
    for _ in range(n):
        out = m.copy()
        out[1:] |= m[:-1]
        out[:-1] |= m[1:]
        out[:, 1:] |= m[:, :-1]
        out[:, :-1] |= m[:, 1:]
        m = out
    return m


def _flood(seed, ok):
    """Area connected from seed only through ok cells. Alternates filling whole unbroken runs horizontally and vertically."""
    lines = []
    for turned in (ok, ok.T):
        cut = np.ones(turned.shape, bool)
        cut[:, 1:] = ~(turned[:, 1:] & turned[:, :-1])
        lines.append(np.cumsum(cut.ravel()).reshape(cut.shape) - 1)
    now, n = seed & ok, -1
    while n != (n := np.count_nonzero(now)):
        for k, one in enumerate(lines):
            m = now.T if k else now
            m = (np.bincount(one.ravel(), m.ravel()) > 0)[one]
            now = (m.T if k else m) & ok
    return now


def _light(a):
    return a @ np.array([.3, .59, .11], "float32")


def _spread(s, on):
    """Evens out the color of the paper cells (on) and fills the rest with the nearby paper color."""
    v, m = np.where(on[..., None], s, 0), on.astype("float32")
    out, done = s.copy(), np.zeros_like(on)
    for r in (2, 6, 18, 54, 162, 500):
        top, low = _box(v, r), _box(m, r)
        here = ~done & (low > (.15 if r < 500 else 1e-6))
        out[here] = top[here] / low[here][:, None]
        done |= here
    for r in (24, 24, 16, 16, 12, 12, 8, 8, 8, 5, 5, 5, 3, 3):  # Smooth so the filled areas do not show steps
        out[~on] = _box(out, r)[~on]
    return out


class Tone:
    """Paper color read from the look of one image or page. paper is the paper color per cell, keep how much to leave as is, as for photos, and dark the brightness
    of the darkest text nearby."""

    def __init__(self, im):
        im = im.convert("RGB")
        im = im.resize([max(CELL * 4, n) for n in im.size]) if min(im.size) < CELL * 4 else im
        w, h = (n // CELL for n in im.size)
        a = np.asarray(im)[:h * CELL, :w * CELL]
        cells = np.sort(a.reshape(h, CELL, w, CELL, 3).swapaxes(1, 2).reshape(h, w, CELL * CELL, 3), 2)
        flat = Image.fromarray(np.ascontiguousarray(cells[:, :, 7])).filter(ImageFilter.MaxFilter(7)).filter(ImageFilter.MinFilter(7)).filter(ImageFilter.MedianFilter(3))  # Background with thin things like text taken out
        s = np.asarray(flat).astype("float32") / 255 + 1e-3
        on = self._paper(flat, s)
        self.share = float(on.mean())
        if not self.share:
            return
        calm = lambda on: ~(_near(~_near(on), 2) & ~on)  # Thin things like lines are treated as paper
        self.on = calm(on)
        self.paper = _spread(s, self.on)
        rel = np.minimum(s / self.paper, 1)  # Some scans have a halo brighter than the paper around the text
        on = calm(on | (rel > .975).all(2) & (rel.max(2) - rel.min(2) < .02))  # An enclosed area is also paper if its color matches the surrounding paper. It may be a bright spot in a photo, so it is not used for reading paper color
        mid = _light(cells[:, :, 4].astype("float32") / 255) / _light(self.paper)
        self.paper *= float(np.clip(np.median(mid[on & (mid > .85)]) if (on & (mid > .85)).any() else 1, .9, 1))  # It was read from the brightest pixels, so adjust to the usual brightness
        self.keep = np.clip(_box(_near(~on).astype("float32"), 1), 0, 1)
        ink = np.clip(_light(cells[:, :, 1].astype("float32") / 255) / _light(self.paper), 0, 1)
        ink = np.asarray(Image.fromarray((ink * 255).astype("uint8")).filter(ImageFilter.MinFilter(5))).astype("float32") / 255
        self.dark = _box(ink, 3)
        on = self.on
        self.grain = float(np.median(_light(cells[on][:, 8] - cells[on][:, 0].astype("float32")))) >= 1  # Whether there is paper grain or scanner noise

    @property
    def used(self):
        """Whether it looks like an image of scanned paper. Images inserted by document programs have a noise-free white background, so there is nothing to fix."""
        return self.grain or bool(np.median(self.paper[self.on], 0).min() < .98)

    @staticmethod
    def _paper(flat, s):
        """Paper cells. Shadows change brightness gradually while photos and colored cells have sharp edges, so it extends from the wide paper to places where
        brightness changes gradually."""
        calm = flat.filter(ImageFilter.MedianFilter(5)).filter(ImageFilter.MedianFilter(5))  # Keep the paper grain in dark shadows from being seen as an edge

        def steps(n):
            hi, lo = (np.asarray(calm.filter(f(n))).astype("float32") / 255 + 1e-3 for f in (ImageFilter.MaxFilter, ImageFilter.MinFilter))
            return 1 - lo / hi
        step, wide = steps(3), steps(7)
        light, tint = s.max(2), s.max(2) - s.min(2)
        near, far = step.mean(2), wide.mean(2)
        smooth = (near < .09) & (step.max(2) - step.min(2) < .045) & ~((near > .025) & (near > .55 * far))  # A shadow differs more the wider you look, while a sharp edge has already changed fully close by
        good = smooth & (light > .4) & (tint < .27 * light)
        none = np.zeros(light.shape, bool)
        if good.mean() < .1:
            return none
        count = np.bincount((light[good] * 50).astype(int), minlength=52)
        count = count * (np.arange(len(count)) / 50) ** 2  # If similarly wide, the brighter one is the paper
        top = np.convolve(count, [1, 1, 1], "same").argmax() / 50 + .01
        seed = good & (abs(light - top) < .05)
        color = np.median(s[seed], 0)
        rel = s / color
        ok = smooth & (light > .3 * top) & (rel.max(2) - rel.min(2) < .16 * rel.max(2))
        full, ok = ok, ~_near(~ok, 4)  # Keep it from connecting through gaps where a photo border is faint in places
        on, left, least = none, seed & ok, .12 * light.size
        for _ in range(12):  # Use only widely connected paper. Bright parts inside photos are detached
            if left.sum() < least:
                break
            ys, xs = np.nonzero(left)
            one = none.copy()
            k = len(ys) // 2
            one[ys[k], xs[k]] = True
            one = _flood(one, ok)
            left &= ~one
            left[ys[k], xs[k]] = False
            if one.sum() >= least:
                on = on | one
        return _near(on, 4) & full

    def tone(self, field, u, v):
        """Reads per-cell values at image positions (u, v with width and height taken as 1)."""
        h, w = field.shape[:2]
        x, y = np.clip(u * w - .5, 0, w - 1), np.clip(v * h - .5, 0, h - 1)
        i, j = np.minimum(x.astype(int), max(0, w - 2)), np.minimum(y.astype(int), max(0, h - 2))
        p, q = (x - i).astype("float32"), (y - j).astype("float32")
        if field.ndim == 3:
            p, q = p[..., None], q[..., None]
        i2, j2 = np.minimum(i + 1, w - 1), np.minimum(j + 1, h - 1)
        return (field[j, i] * (1 - p) + field[j, i2] * p) * (1 - q) + (field[j2, i] * (1 - p) + field[j2, i2] * p) * q

    def written(self, im):
        """Whether there is text on paper or it is almost all paper. Filters out photo-only pages."""
        if self.share > .9:
            return True
        h, w = self.on.shape
        a = np.asarray(im.convert("L").resize((w * 2, h * 2), Image.BOX)).astype("float32") / 255
        a = a / _light(self.paper).repeat(2, 0).repeat(2, 1)
        on = self.on.repeat(2, 0).repeat(2, 1)
        return self.share > .3 and int(((((abs(np.diff(a)) > .1) & on[:, 1:]).sum(1)) >= 10).sum()) >= 4


def _noise(im, tone, m):
    """How much counts as darker than paper grain. Anything differing this much from the paper color is treated as text however faint."""
    w, h = im.size
    size, got = min(128, w, h), []
    for j in range(6):
        for i in range(6):
            x, y = (w - size) * i // 5, (h - size) * j // 5
            a = np.asarray(im.crop((x, y, x + size, y + size)).convert("RGB")).astype("float32") / 255
            soft = _box(_light(a), 1)
            mid, top = np.percentile(soft, (60, 95))  # Text is darker than paper, so look only at the bright side
            got.append((top - mid) / max(mid, .05) / 1.39)
    return float(np.clip(4 * np.percentile(got, 30), .008, .06))


def _ink(a, faint, dark, wide, stain):
    """What is on the paper at each pixel. Anything even slightly darker than its immediate surroundings is not erased, however faint. stain is the degree of
    smudging that JPG produces next to dark text."""
    h, w = a.shape
    small = Image.fromarray(np.clip(a * 255 + .5, 0, 255).astype("uint8")).resize((max(1, w // 3), max(1, h // 3)), Image.BOX)
    paper = small.filter(ImageFilter.MaxFilter(wide)).filter(ImageFilter.MinFilter(wide)).resize((w, h), Image.BILINEAR)
    return np.clip((1 - a / np.maximum(np.asarray(paper).astype("float32") / 255, .05) - faint - stain * (1 - dark)) / faint, 0, 1)


def _whiten(im, tone, m, level, step, stain=0):
    """Image with the pixels of im corrected. Only pixels judged to be paper are whitened, and the rest do not become brighter than before. m is the matrix that maps
    image positions (width and height taken as 1) to tone positions."""
    white, cap, bend, deep, more = LEVELS[level]
    faint, bright = _noise(im, tone, m), float(np.median(_light(tone.paper)[tone.on]))
    w, h = im.size
    gray, out = im.mode == "L", np.empty((h, w) if im.mode == "L" else (h, w, 3), "uint8")
    src = np.asarray(im)
    wide = max(3, round(max(w, h) / LONG * 3.5)) | 1  # About 2.5mm on A4
    k, rows = 8, 512  # Paper color is read every 8 pixels and interpolated in between
    gw = math.ceil(w / k) + 1
    for top in range(0, h, rows):
        step(0, 0)
        low = min(h, top + rows)
        gh = math.ceil((low - top) / k) + 1
        x, y = np.meshgrid(np.arange(gw) * k / w, (top + np.arange(gh) * k) / h)
        u, v = x * m.a + y * m.c + m.e, x * m.b + y * m.d + m.f

        def read(f):
            g = tone.tone(f, u, v).astype("float32")
            size, area = (w, low - top), (.5, .5, w / k + .5, (low - top) / k + .5)
            one = lambda c: np.asarray(Image.fromarray(c).resize(size, Image.BILINEAR, box=(area[0], area[1], min(area[2], gw), min(area[3], gh))))
            return one(g) if g.ndim == 2 else np.stack([one(np.ascontiguousarray(g[..., c])) for c in range(3)], 2)
        paper = read(tone.paper)
        keep, dark = read(tone.keep), read(tone.dark)
        real = src[top:low].astype("float32") / 255
        q = np.minimum(real / (_light(paper) if gray else paper), 1.2)
        light = (lambda a: a) if gray else _light
        soft = _box(np.minimum(q, 1), 1)
        ink = np.maximum(_ink(light(soft), faint * np.maximum(1, bright / np.maximum(_light(paper), .05)), dark, wide, stain), np.clip((.92 - np.minimum(light(soft), light(q) + .03)) / .02, 0, 1))  # The inside of a thick stroke or filled rectangle is compared with the paper color, not its immediate surroundings
        black = np.minimum(dark * .9, cap)
        c = (lambda f: f) if gray else (lambda f: f[..., None])
        x = np.clip((q - c(black)) / c(white - black), 0, 1)
        x = x * (1 - bend + bend * np.sqrt(x)) if bend < 1 else x * x
        q = np.minimum(q, 1)
        x = np.minimum(x, (1 - (1 - q) * more).clip(0))
        if not gray:
            t = np.clip((soft.max(2) - soft.min(2) - .07) / .07, 0, 1)[..., None]  # Stamps, highlighter, colored ballpoint
            x += (q ** deep - x) * t
            ink = np.maximum(ink, t[..., 0])
        x += (q - x) * c(np.clip(keep, 0, 1))
        x *= c(np.minimum(light(real) / np.maximum(light(x), 1e-3), 1))
        x = 1 - (1 - x) * c(np.maximum(ink, np.clip(keep * 3, 0, 1) * np.clip((.985 - light(soft)) / .02, 0, 1)))
        out[top:low] = np.clip(x * 255 + .5, 0, 255).astype("uint8")
    return Image.fromarray(out)


# ---------- Images ----------
def _plain(d, x):
    """Whether the image's pixels may be changed. Black-and-white scans are already white, and an image with transparency is a stamp or text saved on its own."""
    return x and _key(d, x, "ImageMask")[1] != "true" and _key(d, x, "BitsPerComponent")[1] != "1" and all(_key(d, x, k)[0] == "null" for k in ("SMask", "Mask"))


def _open(d, x, most=0):
    """Image x. Shrunk if the long side is longer than most."""
    pm = fitz.Pixmap(d, x)
    if pm.alpha:
        pm = fitz.Pixmap(pm, 0)
    if pm.colorspace is None or pm.colorspace.name not in ("DeviceGray", "DeviceRGB"):
        pm = fitz.Pixmap(fitz.csRGB, pm)
    im = Image.frombytes("L" if pm.n == 1 else "RGB", (pm.width, pm.height), pm.samples)
    if most and max(im.size) > most:
        im.thumbnail((most, most), Image.BOX)
    return im


def _small(im):
    k = LONG / max(im.size)
    return im.resize([max(1, round(n * k)) for n in im.size], Image.BOX if k < 1 else Image.BILINEAR) if k < .95 else im


def _save(d, x, im):
    """Makes a new image from im, the corrected version of x. Saved as JPG of similar quality to the original so the file does not grow."""
    old, was = len(d.xref_stream_raw(x) or b""), ops._photo(d, x)
    hows = [{"quality": q} for q in (88, 80, 70, 55, 40)]
    if was:
        try:
            if Image.open(io.BytesIO(was)).mode == im.mode:
                hows.insert(0, ops._like(was, im))
        except (OSError, ValueError):
            pass
    best = None
    for how in hows:
        b = io.BytesIO()
        im.save(b, "JPEG", optimize=True, **how)
        best = min(best or b.getvalue(), b.getvalue(), key=len)
        if len(best) <= old * 1.15:
            break
    new = d.get_new_xref()
    d.update_object(new, f"<</Type/XObject/Subtype/Image/Width {im.width}/Height {im.height}/BitsPerComponent 8/ColorSpace/{'DeviceGray' if im.mode == 'L' else 'DeviceRGB'}>>")
    for k in ("OC", "Interpolate"):
        if _key(d, x, k)[0] != "null":
            d.xref_set_key(new, k, _key(d, x, k)[1])
    d.update_stream(new, best, new=True, compress=False)
    d.xref_set_key(new, "Filter", "/DCTDecode")
    return new


def _parts(page):
    """Scan images that make up the page {number: placement}. Empty if it is not a scanned page."""
    d = page.parent
    try:
        if covered(page) < .7 or not (ocr._only_scan(page) or covered(page) > .9 and (ocr.was_read(page) or ocr.needs(page))):  # On a page with text written in after scanning, the image covers almost everything
            return {}
        out = {}
        for i in page.get_image_info(xrefs=True):
            if _plain(d, i["xref"]):
                out.setdefault(i["xref"], fitz.Matrix(i["transform"]))
        return out
    except BAD:
        return {}


def _look(page, parts):
    """(rendering to read paper color from, {image number: matrix mapping image positions to positions in that rendering})"""
    if len(parts) == 1:
        x = next(iter(parts))
        return _small(_open(page.parent, x)), {x: fitz.Matrix(1, 1)}
    r = page.rect
    z = LONG / max(r.width, r.height)
    pm = page.get_pixmap(matrix=fitz.Matrix(z, z), colorspace=fitz.csRGB, alpha=False, annots=False)
    to = fitz.Matrix(1 / r.width, 1 / r.height)
    return Image.frombytes("RGB", (pm.width, pm.height), pm.samples), {x: m * page.rotation_matrix * to for x, m in parts.items()}


def _read(page, parts):
    im, at = _look(page, parts)
    t = Tone(im)
    return (t, at) if t.share and t.used and t.written(im) else (None, at)


def clean(data, pages, level="normal", step=lambda i, n: None, most=0):
    """Cleans the scan images of the chosen pages. Other pages that use the same image are unchanged. With most, images are shrunk to that size to work fast
    (preview). (content, changed pages)"""
    done, made = [], {}
    with engine.opened(data) as d:
        for k, n in enumerate(pages):
            step(k, len(pages))
            page = d[n]
            parts = _parts(page)
            if not parts:
                continue
            one = len(parts) == 1 and next(iter(parts))
            try:
                if not one or one not in made:
                    tone, at = _read(page, parts)
                    new = {x: _save(d, x, _whiten(_open(d, x, most), tone, at[x], level, step, .015 if ops._photo(d, x) else 0)) for x in parts} if tone else {}
                    if one:
                        made[one] = new
                new = made[one] if one else new
            except (*BAD, ValueError):  # Leave pages with unreadable images as they are
                continue
            if not new:
                continue
            if any([engine.swap_image(d, page, x, y) for x, y in new.items()]):
                done.append(n)
        if not done:
            return data, []
        page = None
        engine.own_resources(d)  # Keep the images from before the fix from staying in the file by way of the page's resource list
        return engine.dump(d), done


def recolor(data, items, pages):
    """items with the places covered or erased using the surrounding paper color changed to white. Otherwise yellow rectangles are left on the whitened paper."""
    out, tones = list(items), {}
    with engine.opened(data) as d:
        for k, i in enumerate(items):
            if not isinstance(i, Mask) or i.page not in pages or i.png:  # Places covered with an image are whitened along with it after flattening
                continue
            page = d[i.page]
            if i.page not in tones:
                parts = _parts(page)
                try:
                    tones[i.page] = (*_read(page, parts), parts) if parts else (None, {}, {})
                except (*BAD, ValueError):
                    tones[i.page] = None, {}, {}
            tone, at, parts = tones[i.page]
            if not tone:
                continue
            x = next(iter(parts))
            c = fitz.Point(i.x + i.w / 2, i.y + i.h / 2) * ~page.rotation_matrix * ~parts[x] * at[x]
            q = np.array(engine.rgb(i.color)) / tone.tone(tone.paper, np.array([c.x]), np.array([c.y]))[0]
            if q.max() - q.min() < .1 and _light(q) > .85:
                out[k] = dataclasses.replace(i, color="#ffffff")
    return out


def run(data, items, pages, level, straight, step=lambda i, n: None, most=0):
    """Cleans the chosen pages. Without level, only skew is corrected; with straight, skew is corrected too. Of the placed items, only those on pages that actually
    changed are flattened. (content, changed pages)"""
    ps = []
    with engine.opened(data) as d:
        for n in pages:
            step(0, 0)
            if level and _parts(d[n]) or straight and ocr.scanned(d[n]):
                ps.append(n)
    while ps:
        mine = [i for i in items if i.page in ps]
        out = engine.render(data, recolor(data, mine, set(ps)) if level else mine, draft=bool(most))
        step(0, 0)
        done = set()
        if level:
            out, got = clean(out, ps, level, step, most)
            done.update(got)
        if straight:
            out, got = ocr.straighten(out, ps, step)
            done.update(got)
        idle = {i.page for i in mine} - done
        if done and not idle:
            return out, sorted(done)
        if not done:
            break
        ps = [n for n in ps if n not in idle]  # Items on unchanged pages were flattened too, so redo without those pages
    return data, []
