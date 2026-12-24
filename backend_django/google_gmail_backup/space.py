"""Free up space: the owner picks senders, reviews the exact list, and its mail goes to Gmail's trash.

A run is a CleanupAuditLog row with one CleanupItem per message, so it can stop at any point, carry on,
and be put back. Every message is checked again right before it moves, against Gmail's current labels
and its saved copy. Nothing here deletes for good or empties the trash.

This has its own switch, SPACE_TRASH_ENABLED. CLEANUP_PAUSED keeps the cleanup rules and the other
tools off and has no effect here, so neither one can turn the other on.
"""
import hashlib
import logging
import re
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Case, Count, F, Max, Min, Q, Sum, TextField, Value, When
from django.db.models.functions import Cast, Replace
from django.utils import timezone

from . import reader, removals, services_gmail
from .models import CleanupAuditLog, CleanupItem, CleanupRule, GmailLabel, GmailMessage, ProtectedSender
from .restore import RETRIES, _get, restore_to_gmail
from .schemas import snapshot_from_message
from .search import saved

log = logging.getLogger(__name__)
Outcome, State = CleanupItem.Outcome, GmailMessage.State

RUN_PREFIX = "Free up space: "
READY, RUNNING, UNDOING, STOPPED, ERROR, DONE, UNDONE = (
    "READY", "RUNNING", "UNDOING", "STOPPED", "ERROR", "OK", "UNDONE")
WORKING = (RUNNING, UNDOING)
CHUNK = 200  # messages per background job; far below the job time limit
WORKER_TIMEOUT = 3  # seconds to wait for the worker to answer
STALLED_AFTER = timedelta(minutes=10)
TRASH_DAYS = 30
BIG_EMAIL = 10 * 1024 * 1024
IN_GMAIL = (State.DOWNLOADED, State.VERIFIED)  # saved here, and in Gmail as far as we know

NO_WORKER = ("The background worker didn't answer, so nothing was changed. Try again in a minute. If it keeps "
             "happening, open System health under Settings, Advanced.")
MOVING = "Moving"  # noted just before asking Gmail, in case the answer never arrives
IMPORTANT = "Marked important by Gmail"
KEPT_LABELS = {"STARRED": "Starred", "SENT": "Sent by you", "DRAFT": "A draft", "CHAT": "A chat",
               "TRASH": "Already in the trash", "SPAM": "In spam"}
GMAIL_LABELS = {"INBOX", "UNREAD", "IMPORTANT"}
# Sign-ins, security and purchases, by subject. Keeping too much is fine, so this is broad. Plain
# text only: PostgreSQL and Python have to read it the same way.
ACCOUNT_SUBJECT = "|".join((
    "password", "passcode", "verif", "confirmation", "confirm your", "security", "sign-in", "sign in", "signin",
    "signed in", "log in", "login", "logged in", "two-factor", "2-step", "one-time", "access code", "your code",
    "account", "receipt", "invoice", "payment", "paid", "refund", "billing", "your bill", "statement", "purchased",
    "your purchase", "your order", "order #", "order number", "order has", "shipped", "your shipment",
    "your package", "delivered", "out for delivery", "tracking number", "your subscription", "warranty",
    "license key", "reservation", "booking", "itinerary", "your ticket", "appointment", "tax form", "1099",
    "contraseña", "código", "tu cuenta", "su cuenta", "factura", "recibo", "tu pedido", "su pedido", "pago"))
_account_subject = re.compile(ACCOUNT_SUBJECT, re.IGNORECASE)


class SpaceError(RuntimeError):
    """The run can't do what was asked. The text is shown to the owner."""


# ── What stays ───────────────────────────────────────────────────────────────

def protected_senders() -> set:
    return {e.strip().lower() for e in ProtectedSender.objects.values_list("email", flat=True)}


def spam_labels() -> set:
    """{(account, label id)} of the label spam.tag() puts on mail. Ids are only unique within an account."""
    return {(account.lower(), label_id) for account, label_id in GmailLabel.objects.filter(
        name__iexact=settings.SPAM_TAG_LABEL).values_list("account_email", "label_id")}


def keep_reason(message, labels, protected, important=False, spam=frozenset()) -> str:
    """Why this message stays in Gmail, or "" when it may go. `important`: the owner included those.

    `spam`: spam_labels(), which don't count as the owner's. Without it every label keeps the message.
    """
    sender = message.from_email_normalized
    if not sender:
        return "Sender unknown"
    if sender == message.account_email.lower():
        return KEPT_LABELS["SENT"]
    if sender in protected:
        return "Protected sender"
    for label in labels:
        if label in KEPT_LABELS or label.endswith("_STAR"):
            return KEPT_LABELS.get(label, KEPT_LABELS["STARRED"])
    account = message.account_email.lower()
    if any(x not in GMAIL_LABELS and not x.startswith("CATEGORY_") and (account, x) not in spam for x in labels):
        return "Has one of your labels"
    if _account_subject.search(message.subject):
        return "Looks like account, security or purchase mail"
    if "IMPORTANT" in labels and not important:
        return IMPORTANT
    return ""


def _in_gmail():
    return saved().filter(state__in=IN_GMAIL).annotate(label_text=Cast("labels", TextField()))


def could_go(important=False):
    """The messages keep_reason() lets go, as a query. Labels made by the owner have ids like Label_7."""
    mail = _in_gmail()
    for account, label_id in spam_labels():
        mail = mail.annotate(label_text=Case(
            When(account_email__iexact=account, then=Replace("label_text", Value(f'"{label_id}"'), Value('""'))),
            default=F("label_text"), output_field=TextField()))
    qs = (mail.exclude(from_email_normalized="").exclude(from_email_normalized__in=protected_senders())
          .exclude(from_email_normalized__iexact=F("account_email")).exclude(subject__iregex=ACCOUNT_SUBJECT))
    for text in (*(f'"{x}"' for x in KEPT_LABELS), '_STAR"', '"Label_', *(() if important else ('"IMPORTANT"',))):
        qs = qs.exclude(label_text__contains=text)
    return qs


# ── Choosing ─────────────────────────────────────────────────────────────────

def groups() -> dict:
    """{key: (name, filter)}. The filters need the label_text of could_go()."""
    year_ago = timezone.now() - timedelta(days=365)
    return {
        "promotions": ("Promotions older than 1 year",
                       Q(label_text__contains='"CATEGORY_PROMOTIONS"', date__lt=year_ago)),
        "social": ("Social mail older than 1 year", Q(label_text__contains='"CATEGORY_SOCIAL"', date__lt=year_ago)),
        "big": ("Emails over 10 MB", Q(size_estimate__gt=BIG_EMAIL)),
        "all": ("All mail", Q()),
    }


def group_totals(important=False) -> list[dict]:
    found = groups()
    totals = could_go(important).aggregate(
        **{f"{key}_n": Count("pk", filter=match) for key, (_, match) in found.items()},
        **{f"{key}_size": Sum("size_estimate", filter=match) for key, (_, match) in found.items()})
    return [{"key": key, "name": name, "count": totals[f"{key}_n"], "size": totals[f"{key}_size"] or 0}
            for key, (name, _) in found.items()]


def senders(group, q="", important=False):
    """One row per sender: {"from_email_normalized", "name", "count", "size", "newest"}."""
    qs = could_go(important).filter(groups()[group][1])
    for word in q.split()[:8]:
        qs = qs.filter(from_address__icontains=word)
    return qs.order_by().values("from_email_normalized").annotate(
        name=Max("from_address"), count=Count("pk"), size=Sum("size_estimate"), newest=Max("date"))


@transaction.atomic
def prepare(group, picked, important=False, user=None) -> CleanupAuditLog:
    """Write down exactly which messages would go, and which stay and why. Changes nothing in Gmail."""
    name, match = groups()[group]
    picked = sorted({p.strip().lower() for p in picked} - {""})
    if not picked:
        raise SpaceError("Pick at least one sender first.")
    # Lists that were never used
    runs().filter(status=READY, started_at__lt=timezone.now() - timedelta(days=1)).delete()

    protected, spam, items = protected_senders(), spam_labels(), []
    rows = _in_gmail().filter(match, from_email_normalized__in=picked).order_by("pk")
    for m in rows.only("subject", "labels", "from_email_normalized", "account_email").iterator():
        reason = keep_reason(m, m.labels, protected, important, spam)
        items.append(CleanupItem(message=m, important="IMPORTANT" in m.labels, reason=reason,
                                 outcome=Outcome.KEPT if reason else Outcome.WAITING))
    going = sum(i.outcome == Outcome.WAITING for i in items)
    if not going:
        raise SpaceError("There is nothing to move for the senders you picked.")
    who = picked[0] if len(picked) == 1 else f"{len(picked)} senders"
    run = CleanupAuditLog.objects.create(
        rule=None, rule_name=f"{RUN_PREFIX}{who}, {name}"[:200], action=CleanupRule.ACTION_TRASH, dry_run=True,
        actor=user, actor_label=(user.get_username() if user else "space")[:100], status=READY, affected_count=going)
    for item in items:
        item.run = run
    CleanupItem.objects.bulk_create(items, batch_size=1000)
    return run


# ── Looking at a run ─────────────────────────────────────────────────────────

def runs():
    return CleanupAuditLog.objects.filter(rule=None, rule_name__startswith=RUN_PREFIX)


def summary(run) -> dict:
    """Counts and sizes, and what can be done with the run now."""
    found = {o: {"count": 0, "size": 0} for o in Outcome.values}
    for row in run.items.values("outcome").annotate(n=Count("pk"), size=Sum("message__size_estimate")):
        found[row["outcome"]] = {"count": row["n"], "size": row["size"] or 0}
    waiting, moved, kept, back, failed = (found[o] for o in (
        Outcome.WAITING, Outcome.MOVED, Outcome.KEPT, Outcome.RESTORED, Outcome.NOT_RESTORED))
    working = run.status in WORKING
    times = run.items.aggregate(last=Max("at"), first=Min("at", filter=Q(outcome=Outcome.MOVED)))
    stalled = working and timezone.now() - max(filter(None, (times["last"], run.started_at))) > STALLED_AFTER
    emptied = times["first"] and times["first"] + timedelta(days=TRASH_DAYS)
    in_trash = moved["count"] + failed["count"]
    if run.status == UNDOING:
        total, done = in_trash + back["count"], back["count"] + failed["count"]
    else:
        total, done = run.affected_count, run.affected_count - waiting["count"]
    return {
        "waiting": waiting, "moved": moved, "kept": kept, "back": back, "failed": failed, "in_trash": in_trash,
        "working": working and not stalled, "stalled": stalled, "total": total, "done": done,
        "pct": int(100 * done / total) if total else 100,
        "can_move": bool(waiting["count"]) and not back["count"] and (not working or stalled),
        "can_undo": bool(in_trash) and (not working or stalled),
        "emptied": emptied, "expired": bool(emptied) and emptied < timezone.now(),
    }


def heading(run, now) -> str:
    """What has happened to the mail so far, for the top of the page."""
    if run.status == READY:
        return "Review before moving"
    if now["working"]:
        return "Putting mail back in Gmail" if run.status == UNDOING else "Moving to Gmail's trash"
    if now["back"]["count"]:
        return "Partly put back in Gmail" if now["in_trash"] else "Put back in Gmail"
    if now["waiting"]["count"]:
        return "Partly moved to Gmail's trash" if now["in_trash"] else "Not moved yet"
    return "Moved to Gmail's trash" if now["in_trash"] else "Nothing was moved"


def kept_reasons(run):
    return run.items.filter(outcome=Outcome.KEPT).values("reason").annotate(n=Count("pk")).order_by("-n", "reason")


# ── Starting and stopping ────────────────────────────────────────────────────

def _require_switch():
    if not settings.SPACE_TRASH_ENABLED:
        raise SpaceError("Moving mail from this page is turned off. Nothing was changed.")


def _worker_answers() -> bool:
    from celery import current_app

    try:
        return bool(current_app.control.ping(timeout=WORKER_TIMEOUT, limit=1))
    except Exception:
        log.exception("Could not ask the worker for an answer")
        return False


def _queue(run, status, **fields):
    """Hand the run to the worker. Only one of two quick clicks gets through.

    If the worker can't take it, the run stays exactly as it was.
    """
    from .tasks import task_free_space

    if not _worker_answers():
        raise SpaceError(NO_WORKER)
    before = {name: getattr(run, name) for name in ("status", "started_at", "error_text", *fields)}
    if not runs().filter(pk=run.pk, status=run.status, started_at=run.started_at).update(
            status=status, error_text="", started_at=timezone.now(), **fields):
        raise SpaceError("This was already started.")
    try:
        task_free_space.delay(run.pk)
    except Exception as exc:
        log.exception("Could not queue run %s", run.pk)
        runs().filter(pk=run.pk).update(**before)
        raise SpaceError(NO_WORKER) from exc


def start(run):
    _require_switch()
    if not summary(run)["can_move"]:
        raise SpaceError("There is nothing left to move in this list.")
    _queue(run, RUNNING, dry_run=False)


def undo(run):
    _require_switch()
    if not summary(run)["can_undo"]:
        raise SpaceError("There is nothing to put back.")
    run.items.filter(outcome=Outcome.NOT_RESTORED).update(outcome=Outcome.MOVED, reason="")
    _queue(run, UNDOING)


def stop(run):
    if not runs().filter(pk=run.pk, status__in=WORKING).update(status=STOPPED):
        raise SpaceError("It had already finished.")


# ── In the worker ────────────────────────────────────────────────────────────

def work(run_id) -> bool:
    """Do the next CHUNK messages of a run. True when there is more to do."""
    run = runs().filter(pk=run_id, status__in=WORKING).first()
    if not run:
        return False
    undoing = run.status == UNDOING
    todo = run.items.filter(outcome=Outcome.MOVED if undoing else Outcome.WAITING)
    try:
        _require_switch()
        svc = services_gmail.gmail_service()
        if not svc:
            raise SpaceError("Your Google account isn't connected. Connect it in Settings, then continue.")
        account = svc.users().getProfile(userId="me").execute(num_retries=RETRIES)["emailAddress"].lower()
        protected, spam = protected_senders(), spam_labels()
        for pk in list(todo.order_by("pk").values_list("pk", flat=True)[:CHUNK]):
            if not runs().filter(pk=run.pk, status=run.status).exists():
                break  # stopped by the owner
            item = CleanupItem.objects.select_related("message").get(pk=pk)
            if undoing:
                _put_back(item)
            else:
                _move(svc, account, protected, spam, item)
    except Exception as exc:
        log.exception("Free up space run %s stopped", run.pk)
        runs().filter(pk=run.pk, status=run.status).update(status=ERROR, error_text=_explain(exc))
        _save_totals(run)
        return False
    more = todo.exists()
    if not more:
        now = timezone.now()
        runs().filter(pk=run.pk, status=run.status).update(
            finished_at=now, **({"status": UNDONE, "undone_at": now} if undoing else {"status": DONE}))
    if not undoing:
        _save_totals(run)
    return more and runs().filter(pk=run.pk, status=run.status).exists()


def _explain(exc) -> str:
    from core.errors import humanize_error

    if isinstance(exc, SpaceError):
        return str(exc)
    info = humanize_error(exc)
    return f"{info['title']}. {info['hint']}"


def _save_totals(run):
    """Fill the fields every cleanup log entry has, so the older log pages show this run too."""
    moved = run.items.filter(outcome=Outcome.MOVED).order_by("pk")
    runs().filter(pk=run.pk).update(
        affected_gmail_ids=list(moved.values_list("message__gmail_id", flat=True)),
        sample_subjects=[s[:80] for s in moved.values_list("message__subject", flat=True)[:10]])


def _copy_problem(message) -> str:
    path = reader.safe_eml_path(message.raw_path)
    if not path or not message.sha256:
        return "No saved copy to rely on"
    with open(path, "rb") as f:
        same = hashlib.file_digest(f, "sha256").hexdigest() == message.sha256
    return "" if same else "The saved copy has changed"


def _move(svc, account, protected, spam, item):
    message = item.message

    def keep(reason):
        # Only while waiting: a second worker must not overwrite a message the first one moved.
        CleanupItem.objects.filter(pk=item.pk, outcome=Outcome.WAITING).update(
            outcome=Outcome.KEPT, reason=reason, at=timezone.now())

    if message.account_email.lower() != account:
        return keep("Belongs to another Google account")
    live = _get(svc, message.gmail_id)
    labels = live.get("labelIds", []) if live else []
    if item.reason == MOVING and "TRASH" in labels:
        return _moved(item)  # it did arrive, before an interruption
    if not live or message.state not in IN_GMAIL:
        return keep("Already left Gmail")
    if problem := _copy_problem(message):
        return keep(problem)
    # Mail that became important after the review was not part of what was approved.
    if reason := keep_reason(message, labels, protected, important=item.important, spam=spam):
        return keep(reason)

    # Kept first, because Gmail drops some labels on the way to the trash and an undo needs them.
    message.metadata_snapshot = {**snapshot_from_message(message), "labels": labels}
    message.save(update_fields=["metadata_snapshot"])
    CleanupItem.objects.filter(pk=item.pk).update(reason=MOVING)
    svc.users().messages().trash(userId="me", id=message.gmail_id).execute(num_retries=RETRIES)
    _moved(item)


def _moved(item):
    now = timezone.now()
    CleanupItem.objects.filter(pk=item.pk).update(outcome=Outcome.MOVED, reason="", at=now)
    removals.record_ours("TRASHED", [item.message.gmail_id])
    GmailMessage.objects.filter(pk=item.message_id).update(
        state=State.TRASHED, deleted_at=now, deletion_source="free_up_space")


def _put_back(item):
    ok, text = restore_to_gmail(item.message, by_owner=True)
    if ok:
        # VERIFIED would put mail the owner wanted back within reach of the cleanup rules.
        GmailMessage.objects.filter(pk=item.message_id).update(state=State.DOWNLOADED)
    CleanupItem.objects.filter(pk=item.pk).update(
        outcome=Outcome.RESTORED if ok else Outcome.NOT_RESTORED, reason=text[:200], at=timezone.now())
