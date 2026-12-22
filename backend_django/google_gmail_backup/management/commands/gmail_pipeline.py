"""
Gmail pipeline management command — bypasses HTTP auth entirely.
Calls service functions directly.

Usage:
    docker compose exec web python manage.py gmail_pipeline discover
    docker compose exec web python manage.py gmail_pipeline download --limit 250
    docker compose exec web python manage.py gmail_pipeline verify --limit 250
    docker compose exec web python manage.py gmail_pipeline all --limit 250
    docker compose exec web python manage.py gmail_pipeline labels
"""
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Run Gmail pipeline steps directly (bypasses HTTP auth)"

    def add_arguments(self, parser):
        parser.add_argument("step", choices=["discover", "download", "verify", "labels", "all"])
        parser.add_argument("--limit", type=int, default=250)
        parser.add_argument("--max-pages", type=int, default=20)
        parser.add_argument("--page-size", type=int, default=500)
        parser.add_argument("--q", type=str, default="", help="Gmail search query e.g. 'in:trash'")
        parser.add_argument("--workers", type=int, default=10, help="Concurrent download workers (default: 10)")

    def handle(self, *args, **options):
        step = options["step"]
        limit = options["limit"]

        if step in ("discover", "all"):
            self._discover(options["max_pages"], options["page_size"], options["q"])
        if step in ("download", "all"):
            self._download(limit, workers=options["workers"])
        if step in ("verify", "all"):
            self._verify(limit)
        if step == "labels":
            self._labels()

    def _labels(self):
        """Compare the labels of every saved message with Gmail. Sync does this once by itself."""
        from google_gmail_backup.labels import catch_up
        from google_gmail_backup.models import GmailSyncState
        from google_gmail_backup.services_gmail import get_authenticated_email

        account_email = get_authenticated_email()
        if not account_email:
            self.stdout.write(self.style.ERROR("Not authenticated. Run: make auth"))
            return
        GmailSyncState.objects.get_or_create(email=account_email)
        result = catch_up(account_email)
        self.stdout.write(self.style.SUCCESS(
            f"Compared {result['checked']} messages and {result['labels']} labels; corrected {result['changed']}"))

    def _discover(self, max_pages, page_size, q=""):
        from google_gmail_backup.services_gmail import get_authenticated_email
        from google_gmail_backup.sync import full_sync

        account_email = get_authenticated_email()
        if not account_email:
            self.stdout.write(self.style.ERROR("Not authenticated. Run: make auth"))
            return

        self.stdout.write(f"Discovering Gmail messages for {account_email}{' [q: ' + q + ']' if q else ''}...")
        result = full_sync(account_email, q=q, max_pages=max_pages, page_size=page_size)
        self.stdout.write(self.style.SUCCESS(
            f"Discovered {result['discovered']} new messages. Total: {result['total']}"))

    def _download(self, limit, workers=10):
        import time
        import threading
        from concurrent.futures import ThreadPoolExecutor, as_completed
        from django.utils import timezone
        from django import db
        from googleapiclient.errors import HttpError
        from google_gmail_backup.models import GmailMessage
        from google_gmail_backup.reader import index_attachments
        from google_gmail_backup.removals import log_if_spam, mark_if_trashed
        from google_gmail_backup.search import index_message
        from google_gmail_backup.services_gmail import (
            get_message_metadata, get_message_raw, extract_headers,
            has_attachments, parse_date, ensure_eml_path, sha256_bytes,
        )

        qs = list(GmailMessage.objects.filter(state=GmailMessage.STATE_DISCOVERED).order_by("discovered_at")[:limit])
        if not qs:
            self.stdout.write("No messages to download.")
            return

        total = len(qs)
        counters = {"ok": 0, "err": 0, "done": 0}
        lock = threading.Lock()
        start = time.time()
        REPORT_EVERY = max(1, total // 20)

        def _print_progress():
            elapsed = time.time() - start
            n = counters["done"]
            rate = n / elapsed if elapsed > 0 else 0
            pct = n / total * 100
            bar = "=" * int(pct / 5) + "-" * (20 - int(pct / 5))
            eta = (total - n) / rate if rate > 0 else 0
            self.stderr.write(
                f"\r  [{bar}] {pct:5.1f}%  {n}/{total}  "
                f"{rate:.1f} msg/s  ETA {int(eta//60):02d}:{int(eta%60):02d}  "
                f"ok={counters['ok']} err={counters['err']}          "
            )
            self.stderr.flush()

        def _process(msg):
            # Each thread needs its own DB connection
            db.close_old_connections()
            try:
                # Always asked: a message may have gone to spam since it was found.
                meta = get_message_metadata(msg.gmail_id)
                if meta and log_if_spam(msg, meta):
                    return True
                if meta:
                    headers = extract_headers(meta)
                    msg.thread_id = meta.get("threadId", "")
                    msg.subject = headers["subject"]
                    msg.from_address = headers["from"]
                    msg.to_address = headers["to"]
                    msg.date = parse_date(headers["date"])
                    msg.snippet = meta.get("snippet", "")
                    msg.labels = meta.get("labelIds", [])
                    msg.size_estimate = meta.get("sizeEstimate", 0)
                    msg.has_attachments = has_attachments(meta)

                raw = get_message_raw(msg.gmail_id)
                if not raw:
                    msg.error = "Empty raw response"
                    msg.last_attempt_at = timezone.now()
                    msg.save(update_fields=["error", "last_attempt_at"])
                    return False

                path = ensure_eml_path(msg.account_email, msg.date, msg.gmail_id)
                with open(path, "wb") as f:
                    f.write(raw)

                msg.raw_path = path
                msg.sha256 = sha256_bytes(raw)
                msg.downloaded_at = timezone.now()
                msg.state = GmailMessage.STATE_DOWNLOADED
                msg.error = ""  # Phase 52: field is NOT NULL on Postgres; "" matches its own default
                mark_if_trashed(msg)
                msg.save(update_fields=[
                    "thread_id", "subject", "from_address", "to_address", "date",
                    "snippet", "labels", "size_estimate", "has_attachments",
                    "raw_path", "sha256", "downloaded_at", "state", "error",
                    "deleted_at", "deletion_source", "metadata_snapshot",
                ])
                index_attachments(msg)
                index_message(msg)
                return True
            except Exception as exc:
                # Phase 51: a confirmed-permanent 404 (Gmail itself says the message
                # is gone) must not just sit in DISCOVERED forever -- the download
                # query always re-selects the oldest DISCOVERED rows first, so a
                # permanently-dead message blocks every message behind it from ever
                # being attempted. task_gmail_reconcile already handles this exact
                # signal for VERIFIED/DOWNLOADED messages via the same helper; reuse
                # it here rather than inventing new logic. Any other exception keeps
                # today's behavior unchanged (error recorded, state untouched, retried
                # on the next loop pass) -- this is deliberately narrow, not a general
                # retry-limit system.
                exc_str = str(exc)
                # Only the status counts: the text holds the URL, and a message id can contain "404".
                is_gone = isinstance(exc, HttpError) and exc.resp.status == 404
                if is_gone:
                    from google_gmail_backup.tasks import _mark_soft_deleted
                    _mark_soft_deleted(msg.gmail_id, "gmail_404_on_download", timezone.now())
                else:
                    msg.error = exc_str
                    msg.last_attempt_at = timezone.now()
                    msg.save(update_fields=["error", "last_attempt_at"])
                return False
            finally:
                db.close_old_connections()

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_process, msg): msg for msg in qs}
            for future in as_completed(futures):
                ok = future.result()
                with lock:
                    counters["done"] += 1
                    if ok:
                        counters["ok"] += 1
                    else:
                        counters["err"] += 1
                    if counters["done"] % REPORT_EVERY == 0 or counters["done"] == total:
                        _print_progress()

        self.stderr.write("\n")
        self.stdout.write(self.style.SUCCESS(
            f"Downloaded {counters['ok']} messages ({counters['err']} errors) "
            f"using {workers} workers"
        ))

    def _verify(self, limit):
        import os
        from google_gmail_backup.models import GmailMessage

        qs = list(GmailMessage.objects.filter(state=GmailMessage.STATE_DOWNLOADED).order_by("downloaded_at")[:limit])
        if not qs:
            self.stdout.write("No messages to verify.")
            return

        verified = failed = 0
        for msg in qs:
            if msg.raw_path and os.path.exists(msg.raw_path):
                msg.state = GmailMessage.STATE_VERIFIED
                msg.error = ""  # Phase 52: field is NOT NULL on Postgres; "" matches its own default
                msg.save(update_fields=["state", "error"])
                verified += 1
            else:
                msg.error = "Local .eml file missing"
                msg.save(update_fields=["error"])
                failed += 1

        self.stdout.write(self.style.SUCCESS(f"Verified {verified} ({failed} failed)"))
