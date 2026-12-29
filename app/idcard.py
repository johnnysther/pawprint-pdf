"""Copies of identity cards at their true size: finds the card in a photo, straightens it, covers what must not be seen and lays the cards out on the page.
Photos stay in memory only. Nothing in this file writes to disk. Loaded only when the form is drawn or a photo is chosen."""
import io
import math
import re
from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps

from .engine import EditError

MM = 72 / 25.4
DPI = 300
RADIUS = 3.18  # Rounded corners of a card by ISO/IEC 7810
MOST = 4000  # Longest side of a photo that is kept
NUMBERED = ("주민등록증", "운전면허증", "외국인등록증")  # Cards with a resident or alien registration number on the front
# Where the last seven digits usually are, as parts of the width and height. Used until the number itself is found
USUAL = {"주민등록증": (.27, .36, .53, .49), "운전면허증": (.58, .38, .82, .49), "외국인등록증": (.5, .16, .76, .28)}


@dataclass
class Card:
    """One side of a card. quad holds the corners in the photo, clockwise from the top left as seen, and the covers are parts of the straightened card."""
    photo: Image.Image
    quad: list
    found: bool = True
    number: tuple | None = None  # Place of the last seven digits, once found or moved by hand
    covers: list = field(default_factory=list)
    sought: bool = False  # Whether the number was looked for
    baked: dict = field(default_factory=dict, repr=False, compare=False)


@dataclass
class Person:
    front: Card | None = None
    back: Card | None = None


# ---------- photo ----------
def opened(src, page=0):
    """(photo, number of pages) of a picture file, a PDF or a PIL image."""
    from .convert import picture, unread
    pages = 1
    try:
        if isinstance(src, Image.Image):
            im = src
        elif str(src).lower().endswith(".pdf"):
            from . import engine
            from .ocr import page_image
            with open(src, "rb") as f, engine.fitz.open("pdf", f.read()) as d:
                if d.needs_pass:
                    raise EditError("암호로 보호된 PDF입니다. 암호를 해제한 뒤 다시 불러오세요.")
                pages = len(d)
                im = page_image(d[min(page, pages - 1)], DPI)[0]
        else:
            im = picture(src)
        im.load()
        if im.mode.startswith(("I", "F")):  # Gray in 16 bits would turn all white
            a = np.asarray(im).astype("float32")
            im = Image.fromarray(np.clip(a / (257 if a.max(initial=0) > 255 else 1), 0, 255).astype("uint8"))
        im = ImageOps.exif_transpose(im)
        if "A" in im.getbands() or "transparency" in im.info:  # Clear parts become paper
            im = im.convert("RGBA")
            im = Image.alpha_composite(Image.new("RGBA", im.size, "white"), im)
        im = im.convert("RGB")
    except EditError:
        raise
    except Exception as e:
        if isinstance(src, Image.Image):
            raise EditError("이미지를 읽지 못했습니다.") from e
        raise unread(src, e) from e
    if min(im.size) < 40:
        raise EditError("이미지가 너무 작습니다. 해상도가 더 높은 이미지를 불러오세요.")
    im.thumbnail((MOST, MOST), Image.Resampling.LANCZOS)
    im.info = {}  # Where and when the photo was taken is not needed
    return im, pages


# ---------- finding the card ----------
def _hull(ps):
    ps = sorted(set(map(tuple, ps)))
    def half(ps):
        out = []
        for p in ps:
            while len(out) > 1 and (out[-1][0] - out[-2][0]) * (p[1] - out[-2][1]) - (out[-1][1] - out[-2][1]) * (p[0] - out[-2][0]) <= 0:
                out.pop()
            out.append(p)
        return out[:-1]
    return half(ps) + half(ps[::-1])


def _cross(p, d, q, e):
    """Where the line through p along d meets the line through q along e."""
    k = d[0] * e[1] - d[1] * e[0]
    if abs(k) < 1e-9:
        return None
    t = ((q[0] - p[0]) * e[1] - (q[1] - p[1]) * e[0]) / k
    return p[0] + t * d[0], p[1] + t * d[1]


def area(ps):
    return abs(sum(a[0] * b[1] - a[1] * b[0] for a, b in zip(ps, ps[1:] + ps[:1]))) / 2


def _four(ps):
    """Four corners around an outline: sides are dropped one by one, each time the one whose neighbours meet with the least added area. Rounded corners become sharp."""
    ps = _hull(ps)
    while len(ps) > 4:
        best = None
        for i in range(len(ps)):
            a, b, c, d = (ps[(i + k) % len(ps)] for k in range(4))
            x = _cross(a, (b[0] - a[0], b[1] - a[1]), d, (c[0] - d[0], c[1] - d[1]))
            if x is None or (x[0] - b[0]) * (b[0] - a[0]) + (x[1] - b[1]) * (b[1] - a[1]) < -1e-9:
                continue
            more = area([b, x, c])
            if best is None or more < best[0]:
                best = more, i, x
        if best is None:
            return None
        _, i, x = best
        j, k = (i + 1) % len(ps), (i + 2) % len(ps)
        ps[j] = x
        ps.pop(k)
    return ps if len(ps) == 4 else None


def _ground(a):
    """How far the color of each pixel is from the table, whose color is read along the edges of the photo and may change slowly across it."""
    h, w = a.shape[:2]
    y, x = np.mgrid[0:h, 0:w].astype("float32") / max(h, w)
    n, ring = max(2, min(h, w) // 40), np.ones((h, w), bool)
    ring[n:-n, n:-n] = False
    base = np.stack([np.ones_like(x), x, y, x * y, x * x, y * y], -1)
    A, B, on = base[ring], a[ring], np.ones(ring.sum(), bool)
    for _ in range(6):  # A card or hand reaching the edge is left out
        k = np.linalg.lstsq(A[on], B[on], rcond=None)[0]
        off = np.linalg.norm(A @ k - B, axis=1)
        on = off <= max(np.median(off) * 2.5, 4)
    return np.linalg.norm(base @ k - a, axis=2), float(np.median(off[on]))


def _split(v):
    """Value that best separates the two groups in v."""
    n, at = np.histogram(v, 128)
    at, n = (at[1:] + at[:-1]) / 2, n.astype("float64")
    w, m = np.cumsum(n), np.cumsum(n * at)
    with np.errstate(divide="ignore", invalid="ignore"):
        s = (m[-1] * w / w[-1] - m) ** 2 / (w * (w[-1] - w))
    return float(at[np.nanargmax(np.where(np.isfinite(s), s, -1))])


def _blobs(on):
    """The large connected parts of a mask with their holes filled."""
    from .cleanscan import _flood, _near
    on = _near(on)
    rim = np.zeros_like(on)
    rim[[0, -1]] = rim[:, [0, -1]] = True
    on = ~_flood(rim, ~on) & ~_near(~on & _flood(rim, ~on), 2)  # Thin threads such as cables and grain fall away
    out = []
    for _ in range(12):
        if np.count_nonzero(on) < on.size * .04:
            break
        seed = np.zeros_like(on)
        seed.ravel()[np.flatnonzero(on)[len(np.flatnonzero(on)) // 2]] = True
        one = _flood(seed, on)
        on = on & ~one
        if np.count_nonzero(one) > on.size * .04:
            out.append(_near(one, 1))
    return out


def _sides(a, quad, reach, n=48):
    """The quad moved onto the edges near its sides, and how clearly each side is an edge. reach is how far to look on either side, in pixels."""
    h, w = a.shape[:2]
    lines, clear = [], []
    c = np.mean(quad, 0)
    s = np.linspace(-reach, reach, 2 * int(math.ceil(reach / .5)) + 1)
    for i in range(4):
        p, q = np.array(quad[i]), np.array(quad[(i + 1) % 4])
        d = (q - p) / max(np.linalg.norm(q - p), 1e-6)
        out = np.array([d[1], -d[0]])
        out = out if out @ (p - c) > 0 else -out
        t = np.linspace(.12, .88, n)
        at = (p + t[:, None] * (q - p))[:, None] + s[None, :, None] * out - .5
        x, y = np.clip(at[..., 0], 0, w - 1.001), np.clip(at[..., 1], 0, h - 1.001)
        x0, y0 = x.astype(int), y.astype(int)
        fx, fy = (x - x0)[..., None], (y - y0)[..., None]
        v = (a[y0, x0] * (1 - fx) + a[y0, x0 + 1] * fx) * (1 - fy) + (a[y0 + 1, x0] * (1 - fx) + a[y0 + 1, x0 + 1] * fx) * fy
        g = np.zeros(v.shape[:2], "float32")
        g[:, 2:-2] = np.linalg.norm(v[:, 4:] + v[:, 3:-1] - v[:, 1:-3] - v[:, :-4], axis=2) / 2
        g[(at[..., 0] < 0) | (at[..., 0] > w - 1) | (at[..., 1] < 0) | (at[..., 1] > h - 1)] = 0
        cap = np.minimum(g, max(6., float(np.percentile(g.max(1), 60))))  # One bright reflection must not decide the side
        m, step = len(s), max(1, len(s) // 60)
        ends = np.arange(0, m, step)
        k = np.rint(ends[:, None, None] * (1 - t) + ends[None, :, None] * t).astype(int)
        sums = cap[np.arange(n), k].mean(-1)
        good = sums >= sums.max() * .72  # Of nearly equal edges take the outermost one: frames printed on the card lie inside
        mid = (ends[:, None] + ends[None, :]) / 2
        peak = good & (sums >= np.pad(sums, 1, mode="edge")[2:, 2:] - 1e-6) & (sums >= np.pad(sums, 1, mode="edge")[:-2, :-2] - 1e-6)
        i0, i1 = np.unravel_index(np.argmax(np.where(peak if peak.any() else good, mid + sums / max(sums.max(), 1e-6), -1)), sums.shape)
        line = ends[i0] * (1 - t) + ends[i1] * t
        near = max(3, step + 2)
        js = np.clip(np.rint(line).astype(int)[:, None] + np.arange(-near, near + 1), 0, m - 1)
        gs = g[np.arange(n)[:, None], js] ** 2 + 1e-6
        top = (gs * s[js]).sum(1) / gs.sum(1)
        ok = np.ones(n, bool)
        for _ in range(4):
            f = np.polyfit(t[ok], top[ok], 1, w=np.sqrt(cap[np.arange(n), np.rint(line).astype(int)][ok] + .1))
            off = abs(np.polyval(f, t) - top)
            ok = off <= max(np.median(off) * 2, .3)
        a0, a1 = p + np.polyval(f, 0) * out, q + np.polyval(f, 1) * out
        lines.append((a0, a1 - a0))
        clear.append(float((g[np.arange(n)[:, None], js].max(1) > 7).mean()))
    got = [_cross(*lines[i - 1], *lines[i]) for i in range(4)]
    return (None if any(x is None for x in got) else [tuple(map(float, x)) for x in got]), clear


def _sound(q, w, h):
    """Whether four corners could be a card seen in a photo."""
    if not q or area(q) < w * h * .04 or any(not (-.08 * w < x < 1.08 * w and -.08 * h < y < 1.08 * h) for x, y in q):
        return False
    turns = [(b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]) for a, b, c in zip(q, q[1:] + q[:1], q[2:] + q[:2])]
    side = [math.dist(a, b) for a, b in zip(q, q[1:] + q[:1])]
    return (min(turns) > 0 or max(turns) < 0) and min(side[0], side[2]) > .5 * max(side[0], side[2]) and min(side[1], side[3]) > .5 * max(side[1], side[3])


def upright(q):
    """Corners clockwise from the top left."""
    c = np.mean(q, 0)
    q = sorted(q, key=lambda p: math.atan2(p[1] - c[1], p[0] - c[0]))
    k = min(range(4), key=lambda i: abs(math.atan2(q[(i + 1) % 4][1] - q[i][1] + q[(i + 2) % 4][1] - q[(i + 3) % 4][1], q[(i + 1) % 4][0] - q[i][0] + q[(i + 2) % 4][0] - q[(i + 3) % 4][0])))
    return [tuple(map(float, p)) for p in q[k:] + q[:k]]


def _bent(q, ratio):
    """How far the shape of the four corners is from that of the card."""
    a, b = math.dist(q[0], q[1]) + math.dist(q[2], q[3]), math.dist(q[1], q[2]) + math.dist(q[3], q[0])
    return abs(math.log(max(a, b) / max(min(a, b), 1e-6) / max(ratio, 1 / ratio)))


def find(im, ratio=85.6 / 54):
    """(corners, whether a card was found). On a scanned page or PDF that holds a photo of the card, what is found first is the photo, so its inside is looked at too."""
    q, found = _find(im, ratio)
    (x0, y0), (x1, y1) = np.min(q, 0), np.max(q, 0)
    square = max(abs(q[a][k] - q[b][k]) for a, b, k in ((0, 3, 0), (1, 2, 0), (0, 1, 1), (2, 3, 1))) < .02 * max(x1 - x0, y1 - y0)
    if found and square and _bent(q, ratio) > .1:
        edge = .015 * min(x1 - x0, y1 - y0)
        box = [round(v) for v in (max(0, x0 + edge), max(0, y0 + edge), min(im.width, x1 - edge), min(im.height, y1 - edge))]
        if min(box[2] - box[0], box[3] - box[1]) >= 40:
            p, ok = _find(im.crop(box), ratio)
            if ok and _bent(p, ratio) < .08 and area(p) > .15 * area(q):
                return [(x + box[0], y + box[1]) for x, y in p], True
    return q, found


def _find(im, ratio):
    """(corners, whether a card was found). Without one, a frame of the card's shape in the middle of the photo to drag into place."""
    from .cleanscan import _box
    w, h = im.size
    k = 320 / max(w, h)
    small = im.resize((max(8, round(w * k)), max(8, round(h * k))), Image.Resampling.BOX).filter(ImageFilter.GaussianBlur(.8))
    a = np.asarray(small).astype("float32")
    far, noise = _ground(a)
    masks = [far > t for t in dict.fromkeys((_split(far), _split(np.minimum(far, np.percentile(far, 80))), max(noise * 4, 10), max(noise * 7, 20), max(noise * 2.5, 6)))]
    gy, gx = np.gradient(a, axis=(0, 1))
    g = np.sqrt((gx ** 2 + gy ** 2).sum(2))
    masks += [g > max(float(np.percentile(g, p)), 2) for p in (75, 85, 92)]
    z = min(1, 1500 / max(w, h))
    mid = np.asarray(im.resize((round(w * z), round(h * z)), Image.Resampling.BOX) if z < 1 else im).astype("float32")
    mid = np.asarray(Image.fromarray(mid.astype("uint8")).filter(ImageFilter.GaussianBlur(.7))).astype("float32")
    H, W = mid.shape[:2]
    best, seen = None, []
    for m in masks:
        for one in _blobs(m):
            edge = one & ~(np.pad(one, 1)[2:, 1:-1] & np.pad(one, 1)[:-2, 1:-1] & np.pad(one, 1)[1:-1, 2:] & np.pad(one, 1)[1:-1, :-2])
            y, x = np.nonzero(edge)
            q = _four(np.stack([x + .5, y + .5], 1).tolist())
            if not _sound(q, *small.size) or area(q) > small.width * small.height * .985:
                continue
            fit = min(1, np.count_nonzero(one) / area(q))
            q = [(px * W / small.width, py * H / small.height) for px, py in upright(q)]
            if fit < .7 or any(max(math.dist(*x) for x in zip(q, s)) < W * .008 for s in seen):
                continue
            seen.append(q)
            size = min(math.dist(q[0], q[1]), math.dist(q[1], q[2]))
            for reach in (.06, .02):
                new, clear = _sides(mid, q, max(4, size * reach))
                if not _sound(new, W, H):
                    break
                q = new
            else:
                long, short = sorted(((math.dist(q[0], q[1]) + math.dist(q[2], q[3])) / 2, (math.dist(q[1], q[2]) + math.dist(q[3], q[0])) / 2), reverse=True)
                shape = math.exp(-(math.log(long / short / max(ratio, 1 / ratio)) / .35) ** 2)
                score = min(clear) * .5 + sum(clear) / 8 + fit * .5 + shape * .8 + .3 * min(1, area(q) / (W * H) / .3)
                if min(clear) > .45 and shape > .12 and (best is None or score > best[0]):
                    best = score, q
    if best:
        return upright([(x * w / W, y * h / H) for x, y in best[1]]), True
    long = min(.8 * w, .8 * h * ratio)
    x, y = (w - long) / 2, (h - long / ratio) / 2
    return [(x, y), (x + long, y), (x + long, y + long / ratio), (x, y + long / ratio)], False


# ---------- straightening ----------
def _way(quad, w, h):
    """Numbers that carry a point of a w x h picture to the photo."""
    A, B = [], []
    for (u, v), (x, y) in zip(((0, 0), (w, 0), (w, h), (0, h)), quad):
        A += [[u, v, 1, 0, 0, 0, -u * x, -v * x], [0, 0, 0, u, v, 1, -u * y, -v * y]]
        B += [x, y]
    try:
        return np.linalg.solve(np.array(A, "float64"), np.array(B, "float64")).tolist()
    except np.linalg.LinAlgError:
        raise EditError("신분증의 네 모서리를 확인하세요.") from None


def lies(card):
    """Whether the card is wider than high in the photo as it is turned now."""
    a, b, c, d = card.quad
    return math.dist(a, b) + math.dist(c, d) >= math.dist(b, c) + math.dist(d, a)


def frame(card, size):
    """Width and height in mm of the card on paper. A card standing upright in the photo stands on paper too."""
    long, short = max(size), min(size)
    return (long, short) if lies(card) else (short, long)


def flat(card, size, dpi=DPI):
    """The card straightened to its true size, nothing covered yet."""
    w, h = (max(2, round(x / 25.4 * dpi)) for x in frame(card, size))
    q = card.quad
    k = min(4, max(1, math.ceil(max(math.dist(q[0], q[1]), math.dist(q[2], q[3])) / w - .2)))  # Large photos are read finely first so small print stays clean
    im = card.photo.transform((w * k, h * k), Image.Transform.PERSPECTIVE, _way(q, w * k, h * k), Image.Resampling.BICUBIC, fillcolor="white")
    return im.resize((w, h), Image.Resampling.BOX) if k > 1 else im


def turn(card, times=1):
    """Turn the photo clockwise by 90 degrees. The corners and the covers turn along."""
    round_ = lambda r: (1 - r[3], r[0], 1 - r[1], r[2])
    for _ in range(times % 4):
        h = card.photo.height
        card.photo = card.photo.transpose(Image.Transpose.ROTATE_270)
        a, b, c, d = [(h - y, x) for x, y in card.quad]
        card.quad = [d, a, b, c]
        card.number, card.covers = card.number and round_(card.number), [round_(r) for r in card.covers]
    card.baked.clear()


def follow(card, was):
    """After the corners were moved, puts the covers back over what they covered in the photo. was is (corners, number, covers) from before."""
    quad, number, covers = was
    A, B = (np.array([*_way(q, 1, 1), 1]).reshape(3, 3) for q in (quad, card.quad))
    try:
        M = np.linalg.solve(B, A)
    except np.linalg.LinAlgError:
        return

    def moved(r):
        p = M @ np.array([(x, y, 1) for x, y in ((r[0], r[1]), (r[2], r[1]), (r[2], r[3]), (r[0], r[3]))]).T
        if abs(p[2]).min() < 1e-9:
            return r
        x, y = np.clip(p[:2] / p[2], 0, 1)
        return float(x.min()), float(y.min()), float(x.max()), float(y.max())
    if number:
        r = moved(number)
        card.number = r if r[2] - r[0] > .02 and r[3] - r[1] > .02 else None  # Off the card: back to the usual place
    card.covers = [moved(r) for r in covers]


# ---------- look ----------
def even(im):
    """Takes out a shadow that changes slowly across the card. Print and photos on the card keep their tones."""
    a = np.asarray(im).astype("float32")
    n = max(8, min(im.size) // 24)
    h, w = a.shape[0] // n, a.shape[1] // n
    if min(h, w) < 4:
        return im
    cell = np.percentile(a[:h * n, :w * n].reshape(h, n, w, n, 3).mean(4).swapaxes(1, 2).reshape(h, w, -1), 85, axis=2)
    y, x = np.mgrid[0:h, 0:w].astype("float32") + .5
    base = lambda x, y: np.stack([np.ones_like(x), x, y, x * y, x * x, y * y], -1)
    A, B, on = base(x / w, y / h).reshape(-1, 6), cell.ravel(), np.ones(h * w, bool)
    for _ in range(8):  # Dark print, the portrait and the like are not the ground of the card
        k = np.linalg.lstsq(A[on], B[on], rcond=None)[0]
        off = B - A @ k
        on = (off > -max(6, np.std(off[on]))) & (off < max(12, 2.5 * np.std(off[on])))
        if on.sum() < max(12, on.size * .2):
            return im
    yy, xx = np.mgrid[0:a.shape[0], 0:a.shape[1]].astype("float32")
    light = base((xx + .5) / (w * n), (yy + .5) / (h * n)) @ k
    top = float(np.percentile(light, 98))
    if top < 40:
        return im
    top = max(top, min(240, top * 1.35))  # A card photographed in a dim room is lifted a little too
    return Image.fromarray(np.clip(a * np.clip(top / np.maximum(light, 1), 1, 2.6)[..., None], 0, 255).astype("uint8"))


def toned(im, look):
    if look == "회색조":
        return im.convert("L").convert("RGB")
    if look == "흑백":
        from .cleanscan import _box
        g = np.asarray(im.convert("L")).astype("float32")
        near = _box(g[..., None], max(8, min(im.size) // 14))[..., 0]
        return Image.fromarray(np.where((g < near * .86) | (g < 50), 0, 255).astype("uint8")).convert("RGB")
    return im


def rounded(size):
    """Whether something of this size is a card with rounded corners."""
    return max(size) <= 130


def bake(card, size, look="컬러", clean=True, number=None, dpi=DPI):
    """The card as it is printed. Covered parts are painted over in the picture itself, so nothing of them is left. number is the place of the digits to cover."""
    rects = ([number] if number else []) + list(card.covers)
    key = tuple(card.quad), size, look, clean, tuple(rects), dpi
    if key not in card.baked:
        im = flat(card, size, dpi)
        w, h = im.size
        boxes = [(max(0, math.floor(x0 * w)), max(0, math.floor(y0 * h)), min(w, math.ceil(x1 * w)), min(h, math.ceil(y1 * h))) for x0, y0, x1, y1 in rects]
        im = toned(even(im) if clean else im, look)
        d = ImageDraw.Draw(im)
        for x0, y0, x1, y1 in boxes:
            if x1 > x0 and y1 > y0:
                d.rectangle((x0, y0, x1 - 1, y1 - 1), fill=(40, 40, 40))
        if rounded(size):
            mask = Image.new("L", (w * 2, h * 2), 0)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, w * 2 - 1, h * 2 - 1), RADIUS / 25.4 * dpi * 2, fill=255)
            im = Image.composite(im, Image.new("RGB", (w, h), "white"), mask.resize((w, h), Image.Resampling.BOX))
        card.baked.clear()
        card.baked[key] = im
    return card.baked[key]


# ---------- registration number ----------
_DIGITS = re.compile(r"\d{6}\D{0,3}[\d*]{7}")


def _read(im):
    """Place of the last seven digits of the registration number, as parts of the picture, or None."""
    from . import ocr
    lines, lean = ocr.read(im)
    if abs(lean) > 3:
        return None
    for line in lines:
        text, at = "", []
        for word, x0, y0, x1, y1 in line:
            word = word.replace("O", "0").replace("o", "0").replace("l", "1").replace("I", "1")
            at += [(x0 + (x1 - x0) * k / len(word), y0, x0 + (x1 - x0) * (k + 1) / len(word), y1) for k in range(len(word))]
            text += word
        if m := _DIGITS.search(text):
            last = at[m.end() - 7:m.end()]
            x0, y0, x1, y1 = last[0][0], min(p[1] for p in last), last[-1][2], max(p[3] for p in last)
            one, high = (x1 - x0) / 7, y1 - y0
            return (max(0, x0 - one * .45) / im.width, max(0, y0 - high * .25) / im.height, min(im.width, x1 + one * .6) / im.width, min(im.height, y1 + high * .25) / im.height)
    return None


def seek_number(card, size):
    """Finds the registration number in the straightened card and remembers its place. Turns the card over if it was photographed upside down. Whether it was found."""
    card.sought = True
    try:
        for times in (0, 2):
            one = Card(card.photo, card.quad)
            turn(one, times)
            if at := _read(flat(one, size, 400)):
                if times:
                    turn(card, times)
                card.number = at
                return True
    except (EditError, OSError, ImportError):  # Text recognition is not installed. The usual place is covered and can be moved
        pass
    return False


def seek_way(card, size):
    """Turns a card over if its text reads better that way."""
    from . import ocr
    try:
        seen = []
        for times in (0, 2):
            one = Card(card.photo, card.quad)
            turn(one, times)
            seen.append(len(re.findall(r"[가-힣0-9]", "".join(w[0] for line in ocr.read(flat(one, size))[0] for w in line))))
        if seen[1] > seen[0] * 1.5 + 1:
            turn(card, 2)
    except (EditError, OSError, ImportError):  # Text recognition is not installed. The card can be turned by hand
        pass


def kind_of(v):
    return next((k for k in NUMBERED if (v.get("크기") or "").startswith(k)), None)


def number_at(card, v):
    """What to cover of the number on the front of this card, or None if nothing is."""
    kind = kind_of(v)
    if not kind or v.get("번호 가리기") == "가리지 않기":
        return None
    return card.number or USUAL[kind]


def printed(card, v, size, front):
    return bake(card, size, v.get("색상") or "컬러", v.get("그림자 보정") != "보정 안 함", number_at(card, v) if front else None)


# ---------- layout ----------
GAP = 10


def places(sizes, side=False, W=210, room=(20, 232)):
    """[(page, x, y)] in mm for the cards of one person: one below the other like a photocopy, or next to each other. What does not fit goes on a page of its own."""
    top, low = room
    wide, high = sum(w for w, _ in sizes) + GAP * (len(sizes) - 1), sum(h for _, h in sizes) + GAP * (len(sizes) - 1)
    if any(w > W - 10 or h > low - top for w, h in sizes):
        raise EditError("A4 용지에 들어가지 않는 크기입니다. 가로와 세로를 줄여서 입력하세요.")
    if side and wide <= W - 10:
        y, x, out = max(top, 45), (W - wide) / 2, []
        most = max(h for _, h in sizes)
        y = min(y, low - most)
        for w, h in sizes:
            out.append((0, x, y + (most - h) / 2))
            x += w + GAP
        return out
    if high <= low - top:
        y, out = top + min(25, (low - top - high) / 2), []
        for w, h in sizes:
            out.append((0, (W - w) / 2, y))
            y += h + GAP
        return out
    return [(n, (W - w) / 2, top + min(25, (low - top - h) / 2)) for n, (w, h) in enumerate(sizes)]


def png(im, dpi=DPI):
    buf = io.BytesIO()
    im.save(buf, "PNG", dpi=(dpi, dpi))
    return buf.getvalue()


def _bytes(im):
    """A photographed card is kept as a fine JPEG, black and white as PNG."""
    buf = io.BytesIO()
    if im.getcolors(4):
        im.convert("1", dither=Image.Dither.NONE).save(buf, "PNG", dpi=(DPI, DPI))
    else:
        im.save(buf, "JPEG", quality=93, subsampling=0, dpi=(DPI, DPI))
    return buf.getvalue()


def draw(m):
    """Puts every person on a page of their own."""
    from .pieces import size
    v = m.v
    people = [p for p in v.get("_신분증") or [] if p.front or p.back]
    base = size(m.form, v)
    side = v.get("배치") == "좌우로 배치"
    for n, p in enumerate(people or [None]):
        if n:
            m.new()
        cards = [(c, front) for c, front in ((p.front, True), (p.back, False)) if c] if p else [(None, True), (None, False)]
        if not p and max(base) > 130:  # An empty form for a passport or bankbook has one frame
            cards = cards[:1]
        sizes = [frame(c, base) if c else base for c, _ in cards]
        at = places(sizes, side)
        for k, ((c, front), (page, x, y), (w, h)) in enumerate(zip(cards, at, sizes)):
            if k and page != at[k - 1][0]:
                foot(m)
                m.new()
            r = [q * MM for q in (x, y, x + w, y + h)]
            if c:
                m.page.insert_image(r, stream=_bytes(printed(c, v, base, front)), keep_proportion=False)
            round_ = RADIUS * MM / (min(w, h) * MM) if rounded(base) else None
            m.page.draw_rect(r, color=(.72, .72, .72), width=.4, radius=round_)
            if not c:
                m.cell(*r, m.w("앞면") if front else m.w("뒷면"), 11, False, "center")
        foot(m)


def foot(m):
    """Purpose, date, 'same as the original' and the signature under the cards."""
    m.y = 240 * MM
    if s := m.t("용도"):
        m.center(s, 13, True)
        m.y += 4
    if s := m.t("날짜"):
        m.center(s, 11.5)
        m.y += 4
    same, who = m.v.get("원본 확인") == "원본과 같음", m.t("확인자")
    if same:
        m.center(m.w("원본과 같음을 확인합니다."), 11.5)
    if same or who or m.stamp:  # A name or stamp that was entered is always printed
        tail = m.w("(서명 또는 인)")
        m.y += 18
        s = m.w("확인자") + "   " + (who or " " * 18)
        z = m.within(s, 12, m.W - 220)
        w, tw = m.width(s, z), m.width(tail, 10)
        x = (m.W - w - tw - 14) / 2
        m.put(x, m.y, s, z)
        m.put(x + w + 14, m.y + 1, tail, 10)
        m.put_stamp(x + w + 14 + tw / 2, m.y + 7)


def together(person, v, base):
    """All sides of one person in a single picture at true size, to paste into another program."""
    cards = [printed(c, v, base, front) for c, front in ((person.front, True), (person.back, False)) if c]
    gap = round(GAP / 25.4 * DPI)
    if v.get("배치") == "좌우로 배치":
        out = Image.new("RGB", (sum(c.width for c in cards) + gap * (len(cards) - 1), max(c.height for c in cards)), "white")
        x = 0
        for c in cards:
            out.paste(c, (x, (out.height - c.height) // 2))
            x += c.width + gap
        return out
    out = Image.new("RGB", (max(c.width for c in cards), sum(c.height for c in cards) + gap * (len(cards) - 1)), "white")
    y = 0
    for c in cards:
        out.paste(c, ((out.width - c.width) // 2, y))
        y += c.height + gap
    return out


# ---------- example ----------
def example(front=True, dpi=DPI):
    """A made-up card that cannot be taken for a real one."""
    import pymupdf as fitz
    from . import fonts
    w, h = 85.6 * MM, 54 * MM
    with fitz.open() as d:
        p = d.new_page(width=w, height=h)
        key, bold = fonts.by_menu("맑은 고딕"), fonts.by_menu("맑은 고딕", True)
        p.draw_rect(p.rect, fill=(.93, .96, .98), color=None)
        for k in range(9):
            p.draw_line((0, 14 + k * 17), (w, 4 + k * 17), color=(.84, .9, .95), width=.6)
        said = "신분증 견본홍길동900102-1234567서울시 중구 세종대로 12026. 12. 30.  가나다시장주소 변동 사항견 본"
        face = {b: fonts.small(set(said), *k) for b, k in ((False, key), (True, bold))}
        black, big = fitz.TextWriter(p.rect), fitz.TextWriter(p.rect)
        def put(x, y, s, z, b=False, to=black):
            to.append((x, y), s, face[b], z)
        if front:
            put(16, 26, "신분증 견본", 14, True)
            put(16, 56, "홍길동", 15, True)
            put(16, 76, "900102-1234567", 10.5)
            put(16, 98, "서울시 중구 세종대로 1", 8.5)
            put(60, 138, "2026. 12. 30.  가나다시장", 8)
            p.draw_rect((172, 34, 226, 104), color=(.6, .66, .72), fill=(.85, .89, .93), width=.6)
            p.draw_circle((199, 60), 12, color=None, fill=(.6, .66, .72))
            p.draw_sector((199, 104), (221, 104), 180, color=None, fill=(.6, .66, .72))
        else:
            put(16, 26, "주소 변동 사항", 10, True)
            for k in range(4):
                p.draw_line((16, 48 + k * 20), (w - 16, 48 + k * 20), color=(.6, .66, .72), width=.5)
        put(w / 2 - 50, h / 2 + 22, "견 본", 44, True, big)
        big.write_text(p, color=(.8, .2, .2), opacity=.35, morph=(fitz.Point(w / 2, h / 2), fitz.Matrix(18)))
        black.write_text(p, color=(.12, .14, .2))
        pm = p.get_pixmap(dpi=dpi, alpha=False)
        return Image.frombytes("RGB", (pm.width, pm.height), pm.samples)


def sample():
    def one(front):
        im = example(front)
        w, h = im.size
        return Card(im, [(0, 0), (w, 0), (w, h), (0, h)], number=(.222, .43, .405, .515) if front else None)
    return [Person(one(True), one(False))]
