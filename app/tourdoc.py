"""Sample files opened by the tutorial. All content is made up; no real person or company information goes in."""
import io
import math
from functools import cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import fonts
from .engine import fitz

W, H = 595, 842
MAIN = "강의실 사용 신청서.pdf"
CHANGED = "강의실 사용 신청서 (변경본).pdf"
MORE = "추가 안내.pdf"
COVER = "표지.pdf"
STAMP, SIGN, PHOTO = "도장.png", "서명.png", "사진.jpg"
INK, SOFT, RED, LINE = (.09, .13, .17), (.34, .39, .45), (.8, .13, .15), (.62, .67, .73)

# Spots the tutorial points at. {name: (page, (left, top, right, bottom))}. In MAIN coordinates
PLACES = {
    "신청서 제목": (0, (190, 84, 405, 118)),
    "성명": (0, (160, 140, 300, 172)),
    "연락처": (0, (160, 172, 523, 204)),
    "도장 위치": (0, (462, 484, 522, 526)),
    "빈 곳": (0, (72, 612, 330, 652)),
    "아래 빈 곳": (0, (72, 690, 330, 740)),
    "신청 날짜": (0, (232, 437, 363, 453)),
    "서명 위치": (0, (350, 482, 470, 520)),
    "안내 첫 문장": (1, (72, 126, 420, 146)),
    "제출 기한": (1, (72, 152, 272, 167)),
    "이용 수칙": (1, (72, 197, 133, 216)),
    "음식물 문장": (1, (72, 248, 315, 263)),
    "전화번호": (1, (148, 414, 234, 432)),
    "계좌번호": (1, (206, 438, 300, 456)),
    "요금표 링크": (1, (72, 540, 230, 558)),
    "웹 링크": (1, (72, 566, 262, 584)),
    "요금표": (2, (72, 130, 523, 290)),
    "사진": (3, (97, 130, 497, 390)),
    "사진 속 얼굴": (3, (250, 196, 326, 282)),
    "사진 속 옷": (3, (258, 310, 320, 380)),
    "스캔한 글": (4, (72, 120, 523, 400)),
}


def _t(x, y, s, size=11, bold=False, color=INK, middle=False):
    """One piece of text to put on a page. y is the baseline and x is the left edge or the center (middle) of the text."""
    return x, y, s, size, bold, color, middle


@cache
def _face(bold):
    """Font shared by the sample documents. Making a font for each sentence takes several seconds."""
    with fitz.open() as d:
        cs = {c for draw in PAGES for _, _, s, *_ in draw(d.new_page(width=W, height=H)) for c in s}
    return fonts.small("".join(sorted(cs)), *fonts.by_menu("맑은 고딕", bold))


def _add(d, draw):
    """Appends the page drawn by draw to the end of d. draw draws lines and images and yields text as _t."""
    p = d.new_page(width=W, height=H)
    for x, y, s, size, bold, color, middle in draw(p):
        if s:
            w = fitz.TextWriter(p.rect)
            w.append((x - fonts.width(s, *fonts.by_menu("맑은 고딕", bold)) * size / 2 if middle else x, y), s, _face(bold), size)
            w.write_text(p, color=color)
    return p


def _grid(page, xs, ys, skip=()):
    """Table lines. skip lists (vertical line number, row number) where no line is drawn."""
    for y in ys:
        page.draw_line((xs[0], y), (xs[-1], y), LINE, .8)
    for i, x in enumerate(xs):
        for j, (a, b) in enumerate(zip(ys, ys[1:])):
            if (i, j) not in skip:
                page.draw_line((x, a), (x, b), LINE, .8)


def _form(p):
    """Application form. Has fields, check marks, a date and a spot for a seal."""
    yield _t(W / 2, 110, "강의실 사용 신청서", 20, True, middle=True)
    xs, ys = (72, 160, 300, 380, 523), (140, 172, 204, 236, 300)
    for y0, y1 in zip(ys, ys[1:]):
        p.draw_rect((xs[0], y0, xs[1], y1), color=None, fill=(.95, .96, .98))
    p.draw_rect((xs[2], ys[0], xs[3], ys[1]), color=None, fill=(.95, .96, .98))
    _grid(p, xs, ys, {(i, j) for i in (2, 3) for j in (1, 2, 3)})
    for x, y, s in ((116, 160, "성명"), (340, 160, "생년월일"), (116, 192, "연락처"), (116, 224, "주소"), (116, 272, "사용 목적")):
        yield _t(x, y, s, 10.5, middle=True)
    yield _t(72, 340, "□ 이용 수칙을 확인했습니다.", 11)
    yield _t(W / 2, 400, "위와 같이 강의실 사용을 신청합니다.", 12, middle=True)
    yield _t(W / 2, 450, "2026년        월        일", 12, middle=True)
    yield _t(300, 510, "신청인 :", 12)
    yield _t(480, 510, "(인)", 12)
    yield _t(W / 2, 568, "가나다 주식회사 귀중", 14, True, middle=True)


def _guide(p, new=False):
    """Notice. Has personal information and a link. If new, two sentences are changed so it can be compared."""
    yield _t(72, 100, "강의실 이용 안내", 18, True)
    ls = ["강의실은 평일 오전 9시부터 오후 6시까지 이용할 수 있습니다.", "사용일 3일 전까지 신청서를 제출하세요.", "", "이용 수칙",
          "1. 사용한 책상과 의자는 원래 위치에 정리하세요.", "2. 음식물은 지정된 장소에서만 드실 수 있습니다.", "3. 냉난방기와 조명은 퇴실하기 전에 끄세요.", "",
          "예약을 변경하거나 취소하려면 하루 전까지 담당자에게 연락하세요.", "이용 요금은 사용일 전날까지 아래 계좌로 입금하세요."]
    if new:
        ls[0], ls[5] = "강의실은 평일 오전 9시부터 오후 9시까지 이용할 수 있습니다.", "2. 음식물은 반입할 수 없습니다."
    for i, s in enumerate(ls):
        yield _t(72, 140 + i * 24, s, 14 if s == "이용 수칙" else 11, s == "이용 수칙")
    for y, a, b in ((404, "담당자", "홍길동"), (428, "전화번호", "010-0000-0000"), (452, "입금 계좌", "가나다은행 000-000-000000"), (476, "이메일", "hong@example.com")):
        yield _t(72, y, a, 11, color=SOFT)
        yield _t(152, y, b, 11)
    yield _t(72, 554, "3페이지의 요금표 보기", 11, color=(.11, .36, .75))
    yield _t(72, 580, "https://www.example.com", 11, color=(.11, .36, .75))


def _new_guide(p):
    return _guide(p, True)


def _prices(p):
    yield _t(72, 100, "강의실 요금표", 18, True)
    rows = [("강의실", "수용 인원", "오전", "오후"), ("가 강의실", "20명", "50,000", "70,000"), ("나 강의실", "35명", "80,000", "110,000"), ("다 강의실", "60명", "130,000", "180,000"), ("대강당", "120명", "250,000", "320,000")]
    xs, ys = (72, 200, 310, 416, 523), [130 + 32 * i for i in range(len(rows) + 1)]
    p.draw_rect((xs[0], ys[0], xs[-1], ys[1]), color=None, fill=(.93, .95, .98))
    _grid(p, xs, ys)
    for r, y in zip(rows, ys):
        for i, s in enumerate(r):
            yield _t((xs[i] + xs[i + 1]) / 2, y + 20, s, 10.5, y == ys[0], middle=True)
    yield _t(72, 316, "단위: 원, 부가가치세 포함", 10, color=SOFT)


def _pictures(p):
    yield _t(72, 100, "강의실 사진", 18, True)
    p.insert_image((97, 130, 497, 390), stream=photo())
    yield _t(W / 2, 412, "가 강의실에서 진행한 교육", 10, color=SOFT, middle=True)


def _paper(p):
    """Confirmation received on paper. The line under the title is needed to detect the skew of the scanned page."""
    p.draw_line((200, 150), (395, 150), INK, 1.4)
    yield _t(W / 2, 130, "이용 확인서", 22, True, middle=True)
    for i, s in enumerate(("강의실 이용을 마치고 비품과 시설을 확인했습니다.", "이상이 없으므로 이 확인서를 제출합니다.", "", "이용일 2026년 12월 23일", "이용 장소 가 강의실", "확인자 홍길동")):
        yield _t(90, 200 + i * 30, s, 13)


def _scan(d):
    """Image-only page, like scanned paper. Slightly tilted."""
    with fitz.open() as o:
        pm = _add(o, _paper).get_pixmap(dpi=150)
    im = Image.frombytes("RGB", (pm.width, pm.height), pm.samples).rotate(1.3, Image.Resampling.BICUBIC, fillcolor=(255, 255, 255))
    shade = Image.new("RGB", im.size, (244, 241, 233))
    d.new_page(width=W, height=H).insert_image((0, 0, W, H), stream=_bytes(Image.blend(im, shade, .22), "JPEG", quality=82))


def _bytes(im, kind="PNG", **k):
    b = io.BytesIO()
    im.save(b, kind, **k)
    return b.getvalue()


@cache
def photo():
    """Photo-like drawing of someone presenting in a classroom."""
    im = Image.new("RGB", (1000, 650), (226, 231, 236))
    d = ImageDraw.Draw(im)
    d.rectangle((0, 470, 1000, 650), fill=(176, 150, 122))
    d.rectangle((80, 60, 560, 330), fill=(250, 251, 252), outline=(120, 130, 140), width=6)
    for i, w in enumerate((300, 360, 250, 330)):
        d.rectangle((120, 110 + i * 48, 120 + w, 124 + i * 48), fill=(150, 170, 200))
    d.rectangle((760, 70, 940, 260), fill=(178, 212, 238), outline=(250, 250, 250), width=8)
    d.line((850, 70, 850, 260), fill=(250, 250, 250), width=8)
    d.rounded_rectangle((372, 366, 584, 650), 46, fill=(52, 86, 140))
    d.ellipse((398, 182, 558, 372), fill=(238, 200, 170))
    d.pieslice((392, 164, 564, 330), 180, 360, fill=(54, 42, 38))
    for x in (446, 510):
        d.ellipse((x - 9, 262, x + 9, 280), fill=(40, 34, 34))
    d.arc((446, 290, 510, 332), 20, 160, fill=(160, 74, 70), width=6)
    for x in (90, 690):
        d.rectangle((x, 500, x + 220, 530), fill=(120, 92, 68))
        d.rectangle((x + 16, 530, x + 34, 640), fill=(98, 74, 54))
        d.rectangle((x + 186, 530, x + 204, 640), fill=(98, 74, 54))
    return _bytes(im, "JPEG", quality=88)


@cache
def stamp():
    """Seal with a transparent background."""
    from PySide6.QtCore import Qt

    from .ui.stampmaker import draw, png
    return png(draw("홍길동인", ink=.55).scaledToHeight(360, Qt.SmoothTransformation))


@cache
def sign():
    """Signature with a transparent background."""
    im = Image.new("RGBA", (520, 220))
    d = ImageDraw.Draw(im)
    pts = [(40 + t * 4.3, 120 + math.sin(t / 7) * 58 * (1 - t / 130) + math.sin(t / 2.6) * 14) for t in range(103)]
    d.line(pts, fill=(24, 34, 60, 255), width=9, joint="curve")
    d.line([(60, 190), (470, 172)], fill=(24, 34, 60, 255), width=6)
    return _bytes(im)


def _parking(p):
    yield _t(72, 100, "주차 안내", 18, True)
    yield _t(72, 140, "강의실 이용자는 건물 뒤 주차장을 이용할 수 있습니다.")
    yield _t(72, 164, "주차 시간은 최대 4시간입니다.")


def _things(p):
    yield _t(72, 100, "비품 안내", 18, True)
    yield _t(72, 140, "빔 프로젝터와 마이크를 무료로 대여합니다.")
    yield _t(72, 164, "사용한 비품은 안내 데스크에 반납하세요.")


def _cover(p):
    p.draw_rect((72, 250, 523, 253), color=None, fill=INK)
    p.draw_rect((72, 410, 523, 411), color=None, fill=LINE)
    yield _t(W / 2, 330, "강의실 이용 자료", 28, True, middle=True)
    yield _t(W / 2, 372, "가나다 주식회사", 14, color=SOFT, middle=True)


def _numbers(p):
    yield _t(W / 2, 806, f"- {p.number + 1} -", 9, color=SOFT, middle=True)


PAGES = [_form, _guide, _new_guide, _prices, _pictures, _paper, _parking, _things, _cover, _numbers]


def _file(*draws):
    with fitz.open() as d:
        for draw in draws:
            _add(d, draw)
        return d.tobytes(garbage=3, deflate=True)


def main(guide=_guide):
    """Sample document. When making the document to compare against, only guide differs."""
    with fitz.open() as d:
        for draw in (_form, guide, _prices, _pictures):
            _add(d, lambda p, draw=draw: [*draw(p), *_numbers(p)])
        _scan(d)
        _, r = PLACES["요금표 링크"]
        d[1].insert_link({"kind": fitz.LINK_GOTO, "from": fitz.Rect(r), "page": 2, "to": fitz.Point(0, 0)})
        _, r = PLACES["웹 링크"]
        d[1].insert_link({"kind": fitz.LINK_URI, "from": fitz.Rect(r), "uri": "https://www.example.com"})
        return d.tobytes(garbage=3, deflate=True)


FILES = {MAIN: main, CHANGED: lambda: main(_new_guide), MORE: lambda: _file(_parking, _things), COVER: lambda: _file(_cover), STAMP: stamp, SIGN: sign, PHOTO: photo}


@cache
def data(name):
    return FILES[name]()


def put(folder):
    """Creates all the sample files anew in folder."""
    folder.mkdir(parents=True, exist_ok=True)
    for n in FILES:
        (folder / n).write_bytes(data(n))
