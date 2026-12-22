"""Reviewed trash batches, sender normalisation and undo of rule runs. Gmail is always mocked."""
import hashlib
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from google_gmail_backup import services_batch as sb
from google_gmail_backup.models import CleanupAuditLog, CleanupRule, GmailMessage, ProtectedSender
from google_gmail_backup.services_rules import apply_rule, undo_audit_log
from google_media_backup.services_google import CleanupPaused

EML = b"From: Shop <shop@example.com>\r\nSubject: Sale\r\nContent-Type: text/plain\r\n\r\nhello\r\n"
EML_ATT = (
    b"From: Shop <shop@example.com>\r\nMIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=b\r\n\r\n"
    b"--b\r\nContent-Type: text/plain\r\n\r\nhi\r\n--b\r\nContent-Type: application/pdf; name=a.pdf\r\n"
    b"Content-Disposition: attachment; filename=a.pdf\r\n\r\nPDF\r\n--b--\r\n"
)


@pytest.fixture
def box(db, tmp_path, settings):
    """A fake mailbox: .add() saves a message in both copies; Gmail calls go to dicts."""
    settings.CLEANUP_PAUSED = False
    settings.MEDIA_ROOT = str(tmp_path / "media")
    second = tmp_path / "second"

    class Box:
        live, trashed, second_copy = {}, [], str(second)

        def add(self, i, labels=("CATEGORY_PROMOTIONS", "INBOX"), sender="Shop <shop@example.com>", raw=EML, **kw):
            for root in (tmp_path / "media", second):
                (root / "gmail").mkdir(parents=True, exist_ok=True)
                (root / "gmail" / f"m{i}.eml").write_bytes(raw)
            self.live[f"m{i}"] = {"labelIds": list(labels), "payload": {"headers": [{"name": "From", "value": sender}]}}
            return GmailMessage.objects.create(**{**dict(
                gmail_id=f"m{i}", subject=f"s{i}", from_address=sender, account_email="me@test.com",
                date=timezone.now() - timedelta(days=400 - i), state=GmailMessage.STATE_DOWNLOADED,
                raw_path=str(tmp_path / "media" / "gmail" / f"m{i}.eml"), sha256=hashlib.sha256(raw).hexdigest(),
            ), **kw})

        def prepare(self, **kw):
            return sb.prepare_batch("category:promotions", self.second_copy, **kw)

    b = Box()
    b.live, b.trashed = {}, []

    def trash(gmail_id):
        b.trashed.append(gmail_id)
        return True

    with patch.object(sb, "list_message_ids", side_effect=lambda **k: ([{"id": i} for i in b.live], None)), \
         patch.object(sb, "get_message_metadata", side_effect=lambda i: b.live.get(i)), \
         patch.object(sb, "trash_message", side_effect=trash):
        yield b


def test_prepare_lists_the_oldest_and_changes_nothing(box):
    for i in range(5):
        box.add(i)
    audit, picked, skipped = box.prepare(limit=3)
    assert [m.gmail_id for m in picked] == ["m0", "m1", "m2"] == audit.affected_gmail_ids
    assert audit.dry_run and not skipped and not box.trashed
    assert set(GmailMessage.objects.values_list("state", flat=True)) == {"DOWNLOADED"}


@pytest.mark.parametrize("change", [
    {"labels": ["STARRED"]}, {"labels": ["IMPORTANT"]}, {"labels": ["SENT"]}, {"labels": ["Label_7"]},
    {"labels": ["YELLOW_STAR"]}, {"sender": "Me <me@test.com>"}, {"sender": "Mum <MUM@example.com>"},
    {"raw": EML_ATT}, {"has_attachments": True}, {"sha256": "0" * 64}, {"raw_path": ""},
    {"state": GmailMessage.STATE_SOFT_DELETED},
])
def test_risky_mail_never_gets_into_a_batch(box, change):
    ProtectedSender.objects.create(email="mum@example.com")
    box.add(1, **change)
    with pytest.raises(sb.BatchError):
        box.prepare()


def test_everything_from_one_sender_includes_important_and_labelled_mail_only_from_that_domain(box):
    good = "Jobs <jobs@em.example.com>"
    box.add(1, labels=["IMPORTANT", "INBOX"], sender=good)
    box.add(2, labels=["Label_7"], sender="Jobs <jobs@example.com>")
    box.add(3, labels=["STARRED"], sender=good)
    box.add(4, sender="example.com <x@notexample.com>")
    box.add(5, sender="jobs@example.com <x@other.org>")
    box.add(6, labels=["SENT"], sender=good)
    audit, picked, _ = sb.prepare_batch("", box.second_copy, domain="example.com")
    assert [m.gmail_id for m in picked] == ["m1", "m2"]
    run, left = sb.trash_batch(audit.id, 2, box.second_copy)
    assert box.trashed == ["m1", "m2"] == run.affected_gmail_ids and not left
    for query, domain in (("x", "example.com"), ("", "com"), ("", "a.com OR b.com")):
        with pytest.raises(sb.BatchError):
            sb.prepare_batch(query, box.second_copy, domain=domain)


def test_second_copy_is_required_and_must_match(box, tmp_path):
    box.add(1)
    for bad in ("", str(tmp_path / "nope"), str(tmp_path / "media")):
        with pytest.raises(sb.BatchError):
            sb.prepare_batch("x", bad)
    (tmp_path / "second" / "gmail" / "m1.eml").write_bytes(b"other")
    with pytest.raises(sb.BatchError):
        box.prepare()


@pytest.mark.parametrize("limit", [0, 101])
def test_limit_is_capped(box, limit):
    with pytest.raises(sb.BatchError):
        box.prepare(limit=limit)


def test_trash_only_touches_the_list_and_rechecks_it(box):
    for i in range(3):
        box.add(i)
    audit, _, _ = box.prepare()
    box.add(9)  # arrived after the review
    box.live["m1"]["labelIds"].append("STARRED")  # starred after the review
    with pytest.raises(sb.BatchError):
        sb.trash_batch(audit.id, 2, box.second_copy)
    assert box.trashed == []
    run, left = sb.trash_batch(audit.id, 3, box.second_copy)
    assert box.trashed == ["m0", "m2"] == run.affected_gmail_ids
    assert left == {"m1": "labelled starred"} and run.status == "PARTIAL"
    assert GmailMessage.objects.get(gmail_id="m0").state == GmailMessage.STATE_TRASHED
    sb.trash_batch(audit.id, 3, box.second_copy)
    assert box.trashed == ["m0", "m2"]  # a repeat does nothing


def test_mail_gone_from_gmail_does_not_stop_the_batch(box):
    from googleapiclient.errors import HttpError
    for i in range(2):
        box.add(i)
    audit, _, _ = box.prepare()
    gone = HttpError(MagicMock(status=404, reason="gone"), b"")
    with patch.object(sb, "get_message_metadata", side_effect=[gone, box.live["m1"]]):
        _, left = sb.trash_batch(audit.id, 2, box.second_copy)
    assert box.trashed == ["m1"] and left == {"m0": "Gmail did not return it"}


def test_paused_refuses_before_any_change(box, settings):
    box.add(1)
    audit, _, _ = box.prepare()
    settings.CLEANUP_PAUSED = True
    with pytest.raises(CleanupPaused):
        sb.trash_batch(audit.id, 1, box.second_copy)
    with pytest.raises(CommandError):
        call_command("gmail_batch", "trash", batch=audit.id, confirm=1, second_copy=box.second_copy)
    assert box.trashed == [] and CleanupAuditLog.objects.count() == 1


def test_interrupted_run_can_be_undone_and_restored_mail_stays_out_of_the_rules(box):
    for i in range(3):
        box.add(i)
    audit, _, _ = box.prepare()
    with patch.object(sb, "trash_message", side_effect=[True, KeyboardInterrupt]), pytest.raises(KeyboardInterrupt):
        sb.trash_batch(audit.id, 3, box.second_copy)
    run = CleanupAuditLog.objects.get(dry_run=False)
    assert run.affected_gmail_ids == ["m0"] and run.status == "ERROR"
    with patch("google_gmail_backup.services_rules.gmail_service", return_value=MagicMock()), \
         patch("google_gmail_backup.services_rules.untrash_message", return_value=True):
        assert sb.undo_batch(run.id)["restored"] == 1
    m = GmailMessage.objects.get(gmail_id="m0")
    assert (m.state, m.deleted_at) == (GmailMessage.STATE_DOWNLOADED, None)


# ── Sender normalisation and rule runs ────────────────────────────────────────

@pytest.mark.django_db
def test_saving_selected_fields_keeps_the_sender_searchable():
    GmailMessage.objects.bulk_create([GmailMessage(gmail_id="a", account_email="me@test.com")])
    m = GmailMessage.objects.get(gmail_id="a")
    m.from_address = "Mum <Mum@Example.com>"
    m.save(update_fields=["from_address"])
    m.refresh_from_db()
    assert m.from_email_normalized == "mum@example.com"


@pytest.mark.django_db
@pytest.mark.parametrize("fail", [False, True])
def test_rule_run_can_be_undone_and_leaves_blank_senders_alone(fail, settings):
    settings.CLEANUP_PAUSED = False
    ProtectedSender.objects.create(email="mum@example.com")
    rule = CleanupRule.objects.create(name="r", gmail_query="", action="trash", min_age_days=1, enabled=True)
    old = timezone.now() - timedelta(days=9)
    for i, sender in enumerate(["x@example.com", "y@example.com", "mum@example.com", "z@example.com"]):
        GmailMessage.objects.create(gmail_id=f"r{i}", from_address=sender, date=old, state="VERIFIED", account_email="me@test.com")
    GmailMessage.objects.filter(gmail_id="r3").update(from_email_normalized="")
    path = "google_gmail_backup.services_rules."
    with patch(path + "gmail_service", return_value=MagicMock()), patch(path + "_notify_cleanup_executed"), \
         patch(path + "trash_message", side_effect=[True, RuntimeError("boom")] if fail else [True, True]):
        if fail:
            with pytest.raises(RuntimeError):
                apply_rule(rule, dry_run=False)
        else:
            apply_rule(rule, dry_run=False)
    audit = CleanupAuditLog.objects.get()
    assert len(audit.affected_gmail_ids) == audit.affected_count == (1 if fail else 2)
    assert set(audit.affected_gmail_ids) <= {"r0", "r1"}
    with patch(path + "gmail_service", return_value=MagicMock()), patch(path + "untrash_message", return_value=True):
        assert undo_audit_log(audit)["restored"] == audit.affected_count
