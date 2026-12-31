"""Create a new document from a form. Fill in the fields and it becomes a PDF on the spot. Your own PDF can also be saved as a form and reused."""
import json
from decimal import ROUND_HALF_UP, Decimal
import os
import re
import shutil
from dataclasses import asdict
from datetime import date
from pathlib import Path

import pymupdf as fitz

from . import blanks, fonts
from .engine import EditError, dump, opened, render
from .formset import BLANK, F, FORMAL, FORMS, GROUPS, POPULAR, TABS, Field, find  # noqa: F401
from .suggest import _MOST, _amount, bad_date, date_text, digits, hangul_money, hanja_money, kind_of, parse_date, period, plain, quantity, resident, vague_date

W, H, M = 595.28, 841.89, 60
_JOSA = {"은": ("은", "는"), "이": ("이", "가"), "을": ("을", "를"), "과": ("과", "와"), "으로": ("으로", "로")}


def josa(s):
    """Particle matching the final consonant; fixes places written like Hong Gildong{eun}. After parentheses, follows the word before them."""
    def pick(m):
        before = re.sub(r"(\([^()]*\)|['\"’”)\]\s])+$", "", s[:m.start()] + m[1])
        last = before[-1] if before else m[1]
        c = ord(last) - 0xAC00
        tail = c % 28 if 0 <= c < 11172 else {"0": 21, "1": 8, "3": 16, "6": 1, "7": 8, "8": 8}.get(last, 0)  # Digits follow their spoken sound: yeong, il, sam, yuk, chil and pal end in a consonant
        a, b = _JOSA[m[2]]
        return m[1] + (b if not tail or m[2] == "으로" and tail == 8 else a)
    return re.sub(r"\s\{(은|이|을|과|으로)\}", r" \1", re.sub(r"(\S)\{(은|이|을|과|으로)\}", pick, s))


ORG_KEYS = {"회사명", "대표자", "사업자번호", "법인번호", "주소", "전화", "팩스", "이메일", "계좌", "오늘", "오늘 영문"}
_POST = r"(대표이사|대표|이사장|이사|회장|사장|원장|소장|센터장|관장|교장|총장|단장|지점장|본부장|팀장|실장|국장|부장|과장|차장|청장|구청장|위원장|조합장|도지사|대리|주임|교수|목사|장로|집사|권사|전도사|간호사|담당자)"
# Words treated as titles only when spaced from the name; joined, they may be an organisation name like gamsawon (audit board)
_JOB = (r"(감사|의장|상무|전무|매니저|수석|책임|선임|신부|박사|선생|[가-힣]{0,4}(변호|회계|세무|노무|법무|변리|행정|관세|의|(?<!제)약|조무|복지|보호|상담|치료|영양|조리|교|강|선교|기)사"
        r"|(연구|회|위|사|직|임직|팀|조합|공무|국회의)원)")
# Two or three characters with the surname first; up to four with a two-character surname
_WHO = "((남궁|황보|제갈|선우|독고|사공|서문)[가-힣]{1,2}|[김이박최정강조윤장임한오서신권황안송전홍유고문양손배백허남심노하곽성차주우구민류나진지엄채원천방공현함변염여추도소석선설마길연위표명기반왕금옥육인맹제모탁국용은편][가-힣]{1,2})"
_WHO3 = _WHO.replace("[가-힣]{1,2})", "[가-힣]{2})")  # Three-character name with a one-character surname; used so technical director or co-CEO is not taken as a person's name
# Words that are organisations, not names, even after a title
_PLACE = (r"(교회|성당|사무[실소국]|센터|협회|협의회|연합회?|연맹|노조|조합|학교|대학|학원|병원|의원|회사|법인|재단|회의|총회|지회|위원회|동호회|동문회|모임|본부|지부|신협|캠프|아파트|식당|휴게실|연구[실소]"
          r"|운전|전문|교육|학습)$")
_NAME = r"(?!\S*" + _PLACE + r")[가-힣]{2,4}$"
# Words that are organisations or companies, not titles, even after a name
_FIRM = (r"((본|지|회|상|공|여행|출판|신문|건설|방송|통신|항공|운송|제작|대행|시행|시공|협력|계열|납품|기획|인쇄|보험|카드|증권|운용|신탁|용역)사"
         r"|(병|학|법|대학|요양|유치|교육|연수|수련|문화|진흥|개발|기술|정보|평가|인증|복지|의료|보육|양로|고아|감사|공|농|화|정|식물|동물|수목|기도|수도|서|조리|의)원)$")
# Words used in organisation and company names. Kim Hak-won and Lee Byeong-won are names, so second-line words need two more characters before them
_ORG = (r"어린이집|유치원|금고$|(경찰|소방|세무)서$|(보건|파출|등기|사무)소$|우체국|(도서|복지|박물|미술|체육)관$|성당|대표회의$|아파트$|마트$|^(법원|국회)$|(^|[가-힣]{2})[농수신축]협"
        r"|[가-힣A-Z]{2}(의원|약국|학원|법원|법인|상회|테크|시스템|솔루션|코리아|그룹|푸드|식당|호텔|미디어|디자인|엔지니어링|무역|유통|물류|제약|화학|증권|보험|병원|공사|공단|재단|산업|건설|전자|기획)$")


def honor(name):
    """Honorific after the recipient: gwijung for companies and organisations, gwiha for individuals."""
    s = name.strip()
    if not s or re.search(r"(귀하|귀중|님|貴下|貴中)$", s):
        return ""
    if re.search(rf"(^|[\s가-힣]){_POST}($|\s+{_NAME})|(^|\s){_POST}{_WHO3}$", s):  # With a title, it is addressed to a person even if they belong to a company
        return "귀하"
    if re.search(rf"(^|\s){_JOB}($|\s+{_NAME})|(^|\s){_WHO3}\s+((?!\S*{_FIRM})[가-힣]{{2,6}}[사원]|[시도군구]?의원)$", s):
        return "귀하"
    org = _ORG + "|" + _PLACE + r"|주식회사|유한회사|합자회사|합명회사|\(주\)|㈜|\(유\)|\((재|사)\)|법인|협회|조합|학교|대학|병원|은행|센터|공사|공단|재단|교회|성당|상사|물산|산업|건설|전자|기획|연구소|위원회|[가-힣]{2,}(시|군|구|도)?청$|[가-힣](부|처|청|원|팀|과|실|국|회|사)$|(Co\.|Ltd|Inc|Corp)"
    person = re.fullmatch(_WHO, re.sub(r"\s", "", s)) and not re.search(_ORG + r"|주식회사|㈜|\(주\)|상사|물산|협회|은행|센터|학교|교회|조합|대학|연구소|[팀청과]$|^(교육|총무|인사|영업|재무|기획|법무|국방|외교|환경)부$|^감사원$", s)
    return "귀하" if person or not re.search(org, s) else "귀중"


_TEL = r"[\d\s().+-]{7,}([(（]?\s*(내선|직통|개인|본인|회사|사무실|집|자택|휴대폰|휴대전화|핸드폰)[^,]*)?|\S+@\S+|내선.*"


def _person(s):
    """2 if a person's name, 1 if it could be a department or a name, like hongbobu (PR department) or Kim Mun-hoe, 0 if not a name. Leading numbers, trailing titles and
    parentheses are ignored."""
    s = re.sub(r"^\d+\s*[.)]|\([^()]*\)", "", s).strip()
    if re.fullmatch(f"{_POST}|{_JOB}", s) or not re.fullmatch(rf"{_WHO}\s*(님|씨)?|{_WHO3}(\s+\S*)?({_POST}|{_JOB})", s):
        return 0
    return 1 if re.search(r"(부|반|회|점|팀|과|실|처|구|조|대)$|" + _PLACE, s) or re.fullmatch(_WHO, s) and honor(s) == "귀중" else 2


def people(text):
    """Attendee roster as [[name, affiliation, contact, other]]. One person per line; after a comma or tab come affiliation and contact."""
    about = lambda s: not _person(s) and (re.search(r"[\d@]|(부|반|회|점|구역)$", s) or re.fullmatch(f"{_POST}|{_JOB}", s) or honor(s) == "귀중")
    rows = [[x.strip() for x in re.split(r"[,\t]", ln)] for ln in text.split("\n") if ln.strip(" ,\t")]
    one = [x for x in rows[0] if x] if len(rows) == 1 else []
    who = [_person(x) for x in one[1:]]
    if len(one) > 2 and not any(map(about, one[1:])) and 2 in who and sum(map(bool, who)) * 2 > len(who):  # If it is all one line with nothing resembling an affiliation or contact, it is just names listed in a row
        return [[x] for x in one]
    for r in rows:
        while len(r) > 1 and not r[-1]:  # Copying empty columns too from Excel leaves empty values at the end
            r.pop()
        if len(r) == 2 and re.fullmatch(_TEL, r[1]):  # Only a contact, no affiliation
            r.insert(1, "")
    return rows


def signing(text):
    """Signers. One per line; names listed with commas on one line are split. Words that are only a title or company name, as in 'Hong Gildong, chairman' or 'Ganada Co.,
    Ltd., CEO Hong Gildong',
    are grouped with the adjacent person. None if it is unclear whose they are."""
    ls = [x.strip() for x in text.split("\n") if x.strip()]
    parts = [x.strip() for x in re.split(r",(?![^()]*\))", ls[0]) if x.strip()] if len(ls) == 1 else []
    if len(parts) < 2:
        return ls
    alone = [_person(x) < 2 and (honor(x) == "귀중" or not _person(x.split()[-1]) and bool(re.search(f"({_POST}|{_JOB})$", x))) for x in parts]
    if alone.count(False) == 1:
        return ls
    if all(alone) or alone[0] and alone[-1]:
        return None
    out = [[]]
    for x, a in zip(parts, alone):
        if not a and out[-1] and not alone[0]:  # If the name came first, split at names; if the title came first, split after the name
            out.append([])
        out[-1].append(x)
        if not a and alone[0]:
            out.append([])
    return [", ".join(x) for x in out if x]
_MONTHS = "January February March April May June July August September October November December".split()


def english_date(d):
    return f"{_MONTHS[d.month - 1]} {d.day}, {d.year}"


def start_values(form, vault, today=None):
    org, today = vault.org(), today or date.today()
    ready = {"오늘": date_text(today, vault.get("date_style") or "{y}년 {m}월 {d}일"), "오늘 영문": english_date(today), **{k: str(v) for k, v in org.items()}}
    out = {}
    for f in form["fields"]:
        used = [k for k in re.findall(r"\{(.+?)\}", f.default) if k in ORG_KEYS]
        if used and not any(ready.get(k) for k in used):  # Without registered company info, leave it blank rather than only the title
            out[f.key] = ""
            continue
        out[f.key] = [list(r) for r in f.rows] if f.kind == "items" else re.sub(
            r"\{(.+?)\}", lambda m: ready.get(m[1], "") if m[1] in ORG_KEYS else m[0], f.default)  # References to other fields, like {position}, are left as is
    return out


class _Page:
    k = 1          # Spacing ratio; reduced to fit the signature block on one page too
    cut = {}       # Height to leave empty at the bottom of each page; used to carry some content over with the signature block
    edge = 24      # Nothing is written closer than this to the left and right of the paper
    sig = None     # Page and height where the signature block started

    @property
    def low(self):
        return self.H - self.foot - self.cut.get(self.page.number, 0)

    def __init__(self, font, stamp=None, mm=18, wide=False, court=False, size=None):
        self.doc = fitz.open()
        self.key, self.bold = fonts.by_menu(font), fonts.by_menu(font, True)
        self.stamp, self.mm = stamp, mm
        self.W, self.H = size or ((H, W) if wide else (W, H))
        self.x0, self.turned, self.angle = M, None, 180  # turned is the point around which what is written now is turned by angle
        self.wide, self.court = wide, court
        self.top, self.foot = (44, 36) if wide else (128, 86) if court else (64, 56)  # Landscape paper is short, so reduce top and bottom margins. Courts ask for 45 mm above and 30 mm below
        self.ops, self.frame, self.chars = [], None, {self.key: set(), self.bold: set()}
        self.new()

    def new(self):
        if self.frame is not None and self.y > self.frame:
            self.rect(M, self.frame, self.W - M, self.y, w=.9)
            self.frame = self.top
        self.page, self.y = self.doc.new_page(width=self.W, height=self.H), self.top

    def room(self, h):
        if self.y + h > self.low:
            self.new()
            return True
        return False

    def width(self, s, size, bold=False):
        return fonts.width(s, *(self.bold if bold else self.key)) * size

    def put(self, x, y, s, size=10.5, bold=False, color=(0, 0, 0)):
        """y is the top of the text line."""
        k = self.bold if bold else self.key
        lack = fonts.unknown(s, *k)
        if lack:
            raise EditError("현재 글꼴로는 일부 문자(" + " ".join(lack[:8]) + ")를 표시할 수 없습니다. 다른 글꼴을 선택하거나 해당 문자를 바꾸세요.")
        if self.edge and s.strip():  # A line too long for the paper gets smaller letters
            x = max(x, self.edge)
            z = min(size, size * (self.W - self.edge - x) / max(self.width(s.rstrip(), size, bold), 1e-6))
            y, size = y + (size - z) * .7, z
        for part, key in fonts.runs(s, *k) if s else ():  # Hanja and symbols missing from the font use Malgun Gothic
            self.chars.setdefault(key, set()).update(part)
            if part.strip():
                self.ops.append((self.page.number, x, y + fonts.ascent(*k) * size, part, size, key, color, self.turned and (self.turned, self.angle)))
            x += fonts.width(part, *key) * size

    def line(self, x0, y0, x1, y1, w=.6, color=(0, 0, 0)):
        self.page.draw_line((x0, y0), (x1, y1), width=w, color=color)

    def rect(self, x0, y0, x1, y1, fill=None, w=.6):
        self.page.draw_rect(fitz.Rect(x0, y0, x1, y1), color=(0, 0, 0) if w else None, fill=fill, width=w)

    def rows(self, s, width, size, bold=False):
        if "\x1f" in s:  # Check boxes: a box and its name stay on one line
            out = [""]
            for x in s.split("\x1f"):
                more = f"{out[-1]}    {x}" if out[-1] else x
                if out[-1] and self.width(more, size, bold) > width:
                    out.append(x)
                else:
                    out[-1] = more
            return [r for x in out for r in blanks.wrap(x, width, size, self.bold if bold else self.key)]
        return blanks.wrap(s.replace("\t", "  "), width, size, self.bold if bold else self.key)

    def center(self, s, size, bold=False, gap=1.6, x0=None, x1=None):
        x0, x1 = M if x0 is None else x0, self.W - M if x1 is None else x1
        for r in self.rows(s, x1 - x0, size, bold):
            self.room(size * gap)
            self.put((x0 + x1 - self.width(r, size, bold)) / 2, self.y, r, size, bold)
            self.y += size * gap

    def fit(self, s, size, high, side, gap):
        """Shrink the font size to fit the given height. side is the sum of both margins."""
        while size > 8 and len(self.rows(s, self.W - side, size)) * size * gap > high:
            size -= .5
        return size

    def shrink(self, s, size, width, lines, least=6.5, bold=False):
        """Shrink the font size until it fits the given number of lines."""
        while size > least and len(self.rows(s, width, size, bold)) > lines:
            size -= .5
        return size

    def within(self, s, size, width, bold=False):
        """The font size, or a smaller one with which s takes no more than width on one line."""
        return min(size, size * width / max(self.width(s, size, bold), 1e-6))

    def after(self, names, least, size, bold=False):
        """Distance from the field label to the value. If edited wording lengthens the label, it moves back accordingly."""
        return min(self.W / 3, max([least] + [self.width(s, size, bold) + 8 for s in names]))

    def cell(self, x0, y0, x1, y1, s, size=10, bold=False, align="left", pad=7):
        rs = self.rows(s, x1 - x0 - pad * 2, size, bold)
        y = y0 + (y1 - y0 - len(rs) * size * 1.4) / 2 + size * .08
        for r in rs:
            w = self.width(r, size, bold)
            x = {"left": x0 + pad, "center": (x0 + x1 - w) / 2, "right": x1 - pad - w}[align]
            self.put(x, y, r, size, bold)
            y += size * 1.4

    def cell_h(self, s, width, size=10, pad=7, least=27):
        return max(least, len(self.rows(s, width - pad * 2, size)) * size * 1.4 + max(5, 11 - (1 - self.k) * 30))

    def put_stamp(self, cx, cy, key="도장", most=None):
        """Centre the stamp image on (cx, cy). self.stamp is a single image or {stamp cell: (image, width)}. most is the height not to exceed."""
        png, mm = self.stamp.get(key, (None, self.mm)) if isinstance(self.stamp, dict) else (self.stamp, self.mm)
        if png:
            from PIL import Image
            import io
            w0, h0 = Image.open(io.BytesIO(png)).size
            w = mm * 72 / 25.4
            h = w * h0 / w0
            k = min(1, most / max(w, h)) if most else 1
            w, h = w * k, h * k
            if self.turned:
                cx, cy = 2 * self.turned[0] - cx, 2 * self.turned[1] - cy
            self.late = getattr(self, "late", []) + [(self.page.number, fitz.Rect(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2), png, 180 if self.turned else 0)]

    def stamped(self, key="도장"):
        """Whether a stamp goes on this cell, even if its image is laid over the document separately."""
        return key in self.v.get("_도장", ()) or bool((self.stamp.get(key) or (None,))[0] if isinstance(self.stamp, dict) else self.stamp)

    def finish(self):
        small = {k: fonts.small(c, *k) for k, c in self.chars.items() if c}
        for n, r, png, turned in getattr(self, "late", []):  # Before the text, so that what is printed shows through the ink as on paper
            self.doc[n].insert_image(r, stream=png, keep_proportion=False, rotate=turned)
        for n, page in enumerate(self.doc):
            by, count = {}, 0
            for op in self.ops:
                if op[0] == n:
                    count += 1
                    by.setdefault((*op[6:], count // 300), fitz.TextWriter(page.rect)).append((op[1], op[2]), op[3], small[op[5]], op[4])
            for (color, turned, _), tw in by.items():  # A writer gets slower the more it holds, so there are several
                tw.write_text(page, color=color, morph=turned and (fitz.Point(turned[0]), fitz.Matrix(turned[1])))
        with self.doc:
            return dump(self.doc)


GRAY = (.945, .95, .957)
NAVY, SKY, RED = (.11, .23, .62), (.62, .7, .89), (.86, .12, .16)


_SWAP = {0x0B: "\n", 0x0C: "\n", 0x2011: "-", 0xF0B7: "•", **{c: None for c in (*range(9), *range(0x0E, 0x20), 0x7F, 0xFE0F, 0xFEFF, 0x200D)}}


def clean(v):
    """Clean up invisible characters that come along when copying from other programs."""
    if isinstance(v, str):
        return v.translate(_SWAP)
    return {k: clean(x) for k, x in v.items()} if isinstance(v, dict) else [clean(x) for x in v] if isinstance(v, (list, tuple)) else v


def one_line(s):
    """Text without line breaks. Copying one cell from Excel brings a trailing line break. Inner line breaks become spaces."""
    return " ".join(x for x in re.split(r"\s*[\r\n\v\f\x85\u2028\u2029]\s*", s) if x)


def _tidy(form, values):
    """Value tidied before printing. Removes line breaks in single-line fields and turns digit-only dates like 240301 into year, month, day.
    Dates in forms made from your own PDF may be meant as six digits, so they are left as is."""
    v = clean(values)
    for f in form["fields"]:
        if isinstance(v.get(f.key), str) and not f.multi:
            x = v[f.key] = one_line(v[f.key])
            if d := not form.get("mine") and _digit_date(f, x):
                v[f.key] = date_text(d)
    return v


def _digit_date(f, x):
    """A digits-only date like 20240301 or 240301 in a date field. None otherwise."""
    if f.kind not in ("date", "join", "birth") or not re.fullmatch(r"\s*(\d{6}|\d{8})\s*", x):
        return None
    return _born(x) if f.kind == "birth" else parse_date(x)


def odd_letters(form, values, font):
    """Fields with characters the chosen font cannot print. [(field name, characters)]"""
    out, key = [], fonts.by_menu(font)
    for f in form["fields"]:
        v = clean(values.get(f.key))
        s = "".join(str(x) for r in v for x in r) if isinstance(v, list) else v if isinstance(v, str) else ""
        if cs := list(dict.fromkeys(fonts.unknown(s.replace("\n", "").replace("\t", ""), *key))):
            out.append((f.label, cs))
    return out


class _Maker(_Page):
    def __init__(self, form, values, words=None, **k):
        if form.get("piece"):  # Pieces of an exact size choose the paper that holds the most of them
            self.edge = 0
            from . import pieces
            k["size"] = pieces.paper(form, clean(values))
        super().__init__(wide=bool(form.get("wide")), court=bool(form.get("court")), **k)
        self.form, self.v, self.sums, self.sum, self.vat = form, clean(values), {}, 0, 0
        self.words, self.said = clean({**(words or {}), **form.get("own words", {})}), {}  # Wording edited by the user, and wording printed in this document {original wording: written wording}
        self.hanja = values.get("_금액", "")
        self.v = {"근무기간": "", "근속기간": "", "합계": "", "합계한글": "", **self.v}
        self.cols = {f.key: f.cols for f in form["fields"] if f.kind == "items"}
        v = self.v
        for f in form["fields"]:
            if f.ok and str(v.get(f.ok) or "").strip() not in ("", "동의함"):
                v[f.key] = ""
            if f.multi and isinstance(v.get(f.key), str) and "{" in v[f.key]:  # Replace words like {position} written in the body with the entered values
                keys = {x.key: x.kind for x in form["fields"] if x is not f}
                v[f.key] = josa(re.sub(r"\{(.+?)\}", lambda m: str(v.get(m[1]) or (" " * 16 if keys[m[1]] == "money" and v.get("_빈 양식") else f"위 {m[1]}")) if m[1] in keys else m[0], v[f.key]))
            if f.kind == "rrn" and re.fullmatch(r"\d{13}", str(v.get(f.key) or "").strip()):
                v[f.key] = v[f.key].strip()[:6] + "-" + v[f.key].strip()[6:]
            if f.kind == "money" and won(v.get(f.key)) is not None:
                n = won(v[f.key])
                v[f.key], v[f.key + "한글"] = f"{n:,}", hangul_money(n)
            elif f.kind == "money":
                v[f.key + "한글"] = ""
            if f.kind == "items":
                v[f.key], self.sums[f.key] = calc_rows(v.get(f.key) or [], f.cols)
                if f.key == "임금 구성":
                    v["연봉"] = f"{self.sums[f.key] * 12:,}" if self.sums[f.key] else ""
                if not self.sum and self.any(f.key):
                    self.sum = self.sums[f.key]
                    self.vat = _whole(Decimal(self.sum) / 10) if v.get("부가세") == "별도" else 0
                    v["합계"], v["합계한글"] = f"{self.sum + self.vat:,}", hangul_money(self.sum + self.vat)
        if v.get("입사일"):
            p, q = period(v["입사일"], v.get("퇴사일")), period(v["입사일"], v.get("발급일"))
            v["근무기간"], v["근속기간"] = f"({p})" if p else "", q
        for f in form["fields"]:
            if f.kind == "date":
                v[f.key + " 요일 포함"] = self.weekday(v.get(f.key) or "")
        if form.get("calc"):
            for k, x in CALC[form["calc"]](v).items():
                if not v.get(k):
                    v[k] = "" if v.get("_빈 양식") else x
            for k, c in self.cols.items():  # Amounts filled in above count in the totals too
                v[k], self.sums[k] = calc_rows(v[k], c)
        for k in ("갑", "을"):  # If the counterparty is an individual, sign with name instead of company name and representative
            v[k + " 개인"] = "1" if honor(v.get(k) or "") == "귀하" and not v.get(k + " 대표자") else ""
        rate = v.get("이자율") or ""
        free = re.search("무이자|없음", rate) or (n := re.findall(r"\d+(?:\.\d+)?", rate)) and not any(map(float, n))  # 0% per year is also interest-free
        v["이자"] = "1" if v.get("_빈 양식") or rate and not free else ""

    def begin(self, b):
        """Called before each block. Used only where its parts are moved."""

    def on(self, cond):
        """Whether the condition holds. A field name alone means filled in, with ! means empty, 'field=value' means that value was selected. Joined with &, all must hold."""
        if "&" in cond:
            return all(map(self.on, cond.split("&")))
        if "=" in cond:
            k, x = cond.split("=")
            return self.v.get(k) == x
        return bool(str(self.v.get(cond.lstrip("!")) or "").strip()) != cond.startswith("!")

    def w(self, s):
        """Wording originally printed on the form. Uses the user's edit if there is one."""
        out = self.words.get(s, FORMAL.get(s, s))
        if re.search(r"[가-힣A-Za-z]", re.sub(r"\{.+?\}", "", s)):
            self.said[s] = out
        return out

    def note(self, key, s):
        """Record the result of filling entered values into wording. Used to find which wording a clicked text in the preview is."""
        if key in self.said:
            self.said[key] = s
        return s

    def money(self, s):
        """If amounts are set to Hanja or Hangul with Hanja, convert ilgeum ilbaengmanwonjeong (a sum of one million won)."""
        if self.hanja not in ("한자", "한글과 한자"):
            return s
        both = self.hanja != "한자"
        return re.sub(r"일금\s*([일이삼사오육칠팔구십백천만억조]+)\s*원정", lambda m: (
            f"{m[0]}(金 {hanja_money(digits(m[0]))}원整)" if both else f"一金 {hanja_money(digits(m[0]))}원整"), s)

    def t(self, s):
        """Replace a field name, or text containing {field name}, with values. Empty fields in sentences leave space for handwriting."""
        if s in self.v:
            return str(self.v[s])
        if s.startswith("[]"):
            return self.ticks(s[2:])
        key, s = s, self.w(s)
        used = [k for k in re.findall(r"\{(.+?)\}", s) if k not in _JOSA]
        words = bool(re.search(r"[가-힣]{3}", re.sub(r"\{.+?\}", "", s)))
        if used and not any(self.v.get(k) for k in used) and not words:
            return ""
        blank = " " * 12 if words else " " * 6 if len(used) > 1 else ""
        own = lambda k: "" if k in ("근무기간", "근속기간") else blank
        return self.note(key, self.money(josa(re.sub(r"\{(.+?)\}", lambda m: str(self.v.get(m[1], m[0]) or (own(m[1]) if m[1] in self.v else m[0])), s)).rstrip()))

    def ticks(self, s):
        """Every choice of a field with a box in front, filled for the chosen one. Several names joined with | are separate yes or no fields."""
        keys, blank = s.split("|"), self.v.get("_빈 양식")
        if len(keys) > 1:
            got = [(k, self.v.get(k) == "표시") for k in keys]
        else:
            hint = next(f.hint for f in self.form["fields"] if f.key == s)
            got = [(x.strip(), x.strip() == self.v.get(s)) for x in hint.split(",") if x.strip()]
        return "\x1f".join(("■ " if on and not blank else "□ ") + self.w(x) for x, on in got)

    def signed_by(self, size, stamp=True):
        """Mark after a name, the width set aside for it and where it starts in that width. With a stamp it is the short one, which fits inside the stamp."""
        s, on = "(서명 또는 인)", stamp and self.stamped()
        s = self.w("(인)" if on and s not in self.words else s)
        w = self.width(s, size)
        room = max(w, 46 if on else 0)
        return s, room, (room - w) / 2

    def b_title(self, s, size=22):
        s = self.t(s)
        if not s:
            return
        s = "  ".join(s) if len(s) <= 6 and " " not in s else s
        self.y += 10 if not self.wide else 0
        self.center(s, size, True, 1.5)
        self.y += (26 if size > 20 else 16) * self.k if not self.wide else 14

    def b_gap(self, n):
        self.y += n * self.k

    def b_to(self, y):
        """Align the signature block to the bottom. If long content ran onto the next page, just leave a gap."""
        self.y = max(self.y, y) if self.page.number == 0 else self.y + 24 * self.k

    def ending(self, blocks):
        """Height from the confirmation sentence through the signature block and recipient. Moved together so no part is left alone on the next page."""
        h, signed = 0, False
        for b in blocks:
            if b[0] == "gap":
                h += b[1] * self.k
            elif b[0] == "para":
                h += len(self.rows(self.gaps(b[1]), self.W - 2 * M, 11)) * 19
            elif b[0] == "close":
                h += 16
            elif b[0] == "text":
                size = b[2] if len(b) > 2 else 12.5
                h += sum(len(self.rows(p, self.W - 2 * M, size)) for p in self.line_of(b[1]).split("\n")) * size * 1.85 - (size * .85 if signed else 0)
            elif b[0] == "honor":
                h += 26
            elif b[0] == "signers":
                h += sum(12 + 18 * len(self.rows(x, self.W - 2 * M - 70, 12)) for x in self.signers(b[1])) or 60
                signed = True
            elif b[0] == "firm":
                h += self.firm_h(b[1])
                signed = True
            elif b[0] in ("me", "sign", "both", "parties"):
                h += 64 if b[0] == "me" else self.sign_h(b[1]) if b[0] == "sign" else self.both_h(b[1]) if b[0] == "both" else self.parties_h(b[1])
                signed = True
            elif b[0] == "given":
                h += 92
            elif b[0] == "ask":
                h += self.ask_h(b[1])
                signed = True
            elif b[0] != "to":
                break
        return h if signed else 0

    def b_open(self):
        self.frame = self.y

    def b_close(self, y=0):
        self.y = max(self.y + 16, self.low - 12)
        self.rect(M, self.frame, self.W - M, self.y, w=.9)
        self.frame = None

    def line_of(self, s):
        """One line of wording. A blank form keeps the honorific after the space for the recipient."""
        got = self.t(s)
        end = re.search(r"\} (귀중|귀하)$", s) if not got.strip() and self.v.get("_빈 양식") else None
        return " " * 30 + end[1] if end else got

    def b_text(self, s, size=12.5, bold=False):
        s = self.line_of(s)
        if s.strip():
            self.center(s, size, bold, 1.85)

    def b_honor(self, key, size=14):
        """Recipient, with gwijung for companies and organisations, gwiha for individuals."""
        s = self.t(key)
        if s:
            self.center(f"{s} {honor(s)}".strip(), size, False, 1.85)

    def b_head(self, s):
        s = self.w(s)
        self.y += 14 * self.k if not self.frame else 0
        if self.frame:
            self.rect(M, self.y, self.W - M, self.y + 24, GRAY)
            self.cell(M, self.y, self.W - M, self.y + 24, s, 10.5, True, "center")
            self.y += 24
        else:
            self.room(118)
            self.put(M, self.y, s, 11.5, True)
            self.y += 22

    def b_table(self, rows):
        """Table with one or two (name, value) or (name, value, minimum height) per line. Rows whose name starts with ? are dropped if empty, but kept in blank forms for
    handwriting."""
        x0, x1, lw = M, self.W - M, 82
        for row in rows:
            if row[0][0].startswith("?"):
                row = [(row[0][0][1:], *row[0][1:]), *row[1:]]
                if not self.v.get("_빈 양식") and not any(self.t(c[1]).strip() for c in row):
                    continue
            half = (x1 - x0) / len(row)
            vals = [self.t(c[1]) for c in row]
            least = max([max(22, 27 * self.k)] + [c[2] * self.k for c in row if len(c) > 2])
            names = [self.w(c[0]) for c in row]
            fit = [min(10, 10 * (lw - 9) / max(self.width(x, 10, True) for x in s.split("\n"))) if "\n" in s else 10 for s in names]  # Each line of a name of several lines stays on one line
            h = max([self.cell_h(v, half - lw, least=least) for v in vals] + [self.cell_h(s, lw, z, 4) for s, z in zip(names, fit)])
            if len(row) == 1 and h > self.low - self.y and h > 90:
                self.tall(names[0], vals[0], least, lw)
                continue
            self.room(h)
            for i, (c, v) in enumerate(zip(row, vals)):
                a = x0 + half * i
                self.rect(a, self.y, a + lw, self.y + h, GRAY)
                self.cell(a, self.y, a + lw, self.y + h, names[i], fit[i], True, "center", 4)
                self.rect(a + lw, self.y, a + half, self.y + h)
                if len(c) > 2:
                    self.cell(a + lw, self.y, a + half, self.y + self.cell_h(v, half - lw), v)
                else:
                    self.cell(a + lw, self.y, a + half, self.y + h, v)
            self.y += h

    def tall(self, name, text, least, lw):
        """Long fields that do not fit on one page continue onto the next."""
        rs, size = self.rows(text, self.W - 2 * M - lw - 14, 10), 14
        while rs:
            n = int((self.low - self.y - 12) // size)
            if n < 3:
                self.new()
                continue
            part, rs = rs[:n], rs[n:]
            h = min(max(len(part) * size + 11, 0 if rs else min(least, 60)), self.low - self.y)
            self.rect(M, self.y, M + lw, self.y + h, GRAY)
            self.cell(M, self.y, M + lw, self.y + h, name, 10, True, "center", 4)
            self.rect(M + lw, self.y, self.W - M, self.y + h)
            for i, r in enumerate(part):
                self.put(M + lw + 7, self.y + 6 + i * size, r, 10)
            self.y += h
            if rs:
                self.new()

    def b_cell(self, key, least):
        h = self.cell_h(self.t(key), self.W - 2 * M, 10.5, 12, least)
        self.rect(M, self.y, self.W - M, self.y + h)
        self.cell(M, self.y, self.W - M, self.y + h, self.t(key), 10.5, pad=12)
        self.y += h

    def sign_h(self, when):
        """Height for the date, company name and representative. Official letters put the date at the top, so it is lower by that much."""
        return 86 if self.wide else 110 if when else 70

    def b_sign(self, when, org, role, name, seal="(인)", key="도장"):
        self.room(self.sign_h(when))
        if when and self.t(when):
            self.center(self.t(when), 12.5)
            self.y += 20 if not self.wide else 6
        self.center(self.t(org), 14, True, 1.7)
        s = f"{self.t(role) if '{' in role else self.w(role)}  {' '.join(self.t(name)) if len(self.t(name)) in (2, 3, 4) else self.t(name)}".strip()
        if self.t(name):
            seal = self.w(seal)
            side = 40 if self.frame is None else M + 6
            z = self.within(s, 13, self.W - 2 * (side + 6 + self.width(seal, 13)), True)
            w = self.width(s, z, True)
            x = (self.W - w) / 2
            self.lead = name
            self.put(x, self.y + (13 - z) * .7, s, z, True)
            at = max(x + w + 20, (self.W + self.width(self.t(org), 14, True)) / 2 + 4)  # So a stamp beside a short name does not cover the company name
            at = min(at, self.W - side - self.width(seal, 13))  # So a long company name does not run off the paper
            self.put(at, self.y, seal, 13)
            self.put_stamp(at + self.width(seal, 13) / 2, self.y + 8, key)
            self.y += 26
            self.lead = ""
        else:  # A stamp must be possible even with the representative left empty
            self.put_stamp(self.W / 2 + 70, self.y - 10, key)

    def firm_rows(self, rows):
        """[(label, lines of the value, field)] and the widths of the label and the value. Rows with nothing entered are left out, except the person who
        stamps and on a blank form."""
        got = [(self.t(lb) if "{" in lb else self.w(lb), self.t(k).strip(), k) for lb, k in rows]
        got = [x for x in got if x[1] or x[2] == rows[-1][1] or self.v.get("_빈 양식")]
        lw = min(150, max(self.width(x[0], 12) for x in got))
        most = self.W - 2 * M - lw - 30
        got = [(lb, self.rows(v, most, 12) or [""], k) for lb, v, k in got]
        return got, lw, max(self.width(r, 12) for _, rs, _ in got for r in rs)

    def firm_h(self, rows):
        return sum(20 * len(rs) + 6 for _, rs, _ in self.firm_rows(rows)[0]) + 12

    def b_firm(self, rows, seal, key="도장"):
        """Company details in aligned rows under the date. The last row is the person who stamps, with the mark for the stamp behind the name."""
        got, lw, vw = self.firm_rows(rows)
        self.room(self.firm_h(rows))
        seal, size = self.w(self.t(seal) or "(인)"), 10 if self.stamped(key) else 12  # Under a stamp it is small enough to show inside
        sw = self.width(seal, size)
        x = max(M, min((self.W - max(vw, 190) - lw - 24) / 2, self.W - M - lw - 24 - vw))
        for i, (lb, rs, self.lead) in enumerate(got):  # lead tells whose row it is when parts are moved
            self.y += 12 if i == len(got) - 1 else 0  # So the stamp does not cover the line above
            gap = (lw - self.width(lb, 12)) / max(1, len(lb) - 1) if len(lb) > 1 and re.fullmatch("[가-힣]+", lb) else 0  # Korean labels are spread to one width
            at = x
            for c in lb if gap else [lb]:
                z = 12 if gap else self.within(lb, 12, lw)
                self.put(at, self.y + (12 - z) * .7, c, z)
                at += self.width(c, 12) + gap
            self.put(x + lw + 8, self.y, ":", 12)
            if i == len(got) - 1:  # The name of the person, spaced as on other papers
                rs = [" ".join(rs[0]) if len(rs) == 1 and re.fullmatch("[가-힣]{2,4}", rs[0]) else r for r in rs]
            for r in rs:
                self.put(x + lw + 24, self.y, r, 12)
                self.y += 20
            if i == len(got) - 1:
                at = min(max(x + lw + 24 + self.width(rs[-1], 12) + 28, x + lw + 106), self.W - M - sw)
                self.put(at, self.y - 20 + (12 - size) * .7, seal, size)
                self.put_stamp(at + sw / 2, self.y - 13, key)
            self.y += 6
        self.lead = ""

    def b_seals(self, keys, high=140):
        """Large cell for stamping. Without a chosen image it is left empty for stamping by hand."""
        w = (self.W - 2 * M) / len(keys)
        for i, k in enumerate(keys):
            x = M + i * w
            self.rect(x, self.y, x + w, self.y + 27, GRAY)
            self.cell(x, self.y, x + w, self.y + 27, self.w(k), 10.5, True, "center")
            self.rect(x, self.y + 27, x + w, self.y + 27 + high)
            self.put_stamp(x + w / 2, self.y + 27 + high / 2, k, high - 12)
        self.y += 27 + high

    def b_me(self, when, role, name):
        self.room(64)
        self.center(self.t(when), 12.5)
        self.y += 18
        s = f"{self.w(role)}  {self.t(name).strip() or ' ' * 18}"
        tail, tw, off = self.signed_by(10.5, not getattr(self, "signed", False))
        z = self.within(s, 12.5, self.W - 96 - tw)
        w = self.width(s, z)
        x = (self.W - w - 16 - tw) / 2
        self.lead = name
        self.put(x, self.y + (12.5 - z) * .7, s, z)
        self.put(x + w + 16 + off, self.y + 1.5, tail, 10.5)
        self.lead = ""
        if not getattr(self, "signed", False):  # When two people sign, as on a portrait rights consent form, stamp only beside the first
            self.put_stamp(x + w + 16 + tw / 2, self.y + 7)
        self.signed = True
        self.y += 26

    def ask_h(self, s):
        return 17 * len(self.rows(self.w(s), self.W - 2 * M, 10)) + 58

    def b_ask(self, s, when, role, name, seal=True):
        """Sentence with the date and signature right under it, for papers on which two people sign one after the other."""
        self.room(self.ask_h(s))
        for r in self.rows(self.w(s), self.W - 2 * M, 10):
            self.put(M, self.y, r, 10)
            self.y += 17
        self.right(self.t(when), 10.5)
        self.y += 8  # So the stamp does not cover the date
        tail, tw, off = self.signed_by(10, seal)
        who = f"{self.w(role)}   {self.t(name).strip() or ' ' * 18}"
        size = self.within(who, 11.5, self.W - 2 * M - tw - 14)
        self.lead = name
        self.put(self.W - M - tw - 14 - self.width(who, size), self.y, who, size)
        self.put(self.W - M - tw + off, self.y + 1, tail, 10)
        self.lead = ""
        if seal:
            self.put_stamp(self.W - M - tw / 2, self.y + 7)
        self.y += 30

    def b_choose(self, key, other, size=13):
        """Recipient. If empty, use the following wording."""
        self.put(M, self.y, f"{self.t(key)} {honor(self.t(key))}" if self.t(key) else self.t(other), size, True)
        self.y += size * 1.8

    def signers(self, key):
        got = signing(self.t(key))
        return [self.t(key).strip()] if got is None else got

    def b_signers(self, key):
        """Make the signature block one person at a time. The stamp goes on the first person."""
        ls = self.signers(key) or ["", ""]
        tail, most = self.w("(인)"), self.W - 2 * M - 70
        w = max(120, max(min(most, self.width(x, 12)) for x in ls))
        x = (self.W - w - 60) / 2
        for i, s in enumerate(ls):
            rs = self.rows(s, most, 12)
            self.room(30 + 18 * (len(rs) - 1))
            for k, r in enumerate(rs):
                self.put(x, self.y + 6 + 18 * k, r, 12)
            self.put(x + w + 30, self.y + 6, tail, 12)
            if i == 0:
                self.put_stamp(x + w + 30 + self.width(tail, 12) / 2, self.y + 13)
            self.y += 30 + 18 * (len(rs) - 1)

    def b_approval(self, names):
        own = self.v.get("_결재")  # Cells set by the user; an empty list means no approval line
        if own == []:
            return
        w = min(58, (self.W - 2 * M - 20) / len(own or names))
        x, y = self.W - M - w * len(own or names), self.y - 14
        self.rect(x - 20, y, x, y + 62, GRAY)
        self.cell(x - 20, y, x, y + 62, "\n".join(self.w("결재")), 9.5, align="center", pad=2)
        for i, n in enumerate(own or map(self.w, names)):
            self.rect(x + i * w, y, x + (i + 1) * w, y + 18, GRAY)
            self.cell(x + i * w, y, x + (i + 1) * w, y + 18, n, self.shrink(n, 9, w - 4, 1), align="center", pad=2)
            self.rect(x + i * w, y + 18, x + (i + 1) * w, y + 62)
        self.y = y + 76

    def b_pair(self, to, *left):
        """Recipient on the left, sending company's information on the right."""
        y, mid, self.lead = self.y, self.W / 2 - 14, to
        name = self.t(to)
        rs = self.rows(f"{name}  {honor(name)}".strip(), mid - M - 10, 13, True)
        for i, r in enumerate(rs):
            self.put(M, y + i * 19, r, 13, True)
        self.line(M, y + 3 + 19 * len(rs), mid - 10, y + 3 + 19 * len(rs), .9)
        yy = y + 13 + 19 * len(rs)
        x = self.after([self.w(k) for k in left if self.t(k)], 60, 10, True)
        for k in left:
            if self.t(k):
                self.put(M, yy, self.w(k), 10, True)
                for r in self.rows(self.t(k), mid - M - 10 - x, 10):
                    self.put(M + x, yy, r, 10)
                    yy += 17
        self.y, self.lead = y, ""
        x0, x1, lw, tail = mid, self.W - M, 72, self.words.get("(인)", "(인)")
        size = self.shrink(tail, 9.5, 90, 1)
        seal = max(32, self.width(tail, size) + 12)  # Width for writing the seal mark beside the representative's name
        for lb in ("회사명", "대표자", "사업자번호", "주소", "전화"):
            v = self.t(lb)
            less = seal if lb == "대표자" and v else 0
            h = max(self.cell_h(v, x1 - x0 - lw - less, 9.5, 6, 22), self.cell_h(self.w(lb), lw, 9, 3, 22))
            self.rect(x0, self.y, x0 + lw, self.y + h, GRAY)
            self.cell(x0, self.y, x0 + lw, self.y + h, self.w(lb), 9, True, "center", 3)
            self.rect(x0 + lw, self.y, x1, self.y + h)
            self.cell(x0 + lw, self.y, x1 - less, self.y + h, v, 9.5, pad=6)
            if less:
                self.put(x1 - seal - 6, self.y + h / 2 - 6, self.w("(인)"), size)
                self.put_stamp(x1 - seal - 6 + self.width(tail, size) / 2, self.y + h / 2)
            self.y += h
        self.y = max(self.y, yy) + 18

    def b_total(self):
        s = self.t("합계  일금 {합계한글}원정  ({합계}원)") if self.v["합계"] else self.w("합계")
        self.rect(M, self.y, self.W - M, self.y + 32, GRAY, .9)
        self.cell(M, self.y, self.W - M, self.y + 32, s, 12, True, "center")
        self.y += 32

    def spare(self, n):
        """Minimum line count including blank lines. When tightening spacing, blank lines go first."""
        return round(n * max(0, 1 - (1 - self.k) * 4))

    def b_items(self, key, opt=None):
        """Field entered as a table. In opt, least is the minimum row count including blank rows, and total says whether to add a total row."""
        cols, opt = self.cols[key], opt or {}
        scale = (self.W - 2 * M) / sum(c[1] for c in cols)
        xs = [M]
        for c in cols:
            xs.append(xs[-1] + c[1] * scale)

        names = [self.w(c[0]) for c in cols]
        top = max(self.cell_h(s, xs[i + 1] - xs[i], 9.5, 3, 24) for i, s in enumerate(names))
        over = opt.get("over")  # (name, first column, last column) written above a few columns
        top += 20 if over else 0

        def head():
            if over:
                s, a, b = over
                self.rect(xs[a], self.y, xs[b + 1], self.y + 20, GRAY)
                self.cell(xs[a], self.y, xs[b + 1], self.y + 20, self.w(s), 9.5, True, "center", 3)
            for i, s in enumerate(names):
                if over and over[1] <= i <= over[2]:
                    self.rect(xs[i], self.y + 20, xs[i + 1], self.y + top, GRAY)
                    self.cell(xs[i], self.y + 20, xs[i + 1], self.y + top, s, 9.5, True, "center", 3)
                    continue
                self.rect(xs[i], self.y, xs[i + 1], self.y + top, GRAY)
                self.cell(xs[i], self.y, xs[i + 1], self.y + top, s, 9.5, True, "center", 3)
            self.y += top
        most = int((self.low - self.top - top - 70) / (9.5 * 1.4))  # Rows longer than a page are split and continued on the next page
        rows = []
        for r in self.v[key]:
            cut = [self.rows(str(v), xs[i + 1] - xs[i] - 12, 9.5) for i, v in enumerate(r)]
            rows += [["\n".join(c[a:a + most]) for c in cut] for a in range(0, max(map(len, cut)), most)] if max(map(len, cut)) > most else [r]
        n = max(len(rows), self.spare(opt.get("least", 8)), 1)
        high = max(19, 23 * self.k)
        foot = 0 if not opt.get("total", True) else 69 if self.v.get("부가세") == "별도" and self.sums[key] else 24
        tall = lambda r: max(self.cell_h(str(v), xs[i + 1] - xs[i], 9.5, 6, high) for i, v in enumerate(r))
        self.room(max(top + tall(rows[0]) if rows else 0, top + high * n + foot if n <= 6 else 70))  # Short tables are not split over two pages
        head()
        for j, r in enumerate(rows + [[""] * len(cols)] * (n - len(rows)), 1):
            h = tall(r)
            if self.room(h + (foot if j == n else 0)):  # Move the total with the last row so it does not go to the next page alone
                head()
            for i, v in enumerate(r):
                self.rect(xs[i], self.y, xs[i + 1], self.y + h)
                k = cols[i][2]
                self.cell(xs[i], self.y, xs[i + 1], self.y + h, str(v), 9.5, align="right" if cols[i][0] in opt.get("right", ()) else "center" if k in ("중", "율") or k == "글" and i > 2 and not opt.get("left") else "left" if k == "글" else "right", pad=6)
            self.y += h
        if not opt.get("total", True):
            return
        got = self.sums[key]
        if opt.get("each"):  # A total under every column of amounts
            self.room(24)
            at = next(i for i, c in enumerate(cols) if c[2] in NUMBERS)
            for a, b in [(0, at)] + [(i, i + 1) for i in range(at, len(cols))]:
                n = sum(digits(r[a]) or 0 for r in self.v[key]) if a >= at and cols[a][2] in NUMBERS and self.any(key) else ""
                self.rect(xs[a], self.y, xs[b], self.y + 24, GRAY)
                self.cell(xs[a], self.y, xs[b], self.y + 24, f"{n:,}" if n != "" else "" if a else self.w("합계"), 9.5, True, "right" if a else "center", 6)
            self.y += 24
            return
        at = next((i for i, c in enumerate(cols) if c[2] == "주"), None)
        if at is not None:  # Table that adds up share counts
            self.room(24)
            for a, b, s, al in ((0, at, self.w("합계"), "center"), (at, at + 1, f"{got:,}" if got else "", "right"), (at + 1, at + 2, "100%" if got else "", "center"), (at + 2, len(cols), "", "center")):
                self.rect(xs[a], self.y, xs[b], self.y + 24, GRAY)
                self.cell(xs[a], self.y, xs[b], self.y + 24, s, 9.5, True, al, 6)
            self.y += 24
            return
        if not self.any(key):
            got = None
        vat = _whole(Decimal(got) / 10) if got and self.v.get("부가세") == "별도" else 0
        tail = [("공급가액", got), ("부가세", vat), ("합계", got + vat)] if vat else [("합계 (부가가치세 포함)" if self.v.get("부가세") == "포함" else "합계", got)]
        for lb, n in tail:
            lb = self.w(lb)
            self.room(23)
            self.rect(M, self.y, xs[-2], self.y + 23, GRAY)
            self.cell(M, self.y, xs[-2], self.y + 23, lb, 9.5, True, "center")
            self.rect(xs[-2], self.y, xs[-1], self.y + 23)
            self.cell(xs[-2], self.y, xs[-1], self.y + 23, "" if n is None else f"{n:,}", 9.5, True, "right", 6)
            self.y += 23

    def any(self, key):
        """Whether any amount was entered in the table. Distinguishes empty from 0 won."""
        at = [i for i, c in enumerate(self.cols[key]) if c[2] in NUMBERS]
        return any(r[i] for r in self.v[key] for i in at)

    def b_note(self, key):
        if self.t(key):
            self.y += 14
            self.room(50)
            self.put(M, self.y, self.w(key), 10.5, True)
            self.y += 18
            self.flow(self.t(key), 10)

    def flow(self, s, size=11, gap=1.75):
        """Long text. Recognises subheadings (#), lists (-) and tab-separated tables."""
        gap *= .4 + .6 * self.k
        lines = s.replace("\r", "").split("\n")
        i, x1, steps = 0, self.W - M, []
        tens = max([self.width(m[2] + " ", size) + 2 for m in map(_MARK.match, lines) if m and m[2] and m[2][0].isdigit()] or [0])  # So 9. and 10. start their text at the same place
        while i < len(lines):
            ln = lines[i]
            if "\t" in ln:
                j = i
                while j < len(lines) and "\t" in lines[j]:
                    j += 1
                self.grid([x.split("\t") for x in lines[i:j]])
                i = j
                continue
            if ln.startswith("#"):
                self.y += size * .7
                self.room(size * 4)
                steps = []
                for r in self.rows(ln.lstrip("# "), x1 - M, size * 1.18, True):
                    self.put(M, self.y, r, size * 1.18, True)
                    self.y += size * 1.18 * 1.6
                self.y += 2
            else:
                m = _MARK.match(ln)
                dent, body, x0 = 0, ln, M
                if m:
                    mark = "-" if m[1] else m[2]
                    dent, body = max(12, tens if mark[0].isdigit() else 0, self.width(mark + " ", size) + 2), ln[m.end():]
                    kind = "-" if m[1] else ("1" if mark[0].isdigit() else "가") + mark[-1]  # If another numbering appears, like ga. under 1., indent one level
                    steps = steps[:steps.index(kind) + 1] if kind in steps else [*steps, kind]
                    x0 = M + 14 * (len(steps) - 1)
                elif ln.strip():
                    steps = []
                for k, r in enumerate(self.rows(body, x1 - x0 - dent, size)):
                    self.room(size * gap)
                    if m and k == 0:
                        self.put(x0, self.y, mark, size)
                    self.put(x0 + dent, self.y, r, size)
                    self.y += size * gap
            i += 1

    def grid(self, rows, size=9.5):
        n = max(len(r) for r in rows)
        rows = [[c.strip() for c in r] + [""] * (n - len(r)) for r in rows]
        full = self.W - 2 * M
        want = [max(28, min(240, max(self.width(r[c], size) for r in rows) + 14)) for c in range(n)]
        ws = [w * full / sum(want) for w in want]
        self.y += 4
        for k, r in enumerate(rows):
            h = max(self.cell_h(v, w, size, 6, 22) for v, w in zip(r, ws))
            self.room(h)
            x = M
            for v, w in zip(r, ws):
                self.rect(x, self.y, x + w, self.y + h, GRAY if k == 0 else None)
                self.cell(x, self.y, x + w, self.y + h, v, size, k == 0, "center", 6)
                x += w
            self.y += h
        self.y += 8

    def b_body(self, key, added=""):
        """Body text. added is the attachment entries; an official letter without attachments gets the closing mark 'kkeut.' at the end of the body."""
        s = self.t(key)
        if added and s.strip() and not self.t(added).strip() and not re.search(r"끝\.?\s*$", s):
            s = s.rstrip() + ("\n" + self.close().strip() if "\t" in s.rstrip().split("\n")[-1] else self.close())
        self.flow(s)

    def b_section(self, key, blank=0):
        """blank is the space left under the heading in a blank form to fill in by hand."""
        if blank and self.v.get("_빈 양식"):
            self.y += 16
            self.room(blank + 30)
            self.put(M, self.y, self.w(key), 12.5, True)
            self.line(M, self.y + 20, self.W - M, self.y + 20, .8)
            self.y += 28 + blank
        elif self.t(key):
            self.y += 16
            self.room(60)
            self.put(M, self.y, self.w(key), 12.5, True)
            self.y += 20
            self.line(M, self.y, self.W - M, self.y, .8)
            self.y += 8
            self.flow(self.t(key), 10.5)

    def b_letter(self, org, *info):
        self.center(self.t(org), 20, True, 1.6)
        s = "   ".join(x for x in (self.t(info[0]), self.t("전화 {%s}" % info[1]) if self.t(info[1]) else "") if x)
        if s:
            self.center(s, 9)
        self.y += 6
        self.line(M, self.y, self.W - M, self.y, 1.4)
        self.y += 20

    def b_lines(self, rows):
        x = self.after([self.w(lb) for lb, k in rows if self.t(k)], 64, 11, True)
        for lb, k in rows:
            if self.t(k):
                self.put(M, self.y, self.w(lb), 11, True)
                for r in self.rows(self.t(k), self.W - 2 * M - x, 11, lb == "제목"):
                    self.put(M + x, self.y, r, 11, lb == "제목")
                    self.y += 20
        self.y += 4
        self.line(M, self.y, self.W - M, self.y, .8)
        self.y += 20

    def b_attach(self, key):
        ls = [x.strip() for x in self.t(key).split("\n") if x.strip()]
        if ls:
            self.y += 16
            self.added(ls, 11, True)

    def close(self):
        """Mark added at the end of the body or attachments."""
        s = self.w("끝.")
        return "  " + s if s else ""

    def added(self, ls, size, bold=False):
        """Attachment list. Long names wrap."""
        for i, s in enumerate(ls):
            self.room(size * 1.75)
            if i == 0:
                self.put(M, self.y, self.w("붙임"), size, bold)
            no = f"{i + 1}. " if len(ls) > 1 else ""
            self.para(no + s + (self.close() if i == len(ls) - 1 else ""), size, 1.75, M + 38, self.width(no, size))

    def b_tail(self, *keys):
        for k in keys:
            s = self.t(k)
            if s:
                self.room(22)
                self.put(self.W - M - self.width(s, 11), self.y, s, 11)
                self.y += 20

    def b_award(self, title, head, key):
        for d, w in ((26, 2.2), (32, .7)):
            self.rect(d, d, self.W - d, self.H - d, w=w)
        self.y = 84
        size = self.shrink(self.t("번호"), 11, self.W - 140, 1)
        if self.width(self.t("번호"), size) > self.W - 140:
            raise EditError("'번호'에 입력한 내용이 너무 깁니다. 내용을 줄여서 입력하세요.")
        self.put(70, self.y, self.t("번호"), size)
        self.y = 130
        self.center("   ".join(self.t(title)), 40, True, 1.5)
        self.y += 44
        rows = [(self.w(lb), self.t(k), size, bold) for lb, k, size, bold in ((head, key, 13, False), ("소속", "소속", 13, False), ("성명", "성명", 15, True)) if self.t(k)]
        gap = self.after([lb for lb, *_ in rows], 46, 13)
        x = max(64, min([self.W / 2 + 10] + [self.W - 64 - gap - self.width(v, size, bold) for _, v, size, bold in rows]))  # If the affiliation is long, shift left
        wide = self.W - 64 - x - gap
        for lb, v, size, bold in rows:
            self.put(x, self.y, lb, 13)
            size = self.shrink(v, size, wide, 2, 9, bold)
            for i, r in enumerate(self.rows(v, wide, size, bold)):  # If still long, wrap inside the border
                self.y += size * 1.4 if i else 0
                self.put(x + gap, self.y, r, size, bold)
            self.y += 27
        self.y += 46
        self.center(self.t("내용"), self.fit(self.t("내용"), 17, (612 if self.v.get("위촉 기간") else 648) - self.y, 160, 2), gap=2.0, x0=80, x1=self.W - 80)
        if self.v.get("위촉 기간"):
            self.y += 14
            self.center(self.t("위촉 기간: {위촉 기간}"), 14)
        self.y = max(self.y + 24, 630)
        self.b_sign("수여일", "기관명", "{대표자 직함}", "대표자")

    def b_notice(self):
        self.y = 80
        self.center(self.t("행사명"), 30, True, 1.4)
        if self.t("한 줄 소개"):
            self.y += 4
            self.center(self.t("한 줄 소개"), 13)
        self.y += 18
        self.line(M, self.y, self.W - M, self.y, 1.4)
        self.y += 24
        when = " ".join(x for x in (self.weekday(self.t("일시")), self.t("시간")) if x)
        for lb, v in [("일시", when)] + [(k, self.t(k)) for k in ("장소", "대상", "준비물", "회비", "신청 및 문의")]:
            if v:
                self.put(M, self.y, self.w(lb), 13, True)
                for r in self.rows(v, self.W - 2 * M - 96, 13):
                    self.put(M + 96, self.y, r, 13)
                    self.y += 24
                self.y += 4
        if when or any(self.t(k) for k in ("장소", "대상", "준비물", "회비", "신청 및 문의")):
            self.y += 10
            self.line(M, self.y, self.W - M, self.y, .7)
            self.y += 20
        self.flow(self.t("안내 내용"), 12, 1.85)
        self.host(110)

    def host(self, low):
        """Write the organiser name at the bottom of the page. Leaves the start point so it does not go to the next page alone, like the signature block."""
        if self.t("주최"):
            h = 24 * len(self.rows(self.t("주최"), self.W - 2 * M, 15, True))
            self.y += 30 * self.k
            self.room(h)
            self.sig = self.page.number, self.y
            self.y = max(self.y, min(self.H - low, self.low - h))  # If the name spans several lines, start that much higher
            self.center(self.t("주최"), 15, True)

    @staticmethod
    def weekday(s):
        d = parse_date(s)
        return f"{s} ({'월화수목금토일'[d.weekday()]})" if d and "(" not in s else s

    def b_roster(self):
        names = [(p + [""])[:2] for p in people(self.t("참석자 명단"))]
        team = any(t for _, t in names)  # Add an affiliation column only if someone has an affiliation
        days = [n.strip() for n in re.split(r"[\n,]+", self.t("날짜 목록")) if n.strip()] or [""] * 10
        self.center(self.t("{모임명} 출석부"), 18, True, 1.5)
        if self.t("담당자"):
            s = self.w("담당") + "  " + self.t("담당자")
            self.put(self.W - M - self.width(s, 10), self.y, s, 10)
        self.y += 20
        ws = [28, *[70] * team, 78]
        ws += [(self.W - 2 * M - sum(ws)) / len(days)] * len(days)
        size = 9 if len(days) <= 12 else 7.5

        def tall(vals, h):
            return max([h] + [self.cell_h(v, w, size, 1, 0) for v, w in zip(vals, ws)])

        def row(vals, h, head=False):
            x, h = M, tall(vals, h)
            for v, w in zip(vals, ws):
                self.rect(x, self.y, x + w, self.y + h, GRAY if head else None)
                self.cell(x, self.y, x + w, self.y + h, v, size, head, "center", 1)
                x += w
            self.y += h
        head = [self.w("번호"), *[self.w("소속")] * team, self.w("이름")] + days
        while size > 4.5 and tall(head, 24) > 160:  # Keep the table header within the page even with long text in the date cell
            size -= .5
        row(head, 24, True)
        for i, (n, t) in enumerate(names, 1):
            vals = [str(i), *[t] * team, n] + [""] * len(days)
            if self.room(tall(vals, 23)):
                row(head, 24, True)
            row(vals, 23)
        row(["", *[""] * team, self.w("출석")] + [""] * len(days), 24, True)


    # ---------- Parts used in certificates, applications and contracts ----------
    def b_docno(self, key, head="제 "):
        s = self.t(key)
        if s:  # If written like je2026-041ho or chongmu je2026-041ho (general affairs no.), use as is
            self.put(M, self.y - 20, s if head == "제 " and re.search(r"제\s*\S+|호$", s) else f"{head}{s}" + (" 호" if head == "제 " else ""), 10.5)

    def para(self, s, size=11, gap=1.7, x0=None, dent=0):
        """One paragraph. dent is the indent width from the second line on."""
        x0, x1, gap = M if x0 is None else x0, self.W - M, max(1.4, gap * (.4 + .6 * self.k))
        for i, part in enumerate(s.split("\n")):
            for k, r in enumerate(self.rows(part, x1 - x0 - dent, size)):
                self.room(size * gap)
                self.put(x0 + (dent if k or i else 0), self.y, r, size)
                self.y += size * gap

    def b_para(self, s, size=11):
        self.para(self.gaps(s), size)

    def gaps(self, s):
        """Empty fields are left blank for handwriting."""
        return self.note(s, self.money(josa(re.sub(r"\{(.+?)\}", lambda m: str(self.v.get(m[1], m[0])) or " " * 14, self.w(s)))))

    def b_points(self, rows, size=11):
        """Numbered official letter body. (required field, sentence) is dropped if the field is empty. A leading - marks a sub-level item."""
        n = k = 0
        lines = []
        for r in rows:
            need, s = r if isinstance(r, tuple) else ("", r)
            if need and not self.on(need):
                continue
            own, s = s, self.gaps(s)
            if not s.strip():
                continue
            if s.startswith("- "):
                k += 1
                more = [x.strip() for x in s[2:].split("\n") if x.strip()]
                cut = re.match(r"(.{1,20}?): (.+)", more[0])
                if len(more) > 1 and cut:  # Fields entered on several lines are split into 1), 2)
                    lines.append((0, "가나다라마바사아자차카타파하"[(k - 1) % 14] + ". ", M + 16, cut[1], own))
                    lines += [(0, f"{i}) ", M + 32, x, own) for i, x in enumerate([cut[2]] + more[1:], 1)]
                else:
                    lines.append((0, "가나다라마바사아자차카타파하"[(k - 1) % 14] + ". ", M + 16, "\n".join(more), own))
            else:
                n, k = n + 1, 0
                lines.append((4 if n > 1 else 0, f"{n}. ", M, s, own))
        if lines and not self.t("붙임").strip():  # Without attachments, mark the end after the last line of the body
            lines[-1] = (*lines[-1][:3], lines[-1][3].rstrip() + self.close(), lines[-1][4])
        for gap, mark, x, s, self.lead in lines:
            self.y += gap
            self.para(mark + s, size, 1.75, x, self.width(mark, size))
        self.lead = ""

    def b_sides(self, groups):
        """Table with categories grouped vertically on the left. Used in powers of attorney and employment contracts."""
        side, lw, x0, x1 = 68, 82, M + 68, self.W - M
        fit = lambda s: min(10, 10 * (lw - 9) / max(self.width(x, 10, True) for x in s.split("\n"))) if "\n" in s else 10  # For two-line names, shrink so each fits on one line
        for name, rows in groups:
            name = self.w(name)
            hs = [max([max(23, 30 * self.k)] + [c[2] for c in row if len(c) > 2] + [self.cell_h(self.t(c[1]), (x1 - x0) / len(row) - lw) for c in row] + [self.cell_h(self.w(c[0]), lw, fit(self.w(c[0])), 4) for c in row]) for row in rows]
            if sum(hs) <= self.H - 150:
                self.room(sum(hs))
            top = self.y

            def side_cell():
                if self.y > top:
                    self.rect(M, top, M + side, self.y, GRAY)
                    self.cell(M, top, M + side, self.y, name, 10.5, True, "center", 3)
            for row, h in zip(rows, hs):
                w, vals = (x1 - x0) / len(row), [self.t(c[1]) for c in row]
                left = [self.rows(v, w - lw - 14, 10) for v in vals]
                while True:  # Cells longer than the remaining space continue onto the next page
                    n = max(0, int((self.low - self.y - 11) // 14))
                    if self.y + h > self.low and (len(row) > 1 or n < 3) and self.y > self.top:
                        side_cell()
                        self.new()
                        top = self.y
                        continue
                    cut = self.y + h > self.low
                    hh = n * 14 + 11 if cut else h
                    for i, c in enumerate(row):
                        a = x0 + w * i
                        self.rect(a, self.y, a + lw, self.y + hh, GRAY)
                        self.cell(a, self.y, a + lw, self.y + hh, self.w(c[0]), fit(self.w(c[0])), True, "center", 4)
                        self.rect(a + lw, self.y, a + w, self.y + hh)
                        self.cell(a + lw, self.y, a + w, self.y + hh, "\n".join(left[i][:n] if cut else left[i]))
                    self.y += hh
                    if not cut:
                        break
                    left = [x[n:] for x in left]
                    h = max(30, max(map(len, left)) * 14 + 11)
            side_cell()

    def b_article(self, s, size, lead=""):
        """Clause text. With several lines, indent from the second by the width of the leading number, and outdent numbers written per line."""
        for i, ln in enumerate((lead + s).split("\n")):
            m = _MARK.match(ln)
            self.para(ln, size, 1.62, M + 10 + (self.width(lead, size) if i else 0), self.width(ln[:m.end()], size) if m else 0)

    def b_articles(self, arts, style):
        """Clause. If style is je, written as Article 1 (title), otherwise 1. title. The third value means drop the clause if that field is empty."""
        n, size = 0, round(10.5 - (1 - self.k) * 4, 1)
        for title, lines, *need in arts:
            if need and not self.on(need[0]):
                continue
            title = self.w(title)
            if not title and not any(self.w(x if isinstance(x, str) else x[1]) for x in lines):
                continue
            n += 1
            self.y += 5 * self.k
            self.room(52)
            self.put(M, self.y, f"제{n}조 ({title})" if style else f"{n}. {title}", size + .5, True)
            self.y += 19 - 9 * (1 - self.k)
            lines = [x[1] if isinstance(x, tuple) and x[0] not in ("across", "items") else x for x in lines if isinstance(x, str) or x[0] in ("across", "items") or self.on(x[0])]
            many = style and sum(isinstance(x, str) and bool(self.w(x).strip()) for x in lines) > 1
            k = 0
            for ln in lines:
                if isinstance(ln, tuple):
                    self.y += 3
                    getattr(self, "b_" + ln[0])(*ln[1:])
                    self.y += 7
                    continue
                s = self.gaps(ln)
                if not s.strip():
                    continue
                k += 1
                self.b_article(s, size, f"{k}. " if many and not s.startswith("- ") else "")

    def b_across(self, key):
        """Amount table laying a few items side by side, such as the breakdown of an annual salary. The total annual salary is written at the bottom."""
        rows = self.v[key] or [["", ""]]
        total, w0 = self.sums[key], 74
        names = [self.w("구분")] + [r[0] for r in rows]
        month = [self.w("월 지급액")] + [r[1] for r in rows]
        year = [self.w("연 지급액")] + [f"{digits(r[1]) * 12:,}" if digits(r[1]) else "" for r in rows]
        w = (self.W - 2 * M - 10 - w0) / (len(names) - 1)
        wide = max(self.width(v, 9.5, True) for line in (month, year) for v in line[1:])
        size = max(6, min(9.5, 9.5 * (w - 13) / wide)) if wide else 9.5
        self.room(100)
        for i, line in enumerate((names, month, year)):
            h = max(self.cell_h(v, w, size, 6 if i and j else 3, 23) for j, v in enumerate(line))
            x = M + 10
            for j, v in enumerate(line):
                ww = w if j else w0
                self.rect(x, self.y, x + ww, self.y + h, GRAY if not i or not j else None)
                self.cell(x, self.y, x + ww, self.y + h, v, size if j else 9.5, not i or not j, "center" if not i or not j else "right", 6 if i and j else 3)
                x += ww
            self.y += h
        x, mid = M + 10, (M + 10 + self.W - M) / 2
        self.rect(x, self.y, mid, self.y + 25, GRAY)
        self.cell(x, self.y, mid, self.y + 25, self.w("연봉 총액"), 9.5, True, "center", 3)
        self.rect(mid, self.y, self.W - M, self.y + 25)
        self.cell(mid, self.y, self.W - M, self.y + 25, f"{total * 12:,}원 (월 {total:,}원)" if total else "", 9.5, True, "center", 3)
        self.y += 25

    def pairs(self, sides):
        """Group signature blocks two by two and align the rows of the left and right sides. [([name], [[(field, where the value is written, lines of the value)]])]"""
        got, out = [], []
        sides = [(s[0], [r[:2] for r in s[1] if len(r) < 3 or self.on(r[2])]) for s in sides if len(s) < 3 or self.on(s[2])]
        seal = self.seal()[1]
        cols = 3 if len(sides) == 3 and all(len(rows) == 1 for _, rows in sides) and seal < 40 else 2  # three people who only write their names go on one line
        w = (self.W - 2 * M - 24 * (cols - 1)) / cols
        for name, rows in sides:
            side = []
            for j, (lb, k) in enumerate(rows):
                lb = self.t(lb) if "{" in lb else self.w(lb)
                at = max(56, self.width(lb, 10.5) + 10)
                side.append((lb, at, self.rows(self.t(k), w - at - (seal + 6 if j == len(rows) - 1 else 0), 10.5, j == len(rows) - 1)))
            got.append((self.w(name), side))
        for i in range(0, len(got), cols):
            two = got[i:i + cols]
            n = max(len(s) for _, s in two)
            out.append(([a for a, _ in two], list(zip(*[s[:-1] + [None] * (n - len(s)) + s[-1:] for _, s in two]))))
        return out

    def seal(self):
        """Size and width of the seal mark in a contract's signature block. If the wording is made longer, allow that much more width."""
        s = self.words.get("(인)", "(인)")
        size = self.shrink(s, 10.5, 110, 1)
        return size, max(24, self.width(s, size))

    def both_h(self, sides):
        return sum(30 + sum(max(len(c[2]) for c in row if c) * 17 + 4 for row in rows) for _, rows in self.pairs(sides))

    def b_both(self, sides):
        """Signature block of the contracting parties. The seal is stamped next to the first person."""
        self.room(self.both_h(sides))
        size, seal = self.seal()
        for n, (names, rows) in enumerate(self.pairs(sides)):
            w = (self.W - 2 * M - 24 * (max(2, len(names)) - 1)) / max(2, len(names))
            for i, name in enumerate(names):
                self.put(M + i * (w + 24), self.y, name, 11.5, True)
                self.line(M + i * (w + 24), self.y + 19, M + i * (w + 24) + w, self.y + 19, .8)
            self.y += 26
            for j, row in enumerate(rows):
                last = j == len(rows) - 1
                for i, c in enumerate(row):
                    x = M + i * (w + 24)
                    if not c:
                        continue
                    self.put(x, self.y, c[0], 10.5)
                    for k, r in enumerate(c[2]):
                        self.put(x + c[1], self.y + 17 * k, r, 10.5, last)
                    if last:
                        tail = self.w("(인)")
                        self.put(x + w - seal, self.y, tail, size)
                        if not n and not i:
                            self.put_stamp(x + w - seal + self.width(tail, size) / 2, self.y + 7)
                self.y += max(len(c[2]) for c in row if c) * 17 + 4
            self.y += 4

    def b_terms(self, rows):
        """Items of the standard employment contract. A line starting with - is content of the item right above. (required field, sentence) is left out if that field
        is empty."""
        n, size = 0, 10.5 - (1 - self.k) * 3
        for r in rows:
            if isinstance(r, tuple) and r[0] in ("boxes", "week"):
                getattr(self, "b_" + r[0])(*r[1:])
                continue
            need, s = r if isinstance(r, tuple) else ("", r)
            if need and not self.on(need):
                continue
            s = self.gaps(s)
            if s.startswith("- ") or r[1:] == ("{특약 사항}",):
                for ln in s.split("\n"):
                    self.para(ln, size, 1.5, M + 10, self.width("- ", size) if ln.startswith("- ") else 0)
                continue
            n += 1
            self.y += 4 * self.k
            self.room(38)
            self.para(f"{n}. {s}", size, 1.55, M, self.width(f"{n}. ", size))

    def b_boxes(self, key, *names):
        """Check boxes with the applicable one marked."""
        self.room(22)
        x, got = M + 20, insured(self.v.get(key)) or ()
        for s in names:
            self.rect(x, self.y + 2, x + 10, self.y + 12, w=.9)
            if s in got and not self.v.get("_빈 양식"):
                self.line(x + 2, self.y + 7, x + 4.5, self.y + 10, 1.4)
                self.line(x + 4.5, self.y + 10, x + 9, self.y + 3.500, 1.4)
            self.put(x + 15, self.y, self.w(s), 11)
            x += 38 + self.width(self.w(s), 11)
        self.y += 18

    def b_week(self, key):
        """Working hours table with the days of the week laid out horizontally."""
        days = [r for r in self.v[key] if self.v.get("_빈 양식") or any(r[1:])] or self.v[key] or [[""] * 5]
        w0, x0 = 66, M + 10
        w = (self.W - M - x0 - w0) / len(days)
        table = [["", *(f"{r[0]}요일" if len(r[0]) == 1 else r[0] for r in days)]] + [[self.w(s), *(r[i] for r in days)] for s, i in (("근로시간", 4), ("시업", 1), ("종업", 2), ("휴게시간", 3))]
        table = [[re.sub(r"\s*~\s*", " ~\n", s, count=1) if j and "~" in s and self.width(s, 9) > w - 4 else s for j, s in enumerate(line)] for line in table]  # A time range too long for one line is broken after the ~
        hs = [max(self.cell_h(s, w if j else w0, 9, 2, 19) for j, s in enumerate(line)) for line in table]
        self.y += 3
        self.room(sum(hs))
        for i, (line, h) in enumerate(zip(table, hs)):
            for j, s in enumerate(line):
                a = x0 + w0 + w * (j - 1) if j else x0
                self.rect(a, self.y, a + (w if j else w0), self.y + h, None if i and j else GRAY)
                self.cell(a, self.y, a + (w if j else w0), self.y + h, s, 9, not (i and j), "center", 2)
            self.y += h
        self.y += 5

    def sides_of(self, groups):
        """[name, [(field, lines of the value)]] for each person who signs."""
        at = max(self.width(self.w(n), 11.5) for n, _ in groups) + 12
        name = max([self.width(self.w(a), 11.5) for _, rows in groups for a, _ in rows if a] or [-14]) + 14
        most = self.W - 2 * M - at - name - 60
        return at, name, [(self.w(n), [(self.w(a) if a else "", self.rows(" ".join(self.t(k).split()), most, 11.5) or [""]) for a, k in rows]) for n, rows in groups]

    def parties_h(self, groups):
        return sum(18 * self.k + round(20 * self.k ** .5) * sum(len(v) for _, v in rows) for _, rows in self.sides_of(groups)[2])

    def b_parties(self, groups, seal="(인)"):
        """Signature block listing the contracting parties one above the other. The seal mark goes at the end of the last line, and the seal is stamped for the first
        person."""
        self.room(self.parties_h(groups))
        (at, name, got), h = self.sides_of(groups), round(20 * self.k ** .5)
        end = max([150] + [self.width(rows[-1][1][-1], 11.5) for _, rows in got]) + 18
        for i, (who, rows) in enumerate(got):
            self.put(M, self.y, who, 11.5, True)
            for a, lines in rows:
                self.put(M + at, self.y, a, 11.5)
                for ln in lines:
                    self.put(M + at + name, self.y, ln, 11.5)
                    self.y += h
            s = self.w(seal)
            self.put(M + at + name + end, self.y - h, s, 11.5)
            if not i:
                self.put_stamp(M + at + name + end + self.width(s, 11.5) / 2, self.y - h + 7)
            self.y += 18 * self.k

    def b_right(self, s):
        """One right-aligned confirmation line."""
        self.y += 20
        self.room(24)
        self.right(self.t(s))

    def b_card(self, rows):
        """Personal details table with a space for a photo."""
        x0, h, lw = M + 92, max(23, 29 * self.k), 66
        hs = [max([h] + [self.cell_h(self.t(k), (self.W - M - x0) / len(r) - lw, 9.5, 6) for _, k in r]) for r in rows]
        self.rect(M, self.y, x0, self.y + sum(hs))
        self.cell(M, self.y, x0, self.y + sum(hs), self.w("사진\n(3 x 4cm)"), 9.5, align="center")
        for row, h in zip(rows, hs):
            w = (self.W - M - x0) / len(row)
            for i, (lb, k) in enumerate(row):
                a = x0 + w * i
                self.rect(a, self.y, a + lw, self.y + h, GRAY)
                self.cell(a, self.y, a + lw, self.y + h, self.w(lb), 9.5, True, "center", 4)
                self.rect(a + lw, self.y, a + w, self.y + h)
                self.cell(a + lw, self.y, a + w, self.y + h, self.t(k), 9.5, pad=6)
            self.y += h

    def b_notice3(self, cols):
        """Notices in a consent form. Purpose of use, retention period and recipients are written larger and bolder."""
        n, w = len(cols), (self.W - 2 * M) / len(cols)
        big = [12 if re.search("목적|기간|제공받는 자", lb) else 10 for lb, _ in cols]
        left = [self.rows(self.t(k), w - 16, s, s > 10) for (_, k), s in zip(cols, big)]
        first = True
        while first or any(left):  # long content continues on the next page, drawn together with the header
            self.room(28 + 60)
            free = self.low - self.y - 28 - 24
            part = [rs[:max(1, int(free // (s * 1.4)))] for rs, s in zip(left, big)]
            left = [rs[len(p):] for rs, p in zip(left, part)]
            h = min(free + 24, max([110 if first and not any(left) else 30] + [len(p) * s * 1.4 + 24 for p, s in zip(part, big)]))
            for i, (lb, _) in enumerate(cols):
                x = M + i * w
                self.rect(x, self.y, x + w, self.y + 28, GRAY)
                self.cell(x, self.y, x + w, self.y + 28, self.w(lb), 10 if n < 4 else 9, True, "center", 3)
                self.rect(x, self.y + 28, x + w, self.y + 28 + h)
                self.cell(x, self.y + 28, x + w, self.y + 28 + h, "\n".join(part[i]), big[i], big[i] > 10, "center", 8)
            self.y += 28 + h
            first = False
            if any(left):
                self.new()

    def b_agree(self, ask, key, size=11.5):
        self.para(self.gaps(ask), size)
        self.y += 8 if size > 11 else 2
        x = self.W - M - 190
        self.room(24)
        for s in ("동의함", "동의하지 않음"):
            self.rect(x, self.y + 1, x + 11, self.y + 12, w=.9)
            if self.v.get(key) == s:
                self.line(x + 2, self.y + 6.500, x + 5, self.y + 10, 1.4)
                self.line(x + 5, self.y + 10, x + 10, self.y + 2.500, 1.4)
            self.put(x + 17, self.y, self.w(s), 11.5)
            x += 88
        self.y += 24

    def b_settle(self, key):
        """Amount left after subtracting the advance payment."""
        paid, used, some = digits(self.v.get(key)) or 0, self.sum, self.sum or digits(self.v.get(key)) is not None
        w = (self.W - 2 * M) / 6
        self.room(40)
        self.y += 10
        rest = used - paid
        for i, v in enumerate(("선지급금", f"{paid:,}", "사용 금액", f"{used:,}", "추가 지급액" if rest >= 0 else "반납액", f"{abs(rest):,}")):
            self.rect(M + i * w, self.y, M + (i + 1) * w, self.y + 26, None if i % 2 else GRAY)
            self.cell(M + i * w, self.y, M + (i + 1) * w, self.y + 26, (v if some else "") if i % 2 else self.w(v), 9.5, True, "right" if i % 2 else "center", 6)
        self.y += 26

    def b_pay(self):
        """Pay statement. Includes every item required by Article 27-2 of the Enforcement Decree of the Labor Standards Act."""
        self.b_title("급여명세서")
        self.y -= 10
        s, who = f"{self.w('지급일')} : {self.t('지급일')}", f"{self.w('회사명')} : {self.t('회사명')}"
        self.put(M, self.y, who, self.within(who, 10.5, self.W - 2 * M - self.width(s, 10.5) - 14))
        self.put(self.W - M - self.width(s, 10.5), self.y, s, 10.5)
        self.y += 20
        self.b_table([[("급여 귀속월", "귀속 월"), ("성명", "성명")], [("생년월일", "생년월일"), ("사번", "사번")], [("소속", "소속"), ("직위", "직위")]])
        self.y += 12
        heads = ("연장근로시간", "야간근로시간", "휴일근로시간", "통상시급")
        w = (self.W - 2 * M) / 4
        high = max(24, *(self.cell_h(self.t(lb) + "원", w, 10, 7, 0) for lb in heads))
        for i, lb in enumerate(heads):
            self.rect(M + i * w, self.y, M + (i + 1) * w, self.y + 23, GRAY)
            self.cell(M + i * w, self.y, M + (i + 1) * w, self.y + 23, self.w(lb), 9.5, True, "center")
            self.rect(M + i * w, self.y + 23, M + (i + 1) * w, self.y + 23 + high)
            v = self.t(lb)
            self.cell(M + i * w, self.y + 23, M + (i + 1) * w, self.y + 23 + high, v + "원" if lb == "통상시급" and v else v, 10, align="center")
        self.y += 35 + high
        give, cut = self.v["지급 내역"], self.v["공제 내역"]
        a, b = self.sums["지급 내역"], self.sums["공제 내역"]
        unit, some, less = self.w("(단위: 원)"), self.any("지급 내역"), self.any("공제 내역")
        self.put(self.W - M - self.width(unit, 9), self.y - 1, unit, 9)
        self.y += 13

        def line(vals, h=22, head=False):
            x, h = M, max([18, h * self.k] + [self.cell_h(v, w, 10, 8, 0) for v in vals])
            self.room(h)
            for i, v in enumerate(vals):
                self.rect(x, self.y, x + w, self.y + h, GRAY if head else None)
                self.cell(x, self.y, x + w, self.y + h, v, 10, head, "right" if i % 2 and not (head and not re.search(r"\d", v)) else "center", 8)
                x += w
            self.y += h
        line([self.w(s) for s in ("지급 내역", "지급 금액", "공제 내역", "공제 금액")], 24, True)
        for i in range(max(self.spare(8), len(give), len(cut), 1)):
            line([*(give[i] if i < len(give) else ("", "")), *(cut[i] if i < len(cut) else ("", ""))])
        line((self.w("지급액 합계"), f"{a:,}" if some else "", self.w("공제액 합계"), f"{b:,}" if less else ""), 25, True)
        self.rect(M, self.y, M + 2 * w, self.y + 28, GRAY)
        self.cell(M, self.y, M + 2 * w, self.y + 28, self.w("실지급액"), 11.5, True, "center")
        self.rect(M + 2 * w, self.y, self.W - M, self.y + 28)
        self.cell(M + 2 * w, self.y, self.W - M, self.y + 28, f"{a - b:,}" if some else "", 11.5, True, "right", 8)
        self.y += 40
        if self.v["계산 방법"]:
            self.b_head("계산 방법")
            self.b_items("계산 방법", {"least": 1, "total": False})
        self.b_note("비고")
        self.y += 20 * self.k
        self.b_text("귀하의 노고에 감사드립니다.", 11)

    # ---------- Public agency documents ----------
    def mark(self, x, y, s, size):
        """Symbols missing from the font are written in Malgun Gothic."""
        keep = self.key
        if fonts.missing(s, *self.key):
            self.key = fonts.by_menu("맑은 고딕")
            self.chars.setdefault(self.key, set())
        self.put(x, y, s, size)
        self.key = keep

    def band(self, y, a, b, k, h=4.5):
        """Two-color bands above and below the title. k is the share taken by the first color."""
        x = M + (self.W - 2 * M) * k
        self.page.draw_rect(fitz.Rect(M, y, x, y + h), color=None, fill=a)
        self.page.draw_rect(fitz.Rect(x, y, self.W - M, y + h), color=None, fill=b)

    def outline(self, s, chapters=False):
        """Report body with levels marked by #, a Korean circle bullet, - and *. With chapters, # is a chapter title."""
        self.heads = []
        lines, i = s.replace("\r", "").split("\n"), 0
        while i < len(lines):
            ln = lines[i].strip()
            if "\t" in lines[i]:
                j = i
                while j < len(lines) and "\t" in lines[j]:
                    j += 1
                self.y += 6
                self.grid([x.split("\t") for x in lines[i:j]], 10)
                i = j
                continue
            i += 1
            if not ln:
                self.y += 8 * self.k
                continue
            m = re.match(r"(##|#|□|[ㅇ○❍◦]|o(?=\s)|[-―]|[*※])\s*(.*)", ln)
            c, body = (m[1], m[2]) if m else ("", ln)
            if c == "#" and chapters:
                self.y += 16
                self.room(80)
                rs = self.rows(body, self.W - 2 * M - 56, 14, True)
                high = 8 + 18 * len(rs)
                n = len(self.heads)
                self.heads.append((body, self.page.number))
                self.page.draw_rect(fitz.Rect(M, self.y, M + 30, self.y + high), color=None, fill=NAVY)
                num = "ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ"[n] if n < 10 else str(n + 1)
                if fonts.missing(num, *self.bold):
                    num = str(n + 1)
                self.put(M + 15 - self.width(num, 13, True) / 2, self.y + high / 2 - 8, num, 13, True, (1, 1, 1))
                self.page.draw_rect(fitz.Rect(M + 36, self.y, self.W - M, self.y + high), color=None, fill=GRAY)
                for k, r in enumerate(rs):
                    self.put(M + 45, self.y + 4.500 + 18 * k, r, 14, True)
                self.y += high + 8
            elif c in ("#", "##", "□"):
                self.y += 9 * self.k
                self.room(56)
                self.rect(M + 4, self.y + 5, M + 14, self.y + 15, w=1.1)
                for r in self.rows(body, self.W - 2 * M - 24, 14, True):
                    self.put(M + 22, self.y, r, 14, True)
                    self.y += 23
            else:
                lv = 1 if c in "ㅇ○❍◦o" and c else 2 if c in ("-", "―") else 3 if c else 0
                x, size, sign = {0: (M + 14, 12, ""), 1: (M + 14, 12.5, "○"), 2: (M + 32, 12, "-"), 3: (M + 48, 10.5, "※" if c == "※" else "*")}[lv]
                self.y += 3 * self.k
                for k, r in enumerate(self.rows(body, self.W - M - x - (16 if sign else 0), size)):
                    self.room(size * 1.75)
                    if k == 0 and sign:
                        self.mark(x, self.y, sign, size)
                    self.put(x + (16 if sign else 0), self.y, r, size)
                    self.y += size * (1 + .7 * self.k)

    def right(self, s, size=10.5):
        if s:
            self.put(self.W - M - self.width(s, size), self.y, s, size)
            self.y += size * 1.9

    def b_brief(self):
        self.band(self.y, RED, RED, 1)
        self.y += 13
        self.center(self.t("제목"), 21, True, 1.45)
        self.y += 7
        self.band(self.y, RED, RED, 1)
        self.y += 18
        if self.t("보고 개요"):
            self.line(M, self.y - 8, self.W - M, self.y - 8, .6)
            for r in self.t("보고 개요").split("\n"):
                self.mark(M + 6, self.y, "○", 12)
                self.para(r, 12, 1.7, M + 22)
            self.y += 4
            self.line(M, self.y, self.W - M, self.y, .6)
            self.y += 6
        self.right("  ".join(x for x in (self.t("보고일"), self.t("보고자"), self.t("연락처")) if x))
        self.outline(self.t("내용"))
        if self.t("담당자"):
            self.y = max(self.y + 24 * self.k ** 5, self.H - 86)
            self.room(20)
            s = self.t("담당자: {담당자}")
            self.put(self.W - M - self.width(s, 10.5), self.y, s, 10.5)

    def b_report(self):
        """Cover, table of contents, body. The page numbers in the contents are written after the whole body is laid out."""
        self.y = 200
        self.band(self.y, NAVY, SKY, .8, 6)
        self.y += 38
        self.center(self.t("제목"), self.fit(self.t("제목"), 27, 150, 2 * M, 1.6), True, 1.45)  # The cover is one page, so that the contents come right after it
        self.y += 24
        self.band(self.y, SKY, NAVY, .78, 6)
        self.y = max(self.y + 110, 450)
        self.center(self.t("작성일"), 17, True)
        self.y = max(self.y + 90, 610)
        self.center(self.t("기관명"), 20, True)
        self.new()
        self.new()
        self.band(self.y, NAVY, SKY, .8)
        self.y += 12
        self.center(self.t("제목"), 17, True, 1.5)
        self.y += 5
        self.band(self.y, SKY, NAVY, .78)
        self.y += 12
        self.outline(self.t("내용"), True)
        added, end = [x.strip() for x in self.t("붙임").split("\n") if x.strip()], self.y
        for n in range(2, len(self.doc)):
            self.page = self.doc[n]
            s = f"- {n - 1} -"
            self.put((self.W - self.width(s, 10)) / 2, self.H - 44, s, 10)
        self.page, self.y = self.doc[1], 84
        for x in (0, 8):
            for x0 in (self.W / 2 - 78 + x, self.W / 2 + 72 - x):
                self.page.draw_rect(fitz.Rect(x0, self.y, x0 + (4 if not x else 6), self.y + 34), color=None, fill=NAVY if not x else SKY)
        self.y += 3
        self.center("    ".join(self.w("목차")), 21, True)
        self.y += 40
        top = self.y
        heads = [self.rows(h, 330, 14, True) for h, _ in self.heads]
        notes = [self.rows(f"{i}. {s}", self.W - 2 * M - 60, 12) for i, s in enumerate(added, 1)]
        need = 40 + sum(18 + 18 * len(h) for h in heads) + (38 + 21 * sum(map(len, notes)) if notes else 0)
        k = min(1, (self.low - top) / need)  # with many chapters and attachments, tighten the line spacing to fit one page
        k = k if k >= .55 else .65
        frame = lambda: self.page.draw_rect(fitz.Rect(M, top, self.W - M, max(self.y + 14 * k, 420)), color=NAVY, width=1.2)

        def turn(h):
            """If it still overflows when tightened, continue the contents on the next page. Body page numbers do not count the contents, so they stay as they are."""
            nonlocal top, toc
            if self.y + h > self.low:
                frame()
                toc, top = toc + 1, 72
                self.page = self.doc.new_page(toc, width=self.W, height=self.H)
                self.ops = [(p + (p >= toc), *x) for p, *x in self.ops]
                self.y = top + 26 * k
        toc = 1
        self.y += 26 * k
        for i, (_, n) in enumerate(self.heads):
            turn(18 * len(heads[i]) + 14 * k)
            num = "ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ"[i] if i < 10 else str(i + 1)
            num = str(i + 1) if fonts.missing(num, *self.bold) else num
            lead, pg = f"{num}. ", str(n - 1)
            for j, r in enumerate(heads[i]):
                s = lead + r if not j else r
                self.put(M + 24 + (self.width(lead, 14, True) if j else 0), self.y, s, 14, True)
                self.y += 18 * max(k, .9) if j < len(heads[i]) - 1 else 0
            s = lead + heads[i][-1]
            pw = self.width(pg, 13, True)
            self.put(self.W - M - 24 - pw, self.y, pg, 13, True)
            self.page.draw_line((M + 34 + self.width(s, 14, True), self.y + 12), (self.W - M - 34 - pw, self.y + 12), width=1, dashes="[1 4] 0")
            self.y += 36 * k
        if added:
            turn(80 * k)
            self.y += 12 * k
            self.put(M + 24, self.y, f"[{self.w('붙임')}]", 13, True)
            self.y += 26 * k
            for i, rs in enumerate(notes, 1):
                turn(21 * k * len(rs))
                for j, x in enumerate(rs):
                    self.put(M + (34 if not j else 34 + self.width(f"{i}. ", 12)), self.y, x, 12)
                    self.y += 21 * k
        frame()
        self.page, self.y = self.doc[len(self.doc) - 1], end

    def b_onepage(self):
        kinds, now = [self.w(k) for k in ("긴급", "보고", "공유")], self.w(self.t("구분"))
        x, w = self.W - M - 114, 38
        for i, k in enumerate(kinds):
            on = k == now
            self.page.draw_rect(fitz.Rect(x + i * w, 44, x + (i + 1) * w, 64), color=(.35, .35, .35), fill=NAVY if on else None, width=.6)
            self.put(x + i * w + (w - self.width(k, 10, on)) / 2, 47.500, k, 10, on, (1, 1, 1) if on else (.45, .45, .45))
        self.y = 78
        self.band(self.y, NAVY, SKY, .5, 3.5)
        self.y += 11
        self.center(self.t("제목"), 19, True, 1.45)
        self.y += 5
        self.band(self.y, SKY, NAVY, .5, 3.5)
        self.y += 11
        s = ", ".join(x for x in (self.t("보고일"), self.t("보고자"), self.t("연락처")) if x)
        self.right(f"({s})" if s else "", 10)
        self.outline(self.t("내용"))
        vals = [(self.w(k), self.t(k)) for k in ("보고 경로", "외부 수신처") if self.t(k)]
        if vals:
            self.y = max(self.y + 20 * self.k ** 5, self.H - 92)
            w = (self.W - 2 * M) / len(vals)
            h = max(26, *(self.cell_h(f"{k}: {v}", w, 10, 7, 0) for k, v in vals))
            self.y = min(self.y, max(self.H - 66 - h, 0)) if self.y == self.H - 92 else self.y
            self.room(h + 2)
            for i, (k, v) in enumerate(vals):
                self.rect(M + i * w, self.y, M + (i + 1) * w, self.y + h, w=.5)
                self.cell(M + i * w, self.y, M + (i + 1) * w, self.y + h, f"{k}: {v}", 10)

    def b_gov(self):
        """Follows the draft document layout in the Enforcement Rules of the Regulations on the Operation and Innovation of Administrative Affairs."""
        self.center(self.t("기관명"), 22, True, 1.5)
        self.y += 18
        x = self.after([self.w(lb) for lb in ("수신", "(경유)", "제목")], 48, 11.5, True)
        for lb, k in (("수신", "수신"), ("(경유)", "경유"), ("제목", "제목")):
            self.put(M, self.y, self.w(lb), 11.5, lb == "제목")
            for r in self.rows(self.t(k), self.W - 2 * M - x, 11.5, lb == "제목"):
                self.put(M + x, self.y, r, 11.5, lb == "제목")
                self.y += 21
        self.y += 3
        self.line(M, self.y, self.W - M, self.y, 1.2)
        self.y += 16
        added = [x.strip() for x in self.t("붙임").split("\n") if x.strip()]
        body = self.t("내용").rstrip().split("\n")
        for i, ln in enumerate(body):
            ln = ln.strip()
            m = re.match(r"(\d{1,2}\.|[가-하]\.|\d{1,2}\)|[가-하]\)|[-ㅇ○])\s*", ln)
            lv = 0 if not m or re.fullmatch(r"\d+\.", m[1]) else 1 if re.fullmatch(r"[가-하]\.", m[1]) else 2 if re.fullmatch(r"\d+\)", m[1]) else 3
            if i == len(body) - 1 and not added and ln:
                ln += self.close()
            size = 11.5
            self.para(ln, size, 1.8, M + lv * 14, self.width(m[1] + " ", size) if m else 0) if ln else self.b_gap(10)
        if added:
            self.y += 12
            self.added(added, 11.5)
        third = (self.W - 2 * M) / 3
        people = [(s, self.shrink(s, 10, third - 6, 2)) for k in ("기안자", "검토자", "결재권자") for s in (f"{self.w(k)}  {self.t(k)}",)]
        people = [(self.rows(s, third - 6, size), size) for s, size in people]
        more = max(0, max(len(r) for r, _ in people) - 2) * 14  # if the names run past two lines, start that much higher
        if more > 300:
            raise EditError("기안자·검토자·결재권자 입력란의 내용이 너무 깁니다. 직위와 이름만 입력하세요.")
        helped, at = self.rows(f"{self.w('협조자')}  {self.t('협조자')}", self.W - 2 * M, 10), self.t("시행일")
        sent = self.rows(f"{self.w('시행')}  {self.t('시행 번호')}" + (f" ({at})" if at else ""), self.W - 2 * M, 10)
        got = f"{self.w('접수')}  {self.t('접수 번호')}"
        s_got = self.shrink(got, 10, self.W - 2 * M, 1)
        wide, x_got = self.width(got, s_got), max(self.W / 2, M + self.width(sent[-1], 10) + 16)  # if the issue number is long, push the receipt number back behind it; if it still overflows, write it on the next line
        if x_got + wide > self.W - M:
            x_got = max(M, min(self.W / 2, self.W - M - wide))
            sent.append("")
        lines = ["  ".join(x for x in (f"우 {self.t('우편번호')}" if self.t("우편번호") else "", self.t("주소"), f"/ {self.t('홈페이지')}" if self.t("홈페이지") else "") if x),
                 "  ".join(x for x in (f"{self.w('전화번호')} {self.t('전화')}" if self.t("전화") else "", f"{self.w('팩스번호')} {self.t('팩스')}" if self.t("팩스") else "",
                                       f"/ {self.t('이메일')}" if self.t("이메일") else "", f"/ {self.t('공개 구분')}") if x).removeprefix("/ ")]
        last = [r for s in lines for r in self.rows(s, self.W - 2 * M, 9.5)]
        low = (len(helped) + len(sent) - 2) * 14 + max(0, len(last) - 4) * 15  # up to four lines fit inside the bottom margin
        if low > 300 or wide > self.W - 2 * M:
            raise EditError("협조자, 시행 번호, 접수 번호, 주소, 홈페이지에 입력한 내용이 너무 깁니다. 내용을 줄여서 입력하세요.")
        foot, name = 128 + more + low, self.t("발신 명의")
        self.y += 24
        if self.y + 60 > self.H - 56 - foot:
            self.new()
        self.sig = self.page.number, self.y
        self.y = max(self.y, self.H - 56 - foot - 62)
        if name:
            w = self.width(name, 20, True)
            self.lead = "발신 명의"
            self.put((self.W - w) / 2, self.y, name, 20, True)
            self.put_stamp((self.W + w) / 2 - 4, self.y + 14)
        else:
            self.put_stamp(self.W / 2, self.y + 14)
        self.y = self.H - 56 - foot
        self.page.draw_rect(fitz.Rect(M, self.y, self.W - M, self.y + 3.5), color=None, fill=(.6, .6, .6))
        self.y += 12
        for i, (rs, size) in enumerate(people):
            self.lead = ("기안자", "검토자", "결재권자")[i]
            for j, r in enumerate(rs):
                self.put(M + i * third, self.y + j * 14, r, size)
        self.y += 30 + more
        for rs in (helped, sent):
            self.lead = "협조자" if rs is helped else "시행 번호"
            for i, r in enumerate(rs):
                self.y += 14 if i else 0
                self.put(M, self.y, r, 10)
            if rs is sent:
                self.put(x_got, self.y, got, s_got)
            self.y += 19
        self.lead = "주소"
        for r in last:
            self.put(M, self.y, r, 9.5)
            self.y += 15
        self.lead = ""

    # ---------- Events ----------
    def when(self):
        return " ".join(x for x in (self.weekday(self.t("일시")), self.t("시간")) if x)

    def b_program(self):
        self.y = 78
        self.center(self.t("행사명"), 26, True, 1.45)
        self.y += 6
        self.center("   ".join(x for x in (self.when(), self.t("장소")) if x), 12)
        self.y += 16
        self.line(M, self.y, self.W - M, self.y, 1.2)
        self.y += 24
        if self.t("사회"):
            self.right(self.w("사회") + "  " + self.t("사회"), 11.5)
            self.y += 8
        line = 21 * (.4 + .6 * self.k)  # if it runs slightly over one sheet, tighten the line spacing to fit one sheet
        for a, b, c in self.v["순서"]:
            left, right = self.rows(a, 150 if b else 170, 13.5, True), self.rows(c, 110, 12)
            sides = max([self.width(r, 13.5, True) + 12 for r in left] + [self.width(r, 12) for r in right] + [100])  # The middle is as wide as what stands beside it leaves
            mid = self.rows(b, self.W - 2 * M - 2 * (sides + 16), 12)
            h = max(len(left), len(right), len(mid)) * line + 12 * self.k
            self.room(h)
            for rs, x, size, bold, al in ((left, M + 6, 13.5, True, 0), (mid, self.W / 2 + 6, 12, False, .5), (right, self.W - M - 6, 12, False, 1)):
                for i, r in enumerate(rs):
                    self.put(x - self.width(r, size, bold) * al, self.y + i * line, r, size, bold)
            self.y += h
            self.page.draw_line((M, self.y - 6 * self.k), (self.W - M, self.y - 6 * self.k), width=.5, color=(.7, .7, .7), dashes="[1 3] 0")
        if self.t("안내 사항"):
            self.y += 18
            self.room(50)
            self.put(M, self.y, self.w("안내 사항"), 12, True)
            self.y += 22
            self.flow(self.t("안내 사항"), 11)
        self.host(100)

    def b_invite(self):
        for d, w in ((30, 1.4), (35, .5)):
            self.rect(d, d, self.W - d, self.H - d, w=w)
        self.y = 150
        self.center("  ".join(self.w("초대장")), 30, True)
        self.y += 40
        if self.t("받는 사람"):
            self.center(self.t("받는 사람"), 15, True)
            self.y += 18
        gap = 2.1 * (.4 + .6 * self.k)
        self.center(self.t("초대 문구"), self.fit(self.t("초대 문구"), 14, 500 - self.y, 160, gap), gap=gap, x0=80, x1=self.W - 80)
        self.y += 36 * self.k
        self.center(self.t("행사명"), 19, True)
        self.y += 24
        rows = [(self.w(lb), v) for lb, v in (("일시", self.when()), ("장소", self.t("장소")), ("회신 및 문의", self.t("신청 및 문의"))) if v]
        x = 120 + max([self.width(lb, 13, True) for lb, _ in rows] or [0]) + 18
        for lb, v in rows:
            self.put(120, self.y, lb, 13, True)
            for r in self.rows(v, self.W - 90 - x, 13):
                self.put(x, self.y, r, 13)
                self.y += 25
        self.y += 40 * self.k
        h = 29 + 27.2 * len(self.rows(self.t("주최"), self.W - 2 * M, 17, True))
        self.room(h)  # treat like a signature block so that the date and host alone do not spill onto the next page
        self.sig = self.page.number, self.y
        self.y = max(self.y, min(660, self.low - h))
        self.center(self.t("작성일"), 12.5)
        self.y += 8
        self.center(self.t("주최"), 17, True)

    def b_signin(self):
        who = people(self.t("참석자 명단"))
        self.b_title("참석자 서명부")
        self.b_table([[("행사명", "행사명")], [("일시", "{일시 요일 포함} {시간}")], [("장소", "장소")]])
        self.y += 14
        phone = self.v.get("연락처 표시") == "표시"
        ws = [36, 120, 90, 110, 119.28] if phone else [36, 160, 110, 169.28]

        def tall(vals, h):
            return max([h] + [self.cell_h(v, w, 10, 3, 0) for v, w in zip(vals, ws)])

        def row(vals, h, head=False):
            x, h = M, tall(vals, h)
            for v, w in zip(vals, ws):
                self.rect(x, self.y, x + w, self.y + h, GRAY if head else None)
                self.cell(x, self.y, x + w, self.y + h, v, 10, head, "center", 3)
                x += w
            self.y += h
        head = [self.w(s) for s in ("번호", "소속", "성명", "연락처", "서명") if phone or s != "연락처"]
        row(head, 26, True)
        for i in range(max(20, len(who))):
            p = (who[i] if i < len(who) else []) + ["", "", ""]
            vals = (str(i + 1), p[1], p[0], p[2], "") if phone else (str(i + 1), p[1], p[0], "")
            if self.room(tall(vals, 25.5)):
                row(head, 26, True)
            row(vals, 25.5)

    # ---------- Courts, churches, schools ----------
    def numbers(self):
        """Page numbers at the bottom when there are several pages."""
        last = self.page
        for n in range(len(self.doc) if len(self.doc) > 1 else 0):
            self.page, s = self.doc[n], f"- {n + 1} -"
            self.put((self.W - self.width(s, 10)) / 2, self.H - (60 if self.court else 44), s, 10)
        self.page = last

    def b_who(self, role, name, more=(), bold=True):
        """One party of a lawsuit: the role, the name and the lines under it. more is [(name printed in front, field)]."""
        x = self.after([self.w("피신청인"), self.w(role)], 76, 12, True)
        rows = [(self.w(lb), self.t(k)) for lb, k in more if self.t(k).strip() or self.v.get("_빈 양식")]
        at = max([0] + [self.width(lb, 12) + 12 for lb, _ in rows])
        self.room(24 * min(2, 1 + len(rows)))
        self.put(M, self.y, self.w(role), 12, True)
        for r in self.rows(self.t(name), self.W - 2 * M - x, 12, bold):
            self.put(M + x, self.y, r, 12, bold)
            self.y += 21
        for lb, v in rows:
            for i, r in enumerate(self.rows(v, self.W - 2 * M - x - at, 12)):
                self.room(21)
                if not i:
                    self.put(M + x, self.y, lb, 12)
                self.put(M + x + at, self.y, r, 12)
                self.y += 21
        self.y += 8

    def b_part(self, title, key, listed=False):
        """Part of a court paper with its title in the middle. With listed, every line gets a number."""
        s, blank = self.t(key).strip("\n"), self.v.get("_빈 양식")
        if not s.strip() and not blank:
            return
        if not blank and s.strip() == "위 입증방법 각 1통" and "입증방법" in self.v and not self.v["입증방법"].strip():  # Nothing above that it could refer to
            return
        title = self.w(title)
        self.y += 18
        self.room(90)
        self.center("  ".join(title) if len(title) <= 5 and " " not in title else title, 14, True, 1.6)
        self.y += 8
        if not s.strip():
            self.y += 60 if listed else 130
            return
        if listed:
            ls = [x.strip() for x in s.split("\n") if x.strip()]
            s = "\n".join(x if _MARK.match(x) else f"{i}. {x}" for i, x in enumerate(ls, 1))
        self.flow(s, 12, 2)

    def b_prose(self, key):
        """Body of a court paper."""
        self.flow(self.t(key), 12, 2)

    def b_newsletter(self):
        """Letter from a school to parents. The date and issuer go to the bottom, above the reply slip if there is one."""
        self.center(self.t("학교명"), 14, True, 1.6)
        self.center("  ".join(self.w("가정통신문")), 25, True, 1.5)
        self.y += 6
        self.line(M, self.y, self.W - M, self.y, 1.4)
        self.y += 7
        left, right = self.t("문서번호"), self.t("문의: {담당자}") if self.t("담당자") else ""
        if left or right:
            size = self.within(f"{left}    {right}", 10, self.W - 2 * M)
            self.put(M, self.y, left, size)
            self.put(self.W - M - self.width(right, size), self.y, right, size)
            self.y += 20
            self.line(M, self.y, self.W - M, self.y, .6)
        self.y += 22
        self.center(self.t("제목"), 16, True, 1.5)
        self.y += 14
        self.flow(self.t("내용"), 11.5, 1.85)
        who = self.t("발행인")
        h = 24 + (26 * len(self.rows(who, self.W - 2 * M, 15, True)) if who else 0)
        reply = self.reply_h() + 16 if self.on("회신 내용") else 6
        self.y += 24 * self.k
        self.room(h)
        self.sig = self.page.number, self.y
        self.y = max(self.y, self.low - h - reply)
        self.center(self.t("발행일"), 12.5, False, 1.9)
        at = self.W / 2 + self.width(who, 15, True) / 2
        self.put_stamp(min(at + 4, self.W - 60), self.y + 11)
        self.center(who, 15, True, 1.7) if who else None

    def b_cut(self):
        """Line to cut along."""
        s = self.w("절취선")
        w, y = self.width(s, 8.5), self.y + 7
        for a, b in ((M, (self.W - w) / 2 - 8), ((self.W + w) / 2 + 8, self.W - M)):
            self.page.draw_line((a, y), (b, y), width=.7, dashes="[4 3] 0")
        self.put((self.W - w) / 2, self.y, s, 8.5)
        self.y += 20

    def reply_rows(self):
        opts = "\x1f".join("□ " + x.strip() for x in self.t("회신 항목").split(",") if x.strip())
        return self.rows(self.t("회신 내용"), self.W - 2 * M, 11), self.rows(opts, self.W - 2 * M - 40, 12) if opts else []

    def reply_h(self):
        rows, picks = self.reply_rows()
        return 20 + 34 + 18 * len(rows) + 22 * len(picks) + 104

    def b_reply(self):
        """Slip at the bottom of a letter from school that parents fill in, cut off and send back."""
        rows, picks = self.reply_rows()
        h = self.reply_h()
        self.y += 16
        self.room(h)
        self.y = max(self.y, self.low - h)
        self.b_cut()
        self.center(self.w("회신서"), 15, True, 1.6)
        self.y += 8
        for r in rows:
            self.put(M, self.y, r, 11)
            self.y += 18
        self.y += 4
        for r in picks:
            self.put(M + 20, self.y, r, 12)
            self.y += 22
        self.y += 8
        s = self.w("(      )학년  (      )반  (      )번    학생 이름                         보호자                         (서명)")
        size = self.shrink(s, 11, self.W - 2 * M, 1)
        self.center(s, size, False, 2)
        self.y += 14
        self.center(self.t("{학교명}장 귀하"), 12.5, True, 1.8)

    def b_bodies(self, key):
        """Body of a letter in larger letters."""
        self.flow(self.t(key), 13, 1.9)

    def b_facts(self, keys):
        """The filled ones of a few fields, name in front."""
        x = self.after([self.w(k) for k in keys if self.t(k)], 60, 13, True)
        for k in keys:
            if self.t(k) or self.v.get("_빈 양식"):
                self.room(26)
                self.put(M, self.y, self.w(k), 13, True)
                for r in self.rows(self.t(k), self.W - 2 * M - x, 13) if self.t(k) else [""]:
                    self.put(M + x, self.y, r, 13)
                    self.y += 25

    def b_packing(self, key):
        """Things to pack with a box in front of each."""
        got = [x.strip() for x in re.split(r"[\n,]", self.t(key)) if x.strip()]
        if got:
            self.b_head(key)
            for r in self.rows("\x1f".join("□ " + x for x in got), self.W - 2 * M, 11):
                self.room(20)
                self.put(M, self.y, r, 11)
                self.y += 20

    def b_given(self):
        """Rows the teacher fills in after giving the medicine."""
        self.room(92)
        self.put(M, self.y, self.w("투약 확인(교사 작성)"), 11, True)
        self.y += 19
        w = (self.W - 2 * M) / 4
        for n in range(3):
            for i, s in enumerate(("투약 일시", "먹인 약과 양", "투약한 사람", "서명")):
                self.rect(M + i * w, self.y, M + (i + 1) * w, self.y + 24, None if n else GRAY)
                self.cell(M + i * w, self.y, M + (i + 1) * w, self.y + 24, "" if n else self.w(s), 9.5, True, "center", 3)
            self.y += 24

    def b_photos(self, n=2, high=150):
        """Empty frames to attach photos in."""
        self.y += 8
        self.room(high)
        w = (self.W - 2 * M - 12 * (n - 1)) / n
        for i in range(n):
            x = M + i * (w + 12)
            self.rect(x, self.y, x + w, self.y + high)
            self.cell(x, self.y, x + w, self.y + high, self.w("사진 붙이는 곳"), 9.5, align="center")
        self.y += high

    def b_pieces(self):
        """Name plates, labels, tickets and other pieces of an exact size."""
        from . import pieces
        pieces.draw(self)

    def b_cards(self):
        """Copies of identity cards at their true size."""
        from . import idcard
        idcard.draw(self)

    def b_home(self, what):
        """Everyday forms with a drawing of their own, such as the calendar."""
        from . import everyday
        getattr(everyday, what)(self)

    def b_fee(self):
        """Receipt for lesson fees and its stub side by side, with the items of attached form 24 of the enforcement rule of the act on private teaching institutes."""
        w = (self.W - 2 * M - 36) / 2
        more, rest = [r for r in self.v["기타경비"] if any(r)], []
        if len(more) > 3:  # The official paper has three places. The rest are added up in the last one, so the items make the total
            rest = more[2:]
            more[2:] = [(self.w("그 밖의 경비"), f"{sum(digits(r[1]) or 0 for r in more[2:]):,}")]
        fee = digits(self.v.get("교습비")) or 0
        whole = fee + (self.sums["기타경비"] or 0)
        top = 82
        mid = self.W / 2
        self.page.draw_line((mid, top), (mid, top + 430), width=.6, dashes="[3 3] 0")
        for x, title in ((M, "교습비등 영수증 원부"), (M + w + 36, "교습비등 영수증")):
            y, one = top, w / 2
            self.rect(x, y, x + w, y + 36)
            self.cell(x, y, x + w, y + 36, self.w(title), 16, True, "center")
            y += 46

            def pair(a, b, x0, h=36, y=0):
                half = (x + w - x0) / 2
                for i, k in enumerate((a, b)):
                    self.rect(x0 + i * half, y, x0 + (i + 1) * half, y + h)
                    self.cell(x0 + i * half, y, x0 + (i + 1) * half, y + h, f"{self.w(k)}: {self.t(k)}", self.shrink(f"{self.w(k)}: {self.t(k)}", 10, half - 14, 2, 4))
            pair("일련번호", "연월(분기)", x, 32, y)
            y += 32
            self.rect(x, y, x + 46, y + 76)
            self.cell(x, y, x + 46, y + 76, self.w("납부자"), 10, True, "center", 3)
            pair("등록(신고)번호", "성명", x + 46, 38, y)
            pair("생년월일", "교습과목", x + 46, 38, y + 38)
            y += 76
            self.rect(x, y, x + 46, y + 92)
            self.cell(x, y, x + 46, y + 92, self.w("납부\n명세"), 10, True, "center", 3)
            q = (w - 46) / 4
            self.rect(x + 46, y, x + 46 + q, y + 52)
            self.cell(x + 46, y, x + 46 + q, y + 52, self.w("교습비"), 10, True, "center", 3)
            self.rect(x + 46 + q, y, x + w, y + 24)
            self.cell(x + 46 + q, y, x + w, y + 24, self.w("기타경비"), 10, True, "center", 3)
            for i in range(4):
                a = x + 46 + i * q
                name, cost = ("", f"{fee:,}" if fee else "") if not i else more[i - 1] if len(more) >= i else ("", "")
                if i:
                    self.rect(a, y + 24, a + q, y + 52)
                    self.cell(a, y + 24, a + q, y + 52, name, self.shrink(name, 9.5, q - 6, 2, 5), align="center", pad=3)
                self.rect(a, y + 52, a + q, y + 92)
                self.cell(a, y + 52, a + q, y + 92, cost, self.shrink(cost, 10.5, q - 6, 1, 5), align="center", pad=3)
            y += 92
            self.rect(x, y, x + w, y + 24, GRAY)
            self.cell(x, y, x + w, y + 24, self.t("합계 {납부 합계}원") if whole else self.w("합계"), 11, True, "center")
            y += 24
            low = y + 160
            self.rect(x, y, x + w, low)
            self.y = y + 10
            self.center(self.t("위와 같이 영수하였음을 증명합니다."), 11.5, False, 1.6, x, x + w)
            self.y += 8
            self.center(self.t("발급일"), 11, False, 1.6, x, x + w)
            tail, tw, off = self.signed_by(10)
            rs = self.rows(self.t("학원명"), w - 24, 12, True)
            who = self.t("학원설립·운영자, 교습자 또는 개인과외교습자  {대표자}")
            size = self.shrink(who, 10.5, w - 28 - tw, 2, 5.5)
            names = self.rows(who, w - 28 - tw, size)
            self.y = max(self.y + 4, low - 14 - len(names) * size * 1.4 - len(rs) * 19)
            for r in rs:
                self.put(x + 12, self.y, r, 12, True)
                self.y += 19
            for r in names:
                self.put(x + 12, self.y, r, size)
                self.y += size * 1.4
            self.put(x + w - 12 - tw + off, self.y - size * 1.4, tail, 10)
            self.put_stamp(x + w - 12 - tw / 2, self.y - size * .8, most=48)
        if rest:
            self.y = low + 16
            for r in self.rows(self.w("그 밖의 경비") + ": " + ", ".join(" ".join(x for x in r if x) for r in rest), self.W - 2 * M, 9):
                self.room(13)
                self.put(M, self.y, r, 9)
                self.y += 13

    def b_worship(self):
        """Inside of a church bulletin: the order of worship on the left half, news and duties on the right. Folded in the middle it becomes A5."""
        for k in (1.15, 1.1, 1.05, 1, .95, .9, .85, .8, .75, .7):  # Smaller letters before a second sheet
            sides = self._left(k), self._right(k)
            room = self.low - self.top
            if all(sum(h for h, _ in side) <= room for side in sides):
                break
        w = (self.W - 2 * 40 - 44) / 2
        todo = [list(s) for s in sides]
        while True:
            for x, side in zip((40, 40 + w + 44), todo):
                y = self.top
                while side and (y + side[0][0] <= self.low or y == self.top):
                    h, draw = side.pop(0)
                    draw(x, y, w)
                    y += h
            self.y = self.low
            if not any(todo):
                break
            self.new()

    def _text(self, s, size, bold=False, gap=1.6, align="left", dent=0, wide=358.9):
        """Lines of one half page as [(height, how to draw it)]."""
        def one(r, first):
            at = 0 if first else dent
            return lambda x, y, w: self.put(x + (at if align == "left" else (w - self.width(r, size, bold)) * (.5 if align == "center" else 1)), y, r, size, bold)
        return [(size * gap, one(r, not i)) for i, r in enumerate(self.rows(s, wide - dent, size, bold))]

    def _heading(self, s, k):
        def draw(x, y, w):
            self.put(x, y + 10 * k, s, 13 * k, True)
            self.line(x, y + 31 * k, x + w, y + 31 * k, .8)
        return [(38 * k, draw)]

    def _table(self, key, k):
        cols, rows = self.cols[key], [r for r in self.v[key] if any(r)]
        if not rows:
            return []
        size, unit = 10 * k, 358.9 / sum(c[1] for c in cols)

        def line(vals, head):
            h = max(self.cell_h(v, c[1] * unit, size, 4, 21 * k) for v, c in zip(vals, cols))

            def draw(x, y, w):
                for v, c in zip(vals, cols):
                    self.rect(x, y, x + c[1] * unit, y + h, GRAY if head else None, .5)
                    self.cell(x, y, x + c[1] * unit, y + h, v, size, head, "center", 4)
                    x += c[1] * unit
            return h, draw
        return [line([self.w(c[0]) for c in cols], True)] + [line(r, False) for r in rows]

    def _left(self, k):
        out = self._text("   ".join(x for x in (self.t("권호"), self.weekday(self.t("예배일"))) if x), 10 * k, align="center")
        out += [(6 * k, lambda x, y, w: None)] + self._text(self.t("예배명"), 21 * k, True, 1.5, "center")
        out += self._text("   ".join(x for x in (self.t("시간"), self.t("인도 {인도}") if self.t("인도") else "") if x), 11 * k, align="center") + [(12 * k, lambda x, y, w: self.line(x, y + 4, x + w, y + 4, 1))]
        size = 11.5 * k
        for a, b, c in self.v["예배 순서"]:
            left, mid, right = self.rows(a, 100, size, True), self.rows(b, 140, size), self.rows(c, 82, size)
            n = max(map(len, (left, mid, right)))

            def draw(x, y, w, left=left, mid=mid, right=right, n=n):
                for rs, at, al, bold in ((left, x, 0, True), (mid, x + 178, .5, False), (right, x + w, 1, False)):
                    for i, r in enumerate(rs):
                        self.put(at - self.width(r, size, bold) * al, y + 5 * k + i * size * 1.4, r, size, bold)
                self.page.draw_line((x, y + n * size * 1.4 + 9 * k), (x + w, y + n * size * 1.4 + 9 * k), width=.5, color=(.7, .7, .7), dashes="[1 3] 0")
            out.append((n * size * 1.4 + 10 * k, draw))
        return out + [(6 * k, lambda x, y, w: None)] + (self._text(self.t("순서 안내"), 9.5 * k) if self.t("순서 안내") else [])

    def _right(self, k):
        out = self._text(self.t("교회명"), 14 * k, True, 1.5, "center") + [(4 * k, lambda x, y, w: None)]
        news = [x.strip() for x in self.t("교회 소식").split("\n") if x.strip()]
        if news:
            out += self._heading(self.w("교회 소식"), k)
            for i, s in enumerate(news, 1):
                m = _MARK.match(s)
                lead = s[:m.end()] if m else f"{i}. "
                out += self._text(s if m else lead + s, 10.5 * k, gap=1.55, dent=self.width(lead, 10.5 * k)) + [(3 * k, lambda x, y, w: None)]
        for key in ("섬기는 사람들", "모임 안내"):
            rows = self._table(key, k)
            out += self._heading(self.w(key), k) + rows if rows else []
        return out + ([(8 * k, lambda x, y, w: None)] + self._text(self.t("헌금 계좌  {헌금 계좌}"), 9.5 * k) if self.t("헌금 계좌") else [])


WORDS, NUMBERS = ("글", "중"), ("금", "곱", "주", "합")  # columns written as text, columns that are summed. 합 adds the amounts of its own row
AUTO = ("곱", "율", "합")  # columns computed automatically, not typed by hand
_INSURE = {"고용보험": "고용(보험)?", "산재보험": "산재(보험)?|산업재해(보상)?(보험)?", "국민연금": "(국민)?연금(보험)?", "건강보험": "(국민)?건강(보험)?|의료보험"}


def insured(s):
    """Social insurances that apply. 'four social insurances' means all four, and it is None if any word could not be read."""
    s = re.sub(r"국민\s*건강\s*보험", "국민건강보험", str(s or ""))
    s = re.sub(r"(?<![가-힣])국민(?![가-힣])", "국민연금", s)  # 'National' listed separately with commas or spaces means the National Pension
    s, every = re.sub(r"[\s,;./·ㆍ、+&()]", "", s), "[4사]대(사회)?보험"
    if re.fullmatch(r"-*|(해당)?(사항)?없음|(모두|전부)?(미가입|미적용|제외)", s):
        return []
    got = [k for k, p in _INSURE.items() if re.search(p, s)]
    rest = re.sub("|".join([every, *_INSURE.values(), "(노인)?장기요양(보험)?", "모두|전부|전체|가입|적용|및|와|과"]), "", s)
    if not rest and (re.search(every, s) or not got and re.search("모두|전부|전체", s)):
        return list(_INSURE)
    return None if rest else got or None


def _whole(n):
    return int(n.to_integral_value(ROUND_HALF_UP))


def won(s):
    """Amount as an integer rounded to whole won. None if it cannot be read."""
    n = _amount(s)
    return None if n is None else _whole(n)


def is_total(x):
    """Whether a row adds up other rows, like a total, grand total or subtotal. Given a row, looks at its first cell that has a value."""
    if isinstance(x, (list, tuple)):
        x = next((c for c in x if str(c if c is not None else "").strip()), "")
    x = str(x if x is not None else "").strip()
    if re.fullmatch(r"총(인?원)?\s*\d+\s*[명건]|\S{2,12}\s+계", x):  # "20 people in total", "General Affairs Team total"
        return True
    bare = lambda t: re.sub(r"\d+\s*[명건]|[\W\d_]", "", t)
    if re.search(r"[(（]\s*(합\s*계|총\s*계|소\s*계|총\s*합|계)\s*[)）]\s*$", x):  # amount paid (total)
        return True
    s = bare(re.sub(r"[(（].*?[)）]", "", x)) or bare(x)  # if written only inside parentheses, like (total), look at the text inside them
    return bool(re.fullmatch(r"(.{0,12}(합계|총계|소계|누계|총합)|(지급|공제|급여|임금|수당)?액?계|(지급|공제|급여|임금|견적|청구|지출|사용)?총액"
                             r"|총(지급|공제|급여|견적|청구|지출|사용|공급|수령)?(금|가)?액?|(실|차인)(지급|공제|수령))(금?액)?|合計|(sub|grand)?total", s, re.I))


_ALL = re.compile(r"(총|전체|실|차인|월|당월)?(지급|공제|수령|급여|임금|연봉|월급|보수|견적|청구|지출|사용|공급)?(항목|내역|금액|가액|가|액|금)?")


def part_total(name, table=""):
    """For an amount that adds only some items of a table, like 'four social insurances total', the name without the total word ('four social insurances'). Empty
    string for an amount that adds the whole table, such as total payment or net pay. table is the name of the table."""
    s = re.sub(r"[(（]\s*(합\s*계|총\s*계|소\s*계|총\s*합|계)\s*[)）]\s*$", r" \1", name)  # "four social insurances (total)" is the same as "four social insurances total"
    s = re.sub(r"\s*[(（].*?[)）]\s*", "", s).strip()
    less = re.sub(r"\s*(합\s*계|총\s*계|소\s*계|누\s*계|총\s*합|계)\s*(금?액)?[\s\d명건.]*$", "", s)
    bare = lambda x: re.sub(r"[\W\d_]", "", x)
    return "" if less == s or _ALL.fullmatch(bare(less).removeprefix(bare(table))) else less


def _count(col, s):
    """Quantity or unit price. 1 jo is one set as a quantity and 1 trillion won as a unit price. Unit prices are read only when written in won. 1,000 yen or 100US$
    is not calculated as won."""
    q = quantity(s)
    if "단가" not in col[0] or not q or not q[1]:
        return q
    if q[1] == "조":
        return (n, "") if (n := _amount(s)) is not None else None
    unit = re.sub(r"[\s()（）]", "", q[1])  # 1,000 (won) is also won. Values with a condition, like "from 1,000 won" or 1,000 (VAT included), need confirmation
    return (q[0], "") if re.fullmatch(r"(원|圓|₩|￦|won|krw)?[정整]?", unit, re.I) else None


def calc_rows(rows, cols, every=False):
    """Multiply quantity by unit price to fill in the amounts, then total them. If either is empty or unreadable, leave the amount empty. With every, empty rows are
    kept too."""
    out, total, kinds = [], 0, [c[2] for c in cols]
    for r in rows:
        r = [str(x if x is not None else "").strip() for x in r] + [""] * (len(cols) - len(r))
        r = r[:len(cols)]
        nums = []
        for i, k in enumerate(kinds):
            if k == "수":
                q = _count(cols[i], r[i])
                nums.append(q and q[0])
                r[i] = plain(q[0]) + q[1] if q else r[i]
            elif k in ("금", "주") and (n := (won if k == "금" else digits)(r[i])) is not None:  # amounts are rounded to whole won
                r[i] = f"{n:,}"
        for i, k in enumerate(kinds):
            if k == "곱":
                r[i] = f"{_whole(nums[0] * nums[1]):,}" if len(nums) == 2 and None not in nums and abs(nums[0] * nums[1]) < _MOST else ""
            if k == "합":
                own = [digits(r[j]) for j, x in enumerate(kinds) if x == "금" and r[j]]
                r[i] = f"{sum(n or 0 for n in own):,}" if own else ""
            if k in NUMBERS and (k == "합" or "합" not in kinds):
                total += digits(r[i]) or 0
        if any(r) or every:
            out.append(r)
    if "율" in kinds:  # the ownership ratio is the value divided by the total number of shares
        a, b = kinds.index("주"), kinds.index("율")
        whole = all((digits(r[a]) or 0) * 100 % (total or 1) == 0 for r in out)
        for r in out:
            n = digits(r[a])
            r[b] = f"{n * 100 / total:.{0 if whole else 2}f}%" if n and total else ""
    return out, total


def _number(s):
    """A plain number such as 12,340 km or 85.5. None if there is no number to calculate with."""
    q = quantity(str(s or ""))
    return q[0] if q else None


def _calc_car(v):
    """Distance of each drive and the share driven for business."""
    whole = work = Decimal(0)
    for r in v["운행 내역"]:
        a, b = _number(r[3]), _number(r[4])
        if not r[5] and a is not None and b is not None and b >= a:
            r[5] = plain(b - a)
        whole += _number(r[5]) or 0
        work += (_number(r[6]) or 0) + (_number(r[7]) or 0)
    return {"총 주행거리": f"{plain(whole)} km" if whole else "", "업무용 사용거리": f"{plain(work)} km" if work else "",
            "업무 사용 비율": f"{work * 100 / whole:.1f}%" if whole and work <= whole else ""}


def _calc_leaves(v):
    """Leave days left, and how many of them are in the plan."""
    has, used = _number(v.get("발생 일수")), _number(v.get("사용 일수"))
    left = has - (used or 0) if has is not None else None
    plan = sum((_number(r[2]) or 0 for r in v["사용 계획"]), Decimal(0))
    return {"남은 일수": f"{plain(left)}일" if left is not None and left >= 0 else "", "계획 일수": f"{plain(plan)}일" if plan else ""}


def _calc_grades(v):
    got = [n for r in v["성적"] if (n := _number(r[1])) is not None]
    return {"총점": plain(sum(got)) if got else "", "평균": f"{sum(got) / len(got):.1f}" if got else ""}


def _calc_offering(v):
    """Amount of each kind of note, and whether the notes add up to the cash written in the table above."""
    cash, notes = sum(digits(r[2]) or 0 for r in v["헌금 내역"]), 0
    for r in v["현금 내역"]:
        a, b = won(r[0]), _number(r[1])
        if not r[2] and a is not None and b is not None:
            r[2] = f"{_whole(a * b):,}"
        notes += digits(r[2]) or 0
    return {"현금 합계": f"{cash:,}원" if cash else "", "권종 합계": f"{notes:,}원" if notes else "", "현금 차액": f"{notes - cash:,}원" if notes else ""}


def _calc_fee(v):
    n = (digits(v.get("교습비")) or 0) + sum(digits(r[1]) or 0 for r in v["기타경비"])
    return {"납부 합계": f"{n:,}" if n else ""}


def _calc_proof(v):
    """What was really paid: the fee less scholarships."""
    for r in v["납입 내역"]:
        a = digits(r[3])
        if not r[5] and a is not None:
            r[5] = f"{max(0, a - (digits(r[4]) or 0)):,}"
    n = sum(digits(r[5]) or 0 for r in v["납입 내역"])
    return {"납입 합계": f"{n:,}" if n else "", "납입 합계한글": hangul_money(n) if n else ""}


def stamp_duty(value, order=False):
    """Stamp duty for a first trial complaint. For an order for payment it is a tenth. Articles 2 and 7 of the Act on the Stamps Attached for Civil Litigation."""
    rate, more = next(x for x in ((50, 0), (45, 5000), (40, 55000), (35, 555000)) if x[0] == 35 or value < {50: 10 ** 7, 45: 10 ** 8, 40: 10 ** 9}[x[0]])
    n = Decimal(value) * rate / 10000 + more
    n = int(n / 10 if order else n)
    return max(1000, n // 100 * 100)


def _calc_suit(v):
    n = digits(v.get("소송목적의 값"))
    return {"인지액": f"{stamp_duty(n):,}" if n else ""}


def _calc_order(v):
    n = digits(v.get("청구 금액"))
    duty = digits(v.get("인지액")) or (stamp_duty(n, True) if n else 0)
    sent = digits(v.get("송달료")) or 0
    return {"인지액": f"{duty:,}" if duty else "", "독촉절차비용": f"{duty + sent:,}" if duty and sent else ""}


def refund(paid, start, end, day, whole=None, gone=None, month=None, rest=None, fault=False):
    """(refund, reason) under attached table 4 of the enforcement decree of the act on private teaching institutes. fault means the institute could not teach, which is
    counted by days. Otherwise it goes by the hours that have passed; for more than a month, month is the fee of the month in question and rest that of the later
    months. None if something needed is missing. Study rooms and lessons over the internet follow other rules."""
    if not paid or not day or not start:
        return None
    if fault:
        if not end or end < start:
            return None
        days, past = (end - start).days + 1, min(max((day - start).days, 0), (end - start).days + 1)
        return _whole(paid - Decimal(paid) * past / days), f"교습 기간 {days}일 중 {past}일 교습, 일할 계산"
    if day < start or day == start and gone == 0:
        return paid, "교습 시작 전, 납부한 교습비 전액"
    if not whole or gone is None or gone > whole:
        return None
    a, b, said = next(x for x in ((2, 3, "3분의 2"), (1, 2, "2분의 1"), (0, 1, "")) if not x[0] or gone * (3 if x[1] == 3 else 2) < whole)
    base = month or paid
    more = f", 나머지 달 교습비 {rest:,}원 전액" if month and rest else ""
    passed = f"총 교습 시간 {plain(whole)}시간 중 {plain(gone)}시간 경과"
    return min(paid, _whole(Decimal(base) * a / b) + (rest or 0 if month else 0)), passed + (f", 교습비의 {said}" if a else ", 2분의 1 경과 후로 반환 없음") + more


def _calc_refund(v):
    how, long = v.get("환불 기준") or "", v.get("교습 기간 구분") == "1개월 초과"
    none = {"환불 금액": "", "환불 금액한글": "", "계산 근거": ""}
    if how.startswith("직접"):
        return none
    month, rest = digits(v.get("해당 월 교습비")), digits(v.get("나머지 달 교습비"))
    if long and not how.startswith("학원") and not month:
        day, start = parse_date(v.get("환불 사유 발생일")), parse_date(v.get("교습 시작일"))
        if not day or not start or day >= start:
            return none
    got = refund(digits(v.get("납부 금액")), *(parse_date(v.get(k)) for k in ("교습 시작일", "교습 종료일", "환불 사유 발생일")), _number(v.get("총 교습 시간")), _number(v.get("경과 시간")),
                 month if long else None, rest if long else None, how.startswith("학원"))
    return {"환불 금액": f"{got[0]:,}", "환불 금액한글": hangul_money(got[0]) if got[0] else "영", "계산 근거": got[1]} if got else none


def _calc_household(v):
    got, paid, kinds = sum(digits(r[3]) or 0 for r in v["수입"]), 0, {}
    for r in v["지출"]:
        n = digits(r[4]) or 0
        paid += n
        if n:
            kinds[r[1] or "기타"] = kinds.get(r[1] or "기타", 0) + n
    rest = (digits(v.get("전월 이월금")) or 0) + got - paid
    return {"수입 합계": f"{got:,}원" if got else "", "지출 합계": f"{paid:,}원" if paid else "", "남은 금액": f"{rest:,}원" if got or paid else "",
            "분류별 지출": ", ".join(f"{k} {n:,}원" for k, n in sorted(kinds.items(), key=lambda x: -x[1]))}


def _calc_allowance(v):
    """What is left after every line."""
    rest = digits(v.get("처음 가진 돈")) or 0
    for r in v["내역"]:
        a, b = digits(r[2]), digits(r[3])
        rest += (a or 0) - (b or 0)
        if not r[4] and (a is not None or b is not None):
            r[4] = f"{rest:,}"
    return {"마지막 남은 돈": f"{rest:,}원" if v["내역"] else ""}


CALC = {"household": _calc_household, "allowance": _calc_allowance, "car": _calc_car, "leaves": _calc_leaves, "grades": _calc_grades, "offering": _calc_offering, "fee": _calc_fee, "proof": _calc_proof, "suit": _calc_suit, "order": _calc_order, "refund": _calc_refund}


def _filled(f, rows):
    """Whether anything was entered in the table. A table with amounts needs at least one amount."""
    at = [i for i, c in enumerate(f.cols) if c[2] in NUMBERS] or range(1, len(f.cols))
    return any(len(r) > i and r[i] for r in calc_rows(rows or [], f.cols)[0] for i in at)


def lacking(form, values):
    """Required fields that are empty."""
    empty = lambda f: not _filled(f, values.get(f.key)) if f.kind == "items" else not str(values.get(f.key) or "").strip()
    return [f.key for f in form["fields"] if f.need and (f.need is True or str(values.get(f.need) or "").strip()) and empty(f)]


# fields where the first date must not be later than the second
_ORDERLY = [("입사일", "퇴사일"), ("입사일", "발급일"), ("퇴사일", "발급일"), ("입사일", "퇴사 예정일"), ("작성일", "퇴사 예정일"), ("위촉일", "해촉일"), ("위촉일", "발급일"), ("해촉일", "발급일"), ("시작일", "종료일"), ("계약 시작일", "계약 종료일"), ("휴직 시작일", "휴직 종료일"),
            ("휴직 종료일", "복직 예정일"), ("차용일", "변제 기일"), ("계약 체결일", "해지일"), ("발주일", "납기일"), ("교습 시작일", "교습 종료일"), ("양도일", "발신일"), ("청구일", "지급 기한"), ("견적일", "유효 기한")]


_ONLY = "에는 1990-01-02처럼 생년월일만 입력하세요. 주민등록번호는 인쇄하지 않습니다."


def _only_birth(name):
    """Whether the field takes only a date of birth. 'Date of birth or registration number' also takes a corporate registration number."""
    return kind_of(name) == "birth" and "번호" not in name


def _without_number(form, values):
    """Value with the resident registration number typed into a date of birth field removed. The user is told before saving, and it is not printed even if saved as
    is."""
    v = dict(values)
    for f in form.get("fields", []):
        x = v.get(f.key)
        if f.kind == "items":
            at = {i for i, c in enumerate(f.cols) if _only_birth(c[0])}
            if x and at:
                v[f.key] = [["" if i in at and resident(c) else c for i, c in enumerate(r)] for r in x]
        elif _only_birth(f.label) and resident(x):
            v[f.key] = ""
    return v


def problems(form, values, cols=None):
    """Things to tell the user before saving. [(field, notice)] cols is the Excel column names of tables read from the roster, {(field, row, column): name}."""
    names = {f.key: f.label for f in form["fields"]}
    out = [(k, f"'{names[k]}' 항목이 비어 있습니다.") for k in lacking(form, values)]
    for f in form["fields"]:
        v, key = values.get(f.key), f.label
        if f.kind == "items":
            for n, r in enumerate(calc_rows(v or [], f.cols)[0], 1):
                for i, c in enumerate(f.cols):
                    bad = r[i] and (c[2] == "수" and _count(c, r[i]) is None or c[2] in ("금", "주") and digits(r[i]) is None)
                    at = (cols or {}).get((f.key, n, i))
                    if bad:
                        out.append((f.key, (f"'{at}' 열의 값을" if at else f"'{key}' {n}행의 {c[0]}{josa_of(c[0], '을')}") + f" 숫자로 입력하세요: {r[i]}"))
                    elif _only_birth(c[0]) and resident(r[i]):
                        out.append((f.key, (f"'{at}' 열" if at else f"'{key}' {n}행의 {c[0]}") + _ONLY))
                    elif c[2] == "곱" and not r[i] and all(_count(q, x) for x, q in zip(r, f.cols) if q[2] == "수"):
                        out.append((f.key, f"'{key}' {n}행은 금액이 너무 커서 계산할 수 없습니다. 수량과 단가를 확인하세요."))
                    elif c[2] == "수" and not r[i] and any(r):
                        out.append((f.key, (f"'{at}' 열이" if at else f"'{key}' {n}행의 {c[0]}{josa_of(c[0], '이')}") + " 비어 있어 금액을 계산하지 않았습니다."))
        elif not isinstance(v, str) or not v.strip():
            continue
        elif f.kind == "money" and (won(v) is None or won(v) < 0):
            out.append((f.key, f"'{key}'에 입력한 금액({v.strip()})을 확인하세요.\n예를 들어 150만 원은 '1,500,000'이나 '150만원'으로 입력하세요."))
        elif f.kind == "rrn" and not re.fullmatch(r"\d{6}\s*-?\s*[\d*]{7}", v.strip()):
            out.append((f.key, f"'{key}'는 000000-0000000 형식으로 입력하세요. 입력한 내용: {v.strip()}"))
        elif f.kind == "money" and form.get("mine") and digits(v) is None:  # a form made from the user's own PDF does not say whether this takes foreign currency or a unit price, so do not round
            out.append((f.key, f"'{key}'에 1원 미만의 금액이 있습니다({v.strip()}). 입력한 금액은 그대로 인쇄됩니다."))
        elif _only_birth(key) and resident(v):
            out.append((f.key, f"'{key}'{_ONLY}"))
        elif f.kind in ("date", "join", "birth") and vague_date(v):
            out.append((f.key, f"'{key}'{josa_of(key, '은')} 1990-01-02처럼 연·월·일 순서로 입력하세요. 입력한 내용: {v.strip()}"))
        elif f.kind in ("date", "join", "birth") and bad_date(v):
            out.append((f.key, f"'{key}'에 입력한 날짜는 달력에 없습니다: {v.strip()}"))
        elif f.multi and (gone := [k for k in dict.fromkeys(re.findall(r"\{([^{}]+)\}", v)) if k in names and not str(values.get(k) or "").strip()]):
            out += [(k, f"'{names[k]}' 항목을 입력하세요. 입력한 내용은 문서의 '{key}'에 표시됩니다.") for k in gone if k not in [x for x, _ in out]]
        elif f.kind == "choice" and v.strip() not in [x.strip() for x in f.hint.split(",")]:
            out.append((f.key, f"'{key}'에는 {', '.join(x for x in f.hint.split(',') if x.strip())} 중 하나를 입력하세요. 입력한 내용: {v.strip()}"))
        elif f.ok and values.get(f.ok) == "동의하지 않음":
            out.append((f.key, f"'{f.ok}'에서 '동의하지 않음'을 선택했으므로 '{key}'의 내용은 인쇄되지 않습니다."))
    for k in [r[1] for b in form["blocks"] if b[0] == "terms" for r in b[1] if r[0] == "boxes"]:
        if insured(v := str(values.get(k) or "")) is None:
            out.append((k, f"'{names[k]}'에는 {', '.join(_INSURE)} 중 해당하는 항목을 입력하세요. 네 가지가 모두 적용되면 '4대보험'으로 입력하세요. 입력한 내용: {v.strip()}"))
    for b in form.get("blanks") or ():
        x = str(values.get(b.label) or "").strip()
        if b.parts and x and not blanks.split_date(x) and not (resident(x) and b.label in dict(out)):  # a value that may be a resident registration number is not repeated in the notice
            out.append((b.label, f"'{b.label}'에 입력한 {'내용' if resident(x) else x}{josa_of('내용' if resident(x) else x, '은')} 형식에 맞지 않습니다. 2026-12-23처럼 입력하세요."))
    if "참석자 명단" in names:
        some = lambda xs: ", ".join(xs[:5]) + (f" 등 {len(xs)}건" if len(xs) > 5 else "")
        shown, tel = values.get("연락처 표시") == "표시", "연락처 표시" in names
        ps = [p + [""] * (3 - len(p)) for p in people(str(values.get("참석자 명단") or ""))]
        calls = [p[2] for p in ps if re.search(r"[\d@]", p[2])]
        if calls and not shown:
            out.append(("연락처 표시", "'참석자 명단'에 입력한 연락처가 인쇄되지 않습니다. 인쇄하려면 '연락처 표시'에서 '표시'를 선택하세요.") if tel else
                       ("참석자 명단", f"'참석자 명단'에 입력한 연락처가 인쇄되지 않습니다: {some(calls)}. {form['name']}에는 이름과 소속만 인쇄됩니다."))
        teams = [p[1] for p in ps]
        teams = [x for x in teams if _person(x) == 2 and len(x) > 2 and teams.count(x) == 1]  # a person's name inside the affiliation. Words written for two or more people are treated as an affiliation
        third = [p[2] for p in ps if p[2] and p[2] not in calls]
        lost = ([] if shown else third) + [x for p in ps for x in p[3:] if x]
        if lost or teams or third:
            out.append(("참석자 명단", "'참석자 명단'의 일부 내용이 " + (f"인쇄되지 않습니다: {some(lost)}." if lost else "지정된 열에 인쇄되지 않습니다.") + (f" 소속 열에 인쇄되는 내용: {some(teams)}." if teams else "")
                        + (f" 연락처 열에 인쇄되는 내용: {some(third)}." if third and shown else "") + f" 한 줄에 한 명씩 이름, 소속{', 연락처' if tel else ''} 순서로 입력하세요."))
    for k in [b[1] for b in form["blocks"] if b[0] == "signers"]:
        if signing(str(values.get(k) or "")) is None:
            out.append((k, f"'{names[k]}'의 서명란이 사람마다 따로 인쇄되지 않습니다. 한 줄에 한 명씩 입력하세요."))
    for a, b in _ORDERLY:
        p, q = (parse_date(values.get(x)) if x in names else None for x in (a, b))
        if p and q and p > q:
            out.append((b, f"'{names[b]}'({values[b].strip()}){josa_of(names[b], '이')} '{names[a]}'({values[a].strip()})보다 빠릅니다."))
    return out


def josa_of(s, j):
    """Korean particle that matches the final consonant of the preceding word."""
    return josa(s + "{" + j + "}")[len(s):]


def make(form, values, font="맑은 고딕", stamp=None, mm=18, quick=False, words=None, seen=None):
    """quick is for the on-screen preview. It is not used when saving. words is the edited wording, and seen receives the printed wording as {original wording: text
    put on the document}."""
    fonts.QUICK = quick
    try:
        return _make(form, _tidy(form, _without_number(form, values)), font, stamp, mm, words, seen)
    finally:
        fonts.QUICK = False


_MARK = re.compile(r"\s*(?:([-*•])|(\d{1,2}[.)]|[가-하][.)]))\s+")
_TAIL = {"gap", "to", "text", "para", "honor", "me", "ask", "given", "sign", "firm", "both", "parties", "signers", "close"}
_SIGN = ("me", "ask", "sign", "firm", "both", "parties", "signers")


def _seal_at(blocks, at):
    """Order in which the date and seal begin. In a document signed by two people, such as a contract, they sign right after the body, so it is -1."""
    j = next((i for i in range(max(at, 0), len(blocks)) if blocks[i][0] in _SIGN), None) if at >= 0 else None
    if j is None or blocks[j][0] in ("both", "parties"):
        return -9
    while j > at and (blocks[j - 1][0] in ("gap", "to") or blocks[j - 1][0] == "text" and re.fullmatch(r"\{[^{}]+\}", blocks[j - 1][1])):
        j -= 1
    return j


def _draw(form, values, font, stamp, mm, words=None, k=1, cut=None):
    kind = _Maker
    if "place" in form:  # Parts of the form were moved
        from .placing import Maker as kind
    m = kind(form, values, words, font=font, stamp=stamp, mm=mm)
    m.k, m.cut = k, cut or {}
    blocks = [b[2] if b[0] == "if" else b for b in form["blocks"] if b[0] != "if" or m.on(b[1])]
    at = len(blocks)
    while at and blocks[at - 1][0] in _TAIL:
        at -= 1
    if not any(b[0] in _SIGN for b in blocks[at:]):
        at = -1
    seal = -9 if form.get("court") else _seal_at(blocks, at)  # Court papers are signed right after the last item
    for n, b in enumerate(blocks):
        if n == at:
            m.room(m.ending(blocks[n:]))
            m.sig = m.page.number, m.y
        if n == seal:  # the seal is aligned to the very bottom of the page
            m.y = max(m.y + 20 * m.k, m.low - m.ending([x for x in blocks[n:] if x[0] != "to"]) - (24 if m.frame is not None else 14))
        if seal <= n < seal + 3 and b[0] in ("gap", "to") and all(x[0] in ("gap", "to") for x in blocks[seal:n + 1]):
            continue
        m.begin(b)
        getattr(m, "b_" + b[0])(*b[1:])
    m.begin(None)
    m.end = m.page.number
    if form.get("court") or form.get("numbered"):  # Papers of several pages that are handed in carry page numbers
        m.numbers()
    return m


def _alone(m):
    """Whether the signature block moved to the next page without any preceding content, or was split across two pages."""
    return m.sig is not None and (m.sig[0] > 0 and m.sig[1] < m.top + 28 or m.end != m.sig[0])


def _make(form, values, font, stamp, mm, words=None, seen=None):
    """Keep the signature and seal from being left alone on the next page. Tighten the spacing to fit one page, and if it still overflows, carry some preceding
    content over with the signature block."""
    if form.get("mine"):
        return fill_mine(form, values, font, stamp, mm)
    first = m = _draw(form, values, font, stamp, mm, words)
    if seen is not None:
        seen.update(first.said)
    tight = () if form.get("court") else (.94, .88, .82, .76)  # Courts set the least line spacing
    if m.end and (m.sig[1] if m.sig and m.sig[0] == m.end else m.y) - m.top < 260:  # if only a little spilled onto the last page, try reducing blank lines and spacing to fit it on the previous page
        for k in tight:
            m = _draw(form, values, font, stamp, mm, words, k)
            if m.end < first.end and not _alone(m):
                return m.finish()
        m = first
    ways = [(k, None) for k in tight] + [(1, {m.end - 1: h}) for h in (50, 90, 140, 200, 280, 380) if m.end]
    while _alone(m) and ways:
        m = _draw(form, values, font, stamp, mm, words, *ways.pop(0))
    return (first if _alone(m) else m).finish()


def sheets_told(form, values):
    """'A4 한 장에 6개, 전체 2장' for forms that print several pieces on a sheet. Empty for the rest and while the size is not usable."""
    if not form.get("piece"):
        return ""
    from . import pieces
    try:
        return pieces.told(form, clean(values))
    except EditError:
        return ""


def approval(form):
    """Cell names of the approval line the form comes with. None if the form has no approval line."""
    return next((list(b[1]) for b in form["blocks"] if b[0] == "approval"), None)


def blank_values(form, vault):
    """Blank form to print and fill in by hand. Only the company details are filled in."""
    v = {**start_values(form, vault), "_빈 양식": "1"}
    for f in form["fields"]:
        if f.kind == "date":
            v[f.key] = "20      년      월      일"
        elif f.kind == "choice" and " " in f.hint.split(","):
            v[f.key] = " "
        elif f.kind == "items" and not f.rows:
            v[f.key] = []
    return v


def _whose(form):
    """Person name or company name field that goes into the file name. Empty string if none."""
    kinds = {f.key: f.kind for f in form.get("fields", [])}
    return next((k for k in re.findall(r"\{(.+?)\}", form["file"]) if {kind_of(k), kinds.get(k)} & {"name", "company"}), "")


def file_name(form, values, tag=""):
    """tag is a word added to tell apart names that collide. It goes right after the person or company name, or at the very end if there is none or the name is
    long."""
    v = {k: x for k, x in values.items() if isinstance(x, str)}
    for k in list(v):
        d = parse_date(v[k]) if kind_of(k) == "date" or "날" in k else None
        if d:
            v[k] = d.strftime("%y%m%d")
    tidy = lambda s: re.sub(r"_+", "_", re.sub(r'[\\/:*?"<>|\r\n\t]', " ", s)).strip(" _.")
    who, tag = _whose(form), tidy(tag)[:40]
    s = tidy(re.sub(r"\{(.+?)\}", lambda m: v.get(m[1], "") + (f"_{tag}" if tag and m[1] == who else ""), form["file"]))
    if tag and (not who or len(s) > 80):  # when too long, shorten the rest, not the added word
        s = tidy(file_name(form, values)[:79 - len(tag)]) + "_" + tag
    return s[:80] or form["name"]


# ---------- Forms made from the user's own PDF ----------
MINE = "내 양식"  # tab of the forms the user registered


def _mine_dir():
    from .library import DATA
    d = DATA / "forms"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _mine_name(name):
    return re.sub(r'[\\/:*?"<>|\r\n\t.]', " ", name).strip()


def has_mine(name):
    return bool(_mine_name(name)) and (_mine_dir() / _mine_name(name) / "form.json").exists()


def same_mine(a, b):
    """Whether two form names are the same. Folder names are not case-sensitive."""
    return bool(b) and _mine_name(a).casefold() == _mine_name(b).casefold()


def save_mine(name, data, bl, over=True):
    """Save as one of the user's forms and return the name actually saved. If over is False, a form with the same name is not overwritten; a number is added
    instead."""
    from .engine import free_path, move_in
    name = _mine_name(name)
    if not name:
        raise EditError("양식 이름을 입력하세요.")
    if not bl:
        raise EditError("이 양식에 입력란이 없습니다. 입력란을 추가하세요.")
    d, new, old = _mine_dir() / name, _mine_dir() / f".new{os.getpid()}", _mine_dir() / f".old{os.getpid()}"
    try:  # write the PDF and field info to a temporary folder first, then swap folders. If the swap fails, roll back to the previously saved form
        new.mkdir(exist_ok=True)
        (new / "form.pdf").write_bytes(data)
        (new / "form.json").write_text(json.dumps([asdict(b) for b in bl], ensure_ascii=False), "utf-8")
        if not over:
            return Path(move_in(new, free_path(d))).name
        if d.exists():
            shutil.rmtree(old, ignore_errors=True)  # leftovers that could not be fully deleted earlier
            os.replace(d, old)
        try:
            os.replace(new, d)
        except OSError:
            if old.exists():
                os.replace(old, d)
            raise
        shutil.rmtree(old, ignore_errors=True)  # delete only after switching to the new form
    finally:
        shutil.rmtree(new, ignore_errors=True)
    return name


def mine():
    out = []
    for d in sorted(x for x in _mine_dir().iterdir() if not x.name.startswith(".")):
        try:
            bl = [blanks.Blank(**{**{k: v for k, v in b.items() if k in blanks.Blank.__dataclass_fields__}, "rect": tuple(b["rect"]), "parts": [tuple(p) for p in b["parts"]]})
                  for b in json.loads((d / "form.json").read_text("utf-8"))]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        fs, seen = [], set()
        for b in blanks.number(bl):  # names differing only in spacing would make roster columns indistinguishable
            if b.label not in seen:
                seen.add(b.label)
                fs.append(Field(b.label, b.kind, b.fill.strip("-") if b.fill else "{오늘}" if b.label == "날짜" else "", b.rect[3] - b.rect[1] > 45))
        who = next((f.key for f in fs if f.kind == "name" and not f.default), "")
        out.append(dict(id="mine:" + d.name, name=d.name, group=MINE, file=d.name + (f"_{{{who}}}" if who else ""),
                        fields=fs, blocks=[], mine=str(d), blanks=bl))
    return out


def delete_mine(form):
    d = Path(form["mine"])
    if d.parent == _mine_dir():
        shutil.rmtree(d)


def fill_mine(form, values, font, stamp, mm):
    """stamp is one image for every seal cell, or {cell name: (image, width)}."""
    items, data, used = [], Path(form["mine"], "form.pdf").read_bytes(), []
    for b in form["blanks"]:
        png, w = stamp.get(b.label, (None, mm)) if isinstance(stamp, dict) else (stamp, mm)
        got = blanks.items_for(b, clean(values.get(b.label)), font, png, w)
        for m in got:
            m.group = b.key
        items += got
        used += [b] if b.kind != "stamp" and (got or b.label in form.get("clear", ())) else []  # for fields taken from the roster, do not keep the value from the original even if empty
    return render(blanks.empty(data, used), items)


# ---------- Many copies from a roster ----------
# fields usually the same when making documents for many people at once. Anything not here and without a default is treated as differing per person
_SHARED = {"행사명", "과정명", "부문", "직책", "회의명", "모임명", "촬영명", "촬영일", "행사 기간", "참가 기간", "참가 내용", "봉사 기간", "봉사 시간", "봉사 내용", "사용 목적", "사용 매체", "사용 기간",
           "귀속 월", "지급일", "제출처", "용도", "근무 장소", "수습 기간", "계약 시작일", "계약 종료일", "사업의 종류", "수집 및 이용 목적", "수집 항목", "보유 및 이용 기간", "거부 시 불이익",
           "제공받는 자", "제공받는 자의 이용 목적", "제공 항목", "휴가 종류", "회의일", "시간", "장소", "요청 배경", "요청 사항", "변경 항목", "변경 전", "변경 후", "적용일", "안건",
           "시험명", "학기", "교습 과정", "학교명", "보유 기간"}


def seals(form):
    """Field with the name of the person or company that owns the seal. Without a signature block it is treated as the company seal."""
    names = {f.key for f in form["fields"] if f.kind in ("name", "company") or f.key in ("영문 성명", "영문 회사명")}
    for b in form.get("blocks") or ():
        got = ({b[-1]} | set(re.findall(r"\{(.+?)\}", b[-1])) if b[0] == "me" or b[0] == "ask" and b[-1] is not False else {x[1] for x in b[1][0][1]} if b[0] == "both" and len(b) > 1  # the seal is stamped next to the first person
               else {b[2]} if b[0] == "sign" else set())
        if got := {n for n in got & names if "대표" not in n}:
            return got
    return {f.key for f in form["fields"] if f.default == "{회사명}"}


def personal(form):
    """Fields entered separately for each person in the roster. For the rest, the value entered on screen is used in every document."""
    own = lambda f: f.each if f.each is not None else f.kind not in ("items", "choice") and not f.default and f.key not in _SHARED
    each = {f.key for f in form["fields"] if f.kind != "stamp" and own(f)}
    return [f.key for f in form["fields"] if f.key in each or f.kind == "choice" and f.need in each]  # consent needed only from people who wrote a health condition also differs per person


def _sum_row(f, name, part=False):
    """Whether this is a total row of an amount table. Totals are calculated automatically, so they are not roster fields. In tables that hold formulas, net pay is
    also a field.
    With part, check for a row adding only some items, like 'four social insurances total'. The added items may not be in the roster separately, so it is not removed
    automatically."""
    if not is_total(name) or not any(c[2] in NUMBERS for c in (f.cols[1:2] if f.each else f.cols)):
        return False
    return part == bool(part_total(name, f.label))


def _same_cell(kinds, a, b):
    """Whether two cells read as the same field hold the same value. Differences in notation only, like a date cell and 2027-01-04, or a number cell and 2,500,000,
    are the same value."""
    for read, ks in ((_born, {"birth"}), (_when, {"date", "join"}), (_amount, {"money", *NUMBERS}), (quantity, {"수"})):
        if ks & kinds and (x := read(a)) is not None and x == read(b):
            return True
    return a == b


def _number_head(form, row):
    """The 'employee number' column of the roster, used in file names when the form has no employee number field. Empty string if none."""
    return "" if any(f.key == "사번" for f in form["fields"]) else next((h for h in row if re.sub(r"\s", "", h) == "사번"), "")


def _columns(form, base, own):
    """Roster columns. [(column name, field, table row name, table column number)] Rows with the same name are told apart by a number suffix."""
    from . import examples
    out = []
    for f in form["fields"]:
        if f.key not in own:
            continue
        if f.kind != "items":
            out.append((f.label, f.key, "", 0))
            continue
        at = [i for i in range(1, len(f.cols)) if f.cols[i][2] not in ("곱", "율", "합")]
        seen, lines = {}, base.get(f.key) or [list(x) for x in f.rows]
        if f.each and [r[:1] for r in lines] == [r[:1] for r in f.rows]:  # if the rows were not changed, also include rows found only in the filled-in example
            lines = lines + [r for r in examples.get(form).get("sample", {}).get(f.key, []) if r[:1] not in [x[:1] for x in lines]]
        for r in lines:
            if r and (name := str(r[0]).strip()) and not _sum_row(f, name):
                seen[name] = n = seen.get(name, 0) + 1
                out += [(f"{f.label}: {name}" + (f" {n}번" if n > 1 else "") + (f" ({f.cols[i][0]})" if len(at) > 1 else ""), f.key, name + (f"\t{n}" if n > 1 else ""), i) for i in at]
    return out


def roster_template(form, dst, base=None, own=None):
    """Excel file for entering the roster. The second sheet holds a filled-in example. Returns the path actually saved."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from . import samples
    from .engine import write
    own = personal(form) if own is None else own
    need = {f.key for f in form["fields"] if f.need}
    show = samples.values(form)
    cols, kinds = _columns(form, base or {}, own), {f.key: f for f in form["fields"]}
    plain_text = lambda key, line, at: kinds[key].cols[at][2] in WORDS if line else not {kinds[key].kind, kind_of(key)} & {"money", "date", "join", "birth"}
    wb = Workbook()
    for ws, name in ((wb.active, "명단"), (wb.create_sheet(), "작성 예시")):
        ws.title = name
        for i, (head, key, line, at) in enumerate(cols, 1):
            c = ws.cell(1, i, head)
            c.font, c.alignment = Font(bold=True), Alignment(horizontal="center", vertical="center", wrap_text=True)
            c.fill = PatternFill("solid", fgColor="DCE8FB" if key in need else "EEF0F3")
            ws.column_dimensions[c.column_letter].width = max(16, min(30, len(head) * 1.9))
            if plain_text(key, line, at):  # take values that start with 0, such as contact or employee numbers, as text so Excel does not drop the 0
                ws.column_dimensions[c.column_letter].number_format = "@"
            if name == "작성 예시":
                v = show.get(key, "")
                ws.cell(2, i, next((r[at] for r in v if str(r[0]).strip() == line and len(r) > at), "") if isinstance(v, list) else v)
        ws.row_dimensions[1].height = 34
        ws.freeze_panes = "A2"
    ws.cell(4, 1, "'명단' 시트의 둘째 행부터 한 행에 한 명씩 입력하세요. 파란색으로 표시된 항목은 반드시 입력하세요. 이 시트는 작성 예시이므로 여기에 입력한 내용은 문서에 반영되지 않습니다.")
    return write(dst, wb.save)


def _shown(c):
    """Value of a cell. A digit-padding format like 000000 keeps the leading zeros as Excel shows them, and a percent format reads 0.05 as 5%."""
    v, form = c.value, re.sub(r'[\\"]', "", str(c.number_format or "")).split(";")[0]
    if type(v) in (int, float) and "%" in re.sub(r'"[^"]*"|\\.', "", str(c.number_format)):  # a % attached as a literal, as in 0"%", does not multiply by 100
        return plain(Decimal(f"{v * 100:.10g}")) + "%"
    if type(v) in (int, float) and v == int(v) and v >= 0 and re.fullmatch(r"0[0-]*0", form):
        s = iter(str(int(v)).zfill(form.count("0")))
        if len(str(int(v))) <= form.count("0"):
            return "".join(next(s) if x == "0" else x for x in form)
    return v


def read_roster(path):
    """[(Excel row number, {column name: value})]"""
    from datetime import datetime, time
    from openpyxl import load_workbook
    try:
        books = [load_workbook(path, data_only=x) for x in (True, False)]
        ws, raw = (b["명단"] if "명단" in b.sheetnames else b.worksheets[0] for b in books)  # do not read the filled-in example even if the sheet order is changed
    except Exception as e:
        raise EditError("명단을 열지 못했습니다. Excel에서 파일이 열리는지 확인하고 .xlsx 또는 .xlsm 형식으로 저장하세요.") from e
    rows = [[_shown(c) for c in r] for r in ws.iter_rows()]
    if len(rows) < 2:
        raise EditError("명단이 비어 있습니다. 첫 행에는 항목 이름을, 둘째 행부터는 한 행에 한 명씩 입력하세요.")
    head = [str(h if h is not None else "").strip() for h in rows[0]]
    twice = [h for h in dict.fromkeys(head) if h and sum(re.sub(r"\s", "", x) == re.sub(r"\s", "", h) for x in head) > 1]
    if twice:
        raise EditError(f"이름이 같은 열이 있습니다({', '.join(twice)}).\nExcel에서 중복된 열 이름을 수정한 뒤 파일을 다시 선택하세요.")

    for r in raw.iter_rows(min_row=2):
        for c in r:
            h = head[c.column - 1] if c.column <= len(head) else ""
            if h and c.data_type == "f" and rows[c.row - 1][c.column - 1] is None:
                raise EditError(f"Excel 파일에서 {c.row}행 '{h}' 열의 수식 결과가 저장되지 않았습니다. Excel에서 파일을 열어 저장한 뒤 다시 선택하세요.")

    def text(n, h, v):
        if isinstance(v, bool):
            return "예" if v else ""
        if isinstance(v, datetime) and (v.hour or v.minute):
            return f"{date_text(v)} {'오전' if v.hour < 12 else '오후'} {v.hour % 12 or 12}시" + (f" {v.minute}분" if v.minute else "")
        if isinstance(v, (date, datetime)):
            return date_text(v)
        if isinstance(v, time):
            return v.strftime("%H:%M")
        if isinstance(v, float):
            v = float(f"{v:.15g}")  # read only up to the digits Excel shows. A 0.000000001 left over from calculation is not treated as under 1 won
            if v.is_integer():
                return str(int(v))
        s = str(v if v is not None else "").strip()
        if re.fullmatch(r"#(N/A|REF!|VALUE!|NAME\?|DIV/0!|NUM!|NULL!)", s):
            raise EditError(f"Excel 파일의 {n}행 '{h}' 열에 오류({s})가 있습니다. 해당 셀의 오류를 고친 뒤 파일을 다시 선택하세요.")
        return s
    out = []
    for n, r in enumerate(rows[1:], 2):
        if any(v not in (None, "") for v in r):
            out.append((n, {h: text(n, h, v) for h, v in zip(head, r) if h}))
    if not out:
        raise EditError("명단이 비어 있습니다. 둘째 행부터 한 행에 한 명씩 입력하세요.")
    return out


def summary(form, values):
    """Amounts to check before making documents from the roster."""
    if any(b[0] == "pay" for b in form["blocks"]):
        a, b = (calc_rows(values.get(k) or [], next(f.cols for f in form["fields"] if f.key == k))[1] for k in ("지급 내역", "공제 내역"))
        return f"실지급액 {a - b:,}원"
    f = next((f for f in form["fields"] if f.kind == "items" and _filled(f, values.get(f.key))), None)
    if f and any(c[2] in ("금", "곱") for c in f.cols):
        n = calc_rows(values[f.key], f.cols)[1]
        return f"합계 {n + _whole(Decimal(n) / 10):,}원" if values.get("부가세") == "별도" else f"{f.label} {n:,}원"
    much = _amount if form.get("mine") else won  # show it the same way as the amount printed on the document
    f = next((f for f in form["fields"] if f.kind == "money" and much(values.get(f.key))), None)
    return f"{f.label} {plain(much(values[f.key]))}원" if f else ""


def _finder(form, base):
    """Function that finds which field a roster column name refers to."""
    flat = lambda s: re.sub(r"\s", "", s)
    known = {flat(x): (f.key, "", 0) for f in form["fields"] if f.kind not in ("items", "stamp") for x in (f.old, f.label, f.key) if x}
    known |= {flat(h): (k, line, at) for h, k, line, at in _columns(form, base, [f.key for f in form["fields"] if f.kind == "items"])}
    tables = {flat(f.label): f for f in form["fields"] if f.kind == "items"}

    def find(h):
        if flat(h) in known:
            return known[flat(h)]
        m = re.fullmatch(r"\s*(.+?)\s*:\s*(.+?)\s*(?:\((.+)\))?\s*", h)  # allowance or deduction items added directly to the roster
        f = m and tables.get(flat(m[1]))
        if not f or _sum_row(f, m[2]) or _sum_row(f, h.split(":", 1)[1]):  # amount paid (total)
            return None
        at = next((i for i, c in enumerate(f.cols) if i and flat(m[3] or "") in (flat(c[0]), *flat(c[0]).split("또는"))), None)
        return (f.key, m[2], at) if at else (f.key, m[2] + (f" ({m[3]})" if m[3] else ""), 1 if f.each else len(f.cols) - 1)  # 'Calculation method: overtime allowance' takes a formula, not an amount
    return find


def unused_columns(form, base, rows, own=None):
    """Names of columns that have values in the roster but are not used in the document."""
    own, find, number = set(personal(form) if own is None else own), _finder(form, base), _number_head(form, rows[0][1])
    return [h for h in rows[0][1] if h != number and any(r[h] for _, r in rows) and (not (got := find(h)) or got[0] not in own)]


def _without(base, own):
    """Values with the fields taken from the roster cleared. Even if left empty in the roster, they are not filled with the on-screen values."""
    return {k: ([] if isinstance(x, list) else "") if k in own else x for k, x in base.items()}


_TELL = re.compile("인쇄되지 않습니다|그대로 인쇄됩니다")  # things only to be reported while making


def common_problems(form, base, own=None, lock=False):
    """Things to fix in values that go into every document alike. [(field, notice)] Not repeated for every roster row."""
    own = set(personal(form) if own is None else own)
    v = _without(base, own)
    out, born = [(k, m) for k, m in problems(form, v) if k not in own and not _TELL.search(m)], _lock_key(form)
    return out + ([(born, _no_key(v))] if lock and born not in own and born not in dict(out) and _no_key(v) else [])


def _rounded(form, v, own):
    """Roster amounts that are rounded because they are under 1 won."""
    if form.get("mine"):  # on forms made from the user's own PDF, print exactly as entered and report it in problems
        return []
    cells = [(f.label, v.get(f.key)) for f in form["fields"] if f.kind == "money" and f.key in own]
    cells += [(r[0], x) for f in form["fields"] if f.kind == "items" and f.key in own for r in v[f.key] for c, x in zip(f.cols, r) if c[2] == "금"]
    return list(dict.fromkeys(f"{k} {won(x):,}원" for k, x in cells if digits(x) is None and won(x) is not None))


_EXTRA = {"연장": "연장|시간 ?외|초과 ?근", "야간": "야간", "휴일": "(?<!유급)(?<!주)휴일"}  # allowances whose amount depends on the hours worked


def _no_way(form, v):
    """Allowances with hours or an amount but no calculation method. Article 27-2 of the Enforcement Decree of the Labor Standards Act requires it on the pay
    statement."""
    if not any(b[0] == "pay" for b in form["blocks"]):
        return []
    paid = " ".join(r[0] for r in v.get("지급 내역") or [] if won(r[1]))
    said = " ".join(r[0] for r in v.get("계산 방법") or [] if str(r[1]).strip())
    return [k + "근로수당" for k, p in _EXTRA.items() if (re.search("[1-9]", str(v.get(k + "근로시간") or "")) or re.search(p, paid)) and not re.search(p, said)]


def row_names(plan):
    """Excel row numbers written in sequence, like row 2, row 3."""
    return ", ".join(f"{p['row']}행" for p in plan[:5]) + (" 등" if len(plan) > 5 else "")


def _tell_apart(form, plan, lock):
    """Add the employee number or affiliation to file names of rows with the same name. A file with only a title and no name first gets the person or company name.
    An employee number in the roster is never dropped.
    Date of birth is personal information, so it is used only when nothing else can tell them apart, and not when it is the open password."""
    who = [] if _whose(form) else [f for f in form["fields"] if f.kind in ("name", "company")]
    fs = who + sorted((f for f in form["fields"] if f.kind == "dept" or f.kind == "birth" and not lock), key=lambda f: f.kind == "birth")
    same = {}
    for p in plan:
        if not p["total"]:
            same.setdefault(file_name(form, p["values"]).lower(), []).append(p)
    for ps in same.values():
        if len(ps) < 2 or all(p["no"] for p in ps) and len({p["name"].lower() for p in ps}) == len(ps):  # the employee number alone tells them apart
            continue
        ways = [(f.label, [birth_key(p["values"].get(f.key)) if f.kind == "birth" else str(p["values"].get(f.key) or "").strip() for p in ps]) for f in fs]
        for what, tags in ways + [("Excel 행 번호", [f"{p['row']}행" for p in ps])]:
            names = [file_name(form, p["values"], "_".join(dict.fromkeys(x for x in (p["no"], t) if x))) for p, t in zip(ps, tags)]
            if all(tags) and len({x.lower() for x in names}) == len(ps):
                break
        for p, x in zip(ps, names):
            p["name"], p["by_row"] = x, what == "Excel 행 번호"
            p["note"].append(f"파일 이름이 겹치지 않도록 {what}{josa_of(what, '을')} 붙였습니다({row_names(ps)}).")


def _sums(f):
    """Whether this is a field of the column that says total in the table. Fields that take sentences, like title or content, can end as in 'Q3 sales total', so they
    are excluded."""
    return not f.multi and (f.kind != "text" or kind_of(f.label) != "text" or bool(re.search("번호|사번", f.label)))


def plan_many(form, base, rows, own=None, lock=False):
    """Documents to make, one per roster row. Fields in own come only from the roster, and are not filled with on-screen values even if empty.
    bad is why a PDF cannot be made, and note is what to report while making. gap is the common fields, among those in bad, that only this row needs but are empty,
    by_row marks that file names were told apart by row number. no is the employee number in the roster, always put in the file name so files stay distinct from
    other people's even when the roster is split into batches. With lock, rows that cannot get a password from the date of birth are not made."""
    own, find, out = set(personal(form) if own is None else own), _finder(form, base), []
    fs, heads = {f.key: f for f in form["fields"]}, {got: h for h in rows[0][1] if (got := find(h))}
    if not heads:
        raise EditError("Excel 파일의 첫 행에 항목 이름이 없습니다. '명단 양식 저장'을 선택해 저장한 파일에 명단을 입력하세요.")
    known, number = common_problems(form, base, own, lock), _number_head(form, rows[0][1])
    split = {b.label for b in form.get("blanks") or () if b.parts}  # fields split into year, month and day in the user's own form
    written = english_date if any("{오늘 영문}" in f.default for f in form["fields"]) else date_text  # English forms take English dates
    for n, r in rows:
        v, made, cols, note, odd, seen, twice, lines = _without(base, own), {}, {}, [], {}, {}, [], {}
        for h, x in r.items():
            got = find(h) if x else None
            if not got:
                continue
            k, line, at = got
            line = lines.setdefault((k, line.replace(" ", "")), line)  # 'overtime allowance' written with or without a space is the same item
            f, got = fs[k], (k, line, at)
            if k not in own:  # fields where the value entered on screen is used in every document
                continue
            kinds = {f.cols[at][2], kind_of(f.cols[at][0])} if line else {f.kind, kind_of(f.label)}
            if not _same_cell(kinds, seen.setdefault(got, (h, x))[1], x):  # two columns read as the same field, like 'agent name' and 'name of the person authorized'
                twice.append((k, f"'{seen[got][0]}' 열과 '{h}' 열의 값이 다릅니다. Excel에서 한 열만 남기거나 두 열에 같은 값을 입력하세요."))
            if not line:
                v[k] = x
                if written is not date_text and (d := parse_date(x)) and date_text(d) == x:  # Excel date cell
                    v[k] = written(d)
                elif "birth" in (f.kind, kind_of(f.label)) and (x.isdigit() or vague_date(x)) and not (form.get("mine") and len(x) == 6 and f.key not in split):  # the user's own form may have a field written as six digits
                    if d := _born(x):  # print the date as it was read
                        v[k] = written(d)
                        note += [f"{f.label}에 입력한 {x}{josa_of(x, '을')} {date_text(d)}로 해석했습니다."] if len(x) < 8 else []
                    else:
                        odd[k] = f"입력한 {f.label}({x}){josa_of(f.label, '을')} 확인하세요. 1990-01-02처럼 입력하세요."
                elif not form.get("mine") and (d := _digit_date(f, x)):
                    v[k] = written(d)
                    note += [f"{f.label}에 입력한 {x}{josa_of(x, '을')} {date_text(d)}로 해석했습니다."] if len(x) < 8 else []
                elif "phone" in (f.kind, kind_of(f.label)) and re.fullmatch(r"10\d{8}", x):  # mobile number typed as a number in Excel that lost its leading 0
                    v[k] = "0" + x
                    note.append(f"{f.label}에 입력한 {x}{josa_of(x, '을')} 0{x}{josa_of(x, '으로')} 해석했습니다.")
                continue
            name = line.split("\t")[0]
            if _sum_row(f, name, True) and name not in [str(q[0]).strip() for q in base.get(k) or [] if q]:  # items written in the on-screen table are put in as they are
                less = part_total(name, f.label)
                twice.append((k, f"'{h}' 열에 합산한 항목이 명단에 따로 있으면 Excel에서 이 열을 삭제하고, 없으면 열 이름을 '{f.label}: {less}'{josa_of(less, '으로')} 바꾸세요."))
            if (k, line) not in made:
                made[k, line] = [name] + [""] * (len(f.cols) - 1)
                v[k].append(made[k, line])
                cols |= {(k, len(v[k]), i): heads.get((k, line, i), f"{f.label}: {name} ({c[0]})") for i, c in enumerate(f.cols) if i}
            made[k, line][at] = x
        first = next((h for h, x in r.items() if x), "")
        total = (not (got := find(first)) or _sums(fs[got[0]])) and is_total(r.get(first)) or any(is_total(v[f.key]) for f in form["fields"] if f.key in own and f.kind in ("name", "company"))
        said = [(k, m) for k, m in problems(form, v, cols) if (k, m) not in known and not (k in odd and len(v[k]) < 8 and k not in split)]  # a date of birth with too few digits is only reported below. It cannot go into cells split into year, month and day, so block it
        bad = twice + [(k, m) for k, m in said if not _TELL.search(m)]
        note += [m for k, m in said if "그대로 인쇄됩니다" in m and k in own]
        born = _lock_key(form)
        if lock and _no_key(v) and born not in dict(known + bad):
            bad.append((born, _no_key(v)))
        if cut := _rounded(form, v, own):
            note.append(f"원 단위로 반올림했습니다: {', '.join(cut)}")
        if gone := _no_way(form, v):
            note.append(f"{', '.join(gone)}의 계산 방법을 입력하지 않았습니다.")
        note += [m for k, m in odd.items() if k not in dict(bad)]
        gap = [k for k, _ in bad if k not in own and not str(v.get(k) or "").strip()]
        bad = [("공통으로 넣을 " if k not in own and m.endswith("항목이 비어 있습니다.") else "") + m.split("\n")[0] for k, m in bad]
        no = r[number] if number else v["사번"].strip() if "사번" in own and "사번" in fs else ""
        out.append(dict(row=n, values=v, name=file_name(form, v, no), no=no, bad=["합계 행은 PDF로 만들지 않습니다."] if total else bad, note=[] if total else note, sum=summary(form, v), total=total, own=own, gap=gap, by_row=False))
    _tell_apart(form, out, lock)
    return out


_BORN = re.compile(r"((\d{4}|\d{2})\D{1,3}\d{1,2}\D{1,3}\d{1,2}|\d{8})\s*[일.]?\s*생?")


_CLOCK = re.compile(r"\s+(오전|오후|AM|PM)?\s*(\d{1,2})\s*(?::\s*(\d\d)(?::(\d\d))?|시(?:\s*(\d{1,2})\s*분)?)\s*(AM|PM)?$", re.I)


def _when(s):
    """(date, time) if the whole text is a date, or a date and a time. Without a time it is taken as 0 o'clock. Not read if the weekday or time does not match."""
    from datetime import time
    s = str(s or "").strip()
    t = _CLOCK.search(s)
    head = s[:t.start()] if t else s
    if w := re.search(r"\s*[(（]([월화수목금토일])(요일)?[)）]$", head):
        head = head[:w.start()]
    d = parse_date(head) if head.isdigit() else _day(head)  # 990302 is read as 1999, as when putting it into a document
    if not d or w and w[1] != "월화수목금토일"[d.weekday()]:
        return None
    if not t:
        return d, time()
    half, h = (t[1] or t[6] or "").upper(), int(t[2])
    try:
        return (d, time(h % 12 + 12 * (half in ("오후", "PM")) if half and h < 13 else 24 if half else h, int(t[3] or t[5] or 0), int(t[4] or 0)))
    except ValueError:
        return None


def _day(s):
    """The date, if the whole text is a single date. Also reads forms like 900102 or January 2, 1990. Not read if other text is mixed in."""
    s = str(s or "").strip()
    d = parse_date(s) if _BORN.fullmatch(s) else None
    if not d and (m := re.fullmatch(r"([A-Za-z]{3,9})\.? (\d{1,2}), ?(\d{4})", s)):
        d = next((parse_date(f"{m[3]}-{i}-{m[2]}") for i, x in enumerate(_MONTHS, 1) if x.lower().startswith(m[1].lower())), None)
    if not d and re.fullmatch(r"\d{3,6}", s):  # typed as a number in Excel, 010203 or 000102 loses its leading zeros
        s = s.zfill(6)
        d = next((d for y in (2000, 1900) if (d := parse_date(f"{y + int(s[:2])}{s[2:]}"))), None)
    return d


def _born(s):
    """Date of birth. Not read if other text is mixed in, since there is no telling which part is the date of birth."""
    s, d = str(s or "").strip(), _day(s)
    if re.fullmatch(r"\d{3,5}", s):
        s = s.zfill(6)
    if d and re.match(r"\d\d(\D|\d{4}$)", s):  # with a two-digit year, it is the latest such date up to today
        d = next((x for y in (2000, 1900) if (x := parse_date(f"{y + d.year % 100}-{d.month}-{d.day}")) and x <= date.today()), None)
    return d


def birth_key(s):
    """6-digit date of birth. Empty string if it cannot be read."""
    d = _born(s)
    return d.strftime("%y%m%d") if d else ""


def _lock_key(form):
    """Fields to read the open password from."""
    return "생년월일" if any(f.key == "생년월일" for f in form["fields"]) else "주민등록번호"


def _key_birth(v):
    """Date of birth used as the open password. If the date of birth field is missing or empty, the front part of the resident registration number field is used."""
    said, number = (str(v.get(k) or "").strip() for k in ("생년월일", "주민등록번호"))
    return said or (number[:6] if re.fullmatch(r"\d{6}\s*-?\s*[\d*]{7}", number) else number)


def _no_key(v):
    """Why the date of birth cannot be set as the open password. Empty string if it can."""
    said = _key_birth(v)
    if resident(said):  # do not write the number in the notice
        return f"'생년월일'{_ONLY}" if v.get("생년월일") else "주민등록번호를 000000-0000000 형식으로 입력하세요."
    return "" if birth_key(said) else f"입력한 생년월일({said})을 확인하세요. 1990-01-02처럼 입력하세요." if said else "암호를 설정하려면 생년월일을 입력하세요."


def make_many(form, plan, folder, font="맑은 고딕", stamp=None, mm=18, step=lambda i, n: None, words=None, lock=False):
    """Save the documents decided by plan_many as PDFs. With lock, the 6-digit date of birth is set as the open password. (files made, rows skipped)"""
    from .engine import free_path, write
    made, skip = [], []
    for i, p in enumerate(plan):
        step(i, len(plan))
        if p["bad"] or lock and _no_key(p["values"]):
            skip.append(f"{p['row']}행: " + (" ".join(p["bad"]) or _no_key(p["values"])))
            continue
        try:
            data = make({**form, "clear": p.get("own", ())}, p["values"], font, stamp, mm, words=words)
        except EditError as e:  # do not let one person stop the rest
            skip.append(f"{p['row']}행: {e}")
            continue
        if lock:
            born = birth_key(_key_birth(p["values"]))
            with opened(data) as d:
                data = d.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw=born, owner_pw=born)
        made.append(write(free_path(Path(folder) / (p["name"] + ".pdf")), data))
    return made, skip
