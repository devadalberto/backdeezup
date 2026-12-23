"""Finding mail by the text inside its PDF and Word attachments.

testdata/letter.* is one made-up letter saved by LibreOffice in three formats.
"""
import io
import json
import zipfile
from email.message import EmailMessage
from pathlib import Path

import pytest
from django.core.management import call_command
from django.db import connection
from pypdf import PdfReader, PdfWriter

from google_gmail_backup import documents, search
from google_gmail_backup.models import GmailMessage
from google_gmail_backup.reader import index_attachments
from google_gmail_backup.tests_reader import _save, root, staff  # noqa: F401  (fixtures)

SAMPLES = Path(__file__).parent / "testdata"


# ── Reading a document ───────────────────────────────────────────────────────

@pytest.mark.parametrize("name", ["letter.pdf", "letter.docx", "letter.doc"])
def test_the_text_of_a_document_is_read(name):
    with documents.Reader() as reader:
        text = reader.read((SAMPLES / name).read_bytes())
    assert "deposit of 1,250 dollars for the lighthouse cottage" in text
    assert "Señor Muñoz" in text and "Привет" in text and "Parking" in text
    assert "the website" in text and "HYPERLINK" not in text


def _locked(**passwords):
    writer = PdfWriter(clone_from=PdfReader(SAMPLES / "letter.pdf"))
    writer.encrypt(algorithm="AES-256", **passwords)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _docx_bomb():
    """A few hundred KB that unpack to 1.5 GB of text in one element."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z, z.open("word/document.xml", "w", force_zip64=True) as f:
        w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        f.write(f'<w:document xmlns:w="{w}"><w:t>'.encode())
        for _ in range(150):
            f.write(b"a" * 10_000_000)
        f.write(b"</w:t></w:document>")
    return out.getvalue()


@pytest.mark.parametrize("make, reason", [
    (lambda: b"", "not a PDF or Word file"),
    (lambda: b"%PDF-1.4 cut off", "damaged"),
    (lambda: b"PK\x03\x04 nonsense", "damaged"),
    (lambda: (SAMPLES / "letter.doc").read_bytes()[:3000], "damaged"),
    (lambda: _locked(user_password="secret"), "password"),
    (_docx_bomb, "too big"),
])
def test_an_unreadable_file_says_why_and_the_next_one_still_works(make, reason):
    with documents.Reader() as reader:
        with pytest.raises(documents.Unreadable, match=reason):
            reader.read(make())
        assert "lighthouse" in reader.read((SAMPLES / "letter.docx").read_bytes())


def test_a_file_that_takes_too_long_is_given_up(monkeypatch):
    with documents.Reader(seconds=0) as reader:
        with pytest.raises(documents.Unreadable, match="took too long"):
            reader.read((SAMPLES / "letter.pdf").read_bytes())
        reader.seconds = 30
        assert "lighthouse" in reader.read((SAMPLES / "letter.pdf").read_bytes())


def test_a_pdf_that_only_forbids_editing_is_read():
    with documents.Reader() as reader:
        assert "lighthouse" in reader.read(_locked(user_password="", owner_password="secret"))


# ── Finding mail by it ───────────────────────────────────────────────────────

def _with_files(*files, text="See attached."):
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = "Papers", "Ann <ann@example.com>", "me@example.com"
    m.set_content(text)
    for name, data in files:
        m.add_attachment(data, maintype="application", subtype="octet-stream", filename=name)
    return m.as_bytes()


def _sample(name):
    return (SAMPLES / name).read_bytes()


@pytest.fixture
def old(root):  # noqa: F811
    """Two messages saved before documents were searchable: attachments listed, text indexed."""
    letter = _save(root, _with_files(("Agreement.PDF", _sample("letter.pdf")), ("notes.txt", b"plain")), subject="Papers")
    broken = _save(root, _with_files(("locked.pdf", _locked(user_password="secret")), ("old.doc", b"%PDF-")), gid="b2", subject="Other")
    for m in (letter, broken):
        index_attachments(m)
    call_command("index_mail_text", workers=1, stdout=io.StringIO())
    return letter, broken


def _index(**options):
    out = io.StringIO()
    call_command("index_mail_documents", stdout=out, **options)
    return out.getvalue()


def _ids(q="", **filters):
    return sorted(search.find(q, **filters).values_list("gmail_id", flat=True))


@pytest.mark.django_db
def test_mail_saved_earlier_is_found_by_its_documents(old):
    assert _ids("lighthouse") == []
    assert "1 read, 2 without readable text" in _index()
    assert _ids("lighthouse") == ["a1"] and _ids("attached lighthouse") == ["a1"]  # one word in each
    assert _ids("attached") == ["a1", "b2"]
    assert "0 read, 0 without" in _index()  # continues where it stopped
    call_command("index_mail_text", workers=1, rebuild=True, stdout=io.StringIO())
    assert _ids("lighthouse") == ["a1"]
    if connection.vendor == "postgresql":
        assert _ids("cottages") == ["a1"] and _ids("attached -lighthouse") == ["b2"]


@pytest.mark.django_db
def test_new_mail_is_found_by_its_documents_at_once(root):  # noqa: F811
    m = _save(root, _with_files(("a.docx", _sample("letter.docx")), ("b.doc", _sample("letter.doc"))))
    index_attachments(m)
    assert search.index_message(m)
    assert _ids("lighthouse") == ["a1"]


@pytest.mark.django_db
def test_a_document_that_breaks_the_reader_never_costs_the_message(root, monkeypatch):  # noqa: F811
    m = _save(root, _with_files(("a.pdf", _sample("letter.pdf"))))
    index_attachments(m)
    monkeypatch.setattr(documents.Reader, "read", lambda *a: 1 / 0)
    assert search.index_message(m) and _ids("attached") == ["a1"]


@pytest.mark.django_db
def test_results_say_which_document_matched(old, staff):  # noqa: F811
    _index()
    out = io.StringIO()
    call_command("mail", "search", "lighthouse", "--json", stdout=out)
    [found] = json.loads(out.getvalue())["results"]
    [document] = found["found_in"]
    assert document["name"] == "Agreement.PDF" and "deposit of 1,250 dollars" in document["excerpt"]
    out = io.StringIO()
    call_command("mail", "search", "lighthouse", stdout=out)
    assert "Agreement.PDF: " in out.getvalue()
    out = io.StringIO()
    call_command("mail", "status", "--json", stdout=out)
    assert json.loads(out.getvalue())["documents"] == {
        "searchable": 1, "read from a scan": 0, "waiting": 0, "waiting for text recognition": 0, "password": 1, "damaged": 1}
    for page in ("/mail/?q=lighthouse", "/search/?q=lighthouse"):
        assert "In Agreement.PDF" in staff.get(page).content.decode()
    assert "In Agreement.PDF" not in staff.get("/mail/?q=papers").content.decode()


@pytest.mark.django_db
def test_very_long_documents_still_index(root, monkeypatch):  # noqa: F811
    long = " ".join(f"слово{i}" for i in range(20_000))
    m = _save(root, _with_files(*((f"{i}.pdf", b"%PDF-") for i in range(9)), text=long))
    index_attachments(m)
    texts = iter(" ".join(f"дом{n}x{i}" for i in range(20_000)) for n in range(9))
    monkeypatch.setattr(documents.Reader, "read", lambda *a: next(texts))
    assert search.index_message(m) and _ids("слово7") == ["a1"] and _ids("дом0x5") == ["a1"]
    assert GmailMessage.objects.count() == 1


def test_a_reader_that_died_meanwhile_is_replaced():
    with documents.Reader() as reader:
        reader.read(_sample("letter.pdf"))
        reader.process.kill()
        assert "lighthouse" in reader.read(_sample("letter.pdf"))


@pytest.mark.parametrize("old, new", [
    (b"word/document.xml", b"word/document2.xml"),
    (b"http://schemas.openxmlformats.org/wordprocessingml/2006/main", b"http://purl.oclc.org/ooxml/wordprocessingml/main"),
])
def test_other_valid_word_files_are_read(old, new):
    out = io.BytesIO()
    with zipfile.ZipFile(SAMPLES / "letter.docx") as source, zipfile.ZipFile(out, "w") as target:
        for name in source.namelist():
            target.writestr(name.replace(old.decode(), new.decode()), source.read(name).replace(old, new))
    with documents.Reader() as reader:
        assert "lighthouse" in reader.read(out.getvalue())


@pytest.mark.django_db
def test_a_reader_that_cannot_start_leaves_the_document_for_later(old, monkeypatch):
    monkeypatch.setattr(documents.sys, "executable", "/nowhere/python")
    assert "0 read, 0 without" in _index()
    monkeypatch.undo()
    assert "1 read, 2 without" in _index()


@pytest.mark.django_db
def test_one_message_with_too_many_words_does_not_stop_the_others(old, root):  # noqa: F811
    # Hyphenated words are stored whole and in parts, which passes PostgreSQL's limit of 1 MB.
    words = " ".join("{}{}-{}{}".format(*map(chr, (0x4E00 + i // 150, 0x5E00 + i % 150, 0x6E00 + i // 150, 0x7E00 + i % 150)))
                     for i in range(33_000))
    m = _save(root, _with_files(("a.pdf", _sample("letter.pdf")), text=words), gid="c3")
    index_attachments(m)
    assert "2 read, 2 without" in _index()
    assert "a1" in _ids("lighthouse")
    assert "0 read, 0 without" in _index()


@pytest.mark.django_db
def test_a_message_full_of_slow_files_does_not_hold_up_the_download(root, monkeypatch):  # noqa: F811
    m = _save(root, _with_files(*((f"{i}.pdf", _sample("letter.pdf")) for i in range(5))))
    index_attachments(m)
    monkeypatch.setattr(search, "SECONDS_PER_MESSAGE", 0)
    assert search.index_message(m) and _ids("attached") == ["a1"]
    assert search.unread_documents().count() == 5
    assert "5 read" in _index()


@pytest.mark.django_db
@pytest.mark.parametrize("q, text", [
    ("policy", "our policies apply"), ("Company", "two companies"), ("Q3", "results for Q3 are in"), ("invoices", "one invoice")])
def test_the_matching_document_is_named_for_other_word_forms(root, monkeypatch, q, text):  # noqa: F811
    m = _save(root, _with_files(("a.pdf", b"%PDF-")))
    index_attachments(m)
    monkeypatch.setattr(documents.Reader, "read", lambda *a: text)
    search.index_message(m)
    [m] = search.add_documents([m], q)
    assert [d["name"] for d in m.found_in] == ["a.pdf"]
    [m] = search.add_documents([m], "-" + q)
    assert m.found_in == []


def test_an_excerpt_starts_at_a_word_and_soon_shows_the_match():
    text = "The tenant pays a deposit for the lovely little cottage beside the lighthouse every year in May"
    shown = search.excerpt(text, ["lighthouse"])
    assert shown.split()[0] in text.split() and 0 < shown.index("lighthouse") <= 40
    assert search.excerpt("Lighthouse keepers", ["lighthouse"]) == "Lighthouse keepers"
