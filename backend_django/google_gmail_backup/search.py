"""Search saved mail: message text, headers and attachment names.

PostgreSQL uses its built-in full-text index. SQLite (tests, small trials) falls back to matching
substrings, which finds the same kind of thing more slowly. Never talks to Gmail.
"""
import logging
import re

from django.contrib.postgres.search import SearchQuery, SearchVector
from django.db import connection
from django.db.models import Q, TextField, Value
from django.db.models.functions import Cast

from . import reader
from .labels import SYSTEM_NAMES, matching_ids
from .models import GmailMessage, GmailMessageText

log = logging.getLogger(__name__)

# English stemming also behaves for other languages: words are stored and looked up the same way.
CONFIG = "english"
MAX_BODY = 200_000  # characters; keeps the index entry under PostgreSQL's 1 MB limit
MAX_HEADER = 20_000
FOLDERS = [(i, SYSTEM_NAMES[i]) for i in (
    "INBOX", "SENT", "STARRED", "IMPORTANT", "CATEGORY_PERSONAL", "CATEGORY_UPDATES", "CATEGORY_PROMOTIONS",
    "CATEGORY_SOCIAL", "SPAM")]
GONE = [GmailMessage.State.TRASHED, GmailMessage.State.DELETED, GmailMessage.State.SOFT_DELETED]


def saved():
    return GmailMessage.objects.exclude(raw_path="")


# ── Indexing ─────────────────────────────────────────────────────────────────

def _storable(text: str) -> str:
    return text.replace("\x00", " ").encode("utf-8", "ignore").decode()


def extract(raw_path: str) -> tuple[str, str, str, str] | None:
    """(subject, people, attachment names, body) of a saved file, or None if it is missing."""
    path = reader.safe_eml_path(raw_path)
    if not path:
        return None
    msg = reader.load(path)
    people = " ".join(reader.header(msg, name) for name in ("From", "To", "Cc", "Bcc", "Reply-To"))
    files = " ".join(a.filename for a in reader.attachments(msg) if not a.inline)
    return (_storable(reader.header(msg, "Subject"))[:MAX_HEADER], _storable(people)[:MAX_HEADER],
            _storable(files)[:MAX_HEADER], _storable(reader.plain_text(msg))[:MAX_BODY])


def store(found: list[tuple[int, tuple[str, str, str, str]]]) -> None:
    rows = []
    for pk, (subject, people, files, body) in found:
        vector = None
        if connection.vendor == "postgresql":
            # File names are split on punctuation so "invoice" finds "invoice_2024.pdf".
            files += " " + re.sub(r"[\W_]+", " ", files)
            vector = (SearchVector(Value(subject), weight="A", config=CONFIG)
                      + SearchVector(Value(people), weight="B", config=CONFIG)
                      + SearchVector(Value(files), weight="C", config=CONFIG)
                      + SearchVector(Value(body), weight="D", config=CONFIG))
        else:
            body = "\n".join((body, subject, people, files))
        rows.append(GmailMessageText(message_id=pk, body=body, vector=vector))
    GmailMessageText.objects.bulk_create(
        rows, update_conflicts=True, unique_fields=["message"], update_fields=["body", "vector"])


def index_message(message) -> bool:
    """Make a message just saved searchable. Never raises: the backup matters more."""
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
