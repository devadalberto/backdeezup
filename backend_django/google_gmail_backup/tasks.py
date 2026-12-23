"""
Celery tasks for Gmail pipeline and cleanup.
These are the direct replacements for the APScheduler jobs in scheduler.py.
"""
import logging
import random

from celery import shared_task

from core.storage import storage_guard

from .schemas import snapshot_from_message

log = logging.getLogger(__name__)


def _acquire_lock(task_name: str, ttl_seconds: int = 7200) -> bool:
    """Acquire a Redis lock for a task. Returns False if already running.

    Lock key includes the date so it auto-expires at end of day.
    If Redis is down, fail open — don't block tasks.
    """
    try:
        from django.core.cache import cache
        import datetime
        key = f"celery:lock:{task_name}:{datetime.date.today().isoformat()}"
        return cache.add(key, "1", ttl_seconds)
    except Exception:
        return True  # fail open -- don't block tasks if Redis is down


def _release_lock(task_name: str) -> None:
    """Release a Redis lock for a task."""
    try:
        from django.core.cache import cache
        import datetime
        key = f"celery:lock:{task_name}:{datetime.date.today().isoformat()}"
        cache.delete(key)
    except Exception:
        pass


def _record_task_failure(task_name: str, exc: Exception) -> None:
    """Record task failure on all GmailSyncState rows and fire Sentry if configured."""
    try:
        from .models import GmailSyncState
        from django.utils import timezone
        # Update all sync state rows — in single-account setup there's only one
        GmailSyncState.objects.update(
            last_error=f"[{task_name}] {str(exc)[:900]}",
            last_error_at=timezone.now(),
        )
    except Exception:
        pass
    try:
        import sentry_sdk
        sentry_sdk.capture_exception(exc)
    except Exception:
        pass
    try:
        from core.errors import humanize_error
        from core import notify
        info = humanize_error(exc)
        if info["code"] == "invalid_grant":
            notify.send("oauth_revoked", "Google access was revoked or expired", info["hint"])
        notify.send("backup_task_failure", f"Backup task '{task_name}' failed", f"{info['title']} -- {info['hint']}")
    except Exception:
        pass


def _full_sync(email: str, replace_cursor: bool = False) -> dict:
    from django.utils import timezone

    from . import removals
    from .labels import catch_up_if_needed
    from .models import GmailSyncState
    from .sync import full_sync

    result = full_sync(email, replace_cursor=replace_cursor)
    GmailSyncState.objects.filter(email=email).update(last_incremental_at=timezone.now(), last_error="")
    log.info("task_gmail_incremental_sync: full listing found %d new messages", result["discovered"])
    removals.check_trash_and_spam(email)
    catch_up_if_needed(email)
    removals.catch_up_if_needed(email)
    return {"added": result["discovered"], "soft_deleted": 0, "restored": 0, "full_sync": True}


@shared_task(bind=True, max_retries=3, default_retry_delay=120, name="google_gmail_backup.tasks.task_gmail_incremental_sync")
def task_gmail_incremental_sync(self):
    """Incremental Gmail sync — picks up new messages since last historyId."""
    try:
        from googleapiclient.errors import HttpError

        from . import removals
        from .labels import catch_up_if_needed
        from .models import GmailSyncState
        from .services_gmail import get_authenticated_email
        from .sync import incremental_sync

        email = get_authenticated_email()
        if not email:
            log.warning("task_gmail_incremental_sync: not authenticated, skipping")
            return {"skipped": True, "reason": "not authenticated"}

        state = GmailSyncState.objects.filter(email=email).first()
        if not state or not state.last_history_id:
            log.info("task_gmail_incremental_sync: no historyId yet, listing the whole mailbox")
            return _full_sync(email)

        try:
            result = incremental_sync(state)
        except HttpError as exc:
            if exc.resp.status != 404:
                raise
            # Gmail keeps about a week of history. Whatever arrived since the stored position can
            # only be found by listing the mailbox, so do that before moving the position.
            log.warning("task_gmail_incremental_sync: historyId expired (404), listing the whole mailbox")
            return _full_sync(email, replace_cursor=True)
        log.info("task_gmail_incremental_sync: complete, %s", result)
        # Last, so trouble here never holds up new mail.
        labels = catch_up_if_needed(email)
        result["deleted"] += removals.catch_up_if_needed(email)
        return {**result, "labels_corrected": labels["changed"]} if labels else result

    except Exception as exc:
        from googleapiclient.errors import HttpError as GHttpError
        if isinstance(exc, GHttpError) and exc.resp.status == 429:
            # Quota exceeded: exponential backoff
            backoff = min(60 * (2 ** self.request.retries) + random.uniform(0, 30), 600)
            log.warning("task_gmail_incremental_sync: quota exceeded (429), retrying in %.1fs (attempt %d)", backoff, self.request.retries + 1)
            raise self.retry(exc=exc, countdown=int(backoff))
        log.error("task_gmail_incremental_sync failed: %s", exc)
        _record_task_failure("incremental_sync", exc)
        raise self.retry(exc=exc)


@shared_task(bind=True, max_retries=2, default_retry_delay=60, name="google_gmail_backup.tasks.task_apply_protected_senders")
def task_apply_protected_senders(self):
    """Star + label messages from protected senders."""
    from google_media_backup.services_google import is_cleanup_paused
    if is_cleanup_paused():
        log.info("task_apply_protected_senders: cleanup paused (CLEANUP_PAUSED), skipping")
        return {"skipped": True, "reason": "paused"}
    if not _acquire_lock("apply_protected_senders"):
        log.info("task_apply_protected_senders: already queued/running, skipping duplicate")
        return {"skipped": True, "reason": "duplicate"}
    try:
        from .services_rules import apply_protected_sender_rules
        audit = apply_protected_sender_rules()
        log.info("task_apply_protected_senders: %d affected", audit.affected_count)
        return {"affected": audit.affected_count}
    except Exception as exc:
        from googleapiclient.errors import HttpError as GHttpError
        if isinstance(exc, GHttpError) and exc.resp.status == 429:
            # Quota exceeded: exponential backoff
            backoff = min(60 * (2 ** self.request.retries) + random.uniform(0, 30), 600)
            log.warning("task_apply_protected_senders: quota exceeded (429), retrying in %.1fs (attempt %d)", backoff, self.request.retries + 1)
            raise self.retry(exc=exc, countdown=int(backoff))
        log.error("task_apply_protected_senders failed: %s", exc)
        raise self.retry(exc=exc)
    finally:
        _release_lock("apply_protected_senders")


@shared_task(bind=True, max_retries=2, default_retry_delay=60, name="google_gmail_backup.tasks.task_run_cleanup_rules")
def task_run_cleanup_rules(self):
    """Run all enabled cleanup rules."""
    if not _acquire_lock("cleanup_rules"):
        log.info("task_run_cleanup_rules: already queued/running, skipping duplicate")
        return {"skipped": True, "reason": "duplicate"}
    try:
        from .services_rules import run_all_enabled_rules
        results = run_all_enabled_rules(dry_run=False, actor_label="celery")
        total = sum(a.affected_count for a in results)
        log.info("task_run_cleanup_rules: %d total affected across %d rules", total, len(results))
        return {"affected": total, "rules_run": len(results)}
    except Exception as exc:
        from googleapiclient.errors import HttpError as GHttpError
        if isinstance(exc, GHttpError) and exc.resp.status == 429:
            # Quota exceeded: exponential backoff
            backoff = min(60 * (2 ** self.request.retries) + random.uniform(0, 30), 600)
            log.warning("task_run_cleanup_rules: quota exceeded (429), retrying in %.1fs (attempt %d)", backoff, self.request.retries + 1)
            raise self.retry(exc=exc, countdown=int(backoff))
        log.error("task_run_cleanup_rules failed: %s", exc)
        raise self.retry(exc=exc)
    finally:
        _release_lock("cleanup_rules")


@shared_task(name="google_gmail_backup.tasks.task_free_space")
def task_free_space(run_id: int):
    """Carry on with a run the owner started on the Free up space page. Never scheduled."""
    from .space import work

    if work(run_id):
        task_free_space.delay(run_id)


@shared_task(name="google_gmail_backup.tasks.task_recognize_scans")
def task_recognize_scans(minutes: float = 20):
    """Start text recognition for scanned attachments. Reads saved files only.

    It runs next to the worker, not in it: the job ends at once, so mail sync, downloads and moves never
    wait for it. It stops by itself, or with the container.
    """
    import subprocess
    import sys

    from django.conf import settings

    from . import recognize, scans

    if not settings.RECOGNIZE_SCANS:  # the scheduler keeps a job it once had, so check here as well
        return {"skipped": True, "reason": "RECOGNIZE_SCANS=0"}
    waiting = scans.waiting().count()
    if not waiting:
        return {"skipped": True, "reason": "nothing waiting"}
    recognize.check()  # so that missing programs show up as a failed job
    subprocess.Popen(["nice", "-n", "19", sys.executable, "manage.py", "recognize_mail_documents", f"--minutes={minutes}"],
                     cwd=settings.BASE_DIR, stdin=subprocess.DEVNULL, start_new_session=True)
    return {"started": True, "waiting": waiting}


@shared_task(name="google_gmail_backup.tasks.task_spam_senders")
def task_spam_senders():
    """Update the spam sender lists, look for their senders in the saved mail, and label what the owner confirmed."""
    from django.conf import settings

    from . import spam

    if not settings.SPAM_LISTS:  # the scheduler keeps a job it once had, so check here as well
        return {"skipped": True, "reason": "SPAM_LISTS=0"}
    spam.update()
    return {**spam.find(), "labelled": spam.tag()}


@shared_task(name="google_gmail_backup.tasks.task_gmail_download_batch")
@storage_guard
def task_gmail_download_batch(limit: int = 500, workers: int = 10):
    """Trigger a download batch — useful for on-demand pipeline from web UI."""
    import subprocess
    import sys
    result = subprocess.run(
        [sys.executable, "manage.py", "gmail_pipeline", "download",
         f"--limit={limit}", f"--workers={workers}"],
        capture_output=True, text=True,
        cwd="/app/backend_django",
    )
    return {"stdout": result.stdout[-2000:], "returncode": result.returncode}


@shared_task(bind=True, max_retries=1, default_retry_delay=300, name="google_gmail_backup.tasks.task_gmail_reconcile")
def task_gmail_reconcile(self):
    """Compare local VERIFIED messages against live Gmail — mark missing as SOFT_DELETED.

    Uses list diff strategy: fetches all live Gmail IDs (~50 API calls) then diffs
    against local DB — avoids per-message API calls (was 25,000 calls → ~7h runtime).
    Only calls messages.get() for IDs that exist locally but not in Gmail list.
    """
    if not _acquire_lock("gmail_reconcile"):
        log.info("task_gmail_reconcile: already queued/running, skipping duplicate")
        return {"skipped": True, "reason": "duplicate"}
    try:
        from .services_gmail import gmail_service
        from .models import GmailMessage
        from django.utils import timezone

        svc = gmail_service()
        if not svc:
            log.warning("task_gmail_reconcile: not authenticated, skipping")
            return {"skipped": True, "reason": "not authenticated"}

        # Step 1: get all local VERIFIED/DOWNLOADED IDs
        local_ids = set(
            GmailMessage.objects.filter(
                state__in=[GmailMessage.STATE_VERIFIED, GmailMessage.STATE_DOWNLOADED]
            ).values_list("gmail_id", flat=True)
        )
        log.info("task_gmail_reconcile: %d local messages to check", len(local_ids))

        # Step 2: fetch all live Gmail IDs using messages.list (not messages.get)
        # Excludes trash/spam by default — gives us what's in normal labels
        live_ids = set()
        page_token = None
        pages = 0
        while True:
            params = {"userId": "me", "maxResults": 500, "fields": "messages(id),nextPageToken"}
            if page_token:
                params["pageToken"] = page_token
            res = svc.users().messages().list(**params).execute()
            for m in res.get("messages", []):
                live_ids.add(m["id"])
            page_token = res.get("nextPageToken")
            pages += 1
            if not page_token:
                break
        log.info("task_gmail_reconcile: fetched %d live IDs in %d pages", len(live_ids), pages)

        # Step 3: diff — IDs in local DB but NOT in live Gmail list
        missing_ids = local_ids - live_ids
        log.info("task_gmail_reconcile: %d potentially missing (may be in archive/sent/spam)", len(missing_ids))

        # Step 4: for missing IDs, call messages.get to confirm they're truly gone
        # (they may be in Archive, Sent, Spam — just not in the default list)
        import time
        soft_deleted = 0
        confirmed = len(local_ids) - len(missing_ids)
        errors = 0
        now = timezone.now()

        BATCH_SIZE = 50
        missing_list = list(missing_ids)
        for i in range(0, len(missing_list), BATCH_SIZE):
            batch = missing_list[i:i + BATCH_SIZE]
            for gmail_id in batch:
                try:
                    result = svc.users().messages().get(
                        userId="me", id=gmail_id, format="minimal",
                        fields="id,labelIds",
                    ).execute()
                    labels = result.get("labelIds", [])
                    if "TRASH" in labels:
                        _mark_soft_deleted(gmail_id, "gmail_user", now)
                        soft_deleted += 1
                    else:
                        confirmed += 1  # exists in archive/sent/other label
                except Exception as exc:
                    # Only the status counts: the text holds the URL, and a message id can contain "404".
                    if getattr(getattr(exc, "resp", None), "status", None) == 404:
                        _mark_soft_deleted(gmail_id, "gmail_sync", now)
                        soft_deleted += 1
                    else:
                        log.warning("task_gmail_reconcile: error checking %s: %s", gmail_id, exc)
                        errors += 1
            if i + BATCH_SIZE < len(missing_list):
                time.sleep(0.1)  # rate limit only on the targeted subset

        log.info(
            "task_gmail_reconcile: confirmed=%d soft_deleted=%d errors=%d "
            "(list_pages=%d, targeted_checks=%d)",
            confirmed, soft_deleted, errors, pages, len(missing_ids),
        )
        return {"confirmed": confirmed, "soft_deleted": soft_deleted, "errors": errors,
                "list_pages": pages, "targeted_checks": len(missing_ids)}

    except Exception as exc:
        from googleapiclient.errors import HttpError as GHttpError
        if isinstance(exc, GHttpError) and exc.resp.status == 429:
            # Quota exceeded: exponential backoff
            backoff = min(60 * (2 ** self.request.retries) + random.uniform(0, 30), 600)
            log.warning("task_gmail_reconcile: quota exceeded (429), retrying in %.1fs (attempt %d)", backoff, self.request.retries + 1)
            raise self.retry(exc=exc, countdown=int(backoff))
        log.error("task_gmail_reconcile failed: %s", exc)
        _record_task_failure("task_gmail_reconcile", exc)
        raise self.retry(exc=exc)
    finally:
        _release_lock("gmail_reconcile")


def _mark_soft_deleted(gmail_id: str, source: str, now) -> None:
    """Mark a single GmailMessage as SOFT_DELETED with metadata snapshot."""
    from .models import GmailMessage
    from .removals import record
    from .sync import STILL_THERE
    try:
        msg = GmailMessage.objects.get(gmail_id=gmail_id)
        if msg.state in STILL_THERE or not msg.metadata_snapshot:
            msg.metadata_snapshot = snapshot_from_message(msg)
        msg.state = GmailMessage.STATE_SOFT_DELETED
        msg.deleted_at = now
        msg.deletion_source = source
        msg.save(update_fields=["state", "deleted_at", "deletion_source", "metadata_snapshot"])
        record(msg, "TRASHED" if source == "gmail_user" else "DELETED")
    except GmailMessage.DoesNotExist:
        pass


@shared_task(name="google_gmail_backup.tasks.task_purge_expired_soft_deletes")
def task_purge_expired_soft_deletes():
    """Purge SOFT_DELETED records older than 90 days — set state to DELETED, keep .eml on disk."""
    from datetime import timedelta
    from .models import GmailMessage
    from django.utils import timezone

    cutoff = timezone.now() - timedelta(days=GmailMessage.RETENTION_DAYS)
    expired = GmailMessage.objects.filter(
        state=GmailMessage.STATE_SOFT_DELETED,
        deleted_at__lte=cutoff,
    )
    count = expired.count()

    for msg in expired.iterator(chunk_size=500):
        if not msg.metadata_snapshot:
            msg.metadata_snapshot = snapshot_from_message(msg)
            msg.save(update_fields=["metadata_snapshot"])

    expired.update(state=GmailMessage.STATE_DELETED)
    log.info("task_purge_expired_soft_deletes: purged %d records", count)
    return {"purged": count}


@shared_task(name="google_gmail_backup.tasks.task_renew_gmail_watch")
def task_renew_gmail_watch():
    """Renew Gmail push notification watch — expires every 7 days."""
    from decouple import config
    topic = config("GMAIL_PUBSUB_TOPIC", default="")
    if not topic:
        log.info("task_renew_gmail_watch: GMAIL_PUBSUB_TOPIC not set, skipping")
        return {"skipped": True, "reason": "GMAIL_PUBSUB_TOPIC not configured"}
    try:
        from google_media_backup.services_google import _load_creds, _save_creds
        from google.auth.transport.requests import Request
        from googleapiclient.discovery import build

        creds = _load_creds()
        if not creds:
            return {"skipped": True, "reason": "not authenticated"}
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            _save_creds(creds)
        svc = build("gmail", "v1", credentials=creds)
        result = svc.users().watch(
            userId="me",
            body={"topicName": topic, "labelIds": ["INBOX"], "labelFilterBehavior": "INCLUDE"},
        ).execute()
        log.info("task_renew_gmail_watch: renewed, historyId=%s", result.get("historyId"))
        return {"renewed": True, "historyId": result.get("historyId")}
    except Exception as exc:
        log.error("task_renew_gmail_watch failed: %s", exc)
        return {"error": str(exc)}
