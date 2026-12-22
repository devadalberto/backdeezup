"""What happened to mail in Gmail: moved to the trash or spam, taken out again, deleted for good.

Gmail reports changes without a time, so an event carries the time backdeezup noticed it, which is
at most one sync interval later. Only reads Gmail, and never removes a saved copy.
"""
import logging

from django.db import transaction
from django.db.models import TextField
from django.db.models.functions import Cast
from django.utils import timezone

from . import services_gmail
from .models import GmailEvent, GmailMessage, GmailSyncState
from .schemas import snapshot_from_message

log = logging.getLogger(__name__)
Kind, Source, State = GmailEvent.Kind, GmailEvent.Source, GmailMessage.State
GONE = (State.TRASHED, State.SOFT_DELETED, State.DELETED)
OPPOSITE = {Kind.TRASHED: Kind.RESTORED, Kind.RESTORED: Kind.TRASHED, Kind.SPAM: Kind.NOT_SPAM, Kind.NOT_SPAM: Kind.SPAM}


# ── The log ──────────────────────────────────────────────────────────────────

def record(message, kind, history_id: str = "", late: bool = False) -> None:
    """Log something seen in Gmail, once.

    With a history_id it comes from Gmail's change history. If backdeezup did it or noticed it
    first, the event is already here and only gets confirmed. Without one, it is the state a message
    was found in, which is news only if the last event says otherwise.
    """
    events = GmailEvent.objects.filter(message=message)
    if kind == Kind.DELETED and not (message.subject or message.from_address or message.raw_path) \
            and not events.exists():
        return  # came and went between two syncs (draft versions do), so there is nothing to tell
    if not history_id:
        last = events.order_by("-pk").first()
        if not last or last.kind != kind:
            GmailEvent.objects.create(message=message, kind=kind, late=late)
        return
    if events.filter(kind=kind, history_id=history_id).exists():
        return  # the same change again, after an interrupted sync
    waiting = events.filter(confirmed=False)
    event = waiting.filter(kind=kind).order_by("pk").first()
    if event:
        waiting = waiting.filter(pk__lt=event.pk)
    else:
        # Something backdeezup did later may already be here. Only the opposite change is outdated.
        event = GmailEvent(message=message, kind=kind)
        waiting = waiting.filter(kind=OPPOSITE.get(kind))
    waiting.update(confirmed=True)
    event.history_id, event.confirmed = history_id, True
    event.save()


def last_seen_in_spam(message) -> bool:
    last = GmailEvent.objects.filter(message=message, kind__in=[Kind.SPAM, Kind.NOT_SPAM]).order_by("-pk").first()
    return bool(last) and last.kind == Kind.SPAM


def record_ours(kind, gmail_ids) -> None:
    """Log a change backdeezup just made. Never raises: the change in Gmail has already happened."""
    try:
        with transaction.atomic():
            GmailEvent.objects.bulk_create([
                GmailEvent(message=m, kind=kind, source=Source.BACKDEEZUP)
                for m in GmailMessage.objects.filter(gmail_id__in=list(gmail_ids)).only("pk")])
    except Exception:
        log.exception("Could not log %s for %d messages", kind, len(gmail_ids))


def find(kind="", source="", after=None, before=None):
    events = GmailEvent.objects.select_related("message").order_by("-at", "-pk")
    if kind:
        events = events.filter(kind=kind)
    if source:
        events = events.filter(source=source)
    if after:
        events = events.filter(at__date__gte=after)
    if before:
        events = events.filter(at__date__lt=before)
    return events


# ── While downloading ────────────────────────────────────────────────────────

def log_if_spam(message, meta: dict) -> bool:
    """Spam can carry harmful files, so only its details are kept. True if this message is spam.

    Spam thrown in the trash is still spam.
    """
    found = meta.get("labelIds", [])
    if "SPAM" not in found and not ("TRASH" in found and last_seen_in_spam(message)):
        return False
    headers = services_gmail.extract_headers(meta)
    message.thread_id = meta.get("threadId", "")
    message.subject, message.from_address = headers["subject"], headers["from"]
    message.rfc_message_id = headers["message_id"]
    message.date = services_gmail.parse_date(headers["date"])
    message.labels, message.snippet = meta["labelIds"], ""
    message.state, message.error = State.SPAM, ""
    message.save(update_fields=["thread_id", "subject", "from_address", "rfc_message_id", "date",
                                "labels", "snippet", "state", "error"])
    if "SPAM" in found:
        record(message, Kind.SPAM)
    return True


def mark_if_trashed(message) -> None:
    """A message found in the trash is saved, but not as live mail. The caller saves the message."""
    if "TRASH" in message.labels:
        message.metadata_snapshot = snapshot_from_message(message)
        message.state, message.deleted_at, message.deletion_source = State.SOFT_DELETED, timezone.now(), "gmail_user"
        record(message, Kind.TRASHED)


# ── While syncing ────────────────────────────────────────────────────────────

def check_trash_and_spam(account_email: str) -> int:
    """Make what is recorded about the trash and spam match Gmail. Returns how many messages differed.

    Gmail leaves both out of a normal listing, and doesn't say whether its change history covers
    mail that lands there on arrival. They hold about 30 days, so listing them each time is cheap.
    """
    from .labels import _message_ids
    from .sync import _change_labels

    svc = services_gmail.gmail_service()
    if not svc:
        return 0
    late = GmailSyncState.objects.filter(email=account_email, removals_checked_at=None).exists()
    found = 0
    for label, kind in (("TRASH", Kind.TRASHED), ("SPAM", Kind.SPAM)):
        ids = list(_message_ids(svc, labelIds=[label], includeSpamTrash=True))
        for start in range(0, len(ids), 500):
            page = ids[start:start + 500]
            known = dict(GmailMessage.objects.filter(gmail_id__in=page).values_list("gmail_id", "labels"))
            logged = set(GmailEvent.objects.filter(message__gmail_id__in=page, kind=kind)
                         .values_list("message__gmail_id", flat=True))
            for gmail_id in page:
                if gmail_id in logged and label in known[gmail_id]:
                    continue
                if gmail_id in known:
                    _change_labels(gmail_id, {label}, set(), late=late)
                else:
                    with transaction.atomic():
                        record(GmailMessage.objects.create(
                            gmail_id=gmail_id, account_email=account_email, labels=[label]), kind, late=late)
                found += 1

        # And the other way round: recorded as being there, but not there any more.
        there = GmailMessage.objects.filter(account_email=account_email).exclude(state=State.DELETED) \
            .exclude(state=State.SPAM, deleted_at__isnull=False) \
            .annotate(label_text=Cast("labels", TextField())).filter(label_text__contains=f'"{label}"')
        for gmail_id in sorted(set(there.values_list("gmail_id", flat=True)).difference(ids)):
            found += _follow(svc, gmail_id, late)
    return found


def _follow(svc, gmail_id: str, late: bool) -> bool:
    """Ask Gmail where one message is now, and record it if that is news."""
    from .labels import RETRIES
    from .sync import _change_labels, _mark_deleted

    try:
        live = svc.users().messages().get(userId="me", id=gmail_id, format="minimal").execute(num_retries=RETRIES)
    except services_gmail.HttpError as exc:
        if exc.resp.status != 404:
            raise
        return _mark_deleted(gmail_id, late=late)
    now = set(live.get("labelIds", []))
    message = GmailMessage.objects.get(gmail_id=gmail_id)
    remove = {"TRASH", "SPAM"} & set(message.labels) - now
    if message.state in GONE and "TRASH" not in now:
        remove.add("TRASH")
    add = now - set(message.labels)
    if add or remove:
        _change_labels(gmail_id, add, remove, late=late)
    return bool(add or remove)


def catch_up_if_needed(account_email: str) -> int:
    """Compare all saved mail with Gmail: what disappeared, and what came back, without being noticed.

    Due once after upgrading, and again whenever Gmail's change history had expired. Returns how
    many messages are gone.
    """
    from .labels import _message_ids

    state = GmailSyncState.objects.filter(email=account_email, removals_checked_at=None).first()
    svc = state and services_gmail.gmail_service()
    if not svc:
        return 0
    messages = GmailMessage.objects.filter(account_email=account_email)
    deleted = messages.filter(state=State.DELETED).count()
    known = set(messages.exclude(state__in=[State.DISCOVERED, State.DELETED]).exclude(
        state=State.SPAM, deleted_at__isnull=False).values_list("gmail_id", flat=True))
    not_live = set(messages.filter(state__in=GONE).values_list("gmail_id", flat=True))
    in_gmail = set(_message_ids(svc, includeSpamTrash=True))
    # A listing can miss a message that moves meanwhile, so ask about each one.
    for gmail_id in sorted((known - in_gmail) | not_live.intersection(_message_ids(svc))):
        _follow(svc, gmail_id, late=True)
    state.removals_checked_at = timezone.now()
    state.save(update_fields=["removals_checked_at", "updated_at"])
    return max(0, messages.filter(state=State.DELETED).count() - deleted)
