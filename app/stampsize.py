"""Usual sizes of stamps and signatures, and a guess of which one a picture is. Called when a picture is loaded or its size is chosen."""
import io
import math
import re

from PIL import Image, ImageChops

from . import lang, library

KINDS = {"person": ("개인 도장", (12, 15)), "seal": ("개인 인감", (18,)), "corp": ("법인 인감 (원형)", (18,)), "used": ("사용 인감 (원형)", (15, 18)),
         "square": ("회사 직인 (사각)", (21, 24, 27, 30)), "sign": ("서명", (30, 40))}
FITS = {"ring": ("corp", "used"), "round": ("person", "seal", "used", "corp"), "oval": ("person", "seal"), "square": ("square",), "sign": ("sign",)}  # The likely kind comes first
LIKELY = {"ring": 18, "round": 15, "oval": 12, "square": 24, "sign": 30}
# In other languages: kinds, which ones fit an outline and the likely width
ELSEWHERE = {
    "en": ({"company": ("Company Seal", (41.275, 50.8)), "sign": ("서명", (30, 40))}, {"ring": ("company",), "round": ("company",), "sign": ("sign",)}, {"ring": 41.275, "round": 41.275, "sign": 30}),
    "ja": ({"person": ("認印", (10.5, 12)), "seal": ("実印", (13.5, 15, 16.5, 18)), "corp": ("代表者印", (18, 21)), "square": ("角印", (21, 24)), "sign": ("서명", (30, 40))},
           {"ring": ("corp",), "round": ("person", "seal", "corp"), "oval": ("person",), "square": ("square",), "sign": ("sign",)}, {"ring": 18, "round": 10.5, "oval": 10.5, "square": 21, "sign": 30}),
    "zh": ({"person": ("姓名章", (16, 18, 20)), "company": ("公司公章", (40, 42)), "sign": ("서명", (30, 40))},
           {"ring": ("company",), "round": ("company", "person"), "oval": ("person",), "square": ("person",), "sign": ("sign",)}, {"ring": 40, "round": 40, "oval": 18, "square": 18, "sign": 30})}
N = 96  # Side of the small picture looked at


def kinds():
    """The table of kinds in the display language."""
    return ELSEWHERE[lang.now][0] if lang.now in ELSEWHERE else KINDS


def _ink(png):
    """(ink of the picture as an N x N mask of 0 and 1, width to height ratio). None for a picture that is not ink on paper."""
    im = Image.open(io.BytesIO(png)).convert("RGBA")
    a = im.getchannel("A")
    if a.getextrema()[0] > 250:  # Its paper is still there
        gray = im.convert("L")
        corners = sorted(gray.getpixel((x, y)) for x in (0, im.width - 1) for y in (0, im.height - 1))
        paper = corners[1]
        if corners[0] < 150 or sum(gray.histogram()[max(0, paper - 20):paper + 21]) < im.width * im.height * .25:  # A photo has no even paper around the ink
            return None
        dark = ImageChops.invert(im.convert("RGB").split()[1])  # Red ink is darkest in green
        a = dark.point(lambda v: 255 if v > 110 else 0)
        box = a.getbbox()
        if not box:
            return None
        a = a.crop(box)
    small = a.resize((N, N), Image.Resampling.BOX).tobytes()
    return [[small[y * N + x] > 40 for x in range(N)] for y in range(N)], a.width / a.height


def shape(png):
    """Outline of a stamp: round, oval (taller than wide), ring (a round one with another circle inside), square, or sign for a signature. Empty if it is none of them."""
    got = _ink(png)
    if not got:
        return ""
    m, ratio = got
    mid = (N - 1) / 2

    def around(lo, hi):
        """Share of directions that have ink between the distances lo and hi from the middle (1 is the edge)."""
        steps = [lo + (hi - lo) * i / 6 for i in range(7)]
        return sum(any(m[round(mid + mid * r * math.sin(t))][round(mid + mid * r * math.cos(t))] for r in steps) for t in (math.tau * i / 90 for i in range(90))) / 90
    far = range(round(N * .1), round(N * .9))
    deep = range(round(N * .1))
    sides = [sum(any(m[d][i] for d in deep) for i in far), sum(any(m[N - 1 - d][i] for d in deep) for i in far),
             sum(any(m[i][d] for d in deep) for i in far), sum(any(m[i][N - 1 - d] for d in deep) for i in far)]
    k = range(round(N * .1))
    corners = sum(any(m[y if t else N - 1 - y][x if s else N - 1 - x] for x in k for y in k if x + y < N * .1) for s in (0, 1) for t in (0, 1))
    if .7 < ratio < 1.4 and corners > 2 and min(sides) > len(far) * .75:
        return "square"
    if .55 < ratio < 1.4 and corners < 2 and around(.86, 1) > .75:
        inner = max(around(r - .04, r + .04) for r in (.45, .5, .55, .6, .65, .7))
        return "ring" if inner > .97 and ratio > .87 else "oval" if ratio < .87 else "round"
    if ratio > 1.5 and corners < 3 and sum(map(sum, m)) < N * N * .4:
        return "sign"
    return ""


def guess(png, name="", stamp=True):
    """(kinds that fit the picture, likely one first; likely width in mm). No kinds and 0 if it does not look like a stamp or signature. name is the name of the picture
    and stamp whether it is known to be one."""
    s = shape(png)
    if stamp and s in ("", "sign") and (re.search("서명|사인", name) or library.stamp_name(name) and re.search("sign", name, re.I)):  # not the sign in design
        with Image.open(io.BytesIO(png)) as im:
            return FITS["sign"], 30 if im.width > im.height * 1.2 else max(5, round(20 * im.width / im.height))  # A tall one is kept about 20 mm high
    if lang.now in ELSEWHERE:
        _, fits, likely = ELSEWHERE[lang.now]
        return fits.get(s, ()), likely.get(s, 0)
    if not s:
        return (), 0
    kinds, mm = list(FITS[s]), LIKELY[s]
    named = next((k for k, w in (("corp", "법인 ?인감"), ("used", "사용 ?인감"), ("seal", "인감")) if re.search(w, name) and k in kinds), "")
    if named and s != "ring":
        kinds.remove(named)
        kinds, mm = [named, *kinds], KINDS[named][1][-1]
    return tuple(kinds), mm
