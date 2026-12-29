"""Lengths on screen. The program works in mm; people who use inches see and type inches."""
from PySide6.QtWidgets import QDoubleSpinBox, QSpinBox

from .. import lang
from ..lang import raw

INCH = 25.4


class Inches(QDoubleSpinBox):
    """A box whose value is in mm while it shows and takes inches."""

    def __init__(self, minimum=0, maximum=99.99, value=None, step=1):
        super().__init__(decimals=4, minimum=minimum, maximum=maximum, suffix=" in", singleStep=INCH / 20 * step)
        if value is not None:
            self.setValue(value)

    def textFromValue(self, v):
        return self.locale().toString(v / INCH, "f", 2)

    def valueFromText(self, s):
        s = s.removesuffix(self.suffix()).strip()
        if s == self.textFromValue(self.value()):  # Leaving the box must not round the length
            return self.value()
        v, ok = self.locale().toDouble(s)
        return v * INCH if ok else self.value()

    def validate(self, s, at):
        from PySide6.QtGui import QValidator
        t = s.removesuffix(self.suffix()).strip()
        if not t or t in "-.,":
            return QValidator.Intermediate, s, at
        v, ok = self.locale().toDouble(t)
        if not ok:
            return QValidator.Invalid, s, at
        return QValidator.Acceptable if self.minimum() - .13 <= v * INCH <= self.maximum() + .13 else QValidator.Intermediate if v * INCH < self.minimum() else QValidator.Invalid, s, at


def length(minimum=0, maximum=99.99, value=None, whole=False):
    """Box for a length in mm. With whole, millimeters have no decimals."""
    if lang.inches():
        return Inches(minimum, maximum, value)
    if whole:
        return QSpinBox(minimum=minimum, maximum=maximum, value=value or 0, suffix=" mm")
    return QDoubleSpinBox(minimum=minimum, maximum=maximum, value=value or 0, suffix=" mm", decimals=1)


def said(mm):
    """One length as text."""
    return raw(f"{mm / INCH:.2f} in" if lang.inches() else f"{mm:g} mm")


def sides(w, h, whole=True):
    """Width and height as text."""
    return raw(f"{round(w / INCH, 2):g} x {round(h / INCH, 2):g} in" if lang.inches() else f"{w:.0f} x {h:.0f} mm" if whole else f"{w:g} x {h:g} mm")
