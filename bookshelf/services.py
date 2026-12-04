"""Document/audiobook services: parse-and-cache structure, covers, audio probe.

These are synchronous and may do network + CPU work (download from storage,
parse, render). Call them from a thread executor / ``database_sync_to_async``
in the Channels consumer so the event loop is never blocked.
"""

from __future__ import annotations

import io
import logging

from django.core.files.base import ContentFile

from .files import local_copy
from .models import (
    AUDIOBOOK,
    DOCUMENT,
    AudioChapter,
    Book,
    BookFile,
    DocumentStructure,
)
from .parsing import PARSER_VERSION, parse_document, estimate_duration_ms
from .parsing.segments import Segment, TocEntry

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Upload processing (synchronous; run off the request thread for big files)
# ---------------------------------------------------------------------------
def process_uploaded_file(book_file: BookFile) -> None:
    """Post-upload processing: set book type, parse/probe, generate cover.

    Best-effort — failures are logged but never break the upload response.
    """
    book = book_file.book
    try:
        if book_file.is_audio:
            if book.book_type != AUDIOBOOK:
                Book.objects.filter(pk=book.pk).update(book_type=AUDIOBOOK)
                book.book_type = AUDIOBOOK
            probe_audiobook(book)
        else:
            if book.book_type != DOCUMENT:
                Book.objects.filter(pk=book.pk).update(book_type=DOCUMENT)
            get_or_build_structure(book_file)
        generate_cover(book_file)
    except Exception:  # pragma: no cover - never fail the upload
        logger.exception("post-upload processing failed for %s", book_file)


# ---------------------------------------------------------------------------
# Document structure (parse once, cache)
# ---------------------------------------------------------------------------
class NoReadableFile(Exception):
    """A book has no document file that can be parsed."""


def get_or_build_structure(book_file: BookFile, force: bool = False) -> DocumentStructure:
    """Return the cached parse for ``book_file``, building it if stale/missing.

    Raises ``NoReadableFile`` when there is nothing to parse, so callers get a
    meaningful error instead of an AttributeError deep in the parser.
    """
    if book_file is None:
        raise NoReadableFile("This book has no uploaded file to read.")
    structure = DocumentStructure.objects.filter(book_file=book_file).first()
    if (
        structure
        and not force
        and structure.parser_version == PARSER_VERSION
        and structure.checksum == (book_file.checksum or "")
    ):
        return structure

    segments, toc = _parse_file(book_file)
    characters = annotate_narration(segments)
    seg_dicts = [s.to_dict() for s in segments]
    toc_dicts = [t.to_dict() for t in toc]

    structure, _ = DocumentStructure.objects.update_or_create(
        book_file=book_file,
        defaults={
            "segments": seg_dicts,
            "toc": toc_dicts,
            "parser_version": PARSER_VERSION,
            "checksum": book_file.checksum or "",
            "characters": characters,
        },
    )

    _update_book_denormals(book_file.book, segments)
    return structure


def annotate_narration(segments: list[Segment]) -> dict[str, str]:
    """Label each segment with who is speaking and in what mood.

    Runs once per parse and writes into the segments in place. Failure is not
    fatal: without labels the reader simply narrates in one voice, exactly as
    it did before automatic casting existed.

    Returns the book's character -> gender map, for debugging and for the UI.
    """
    if not segments:
        return {}
    try:
        from .narration import classify_segments

        labels, index = classify_segments(
            [s.text for s in segments],
            [s.kind for s in segments],
            [s.chapter_index for s in segments],
        )
        for segment, label in zip(segments, labels):
            # Plain narration is the default; storing it would bloat the row.
            if label.is_dialogue or label.tone != "neutral":
                segment.narration = label.to_dict()
        return index.to_dict()
    except Exception:  # pragma: no cover - never break a parse over this
        logger.exception("narration labelling failed; narrating in one voice")
        return {}


def _parse_file(book_file: BookFile) -> tuple[list[Segment], list[TocEntry]]:
    if book_file is None:
        # Reached when a Book row exists with no BookFile -- e.g. the book was
        # created but its upload failed. Previously this surfaced as a bare
        # "AttributeError: 'NoneType' object has no attribute 'fmt'".
        raise NoReadableFile("This book has no uploaded file to read.")
    fmt = book_file.fmt or "txt"
    with local_copy(book_file.file, suffix=f".{fmt}") as path:
        return parse_document(path, fmt)


def _update_book_denormals(book: Book, segments: list[Segment]) -> None:
    pages = {s.page for s in segments if s.page is not None}
    Book.objects.filter(pk=book.pk).update(
        total_segments=len(segments),
        total_page=max(pages) if pages else book.total_page,
        duration_estimate_ms=estimate_duration_ms(segments),
    )


def load_segments(structure: DocumentStructure) -> list[Segment]:
    return [Segment.from_dict(d) for d in structure.segments]


def load_toc(structure: DocumentStructure) -> list[TocEntry]:
    return [TocEntry.from_dict(d) for d in structure.toc]


def pages_from_structure(structure: DocumentStructure) -> dict[int, str]:
    """Reconstruct page -> text mapping (backward-compat for read-page/pages)."""
    pages: dict[int, list[str]] = {}
    for seg in structure.segments:
        page = seg.get("page")
        if page is None:
            continue
        pages.setdefault(page, []).append(seg.get("text", ""))
    return {page: "\n\n".join(parts) for page, parts in sorted(pages.items())}


def page_text(structure: DocumentStructure, page: int) -> str:
    parts = [
        seg.get("text", "")
        for seg in structure.segments
        if seg.get("page") == page
    ]
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# Cover art
# ---------------------------------------------------------------------------
def generate_cover(book_file: BookFile) -> str | None:
    """Render/extract a cover image, store it, and set ``book.cover_url``.

    PDF -> first page raster; audio -> embedded artwork (if any). Best-effort:
    returns the URL or ``None``.
    """
    try:
        if book_file.fmt == "pdf":
            data, content_type = _pdf_cover(book_file)
        elif book_file.fmt == "epub":
            data, content_type = _epub_cover(book_file)
        elif book_file.is_audio:
            data, content_type = _audio_cover(book_file)
        else:
            return None
    except Exception:  # pragma: no cover - cover art is non-critical
        logger.exception("cover generation failed for %s", book_file)
        return None

    if not data:
        return None

    ext = "png" if content_type.endswith("png") else "jpg"
    name = f"books/{book_file.book_id}/cover.{ext}"
    storage = book_file.file.storage

    # Re-generating has to overwrite rather than pile up. Django's storage
    # appends a random suffix when a name is taken, so without this a second
    # run (a re-upload, or the backfill command) would leave the old image
    # orphaned in the bucket and store the new one under a different key.
    previous = (
        Book.objects.filter(pk=book_file.book_id)
        .values_list("cover_path", flat=True)
        .first()
    )
    for stale in {name, previous}:
        if not stale:
            continue
        try:
            storage.delete(stale)
        except Exception:  # pragma: no cover - already gone, or not deletable
            logger.debug("could not remove the previous cover %s", stale)

    saved = storage.save(name, ContentFile(data))
    # Persist the storage key, not the URL: on S3/MinIO ``storage.url()``
    # returns a presigned link that expires, so saving it would leave every
    # cover broken an hour later. The serializer signs ``cover_path`` per
    # request instead.
    Book.objects.filter(pk=book_file.book_id).update(cover_path=saved)
    try:
        return storage.url(saved)
    except Exception:
        return saved


def _pdf_cover(book_file: BookFile) -> tuple[bytes, str]:
    import pymupdf

    with local_copy(book_file.file, suffix=".pdf") as path:
        doc = pymupdf.open(path)
        try:
            page = doc.load_page(0)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5))
            return pix.tobytes("png"), "image/png"
        finally:
            doc.close()


def _epub_cover(book_file: BookFile) -> tuple[bytes | None, str]:
    """Pull the cover image out of an EPUB.

    EPUBs declare their cover three different ways depending on the version
    and the tool that produced them, so try all of them before falling back to
    the first image in the book (which is the cover often enough to be worth
    it, and better than the blank tile every EPUB used to get).
    """
    import ebooklib
    from ebooklib import epub

    with local_copy(book_file.file, suffix=".epub") as path:
        book = epub.read_epub(path)

        # 1. EPUB 3: an item carrying the "cover-image" property.
        for item in book.get_items_of_type(ebooklib.ITEM_COVER):
            content = item.get_content()
            if content:
                return content, _image_type(item.get_name())

        # 2. EPUB 2: <meta name="cover" content="<item id>"/> in the OPF.
        cover_ids = [value for _, value in book.get_metadata("OPF", "cover") or []
                     if isinstance(value, str)]
        for meta in book.get_metadata("OPF", "cover") or []:
            attrs = meta[1] if len(meta) > 1 and isinstance(meta[1], dict) else {}
            if attrs.get("content"):
                cover_ids.append(attrs["content"])
        for cover_id in cover_ids:
            item = book.get_item_with_id(cover_id)
            if item is not None and item.get_content():
                return item.get_content(), _image_type(item.get_name())

        # 3. An image whose file name says what it is.
        images = list(book.get_items_of_type(ebooklib.ITEM_IMAGE))
        for item in images:
            name = item.get_name().lower()
            # "cvi" is Random House's own suffix for the cover image, and
            # turns up across a lot of commercially produced EPUBs.
            if "cover" in name or "_cvi" in name:
                content = item.get_content()
                if content:
                    return content, _image_type(item.get_name())

        # 4. Last resort: the best-looking image in the book.
        #
        # NOT the first one. In a typical commercial EPUB the first image is
        # the publisher's colophon -- Foundation's is a 90x26 logo -- while
        # the cover sits last. Judge them instead: a cover is big and taller
        # than it is wide.
        best = _best_cover_candidate(images)
        if best is not None:
            return best.get_content(), _image_type(best.get_name())
    return None, ""


# Smaller than this and it is a logo or an ornament, not cover art.
_MIN_COVER_BYTES = 8 * 1024
_MIN_COVER_WIDTH = 200


def _best_cover_candidate(images: list):
    """Pick the image most likely to be the cover, or None.

    Scored on what distinguishes cover art from the furniture around it:
    enough pixels to be a cover at all, and portrait rather than letterbox.
    """
    import io

    try:
        from PIL import Image
    except Exception:  # pragma: no cover - Pillow is a hard dependency
        Image = None

    best = None
    best_score = 0.0
    for item in images:
        data = item.get_content() or b""
        if len(data) < _MIN_COVER_BYTES:
            continue
        width = height = 0
        if Image is not None:
            try:
                with Image.open(io.BytesIO(data)) as im:
                    width, height = im.size
            except Exception:
                width = height = 0
        if width and (width < _MIN_COVER_WIDTH or height < width):
            # Too small, or wider than it is tall: a banner or a device, not
            # a book cover.
            continue
        # Among what is left, the biggest file is the cover essentially
        # always -- it is the one image meant to be looked at full-page.
        score = float(len(data))
        if score > best_score:
            best, best_score = item, score
    return best


def _image_type(name: str) -> str:
    return "image/png" if name.lower().endswith(".png") else "image/jpeg"


def _audio_cover(book_file: BookFile) -> tuple[bytes | None, str]:
    from mutagen import File as MutagenFile

    with local_copy(book_file.file, suffix=f".{book_file.fmt}") as path:
        audio = MutagenFile(path)
        if audio is None:
            return None, ""
        # ID3 APIC
        for key in getattr(audio, "tags", {}) or {}:
            if key.startswith("APIC"):
                return audio.tags[key].data, "image/jpeg"
        # MP4 cover atom
        covr = getattr(audio, "tags", {}) and audio.tags.get("covr")
        if covr:
            return bytes(covr[0]), "image/jpeg"
    return None, ""


# ---------------------------------------------------------------------------
# Native audiobook probing (durations + chapters)
# ---------------------------------------------------------------------------
def probe_audiobook(book: Book) -> None:
    """Populate per-track durations and chapter markers for an audiobook.

    Chapters come from embedded markers (m4b/ID3 chapters) when present, else
    each file becomes one chapter (file-boundary navigation).
    """
    if book.book_type != AUDIOBOOK:
        return

    files = list(book.files.order_by("order", "id"))
    AudioChapter.objects.filter(book=book).delete()

    chapter_index = 0
    elapsed_total = 0
    for f in files:
        duration_ms, markers = _probe_track(f)
        if duration_ms:
            BookFile.objects.filter(pk=f.pk).update(duration_ms=duration_ms)

        if markers:
            for title, start_ms, end_ms in markers:
                AudioChapter.objects.create(
                    book=book, book_file=f, index=chapter_index,
                    title=title, start_ms=start_ms, end_ms=end_ms,
                )
                chapter_index += 1
        else:
            AudioChapter.objects.create(
                book=book, book_file=f, index=chapter_index,
                title=f.track_title or f"Chapter {chapter_index + 1}",
                start_ms=0, end_ms=duration_ms or None,
            )
            chapter_index += 1
        elapsed_total += duration_ms or 0

    Book.objects.filter(pk=book.pk).update(
        duration_estimate_ms=elapsed_total,
        total_segments=chapter_index,
    )


def _probe_track(book_file: BookFile) -> tuple[int, list[tuple[str, int, int | None]]]:
    from mutagen import File as MutagenFile

    duration_ms = 0
    markers: list[tuple[str, int, int | None]] = []
    try:
        with local_copy(book_file.file, suffix=f".{book_file.fmt}") as path:
            audio = MutagenFile(path)
            if audio is None:
                return 0, []
            if audio.info and getattr(audio.info, "length", None):
                duration_ms = int(audio.info.length * 1000)

            chapters = getattr(audio, "chapters", None)
            if chapters:
                for i, ch in enumerate(chapters):
                    title = getattr(ch, "title", None) or f"Chapter {i + 1}"
                    start = int(getattr(ch, "start", 0) * 1000)
                    end = getattr(ch, "end", None)
                    markers.append((title, start, int(end * 1000) if end else None))
    except Exception:  # pragma: no cover
        logger.exception("audio probe failed for %s", book_file)
    return duration_ms, markers
