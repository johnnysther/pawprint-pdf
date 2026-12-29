"""Hands a file opened from Explorer to the already running window. The receiving window opens it in a tab.

It is used first thing during startup, so only what Windows provides is used. If the handover fails for any reason, this program opens its own window."""
import ctypes
import os
import threading
import time
import zlib
from ctypes import wintypes

K = ctypes.WinDLL("kernel32", use_last_error=True)
K.CreateNamedPipeW.restype = K.CreateFileW.restype = wintypes.HANDLE
K.CreateNamedPipeW.argtypes = [wintypes.LPCWSTR, *[wintypes.DWORD] * 6, ctypes.c_void_p]
K.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
for f, args in ((K.ConnectNamedPipe, [wintypes.HANDLE, ctypes.c_void_p]), (K.DisconnectNamedPipe, [wintypes.HANDLE]), (K.CloseHandle, [wintypes.HANDLE]),
                (K.GetNamedPipeServerProcessId, [wintypes.HANDLE, ctypes.c_void_p]), (K.WaitNamedPipeW, [wintypes.LPCWSTR, wintypes.DWORD]),
                (K.PeekNamedPipe, [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, *[ctypes.c_void_p] * 3]), (K.ReadFile, [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]), (K.WriteFile, [wintypes.HANDLE, ctypes.c_char_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p])):
    f.argtypes = args
NONE = wintypes.HANDLE(-1).value
MOST = 1 << 16  # Longest text exchanged at once
OPEN = b"open:"
BUSY, REPLY, READY = 10, 3, 1.2  # Seconds to queue while another file is being received, to wait for a reply, and for the running window to reply


def _name():
    """A name that differs per logged-in user and per data location."""
    n = wintypes.DWORD()
    K.ProcessIdToSessionId(os.getpid(), ctypes.byref(n))
    who = f"{os.environ.get('USERDOMAIN', '')}/{os.environ.get('USERNAME', '')}/{os.environ.get('YORANG_DATA', '')}"
    return rf"\\.\pipe\YorangPDF-2-{n.value}-{zlib.crc32(who.encode()):08x}"


def _read(h):
    buf, n = ctypes.create_string_buffer(MOST), wintypes.DWORD()
    return buf.raw[:n.value] if K.ReadFile(h, buf, MOST, ctypes.byref(n), None) else b""


def _linked(h):
    """Whether the other side is still connected, and the length of the incoming text."""
    n = wintypes.DWORD()
    return bool(K.PeekNamedPipe(h, None, 0, None, ctypes.byref(n), None)), n.value


def _reply(h, sec):
    """Reply received within sec seconds. Gives up waiting if the other side is stuck."""
    end = time.monotonic() + sec
    while time.monotonic() < end:
        there, n = _linked(h)
        if not there or n:
            return _read(h) if n else b""
        time.sleep(.004)
    return b""


def hand_over(path):
    """Hands a file to the running window. True if that window accepted it, False if it declined or did not reply, None if no window is running."""
    name, end = _name(), time.monotonic() + BUSY
    while (h := K.CreateFileW(name, 0xC0000000, 0, None, 3, 0x00100000, None)) == NONE:  # Read and write, existing only. Keeps the receiver from borrowing this program's privileges
        if ctypes.get_last_error() != 231:  # 231: busy receiving another file
            return None
        if time.monotonic() > end:
            return False
        K.WaitNamedPipeW(name, 200)
    try:
        pid, n = wintypes.DWORD(), wintypes.DWORD()
        if K.GetNamedPipeServerProcessId(h, ctypes.byref(pid)):
            ctypes.windll.user32.AllowSetForegroundWindow(pid.value)  # Allow the receiving window to come to the front
        mode = wintypes.DWORD(2)
        K.SetNamedPipeHandleState(wintypes.HANDLE(h), ctypes.byref(mode), None, None)
        said = OPEN + os.path.abspath(path).encode("utf-8", "surrogatepass")
        return len(said) < MOST and bool(K.WriteFile(h, said, len(said), ctypes.byref(n), None)) and _reply(h, REPLY) == b"yes"
    finally:
        K.CloseHandle(h)


class Ask:
    """One handed-over file. The UI replies with answer whether it accepts."""

    def __init__(self, path, there=lambda: True):
        self.path, self.there, self.yes, self.over, self.lock, self.told, self.sent = path, there, False, False, threading.Lock(), threading.Event(), threading.Event()  # there is a function that asks whether the sender is still waiting

    def answer(self, yes):
        """Answers whether to accept. Returns False if the sender tired of waiting and already opened the file itself. To avoid opening twice, open only after seeing
        that the reply was delivered."""
        with self.lock:
            if self.over or not self.there():
                self.over = True
                return False
            self.yes, self.over = yes, True
        self.told.set()
        return yes and self.sent.wait() and self.yes  # The receiving thread reports in every case

    def wait(self, sec):
        self.told.wait(sec)
        with self.lock:
            self.over = True
            return self.yes


class Door:
    """Thread that receives files while the program runs. Only the first window started receives."""

    def __init__(self):
        self.ring, self.waiting, self.job = None, [], None  # ring is the function to call when a file arrives (called from another thread), waiting is what arrived before the UI was ready

    def open(self):
        """Starts receiving if no other window is. Called again after that window closes, this window receives."""
        if self.job and self.job.is_alive():
            return True
        h = K.CreateNamedPipeW(_name(), 0x00080003, 0x0000000E, 1, MOST, MOST, 0, None)  # Only one instance, only programs on this PC, in message units
        if h == NONE:
            return False
        self.job = threading.Thread(target=self._serve, args=(h,), daemon=True, name="파일 받기")
        try:
            self.job.start()
        except RuntimeError:
            K.CloseHandle(h)
            self.job = None
        return self.job is not None

    def _serve(self, h):
        try:
            while K.ConnectNamedPipe(h, None) or ctypes.get_last_error() == 535:  # 535: already connected before waiting
                yes, a = False, None
                try:
                    got = _reply(h, 1)
                    path = got[len(OPEN):].decode("utf-8", "surrogatepass")
                    if got.startswith(OPEN) and "\0" not in path and os.path.isabs(path):
                        a = Ask(path, lambda: _linked(h)[0])
                        self.waiting.append(a)
                        if self.ring:
                            self.ring()
                        yes = a.wait(READY if self.ring else REPLY - .5)  # If still starting, wait until the window appears
                except (ValueError, RuntimeError):  # Text sent by another program, or the window closed
                    pass
                n = wintypes.DWORD()
                sent = K.WriteFile(h, b"yes" if yes else b"no", 3 if yes else 2, ctypes.byref(n), None)
                if a:
                    a.yes = yes and bool(sent)
                    a.sent.set()
                end = time.monotonic() + REPLY  # Wait until the reply is read. FlushFileBuffers does not return if the other side does not read
                while sent and _linked(h)[0] and time.monotonic() < end:
                    time.sleep(.002)
                K.DisconnectNamedPipe(h)
        finally:
            K.CloseHandle(h)


door = Door()
