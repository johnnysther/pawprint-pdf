"""Settings, recent images, folder content search and work bundles. All saved only in the data folder."""
import copy
import hashlib
import json
import msvcrt
import os
import re
import sys
import tempfile
import time
from contextlib import closing, contextmanager, suppress
from pathlib import Path

from . import VERSION, engine, ocr, ops, sheets, suggest, textedit
from .engine import EditError
from .lang import raw as as_is, tr

def _usable(d):
    """Whether the folder can be created and a file written."""
    try:
        d.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=d):
            return True
    except OSError:
        return False


HOME = "YorangPDF" if getattr(sys, "frozen", False) else "YorangPDF-dev"  # running from source or testing does not touch the settings and registry entries of the installed program
DATA = Path(os.environ.get("YORANG_DATA") or Path(os.environ.get("LOCALAPPDATA", Path.home())) / HOME)
MOVED = not _usable(DATA)  # for accounts that cannot write to the data folder, use a temporary folder
if MOVED:
    DATA = Path(tempfile.gettempdir()) / HOME


class Settings:
    """One settings file. So that several open windows do not overwrite each other, every change rereads the latest content and edits only that item."""

    def __init__(self, name="settings.json"):
        DATA.mkdir(parents=True, exist_ok=True)
        self.path, self.d, self.seen = DATA / name, {}, None
        self._read()

    def _read(self):
        try:
            st = self.path.stat()
            now = st.st_mtime_ns, st.st_size
            if now != self.seen:
                d = json.loads(self.path.read_text("utf-8"))
                if not isinstance(d, dict):
                    raise ValueError
                self.d, self.seen = d, now
        except FileNotFoundError:
            if self.seen:
                self.d, self.seen = {}, None
        except (OSError, ValueError, RecursionError) as e:
            if self.seen is None and not isinstance(e, OSError):  # settings that became unreadable are renamed and kept
                with suppress(OSError):
                    self.path.replace(self.path.with_suffix(".broken"))

    @contextmanager
    def _alone(self):
        """Wait while another window is writing. If still busy after 2 seconds, go ahead anyway."""
        with open(self.path.with_suffix(".lock"), "a+b") as f:
            got = False
            for _ in range(50):
                try:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    got = True
                    break
                except OSError:
                    time.sleep(.04)
            try:
                yield
            finally:
                if got:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)

    def get(self, k, default=None):
        self._read()
        return self.d.get(k, default)

    def set(self, k, v):
        self.change(k, lambda _: v)

    def change(self, k, fn, default=None):
        """Modify the currently saved value with fn and save it again. If the settings file cannot be written, remember it only while running, so that opening or
        saving documents carries on."""
        v = None
        try:
            with self._alone():
                self._read()
                v = self.d[k] = fn(copy.deepcopy(self.d.get(k, default)))
                self._write()
        except OSError as e:
            log_error(e)
            if v is None:
                v = self.d[k] = fn(copy.deepcopy(self.d.get(k, default)))
        return v

    def _write(self):
        tmp = self.path.with_suffix(f".{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps(self.d, ensure_ascii=False, indent=1), "utf-8")
            for i in range(20):  # replacing may fail at the moment another window is reading
                try:
                    tmp.replace(self.path)
                    break
                except PermissionError:
                    if i == 19:
                        raise
                    time.sleep(.03)
        finally:
            tmp.unlink(missing_ok=True)
        st = self.path.stat()
        self.seen = st.st_mtime_ns, st.st_size


class Vault(Settings):
    """Company and person details and input history. Kept only in the settings folder on this PC and not included in the distribution."""

    def __init__(self, name="people.json"):
        super().__init__(name)

    def org(self):
        """Currently selected company or organization."""
        orgs = self.get("orgs", [])
        return orgs[min(self.get("org", 0), len(orgs) - 1)] if orgs else {}

    @staticmethod
    def _bare(p):
        """Resident registration numbers are not saved in autofill data. If one was typed as a date of birth, convert it to a date, and drop it if the date cannot be
        determined."""
        d = suggest.resident(p.get("생년월일")) and suggest.number_birth(p["생년월일"])
        return p if d is False else {k: suggest.date_text(d) if k == "생년월일" else v for k, v in p.items() if d or k != "생년월일"}

    def change(self, k, fn, default=None):
        """Give each person record a number (id), so the record of a person picked from suggestions can be found even if it changed meanwhile."""
        put = lambda ps: [{**self._bare(p), "id": p.get("id") or os.urandom(6).hex()} for p in fn([self._bare(p) for p in ps or []])]
        return super().change(k, put if k == "people" else fn, default)

    @staticmethod
    def _flat(name):
        return "".join((name or "").split())

    def persons(self, name):
        """Everyone with the same name."""
        flat = self._flat(name)
        return [p for p in self.get("people", []) if self._flat(p.get("성명")) == flat] if flat else []

    def person(self, name):
        """Return a person only when the name alone identifies one. None if several people share the name, so that details do not get mixed."""
        ps = self.persons(name)
        return ps[0] if len(ps) == 1 else None

    def again(self, who, ps=None):
        """Current record of the person picked from suggestions. The edited record if it was changed after picking, and None if it was deleted or it cannot be told
        who it is."""
        who = self._bare(who or {})
        ps = [p for p in (self.get("people", []) if ps is None else ps) if who and self._flat(p.get("성명")) == self._flat(who.get("성명"))]
        for one in (lambda p: p.get("id", 0) == who.get("id"), lambda p: {**p, "id": 0} == {**who, "id": 0}):  # records saved by earlier versions have no number
            if got := next(filter(one, ps), None):
                return got
        ps = [p for p in ps if self._same(p, who)]  # a record edited in 'Manage autofill data' gets a new number
        return ps[0] if len(ps) == 1 else None

    @staticmethod
    def _same(old, new):
        """True if two records with the same name are the same person, False if different people. Decided by date of birth, or by contact and email if the date of
        birth is unknown. None if there is nothing to compare."""
        a, b = old.get("생년월일"), new.get("생년월일")
        if a and b:  # 1988-03-15 and March 15, 1988 written in Korean are the same day
            return (suggest.parse_date(a) or "".join(filter(str.isdigit, a))) == (suggest.parse_date(b) or "".join(filter(str.isdigit, b)))
        both = [old[k] == new[k] for k in ("연락처", "이메일") if old.get(k) and new.get(k)]
        return all(both) if both else None

    def save_person(self, new, who=None, born=None):
        """For the same person, change only the newly written items; a person who only shares the name is registered separately. who is the record of the person
        picked from suggestions.
        born is the date of birth derived from the resident registration number, used only to check who it is and not saved.
        If a record with the same name exists but it cannot be told whether it is the same person, nothing is changed. Returns the saved record."""
        new, at = self._bare({k: v for k, v in new.items() if v}), []
        told = {**({"생년월일": suggest.date_text(born)} if born else {}), **new}

        def put(ps):
            same = [(p, self._same(p, told)) for p in ps if self._flat(p.get("성명")) == self._flat(new["성명"])]
            old = self.again(who, [p for p, _ in same])
            if old and old.get("생년월일") and told.get("생년월일") and not self._same(old, told):  # a picked person is the same person even with different contact details typed, but a different date of birth means someone else
                old = None
            sure = [p for p, s in same if s]
            old = old or (sure[0] if len(sure) == 1 else None)  # with two people sharing a name and contact, there is no telling which
            if old:
                old.update(new)
            elif all(s is False for _, s in same):
                old = {**new, "자동": True}  # mark them apart from people registered by hand so they can be deleted at once
                ps.append(old)
            at.extend(i for i, p in enumerate(ps) if p is old)
            return ps
        ps = self.change("people", put, [])
        return ps[at[0]] if at else None

    def used(self, label, value):
        """Keep the entered values for later suggestions. Kept only when the user chooses to save, and resident numbers are never kept."""
        value = value.strip()
        if not self.get("keep") or not value or len(value) > 120 or textedit.PII["주민번호"].search(value) or suggest.kind_of(label) in ("birth", "rrn") and suggest.resident(value):
            return
        self.change("history", lambda h: {**h, label: [value] + [v for v in h.get(label, []) if v != value][:11]}, {})

    def wipe(self):
        """Delete everything saved automatically while making documents. People registered by hand are kept."""
        self.set("history", {})
        self.change("people", lambda ps: [p for p in ps if not p.get("자동")], [])


# ---------- Recent images ----------
removed = set()  # images removed from the list by hand. Also removed from the form being filled in


def _recent_dir():
    d = DATA / "images"
    d.mkdir(parents=True, exist_ok=True)
    return d


def recent_images(s):
    return [r for r in s.get("images", []) if (_recent_dir() / r["file"]).exists()]


def image_bytes(r):
    return (_recent_dir() / r["file"]).read_bytes()


def stamp_name(name):
    """Whether this is the name of a seal/stamp or signature image. Excludes matches inside other words, like design, Assignment or the Korean word for painting
    work, and finds run-together ones like mySign."""
    name = re.sub("(?<=[a-z])(?=[A-Z])", " ", name)
    return bool(re.search("(?<!태권)도장(?![ _-]?(공사|작업|시공|현장|업체|부스))|직인|인감|서명|(?<![a-z])(sign|signature|stamp)(?![a-z])", name, re.I))


def remember_image(s, png, name, mm, stamp=False):
    f = hashlib.sha256(png).hexdigest()[:20] + ".png"
    (_recent_dir() / f).write_bytes(png)
    removed.discard(f)
    rs = [r for r in s.get("images", []) if r["file"] != f]
    s.set("images", [{"file": f, "name": name, "mm": mm, "stamp": stamp or stamp_name(name)}] + rs[:19])
    for r in rs[19:]:
        (_recent_dir() / r["file"]).unlink(missing_ok=True)


def forget_image(s, f):
    (_recent_dir() / f).unlink(missing_ok=True)
    removed.add(f)
    s.set("images", [r for r in s.get("images", []) if r["file"] != f])


# ---------- Recent colors ----------
def recent_colors(s, but=()):
    """Up to five hand-picked colors, most recent first. but is the colors that already have buttons."""
    cs, but = s.get("picked", []), {c.lower() for c in but}
    return [c for c in cs if isinstance(c, str) and re.fullmatch("#[0-9a-f]{6}", c) and c not in but][:5] if isinstance(cs, list) else []


def remember_phrase(s, text):
    """Note short text typed directly into documents, and from the second time it is inserted, show it in 'Frequent phrases'.
    For text used only once, the content is not kept; only a value to recognize the same text is noted. Text with many digits, like resident registration or account
    numbers, and email addresses are not noted."""
    text = text.strip()
    if not 2 <= len(text) <= 30 or "\n" in text or "@" in text or sum(c.isdigit() for c in text) > 4 or text in PHRASES:
        return
    code = hashlib.sha256(text.encode()).hexdigest()[:16]

    def put(d):
        d = d if isinstance(d, dict) else {}
        known, once = d.get("known") or {}, d.get("once") or []
        if text in known or code in once:
            known = {**known, text: known.get(text, 1) + 1}
            once = [c for c in once if c != code]
            for k in sorted(known, key=known.get)[:max(0, len(known) - 20)]:
                if k != text:
                    del known[k]
        else:
            once = [*once, code][-200:]
        return {"known": known, "once": once}
    s.change("phrases", put, {})


PHRASES = "원본대조필", "이하 여백", "해당 없음"  # phrases shown from the start


def phrases(s):
    """Up to five texts inserted two or more times, most used first."""
    d = s.get("phrases", {})
    known = d.get("known") if isinstance(d, dict) else None
    return sorted(known, key=known.get, reverse=True)[:5] if isinstance(known, dict) else []


def forget_phrase(s, text):
    s.change("phrases", lambda d: {**d, "known": {k: n for k, n in d.get("known", {}).items() if k != text}}, {})


def remember_color(s, c):
    """Colors already on other color buttons are left out when shown, so note comfortably more than five."""
    s.change("picked", lambda cs: [c] + [x for x in cs if x != c][:11] if isinstance(cs, list) else [c], [])


# ---------- Folder search ----------
class Index:
    KINDS = {".pdf", ".docx", ".xlsx", ".txt"}

    def __init__(self):
        DATA.mkdir(parents=True, exist_ok=True)
        self.path = DATA / "index.db"
        with closing(self._db()) as c, c:  # without closing, the file stays open
            c.execute("create table if not exists files(path text primary key, mtime real, size int)")
            c.execute("create table if not exists pages(path text, page int, body text, flat text)")
            c.execute("create index if not exists px on pages(path)")
            if "note" not in [r[1] for r in c.execute("pragma table_info(files)")]:
                c.execute("alter table files add column note text default ''")

    def _db(self):
        import sqlite3  # used only when searching in folders
        return sqlite3.connect(self.path, timeout=20)

    LONG = 40  # scans longer than this take a long time, so text is recognized only when the user chooses

    def _read(self, p, long=False):
        """(text of each page, note to keep)"""
        if p.suffix.lower() == ".pdf":
            data, _ = engine.load(p)
            with engine.opened(data) as d:
                scan, n = any(ocr.needs(q) for q in d), len(d)
            if scan and (n <= self.LONG or long):
                data, _ = ocr.add_text(data)
            return ops.plain_text(data), "scan" if scan and n > self.LONG and not long else ""
        return self._other(p), ""

    @staticmethod
    def _other(p):
        ext = p.suffix.lower()
        if ext == ".docx":
            from docx import Document
            d = Document(str(p))
            return ["\n".join([x.text for x in d.paragraphs] +
                              [" ".join(c.text for c in r.cells) for t in d.tables for r in t.rows])]
        if ext == ".xlsx":
            from openpyxl import load_workbook
            wb = load_workbook(p, read_only=True, data_only=True)
            try:
                return ["\n".join(" ".join(str(v) for v in r if v is not None) for r in ws.iter_rows(values_only=True)) for ws in wb]
            finally:
                wb.close()
        raw = p.read_bytes()
        try:
            return [raw.decode("utf-8-sig")]
        except UnicodeDecodeError:
            return [raw.decode("cp949", "replace")]

    def prune(self, folders):
        """Delete the content of places removed from the search folders. Also compacts so the deleted text does not remain inside the file."""
        tops = [os.path.normcase(os.path.abspath(f)).rstrip("\\/") + os.sep for f in folders]
        db = self._db()
        try:
            gone = [(p,) for p, in db.execute("select path from files") if not os.path.normcase(p).startswith(tuple(tops))]
            db.executemany("delete from files where path=?", gone)
            db.executemany("delete from pages where path=?", gone)
            db.commit()
            if gone:
                db.execute("vacuum")
        finally:
            db.close()

    def skipped(self):
        """Long scans skipped without text recognition."""
        db = self._db()
        try:
            return [p for p, in db.execute("select path from files where note='scan' order by path")]
        finally:
            db.close()

    def update(self, folders, step=lambda i, n: None, stop=lambda: False, long=False):
        """Reread only changed files and files that could not be read before. With long, also recognize the skipped long scans. (number newly read, files that could
        not be read)"""
        self.prune(folders)
        found = {}
        for f in folders:
            for root, dirs, names in os.walk(f):
                dirs[:] = [d for d in dirs if not d.startswith((".", "node_modules", "$"))]
                for n in names:
                    p = Path(root) / n
                    if p.suffix.lower() in self.KINDS and not n.startswith("~$"):
                        try:
                            st = p.stat()
                            if st.st_size < 80_000_000:
                                found[str(p)] = (st.st_mtime, st.st_size)
                        except OSError:
                            pass
        db = self._db()
        try:
            have = {r[0]: (r[1], r[2]) for r in db.execute("select path,mtime,size from files")}
            for p in set(have) - set(found):
                db.execute("delete from files where path=?", (p,))
                db.execute("delete from pages where path=?", (p,))
            again = {p for p, in db.execute("select path from files where note='fail' or note=?", ("scan" if long else "fail",))}  # files that could not be read, for example because they were locked, are reread even if unchanged
            todo = [p for p, s in found.items() if have.get(p) != s or p in again]
            bad = []
            for i, p in enumerate(todo):
                if stop():
                    break
                step(i, len(todo))
                try:
                    pages, note = self._read(Path(p), long)
                except Exception:
                    pages, note = [], "fail"
                    bad.append(p)
                db.execute("delete from pages where path=?", (p,))
                db.executemany("insert into pages values(?,?,?,?)",
                               [(p, k, t, "".join(t.split()).lower()) for k, t in enumerate(pages) if t.strip()])
                db.execute("insert or replace into files(path,mtime,size,note) values(?,?,?,?)", (p, *found[p], note))
                db.commit()
            db.commit()
            return len(todo) - len(bad), bad
        finally:
            db.close()

    def search(self, q, limit=300):
        """[(path, page, surrounding text)]. Matches even if spacing differs, and with several words finds only pages containing all of them."""
        words = [w.lower() for w in q.split()]
        if not words:
            return []
        db = self._db()
        try:
            esc = [w.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_") for w in words]
            rows = db.execute("select p.path,p.page,p.body from pages p join files f on f.path=p.path where "
                              + " and ".join([r"p.flat like ? escape '\'"] * len(esc))
                              + " order by f.mtime desc limit ?", [f"%{w}%" for w in esc] + [limit]).fetchall()
        finally:
            db.close()
        out = []
        for path, page, body in rows:
            one = " ".join(body.split())
            k = max(0, one.lower().find(words[0]))
            out.append((path, page, one[max(0, k - 30):k + 70]))
        return out

    def count(self):
        db = self._db()
        try:
            return db.execute("select count(*) from files").fetchone()[0]
        finally:
            db.close()


# ---------- Work bundles ----------
def macro_image(m, images):
    """Image to insert in task m. None if the task inserts no image, and EditError if the image is not in the recent image list (images)."""
    st = m.get("stamp")
    r = st and next((r for r in images if r["file"] == st["file"]), None)
    if st and not r:
        raise EditError("삽입할 이미지를 찾을 수 없습니다. '삽입할 이미지'에서 다시 선택하세요.")
    return r


def run_macro(m, data, name, images):
    """m = {name, stamp:{file,mm,where,find}, clean, number, target_mb, tag}. (contents, name suffix, message to report)"""
    notes = []
    st, r = m.get("stamp"), macro_image(m, images)
    if r:
        png = image_bytes(r)
        from PIL import Image
        import io
        w0, h0 = Image.open(io.BytesIO(png)).size
        w = st["mm"] * engine.MM
        h = w * h0 / w0
        if st["where"] == "간인":
            items = engine.seam_stamps(data, png, st["mm"])
        else:
            hits = textedit.find(data, st["find"])
            if not hits:
                raise EditError(f"{as_is(name)}: '{as_is(st['find'])}' 검색 결과가 없어 이미지를 삽입하지 않았습니다.")
            hits = hits[-1:] if st["where"] == "마지막 한 곳" else hits
            items = [engine.Picture(p, (b[0] + b[2]) / 2 - w / 2, (b[1] + b[3]) / 2 - h / 2, w, h, png, stamp=True)
                     for p, _, _, b, _, _ in hits]
        data = engine.render(data, items)
        notes.append(f"이미지 {len(items)}곳 삽입")
    if m.get("number"):
        data = sheets.number_pages(data)
        notes.append("페이지 번호 삽입")
    if m.get("clean"):
        data = ops.clean_hidden(data)
        left = ops.hidden_info(data)
        left = ", ".join(f"{k} {left[k]}개" for k in ("숨겨진 레이어", "잘린 영역의 내용") if left[k])
        notes.append("숨은 정보 제거" + (f"(제거하지 못한 항목: {left})" if left else ""))
    if m.get("target_mb"):
        data, ok = ops.compress(data, int(m["target_mb"] * 1024 * 1024))
        notes.append(f"{len(data) / 1048576:.1f}MB" + ("" if ok else " (목표 크기 초과)"))
    return data, m.get("tag") or tr("_수정"), ", ".join(notes)


def log_error(e):
    """Write the error details and where it occurred to error.log on this PC. The version is written too, so it is known which version a reported log came from."""
    try:
        import platform
        import traceback
        from datetime import datetime
        with open(DATA / "error.log", "a", encoding="utf-8") as f:
            f.write(f"\n[{datetime.now():%Y-%m-%d %H:%M:%S}] 요랑이 PDF {VERSION}, Windows {platform.version()}\n" + "".join(traceback.format_exception(e)))
    except (OSError, ImportError):
        pass


def unread(e):
    """Whether the error came from failing to read program files. This happens when the executable was moved, the network drive was disconnected, or security
    software blocked it."""
    if isinstance(e, (ImportError, SystemExit)):
        return True
    t = e.__traceback__ if isinstance(e, (OSError, EOFError)) else None
    while t:
        if t.tb_frame.f_code.co_filename.startswith("<frozen importlib"):
            return True
        t = t.tb_next
    return False
