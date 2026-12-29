"""Covering every search result at once, and the text shown on covered areas. Loaded when used."""
from PySide6.QtWidgets import QComboBox, QLineEdit, QVBoxLayout, QWidget

from .. import engine, textedit
from ..engine import Mask, Note
from ..lang import tr
from ..ops import page_span
from .widgets import FZ, label, row

LABELS = "비공개", "개인정보"


def _where(ns):
    ps = page_span(sorted({n + 1 for n in ns})).replace("-", "~")
    return ps if len(ps) < 60 else ps[:60].rpartition(",")[0] + " 등"


def _spots(win, hits):
    """([Mask], pages of the results that lie outside the paper)"""
    out, lost, seen = [], [], set()
    for h in hits:
        page, rects = win.view.pages[h[0]], h[1] if isinstance(h[1], list) else [h[3]]
        paper = engine.fitz.Rect(0, 0, page.w, page.h)
        ins = [engine.fitz.Rect(r) & paper for r in rects]
        if any(r.is_empty or r.width * r.height < .5 * (q[2] - q[0]) * (q[3] - q[1]) for r, q in zip(ins, rects)):
            lost.append(h[0])
        for r in ins:
            at = h[0], *(round(v, 1) for v in r)
            if not r.is_empty and at not in seen:
                seen.add(at)
                out.append(Mask(h[0], r.x0, r.y0, r.width, r.height))
    return out, lost


def _in_notes(win, q):
    """Pages with notes that hold the search text. A cover on the page does not reach them."""
    rx, out = textedit.pattern(q), [m.page for m in win.doc.items if isinstance(m, Note) and textedit.pattern(q).search(m.text)]
    for n in textedit.noted(win.doc.data):
        out += [n for r, s, *_ in engine.memos(win.view.fdoc[n]) if rx.search(s) and not win.view.under_cover(n, _qt(r))]
    return out


def _beyond(win, q):
    """Pages with the search text outside the paper, where it is not shown and a cover does not reach."""
    rx, out = textedit.pattern(q), []
    for p in win.view.fdoc:
        count = lambda **k: len(rx.findall(p.get_text(**k)))
        out += [p.number] * max(0, count(flags=0, clip=engine.fitz.INFINITE_RECT()) - count(flags=engine.fitz.TEXT_MEDIABOX_CLIP))
    return out


def _qt(r):
    from PySide6.QtCore import QRectF
    return QRectF(r.x0, r.y0, r.width, r.height)


def every_hit(win):
    """Covers every place in the document where the search text is found, as one step that can be undone."""
    q, v = win.fq.text(), win.view
    if not q.strip():
        return win.fq.setFocus()
    if not win._typed_ok():
        return
    win.hits = win._find_all(q)
    if not win.hits:
        return win.find_next()
    hits, d = win.hits, win.doc

    def look(step):
        ms, lost = _spots(win, hits)
        v.tint_covers(ms, step)
        return ms, lost, _beyond(win, q), _in_notes(win, q)
    got = win.job("검색 결과를 가리는 중입니다.", look, True) if len(ms_pages := {h[0] for h in hits}) > 3 or len(d.data) > 400_000 else _now(look)
    if got is None or win.doc is not d:
        return
    ms, lost, beyond, noted = got
    if ms:
        win.tool("mask")
        v.mask_over(ms, True)
    done = len(hits) - len(lost)
    out = f"{len(ms_pages)}개 페이지에서 {done}곳을 가렸습니다. 저장하면 새 파일에서 제거됩니다." if done else "가릴 수 있는 검색 결과가 없습니다."
    if lost or beyond:
        out += f"\n페이지 밖에 있는 {len(lost) + len(beyond)}곳은 가리지 못했습니다: {_where(lost + beyond)}페이지. 삭제하려면 '숨은 정보 제거'를 사용하세요."
    if noted:
        out += f"\n메모에 있는 {len(noted)}곳은 가리지 않았습니다: {_where(noted)}페이지"
    win.say(out, "실행 취소" if ms else "", win.undo)


def _now(look):
    with FZ:
        return look(lambda i, n: None)


def label_pick(now, put):
    """Choice of the text to show on covered areas. put(text) is called when it changes."""
    box, pick, own = QWidget(), QComboBox(), QLineEdit(maxLength=20, placeholderText="표시할 텍스트")
    pick.addItem("없음", "")
    for t in LABELS:
        pick.addItem(t, tr(t))
    pick.addItem("직접 입력", None)
    at = pick.findData(now)
    pick.setCurrentIndex(at if at >= 0 else pick.count() - 1)
    own.setText(now if at < 0 else "")
    own.setVisible(at < 0)
    pick.setAccessibleName("가린 영역에 표시할 텍스트")
    own.setAccessibleName("직접 입력할 텍스트")

    def chose(*_):
        typed = pick.currentData() is None
        own.setVisible(typed)
        if typed:
            own.setFocus()
        put(own.text().strip() if typed else pick.currentData())
    pick.currentIndexChanged.connect(chose)
    own.editingFinished.connect(lambda: pick.currentData() is None and put(own.text().strip()))
    lay = QVBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.addLayout(row(label("표시할 텍스트"), pick, stretch=1))
    lay.addWidget(own)
    return box
