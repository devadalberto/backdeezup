"""Drive "Mark Delete" and "Commit Delete". Google is always a fake here."""
from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from django.core.management import call_command
from django.utils import timezone

from google_media_backup import services_google
from google_media_backup.models import DriveAsset, MediaItem

pytestmark = pytest.mark.django_db


@pytest.fixture
def drive(monkeypatch):
    svc = MagicMock()
    monkeypatch.setattr(services_google, "drive_service", lambda: svc)
    monkeypatch.setenv("DRIVE_DELETE_MODE", "trash")
    monkeypatch.setenv("MIN_RETENTION_DAYS", "3")
    return svc


@pytest.fixture
def staff(client, django_user_model):
    client.force_login(django_user_model.objects.create_user("boss", password="x", is_staff=True))
    return client


def _asset(drive_id, state="DELETE_PENDING", days=10, **kw):
    return DriveAsset.objects.create(
        drive_id=drive_id, name=drive_id, mime_type="image/jpeg", state=state,
        discovered_at=timezone.now() - timedelta(days=days), **kw)


def _trashed(drive):
    calls = drive.files.return_value.update.call_args_list
    assert all(c.kwargs["body"] == {"trashed": True} for c in calls)
    return [c.kwargs["fileId"] for c in calls]


def _states():
    return dict(DriveAsset.objects.values_list("drive_id", "state"))


def test_commit_delete_handles_every_file(staff, drive):
    for i in range(5):
        _asset(f"d{i}", error="Delete failed (trash)" if i == 0 else "")
    resp = staff.post("/api/sync/commit-delete")
    assert resp.json() == {"deleted": 5, "mode": "trash"}
    assert sorted(_trashed(drive)) == ["d0", "d1", "d2", "d3", "d4"]
    assert set(DriveAsset.objects.values_list("state", "error")) == {("DELETED", "")}
    drive.files.return_value.delete.assert_not_called()


def test_one_failure_does_not_stop_or_block_the_rest(staff, drive):
    for i in range(3):
        _asset(f"d{i}")
    drive.files.return_value.update.side_effect = (
        lambda fileId, body: MagicMock(execute=MagicMock(side_effect=OSError if fileId == "d0" else None)))
    assert staff.post("/api/sync/commit-delete?limit=2").json()["deleted"] == 1
    assert staff.post("/api/sync/commit-delete?limit=1").json()["deleted"] == 1
    assert _states() == {"d0": "DELETE_PENDING", "d1": "DELETED", "d2": "DELETED"}
    assert DriveAsset.objects.get(drive_id="d0").error == "Delete failed (trash)"


def test_recent_files_are_kept_and_do_not_use_up_the_batch(staff, drive):
    _asset("new", days=1)
    _asset("imported-recently", days=10, imported_at=timezone.now())
    _asset("old")
    assert staff.post("/api/sync/commit-delete?limit=1").json()["deleted"] == 1
    assert _trashed(drive) == ["old"]


def test_photos_items_are_never_sent_to_drive(staff, drive):
    _asset("photos:p1", state="VERIFIED")
    _asset("takeout:t1", state="VERIFIED")
    _asset("d1", state="VERIFIED")
    assert staff.post("/api/sync/mark-delete").json() == {"queued_for_delete": 1}
    DriveAsset.objects.filter(state="VERIFIED").update(state="DELETE_PENDING")
    assert staff.post("/api/sync/commit-delete").json()["deleted"] == 1
    assert _trashed(drive) == ["d1"]


def test_pipeline_command_marks_and_deletes(drive):
    for i in range(3):
        _asset(f"d{i}", state="VERIFIED")
    call_command("drive_pipeline", "mark-delete", limit=2)
    assert sorted(_states().values()) == ["DELETE_PENDING", "DELETE_PENDING", "VERIFIED"]
    call_command("drive_pipeline", "commit-delete")
    assert sorted(_states().values()) == ["DELETED", "DELETED", "VERIFIED"]


def test_import_and_verify_clear_an_old_error(staff, tmp_path, settings):
    settings.MEDIA_ROOT = str(tmp_path)
    src = tmp_path / "a.jpg"
    src.write_bytes(b"x")
    _asset("d1", state="DOWNLOADED", download_path=str(src), error="Download failed")
    assert staff.post("/api/sync/import").json() == {"imported": 1}
    assert staff.post("/api/sync/verify").json() == {"verified": 1}
    a = DriveAsset.objects.get(drive_id="d1")
    assert (a.state, a.error) == ("VERIFIED", "") and MediaItem.objects.count() == 1
