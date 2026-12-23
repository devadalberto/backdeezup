"""Make scans attached to saved mail searchable, by recognizing the text in them.

A scheduled job does this every hour; run this to get through them sooner. Reads saved files only and
never contacts Gmail or any other service. Safe to stop and repeat: it continues where it stopped.
Run index_mail_documents first, which finds out which documents have no text of their own.
"""
from django.core.management.base import BaseCommand, CommandError

from google_gmail_backup import recognize, scans


class Command(BaseCommand):
    help = "Recognize the text in scanned PDF and Word attachments, for search (reads files only)"

    def add_arguments(self, parser):
        parser.add_argument("--minutes", type=float, help="stop after about this long (default: when all are done)")

    def handle(self, *args, **options):
        total, read, failed = scans.waiting().count(), 0, 0
        try:
            for found in scans.work(options["minutes"] and options["minutes"] * 60):
                read, failed = read + found, failed + (not found)
                if (read + failed) % 10 == 0:
                    self.stdout.write(f"{read + failed}/{total} documents")
                    self.stdout.flush()
        except recognize.Unavailable as exc:
            raise CommandError(str(exc)) from None
        except KeyboardInterrupt:
            self.stdout.write("Stopped. Run it again to continue.")
        self.stdout.write(f"Done: {read} read, {failed} without readable text, {scans.waiting().count()} still waiting")
