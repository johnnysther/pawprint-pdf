"""Finds the blanks to fill in on a PDF and decides where and how large to put the values."""
import re
from dataclasses import dataclass, field

import pymupdf as fitz

from . import fonts
from .engine import EditError, Ink, MM, Picture, Text, alone, drop_widgets, dump, forget_fields, opened, page_lines, stand
from .suggest import kind_of, parse_date
from .textedit import is_scan

_LABEL = re.compile(r"[가-힣A-Za-z]")
_NO = {"", "0", "false", "아니오", "아니요", "없음", "해당 없음", "-"}  # Words that mean a check box should be left empty
# Titles of an approval line. The cells below them are for stamping or signing, not for writing
_SIGNER = re.compile(r"(기안|작성|담당|검토|심사|확인|승인|결재|전결|합의|협조)자?|(총무|부서|팀|실|과|차|부|국|처|소|원|관|센터|본부|지점|사무국|위원)장|주임|대리|간사|이사|상무|전무|부?사장|부?회장|대표(이사)?|담임목사|목사|총무")
_STAMP = re.compile(r"\(\s*(인|서명|날인|서명\s*또는\s*인|서명\s*또는\s*날인|인\s*또는\s*서명)\s*\)")


@dataclass
class Blank:
    page: int
    rect: tuple
    label: str
    kind: str
    parts: list = field(default_factory=list)  # A field written in separate parts, such as year, month and day
    size: float = 0
    align: str = "left"
    year: int = 0  # Year already printed in a date field
    own: int = 0  # Unique number of a field the user added. 0 for those the program found
    cell: bool = False  # Whether it is a cell that a seal/stamp or signature must not overflow. Not for places stamped over text such as the seal mark
    fill: str = ""  # Value filled in automatically from a registered form. Written like {company name}, and "-" means do not fill automatically

    @property
    def key(self):
        """Name that identifies a field. Recorded in the group of the filled value."""
        return f"{self.page}:{self.rect[0]:.0f}:{self.rect[1]:.0f}" + (f":{self.own}" if self.own else "")


def _once(cs):
    """Some PDFs print the same character twice at almost the same position. Keep only one."""
    seen, all_, out = {}, {}, []  # seen is {(character, x cell, y cell): positions}. The page is split into 8pt cells and only nearby cells are checked, so the screen does not freeze on pages where one character, as in dotted lines, appears thousands of times
    for c in cs:
        x, y, k, s = c["o"].x, c["o"].y, c["size"] * .4, c["c"]
        if k < 100:
            near = (p for i in range(int((x - k) // 8), int((x + k) // 8) + 1) for j in range(int((y - k) // 8), int((y + k) // 8) + 1) for p in seen.get((s, i, j), ()))
        else:
            near = all_.get(s, ())
        if any(abs(x - a) < k and abs(y - b) < k for a, b in near):
            continue
        seen.setdefault((s, int(x // 8), int(y // 8)), []).append((x, y))
        all_.setdefault(s, []).append((x, y))
        out.append(c)
    return out


def _rows(page):
    """Gathers characters at the same height into one line. They count as one line even when wide blanks separate them."""
    cs = _once([c for ln in page_lines(page) for c in ln if not c["c"].isspace() and abs(ln[0]["dir"][0] - 1) < .01])
    cs.sort(key=lambda c: (round(c["o"].y), c["r"].x0))
    out = []
    for c in cs:
        if out and abs(out[-1][-1]["o"].y - c["o"].y) < c["size"] * .25:
            out[-1].append(c)
        else:
            out.append([c])
    for r in out:
        r.sort(key=lambda c: c["r"].x0)
    return out


def _scan_lines(page):
    """Finds the horizontal and vertical table lines in a scanned image."""
    import numpy as np
    dpi, k = 100, .72
    pm = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY, alpha=False)
    a = np.frombuffer(pm.samples, "uint8").reshape(pm.height, pm.stride)[:, :pm.width] < 150
    out = []
    for m, flip in ((a, False), (a.T, True)):
        m = m | np.roll(m, 1, 1) | np.roll(m, 1, 0)
        last = []
        for y in np.where(m.sum(1) > 40)[0]:
            d = np.diff(np.concatenate(([0], m[y].astype("int8"), [0])))
            s, e = np.where(d == 1)[0], np.where(d == -1)[0]
            now = []
            for x0, x1 in zip(s, e):
                if x1 - x0 < (22 if flip else 45):
                    continue
                near = next((q for q in last if q[2] >= y - 3 and q[0] < x1 and x0 < q[1]), None)
                if near:
                    near[0], near[1], near[2] = min(near[0], x0), max(near[1], x1), y
                    now.append(near)
                else:
                    q = [x0, x1, y, y]
                    now.append(q)
                    out.append((q, flip))
            last = [q for q in last if q[2] >= y - 3 and q not in now] + now
    lines = []
    for (x0, x1, y1, y0), flip in out:
        if y1 - y0 > 8:  # A thick blob is a character or a picture
            continue
        y = (y0 + y1) / 2 * k
        p, q = (x0 * k, y), (x1 * k, y)
        lines.append((p[::-1], q[::-1]) if flip else (p, q))
    flat = [(p, q) for p, q in lines if p[1] == q[1]]
    # Keep only vertical lines whose both ends touch horizontal lines, so that the vertical strokes of characters do not get mixed in
    touch = lambda x, y: any(abs(p[1] - y) < 4 and p[0] - 4 < x < q[0] + 4 for p, q in flat)
    return flat + [(p, q) for p, q in lines if p[1] != q[1] and touch(*p) and touch(*q)]


def _clean(s):
    return re.sub(r"\s+", " ", s).strip(" :：*")


def _cells(page):
    """Builds a cell list [(rectangle, text, row, column)] for each table and returns them all."""
    if len(page.read_contents() or b"") > 400_000:  # Do not look for tables on pages with too many lines, such as drawings
        return []
    if page.rotation and page.cropbox != page.mediabox:  # The engine forgets the cropped area after finding tables on a rotated page. Search a copy so the document shown on screen does not change
        data, n = alone(page)
        with opened(stand(data, [n])) as d:
            return _cells(d[n])
    kw = {}
    if is_scan(page):
        kw = {"add_lines": _scan_lines(page)}
        if not 4 <= len(kw["add_lines"]) <= 400:
            return []
    chars = [((c["r"].x0 + c["r"].x1) / 2, (c["r"].y0 + c["r"].y1) / 2, c["c"]) for c in _once([c for ln in page_lines(page) for c in ln])]
    out = []
    for t in page.find_tables(**kw).tables:
        got = []
        for r, row in enumerate(t.rows):
            for c, b in enumerate(row.cells):
                if b:
                    b = fitz.Rect(b)
                    got.append((b, "".join(s for x, y, s in chars if b.x0 <= x < b.x1 and b.y0 <= y < b.y1), r, c))
        out.append(got)
    return out


_COMMON = ["성명", "이름", "주소", "연락처", "전화번호", "휴대전화", "생년월일", "주민등록번호", "사업자등록번호", "회사명", "상호", "대표자", "소속",
           "직위", "부서", "이메일", "계좌번호", "금액", "작성일", "신청일", "신청인", "담당자", "비고"]


def _fix(label):
    """Corrects a cell label that character recognition got wrong by a character or two to a common label."""
    from difflib import get_close_matches
    s = re.sub(r"\s", "", label)
    return (get_close_matches(s, _COMMON, 1, .66) or [label])[0] if kind_of(s) == "text" and len(s) >= 3 else label


def has_ink(page, r, pm=None):
    """Checks whether something is written in a cell on an image."""
    r = fitz.Rect(r) + (3, 3, -3, -3)
    if r.is_empty:
        return True
    pm = page.get_pixmap(clip=r, dpi=72, colorspace=fitz.csGRAY, alpha=False)
    return sum(v < 140 for v in pm.samples) > 6


def _rules(page):
    """Horizontal lines [(x0, x1, y)] drawn on the page and the colored rectangles."""
    lines, fills = [], []
    if len(page.read_contents() or b"") > 400_000:
        return lines, fills
    m = page.rotation_matrix
    for d in page.get_drawings():
        r = fitz.Rect(d["rect"]) * m
        if r.width >= 36 and r.height <= 2.2:
            lines.append((r.x0, r.x1, (r.y0 + r.y1) / 2))
        elif d["type"] in ("f", "fs") and 10 < r.height < 60 and r.width > 20:
            fills.append(r)
            lines.append((r.x0, r.x1, r.y1))
        if d["type"] in ("s", "fs"):
            for it in d["items"]:
                if it[0] == "l":
                    a, b = it[1] * m, it[2] * m
                    if abs(a.y - b.y) < 1 and abs(a.x - b.x) >= 36:
                        lines.append((min(a.x, b.x), max(a.x, b.x), a.y))
                elif it[0] == "re":
                    q = fitz.Rect(it[1]) * m
                    if q.width >= 36:
                        lines += [(q.x0, q.x1, q.y0), (q.x0, q.x1, q.y1)]
    lines.sort(key=lambda v: (round(v[2]), v[0]))
    out = []
    for x0, x1, y in lines:  # Join a line broken at each cell into one
        if out and abs(out[-1][2] - y) < 1.2 and x0 <= out[-1][1] + 2.5:
            out[-1] = (out[-1][0], max(out[-1][1], x1), out[-1][2])
        else:
            out.append((x0, x1, y))
    return out, fills


def _chunks(cs):
    """Splits a line at wide gaps. [(x0, y0, x1, y1, text, font size, baseline)]"""
    out, cur = [], []
    for c in cs + [None]:
        if cur and (c is None or c["r"].x0 - cur[-1]["r"].x1 > max(cur[-1]["size"] * 1.7, 9)):
            out.append((cur[0]["r"].x0, min(x["r"].y0 for x in cur), cur[-1]["r"].x1, max(x["r"].y1 for x in cur),
                        "".join(x["c"] for x in cur), cur[0]["size"], cur[0]["o"].y))
            cur = []
        if c:
            cur.append(c)
    return out


def _is_label(s):
    k = kind_of(s)
    return bool(_LABEL.search(s)) and not re.search(r"\d", s) and k != "stamp" and (k != "text" or bool(re.search(r"(명|수|호|처|자|란)$", s)))


def _lined(page, rows, add, heads=()):
    """Finds blanks in underline-only fields, tables without a right border and underlines within sentences. heads are the table header cells; space inside them is
    not treated as a blank."""
    lines, fills = _rules(page)
    every = [k for cs in rows for k in _chunks(cs)]
    for x0, y0, x1, y1, s, size, base in every:
        lb, kind = _clean(s), kind_of(s)
        if any(h.contains(fitz.Point((x0 + x1) / 2, (y0 + y1) / 2)) for h in heads):
            continue
        right = [k for k in every if k[0] >= x1 and k[1] < y1 - 1 and k[3] > y0 + 1]
        nx = min(right, key=lambda k: k[0], default=None)
        if kind == "name" and nx and _STAMP.search(nx[4]) and nx[0] - x1 > size * 3 and len(lb) <= 12:
            add((x1 + 6, y0, nx[0] - 4, y1), lb, kind, size=size)
            continue
        if len(lb) > 16 or not _is_label(lb) or lb in ("회사", "회원") or kind == "text" and len(right) + sum(k[2] <= x0 and k[1] < y1 - 1 and k[3] > y0 + 1 for k in every) >= 3:
            continue
        if nx and not _is_label(_clean(nx[4])) and kind_of(nx[4]) != "stamp":  # A value is already written next to it
            continue
        under = [r for r in lines if r[0] <= x0 + 6 and r[1] > x1 + 40 and base - 1 < r[2] < base + size * 2.6]
        if not under:
            continue
        r = min(under, key=lambda v: v[2])
        box = next((f for f in fills if f.x0 <= x0 + 1 and f.x1 >= x1 - 1 and f.y0 <= base <= f.y1), None)
        end = min(r[1], *([nx[0] - 6] if nx else [r[1]]))
        if nx:  # If the next cell label is inside a colored rectangle, stop before the rectangle
            b2 = next((f for f in fills if f.x0 <= nx[0] + 1 and f.x1 >= nx[2] - 1 and f.y0 <= nx[6] <= f.y1), None)
            end = min(end, b2.x0 - 4) if b2 else end
        start = max(x1 + 8, box.x1 + 4 if box else 0)
        if end - start < max(30, size * 3.5):
            continue
        above = max((v[2] for v in lines if v[2] < y0 + 2 and v[0] <= start + 5 and v[1] >= end - 5), default=y0 - 4)
        add((start, max(above + 1, y0 - 6), end, r[2] - 1), lb, kind, size=min(size, 11))
    for x0, x1, y in lines:  # Underline within a sentence
        if 40 <= x1 - x0 <= 280:
            row = next((cs for cs in rows if -3 < y - cs[0]["o"].y < 6), None)
            if row and not any(c["r"].x1 > x0 + 1 and c["r"].x0 < x1 - 1 for c in row):
                before = [k for k in _chunks(row) if k[2] <= x0 + 3]
                if before and x0 - before[-1][2] < 24:
                    lb = _clean(re.sub(r"^.*?([가-힣A-Za-z]{2,10})\W*$", r"\1", before[-1][4]))[-10:]
                    c = row[0]
                    add((x0 + 2, y - c["size"] * 1.35, x1 - 2, y), lb, kind_of(lb), size=c["size"], align="center")


def detect(page, every=False):
    """Fields found on the page. With every, fields are kept even when many have names that do not tell what to write."""
    n, out, scan = page.number, [], is_scan(page)

    def add(rect, label, kind, **k):
        r = fitz.Rect(rect)
        least = 4 if kind == "check" else 8
        if r.width < least or r.height < min(6, least) or any(abs(r & fitz.Rect(b.rect)) > min(abs(r), abs(fitz.Rect(b.rect))) * .25 for b in out):
            return
        out.append(Blank(n, tuple(r), label, kind, **k))

    for w in page.widgets() or []:
        if w.field_type in (fitz.PDF_WIDGET_TYPE_TEXT, fitz.PDF_WIDGET_TYPE_COMBOBOX):
            lb = _clean(w.field_label or w.field_name or "입력란")
            add(w.rect * page.rotation_matrix, lb, kind_of(lb))
    real = len(out)  # Up to here are the form fields originally in the PDF
    rows = _rows(page)
    for cs in rows:
        s = "".join(c["c"] for c in cs)
        for m in re.finditer("년월일", s):  # A date with the numbers left blank
            y, mo, d = cs[m.start():m.end()]
            size = y["size"]
            gap1, gap2 = mo["r"].x0 - y["r"].x1, d["r"].x0 - mo["r"].x1
            if min(gap1, gap2) < size * .7 or max(gap1, gap2) > size * 9:
                continue
            x0, short, year = y["r"].x0 - max(size * 2.6, min(gap1, size * 4)), False, 0
            i = m.start()
            if i >= 2 and s[i - 2:i] == "20" and y["r"].x0 - cs[i - 1]["r"].x1 > size * .5:
                x0, short = cs[i - 1]["r"].x1, True
            elif i and y["r"].x0 - cs[i - 1]["r"].x1 < size * .7 and s[i - 1].isdigit():
                x0 = y["r"].x0  # If the year is already printed, write only the month and day
                year = int(re.search(r"\d+$", s[:i])[0][-4:])
            elif i:
                x0 = max(x0, cs[i - 1]["r"].x1 + 1)
            t, b = y["r"].y0, y["r"].y1
            add((x0, t, d["r"].x1, b), "날짜", "date", size=size, year=year,
                parts=[(x0, t, y["r"].x0, b, short), (y["r"].x1, t, mo["r"].x0, b, False), (mo["r"].x1, t, d["r"].x0, b, False)])
        for m in _STAMP.finditer(s):
            r = fitz.Rect(cs[m.start()]["r"])
            r |= cs[m.end() - 1]["r"]
            add(r, "도장", "stamp")
        for c in cs:
            if c["c"] in "□☐" or scan and c["c"] == "口" and c is cs[0]:
                add(c["r"], "체크", "check")
    right = page.rect.width - 40
    for cs in rows:  # A field after "Name:" that is empty or underlined
        for i, c in enumerate(cs):
            if c["c"] in ":：" and i:
                a, k = i, i - 1
                while k >= 0 and cs[k + 1]["r"].x0 - cs[k]["r"].x1 < c["size"] * 1.6 and i - k <= 14 and _LABEL.match(cs[k]["c"]):
                    a, k = k, k - 1
                lb = _clean("".join(x["c"] for x in cs[a:i]))
                nx = next((x for x in cs[i + 1:] if x["c"] != "_"), None)
                x1 = nx["r"].x0 - 4 if nx else min(right, c["r"].x1 + 220)
                if lb and kind_of(lb) != "text" and x1 - c["r"].x1 > c["size"] * 3:
                    add((c["r"].x1 + 3, c["r"].y0, x1, c["r"].y1), lb, kind_of(lb), size=c["size"])
        i = 0
        while i < len(cs):
            j = i
            while j < len(cs) and cs[j]["c"] == "_":
                j += 1
            if j - i >= 4:
                a = i - 1
                while a >= 0 and i - a <= 10 and _LABEL.match(cs[a]["c"]):
                    a -= 1
                lb = _clean("".join(x["c"] for x in cs[a + 1:i])) or "입력란"
                add((cs[i]["r"].x0, cs[i]["r"].y0, cs[j - 1]["r"].x1, cs[i]["r"].y1), lb, kind_of(lb), size=cs[i]["size"])
            i = max(j, i + 1)
    heads, signs = [], 0
    number = re.compile(r"[-+△▲(]?\d[\d,.]*\)?\s*(%|[가-힣㎡]{1,2})?").fullmatch
    for cells in _cells(page):
        at = {(r, c): (b, _clean(t)) for b, t, r, c in cells}
        beside = lambda r, cs: next((at[r, k][1] for k in cs if (r, k) in at), None)  # Text of the next cell. "" if empty, None if there is no cell
        wide = max(c for _, c in at) + 1 if at else 0
        # A cell with nothing to its right and no text to its left is the name of its row. It is not used as the title of the cell below
        names = {(r, c) for (r, c), (_, t) in at.items() if t and beside(r, range(c + 1, wide)) == "" and not beside(r, range(c - 1, -1, -1))}
        heads += [b for (r, c), (b, t) in at.items() if t and (r, c) not in names and at.get((r + 1, c), (0, "-"))[1] == ""]
        body = [bool(number(t)) for (r, c), (_, t) in at.items() if r and c]
        full = sum(body) > len(body) * .7  # A table with almost all numbers filled in
        for (r, c), (b, t) in sorted(at.items()):
            if t or b.height < 9 or b.width < 18 or scan and has_ink(page, b):
                continue
            # If numbers are already written in the same column and row, it is a cell left empty in a data table, not a document to fill in. The first column may be numbering, so it is ignored
            some = sum(bool(number(x)) for (k, j), (_, x) in at.items() if j == c)
            if some > (1 if full else 2) and any(number(x) for (k, j), (_, x) in at.items() if k == r and j):
                continue
            if _to_sign(at, r, c, b):
                add(b + (3, 2, -3, -2), at[r - 1, c][1].replace(" ", ""), "stamp", cell=True)
                signs += 1
                continue
            left = beside(r, range(c - 1, -1, -1)) or ""
            top = next((at[k, c][1] for k in range(r - 1, -1, -1) if (k, c) in at and at[k, c][1] and (k, c) not in names), "")
            left, top = (x if _LABEL.search(x) and len(x) <= 24 else "" for x in (left, top))
            if kind_of(top) == "stamp" and not re.sub(r"서명|날인|또는|[란인\s()]", "", top):  # In a signature list with printed names, call it 'Signature' rather than the person's name on the left
                left = ""
            lb = left or top
            if not lb:
                continue
            lb = _fix(lb) if scan else lb
            kind, col = kind_of(lb), kind_of(top)
            if left and not re.search("일금|원정?$", top) and (kind == "text" and col != "stamp" and not re.search("비고|적요|사유", lb) or col == "money" and re.search("(수당|비|료|금|..급|이자)$", lb)):
                kind = col  # If the row name alone, such as meal or position allowance, does not tell what to write, follow the column title. Contacts and account numbers stay as they are even in an amount column
            size = max(8, min(11, b.height * .5))
            add(b + (4, 1, -4, -1), re.sub(r"(?<=[가-힣]) (?=[가-힣]\b)", "", lb), kind, size=size, cell=kind == "stamp")
    if not scan:
        _lined(page, rows, add, heads)
    plain = [b for b in out if b.kind == "text"]
    if not every and (len(out) - len(plain) - signs < 2 or len(plain) > 14):  # Without cells such as name or address, treat it as a data table rather than an application form
        out = [b for i, b in enumerate(out) if i < real or b.kind != "text"]
    out.sort(key=lambda b: (round(b.rect[1] / 6), b.rect[0]))
    return out


def detect_all(data, limit=30):
    with opened(data) as d:
        got = [b for p in list(d)[:limit] for b in detect(p)]
    return number(got)


def for_form(data, limit=30):
    """Fields of a document to be registered as a form. A date is named after the next cell, and dates written row by row in a table are numbered so each is filled
    separately."""
    out = []
    with opened(data) as d:
        for p in list(d)[:limit]:
            got, at = detect(p, True), {}
            for cells in _cells(p):
                at.update({tuple(b): next((t for x, t, i, j in sorted(cells, key=lambda k: -k[3]) if i == r and j < c and t.strip()), "") for b, _, r, c in cells})
            inside = {}
            for b in got:
                if b.label == "날짜":
                    mid = (fitz.Rect(b.rect).tl + fitz.Rect(b.rect).br) / 2
                    if r := next((r for r, t in at.items() if _LABEL.search(_clean(t)) and fitz.Rect(r).contains(mid)), None):
                        inside.setdefault(r, []).append(b)
            for r, bs in inside.items():
                for i, b in enumerate(bs):  # Two dates in one cell are a start and end date, as in a leave period
                    b.label = _clean(at[r]) + ("" if len(bs) == 1 else (" 시작일", " 종료일")[i] if len(bs) == 2 else f" {i + 1}")
            rows = [b for b in got if b.label == "날짜" and not b.parts]
            if len(rows) > 1:
                n = sum(x.label.startswith("날짜 ") for x in out)
                for i, b in enumerate(rows, n + 1):
                    b.label, b.fill = f"날짜 {i}", "-"
            out += got
    return number(out)


def _to_sign(at, r, c, b):
    """Whether it is a cell in an approval line for stamping or signing: there is a title such as 'Staff' or 'Review' right above, and no blank cell continues below."""
    flat = lambda k: re.sub(r"\s", "", at[k][1]) if k in at else ""
    if not _SIGNER.fullmatch(flat((r - 1, c))) or b.height < 20 or b.width > b.height * 5 or at.get((r + 1, c), (0, "-"))[1] == "":
        return False
    if any(re.fullmatch(r"결재란?", flat(k)) for k in at):
        return True
    heads = [flat(k) for k in at if k[0] == r - 1 and at[k][1]]
    return len(heads) > 1 and all(map(_SIGNER.fullmatch, heads))


def number(bl):
    """Cells with the same name are numbered so each is filled separately. 'Date' and 'Seal' are filled together, so they are not numbered. Names that differ only in
    spacing count as the same, as when finding roster columns."""
    seen, flat = set(), lambda s: re.sub(r"\s", "", s)
    for b in bl:
        if b.fill:  # A name the user chose at registration. Same name, same content
            seen.add(flat(b.label))
            continue
        if b.kind not in ("date", "stamp") or b.label not in ("날짜", "도장"):
            name, n = b.label, 1
            while flat(b.label) in seen:
                n += 1
                b.label = f"{name} {n}"
        seen.add(flat(b.label))
    return bl


def empty(data, used):
    """If a field being newly filled (used) already has a saved value or default value, delete that field. Otherwise the old value shows over the new one."""
    from .ops import has_default
    if not used:
        return data
    with opened(data) as d:
        hit = False
        for n in {b.page for b in used}:
            page = d[n]

            def old(w):
                r = fitz.Rect(w.rect) * page.rotation_matrix
                return w.field_type in (fitz.PDF_WIDGET_TYPE_TEXT, fitz.PDF_WIDGET_TYPE_COMBOBOX) and (str(w.field_value or "").strip() or has_default(w)) and any(b.page == n and abs(r & fitz.Rect(b.rect)) > abs(r) * .5 for b in used)
            hit |= drop_widgets(page, old)
        if not hit:
            return data
        forget_fields(d)
        return dump(d)


def items_for(b, value, font="맑은 고딕", image=None, mm=18):
    """What is needed to put a value in a blank. Wraps if longer than the field, and shrinks the characters if it still overflows."""
    r = fitz.Rect(b.rect)
    if b.kind == "stamp":
        if not image:
            return []
        from PIL import Image
        import io
        w0, h0 = Image.open(io.BytesIO(image)).size
        w = mm * MM
        if b.cell or r.width > 30 and r.height > 22:  # A stamp or signature placed inside a cell, rather than over the seal mark, is shrunk so it stays within the cell
            w = min(w, r.width * .94, r.height * .94 * w0 / h0)
        h, c = w * h0 / w0, (r.tl + r.br) / 2
        return [Picture(b.page, c.x - w / 2, c.y - h / 2, w, h, image, stamp=True)]
    if b.kind == "check":
        if str(value or "").strip().lower() in _NO:
            return []
        if max(r.width, r.height) > min(r.width, r.height) * 1.5:  # In a long place such as a table cell, put it at square size in the middle
            k, c = min(r.width, r.height, 16) / 2, (r.tl + r.br) / 2
            r = fitz.Rect(c.x - k, c.y - k, c.x + k, c.y + k)
        w, h = r.width, r.height
        return [Ink(b.page, [(r.x0 + w * .15, r.y0 + h * .55), (r.x0 + w * .42, r.y0 + h * .82), (r.x0 + w * .95, r.y0 + h * .1)],
                    "#000000", max(1.2, w * .13))]
    value = str(value or "").strip()
    if not value:
        return []
    if b.kind == "money" and re.fullmatch(r"[1-9]\d{3,}\s*원?", value):  # Add thousands separators to amounts as the basic forms do. Numbers starting with 0 are left as they are
        value = re.sub(r"\d+", lambda m: f"{int(m[0]):,}", value)
    key = fonts.by_menu(font)
    if b.parts:
        d = split_date(value)
        if not d:
            return []
        if b.year and b.year % 100 != d.year % 100:
            raise EditError(f"'{b.label}'에는 {b.year}년이 인쇄되어 있습니다. 날짜는 {b.year}년으로 입력하세요.")
        out = []
        for (x0, y0, x1, y1, short), s in zip(b.parts, (d.year, d.month, d.day)):
            if x1 - x0 < 3:
                continue
            s = f"{s % 100:02d}" if short else str(s)
            w = fonts.width(s, *key) * b.size
            x = (x0 + x1 - w) / 2 if not short else x0 + 1
            out.append(Text(b.page, max(x0, x), y1 - b.size * (fonts.ascent(*key) + .22), s, font, b.size))
        return out
    size = b.size or max(8, min(11, r.height * .62))
    while True:
        rows = wrap(value, r.width, size, key)
        if len(rows) * size * 1.35 <= max(r.height, size * 1.4) or size <= 6:
            break
        size -= .5
    if len(rows) > 1 and len(rows) * size * 1.35 > r.height + size:
        raise EditError(f"'{b.label}' 입력란에 내용이 모두 들어가지 않습니다. 내용을 줄여서 입력하세요.")
    y = r.y0 + (r.height - len(rows) * size * 1.35) / 2
    if b.align == "left":
        return [Text(b.page, r.x0, y, "\n".join(rows), font, size)]
    out = []
    for i, s in enumerate(rows):
        w = fonts.width(s, *key) * size
        out.append(Text(b.page, r.x1 - w if b.align == "right" else (r.x0 + r.x1 - w) / 2, y + i * size * 1.35, s, font, size))
    return out


def split_date(s):
    """Date to put into fields split into year, month and day. Six digits such as 450302 are not accepted because 1945 and 2045 cannot be told apart."""
    return None if re.fullmatch(r"\s*\d{6}\s*", str(s)) else parse_date(s)


def unwrap(rows, width, size, key):
    """Rejoins the lines split by wrap. If there was room left for the next word, the break was made by hand."""
    wide = lambda s: fonts.width(s, *key) * size > width
    out = rows[0]
    for a, b in zip(rows, rows[1:]):
        first = (b.split() or [""])[0]
        out += ("\n" if not first or not a or not wide(f"{a} {first}") else "" if wide((a.split() or [""])[-1] + first) else " ") + b
    return out


_WORD = re.compile(r"\S*?(?:\d{2,4}\. \d{1,2}\. \d{1,2}\.|\d{1,2}월 \d{1,2}일)\S*\s*|\S+\s*|\s+")


def _split(para, width, size, key):
    """Splits into units where a line may break. A date such as 2027. 1. 15. or the 15th of January stays in one piece if it fits the width."""
    for word in _WORD.findall(para):
        yield from [word] if " " not in word.strip() or fonts.width(word.rstrip(), *key) * size <= width else re.findall(r"\S+\s*|\s+", word)


def wrap(text, width, size, key):
    """Wraps by word, and breaks by character only when one word is longer than the field."""
    out = []
    for para in str(text).split("\n"):
        cur = ""
        for word in _split(para, width, size, key):
            if cur and fonts.width((cur + word).rstrip(), *key) * size > width:
                out.append(cur.rstrip())
                cur = ""
            cur += word
            if fonts.width(cur.rstrip(), *key) * size > width:  # Measure the width only once per character so long text is wrapped quickly
                a, w = 0, 0
                for i, c in enumerate(cur.rstrip()):
                    n = fonts.width(c, *key) * size
                    if i > a and w + n > width:
                        out.append(cur[a:i])
                        a, w = i, 0
                    w += n
                cur = cur[a:]
        out.append(cur.rstrip())
    return out
