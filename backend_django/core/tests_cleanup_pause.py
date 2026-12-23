"""CLEANUP_PAUSED must stop every call that changes live Gmail or Drive content.

Both Google service factories are mocked in every test -- nothing here can reach
Google. Each path is run paused (mutating method NOT called) and unpaused (called).
"""
from io import StringIO
from unittest.mock import MagicMock, patch

import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.utils import timezone
from googleapiclient.errors import HttpError

import core.oauth  # noqa: F401 -- load it before a test mocks _load_creds, or it keeps the mock
from google_gmail_backup import restore, services_gmail, services_rules
from google_gmail_backup.models import CleanupAuditLog, CleanupRule, GmailMessage, ProtectedSender
from google_media_backup import services_google
from google_media_backup.models import DriveAsset
from google_media_backup.services_google import CLEANUP_PAUSED_MESSAGE, CleanupPaused

MUTATING = ("trash", "untrash", "delete", "modify", "insert", "batchModify", "batchDelete", "import_", "update")


@pytest.fixture
def google(settings):
    """One mock service behind every factory; credentials are never loaded."""
    settings.CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "pause-test"}}
    svc = MagicMock()
    messages = svc.users.return_value.messages.return_value
    messages.list.return_value.execute.return_value = {"messages": [{"id": "g1"}]}
    messages.insert.return_value.execute.return_value = {"id": "new"}
    messages.get.return_value.execute.return_value = {"id": "g1", "labelIds": []}
    svc.users.return_value.getProfile.return_value.execute.return_value = {
        "emailAddress": "me@test.com", "historyId": "1"}
    svc.users.return_value.labels.return_value.list.return_value.execute.return_value = {"labels": []}
    svc.users.return_value.labels.return_value.create.return_value.execute.return_value = {"id": "L1"}
    with patch.object(services_gmail, "gmail_service", return_value=svc), \
         patch.object(services_rules, "gmail_service", return_value=svc), \
         patch.object(services_google, "drive_service", return_value=svc), \
         patch.object(services_google, "_load_creds", side_effect=AssertionError("must not load credentials")), \
         patch.object(services_gmail, "_load_creds", side_effect=AssertionError("must not load credentials")):
        yield svc


def _mutations(svc):
    """Names of the mutating Google methods that were called on the mock."""
    messages, files = svc.users.return_value.messages.return_value, svc.files.return_value
    called = {m for m in MUTATING if getattr(messages, m).called or getattr(files, m).called}
    if svc.users.return_value.labels.return_value.create.called:
        called.add("labels.create")
    return called


def _gone_from_gmail(svc):
    svc.users.return_value.messages.return_value.get.return_value.execute.side_effect = HttpError(
        MagicMock(status=404, reason="Not Found"), b"{}")


@pytest.fixture
def message(sample_gmail_message, tmp_path):
    eml = tmp_path / "g1.eml"
    eml.write_bytes(b"Subject: x\r\n\r\nbody")
    return sample_gmail_message(
        gmail_id="g1", date=timezone.now() - timezone.timedelta(days=60), raw_path=str(eml),
    )


@pytest.fixture
def asset(sample_drive_asset):
    a = sample_drive_asset(drive_id="d1", state="DELETE_PENDING")
    old = timezone.now() - timezone.timedelta(days=60)
    DriveAsset.objects.filter(pk=a.pk).update(discovered_at=old, imported_at=old)
    return a


@pytest.fixture
def rule(db):
    return CleanupRule.objects.create(
        name="Old mail", gmail_query="", action=CleanupRule.ACTION_TRASH, min_age_days=30, enabled=True,
        last_dry_run_at=timezone.now(), last_dry_run_count=1,
    )


@pytest.fixture
def trash_run(db):
    return CleanupAuditLog.objects.create(
        rule_name="Old mail", action="trash", dry_run=False, status="OK", affected_gmail_ids=["g1"],
    )


@pytest.fixture
def staff(client, db):
    client.force_login(get_user_model().objects.create_superuser("staff", "s@example.com", "x"))
    return client


# ── Lowest layer: the functions that call Google ──────────────────────────────

LOW_LEVEL = {
    "trash": lambda svc, msg: services_gmail.trash_message("g1"),
    "untrash": lambda svc, msg: services_gmail.untrash_message("g1"),
    "batchModify": lambda svc, msg: services_gmail.batch_trash_messages(["g1"]),
    "batchModify ": lambda svc, msg: services_gmail.batch_modify_labels(["g1"], add_labels=["STARRED"]),
    "delete": lambda svc, msg: services_gmail.delete_message_permanent("g1"),
    "batchDelete": lambda svc, msg: services_gmail.batch_delete_messages(svc, ["g1"]),
    "modify": lambda svc, msg: services_gmail.modify_labels("g1", add_labels=["STARRED"]),
    "insert": lambda svc, msg: restore.restore_to_gmail(msg),
    "labels.create": lambda svc, msg: services_rules._get_or_create_label(svc, "Family"),
    "update": lambda svc, msg: services_google.trash_or_delete("d1"),
    "delete ": lambda svc, msg: services_google.trash_or_delete("d1", mode="hard"),
}


@pytest.mark.parametrize("name", LOW_LEVEL)
def test_low_level_refuses_only_while_paused(name, google, message, settings):
    settings.CLEANUP_PAUSED = True
    with pytest.raises(CleanupPaused):
        LOW_LEVEL[name](google, message)
    assert _mutations(google) == set()

    settings.CLEANUP_PAUSED = False
    if name == "insert":
        _gone_from_gmail(google)
    LOW_LEVEL[name](google, message)
    assert _mutations(google) == {name.strip()}


# ── HTTP APIs ─────────────────────────────────────────────────────────────────

def _json(path, body):
    return lambda c, **ids: c.post(path, data=body, content_type="application/json")


API = {
    "empty trash": (lambda c, **i: c.post("/api/gmail/ops/empty-trash?dry_run=false&skip_backup_check=true"), "batchDelete"),
    "empty trash guarded": (lambda c, **i: c.post("/api/gmail/ops/empty-trash?dry_run=false"), "batchDelete"),
    "protected senders": (lambda c, **i: c.post("/api/gmail/protected-senders/apply"), "batchModify"),
    "undo": (lambda c, **i: c.post(f"/api/gmail/audit-log/{i['run']}/undo"), "untrash"),
    "rule execute": (lambda c, **i: c.post(f"/api/gmail/rules/{i['rule']}/execute?confirm_count=1"), "trash"),
    "run all": (lambda c, **i: c.post("/api/gmail/rules/run-all?dry_run=false"), "trash"),
    "trash": (_json("/api/gmail/cleanup/trash?dry_run=false", '["g1"]'), "trash"),
    "label": (_json("/api/gmail/cleanup/label?dry_run=false",
                    '{"gmail_ids": ["g1"], "add_labels": ["STARRED"], "remove_labels": []}'), "modify"),
    "drive commit": (lambda c, **i: c.post("/api/sync/commit-delete"), "update"),
    "drive commit hard": (lambda c, **i: c.post("/api/sync/commit-delete?force=true"), "delete"),
}


@pytest.fixture
def everything(google, message, asset, rule, trash_run, monkeypatch):
    """Data every path would act on when it is not paused."""
    from google_gmail_backup.models import GmailSyncState
    monkeypatch.setenv("DRIVE_DELETE_MODE", "trash")
    monkeypatch.setenv("MIN_RETENTION_DAYS", "3")
    GmailSyncState.objects.create(email="me@test.com", total_messages=1)
    ProtectedSender.objects.create(email="family@example.com", star=True)
    return {"rule": rule.pk, "run": trash_run.pk}


@pytest.fixture
def protected_candidates(monkeypatch):
    """labels__contains is Postgres-only, so hand the sender rule its candidates directly."""
    msg = MagicMock(gmail_id="g1", from_email_normalized="family@example.com")
    objects = MagicMock()
    objects.filter.return_value.exclude.return_value = [msg]
    return lambda: patch.object(services_rules, "GmailMessage", MagicMock(objects=objects))


@pytest.mark.parametrize("name", API)
def test_api_returns_423_only_while_paused(name, staff, google, everything, protected_candidates, settings):
    post, method = API[name]
    settings.CLEANUP_PAUSED = True
    resp = post(staff, **everything)
    assert resp.status_code == 423
    assert resp.json() == {"error": CLEANUP_PAUSED_MESSAGE}
    assert google.mock_calls == []
    assert GmailMessage.objects.get(gmail_id="g1").state == "VERIFIED"
    assert DriveAsset.objects.get(drive_id="d1").state == "DELETE_PENDING"
    assert CleanupAuditLog.objects.count() == 1

    settings.CLEANUP_PAUSED = False
    if name == "protected senders":
        with protected_candidates():
            resp = post(staff, **everything)
    else:
        resp = post(staff, **everything)
    assert resp.status_code == 200, resp.content
    assert _mutations(google) == {method}


def test_drive_mark_delete_api(staff, google, sample_drive_asset, settings):
    a = sample_drive_asset(drive_id="d2", state="VERIFIED")
    settings.CLEANUP_PAUSED = True
    assert staff.post("/api/sync/mark-delete").status_code == 423
    a.refresh_from_db()
    assert a.state == "VERIFIED"
    settings.CLEANUP_PAUSED = False
    assert staff.post("/api/sync/mark-delete").json() == {"queued_for_delete": 1}


def test_dry_runs_keep_working_while_paused(staff, google, everything, settings):
    settings.CLEANUP_PAUSED = True
    assert staff.post("/api/gmail/ops/empty-trash?skip_backup_check=true").json()["trash_count"] == 1
    assert staff.post("/api/gmail/rules/run-all").status_code == 200
    assert staff.post(f"/api/gmail/rules/{everything['rule']}/dry-run").json()["would_affect"] == 1
    resp = staff.post("/api/gmail/cleanup/trash", data='["g1"]', content_type="application/json")
    assert resp.json()["would_trash"] == 1
    assert _mutations(google) == set()


# ── Celery tasks ──────────────────────────────────────────────────────────────

def test_protected_senders_task(google, everything, protected_candidates, settings):
    from google_gmail_backup.tasks import task_apply_protected_senders
    settings.CLEANUP_PAUSED = True
    assert task_apply_protected_senders.run() == {"skipped": True, "reason": "paused"}
    assert google.mock_calls == []
    settings.CLEANUP_PAUSED = False
    with protected_candidates():
        assert task_apply_protected_senders.run() == {"affected": 1}
    assert _mutations(google) == {"batchModify"}


def test_cleanup_rules_task(google, everything, settings):
    from google_gmail_backup.tasks import task_run_cleanup_rules
    settings.CLEANUP_PAUSED = True
    assert task_run_cleanup_rules.run() == {"affected": 0, "rules_run": 0}
    assert google.mock_calls == []
    settings.CLEANUP_PAUSED = False
    assert task_run_cleanup_rules.run() == {"affected": 1, "rules_run": 1}
    assert _mutations(google) == {"trash"}


def test_drive_commit_delete_task(google, everything, settings):
    from google_media_backup.tasks import task_drive_commit_delete
    settings.CLEANUP_PAUSED = True
    assert task_drive_commit_delete() == {"skipped": True, "reason": "paused"}
    assert google.mock_calls == []
    settings.CLEANUP_PAUSED = False
    assert task_drive_commit_delete()["deleted"] == 1
    assert _mutations(google) == {"update"}


# ── Management commands ───────────────────────────────────────────────────────

@pytest.mark.parametrize("argv, method", [
    (["empty_gmail_trash", "--confirm", "--skip-backup-check"], "batchDelete"),
    (["run_cleanup", "--execute", "--confirm"], "trash"),
    (["drive_pipeline", "commit-delete"], "update"),
])
def test_commands(argv, method, google, everything, settings):
    settings.CLEANUP_PAUSED = True
    out = StringIO()
    call_command(*argv, stdout=out, stderr=StringIO())
    assert CLEANUP_PAUSED_MESSAGE in out.getvalue()
    assert google.mock_calls == []

    settings.CLEANUP_PAUSED = False
    call_command(*argv, stdout=StringIO(), stderr=StringIO())
    assert _mutations(google) == {method}


def test_mark_delete_command_refuses_while_paused(google, sample_drive_asset, settings):
    a = sample_drive_asset(drive_id="d2", state="VERIFIED")
    settings.CLEANUP_PAUSED = True
    out = StringIO()
    call_command("drive_pipeline", "mark-delete", stdout=out)
    a.refresh_from_db()
    assert CLEANUP_PAUSED_MESSAGE in out.getvalue() and a.state == "VERIFIED"


def test_empty_trash_command_still_counts_while_paused(google, everything, settings):
    settings.CLEANUP_PAUSED = True
    out = StringIO()
    call_command("empty_gmail_trash", "--skip-backup-check", stdout=out)
    assert "Messages in Gmail trash: 1" in out.getvalue()
    assert _mutations(google) == set()


# ── Admin actions ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("model, action, pk_filter, before, after, method", [
    (GmailMessage, "action_trash", {"gmail_id": "g1"}, "VERIFIED", "TRASHED", "trash"),
    (GmailMessage, "action_restore_to_gmail", {"gmail_id": "g1"}, "SOFT_DELETED", "VERIFIED", "insert"),
    (DriveAsset, "action_mark_delete", {"drive_id": "d1"}, "VERIFIED", "DELETE_PENDING", None),
])
def test_admin_actions(model, action, pk_filter, before, after, method, google, everything, settings):
    model_admin = admin.site._registry[model]
    qs = model.objects.filter(**pk_filter)
    qs.update(state=before)
    pk = qs.get().pk  # a restore changes gmail_id

    settings.CLEANUP_PAUSED = True
    with patch.object(model_admin, "message_user") as message_user:
        getattr(model_admin, action)(None, qs.all())
    assert message_user.call_args.args[1] == CLEANUP_PAUSED_MESSAGE
    assert message_user.call_args.kwargs["level"] == "error"
    assert google.mock_calls == []
    assert qs.all().get().state == before

    settings.CLEANUP_PAUSED = False
    if method == "insert":
        _gone_from_gmail(google)
    with patch.object(model_admin, "message_user"):
        getattr(model_admin, action)(None, qs.all())
    assert model.objects.get(pk=pk).state == after
    assert _mutations(google) == ({method} if method else set())


# ── Ops pages ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("url, removing", [
    ("/admin/gmail/ops/", ["protected-senders/apply", "/execute?", "empty-trash?dry_run=false", "/undo"]),
    ("/admin/ops/", ["sync/mark-delete", "sync/commit-delete"]),
])
def test_ops_pages_offer_nothing_that_removes_while_paused(url, removing, staff, everything, settings, monkeypatch):
    monkeypatch.setattr("core.workspace._signed_in", lambda: True)  # for the side menu
    settings.CLEANUP_PAUSED = True
    html = staff.get(url).content.decode()
    assert "Cleanup is paused" in html
    assert [call for call in removing if call in html] == []

    settings.CLEANUP_PAUSED = False
    html = staff.get(url).content.decode()
    assert "Cleanup is paused" not in html
    assert [call for call in removing if call in html] == removing
