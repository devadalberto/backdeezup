"""Keep up with Gmail: find messages not saved yet, and follow deletions and label changes.

Gmail's change history is the quick way to spot new mail, but it only goes back about a week.
Listing the whole mailbox is the slow way that cannot miss anything still in it. Only reads Gmail.
"""
from django.db import transaction
from django.utils import timezone

from . import services_gmail
from .labels import change, refresh_labels
from .models import GmailMessage, GmailSyncState
from .schemas import snapshot_from_message

State = GmailMessage.State
STILL_THERE = (State.VERIFIED, State.DOWNLOADED)  # saved, and in Gmail as far as we know


def current_history_id() -> str:
    profile = services_gmail.gmail_service().users().getProfile(userId="me").execute()
    return str(profile.get("historyId") or "")


def discover(account_email: str, q: str = "", max_pages: int | None = None, page_size: int = 500) -> dict:
    """List the mailbox and record the messages not known yet.

    The change-history position is read before listing starts, so mail that arrives meanwhile is
    picked up by the next incremental sync. It is only trustworthy when the whole mailbox was
    listed, so "history_id" is empty after a filtered or cut-short listing.
    """
    history_id = "" if q else current_history_id()
    discovered = pages = 0
    page_token = None
    while max_pages is None or pages < max_pages:
        found, page_token = services_gmail.list_message_ids(
            page_token=page_token, q_filter=q, max_results=min(page_size, 500))
        page_ids = [m["id"] for m in found]
        existing = set(GmailMessage.objects.filter(gmail_id__in=page_ids).values_list("gmail_id", flat=True))
        new_ids = [mid for mid in page_ids if mid not in existing]
        GmailMessage.objects.bulk_create([
            GmailMessage(gmail_id=mid, account_email=account_email, state=GmailMessage.STATE_DISCOVERED)
            for mid in new_ids
        ], ignore_conflicts=True)
        discovered += len(new_ids)
        pages += 1
        if not page_token:
            break
    complete = pages > 0 and not page_token
    return {"discovered": discovered, "pages": pages, "history_id": history_id if complete else ""}


def full_sync(account_email: str, replace_cursor: bool = False, **options) -> dict:
    """discover(), then save the result on the account.

    An existing change-history position is kept unless replace_cursor is set: it may still be
    behind deletions and label changes that a listing cannot show.
    """
    result = discover(account_email, **options)
    state, _ = GmailSyncState.objects.get_or_create(email=account_email)
    fields = ["last_full_sync_at", "total_messages", "updated_at"]
    if result["history_id"] and (replace_cursor or not state.last_history_id):
        state.last_history_id = result["history_id"]
        state.labels_synced_at = None  # label changes from before this position were not seen
        fields += ["last_history_id", "labels_synced_at"]
    state.last_full_sync_at = timezone.now()
    state.total_messages = GmailMessage.objects.filter(account_email=account_email).count()
    state.save(update_fields=fields)
    return {**result, "total": state.total_messages}


# ── Change history ───────────────────────────────────────────────────────────

def incremental_sync(state: GmailSyncState) -> dict:
    """Apply everything that changed in Gmail since the stored position.

    Raises HttpError 404 when Gmail no longer has the history; use full_sync() then.
    """
    live_labels = refresh_labels(state.email)
    records, new_history_id = services_gmail.list_history(
        state.last_history_id, history_types=["messageAdded", "messageDeleted", "labelAdded", "labelRemoved"])
    counts = {"added": 0, "deleted": 0, "soft_deleted": 0, "restored": 0, "relabeled": 0}
    for record in records:
        for item in record.get("messagesAdded", []):
            _, created = GmailMessage.objects.get_or_create(
                gmail_id=item["message"]["id"],
                defaults={"account_email": state.email, "state": State.DISCOVERED})
            counts["added"] += created
        for gmail_id, (add, remove) in _label_changes(record, live_labels).items():
            for name in _change_labels(gmail_id, add, remove):
                counts[name] += 1
        for item in record.get("messagesDeleted", []):
            counts["deleted"] += _mark_deleted(item["message"]["id"])

    state.last_history_id = new_history_id or state.last_history_id
    state.last_incremental_at = timezone.now()
    state.total_messages = GmailMessage.objects.filter(account_email=state.email).count()
    state.save(update_fields=["last_history_id", "last_incremental_at", "total_messages", "updated_at"])
    return counts


def _label_changes(record: dict, live_labels: set | None) -> dict[str, tuple[set, set]]:
    """gmail_id -> (added, removed). Leaves out removals caused by deleting the label itself."""
    changes = {}
    for key, index in (("labelsAdded", 0), ("labelsRemoved", 1)):
        for item in record.get(key, []):
            ids = set(item.get("labelIds", []))
            if index and live_labels is not None:
                ids = {i for i in ids if i in live_labels or not i.startswith("Label_")}
            changes.setdefault(item["message"]["id"], (set(), set()))[index].update(ids)
    return changes


def _change_labels(gmail_id: str, add: set, remove: set) -> list[str]:
    with transaction.atomic():
        msg = GmailMessage.objects.select_for_update().filter(gmail_id=gmail_id).first()
        if not msg:
            return []
        done = []
        if "TRASH" in add and msg.state != State.DELETED:
            # Taken before the change, so a restore knows the original labels. Anything recorded while
            # the message was still in Gmail is out of date, and one not downloaded has no labels yet.
            if msg.state in STILL_THERE or not (msg.metadata_snapshot or msg.state == State.DISCOVERED):
                msg.metadata_snapshot = snapshot_from_message(msg)
            if msg.state in STILL_THERE:
                msg.state, msg.deleted_at, msg.deletion_source = State.SOFT_DELETED, timezone.now(), "gmail_user"
                done.append("soft_deleted")
        elif "TRASH" in remove and msg.state in (State.SOFT_DELETED, State.TRASHED):
            msg.state, msg.deleted_at, msg.deletion_source, msg.metadata_snapshot = State.VERIFIED, None, "", {}
            done.append("restored")
        labels = change(msg.labels, sorted(add), remove)
        if labels != msg.labels:
            msg.labels = labels
            done.append("relabeled")
        msg.save(update_fields=["labels", "state", "deleted_at", "deletion_source", "metadata_snapshot"])
        return done


def _mark_deleted(gmail_id: str) -> bool:
    msg = GmailMessage.objects.filter(gmail_id=gmail_id).exclude(state=State.DELETED).first()
    if not msg:
        return False
    if msg.state in STILL_THERE or not msg.metadata_snapshot:
        msg.metadata_snapshot = snapshot_from_message(msg)
    msg.state = State.DELETED
    msg.deleted_at = msg.deleted_at or timezone.now()
    msg.deletion_source = msg.deletion_source or "gmail_sync"
    msg.save(update_fields=["state", "deleted_at", "deletion_source", "metadata_snapshot"])
    return True
