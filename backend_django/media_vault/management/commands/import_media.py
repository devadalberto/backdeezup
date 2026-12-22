"""
Import pipeline: scan backed-up Drive/Gmail media → populate VaultImage/VaultMedia.

Reads existing DriveAsset (VERIFIED state) and GmailAttachment records,
opens the local file on disk, and creates VaultImage or VaultMedia entries
so everything appears in the Wagtail CMS without manual upload.

Usage:
    make import-media              # import all
    make import-media ARGS="--limit 100"
    make import-media ARGS="--source drive"
    make import-media ARGS="--source gmail"
    make import-media ARGS="--dry-run"

    make import-media ARGS="--backfill"   # fill missing dates/checksums on items already in the vault

Safe to run multiple times — skips files already imported (by source_id).
Cross-source deduplication: skips files with the same content as a vault item.
The backed-up original is never moved or deleted: the vault gets a hard link to it
(no extra disk space), or a copy where the storage cannot hard link.
"""
import mimetypes
import os

from django.core.files import File
from django.core.management.base import BaseCommand
from django.db import transaction

from google_media_backup.utils import sha256_file
from media_vault.dates import taken_at_from_file


IMAGE_MIMES = {
    "image/jpeg", "image/png", "image/gif", "image/webp",
    "image/heic", "image/heif", "image/tiff", "image/bmp",
    "image/svg+xml",
}
VIDEO_MIMES = {
    "video/mp4", "video/quicktime", "video/x-msvideo", "video/x-matroska",
    "video/webm", "video/mpeg", "video/3gpp", "video/x-flv",
}
AUDIO_MIMES = {
    "audio/mpeg", "audio/mp4", "audio/wav", "audio/ogg",
    "audio/flac", "audio/aac", "audio/x-m4a",
}
DOC_MIMES = {
    "application/pdf", "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-powerpoint",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "text/plain", "text/csv",
    "application/zip", "application/x-7z-compressed", "application/x-rar-compressed",
    "application/vnd.apple.pages", "application/vnd.apple.numbers", "application/vnd.apple.keynote",
    "application/vnd.google-apps.document",
    "application/vnd.google-apps.spreadsheet",
    "application/vnd.google-apps.presentation",
    "application/vnd.google-apps.drawing",
}


def _guess_mime(path: str, fallback: str = "") -> str:
    mime, _ = mimetypes.guess_type(path)
    if mime == "application/octet-stream":  # .bin says nothing; trust what Google recorded
        mime = fallback or mime
    return mime or fallback


def _document_name(title, path, mime=""):
    """Readable download name: the original title with a sensible extension."""
    path_ext = os.path.splitext(path)[1]
    if path_ext in ("", ".bin"):
        path_ext = mimetypes.guess_extension(mime) or path_ext
    stem, ext = os.path.splitext(title.replace("/", "_").strip())
    if not 1 < len(ext) <= 11 or " " in ext:  # "Report v1.2 final" has no real extension
        stem, ext = stem + ext, path_ext
    return (stem[:60] or "document") + ext


def _attach_file(obj, path, name=""):
    """Point obj.file at a hard link of path inside the vault; copy if linking fails."""
    storage, field = obj.file.storage, obj.file.field
    basename = name or os.path.basename(path)
    try:
        name = storage.get_available_name(field.generate_filename(obj, basename), max_length=field.max_length)
        target = storage.path(name)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        os.link(path, target)
    except (OSError, NotImplementedError):
        with open(path, "rb") as f:
            obj.file.save(basename, File(f), save=False)
    else:
        obj.file = name


class Command(BaseCommand):
    help = "Import backed-up Drive/Photos/Gmail files into the Wagtail Media Vault (idempotent)"

    def add_arguments(self, parser):
        parser.add_argument("--source", choices=["drive", "gmail", "all"], default="all")
        parser.add_argument("--limit", type=int, default=0, help="Max new items per source (0=all)")
        parser.add_argument("--dry-run", action="store_true", help="Show what would be imported without writing")
        parser.add_argument("--backfill", action="store_true",
                            help="Only fill missing dates, sizes and checksums on existing vault items")

    def handle(self, *args, **options):
        if options["backfill"]:
            self._backfill(options["dry_run"])
            return
        if options["dry_run"]:
            self.stdout.write(self.style.WARNING("DRY RUN — no files will be written"))
        c = self.run_import(options["source"], options["limit"], options["dry_run"])
        self.stdout.write(self.style.SUCCESS(
            f"\nDone. images={c['image']} videos/audio={c['media']} "
            f"documents={c['document']} skipped={c['skipped']} errors={c['errors']}"
        ))

    def run_import(self, source="all", limit=0, dry_run=False):
        """Returns counts: image, media, document, skipped, errors."""
        counts = dict.fromkeys(("image", "media", "document", "skipped", "errors"), 0)
        for name, items in (("drive", self._drive_items), ("gmail", self._gmail_items)):
            if source not in (name, "all"):
                continue
            added = 0
            for item in items():
                if limit and added >= limit:
                    break
                result = self._import_one(dry_run=dry_run, **item)
                counts[result] += 1
                added += result in ("image", "media", "document")
        return counts

    # ── What to import ────────────────────────────────────────────────────────

    def _drive_items(self):
        from google_media_backup.models import DriveAsset

        qs = DriveAsset.objects.filter(state="VERIFIED").exclude(download_path="").order_by("id")
        vault_ids = self._vault_source_ids()
        # Content already in the vault under another Drive/Photos id
        vault_md5s = set(
            qs.filter(drive_id__in=vault_ids).exclude(md5_checksum="").values_list("md5_checksum", flat=True)
        )
        for asset in qs.iterator():
            if asset.drive_id not in vault_ids and asset.md5_checksum in vault_md5s:
                path = ""  # duplicate: counted as skipped
            else:
                path = asset.download_path
            if asset.md5_checksum:
                vault_md5s.add(asset.md5_checksum)
            from_photos = asset.drive_id.startswith(("photos:", "takeout:"))
            yield dict(path=path, title=asset.name, mime=asset.mime_type, source_id=asset.drive_id,
                       source_type="photos" if from_photos else "drive")

    def _gmail_items(self):
        from google_gmail_backup.models import GmailAttachment

        qs = GmailAttachment.objects.exclude(local_path="").select_related("message").order_by("id")
        for att in qs.iterator():
            yield dict(path=att.local_path, title=att.filename or f"Gmail attachment {att.id}",
                       mime=att.mime_type, source_id=f"gmail_att_{att.id}", source_type="gmail",
                       source_email=att.message.account_email)

    @staticmethod
    def _vault_source_ids():
        from media_vault.models import VaultDocument, VaultImage, VaultMedia

        ids = set()
        for model in (VaultImage, VaultMedia, VaultDocument):
            ids.update(model.objects.exclude(source_id="").values_list("source_id", flat=True))
        return ids

    # ── One file ──────────────────────────────────────────────────────────────

    def _import_one(self, path, title, mime, source_id, source_type, source_email="", dry_run=False):
        from media_vault.models import VaultDocument, VaultImage, VaultMedia

        if not path or not os.path.exists(path):
            return "skipped"
        mime = _guess_mime(path, mime)
        if mime in IMAGE_MIMES:
            kind, model = "image", VaultImage
        elif mime in VIDEO_MIMES | AUDIO_MIMES:
            kind, model = "media", VaultMedia
        else:  # anything else is kept as a document, so no backed-up file is invisible
            kind, model = "document", VaultDocument
        if model.objects.filter(source_id=source_id).exists():
            return "skipped"

        fields = dict(title=title[:255], source_type=source_type, source_id=source_id)
        if kind != "document":
            sha = sha256_file(path)
            if model.objects.filter(sha256=sha).exists():
                return "skipped"
            fields.update(sha256=sha, source_email=source_email, taken_at=taken_at_from_file(path))
        if kind == "media":
            fields["type"] = "video" if mime in VIDEO_MIMES else "audio"
        if dry_run:
            self.stdout.write(f"  [DRY] {kind}: {title} ({mime})")
            return kind
        obj = model(**fields)
        try:
            with transaction.atomic():
                _attach_file(obj, path, _document_name(title, path, mime) if kind == "document" else "")
                if kind != "media":
                    obj.file_size = os.path.getsize(path)
                obj.save()
        except Exception as exc:
            if obj.file and not obj.pk:
                obj.file.delete(save=False)  # the vault's link only; the original stays
            self.stdout.write(self.style.ERROR(f"  ERROR {kind} {title}: {exc}"))
            return "errors"
        self.stdout.write(f"  {kind}: {title}")
        return kind

    def _backfill(self, dry_run):
        from media_vault.models import VaultImage, VaultMedia

        for model in (VaultImage, VaultMedia):
            dated = hashed = 0
            for obj in model.objects.all().iterator():
                changes = {}
                if not os.path.exists(obj.file.path):
                    continue
                if not obj.taken_at:
                    taken = taken_at_from_file(obj.file.path)
                    if taken:
                        changes["taken_at"] = taken
                        dated += 1
                if not obj.sha256:
                    changes["sha256"] = sha256_file(obj.file.path)
                    hashed += 1
                if changes and not dry_run:
                    model.objects.filter(pk=obj.pk).update(**changes)
            self.stdout.write(f"{model.__name__}: dates added {dated}, checksums added {hashed}")
