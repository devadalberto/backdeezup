"""Spam senders: updating the lists, finding their senders, the owner's choices, and the label in Gmail. Both are fakes."""
from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from google_gmail_backup import spam, tasks
from google_gmail_backup.models import GmailLabel, GmailMessage, ProtectedSender, SpamList, SpamSender

pytestmark = pytest.mark.django_db
SCAM = "Deals <win@mail.scam.example>"


class Site:
    """One web address with a list, that answers like a real one."""

    def __init__(self):
        self.text, self.status, self.asked = "scam.example\nother.example\n", 200, []

    def get(self, url, headers, timeout, stream):
        self.asked.append(url)
        etag = f'"{hash(self.text)}"'
        status = 304 if headers.get("If-None-Match") == etag else self.status
        answer = MagicMock(status_code=status, headers={"ETag": etag}, iter_content=lambda n: [self.text.encode()])
        answer.__enter__.return_value = answer
        return answer


@pytest.fixture
def site(monkeypatch):
    site = Site()
    monkeypatch.setattr(spam, "SOURCES", {"test": spam.Source("test", "Test list", "https://lists.example/a", "https://lists.example", "MIT", "")})
    monkeypatch.setattr("requests.get", site.get)
    return site


@pytest.fixture
def gmail(settings, monkeypatch):
    settings.SPAM_TAG_ENABLED, settings.CLEANUP_PAUSED = True, True
    calls = []

    class Fake:
        def users(self):
            return self
        messages = users

        def labels(self):
            return MagicMock(spec=["list", "create"], **{
                "list.return_value.execute.return_value": {"labels": []},
                "create.return_value.execute.return_value": {"id": "Label_9"}})

        def batchModify(self, userId, body):
            return MagicMock(execute=lambda num_retries=0: calls.append((body["ids"], body["addLabelIds"], body["removeLabelIds"])))
    monkeypatch.setattr("google_gmail_backup.services_gmail.gmail_service", lambda *a: Fake())
    monkeypatch.setattr("google_gmail_backup.services_gmail.get_authenticated_email", lambda: "me@example.com")
    return calls


def mail(gid, sender=SCAM, labels=("INBOX",), **fields):
    return GmailMessage.objects.create(**{
        "gmail_id": gid, "account_email": "me@example.com", "from_address": sender, "labels": list(labels),
        "state": "VERIFIED", "date": timezone.now(), "raw_path": f"/x/{gid}.eml", **fields})


def status():
    return dict(SpamSender.objects.values_list("email", "status"))


def look():
    spam.update(force=True)
    return spam.find()


def test_a_listed_sender_is_put_up_for_review_and_others_are_not(site):
    mail("a")
    mail("b", "Friend <ann@friend.example>")
    assert look() == {"found": 1, "to_review": 1}
    row, = spam.senders("FOUND")
    assert (row.email, row.count, spam.named_by(row)) == ("win@mail.scam.example", 1, [{"name": "Test list", "entry": "scam.example"}])


@pytest.mark.parametrize("why,labels", [("You labelled its mail yourself", ["Label_1"]), ("You starred its mail", ["STARRED"])])
def test_the_owners_labels_and_stars_win(site, why, labels):
    mail("a")
    mail("b", labels=labels)
    look()
    assert spam.senders("KEPT")[0].reason == why and not spam.senders("FOUND")


def test_someone_the_owner_wrote_to_or_protected_is_left_alone(site):
    mail("a")
    mail("b", "x@other.example")
    mail("s", "me@example.com", ["SENT"], to_address="Win <WIN@mail.scam.example>, b@example.org")
    ProtectedSender.objects.create(email="x@other.example")
    look()
    assert {r.email: r.reason for r in spam.senders("KEPT")} == {
        "win@mail.scam.example": "You wrote to it", "x@other.example": "Protected sender"}


def test_an_unchanged_or_recent_list_is_not_downloaded_again(site):
    spam.update()
    spam.update()
    assert len(site.asked) == 1
    SpamList.objects.update(checked_at=timezone.now() - timedelta(days=1))
    changed = SpamList.objects.get().changed_at
    spam.update()
    assert len(site.asked) == 2 and SpamList.objects.get().changed_at == changed


def test_a_changed_list_adds_and_drops_entries(site):
    mail("a")
    look()
    site.text = "other.example\nnew.example\n"
    look()
    assert status() == {}
    assert set(SpamList.objects.get().entries.values_list("value", flat=True)) == {"other.example", "new.example"}


@pytest.mark.parametrize("text,code", [("<html>oops</html>", 200), ("", 200), ("scam.example", 500)])
def test_a_broken_download_keeps_the_last_good_list(site, text, code):
    mail("a")
    look()
    site.text, site.status = text, code
    look()
    row = SpamList.objects.get()
    assert row.entries.count() == 2 and row.error and status() == {"win@mail.scam.example": "FOUND"}


def test_the_owners_choice_survives_the_next_check(site):
    mail("a")
    look()
    spam.decide(["win@mail.scam.example"], spam=False)
    look()
    assert status() == {"win@mail.scam.example": "NOT_SPAM"}


def test_own_entries_and_a_list_turned_off(site):
    mail("a", "Promo 12 <promo12@shop.example>")
    mail("b")
    look()
    spam.add_own("/^promo\\d+@/")
    assert set(status()) == {"promo12@shop.example", "win@mail.scam.example"}
    spam.switch("test", False)
    assert set(status()) == {"promo12@shop.example"}
    spam.remove_own(spam.own_entries()[0].pk)
    assert status() == {}


@pytest.mark.parametrize("spam_count,found", [(1, False), (2, False), (3, True)])
def test_a_sender_is_found_when_gmail_puts_half_of_its_recent_mail_in_spam(site, spam_count, found):
    for i in range(3):
        mail(f"ok{i}", "x@quiet.example")
    mail("old", "x@quiet.example", date=timezone.now() - timedelta(days=300))
    for i in range(spam_count):
        mail(f"spam{i}", "x@quiet.example", ["SPAM"], state="SPAM", raw_path="")
    look()
    assert [spam.named_by(row)[0]["name"] for row in spam.senders("FOUND")] == ["Gmail's spam folder"] * found


def test_only_confirmed_senders_are_labelled_and_it_can_be_taken_back(site, gmail):
    mail("a")
    mail("b", "x@other.example")
    look()
    assert spam.tag() == 0 and gmail == []
    spam.decide(["win@mail.scam.example"], spam=True)
    mail("new")
    mail("gone", state="SOFT_DELETED")
    assert spam.tag() == 2
    assert gmail == [(["a", "new"], ["Label_9"], [])]
    assert GmailMessage.objects.get(gmail_id="a").labels == ["INBOX", "Label_9"]
    assert spam.tag() == 0 and len(gmail) == 1
    look()  # its own label is not one of the owner's
    assert SpamSender.objects.get(email="win@mail.scam.example").reason == ""
    spam.decide(["win@mail.scam.example"], spam=False)
    spam.tag()
    assert gmail[1:] == [(["a", "new"], [], ["Label_9"])]


def test_mail_the_owner_labelled_the_same_way_keeps_its_label(site, gmail):
    GmailLabel.objects.create(account_email="me@example.com", label_id="Label_9", name="Spam senders", is_user=True)
    mail("hand", labels=["Label_9"])
    mail("a")
    look()
    spam.decide(["win@mail.scam.example"], spam=True)
    spam.tag()
    spam.decide(["win@mail.scam.example"], spam=False)
    spam.tag()
    assert gmail == [(["a"], ["Label_9"], []), (["a"], [], ["Label_9"])]


def test_nothing_reaches_gmail_while_the_switch_is_off(site, gmail, settings):
    settings.SPAM_TAG_ENABLED = False
    mail("a")
    look()
    spam.decide(["win@mail.scam.example"], spam=True)
    assert tasks.task_spam_senders()["labelled"] == 0 and gmail == []


def test_the_page(site, client):
    assert client.get("/mail/spam/").status_code == 302
    client.force_login(get_user_model().objects.create_superuser("me", "me@example.com", "x"))
    mail("a")
    look()
    assert "win@mail.scam.example" in client.get("/mail/spam/").content.decode()
    for order in ("sender", "-count", "newest", "lists"):
        assert client.get(f"/mail/spam/?order={order}").status_code == 200
    assert "Test list" in client.get("/mail/spam/lists/").content.decode()
    client.post("/mail/spam/spam/", {"sender": "win@mail.scam.example"})
    assert status() == {"win@mail.scam.example": "SPAM"}
    assert "gmail.com is shared" in client.post("/mail/spam/add/", {"entry": "gmail.com"}, follow=True).content.decode()
    assert client.post("/mail/spam/nope/").status_code == 404


def test_every_sender_with_a_status_can_be_selected(client, django_user_model):
    SpamSender.objects.bulk_create(SpamSender(email=f"s{n}@scam.example", status="SPAM" if n < 3 else "FOUND") for n in range(110))
    client.force_login(django_user_model.objects.create_superuser("s2", password="x"))
    assert "Select all 107 senders" in client.get("/mail/spam/").content.decode()
    picks = client.get("/mail/spam/?picks=1").json()["picks"]
    assert len(picks) == 107 and ["s0@scam.example", 0] in client.get("/mail/spam/?picks=1&show=SPAM").json()["picks"]
    client.post("/mail/spam/spam/", {"sender": [sender for sender, _ in picks]})
    assert set(SpamSender.objects.values_list("status", flat=True)) == {"SPAM"}
