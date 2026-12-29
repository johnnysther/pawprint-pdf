"""Printed pieces of an exact size in mm: name plates, binder labels, address labels, tickets and the like. Works out how to put the most of them on one A4 sheet,
draws the lines to cut and fold along, and draws each piece. Loaded only when such a form is drawn."""
import re
from itertools import combinations

import pymupdf as fitz

from .engine import EditError
from .suggest import digits, plain, quantity

MM = 72 / 25.4
A4 = 210, 297
CUT, FOLD = (.55, .55, .55), (.74, .74, .74)
FOOT = 25  # Part folded under a standing name plate
COLORS = {"검정": (.1, .1, .1), "남색": (.11, .23, .5), "초록": (.1, .4, .26), "빨강": (.7, .13, .16), "주황": (.82, .4, .05), "보라": (.38, .2, .52), "회색": (.42, .44, .47)}
# Sheets of labels that are already cut: columns, rows, gap between the columns, distance from the left and from the top
READY = {(99.1, 38.1): (2, 7, 2.5, 4.65, 15.15), (63.5, 38.1): (3, 7, 2.5, 7.25, 15.15)}


def number(s, other=None):
    s = str(s or "").strip().lower().replace("㎜", "mm").replace("㎝", "cm")
    q = quantity(re.sub(r"\s*(mm|cm|밀리미터|센티미터|센티|밀리)$", "", s))
    return float(q[0]) * (10 if s.endswith(("cm", "센티미터", "센티")) else 1) if q and q[0] > 0 else other


def size(form, v):
    """Width and height of one piece in mm. The choice names the size; when typing it oneself, the two size fields count."""
    how = v.get("크기") or ""
    m = re.search(r"(\d+(?:\.\d+)?) x (\d+(?:\.\d+)?)mm", how)
    if m:
        return float(m[1]), float(m[2])
    w, h = number(v.get("가로")), number(v.get("세로"))
    if w is None or h is None:
        w0, h0 = re.search(r"(\d+(?:\.\d+)?) x (\d+(?:\.\d+)?)mm", next(f.default for f in form["fields"] if f.key == "크기")).groups()
        w, h = w or float(w0), h or float(h0)
    if min(w, h) < 8:
        raise EditError("크기는 가로와 세로를 모두 8mm 이상으로 입력하세요.")
    return w, h


def grid(w, h, margin=5):
    """(columns, rows, whether the sheet lies sideways) for the most pieces on one A4. Neighbours share the line to cut along. Turning the sheet is the same as turning
    the piece, so with both ways of laying the sheet every upright and turned layout is covered."""
    def fit(W, H):
        return int((W - 2 * margin) / w + 1e-6), int((H - 2 * margin) / h + 1e-6)
    a, b = fit(*A4), fit(*A4[::-1])
    cols, rows, wide = (*b, True) if b[0] * b[1] > a[0] * a[1] else (*a, False)
    if cols * rows:
        return cols, rows, wide
    for wide, (W, H) in enumerate((A4, A4[::-1])):  # One piece as large as the paper itself
        if w <= W and h <= H:
            return 1, 1, bool(wide)
    raise EditError("A4 용지보다 큰 크기는 인쇄할 수 없습니다. 가로와 세로를 줄여서 입력하세요.")


def folded(w, h, margin=5):
    """Height of the unfolded plate and of the part folded under it. That part is left out where another plate fits in its place; such a plate stands like a tent."""
    per = lambda foot: (lambda g: g[0] * g[1])(grid(w, 2 * h + foot, margin))
    try:
        foot = FOOT if per(FOOT) >= per(0) else 0
    except EditError:
        foot = 0
    return 2 * h + foot, foot


def standing(v):
    return (v.get("만드는 방법") or "").startswith("접어서")


def layout(form, v):
    """dict(w, h, cols, rows, wide, foot, gap, left, top) in mm."""
    w, h = size(form, v)
    margin = number(v.get("인쇄 여백"), 5)
    foot = 0
    if form["piece"] == "plate" and standing(v):
        h, foot = folded(w, h, margin)
    if (w, h) in READY and (v.get("크기") or "").startswith("라벨지"):
        cols, rows, gap, left, top = READY[w, h]
        return dict(w=w, h=h, cols=cols, rows=rows, wide=False, foot=0, gap=gap, left=left, top=top, ready=True)
    cols, rows, wide = grid(w, h, margin)
    W, H = A4[::-1] if wide else A4
    return dict(w=w, h=h, cols=cols, rows=rows, wide=wide, foot=foot, gap=0, left=(W - cols * w) / 2, top=(H - rows * h) / 2, ready=False)


def entries(form, v, per):
    """What goes on each piece, in order. Places left on the last sheet are filled if the user chose so."""
    kind, fill = form["piece"], v.get("남는 자리") or ""
    if kind == "ticket":
        first, many = int(number(v.get("시작 번호"), 1)), int(min(number(v.get("장수"), per), 20000))
        if not v.get("남는 자리", "").startswith("비워"):
            many = -(-many // per) * per
        return [[first + i] for i in range(many)]
    if kind in ("parking", "sign"):
        got = [[""]]
    else:
        got = [r for r in v.get(form["list"]) or [] if any(r)]
    if v.get("_빈 양식") or not got:
        return [[""] * 4] * per
    if kind == "plate" and not standing(v) and v.get("꽂이용 장수") != "앞면만":
        got = got + got  # All fronts, then all backs, so one sheet shows as many people as it can
    if fill.startswith("같은") and len(got) % per:
        got = got + [got[i % len(got)] for i in range(per - len(got) % per)]
    return got


def told(form, v):
    """How many pieces fit on a sheet and how many sheets it takes, shown under the preview."""
    if form["piece"] == "envelope":
        return ""
    at = layout(form, v)
    per = at["cols"] * at["rows"]
    n = len(entries(form, v, per))
    return f"A4 한 장에 {per}개, 전체 {-(-n // per)}장"


def paper(form, v):
    """Size of the page in points."""
    if form["piece"] == "envelope":
        w, h = size(form, v)
        return w * MM, h * MM
    W, H = A4[::-1] if layout(form, v)["wide"] else A4
    return W * MM, H * MM


def draw(m):
    """All pieces of the form, sheet after sheet."""
    form, v = m.form, m.v
    if form["piece"] == "envelope":
        return envelopes(m)
    at = layout(form, v)
    per, w, h = at["cols"] * at["rows"], at["w"] * MM, at["h"] * MM
    foot = at["foot"] * MM
    for n, one in enumerate(entries(form, v, per)):
        if n and not n % per:
            m.new()
        if not n % per:
            legend(m, at)
        x = at["left"] * MM + n % per % at["cols"] * (w + at["gap"] * MM)
        y = at["top"] * MM + n % per // at["cols"] * h
        if not at["ready"] and at["w"] * at["h"] < .9 * A4[0] * A4[1]:
            m.page.draw_rect(fitz.Rect(x, y, x + w, y + h), color=CUT, width=.35)
        if at["foot"] or form["piece"] == "plate" and standing(v):
            side = (h - foot) / 2
            if v.get("접는 선 표시") != "표시 안 함":
                for fy in (y + side, *([y + 2 * side] if foot else [])):
                    m.page.draw_line((x, fy), (x + w, fy), color=FOLD, width=.5, dashes="[3 3] 0")
            m.turned = (x + w / 2, y + side / 2)  # The back is printed upside down above the fold, so it reads upright when the plate stands
            plate(m, x, y, w, side, one)
            m.turned = None
            plate(m, x, y + side, w, side, one)
        else:
            WAYS[form["piece"]](m, x, y, w, h, one)
    m.y = m.top


def legend(m, at):
    """Very small words in the margin saying which line is which, if there is room outside the pieces."""
    top, folds = at["top"] + at["rows"] * at["h"], m.form["piece"] == "plate" and standing(m.v) and m.v.get("접는 선 표시") != "표시 안 함"
    if at["ready"] or (A4[0] if at["wide"] else A4[1]) - top < 13:
        return
    y, x = top * MM + 6, at["left"] * MM
    m.page.draw_line((x, y + 4), (x + 16, y + 4), color=CUT, width=.35)
    s = m.w("자르는 선")
    m.put(x + 20, y, s, 6, color=CUT)
    if folds:
        x += 34 + m.width(s, 6)
        m.page.draw_line((x, y + 4), (x + 16, y + 4), color=FOLD, width=.5, dashes="[3 3] 0")
        m.put(x + 20, y, m.w("접는 선"), 6, color=CUT)


def fitted(m, s, most, width, bold=False):
    """Largest size up to most at which the text fits the width on one line. However small, it must not run into the piece beside it."""
    w = m.width(s, 1, bold)
    return min(most, width / w) if w else most


def lettering(m, s, most, width, high):
    """A title broken at its spaces in the way that makes the letters largest, and their size."""
    words, best = s.split(), (s, fitted(m, max(s.split("\n"), key=lambda x: m.width(x, 1, True)), most, width, True))
    if "\n" in s:
        return best
    for n in range(2, min(4, len(words)) + 1):
        for cuts in combinations(range(1, len(words)), n - 1):
            rows = [" ".join(words[a:b]) for a, b in zip((0, *cuts), (*cuts, len(words)))]
            z = min(most, high / (n * 1.38), *(width / m.width(r, 1, True) for r in rows))
            if z > best[1] * 1.15:
                best = "\n".join(rows), z
        if len(words) > 12:
            break
    return best


def middle(m, s, x0, x1, cy, size, bold=False, color=(0, 0, 0)):
    """One line centered on (x0..x1, cy)."""
    m.put((x0 + x1 - m.width(s, size, bold)) / 2, cy - size * .67, s, size, bold, color)


def block(m, lines, x0, x1, y0, y1, align="center"):
    """Lines of [(text, size, bold, color)] wrapped to the width and centered vertically. Shrinks until they fit."""
    key, kept = (tuple(lines), x1 - x0, y1 - y0), m.__dict__.setdefault("blocks", {})  # Many pieces hold the same text
    k = 1.0
    while key not in kept:
        rows = [(r, z * k, bold, color) for s, z, bold, color in lines for r in m.rows(s, x1 - x0, z * k, bold)]
        tall = sum(z * 1.38 for _, z, *_ in rows)
        if tall <= y1 - y0 or k < .3:
            kept[key] = rows, tall
        k -= .04
    rows, tall = kept[key]
    y = (y0 + y1 - tall) / 2 if align != "top" else y0
    for r, z, bold, color in rows:
        if y + z > y1 + 1:
            break
        m.put((x0 + x1 - m.width(r, z, bold)) / 2 if align == "center" else x0, y, r, z, bold, color)
        y += z * 1.38


def spread(s):
    return " ".join(s) if re.fullmatch("[가-힣]{2,4}", s) else s


def plate(m, x, y, w, h, one):
    """Name plate: title small, name very large, organization and logo in a line above."""
    title, name = (one + ["", ""])[:2]
    pad = min(w * .06, 6 * MM)
    org, logo = m.t("단체명"), logo_of(m)
    top = h * .2 if org or logo else 0
    if top:
        at = x + pad
        if logo:
            m.put_stamp(at + top * .6, y + pad * .5 + top * .55, "로고", top * .95)
            at += top * 1.4
        z = fitted(m, org, top * .5, x + w - pad - at)
        if org:
            m.put(at, y + pad * .5 + top * .55 - z * .67, org, z, False, COLORS["회색"])
    name = spread(name.strip())
    big = (h - top) * .5
    gap = big * .42 if title and name else 0
    wide = m.width(title, big * .52, True) + gap + m.width(name, big, True)
    k = min(1, (w - 2 * pad) / wide) if wide else 1
    if k < .62 and title:  # Long titles go above the name instead of making both small
        cy = y + top + (h - top) / 2
        a = fitted(m, title, big * .42, w - 2 * pad, True)
        b = fitted(m, name, big * .86, w - 2 * pad, True)
        middle(m, title, x, x + w, cy - b * .62, a, True)
        return middle(m, name, x, x + w, cy + a * .75, b, True)
    big, gap = big * k, gap * k
    left, cy = x + (w - wide * k) / 2, y + top * .8 + (h - top * .8) / 2
    if title:
        m.put(left, cy + big * .28 - big * .52 * .95, title, big * .52, True)
        left += m.width(title, big * .52, True) + gap
    m.put(left, cy - big * .67, name, big, True)


def logo_of(m):
    return bool(m.stamp.get("로고", (None,))[0] if isinstance(m.stamp, dict) else m.stamp)


def spine(m, x, y, w, h, one):
    """Label for the back of a binder. The title runs down the label; department and year stay readable from the front."""
    title, team, year, no = (one + [""] * 4)[:4]
    color = COLORS.get(m.v.get("색"))
    pad, band = max(3, w * .08), min(12 * MM, w * .55) if color else 0
    if color:
        for a in (y, y + h - band * .35):
            m.page.draw_rect(fitz.Rect(x + .2, a + .2, x + w - .2, min(a + (band if a == y else band * .35), y + h) - .2), color=None, fill=color)
    if color and year:
        middle(m, year, x, x + w, y + band / 2, fitted(m, year, band * .55, w - 2 * pad, True), True, (1, 1, 1))
        year = ""
    top, low = y + band + pad, y + h - band * .35 - pad
    most = (low - top) * .3  # On a short label the parts above and below leave room for the title
    if logo_of(m):
        side = min(w - 2 * pad, 22 * MM, most)
        m.put_stamp(x + w / 2, top + side / 2, "로고", side)
        top += side + pad
    for s, z in ((year, .26), (team, .2)):
        if s:
            z = fitted(m, max(s.split(), key=lambda x: m.width(x, 1, True)), min(w * z, 15, most / 4), w - 2 * pad, True)  # Several words may take several lines
            rs = m.rows(s, w - pad, z, True)[:3]
            for r in rs:
                middle(m, r, x, x + w, top + z * .7, z, True)
                top += z * 1.4
            top += pad
    if no:
        z = fitted(m, no, min(w * .4, 26, most / 2), w - 2 * pad, True)
        middle(m, no, x, x + w, low - z * .7, z, True)
        low -= z * 1.4 + pad
    s = title.strip()
    if not s:
        return
    room = low - top
    if m.v.get("텍스트 방향", "").startswith("눕혀"):
        z = fitted(m, s, w * .52, room * .96, True)
        cx, cy = x + w / 2, (top + low) / 2
        m.turned, m.angle = (cx, cy), -90
        m.put(cx - m.width(s, z, True) / 2, cy - z * .67, s, z, True)
        m.turned, m.angle = None, 180
        return
    steps = [1.12 if c != " " else .55 for c in s]
    z = min(w * .6, room * .98 / sum(steps))
    at = (top + low - z * sum(steps)) / 2
    for c, step in zip(s, steps):
        if c != " ":
            m.put(x + (w - m.width(c, z, True)) / 2, at + z * (step - 1.33) / 2, c, z, True)
        at += z * step


def index(m, x, y, w, h, one):
    """File label: name large, second line small."""
    name, more = (one + ["", ""])[:2]
    color = COLORS.get(m.v.get("색"))
    bar = min(4 * MM, w * .06) if color else 0
    if color:
        m.page.draw_rect(fitz.Rect(x + .2, y + .2, x + bar, y + h - .2), color=None, fill=color)
    pad = 2 * MM
    z = min(h * .36, 26)
    z = max(min(z, 7), fitted(m, name, z, w - bar - 2 * pad, True))  # A longer name takes several lines
    block(m, [(name, z, True, (0, 0, 0))] + ([(more, max(5, z * .55), False, (.25, .25, .25))] if more else []), x + bar + pad, x + w - pad, y + 2, y + h - 2)


def address(m, x, y, w, h, one):
    """Address label: address, name with the honorific, postal code."""
    from .forms import honor
    name, where, code = (one + [""] * 3)[:3]
    pad = min(4 * MM, h * .12)
    who = f"{name}  {honor(name)}".strip()
    z = min(11, h * .115)
    if m.v.get("보내는 사람"):
        s = m.t("보내는 사람")
        q = fitted(m, s, z * .68, w - 2 * pad)
        m.put(x + pad, y + pad * .7, s, q, False, (.3, .3, .3))
        y, h = y + q * 1.5, h - q * 1.5
    block(m, [(where, z, False, (0, 0, 0)), (who, fitted(m, who, z * 1.3, w - 2 * pad - 1, True), True, (0, 0, 0)), *([(code, z * 1.15, True, (0, 0, 0))] if code else [])], x + pad, x + w - pad, y + pad * .6, y + h - pad * .6, "left")


def tag(m, x, y, w, h, one):
    """Name tag: event above a thin line, name very large, department and role below."""
    name, team, role = (one + [""] * 3)[:3]
    k = min(w / 255, h / 142)
    top = "   ".join(s for s in (m.t("주최"), m.t("행사명")) if s)
    middle(m, top, x, x + w, y + 20 * k, fitted(m, top, 10.5 * k, w - 24, True), True)
    m.line(x + 12 * k, y + 34 * k, x + w - 12 * k, y + 34 * k, .7)
    say = "  ".join(name) if re.fullmatch("[가-힣]{2,4}", name) else name
    below = [(s, z * k) for s, z in ((team, 12), (role, 11)) if s]
    z = fitted(m, say, 30 * k, w - 24, True)
    tall = z * 1.3 + sum(q * 1.5 for _, q in below) + (5 * k if below else 0)
    at = y + 34 * k + max(3, (h - 34 * k - tall) / 2)
    middle(m, say, x, x + w, at + z * .65, z, True)
    at += z * 1.3 + 5 * k
    for s, q in below:
        middle(m, s, x, x + w, at + q * .7, fitted(m, s, q, w - 24))
        at += q * 1.5


def ticket(m, x, y, w, h, one):
    """Meal ticket, queue number or coupon with a running number."""
    n = one[0]
    no = "" if n == "" or m.v.get("번호 표시") == "표시 안 함" else f"{m.t('번호 앞 문구')}{n:0{int(min(number(m.v.get('번호 자릿수'), 3), 8))}d}"
    pad, title = 4 * MM, m.t("제목")
    if m.v.get("번호 표시") == "크게":  # Queue numbers: the number is the main thing
        middle(m, title, x, x + w, y + h * .17, fitted(m, title, h * .12, w - 2 * pad, True), True)
        middle(m, no, x, x + w, y + h * .5, fitted(m, no, h * .42, w - 2 * pad, True), True)
        return block(m, [(m.t("내용"), min(9, h * .08), False, (.2, .2, .2))], x + pad, x + w - pad, y + h * .74, y + h - 4)
    head = "  ".join(s for s in (m.t("발행처"), no and f"No. {no}") if s)
    z = fitted(m, head, min(9, h * .075), w - 2 * pad)
    m.put(x + pad, y + pad * .7, m.t("발행처"), z)
    if no:
        m.put(x + w - pad - m.width(f"No. {no}", z, True), y + pad * .7, f"No. {no}", z, True)
    foot = m.t("사용 기한: {사용 기한}") if m.t("사용 기한") else ""
    q = fitted(m, foot, min(8.5, h * .07), w - 2 * pad)
    block(m, [(title, fitted(m, title, h * .24, w - 2 * pad, True), True, (0, 0, 0)), (m.t("내용"), min(11, h * .085), False, (.15, .15, .15))], x + pad, x + w - pad, y + pad + z * 1.4, y + h - pad * .6 - q * 1.7)
    if foot:
        middle(m, foot, x, x + w, y + h - pad * .6 - q * .8, q)


def parking(m, x, y, w, h, one):
    pad, phone, say = 5 * MM, m.t("연락처"), m.t("안내 문구")
    middle(m, say, x, x + w, y + h * .2, fitted(m, say, h * .13, w - 2 * pad, True), True)
    middle(m, phone, x, x + w, y + h * .53, fitted(m, phone, h * .36, w - 2 * pad, True), True)
    s = "   ".join(s for s in (m.t("차량 번호"), m.t("이름이나 호수")) if s)
    middle(m, s, x, x + w, y + h * .84, fitted(m, s, h * .1, w - 2 * pad))


def sign(m, x, y, w, h, one):
    """Notice to put up on a door or wall in very large letters."""
    color = COLORS.get(m.v.get("색"), COLORS["검정"])
    pad = min(w, h) * .07
    m.page.draw_rect(fitz.Rect(x + pad * .55, y + pad * .55, x + w - pad * .55, y + h - pad * .55), color=color, width=max(1, min(w, h) * .008))
    kind = m.v.get("종류") or ""
    title = m.t("제목") or ("" if kind.startswith("직접") else m.w(kind))
    say, who = m.t("내용"), m.t("문의")
    low = y + h - pad * 1.2 - (min(w, h) * .05 if who else 0)
    title, z = lettering(m, title, min(w * .26, h * .3), w - 2.6 * pad, h * (.5 if say else .72))
    size2 = min(w, h) * .058
    block(m, [(title, z, True, color)] + ([(" ", size2 * .5, False, color), (say, size2, False, (0, 0, 0))] if say else []), x + pad * 1.2, x + w - pad * 1.2, y + pad * 1.1, low)
    if who:
        q = fitted(m, who, min(w, h) * .035, w - 2.6 * pad)
        middle(m, who, x, x + w, y + h - pad * 1.35, q, False, (.25, .25, .25))


def envelopes(m):
    """One page for each envelope, the size of the envelope itself."""
    from .forms import honor
    w, h = m.W, m.H
    rows = [r for r in m.v[m.form["list"]] if any(r)] or [[""] * 3]
    small = w > h  # Letter envelopes lie sideways, document envelopes stand upright
    k = 1 if small else 1.45
    for n, one in enumerate(rows):
        if n:
            m.new()
        name, where, code = (one + [""] * 3)[:3]
        pad = 11 * MM if small else 16 * MM
        half = w * (.46 if small else .62)
        y = pad
        if logo_of(m):
            m.put_stamp(pad + 7 * MM * k, y + 6 * MM * k, "로고", 12 * MM * k)
            y += 14 * MM * k
        for s, z, bold in ((m.t("보내는 사람"), 11 * k, True), (m.t("보내는 주소"), 9.5 * k, False), (m.t("보내는 우편번호"), 10 * k, False)):
            for r in m.rows(s, half - pad, z, bold) if s else ():
                m.put(pad, y, r, z, bold)
                y += z * 1.5
        x0, x1 = w * (.47 if small else .3), w - pad
        lines = [(where, 12.5 * k, False, (0, 0, 0)), (f"{name}  {honor(name)}".strip(), 16 * k, True, (0, 0, 0)), *([(code, 13 * k, True, (0, 0, 0))] if code else [])]
        if small:
            block(m, lines, x0, x1, max(h * .44, y + 6), h - pad, "left")
        else:
            block(m, lines, x0, x1, max(h * .5, y + 12), h * .82, "left")
    m.y = m.top


WAYS = {"plate": plate, "spine": spine, "index": index, "address": address, "tag": tag, "ticket": ticket, "parking": parking, "sign": sign}
