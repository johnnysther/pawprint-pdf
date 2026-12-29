"""Framework for writing one tutorial lesson, and functions for finding the spot on screen to point at.

A lesson is a Lesson and one task is a Step. The spot to point at (at) is a function that takes the tutorial (Tour, t below) and returns a widget or (widget, rect
inside it),
or None if it isn't on screen yet. Only the spot pointed at is lit, and the mouse works only inside it. A widget to be merely lit, such as an item name, is added
third.

When the user does a step differently, Tour handles it.
- If the result of a drag doesn't satisfy done, the document is restored to how it was at the start of the step and retry is shown. So a drag needs a done that also
checks the whole target was covered.
- Input must be exactly typed to advance, and if there are keys, they work only after the input matches.
- If the spot disappears or can is false, it goes back to an earlier step that can be redone, and the document is restored to the start of that step.
- The program's toasts disappear after a few seconds, but not while one is the spot to point at (at) or the spot shown after finishing (show).
"""
import math
from dataclasses import dataclass, field
from typing import Callable

from PySide6.QtCore import QPointF, QRect, QRectF
from PySide6.QtWidgets import QAbstractButton, QComboBox, QLabel, QLineEdit, QPlainTextEdit, QToolButton, QWidget

from ... import tourdoc
from ...forms import josa_of
from ..view import area


@dataclass
class Step:
    """One task."""
    text: str                       # Text for the speech bubble
    at: Callable                    # Spot to point at
    done: Callable | None = None    # Function that takes t and says whether it is done. Without it, doing do once counts as done
    do: str = "click"               # click, double, right, drag, type, press, read (click 'Continue' in the bubble). For read, don't write anything for the user to do
    path: Callable | None = None    # For drag, the global coordinates the mouse passes through. The hand cursor moves along this path to demonstrate
    typed: str = ""                 # Text to enter for type
    keys: tuple = ()                # Keys that may be pressed. Written like ("Return",) or ("Ctrl+Z",). For type, the key pressed after all input
    retry: str = ""                 # Text asking to try again when the drag wasn't completed or can turned false
    can: Callable | None = None     # Function that takes t and says whether what an earlier step prepared is still there. Set when using something that can change outside the tutorial, like the clipboard


@dataclass
class Lesson:
    """A lesson for learning one feature."""
    key: str                        # Name for remembering finished lessons. Changing it removes the 'Done' mark
    group: str                      # Group name in the list. Must be in lessons.GROUPS
    title: str
    steps: list                     # Step, or something like menu() that turns into several Steps at start
    end: str                        # One sentence on the result, told on finishing
    covers: tuple = ()              # Menus covered (names from acts) and toolbar buttons (names as shown on screen)
    setup: Callable | None = None   # Takes t and sets up the starting screen. Without it, page 1 of the sample document is opened. Opening a dialog here would block, so don't
    answers: dict = field(default_factory=dict)  # What to answer in place of the Windows file dialog. See Tour.answer
    side: bool = False              # Whether the page list must be visible. In a narrow window it starts collapsed
    notes: bool = False             # Whether to show the notice line at the top of the document
    show: Callable | None = None    # Spot to light up after finishing


# ---------- Spots to point at ----------
def name_of(w):
    """Name shown on the button. For an icon only, it is the name given to screen readers, without the shortcut."""
    return (w.text().strip() if hasattr(w, "text") else "") or w.accessibleName().split(" (")[0]


def button(text):
    """The button with text in the frontmost window."""
    return lambda t: t.look(QAbstractButton, lambda b: b.isEnabled() and name_of(b) == text)


def bar(name):
    """A toolbar button. The name is the one on the button or shown on mouse hover, like 'Save' or 'Zoom in'."""
    def at(t):
        b = t.look(QWidget, lambda b: b.accessibleName().split(" (")[0] == name, t.win.bar)
        if isinstance(b, QToolButton) and b.popupMode() == QToolButton.MenuButtonPopup:
            return b, b.rect().adjusted(0, 0, -18, 0)
        return b
    return at


def arrow(name):
    """The arrow of a button that has one beside it, like 'Save'."""
    def at(t):
        b = t.look(QToolButton, lambda b: b.accessibleName().split(" (")[0] == name, t.win.bar)
        return b and (b, QRect(b.width() - 18, 0, 18, b.height()))
    return at


def item(text):
    """The item with text in the open menu. Used for the toolbar and the right-click menu."""
    def at(t):
        for m in t.menus():
            for a in m.actions():
                if a.text().split("\t")[0] == text:
                    return m, m.actionGeometry(a)
    return at


def field(name):
    """The field called name in the frontmost window."""
    def at(t):
        w = t.look(QWidget, lambda w: isinstance(w, (QLineEdit, QPlainTextEdit, QComboBox)) and w.accessibleName() == name)
        return w and (w, None, t.look(QLabel, lambda x: x.text().removesuffix(" *") == name, w.parentWidget()))
    return at


def beside(text):
    """A field with its name written to the left, like 'Width'."""
    def at(t):
        a = t.look(QLabel, lambda w: w.text() == text)
        return a and a.buddy() and (a.buddy(), None, a)
    return at


def place(name, pad=6):
    """A spot recorded in tourdoc.PLACES for the sample document. pad is the margin added around it (pt). In steps where exactly that must be clicked, it is 0 so
    clicking the edge works."""
    n, (x0, y0, x1, y1) = tourdoc.PLACES[name]
    return spot(n, (x0 - pad, y0 - pad, x1 + pad, y1 + pad))


def spot(n, r):
    """Rectangle r on page n. Coordinates are pt within the page."""
    return lambda t: (t.view.viewport(), t.view.view_rect(n, r)) if n < len(t.view.pages) and t.view.pages[n].isVisible() else None


def made(kind, n=-1, pad=6):
    """Something inserted into the document. kind is a type such as Text or Picture, and n is which one."""
    def at(t):
        ms = t.items(kind)
        if ms:
            r = area(ms[n]).adjusted(-pad, -pad, pad, pad)
            return t.view.viewport(), t.view.view_rect(ms[n].page, (r.left(), r.top(), r.right(), r.bottom()))
    return at


def editor(t):
    """The text input box open over the document."""
    return t.view.editor


def thumb(n):
    """The nth page in the page list. The first page is 0."""
    def at(t):
        q = t.win.thumbs
        return (q.viewport(), q.visualItemRect(q.item(n))) if q.isVisible() and n < q.count() else None
    return at


# ---------- Drag paths ----------
def on_page(t, n, *pts):
    """Converts positions within page n to global coordinates."""
    v = t.view
    return [v.viewport().mapToGlobal(v.mapFromScene(v.pages[n].mapToScene(QPointF(*p)))) for p in pts]


def across(name, pad=2):
    """Path covering name in the sample document from top left to bottom right."""
    n, (x0, y0, x1, y1) = tourdoc.PLACES[name]
    return lambda t: on_page(t, n, (x0 - pad, y0 - pad), (x1 + pad, y1 + pad))


def pull(kind, dx, dy, corner=False):
    """Path that moves something inserted into the document by (dx, dy)pt. With corner, drags the bottom right corner that resizes it."""
    def path(t):
        m = t.items(kind)[-1]
        r = area(m)
        x, y = (r.right(), r.bottom()) if corner else (r.center().x(), r.center().y())
        return on_page(t, m.page, (x, y), (x + dx, y + dy))
    return path


# ---------- Whether the drag was completed ----------
def _goal(t, name):
    """The rectangle that must be covered for name in the sample document. For text it is the visibly inked part; for a photo, slightly inside its edges."""
    n, (x0, y0, x1, y1) = tourdoc.PLACES[name]
    rs = [c["r"] for line in t.view.page_chars(n) for c in line if c["c"].strip() and x0 <= (c["r"].x0 + c["r"].x1) / 2 <= x1 and y0 <= (c["r"].y0 + c["r"].y1) / 2 <= y1]
    if not rs:
        return QRectF(QPointF(x0, y0), QPointF(x1, y1)).adjusted(7, 7, -7, -7)
    top, low = min(r.y0 for r in rs), max(r.y1 for r in rs)
    return QRectF(QPointF(min(r.x0 for r in rs), top + (low - top) * .18), QPointF(max(r.x1 for r in rs), low - (low - top) * .12))


def covered(kind, name):
    """Whether the drag covered or enclosed all of name."""
    return lambda t: any(m.page == tourdoc.PLACES[name][0] and area(m).contains(_goal(t, name)) for m in t.items(kind))


def _along(t, name, r):
    """Whether rectangle r passes over name, a single line of text, from start to end. A character or two may be missed."""
    g = _goal(t, name)
    return g.top() - 5 < r.center().y() < g.bottom() + 5 and min(r.right(), g.right()) - max(r.left(), g.left()) > g.width() * .85


def lined(kind, name):
    """Whether a line was drawn over name, a single line of text, from start to end."""
    return lambda t: any(m.page == tourdoc.PLACES[name][0] and _along(t, name, area(m)) for m in t.items(kind))


def picked(name):
    """Whether name, a single line of text, was selected from start to end."""
    def done(t):
        n, rs = t.view.selected_rects()
        return n == tourdoc.PLACES[name][0] and any(_along(t, name, QRectF(QPointF(*r[:2]), QPointF(*r[2:]))) for r in rs)
    return done


def moved(kind, far):
    """Whether something inserted into the document was moved farther than far (pt)."""
    def done(t):
        a, b = area([m for m in t.was.made if isinstance(m, kind)][-1]).center(), area(t.items(kind)[-1]).center()
        return math.dist(a.toTuple(), b.toTuple()) > far
    return done


# ---------- Things split into several steps ----------
class menu:
    """Steps for choosing an item from the top menu. Points at the menu name, submenu and item in turn. key is a name from acts."""

    def __init__(self, key, done=None, more=""):
        """done is what to check after the item is chosen, and more is text appended to the last bubble."""
        self.key, self.done, self.more = key, done, more

    def steps(self, t):
        way = _way(t.win.menuBar(), t.win.acts[self.key])
        out = []
        for i, (owner, a) in enumerate(way):
            name, last = a.text().split("\t")[0], i == len(way) - 1
            sub = a.menu()
            out.append(Step(f"'{name}'{josa_of(name, '을')} 선택하세요." + (" " + self.more if last and self.more else "") if i else f"'{name}' 메뉴를 클릭하세요.",
                            lambda t, m=owner, a=a: (m, m.actionGeometry(a)) if m.isVisible() else None, self.done if last else lambda t, m=sub: m.isVisible()))
        return out


class press:
    """Step for clicking the toolbar button name. If the window is too narrow to have the button, the same feature is chosen from the menu. key is a name from acts."""

    def __init__(self, name, key, done, text=""):
        self.name, self.key, self.done, self.text = name, key, done, text or f"'{name}'{josa_of(name, '을')} 클릭하세요."

    def steps(self, t):
        return [Step(self.text, bar(self.name), self.done)] if bar(self.name)(t) else menu(self.key, self.done).steps(t)


def _way(owner, act):
    """[(menu, item)] passed through from the menu bar to item act."""
    for a in owner.actions():
        if a is act or a == act:
            return [(owner, a)]
        if a.menu() and (rest := _way(a.menu(), act)):
            return [(owner, a), *rest]
    return []


class choose:
    """Steps for choosing from a list. Opens the list, then points at the item with text. at is the function that finds the list."""

    def __init__(self, at, text, say, done=None):
        self.at, self.text, self.say, self.done = at, text, say, done

    def steps(self, t):
        def row(t):
            w = self.at(t)
            v = w.view() if w else None
            i = w.findText(self.text) if w else -1
            return (v.viewport(), v.visualRect(w.model().index(i, w.modelColumn()))) if v and v.isVisible() and i >= 0 else None
        return [Step(self.say, self.at, lambda t: self.at(t) and self.at(t).view().isVisible()),
                Step(f"'{self.text}'{josa_of(self.text, '을')} 선택하세요.", row, self.done or (lambda t: self.at(t) and self.at(t).currentText() == self.text and not self.at(t).view().isVisible()))]
