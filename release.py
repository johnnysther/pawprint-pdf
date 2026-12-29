"""Build the distribution package. Run after building dist with PyInstaller.

.venv\\Scripts\\python release.py output_folder forbidden_words...
"""
import ast
import os
import re
import shutil
import subprocess
import sys
import zipfile
from importlib import metadata
from pathlib import Path

from app import VERSION, library

ROOT, OUT = Path(__file__).parent, Path(sys.argv[1])
PACKAGES = ["PyMuPDF", "PySide6_Essentials", "shiboken6", "pillow", "numpy", "lxml", "openpyxl", "et_xmlfile", "python-docx", "fonttools", "pywin32", "winrt-runtime"]
SECRET = [s.encode(e) for s in sys.argv[2:] for e in ("utf-8", "utf-16-le", "cp949")]  # words that must not be in the distribution


def leaks(b, least=0):
    """Forbidden words found in b that must not be in the distribution. Words shorter than least bytes are not
    searched for."""
    return [s for s in SECRET if len(s) >= least and s in b]


def guide(dst):
    """Capture the screens anew and build it."""
    subprocess.run([sys.executable, ROOT / "manual.py", dst.resolve()], cwd=ROOT, check=True)


def licenses(dst):
    dst.mkdir()
    shutil.copy(ROOT / "LICENSE", dst / "요랑이PDF_AGPL-3.0.txt")
    for p in (ROOT / "docs/licenses").iterdir():
        shutil.copy(p, dst / p.name)
    rows = ["요랑이 PDF에 함께 들어 있는 공개 소프트웨어", ""]
    for n in PACKAGES:
        d = metadata.distribution(n)
        m = d.metadata
        kind = m.get("License-Expression") or (m.get("License") or "").split("\n")[0][:80] or "아래 주소 참고"
        home = m.get("Home-page") or next((u.split(", ", 1)[1] for u in m.get_all("Project-URL") or [] if "," in u), "")
        rows.append(f"{m['Name']} {m['Version']}\n  {kind}\n  {home}")
        for f in d.files or []:
            if re.search(r"(licen[cs]e|copying)[^/\\]*$", str(f), re.I) and f.locate().is_file() and "Commercial" not in f.name:
                shutil.copy(f.locate(), dst / f"{m['Name']}_{f.name}{'' if '.' in f.name else '.txt'}")
    shutil.copy(Path(sys.base_prefix) / "LICENSE.txt", dst / "Python_LICENSE.txt")  # Also covers the parts that come with Python, such as OpenSSL and libffi
    qt, mu = metadata.version("PySide6_Essentials"), metadata.version("PyMuPDF")
    rows += [f"Qt {qt}\n  LGPL-3.0 (전문: LGPL-3.0.txt, GPL-3.0.txt)\n  이 프로그램은 Qt를 고치지 않고 별도 DLL 파일로 쓰므로 같은 버전의 다른 DLL로 바꿀 수 있습니다.\n  소스 코드: https://download.qt.io/official_releases/qt/{qt.rsplit('.', 1)[0]}/{qt}/\n"
             f"  PySide6 소스 코드: https://download.qt.io/official_releases/QtForPython/pyside6/\n  Qt에 들어 있는 다른 소프트웨어: https://doc.qt.io/qt-6/licenses-used-in-qt.html",
             f"PyMuPDF와 MuPDF 소스 코드\n  https://pypi.org/project/PyMuPDF/{mu}/#files\n  https://mupdf.com/releases",
             f"Python {sys.version.split()[0]}\n  PSF License (전문: Python_LICENSE.txt)\n  https://www.python.org", "Microsoft Visual C++ Runtime\n  Microsoft가 재배포를 허용한 파일입니다.\n  https://learn.microsoft.com/cpp/windows/redistributing-visual-cpp-files",
             "PyInstaller\n  GPL-2.0 (실행 파일에 들어가는 부분은 예외 조항에 따라 배포)\n  https://pyinstaller.org", "Pretendard\n  SIL Open Font License 1.1 (전문: Pretendard_OFL-1.1.txt)\n  https://github.com/orioncactus/pretendard"]
    (dst / "목록.txt").write_text("\n\n".join(rows), "utf-8-sig")


def unknown():
    """Files not added to git. Keeps PDFs, rosters and stamp images left over from work out of the distribution."""
    known = {Path(p) for p in subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout.decode("utf-8").split("\0") if p}
    here = {p.relative_to(ROOT) for n in ("app", "tests", "docs") for p in (ROOT / n).rglob("*") if p.is_file() and not {"__pycache__", ".pytest_cache"} & set(p.parts)}
    built = ROOT / "dist/요랑이PDF"
    made = {Path(d) for d, _, _ in ast.literal_eval((ROOT / "build/yorang/COLLECT-00.toc").read_text("utf-8"))[-1]}  # list of files PyInstaller put in
    made = {p if p.suffix == ".exe" else Path("_internal") / p for p in made}
    extra = [p for p in built.rglob("*") if p.is_file() and p.relative_to(built) not in made]
    return sorted(here - known) + sorted(p.relative_to(ROOT) for p in extra) + sorted(p.relative_to(ROOT) for p in (built / "_internal/app/assets").rglob("*") if p.is_file() and p.relative_to(built / "_internal") not in known)


def source(dst):
    skip = shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc", "guidelines")
    dst.mkdir()
    for n in ("app", "docs"):
        shutil.copytree(ROOT / n, dst / n, ignore=skip)
    for n in ("yorang.py", "yorang.spec", "installer.iss", "release.py", "manual.py", "LICENSE", ".gitignore"):
        shutil.copy(ROOT / n, dst / n)
    names = PACKAGES + ["winrt-Windows.Media.Ocr", "winrt-Windows.Graphics.Imaging", "winrt-Windows.Storage.Streams", "winrt-Windows.Globalization",
                        "winrt-Windows.Foundation", "winrt-Windows.Foundation.Collections", "pyinstaller"]
    (dst / "requirements.txt").write_text("\n".join(f"{n}=={metadata.version(n)}" for n in names) + "\n", "utf-8")


def setup(top):
    """Build the installer from the folder that passed the personal info check."""
    out = OUT / f"{top.name}_설치.exe"
    subprocess.run([os.environ.get("ISCC", r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"), "/Qp", f"/DVersion={VERSION}", f"/DSrc={top.resolve()}", f"/O{OUT.resolve()}", ROOT / "installer.iss"], check=True)
    if leaks(out.read_bytes(), 6):  # it is a compressed file, so short words occur by chance; every included file was checked before compression
        out.unlink()
        sys.exit("설치 파일에 개인 정보가 들어 있어 삭제했습니다.")
    print(out, f"{out.stat().st_size / 1048576:.0f}MB")


def main():
    name = "요랑이PDF"  # the version is shown in 'About'
    if odd := unknown():
        sys.exit("git에 없는 파일이 있어 멈췄습니다. 배포할 파일이면 커밋하고, 아니면 옮긴 뒤 다시 실행하세요.\n" + "\n".join(map(str, odd[:20])))
    if not SECRET:
        sys.exit("배포본에 들어가면 안 되는 말(이름, 회사 이름, 계정 이름)을 함께 적으세요.")
    top = OUT / name
    if top.exists():
        shutil.rmtree(top)
    OUT.mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "dist/요랑이PDF", top)
    guide(top / "사용안내.pdf")
    licenses(top / "라이선스")
    source(top / "소스코드")
    found = [(p.relative_to(top), s) for p in top.rglob("*") if p.is_file() for s in leaks(p.read_bytes())]
    private = [p for p in top.rglob("*") if p.name in ("settings.json", "people.json", "index.db", "error.log")]
    if found or private:
        sys.exit(f"개인 정보가 들어 있어 멈췄습니다: {found[:10]} {private}")
    z = OUT / f"{name}.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as f:
        for p in sorted(top.rglob("*")):
            if p.is_file():
                f.write(p, Path(name) / p.relative_to(top))
    print(z, f"{z.stat().st_size / 1048576:.0f}MB, 파일 {sum(1 for p in top.rglob('*') if p.is_file())}개, 자료 폴더 {library.DATA}")
    setup(top)


main()
