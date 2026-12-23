"""Label names and changes reach the backup, and restore puts mail back as it was.

Everything runs against a small in-memory Gmail; nothing here can reach a real account.
"""
import base64
import io
import json
from email import message_from_bytes
from email.message import EmailMessage
from unittest.mock import MagicMock

import pytest
from django.core.management import CommandError, call_command
from django.db import connection
from django.utils import timezone
from googleapiclient.errors import HttpError

from google_gmail_backup import labels, services_gmail, services_rules
from google_gmail_backup.models import CleanupAuditLog, GmailLabel, GmailMessage, GmailSyncState, ProtectedSender
from google_gmail_backup.restore import restore_to_gmail
from google_gmail_backup.tasks import task_gmail_incremental_sync
from google_media_backup.services_google import CleanupPaused

pytestmark = pytest.mark.django_db
ME = "me@example.com"


def _error(status):
    return HttpError(MagicMock(status=status, reason="x"), b"{}")


class Call:
    def __init__(self, fn):
        self.fn = fn

    def execute(self, num_retries=0):
        return self.fn()


class FakeGmail:
    """messages: id -> {"labelIds", "threadId", "raw"}. Records changes like Gmail's history does."""

    def __init__(self):
        self.labels = {i: i for i in ("INBOX", "SENT", "TRASH", "SPAM", "UNREAD", "STARRED", "CATEGORY_PROMOTIONS")}
        self.messages, self.history_log, self.writes = {}, [], []
        self.fail, self.reject_sent, self.lose_answer, self.during_list = {}, False, False, None

    def _changed(self, record):
        self.history_log.append({"id": str(len(self.history_log) + 1), **record})

    # Test helpers: what the user does in Gmail
    def add(self, gmail_id, *ids, raw=b"", thread="t"):
        self.messages[gmail_id] = {"labelIds": list(ids), "threadId": thread, "raw": raw}
        self._changed({"messagesAdded": [{"message": {"id": gmail_id}}]})

    def change(self, gmail_id, add=(), remove=()):
        m = self.messages[gmail_id]
        m["labelIds"] = [i for i in m["labelIds"] if i not in remove] + [i for i in add if i not in m["labelIds"]]
        record = {}
        if add:
            record["labelsAdded"] = [{"message": {"id": gmail_id}, "labelIds": list(add)}]
        if remove:
            record["labelsRemoved"] = [{"message": {"id": gmail_id}, "labelIds": list(remove)}]
        self._changed(record)

    def delete_label(self, label_id):
        del self.labels[label_id]
        for gmail_id, m in self.messages.items():
            if label_id in m["labelIds"]:
                self.change(gmail_id, remove=[label_id])

    def delete(self, gmail_id):
        del self.messages[gmail_id]
        self._changed({"messagesDeleted": [{"message": {"id": gmail_id}}]})

    # The API
    def users(self):
        return self

    def __call__(self, *args):
        return self

    def getProfile(self, userId):
        return Call(lambda: {"emailAddress": ME, "historyId": str(len(self.history_log) + 1)})

    def _part(self, **methods):
        def run(name, fn):
            def call(**kwargs):
                def execute():
                    if name in self.fail:
                        raise self.fail[name]
                    return fn(**kwargs)
                return Call(execute)
            return call
        return type("Part", (), {k: staticmethod(run(k, v)) for k, v in methods.items()})

    def labels_part(self):
        def create(userId, body):
            new = f"Label_new{len(self.labels)}"
            self.labels[new] = body["name"]
            self.writes.append(("create", body["name"]))
            return {"id": new, **body}
        return self._part(create=create, list=lambda userId: {"labels": [
            {"id": i, "name": n, "type": "user" if i.startswith("Label_") else "system"}
            for i, n in self.labels.items()]})

    def history(self):
        return self._part(list=self._history)

    def _history(self, startHistoryId, **k):
        return {"history": self.history_log[int(startHistoryId) - 1:], "historyId": str(len(self.history_log) + 1)}

    def threads(self):
        def get(userId, id, format):
            if not any(m["threadId"] == id for m in self.messages.values()):
                raise _error(404)
            return {"id": id}
        return self._part(get=get)

    def messages_part(self):
        return self._part(get=self._get, list=self._list, insert=self._insert,
                          modify=self._modify)

    def _live(self, gmail_id):
        if gmail_id not in self.messages:
            raise _error(404)
        return self.messages[gmail_id]

    def _get(self, userId, id, format, metadataHeaders=()):
        m = self._live(id)
        return {"id": id, "threadId": m["threadId"], "labelIds": list(m["labelIds"]), "snippet": "some text",
                "payload": {"headers": [{"name": k, "value": v} for k, v in message_from_bytes(m["raw"]).items()]},
                **({"raw": base64.urlsafe_b64encode(m["raw"]).decode().rstrip("=")} if format == "raw" else {})}

    def _list(self, userId, labelIds=(), q="", includeSpamTrash=False, **k):
        if self.during_list and labelIds and labelIds[0] not in ("TRASH", "SPAM"):
            action, self.during_list = self.during_list, None
            action()
        ids = [i for i, m in self.messages.items()
               if set(labelIds) <= set(m["labelIds"])
               and (includeSpamTrash or not {"TRASH", "SPAM"} & set(m["labelIds"]))
               and (not q or q.removeprefix("rfc822msgid:").encode() in m["raw"])]
        return {"messages": [{"id": i} for i in ids]} if ids else {}

    def _insert(self, userId, body, internalDateSource, media_body):
        self.writes.append(("insert", tuple(body["labelIds"]), internalDateSource, body.get("threadId")))
        if self.reject_sent and "SENT" in body["labelIds"]:
            raise _error(400)
        new = f"new{len(self.messages)}"
        self.add(new, *body["labelIds"], raw=media_body.getbytes(0, media_body.size()),
                 thread=body.get("threadId", "fresh"))
        if self.lose_answer:
            raise TimeoutError("timed out")
        return {"id": new, "threadId": self.messages[new]["threadId"], "labelIds": body["labelIds"]}

    def _modify(self, userId, id, body):
        self.writes.append(("modify", tuple(body["addLabelIds"]), tuple(body["removeLabelIds"])))
        self._live(id)
        self.change(id, body["addLabelIds"], body["removeLabelIds"])
        return {"id": id, "labelIds": list(self.messages[id]["labelIds"])}


class Service:
    """users().messages() and users().labels() are methods in the API but data in FakeGmail."""

    def __init__(self, box):
        self.box = box

    def users(self):
        box = self.box
        return type("Users", (), {
            "messages": staticmethod(box.messages_part), "labels": staticmethod(box.labels_part),
            "history": staticmethod(box.history), "threads": staticmethod(box.threads),
            "getProfile": staticmethod(box.getProfile)})


@pytest.fixture
def gmail(monkeypatch, settings, tmp_path):
    settings.CLEANUP_PAUSED = False
    settings.MEDIA_ROOT = str(tmp_path)
    (tmp_path / "gmail").mkdir()
    box = FakeGmail()
    box.labels |= {"Label_1": "4-Work", "Label_2": "4-Work/Jobs", "Label_3": "5-Records"}
    monkeypatch.setattr(services_gmail, "gmail_service", lambda *a: Service(box))
    return box


def _raw(message_id="<abc@mail.example>"):
    m = EmailMessage()
    m["Subject"], m["From"], m["Date"] = "Hello", "Ann <ann@example.com>", "Mon, 04 May 2015 10:00:00 +0000"
    if message_id:
        m["Message-ID"] = message_id
    m.set_content("hi")
    return m.as_bytes()


@pytest.fixture
def save(gmail, tmp_path):
    """A message that is in Gmail and saved here with the same labels."""
    def make(gmail_id, *ids, raw=None, stored=None, **fields):
        raw = _raw(f"<{gmail_id}@mail.example>") if raw is None else raw
        gmail.add(gmail_id, *ids, raw=raw)
        path = tmp_path / "gmail" / f"{gmail_id}.eml"
        path.write_bytes(raw)
        return GmailMessage.objects.create(**{
            "gmail_id": gmail_id, "thread_id": "t", "account_email": ME, "raw_path": str(path),
            "labels": list(ids) if stored is None else stored, "state": "VERIFIED", "subject": "Hello",
            "sha256": services_gmail.sha256_bytes(raw), "date": timezone.now(), **fields})
    return make


def _position(box, **fields):
    return GmailSyncState.objects.create(**{
        "email": ME, "last_history_id": str(len(box.history_log) + 1), "labels_synced_at": timezone.now(), **fields})


def _labels(gmail_id):
    return set(GmailMessage.objects.get(gmail_id=gmail_id).labels)


# ── Sync ─────────────────────────────────────────────────────────────────────

def test_label_changes_reach_saved_mail(gmail, save):
    save("a", "INBOX", "UNREAD")
    save("b", "INBOX")
    _position(gmail)
    gmail.change("a", add=["Label_2"], remove=["UNREAD"])
    gmail.change("a", add=["Label_3"])
    gmail.change("a", remove=["Label_3"])
    gmail.change("b", remove=["INBOX"])
    gmail.change("b", add=["INBOX"])
    result = task_gmail_incremental_sync()
    assert _labels("a") == {"INBOX", "Label_2"} and _labels("b") == {"INBOX"}
    assert result["relabeled"] == 5 and gmail.writes == []
    assert labels.names()["Label_2"] == "4-Work/Jobs"


def test_renamed_and_deleted_labels(gmail, save):
    save("a", "Label_1", "Label_3")
    _position(gmail)
    task_gmail_incremental_sync()
    gmail.labels["Label_1"] = "Office"
    gmail.delete_label("Label_3")
    task_gmail_incremental_sync()
    assert _labels("a") == {"Label_1", "Label_3"}  # a deleted label is still known here
    assert labels.names()["Label_1"] == "Office" and labels.names()["Label_3"] == "5-Records (deleted in Gmail)"
    labels.catch_up(ME)
    assert _labels("a") == {"Label_1", "Label_3"}


def test_trashing_remembers_the_labels_from_before(gmail, save):
    save("a", "INBOX", "Label_1")
    save("b", "INBOX", state="TRASHED")  # trashed with the app's own button
    _position(gmail)
    for gmail_id in "ab":
        gmail.change(gmail_id, add=["TRASH"], remove=["INBOX"])
    task_gmail_incremental_sync()
    a, b = (GmailMessage.objects.get(gmail_id=i) for i in "ab")
    assert a.state == "SOFT_DELETED" and a.metadata_snapshot["labels"] == ["INBOX", "Label_1"]
    assert b.state == "TRASHED" and b.metadata_snapshot["labels"] == ["INBOX"]
    gmail.change("b", add=["INBOX"], remove=["TRASH"])
    gmail.delete("a")
    task_gmail_incremental_sync()
    a, b = (GmailMessage.objects.get(gmail_id=i) for i in "ab")
    assert a.state == "DELETED" and a.metadata_snapshot["labels"] == ["INBOX", "Label_1"]
    assert b.state == "VERIFIED" and b.labels == ["INBOX"] and b.metadata_snapshot == {}


def test_mail_trashed_before_its_download_gets_its_labels_later(gmail, save):
    m = save("a", "Label_1", stored=[], state="DISCOVERED")
    _position(gmail)
    gmail.change("a", add=["TRASH"])
    task_gmail_incremental_sync()
    m.refresh_from_db()
    assert m.metadata_snapshot == {}
    GmailMessage.objects.update(state="VERIFIED", labels=["Label_1", "TRASH"])  # the download
    gmail.delete("a")
    task_gmail_incremental_sync()
    m.refresh_from_db()
    assert restore_to_gmail(m)[0] and gmail.writes[0][1] == ("Label_1",)


def test_a_record_from_an_earlier_removal_is_replaced(gmail, save):
    save("a", "Label_3", metadata_snapshot={"labels": ["INBOX", "Label_1"]})
    save("b", "Label_3", metadata_snapshot={"labels": ["INBOX", "Label_1"]})
    _position(gmail)
    gmail.change("a", add=["TRASH"])
    gmail.delete("b")
    task_gmail_incremental_sync()
    assert [m.metadata_snapshot["labels"] for m in GmailMessage.objects.all()] == [["Label_3"]] * 2


def test_undo_clears_the_record_and_protecting_a_sender_keeps_labels(gmail, save, monkeypatch):
    m = save("a", "INBOX", "Label_1", state="TRASHED", metadata_snapshot={"labels": ["INBOX"]},
             from_address="Ann <ann@example.com>")
    monkeypatch.setattr(services_rules, "gmail_service", lambda: MagicMock())
    monkeypatch.setattr(services_rules, "untrash_message", lambda i: True)
    monkeypatch.setattr(services_rules, "batch_modify_labels", lambda *a, **k: True)
    services_rules.undo_audit_log(CleanupAuditLog.objects.create(
        rule_name="x", action="trash", dry_run=False, status="OK", affected_gmail_ids=["a"]))
    m.refresh_from_db()
    assert m.state == "VERIFIED" and m.metadata_snapshot == {}
    if connection.vendor == "postgresql":  # the task's query needs it
        ProtectedSender.objects.create(email="ann@example.com", star=True)
        services_rules.apply_protected_sender_rules()
        assert _labels("a") == {"INBOX", "Label_1", "STARRED"}


# ── Catch-up ─────────────────────────────────────────────────────────────────

def test_catch_up_runs_once_and_corrects_old_labels(gmail, save):
    save("a", "INBOX", "Label_2", stored=["INBOX", "UNREAD"])
    save("b", stored=["INBOX"])  # archived since, and has no label at all
    save("same", "SENT")
    save("trash", "TRASH", stored=["INBOX"], state="SOFT_DELETED")
    save("gone", stored=["Label_1"], state="DELETED")
    del gmail.messages["gone"]
    save("old", "INBOX", stored=["INBOX", "Label_99"])  # deleted before names were ever saved
    _position(gmail, labels_synced_at=None)
    assert task_gmail_incremental_sync()["labels_corrected"] == 2
    assert _labels("a") == {"INBOX", "Label_2"} and _labels("b") == set() and _labels("same") == {"SENT"}
    assert _labels("trash") == {"INBOX", "TRASH"} and _labels("gone") == {"Label_1"} and _labels("old") == {"INBOX", "Label_99"}
    assert "labels_corrected" not in task_gmail_incremental_sync()
    assert gmail.writes == []


def test_mail_trashed_during_the_catch_up_keeps_its_labels(gmail, save):
    save("a", "INBOX", "Label_1")
    save("b", "INBOX", "Label_1")
    _position(gmail, labels_synced_at=None)
    gmail.during_list = lambda: gmail.change("a", add=["TRASH"], remove=["INBOX"])
    task_gmail_incremental_sync()
    assert _labels("a") == {"INBOX", "Label_1"}
    task_gmail_incremental_sync()
    assert GmailMessage.objects.get(gmail_id="a").metadata_snapshot["labels"] == ["INBOX", "Label_1"]


def test_a_failing_catch_up_loses_nothing(gmail, save, monkeypatch):
    save("a", "INBOX", stored=["UNREAD"])
    _position(gmail, labels_synced_at=None)
    gmail.add("new", "INBOX")
    gmail.fail["list"] = _error(404)
    monkeypatch.setattr("google_gmail_backup.removals.check_trash_and_spam", lambda e: 0)
    real = labels.refresh_labels
    calls = []
    monkeypatch.setattr(labels, "refresh_labels", lambda e: calls.append(e) or {"INBOX"})
    monkeypatch.setattr("google_gmail_backup.sync.refresh_labels", lambda e: {"INBOX"})
    monkeypatch.setattr(services_gmail, "list_history", lambda *a, **k: (gmail.history_log[1:], "3"))
    monkeypatch.setattr(task_gmail_incremental_sync, "retry", lambda **k: RuntimeError("retry"))
    with pytest.raises(RuntimeError):
        task_gmail_incremental_sync()
    state = GmailSyncState.objects.get()
    assert calls and GmailMessage.objects.filter(gmail_id="new").exists() and state.last_history_id == "3"
    assert state.labels_synced_at is None and _labels("a") == {"UNREAD"}
    gmail.fail.clear()
    monkeypatch.setattr(labels, "refresh_labels", real)
    call_command("gmail_pipeline", "labels", stdout=io.StringIO())
    assert _labels("a") == {"INBOX"}


# ── Restore ──────────────────────────────────────────────────────────────────

def _saved_names():
    labels.refresh_labels(ME)


def test_gone_mail_comes_back_with_its_date_and_labels(gmail, save):
    m = save("a", "INBOX", "Label_2", "UNREAD")
    save("reply", "SENT")
    _position(gmail)
    gmail.change("a", add=["TRASH"], remove=["INBOX"])
    gmail.delete("a")
    task_gmail_incremental_sync()
    m.refresh_from_db()
    assert restore_to_gmail(m) == (True, "Uploaded again")
    assert gmail.writes == [("insert", ("INBOX", "Label_2", "UNREAD"), "dateHeader", "t")]
    m.refresh_from_db()
    assert m.gmail_id != "a" and m.state == "VERIFIED" and m.metadata_snapshot == {} and m.deleted_at is None
    task_gmail_incremental_sync()  # the upload shows up as new mail
    assert GmailMessage.objects.count() == 2
    assert restore_to_gmail(m) == (True, "Already in Gmail, left as it is") and len(gmail.writes) == 1


def test_archived_mail_does_not_return_to_the_inbox(gmail, save):
    m = save("a", "Label_1")
    gmail.delete("a")
    assert restore_to_gmail(m)[0]
    assert gmail.writes == [("insert", ("Label_1",), "dateHeader", None)]


def test_trashed_mail_is_taken_out_of_the_trash(gmail, save):
    m = save("a", "Label_1")
    gmail.change("a", add=["TRASH"], remove=["Label_1"])
    m.state = "SOFT_DELETED"
    assert restore_to_gmail(m) == (True, "Taken out of the trash")
    assert gmail.messages["a"]["labelIds"] == ["Label_1"] and _labels("a") == {"Label_1"}
    assert gmail.writes == [("modify", ("Label_1",), ("TRASH",))]


def test_a_copy_already_in_gmail_is_used_instead_of_a_second_upload(gmail, save):
    raw = _raw()
    m = save("a", "INBOX", raw=raw)
    gmail.delete("a")
    gmail.add("copy", "Label_1", raw=raw)
    GmailMessage.objects.create(gmail_id="copy", account_email=ME)  # sync saw it, not downloaded yet
    assert restore_to_gmail(m)[0] and gmail.writes == []
    m.refresh_from_db()
    assert m.gmail_id == "copy" and GmailMessage.objects.count() == 1


def test_a_copy_saved_separately_is_left_alone(gmail, save):
    raw = _raw()
    m = save("a", "INBOX", raw=raw)
    save("copy", "INBOX", raw=raw)
    gmail.delete("a")
    ok, text = restore_to_gmail(m)
    assert not ok and "another copy" in text and gmail.writes == [] and GmailMessage.objects.count() == 2


def test_a_different_mail_with_the_same_id_is_not_mistaken_for_it(gmail, save):
    m = save("a", "INBOX", raw=_raw())
    gmail.delete("a")
    gmail.add("other", "Label_1", raw=_raw().replace(b"hi", b"something else"))
    GmailMessage.objects.create(gmail_id="other", account_email=ME)
    assert restore_to_gmail(m) == (True, "Uploaded again")
    assert GmailMessage.objects.filter(gmail_id="other", raw_path="").exists()


def test_the_same_mail_with_other_headers_is_not_uploaded_or_forgotten(gmail, save):
    m = save("a", "INBOX", raw=_raw())
    gmail.delete("a")
    gmail.add("list", "Label_1", raw=b"Received: by list\n" + _raw())
    GmailMessage.objects.create(gmail_id="list", account_email=ME)
    ok, text = restore_to_gmail(m)
    assert not ok and "other delivery details" in text and gmail.writes == []
    assert GmailMessage.objects.filter(gmail_id="list", raw_path="").exists()


@pytest.mark.parametrize("message_id", ["<abc@mail.example>", None])
def test_an_upload_without_an_answer_is_not_repeated(gmail, save, message_id):
    m = save("a", "Label_1", raw=_raw(message_id))
    gmail.delete("a")
    gmail.lose_answer = True
    assert not restore_to_gmail(m)[0]
    new = gmail.messages.pop("new0")  # Gmail's search doesn't find it yet
    gmail.lose_answer = False
    m.refresh_from_db()
    assert "may have worked" in restore_to_gmail(m)[1]
    gmail.messages["new0"] = new
    assert restore_to_gmail(m)[0] is bool(message_id)
    assert len(gmail.writes) == 1 and m.metadata_snapshot == ({} if message_id else m.metadata_snapshot)


def test_a_refused_upload_can_be_tried_again(gmail, save):
    m = save("a", "Label_1")
    gmail.delete("a")
    gmail.fail["insert"] = _error(403)
    assert not restore_to_gmail(m)[0]
    gmail.fail.clear()
    assert restore_to_gmail(m) == (True, "Uploaded again")


def test_a_failed_untrash_can_be_tried_again(gmail, save):
    m = save("a", "INBOX", "Label_1")
    gmail.change("a", add=["TRASH"], remove=["INBOX", "Label_1"])
    gmail.fail["modify"] = _error(503)
    assert not restore_to_gmail(m)[0]
    gmail.fail.clear()
    assert restore_to_gmail(m)[0] and _labels("a") == {"INBOX", "Label_1"}


def test_mail_from_another_account_is_refused(gmail, save):
    m = save("a", "INBOX", account_email="old@example.com")
    gmail.delete("a")
    ok, text = restore_to_gmail(m)
    assert not ok and "old@example.com" in text and gmail.writes == []


def test_deleted_labels_are_made_again_with_their_parents(gmail, save):
    m = save("a", "Label_1", "Label_2", "Label_77")
    _saved_names()
    gmail.delete("a")
    del gmail.labels["Label_1"], gmail.labels["Label_2"]
    gmail.labels["Label_8"] = "4-work"  # made again by hand
    ok, text = restore_to_gmail(m)
    assert ok and text == "Uploaded again; 1 label(s) could not be put back"
    assert gmail.writes[0] == ("create", "4-Work/Jobs") and len(gmail.writes) == 2
    assert [gmail.labels[i] for i in gmail.writes[1][1]] == ["4-work", "4-Work/Jobs"]


def test_sent_mail_is_restored_even_if_gmail_refuses_the_label(gmail, save):
    m = save("a", "SENT", "Label_1")
    gmail.delete("a")
    gmail.reject_sent = True
    assert restore_to_gmail(m)[0]
    assert [w[1] for w in gmail.writes] == [("SENT", "Label_1"), ("Label_1",)]


@pytest.mark.parametrize("message_id", [None, "<two words>", '<a"b>'])
def test_mail_without_a_usable_message_id_can_be_restored(gmail, save, message_id):
    m = save("a", "INBOX", raw=_raw(message_id))
    gmail.delete("a")
    assert restore_to_gmail(m)[0] and [w[0] for w in gmail.writes] == ["insert"]


def test_restore_refuses_when_it_cannot_be_sure(gmail, save, settings):
    m = save("a", "INBOX")
    gmail.delete("a")
    gmail.fail["get"] = _error(500)
    assert not restore_to_gmail(m)[0]
    gmail.fail.clear()
    with open(m.raw_path, "ab") as f:
        f.write(b"changed")
    assert "has changed" in restore_to_gmail(m)[1]
    m.raw_path = ""
    assert not restore_to_gmail(m)[0]
    settings.CLEANUP_PAUSED = True
    with pytest.raises(CleanupPaused):
        restore_to_gmail(m)
    assert gmail.writes == []


# ── Showing labels ───────────────────────────────────────────────────────────

def _mail(*args):
    out = io.StringIO()
    call_command("mail", *args, stdout=out, stderr=io.StringIO())
    return out.getvalue()


def test_labels_in_the_command_and_the_pages(gmail, save, client, django_user_model):
    a = save("a", "INBOX", "Label_2")
    save("b", "Label_1")
    save("c", "Label_3")
    _saved_names()
    GmailLabel.objects.filter(label_id="Label_3").update(deleted_at=timezone.now())

    def ids(label):
        return [r["id"] for r in json.loads(_mail("search", "--label", label, "--json"))["results"]]
    assert sorted(ids("4-work")) == ["a", "b"] and ids("4-Work/Jobs") == ids("Label_2") == ids("inbox") == ["a"]
    with pytest.raises(CommandError):
        ids("nope")
    found = json.loads(_mail("read", "a", "--json"))
    assert found["labels"] == ["Inbox", "4-Work/Jobs"] and found["label_ids"] == ["INBOX", "Label_2"]
    assert "Labels: Inbox, 4-Work/Jobs" in _mail("read", "a")
    assert [(x["name"], x["messages"], x["deleted_in_gmail"]) for x in json.loads(_mail("labels", "--json"))["labels"]] \
        == [("4-Work", 1, False), ("4-Work/Jobs", 1, False), ("5-Records", 1, True)]

    client.force_login(django_user_model.objects.create_user("s", password="x", is_staff=True))
    page = client.get("/mail/?folder=Label_1")
    assert {m.gmail_id for m in page.context["page_obj"]} == {"a", "b"}
    assert '<span class="tag">4-Work/Jobs</span>' in page.content.decode()
    assert "5-Records (deleted in Gmail)" in page.content.decode()
    assert '<span class="tag">Inbox</span>' in client.get(f"/mail/{a.pk}/").content.decode()
