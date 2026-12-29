"""Turn the text in a scanned page into editable text when saving as another format. Reads only what is visible in the picture of the page, never text laid
invisibly under it, because that text may be covered in the picture."""
import math
import statistics
from functools import lru_cache

import pymupdf as fitz
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from . import fonts, ocr
from .engine import opened
from .ops import _unseen
from .textedit import is_scan

FACE = "맑은 고딕"
FACES = (FACE, "바탕", "함초롬바탕", "함초롬돋움", "돋움", "굴림", "궁서", "HY견고딕", "HY헤드라인M", "HY견명조")  # Come with Windows or Hangul, so the file looks the same on other PCs
_THICK = {"HY견고딕", "HY헤드라인M", "HY견명조"}  # Heavy by themselves, so never made bold
_RARE = _THICK | {"궁서"}  # Taken only when they look clearly closer
_LEAST = .42  # How alike a word and its rewritten form must look. Signatures, stamps and misread pictures come out lower

_BULLETS = {"0", "O", "o", "ㅇ", "○", "°", "。"}


def _scanned(page):
    """Whether the page is a scan. One with plenty of real text is not, even over a background picture or with writing inside a figure."""
    if len(page.get_text().strip()) >= 200:
        return is_scan(page) and _unseen(page) and sum(len(s["chars"]) for s in page.get_texttrace() if s["type"] != 3) < 200 and not ocr.bare(page)
    return ocr.needs(page) or not ocr.bare(page) and is_scan(page) and _unseen(page)


def pages(data, step=lambda i, n: None):
    """Numbers of the scanned pages. Pages that were recognized but had no text are left out."""
    out = []
    with opened(data) as d:
        for p in d:
            step(p.number, len(d))
            if _scanned(p):
                out.append(p.number)
    return out


@lru_cache(256)
def _type(size, face, bold):
    path, idx = fonts.by_menu(face, bold)
    return ImageFont.truetype(path, size, index=idx % fonts.THICK)


@lru_cache(2000)
def _drawn(s, bold, face=FACE):
    """Text drawn large and cut to its ink. (array with ink as 1, top and bottom of the ink measured from the baseline in em)"""
    import numpy as np
    f = _type(64, face, bold)
    x0, y0, x1, y1 = f.getbbox(s, anchor="ls")
    if x1 - x0 < 1 or y1 - y0 < 1:
        return None
    im = Image.new("L", (int(x1 - x0) + 1, int(y1 - y0) + 1))
    ImageDraw.Draw(im).text((-x0, -y0), s, 255, f, anchor="ls")
    return np.asarray(im, "float32") / 255, y0 / 64, y1 / 64


def _alike(ink, form):
    """Correlation of two ink pictures after fitting them to the same small size."""
    import numpy as np
    wide = max(8, min(240, round(20 * ink.shape[1] / ink.shape[0])))
    a, b = (np.asarray(Image.fromarray((x * 255).astype("uint8")).resize((wide, 20), Image.BOX).resize((max(4, wide // 2), 10), Image.BILINEAR), "float32") for x in (ink, form))
    a, b = a - a.mean(), b - b.mean()
    size = math.sqrt(float((a * a).sum()) * float((b * b).sum()))
    return float((a * b).sum()) / size if size else 0


def _near(ink, form):
    """How alike two ink pictures look in the shape and weight of the strokes. Finer than _alike, to tell typefaces apart."""
    import numpy as np
    high = 28
    wide = max(8, min(high * 14, round(high * ink.shape[1] / ink.shape[0])))
    a, b = (np.asarray(Image.fromarray((x * 255).astype("uint8")).resize((wide, high), Image.BOX).filter(ImageFilter.GaussianBlur(1)), "float32") for x in (ink, form))
    heavy = abs(math.log(max(1, float(a.mean())) / max(1, float(b.mean()))))
    a, b = a - a.mean(), b - b.mean()
    size = math.sqrt(float((a * a).sum()) * float((b * b).sum()))
    return (float((a * b).sum()) / size if size else 0) - heavy * .15


def _dress(rows):
    """Choose the typeface that looks most like the original. Lines of nearly the same size that follow one another share one, so that a single short line does not stand
    out."""
    own = [f for f in FACES if f == FACE or f in fonts.names()]
    alike = lambda a, b: a["bold"] == b["bold"] and max(a["size"], b["size"]) < min(a["size"], b["size"]) * 1.08
    blocks = []
    for r in rows:
        words, r["like"] = sorted(r["words"], key=lambda w: -min(len(w["s"]), 8))[:5], {}
        n = sum(len(w["s"]) for w in words)
        for f in own:
            forms = [_drawn(w["s"], r["bold"], f) for w in words]
            fit = all(forms) and not any(fonts.missing(w["s"], *fonts.by_menu(f, r["bold"])) for w in words)
            r["like"][f] = sum(_near(w["soft"], x[0]) * len(w["s"]) for w, x in zip(words, forms)) - .09 * n * (f in _RARE) if fit else -n  # Blurred scans look heavier than they are
        if blocks and alike(blocks[-1][-1], r):
            blocks[-1].append(r)
        else:
            blocks.append([r])
    for block in blocks:
        face = max(own, key=lambda f: sum(r["like"][f] for r in block))
        for r in block:
            r["face"], bold = face, r["bold"]
            for w in r["words"]:
                if form := _drawn(w["s"], bold, face):
                    w["size"] = w["soft"].shape[0] / (form[2] - form[1])
                    w["base"] = w["foot"] - form[2] * w["size"]
    for r in rows:
        r["bold"] = r["bold"] and r["face"] not in _THICK
        r["size"], r["base"] = (statistics.median([w[k] for w in r["words"] for _ in w["s"]]) for k in ("size", "base"))


def _look(a, rules, box):
    """Paper color, text color and ink of one word. None on a photo or pattern. a is the page in color and rules marks the long lines of tables."""
    import numpy as np
    x0, y0, x1, y1 = box
    h = y1 - y0
    m = max(2, round(h * .14))
    X0, Y0, X1, Y1 = max(0, x0 - m), max(0, y0 - m), min(a.shape[1], x1 + m), min(a.shape[0], y1 + m)
    part, line = a[Y0:Y1, X0:X1].astype("int16"), rules[Y0:Y1, X0:X1]
    free = part[~line]
    if len(free) < 20:
        return None
    light = free.sum(1)
    dark, bright = np.percentile(light, (3, 97))
    if bright - dark < 60:  # nothing stands out from the paper
        return None
    paper = np.median(free[light > (dark + bright) / 2] if np.median(light) > (dark + bright) / 2 else free[light < (dark + bright) / 2], 0)
    off = np.abs(part - paper).max(2)
    ink = (off > 60) & ~line
    if ink.mean() < .015 or ink.mean() > .62:
        return None
    calm = part[(off <= 60) & ~line]
    if len(calm) < 20 or calm.std(0).max() > 22:  # a photo or pattern lies behind the word
        return None
    far = off[ink]
    color = np.median(part[ink][far >= np.percentile(far, 60)], 0)
    if color.max() - color.min() < 45:  # Keep a colored stamp printed over dark text
        ink &= part.max(2) - part.min(2) < 70
    if not ink.any():
        return None
    return paper, color, ink, (X0, Y0), np.clip(off / max(1, np.percentile(far, 80)), 0, 1)


def _wipe(a, paper, ink, at):
    """Paint the ink of one word with the paper color, together with its soft edges."""
    import numpy as np
    x, y = at
    wide = np.pad(ink, 2)
    grown = np.zeros_like(wide)
    for dy in (-2, -1, 0, 1, 2):
        for dx in (-2, -1, 0, 1, 2):
            grown |= np.roll(wide, (dy, dx), (0, 1))
    part = a[y:y + ink.shape[0], x:x + ink.shape[1]]
    grown = grown[2:-2, 2:-2] & (np.abs(part.astype("int16") - paper).max(2) > 8)
    return part, grown


def _rules(im):
    """Where the long lines of tables are, with their soft edges."""
    import numpy as np
    gray, out = np.asarray(im.convert("L")), np.asarray(ocr.without_lines(im).convert("L"))
    on = np.pad((out == 255) & (gray < 150), 2)
    grown = on.copy()
    for k in (-2, -1, 1, 2):
        grown |= np.roll(on, k, 0) | np.roll(on, k, 1)
    return grown[2:-2, 2:-2]


def _word(a, rules, s, box):
    """One word that can be rewritten: text, ink rectangle, em size, baseline, bold, color, what to wipe, and how alike it looks to the text that was read. None if it
    cannot be separated from the paper."""
    import numpy as np
    got = _look(a, rules, box)
    if not got or not any(c.isalnum() for c in s):
        return None
    paper, color, ink, at, soft = got
    ys, xs = np.where(ink.any(1))[0], np.where(ink.any(0))[0]
    cut = ink[ys[0]:ys[-1] + 1, xs[0]:xs[-1] + 1]
    forms = [_drawn(s, b) for b in (False, True)]
    if not all(forms) or cut.shape[0] < 5 or cut.shape[1] < 3:
        return None
    same = max(_alike(cut, f[0]) for f in forms)
    top, low = forms[0][1:]
    size = cut.shape[0] / (low - top)
    wide = fonts.width(s, *fonts.by_menu(FACE)) * size
    if not .55 < cut.shape[1] / wide < 1.9:
        return None
    thin, thick = (float(f[0].mean()) for f in forms)
    soft = soft[ys[0]:ys[-1] + 1, xs[0]:xs[-1] + 1].astype("float32")
    weight = float(soft.mean())
    return {"s": s, "soft": soft, "foot": at[1] + int(ys[-1]) + 1, "same": same, "x0": at[0] + int(xs[0]), "x1": at[0] + int(xs[-1]) + 1, "size": size, "base": at[1] + int(ys[-1]) + 1 - low * size, "bold": weight > thin + (thick - thin) * .6, "color": color, "wipe": (paper, ink, at)}


def _even(rows):
    """Give lines of nearly the same size one size, so paragraphs do not wobble."""
    out, last = [], []
    for r in sorted(rows, key=lambda r: r["size"]):
        if last and r["size"] > last[0]["size"] * 1.12:
            out.append(last)
            last = []
        last.append(r)
    for group in [*out, last] if last else ():
        size = statistics.median(r["size"] for r in group)
        for r in group:
            r["size"] = size


def read(im, z):
    """(texts in the same form as slides.lift, picture without them). im is the picture of the page and z the pixels per point."""
    import numpy as np
    tilt = ocr.skew(im)
    tilt = tilt if abs(tilt) >= .3 else 0
    flat = im.rotate(tilt, resample=Image.Resampling.BICUBIC, expand=True, fillcolor="white") if tilt else im
    found, more = ocr.read(ocr.without_lines(flat))
    if more and abs(more) > .1:  # Coordinates are of a picture turned once more
        tilt += more
        flat = im.rotate(tilt, resample=Image.Resampling.BICUBIC, expand=True, fillcolor="white")
        found, _ = ocr.read(ocr.without_lines(flat))
    a, rules, rows = np.array(flat.convert("RGB")), _rules(flat), []
    for row in found:
        words = []
        if len(row) > 1 and row[0][0] in _BULLETS:  # A round bullet is read as a zero or the letter o
            row = row[1:]
        for s, *box in row:
            x0, y0, x1, y1 = (int(max(0, v)) for v in box)
            w = _word(a, rules, s, (x0, y0, x1 + 1, y1 + 1)) if x1 - x0 > 2 and y1 - y0 > 4 else None
            if w:
                words.append(w)
        sure = [w for w in words if w["same"] >= _LEAST]
        if sum(len(w["s"]) for w in sure) * 2 < sum(len(s) for s, *_ in row):  # Within a line that was read well, words that look a little different are taken too
            words = sure
        words = [w for w in words if w["same"] >= (_LEAST if any(c.isdigit() for c in w["s"]) else _LEAST * .6)]  # A wrong number is worse than one left as an image
        if words:
            size = statistics.median([w["size"] for w in words for _ in w["s"]])
            words = [w for w in words if .6 < w["size"] / size < 1.6]
            base = statistics.median([w["base"] for w in words for _ in w["s"]])
            rows.append({"words": words, "size": size, "base": base, "bold": sum(len(w["s"]) for w in words if w["bold"]) * 2 > sum(len(w["s"]) for w in words)})
    if not rows:
        return [], im
    _dress(rows)
    _even(rows)
    gone = np.zeros(a.shape[:2], bool)
    for w in (w for r in rows for w in r["words"]):
        part, on = _wipe(a, *w["wipe"])
        part[on] = np.round(w["wipe"][0]).astype("uint8")
        x, y = w["wipe"][2]
        gone[y:y + on.shape[0], x:x + on.shape[1]] |= on
    if tilt:  # Turn only the wiped spots back, so the rest of the picture stays sharp
        turn = lambda x: x.rotate(-tilt, resample=Image.Resampling.BILINEAR).crop(((x.width - im.width) // 2, (x.height - im.height) // 2, (x.width - im.width) // 2 + im.width, (x.height - im.height) // 2 + im.height))
        mask = turn(Image.fromarray((gone * 255).astype("uint8")))
        out = im.copy()
        out.paste(turn(Image.fromarray(a)), (0, 0), mask.point(lambda v: 255 if v > 20 else 0))
    else:
        out = Image.fromarray(a)
    return [p for r in rows for p in _texts(r, z, tilt, flat.size, im.size)], out


def _texts(row, z, tilt, size, real):
    """The characters of one line at their places on the page. Words far apart become separate texts."""
    path, em = fonts.by_menu(row["face"], row["bold"]), max(1, round(row["size"] / z * 2) / 2)
    turn, mid, to = fitz.Matrix(tilt), fitz.Point(size) / 2, fitz.Point(real) / 2
    put = lambda x, y: ((fitz.Point(x, y) - mid) * turn + to) / z
    d = (1, 0) if abs(tilt) < 1 else (round(math.cos(math.radians(tilt)), 4), round(math.sin(math.radians(tilt)), 4))
    out, now, last = [], [], None

    def add(s, x0, x1, color):
        whole, x = fonts.width(s, *path) or 1, x0
        for c in s:
            w = fonts.width(c, *path) / whole * (x1 - x0)
            o = put(x, row["base"])
            now.append({"c": c, "o": o, "r": fitz.Rect(o.x, o.y - em, o.x + w / z, o.y + em * .25), "size": em, "font": row["face"], "flags": 16 if row["bold"] else 0, "color": color, "dir": d, "seen": True, "made": False})
            x += w
    for w in row["words"]:
        color = "#%02x%02x%02x" % tuple(int(v) if max(w["color"]) > 90 or max(w["color"]) - min(w["color"]) > 30 else 0 for v in w["color"])
        if last is not None:
            gap = w["x0"] - last
            if gap > row["size"] * 1.3:
                out.append(now)
                now = []
            else:
                add(" ", last, w["x0"], color)
        add(w["s"], w["x0"], w["x1"], color)
        last = w["x1"]
    return [*out, now]
