import gc
import sys

gc.disable()  # nothing to clean up while components load. It only slows startup, so turn it off; widgets.tidy_here takes over when the window is created


def readable():
    """The component loading code in the distributed build quits the program (SystemExit) if it cannot find the executable. Turn that into an ordinary error so edits are
kept and the user is told."""
    if not getattr(sys, "frozen", False):
        return
    from pyimod01_archive import ZlibArchiveReader
    old = ZlibArchiveReader.extract

    def extract(self, name, raw=False):
        try:
            return old(self, name, raw)
        except (SystemExit, OSError) as e:
            raise ImportError(f"{name}: {e}", name=name) from e
    ZlibArchiveReader.extract = extract


if __name__ == "__main__":
    if sys.argv[1:2] == ["--self-test"] and len(sys.argv) in (3, 4):
        readable()
        from app import check
        sys.exit(check.run(*sys.argv[2:]))
    if sys.argv[1:] in (["--register"], ["--unregister"], ["--default"]):  # the installer calls this after installing and before uninstalling
        from app import lang, library, openwith
        lang.pick(library.Settings().get("lang", ""), False)
        if sys.argv[1] == "--unregister":
            openwith.remove()
        elif sys.argv[1] == "--default":
            library.Settings().set("openwith", True)
            openwith.add(sys.executable)
            if not openwith.is_default():
                import ctypes
                ctypes.windll.user32.MessageBoxW(None, lang.tr("Windows 설정이 열리면 '.pdf'에 연결된 앱을 클릭한 뒤 '요랑이 PDF'를 선택하세요."), lang.tr(openwith.NAME), 0x10040)  # information icon, topmost
                openwith.choose_default()
        elif library.Settings().get("openwith", True):
            openwith.add(sys.executable)
        if sys.argv[1] != "--default":
            try:
                openwith.send_to(sys.executable if sys.argv[1] == "--register" else None)
            except Exception as e:  # the rest still installs on PCs that block creating shortcuts
                library.log_error(e)
        sys.exit(0)
    readable()
    if not sys.argv[1:2] or not sys.argv[1].startswith("--"):
        from app import door
        try:
            for _ in range(9):  # opening several files together starts them almost at once. If another has started receiving meanwhile, hand over again
                took = door.hand_over(sys.argv[1]) if len(sys.argv) == 2 else None
                if took:  # opened as a tab in the running window
                    sys.exit(0)
                if took is False or door.door.open() or len(sys.argv) != 2:  # if not taken, open in this window
                    break
        except OSError:  # if handover fails, open in this window
            pass
    from app import early
    early.start(sys.argv[1:])
    if sys.argv[1:2] == ["--tools"]:
        from app.ui.mini import main
        sys.exit(main(sys.argv[2:]))
    if sys.argv[1:] == ["--tour"]:
        from app.ui.tour import main
    else:
        from app.ui.main import main
    sys.exit(main())
