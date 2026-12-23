"""Search saved mail: message text, headers, attachment names, and the text of PDF and Word files.

PostgreSQL uses its built-in full-text index. SQLite (tests, small trials) falls back to matching
substrings, which finds the same kind of thing more slowly. Never talks to Gmail.
"""
import logging
import re
import threading
import time
from collections import defaultdict

from django.contrib.postgres.search import SearchQuery, SearchVector
from django.db import DataError, OperationalError, connection, transaction
from django.db.models import Q, TextField, Value
from django.db.models.functions import Cast

from . import documents, reader
from .labels import SYSTEM_NAMES, matching_ids
from .models import GmailAttachment, GmailAttachmentText, GmailMessage, GmailMessageText

log = logging.getLogger(__name__)
_one_at_a_time = threading.Lock()  # downloads run 10 threads, and a large document takes a lot of memory

# English stemming also behaves for other languages: words are stored and looked up the same way.
CONFIG = "english"
MAX_BODY = 200_000  # characters; keeps the index entry under PostgreSQL's 1 MB limit
MAX_DOCUMENTS = 400_000  # characters of all documents of one message together
MAX_HEADER = 20_000
SECONDS_PER_MESSAGE = 45  # for all documents of a new message; index_mail_documents does the rest
FOLDERS = [(i, SYSTEM_NAMES[i]) for i in (
    "INBOX", "SENT", "STARRED", "IMPORTANT", "CATEGORY_PERSONAL", "CATEGORY_UPDATES", "CATEGORY_PROMOTIONS",
    "CATEGORY_SOCIAL", "SPAM")]
GONE = [GmailMessage.State.TRASHED, GmailMessage.State.DELETED, GmailMessage.State.SOFT_DELETED]


def saved():
    return GmailMessage.objects.exclude(raw_path="")


# ── Indexing ─────────────────────────────────────────────────────────────────

def storable(text: str) -> str:
    return text.replace("\x00", " ").encode("utf-8", "ignore").decode()


def extract(raw_path: str) -> tuple[str, str, str, str] | None:
    """(subject, people, attachment names, body) of a saved file, or None if it is missing."""
    path = reader.safe_eml_path(raw_path)
    if not path:
        return None
    msg = reader.load(path)
    people = " ".join(reader.header(msg, name) for name in ("From", "To", "Cc", "Bcc", "Reply-To"))
    files = " ".join(a.filename for a in reader.attachments(msg) if not a.inline)
    return (storable(reader.header(msg, "Subject"))[:MAX_HEADER], storable(people)[:MAX_HEADER],
            storable(files)[:MAX_HEADER], storable(reader.plain_text(msg))[:MAX_BODY])


def store(found: list[tuple[int, tuple[str, str, str, str]]]) -> None:
    """Save what extract() returned, together with the text of each message's documents."""
    texts = defaultdict(str)
    for pk, text in GmailAttachmentText.objects.filter(attachment__message__in=[pk for pk, _ in found]) \
            .exclude(text="").order_by("attachment_id").values_list("attachment__message_id", "text"):
        texts[pk] = f"{texts[pk]}\n{text}"[:MAX_DOCUMENTS]
    try:
        _store([(pk, parts, texts[pk]) for pk, parts in found])
    except (DataError, OperationalError):  # PostgreSQL allows 1 MB of distinct words per message
        for pk, parts in found:
            _store_shortened(pk, parts, texts[pk])


def _store_shortened(pk, parts, text) -> None:
    subject, people, files, body = parts
    while True:
        try:
            return _store([(pk, (subject, people, files, body), text)])
        except (DataError, OperationalError):
            if text:
                text = text[:len(text) // 2] if len(text) > 1000 else ""
            elif body:
                body = body[:len(body) // 2] if len(body) > 1000 else ""
            else:
                raise


@transaction.atomic
def _store(found) -> None:
    rows = []
    for pk, (subject, people, files, body), text in found:
        vector = None
        if connection.vendor == "postgresql":
            # File names are split on punctuation so "invoice" finds "invoice_2024.pdf".
            files += " " + re.sub(r"[\W_]+", " ", files)
            vector = (SearchVector(Value(subject), weight="A", config=CONFIG)
                      + SearchVector(Value(people), weight="B", config=CONFIG)
                      + SearchVector(Value(files), weight="C", config=CONFIG)
                      + SearchVector(Value(body), weight="D", config=CONFIG)
                      + SearchVector(Value(text), weight="D", config=CONFIG))
        else:
            body = "\n".join((body, subject, people, files, text))
        rows.append(GmailMessageText(message_id=pk, body=body, vector=vector))
    GmailMessageText.objects.bulk_create(
        rows, update_conflicts=True, unique_fields=["message"], update_fields=["body", "vector"])


def unread_documents():
    """PDF and Word attachments whose text was not looked at yet."""
    kind = Q(mime_type__in=documents.TYPES)
    for name in documents.NAMES:
        kind |= Q(filename__iendswith=name)
    return GmailAttachment.objects.filter(kind, text__isnull=True)


def read_documents(raw_path: str, wanted: list[tuple[int, str]], source: documents.Reader,
                   seconds: float | None = None) -> list[GmailAttachmentText]:
    """The text of these (attachment pk, part id) in one saved message, not saved yet. No database use.

    Leaves out what there was no time for, and everything once the reader can't start: those stay unread.
    """
    path = reader.safe_eml_path(raw_path)
    if not path:
        return []  # the file may come back, so this says nothing about the document
    msg, rows, started = reader.load(path), [], time.monotonic()
    for pk, part_id in wanted:
        if seconds is not None and time.monotonic() - started >= seconds:
            break
        text = error = ""
        try:
            text = storable(source.read(reader.attachment_data(msg, part_id) or b""))
            error = "" if text else GmailAttachmentText.NO_TEXT
        except documents.Unreadable as exc:
            error = str(exc)
        except OSError:
            log.exception("Could not start the document reader")
            break
        except Exception:
            log.exception("Could not read attachment %s", pk)
            error = "damaged"
        rows.append(GmailAttachmentText(attachment_id=pk, text=text, error=error))
    return rows


def index_message(message) -> bool:
    """Make a message just saved searchable. Never raises: the backup matters more."""
    try:
        wanted = list(unread_documents().filter(message=message).values_list("pk", "attachment_id"))
        if wanted:
            with _one_at_a_time, documents.Reader() as source:
                rows = read_documents(message.raw_path, wanted, source, SECONDS_PER_MESSAGE)
            GmailAttachmentText.objects.bulk_create(rows, ignore_conflicts=True)
    except Exception:
        log.exception("Could not read the documents of message %s", message.pk)
    try:
        found = extract(message.raw_path)
        if found:
            store([(message.pk, found)])
        return bool(found)
    except Exception:
        log.exception("Could not index the text of message %s", message.pk)
        return False


# ── Searching ────────────────────────────────────────────────────────────────

def _match(q: str) -> Q:
    """Messages matching q. Supports "exact phrase", -exclude and OR on PostgreSQL.

    Plain words also match inside headers and the preview, so "snag" still finds "snagajob".
    """
    words = q.split()[:20]
    postgres = connection.vendor == "postgresql"
    operators = '"' in q or any(w.startswith("-") or w.lower() == "or" for w in words)
    if postgres:
        text = Q(pk__in=GmailMessageText.objects.filter(
            vector=SearchQuery(q, search_type="websearch", config=CONFIG)).values("pk"))
        if operators:
            return text
    else:
        texts = GmailMessageText.objects.all()
        for word in words:
            texts = texts.filter(body__icontains=word.strip('"'))
        text = Q(pk__in=texts.values("pk"))
    headers = GmailMessage.objects.all()
    for word in words:
        headers = headers.filter(Q(subject__icontains=word) | Q(from_address__icontains=word)
                                 | Q(to_address__icontains=word) | Q(snippet__icontains=word))
    return text | Q(pk__in=headers.values("pk"))


def find(q="", folder="", year=None, gone=None, attached=False, sender="", recipient="", after=None, before=None):
    """Saved messages matching every filter given.

    `gone`: True, False or None for either. `folder`: a label's id or name, nested labels included.
    """
    qs = saved()
    q = q.replace("\x00", "").strip()
    if q:
        qs = qs.filter(_match(q))
    if folder:
        carried = Q(pk__in=[])
        for label_id in matching_ids(folder) or [folder]:
            carried |= Q(label_text__contains=f'"{label_id}"')
        qs = qs.annotate(label_text=Cast("labels", TextField())).filter(carried)
    if sender:
        qs = qs.filter(from_address__icontains=sender)
    if recipient:
        qs = qs.filter(to_address__icontains=recipient)
    if year:
        qs = qs.filter(date__year=year)
    if after:
        qs = qs.filter(date__date__gte=after)
    if before:
        qs = qs.filter(date__date__lt=before)
    if gone is not None:
        qs = qs.filter(state__in=GONE) if gone else qs.exclude(state__in=GONE)
    if attached:
        qs = qs.filter(has_attachments=True)
    return qs


# ── Showing why something was found ──────────────────────────────────────────

def words(q: str) -> list[str]:
    """What to look for in a text to show where it matched. Endings are cut off, because the search
    also matches other forms of a word."""
    q = re.sub(r"(^|\s)-\S+|\bOR\b|\x00", " ", q).lower()
    return [re.sub(r"(?<=\w{3})(ing|ies|ed|es|e|y|s)$", "", w) for w in re.findall(r"\w{2,}", q)][:20]


def _at(text: str, word: str):
    return re.search(r"\b" + re.escape(word), text, re.IGNORECASE)


def excerpt(text: str, wanted: list[str], width: int = 160) -> str:
    """The text around the first of these words found in it."""
    for word in wanted:
        if match := _at(text, word):
            at = match.start()
            before = text[max(0, at - width // 4):at]
            if at > width // 4:  # don't begin in the middle of a word
                before = re.sub(r"^\S*\s", "", before, count=1)
            return " ".join((before + text[at:at + width - len(before)]).split())
    return ""


def add_documents(messages, q: str):
    """Give each message `found_in`: up to three documents that contain the words searched for."""
    messages, wanted = list(messages), words(q)
    for m in messages:
        m.found_in = []
    if not wanted or not messages:
        return messages
    either = Q()
    for word in wanted:
        either |= Q(text__icontains=word)
    by_pk, found = {m.pk: m for m in messages}, defaultdict(list)
    rows = GmailAttachmentText.objects.filter(either, attachment__message__in=by_pk).order_by("attachment_id")
    for pk, name, text, recognized in rows.values_list("attachment__message_id", "attachment__filename", "text", "recognized"):
        count = sum(1 for word in wanted if _at(text, word))
        if count:
            found[pk].append((count, {"name": name, "excerpt": excerpt(text, wanted), "recognized": recognized}))
    for pk, documents_found in found.items():
        best = max(count for count, _ in documents_found)
        by_pk[pk].found_in = [d for count, d in documents_found if count == best][:3]
    return messages
