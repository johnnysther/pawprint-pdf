"""Personal information search results. Shows how many of each kind were found and selects them all by kind. Called when there are results."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QGridLayout, QListWidget, QListWidgetItem

from ..lang import raw
from ..private import KINDS, QUIET
from .widgets import label


def picked(win, i):
    """Whether result i is selected. Unless changed by hand, it is decided by kind."""
    k, _, ms = win.found[i]
    return win.ticks.get(ms[0].uid, k not in QUIET)


def summary(found):
    """Notice to show above the list."""
    kinds = {k: sum(x[0] == k for x in found) for k in dict.fromkeys(x[0] for x in found)}
    quiet = ", ".join(f"{k} {n}개" for k, n in kinds.items() if k in QUIET)
    mine = sum(n for k, n in kinds.items() if k not in QUIET)
    if not mine:
        return f"{quiet}를 찾았습니다. 가릴 항목을 선택하세요."
    return (f"개인정보로 보이는 항목 {mine}개를 {'' if quiet else '모두 '}선택했습니다. 가리지 않을 항목은 선택을 해제하세요."
            + (f" {quiet}는 선택하지 않았습니다." if quiet else ""))


def box_of(m):
    return m.x, m.y, m.x + m.w, m.y + m.h


def same(a, b):
    """Whether two search results are the same thing in the same place. For ones split over lines, all lines are compared."""
    return a[:2] == b[:2] and len(a[2]) == len(b[2]) and all(x.page == y.page and max(abs(p - q) for p, q in zip(box_of(x), box_of(y))) < 1.5 for x, y in zip(a[2], b[2]))


def fill(win, lay):
    """Puts the per-kind selection and result list into the panel and returns the list. win.found is [(kind, found text, [spots to cover])]."""

    def show(i):
        ms = win.found[i][2]
        win.view.mark(ms[0].page, [box_of(m) for m in ms])
        win.view.leap(lambda: win.view.show_rect(ms[0].page, box_of(ms[0])))
    lay.addWidget(label(summary(win.found), "sub", True))
    rows = {}
    for i, (k, *_) in enumerate(win.found):
        rows.setdefault(k, []).append(i)
    order = [*KINDS[:1], "법인등록번호", *KINDS[1:]]
    grid, boxes = QGridLayout(), {}
    grid.setHorizontalSpacing(10)
    grid.setVerticalSpacing(4)
    li = QListWidget(uniformItemSizes=True)
    li.setMinimumHeight(220)
    for i, (k, s, ms) in enumerate(win.found):
        it = QListWidgetItem(f"{ms[0].page + 1}페이지  {k}\n{raw(' '.join(s.split()))}")
        it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
        it.setCheckState(Qt.Checked if picked(win, i) else Qt.Unchecked)
        li.addItem(it)

    def sync(k):
        on = sum(picked(win, i) for i in rows[k])
        boxes[k].setCheckState(Qt.Unchecked if not on else Qt.Checked if on == len(rows[k]) else Qt.PartiallyChecked)

    def turn(k):
        on = not all(picked(win, i) for i in rows[k])
        li.blockSignals(True)
        for i in rows[k]:
            win.ticks[win.found[i][2][0].uid] = on
            li.item(i).setCheckState(Qt.Checked if on else Qt.Unchecked)
        li.blockSignals(False)
        li.viewport().update()
        sync(k)

    def ticked(it):
        i = li.row(it)
        win.ticks[win.found[i][2][0].uid] = it.checkState() == Qt.Checked  # Show the same selection even after using another tool
        sync(win.found[i][0])
    for n, k in enumerate(sorted(rows, key=order.index)):
        b = boxes[k] = QCheckBox(f"{k} {len(rows[k])}개", toolTip=f"{k} 모두 선택/해제")
        b.setTristate(True)
        b.clicked.connect(lambda *_, k=k: turn(k))
        grid.addWidget(b, n // 2, n % 2)
        sync(k)
    lay.addLayout(grid)
    li.itemChanged.connect(ticked)
    li.currentRowChanged.connect(lambda i: show(i) if 0 <= i < len(win.found) else None)
    lay.addWidget(li, 1)
    return li
