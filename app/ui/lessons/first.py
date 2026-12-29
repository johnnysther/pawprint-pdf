"""Lessons a first-time user should learn first. Used as the model when writing other lessons."""
from ... import tourdoc
from ...engine import Mask, Picture, Text
from .kit import Lesson, Step, across, bar, button, covered, editor, field, item, made, menu, place, pull, thumb


def _with_text(t):
    """A document with changes. With no changes there is nothing to save."""
    t.open()
    _, (x, y, *_) = tourdoc.PLACES["성명"]
    t.add(Text(0, x + 12, y + 9, "홍길동", "맑은 고딕", 11))


def _moved(t):
    """Whether the inserted text was moved down on the same page."""
    m, was = t.items(Text)[-1], t.was.made[-1]
    return m.page == was.page and m.y > was.y + 40


def _sized(t):
    """Whether the seal was resized."""
    return abs(t.items(Picture)[-1].w - t.was.made[-1].w) > 5


LESSONS = [
    Lesson("open", "기본 사용법", "파일 열기 및 닫기", covers=("open", "열기", "close"), setup=lambda t: t.close_doc(),
           answers={"open": [tourdoc.MAIN, tourdoc.MORE]},
           steps=[
               Step("'파일 열기'를 클릭하세요. 튜토리얼에서는 예제 파일이 바로 열립니다.", button("파일 열기"), lambda t: t.doc),
               menu("open", lambda t: t.doc and t.doc.name == "추가 안내", "다른 예제 파일이 열립니다."),
               menu("close", lambda t: not t.doc)],
           end="문서를 닫으면 첫 화면으로 돌아갑니다. 이전에 연 파일은 '최근 문서'에서 다시 열 수 있습니다.", show=button("파일 열기")),
    Lesson("parts", "기본 사용법", "화면 구성", covers=("show_side", "show_panel"), side=True,
           steps=[
               Step("왼쪽에 페이지 목록이 표시됩니다. 목록을 숨기려면 화살표를 클릭하세요.", lambda t: t.win.folds["side"], lambda t: t.win.side.isHidden()),
               menu("show_side", lambda t: not t.win.side.isHidden(), "페이지 목록이 다시 표시됩니다."),
               Step("오른쪽 작업 패널에는 선택한 도구의 설정이 표시됩니다. 패널을 숨기려면 화살표를 클릭하세요.", lambda t: t.win.folds["panel"], lambda t: t.win.panel.isHidden()),
               menu("show_panel", lambda t: not t.win.panel.isHidden(), "작업 패널이 다시 표시됩니다.")],
           end="F4 키로 페이지 목록을, F6 키로 작업 패널을 표시하거나 숨길 수 있습니다.", show=lambda t: t.win.panel),
    Lesson("move", "기본 사용법", "페이지 이동 및 확대", covers=("다음 페이지", "이전 페이지", "페이지 번호", "확대", "축소", "배율 선택", "zoom_in", "zoom_out", "fit_w"), side=True,
           steps=[
               Step("다음 페이지로 이동하려면 오른쪽 화살표를 클릭하세요.", bar("다음 페이지"), lambda t: t.view.current() == 1),
               Step("이전 페이지로 이동하려면 왼쪽 화살표를 클릭하세요.", bar("이전 페이지"), lambda t: t.view.current() == 0),
               Step("페이지 번호를 클릭하세요.", bar("페이지 번호"), lambda t: t.win.page_no.hasSelectedText()),
               Step("3을 입력한 뒤 Enter를 누르세요.", bar("페이지 번호"), lambda t: t.view.current() == 2, do="type", typed="3", keys=("Return",)),
               Step("페이지 목록에서 2페이지를 클릭하세요.", thumb(1), lambda t: t.view.current() == 1),
               Step("문서를 확대하려면 '+'를 클릭하세요.", bar("확대"), lambda t: t.view.zoom > t.was.zoom),
               Step("문서를 축소하려면 '-'를 클릭하세요.", bar("축소"), lambda t: t.view.zoom < t.was.zoom),
               Step("현재 배율을 클릭해 배율 목록을 여세요.", bar("배율 선택"), lambda t: t.menus()),
               Step("'너비에 맞추기'를 선택하세요.", item("너비에 맞추기"), lambda t: t.view.fitted == "width")],
           end="페이지가 창 너비에 맞게 표시됩니다. Ctrl 키를 누른 채 마우스 휠을 돌려 확대하거나 축소할 수도 있습니다."),
    Lesson("text", "입력 및 편집", "텍스트 삽입", covers=("put_text", "텍스트", "선택"),
           steps=[
               Step("'텍스트'를 클릭하세요.", bar("텍스트"), lambda t: t.view.mode == "text"),
               Step("텍스트를 넣을 위치를 클릭하세요.", place("빈 곳"), editor),
               Step("'빔 프로젝터 필요'를 입력하세요.", editor, do="type", typed="빔 프로젝터 필요"),
               Step("입력을 마치려면 문서의 빈 곳을 클릭하세요.", place("아래 빈 곳"), lambda t: t.items(Text) and not t.view.editor),
               Step("텍스트를 드래그해 아래로 옮기세요.", made(Text), _moved, do="drag", path=pull(Text, 40, 70),
                    retry="텍스트를 더 아래로 드래그하세요."),
               Step("텍스트 삽입을 마치려면 '선택'을 클릭하세요.", bar("선택"), lambda t: t.view.mode == "select")],
           end="텍스트를 넣고 아래로 옮겼습니다. 내용을 수정하려면 텍스트를 두 번 클릭하세요.", show=made(Text)),
    Lesson("image", "입력 및 편집", "도장 또는 이미지 삽입", covers=("put_image", "이미지"), answers={"open": [tourdoc.STAMP]},
           steps=[
               Step("'이미지'를 클릭하세요.", bar("이미지"), lambda t: t.view.mode == "image"),
               Step("'이미지 불러오기'를 클릭하세요. 튜토리얼에서는 예제 도장 이미지가 자동으로 선택됩니다.", button("이미지 불러오기"), lambda t: t.view.image),
               Step("도장을 찍을 위치를 클릭하세요.", place("도장 위치"), lambda t: t.items(Picture)),
               Step("도장을 클릭해 선택하세요.", made(Picture, pad=0), lambda t: t.view.selected()),
               Step("도장의 오른쪽 아래 모서리를 드래그해 크기를 조절하세요.", made(Picture, pad=14), _sized, do="drag", path=pull(Picture, 12, 12, corner=True),
                    retry="도장의 크기가 바뀌지 않았습니다. 오른쪽 아래에 있는 작은 사각형을 드래그해 크기를 바꾸세요.")],
           end="도장을 넣고 크기를 조절했습니다. 너비를 직접 지정하려면 작업 패널의 '가로 크기'에 값을 입력하고, 다른 도장을 사용하려면 '다른 도장으로 바꾸기'를 클릭하세요.", show=made(Picture)),
    Lesson("fill", "입력 및 편집", "입력란 채우기", covers=("fill", "입력란 채우기"),
           steps=[
               Step("'입력란 채우기'를 클릭하세요. 문서에서 내용을 입력할 수 있는 곳이 표시됩니다.", bar("입력란 채우기"), lambda t: t.win.panel_kind == "fill"),
               Step("'성명'에 '홍길동'을 입력하세요.", field("성명"), do="type", typed="홍길동"),
               Step("'연락처'에 '010-0000-0000'을 입력하세요.", field("연락처"), do="type", typed="010-0000-0000"),
               Step("'문서에 적용'을 클릭하세요.", button("문서에 적용"), lambda t: t.items(Text)),
               Step("입력을 마치려면 '입력란 채우기'를 다시 클릭하세요.", bar("입력란 채우기"), lambda t: t.win.panel_kind != "fill")],
           end="입력한 내용이 문서에 반영되었습니다. '입력란 채우기'를 사용할 때는 파란색 입력란을 클릭해 문서에 바로 입력할 수도 있습니다.", show=place("성명")),
    Lesson("mask", "가리기 및 지우기", "가리기", covers=("put_mask", "가리기"), setup=lambda t: t.open(page=1),
           steps=[
               Step("'가리기'를 클릭하세요.", bar("가리기"), lambda t: t.view.mode == "mask"),
               Step("전화번호 전체를 덮도록 드래그하세요.", place("전화번호", 14), covered(Mask, "전화번호"), do="drag", path=across("전화번호"),
                    retry="전화번호 일부가 아직 보입니다. 번호 전체가 가려지도록 다시 드래그하세요.")],
           end="전화번호를 가렸습니다. 저장하면 가린 내용이 새 파일에서 완전히 제거됩니다.", show=place("전화번호")),
    Lesson("save", "저장 및 인쇄", "저장", covers=("save", "저장", "save_as"), setup=_with_text, answers={"save": "신청서 최종.pdf"},
           steps=[
               Step("'저장'을 클릭하세요. 변경 내용은 원본과 별도의 새 파일에 저장됩니다.", bar("저장"), lambda t: t.doc.out),
               menu("save_as", lambda t: "신청서 최종.pdf" in {p.name for p in t.saved()}, "튜토리얼에서는 파일 이름이 자동으로 입력됩니다.")],
           end="새 파일 두 개가 저장되었습니다. 이제 '저장'을 클릭하면 마지막으로 저장한 파일에 변경 내용이 반영됩니다.", show=lambda t: t.win.toast),
]
