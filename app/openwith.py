"""Add and remove Yorang PDF in the 'Open with' list of Windows Explorer. Applies only to the user account and does not change the current default program."""
import ctypes
import os
import sys
import tempfile
import winreg

from .lang import tr

NAME, ID = "요랑이 PDF", "YorangPDF.pdf"
ROOT = winreg.HKEY_CURRENT_USER
PREVIEW, EDGE = "{8895b1c6-b41f-4c1c-a562-0d564250836f}", "{3A84F9C2-6164-485C-A7D9-4B27F8AC009E}"  # kind of component used by Explorer's preview pane, and the Edge PDF preview that comes with Windows
TOOLS = "요랑이 PDF 도구"


def _has_edge():
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Classes\CLSID\{EDGE}\InProcServer32"))
        return True
    except OSError:
        return False


def _entries(exe):
    """[(key, name, value)]"""
    kind, about, icon = rf"Software\Classes\{ID}", r"Software\YorangPDF\Capabilities", f'"{exe}",0'
    return [
        (kind, "", tr("PDF 문서")),
        (kind + r"\DefaultIcon", "", f'"{exe}",1'),
        (kind + r"\Application", "ApplicationName", tr(NAME)),
        (kind + r"\Application", "ApplicationIcon", icon),
        (kind + r"\shell\open", "FriendlyAppName", tr(NAME)),
        (kind + r"\shell\open\command", "", f'"{exe}" "%1"'),
        *([(kind + rf"\shellex\{PREVIEW}", "", EDGE)] if _has_edge() else []),  # if Yorang PDF is the default program, show it with Edge in Explorer's preview pane
        (r"Software\Classes\.pdf\OpenWithProgids", ID, ""),
        (about, "ApplicationName", tr(NAME)),  # from here on, make it appear in 'Default apps' in Windows Settings
        (about, "ApplicationDescription", tr("PDF 편집과 양식 문서 작성")),
        (about, "ApplicationIcon", icon),
        (about + r"\FileAssociations", ".pdf", ID),
        (r"Software\RegisteredApplications", NAME, about),
    ]


def _read(key, name):
    try:
        with winreg.OpenKey(ROOT, key) as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return None


def _tell():
    """Make Explorer read the changed list right away."""
    ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)


def add(exe, base=""):
    """Add to the list. If the program folder moved, update to the new location. True if anything changed. base is another location to use in tests."""
    if os.path.normcase(exe).startswith(os.path.normcase(tempfile.gettempdir())) and not base:  # run straight from a zip without extracting, it runs from a temporary folder. The location will soon be deleted, so do not register it
        return False
    todo = [(k, n, v) for k, n, v in _entries(exe) if _read(base + k, n) != v]
    for k, n, v in todo:
        with winreg.CreateKey(ROOT, base + k) as key:
            winreg.SetValueEx(key, n, 0, winreg.REG_SZ, v)
    if todo and not base:
        _tell()
    return bool(todo)


def send_to(exe=None):
    """Add the tool window to Explorer's 'Send to' menu. Remove it if there is no exe. All selected files go into one window."""
    from win32com.client import Dispatch
    sh = Dispatch("WScript.Shell")
    at = os.path.join(sh.SpecialFolders("SendTo"), tr(TOOLS) + ".lnk")
    if not exe:
        if os.path.exists(at) and os.path.normcase(sh.CreateShortcut(at).TargetPath) == os.path.normcase(sys.executable):  # remove it, but leave one made by a Yorang PDF in another folder
            os.remove(at)
        return
    s = sh.CreateShortcut(at)
    s.TargetPath, s.Arguments, s.WorkingDirectory = exe, "--tools", os.path.dirname(exe)
    s.Save()


def _drop(key):
    try:
        with winreg.OpenKey(ROOT, key, 0, winreg.KEY_ALL_ACCESS) as k:
            while winreg.QueryInfoKey(k)[0]:
                _drop(key + "\\" + winreg.EnumKey(k, 0))
        winreg.DeleteKey(ROOT, key)
    except FileNotFoundError:
        pass


def remove(base=""):
    """Remove from the list. Entries written by other programs are not touched."""
    for k in (rf"Software\Classes\{ID}", r"Software\YorangPDF"):
        _drop(base + k)
    for k, n in ((r"Software\Classes\.pdf\OpenWithProgids", ID), (r"Software\RegisteredApplications", NAME)):
        try:
            with winreg.OpenKey(ROOT, base + k, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, n)
        except OSError:
            pass
    if not base:
        _tell()


def is_default():
    """Whether this is currently the default program for opening PDFs."""
    out, n = ctypes.create_unicode_buffer(300), ctypes.c_ulong(300)
    return ctypes.windll.shlwapi.AssocQueryStringW(0, 20, ".pdf", None, out, ctypes.byref(n)) == 0 and out.value == ID  # 20 is the name (ProgID) of the program that opens the file type


def choose_default():
    """The default program is meant to be chosen by the user in Windows Settings, so open that screen."""
    from urllib.parse import quote
    os.startfile("ms-settings:defaultapps?registeredAppUser=" + quote(NAME))
