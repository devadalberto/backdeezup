"""Reads the text in scanned documents: PDF files and pictures inside .docx files.

Two free programs do the work, on this machine: pdftoppm (poppler) draws a page, and tesseract reads
the picture. Pictures from .docx files go through Pillow first, in a process of its own, which makes them
smaller and a plain bitmap: tesseract takes anything else for a list of files to open. They all handle files written by strangers, so each runs with no passwords or tokens in its
environment, a time limit, a memory limit, no right to write files, and the lowest priority. They run
as the same user as the app: this is not a sandbox.

    recognize.check()             # Unavailable when the programs or languages are missing
    found = recognize.read(data)  # found.text is "" when there is nothing to read; documents.Unreadable
"""
import io
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import zipfile
from typing import NamedTuple

from .documents import MAX_TEXT, Unreadable

# The Dockerfile installs these. The order matters: with English first, accents get lost.
LANGUAGES = ("por", "spa", "eng")
MAX_PAGES = 50
PAGE_PIXELS = 3508            # the long side: A4 at 300 dots per inch, and a bound for huge pages
MAX_MEMORY = 512 * 1024 * 1024  # per program, and only one runs at a time. A page takes about 135 MB
SECONDS_PER_STEP = 60
SECONDS = 300                 # per document; what was read by then is kept
MIN_CONFIDENCE = 60           # of 100. Good scans score about 90; lower is mostly specks and photos
MIN_PICTURE = 10_000          # bytes; smaller ones are logos and icons
MAX_PICTURE = 50 * 1024 * 1024
_NO_SUCH_PAGE = 99            # pdftoppm's exit code after the last page
_PICTURE = re.compile(r"word/media/[^/]+\.(png|jpe?g|tiff?|bmp|gif|webp)", re.IGNORECASE)

FAILED = "text recognition failed"
# Never EPS: Pillow gives those to another program.
_SHRINK = f"""
import io, sys
from PIL import Image, ImageOps
picture = Image.open(io.BytesIO(sys.stdin.buffer.read()), formats=["PNG", "JPEG", "TIFF", "BMP", "GIF", "WEBP"])
picture.draft("L", ({PAGE_PIXELS}, {PAGE_PIXELS}))
if picture.mode in ("RGBA", "LA", "PA") or "transparency" in picture.info:
    picture = picture.convert("RGBA")
    picture = Image.alpha_composite(Image.new("RGBA", picture.size, "white"), picture)
picture = ImageOps.exif_transpose(picture).convert("L")
picture.thumbnail(({PAGE_PIXELS}, {PAGE_PIXELS}))
picture.save(sys.stdout.buffer, "PPM")
"""

# If the container runs out of memory, this program should go and not the app.
_LIMITED = (f"echo 1000 2>/dev/null >/proc/self/oom_score_adj; ulimit -v {MAX_MEMORY // 1024}; "
            'ulimit -f 0; ulimit -c 0; exec nice -n 19 "$@"')


class Unavailable(Exception):
    """This installation can't recognize text. Says nothing about any document."""


class Interrupted(Exception):
    """Something outside stopped the program, such as the system running out of memory. Try again later."""


class Found(NamedTuple):
    text: str
    partly: bool  # some pages could not be read


def check() -> None:
    missing = [name for name in ("pdftoppm", "tesseract") if not shutil.which(name)]
    if not missing:
        installed = _run(["tesseract", "--list-langs"], b"").stdout.decode().split()
        missing = [f"tesseract language {name}" for name in LANGUAGES if name not in installed]
    if missing:
        raise Unavailable(f"Not installed: {', '.join(missing)}. Is the image up to date?")


def read(data: bytes, seconds: float = SECONDS) -> Found:
    if b"%PDF-" in data[:1024]:
        draw = _pdf_page
    elif data.startswith(b"PK"):
        draw = _docx_picture
    else:
        return Found("", False)  # an old .doc keeps its pictures in a form we can't get at
    found, late, failed, end = [], False, False, time.monotonic() + seconds
    for number in range(MAX_PAGES):
        if time.monotonic() >= end:
            late = True
            break
        if sum(map(len, found)) >= MAX_TEXT:
            break
        try:
            picture = draw(data, number)
            if picture is None:
                break
            words = _words(picture)
            failed |= words is None
            found.append(words or "")
        except subprocess.TimeoutExpired:
            late = True  # the next page may be simpler
    text = "\n".join(filter(None, found))[:MAX_TEXT]
    if late and not text:
        raise Unreadable("text recognition took too long")
    if failed and not text:
        raise Unreadable(FAILED)
    return Found(text, late or failed)


def _pdf_page(data: bytes, number: int) -> bytes | None:
    """A picture of the page, b"" if it can't be drawn, None after the last one."""
    page = str(number + 1)
    done = _run(["pdftoppm", "-gray", "-scale-to", str(PAGE_PIXELS), "-f", page, "-l", page, "-"], data)
    if done.returncode == _NO_SUCH_PAGE:
        return None
    if done.returncode and number == 0:
        raise Unreadable("damaged")
    return done.stdout


def _docx_picture(data: bytes, number: int) -> bytes | None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            wanted = [i for i in archive.infolist()
                      if _PICTURE.fullmatch(i.filename) and MIN_PICTURE <= i.file_size <= MAX_PICTURE]
            picture = archive.read(wanted[number]) if number < len(wanted) else None
    except Exception:
        raise Unreadable("damaged") from None
    return picture and _run([sys.executable, "-I", "-c", _SHRINK], picture).stdout


def _words(picture: bytes) -> str | None:
    """The text in a picture, or None if it can't be read, for example because it is too large."""
    if not picture:
        return None
    # --psm 1 also turns pages that were scanned sideways or upside down.
    done = _run(["tesseract", "stdin", "stdout", "-l", "+".join(LANGUAGES), "--psm", "1", "tsv"], picture)
    if done.returncode:
        return None
    lines = {}
    for row in done.stdout.decode("utf-8", "replace").splitlines()[1:]:
        cells = row.split("\t")
        if len(cells) == 12 and cells[0] == "5" and float(cells[10]) >= MIN_CONFIDENCE and cells[11].strip():
            lines.setdefault(tuple(cells[1:5]), []).append(cells[11])
    text = "\n".join(map(" ".join, lines.values()))
    return text if re.search(r"\w{3}", text) else ""  # a stray letter or two is dirt on an empty page


def _run(command: list[str], data: bytes) -> subprocess.CompletedProcess:
    env = {"PATH": os.environ.get("PATH", os.defpath), "OMP_THREAD_LIMIT": "1"}  # one processor core
    done = subprocess.run(["sh", "-c", _LIMITED, "sh", *command], input=data, env=env, cwd="/",
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=SECONDS_PER_STEP)
    if done.returncode in (-signal.SIGKILL, -signal.SIGTERM, -signal.SIGINT):
        raise Interrupted(f"{command[0]} was stopped by signal {-done.returncode}")
    return done
