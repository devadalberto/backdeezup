"""
HTMX partial views for Gmail ops console.
Returns HTML fragments for live updates without page reload.
"""
import logging
from django.contrib.admin.views.decorators import staff_member_required
from django.shortcuts import render
from django.views.decorators.http import require_GET

log = logging.getLogger(__name__)


@staff_member_required
@require_GET
def htmx_cleanup_status(request):
    """Live cleanup job status — polled by Gmail operations."""
    from .models import CleanupAuditLog

    running = CleanupAuditLog.objects.filter(status="RUNNING").order_by("-started_at").first()
    return render(request, "admin/gmail/partials/cleanup_status.html", {"running": running})


@staff_member_required
@require_GET
def htmx_audit_log(request):
    """Latest audit log entries — polled every 10s."""
    from google_media_backup.services_google import is_cleanup_paused
    from .models import CleanupAuditLog
    logs = CleanupAuditLog.objects.order_by("-started_at")[:20]
    return render(request, "admin/gmail/partials/audit_log.html", {
        "audit_log": logs, "cleanup_paused": is_cleanup_paused(),
    })


@staff_member_required
@require_GET
def htmx_gmail_progress(request):
    """Gmail pipeline progress bar fragment — includes disk usage stats."""
    import os
    import shutil
    from .models import GmailMessage, GmailSyncState
    from django.conf import settings
    from django.db.models import Sum

    sync_total = GmailSyncState.objects.aggregate(t=Sum("total_messages"))["t"] or 0
    verified = GmailMessage.objects.filter(state=GmailMessage.STATE_VERIFIED).count()
    discovered = GmailMessage.objects.filter(state=GmailMessage.STATE_DISCOVERED).count()
    accounted = GmailMessage.objects.filter(
        state__in=[
            GmailMessage.STATE_VERIFIED,
            GmailMessage.STATE_TRASHED,
            GmailMessage.STATE_SOFT_DELETED,
            GmailMessage.STATE_DELETED,
        ]
    ).count()
    pct = round(accounted / max(sync_total, 1) * 100, 1)

    # Disk usage
    gmail_dir = os.path.join(settings.MEDIA_ROOT, "gmail")
    disk_total = disk_free = gmail_size = 0
    try:
        disk_total, _used, disk_free = shutil.disk_usage(settings.MEDIA_ROOT)
        if os.path.exists(gmail_dir):
            gmail_size = sum(
                os.path.getsize(os.path.join(r, f))
                for r, _, files in os.walk(gmail_dir)
                for f in files
            )
    except Exception as exc:
        log.warning("htmx_gmail_progress disk usage error: %s", exc)

    def _fmt(b):
        if b >= 1024 ** 3:
            return f"{b / 1024 ** 3:.1f} GB"
        return f"{b / 1024 ** 2:.0f} MB"

    ctx = {
        "sync_total": sync_total,
        "verified": verified,
        "discovered": discovered,
        "pct": pct,
        "gmail_size": _fmt(gmail_size),
        "disk_total": _fmt(disk_total),
        "disk_free": _fmt(disk_free),
    }
    return render(request, "admin/gmail/partials/gmail_progress.html", ctx)
