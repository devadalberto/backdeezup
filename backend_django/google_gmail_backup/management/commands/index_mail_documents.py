"""Make mail saved earlier searchable by the text of its PDF and Word attachments.

New mail is done as it is saved. Reads .eml files only and never contacts Gmail. Safe to stop and
repeat: it continues with the documents not read yet. Run index_mail_attachments first if the
attachments of old mail were never listed.
"""
import threading
from concurrent.futures import ThreadPoolExecutor
from itertools import groupby

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q

from google_gmail_backup import documents, search
from google_gmail_backup.models import GmailAttachmentText

BATCH = 50


class Command(BaseCommand):
    help = "Read the text of saved PDF and Word attachments, for search (reads files only)"

    def add_arguments(self, parser):
        parser.add_argument("--workers", type=int, default=2,
                            help="each can use up to 384 MB of memory (default: 2)")
        parser.add_argument("--retry", action="store_true", help="try the documents without readable text, or read only partly, again")

    def handle(self, *args, **options):
        if options["retry"]:
            GmailAttachmentText.objects.filter(Q(text="") | Q(error=GmailAttachmentText.PARTLY)).delete()
        rows = search.unread_documents().order_by("message_id", "pk") \
            .values_list("message_id", "message__raw_path", "pk", "attachment_id")
        jobs = [(pk, path, [row[2:] for row in group])
                for (pk, path), group in groupby(list(rows), key=lambda row: row[:2])]
        # The reading happens in one separate process per thread, so threads are enough here.
        local, sources = threading.local(), []

        def scan(job):
            pk, path, wanted = job
            if not hasattr(local, "source"):
                local.source = documents.Reader()
                sources.append(local.source)
            try:
                return pk, search.read_documents(path, wanted, local.source), search.extract(path)
            except Exception:
                return pk, [], None

        read = failed = left = 0
        try:
            with ThreadPoolExecutor(options["workers"]) as pool:
                for start in range(0, len(jobs), BATCH):
                    done = list(pool.map(scan, jobs[start:start + BATCH]))
                    texts = [row for _, rows, _ in done for row in rows]
                    with transaction.atomic():
                        GmailAttachmentText.objects.bulk_create(texts, ignore_conflicts=True)
                        search.store([(pk, parts) for pk, _, parts in done if parts])
                    read += sum(1 for row in texts if row.text)
                    failed += sum(1 for row in texts if not row.text)
                    left += sum(1 for _, rows, _ in done if not rows)
                    self.stdout.write(f"{min(start + BATCH, len(jobs))}/{len(jobs)} messages")
                    self.stdout.flush()
        finally:
            for source in sources:
                source.close()
        self.stdout.write(f"Done: {read} read, {failed} without readable text"
                          + (f", {left} messages left unread: no saved file, or the reader did not start" if left else ""))
