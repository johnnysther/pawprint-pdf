"""Lessons dealing with pages and whole documents. Covers new window, page editing, new document, tools, export, save and print, and settings."""
from PySide6.QtCore import QPoint, QPointF, QRect, QRectF
from PySide6.QtWidgets import QCheckBox, QLabel, QLineEdit, QListWidget, QTabBar, QTextBrowser, QTreeWidget

from ... import engine, forms, recover, tourdoc
from ...engine import Picture, Text
from ..pages import SaveMany
from ..tools import Compare
from ..widgets import FZ
from .kit import Lesson, Step, bar, beside, button, choose, field, made, menu, on_page, press, spot, thumb

FILE = "튜토리얼에서는 예제 파일이 자동으로 선택됩니다."
SAVE = "튜토리얼에서는 저장 위치가 자동으로 지정됩니다."


# ---------- Spots to point at ----------
def check(text):
    """Checkbox. The empty space right of the text is excluded because clicking there doesn't check it."""
    def at(t):
        w = t.look(QCheckBox, lambda w: w.text() == text)
        return w and (w, QRect(0, 0, min(w.width(), w.sizeHint().width()), w.height()))
    return at


def combo(name):
    """List box with its name written to the left."""
    return lambda t: t.look(QLabel, lambda w: w.text() == name).buddy()


def title(text):
    """Name in the top menu. Used in lessons that end as a window closes, to show which menu has the feature."""
    def at(t):
        m = t.win.menuBar()
        return m, m.actionGeometry(next(a for a in m.actions() if a.text() == text))
    return at


def whole(n):
    """The whole of page n."""
    return lambda t: spot(n, (0, 0, t.view.pages[n].w, t.view.pages[n].h))(t)


def tab(text):
    """A tab inside a window."""
    def at(t):
        w = t.look(QTabBar, lambda w: any(w.tabText(i) == text for i in range(w.count())))
        return w and next((w, w.tabRect(i)) for i in range(w.count()) if w.tabText(i) == text)
    return at


def cell(n):
    """The nth item of the list in the frontmost window."""
    def at(t):
        w = t.look(QListWidget)
        return w and n < w.count() and (w.viewport(), w.visualItemRect(w.item(n))) or None
    return at


def form(name):
    """The form called name in the form list of the 'Create new document' window."""
    def at(t):
        w = t.look(QTreeWidget)
        its = [g.child(k) for i in range(w.topLevelItemCount()) for g in [w.topLevelItem(i)] for k in range(g.childCount())]
        return next(((w.viewport(), w.visualItemRect(x)) for x in its if x.text(0) == name and not x.isHidden() and x.parent().isExpanded()), None)
    return at


def new_window():
    """Step that opens the 'Create new document' window."""
    return press("새 문서 만들기", "new", lambda t: t.boxes(), "'새 문서'를 클릭하세요.")


def close(text, at):
    """Step that closes the window after looking at the content. at is the content to look at."""
    return Step(text, at, lambda t: not t.boxes(), do="press", keys=("Esc",))


def last_text(t):
    """The last page's text in the 'Extract text' window. It appears at the bottom of the list."""
    w = t.look(QTextBrowser)
    return w and (w, QRect(0, max(0, w.height() - 230), w.width(), 230))


def _found(t):
    """The first search result in the 'Search in folder' window."""
    w = t.win.search_open.list
    return w.viewport(), w.visualItemRect(w.item(0))


def compared(t):
    """The top of the two documents shown side by side in the compare window."""
    d = t.front()
    a, b = d.va.geometry(), d.vb.geometry()
    return d, QRect(a.x(), a.y(), b.right() - a.x(), int(a.height() * .45))


def both(t):
    """The top of the two pages shown side by side in the 'Replace with pages from another file' window."""
    look = t.front().looks[0]
    return look.parentWidget(), QRect(0, 0, look.parentWidget().width(), look.y() + int(look.height() * .4))


def said(text):
    """The result shown at the bottom of the window."""
    return lambda t: t.look(QLabel, lambda w: text in w.text())


def _named(t):
    """Whether the name is filled in the 'Create new document' window. Closing and reopening the window keeps what was typed before."""
    return t.front().fields.values()["성명"] == "홍길동"


def saves(ext, n=1):
    """Whether n files with extension ext were saved in the tutorial."""
    return lambda t: sum(p.suffix == ext for p in t.folder.rglob("*") if p.name not in tourdoc.FILES) >= n


def changed(t):
    """Whether the document changed in this step."""
    return len(t.doc.undo) > t.was.undo


def pages(n):
    return lambda t: len(t.view.pages) == n


def _framed(t):
    """Whether the crop selection includes nearly all of the photo."""
    x0, y0, x1, y1 = tourdoc.PLACES["사진"][1]
    return any(t.view.edges) and t.view.frame.rect().contains(QRectF(QPointF(x0, y0), QPointF(x1, y1)).adjusted(12, 12, -12, -12))


# ---------- Starting screens ----------
def at_page(n):
    return lambda t: t.open(page=n)


def _with_blank(t):
    """Opens a document whose page 3 is blank."""
    t.open()
    with FZ, engine.opened(t.doc.data) as d:
        d.new_page(2)
        data = d.tobytes()
    t.win.change(data, where={i: i + (i > 1) for i in range(5)})
    t.doc.undo.clear()
    t.doc.keep_as_saved()


def _up(t):
    """Path moving page 2 above page 1 in the page list."""
    q = t.win.thumbs
    top = lambda i, d: q.viewport().mapToGlobal(QPoint(q.visualItemRect(q.item(i)).center().x(), q.visualItemRect(q.item(i)).top() + d))
    return [top(1, 60), top(0, 14)]  # In a short list both pages aren't fully visible, so grab near the top


def _swapped(t):
    """Whether only the order of pages 1 and 2 changed."""
    first = lambda n: "".join(c["c"] for c in t.view.page_chars(n)[0])
    return [first(0), first(1), first(2)] == ["강의실 이용 안내", "강의실 사용 신청서", "강의실 요금표"]


def _two(t):
    """Pages 1 and 2 in the page list."""
    (w, a), (_, b) = thumb(0)(t), thumb(1)(t)
    return w, a | b


def _rewrite(change):
    """Opens the sample document with content added by change. change receives the opened document."""
    def setup(t):
        with FZ, engine.fitz.open(stream=tourdoc.data(tourdoc.MAIN)) as d:
            change(d)
            data = d.tobytes()
        (t.folder / tourdoc.MAIN).write_bytes(data)
        t.open(page=1)
    return setup


def _marked(d):
    """Document that someone else marked with a highlighter."""
    _, r = tourdoc.PLACES["안내 첫 문장"]
    d[1].add_highlight_annot(engine.fitz.Rect(r))


def _owned(d):
    """Document with a title and author in its properties."""
    d.set_metadata({"title": "강의실 사용 신청서", "author": "홍길동"})


def _crashed(t):
    """Leaves work that ended without being saved."""
    t.close_doc()
    path = t.folder / tourdoc.MAIN
    _, (x, y, *_) = tourdoc.PLACES["성명"]
    k = recover.Keeper(FZ)
    k.keep(tourdoc.data(tourdoc.MAIN), [Text(0, x + 12, y + 9, "홍길동", "맑은 고딕", 11)], engine.Info(), [Text], path.stem, str(path), str(t.folder), [str(path)])
    k.done()
    k.lock.close()


START = [
    Lesson("window", "기본 사용법", "새 창", covers=("window",),
           steps=[menu("window", None, "튜토리얼에서는 새 창을 열지 않습니다.")],
           end="새 창에서 다른 문서를 열면 두 문서를 나란히 볼 수 있습니다. Ctrl+Shift+N을 누르면 새 창이 열립니다.", show=title("파일")),
]

PAGES = [
    Lesson("turn", "페이지 편집", "페이지 회전", covers=("rot_r", "rot_l"), side=True,
           steps=[
               Step("회전할 페이지를 클릭하세요.", thumb(1), lambda t: t.view.current() == 1),
               Step("'오른쪽으로 회전'을 클릭하세요.", button("오른쪽으로 회전"), lambda t: t.view.pages[1].w > t.view.pages[1].h),
               menu("rot_l", lambda t: t.view.pages[1].w < t.view.pages[1].h, "페이지가 원래 방향으로 돌아옵니다.")],
           end="2페이지를 회전했습니다. 여러 페이지를 함께 회전하려면 Ctrl 키를 누른 채 페이지를 클릭해 선택하세요.", show=thumb(1)),
    Lesson("order", "페이지 편집", "페이지 순서 변경", side=True,
           steps=[
               Step("이동할 페이지를 클릭하세요.", thumb(1), lambda t: t.view.current() == 1),
               Step("2페이지를 드래그해 1페이지 바로 위에 놓으세요.", _two, _swapped, do="drag", path=_up,
                    retry="페이지 순서가 바뀌지 않았습니다. 2페이지를 1페이지 바로 위로 드래그해 놓으세요.")],
           end="페이지 순서를 변경했습니다. 여러 페이지를 선택해 함께 이동할 수도 있습니다.", show=_two),
    Lesson("copy_page", "페이지 편집", "페이지 복제 및 삭제", covers=("copy_page", "del_page"), side=True,
           steps=[
               Step("복제할 페이지를 클릭하세요.", thumb(1), lambda t: t.view.current() == 1),
               menu("copy_page", pages(6), "복제한 페이지가 원래 페이지 바로 뒤에 추가됩니다."),
               Step("복제한 페이지를 삭제하려면 '선택한 페이지 삭제'를 클릭하세요.", button("선택한 페이지 삭제"), pages(5))],
           end="복제한 페이지를 삭제했습니다. 삭제한 페이지를 복원하려면 Ctrl+Z를 누르세요.", show=thumb(1)),
    Lesson("crop", "페이지 편집", "페이지 자르기", covers=("crop",), setup=at_page(3),
           steps=[
               menu("crop", lambda t: t.view.mode == "crop"),
               Step("남길 영역을 드래그해 선택하세요. 사진 전체가 선택 영역 안에 들어가야 합니다.", spot(3, (70, 100, 525, 435)), _framed, do="drag", path=lambda t: on_page(t, 3, (86, 118), (509, 422)),
                    retry="사진의 일부가 선택 영역 밖에 있습니다. 사진 전체가 들어가도록 다시 드래그하세요."),
               Step("'자르기'를 클릭하세요.", button("자르기"), changed)],
           end="선택한 영역만 남기고 페이지를 잘랐습니다. 잘라 낸 부분은 저장한 파일에 남지 않습니다.", show=whole(3)),
    Lesson("halve", "페이지 편집", "펼친 페이지를 반으로 나누기", covers=("halve",), side=True,
           steps=[
               menu("halve", lambda t: t.boxes()),
               Step("나눌 페이지와 방향을 확인한 뒤 '나누기'를 클릭하세요.", button("나누기"), pages(6))],
           end="1페이지를 좌우로 나눠 두 페이지로 만들었습니다. 책을 펼쳐 스캔한 문서에서 이 기능을 사용하세요.", show=thumb(1)),
    Lesson("blank_page", "페이지 편집", "빈 페이지 삽입", covers=("blank_page",), side=True,
           steps=[
               Step("빈 페이지를 넣을 위치 바로 앞의 페이지를 클릭하세요.", thumb(1), lambda t: t.view.current() == 1),
               menu("blank_page", pages(6))],
           end="2페이지 다음에 빈 페이지가 삽입되었습니다.", show=thumb(2)),
    Lesson("del_blank", "페이지 편집", "빈 페이지 삭제", covers=("del_blank",), side=True, setup=_with_blank,
           steps=[
               menu("del_blank", lambda t: t.boxes()),
               Step("빈 페이지가 맞는지 확인한 뒤 '페이지 1개 삭제'를 클릭하세요. 남길 페이지는 클릭해 선택을 해제할 수 있습니다.", button("페이지 1개 삭제"), pages(5))],
           end="빈 페이지를 삭제했습니다. 양면으로 스캔한 문서에서 빈 뒷면을 한꺼번에 삭제할 때 사용하세요.", show=thumb(2)),
    Lesson("fit_size", "페이지 편집", "페이지 크기 맞추기", covers=("fit_size",),
           steps=[
               menu("fit_size", lambda t: t.boxes()),
               choose(combo("페이지 크기"), "B5 (182 x 257 mm)", "변경할 크기를 선택하려면 '페이지 크기' 목록을 여세요."),
               Step("'적용'을 클릭하세요.", button("적용"), changed)],
           end="모든 페이지의 크기를 B5로 맞췄습니다. A4와 A3처럼 크기가 다른 페이지를 같은 크기로 맞출 때 사용하세요.", show=whole(0)),
    Lesson("insert", "페이지 편집", "파일 삽입", covers=("insert",), side=True,
           steps=[
               Step("파일을 넣을 위치 바로 앞의 페이지를 클릭하세요.", thumb(1), lambda t: t.view.current() == 1),
               menu("insert", pages(7), FILE)],
           end="2페이지 바로 뒤에 예제 파일에서 가져온 두 페이지를 추가했습니다. 한글, Word, Excel, PowerPoint 파일과 이미지 파일도 삽입할 수 있습니다.", show=thumb(2)),
    Lesson("front", "페이지 편집", "표지 삽입", covers=("front",), side=True, answers={"open": [tourdoc.COVER]},
           steps=[menu("front", pages(6), FILE)],
           end="첫 페이지 앞에 표지가 삽입되었습니다. 이미지 파일을 표지로 사용할 수도 있습니다.", show=thumb(0)),
    Lesson("swap_page", "페이지 편집", "다른 파일의 페이지로 바꾸기", covers=("swap_page",), setup=at_page(1), answers={"open": [tourdoc.CHANGED]},
           steps=[
               menu("swap_page", lambda t: t.boxes(), FILE),
               Step("왼쪽에는 현재 문서에서 바꿀 페이지가, 오른쪽에는 가져올 페이지가 표시됩니다. 이번에는 변경본의 2페이지를 가져옵니다.", both, do="read"),
               Step("'바꾸기'를 클릭하세요.", button("바꾸기"), changed)],
           end="현재 문서의 2페이지를 변경본의 2페이지로 바꿨습니다. 나머지 페이지는 변경되지 않습니다.", show=lambda t: t.win.toast),
    Lesson("extract", "페이지 편집", "페이지 추출", covers=("extract",), side=True,
           steps=[
               Step("추출할 페이지를 클릭하세요.", thumb(1), lambda t: t.view.current() == 1),
               Step(f"'선택한 페이지 추출'을 클릭하세요. {SAVE}", button("선택한 페이지 추출"), saves(".pdf"))],
           end="2페이지만 새 파일로 저장했습니다. 현재 문서는 변경되지 않습니다.", show=lambda t: t.win.toast),
    Lesson("desk", "페이지 편집", "페이지 분할 및 병합", covers=("desk",),
           steps=[
               menu("desk", lambda t: t.boxes()),
               Step("새 파일의 첫 페이지로 쓸 페이지를 클릭하세요.", cell(2), lambda t: t.front().picked() == [2]),
               Step("'여기서 분할'을 클릭하세요.", button("여기서 분할"), lambda t: t.front().count() == 2),
               Step("'저장'을 클릭하세요.", button("저장"), lambda t: isinstance(t.front(), SaveMany)),
               Step("저장할 파일 이름을 확인한 뒤 '저장'을 클릭하세요.", button("저장"), lambda t: saves(".pdf", 2)(t) and not t.boxes())],
           end="문서를 파일 2개로 나눠 저장했습니다. 여러 파일을 하나로 병합하려면 '페이지 분할 및 병합' 창에서 '파일 추가'를 클릭하세요.", show=lambda t: t.win.toast),
    Lesson("merge", "페이지 편집", "파일 병합", covers=("merge",),
           steps=[
               menu("merge", lambda t: t.boxes()),
               Step(f"'파일 추가'를 클릭하세요. {FILE}", button("파일 추가"), lambda t: len(t.front().files()) == 2),
               Step("'병합'을 클릭하세요. 파일은 목록에 있는 순서대로 병합됩니다.", button("병합"), lambda t: not t.boxes() and len(t.view.pages) == 7)],
           end="파일 2개를 병합한 문서가 열렸습니다. 파일로 저장하려면 '저장'을 클릭하세요.", show=lambda t: t.win.toast),
    Lesson("number", "페이지 편집", "페이지 번호 삽입", covers=("number",),
           steps=[
               menu("number", lambda t: t.boxes()),
               choose(combo("위치"), "상단 오른쪽", "페이지 번호를 넣을 위치를 선택하려면 '위치' 목록을 여세요."),
               Step("'삽입'을 클릭하세요.", button("삽입"), changed)],
           end="모든 페이지의 오른쪽 위에 페이지 번호를 넣었습니다.", show=spot(0, (500, 10, 590, 70))),
    Lesson("header", "페이지 편집", "머리글 및 바닥글 삽입", covers=("header",),
           steps=[
               menu("header", lambda t: t.boxes()),
               Step("머리글의 왼쪽 입력란에 '강의실 이용 안내'를 입력하세요.", field("머리글 왼쪽"), do="type", typed="강의실 이용 안내"),
               Step("머리글의 오른쪽 입력란을 클릭하세요.", field("머리글 오른쪽"), lambda t: field("머리글 오른쪽")(t)[0].hasFocus()),
               Step("'날짜'를 클릭하세요. 입력란에는 {날짜}로 표시되고 문서에는 오늘 날짜가 들어갑니다.", button("날짜"), lambda t: field("머리글 오른쪽")(t)[0].text()),
               Step("'삽입'을 클릭하세요.", button("삽입"), changed)],
           end="모든 페이지에 머리글을 넣었습니다.", show=spot(0, (20, 15, 575, 60))),
    Lesson("watermark", "페이지 편집", "워터마크 삽입", covers=("watermark",),
           steps=[
               menu("watermark", lambda t: t.boxes()),
               Step("'텍스트' 입력란에 '사본'을 입력하세요.", beside("텍스트"), do="type", typed="사본"),
               Step("'삽입'을 클릭하세요.", button("삽입"), changed)],
           end="모든 페이지에 워터마크를 넣었습니다. 회전 각도와 불투명도를 조절하거나 이미지를 워터마크로 쓸 수도 있습니다.", show=spot(0, (120, 240, 475, 600))),
    Lesson("straight", "페이지 편집", "스캔 기울기 보정", covers=("straight",), setup=at_page(4),
           steps=[menu("straight", changed, "스캔 페이지가 기울어져 있으면 자동으로 바로잡습니다.")],
           end="스캔 페이지의 기울기를 보정했습니다. 텍스트를 선택할 수 있는 페이지는 변경되지 않습니다.", show=spot(4, (60, 90, 535, 400))),
    Lesson("clean", "페이지 편집", "스캔 화질 보정", covers=("clean",), setup=at_page(4),
           steps=[
               menu("clean", lambda t: t.boxes()),
               choose(combo("세기"), "강하게", "왼쪽의 원본과 오른쪽의 결과를 비교하세요. '세기' 목록을 클릭하면 보정 정도를 바꿀 수 있습니다."),
               Step("'적용'을 클릭하세요.", button("적용"), changed)],
           end="스캔 페이지의 배경을 희게 보정했습니다. 텍스트를 선택할 수 있는 페이지는 변경되지 않습니다.", show=spot(4, (60, 90, 535, 400))),
]

NEW = [
    Lesson("new", "새 문서", "새 문서 만들기", covers=("new", "새 문서 만들기"),
           steps=[
               new_window(),
               Step("왼쪽 양식 목록에서 '경력증명서'를 클릭하세요.", form("경력증명서"), lambda t: t.front().form["id"] == "career"),
               Step("'작성 예시'를 클릭하세요.", tab("작성 예시"), lambda t: t.front().views.currentIndex() == 1),
               Step("'예시 내용으로 채우기'를 클릭하세요.", button("예시 내용으로 채우기"), lambda t: t.front().sampled),
               Step("'편집 화면에서 열기'를 클릭하세요.", button("편집 화면에서 열기"), button("이대로 열기")),
               Step("예시 내용을 그대로 쓰면 이 확인 창이 열립니다. '이대로 열기'를 클릭하세요.", button("이대로 열기"), lambda t: t.doc and not t.boxes())],
           end="작성한 문서가 편집 화면에서 열렸습니다. 텍스트나 이미지를 추가한 뒤 '저장'을 클릭하면 PDF로 저장됩니다.", show=spot(0, (60, 60, 535, 240))),
    Lesson("new_auto", "새 문서", "자동 입력 정보로 작성", setup=lambda t: (t.open(), t.give_people()),
           steps=[
               new_window(),
               Step("'양식 검색'에 '비밀'을 입력하세요.", field("양식 검색"), do="type", typed="비밀"),
               Step("'비밀 유지 서약서'를 클릭하세요.", form("비밀 유지 서약서"), lambda t: t.front().form["id"] == "secret"),
               Step("'성명' 입력란을 클릭하세요.", field("성명"), lambda t: _named(t) or t.front().popup.isVisible() and t.front().focusWidget() is field("성명")(t)[0]),
               Step("추천 목록에서 '홍길동'을 클릭하세요.", button("홍길동"), _named),
               Step(f"'PDF로 저장'을 클릭하세요. {SAVE}", button("PDF로 저장"), saves(".pdf"))],
           end="등록한 정보로 양식을 채워 저장했습니다. 정보는 설정 메뉴의 '자동 입력 정보 관리'에서 등록합니다.", show=lambda t: t.win.toast),
]

TOOLS = [
    Lesson("ocr", "도구", "텍스트 인식(OCR)", covers=("ocr",), setup=at_page(4),
           steps=[
               menu("ocr", changed, "스캔 페이지에서 텍스트를 인식합니다."),
               Step("인식한 텍스트를 확인하려면 '나란히 보기'를 클릭하세요.", button("나란히 보기"), lambda t: t.look(QTextBrowser)),  # Don't count the progress window shown while text is being read
               close("인식한 텍스트를 확인한 뒤 Esc 키를 눌러 창을 닫으세요.", last_text)],
           end="스캔 페이지에서도 텍스트를 검색하고 복사할 수 있습니다. 인식한 내용은 문서를 저장할 때 함께 저장됩니다.", show=spot(4, (60, 90, 535, 400))),
    Lesson("read_text", "내보내기", "텍스트 추출", covers=("text",), setup=at_page(1),
           steps=[
               menu("text", lambda t: t.boxes()),
               Step(f"'텍스트로 저장'을 클릭하세요. {SAVE}", button("텍스트로 저장"), saves(".txt")),
               close("파일이 저장되었습니다. Esc 키를 눌러 창을 닫으세요.", said("저장되었습니다"))],
           end="문서의 텍스트를 TXT 파일로 저장했습니다. '모두 복사'를 클릭하면 추출한 텍스트를 다른 프로그램에 붙여넣을 수 있습니다.", show=title("도구")),
    Lesson("tables", "내보내기", "표를 Excel로 내보내기", covers=("tables",), setup=at_page(2),
           steps=[menu("tables", saves(".xlsx"), SAVE)],
           end="문서의 표를 Excel 파일로 저장했습니다. 저장한 파일의 금액이 원본과 일치하는지 확인하세요.", show=lambda t: t.win.toast),
    Lesson("mine", "도구", "양식으로 저장", covers=("mine",),
           steps=[
               menu("mine", lambda t: t.boxes(), "현재 문서를 새 문서 양식으로 등록합니다."),
               Step("양식 이름으로 '강의실 신청서'를 입력하세요.", lambda t: t.look(QLineEdit), do="type", typed="강의실 신청서"),
               Step("'확인'을 클릭하세요.", button("확인"), lambda t: forms.has_mine("강의실 신청서"))],
           end="양식을 저장했습니다. '새 문서 만들기'에서 선택해 내용을 입력할 수 있습니다.", show=lambda t: t.win.toast),
    Lesson("fillable", "도구", "입력 가능한 PDF로 저장", covers=("fillable",),
           steps=[menu("fillable", saves(".pdf"), SAVE)],
           end="새 파일을 저장했습니다. 파일을 받은 사람은 PDF 뷰어에서 파일을 열어 입력란을 채울 수 있습니다.", show=lambda t: t.win.toast),
    Lesson("flatten", "도구", "입력 내용과 주석 고정", covers=("flatten",), setup=_rewrite(_marked),
           steps=[
               Step("이 문서에는 다른 PDF 프로그램에서 추가한 형광펜 주석이 있습니다.", spot(1, (62, 118, 430, 154)), do="read"),
               menu("flatten", changed)],
           end="주석이 페이지에 고정되어 따로 수정하거나 삭제할 수 없습니다. 입력란의 내용도 함께 고정됩니다.", show=spot(1, (62, 118, 430, 154))),
    Lesson("hidden", "도구", "숨은 정보 제거", covers=("hidden",), setup=_rewrite(_owned),
           steps=[
               menu("hidden", lambda t: t.boxes()),
               Step("제거할 정보를 확인한 뒤 '제거'를 클릭하세요.", button("제거"), changed)],
           end="문서 속성에서 제목과 작성자 정보를 제거했습니다. 문서를 저장하면 새 파일에 반영됩니다.", show=lambda t: t.win.toast),
    Lesson("seam", "입력 및 편집", "간인 찍기", covers=("seam",), answers={"open": [tourdoc.STAMP]},
           steps=[
               menu("seam", lambda t: t.boxes()),
               Step("'불러오기'를 클릭하세요. 튜토리얼에서는 예제 도장이 자동으로 선택됩니다.", button("불러오기"), lambda t: button("불러오기")(t).parent().rec),
               Step("'간인 찍기'를 클릭하세요.", button("간인 찍기"), lambda t: t.items(Picture))],
           end="앞뒤 페이지의 가장자리에 도장이 절반씩 찍혔습니다.", show=made(Picture, 0)),
    Lesson("compare", "도구", "PDF 텍스트 비교", covers=("compare",), setup=at_page(1), answers={"open": [tourdoc.CHANGED]},
           steps=[
               menu("compare", lambda t: t.boxes(), FILE),
               Step("예제 문서에 스캔 페이지가 있어 확인 창이 표시됩니다. '제외하고 비교'를 클릭하세요.", button("제외하고 비교"), lambda t: isinstance(t.front(), Compare)),
               Step("두 번째 변경 항목을 클릭하세요.", cell(1), lambda t: t.front().list.currentRow() == 1),
               close("두 문서에서 색으로 표시된 부분을 확인한 뒤 Esc 키를 눌러 창을 닫으세요.", compared)],
           end="두 문서에서 변경된 텍스트를 확인했습니다. 이미지와 서식은 비교하지 않습니다.", show=title("도구")),
    Lesson("macro", "도구", "일괄 작업", covers=("macro",), setup=lambda t: t.open(tourdoc.MORE),
           steps=[
               menu("macro", lambda t: t.boxes()),
               Step("'이름'에 '번호 삽입'을 입력하세요.", beside("이름"), do="type", typed="번호 삽입"),
               Step("'페이지 번호 삽입'을 선택하세요.", check("페이지 번호 삽입"), lambda t: t.look(QCheckBox, lambda w: w.text() == "페이지 번호 삽입").isChecked()),
               Step("다음에도 사용할 수 있도록 '저장'을 클릭하세요.", button("저장"), lambda t: t.win.store.get("macros")),
               Step("'현재 문서에 적용'을 클릭하세요.", button("현재 문서에 적용"), changed)],
           end="저장한 작업을 현재 문서에 적용했습니다. '여러 파일에 적용'을 클릭하면 선택한 PDF마다 결과가 새 파일로 저장됩니다.", show=spot(0, (250, 780, 345, 832))),
    Lesson("folder", "도구", "폴더 내 검색", covers=("folder",), setup=lambda t: t.close_doc(), answers={"folder": "."},
           steps=[
               menu("folder", lambda t: t.boxes()),
               Step("'폴더 추가'를 클릭하세요. 튜토리얼에서는 예제 파일이 있는 폴더가 자동으로 선택됩니다.", button("폴더 추가"), lambda t: t.win.search_open.index.count()),
               Step("'주차'를 입력한 뒤 Enter 키를 누르세요.", lambda t: t.win.search_open.q, lambda t: t.win.search_open.list.count(), do="type", typed="주차", keys=("Return",)),
               Step("검색 결과를 두 번 클릭하세요.", _found, lambda t: t.doc, do="double"),
               close("검색 결과에서 선택한 파일이 열렸습니다. Esc 키를 눌러 검색 창을 닫으세요.", _found)],
           end="폴더에 있는 PDF·DOCX·XLSX·TXT 파일의 내용을 한 번에 검색할 수 있습니다.", show=spot(0, (60, 78, 400, 180))),
]

EXPORT = [
    Lesson("compress", "내보내기", "PDF 압축", covers=("compress",),
           steps=[
               menu("compress", lambda t: t.boxes()),
               choose(combo("목표 크기"), "화질 우선", "예제 파일은 이미 5MB보다 작습니다. 다른 크기를 선택하려면 '목표 크기' 목록을 클릭하세요."),
               Step(f"'저장 위치 선택'을 클릭하세요. {SAVE}", button("저장 위치 선택"), saves(".pdf"))],
           end="압축한 PDF를 저장했습니다. 텍스트는 그대로 두고 사진과 스캔 이미지의 화질만 조정합니다.", show=lambda t: t.win.toast),
    Lesson("scanned", "내보내기", "스캔한 것처럼 저장", covers=("scanned",),
           steps=[
               menu("scanned", lambda t: t.boxes()),
               choose(combo("색상"), "회색조", "왼쪽의 원본과 오른쪽의 결과를 비교하세요. '색상' 목록을 클릭하면 컬러, 회색조, 흑백 중에서 선택할 수 있습니다."),
               Step(f"'저장 위치 선택'을 클릭하세요. {SAVE}", button("저장 위치 선택"), saves(".pdf"))],
           end="각 페이지를 이미지로 바꿔 PDF로 저장했습니다. 저장한 PDF에서는 텍스트를 선택할 수 없습니다.", show=lambda t: t.win.toast),
    Lesson("images", "내보내기", "페이지를 이미지로 저장", covers=("images",),
           steps=[
               menu("images", lambda t: t.boxes()),
               choose(combo("형식"), "JPG", "저장할 이미지 형식을 선택하려면 '형식' 목록을 여세요."),
               Step(f"'저장 폴더 선택'을 클릭하세요. {SAVE}", button("저장 폴더 선택"), saves(".jpg", 5))],
           end="페이지마다 이미지 파일을 하나씩 저장했습니다.", show=lambda t: t.win.toast),
    Lesson("photos", "내보내기", "문서 내 이미지 저장", covers=("photos",),
           steps=[
               menu("photos", lambda t: t.boxes()),
               Step("'모두 선택'을 클릭하세요.", button("모두 선택"), lambda t: len(t.front().picked()) == 2),
               Step(f"'선택한 이미지 저장'을 클릭하세요. {SAVE}", button("선택한 이미지 저장"), saves(".jpg", 2)),
               close("이미지가 저장되었습니다. Esc 키를 눌러 창을 닫으세요.", said("저장했습니다"))],
           end="문서에 들어 있는 이미지 2개를 파일로 저장했습니다.", show=title("내보내기")),
    Lesson("word", "내보내기", "Word, PowerPoint 및 텍스트로 저장", covers=("word", "ppt", "txt"), setup=at_page(1),
           steps=[
               menu("word", button("텍스트 인식 후 저장"), SAVE),
               Step("스캔한 페이지가 있으면 저장 방법을 선택합니다. '텍스트 인식 후 저장'을 클릭하세요.", button("텍스트 인식 후 저장"), saves(".docx")),
               menu("ppt", button("텍스트 인식 후 저장"), SAVE),
               Step("'텍스트 인식 후 저장'을 클릭하세요.", button("텍스트 인식 후 저장"), saves(".pptx")),
               menu("txt", saves(".txt"))],
           end="문서를 Word, PowerPoint, TXT 파일로 저장했습니다. TXT 파일에는 표와 이미지가 포함되지 않습니다.", show=lambda t: t.win.toast),
]

SAVING = [
    Lesson("password", "저장 및 인쇄", "암호 설정", covers=("password",),
           steps=[
               menu("password", lambda t: t.boxes()),
               choose(combo("열기 암호"), "암호 설정", "'열기 암호' 목록을 클릭하세요."),
               Step("'새 암호'에 '1234'를 입력하세요.", beside("새 암호"), do="type", typed="1234"),
               Step("'암호 확인'에 같은 암호를 입력하세요.", beside("암호 확인"), do="type", typed="1234"),
               Step("'적용'을 클릭하세요.", button("적용"), lambda t: t.doc.info.password)],
           end="문서를 저장하면 암호가 적용됩니다. 암호를 잊으면 파일을 열 수 없습니다.", show=bar("저장")),
    Lesson("meta", "저장 및 인쇄", "문서 속성", covers=("meta",),
           steps=[
               menu("meta", lambda t: t.boxes()),
               Step("'제목'에 '강의실 사용 신청서'를 입력하세요.", beside("제목"), do="type", typed="강의실 사용 신청서"),
               Step("'작성자'에 '홍길동'을 입력하세요.", beside("작성자"), do="type", typed="홍길동"),
               Step("'적용'을 클릭하세요.", button("적용"), changed)],
           end="문서를 저장하면 새 파일의 문서 속성에 제목과 작성자가 기록됩니다. 파일을 받은 사람도 속성에서 확인할 수 있습니다.", show=lambda t: t.win.toast),
    Lesson("print", "저장 및 인쇄", "인쇄", covers=("print", "인쇄"),
           steps=[
               Step("'인쇄'를 클릭하세요.", bar("인쇄"), lambda t: t.boxes()),
               Step("'매수'에 2를 입력하세요.", beside("매수"), lambda t: t.front().copies.value() == 2, do="type", typed="2"),
               choose(combo("한 장당 페이지 수"), "한 장에 2페이지", "'한 장당 페이지 수' 목록을 클릭하세요."),
               Step("왼쪽 미리 보기에서 인쇄할 페이지의 배치를 확인하세요.", lambda t: t.front().sheet, do="read"),
               Step("'인쇄'를 클릭하면 문서가 프린터로 전송됩니다. 튜토리얼에서는 '취소'를 클릭해 인쇄 창을 닫으세요.", button("취소"), lambda t: not t.boxes())],
           end="인쇄 창에서 매수와 배치를 설정했습니다. Ctrl+P를 눌러 인쇄 창을 열 수도 있습니다.", show=bar("인쇄")),
    Lesson("recover", "저장 및 인쇄", "저장하지 않은 작업 복구", covers=("recover",), setup=_crashed,
           steps=[
               menu("recover", lambda t: t.boxes(), "프로그램이 갑자기 종료됐을 때는 이 메뉴에서 저장하지 못한 작업을 복구할 수 있습니다."),
               Step("복구할 작업을 확인한 뒤 '복구'를 클릭하세요.", button("복구"), lambda t: t.items(Text))],
           end="저장하지 않은 작업을 복구했습니다. 내용을 확인한 뒤 '저장'을 클릭하세요.", show=made(Text)),
]

SETUP = [
    Lesson("profile", "설정", "자동 입력 정보 관리", covers=("profile",),
           steps=[
               menu("profile", lambda t: t.boxes()),
               Step("'개인'을 클릭하세요.", tab("개인"), lambda t: t.front().tabs.currentIndex() == 1),
               Step("'성명'에 '홍길동'을 입력하세요.", beside("성명 *"), do="type", typed="홍길동"),
               Step("'연락처'에 '010-0000-0000'을 입력하세요.", beside("연락처"), do="type", typed="010-0000-0000"),
               Step("'저장'을 클릭하세요.", button("저장"), lambda t: t.win.vault.get("people"))],
           end="새 문서를 만들거나 입력란을 채울 때 등록한 정보가 추천 목록에 표시됩니다. 이 정보는 이 PC에만 저장됩니다.", show=title("설정")),
    Lesson("shortcut", "설정", "바로 가기 및 '보내기' 메뉴", covers=("shortcut", "sendto"),
           steps=[
               menu("shortcut", None, "튜토리얼에서는 바로 가기를 만들지 않습니다."),
               menu("sendto", None, "튜토리얼에서는 '보내기' 메뉴에 요랑이 PDF를 추가하지 않습니다.")],
           end="바탕 화면의 바로 가기에 PDF 파일을 끌어다 놓거나 파일 탐색기의 '보내기' 메뉴에서 '요랑이 PDF'를 선택하면 파일이 열립니다.", show=title("설정")),
    Lesson("mini", "도구", "요랑이 PDF 도구", covers=("mini",),
           steps=[menu("mini", None, "튜토리얼에서는 도구 창을 열지 않습니다.")],
           end="요랑이 PDF 도구에서는 파일을 열지 않고 병합·분할·추출·변환할 수 있습니다. 시작 메뉴에서 바로 실행할 수도 있습니다.", show=title("설정")),
    Lesson("default", "설정", "기본 PDF 프로그램 설정", covers=("openwith", "default"),
           steps=[
               menu("openwith", None, "PDF 파일의 '연결 프로그램' 목록에 요랑이 PDF를 표시할지 선택할 수 있습니다. 튜토리얼에서는 이 설정을 바꾸지 않습니다."),
               menu("default", None, "튜토리얼에서는 Windows 설정이 열리지 않습니다.")],
           end="Windows 설정이 열리면 '.pdf'에 연결된 앱을 클릭한 뒤 '요랑이 PDF'를 선택하세요. 이후 PDF 파일을 두 번 클릭하면 요랑이 PDF로 열립니다.", show=title("설정")),
    Lesson("help", "설정", "단축키 및 도움말", covers=("help",),
           steps=[
               menu("help", lambda t: t.boxes()),
               Step("자주 사용하는 단축키를 확인한 뒤 '닫기'를 클릭하세요.", button("닫기"), lambda t: not t.boxes())],
           end="F1 키를 누르면 단축키를 다시 확인할 수 있습니다.", show=title("설정")),
]

LESSONS = START + PAGES + NEW + TOOLS + EXPORT + SAVING + SETUP
