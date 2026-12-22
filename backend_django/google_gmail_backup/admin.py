from django.contrib import admin
from django.utils.html import format_html

from .models import (
    CleanupAuditLog,
    CleanupRule,
    GmailAttachment,
    GmailMessage,
    GmailSyncState,
    ProtectedSender,
    RuleCondition,
    SuggestedRule,
)


@admin.register(GmailSyncState)
class GmailSyncStateAdmin(admin.ModelAdmin):
    list_display = ["email", "last_history_id", "last_full_sync_at", "last_incremental_at", "total_messages", "last_error", "last_error_at"]
    readonly_fields = ["email", "last_history_id", "last_full_sync_at",
                       "last_incremental_at", "total_messages", "created_at", "updated_at", "last_error", "last_error_at"]


@admin.register(GmailAttachment)
class GmailAttachmentAdmin(admin.ModelAdmin):
    list_display = ["filename", "mime_type", "size", "downloaded_at"]
    search_fields = ["filename", "mime_type"]


@admin.register(GmailMessage)
class GmailMessageAdmin(admin.ModelAdmin):
    list_display = ["subject", "from_address", "date", "state", "deleted_at", "deletion_source", "has_attachments", "account_email"]
    list_filter = ["state", "deletion_source", "has_attachments", "account_email"]
    search_fields = ["subject", "from_address", "gmail_id"]
    readonly_fields = ["gmail_id", "thread_id", "history_id", "discovered_at",
                       "downloaded_at", "last_attempt_at", "sha256", "raw_path",
                       "deleted_at", "deletion_source", "metadata_snapshot"]
    date_hierarchy = "date"
    actions = ["action_trash", "action_reconcile", "action_restore_to_gmail",
               "action_export_zip", "action_export_tar"]

    @admin.action(description="Trash selected in Gmail (requires gmail.modify scope)")
    def action_trash(self, request, queryset):
        from google_media_backup.services_google import CLEANUP_PAUSED_MESSAGE, is_cleanup_paused
        if is_cleanup_paused():
            self.message_user(request, CLEANUP_PAUSED_MESSAGE, level="error")
            return
        from .services_gmail import trash_message
        trashed = 0
        for msg in queryset:
            if trash_message(msg.gmail_id):
                msg.state = GmailMessage.STATE_TRASHED
                msg.save(update_fields=["state"])
                trashed += 1
        self.message_user(request, f"Trashed {trashed} message(s).")

    @admin.action(description="Reconcile selected — check if still in Gmail")
    def action_reconcile(self, request, queryset):
        from .services_gmail import gmail_service
        from django.utils import timezone
        svc = gmail_service()
        if not svc:
            self.message_user(request, "Not authenticated — run make auth", level="error")
            return
        reconciled = 0
        for msg in queryset.filter(state__in=[GmailMessage.STATE_VERIFIED, GmailMessage.STATE_DOWNLOADED]):
            try:
                result = svc.users().messages().get(userId="me", id=msg.gmail_id, format="minimal").execute()
                labels = result.get("labelIds", [])
                if "TRASH" in labels:
                    msg.state = GmailMessage.STATE_SOFT_DELETED
                    msg.deleted_at = timezone.now()
                    msg.deletion_source = "gmail_user"
                    if not msg.metadata_snapshot:
                        msg.metadata_snapshot = {
                            "subject": msg.subject, "from_address": msg.from_address,
                            "to_address": msg.to_address, "date": str(msg.date) if msg.date else None,
                            "labels": msg.labels, "size_estimate": msg.size_estimate,
                        }
                    msg.save(update_fields=["state", "deleted_at", "deletion_source", "metadata_snapshot"])
                    reconciled += 1
            except Exception as exc:
                if "404" in str(exc) or "notFound" in str(exc):
                    msg.state = GmailMessage.STATE_SOFT_DELETED
                    msg.deleted_at = timezone.now()
                    msg.deletion_source = "gmail_sync"
                    if not msg.metadata_snapshot:
                        msg.metadata_snapshot = {
                            "subject": msg.subject, "from_address": msg.from_address,
                            "to_address": msg.to_address, "date": str(msg.date) if msg.date else None,
                            "labels": msg.labels, "size_estimate": msg.size_estimate,
                        }
                    msg.save(update_fields=["state", "deleted_at", "deletion_source", "metadata_snapshot"])
                    reconciled += 1
        self.message_user(request, f"Reconciled {reconciled} message(s) — marked as soft-deleted.")

    @admin.action(description="Restore selected to Gmail inbox (re-upload .eml)")
    def action_restore_to_gmail(self, request, queryset):
        from google_media_backup.services_google import CLEANUP_PAUSED_MESSAGE, is_cleanup_paused
        if is_cleanup_paused():
            self.message_user(request, CLEANUP_PAUSED_MESSAGE, level="error")
            return
        from .services_gmail import restore_to_gmail
        ok = failed = 0
        for msg in queryset.filter(state=GmailMessage.STATE_SOFT_DELETED):
            success, result = restore_to_gmail(msg)
            if success:
                # Mark as VERIFIED with a note — new gmail_id stored in error field temporarily
                msg.state = GmailMessage.STATE_VERIFIED
                msg.deleted_at = None
                msg.deletion_source = ""
                msg.error = f"restored:{result}"  # new_gmail_id
                msg.save(update_fields=["state", "deleted_at", "deletion_source", "error"])
                ok += 1
            else:
                failed += 1
        self.message_user(
            request,
            f"Restored {ok} message(s) to Gmail inbox. {failed} failed. "
            f"Note: restored messages have new Gmail IDs — original thread context is lost.",
            level="warning" if failed else "success",
        )

    def _export_selected(self, request, queryset, fmt):
        """Phase 36 — stream the selected messages as a ZIP/TAR (as .eml + manifest.json)."""
        from django.http import StreamingHttpResponse

        from core.export import archive_content_type, archive_filename, iter_archive_stream, resolve_export_items

        items = resolve_export_items("selection", gmail_ids=list(queryset.values_list("pk", flat=True)))
        if not items:
            self.message_user(request, "Nothing to export — none of the selected messages have a file on disk.", level="warning")
            return None
        resp = StreamingHttpResponse(iter_archive_stream(items, fmt), content_type=archive_content_type(fmt))
        resp["Content-Disposition"] = f'attachment; filename="{archive_filename("selection", fmt)}"'
        return resp

    @admin.action(description="Export selected as ZIP")
    def action_export_zip(self, request, queryset):
        return self._export_selected(request, queryset, "zip")

    @admin.action(description="Export selected as TAR")
    def action_export_tar(self, request, queryset):
        return self._export_selected(request, queryset, "tar")


@admin.register(ProtectedSender)
class ProtectedSenderAdmin(admin.ModelAdmin):
    list_display = ["email", "label_to_apply", "star", "note"]
    search_fields = ["email", "note"]


class RuleConditionInline(admin.TabularInline):
    model = RuleCondition
    extra = 0
    fields = ["order", "field", "operator", "value", "logic"]
    ordering = ["order"]


@admin.register(CleanupRule)
class CleanupRuleAdmin(admin.ModelAdmin):
    list_display = ["name", "action", "enabled_badge", "min_age_days",
                    "last_run_at", "last_affected_count", "last_dry_run_count"]
    list_filter = ["enabled", "action"]
    search_fields = ["name", "gmail_query"]
    readonly_fields = ["last_run_at", "last_run_dry", "last_affected_count",
                       "last_dry_run_count", "created_at", "updated_at"]
    inlines = [RuleConditionInline]
    actions = ["enable_rules", "disable_rules", "run_dry_run", "run_execute"]

    def enabled_badge(self, obj):
        color = "green" if obj.enabled else "gray"
        label = "ON" if obj.enabled else "OFF"
        return format_html('<span style="color:{}; font-weight:bold">{}</span>', color, label)
    enabled_badge.short_description = "Status"

    @admin.action(description="Enable selected rules")
    def enable_rules(self, request, queryset):
        updated = queryset.update(enabled=True)
        self.message_user(request, f"{updated} rule(s) enabled.")

    @admin.action(description="Disable selected rules")
    def disable_rules(self, request, queryset):
        updated = queryset.update(enabled=False)
        self.message_user(request, f"{updated} rule(s) disabled.")

    @admin.action(description="Dry-run selected rules (no changes)")
    def run_dry_run(self, request, queryset):
        from .services_rules import apply_rule
        total = 0
        for rule in queryset:
            audit = apply_rule(rule, dry_run=True, actor_label=request.user.username)
            total += audit.affected_count
        self.message_user(request, f"Dry-run complete. Would affect {total} message(s) total.")

    @admin.action(description="EXECUTE selected rules (real changes — confirm first!)")
    def run_execute(self, request, queryset):
        from .services_rules import apply_rule
        total = 0
        for rule in queryset:
            audit = apply_rule(rule, dry_run=False, actor_label=request.user.username)
            total += audit.affected_count
        self.message_user(request, f"Executed. Affected {total} message(s) total.")


@admin.register(CleanupAuditLog)
class CleanupAuditLogAdmin(admin.ModelAdmin):
    list_display = ["rule_name", "action", "dry_run", "affected_count",
                    "actor_label", "status", "started_at"]
    list_filter = ["dry_run", "status", "action"]
    search_fields = ["rule_name", "actor_label"]
    readonly_fields = ["rule", "rule_name", "action", "dry_run", "actor", "actor_label",
                       "affected_count", "affected_gmail_ids", "sample_subjects",
                       "started_at", "finished_at", "status", "error_text"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(SuggestedRule)
class SuggestedRuleAdmin(admin.ModelAdmin):
    """Phase 70: read-only analysis output from `analyze_mail_patterns`.
    Accepting a suggestion creates a disabled, dry-run-first CleanupRule --
    same safety posture as every other rule-creation path in this app.
    Never auto-created or auto-enabled."""

    list_display = ["sender_domain", "signal_type", "message_count",
                    "dismissed", "created_rule", "last_updated"]
    list_filter = ["signal_type", "dismissed"]
    search_fields = ["sender_domain", "sample_sender"]
    readonly_fields = ["sender_domain", "signal_type", "message_count", "sample_sender",
                       "sample_subjects", "first_seen", "last_updated", "created_rule"]
    actions = ["dismiss_suggestions", "create_draft_rule"]

    def has_add_permission(self, request):
        return False

    @admin.action(description="Dismiss selected suggestions (won't resurface)")
    def dismiss_suggestions(self, request, queryset):
        updated = queryset.update(dismissed=True)
        self.message_user(request, f"{updated} suggestion(s) dismissed.")

    @admin.action(description="Create a draft CleanupRule (disabled) from selected")
    def create_draft_rule(self, request, queryset):
        from .query_compiler import compile_conditions

        created = 0
        for suggestion in queryset:
            if suggestion.created_rule_id:
                continue
            rule = CleanupRule.objects.create(
                name=f"[Suggested] {suggestion.sender_domain} — {suggestion.get_signal_type_display()}",
                description=(
                    f"Auto-suggested from {suggestion.message_count} message(s) with "
                    f"{suggestion.get_signal_type_display()}. Review conditions before enabling."
                ),
                action=CleanupRule.ACTION_TRASH,
                min_age_days=30,
                enabled=False,
                dry_run_default=True,
            )
            condition = RuleCondition.objects.create(
                rule=rule, order=1, field=RuleCondition.FIELD_SENDER,
                operator=RuleCondition.OP_CONTAINS, value=suggestion.sender_domain,
                logic=RuleCondition.LOGIC_AND,
            )
            rule.gmail_query = compile_conditions([condition])
            rule.save(update_fields=["gmail_query"])
            suggestion.created_rule = rule
            suggestion.dismissed = True
            suggestion.save(update_fields=["created_rule", "dismissed"])
            created += 1
        self.message_user(
            request,
            f"{created} draft rule(s) created (disabled — review and enable in Cleanup Rules).",
        )
