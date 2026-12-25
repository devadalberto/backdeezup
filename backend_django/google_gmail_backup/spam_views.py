"""The Spam senders page (staff only): review what the lists found, keep your own list, see the lists."""
from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.db.models import Count, TextField
from django.db.models.functions import Cast
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils.cache import patch_cache_control
from django.views.decorators.http import require_safe

from core.buttons import button_only
from core.tables import Table, by_person, date, number, text

from . import spam
from .models import SpamSender

Status = SpamSender.Status
COLUMNS = {"sender": text("Sender", by_person("name")), "count": number("Emails", "count"),
           "newest": date("Newest", "newest"), "lists": text("Named by", Cast("found_by", TextField()))}


def _page(request, template, context):
    response = render(request, template, context)
    patch_cache_control(response, private=True, no_store=True)
    return response


@require_safe
@staff_member_required
def spam_senders(request):
    status = request.GET.get("show")
    status = status if status in Status.values else Status.FOUND
    counts = dict(SpamSender.objects.values_list("status").annotate(Count("pk")))
    table = Table(request, spam.senders(status), COLUMNS, "-count")
    if table.wants_picks:
        return table.picks("email", "count")
    for row in table.page:
        row.lists = spam.named_by(row)
    return _page(request, "gmail_reader/spam.html", {
        "tabs": [(value, name, counts.get(value, 0)) for value, name in Status.choices], "shown": status,
        "enabled": settings.SPAM_TAG_ENABLED, "label": settings.SPAM_TAG_LABEL, **table.context()})


@require_safe
@staff_member_required
def spam_lists(request):
    return _page(request, "gmail_reader/spam_lists.html", {"lists": spam.lists(), "own": spam.own_entries()})


def _page_of(action):
    return "mail_spam" if action in ("spam", "not-spam") else "mail_spam_lists"


@button_only(lambda request, action: _page_of(action))
@staff_member_required
def spam_action(request, action):
    post = request.POST
    try:
        if action in ("spam", "not-spam"):
            count = spam.decide(post.getlist("sender"), action == "spam")
            messages.success(request, f"{count} sender{'' if count == 1 else 's'} marked as {action.replace('-', ' ')}.")
        elif action == "add":
            spam.add_own(post.get("entry", ""))
        elif action == "remove" and post.get("entry", "").isdigit():
            spam.remove_own(int(post["entry"]))
        elif action == "list":
            spam.switch(post.get("key"), post.get("on") == "1")
        else:
            raise Http404("No such action")
    except spam.ListError as exc:
        messages.warning(request, str(exc))
    return redirect(_page_of(action))
