"""List the attachments of every saved message, so the mail reader can filter and search them.

Reads .eml files only: nothing is extracted to disk and Gmail is not contacted. Safe to repeat.
"""
from concurrent.futures import ProcessPoolExecutor

from django.core.management.base import BaseCommand
from django.db import connections

from google_gmail_backup import reader


def _scan(item):
    pk, raw_path = item
    try:
        path = reader.safe_eml_path(raw_path)
        return pk, (reader.attachments(reader.load(path)) if path else None)
    except Exception:
        return pk, None


class Command(BaseCommand):
    help = "Record the attachment list of saved messages (reads files only)"

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=0)
        parser.add_argument("--workers", type=int, default=4)

    def handle(self, *args, **options):
        from google_gmail_backup.models import GmailMessage

        rows = GmailMessage.objects.exclude(raw_path="").order_by("pk").values_list("pk", "raw_path")
        rows = list(rows[:options["limit"]] if options["limit"] else rows)
        connections.close_all()  # child processes must not share the database connection
        done = files = messages = failed = 0
        with ProcessPoolExecutor(options["workers"]) as pool:
            for pk, found in pool.map(_scan, rows, chunksize=100):
                done += 1
                if found is None:
                    failed += 1
                elif n := reader.store_index(pk, found):
                    files += n
                    messages += 1
                if done % 10000 == 0:
                    self.stdout.write(f"{done}/{len(rows)} read, {files} attachments", ending="\n")
                    self.stdout.flush()
        self.stdout.write(f"Done: {done} read, {files} attachments in {messages} messages, {failed} unreadable")
