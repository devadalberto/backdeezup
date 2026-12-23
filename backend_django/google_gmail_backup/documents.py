"""The text inside PDF and Word files (.pdf, .docx, .doc).

Attachments are written by strangers, and a damaged or hostile file can make a parser loop or eat
all memory. So each file is read in a separate process, which is stopped when it takes too long or
too much memory. The parsers are plain Python, so a bad file has no memory bugs to exploit. The
process gets no passwords or tokens, but it runs as the same user: it is not a sandbox.

    with documents.Reader() as reader:
        text = reader.read(data)  # "" for a scan, which has no text; Unreadable when it can't be read

The second half of this file is that process. It is started by path, so it must not import Django or
anything else from this project.
"""
import io
import re
import struct
import subprocess
import sys
import threading
import zipfile
from xml.etree import ElementTree

MAX_BYTES = 50 * 1024 * 1024     # Gmail's own limit is 25 MB sent, 50 MB received
MAX_TEXT = 200_000               # characters kept per file
MAX_MEMORY = 384 * 1024 * 1024  # the web container has 512 MB
SECONDS = 30
NAMES = (".pdf", ".docx", ".docm", ".dotx", ".doc", ".dot")
TYPES = ("application/pdf", "application/msword",
         "application/vnd.openxmlformats-officedocument.wordprocessingml.document")


class Unreadable(Exception):
    """The file has no text we can get at. The message says why, in words for the user."""


class Reader:
    """Reads documents one after another. Use one per thread; the process starts on first use.

    read() raises OSError when the process can't start, which says nothing about the document.
    """

    def __init__(self, seconds: float = SECONDS):
        self.seconds, self.process = seconds, None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self.process:
            self.process.kill()
            self.process.communicate()
            self.process = None

    def _start(self):
        self.process = subprocess.Popen(
            [sys.executable, "-I", __file__], env={}, cwd="/",
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            _receive(self.process.stdout)  # it is ready, with its parsers loaded
        except EOFError:
            self.close()
            raise OSError("The document reader did not start; is the image up to date?") from None

    def read(self, data: bytes) -> str:
        if len(data) > MAX_BYTES:
            raise Unreadable("too big")
        for last_try in (False, True):
            if self.process and self.process.poll() is not None:
                self.close()
            if not self.process:
                self._start()
            late = threading.Event()
            timer = threading.Timer(self.seconds, lambda p=self.process: (late.set(), p.kill()))
            timer.start()
            try:
                _send(self.process.stdin, b"D", data)
                kind, reply = _receive(self.process.stdout)
                break
            except (OSError, EOFError):
                self.close()
                if late.is_set():
                    raise Unreadable("took too long") from None
                if last_try:  # once can be bad luck, such as the system running out of memory
                    raise Unreadable("damaged") from None
            finally:
                timer.cancel()
        text = reply.decode()
        if kind != b"T":
            raise Unreadable(text)
        return text


def _send(stream, kind: bytes, data: bytes) -> None:
    stream.write(kind + struct.pack(">Q", len(data)) + data)
    stream.flush()


def _receive(stream) -> tuple[bytes, bytes]:
    head = stream.read(9)
    if len(head) < 9:
        raise EOFError
    size = struct.unpack(">Q", head[1:])[0]
    data = stream.read(size)
    if len(data) < size:
        raise EOFError
    return head[:1], data


# ── The separate process ─────────────────────────────────────────────────────

pypdf = olefile = None  # loaded by _main, so the app itself never does


def _pdf(data: bytes) -> str:
    pdf = pypdf.PdfReader(io.BytesIO(data))
    if pdf.is_encrypted and not pdf.decrypt(""):  # many are only locked against editing
        raise Unreadable("password")
    found, size = [], 0
    for page in pdf.pages:
        try:
            found.append(page.extract_text())
        except (MemoryError, RecursionError):
            raise
        except Exception:  # one bad page must not hide the others
            continue
        size += len(found[-1])
        if size > MAX_TEXT:
            break
    return "\n".join(found)


_DOCX_PARTS = re.compile(r"word/(document\d*|header\d*|footer\d*|footnotes|endnotes|comments)\.xml")


def _docx(data: bytes) -> str:
    found, size = [], 0
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        parts = sorted((n for n in archive.namelist() if _DOCX_PARTS.fullmatch(n)),
                       key=lambda n: not n.startswith("word/document"))
        for name in parts:
            with archive.open(name) as part:
                for _, el in ElementTree.iterparse(part):
                    tag = el.tag.rpartition("}")[2]  # the namespace depends on the variant of the format
                    if tag == "t":
                        found.append(el.text or "")
                        size += len(found[-1])
                    elif tag == "p":
                        found.append("\n")
                        el.clear()
                    elif tag in ("br", "tab"):
                        found.append(" ")
                    if size > MAX_TEXT:
                        return "".join(found)
    return "".join(found)


def _doc(ole) -> str:
    """Word 97 to 2003. The text is in pieces, listed in a table: see [MS-DOC] 2.4.1."""
    main = ole.openstream("WordDocument").read()
    flags = struct.unpack_from("<H", main, 0x0A)[0]
    if flags & 0x0100:
        raise Unreadable("password")
    table = ole.openstream("1Table" if flags & 0x0200 else "0Table").read()
    start, length = struct.unpack_from("<II", main, 0x01A2)
    pieces, at = table[start:start + length], 0
    while pieces[at] == 1:  # formatting, before the list of pieces
        at += 3 + struct.unpack_from("<H", pieces, at + 1)[0]
    if pieces[at] != 2:
        raise ValueError("no piece table")
    count = (struct.unpack_from("<I", pieces, at + 1)[0] - 4) // 12
    ends = struct.unpack_from(f"<{count + 1}I", pieces, at + 5)
    found = []
    for i in range(count):
        chars = ends[i + 1] - ends[i]
        place = struct.unpack_from("<I", pieces, at + 5 + 4 * (count + 1) + 8 * i + 2)[0]
        if place & 0x40000000:
            place = (place & 0x3FFFFFFF) // 2
            found.append(main[place:place + chars].decode("cp1252", "replace"))
        else:
            found.append(main[place:place + 2 * chars].decode("utf-16-le", "replace"))
        if sum(map(len, found)) > MAX_TEXT:
            break
    text = "".join(found)
    text = re.sub(r"\x13[^\x13-\x15]*\x14?", "", text)  # field codes, but not what they show
    return re.sub(r"[\x00-\x08\x0b-\x1f]", "\n", text)


def _text(data: bytes) -> str:
    """Goes by the content, because names and declared types are often wrong."""
    if b"%PDF-" in data[:1024]:
        return _pdf(data)
    if data.startswith(b"PK"):
        return _docx(data)
    if data.startswith(b"\xd0\xcf\x11\xe0"):
        with olefile.OleFileIO(io.BytesIO(data)) as ole:
            if ole.exists("EncryptedPackage"):
                raise Unreadable("password")
            return _doc(ole)
    raise Unreadable("not a PDF or Word file")


def _main() -> None:
    global olefile, pypdf
    import resource

    import olefile
    import pypdf

    try:  # if the container runs out of memory, this process should go and not the app
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("1000")
    except OSError:
        pass
    resource.setrlimit(resource.RLIMIT_AS, (MAX_MEMORY, MAX_MEMORY))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    _send(sys.stdout.buffer, b"R", b"")
    while True:
        try:
            _, data = _receive(sys.stdin.buffer)
        except EOFError:
            return
        try:
            text = re.sub(r"[ \t\r\f\v\xa0]+", " ", _text(data)[:MAX_TEXT]).strip()
            kind, reply = b"T", text.encode("utf-8", "ignore")
        except Unreadable as exc:
            kind, reply = b"E", str(exc).encode()
        except MemoryError:
            kind, reply = b"E", b"too big"
        except Exception:
            kind, reply = b"E", b"damaged"
        _send(sys.stdout.buffer, kind, reply)


if __name__ == "__main__":
    _main()
