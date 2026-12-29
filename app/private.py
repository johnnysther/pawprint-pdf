"""Rules for finding passport numbers, driver's license numbers and addresses among personal information. Called when searching for personal information."""
import itertools
import re
from functools import lru_cache

KINDS = "주민번호", "여권번호", "운전면허번호", "카드번호", "전화번호", "계좌번호", "이메일", "이메일 조각", "주소"
QUIET = {"법인등록번호", "이메일 조각", "주소"}  # Kinds not selected at first because they are not personal information or are easily misdetected

_D, _S = r"\s*[-‐-―−~]\s*", r"(?:\s*[-‐-―−~.]\s*|\s+)"
_AREA = "서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충북|충남|전북|전남|경북|경남|제주"
_CODE = r"(?:1[1-9]|2[0-8])"
RULES = {
    "여권번호": [
        (re.compile(r"(?<![A-Z0-9<])([A-Z0-9<]{9}\d[A-Z<]{3}\d{7}[MFX<]\d{7}[0-9A-Z<]{14}[0-9<]\d)(?![0-9A-Z<])"), False),  # Machine-readable line at the bottom of the photo page
        (re.compile(r"(?<![A-Za-z0-9-])(M(?!(?:19|20)\d\d(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]))\d{8}|[MSRODG]\d{3}[A-Z]\d{4})(?![A-Za-z0-9-])"), False),
        (re.compile(r"(?<![A-Za-z0-9])([A-Z]{1,2}\s?-?\s?\d{7,8}|[A-Z]\s?\d{3}\s?[A-Z]\s?\d{4}|\d{9})(?![A-Za-z0-9])", re.I), True)],  # Old and foreign passports look like other numbers, so they are found only when a name is present
    "운전면허번호": [
        (re.compile(rf"(?<![\d-])({_CODE}{_D}\d\d{_D}\d{{6}}{_D}\d\d)(?!\d|-\d)"), False),
        (re.compile(rf"(?<![가-힣])((?:{_AREA})\s*(?:{_D})?(?:\d\d{_D}\d{{6}}{_D}\d\d|\d\d\s\d{{6}}\s\d\d))(?!\d|-\d)"), False),
        (re.compile(rf"(?<![\d-])((?:{_CODE}{_S}?)?\d\d{_S}?\d{{6}}{_S}?\d\d)(?!\d|-\d)"), True)]}
NEAR = {"여권번호": re.compile("여권|passport", re.I), "운전면허번호": re.compile("면허|licen[sc]e", re.I)}
_OTHER = re.compile("계좌|은행|농협|축협|신협|수협|뱅크|금고|우체국|입금|송금|이체")


def _above(lines, r):
    """Short text above rectangle r. Looks at the item name written at the top of a table."""
    return [t for _, t, q in lines if q.y1 <= r.y0 + 2 and q.x0 < r.x1 and r.x0 < q.x1 and len(t) < 25]


def numbers(kind, s, box, beside, lines):
    """[(start, end)] of numbers of kind in text s. box(start, end) is the rectangle of those characters, beside(rectangle) is the text at the same height."""
    out = []
    for rx, need in RULES[kind]:
        for m in rx.finditer(s):
            a, b = m.span(1)
            if any(a < y and x < b for x, y in out):
                continue
            r = box(a, b)
            row = beside(r)
            named = NEAR[kind].search(row) or need and any(NEAR[kind].search(t) for t in _above(lines, r))
            if need and not named or kind == "운전면허번호" and not named and _OTHER.search(row):
                continue
            if need and kind == "여권번호" and m[1].isdigit() and not re.search(r"(?:여권|passport)[^\d]{0,12}$", s[:a], re.I):  # A digits-only foreign passport number only when it comes right after the name
                continue
            out.append((a, b))
    return sorted(out)


# ---------- Addresses ----------
_CITIES = """종로 중 용산 성동 광진 동대문 중랑 성북 강북 도봉 노원 은평 서대문 마포 양천 강서 구로 금천 영등포 동작 관악 서초 강남 송파 강동 서 동 영도 부산진 동래 남 북 해운대 사하 금정 연제 수영 사상 수성 달서
미추홀 연수 남동 부평 계양 광산 유성 대덕 제물포 영종 검단 장안 권선 팔달 영통 수정 중원 분당 만안 동안 원미 소사 오정 상록 단원 덕양 일산동 일산서 처인 기흥 수지 상당 서원 흥덕 청원 동남 서북 완산 덕진 의창 성산 마산합포 마산회원 진해"""
_TOWNS = """수원 성남 의정부 안양 부천 광명 평택 동두천 안산 고양 과천 구리 남양주 오산 시흥 군포 의왕 하남 용인 파주 이천 안성 김포 화성 광주 양주 포천 여주 춘천 원주 강릉 동해 태백 속초 삼척 청주 충주 제천 천안 공주 보령 아산 서산 논산 계룡 당진
전주 군산 익산 정읍 남원 김제 목포 여수 순천 나주 광양 포항 경주 김천 안동 구미 영주 영천 상주 문경 경산 창원 진주 통영 사천 김해 밀양 거제 양산 제주 서귀포"""
_COUNTIES = """기장 달성 군위 강화 옹진 울주 연천 가평 양평 홍천 횡성 영월 평창 정선 철원 화천 양구 인제 고성 양양 보은 옥천 영동 증평 진천 괴산 음성 단양 금산 부여 서천 청양 홍성 예산 태안 완주 진안 무주 장수 임실 순창 고창 부안
담양 곡성 구례 고흥 보성 화순 장흥 강진 해남 영암 무안 함평 영광 장성 완도 진도 신안 의성 청송 영양 영덕 청도 고령 성주 칠곡 예천 봉화 울진 울릉 의령 함안 창녕 남해 하동 산청 함양 거창 합천"""
_NOT_ROAD = re.compile("(?:^(?:도로|대로|바로|서로|새로|주로|별로|따로|기로|회로|경로|진로|선로|통로)|으로|별로|별도로|그대로|이대로|제대로|절대로|실제로|추가로|최대로|최소로|결과로|상태로|차례로|번호로|순서로|수시로|임의로|단위로|종류로|날짜로)$")
_NOT_TOWN = set("활동 운동 행동 노동 자동 변동 공동 아동 협동 작동 수동 능동 진동 파동 연동 감동 출동 부동 유동 합동 가동 관리 처리 정리 거리 수리 분리 우리 권리 논리 심리 대리 금리 승리 유리 의리 원리".split())
_UNIT = r"(?!\d|[.,]\d|\s*(?:년|월|일(?![가-힣])|시(?:간)?(?![가-힣])|분|초|원|만|천|억|명|개|건|회|차|%|퍼센트|km|m(?![a-z])|㎡|㎞|평|세|배|점|위|(?<=\D\d)가(?![가-힣])|번(?!지)|호선|차로|차선|여\s?[가-힣]))"
_END = r"(?![가-힣])|(?=에|으로|로|입니|이|가|은|는|을|를|와|과|의|까지|부터|도|만|앞|옆|내|인|임|라|및|소재|거주)"  # It is the end of the address even if a particle follows
_LABEL = re.compile(r"주소|소재지|거주지|사는\s*곳|본적|등록기준지|배송지|수령지|address", re.I)


@lru_cache(1)
def _address():
    """(address with an administrative district, text to treat as an address only when labeled as one, administrative district names)"""
    words = lambda s, tail: "|".join(sorted((w + tail for w in s.split()), key=len, reverse=True))
    full = r"서울특별시|서울시|(?:부산|대구|인천|광주|대전|울산)(?:광역시|시)|세종(?:특별자치시|시)|경기도|강원(?:특별자치도|도)|충청[북남]도|전(?:북특별자치도|라[북남]도)|경상[북남]도|제주(?:특별자치도|도)|전남광주통합특별시"
    short = r"서울|부산|대구|인천|광주|대전|울산|세종|충북|충남|전북|전남|경북|경남|제주|강원|경기"
    town = rf"(?:(?:{words(_TOWNS, '시')})(?:\s*(?:{words(_CITIES, '구')}))?|(?:{words(_CITIES, '구')})|(?:{words(_COUNTIES, '군')}))"
    post = r"(?:(?<!\d)[(\[]?\s?(?:우\s?\)?\s?)?\d{5}\s?[)\]]?\s*,?\s*)?"
    place = rf"(?:(?:{full}|{short})\s*{town}|(?:{full})|(?:서울|부산|대구|인천|광주|대전|울산|세종|제주)(?=\s)|{town})"
    num = rf"(?:지하\s?)?[1-9]\d{{0,4}}(?:\s?-\s?\d{{1,4}})?{_UNIT}"  # No building number starts with 0. 'Gubongil 010-1234' is a name and a phone number
    branch = r"(?:\s?\d{1,4}(?:번)?[가-힣]?길)?"
    road = rf"(?P<road>[가-힣][가-힣0-9\xb7.]{{0,11}}?(?:로|길)){branch}\s*{num}(?:\s?번지)?"
    dong = rf"(?:[가-힣]{{1,5}}\d{{0,2}}(?:[\xb7,.]\d)?동|[가-힣]{{1,5}}\d{{0,2}}\s?\d가)"
    under = r"[가-힣]{1,5}\d?(?:읍|면)"
    ri = r"[가-힣]{1,5}\d{0,2}리"
    lot = rf"(?:산\s?)?[1-9]\d{{0,3}}(?:\s?-\s?\d{{1,4}})?(?:\s?번지)?{_UNIT}"
    flat = r"(?:[가-힣A-Za-z0-9]{2,15}\s*)?(?:제?\s?[A-Za-z0-9]{1,5}동\s*)?(?:제?\s?\d{1,3}층\s*)?제?\s?\d{1,5}호(?!선|기|차|봉)"
    old = rf"(?:{under}\s*{ri}\s*{lot}|(?P<town>{dong})\s*(?:{lot}|{flat})|{under}\s*{lot})"
    old_named = old.replace(rf"|{under}\s*{lot})", ")")  # Many words end in 'myeon' (township), as in 'salpyeobomyeon 4'
    # Trailing building name, block, floor, unit and the neighborhood name in parentheses
    build = r"(?:빌딩|타워|아파트|오피스텔|빌라|맨션|주택|하우스|센터|상가|플라자|프라자|단지|회관|캐슬|자이|푸르지오|래미안|힐스테이트|더샵|e편한세상|팰리스|타운|빌|힐)"
    unit = r"제?\s?(?:(?:지하|지상)\s?)?[A-Za-z0-9]{1,5}(?:-\d{1,4})?\s?(?:동(?!안|작|시)|층(?!계)|호실|호(?!선|기|차|봉)|실(?![가-힣]))|[가나다라마바사아자차]동(?![가-힣])"
    name = rf"[가-힣A-Za-z0-9]{{1,15}}{build}(?:\s?[A-Z](?![A-Za-z]))?(?:{_END})"
    piece = rf"(?>[A-Za-z0-9]{{1,5}}\s?동\s*\d{{3,4}}(?![\d-]|\s?[동층호실]){_UNIT}|{unit}|{name})"
    # Parentheses count as address if they start with a neighborhood name or hold only block, floor, unit or building name. If other words are mixed in, only unit numbers are found with _rooms
    paren = rf"\(\s*(?:[가-힣]{{1,6}}\d{{0,2}}(?:동|읍|면|리|가|\d가)(?:\s*,\s*[^()]{{1,30}})?|{piece}(?:\s*,?\s*{piece})*+)\s*\)"
    more = rf"(?:\s*,?\s*(?:{paren}|[-/]?\s?{piece}|\d{{1,4}}-\d{{1,5}}(?:호)?(?![\d-]))){{0,8}}+"  # Backtracking must be prevented so long text does not become slow
    whole = re.compile(rf"(?<![가-힣]){post}{place}\s*(?:(?:{under}|{dong})\s*)?(?:{road}|{old}){more}")
    under_old = re.compile(rf"(?<![가-힣]){post}{place}\s*{old}{more}")
    area = re.compile(rf"{full}|{short}|{town}")
    return (whole, under_old), re.compile(rf"(?<![가-힣])(?:(?:{under}|{dong})\s*)?(?:{road}|{old_named}){more}"), area


_ROOM = re.compile(r"(?<![A-Za-z0-9])(?:(?:[A-Za-z0-9]{1,5}|[가나다라마바사아자차])\s?동\s*,?\s*(?:제?\s?\d{1,3}층\s*,?\s*)?제?\s?[A-Za-z]?\d{1,5}|제?\s?[A-Za-z]?\d{3,4})(?:-\d{1,4})?\s?호(?!선|기|차|봉)")


def _rooms(s, b):
    """Unit numbers [(start, end)] mixed with notice text in the parentheses right after b, where the address ends. A short number as in '1-ho vehicle' counts as a unit
number only when a block precedes it."""
    m = re.compile(r"\s*,?\s*\(([^()]{0,80})").match(s, b)
    return [(m.start(1) + x.start(), m.start(1) + x.end()) for x in _ROOM.finditer(m[1])] if m else []


def spans(s, named=False):
    """[[(start, end), ...]] that look like addresses in text s. One address has several entries if it has separate parts. named says whether an address label is beside
or above."""
    if not re.search(r"\d", s) or not re.search("[로길동리가면읍]", s):
        return []
    sure, loose, _ = _address()
    out = []
    for rx in (*sure, *([loose] if named else ())):
        for m in rx.finditer(s):
            g = m.groupdict()
            if g.get("road") and _NOT_ROAD.search(g["road"]) or (g.get("town") or "") in _NOT_TOWN:
                continue
            if not any(m.start() < b and a < m.end() for part in out for a, b in part):
                b = m.start() + len(m[0].rstrip(" ,\n"))
                out.append([(m.start(), b), *_rooms(s, b)])
    return sorted(out)


def _named(lines, s, r):
    """Whether an address label is earlier on the same line, in the cell to the left or in the cell directly above."""
    if _LABEL.search(s[:40]):
        return True
    mid = (r.y0 + r.y1) / 2
    left = [(q.x1, t) for _, t, q in lines if q.x1 <= r.x0 + 1 and q.y0 - 2 <= mid <= q.y1 + 2]
    over = _above(lines, r)
    return bool(left and _LABEL.search(max(left, key=lambda v: v[0])[1]) or any(_LABEL.search(t) for t in over[-30:]))


_ITEM = re.compile(r"\s*\(?\d{1,2}[.)]\s")  # The number at the head of a new item


def chains(lines, most=4):
    """For each line, the order [that line, line continuing below, ...]. Among lines overlapping horizontally, the closest is the next line.
    Lines starting a new item are not joined. Whether joined lines are one item is decided from the text and positions."""
    tops = sorted(range(len(lines)), key=lambda k: lines[k][2].y0)
    after = {}

    def under(at, k):
        r, best = lines[k][2], None
        for j in tops[at + 1:]:
            q = lines[j][2]
            if best is not None and q.y0 > lines[best][2].y0 + 2:
                break
            if q.y0 > (r.y0 + r.y1) / 2 and q.x0 < r.x1 and r.x0 < q.x1 and (best is None or abs(q.x0 - r.x0) < abs(lines[best][2].x0 - r.x0)):
                best = j
        return best if best is not None and not _ITEM.match(lines[best][1]) else None
    place = {k: at for at, k in enumerate(tops)}

    def follow(k):
        run = [k]
        while len(run) < most:
            if run[-1] not in after:
                after[run[-1]] = under(place[run[-1]], run[-1])
            j = after[run[-1]]
            if j is None:
                break
            run.append(j)
        return run
    return tops, follow


def _near(lines, run, apart):
    """The leading part of run that is in the same cell or paragraph. Reading table lines is slow, so check the text first before calling."""
    return run[:next((i for i in range(1, len(run)) if apart(lines[run[i - 1]][2], lines[run[i]][2])), len(run))]


def _glue(lines, run, gaps):
    """(text, [(line, character)]) made by joining continuing lines into one text. gaps is the text to insert between each pair of lines."""
    joined = []
    for i, j in enumerate(run):
        joined += [None] * len(gaps[i - 1] if i else "") + [(j, c) for c in lines[j][0]]
    return "".join(g + lines[j][1] for g, j in zip(("", *gaps), run)), joined


def _rows(part):
    """The joined characters split by line. Spaces are removed."""
    rows = {}
    for c in part:
        if c and not c[1]["c"].isspace():
            rows.setdefault(c[0], []).append(c[1])
    return [*rows.values()]


_TOKEN = r"[A-Za-z0-9._%+@-]+"  # A word made of consecutive characters used in email addresses
_PIECE = re.compile(r"(?!www\.)(?=[a-z]|[A-Za-z]*[\d._][A-Za-z0-9])(?=[\d._%+-]*[A-Za-z])[A-Za-z0-9][A-Za-z0-9._%+-]*$")  # A word that could be the first part of an email. Not 'Kim', 'Ltd.', a website address, a date or a number
_SITE = re.compile(r"\.(?:com|net|org|kr)$")


def _joint(left, right, alone, filled, lone):
    """Whether word left at the end of a line and word right at the start of the next are one split email. 2 if certain, 1 if possible, otherwise 0.
    alone says whether no Latin letters follow right, filled whether the line with left reaches the right border of the cell, lone whether no Latin letters precede
    left."""
    host = left.partition("@")[2]
    if "@" not in left:
        if right.startswith("@"):
            return 2
        if not _PIECE.match(left) or _SITE.search(left):
            return 0
        if "@" not in right:  # It is an email if the line after next has an @
            return 2 * (left[-1] == "." and lone and right[0].isalnum())
        return 2 if left[-1] == "." and lone or filled and re.search(r"[\d._]", left) else 1
    if "@" in right:  # These are two emails
        return 0
    if not host or "." not in host:
        return 2 * bool(re.match(r"[A-Za-z0-9-]*\.(?:[A-Za-z]|$)|[A-Za-z0-9-]+$", right))
    if re.match(r"\.[A-Za-z]", right):
        return 2
    last = host.rstrip(".").rpartition(".")[2]
    if host[-1] == "." and (last == host[:-1] or re.fullmatch("co|or|go|ac|ne|re|pe", last) and re.fullmatch(r"[a-z]{2}\.?", right)) or host[-1] != "." and len(last) == 1 and right[0].isalpha():
        return 2
    return 1 if alone and re.fullmatch(r"[a-z]{1,3}\.?|(?!www\.)[a-z0-9-]*\.[a-z.]{2,}", right) else 0


def emails(lines, rx, apart, filled):
    """Emails split across lines [(whether certain, text, [character list per line])]. Emails intact on one line are found separately, so here split words are only
joined whole and searched more widely.
    rx is the email rule, and filled(rectangle) is a function that checks whether a line reaches the right border of a table."""
    tidy = [([c for c in cs[len(s) - len(s.lstrip()):len(s.rstrip())]], s.strip(), r) for cs, s, r in lines]
    tops, follow = chains(tidy)
    out, used = [], set()
    for k in tops:
        s = tidy[k][1]
        tail = re.search(rf"(?<![/A-Za-z0-9._%+@-]){_TOKEN}$", s)
        if k in used or not tail:
            continue
        text, parts, run = tail[0], [tidy[k][0][tail.start():]], follow(k)
        lone = not re.search(r"[A-Za-z.,]\s+$", s[:tail.start()])

        def note(sure, text, parts):
            if len(parts) > 1 and rx.search(text):
                n = len(text) - len(text.rstrip(".-"))  # The period of a sentence
                out.append((sure, text[:len(text) - n], [x for x in (*parts[:-1], parts[-1][:len(parts[-1]) - n]) if x]))
        for i, j in zip(run, run[1:]):
            head = re.match(_TOKEN, tidy[j][1])
            how = head and _joint(text, head[0], not re.match(r"\s*[A-Za-z]", tidy[j][1][head.end():]), i == k and filled(tidy[k][2]), lone)
            if not how or apart(tidy[i][2], tidy[j][2]):
                break
            more = tidy[j][0][:head.end()]
            if how == 1:  # Keep what is certain as is, and report the further joined one separately
                note(False, text + head[0], [*parts, more])
                break
            text += head[0]
            parts.append(more)
            if head.end() < len(tidy[j][1]):
                break
            used.add(j)
        note(True, text, parts)
    return out


def addresses(lines, apart):
    """[(found text, [character lists])]. There is one character list per line and per separate part. Addresses on a single line are settled first, and lines are joined
with the one below only when that finds more.
    lines is [(character list, text, rectangle)] rotated so text runs to the right, and apart(rectangle, rectangle) checks whether two lines are in different cells
    or paragraphs."""
    tops, follow = chains(lines)
    out, used = [], set()

    def take(s, cs, part):
        """(text, [character lists], characters) of one address."""
        rows = [row for a, b in part for row in _rows(cs[a:b])]
        return " ".join(" ".join(s[a:b] for a, b in part).split()), rows, {id(c) for row in rows for c in row}

    def alone(k, named):
        """Addresses found on line k alone."""
        s, cs = lines[k][1], [(k, c) for c in lines[k][0]]
        return [take(s, cs, part) for part in spans(s, named)]

    def note(got):
        if not got[2] & used:
            used.update(got[2])
            out.append(got[:2])
    hint = re.compile(r"[시도군구읍면동리로길]|" + _AREA)
    for k in tops:
        cs, s, r = lines[k]
        if not hint.search(s):
            continue
        named = _named(lines, s, r)
        run = follow(k) if abs(cs[0]["dir"][0] - 1) < .01 else [k]  # For a slanted line, the line below cannot be determined
        texts = [lines[j][1] for j in run]
        if not named and not _address()[2].search("".join("".join(texts).split())):  # Most text has no administrative district name and ends here
            continue
        run = _near(lines, run, apart)
        texts, sure = texts[:len(run)], [alone(j, named or _named(lines, *lines[j][1:])) for j in run]
        # It cannot be told whether the line broke between words or mid-word, so check both. '3 years' under '152' is not a continued number
        ways = [("\n",) if a[-1:].isdigit() and b[:1].isdigit() and not re.match(r"\d{1,3}(?:\s*,|\s?[동층호]|번지|-\d)", b) else ("\n", "") for a, b in zip(texts, texts[1:])]
        best = None
        for gaps in (g for n in range(len(ways), 0, -1) for g in itertools.product(*ways[:n])):
            whole, joined = _glue(lines, run[:len(gaps) + 1], gaps)
            part = next((part for part in spans(whole, named) if part[0][0] < len(texts[0]) and part[-1][1] > len(whole) - len(texts[len(gaps)])), None)
            got = part and take(whole, joined, part)
            inside = [x[2] for one in sure[:len(gaps) + 1] for x in one if got and x[2] & got[2]]
            if got and len(inside) < 2 and all(x <= got[2] for x in inside):  # Do not shorten an address found on one line, or merge two addresses into one
                best = got if best is None or len(got[2]) > len(best[2]) else best
        for got in ([best] if best else []) + sure[0]:
            note(got)
    return out
