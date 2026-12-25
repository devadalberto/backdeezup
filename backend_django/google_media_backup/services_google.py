import io
import json
import logging
import os
from typing import Optional

from decouple import config
from django.conf import settings
from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

from .utils import get_fernet

log = logging.getLogger(__name__)

CLEANUP_PAUSED_MESSAGE = "Cleanup is paused (CLEANUP_PAUSED). Nothing was changed."


class CleanupPaused(RuntimeError):
    """A call that would change live Gmail/Drive content was refused by the global pause."""


def is_cleanup_paused() -> bool:
    """Phase 34 global pause switch. Only gates REAL runs — dry runs are harmless."""
    return bool(getattr(settings, "CLEANUP_PAUSED", False))


def ensure_not_paused() -> None:
    """Call before any Google request that changes the account. Raises CleanupPaused while paused."""
    if is_cleanup_paused():
        raise CleanupPaused(CLEANUP_PAUSED_MESSAGE)

# Phase 42 -- files above this size use HTTP Range-based resumable download
# (append to an existing .part file across retries/restarts) instead of the
# plain whole-file retry below. Small files are untouched.
RESUME_MIN_MB = config("RESUME_MIN_MB", cast=int, default=50)
RESUME_MIN_BYTES = RESUME_MIN_MB * 1024 * 1024

SCOPES = [
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/drive",
    # photoslibrary.readonly removed: Google blocks it for unverified apps regardless
    # of publishing status. Photos are accessible via Drive API (spaces=drive) instead.
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://mail.google.com/",
]

CLIENT_SECRETS = config("GOOGLE_CLIENT_SECRETS", default="secrets/google_client.json")
TOKEN_FILE_ENC = config("GOOGLE_TOKEN_FILE", default="secrets/google_token.json")
MIME_ALLOWLIST = [
    m.strip()
    for m in config("GOOGLE_MIME_ALLOWLIST", default="image/jpeg").split(",")
    if m.strip()
]


def _token_path_for_email(email: str | None = None) -> str:
    """Return per-account token path. Falls back to TOKEN_FILE_ENC for single-account setup."""
    if not email:
        return TOKEN_FILE_ENC
    import hashlib
    h = hashlib.sha256(email.lower().encode()).hexdigest()[:8]
    token_dir = os.path.dirname(TOKEN_FILE_ENC)
    return os.path.join(token_dir, f"google_token_{h}.json")


def _load_creds(email: str | None = None) -> Optional[Credentials]:
    token_path = _token_path_for_email(email)
    if not os.path.exists(token_path):
        return None
    try:
        with open(token_path) as f:
            data = json.load(f)
        token_json = get_fernet().decrypt(data["payload"].encode()).decode()
        return Credentials.from_authorized_user_info(json.loads(token_json), SCOPES)
    except Exception:
        return None


def _save_creds(creds: Credentials, email: str | None = None) -> None:
    """
    Atomically write the encrypted token file.
    Uses write-to-temp-then-rename to prevent partial writes from corrupting
    the token on concurrent refreshes or power loss mid-write.
    Sets file permissions to 0o600 (owner read/write only).
    """
    import tempfile
    token_path = _token_path_for_email(email)
    token_dir = os.path.dirname(token_path)
    os.makedirs(token_dir, exist_ok=True)
    wrapped = {"payload": get_fernet().encrypt(creds.to_json().encode()).decode()}
    # Write to a sibling temp file, then atomically rename
    fd, tmp_path = tempfile.mkstemp(dir=token_dir, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(wrapped, f, indent=2)
        os.chmod(tmp_path, 0o600)  # owner read/write only — never world-readable
        os.replace(tmp_path, token_path)  # atomic on POSIX
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def start_oauth_local() -> str:
    """
    Headless OAuth for Desktop App (installed) client type.

    On a server with no browser:
      1. Run: make auth
      2. Open the printed URL in any browser.
      3. Approve access — Google redirects to http://localhost:<port>/?code=...
         The page shows ERR_EMPTY_RESPONSE — that is expected.
      4. Copy the FULL URL from the browser address bar and paste it back.
    """
    os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"

    if not os.path.exists(CLIENT_SECRETS):
        return "Missing client secrets at secrets/google_client.json"

    flow = InstalledAppFlow.from_client_secrets_file(CLIENT_SECRETS, SCOPES)

    # redirect_uri MUST exactly match one of the registered URIs in google_client.json.
    # Reads the first redirect_uri from the client secrets file automatically.
    client_type = list(json.load(open(CLIENT_SECRETS)).keys())[0]
    registered = json.load(open(CLIENT_SECRETS))[client_type].get("redirect_uris", [])
    # Prefer localhost:8844 callback, then 18444, then first available
    preferred = [u for u in registered if "8844" in u or "18444" in u]
    flow.redirect_uri = preferred[0] if preferred else registered[0]

    auth_url, _ = flow.authorization_url(prompt="consent", access_type="offline")

    print("\n" + "=" * 60)
    print("Step 1: Open this URL in your browser:\n")
    print(auth_url)
    print(f"\nStep 2: After approving, Google redirects to:\n  {flow.redirect_uri}?code=...")
    print("        The page may fail to load — that is expected.")
    print("        Copy the FULL URL from the browser address bar and paste below.")
    print("=" * 60)

    redirect_response = input("\nPaste the full redirect URL here: ").strip()

    if "code=" not in redirect_response:
        return "ERROR: No authorization code found in the URL."

    flow.fetch_token(authorization_response=redirect_response)
    _save_creds(flow.credentials, email=None)
    return "OAuth completed and token saved."


def _authed_creds(email: str | None = None):
    """Load + refresh credentials (shared by drive_service and the raw-HTTP
    resumable downloader, which cannot go through googleapiclient's build())."""
    creds = _load_creds(email)
    if not creds:
        return None
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        _save_creds(creds, email)
    return creds


def drive_service(email: str | None = None):
    creds = _authed_creds(email)
    if not creds:
        return None
    return build("drive", "v3", credentials=creds)


def list_media_files(page_size: int = 200, page_token: str | None = None):
    """Return one page of media files (images/videos) from Drive."""
    svc = drive_service()
    if not svc:
        return ([], None)

    q = "(mimeType contains 'image/' or mimeType contains 'video/') and trashed = false"

    res = svc.files().list(
        pageSize=min(int(page_size or 200), 1000),
        pageToken=page_token,
        q=q,
        fields="nextPageToken, files(id,name,mimeType,size,md5Checksum)",
        spaces="drive",
    ).execute()
    return (res.get("files", []), res.get("nextPageToken"))


def list_photos_items(page_size: int = 500, page_token: str | None = None):
    """Return photo/video items via Drive API.

    photoslibrary.readonly is blocked for unverified apps.
    Google Photos images are accessible via Drive API (spaces=drive, image/* + video/*).
    Returns items in Photos-compatible format: {id, filename, mimeType}.
    """
    svc = drive_service()
    if not svc:
        return ([], None)
    q = "(mimeType contains 'image/' or mimeType contains 'video/') and trashed=false"
    res = svc.files().list(
        pageSize=min(int(page_size or 500), 500),
        pageToken=page_token,
        q=q,
        fields="nextPageToken, files(id,name,mimeType,size,md5Checksum)",
        spaces="drive",
        corpora="user",
    ).execute()
    # Translate to Photos-compatible format so callers don't need to change
    items = [
        {
            "id": f["id"],
            "filename": f.get("name", ""),
            "mimeType": f.get("mimeType", ""),
            "size": f.get("size", 0),
            "md5Checksum": f.get("md5Checksum", ""),
        }
        for f in res.get("files", [])
    ]
    return (items, res.get("nextPageToken"))


_COMMON_MIME_LIST = [
    "application/pdf",
    "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-powerpoint",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "text/plain",
    "text/csv",
    "application/zip",
    "application/x-7z-compressed",
    "application/x-rar-compressed",
    "application/vnd.apple.pages",
    "application/vnd.apple.numbers",
    "application/vnd.apple.keynote",
]

GOOGLE_EXPORT_MAP = {
    "application/vnd.google-apps.document": ("application/pdf", ".pdf"),
    "application/vnd.google-apps.spreadsheet": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx"),
    "application/vnd.google-apps.presentation": ("application/pdf", ".pdf"),
    "application/vnd.google-apps.drawing": ("application/pdf", ".pdf"),
}

_GOOGLE_NATIVE_MIMES = list(GOOGLE_EXPORT_MAP.keys())


def list_common_files(page_size: int = 200, page_token: str | None = None):
    """Return one page of document-type files from Drive."""
    svc = drive_service()
    if not svc:
        return ([], None)

    all_doc_mimes = _COMMON_MIME_LIST + _GOOGLE_NATIVE_MIMES
    q_types = " or ".join([f"mimeType='{m}'" for m in all_doc_mimes])
    q = f"({q_types}) and trashed=false"

    res = svc.files().list(
        pageSize=min(int(page_size or 200), 1000),
        pageToken=page_token,
        q=q,
        fields="nextPageToken, files(id,name,mimeType,size,md5Checksum)",
        includeItemsFromAllDrives=True,
        supportsAllDrives=True,
        corpora="user",
        spaces="drive",
    ).execute()
    return (res.get("files", []), res.get("nextPageToken"))


def list_all_files():
    """Yield every Drive file that can be saved, with size and checksum where Google has them.

    Left out: the trash, folders, shortcuts, and Google's own formats that have no export (Forms, Sites, My Maps).
    Raises when Google can't be asked, so that a failed listing never looks like an empty Drive.
    """
    svc = drive_service()
    if not svc:
        raise RuntimeError("Not signed in to Google")
    token = None
    while True:
        page = svc.files().list(
            pageSize=1000, pageToken=token, q="trashed = false", corpora="user", spaces="drive",
            includeItemsFromAllDrives=True, supportsAllDrives=True,
            fields="nextPageToken, files(id,name,mimeType,size,md5Checksum)",
        ).execute(num_retries=4)
        for file in page.get("files", []):
            mime = file.get("mimeType", "")
            if mime in GOOGLE_EXPORT_MAP or not mime.startswith("application/vnd.google-apps."):
                yield file
        token = page.get("nextPageToken")
        if not token:
            return


def _cleanup_partial(path: str) -> None:
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def _download_file_resumable(file_id: str, out_path: str) -> bool:
    """HTTP Range resumable download for files >= RESUME_MIN_MB (Phase 42).

    Appends to an existing out_path (a ".part" file, by convention of the
    callers below) instead of restarting from byte 0, so a killed worker or a
    dropped connection resumes on the next attempt/retry rather than
    re-downloading the whole file. The .part file is deliberately never
    deleted here on failure -- that's what makes resume possible.
    """
    import time

    import requests

    creds = _authed_creds()
    if not creds:
        return False
    session = AuthorizedSession(creds)
    url = f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media"
    os.makedirs(os.path.dirname(out_path), exist_ok=True)

    for attempt in range(4):
        existing = os.path.getsize(out_path) if os.path.exists(out_path) else 0
        headers = {"Range": f"bytes={existing}-"} if existing else {}
        try:
            with session.get(url, headers=headers, stream=True, timeout=60) as resp:
                if resp.status_code == 416:
                    # Range not satisfiable at this offset -- file on disk is
                    # already complete (a previous attempt finished after
                    # writing the bytes but before returning True).
                    return True
                if resp.status_code not in (200, 206):
                    if resp.status_code in (429, 500, 503):
                        log.warning(
                            "_download_file_resumable: HTTP %s on file_id=%s attempt=%d — will retry",
                            resp.status_code, file_id, attempt + 1,
                        )
                        time.sleep(2 ** attempt)
                        continue
                    log.warning("_download_file_resumable: HTTP %s on file_id=%s — giving up", resp.status_code, file_id)
                    return False
                # A server that ignores Range returns 200 with the full body --
                # fall back to overwrite so we don't duplicate the prefix.
                mode = "ab" if existing and resp.status_code == 206 else "wb"
                with open(out_path, mode) as fh:
                    for chunk in resp.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            fh.write(chunk)
            return True
        except requests.exceptions.RequestException as exc:
            log.warning(
                "_download_file_resumable: network error on file_id=%s attempt=%d: %s — .part preserved for resume",
                file_id, attempt + 1, exc,
            )
            time.sleep(2 ** attempt)
            continue
    return False


def download_file(file_id: str, out_path: str, size_hint: int | None = None) -> bool:
    """Download one Drive file. Phase 43: gated by a Redis concurrency slot
    (MAX_CONCURRENT_DOWNLOADS) and rate limit (GOOGLE_API_MAX_RPS) around
    whichever branch actually talks to Google -- both are soft/best-effort
    (fail open if Redis is unreachable) and default to today's already-in-
    effect behavior (see core.ratelimit)."""
    from core import ratelimit

    if size_hint is not None and size_hint > RESUME_MIN_BYTES:
        with ratelimit.download_slot():
            return _download_file_resumable(file_id, out_path)

    with ratelimit.download_slot():
        return _download_file_plain(file_id, out_path)


def _download_file_plain(file_id: str, out_path: str) -> bool:
    import time
    from googleapiclient.errors import HttpError

    svc = drive_service()
    if not svc:
        return False
    for attempt in range(4):
        try:
            req = svc.files().get_media(fileId=file_id)
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            with io.FileIO(out_path, "wb") as fh:
                dl = MediaIoBaseDownload(fh, req)
                done = False
                while not done:
                    _, done = dl.next_chunk()
            return True
        except HttpError as e:
            _cleanup_partial(out_path)
            if e.resp.status in (429, 500, 503):
                if e.resp.status == 429:
                    log.warning("download_file: quota exceeded (429) on file_id=%s attempt=%d — will retry: %s", file_id, attempt + 1, e)
                else:
                    log.warning("download_file: HTTP %s on file_id=%s attempt=%d: %s", e.resp.status, file_id, attempt + 1, e)
                time.sleep(2 ** attempt)
                continue
            return False
        except Exception:
            _cleanup_partial(out_path)
            return False
    return False


def download_or_export_file(file_id: str, mime_type: str, out_path: str, size_hint: int | None = None) -> bool:
    """Download a file, or export it if it's a Google native format (Docs/Sheets/Slides).

    size_hint (Phase 42) only affects the plain-download branch below --
    Google's own export (Docs/Sheets/Slides -> PDF/xlsx/csv) is bounded by
    Google's export size limits already handled via the exportSizeLimit
    fallback, so it keeps the existing whole-file retry path untouched.
    Phase 43: the export branch is gated by the same Redis concurrency/rate
    limit as download_file (see core.ratelimit).
    """
    from core import ratelimit

    if mime_type not in GOOGLE_EXPORT_MAP:
        return download_file(file_id, out_path, size_hint=size_hint)

    with ratelimit.download_slot():
        return _export_file_plain(file_id, mime_type, out_path)


def _export_file_plain(file_id: str, mime_type: str, out_path: str) -> bool:
    import time
    from googleapiclient.errors import HttpError

    export_mime, _ = GOOGLE_EXPORT_MAP[mime_type]
    svc = drive_service()
    if not svc:
        return False

    for attempt in range(4):
        try:
            req = svc.files().export_media(fileId=file_id, mimeType=export_mime)
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            with io.FileIO(out_path, "wb") as fh:
                dl = MediaIoBaseDownload(fh, req)
                done = False
                while not done:
                    _, done = dl.next_chunk()
            return True
        except HttpError as e:
            _cleanup_partial(out_path)
            if e.resp.status in (429, 500, 503):
                if e.resp.status == 429:
                    log.warning("download_or_export_file: quota exceeded (429) on file_id=%s attempt=%d — will retry: %s", file_id, attempt + 1, e)
                else:
                    log.warning("download_or_export_file: HTTP %s on file_id=%s attempt=%d: %s", e.resp.status, file_id, attempt + 1, e)
                time.sleep(2 ** attempt)
                continue
            if e.resp.status == 403 and "exportSizeLimit" in str(e):
                # Fall back to CSV for spreadsheets that exceed export size limit
                if mime_type == "application/vnd.google-apps.spreadsheet":
                    csv_path = os.path.splitext(out_path)[0] + ".csv"
                    try:
                        req2 = svc.files().export_media(fileId=file_id, mimeType="text/csv")
                        with io.FileIO(csv_path, "wb") as fh2:
                            dl2 = MediaIoBaseDownload(fh2, req2)
                            done = False
                            while not done:
                                _, done = dl2.next_chunk()
                        return True
                    except Exception:
                        _cleanup_partial(csv_path)
            return False
        except Exception:
            _cleanup_partial(out_path)
            return False
    return False


def list_drive_files(page_size: int = 200, page_token: str | None = None, media_only: bool = True):
    """Unified Drive file lister — media_only=True for images/videos, False for documents."""
    if media_only:
        return list_media_files(page_size=page_size, page_token=page_token)
    else:
        return list_common_files(page_size=page_size, page_token=page_token)


def download_photos_item(drive_file_id: str, out_path: str, size_hint: int | None = None) -> bool:
    """Download a photo/video via Drive API.

    Previously used Photos Library API baseUrl — replaced with Drive download
    since photoslibrary scope is blocked for unverified apps.
    Drive IDs are used directly (no photos: prefix stripping needed here).
    """
    return download_file(drive_file_id, out_path, size_hint=size_hint)


def _download_photos_item_legacy(media_item_id: str, out_path: str) -> bool:
    """Legacy Photos Library API download — kept for reference only. DO NOT USE."""
    try:
        # This would need photos_service() which requires photoslibrary scope
        raise NotImplementedError("photoslibrary scope blocked — use download_photos_item() via Drive")
    except Exception:
        try:
            if os.path.exists(out_path):
                os.remove(out_path)
        except OSError:
            pass
        return False


def trash_or_delete(file_id: str, mode: str = "trash") -> bool:
    ensure_not_paused()
    svc = drive_service()
    if not svc:
        return False
    try:
        if mode == "hard":
            svc.files().delete(fileId=file_id).execute()
        else:
            svc.files().update(fileId=file_id, body={"trashed": True}).execute()
        return True
    except Exception:
        return False
