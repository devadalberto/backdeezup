"""The queue of scanned attachments waiting for text recognition, and working through it.

Reads saved files only. recognize.py does the reading; search.py finds the result.
"""
import logging
import time
import zlib
from contextlib import contextmanager

from celery.exceptions import SoftTimeLimitExceeded
from django.db import InterfaceError, OperationalError, connection, transaction
from django.db.models import F

from . import documents, reader, recognize, search
from .models import GmailAttachmentText

log = logging.getLogger(__name__)
LOCK = zlib.crc32(b"recognize_scans")
MAX_INTERRUPTED = 3  # in a row; then the machine has a problem, not the documents


def waiting():
    """Documents without text of their own that were not tried yet, newest first."""
    return GmailAttachmentText.objects.filter(text="", error=GmailAttachmentText.NO_TEXT).order_by(
        F("attachment__message__date").desc(nulls_last=True), "attachment_id")


def work(seconds: float | None = None):
    """Read scans and make their messages searchable. Yields True or False for each: text or none.

    One at a time, and each is saved before the next starts, so it can be stopped at any moment. A
    second call while one is running does nothing. Only a problem with the document itself takes it
    off the queue. Raises recognize.Unavailable.
    """
    recognize.check()
    started, interrupted = time.monotonic(), 0
    with _alone() as alone:
        jobs = waiting().values_list("pk", "attachment__attachment_id", "attachment__message_id",
                                     "attachment__message__raw_path") if alone else []
        for pk, part_id, message_id, raw_path in list(jobs):
            if seconds is not None and time.monotonic() - started >= seconds:
                return
            path = reader.safe_eml_path(raw_path)
            if not path:
                continue  # the file may come back
            try:
                done = _one(pk, message_id, raw_path, reader.attachment_data(reader.load(path), part_id) or b"")
            except (OperationalError, InterfaceError, SoftTimeLimitExceeded):
                raise  # also ends the lock, so carrying on is not safe
            except (OSError, MemoryError, recognize.Interrupted) as exc:
                log.warning("Text recognition of attachment %s was interrupted, will try again: %r", pk, exc)
                interrupted += 1
                if interrupted == MAX_INTERRUPTED:
                    return
                continue
            except documents.Unreadable as exc:
                done = _save(pk, error=str(exc))
            except Exception:
                log.exception("Could not recognize the text of attachment %s", pk)
                done = _save(pk, error=recognize.FAILED)
            interrupted = 0
            if done is not None:
                yield done


def _one(pk, message_id, raw_path, data) -> bool | None:
    found = recognize.read(data)
    text = search.storable(found.text).strip()
    if not text:
        return _save(pk, error="no text, not even as a scan")
    with transaction.atomic():
        done = _save(pk, text=text, recognized=True, error=GmailAttachmentText.PARTLY if found.partly else "")
        if done:
            search.store([(message_id, search.extract(raw_path))])
    return done


def _save(pk, text="", **fields) -> bool | None:
    """Whether there is text now, or None when the row is gone: --retry clears rows."""
    changed = GmailAttachmentText.objects.filter(pk=pk).update(text=text, **fields)
    return bool(text) if changed else None


@contextmanager
def _alone():
    """True unless another process is at work. PostgreSQL frees the lock even after a crash."""
    if connection.vendor != "postgresql":
        yield True
        return
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [LOCK])
        alone = cursor.fetchone()[0]
    try:
        yield alone
    finally:
        if alone and connection.connection and not connection.connection.closed:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s)", [LOCK])
