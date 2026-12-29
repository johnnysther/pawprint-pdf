# PyInstaller config. Build: .venv\Scripts\python -m PyInstaller --noconfirm yorang.spec
from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo)

from app import VERSION

v = (*map(int, VERSION.split(".")), 0, 0, 0)[:4]
info = VSVersionInfo(ffi=FixedFileInfo(filevers=v, prodvers=v), kids=[
    StringFileInfo([StringTable("041204B0", [StringStruct("FileDescription", "요랑이 PDF"), StringStruct("ProductName", "요랑이 PDF"),
                                             StringStruct("FileVersion", VERSION), StringStruct("ProductVersion", VERSION),
                                             StringStruct("LegalCopyright", "GNU AGPL 3.0")])]),
    VarFileInfo([VarStruct("Translation", [0x0412, 1200])])])
a = Analysis(["yorang.py"], datas=[("app/assets", "app/assets")],
             hiddenimports=["winrt.windows.media.ocr", "winrt.windows.graphics.imaging", "winrt.windows.storage.streams", "winrt.windows.globalization",
                            "winrt.windows.foundation", "winrt.windows.foundation.collections", "win32com.client.dynamic", "pythoncom"],
             excludes=["tkinter", "pytest", "PySide6.QtTest", "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick", "matplotlib", "pandas", "IPython", "setuptools", "pip"])
a.binaries = [b for b in a.binaries if not any(k in b[0].lower() for k in ("opengl32sw", "qt6qml", "qt6quick", "qt6pdf", "qt6network", "qt6virtualkeyboard", "d3dcompiler"))]
a.datas = [d for d in a.datas if "translations" not in d[0].lower() or any(k in d[0].lower() for k in ("_ko", "_ja", "_zh_cn"))]
a.scripts = [s for s in a.scripts if s[0] not in ("pyi_rth_multiprocessing", "pyi_rth_pkgutil", "pyi_rth_inspect")]  # unused setup code that only lengthens startup
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, exclude_binaries=True, name="요랑이PDF", console=False, icon=["app/assets/yorang.ico", "app/assets/pdf.ico"], version=info, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, name="요랑이PDF", upx=False)
