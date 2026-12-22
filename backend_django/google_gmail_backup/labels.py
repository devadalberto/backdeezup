"""Gmail labels: their names, and which saved messages carry them. Only reads Gmail.

Messages store label ids, which never change, so a rename needs no work on the messages. A label
deleted in Gmail keeps its row and stays on the messages that had it: losing one by accident is
what a backup is for.
"""
from collections import defaultdict

from django.db import transaction
from django.utils import timezone

from . import services_gmail
from .models import GmailLabel, GmailMessage, GmailSyncState

RETRIES = 5  # the Google client waits longer each time on rate limits and server errors
SYSTEM_NAMES = {
    "INBOX": "Inbox", "SENT": "Sent", "STARRED": "Starred", "IMPORTANT": "Important", "UNREAD": "Unread",
    "DRAFT": "Drafts", "SPAM": "Spam", "TRASH": "Trash", "CHAT": "Chats",
    "CATEGORY_PERSONAL": "Personal", "CATEGORY_UPDATES": "Updates", "CATEGORY_PROMOTIONS": "Promotions",
    "CATEGORY_SOCIAL": "Social", "CATEGORY_FORUMS": "Forums",
}


# ── Names ────────────────────────────────────────────────────────────────────

def refresh_labels(account_email: str) -> set[str] | None:
    """Save the current label names. Returns the ids that exist in Gmail, or None if not signed in."""
    svc = services_gmail.gmail_service()
    if not svc:
        return None
    found = svc.users().labels().list(userId="me").execute(num_retries=RETRIES).get("labels", [])
    known = {row.label_id: row for row in GmailLabel.objects.filter(account_email=account_email)}
    for label in found:
        row = known.pop(label["id"], None) or GmailLabel(account_email=account_email, label_id=label["id"])
        values = (label["name"], label.get("type") == "user", None)
        if row.pk is None or (row.name, row.is_user, row.deleted_at) != values:
            row.name, row.is_user, row.deleted_at = values
            row.save()
    GmailLabel.objects.filter(pk__in=[row.pk for row in known.values()], deleted_at=None) \
        .update(deleted_at=timezone.now())
    return {label["id"] for label in found}


def names() -> dict[str, str]:
    """label id -> the name to show."""
    return {
        **{row.label_id: row.name + (" (deleted in Gmail)" if row.deleted_at else "")
           for row in GmailLabel.objects.filter(is_user=True)},
        **SYSTEM_NAMES,
    }


def matching_ids(label: str) -> list[str]:
    """Ids for a label given by id or name, together with the labels nested under it."""
    wanted = label.strip().lower()
    rows = list(GmailLabel.objects.filter(is_user=True))
    by_id = next((row.name.lower() for row in rows if row.label_id == label), wanted)
    ids = [row.label_id for row in rows if row.name.lower() == by_id or row.name.lower().startswith(by_id + "/")]
    return ids or [i for i, name in SYSTEM_NAMES.items() if wanted in (i.lower(), name.lower())]


# ── Which messages carry them ────────────────────────────────────────────────

def change(current: list[str], add=(), remove=()) -> list[str]:
    return [i for i in current if i not in remove or i in add] + [i for i in add if i not in current]


def _message_ids(svc, **params):
    params = {"userId": "me", "maxResults": 500, "fields": "messages(id),nextPageToken", **params}
    while True:
        page = svc.users().messages().list(**params).execute(num_retries=RETRIES)
        yield from (m["id"] for m in page.get("messages", []))
        if not page.get("nextPageToken"):
            return
        params["pageToken"] = page["nextPageToken"]


def catch_up(account_email: str) -> dict:
    """Compare the labels of every saved message with Gmail, and correct those that differ.

    Lists the messages of each label, which takes a few hundred requests where asking per message
    would take one each. Mail in the trash or spam, or gone from Gmail, keeps the labels it has.
    Nothing is written until all lists are complete. A change made meanwhile is still in the change
    history, so the next sync applies it.
    """
    svc = services_gmail.gmail_service()
    live = refresh_labels(account_email)
    if live is None:
        raise RuntimeError("Not signed in to Gmail")
    before = set(_message_ids(svc))
    carried = defaultdict(list)
    for label_id in sorted(live - {"TRASH", "SPAM"}):
        for gmail_id in _message_ids(svc, labelIds=[label_id]):
            carried[gmail_id].append(label_id)
    # Mail moved to or from the trash meanwhile is missing from some of the lists: leave it alone.
    in_gmail = before.intersection(_message_ids(svc))

    changed = 0
    # Mail not downloaded yet gets its labels with the download.
    saved = GmailMessage.objects.filter(account_email=account_email).exclude(state=GmailMessage.State.DISCOVERED)
    pks = list(saved.order_by("pk").values_list("pk", flat=True))
    for start in range(0, len(pks), 1000):
        with transaction.atomic():
            rows = []
            for m in saved.select_for_update().filter(pk__in=pks[start:start + 1000]).only("gmail_id", "labels"):
                if m.gmail_id not in in_gmail:
                    continue
                kept = [i for i in m.labels if i not in live]  # deleted in Gmail
                new = carried.get(m.gmail_id, []) + kept
                if set(new) != set(m.labels):
                    m.labels = new
                    rows.append(m)
            GmailMessage.objects.bulk_update(rows, ["labels"], batch_size=200)
            changed += len(rows)
    GmailSyncState.objects.filter(email=account_email).update(labels_synced_at=timezone.now())
    return {"checked": len(in_gmail), "changed": changed, "labels": len(live)}


def catch_up_if_needed(account_email: str) -> dict | None:
    if GmailSyncState.objects.filter(email=account_email, labels_synced_at=None).exists():
        return catch_up(account_email)
    return None
