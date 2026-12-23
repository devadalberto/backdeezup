"""Reading public spam lists and checking senders against them. Pure functions, no database."""
import pytest

from .sender_lists import Entry, covers, lookups, own_entry, read_domains, read_endings

pytestmark = pytest.mark.unit


def test_reads_plain_hosts_and_filter_lines_and_skips_the_rest():
    text = "# note\n! note\nBad.example.com\n*.worse.example\n0.0.0.0 hosts.example # why\n||ad.example^\n1.2.3.4\nlocalhost\n.biz\n"
    assert [e.value for e in read_domains(text)] == ["bad.example.com", "worse.example", "hosts.example", "ad.example"]


def test_a_list_can_never_condemn_a_shared_mail_provider():
    assert list(read_domains("gmail.com\n@gmail.com\namazonses.com\n")) == []


def test_a_full_address_at_a_shared_provider_is_kept():
    assert list(read_domains("Scammer@gmail.com")) == [Entry("ADDRESS", "scammer@gmail.com")]


@pytest.mark.parametrize("address,hit", [
    ("a@bad.example", True), ("a@mail.bad.example", True), ("a@notbad.example", False), ("a@bad.example.org", False)])
def test_a_domain_covers_its_subdomains_only(address, hit):
    assert ("bad.example" in lookups(address)) is hit


def test_endings_respect_their_exceptions():
    entry, = read_endings("||*.agency^$denyallow=good.agency|fine.agency")
    assert covers(entry, "x@mail.bad.agency")
    assert not covers(entry, "x@mail.good.agency")
    assert not covers(entry, "x@agency.example")


def test_what_the_owner_types():
    assert own_entry(" Someone@Example.com ") == Entry("ADDRESS", "someone@example.com")
    assert own_entry("@example.com") == Entry("DOMAIN", "example.com")
    assert covers(own_entry("/^promo\\d+@/"), "promo12@example.com")


@pytest.mark.parametrize("text", ["gmail.com", "", "word", "/(/", "/.*/", "a b@example.com"])
def test_what_the_owner_may_not_add(text):
    with pytest.raises(ValueError):
        own_entry(text)
