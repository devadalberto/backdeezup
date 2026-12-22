"""
Trash mail in small lists that a person has read first.

    manage.py gmail_batch prepare --query "category:promotions from:example.com" --second-copy /copy
    manage.py gmail_batch show --batch 12
    manage.py gmail_batch trash --batch 12 --confirm 100 --second-copy /copy
    manage.py gmail_batch undo --batch 13

`prepare` and `show` only read Gmail. `trash` and `undo` are refused while CLEANUP_PAUSED is on.
--second-copy is a folder laid out like MEDIA_ROOT that holds another copy of the saved mail.
"""
import csv

from django.core.management.base import BaseCommand, CommandError

from google_gmail_backup import services_batch as sb
from google_media_backup.services_google import CleanupPaused


class Command(BaseCommand):
    help = "Prepare, show, trash or undo a small reviewed batch of mail"

    def add_arguments(self, parser):
        parser.add_argument("step", choices=["prepare", "show", "trash", "undo"])
        parser.add_argument("--query", default="", help="Gmail search the batch is picked from")
        parser.add_argument("--all-from", default="", metavar="DOMAIN",
                            help="Instead of --query: everything from this sender, also when important or labelled")
        parser.add_argument("--limit", type=int, default=sb.MAX_BATCH, help=f"At most {sb.MAX_BATCH}")
        parser.add_argument("--second-copy", default="", help="Folder with the second copy of the saved mail")
        parser.add_argument("--batch", type=int, help="Number printed by prepare (show, trash) or trash (undo)")
        parser.add_argument("--confirm", type=int, default=0, help="How many emails you reviewed")

    def _list(self, messages):
        out = csv.writer(self.stdout, lineterminator="\n")
        out.writerow(["date", "sender", "subject"])
        for m in messages:
            out.writerow([m.date.date() if m.date else "", m.from_address, m.subject])

    def handle(self, *args, **o):
        if o["step"] != "prepare" and not o["batch"]:
            raise CommandError("--batch is required.")
        try:
            if o["step"] == "prepare":
                audit, messages, skipped = sb.prepare_batch(o["query"], o["second_copy"], o["limit"], domain=o["all_from"])
                self._list(messages)
                self.stderr.write(f"Batch {audit.id}: {len(messages)} emails. Skipped: {skipped or 'none'}. Nothing was changed in Gmail.")
            elif o["step"] == "show":
                self._list(sb.batch_messages(sb.get_batch(o["batch"])))
            elif o["step"] == "trash":
                run, left = sb.trash_batch(o["batch"], o["confirm"], o["second_copy"])
                self.stdout.write(f"Moved {run.affected_count} emails to Gmail's trash. To undo: gmail_batch undo --batch {run.id}")
                for gmail_id, reason in left.items():
                    self.stdout.write(f"  left alone {gmail_id}: {reason}")
            else:
                r = sb.undo_batch(o["batch"])
                self.stdout.write(r["reason"] if r["skipped"] else f"Restored {r['restored']}, failed {len(r['failed'])}")
        except (sb.BatchError, CleanupPaused) as exc:
            raise CommandError(str(exc)) from exc
