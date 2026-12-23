"""The pages in the side menu: who can open them, what they count, and that looking changes nothing."""
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from core import workspace
from google_gmail_backup.models import GmailLabel, GmailMessage, GmailSyncState, ProtectedSender
from google_media_backup.models import DriveAsset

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
    assert all(client.get(url).status_code == 302 for url in [*PAGES, "/htmx/stats/", "/files/1/", "/files/1/download/"])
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


def test_search_covers_mail_and_files(staff):
    _mail("a", subject="Lisbon trip")
    _file("lisbon.pdf")
    page = staff.get("/search/?q=lisbon")
    assert (page.context["mail_count"], page.context["file_count"], page.context["total"]) == (1, 1, 2)
    assert "&lt;b&gt;" in staff.get("/search/?q=<b>").content.decode()


def test_space_leaves_out_mail_worth_keeping(staff):
    old = timezone.now() - timedelta(days=500)
    promo = ["CATEGORY_PROMOTIONS"]
    _mail("go", labels=promo, date=old)
    _mail("new", labels=promo)
    _mail("star", labels=[*promo, "STARRED"], date=old)
    _mail("unchecked", labels=promo, date=old, state="DOWNLOADED")
    _mail("gone", labels=promo, date=old, state="TRASHED")
    ProtectedSender.objects.create(email="Bank@example.com")
    _mail("bank", labels=promo, date=old, from_address="Bank <bank@example.com>")
    page = staff.get("/space/")
    assert [m.gmail_id for m in page.context["page_obj"]] == ["go"]
    html = page.content.decode().split("<main")[1].split("</main>")[0]
    assert "<form" not in html and "<button" not in html and "<input" not in html
    assert staff.post("/space/").status_code == 405


def test_back_up_now_queues_only_the_two_backups(staff, monkeypatch):
    ran = []
    monkeypatch.setattr("core.actions.run_action", lambda name: ran.append(name) or (202, {"ok": True, "message": ""}))
    assert staff.get("/backup/now/").status_code == 405
    assert "Backing up mail and files now" in staff.post("/backup/now/", follow=True).content.decode()
    assert ran == ["gmail-backup", "drive-backup"]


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
