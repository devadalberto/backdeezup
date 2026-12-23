"""What the web pages show about the backup: menu counts, labels, backup state, files. Read-only."""
import os
from collections import Counter
from datetime import timedelta

from django.conf import settings
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

from core import storage
from core.errors import humanize_error

BEHIND_AFTER = timedelta(hours=24)
BIG_EMAIL = 10 * 1024 * 1024
GOOGLE = "application/vnd.google-apps."
OFFICE = "application/vnd.openxmlformats-officedocument."
# key, name in the filter, icon, name for one file, what the MIME type has to start with
FILE_TYPES = [
    ("pdf", "PDFs", "doc", "PDF document", ["application/pdf"]),
    ("document", "Documents", "doc", "Document",
     [GOOGLE + "document", OFFICE + "wordprocessingml", "application/msword", "application/rtf",
      "application/vnd.oasis.opendocument.text", "text/plain", "text/markdown"]),
    ("sheet", "Spreadsheets", "sheet", "Spreadsheet",
     [GOOGLE + "spreadsheet", OFFICE + "spreadsheetml", "application/vnd.ms-excel",
      "application/vnd.oasis.opendocument.spreadsheet", "text/csv"]),
    ("slides", "Presentations", "slides", "Presentation",
     [GOOGLE + "presentation", OFFICE + "presentationml", "application/vnd.ms-powerpoint"]),
    ("image", "Pictures", "photos", "Picture", ["image/"]),
    ("video", "Video and audio", "play", "Video or audio", ["video/", "audio/"]),
]


# ── Files from Google Drive ──────────────────────────────────────────────────

def files():
    from google_media_backup.models import DriveAsset

    return DriveAsset.objects.exclude(drive_id__startswith="photos:")


def not_saved():
    """Files whose last download failed and that have no copy here."""
    return files().filter(download_path="").exclude(error="")


def of_type(key):
    prefixes = next((t[4] for t in FILE_TYPES if t[0] == key), [])
    match = Q(pk__in=[])
    for prefix in prefixes:
        match |= Q(mime_type__startswith=prefix)
    return match


def file_type(mime):
    """(icon, name) for a MIME type."""
    return next(((icon, one) for _, _, icon, one, prefixes in FILE_TYPES if mime.startswith(tuple(prefixes))),
                ("doc", "File"))


def file_path(asset):
    """The saved copy on disk, or None if there is none or it is outside MEDIA_ROOT."""
    if not asset.download_path:
        return None
    root, path = os.path.realpath(settings.MEDIA_ROOT), os.path.realpath(asset.download_path)
    return path if path.startswith(root + os.sep) and os.path.isfile(path) else None


# ── Menu ─────────────────────────────────────────────────────────────────────

def photo_count():
    from media_vault.models import VaultImage, VaultMedia
    from media_vault.views import GALLERY_HIDDEN_COLLECTIONS

    return sum(m.objects.exclude(collection__name__in=GALLERY_HIDDEN_COLLECTIONS).count()
               for m in (VaultImage, VaultMedia))


def menu(section, folder=""):
    from google_gmail_backup.search import saved

    out = {"section": section, "mail": saved().count(), "photos": photo_count(), "files": files().count(),
           "backup": backup_state()}
    if section == "mail":
        out["folders"], out["more"], out["labels"] = mail_folders(folder)
    return out


def mail_folders(current):
    """(main folders, other folders, the user's labels), each {"id", "name", "count", "on", "child"}.

    A label counts the mail of the labels nested in it, as the list it opens does. Nested labels are
    listed only while their family is open.
    """
    from google_gmail_backup.labels import SYSTEM_NAMES
    from google_gmail_backup.models import GmailLabel
    from google_gmail_backup.search import FOLDERS, saved

    own = {row.label_id: row for row in GmailLabel.objects.filter(is_user=True)}
    ids_by_name = {}
    for row in own.values():
        ids_by_name.setdefault(row.name.lower(), []).append(row.label_id)
    ancestors = {}
    for label_id, row in own.items():
        parts = row.name.lower().split("/")
        ancestors[label_id] = {i for n in range(1, len(parts) + 1) for i in ids_by_name.get("/".join(parts[:n]), [])}

    counts = Counter()
    for carried, n in saved().order_by().values_list("labels").annotate(n=Count("pk")):
        for label_id in {i for label in carried for i in ancestors.get(label, {label})}:
            counts[label_id] += n

    def entry(label_id, name, child=False):
        return {"id": label_id, "name": name, "count": counts[label_id], "on": label_id == current, "child": child}

    system = [entry(i, SYSTEM_NAMES[i]) for i, _ in FOLDERS]
    family = own[current].name.split("/")[0].lower() if current in own else None
    labels = []
    for row in sorted(own.values(), key=lambda r: r.name.lower()):
        top, _, rest = row.name.partition("/")
        if rest and top.lower() in ids_by_name:
            if top.lower() == family and counts[row.label_id]:
                labels.append(entry(row.label_id, rest, child=True))
        elif counts[row.label_id]:
            labels.append(entry(row.label_id, row.name))
    return system[:3], [f for f in system[3:] if f["count"]], labels


# ── Backup ───────────────────────────────────────────────────────────────────

def _signed_in():
    from google_media_backup.services_google import _load_creds

    return _load_creds(None) is not None


def last_check():
    from core.models import IntegrityRun

    return IntegrityRun.objects.filter(finished_at__isnull=False).order_by("-started_at").first()


def next_sync():
    """When the mail backup runs next, or None if it is not scheduled."""
    from django_celery_beat.models import PeriodicTask

    now, best = timezone.now(), None
    for task in PeriodicTask.objects.filter(enabled=True, task__endswith="task_gmail_incremental_sync"):
        try:
            _, seconds = task.schedule.is_due(task.last_run_at or now)
        except Exception:  # an unreadable schedule is the same as none
            continue
        when = (now + timedelta(seconds=max(seconds, 0) + 30)).replace(second=0, microsecond=0)
        best = min(best, when) if best else when
    return best


def backup_state():
    """{"level": ok | warn, "word", "title", "text", "last"}: one verdict, used on every page."""
    from google_gmail_backup.models import GmailSyncState

    accounts = list(GmailSyncState.objects.all())
    last = max((t for a in accounts for t in (a.last_incremental_at, a.last_full_sync_at) if t), default=None)
    failed = next((a.last_error for a in accounts if a.last_error), "")
    check = last_check()

    def state(word, title, text, level="warn"):
        return {"level": level, "word": word, "title": title, "text": text, "last": last}

    if not _signed_in():
        return state("Not connected", "Your Google account isn't connected",
                     "Nothing new is saved until you connect it in Settings. What is already saved is safe.")
    if failed:
        info = humanize_error(failed)
        return state("Needs attention", "The last mail backup failed", f"{info['title']}. {info['hint']}")
    if storage.guard_block_reason():
        return state("Disk full", "The backup disk is almost full", "Nothing new is downloaded until you free up space on it.")
    if check and check.missing + check.mismatched:
        return state("Needs attention", "Some saved files can't be read",
                     f"The last check found {check.missing + check.mismatched} damaged or missing out of {check.sampled}.")
    if last is None:
        return state("Not started", "No backup has run yet", "Start the first one with Back up now.")
    if timezone.now() - last > BEHIND_AFTER:
        return state("Behind", "Your backup is behind",
                     "It hasn't run for more than a day. It catches up by itself while backdeezup is running.")
    if next_sync() is None:
        return state("Not scheduled", "Your backup is up to date, but not scheduled", "New mail is saved only when you press Back up now.")
    return state("Healthy", "Your backup is healthy", "It runs by itself. You don't need to do anything.", "ok")


def disk():
    use = storage.usage()
    return {"used": use["used"], "free": use["free"], "pct": round(use["used_pct"])}


def saved_per_day(days=7):
    """[{"day", "mail", "files"}] for the last days, newest first, from when each item was saved."""
    from google_gmail_backup.search import saved

    today = timezone.localdate()
    since = timezone.now() - timedelta(days=days)

    def per_day(qs):
        return dict(qs.filter(downloaded_at__gte=since).order_by().annotate(day=TruncDate("downloaded_at"))
                    .values_list("day").annotate(n=Count("pk")))

    mail, drive = per_day(saved()), per_day(files())
    return [{"day": day, "mail": mail.get(day, 0), "files": drive.get(day, 0)}
            for day in (today - timedelta(days=n) for n in range(days))]


def problems(limit=50):
    """Files that could not be saved, with what to do about each."""
    rows = []
    for asset in not_saved().order_by("name")[:limit]:
        info = humanize_error(asset.error)
        known = info["code"] != asset.error
        rows.append({"asset": asset, "icon": file_type(asset.mime_type)[0],
                     "text": f"{info['title']}. {info['hint']}" if known else
                     "Google didn't give a reason. It is tried again with the next file backup."})
    return rows


# ── Free up space ────────────────────────────────────────────────────────────

def space_groups():
    """Groups of mail still in Gmail that has a checked copy here: {key: (name, queryset)}.

    Starred and important mail and protected senders are left out. Only for looking: nothing here,
    or on the page that shows it, changes Gmail.
    """
    from django.db.models import TextField
    from django.db.models.functions import Cast
    from google_gmail_backup.models import GmailMessage, ProtectedSender
    from google_gmail_backup.search import saved

    year_ago = timezone.now() - timedelta(days=365)
    base = (saved().filter(state=GmailMessage.State.VERIFIED)
            .exclude(from_email_normalized__in=[e.lower() for e in ProtectedSender.objects.values_list("email", flat=True)])
            .annotate(label_text=Cast("labels", TextField()))
            .exclude(label_text__contains='"STARRED"').exclude(label_text__contains='"IMPORTANT"')
            .exclude(label_text__contains='"SENT"'))

    def labeled(label_id):
        return base.filter(label_text__contains=f'"{label_id}"', date__lt=year_ago)

    return {
        "promotions": ("Promotions older than 1 year", labeled("CATEGORY_PROMOTIONS")),
        "social": ("Social mail older than 1 year", labeled("CATEGORY_SOCIAL")),
        "big": ("Emails over 10 MB", base.filter(size_estimate__gt=BIG_EMAIL)),
    }


def size_and_count(qs):
    found = qs.aggregate(n=Count("pk"), size=Sum("size_estimate"))
    return {"count": found["n"], "size": found["size"] or 0}
