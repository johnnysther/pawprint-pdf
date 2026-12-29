"""Works out what a field is for from its label and suggests values to put in it."""
import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

_KINDS = [  # Entries higher up take precedence
    ("rrn", r"주민(등록)?번호|외국인등록번호"),
    ("birth", r"생년월일|(?<![발학])생일(?![시정지])"),  # Korean words for occurrence time, student journal and trainee schedule contain the word for birthday but aren't birthdays
    ("corpno", r"법인(등록)?번호"),
    ("bizno", r"사업자(등록)?번호|등록번호"),
    ("stamp", r"\(인\)|\(서명|\(날인|서명란|날인란|^서명$|^날인$"),
    ("join", r"입사일"),
    ("date", r"날짜|일자|일시|(작성|발급|신청|계약|제출|발행|접수|납부|지급|퇴사|해촉|시작|종료|만료|기준|발생)일(?!수|정)|date"),
    ("email", r"이메일|전자우편|e-?mail"),
    ("fax", r"팩스|fax"),
    ("phone", r"전화|연락처|휴대폰|핸드폰|휴대전화|h\.?p|tel|mobile"),
    ("address", r"주소|소재지|거주지|address"),
    ("bank", r"은행|계좌|예금주"),
    ("money", r"금액|합계|대금|보증금|일금|공급가|세액|총액|단가|모집가|분양가|가격|[가-힣]{2}액$"),
    ("dept", r"부서|소속"),
    ("title", r"직위|직급|직책|직함"),
    ("company", r"회사|상호|법인명|업체명|기관명|단체명|근무처|교회명|거래처"),
    ("name", r"성명|이름|신청인|위임자|위임인|대표자|담당자|작성자|수령인|확인인|받는(분|사람)|보내는(분|사람)|참석자|계약자|name"),
]
_KINDS = [(k, re.compile(p, re.I)) for k, p in _KINDS]
DATE_STYLES = ["{y}년 {m}월 {d}일", "{y}. {m}. {d}.", "{y}-{m:02d}-{d:02d}", "{y}.{m:02d}.{d:02d}", "{yy:02d}. {m}. {d}."]


@dataclass
class Choice:
    text: str
    note: str = ""
    who: dict = None  # When suggesting a name, that person's details. Used to tell apart people with the same name


def kind_of(label):
    s = re.sub(r"[\s:：*·]", "", label)
    return next((k for k, rx in _KINDS if rx.search(s)), "text")


def date_text(d, style=DATE_STYLES[0]):
    return style.format(y=d.year, m=d.month, d=d.day, yy=d.year % 100)


_BACK = re.compile(r"(?<!\d)\d{1,2}\s?[./-]\s?\d{1,2}\s?[./-]\s?\d{4}(?!\d)")  # A date with the year at the end, like 01/02/1990


def parse_date(s):
    """The first date that appears in the text. It never cuts a number in the middle, so 01/02/1990 isn't read as 01/02/19, nor 10/11/2026 9:30 as September 30, 2026.
    When only digits are written, 20240301 and 240301 are read."""
    m = re.search(r"(?<!\d)(?<!\d[./-]\d[./-])(?<!\d[./-]\d\d[./-])(\d{4}|\d{2})[^\d:]{1,3}(\d{1,2})[^\d:]{1,3}(\d{1,2})(?!\d)", s or "") or re.fullmatch(r"\s*(\d{4}|\d{2})(\d{2})(\d{2})\s*", s or "")
    back = _BACK.search(s or "")
    if not m or back and back.start() < m.start() < back.end():  # Don't read the year and time in 31. 12. 2026 9:30 as a date
        return None
    y = int(m[1])
    try:
        return date(y if y > 99 else 2000 + y if y < 50 else 1900 + y, int(m[2]), int(m[3]))
    except ValueError:
        return None


def period(a, b):
    """Length of service between two dates. The last day counts as a day too."""
    a, b = parse_date(a), parse_date(b)
    if not a or not b or b < a:
        return ""
    b = min(b, date.max - timedelta(1)) + timedelta(1)
    n = (b.year - a.year) * 12 + b.month - a.month - (b.day < a.day)
    if n < 1:
        return f"{(b - a).days}일"
    return " ".join(x for x in (f"{n // 12}년" if n // 12 else "", f"{n % 12}개월" if n % 12 else "") if x)


def bad_date(s):
    """Whether it looks like a date but isn't on the calendar, like February 30."""
    s = str(s or "")
    return parse_date(s) is None and bool(re.search(r"(?<!\d)(\d{4}|\d{2})\s?[년./-]\s?\d{1,2}\s?[월./-]\s?\d{1,2}(?!\d)", s) or re.fullmatch(r"\s*(\d{6}|\d{8})\s*", s))


def vague_date(s):
    """Whether the year is at the end, like 01/02/1990, so month and day can't be told apart. A number short of digits, like 10203 that lost its leading 0 in Excel,
    can't be read as a date either."""
    s = str(s or "")
    return parse_date(s) is None and bool(_BACK.search(s) or re.fullmatch(r"\s*(\d{5}|\d{7})\s*", s))


def _spaced(s):
    """Whether it is a resident registration number with both halves written spaced out, like 9 0 0 1 0 2 - 1 2 3 4 5 6 7 or 90 01 02 - 1 234 567. Two dates side by side
    don't count."""
    if re.fullmatch(r"\s*\d\d\s*[./]\s*(0[1-9]|1[0-2])\s*[./]\s*(0[1-9]|[12]\d|3[01])\s*[.]?\s*[-_ㅡ\u2010-\u2015\u2212\uff0d]\s*(\d\s*)([\d*]\s*){6}", s):  # 90.01.02-1 234 567
        return True
    if re.search(r"[^\d*\s_ㅡ\u2010-\u2015\u2212\uff0d-]|(19|20)\d\d\s*-\s*\d{1,2}\s*-\s*\d", s):
        return False
    return bool(re.fullmatch(r"\d{2}(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])[\d*]{7}", re.sub(r"[^\d*]", "", s)))


def resident(s):
    """Whether a resident registration number was entered as the birth date. Also finds ones that lost a leading 0 by being typed as numbers in Excel, ones with the back
    half masked with * or spaced out, and ones using a Korean dash-like letter or _ instead of a hyphen."""
    return _spaced(str(s or "")) or bool(re.search(r"\d[\W_ㅡ]{1,4}[\d*]{7}(?![\d*])|[\d*]{9}|(?<!\d)\d{6}[^\d*]{0,4}[\d*]([\s_ㅡ\u2010-\u2015\u2212\uff0d-]*[\d*]){6}(?![\d*])", str(s or "")))


def number_birth(s):
    """Birth date derived from the first 6 digits and the gender digit of a resident registration number. If a date is written along with it, that date is read. None if
    unknown."""
    m = re.fullmatch(r"(\d\d)(\d{4})([\d*])[\d*]{6}", re.sub(r"[^\d*]", "", str(s or "")).zfill(13))
    if not m:
        return parse_date(str(s))
    ages = (2000, 1900) if m[3] == "*" else (1800,) if int(m[3]) in (9, 0) else (1900,) if int(m[3]) in (1, 2, 5, 6) else (2000,)
    return next((d for y in ages if (d := parse_date(f"{y + int(m[1])}{m[2]}")) and d <= date.today()), None)


_NUM = dict(zip("영일이삼사오육칠팔구", range(10))) | {"공": 0, "두": 2, "세": 3}
_UNIT, _BIG = {"십": 10, "백": 100, "천": 1000}, {"만": 10 ** 4, "억": 10 ** 8, "조": 10 ** 12}


# Hanja used in amounts. The first set is what we write; when reading, the other variants in the second are recognized too
_HANJA = {"일": "壹一壱", "이": "貳二弐贰", "삼": "參三叁参", "사": "四肆", "오": "五伍", "육": "六陸", "칠": "七柒漆", "팔": "八捌", "구": "九玖",
          "십": "拾十", "백": "百佰", "천": "千仟", "만": "萬万", "억": "億亿", "조": "兆"}
_READ = str.maketrans({h: k for k, hs in _HANJA.items() for h in hs} | {"金": "금", "整": "정", "圓": "원", "圆": "원", "元": "원"})


_ABROAD = re.compile(r"[가-힣]*(달러|달라)|(미국?)?불|엔화?|유로화?|위안화?|파운드화?|프랑|바트|루피아?|링깃|페소|베트남동|[$＄€¥￥£]|dollars?|euros?|yen|USD|JPY|EUR|CNY|RMB|GBP|HKD|SGD|AUD|CAD|NZD|CHF|VND|THB|PHP|IDR|MYR|TWD|INR", re.I)  # Currencies other than won
_MOST = 10 ** 16  # Anything larger than this is treated as a typing mistake


def _amount(s):
    """Converts 150man-won, 1eok 5cheonman won, ilgeum ilbaek-osipman-won-jeong, the formal Hanja form and 1,500,000 into a number. None if unknown."""
    s = str(s or "").translate(_READ)
    exact = re.search(r"원\s*정", s) or "원" in s and s.lstrip().startswith("일금")
    s = re.sub(r"[\s,₩￦]|일금|^금|원정|원$|정$", "", s)
    minus, s = s.startswith(("-", "−")), s.lstrip("-−")
    if not s or not re.fullmatch(r"(\d++(\.\d++)?+|[영공일이삼사오육칠팔구십백천만억조])+", s):  # 1.200.000 and 2026.12.23 are not amounts
        return None
    # 1eok-5cheon is short for 150 million won and 3man-5 for 35,000 won, but read literally they give 100,005,000 won and 30,005 won. Only the Korean amounts this program prints, like ireok-ocheon-won-jeong, are read literally
    if (re.search(r"\d", s) or not exact) and re.search(r"억[^만]+$|조[^만억]+$|[만천백][1-9일이삼사오육칠팔구]$", s):
        return None
    total, part, num, last, said = Decimal(0), Decimal(0), None, 10 ** 16, False
    for t in re.findall(r"\d+(?:\.\d+)?|.", s):
        if t[0].isdigit() or t in _NUM:
            if num is not None:  # Numbers in succession have no single reading
                return None
            num, said = Decimal(t) if t[0].isdigit() else Decimal(_NUM[t]), True
        elif t in _UNIT:
            part, num, said = part + (1 if num is None else num) * _UNIT[t], None, True
        else:
            if _BIG[t] >= last:
                return None
            part, last = part + (num or 0), _BIG[t]
            total, part, num, said = total + (part if said else 1) * _BIG[t], Decimal(0), None, False  # "man-won" alone is 10,000 won, and "0 man-won" is 0 won
    total += part + (num or 0)
    return None if total >= _MOST else -total if minus else total


def digits(s):
    """The amount as an integer in won. None if it can't be read or a fraction of a won remains."""
    n = _amount(s)
    return int(n) if n is not None and n == n.to_integral_value() else None


def quantity(s):
    """Quantity and unit price. Reads (number, trailing unit) such as 1.5, 10,000 won, 2 nights, 1 set. None if it can't be read."""
    s = str(s or "").strip()
    m = re.fullmatch(r"([-−]?\d[\d,]*(?:\.\d+)?)\s*([^\d\s.,/~x×*+-]{0,6})", s)
    if m and (re.search(r"[%％]|퍼센트|프로$", m[2]) or _ABROAD.fullmatch(m[2])):  # Don't compute 30% as 30 items or 100 dollars as 100 won
        return None
    if m and (m[2] == "조" or not set(m[2]) & set("십백천만억조")):  # In a quantity, the unit "jo" means one set. As an amount it would be written as 1 jo won (a trillion)
        n = Decimal(m[1].replace(",", "").replace("−", "-"))
        return None if abs(n) >= _MOST else (n, "" if m[2] == "원" else m[2])
    n = _amount(s)
    return None if n is None else (n, "")


def plain(n):
    """1500.50 to 1,500.5."""
    s = f"{n:,f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def hangul_money(n):
    """1234000 -> ilbaek-isipsamman-sacheon"""
    if not n:
        return "영"
    if n < 0:
        return "마이너스 " + hangul_money(-n)
    if n >= 10 ** 20:  # Numbers beyond gyeong (10^16 units) aren't spelled out; write them as digits
        return f"{n:,}"
    num, unit, big = "일이삼사오육칠팔구", ["", "십", "백", "천"], ["", "만", "억", "조", "경"]
    out, k = "", 0
    while n:
        n, part = divmod(n, 10000)
        s = ""
        for i, c in enumerate(reversed(str(part)) if part else ""):
            if c != "0":
                s = num[int(c) - 1] + unit[i] + s
        if s:
            out = s + big[k] + out
        k += 1
    return out


def hanja_money(n):
    """1500000 -> 壹百五拾萬"""
    return "".join(_HANJA[c][0] if c in _HANJA else c for c in hangul_money(n)) if n else "零"


def suggest(label, kind, vault, typed="", person=None, today=None):
    """Suggestion list. Chosen from saved company and person details first, then previously used values."""
    today = today or date.today()
    org, people, out = vault.org(), vault.get("people", []), []

    def add(v, note="", who=None):
        v = str(v or "").strip()
        if v and not any(c.text == v and (who is None or c.who is who) for c in out):
            out[:] = [c for c in out if c.text != v or c.who or not who]  # For the same name, keep the entry that says who it is
            out.append(Choice(v, note, who))
    past = vault.get("history", {}).get(label, []) if vault.get("keep", True) else []
    if kind == "date":
        st = vault.get("date_style") or DATE_STYLES[0]
        for s in [st] + [x for x in DATE_STYLES[:3] if x != st]:
            add(date_text(today, s), "오늘")
        end = (today.replace(day=1) + timedelta(32)).replace(day=1) - timedelta(1)
        add(date_text(today + timedelta(1), st), "내일")
        add(date_text(end, st), "이번 달 말일")
        for v in past[:3]:
            add(v, "이전 입력")
        return _narrow(out, typed)
    if kind == "rrn":
        return []
    keys = {"name": "성명", "birth": "생년월일", "address": "주소", "phone": "연락처", "dept": "소속", "title": "직위",
            "join": "입사일", "email": "이메일"}
    if person and kind in keys and kind != "name":
        add(person.get(keys[kind]), person.get("성명", ""))
    flat = re.sub(r"\s", "", label)
    if kind == "name" and "대표" in flat:
        add(org.get("대표자"), org.get("회사명", ""))
    for v in past[:5]:
        add(v, "이전 입력")
    ok = {"company": "회사명", "bizno": "사업자번호", "corpno": "법인번호", "address": "주소", "phone": "전화", "fax": "팩스",
          "email": "이메일", "bank": "계좌"}.get(kind)
    for o in ([org] if org else []) + [o for o in vault.get("orgs", []) if o is not org]:
        if ok:
            add(o.get(ok), o.get("회사명", ""))
        if kind == "name":
            add(o.get("대표자"), o.get("회사명", ""))
    if kind in ("name", "dept", "title"):
        for p in people:
            if kind == "name":
                add(p.get("성명"), p.get("소속") or p.get("생년월일") or p.get("연락처") or "", p)
            else:
                add(p.get(keys[kind]))
    if kind == "money" and (digits(typed) or 0) > 0:
        n = digits(typed)
        out[:0] = [Choice(f"{n:,}"), Choice(f"일금 {hangul_money(n)}원정"), Choice(f"一金 {hanja_money(n)}원整"), Choice(f"{n + (n + 5) // 10:,}", "부가가치세 포함")]
        return out[:6]
    return _narrow(out, typed)


def _narrow(out, typed):
    t = re.sub(r"\s", "", typed).lower()
    if t:
        hit = [c for c in out if t in re.sub(r"\s", "", c.text).lower() and c.text != typed]
        return hit[:6]
    return out[:6]
