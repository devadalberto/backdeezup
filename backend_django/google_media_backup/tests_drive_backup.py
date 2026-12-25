"""The scheduled Drive backup, from the job down. Only Google is replaced: a dict of files stands in for it."""
import hashlib
import os

import pytest

from google_media_backup import services_google as google
from google_media_backup import utils
from google_media_backup.models import DriveAsset, RunLog
from google_media_backup.tasks import task_drive_backup

pytestmark = pytest.mark.django_db
DOC = "application/vnd.google-apps.document"


class FakeDrive:
    """Lists its files two to a page and serves their content. Files in `broken` can't be downloaded."""

    def __init__(self):
        self.content, self.meta, self.broken, self.downloads = {}, {}, set(), []

    def add(self, file_id, name="report.pdf", mime="application/pdf", content=b"data", **meta):
        self.content[file_id] = content
        self.meta[file_id] = {"id": file_id, "name": name, "mimeType": mime}
        if not mime.startswith("application/vnd.google-apps."):
            self.meta[file_id].update(size=str(len(content)), md5Checksum=hashlib.md5(content, usedforsecurity=False).hexdigest())
        self.meta[file_id].update(meta)

    def files(self):
        return self

    def list(self, pageToken=None, **_):
        self.start = int(pageToken or 0)
        return self

    def execute(self, **_):
        rows, end = list(self.meta.values()), self.start + 2
        return {"files": rows[self.start:end], **({"nextPageToken": str(end)} if end < len(rows) else {})}

    def download(self, file_id, mime_type, out_path, size_hint=None):
        self.downloads.append(file_id)
        if file_id in self.broken:
            return False
        with open(out_path, "wb") as f:
            f.write(self.content[file_id])
        return True


@pytest.fixture
def drive(monkeypatch, tmp_path, settings):
    settings.CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "drive"}}
    settings.MEDIA_ROOT = str(tmp_path)
    settings.STORAGE_GUARD_ENABLED = False
    from django.core.cache import cache
    cache.clear()
    fake = FakeDrive()
    monkeypatch.setattr(utils, "MEDIA_ROOT", tmp_path)
    monkeypatch.setattr(google, "drive_service", lambda *a: fake)
    monkeypatch.setattr(google, "download_or_export_file", fake.download)
    return fake


def saved():
    return {a.drive_id: open(a.download_path, "rb").read() for a in DriveAsset.objects.exclude(download_path="")}


def test_a_new_file_is_saved_on_the_next_run_and_only_once(drive):
    for n in range(3):  # more than one page
        drive.add(f"old{n}")
    assert task_drive_backup()["downloaded"] == 3
    drive.add("new", "notes.md", "text/markdown", b"hello")
    assert task_drive_backup()["downloaded"] == 1
    assert saved()["new"] == b"hello" and drive.downloads == ["old0", "old1", "old2", "new"]


def test_a_damaged_download_does_not_count_and_is_tried_again(drive):
    drive.add("a", content=b"whole file")
    whole, drive.content["a"] = drive.content["a"], b"cut"
    assert task_drive_backup() == {"discovered": 1, "downloaded": 0, "failed": 1}
    asset = DriveAsset.objects.get()
    assert asset.error and not asset.download_path and not list(utils.MEDIA_ROOT.rglob("*.p*"))
    drive.content["a"] = whole
    task_drive_backup()
    assert saved() == {"a": whole} and DriveAsset.objects.get().error == ""


def test_a_file_that_changed_while_waiting_is_checked_against_the_new_version(drive):
    drive.add("a", content=b"first")
    drive.broken.add("a")
    task_drive_backup()
    drive.broken.clear()
    drive.add("a", content=b"second version")
    assert task_drive_backup()["downloaded"] == 1 and saved() == {"a": b"second version"}


def test_files_that_keep_failing_do_not_hold_up_new_ones(drive):
    drive.add("bad")
    drive.broken.add("bad")
    task_drive_backup()
    drive.add("good")
    drive.downloads.clear()
    task_drive_backup()
    assert drive.downloads == ["good", "bad"]


def test_google_formats_are_exported_and_a_sheet_too_big_for_excel_is_kept_as_csv(drive, monkeypatch):
    drive.add("doc", "Letter", DOC, b"%PDF")
    drive.add("sheet", "Budget", "application/vnd.google-apps.spreadsheet", b"a,b")

    def download(file_id, mime_type, out_path, size_hint=None):
        if file_id == "sheet":  # what services_google does when Google refuses the Excel export
            out_path = os.path.splitext(out_path)[0] + ".csv"
        return drive.download(file_id, mime_type, out_path)
    monkeypatch.setattr(google, "download_or_export_file", download)
    assert task_drive_backup()["downloaded"] == 2
    paths = {a.drive_id: os.path.basename(a.download_path) for a in DriveAsset.objects.all()}
    assert paths == {"doc": "doc.pdf", "sheet": "sheet.csv"} and saved()["sheet"] == b"a,b"


def test_folders_and_formats_without_an_export_are_left_out(drive):
    for kind in ("folder", "shortcut", "map", "form"):
        drive.add(kind, kind, f"application/vnd.google-apps.{kind}")
    assert task_drive_backup()["discovered"] == 0 and not DriveAsset.objects.exists()


def test_what_is_already_here_is_left_alone(drive):
    DriveAsset.objects.create(drive_id="photos:pic", name="pic.jpg", mime_type="image/jpeg", state="VERIFIED")
    DriveAsset.objects.create(drive_id="gone", name="gone.pdf", mime_type="application/pdf", state="DELETED")
    DriveAsset.objects.create(drive_id="mine", name="mine.pdf", mime_type="application/pdf", state="VERIFIED", download_path="/x")
    before = list(DriveAsset.objects.order_by("pk").values())
    drive.add("pic", "pic.jpg", "image/jpeg")
    drive.add("gone")
    drive.add("mine", content=b"edited since")
    task_drive_backup()
    assert not drive.downloads and list(DriveAsset.objects.order_by("pk").values()) == before


def test_a_run_stops_at_its_time_limit_and_the_next_one_goes_on(drive):
    drive.add("a")
    assert task_drive_backup(minutes=0)["downloaded"] == 0
    assert task_drive_backup()["downloaded"] == 1


def test_nothing_is_downloaded_when_the_disk_has_no_room(drive, monkeypatch, settings):
    from core import storage

    drive.add("big", size=str(10 * 1024 ** 4), md5Checksum="")
    monkeypatch.setattr(storage, "usage", lambda: {"total": 100, "used": 50, "free": 50 * 1024 ** 3, "used_pct": 50.0})
    assert task_drive_backup()["failed"] == 1 and not drive.downloads
    assert "space" in DriveAsset.objects.get().error
    settings.STORAGE_GUARD_ENABLED, settings.STORAGE_PAUSE_PCT = True, 50
    assert task_drive_backup()["paused"]


def test_a_failed_listing_is_recorded_and_not_taken_for_an_empty_drive(drive, monkeypatch):
    monkeypatch.setattr(google, "drive_service", lambda *a: None)
    with pytest.raises(RuntimeError):
        task_drive_backup()
    run = RunLog.objects.get()
    assert run.status == "FAILED" and "Not signed in" in run.error_log[0]["error"] and run.finished_at
    monkeypatch.setattr(google, "drive_service", lambda *a: drive)
    task_drive_backup()  # the failed run doesn't block the next one
    assert RunLog.objects.filter(status="OK").count() == 1


def test_two_runs_never_overlap(drive, monkeypatch):
    drive.add("a")
    inner = []

    def download(*args, **kwargs):
        inner.append(task_drive_backup())
        return drive.download(*args, **kwargs)
    monkeypatch.setattr(google, "download_or_export_file", download)
    assert task_drive_backup()["downloaded"] == 1
    assert inner == [{"skipped": True, "reason": "already running"}]


def test_the_photos_backup_does_not_save_the_same_picture_again(drive):
    from google_media_backup.tasks import task_photos_discover

    drive.add("pic", "pic.jpg", "image/jpeg")
    task_drive_backup()
    assert task_photos_discover()["discovered"] == 0 and DriveAsset.objects.count() == 1


def test_it_is_scheduled_every_six_hours_and_can_be_turned_off(drive, settings):
    from celery_app import app

    entry = app.conf.beat_schedule["drive-backup"]
    assert entry["task"] == task_drive_backup.name and entry["schedule"].hour == {0, 6, 12, 18}
    settings.DRIVE_BACKUP = False
    drive.add("a")
    assert task_drive_backup()["skipped"] and not drive.downloads


def test_a_picture_the_photos_backup_found_but_never_saved_is_saved(drive):
    DriveAsset.objects.create(drive_id="photos:pic", name="pic.jpg", mime_type="image/jpeg")
    drive.add("pic", "pic.jpg", "image/jpeg")
    assert task_drive_backup() == {"discovered": 0, "downloaded": 1, "failed": 0}
    assert saved() == {"photos:pic": b"data"}


def test_a_picture_saved_by_the_photos_backup_is_never_overwritten(drive):
    drive.add("pic", "pic.jpg", "image/jpeg", b"original")
    DriveAsset.objects.create(drive_id="photos:pic", name="pic.jpg", mime_type="image/jpeg")
    task_drive_backup()
    DriveAsset.objects.create(drive_id="pic", name="pic.jpg", mime_type="image/jpeg")  # an older version made such pairs
    drive.add("pic", "pic.jpg", "image/jpeg", b"edited since")
    assert task_drive_backup()["downloaded"] == 0 and saved() == {"photos:pic": b"original"}


def test_odd_names_and_types_do_not_get_in_the_way(drive):
    drive.add("a", "Dr. " + "very long title " * 30)
    drive.add("b", "x" * 600 + ".pdf", "application/" + "y" * 200)
    assert task_drive_backup()["downloaded"] == 2
    for asset in DriveAsset.objects.all():
        asset.full_clean(exclude=["media_item", "error"])  # fits the columns, which only PostgreSQL enforces


def test_a_run_that_was_cut_off_is_recorded_as_failed_by_the_next_one(drive):
    RunLog.objects.create(run_id="drive-cut-off")
    RunLog.objects.create(run_id="something-else")
    task_drive_backup()
    assert dict(RunLog.objects.values_list("run_id", "status"))["drive-cut-off"] == "FAILED"
    assert RunLog.objects.get(run_id="something-else").status == "RUNNING"
