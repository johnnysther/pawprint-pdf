"""Recover work that could not be saved. The document being worked on is written separately to this PC's data folder every few seconds and deleted when saved or
closed.

Content from before covering is written too, so covers can be moved or removed after recovery; it is therefore encrypted so only the currently logged-in Windows user
can open it.
"""
import base64
import ctypes
import json
import os
import shutil
import threading
import time
from ctypes import wintypes
from dataclasses import asdict, dataclass
from pathlib import Path

from . import blanks, library
from .engine import EditError, Info, Ink, Note, Mask, Patch, Picture, Stamp, Text, fitz, load_bytes, opened, seal_up, stamp

KINDS = {k.__name__: k for k in (Picture, Patch, Text, Mask, Ink, Note, Stamp, str)}  # The field type (Blank) is in kind_of
DAYS = 30  # Anything older than this is deleted
HEAD = b"YORANG-LOCKED\n"  # Header of an encrypted file. Files written before encryption was used do not have it
PIECE = 1 << 20  # Size encrypted at a time. Split so that writing a large document can be stopped right away


def _root():
    return library.DATA / "recover"


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def _windows(name, b):
    """b transformed by the crypt32 function name (CryptProtectData or CryptUnprotectData). The second-to-last argument, 1, means do not show a window."""
    was, new = ctypes.create_string_buffer(b, len(b)), _Blob()
    if not getattr(ctypes.windll.crypt32, name)(ctypes.byref(_Blob(len(b), ctypes.addressof(was))), None, None, None, None, 1, ctypes.byref(new)):
        raise OSError(f"{name}: {ctypes.FormatError()}")
    try:
        return ctypes.string_at(new.data, new.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(new.data))


def lock_up(b, going=lambda: True):
    """Encrypted so only the currently logged-in Windows user can open it. Stops and returns None if going returns False."""
    out = [HEAD]
    for at in range(0, len(b), PIECE):
        if not going():
            return None
        x = _windows("CryptProtectData", b[at:at + PIECE])
        out += [len(x).to_bytes(4, "little"), x]
    return b"".join(out)


def unlock(b):
    """Decrypt what lock_up encrypted. Unencrypted data is returned as is. OSError if written by another user or corrupted."""
    if not b.startswith(HEAD):
        return b
    out, at = [], len(HEAD)
    while at < len(b):
        n = int.from_bytes(b[at:at + 4], "little")
        out.append(_windows("CryptUnprotectData", b[at + 4:at + 4 + n]))
        at += 4 + n
    return b"".join(out)


def kind_of(name):
    return blanks.Blank if name == "Blank" else KINDS[name]


def pack(items):
    out = []
    for i in items:
        d = asdict(i)
        if "png" in d:
            d["png"] = base64.b64encode(i.png).decode()
        out.append([type(i).__name__, d])
    return out


def unpack(rows):
    out = []
    for k, d in rows:
        if "png" in d:
            d["png"] = base64.b64decode(d["png"])
        if "parts" in d:
            d["rect"], d["parts"] = tuple(d["rect"]), [tuple(p) for p in d["parts"]]
        d.update({n: tuple(d[n]) for n in ("part", "was") if n in d})
        if "burnt" not in d:  # The previous version did not record whether it was copied while covered. Disallow changing it
            d.update(burnt=True, kin="")
        kind, room = kind_of(k), d.get("room")
        out.append(kind(**{n: v for n, v in d.items() if n in kind.__dataclass_fields__} if hasattr(kind, "__dataclass_fields__") else d))  # Drop values that exist only in other versions
        if kind is Ink and d.get("label") and not d.get("spot"):  # The previous version placed dimension text by the page size (room). Keep it at that position so covered text does not come out of the cover
            from .shapes import place
            out[-1].spot = place(out[-1], tuple(room)) if room else place(out[-1])
    return out


class Keeper:
    """The recovery folder used by one window. The lock file is kept open, so it is not deleted while the program is alive."""

    def __init__(self, gate):
        self.gate, self.dir, self.lock, self.job, self.base, self.n = gate, None, None, None, None, 0
        self.failed = False  # Whether the last write failed. If so, it must be written again even if the content is the same
        self.quit = False  # Whether what was being written is no longer needed

    def keep(self, data, items, info, kinds, name, src, folder, originals=(), out=None, more=None):
        """Write separately so the screen does not freeze. False if the previous one is still being written or the destination cannot be created. items also includes
manually added fields. out is (last saved file, its stamp then)."""
        if self.job and self.job.is_alive():
            return False
        if not self.dir:
            d = _root() / f"{int(time.time())}_{os.getpid()}"
            while d.exists():  # Do not overwrite the recovery copy of the document just closed
                d = d.with_name(d.name + "_1")
            try:
                d.mkdir(parents=True, exist_ok=True)
                self.lock = open(d / "lock", "w")
            except OSError as e:
                self.failed = True
                library.log_error(e)
                return False
            self.dir = d
        self.failed = False
        state = {"name": name, "out": out, "src": src, "folder": folder, "originals": list(originals), "kinds": [k.__name__ for k in kinds], "time": time.time(),
                 "info": {"encrypted": info.encrypted, "perms": info.perms, "signed": info.signed, "lock": info.lock}, "secret": bool(info.password), "boxed": True, **(more or {})}
        what = data, pack(items), info, state
        job, self.job = threading.Thread(target=self._write, args=what, daemon=True), None
        try:
            job.start()
        except RuntimeError as e:  # On a PC where a thread cannot be created, write right here
            library.log_error(e)
            self._write(*what)
            return not self.failed
        self.job = job
        return True

    def _write(self, data, items, info, state):
        try:
            if info.password:  # For a password-protected document, lock the written content with that password too
                with self.gate, fitz.open() as d:  # Put it in an empty PDF together with the document so it does not mix with attachments the document already had
                    d.new_page()
                    d.embfile_add("yorang", json.dumps(items).encode())
                    d.embfile_add("document", data)
                    data = seal_up(d.tobytes(), Info(True, info.password))  # With editing restrictions applied too, it could not be reopened. Restrictions are restored from state.json
                items = []
            old = base = self.base
            going = lambda: not self.quit
            if old is None or info.password or old[0] is not data:
                base = data, self.dir / f"{self.n + 1}.pdf"
                body = lock_up(data, going)
                if body is None:
                    return
                base[1].write_bytes(body)
            text = lock_up(json.dumps({**state, "file": base[1].name, "items": items}).encode(), going)
            if text is None:
                return
            tmp = self.dir / "state.tmp"
            tmp.write_bytes(text)
            os.replace(tmp, self.dir / "state.json")
            self.base, self.n = base, self.n + (base is not old)  # Switch only after both are written. On failure, write again under the same name next time
            if old and old is not base:
                old[1].unlink(missing_ok=True)
        except Exception as e:  # Work must be able to continue even if the recovery copy cannot be written
            self.failed = True
            library.log_error(e)

    def done(self, most=None):
        """Wait until writing finishes. most is the time to wait (seconds); without it, wait to the end. True if everything was written."""
        if self.job:
            self.job.join(most)
        return not self.failed and not (self.job and self.job.is_alive())

    def clear(self):
        self.quit = True
        self.done()
        self.quit = False
        if self.dir:
            self.lock.close()
            shutil.rmtree(self.dir, ignore_errors=True)
        self.dir = self.lock = self.job = self.base = None

    def leave(self):
        """Let go without deleting what was written. It shows up as work to recover at the next start."""
        self.done()
        if self.dir:
            self.lock.close()
        self.dir = self.lock = self.job = self.base = None

    def take(self, one, data):
        """Continue writing in the folder of recovered work one. data is the content taken from it. There is no waiting to write the same content again, and the leftover
work does not disappear before saving or closing."""
        self.clear()
        try:
            (one.dir / "lock").unlink(missing_ok=True)
            self.lock = open(one.dir / "lock", "w")
        except OSError:  # Another window recovered the same work
            return
        old = one.dir / one.state["file"]
        with open(old, "rb") as f:
            safe = f.read(len(HEAD)) == HEAD
        self.dir, self.n = one.dir, int(old.stem)
        self.base = data if safe else None, old  # If it was written unencrypted, write anew and then delete it


@dataclass
class Left:
    """One piece of work left unsaved."""
    dir: Path
    state: dict

    @property
    def name(self):
        return self.state["name"]

    @property
    def when(self):
        return self.state["time"]

    def out(self):
        """(last saved file, stamp of the content saved then). The stamp is None if the file is gone or differs from then, and both are None if it was never saved."""
        path, was = self.state.get("out") or (None, None)
        return path, was if was and stamp(path) == was else None

    @property
    def secret(self):
        return self.state["secret"]

    def restore(self, password=""):
        """(content, items and manually added fields, security state, kind). PermissionError if the password is wrong."""
        s = self.state
        try:
            raw = unlock((self.dir / s["file"]).read_bytes())
        except OSError as e:
            raise EditError("작업 내용을 불러오지 못해 복구할 수 없습니다. 다른 창에서 이미 복구했는지 확인하세요.") from e
        data, _ = load_bytes(raw, password)
        items = s["items"]
        if s["secret"]:
            with opened(data) as d:
                items = json.loads(d.embfile_get("yorang"))
                if s.get("boxed"):
                    data = d.embfile_get("document")
                else:  # Up to 1.3.0 it was attached directly to the document
                    d.embfile_del("yorang")
                    data = d.tobytes(garbage=3)
        return data, unpack(items), Info(password=password, **s["info"]), {kind_of(k) for k in s["kinds"]}

    def drop(self):
        shutil.rmtree(self.dir, ignore_errors=True)


def leftovers():
    """Work left by windows that shut down. Most recent first."""
    out = []
    for d in _root().glob("*") if _root().exists() else []:
        try:
            (d / "lock").unlink(missing_ok=True)  # If it belongs to a running window, Windows blocks the deletion
        except OSError:
            continue
        try:
            s = json.loads(unlock((d / "state.json").read_bytes()))
            if (d / s["file"]).exists() and time.time() - s["time"] < DAYS * 86400:
                out.append(Left(d, s))
                continue
        except (FileNotFoundError, ValueError, KeyError):  # It shut down before writing finished
            pass
        except OSError:  # Do not delete right away just because it cannot be decrypted now
            if time.time() - d.stat().st_mtime < DAYS * 86400:
                continue
        shutil.rmtree(d, ignore_errors=True)
    return sorted(out, key=lambda x: -x.when)
