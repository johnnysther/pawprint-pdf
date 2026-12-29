"""Hangul in the Jeonseo style of engraved seals. Called when a stamp is made.

Every stroke has the same thickness and the vowel frames the whole cell. A consonant has a shape of its own for each place it can stand in. Letters are built from
middle lines, so a wide cell does not make strokes thicker."""
import math
from functools import cache

CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
JUNG = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"
JONG = ["", *"ㄱㄲㄳㄴㄵㄶㄷㄹㄺㄻㄼㄽㄾㄿㅀㅁㅂㅄㅅㅆㅇㅈㅊㅋㅌㅍㅎ"]
PAIR = {"ㄲ": "ㄱㄱ", "ㄸ": "ㄷㄷ", "ㅃ": "ㅂㅂ", "ㅆ": "ㅅㅅ", "ㅉ": "ㅈㅈ", "ㄳ": "ㄱㅅ", "ㄵ": "ㄴㅈ", "ㄶ": "ㄴㅎ", "ㄺ": "ㄹㄱ", "ㄻ": "ㄹㅁ", "ㄼ": "ㄹㅂ", "ㄽ": "ㄹㅅ", "ㄾ": "ㄹㅌ", "ㄿ": "ㄹㅍ", "ㅀ": "ㄹㅎ", "ㅄ": "ㅂㅅ"}
THICK = .098  # Of strokes, in cells
# Middle lines are in a box of 1 by 1. A line that starts with None is a smooth curve through its points, and one that starts with "o" is a soft loop.
_BOX, _LOOP = [(0, 0), (1, 0), (1, 1), (0, 1), (0, 0)], ["o", (0, 0), (1, 0), (1, 1), (0, 1), (0, 0)]
_CUP, _EMM, _ESS = [(0, 0), (0, 1), (1, 1), (1, 0), (.55, 0)], [(0, 0), (1, 0), (1, .5), (0, .5), (0, 1), (1, 1)], [(1, 0), (0, 0), (0, 1), (1, 1)]
_POSTS = [[(0, 0), (1, 0)], [(.28, 0), (.28, 1)], [(.72, 0), (.72, 1)], [(0, 1), (1, 1)]]
_SWAN = [(0, 0), (1, 0), (1, .5), (0, .5), (0, 1)]


def _loop(x0, y0, x1, y1):
    return ["o", (x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]


SIDE = {  # Beside an upright vowel, down to its foot
    "ㄱ": [_SWAN], "ㄴ": [[(0, 0), (0, 1), (1, 1), (1, .45)]], "ㄷ": [[(1, 0), (0, 0), (0, 1), (1, 1), (1, .6), (.55, .6)]],
    "ㄹ": [[(0, .16), (0, 0), (1, 0), (1, .47), (0, .47), (0, 1), (1, 1), (1, .8)]], "ㅁ": [_BOX], "ㅂ": [_CUP, [(0, .48), (1, .48)]],
    "ㅅ": [[(1, 0), (0, 0), (0, 1)], [(0, .32), (.95, .32), (.95, .62), (.48, .62), (.48, .74), (1, 1)]],
    "ㅇ": [_LOOP], "ㅈ": [[(0, 0), (1, 0)], [(.5, 0), (.5, .28)], [(0, 1), (0, .28), (.95, .28), (.95, .6), (.48, .6), (.48, .74), (1, 1)]],
    "ㅊ": [[(0, 0), (1, 0)], [(0, .19), (1, .19)], [(.5, .19), (.5, .4)], [(0, 1), (0, .4), (.95, .4), (.95, .66), (.48, .66), (.48, .78), (1, 1)]],
    "ㅋ": [_SWAN, [(0, .27), (.96, .27)]], "ㅌ": [[(1, .2), (1, 0), (0, 0), (0, 1), (1, 1), (1, .8)], [(0, .5), (1, .5)]], "ㅍ": _POSTS,
    "ㅎ": [[(.2, 0), (.8, 0)], [(0, .19), (1, .19)], _loop(.02, .42, .98, 1)]}
OVER = {  # Beside an upright vowel and above a last consonant
    "ㄱ": [_SWAN], "ㄴ": [[(0, 0), (0, 1), (1, 1)]], "ㄷ": [_ESS], "ㄹ": [_EMM], "ㅁ": [_BOX], "ㅂ": [_CUP, [(0, .48), (1, .48)]],
    "ㅅ": [[(1, 0), (0, 0), (0, 1)], [(0, .38), (.95, .38), (.95, .68), (.36, .68), (.36, 1), (1, 1)]], "ㅇ": [_LOOP],
    "ㅈ": [[(0, 0), (1, 0)], [(.5, 0), (.5, .36)], [(0, 1), (0, .36), (.95, .36), (.95, .68), (.36, .68), (.36, 1), (1, 1)]],
    "ㅊ": [[(.15, 0), (.85, 0)], [(0, .36), (1, .36)], [(.5, .36), (.5, .7)], [(0, 1), (0, .7), (1, .7), (1, 1)]],
    "ㅋ": [[(0, 0), (1, 0), (1, 1)], [(0, .5), (1, .5)]], "ㅌ": [_ESS, [(0, .5), (1, .5)]], "ㅍ": _POSTS, "ㅎ": [[(.15, 0), (.85, 0)], [(0, .32), (1, .32)], _loop(.02, .64, .98, 1)]}
WIDE = {  # Above a level vowel that wraps what is below it
    "ㄱ": [[(.3, 1), (0, 1), (0, 0), (1, 0), (1, 1), (.5, 1)]], "ㄴ": [[(0, 0), (0, 1), (1, 1)], [(.35, 0), (1, 0)]], "ㄷ": [_ESS], "ㄹ": [_EMM], "ㅁ": [_BOX],
    "ㅂ": [[(0, 0), (0, 1), (1, 1), (1, 0)], [(0, .42), (1, .42)]], "ㅅ": [[(0, 1), (.5, 0), (1, 1)]], "ㅇ": [_LOOP],
    "ㅈ": [[(0, 0), (1, 0)], [(0, 1), (.5, .05), (1, 1)]],
    "ㅊ": [[(0, 0), (1, 0)], [(0, .42), (1, .42)], [(0, 1), (.5, .45), (1, 1)]],
    "ㅋ": [[(0, 0), (1, 0), (1, 1), (.5, 1)], [(0, .5), (1, .5)]], "ㅌ": [_ESS, [(0, .5), (1, .5)]], "ㅍ": _POSTS,
    "ㅎ": [[(.5, -.12), (.5, .02)], [(0, .06), (1, .06)], _loop(0, .5, 1, 1)]}
BOWL = {**SIDE,  # Inside a level vowel that holds it like a bowl
        "ㄱ": [[(0, 0), (1, 0), (1, 1)]], "ㄴ": [[(0, 0), (0, 1), (1, 1)]], "ㄷ": [_ESS], "ㄹ": [_EMM], "ㅌ": [_ESS, [(0, .5), (1, .5)]], "ㅋ": [[(0, 0), (1, 0), (1, 1)], [(0, .5), (1, .5)]],
        "ㅅ": [[None, (.5, 0), (.5, .3), (.35, .68), (-.05, .98)], [None, (.5, 0), (.5, .3), (.65, .68), (1.05, .98)]],
        "ㅈ": [[(0, 0), (1, 0)], [None, (.5, 0), (.5, .35), (.33, .72), (-.05, 1)], [None, (.5, 0), (.5, .35), (.67, .72), (1.05, 1)]],
        "ㅊ": [[(0, 0), (1, 0)], [(0, .33), (1, .33)], [None, (.5, .33), (.45, .58), (.28, .81), (-.05, 1)], [None, (.5, .33), (.55, .58), (.72, .81), (1.05, 1)]],
        "ㅎ": [[(.2, 0), (.8, 0)], [(0, .3), (1, .3)], _loop(.02, .6, .98, 1)]}
LAST = {  # Below everything else
    "ㄱ": [[(0, 0), (1, 0), (1, 1), (.3, 1), (.3, .55)]],
    "ㄴ": [[(0, -.2), (0, 1), (1, 1), (1, .3), (.45, .3)]],
    "ㄷ": [_ESS], "ㄹ": [_EMM], "ㅁ": [_BOX], "ㅂ": [[(0, 0), (0, 1), (1, 1), (1, 0)], [(0, .48), (1, .48)]],
    "ㅅ": [[(0, 1), (0, 0), (1, 0)], [(.48, 0), (.64, 1), (1, 1)]], "ㅇ": [_LOOP],
    "ㅈ": [[(0, 0), (1, 0)], [(.5, 0), (.5, .42)], [(0, 1), (0, .42), (1, .42)], [(.5, .42), (.64, 1), (1, 1)]],
    "ㅊ": [[(.2, 0), (.8, 0)], [(0, .35), (1, .35)], [(.5, .35), (.5, .7)], [(0, 1), (0, .7), (1, .7), (1, 1)]],
    "ㅋ": [[(0, 0), (1, 0), (1, 1), (0, 1)], [(0, .5), (1, .5)]], "ㅌ": [_ESS, [(0, .5), (1, .5)]], "ㅍ": _POSTS, "ㅎ": [[(.2, 0), (.8, 0)], [(0, .32), (1, .32)], _loop(.05, .66, .95, 1)]}
HELD = {**LAST, "ㄱ": [[(0, 0), (1, 0), (1, 1), (0, 1), (0, .6)]], "ㄴ": [[(0, 0), (0, 1), (1, 1), (1, 0)]]}  # Wrapped by a level vowel
ROOF = [[(0, 1), (0, .45), (.5, 0), (1, .45), (1, 1)]]
CAP = [[(0, 0), (1, 0)], [(.5, 0), (.5, .3)], [(0, 1), (0, .62), (.5, .3), (1, .62), (1, 1)]]  # Each half of a double ㅈ beside an upright vowel
LOW = {**OVER, "ㅅ": ROOF}  # Above a level vowel and a last consonant, where only little height is left
STUBS = {"ㅗ": (.5,), "ㅛ": (.36, .64), "ㅜ": (.5,), "ㅠ": (.36, .64), "ㅡ": ()}  # Where the short strokes of a level vowel stand
BOTH = {"ㅘ": "ㅗㅏ", "ㅙ": "ㅗㅐ", "ㅚ": "ㅗㅣ", "ㅝ": "ㅜㅓ", "ㅞ": "ㅜㅔ", "ㅟ": "ㅜㅣ", "ㅢ": "ㅡㅣ"}
V = .69  # Where the inner stroke of an upright vowel stands


def known(c):
    return "가" <= c <= "힣"


def _parts(c):
    n = ord(c) - 0xAC00
    a, v, z = CHO[n // 588], JUNG[n % 588 // 28], JONG[n % 28]
    flat, tall = BOTH[v] if v in BOTH else (v, "") if v in STUBS else ("", v)
    return a, flat, tall, z


def _in(shapes, c, x0, y0, x1, y1):
    """The strokes of a consonant in this part of the cell."""
    if c in PAIR:
        m, g = (x0 + x1) / 2, .075
        out = []
        for k, a, b in (PAIR[c][0], x0, m - g), (PAIR[c][1], m + g, x1):
            out += [[q if q in (None, "o") else (a + q[0] * (b - a), y0 + q[1] * (y1 - y0)) for q in s] for s in (ROOF if k == "ㅅ" else CAP if c == "ㅉ" and shapes not in (WIDE, BOWL) else shapes[k])]
        return out
    return [[q if q in (None, "o") else (x0 + q[0] * (x1 - x0), y0 + q[1] * (y1 - y0)) for q in s] for s in shapes[c]]


def _short(tall, low, foot=None):
    """An upright vowel above a last consonant. Its inner stroke ends at low."""
    if tall == "ㅣ":
        return [[*([(foot, low)] if foot is not None else []), (V, low), (V, 0), (1, 0), (1, 1)]]
    if tall == "ㅏ":
        return [[(1, 0), (V, 0), (V, low), *([(foot, low)] if foot is not None else [])], [(V, .23), (1, .23), (1, 1)]]
    return {"ㅑ": [[(V, 0), (V, low)], [(1, 0), (1, .17), (V, .17)], [(V, .34), (1, .34), (1, 1)]], "ㅓ": [[(V, 0), (1, 0), (1, 1)], [(V, low), (V, .23), (1, .23)]],
            "ㅕ": [[(1, 0), (1, 1)], [(V, 0), (V, .2), (1, .2)], [(V, .41), (1, .41)]], "ㅐ": [[(1, 0), (1, 1)], [(V, 0), (V, low)], [(V, .25), (1, .25)]],
            "ㅒ": [[(1, 0), (1, 1)], [(V, 0), (V, low)], [(V, .16), (1, .16)], [(V, .33), (1, .33)]], "ㅔ": [[(1, 0), (1, 1)], [(.8, 0), (.8, low)], [(.62, .25), (.8, .25)]],
            "ㅖ": [[(1, 0), (1, 1)], [(.8, 0), (.8, low)], [(.62, .16), (.8, .16)], [(.62, .34), (.8, .34)]]}[tall]


def _full(tall):
    """An upright vowel beside a level one, with nothing below."""
    return [[(V, 1), (V, 0), (1, 0), (1, 1)]] if tall == "ㅣ" else [[(1, 0), (V, 0), (V, 1)], [(V, .22), (1, .22), (1, 1)]] if tall == "ㅏ" else _short(tall, 1)


def _strokes(c):
    a, flat, tall, z = _parts(c)
    if flat and tall:
        if flat == "ㅡ" and not z:
            return [[(0, 0), (1, 0), (1, 1), (0, 1)], [(0, .8), (.79, .8)], *_in(OVER, a, 0, .2, .79, .6)]
        end, up = .6 if tall in "ㅔㅖ" else .52, flat == "ㅗ"
        if tall in "ㅔㅖ":
            end = .46
        if z:
            high, bar = (.36, .52) if a in "ㅈㅉㅊㅎㄹㅌㅋ" else (.27, .45)
            out = [[(0, bar), (end, bar)], *_in(LOW, a, 0, 0, end, high), *_short(tall, .5), *_in(LAST, z, 0, .72 if high > .3 else .68, 1 if z == "ㄴ" else .76, 1)]
            return out + ([[(end / 2, high), (end / 2, bar)]] if up else [[(end / 2, bar), (end / 2, bar + .1)]] if flat == "ㅜ" else [])
        if up:
            return [[(0, .6), (0, 1), (end, 1)], [(end / 2, .6), (end / 2, 1)], *_in(OVER, a, 0, 0, end, .43), *_full(tall)]
        return [[(0, .55), (end, .55), (end, 1)], [(0, 1), (end / 2, 1), (end / 2, .55)], *_in(OVER, a, 0, 0, end, .38), *_full(tall)]
    if flat:
        big = a in "ㄹㅂㅃㅊㅋㅌㅎ"
        high, bar = (.3, .47) if big else (.24, .42)
        if z:
            out = [[(0, 1), (0, bar), (1, bar), (1, 1)], *_in(HELD, z, .2, .66 if big else .63, .8, 1)]
            if a in "ㄱㅋ" and flat in "ㅗㅛㅡ":
                out += [[(0, 0), (1, 0), (1, high * .75), (.66, high * .75), (.66, bar)], [(0, high * .75), (.34, high * .75), (.34, bar)]]
                return out + ([[(.3, high * .38), (1, high * .38)]] if a == "ㅋ" else [])
            out += _in(WIDE, a, 0, 0, 1, high)
            return out + [[(x, high), (x, bar)] if flat in "ㅗㅛ" else [(x, bar), (x, bar + .13)] for x in STUBS[flat]]
        if flat in "ㅜㅠ":
            out = [[(0, 1), (0, bar), (1, bar), (1, 1)], *_in(WIDE, a, 0, 0, 1, high)]
            if a in "ㄱㅋ":
                out.append([(.5, high), (.5, bar)])
            return out + [[(x, bar), (x, 1)] for x in ((.5,) if flat == "ㅜ" else (.34, .66))]
        if flat == "ㅡ":
            return [[(.3, 0), (0, 0), (0, 1), (1, 1), (1, 0), (.7, 0)], *_in(BOWL, a, .24, .27, .76, .73)]
        if a in "ㄱㅋ":
            y = .38 if a == "ㄱ" else .42
            return [[(0, 0), (1, 0), (1, .6), (.7, .6), (.7, 1)], [(0, .6), (0, 1), (1, 1), (1, .78)], *([[(0, .2), (1, .2)]] if a == "ㅋ" else []),
                    [(0, y), (.36, y), (.36, 1)], *([[(.53, y), (.53, 1)]] if flat == "ㅛ" else [])]
        if a == "ㄴ":
            return [[(0, 0), (0, .47), (.8, .47)], [(.45, 0), (1, 0), (1, 1), (0, 1), (0, .74)], *([(x, .47), (x, 1)] for x in ((.42,) if flat == "ㅗ" else (.3, .58)))]
        low = .5 if a in "ㅅㅆㅈㅉㅊㅇㅎ" else .56
        gap = .13 if low == .5 else 0
        return [[(0, 0), (0, 1), (1, 1), (1, 0)], *_in(BOWL, a, .21, 0, .79, low), *([(x, low + gap), (x, 1)] for x in STUBS[flat])]
    if z:
        narrow = .46 if tall in "ㅔㅖ" else .52
        wave = z == "ㄴ"
        if tall == "ㅣ" and wave and a in "ㅇㅎ":
            return [[(0, .55), (0, 0), (1, 0), (1, .55)], *_in(OVER, a, .2, .19, .8, .55), *_in(LAST, z, 0, .75, 1, 1)]
        foot = tall in "ㅏㅣ" and a not in "ㄱㄲㅋㅅㅆㅈㅉㅊㅎㄹ" and (wave or tall == "ㅏ" and a in "ㅇㄴㄷ")
        low = (.62 if wave else .47) if foot else .5
        high = .34 if foot and not wave else .42 if foot else .5 if a in "ㅈㅉㅊㅎ" else .47
        out = _short(tall, low, (.24 if wave else 0) if foot else None)
        out += _in(OVER, a, 0, 0, narrow, .62 if a == "ㄱ" and z in "ㄴㅇㅁㄷㅂ" else high)
        left = .2 if a == "ㄱ" and z in "ㅇㅁ" else 0
        return out + _in(LAST, z, left, (.74 if wave else .66), (1 if wave else .77), 1)
    if tall == "ㅏ":
        if a == "ㄴ":
            return [[(0, 0), (0, 1), (.42, 1), (.42, .5), (V, .5)], [(1, 0), (V, 0), (V, 1)], [(V, .25), (1, .25), (1, 1)]]
        far = a in "ㄱㄲㅋ"
        return [[(1, 0), (V, 0), (V, 1), (.24 if far else 0, 1)], [(V, .26), (1, .26), (1, 1)], *_in(SIDE, a, 0, 0, .5, 1 if a in "ㄱㅋ" else .78)]
    if tall == "ㅣ":
        if a in "ㄱㄲㅋ":
            return [[(.22, 1), (V, 1), (V, 0), (1, 0), (1, 1)], *_in(SIDE, a, 0, 0, .5, 1 if a != "ㄲ" else .78)]
        if a == "ㄴ":
            return [[(0, 0), (0, .77), (.55, .77), (.55, .52), (.8, .52)], [(.28, .38), (.28, 0), (1, 0), (1, 1), (0, 1)]]
        if a in "ㅁㅂㅃㅍ":
            return [[(0, .36), (0, 0), (1, 0), (1, 1), (0, 1), (0, .62)], *_in(OVER, a, .25, .28, .75, .73)]
        return [[(0, 0), (1, 0), (1, 1), (0, 1)], *_in(OVER, a, 0, .21, .78, .79)]
    if tall in "ㅐㅒㅔㅖ":
        inner = V + .02 if tall in "ㅐㅒ" else .76
        ys, ends = (.58,) if tall in "ㅐㅔ" else (.47, .7), (inner, 1) if tall in "ㅐㅒ" else (.6, inner)
        return [[(0, 0), (1, 0), (1, 1)], [(inner, .21), (inner, 1)], *([(ends[0], y), (ends[1], y)] for y in ys), *_in(OVER if a in "ㄱㄴ" else SIDE, a, 0, .21, .52 if tall in "ㅐㅒ" else .45, 1)] if a != "ㄱ" else [
            [(0, 0), (1, 0), (1, 1)], [(inner, .21), (inner, 1)], *([(ends[0], y), (ends[1], y)] for y in ys), [(0, .21), (.48, .21), (.48, 1), (0, 1)]]
    if tall == "ㅓ":
        near = [[(0, .22), (.46, .22), (.46, .8), (0, .8)]] if a == "ㄱ" else _in({**SIDE, "ㅋ": [[(0, 0), (1, 0), (1, 1)], [(0, .4), (1, .4)]]}, a, 0, .2, .5, .81)
        return [[(0, 0), (1, 0), (1, 1), (0, 1)], [(V, .7), (V, .44), (1, .44)], *near]
    if tall == "ㅕ":
        return [[(1, 0), (1, 1)], [(V, 0), (V, .3), (1, .3)], [(.24 if a in "ㄱㅋ" else 0, 1), (V, 1), (V, .6), (1, .6)], *_in(SIDE, a, 0, 0, .5, 1 if a in "ㄱㅋ" else .78)]
    return [[(V, 0), (V, 1), (.24 if a in "ㄱㅋ" else 0, 1)], [(1, 0), (1, .24), (V, .24)], [(V, .48), (1, .48), (1, 1)], *_in(SIDE, a, 0, 0, .5, 1 if a in "ㄱㅋ" else .78)]


@cache
def _near(c):
    """Smallest distances between strokes that run side by side, as parts of the width and height of the cell."""
    runs = [(k, (p[k] + q[k]) / 2, *sorted((p[1 - k], q[1 - k]))) for s in _strokes(c) if s[0] is not None for p, q in zip(s[s[0] == "o":], s[(s[0] == "o") + 1:]) for k in (0, 1) if abs(p[k] - q[k]) * 4 < abs(p[1 - k] - q[1 - k])]
    return [min((abs(a - b) for i, (k, a, a0, a1) in enumerate(runs) for m, b, b0, b1 in runs[:i] if k == m == way and abs(a - b) > .02 and min(a1, b1) - max(a0, b0) > .06), default=1) for way in (0, 1)]


def fits(c, box, room):
    """The greatest thickness that leaves room thicknesses of paper between strokes side by side."""
    return min(d * side / (1 + room + d) for d, side in zip(_near(c), (box[2] - box[0], box[3] - box[1])))


def widest(c, box):
    """The thickness of strokes that suits a cell."""
    a, flat, tall, z = _parts(c)
    full = a in "ㅈㅉㅊㅎ" and (z or flat and tall) or a in PAIR or z in PAIR
    return min(THICK * (.8 if full else 1) * min(box[3] - box[1], (box[2] - box[0]) * 1.1), fits(c, box, .45))


def letter(c, box, thick):
    """[(middle line, "round", "curve" or "")] of a syllable in a box (x0, y0, x1, y1)."""
    h = thick / 2
    x0, y0, x1, y1 = box[0] + h, box[1] + h, box[2] - h, box[3] - h
    return [([(x0 + q[0] * (x1 - x0), y0 + q[1] * (y1 - y0)) for q in s if q not in (None, "o")], {None: "curve", "o": "round"}.get(s[0], "") if not isinstance(s[0], tuple) else "") for s in _strokes(c)]


def place(text, box, most, down=False, gap=.75, column=False):
    """([(letter, cell)], thickness) of text filling box, in rows from the left, or down in columns from the right as older seals are. gap is the space between
    letters in thicknesses and most the greatest thickness."""
    x0, y0, x1, y1 = box
    n = len(text)
    count = 1 if n == 1 else 2 if n < 7 else round(math.sqrt(n))
    rows, across, left = [], not down, n
    if n == 2:
        rows, across = [1, 1], down
        across = True
    elif n == 3 and column:  # One above another, as Japanese names are
        rows, across = [1, 1, 1], True
    elif n == 3:  # The family name fills one side
        rows, across = [1, 2], False
    else:
        for k in range(count):
            rows.append(math.ceil(left / (count - k)) if across else left // (count - k))
            left -= rows[-1]

    def cells(space):
        out, at = [], 0
        a, b = (x1 - x0, y1 - y0) if across else (y1 - y0, x1 - x0)  # Length along a line, and across the lines
        deep = (b - space * (len(rows) - 1)) / len(rows)
        for k, m in enumerate(rows):
            wide = (a - space * (m - 1)) / m
            for i in range(m):
                u, v = i * (wide + space), k * (deep + space)
                if across:
                    cell = x0 + u, y0 + v, x0 + u + wide, y0 + v + deep
                else:
                    x = x1 - v - deep if down else x0 + v
                    cell = x, y0 + u, x + deep, y0 + u + wide
                out.append((text[at], cell))
                at += 1
        return out
    thick = most
    for _ in range(3):  # The space between letters follows the thickness, which depends on the cells
        thick = min(most, max(widest(c, b) if known(c) else THICK * min(b[2] - b[0], b[3] - b[1]) for c, b in cells(thick * gap)))
    return cells(thick * gap), thick


def turned(points, r):
    """The line with its corners rounded by radius r."""
    if r <= 0:
        return points
    closed = math.dist(points[0], points[-1]) < .01
    p = points[:-1] if closed else points
    out = [] if closed else [p[0]]
    for i in range(0 if closed else 1, len(p) if closed else len(p) - 1):
        a, b, c = p[i - 1], p[i], p[(i + 1) % len(p)]
        da, dc = math.dist(a, b), math.dist(b, c)
        k = min(r, da / 2, dc / 2)
        s, e = [tuple(b[j] + (q[j] - b[j]) * k / max(d, 1e-6) for j in (0, 1)) for q, d in ((a, da), (c, dc))]
        out += [tuple((1 - t) ** 2 * s[j] + 2 * t * (1 - t) * b[j] + t * t * e[j] for j in (0, 1)) for t in (0, .2, .4, .6, .8, 1)]
    return out + (out[:1] if closed else [p[-1]])


def dense(points, step):
    """The line with points at most step apart, so that it can be bent."""
    out = points[:1]
    for a, b in zip(points, points[1:]):
        n = max(1, math.ceil(math.dist(a, b) / step))
        out += [(a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n) for i in range(1, n + 1)]
    return out


def smooth(p):
    """A curve through the points."""
    out = [p[0]]
    for i in range(len(p) - 1):
        a, b, c, d = p[max(0, i - 1)], p[i], p[i + 1], p[min(len(p) - 1, i + 2)]
        out += [tuple(.5 * (2 * b[j] + (c[j] - a[j]) * t + (2 * a[j] - 5 * b[j] + 4 * c[j] - d[j]) * t * t + (3 * b[j] - a[j] - 3 * c[j] + d[j]) * t ** 3) for j in (0, 1)) for t in (.125, .25, .375, .5, .625, .75, .875, 1)]
    return out
