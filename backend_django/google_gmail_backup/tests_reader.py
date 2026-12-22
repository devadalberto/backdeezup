"""Saved mail is untrusted: it must display safely, read-only, and only to staff."""
import os
from datetime import datetime, timezone
from email.message import EmailMessage

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command

from google_gmail_backup import reader
from google_gmail_backup.models import GmailAttachment, GmailMessage

pytestmark = pytest.mark.django_db
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 40


@pytest.fixture
def root(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    (tmp_path / "gmail").mkdir()
    return tmp_path


@pytest.fixture
def staff(client):
    client.force_login(get_user_model().objects.create_user("reader", password="x", is_staff=True))
    return client


def _save(root, raw, gid="a1", **fields):
    path = root / "gmail" / f"{gid}.eml"
    path.write_bytes(raw)
    values = {"gmail_id": gid, "raw_path": str(path), "account_email": "me@example.com",
              "subject": "Hello", "from_address": "Ann <ann@example.com>",
              "date": datetime(2020, 5, 1, tzinfo=timezone.utc), "state": "DOWNLOADED", **fields}
    return GmailMessage.objects.create(**values)


def _mail(html='<p>Hi <img src="cid:logo@x"></p>'):
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = "Hello <b>", "Ann <ann@example.com>", "me@example.com"
    m.set_content("plain hi")
    m.add_alternative(html, subtype="html")
    m.get_payload()[1].add_related(PNG, "image", "png", cid="<logo@x>", filename="logo.png")
    m.add_attachment(b"%PDF-1", maintype="application", subtype="pdf", filename="../../bill\u202efdp.pdf")
    m.add_attachment("<script>alert(1)</script>", subtype="html", filename="page.html")
    return m.as_bytes()


EVIL = """
<script>alert(1)</script><style>body{background:url(http://t.example/s)}</style>
<meta http-equiv="refresh" content="0;url=http://evil.example"><base href="http://evil.example/">
<svg onload="alert(1)"><a xlink:href="javascript:alert(1)">x</a></svg><iframe src="http://evil.example"></iframe>
<form action="http://evil.example"><input name="pw"></form><p onclick="alert(1)" id="p">Text</p>
<a href=" java\nscript:alert(1)">bad</a><a href="https://ok.example/?a=1&b=2">good</a>
<div style="color:red;background-image:url('http://t.example/b.png');width:10px">styled</div>
<table background="http://t.example/c.png"><tr><td>cell</td></tr></table>
<img src="http://t.example/pixel.gif" onerror="alert(1)"><img src="cid:logo@x"><!-- <img src=x> -->
<img src="data:image/svg+xml;base64,AAAA"><noscript><p title="</noscript><img src=x onerror=alert(1)>"></noscript>
"""


def test_html_is_reduced_to_safe_markup(root):
    message = _save(root, _mail(EVIL))
    html, blocked = reader.body(reader.load(message.raw_path))
    low = html.lower()
    for bad in ("<script", "<style", "<meta", "<base", "<svg", "<iframe", "<form", "<input", "onclick", "onerror",
                "onload", "javascript:", "t.example", "evil.example", "url(", "<!--", "svg+xml"):
        assert bad not in low, bad
    assert "Text" in html and "color:red" in html and "cell" in html
    assert 'href="https://ok.example/?a=1&amp;b=2"' in html
    assert "data:image/png;base64," in html
    assert blocked == 2


def test_body_response_is_sandboxed(root, staff):
    message = _save(root, _mail(EVIL))
    r = staff.get(f"/mail/{message.pk}/body/")
    csp = r["Content-Security-Policy"]
    assert csp.startswith("sandbox ") and "default-src 'none'" in csp
    assert "allow-scripts" not in csp and "allow-same-origin" not in csp
    assert r["Referrer-Policy"] == "no-referrer"
    page = staff.get(f"/mail/{message.pk}/").content.decode()
    assert "Hello &lt;b&gt;" in page and 'sandbox="allow-popups' in page and "allow-scripts" not in page


def test_attachments_are_downloads(root, staff):
    message = _save(root, _mail())
    found = reader.attachments(reader.load(message.raw_path))
    assert [(a.filename, a.inline) for a in found] == \
        [("logo.png", True), ("billfdp.pdf", False), ("page.html", False)]
    r = staff.get(f"/mail/{message.pk}/attachments/{found[2].part_id}/")
    assert r.content.strip() == b"<script>alert(1)</script>"
    assert r["Content-Type"] == "application/octet-stream" and r["X-Content-Type-Options"] == "nosniff"
    assert r["Content-Disposition"].startswith("attachment")
    assert staff.get(f"/mail/{message.pk}/attachments/eml_part_99/").status_code == 404


def test_every_page_needs_staff_and_is_read_only(root, client, django_user_model):
    message = _save(root, _mail())
    urls = ["/mail/", "/mail/attachments/", f"/mail/{message.pk}/", f"/mail/{message.pk}/body/",
            f"/mail/{message.pk}/attachments/eml_part_4/"]
    assert all(client.get(u).status_code == 302 for u in urls)
    client.force_login(django_user_model.objects.create_user("plain", password="x"))
    assert all(client.get(u).status_code == 302 for u in urls)
    client.force_login(django_user_model.objects.create_user("boss", password="x", is_staff=True))
    assert all(client.post(u).status_code == 405 for u in urls)


def test_paths_outside_the_mail_folder_are_refused(root, staff):
    (root / "secret.txt").write_text("top secret")
    message = _save(root, b"", raw_path=str(root / "gmail" / ".." / "secret.txt"))
    os.symlink(root / "secret.txt", root / "gmail" / "link.eml")
    link = _save(root, b"", gid="b2", raw_path=str(root / "gmail" / "link.eml"))
    assert staff.get(f"/mail/{message.pk}/").status_code == 404
    assert staff.get(f"/mail/{link.pk}/body/").status_code == 404


@pytest.mark.parametrize("raw", [
    b"", b"no headers at all", b"Content-Type: text/html; charset=nonsense\n\n<b>caf\xe9",
    b"Content-Type: multipart/mixed; boundary=x\n\n--x\nContent-Type: text/plain\n\nunfinished",
    b"Subject: =?utf-8?B?broken\nContent-Type: text/plain; charset=utf-8\nContent-Transfer-Encoding: base64\n\n!!!",
    b"Content-Type: multipart/mixed\n\nno boundary",
    b"Content-Type: message/rfc822\n\nSubject: inner\n\nhello",
    b"Content-Type: text/html\n\n" + b"<div>" * 3000 + b"deep",
])
def test_malformed_mail_still_opens(root, staff, raw):
    message = _save(root, raw)
    assert staff.get(f"/mail/{message.pk}/").status_code == 200
    assert staff.get(f"/mail/{message.pk}/body/").status_code == 200


def test_filters_and_attachment_index(root, staff):
    first = _save(root, _mail(), labels=["INBOX"], thread_id="t")
    _save(root, b"Subject: x\n\nplain", gid="b2", subject="Other", labels=["SENT"], state="DELETED",
          date=datetime(2021, 1, 2, tzinfo=timezone.utc), thread_id="t")
    call_command("index_mail_attachments", workers=1, limit=0)
    call_command("index_mail_attachments", workers=1, limit=0)
    first.refresh_from_db()
    assert first.has_attachments and first.state == "DOWNLOADED"
    assert sorted(GmailAttachment.objects.values_list("filename", flat=True)) == ["billfdp.pdf", "page.html"]

    def total(query):
        return staff.get(f"/mail/?{query}").context["page_obj"].paginator.count

    assert [total(q) for q in ("", "folder=SENT", "year=2020", "gone=yes", "gone=no", "attached=1", "q=ann+other")] \
        == [2, 1, 1, 1, 1, 1, 1]
    assert total("year=%C2%B2&page=zzz&q=%00") == 2
    assert b"billfdp.pdf" in staff.get("/mail/attachments/?q=bill").content
    assert b"Same conversation" in staff.get(f"/mail/{first.pk}/").content


def test_newly_saved_mail_is_indexed_and_failure_is_harmless(root):
    message = _save(root, _mail())
    assert reader.index_attachments(message) == 2
    message.refresh_from_db()
    assert message.has_attachments
    message.raw_path = str(root / "gmail")
    assert reader.index_attachments(message) == 0
