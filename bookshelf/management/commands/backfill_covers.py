"""Generate cover art for books that have none.

Covers are produced once, during upload processing, so a book uploaded before
its format was supported keeps a blank tile for ever -- which is what happened
to every EPUB in the library: ``generate_cover`` understood PDF and audio and
quietly returned ``None`` for everything else. Fixing the extractor does not
retrofit the books already stored, so this does.

    python manage.py backfill_covers --dry-run
    python manage.py backfill_covers
    python manage.py backfill_covers --all --book <uuid>
"""

from __future__ import annotations

import os

from django.core.management.base import BaseCommand

from bookshelf.models import Book, BookFile
from bookshelf.services import generate_cover

# Formats a cover can be pulled out of, best first. A book with both an EPUB
# and a PDF yields a nicer cover from the EPUB (the publisher's own artwork)
# than from a rasterised first page.
_PREFERRED_FORMATS = ("epub", "pdf")


def _source_file(book: Book) -> BookFile | None:
    """The file a cover should come from, or None if there is nothing usable."""
    files = list(book.files.all())
    if not files:
        return None
    for fmt in _PREFERRED_FORMATS:
        for book_file in files:
            if book_file.fmt == fmt:
                return book_file
    # An audiobook: artwork is embedded in the tracks, and track one carries
    # it if any of them do.
    for book_file in files:
        if book_file.is_audio:
            return book_file
    return None


class Command(BaseCommand):
    help = "Generate cover art for books that are missing it."

    def add_arguments(self, parser):
        parser.add_argument(
            "--all", action="store_true",
            help="Re-generate covers for every book, not just the ones missing one.",
        )
        parser.add_argument(
            "--book", action="append", default=[], metavar="UUID",
            help="Limit to this book (repeatable).",
        )
        parser.add_argument(
            "--dry-run", action="store_true",
            help="Report what would be done and change nothing.",
        )

    def handle(self, *args, **options):
        if not options.get("verbosity", 1):
            self.stdout = open(os.devnull, "w")  # noqa: SIM115 - closed by the GC
        books = Book.objects.all().prefetch_related("files")
        if options["book"]:
            books = books.filter(pk__in=options["book"])
        if not options["all"]:
            books = books.filter(cover_path="")

        books = list(books)
        if not books:
            self.stdout.write("Nothing to do: every book already has a cover.")
            return

        made = skipped = failed = 0
        for book in books:
            book_file = _source_file(book)
            if book_file is None:
                self.stdout.write(self.style.WARNING(
                    f"  skip  {book.title} -- no file to take a cover from"
                ))
                skipped += 1
                continue

            if options["dry_run"]:
                self.stdout.write(f"  would {book.title} <- {book_file.fmt}")
                continue

            try:
                url = generate_cover(book_file)
            except Exception as exc:  # the service logs; keep going regardless
                self.stdout.write(self.style.ERROR(f"  fail  {book.title}: {exc}"))
                failed += 1
                continue

            if url:
                made += 1
                self.stdout.write(self.style.SUCCESS(f"  ok    {book.title}"))
            else:
                failed += 1
                self.stdout.write(self.style.WARNING(
                    f"  none  {book.title} -- no usable image in the {book_file.fmt}"
                ))

        if options["dry_run"]:
            self.stdout.write(f"\n{len(books)} book(s) would be processed.")
            return
        self.stdout.write(
            f"\n{made} cover(s) generated, {failed} without one, {skipped} skipped."
        )
