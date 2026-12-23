# ruff: noqa: F811 - pytest fixtures are used by naming them as arguments
"""Trashed mail is saved, spam only logged, and every removal is recorded with who did it.

Uses the in-memory Gmail from tests_labels; nothing here can reach a real account.
"""
import io
import json
from importlib import import_module

import pytest
from django.apps import apps
from django.core.management import call_command
from django.utils import timezone

from google_gmail_backup import services_gmail
from google_gmail_backup.management.commands import gmail_pipeline
from google_gmail_backup.models import GmailEvent, GmailMessage, GmailSyncState
from google_gmail_backup.restore import restore_to_gmail
from google_gmail_backup.tasks import task_gmail_incremental_sync as sync
from google_gmail_backup.tests_labels import ME, _error, _position, _raw, gmail, save  # noqa: F401

pytestmark = pytest.mark.django_db


def start(box, **fields):
    return _position(box, **{"removals_checked_at": timezone.now(), **fields})


def events(gmail_id):
    return [(e.kind, e.source) for e in GmailEvent.objects.filter(message__gmail_id=gmail_id).order_by("pk")]


@pytest.fixture
def download(monkeypatch):
    """The real download step, on this thread so that it shares the test's transaction."""
    class Now:
        def __init__(self, max_workers):
            pass

        __enter__ = lambda self: self  # noqa: E731
        __exit__ = lambda self, *a: None  # noqa: E731

        def submit(self, fn, arg):
            from concurrent.futures import Future
            future = Future()
            future.set_result(fn(arg))
            return future

    monkeypatch.setattr("concurrent.futures.ThreadPoolExecutor", Now)
    monkeypatch.setattr("django.db.close_old_connections", lambda: None)
    return lambda: gmail_pipeline.Command(stdout=io.StringIO(), stderr=io.StringIO())._download(100)


def get(gmail_id):
    return GmailMessage.objects.get(gmail_id=gmail_id)


def test_mail_trashed_on_arrival_is_saved_in_full(gmail, download):
    start(gmail)
    gmail.add("a", "TRASH", "Label_1", raw=_raw())
    sync()
    download()
    m = get("a")
    assert m.raw_path and m.sha256 and m.state == "SOFT_DELETED" and m.metadata_snapshot["labels"] == ["TRASH", "Label_1"]
    sync()
    assert events("a") == [("TRASHED", "GMAIL")] and gmail.writes == []


def test_spam_is_logged_without_its_content(gmail, download, tmp_path):
    start(gmail)
    gmail.add("a", "SPAM", raw=_raw())
    sync()
    download()
    m = get("a")
    assert (m.state, m.subject, m.from_address, m.rfc_message_id) == (
        "SPAM", "Hello", "Ann <ann@example.com>", "<abc@mail.example>")
    assert m.date.year == 2015 and m.to_address == "" and m.raw_path == "" and m.snippet == "" and not m.has_attachments
    assert not list((tmp_path / "gmail").rglob("*.eml"))
    sync()
    download()
    assert events("a") == [("SPAM", "GMAIL")] and GmailSyncState.objects.get().total_messages == 0

    gmail.change("a", add=["INBOX"], remove=["SPAM"])
    sync()
    download()
    m = get("a")
    assert m.state == "DOWNLOADED" and m.raw_path and m.labels == ["INBOX"]
    assert events("a") == [("SPAM", "GMAIL"), ("NOT_SPAM", "GMAIL")]


def test_spam_that_is_deleted_stays_a_log_entry(gmail, download):
    start(gmail)
    for i in "ab":
        gmail.add(i, "SPAM", raw=_raw())
    sync()
    download()
    gmail.change("a", add=["TRASH"], remove=["SPAM"])
    gmail.delete("b")
    sync()
    download()
    assert get("a").state == get("b").state == "SPAM" and not get("a").raw_path
    assert events("a") == [("SPAM", "GMAIL"), ("TRASHED", "GMAIL")]
    assert events("b") == [("SPAM", "GMAIL"), ("DELETED", "GMAIL")]


def test_saved_mail_that_goes_to_spam_keeps_its_file(gmail, save):
    m = save("a", "INBOX")
    start(gmail)
    gmail.change("a", add=["SPAM"], remove=["INBOX"])
    sync()
    gmail.delete("a")
    sync()
    path = m.raw_path
    m.refresh_from_db()
    assert m.raw_path == path and m.state == "DELETED" and [k for k, _ in events("a")] == ["SPAM", "DELETED"]


def test_who_did_it_is_told_apart(gmail, save, monkeypatch):
    for i in ("mine", "ours", "undone"):
        save(i, "INBOX")
    start(gmail)

    part = gmail.messages_part
    monkeypatch.setattr(gmail, "messages_part", lambda: _with(part(), gmail))
    gmail.change("mine", add=["TRASH"], remove=["INBOX"])
    services_gmail.trash_message("ours")
    services_gmail.trash_message("undone")
    services_gmail.untrash_message("undone")
    sync()
    assert events("mine") == [("TRASHED", "GMAIL")] and events("ours") == [("TRASHED", "BACKDEEZUP")]
    assert events("undone") == [("TRASHED", "BACKDEEZUP"), ("RESTORED", "BACKDEEZUP")]

    gmail.change("undone", add=["TRASH"])  # now by hand
    gmail.delete("ours")
    sync()
    assert events("undone")[2:] == [("TRASHED", "GMAIL")]
    assert events("ours") == [("TRASHED", "BACKDEEZUP"), ("DELETED", "GMAIL")]


def _with(part, box):
    from google_gmail_backup.tests_labels import Call
    part.trash = staticmethod(lambda userId, id: Call(lambda: box.change(id, add=["TRASH"], remove=["INBOX"])))
    part.untrash = staticmethod(lambda userId, id: Call(lambda: box.change(id, add=["INBOX"], remove=["TRASH"])))
    return part


def test_reading_the_same_history_again_adds_nothing(gmail, save):
    save("a", "INBOX")
    state = start(gmail)
    for _ in range(2):
        gmail.change("a", add=["TRASH"], remove=["INBOX"])
        gmail.change("a", add=["INBOX"], remove=["TRASH"])
    gmail.delete("a")
    for _ in range(2):
        GmailSyncState.objects.update(last_history_id=state.last_history_id)
        sync()
    assert [k for k, _ in events("a")] == ["TRASHED", "RESTORED", "TRASHED", "RESTORED", "DELETED"]


def test_first_check_finds_what_was_missed(gmail, save):
    save("live", "INBOX")
    save("gone", "INBOX")
    save("trashed", "TRASH", stored=["INBOX"])
    del gmail.messages["gone"]
    gmail.add("old spam", "SPAM", raw=_raw())
    start(gmail, removals_checked_at=None)
    assert sync()["deleted"] == 1
    assert get("gone").state == "DELETED" and get("gone").raw_path and get("live").state == "VERIFIED"
    assert get("trashed").state == "SOFT_DELETED" and get("trashed").metadata_snapshot["labels"] == ["INBOX"]
    assert set(GmailEvent.objects.values_list("message__gmail_id", "kind", "late")) == {
        ("gone", "DELETED", True), ("trashed", "TRASHED", True), ("old spam", "SPAM", True)}
    sync()
    assert GmailEvent.objects.count() == 3 and gmail.writes == []


def test_an_error_is_not_taken_for_a_deletion(gmail, save, monkeypatch):
    save("a", "INBOX")
    del gmail.messages["a"]
    start(gmail, removals_checked_at=None)
    gmail.fail["get"] = _error(500)
    monkeypatch.setattr(sync, "retry", lambda **k: RuntimeError("retry"))
    with pytest.raises(RuntimeError):
        sync()
    assert get("a").state == "VERIFIED" and GmailSyncState.objects.get().removals_checked_at is None


def test_restore_is_logged_as_ours(gmail, save):
    m = save("a", "Label_1")
    start(gmail)
    gmail.change("a", add=["TRASH"])
    sync()
    m.refresh_from_db()
    assert restore_to_gmail(m)[0]
    sync()
    assert events("a") == [("TRASHED", "GMAIL"), ("RESTORED", "BACKDEEZUP")]


def test_earlier_removals_start_the_log():
    day = timezone.now() - timezone.timedelta(days=9)
    for i, (state, source) in enumerate((
            ("TRASHED", ""), ("SOFT_DELETED", "gmail_user"), ("SOFT_DELETED", "gmail_sync"), ("DELETED", "cleanup_rule"),
            ("VERIFIED", ""))):
        GmailMessage.objects.create(gmail_id=str(i), account_email=ME, state=state, deletion_source=source, deleted_at=day)
    import_module("google_gmail_backup.migrations.0017_removals").log_earlier_removals(apps, None)
    assert [events(str(i)) for i in range(5)] == [
        [("TRASHED", "BACKDEEZUP")], [("TRASHED", "GMAIL")], [("DELETED", "GMAIL")],
        [("TRASHED", "BACKDEEZUP"), ("DELETED", "GMAIL")], []]
    assert GmailEvent.objects.filter(at=day).count() == 4


def test_removals_in_the_command_and_the_pages(gmail, save, download, client, django_user_model):
    m = save("a", "INBOX")
    start(gmail)
    gmail.change("a", add=["TRASH"], remove=["INBOX"])
    gmail.add("s", "SPAM", raw=_raw("<x@y>").replace(b"Hello", b"<script>bad()</script>"))
    sync()
    download()

    def run(*args):
        out = io.StringIO()
        call_command("mail", "removed", *args, stdout=out)
        return out.getvalue()
    found = json.loads(run("--json"))
    assert found["total"] == 2
    spam = json.loads(run("--what", "spam", "--by", "gmail", "--json"))["results"]
    assert [(r["id"], r["message_id"], r["saved"]) for r in spam] == [("s", "<x@y>", False)]
    assert "Moved to the trash by You or Gmail" in run() and "content not saved" in run()
    assert json.loads(run("--before", "2020-01-01", "--json"))["total"] == 0

    assert client.get("/mail/removed/").status_code == 302
    client.force_login(django_user_model.objects.create_superuser("s", "s@example.com", "x"))
    html = client.get("/mail/removed/").content.decode()
    assert "Went to spam" in html and "<script>bad" not in html and f"/mail/{m.pk}/" in html
    assert "Hello" not in client.get("/mail/removed/?what=SPAM&by=GMAIL").content.decode()
    assert "Moved to the trash by You or Gmail" in client.get(f"/mail/{m.pk}/").content.decode()
    assert client.get(f"/mail/{get('s').pk}/").status_code == 404


def test_changes_missed_while_history_expired_are_found(gmail, save, download, monkeypatch):
    save("back", "INBOX")
    start(gmail)
    gmail.change("back", add=["TRASH"], remove=["INBOX"])
    gmail.add("ham", "SPAM", raw=_raw())
    gmail.add("late ham", "SPAM", "TRASH", raw=_raw())
    sync()
    download()
    assert get("back").state == "SOFT_DELETED" and get("ham").state == "SPAM"
    gmail.change("back", add=["INBOX"], remove=["TRASH"])
    gmail.change("ham", add=["INBOX"], remove=["SPAM"])
    gmail.change("late ham", add=["INBOX"], remove=["SPAM", "TRASH"])
    real = gmail.history
    monkeypatch.setattr(gmail, "history", lambda: gmail._part(list=_expired))
    sync()
    monkeypatch.setattr(gmail, "history", real)
    download()
    assert get("back").state == "VERIFIED" and get("back").labels == ["INBOX"]
    assert events("back") == [("TRASHED", "GMAIL"), ("RESTORED", "GMAIL")]
    for i in ("ham", "late ham"):
        assert get(i).raw_path and get(i).labels == ["INBOX"] and events(i)[-1] == ("NOT_SPAM", "GMAIL")


def _expired(**kwargs):
    raise _error(404)


def test_something_done_by_hand_before_ours_adds_no_duplicate(gmail, save, monkeypatch):
    save("a", "INBOX")
    start(gmail)
    part = gmail.messages_part
    monkeypatch.setattr(gmail, "messages_part", lambda: _with(part(), gmail))
    gmail.change("a", add=["SPAM"], remove=["INBOX"])
    services_gmail.trash_message("a")
    sync()
    sync()
    assert sorted(events("a")) == [("SPAM", "GMAIL"), ("TRASHED", "BACKDEEZUP")]


@pytest.mark.parametrize("message_id", ["<abc@mail.example>", None])
def test_spam_content_is_never_saved_whatever_the_timing(gmail, download, message_id):
    start(gmail)
    gmail.add("back in spam", "SPAM", raw=_raw(message_id))
    sync()
    download()
    gmail.change("back in spam", remove=["SPAM"])
    sync()
    gmail.change("back in spam", add=["SPAM"])
    gmail.add("trashed", "SPAM", raw=_raw(message_id))
    sync()
    gmail.change("trashed", add=["TRASH"], remove=["SPAM"])  # before its details were fetched
    sync()
    download()
    for i in ("back in spam", "trashed"):
        assert get(i).state == "SPAM" and get(i).subject == "Hello" and get(i).raw_path == ""


def test_a_404_in_the_message_id_is_not_a_deletion(gmail, download):
    start(gmail)
    gmail.add("18c404aa", "INBOX", raw=_raw())
    sync()
    error = _error(429)
    error.uri = "https://gmail.example/messages/18c404aa"
    gmail.fail["get"] = error
    assert "404" in str(error)
    download()
    assert get("18c404aa").state == "DISCOVERED" and events("18c404aa") == []
    gmail.fail.clear()
    download()
    assert get("18c404aa").raw_path


def test_mail_wrongly_marked_as_gone_is_downloaded_after_all(gmail, download):
    gmail.add("a", "INBOX", raw=_raw())
    GmailMessage.objects.create(gmail_id="a", account_email=ME, state="SOFT_DELETED", deletion_source="gmail_404_on_download")
    start(gmail, removals_checked_at=None)
    sync()
    download()
    assert get("a").state == "DOWNLOADED" and get("a").raw_path


def test_mail_never_seen_is_not_logged_as_deleted(gmail):
    start(gmail)
    gmail.add("draft", "DRAFT")
    gmail.delete("draft")
    sync()
    assert get("draft").state == "DELETED" and events("draft") == []


def test_spam_saved_before_this_existed_is_logged_and_kept(gmail, save):
    m = save("a", "SPAM")
    start(gmail)
    sync()
    sync()
    assert events("a") == [("SPAM", "GMAIL")] and get("a").raw_path == m.raw_path and get("a").state == "VERIFIED"
