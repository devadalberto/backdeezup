"""Read saved .eml files: message text, attachments, and HTML made safe to display.

Saved mail is untrusted. HTML goes through an allowlist here, and the view that serves it
adds a sandboxing Content-Security-Policy, so a gap in one still leaves the other.
Nothing in this module writes to disk or talks to Gmail.
"""
import base64
import email
import email.policy
import logging
import os
import re
from dataclasses import dataclass
from email.header import decode_header, make_header
from html import escape

from bs4 import BeautifulSoup
from bs4.element import NavigableString
from django.conf import settings
from django.utils.html import urlize

log = logging.getLogger(__name__)

INLINE_IMAGE_TYPES = {"image/png", "image/jpeg", "image/jpg", "image/gif", "image/webp"}
MAX_INLINE_BYTES = 20 * 1024 * 1024

DROP_WITH_CONTENT = {
    "script", "style", "head", "title", "iframe", "frame", "frameset", "object", "embed", "applet",
    "noscript", "template", "svg", "math", "audio", "video", "canvas", "select", "textarea",
    "button", "noembed", "noframes", "xmp", "plaintext", "portal",
}
ALLOWED_TAGS = {
    "a", "abbr", "address", "b", "big", "blockquote", "br", "caption", "center", "cite", "code",
    "col", "colgroup", "dd", "del", "div", "dl", "dt", "em", "font", "h1", "h2", "h3", "h4", "h5",
    "h6", "hr", "i", "img", "ins", "li", "ol", "p", "pre", "q", "s", "small", "span", "strike",
    "strong", "sub", "sup", "table", "tbody", "td", "tfoot", "th", "thead", "tr", "tt", "u", "ul",
}
ALLOWED_ATTRS = {
    "align", "valign", "width", "height", "bgcolor", "color", "border", "cellpadding",
    "cellspacing", "colspan", "rowspan", "alt", "title", "dir", "lang", "face", "size",
}
# Control characters, plus the direction overrides used to disguise file extensions.
_UNSAFE_NAME = re.compile(r"[\x00-\x1f\x7f\u200e\u200f\u202a-\u202e\u2066-\u2069]")


@dataclass
class Attachment:
    part_id: str
    filename: str
    mime_type: str
    size: int
    inline: bool


def safe_eml_path(raw_path: str) -> str | None:
    """The real path of a saved message, or None if it is missing or outside the mail folder."""
    if not raw_path:
        return None
    root = os.path.realpath(os.path.join(settings.MEDIA_ROOT, "gmail"))
    path = os.path.realpath(raw_path)
    if not path.startswith(root + os.sep) or not os.path.isfile(path):
        return None
    return path


def load(path: str):
    with open(path, "rb") as f:
        return email.message_from_binary_file(f, policy=email.policy.compat32)


def header(msg, name: str) -> str:
    raw = msg.get(name)
    if raw is None:
        return ""
    try:
        value = str(make_header(decode_header(raw)))
    except Exception:  # broken encodings are common in old mail
        value = str(raw)
    return re.sub(r"\s+", " ", value).strip()


def clean_filename(name: str) -> str:
    name = _UNSAFE_NAME.sub("", name or "").replace("\\", "/").rsplit("/", 1)[-1].strip().lstrip(".")
    if len(name) > 200:
        stem, ext = os.path.splitext(name)
        name = stem[:200 - len(ext[:20])] + ext[:20]
    return name


def _filename(part) -> str:
    try:
        name = part.get_filename() or ""
        if "=?" in name:
            name = str(make_header(decode_header(name)))
    except Exception:
        name = ""
    return clean_filename(name)


def _disposition(part) -> str:
    return str(part.get("Content-Disposition") or "").split(";")[0].strip().lower()


def _content_id(part) -> str:
    return str(part.get("Content-ID") or "").strip().strip("<>").lower()


def _is_body_text(part) -> bool:
    return (part.get_content_type() in ("text/plain", "text/html")
            and _disposition(part) != "attachment" and not _filename(part))


def payload(part) -> bytes:
    if part.get_content_type() == "message/rfc822":
        inner = part.get_payload()
        return inner[0].as_bytes() if isinstance(inner, list) and inner else b""
    data = part.get_payload(decode=True)
    return data if isinstance(data, bytes) else b""


def _attachment_parts(msg):
    """Yield (part_id, part). Ids match extract_attachments, which numbers msg.walk()."""
    nested = set()
    for i, part in enumerate(msg.walk()):
        if id(part) in nested:
            continue
        kind = part.get_content_type()
        if kind == "message/rfc822":
            nested.update(id(p) for p in part.walk())
        elif part.is_multipart() or _is_body_text(part):
            continue
        elif (part.get_content_maintype() == "text" or kind.startswith("message/")
              or kind == "application/pgp-signature") \
                and _disposition(part) != "attachment" and not _filename(part):
            continue  # calendar alternatives, delivery reports and the like
        if i:
            yield f"eml_part_{i}", part


def attachments(msg) -> list[Attachment]:
    found, html = [], None
    for part_id, part in _attachment_parts(msg):
        kind = part.get_content_type()
        name = _filename(part)
        if not name:
            subject = clean_filename(header(part.get_payload(0), "Subject")) \
                if kind == "message/rfc822" and part.is_multipart() else ""
            ext = "eml" if kind == "message/rfc822" else re.sub(r"\W.*", "", kind.split("/")[-1]) or "bin"
            name = f"{subject or part_id.replace('eml_part', 'attachment')}.{ext}"
        inline, cid = False, _content_id(part)
        if cid and part.get_content_maintype() == "image":
            if html is None:
                html = "".join(text for how, text in _chunks(msg) if how == "html").lower()
            inline = _disposition(part) != "attachment" or f"cid:{cid}" in html
        found.append(Attachment(part_id, name, kind[:128], len(payload(part)), inline))
    return found


def attachment_data(msg, part_id: str) -> bytes | None:
    for found_id, part in _attachment_parts(msg):
        if found_id == part_id:
            return payload(part)
    return None


# ── Body ──────────────────────────────────────────────────────────────────────

def _text(part) -> str:
    data = payload(part)
    for charset in (part.get_content_charset(), "utf-8", "cp1252"):
        try:
            return data.decode(charset or "utf-8")
        except (LookupError, UnicodeDecodeError, ValueError):
            continue
    return data.decode("latin-1")


def _chunks(part, depth=0) -> list[tuple[str, str]]:
    if depth > 30 or part.get_content_type() == "message/rfc822":
        return []
    if part.is_multipart():
        children = [_chunks(p, depth + 1) for p in part.get_payload()]
        if part.get_content_type() == "multipart/alternative":
            children = [c for c in children if any(text.strip() for _, text in c)]
            with_html = [c for c in children if any(kind == "html" for kind, _ in c)]
            return (with_html or children or [[]])[-1]
        return [chunk for c in children for chunk in c]
    if _is_body_text(part):
        return [("html" if part.get_content_type() == "text/html" else "text", _text(part))]
    return []


def _clean_style(value: str) -> str:
    keep = []
    for rule in value.split(";"):
        low = rule.lower()
        if ":" not in rule or any(bad in low for bad in ("url", "\\", "/*", "expression", "image", "@", "<")):
            continue
        keep.append(rule.strip())
    return "; ".join(keep)


def sanitize_html(source: str, inline_images: dict[str, str] | None = None) -> tuple[str, int]:
    """Return (safe HTML, number of remote images left out)."""
    inline_images = inline_images or {}
    soup = BeautifulSoup(source, "html.parser")
    for node in soup.find_all(string=lambda s: type(s) is not NavigableString):
        node.extract()  # comments, doctypes, CDATA, script and style text
    blocked = 0
    for el in soup.find_all(True):
        if el.decomposed:
            continue
        name = el.name.lower()
        if name in DROP_WITH_CONTENT:
            el.decompose()
            continue
        if name not in ALLOWED_TAGS:
            el.unwrap()
            continue
        old = {k.lower(): " ".join(v) if isinstance(v, list) else str(v or "") for k, v in el.attrs.items()}
        new = {k: v for k, v in old.items() if k in ALLOWED_ATTRS}
        style = _clean_style(old.get("style", ""))
        if style:
            new["style"] = style
        if name == "a":
            href = re.sub(r"[\x00-\x20]+", "", old.get("href", ""))
            if re.match(r"(?i)(https?://|mailto:)", href):
                new.update(href=href, target="_blank", rel="noopener noreferrer nofollow", title=href)
        elif name == "img":
            src = old.get("src", "").strip()
            if src.lower().startswith("cid:"):
                src = inline_images.get(src[4:].strip("<>").lower(), "")
            if re.match(r"(?i)data:image/(png|jpe?g|gif|webp);base64,[a-z0-9+/=\s]+$", src):
                new["src"] = src
            else:
                blocked += 1
                alt = old.get("alt", "").strip()
                el.replace_with(soup.new_string(f"[{alt}]" if alt else ""))
                continue
        el.attrs = new
    return str(soup), blocked


def body(msg) -> tuple[str, int]:
    """The message as safe HTML, and how many remote images were left out."""
    images, total = {}, 0
    for _, part in _attachment_parts(msg):
        cid = _content_id(part)
        if cid and part.get_content_type() in INLINE_IMAGE_TYPES:
            data = payload(part)
            total += len(data)
            if total > MAX_INLINE_BYTES:
                break
            images[cid] = f"data:{part.get_content_type()};base64,{base64.b64encode(data).decode()}"
    out, blocked = [], 0
    for kind, text in _chunks(msg):
        if kind == "html":
            try:
                text, n = sanitize_html(text, images)
                blocked += n
                out.append(f"<div>{text}</div>")
                continue
            except Exception:  # unparseable HTML is shown as its source, never raw
                pass
        shown = urlize(text, nofollow=True, autoescape=True) if len(text) < 200_000 else escape(text)
        out.append(f'<div class="text">{shown}</div>')
    return "\n".join(out), blocked


def plain_text(msg) -> str:
    """The words a reader would see, for searching. Links and hidden markup are left out."""
    out = []
    for kind, text in _chunks(msg):
        if kind == "html":
            soup = BeautifulSoup(text, "html.parser")
            for el in soup.find_all(sorted(DROP_WITH_CONTENT)):
                el.decompose()
            text = soup.get_text(" ")
        out.append(text)
    return re.sub(r"[ \t\r\f\v\xa0]+", " ", "\n".join(out)).strip()


def index_attachments(message) -> int:
    """Record the attachment list of a message just saved. Never raises: the backup matters more.

    Gmail's metadata reply has no parts, so has_attachments can only be known from the file.
    """
    try:
        path = safe_eml_path(message.raw_path)
        return store_index(message.pk, attachments(load(path))) if path else 0
    except Exception:
        log.exception("Could not list the attachments of message %s", message.pk)
        return 0


def store_index(message_id: int, found: list[Attachment]) -> int:
    from .models import GmailAttachment, GmailMessage

    real = [a for a in found if not a.inline]
    if real:
        GmailAttachment.objects.bulk_create([
            GmailAttachment(message_id=message_id, attachment_id=a.part_id, filename=a.filename,
                            mime_type=a.mime_type, size=a.size) for a in real
        ], ignore_conflicts=True)
        GmailMessage.objects.filter(pk=message_id).update(has_attachments=True)
    return len(real)
