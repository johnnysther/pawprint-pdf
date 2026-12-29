"""Read a file as PDF. Kept apart from the heavy tool windows (tools) because it is needed as soon as a document is opened."""
from pathlib import Path

from PySide6.QtWidgets import QInputDialog, QLineEdit

from .. import convert, engine
from ..lang import raw
from ..engine import EditError
from .widgets import FZ, run_job


def read_any(parent, path, aside=False):
    """Convert to PDF and read. Asks for the password if there is one. None if canceled. With aside, reads separately so the window does not freeze on a long PDF."""
    pw = ""
    while True:
        try:
            if Path(path).suffix.lower() == ".pdf":
                if aside:
                    return run_job(parent, f"'{raw(Path(path).name)}' 파일을 읽는 중입니다.", lambda step: engine.load(path, pw))
                with FZ:
                    return engine.load(path, pw)
            convert.check(path)
            data = run_job(parent, f"'{raw(Path(path).name)}' 파일을 PDF로 변환하는 중입니다.", lambda step: convert.to_pdf(path))
            return (data, engine.Info()) if data else None
        except PermissionError:
            pw, ok = QInputDialog.getText(parent, "암호", f"{raw(Path(path).name)}\n" + ("암호가 일치하지 않습니다. 다시 입력하세요." if pw else "이 PDF를 열려면 암호를 입력하세요."),
                                          QLineEdit.Password)
            if not ok:
                return None
        except (EditError, *engine.BAD) as e:  # so that the file can be identified even when multiple files were added
            name, why = Path(path).name, str(e) if isinstance(e, EditError) else "PDF를 열지 못했습니다. PDF 형식인지, 파일이 손상되지 않았는지 확인하세요."
            raise convert.FileError({path: why.removeprefix(f"{raw(name)}: ")}) from e
