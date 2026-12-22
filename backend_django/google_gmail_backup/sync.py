"""Find every message in Gmail that is not saved yet.

Gmail's change history is the quick way to spot new mail, but it only goes back about a week.
Listing the whole mailbox is the slow way that cannot miss anything still in it. Only reads Gmail.
"""
from django.utils import timezone

from . import services_gmail
from .models import GmailMessage, GmailSyncState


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
        fields.append("last_history_id")
    state.last_full_sync_at = timezone.now()
    state.total_messages = GmailMessage.objects.filter(account_email=account_email).count()
    state.save(update_fields=fields)
    return {**result, "total": state.total_messages}
