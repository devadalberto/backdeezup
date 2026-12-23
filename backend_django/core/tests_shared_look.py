"""Every page is built on the same base: one theme, one side menu. Tested through the pages themselves."""
import json
import re

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model

from google_gmail_backup.models import CleanupRule

pytestmark = pytest.mark.django_db

PAGES = [
    "/", "/mail/", "/photos/", "/files/", "/backup/", "/space/", "/settings/", "/health/",
    "/dashboard/", "/dashboard/connect/", "/dashboard/verification/",
    "/admin/gmail/dashboard/", "/admin/gmail/ops/", "/admin/gmail/rule-builder/",
    "/admin/ops/", "/admin/reports/", "/admin/vault/ops/", "/vault/review/",
    "/admin/", "/admin/google_gmail_backup/cleanuprule/", "/admin/google_gmail_backup/cleanuprule/add/",
]
COLOR = re.compile(r"#[0-9a-f]{3,8}\b(?!;)|rgba?\(", re.I)


@pytest.fixture
def staff(client, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    client.force_login(get_user_model().objects.create_superuser("sam", "", "x"))
    return client


@pytest.fixture
def rules():
    CleanupRule.objects.create(name="Old promotions", gmail_query="category:promotions", action="trash", enabled=True)
    CleanupRule.objects.create(name="Draft idea", gmail_query="from:example.com", action="trash", enabled=False)


def rule_states(html):
    """What the page says about each rule, by name."""
    return dict(re.findall(r'<b>([^<]+)<span class="tag[^"]*">([^<]+)</span></b>', html))


@pytest.mark.parametrize("url", PAGES)
def test_page_uses_the_shared_theme_and_menu(staff, url):
    html = staff.get(url).content.decode()
    assert "workspace/theme.css" in html
    assert html.count('<nav class="menu" aria-label="Main">') == 1
    if not url.startswith("/admin/google") and url != "/admin/":  # Django's own pages bring Django's styles
        assert "<style" not in html


def test_colors_are_written_down_only_in_the_theme():
    ours = [f for folder in ("core", "media_vault", "google_gmail_backup", "google_media_backup", "templates")
            for kind in ("*.css", "*.html", "*.js") for f in (settings.BASE_DIR / folder).rglob(kind)]
    assert {f.name for f in ours if COLOR.search(f.read_text())} == {"theme.css"}


def test_admin_sign_in_and_popups_have_the_theme_without_the_menu(client, staff):
    popup = staff.get("/admin/google_gmail_backup/cleanuprule/add/?_popup=1").content.decode()
    staff.logout()
    for html in (popup, client.get("/admin/login/").content.decode()):
        assert "workspace/theme.css" in html and 'aria-label="Main"' not in html


@pytest.mark.parametrize("url", ["/admin/gmail/rule-builder/", "/admin/gmail/ops/"])
def test_enabled_rules_read_as_paused_while_cleanup_is_paused(staff, rules, settings, url):
    settings.CLEANUP_PAUSED = True
    html = staff.get(url).content.decode()
    assert "No rule is running" in html
    assert rule_states(html) == {"Old promotions": "Paused", "Draft idea": "Off"}

    settings.CLEANUP_PAUSED = False
    html = staff.get(url).content.decode()
    assert "No rule is running" not in html
    assert rule_states(html) == {"Old promotions": "On", "Draft idea": "Off"}


def test_looking_at_the_pages_never_changes_a_rule(staff, rules):
    before = list(CleanupRule.objects.values())
    for url in PAGES:
        staff.get(url)
    assert list(CleanupRule.objects.values()) == before


def test_review_moves_past_a_skipped_item(staff):
    from django.core.files.base import ContentFile
    from media_vault.models import VaultMedia

    clips = [VaultMedia.objects.create(title=t, type="video", duration=1, file=ContentFile(b"x", f"{t}.mp4")) for t in ("one", "two")]
    first = staff.get("/api/vault/next-undecided?item_type=video").json()
    assert (first["title"], first["left"]) == ("one", 2)
    after_skip = staff.get(f"/api/vault/next-undecided?item_type=video&after={clips[0].pk}").json()
    assert (after_skip["title"], after_skip["left"]) == ("two", 2)
    assert staff.get(f"/api/vault/next-undecided?item_type=video&after={clips[1].pk}").json() == {"done": True, "left": 2}


def test_database_admin_also_says_which_rules_are_paused(staff, rules, settings):
    settings.CLEANUP_PAUSED = True
    html = staff.get("/admin/google_gmail_backup/cleanuprule/").content.decode()
    assert re.findall(r'field-status">([^<]+)<', html) == ["Off", "Paused"]
    settings.CLEANUP_PAUSED = False
    html = staff.get("/admin/google_gmail_backup/cleanuprule/").content.decode()
    assert re.findall(r'field-status">([^<]+)<', html) == ["Off", "On"]


def test_saving_a_rule_with_conditions_works(staff):
    answer = staff.post("/api/gmail/rule-builder/save", {
        "name": "Shop mail", "action": "trash", "min_age_days": 30, "enabled": False,
        "conditions": [{"field": "sender", "operator": "contains", "value": "shop.example", "logic": "AND", "order": 1},
                       {"field": "subject", "operator": "not_contains", "value": "receipt", "logic": "AND", "order": 2}],
    }, content_type="application/json").json()
    assert answer["compiled_query"] == "from:shop.example -subject:receipt"
    rule = CleanupRule.objects.get(name="Shop mail")
    assert not rule.enabled and [c.value for c in rule.conditions.order_by("order")] == ["shop.example", "receipt"]


@pytest.mark.parametrize("field, operator, value", [
    ("category", "contains", "promotions"),  # Gmail has no search for this pair
    ("subject", "not_equals", "receipt"),
    ("age_days", "older_than", "a while"),
    ("age_days", "older_than", "-3"),
    ("sender", "contains", "  "),
])
def test_a_condition_gmail_cannot_search_for_is_refused(staff, field, operator, value):
    """Left out silently, it would widen the rule, up to all mail."""
    good = {"field": "sender", "operator": "contains", "value": "shop.example", "logic": "AND", "order": 1}
    bad = {"field": field, "operator": operator, "value": value, "logic": "AND", "order": 2}
    for conditions in ([bad], [good, bad]):
        answer = staff.post("/api/gmail/rule-builder/save", {"name": "Too wide", "conditions": conditions}, content_type="application/json").json()
        assert f"Condition {len(conditions)}" in answer["error"]
        preview = staff.post("/api/gmail/rule-builder/preview", {"conditions": conditions}, content_type="application/json").json()
        assert preview["error"] == answer["error"]
    assert not CleanupRule.objects.exists()


def test_a_rule_without_conditions_is_refused(staff):
    answer = staff.post("/api/gmail/rule-builder/save", {"name": "Everything", "conditions": []}, content_type="application/json").json()
    assert "all mail" in answer["error"] and not CleanupRule.objects.exists()


def test_the_builder_offers_only_tests_gmail_can_search_for(staff):
    html = staff.get("/admin/gmail/rule-builder/").content.decode()
    offered = json.loads(re.search(r'<script id="fields" type="application/json">(.*?)</script>', html, re.S)[1])
    tests = {field["value"]: [t["value"] for t in field["tests"]] for field in offered}
    assert tests["category"] == ["equals", "not_equals"] and tests["age_days"] == ["older_than", "newer_than"]
    for field, operators in tests.items():
        for operator in operators:
            condition = {"field": field, "operator": operator, "value": "7", "logic": "AND", "order": 1}
            assert staff.post("/api/gmail/rule-builder/preview", {"conditions": [condition]}, content_type="application/json").json().get("query")


def test_a_saved_rule_that_matches_all_mail_is_marked(staff):
    CleanupRule.objects.create(name="Empty", gmail_query="", action="trash")
    assert "Matches all mail" in staff.get("/admin/gmail/rule-builder/").content.decode()


def test_the_job_dashboard_does_not_call_paused_rules_running(staff, rules, settings):
    settings.CLEANUP_PAUSED = True
    assert "None run, 1 would when cleanup is on" in staff.get("/dashboard/cards/").content.decode()
    settings.CLEANUP_PAUSED = False
    assert "<dd>1 on<small>1 off" in staff.get("/dashboard/cards/").content.decode()


def test_an_album_shows_only_the_chosen_items(staff):
    from wagtail.models import Page, Site
    from media_vault.pages import MediaGalleryPage, PhotoReviewPage

    home = Page.objects.get(depth=1).add_child(instance=MediaGalleryPage(title="Home", slug="home-x"))
    Site.objects.all().delete()
    Site.objects.create(hostname="testserver", root_page=home, is_default_site=True)
    for kind in (MediaGalleryPage, PhotoReviewPage):
        page = home.add_child(instance=kind(title=kind.__name__, slug=kind.__name__.lower()))
        html = staff.get(page.url + "?keep=keep").content.decode()
        assert 'data-show="keep"' in html and '<a href="?keep=keep" aria-current="true">' in html


def test_a_large_export_opens_a_page_that_can_be_reloaded_until_it_is_ready(staff, settings, monkeypatch, tmp_path):
    from core import tasks
    from core.models import ExportJob
    from core.tests_export import _gmail_msg

    settings.EXPORT_ASYNC_THRESHOLD = 0
    monkeypatch.setattr(tasks.task_run_export, "delay", lambda job_id: None)
    _gmail_msg(tmp_path, 1)
    page = staff.post("/dashboard/export/", {"scope": "everything", "format": "zip", "ui": "1"}, follow=True)
    assert page.request["REQUEST_METHOD"] == "GET"  # so that the browser can load it again
    assert "Making the archive" in page.content.decode() and 'http-equiv="refresh"' in page.content.decode()
    ExportJob.objects.update(status="DONE")
    html = staff.get(page.request["PATH_INFO"] + "?" + page.request["QUERY_STRING"]).content.decode()
    assert "Ready to download" in html and 'http-equiv="refresh"' not in html
