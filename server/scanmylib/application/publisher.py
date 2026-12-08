"""Turns records into the library files read by agents, and into the sections a document's preview shows.

Methods doing file I/O are meant to run in a worker thread: they only use the
records they are given, never the catalog.

document.md takes the text of each page from the store, as its current reading holds it, and never from the page's
file in the document's folder, which someone else may have replaced. A page that is read and has no recorded reading,
as a library written before the store holds until the reconciliation adopts it, is the one exception: the store keeps
nothing of it, and its text is the Markdown that its document's folder holds for it, empty when that file is missing.
A page whose recorded reading has no Markdown in the store has no text to give: it is logged at each assembly, with
its document and its reading, and document.md marks it rather than show it as a blank page. A page one of whose names
the store builds no path from is one that the store does not hold: it takes its text from its document's folder too.

Publishing a document first gives each of its pages the names that it lost in the document's folder, those of its
scan and of its current reading, as the library's files put them back, and makes none of a scan, or of a reading,
whose files the store does not keep as they were recorded: the guard that the start of the api applies, so that both
converge on the same names. Each page that is left so is logged, at each assembly. A name that cannot be put back
never stops the document: the failure is logged with its page, the scan and the reading each on its own, so that
neither stops the other, the other pages go on, and the two files are written.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePath

from ..domain import assemble, timestamps
from ..domain.records import DocumentRecord, PageRecord, ReadingRecord
from .clock import Clock
from .library_files import PublishedFiles, ReadingPathRefused
from .store import (
    PublishedStore,
    ReadingAddress,
    StorePathRefused,
    find_reading_files_not_as_recorded,
    find_scan_not_as_recorded,
)

log = logging.getLogger(__name__)


def _meta(document: DocumentRecord) -> assemble.DocumentMeta:
    return assemble.DocumentMeta(
        id=document.id,
        slug=document.slug,
        title=document.title,
        author=document.author,
        kind=document.kind,
        notes=document.notes,
        created_at=document.created_at,
        updated_at=document.updated_at,
    )


def _entry(page: PageRecord) -> assemble.PageEntry:
    return assemble.PageEntry(
        id=page.id,
        key=page.key,
        status=page.status,
        number=page.number,
        number_source=page.number_source,
        in_document=page.in_document,
        excluded=page.excluded,
        duplicate_of=page.duplicate_of,
        position=page.position,
        placement=page.placement,
        session_id=page.session_id,
        seq=page.seq,
        captured_at=page.captured_at,
        scan_file=f"scans/{page.key}.{page.scan_ext}",
        image_count=page.ocr["images"] if page.ocr else 0,
        engine=page.ocr["model"] if page.ocr else None,
    )


def _reading_order(pages: Sequence[PageRecord]) -> list[assemble.PageEntry]:
    """Entries of the pages of document.md; `pages` must be in the catalog's order (by rank)."""
    return [_entry(page) for page in pages if page.in_document]


@dataclass(frozen=True)
class DocumentSections:
    sections: tuple[assemble.Section, ...]
    markdown_by_page_key: Mapping[str, str]


class Publisher:
    def __init__(self, files: PublishedFiles, store: PublishedStore, clock: Clock) -> None:
        self._files = files
        self._store = store
        self._clock = clock

    def publish_document(
        self, document: DocumentRecord, pages: Sequence[PageRecord], current_readings: Sequence[ReadingRecord]
    ) -> None:
        """`pages` in the catalog's order, by rank; `current_readings` in any order, none for a page that has no
        recorded reading."""
        self._put_back_missing_names(document, pages, current_readings)
        self.write_document(document, pages)

    def _put_back_missing_names(
        self, document: DocumentRecord, pages: Sequence[PageRecord], current_readings: Sequence[ReadingRecord]
    ) -> None:
        current_reading_by_page_id = {reading.page_id: reading for reading in current_readings}
        name_count = sum(
            len(self._put_back_names_of_page(document, page, current_reading_by_page_id.get(page.id))) for page in pages
        )
        if name_count:
            log.info("document %s: %d missing name(s) of its pages put back", document.slug, name_count)

    def _put_back_names_of_page(
        self, document: DocumentRecord, page: PageRecord, current_reading: ReadingRecord | None
    ) -> list[str]:
        try:
            stored_page = self._store.locate_page(document.id, page.id)
            stored_scan = self._store.locate_scan(document.id, page.id, page.scan_ext)
            self._store.check_key(page.key)
        except StorePathRefused as exc:
            log.warning(
                "page %s of %s: the store builds no path from one of its names (%s): none of its names is put back",
                page.key,
                document.slug,
                exc,
            )
            return []
        names_put_back = list(
            self._put_back_or_warn(
                document,
                page,
                "the missing name of its scan",
                lambda: self._put_back_scan(document, page, stored_scan, stored_page),
            )
        )
        if current_reading is not None:
            names_put_back += self._put_back_or_warn(
                document,
                page,
                "the missing names of its reading",
                lambda: self._put_back_reading(document, page, current_reading, stored_page),
            )
        return names_put_back

    def _put_back_or_warn(
        self, document: DocumentRecord, page: PageRecord, missing_names: str, put_back: Callable[[], tuple[str, ...]]
    ) -> tuple[str, ...]:
        try:
            return put_back()
        except (OSError, ReadingPathRefused, StorePathRefused) as exc:
            log.warning(
                "page %s of %s: cannot put %s back (%s): its document is written all the same, and its next change"
                " tries again",
                page.key,
                document.slug,
                missing_names,
                exc,
            )
            return ()

    def _put_back_scan(
        self, document: DocumentRecord, page: PageRecord, stored_scan: PurePath, stored_page: PurePath
    ) -> tuple[str, ...]:
        if page.scan_record is None:
            return ()
        scan_not_as_recorded = find_scan_not_as_recorded(
            self._store, document.id, page.id, page.scan_ext, page.scan_record
        )
        if scan_not_as_recorded is not None:
            stored_size_bytes = scan_not_as_recorded.stored_size_bytes
            log.warning(
                "page %s of %s: the store %s, not the %d bytes recorded: the name of its scan is not put back",
                page.key,
                document.slug,
                "lacks its scan" if stored_size_bytes is None else f"keeps a scan of {stored_size_bytes} bytes",
                scan_not_as_recorded.recorded_size_bytes,
            )
            return ()
        return self._files.put_back_scan(document.slug, page.key, page.scan_ext, stored_scan, stored_page=stored_page)

    def _put_back_reading(
        self, document: DocumentRecord, page: PageRecord, current_reading: ReadingRecord, stored_page: PurePath
    ) -> tuple[str, ...]:
        address = ReadingAddress(document.id, page.id, current_reading.id)
        paths_not_as_recorded = find_reading_files_not_as_recorded(self._store, address, current_reading.files)
        if paths_not_as_recorded:
            log.warning(
                "page %s of %s: the store lacks files of its reading %s, or keeps them under another size (%s):"
                " the names of its reading are not put back",
                page.key,
                document.slug,
                current_reading.id,
                ", ".join(paths_not_as_recorded),
            )
            return ()
        return self._files.put_back_reading(
            document.slug,
            page.key,
            self._store.locate_reading(address),
            [file.path for file in current_reading.files],
            stored_page=stored_page,
        )

    def write_document(self, document: DocumentRecord, pages: Sequence[PageRecord]) -> None:
        """Rewrite document.md and document.json (`pages` in the catalog's order, by rank)."""
        reading = _reading_order(pages)
        sections = assemble.document_sections(reading, numbered=any(e.number for e in reading))
        source = assemble.source_label([e.engine for e in reading if e.engine])
        meta = _meta(document)
        pages_by_key = {page.key: page for page in pages}
        markdown = assemble.render_document_markdown(
            meta,
            sections,
            lambda key: self._read_page_markdown(document, pages_by_key[key]),
            source=source,
            pages_scanned=len(reading),
            coverage=document.coverage,
        )
        metadata = assemble.render_document_metadata(
            meta,
            [_entry(page) for page in pages],
            source=source,
            pages_scanned=len(reading),
            coverage=document.coverage,
        )
        self._files.write_document(document.slug, markdown, metadata)

    def _read_page_markdown(self, document: DocumentRecord, page: PageRecord) -> str | None:
        if page.reading_id is None:
            return self._files.read_page_markdown(document.slug, page.key)
        address = ReadingAddress(document.id, page.id, page.reading_id)
        try:
            markdown = self._store.read_reading_markdown(address, page.key)
        except StorePathRefused:
            return self._files.read_page_markdown(document.slug, page.key)
        if markdown is None:
            log.warning(
                "page %s of %s: the store lacks the Markdown of its reading %s: document.md marks the page as"
                ' "reading missing", without a text',
                page.key,
                document.slug,
                page.reading_id,
            )
        return markdown

    def write_index(self, documents: Sequence[DocumentRecord]) -> None:
        """Rewrite INDEX.md and library.json."""
        entries = [
            assemble.IndexEntry(_meta(document), document.pages_in_document, document.coverage)
            for document in documents
        ]
        generated_at = timestamps.iso(self._clock.now())
        self._files.write_index(
            assemble.render_index_markdown(entries, generated_at),
            assemble.render_index_metadata(entries, generated_at),
        )

    def read_document_sections(self, document: DocumentRecord, pages: Sequence[PageRecord]) -> DocumentSections:
        reading = _reading_order(pages)
        sections = assemble.document_sections(reading, numbered=any(e.number for e in reading))
        return DocumentSections(
            sections=tuple(sections),
            markdown_by_page_key={
                section.key: self._files.read_page_markdown(document.slug, section.key)
                for section in sections
                if isinstance(section, assemble.PageSection)
            },
        )
