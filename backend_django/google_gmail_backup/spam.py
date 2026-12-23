"""Spam senders: keep public lists up to date, find their senders in the saved mail, label what the owner confirms.

Lists are downloaded whole and compared here, so no address from the owner's mail is ever sent out.
They can be wrong, so a match only puts the sender up for review. The owner's own labels, stars,
protected senders and people they wrote to win over any list. Gmail changes only in tag(), which
adds or takes back one label, and only with SPAM_TAG_ENABLED.
"""
import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta

import requests
from django.conf import settings
from django.db import transaction
from django.db.models import Count, F, Max, OuterRef, Q, Subquery, TextField
from django.db.models.functions import Cast, Coalesce
from django.utils import timezone

from . import labels, sender_lists, services_gmail
from .models import GmailLabel, GmailMessage, SpamList, SpamListEntry, SpamSender
from .search import saved
from .sender_lists import ADDRESS, DOMAIN, READERS, Entry
from .space import IN_GMAIL, protected_senders

log = logging.getLogger(__name__)
Status = SpamSender.Status

OWN, GMAIL_SPAM = "own", "gmail-spam"
NAMES = {OWN: "Your list", GMAIL_SPAM: "Gmail's spam folder"}
UPDATE_EVERY = timedelta(hours=20)
MAX_BYTES = 60 * 1024 * 1024
TIMEOUT = (10, 60)  # seconds to connect, and between two pieces
CHUNK = 5000
RECENT = timedelta(days=60)
SPAM_MINIMUM = 2  # Gmail sometimes puts a single email of a good sender in spam
GMAIL_BATCH = 1000  # Gmail's limit for one label change
_EMAIL = re.compile(r"[^\s<>\",;:]+@[^\s<>\",;:]+")


@dataclass(frozen=True)
class Source:
    key: str
    name: str
    url: str
    home: str
    license: str
    about: str
    format: str = "domains"


# Each list is downloaded by the person running backdeezup. None is included in the repository, so
# their licenses don't affect it.
_HAGEZI = "https://cdn.jsdelivr.net/gh/hagezi/dns-blocklists@latest"
_HAGEZI_HOME = "https://github.com/hagezi/dns-blocklists"
# Lists of phishing websites, forum spammers and throwaway domains were tried on a real mailbox and
# left out: what they matched was mostly mail from honest companies whose sites had been abused.
SOURCES = {s.key: s for s in (
    Source("hagezi-threats", "HaGeZi Threats", f"{_HAGEZI}/wildcard/tif.medium-onlydomains.txt", _HAGEZI_HOME, "GPL 3.0",
           "Malware, scam and phishing sites"),
    Source("hagezi-endings", "Abused domain endings", f"{_HAGEZI}/adblock/spam-tlds.txt", _HAGEZI_HOME, "GPL 3.0",
           "Such as .top. Honest senders use them too", "endings"),
)}


class ListError(RuntimeError):
    """A list can't be used. The text is shown to the owner."""


# ── Keeping the lists up to date ─────────────────────────────────────────────

def _download(source, version):
    """(text, version), or None when the site says nothing changed."""
    with requests.get(source.url, headers={"If-None-Match": version} if version else {}, timeout=TIMEOUT,
                      stream=True) as answer:
        if answer.status_code == 304:
            return None
        if answer.status_code != 200:
            raise ListError(f"The site answered with error {answer.status_code}")
        data = bytearray()
        for piece in answer.iter_content(1 << 16):
            data += piece
            if len(data) > MAX_BYTES:
                raise ListError("The list is too large")
        return data.decode("utf-8", "replace"), answer.headers.get("ETag", "")[:300]


@transaction.atomic
def _replace(row, wanted):
    current = {(e.kind, e.value, e.unless): e.pk for e in row.entries.iterator()}
    gone = [pk for key, pk in current.items() if key not in wanted]
    for i in range(0, len(gone), CHUNK):
        SpamListEntry.objects.filter(pk__in=gone[i:i + CHUNK]).delete()
    SpamListEntry.objects.bulk_create(
        (SpamListEntry(source=row, kind=k, value=v, unless=w) for k, v, w in wanted if (k, v, w) not in current),
        batch_size=CHUNK)


def update(force=False) -> None:
    """Download every list that is due. A list that fails keeps its last good entries."""
    now = timezone.now()
    for source in SOURCES.values():
        row, _ = SpamList.objects.get_or_create(key=source.key)
        if not row.enabled or not force and row.checked_at and now - row.checked_at < UPDATE_EVERY:
            continue
        row.error = ""
        try:
            if answer := _download(source, row.version):
                text, version = answer
                found = {(e.kind, e.value): (e.kind, e.value, e.unless) for e in READERS[source.format](text)}
                before = row.entries.count()
                if len(found) * 2 < before or not found:  # an error page, or a list that broke
                    raise ListError(f"The new list has only {len(found)} entries, so the last one was kept")
                _replace(row, set(found.values()))
                row.version, row.changed_at = version, now
        except (ListError, requests.RequestException) as exc:
            log.warning("Spam list %s: %s", source.key, exc)
            row.error = str(exc) if isinstance(exc, ListError) else "The site could not be reached"
        row.checked_at = now
        row.save()


def switch(key, on: bool) -> None:
    if key not in SOURCES:
        raise ListError("No such list")
    SpamList.objects.update_or_create(key=key, defaults={"enabled": on})
    find()


def add_own(text) -> None:
    try:
        entry = sender_lists.own_entry(text)
    except ValueError as exc:
        raise ListError(str(exc)) from None
    row, _ = SpamList.objects.get_or_create(key=OWN)
    row.entries.get_or_create(kind=entry.kind, value=entry.value)
    find()


def remove_own(pk) -> None:
    SpamListEntry.objects.filter(source__key=OWN, pk=pk).delete()
    find()


# ── Finding their senders ────────────────────────────────────────────────────

def _mostly_spam():
    """Senders with at least half of their recent mail in Gmail's spam folder."""
    recent = GmailMessage.objects.filter(date__gte=timezone.now() - RECENT).order_by().values("from_email_normalized")
    return recent.annotate(spam=Count("pk", filter=Q(state=GmailMessage.State.SPAM)), every=Count("pk")).filter(
        spam__gte=SPAM_MINIMUM, every__lte=2 * F("spam")).values_list("from_email_normalized", flat=True)


def _hits(senders: dict) -> dict:
    """{address: [[list key, entry], ...]} for {address: From header}."""
    active = SpamListEntry.objects.filter(source__enabled=True, source__key__in=[OWN, *SOURCES])
    by_value, hits = defaultdict(list), defaultdict(list)
    for address in senders:
        for value in sender_lists.lookups(address):
            by_value[value].append(address)
    values = list(by_value)
    for i in range(0, len(values), CHUNK):
        exact = active.filter(kind__in=(DOMAIN, ADDRESS), value__in=values[i:i + CHUNK])
        for key, value in exact.values_list("source__key", "value"):
            for address in by_value[value]:
                hits[address].append([key, value])
    broad = [(key, Entry(kind, value, unless)) for key, kind, value, unless in
             active.exclude(kind__in=(DOMAIN, ADDRESS)).values_list("source__key", "kind", "value", "unless")]
    for address, header in senders.items():
        for key, entry in broad:
            if sender_lists.covers(entry, address, header):
                hits[address].append([key, entry.value])
    for address in _mostly_spam():
        if address in senders:
            hits[address].append([GMAIL_SPAM, address])
    return hits


def _trusted(found) -> dict:
    """{address: why the lists don't count for it}."""
    ours = set(GmailLabel.objects.filter(name=settings.SPAM_TAG_LABEL).values_list("label_id", flat=True))
    reasons = {}
    for address, ids in saved().filter(from_email_normalized__in=found).values_list("from_email_normalized", "labels"):
        if any(i.startswith("Label_") and i not in ours for i in ids):
            reasons[address] = "You labelled its mail yourself"
        elif "STARRED" in ids:
            reasons.setdefault(address, "You starred its mail")
    sent = saved().annotate(label_text=Cast("labels", TextField())).filter(label_text__contains='"SENT"')
    for to in sent.values_list("to_address", flat=True).iterator() if found else ():
        for address in _EMAIL.findall(to.lower()):
            if address in found:
                reasons[address] = "You wrote to it"
    for address in protected_senders() & set(found):
        reasons[address] = "Protected sender"
    return reasons


def find() -> dict:
    """Compare the senders of the saved mail with the lists. Never changes what the owner decided."""
    me = {a.lower() for a in GmailMessage.objects.values_list("account_email", flat=True).distinct()}
    senders = dict(saved().exclude(from_email_normalized__in=["", *me]).order_by()
                   .values_list("from_email_normalized").annotate(Max("from_address")))
    hits = _hits(senders)
    trusted = _trusted(hits)
    rows = {row.email: row for row in SpamSender.objects.all()}
    for address, row in rows.items():
        if address not in hits and row.status in (Status.FOUND, Status.KEPT):
            row.delete()
    for address, found_by in hits.items():
        row = rows.get(address) or SpamSender(email=address)
        reason = trusted.get(address, "")
        status = row.status if row.status in (Status.SPAM, Status.NOT_SPAM) else Status.KEPT if reason else Status.FOUND
        if row.pk is None or (row.found_by, row.reason, row.status) != (found_by, reason, status):
            row.found_by, row.reason, row.status = found_by, reason, status
            row.save()
    return {"found": len(hits), "to_review": SpamSender.objects.filter(status=Status.FOUND).count()}


def decide(emails, spam: bool) -> int:
    return SpamSender.objects.filter(email__in=emails).update(
        status=Status.SPAM if spam else Status.NOT_SPAM, decided_at=timezone.now())


# ── Showing them ─────────────────────────────────────────────────────────────

def senders(status):
    """The senders with this status as a query, each with its name, count and newest date."""
    mail = saved().filter(from_email_normalized=OuterRef("email")).order_by().values("from_email_normalized")
    return SpamSender.objects.filter(status=status).annotate(
        name=Coalesce(Subquery(mail.annotate(x=Max("from_address")).values("x")), "email"),
        count=Coalesce(Subquery(mail.annotate(x=Count("pk")).values("x")), 0),
        newest=Subquery(mail.annotate(x=Max("date")).values("x")))


def named_by(row) -> list[dict]:
    """The lists that name a sender, with one entry each, which is enough to explain it."""
    return [{"name": NAMES.get(key) or SOURCES[key].name, "entry": entry} for key, entry in dict(row.found_by).items()
            if key in NAMES or key in SOURCES]


def lists() -> list[dict]:
    rows = {row.key: row for row in SpamList.objects.annotate(n=Count("entries"))}
    return [{"source": s, "row": rows.get(key), "enabled": rows[key].enabled if key in rows else True}
            for key, s in SOURCES.items()]


def own_entries():
    return SpamListEntry.objects.filter(source__key=OWN).order_by("value")


# ── Labelling in Gmail ───────────────────────────────────────────────────────

def _change(svc, ids, add=(), remove=()):
    """One label change for up to GMAIL_BATCH messages, in Gmail and here."""
    svc.users().messages().batchModify(
        userId="me", body={"ids": ids, "addLabelIds": list(add), "removeLabelIds": list(remove)}
    ).execute(num_retries=labels.RETRIES)
    for m in GmailMessage.objects.filter(gmail_id__in=ids).only("labels"):
        GmailMessage.objects.filter(pk=m.pk).update(labels=labels.change(m.labels, add, remove))


def tag() -> int:
    """Label mail from senders marked as spam, and take the label back from senders no longer marked."""
    todo = SpamSender.objects.filter(status=Status.SPAM)
    undo = SpamSender.objects.exclude(status=Status.SPAM).exclude(tagged=[])
    if not settings.SPAM_TAG_ENABLED or not (todo.exists() or undo.exists()):
        return 0
    svc = services_gmail.gmail_service()
    if not svc:
        return 0
    account = services_gmail.get_authenticated_email()
    label = _label_id(svc, account)
    count = 0
    for row in undo:
        for i in range(0, len(row.tagged), GMAIL_BATCH):
            _change(svc, row.tagged[i:i + GMAIL_BATCH], remove=[label])
        SpamSender.objects.filter(pk=row.pk).update(tagged=[])
    for row in todo:
        mail = GmailMessage.objects.filter(from_email_normalized=row.email, account_email__iexact=account, state__in=IN_GMAIL)
        ids = [gid for gid, have in mail.values_list("gmail_id", "labels") if label not in have]
        for i in range(0, len(ids), GMAIL_BATCH):
            part = ids[i:i + GMAIL_BATCH]
            _change(svc, part, add=[label])
            # Saved after each part, so an interruption never forgets what was labelled.
            row.tagged = [*row.tagged, *part]
            row.save(update_fields=["tagged"])
        count += len(ids)
    return count


def _label_id(svc, account):
    name = settings.SPAM_TAG_LABEL
    known = GmailLabel.objects.filter(account_email=account, name__iexact=name, deleted_at=None).first()
    if known:
        return known.label_id
    live = svc.users().labels().list(userId="me").execute(num_retries=labels.RETRIES).get("labels", [])
    label_id = next((x["id"] for x in live if x["name"].lower() == name.lower()), None) \
        or svc.users().labels().create(userId="me", body={"name": name}).execute()["id"]
    GmailLabel.objects.update_or_create(account_email=account, label_id=label_id,
                                        defaults={"name": name, "is_user": True, "deleted_at": None})
    return label_id
