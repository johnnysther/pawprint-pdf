"""Reads and applies the automatic calculations, input formats and value ranges of PDF forms made by other programs. No JavaScript is run; only the fixed standard
functions and simple expressions are read. What cannot be read is left alone."""
import re
import unicodedata
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, DecimalException, localcontext
from functools import lru_cache

import pymupdf as fitz

from . import fonts
from .engine import EditError, Mask, Text, _base, _box, _flags, _key, _nums, _on_layer, _over, _refs, _text_box, _value, drop_widgets, dump, fields_on, forget_fields, opened, over, page_lines
from .suggest import parse_date

RO, MULTI, SECRET = 1, 1 << 12, 1 << 13  # Flags recorded on a field (read-only, multiline, password)
LEAST = 4  # Smallest font size it can be shrunk to in order to fit a field
_STR = r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\''
_NOTE = re.compile(rf"({_STR})|/\*.*?\*/|//[^\r\n]*", re.S)
_ARG = re.compile(rf"\s*(?:({_STR})|([-+]?(?:\d+\.?\d*|\.\d+))|(true|false|null)\b|(new\s+Array\s*\(|\[)|([\])])|(,))", re.S)
_ESCAPE = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "v": "\v", "0": ""}


# ----- Reading scripts -----
def _text(s):
    """Quoted text with the quotes and backslash escapes removed."""
    return re.sub(r"\\(u[0-9A-Fa-f]{4}|x[0-9A-Fa-f]{2}|.)", lambda m: chr(int(m[1][1:], 16)) if len(m[1]) > 1 else _ESCAPE.get(m[1], m[1]), s[1:-1], flags=re.S)


def call(js):
    """(name, [values]) of a script that calls just one standard function starting with AF. None if anything else is present."""
    m = re.fullmatch(r"\s*(?:event\.value\s*=\s*)?(AF\w+)\s*\((.*)\)[\s;]*", _NOTE.sub(lambda m: m[1] or " ", js), re.S)
    if not m:
        return None
    out, stack, pos, s, ready = [], [], 0, m[2], True  # ready is whether a value is expected next
    while s[pos:].strip():
        t = _ARG.match(s, pos)
        if not t:
            return None
        pos = t.end()
        at = stack[-1][0] if stack else out
        if t[6]:
            if ready:
                return None
            ready = True
            continue
        if t[5]:
            if not stack or stack.pop()[1] != t[5]:
                return None
            ready = False
            continue
        if not ready:
            return None
        if t[4]:
            at.append([])
            stack.append((at[-1], "]" if t[4] == "[" else ")"))
            continue
        at.append(_text(t[1]) if t[1] else Decimal(t[2]) if t[2] else {"true": True, "false": False}.get(t[3]))
        ready = False
    return None if stack else (m[1], out)


_GET = rf"(?:this\s*\.\s*)?getField\s*\(\s*({_STR})\s*\)\s*\.\s*value(?!\w)"
_WORD_JS = re.compile(rf"\s*(?:(AFMakeNumber|Number|parseFloat)\s*\(\s*{_GET}\s*\)|{_GET}|(\d+\.?\d*|\.\d+)|([-+*/()]))", re.S)
_WORD_SFN = re.compile(r"\s*(?:([-+*/()])|((?:\\.|[^\s+\-*/()\\])+))", re.S)


def formula(js):
    """An expression made only of field names and arithmetic, converted to postfix order. [number, ("field", name), operator]. None if anything else is present.
    A field whose value is used as is, without converting to a number, is ("field", name, "text"). It may be text, so the field format is needed to tell whether +
    adds or concatenates."""
    toks, pos = [], 0
    if m := re.search(r"/\*+\s*BVCALC(.*?)EVCALC\s*\*+/", js, re.S):
        s, plain = m[1], True
    elif m := re.fullmatch(r"\s*event\s*\.\s*value\s*=(?!=)(.*?)[\s;]*", _NOTE.sub(lambda m: m[1] or " ", js), re.S):
        s, plain = m[1], False
    else:
        return None
    while s[pos:].strip():
        t = (_WORD_SFN if plain else _WORD_JS).match(s, pos)
        if not t:
            return None
        pos = t.end()
        if plain:
            w = t[2] and re.sub(r"\\(.)", r"\1", t[2], flags=re.S)
            toks.append(t[1] or (Decimal(w) if re.fullmatch(r"\d+\.?\d*|\.\d+", t[2]) else ("필드", w)))
        else:
            toks.append(t[5] or (Decimal(t[4]) if t[4] else ("필드", _text(t[2])) if t[1] else ("필드", _text(t[3]), "글")))
    out, ops, value, rank = [], [], False, {"+": 1, "-": 1, "*": 2, "/": 2, "~": 3}  # value is whether the previous token is a value; ~ is the sign-changing -
    for t in toks:
        if not isinstance(t, str):
            if value:
                return None
            out.append(t)
            value = True
        elif t == "(":
            if value:
                return None
            ops.append(t)
        elif t == ")":
            if not value:
                return None
            while ops and ops[-1] != "(":
                out.append(ops.pop())
            if not ops:
                return None
            ops.pop()
        elif not value:
            if t not in "+-":
                return None
            if t == "-":
                ops.append("~")
        else:
            while ops and ops[-1] != "(" and rank[ops[-1]] >= rank[t]:
                out.append(ops.pop())
            ops.append(t)
            value = False
    if not value or "(" in ops:
        return None
    return out + ops[::-1]


# ----- Numbers and dates -----
def number(s, sep=0, typed=True, money=""):
    """The number, if the whole text is a single number. Currency symbols, units and thousands separators are removed, and 10% is read as 0.1. If sep is 2 or 3, the
    comma is the decimal point."""
    s = unicodedata.normalize("NFKC", str(s)).strip().replace("\u2212", "-")
    if unit := unicodedata.normalize("NFKC", money).strip():
        s = s.replace(unit, "", 1).strip()
    m = re.fullmatch(r"([-(△▲+]?)\s*(?:[₩\\$€£¥]|KRW|USD|US\$)?\s*(-?)\s*(\d[\d.,']*|\.\d+)\s*([^\d.,]{0,4})", s)
    if not m or len(m[3]) > 40 or (m[1] == "(") != (")" in m[4]):
        return None
    b = m[3].replace("'", "")
    if sep in (2, 3) and ("," in b or typed and re.fullmatch(r"\d{1,3}(\.\d{3})+", b)):
        b = b.replace(".", "").replace(",", ".")
    b = b.replace(",", "")
    if b.count(".") > 1:
        return None
    n = Decimal(b)
    n = n / 100 if "%" in m[4] else n
    return -n if m[1] in ("-", "(", "△", "▲") and m[1] or m[2] else n


def plain(n):
    """Text for storing a number in a field. A non-terminating number such as 1/3 is cut to 15 significant digits."""
    if n != n.to_integral_value():
        with localcontext() as c:
            c.prec = 15
            n = +n
    s = format(n, "f")
    s = s.rstrip("0").rstrip(".") if "." in s else s
    return "0" if s in ("-0", "") else s


def _grouped(n, dec, sep):
    """A number of 0 or more rounded to dec decimal places, as text with separators."""
    with localcontext() as c:
        c.prec = 80
        s = format(n.quantize(Decimal(1).scaleb(-dec), ROUND_HALF_UP), ",f" if sep in (0, 2, 4) else "f")
    return s.translate(str.maketrans({2: {",": ".", ".": ","}, 3: {".": ","}, 4: {",": "'"}}.get(sep, {})))


_MONTHS = "January February March April May June July August September October November December".split()
_DAYS = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()
_PART = re.compile(r"\\(.)|(y{4}|yy|m{1,4}|d{1,4}|HH?|hh?|MM?|ss?|tt?)|(.)", re.S)
_DATES = ["m/d", "m/d/yy", "mm/dd/yy", "mm/yy", "d-mmm", "d-mmm-yy", "dd-mmm-yy", "yy-mm-dd", "mmm-yy", "mmmm-yy", "mmm d, yyyy", "mmmm d, yyyy", "m/d/yy h:MM tt", "m/d/yy HH:MM"]
_TIMES = ["HH:MM", "h:MM tt", "HH:MM:ss", "h:MM:ss tt"]


def stamp(d, fmt):
    """Date and time d written in format fmt."""
    h = d.hour % 12 or 12
    see = {"yyyy": f"{d.year:04d}", "yy": f"{d.year % 100:02d}", "mmmm": _MONTHS[d.month - 1], "mmm": _MONTHS[d.month - 1][:3], "mm": f"{d.month:02d}", "m": d.month,
           "dddd": _DAYS[d.weekday()], "ddd": _DAYS[d.weekday()][:3], "dd": f"{d.day:02d}", "d": d.day, "HH": f"{d.hour:02d}", "H": d.hour, "hh": f"{h:02d}", "h": h,
           "MM": f"{d.minute:02d}", "M": d.minute, "ss": f"{d.second:02d}", "s": d.second, "tt": "pm" if d.hour > 11 else "am", "t": "p" if d.hour > 11 else "a"}
    return "".join(m[1] or m[3] or str(see[m[2]]) for m in _PART.finditer(fmt))


@lru_cache(64)
def _pattern(fmt):
    """Regular expression that reads text written in format fmt, and the parts that appear in order."""
    kinds, out = [], ""
    for m in _PART.finditer(fmt):
        if t := m[2]:
            kinds.append(t)
            out += (r"(\d{4})" if t == "yyyy" else r"(\d{2})" if t == "yy" else "([A-Za-z]+)" if t in ("mmmm", "mmm", "dddd", "ddd") else "([AaPp][Mm]?|오전|오후)" if t[0] == "t" else r"(\d{1,2})")
        else:
            c = m[1] or m[3]
            out += r"\s*" if c.isspace() else re.escape(c)
    return re.compile(r"\s*" + out + r"\s*"), kinds


def moment(s, fmt):
    """Date and time written in text s. Tries format fmt first, otherwise reads common notations. None if unreadable."""
    now, (find, kinds) = datetime.now(), _pattern(fmt)
    v = {"y": now.year, "m": 1, "d": 1, "H": 0, "M": 0, "s": 0}
    try:
        if m := find.fullmatch(s):
            late = None
            for k, x in zip(kinds, m.groups()):
                if k == "yy":
                    v["y"] = int(x) + (2000 if int(x) < 50 else 1900)
                elif k in ("mmm", "mmmm"):
                    v["m"] = next(i for i, n in enumerate(_MONTHS, 1) if n[:3].lower() == x[:3].lower())
                elif k[0] == "t":
                    late = x[0].lower() == "p" or x == "오후"
                elif k not in ("ddd", "dddd"):
                    v[k[0].replace("h", "H")] = int(x)
            if late is not None:
                v["H"] = v["H"] % 12 + 12 * late
            return datetime(v["y"], v["m"], v["d"], v["H"], v["M"], v["s"])
        d = parse_date(s)
        if not d and re.search("[ymd]", fmt):
            return None
        t = re.search(r"(오전|오후)?\s*(\d{1,2})\s*[:시]\s*(\d{1,2})(?:\s*[:분]\s*(\d{1,2}))?\s*([AaPp][Mm])?", s)
        if not d and not t:
            return None
        h = int(t[2]) if t else 0
        if t and (t[1] or t[5]):
            h = h % 12 + 12 * (t[1] == "오후" or (t[5] or "").lower() == "pm")
        return datetime(*(d.timetuple()[:3] if d else (now.year, 1, 1)), h, int(t[3]) if t else 0, int(t[4] or 0) if t else 0)
    except (ValueError, StopIteration):
        return None


def _special(kind, s):
    """Text with separators inserted into a postal code (0, 1), a phone number (2) or a number written in three groups such as a resident registration number (3). If
    the digit count differs, it is left as typed."""
    n = re.sub(r"\D", "", s)
    if re.search(r"[^\d\s().+-]", s):
        return s
    if kind == 2 and n.startswith("0"):  # Starting with 0 means a domestic phone number
        m = re.fullmatch(r"(02|0\d\d)(\d{3,4})(\d{4})", n)
        return "-".join(m.groups()) if m else s
    cut = {0: {5: "{}", 9: "{}"}, 1: {9: "{:.5}-{}"}, 3: {9: "{:.3}-{}"}}.get(kind, {})
    if kind == 2:
        return f"({n[:3]}) {n[3:6]}-{n[6:]}" if len(n) == 10 else f"{n[:3]}-{n[3:]}" if len(n) == 7 else s
    if len(n) not in cut:
        return s
    return n if kind == 0 else f"{n[:5]}-{n[5:]}" if kind == 1 else f"{n[:3]}-{n[3:5]}-{n[5:]}"


def _masked(mask, s):
    """Typed text fitted to a mask such as 999-99-99999. 9 is a digit, A a letter, O a digit or letter, X any character. None if it does not fit."""
    fits = {"9": str.isdigit, "A": str.isalpha, "O": str.isalnum, "X": lambda c: True}
    for bare in (False, True):
        left, out = [c for c in s if not bare or c.isalnum()], []
        for c in mask:
            if c not in fits:
                out.append(c)
                if left and left[0] == c and not bare:
                    left.pop(0)
            elif left and fits[c](left[0]):
                out.append(left.pop(0))
            else:
                break
        else:
            if not left:
                return "".join(out)
    return None


# ----- Fields -----
class Field:
    """One form field. raw is the value stored in the file; the screen shows the formatted text (show)."""

    def __init__(self, name, x):
        self.name, self.x, self.kids, self.places = name, x, [], []  # places is [(page, rectangle, field name, number)]
        self.hidden = set()  # Names of those fields among them that are in places not visible on screen
        self.kind, self.raw, self.flags, self.align, self.opts = "", "", 0, "left", {}
        self.js, self.fmt, self.check, self.mask, self.range = {}, None, None, "", None
        self.was = set()  # Names of the fields the calculation used, before the expression was removed
        self.sum, self.uses, self.calc = None, [], False  # Expression, fields used in the calculation, whether it is filled by calculation

    @property
    def locked(self):
        """Reason it cannot be typed into. Empty text if it can."""
        return "calc" if self.calc else "read" if self.flags & RO and "C" not in self.js else ""  # A field that was filled by a calculation that cannot be read must accept typing

    def script(self, k):
        return call(self.js[k]) if k in self.js else None

    def learn(self):
        """Reads the format, range and expression."""
        f, k, v = (self.script(x) for x in "FKV")
        with_ = lambda a, *more: [*a, *more[len(a):]]
        if f:
            name, a = f
            if name == "AFNumber_Format":
                self.fmt = "number", with_(a, 2, 0, 0, 0, "", True)
            elif name == "AFPercent_Format":
                self.fmt = "percent", with_(a, 2, 0)
            elif name in ("AFDate_FormatEx", "AFTime_FormatEx") and a and isinstance(a[0], str):
                self.fmt = "date", a
            elif name in ("AFDate_Format", "AFTime_Format") and a and isinstance(a[0], Decimal) and 0 <= a[0] < len(t := _DATES if "Date" in name else _TIMES):
                self.fmt = "date", [t[int(a[0])]]
            elif name == "AFSpecial_Format" and a and isinstance(a[0], Decimal):
                self.fmt = "special", [int(a[0])]
        if self.fmt and self.fmt[0] in ("number", "percent"):
            a = self.fmt[1]
            if not all(isinstance(x, (int, Decimal)) for x in a[:4]) or len(a) > 4 and not isinstance(a[4], str):
                self.fmt = None
            else:
                a[:4] = map(int, a[:4])
                a[0] = min(max(a[0], 0), 20)
        self.check = "number" if self.fmt and self.fmt[0] in ("number", "percent") or k and k[0] in ("AFNumber_Keystroke", "AFPercent_Keystroke") else "date" if self.fmt and self.fmt[0] == "date" else None
        if k and k[0] == "AFSpecial_KeystrokeEx" and k[1] and isinstance(k[1][0], str):
            self.mask = k[1][0]
        if v and v[0] == "AFRange_Validate" and len(v[1]) == 4:
            low, a, high, b = v[1]
            a, b = (x if isinstance(x, Decimal) else number(x) if isinstance(x, str) else None for x in (a, b))
            self.range = (a if low else None, b if high else None)
        if "C" in self.js:
            c = self.script("C")
            if c and c[0] == "AFSimple_Calculate" and len(c[1]) == 2 and c[1][0] in ("SUM", "PRD", "AVG", "MIN", "MAX"):
                names = c[1][1]
                names = [s.strip() for s in names.split(",")] if isinstance(names, str) else names
                if isinstance(names, list) and names and all(isinstance(s, str) for s in names):
                    self.sum = c[1][0], [s for s in names if s]
            elif not c:
                self.sum = formula(self.js["C"])

    @property
    def sep(self):
        return self.fmt[1][1] if self.fmt and self.fmt[0] in ("number", "percent") else 0

    @property
    def money(self):
        return self.fmt[1][4] if self.fmt and self.fmt[0] == "number" else ""

    def num(self, raw):
        return number(raw, self.sep, False)

    @property
    def counts(self):
        """Whether the field takes only numbers."""
        return self.check == "number" or bool(self.range) or isinstance(self.sum, tuple)

    def show(self, raw):
        """(text, color) of the value with the format applied."""
        raw, color = str(raw or ""), "#000000"
        if self.opts:
            return next((k for k, v in self.opts.items() if v == raw), raw), color
        if not raw.strip() or not self.fmt:
            return raw, color
        kind, a = self.fmt
        if kind == "date":
            d = moment(raw, a[0])
            return stamp(d, a[0]) if d else raw, color
        if kind == "special":
            return _special(a[0], raw), color
        n = self.num(raw)
        if n is None:
            return raw, color
        try:
            if kind == "percent":
                return ("-" if n < 0 else "") + _grouped(abs(n * 100), a[0], a[1]) + "%", color
            s = _grouped(abs(n), a[0], a[1])
        except DecimalException:
            return raw, color
        low = n < 0 and any(c in "123456789" for c in s)
        s = a[4] + s if a[5] else s + a[4]
        if low:
            s = f"({s})" if a[2] in (2, 3) else "-" + s if a[2] == 0 else s
            color = "#ff0000" if a[2] in (1, 3) else color
        return s, color

    def seen(self, raw):
        """Value cut to only the digits shown on screen."""
        if not self.fmt:
            return raw
        n, raw = self.num(raw) if self.fmt[0] in ("number", "percent") else None, self.read(self.show(raw)[0])
        return "-" + raw if n is not None and n < 0 and raw not in ("", "0") and raw[0] != "-" else raw  # Some formats show negative numbers only in red

    def read(self, text, label=None):
        """Converts typed text to the value stored in the file. With label, raises EditError when it does not fit the format or range; without it, non-numbers count
        as empty."""
        s = str(text or "").strip()
        if not s:
            return ""
        if self.opts:
            return self.opts.get(s, s)
        if self.check == "date":
            d = moment(s, self.fmt[1][0])
            if not d:
                if label is None:
                    return s
                day = re.search("[ymd]", self.fmt[1][0])
                raise EditError(f"'{label}'에는 {'날짜를' if day else '시간을'} 입력하세요. (예: {stamp(datetime(2026, 12, 23, 14, 30), self.fmt[1][0])})")
            return stamp(d, self.fmt[1][0])
        if self.mask:
            t = _masked(self.mask, s)
            if t is None and label is not None:
                raise EditError(f"'{label}'에는 {self.mask.translate(str.maketrans('9AOX', '0AAA'))} 형식으로 입력하세요.")
            return t or s
        n = number(s, self.sep, True, self.money) if self.check or self.range else None
        if n is None:
            if self.check or self.range:
                if label is None:
                    return ""
                raise EditError(f"'{label}'에는 숫자를 입력하세요.")
            return s
        if label is not None and self.range:
            a, b = self.range
            if a is not None and n < a or b is not None and n > b:
                a, b = (x if x is None else self.show(plain(x))[0] for x in (a, b))
                raise EditError(f"'{label}'에는 {f'{a}~{b} 범위의' if a and b else f'{a} 이상의' if a else f'{b} 이하의'} 숫자를 입력하세요.")
        return plain(n)

    def items(self, place, raw, font):
        """Text needed to put the value in one place of this field. If the value is cleared, empty text is inserted as a mark of that. A field that was empty from
        the start is empty without a mark, but if it appears in several places it must be told apart from the values elsewhere.
        Hidden places get empty text that only records the value. Putting text there would show the hidden value on screen and in the page content."""
        from .blanks import Blank, items_for
        page, r, key, _ = place
        text, color = self.show(raw)
        if not text.strip():
            return [Text(page, r[0], r[1], "", font, group=key)] if self.raw or len(self.places) > 1 else []
        if key in self.hidden:
            return [Text(page, r[0], r[1], "", font, group=key, raw=str(raw))]
        b = Blank(page, (r[0] + 2, r[1], r[2] - 2, r[3]), self.name.split(".")[-1], "text", align=self.align)
        if not self.flags & MULTI:  # Shrink to the width so a number does not split onto two lines
            wide = fonts.width(text, *fonts.by_menu(font))
            if wide * LEAST > r[2] - r[0] - 4:  # A truncated value reads as a different value
                raise EditError(f"'{b.label}' 입력란에 내용이 모두 들어가지 않습니다. 내용을 줄여서 입력하세요.")
            b.size = max(LEAST, min(11, max(8, (r[3] - r[1]) * .62), (r[2] - r[0] - 4) / wide * .99 if wide else 11))
        out = items_for(b, text, font)
        for m in out:
            m.group, m.raw, m.color = key, str(raw), color
        return out


class Form:
    """A form with automatic calculations or input formats. fields holds only the related fields."""

    def __init__(self, fields, order):
        self.fields = fields
        self.order = order  # Calculation order
        self.keys = {p[2]: f for f in fields.values() for p in f.places if f.kind in ("Tx", "Ch")}
        self.unseen = {k for f in fields.values() for k in f.hidden}

    def raws(self, items, first=()):
        """Current value of each field: the value of the placed text if any, otherwise the value stored in the file. If a field appears in several places, the field
        in first is followed."""
        out, got = {n: f.raw for n, f in self.fields.items()}, {}
        for i in items:
            if isinstance(i, Text) and i.group in self.keys:
                got.setdefault(i.group, []).append(i)
        for k in sorted(got, key=lambda k: k in first):
            f = self.keys[k]
            out[f.name] = said(f, got[k])
        return out

    def run(self, raws, names):
        """New values {name: value} of the fields to recalculate when the values of names change. Does not modify raws."""
        raws, new, out = dict(raws), set(names), {}
        for n in self.order:
            f = self.fields[n]
            if new.isdisjoint(f.uses):
                continue
            blank = f.uses and not any(str(raws[u]).strip() for u in f.uses)
            out[n] = raws[n] = "" if blank and not f.raw else self._count(f, raws)
            new.add(n)
        return out

    def _count(self, f, raws):
        num = lambda n: self.fields[n].num(raws[n]) or Decimal(0)  # Empty or non-numeric values count as 0
        if isinstance(f.sum, list) and len(f.sum) == 1 and isinstance(f.sum[0], tuple) and len(f.sum[0]) == 3 and f.sum[0][1] in self.fields:  # Copy another field's value as is
            return raws[f.sum[0][1]]
        try:
            for t in f.sum if isinstance(f.sum, list) else ():
                if isinstance(t, tuple) and len(t) == 3 and any(str(raws[n]).strip() and self.fields[n].num(raws[n]) is None for n in self.find(t[1])):
                    return ""  # Text cannot be calculated with
            if isinstance(f.sum, tuple):
                way, v = f.sum[0], [num(n) for s in f.sum[1] for n in self.find(s)]
                if way == "PRD":
                    n = Decimal(1)
                    for x in v:
                        n *= x
                else:
                    n = {"SUM": sum, "AVG": lambda v: sum(v) / len(v), "MIN": min, "MAX": max}[way](v)
                return plain(Decimal(n))
            stack = []
            for t in f.sum:
                if isinstance(t, Decimal):
                    stack.append(t)
                elif isinstance(t, tuple):
                    stack.append(sum((num(n) for n in self.find(t[1])), Decimal(0)))
                elif t == "~":
                    stack.append(-stack.pop())
                else:
                    b, a = stack.pop(), stack.pop()
                    stack.append(a + b if t == "+" else a - b if t == "-" else a * b if t == "*" else a / b)
            return plain(stack[0])
        except DecimalException:  # Divided by 0
            return ""

    def find(self, name):
        return _find(self.fields, name)

    def settle(self, items, keys, font):
        """A new list from items with new values put in the fields keys, with calculated fields and other places of the same field brought in line.
        If a place to be changed has a covered part, the covered characters could be moved outside it, so nothing is changed and EditError is raised."""
        names, items = {self.keys[k].name for k in keys if k in self.keys}, list(items)
        if not names:
            return items
        raws = self.raws(items, keys)
        todo = {**{n: raws[n] for n in names if len(self.fields[n].places) > 1}, **self.run(raws, names)}
        for n, raw in todo.items():
            f = self.fields[n]
            for p in f.places:
                if p[2] in keys:
                    continue
                old = [k for k, i in enumerate(items) if getattr(i, "group", "") == p[2]]
                if (said(f, [items[k] for k in old]) if old else f.raw) == raw:
                    continue
                if p[2] not in f.hidden and any(isinstance(i, Mask) and i.page == p[0] and _box(i).intersects(p[1]) for i in items):
                    raise EditError(f"함께 바뀌는 '{n.split('.')[-1]}' 입력란에 가리거나 지운 부분이 있어 변경 사항을 적용하지 않았습니다. 해당 부분을 해제한 뒤 다시 시도하세요.")
                new, at = f.items(p, raw, font), old[0] if old else len(items)
                items = [i for k, i in enumerate(items[:at]) if k not in old] + new + [i for k, i in enumerate(items[at:], at) if k not in old]
        return items

    def drop(self, items, gone, font):
        """A new list with the field text gone deleted. A typed value is removed from the other places it appears too, then recalculated. Calculated values are not
        deleted."""
        names = {self.keys[k].name for k in {getattr(m, "group", "") for m in gone} if k in self.keys}
        typed = {p[2] for n in names if not self.fields[n].calc for p in self.fields[n].places}
        stay = {p[2] for n in names if self.fields[n].calc for p in self.fields[n].places}
        left = [i for i in items if getattr(i, "group", "") not in typed and (getattr(i, "group", "") in stay or not any(i is g for g in gone))]
        return self.settle(left, typed, font) if typed else left

    def retype(self, items, texts, font):
        """A new list changed to the fields {name: new text}."""
        items = list(items)
        for k, (s, label) in texts.items():
            f = self.keys[k]
            old = [n for n, i in enumerate(items) if getattr(i, "group", "") == k]
            at = old[0] if old else len(items)
            new = f.items(next(p for p in f.places if p[2] == k), f.read(s, label), items[at].font if old else font)
            items = items[:at] + new + [i for n, i in enumerate(items[at:], at) if n not in old]
        return self.settle(items, [*texts], font)


def said(f, ms):
    """Value of the text ms placed on field f. If the text was edited directly in the document, the edited text is read."""
    text = "".join("".join(m.text.split()) for m in ms)
    raw = ms[0].raw
    if raw and not text and ms[0].group in f.hidden:
        return raw
    return raw if raw and "".join(f.show(raw)[0].split()) == text else f.read("\n".join(m.text for m in ms))


def _find(fields, name):
    """Fields named name. If it is a parent name, all fields under it."""
    return [name] if name in fields else [n for n in fields if n.startswith(name + ".")]


def _tree(doc, a, s, whole=False):
    """The form's fields {full name: Field}. With whole, returns everything, including fields missing from the field list or with no place on any page."""
    out, seen, inner = {}, set(), set()  # inner is the names that have other fields under them
    todo = [(x, "", {}) for x in reversed(_refs_in(doc, a, s + "Fields"))]
    if whole:
        todo = [(x, f"?{x}", {}) for x in (*_refs_in(doc, a, s + "CO"), *(x for n in range(len(doc)) for x in fields_on(doc, doc.page_xref(n)))) if not _above(doc, x)] + todo
    while todo:
        x, up, was = todo.pop()
        if x in seen:
            continue
        seen.add(x)
        t, kids, own = _told(doc, x, "T"), _refs_in(doc, x, "Kids"), dict(was)
        for k in ("FT", "V", "DV", "Ff", "Q", "Opt"):
            if _key(doc, x, k)[0] != "null":
                own[k] = x
        name = up
        if t[0] == "string":
            name = f"{up}.{t[1]}" if up and up[0] != "?" else t[1]
            inner.add(up)
            out[name] = f = out.get(name) or Field(name, x)
        elif name in out or whole and name:
            f = out[name] = out.get(name) or Field(name, x)
        else:
            continue
        f.own = own if not hasattr(f, "own") or t[0] == "string" else f.own
        if _key(doc, x, "AA")[0] != "null":
            b, p = _base(doc, x, "AA")
            for k in "CFKV":
                if k not in f.js and (js := _script(doc, b, p + k)):
                    f.js[k] = js
        f.was |= {*filter(None, _told(doc, x, "YrUses")[1].split("\n"))}
        if _key(doc, x, "Subtype")[1] == "/Widget":
            f.kids.append(x)
        todo += [(k, name, own) for k in reversed(kids)]
    return {n: f for n, f in out.items() if f.kids or whole and n not in inner}


def _told(doc, x, key):
    """(type, value) recorded at key. Read even if the value is in another object. The type is string, name or null; anything else counts as null."""
    kind, v = _key(doc, x, key)
    if kind == "xref":
        n, m = int(v.split()[0]), fitz.mupdf
        if doc.xref_is_stream(n):
            return "string", _decoded(doc.xref_stream(n) or b"")
        o = m.pdf_resolve_indirect_chain(m.pdf_load_object(m.pdf_document_from_fz_document(doc), n))
        return ("string", m.pdf_to_text_string(o)) if m.pdf_is_string(o) else ("name", "/" + m.pdf_to_name(o)) if m.pdf_is_name(o) else ("null", "")
    return (kind, v) if kind in ("string", "name") else ("null", "")


def _decoded(raw):
    """Text written in a stream."""
    return raw.decode("utf-16", "replace") if raw[:2] in (b"\xfe\xff", b"\xff\xfe") else raw.decode("utf-8-sig", "replace")


def _refs_in(doc, x, key):
    return [int(n) for n in re.findall(r"(\d+) \d+ R", _value(doc, x, key))]


def _script(doc, x, key):
    b, p = _base(doc, x, key)
    kind, v = _told(doc, b, p + "JS")
    return v if kind == "string" else ""


def _details(doc, every, low):
    """Reads the type, stored value and format of each field. low is the text alignment recorded in the document."""
    for f in every.values():
        own = f.own
        f.kind = _told(doc, own["FT"], "FT")[1].lstrip("/") if "FT" in own else ""
        f.flags = int((_nums(_value(doc, own["Ff"], "Ff")) or [0])[0]) if "Ff" in own else 0
        kind, v = _told(doc, own["V"], "V") if "V" in own else ("null", "")
        f.raw = v.replace("\r\n", "\n").replace("\r", "\n") if kind == "string" else v.lstrip("/") if kind == "name" and v != "/Off" else ""
        q = _nums(_value(doc, own["Q"], "Q")) if "Q" in own else low
        f.align = {1: "center", 2: "right"}.get(int(q[0]) if q else 0, "left")
        f.learn()


def _sure(f, every):
    """Whether every + in the expression is certainly adding numbers. If either side may be text, it may be joining two texts.
    When the format does not tell, the values stored in the file are used. It is addition if the values to add and the result are all numbers and the result is not
    the two values written one after the other."""
    if isinstance(f.sum, tuple) or f.counts:
        return True
    own = [every[n] for t in f.sum if isinstance(t, tuple) for n in _find(every, t[1])]
    if all(x.num(x.raw) is not None for x in (f, *own)) and "".join(x.raw for x in own) != f.raw:
        return True
    counts = lambda x: x.counts or isinstance(x.sum, list) and x.sum[-1] in ("-", "*", "/", "~")  # The result of a multiplication or subtraction is always a number
    stack = []
    for t in f.sum:
        if not isinstance(t, str):
            stack.append(isinstance(t, Decimal) or len(t) == 2 or all(counts(every[n]) for n in _find(every, t[1])))
        elif t == "~":
            stack[-1] = True
        else:
            b, a = stack.pop(), stack.pop()
            if t == "+" and not (a and b):
                return False
            stack.append(True)
    return True


def _hidden(doc, w, page, off):
    """Whether field w is not visible on screen: it is hidden, has no size, lies outside the page or is on a turned-off layer."""
    r = w.rect * page.rotation_matrix
    return bool(_flags(doc, w.xref) & 34) or min(r.width, r.height) < 1 or not r.intersects(page.rect) or _on_layer(doc, w.xref, off)


def _spots(doc, only=None):
    """Fields on each page {number: (page, rectangle on screen, whether visible on screen)}. With only, just those numbers are looked at."""
    off, out = _off(doc), {}
    for n in range(len(doc)):
        on = fields_on(doc, doc.page_xref(n))
        if on and (only is None or not only.isdisjoint(on)):
            page = doc[n]
            for w in page.widgets() or []:
                if only is None or w.xref in only:
                    out[w.xref] = n, fitz.Rect(w.rect) * page.rotation_matrix, not _hidden(doc, w, page, off)
    return out


def _spot_key(n, r):
    """Name of a field. Same as Blank.key."""
    return f"{n}:{r[0]:.0f}:{r[1]:.0f}"


def read(doc):
    """The document's automatic calculations and input formats. None if there are none."""
    every, a, s = _all(doc)
    if not any(f.js for f in every.values()):
        return None
    whose = {x: f.name for f in every.values() for x in (f.x, *f.kids)}
    if not any(f.sum or f.fmt or f.check or f.mask or f.range for f in every.values()):
        return None
    sums = {}
    for n in dict.fromkeys([*(whose[x] for x in _refs_in(doc, a, s + "CO") if x in whose), *every]):
        f = every[n]
        if f.sum and f.kind == "Tx":
            got = [_find(every, x) for x in _names(f)]
            if all(got) and _sure(f, every):  # A calculation that uses a missing field cannot give a correct value
                f.uses = [y for ys in got for y in ys]
                sums[n] = f
    order, left = [], dict(sums)
    wait = {n: {u for u in f.uses if u in sums} for n, f in sums.items()}
    then = {}
    for n, us in wait.items():
        for u in us:
            then.setdefault(u, []).append(n)
    ready = [n for n in left if not wait[n]]
    while ready:  # Count in order, starting from the values used in calculations. Circular references and whatever hangs on them remain to the end, so they are not calculated
        n = ready.pop(0)
        order.append(n)
        for k in then.get(n, ()):
            wait[k].discard(n)
            if not wait[k]:
                ready.append(k)
    for n in order:
        sums[n].calc = True
    need = {u for n in order for u in sums[n].uses}
    fields = {n: f for n, f in every.items() if (f.calc or n in need or f.fmt or f.check or f.mask or f.range) and not f.flags & SECRET}
    at = {x: f for f in fields.values() for x in f.kids}
    for f in fields.values():
        if f.kind == "Ch" and "Opt" in f.own:
            f.opts = _choices(doc, f.own["Opt"])
    taken = set()
    for x, (n, r, shown) in sorted(_spots(doc, at.keys()).items(), key=lambda i: not i[1][2]):
        f, k = at[x], _spot_key(n, r)
        if k in taken:  # A hidden field is sometimes laid over the same place as a visible one
            k += f":x{x}"
        taken.add(k)
        f.places.append((n, tuple(r), k, x))
        if not shown:
            f.hidden.add(k)
    for f in fields.values():
        f.places.sort(key=lambda p: p[0])
    return Form(fields, order)


def _off(doc):
    """Numbers of the turned-off layers."""
    from .ops import _hidden_layers
    return _hidden_layers(doc) if _key(doc, doc.pdf_catalog(), "OCProperties")[0] != "null" else ()


def _choices(doc, x):
    """{shown text: value to store} of a field chosen from a list. Not included if the two are the same."""
    m = fitz.mupdf
    o, out = m.pdf_dict_gets(m.pdf_load_object(m.pdf_document_from_fz_document(doc), x), "Opt"), {}
    for i in range(m.pdf_array_len(o)):
        one = m.pdf_array_get(o, i)
        if m.pdf_array_len(one) == 2:
            v, k = (m.pdf_to_text_string(m.pdf_array_get(one, j)) for j in (0, 1))
            out[k] = v
    return out


# ----- Saving -----
def _above(doc, x):
    """Parent levels of object x."""
    out = []
    while (x := next(iter(_refs(doc, x, "Parent")), 0)) and x not in out:
        out.append(x)
    return out


def _heads(doc, f):
    """Objects to write the value of field f to. There are several in documents that write a field of the same name separately on each page."""
    return [f.x, *(x for x in f.kids if x != f.x and f.x not in _above(doc, x))]


def set_value(doc, f, raw):
    """Writes the value into the field. A value recorded on a parent field is inherited by other fields too, so it is not touched."""
    heads = _heads(doc, f)
    for x in {f.x, *f.kids}:
        for k in ("V", "RV", "I"):
            doc.xref_set_key(x, k, "null")
    for x in heads:
        doc.xref_set_key(x, "V", fitz.get_pdf_str(raw))


def keep(data, items):
    """Puts the values filled into fields that have calculations or formats into the field rather than the page content. (new content, remaining ones). Calculation
    keeps working when the saved file is opened in another program.
    Text that a redaction overlaps or that was moved outside the field is passed on."""
    if not any(isinstance(i, Text) and i.group.count(":") == 2 for i in items):
        return data, items
    with opened(data) as doc:
        form = read(doc)
        if not form:
            return data, items
        mine = {}
        for i in items:
            if isinstance(i, Text) and i.group in form.keys:
                mine.setdefault(i.group, []).append(i)
        if not mine:
            return data, items
        free = [i for i in items if getattr(i, "group", "") not in mine]
        hit = lambda p: any(i.page == p[0] and (_box(i).intersects(p[1]) if isinstance(i, Mask) else p[2] not in form.unseen and over(i, fitz.Rect(p[1]))) for i in free)  # An invisible field looks the same even when a pen stroke or stamp overlaps it
        inside = lambda p: all(not m.text.strip() or (fitz.Rect(p[1]) + (-3, -3, 3, 3)).contains((_text_box(m).tl + _text_box(m).br) / 2) for m in mine.get(p[2], ()))
        lost, done, jobs = {f.name for f in form.fields.values() if any(map(hit, f.places))}, set(), []
        for f in {form.keys[k].name: form.keys[k] for k in mine}.values():
            if f.name in lost or not all(map(inside, f.places)):
                lost.add(f.name)
                continue
            first = next(p for p in f.places if p[2] in mine)
            raw = said(f, mine[first[2]])
            for p in f.places:
                if p[2] in f.hidden:  # For invisible places it is enough to keep just the value
                    doc.xref_set_key(p[3], "AP", "null")
                else:
                    jobs.append((p, mine[p[2]] if p[2] in mine else f.items(p, raw, mine[first[2]][0].font)))
            done |= {p[2] for p in f.places}
            set_value(doc, f, raw)
        if not done:
            return data, items
        if jobs:
            _draw(doc, jobs)
        forget_fields(doc)
        return dump(doc), [i for i in items if not (isinstance(i, Text) and i.group in done)]


def _names(f):
    """Names of the fields used in an expression. For scripts that cannot be read, quoted text is treated as names."""
    return _quoted(f.js.get("C", "")) if not f.sum else f.sum[1] if isinstance(f.sum, tuple) else [t[1] for t in f.sum if isinstance(t, tuple)]


def _quoted(js):
    return [w.strip() for m in re.finditer(_STR, js) for w in (_text(m[0]), *_text(m[0]).split(",")) if w.strip()]


def _all(doc, whole=False):
    """(fields, the form's positions a and s) if there is a form."""
    root = doc.pdf_catalog()
    if _key(doc, root, "AcroForm")[0] == "null":
        return {}, 0, ""
    a, s = _base(doc, root, "AcroForm")
    every = _tree(doc, a, s, whole)
    _details(doc, every, _nums(_value(doc, a, s + "Q")))
    return every, a, s


def counted(doc):
    """For each calculated field, the fields it uses. None if the document has no calculation script. Read before deleting fields and passed to uncount."""
    every = _all(doc)[0]
    return {n: {u for w in _names(f) for u in _find(every, w)} for n, f in every.items()} if any("C" in f.js for f in every.values()) else None


def uncount(data, uses):
    """Content with calculations that use vanished fields removed from the file. If left in, other viewers recalculate without that value. uses is what counted
    returned before the fields were deleted."""
    with opened(data) as doc:
        alive, a, s = _all(doc)
        stop = [f for n, f in alive.items() if uses.get(n, set()) - alive.keys()]
        for f in stop:  # If the place where that field was is covered later, what was connected to it must be known
            doc.xref_set_key(f.x, "YrUses", fitz.get_pdf_str("\n".join(sorted(uses[f.name]))))
        _unscript(doc, stop, a, s)
        return dump(doc) if stop else data


def _unscript(doc, fields, a, s):
    """Removes the expressions from the fields."""
    out = {x for f in fields for x in (f.x, *f.kids)}
    for x in out:
        if _key(doc, x, "AA")[0] != "null":
            b, p = _base(doc, x, "AA")
            doc.xref_set_key(b, p + "C", "null")
    if out:
        doc.xref_set_key(a, s + "CO", "[" + " ".join(f"{x} 0 R" for x in _refs_in(doc, a, s + "CO") if x not in out) + "]")


def _covered(data, spots, every, items):
    """Names of fields whose characters a redaction touches. Fields also visible uncovered elsewhere are excluded. Text written over a redaction after covering is
    visible."""
    masks, late, letters = [(k, i, _box(i)) for k, i in enumerate(items) if isinstance(i, Mask)], {}, {}
    for k, i in enumerate(items):
        if isinstance(i, Text) and i.group and i.text.strip():
            late.setdefault(i.group, []).append((k, _text_box(i)))
    with opened(data) as only:  # Read without the page content so it does not mix with text printed inside the field
        for n in {i.page for _, i, _ in masks if i.page < len(only)}:
            only.xref_set_key(only.page_xref(n), "Contents", "null")
            letters[n] = [c["r"] for ln in page_lines(only[n]) for c in ln if not c["c"].isspace()]

    def touched(f, x):
        n, r, _ = spots[x]
        on = [(k, m) for k, i, m in masks if i.page == n and _over(r, m)]
        rs = late.get(_spot_key(n, r)) or on and ([(-1, q) for q in letters[n] if (q.tl + q.br) / 2 in r] or [(-1, r)] * bool(f.raw))
        return any(k > at and _over(q, m) for k, m in on for at, q in rs)
    return {n for n, f in every.items() if (xs := [x for x in f.kids if x in spots and spots[x][2]]) and all(touched(f, x) for x in xs)}


def _reach(doc, data, items):
    """Covered fields and the fields connected to them. (fields, the form's positions a and s, fields on pages, visible fields, covered fields, connected fields).
    Nothing covered means nothing connected."""
    every, a, s = _all(doc, True)
    spots, to, blind = _spots(doc), {}, set()  # to is {field: fields that its value moves to}, blind is the fields with scripts that cannot be read
    shown = {n for n, f in every.items() if any(x in spots and spots[x][2] for x in f.kids)}
    covered = _covered(data, spots, every, items)
    link = lambda u, n: to.setdefault(u, set()).add(n)
    for n, f in every.items():
        got = [(w, _find(every, w)) for w in _names(f)]
        for u in f.was | {u for _, us in got for u in us}:
            link(u, n)
        for k, js in f.js.items():
            if not (f.sum and all(us for _, us in got) if k == "C" else call(js)):
                blind.add(n)
                for u in (u for w in _quoted(js) for u in _find(every, w)):
                    link(n, u)
    seeds = covered | {u for f in every.values() for u in f.was - every.keys()}
    todo = [*seeds]
    while todo:  # A hidden value used in calculating a covered value can also reveal the covered value
        n = todo.pop()
        more = {u for u, ns in to.items() if n in ns and u in every and u not in shown} - seeds
        seeds |= more
        todo += more
    far = seeds | (blind - shown if seeds else set())
    while more := {n for u in far for n in to.get(u, ())} - far:
        far |= more
    return every, a, s, spots, shown, covered, (far & every.keys()) - covered


def veil(data, items):
    """In a document with covered or erased content, removes from the fields whatever could reveal the covered values. Must be done before flattening field
    appearances into the page content, so it does not remain in the flattened text either.
    Fields not connected to a covered field are left unchanged. A connected field, if visible, loses its expression and keeps its value only to the digits its format
    shows; if invisible, it is emptied. Invisible fields are emptied even when the connection is unknown."""
    from .fieldedit import _write
    with opened(data) as doc:
        every, a, s, spots, shown, covered, linked = _reach(doc, data, items)
        if not covered and not linked:
            return data
        jobs, turns, bare = [], {}, covered | linked - shown
        for f in (every[n] for n in linked if every[n].kind != "Sig"):
            for x in {f.x, *f.kids}:
                for k in ("DV", "RV", "YrUses") if f.name in shown else ("V", "DV", "RV", "I", "AP", "AS", "AA"):
                    doc.xref_set_key(x, k, "null")
            raw = f.seen(f.raw)
            if f.name in shown and raw != f.raw:
                set_value(doc, f, raw)
                for x in (x for x in f.kids if x in spots):
                    try:
                        r, ms, turns[x] = _write(doc, f, x, f.show(raw)[0])
                        jobs.append(((spots[x][0], tuple(r), "", x), ms))
                    except EditError:  # Saving must go on even if it does not go in. Without an appearance, the viewer draws from the value
                        doc.xref_set_key(x, "AP", "null")
        _unscript(doc, [every[n] for n in linked], a, s)
        for f in (every[n] for n in covered):  # If a covered field is also in an invisible place, remove it from there
            dark = {x for x in f.kids if x not in spots or not spots[x][2]}
            for n in {spots[x][0] for x in dark if x in spots}:
                drop_widgets(doc[n], lambda w: w.xref in dark)
            for x in dark - spots.keys():
                doc.update_object(x, "<<>>")
            if f.x not in f.kids:
                doc.xref_set_key(f.x, "Kids", "[" + " ".join(f"{x} 0 R" for x in f.kids if x not in dark) + "]")
        needs = {y for n, f in every.items() if n not in bare for x in _heads(doc, f) if _key(doc, x, "V")[0] == "null" for y in _above(doc, x)}
        for y in {y for n in covered | linked for y in _above(doc, every[n].x)} - needs:  # Old value left on a parent field that no field inherits
            for k in ("V", "DV", "RV"):
                doc.xref_set_key(y, k, "null")
        if jobs:
            _draw(doc, jobs, turns)
        return dump(doc)


def round_off(data, items, stay):
    """When flattening items other than stay into the page content, if there is a redaction being flattened, the text that remains (stay) also follows the same rules
    as veil. A flattened redaction cannot be deleted, and once flattened the connection can no longer be known.
    Redactions that remain can be deleted later, so they are not counted. veil removes their values from the copy when saving."""
    left, kept = [m for m in stay if isinstance(m, Text) and m.raw], {id(m) for m in stay}
    baked = [i for i in items if not isinstance(i, Mask) or id(i) not in kept]
    if left and any(isinstance(i, Mask) for i in baked):
        with opened(data) as doc:
            linked, form = _reach(doc, data, baked)[-1], read(doc)
        for m in left:
            f = form and form.keys.get(m.group)
            if f and f.name in linked:
                m.raw = f.seen(m.raw) if m.text.strip() else ""


def _draw(doc, jobs, turns={}):
    """Draws [(position, texts)] for each field into its appearance. If turns has {number: angle}, that field's text was written upright at (0, 0), so it is rotated
    by that much."""
    from .engine import _put
    m, used = fitz.mupdf, {}
    for _, ms in jobs:
        for i in ms:
            for s, k in fonts.runs(i.text.replace("\n", ""), *fonts.by_menu(i.font, i.bold)):
                used.setdefault(k, set()).update(s)
    small = {k: fonts.small(c, *k) for k, c in used.items()}
    pdf = m.pdf_document_from_fz_document(doc)
    with fitz.open() as t:
        for (n, *_), ms in jobs:
            r = doc[n].rect
            page = t.new_page(width=r.width, height=r.height)
            for i in ms:
                if i.text.strip():
                    _put(page, i, small)
        graft = m.pdf_new_graft_map(pdf)
        for k, ((n, r, _, x), _) in enumerate(jobs):
            page, at = t[k], doc[n]
            box = fitz.Rect(_nums(_value(doc, x, "Rect"))[:4]).normalize()
            turn = fitz.Matrix(turns[x]) if x in turns else page.transformation_matrix * at.derotation_matrix * fitz.Matrix(1, -1)  # Convert the direction on screen to the direction before the page was rotated
            now = fitz.Rect(r) * page.transformation_matrix * turn
            turn = turn * fitz.Matrix(1, 0, 0, 1, -now.x0, -now.y0)  # With a cropped area the position reported by the engine is off, so fit to the field rectangle
            w, h = box.width, box.height
            b, s = _base(doc, x, "MK") if _key(doc, x, "MK")[0] != "null" else (x, "MK/")
            back, edge = (_paint(_nums(_value(doc, b, s + c))) for c in ("BG", "BC"))
            line = (_nums(_value(doc, x, "BS/W")) or [*_nums(_value(doc, x, "Border"))[2:3], 1])[0]
            out = (f"q {back[0]} 0 0 {w:g} {h:g} re f Q\n" if back else "") + (f"q {edge[1]} {line:g} w {line / 2:g} {line / 2:g} {w - line:g} {h - line:g} re S Q\n" if edge and line > 0 else "")
            out = out.encode() + b"/Tx BMC\nq 0 0 %g %g re W n %g %g %g %g %g %g cm\n" % (w, h, *turn) + (page.read_contents() or b"") + b"\nQ\nEMC\n"
            y = doc.get_new_xref()
            doc.update_object(y, f"<</Type/XObject/Subtype/Form/FormType 1/BBox[0 0 {w:g} {h:g}]/Resources<<>>>>")
            doc.update_stream(y, out)
            res = m.pdf_dict_gets(m.pdf_load_object(m.pdf_document_from_fz_document(t), page.xref), "Resources")
            if m.pdf_is_dict(res):
                m.pdf_dict_puts(m.pdf_load_object(pdf, y), "Resources", m.pdf_graft_mapped_object(graft, res))
            doc.xref_set_key(x, "AP", f"<</N {y} 0 R>>")


def _paint(v):
    """(fill command, stroke command) for the numbers that specify a color. None if there is no color."""
    op = {1: ("g", "G"), 3: ("rg", "RG"), 4: ("k", "K")}.get(len(v))
    return op and tuple(" ".join(f"{x:g}" for x in v) + " " + o for o in op)
