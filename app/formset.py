"""List of forms. States what is entered (fields) and in what order it is laid out (blocks). forms.py does the drawing."""
from dataclasses import dataclass, replace

from .suggest import kind_of


# fields that keep a short name to match saved info, but use the formal name on screen and in documents
FORMAL = {"사업자번호": "사업자등록번호", "법인번호": "법인등록번호", "부가세": "부가가치세", "귀속 월": "급여 귀속월"}


@dataclass
class Field:
    key: str
    kind: str = ""
    default: str = ""      # can be filled from saved info, like {today} or {company name}
    multi: bool = False
    hint: str = ""
    need: bool | str = False   # if another field's name is given, required only when that field is filled in
    cols: tuple = ()       # columns of a table field (name, width, kind). Kinds are text, center, number, multiply, money
    rows: tuple = ()       # rows prefilled in the table
    ok: str = ""           # not printed if 'Do not agree' is chosen in this field
    each: bool | None = None  # whether the value differs per person in batch creation from a roster. If unset, judged by the field kind
    label: str = ""        # name shown on screen. If empty, key is used
    old: str = ""          # name before the change. Used to find columns in previously saved rosters

    def __post_init__(self):
        self.kind = self.kind or kind_of(self.key)
        self.label = self.label or FORMAL.get(self.key, self.key)


def F(*a, **k):
    return Field(*a, **k)


ORG = [F("회사명", default="{회사명}", need=True), F("대표자 직함", "text", default="대표이사"), F("대표자", default="{대표자}", need=True)]
STAMP = F("도장", "stamp")
CHIEF = F("대표자 직함", "text", hint="대표이사, 회장, 원장", need="대표자", each=False)  # the form is also used outside companies, so this is not prefilled
_ITEM = [("품목", 170, "글"), ("규격", 75, "글"), ("수량", 45, "수"), ("단가", 85, "수"), ("금액", 100, "곱")]

FORMS = [
    dict(id="employ", name="재직증명서", file="{성명}_재직증명서", fields=[
        F("문서번호", "text", hint="2026-001"), F("성명", need=True), F("생년월일"), F("주소"), F("소속"), F("직위"), F("입사일", "join", need=True),
        F("제출처", "text", hint="가나다은행"), F("용도", hint="은행 제출용"), F("발급일", default="{오늘}"), *ORG, STAMP],
        blocks=[("title", "재직증명서"), ("docno", "문서번호"), ("open",), ("table", [[("성명", "성명"), ("생년월일", "생년월일")],
                [("주소", "주소")], [("소속", "소속"), ("직위", "직위")], [("입사일", "입사일"), ("근속 기간", "근속기간")], [("?제출처", "제출처"), ("용도", "용도")]]),
                ("gap", 60), ("text", "위 사람이 {입사일}부터 {발급일} 현재까지\n당사에 재직하고 있음을 증명합니다."), ("to", 560),
                ("sign", "발급일", "회사명", "{대표자 직함}", "대표자"), ("close", 700)]),
    dict(id="career", name="경력증명서", file="{성명}_경력증명서", fields=[
        F("문서번호", "text", hint="2026-001"), F("성명", need=True), F("생년월일"), F("주소"), F("소속"), F("직위"), F("입사일", "join", need=True), F("퇴사일", need=True),
        F("담당 업무", multi=True), F("제출처", "text"), F("용도"), F("발급일", default="{오늘}"), *ORG, STAMP],
        blocks=[("title", "경력증명서"), ("docno", "문서번호"), ("open",), ("table", [[("성명", "성명"), ("생년월일", "생년월일")],
                [("주소", "주소")], [("소속", "소속"), ("직위", "직위")], [("근무 기간", "{입사일} ~ {퇴사일} {근무기간}")],
                [("담당 업무", "담당 업무")], [("?제출처", "제출처"), ("용도", "용도")]]),
                ("gap", 50), ("text", "위 사람은 위와 같이 당사에서 근무하였음을 증명합니다."), ("to", 560),
                ("sign", "발급일", "회사명", "{대표자 직함}", "대표자"), ("close", 700)]),
    dict(id="release", name="해촉증명서", file="{성명}_해촉증명서", fields=[
        F("문서번호", "text", hint="2026-001"), F("성명", need=True), F("생년월일"), F("주소"), F("용역 내용"), F("위촉일", "date", need=True), F("해촉일", "date", need=True),
        F("제출처", "text", hint="국민건강보험공단"), F("용도", hint="보험료 조정 신청용"), F("발급일", default="{오늘}"), F("회사명", default="{회사명}", need=True),
        F("사업자번호", default="{사업자번호}"), F("대표자 직함", "text", default="대표이사"), F("대표자", default="{대표자}", need=True), STAMP],
        blocks=[("title", "해촉증명서"), ("docno", "문서번호"), ("open",), ("table", [[("성명", "성명"), ("생년월일", "생년월일")], [("주소", "주소")],
                [("회사명", "회사명"), ("사업자번호", "사업자번호")], [("용역 내용", "용역 내용")], [("용역 기간", "{위촉일} ~ {해촉일}")],
                [("?제출처", "제출처"), ("용도", "용도")]]), ("gap", 60), ("text", "위 사람이 {해촉일} 자로 해촉되었음을 증명합니다."), ("to", 560),
                ("sign", "발급일", "회사명", "{대표자 직함}", "대표자"), ("close", 700)]),
    dict(id="proxy", name="위임장(회사용)", file="위임장_{받는 사람 성명}", fields=[
        F("받는 사람 성명", need=True, label="위임받는 자 성명", old="대리인 성명"), F("받는 사람 생년월일", label="위임받는 자 생년월일", old="대리인 생년월일"), F("받는 사람 주소", label="위임받는 자 주소", old="대리인 주소"), F("받는 사람 연락처", label="위임받는 자 연락처", old="대리인 연락처"), F("위임자와의 관계", "text", hint="직원"),
        F("위임자", "company", default="{회사명}", need=True), F("법인등록번호", "corpno", default="{법인번호}"), F("사업자번호", default="{사업자번호}"), F("위임자 주소", default="{주소}"),
        F("위임자 연락처", default="{전화}"), F("팩스번호", default="{팩스}"), F("위임 기간", "text", hint="2026년 12월 23일 ~ 2027년 1월 15일"), F("위임 내용", "text", multi=True, need=True, label="위임 업무", hint="법인 인터넷 회선 가입 신청과 계약서 제출"),
        F("작성일", default="{오늘}"), F("대표자 직함", "text", default="대표이사"), F("대표자", default="{대표자}", need=True), STAMP],
        blocks=[("title", "위임장"), ("sides", [("위임받는 자", [[("성명", "받는 사람 성명"), ("생년월일", "받는 사람 생년월일")], [("주소", "받는 사람 주소")], [("연락처", "받는 사람 연락처"), ("위임자와의 관계", "위임자와의 관계")]]),
                ("위임자", [[("성명 또는 상호", "위임자"), ("법인번호\n(사업자번호)", "{법인등록번호}\n({사업자번호})")], [("주소", "위임자 주소")], [("연락처", "위임자 연락처"), ("팩스번호", "팩스번호")]]),
                ("위임 내용", [[("위임 기간", "위임 기간")], [("위임 업무", "위임 내용")]])]), ("gap", 34),
                ("text", "위임자는 위임받는 자를 대리인으로 정하고\n위 위임 업무에 관한 모든 권한을 위임합니다."), ("to", 560),
                ("sign", "작성일", "위임자", "{대표자 직함}", "대표자")]),
    dict(id="estimate", name="견적서", file="견적서_{받는 곳}_{견적일}", fields=[
        F("받는 곳", "company", need=True), F("견적일", "date", default="{오늘}"), F("유효기간", "text", default="견적일부터 30일"),
        F("회사명", default="{회사명}", need=True), F("대표자", default="{대표자}"), F("사업자번호", default="{사업자번호}"),
        F("주소", default="{주소}"), F("전화", default="{전화}"), F("품목", "items", cols=_ITEM, need=True), F("부가세", "choice", default="별도", hint="별도,포함,없음"),
        F("비고", multi=True), STAMP],
        blocks=[("title", "견적서"), ("pair", "받는 곳", "견적일", "유효기간"), ("total",), ("items", "품목", {}), ("note", "비고")]),
    dict(id="statement", name="거래명세서", file="거래명세서_{받는 곳}_{거래일}", fields=[
        F("받는 곳", "company", need=True), F("거래일", "date", default="{오늘}"), F("회사명", default="{회사명}", need=True),
        F("대표자", default="{대표자}"), F("사업자번호", default="{사업자번호}"), F("주소", default="{주소}"), F("전화", default="{전화}"),
        F("품목", "items", cols=_ITEM, need=True), F("부가세", "choice", default="별도", hint="별도,포함,없음"), F("입금 계좌", "bank", default="{계좌}"),
        F("비고", multi=True), F("인수자 서명란", "choice", default="표시 안 함", hint="표시 안 함,표시"), STAMP],
        blocks=[("title", "거래명세서"), ("pair", "받는 곳", "거래일", "입금 계좌"), ("total",), ("items", "품목", {}), ("note", "비고"),
                ("if", "인수자 서명란=표시", ("right", "위 물품을 인수하였습니다.   인수일               인수자                    (서명)"))]),
    dict(id="expense", name="지출결의서", file="지출결의서_{작성자}_{작성일}", fields=[
        F("작성자", "name", need=True), F("소속"), F("작성일", default="{오늘}"), F("지급일", "date"), F("지출 목적", "text", need=True),
        F("지급 방법", "text", hint="계좌이체, 법인카드, 현금"), F("받는 계좌", "bank", label="입금 계좌"), F("내역", "items", need=True, cols=[("날짜", 70, "글"), ("내용", 200, "글"), ("사용처", 105, "글"), ("금액", 100, "금")]), F("비고", multi=True), STAMP],
        blocks=[("title", "지출결의서"), ("approval", ["담당", "검토", "승인"]), ("table", [[("작성자", "작성자"), ("소속", "소속")],
                [("작성일", "작성일"), ("지급일", "지급일")], [("지출 목적", "지출 목적")], [("지급 방법", "지급 방법"), ("입금 계좌", "받는 계좌")],
                [("합계", "일금 {합계한글}원정 ({합계}원)")]]), ("gap", 12),
                ("items", "내역", {}), ("note", "비고"),
                ("gap", 24), ("text", "위와 같이 지출하고자 결재를 요청합니다."), ("me", "작성일", "작성자", "작성자")]),
    dict(id="official", name="공문(일반)", file="{제목}", fields=[
        F("보내는 곳", "company", default="{회사명}", need=True, label="발신"), F("문서번호", "text", hint="총무 제2026-001호"), F("시행일", "date", default="{오늘}"),
        F("받는 곳", "company", need=True, label="수신"), F("참조", "text"), F("제목", "text", need=True), F("내용", "text", multi=True, need=True),
        F("붙임", "text", multi=True), F("대표자 직함", "text", default="대표이사"), F("대표자", default="{대표자}"), F("주소", default="{주소}"), F("전화", default="{전화}"), STAMP],
        blocks=[("letter", "보내는 곳", "주소", "전화"), ("lines", [("문서번호", "문서번호"), ("시행일", "시행일"), ("수신", "받는 곳"),
                ("참조", "참조"), ("제목", "제목")]), ("body", "내용", "붙임"), ("attach", "붙임"), ("gap", 40),
                ("sign", "", "보내는 곳", "{대표자 직함}", "대표자")]),
    dict(id="confirm", name="사실확인서", file="사실확인서_{성명}", fields=[
        F("성명", need=True), F("생년월일"), F("주소"), F("연락처"), F("확인 내용", "text", multi=True, need=True),
        F("작성일", default="{오늘}"), STAMP],
        blocks=[("title", "사실확인서"), ("table", [[("성명", "성명"), ("생년월일", "생년월일")], [("주소", "주소")], [("연락처", "연락처")]]),
                ("gap", 24), ("body", "확인 내용"), ("to", 600), ("text", "위 내용이 사실임을 확인합니다."), ("gap", 20), ("me", "작성일", "확인자", "성명")]),
    dict(id="proxy2", name="위임장(개인용)", file="위임장_{받는 사람 성명}", fields=[
        F("받는 사람 성명", need=True, label="위임받는 자 성명", old="대리인 성명"), F("받는 사람 생년월일", label="위임받는 자 생년월일", old="대리인 생년월일"), F("받는 사람 주소", label="위임받는 자 주소", old="대리인 주소"), F("받는 사람 연락처", label="위임받는 자 연락처", old="대리인 연락처"), F("관계", "text", hint="배우자, 자녀", label="위임자와의 관계"),
        F("성명", need=True), F("생년월일"), F("주소"), F("연락처"), F("위임 기간", "text"), F("위임 내용", "text", multi=True, need=True, label="위임 업무"), F("작성일", default="{오늘}"), STAMP],
        blocks=[("title", "위임장"), ("sides", [("위임받는 자", [[("성명", "받는 사람 성명"), ("생년월일", "받는 사람 생년월일")], [("주소", "받는 사람 주소")], [("연락처", "받는 사람 연락처"), ("위임자와의 관계", "관계")]]),
                ("위임자", [[("성명", "성명"), ("생년월일", "생년월일")], [("주소", "주소")], [("연락처", "연락처")]]), ("위임 내용", [[("위임 기간", "위임 기간")], [("위임 업무", "위임 내용")]])]), ("gap", 34),
                ("text", "위임자는 위임받는 자를 대리인으로 정하고\n위 위임 업무에 관한 모든 권한을 위임합니다."), ("to", 600), ("me", "작성일", "위임자", "성명")]),
    dict(id="resign", name="사직서", file="사직서_{성명}", fields=[
        F("성명", need=True), F("소속"), F("직위"), F("입사일", "join"), F("퇴사 예정일", "date", need=True),
        F("사직 사유", "text", multi=True, need=True, hint="개인 사정"), F("작성일", default="{오늘}"), F("회사명", default="{회사명}"), STAMP],
        blocks=[("title", "사직서"), ("table", [[("성명", "성명"), ("소속", "소속")], [("직위", "직위"), ("입사일", "입사일")],
                [("퇴사 예정일", "퇴사 예정일")], [("사직 사유", "사직 사유")]]), ("gap", 60),
                ("text", "위와 같은 사유로 사직하고자 하오니\n승인하여 주시기 바랍니다."), ("to", 560), ("me", "작성일", "신청인", "성명"),
                ("gap", 40), ("text", "{회사명} 귀중", 14)]),
    dict(id="receipt", name="영수증", file="영수증_{받는 사람}_{받은 날}", fields=[
        F("받는 사람", "name", hint="돈을 낸 사람", need=True, label="납부자"), F("금액", need=True), F("내용", "text", need=True), F("받은 날", "date", default="{오늘}"),
        F("발행인", "name", need=True), F("연락처"), STAMP],
        blocks=[("title", "영수증"), ("honor", "받는 사람"), ("gap", 16), ("table", [[("금액", "일금 {금액한글}원정 ({금액}원)")], [("내용", "내용")],
                [("발행인", "발행인"), ("연락처", "연락처")]]), ("gap", 40), ("text", "위 금액을 정히 영수합니다."), ("gap", 40), ("me", "받은 날", "발행인", "발행인")]),
    dict(id="minutes", name="회의록", file="{회의명}_회의록", fields=[
        F("회의명", "text", need=True), F("일시", "date", default="{오늘}", label="회의일"), F("시간", "text", hint="오전 10시"), F("장소", "text"), F("작성자", "name"), F("참석자", "text", multi=True),
        F("안건", "text", multi=True), F("회의 내용", "text", multi=True, need=True), F("결정 사항", "text", multi=True), F("다음 회의", "text", label="다음 회의 일정", hint="2027년 1월 6일 오전 10시")],
        blocks=[("title", "회의록"), ("table", [[("회의명", "회의명")], [("일시", "{일시 요일 포함} {시간}")], [("장소", "장소"), ("작성자", "작성자")], [("?다음 회의 일정", "다음 회의")],
                [("참석자", "참석자")]]), ("section", "안건"), ("section", "회의 내용"), ("section", "결정 사항")]),
    dict(id="service", name="봉사활동 확인서", file="{성명}_봉사활동확인서", fields=[
        F("문서번호", "text", hint="2026-001"), F("성명", need=True), F("생년월일"), F("소속"), F("봉사 기간", "text", need=True, hint="2026년 12월 1일 ~ 12월 20일"),
        F("봉사 시간", "text", hint="총 12시간"), F("장소", "text"), F("봉사 내용", "text", multi=True, need=True),
        F("발급일", default="{오늘}"), F("기관명", default="{회사명}", need=True), CHIEF, F("대표자", default="{대표자}"), STAMP],
        blocks=[("title", "봉사활동 확인서"), ("docno", "문서번호"), ("open",), ("table", [[("성명", "성명"), ("생년월일", "생년월일")], [("소속", "소속")], [("봉사 기간", "봉사 기간")],
                [("봉사 시간", "봉사 시간"), ("장소", "장소")], [("봉사 내용", "봉사 내용")]]), ("gap", 60),
                ("text", "위 사람이 위와 같이 봉사활동에 참여하였음을 확인합니다."), ("to", 560), ("sign", "발급일", "기관명", "{대표자 직함}", "대표자"), ("close", 700)]),
    dict(id="completion", name="수료증", file="{성명}_수료증", fields=[
        F("번호", "text", hint="제2026-1호"), F("성명", need=True), F("소속"), F("과정명", "text"), F("내용", "text", multi=True, need=True,
          default="위 사람은 이 과정을 성실히 마쳤으므로\n이 증서를 수여합니다."), F("수여일", "date", default="{오늘}"),
        F("기관명", default="{회사명}", need=True), CHIEF, F("대표자", default="{대표자}"), STAMP],
        blocks=[("award", "수료증", "과정", "과정명")]),
    dict(id="award", name="상장", file="{성명}_상장", fields=[
        F("번호", "text", hint="제2026-1호"), F("성명", need=True), F("소속"),
        F("부문", "text"), F("내용", "text", multi=True, need=True,
          default="위 사람은 맡은 일에 최선을 다하여\n다른 사람의 모범이 되었으므로\n이 상장을 수여합니다."), F("수여일", "date", default="{오늘}"),
        F("기관명", default="{회사명}", need=True), CHIEF, F("대표자", default="{대표자}"), STAMP],
        blocks=[("award", "상장", "부문", "부문")]),
    dict(id="notice", name="행사 안내문", file="{행사명}_안내문", fields=[
        F("행사명", "text", need=True), F("한 줄 소개", "text"), F("일시", "date", label="행사일"), F("시간", "text", hint="오후 2시 ~ 4시"), F("장소", "text"),
        F("대상", "text"), F("준비물", "text"), F("회비", "text"), F("신청 및 문의", "text"), F("안내 내용", "text", multi=True),
        F("주최", "company", default="{회사명}")],
        blocks=[("notice",)]),
    dict(id="roster", name="출석부", file="{모임명}_출석부", note="참석자 명단은 한 줄에 한 명씩 '이름, 소속' 순서로 입력하세요. 소속은 생략할 수 있습니다.", fields=[
        F("모임명", "text", need=True), F("참석자 명단", "text", multi=True, need=True, hint="한 줄에 한 명씩 '홍길동' 또는 '홍길동, 총무팀'과 같이 입력"),
        F("날짜 목록", "text", multi=True, hint="1/4, 1/11, 1/18, 1/25"), F("담당자", "name")],
        blocks=[("roster",)]),
    dict(id="free", name="빈 문서", file="{제목}", fields=[
        F("제목", "text"), F("내용", "text", multi=True, need=True, hint="줄 앞에 #을 입력하면 소제목이, -를 입력하면 목록이 됩니다. Excel에서 복사한 표도 붙여넣을 수 있습니다."),
        F("날짜", default=""), F("작성자", "name")],
        blocks=[("title", "{제목}"), ("body", "내용"), ("gap", 24), ("tail", "날짜", "작성자")]),
]

# ---------- Fields shared by several forms ----------
BOSS = F("대표자 직함", "text", default="대표이사")
COMPANY = [F("회사명", default="{회사명}", need=True), BOSS, F("대표자", default="{대표자}", need=True)]
WHO = [F("성명", need=True), F("소속"), F("직위")]
TODAY = F("작성일", default="{오늘}")
TO = F("회사명", default="{회사명}")
HONOR = [F("수여일", "date", default="{오늘}"), F("기관명", default="{회사명}", need=True), CHIEF, F("대표자", default="{대표자}"), STAMP]
_ADVICE = "참고용 양식입니다. 중요한 내용은 서명하기 전에 전문가의 검토를 받으세요."


def _apply(*rows, ask, title, who="신청인", names=("담당", "검토", "승인")):
    """Application. Laid out as approval line, table, application sentence, signature, receiving company."""
    return [("title", title), ("approval", list(names)), ("table", list(rows)), ("gap", 46), ("text", ask), ("gap", 30), ("me", "작성일", who, "성명"),
            ("gap", 26), ("text", "{회사명} 귀중", 14)]


def _honor(id, name, body, head="부문", team="", more=()):
    return dict(id=id, name=name, file="{성명}_" + name, fields=[
        F("번호", "text", hint="제2026-1호"), F("성명", need=True), F("소속", hint=team), F(head, "text", need=head == "직책"), F("내용", "text", multi=True, need=True, default=body), *more, *HONOR],
        blocks=[("award", name, head, head)])


# fields of the annual salary contract shared by the employment contracts (permanent, fixed-term)
_LABOR_WHO = [F("회사명", default="{회사명}", need=True, label="사업체명"), BOSS, F("대표자", default="{대표자}"), F("사업의 종류", "text", hint="도소매업"), F("회사 주소", default="{주소}", label="소재지"),
              F("성명", need=True), F("주민등록번호", hint="외국인은 외국인등록번호"), F("주소")]
_LABOR_PLACE = [F("근무 장소", "text", need=True, hint="본사", label="취업장소"), F("업무 내용", "text", need=True, label="업무내용")]
_LABOR_TIME = [F("근무일", "text", default="평일(월요일부터 금요일까지)"), F("근무 시간", "text", default="09시 00분부터 18시 00분까지", label="근무 시간대"), F("소정근로시간", "text", default="1일 8시간, 1주 40시간", label="1일 및 1주 소정근로시간"),
               F("휴게 시간", "text", default="12시 00분부터 13시 00분까지", label="휴게시간")]
_LABOR_PAY = [F("임금 구성", "items", need=True, each=True, cols=[("구분", 150, "글"), ("월 지급액", 120, "금")], rows=[["기본급", ""], ["시간외 수당", ""], ["식대(비과세)", ""]], label="연봉 구성 항목"),
              F("연봉 적용 기간", "text", hint="2027년 1월 4일부터 2028년 1월 3일까지"), F("기본급 산정 시간", "text", default="209시간"),
              F("고정 연장근로 시간", "text", hint="연봉에 시간외 수당이 포함된 경우에만 몇 시간분인지 입력 (예: 20시간)", label="월 고정 시간외근로 시간"),
              F("임금 산정 기간", "text", default="매월 1일부터 말일까지"), F("임금 지급일", "text", default="다음 달 10일")]
_LABOR_REST = [F("주휴일", "text", default="일요일"), F("무급휴일", "text", default="토요일"), F("시용 기간", "text", hint="입사일부터 3개월"),
               F("경업금지 기간", "text", hint="퇴직 후 경쟁 업체에 취업하거나 같은 업종에서 사업하는 일을 제한하기로 한 경우에만 기간 입력 (예: 6개월)")]
_LABOR_LOCK = ["- 업무상 지득한 기밀은 재직 중 또는 퇴직 후라도 누설하지 않는다.", "- 본 근로계약에 따른 급여 명세에 관해서는 기밀을 유지한다.",
               ("경업금지 기간", "- 근로자는 계약 효력 종료일로부터 {경업금지 기간} 동안 회사와 같은 영업부류에 속하는 사업을 하거나 동종 영업을 목적으로 하는 다른 회사의 임직원이 되지 않는다."),
               "- 근로자가 이 조항을 위반하여 회사에 손해를 입힌 경우 관계 법령에 따라 책임을 진다."]


def _labor(id, name, extra, term):
    """Annual salary employment contract. term is the sentence stating the contract period."""
    return dict(id=id, name=name, file="{성명}_근로계약서", note=_ADVICE, fields=[
        *_LABOR_WHO, *extra, *_LABOR_PLACE, *_LABOR_TIME, *_LABOR_PAY, *_LABOR_REST, F("특약 사항", "text", multi=True), F("계약일", "date", default="{오늘}"), STAMP],
        blocks=[("title", "근로계약서"), ("sides", [("회사\n(갑)", [[("대표자", "대표자"), ("사업의 종류", "사업의 종류")], [("사업체명", "회사명")], [("소재지", "회사 주소")]]),
                                               ("근로자\n(을)", [[("성명", "성명"), ("주민등록번호\n(외국인등록번호)", "주민등록번호")], [("주소", "주소")]])]),
                ("gap", 16), ("para", "회사와 위 근로자는 상호 합의하에 아래 사항에 대하여 성실히 준수할 것을 서약하며 다음과 같이 근로계약을 체결한다."), ("gap", 4),
                ("articles", [
                    ("취업장소 및 업무내용", ["- 취업장소: {근무 장소}", "- 업무내용: {업무 내용}", "- 취업장소 및 업무내용은 회사에서 지정하는 바에 따르며, 회사가 업무 형편상 필요한 경우 관계 법령에서 정한 범위에서 이를 변경할 수 있다.", term]),
                    ("근로시간 및 휴게시간", ["- 소정근로시간은 {근무일} {근무 시간}이며, {소정근로시간} 근로를 원칙으로 한다. 단, '갑'과 '을'의 상호 합의를 통하여 근로시간의 시작 시각은 변경될 수 있다.",
                                     "- 휴게시간은 {휴게 시간}이며, '을'은 휴게시간을 자유롭게 이용할 수 있다. 단, '갑'과 '을'의 상호 합의를 통하여 휴게시간의 시작 시각은 변경될 수 있다.",
                                     "- 연장·야간·휴일근로에 대한 동의: '갑'은 경영상 필요한 경우 '을'에게 1주 12시간 이내의 연장근로와 야간근로, 휴일근로를 요청할 수 있으며, '을'은 본 근로계약서에 서명함으로써 이에 대하여 동의하고, "
                                     "근로기준법 제70조에 따른 야간근로와 휴일근로 동의서는 본 계약서에 서명함으로 갈음하기로 한다."]),
                    ("임금", ["- '을'의 임금은 연봉제로, 연봉 총액은 {연봉}원으로 하고 이를 12로 나누어 매월 지급한다. 연봉의 구성은 다음과 같다.", ("across", "임금 구성"),
                            ("연봉 적용 기간", "- 위 연봉은 {연봉 적용 기간} 적용되며, 연봉 적용 기간이 종료된 이후에도 근로관계가 계속되고 협의가 이루어지지 아니할 경우 종전의 연봉 약정내용이 계속 적용된다."),
                            ("고정 연장근로 시간", "- 기본급은 월 {기본급 산정 시간}(주휴수당 포함), 시간외 수당은 추가 근로시간 월 {고정 연장근로 시간}을 기준으로 산정한다."),
                            ("!고정 연장근로 시간", "- 기본급은 월 {기본급 산정 시간}(주휴수당 포함)을 기준으로 산정한다."),
                            ("고정 연장근로 시간", "- 실제 시간외근로에 대하여 근로기준법에 따라 계산한 수당이 위에 정한 시간외 수당을 초과한 경우 초과액을 추가로 지급한다."),
                            ("!고정 연장근로 시간", "- 시간외근로를 한 경우 근로기준법에 따라 계산한 수당을 추가로 지급한다."),
                            "- 임금 산정 기간: {임금 산정 기간}", "- 임금 지급일: {임금 지급일}에 '을' 명의의 계좌로 지급한다. 단, 지급일이 휴일인 경우 직전 영업일에 지급하기로 한다.",
                            "- 퇴직금은 근로자퇴직급여 보장법에서 정한 바에 따라, 1년 이상 근무한 자에 대하여 지급한다."]),
                    ("휴일 및 휴가", [("무급휴일", "- 휴일: 1주간의 소정근로일을 개근한 경우 {주휴일}을 유급주휴일로 부여하며, {무급휴일}은 무급휴일로 한다."),
                                 ("!무급휴일", "- 휴일: 1주간의 소정근로일을 개근한 경우 {주휴일}을 유급주휴일로 부여한다."),
                                 "- 「관공서의 공휴일에 관한 규정」에 따른 공휴일(일요일은 제외)과 대체공휴일, 노동절은 유급휴일로 한다.",
                                 "- 휴가: '갑'은 근로기준법에 따라 연차유급휴가를 부여하기로 하며, 근로자대표와의 서면 합의에 따라 유급휴가의 대체를 시행할 수 있다."]),
                    ("시용 기간", ["- '을'의 시용 기간은 {시용 기간}{으로} 한다.", "- 본 시용 기간은 '을'의 업무 능력의 습득 또는 업무 적격성 등을 판단하는 시기를 두기 위하여 적용한다.",
                              "- '갑'은 '을'에 대한 근무평가를 진행하여 본 채용을 결정할 수 있으며, '을'의 업무 능력이 현저히 부족하거나 근무태도 등이 불량하여 정식 직원으로 채용하기가 부적격하다고 객관적으로 평가되는 경우 "
                              "'갑'은 '을'의 본 채용을 거부할 수 있다. 이때 '갑'은 거부하는 사유와 시기를 '을'에게 서면으로 통지한다."], "시용 기간"),
                    ("기밀유지 및 경업금지", _LABOR_LOCK, "경업금지 기간"), ("기밀유지", _LABOR_LOCK, "!경업금지 기간"),
                    ("지적재산권의 회사 귀속", ["- 근로자 '을'이 본 근로계약에 따른 업무 수행 과정에서 형성한 저작권 및 산업재산권(특허권, 실용신안권, 디자인권, 상표권)은 회사에 귀속된다."]),
                    ("개인정보 제공 및 활용", ["- '갑'은 인사, 급여, 사회보험 등 근로관계에 필요한 최소한의 개인정보를 '을'에게 제출받아 그 목적에 맞게 이용한다.",
                                      "- '갑'은 관계 법령에 따라 제공할 수 있는 경우에만 관계 기관에 이를 제공하며, 그 밖에 동의가 필요한 경우에는 '을'에게 따로 동의를 받는다."]),
                    ("특약 사항", ["{특약 사항}"], "특약 사항"),
                    ("준용", ["- 본 계약서에 명시되지 않은 사항은 취업규칙의 관련 조항과 근로기준법 등 관계 법령을 준용하도록 한다."])], ""),
                ("gap", 14), ("text", "'을'은 위 내용을 확인하였으며, 근로계약서 1부를 수령하였음을 확인함.", 11), ("text", "{계약일}", 11.5), ("gap", 20),
                ("parties", [("사용자(갑)", [("", "{회사명} {대표자 직함} {대표자}")]), ("근로자(을)", [("", "성명")])])])


# follows the items and sentences of the standard employment contract distributed by the Ministry of Employment and Labor
_STD_WHO = [F("회사명", default="{회사명}", need=True, label="사업체명"), F("회사 전화", "phone", default="{전화}", label="사업체 전화번호"), F("회사 주소", default="{주소}", label="사업체 주소"), F("대표자", default="{대표자}"),
            F("성명", need=True, label="근로자 성명"), F("주소", label="근로자 주소"), F("연락처", label="근로자 연락처")]
_STD_PAY = [F("상여금", "money", hint="없으면 비워 두기"), F("기타급여", "text", hint="식대 200,000원", label="기타급여(제수당 등)"), F("임금 지급일", "text", default="매월 10일", label="임금지급일"),
            F("지급방법", "choice", default="근로자 명의 예금통장에 입금", hint="근로자 명의 예금통장에 입금,근로자에게 직접지급", label="임금 지급방법")]
_STD_SAFE = F("사회보험", "text", default="고용보험, 산재보험, 국민연금, 건강보험", hint="가입 대상인 보험만 남기기", label="적용되는 사회보험")
_STD_BONUS = [("상여금", "- 상여금: 있음, {상여금}원"), ("!상여금&!_빈 양식", "- 상여금: 없음"), ("_빈 양식", "- 상여금: 있음 (      ) {상여금}원,  없음 (      )"),
              ("기타급여", "- 기타급여(제수당 등): 있음, {기타급여}"), ("!기타급여&!_빈 양식", "- 기타급여(제수당 등): 없음"), ("_빈 양식", "- 기타급여(제수당 등): 있음 (      ) {기타급여}원,  없음 (      )")]
_STD_PAID = ["- 임금지급일: {임금 지급일}(휴일의 경우는 전일 지급)", "- 지급방법: {지급방법}"]
_STD_END = ["사회보험 적용여부(해당란에 체크)", ("boxes", "사회보험", "고용보험", "산재보험", "국민연금", "건강보험"),
            "근로계약서 교부", "- 사업주는 근로계약을 체결함과 동시에 본 계약서를 사본하여 근로자의 교부요구와 관계없이 근로자에게 교부함(근로기준법 제17조 이행)",
            "근로계약, 취업규칙 등의 성실한 이행의무", "- 사업주와 근로자는 각자가 근로계약, 취업규칙, 단체협약을 지키고 성실하게 이행하여야 함",
            ("특약 사항", "특약 사항"), ("특약 사항", "{특약 사항}"), "기타", "- 이 계약에 정함이 없는 사항은 근로기준법령에 의함"]
_STD_WHEN = [("계약 종료일", "근로계약기간: {계약 시작일}부터 {계약 종료일}까지"), ("!계약 종료일", "근로개시일: {계약 시작일}부터"), "근무장소: {근무 장소}", "업무의 내용: {업무 내용}"]
_STD_DATE = [F("계약 시작일", "date", need=True, label="근로개시일"), F("계약 종료일", "date", hint="기간을 정한 경우에만 입력"), F("근무 장소", "text", need=True, hint="본사", label="근무장소"), F("업무 내용", "text", need=True, label="업무의 내용")]


def _standard(id, name, title, fields, terms, note, sign=("parties", "(서명)")):
    return dict(id=id, name=name, file="{성명}_" + title.replace(" ", ""), note=note, fields=[
        *_STD_WHO, *_STD_DATE, *fields, _STD_SAFE, F("특약 사항", "text", multi=True), F("계약일", "date", default="{오늘}"), STAMP],
        blocks=[("title", title, 20), ("para", "{회사명}(이하 '사업주'라 함){과} {성명}(이하 '근로자'라 함){은} 다음과 같이 근로계약을 체결한다."), ("gap", 4), ("terms", _STD_WHEN + terms + _STD_END),
                ("gap", 10), ("text", "{계약일}", 11.5), ("gap", 12),
                (sign[0], [("(사업주)", [("사업체명", "회사명"), ("전화", "회사 전화"), ("주소", "회사 주소"), ("대표자", "대표자")]), ("(근로자)", [("주소", "주소"), ("연락처", "연락처"), ("성명", "성명")])], *sign[1:])])


_A = [F("갑", "company", default="{회사명}", need=True), F("갑 주소", default="{주소}"), F("갑 대표자", default="{대표자}", hint="개인이면 비워 두기"), F("갑 생년월일", "birth", hint="개인일 때 입력")]
_B = [F("을", "company", need=True), F("을 주소"), F("을 대표자", "name", hint="개인이면 비워 두기"), F("을 생년월일", "birth", hint="개인일 때 입력")]


def _party(k, name="상호"):
    """One person in the signature block. An individual writes a name instead of a business name and representative."""
    return (k, [(name, k, f"!{k} 개인"), ("생년월일", f"{k} 생년월일", f"{k} 개인"), ("주소", f"{k} 주소"), ("대표자", f"{k} 대표자", f"!{k} 개인"), ("성명", k, f"{k} 개인")])


def _contract(id, name, intro, extra, arts, file=None, doc="계약", sides=("", ""), org="상호", **k):
    who = [replace(f, label=f"{sides[0]}(갑)" + f.key[1:]) if sides[0] else f for f in _A] + [replace(f, label=f"{sides[1]}(을)" + f.key[1:]) if sides[1] else f for f in _B]
    return dict(id=id, name=name, file=file or name + "_{을}", note=_ADVICE, fields=[*who, *extra, F("특약 사항", "text", multi=True),
                F("계약일", "date", default="{오늘}"), STAMP], blocks=[("title", name), ("para", intro), ("gap", 6),
                ("articles", arts + [("특약 사항", ["{특약 사항}"], "특약 사항")], "제"), ("gap", 12),
                ("para", f"이 {doc}의 성립을 증명하기 위하여 {doc}서 2부를 작성하고, 갑과 을이 서명 또는 날인한 후 각각 1부씩 보관한다."), ("gap", 6), ("text", "{계약일}", 12), ("gap", 8), ("both", [_party("갑", org), _party("을", org)])], **k)


_INTRO = "{갑}(이하 '갑'이라 한다){과} {을}(이하 '을'이라 한다){은} 다음과 같이 %s을 체결한다."
_SCHOOL = [("기간", 110, "중"), ("학교명", 150, "중"), ("전공", 110, "중"), ("구분", 60, "중")]
_CAREER = [("근무 기간", 120, "중"), ("회사명", 120, "중"), ("직위", 60, "중"), ("담당 업무", 160, "중")]
_SKILL = [("취득일", 90, "중"), ("자격 및 면허", 170, "중"), ("등급 및 점수", 80, "중"), ("발급 기관", 120, "중")]
_FAMILY = [("관계", 50, "중"), ("성명", 80, "중"), ("생년월일", 100, "중"), ("동거 여부", 60, "중"), ("비고", 120, "중")]
_DOING = [("업무 구분", 100, "중"), ("내용", 280, "글"), ("진행 상황", 80, "중")]
_LEAVES = "육아휴직,질병휴직,가족돌봄휴직,병역휴직,개인 사정,기타"
_COST = [("항목", 110, "글"), ("내용", 220, "글"), ("금액", 100, "금")]

FORMS += [
    # ---------- HR and labor ----------
    dict(id="retire", name="퇴직증명서", file="{성명}_퇴직증명서", fields=[
        F("문서번호", "text", hint="2026-001"), F("성명", need=True), F("생년월일"), F("주소"), F("소속"), F("직위"), F("입사일", "join", need=True), F("퇴사일", need=True),
        F("퇴직 사유", "text"), F("제출처", "text"), F("용도", "text"), F("발급일", default="{오늘}"), *COMPANY, STAMP],
        blocks=[("title", "퇴직증명서"), ("docno", "문서번호"), ("open",), ("table", [[("성명", "성명"), ("생년월일", "생년월일")], [("주소", "주소")], [("소속", "소속"), ("직위", "직위")],
                [("재직 기간", "{입사일} ~ {퇴사일} {근무기간}")], [("?퇴직 사유", "퇴직 사유")], [("?제출처", "제출처"), ("용도", "용도")]]),
                ("gap", 60), ("text", "위 사람이 {퇴사일} 자로 당사에서 퇴직하였음을 증명합니다."), ("to", 560), ("sign", "발급일", "회사명", "{대표자 직함}", "대표자"), ("close", 700)]),
    dict(id="engage", name="위촉증명서", file="{성명}_위촉증명서", fields=[
        F("문서번호", "text", hint="2026-001"), F("성명", need=True), F("생년월일"), F("주소"), F("위촉일", "date", need=True), F("업무 내용", "text", multi=True), F("제출처", "text"),
        F("용도", "text"), F("발급일", default="{오늘}"), F("회사명", default="{회사명}", need=True), F("사업자번호", default="{사업자번호}"), BOSS, F("대표자", default="{대표자}", need=True), STAMP],
        blocks=[("title", "위촉증명서"), ("docno", "문서번호"), ("open",), ("table", [[("성명", "성명"), ("생년월일", "생년월일")], [("주소", "주소")], [("회사명", "회사명"), ("사업자번호", "사업자번호")],
                [("위촉 기간", "{위촉일} ~ {발급일} 현재")], [("업무 내용", "업무 내용")], [("?제출처", "제출처"), ("용도", "용도")]]),
                ("gap", 60), ("text", "위 사람이 당사의 업무를 위촉받아 수행하고 있음을 증명합니다."), ("to", 560), ("sign", "발급일", "회사명", "{대표자 직함}", "대표자"), ("close", 700)]),
    dict(id="employ_en", name="영문 재직증명서", file="{영문 성명}_Certificate_of_Employment", fields=[
        F("문서번호", "text", hint="2026-001"), F("영문 성명", "text", need=True, hint="Hong Gil-dong"), F("생년월일", "text", hint="January 2, 1990"), F("영문 주소", "text"),
        F("영문 직위", "text", hint="Manager"), F("영문 부서", "text", hint="Sales Department"), F("입사일", "text", need=True, hint="March 1, 2024"), F("용도", "text", hint="Visa Application"),
        F("제출처", "text", hint="Embassy"), F("추가 기재 사항", "text", multi=True, label="추가 기재 사항(Remarks)", hint="Annual salary: KRW 36,000,000"), F("발급일", "text", need=True, default="{오늘 영문}", hint="December 23, 2026"), F("영문 회사명", "text", need=True, hint="ABC Co., Ltd."), F("영문 회사 주소", "text"),
        F("영문 직함", "text", default="Representative", label="대표자 영문 직함"), F("영문 대표자", "text", need=True, hint="Kim Dae-pyo"), STAMP],
        blocks=[("title", "Certificate of Employment"), ("docno", "문서번호", "No. "), ("open",), ("table", [[("Full Name", "영문 성명"), ("Date of Birth", "생년월일")], [("Address", "영문 주소")],
                [("Position", "영문 직위"), ("Department", "영문 부서")], [("Employment Period", "{입사일} to Present")], [("?Purpose", "용도"), ("Submitted to", "제출처")], [("?Remarks", "추가 기재 사항")]]),
                ("gap", 60), ("text", "This is to certify that the above-mentioned person\nis currently employed by our company."), ("to", 540),
                ("text", "{발급일}"), ("gap", 14), ("sign", "", "영문 회사명", "{영문 직함}", "영문 대표자", "(Seal)"), ("text", "{영문 회사 주소}", 10), ("close", 700)]),
    _labor("labor", "근로계약서(정규직)", [F("근로 개시일", "date", need=True)], "- 근로계약기간: {근로 개시일}부터 기간의 정함이 없음"),
    _labor("labor_term", "근로계약서(계약직)", [F("계약 시작일", "date", need=True), F("계약 종료일", "date", need=True)], "- 근로계약기간: {계약 시작일}부터 {계약 종료일}까지"),
    _standard("labor_std", "표준근로계약서", "표준근로계약서", [
        F("근무 시간", "text", default="09시 00분부터 18시 00분까지", label="소정근로시간"), F("휴게 시간", "text", default="12시 00분~13시 00분", label="휴게시간"), F("근무일", "text", default="매주 5일"), F("주휴일", "text", default="매주 일요일"),
        F("임금 종류", "choice", default="월급", hint="월급,일급,시간급", label="임금 단위"), F("임금액", "money", need=True), *_STD_PAY],
        ["소정근로시간: {근무 시간} (휴게시간: {휴게 시간})", "근무일/휴일: {근무일} 근무, 주휴일 {주휴일}", "임금", "- {임금 종류}: {임금액}원", *_STD_BONUS, *_STD_PAID, "연차유급휴가", "- 연차유급휴가는 근로기준법에서 정하는 바에 따라 부여함"],
        "참고용 양식입니다. 고용노동부 표준근로계약서를 바탕으로 만들었습니다. 계약 종료일을 비워 두면 기간을 정하지 않은 계약서가 됩니다."),
    _standard("labor_part", "근로계약서(시간제)", "단시간근로자 표준근로계약서", [
        F("근로시간", "items", cols=[("요일", 60, "중"), ("시작 시각", 100, "중"), ("종료 시각", 100, "중"), ("휴게시간", 130, "중"), ("1일 근로시간", 80, "중")], rows=[[d, "", "", "", ""] for d in "월화수목금"], label="근로일별 근로시간"),
        F("주휴일", "text", default="매주 일요일"), F("시간급", "money", need=True), F("가산임금률", "text", default="50%", label="초과근로 가산임금률"), *_STD_PAY],
        ["근로일 및 근로일별 근로시간", ("week", "근로시간"), "- 주휴일: {주휴일}", "임금", "- 시간급: {시간급}원", *_STD_BONUS, "- 초과근로에 대한 가산임금률: {가산임금률}", *_STD_PAID, "연차유급휴가", "- 통상근로자의 근로시간에 비례하여 연차유급휴가 부여"],
        "참고용 양식입니다. 고용노동부 단시간근로자 표준근로계약서를 바탕으로 만들었습니다. 근무하는 요일만 입력하세요.", ("both",)),
    dict(id="hrcard", name="인사기록카드", file="{성명}_인사기록카드", note="성별부터 퇴직 사유까지 입력하면 근로기준법에서 정한 근로자 명부로도 사용할 수 있습니다. 비워 둔 항목은 인쇄되지 않습니다.", fields=[
        F("성명", need=True), F("영문 성명", "text"), F("생년월일"), F("사번", "text"), F("소속"), F("직위"), F("입사일", "join"), F("입사 구분", "text", hint="신입, 경력"), F("연락처"), F("이메일"),
        F("주소"), F("비상 연락처", "phone"), F("병역", "text", hint="육군 병장 만기 전역"), F("급여 계좌", "bank"),
        F("성별", "text", hint="남, 여"), F("담당 업무"), F("계약 기간", "text", hint="기간을 정한 경우에만 입력"), F("퇴직일", "date"), F("퇴직 사유", "text"), F("가족 사항", "items", cols=_FAMILY), F("학력 사항", "items", cols=_SCHOOL),
        F("경력 사항", "items", cols=_CAREER), F("자격 사항", "items", cols=_SKILL),
        F("발령 사항", "items", cols=[("발령일", 90, "중"), ("구분", 80, "중"), ("소속", 120, "중"), ("직위", 80, "중"), ("비고", 100, "중")]),
        F("상벌 및 교육", "items", cols=[("날짜", 90, "중"), ("구분", 80, "중"), ("내용", 220, "중"), ("비고", 90, "중")])],
        blocks=[("title", "인사기록카드"), ("card", [[("성명", "성명"), ("사번", "사번")], [("영문 성명", "영문 성명"), ("생년월일", "생년월일")], [("소속", "소속"), ("직위", "직위")], [("입사일", "입사일"), ("입사 구분", "입사 구분")]]),
                ("table", [[("주소", "주소")], [("연락처", "연락처"), ("비상 연락처", "비상 연락처")], [("이메일", "이메일"), ("병역", "병역")], [("급여 계좌", "급여 계좌")],
                [("?성별", "성별"), ("담당 업무", "담당 업무")], [("?계약 기간", "계약 기간")], [("?퇴직일", "퇴직일"), ("퇴직 사유", "퇴직 사유")]]),
                *[b for k in ("가족 사항", "학력 사항", "경력 사항", "자격 사항", "발령 사항", "상벌 및 교육") for b in (("head", k), ("items", k, {"least": 2, "total": False}))]]),
    dict(id="payslip", name="급여명세서", file="{성명}_급여명세서_{귀속 월}", fields=[
        F("귀속 월", "text", need=True, hint="2026년 12월"), F("지급일", "date", default="{오늘}"), F("회사명", default="{회사명}", need=True), F("성명", need=True), F("생년월일"), F("사번", "text"),
        F("소속"), F("직위"), F("연장근로시간", "text", hint="16시간"), F("야간근로시간", "text"), F("휴일근로시간", "text"), F("통상시급", "money"),
        F("지급 내역", "items", need=True, each=True, cols=[("지급 항목", 150, "글"), ("금액", 110, "금")], rows=[["기본급", ""], ["연장근로수당", ""], ["식대", ""]]),
        F("공제 내역", "items", each=True, cols=[("공제 항목", 150, "글"), ("금액", 110, "금")], rows=[[x, ""] for x in ("국민연금", "건강보험", "장기요양보험", "고용보험", "소득세", "지방소득세")]),
        F("계산 방법", "items", each=True, cols=[("구분", 100, "중"), ("산출식 또는 산출 방법", 260, "글"), ("금액", 100, "금")]), F("비고", "text", multi=True)],
        blocks=[("pay",)]),
    dict(id="resume", name="이력서", file="{성명}_이력서", fields=[
        F("성명", need=True), F("영문 성명", "text"), F("생년월일"), F("연락처"), F("이메일"), F("주소"), F("지원 분야", "text"), F("학력 사항", "items", cols=_SCHOOL), F("경력 사항", "items", cols=_CAREER),
        F("자격 사항", "items", cols=_SKILL), F("수상 및 활동", "items", cols=[("날짜", 90, "중"), ("내용", 260, "중"), ("기관", 120, "중")]), TODAY, STAMP],
        blocks=[("title", "이력서"), ("card", [[("성명", "성명"), ("영문 성명", "영문 성명")], [("생년월일", "생년월일"), ("연락처", "연락처")], [("이메일", "이메일"), ("지원 분야", "지원 분야")], [("주소", "주소")]]),
                *[b for k, n in (("학력 사항", 2), ("경력 사항", 3), ("자격 사항", 2), ("수상 및 활동", 1)) for b in (("head", k), ("items", k, {"least": n, "total": False}))],
                ("gap", 22), ("text", "위 내용은 사실과 다름이 없습니다.", 11.5), ("me", "작성일", "지원자", "성명")]),
    dict(id="letter", name="자기소개서", file="{성명}_자기소개서", fields=[
        F("성명", need=True), F("지원 분야", "text"), F("지원 동기", "text", multi=True), F("성장 과정", "text", multi=True), F("성격의 장단점", "text", multi=True), F("경력 및 역량", "text", multi=True),
        F("입사 후 포부", "text", multi=True), TODAY, STAMP],
        blocks=[("title", "자기소개서"), ("table", [[("성명", "성명"), ("지원 분야", "지원 분야")]]), *[("section", k) for k in ("지원 동기", "성장 과정", "성격의 장단점", "경력 및 역량", "입사 후 포부")],
                ("gap", 30), ("me", "작성일", "지원자", "성명")]),
    dict(id="secret", name="비밀 유지 서약서", file="{성명}_비밀유지서약서", note=_ADVICE, fields=[*WHO, F("생년월일"), TODAY, F("회사명", default="{회사명}", need=True), STAMP],
         blocks=[("title", "비밀 유지 서약서"), ("table", [[("성명", "성명"), ("생년월일", "생년월일")], [("소속", "소속"), ("직위", "직위")]]), ("gap", 22),
                 ("para", "본인은 {회사명}에서 근무하면서 다음 사항을 준수할 것을 서약합니다."), ("gap", 8),
                 ("body", "1. 업무상 알게 된 영업비밀, 고객 정보, 기술 자료를 회사의 승인 없이 외부에 알리거나 업무 외의 목적으로 사용하지 않겠습니다.\n"
                          "2. 회사의 문서와 파일은 업무에 필요한 범위에서만 사용하고, 승인 없이 복사하거나 외부로 반출하지 않겠습니다.\n"
                          "3. 회사가 부여한 계정과 비밀번호를 다른 사람에게 알려 주지 않겠습니다.\n"
                          "4. 퇴직하는 경우 보관하고 있던 자료와 기기를 모두 반납하겠습니다.\n"
                          "5. 퇴직한 후에도 재직 중 알게 된 영업비밀을 누설하지 않겠습니다.\n"
                          "6. 위 사항을 위반한 경우 관계 법령에 따른 책임을 지겠습니다."), ("to", 600), ("me", "작성일", "서약인", "성명"), ("gap", 26), ("text", "{회사명} 귀중", 14)]),

    # ---------- Applications and consent ----------
    dict(id="leave", name="휴가신청서", file="{성명}_휴가신청서", fields=[
        *WHO, F("휴가 종류", "choice", default="연차", hint="연차,오전 반차,오후 반차,병가,경조 휴가,출산전후휴가,배우자 출산전후휴가,가족돌봄휴가,공가,기타"), F("시작일", "date", need=True), F("종료일", "date", need=True), F("사용 시간", "text", hint="시간 단위로 쓸 때 입력 (14시 00분 ~ 18시 00분)"), F("신청 일수", "text", hint="2일"),
        F("사유", "text", multi=True), F("비상 연락처", "phone"), F("업무 대행자", "name"), TODAY, TO, STAMP],
        blocks=_apply([("성명", "성명"), ("소속", "소속")], [("직위", "직위"), ("휴가 종류", "휴가 종류")], [("휴가 기간", "{시작일} ~ {종료일}")], [("?사용 시간", "사용 시간")], [("신청 일수", "신청 일수"), ("비상 연락처", "비상 연락처")],
                      [("업무 대행자", "업무 대행자")], [("사유", "사유", 90)], ask="위와 같이 휴가를 신청합니다.", title="휴가신청서")),
    dict(id="absence", name="휴직신청서", file="{성명}_휴직신청서", fields=[
        *WHO, F("생년월일"), F("입사일", "join"), F("휴직 종류", "choice", default="육아휴직", hint=_LEAVES), F("시작일", "date", need=True), F("종료일", "date", need=True),
        F("대상 가족 성명", "text", hint="육아휴직은 자녀, 가족돌봄휴직은 돌볼 가족"), F("대상 가족 생년월일", "text", hint="태어나기 전이면 '2027년 3월 2일 출산 예정'"),
        F("사유", "text", multi=True), F("연락처"), F("첨부 서류", "text"), TODAY, TO, STAMP],
        blocks=_apply([("성명", "성명"), ("소속", "소속")], [("직위", "직위"), ("입사일", "입사일")], [("생년월일", "생년월일"), ("연락처", "연락처")], [("휴직 종류", "휴직 종류")], [("휴직 기간", "{시작일} ~ {종료일}")],
                      [("?대상 가족 성명", "대상 가족 성명"), ("대상 가족 생년월일", "대상 가족 생년월일")],
                      [("사유", "사유", 90)], [("첨부 서류", "첨부 서류")], ask="위와 같이 휴직을 신청합니다.", title="휴직신청서")),
    dict(id="back", name="복직신청서", file="{성명}_복직신청서", fields=[
        *WHO, F("휴직 종류", "choice", default="육아휴직", hint=_LEAVES), F("휴직 시작일", "date"), F("휴직 종료일", "date"), F("복직 예정일", "date", need=True), F("비고", "text", multi=True), TODAY, TO, STAMP],
        blocks=_apply([("성명", "성명"), ("소속", "소속")], [("직위", "직위"), ("휴직 종류", "휴직 종류")], [("휴직 기간", "{휴직 시작일} ~ {휴직 종료일}")], [("복직 예정일", "복직 예정일")], [("비고", "비고", 80)], ask="위와 같이 복직을 신청합니다.", title="복직신청서")),
    dict(id="trip", name="출장신청서", file="{성명}_출장신청서", fields=[
        *WHO, F("출장지", "text", need=True), F("시작일", "date", need=True), F("종료일", "date", need=True), F("교통편", "text", hint="KTX, 법인 차량"), F("동행자", "name"), F("출장 목적", "text", multi=True, need=True),
        F("예상 경비", "items", cols=_COST, rows=[["교통비", "", ""], ["숙박비", "", ""], ["식비", "", ""]]), TODAY, TO, STAMP],
        blocks=[("title", "출장신청서"), ("approval", ["담당", "검토", "승인"]), ("table", [[("성명", "성명"), ("소속", "소속")], [("직위", "직위"), ("동행자", "동행자")], [("출장지", "출장지"), ("교통편", "교통편")],
                [("출장 기간", "{시작일} ~ {종료일}")], [("출장 목적", "출장 목적", 80)]]), ("head", "예상 경비"), ("items", "예상 경비", {"least": 4}), ("gap", 30),
                ("text", "위와 같이 출장을 신청하오니 승인하여 주시기 바랍니다."), ("gap", 18), ("me", "작성일", "신청인", "성명"), ("gap", 14), ("text", "{회사명} 귀중", 14)]),
    dict(id="overtime", name="시간외근로 신청서", file="{성명}_시간외근로신청서", note="보상 휴가는 근로자대표와 서면으로 합의한 경우에 사용할 수 있습니다.", fields=[
        *WHO, F("근로 구분", "choice", default="연장근로", hint="연장근로,야간근로,휴일근로"), F("근로일", "date", need=True, default="{오늘}"), F("시작 시각", "text", need=True, hint="18시 00분"),
        F("종료 시각", "text", need=True, hint="21시 00분"), F("총 시간", "text", hint="3시간", label="총 신청 시간"), F("업무 내용", "text", multi=True, need=True), F("보상 방법", "choice", default="수당 지급", hint="수당 지급,보상 휴가"), TODAY, TO, STAMP],
        blocks=_apply([("성명", "성명"), ("소속", "소속")], [("직위", "직위"), ("근로 구분", "근로 구분")], [("근로일", "근로일"), ("총 신청 시간", "총 시간")], [("근로 예정 시간", "{시작 시각} ~ {종료 시각}")],
                      [("업무 내용", "업무 내용", 100)], [("보상 방법", "보상 방법")], ask="위와 같이 시간외근로를 신청합니다.", title="시간외근로 신청서")),
    dict(id="supply", name="비품 구매 신청서", file="비품구매신청서_{성명}_{작성일}", fields=[
        *WHO, F("필요일", "date", label="사용 예정일"), F("신청 사유", "text", multi=True), F("품목", "items", cols=_ITEM, need=True), F("부가세", "choice", default="별도", hint="별도,포함,없음"), TODAY, TO, STAMP],
        blocks=[("title", "비품 구매 신청서"), ("approval", ["담당", "검토", "승인"]), ("table", [[("성명", "성명"), ("소속", "소속")], [("직위", "직위"), ("사용 예정일", "필요일")], [("신청 사유", "신청 사유", 56)]]), ("gap", 12),
                ("items", "품목", {"least": 7}), ("gap", 26), ("text", "위와 같이 구매를 신청합니다."), ("gap", 14), ("me", "작성일", "신청인", "성명"), ("gap", 8), ("text", "{회사명} 귀중", 14)]),
    dict(id="entry", name="참가신청서", file="{행사명}_참가신청서_{성명}", fields=[
        F("행사명", "text", need=True), F("성명", need=True), F("생년월일"), F("연락처"), F("이메일"), F("소속"), F("주소"), F("참가 인원", "text"), F("신청 내용", "text", multi=True), F("요청 사항", "text", each=True, multi=True),
        TODAY, F("주최", "company", default="{회사명}"), STAMP],
        blocks=[("title", "참가신청서"), ("table", [[("행사명", "행사명")], [("성명", "성명"), ("생년월일", "생년월일")], [("연락처", "연락처"), ("이메일", "이메일")], [("소속", "소속"), ("참가 인원", "참가 인원")], [("주소", "주소")],
                [("신청 내용", "신청 내용", 90)], [("요청 사항", "요청 사항", 70)]]), ("gap", 50), ("text", "위와 같이 참가를 신청합니다."), ("gap", 26), ("me", "작성일", "신청인", "성명"), ("gap", 26), ("text", "{주최} 귀중", 14)]),
    dict(id="privacy", name="개인정보 수집 및 이용 동의서", file="개인정보동의서_{성명}", note=_ADVICE, fields=[
        F("회사명", default="{회사명}", need=True), F("수집 및 이용 목적", "text", multi=True, need=True, hint="회원 가입, 서비스 안내"), F("수집 항목", "text", multi=True, need=True, hint="성명, 연락처, 이메일"),
        F("보유 및 이용 기간", "text", need=True, hint="동의일부터 1년"), F("거부 시 불이익", "text", need=True, hint="회원 서비스 이용 제한"),
        F("동의 여부", "choice", hint=" ,동의함,동의하지 않음"), F("성명"), F("연락처"), TODAY, STAMP],
        blocks=[("title", "개인정보 수집 및 이용 동의서"), ("para", "{회사명}{은} 개인정보 보호법에 따라 아래와 같이 개인정보를 수집하고 이용하고자 합니다. 내용을 확인한 후 동의 여부를 표시하여 주시기 바랍니다."), ("gap", 12),
                ("notice3", [("수집 및 이용 목적", "수집 및 이용 목적"), ("수집 항목", "수집 항목"), ("보유 및 이용 기간", "보유 및 이용 기간")]), ("gap", 12),
                ("para", "귀하는 개인정보의 수집 및 이용에 대한 동의를 거부할 권리가 있습니다.\n동의 거부에 따른 불이익: {거부 시 불이익}"), ("gap", 16),
                ("agree", "위와 같이 개인정보를 수집하고 이용하는 데 동의하십니까?", "동의 여부"), ("gap", 14), ("table", [[("성명", "성명"), ("연락처", "연락처")]]), ("to", 590), ("me", "작성일", "성명", "성명"), ("gap", 20), ("text", "{회사명} 귀중", 14)]),
    dict(id="privacy3", name="개인정보 제3자 제공 동의서", file="제3자제공동의서_{성명}", note=_ADVICE, fields=[
        F("회사명", default="{회사명}", need=True), F("제공받는 자", "company", need=True), F("제공받는 자의 이용 목적", "text", multi=True, need=True), F("제공 항목", "text", multi=True, need=True, hint="성명, 연락처"),
        F("보유 및 이용 기간", "text", need=True, hint="제공일부터 1년"), F("거부 시 불이익", "text", need=True, hint="회원 서비스 이용 제한"),
        F("동의 여부", "choice", hint=" ,동의함,동의하지 않음"), F("성명"), F("연락처"), TODAY, STAMP],
        blocks=[("title", "개인정보 제3자 제공 동의서"), ("para", "{회사명}{은} 개인정보 보호법에 따라 아래와 같이 개인정보를 제3자에게 제공하고자 합니다. 내용을 확인한 후 동의 여부를 표시하여 주시기 바랍니다."), ("gap", 12),
                ("notice3", [("제공받는 자", "제공받는 자"), ("제공받는 자의 이용 목적", "제공받는 자의 이용 목적"), ("제공 항목", "제공 항목"), ("보유 및 이용 기간", "보유 및 이용 기간")]), ("gap", 12),
                ("para", "귀하는 개인정보의 제3자 제공에 대한 동의를 거부할 권리가 있습니다.\n동의 거부에 따른 불이익: {거부 시 불이익}"), ("gap", 16),
                ("agree", "위와 같이 개인정보를 제3자에게 제공하는 데 동의하십니까?", "동의 여부"), ("gap", 14), ("table", [[("성명", "성명"), ("연락처", "연락처")]]), ("to", 590), ("me", "작성일", "성명", "성명"), ("gap", 20), ("text", "{회사명} 귀중", 14)]),
    dict(id="portrait", name="초상권 사용 동의서", file="초상권사용동의서_{성명}", note=_ADVICE, fields=[
        F("촬영명", "text", need=True, hint="2026년 송년회 사진 촬영"), F("촬영일", "date"), F("사용 목적", "text", need=True, hint="홍보물 제작"), F("사용 매체", "text", hint="홈페이지, SNS, 인쇄물"),
        F("사용 기간", "text", need=True, hint="동의일부터 2년"), F("성명", need=True), F("생년월일"), F("연락처"), F("법정대리인 성명", "name", hint="촬영 대상이 미성년자일 때 입력"), TODAY, F("회사명", default="{회사명}", need=True), STAMP],
        blocks=[("title", "초상권 사용 동의서"), ("table", [[("촬영명", "촬영명")], [("촬영일", "촬영일"), ("사용 기간", "사용 기간")], [("사용 목적", "사용 목적")], [("사용 매체", "사용 매체")]]), ("gap", 20),
                ("body", "1. 본인은 {회사명}{이} 위 촬영에서 얻은 사진과 영상 속 본인의 얼굴, 모습, 음성을 위에 적은 목적, 매체, 기간의 범위에서 사용하는 데 동의합니다.\n"
                         "2. {회사명}{은} 위 목적 외의 용도로 사용하거나 본인의 명예를 훼손하는 방식으로 편집하지 않습니다.\n"
                         "3. 본인은 언제든지 동의를 철회할 수 있으며, 철회한 경우 {회사명}{은} 이후의 사용을 중단합니다.\n"
                         "4. 본인은 동의를 거부할 수 있으며, 거부하는 경우 촬영 대상에서 제외됩니다."), ("gap", 18),
                ("table", [[("성명", "성명"), ("생년월일", "생년월일")], [("연락처", "연락처")]]), ("to", 610), ("me", "작성일", "동의인", "성명"), ("if", "법정대리인 성명", ("me", "", "법정대리인", "법정대리인 성명")), ("gap", 20), ("text", "{회사명} 귀중", 14)]),
    dict(id="parent", name="보호자 동의서", file="보호자동의서_{성명}", note="참가자가 만 14세 미만이면 보호자에게 '개인정보 수집 및 이용 동의서'도 함께 받으세요.", fields=[
        F("행사명", "text", need=True), F("행사 기간", "text"), F("장소", "text"), F("성명", need=True), F("생년월일"), F("소속", hint="학교, 학년"), F("보호자 성명", need=True), F("관계", "text", hint="부, 모", label="참가자와의 관계"),
        F("보호자 연락처"), F("건강 상태", "text", multi=True, hint="알레르기, 복용 중인 약", ok="건강 정보 이용 동의"),
        F("건강 정보 이용 동의", "choice", hint=" ,동의함,동의하지 않음", need="건강 상태"), F("참고 사항", "text", multi=True, hint="채식, 귀가 방법"), TODAY, F("주최", "company", default="{회사명}"), STAMP],
        blocks=[("title", "보호자 동의서"), ("sides", [("행사", [[("행사명", "행사명")], [("기간", "행사 기간")], [("장소", "장소")]]), ("참가자", [[("성명", "성명"), ("생년월일", "생년월일")], [("소속", "소속")]]),
                ("보호자", [[("성명", "보호자 성명"), ("참가자와의 관계", "관계")], [("연락처", "보호자 연락처")]]), ("전달 사항", [[("건강 상태", "건강 상태", 56)], [("참고 사항", "참고 사항", 40)]])]), ("gap", 20),
                ("agree", "건강 상태에 관한 정보를 행사 중 안전 관리에만 이용하고 행사가 끝난 후 파기하는 데 동의하십니까?\n동의를 거부할 권리가 있으며, 거부하면 건강 상태에 맞춘 안전 관리가 어려울 수 있습니다.", "건강 정보 이용 동의"), ("gap", 24),
                ("text", "본인은 위 참가자의 보호자로서 행사 참가에 동의합니다."), ("gap", 26), ("me", "작성일", "보호자", "보호자 성명"), ("gap", 26), ("text", "{주최} 귀중", 14)]),

    # ---------- Certificates, completion and awards ----------
    dict(id="attend", name="참가확인서", file="{성명}_참가확인서", fields=[
        F("문서번호", "text", hint="2026-001"), F("성명", need=True), F("생년월일"), F("소속"), F("행사명", "text", need=True), F("참가 기간", "text", need=True, hint="2026년 12월 1일 ~ 12월 2일"), F("장소", "text"), F("참가 내용", "text", multi=True),
        F("발급일", default="{오늘}"), F("기관명", default="{회사명}", need=True), CHIEF, F("대표자", default="{대표자}"), STAMP],
        blocks=[("title", "참가확인서"), ("docno", "문서번호"), ("open",), ("table", [[("성명", "성명"), ("생년월일", "생년월일")], [("소속", "소속")], [("행사명", "행사명")], [("참가 기간", "참가 기간"), ("장소", "장소")], [("참가 내용", "참가 내용")]]),
                ("gap", 60), ("text", "위 사람이 위 행사에 참가하였음을 확인합니다."), ("to", 560), ("sign", "발급일", "기관명", "{대표자 직함}", "대표자"), ("close", 700)]),
    _honor("commend", "표창장", "위 사람은 맡은 업무를 성실히 수행하여\n조직 발전에 기여한 공이 크므로\n이에 표창합니다."),
    _honor("thanks", "감사장", "귀하께서는 깊은 관심과 헌신으로\n큰 도움을 주셨기에\n감사의 마음을 담아 이 감사장을 드립니다.", team="다온상사 대표"),
    _honor("appoint", "임명장", "위 사람을\n{직책}{으로} 임명합니다.", "직책"),
    _honor("commission", "위촉장", "위 사람을\n{직책}{으로} 위촉합니다.", "직책", "다온상사 이사", [F("위촉 기간", "text", hint="2027년 1월 1일 ~ 2027년 12월 31일")]),

    # ---------- Work and reports ----------
    dict(id="proposal", name="품의서", file="품의서_{제목}", fields=[
        F("문서번호", "text", hint="2026-001"), F("성명", need=True, label="기안자"), F("소속"), F("작성일", default="{오늘}"), F("시행 예정일", "date"), F("제목", "text", need=True), F("품의 내용", "text", multi=True, need=True), F("예상 비용", "items", cols=_COST), F("부가세", "choice", default="포함", hint="포함,별도,없음"),
        F("기대 효과", "text", multi=True), F("첨부 서류", "text")],
        blocks=[("title", "품의서"), ("approval", ["담당", "팀장", "임원", "대표"]), ("table", [[("문서번호", "문서번호"), ("작성일", "작성일")], [("기안자", "성명"), ("소속", "소속")], [("시행 예정일", "시행 예정일"), ("첨부 서류", "첨부 서류")], [("제목", "제목")]]),
                ("section", "품의 내용"), ("head", "예상 비용"), ("items", "예상 비용", {"least": 4}), ("section", "기대 효과"), ("gap", 24), ("text", "위와 같이 품의하오니 재가하여 주시기 바랍니다.", 11.5)]),
    dict(id="brief", name="업무보고서", file="{제목}", fields=[
        F("제목", "text", need=True), F("보고 개요", "text", multi=True, hint="보고 내용을 한두 문장으로 입력"), F("보고일", "text", default="{오늘}"), F("보고자", "text", hint="총무팀 팀장 홍길동"), F("연락처"),
        F("내용", "text", multi=True, need=True, hint="줄 맨 앞에 기호를 붙여 서식을 지정하세요. # 소제목, ㅇ 본문, - 세부 항목, * 참고 사항. Excel에서 복사한 표도 붙여넣을 수 있습니다."), F("담당자", "text", hint="총무팀 홍길동 (02-000-0000)")],
        blocks=[("brief",)]),
    dict(id="report", name="보고서(표지 포함)", file="{제목}", fields=[
        F("제목", "text", need=True), F("작성일", "text", default="{오늘}"), F("기관명", default="{회사명}", need=True),
        F("내용", "text", multi=True, need=True, hint="줄 맨 앞에 기호를 붙여 서식을 지정하세요. # 장 제목, ## 소제목, ㅇ 본문, - 세부 항목, * 참고 사항. 목차는 장 제목으로 만들어집니다. Excel에서 복사한 표도 붙여넣을 수 있습니다."), F("붙임", "text", multi=True)],
        blocks=[("report",)]),
    dict(id="onepage", name="한 장 보고서", one=True, file="{제목}", fields=[
        F("구분", "choice", default="보고", hint="긴급,보고,공유"), F("제목", "text", need=True), F("보고일", "text", default="{오늘}"), F("보고자", "text", hint="총무팀장"), F("연락처"),
        F("내용", "text", multi=True, need=True, hint="줄 맨 앞에 기호를 붙여 서식을 지정하세요. # 소제목, ㅇ 본문, - 세부 항목, * 참고 사항. Excel에서 복사한 표도 붙여넣을 수 있습니다."),
        F("보고 경로", "text", hint="팀장, 본부장"), F("외부 수신처", "text", default="해당 없음")],
        blocks=[("onepage",)]),
    dict(id="daily", name="일일 업무일지", file="{성명}_업무일지_{작성일}", fields=[
        F("작성일", default="{오늘}"), *WHO, F("오늘 업무", "items", cols=_DOING), F("내일 계획", "items", cols=_DOING[:2]), F("특이 사항", "text", multi=True)],
        blocks=[("title", "일일 업무일지"), ("approval", ["담당", "검토", "승인"]), ("table", [[("작성일", "작성일"), ("성명", "성명")], [("소속", "소속"), ("직위", "직위")]]), ("head", "오늘 업무"),
                ("items", "오늘 업무", {"least": 7, "total": False}), ("head", "내일 계획"), ("items", "내일 계획", {"least": 4, "total": False}), ("gap", 14), ("table", [[("특이 사항", "특이 사항", 70)]])]),
    dict(id="weekly", name="주간 업무보고", file="주간업무보고_{소속}_{작성일}", fields=[
        F("보고 기간", "text", need=True, hint="2026년 12월 21일 ~ 12월 25일"), F("작성일", default="{오늘}"), F("성명", need=True, label="작성자"), F("소속"),
        F("금주 실적", "items", cols=[("업무", 110, "중"), ("추진 내용", 250, "글"), ("진행률", 60, "중"), ("비고", 70, "중")]),
        F("차주 계획", "items", cols=[("업무", 110, "중"), ("추진 계획", 250, "글"), ("완료 예정일", 80, "중"), ("비고", 60, "중")]), F("협조 요청 사항", "text", multi=True, label="협조 요청")],
        blocks=[("title", "주간 업무보고"), ("approval", ["담당", "검토", "승인"]), ("table", [[("보고 기간", "보고 기간"), ("작성일", "작성일")], [("작성자", "성명"), ("소속", "소속")]]), ("head", "금주 실적"),
                ("items", "금주 실적", {"least": 7, "total": False}), ("head", "차주 계획"), ("items", "차주 계획", {"least": 6, "total": False}), ("gap", 14), ("table", [[("협조 요청", "협조 요청 사항", 80)]])]),
    dict(id="tripreport", name="출장보고서", file="{성명}_출장보고서", fields=[
        *WHO, F("출장지", "text", need=True), F("시작일", "date", need=True), F("종료일", "date", need=True), F("동행자", "name"), F("출장 목적", "text", multi=True), F("출장 결과", "text", multi=True, need=True), F("향후 계획", "text", multi=True),
        F("사용 경비", "items", cols=_COST), TODAY],
        blocks=[("title", "출장보고서"), ("approval", ["담당", "검토", "승인"]), ("table", [[("성명", "성명"), ("소속", "소속")], [("직위", "직위"), ("동행자", "동행자")], [("출장지", "출장지"), ("작성일", "작성일")], [("출장 기간", "{시작일} ~ {종료일}")],
                [("출장 목적", "출장 목적")]]), ("section", "출장 결과"), ("section", "향후 계획"), ("head", "사용 경비"), ("items", "사용 경비", {"least": 4})]),
    dict(id="request", name="업무 협조 요청서", file="업무협조요청서_{제목}", fields=[
        F("문서번호", "text"), F("요청 부서", need=True), F("요청자", "name", need=True), F("협조 부서", need=True), F("요청일", "date", default="{오늘}"), F("회신 기한", "date"), F("제목", "text", need=True), F("협조 사유", "text", multi=True),
        F("요청 내용", "text", multi=True, need=True), F("첨부 서류", "text")],
        blocks=[("title", "업무 협조 요청서"), ("approval", ["담당", "검토", "승인"]), ("table", [[("문서번호", "문서번호"), ("요청일", "요청일")], [("요청 부서", "요청 부서"), ("요청자", "요청자")], [("협조 부서", "협조 부서"), ("회신 기한", "회신 기한")], [("제목", "제목")],
                [("협조 사유", "협조 사유", 80)], [("요청 내용", "요청 내용", 190)], [("첨부 서류", "첨부 서류")]]), ("gap", 34), ("text", "위와 같이 업무 협조를 요청합니다.")]),
    dict(id="apology", name="시말서", file="{성명}_시말서", fields=[
        *WHO, F("발생 일시", "date", need=True, hint="2026년 12월 21일 14시 20분"), F("장소", "text"), F("제목", "text"), F("발생 경위", "text", multi=True, need=True), F("재발 방지 대책", "text", multi=True), TODAY, TO, STAMP],
        blocks=[("title", "시말서"), ("table", [[("성명", "성명"), ("소속", "소속")], [("직위", "직위"), ("장소", "장소")], [("발생 일시", "발생 일시")], [("제목", "제목")], [("발생 경위", "발생 경위", 170)], [("재발 방지 대책", "재발 방지 대책", 100)]]),
                ("gap", 34), ("text", "위 내용은 사실과 다름이 없습니다."), ("gap", 18), ("me", "작성일", "작성자", "성명"), ("gap", 16), ("text", "{회사명} 귀중", 14)]),
    dict(id="incident", name="경위서", file="{성명}_경위서", fields=[
        *WHO, F("발생 일시", "date", need=True, hint="2026년 12월 21일 14시 20분"), F("장소", "text"), F("관련자", "name"), F("발생 경위", "text", multi=True, need=True), F("피해 내용", "text", multi=True), F("조치 내용", "text", multi=True), TODAY, TO, STAMP],
        blocks=[("title", "경위서"), ("table", [[("성명", "성명"), ("소속", "소속")], [("직위", "직위"), ("관련자", "관련자")], [("발생 일시", "발생 일시")], [("장소", "장소")], [("발생 경위", "발생 경위", 180)], [("피해 내용", "피해 내용", 70)],
                [("조치 내용", "조치 내용", 80)]]), ("gap", 30), ("text", "위 내용은 사실과 다름이 없습니다."), ("gap", 18), ("me", "작성일", "작성자", "성명"), ("gap", 16), ("text", "{회사명} 귀중", 14)]),
    dict(id="handover", name="업무 인수인계서", file="업무인수인계서_{인계자}", fields=[
        F("인계자", "name", need=True), F("인계자 소속"), F("인수자", "name", need=True), F("인수자 소속"), F("인수인계일", "date", default="{오늘}"), F("인계 사유", "text", hint="퇴직, 부서 이동"),
        F("인계 업무", "items", cols=[("업무", 110, "중"), ("내용", 230, "글"), ("진행 상황", 80, "중"), ("비고", 70, "중")]),
        F("인계 자료", "items", cols=[("자료 및 물품", 200, "글"), ("수량", 50, "중"), ("보관 장소", 130, "중"), ("비고", 90, "중")]), F("유의 사항", "text", multi=True), F("확인자", "name", hint="부서장이 확인할 때 입력"), STAMP],
        blocks=[("title", "업무 인수인계서"), ("table", [[("인계자", "인계자"), ("소속", "인계자 소속")], [("인수자", "인수자"), ("소속", "인수자 소속")], [("인수인계일", "인수인계일"), ("인계 사유", "인계 사유")]]), ("head", "인계 업무"),
                ("items", "인계 업무", {"least": 6, "total": False}), ("head", "인계 자료"), ("items", "인계 자료", {"least": 4, "total": False}), ("gap", 12), ("table", [[("유의 사항", "유의 사항", 60)]]), ("gap", 18),
                ("text", "위와 같이 업무를 인계하고 인수하였음을 확인합니다."), ("text", "{인수인계일}"), ("both", [("인계자", [("성명", "인계자")]), ("인수자", [("성명", "인수자")]), ("확인자", [("성명", "확인자")], "확인자")])]),

    # ---------- Official letters and power of attorney ----------
    dict(id="gov", name="공문(공공기관용)", file="{제목}", fields=[
        F("기관명", default="{회사명}", need=True), F("수신", "text", need=True, hint="한빛구청장 (총무과장)"), F("경유", "text"), F("제목", "text", need=True),
        F("내용", "text", multi=True, need=True, hint="항목은 1., 가., 1), 가) 순서로 입력하세요. 단계에 맞게 들여쓰기가 적용됩니다."), F("붙임", "text", multi=True, hint="한 줄에 하나씩 입력 (참석자 명단 1부.)"),
        F("발신 명의", "text", hint="한빛협회장"), F("기안자", "text", hint="주무관 홍길동"), F("검토자", "text", hint="팀장 김하나"), F("결재권자", "text", hint="과장 이두리"), F("협조자", "text"), F("시행 번호", "text", hint="총무과-1234"),
        F("시행일", "text", hint="2026. 12. 23."), F("접수 번호", "text"), F("우편번호", "text"), F("주소", default="{주소}"), F("홈페이지", "text"), F("전화", default="{전화}"), F("팩스", default="{팩스}"), F("이메일", default="{이메일}"),
        F("공개 구분", "choice", default="공개", hint="공개,부분공개,비공개"), STAMP],
        blocks=[("gov",)]),
    dict(id="seal", name="사용인감계", file="사용인감계_{제출처}", fields=[
        F("용도", "text", multi=True, need=True, each=True, hint="사무용 가구 구매 입찰 참가와 계약 체결"), F("제출처", "company", need=True, each=True), F("첨부 서류", "text", default="법인인감증명서 1부"), F("작성일", default="{오늘}"),
        F("회사명", default="{회사명}", need=True), F("사업자번호", default="{사업자번호}"), F("법인번호", default="{법인번호}"), F("주소", default="{주소}"), BOSS, F("대표자", default="{대표자}", need=True), F("도장 표시", "choice", default="(법인인감)", hint="(법인인감),(인)"), F("사용인감", "stamp"), F("법인인감", "stamp")],
        blocks=[("title", "사용인감계"), ("seals", ["사용인감", "법인인감"]), ("gap", 16), ("table", [[("용도", "용도")], [("첨부 서류", "첨부 서류")]]), ("gap", 34),
                ("text", "위 사용인감은 당사가 위 용도에 법인인감 대신 사용하는 인감이며,\n당사는 이 인감의 사용으로 발생하는 모든 책임을 지겠습니다.\n이에 사용인감계를 제출합니다."), ("to", 560),
                ("text", "{작성일}"), ("gap", 18), ("firm", [("상호", "회사명"), ("사업자번호", "사업자번호"), ("법인번호", "법인번호"), ("주소", "주소"), ("{대표자 직함}", "대표자")], "도장 표시", "법인인감"), ("gap", 16), ("honor", "제출처"),
                ("if", "_빈 양식", ("text", " " * 30 + "귀중", 14))]),

    # ---------- Trade and accounting ----------
    dict(id="order", name="발주서", file="발주서_{받는 곳}_{발주일}", fields=[
        F("발주번호", "text", hint="2026-001"), F("받는 곳", "company", need=True), F("발주일", "date", default="{오늘}"), F("납기일", "date"), F("납품 장소", "text"), F("결제 조건", "text", hint="납품 후 30일 이내 계좌이체"),
        F("회사명", default="{회사명}", need=True), F("대표자", default="{대표자}"), F("사업자번호", default="{사업자번호}"), F("주소", default="{주소}"), F("전화", default="{전화}"), F("품목", "items", cols=_ITEM, need=True),
        F("부가세", "choice", default="별도", hint="별도,포함,없음"), F("비고", multi=True), F("수락 서명란", "choice", default="표시 안 함", hint="표시 안 함,표시"), STAMP],
        blocks=[("title", "발주서"), ("pair", "받는 곳", "발주번호", "발주일", "납기일", "납품 장소", "결제 조건"), ("total",), ("items", "품목", {}), ("note", "비고"),
                ("if", "수락 서명란=표시", ("right", "위 내용을 확인하고 수락합니다.   {받는 곳}                    (인)"))]),
    dict(id="purchase", name="구매품의서", file="구매품의서_{성명}_{작성일}", fields=[
        F("품의번호", "text", hint="2026-001"), F("성명", need=True, label="작성자"), F("소속"), F("작성일", default="{오늘}"), F("납기일", "date"), F("거래처", "company"), F("구매 목적", "text", multi=True, need=True), F("품목", "items", cols=_ITEM, need=True),
        F("부가세", "choice", default="별도", hint="별도,포함,없음"), F("비고", multi=True)],
        blocks=[("title", "구매품의서"), ("approval", ["담당", "팀장", "임원", "대표"]), ("table", [[("품의번호", "품의번호"), ("작성일", "작성일")], [("작성자", "성명"), ("소속", "소속")], [("거래처", "거래처"), ("납기일", "납기일")], [("구매 목적", "구매 목적", 50)]]),
                ("gap", 12), ("total",), ("items", "품목", {}), ("note", "비고"), ("gap", 22), ("text", "위와 같이 구매하고자 하오니 재가하여 주시기 바랍니다.", 11.5)]),
    dict(id="invoice", name="대금 청구서", file="청구서_{받는 곳}_{청구일}", fields=[
        F("받는 곳", "company", need=True), F("청구일", "date", default="{오늘}"), F("지급 기한", "date"), F("회사명", default="{회사명}", need=True), F("대표자", default="{대표자}"), F("사업자번호", default="{사업자번호}"),
        F("주소", default="{주소}"), F("전화", default="{전화}"), F("입금 계좌", "bank", default="{계좌}"), F("청구 내역", "items", cols=_ITEM, need=True), F("부가세", "choice", default="별도", hint="별도,포함,없음"), F("비고", multi=True), STAMP],
        blocks=[("title", "대금 청구서"), ("pair", "받는 곳", "청구일", "지급 기한", "입금 계좌"), ("total",), ("items", "청구 내역", {}), ("note", "비고"), ("gap", 20), ("text", "위 금액을 청구합니다.", 11.5)]),
    dict(id="accept", name="인수증", file="인수증_{인수인}_{인수일}", fields=[
        F("인도인", "company", default="{회사명}", need=True), F("인도인 연락처", default="{전화}"), F("인수인", "name", need=True), F("인수인 연락처"), F("인수일", "date", default="{오늘}"), F("인수 장소", "text"),
        F("물품", "items", cols=[("품목", 170, "글"), ("규격", 100, "중"), ("수량", 60, "중"), ("비고", 120, "중")]), F("인수 상태", "choice", default="이상 없음", hint="이상 없음,비고 참고"), F("비고", multi=True, hint="파손이나 수량 부족이 있으면 입력"), STAMP],
        blocks=[("title", "인수증"), ("table", [[("인도인", "인도인"), ("연락처", "인도인 연락처")], [("인수인", "인수인"), ("연락처", "인수인 연락처")], [("인수일", "인수일"), ("인수 장소", "인수 장소")]]), ("gap", 12),
                ("items", "물품", {"least": 10, "total": False}), ("note", "비고"), ("gap", 34), ("if", "인수 상태=이상 없음", ("text", "위 물품을 이상 없이 인수하였음을 확인합니다.")),
                ("if", "인수 상태=비고 참고", ("text", "위 물품을 비고에 적은 내용과 같이 인수하였음을 확인합니다.")), ("gap", 20), ("me", "인수일", "인수인", "인수인")]),
    dict(id="deposit", name="입금표", file="입금표_{받는 곳}_{입금일}", fields=[
        F("받는 곳", "company", need=True, hint="돈을 낸 거래처", label="입금한 거래처"), F("금액", need=True), F("입금일", "date", default="{오늘}"), F("결제 방법", "choice", default="현금", hint="현금,계좌이체,카드,수표,어음"), F("내용", "text"),
        F("회사명", default="{회사명}", need=True), F("사업자번호", default="{사업자번호}"), F("주소", default="{주소}"), F("대표자", default="{대표자}"), BOSS, STAMP],
        blocks=[("title", "입금표"), ("honor", "받는 곳"), ("gap", 16), ("table", [[("금액", "일금 {금액한글}원정 ({금액}원)")], [("입금일", "입금일"), ("결제 방법", "결제 방법")], [("내용", "내용")], [("사업자번호", "사업자번호")], [("주소", "주소")]]),
                ("gap", 40), ("text", "위 금액을 정히 영수합니다."), ("gap", 30), ("sign", "입금일", "회사명", "{대표자 직함}", "대표자")]),
    dict(id="travel", name="여비 정산서", file="{성명}_여비정산서", fields=[
        *WHO, F("출장지", "text"), F("시작일", "date", need=True), F("종료일", "date", need=True), F("출장 목적", "text"), F("받을 계좌", "bank", label="입금 계좌"),
        F("사용 내역", "items", cols=[("날짜", 70, "중"), ("항목", 80, "중"), ("내용", 210, "글"), ("금액", 90, "금")]), F("선지급금", "money"), F("비고", multi=True, hint="증빙 목록, 규정 한도를 넘긴 이유"), TODAY, STAMP],
        blocks=[("title", "여비 정산서"), ("approval", ["담당", "검토", "승인"]), ("table", [[("성명", "성명"), ("소속", "소속")], [("직위", "직위"), ("출장지", "출장지")], [("출장 기간", "{시작일} ~ {종료일}")], [("출장 목적", "출장 목적")], [("입금 계좌", "받을 계좌")]]),
                ("gap", 12), ("items", "사용 내역", {"least": 7}), ("settle", "선지급금"), ("note", "비고"), ("gap", 24), ("text", "위와 같이 정산을 신청합니다."), ("gap", 10), ("me", "작성일", "신청인", "성명")]),

    # ---------- Contracts and legal ----------
    _contract("service_contract", "용역계약서", _INTRO % "용역계약", [
        F("용역명", "text", need=True), F("용역 내용", "text", multi=True, need=True), F("시작일", "date", need=True), F("종료일", "date", need=True), F("계약 금액", "money", need=True), F("부가세", "choice", default="별도", hint="별도,포함"),
        F("지급 방법", "text", multi=True, need=True, hint="계약 시 50%, 검수 완료 후 50%"), F("결과물", "choice", default="있음", hint="있음,없음"), F("제출 기한", "date", label="결과물 제출 기한"), F("검수 기간", "text", default="7일"), F("관할 법원", "text", default="관계 법령에 따른 관할 법원")], [
        ("목적", ["이 계약은 을이 갑에게 제공하는 용역에 관하여 갑과 을의 권리와 의무를 정하는 것을 목적으로 한다."]),
        ("용역의 내용", ["용역명: {용역명}", "용역의 구체적인 내용은 다음과 같다.\n{용역 내용}"]),
        ("계약 기간", ["계약 기간은 {시작일}부터 {종료일}까지로 하며, 갑과 을이 서면으로 합의하여 연장할 수 있다.", ("결과물=있음&제출 기한", "을은 {제출 기한}까지 결과물을 갑에게 제출한다.")]),
        ("계약 금액 및 지급", ["계약 금액은 일금 {계약 금액한글}원정({계약 금액}원, 부가가치세 {부가세})으로 한다.", "갑은 다음과 같이 대금을 지급한다.\n{지급 방법}"]),
        ("을의 의무", ["을은 선량한 관리자의 주의로 용역을 수행하여야 하며, 갑의 서면 동의 없이 용역의 전부 또는 일부를 제3자에게 맡길 수 없다."]),
        ("검수", [("결과물=있음", "갑은 결과물을 제출받은 날부터 {검수 기간} 이내에 검수하며, 계약 내용과 다른 부분이 있는 경우 을에게 보완을 요구할 수 있다."),
                ("결과물=없음", "갑은 용역 수행이 끝난 날(매월 대금을 정산하는 경우 매월 말일)부터 {검수 기간} 이내에 수행 내용을 확인하며, 계약 내용과 다른 부분이 있는 경우 을에게 보완을 요구할 수 있다.")]),
        ("결과물의 권리", ["결과물의 소유권과 저작재산권(2차적저작물작성권을 포함한다)은 갑이 대금을 모두 지급한 때 갑에게 이전한다.", "을이 계약 전부터 보유한 자료와 제3자의 자료에 관한 권리는 이전하지 아니한다."], "결과물=있음"),
        ("비밀 유지", ["갑과 을은 계약을 이행하면서 알게 된 상대방의 비밀을 제3자에게 누설하여서는 아니 되며, 이 의무는 계약이 종료된 후에도 유지된다."]),
        ("계약의 해지", ["갑 또는 을이 계약을 위반하고 상대방이 14일 이상의 기간을 정하여 시정을 요구하였음에도 시정하지 아니한 경우 상대방은 계약을 해지할 수 있다.", "계약이 중도에 해지된 경우 갑과 을은 해지일까지 수행된 용역의 비율에 따라 대금을 정산한다."]),
        ("손해배상", ["갑 또는 을이 계약을 위반하여 상대방에게 손해를 입힌 경우 그 손해를 배상하여야 한다."]),
        ("분쟁의 해결", ["이 계약에 정하지 아니한 사항은 관계 법령과 거래 관행에 따른다.", "이 계약에 관한 소송의 제1심 법원은 {관할 법원}{으로} 한다."])], sides=("발주자", "수행자")),
    _contract("sale", "물품 매매계약서", _INTRO % "물품 매매계약", [
        F("물품", "items", cols=_ITEM, need=True), F("부가세", "choice", default="별도", hint="별도,포함,없음"), F("인도일", "date", need=True), F("인도 장소", "text", need=True), F("지급 방법", "text", multi=True, need=True, hint="인도 후 7일 이내 계좌이체"),
        F("관할 법원", "text", default="관계 법령에 따른 관할 법원")], [
        ("매매 물품 및 대금", ["갑은 아래 물품을 을에게 매도하고, 을은 이를 매수한다.", ("items", "물품", {"least": 4})]),
        ("물품의 인도", ["갑은 {인도일}까지 {인도 장소}에서 을에게 물품을 인도하여야 한다."]),
        ("대금의 지급", ["을은 다음과 같이 대금을 지급한다.\n{지급 방법}"]),
        ("검수", ["을은 물품을 인도받은 날부터 7일 이내에 검수하여야 하며, 하자를 발견한 경우 즉시 갑에게 통지하여야 한다."]),
        ("하자 담보", ["물품에 하자가 있는 경우 갑은 을의 요구에 따라 물품을 교환 또는 수리하거나 대금을 감액하여야 한다. 이 조항은 관계 법령에 따른 을의 권리 행사에 영향을 미치지 아니한다."]),
        ("소유권 이전 및 위험 부담", ["물품의 소유권은 물품의 인도와 대금의 완납이 모두 이루어진 때 을에게 이전한다.", "물품의 멸실 또는 훼손에 따른 손해는 인도 전에는 갑이, 인도 후에는 을이 부담한다."]),
        ("계약의 해제", ["갑 또는 을이 계약을 위반하고 상당한 기간을 정한 이행 요구에도 이행하지 아니한 경우 상대방은 계약을 해제할 수 있다."]),
        ("분쟁의 해결", ["이 계약에 관한 소송의 제1심 법원은 {관할 법원}{으로} 한다."])], sides=("매도인", "매수인")),
    _contract("nda", "비밀유지계약서", _INTRO % "비밀유지계약", [
        F("목적", "text", multi=True, need=True, hint="신제품 공동 개발 검토"), F("비밀 유지 기간", "text", need=True, default="정보를 제공받은 날부터 3년"), F("관할 법원", "text", default="관계 법령에 따른 관할 법원")], [
        ("목적", ["이 계약은 갑과 을이 다음 목적을 위하여 서로 제공하는 정보의 비밀 유지에 관한 사항을 정한다.\n{목적}"]),
        ("비밀 정보", ["비밀 정보란 문서, 구두, 전자파일 등 형태와 관계없이 상대방에게 제공된 기술, 영업, 재무에 관한 모든 정보를 말한다.",
                   "제공받기 전에 이미 알고 있던 정보, 제공받은 당사자의 위반 없이 공개된 정보, 독자적으로 개발한 정보, 제3자에게서 적법하게 취득한 정보는 비밀 정보에서 제외한다."]),
        ("비밀 유지 의무", ["정보를 제공받은 당사자는 상대방의 서면 동의 없이 비밀 정보를 제3자에게 공개하거나 위 목적 외의 용도로 사용하여서는 아니 된다.",
                     "비밀 정보는 업무상 필요한 임직원에게만 제공하고, 그 임직원에게도 같은 의무를 지게 하여야 한다.",
                     "법령 또는 법원의 명령에 따라 비밀 정보를 공개하여야 하는 경우 상대방에게 미리 알리고 필요한 범위에서만 공개한다."]),
        ("자료의 반환", ["상대방이 요구하거나 계약이 종료된 경우 제공받은 자료를 즉시 반환하거나 폐기하여야 한다."]),
        ("유효 기간", ["이 계약에 따른 비밀 유지 의무는 {비밀 유지 기간} 동안 유효하다."]),
        ("손해배상", ["계약을 위반하여 상대방에게 손해를 입힌 당사자는 그 손해를 배상하여야 한다."]),
        ("분쟁의 해결", ["이 계약에 관한 소송의 제1심 법원은 {관할 법원}{으로} 한다."])]),
    _contract("mou", "업무협약서", "{갑}(이하 '갑'이라 한다){과} {을}(이하 '을'이라 한다){은} 상호 협력을 위하여 다음과 같이 업무협약을 체결한다.", [
        F("협약 목적", "text", multi=True, need=True), F("협력 분야", "text", multi=True, need=True), F("갑의 역할", "text", multi=True), F("을의 역할", "text", multi=True), F("협약 기간", "text", need=True, default="협약일부터 1년")], [
        ("목적", ["{협약 목적}"]), ("협력 분야", ["갑과 을은 다음 분야에서 협력한다.\n{협력 분야}"]), ("갑의 역할", ["{갑의 역할}"], "갑의 역할"), ("을의 역할", ["{을의 역할}"], "을의 역할"),
        ("협약 기간", ["협약 기간은 {협약 기간}{으로} 하며, 기간이 끝나기 1개월 전까지 어느 당사자도 상대방에게 갱신 거절의 의사를 서면으로 통지하지 아니한 경우 같은 조건으로 1년씩 연장된다."]),
        ("비밀 유지", ["갑과 을은 협약을 이행하면서 알게 된 상대방의 비밀을 동의 없이 제3자에게 공개하여서는 아니 되며, 이 의무는 협약이 종료된 후에도 유지된다."]),
        ("효력", ["이 협약은 상호 협력을 위한 기본 사항을 정한 것으로, 비밀 유지 조항을 제외하고 법적 구속력을 가지지 아니한다. 구체적인 사항은 별도의 계약으로 정한다."])], doc="협약", org="기관명"),
    _contract("agree", "합의서", "{갑}(이하 '갑'이라 한다){과} {을}(이하 '을'이라 한다){은} 아래 사안에 관하여 다음과 같이 합의한다.", [
        F("사안", "text", multi=True, need=True), F("합의 내용", "text", multi=True, need=True), F("합의금", "money"), F("지급 당사자", "choice", default="을은 갑에게", hint="을은 갑에게,갑은 을에게", label="지급 방향"), F("지급 기한", "date", need="합의금"), F("입금 계좌", "bank")], [
        ("사안", ["{사안}"]), ("합의 내용", ["{합의 내용}"]), ("합의금", [("입금 계좌", "{지급 당사자} 합의금으로 일금 {합의금한글}원정({합의금}원)을 {지급 기한}까지 다음 계좌로 지급한다.\n{입금 계좌}"),
         ("!입금 계좌", "{지급 당사자} 합의금으로 일금 {합의금한글}원정({합의금}원)을 {지급 기한}까지 지급한다.")], "합의금"),
        ("추가 청구 금지", ["갑과 을은 이 합의에서 정한 의무가 모두 이행된 후 위 사안에 관하여 서로 민사상 추가 청구를 하지 아니한다."]),
        ("비밀 유지", ["갑과 을은 상대방의 동의 없이 합의 내용을 제3자에게 알리지 아니한다."])], doc="합의"),
    dict(id="loan", name="차용증", file="차용증_{차용인}", note=_ADVICE, fields=[
        F("차용 금액", "money", need=True), F("차용일", "date", default="{오늘}"), F("변제 기일", "date", need=True), F("이자율", "text", hint="연 5%, 무이자"), F("이자 지급일", "text", hint="매월 말일"), F("변제 방법", "text", hint="만기 일시 상환, 대여인 계좌로 입금"),
        F("변제 계좌", "bank"), F("지연손해금 비율", "text", hint="연 12%"), F("특약 사항", "text", multi=True), F("차용인", "name", need=True), F("차용인 생년월일"), F("차용인 주소"), F("차용인 연락처"), F("대여인", "name", need=True), F("대여인 대표자", "name", hint="대여인이 회사일 때 입력"), F("대여인 생년월일"), F("대여인 주소"), F("대여인 연락처"),
        F("보증인", "name", hint="보증인이 있을 때 입력"), F("보증인 생년월일"), F("보증인 주소"), F("보증 한도액", "money", need="보증인"), F("보증 기간", "text", hint="2028년 12월 23일까지 (비워 두면 법에 따라 3년)"), STAMP],
        blocks=[("title", "차용증"), ("table", [[("차용 금액", "일금 {차용 금액한글}원정 ({차용 금액}원)")], [("차용일", "차용일"), ("변제 기일", "변제 기일")], [("이자율", "이자율"), ("이자 지급일", "이자 지급일")], [("변제 방법", "변제 방법")], [("변제 계좌", "변제 계좌")]]),
                ("gap", 16), ("articles", [("차용", [("변제 방법", "차용인은 대여인에게서 위 금액을 틀림없이 차용하였으며, 변제 기일까지 위에 적은 방법으로 갚는다."),
                          ("!변제 방법", "차용인은 대여인에게서 위 금액을 틀림없이 차용하였으며, 변제 기일까지 모두 갚는다.")]),
                ("기한의 이익 상실", [("이자", "차용인이 이자 또는 나누어 갚기로 한 원금을 2회 이상 지급하지 아니하거나, 차용인의 재산에 압류 또는 강제집행이 개시되거나, 파산 또는 회생 절차가 신청된 경우 대여인은 변제 기일 전이라도 원금과 이자의 상환을 요구할 수 있다."),
                               ("!이자", "차용인이 나누어 갚기로 한 원금을 2회 이상 지급하지 아니하거나, 차용인의 재산에 압류 또는 강제집행이 개시되거나, 파산 또는 회생 절차가 신청된 경우 대여인은 변제 기일 전이라도 원금의 상환을 요구할 수 있다.")]),
                ("지연손해금", [("지연손해금 비율", "차용인이 변제 기일까지 갚지 아니한 경우 다 갚는 날까지 {지연손해금 비율}의 비율로 계산한 지연손해금을 지급한다. 다만 이자제한법에서 정한 한도를 초과할 수 없다."),
                               ("!지연손해금 비율", "차용인이 변제 기일까지 갚지 아니한 경우 다 갚는 날까지 관계 법령에서 정한 지연손해금을 지급한다.")]),
                ("보증", ["보증인은 차용인이 이 차용증에 따라 부담하는 원금, 이자, 지연손해금의 지급을 일금 {보증 한도액한글}원정({보증 한도액}원)을 한도로 보증한다.", ("보증 기간", "보증 기간은 {보증 기간}{으로} 한다.")], "보증인"),
                ("특약 사항", ["{특약 사항}"], "특약 사항")], "제"),
                ("gap", 10), ("text", "{차용일}"), ("gap", 6), ("both", [("차용인", [("주소", "차용인 주소"), ("생년월일", "차용인 생년월일"), ("연락처", "차용인 연락처"), ("성명", "차용인")]),
                ("대여인", [("상호", "대여인", "대여인 대표자"), ("주소", "대여인 주소"), ("생년월일", "대여인 생년월일", "!대여인 대표자"), ("연락처", "대여인 연락처"), ("대표자", "대여인 대표자", "대여인 대표자"), ("성명", "대여인", "!대여인 대표자")]),
                ("보증인", [("주소", "보증인 주소"), ("생년월일", "보증인 생년월일"), ("성명", "보증인")], "보증인")])]),
    dict(id="payplan", name="지불각서", file="지불각서_{성명}", note=_ADVICE, fields=[
        F("받는 사람", "name", need=True, label="지급받는 사람"), F("금액", need=True), F("지급 사유", "text", multi=True, need=True), F("지급 기한", "date", need=True), F("지급 방법", "text", multi=True, hint="계좌이체"), F("입금 계좌", "bank"), F("성명", need=True, label="작성자 성명"), F("생년월일"),
        F("주소"), F("연락처"), TODAY, STAMP],
        blocks=[("title", "지불각서"), ("table", [[("금액", "일금 {금액한글}원정 ({금액}원)")], [("지급 기한", "지급 기한")], [("지급 방법", "지급 방법")], [("입금 계좌", "입금 계좌")], [("지급 사유", "지급 사유", 80)]]), ("gap", 26),
                ("para", "본인은 위 금액을 지급 기한까지 {받는 사람}에게 지급할 것을 약속합니다. 기한까지 지급하지 아니한 경우 민사상 책임을 지겠습니다."), ("gap", 20),
                ("table", [[("성명", "성명"), ("생년월일", "생년월일")], [("주소", "주소")], [("연락처", "연락처")]]), ("to", 610), ("me", "작성일", "작성자", "성명"), ("gap", 20), ("honor", "받는 사람")]),
    dict(id="promise", name="각서", file="각서_{성명}", note=_ADVICE, fields=[
        F("성명", need=True), F("생년월일"), F("주소"), F("연락처"), F("각서 내용", "text", multi=True, need=True), TODAY, F("받는 사람", "text"), STAMP],
        blocks=[("title", "각서"), ("table", [[("성명", "성명"), ("생년월일", "생년월일")], [("주소", "주소")], [("연락처", "연락처")]]), ("gap", 26), ("body", "각서 내용"), ("to", 560), ("text", "본인은 위 내용을 성실히 이행할 것을 약속합니다."),
                ("gap", 24), ("me", "작성일", "작성자", "성명"), ("gap", 22), ("honor", "받는 사람")]),
    dict(id="certmail", name="내용증명", numbered=True, file="내용증명_{수신인}", note="수신인이 한 명이면 우체국 창구에 붙임 서류를 포함한 같은 문서 3부를 제출합니다. 중요한 내용은 보내기 전에 전문가의 검토를 받으세요.", fields=[
        F("수신인", "company", need=True), F("수신인 주소", need=True), F("발신인", "company", default="{회사명}", need=True), F("발신인 주소", default="{주소}", need=True), F("발신인 연락처", default="{전화}"), F("제목", "text", need=True),
        F("내용", "text", multi=True, need=True), F("붙임", "text", multi=True), F("발신일", "date", default="{오늘}"),
        F("발신 대표자", "text", default="대표이사 {대표자}", hint="회사 명의로 보낼 때 대표자의 직함과 이름 입력 (대표이사 김대표)"), STAMP],
        blocks=[("title", "내용증명"), ("sides", [("수신인", [[("성명 또는 상호", "수신인")], [("주소", "수신인 주소")]]), ("발신인", [[("성명 또는 상호", "발신인")], [("주소", "발신인 주소")], [("연락처", "발신인 연락처")]])]),
                ("gap", 14), ("lines", [("제목", "제목")]), ("body", "내용"), ("attach", "붙임"), ("gap", 40), ("me", "발신일", "발신인", "{발신인} {발신 대표자}")]),
    dict(id="terminate", name="계약 해지 통보서", file="계약해지통보서_{수신인}", note="참고용 양식입니다. 보내기 전에 계약서의 해지 사유, 통지 기한, 통지 방법을 확인하세요.", fields=[
        F("수신인", "company", need=True), F("수신인 주소"), F("발신인", "company", default="{회사명}", need=True), F("발신인 주소", default="{주소}"), F("발신인 연락처", default="{전화}"), F("계약명", "text", need=True), F("계약 체결일", "date"),
        F("해지일", "date", need=True), F("해지 근거", "text", hint="계약서 제8조"), F("해지 사유", "text", multi=True, need=True), F("요청 사항", "text", multi=True), F("발신일", "date", default="{오늘}"),
        F("발신 대표자", "text", default="대표이사 {대표자}", hint="회사 명의로 보낼 때 대표자의 직함과 이름 입력 (대표이사 김대표)"), STAMP],
        blocks=[("title", "계약 해지 통보서"), ("sides", [("수신인", [[("성명 또는 상호", "수신인")], [("주소", "수신인 주소")]]), ("발신인", [[("성명 또는 상호", "발신인")], [("주소", "발신인 주소")], [("연락처", "발신인 연락처")]])]),
                ("gap", 14), ("table", [[("계약명", "계약명")], [("계약 체결일", "계약 체결일"), ("해지일", "해지일")], [("해지 근거", "해지 근거")], [("해지 사유", "해지 사유", 120)], [("요청 사항", "요청 사항", 80)]]), ("gap", 30),
                ("text", "발신인은 위와 같은 사유로 {해지일} 자로 위 계약을 해지합니다."), ("gap", 24), ("me", "발신일", "발신인", "{발신인} {발신 대표자}")]),

    # ---------- Meetings and events ----------
    dict(id="eventplan", name="행사 계획서", file="{행사명}_계획서", fields=[
        F("행사명", "text", need=True), F("일시", "date", label="행사일"), F("시간", "text", hint="오전 10시 ~ 오후 1시"), F("장소", "text"), F("대상", "text"), F("예상 인원", "text"), F("담당자", "name"), F("행사 목적", "text", multi=True, need=True),
        F("세부 일정", "items", cols=[("시간", 100, "중"), ("내용", 260, "글"), ("담당", 90, "중")]), F("예산", "items", cols=_COST), F("준비 사항", "text", multi=True)],
        blocks=[("title", "행사 계획서"), ("table", [[("행사명", "행사명")], [("일시", "{일시 요일 포함} {시간}")], [("장소", "장소")], [("대상", "대상"), ("예상 인원", "예상 인원")], [("담당자", "담당자")], [("행사 목적", "행사 목적", 50)]]), ("head", "세부 일정"),
                ("items", "세부 일정", {"least": 6, "total": False}), ("head", "예산"), ("items", "예산", {"least": 4}), ("section", "준비 사항")]),
    dict(id="program", name="행사 순서지", file="{행사명}_순서지", fields=[
        F("행사명", "text", need=True), F("일시", "date", label="행사일"), F("시간", "text", hint="오후 2시 ~ 4시"), F("장소", "text"), F("사회", "name"), F("순서", "items", cols=[("순서", 160, "글"), ("내용", 160, "중"), ("담당", 110, "중")],
          rows=[["개회", "", ""], ["인사말", "", ""], ["폐회", "", ""]]), F("안내 사항", "text", multi=True), F("주최", "company", default="{회사명}")],
        blocks=[("program",)]),
    dict(id="invite", name="초대장", file="{행사명}_초대장", fields=[
        F("행사명", "text", need=True), F("받는 사람", "text", hint="귀하"), F("초대 문구", "text", multi=True, need=True, default="평소 보내 주신 관심에 감사드립니다.\n{행사명}에 귀하를 초대하오니\n바쁘시더라도 참석하시어 자리를 빛내 주시기 바랍니다."),
        F("일시", "date", label="행사일"), F("시간", "text", hint="오후 6시"), F("장소", "text"), F("신청 및 문의", "text", label="회신 및 문의"), F("작성일", default="{오늘}"), F("주최", "company", default="{회사명}", need=True)],
        blocks=[("invite",)]),
    dict(id="signin", name="참석자 서명부", file="{행사명}_참석자서명부", note="참석자 명단은 한 줄에 한 명씩 '이름, 소속, 연락처' 순서로 입력하세요. 소속과 연락처는 생략할 수 있습니다.", fields=[
        F("행사명", "text", need=True), F("일시", "date", default="{오늘}", label="행사일"), F("시간", "text", hint="오후 2시"), F("장소", "text"), F("연락처 표시", "choice", default="표시 안 함", hint="표시 안 함,표시"),
        F("참석자 명단", "text", multi=True, hint="한 줄에 한 명씩 '홍길동, 총무팀'과 같이 입력하세요. 비워 두면 직접 적을 수 있는 서명부가 만들어집니다.")],
        blocks=[("signin",)]),
    dict(id="announce", name="공고문", file="{제목}_공고문", fields=[
        F("공고 번호", "text", hint="제2026-1호"), F("제목", "text", need=True), F("내용", "text", multi=True, need=True), F("공고일", "date", default="{오늘}"), F("기관명", default="{회사명}", need=True), CHIEF,
        F("대표자", default="{대표자}"), STAMP],
        blocks=[("docno", "공고 번호", ""), ("title", "공고"), ("text", "{제목}", 15, True), ("gap", 20), ("body", "내용"), ("to", 610), ("sign", "공고일", "기관명", "{대표자 직함}", "대표자")]),
]

# ---------- Official letters by purpose ----------
_FROM = [F("보내는 곳", "company", default="{회사명}", need=True, label="발신"), F("문서번호", "text", hint="총무 제2026-001호"), F("시행일", "date", default="{오늘}"),
         F("받는 곳", "company", need=True, label="수신"), F("참조", "text", hint="총무팀장")]
_FROM_END = [F("담당자", "text", hint="총무팀 홍길동 대리 (02-000-0000)"), F("붙임", "text", multi=True, hint="붙임 문서를 한 줄에 하나씩 입력 (회사 소개서 1부.)"), BOSS, F("대표자", default="{대표자}"),
             F("주소", default="{주소}"), F("전화", default="{전화}"), STAMP]


def _official(id, name, title, fields, points):
    """Official letter that already contains a numbered body. Lines of fields left empty are not printed."""
    return dict(id=id, name=name, file="{제목}", fields=[*_FROM, F("제목", "text", need=True, default=title), *fields, *(replace(f, label="문의 담당자") if f.key == "담당자" and ("담당자", "문의: {담당자}") in points else f for f in _FROM_END)],
                blocks=[("letter", "보내는 곳", "주소", "전화"), ("lines", [("문서번호", "문서번호"), ("시행일", "시행일"), ("수신", "받는 곳"), ("참조", "참조"), ("제목", "제목")]),
                        ("points", points), ("attach", "붙임"), ("gap", 40), ("sign", "", "보내는 곳", "{대표자 직함}", "대표자")])


_HELLO = "귀사의 무궁한 발전을 기원합니다."
FORMS += [
    _official("off_ask", "공문(협조 요청)", "업무 협조 요청", [
        F("요청 배경", "text", multi=True, need=True, hint="당사는 2027년 1월 11일부터 본사 사옥의 전기 설비를 교체할 예정입니다."), F("요청 사항", "text", multi=True, need=True, hint="한 줄에 하나씩 입력"),
        F("협조 기간", "text", hint="2027년 1월 11일 ~ 1월 15일"), F("회신 기한", "date"), F("회신 방법", "text", hint="이메일 (office@example.com)")], [
        _HELLO, ("요청 배경", "{요청 배경}"), "이와 관련하여 아래와 같이 협조를 요청하오니 검토하여 주시기 바랍니다.", ("요청 사항", "- 요청 사항: {요청 사항}"), ("협조 기간", "- 협조 기간: {협조 기간}"),
        ("회신 기한", "- 회신 기한: {회신 기한}"), ("회신 방법", "- 회신 방법: {회신 방법}"), ("담당자", "- 담당자: {담당자}")]),
    _official("off_data", "공문(자료 요청)", "자료 제출 요청", [
        F("요청 목적", "text", multi=True, need=True, hint="당사는 2026년도 회계감사를 준비하고 있습니다."), F("요청 자료", "text", multi=True, need=True, hint="한 줄에 하나씩 입력"),
        F("제출 기한", "date", need=True), F("제출 방법", "text", hint="이메일 또는 우편"), F("자료 이용 범위", "text", hint="회계감사 목적으로만 이용")], [
        _HELLO, ("요청 목적", "{요청 목적}"), "이에 필요한 자료를 아래와 같이 요청하오니 기한까지 제출하여 주시기 바랍니다.", ("요청 자료", "- 요청 자료: {요청 자료}"), ("제출 기한", "- 제출 기한: {제출 기한}"),
        ("제출 방법", "- 제출 방법: {제출 방법}"), ("자료 이용 범위", "- 자료 이용 범위: {자료 이용 범위}"), ("담당자", "- 담당자: {담당자}")]),
    _official("off_meet", "공문(회의 참석 요청)", "회의 참석 요청", [
        F("회의명", "text", need=True, hint="2027년도 상반기 업무 협의회"), F("회의일", "date", need=True), F("시간", "text", need=True, hint="오후 2시 ~ 4시"), F("장소", "text", need=True), F("안건", "text", multi=True, hint="한 줄에 하나씩 입력"),
        F("참석 대상", "text", hint="업무 담당자 2명"), F("회신 기한", "date", label="참석 여부 회신 기한")], [
        _HELLO, "아래와 같이 '{회의명}'{을} 개최하오니 참석하여 주시기 바랍니다.", ("회의일", "- 일시: {회의일 요일 포함} {시간}"), ("장소", "- 장소: {장소}"), ("안건", "- 안건: {안건}"), ("참석 대상", "- 참석 대상: {참석 대상}"),
        ("회신 기한", "참석 여부를 {회신 기한}까지 알려 주시기 바랍니다."), ("담당자", "문의: {담당자}")]),
    _official("off_reply", "공문(회신)", "요청 사항에 대한 회신", [
        F("관련 문서", "text", need=True, hint="한빛물산 제2026-015호, 2026. 12. 10."), F("요청받은 내용", "text", hint="시설 점검 일정 협의"), F("회신 내용", "text", multi=True, need=True), F("향후 일정", "text", multi=True)], [
        _HELLO, "귀사의 공문({관련 문서})과 관련된 내용입니다.", ("요청받은 내용", "귀사에서 요청하신 '{요청받은 내용}'에 대하여 아래와 같이 회신합니다."), ("!요청받은 내용", "귀사에서 요청하신 사항에 대하여 아래와 같이 회신합니다."),
        ("회신 내용", "- 회신 내용: {회신 내용}"), ("향후 일정", "- 향후 일정: {향후 일정}"), ("담당자", "- 담당자: {담당자}")]),
    _official("off_notice", "공문(변경 사항 안내)", "변경 사항 안내", [
        F("변경 항목", "text", need=True, hint="사업장 소재지, 입금 계좌, 업무 담당자"), F("변경 사유", "text", hint="사옥 이전"), F("변경 전", "text", multi=True), F("변경 후", "text", multi=True, need=True), F("적용일", "date", need=True),
        F("요청 사항", "text", multi=True, hint="적용일부터 변경된 주소로 우편물을 보내 주시기 바랍니다.")], [
        _HELLO, ("변경 사유", "당사의 {변경 항목}{이} {변경 사유}에 따라 아래와 같이 변경되어 안내드립니다."), ("!변경 사유", "당사의 {변경 항목}{이} 아래와 같이 변경되어 안내드립니다."), ("변경 전", "- 변경 전: {변경 전}"),
        ("변경 후", "- 변경 후: {변경 후}"), ("적용일", "- 적용일: {적용일}"), ("요청 사항", "{요청 사항}"), ("담당자", "문의: {담당자}")]),
    # ---------- Corporations and shareholders ----------
    dict(id="holders_s", name="주주명부(제출용)", file="주주명부_{회사명}_{기준일}", note="주주별 주식 수와 지분율만 적는 제출용 양식입니다. 본점에 비치할 명부는 '주주명부(비치용)'으로 작성하세요.", fields=[
        F("회사명", default="{회사명}", need=True), F("기준일", "date", default="{오늘}", need=True),
        F("주주", "items", need=True, cols=[("주주명", 165, "중"), ("관계", 85, "중"), ("주식의 종류", 75, "중"), ("주식 수", 90, "주"), ("지분율", 65, "율")]),
        F("발급일", default="{오늘}"), BOSS, F("대표자", default="{대표자}", need=True), STAMP],
        blocks=[("title", "주주명부"), ("docno", "기준일", "기준일: "), ("items", "주주", {"least": 8}), ("gap", 40), ("text", "위와 같이 당사의 주주명부를 확인합니다."), ("sign", "발급일", "회사명", "{대표자 직함}", "대표자")]),
    dict(id="holders", name="주주명부(비치용)", file="주주명부_{회사명}_{기준일}", wide=True, note="상법 제352조에서 정한 기재 사항을 반영한 양식입니다.", fields=[
        F("회사명", default="{회사명}", need=True), F("법인번호", default="{법인번호}"), F("주소", default="{주소}", label="본점 소재지"), F("기준일", "date", default="{오늘}", need=True), F("1주의 금액", "money", hint="5,000"),
        F("주주", "items", need=True, cols=[("성명 또는 명칭", 92, "중"), ("생년월일 또는 등록번호", 88, "중"), ("주소", 172, "글"), ("주식의 종류", 60, "중"), ("주식 수", 66, "주"), ("지분율", 50, "율"), ("주권 번호", 76, "중"),
                                      ("취득일", 74, "중"), ("비고", 62, "글")]),
        F("비고", "text", multi=True), F("발급일", default="{오늘}"), BOSS, F("대표자", default="{대표자}", need=True), STAMP],
        blocks=[("title", "주주명부"), ("table", [[("회사명", "회사명"), ("법인등록번호", "법인번호")], [("본점 소재지", "주소"), ("기준일", "기준일")], [("발행주식 총수", "{합계}주"), ("1주의 금액", "{1주의 금액}원")]]), ("gap", 12),
                ("items", "주주", {"least": 3}), ("note", "비고"), ("gap", 14), ("text", "위와 같이 {기준일} 현재 당사의 주주명부를 작성하여 본점에 비치합니다.", 11.5), ("gap", 10),
                ("sign", "발급일", "회사명", "{대표자 직함}", "대표자")]),
    dict(id="meetcall", name="주주총회 소집통지서", file="{총회 구분}소집통지서_{회의일}", note="주주총회일 2주 전까지 통지서를 보내야 합니다. 자본금 총액이 10억원 미만인 회사는 10일 전까지 보낼 수 있습니다.", fields=[
        F("회사명", default="{회사명}", need=True), F("총회 구분", "choice", default="정기주주총회", hint="정기주주총회,임시주주총회"), F("주주 성명", "name", hint="비워 두면 '주주 여러분께'로 인쇄됩니다."), F("회의일", "date", need=True, label="총회일"),
        F("시간", "text", need=True, hint="오전 10시"), F("장소", "text", need=True), F("회의의 목적사항", "text", multi=True, need=True, hint="한 줄에 하나씩 입력 (제1호 의안: 재무제표 승인의 건)"),
        F("의결권 행사 방법", "text", multi=True, default="직접 참석: 신분증\n대리인 참석: 위임장, 대리인의 신분증 (주주의 인감증명서가 있으면 함께 지참)"), F("통지일", "date", default="{오늘}"), F("문의처", "text", hint="총무팀 (02-000-0000)"), BOSS, F("대표자", default="{대표자}", need=True), STAMP],
        blocks=[("title", "{총회 구분} 소집통지서"), ("choose", "주주 성명", "주주 여러분께"), ("gap", 10), ("para", "상법 제363조와 당사 정관에 따라 {총회 구분}를 아래와 같이 소집하오니 참석하여 주시기 바랍니다."), ("gap", 12),
                ("table", [[("일시", "{회의일 요일 포함} {시간}")], [("장소", "장소")], [("회의의\n목적사항", "회의의 목적사항", 90)], [("의결권\n행사 방법", "의결권 행사 방법", 60)], [("문의처", "문의처")]]), ("to", 560),
                ("sign", "통지일", "회사명", "{대표자 직함}", "대표자")]),
    dict(id="meetmin", name="주주총회 의사록", file="{총회 구분}의사록_{회의일}", note=_ADVICE, fields=[
        F("회사명", default="{회사명}", need=True), F("총회 구분", "choice", default="정기주주총회", hint="정기주주총회,임시주주총회"), F("회의일", "date", need=True, label="총회일"), F("시간", "text", need=True, hint="오전 10시", label="개회 시각"), F("장소", "text", need=True),
        F("발행주식 총수", "text", need=True, hint="10,000주"), F("주주 총수", "text", hint="3명"), F("출석 주식 수", "text", need=True, hint="10,000주"), F("출석 주주 수", "text", need=True, hint="3명"), F("의장", "name", need=True, default="{대표자}"),
        F("의안 및 결의 내용", "text", multi=True, need=True, hint="줄 앞에 #을 입력하면 의안 제목이 됩니다."), F("폐회 시각", "text", need=True, hint="오전 11시"), F("기명날인할 사람", "text", multi=True, need=True, hint="한 줄에 한 명씩 입력 (의장 대표이사 김대표)"), STAMP],
        blocks=[("title", "{총회 구분} 의사록"), ("table", [[("일시", "{회의일 요일 포함} {시간}")], [("장소", "장소")], [("주주 총수", "주주 총수"), ("발행주식 총수", "발행주식 총수")], [("출석 주주 수", "출석 주주 수"), ("출석 주식 수", "출석 주식 수")]]), ("gap", 14),
                ("para", "의장 {의장}{은} 위와 같이 결의에 필요한 주식 수를 가진 주주가 출석하여 총회가 적법하게 성립되었음을 알리고 개회를 선언한 후 다음 의안을 상정하여 심의하였다."), ("gap", 8), ("body", "의안 및 결의 내용"), ("gap", 10),
                ("para", "의장은 이상으로 총회의 목적사항을 모두 심의하였으므로 {폐회 시각}에 폐회를 선언하였다."), ("para", "위 의사의 경과와 결과를 명확히 하기 위하여 이 의사록을 작성하고 의장과 출석한 이사가 아래와 같이 기명날인 또는 서명한다."), ("gap", 14),
                ("text", "{회의일}"), ("text", "{회사명}", 14, True), ("gap", 6), ("signers", "기명날인할 사람")]),
    dict(id="boardmin", name="이사회 의사록", file="이사회의사록_{회의일}", note=_ADVICE, fields=[
        F("회사명", default="{회사명}", need=True), F("회의일", "date", need=True), F("시간", "text", need=True, hint="오전 10시", label="개회 시각"), F("장소", "text", need=True), F("이사 총수", "text", need=True, hint="3명"), F("출석 이사 수", "text", need=True, hint="3명"),
        F("감사 총수", "text", hint="1명"), F("출석 감사 수", "text", hint="1명"), F("의장", "name", need=True, default="{대표자}"), F("의안 및 결의 내용", "text", multi=True, need=True, hint="줄 앞에 #을 입력하면 의안 제목이 됩니다."), F("폐회 시각", "text", need=True, hint="오전 11시"),
        F("기명날인할 사람", "text", multi=True, need=True, hint="한 줄에 한 명씩 입력 (의장 대표이사 김대표)"), STAMP],
        blocks=[("title", "이사회 의사록"), ("table", [[("일시", "{회의일 요일 포함} {시간}")], [("장소", "장소")], [("이사 총수", "이사 총수"), ("출석 이사 수", "출석 이사 수")], [("?감사 총수", "감사 총수"), ("출석 감사 수", "출석 감사 수")]]), ("gap", 14),
                ("para", "의장 {의장}{은} 위와 같이 이사 과반수가 출석하여 이사회가 적법하게 성립되었음을 알리고 개회를 선언한 후 다음 의안을 상정하여 심의하였다."), ("gap", 8), ("body", "의안 및 결의 내용"), ("gap", 10),
                ("para", "의장은 이상으로 의안을 모두 심의하였으므로 {폐회 시각}에 폐회를 선언하였다."), ("if", "출석 감사 수", ("para", "위 의사의 안건, 경과, 결과와 반대하는 이사의 성명 및 이유를 명확히 하기 위하여 이 의사록을 작성하고 출석한 이사와 감사가 아래와 같이 기명날인 또는 서명한다.")),
                ("if", "!출석 감사 수", ("para", "위 의사의 안건, 경과, 결과와 반대하는 이사의 성명 및 이유를 명확히 하기 위하여 이 의사록을 작성하고 출석한 이사가 아래와 같이 기명날인 또는 서명한다.")), ("gap", 14),
                ("text", "{회의일}"), ("text", "{회사명}", 14, True), ("gap", 6), ("signers", "기명날인할 사람")]),
]
# ---------- Fax, cards, cars, leave and vendors ----------
_YES = "표시 안 함,표시"
FORMS += [
    dict(id="fax", name="팩스 표지", file="팩스표지_{수신처}_{발신일}", fields=[
        F("수신처", "company", need=True), F("수신자", "name"), F("수신 팩스번호", "fax", need=True), F("수신 전화번호", "phone"), F("회사명", default="{회사명}", need=True, label="발신처"), F("발신자", "name"), F("팩스", default="{팩스}", label="발신 팩스번호"),
        F("전화", default="{전화}", label="발신 전화번호"), F("발신일", "date", default="{오늘}"), F("매수", "text", need=True, hint="3매", label="매수(표지 포함)"), F("제목", "text", need=True), F("긴급", "choice", default="표시 안 함", hint=_YES), F("검토 요청", "choice", default="표시 안 함", hint=_YES),
        F("회신 요청", "choice", default="표시 안 함", hint=_YES), F("전달 내용", "text", multi=True), F("주소", default="{주소}")],
        blocks=[("title", "FAX"), ("sides", [("수신", [[("수신처", "수신처"), ("수신자", "수신자")], [("팩스번호", "수신 팩스번호"), ("전화번호", "수신 전화번호")]]), ("발신", [[("발신처", "회사명"), ("발신자", "발신자")], [("팩스번호", "팩스"), ("전화번호", "전화")]])]), ("gap", 12),
                ("table", [[("발신일", "발신일"), ("매수\n(표지 포함)", "매수")], [("제목", "제목")], [("구분", "[]긴급|검토 요청|회신 요청")], [("전달 내용", "전달 내용", 270)]]), ("gap", 16),
                ("para", "이 팩스는 위에 적힌 수신자에게 보내는 문서입니다. 잘못 받으신 경우 내용을 복사하거나 다른 사람에게 전달하지 마시고, 위 발신 전화번호로 알려 주신 후 폐기하여 주시기 바랍니다.", 9.5),
                ("gap", 14), ("text", "{회사명}", 13, True), ("text", "{주소}", 9.5)]),
    dict(id="carlog", name="업무용 차량 운행일지", file="차량운행일지_{자동차등록번호}_{사용 기간}", wide=True, calc="car",
         note="주행 전과 주행 후의 계기판 거리를 입력하고 주행거리를 비워 두면 자동으로 계산됩니다. 세무 신고용으로 작성할 때는 국세청 고시의 업무용승용차 운행기록부 서식을 확인하세요.", fields=[
        F("회사명", default="{회사명}"), F("차종", "text", need=True), F("자동차등록번호", "text", need=True, hint="00가 0000"), F("사용 기간", "text", need=True, hint="2026년 12월"), F("작성자", "name"),
        F("운행 내역", "items", need=True, cols=[("사용일", 62, "중"), ("부서", 66, "중"), ("성명", 58, "중"), ("주행 전 계기판(km)", 74, "중"), ("주행 후 계기판(km)", 74, "중"), ("주행거리(km)", 74, "중"), ("출퇴근용(km)", 74, "중"), ("일반 업무용(km)", 86, "중"), ("목적지와 비고", 150, "글")]),
        F("비고", multi=True, hint="주유, 정비, 사고 내용")],
        blocks=[("title", "업무용 차량 운행일지"), ("approval", ["담당", "검토", "승인"]), ("table", [[("회사명", "회사명"), ("사용 기간", "사용 기간"), ("작성자", "작성자")], [("차종", "차종"), ("자동차\n등록번호", "자동차등록번호")]]), ("gap", 10),
                ("items", "운행 내역", {"least": 11, "total": False, "left": True, "over": ("업무용 사용거리", 6, 7)}), ("table", [[("총 주행거리", "총 주행거리"), ("업무용\n사용거리", "업무용 사용거리"), ("업무 사용 비율", "업무 사용 비율")]]), ("note", "비고")]),
    dict(id="cardlog", name="법인카드 사용내역서", file="법인카드사용내역서_{성명}_{사용 기간}", fields=[
        *WHO, F("카드 번호", "text", hint="끝 네 자리만 입력 (0000)", label="카드 번호(끝 4자리)"), F("사용 기간", "text", need=True, hint="2026년 12월 1일 ~ 12월 31일"), TODAY,
        F("사용 내역", "items", need=True, cols=[("사용일", 62, "중"), ("사용처", 100, "중"), ("사용 목적", 160, "글"), ("계정과목", 70, "중"), ("금액", 84, "금")]), F("비고", multi=True, hint="영수증 분실, 개인 사용분"), STAMP],
        blocks=[("title", "법인카드 사용내역서"), ("approval", ["담당", "검토", "승인"]), ("table", [[("성명", "성명"), ("소속", "소속")], [("직위", "직위"), ("카드 번호\n(끝 4자리)", "카드 번호")], [("사용 기간", "사용 기간"), ("작성일", "작성일")], [("합계", "일금 {합계한글}원정 ({합계}원)")]]),
                ("gap", 12), ("items", "사용 내역", {"least": 12}), ("note", "비고"), ("gap", 24), ("text", "위와 같이 법인카드를 사용하였으며 영수증을 첨부합니다."), ("me", "작성일", "사용자", "성명")]),
    dict(id="vendor", name="업체 등록 신청서", file="업체등록신청서_{회사명}", fields=[
        F("회사명", default="{회사명}", need=True, label="업체명"), F("대표자", default="{대표자}"), F("사업자번호", default="{사업자번호}", need=True), F("법인번호", default="{법인번호}"), F("업태", "text"), F("종목", "text"), F("설립일", "date"), F("직원 수", "text", hint="12명"),
        F("주소", default="{주소}"), F("전화", default="{전화}"), F("팩스", default="{팩스}"), F("이메일", default="{이메일}"), F("홈페이지", "text"), F("담당자 성명", "name"), F("담당자 직위", "title"), F("담당자 연락처", "phone"), F("계좌", "bank", default="{계좌}", label="결제 계좌"),
        F("공급 품목", "text", multi=True, need=True), F("주요 거래처", "items", cols=[("거래처", 150, "중"), ("거래 품목", 180, "중"), ("거래 기간", 140, "중")]), F("첨부 서류", "text", multi=True, default="사업자등록증 사본 1부, 통장 사본 1부, 회사 소개서 1부"), F("신청일", default="{오늘}"),
        F("받는 곳", "company", need=True), BOSS, STAMP],
        blocks=[("title", "업체 등록 신청서"), ("sides", [("업체", [[("업체명", "회사명"), ("대표자", "대표자")], [("사업자번호", "사업자번호"), ("법인번호", "법인번호")], [("업태", "업태"), ("종목", "종목")], [("설립일", "설립일"), ("직원 수", "직원 수")], [("주소", "주소")],
                [("전화", "전화"), ("팩스", "팩스")], [("이메일", "이메일"), ("홈페이지", "홈페이지")]]), ("담당자", [[("성명", "담당자 성명"), ("직위", "{담당자 직위}")], [("연락처", "담당자 연락처")]]), ("거래", [[("결제 계좌", "계좌")], [("공급 품목", "공급 품목", 40)], [("첨부 서류", "첨부 서류")]])]),
                ("head", "주요 거래처"), ("items", "주요 거래처", {"least": 3, "total": False}), ("gap", 18), ("text", "위와 같이 거래처 등록을 신청합니다."), ("sign", "신청일", "회사명", "{대표자 직함}", "대표자"), ("gap", 10), ("honor", "받는 곳")]),
    dict(id="remote", name="재택근무 신청서", file="{성명}_재택근무신청서", fields=[
        *WHO, F("시작일", "date", need=True), F("종료일", "date", need=True), F("근무 요일", "text", hint="매주 화요일, 목요일"), F("근무 시간", "text", default="09시 00분 ~ 18시 00분"), F("근무 장소", "text", need=True, hint="자택 (서울시 중구 세종대로 1)"), F("연락처"),
        F("신청 사유", "text", multi=True), F("업무 계획", "text", multi=True, need=True), F("사용 장비", "text", hint="회사 노트북 1대, VPN"), TODAY, TO, STAMP],
        blocks=[("title", "재택근무 신청서"), ("approval", ["담당", "검토", "승인"]), ("table", [[("성명", "성명"), ("소속", "소속")], [("직위", "직위"), ("연락처", "연락처")], [("재택근무 기간", "{시작일} ~ {종료일}")], [("근무 요일", "근무 요일"), ("근무 시간", "근무 시간")],
                [("근무 장소", "근무 장소")], [("사용 장비", "사용 장비")], [("신청 사유", "신청 사유", 60)], [("업무 계획", "업무 계획", 100)]]), ("gap", 16),
                ("body", "1. 근무 시간에는 업무에 전념하고 회사의 연락에 바로 응답하겠습니다.\n2. 가족을 포함한 다른 사람이 업무 자료를 볼 수 없도록 관리하고, 업무 자료는 회사가 지정한 곳에만 저장하겠습니다.\n3. 업무에 필요하여 회사가 요청하는 경우 사무실로 출근하겠습니다."),
                ("gap", 24), ("text", "위와 같이 재택근무를 신청합니다."), ("gap", 18), ("me", "작성일", "신청인", "성명"), ("gap", 16), ("text", "{회사명} 귀중", 14)]),
    dict(id="leaveplan", name="연차 사용 계획서", file="{성명}_연차사용계획서", calc="leaves", note="발생 일수와 사용 일수를 입력하면 남은 일수가 자동으로 계산됩니다.", fields=[
        *WHO, F("입사일", "join"), F("연차 사용 기간", "text", need=True, hint="2026년 1월 1일 ~ 12월 31일"), F("발생 일수", "text", need=True, hint="15일", label="발생 연차"), F("사용 일수", "text", hint="6일", label="사용한 연차"),
        F("사용 계획", "items", need=True, cols=[("시작일", 120, "중"), ("종료일", 120, "중"), ("사용 일수", 70, "중"), ("비고", 160, "글")]), F("업무 대행자", "name"), F("작성일", default="{오늘}"), TO, STAMP],
        blocks=[("title", "연차 사용 계획서"), ("approval", ["담당", "검토", "승인"]), ("table", [[("성명", "성명"), ("소속", "소속")], [("직위", "직위"), ("입사일", "입사일")], [("연차 사용 기간", "연차 사용 기간")], [("발생 연차", "발생 일수"), ("사용한 연차", "사용 일수")], [("남은 연차", "남은 일수"), ("업무 대행자", "업무 대행자")]]),
                ("head", "사용 계획"), ("items", "사용 계획", {"least": 8, "total": False}), ("table", [[("사용 계획 합계", "계획 일수")]]), ("gap", 34), ("text", "위와 같이 연차 유급휴가 사용 계획을 제출합니다."), ("gap", 20), ("me", "작성일", "작성자", "성명"), ("gap", 20), ("text", "{회사명} 귀중", 14)]),
]

# ---------- Courts, police, labor office ----------
_COURT = "참고용 양식입니다. 제출하기 전에 대한민국 법원 전자소송포털에서 최신 양식을 확인하고, 중요한 내용은 전문가의 검토를 받으세요."
_POLICE = "참고용 양식입니다. 경찰서나 경찰 민원 누리집에 있는 양식을 사용해도 됩니다. 다른 사람이 처벌받게 하려고 허위 사실을 신고하면 무고죄로 처벌받을 수 있습니다."


def _party_in(k, more=()):
    """Fields of one party of a lawsuit."""
    return [F(k, "name", need=True), F(f"{k} 생년월일", "birth", hint="개인일 때 입력"), F(f"{k} 대표자", "text", hint="회사일 때 직함과 이름 입력 (대표이사 김대표)"), F(f"{k} 주소", need=True), F(f"{k} 연락처"), *more]


def _party_of(k, *more):
    return ("who", k, k, [("생년월일", f"{k} 생년월일"), ("대표자", f"{k} 대표자"), ("주소", f"{k} 주소"), ("연락처", f"{k} 연락처"), *more])


def _case(a="원고", b="피고"):
    """Heading of papers filed in a lawsuit already under way."""
    return [("who", "사건", "{사건번호} {사건명}", (), False), ("who", a, a, (), False), ("who", b, b, (), False)]


_CASE = [F("사건번호", "text", need=True, hint="2026가소12345"), F("사건명", "text", need=True, hint="대여금"), F("원고", "name", need=True), F("피고", "name", need=True)]
_SIDE = F("제출하는 사람", "choice", default="원고", hint="원고,피고", label="제출 당사자")
_FILED = F("법원", "text", need=True, hint="서울중앙지방법원 민사12단독", label="제출 법원")
_PROOF = [F("입증방법", "text", multi=True, hint="한 줄에 하나씩 입력 (갑 제1호증 차용증)"), F("첨부서류", "text", multi=True, default="위 입증방법 각 1통")]
_FILE_IT = [("if", "제출하는 사람=원고", ("me", "작성일", "원고", "원고")), ("if", "제출하는 사람=피고", ("me", "작성일", "피고", "피고")), ("gap", 22), ("text", "{법원} 귀중", 14)]


def _suspect(k, plural="피고소인"):
    """Complaint or accusation handed in to the police. k is the person who writes it."""
    word, short = k[:-1], k[:2]
    return dict(id="accuse" if short == "고소" else "charge", name=f"{short}장", file=f"{short}장_{{{k}}}", note=_POLICE, numbered=True, fields=[
        F(k, "name", need=True, label=f"{k} 성명"), F(f"{k} 생년월일", "birth"), F(f"{k} 주소"), F(f"{k} 연락처"), F(f"{k} 이메일"), F(plural, "name", need=True, label=f"{plural} 성명", hint="모르면 '성명불상'으로 입력"), F(f"{plural} 연락처"), F(f"{plural} 주소", hint="모르면 비워 두기"),
        F(f"{plural} 특징", "text", hint="계좌번호, SNS 계정, 인상착의", label=f"{plural} 기타 정보"), F(f"{short}취지", "text", multi=True, need=True), F("범죄사실", "text", multi=True, need=True), F(f"{short}이유", "text", multi=True),
        F("증거자료", "text", multi=True, hint="한 줄에 하나씩 입력 (이체 확인증 1부)"), F("같은 내용 신고", "choice", default="없음", hint="없음,있음", label=f"중복 {short} 여부"), F("형사사건", "choice", default="없음", hint="없음,있음", label="관련 형사사건"),
        F("민사소송", "choice", default="없음", hint="없음,있음", label="관련 민사소송"), F("관련 사건 내용", "text", hint="관련 사건이 있을 때 기관과 사건번호 입력"), TODAY, F("경찰서", "text", need=True, hint="서울중부경찰서", label="제출 기관"), STAMP],
        blocks=[("title", f"{short}장"), ("sides", [(k, [[("성명", k), ("생년월일", f"{k} 생년월일")], [("주소", f"{k} 주소")], [("연락처", f"{k} 연락처"), ("이메일", f"{{{k} 이메일}}")]]),
                (plural, [[("성명", plural), ("연락처", f"{plural} 연락처")], [("주소", f"{plural} 주소")], [("기타 정보", f"{{{plural} 특징}}")]])]),
                ("section", f"{short}취지", 60), ("section", "범죄사실", 240), ("section", f"{short}이유", 120), ("section", "증거자료", 80), ("gap", 16),
                ("table", [[(f"중복 {short} 여부", "[]같은 내용 신고"), ("관련 형사사건", "[]형사사건")], [("관련 민사소송", "[]민사소송"), ("관련 사건 내용", "관련 사건 내용")]]), ("gap", 22),
                ("para", f"{k}은 이 {short}장에 적은 내용이 사실과 다름이 없으며, 허위의 사실을 신고한 경우 형법 제156조에 따라 무고죄로 처벌받을 수 있음을 알고 있습니다."), ("gap", 18), ("me", "작성일", k, k), ("gap", 18), ("text", "{경찰서} 귀중", 14)])


FORMS += [
    dict(id="suit", name="소장(민사)", file="소장_{원고}_{사건명}", court=True, calc="suit", note=_COURT + " 소송목적의 값을 입력하면 인지액이 자동으로 계산됩니다.", fields=[
        F("사건명", "text", need=True, hint="대여금"), F("소송목적의 값", "money", hint="이자를 뺀 청구 원금"), F("인지액", "money", hint="비워 두면 자동 계산"), F("송달료", "money"), *_party_in("원고", [F("원고 이메일")]), *_party_in("피고"),
        F("청구취지", "text", multi=True, need=True), F("청구원인", "text", multi=True, need=True), *_PROOF, TODAY, _FILED, STAMP],
        blocks=[("title", "소장"), _party_of("원고", ("이메일", "원고 이메일")), _party_of("피고"), ("text", "{사건명} 청구의 소", 14, True), ("table", [[("?소송목적의 값", "{소송목적의 값}원"), ("인지액", "{인지액}원"), ("송달료", "{송달료}원")]]),
                ("part", "청구취지", "청구취지"), ("part", "청구원인", "청구원인"), ("part", "입증방법", "입증방법", True), ("part", "첨부서류", "첨부서류", True), ("gap", 30), ("me", "작성일", "원고", "{원고} {원고 대표자}"), ("gap", 22), ("text", "{법원} 귀중", 14)]),
    dict(id="answer", name="답변서(민사)", file="답변서_{사건번호}", court=True, note=_COURT, fields=[
        *_CASE, F("피고 주소"), F("피고 연락처"), F("청구취지에 대한 답변", "text", multi=True, need=True, default="1. 원고의 청구를 기각한다.\n2. 소송비용은 원고가 부담한다.\n라는 판결을 구합니다."), F("청구원인에 대한 답변", "text", multi=True, need=True),
        F("입증방법", "text", multi=True, hint="한 줄에 하나씩 입력 (을 제1호증 이체 확인증)"), F("첨부서류", "text", multi=True, default="위 입증방법 각 1통"), TODAY, _FILED, STAMP],
        blocks=[("title", "답변서"), *_case()[:2], ("who", "피고", "피고", [("주소", "피고 주소"), ("연락처", "피고 연락처")], False), ("gap", 8), ("para", "위 사건에 관하여 피고는 다음과 같이 답변합니다.", 12),
                ("part", "청구취지에 대한 답변", "청구취지에 대한 답변"), ("part", "청구원인에 대한 답변", "청구원인에 대한 답변"), ("part", "입증방법", "입증방법", True), ("part", "첨부서류", "첨부서류", True), ("gap", 30), ("me", "작성일", "피고", "피고"), ("gap", 22), ("text", "{법원} 귀중", 14)]),
    dict(id="pleading", name="준비서면", file="준비서면_{사건번호}", court=True, note=_COURT, fields=[
        *_CASE, _SIDE, F("내용", "text", multi=True, need=True, hint="줄 앞에 #을 입력하면 소제목이 됩니다."), F("입증방법", "text", multi=True, hint="한 줄에 하나씩 입력 (갑 제4호증 문자 메시지)"), F("첨부서류", "text", multi=True, default="위 입증방법 각 1통"), TODAY, _FILED, STAMP],
        blocks=[("title", "준비서면"), *_case(), ("gap", 8), ("para", "위 사건에 관하여 {제출하는 사람}{은} 다음과 같이 준비서면을 제출합니다.", 12), ("gap", 8), ("prose", "내용"), ("part", "입증방법", "입증방법", True), ("part", "첨부서류", "첨부서류", True), ("gap", 30), *_FILE_IT]),
    dict(id="evidence", name="증거설명서(증거 목록)", file="증거설명서_{사건번호}", court=True, note=_COURT, fields=[
        *_CASE, _SIDE, F("증거", "items", need=True, cols=[("호증", 62, "중"), ("서증의 제목", 98, "중"), ("작성일", 66, "중"), ("작성자", 62, "중"), ("증명하려는 사실", 158, "글"), ("비고", 44, "중")]), TODAY, _FILED, STAMP],
        blocks=[("title", "증거설명서"), *_case(), ("gap", 8), ("para", "위 사건에 관하여 {제출하는 사람}{은} 다음과 같이 증거를 설명합니다.", 12), ("gap", 12), ("items", "증거", {"least": 5, "total": False, "left": True}), ("gap", 30), *_FILE_IT]),
    dict(id="payorder", name="지급명령 신청서", file="지급명령신청서_{채무자}", court=True, calc="order", note=_COURT + " 청구 금액을 입력하면 인지액이 자동으로 계산됩니다.", fields=[
        F("사건명", "text", need=True, hint="대여금"), *_party_in("채권자", [F("채권자 이메일")]), *_party_in("채무자"), F("청구 금액", "money", need=True, hint="이자를 뺀 원금"), F("인지액", "money", hint="비워 두면 자동 계산"), F("송달료", "money"),
        F("신청취지", "text", multi=True, need=True, default="채무자는 채권자에게 아래 청구금액과 독촉절차비용을 지급하라는 명령을 구합니다.\n1. 금 {청구 금액}원\n2. 위 금액에 대하여 이 사건 지급명령 정본이 송달된 다음 날부터 다 갚는 날까지 연 12%의 비율로 계산한 지연손해금"),
        F("신청원인", "text", multi=True, need=True), F("첨부서류", "text", multi=True, hint="한 줄에 하나씩 입력 (차용증 사본 1통)"), TODAY, F("법원", "text", need=True, hint="채무자의 주소지를 관할하는 법원", label="제출 법원"), STAMP],
        blocks=[("title", "지급명령 신청서"), _party_of("채권자", ("이메일", "채권자 이메일")), _party_of("채무자"), ("text", "{사건명} 독촉사건", 14, True),
                ("table", [[("청구 금액", "일금 {청구 금액한글}원정 ({청구 금액}원)")], [("독촉절차비용", "{독촉절차비용}원"), ("인지액", "{인지액}원"), ("송달료", "{송달료}원")]]),
                ("part", "신청취지", "신청취지"), ("part", "신청원인", "신청원인"), ("part", "첨부서류", "첨부서류", True), ("gap", 30), ("me", "작성일", "채권자", "{채권자} {채권자 대표자}"), ("gap", 22), ("text", "{법원} 귀중", 14)]),
    _suspect("고소인"),
    _suspect("고발인", "피고발인"),
    dict(id="wage", name="진정서(임금체불)", file="임금체불진정서_{진정인}", note="참고용 양식입니다. 고용노동부 노동포털에서 온라인으로 접수하거나 근무한 사업장을 관할하는 지방고용노동관서에 제출하세요.", fields=[
        F("진정인", "name", need=True, label="진정인 성명"), F("진정인 생년월일", "birth"), F("진정인 주소"), F("진정인 연락처", need=True), F("진정인 이메일"), F("사업장명", "company", need=True), F("대표자 성명", "name", need=True), F("사업장 연락처", "phone"), F("사업장 주소", need=True, hint="실제로 근무한 곳의 주소"),
        F("근로자 수", "text", hint="약 10명"), F("입사일", "join", need=True), F("퇴사일", "date", hint="재직 중이면 비워 두기"), F("퇴직 여부", "choice", default="퇴직", hint="퇴직,재직 중"), F("근로계약 방법", "choice", default="서면", hint="서면,구두"), F("업무 내용", "text"), F("임금 지급일", "text", hint="매월 10일"),
        F("체불 내역", "items", need=True, cols=[("구분", 90, "중"), ("발생 기간", 140, "중"), ("내용", 150, "글"), ("체불 금액", 95, "금")]), F("진정 내용", "text", multi=True, need=True), F("첨부 서류", "text", multi=True), TODAY, F("관할 관서", "text", need=True, hint="서울지방고용노동청", label="제출 기관"), STAMP],
        blocks=[("title", "진정서"), ("sides", [("진정인", [[("성명", "진정인"), ("생년월일", "진정인 생년월일")], [("주소", "진정인 주소")], [("연락처", "진정인 연락처"), ("이메일", "{진정인 이메일}")]]),
                ("피진정인", [[("사업장명", "사업장명"), ("대표자 성명", "대표자 성명")], [("사업장 주소", "사업장 주소")], [("사업장 연락처", "사업장 연락처"), ("근로자 수", "근로자 수")]]),
                ("근로 내용", [[("근무 기간", "{입사일} ~ {퇴사일} {근무기간}")], [("퇴직 여부", "[]퇴직 여부"), ("근로계약 방법", "[]근로계약 방법")], [("업무 내용", "업무 내용"), ("임금 지급일", "임금 지급일")]])]),
                ("head", "체불 내역"), ("items", "체불 내역", {"least": 4}), ("section", "진정 내용", 130), ("gap", 10), ("table", [[("?첨부 서류", "첨부 서류")]]), ("gap", 20), ("text", "위 내용을 조사하여 체불된 임금을 받을 수 있도록 조치하여 주시기 바랍니다.", 11.5),
                ("gap", 10), ("me", "작성일", "진정인", "진정인"), ("gap", 12), ("text", "{관할 관서} 귀중", 14)]),
    dict(id="petition", name="진정서(일반)", file="진정서_{진정인}", note=_ADVICE.replace("서명하기", "제출하기"), fields=[
        F("제목", "text", need=True), F("진정인", "name", need=True, label="진정인 성명"), F("진정인 생년월일", "birth"), F("진정인 주소"), F("진정인 연락처"), F("피진정인", "company", hint="상대방의 이름이나 상호"), F("피진정인 주소"), F("피진정인 연락처"), F("진정 취지", "text", multi=True, need=True),
        F("진정 내용", "text", multi=True, need=True), F("첨부 서류", "text", multi=True), TODAY, F("받는 곳", "company", need=True, label="제출 기관", hint="한빛구청"), STAMP],
        blocks=[("title", "진정서"), ("sides", [("진정인", [[("성명", "진정인"), ("생년월일", "진정인 생년월일")], [("주소", "진정인 주소")], [("연락처", "진정인 연락처")]]), ("피진정인", [[("성명 또는 상호", "피진정인"), ("연락처", "피진정인 연락처")], [("주소", "피진정인 주소")]])]), ("gap", 12),
                ("table", [[("제목", "제목")]]), ("section", "진정 취지", 70), ("section", "진정 내용", 150), ("section", "첨부 서류", 50), ("gap", 30), ("text", "위와 같은 사유로 진정하오니 필요한 조치를 하여 주시기 바랍니다."), ("gap", 18), ("me", "작성일", "진정인", "진정인"), ("gap", 18), ("honor", "받는 곳")]),
    dict(id="plea", name="탄원서", file="탄원서_{탄원인}", note=_ADVICE.replace("서명하기", "제출하기"), fields=[
        F("사건번호", "text", hint="2026고단1234"), F("사건명", "text", hint="업무상과실치상"), F("피탄원인", "name", need=True), F("탄원인", "name", need=True, label="탄원인 성명"), F("탄원인 생년월일", "birth"), F("탄원인 주소"), F("탄원인 연락처"), F("관계", "text", hint="직장 동료", label="피탄원인과의 관계"),
        F("탄원 취지", "text", multi=True, need=True), F("탄원 이유", "text", multi=True, need=True), F("첨부 서류", "text", multi=True), TODAY, F("받는 곳", "text", need=True, hint="서울중앙지방법원 형사12단독 재판장님 귀하", label="제출처"), STAMP],
        blocks=[("title", "탄원서"), ("table", [[("사건번호", "사건번호"), ("사건명", "사건명")], [("피탄원인", "피탄원인"), ("피탄원인과의 관계", "관계")]]), ("gap", 10), ("sides", [("탄원인", [[("성명", "탄원인"), ("생년월일", "탄원인 생년월일")], [("주소", "탄원인 주소")], [("연락처", "탄원인 연락처")]])]),
                ("section", "탄원 취지", 70), ("section", "탄원 이유", 180), ("section", "첨부 서류", 40), ("gap", 30), ("me", "작성일", "탄원인", "탄원인"), ("gap", 20), ("text", "{받는 곳}", 14)]),
    dict(id="settle", name="형사 합의서", file="형사합의서_{피해자}", note="참고용 양식입니다. 합의금을 받기 전에 처벌불원 의사를 적으면 철회하기 어려울 수 있으니 전문가의 검토를 받으세요.", fields=[
        F("사건번호", "text"), F("죄명", "text", need=True, hint="폭행"), F("피해자", "name", need=True, label="피해자 성명"), F("피해자 생년월일", "birth"), F("피해자 주소"), F("피해자 연락처"), F("가해자", "name", need=True, label="가해자 성명"), F("가해자 생년월일", "birth"), F("가해자 주소"), F("가해자 연락처"),
        F("사건 개요", "text", multi=True, need=True), F("합의금", "money", need=True), F("지급 방법", "text", need=True, multi=True, hint="합의서 작성일에 피해자 계좌로 전액 입금"), F("입금 계좌", "bank"), F("처벌 의사", "choice", default="처벌을 원하지 않음", hint="처벌을 원하지 않음,기재하지 않음", label="처벌불원 의사"),
        F("민사 청구", "choice", default="추가로 청구하지 않음", hint="추가로 청구하지 않음,기재하지 않음", label="민사상 추가 청구"), F("특약 사항", "text", multi=True), F("합의일", "date", default="{오늘}"), STAMP],
        blocks=[("title", "합의서"), ("table", [[("사건번호", "사건번호"), ("죄명", "죄명")]]), ("gap", 10), ("sides", [(k, [[("성명", k), ("생년월일", f"{k} 생년월일")], [("주소", f"{k} 주소")], [("연락처", f"{k} 연락처")]]) for k in ("피해자", "가해자")]), ("gap", 12),
                ("para", "피해자와 가해자는 위 사건에 관하여 다음과 같이 합의한다."), ("gap", 4), ("articles", [
                    ("사건의 개요", ["{사건 개요}"]), ("합의금", ["가해자는 피해자에게 합의금으로 일금 {합의금한글}원정({합의금}원)을 다음과 같이 지급한다.\n{지급 방법}", ("입금 계좌", "입금 계좌: {입금 계좌}")]),
                    ("처벌 의사", ["피해자는 합의금을 모두 받은 때부터 가해자의 처벌을 원하지 아니한다."], "처벌 의사=처벌을 원하지 않음"),
                    ("민사상 청구", ["피해자는 합의금을 모두 받은 후에는 이 사건에 관하여 가해자에게 민사상 손해배상을 추가로 청구하지 아니한다. 다만 합의할 당시 예상할 수 없었던 손해는 그러하지 아니하다."], "민사 청구=추가로 청구하지 않음"),
                    ("특약 사항", ["{특약 사항}"], "특약 사항")], ""), ("gap", 12), ("para", "위 합의를 증명하기 위하여 합의서 2부를 작성하고, 피해자와 가해자가 서명 또는 날인한 후 각각 1부씩 보관한다."), ("gap", 6), ("text", "{합의일}", 12), ("gap", 8), ("both", [("피해자", [("성명", "피해자")]), ("가해자", [("성명", "가해자")])])]),
    dict(id="nopunish", name="처벌불원서", file="처벌불원서_{피해자}", note="참고용 양식입니다. 처벌불원 의사를 밝힌 후에는 번복하기 어려우니 합의한 내용이 이행되었는지 먼저 확인하세요.", fields=[
        F("사건번호", "text", hint="2026형제1234호"), F("죄명", "text", need=True, hint="폭행"), F("피의자", "name", need=True, label="피의자(피고인) 성명"), F("피해자", "name", need=True, label="피해자 성명"), F("피해자 생년월일", "birth"), F("피해자 주소"), F("피해자 연락처"),
        F("처벌불원 이유", "text", multi=True, need=True, default="피해자는 피의자(피고인)와 원만히 합의하였으며, 피의자(피고인)가 잘못을 뉘우치고 있습니다."), F("첨부 서류", "text", multi=True, default="피해자 신분증 사본 1부"), TODAY, F("받는 곳", "text", need=True, hint="서울중부경찰서", label="제출 기관"), STAMP],
        blocks=[("title", "처벌불원서"), ("sides", [("사건", [[("사건번호", "사건번호"), ("죄명", "죄명")], [("피의자\n(피고인)", "{피의자}")]]), ("피해자", [[("성명", "피해자"), ("생년월일", "피해자 생년월일")], [("주소", "피해자 주소")], [("연락처", "피해자 연락처")]])]), ("gap", 10),
                ("table", [[("처벌불원 이유", "처벌불원 이유", 110)], [("첨부 서류", "첨부 서류")]]), ("gap", 40), ("para", "본인은 위 사건의 피해자로서 피의자(피고인)의 처벌을 원하지 않습니다. 본인은 자유로운 의사로 이 서류를 작성하였으며, 제출한 후에는 처벌불원 의사를 번복하기 어려울 수 있음을 알고 있습니다.", 12), ("to", 560),
                ("me", "작성일", "피해자", "피해자"), ("gap", 20), ("text", "{받는 곳} 귀중", 14)]),
    dict(id="assign", name="채권 양도 통지서", file="채권양도통지서_{채무자}", numbered=True, note="채권을 넘기는 사람(양도인)이 채무자에게 보내는 문서입니다. 다른 채권자에게도 양도 사실을 주장하려면 내용증명처럼 확정일자가 있는 증서로 보내세요.", fields=[
        F("채무자", "company", need=True, label="채무자(수신인)"), F("채무자 주소", need=True), F("양도인", "company", need=True, label="양도인(발신인)"), F("양도인 주소", need=True), F("양도인 연락처"), F("양도인 대표자", "text", hint="회사일 때 직함과 이름 입력 (대표이사 김대표)"), F("양수인", "company", need=True), F("양수인 주소", need=True), F("양수인 연락처"),
        F("채권의 종류", "text", need=True, hint="물품 대금 채권"), F("채권 금액", "money", need=True), F("채권 발생일", "date"), F("변제 기일", "date"), F("채권의 내용", "text", multi=True, need=True), F("양도일", "date", need=True), F("입금 계좌", "bank", label="양수인 계좌"), F("붙임", "text", multi=True), F("발신일", "date", default="{오늘}"), STAMP],
        blocks=[("title", "채권 양도 통지서"), ("sides", [("채무자\n(수신인)", [[("성명 또는 상호", "채무자")], [("주소", "채무자 주소")]]), ("양도인\n(발신인)", [[("성명 또는 상호", "양도인"), ("연락처", "양도인 연락처")], [("주소", "양도인 주소")]]), ("양수인", [[("성명 또는 상호", "양수인"), ("연락처", "양수인 연락처")], [("주소", "양수인 주소")]])]),
                ("head", "양도한 채권"), ("table", [[("채권의 종류", "채권의 종류")], [("채권 금액", "일금 {채권 금액한글}원정 ({채권 금액}원)")], [("채권 발생일", "채권 발생일"), ("변제 기일", "변제 기일")], [("채권의 내용", "채권의 내용", 56)], [("양도일", "양도일")], [("?양수인 계좌", "입금 계좌")]]), ("gap", 18),
                ("para", "양도인은 채무자에 대하여 가지는 위 채권을 {양도일} 양수인에게 양도하였으므로 민법 제450조에 따라 이를 통지합니다. 채무자는 이 통지를 받은 후 위 채권의 원금과 이자를 양수인에게 지급하여 주시기 바랍니다."), ("attach", "붙임"), ("gap", 30), ("me", "발신일", "양도인", "{양도인} {양도인 대표자}")]),
]

# ---------- Churches ----------
_CHURCH = F("교회명", "company", default="{회사명}", need=True)
_PASTOR = [_CHURCH, F("대표자 직함", "text", default="담임목사"), F("대표자", default="{대표자}", need=True, label="담임목사"), STAMP]
_BAPTISM = "세례,입교,유아세례,세례받지 않음"


def _church(id, name, title, fields, rows, *say):
    """Certificate issued by a church."""
    return dict(id=id, name=name, file="{성명}_" + name.replace(" ", ""), fields=[F("문서번호", "text", hint="2026-001"), F("성명", need=True), F("생년월일"), *fields, F("발급일", default="{오늘}"), *_PASTOR],
                blocks=[("title", title), ("docno", "문서번호"), ("open",), ("table", [[("성명", "성명"), ("생년월일", "생년월일")], *rows]), ("gap", 60), *say, ("to", 560), ("sign", "발급일", "교회명", "{대표자 직함}", "대표자"), ("close", 700)])


FORMS += [
    dict(id="worship", name="예배 순서지(주보 안쪽 면)", file="{교회명}_주보_{예배일}", wide=True, note="A4 가로로 인쇄하는 양식입니다. 가운데를 접으면 A5 크기 주보의 안쪽 면이 됩니다.", fields=[
        _CHURCH, F("예배명", "text", default="주일예배", need=True), F("예배일", "date", need=True, default="{오늘}"), F("시간", "text", hint="오전 11시"), F("권호", "text", hint="제12권 52호"), F("인도", "text", hint="김대표 목사", label="인도자"),
        F("예배 순서", "items", need=True, cols=[("순서", 120, "글"), ("내용", 180, "중"), ("담당", 100, "중")], rows=[["예배의 부름", "", "인도자"], ["* 찬송", "", "다같이"], ["* 신앙고백", "사도신경", "다같이"], ["대표기도", "", ""], ["성경 봉독", "", ""], ["찬양", "", "찬양대"], ["설교", "", ""], ["봉헌", "", "다같이"], ["* 찬송", "", "다같이"], ["* 축도", "", ""]]),
        F("순서 안내", "text", default="* 표시가 있는 순서에서는 모두 일어섭니다."), F("교회 소식", "text", multi=True, hint="한 줄에 하나씩 입력"), F("섬기는 사람들", "items", cols=[("맡은 일", 90, "중"), ("이번 주", 130, "중"), ("다음 주", 130, "중")]),
        F("모임 안내", "items", cols=[("모임", 110, "중"), ("시간", 140, "중"), ("장소", 100, "중")]), F("헌금 계좌", "bank")],
        blocks=[("worship",)]),
    _church("member", "교인 증명서", "교인증명서", [F("주소"), F("직분", "text", hint="집사"), F("등록일", "date", need=True), F("소속", "text", hint="3교구 12구역"), F("제출처", "text"), F("용도", "text")],
            [[("주소", "주소")], [("직분", "직분"), ("소속", "소속")], [("등록일", "등록일")], [("?제출처", "제출처"), ("용도", "용도")]], ("text", "위 사람이 {등록일}부터 {발급일} 현재까지\n본 교회의 교인임을 증명합니다.")),
    _church("baptism", "세례 증명서", "세례증명서", [F("세례 구분", "choice", default="세례", hint="세례,입교,유아세례"), F("세례일", "date", need=True), F("집례자", "name", need=True), F("세례 장소", "text", hint="본 교회 본당"), F("제출처", "text"), F("용도", "text")],
            [[("세례 구분", "[]세례 구분")], [("세례일", "세례일"), ("집례자", "집례자")], [("세례 장소", "세례 장소")], [("?제출처", "제출처"), ("용도", "용도")]], ("if", "세례 구분=입교", ("text", "위 사람이 {세례일}에 입교하였음을 증명합니다.")),
            *(("if", f"세례 구분={x}", ("text", "위 사람이 성부와 성자와 성령의 이름으로\n{세례 구분}{을} 받았음을 증명합니다.")) for x in ("세례", "유아세례"))),
    _church("transfer", "이명 증서", "이명증서", [F("주소"), F("직분", "text", hint="집사"), F("세례 구분", "choice", default="세례", hint=_BAPTISM), F("세례일", "date"), F("등록일", "date"), F("함께 옮기는 가족", "text", multi=True, hint="김하나(배우자), 홍다온(자녀)"), F("이명 사유", "text", hint="이사"), F("옮길 교회", "company", need=True)],
            [[("주소", "주소")], [("직분", "직분"), ("등록일", "등록일")], [("세례 구분", "[]세례 구분")], [("세례일", "세례일"), ("이명 사유", "이명 사유")], [("함께 옮기는 가족", "함께 옮기는 가족")], [("옮길 교회", "옮길 교회")]], ("text", "위 사람은 본 교회의 교인으로서\n{옮길 교회}{으로} 이명함을 증명하며, 귀 교회의 교인으로\n받아 주시기 바랍니다.")),
    dict(id="newcomer", name="새가족 등록 카드", file="새가족등록카드_{성명}", note="종교에 관한 정보는 민감정보이므로 다른 개인정보와 구분하여 동의를 받아야 합니다.", fields=[
        _CHURCH, F("성명", need=True), F("성별", "choice", hint=" ,남,여"), F("생년월일"), F("연락처"), F("이메일"), F("주소"), F("직업", "text"), F("등록일", "date", default="{오늘}"), F("등록 경로", "choice", hint=" ,인도,이사,스스로 방문,기타"), F("인도자", "name"), F("이전 교회", "company", hint="교회에 다닌 적이 있을 때 입력"),
        F("신앙 상태", "choice", hint=" ," + _BAPTISM), F("이전 직분", "text"), F("가족 사항", "items", cols=[("관계", 60, "중"), ("성명", 90, "중"), ("생년월일", 110, "중"), ("신앙 상태", 90, "중"), ("비고", 110, "중")]), F("기도 제목", "text", multi=True), F("담당 교구", "text", label="담당 교구와 구역"), F("담당자", "name", label="새가족 담당자"),
        F("보유 기간", "text", default="교인 등록이 끝날 때까지"), F("동의 여부", "choice", hint=" ,동의함,동의하지 않음", label="개인정보 이용 동의"), F("종교 정보 동의", "choice", hint=" ,동의함,동의하지 않음", label="종교 정보 이용 동의"), STAMP],
        blocks=[("title", "새가족 등록 카드"), ("card", [[("성명", "성명"), ("성별", "[]성별")], [("생년월일", "생년월일"), ("연락처", "연락처")], [("이메일", "이메일"), ("직업", "직업")], [("주소", "주소")]]),
                ("table", [[("등록일", "등록일"), ("인도자", "인도자")], [("등록 경로", "[]등록 경로")], [("신앙 상태", "[]신앙 상태")], [("이전 교회", "이전 교회"), ("이전 직분", "이전 직분")]]), ("head", "가족 사항"), ("items", "가족 사항", {"least": 3, "total": False}), ("gap", 10),
                ("table", [[("기도 제목", "기도 제목", 44)], [("담당 교구와 구역", "담당 교구"), ("새가족 담당자", "담당자")]]), ("gap", 10),
                ("agree", "{교회명}에서 성명, 연락처, 주소 등 위 개인정보를 교인 관리와 교회 소식 안내에 이용하는 데 동의하십니까?", "동의 여부", 10), ("agree", "신앙 상태, 이전 교회와 직분, 기도 제목 등 종교에 관한 정보(민감정보)를 교인 관리와 심방에 이용하는 데 동의하십니까?", "종교 정보 동의", 10),
                ("para", "보유 기간: {보유 기간}. 동의를 거부할 권리가 있으며, 거부하면 교회 소식 안내와 심방이 어려울 수 있습니다.", 9.5), ("gap", 6), ("me", "등록일", "등록인", "성명"), ("gap", 8), ("text", "{교회명} 귀중", 13)]),
    dict(id="visit", name="심방 보고서", file="심방보고서_{심방 대상}_{심방일}", fields=[
        F("심방일", "date", need=True, default="{오늘}"), F("시간", "text", hint="오후 2시"), F("심방 대상", "name", need=True), F("소속", "text", label="교구와 구역", hint="3교구 12구역"), F("연락처"), F("장소", "text"), F("심방 구분", "choice", default="정기", hint="정기,새가족,환자,위로,축하,기타"),
        F("심방자", "text", need=True, hint="김대표 목사"), F("동행자", "text"), F("본문", "text", label="말씀 본문", hint="시편 23편 1~6절"), F("찬송", "text"), F("심방 내용", "text", multi=True, need=True), F("기도 제목", "text", multi=True), F("후속 조치", "text", multi=True), F("보고일", "date", default="{오늘}"), F("보고자", "name")],
        blocks=[("title", "심방 보고서"), ("approval", ["교구", "행정", "담임목사"]), ("table", [[("심방일", "{심방일 요일 포함} {시간}")], [("심방 대상", "심방 대상"), ("교구와 구역", "소속")], [("장소", "장소"), ("연락처", "연락처")], [("심방 구분", "[]심방 구분")], [("심방자", "심방자"), ("동행자", "동행자")], [("말씀 본문", "본문"), ("찬송", "찬송")],
                [("심방 내용", "심방 내용", 200)], [("기도 제목", "기도 제목", 90)], [("후속 조치", "후속 조치", 80)], [("보고일", "보고일"), ("보고자", "보고자")]])]),
    dict(id="churchmin", name="제직회·당회 회의록", file="{교회명}_{회의 구분}회의록_{회의일}", fields=[
        _CHURCH, F("회의 구분", "choice", default="제직회", hint="제직회,당회,공동의회"), F("회차", "text", hint="제4차"), F("회의일", "date", need=True, default="{오늘}"), F("시간", "text", hint="오후 1시"), F("장소", "text"), F("의장", "name", need=True, default="{대표자}"), F("서기", "name", need=True), F("회원 수", "text", hint="32명"), F("출석 수", "text", hint="25명", label="출석 인원"),
        F("개회 기도", "text"), F("보고 사항", "text", multi=True), F("안건과 결의", "text", multi=True, need=True, hint="줄 앞에 #을 입력하면 안건 제목이 됩니다."), F("기타 사항", "text", multi=True), F("폐회", "text", hint="오후 2시 10분, 김대표 목사 기도"), STAMP],
        blocks=[("title", "{회의 구분} 회의록"), ("table", [[("교회명", "교회명"), ("회차", "회차")], [("일시", "{회의일 요일 포함} {시간}")], [("장소", "장소"), ("개회 기도", "개회 기도")], [("의장", "의장"), ("서기", "서기")], [("회원 수", "회원 수"), ("출석 인원", "출석 수")]]),
                ("section", "보고 사항", 70), ("section", "안건과 결의", 240), ("section", "기타 사항", 50), ("gap", 12), ("table", [[("폐회", "폐회")]]), ("gap", 24), ("text", "위 회의 내용을 확인하고 서명합니다.", 11.5), ("text", "{회의일}", 12), ("gap", 8), ("both", [("의장", [("성명", "의장")]), ("서기", [("성명", "서기")])])]),
    dict(id="offering", name="헌금 집계표", file="{교회명}_헌금집계표_{헌금일}", calc="offering", note="권종별 매수를 입력하면 금액이 자동으로 계산되고, 헌금 내역의 현금 합계와 차액이 표시됩니다.", fields=[
        _CHURCH, F("예배명", "text", default="주일예배", need=True), F("헌금일", "date", need=True, default="{오늘}"),
        F("헌금 내역", "items", need=True, cols=[("헌금 종류", 110, "중"), ("건수", 55, "중"), ("현금", 100, "금"), ("계좌이체", 100, "금"), ("합계", 105, "합")], rows=[[x, "", "", "", ""] for x in ("십일조", "감사헌금", "주일헌금", "선교헌금", "건축헌금", "기타")]),
        F("현금 내역", "items", cols=[("권종", 120, "중"), ("매수", 100, "중"), ("금액", 150, "금")], rows=[[x, "", ""] for x in ("50,000원", "10,000원", "5,000원", "1,000원", "500원", "100원")]), F("비고", multi=True), F("계수위원", "text", multi=True, need=True, hint="한 줄에 한 명씩 입력"), STAMP],
        blocks=[("title", "헌금 집계표"), ("approval", ["계수", "재정부장", "담임목사"]), ("table", [[("교회명", "교회명"), ("예배명", "{헌금일} {예배명}")], [("합계", "일금 {합계한글}원정 ({합계}원)")]]), ("head", "헌금 내역"), ("items", "헌금 내역", {"least": 5, "each": True}),
                ("head", "현금 내역"), ("items", "현금 내역", {"least": 6, "total": False}), ("table", [[("현금 헌금", "현금 합계"), ("권종 합계", "권종 합계"), ("차액", "현금 차액")]]), ("note", "비고"), ("gap", 10), ("text", "위와 같이 헌금을 계수하였음을 확인합니다.", 11.5), ("gap", 6), ("signers", "계수위원")]),
    dict(id="donation", name="기부금 영수증", file="기부금영수증_{기부자}", note="소득세법 시행규칙 별지 제45호의2서식(2026년 1월 2일 개정)의 항목에 맞춘 양식입니다. 국세청에 제출할 때는 최신 서식인지 확인하세요.", fields=[
        F("일련번호", "text", hint="2026-001"), F("기부자", "name", need=True, label="성명(법인명)"), F("주민등록번호", need=False, hint="개인일 때 입력"), F("기부자 사업자번호", "bizno", hint="법인일 때 입력", label="기부자 사업자등록번호"), F("기부자 주소", need=True, label="주소(소재지)"),
        F("회사명", default="{회사명}", need=True, label="단체명"), F("사업자번호", default="{사업자번호}", need=True, label="사업자등록번호(고유번호)"), F("주소", default="{주소}", need=True, label="소재지"), F("근거 법령", "text", need=True, multi=True, hint="법인세법 시행령 제39조제1항제1호마목"),
        F("모집처", "company", hint="다른 기관이 대신 모집한 경우에만 입력", label="모집처 단체명"), F("모집처 사업자번호", "bizno", label="모집처 사업자등록번호"), F("모집처 소재지"),
        F("기부 내용", "items", need=True, each=True, cols=[("코드", 45, "중"), ("구분(금전 또는 현물)", 72, "중"), ("연월일", 78, "중"), ("품명", 70, "중"), ("수량", 42, "중"), ("단가", 66, "중"), ("금액", 102, "금")]), F("신청일", default="{오늘}"), F("발급일", default="{오늘}"), F("대표자 직함", "text", default="대표자"), F("대표자", default="{대표자}"), STAMP],
        blocks=[("title", "기부금 영수증"), ("docno", "일련번호", "일련번호  "), ("head", "1. 기부자"), ("table", [[("성명\n(법인명)", "기부자"), ("주민등록번호\n(사업자등록번호)", "{주민등록번호} {기부자 사업자번호}")], [("주소\n(소재지)", "기부자 주소")]]),
                ("head", "2. 기부금 단체"), ("table", [[("단체명", "회사명"), ("사업자등록번호\n(고유번호)", "사업자번호")], [("소재지", "주소")], [("기부금공제대상\n기부금단체\n근거법령", "{근거 법령}")]]), ("head", "3. 기부금 모집처(언론기관 등)"),
                ("table", [[("단체명", "{모집처}"), ("사업자등록번호", "{모집처 사업자번호}")], [("소재지", "{모집처 소재지}")]]), ("head", "4. 기부내용"), ("items", "기부 내용", {"least": 4, "total": False, "over": ("내용", 3, 5)}), ("gap", 12),
                ("ask", "「소득세법」 제34조, 「조세특례제한법」 제58조·제76조·제88조의4 및 「법인세법」 제24조에 따른 기부금을 위와 같이 기부하였음을 증명하여 주시기 바랍니다.", "신청일", "신청인", "기부자", False),
                ("ask", "위와 같이 기부금을 기부받았음을 증명합니다.", "발급일", "기부금 수령인", "{회사명} {대표자 직함} {대표자}")]),
    dict(id="volunteer", name="봉사자 배정표", file="{교회명}_봉사자배정표_{배정 기간}", wide=True, fields=[
        _CHURCH, F("배정 기간", "text", need=True, hint="2027년 1월"), F("배정표", "items", need=True, cols=[("날짜", 70, "중"), ("예배", 80, "중"), ("대표기도", 80, "중"), ("성경 봉독", 80, "중"), ("안내", 100, "중"), ("헌금위원", 100, "중"), ("주차", 80, "중"), ("식사 봉사", 100, "중")]),
        F("안내 사항", "text", multi=True), F("담당자", "text", hint="홍길동 집사 (010-0000-0000)", label="문의")],
        blocks=[("title", "{배정 기간} 봉사자 배정표", 20), ("text", "{교회명}", 12), ("gap", 6), ("items", "배정표", {"least": 8, "total": False}), ("note", "안내 사항"), ("if", "담당자", ("right", "문의: {담당자}"))]),
]

# ---------- Schools and private institutes ----------
_SCHOOL_AT = F("학교명", "company", need=True, hint="한빛초등학교")
_PUPIL = [F("성명", need=True, label="학생 성명"), F("학년 반", "text", need=True, hint="3학년 2반 14번", label="학년, 반, 번호")]
_ELDER = [F("보호자 성명", need=True), F("관계", "text", hint="부, 모", label="학생과의 관계"), F("보호자 연락처")]
_ACADEMY = F("학원명", "company", default="{회사명}", need=True)
_HEAD = [_ACADEMY, F("대표자 직함", "text", default="원장"), F("대표자", default="{대표자}", need=True), STAMP]
_SCHOOL_NOTE = "참고용 양식입니다. 학교에서 정한 양식과 제출 기한이 있으면 그에 따르세요."
_TRIP = F("학습 형태", "choice", default="가족동반 여행", hint="가족동반 여행,친인척 방문,견학,체험 활동,기타")
FORMS += [
    dict(id="schoolletter", name="가정통신문", file="가정통신문_{제목}", fields=[
        F("학교명", "company", default="{회사명}", need=True, label="학교명(학원명)"), F("문서번호", "text", hint="2026-112"), F("제목", "text", need=True), F("내용", "text", multi=True, need=True), F("담당자", "text", hint="교무실 최나래 (02-000-0000)", label="문의"), F("발행일", "date", default="{오늘}"),
        F("발행인", "text", hint="한빛초등학교장"), F("회신 내용", "text", hint="입력하면 문서 아래쪽 절취선 아래에 회신서가 인쇄됩니다."), F("회신 항목", "text", default="동의합니다,동의하지 않습니다", hint="쉼표로 구분해 입력 (참가합니다,참가하지 않습니다)"), STAMP],
        blocks=[("newsletter",), ("if", "회신 내용", ("reply",))]),
    dict(id="fieldtrip", name="교외체험학습 신청서", file="{성명}_교외체험학습신청서", note=_SCHOOL_NOTE, fields=[
        *_PUPIL, F("시작일", "date", need=True), F("종료일", "date", need=True), F("신청 일수", "text", need=True, hint="수업일 기준 3일"), _TRIP, F("목적지", "text", need=True), F("숙박 장소", "text"), *_ELDER, F("인솔자 성명", "name"), F("인솔자와의 관계", "text", hint="모", label="학생과 인솔자의 관계"), F("인솔자 연락처"),
        F("학습 목적", "text", multi=True, need=True), F("학습 계획", "text", multi=True, need=True), F("신청일", default="{오늘}"), _SCHOOL_AT, STAMP],
        blocks=[("title", "교외체험학습 신청서"), ("table", [[("학생 성명", "성명"), ("학년, 반, 번호", "학년 반")], [("신청 기간", "{시작일} ~ {종료일}")], [("신청 일수", "신청 일수"), ("숙박 장소", "숙박 장소")], [("학습 형태", "[]학습 형태")], [("목적지", "목적지")]]), ("gap", 8),
                ("sides", [("보호자", [[("성명", "보호자 성명"), ("학생과의 관계", "관계")], [("연락처", "보호자 연락처")]]), ("인솔자", [[("성명", "인솔자 성명"), ("학생과의 관계", "{인솔자와의 관계}")], [("연락처", "인솔자 연락처")]])]), ("gap", 8),
                ("table", [[("학습 목적", "학습 목적", 60)], [("학습 계획", "학습 계획", 170)]]), ("gap", 24), ("text", "위와 같이 교외체험학습을 신청합니다."), ("gap", 10), ("me", "신청일", "보호자", "보호자 성명"), ("gap", 14), ("text", "{학교명}장 귀하", 14)]),
    dict(id="fieldreport", name="교외체험학습 결과 보고서", file="{성명}_교외체험학습보고서", note=_SCHOOL_NOTE, fields=[
        *_PUPIL, F("시작일", "date", need=True), F("종료일", "date", need=True), F("학습 일수", "text", hint="수업일 기준 3일"), _TRIP, F("목적지", "text", need=True), F("제목", "text"), F("활동 내용", "text", multi=True, need=True), F("배우고 느낀 점", "text", multi=True, need=True), F("사진", "choice", default="표시", hint="표시,표시 안 함", label="사진 첨부란"),
        F("보호자 성명", need=True), F("작성일", default="{오늘}"), _SCHOOL_AT, STAMP],
        blocks=[("title", "교외체험학습 결과 보고서", 20), ("table", [[("학생 성명", "성명"), ("학년, 반, 번호", "학년 반")], [("학습 기간", "{시작일} ~ {종료일}")], [("학습 일수", "학습 일수"), ("목적지", "목적지")], [("학습 형태", "[]학습 형태")], [("제목", "제목")], [("활동 내용", "활동 내용", 150)], [("배우고 느낀 점", "배우고 느낀 점", 90)]]),
                ("if", "사진=표시", ("photos", 2, 130)), ("gap", 20), ("text", "위와 같이 교외체험학습 결과를 보고합니다."), ("gap", 10), ("me", "작성일", "보호자", "보호자 성명"), ("gap", 14), ("text", "{학교명}장 귀하", 14)]),
    dict(id="absent", name="결석 신고서", file="{성명}_결석신고서", note=_SCHOOL_NOTE, fields=[
        *_PUPIL, F("시작일", "date", need=True), F("종료일", "date", need=True), F("결석 일수", "text", need=True, hint="2일"), F("결석 구분", "choice", default="질병", hint="질병,출석 인정,기타,미인정"), F("결석 사유", "text", multi=True, need=True), F("증빙 서류", "text", hint="진료 확인서 1부"), *_ELDER, F("담임교사 확인 내용", "text", multi=True, hint="담임교사가 작성"),
        F("신고일", "date", default="{오늘}"), _SCHOOL_AT, STAMP],
        blocks=[("title", "결석 신고서"), ("table", [[("학생 성명", "성명"), ("학년, 반, 번호", "학년 반")], [("결석 기간", "{시작일} ~ {종료일}")], [("결석 일수", "결석 일수"), ("증빙 서류", "증빙 서류")], [("결석 구분", "[]결석 구분")], [("결석 사유", "결석 사유", 130)], [("보호자 성명", "보호자 성명"), ("학생과의 관계", "관계")], [("보호자 연락처", "보호자 연락처")],
                [("담임교사 확인 내용", "담임교사 확인 내용", 80)]]), ("gap", 40), ("text", "위와 같은 사유로 결석하였음을 신고합니다."), ("gap", 20), ("me", "신고일", "보호자", "보호자 성명"), ("gap", 20), ("text", "{학교명}장 귀하", 14)]),
    dict(id="counsel", name="학부모 상담 기록지", file="학부모상담기록지_{성명}_{상담일}", fields=[
        *_PUPIL, F("상담일", "date", need=True, default="{오늘}"), F("시간", "text", hint="오후 3시 ~ 3시 30분"), F("상담자", "text", need=True, hint="최나래 교사"), F("보호자 성명", need=True), F("관계", "text", hint="부, 모", label="학생과의 관계"), F("보호자 연락처"), F("상담 방법", "choice", default="방문", hint="방문,전화,화상,문자"), F("상담 분야", "choice", default="학습", hint="학습,교우 관계,생활,진로,건강,기타"),
        F("상담 내용", "text", multi=True, need=True), F("보호자 의견", "text", multi=True), F("지도 계획", "text", multi=True), F("다음 상담 예정일", "date")],
        blocks=[("title", "학부모 상담 기록지"), ("approval", ["담당", "부장", "교장(원장)"]), ("table", [[("학생 성명", "성명"), ("학년, 반, 번호", "학년 반")], [("보호자 성명", "보호자 성명"), ("학생과의 관계", "관계")], [("보호자 연락처", "보호자 연락처"), ("상담자", "상담자")], [("상담 일시", "{상담일 요일 포함} {시간}")], [("상담 방법", "[]상담 방법")], [("상담 분야", "[]상담 분야")],
                [("상담 내용", "상담 내용", 190)], [("보호자 의견", "보호자 의견", 90)], [("지도 계획", "지도 계획", 90)], [("다음 상담 예정일", "다음 상담 예정일")]])]),
    dict(id="enroll", name="수강 신청서", file="{성명}_수강신청서", note="만 14세 미만이면 보호자가 신청하고 동의해야 합니다.", fields=[
        _ACADEMY, F("성명", need=True, label="수강생 성명"), F("생년월일", label="수강생 생년월일"), F("연락처", label="수강생 연락처"), F("학교", "text", hint="한빛중학교 2학년", label="학교와 학년"), F("주소"), F("보호자 성명", hint="수강생이 미성년자일 때 입력"), F("관계", "text", hint="부, 모", label="수강생과의 관계"), F("보호자 연락처"),
        F("수강 과목", "items", need=True, cols=[("과목", 120, "중"), ("요일과 시간", 180, "중"), ("교습 기간", 90, "중"), ("교습비", 90, "금")]), F("수강 시작일", "date", need=True), F("납부 방법", "choice", default="카드", hint="카드,계좌이체,현금"), F("요청 사항", "text", multi=True),
        F("보유 기간", "text", default="수강이 끝난 날부터 1년"), F("동의 여부", "choice", hint=" ,동의함,동의하지 않음"), F("신청일", default="{오늘}"), F("신청인", "name", need=True, hint="수강생이 미성년자이면 보호자"), STAMP],
        blocks=[("title", "수강 신청서"), ("table", [[("수강생 성명", "성명"), ("수강생 생년월일", "생년월일")], [("수강생 연락처", "연락처"), ("학교와 학년", "학교")], [("주소", "주소")], [("보호자 성명", "보호자 성명"), ("수강생과의 관계", "관계")], [("보호자 연락처", "보호자 연락처"), ("수강 시작일", "수강 시작일")]]), ("head", "수강 과목"),
                ("items", "수강 과목", {"least": 4}), ("table", [[("납부 방법", "[]납부 방법")], [("요청 사항", "요청 사항", 44)]]), ("gap", 12),
                ("para", "수강을 그만두는 경우 교습비는 학원의 설립·운영 및 과외교습에 관한 법률 시행령 별표 4의 기준에 따라 반환합니다.", 10), ("gap", 8), ("agree", "{학원명}에서 위 개인정보를 수강생 관리와 수업 안내에 이용하는 데 동의하십니까?\n보유 기간: {보유 기간}. 동의를 거부할 권리가 있으며, 거부하면 수강 등록과 안내가 어려울 수 있습니다.", "동의 여부"), ("gap", 14),
                ("text", "위와 같이 수강을 신청합니다."), ("me", "신청일", "신청인", "신청인"), ("gap", 10), ("text", "{학원명} 귀중", 14)]),
    dict(id="fee", name="교습비 영수증", file="교습비영수증_{성명}_{연월(분기)}", wide=True, calc="fee", note="학원법 시행규칙 별지 제24호서식의 항목에 맞춘 양식입니다. 가운데 절취선을 잘라 왼쪽 원부는 보관하고 오른쪽 영수증은 납부자에게 발급하세요. 기타경비는 3개 항목까지 인쇄됩니다.", fields=[
        F("일련번호", "text", hint="2026-1201", each=True), F("연월(분기)", "text", need=True, hint="2026년 12월", each=False), F("등록(신고)번호", "text", hint="학원 등록번호나 신고번호", each=False), F("성명", need=True, label="납부자 성명"), F("생년월일", label="납부자 생년월일"), F("교습과목", "text", need=True), F("교습비", "money", need=True),
        F("기타경비", "items", cols=[("항목", 200, "중"), ("금액", 120, "금")]), F("발급일", default="{오늘}"), _ACADEMY, F("대표자", default="{대표자}", need=True, label="설립·운영자"), STAMP],
        blocks=[("fee",)]),
    dict(id="feeproof", name="교습비 납입 증명서", file="{성명}_교습비납입증명서", calc="proof", note="연말정산 교육비 세액공제용으로 발급할 때는 소득세법 시행규칙 별지 제44호서식(교육비납입증명서)을 사용하세요.", fields=[
        F("문서번호", "text", hint="2026-001"), F("성명", need=True, label="수강생 성명"), F("생년월일", label="수강생 생년월일"), F("납부자 성명", "name", need=True), F("관계", "text", hint="부, 모", label="수강생과의 관계"),
        F("납입 내역", "items", need=True, each=True, cols=[("납부 연월", 80, "중"), ("교습과목", 100, "중"), ("구분", 60, "중"), ("총교습비", 80, "금"), ("감면액", 70, "중"), ("실제 납부액", 90, "중")]), F("용도", "text", default="회사 제출용"), F("발급일", default="{오늘}"),
        F("사업자번호", default="{사업자번호}"), F("주소", default="{주소}"), F("전화", default="{전화}"), *_HEAD],
        blocks=[("title", "교습비 납입 증명서"), ("docno", "문서번호"), ("table", [[("학원명", "학원명"), ("사업자번호", "사업자번호")], [("주소", "주소")], [("전화", "전화"), ("용도", "용도")], [("수강생 성명", "성명"), ("수강생 생년월일", "생년월일")], [("납부자 성명", "납부자 성명"), ("수강생과의 관계", "관계")]]), ("head", "납입 내역"),
                ("items", "납입 내역", {"least": 10, "total": False, "right": ("감면액", "실제 납부액")}), ("table", [[("합계", "일금 {납입 합계한글}원정 ({납입 합계}원)")]]), ("gap", 34), ("text", "위와 같이 교습비를 납입하였음을 증명합니다."), ("sign", "발급일", "학원명", "{대표자 직함}", "대표자")]),
    dict(id="refund", name="수강료 환불 신청서", file="{성명}_수강료환불신청서", calc="refund",
         note="교습 기간과 경과한 교습 시간을 입력하면 학원법 시행령 별표 4에 따라 환불 금액이 계산됩니다. 독서실과 원격교습은 기준이 다르므로 '직접 입력'을 선택하고 금액을 입력하세요.", fields=[
        F("성명", need=True, label="수강생 성명"), F("생년월일", label="수강생 생년월일"), F("연락처", need=True), F("교습 과정", "text", need=True, label="교습과정"), F("납부 금액", "money", need=True, label="납부한 교습비"), F("납부일", "date"), F("환불 기준", "choice", default="수강생 사정으로 포기", hint="수강생 사정으로 포기,학원 사정으로 교습 불가,직접 입력"),
        F("교습 기간 구분", "choice", default="1개월 이내", hint="1개월 이내,1개월 초과"), F("교습 시작일", "date", need=True), F("교습 종료일", "date", need=True), F("환불 사유 발생일", "date", need=True, hint="수강을 그만둔 날"), F("총 교습 시간", "text", hint="24시간 (1개월 초과이면 해당 월의 시간)"), F("경과 시간", "text", hint="6시간", label="경과한 교습 시간"),
        F("해당 월 교습비", "money", hint="교습 기간이 1개월을 초과할 때 입력"), F("나머지 달 교습비", "money", hint="교습 기간이 1개월을 초과할 때 입력"), F("환불 금액", "money", hint="비워 두면 자동 계산"), F("환불 사유", "text", multi=True, need=True), F("입금 계좌", "bank", need=True, label="환불받을 계좌"), F("신청일", default="{오늘}"),
        F("신청인", "name", need=True), _ACADEMY, STAMP],
        blocks=[("title", "수강료 환불 신청서"), ("table", [[("수강생 성명", "성명"), ("수강생 생년월일", "생년월일")], [("연락처", "연락처"), ("교습과정", "교습 과정")], [("납부한 교습비", "{납부 금액}원"), ("납부일", "납부일")], [("교습 기간", "{교습 시작일} ~ {교습 종료일}")], [("환불 기준", "[]환불 기준")], [("환불 사유 발생일", "환불 사유 발생일"), ("교습 기간 구분", "교습 기간 구분")],
                [("총 교습 시간", "총 교습 시간"), ("경과한 교습 시간", "경과 시간")], [("?해당 월 교습비", "{해당 월 교습비}원"), ("나머지 달 교습비", "{나머지 달 교습비}원")], [("환불 금액", "일금 {환불 금액한글}원정 ({환불 금액}원)")], [("계산 근거", "계산 근거")], [("환불 사유", "환불 사유", 80)], [("환불받을 계좌", "입금 계좌")]]), ("gap", 12),
                ("para", "학원은 학원의 설립·운영 및 과외교습에 관한 법률 시행령 제18조에 따라 환불 사유가 발생한 날부터 5일 이내에 교습비를 반환하여야 합니다.", 10), ("gap", 24), ("text", "위와 같이 교습비 환불을 신청합니다."), ("gap", 10), ("me", "신청일", "신청인", "신청인"), ("gap", 14), ("text", "{학원명} 귀중", 14)]),
    dict(id="talklog", name="학원 상담일지", file="{학원명}_상담일지_{상담 기간}", wide=True, fields=[
        _ACADEMY, F("상담 기간", "text", need=True, hint="2026년 12월 21일 ~ 12월 26일"), F("작성자", "name"), F("상담 내역", "items", need=True, cols=[("상담일", 60, "중"), ("구분", 50, "중"), ("학생", 58, "중"), ("학교와 학년", 90, "중"), ("연락처", 88, "중"), ("상담 내용", 240, "글"), ("결과와 다음 할 일", 136, "글"), ("상담자", 54, "중")]), F("특이 사항", "text", multi=True)],
        blocks=[("title", "상담일지"), ("approval", ["담당", "실장", "원장"]), ("table", [[("학원명", "학원명"), ("상담 기간", "상담 기간"), ("작성자", "작성자")]]), ("gap", 10), ("items", "상담 내역", {"least": 11, "total": False, "left": True}), ("note", "특이 사항")]),
    dict(id="grades", name="성적 통지표", file="{성명}_성적통지표_{시험명}", calc="grades", note="과목별 점수를 입력하면 총점과 평균이 자동으로 계산됩니다.", fields=[
        F("학교명", "company", default="{회사명}", need=True, label="학교명(학원명)"), F("학기", "text", hint="2026학년도 2학기"), F("시험명", "text", need=True, hint="기말고사"), F("성명", need=True), F("학년 반", "text", hint="중학교 2학년 A반", label="학년과 반"), F("번호", "text"),
        F("성적", "items", need=True, each=True, cols=[("과목", 110, "중"), ("점수", 70, "중"), ("반 평균", 70, "중"), ("등급이나 석차", 90, "중"), ("평가 의견", 140, "글")], rows=[[x, "", "", "", ""] for x in ("국어", "영어", "수학", "사회", "과학")]), F("석차", "text", hint="3/24"),
        F("출결", "text", hint="결석 0일, 지각 1회, 조퇴 0회"), F("종합 의견", "text", multi=True, each=True), F("발급일", default="{오늘}", label="통지일"), F("대표자 직함", "text", default="원장"), F("대표자", default="{대표자}"), STAMP],
        blocks=[("title", "성적 통지표"), ("text", "{학기} {시험명}", 12.5), ("gap", 8), ("table", [[("성명", "성명"), ("학년과 반", "학년 반")], [("번호", "번호"), ("출결", "출결")]]), ("gap", 12), ("items", "성적", {"least": 8, "total": False}), ("table", [[("총점", "총점"), ("평균", "평균"), ("석차", "석차")], [("종합 의견", "종합 의견", 110)]]),
                ("gap", 30), ("text", "위와 같이 성적을 알려 드립니다."), ("sign", "발급일", "학교명", "{대표자 직함}", "대표자")]),
    dict(id="enrolled", name="재원 증명서", file="{성명}_재원증명서", fields=[
        F("문서번호", "text", hint="2026-001"), F("성명", need=True), F("생년월일"), F("주소"), F("교습 과정", "text", need=True, label="교습과정", each=True), F("등록일", "date", need=True), F("수강 시간", "text", hint="주 3회, 1회 2시간"), F("제출처", "text"), F("용도", "text"), F("발급일", default="{오늘}"), F("등록번호", "text", hint="제1234호", label="학원 등록번호", each=False), *_HEAD],
        blocks=[("title", "재원증명서"), ("docno", "문서번호"), ("open",), ("table", [[("성명", "성명"), ("생년월일", "생년월일")], [("주소", "주소")], [("교습과정", "교습 과정")], [("등록일", "등록일"), ("수강 시간", "수강 시간")], [("학원 등록번호", "등록번호")], [("?제출처", "제출처"), ("용도", "용도")]]),
                ("gap", 60), ("text", "위 사람이 {등록일}부터 {발급일} 현재까지\n본 학원에 다니고 있음을 증명합니다."), ("to", 560), ("sign", "발급일", "학원명", "{대표자 직함}", "대표자"), ("close", 700)]),
]

# ---------- Labels, plates and tickets of an exact size ----------
_REAL = " 인쇄할 때 '실제 크기'를 선택하세요."
_INNER = " 맞는 크기가 없으면 꽂는 부분의 안쪽 크기를 재고 가로와 세로를 2mm씩 작게 입력하세요."
_COLOR = F("색", "choice", default="없음", hint="없음,검정,남색,초록,빨강,주황,보라,회색", label="색상")


def _sized(*sizes, other=True):
    """Recommended sizes first, then a size of one's own."""
    out = [F("크기", "choice", default=sizes[0], hint=",".join(sizes) + (",직접 입력" if other else ""))]
    return out + [F("가로", "text", hint="'직접 입력'을 선택했을 때 입력 (180mm)", label="가로"), F("세로", "text", hint="'직접 입력'을 선택했을 때 입력 (60mm)", label="세로")] if other else out


def _rest(on=False):
    return F("남는 자리", "choice", default="같은 내용 반복" if on else "비워 두기", hint="비워 두기,같은 내용 반복")


_EDGE = F("인쇄 여백", "text", default="5mm")


def _piece(id, name, piece, file, note, fields, list=""):
    return dict(id=id, name=name, file=file, piece=piece, list=list, note=note + _REAL, fields=fields, blocks=[("pieces",)])


_BUYER = [F(k + x, *a, **o) for k in ("매도인", "매수인") for x, a, o in (("", ("name",), dict(need=True, label=k + " 성명")), (" 생년월일", ("birth",), {}), (" 주소", (), {}), (" 연락처", (), {}))]
_DEAL = ("sides", [(k, [[("성명", k), ("생년월일", f"{k} 생년월일")], [("주소", f"{k} 주소")], [("연락처", f"{k} 연락처")]]) for k in ("매도인", "매수인")])
_BOTH = ("both", [(k, [("성명", k)]) for k in ("매도인", "매수인")])
FORMS += [
    _piece("plate", "탁상 명패", "plate", "명패_{단체명}", "꽂이용은 앞뒤에 한 장씩 넣을 수 있도록 두 장씩 인쇄됩니다. 접어서 세우려면 두꺼운 용지를 사용하세요." + _INNER, [
        F("만드는 방법", "choice", default="꽂이용", hint="꽂이용,접어서 세우기"), F("꽂이용 장수", "choice", default="앞뒤 두 장", hint="앞뒤 두 장,앞면만"), *_sized("회의·총회용 200 x 80mm", "책상용 150 x 70mm", "작은 책상용 140 x 60mm"),
        F("명단", "items", need=True, cols=[("직함", 150, "중"), ("이름", 150, "중")]), F("단체명", "company", hint="명패 위쪽에 작게 인쇄"), F("로고", "stamp"), F("접는 선 표시", "choice", default="표시", hint="표시,표시 안 함"), _rest(), _EDGE], "명단"),
    _piece("nametag", "이름표", "tag", "{행사명}_이름표", "행사, 교육, 예배, 학원 설명회에서 쓰는 이름표입니다. Excel에서 이름, 소속, 직책 열을 복사해 명단에 붙여넣을 수 있습니다." + _INNER, [
        F("행사명", "text", hint="2026년 송년의 밤"), F("주최", "company", default="{회사명}"), *_sized("행사·교육용 90 x 50mm", "큰 이름표 99 x 67.5mm", "작은 이름표 60 x 35mm"),
        F("명단", "items", need=True, cols=[("이름", 100, "중"), ("소속", 170, "중"), ("직책이나 역할", 130, "중")]), _rest(), _EDGE], "명단"),
    _piece("spine", "바인더 책등 라벨", "spine", "바인더라벨", "바인더의 책등 폭에 맞는 크기를 선택하세요. 서로 다른 라벨을 한 장에 나란히 인쇄합니다." + _INNER, [
        F("크기", "choice", default="5cm 바인더용 45 x 260mm", hint="2cm 바인더용 15 x 260mm,3cm 바인더용 25 x 260mm,5cm 바인더용 45 x 260mm,7cm 바인더용 65 x 260mm,9cm 바인더용 85 x 260mm,직접 입력"), *_sized("")[1:],
        F("텍스트 방향", "choice", default="세워 쓰기", hint="세워 쓰기,눕혀 쓰기"), _COLOR, F("라벨", "items", need=True, cols=[("제목", 170, "중"), ("부서나 분류", 100, "중"), ("연도", 60, "중"), ("번호", 60, "중")]), F("로고", "stamp"), _rest(), _EDGE], "라벨"),
    _piece("filelabel", "파일 라벨·견출지", "index", "파일라벨", "파일 표지나 분류 탭에 붙이는 라벨입니다. 라벨지나 일반 용지에 인쇄한 뒤 자르는 선을 따라 자르세요.", [
        *_sized("파일 앞면용 90 x 30mm", "파일 탭용 60 x 15mm", "견출지 45 x 20mm"), _COLOR, F("라벨", "items", need=True, cols=[("이름", 200, "중"), ("설명", 200, "중")]), _rest(), _EDGE], "라벨"),
    _piece("address", "주소 라벨", "address", "주소라벨", "라벨지 포장에 적힌 라벨 개수와 크기를 확인하고 같은 규격을 선택하세요. 일반 용지에 먼저 시험 인쇄하세요.", [
        *_sized("라벨지 14칸용 99.1 x 38.1mm", "라벨지 21칸용 63.5 x 38.1mm", "일반 용지용 90 x 50mm"), F("받는 사람", "items", need=True, cols=[("이름", 110, "중"), ("주소", 280, "글"), ("우편번호", 70, "중")]), F("보내는 사람", "text", hint="보내는 사람도 인쇄하려면 입력 (서울시 중구 세종대로 1, 가나다)"), _rest(True), _EDGE], "받는 사람"),
    dict(id="envelope", name="봉투 인쇄", file="봉투_{보내는 사람}", piece="envelope", list="받는 사람", note="봉투 크기에 맞춘 페이지가 받는 사람마다 한 장씩 만들어집니다. 프린터 용지함에 봉투를 넣고 용지 크기를 봉투와 같게 설정하세요." + _REAL, fields=[
        *_sized("편지 봉투 220 x 105mm", "A4 서류 봉투 245 x 330mm"), F("받는 사람", "items", need=True, cols=[("이름", 110, "중"), ("주소", 280, "글"), ("우편번호", 70, "중")]), F("보내는 사람", "text", default="{회사명}"), F("보내는 주소", "address", default="{주소}", label="보내는 사람 주소"), F("보내는 우편번호", "text", label="보내는 사람 우편번호"), F("로고", "stamp")],
        blocks=[("pieces",)]),
    _piece("ticket", "식권·번호표·쿠폰", "ticket", "{제목}", "번호는 시작 번호부터 차례로 인쇄됩니다. 번호표는 '번호 표시'에서 '크게'를 선택하세요.", [
        *_sized("식권 90 x 50mm", "번호표 60 x 40mm", "쿠폰 100 x 60mm"), F("제목", "text", need=True, hint="식권, 대기 번호, 10% 할인 쿠폰"), F("내용", "text", multi=True), F("발행처", "company", default="{회사명}"), F("사용 기한", "text"), F("번호 표시", "choice", default="작게", hint="작게,크게,표시 안 함"),
        F("시작 번호", "text", default="1"), F("장수", "text", default="24", hint="100", label="인쇄할 수량"), F("번호 앞 문구", "text", hint="A-", label="번호 앞에 붙일 문자"), F("번호 자릿수", "text", default="3"), F("남는 자리", "choice", default="번호를 이어서 채우기", hint="번호를 이어서 채우기,비워 두기"), _EDGE]),
    _piece("parking", "주차 연락처 카드", "parking", "주차연락처카드", "차량 앞유리에 두는 카드입니다. 두꺼운 용지에 인쇄하거나 코팅해 사용하세요.", [
        *_sized("앞유리용 150 x 70mm", "작은 카드 90 x 50mm", "큰 카드 200 x 80mm"), F("안내 문구", "text", default="이동 주차가 필요하면 연락 주십시오.", need=True), F("연락처", need=True), F("차량 번호", "text", hint="00가 0000"), F("이름이나 호수", "text", hint="101동 1001호"), _rest(True), _EDGE]),
    _piece("sign", "안내문(부착용)", "sign", "안내문_{종류}", "종류를 선택하면 해당 문구가 제목으로 인쇄됩니다. 다른 문구로 바꾸려면 제목을 입력하세요.", [
        F("종류", "choice", default="외출 중", hint="외출 중,사용 중,금연,화장실,와이파이 안내,촬영 금지,관계자 외 출입 금지,주차 금지,미시오,당기시오,직접 입력"), F("제목", "text", multi=True, hint="비워 두면 선택한 종류가 인쇄됩니다."), F("내용", "text", multi=True), F("문의", "text"),
        F("크기", "choice", default="A4 한 장 가로 287 x 200mm", hint="A4 한 장 가로 287 x 200mm,A4 한 장 세로 200 x 287mm,A4 반 장 200 x 143mm,A4 4분의 1 143 x 100mm,직접 입력"), *_sized("")[1:], F("색", "choice", default="검정", hint="검정,남색,초록,빨강,주황,보라,회색", label="색상"), _rest(True), _EDGE]),
    # ---------- Everyday life ----------
    dict(id="menu", name="메뉴판·가격표", file="{상호나 제목}_메뉴판", fields=[
        F("상호나 제목", "text", need=True), F("한 줄 소개", "text"), F("메뉴", "items", need=True, cols=[("분류", 80, "중"), ("이름", 130, "중"), ("설명", 170, "글"), ("가격", 80, "중")]), F("안내 문구", "text", multi=True)], blocks=[("home", "menu")]),
    dict(id="calendar", name="월간 달력", file="{연도}년_{월}월_달력", wide=True, note="공휴일은 자동으로 표시되지 않습니다. 일정에 날짜와 이름을 추가하고 '쉬는 날'에 O를 입력하면 빨간색으로 인쇄됩니다.", fields=[
        F("연도", "text", need=True, hint="2027"), F("월", "text", need=True, hint="1"), F("개월 수", "text", default="1", hint="1년치는 12"), F("시작 요일", "choice", default="일요일부터", hint="일요일부터,월요일부터"), F("제목", "text"),
        F("일정", "items", cols=[("날짜", 80, "중"), ("내용", 260, "글"), ("쉬는 날", 60, "중")]), F("메모", "text", multi=True)], blocks=[("home", "calendar")]),
    dict(id="weekplan", name="주간 계획표", file="주간계획표_{시작일}", wide=True, fields=[
        F("시작일", "date", need=True, hint="2027년 1월 4일"), F("제목", "text", default="주간 계획표"), F("이름", "text"), F("이번 주 목표", "text", multi=True), F("일정", "items", cols=[("요일", 60, "중"), ("시간", 90, "중"), ("내용", 300, "글")]), F("메모", "text", multi=True)], blocks=[("home", "week")]),
    dict(id="timetable", name="시간표", file="{제목}", fields=[
        F("제목", "text", need=True, default="시간표"), F("이름", "text", label="이름이나 학급"), F("적용 기간", "text", hint="2027년 1학기"), F("시간표", "items", need=True, cols=[("교시", 50, "중"), ("시간", 92, "중"), *((d, 68, "중") for d in "월화수목금토")], rows=[[f"{i}교시", *[""] * 7] for i in range(1, 8)]), F("메모", "text", multi=True)],
        blocks=[("title", "{제목}"), ("table", [[("이름이나 학급", "이름"), ("적용 기간", "적용 기간")]]), ("gap", 12), ("home", "timetable"), ("note", "메모")]),
    dict(id="duty", name="청소·당번표", file="{제목}", note="명단과 맡을 일을 입력하면 당번이 순서대로 배정됩니다.", fields=[
        F("제목", "text", need=True, default="청소 당번표"), F("장소", "text"), F("담당자", "name"), F("이름 명단", "text", multi=True, need=True, hint="한 줄에 한 명씩 입력"), F("맡을 일", "text", multi=True, need=True, hint="한 줄에 하나씩 입력"), F("시작일", "date", need=True), F("바꾸는 주기", "choice", default="매주", hint="매주,매일,평일", label="교대 주기"),
        F("횟수", "text", default="8", hint="배정할 주나 날짜의 수", label="배정 횟수"), F("안내 사항", "text", multi=True)], blocks=[("home", "duty")]),
    dict(id="checklist", name="체크리스트", file="{제목}", fields=[
        F("제목", "text", need=True, default="체크리스트"), F("날짜", "date"), F("담당자", "name"), F("점검 항목", "items", need=True, cols=[("점검 항목", 220, "글"), ("담당", 70, "중"), ("기한", 70, "중"), ("비고", 100, "중")]), F("비고", multi=True)], blocks=[("home", "checklist")]),
    dict(id="seating", name="좌석 배치표", file="{제목}", note="이름은 앞줄 왼쪽부터 차례로 배치됩니다. 빈자리를 두려면 명단에 빈 줄을 넣으세요.", fields=[
        F("제목", "text", need=True, default="좌석 배치표"), F("날짜", "date"), F("장소", "text"), F("앞쪽 표시", "text", default="앞 (칠판)", label="앞쪽에 표시할 문구"), F("한 줄 좌석 수", "text", default="6", need=True), F("줄 수", "text", hint="비워 두면 명단에 맞게 자동 계산"), F("통로 위치", "text", default="2, 4", hint="통로 바로 왼쪽의 좌석 번호 (2, 4)"),
        F("이름 명단", "text", multi=True, need=True, hint="한 줄에 한 명씩 입력"), F("좌석 번호", "choice", default="표시", hint="표시,표시 안 함"), F("안내 사항", "text", multi=True)], blocks=[("home", "seating")]),
    dict(id="household", name="가계부(월간)", file="가계부_{기간}", calc="household", note="수입과 지출을 입력하면 합계와 남은 금액이 자동으로 계산됩니다.", fields=[
        F("기간", "text", need=True, hint="2026년 12월"), F("이름", "text"), F("전월 이월금", "money"), F("지출", "items", need=True, cols=[("날짜", 55, "중"), ("분류", 70, "중"), ("내용", 190, "글"), ("결제 방법", 70, "중"), ("금액", 90, "금")]), F("수입", "items", cols=[("날짜", 55, "중"), ("분류", 70, "중"), ("내용", 260, "글"), ("금액", 90, "금")]), F("메모", "text", multi=True)],
        blocks=[("title", "가계부"), ("table", [[("기간", "기간"), ("이름", "이름")], [("전월 이월금", "{전월 이월금}원"), ("수입 합계", "수입 합계")], [("지출 합계", "지출 합계"), ("남은 금액", "남은 금액")], [("분류별 지출", "분류별 지출")]]), ("head", "수입"), ("items", "수입", {"least": 3}), ("head", "지출"), ("items", "지출", {"least": 14}), ("note", "메모")]),
    dict(id="allowance", name="용돈기입장", file="용돈기입장_{이름}_{기간}", calc="allowance", note="들어온 돈과 나간 돈을 입력하면 남은 돈이 자동으로 계산됩니다.", fields=[
        F("이름", "name", need=True), F("기간", "text", need=True, hint="2026년 12월"), F("처음 가진 돈", "money"), F("내역", "items", need=True, cols=[("날짜", 60, "중"), ("내용", 190, "글"), ("들어온 돈", 80, "금"), ("나간 돈", 80, "금"), ("남은 돈", 80, "중")]), F("이번 달 다짐", "text", multi=True), F("부모님 말씀", "text", multi=True)],
        blocks=[("title", "용돈기입장"), ("table", [[("이름", "이름"), ("기간", "기간")], [("처음 가진 돈", "{처음 가진 돈}원"), ("남은 돈", "마지막 남은 돈")]]), ("gap", 12), ("items", "내역", {"least": 18, "each": True, "right": ("남은 돈",)}), ("gap", 12), ("table", [[("이번 달 다짐", "이번 달 다짐", 44)], [("부모님 말씀", "부모님 말씀", 44)]])]),
    dict(id="gifts", name="축의금·조의금 명부", file="{구분}명부_{행사명}", fields=[
        F("구분", "choice", default="축의금", hint="축의금,조의금"), F("행사명", "text", need=True), F("날짜", "date"), F("장소", "text"), F("접수자", "text"), F("명부", "items", need=True, cols=[("번호", 36, "중"), ("성명", 80, "중"), ("소속이나 관계", 130, "중"), ("식권", 44, "중"), ("비고", 90, "중"), ("금액", 90, "금")]), F("비고", multi=True)],
        blocks=[("title", "{구분} 명부"), ("table", [[("행사명", "행사명")], [("날짜", "날짜"), ("장소", "장소")], [("접수자", "접수자")]]), ("gap", 12), ("items", "명부", {"least": 22}), ("note", "비고")]),
    dict(id="medicine", name="투약 의뢰서", file="투약의뢰서_{성명}", note=_SCHOOL_NOTE.replace("학교에서", "어린이집이나 유치원에서"), fields=[
        F("기관명", "company", need=True, label="어린이집(유치원)명", hint="한빛어린이집"), F("반", "text"), F("성명", need=True, label="아이 성명"), F("생년월일", label="아이 생년월일"), F("증상", "text", need=True, label="증상이나 병명"), F("투약 기간", "text", need=True, hint="2026년 12월 23일 ~ 12월 24일"),
        F("약", "items", need=True, cols=[("약의 종류", 100, "중"), ("먹이는 양", 70, "중"), ("먹이는 시간", 110, "중"), ("보관 방법", 80, "중"), ("비고", 110, "중")]), F("알레르기와 주의 사항", "text", multi=True), F("보호자 성명", need=True), F("보호자 연락처", need=True), F("의뢰일", "date", default="{오늘}"), STAMP],
        blocks=[("title", "투약 의뢰서"), ("table", [[("어린이집\n(유치원)명", "{기관명}"), ("반", "반")], [("아이 성명", "성명"), ("아이 생년월일", "생년월일")], [("증상이나 병명", "증상")], [("투약 기간", "투약 기간")]]), ("head", "약"), ("items", "약", {"least": 3, "total": False}), ("gap", 12), ("table", [[("알레르기와 주의 사항", "알레르기와 주의 사항", 50)], [("보호자 연락처", "보호자 연락처")]]), ("gap", 16),
                ("para", "보호자는 위 약을 직접 준비하여 용기에 아이의 이름을 적어 보냈으며, 위에 적은 내용대로 투약하여 주시기를 의뢰합니다."), ("gap", 6), ("me", "의뢰일", "보호자", "보호자 성명"), ("gap", 4), ("text", "{기관명} 귀중", 13), ("gap", 6), ("given",)]),
    dict(id="neighbor", name="이웃 안내 편지", file="{제목}", fields=[
        F("제목", "text", need=True), F("받는 사람", "text", default="이웃 여러분께"), F("내용", "text", multi=True, need=True), F("기간", "text"), F("시간", "text"), F("장소", "text"), F("문의", "text", hint="홍길동 (010-0000-0000)"), F("작성일", default="{오늘}"), F("보내는 사람", "text", need=True, hint="1001호 홍길동")],
        blocks=[("title", "{제목}", 20), ("text", "{받는 사람}", 13, True), ("gap", 10), ("bodies", "내용"), ("gap", 18), ("facts", ["기간", "시간", "장소", "문의"]), ("gap", 34), ("text", "{작성일}"), ("text", "{보내는 사람} 드림", 14, True)]),
    dict(id="tripplan", name="여행 계획표", file="여행계획표_{여행지}", fields=[
        F("여행지", "text", need=True), F("시작일", "date", need=True), F("종료일", "date", need=True), F("함께 가는 사람", "text"), F("교통편", "text"), F("숙소", "text"), F("일정", "items", need=True, cols=[("날짜", 60, "중"), ("시간", 60, "중"), ("할 일", 170, "글"), ("장소와 이동", 110, "중"), ("예상 비용", 80, "금")]), F("준비물", "text", multi=True, hint="쉼표로 구분해 입력"), F("비상 연락처", "text"), F("메모", "text", multi=True)],
        blocks=[("title", "여행 계획표"), ("table", [[("여행지", "여행지"), ("함께 가는 사람", "함께 가는 사람")], [("여행 기간", "{시작일} ~ {종료일}")], [("교통편", "교통편")], [("숙소", "숙소")]]), ("head", "일정"), ("items", "일정", {"least": 12}), ("packing", "준비물"), ("gap", 10), ("table", [[("비상 연락처", "비상 연락처")]]), ("note", "메모")]),
    # ---------- Sales between people ----------
    dict(id="usedsale", name="중고 거래 계약서", file="중고거래계약서_{품명}", note=_ADVICE, fields=[
        *_BUYER, F("품명", "text", need=True), F("제조사와 모델명", "text"), F("일련번호", "text"), F("구입 시기", "text", hint="2024년 3월"), F("물품 상태", "text", multi=True, need=True), F("구성품", "text"), F("매매 대금", "money", need=True), F("지급 방법", "text", need=True, hint="물품을 받을 때 계좌이체"), F("입금 계좌", "bank"), F("인도일", "date", need=True), F("인도 방법", "text", need=True, hint="직접 만나서 전달"),
        F("확인 기간", "text", default="물품을 받은 날부터 3일"), F("특약 사항", "text", multi=True), F("계약일", "date", default="{오늘}"), STAMP],
        blocks=[("title", "중고 거래 계약서"), _DEAL, ("head", "거래 물품"), ("table", [[("품명", "품명"), ("제조사와 모델명", "제조사와 모델명")], [("일련번호", "일련번호"), ("구입 시기", "구입 시기")], [("물품 상태", "물품 상태", 40)], [("구성품", "구성품")]]), ("gap", 8), ("articles", [
            ("매매 대금", ["매수인은 매도인에게 매매 대금 일금 {매매 대금한글}원정({매매 대금}원)을 다음 방법으로 지급한다: {지급 방법}", ("입금 계좌", "입금 계좌: {입금 계좌}")]), ("물품의 인도", ["매도인은 {인도일}에 다음 방법으로 물품을 인도한다: {인도 방법}"]),
            ("물품의 확인", ["매도인은 알고 있는 고장과 하자를 매수인에게 모두 알렸으며, 물품이 도난품이나 분실물이 아님을 보증한다.", "매수인은 {확인 기간} 이내에 물품을 확인하고, 매도인이 알리지 않은 고장이나 위에 적은 내용과 다른 점을 발견하면 즉시 알려야 한다.", "이 경우 매도인과 매수인은 수리, 대금 감액 또는 환불을 협의하며, 관계 법령에 따른 권리는 영향을 받지 아니한다."]),
            ("특약 사항", ["{특약 사항}"], "특약 사항")], "제"), ("gap", 8), ("text", "{계약일}", 12), ("gap", 6), _BOTH]),
    dict(id="carsale", name="자동차 매매 계약서(개인 간)", file="자동차매매계약서_{자동차등록번호}", note="자동차등록규칙 별지 제15호서식의 항목을 반영한 계약서입니다. 소유권 이전등록을 신청할 때는 자동차양도증명서(별지 제15호서식)를 따로 제출하세요.", fields=[
        *_BUYER, F("자동차등록번호", "text", need=True, hint="00가 0000"), F("차종과 차명", "text", need=True), F("차대번호", "text", need=True), F("연식", "text", hint="2021년식"), F("주행거리", "text", need=True, hint="48,200km"), F("사고와 정비 이력", "text", multi=True, need=True), F("매매 금액", "money", need=True), F("계약금", "money"), F("잔금", "money"), F("잔금 지급일", "date", need=True), F("자동차 인도일", "date", need=True),
        F("입금 계좌", "bank"), F("할부금과 압류", "text", default="할부금, 압류, 저당권 없음", hint="남은 할부금이 있으면 누가 부담할지 입력", label="할부금, 압류, 저당권"), F("특약 사항", "text", multi=True), F("계약일", "date", default="{오늘}"), STAMP],
        blocks=[("title", "자동차 매매 계약서"), _DEAL, ("head", "거래 내용"), ("table", [[("자동차\n등록번호", "{자동차등록번호}"), ("차종과 차명", "차종과 차명")], [("차대번호", "차대번호"), ("연식", "연식")], [("주행거리", "주행거리"), ("자동차 인도일", "자동차 인도일")], [("매매 금액", "일금 {매매 금액한글}원정 ({매매 금액}원)")], [("계약금", "{계약금}원"), ("잔금", "{잔금}원")], [("잔금 지급일", "잔금 지급일"), ("입금 계좌", "입금 계좌")], [("사고와 정비 이력", "사고와 정비 이력", 36)], [("할부금, 압류,\n저당권", "{할부금과 압류}")]]), ("gap", 6), ("articles", [
            ("인도와 서류", ["매도인은 잔금을 받는 것과 동시에 자동차와 소유권 이전등록에 필요한 서류를 매수인에게 인도한다."]), ("세금과 공과금", ["자동차 인도일까지의 세금과 공과금은 매도인이, 그 다음 날부터는 매수인이 부담한다. 다만 관계 법령에 다른 규정이 있으면 그에 따른다."]),
            ("사고와 과태료의 책임", ["자동차를 인도한 때부터 발생한 사고의 책임은 매수인이 지며, 인도 전에 발생한 과태료와 행정처분은 매도인이 책임진다."]), ("이전등록", ["매수인은 잔금 지급일부터 15일 이내에 소유권 이전등록을 신청하여야 하며, 신청하지 아니하여 발생한 책임은 매수인이 진다."]),
            ("상태의 고지", ["매도인은 주행거리, 사고와 정비 이력, 할부금, 압류, 저당권을 위와 같이 사실대로 알렸으며, 사실과 다른 경우 그 책임을 진다."]), ("특약 사항", ["{특약 사항}"], "특약 사항")], "제"), ("gap", 8), ("text", "{계약일}", 12), ("gap", 6), _BOTH]),
]

# Tabs of the start screen, the headings inside them, and the forms under each heading. What people need most often comes first, and related forms stand together
FORMS.append(dict(id="idcopy", name="신분증 사본", file="신분증사본_{용도}", cards=True,
    note="휴대폰으로 찍은 신분증 사진을 반듯하게 펴서 실제 크기의 사본을 만듭니다. 인쇄 창에서 '실제 크기'를 선택하세요.", fields=[
        F("크기", "choice", default="주민등록증 85.6 x 54mm", hint="주민등록증 85.6 x 54mm,운전면허증 85.6 x 54mm,외국인등록증 85.6 x 54mm,신용카드·체크카드 85.6 x 54mm,여권 사진 면 125 x 88mm,통장 펼친 면 130 x 195mm,직접 입력", label="종류"),
        F("가로", "text", hint="'직접 입력'을 선택했을 때 입력 (85.6mm)"), F("세로", "text", hint="'직접 입력'을 선택했을 때 입력 (54mm)"),
        F("번호 가리기", "choice", default="가리기", hint="가리기,가리지 않기", label="주민등록번호 뒷자리"), F("배치", "choice", default="위아래로 배치", hint="위아래로 배치,좌우로 배치"),
        F("색상", "choice", default="컬러", hint="컬러,회색조,흑백"), F("그림자 보정", "choice", default="보정", hint="보정,보정 안 함"),
        F("용도", "text", hint="가나다은행 제출용"), F("날짜", "date"), F("원본 확인", "choice", default="표시 안 함", hint="표시 안 함,원본과 같음"), F("확인자", "name", hint="서명하거나 도장을 찍을 사람"), STAMP],
    blocks=[("cards",)]))
TABS = {
    "회사": {
        "인사·노무": "employ career retire labor labor_term labor_part labor_std payslip hrcard resign engage release employ_en secret resume letter",
        "신청·동의": "leave leaveplan trip overtime remote supply absence back privacy privacy3 portrait entry",
        "업무·보고": "proposal daily weekly brief report onepage tripreport request handover fax carlog incident apology",
        "공문·위임": "official off_ask off_data off_meet off_reply off_notice gov proxy proxy2 seal",
        "거래·회계": "estimate statement order invoice receipt deposit expense purchase cardlog travel accept vendor",
        "법인·주주": "holders_s holders meetcall meetmin boardmin",
        "회의·행사": "minutes signin roster eventplan notice program invite announce",
        "확인·수료·시상": "confirm attend service completion award commend thanks appoint commission"},
    "계약·법률": {
        "계약": "service_contract sale usedsale carsale mou nda",
        "합의·각서": "loan payplan promise agree settle nopunish",
        "내용증명·통지": "certmail terminate assign",
        "소송": "payorder suit answer pleading evidence",
        "고소·진정·탄원": "accuse charge wage petition plea"},
    "학교·학원": {
        "학교": "schoolletter fieldtrip fieldreport absent",
        "학원": "enroll fee feeproof refund enrolled talklog",
        "공통": "timetable grades counsel seating parent"},
    "교회": {
        "예배": "worship volunteer",
        "교인·증명": "newcomer visit member baptism transfer",
        "행정·재정": "offering donation churchmin"},
    "생활": {
        "신분증": "idcopy",
        "집·이웃": "neighbor parking",
        "일정·계획": "calendar weekplan checklist duty tripplan",
        "돈 관리": "household allowance",
        "경조사": "gifts",
        "아이": "medicine"},
    "명패·라벨": {
        "명패·이름표": "plate nametag",
        "라벨": "spine filelabel address",
        "봉투": "envelope",
        "번호표·쿠폰": "ticket",
        "안내문·메뉴판": "sign menu"}}
GROUPS = [g for groups in TABS.values() for g in groups]
BLANK = next(f for f in FORMS if f["id"] == "free")  # not put into a category, since it is another way to make a new document rather than a form
_PLACE = {id: (n, tab, group) for n, (tab, group, id) in enumerate((t, g, id) for t, groups in TABS.items() for g, ids in groups.items() for id in ids.split())}
for _f in FORMS:
    _f["tab"], _f["group"] = _PLACE.get(_f["id"], (0, "", ""))[1:]
FORMS.sort(key=lambda f: _PLACE.get(f["id"], (len(FORMS),))[0])

# other names also matched in searches
ALIAS = {"idcopy": "주민등록증 운전면허증 외국인등록증 신분증 여권 통장 사본 카드 신용카드 면허증 민증 복사본 신분증 복사",
         "employ": "재직 확인 재직증명원", "career": "경력증명원", "retire": "퇴직증명원", "release": "프리랜서 용역 해촉", "employ_en": "certificate employment 영어", "labor": "고용계약서 연봉계약서 연봉제 정규직", "labor_term": "고용계약서 연봉계약서 연봉제 기간제 계약직", "labor_std": "고용계약서 고용노동부 노동부 표준 근로 계약서", "labor_part": "고용계약서 알바 아르바이트 단시간 시간제 파트타임 고용노동부",
         "hrcard": "인사카드 사원카드", "payslip": "임금명세서 월급 급여", "resume": "입사지원서", "letter": "자소서", "resign": "사직원 퇴사", "secret": "보안서약서", "leave": "연차 반차 휴가원", "absence": "육아휴직 휴직원", "trip": "출장",
         "overtime": "야근 특근 연장근로 야간근로 휴일근로", "supply": "구매 요청", "entry": "행사 접수", "privacy": "개인정보 수집 이용", "privacy3": "개인정보 제공", "portrait": "사진 영상 촬영", "parent": "학부모 부모 동의",
         "proposal": "기안서 품의", "brief": "공공기관 정부 관공서 개조식", "report": "공공기관 정부 관공서 목차 개조식", "onepage": "공공기관 정부 관공서 1장 요약", "daily": "일지 일보", "weekly": "주보", "tripreport": "출장복명서",
         "request": "협조전", "apology": "반성문 사유서", "incident": "사유서 사고", "official": "협조문", "off_ask": "협조문 협조전 업무 협조", "off_data": "자료 제출 협조", "off_meet": "회의 개최 소집 참석", "off_reply": "답변 회답", "off_notice": "통보 주소 이전 계좌 담당자 변경",
         "holders": "주주 명부 주식 지분 법인", "holders_s": "주주 명부 주식 지분 법인 간소화 은행 제출", "meetcall": "주총 정기총회 임시총회 통지", "meetmin": "주총 정기총회 임시총회 회의록 결의서", "boardmin": "이사 결의서 회의록", "gov": "기안문 시행문 정부 관공서", "proxy": "법인 위임", "proxy2": "대리인", "seal": "법인인감 인감계 도장", "order": "주문서 구매", "purchase": "구매 기안",
         "invoice": "청구서 인보이스", "expense": "지출결의 비용", "travel": "출장비 경비", "receipt": "간이영수증", "deposit": "수금", "accept": "인수확인서 물품 수령", "service_contract": "도급 외주 프리랜서", "sale": "판매 구매 계약",
         "nda": "NDA 보안", "mou": "MOU 협력", "agree": "합의", "loan": "금전소비대차 돈 채무", "payplan": "변제 채무", "promise": "서약", "certmail": "최고장 독촉", "terminate": "해지 통지", "signin": "방명록 참석 명단 참석자 명단 명부", "roster": "참석자 명단 출석 명단 명부", "minutes": "회의 기록", "eventplan": "기획서",
         "program": "식순 예배 순서 주보", "invite": "초청장", "announce": "공지 알림",
         "fax": "팩스 커버 표지 FAX 전송지 송부서", "carlog": "차량일지 운행기록부 주행 법인차량 업무용승용차", "cardlog": "카드 사용 내역 법인카드 정산 지출", "vendor": "거래처 등록 협력업체 신규 업체", "remote": "재택 원격근무", "leaveplan": "연차 촉진 휴가 계획", "nametag": "명찰 네임택 명패",
         "suit": "민사소송 고소 소송 법원 원고 피고 대여금", "answer": "민사소송 소송 법원 피고 반박", "pleading": "민사소송 소송 법원 변론 주장", "evidence": "증거목록 입증 소송 법원 갑호증", "payorder": "독촉 떼인 돈 법원 채권 추심", "accuse": "경찰서 형사 고소 신고 사기", "charge": "경찰서 형사 고발 신고",
         "wage": "노동청 고용노동부 노동부 임금 월급 체불 퇴직금 못 받은 신고", "petition": "민원 신고 구청 시청", "plea": "선처 호소 법원 재판", "settle": "합의서 폭행 교통사고 피해자", "nopunish": "처벌 불원 합의 고소 취하", "assign": "채권양도 양수 통지",
         "worship": "식순 교회 주일예배 예배순서", "member": "교적 교회 증명", "baptism": "세례 입교 증명 교회", "transfer": "이명증서 교회 이적 전입", "newcomer": "새신자 등록카드 교인 등록", "visit": "심방 일지 교구 구역", "churchmin": "제직회 당회 공동의회 교회 회의", "offering": "헌금 계수 재정 십일조 교회", "donation": "기부 연말정산 헌금 종교단체 후원금 영수증",
         "volunteer": "봉사 당번 순번 교회 배정", "schoolletter": "학부모 안내문 학교 유치원 어린이집 안내장", "fieldtrip": "현장체험학습 가족여행 체험학습 신청", "fieldreport": "현장체험학습 가족여행 체험학습 보고서", "absent": "결석계 결석신고 병결 출석 인정", "counsel": "학생 상담 상담일지 면담", "enroll": "학원 등록 입학 원서 입회 신청",
         "fee": "학원비 수강료 영수증 교습비등", "feeproof": "학원비 수강료 납부 확인서 교육비", "refund": "학원비 환불 교습비 반환 환급", "talklog": "학원 상담 기록 신규 문의", "grades": "성적표 시험 점수", "enrolled": "재원증명 학원 재학 수강 확인",
         "plate": "이름판 네임플레이트 책상 명패 회의 이사 주주총회 삼각 명패", "spine": "바인더 라벨 파일철 책등 화일 라벨 성가대 악보 서류철 옆면", "filelabel": "화일 라벨 인덱스 견출지 스티커 이름 라벨 파일철", "address": "라벨지 폼텍 우편 라벨 주소 스티커 택배", "envelope": "편지봉투 서류봉투 우편 봉투 주소", "ticket": "식권 번호표 쿠폰 대기표 교환권 할인권 입장권 티켓 추첨권",
         "parking": "주차 번호 차량 전화번호 연락처 차 이동", "sign": "외출 중 사용 중 금연 와이파이 화장실 팻말 표지판 부착 안내판 출입 금지 주차 금지", "menu": "차림표 식당 카페 가격 메뉴", "calendar": "캘린더 카렌다 월간 일정 스케줄", "weekplan": "일주일 주간 일정 스케줄 플래너", "timetable": "수업 시간표 학급 학원 스케줄", "duty": "청소 당번 순번 급식 교대 근무표", "checklist": "점검표 할 일 목록 확인표 투두",
         "seating": "자리 배치도 교실 학급 자리표 좌석표", "household": "가계부 생활비 지출 수입", "allowance": "용돈 기록장 어린이", "gifts": "결혼식 장례식 부조금 방명록 경조사 접수부", "medicine": "투약의뢰서 어린이집 유치원 약", "neighbor": "층간소음 공사 안내 이사 인사 양해 아파트", "tripplan": "여행 일정표 휴가", "usedsale": "중고 물품 매매 당근 직거래", "carsale": "중고차 자동차 양도증명서 차량 매매 직거래"}
POPULAR = ["employ", "labor", "estimate", "idcopy", "payslip", "statement", "leave", "loan", "proxy2", "certmail", "receipt", "fax", "plate"]  # shown first when no form has been used yet


_ALSO = {"학교·학원": "학교학원", "교회": "교회", "생활": "생활"}  # tabs whose name says something about the forms in them


def find(word, forms):
    """Search by name, category and other names. Matches in the name come first. If no contiguous phrase matches, split into words and rank by the number matched."""
    w = "".join(word.lower().split())
    said = ["".join((f["name"] + f["group"].replace("·", "") + _ALSO.get(f.get("tab"), "") + ALIAS.get(f["id"], "")).lower().split()) for f in forms]
    hits = [(0 if w in "".join(f["name"].lower().split()) else 1, i, f) for i, f in enumerate(forms) if w in said[i]]
    if not hits:
        parts = [x for x in word.lower().split() if len(x) > 1]
        hits = [(-n, i, f) for i, f in enumerate(forms) if (n := sum(x in said[i] for x in parts))]
        if hits and min(hits)[0] == -len(parts):  # if some forms contain every word, show only those
            hits = [x for x in hits if x[0] == -len(parts)]
    return [f for *_, f in sorted(hits, key=lambda x: x[:2])]
