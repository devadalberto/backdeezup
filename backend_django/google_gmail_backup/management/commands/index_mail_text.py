"""Make mail saved earlier searchable by its text. New mail is indexed as it is saved.

Reads .eml files only and never contacts Gmail. Safe to stop and repeat: it continues with the
messages not indexed yet.
"""
import contextlib
from concurrent.futures import ProcessPoolExecutor
from functools import partial

from django.core.management.base import BaseCommand
from django.db import connections

from google_gmail_backup import search

BATCH = 200


def _scan(item):
    pk, raw_path = item
    try:
        return pk, search.extract(raw_path)
    except Exception:
        return pk, None


class Command(BaseCommand):
    help = "Index the text of saved messages for search (reads files only)"

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=0)
        parser.add_argument("--workers", type=int, default=4)
        parser.add_argument("--rebuild", action="store_true", help="index every message again")

    def handle(self, *args, **options):
        rows = search.saved().order_by("pk")
        if not options["rebuild"]:
            rows = rows.filter(text__isnull=True)
        rows = list(rows.values_list("pk", "raw_path")[:options["limit"] or None])
        done = failed = 0
        with contextlib.ExitStack() as stack:
            scan = map
            if options["workers"] > 1:
                connections.close_all()  # child processes must not share the database connection
                scan = partial(stack.enter_context(ProcessPoolExecutor(options["workers"])).map, chunksize=20)
            for start in range(0, len(rows), BATCH * 10):
                batch = []
                for pk, found in scan(_scan, rows[start:start + BATCH * 10]):
                    if found is None:
                        failed += 1
                        continue
                    batch.append((pk, found))
                    if len(batch) == BATCH:
                        search.store(batch)
                        done, batch = done + len(batch), []
                search.store(batch)
                done += len(batch)
                self.stdout.write(f"{done + failed}/{len(rows)}")
                self.stdout.flush()
        self.stdout.write(f"Done: {done} indexed, {failed} unreadable")
