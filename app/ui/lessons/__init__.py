"""Collects the tutorial lessons in the order they appear in the list. When adding a lesson file, put it in FILES below. For how to write lessons, see kit.py and
first.py."""
from PySide6.QtWidgets import QToolButton

from . import first, view, work

GROUPS = ["기본 사용법", "입력 및 편집", "가리기 및 지우기", "페이지 편집", "새 문서", "도구", "내보내기", "저장 및 인쇄", "보기", "설정"]
FILES = first, view, work
ALL = sorted((x for f in FILES for x in f.LESSONS), key=lambda x: GROUPS.index(x.group))  # Within the same group, keep the written order
# Menus and buttons the lessons don't cover, and why
LEFT_OUT = {"quit": "프로그램을 끝내는 메뉴라 따로 익힐 것이 없다", "copy_file": "한 번 누르면 끝나는 메뉴다", "night": "한 번 누르면 바뀌는 메뉴다", "about": "버전과 라이선스를 보여 주는 창이다", "tour": "지금 보고 있는 튜토리얼이다",
            "palette": "이름을 입력하면 바로 실행되는 창이라 입력란의 예시로 충분하다", "last": "한 번 누르면 끝나는 메뉴다", "next_file": "한 번 누르면 끝나는 메뉴다", "prev_file": "한 번 누르면 끝나는 메뉴다",
            **{f"tone_{k}": "색을 선택하면 바로 바뀌는 메뉴다" for k in ("sky", "mint", "green", "violet", "pink", "orange", "red", "blue", "gray", "own")},
            **{f"tips_{k}": "시간을 선택하면 바로 바뀌는 메뉴다" for k in (3, 5, 7, 0)},
            "draw_sign": "창에 서명을 그린 뒤에는 '도장 만들기'와 순서가 같다", "brush": "텍스트를 차례로 클릭하면 끝나는 메뉴다",
            "update": "웹 브라우저를 여는 메뉴다", **{f"lang_{k}": "언어를 선택하는 메뉴다" for k in ("ko", "en", "ja", "zh")}}


def features(win):
    """Every feature of the program. Menus are names from acts, the toolbar uses button names."""
    return set(win.acts) | {b.accessibleName().split(" (")[0] for b in win.bar.findChildren(QToolButton)} | {win.page_no.accessibleName()}


def uncovered(win):
    """Features not yet covered by any lesson."""
    return features(win) - {k for x in ALL for k in x.covers} - LEFT_OUT.keys()
