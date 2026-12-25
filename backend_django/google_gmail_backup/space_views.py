"""The Free up space pages (staff only): pick senders, review the exact list, move it, put it back."""
from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.db.models import F
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.cache import patch_cache_control
from django.views.decorators.http import require_safe

from core.buttons import button_only
from core.tables import Table, by_person, date, number, page_query, text

from . import space as service
from .models import CleanupItem

COLUMNS = {"sender": text("Sender", by_person("name")), "count": number("Emails", "count"),
           "size": number("Size", "size"), "newest": date("Newest", "newest")}
LISTS = {"go": CleanupItem.Outcome.WAITING, "moved": CleanupItem.Outcome.MOVED, "kept": CleanupItem.Outcome.KEPT,
         "back": CleanupItem.Outcome.RESTORED, "failed": CleanupItem.Outcome.NOT_RESTORED}


def _page(request, template, context):
    response = render(request, template, {**context, "enabled": settings.SPACE_TRASH_ENABLED})
    patch_cache_control(response, private=True, no_store=True)
    return response


@require_safe
@staff_member_required
def space(request):
    q = request.GET.get("q", "").strip().replace("\x00", "")
    group, important = request.GET.get("group"), bool(request.GET.get("important"))
    group = group if group in service.groups() else "promotions"
    table = Table(request, service.senders(group, q, important), COLUMNS, "-size", tie="from_email_normalized")
    if table.wants_picks:
        return table.picks("from_email_normalized", "count")
    runs = list(service.runs().exclude(status=service.READY).order_by("-started_at")[:10])
    for run in runs:
        run.now = service.summary(run)
        run.what = run.rule_name.removeprefix(service.RUN_PREFIX)
    totals = service.group_totals(important)
    return _page(request, "workspace/space.html", {
        "groups": [{**g, "on": g["key"] == group} for g in totals],
        "group": group, "group_name": service.groups()[group][0], "q": q, "important": important, "runs": runs,
        "group_query": page_query(request, "group", "q"), **table.context(),
    })


def _senders(request):
    """The list of senders as it was: the form sends its filters along in the address."""
    query = page_query(request, "picks")
    return reverse("space") + (f"?{query}" if query else "")


@button_only(_senders)
@staff_member_required
def review(request):
    group = request.POST.get("group")
    if group not in service.groups():
        raise Http404("No such group")
    try:
        run = service.prepare(group, request.POST.getlist("sender"), bool(request.POST.get("important")), request.user)
    except service.SpaceError as exc:
        messages.warning(request, str(exc))
        response = redirect("space")
        response["Location"] += f"?group={group}"
        return response
    return redirect("space_run", run.pk)


@require_safe
@staff_member_required
def run_page(request, run_id):
    run = get_object_or_404(service.runs(), pk=run_id)
    now = service.summary(run)
    tabs = [{"key": key, "name": name, "count": n} for key, name, n in (
        ("go", "Will move" if run.status == service.READY else "Not moved yet", now["waiting"]["count"]),
        ("moved", "Moved", now["moved"]["count"]), ("failed", "Couldn't be put back", now["failed"]["count"]),
        ("back", "Put back", now["back"]["count"]), ("kept", "Staying in Gmail", now["kept"]["count"])) if n]
    shown = request.GET.get("show")
    shown = shown if shown in {t["key"] for t in tabs} else tabs[0]["key"] if tabs else "go"
    items = run.items.filter(outcome=LISTS[shown]).select_related("message") \
        .order_by(F("message__date").desc(nulls_last=True), "pk")
    return _page(request, "workspace/space_run.html", {
        "run": run, "now": now, "heading": service.heading(run, now), "what": run.rule_name.removeprefix(service.RUN_PREFIX), "tabs": tabs, "shown": shown,
        "reasons": service.kept_reasons(run) if shown == "kept" else [],
        **Table(request, items).context(),
    })


@button_only(lambda request, run_id, action: reverse("space_run", args=[run_id]))
@staff_member_required
def run_action(request, run_id, action):
    run = get_object_or_404(service.runs(), pk=run_id)
    if action == "discard" and run.status == service.READY:
        run.delete()
        return redirect("space")
    if action not in ("start", "stop", "undo"):
        raise Http404("No such action")
    try:
        getattr(service, action)(run)
    except service.SpaceError as exc:
        messages.warning(request, str(exc))
    return redirect("space_run", run.pk)
