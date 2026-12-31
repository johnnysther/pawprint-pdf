"""Build the user guide. Captures program screens, numbers them and writes the steps into a PDF. Called by release.py.

.venv\\Scripts\\python manual.py output.pdf
"""
import io
import json
import os
import sys
import tempfile
from functools import cache
from pathlib import Path


ROOT = Path(__file__).parent

# title, screen, [(spot to mark, step)], [tips]. With no spot to mark, no number is put on the screen.
# write menus as "'item' in the XX menu". tests/test_manual.py checks that the menu really exists.
TOPICS = [
    ("설치하기", "setup", [
        ("", "설치 파일을 두 번 클릭합니다."),
        ("", "'Windows의 PC 보호' 창이 표시되면 '추가 정보'를 클릭한 뒤 '실행'을 클릭합니다."),
        ("", "앱이 PC를 변경하도록 허용할지 묻는 창이 표시되면 '예'를 클릭합니다."),
        ("next", "'다음'을 클릭하고 안내에 따라 설치합니다. 마지막 화면에서 PDF 파일을 요랑이 PDF로 열도록 설정할 수 있습니다."),
        ("", "설치가 끝나면 바탕 화면의 '요랑이 PDF' 아이콘을 두 번 클릭합니다.")],
     ["ZIP 파일(.zip)을 받은 경우에는 압축을 푼 뒤 해당 폴더에서 '요랑이PDF'를 실행합니다. 별도로 설치할 필요가 없습니다.",
      "새 버전이 있는지 보려면 설정 메뉴에서 '업데이트 확인'을 선택합니다. 새 버전도 같은 방법으로 설치하며, 기존에 등록한 정보는 유지됩니다."]),
    ("화면 구성", "whole", [
        ("tabs", "탭: 열려 있는 문서가 표시됩니다. 맨 왼쪽의 곰 아이콘을 클릭하면 첫 화면으로 이동합니다."),
        ("menu", "메뉴: 프로그램의 모든 기능을 찾을 수 있습니다."),
        ("tools", "도구 모음: 자주 사용하는 도구를 선택할 수 있습니다. 다시 클릭하면 선택이 해제됩니다."),
        ("paging", "페이지 이동: 페이지 번호를 입력한 뒤 Enter를 누르거나 화살표를 클릭합니다."),
        ("pages", "페이지 목록: 보려는 페이지를 클릭합니다. 순서를 바꾸려면 페이지를 드래그합니다."),
        ("paper", "문서: 내용을 보고 편집합니다."),
        ("panel", "작업 패널: 선택한 도구의 설정이 표시됩니다."),
        ("save", "인쇄와 저장: 문서를 인쇄하거나 저장합니다.")],
     ["도구 모음의 버튼에 마우스 포인터를 올리면 도구 이름과 단축키가 표시됩니다. 모든 단축키를 보려면 설정 메뉴에서 '단축키 및 도움말'을 선택하거나 F1을 누릅니다.",
      "페이지 목록이나 작업 패널을 숨기려면 창 가장자리에서 숨길 항목 옆의 화살표를 클릭합니다. 다시 클릭하면 표시됩니다.",
      "창이 세로로 길 때와 가로로 길 때의 화면 배치는 각각 저장됩니다."]),
    ("파일 열기", "home", [
        ("open", "'파일 열기'를 클릭한 뒤 열려는 파일을 선택합니다. 파일을 프로그램 창에 끌어다 놓아도 됩니다. 여러 파일을 놓으면 따로 열지 하나로 병합할지 선택할 수 있습니다."),
        ("recent", "이전에 열었던 파일은 '최근 문서'에서 다시 열 수 있습니다."),
        ("forms", "새 문서를 만들려면 양식을 선택합니다.")],
     ["기본 사용법을 익히려면 첫 화면이나 설정 메뉴에서 '튜토리얼'을 선택합니다.", "PDF와 이미지 파일은 바로 열 수 있습니다.", "한글 파일을 열려면 한컴오피스가, Word와 Excel 파일을 열려면 Microsoft Office가 설치되어 있어야 합니다."]),
    ("여러 문서를 탭으로 열기", "tabs", [
        ("plus", "'+'를 클릭한 뒤 파일을 선택하면 새 탭에 열립니다. 요랑이 PDF가 기본 프로그램이면 탐색기에서 PDF를 두 번 클릭해도 됩니다."),
        ("tab", "다른 문서를 보려면 탭을 클릭합니다. 탭을 드래그하면 순서를 바꿀 수 있습니다."),
        ("dot", "점이 표시된 탭에는 저장하지 않은 내용이 있습니다."),
        ("shut", "문서를 닫으려면 'X'를 클릭합니다.")],
     ["Ctrl+Tab을 누르면 다음 탭으로, Ctrl+Shift+Tab을 누르면 이전 탭으로 이동합니다.", "보던 페이지와 편집하던 내용은 탭마다 따로 유지됩니다.",
      "두 문서를 나란히 보려면 파일 메뉴에서 '새 창'을 선택한 뒤 다른 문서를 엽니다."]),
    ("저장하기", "save", [
        ("save", "'저장'을 클릭합니다. 새 파일은 원본과 같은 폴더에 저장됩니다."),
        ("save_as", "파일 이름이나 저장 위치를 지정하려면 화살표를 클릭한 뒤 '다른 이름으로 저장'을 선택합니다.")],
     ["원본 파일은 변경되지 않습니다.", "'다른 이름으로 저장'에서 파일 형식을 바꾸면 한글, Word, PowerPoint, 이미지 파일로도 저장할 수 있습니다.", "새 파일의 이름 끝에는 작업에 따라 _날인, _수정, _가림이 붙습니다.",
      "프로그램이 예기치 않게 종료되면 다시 실행한 뒤 파일 메뉴에서 '저장하지 않은 작업 복구'를 선택합니다."]),
    ("문서 배율과 보기 방식 바꾸기", "view", [
        ("fit", "보기 메뉴에서 '너비에 맞추기'를 선택하면 문서 너비가 창 너비에 맞춰집니다. '페이지에 맞추기'를 선택하면 페이지 전체가 창 안에 들어옵니다."),
        ("real", "100% 배율로 보려면 보기 메뉴에서 '실제 크기로 보기'를 선택합니다."),
        ("single", "한 페이지씩 보려면 보기 메뉴에서 '한 페이지씩 넘겨 보기'를 선택합니다. 방향키를 누르거나 마우스 휠을 돌려 페이지를 넘깁니다."),
        ("two", "두 페이지를 나란히 보려면 보기 메뉴에서 '두 페이지 보기'를 선택합니다."),
        ("hand", "확대한 상태에서 문서의 다른 부분을 보려면 보기 메뉴에서 '손 도구'를 선택한 뒤 문서를 드래그합니다.")],
     ["확대하거나 축소하려면 Ctrl 키를 누른 채 마우스 휠을 돌립니다.", "다른 도구를 사용할 때도 스페이스바를 누른 채 문서를 드래그하면 다른 부분을 볼 수 있습니다."]),
    ("전체 화면 보기", "show", [
        ("", "보기 메뉴에서 '전체 화면 보기'를 선택하거나 F11을 누릅니다. 첫 페이지부터 전체 화면으로 보려면 F5를 누릅니다."),
        ("step", "화살표를 클릭하거나 방향키를 눌러 페이지를 넘깁니다. 문서를 클릭해도 다음 페이지로 이동합니다."),
        ("laser", "문서의 특정 부분을 가리키려면 '레이저 포인터'를 클릭하거나 L을 누릅니다."),
        ("black", "문서를 잠시 가리려면 '화면 가리기'를 클릭하거나 B를 누릅니다. B를 다시 누르면 문서가 표시됩니다."),
        ("exit", "'전체 화면 종료'를 클릭하거나 Esc를 누릅니다.")],
     ["마우스를 움직이면 화면 아래에 버튼이 표시됩니다.", "다른 페이지로 바로 이동하려면 페이지 번호를 입력한 뒤 Enter를 누릅니다.",
      "문서를 확대하려면 Ctrl 키를 누른 채 마우스 휠을 돌립니다. 확대한 상태에서 문서를 드래그하면 다른 부분을 볼 수 있습니다."]),
    ("레이저 포인터로 가리키기", "laser", [
        ("tool", "도구 모음에서 '레이저 포인터'를 클릭하거나 L을 누릅니다."),
        ("look", "포인터의 색과 크기를 선택합니다."),
        ("here", "문서 위에서 마우스를 움직이면 포인터가 표시됩니다."),
        ("", "레이저 포인터를 끄려면 Esc를 누릅니다.")],
     ["레이저 포인터는 화면에만 표시되며 문서는 변경되지 않습니다."]),
    ("링크 열기와 이전 위치로 돌아가기", "link", [
        ("here", "문서에 있는 링크를 클릭하면 연결된 페이지로 이동합니다."),
        ("back", "링크를 클릭하기 전의 위치로 돌아가려면 '이전 위치로 이동'을 클릭합니다.")],
     ["웹 주소를 클릭하면 확인 창이 표시됩니다. 주소를 확인한 뒤 '열기'를 클릭합니다.",
      "검색하거나 다른 페이지로 이동한 뒤 이전 위치로 돌아가려면 보기 메뉴에서 '이전 위치로 이동'을 선택하거나 Alt+←를 누릅니다."]),
    ("텍스트 입력하기", "text", [
        ("tool", "도구 모음에서 '텍스트'를 클릭합니다."),
        ("style", "글꼴·크기·색을 선택합니다."),
        ("here", "입력할 위치를 클릭하고 내용을 입력합니다.")],
     ["PC에 설치된 글꼴 중 PDF에 포함할 수 있는 글꼴을 사용할 수 있습니다. 글꼴 이름으로 검색할 수 있습니다.", "입력한 텍스트를 이동하려면 원하는 위치로 드래그합니다. 내용을 수정하려면 텍스트를 두 번 클릭합니다."]),
    ("색상 코드 확인 및 복사", "drop", [
        ("tool", "도구 모음에서 '스포이드'를 클릭합니다."),
        ("here", "문서에서 색상을 확인할 위치에 마우스 포인터를 올리면 색상 코드가 표시됩니다."),
        ("codes", "색상 코드를 복사하려면 해당 위치를 클릭합니다. 복사한 코드는 '최근 색상'에 표시됩니다.")],
     ["텍스트나 펜의 색상을 바꾸려면 색상 옆의 스포이드 아이콘을 클릭한 뒤 문서에서 적용할 색상을 선택합니다."]),
    ("도장과 서명 넣기", "stamp", [
        ("tool", "도구 모음에서 '이미지'를 클릭합니다."),
        ("load", "'이미지 불러오기'를 클릭하고 도장이나 서명 이미지를 선택합니다."),
        ("size", "'가로 크기'에 도장이나 서명의 너비를 입력합니다."),
        ("here", "도장이나 서명을 넣을 위치를 클릭합니다.")],
     ["종이에 찍은 도장은 배경을 없애고 넣을 수 있습니다.", "도장 이미지가 없으면 '도장 만들기'를 클릭하고 이름이나 회사명을 입력합니다.",
      "최근 이미지는 목록 순서에 맞는 단축키로 선택할 수 있습니다. 첫 번째 이미지는 Alt+1, 두 번째 이미지는 Alt+2입니다.",
      "여러 페이지에 걸쳐 도장을 찍으려면 삽입 메뉴에서 '간인 찍기'를 선택합니다."]),
    ("본문 편집하기", "line", [
        ("tool", "도구 모음에서 '본문 편집'을 클릭합니다."),
        ("here", "수정할 텍스트를 클릭합니다."),
        ("", "텍스트를 수정한 뒤 Enter를 누릅니다. 편집을 끝내려면 Esc를 누릅니다.")],
     ["편집할 때 텍스트 옆에 표시되는 도구 모음에서 글꼴, 크기, 색을 바꾸거나 텍스트를 굵게 표시할 수 있습니다.", "한 줄만 수정하려면 해당 줄의 텍스트를 마우스 오른쪽 버튼으로 클릭한 뒤 '이 줄 편집'을 선택합니다.", "같은 텍스트를 한꺼번에 바꾸려면 Ctrl+F를 누른 뒤 '모두 바꾸기'를 선택합니다.",
      "표에 행, 열, 셀을 삽입하거나 삭제하려면 표 안을 마우스 오른쪽 버튼으로 클릭한 뒤 '표 편집'에서 원하는 작업을 선택합니다.", "스캔한 문서의 텍스트를 편집하려면 먼저 '텍스트 인식(OCR)'을 실행합니다."]),
    ("형광펜·밑줄·메모 넣기", "notes", [
        ("marker", "형광펜으로 표시하려면 삽입 메뉴에서 '형광펜'을 선택한 뒤 표시할 부분을 드래그합니다."),
        ("under", "밑줄을 그으려면 삽입 메뉴에서 '밑줄'을 선택한 뒤 텍스트를 드래그합니다."),
        ("strike", "취소선을 그으려면 삽입 메뉴에서 '취소선'을 선택한 뒤 텍스트를 드래그합니다."),
        ("note", "삽입 메뉴에서 '메모'를 선택한 뒤 문서에서 메모를 추가할 위치를 클릭합니다."),
        ("write", "작업 패널에 작성자 이름과 메모 내용을 입력합니다. 작성자 이름은 비워 둘 수 있습니다.")],
     ["형광펜은 H, 밑줄은 U, 취소선은 S, 메모는 N을 누릅니다. 텍스트를 먼저 선택한 뒤 U나 S를 눌러 밑줄이나 취소선을 바로 그을 수도 있습니다.",
      "작성자와 작성 시간, 메모 내용을 보려면 문서의 메모 아이콘을 클릭합니다. 메모는 인쇄되지 않습니다.",
      "선이나 도형을 그리려면 삽입 메뉴에서 '펜'이나 '도형'을 선택합니다.",
      "체크 표시는 K, O 표시는 O, X 표시는 X를 누른 다음 문서에서 표시를 넣을 곳을 클릭합니다."]),
    ("입력란 채우기", "fill", [
        ("tool", "도구 모음에서 '입력란 채우기'를 클릭합니다."),
        ("form", "작업 패널에 내용을 입력합니다."),
        ("put", "'문서에 적용'을 클릭합니다."),
        ("here", "문서의 파란색 입력란을 클릭해 내용을 직접 입력할 수도 있습니다.")],
     ["문서를 처음 열면 입력란이 표시되지 않습니다. 항상 표시하려면 보기 메뉴에서 '입력란 항상 표시'를 선택합니다.", "마우스 포인터를 입력란 위에 올리면 오늘 날짜나 이전에 입력한 내용이 추천 항목으로 표시됩니다."]),
    ("지우기·가리기·모자이크", "hide", [
        ("tools", "도구 모음에서 '지우기', '가리기', '모자이크' 중 하나를 클릭합니다."),
        ("erase", "지우기: 지울 영역을 드래그합니다. 해당 영역의 텍스트가 삭제되며 배경색과 표의 선은 유지됩니다."),
        ("mask", "가리기: 가릴 영역을 드래그합니다. 해당 영역이 선택한 색으로 가려집니다."),
        ("color", "가리기에 사용할 색은 작업 패널에서 선택합니다. '주변 배경색'을 선택하면 해당 영역을 주변 배경과 같은 색으로 가립니다."),
        ("mosaic", "모자이크: 모자이크를 적용할 영역을 드래그합니다.")],
     ["'지우기'나 '가리기'를 적용한 영역의 원래 내용은 새로 저장한 파일에 남지 않습니다.", "이미지나 서명이 있는 영역에 '지우기'를 사용하면 해당 영역이 주변 배경색으로 채워집니다.",
      "주민등록번호나 계좌번호에는 '모자이크' 대신 '가리기'를 사용합니다."]),
    ("개인정보 한 번에 가리기", "private", [
        ("menu", "도구 메뉴에서 '개인정보 검색 및 가리기'를 선택합니다."),
        ("list", "검색 결과를 확인한 뒤 가리지 않을 항목의 선택을 해제합니다."),
        ("put", "'선택 항목 가리기'를 클릭합니다.")],
     ["전화번호·주민등록번호·여권번호·운전면허번호·주소 등을 검색할 수 있습니다. 이름은 검색 결과에 표시되지 않으므로 문서에서 직접 확인합니다.", "주소는 처음에 선택되어 있지 않습니다. 가리려면 검색 결과에서 선택합니다.", "저장한 파일을 열어 가려야 할 번호가 남아 있는지 확인합니다."]),
    ("양식으로 문서 만들기", "new", [
        ("list", "양식을 선택합니다. 이름으로 검색할 수도 있습니다."),
        ("input", "내용을 입력합니다."),
        ("view", "저장하기 전에 문서 내용을 확인합니다."),
        ("save", "'PDF로 저장'을 클릭합니다.")],
     ["입력할 내용은 '작성 예시'를 참고합니다.", "양식 없이 시작하려면 '빈 문서로 시작'을 클릭합니다. '자유롭게 배치'를 선택하면 텍스트, 이미지, 도형을 원하는 위치에 놓을 수 있고, 저장한 PDF를 다시 열어도 계속 옮길 수 있습니다.", "제목이나 본문 문장을 바꾸려면 '문구 수정'을, 결재란의 칸 수나 이름을 바꾸려면 '결재란 수정'을 사용합니다.",
      "계약서와 동의서 양식은 참고용입니다. 서명하기 전에 전문가의 검토를 받는 것이 좋습니다."]),
    ("회사 양식 등록하기", "register", [
        ("", "새 문서 창에서 '회사 양식 등록'을 클릭한 뒤 회사에서 쓰는 한글, Word, Excel, PDF 파일을 선택합니다."),
        ("name", "양식 이름을 확인합니다."),
        ("list", "입력란마다 이름과 넣을 내용을 선택합니다. '우리 회사'로 시작하는 항목을 선택하면 등록한 회사 정보가 자동으로 입력됩니다."),
        ("page", "빠진 입력란이 있으면 양식에서 원하는 영역을 드래그해 추가합니다."),
        ("go", "'등록'을 클릭합니다. 등록한 양식은 새 문서 창의 '내 양식'에서 선택할 수 있습니다.")],
     ["이름이 같은 입력란에는 같은 내용이 들어갑니다.", "필요 없는 입력란은 목록에서 선택한 뒤 '선택한 입력란 삭제'를 클릭합니다.", "등록한 양식을 바꾸려면 양식을 선택한 뒤 '양식 수정'을 클릭합니다."]),
    ("명단으로 개인별 문서 만들기", "many", [
        ("pick", "새 문서 창에서 'Excel 명단으로 일괄 생성'을 클릭한 뒤 사람마다 다르게 입력할 항목을 선택합니다."),
        ("give", "'명단 양식 저장 (.xlsx)'을 클릭합니다. 저장한 Excel 파일을 열고 한 행에 한 명씩 입력합니다."),
        ("take", "'작성한 명단 선택'을 클릭한 뒤 명단을 입력한 Excel 파일을 선택합니다."),
        ("go", "생성 버튼을 클릭합니다. 예를 들어 'PDF 3개 생성'을 클릭하면 PDF 파일 3개가 생성됩니다.")],
     ["명단에 입력한 사람마다 PDF 파일이 하나씩 생성됩니다."]),
    ("자주 쓰는 정보 등록하기", "profile", [
        ("", "설정 메뉴에서 '자동 입력 정보 관리'를 선택합니다."),
        ("tabs", "'회사·단체'나 '개인'을 선택합니다."),
        ("form", "내용을 입력합니다."),
        ("save", "'저장'을 클릭합니다.")],
     ["양식을 채울 때 등록한 정보가 자동으로 입력됩니다.", "등록한 정보는 암호화되지 않은 상태로 이 PC에 저장됩니다. 공용 PC에서는 정보 등록을 권장하지 않습니다."]),
    ("페이지 추가·복제·삭제", "sheets", [
        ("pages", "페이지 목록에서 편집할 페이지를 클릭합니다. 여러 페이지를 선택하려면 Ctrl 키를 누른 채 클릭합니다."),
        ("turn", "페이지를 회전하려면 페이지 메뉴에서 '오른쪽으로 회전' 또는 '왼쪽으로 회전'을 선택합니다. 페이지를 삭제하려면 페이지 메뉴에서 '이 페이지 삭제'를 선택합니다. 여러 페이지를 선택하면 메뉴에 페이지 수가 표시됩니다."),
        ("copy", "페이지를 복제하려면 페이지 메뉴에서 '이 페이지 복제'를 선택하거나 Ctrl+D를 누릅니다."),
        ("add", "페이지를 추가하려면 페이지 메뉴에서 '빈 페이지 삽입', '파일 삽입', '표지 삽입' 중 하나를 선택합니다."),
        ("extract", "선택한 페이지를 새 파일로 저장하려면 페이지 메뉴에서 '이 페이지 추출'을 선택합니다.")],
     ["페이지 목록에서도 페이지를 회전하거나 복제, 삭제, 추출할 수 있습니다. 원하는 페이지를 마우스 오른쪽 버튼으로 클릭한 뒤 메뉴에서 작업을 선택합니다.",
      "책을 펼쳐 스캔한 문서에서 한 장에 들어 있는 두 페이지를 나누려면 페이지 메뉴에서 '펼친 페이지를 반으로 나누기'를 선택합니다.",
      "스캔한 문서의 빈 페이지를 한꺼번에 삭제하려면 페이지 메뉴에서 '빈 페이지 삭제'를 선택합니다. 페이지를 같은 크기로 맞추려면 '페이지 크기 맞추기'를 선택합니다."]),
    ("페이지 자르기", "crop", [
        ("", "페이지 메뉴에서 '페이지 자르기'를 선택합니다."),
        ("frame", "문서에서 남길 영역을 드래그해 선택합니다. 선택 영역의 테두리나 모서리를 드래그하면 크기를 조절할 수 있습니다."),
        ("edges", "잘라 낼 여백의 크기를 직접 입력할 수도 있습니다."),
        ("fit", "내용이 없는 여백만 잘라 내려면 '내용에 맞추기'를 클릭합니다."),
        ("which", "'적용할 페이지'를 선택합니다."),
        ("go", "'자르기'를 클릭합니다.")],
     ["잘라 낸 부분은 저장한 파일에 남지 않습니다."]),
    ("다른 파일의 페이지로 바꾸기", "swap", [
        ("", "페이지 목록에서 바꿀 페이지를 선택합니다."),
        ("", "페이지 메뉴에서 '다른 파일의 페이지로 바꾸기'를 선택한 뒤 가져올 파일을 선택합니다."),
        ("old", "현재 문서에서 바꿀 페이지를 확인합니다."),
        ("new", "가져올 페이지의 번호를 입력합니다."),
        ("go", "'바꾸기'를 클릭합니다.")],
     ["여러 페이지를 지정하려면 '1-3, 5'와 같이 입력합니다.", "바꿀 페이지 수와 가져올 페이지 수가 달라도 됩니다."]),
    ("머리글 및 바닥글 삽입", "header", [
        ("", "페이지 메뉴에서 '머리글 및 바닥글 삽입'을 선택합니다."),
        ("text", "머리글이나 바닥글에서 원하는 위치의 입력란에 내용을 입력합니다."),
        ("adds", "페이지 번호나 날짜를 추가하려면 해당 버튼을 클릭합니다."),
        ("look", "글꼴, 크기, 적용할 페이지 등을 설정합니다."),
        ("view", "미리 보기에서 결과를 확인합니다."),
        ("go", "'삽입'을 클릭합니다.")],
     ["페이지 번호만 넣으려면 페이지 메뉴에서 '페이지 번호 삽입'을 선택합니다."]),
    ("페이지 분할 및 병합", "desk", [
        ("", "페이지 메뉴에서 '페이지 분할 및 병합'을 선택합니다."),
        ("add", "'파일 추가'를 클릭하고 합칠 파일을 선택합니다."),
        ("grid", "페이지를 드래그해 순서를 바꿉니다."),
        ("cut", "파일을 나누려면 새 파일의 첫 페이지로 사용할 페이지를 선택한 뒤 '여기서 분할'을 클릭합니다."),
        ("save", "'저장'을 클릭합니다.")],
     ["선택한 페이지를 목록에서 제외하려면 '목록에서 제거'를 클릭합니다. 원본 파일은 변경되지 않습니다."]),
    ("요랑이 PDF 도구 사용하기", "mini", [
        ("", "시작 메뉴나 바탕 화면에서 '요랑이 PDF 도구'를 실행합니다."),
        ("kind", "병합·추출·분할·변환 등 원하는 작업을 선택합니다."),
        ("files", "파일을 끌어다 놓거나 '파일 추가'를 클릭해 파일을 선택합니다."),
        ("set", "작업에 필요한 내용을 입력합니다."),
        ("where", "새 파일을 다른 폴더에 저장하려면 '폴더 변경'을 클릭합니다."),
        ("go", "'추출'이나 '병합'처럼 작업 이름이 표시된 버튼을 클릭합니다.")],
     ["새 파일은 원본과 같은 폴더에 저장되며 원본 파일은 변경되지 않습니다.",
      "파일 탐색기에서 여러 파일을 선택한 뒤 마우스 오른쪽 버튼으로 클릭하고 '보내기'에서 '요랑이 PDF 도구'를 선택해도 됩니다.",
      "ZIP 파일의 압축을 풀어 사용하는 경우에는 도구 메뉴에서 '요랑이 PDF 도구 열기'를 선택합니다."]),
    ("스캔한 문서의 텍스트 인식하기", "scan", [
        ("note", "스캔한 문서를 열고 '텍스트 인식(OCR)'을 클릭합니다."),
        ("", "텍스트 인식이 완료되면 텍스트를 검색하거나 복사할 수 있습니다. 필요한 부분은 수정할 수도 있습니다.")],
     ["텍스트 인식 안내가 표시되지 않으면 도구 메뉴에서 '텍스트 인식(OCR)'을 선택합니다.", "숫자가 잘못 인식될 수 있으므로 금액과 번호는 원본과 비교해 확인합니다.",
      "누런 배경이나 그림자를 없애려면 페이지 메뉴에서 '스캔 화질 보정'을 선택합니다.", "필요한 부분만 이미지나 텍스트로 복사하려면 도구 모음에서 '부분 캡처'를 클릭한 뒤 복사할 영역을 드래그합니다."]),
    ("인쇄하기", "print", [
        ("printer", "사용할 프린터를 선택하고 인쇄 매수를 입력합니다."),
        ("scale", "배율을 선택하거나 10%~400% 범위에서 직접 지정합니다."),
        ("arrange", "용지 한 장에 여러 페이지를 배치하거나 소책자로 인쇄하려면 '한 장당 페이지 수' 설정을 변경합니다."),
        ("sheet", "인쇄 결과를 미리 확인합니다."),
        ("go", "'인쇄'를 클릭합니다.")], []),
    ("PowerPoint 저장, 이미지 저장, PDF 압축", "export", [
        ("ppt", "발표 자료로 편집하려면 내보내기 메뉴에서 'PowerPoint로 저장'을 선택합니다. PowerPoint에서 텍스트와 사진을 옮기거나 편집할 수 있으며, 선과 도형은 배경 이미지에 포함됩니다."),
        ("compress", "파일 크기를 줄이려면 내보내기 메뉴에서 'PDF 압축'을 선택합니다."),
        ("images", "페이지를 JPG나 PNG로 저장하려면 내보내기 메뉴에서 '페이지를 이미지로 저장'을 선택합니다."),
        ("scanned", "도장이나 서명을 넣은 문서를 인쇄 후 스캔한 것처럼 저장하려면 내보내기 메뉴에서 '스캔한 것처럼 저장'을 선택합니다."),
        ("photos", "문서에서 이미지만 따로 저장하려면 내보내기 메뉴에서 '문서 내 이미지 저장'을 선택합니다.")],
     ["이미지 하나만 저장하려면 해당 이미지를 마우스 오른쪽 버튼으로 클릭한 뒤 '이미지로 저장'을 선택합니다."]),
    ("기본 PDF 프로그램으로 설정하기", "settings", [
        ("default", "설정 메뉴에서 '기본 PDF 프로그램으로 설정'을 선택합니다."),
        ("", "Windows 설정이 열리면 '.pdf'에 연결된 앱을 클릭한 뒤 '요랑이 PDF'를 선택합니다.")],
     ["기본 프로그램을 변경하지 않고 PDF 파일을 열려면 해당 파일을 마우스 오른쪽 버튼으로 클릭한 뒤 '연결 프로그램'에서 '요랑이 PDF'를 선택합니다.",
      "화면을 어둡게 바꾸려면 보기 메뉴에서 '화면 모드'를 선택하고 '다크 모드'를 클릭합니다.",
      "문서 위쪽에 뜨는 안내의 표시 시간을 바꾸거나 안내를 끄려면 설정 메뉴에서 '안내 표시 시간'을 선택합니다."]),
]
# contents groups and the first title of each group
PARTS = {"설치하기": "시작하기", "문서 배율과 보기 방식 바꾸기": "문서 보기", "텍스트 입력하기": "문서 편집", "지우기·가리기·모자이크": "개인정보 보호",
         "양식으로 문서 만들기": "새 문서 만들기", "페이지 추가·복제·삭제": "페이지 편집", "스캔한 문서의 텍스트 인식하기": "텍스트 인식·인쇄·내보내기", "기본 PDF 프로그램으로 설정하기": "프로그램 관리"}
LAST = [("그 밖의 기능", [
            "문서에 있는 이미지 옮기기: 이미지를 클릭한 뒤 드래그합니다. 모서리를 드래그하면 크기가 바뀌고, 작업 패널에서 회전, 바꾸기, 삭제, 저장을 할 수 있습니다.",
            "형광펜 지우기: 잘못 그은 부분을 반대 방향으로 다시 그으면 지워집니다.",
            "양식의 배치 바꾸기: 새 문서 창의 미리 보기에서 제목이나 주소 등을 드래그하면 인쇄 위치가 바뀝니다. 표에 항목을 넣으려면 '항목 추가'를 클릭합니다.",
            "서명 그리기: 삽입 메뉴에서 '서명 그리기'를 선택한 뒤 마우스나 펜으로 서명합니다.",
            "검색한 텍스트 모두 가리기: '찾기 및 바꾸기'에서 텍스트를 검색한 뒤 '모두 가리기'를 클릭합니다.",
            "신분증 사본: 새 문서 창에서 '신분증 사본'을 선택하고 사진을 불러옵니다. 저장하기 전에 주민등록번호 뒷자리가 가려졌는지 확인합니다.",
            "명패·이름표·라벨: 추천 크기 중에서 선택하거나 '직접 입력'을 선택해 크기를 입력합니다.",
            "파일 복사: 파일 메뉴에서 '파일 복사'를 선택한 뒤 메신저나 메일에 붙여넣습니다.",
            "언어 변경: 설정 메뉴에서 '언어 (Language)'를 선택합니다. 한국 서류 양식은 한국어에서만 표시됩니다."]),
        ("프로그램 제거하기", ["Windows 설정에서 '앱'을 열고 '요랑이 PDF'를 찾아 '제거'를 클릭합니다.", "등록한 정보와 도장 이미지도 삭제하려면 프로그램 제거 중 표시되는 확인 창에서 '예'를 클릭합니다.",
                          "ZIP 파일의 압축을 풀어 사용한 경우에는 설정 메뉴에서 '연결 프로그램에 표시'를 해제합니다. 프로그램을 종료한 뒤 압축을 푼 폴더를 삭제합니다."]),
        ("버전 확인과 문의", ["설정 메뉴에서 '프로그램 정보'를 선택하면 현재 버전을 확인할 수 있습니다.", "오류 신고나 건의 사항은 '프로그램 정보'에 있는 GitHub Issues 링크를 클릭해 남기세요."]),
        ("개인정보", ["요랑이 PDF는 문서와 입력한 내용을 사용 중인 PC에서만 처리하며 인터넷으로 전송하지 않습니다.", "다른 사람의 도장이나 서명을 사용하려면 당사자의 허락을 받아야 합니다."]),
        ("라이선스", ["요랑이 PDF는 GNU AGPL 3.0 라이선스에 따라 배포되는 무료 프로그램입니다.", "수정한 프로그램을 배포할 때는 수정한 소스 코드도 함께 공개해야 합니다.",
                   "수정한 버전임을 표시해야 하며, '요랑이 PDF' 이름과 로고는 사용할 수 없습니다.",
                   "소스 코드와 공개 소프트웨어 목록은 프로그램 폴더의 '소스코드'와 '라이선스' 폴더에 있습니다."])]


# ---------- screen capture ----------
def stage():
    """Prepare for capture. Use an empty folder so info registered on this PC does not appear, and pretend there is a large screen so long menus are not cut off."""
    here = Path(tempfile.mkdtemp())
    (here / "screen.json").write_text(json.dumps({"screens": [{"name": "big", "x": 0, "y": 0, "width": 4800, "height": 3600, "logicalDpi": 96, "logicalBaseDpi": 96, "dpr": 1}]}), "utf-8")
    os.chdir(here)  # the settings file path cannot contain the drive letter colon
    os.environ.update(YORANG_DATA=str(here), QT_QPA_PLATFORM="offscreen:configfile=screen.json", QT_SCALE_FACTOR="2")


class Shot:
    """A captured screen and the spots to number. Coordinates exclude display scaling."""

    def __init__(self, w, crop=None):
        from PySide6.QtCore import QRect
        self.w, self.r, self.at, self.image = w, crop or QRect(0, 0, w.width(), w.height()), {}, w.grab()

    def mark(self, name, w, dx=0, dy=0, at="left"):
        """Put a number at the left middle of w (top left if at is top, inside top if in, top or bottom middle for above and below). w is a widget or (x, y)."""
        from PySide6.QtCore import QPoint
        if isinstance(w, tuple):
            x, y = w
        else:
            p, wide, high = w.mapTo(self.w, QPoint(0, 0)), w.width(), w.height()
            x, y = {"left": (-10, high / 2), "top": (0, 0), "in": (18, 18), "above": (wide / 2, -10), "below": (wide / 2, high + 10)}[at]
            x, y = p.x() + x, p.y() + y
        self.at[name] = x + dx - self.r.x(), y + dy - self.r.y()
        return self

    def paste(self, w, x, y):
        """Paste separately floating windows, such as an open menu, onto the capture."""
        from PySide6.QtGui import QPainter, QPen, QColor
        p = QPainter(self.image)
        p.drawPixmap(x, y, w.grab())
        p.setPen(QPen(QColor("#b5bfca"), 1))
        p.drawRect(x, y, w.width(), w.height())
        p.end()
        return self

    def png(self):
        from PySide6.QtCore import QBuffer, QRect
        k = self.image.devicePixelRatio()
        im, b = self.image.copy(QRect(*(round(v * k) for v in self.r.getRect()))).toImage(), QBuffer()
        b.open(QBuffer.WriteOnly)
        im.save(b, "PNG")
        from PIL import Image
        out = io.BytesIO()
        Image.open(io.BytesIO(bytes(b.data()))).convert("RGB").quantize(256, dither=Image.Dither.NONE).save(out, "PNG", optimize=True)
        return out.getvalue()


def seal():
    """Example stamp."""
    from app import tourdoc
    return tourdoc.stamp()


def plan():
    """Presentation used to show the view options and full screen. The table of contents has links."""
    import pymupdf as fitz
    ink, sub, blue, pale = (.12, .16, .2), (.42, .47, .53), (.16, .39, .68), (.82, .88, .95)
    names, files, d = ["시장 현황", "판매 계획", "추진 일정"], [truetype(ROOT / f"app/assets/fonts/Pretendard-{n}.otf", Path(__file__).read_text("utf-8")) for n in ("Regular", "Bold")], fitz.open()
    fonts = [fitz.Font(fontfile=f) for f in files]

    def text(p, x, y, t, size=22, bold=0, color=ink, mid=False):
        p.insert_text((x - fonts[bold].text_length(t, size) / 2 * mid, y), t, fontname=f"F{bold}", fontsize=size, color=color)
    for i in range(5):
        p = d.new_page(width=960, height=540)
        for k, f in enumerate(files):
            p.insert_font(f"F{k}", f)
        if i > 1:
            text(p, 70, 92, names[i - 2], 34, 1)
            text(p, 890, 505, str(i + 1), 14, color=sub, mid=True)
    text(d[0], 90, 270, "2027년 사업 계획", 52, 1)
    text(d[0], 92, 318, "가나다 주식회사", 24, color=sub)
    text(d[1], 70, 92, "목차", 34, 1)
    for i, t in enumerate(names):
        y = 190 + 74 * i
        text(d[1], 74, y, f"{i + 1}. {t}", 28, color=blue)
        text(d[1], 890, y, str(i + 3), 24, color=sub, mid=True)
        d[1].draw_line((74, y + 20), (890, y + 20), color=pale)
        d[1].insert_link({"kind": fitz.LINK_GOTO, "from": fitz.Rect(70, y - 34, 890, y + 16), "page": i + 2, "to": fitz.Point(0, 0)})
    text(d[2], 70, 140, "연간 판매량 (천 개)", 18, color=sub)
    for i, (t, v) in enumerate((("2023년", 62), ("2024년", 74), ("2025년", 88), ("2026년", 103))):
        x = 190 + 190 * i
        d[2].draw_rect(fitz.Rect(x - 45, 440 - v * 2.4, x + 45, 440), color=None, fill=blue if i == 3 else pale)
        text(d[2], x, 428 - v * 2.4, str(v), 20, 1, mid=True)
        text(d[2], x, 470, t, 18, color=sub, mid=True)
    text(d[3], 70, 140, "분기별 목표 (천 개)", 18, color=sub)
    for i, (t, v) in enumerate((("1분기", 24), ("2분기", 28), ("3분기", 31), ("4분기", 37))):
        y = 200 + 72 * i
        text(d[3], 72, y + 7, t, 20)
        d[3].draw_rect(fitz.Rect(170, y - 18, 170 + v * 16, y + 18), color=None, fill=blue if i == 3 else pale)
        text(d[3], 186 + v * 16, y + 7, str(v), 20, 1)
    for i, (t, v) in enumerate((("1월", "신제품 출시"), ("4월", "대리점 모집"), ("7월", "온라인 판매 시작"), ("10월", "다음 해 계획 수립"))):
        y = 190 + 74 * i
        text(d[4], 74, y, t, 24, 1, blue)
        text(d[4], 190, y, v, 24)
    return d.tobytes()


def shots():
    """One Shot per screen name."""
    import pymupdf as fitz
    from PySide6.QtCore import QPoint, QPointF, QRect, Qt
    from PySide6.QtPrintSupport import QPrinterInfo
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QComboBox, QDoubleSpinBox, QListWidget, QPlainTextEdit, QPushButton
    from app import blanks, engine as en, forms, library, samples
    from app.engine import Picture, Text
    from app.ui import theme
    from app.ui.full import Show
    from app.ui import home
    from app.ui.home import Recent, Tile
    home.who = lambda: "홍길동"  # keep the author's name out of the guide pictures
    from app.ui.main import Color, Document, MainWindow
    from app.ui.formreg import Register
    from app.ui.newdoc import Many, NewDocument
    from app.ui.pages import Desk
    from app.ui.printing import PrintDialog
    from app.ui.tools import Headers, Profile, SwapPages
    from app.ui.widgets import Fields
    app = QApplication.instance() or QApplication([])
    theme.setup(app)
    QPrinterInfo.availablePrinterNames = staticmethod(lambda: ["내 프린터"])
    QPrinterInfo.defaultPrinterName = staticmethod(lambda: "내 프린터")
    fs, out, wait, png = {f["id"]: f for f in forms.FORMS}, {}, QTest.qWait, seal()
    make = lambda k, **v: forms.make(fs[k], {**samples.values(fs[k]), **v})
    find = lambda w, text, kind=QPushButton: next(b for b in w.findChildren(kind) if b.text().strip() == text and b.isVisible())

    def window(data=None, name="", w=1180, h=720, side=True, panel=True):
        """With side and panel False, collapse the page list and task panel to show the document larger."""
        m = MainWindow()
        m.resize(w, h)
        m.show()
        m.screen_mode("light")
        m.view.spotted.disconnect()  # leave the notice about detected fields out of the capture
        if data:
            m.show_doc(Document(data, name=name))
            m.side.setVisible(side)
            m.panel.setVisible(panel)
            m._arrows()
            wait(250)
            m.view.fit()
        wait(150)
        return m

    def done(m):
        if m.doc:
            m.doc.keep_as_saved()
            m.doc.extra.clear()
        m.hide()

    def spot(m, page, x, y, dx=0):
        """Convert document coordinates to window coordinates. dx is pixels to shift right from there."""
        p = m.view.viewport().mapTo(m, m.view.mapFromScene(m.view.pages[page].mapToScene(QPointF(x, y))))
        return p.x() + dx, p.y()

    def where(m, text, page=0, n=0):
        with en.opened(m.doc.data) as d:
            return d[page].search_for(text)[n]

    def drag(m, a, b):
        """Drag from a to b on the first page."""
        a, b = (m.view.mapFromScene(m.view.pages[0].mapToScene(QPointF(*p))) for p in (a, b))
        QTest.mousePress(m.view.viewport(), Qt.LeftButton, Qt.NoModifier, a)
        QTest.mouseMove(m.view.viewport(), (a + b) / 2)
        QTest.mouseMove(m.view.viewport(), b)
        QTest.mouseRelease(m.view.viewport(), Qt.LeftButton, Qt.NoModifier, b)
        wait(60)

    def trail(laser, x, y, dx):
        """Laser pointer having moved to (x, y) from dx away."""
        laser.off()
        for i in range(25):
            k = 1 - i / 24
            laser.aim(QPointF(x + dx * k, y - 60 * k * k))

    def look_at(m, x, y):
        m.view.centerOn(m.view.pages[0].mapToScene(QPointF(x, y)))
        wait(80)

    def menu(m, title):
        """A menu shown open. Returns the menu together with its position."""
        a = next(a for a in m.menuBar().actions() if a.text() == title)
        q, r = a.menu(), m.menuBar().actionGeometry(a)
        q.popup(QPoint(0, 0))
        wait(60)
        return q, r.left(), r.bottom() + 1

    def row(q, key, m, x, y):
        r = q.actionGeometry(m.acts[key])
        return x - 4, y + r.center().y()

    # start screen; recent documents show example file names
    here = Path(tempfile.mkdtemp())
    for n in ("견적서", "차용증", "회의록"):
        (here / f"{n}.pdf").write_bytes(b"%PDF-1.7")
    library.Settings().set("recent", [str(here / f"{n}.pdf") for n in ("견적서", "차용증", "회의록")])
    m = window()
    wait(3000)  # until all form thumbnails appear
    s = Shot(m)
    s.mark("open", find(m, "파일 열기"), 14)
    s.mark("recent", m.findChildren(Recent)[0], 4).mark("forms", m.findChildren(Tile)[0], at="top", dx=8, dy=8)
    out["home"] = s
    done(m)

    # screen layout
    m = window(make("estimate"), "견적서", 1400, 820)
    s = Shot(m)
    last = m.menuBar().actionGeometry(m.menuBar().actions()[-1])
    s.mark("tabs", m.strip.tabs[-1], at="in", dx=170).mark("menu", (last.right() + 14, m.menuBar().mapTo(m, last.center()).y())).mark("tools", m.tool_btns["marker"], at="below").mark("paging", m.steps[0], -4).mark("pages", m.thumbs, at="in").mark("paper", spot(m, 0, 60, 120)).mark("panel", m.panel, at="in", dx=84, dy=2).mark("save", m.print_btn, -4)
    out["whole"] = s

    # document tabs
    m = window(make("estimate"), "견적서", 1180, 560)
    m.view.add([Text(0, 60, 60, "수정", "맑은 고딕", 11)])
    for k, name in (("loan", "차용증"), ("minutes", "회의록")):
        m.show_doc(Document(make(k), name=name))
        m.doc.keep_as_saved()
    m._changed()
    wait(900)
    s = Shot(m, QRect(0, 0, 1180, 260))
    ts = m.strip.tabs
    s.mark("plus", m.strip.plus, at="below", dy=6).mark("tab", ts[1], at="in", dx=100, dy=22).mark("dot", (ts[0].x() + ts[0].width() - 19, 62)).mark("shut", (ts[-1].x() + ts[-1].width() - 19, 62))
    out["tabs"] = s
    done(m)

    # tool window
    from app.ui.mini import Mini
    for n, k in (("견적서", "estimate"), ("차용증", "loan")):
        (here / f"{n}.pdf").write_bytes(make(k))
    w = Mini([str(here / "견적서.pdf"), str(here / "차용증.pdf")])
    w.show()
    w.kinds.setCurrentRow(list(w.ways).index("extract"))
    w._work()
    w.ext_pages.setText("1")
    wait(150)
    s = Shot(w)
    s.mark("kind", w.name, w.name.width() + 24).mark("files", w.files.list, at="in", dx=90, dy=26).mark("set", w.ext_pages, 60).mark("where", find(w, "폴더 변경"), -4).mark("go", w.go, -4)
    out["mini"] = s
    w.close()

    # saving
    m = window(make("estimate"), "견적서", 1600, 720)
    q = m.save_btn.menu()
    q.popup(QPoint(0, 0))
    wait(60)
    p = m.save_btn.mapTo(m, QPoint(0, 0))
    x, y = min(p.x(), m.width() - q.width() - 8), p.y() + m.save_btn.height() + 1
    left = m.steps[0].mapTo(m, QPoint(0, 0)).x() - 16
    s = Shot(m, QRect(left, 0, m.width() - left, 330)).paste(q, x, y)
    s.mark("save", m.save_btn, m.save_btn.width() // 2 - 8, -4, "top").mark("save_as", (x - 4, y + q.actionGeometry(m.acts["save_as"]).center().y()))
    out["save"] = s
    q.hide()
    done(m)

    # Export menu, Settings menu
    m = window(make("estimate"), "견적서", 980, 580)
    q, x, y = menu(m, "내보내기")
    s = Shot(m).paste(q, x, y)
    for k in ("ppt", "compress", "images", "scanned", "photos"):
        s.mark(k, row(q, k, m, x, y))
    out["export"] = s
    q.hide()
    q, x, y = menu(m, "설정")
    s = Shot(m).paste(q, x, y)
    s.mark("default", row(q, "default", m, x, y))
    out["settings"] = s
    q.hide()
    done(m)

    # View menu
    deck = plan()
    m = window(deck, "사업 계획", 1180, 760)
    m.view.go(2)
    m.two_pages(single=True)
    m.acts["single"].setChecked(True)
    wait(300)
    q, x, y = menu(m, "보기")
    s = Shot(m).paste(q, x, y)
    for k, a in (("fit", "fit_w"), ("real", "real"), ("single", "single"), ("two", "two"), ("hand", "hand")):
        s.mark(k, row(q, a, m, x, y))
    out["view"] = s
    q.hide()
    m.two_pages(single=False)  # the view mode is saved, so restore it for the next screen

    # full screen
    w = Show(deck, [[n] for n in range(5)], 3, m.store, m)
    w.resize(1180, 664)
    w.show()
    w.bar.show()
    w.toggle_laser()
    wait(150)
    trail(w.laser, 905, 424, 150)
    s = Shot(w)
    for k, b in (("step", w.back_btn), ("laser", w.laser_btn), ("black", w.black_btn), ("exit", w.exit_btn)):
        s.mark(k, b, at="above")
    out["show"] = s
    w.close()
    done(m)

    # laser pointer
    m = window(deck, "사업 계획", 1000, 600, side=False)
    m.view.go(2)
    m.tool("laser")
    wait(200)
    x, y = spot(m, 2, 705, 176)
    v = m.view.viewport().mapTo(m, QPoint(0, 0))
    trail(m.view.laser, x - v.x(), y - v.y(), -150)
    s = Shot(m)
    s.mark("tool", m.laser_btn, at="above").mark("look", m.panel.findChildren(Color)[0], -5).mark("here", (x - 12, y + 28))
    out["laser"] = s
    done(m)

    # links; with a separate cover and two-page view, the contents and the linked page show together
    m = window(deck, "사업 계획", 1180, 620, side=False, panel=False)
    m.two_pages(True, True)
    m.view.go(1)
    m.follow_link((2, 0))
    wait(300)
    s = Shot(m)
    s.mark("here", spot(m, 1, 70, 182, -14)).mark("back", m.toast_btn, at="above", dy=-6)
    out["link"] = s
    m.two_pages(False, False)
    done(m)

    # text
    m = window(make("receipt"), "영수증", 1000, 640, side=False)
    m.tool("text")
    r = where(m, "위 금액을")
    m.view.add([Text(0, r.x0, r.y1 + 24, "2026년 12월 24일 현금으로 받음", "맑은 고딕", 13, "#1f3fae")])
    m.view.show_items([])
    m.tool("text")
    wait(80)
    s = Shot(m)
    s.mark("tool", m.tool_btns["text"], at="below").mark("style", m.panel.findChildren(QComboBox)[0], 130, -2, "top").mark("here", spot(m, 0, r.x0, r.y1 + 33, -14))
    out["text"] = s
    done(m)

    # eyedropper
    with fitz.open() as d:
        p = d.new_page(width=595, height=842)
        for i, c in enumerate(("#1d5bbf", "#ebc00d", "#d92d20", "#0b7a4b", "#7a4bb5", "#e07b1a")):
            p.draw_rect(fitz.Rect(95 + 140 * (i % 3), 150 + 130 * (i // 3), 215 + 140 * (i % 3), 260 + 130 * (i // 3)), color=None, fill=en.rgb(c))
        m = window(d.tobytes(), "색상표", 1000, 640)
    m.note.hide()
    m.store.set("colors", ["#0B7A4B", "#1D5BBF", "#D92D20"])
    m.tool("drop")
    wait(80)
    x, y = spot(m, 0, 300, 205)
    v = m.view.viewport().mapTo(m, QPoint(0, 0))
    m.view._look_color(QPoint(int(x - v.x()), int(y - v.y())))
    wait(60)
    s = Shot(m)
    s.mark("tool", m.tool_btns["drop"], at="below").mark("here", (x, y)).mark("codes", find(m.panel, "#0B7A4B"), 0)
    out["drop"] = s
    done(m)

    # stamp
    m = window(make("estimate"), "견적서", 1000, 640, side=False)
    library.remember_image(m.store, png, "예시 도장", 18, True)
    m.tool("image")
    m.use_image(library.recent_images(m.store)[0])
    r = where(m, "(인)")
    k = 18 / 25.4 * 72
    m.view.add([Picture(0, (r.x0 + r.x1 - k) / 2, (r.y0 + r.y1 - k) / 2, k, k, png, stamp=True)])
    m.tool("image")
    look_at(m, r.x0, r.y0 + 60)
    s = Shot(m)
    s.mark("tool", m.tool_btns["image"], at="below").mark("load", find(m.panel, "이미지 불러오기"), 0).mark("size", m.panel.findChildren(QDoubleSpinBox)[0], 110, -2, "top").mark("here", spot(m, 0, (r.x0 + r.x1 - k) / 2, (r.y0 + r.y1) / 2, -12))
    out["stamp"] = s
    done(m)

    # editing page content
    vp, at = lambda: m.view.viewport(), lambda x, y: m.view.mapFromScene(m.view.pages[0].mapToScene(QPointF(x, y)))
    m = window(make("notice"), "공지", 1000, 640, side=False)
    with en.opened(m.doc.data) as d:
        spans = [l for b in d[0].get_text("dict")["blocks"] for l in b.get("lines", ()) if len("".join(x["text"] for x in l["spans"])) > 14]
    r = fitz.Rect(spans[min(2, len(spans) - 1)]["bbox"])
    look_at(m, 300, r.y0)
    m.tool("body")
    QTest.mouseClick(vp(), Qt.LeftButton, Qt.NoModifier, at((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2))
    wait(150)
    s = Shot(m)
    s.mark("tool", m.tool_btns["body"], at="below").mark("here", spot(m, 0, r.x0, (r.y0 + r.y1) / 2, -16))
    out["line"] = s
    m.view.close_editor()
    done(m)

    # highlighter, underline, strikethrough, note
    m = window(make("notice"), "공지", 1000, 640, side=False)
    rows = [where(m, t) for t in ("2027년 1월 16일 (토) 오전 10시 ~ 오후 3시", "임직원과 가족(직원 1명당 가족 4명까지)", "무료(점심 제공)", "편한 복장과 운동화")]
    look_at(m, 300, rows[0].y0 + 120)
    for r, kind in zip(rows, ("marker", "under", "strike")):
        m.tool(kind)
        drag(m, (r.x0 + 1, (r.y0 + r.y1) / 2), (r.x1 - 1, (r.y0 + r.y1) / 2))
    m.tool("note")
    r = rows[3]
    QTest.mouseClick(vp(), Qt.LeftButton, Qt.NoModifier, at(r.x1 + 24, (r.y0 + r.y1) / 2))
    memo = m.panel.findChild(QPlainTextEdit)
    memo.setPlainText("준비물이 바뀌었는지 확인하기")
    memo.clearFocus()
    wait(150)
    s = Shot(m)
    for k, r in zip(("marker", "under", "strike"), rows):
        s.mark(k, spot(m, 0, r.x0, (r.y0 + r.y1) / 2, -14))
    r = rows[3]
    s.mark("note", spot(m, 0, r.x1 + 24, (r.y0 + r.y1) / 2, 28)).mark("write", memo, at="top", dx=130, dy=-2)
    out["notes"] = s
    done(m)

    # filling fields
    m = window(forms.make(fs["receipt"], forms.blank_values(fs["receipt"], library.Vault())), "영수증", 1180, 760)
    m.fill_panel()
    wait(200)
    form = m.panel.findChildren(Fields)[0]
    for k, v in (("금액", "150,000원"), ("내용", "사무용 의자 3개 대금"), ("발행인", "홍길동"), ("연락처", "010-0000-0000")):
        if k in form.w:
            form.put(k, v)
    m.vault.set("keep", False)  # keep it from asking whether to save the entered content
    m.put_fill()
    wait(300)
    b, form = m.view.blanks[0][0], m.panel.findChildren(Fields)[0]
    m.toast.hide()
    s = Shot(m)
    s.mark("tool", m.fill_btn, at="below").mark("form", next(iter(form.w.values())), -2).mark("put", find(m.panel, "문서에 적용"), 2).mark("here", spot(m, 0, b.rect[0] - 14, (b.rect[1] + b.rect[3]) / 2))
    out["fill"] = s
    done(m)

    # erase, cover, mosaic
    m = window(make("loan"), "차용증", 1180, 760)
    m.view.mask_color = "#000000"  # make the covered area stand out
    with en.opened(m.doc.data) as d:
        three = [d[0].search_for(t)[0] for t in ("연 5%", "000-000-000000", "2027년 12월 23일")]
    look_at(m, 300, (three[0].y0 + three[-1].y1) / 2)
    for r, kind in zip(three, ("erase", "mask", "mosaic")):
        m.tool(kind)
        drag(m, (r.x0 - 3, r.y0 - 2), (r.x1 + 3, r.y1 + 2))
    m.tool("mask")
    m.view.show_items([])
    wait(100)
    s = Shot(m)
    s.mark("tools", m.tool_btns["mask"], at="below").mark("color", find(m.panel, "주변 배경색"), 2)
    for k, r in zip(("erase", "mask", "mosaic"), three):
        s.mark(k, spot(m, 0, {"erase": r.x0 + 12, "mask": (r.x0 + r.x1) / 2, "mosaic": r.x1 + 15}[k], (r.y0 + r.y1) / 2))
    out["hide"] = s
    done(m)

    # personal info search
    m = window(make("loan"), "차용증", 1180, 760)
    m.find_private()
    wait(150)
    found = m.panel.findChildren(QListWidget)[0]
    q, x, y = menu(m, "도구")
    s = Shot(m).paste(q, x, y)
    s.mark("menu", row(q, "private", m, x, y)).mark("list", found, at="top", dx=-8, dy=22).mark("put", find(m.panel, "선택 항목 가리기"), 2)
    out["private"] = s
    q.hide()
    done(m)

    # new document
    m = window()
    n = NewDocument(m, m.vault, m.store, "career")
    n.resize(1180, 760)
    n.show()
    n._use_sample()
    wait(900)
    s = Shot(n)
    s.mark("list", n.search, at="in", dx=132, dy=-2).mark("input", next(iter(n.fields.w.values())), -4).mark("view", n.sheet, at="in", dy=20).mark("save", find(n, "PDF로 저장"), at="above", dy=2)
    out["new"] = s

    # registering a company form
    leave = next(f for f in forms.FORMS if f["id"] == "leave")
    data = forms.make(leave, forms.blank_values(leave, m.vault))
    r = Register(n, data, "우리 회사 휴가신청서", blanks.for_form(data))
    r.resize(1120, 760)
    r.show()
    wait(200)
    s = Shot(r)
    s.mark("name", r.name, at="in", dx=200).mark("list", r.list, at="top", dx=-8, dy=20).mark("page", r.sheet, at="in", dy=20).mark("go", find(r, "등록"), at="above", dy=2)
    out["register"] = s
    r.done(0)

    # creating from a roster
    n._fill_tree("award")
    n._use_sample()
    wait(300)
    d = Many(n, n.form, {**n.fields.values(), **{f.key: "대표이사" for f in n.form["fields"] if f.label == "대표자 직함"}}, "맑은 고딕", None, 18, {})
    d.resize(820, 640)
    d.rows = [(i + 2, {"번호": f"제2026-{i + 1}호", "성명": a, "소속": b}) for i, (a, b) in enumerate((("홍길동", "총무팀"), ("김하나", "영업팀"), ("이두리", "개발팀")))]
    d.show()
    d._plan()
    wait(150)
    s = Shot(d)
    s.mark("pick", d.pick, at="top", dx=-10, dy=36).mark("give", find(d, "명단 양식 저장 (.xlsx)"), 6).mark("take", find(d, "작성한 명단 선택"), find(d, "작성한 명단 선택").width() + 20).mark("go", d.go, at="above")
    out["many"] = s
    d.hide()
    n.form = None
    n.hide()

    # autofill info
    v = library.Vault()
    v.set("orgs", [{"회사명": "주식회사 가나다", "대표자": "홍길동", "사업자번호": "000-00-00000", "주소": "서울특별시 중구 예시로 1", "전화": "02-000-0000", "이메일": "contact@example.com"}])
    d = Profile(m, v)
    d.show()
    wait(150)
    s = Shot(d)
    s.mark("tabs", d.tabs.tabBar(), 0).mark("form", next(iter(d.orgs.w.values())), at="top", dx=4).mark("save", find(d, "저장"), at="above")
    out["profile"] = s
    d.hide()
    done(m)

    # page menu
    with fitz.open() as o:
        for k in ("estimate", "statement", "receipt"):
            with en.opened(make(k)) as d:
                o.insert_pdf(d)
        three = o.tobytes()
    m = window(three, "거래 서류", 1180, 760)
    m.view.go(1)
    m._select([1])
    wait(700)  # until all thumbnails in the list appear
    q, x, y = menu(m, "페이지")
    s = Shot(m).paste(q, x, y)
    s.mark("pages", m.thumbs, at="in", dy=184)
    for k, a in (("turn", "rot_r"), ("copy", "copy_page"), ("add", "blank_page"), ("extract", "extract")):
        s.mark(k, row(q, a, m, x, y))
    out["sheets"] = s
    q.hide()

    # replacing with pages from another file
    with fitz.open() as o:
        o.insert_pdf(en.opened(three))
        r = o[1].search_for("(인)")[0]
        o[1].insert_image(fitz.Rect(r.x0 - 20, r.y0 - 20, r.x1 + 20, r.y1 + 20), stream=png)
        d = SwapPages(m, three, o.tobytes(), [1], "거래 서류_날인.pdf")
    d.show()
    wait(150)
    s = Shot(d)
    s.mark("old", d.edits[0], -2).mark("new", d.edits[1], -2).mark("go", d.yes, at="above")
    out["swap"] = s
    d.hide()

    # header and footer
    d = Headers(m, three, 1, "거래 서류", m.store)
    for k, t in ((("머리글", "왼쪽"), "가나다 주식회사"), (("머리글", "오른쪽"), "{날짜}"), (("바닥글", "가운데"), "{페이지} / {전체}")):
        d.edits[k].setText(t)
    d.show()
    d.yes.setFocus()
    d.edits["머리글", "왼쪽"].deselect()  # all text is selected on first focus
    wait(400)
    s = Shot(d)
    s.mark("text", d.edits["머리글", "왼쪽"], at="top", dx=114, dy=-2).mark("adds", find(d, "페이지 번호"), -2).mark("look", d.font, at="top", dx=170).mark("view", d.look, at="top", dx=68, dy=-17).mark("go", d.yes, at="above")
    out["header"] = s
    d.hide()
    done(m)

    # page cropping
    m = window(make("notice"), "공지", 1100, 760)
    m.press_tool("crop")
    m.view.fit(True)
    m.view.set_edges([50, 62, 50, 190])
    wait(250)
    s = Shot(m)
    r, go = m.view.frame.rect(), find(m.panel, "자르기")
    s.mark("frame", spot(m, 0, r.x(), r.y())).mark("edges", m.crop_edges[1], at="top", dx=110).mark("fit", find(m.panel, "내용에 맞추기"), 2).mark("which", m.crop_which, at="top", dx=116).mark("go", go, go.width() - 8)
    out["crop"] = s
    m.tool("select")
    done(m)

    # splitting and merging pages
    m = window()
    m.store.set("desk_size", 1)
    d = Desk(m, m.store)
    d.resize(1000, 640)
    for k, t in (("estimate", "견적서"), ("statement", "거래명세서"), ("receipt", "영수증")):
        (here / f"{t}.pdf").write_bytes(make(k))
    d.show()
    d.add_files([str(here / f"{t}.pdf") for t in ("견적서", "거래명세서", "영수증")])
    wait(900)
    d.grid.setCurrentRow(d.grid.count() - 1)
    d.cut()
    wait(300)
    s = Shot(d)
    s.mark("add", find(d, "파일 추가"), 0).mark("grid", d.grid, at="in", dx=80, dy=60).mark("cut", d.acts["cut"], at="below", dy=-2).mark("save", d.save_btn, at="above")
    out["desk"] = s
    d.touched = False
    d.hide()
    done(m)

    # scanned documents
    with en.opened(make("receipt")) as d, fitz.open() as o:
        o.new_page(width=595, height=842).insert_image(fitz.Rect(0, 0, 595, 842), stream=d[0].get_pixmap(dpi=130, colorspace="gray").tobytes("jpg"))
        flat = o.tobytes()
    m = window(flat, "스캔")
    m.resize(1180, 660)
    wait(150)
    s = Shot(m, QRect(0, 0, 1180, 560))
    s.mark("note", m.note_btn, 0)
    out["scan"] = s
    done(m)

    # printing
    m = window(make("estimate"), "견적서")
    d = PrintDialog(m, m.doc.data, "견적서", 0, m.store)
    d.resize(1080, 720)
    d.show()
    wait(500)
    s = Shot(d)
    s.mark("printer", d.printer, at="top", dx=120, dy=4).mark("scale", d.scale, at="top", dx=120).mark("arrange", d.arrange, at="top", dx=120).mark("sheet", d.sheet, at="in", dx=20, dy=20).mark("go", d.go, at="above")
    out["print"] = s
    d.hide()
    done(m)
    return out


# ---------- PDF ----------
W, H, LEFT, SIDE, TOP = 842, 595, 40, 598, 96  # A4 landscape: screen on the left, steps on the right
INK, SUB, RED, BLUE, LINE = (.09, .13, .17), (.36, .4, .46), (.85, .18, .13), (.114, .357, .749), (.78, .81, .85)


@cache
def truetype(path, words):
    """TrueType font containing only the characters in words. MuPDF draws the quotes and parentheses of OTFs with their own glyph numbering, like Pretendard, as other
    glyphs."""
    from fontTools import subset
    from fontTools.pens.cu2quPen import Cu2QuPen
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    from fontTools.ttLib import TTFont, newTable
    f, s = TTFont(path), subset.Subsetter(subset.Options(layout_features=[], notdef_outline=True))
    s.populate(text=words)
    s.subset(f)
    order, old, glyf = f.getGlyphOrder(), f.getGlyphSet(), newTable("glyf")
    glyf.glyphOrder, glyf.glyphs = order, {}
    for n in order:
        pen = TTGlyphPen(old)
        old[n].draw(Cu2QuPen(pen, 1, reverse_direction=True))
        glyf[n] = pen.glyph()
    f["loca"], f["glyf"] = newTable("loca"), glyf
    m = f["maxp"]
    m.tableVersion = 0x00010000
    for k in ("maxZones", "maxTwilightPoints", "maxStorage", "maxFunctionDefs", "maxInstructionDefs", "maxStackElements", "maxSizeOfInstructions", "maxComponentElements"):
        setattr(m, k, 1 if k == "maxZones" else 0)
    f["post"].formatType, f["post"].extraNames, f["post"].mapping = 2.0, [], {}
    for k in ("CFF ", "VORG", "GSUB", "GPOS", "GDEF"):
        if k in f:
            del f[k]
    f.sfntVersion = "\0\1\0\0"
    out = tempfile.mktemp(".ttf")
    f.save(out)
    return out


class Book:
    def __init__(self, words):
        import pymupdf as fitz
        self.fitz, self.doc = fitz, fitz.open()
        self.files = {k: truetype(ROOT / f"app/assets/fonts/Pretendard-{n}.otf", words) for k, n in (("R", "Regular"), ("S", "SemiBold"), ("B", "Bold"))}
        self.fonts = {k: fitz.Font(fontfile=f) for k, f in self.files.items()}

    def page(self):
        self.p = self.doc.new_page(width=W, height=H)
        for k, f in self.files.items():
            self.p.insert_font(k, f)
        return self.p

    def lines(self, s, size, width, font="R"):
        """Break lines at readable points."""
        from app.ui.widgets import by_line, folded
        return [t for one in by_line(s).split("\n") for t in folded(one, width, lambda t: self.fonts[font].text_length(t, size), 1.2).split("\n")]

    def text(self, x, y, s, size=10.5, width=1000, font="R", color=INK, lead=1.55):
        """y is the top of the first line. Returns the top of the next text."""
        for t in self.lines(s, size, width, font):
            self.p.insert_text((x, y + size), t, fontname=font, fontsize=size, color=color)
            y += size * lead
        return y

    def number(self, x, y, n, r=7.5):
        """Number centered on (x, y)."""
        self.p.draw_circle((x, y), r + 1, color=None, fill=(1, 1, 1))
        self.p.draw_circle((x, y), r, color=None, fill=RED)
        s, size = str(n), r * 1.35
        self.p.insert_text((x - self.fonts["B"].text_length(s, size) / 2, y + size * .355), s, fontname="B", fontsize=size, color=(1, 1, 1))

    def picture(self, png, x, y, w, h):
        """Fit into the box keeping the aspect ratio and return (left, top, scale, bottom)."""
        pm = self.fitz.Pixmap(png)
        k = min(w / pm.width, h / pm.height)
        r = self.fitz.Rect(x, y, x + pm.width * k, y + pm.height * k)
        self.p.insert_image(r, stream=png)
        self.p.draw_rect(r, color=LINE, width=.7)
        return r, k

    def notes(self, x, y, items, width):
        for s in items:
            self.p.draw_circle((x + 2.5, y + 7.3), 1.4, color=None, fill=SUB)
            y = self.text(x + 11, y, s, 10, width - 11, color=SUB) + 3
        return y


def warning(b, x, y):
    """Picture showing where to click in the 'Windows protected your PC' window. It is drawn, not captured."""
    white, blue = (1, 1, 1), (.06, .33, .6)
    for i, x in enumerate((x, x + 266)):
        b.p.draw_rect(b.fitz.Rect(x, y, x + 252, y + 132), color=None, fill=blue)
        b.text(x + 16, y + 14, "Windows의 PC 보호", 13, font="S", color=white)
        b.text(x + 16, y + 38, "Microsoft Defender SmartScreen에서 인식할 수 없는 앱의 시작을 차단했습니다.", 8.5, 218, color=white)
        if i:
            b.text(x + 16, y + 70, "게시자: 알 수 없는 게시자", 8.5, color=white)
        else:
            t = b.text(x + 16, y + 70, "추가 정보", 8.5, color=white)
            b.p.draw_line((x + 16, t - 2.5), (x + 16 + b.fonts["R"].text_length("추가 정보", 8.5), t - 2.5), color=white, width=.6)
            b.number(x + 62, y + 76, 2)
        for j, s in enumerate(("실행", "실행 안 함") if i else ("실행 안 함",)):
            r = b.fitz.Rect(x + 172 - 78 * (i and not j), y + 104, x + 240 - 78 * (i and not j), y + 122)
            b.p.draw_rect(r, color=white, width=.8)
            b.text(r.x0 + (r.width - b.fonts["R"].text_length(s, 8.5)) / 2, r.y0 + 3.6, s, 8.5, color=white)
            if i and not j:
                b.number(r.x0 - 2, r.y0 + 9, 2)
    return y + 132


def build(dst):
    got, b = shots(), Book(Path(__file__).read_text("utf-8"))  # any character written in this file is included
    b.page()  # cover and contents
    icon = io.BytesIO()
    from PIL import Image
    Image.open(ROOT / "app/assets/yorang.ico").convert("RGBA").resize((256, 256), Image.LANCZOS).save(icon, "PNG")
    b.p.insert_image(b.fitz.Rect(64, 188, 152, 276), stream=icon.getvalue())
    b.text(64, 296, "요랑이 PDF", 34, font="B")
    b.text(64, 344, "사용 안내", 20, color=SUB)
    names = [(t, i + 2) for i, (t, *_) in enumerate(TOPICS)] + [(t, len(TOPICS) + 2) for t, _ in LAST]
    toc, marks, cols, high = [], [], [[], []], lambda ts: 20 * len(ts) + 38  # height of one group
    parts = []
    for t, n in names:
        if t in PARTS:
            parts.append((PARTS[t], []))
        parts[-1][1].append((t, n))
    for name, ts in parts:  # lay out in two columns without splitting a group
        cols[sum(high(x) for _, x in cols[0]) + high(ts) > sum(high(x) for _, x in parts) / 2 + 30 or bool(cols[1])].append((name, ts))
    top = (H - max(sum(high(ts) for _, ts in c) for c in cols) + 14) / 2
    for x, c in zip((312, 572), cols):
        y = top
        for name, ts in c:
            b.text(x, y, name, 11.5, font="S", color=BLUE)
            marks.append([1, name, ts[0][1]])
            y += 24
            for t, n in ts:
                b.text(x, y, t, 11)
                b.text(x + 230 - b.fonts["R"].text_length(str(n), 11), y, str(n), 11, color=SUB)
                toc.append((b.fitz.Rect(x - 4, y - 2, x + 234, y + 18), n))
                marks.append([2, t, n])
                y += 20
            y += 14
    for title, shot, steps, notes in TOPICS:
        b.page()
        b.text(LEFT, 40, title, 23, font="B")
        s = got.get(shot)
        if s:
            r, k = b.picture(s.png(), LEFT, TOP, 530, 372)
            z = k * s.image.devicePixelRatio()
            for i, (at, _) in enumerate(steps, 1):
                if at:
                    x, y = s.at[at]
                    b.number(min(max(r.x0 + x * z, r.x0 + 4), r.x1 - 4), max(r.y0 + y * z, r.y0 + 4), i, 6.6)
            foot = r.y1
        else:  # installation; the installer screens are captured in docs/installer/wizard.png
            foot = warning(b, LEFT, TOP)
            r, k = b.picture((ROOT / "docs/installer/wizard.png").read_bytes(), LEFT, foot + 14, 518, 228)
            b.number(r.x0 + r.width * .7, r.y0 + r.height * .95, 4, 6.6)
            foot = r.y1
        y = TOP + 2
        for i, (_, t) in enumerate(steps, 1):
            b.number(SIDE + 7, y + 8.4, i)
            y = b.text(SIDE + 24, y, t, 11, W - 36 - SIDE - 24) + 11
        end = b.notes(LEFT, foot + 16, notes, 530)
        assert max(y, end) < H - 34, (title, y, end)
    b.page()
    b.text(LEFT, 40, LAST[0][0], 16, font="B")  # The first one spans the page, the others stand side by side below it
    y = b.notes(LEFT, 76, LAST[0][1], W - 2 * LEFT) + 28
    for k, (t, rows) in enumerate(LAST[1:]):
        b.text(LEFT + 196 * k, y, t, 16, font="B")
        assert b.notes(LEFT + 196 * k, y + 36, rows, 172) < H - 34, t
    for i, p in enumerate(b.doc):
        if i:
            b.p = p
            b.text(LEFT, H - 30, "요랑이 PDF 사용 안내", 8.5, color=SUB)
            b.text(W - 40 - b.fonts["R"].text_length(str(i + 1), 8.5), H - 30, str(i + 1), 8.5, color=SUB)
    for r, n in toc:
        b.doc[0].insert_link({"kind": b.fitz.LINK_GOTO, "from": r, "page": n - 1, "to": b.fitz.Point(0, 0)})
    b.doc.set_toc(marks)
    b.doc.set_metadata({"title": "요랑이 PDF 사용 안내"})
    b.doc.save(dst, garbage=4, deflate=True, use_objstms=1)


if __name__ == "__main__":
    out = Path(sys.argv[1]).resolve()
    stage()
    build(out)
    print("사용 안내", f"{out.stat().st_size / 1048576:.1f}MB")
    sys.stdout.flush()
    os._exit(0)
