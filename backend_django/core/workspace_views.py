"""Home, Files, Search, Backup, Free up space and Settings (staff only). Mail and Photos have their own modules."""
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core.paginator import Paginator
from django.db.models import F
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.cache import patch_cache_control
from django.views.decorators.http import require_POST, require_safe

from core import workspace
from core.models import is_first_run

PAGE_SIZE = 50
FILE_ORDERS = {
    "name": ["name"], "-name": ["-name"], "size": ["size_bytes"], "-size": ["-size_bytes"],
    "saved": [F("downloaded_at").asc(nulls_last=True)], "-saved": [F("downloaded_at").desc(nulls_last=True)],
}


def _page(request, template, context):
    response = render(request, template, context)
    patch_cache_control(response, private=True, no_store=True)
    return response


def _text(request, name):
    return request.GET.get(name, "").strip().replace("\x00", "")


def page_query(request, *drop):
    """The current filters as a query string, without the page number."""
    params = request.GET.copy()
    for name in ("page", *drop):
        params.pop(name, None)
    return params.urlencode()


@require_safe
def home(request):
    if is_first_run():
        return redirect("setup_welcome")
    return _home(request)


@staff_member_required
def _home(request):
    from google_gmail_backup.reader_views import add_labels
    from google_gmail_backup.search import GONE, saved
    from media_vault.views import newest_photos

    return _page(request, "workspace/home.html", {
        "mail": add_labels(saved().order_by(F("date").desc(nulls_last=True), "-pk")[:6]), "gone_states": GONE,
        "photos": newest_photos(9), "disk": workspace.disk(), "check": workspace.last_check(),
        "next": workspace.next_sync(), "today": workspace.saved_per_day(1)[0],
        "not_saved": workspace.not_saved().count(),
    })


# ── Files ────────────────────────────────────────────────────────────────────

def _file_context(asset):
    from media_vault.models import VaultImage

    preview = ""
    if asset.mime_type.startswith("image/"):
        image = VaultImage.objects.filter(source_id=asset.drive_id).first()
        try:
            preview = image.get_rendition("max-800x600").url if image else ""
        except Exception:  # an unreadable picture is shown without a preview
            preview = ""
    return {"file": asset, "has_copy": bool(workspace.file_path(asset)), "preview": preview}


@require_safe
@staff_member_required
def file_list(request, file_id=None):
    asset = get_object_or_404(workspace.files(), pk=file_id) if file_id else None
    if asset and request.headers.get("X-Pane"):
        return _page(request, "workspace/_file.html", _file_context(asset))
    q, kind, only, order = (_text(request, k) for k in ("q", "type", "only", "order"))
    qs = workspace.files()
    for word in q.split()[:8]:
        qs = qs.filter(name__icontains=word)
    if kind in {t[0] for t in workspace.FILE_TYPES}:
        qs = qs.filter(workspace.of_type(kind))
    if only == "problems":
        qs = qs.filter(pk__in=workspace.not_saved().values("pk"))
    order = order if order in FILE_ORDERS else "-saved"
    page = Paginator(qs.order_by(*FILE_ORDERS[order], "pk"), PAGE_SIZE).get_page(request.GET.get("page"))
    keep = page_query(request, "order")
    columns = [
        {"name": name, "query": f"{keep}&order={flip}" if keep else f"order={flip}",
         "sort": {key: "ascending", f"-{key}": "descending"}.get(order)}
        for key, name, first in (("name", "Name", "name"), ("saved", "Saved", "-saved"), ("size", "Size", "-size"))
        for flip in [(first if order.lstrip("-") != key else key if order.startswith("-") else f"-{key}")]]
    return _page(request, "workspace/files.html", {
        "page_obj": page, "q": q, "type": kind, "only": only, "order": order, "types": workspace.FILE_TYPES,
        "columns": columns, "query": page_query(request), "list_query": request.GET.urlencode(),
        **(_file_context(asset) if asset else {}),
    })


@require_safe
@staff_member_required
def file_download(request, file_id):
    """Always a download: a backed-up file is never rendered on this site."""
    asset = get_object_or_404(workspace.files(), pk=file_id)
    path = workspace.file_path(asset)
    if not path:
        raise Http404("There is no saved copy of this file")
    # Google's own formats are exported on download, so the copy can have an extension the name lacks.
    extension = "." + path.rsplit(".", 1)[-1] if "." in path.rsplit("/", 1)[-1] else ""
    name = asset.name if asset.name.lower().endswith(extension.lower()) else asset.name + extension
    response = FileResponse(open(path, "rb"), as_attachment=True, filename=name.replace("/", "_"),
                            content_type="application/octet-stream")
    response["X-Content-Type-Options"] = "nosniff"
    patch_cache_control(response, private=True, no_store=True)
    return response


# ── Search ───────────────────────────────────────────────────────────────────

@require_safe
@staff_member_required
def search(request):
    from google_gmail_backup.reader_views import add_labels
    from google_gmail_backup.search import GONE, find
    from media_vault.views import find_photos

    q = _text(request, "q")
    context = {"q": q}
    if q:
        mail, files = find(q), workspace.files()
        for word in q.split()[:8]:
            files = files.filter(name__icontains=word)
        photos, total = find_photos(q, 10)
        context.update({
            "mail": add_labels(mail.order_by(F("date").desc(nulls_last=True), "-pk")[:6]), "gone_states": GONE,
            "mail_count": mail.count(),
            "files": files.order_by(F("downloaded_at").desc(nulls_last=True), "pk")[:6], "file_count": files.count(),
            "photos": photos, "photo_count": total,
        })
        context["total"] = context["mail_count"] + context["file_count"] + total
    return _page(request, "workspace/search.html", context)


# ── Backup ───────────────────────────────────────────────────────────────────

@require_safe
@staff_member_required
def backup(request):
    from core.actions import is_paused

    try:
        paused = is_paused()
    except Exception:  # the cache is down; the rest of the page still helps
        paused = False
    return _page(request, "workspace/backup.html", {
        "next": workspace.next_sync(), "check": workspace.last_check(), "disk": workspace.disk(), "paused": paused,
        "days": workspace.saved_per_day(), "problems": workspace.problems(), "not_saved": workspace.not_saved().count(),
    })


@require_POST
@staff_member_required
def backup_now(request):
    """Queue the mail and Drive backups. Both only read from Google."""
    from core.actions import run_action
    from core.errors import humanize_error

    started, refused = [], []
    for action, name in (("gmail-backup", "mail"), ("drive-backup", "files")):
        try:
            status, payload = run_action(action)
        except Exception as exc:  # the broker or cache is down
            info = humanize_error(exc)
            status, payload = 503, {"message": f"{info['title']}. {info['hint']}"}
        if status == 202:
            started.append(name)
        else:
            refused.append(payload["message"])
    if started:
        messages.success(request, f"Backing up {' and '.join(started)} now. New items appear here as they are saved.")
    for text in dict.fromkeys(refused):
        messages.warning(request, text)
    return redirect("backup")


# ── Free up space ────────────────────────────────────────────────────────────

@require_safe
@staff_member_required
def space(request):
    """Shows what could go. There is no way to remove anything from here."""
    groups = workspace.space_groups()
    picked = _text(request, "group")
    picked = picked if picked in groups else "promotions"
    page = Paginator(groups[picked][1].order_by(F("date").desc(nulls_last=True), "-pk"), 25) \
        .get_page(request.GET.get("page"))
    return _page(request, "workspace/space.html", {
        "groups": [{"key": key, "name": name, "on": key == picked, **workspace.size_and_count(qs)}
                   for key, (name, qs) in groups.items()],
        "page_obj": page, "query": page_query(request), "picked": groups[picked][0],
    })


# ── Settings ─────────────────────────────────────────────────────────────────

ADVANCED = [
    ("Look", [
        ("health", "System health", "Database, workers, disk and Google sign-in"),
        ("dashboard_verification", "Saved file check", "Every saved file, checked against the disk. Slow with many files"),
        ("/api/docs", "API docs", "For scripts"),
    ]),
    ("Can change or remove things", [
        ("dashboard", "Job dashboard", "Start, pause and retry single jobs"),
        ("admin_gmail_ops", "Gmail operations", "Cleanup rules and Gmail trash"),
        ("admin_gmail_rule_builder", "Rule builder", "Write cleanup rules"),
        ("admin_ops", "Drive operations", "Import, check and delete Drive files"),
        ("vault_review", "Photo review", "Mark photos to keep or not"),
        ("wagtailadmin_home", "Site editor", "Albums and pages (Wagtail)"),
        ("admin:index", "Database admin", "Every record (Django)"),
    ]),
]


@require_safe
@staff_member_required
def settings_page(request):
    from django.conf import settings
    from django_celery_beat.models import PeriodicTask
    from core.oauth import status
    from google_gmail_backup.models import GmailSyncState

    return _page(request, "workspace/settings.html", {
        "connection": status(), "accounts": GmailSyncState.objects.values_list("email", flat=True),
        "jobs": PeriodicTask.objects.filter(enabled=True).exclude(task="celery.backend_cleanup").order_by("name"),
        "removing_paused": settings.CLEANUP_PAUSED,
        "advanced": [(title, [(url if url.startswith("/") else reverse(url), name, text) for url, name, text in links]) for title, links in ADVANCED],
    })
