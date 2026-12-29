"""Area copy. The tools that float above a rectangle dragged on the document. Loaded on first use."""
import math

from PySide6.QtCore import QEvent, QMimeData, QRectF
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from .. import snip
from .main import Picks


class SnipBar(Picks):
    """Tools for copying or saving the dragged area as an image or text."""
    at = last = None  # the marked (page, rectangle), and the one from before the tools were hidden

    def __init__(self, win):
        super().__init__(win.view, lambda: [(t, ic, lambda f=f: win._safe(f)) for t, ic, f in (
            ("이미지로 복사", "copy", self.image), ("텍스트로 복사", "text", self.text), ("이미지로 저장", "save", self.save))])
        self.win = win
        self.view.marked.disconnect(self.offer)
        self.view.zoomed.connect(self.hide)

    def show_at(self, n, r):
        """Mark rectangle r on page n and show the tools."""
        v = self.view
        self.at = n, r
        v.mark(n, [r], "#592350c8")
        self.fill()
        seen, room = v.view_rect(n, r), v.viewport().rect()
        x, y = seen.center().x() - self.width() / 2, seen.top() - self.height() - 8
        if y < 4:
            y = min(seen.bottom() + 8, room.height() - self.height() - 4)
        self.move(int(max(4, min(x, room.width() - self.width() - 4))), int(max(4, y)))
        self.show()
        self.raise_()

    def hideEvent(self, e):
        super().hideEvent(e)
        if self.at:
            n, self.at = self.at[0], None
            if n < len(self.view.pages):
                self.view.mark(n, [])

    def eventFilter(self, w, e):
        if e.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick, QEvent.Wheel, QEvent.Resize):
            self.hide()
        return False

    # ----- Actions. Hiding the tools empties at, so use what was passed in when clicked -----
    def _box(self):
        return QRectF(self.last[1][0], self.last[1][1], self.last[1][2] - self.last[1][0], self.last[1][3] - self.last[1][1])

    def hide(self):
        self.last = self.at or self.last
        super().hide()

    def _done(self, said):
        self.win.tool("select")
        self.win.say(said)

    def _shot(self):
        n, r = self.last
        data = self.win.doc.baked()
        return self.win.job("이미지를 만드는 중입니다.", lambda step: snip.image(data, n, r))

    def image(self):
        n, _ = self.last
        if not self.win._bared_ok("복사", at=[(n, self._box())]):
            return
        png, dpi = self._shot()
        im = QImage.fromData(png)
        im.setDotsPerMeterX(math.ceil(dpi / .0254))
        im.setDotsPerMeterY(math.ceil(dpi / .0254))
        mime = QMimeData()
        mime.setImageData(im)
        QApplication.clipboard().setMimeData(mime)
        self._done("이미지를 복사했습니다.")

    def text(self):
        n, r = self.last
        if not self.win._bared_ok("복사", at=[(n, self._box())]):
            return
        data = self.win.doc.baked()
        got = self.win.job("텍스트를 확인하는 중입니다.", lambda step: snip.text(data, n, r, step), True)
        if got is None:  # canceled
            return
        said, left = got
        more = " 화면에 보이지 않는 텍스트는 제외했습니다." if left else ""
        if not said:
            return self._done("선택한 영역에 텍스트가 없습니다." + more)
        QApplication.clipboard().setText(said)
        self._done("텍스트를 복사했습니다." + more)

    def save(self):
        n, _ = self.last
        self.win._save_image(self._shot()[0], "png", n, self._box())
        self.win.tool("select")
