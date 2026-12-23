from email.utils import parseaddr
from functools import lru_cache

from django import template
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from core.workspace import file_type

register = template.Library()
parse = lru_cache(maxsize=4096)(parseaddr)  # long lists repeat the same senders

ICONS = {
    "home": '<path d="M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1z"/>',
    "mail": '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7.5 9 6 9-6"/>',
    "photos": '<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-4.5-4.5L6 21"/>',
    "files": '<path d="M3 6a2 2 0 0 1 2-2h4l2.5 3H19a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
    "backup": '<path d="M12 3 4.5 6v5.5c0 4.6 3.1 7.9 7.5 9.5 4.4-1.6 7.5-4.9 7.5-9.5V6z"/><path d="m9 12 2 2 4-4"/>',
    "space": '<ellipse cx="12" cy="5.5" rx="8" ry="2.5"/><path d="M4 5.5v13C4 19.9 7.6 21 12 21s8-1.1 8-2.5v-13"/>'
             '<path d="M4 12c0 1.4 3.6 2.5 8 2.5s8-1.1 8-2.5"/>',
    "settings": '<path d="M4 7h10M18 7h2M4 17h2M10 17h10"/><circle cx="16" cy="7" r="2"/><circle cx="8" cy="17" r="2"/>',
    "search": '<circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/>',
    "clip": '<path d="m20 11-8.5 8.5a5 5 0 0 1-7-7L13 4a3.5 3.5 0 0 1 5 5l-8.5 8.5a1.8 1.8 0 0 1-2.5-2.5L15 7"/>',
    "tag": '<path d="M12.5 3H4a1 1 0 0 0-1 1v8.5l8.5 8.5 9.5-9.5z"/><circle cx="7.5" cy="7.5" r="1"/>',
    "ok": '<circle cx="12" cy="12" r="9"/><path d="m8.5 12 2.5 2.5 4.5-5"/>',
    "warn": '<path d="M12 4 2.5 20h19z"/><path d="M12 10v4.5M12 17.2v.1"/>',
    "eye": '<path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z"/><circle cx="12" cy="12" r="2.5"/>',
    "down": '<path d="M12 4v11M7.5 11l4.5 4.5 4.5-4.5M4 20h16"/>',
    "ext": '<path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
    "right": '<path d="m9 6 6 6-6 6"/>',
    "left": '<path d="m15 6-6 6 6 6"/>',
    "doc": '<path d="M14 3H6a1 1 0 0 0-1 1v16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8z"/><path d="M14 3v5h5M8.5 13h7M8.5 17h5"/>',
    "sheet": '<rect x="4" y="3" width="16" height="18" rx="1.5"/><path d="M4 9h16M4 15h16M11 9v12"/>',
    "slides": '<rect x="3" y="4" width="18" height="12" rx="1.5"/><path d="M12 16v4M8 20h8"/>',
    "play": '<path d="M8 5.5v13l10.5-6.5z"/>',
    "close": '<path d="M6 6l12 12M18 6 6 18"/>',
    "history": '<path d="M4 12a8 8 0 1 0 2.5-5.8L4 8.5"/><path d="M4 4v4.5h4.5M12 8v4.5l3 2"/>',
}


@register.simple_tag
def icon(name, size=18, css=""):
    return format_html(
        '<svg class="i {}" width="{}" height="{}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" '
        'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{}</svg>',
        css, size, size, mark_safe(ICONS[name]))  # nosec B308 B703 -- a constant from this file


def _day(value):
    """(local time, "Today" / "Yesterday" / None)"""
    local = timezone.localtime(value)
    return local, {0: "Today", 1: "Yesterday"}.get((timezone.localdate() - local.date()).days)


@register.filter
def when(value):
    """Short, for lists: 9:12 AM, Yesterday, Dec 19, May 2, 2025."""
    if not value:
        return "No date"
    local, day = _day(value)
    if day == "Today":
        return date_format(local, "g:i A")
    return day or date_format(local, "M j" if local.year == timezone.localdate().year else "M j, Y")


@register.filter
def when_full(value):
    """Today, 9:12 AM or Dec 19, 2025, 9:12 AM."""
    if not value:
        return "No date"
    local, day = _day(value)
    return f"{day or date_format(local, 'M j, Y')}, {date_format(local, 'g:i A')}"


@register.filter
def person(address):
    """The name in "Ann <ann@example.com>", or the address when there is no name."""
    name, email = parse(address or "")
    return name or email or address or "Unknown sender"


@register.filter
def address(value):
    """The bare address in "Ann <ann@example.com>", when a name is shown next to it."""
    name, email = parse(value or "")
    return email if name else ""


@register.filter
def who(message):
    """Who a list row is about: the sender, or the recipient of mail the user sent."""
    if "SENT" in message.labels and message.to_address:
        return "To " + person(message.to_address)
    return person(message.from_address)


@register.filter
def schedule(task):
    """When a scheduled job runs, in words where the scheduler has them."""
    if task.crontab:
        return task.crontab.human_readable
    return str(task.interval or task.solar or task.clocked or "")


@register.filter
def file_icon(mime):
    return file_type(mime)[0]


@register.filter
def file_kind(mime):
    return file_type(mime)[1]
