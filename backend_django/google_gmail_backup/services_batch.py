"""Small, reviewed trash batches.

A batch is a fixed list of at most MAX_BATCH message ids, stored as a dry-run
CleanupAuditLog row. A person reads the list, then trashes exactly that list. Every
message is checked again right before it is trashed; one that no longer passes is left alone.
"""
import email.utils
import hashlib
import logging
import os
import re

from django.conf import settings
from django.utils import timezone
from googleapiclient.errors import HttpError

from google_media_backup.services_google import ensure_not_paused

from . import reader
from .models import CleanupAuditLog, CleanupRule, GmailMessage, ProtectedSender
from .schemas import snapshot_from_message
from .services_gmail import extract_headers, get_message_metadata, list_message_ids, trash_message
from .services_rules import undo_audit_log

log = logging.getLogger(__name__)

MAX_BATCH = 100  # also the number of ids one audit row is documented to hold
BATCH_PREFIX = "Reviewed batch: "
SENDER_PREFIX = "everything from "  # a batch of all mail from one domain, see prepare_batch
ELIGIBLE_STATES = (GmailMessage.STATE_DOWNLOADED, GmailMessage.STATE_VERIFIED)
KEEP_LABELS = {"STARRED", "IMPORTANT", "SENT", "DRAFT", "CHAT", "TRASH", "SPAM"}
# Labels Gmail sets by itself. Anything else was put there by the owner (or a filter they made).
GMAIL_LABELS = {"INBOX", "UNREAD"}


class BatchError(RuntimeError):
    """The batch can't be prepared or run as asked."""


def _address(value: str) -> str:
    return email.utils.parseaddr(value or "")[1].strip().lower()


def _sha256(path: str) -> str | None:
    try:
        with open(path, "rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()
    except OSError:
        return None


def _live(gmail_id: str) -> dict | None:
    """Gmail's current metadata, or None when the message is gone."""
    try:
        return get_message_metadata(gmail_id)
    except HttpError as exc:
        if exc.resp.status == 404:
            return None
        raise


def _second_path(raw_path: str, second_copy: str) -> str:
    return os.path.join(second_copy, os.path.relpath(raw_path, os.path.realpath(settings.MEDIA_ROOT)))


def skip_reason(msg: GmailMessage, second_copy: str, protected: set, live: dict | None, domain: str = "") -> str:
    """Why this message must be left alone, or "" when it may be trashed.

    `live` is Gmail's current metadata for the message; the stored labels can be out of date.
    With `domain`, the owner asked for everything from that sender, so mail marked important or
    labelled goes too, but only when the real sender address is in that domain.
    """
    if msg.state not in ELIGIBLE_STATES:
        return f"state is {msg.state}"
    if not live:
        return "Gmail did not return it"
    labels = set(live.get("labelIds", []))
    kept = labels & (KEEP_LABELS - {"IMPORTANT"} if domain else KEEP_LABELS)
    if kept:
        return "labelled " + ", ".join(sorted(kept)).lower()
    if any(x.endswith("_STAR") for x in labels):
        return "labelled starred"
    if not domain and any(not x.startswith("CATEGORY_") and x not in GMAIL_LABELS for x in labels):
        return "has a label of yours"
    sender = _address(extract_headers(live)["from"])
    if not sender or sender != _address(msg.from_address):
        return "sender is unknown"
    host = sender.rpartition("@")[2]
    if domain and host != domain and not host.endswith("." + domain):
        return f"not sent from {domain}"
    if sender == msg.account_email.lower():
        return "sent by you"
    if sender in protected:
        return "protected sender"
    if msg.has_attachments or msg.attachments.exists():
        return "has an attachment"

    path = reader.safe_eml_path(msg.raw_path)
    if not path or not msg.sha256 or _sha256(path) != msg.sha256:
        return "saved copy is missing or changed"
    if _sha256(_second_path(path, second_copy)) != msg.sha256:
        return "second copy is missing or different"
    try:
        if reader.attachments(reader.load(path)):
            return "has an attachment"
    except Exception:
        return "saved copy can't be read"
    return ""


def _protected() -> set:
    return {e.strip().lower() for e in ProtectedSender.objects.values_list("email", flat=True)}


def _check_second_copy(second_copy: str) -> None:
    if not second_copy or not os.path.isdir(second_copy):
        raise BatchError(f"Second copy folder not found: {second_copy or '(not given)'}")
    if os.path.realpath(second_copy) == os.path.realpath(settings.MEDIA_ROOT):
        raise BatchError("The second copy must be a different folder from the first.")


def prepare_batch(query: str, second_copy: str, limit: int = MAX_BATCH, actor_label: str = "batch", domain: str = ""):
    """Pick the oldest messages matching a Gmail search that pass every check.

    Returns (audit row holding the list, messages, {reason: skipped count}). Reads Gmail only.
    """
    if not 1 <= limit <= MAX_BATCH:
        raise BatchError(f"A batch holds 1 to {MAX_BATCH} emails.")
    domain = domain.strip().lower()
    if domain:
        if query or not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", domain):
            raise BatchError("Give either a search or one sender domain, such as example.com.")
        query = f"from:{domain}"
    if not query.strip():
        raise BatchError("A Gmail search is required.")
    _check_second_copy(second_copy)

    ids, token = [], None
    while True:
        page, token = list_message_ids(page_token=token, q_filter=query)
        ids += [m["id"] for m in page]
        if not token:
            break

    protected, picked, skipped = _protected(), [], {}
    rows = GmailMessage.objects.filter(gmail_id__in=ids, state__in=ELIGIBLE_STATES, date__isnull=False)
    for msg in rows.order_by("date", "gmail_id").iterator():
        reason = skip_reason(msg, second_copy, protected, _live(msg.gmail_id), domain)
        if reason:
            skipped[reason] = skipped.get(reason, 0) + 1
            continue
        picked.append(msg)
        if len(picked) == limit:
            break
    if not picked:
        raise BatchError(f"Nothing matching that search passed the checks. Skipped: {skipped or 'none'}")

    audit = CleanupAuditLog.objects.create(
        rule=None, rule_name=(BATCH_PREFIX + (SENDER_PREFIX + domain if domain else query))[:200], action=CleanupRule.ACTION_TRASH,
        dry_run=True, actor_label=actor_label, status="DRY_RUN", affected_count=len(picked),
        affected_gmail_ids=[m.gmail_id for m in picked],
        sample_subjects=[m.subject[:80] for m in picked[:10]], finished_at=timezone.now(),
    )
    return audit, picked, skipped


def get_batch(batch_id: int) -> CleanupAuditLog:
    audit = CleanupAuditLog.objects.filter(
        id=batch_id, dry_run=True, rule__isnull=True, rule_name__startswith=BATCH_PREFIX,
    ).first()
    if not audit:
        raise BatchError(f"No prepared batch {batch_id}.")
    return audit


def batch_messages(audit: CleanupAuditLog) -> list:
    return list(GmailMessage.objects.filter(gmail_id__in=audit.affected_gmail_ids).order_by("date", "gmail_id"))


def trash_batch(batch_id: int, confirm_count: int, second_copy: str, actor_label: str = "batch"):
    """Move the reviewed list to Gmail's trash. Returns (run row, {gmail_id: why it was left alone})."""
    ensure_not_paused()
    batch = get_batch(batch_id)
    messages = batch_messages(batch)
    if len(messages) > MAX_BATCH:
        raise BatchError(f"Batch {batch_id} is over the limit of {MAX_BATCH}.")
    if confirm_count != batch.affected_count:
        raise BatchError(f"Batch {batch_id} has {batch.affected_count} emails, not {confirm_count}. Nothing was changed.")
    _check_second_copy(second_copy)

    domain = batch.rule_name.removeprefix(BATCH_PREFIX + SENDER_PREFIX)
    if domain == batch.rule_name:
        domain = ""
    protected, left, done = _protected(), {}, []
    run = CleanupAuditLog.objects.create(
        rule=None, rule_name=batch.rule_name, action=CleanupRule.ACTION_TRASH,
        dry_run=False, actor_label=actor_label, status="RUNNING",
    )
    try:
        for msg in messages:
            reason = skip_reason(msg, second_copy, protected, _live(msg.gmail_id), domain)
            if not reason and not trash_message(msg.gmail_id):
                reason = "Gmail refused"
            if reason:
                left[msg.gmail_id] = reason
                continue
            # Written one by one, so an interrupted run can still be undone.
            done.append(msg.gmail_id)
            run.affected_gmail_ids, run.affected_count = done, len(done)
            run.save(update_fields=["affected_gmail_ids", "affected_count"])
            msg.metadata_snapshot = msg.metadata_snapshot or snapshot_from_message(msg)
            msg.state = GmailMessage.STATE_TRASHED
            msg.deleted_at = timezone.now()
            msg.deletion_source = "reviewed_batch"
            msg.save(update_fields=["metadata_snapshot", "state", "deleted_at", "deletion_source"])
        run.status = "PARTIAL" if left else "OK"
        run.error_text = "\n".join(f"{k}: {v}" for k, v in left.items())
    except BaseException as exc:
        run.status, run.error_text = "ERROR", str(exc)
        raise
    finally:
        run.sample_subjects = [m.subject[:80] for m in messages if m.gmail_id in set(done[:10])]
        run.finished_at = timezone.now()
        run.save()
    return run, left


def undo_batch(run_id: int, actor_label: str = "batch") -> dict:
    """Take a trashed batch back out of Gmail's trash (possible for about 30 days)."""
    run = CleanupAuditLog.objects.filter(id=run_id, dry_run=False, rule_name__startswith=BATCH_PREFIX).first()
    if not run:
        raise BatchError(f"No batch run {run_id}.")
    result = undo_audit_log(run, actor_label=actor_label)
    if not result["skipped"]:
        # VERIFIED would put mail the owner wanted back within reach of the cleanup rules.
        back = set(run.affected_gmail_ids) - set(result["failed"])
        GmailMessage.objects.filter(gmail_id__in=back).update(state=GmailMessage.STATE_DOWNLOADED)
    return result
