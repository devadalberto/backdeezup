"""Public lists of spam and scam senders: reading them, and checking a sender against them.

No network, no database and no Gmail here, so nothing about the owner's mail can leave through it.
Public lists hold domain names, addresses and domain endings. A domain covers its subdomains. The
owner can also add patterns for the address and the display name.
"""
import ipaddress
import re
from dataclasses import dataclass

DOMAIN, ADDRESS, ENDING, PATTERN = "DOMAIN", "ADDRESS", "ENDING", "PATTERN"
MAX_PATTERN = 1000
MAX_TEXT = 400  # characters of a sender a pattern gets to see, so a slow pattern stays quick

# A list naming one of these would condemn millions of unrelated people or companies: free mail
# providers, and services that send mail for others.
SHARED = frozenset("""
gmail.com googlemail.com google.com outlook.com hotmail.com live.com msn.com microsoft.com yahoo.com ymail.com
rocketmail.com aol.com icloud.com me.com mac.com apple.com proton.me protonmail.com pm.me gmx.com gmx.net gmx.de
mail.com zoho.com yandex.com yandex.ru mail.ru qq.com 163.com 126.com comcast.net att.net sbcglobal.net verizon.net
cox.net charter.net earthlink.net bellsouth.net fastmail.com hey.com tutanota.com web.de t-online.de orange.fr free.fr
amazonses.com sendgrid.net mailchimp.com mailchimpapp.net mcsv.net rsgsv.net mandrillapp.com mailgun.org mailgun.net
sparkpostmail.com postmarkapp.com constantcontact.com hubspot.com hubspotemail.net klaviyomail.com substack.com
beehiiv.com exacttarget.com salesforce.com list-manage.com googlegroups.com groups.io github.com github.io
""".split())

_HOST = re.compile(r"(?=.{4,253}$)([a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?\.)+[a-z0-9-]{2,63}")
_ENDING = re.compile(r"\|\|\*\.([a-z0-9.-]+)\^(?:\$denyallow=(\S+))?")


@dataclass(frozen=True, slots=True)
class Entry:
    kind: str
    value: str
    unless: str = ""  # ENDING: the exceptions, separated by |


def _domain(text: str) -> str:
    text = text.strip().lower().removeprefix("*.").strip(".")
    if not _HOST.fullmatch(text) or text in SHARED:
        return ""
    try:
        ipaddress.ip_address(text)
        return ""
    except ValueError:
        return text


def own_entry(text: str) -> Entry:
    """What the owner typed: someone@example.com, example.com or /pattern/. ValueError says what is wrong."""
    text = text.strip()
    if len(text) > 2 and text.startswith("/") and text.endswith("/"):
        pattern = text[1:-1]
        try:
            matches_nothing = re.compile(pattern, re.IGNORECASE).search("")
        except re.error as exc:
            raise ValueError(f"That pattern doesn't work: {exc}") from None
        if matches_nothing or len(pattern) > MAX_PATTERN:
            raise ValueError("That pattern would match every sender" if matches_nothing else "That pattern is too long")
        return Entry(PATTERN, pattern)
    name, at, host = text.lower().removeprefix("@").rpartition("@")
    if at:
        if name and " " not in name and _HOST.fullmatch(host):
            return Entry(ADDRESS, f"{name}@{host}")
    elif host in SHARED:
        raise ValueError(f"{host} is shared by many people. Add the full address instead")
    elif domain := _domain(host):
        return Entry(DOMAIN, domain)
    raise ValueError("Type an address, a domain such as example.com, or a /pattern/")


# ── Reading a list ───────────────────────────────────────────────────────────

def read_domains(text: str):
    """One domain or address a line; also hosts files and ||domain^ filters."""
    for line in text.splitlines():
        line = line.strip().lower()
        if not line or line[0] in "#![":
            continue
        line = line.split("#")[0].split()[-1].removeprefix("||").removesuffix("^").removeprefix("@")
        name, at, host = line.rpartition("@")
        if at:
            if name and _HOST.fullmatch(host):
                yield Entry(ADDRESS, line)
        elif domain := _domain(host):
            yield Entry(DOMAIN, domain)


def read_endings(text: str):
    """Abused domain endings, as AdGuard filters: ||*.top^$denyallow=good.top|fine.top"""
    for line in text.splitlines():
        if found := _ENDING.fullmatch(line.strip().lower()):
            yield Entry(ENDING, found[1], found[2] or "")


READERS = {"domains": read_domains, "endings": read_endings}


# ── Checking a sender ────────────────────────────────────────────────────────

def lookups(address: str) -> list[str]:
    """The entries that would cover this address: itself, its domain, and the domains above it."""
    address = address.strip().lower()
    host = address.rpartition("@")[2]
    if not host or host == address:
        return []
    parts = host.split(".")
    return [address, *(".".join(parts[i:]) for i in range(len(parts)))]


def covers(entry: Entry, address: str, name: str = "") -> bool:
    """Whether an ending or a pattern covers this sender. The rest is an exact lookup, see lookups()."""
    if entry.kind == ENDING:
        above = lookups(address)[1:]
        return entry.value in above and not set(entry.unless.split("|")) & set(above)
    if entry.kind == PATTERN:
        return any(re.search(entry.value, t[:MAX_TEXT], re.IGNORECASE) for t in (address, name) if t)
    return entry.value in lookups(address)
