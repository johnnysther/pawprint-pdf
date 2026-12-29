"""Bar shown beside the text box while editing page content, for changing the font, size, weight and color of the line."""
from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QCheckBox, QColorDialog, QDoubleSpinBox, QFrame, QHBoxLayout, QToolButton

from . import theme
from .widgets import FontBox

COLORS = ["#000000", "#1f3fae", "#d92d20"]


class StyleBar(QFrame):
    changed = Signal()

    def __init__(self, view, ed, style):
        """style is the current look of the line {font, size, bold, color}. look holds only what was changed from it."""
        super().__init__(view.viewport(), objectName="tip")
        self.ed, self.was, self.now, self.asking = ed, dict(style), dict(style), False
        self.setCursor(Qt.ArrowCursor)
        self.font_ = FontBox(view.store, style["font"])
        if self.font_.currentText() != style["font"]:  # The document's own font isn't in the list
            self.font_.blockSignals(True)
            self.font_.insertItem(0, style["font"])
            self.font_.setCurrentIndex(0)
            self.font_.blockSignals(False)
        self.font_.setFixedWidth(150)
        self.size_ = QDoubleSpinBox(minimum=1, maximum=400, decimals=1, singleStep=.5, value=style["size"], suffix=" pt")
        self.size_.setFixedWidth(84)
        self.size_.setAccessibleName("크기")
        self.size_.setToolTip("크기")
        self.bold = QCheckBox("굵게", checked=style["bold"])
        self.font_.chosen.connect(lambda v: self._put(font=v))
        self.size_.valueChanged.connect(lambda v: self._put(size=round(v, 1)))
        self.bold.toggled.connect(lambda v: self._put(bold=v))
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(6)
        for w in (self.font_, self.size_, self.bold):
            lay.addWidget(w)
        self.dots = []
        for c in dict.fromkeys([style["color"].lower(), *COLORS]):
            b = QToolButton(self)
            b.setFixedSize(22, 22)
            b.setToolTip("현재 색" if c == style["color"].lower() else c)
            b.setAccessibleName(f"색 {c}")
            b.clicked.connect(lambda *_, c=c: self._put(color=c))
            self.dots.append((c, b))
            lay.addWidget(b)
        self.more = QToolButton(self, text="다른 색")
        self.more.clicked.connect(self._more)
        lay.addWidget(self.more)
        self._mark()
        self.adjustSize()
        QApplication.instance().focusChanged.connect(self._focus)

    @property
    def look(self):
        return {k: v for k, v in self.now.items() if v != self.was[k]}

    def _put(self, **k):
        if all(self.now[a] == v for a, v in k.items()):
            return
        self.now |= k
        self._mark()
        self.changed.emit()

    def _mark(self):
        for c, b in self.dots:
            on = c == self.now["color"].lower()
            b.setStyleSheet(f"background: {c}; border: {2 if on else 1}px solid {theme.ACCENT if on else '#aab3bf'}; border-radius: 11px;")

    retheme = _mark

    def _more(self):
        self.asking = True
        c = QColorDialog.getColor(QColor(self.now["color"]), self.window(), "색 선택")
        self.asking = False
        if c.isValid() and not self.ed.over:
            self._put(color=c.name())
        if not self.ed.over:
            self.ed.setFocus()

    def owns(self, w):
        """Whether w is the bar, something in it, or a list opened from it."""
        while w and w is not self:
            w = w.parentWidget()
        return w is self

    def _focus(self, old, new):
        """Leaving the bar for somewhere other than the text box finishes the edit, as leaving the text box does."""
        if new and not self.ed.over and not self.asking and self.owns(old) and new is not self.ed and not self.owns(new):
            self.ed.finish()

    def place(self):
        """Above the text box, or below it if there is no room."""
        box, area = self.ed.geometry(), self.parentWidget().rect()
        y = box.top() - self.height() - 6
        if y < 2:
            y = min(box.bottom() + 6, area.height() - self.height() - 2)
        self.move(QPoint(max(2, min(box.left(), area.width() - self.width() - 2)), y))
        self.raise_()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            return self.ed.finish(False)
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            return self.ed.setFocus()
        super().keyPressEvent(e)

    def mousePressEvent(self, e):  # Keep a click between the controls from reaching the page
        e.accept()

    def wheelEvent(self, e):
        e.accept()

    def close_(self):
        QApplication.instance().focusChanged.disconnect(self._focus)
        self.hide()
        self.deleteLater()
