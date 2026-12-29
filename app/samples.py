"""Sample values used for start screen previews, filled-in examples and tests. Values that differ by form are in assets/examples.json. Do not put in real people or
company information."""
from datetime import date

from . import examples, forms

KIND = {"name": "홍길동", "birth": "1990년 1월 2일", "phone": "010-0000-0000", "address": "서울시 중구 세종대로 1", "email": "hong@example.com", "dept": "총무팀", "title": "대리", "join": "2024년 3월 1일",
        "bank": "가나다은행 000-000-000000", "money": "1,500,000", "bizno": "000-00-00000", "corpno": "000000-0000000", "fax": "02-000-0001", "date": "2026년 12월 28일", "company": "한빛물산"}


class Nobody:
    """Used in place of the registered company and personal information."""

    def org(self):
        return {"회사명": "주식회사 가나다", "대표자": "김대표", "주소": KIND["address"], "전화": "02-000-0000", "팩스": KIND["fax"], "사업자번호": KIND["bizno"], "법인번호": KIND["corpno"], "계좌": KIND["bank"], "이메일": "info@example.com"}

    def get(self, key, other=None):
        return other


def values(form):
    v = forms.start_values(form, Nobody(), date(2026, 12, 23))
    if form.get("mine"):
        return v
    for f in form["fields"]:
        if f.need and not v[f.key] and f.kind not in ("stamp", "choice", "items"):  # Forms that do not use an example yet
            v[f.key] = KIND.get(f.kind) or f.hint or "내용을 입력합니다."
    if form.get("cards"):
        from . import idcard
        v["_신분증"] = idcard.sample()
    return {**v, **{k: [list(r) for r in x] if isinstance(x, list) else x for k, x in examples.get(form).get("sample", {}).items()}}
