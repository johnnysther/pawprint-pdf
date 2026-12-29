"""Checks off the UI thread whether files exist and when they changed. On a disconnected network folder, a single query can take over 20 seconds, so asking from the
UI thread keeps the window from appearing or freezes it.

To let the program exit even when no answer comes, daemon threads that nobody waits for are used instead of QThread. A thread only writes to the list it was given
and never touches UI objects."""
import os
import threading
import time

from PySide6.QtCore import QObject, QTimer
from shiboken6 import isValid

from ..early import far  # noqa: F401  UI code imports it from here

GONE = False  # Checked and found missing


def _start(work):
    try:
        threading.Thread(target=work, daemon=True, name="파일 확인").start()
        return True
    except RuntimeError:  # Couldn't create a thread. Treat as not checked
        return False


def aside(owner, work, then):
    """Runs work on another thread and, when done, calls then(returned value, error) on the UI thread. Not called if owner is gone."""
    if not isValid(owner):
        return
    got = []

    def run():
        try:
            got.append((work(), None))
        except Exception as e:
            got.append((None, e))
    if not _start(run):
        got.append((None, RuntimeError("파일 확인을 시작하지 못했습니다.")))
    t = QTimer(owner, interval=20)

    def look():
        if got:
            t.stop()
            t.deleteLater()
            then(*got[0])
    t.timeout.connect(look)
    t.start()


def _look(path):
    if not os.path.exists(path):
        return GONE
    try:
        s = os.stat(path)
        return s.st_mtime, (s.st_dev, s.st_ino)
    except OSError:
        return 0, None


def _root(path):
    return os.path.splitdrive(os.path.abspath(path))[0].lower()


class There(QObject):
    """Checks in the background whether files exist and remembers it. known is {path: GONE or (modified time, unique file ID)}; ones not yet known aren't in it.
    One thread asks per drive or shared folder. A disconnected one doesn't delay the rest, and threads don't pile up on one that doesn't answer."""

    def __init__(self, parent):
        super().__init__(parent)
        self.known, self.busy, self.asks, self.got = {}, {}, [], []  # busy is {drive being asked: when asking started}, got is where threads write answers
        self.timer = QTimer(self, singleShot=True, timeout=self.take)

    def look(self, paths, then=None):
        """Checks paths and calls then(what was checked this time) as each answer arrives. Returns the dict that will hold what was checked this time."""
        self.take()
        ask = dict.fromkeys(paths), {}, then
        self.asks.append(ask)
        self._ask(ask[0])
        self.timer.start(15)
        return ask[1]

    def _ask(self, paths):
        roots, got = {}, self.got
        for p in paths:
            roots.setdefault(_root(p), []).append(p)
        for r, ps in roots.items():
            if r in self.busy:  # Ask the rest once the current query finishes
                continue

            def run(r=r, ps=ps):
                for p in ps:
                    try:
                        got.append((p, _look(p)))
                    except Exception:  # Text that can't be used as a path is treated as existing, and reported when opened
                        got.append((p, (0, None)))
                got.append((None, r))
            self.busy[r] = time.monotonic()
            if not _start(run):
                del self.busy[r]
                for want, *_ in self.asks:
                    for p in ps:
                        want.pop(p, None)

    def take(self):
        """Collects the answers that arrived in the meantime. Doesn't wait."""
        new, done = [], []
        while self.got:
            p, x = self.got.pop(0)
            if p is None:
                done.append(x)
                continue
            self.known[p] = x
            for ask in self.asks:
                if p in ask[0]:
                    del ask[0][p]
                    ask[1][p] = x
                    if not any(a is ask for a in new):
                        new.append(ask)
        for r in done:
            self.busy.pop(r, None)
        if done:
            self._ask({p: None for want, *_ in self.asks for p in want})
        self.asks = [a for a in self.asks if a[0]]
        if self.asks:
            self.timer.start(15 if any(time.monotonic() - t < 1 for t in self.busy.values()) else 250)
        for _, now, then in new:
            if then:
                then(now)
