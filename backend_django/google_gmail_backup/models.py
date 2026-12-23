from __future__ import annotations

from django.conf import settings
from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVectorField
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


# ── Validators ────────────────────────────────────────────────────────────────

def _validate_list_of_strings(value: object) -> None:
    if not isinstance(value, list):
        raise ValidationError("Value must be a JSON array.")
    if not all(isinstance(v, str) for v in value):
        raise ValidationError("All array elements must be strings.")


# ── Gmail Sync State ──────────────────────────────────────────────────────────

class GmailSyncState(models.Model):
    """One row per synced Gmail account — tracks historyId for incremental sync."""

    email               = models.EmailField(unique=True)
    last_history_id     = models.CharField(max_length=64, blank=True, default="")
    last_full_sync_at   = models.DateTimeField(blank=True, null=True)
    last_incremental_at = models.DateTimeField(blank=True, null=True)
    total_messages      = models.IntegerField(default=0)
    created_at          = models.DateTimeField(auto_now_add=True)
    updated_at          = models.DateTimeField(auto_now=True)
    labels_synced_at    = models.DateTimeField(
        blank=True, null=True,
        help_text="When every message's labels were last compared with Gmail. Empty = due at the next sync.",
    )
    removals_checked_at = models.DateTimeField(
        blank=True, null=True,
        help_text="When saved mail was last checked for having left Gmail unnoticed. Empty = due at the next sync.",
    )
    last_error          = models.TextField(blank=True, default="")
    last_error_at       = models.DateTimeField(blank=True, null=True)
    token_path = models.CharField(
        max_length=512, blank=True, default="",
        help_text="Path to per-account OAuth token. Blank = use default GOOGLE_TOKEN_FILE.",
    )

    def __str__(self) -> str:
        return self.email

    class Meta:
        verbose_name        = "Gmail Sync State"
        verbose_name_plural = "Gmail Sync States"
        ordering            = ["email"]


# ── Gmail Message ─────────────────────────────────────────────────────────────

class GmailMessage(models.Model):

    class State(models.TextChoices):
        DISCOVERED   = "DISCOVERED",   "Discovered"
        DOWNLOADED   = "DOWNLOADED",   "Downloaded"
        VERIFIED     = "VERIFIED",     "Verified"
        TRASHED      = "TRASHED",      "Trashed in Gmail"
        DELETED      = "DELETED",      "Permanently Deleted"
        SOFT_DELETED = "SOFT_DELETED", "Soft Deleted (gone from Gmail, backup retained)"
        SPAM         = "SPAM",         "Spam (details logged, content not saved)"

    # Keep old-style constants as aliases so existing code doesn't break
    STATE_DISCOVERED    = State.DISCOVERED
    STATE_DOWNLOADED    = State.DOWNLOADED
    STATE_VERIFIED      = State.VERIFIED
    STATE_TRASHED       = State.TRASHED
    STATE_DELETED       = State.DELETED
    STATE_SOFT_DELETED  = State.SOFT_DELETED
    STATE_CHOICES       = State.choices

    RETENTION_DAYS = 90

    # Identity
    gmail_id   = models.CharField(max_length=64, unique=True)
    thread_id  = models.CharField(max_length=64, blank=True, default="", db_index=True)
    history_id = models.CharField(max_length=64, blank=True, default="")

    # Headers
    subject      = models.TextField(blank=True, default="")
    # RFC 5321 max address length is 320 chars; +display name overhead → 1000 is intentional
    from_address = models.CharField(max_length=1000, blank=True, default="")
    # Normalized bare email (lowercase, no display name) — indexed for fast protected sender lookup
    from_email_normalized = models.CharField(max_length=320, blank=True, default="", db_index=True)
    # to_address may contain multiple recipients separated by ", "
    to_address   = models.TextField(blank=True, default="")
    date         = models.DateTimeField(blank=True, null=True, db_index=True)
    snippet      = models.TextField(blank=True, default="")
    labels       = models.JSONField(default=list, validators=[_validate_list_of_strings])
    size_estimate     = models.IntegerField(default=0)
    has_attachments   = models.BooleanField(default=False)
    rfc_message_id    = models.TextField(
        blank=True, default="", help_text="Message-ID header. Only filled for spam, which has no saved file.")

    # Local backup
    raw_path = models.TextField(blank=True, default="")
    sha256   = models.CharField(max_length=64, blank=True, default="")

    # State machine
    state = models.CharField(
        max_length=20, choices=State, default=State.DISCOVERED, db_index=True,
    )
    error = models.TextField(blank=True, default="")

    # Soft-delete tracking
    deleted_at = models.DateTimeField(blank=True, null=True, db_index=True)
    deletion_source = models.CharField(
        max_length=30, blank=True, default="",
        help_text="How this message was removed: gmail_user, cleanup_rule, gmail_sync, manual",
    )
    metadata_snapshot = models.JSONField(
        default=dict, blank=True,
        help_text="Frozen copy of subject/from/to/date/labels/size at deletion time",
    )

    # Audit timeline
    discovered_at   = models.DateTimeField(default=timezone.now)
    downloaded_at   = models.DateTimeField(blank=True, null=True)
    last_attempt_at = models.DateTimeField(blank=True, null=True)

    # account_email mirrors GmailSyncState.email — not a FK to prevent cascade on sync reset
    account_email = models.EmailField(
        db_index=True,
        help_text="Mirrors GmailSyncState.email — logical FK, not enforced at DB level.",
    )

    def save(self, *args, **kwargs):
        # Keep from_email_normalized in sync with from_address
        addr = self.from_address or ""
        if "<" in addr:
            addr = addr.split("<")[-1].strip("> ").lower()
        else:
            addr = addr.strip().lower()
        self.from_email_normalized = addr[:320]
        fields = kwargs.get("update_fields")
        if fields is not None and "from_address" in fields:
            kwargs["update_fields"] = {*fields, "from_email_normalized"}
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.subject or '(no subject)'} <{self.from_address}>"

    class Meta:
        verbose_name        = "Gmail Message"
        verbose_name_plural = "Gmail Messages"
        indexes = [
            models.Index(fields=["account_email", "state"]),
            models.Index(fields=["account_email", "date"]),
            models.Index(fields=["from_address"]),
        ]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(gmail_id=""),
                name="gmail_message_id_not_empty",
            ),
        ]


# ── Gmail Event ───────────────────────────────────────────────────────────────

class GmailEvent(models.Model):
    """Something that happened to a message in Gmail. Rows are only ever added."""

    class Kind(models.TextChoices):
        TRASHED  = "TRASHED",  "Moved to the trash"
        RESTORED = "RESTORED", "Put back"
        SPAM     = "SPAM",     "Went to spam"
        NOT_SPAM = "NOT_SPAM", "Taken out of spam"
        DELETED  = "DELETED",  "Deleted for good"

    class Source(models.TextChoices):
        GMAIL      = "GMAIL",      "You or Gmail"
        BACKDEEZUP = "BACKDEEZUP", "backdeezup"

    message    = models.ForeignKey(GmailMessage, on_delete=models.CASCADE, related_name="events")
    kind       = models.CharField(max_length=10, choices=Kind)
    source     = models.CharField(max_length=10, choices=Source, default=Source.GMAIL)
    at         = models.DateTimeField(default=timezone.now, db_index=True, help_text="When backdeezup did or noticed it")
    late       = models.BooleanField(default=False, help_text="Found by a full check, so it happened at an unknown time before")
    history_id = models.CharField(max_length=64, blank=True, default="", help_text="Gmail's change record")
    confirmed  = models.BooleanField(default=False, help_text="Gmail's change history has passed this event")

    def __str__(self) -> str:
        return f"{self.get_kind_display()} {self.at:%Y-%m-%d}"

    class Meta:
        verbose_name        = "Gmail Event"
        verbose_name_plural = "Gmail Events"


# ── Gmail Label ───────────────────────────────────────────────────────────────

class GmailLabel(models.Model):
    """The name behind a label id in GmailMessage.labels. Nested labels are "Parent/Child"."""

    account_email = models.EmailField()
    label_id      = models.CharField(max_length=255)
    name          = models.CharField(max_length=500)
    is_user       = models.BooleanField(default=False, help_text="Made by the user, not by Gmail")
    deleted_at    = models.DateTimeField(blank=True, null=True, help_text="When it was found missing from Gmail")

    def __str__(self) -> str:
        return self.name

    class Meta:
        unique_together     = [("account_email", "label_id")]
        verbose_name        = "Gmail Label"
        verbose_name_plural = "Gmail Labels"
        ordering            = ["name"]


# ── Gmail Message Text ────────────────────────────────────────────────────────

class GmailMessageText(models.Model):
    """The readable text of a saved message, for searching. Rebuilt from the .eml at any time.

    Its own table, so listing messages never loads bodies. `vector` is used on PostgreSQL only.
    """

    message = models.OneToOneField(GmailMessage, on_delete=models.CASCADE, primary_key=True, related_name="text")
    body    = models.TextField(blank=True, default="")
    vector  = SearchVectorField(null=True, editable=False)

    class Meta:
        verbose_name        = "Gmail Message Text"
        verbose_name_plural = "Gmail Message Texts"
        indexes             = [GinIndex(fields=["vector"], name="gmail_text_vector_gin")]


# ── Gmail Attachment ──────────────────────────────────────────────────────────

class GmailAttachment(models.Model):
    """An extracted attachment from a downloaded .eml file."""

    message       = models.ForeignKey(GmailMessage, on_delete=models.CASCADE, related_name="attachments")
    attachment_id = models.CharField(max_length=256)
    filename      = models.CharField(max_length=512, blank=True, default="")
    mime_type     = models.CharField(max_length=128, blank=True, default="")
    size          = models.IntegerField(default=0)
    sha256        = models.CharField(max_length=64, blank=True, default="")
    local_path    = models.TextField(blank=True, default="")
    downloaded_at = models.DateTimeField(blank=True, null=True)

    def __str__(self) -> str:
        return f"{self.filename or self.attachment_id} ({self.mime_type})"

    class Meta:
        unique_together     = [("message", "attachment_id")]
        verbose_name        = "Gmail Attachment"
        verbose_name_plural = "Gmail Attachments"


class GmailAttachmentText(models.Model):
    """The text inside a PDF or Word attachment. Its own table, so listing attachments never loads it.

    A row without text says why in `error`; no row means the file was not read yet. NO_TEXT means it is
    probably a scan, still waiting for text recognition.
    """

    attachment = models.OneToOneField(GmailAttachment, on_delete=models.CASCADE, primary_key=True, related_name="text")
    text       = models.TextField(blank=True, default="")
    error      = models.CharField(max_length=60, blank=True, default="")
    recognized = models.BooleanField(default=False, help_text="read from a picture, so it can contain mistakes")

    NO_TEXT = "no text"
    PARTLY = "partly read from a scan"  # has text, but some pages failed

    class Meta:
        verbose_name        = "Gmail Attachment Text"
        verbose_name_plural = "Gmail Attachment Texts"


# ── Protected Senders ─────────────────────────────────────────────────────────

class ProtectedSender(models.Model):
    """Emails from these senders are never trashed or deleted by any cleanup rule."""

    email          = models.EmailField(unique=True)
    label_to_apply = models.CharField(max_length=100, blank=True, default="")
    star           = models.BooleanField(default=False)
    note           = models.CharField(max_length=200, blank=True, default="")
    created_at     = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.email

    class Meta:
        verbose_name        = "Protected Sender"
        verbose_name_plural = "Protected Senders"
        ordering            = ["email"]


# ── Cleanup Rule ──────────────────────────────────────────────────────────────

class CleanupRule(models.Model):

    class Action(models.TextChoices):
        TRASH   = "trash",   "Move to Trash"
        STAR    = "star",    "Star"
        LABEL   = "label",   "Apply Label"
        ARCHIVE = "archive", "Archive (remove INBOX)"

    # Keep old-style constants as aliases
    ACTION_TRASH   = Action.TRASH
    ACTION_STAR    = Action.STAR
    ACTION_LABEL   = Action.LABEL
    ACTION_ARCHIVE = Action.ARCHIVE
    ACTION_CHOICES = Action.choices

    name        = models.CharField(max_length=200)
    description = models.TextField(blank=True, default="")

    gmail_query = models.TextField(
        help_text="Gmail search query, e.g. 'category:promotions older_than:30d'",
    )
    min_age_days = models.IntegerField(
        default=30,
        help_text="Minimum message age in days before rule applies (0 = any age)",
    )

    action     = models.CharField(max_length=20, choices=Action)
    label_name = models.CharField(
        max_length=100, blank=True, default="",
        help_text="Label to apply (required when action=label)",
    )

    enabled                   = models.BooleanField(default=False)
    dry_run_default           = models.BooleanField(default=True)
    respect_protected_senders = models.BooleanField(default=True)

    last_run_at         = models.DateTimeField(blank=True, null=True)
    last_run_dry        = models.BooleanField(default=True)
    last_affected_count = models.IntegerField(default=0)
    last_dry_run_count  = models.IntegerField(default=0)
    last_dry_run_at     = models.DateTimeField(
        blank=True, null=True,
        help_text="Phase 34: Execute requires a dry run newer than this timestamp.",
    )

    never_delete_with_attachments = models.BooleanField(
        default=False,
        help_text="Phase 34: skip any message with an attachment, regardless of the query.",
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="rules_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def status(self) -> str:
        """Off, On, or Paused: turned on, but not running because cleanup is paused."""
        from google_media_backup.services_google import is_cleanup_paused

        return "Off" if not self.enabled else "Paused" if is_cleanup_paused() else "On"

    def __str__(self) -> str:
        status = "enabled" if self.enabled else "disabled"
        return f"{self.name} [{status}]"

    class Meta:
        verbose_name        = "Cleanup Rule"
        verbose_name_plural = "Cleanup Rules"
        ordering            = ["name"]
        indexes             = [models.Index(fields=["enabled", "name"])]


# ── Rule Condition ────────────────────────────────────────────────────────────

class RuleCondition(models.Model):
    """
    A single condition inside a compound CleanupRule query.
    Conditions are ordered and joined by their `logic` field to build the Gmail q= string.

    Example (LinkedIn job emails):
      field=sender,  operator=contains,  value=linkedin.com,  logic=AND, order=1
      field=subject, operator=contains,  value=job,           logic=OR,  order=2
    → from:linkedin.com (subject:job)
    """

    class Field(models.TextChoices):
        SENDER     = "sender",         "Sender (from)"
        TO         = "to",             "Recipient (to)"
        SUBJECT    = "subject",        "Subject"
        BODY       = "body",           "Body"
        LABEL      = "label",          "Label"
        CATEGORY   = "category",       "Category"
        HAS_ATTACH = "has_attachment", "Has Attachment"
        AGE        = "age_days",       "Age (days)"

    class Operator(models.TextChoices):
        CONTAINS     = "contains",     "contains"
        NOT_CONTAINS = "not_contains", "does not contain"
        EQUALS       = "equals",       "equals"
        NOT_EQUALS   = "not_equals",   "does not equal"
        STARTS_WITH  = "starts_with",  "starts with"
        OLDER_THAN   = "older_than",   "older than"
        NEWER_THAN   = "newer_than",   "newer than"
        IS_TRUE      = "is_true",      "is true"

    class Logic(models.TextChoices):
        AND = "AND", "AND"
        OR  = "OR",  "OR"

    # Keep old-style constants as aliases
    FIELD_SENDER     = Field.SENDER
    FIELD_SUBJECT    = Field.SUBJECT
    FIELD_BODY       = Field.BODY
    FIELD_LABEL      = Field.LABEL
    FIELD_CATEGORY   = Field.CATEGORY
    FIELD_HAS_ATTACH = Field.HAS_ATTACH
    FIELD_AGE        = Field.AGE
    FIELD_TO         = Field.TO
    FIELD_CHOICES    = Field.choices

    OP_CONTAINS     = Operator.CONTAINS
    OP_NOT_CONTAINS = Operator.NOT_CONTAINS
    OP_EQUALS       = Operator.EQUALS
    OP_NOT_EQUALS   = Operator.NOT_EQUALS
    OP_STARTS_WITH  = Operator.STARTS_WITH
    OP_OLDER_THAN   = Operator.OLDER_THAN
    OP_NEWER_THAN   = Operator.NEWER_THAN
    OP_IS_TRUE      = Operator.IS_TRUE
    OP_CHOICES      = Operator.choices

    LOGIC_AND     = Logic.AND
    LOGIC_OR      = Logic.OR
    LOGIC_CHOICES = Logic.choices

    rule     = models.ForeignKey(CleanupRule, on_delete=models.CASCADE, related_name="conditions")
    order    = models.PositiveSmallIntegerField(default=0)
    field    = models.CharField(max_length=20, choices=Field)
    operator = models.CharField(max_length=20, choices=Operator)
    value    = models.CharField(max_length=500, blank=True, default="")
    logic    = models.CharField(
        max_length=3, choices=Logic, default=Logic.AND,
        help_text="How this condition joins with the NEXT condition",
    )

    def __str__(self) -> str:
        return f"{self.field} {self.operator} '{self.value}' ({self.logic})"

    class Meta:
        ordering            = ["order"]
        verbose_name        = "Rule Condition"
        verbose_name_plural = "Rule Conditions"


# ── Cleanup Audit Log ─────────────────────────────────────────────────────────

class CleanupAuditLog(models.Model):
    """Immutable append-only log of every cleanup action (dry-run or real)."""

    rule      = models.ForeignKey(
        CleanupRule, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="audit_logs",
    )
    rule_name = models.CharField(max_length=200)
    action    = models.CharField(max_length=20, choices=CleanupRule.Action)
    dry_run   = models.BooleanField(default=True)

    actor       = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="audit_logs",
    )
    actor_label = models.CharField(max_length=100, default="system")

    affected_count        = models.IntegerField(default=0)
    affected_gmail_ids    = models.JSONField(
        default=list,
        validators=[_validate_list_of_strings],
        help_text="Affected Gmail message IDs: all of them for real trash runs, the first 100 otherwise",
    )
    affected_ids_truncated = models.BooleanField(
        default=False,
        help_text="True when more than 100 messages were affected",
    )
    sample_subjects = models.JSONField(
        default=list,
        validators=[_validate_list_of_strings],
    )

    started_at  = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(blank=True, null=True)
    status      = models.CharField(max_length=20, default="OK")
    error_text  = models.TextField(blank=True, default="")
    undone_at   = models.DateTimeField(
        blank=True, null=True,
        help_text="Phase 35: set once this Trash run has been undone. Prevents double-undo.",
    )

    def __str__(self) -> str:
        prefix = "[DRY]" if self.dry_run else "[LIVE]"
        return f"{prefix} {self.rule_name} → {self.affected_count} affected"

    class Meta:
        verbose_name        = "Cleanup Audit Log"
        verbose_name_plural = "Cleanup Audit Logs"
        ordering            = ["-started_at"]
        indexes             = [
            models.Index(fields=["-started_at"]),
            models.Index(fields=["rule", "-started_at"]),
            models.Index(fields=["status", "-started_at"]),
        ]


# ── Cleanup Item ──────────────────────────────────────────────────────────────

class CleanupItem(models.Model):
    """One message in a run of the Free up space page, and what became of it. See space.py."""

    class Outcome(models.TextChoices):
        WAITING      = "WAITING",      "Waiting"
        MOVED        = "MOVED",        "Moved to the trash"
        KEPT         = "KEPT",         "Left in Gmail"
        RESTORED     = "RESTORED",     "Put back"
        NOT_RESTORED = "NOT_RESTORED", "Could not be put back"

    run       = models.ForeignKey(CleanupAuditLog, on_delete=models.CASCADE, related_name="items")
    message   = models.ForeignKey(GmailMessage, on_delete=models.CASCADE, related_name="+")
    outcome   = models.CharField(max_length=12, choices=Outcome, default=Outcome.WAITING)
    important = models.BooleanField(default=False, help_text="Was marked important when the list was reviewed")
    reason    = models.CharField(max_length=200, blank=True, default="", help_text="Why it was left alone")
    at        = models.DateTimeField(blank=True, null=True)

    def __str__(self) -> str:
        return f"{self.message_id}: {self.get_outcome_display()}"

    class Meta:
        unique_together = [("run", "message")]
        indexes         = [models.Index(fields=["run", "outcome"])]


# ── Suggested Rule (Phase 70) ───────────────────────────────────────────────────

class SuggestedRule(models.Model):
    """
    A candidate cleanup rule surfaced by `analyze_mail_patterns` from header-level
    bulk-mail heuristics (List-Unsubscribe, Precedence: bulk, etc.) found in
    already-downloaded .eml files. Read-only analysis output -- NEVER auto-applied.
    A human reviews and turns one into a real CleanupRule via the existing
    create_rule API, same as if they'd typed the conditions in by hand.
    """

    class SignalType(models.TextChoices):
        LIST_UNSUBSCRIBE     = "list_unsubscribe",     "List-Unsubscribe header"
        LIST_ID              = "list_id",              "List-Id header (mailing list)"
        PRECEDENCE_BULK      = "precedence_bulk",       "Precedence: bulk/list"
        REPLY_TO_MISMATCH    = "reply_to_mismatch",     "From/Reply-To domain mismatch"
        RETURN_PATH_MISMATCH = "return_path_mismatch",  "From/Return-Path domain mismatch"

    sender_domain = models.CharField(max_length=255, db_index=True)
    signal_type   = models.CharField(max_length=30, choices=SignalType)

    message_count  = models.IntegerField(default=0)
    sample_sender  = models.CharField(max_length=320, blank=True, default="")
    sample_subjects = models.JSONField(default=list, validators=[_validate_list_of_strings])

    first_seen   = models.DateTimeField(auto_now_add=True)
    last_updated = models.DateTimeField(auto_now=True)

    dismissed = models.BooleanField(
        default=False,
        help_text="Human reviewed and declined this suggestion -- do not resurface.",
    )
    created_rule = models.ForeignKey(
        CleanupRule, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="suggestions",
        help_text="Set once a human accepts this suggestion and turns it into a real rule.",
    )

    def __str__(self) -> str:
        return f"{self.sender_domain} [{self.signal_type}] x{self.message_count}"

    class Meta:
        verbose_name        = "Suggested Rule"
        verbose_name_plural = "Suggested Rules"
        ordering            = ["-message_count"]
        constraints          = [
            models.UniqueConstraint(
                fields=["sender_domain", "signal_type"], name="unique_suggestion_per_domain_signal",
            ),
        ]


# ── Spam Senders ──────────────────────────────────────────────────────────────

class SpamList(models.Model):
    """What was last downloaded from one of the public lists in spam.py, or the owner's own list."""

    key        = models.CharField(max_length=40, unique=True)
    enabled    = models.BooleanField(default=True)
    version    = models.CharField(max_length=300, blank=True, default="", help_text="The site's ETag, to skip an unchanged list")
    checked_at = models.DateTimeField(blank=True, null=True)
    changed_at = models.DateTimeField(blank=True, null=True)
    error      = models.CharField(max_length=300, blank=True, default="")

    def __str__(self) -> str:
        return self.key


class SpamListEntry(models.Model):
    """One address, domain, domain ending or pattern. See sender_lists.py for what each covers."""

    source = models.ForeignKey(SpamList, on_delete=models.CASCADE, related_name="entries")
    kind   = models.CharField(max_length=10)
    value  = models.CharField(max_length=1000)
    unless = models.TextField(blank=True, default="", help_text="Exceptions to a domain ending")

    def __str__(self) -> str:
        return self.value

    class Meta:
        verbose_name_plural = "Spam list entries"
        unique_together     = [("value", "kind", "source")]  # in this order it also serves the lookup by value


class SpamSender(models.Model):
    """A sender in the saved mail that a list names, and what the owner decided about it."""

    class Status(models.TextChoices):
        FOUND    = "FOUND",    "To review"
        KEPT     = "KEPT",     "Left alone"
        SPAM     = "SPAM",     "Spam"
        NOT_SPAM = "NOT_SPAM", "Not spam"

    email      = models.CharField(max_length=320, unique=True)
    status     = models.CharField(max_length=10, choices=Status, default=Status.FOUND, db_index=True)
    found_by   = models.JSONField(default=list, help_text="[list key, entry] pairs")
    reason     = models.CharField(max_length=200, blank=True, default="", help_text="Why it was left alone")
    tagged     = models.JSONField(default=list, help_text="Gmail ids that backdeezup labelled, so that it can undo exactly those")
    found_at   = models.DateTimeField(default=timezone.now)
    decided_at = models.DateTimeField(blank=True, null=True)

    def __str__(self) -> str:
        return self.email
