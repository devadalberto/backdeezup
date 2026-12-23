"""Read-only pages for browsing saved mail (staff only)."""
import re
from html import unescape

from django.contrib.admin.views.decorators import staff_member_required
from django.core.paginator import Paginator
from django.db.models import F, Q
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, render
from django.utils.http import content_disposition_header
from django.views.decorators.http import require_safe

from core.tables import Table, by_choice, by_person, date, number, text

from . import labels, reader, removals
from .models import GmailAttachment, GmailEvent, GmailLabel
from .search import FOLDERS, GONE, add_documents, find, saved

PAGE_SIZE = 50
ATTACHMENT_COLUMNS = {"file": text("File", "filename"), "email": text("Email", "message__subject"),
                      "size": number("Size", "size"), "date": date("Date", "message__date")}
REMOVED_COLUMNS = {
    "email": text("Email", "message__subject"), "from": text("From", by_person("message__from_address")),
    "what": text("What happened", by_choice("kind", GmailEvent.Kind.choices), by_choice("source", GmailEvent.Source.choices)),
    "when": date("When", "at")}
BODY_CSP = (
    "sandbox allow-popups allow-popups-to-escape-sandbox; default-src 'none'; img-src data:; "
    "style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
)
BODY_PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><base target="_blank"><style>
body{{margin:16px;background:#fff;color:#111;font:15px/1.5 system-ui,sans-serif;overflow-wrap:anywhere}}
img{{max-width:100%;height:auto}} .text{{white-space:pre-wrap}}
body.plain{{background:#121212;color:#ededed;font-size:16px;line-height:26px;margin:0}} .plain a{{color:#3ecf8e}}
</style></head><body{}>{}</body></html>"""


def _query(request):
    params = request.GET.copy()
    params.pop("page", None)
    return params.urlencode()


def _open(message_id):
    message = get_object_or_404(saved(), pk=message_id)
    path = reader.safe_eml_path(message.raw_path)
    if not path:
        raise Http404("The saved file for this message is missing")
    return message, reader.load(path)


def _private(response):
    response["Cache-Control"] = "private, no-store"
    response["Referrer-Policy"] = "no-referrer"
    response["X-Content-Type-Options"] = "nosniff"
    return response


def add_labels(messages, names=None):
    """Give each message `own_labels`, the names of the user's labels on it, for the list rows."""
    names = labels.names() if names is None else names
    for m in messages:
        m.own_labels = [names[i] for i in m.labels if i in names and i not in labels.SYSTEM_NAMES]
    return messages


def _list(request):
    """The message list for the current filters. The open message is shown next to it."""
    q, folder, year, gone, attached = (
        request.GET.get(k, "").strip().replace("\x00", "") for k in ("q", "folder", "year", "gone", "attached"))
    own_labels = list(GmailLabel.objects.filter(is_user=True))
    names = labels.names()
    known = {*dict(FOLDERS), *(label.label_id for label in own_labels)}
    folder = folder if folder in known else ""
    qs = find(
        q, folder=folder,
        year=int(year) if year.isdecimal() and 1900 < int(year) < 3000 else None,
        gone={"yes": True, "no": False}.get(gone), attached=bool(attached))
    page = Paginator(qs.order_by(F("date").desc(nulls_last=True), "-pk"), PAGE_SIZE).get_page(request.GET.get("page"))
    add_labels(page, names)
    add_documents(page, q)
    return {
        "page_obj": page, "q": q, "folder": folder, "folder_name": names.get(folder, ""), "year": year, "gone": gone,
        "attached": attached, "folders": FOLDERS, "own_labels": own_labels,
        "years": [d.year for d in saved().dates("date", "year", order="DESC")],
        "gone_states": GONE, "query": _query(request), "list_query": request.GET.urlencode(),
    }


@require_safe
@staff_member_required
def mail_list(request):
    return _private(render(request, "gmail_reader/list.html", _list(request)))


@require_safe
@staff_member_required
def mail_detail(request, message_id):
    message, msg = _open(message_id)
    _, blocked = reader.body(msg)
    others = saved().filter(thread_id=message.thread_id, account_email=message.account_email) \
        .exclude(pk=message.pk).order_by("date")[:100] if message.thread_id else []
    for m in others:
        m.preview = unescape(m.snippet)  # Gmail sends previews already HTML-escaped
    context = {
        "message": message, "subject": reader.header(msg, "Subject") or message.subject,
        "sender": reader.header(msg, "From") or message.from_address,
        "headers": [(n, v) for n in ("To", "Cc", "Bcc", "Reply-To") if (v := reader.header(msg, n))],
        "attachments": reader.attachments(msg), "blocked": blocked, "others": others,
        "gone": message.state in GONE, "labels": [labels.names().get(i, i) for i in message.labels],
        "events": message.events.order_by("at", "pk"),
    }
    if request.headers.get("X-Pane"):  # app.js swaps only the open message
        return _private(render(request, "gmail_reader/_message.html", {**context, "list_query": request.GET.urlencode()}))
    return _private(render(request, "gmail_reader/list.html", {**_list(request), **context}))


@require_safe
@staff_member_required
def mail_download(request, message_id):
    """The message exactly as Gmail delivered it, as an .eml file."""
    message = get_object_or_404(saved(), pk=message_id)
    path = reader.safe_eml_path(message.raw_path)
    if not path:
        raise Http404("The saved file for this message is missing")
    name = re.sub(r"[^\w .,()-]+", "_", message.subject)[:80].strip(" .") or "message"
    return _private(FileResponse(open(path, "rb"), as_attachment=True, filename=f"{name}.eml",
                                 content_type="application/octet-stream"))


@require_safe
@staff_member_required
def mail_body(request, message_id):
    _, msg = _open(message_id)
    html, _ = reader.body(msg)
    # Mail with its own design expects a white page. Plain text can follow the dark theme.
    plain = not html or (html.startswith('<div class="text">') and html.count("<div") == 1)
    response = _private(HttpResponse(BODY_PAGE.format(
        ' class="plain"' if plain else "", html or "<p>This message has no text.</p>")))
    response["Content-Security-Policy"] = BODY_CSP
    response["X-Frame-Options"] = "SAMEORIGIN"
    response["X-DNS-Prefetch-Control"] = "off"
    return response


@require_safe
@staff_member_required
def mail_attachment(request, message_id, part_id):
    """Always a download: an attachment is never rendered on this site."""
    _, msg = _open(message_id)
    found = next((a for a in reader.attachments(msg) if a.part_id == part_id), None)
    if found is None:
        raise Http404("No such attachment")
    response = _private(HttpResponse(reader.attachment_data(msg, part_id), content_type="application/octet-stream"))
    response["Content-Disposition"] = content_disposition_header(True, found.filename)
    response["Content-Security-Policy"] = "sandbox; default-src 'none'"
    return response


@require_safe
@staff_member_required
def attachment_list(request):
    q = request.GET.get("q", "").strip().replace("\x00", "")
    qs = GmailAttachment.objects.select_related("message").only(
        "attachment_id", "filename", "size", "message__subject", "message__from_address", "message__date")
    for word in q.split()[:8]:
        qs = qs.filter(Q(filename__icontains=word) | Q(message__from_address__icontains=word)
                       | Q(message__subject__icontains=word))
    return _private(render(request, "gmail_reader/attachments.html", {
        **Table(request, qs, ATTACHMENT_COLUMNS, "-date").context(), "q": q}))


@require_safe
@staff_member_required
def removed_list(request):
    what, by = request.GET.get("what", ""), request.GET.get("by", "")
    events = removals.find(what if what in GmailEvent.Kind else "", by if by in GmailEvent.Source else "")
    # Only what the page shows: this list can have over 100,000 rows, each with a stored copy of Gmail's data.
    events = events.only("kind", "source", "at", "late", "message__subject", "message__from_address", "message__raw_path")
    return _private(render(request, "gmail_reader/removed.html", {
        **Table(request, events, REMOVED_COLUMNS, "-when", tie="-pk").context(), "what": what, "by": by,
        "kinds": GmailEvent.Kind.choices, "sources": GmailEvent.Source.choices}))
