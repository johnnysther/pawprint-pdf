"""Font lookup, and making small fonts containing only the characters used."""
import io
import json
import logging
import os
import re
import struct
import threading
from functools import lru_cache
from pathlib import Path

import pymupdf as fitz

from . import lang

logging.getLogger("fontTools").setLevel(logging.ERROR)
_DIRS = [Path(__file__).parent / "assets" / "fonts",
         Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts",
         Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/Windows/Fonts"]
# Names shown in the font list: (regular, bold)
_MENU = {
    "맑은 고딕": ("malgun.ttf", "malgunbd.ttf"), "바탕": ("batang.ttc", None),
    "함초롬바탕": ("HANBatang.ttf", "HANBatangB.ttf"), "굴림": ("gulim.ttc", None),
    "나눔고딕": ("NanumGothic.ttf", "NanumGothicBold.ttf"),
    "Pretendard": ("Pretendard-Regular.otf", "Pretendard-Bold.otf"),
}


def _find(name):
    for d in _DIRS:
        if name and (d / name).is_file():
            return str(d / name)
    return None


@lru_cache(None)
def menu():
    return {n: (_find(r), _find(b)) for n, (r, b) in _MENU.items() if _find(r)}


def home():
    """Name of the font used unless another is chosen. Japanese and Chinese letters aren't all in the Korean one."""
    name = {"ja": "Yu Gothic", "zh": "Microsoft YaHei"}.get(lang.now)
    return name if name and (name in menu() or name in installed()) else "맑은 고딕"


def rescue(text, bold=False):
    """(path, collection index) for text the chosen font can't write. The first of the usual fonts that has every letter."""
    for name in dict.fromkeys((home(), "맑은 고딕", "Yu Gothic", "Microsoft YaHei")):
        if name in menu() or name in installed():
            key = by_menu(name, bold)
            if not missing(text, *key):
                return key
    return by_menu(home(), bold)


THICK = 1000  # Value added to the collection index when using a variable font as bold


def by_menu(name, bold=False):
    """(path, collection index) found by font name. Uses Malgun Gothic if the PC lacks the font."""
    if name not in menu() and (f := installed().get(name)):
        if bold and not f["b"] and f.get("var"):
            return f["r"][0], f["r"][1] + THICK
        return tuple(f["b"] if bold and f["b"] else f["r"])
    r, b = menu().get(name) or next(iter(menu().values()))
    return (b if bold and b else r), 0


def has_bold(name):
    return by_menu(name, True) != by_menu(name)


def installed():
    """Fonts installed on the PC. {name: {"r": regular, "b": bold or None, "ko": whether it has Hangul, "no": whether it cannot be embedded in a PDF}}"""
    return _scan()["family"]


def names():
    """Names shown in the font list: default fonts, then Korean fonts, then the rest."""
    fs = {n: f for n, f in installed().items() if n not in menu()}
    return [*menu(), *sorted((n for n in fs if fs[n]["ko"]), key=str.lower), *sorted((n for n in fs if not fs[n]["ko"]), key=str.lower)]


def warm(gate):
    """Build the font list ahead in the background; the first time takes a few seconds. Also preload what is needed for the first edit so the UI does not freeze then.
    gate is the lock held when using the PDF engine."""
    def run():
        import numpy  # noqa: F401
        import fontTools.subset  # noqa: F401
        import fontTools.varLib.instancer  # noqa: F401
        _scan(), _families(), _halves()
        with gate:
            small("가", *by_menu("맑은 고딕"))
    threading.Thread(target=run, daemon=True).start()


def ready():
    return bool(_kept)


def _norm(s):
    s = s.split("+")[-1].lower()
    s = re.sub(r"[\s,_\-]|regular|normal$|mt$|ps$", "", s)
    return s


_kept, _lock = {}, threading.Lock()


def _index():
    """{normalised font name: (path, collection index)}"""
    return _scan()["index"]


def _scan():
    """Result of scanning the PC's fonts. Built only once and kept in a file."""
    with _lock:
        if not _kept:
            _kept.update(_read_all())
        return _kept


def _faces(f):
    """Per font in the file [(name table, OS/2, head of cmap)]"""
    with open(f, "rb") as h:
        head = h.read(12)
        at = [0]
        if head[:4] == b"ttcf":
            at = struct.unpack(f">{(n := struct.unpack('>L', head[8:12])[0])}L", h.read(4 * n))
        for o in at:
            h.seek(o + 4)
            n = struct.unpack(">H", h.read(2))[0]
            h.seek(o + 12)
            t = {(r := h.read(16))[:4]: struct.unpack(">LL", r[8:]) for _ in range(n)}

            def table(k, size=None):
                if k not in t:
                    return b""
                h.seek(t[k][0])
                return h.read(min(t[k][1], size or t[k][1]))
            yield t, table(b"name"), table(b"OS/2"), table(b"cmap", 260)


def _plain(s):
    """Font name without characters that cannot be used in a PDF name."""
    return re.sub(r"[^A-Za-z0-9]", "", s or "") or "Font"


def _named(b):
    """[(number, language, text)] from the name table"""
    if len(b) < 6:
        return []
    _, n, at = struct.unpack(">HHH", b[:6])
    out = []
    for k in range(n):
        p, _, lang, i, size, off = struct.unpack(">6H", b[6 + 12 * k:18 + 12 * k])
        if i in (1, 2, 4, 6) and p in (0, 1, 3):
            out.append((i, lang if p == 3 else 0, b[at + off:at + off + size].decode("latin-1" if p == 1 else "utf-16-be", "ignore").strip("\0 ")))
    return out


def _read_all():
    files = sorted(str(p) for d in _DIRS if d.is_dir() for p in d.iterdir()
                   if p.suffix.lower() in (".ttf", ".otf", ".ttc"))
    from .library import DATA
    cache = DATA / "fonts.json"
    try:
        c = json.loads(cache.read_text("utf-8"))
        if c["v"] == 4 and c["files"] == files:
            return {"index": {k: tuple(v) for k, v in c["index"].items()}, "family": c["family"]}
    except Exception:  # Rebuild if missing or broken
        pass
    index, family, late = {}, {}, {}
    for f in files:
        try:
            for i, (tables, name, os2, cmap) in enumerate(_faces(f)):
                ns = _named(name)
                for k, _, s in ns:
                    if k in (4, 6) and s:
                        index.setdefault(_norm(s), (f, i))
                own = {lang: s for k, lang, s in reversed(ns) if k == 1 and s}
                fam = own.get(0x412) or own.get(0x409) or next(iter(own.values()), "")
                kinds = {struct.unpack(">HH", cmap[4 + 8 * k:8 + 8 * k]) for k in range(min(struct.unpack(">H", cmap[2:4])[0], 32))} if cmap else set()
                if not fam or len(os2) < 64 or b"CFF2" in tables or not any(p == 0 or (p, e) in ((3, 1), (3, 10)) for p, e in kinds):  # Exclude ones without a Unicode cmap, such as symbol fonts
                    continue
                if b"fvar" in tables:  # Name for finding again a font embedded with a fixed weight
                    base = _plain(own.get(0x409) or fam)
                    late |= {_norm(base + "-Regular"): (f, i), _norm(base + "-Bold"): (f, i + THICK)}
                weight, _, use = struct.unpack(">HHH", os2[4:10])
                low, high = struct.unpack(">LL", os2[42:50])
                if not low & 1:  # Icon fonts without Latin letters and digits
                    continue
                look, style = struct.unpack(">H", os2[62:64])[0], " ".join(s.lower() for k, lang, s in ns if k == 2)
                thick, tilt = bool(look & 32) or bool(re.search(r"\bbold\b", style)), bool(look & 1) or bool(re.search("italic|oblique", style))
                one = family.setdefault(fam, {"r": None, "b": None, "ko": False, "no": False, "var": False, "far": 9999})
                one["ko"] |= bool(high >> 24 & 1)
                one["no"] |= bool(use & 0x302)  # Fonts the maker forbids embedding or subsetting in PDFs
                if thick and not tilt:
                    one["b"] = one["b"] or [f, i]
                if (d := abs(weight - 400) + 2000 * tilt + 1000 * thick) < one["far"]:
                    one["r"], one["far"], one["var"] = [f, i], d, b"fvar" in tables
        except Exception:  # One broken font must not stop the whole list from being built
            continue
    index = {**late, **index}
    for one in family.values():
        del one["far"]
        if one["b"] == one["r"]:
            one["b"] = None
    DATA.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"v": 4, "files": files, "index": index, "family": family}, ensure_ascii=False), "utf-8")
    return {"index": index, "family": family}


_BASE = {"helvetica": "arial", "times": "timesnewroman", "timesroman": "timesnewroman", "courier": "couriernew"}  # Windows fonts with the same widths as the PDF standard fonts


# Korean names of fonts that documents often use, by the Latin name written in PDFs. Used for notices and for reading back damaged names, so they need not be installed
_KOREAN = {
    "Gulim": "굴림", "GulimChe": "굴림체", "Dotum": "돋움", "DotumChe": "돋움체", "Batang": "바탕", "BatangChe": "바탕체", "Gungsuh": "궁서", "GungsuhChe": "궁서체",
    "MalgunGothic": "맑은 고딕", "NewGulim": "새굴림",
    "HCRBatang": "함초롬바탕", "HCRDotum": "함초롬돋움", "HCRBatangExt": "함초롬바탕 확장", "HCRDotumExt": "함초롬돋움 확장", "HCRBatangExtB": "함초롬바탕 확장B",
    "HBatang": "한컴바탕", "HDotum": "한컴돋움", "HYGothic-Medium": "HY중고딕", "HYGothic-Extra": "HY견고딕", "HYMyeongJo-Medium": "HY신명조", "HYSinMyeongJo-Medium": "HY신명조",
    "HYSMyeongJo-Medium": "HY신명조", "HYMyeongJo-Extra": "HY견명조", "HYHeadLine-Medium": "HY헤드라인M", "HYGraphic-Medium": "HY그래픽M", "HYPMokGak-Bold": "HY목각파임B",
    "H2gtrE": "HY견고딕", "H2gtrM": "HY중고딕", "H2mjrE": "HY견명조", "H2mjsM": "HY신명조", "H2hdrM": "HY헤드라인M", "H2gprM": "HY그래픽M", "H2porM": "HY엽서M", "H2porL": "HY엽서L",
    "HYPost-Medium": "HY엽서M", "HYPost-Light": "HY엽서L", "HYGungSo-Bold": "HY궁서B", "HYShortSamul-Medium": "HY얕은샘물M",
    "NanumGothic": "나눔고딕", "NanumMyeongjo": "나눔명조", "NanumBarunGothic": "나눔바른고딕", "NanumSquare": "나눔스퀘어", "NanumGothicCoding": "나눔고딕코딩",
}
_LOOSE = ("휴먼명조", "휴먼고딕", "휴먼옛체", "휴먼편지체", "휴먼둥근헤드라인", "휴먼매직체", "휴먼모음T", "휴먼엑스포", "휴먼아미체", "신명조", "중고딕", "견고딕", "견명조", "한양신명조", "한양중고딕",
          "명조", "고딕")
_STYLE = re.compile(r"(?:(?<!semi)(?<!demi)(?<!extra)(?<!ultra)[ ,\-]*(?:bold|italic|oblique|regular|normal))+$", re.I)
_WORD = re.compile(r"[ ,\-]*(?:bold|italic|oblique|regular|normal)", re.I)


@lru_cache(None)
def _halves():
    """{name with only the lower half of each character left: name}. Some programs write Korean names into the PDF that way."""
    names_ = [*_KOREAN.values(), *_LOOSE, *installed(), *(n for n in _index() if re.search("[가-힣]", n))]
    out = {}
    for n in reversed([n for n in names_ if re.search("[가-힣]", n)]):
        for v in n.replace(" ", ""), n:
            out["".join(chr(ord(c) & 255) for c in v)] = n
    return out


@lru_cache(1024)
def real_name(pdf_name):
    """The font name written in the PDF, with a damaged Korean name restored. The subset tag is removed and a style such as ',Bold' is kept."""
    name = re.sub(r"^[A-Z]{6}\+", "", pdf_name)
    name = re.sub(r"-WinCharSet[0-9A-F]{4}(-[HV])?$", "", name)
    style = m[0] if (m := _STYLE.search(name)) else ""
    base = name[:len(name) - len(style)]
    if name.isascii() and name.isprintable():  # The halves can all happen to be ordinary characters, as in "D 1945"
        got = _halves().get(base) if len(base) >= 4 and not {_norm(name), _norm(base)} & _index().keys() else None
        return got + style if got else name
    for m in [None, *reversed([*_WORD.finditer(name, len(base))])]:  # A weight can be part of the font's own name, and a style can still follow it
        at = m.start() if m else len(name)
        if got := _halves().get(name[:at]):
            return got + name[at:]
    if not base or not all(ord(c) < 256 for c in base):
        return name
    raw = base.encode("latin1")
    for code in ("utf-8", "cp949"):
        try:
            got = raw.decode(code)
        except UnicodeDecodeError:
            continue
        if code == "utf-8" and not got.isascii() and all(ord(c) < 256 for c in got):  # Damaged twice
            return real_name(got + style)
        if got.isprintable() and re.search("[가-힣]" if code == "cp949" else "[\u0400-\uffff]", got):
            return got + style
    return name


def shown(pdf_name):
    """Font name to show on screen, in Korean if it has a Korean name. An empty string if the name cannot be read."""
    name = real_name(pdf_name)
    style = m[0] if (m := _STYLE.search(name)) else ""
    base = name[:len(name) - len(style)]
    korean = {_norm(k): v for k, v in [*((v, v) for v in _KOREAN.values()), *_KOREAN.items()]}
    base = korean.get(_norm(name)) or korean.get(_norm(base)) or base
    if not base.isprintable() or any(0x80 <= ord(c) < 0x100 for c in base) or re.fullmatch(r"(?:CIDFont|T|F|TT|C)\d*(?:\+F\d+)?|F\d+", base, re.I):
        return ""
    return base + (" 굵게" if "bold" in style.lower() and "bold" not in base.lower() else "")


@lru_cache(None)
def _own_names():
    """{normalised family name: name in the font list}"""
    return {_norm(n): n for n in reversed(installed())}


def _look_up(pdf_name, flags=0):
    """((path, index, whether it is the same font), whether only the weight is missing, so bold has to be drawn by thickening the outline)"""
    pdf_name = real_name(pdf_name)
    bold = bool(flags & 16) or "bold" in pdf_name.lower()
    n = _norm(pdf_name)
    for k in ([n, n + "bold"] if bold and "bold" not in n else [n]):
        if k in _index():
            return (*_index()[k], True), False
    if own := _own_names().get(n) or n.endswith("bold") and _own_names().get(n[:-4]):  # Some programs write the family name
        return (*by_menu(own, bold), True), bold and not installed()[own]["b"] and not installed()[own]["var"] and "bold" not in own.lower()
    if (m := re.fullmatch(r"(helvetica|times(?:roman)?|courier)(bold)?(oblique|italic)?", n)) and (k := _BASE[m[1]] + "bold" * bold + "italic" * bool(m[3] or flags & 2)) in _index():
        return (*_index()[k], False), False
    if n.endswith("bold") and n[:-4] in _index():  # Gulim, Dotum and Batang have no bold file, so programs thicken the regular one
        return (*_index()[n[:-4]], True), True
    serif = flags & 4 or any(w in n for w in ("batang", "myungjo", "myeongjo", "명조", "바탕", "serif", "times"))
    return (*by_menu("바탕" if serif and not bold else "맑은 고딕", bold), False), False


def match(pdf_name, flags=0):
    """Find a PC font by the font name written in the PDF. (path, index, whether it is the same font)"""
    return _look_up(pdf_name, flags)[0]


def thickened(pdf_name, flags=0):
    """Whether the PDF font is a bold made by thickening a font that has no bold file."""
    return _look_up(pdf_name, flags)[1]


@lru_cache(None)
def _families():
    return {tuple(f[k]): (n, k == "b") for n, f in reversed(installed().items()) for k in "br" if f[k]} | {(p, 0): (n, k == 1) for n, v in reversed(menu().items()) for k, p in enumerate(v) if p}


def family(path, idx=0):
    """(name in the font list, whether it is the bold one) of a font file. None if it is not in the list."""
    return _families().get((path, idx))


def _numbered(f):
    """For a font without glyph names, use numbers as names. Otherwise building names by searching the cmap backwards takes about 0.1 s."""
    if "glyf" in f and "post" in f and f["post"].formatType == 3:
        f.setGlyphOrder([".notdef", *(f"g{i}" for i in range(1, f["maxp"].numGlyphs))])
    return f


@lru_cache(64)
def tt(path, idx=0):
    from fontTools.ttLib import TTCollection, TTFont
    return _numbered(TTCollection(path).fonts[idx % THICK] if path.lower().endswith(".ttc") else TTFont(path))


@lru_cache(64)
def varied(path, idx=0):
    """For a variable-weight font, the value to use for regular or bold; otherwise empty. Used as is, Noto Sans KR comes out in its thinnest form."""
    f = tt(path, idx)
    return {a.axisTag: min(max(700 if idx >= THICK else 400, a.minValue), a.maxValue) if a.axisTag == "wght" else a.defaultValue for a in f["fvar"].axes} if "fvar" in f else {}


def ascent(path, idx=0):
    f = tt(path, idx)
    return f["hhea"].ascent / f["head"].unitsPerEm


def missing(text, path, idx=0):
    cmap = tt(path, idx).getBestCmap()
    return sorted({c for c in text if c != "\n" and ord(c) not in cmap})


@lru_cache(256)
def spare(path, idx=0):
    """Substitute font for Hangul, Hanja and symbols missing from the font. A bold font gets a bold substitute."""
    look = tt(path, idx)["OS/2"]
    return by_menu("맑은 고딕", idx >= THICK or look.usWeightClass >= 600 or bool(look.fsSelection & 32))


@lru_cache(4096)
def outline(c, path, idx=0):
    """Outline of one glyph. [(command, points)] in positions with 1em as 1, upward positive."""
    from fontTools.pens.recordingPen import DecomposingRecordingPen
    f = tt(path, idx)
    glyphs = f.getGlyphSet(location=varied(path, idx) or None)
    name = f.getBestCmap().get(ord(c))
    if not name:
        return []
    pen, k = DecomposingRecordingPen(glyphs), f["head"].unitsPerEm
    glyphs[name].draw(pen)
    return [(op, [p and (p[0] / k, p[1] / k) for p in ps]) for op, ps in pen.value]


def runs(text, path, idx=0):
    """Split characters into those the font has and lacks. [(text, font)] Missing ones use Malgun Gothic."""
    have, other = _table(path, idx)[0], _table(*spare(path, idx))[0]
    lack = {c for c in text if ord(c) not in have and ord(c) in other}
    if not lack:
        return [(text, (path, idx))]
    out = []
    for c in text:
        k = spare(path, idx) if c in lack else (path, idx)
        if out and out[-1][1] == k:
            out[-1][0].append(c)
        else:
            out.append(([c], k))
    return [("".join(s), k) for s, k in out]


class _Widths(dict):
    """{code point: width} of a variable font. Widths vary with weight, so only used characters are measured when needed."""

    def __init__(self, f, at):
        super().__init__()
        self.glyphs, self.cmap, self.upem = f.getGlyphSet(location=at), f.getBestCmap(), f["head"].unitsPerEm

    def __contains__(self, o):
        return o in self.cmap

    def get(self, o, default=None):
        if o not in self.cmap:
            return default
        if o not in self.keys():
            self[o] = self.glyphs[self.cmap[o]].width / self.upem
        return self[o]


@lru_cache(64)
def _table(path, idx=0):
    """({code point: width}, width of missing characters)"""
    f = tt(path, idx)
    hmtx, upem = f["hmtx"], f["head"].unitsPerEm
    none = hmtx[f.getGlyphOrder()[0]][0] / upem
    if at := varied(path, idx):
        return _Widths(f, at), none
    return {o: hmtx[n][0] / upem for o, n in f.getBestCmap().items()}, none


def width(text, path, idx=0):
    own, none = _table(path, idx)
    t = 0
    for c in text:
        w = own.get(ord(c))
        t += _table(*spare(path, idx))[0].get(ord(c), none) if w is None else w
    return t


def unknown(text, path, idx=0):
    """Characters that cannot be printed because even the substitute font lacks them."""
    return [c for c in missing(text, path, idx) if ord(c) not in _table(*spare(path, idx))[0]]


QUICK = False  # The preview uses whole fonts without subsetting to draw fast


def small(chars, path, idx=0):
    """Font containing only the characters used. Embedding a whole Korean font grows the file by over 10MB."""
    return _whole(path) if QUICK and not idx and not path.lower().endswith((".otf", ".ttc")) and not varied(path) else _cut("".join(sorted(set(chars))), path, idx)


@lru_cache(8)
def _whole(path):
    return fitz.Font(fontfile=path)


def _to_ttf(f):
    """Convert OTF outlines to TTF. A subset OTF with its own numbering (Pretendard) shows no glyphs in the PDF."""
    from fontTools.pens.cu2quPen import Cu2QuPen
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    from fontTools.ttLib import newTable
    order, shapes, out = f.getGlyphOrder(), f.getGlyphSet(), {}
    for n in order:
        pen = TTGlyphPen(None)
        shapes[n].draw(Cu2QuPen(pen, f["head"].unitsPerEm / 1000, reverse_direction=True))
        out[n] = pen.glyph()
    f["loca"], glyf = newTable("loca"), newTable("glyf")
    f["glyf"] = glyf
    glyf.glyphOrder, glyf.glyphs = order, out
    for g in out.values():
        g.recalcBounds(glyf)
    f["maxp"] = m = newTable("maxp")
    m.tableVersion, m.numGlyphs = 0x00010000, len(order)
    m.maxZones, m.maxTwilightPoints, m.maxStorage, m.maxFunctionDefs, m.maxInstructionDefs = 1, 0, 0, 0, 0
    m.maxStackElements, m.maxSizeOfInstructions, m.maxComponentElements, m.maxComponentDepth = 0, 0, 0, 0
    m.maxPoints = max((len(g.coordinates) for g in out.values() if g.numberOfContours > 0), default=0)
    m.maxContours = max((g.numberOfContours for g in out.values()), default=0)
    m.maxCompositePoints = m.maxCompositeContours = 0
    f["post"].formatType, f["post"].extraNames, f["post"].mapping, f["post"].glyphOrder = 2.0, [], {}, order
    for t in ("CFF ", "VORG"):
        if t in f:
            del f[t]
    f.sfntVersion = "\0\1\0\0"


@lru_cache(256)
def _cut(chars, path, idx):
    from fontTools import subset  # Importing at startup delays the window
    opt = subset.Options()
    opt.font_number = idx % THICK
    opt.layout_features = []
    opt.notdef_outline = True
    opt.hinting = False
    opt.drop_tables += ["MERG", "meta", "COLR", "CPAL", "CBDT", "CBLC", "SVG ", "sbix"]  # Colour bitmaps of emoji fonts are not used; keeping them makes subsetting slow
    f = subset.load_font(path, opt)
    for k in ("GSUB", "GPOS", "GDEF", "BASE", "JSTF", "kern"):  # Cut time spent reading tables that will not be used
        if k in f:
            del f[k]
    _numbered(f)
    s = subset.Subsetter(opt)
    s.populate(text="".join(sorted(set(chars))) + " ")
    s.subset(f)
    if at := varied(path, idx):
        from fontTools.varLib import instancer
        f = instancer.instantiateVariableFont(f, at, inplace=True)
        name = _plain(f["name"].getDebugName(1)) + ("-Bold" if idx >= THICK else "-Regular")  # So the same weight can be found when reopened and edited
        for i, s in ((4, name.replace("-", " ")), (6, name)):
            f["name"].names = [r for r in f["name"].names if r.nameID != i]
            f["name"].setName(s, i, 3, 1, 0x409)
    if "CFF " in f:
        _to_ttf(f)
    f["post"].isFixedPitch = 0  # In fonts like GulimChe with Latin half the width of Hangul, this flag makes all glyphs draw half width and overlap
    buf = io.BytesIO()
    f.save(buf)
    return fitz.Font(fontbuffer=buf.getvalue())
