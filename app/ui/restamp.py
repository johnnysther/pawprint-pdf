"""Replace a stamp, signature or image placed in the document with another image. Loaded when an image is selected."""
import io
import math
from dataclasses import replace
from uuid import uuid4

from PIL import Image
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QMenu

from .. import engine, library
from ..engine import EditError, Mask, Picture
from .view import area
from .widgets import button, load_image

BURNT = "일부를 가린 이미지는 바꿀 수 없습니다. 기존 이미지를 삭제한 뒤 새 이미지를 넣으세요."
MOST = 10  # number of recent images shown in the menu
_icons = {}  # {file: icon}. File names are derived from the content, so no reread is needed


def alike(items, ms):
    """Those among items that were inserted together with ms."""
    want = {m.kin for m in ms} - {""}
    return [m for m in items if type(m) is Picture and (m.kin in want or any(m is x for x in ms))]


def _out(box, angle, x, y):
    """Page position of the point (x, y) away (width and height being 1) within rectangle box rotated by angle."""
    t, dx, dy = math.radians(angle), (x - .5) * box[2], (y - .5) * box[3]
    return box[0] + box[2] / 2 + dx * math.cos(t) - dy * math.sin(t), box[1] + box[3] / 2 + dx * math.sin(t) + dy * math.cos(t)


def placed(m, ratio):
    """(original rectangle, new rectangle) when m is replaced by an image with aspect ratio ratio. It never goes outside the original rectangle. A cross-page seal
    keeps the side attached to the page edge, others keep the center."""
    box = m.x, m.y, m.w, m.h
    if m.was[4:] == (*box, m.page, m.angle):  # not moved, rotated or resized since then
        box = m.was[:4]
    a, b, side = m.part or (0, 1, .5)
    w, h = box[2] / (b - a), box[3]
    if abs(ratio * h / w - 1) <= .001:
        return box, box
    k = min(w, h * ratio)
    w, h = k * (b - a), k / ratio
    x, y = _out(box, m.angle, .5 + (side - .5) * (1 - w / box[2]), .5)
    return box, (x - w / 2, y - h / 2, w, h)


def _moved(m, ratio):
    """Position and size after the replacement, and the record to use for the next one."""
    box, new = placed(m, ratio)
    return dict(zip("xywh", new), was=(*box, *new, m.page, m.angle) if new != box else ())


def blocked(win, ms):
    """Whether anything must not be replaced because covered content could show. That is anything covering the image directly, or a cover, erase or mosaic
    overlapping the current rectangle or the one after replacement."""
    masks = {}
    for i in win.doc.items:
        if isinstance(i, Mask):
            masks.setdefault(i.page, []).append(area(i))

    def room(m):
        return area(m) | area(replace(m, **dict(zip("xywh", placed(m, 1)[0]))))
    return any(m.burnt or m.page in masks and any(r.intersects(room(m)) for r in masks[m.page]) for m in ms)


def change(win, ms, png, stamp):
    """Replace ms with png. Rotation, stacking order and links to fields do not change."""
    d, v, on = win.doc, win.view, {id(m) for m in ms}
    ms = [m for m in d.items if id(m) in on]
    if blocked(win, ms):
        raise EditError(BURNT)
    try:
        im = Image.open(io.BytesIO(png))
        im.load()
    except Exception as e:
        raise EditError("이미지 파일을 읽지 못했습니다.") from e
    parts = {m.part[:2] for m in ms if m.part}  # the same piece on multiple pages is cut only once
    cuts = win._heavy(lambda: {p: engine.cut(im, *p) for p in parts}) if parts else {}
    new = [dict(_moved(m, im.width / im.height), png=cuts[m.part[:2]] if m.part else png) for m in ms]
    left = {m.kin for m in d.items if type(m) is Picture and id(m) not in on}
    kins = {m.kin: uuid4().hex if m.kin in left else m.kin for m in ms if m.kin}  # replacing only part of a group makes it a different group from the rest
    todo = [(m, n) for m, n in zip(ms, new) if m.png != n["png"] or m.part and kins.get(m.kin, "") != m.kin]  # cross-page seals can be different stamps even if the pieces look the same
    if not todo:
        return
    ms, picked = [m for m, _ in todo], v.selected()
    undo, redo = list(d.undo), list(d.redo)
    d.push()
    try:
        for m, n in todo:
            vars(m).update(n, kin=kins.get(m.kin, ""), stamp=m.stamp or stamp)
        v.show_items(picked)
    except Exception:  # revert everything so it is not left partly replaced
        d.swap(d.undo, [])
        d.undo[:], d.redo[:] = undo, redo
        v.show_items()
        raise
    for g in {m.group for m in ms if m.group}:
        v.filled.emit(g)
    v.changed.emit()
    win.panel_kind = None  # the size and 'Remove background' change
    win._panel()
    name = "도장" if all(m.stamp for m in ms) else "이미지"
    win.say(f"{f'{len(ms)}곳의 ' if len(ms) > 1 else ''}{name}{'을' if name == '도장' else '를'} 바꿨습니다.", "실행 취소", win.undo)


def _use(win, ms, r):
    try:
        png = library.image_bytes(r)
    except OSError as e:
        raise EditError("선택한 이미지가 최근 이미지 목록에 없습니다. 이미지를 다시 불러오세요.") from e
    change(win, ms, png, bool(r.get("stamp")))


def _load(win, ms):
    r = load_image(win, win.store)
    if r:
        _use(win, ms, r)


def _icon(r):
    if r["file"] not in _icons:
        pm = QPixmap()
        pm.loadFromData(library.image_bytes(r))
        _icons[r["file"]] = QIcon(pm.scaled(QSize(56, 56), Qt.KeepAspectRatio, Qt.SmoothTransformation))
    return _icons[r["file"]]


def fill(win, menu, ms):
    """Menu for picking the replacement image. When replacing a stamp, stamps come first."""
    menu.clear()
    now = engine.mark_of(ms[0].png) if len({id(m.png) for m in ms}) == 1 else ""  # leave the current image out of the list
    rs = [r for r in library.recent_images(win.store) if r["file"].split(".")[0] != now]
    if all(m.stamp for m in ms):
        rs.sort(key=lambda r: not r.get("stamp"))
    for r in rs[:MOST]:
        name = r["name"] if len(r["name"]) <= 24 else r["name"][:23] + "…"
        try:
            menu.addAction(_icon(r), name.replace("&", "&&"), lambda r=r: win._safe(lambda: _use(win, ms, r)))
        except OSError:  # it was just removed from the list in another window
            continue
    if menu.actions():
        menu.addSeparator()
    menu.addAction("이미지 불러오기", lambda: win._safe(lambda: _load(win, ms)))


def _ways(win, ms):
    """[(name, replacement)]"""
    name, same = "도장" if all(m.stamp for m in ms) else "이미지", alike(win.doc.items, ms)
    return [(f"다른 {name}{'으로' if name == '도장' else '로'} 바꾸기", ms)] + ([(f"같은 {name} {len(same)}곳 모두 바꾸기", same)] if len(same) > len(ms) else [])


def _refuse():
    raise EditError(BURNT)


def _menu(win, parent, title, ms):
    m = QMenu(title, parent)
    m.setStyleSheet("QMenu { icon-size: 28px; }")
    m.aboutToShow.connect(lambda: fill(win, m, ms))
    return m


def menus(win, menu, ms):
    """Add to the right-click menu."""
    for title, those in _ways(win, ms):
        if blocked(win, those):
            menu.addAction(title, lambda: win._safe(_refuse))
        else:
            menu.addMenu(_menu(win, menu, title, those))


def buttons(win, lay, ms):
    """Add to the task panel."""
    for title, those in _ways(win, ms):
        if blocked(win, those):
            lay.addWidget(button(title, lambda: win._safe(_refuse)))
            continue
        b = button(title)
        m = _menu(win, b, title, those)
        b.clicked.connect(lambda *_, b=b, m=m: m.popup(b.mapToGlobal(b.rect().bottomLeft())))
        lay.addWidget(b)
