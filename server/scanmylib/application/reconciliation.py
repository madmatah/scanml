"""The reconciliation of the store with the documents' folders, at each start of the api, in the background.

Document by document, under the document's lock, it first adopts the scan of each page that has no record of one, as
every page of a library written before the store: the file that the document's folder holds for the page gains a
second name in the store, becomes read-only, and is recorded, the rows of a document together once its files are in
the store. Only a regular file is adopted, read without following a link: whatever else stands at the scan's name, or
nothing, is logged and left as it is. A document whose folder is a symbolic link, or whose folder of scans is one, is
logged with its id, and nothing is adopted from that folder, whose names stay as they are. Where the store already
keeps a scan for the page as another file, as after a database put back from before the store, it keeps that file
when it holds the content of the document's scan, which then becomes its second name again; when it holds another
content, the page's whole folder of the store moves to the trash first, as a deleted page's does, and the document's
scan is adopted: the store never overwrites a file.

It adopts in the same way, as its first reading, the OCR output of each page that has no reading and whose Markdown
its document's folder holds: the Markdown, the raw OCR result and the illustrations gain a second name in a reading
folder of the store, the Markdown last, and become read-only. The Markdown's presence tells a whole output, so a page
without it gets no reading, whatever else stands at its names. The reading folder is the one that those files
already are, when the store holds one that no row names, as a stop before the rows, or a reading written before the
database was put back, leaves it; otherwise a new one, under a new id. The reading records the identity that its own
raw OCR result declares of its engine, unknown when it declares none, and, read from the page's row in the
transaction that records it, the page's detected numbers and summary, its rotation when the page is read, and the
moment of its summary, or of the adoption without one. The same rule holds for the folders: nothing is adopted from
a folder of the document, of its Markdown, raw results or illustrations, that is a symbolic link.

Once the rows of a document's adoptions are committed, still under its lock, it writes the document's book.json, which
names the adopted files, since the start's own assembly of the document may have run before them. A book.json that
cannot be written is logged as a warning, and leaves the document reconciled with its adoptions, which are committed:
its next assembly, or the next start, writes it.

In the same pass it publishes again the scan and the current reading that the catalog
records for each page, so that a folder that lost a page's files, or was left on another reading of the page, shows
the recorded one again. It sends nothing to the trash, and leaves a file of someone else where it is, apart from a
copy of the stored file's own content, as a restore without hard links leaves one, which becomes the stored file
again. A page whose
record names a file that the store lacks, or keeps under another size, is logged and left as it is: no row changes
because a file is missing, since a library mounted at the wrong place would then empty the catalog. A page that has a
name the store builds no path from, its id, its key or the extension of its scan, as a row of an older catalog may
hold, is logged with its document's id and left as it is, and the other pages of its document are reconciled and
adopted; a document whose own id the store refuses fails as a whole.

It then counts the folders of the store that no row names, and never moves one: a catalog that is empty or older by
mistake would otherwise send the whole store to the trash.

A document that fails is logged and the others go on; a failure outside a document is logged as an error. Either way
the reconciliation ends, with one line that sums it up, and what was given to `start` then runs, so that pages are
read all the same. Only a reconciliation that `aclose` cancels runs nothing after it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePath

from ..domain.pages import date_ocr_output, recall_rotation_of_ocr_output
from ..domain.readings import (
    EngineIdentity,
    build_reading_id,
    choose_folder_to_adopt,
    holds_whole_output,
    read_engine_identity,
)
from ..domain.records import DocumentRecord, PageRecord, ReadingFile, ReadingRecord, ScanRecord
from .book_files import BookFiles
from .catalog import NewReading, ReconciledCatalog
from .clock import Clock
from .library import LibraryService
from .library_files import ReconciledLibraryFiles, Republication
from .store import (
    ReadingAddress,
    ReconciledStore,
    StoreHoldsAnotherScan,
    StorePathRefused,
    find_reading_files_not_as_recorded,
    find_scan_not_as_recorded,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class _DocumentOutcome:
    adopted_scan_count: int = 0
    adopted_reading_count: int = 0
    unread_page_count: int = 0
    changed_path_count: int = 0
    path_left_alone_count: int = 0


@dataclass(frozen=True)
class _AdoptedReading:
    id: str
    engine: EngineIdentity
    files: tuple[ReadingFile, ...]


@dataclass(frozen=True)
class _PublishedDocument:
    folder: PurePath
    linked_folders: Sequence[PurePath]


@dataclass(frozen=True)
class _PageOutcome:
    adopted_scan_record: ScanRecord | None = None
    adopted_reading: _AdoptedReading | None = None
    republications: tuple[Republication, ...] = ()


class StoreReconciliation:
    def __init__(
        self,
        catalog: ReconciledCatalog,
        files: ReconciledLibraryFiles,
        store: ReconciledStore,
        book_files: BookFiles,
        library: LibraryService,
        clock: Clock,
    ) -> None:
        self._catalog = catalog
        self._files = files
        self._store = store
        self._book_files = book_files
        self._library = library
        self._clock = clock
        self._task: asyncio.Task[None] | None = None

    def start(self, run_once_ended: Callable[[], None]) -> None:
        self._task = asyncio.create_task(self._run_then(run_once_ended), name="store-reconciliation")

    async def aclose(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _run_then(self, run_once_ended: Callable[[], None]) -> None:
        await self.run()
        run_once_ended()

    async def run(self) -> None:
        read_time = asyncio.get_running_loop().time
        started_at = read_time()
        outcomes: list[_DocumentOutcome] = []
        failed_document_ids: list[str] = []
        unnamed_folder_count = 0
        try:
            for document_id in sorted(self._catalog.list_document_ids()):
                try:
                    outcome = await self._reconcile_document(document_id)
                # Whatever fails in one document, a disk error or a file the api may not link, the others are
                # reconciled, and the next start tries this one again.
                except Exception:
                    log.exception("document %s: cannot reconcile its folder with the store", document_id)
                    failed_document_ids.append(document_id)
                    continue
                outcomes.append(outcome)
            unnamed_folder_count = await self._count_unnamed_folders()
        # The pages that wait must be read all the same: the reconciliation ends, and says what stopped it.
        except Exception:
            log.exception("the reconciliation of the store stopped before its end")
        log.info(
            "store reconciled in %.1f s: %d document(s) reconciled, %d failed, %d scan(s) and %d reading(s) adopted,"
            " %d page(s) without a reading, %d file(s) of someone else left alone,"
            " %d folder(s) of the store that no row names",
            read_time() - started_at,
            len(outcomes),
            len(failed_document_ids),
            sum(outcome.adopted_scan_count for outcome in outcomes),
            sum(outcome.adopted_reading_count for outcome in outcomes),
            sum(outcome.unread_page_count for outcome in outcomes),
            sum(outcome.path_left_alone_count for outcome in outcomes),
            unnamed_folder_count,
        )

    async def _reconcile_document(self, document_id: str) -> _DocumentOutcome:
        async with self._library.hold_document(document_id):
            document = self._catalog.get_document(document_id)
            if document is None:
                return _DocumentOutcome()
            self._store.locate_document(document_id)
            pages = self._catalog.list_pages(document_id)
            published_folder = self._files.locate_document(document.slug)
            linked_folders = await asyncio.to_thread(self._store.find_linked_folders, published_folder)
            for linked_folder in linked_folders:
                log.warning(
                    "document %s: %s is a symbolic link: nothing is adopted from it, and the names it holds stay as"
                    " they are",
                    document.id,
                    linked_folder,
                )
            published_document = _PublishedDocument(published_folder, linked_folders)
            republications: list[Republication] = []
            adopted_scan_records: dict[str, ScanRecord] = {}
            adopted_readings: dict[str, _AdoptedReading] = {}
            for page in pages:
                reading = None if page.reading_id is None else self._catalog.get_reading(page.reading_id)
                named_reading_ids = [] if page.reading_id is not None else self._catalog.list_reading_ids(page.id)
                # One page for each call into a thread: a shutdown, which cannot stop a thread, waits for one page.
                page_outcome = await asyncio.to_thread(
                    self._reconcile_page, document, page, reading, named_reading_ids, published_document
                )
                republications += page_outcome.republications
                if page_outcome.adopted_scan_record is not None:
                    adopted_scan_records[page.id] = page_outcome.adopted_scan_record
                if page_outcome.adopted_reading is not None:
                    adopted_readings[page.id] = page_outcome.adopted_reading
            # One transaction for the document, once its files are in the store: a stop before it leaves no row
            # ahead of a file, and the next start finds the same files in the store and records them.
            with self._catalog.open_transaction():
                for page_id, scan_record in adopted_scan_records.items():
                    self._catalog.record_scan(page_id, scan_record)
                for page_id, adopted_reading in adopted_readings.items():
                    self._record_adopted_reading(page_id, adopted_reading)
            if adopted_scan_records or adopted_readings:
                await self._write_book(document)
        outcome = _DocumentOutcome(
            adopted_scan_count=len(adopted_scan_records),
            adopted_reading_count=len(adopted_readings),
            unread_page_count=sum(page.reading_id is None for page in pages) - len(adopted_readings),
            changed_path_count=sum(len(republication.changed_paths) for republication in republications),
            path_left_alone_count=sum(len(republication.paths_left_alone) for republication in republications),
        )
        if adopted_scan_records or adopted_readings:
            log.info(
                "document %s: %d scan(s) and %d reading(s) adopted into the store",
                document.slug,
                len(adopted_scan_records),
                len(adopted_readings),
            )
        if outcome.changed_path_count or outcome.path_left_alone_count:
            log.info(
                "document %s: %d name(s) made again or removed, %d file(s) of someone else left alone",
                document.slug,
                outcome.changed_path_count,
                outcome.path_left_alone_count,
            )
        return outcome

    async def _write_book(self, document: DocumentRecord) -> None:
        book = self._catalog.describe_book(document.id)
        if book is None:
            return
        try:
            await asyncio.to_thread(self._book_files.write_book, book)
        except OSError as exc:
            log.warning(
                "document %s: cannot write its book.json once its adoptions are recorded, which its next assembly or"
                " the next start writes: %s",
                document.slug,
                exc,
            )

    def _record_adopted_reading(self, page_id: str, adopted_reading: _AdoptedReading) -> None:
        # Read here, in the transaction, and not when the page's files were looked at: the page may have been
        # queued again since, without the document's lock, and the rotation recorded must be that of its OCR output.
        page = self._catalog.get_page(page_id)
        if page is None:
            raise LookupError(f"the page {page_id} left the catalog while its document was held")
        self._catalog.adopt_reading(
            page_id,
            NewReading(
                id=adopted_reading.id,
                engine=adopted_reading.engine,
                rotation=recall_rotation_of_ocr_output(page.status, page.rotation),
                detected_numbers=page.detected_numbers,
                summary=page.ocr,
                created_at=date_ocr_output(page.ocr, self._clock.now()),
                files=adopted_reading.files,
            ),
        )

    def _reconcile_page(
        self,
        document: DocumentRecord,
        page: PageRecord,
        reading: ReadingRecord | None,
        named_reading_ids: Collection[str],
        published_document: _PublishedDocument,
    ) -> _PageOutcome:
        try:
            stored_page = self._store.locate_page(document.id, page.id)
            self._store.locate_scan(document.id, page.id, page.scan_ext)
            self._store.check_key(page.key)
        except StorePathRefused as exc:
            log.warning(
                "page %s of the document %s: the store builds no path from one of its names (%s): the page is left as"
                " it is",
                page.key,
                document.id,
                exc,
            )
            return _PageOutcome()
        adopted_scan_record = (
            self._adopt_scan(document, page, published_document.linked_folders) if page.scan_record is None else None
        )
        adopted_reading = (
            self._adopt_reading(document, page, named_reading_ids, published_document.folder)
            if page.reading_id is None
            else None
        )
        # The scan just adopted too: where the store kept its content already, the document's folder holds a copy.
        republications = self._publish_page_again(
            document, page, adopted_scan_record or page.scan_record, reading, stored_page
        )
        return _PageOutcome(adopted_scan_record, adopted_reading, tuple(republications))

    def _adopt_reading(
        self,
        document: DocumentRecord,
        page: PageRecord,
        named_reading_ids: Collection[str],
        published_folder: PurePath,
    ) -> _AdoptedReading | None:
        ocr_output = self._store.identify_published_ocr_output(page.key, published_folder)
        for path in ocr_output.paths_left_alone:
            log.warning(
                "page %s of %s: its folder holds no regular file at %s: what stands at that name is not adopted, and"
                " is left as it is",
                page.key,
                document.slug,
                path,
            )
        if not holds_whole_output(ocr_output.markdown_path, ocr_output.files):
            return None
        unnamed_folders = {
            reading_id: stored_files
            for reading_id, stored_files in self._store.identify_reading_folders(document.id, page.id).items()
            if reading_id not in named_reading_ids
        }
        reading_id = choose_folder_to_adopt(ocr_output.markdown_path, ocr_output.files, unnamed_folders)
        address = ReadingAddress(document.id, page.id, reading_id or build_reading_id(secrets.token_bytes(16)))
        stored_reading = self._store.adopt_reading(address, page.key, published_folder, ocr_output.files)
        engine = read_engine_identity(self._store.read_declared_engine(address, page.key))
        return _AdoptedReading(address.reading_id, engine, stored_reading.files)

    def _adopt_scan(
        self, document: DocumentRecord, page: PageRecord, linked_folders: Sequence[PurePath]
    ) -> ScanRecord | None:
        published_scan = self._files.locate_scan(document.slug, page.key, page.scan_ext)
        if any(linked_folder in published_scan.parents for linked_folder in linked_folders):
            return None
        try:
            stored_scan = self._store.adopt_scan(document.id, page.id, page.scan_ext, published_scan)
        except StoreHoldsAnotherScan:
            trash_folder = self._files.trash_stored_page(
                document.slug, page.key, self._store.locate_page(document.id, page.id)
            )
            log.warning(
                "page %s of %s: the store kept another scan for the page than the one its document's folder holds:"
                " its folder of the store moved to %s, and the scan of the document's folder is adopted",
                page.key,
                document.slug,
                trash_folder,
            )
            stored_scan = self._store.adopt_scan(document.id, page.id, page.scan_ext, published_scan)
        if stored_scan is None:
            log.warning(
                "page %s of %s: its folder holds no regular file at the name of its scan: no scan is adopted, and"
                " what stands at that name is left as it is",
                page.key,
                document.slug,
            )
            return None
        return stored_scan.record

    def _publish_page_again(
        self,
        document: DocumentRecord,
        page: PageRecord,
        scan_record: ScanRecord | None,
        reading: ReadingRecord | None,
        stored_page: PurePath,
    ) -> list[Republication]:
        republications = []
        if scan_record is not None:
            scan_not_as_recorded = find_scan_not_as_recorded(
                self._store, document.id, page.id, page.scan_ext, scan_record
            )
            if scan_not_as_recorded is None:
                stored_scan = self._store.locate_scan(document.id, page.id, page.scan_ext)
                republications.append(
                    self._files.republish_scan(
                        document.slug, page.key, page.scan_ext, stored_scan, stored_page=stored_page
                    )
                )
            else:
                stored_size_bytes = scan_not_as_recorded.stored_size_bytes
                log.warning(
                    "page %s of %s: the store %s, not the %d bytes recorded: the page is left as it is",
                    page.key,
                    document.slug,
                    "lacks its scan" if stored_size_bytes is None else f"keeps a scan of {stored_size_bytes} bytes",
                    scan_not_as_recorded.recorded_size_bytes,
                )
        if reading is not None:
            address = ReadingAddress(document.id, page.id, reading.id)
            paths_not_as_recorded = find_reading_files_not_as_recorded(self._store, address, reading.files)
            if paths_not_as_recorded:
                log.warning(
                    "page %s of %s: the store lacks files of its reading %s, or keeps them under another size (%s):"
                    " the page is left as it is",
                    page.key,
                    document.slug,
                    reading.id,
                    ", ".join(paths_not_as_recorded),
                )
            else:
                republications.append(
                    self._files.republish_reading(
                        document.slug,
                        page.key,
                        self._store.locate_reading(address),
                        [file.path for file in reading.files],
                        stored_page=stored_page,
                    )
                )
        for republication in republications:
            for path in republication.paths_left_alone:
                log.info("page %s of %s: %s is a file of someone else, left as it is", page.key, document.slug, path)
        return republications

    async def _count_unnamed_folders(self) -> int:
        unnamed_folder_count = 0
        for document_folder in await asyncio.to_thread(self._store.list_document_folders):
            # Under the document's lock, no upload has a scan in the store that its row does not name yet.
            async with self._library.hold_document(document_folder):
                if self._catalog.get_document(document_folder) is None:
                    unnamed_folders = [f"the document {document_folder}"]
                else:
                    page_folders = await asyncio.to_thread(self._store.list_page_folders, document_folder)
                    unnamed_folders = self._select_unnamed_folders(document_folder, page_folders)
            for unnamed_folder in unnamed_folders:
                log.warning("the store keeps a folder that no row names, left where it is: that of %s", unnamed_folder)
            unnamed_folder_count += len(unnamed_folders)
        return unnamed_folder_count

    def _select_unnamed_folders(self, document_id: str, page_folders: Mapping[str, Sequence[str]]) -> list[str]:
        page_ids = set(self._catalog.list_page_ids(document_id))
        unnamed_folders = []
        for page_folder, reading_folders in page_folders.items():
            if page_folder not in page_ids:
                unnamed_folders.append(f"the page {page_folder} of the document {document_id}")
                continue
            reading_ids = set(self._catalog.list_reading_ids(page_folder))
            unnamed_folders += [
                f"the reading {reading_folder} of the page {page_folder} of the document {document_id}"
                for reading_folder in reading_folders
                if reading_folder not in reading_ids
            ]
        return unnamed_folders
