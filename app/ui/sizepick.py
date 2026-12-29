"""Field for setting the maximum size of split files. Shared by the 'Split and merge pages' window and the Yorang PDF tools."""
from PySide6.QtWidgets import QComboBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QWidget

MB = 1024 * 1024
READY = 5, 10, 25


def told(limit):
    """Size to write in the notice."""
    return f"{limit / MB:g}MB"


class SizePick(QWidget):
    def __init__(self, now=10):
        super().__init__()
        self.kind, self.own = QComboBox(), QDoubleSpinBox(minimum=.1, maximum=2000, decimals=1, value=now, suffix=" MB")
        for n in READY:
            self.kind.addItem(f"{n}MB", n)
        self.kind.addItem("직접 입력", 0)
        self.kind.setAccessibleName("파일당 최대 크기")
        self.own.setAccessibleName("크기 직접 입력")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.kind)
        lay.addWidget(self.own)
        lay.addStretch(1)
        self.kind.currentIndexChanged.connect(lambda: self.own.setVisible(not self.kind.currentData()))
        self.own.hide()
        self.set(now)

    def set(self, n):
        self.kind.setCurrentIndex(READY.index(n) if n in READY else len(READY))
        self.own.setValue(n)

    def mb(self):
        self.own.interpretText()
        return self.kind.currentData() or round(self.own.value(), 1)

    def limit(self):
        """The chosen size (bytes)."""
        return int(self.mb() * MB)


def ask_size(parent, now=10):
    """Ask for a size. Returns (size, whether it was set)."""
    from .tools import Box
    b, pick = Box(parent, "파일 크기 기준으로 분할", "분할", "저장한 파일이 지정한 크기를 넘지 않도록 페이지 순서대로 분할합니다."), SizePick(now)
    f = QFormLayout()
    f.addRow("파일당 최대 크기", pick)
    b.body.addLayout(f)
    return bool(b.exec()) and pick
