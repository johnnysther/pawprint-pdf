"""Window for making a blank document, and buttons for tidily arranging several selected items."""
import re

from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QButtonGroup, QComboBox, QFormLayout, QGridLayout, QRadioButton, QSpinBox, QVBoxLayout, QWidget

from ..forms import josa_of
from .widgets import Dialog, button, label, row

SIZES = {"A4 세로": (595.28, 841.89), "A4 가로": (841.89, 595.28), "A3 가로": (1190.55, 841.89), "와이드 화면 (16:9)": (960, 540), "표준 화면 (4:3)": (720, 540)}


# Recommended layout for each kind of document. (subheading, what to write)
PLANS = {
    "보고서": [("보고 목적", "이 보고서를 작성한 이유를 한두 문장으로 적으세요."), ("현황", "지금 상황을 숫자와 날짜로 적으세요."), ("문제점", "해결해야 할 일을 중요한 순서대로 적으세요."), ("개선 방안", "문제점마다 어떻게 해결할지 적으세요."),
            ("추진 일정", "할 일과 날짜, 담당자를 적으세요."), ("요청 사항", "결정하거나 지원해야 할 내용을 적으세요.")],
    "제안서": [("제안 배경", "상대방이 겪는 불편이나 필요로 하는 것을 적으세요."), ("제안 내용", "무엇을 어떻게 할지 적으세요."), ("기대 효과", "제안대로 하면 달라지는 점을 적으세요."), ("추진 일정", "시작일과 종료일, 단계별 할 일을 적으세요."),
            ("비용", "항목별 금액과 합계를 적으세요."), ("회사 소개", "비슷한 일을 한 경험을 적으세요."), ("문의", "담당자 이름과 연락처를 적으세요.")],
    "기획안": [("기획 배경", "이 일을 하려는 이유를 적으세요."), ("목표", "이루려는 결과를 숫자로 적으세요."), ("대상", "누구를 위한 일인지 적으세요."), ("세부 내용", "진행할 내용을 순서대로 적으세요."), ("일정", "준비, 진행, 마무리 단계별로 날짜를 적으세요."),
            ("예산", "필요한 비용을 항목별로 적으세요."), ("역할 분담", "맡을 일과 담당자를 적으세요.")],
    "안내문": [("안내 내용", "알리려는 내용을 한두 문장으로 적으세요."), ("일시와 장소", "날짜, 시간, 장소를 적으세요."), ("대상", "누구에게 해당하는지 적으세요."), ("신청 방법", "신청 기간과 방법을 적으세요."), ("준비물", "가져와야 할 것을 적으세요."), ("문의", "담당자 이름과 연락처를 적으세요.")],
    "회의록": [("회의 개요", "날짜, 장소, 참석자를 적으세요."), ("안건", "논의할 내용을 적으세요."), ("논의 내용", "안건별로 나온 의견을 적으세요."), ("결정 사항", "결정한 내용만 따로 적으세요."), ("할 일", "할 일과 담당자, 마감일을 적으세요."), ("다음 회의", "다음 회의 날짜와 안건을 적으세요.")],
    "결과 보고서": [("행사 개요", "행사 이름, 날짜, 장소를 적으세요."), ("진행 내용", "진행한 내용을 순서대로 적으세요."), ("참여 현황", "참여 인원을 숫자로 적으세요."), ("예산 사용", "계획한 금액과 사용한 금액을 적으세요."), ("잘된 점", "다음에도 계속할 일을 적으세요."), ("아쉬운 점", "다음에 고칠 점을 적으세요.")],
}


class Outline(QWidget):
    """Suggests the next section to write while the title and body are typed. Looks at the subheadings written and lists the missing ones in order."""

    def __init__(self, edit, store):
        """edit is the field where the body is typed."""
        super().__init__()
        self.edit, self.store = edit, store
        self.kind = QComboBox()
        self.kind.setAccessibleName("추천 구성")
        self.kind.addItems(PLANS)
        last = store.get("outline", "")
        self.kind.setCurrentText(last if last in PLANS else "보고서")
        self.next = button("", self._add, tip="내용의 맨 끝에 소제목을 추가합니다")
        self.all = button("모두 추가", self._all, tip="남은 소제목을 모두 추가합니다")
        self.told = label("", "sub", True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.setSpacing(6)
        lay.addLayout(row(label("추천 구성"), self.kind, None, gap=8))
        lay.addWidget(self.told)
        lay.addLayout(row(self.next, self.all, None, gap=6))
        self.kind.currentTextChanged.connect(self._chosen)
        edit.textChanged.connect(self._look)
        self._look()

    def _chosen(self, s):
        self.store.set("outline", s)
        self._look()

    def left(self):
        """Sections not written yet. A subheading with a number in front or different spacing still counts as written."""
        flat = lambda s: re.sub(r"[\s\d.)#:]", "", s)
        heads = {flat(s) for s in self.edit.toPlainText().split("\n") if s.lstrip().startswith("#")}
        return [x for x in PLANS[self.kind.currentText()] if flat(x[0]) not in heads]

    def _look(self):
        left = self.left()
        self.next.setVisible(bool(left))
        self.all.setVisible(len(left) > 1)
        if left:
            self.next.setText(f"'{left[0][0]}' 추가")
            self.told.setText(f"다음 항목으로 '{left[0][0]}'{josa_of(left[0][0], '을')} 추천합니다. {left[0][1]}")
        else:
            self.told.setText("추천 항목을 모두 추가했습니다. 내용을 확인한 뒤 저장하세요.")

    def _put(self, heads):
        """Appends subheadings to the end of the body and puts the cursor below. With several, it goes below the first one."""
        old = self.edit.toPlainText().rstrip("\n")
        c = self.edit.textCursor()
        c.movePosition(QTextCursor.End)
        tail = len(self.edit.toPlainText()) - len(old)
        for _ in range(tail):
            c.deletePreviousChar()
        first = ("\n\n" if old else "") + f"# {heads[0]}\n"
        c.beginEditBlock()
        c.insertText(first + "".join(f"\n\n# {h}\n" for h in heads[1:]))
        c.endEditBlock()
        c.setPosition(len(old) + len(first))
        self.edit.setTextCursor(c)
        self.edit.setFocus()
        self.edit.ensureCursorVisible()

    def _add(self):
        if left := self.left():
            self._put([left[0][0]])

    def _all(self):
        if left := self.left():
            self._put([h for h, _ in left])


class Blank(Dialog):
    """Decides how to write a blank document. With free placement, a blank page is opened in the edit view."""
    picks = True

    def __init__(self, parent, store):
        super().__init__(parent)
        self.setWindowTitle("빈 문서 만들기")
        self.store, last = store, store.get("blank", {})
        self.free, self.plain = QRadioButton("자유롭게 배치"), QRadioButton("제목과 내용 입력")
        both = QButtonGroup(self)
        for b in (self.free, self.plain):
            both.addButton(b)
        self.size, self.n = QComboBox(), QSpinBox(minimum=1, maximum=100, value=1)
        self.size.addItems(SIZES)
        self.size.setCurrentText(last.get("size", "A4 세로") if last.get("size") in SIZES else "A4 세로")
        self.how = QWidget()
        f = QFormLayout(self.how)
        f.setContentsMargins(24, 2, 0, 0)
        f.addRow("페이지 크기", self.size)
        f.addRow("페이지 수", self.n)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(8)
        for b, t, more in ((self.free, "텍스트, 이미지, 도형을 추가하고 원하는 위치로 옮길 수 있습니다.", self.how), (self.plain, "글 위주의 문서를 작성할 수 있습니다. 문서 종류를 선택하면 그에 맞는 구성을 추천합니다.", None)):
            lay.addWidget(b)
            s = label(t, "sub", True)
            s.setContentsMargins(24, 0, 0, 0)
            lay.addWidget(s)
            if more:
                lay.addWidget(more)
                lay.addSpacing(6)
        lay.addSpacing(10)
        self.go = button("만들기", self.accept, "main")
        lay.addLayout(row(None, button("취소", self.reject), self.go, gap=8))
        self.free.toggled.connect(self.how.setEnabled)
        self.setMinimumWidth(400)
        (self.plain if last.get("plain") else self.free).setChecked(True)
        self.how.setEnabled(self.free.isChecked())
        self.go.setFocus()

    def wants(self):
        """(width, height, page count). None for a document where title and body are typed."""
        self.store.set("blank", {"size": self.size.currentText(), "plain": self.plain.isChecked()})
        return None if self.plain.isChecked() else (*SIZES[self.size.currentText()], self.n.value())


def tidy_panel(win, lay, ms):
    """Buttons that align selected items or space them evenly."""
    lay.addWidget(label("맞춤", "group"))
    g = QGridLayout()
    g.setSpacing(6)
    for i, (t, how) in enumerate((("왼쪽", "left"), ("가운데", "center"), ("오른쪽", "right"), ("위쪽", "top"), ("중간", "middle"), ("아래쪽", "bottom"))):
        g.addWidget(button(t, lambda _=0, how=how: win._safe(lambda: win.view.arrange(how)), tip=f"선택한 항목을 {t}에 맞춥니다"), i // 3, i % 3)
    lay.addLayout(g)
    lay.addSpacing(6)
    lay.addWidget(label("간격", "group"))
    two = [button(t, lambda _=0, how=how: win._safe(lambda: win.view.arrange(how)), tip="선택한 항목 사이의 간격을 같게 맞춥니다") for t, how in (("가로 간격을 같게", "across"), ("세로 간격을 같게", "down"))]
    for b in two:
        b.setEnabled(len(ms) > 2)
    lay.addLayout(row(*two, gap=6))
    lay.addSpacing(6)
