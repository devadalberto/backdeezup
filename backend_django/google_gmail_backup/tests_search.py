"""Searching saved mail by its text, in the reader and on the command line."""
import io
import json
import mailbox
import zipfile

import pytest
from django.core.management import CommandError, call_command
from django.db import connection

from google_gmail_backup import reader, search
from google_gmail_backup.models import GmailMessage, GmailMessageText
from google_gmail_backup.tests_reader import _mail, _save, root, staff  # noqa: F401  (fixtures)

pytestmark = pytest.mark.django_db
postgres_only = pytest.mark.skipif(connection.vendor != "postgresql", reason="PostgreSQL search syntax")


def _run(*args):
    out = io.StringIO()
    call_command("mail", *args, stdout=out, stderr=io.StringIO())
    return out.getvalue()


@pytest.fixture
def mails(root):  # noqa: F811
    first = _save(root, _mail("<style>.zebra{}</style><p>Your quarterly&nbsp;invoices are ready</p><img src='cid:logo@x'>"),
                  snippet="Your quarterly &amp; more", labels=["INBOX"])
    second = _save(root, b"Subject: Lunch\nFrom: Bob <bob@snagajob.com>\nTo: me@example.com\n\n"
                   b"See you at the harbour\nFrom here it is close\n\x1b[31mred\x00", gid="b2", subject="Lunch",
                   from_address="Bob <bob@snagajob.com>", state="DELETED")
    call_command("index_mail_text", workers=1, stdout=io.StringIO())
    return first, second


def _ids(q="", **filters):
    return sorted(search.find(q, **filters).values_list("gmail_id", flat=True))


def test_body_text_headers_and_file_names_are_found(mails):
    assert _ids("harbour") == ["b2"]
    assert _ids("quarterly invoices") == ["a1"]
    assert _ids("billfdp") == ["a1"]
    assert _ids("lunch harbour") == ["b2"]  # one word in the subject, the other in the text
    assert _ids("snag") == ["b2"]  # part of an address
    assert _ids("zebra") == _ids("harbour quarterly") == []
    assert _ids("\x00") == ["a1", "b2"]


def test_filters_combine_with_the_text(mails):
    assert _ids("harbour", gone=False) == [] and _ids("harbour", gone=True) == ["b2"]
    assert _ids(sender="bob") == ["b2"] and _ids(folder="INBOX") == ["a1"] and _ids(year=2019) == []


@postgres_only
def test_search_syntax_and_word_forms(mails):
    assert _ids("invoice") == ["a1"]  # the text says "invoices"
    assert _ids('"quarterly invoices"') == ["a1"] and _ids('"invoices quarterly"') == []
    assert _ids("harbour OR quarterly") == ["a1", "b2"]
    assert _ids("quarterly -harbour") == ["a1"] and _ids("quarterly -ready") == []
    for odd in ('"', "-", "or", "the", "a & b | !c :*", "'; --"):
        _ids(odd)  # never an error


def test_unindexed_mail_is_still_found_by_its_headers(root):  # noqa: F811
    _save(root, _mail())
    assert _ids("ann hello") == ["a1"]


def test_indexing_continues_where_it_stopped_and_can_rebuild(mails, root):  # noqa: F811
    first, _ = mails
    GmailMessageText.objects.filter(pk=first.pk).delete()
    _save(root, b"", gid="c3", raw_path=str(root / "gmail" / "missing.eml"))
    out = io.StringIO()
    call_command("index_mail_text", workers=1, stdout=out)
    assert "Done: 1 indexed, 1 unreadable" in out.getvalue()
    out = io.StringIO()
    call_command("index_mail_text", workers=1, rebuild=True, stdout=out)
    assert "Done: 2 indexed, 1 unreadable" in out.getvalue()
    assert GmailMessageText.objects.count() == 2


@pytest.mark.parametrize("raw", [
    b"", b"\xff\xfe\x00", b"Content-Type: text/html\n\n" + b"<div>" * 3000 + b"deep",
    b"Content-Type: text/plain; charset=utf-8\n\n" + "дом слово ".encode() * 60_000,
    b"Content-Type: text/plain\n\n" + b" ".join(b"w%d" % i for i in range(60_000)),
])
def test_awkward_mail_can_be_indexed(root, raw):  # noqa: F811
    assert search.index_message(_save(root, raw))


def test_failing_to_index_is_harmless(root):  # noqa: F811
    message = _save(root, b"x")
    message.raw_path = str(root / "gmail")
    assert search.index_message(message) is False


def test_the_reader_searches_the_text(mails, staff):  # noqa: F811
    page = staff.get("/mail/?q=harbour")
    assert [m.gmail_id for m in page.context["page_obj"]] == ["b2"]


def test_search_and_read_as_json(mails):
    found = json.loads(_run("search", "harbour", "--json"))
    assert found["total"] == 1
    hit = found["results"][0]
    assert hit["id"] == "b2" and hit["in_gmail"] is False and "harbour" in hit["excerpt"]
    assert json.loads(_run("search", "--limit", "1", "--offset", "1", "--json"))["total"] == 2
    message = json.loads(_run("read", "a1", "--json"))
    assert "invoices are ready" in message["text"] and "zebra" not in message["text"]
    assert [a["name"] for a in message["attachments"]] == ["billfdp.pdf", "page.html"]
    assert json.loads(_run("status", "--json"))["searchable"] == 2


def test_text_output_cannot_drive_the_terminal(mails):
    assert "\x1b" not in _run("read", "b2") and "red" in _run("read", "b2")
    assert "b2" in _run("search", "harbour") and "saved: 2" in _run("status")


@pytest.mark.parametrize("args", [
    ("read", "nope"), ("search", "--after", "May"), ("search", "--limit", "0"), ("export", "nosuchword", "--out", "x")])
def test_mistakes_are_explained(mails, args):
    with pytest.raises(CommandError):
        _run(*args)


def test_export_round_trips_and_never_overwrites(mails, tmp_path):
    box = tmp_path / "out.mbox"
    _run("export", "--out", str(box))
    saved = [m for m in mailbox.mbox(box)]
    assert len(saved) == 2 and {m["Subject"] for m in saved} == {"Hello <b>", "Lunch"}
    assert oct(box.stat().st_mode)[-3:] == "600"
    with pytest.raises(CommandError):
        _run("export", "--out", str(box))
    _run("export", "harbour", "--out", str(tmp_path / "out.zip"))
    names = zipfile.ZipFile(tmp_path / "out.zip").namelist()
    assert names == ["gmail/b2.eml", "manifest.json"]


def test_the_command_changes_nothing(mails, tmp_path):
    before = list(GmailMessage.objects.order_by("pk").values())
    with connection.execute_wrapper(_only_reads):
        for args in (("search", "harbour"), ("read", "b2"), ("status",), ("export", "--out", str(tmp_path / "x.mbox"))):
            _run(*args)
    assert list(GmailMessage.objects.order_by("pk").values()) == before


def _only_reads(execute, sql, params, many, context):
    assert sql.lstrip().upper().startswith("SELECT"), sql
    return execute(sql, params, many, context)


def test_plain_text_keeps_words_apart():
    msg = reader.email.message_from_string("Content-Type: text/html\n\n<td>one</td><td>two</td><script>x()</script>")
    assert reader.plain_text(msg).split() == ["one", "two"]
