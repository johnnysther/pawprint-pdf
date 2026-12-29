"""Command search. Type part of a name, or only the initial consonants, to open a menu command, form or recent document directly. Called on first use."""
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtWidgets import QDialog, QFrame, QLabel, QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout

from .. import forms, lang
from .afar import GONE

CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
ALSO = {  # words people use that differ from the menu names
    "measure": "자 재기 치수 축척 면적 평수 둘레 도면", "put_shape": "다각형 꺾은선 곡선 구름 사각형 원 화살표",
    "merge": "합치기", "desk": "합치기 나누기 쪼개기", "extract": "빼내기 나누기", "del_page": "지우기", "del_blank": "백지 공백 지우기 스캔", "fit_size": "용지 A4 A3 통일 크기 변경 확대 축소", "put_image": "직인 인감 사인 서명 찍기 바꾸기 교체", "put_mask": "마스킹 검정", "put_text": "글자 쓰기 넣기",
    "body": "글자 고치기 수정 오타", "ocr": "글자 인식 스캔", "compress": "용량 줄이기", "seam": "도장", "print": "프린트 출력", "find": "검색 바꾸기 모두 가리기", "tables": "엑셀", "word": "워드", "ppt": "파워포인트 PPT 슬라이드 변환",
    "make_stamp": "직인 인감 사인", "draw_sign": "사인 손글씨 펜 서명 만들기", "brush": "모양 복사 글꼴 크기 색 스타일", "halve": "나누기 책 스캔 두 쪽", "last": "닫은 파일", "images": "그림 JPG PNG 변환 한 장으로 길게 이어 붙이기 카카오톡", "print_pic": "사진 그림 옮기기 이동 크기 바꾸기 교체 삭제", "copy_file": "첨부 카카오톡 메신저 메일 보내기", "night": "야간 어두운 종이 반전 다크 모드", "watermark": "바둑판 반복 대외비 사본", "photos": "그림 사진", "password": "비밀번호 잠금", "mini": "합치기 나누기 쪼개기 변환", "private": "주민등록번호 전화번호 여권번호 운전면허번호 주소", "crop": "여백 잘라내기", "header": "꼬리말 머리말", "show": "발표 프레젠테이션",
    "fill": "양식 빈칸 작성", "straight": "수평 삐뚤어진", "scanned": "복합기 팩스 인쇄 스캔본 스캐너", "clean": "선명 하얗게 그림자 누런 배경 제거 보정", "snip": "영역 복사 카카오톡 화면 잘라 스크린샷 표 엑셀", "profile": "내 정보", "rot_r": "돌리기", "rot_l": "돌리기", "undo": "되돌리기", "help": "키보드", "mode_dark": "다크 모드",
    **{f"tips_{k}": "안내 표시 시간 알림 끄기" for k in (3, 5, 7, 0)}}


def _parts(c):
    """(initial consonant, vowel, final consonant) of one Hangul syllable. None if it is not Hangul."""
    n = ord(c) - 0xAC00
    return (CHO[n // 588], n % 588 // 28, n % 28) if 0 <= n < 11172 else None


def _same(q, c):
    """Whether the typed character q matches the character c of a name. An initial consonant alone, or a syllable whose final consonant is not typed yet, also
    matches."""
    if q == c:
        return True
    p = _parts(c)
    if not p:
        return False
    if q in CHO:
        return q == p[0]
    k = _parts(q)
    return bool(k) and not k[2] and k[:2] == p[:2]


def match(word, name):
    """How well word matches name. Smaller is better, None if it does not match. Spacing and letter case are ignored."""
    w, s = "".join(word.lower().split()), "".join(name.lower().split())
    heads = {len("".join(name[:i].split())) for i in range(len(name)) if not i or not name[i - 1].isalnum()}  # the starts of words
    if not w:
        return 0
    ats = [i for i in range(len(s) - len(w) + 1) if all(map(_same, w, s[i:i + len(w)]))]
    if ats:
        return min(i / 10 + 20 * (i not in heads) for i in ats)
    i = 0  # also found when typed with characters skipped, as in 'pesak'
    for c in s:
        i += i < len(w) and _same(w[i], c)
    return 100 + len(s) if i == len(w) and len(w) > 1 else None


def rows(win):
    """What can be found [(name, text shown on the right, extra search words, action)]"""
    out = []

    def walk(menu, path):
        for a in menu.actions():
            t, _, key = a.text().partition("\t")
            if a.menu():
                if a.menu() is not win.recent_menu:
                    walk(a.menu(), t)
            elif t and a.isEnabled() and not a.isSeparator():
                k = next((k for k, x in win.acts.items() if x is a), "")
                if k != "palette":
                    out.append((t, " ".join(x for x in (path, key or a.shortcut().toString()) if x), ALSO.get(k, ""), a.trigger))
    walk(win.menuBar(), "")
    for f in forms.mine() + forms.FORMS if lang.korean() else ():  # Forms exist only in Korean
        out.append((f["name"], "새 문서", f["group"], lambda f=f: win._safe(lambda: win.new_document(f["id"]))))
    for p in win.store.get("recent", []):
        if win.there.known.get(p) is not GONE:
            out.append((lang.raw(Path(p).name), "최근 문서", "", lambda p=p: win._safe(lambda: win.open_path(p))))
    return out


def search(all_, word, most=12):
    got = []
    for i, r in enumerate(all_):
        k, also = match(word, r[0]), match(word, r[2]) if r[2] else None
        k = k + 4 if k and r[1] in ("새 문서", "최근 문서") else k  # unless it matches the start of the name, menu commands go first
        k = min([x for x in (k, None if also is None else also + 40) if x is not None], default=None)
        if k is not None:
            got.append((k, i, r))
    return [r for *_, r in sorted(got, key=lambda x: x[:2])[:most]]


class _Line(QLineEdit):
    """Search even while Hangul is being composed. textEdited arrives only after composition ends."""

    def inputMethodEvent(self, e):
        super().inputMethodEvent(e)
        if e.preeditString():
            n = self.cursorPosition()
            self.textEdited.emit(self.text()[:n] + e.preeditString() + self.text()[n:])


class Palette(QDialog):
    def __init__(self, win):
        super().__init__(win, Qt.Popup | Qt.FramelessWindowHint)
        self.win, self.all, self.now = win, rows(win), []
        self.setObjectName("palette")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        box = QFrame(objectName="pop")
        lay.addWidget(box)
        v = QVBoxLayout(box)
        v.setContentsMargins(10, 10, 10, 10)
        v.setSpacing(8)
        self.edit, self.list, self.none = _Line(placeholderText="기능·양식·최근 문서 찾기 (예: ㅎㅈ, 도장, 합치기)" if lang.korean() else "기능 및 최근 문서 찾기"), QListWidget(), QLabel("검색 결과가 없습니다.", objectName="sub")
        self.edit.setAccessibleName("기능 찾기")
        self.list.setFocusPolicy(Qt.NoFocus)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        for w in (self.edit, self.list, self.none):
            v.addWidget(w)
        self.edit.textEdited.connect(self._find)
        self.edit.installEventFilter(self)
        self.list.itemClicked.connect(lambda it: self._run(self.list.row(it)))
        self.setFixedWidth(min(520, win.width() - 40))
        self._find("")
        self.move(win.mapToGlobal(QPoint((win.width() - self.width()) // 2, 86)))

    def _find(self, word):
        n = word.strip()
        self.now = search(self.all, word)
        d = self.win.doc
        if d and n.isdecimal() and 0 < int(n) <= len(self.win.view.pages):
            go = int(n) - 1
            self.now.insert(0, (f"{n}페이지로 이동", "", "", lambda: self.win._safe(lambda: self.win.turn(lambda: self.win.view.leap(lambda: self.win.view.go(go))))))
        self.list.clear()
        for name, more, *_ in self.now:
            it = QListWidgetItem(name)
            self.list.addItem(it)
            line = QLabel(more, objectName="sub")
            line.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            line.setAttribute(Qt.WA_TransparentForMouseEvents)
            line.setContentsMargins(0, 0, 10, 0)
            self.list.setItemWidget(it, line)
        self.list.setCurrentRow(0)
        self.none.setVisible(not self.now)
        self.list.setVisible(bool(self.now))
        self.list.setFixedHeight(max(1, sum(self.list.sizeHintForRow(i) for i in range(self.list.count())) + 6))
        self.adjustSize()

    def _run(self, i):
        if 0 <= i < len(self.now):
            fn = self.now[i][3]
            self.accept()
            fn()

    def eventFilter(self, w, e):
        if e.type() == QEvent.KeyPress:
            k, n = e.key(), self.list.count()
            if k in (Qt.Key_Down, Qt.Key_Up) and n:
                self.list.setCurrentRow((self.list.currentRow() + (1 if k == Qt.Key_Down else -1)) % n)
                return True
            if k in (Qt.Key_Return, Qt.Key_Enter):
                self._run(self.list.currentRow())
                return True
        return super().eventFilter(w, e)
