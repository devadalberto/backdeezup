"""Put a saved message back into Gmail, as it was. Refused while CLEANUP_PAUSED is on, except by space.py."""
import base64
import hashlib
import io
import logging
import re
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseUpload

from google_media_backup.services_google import ensure_not_paused

from . import reader, removals, services_gmail
from .labels import RETRIES, SYSTEM_NAMES
from .models import GmailLabel, GmailMessage
from .schemas import snapshot_from_message

log = logging.getLogger(__name__)

NOT_RESTORED = {"TRASH", "SPAM", "DRAFT", "CHAT"}  # Gmail sets these itself, or they'd hide the mail again
RESUMABLE_BYTES = 5 * 1024 * 1024
SEARCHABLE_AFTER = timedelta(minutes=10)  # time for Gmail's search to find a new upload


def original_labels(message) -> list[str]:
    """The labels from just before the message was removed, when that was recorded."""
    snapshot = message.metadata_snapshot or {}
    found = snapshot["labels"] if "labels" in snapshot else message.labels
    return [i for i in found or [] if i not in NOT_RESTORED]


def _get(svc, gmail_id, format="minimal"):
    try:
        return svc.users().messages().get(userId="me", id=gmail_id, format=format).execute(num_retries=RETRIES)
    except HttpError as exc:
        if exc.resp.status == 404:
            return None
        raise


def _lines(raw):
    return raw.replace(b"\r\n", b"\n").strip()


def _find_copy(svc, message_id, raw):
    """(the same file under another Gmail id, whether the same text is there with other headers).

    A Message-ID alone proves nothing: some senders reuse them, and a mailing list sends your own
    mail back with changes.
    """
    hits = svc.users().messages().list(
        userId="me", q=f"rfc822msgid:{message_id}", includeSpamTrash=True).execute(num_retries=RETRIES)
    ours, copies, similar = _lines(raw), [], False
    for hit in hits.get("messages", []):
        live = _get(svc, hit["id"], "raw")
        if not live:
            continue
        theirs = _lines(base64.urlsafe_b64decode(live["raw"] + "=="))
        if theirs == ours:
            copies.append(live)
        elif theirs.partition(b"\n\n")[2] == ours.partition(b"\n\n")[2]:
            similar = True
    return min(copies, key=lambda m: "TRASH" in m.get("labelIds", []), default=None), similar


def _label_ids(svc, message) -> tuple[list[str], list[str]]:
    """(label ids to use now, ids that can't be put back). Recreates labels deleted since."""
    wanted = original_labels(message)
    if not wanted:
        return [], []
    live = svc.users().labels().list(userId="me").execute(num_retries=RETRIES).get("labels", [])
    ids, by_name = {x["id"] for x in live}, {x["name"].lower(): x["id"] for x in live}
    saved = {x.label_id: x for x in GmailLabel.objects.filter(account_email=message.account_email)}
    use, unknown = [], []
    for label_id in wanted:
        row = saved.get(label_id)
        if label_id in ids or label_id in SYSTEM_NAMES:
            use.append(label_id)
        elif row is None:
            unknown.append(label_id)
        else:
            parts = row.name.split("/")
            for depth in range(1, len(parts) + 1):  # Gmail nests a label only when its parent exists
                name = "/".join(parts[:depth])
                if name.lower() not in by_name:
                    by_name[name.lower()] = svc.users().labels().create(userId="me", body={"name": name}).execute()["id"]
            use.append(by_name[row.name.lower()])
    return list(dict.fromkeys(use)), unknown


def _insert(svc, message, raw, label_ids):
    body = {"labelIds": label_ids}
    if message.thread_id:
        try:  # rejoin the conversation if any of it is still there
            svc.users().threads().get(userId="me", id=message.thread_id, format="minimal").execute(num_retries=RETRIES)
            body["threadId"] = message.thread_id
        except HttpError as exc:
            if exc.resp.status != 404:
                raise

    def send():
        media = MediaIoBaseUpload(io.BytesIO(raw), mimetype="message/rfc822", resumable=len(raw) > RESUMABLE_BYTES)
        # No automatic retry: a request that timed out may have worked. See _upload().
        return svc.users().messages().insert(
            userId="me", body=body, internalDateSource="dateHeader", media_body=media).execute()

    try:
        return send()
    except HttpError as exc:
        # Google documents SENT as not settable. A 400 means nothing was added, so go without it.
        if exc.resp.status != 400 or "SENT" not in label_ids:
            raise
        body["labelIds"] = [i for i in label_ids if i != "SENT"]
        return send()


def _back_in_gmail(message, live, label_ids):
    """Point the saved message at the one now in Gmail, so sync doesn't save it a second time."""
    with transaction.atomic():
        if live["id"] != message.gmail_id:
            GmailMessage.objects.filter(gmail_id=live["id"], raw_path="").delete()  # sync noticed it first
            log.info("Message %s is back in Gmail as %s", message.gmail_id, live["id"])
        message.gmail_id = live["id"]
        message.thread_id = live.get("threadId") or message.thread_id
        message.labels = label_ids
        message.state = GmailMessage.STATE_VERIFIED
        message.deleted_at, message.deletion_source, message.metadata_snapshot, message.error = None, "", {}, ""
        message.save(update_fields=["gmail_id", "thread_id", "labels", "state", "deleted_at", "deletion_source",
                                    "metadata_snapshot", "error"])


def restore_to_gmail(message, by_owner=False) -> tuple[bool, str]:
    """Returns (whether the message is in Gmail now, what happened).

    Still in Gmail: left alone. In the trash: taken out, with its labels. Gone: uploaded again
    with its original date and labels. `by_owner`: undoing a run of the Free up space page, which has
    its own switch and has checked it.
    """
    if not by_owner:
        ensure_not_paused()
    try:
        with open(message.raw_path, "rb") as f:
            raw = f.read()
    except OSError:
        return False, "There is no saved file for this message"
    if message.sha256 and hashlib.sha256(raw).hexdigest() != message.sha256:
        return False, "The saved file has changed since it was downloaded, so it was not uploaded"
    svc = services_gmail.gmail_service()
    if not svc:
        return False, "Not signed in to Gmail"
    try:
        return _restore(svc, message, raw)
    except Exception as exc:
        log.warning("Could not restore %s: %s", message.gmail_id, exc)
        return False, str(exc)


def _restore(svc, message, raw):
    signed_in = svc.users().getProfile(userId="me").execute(num_retries=RETRIES)["emailAddress"]
    if message.account_email and message.account_email.lower() != signed_in.lower():
        return False, f"This message is from {message.account_email}, but the app is signed in as {signed_in}"

    message_id = reader.header(reader.email.message_from_bytes(raw), "Message-ID").strip("<> ")
    searchable = bool(re.fullmatch(r"[^\s<>\"(){}]+", message_id))
    live = _get(svc, message.gmail_id)
    if not live and searchable:
        live, similar = _find_copy(svc, message_id, raw)
        if similar and not live:
            return False, "Gmail already has this message with other delivery details, so it was not uploaded"
    if live and live["id"] != message.gmail_id and \
            GmailMessage.objects.filter(gmail_id=live["id"]).exclude(raw_path="").exists():
        return False, "Gmail already has another copy of this message, which is saved separately"

    have = live.get("labelIds", []) if live else []
    if live and "TRASH" not in have:
        _back_in_gmail(message, live, have)
        return True, "Already in Gmail, left as it is"

    if not live and (problem := _unclear_upload(message, searchable)):
        return False, problem
    label_ids, unknown = _label_ids(svc, message)
    note = f"; {len(unknown)} label(s) could not be put back" if unknown else ""
    if live:
        # One request, so it can't stop halfway with the labels lost.
        now = svc.users().messages().modify(userId="me", id=live["id"], body={
            "addLabelIds": [i for i in label_ids if i not in have and i != "SENT"],
            "removeLabelIds": ["TRASH"] + (["INBOX"] if "INBOX" in have and "INBOX" not in label_ids else []),
        }).execute()
        if "TRASH" in now.get("labelIds", []):
            return False, "Gmail left it in the trash"
        _back_in_gmail(message, live, now.get("labelIds", label_ids))
        removals.record_ours("RESTORED", [live["id"]])
        return True, "Taken out of the trash" + note

    new = _upload(svc, message, raw, label_ids)
    _back_in_gmail(message, new, new.get("labelIds", label_ids))
    removals.record_ours("RESTORED", [new["id"]])
    return True, "Uploaded again" + note


def _unclear_upload(message, searchable):
    """Why not to upload now, when an earlier upload ended without an answer from Gmail."""
    started = parse_datetime((message.metadata_snapshot or {}).get("upload_started", ""))
    if not started:
        return ""
    if not searchable:
        return "An earlier upload may have worked, and this message has no ID to search for. Look for it in Gmail"
    if timezone.now() - started < SEARCHABLE_AFTER:
        return "An earlier upload may have worked. Try again in 10 minutes, when Gmail's search is up to date"
    return ""


def _upload(svc, message, raw, label_ids):
    before = message.metadata_snapshot or snapshot_from_message(message)
    before.pop("upload_started", None)
    message.metadata_snapshot = {**before, "upload_started": timezone.now().isoformat()}
    message.save(update_fields=["metadata_snapshot"])
    try:
        return _insert(svc, message, raw, label_ids)
    except HttpError as exc:
        if exc.resp.status < 500:  # refused, so nothing was added
            message.metadata_snapshot = before
            message.save(update_fields=["metadata_snapshot"])
        raise
