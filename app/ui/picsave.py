"""Saving and copying pictures of the document or pictures the user added, one or several, never with anything that is covered."""
import io
import os
from dataclasses import replace
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QFileDialog

from .. import engine, pagepics
from ..engine import Mask, Patch, Picture
from ..lang import raw, tr
from .view import area
from .widgets import FZ, ask_save


def place(x):
    """(page, rectangle on it) of x, a Spot of the document or an added Picture."""
    return (x.page, area(x)) if isinstance(x, Picture) else (x.page, QRectF(*x.box[:2], x.rect.width, x.rect.height))


def content(win, x):
    """(content, extension) of x as it looks. What a cover, mosaic or erase hides is painted over in the pixels, also when it is not saved yet."""
    n, r = place(x)
    if isinstance(x, Picture):
        b = win._veil(x, win._over(x))
        if x.angle % 360:
            im = Image.open(io.BytesIO(b)).convert("RGBA").rotate(-x.angle, expand=True, resample=Image.Resampling.BICUBIC)
            b = _png(im)
        return b, "png"
    masks = [i for i in win.doc.items if isinstance(i, Mask) and i.page == n and area(i).intersects(r)]
    laid = [i for i in win.doc.items if isinstance(i, Patch) and i.page == n and area(i).intersects(r)]
    with FZ:
        if laid:  # Text edited on a scan is part of the picture
            with engine.opened(engine.render(win.doc.data, laid)) as d:
                to = min(pagepics.spots(d, n), key=lambda s: max(abs(p - q) for p, q in zip(s.mat, x.mat)), default=None)
                b, ext = pagepics.taken(d, to or x, bool(masks))
        else:
            b, ext = pagepics.taken(win.view.fdoc, x, bool(masks))
    if not masks:
        return b, ext
    im = Image.open(io.BytesIO(b)).convert("RGBA")
    dx, dy = r.width() / im.width, r.height() / im.height  # A pixel partly under a cover shows something of it, so cover it too
    masks = [i if i.block else replace(i, x=i.x - dx, y=i.y - dy, w=i.w + 2 * dx, h=i.h + 2 * dy) for i in masks]
    solid = [i for i in masks if i.block]
    if solid:  # First take away what is under a mosaic, so nothing is left at its edges
        solid = [replace(i, x=i.x - dx, y=i.y - dy, w=i.w + 2 * dx, h=i.h + 2 * dy, png=b"", block=0, color="#808080") for i in solid]
    whole = Picture(n, r.x(), r.y(), r.width(), r.height(), _png(im))
    tiles = win._veil(whole, [i for i in masks if i.block]) if solid else None
    out = Image.open(io.BytesIO(win._veil(whole, [*(i for i in masks if not i.block), *solid]))).convert("RGBA")
    if tiles:
        t = Image.open(io.BytesIO(tiles)).convert("RGBA")
        for i in (i for i in masks if i.block):  # The mosaic goes back in only well inside its area, and not over a cover
            box = [round(v) for v in ((i.x - r.x()) / dx + 1, (i.y - r.y()) / dy + 1, (i.x + i.w - r.x()) / dx - 1, (i.y + i.h - r.y()) / dy - 1)]
            box = max(0, box[0]), max(0, box[1]), min(t.width, box[2]), min(t.height, box[3])
            if box[0] < box[2] and box[1] < box[3]:
                out.paste(t.crop(box), box[:2])
        rest = [i for i in masks if not i.block]
        if rest:
            out = Image.open(io.BytesIO(win._veil(replace(whole, png=_png(out)), rest))).convert("RGBA")
    return _png(out), "png"


def _png(im):
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


def _ok(win, xs, do):
    return win._bared_ok(do, at=[place(x) for x in xs])


def copy(win, x):
    if _ok(win, [x], "복사"):
        b, _ = win._heavy(lambda: content(win, x), "이미지를 준비하는 중입니다.")
        QApplication.clipboard().setImage(QImage.fromData(b))
        win.say("이미지를 복사했습니다.")


def _start(win):
    at = win.store.get("pic_dir", "")
    return Path(at) if at and os.path.isdir(at) else win._folder()


def save(win, xs):
    """Saves pictures xs. One asks for a name, several go into a chosen folder, where a file already there is never overwritten."""
    from .main import show_file
    from .tools import image_kinds, save_picture
    if not xs or not _ok(win, xs, "저장"):
        return
    d, base = win.doc, _start(win)
    name = lambda x, i="": f"{d.name}{tr(f'_{x.page + 1}페이지_이미지')}{i}"
    if len(xs) == 1:
        b, ext = win._heavy(lambda: content(win, xs[0]), "이미지를 준비하는 중입니다.")
        path = ask_save(win, "이미지로 저장", engine.free_path(base / f"{name(xs[0])}.{ext}"), image_kinds(ext), d.originals)
        if not path:
            return
        done = [save_picture(b, ext, path, d.originals)]
    else:
        folder = QFileDialog.getExistingDirectory(win, "이미지 저장 폴더 선택", str(base))
        if not folder:
            return

        def work(step):
            out = []
            for k, x in enumerate(xs):
                step(k, len(xs))
                b, ext = content(win, x)
                i = 1
                while (p := Path(folder) / f"{name(x, f'{i:02d}')}.{ext}").exists():
                    i += 1
                out.append(engine.write(engine.free_path(p, d.originals), b, d.originals))
            return out
        done = win.job("이미지를 저장하는 중입니다.", work, True)
        if not done:
            return
    win.store.set("pic_dir", str(Path(done[0]).parent))
    win.say(f"'{raw(Path(done[0]).name)}' 파일이 저장되었습니다." if len(done) == 1 else f"이미지 파일 {len(done)}개를 저장했습니다.", "폴더 열기", lambda: show_file(done[0]))
