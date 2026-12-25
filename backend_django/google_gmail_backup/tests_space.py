"""Free up space: what may go, the reviewed list, moving, stopping, carrying on and putting back. Gmail is a fake."""
import hashlib
import os
import subprocess
import sys
from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from googleapiclient.errors import HttpError

from google_gmail_backup import space, tasks
from google_gmail_backup.models import (
    CleanupItem, CleanupRule, GmailEvent, GmailLabel, GmailMessage, ProtectedSender)
from google_gmail_backup.services_rules import run_all_enabled_rules
from google_media_backup.services_google import CleanupPaused, ensure_not_paused

pytestmark = pytest.mark.django_db
PROMO = ["CATEGORY_PROMOTIONS", "INBOX"]


def error(status):
    return HttpError(MagicMock(status=status, reason="x"), b"")


class FakeGmail:
    """The Gmail calls a run makes, on a dict of labels. Anything else fails the test."""

    def __init__(self):
        self.mail, self.calls, self.fail = {}, [], {}

    def users(self):
        return self

    messages = threads = users

    def _do(self, name, gmail_id, result):
        def execute(num_retries=0):
            self.calls.append((name, gmail_id))
            if problem := self.fail.pop((name, gmail_id), None):
                raise problem
            if gmail_id not in self.mail:
                raise error(404)
            return result()
        return MagicMock(execute=execute, spec=["execute"])

    def _show(self, gmail_id):
        return {"id": gmail_id, "threadId": "t", "labelIds": sorted(self.mail[gmail_id])}

    def labels(self):
        return MagicMock(spec=["list"], **{"list.return_value.execute.return_value": {"labels": []}})

    def getProfile(self, userId):
        return MagicMock(execute=lambda num_retries=0: {"emailAddress": "me@example.com"})

    def get(self, userId, id, format):
        return self._do("get", id, lambda: self._show(id))

    def trash(self, userId, id):
        def move():
            self.mail[id] = self.mail[id] - {"INBOX"} | {"TRASH"}
        return self._do("trash", id, move)

    def modify(self, userId, id, body):
        def change():
            self.mail[id] = self.mail[id] - set(body["removeLabelIds"]) | set(body["addLabelIds"])
            return self._show(id)
        return self._do("modify", id, change)

    def trashed(self):
        return {i for i, labels in self.mail.items() if "TRASH" in labels}

    def __getattr__(self, name):
        raise AssertionError(f"Unexpected Gmail call: {name}")


@pytest.fixture
def box(settings, tmp_path, monkeypatch):
    settings.MEDIA_ROOT = str(tmp_path)
    settings.SPACE_TRASH_ENABLED = True
    settings.CLEANUP_PAUSED = True  # as on a real install: the old rules stay off throughout
    (tmp_path / "gmail").mkdir()
    gmail = FakeGmail()
    monkeypatch.setattr("google_gmail_backup.services_gmail.gmail_service", lambda *a: gmail)
    queued = []
    monkeypatch.setattr(tasks.task_free_space, "delay", queued.append)
    monkeypatch.setattr(space, "_worker_answers", lambda: True)

    def add(gid, sender="Shop <news@shop.example>", labels=PROMO, **fields):
        path = tmp_path / "gmail" / f"{gid}.eml"
        raw = f"From: {sender}\nSubject: {gid}\n\nhello".encode()
        path.write_bytes(raw)
        gmail.mail[gid] = set(labels)
        return GmailMessage.objects.create(**{
            "gmail_id": gid, "thread_id": "t", "account_email": "me@example.com", "subject": f"Sale {gid}",
            "from_address": sender, "labels": list(labels), "state": "VERIFIED", "size_estimate": 1000,
            "date": timezone.now() - timedelta(days=500), "raw_path": str(path),
            "sha256": hashlib.sha256(raw).hexdigest(), **fields})

    def work():
        while queued:
            tasks.task_free_space(queued.pop(0))
    gmail.add, gmail.work, gmail.queued = add, work, queued
    return gmail


def ready(*senders, group="all", **kw):
    return space.prepare(group, senders or ["news@shop.example"], **kw)


def outcomes(run):
    return {i.message.gmail_id: (i.outcome, i.reason) for i in run.items.select_related("message")}


KEEP = [
    ({"labels": [*PROMO, "STARRED"]}, "Starred"), ({"labels": ["YELLOW_STAR"]}, "Starred"),
    ({"labels": ["SENT"]}, "Sent by you"), ({"labels": ["DRAFT"]}, "A draft"),
    ({"labels": [*PROMO, "Label_7"]}, "Has one of your labels"), ({"labels": [*PROMO, "IMPORTANT"]}, space.IMPORTANT),
    ({"subject": "Your Password was changed"}, "account"), ({"subject": "Tu CUENTA nueva"}, "account"),
    ({"subject": "Order #123"}, "account"), ({"sender": "Bank <Info@Bank.example>"}, "Protected"),
    ({"sender": "Me <Me@example.com>"}, "Sent by you"), ({"sender": ""}, "unknown"),
]


@pytest.mark.parametrize("change, why", KEEP)
def test_mail_worth_keeping_is_never_offered_or_moved(box, change, why):
    ProtectedSender.objects.create(email="info@bank.example")
    kept = box.add("keep", **change)
    assert why in space.keep_reason(kept, kept.labels, space.protected_senders())
    assert not space.could_go().exists()
    with pytest.raises(space.SpaceError):
        ready(kept.from_email_normalized)


def test_important_mail_goes_only_when_asked_for(box):
    box.add("a", labels=[*PROMO, "IMPORTANT"])
    box.add("b")
    assert outcomes(ready())["a"] == ("KEPT", space.IMPORTANT)
    assert space.could_go(important=True).count() == 2
    run = ready(important=True)
    box.mail["b"].add("IMPORTANT")  # after the review
    space.start(run)
    box.work()
    assert box.trashed() == {"a"} and outcomes(run)["b"] == ("KEPT", space.IMPORTANT)


def test_the_spam_senders_label_does_not_keep_mail(box):
    GmailLabel.objects.create(account_email="Me@example.com", label_id="Label_9", name="Spam senders", is_user=True)
    ours = [*PROMO, "Label_9"]
    box.add("spam", labels=ours)
    box.add("mine", labels=[*ours, "Label_7"])
    box.add("longer id", labels=[*PROMO, "Label_99"])
    box.add("starred", labels=[*ours, "STARRED"])
    box.add("order", labels=ours, subject="Your order")
    # The same id is someone else's own label in another account.
    box.add("elsewhere", labels=ours, account_email="other@example.com")
    box.add("tagged later")
    assert set(space.could_go().values_list("gmail_id", flat=True)) == {"spam", "tagged later"}
    run = ready()
    assert {k for k, (outcome, _) in outcomes(run).items() if outcome == "WAITING"} == {"spam", "tagged later"}
    box.mail["tagged later"].add("Label_9")
    space.start(run)
    box.work()
    assert box.trashed() == {"spam", "tagged later"}


def test_groups_and_senders(box):
    box.add("a")
    box.add("b", date=timezone.now())
    box.add("c", sender="Big <x@big.example>", labels=["INBOX"], size_estimate=space.BIG_EMAIL + 1)
    assert {g["key"]: g["count"] for g in space.group_totals()} == {"promotions": 1, "social": 0, "big": 1, "all": 3}
    assert [(s["from_email_normalized"], s["count"]) for s in space.senders("all", "shop")] == [("news@shop.example", 2)]
    assert set(outcomes(ready(group="promotions"))) == {"a"}


def test_only_the_reviewed_list_moves_and_old_rules_stay_off(box):
    box.add("a", has_attachments=True)
    box.add("b", state="DOWNLOADED")
    box.add("other", sender="x@other.example")
    CleanupRule.objects.create(name="old rule", gmail_query="", action="trash", min_age_days=0, enabled=True)
    run = ready()
    assert not box.calls and run.dry_run
    box.add("later")  # arrived after the review
    space.start(run)
    box.work()
    run.refresh_from_db()
    assert box.trashed() == {"a", "b"} and run.status == "OK" and not run.dry_run
    assert sorted(run.affected_gmail_ids) == ["a", "b"] and run.finished_at
    a = GmailMessage.objects.get(gmail_id="a")
    assert (a.state, a.deletion_source, set(a.metadata_snapshot["labels"])) == ("TRASHED", "free_up_space", set(PROMO))
    assert GmailEvent.objects.get(message=a).source == "BACKDEEZUP"
    assert run_all_enabled_rules(dry_run=False) == []
    with pytest.raises(CleanupPaused):
        ensure_not_paused()


def test_switch_is_separate_from_the_cleanup_pause(box, settings):
    box.add("a")
    run = ready()
    settings.SPACE_TRASH_ENABLED, settings.CLEANUP_PAUSED = False, False
    with pytest.raises(space.SpaceError):
        space.start(run)
    settings.SPACE_TRASH_ENABLED = True
    space.start(run)
    settings.SPACE_TRASH_ENABLED = False  # turned off while the job waited
    box.work()
    run.refresh_from_db()
    assert run.status == "ERROR" and "turned off" in run.error_text and not box.calls


def test_each_message_is_checked_again_right_before_it_moves(box, tmp_path):
    ids = ["ok", "starred", "labeled", "damaged", "missing", "nosum", "gone", "trashed", "left", "other"]
    rows = {i: box.add(i) for i in ids}
    run = ready()
    box.mail["starred"].add("STARRED")
    box.mail["labeled"].add("Label_9")
    (tmp_path / "gmail" / "damaged.eml").write_bytes(b"x")
    (tmp_path / "gmail" / "missing.eml").unlink()
    GmailMessage.objects.filter(pk=rows["nosum"].pk).update(sha256="")
    del box.mail["gone"]
    box.mail["trashed"].add("TRASH")
    GmailMessage.objects.filter(pk=rows["left"].pk).update(state="SOFT_DELETED")
    GmailMessage.objects.filter(pk=rows["other"].pk).update(account_email="you@example.com")
    space.start(run)
    box.work()
    assert [c for c in box.calls if c[0] == "trash"] == [("trash", "ok")]
    found = outcomes(run)
    assert found.pop("ok") == ("MOVED", "")
    assert {o for o, _ in found.values()} == {"KEPT"} and all(reason for _, reason in found.values())
    assert GmailMessage.objects.get(gmail_id="starred").state == "VERIFIED"


def test_put_back_restores_labels_and_reports_what_failed(box):
    for i in "abc":
        box.add(i)
    run = ready()
    space.start(run)
    box.work()
    box.fail[("get", "b")] = error(500)
    run.refresh_from_db()
    space.undo(run)
    with pytest.raises(space.SpaceError):
        space.undo(run)  # a second click
    box.work()
    run.refresh_from_db()
    assert run.status == "UNDONE" and run.undone_at and box.trashed() == {"b"}
    assert box.mail["a"] == set(PROMO)
    a = GmailMessage.objects.get(gmail_id="a")
    assert (a.state, a.deleted_at) == ("DOWNLOADED", None)
    now = space.summary(run)
    assert now["failed"]["count"] == 1 and now["can_undo"] and not now["can_move"]
    space.undo(run)
    box.work()
    assert not box.trashed()


def test_a_problem_stops_the_run_and_it_can_carry_on(box):
    for i in "abc":
        box.add(i)
    # A change to an indexed column makes PostgreSQL return this row last unless an order is asked for.
    GmailMessage.objects.filter(gmail_id="a").update(state="DOWNLOADED")
    run = ready()
    box.fail[("trash", "b")] = error(500)
    space.start(run)
    box.work()
    run.refresh_from_db()
    assert run.status == "ERROR" and run.error_text and box.trashed() == {"a"} and run.affected_gmail_ids == ["a"]
    space.start(run)
    box.work()
    assert box.trashed() == {"a", "b", "c"} and space.summary(run)["moved"]["count"] == 3


def test_a_move_whose_answer_was_lost_can_still_be_put_back(box):
    box.add("a")
    run = ready()
    space.start(run)
    box.fail[("trash", "a")] = TimeoutError()
    box.work()
    box.mail["a"] = {"TRASH", "CATEGORY_PROMOTIONS"}  # it did arrive
    run.refresh_from_db()
    space.start(run)
    box.work()
    assert outcomes(run)["a"] == ("MOVED", "")
    run.refresh_from_db()
    space.undo(run)
    box.work()
    assert box.mail["a"] == set(PROMO)


def test_long_runs_go_in_parts_and_can_be_stopped(box, monkeypatch):
    monkeypatch.setattr(space, "CHUNK", 2)
    for i in range(5):
        box.add(f"m{i}")
    run = ready()
    space.start(run)
    tasks.task_free_space(box.queued.pop())
    assert len(box.trashed()) == 2 and box.queued == [run.pk]
    space.stop(run)
    box.work()
    run.refresh_from_db()
    assert len(box.trashed()) == 2 and run.status == "STOPPED" and space.summary(run)["can_move"]
    space.start(run)
    box.work()
    assert len(box.trashed()) == 5


def test_interrupted_worker_is_noticed(box):
    box.add("a")
    run = ready()
    space.start(run)
    run.refresh_from_db()
    assert space.summary(run)["working"] and not space.summary(run)["can_move"]
    space.runs().update(started_at=timezone.now() - timedelta(minutes=11))
    run.refresh_from_db()
    assert space.summary(run)["stalled"] and space.summary(run)["can_move"]


@pytest.mark.parametrize("answers", [False, True])
def test_worker_out_of_reach_leaves_the_run_as_it_was(box, staff, monkeypatch, answers):
    def down(run_id):
        raise ConnectionError
    monkeypatch.setattr(space, "_worker_answers", lambda: answers)
    monkeypatch.setattr(tasks.task_free_space, "delay", down)
    box.add("a")
    run = ready()
    html = staff.post(f"/space/{run.pk}/start/", follow=True).content.decode()
    assert "worker didn" in html and "<h1>Review before moving</h1>" in html and "Move 1 to Gmail" in html
    before = run.started_at
    run.refresh_from_db()
    assert (run.status, run.dry_run, run.started_at) == ("READY", True, before) and not box.calls


def test_jobs_started_from_any_web_thread_use_the_configured_broker(settings):
    # A fresh process, because other tests load celery_app and would hide the problem.
    code = """
from threading import Thread
from config.wsgi import application
from google_gmail_backup.tasks import task_free_space
show = lambda: print(task_free_space.app.main, task_free_space.app.conf.broker_url)
show()
thread = Thread(target=show)
thread.start()
thread.join()
"""
    env = {**os.environ, "REDIS_URL": "redis://queue.example:6379/0", "DJANGO_SETTINGS_MODULE": "config.settings"}
    done = subprocess.run([sys.executable, "-c", code], cwd=settings.BASE_DIR, env=env, capture_output=True, text=True)
    assert done.stdout.splitlines() == ["backdeezup redis://queue.example:6379/0"] * 2, done.stderr


# ── Pages ────────────────────────────────────────────────────────────────────

@pytest.fixture
def staff(client):
    client.force_login(get_user_model().objects.create_superuser("s", password="x"))
    return client


def test_pages_from_picking_to_putting_back(box, staff):
    box.add("a")
    box.add("b", labels=[*PROMO, "STARRED"])
    assert "news@shop.example" in staff.get("/space/").content.decode()
    response = staff.post("/space/review/", {"group": "promotions", "sender": ["news@shop.example"]})
    url = response["Location"]
    html = staff.get(url).content.decode()
    assert "Move 1 to Gmail" in html and not box.calls
    assert "Starred: 1" in staff.get(url + "?show=kept").content.decode()
    for action in ("start", "undo", "stop", "discard"):
        opened = staff.get(f"{url}{action}/")
        assert (opened.status_code, opened["Location"]) == (302, url) and staff.put(f"{url}{action}/").status_code == 405
    assert space.runs().get().status == space.READY and not box.queued
    staff.post(url + "start/")
    assert "data-live" in staff.get(url).content.decode() and "Moving, 0 of 1" in staff.get("/space/").content.decode()
    box.work()
    assert "Put 1 back in Gmail" in staff.get(url).content.decode()
    assert staff.post(url + "discard/").status_code == 404 and staff.post(url + "empty/").status_code == 404
    staff.post(url + "undo/")
    box.work()
    assert "1 email back in Gmail" in staff.get(url).content.decode() and not box.trashed()


def test_senders_sort_by_any_column_over_all_pages(box, staff):
    for n in range(100):
        box.add(f"m{n}", sender=f'"Mid {n:03}" <m{n}@example.net>')
    box.add("z", sender="zoe@example.net", size_estimate=9000, date=timezone.now() - timedelta(days=400))
    box.add("a1", sender='"ann" <a@example.net>', size_estimate=1, date=timezone.now() - timedelta(days=900))
    box.add("a2", sender='"ann" <a@example.net>', size_estimate=1, date=timezone.now() - timedelta(days=900))

    def first(order):
        page = staff.get(f"/space/?order={order}").context["page_obj"]
        assert len(page) == 100 and page.paginator.count == 102
        return page[0]["from_email_normalized"]
    assert {o: first(o) for o in ("", "nope", "-size", "size", "sender", "-sender", "-count", "newest", "-newest")} == {
        "": "zoe@example.net", "nope": "zoe@example.net", "-size": "zoe@example.net", "size": "a@example.net",
        "sender": "a@example.net", "-sender": "zoe@example.net", "-count": "a@example.net",
        "newest": "a@example.net", "-newest": "zoe@example.net"}
    html = staff.get("/space/?rows=all&order=sender&important=1").content.decode()
    assert html.count('name="sender"') == 102
    assert "?group=social&amp;" in html and "rows=all" in html.split("?group=social&amp;")[1].split('"')[0]


def test_select_all_covers_every_page_and_follows_the_filters(box, staff):
    for n in range(120):
        box.add(f"m{n}", sender=f"Shop {n} <m{n}@{'red' if n < 5 else 'blue'}.example>")
    box.add("extra", sender="Shop 0 <m0@red.example>")
    box.add("kept", sender="Friend <f@red.example>", labels=[*PROMO, "STARRED"])
    box.add("new", sender="New <new@red.example>", date=timezone.now())

    def picks(query):
        return dict(staff.get(f"/space/?picks=1{query}").json()["picks"])
    assert len(picks("")) == 120 and len(picks("&group=all&page=2&rows=100")) == 121
    assert picks("&q=red") == {"m0@red.example": 2, **{f"m{n}@red.example": 1 for n in range(1, 5)}}
    assert "Select all 120 senders<" in staff.get("/space/").content.decode()
    assert "Select all 115 senders matching “blue”" in staff.get("/space/?q=blue").content.decode()
    assert "Select all" not in staff.get("/space/?q=red").content.decode()  # one page: the box in the heading does it
    staff.logout()
    assert staff.get("/space/?picks=1").status_code == 302


def test_review_opened_as_a_page_goes_back_to_the_same_senders(box, staff):
    box.add("a")
    assert 'action="/space/review/?group=all&amp;important=1&amp;q=shop"' in \
        staff.get("/space/?group=all&important=1&q=shop&page=1").content.decode()
    opened = staff.get("/space/review/?group=all&important=1&q=shop&picks=1", follow=True)
    assert opened.redirect_chain == [("/space/?group=all&important=1&q=shop", 302)]
    assert "only works from its button" in opened.content.decode() and not space.runs().exists()


def test_thousands_of_senders_can_be_picked_at_once(box, staff):
    box.add("a")
    picked = [f"s{n}@example.net" for n in range(5000)] + ["news@shop.example"]
    response = staff.post("/space/review/", {"group": "all", "sender": picked})
    assert response.status_code == 302 and outcomes(space.runs().get()) == {"a": ("WAITING", "")}


def test_pages_refuse_strangers_and_bad_input(box, staff, client, settings, django_user_model):
    box.add("a")
    run = ready()
    assert "Pick at least one" in staff.post("/space/review/", {"group": "all"}, follow=True).content.decode()
    assert staff.post("/space/review/", {"group": "nope", "sender": ["x"]}).status_code == 404
    settings.SPACE_TRASH_ENABLED = False
    assert "turned off" in staff.get("/space/").content.decode()
    assert f"/space/{run.pk}/start/" not in staff.get(f"/space/{run.pk}/").content.decode()
    settings.SPACE_TRASH_ENABLED = True
    client.force_login(django_user_model.objects.create_user("plain", password="x"))
    for url in ("/space/review/", f"/space/{run.pk}/start/"):
        assert client.post(url).status_code == 302
    assert client.get(f"/space/{run.pk}/").status_code == 302 and not box.queued
    assert CleanupItem.objects.get().outcome == "WAITING"


def test_cancel_removes_only_the_list(box, staff):
    box.add("a")
    run = ready()
    staff.post(f"/space/{run.pk}/discard/")
    assert not space.runs().exists() and GmailMessage.objects.exists()


@pytest.mark.parametrize("status, outcomes, heading, button", [
    ("READY", "WW", "Review before moving", "Move 2 to Gmail"),
    ("RUNNING", "MW", "Moving to Gmail", "Stop"),
    ("STOPPED", "WW", "Not moved yet", "Move 2 to Gmail"),
    ("ERROR", "WW", "Not moved yet", "Move 2 to Gmail"),
    ("STOPPED", "MW", "Partly moved to Gmail", "Move the other 1"),
    ("ERROR", "MW", "Partly moved to Gmail", "Move the other 1"),
    ("OK", "MM", "Moved to Gmail", "Put 2 back in Gmail"),
    ("OK", "KK", "Nothing was moved", None),
    ("UNDOING", "RM", "Putting mail back in Gmail", "Stop"),
    ("STOPPED", "RM", "Partly put back in Gmail", "Put 1 back in Gmail"),
    ("UNDONE", "RN", "Partly put back in Gmail", "Put 1 back in Gmail"),
    ("UNDONE", "RR", "Put back in Gmail", None),
])
def test_each_state_says_what_really_happened(box, staff, status, outcomes, heading, button):
    names = {"W": "WAITING", "M": "MOVED", "K": "KEPT", "R": "RESTORED", "N": "NOT_RESTORED"}
    for i, _ in enumerate(outcomes):
        box.add(f"m{i}")
    run = ready()
    for item, letter in zip(run.items.order_by("pk"), outcomes):
        CleanupItem.objects.filter(pk=item.pk).update(outcome=names[letter], at=timezone.now())
    space.runs().update(status=status, error_text="Broken" if status == "ERROR" else "")
    html = staff.get(f"/space/{run.pk}/").content.decode().replace("&#x27;", "'")
    assert f"<h1>{heading}" in html
    buttons = html.split("<main")[1].split("</main>")[0].split("<button")[1:]
    buttons = [b for b in buttons if ">Show</button>" not in b]  # how many rows to list
    assert any(button in b.split("</button>")[0] for b in buttons) if button else not buttons
    assert ("other" in html.split("<main")[1]) == (button == "Move the other 1")
    listed = staff.get("/space/").content.decode()
    if status in ("STOPPED", "ERROR"):
        assert ("Not moved yet" in listed) == (outcomes == "WW")
