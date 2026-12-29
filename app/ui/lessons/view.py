"""Lessons on editing, covering and viewing documents in various ways."""
import math

from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QApplication, QComboBox, QListWidget, QStyle, QStyleOptionViewItem, QWidget

from ... import tourdoc
from ...engine import Ink, Mask, Note, Picture, Text
from ..main import CLIP
from ..view import area
from .kit import Lesson, Step, across, bar, beside, button, choose, covered, editor, field, item, lined, made, menu, moved, on_page, picked, place, press, pull, spot, thumb


# ---------- Starting screens ----------
def _guide(t):
    """Opens page 2, which has personal information and a link."""
    t.open(page=1)


def _photo(t):
    """Opens page 4, which has a photo."""
    t.open(page=3)


def _stamped(t):
    """Application form with a seal already stamped."""
    t.open()
    _, (x, y, *_) = tourdoc.PLACES["도장 위치"]
    t.add(Picture(0, x, y - 8, 51, 51, tourdoc.data(tourdoc.STAMP), stamp=True))


def _big(t):
    """Document zoomed larger than the screen so there is somewhere to drag."""
    t.open()
    t.view.set_zoom(2)


# ---------- Spots to point at ----------
def _printed(t):
    """The selected picture of the document."""
    pic = t.view.pic
    return pic and (t.view.viewport(), t.view.view_rect(pic.s.page, pic.rect.getCoords()))


def _green(t):
    """The green one among the color buttons in the task panel."""
    return t.look(QWidget, lambda w: w.accessibleName() == "색 #7be07b", t.win.panel)


def _tick(t):
    """The email checkbox in the personal information search results."""
    li = t.look(QListWidget, root=t.win.panel)
    it = next(li.item(i) for i in range(li.count()) if "이메일" in li.item(i).text())
    o = QStyleOptionViewItem()
    li.itemDelegate().initStyleOption(o, li.indexFromItem(it))
    o.rect = li.visualItemRect(it)
    return li.viewport(), li.style().subElementRect(QStyle.SE_ItemViewItemCheckIndicator, o, li)


def _kept(t):
    """Whether email was removed from the items to cover."""
    uid = next(ms[0].uid for k, _, ms in t.win.found if k == "이메일")
    return t.win.ticks.get(uid) is False


def _blank(t):
    """The 'Name' field. Pointed at after fields have been found in the document."""
    return place("성명", -3)(t) if t.view.blank_items.get(0) else None


def _view(t):
    """The whole document visible on screen."""
    v = t.view.viewport()
    return v, v.rect().adjusted(8, 8, -8, -8)


def _shown(t):
    """The page shown in full screen. The bottom is left out to make room for the bubble."""
    w = t.win.show_window
    _, x, y = w._span(w.at)
    c, k = w.corner(), w.scale()
    return w, QRect(int(c.x()), int(c.y()), int(x * k), int(y * k * .72))


# ---------- Drag paths ----------
def _along(name):
    """Path crossing one line of text from left to right."""
    n, (x0, y0, x1, y1) = tourdoc.PLACES[name]
    return lambda t: on_page(t, n, (x0 + 1, (y0 + y1) / 2), (x1 + 1, (y0 + y1) / 2))


def _end(name, right):
    """The left or right end of name in the sample document."""
    n, (x0, y0, x1, y1) = tourdoc.PLACES[name]
    x, y = (x1 if right else x0), (y0 + y1) / 2
    return spot(n, (x - 7, y - 7, x + 7, y + 7))


def _signature(t):
    """Path for signing with the pen."""
    n, (x0, y0, x1, y1) = tourdoc.PLACES["서명 위치"]
    return on_page(t, n, *((x0 + 8 + 1.7 * i, (y0 + y1) / 2 + math.sin(i / 5) * 13 * (1 - i / 90)) for i in range(61)))


def _sweep(*ps):
    """Path through positions (x, y) pixels from the center of the document."""
    def path(t):
        v = t.view.viewport()
        return [v.mapToGlobal(v.rect().center() + QPoint(*p)) for p in ps]
    return path


# ---------- Whether done ----------
def _signed(t):
    """Whether the pen drew a line, not a dot."""
    return any(area(m).width() + area(m).height() > 40 for m in t.items(Ink))


def _left(t):
    """Whether the seal was moved to the left."""
    return t.was.made[-1].x - t.items(Picture)[-1].x > 40


def _pasteable(t):
    """Whether the clipboard holds the seal copied in this lesson. Copying in another program meanwhile changes it."""
    m = QApplication.clipboard().mimeData()
    return bool(t.win.clip_id) and m is not None and m.hasFormat(CLIP) and bytes(m.data(CLIP).data()) == t.win.clip_id


def _snipped(t):
    """Whether area copy selected the whole fee table."""
    b = t.win.snip_bar
    if not b or not b.isVisible() or b.at[0] != tourdoc.PLACES["요금표"][0]:
        return False
    (x0, y0, x1, y1), r = tourdoc.PLACES["요금표"][1], b.at[1]
    return r[0] < x0 + 4 and r[1] < y0 + 4 and r[2] > x1 - 4 and r[3] > y1 - 4


def _scrolled(t):
    """Whether the view was moved by dragging the document."""
    return abs(t.view.verticalScrollBar().value() - t.was.y) > 80


def _pointed(t):
    """Whether the laser pointer was moved over the document."""
    ps = [p for p, _ in t.view.laser.trail]
    return len(ps) > 5 and max((p - ps[0]).manhattanLength() for p in ps) > 60


LESSONS = [
    # ---------- Input and editing ----------
    Lesson("body", "입력 및 편집", "본문 편집", covers=("body", "본문 편집"), setup=_guide,
           steps=[
               Step("본문을 수정하려면 '본문 편집'을 클릭하세요.", bar("본문 편집"), lambda t: t.view.mode == "body"),
               Step("'이용 수칙'을 클릭하세요.", place("이용 수칙", 0), editor),
               Step("'이용 안내'로 수정한 뒤 Enter를 누르세요.", editor, lambda t: t.doc.data is not t.was.data, do="type", typed="이용 안내", keys=("Return",))],
           end="본문을 수정했습니다. 편집할 때 표시되는 도구 모음에서 글꼴, 크기, 색을 바꾸거나 텍스트를 굵게 표시할 수 있습니다. 변경 내용은 저장할 때 원본과 별도의 새 파일에 저장됩니다.", show=place("이용 수칙")),
    Lesson("find", "입력 및 편집", "찾기 및 바꾸기", covers=("find",),
           steps=[
               menu("find", lambda t: t.win.findbar.isVisible()),
               Step("찾을 내용 입력란에 '담당자'를 입력한 뒤 Enter를 누르세요.", lambda t: t.win.fq, lambda t: t.win.hits, do="type", typed="담당자", keys=("Return",)),
               Step("바꿀 내용 입력란에 '관리자'를 입력하세요.", lambda t: t.win.fr, do="type", typed="관리자"),
               Step("'모두 바꾸기'를 클릭하세요.", button("모두 바꾸기"), lambda t: t.boxes()),
               Step("바뀔 항목 수를 확인한 뒤 '모두 바꾸기'를 클릭하세요.", button("모두 바꾸기"), lambda t: not t.boxes() and t.doc.data is not t.was.data)],
           end="모든 '담당자'를 '관리자'로 바꿨습니다. 하나씩 확인하고 바꾸려면 '바꾸고 다음 찾기'를 클릭하세요.", show=lambda t: t.win.toast),
    Lesson("copy_text", "입력 및 편집", "텍스트 선택 및 복사", covers=("copy",), setup=_guide,
           steps=[
               Step("복사할 텍스트를 드래그해 선택하세요.", place("제출 기한"), picked("제출 기한"), do="drag", path=_along("제출 기한"),
                    retry="문장 일부만 선택되었습니다. 문장 처음부터 끝까지 다시 드래그하세요."),
               Step("선택한 텍스트를 마우스 오른쪽 버튼으로 클릭하세요.", place("제출 기한", 0), lambda t: t.menus(), do="right"),
               Step("'복사'를 선택하세요.", item("복사"), lambda t: t.hit and not t.menus())],
           end="텍스트를 복사했습니다. 같은 메뉴에서 형광펜·밑줄·가리기도 선택할 수 있습니다.", show=place("제출 기한")),
    Lesson("clip", "입력 및 편집", "복사·붙여넣기·삭제", covers=("copy", "paste", "delete"), setup=_stamped,
           steps=[
               Step("문서에 삽입한 도장을 클릭해 선택하세요.", made(Picture, pad=0), lambda t: t.view.selected()),
               Step("Ctrl+C를 눌러 도장을 복사하세요.", made(Picture), _pasteable, do="press", keys=("Ctrl+C",)),
               Step("Ctrl+V를 눌러 붙여넣으세요.", made(Picture), lambda t: len(t.items(Picture)) == 2, do="press", keys=("Ctrl+V",), can=_pasteable,
                    retry="복사한 내용이 바뀌었습니다. Ctrl+C를 눌러 도장을 다시 복사하세요."),
               Step("붙여넣은 도장을 드래그해 옮기세요.", made(Picture), moved(Picture, 25), do="drag", path=pull(Picture, -110, 70), retry="붙여넣은 도장을 드래그해 더 멀리 옮기세요."),
               Step("Delete 키를 눌러 붙여넣은 도장을 삭제하세요.", made(Picture), lambda t: len(t.items(Picture)) == 1, do="press", keys=("Del",))],
           end="붙여넣은 도장을 삭제했습니다. 복사·붙여넣기·삭제는 '편집' 메뉴에서도 선택할 수 있습니다.", show=made(Picture)),
    Lesson("snip", "입력 및 편집", "부분 캡처", covers=("snip", "부분 캡처"), setup=lambda t: t.open(page=2),
           steps=[
               menu("snip", lambda t: t.view.mode == "snip"),
               Step("표가 모두 들어가도록 드래그하세요.", place("요금표", 10), _snipped, do="drag", path=across("요금표", 6), retry="표의 일부만 선택되었습니다. 표 전체를 다시 드래그하세요."),
               Step("'텍스트로 복사'를 클릭하세요.", button("텍스트로 복사"), lambda t: t.view.mode == "select")],
           end="표를 텍스트로 복사했습니다. Excel에 붙여넣어도 행과 열이 유지됩니다.", show=place("요금표")),
    Lesson("undo", "입력 및 편집", "실행 취소 및 다시 실행", covers=("undo", "redo", "실행 취소", "다시 실행"), setup=_stamped,
           steps=[
               Step("도장을 왼쪽으로 드래그하세요.", made(Picture), _left, do="drag", path=pull(Picture, -120, 40), retry="도장을 더 왼쪽으로 드래그하세요."),
               Step("'실행 취소'를 클릭하세요.", bar("실행 취소"), lambda t: len(t.doc.undo) < t.was.undo),
               Step("도장이 원래 위치로 돌아왔습니다. 도장을 다시 옮기려면 '다시 실행'을 클릭하세요.", bar("다시 실행"), lambda t: len(t.doc.undo) > t.was.undo)],
           end="도장을 다시 옮겼습니다. Ctrl+Z로 작업을 취소하고 Ctrl+Y로 다시 실행할 수 있습니다.", show=made(Picture)),
    Lesson("pen", "입력 및 편집", "펜 및 도형", covers=("put_pen", "펜", "put_shape"),
           steps=[
               Step("'펜'을 클릭하세요.", bar("펜"), lambda t: t.view.mode == "pen"),
               Step("신청인 옆에서 마우스를 드래그해 서명하세요.", place("서명 위치"), _signed, do="drag", path=_signature, retry="서명이 너무 짧습니다. 드래그해서 서명을 더 길게 그리세요."),
               menu("put_shape", lambda t: t.view.pen["kind"]),
               Step("날짜 전체가 사각형 안에 들어가도록 드래그하세요.", place("신청 날짜", 14), covered(Ink, "신청 날짜"), do="drag", path=across("신청 날짜", 9),
                    retry="날짜의 일부가 사각형 밖에 있습니다. 날짜 전체가 들어가도록 다시 드래그하세요.")],
           end="펜으로 서명하고 사각형을 그렸습니다. 작업 패널에서 색과 굵기, 도형의 모양을 바꿀 수 있습니다.", show=lambda t: t.win.panel),
    Lesson("measure", "도구", "길이·넓이 측정", covers=("measure",),
           steps=[
               menu("measure", lambda t: t.view.mode == "measure"),
               Step("신청 날짜의 왼쪽 끝을 클릭하세요.", _end("신청 날짜", 0), lambda t: t.view.corners and t.view.corners.points),
               Step("신청 날짜의 오른쪽 끝을 클릭하세요.", _end("신청 날짜", 1), lambda t: t.view.corners and t.view.corners.kept)],
           end="두 점 사이의 길이를 측정했습니다. 도면의 실제 길이를 재려면 작업 패널에서 축척을 먼저 설정하세요.", show=lambda t: t.win.panel),
    Lesson("marker", "입력 및 편집", "형광펜", covers=("put_marker", "형광펜"), setup=_guide,
           steps=[
               Step("'형광펜'을 클릭하세요.", bar("형광펜"), lambda t: t.view.mode == "marker"),
               Step("작업 패널에서 초록색을 클릭하세요.", _green, lambda t: t.view.marker["color"] == "#7be07b"),
               Step("강조할 텍스트를 드래그하세요.", place("제출 기한"), lined(Ink, "제출 기한"), do="drag", path=_along("제출 기한"),
                    retry="문장 일부에만 강조 표시가 적용되었습니다. 문장 처음부터 끝까지 다시 드래그하세요.")],
           end="텍스트를 형광펜으로 강조했습니다. 작업 패널에서 형광펜 굵기를 바꿀 수 있습니다.", show=place("제출 기한")),
    Lesson("lines", "입력 및 편집", "밑줄 및 취소선", covers=("put_under", "put_strike"), setup=_guide,
           steps=[
               menu("put_under", lambda t: t.view.mode == "under"),
               Step("밑줄을 그을 텍스트를 드래그하세요.", place("제출 기한"), lined(Ink, "제출 기한"), do="drag", path=_along("제출 기한"),
                    retry="문장 일부에만 밑줄이 생겼습니다. 문장 처음부터 끝까지 다시 드래그하세요."),
               menu("put_strike", lambda t: t.view.mode == "strike"),
               Step("취소선을 그을 텍스트를 드래그하세요.", place("음식물 문장"), lined(Ink, "음식물 문장"), do="drag", path=_along("음식물 문장"),
                    retry="문장 일부에만 취소선이 생겼습니다. 문장 처음부터 끝까지 다시 드래그하세요.")],
           end="텍스트에 밑줄과 취소선을 그었습니다. 텍스트를 선택한 뒤 U 키로 밑줄을, S 키로 취소선을 그을 수도 있습니다.", show=place("음식물 문장")),
    Lesson("sign", "입력 및 편집", "체크·O·X 표시", covers=("sign_V", "sign_O", "sign_X", "체크 표시"),
           steps=[
               Step("'체크'를 클릭하세요.", bar("체크 표시"), lambda t: t.view.mode == "sign"),
               Step("체크 표시를 넣을 위치를 클릭하세요.", place("빈 곳"), lambda t: t.items(Ink)),
               Step("표시를 마치려면 '선택'을 클릭하세요.", bar("선택"), lambda t: t.view.mode == "select")],
           end="체크 표시를 넣었습니다. O 키나 X 키를 누르면 O·X 표시도 넣을 수 있습니다.", show=made(Ink)),
    Lesson("make_stamp", "입력 및 편집", "도장 만들기", covers=("make_stamp",),
           steps=[
               menu("make_stamp", lambda t: t.boxes()),
               Step("도장에 넣을 이름으로 '홍길동'을 입력하세요.", beside("이름 또는 회사명"), do="type", typed="홍길동"),
               Step("'도장 만들기'를 클릭하세요.", button("도장 만들기"), lambda t: t.view.image and not t.boxes()),
               Step("도장을 찍을 위치를 클릭하세요.", place("도장 위치"), lambda t: t.items(Picture))],
           end="문서에 도장을 찍었습니다. 이 도장은 '최근 이미지'에서 다시 사용할 수 있습니다.", show=made(Picture)),
    Lesson("print_pic", "입력 및 편집", "문서의 이미지 편집", covers=("print_pic",), setup=_photo,
           steps=[
               menu("print_pic", lambda t: t.view.pic, "문서에서 이미지를 직접 클릭해도 됩니다."),
               Step("사진을 아래로 드래그하세요.", _printed, lambda t: t.view.pic and t.view.pic.s.box[1] > tourdoc.PLACES["사진"][1][1] + 40, do="drag",
                    path=lambda t: on_page(t, 3, (297, 250), (297, 330)), retry="사진을 아래쪽으로 더 멀리 드래그하세요.")],
           end="사진을 이동했습니다. 모서리를 드래그하면 크기를 조절할 수 있고, 위에 표시된 버튼으로 바꾸거나 삭제할 수 있습니다.", show=_printed),
    Lesson("note", "입력 및 편집", "메모", covers=("put_note",),
           steps=[
               menu("put_note", lambda t: t.view.mode == "note"),
               Step("메모를 추가할 위치를 클릭하세요.", place("빈 곳"), lambda t: t.items(Note)),
               Step("'빔 프로젝터 준비'를 입력하세요.", field("메모 내용"), do="type", typed="빔 프로젝터 준비")],
           end="메모를 추가했습니다. 다른 PDF 프로그램에서도 볼 수 있습니다. 메모는 인쇄되지 않습니다.", show=made(Note)),

    # ---------- Covering and erasing ----------
    Lesson("erase", "가리기 및 지우기", "지우기", covers=("put_erase", "지우기"), setup=_guide,
           steps=[
               Step("'지우기'를 클릭하세요.", bar("지우기"), lambda t: t.view.mode == "erase"),
               Step("지울 문장 전체를 덮도록 드래그하세요.", place("음식물 문장", 9), covered(Mask, "음식물 문장"), do="drag", path=across("음식물 문장"),
                    retry="문장 일부만 삭제되었습니다. 문장 전체가 포함되도록 다시 드래그하세요.")],
           end="문장을 삭제하고 그 부분을 주변 배경색으로 채웠습니다. 새로 저장한 파일에는 삭제한 문장이 남지 않습니다.", show=place("음식물 문장")),
    Lesson("mosaic", "가리기 및 지우기", "모자이크", covers=("put_mosaic", "모자이크"), setup=_photo,
           steps=[
               Step("'모자이크'를 클릭하세요.", bar("모자이크"), lambda t: t.view.mode == "mosaic"),
               choose(lambda t: t.look(QComboBox, root=t.win.panel), "크게", "모자이크 크기를 변경하려면 '보통'을 클릭하세요."),
               Step("얼굴 전체를 덮도록 드래그하세요.", place("사진 속 얼굴", 12), covered(Mask, "사진 속 얼굴"), do="drag", path=across("사진 속 얼굴"),
                    retry="얼굴 일부가 아직 보입니다. 얼굴 전체가 가려지도록 다시 드래그하세요.")],
           end="얼굴에 모자이크를 적용했습니다. 전화번호나 계좌번호처럼 파일에서 지워야 하는 정보에는 '가리기'를 사용하세요.", show=place("사진 속 얼굴")),
    Lesson("private", "가리기 및 지우기", "개인정보 검색 및 가리기", covers=("private",), setup=_guide,
           steps=[
               menu("private", lambda t: t.win.found),
               Step("전화번호·계좌번호·이메일 주소를 찾았습니다. 이메일 주소는 가리지 않도록 체크 표시를 해제하세요.", _tick, _kept),
               Step("'선택 항목 가리기'를 클릭하세요.", button("선택 항목 가리기"), lambda t: t.items(Mask))],
           end="선택한 개인정보를 가렸습니다. 이름은 자동으로 검색되지 않으므로 문서에서 직접 확인하세요.", show=place("전화번호", 14)),

    # ---------- Viewing ----------
    Lesson("show", "보기", "전체 화면 보기", covers=("show", "show_first", "전체 화면 보기"), setup=lambda t: t.open(page=2),
           steps=[
               Step("'전체 화면 보기'를 클릭하세요. 현재 페이지부터 표시됩니다.", bar("전체 화면 보기"), lambda t: t.win.show_window),
               Step("화면을 클릭해 다음 페이지로 이동하세요.", _shown, lambda t: t.win.show_window.at == 3),
               Step("'전체 화면 종료'를 클릭하세요.", button("전체 화면 종료"), lambda t: not t.win.show_window),
               menu("show_first", lambda t: t.win.show_window, "첫 페이지부터 표시됩니다."),
               Step("Esc 키를 눌러 전체 화면을 종료하세요.", _shown, lambda t: not t.win.show_window, do="press", keys=("Esc",))],
           end="전체 화면을 종료했습니다. F5 키를 누르면 첫 페이지부터, F11 키를 누르면 현재 페이지부터 전체 화면으로 볼 수 있습니다.", show=bar("전체 화면 보기")),
    Lesson("laser", "보기", "레이저 포인터", covers=("laser", "레이저 포인터"), setup=lambda t: t.open(page=2),
           steps=[
               press("레이저 포인터", "laser", lambda t: t.view.mode == "laser"),
               Step("문서 위에서 마우스를 움직이세요. 가리키는 위치에 빨간 점이 표시됩니다.", _view, _pointed, do="drag", path=_sweep((-110, 30), (-40, -30), (40, 30), (110, -30)),
                    retry="문서 위에서 마우스를 더 멀리 움직이세요."),
               Step("Esc 키를 눌러 레이저 포인터를 끄세요.", _view, lambda t: t.view.mode == "select", do="press", keys=("Esc",))],
           end="레이저 포인터를 껐습니다. 전체 화면에서도 L 키를 눌러 레이저 포인터를 켤 수 있습니다.", show=bar("레이저 포인터")),
    Lesson("two", "보기", "두 페이지 보기", covers=("two", "두 페이지 보기", "cover"),
           steps=[
               press("두 페이지 보기", "two", lambda t: t.view.two),
               menu("cover", lambda t: t.view.cover)],
           end="첫 페이지는 표지로 따로 표시됩니다. 2페이지부터는 두 페이지씩 나란히 볼 수 있습니다.", show=_view),
    Lesson("single", "보기", "한 페이지씩 넘겨 보기", covers=("single", "한 페이지씩 넘겨 보기"),
           steps=[
               press("한 페이지씩 넘겨 보기", "single", lambda t: t.view.single),
               Step("PageDown 키를 눌러 다음 페이지로 이동하세요.", _view, lambda t: t.view.current() > t.was.page, do="press", keys=("PgDown",))],
           end="다음 페이지로 이동했습니다. 마우스 휠을 돌리거나 방향키를 눌러 이동할 수도 있습니다.", show=_view),
    Lesson("fit", "보기", "화면에 맞추기 및 실제 크기", covers=("fit_p", "real", "fit_w"),
           steps=[
               menu("fit_p", lambda t: t.view.fitted == "page", "페이지 전체가 표시됩니다."),
               menu("real", lambda t: t.view.zoom == 1 and not t.view.fitted, "페이지가 실제 크기(100%)로 표시됩니다."),
               menu("fit_w", lambda t: t.view.fitted == "width")],
           end="페이지가 창 너비에 맞게 표시됩니다. 창 크기를 바꾸면 배율도 자동으로 조정됩니다.", show=bar("배율 선택")),
    Lesson("hand", "보기", "손 도구", covers=("hand",), setup=_big,
           steps=[
               menu("hand", lambda t: t.view.mode == "hand"),
               Step("문서를 위로 드래그해 보세요. 문서가 마우스를 따라 움직입니다.", _view, _scrolled, do="drag", path=_sweep((0, 110), (0, -110)), retry="문서를 더 위로 드래그하세요."),
               Step("Esc 키를 눌러 손 도구 사용을 마치세요.", _view, lambda t: t.view.mode == "select", do="press", keys=("Esc",))],
           end="손 도구 사용을 마쳤습니다. 다른 도구를 쓰는 중에도 스페이스바를 누른 채 문서를 드래그할 수 있습니다.", show=_view),
    Lesson("links", "보기", "문서 안의 링크", setup=_guide,
           steps=[
               Step("웹 링크를 클릭하세요.", place("웹 링크", 0), lambda t: t.boxes()),
               Step("튜토리얼에서는 웹 주소만 확인합니다. 연결된 주소를 확인한 뒤 '취소'를 클릭하세요.", button("취소"), lambda t: not t.boxes()),
               Step("문서 안의 다른 페이지로 이동하는 링크를 클릭하세요.", place("요금표 링크", 0), lambda t: t.view.current() == 2),
               Step("3페이지로 이동했습니다. 이전에 보던 위치로 돌아가려면 '이전 위치로 이동'을 클릭하세요.", button("이전 위치로 이동"), lambda t: t.view.current() == 1)],
           end="이전에 보던 위치로 돌아왔습니다. 알림이 사라져도 '보기' 메뉴에서 '이전 위치로 이동'을 선택할 수 있습니다.", show=place("요금표 링크")),
    Lesson("back", "보기", "이전 위치로 이동", covers=("back", "ahead"), side=True,
           steps=[
               Step("페이지 목록에서 3페이지를 클릭하세요.", thumb(2), lambda t: t.view.current() == 2),
               menu("back", lambda t: t.view.current() == 0, "3페이지로 이동하기 전에 보던 위치로 돌아갑니다."),
               menu("ahead", lambda t: t.view.current() == 2)],
           end="다시 3페이지로 이동했습니다. Alt 키를 누른 채 왼쪽 방향키를 누르면 이전 위치로, 오른쪽 방향키를 누르면 다음 위치로 이동합니다.", show=thumb(2)),
    Lesson("drop", "보기", "스포이드", covers=("drop", "스포이드"), setup=_photo,
           steps=[
               Step("'스포이드'를 클릭하세요.", bar("스포이드"), lambda t: t.view.mode == "drop"),
               Step("복사할 색상이 있는 곳을 클릭하세요.", place("사진 속 옷", 0), lambda t: t.win.store.get("colors"))],
           end="색상 코드를 복사했습니다. 복사한 색상은 작업 패널의 '최근 색상'에 표시됩니다.", show=lambda t: t.win.panel),
    Lesson("blanks", "보기", "입력란 항상 표시", covers=("blanks",),
           steps=[
               menu("blanks", lambda t: t.view.show_blanks),
               Step("파란색으로 표시된 '성명' 입력란을 클릭하세요.", _blank, editor),
               Step("'홍길동'을 입력하세요.", editor, do="type", typed="홍길동"),
               Step("입력을 마치려면 문서의 빈 곳을 클릭하세요.", place("아래 빈 곳"), lambda t: t.items(Text) and not t.view.editor)],
           end="입력란을 채웠습니다. '입력란 항상 표시'를 다시 선택하면 파란색 표시가 사라집니다.", show=place("성명")),
    Lesson("mode", "보기", "화면 모드", covers=("mode_dark", "mode_light", "mode_system"),
           steps=[
               menu("mode_dark", lambda t: t.win.store.get("mode") == "dark"),
               menu("mode_light", lambda t: t.win.store.get("mode") == "light")],
           end="라이트 모드로 전환했습니다. Windows와 같은 화면 모드를 사용하려면 '시스템 설정 사용'을 선택하세요.", show=_view),
]
