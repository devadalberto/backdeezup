"""When a photo or video was taken, read from the file itself. Read-only."""
import os
from datetime import datetime, timedelta, timezone as dt_timezone

from django.utils import timezone

EXIF_IFD, DATE_ORIGINAL, DATE_DIGITIZED, OFFSET_ORIGINAL = 0x8769, 0x9003, 0x9004, 0x9011
MP4_EPOCH = datetime(1904, 1, 1, tzinfo=dt_timezone.utc)


def _exif_date(path):
    from PIL import Image

    with Image.open(path) as img:
        exif = img.getexif().get_ifd(EXIF_IFD)
    raw = exif.get(DATE_ORIGINAL) or exif.get(DATE_DIGITIZED)
    if not raw:
        return None
    raw, offset = str(raw).strip("\0 ")[:19], str(exif.get(OFFSET_ORIGINAL) or "").strip("\0 ")
    if offset:
        try:
            return datetime.strptime(raw + offset, "%Y:%m:%d %H:%M:%S%z")
        except ValueError:
            pass
    # EXIF without an offset is the camera's local time
    return timezone.make_aware(datetime.strptime(raw, "%Y:%m:%d %H:%M:%S"))


def _mp4_date(path):
    """creation_time from the moov/mvhd box of an MP4 or MOV file."""
    with open(path, "rb") as f:
        end = os.path.getsize(path)
        while f.tell() + 8 <= end:
            start = f.tell()
            size, kind = int.from_bytes(f.read(4), "big"), f.read(4)
            if size == 1:
                size = int.from_bytes(f.read(8), "big")
            elif size == 0:
                size = end - start
            if size < 8:
                return None
            if kind == b"moov":
                continue  # step inside
            if kind == b"mvhd":
                version = f.read(4)[0]
                seconds = int.from_bytes(f.read(8 if version == 1 else 4), "big")
                return MP4_EPOCH + timedelta(seconds=seconds) if seconds else None
            f.seek(start + size)
    return None


def taken_at_from_file(path):
    """Aware datetime, or None when the file carries no believable date."""
    is_video = path.lower().endswith((".mp4", ".mov", ".m4v", ".3gp"))
    try:
        found = _mp4_date(path) if is_video else _exif_date(path)
    except Exception:  # unreadable or unusual metadata must never block an import
        return None
    if found and 1990 <= found.year and found <= timezone.now() + timedelta(days=1):
        return found
    return None
