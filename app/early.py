"""Starts the slow preparation that Windows does during startup early, on another thread. If any of it fails, Qt does it itself when making the window, so it is only
slower.
Qt loads and checks the graphics driver when making the first window (about 0.2 s) and scans all fonts on the PC when first measuring text (about 0.1 s). Both are
Windows work, so they can run while components are loading,
and once done, later times finish immediately."""
import ctypes
import os
import threading

_kept, _jobs = [], []
_PTR = ctypes.c_void_p
_FACTORY = bytes.fromhex("5aee59b838d85b4ba2e81adc7d93db48")  # IDWriteFactory


def _call(o, at, *args, kinds=()):
    """Calls function number at of COM object o."""
    table = ctypes.cast(o, ctypes.POINTER(ctypes.POINTER(_PTR)))[0]
    return ctypes.WINFUNCTYPE(ctypes.c_long, _PTR, *kinds)(table[at])(o, *args)


def _graphics():
    make = ctypes.WinDLL("d3d9").Direct3DCreate9
    make.restype = _PTR
    if got := make(32):  # Do not release until the window is made, so the driver stays loaded
        _kept.append(_PTR(got))


def _letters():
    f, all_, u32 = _PTR(), _PTR(), ctypes.c_uint32
    if ctypes.WinDLL("dwrite").DWriteCreateFactory(0, _FACTORY, ctypes.byref(f)) or not f:
        return
    _kept.append(f)
    if _call(f, 3, ctypes.byref(all_), 0, kinds=(_PTR, ctypes.c_int)) or not all_:  # GetSystemFontCollection
        return
    _kept.append(all_)
    for i in range(_call(all_, 3)):  # GetFontFamilyCount
        family = _PTR()
        if _call(all_, 4, i, ctypes.byref(family), kinds=(u32, _PTR)):  # GetFontFamily
            continue
        for k in range(_call(family, 4)):  # GetFontCount
            font = _PTR()
            if not _call(family, 5, k, ctypes.byref(font), kinds=(u32, _PTR)):  # GetFont
                _call(font, 2)
        _call(family, 2)


def _quiet(fn):
    try:
        fn()
    except Exception:  # noqa: S110  The program starts anyway even if preparation fails
        pass


def far(path):
    """Whether the file is on a network. Looks only at the path without asking the network."""
    root = os.path.splitdrive(os.path.abspath(path))[0]
    return root.startswith("\\\\") and not root.startswith(("\\\\?\\", "\\\\.\\")) or root.upper().startswith("\\\\?\\UNC") or len(root) == 2 and ctypes.windll.kernel32.GetDriveTypeW(root + "\\") == 4  # DRIVE_REMOTE


_first = []  # [(path, thread, [(content, (modified time, size))])] PDF received at startup


def read(path):
    """Reads the PDF received at startup on another thread while components load. Even a large file is fully read by the time the window appears."""
    got, path = [], os.path.abspath(path)

    def run():
        st = os.stat(path)  # Stat first so a change during reading can be detected
        with open(path, "rb") as f:
            got.append((f.read(), (st.st_mtime_ns, st.st_size)))
    t = threading.Thread(target=_quiet, args=(run,), daemon=True)
    try:
        t.start()
    except RuntimeError:
        return
    _first.append((path, t, got))


def taken(path):
    """Hands out, only once, the (content, (modified time, size)) read by read. None if reading failed or the file changed since."""
    if not _first or _first[0][0] != path:
        return None
    _, t, got = _first.pop()
    t.join()
    try:
        st = os.stat(path)
    except OSError:
        return None
    return got[0] if got and got[0][1] == (st.st_mtime_ns, st.st_size) else None


def start(files=()):
    if len(files) == 1 and files[0].lower().endswith(".pdf") and not far(files[0]):
        read(files[0])
    for fn in (_graphics, _letters):
        t = threading.Thread(target=_quiet, args=(fn,), daemon=True)
        try:
            t.start()
        except RuntimeError:  # Not enough memory to create a thread
            continue
        _jobs.append(t)


def done():
    """Releases what was held, after the window appears."""
    _first.clear()
    def let_go():
        for t in _jobs:
            t.join()
        while _kept:
            _call(_kept.pop(), 2)  # Release
    if _jobs:
        _quiet(threading.Thread(target=_quiet, args=(let_go,), daemon=True).start)
