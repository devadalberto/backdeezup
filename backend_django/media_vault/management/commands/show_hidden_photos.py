"""
Show chosen pictures from the hidden "Mac Photos thumbnails" collection with the normal photos.

The Photos page leaves that collection out, because its pictures are small copies of photos saved in
full. Some have no other copy. This moves those to a collection the page shows. Only the collection
of a picture changes: no file is touched and nothing is deleted.

Usage:
    make show-hidden-photos FILE=ids.txt                   # one picture id per line
    make show-hidden-photos FILE=ids.txt ARGS="--dry-run"  # check the list, change nothing
    make show-hidden-photos FILE=ids.txt ARGS="--hide"     # put them back

Without make: python manage.py show_hidden_photos ids.txt, or - to read the list from standard input.

Safe to run again. If any id is not in one of the two collections, nothing changes.
"""
import sys
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from wagtail.models import Collection

from media_vault.models import VaultImage
from media_vault.views import MAC_THUMBNAILS as HIDDEN

SHOWN = "Mac Photos, only copy"


class Command(BaseCommand):
    help = "Show chosen pictures from the hidden Mac Photos collection with the normal photos"

    def add_arguments(self, parser):
        parser.add_argument("ids", help="File with one picture id per line, or -")
        parser.add_argument("--hide", action="store_true", help="Hide them again")
        parser.add_argument("--dry-run", action="store_true", help="Check the list and change nothing")

    @transaction.atomic
    def handle(self, *args, **options):
        try:
            lines = (sys.stdin.read() if options["ids"] == "-" else Path(options["ids"]).read_text()).split()
        except OSError as exc:
            raise CommandError(f"Can't read the list: {exc}") from exc
        if not lines:
            raise CommandError("The list is empty.")
        if bad := [line for line in lines if not line.isdecimal()]:
            raise CommandError(f"{len(bad)} entries are not picture ids, such as {bad[0]!r}. Nothing changed.")
        ids = {int(line) for line in lines}

        pictures = VaultImage.objects.filter(pk__in=ids, collection__name__in=[HIDDEN, SHOWN])
        if unknown := ids - set(pictures.values_list("pk", flat=True)):
            raise CommandError(f"{len(unknown)} of {len(ids)} ids are not hidden Mac pictures, "
                               f"such as {min(unknown)}. Nothing changed.")

        source, target = (SHOWN, HIDDEN) if options["hide"] else (HIDDEN, SHOWN)
        moving = pictures.filter(collection__name=source)
        count, action = moving.count(), "hidden" if options["hide"] else "shown"
        if options["dry_run"]:
            self.stdout.write(f"Dry run: {count} of {len(ids)} would be {action}, the rest already are.")
            return
        if count:
            collection = (Collection.objects.filter(name=target).first()
                          or Collection.get_first_root_node().add_child(name=target))
            VaultImage.objects.filter(pk__in=list(moving.values_list("pk", flat=True))).update(collection=collection)
        self.stdout.write(self.style.SUCCESS(f"{count} of {len(ids)} now {action}, the rest already were."))
