"""The pages in the side menu: who can open them, what they count, and that looking changes nothing."""
import re
from datetime import timedelta

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from core import workspace
from google_gmail_backup.models import GmailAttachment, GmailEvent, GmailLabel, GmailMessage, GmailSyncState
from google_media_backup.models import DriveAsset, RunLog

pytestmark = pytest.mark.django_db
PAGES = ["/", "/files/", "/search/", "/search/?q=hello", "/backup/", "/space/", "/settings/", "/mail/", "/mail/attachments/",
         "/mail/removed/", "/photos/"]


@pytest.fixture
def staff(client, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    client.force_login(get_user_model().objects.create_superuser("s", password="x"))
    return client


@pytest.fixture
def signed_in(monkeypatch):
    monkeypatch.setattr(workspace, "_signed_in", lambda: True)
    monkeypatch.setattr(workspace, "next_sync", timezone.now)


def _mail(gid, **fields):
    return GmailMessage.objects.create(**{
        "gmail_id": gid, "raw_path": f"/x/{gid}.eml", "account_email": "me@example.com", "subject": f"Subject {gid}",
        "from_address": "Ann <ann@example.com>", "state": "VERIFIED", "date": timezone.now(), "size_estimate": 1000, **fields})


def _file(name, **fields):
    return DriveAsset.objects.create(**{"drive_id": name, "name": name, "mime_type": "application/pdf", **fields})


def test_pages_need_staff_and_never_write(client, staff, django_user_model):
    _mail("a", labels=["INBOX"])
    _file("lease.pdf")
    for url in PAGES:
        with CaptureQueriesContext(connection) as queries:
            response = staff.get(url)
        assert response.status_code == 200, url
        assert "no-store" in response["Cache-Control"], url
        writes = [q["sql"] for q in queries if q["sql"].split()[0] in ("INSERT", "UPDATE", "DELETE")]
        assert not writes, (url, writes)
    client.force_login(django_user_model.objects.create_user("plain", password="x"))
    assert all(client.get(url).status_code == 302 for url in [*PAGES, "/htmx/stats/", "/files/1/", "/files/1/download/", "/space/1/"])
    assert client.post("/backup/now/").status_code == 302


def test_first_run_opens_setup(client):
    assert client.get("/")["Location"] == "/setup/"


def test_menu_is_empty_without_staff(client, rf):
    from core.context_processors import workspace as processor

    assert not processor(rf.get("/vault/"))["ws"]


def test_labels_count_nested_mail_once(staff):
    for label_id, name in (("L1", "4-Work"), ("L2", "4-Work/Jobs"), ("L3", "Trip/2020"), ("L4", "Unused")):
        GmailLabel.objects.create(account_email="me@example.com", label_id=label_id, name=name, is_user=True)
    _mail("a", labels=["INBOX", "L1", "L2"])
    _mail("b", labels=["L2"])
    _mail("c", labels=["L3"])
    folders, _, labels = workspace.mail_folders("")
    assert folders[0]["count"] == 1
    assert [(x["name"], x["count"]) for x in labels] == [("4-Work", 2), ("Trip/2020", 1)]
    assert [(x["name"], x["count"], x["on"]) for x in workspace.mail_folders("L2")[2]] == \
        [("4-Work", 2, False), ("Jobs", 2, True), ("Trip/2020", 1, False)]
    assert staff.get("/mail/?folder=L1").context["page_obj"].paginator.count == 2


def test_backup_verdict(staff, signed_in):
    assert workspace.backup_state()["word"] == "Not started"
    state = GmailSyncState.objects.create(email="me@example.com", last_incremental_at=timezone.now())
    assert workspace.backup_state()["level"] == "ok"
    state.last_incremental_at = timezone.now() - timedelta(hours=30)
    state.save()
    assert workspace.backup_state()["word"] == "Behind"
    state.last_error = "invalid_grant: expired"
    state.save()
    found = workspace.backup_state()
    assert found["level"] == "warn" and "Reconnect" in found["text"]


def test_the_backup_page_says_when_drive_was_checked_and_if_that_failed(staff, signed_in):
    GmailSyncState.objects.create(email="me@example.com", last_incremental_at=timezone.now())
    assert staff.get("/backup/").context["drive"] is None
    run = RunLog.objects.create(run_id="drive-1", status="OK", finished_at=timezone.now(),
                                totals={"discovered": 3, "downloaded": 2, "failed": 1})
    assert "2 saved, 1 failed" in staff.get("/backup/").content.decode() and workspace.backup_state()["level"] == "ok"
    run.status, run.error_log = "FAILED", [{"step": "drive-backup", "error": "invalid_grant: expired"}]
    run.save()
    found = workspace.backup_state()
    assert found["title"] == "The last check for new Drive files failed" and "Reconnect" in found["text"]


def test_not_connected_is_said_first(staff, monkeypatch):
    monkeypatch.setattr(workspace, "_signed_in", lambda: False)
    assert "Not connected" in staff.get("/").content.decode()


def test_files_download_only_from_the_media_folder(staff, tmp_path):
    inside = tmp_path / "report.docx"
    inside.write_bytes(b"data")
    secret = tmp_path.parent / "secret.txt"
    secret.write_text("no")
    good = _file("Report", mime_type="application/vnd.google-apps.document", download_path=str(inside))
    bad = _file("bad", download_path=str(secret))
    response = staff.get(f"/files/{good.pk}/download/")
    assert b"".join(response.streaming_content) == b"data" and 'filename="Report.docx"' in response["Content-Disposition"]
    assert response["Content-Type"] == "application/octet-stream"
    assert staff.get(f"/files/{bad.pk}/download/").status_code == 404
    assert "missing from the disk" in staff.get(f"/files/{bad.pk}/").content.decode()


def test_files_filter_and_sort(staff):
    _file("b.pdf", size_bytes=1, download_path="/x", downloaded_at=timezone.now())
    _file("a.png", mime_type="image/png", size_bytes=2, error="Download/export failed")
    _file("photos:1")

    def names(query):
        return [f.name for f in staff.get(f"/files/?{query}").context["page_obj"]]
    assert names("") == ["b.pdf", "a.png"] and names("order=name") == ["a.png", "b.pdf"]
    assert names("type=image") == names("only=problems") == names("q=PNG") == ["a.png"]
    assert names("order=nope&type=nope&page=zzz&q=%00") == ["b.pdf", "a.png"]
    assert "a.png" in staff.get("/backup/").content.decode()


def _heads(response):
    """{column: aria-sort} for the sortable columns of the first table on the page."""
    head = re.search(r"<thead>(.*?)</thead>", response.content.decode(), re.S)[1]
    return {name: sort for sort, name in re.findall(r'<th scope="col"(?: aria-sort="(\w+)")?>.*?<a href="[^"]*">([^<]+)</a>', head)}


def _names(staff, url, field):
    return [getattr(row, field) for row in staff.get(url).context["page_obj"]]


def test_every_column_of_the_long_tables_sorts_the_whole_list(staff):
    first = _mail("a", subject="alpha", from_address='"Zoe" <z@example.com>')
    second = _mail("b", subject="Beta", from_address="ann@example.com", date=timezone.now() - timedelta(days=9))
    for message, name, size in ((first, "B.pdf", 5), (second, "a.pdf", 7)):
        GmailAttachment.objects.create(message=message, attachment_id="1", filename=name, size=size)
    GmailEvent.objects.create(message=first, kind="SPAM", at=timezone.now() - timedelta(days=1))
    GmailEvent.objects.create(message=second, kind="TRASHED")
    _file("b.pdf", size_bytes=1, download_path="/x", downloaded_at=timezone.now())
    _file("A.pdf", size_bytes=2, error="Download failed")

    assert _heads(staff.get("/mail/attachments/")) == {"File": "", "Email": "", "Size": "", "Date": "descending"}
    for order, expected in {"file": ["a.pdf", "B.pdf"], "email": ["B.pdf", "a.pdf"], "-size": ["a.pdf", "B.pdf"],
                            "date": ["a.pdf", "B.pdf"], "": ["B.pdf", "a.pdf"]}.items():
        assert _names(staff, f"/mail/attachments/?order={order}", "filename") == expected
        assert _names(staff, f"/mail/attachments/?order={order}&rows=all", "filename") == expected

    assert _heads(staff.get("/mail/removed/?order=from")) == {"Email": "", "From": "ascending", "What happened": "", "When": ""}
    for order, expected in {"email": [first, second], "from": [second, first], "what": [second, first],
                            "when": [first, second], "": [second, first]}.items():
        assert _names(staff, f"/mail/removed/?order={order}", "message") == expected

    assert _heads(staff.get("/files/")) == {"Name": "", "Saved": "descending", "Size": "", "Backup": ""}
    for order, expected in {"name": ["A.pdf", "b.pdf"], "backup": ["A.pdf", "b.pdf"], "-backup": ["b.pdf", "A.pdf"],
                            "saved": ["b.pdf", "A.pdf"], "-saved": ["b.pdf", "A.pdf"]}.items():
        assert _names(staff, f"/files/?order={order}", "name") == expected  # a file with no date is last both ways


def test_a_column_heading_turns_its_order_around_and_keeps_the_filters(staff):
    _file("a.pdf")
    html = staff.get("/files/?q=a&order=-size&rows=200&page=1").content.decode()
    assert "?q=a&amp;rows=200&amp;order=size" in html and "?q=a&amp;rows=200&amp;order=name" in html


def test_how_many_rows_are_shown(staff):
    DriveAsset.objects.bulk_create(DriveAsset(drive_id=str(n), name=f"{n:03}", mime_type="x/y") for n in range(450))

    def shown(query):
        return len(staff.get(f"/files/?order=name{query}").context["page_obj"])
    assert [shown(q) for q in ("", "&rows=200", "&rows=300", "&rows=400", "&rows=all", "&rows=7", "&page=5")] == \
        [100, 200, 300, 400, 450, 100, 50]
    html = staff.get("/files/?rows=all").content.decode()
    assert re.findall(r'<option value="(\d+|all)"( selected)?>', html) == \
        [("100", ""), ("200", ""), ("300", ""), ("400", ""), ("all", " selected")]


def test_every_table_can_be_sorted():
    """A table split over pages is sorted by the server, or only the rows on screen would be. app.js does all others."""
    templates = [f for f in settings.BASE_DIR.rglob("templates/**/*.html") if "<table" in f.read_text()]
    assert len(templates) > 10
    for f in templates:
        text = f.read_text()
        assert text.count("<table") == text.count('<table class="t'), f
        if "_pager.html" in text:
            assert text.count("<table") == text.count("workspace/_heads.html") == text.count("workspace/_table_options.html"), f


def test_search_covers_mail_and_files(staff):
    _mail("a", subject="Lisbon trip")
    _file("lisbon.pdf")
    page = staff.get("/search/?q=lisbon")
    assert (page.context["mail_count"], page.context["file_count"], page.context["total"]) == (1, 1, 2)
    assert "&lt;b&gt;" in staff.get("/search/?q=<b>").content.decode()


def test_back_up_now_queues_only_the_two_backups(staff, monkeypatch):
    ran = []
    monkeypatch.setattr("core.actions.run_action", lambda name: ran.append(name) or (202, {"ok": True, "message": ""}))
    assert staff.get("/backup/now/")["Location"] == "/backup/" and not ran
    assert "Backing up mail and files now" in staff.post("/backup/now/", follow=True).content.decode()
    assert ran == ["gmail-backup", "drive-backup"]


def test_addresses_for_buttons_go_back_to_their_page_and_do_nothing(staff, client):
    pages = {"/backup/now/": "/backup/", "/dashboard/export/": "/settings/", "/dashboard/disconnect/": "/dashboard/connect/",
             "/dashboard/connect/start/": "/dashboard/connect/", "/mail/spam/spam/": "/mail/spam/",
             "/mail/spam/add/": "/mail/spam/lists/"}
    assert {url: staff.get(url).headers.get("Location") for url in pages} == pages
    assert all(staff.put(url).status_code == 405 for url in pages)


def test_message_opens_next_to_the_list(staff, tmp_path):
    (tmp_path / "gmail").mkdir()
    path = tmp_path / "gmail" / "a.eml"
    path.write_bytes(b"Subject: Hi/there\nFrom: Ann <ann@example.com>\n\nplain <b>")
    m = _mail("a", raw_path=str(path), subject="Hi/there")
    pane = staff.get(f"/mail/{m.pk}/?year=2020", headers={"X-Pane": "1"}).content.decode()
    assert pane.startswith("<article") and "/mail/?year=2020" in pane
    assert 'aria-current="true"' in staff.get(f"/mail/{m.pk}/").content.decode()
    assert 'class="plain"' in staff.get(f"/mail/{m.pk}/body/").content.decode()
    saved = staff.get(f"/mail/{m.pk}/download/")
    assert b"".join(saved.streaming_content) == path.read_bytes() and 'filename="Hi_there.eml"' in saved["Content-Disposition"]
