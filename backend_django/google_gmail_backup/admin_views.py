from django.contrib.admin.views.decorators import staff_member_required
from django.db.models import Count, Q, Sum
from django.shortcuts import render

from google_media_backup.services_google import is_cleanup_paused

from .models import CleanupRule, GmailMessage, GmailSyncState


@staff_member_required
def gmail_dashboard(request):
    accounts = GmailSyncState.objects.all()
    by_state = (
        GmailMessage.objects.values("state")
        .annotate(n=Count("id"), bytes=Sum("size_estimate"))
        .order_by("state")
    )
    top_senders = (
        GmailMessage.objects.values("from_address")
        .annotate(n=Count("id"), bytes=Sum("size_estimate"))
        .order_by("-n")[:20]
    )
    # Single aggregate query — was 7 separate COUNT/SUM calls
    agg = GmailMessage.objects.aggregate(
        messages=Count("id"),
        downloaded=Count("id", filter=Q(state=GmailMessage.State.DOWNLOADED)),
        verified=Count("id", filter=Q(state=GmailMessage.State.VERIFIED)),
        with_attachments=Count("id", filter=Q(has_attachments=True)),
        bytes_total=Sum("size_estimate"),
    )
    totals = {
        "messages":         agg["messages"] or 0,
        "downloaded":       agg["downloaded"] or 0,
        "verified":         agg["verified"] or 0,
        "with_attachments": agg["with_attachments"] or 0,
        "bytes_total":      agg["bytes_total"] or 0,
    }
    names = dict(GmailMessage.State.choices)
    ctx = {
        "title": "Gmail Dashboard",
        "accounts": accounts,
        "by_state": [{**row, "label": names.get(row["state"], row["state"])} for row in by_state],
        "top_senders": top_senders,
        "totals": totals,
    }
    return render(request, "admin/gmail/dashboard.html", ctx)


def _rules():
    """What the rule list needs. A rule only runs when it is on and cleanup is not paused."""
    return {"rules": CleanupRule.objects.order_by("name"), "cleanup_paused": is_cleanup_paused()}


@staff_member_required
def gmail_rule_builder(request):
    from .query_compiler import condition_choices
    return render(request, "admin/gmail/rule_builder.html", {**_rules(), "fields": condition_choices()})


@staff_member_required
def gmail_ops(request):
    from .models import CleanupAuditLog, ProtectedSender
    audit_log = CleanupAuditLog.objects.order_by("-started_at")[:20]
    protected_senders = ProtectedSender.objects.all().order_by("email")
    ctx = {
        **_rules(),
        "formats": ["csv", "xlsx", "json", "xml", "pdf"],
        "audit_log": audit_log,
        "protected_senders": protected_senders,
    }
    return render(request, "admin/gmail/ops.html", ctx)
