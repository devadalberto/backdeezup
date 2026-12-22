"""New mail must never be skipped, whatever Gmail's change history does."""
from unittest.mock import MagicMock, patch

import pytest
from googleapiclient.errors import HttpError

from google_gmail_backup import services_gmail
from google_gmail_backup.models import GmailMessage, GmailSyncState
from google_gmail_backup.sync import full_sync
from google_gmail_backup.tasks import task_gmail_incremental_sync

pytestmark = pytest.mark.django_db
ME = "me@example.com"


class Gmail:
    """A mailbox that answers like the Gmail API: pages, and historyId is always the current one."""

    def __init__(self, ids=(), history=(), history_id="900", expired=False, list_error=None):
        self.ids, self.history, self.history_id = list(ids), list(history), history_id
        self.expired, self.list_error = expired, list_error
        self.calls = []

    def service(self, *args):
        svc = MagicMock()
        users = svc.users.return_value
        users.getProfile.side_effect = lambda **k: self._reply(
            "profile", {"emailAddress": ME, "historyId": self.history_id})
        users.labels.return_value.list.side_effect = lambda **k: self._reply("labels", {"labels": []})
        users.messages.return_value.list.side_effect = self._list
        users.history.return_value.list.side_effect = self._history
        return svc

    def _reply(self, name, value):
        self.calls.append(name)
        return MagicMock(execute=MagicMock(return_value=value))

    def _page(self, items, size, token):
        start = int(token or 0)
        more = {"nextPageToken": str(start + size)} if start + size < len(items) else {}
        return items[start:start + size], more

    def _list(self, maxResults, pageToken=None, labelIds=(), **k):
        if labelIds:
            return self._reply("list by label", {})
        if self.list_error and pageToken:
            raise self.list_error
        page, more = self._page(self.ids, maxResults, pageToken)
        return self._reply("list", {"messages": [{"id": i} for i in page], **more})

    def _history(self, maxResults, pageToken=None, **k):
        if self.expired:
            raise _http(404)
        page, more = self._page(self.history, maxResults, pageToken)
        self.history_id = str(int(self.history_id) + 1)  # the mailbox keeps changing meanwhile
        return self._reply("history", {"history": page, "historyId": self.history_id, **more})


def _http(status):
    return HttpError(MagicMock(status=status, reason="x"), b"{}")


@pytest.fixture
def gmail(monkeypatch):
    def use(**kwargs):
        box = Gmail(**kwargs)
        monkeypatch.setattr(services_gmail, "gmail_service", box.service)
        return box
    return use


def _cursor():
    return GmailSyncState.objects.get(email=ME).last_history_id


def _known():
    return set(GmailMessage.objects.values_list("gmail_id", flat=True))


def test_mail_after_the_first_500_changes_is_found(gmail):
    labels = [{"labelsAdded": [{"message": {"id": f"old{i}"}, "labelIds": ["Label_1"]}]} for i in range(1200)]
    box = gmail(history=[*labels, {"messagesAdded": [{"message": {"id": "new"}}]}])
    GmailSyncState.objects.create(email=ME, last_history_id="100")
    assert task_gmail_incremental_sync()["added"] == 1
    assert _known() == {"new"} and box.calls.count("history") == 3
    assert _cursor() == "901"  # the first page's id: later changes are read again, not skipped


def test_expired_history_lists_the_mailbox_before_moving_on(gmail):
    gmail(ids=[f"m{i}" for i in range(1100)], expired=True)
    GmailSyncState.objects.create(email=ME, last_history_id="1", last_error="old")
    GmailMessage.objects.create(gmail_id="m5", account_email=ME, state="VERIFIED")
    result = task_gmail_incremental_sync()
    assert result["full_sync"] and result["added"] == 1099
    assert len(_known()) == 1100 and _cursor() == "900"
    assert GmailMessage.objects.get(gmail_id="m5").state == "VERIFIED"
    assert GmailSyncState.objects.get(email=ME).last_error == ""


def test_position_is_kept_when_the_listing_fails(gmail):
    gmail(ids=[f"m{i}" for i in range(1100)], expired=True, list_error=_http(500))
    GmailSyncState.objects.create(email=ME, last_history_id="1")
    with patch.object(task_gmail_incremental_sync, "retry", side_effect=RuntimeError("retry")) as retry, \
            pytest.raises(RuntimeError):
        task_gmail_incremental_sync()
    assert retry.call_args.kwargs["exc"].resp.status == 500
    assert _cursor() == "1"


def test_a_new_install_gets_a_position(gmail):
    box = gmail(ids=["a", "b"])
    assert task_gmail_incremental_sync()["added"] == 2
    assert _cursor() == "900"
    assert box.calls.index("list") > 0 and "history" not in box.calls


def test_partial_or_filtered_listings_do_not_set_a_position(gmail):
    gmail(ids=[f"m{i}" for i in range(1100)])
    full_sync(ME, max_pages=1)
    assert _cursor() == ""
    full_sync(ME, q="in:trash")
    assert _cursor() == ""
    full_sync(ME)
    assert _cursor() == "900"


def test_a_listing_keeps_an_existing_position(gmail):
    gmail(ids=["a"])
    GmailSyncState.objects.create(email=ME, last_history_id="100")
    full_sync(ME)
    assert _cursor() == "100"


def test_the_api_hands_a_full_listing_to_the_worker(gmail, client, django_user_model):
    gmail(expired=True)
    GmailSyncState.objects.create(email=ME, last_history_id="1")
    client.force_login(django_user_model.objects.create_user("a", password="x", is_staff=True))
    with patch("google_gmail_backup.tasks.task_gmail_incremental_sync.delay") as delay:
        reply = client.post("/api/gmail/sync/incremental").json()
    assert reply["queued"] and delay.call_count == 1 and _cursor() == "1"
