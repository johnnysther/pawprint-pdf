"""Converts Hangul word processor, Office, image and text files to PDF. Hangul and Office use the programs installed on the PC."""
import io
import os
import re
import tempfile
import unicodedata
from collections import Counter
from itertools import groupby
from pathlib import Path

import pymupdf as fitz
from PIL import Image, ImageOps

from . import fonts, ocr
from .lang import raw as as_is
from .engine import EditError, dump, load, opened

HWP, WORD, XLS, PPT = {".hwp", ".hwpx"}, {".doc", ".docx", ".rtf"}, {".xls", ".xlsx", ".xlsm", ".csv"}, {".ppt", ".pptx"}
IMG, TXT = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".tif", ".tiff", ".heic", ".heif"}, {".txt"}
ALL = {".pdf"} | HWP | WORD | XLS | PPT | IMG | TXT
INSTEAD = {".hml": "한글에서 HWP 또는 PDF 형식으로 저장한 뒤 해당 파일을 선택하세요."} | dict.fromkeys((".zip", ".7z", ".rar", ".alz", ".egg"), "압축을 푼 뒤 변환할 파일을 선택하세요.")


def reasons(bad, files=()):
    """Notice grouping {file: reason} by reason. Lists at most 5 names, and adds the folder name when files has another file of the same name."""
    same, by = Counter(Path(f).name for f in {*files, *bad}), {}
    for p, why in ((Path(f), why) for f, why in bad.items()):
        by.setdefault(why, []).append(f"{as_is(p.name)}" + (f" ({as_is(p.parent.name or p.anchor)} 폴더)" if same[p.name] > 1 else ""))
    return "\n\n".join(", ".join(ns[:5]) + (f" 외 {len(ns) - 5}개" if len(ns) > 5 else "") + ("\n" if len(ns) > 1 else ": ") + why for why, ns in by.items())


class FileError(EditError):
    """Error that also says which file caused it. bad is {file: reason}, want is the mistyped page range."""

    def __init__(self, bad, want=None):
        super().__init__(reasons(bad))
        self.bad, self.want = bad, want


def check(path):
    """For an unreadable format, says what to do instead."""
    ext = Path(path).suffix.lower()
    if ext not in ALL:
        raise FileError({path: "지원하지 않는 파일 형식입니다. " + INSTEAD.get(ext, "PDF, 한글, Word, Excel, PowerPoint, 이미지 또는 텍스트 파일을 선택하세요.")})


def _ink(im):
    import numpy as np
    a = np.asarray(im.convert("L")) < 160
    ys, xs = np.where(a.any(1))[0], np.where(a.any(0))[0]
    return (xs[0], ys[0], xs[-1] + 1, ys[-1] + 1) if len(xs) else None


def _align_hwp(raw, shots, dpi):
    """Fixes the problem of the Hangul word processor saving PDFs shifted about 12pt up and left, by matching the Hangul screen image."""
    with opened(raw) as s, fitz.open() as out:
        last = None
        for i, p in enumerate(s):
            shot = shots[i] if i < len(shots) else None
            W, H = (shot.width * 72 / dpi, shot.height * 72 / dpi) if shot else (p.rect.width, p.rect.height)
            m = None
            if shot:
                pm = p.get_pixmap(dpi=dpi, alpha=False)
                a, b = _ink(shot), _ink(Image.frombytes("RGB", (pm.width, pm.height), pm.samples))
                if a and b and b[2] - b[0] > 50 and b[3] - b[1] > 50:
                    k = 72 / dpi
                    sx, sy = (a[2] - a[0]) / (b[2] - b[0]), (a[3] - a[1]) / (b[3] - b[1])
                    tx, ty = (a[0] - b[0] * sx) * k, (a[1] - b[1] * sy) * k
                    if .97 < sx < 1.03 and .97 < sy < 1.03 and abs(tx) < 25 and abs(ty) < 25:
                        m = last = (sx, sy, tx, ty)
            m = m or last or (1, 1, 0, 0)
            q = out.new_page(width=W, height=H)
            q.show_pdf_page(fitz.Rect(m[2], m[3], m[2] + p.rect.width * m[0], m[3] + p.rect.height * m[1]), s, i,
                            keep_proportion=False)
        return dump(out)


def _module():
    """Name of the Hangul security module registered on the PC. If registered, the file access confirmation dialog does not appear."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\HNC\HwpAutomation\Modules") as k:
            for i in range(winreg.QueryInfoKey(k)[1]):
                n, v, _ = winreg.EnumValue(k, i)
                if os.path.isfile(str(v)):
                    return n
    except OSError:
        pass
    return None


def _hwp(path, tmp):
    from win32com.client import dynamic
    dpi = 144
    h = dynamic.Dispatch("HWPFrame.HwpObject")
    try:
        if _module():
            h.RegisterModule("FilePathCheckDLL", _module())
        h.XHwpWindows.Item(0).Visible = False
        if not h.Open(str(path), "", "forceopen:true;versionwarning:false;suspendpassword:true;lock:false"):
            raise EditError("한글 파일을 열지 못했습니다. 파일에 암호가 설정되어 있는지 확인하세요.")
        pdf = Path(tmp) / "raw.pdf"
        h.HAction.GetDefault("PageSetup", h.HParameterSet.HSecDef.HSet)
        h.SetPos(0, 4, 0)
        shots = []
        for i in range(min(h.PageCount, 300)):
            f = Path(tmp) / f"p{i}.bmp"
            for _ in range(3):
                h.CreatePageImage(str(f), i, dpi, 24, "bmp")
                im = Image.open(f) if f.exists() else None
                if im and im.width > 100:
                    im.load()
                    shots.append(im)
                    break
                h.Run("MoveDocBegin")
            else:
                shots.append(None)
        h.SaveAs(str(pdf), "PDF", "")
        if not pdf.exists():
            raise EditError("한글 파일을 PDF로 변환하지 못했습니다.")
        return _align_hwp(pdf.read_bytes(), shots, dpi)
    finally:
        h.Clear(1)
        h.Quit()


def _office(path, tmp, kind):
    from win32com.client import DispatchEx
    pdf = str(Path(tmp) / "out.pdf")
    app = DispatchEx({"w": "Word.Application", "x": "Excel.Application", "p": "PowerPoint.Application"}[kind])
    doc = None
    try:
        if kind == "w":
            app.Visible, app.DisplayAlerts, app.AutomationSecurity = False, 0, 3
            doc = app.Documents.Open(str(path), False, True, False)
            doc.ExportAsFixedFormat(pdf, 17)
        elif kind == "x":
            app.Visible, app.DisplayAlerts, app.AutomationSecurity = False, False, 3
            doc = app.Workbooks.Open(str(path), 0, True)
            doc.ExportAsFixedFormat(0, pdf)
        else:
            app.AutomationSecurity = 3
            doc = app.Presentations.Open(str(path), True, False, False)
            doc.SaveAs(pdf, 32)
        return Path(pdf).read_bytes()
    finally:
        if doc is not None:
            doc.Close() if kind == "p" else doc.Close(False)
        if kind != "p" or app.Presentations.Count == 0:  # PowerPoint shares one process with windows the user has open, so quit only when no document is open
            app.Quit()


def _heic(raw):
    """Reads a phone's HEIC photo with the codec in Windows. The codec already applies the rotation."""
    import asyncio  # Importing at startup delays the window

    from winrt.windows.graphics import imaging as W
    from winrt.windows.storage.streams import Buffer, DataWriter, InMemoryRandomAccessStream
    ocr._stay()

    async def go():
        s = InMemoryRandomAccessStream()
        w = DataWriter(s)
        w.write_bytes(raw)
        await w.store_async()
        d = await W.BitmapDecoder.create_async(s)
        return await d.get_software_bitmap_async(W.BitmapPixelFormat.RGBA8, W.BitmapAlphaMode.STRAIGHT, W.BitmapTransform(),
                                                 W.ExifOrientationMode.IGNORE_EXIF_ORIENTATION, W.ColorManagementMode.COLOR_MANAGE_TO_SRGB)
    try:
        b = asyncio.run(go())
    except OSError as e:
        if (e.winerror or 0) & 0xffffffff in (0x88982f50, 0xc00d5212):  # When there is no HEIF codec and when there is no HEVC codec
            raise EditError("HEIC 이미지를 열 수 없습니다. JPG로 바꾸거나 Microsoft Store에서 'HEIF 이미지 확장'과 'HEVC 비디오 확장'을 설치하세요.") from e
        raise
    buf = Buffer(b.pixel_width * b.pixel_height * 4)
    b.copy_to_buffer(buf)
    return Image.frombytes("RGBA", (b.pixel_width, b.pixel_height), bytes(memoryview(buf)))


def picture(path):
    """Opens an image file. Some HEIC files have been renamed to jpg, so they are told apart by content."""
    with open(path, "rb") as f:
        head = f.read(12)
        if head[4:8] == b"ftyp" and head[8:12] not in (b"avif", b"avis"):
            return _heic(head + f.read())
    return Image.open(path)


def unread(path, e):
    """Turns an error raised while reading an image into an error with the file name and reason."""
    return FileError({path: str(e) if isinstance(e, EditError) else "이미지 파일을 읽지 못했습니다. 파일이 손상되었는지 확인하세요."})


def _dpi(im):
    """Horizontal and vertical resolution of an image."""
    dpi = [float(v) for v in (im.info.get("dpi") or (96, 96))[:2] if v and 50 <= v <= 1200] or [96]
    return dpi[0], dpi[-1]


_MARK = re.compile(rb"\xff[^\x00\xd0-\xd7\xff]")


def _plain_jpeg(path, im):
    """Content to use without recompressing, for an ordinary JPEG. Quality is unchanged and large photos open fast too. Information holding the shooting location and
    video appended after the photo are removed.
    None for a photo that must be shown turned upright, a grayscale or CMYK photo, or a truncated file. Such files are decoded and recompressed."""
    if im.format not in ("JPEG", "MPO") or im.mode != "RGB" or im.getexif().get(274, 1) != 1:
        return None
    raw = Path(path).read_bytes()
    out, i, seen = [b"\xff\xd8"], 2, False
    while m := _MARK.match(raw, i):
        k = raw[i + 1]
        if k == 0xd9:
            if not seen:
                return None
            with Image.open(io.BytesIO(raw)) as small:  # Check that it reads to the end. Decoding reduced is fast. Putting in a damaged one gives a blank page. Reducing im would change its size too
                small.draft("RGB", (small.width // 8, small.height // 8))
                small.load()
            return b"".join([*out, b"\xff\xd9"])
        n = int.from_bytes(raw[i + 2:i + 4], "big")
        part = raw[i:i + 2 + n]
        if n < 2 or len(part) < n + 2 or k in (0x01, 0xd8):
            return None
        if 0xc0 <= k <= 0xcf and k not in (0xc4, 0xcc):  # Where size and color are recorded
            if k not in (0xc0, 0xc1, 0xc2) or part[4] != 8 or part[9] != 3 or bytes(part[10::3]) != b"\1\2\3":
                return None
        if k == 0xe0 and part[4:9] == b"JFIF\0" and len(part) >= 18:  # Keep only up to the resolution. A small preview may be appended after it
            out.append(b"\xff\xe0\0\x10" + part[4:16] + b"\0\0")
        elif k == 0xee and part[4:9] == b"Adobe" and len(part) >= 16:
            if part[15] != 1:  # This way of recording color is uncommon, and programs read it differently
                return None
            out.append(b"\xff\xee\0\x0e" + part[4:16])
        elif not (0xe0 <= k <= 0xef or k == 0xfe):
            out.append(part)
        i += 2 + n
        if k == 0xda:
            m, seen = _MARK.search(raw, i), True
            if not m:
                return None
            out.append(raw[i:m.start()])
            i = m.start()
    return None


def _shots(path):
    """(JPEG content, width pt, height pt) of an image file. For a multi-page TIFF, one per page."""
    im = picture(path)
    if jpg := _plain_jpeg(path, im):
        dx, dy = _dpi(im)
        yield jpg, im.width * 72 / dx, im.height * 72 / dy
        return
    for f in range(getattr(im, "n_frames", 1) if Path(path).suffix.lower() in (".tif", ".tiff") else 1):
        im.seek(f)
        x = ImageOps.exif_transpose(im.convert("RGBA") if im.mode in ("P", "LA", "RGBA") else im)
        x = x if x.mode == "RGBA" else x.convert("RGB")
        if x.mode == "RGBA":
            bg = Image.new("RGB", x.size, "white")
            bg.paste(x, mask=x.getchannel("A"))
            x = bg
        dx, dy = _dpi(im)[::1 if x.size == im.size else -1]  # Faxes have different horizontal and vertical resolutions. If a sideways photo was turned upright, swap them
        buf = io.BytesIO()
        x.save(buf, "JPEG", quality=92, comment=b"")  # Do not include the description recorded in the photo
        yield buf.getvalue(), x.width * 72 / dx, x.height * 72 / dy


def _image(path):
    return images([path])


GRID = {1: (1, 1), 2: (1, 2), 4: (2, 2), 6: (2, 3), 9: (3, 3)}


def images(paths, per=1, actual=False, names=False):
    """Several images to PDF. per is the number per page; with actual, the paper is sized to the image."""
    all_, bad = [], {}
    for p in paths:
        try:
            all_ += [(b, w, h, Path(p).stem) for b, w, h in _shots(p)]
        except Exception as e:
            bad |= unread(p, e).bad
    if bad:
        raise FileError(bad)
    with fitz.open() as d:
        for i in range(0, len(all_), per):
            part = all_[i:i + per]
            if per == 1 and actual:
                k = min(1, 14000 / max(part[0][1:3]))
                W, H = part[0][1] * k, part[0][2] * k + (18 if names else 0)
            else:
                W, H = (841.89, 595.28) if per == 1 and part[0][1] > part[0][2] else (595.28, 841.89)
            page = d.new_page(width=W, height=H)
            nx, ny = GRID[per]
            m = 0 if per == 1 else 22
            cw, ch = (W - m * (nx + 1)) / nx, (H - m * (ny + 1)) / ny
            for j, (b, w, h, name) in enumerate(part):
                x, y = m + (cw + m) * (j % nx), m + (ch + m) * (j // nx)
                tall = ch - (18 if names else 0)
                k = min(cw / w, tall / h)
                page.insert_image(fitz.Rect(-w * k / 2, -h * k / 2, w * k / 2, h * k / 2) + (x + cw / 2, y + tall / 2) * 2, stream=b, keep_proportion=False)
                if names:
                    _label(page, name, x, y + ch - 5, cw)
        return dump(d)


def _label(page, name, x, y, wide):
    """Writes the file name under the image. Characters not in Malgun Gothic are written in a font that has them, and as □ if none does. The end is shortened if it
    exceeds the width."""
    main, by = fonts.by_menu("맑은 고딕"), {}
    for c in dict.fromkeys(name):
        try:
            by |= _fonts_for(c, main)
        except EditError:
            by[c] = None
    s = [(c, by.get(c)) if by.get(c) else ("□", main) for c in name if not "\ufe00" <= c <= "\ufe0f"]
    size = lambda s: sum(fonts.width(c, *k) for c, k in s) * 9
    while size(s) > wide - 8 and len(s) > 2:
        s = s[:-1]
    tw, x = fitz.TextWriter(page.rect), x + (wide - size(s)) / 2
    for c, k in s:
        tw.append((x, y), c, fonts.small(c, *k), 9)
        x += fonts.width(c, *k) * 9
    tw.write_text(page)


SPARE = ("malgun.ttf", "seguisym.ttf", "msyh.ttc", "msgothic.ttc", "segoeui.ttf", "leelawui.ttf", "nirmala.ttc", "ebrima.ttf", "seguiemj.ttf", "simsunb.ttf", "seguihis.ttf")  # Windows fonts used instead for characters not in Malgun Gothic


def _fonts_for(text, main):
    """{character: font that has it}. Reports if any character has no usable font."""
    out, left = {}, {c for c in text if c != "\n" and not "\ufe00" <= c <= "\ufe0f"}  # The later ones are marks that select the emoji appearance, so they are invisible
    for key in [main, *((f, 0) for f in map(fonts._find, SPARE) if f)]:
        if left:
            lack = set(fonts.missing("".join(left), *key))
            out |= dict.fromkeys(left - lack, key)
            left = lack
    left = {c for c in left if unicodedata.category(c) not in ("Cc", "Cf", "Mn")}  # Characters that do not appear on screen can be dropped
    if left:
        raise EditError("PDF로 변환하지 못했습니다. 이 PC의 글꼴로 표시할 수 없는 문자: " + ", ".join(f"{c} (U+{ord(c):04X})" for c in sorted(left)[:10])
                        + (" 등" if len(left) > 10 else "") + ". 텍스트 파일에서 해당 문자를 삭제하거나 다른 문자로 바꾼 뒤 다시 시도하세요.")
    return out


def _text(path):
    raw = Path(path).read_bytes()
    for enc in ("utf-8-sig", "cp949", "utf-16"):
        try:
            s = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise EditError("텍스트 파일을 읽지 못했습니다.")
    p, size, m = fonts.by_menu("맑은 고딕"), 10.5, 56
    s = "\n".join(s.splitlines()).replace("\t", "    ")
    by = _fonts_for(s, p)
    rows = []
    for ln in s.split("\n"):
        cur, w = "", 0
        for c in ln:
            if c not in by:
                continue
            cw = fonts.width(c, *by[c]) * size
            if w + cw > 595 - 2 * m:
                rows.append(cur)
                cur, w = "", 0
            cur, w = cur + c, w + cw
        rows.append(cur)
    small = {k: fonts.small("".join(c for c in by if by[c] == k), *k) for k in set(by.values())}
    per = 48
    with fitz.open() as d:
        for i in range(0, max(1, len(rows)), per):
            pg = d.new_page(width=595.28, height=841.89)
            tw = fitz.TextWriter(pg.rect)
            for k, r in enumerate(rows[i:i + per]):
                x = m
                for key, cs in groupby(r, by.get) if r.strip() else ():
                    t = "".join(cs)
                    tw.append((x, m + 12 + k * 15.2), t, small[key], size)
                    x += fonts.width(t, *key) * size
            tw.write_text(pg)
        for x in range(1, d.xref_length()) if max(by, default="") > "\uffff" else ():
            s = d.xref_stream(x) if d.xref_is_stream(x) else b""
            if b"beginbfchar" in s:  # The engine records emoji code points wrongly, so left alone, copying gives different characters
                d.update_stream(x, re.sub(rb"<([0-9a-f]{5,6})>", lambda g: b"<%s>" % chr(int(g[1], 16)).encode("utf-16-be").hex().encode(), s))
        return dump(d)


def to_pdf(path, password=""):
    path = Path(path).resolve()
    ext = path.suffix.lower()
    if ext == ".pdf":
        return load(path, password)[0]
    check(path)
    try:
        if ext in IMG:
            return _image(path)
        if ext in TXT:
            return _text(path)
        import pythoncom
        pythoncom.CoInitialize()
        try:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                return _hwp(path, tmp) if ext in HWP else _office(path, tmp, "w" if ext in WORD else "x" if ext in XLS else "p")
        finally:
            pythoncom.CoUninitialize()
    except EditError:
        raise
    except Exception as e:
        need = "한컴오피스" if ext in HWP else "마이크로소프트 오피스" if ext in WORD | XLS | PPT else None
        raise EditError(f"{as_is(path.name)}: PDF로 변환하지 못했습니다." + (f" 필요한 프로그램({need})이 설치되어 있는지 확인하세요." if need else "")) from e
