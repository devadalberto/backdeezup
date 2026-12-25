"""Saves the Drive files that have no copy here yet. It only reads from Drive.

Every run lists the whole Drive and compares it with the database, so nothing has to be remembered between
runs and a missed run loses nothing. A file that is saved is never downloaded again, also after an edit.
"""
import errno
import logging
import os
import time
import uuid

from django.db.models import F
from django.utils import timezone

from core import storage

from . import services_google as google
from . import utils
from .models import DriveAsset, RunLog

log = logging.getLogger(__name__)
RUN_PREFIX = "drive-"
KEEP_FREE_BYTES = 1024 ** 3


def last_run():
    """The latest finished run, or None."""
    return RunLog.objects.filter(run_id__startswith=RUN_PREFIX, finished_at__isnull=False).order_by("-started_at").first()


def is_known(file_id):
    """Whether this Drive file is recorded, as itself or by the Google Photos backup."""
    return DriveAsset.objects.filter(drive_id__in=(file_id, f"photos:{file_id}")).exists()


def run(minutes=20):
    """One backup. Returns counts. The caller makes sure there is only one at a time.

    No download starts after `minutes`; what is left waits for the next run.
    """
    RunLog.objects.filter(run_id__startswith=RUN_PREFIX, finished_at=None).update(
        status="FAILED", finished_at=timezone.now(), error_log=[{"step": "drive-backup", "error": "Cut off before it finished"}])
    entry = RunLog.objects.create(run_id=f"{RUN_PREFIX}{uuid.uuid4()}")
    totals = entry.totals = {"discovered": 0, "downloaded": 0, "failed": 0}
    deadline = time.monotonic() + minutes * 60
    try:
        listing = {f["id"]: f for f in google.list_all_files()}
        totals["discovered"] = _record(listing)
        for asset in _waiting(listing):
            if time.monotonic() >= deadline or storage.guard_block_reason():
                break
            totals["downloaded" if _save(asset) else "failed"] += 1
        entry.status = "OK"
    except Exception as exc:
        entry.status = "FAILED"
        entry.error_log = [{"step": "drive-backup", "error": str(exc)[:500], "ts": timezone.now().isoformat()}]
        raise
    finally:
        entry.finished_at = timezone.now()
        entry.save()
    log.info("drive backup: %s", totals)
    return totals


def _facts(file):
    return {"name": file.get("name", "")[:512], "mime_type": file.get("mimeType", "")[:128],
            "size_bytes": int(file.get("size") or 0), "md5_checksum": file.get("md5Checksum") or ""}


def _bare(drive_id):
    """The id Google uses. The Google Photos backup records the same files as photos:<id>."""
    return drive_id.removeprefix("photos:")


def _record(listing):
    """Add the files that are new, and refresh those still waiting, which may have changed since. Returns the new ones."""
    known = {_bare(drive_id) for drive_id in DriveAsset.objects.values_list("drive_id", flat=True)}
    new = [DriveAsset(drive_id=i, **_facts(f)) for i, f in listing.items() if i not in known]
    DriveAsset.objects.bulk_create(new, batch_size=500, ignore_conflicts=True)
    for asset in _waiting(listing):
        facts = _facts(listing[_bare(asset.drive_id)])
        if any(getattr(asset, field) != value for field, value in facts.items()):
            DriveAsset.objects.filter(pk=asset.pk).update(**facts)
    return len(new)


def _waiting(listing):
    """Files in the listing without a copy here. Those never tried go first, so a bad file can't block the rest."""
    rows = DriveAsset.objects.order_by(F("last_attempt_at").asc(nulls_first=True), "discovered_at", "pk")
    unsaved = DriveAsset.State.DISCOVERED
    # Some files are recorded twice, with and without photos:. One copy is enough, and both would go to the same path.
    done = {_bare(i) for i in rows.exclude(state=unsaved).values_list("drive_id", flat=True)}
    waiting = {}
    for asset in rows.filter(state=unsaved):
        file_id = _bare(asset.drive_id)
        if file_id in listing and file_id not in done:
            waiting.setdefault(file_id, asset)
    return list(waiting.values())


def _target(asset):
    major = asset.mime_type.split("/")[0]
    path = utils.deterministic_path(asset.name, _bare(asset.drive_id)[:32], major if major in ("image", "video", "audio") else "document")
    if asset.mime_type in google.GOOGLE_EXPORT_MAP:
        path = os.path.splitext(path)[0] + google.GOOGLE_EXPORT_MAP[asset.mime_type][1]
    return path


def _save(asset):
    """Download one file and check it. What went wrong is kept on the asset. Returns whether it is saved."""
    asset.last_attempt_at = timezone.now()
    changed = ["error", "last_attempt_at"]
    try:
        asset.download_path = _download(asset, _target(asset))
        asset.downloaded_at, asset.state, asset.error = asset.last_attempt_at, DriveAsset.State.DOWNLOADED, ""
        changed += ["download_path", "downloaded_at", "state"]
    except Exception as exc:
        asset.error = str(exc)[:500] or type(exc).__name__
    asset.save(update_fields=changed)
    return not asset.error


def _download(asset, path):
    if asset.size_bytes > storage.usage()["free"] - KEEP_FREE_BYTES:
        raise OSError(errno.ENOSPC, "No space left on device")
    part = path + ".part"
    if not google.download_or_export_file(_bare(asset.drive_id), asset.mime_type, part, size_hint=asset.size_bytes):
        raise RuntimeError("Download failed")
    if asset.mime_type in google.GOOGLE_EXPORT_MAP:  # Google's size is that of its own format, not of the export
        if not os.path.exists(part):  # a spreadsheet too big for Excel arrives as CSV
            part, path = path + ".csv", os.path.splitext(path)[0] + ".csv"
    else:
        problem = _difference(asset, part)
        if problem:
            os.remove(part)  # or the next run would go on from the damaged file
            raise RuntimeError(problem)
    os.replace(part, path)
    return path


def _difference(asset, path):
    """How the file on disk differs from what Google listed, or an empty string."""
    size = os.path.getsize(path)
    if size != asset.size_bytes:
        return f"Size mismatch: got {size}, expected {asset.size_bytes}"
    if asset.md5_checksum and utils.file_hash(path, "md5") != asset.md5_checksum:
        return "Checksum mismatch"
    return ""
