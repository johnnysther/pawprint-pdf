"""Forms for home and everyday use that are drawn in their own way: calendar, weekly plan, duty roster, checklist, seating chart and price list. Loaded only when one of
them is drawn."""
import calendar as months
import re
from datetime import date, timedelta

import pymupdf as fitz

from .engine import EditError
from .suggest import digits, parse_date, quantity

RED, BLUE, PALE, GRAY = (.78, .13, .16), (.13, .3, .68), (.62, .64, .68), (.945, .95, .957)
WEEK = "월화수목금토일"


def _int(s, other):
    q = quantity(str(s or "").strip())
    return int(q[0]) if q else other


def _fit(m, s, size, width, bold=False, least=5):
    w = m.width(s, 1, bold)
    return max(least, min(size, width / w)) if w else size


def _center(m, s, x0, x1, y, size, bold=False, color=(0, 0, 0)):
    m.put((x0 + x1 - m.width(s, size, bold)) / 2, y, s, size, bold, color)


def _notes(rows, year):
    """{(month or 0, day): [(text, whether it is a day off)]}, and the lines whose day cannot be read. A day is written as 25 or 12/25."""
    out, lost = {}, []
    for r in rows:
        day, text, off = (list(r) + ["", "", ""])[:3]
        d = parse_date(day)
        got = re.fullmatch(r"\s*(?:(\d{1,2})\s*[/.월-]\s*)?(\d{1,2})\s*[일.]?\s*", day or "")
        key = (d.month, d.day) if d and d.year == year else (int(got[1] or 0), int(got[2])) if got else None
        if key and text and not (d and d.year != year):
            out.setdefault(key, []).append((text, bool(off.strip())))
        elif any(r):
            lost.append(" ".join(x for x in r if x))
    return out, lost


def _rest(m, lines, size=10.5):
    """What did not fit goes on pages of its own at the end, so nothing typed in is left out."""
    if lines:
        m.new()
        m.put(m.x0, m.y, m.w("메모"), 13, True)
        m.y += 26
        for r in lines:
            m.room(size * 1.6)
            m.put(m.x0, m.y, r, size)
            m.y += size * 1.6


def calendar(m):
    """Monthly calendar, one month on a sheet. Only the days off that were typed in are red besides Sundays."""
    v = m.v
    year, month = _int(v.get("연도"), 0), _int(v.get("월"), 0)
    if not 1900 <= year <= 2200 or not 1 <= month <= 12:
        if v.get("_빈 양식") or not (v.get("연도") and v.get("월")):
            year = month = 0
        else:
            raise EditError("연도와 월을 확인하세요. 예를 들어 2027과 1을 입력하세요.")
    many = min(24, max(1, _int(v.get("개월 수"), 1))) if month else 1
    first = 6 if not (v.get("시작 요일") or "").startswith("월") else 0
    (notes, lost), x0, w = _notes(v["일정"], year), 34, (m.W - 68) / 7
    if month:  # Days that are on none of the sheets, such as 2/30 or a month that is not printed
        shown = {(k, d) for i in range(many) for k in [(month - 1 + i) % 12 + 1] for d in range(1, months.monthrange(year + (month - 1 + i) // 12, k)[1] + 1)}
        for (k, d), own in notes.items():
            if (k or month, d) not in shown or not k and many > 1:
                lost += [f"{k}월 {d}일 {s}" if k else f"{d}일 {s}" for s, _ in own]
    say = "\n".join(x for x in (m.t("메모"), ", ".join(lost)) if x)  # Nothing typed in disappears
    lines, more = m.rows(say, 7 * w - 40, 9.5) if say else [], []
    for i in range(many):
        if i:
            m.new()
        y, mo = year + (month - 1 + i) // 12 if month else 0, (month - 1 + i) % 12 + 1 if month else 0
        m.y = 30
        m.put(x0, m.y, f"{mo}" if month else "    ", 40, True)
        at = x0 + m.width(f"{mo}", 40, True) + 10 if month else x0 + 60
        m.put(at, m.y + 8, f"{y}년" if month else "20      년        월", 14, False, (.35, .35, .35))
        if month:
            m.put(at, m.y + 27, months.month_name[mo], 12, False, (.35, .35, .35))
        if m.t("제목"):
            z = _fit(m, m.t("제목"), 15, m.W / 2, True)
            m.put(m.W - x0 - m.width(m.t("제목"), z, True), m.y + 22, m.t("제목"), z, True)
        m.y = 88
        days = [(first + k) % 7 for k in range(7)]
        for k, d in enumerate(days):
            _center(m, WEEK[d], x0 + k * w, x0 + (k + 1) * w, m.y, 12, True, RED if d == 6 else BLUE if d == 5 else (.2, .2, .2))
        m.y += 20
        weeks = months.Calendar(first).monthdayscalendar(y, mo) if month else [[0] * 7] * 5
        memo = 44 if say or v.get("_빈 양식") else 0
        h = (m.H - 30 - memo - m.y) / len(weeks)
        for week in weeks:
            m.line(x0, m.y, x0 + 7 * w, m.y, .9)
            for k, d in enumerate(week):
                a = x0 + k * w
                if k:
                    m.line(a, m.y, a, m.y + h, .4, (.75, .75, .75))
                if not d:
                    continue
                own = notes.get((mo, d), []) + (notes.get((0, d), []) if many == 1 else [])
                off = days[k] == 6 or any(o for _, o in own)
                m.put(a + 6, m.y + 5, str(d), 15, True, RED if off else BLUE if days[k] == 5 else (0, 0, 0))
                at, z = m.y + 27, 9
                while z > 6 and sum(len(m.rows(s, w - 12, z)) for s, _ in own) * z * 1.33 > h - 28:
                    z -= .5
                for s, o in own:
                    rs = m.rows(s, w - 12, z)
                    if at + len(rs) * z * 1.33 > m.y + h - 1:
                        more.append(f"{mo}월 {d}일 {s}")
                        continue
                    for r in rs:
                        m.put(a + 6, at, r, z, False, RED if o else (.15, .15, .15))
                        at += z * 1.33
            m.y += h
        m.line(x0, m.y, x0 + 7 * w, m.y, .9)
        if memo:
            m.put(x0, m.y + 8, m.w("메모"), 10, True)
            for j, r in enumerate(lines[:3]):
                m.put(x0 + 36, m.y + 8 + j * 12.5, r, 9.5)
    _rest(m, lines[3:] + [r for s in more for r in m.rows(s, m.W - 2 * m.x0, 10.5)])


def week(m):
    """Plan for one week, a column for each day."""
    start = parse_date(m.v.get("시작일"))
    m.b_title(m.t("제목") or "주간 계획표")
    m.y -= 6
    end = start + timedelta(6) if start else None
    s = f"{start.year}년 {start.month}월 {start.day}일 ~ {end.month}월 {end.day}일" if start else m.t("시작일")
    m.put(m.x0, m.y, "   ".join(x for x in (s, m.t("이름")) if x), 11)
    m.y += 20
    if m.t("이번 주 목표") or m.v.get("_빈 양식"):
        rs = m.rows(m.t("이번 주 목표"), m.W - 2 * m.x0 - 90, 10.5)
        h = max(28, len(rs) * 15 + 12)
        m.rect(m.x0, m.y, m.x0 + 78, m.y + h, GRAY)
        m.cell(m.x0, m.y, m.x0 + 78, m.y + h, m.w("이번 주 목표"), 10, True, "center", 3)
        m.rect(m.x0 + 78, m.y, m.W - m.x0, m.y + h)
        m.cell(m.x0 + 78, m.y, m.W - m.x0, m.y + h, m.t("이번 주 목표"), 10.5)
        m.y += h + 10
    w = (m.W - 2 * m.x0) / 7
    todo = {d: [r for r in m.v["일정"] if r[0].strip()[:1] == d] for d in WEEK}
    first = start.weekday() if start else 0
    lost = [r for r in m.v["일정"] if any(r) and r[0].strip()[:1] not in tuple(WEEK)]
    say = "\n".join(x for x in (m.t("메모"), ", ".join(" ".join(x for x in r if x) for r in lost)) if x)  # Plans without a weekday go with the memo
    lines = m.rows(say, m.W - 2 * m.x0 - 40, 9.5) if say else []
    memo = max(58, 16 + 13.5 * min(12, len(lines))) if lines or m.v.get("_빈 양식") else 0
    low, top, size = m.low - memo, m.y, 9.5

    def rows(d, z):
        out = []
        for _, t, s, *_ in todo[d]:
            out += [(t, z * .92, True)] if t else []
            out += [(r, z, False) for r in m.rows(s, w - 12, z)] + [("", z * .45, False)]
        return out
    while size > 6 and any(sum(z * 1.4 for _, z, _ in rows(d, size)) > low - top - 34 for d in WEEK):
        size -= .5
    for k in range(7):
        d, a = WEEK[(first + k) % 7], m.x0 + k * w
        color = RED if d == "일" else BLUE if d == "토" else (0, 0, 0)
        m.rect(a, top, a + w, top + 26, GRAY)
        s = f"{d} {(start + timedelta(k)).month}/{(start + timedelta(k)).day}" if start else d
        _center(m, s, a, a + w, top + 6, 11, True, color)
        m.rect(a, top + 26, a + w, low)
        y = top + 32
        for r, z, bold in rows(d, size):
            if y + z * 1.3 > low:
                raise EditError(f"{d}요일의 일정이 너무 많습니다. 내용을 줄여서 입력하세요.")
            if r:
                m.put(a + 6, y, r, z, bold, (.35, .35, .35) if bold else (0, 0, 0))
            y += z * 1.4
    if memo:
        m.put(m.x0, low + 8, m.w("메모"), 10, True)
        for j, r in enumerate(lines[:12]):
            m.put(m.x0 + 36, low + 8 + j * 13.5, r, 9.5)
    _rest(m, lines[12:])
    m.y = m.low


def _names(s):
    return [x.strip() for x in re.split(r"[\n,]", s or "") if x.strip()]


def duty(m):
    """Duty roster that takes turns by itself: everyone moves on one place each time."""
    who, jobs = _names(m.v.get("이름 명단")), _names(m.v.get("맡을 일"))
    start, times = parse_date(m.v.get("시작일")), min(60, max(1, _int(m.v.get("횟수"), 8)))
    step = {"매일": 1, "평일": 1}.get(m.v.get("바꾸는 주기"), 7)
    m.b_title(m.t("제목") or "청소 당번표")
    sub = "   ".join(x for x in (m.t("장소"), m.t("{시작일}부터") if start else "", m.t("담당자: {담당자}") if m.t("담당자") else "") if x)
    if sub:
        m.b_text(sub, 11.5)
        m.y += 6
    cols = [m.w("날짜")] + (jobs or [""] * 4)
    lw = 118 if step == 7 else 88
    w = (m.W - 2 * m.x0 - lw) / (len(cols) - 1)
    ws = [lw] + [w] * (len(cols) - 1)

    def line(vals, h, head=False):
        z = 10.5
        while z > 4 and max(m.cell_h(s, q, z, 4, 0) for s, q in zip(vals, ws)) > 130:
            z -= .5
        h = max(h, *(m.cell_h(s, q, z, 4, 0) for s, q in zip(vals, ws)))
        if m.room(h):
            line(cols, 26, True)
        x = m.x0
        for s, q in zip(vals, ws):
            m.rect(x, m.y, x + q, m.y + h, GRAY if head else None)
            m.cell(x, m.y, x + q, m.y + h, s, z, head, "center", 4)
            x += q
        m.y += h
    line(cols, 26, True)
    day = start
    for i in range(times):
        if day and m.v.get("바꾸는 주기") == "평일":
            while day.weekday() > 4:
                day += timedelta(1)
        if not day:
            s = ""
        elif step == 7:
            end = day + timedelta(6)
            s = f"{day.month}/{day.day} ~ {end.month}/{end.day}"
        else:
            s = f"{day.month}/{day.day} ({WEEK[day.weekday()]})"
        line([s] + [who[(i + k) % len(who)] if who else "" for k in range(len(cols) - 1)], 27)
        day = day + timedelta(step) if day else None
    m.b_note("안내 사항")


def checklist(m):
    m.b_title(m.t("제목") or "체크리스트")
    info = [(k, k) for k in ("날짜", "담당자") if m.t(k) or m.v.get("_빈 양식")]
    if info:
        m.b_table([info])
        m.y += 10
    full = m.W - 2 * m.x0
    more = [i for i in (1, 2, 3) if m.v.get("_빈 양식") or any(r[i] for r in m.v["점검 항목"])]
    names, wide = m.cols["점검 항목"], {1: 74, 2: 74, 3: 110}
    ws = [34, 32, full - 66 - sum(wide[i] for i in more)] + [wide[i] for i in more]
    head = [m.w("확인"), m.w("번호"), m.w("점검 항목")] + [m.w(names[i][0]) for i in more]
    n = 0

    def line(vals, top=False, box=True):
        h = max(27 if not top else 25, *(m.cell_h(s, q, 10.5, 5, 0) for s, q in zip(vals, ws)))
        if m.room(h):
            line(head, True)
        x = m.x0
        for j, (s, q) in enumerate(zip(vals, ws)):
            m.rect(x, m.y, x + q, m.y + h, GRAY if top else None)
            m.cell(x, m.y, x + q, m.y + h, s, 10.5, top, "left" if j == 2 and not top else "center", 7 if j == 2 else 3)
            if not j and not top and box:
                m.rect(x + q / 2 - 6, m.y + h / 2 - 6, x + q / 2 + 6, m.y + h / 2 + 6, w=.9)
            x += q
        m.y += h
    line(head, True)
    rows = [r for r in m.v["점검 항목"] if any(r)]
    for r in rows + [[""] * 4] * max(0, 18 - len(rows)):
        n += 1
        line(["", str(n), r[0]] + [r[i] for i in more])
    m.b_note("비고")


def seating(m):
    """Seating chart. Names fill the seats from the front; an empty line leaves a seat empty."""
    who = [x.strip() for x in (m.v.get("이름 명단") or "").split("\n")]
    cols = min(20, max(1, _int(m.v.get("한 줄 좌석 수"), 6)))
    lines = max(_int(m.v.get("줄 수"), 0 if any(who) else 5), -(-len(who) // cols))
    aisles = {int(x) for x in re.findall(r"\d+", m.v.get("통로 위치") or "") if 0 < int(x) < cols}
    if lines > 40:
        raise EditError("줄 수가 너무 많습니다. 40줄 이하로 입력하세요.")
    m.b_title(m.t("제목") or "좌석 배치표")
    sub = "   ".join(x for x in (m.t("날짜"), m.t("장소")) if x)
    if sub:
        m.b_text(sub, 11.5)
    m.y += 6
    full, gap = m.W - 2 * m.x0, 6
    front = m.t("앞쪽 표시")
    z = _fit(m, front, 11, full * .6 - 16, True, 1)
    m.rect(m.x0 + full * .2, m.y, m.W - m.x0 - full * .2, m.y + 26, GRAY)
    m.cell(m.x0 + full * .2, m.y, m.W - m.x0 - full * .2, m.y + 26, front, z, True, "center")
    m.y += 44
    foot = 60 if m.t("안내 사항") else 6
    aisle = 24
    w = (full - gap * (cols - 1) - aisle * len(aisles)) / cols
    h = min(62, (m.low - foot - m.y) / lines - gap)
    h = max(h, 16)
    size = min(13, h * .42)
    for n in range(lines * cols):
        i, k = divmod(n, cols)
        if n and not k:
            m.y += h + gap
        if not k and m.room(h):
            pass
        x = m.x0 + k * (w + gap) + aisle * sum(a <= k for a in aisles)
        m.rect(x, m.y, x + w, m.y + h)
        s = who[n] if n < len(who) else ""
        if m.v.get("좌석 번호") != "표시 안 함" and h > 24 and w > 30:
            m.put(x + 4, m.y + 3, str(n + 1), min(7.5, h * .2), False, (.45, .45, .45))
        clear = 2 * (min(7.5, h * .2) * 1.25 + 3) if m.v.get("좌석 번호") != "표시 안 함" and h > 24 and w > 30 else 8  # Keeps names of several lines off the seat number
        z = max(5, min(size, *(size * (w - 6) / m.width(p, size, True) for p in s.split() or [" "])))
        while z > 4 and len(m.rows(s, w - 6, z, True)) * z * 1.4 > h - clear:
            z -= .5
        rs, most = m.rows(s, w - 6, z, True), max(1, int((h - clear) / z / 1.4))
        m.cell(x, m.y, x + w, m.y + h, "\n".join(rs[:most]) + ("…" if len(rs) > most else ""), z, True, "center", 2)
    m.y += h + gap
    m.b_note("안내 사항")


def menu(m):
    """Price list. Lines with the same first column come under one heading."""
    low = m.H - 60
    for d, q in ((26, 1.6), (31, .5)):
        m.rect(d, d, m.W - d, m.H - d, w=q)
    title, say = m.t("상호나 제목"), m.t("한 줄 소개")
    rows = [r for r in m.v["메뉴"] if any(r)] or [["", "", "", ""]] * 10
    groups = []
    for g, name, more, price in rows:
        if not groups or g and g != groups[-1][0]:
            groups.append((g, []))
        groups[-1][1].append((name, more, price))
    foot = [r for r in m.rows(m.t("안내 문구"), m.W - 160, 10.5)] if m.t("안내 문구") else []

    def tall(k):
        h = 30 * k * 1.5 * len(m.rows(title, m.W - 140, 30 * k, True)) + (24 * k if say else 0) + 34 * k
        for g, items in groups:
            h += 38 * k if g else 12 * k
            for name, more, _ in items:
                h += 25 * k * max(1, len(m.rows(name, m.W - 270, 15 * k, True))) + 15 * k * (len(m.rows(more, m.W - 250, 10 * k)) if more else 0)
        return h + 20 * len(foot) + 10
    k = 1.25
    while k > .5 and tall(k) > low - 62:
        k -= .05
    m.y = 62 + min(40, max(0, (low - 62 - tall(k)) * .15))
    m.center(title, 30 * k, True, 1.5, 70, m.W - 70)
    if say:
        m.center(say, 12 * k, False, 2, 70, m.W - 70)
    m.y += 16 * k

    def room(h):
        if m.y + h > low:
            m.new()
            for d, q in ((26, 1.6), (31, .5)):
                m.rect(d, d, m.W - d, m.H - d, w=q)
            m.y = 62
    for g, items in groups:
        room((38 if g else 12) * k + 40 * k)
        if g:
            m.y += 10 * k
            m.put(72, m.y, g, 13 * k, True, (.35, .35, .35))
            m.line(72, m.y + 20 * k, m.W - 72, m.y + 20 * k, .8)
            m.y += 28 * k
        else:
            m.y += 12 * k
        for name, more, price in items:
            rs = m.rows(name, m.W - 270, 15 * k, True)
            ms = m.rows(more, m.W - 250, 10 * k) if more else []
            room(25 * k * len(rs) + 15 * k * len(ms))
            n = digits(price)
            cost = f"{n:,}원" if n is not None else price
            pz = _fit(m, cost, 15 * k, 110, True)
            m.put(m.W - 72 - m.width(cost, pz, True), m.y, cost, pz, True)
            a, b = 72 + m.width(rs[0], 15 * k, True) + 8, m.W - 72 - m.width(cost, pz, True) - 8
            if b - a > 12 and name and cost:
                m.page.draw_line((a, m.y + 14 * k), (b, m.y + 14 * k), width=.7, color=(.6, .6, .6), dashes="[1 3] 0")
            for r in rs:
                m.put(72, m.y, r, 15 * k, True)
                m.y += 25 * k
            for r in ms:
                m.put(72, m.y - 4 * k, r, 10 * k, False, (.35, .35, .35))
                m.y += 15 * k
    if foot:
        room(18 * len(foot) + 6)
        m.y = max(m.y + 6, low - 17 * len(foot))
        for r in foot:
            _center(m, r, 60, m.W - 60, m.y, 10.5)
            m.y += 17


def timetable(m):
    """School timetable. Saturday is printed only if something is written in it."""
    rows = [r for r in m.v["시간표"] if any(r)]
    sat = m.v.get("_빈 양식") or any(r[7] for r in rows)
    keep = [i for i in range(8) if i < 7 or sat]
    if not any(r[1] for r in rows) and not m.v.get("_빈 양식"):
        keep.remove(1)
    wide = {0: 52, 1: 86}
    each = (m.W - 2 * m.x0 - sum(wide.get(i, 0) for i in keep)) / sum(i > 1 for i in keep)
    names = [m.w(c[0]) for c in m.cols["시간표"]]
    rows += [[f"{i}교시"] + [""] * 7 for i in range(len(rows) + 1, 8)] if not rows else []
    high = max(30, min(58, (m.low - m.y - 90) / max(1, len(rows))))

    def line(r, h, head=False):
        size = lambda i: 12 if head or i > 1 else 10
        h = max(h, *(m.cell_h(r[i], wide.get(i, each), size(i), 4, 0) for i in keep))
        if m.room(h):
            line(names, 28, True)
        x = m.x0
        for i in keep:
            w = wide.get(i, each)
            m.rect(x, m.y, x + w, m.y + h, GRAY if head or not i else None)
            m.cell(x, m.y, x + w, m.y + h, r[i], size(i), head or not i, "center", 4)
            x += w
        m.y += h
    line(names, 28, True)
    for r in rows:
        line(r, high)
