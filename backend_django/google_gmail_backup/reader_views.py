"""Read-only pages for browsing saved mail (staff only)."""
from html import unescape

from django.contrib.admin.views.decorators import staff_member_required
from django.core.paginator import Paginator
from django.db.models import F, Q, TextField
from django.db.models.functions import Cast
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, render
from django.utils.http import content_disposition_header
from django.views.decorators.http import require_safe

from . import reader
from .models import GmailAttachment, GmailMessage

PAGE_SIZE = 50
FOLDERS = [
    ("INBOX", "Inbox"), ("SENT", "Sent"), ("STARRED", "Starred"), ("IMPORTANT", "Important"),
    ("CATEGORY_PERSONAL", "Personal"), ("CATEGORY_UPDATES", "Updates"),
    ("CATEGORY_PROMOTIONS", "Promotions"), ("CATEGORY_SOCIAL", "Social"), ("SPAM", "Spam"),
]
GONE = [GmailMessage.State.TRASHED, GmailMessage.State.DELETED, GmailMessage.State.SOFT_DELETED]
BODY_CSP = (
    "sandbox allow-popups allow-popups-to-escape-sandbox; default-src 'none'; img-src data:; "
    "style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
)
BODY_PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><base target="_blank"><style>
body{{margin:16px;background:#fff;color:#111;font:15px/1.5 system-ui,sans-serif;overflow-wrap:anywhere}}
img{{max-width:100%;height:auto}} .text{{white-space:pre-wrap}}
</style></head><body>{}</body></html>"""


def _saved():
    return GmailMessage.objects.exclude(raw_path="")


def _query(request):
    params = request.GET.copy()
    params.pop("page", None)
    return params.urlencode()


def _open(message_id):
    message = get_object_or_404(_saved(), pk=message_id)
    path = reader.safe_eml_path(message.raw_path)
    if not path:
        raise Http404("The saved file for this message is missing")
    return message, reader.load(path)


def _private(response):
    response["Cache-Control"] = "private, no-store"
    response["Referrer-Policy"] = "no-referrer"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@require_safe
@staff_member_required
def mail_list(request):
    q, folder, year, gone, attached = (
        request.GET.get(k, "").strip().replace("\x00", "") for k in ("q", "folder", "year", "gone", "attached"))
    qs = _saved()
    for word in q.split()[:8]:
        qs = qs.filter(Q(subject__icontains=word) | Q(from_address__icontains=word)
                       | Q(to_address__icontains=word) | Q(snippet__icontains=word))
    if folder in dict(FOLDERS):
        qs = qs.annotate(label_text=Cast("labels", TextField())).filter(label_text__contains=f'"{folder}"')
    if year.isdecimal() and 1900 < int(year) < 3000:
        qs = qs.filter(date__year=int(year))
    if gone == "yes":
        qs = qs.filter(state__in=GONE)
    elif gone == "no":
        qs = qs.exclude(state__in=GONE)
    if attached:
        qs = qs.filter(has_attachments=True)
    page = Paginator(qs.order_by(F("date").desc(nulls_last=True), "-pk"), PAGE_SIZE).get_page(request.GET.get("page"))
    for m in page:
        m.preview = unescape(m.snippet)  # Gmail sends previews already HTML-escaped
    return _private(render(request, "gmail_reader/list.html", {
        "page_obj": page, "q": q, "folder": folder, "year": year, "gone": gone, "attached": attached,
        "folders": FOLDERS, "years": [d.year for d in _saved().dates("date", "year", order="DESC")],
        "gone_states": GONE, "query": _query(request),
    }))


@require_safe
@staff_member_required
def mail_detail(request, message_id):
    message, msg = _open(message_id)
    _, blocked = reader.body(msg)
    others = _saved().filter(thread_id=message.thread_id, account_email=message.account_email) \
        .exclude(pk=message.pk).order_by("date")[:100] if message.thread_id else []
    for m in others:
        m.preview = unescape(m.snippet)
    return _private(render(request, "gmail_reader/detail.html", {
        "message": message, "subject": reader.header(msg, "Subject") or message.subject,
        "headers": [(n, v) for n in ("From", "To", "Cc", "Bcc", "Reply-To") if (v := reader.header(msg, n))],
        "attachments": reader.attachments(msg), "blocked": blocked, "others": others,
        "gone": message.state in GONE,
    }))


@require_safe
@staff_member_required
def mail_body(request, message_id):
    _, msg = _open(message_id)
    html, _ = reader.body(msg)
    response = _private(HttpResponse(BODY_PAGE.format(html or "<p>This message has no text.</p>")))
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
    qs = GmailAttachment.objects.select_related("message")
    for word in q.split()[:8]:
        qs = qs.filter(Q(filename__icontains=word) | Q(message__from_address__icontains=word)
                       | Q(message__subject__icontains=word))
    page = Paginator(qs.order_by(F("message__date").desc(nulls_last=True), "pk"), PAGE_SIZE) \
        .get_page(request.GET.get("page"))
    return _private(render(request, "gmail_reader/attachments.html", {
        "page_obj": page, "q": q, "query": _query(request)}))
