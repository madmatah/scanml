"""Documents and pages: the catalog kept in sync with the library folder.

Every mutation goes through `LibraryService`:

* changes to the catalog happen in one transaction, without awaiting inside it, and
  end with `_refresh_layout`, which recomputes page numbers, duplicates,
  reading order and coverage (ordering.py) and stores them;
* file changes in a document folder happen under that document's lock, so a
  deletion (move to the trash) never races with a write into the folder;
* a scan, and a reading, is written to the store, then published in its document
  folder, then recorded: a row never names a file that is not there, and a
  publication that fails puts the page's current reading back in the folder;
* a reading made current appends its line to the page's journal, in the
  transaction that makes it current;
* a reading that the owner chooses is published under the document's lock,
  then recorded only if the page is still as the choice saw it, since a
  change of rotation and a page queued again take no document's lock;
* a kept page stops being kept when a reading that its owner asked for
  becomes its current one, in the transaction that makes it current;
* a re-read request of a canceled book re-read that waits again, after an
  attempt retried or released, or at the start, after a request left being
  read waits again, is deleted in the same transaction, so that a canceled
  re-read never reads a page again;
* document.md / document.json / INDEX.md / library.json are rewritten by a
  debounced background batch (`schedule`), or immediately via `flush`;
* each rewrite of a document first puts back the names that its pages lost
  in its folder, under the document's lock, except in a document one of whose
  completions was canceled, whose names wait for the next start of the api.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import PurePath

from ..domain import ordering
from ..domain.documents import check_document_changes, prepare_new_document, propose_slugs, summarize_layout
from ..domain.pages import (
    AttemptOutcome,
    conclude_failed_attempt,
    conclude_released_attempt,
    find_reading_choice_refusal,
    is_claim_current,
    is_page_as_seen,
    propose_page_keys,
    summarize_ocr,
)
from ..domain.reading_journal import (
    ReadingChange,
    ReadingChangeCause,
    ReadingChangeRecord,
    choose_new_reading_cause,
    ends_the_kept_state,
)
from ..domain.readings import build_reading_id
from ..domain.records import (
    Conflict,
    DocumentChanges,
    DocumentRecord,
    NotFound,
    PageChanges,
    PageClaim,
    PageRecord,
    PageUpload,
    ReadingRecord,
    ReadingSettings,
    ScanRecord,
)
from ..domain.rereads import (
    RereadOutcome,
    conclude_failed_reread,
    conclude_released_reread,
    is_read_again_by_a_reread,
    needs_new_reread_request,
    updates_its_document,
)
from .catalog import Catalog, InterruptedReadings, NewPage, NewReading, QueueCounts
from .clock import Clock
from .debounce import DebouncedBatch
from .library_files import LibraryFiles
from .ocr_engine import PageOcrOutput
from .publisher import DocumentSections, Publisher
from .scan_images import ImageRejected, ScanImages
from .store import ReadingAddress, Store, StoreHoldsAnotherScan, StorePathRefused, find_reading_files_not_as_recorded
from .thumbnails import Thumbnails

log = logging.getLogger(__name__)


class LibraryService:
    def __init__(
        self,
        catalog: Catalog,
        files: LibraryFiles,
        store: Store,
        thumbnails: Thumbnails,
        publisher: Publisher,
        clock: Clock,
        scan_images: ScanImages,
        *,
        assembly_delay_seconds: float,
    ) -> None:
        self._catalog = catalog
        self._files = files
        self._store = store
        self._thumbnails = thumbnails
        self._clock = clock
        self._scan_images = scan_images
        self._publisher = publisher
        self._locks: dict[str, asyncio.Lock] = {}
        #: Ids of the pages whose upload is being stored (the catalog does not hold them yet).
        self._storing: set[str] = set()
        #: A canceled completion leaves the document's lock while its publication's thread may still be writing the
        #: page's names: a put-back beside it could leave names of two readings, so none runs there until the api
        #: stops.
        self._documents_with_a_canceled_completion: set[str] = set()
        self._assembly = DebouncedBatch(self._assemble, assembly_delay_seconds)
        self._work_listeners: list[Callable[[], None]] = []

    # -- lifecycle -----------------------------------------------------------

    def start(self) -> InterruptedReadings:
        """Prepare folders, recover an interrupted run, start the assembly batch.

        Returns the number of pages that were being processed and are re-queued, and of re-reads that were being read
        and wait again.
        """
        self._files.prepare()
        self._thumbnails.prepare()
        with self._catalog.open_transaction():
            interrupted_readings = self._catalog.requeue_interrupted_pages()
            deleted_page_ids = self._catalog.delete_canceled_reread_requests()
            document_ids = self._catalog.list_document_ids()
            for document_id in document_ids:
                self._refresh_layout(document_id)
        self._assembly.start()
        for document_id in document_ids:
            self._assembly.schedule(document_id)
        self._assembly.schedule()
        # A request of a canceled book re-read that waited again is deleted, and so no longer waits.
        return replace(
            interrupted_readings,
            waiting_again_reread_count=interrupted_readings.waiting_again_reread_count - len(deleted_page_ids),
        )

    async def aclose(self) -> None:
        await self._assembly.aclose()

    def add_work_listener(self, listener: Callable[[], None]) -> None:
        """Call `listener` whenever pages are queued for OCR."""
        self._work_listeners.append(listener)

    def _work_queued(self) -> None:
        for listener in self._work_listeners:
            listener()

    def _lock(self, document_id: str) -> asyncio.Lock:
        return self._locks.setdefault(document_id, asyncio.Lock())

    def hold_document(self, document_id: str) -> asyncio.Lock:
        """The lock under which the files of a document change: whoever holds it meets no upload, no new reading, no
        deletion and no assembly in that document."""
        return self._lock(document_id)

    # -- queries -------------------------------------------------------------

    def list_documents(self) -> list[DocumentRecord]:
        return self._catalog.list_documents()

    def get_document(self, document_id: str) -> DocumentRecord | None:
        return self._catalog.get_document(document_id)

    def require_document(self, document_id: str) -> DocumentRecord:
        document = self.get_document(document_id)
        if document is None:
            raise NotFound("document not found")
        return document

    def list_pages(self, document_id: str) -> list[PageRecord]:
        """Pages of a document in the catalog's order (reading order first)."""
        return self._catalog.list_pages(document_id)

    def get_page(self, page_id: str) -> PageRecord | None:
        return self._catalog.get_page(page_id)

    def require_page(self, page_id: str) -> PageRecord:
        page = self.get_page(page_id)
        if page is None:
            raise NotFound("page not found")
        return page

    def list_reading_changes(self, page_id: str) -> list[ReadingChangeRecord]:
        self.require_page(page_id)
        return self._catalog.list_reading_changes(page_id)

    def count_queue(self) -> QueueCounts:
        return self._catalog.count_queue()

    def scan_path(self, page: PageRecord, document: DocumentRecord) -> PurePath:
        return self._files.locate_scan(document.slug, page.key, page.scan_ext)

    async def thumbnail(self, page: PageRecord) -> PurePath:
        if not await asyncio.to_thread(self._thumbnails.is_stored, page.id):
            scan = self.scan_path(page, self.require_document(page.document_id))
            thumbnail = await asyncio.to_thread(self._scan_images.make_thumbnail, scan, page.rotation)
            await asyncio.to_thread(self._thumbnails.store, page.id, thumbnail)
        return self._thumbnails.locate(page.id)

    async def page_markdown(self, page: PageRecord) -> str:
        document = self.require_document(page.document_id)
        return await asyncio.to_thread(self._files.read_page_markdown, document.slug, page.key)

    async def read_document_sections(self, document: DocumentRecord) -> DocumentSections:
        pages = self.list_pages(document.id)
        return await asyncio.to_thread(self._publisher.read_document_sections, document, pages)

    async def document_markdown(self, document: DocumentRecord) -> str:
        """Current document.md (written now if a rewrite is pending or the file is missing)."""
        await self._assembly.flush(document.id)
        if not await asyncio.to_thread(self._files.has_document_markdown, document.slug):
            self._assembly.schedule(document.id)
            await self._assembly.flush(document.id)
        return await asyncio.to_thread(self._files.read_document_markdown, document.slug)

    def document_file(self, document: DocumentRecord, relative: str) -> PurePath | None:
        return self._files.resolve_document_file(document.slug, relative)

    async def export_entries(self, document: DocumentRecord, include_scans: bool) -> Sequence[tuple[str, PurePath]]:
        await self._assembly.flush(document.id)
        return await asyncio.to_thread(self._files.export_entries, document.slug, include_scans)

    # -- documents -----------------------------------------------------------

    async def put_document(self, document_id: str, changes: DocumentChanges) -> tuple[DocumentRecord, bool]:
        """Create the document, or update it if it exists. Returns (document, created)."""
        async with self._lock(document_id):
            if self.get_document(document_id) is not None:  # checked under the lock: retries race
                return self.update_document(document_id, changes), False
            new_document = prepare_new_document(changes)
            moment = self._clock.now()
            with self._catalog.open_transaction():
                slug = self._free_slug(new_document.title)
                self._catalog.add_document(document_id, slug, new_document, moment)
                self._refresh_layout(document_id)
            await asyncio.to_thread(self._files.create_folder, slug)
        self._assembly.schedule(document_id)
        return self.require_document(document_id), True

    def update_document(self, document_id: str, changes: DocumentChanges) -> DocumentRecord:
        self.require_document(document_id)
        check_document_changes(changes)
        if changes != DocumentChanges():
            with self._catalog.open_transaction():
                self._catalog.update_document(document_id, changes)
                self._touch(document_id)
            self._assembly.schedule(document_id)
        return self.require_document(document_id)

    async def delete_document(self, document_id: str) -> bool:
        """Move the document folder to the trash and forget the document."""
        async with self._lock(document_id):
            document = self.get_document(document_id)
            if document is None:
                return False
            page_ids = self._catalog.list_page_ids(document_id)
            trashed = await asyncio.to_thread(
                self._files.trash_document, document.slug, self._store.locate_document(document_id)
            )
            with self._catalog.open_transaction():
                self._catalog.remove_document(document_id)
            await asyncio.to_thread(self._thumbnails.remove, page_ids)
        log.info("document %s deleted, folder moved to %s", document.slug, trashed)
        self._assembly.schedule()
        return True

    def _free_slug(self, title: str) -> str:
        return next(
            slug
            for slug in propose_slugs(title)
            if not self._catalog.is_slug_taken(slug) and not self._files.has_folder(slug)
        )

    def _touch(self, document_id: str) -> None:
        self._catalog.touch_document(document_id, self._clock.now())

    # -- pages ---------------------------------------------------------------

    async def add_page(self, document_id: str, upload: PageUpload) -> tuple[PageRecord, bool]:
        """Store an uploaded scan and queue it. Returns (page, created); idempotent on page id."""
        self.require_document(document_id)
        existing = self.get_page(upload.page_id)
        if existing is not None:
            return self._same_document(existing, document_id), False
        info, thumbnail = await asyncio.to_thread(self._scan_images.ingest_scan, upload.data)
        captured = upload.captured_at or self._clock.now()
        async with self._lock(document_id):
            document = self.require_document(document_id)
            existing = self.get_page(upload.page_id)
            if existing is not None:  # the same page, uploaded twice concurrently
                return self._same_document(existing, document_id), False
            # Same page id being stored right now: into another document, since
            # this document's lock is held. Checked and reserved without awaiting.
            if upload.page_id in self._storing:
                raise Conflict("page_id already used by another document")
            self._storing.add(upload.page_id)
            try:
                key = self._free_key(document_id, captured, upload.page_id)
                scan_record = await asyncio.to_thread(self._store_scan, document, key, info.ext, upload, thumbnail)
                uploaded = self._clock.now()
                with self._catalog.open_transaction():
                    self._catalog.add_page(
                        NewPage(
                            id=upload.page_id,
                            document_id=document_id,
                            key=key,
                            scan=info,
                            scan_record=scan_record,
                            session_id=upload.session_id,
                            seq=upload.seq,
                            hint_number=upload.hint_number,
                            captured_at=captured,
                            uploaded_at=uploaded,
                        )
                    )
                    self._touch(document_id)
                    self._refresh_layout(document_id)
            finally:
                self._storing.discard(upload.page_id)
        self._assembly.schedule(document_id)
        self._work_queued()
        return self.require_page(upload.page_id), True

    @staticmethod
    def _same_document(page: PageRecord, document_id: str) -> PageRecord:
        if page.document_id != document_id:
            raise Conflict("page_id already used by another document")
        return page

    def _free_key(self, document_id: str, captured: datetime, page_id: str) -> str:
        for key in propose_page_keys(captured, page_id):
            if not self._catalog.is_key_taken(document_id, key):
                return key
        raise Conflict("page key already in use")

    def _store_scan(
        self, document: DocumentRecord, key: str, extension: str, upload: PageUpload, thumbnail: bytes
    ) -> ScanRecord:
        try:
            stored_scan = self._store.write_scan(document.id, upload.page_id, extension, upload.data)
        except StoreHoldsAnotherScan:
            # No row names the page, so nothing names that folder either: a page deleted while an earlier release
            # ran on the library, then sent again under its id.
            trash_folder = self._files.trash_stored_page(
                document.slug, key, self._store.locate_page(document.id, upload.page_id)
            )
            log.info(
                "page %s of %s: the store kept another scan under its id, and its folder there moved to %s",
                key,
                document.slug,
                trash_folder,
            )
            stored_scan = self._store.write_scan(document.id, upload.page_id, extension, upload.data)
        self._files.publish_scan(document.slug, key, extension, stored_scan.location)
        self._thumbnails.store(upload.page_id, thumbnail)
        return stored_scan.record

    async def patch_page(self, page_id: str, changes: PageChanges) -> PageRecord:
        """Apply user corrections; a new rotation re-queues the page for OCR."""
        page = self.require_page(page_id)
        rotate = changes.rotation is not None and changes.rotation != page.rotation
        if rotate:
            assert changes.rotation is not None
            await self._rotate_thumbnail(page, changes.rotation)
        changes_to_store = replace(changes, rotation=changes.rotation if rotate else None)
        if changes_to_store != PageChanges():
            with self._catalog.open_transaction():
                page = self.require_page(page_id)
                self._catalog.update_page(page_id, changes_to_store)
                if rotate:
                    self._catalog.requeue_page(page_id)
                self._touch(page.document_id)
                self._refresh_layout(page.document_id)
            self._assembly.schedule(page.document_id)
            if rotate:
                self._work_queued()
        return self.require_page(page_id)

    async def _rotate_thumbnail(self, page: PageRecord, rotation: int) -> None:
        scan = self.scan_path(page, self.require_document(page.document_id))
        try:
            thumbnail = await asyncio.to_thread(self._scan_images.make_thumbnail, scan, rotation)
        except (OSError, ImageRejected) as exc:
            log.warning("page %s: cannot redraw the thumbnail: %s", page.key, exc)
            return
        await asyncio.to_thread(self._thumbnails.store, page.id, thumbnail)

    def reprocess_page(self, page_id: str) -> PageRecord:
        """Read the page again: a read page stays read and in its book until its re-read lands, and any other page is
        queued for its reading (its current outputs stay until replaced)."""
        page = self.require_page(page_id)
        if is_read_again_by_a_reread(page):
            self._request_reread(page)
        else:
            self._queue_for_reading_again(page)
        self._work_queued()
        return self.require_page(page_id)

    def _request_reread(self, page: PageRecord) -> None:
        with self._catalog.open_transaction():
            if needs_new_reread_request(page.reread):
                self._catalog.request_reread(page.id, self._clock.now())
            else:
                self._catalog.unlink_reread_request(page.id)

    def _queue_for_reading_again(self, page: PageRecord) -> None:
        with self._catalog.open_transaction():
            self._catalog.requeue_page(page.id)
            self._touch(page.document_id)
            self._refresh_layout(page.document_id)
        self._assembly.schedule(page.document_id)

    async def choose_reading(self, page_id: str, reading_id: str) -> PageRecord:
        page = self.require_page(page_id)
        async with self._lock(page.document_id):
            page_as_seen = self.require_page(page_id)
            reading = self._catalog.get_reading(reading_id)
            if reading is None or reading.page_id != page_id:
                raise NotFound("the page has no reading of this id")
            if reading.id == page_as_seen.reading_id:
                return page_as_seen
            refusal = find_reading_choice_refusal(page_as_seen, reading.rotation)
            if refusal is not None:
                raise Conflict(refusal)
            document = self.require_document(page_as_seen.document_id)
            address = ReadingAddress(document.id, page_id, reading.id)
            if not await asyncio.to_thread(self._is_reading_stored_as_recorded, address, reading):
                raise Conflict("the store lacks files of the reading, or keeps them under another size")
            try:
                await asyncio.to_thread(
                    self._files.publish_reading,
                    document.slug,
                    page_as_seen.key,
                    self._store.locate_reading(address),
                    [file.path for file in reading.files],
                    stored_page=self._store.locate_page(document.id, page_id),
                    page_has_reading=page_as_seen.reading_id is not None,
                )
                with self._catalog.open_transaction():
                    self._record_choice(page_as_seen, reading)
            except asyncio.CancelledError:
                self._documents_with_a_canceled_completion.add(document.id)
                raise
            # Not BaseException: at a shutdown, the canceled publication's thread may still be writing, and putting
            # the current reading back would race it.
            except Exception:
                page_now = self.get_page(page_id)
                if page_now is not None:
                    await self._put_back_current_reading(page_now, document.slug)
                raise
        self._assembly.schedule(document.id)
        return self.require_page(page_id)

    def end_kept_state(self, page_id: str) -> PageRecord:
        page = self.require_page(page_id)
        if page.kept is not None:
            self._catalog.end_kept_state(page_id)
        return self.require_page(page_id)

    def _is_reading_stored_as_recorded(self, address: ReadingAddress, reading: ReadingRecord) -> bool:
        try:
            return not find_reading_files_not_as_recorded(self._store, address, reading.files)
        except StorePathRefused:
            return False

    def _record_choice(self, page_as_seen: PageRecord, reading: ReadingRecord) -> None:
        page = self.require_page(page_as_seen.id)
        if not is_page_as_seen(page_as_seen, page):
            raise Conflict("the page changed while its reading was being chosen")
        chosen_at = self._clock.now()
        self._catalog.choose_reading(page.id, reading, chosen_at)
        self._catalog.record_reading_change(
            ReadingChange(
                page_id=page.id,
                from_reading_id=page.reading_id,
                to_reading_id=reading.id,
                cause=ReadingChangeCause.CHOSEN_BY_OWNER,
                changed_at=chosen_at,
            )
        )
        self._touch(page.document_id)
        self._refresh_layout(page.document_id)

    def reorder_pages(self, document_id: str, page_ids: Sequence[str]) -> DocumentRecord:
        """Put the pages of the reading order in the given order.

        `page_ids` must be exactly the pages of the current reading order:
        otherwise the client worked on an outdated list (Conflict). Only the
        pages that moved get a position (ordering.positions_for_order).
        """
        with self._catalog.open_transaction():
            self.require_document(document_id)
            pages = {page.id: page for page in self._catalog.list_pages(document_id)}
            inputs = [page.ordering_input for page in pages.values()]
            layout = ordering.compute_layout(inputs)
            if len(set(page_ids)) != len(page_ids) or set(page_ids) != set(layout.reading_order):
                raise Conflict("page set changed")
            moved_positions = {
                page_id: position
                for page_id, position in ordering.positions_for_order(inputs, page_ids).items()
                if position != pages[page_id].position
            }
            if moved_positions:
                self._catalog.set_page_positions(moved_positions)
                self._touch(document_id)
                self._refresh_layout(document_id)
        if moved_positions:
            self._assembly.schedule(document_id)
        return self.require_document(document_id)

    def clear_page_order(self, document_id: str) -> DocumentRecord:
        """Forget the positions of the pages: back to the order of numbers and sessions."""
        with self._catalog.open_transaction():
            self.require_document(document_id)
            cleared_count = self._catalog.clear_page_positions(document_id)
            if cleared_count:
                self._touch(document_id)
                self._refresh_layout(document_id)
        if cleared_count:
            self._assembly.schedule(document_id)
        return self.require_document(document_id)

    async def delete_page(self, page_id: str) -> bool:
        """Move the scan and OCR outputs of a page to the trash and forget the page."""
        page = self.get_page(page_id)
        if page is None:
            return False
        async with self._lock(page.document_id):
            page = self.get_page(page_id)
            if page is None:
                return False
            document = self.require_document(page.document_id)
            stored_page = self._store.locate_page(page.document_id, page_id)
            await asyncio.to_thread(self._files.trash_page, document.slug, page.key, page.scan_ext, stored_page)
            with self._catalog.open_transaction():
                self._catalog.remove_page(page_id)
                self._touch(page.document_id)
                self._refresh_layout(page.document_id)
            await asyncio.to_thread(self._thumbnails.remove, [page_id])
        self._assembly.schedule(page.document_id)
        return True

    # -- OCR loop interface ----------------------------------------------------

    def claim_next_page(self) -> PageClaim | None:
        with self._catalog.open_transaction():
            claim = self._catalog.claim_next_page()
            if claim is None:
                return None
            if updates_its_document(claim):
                self._refresh_layout(claim.document_id)
        return claim

    def locate_claimed_scan(self, claim: PageClaim) -> PurePath:
        return self._files.locate_scan(claim.slug, claim.key, claim.scan_ext)

    def release_page(self, claim: PageClaim) -> None:
        if claim.is_reread:
            self._end_reread_attempt(claim, conclude_released_reread(claim.attempts))
        else:
            self._end_attempt(claim, conclude_released_attempt(claim.attempts))

    def fail_page(self, claim: PageClaim, message: str, *, retry: bool) -> bool:
        """Record a failed attempt; returns True if the page will be retried."""
        if claim.is_reread:
            reread_outcome = conclude_failed_reread(claim.attempts, message, is_retryable=retry)
            is_still_requested = self._end_reread_attempt(claim, reread_outcome)
            return reread_outcome.is_retried and is_still_requested
        outcome = conclude_failed_attempt(claim.attempts, message, is_retryable=retry)
        self._end_attempt(claim, outcome)
        return outcome.status == "queued"

    def _end_reread_attempt(self, claim: PageClaim, outcome: RereadOutcome) -> bool:
        """False once the request, made to wait again, is deleted as one of a canceled book re-read."""
        with self._catalog.open_transaction():
            self._catalog.end_reread_attempt(claim, outcome)
            return claim.page_id not in self._catalog.delete_canceled_reread_requests()

    def _end_attempt(self, claim: PageClaim, outcome: AttemptOutcome) -> None:
        with self._catalog.open_transaction():
            if not self._catalog.end_attempt(claim, outcome):
                return
            if outcome.status == "error":
                self._touch(claim.document_id)
            self._refresh_layout(claim.document_id)
        if outcome.status == "error":
            self._assembly.schedule(claim.document_id)

    async def complete_page(
        self, claim: PageClaim, output: PageOcrOutput, duration_s: float, settings: ReadingSettings
    ) -> bool:
        """Store an OCR result; returns False if the page changed meanwhile (result dropped)."""
        async with self._lock(claim.document_id):
            page = self.get_page(claim.page_id)
            if page is None or not is_claim_current(claim, page):
                return False
            address = ReadingAddress(claim.document_id, claim.page_id, build_reading_id(secrets.token_bytes(16)))
            stored_reading = await asyncio.to_thread(
                self._store.write_reading, address, claim.key, output.markdown, output.images, output.raw
            )
            try:
                await asyncio.to_thread(
                    self._files.publish_reading,
                    claim.slug,
                    claim.key,
                    stored_reading.folder,
                    [file.path for file in stored_reading.files],
                    stored_page=self._store.locate_page(claim.document_id, claim.page_id),
                    page_has_reading=page.reading_id is not None,
                )
                finished_at = self._clock.now()
                reading = NewReading(
                    id=address.reading_id,
                    engine=output.engine_identity,
                    rotation=claim.rotation,
                    settings=settings,
                    detected_numbers=output.detected_numbers,
                    summary=summarize_ocr(
                        engine=output.engine,
                        markdown=output.markdown,
                        image_count=len(output.images),
                        duration_seconds=duration_s,
                        finished_at=finished_at,
                    ),
                    created_at=finished_at,
                    files=stored_reading.files,
                )
                with self._catalog.open_transaction():
                    if not self._record_reading(claim, reading):
                        return False
                    self._refresh_layout(claim.document_id)
            except asyncio.CancelledError:
                self._documents_with_a_canceled_completion.add(claim.document_id)
                raise
            # Not BaseException: at a shutdown, the canceled publication's thread may still be writing, and putting
            # the current reading back would race it.
            except Exception:
                await self._put_back_current_reading(page, claim.slug)
                raise
        self._assembly.schedule(claim.document_id)
        return True

    def _record_reading(self, claim: PageClaim, reading: NewReading) -> bool:
        page = self._catalog.get_page(claim.page_id)
        previous_reading_id = None if page is None else page.reading_id
        if not self._make_reading_current(claim, reading):
            return False
        cause = choose_new_reading_cause(claim, previous_reading_id)
        if page is not None and page.kept is not None and ends_the_kept_state(cause):
            self._catalog.end_kept_state(claim.page_id)
        self._catalog.record_reading_change(
            ReadingChange(
                page_id=claim.page_id,
                from_reading_id=previous_reading_id,
                to_reading_id=reading.id,
                cause=cause,
                changed_at=self._clock.now(),
            )
        )
        return True

    def _make_reading_current(self, claim: PageClaim, reading: NewReading) -> bool:
        if claim.is_reread:
            is_current = self._catalog.complete_reread(claim, reading)
        else:
            is_current = self._catalog.complete_page(claim, reading)
        if is_current and updates_its_document(claim):
            self._touch(claim.document_id)
        return is_current

    async def _put_back_current_reading(self, page: PageRecord, slug: str) -> None:
        """Publish again the reading that the page's row names, so that a failed publication leaves no name of its
        attempt in the output."""
        if page.reading_id is None:
            return
        try:
            current_reading = self._catalog.get_reading(page.reading_id)
            if current_reading is None:
                raise LookupError(f"the page's current reading, {page.reading_id}, is not recorded")
            address = ReadingAddress(page.document_id, page.id, current_reading.id)
            await asyncio.to_thread(
                self._files.publish_reading,
                slug,
                page.key,
                self._store.locate_reading(address),
                [file.path for file in current_reading.files],
                stored_page=self._store.locate_page(page.document_id, page.id),
                page_has_reading=True,
            )
        except asyncio.CancelledError:
            self._documents_with_a_canceled_completion.add(page.document_id)
            raise
        # The failure that follows is the publication's, which the caller raises: this one must not replace it.
        except Exception:
            log.exception(
                "page %s: cannot publish its current reading again after a failed publication,"
                " so its files in the library may mix two readings until the next change of its document puts its"
                " names back, the api starts again or the page is read again",
                page.key,
            )

    # -- layout and assembly ---------------------------------------------------

    def _refresh_layout(self, document_id: str) -> None:
        """Recompute numbering/order/coverage of a document and store it (in a transaction)."""
        inputs = [page.ordering_input for page in self._catalog.list_pages(document_id)]
        layout = ordering.compute_layout(inputs)
        self._catalog.store_layout(document_id, layout.placements, summarize_layout(inputs, layout))

    async def _assemble(self, document_ids: set[str], index: bool) -> None:
        for document_id in sorted(document_ids):
            async with self._lock(document_id):
                document = self.get_document(document_id)
                if document is None:  # deleted meanwhile: its folder is in the trash
                    continue
                pages = self.list_pages(document_id)
                if document_id in self._documents_with_a_canceled_completion:
                    await asyncio.to_thread(self._publisher.write_document, document, pages)
                else:
                    current_readings = self._catalog.list_current_readings(document_id)
                    await asyncio.to_thread(self._publisher.publish_document, document, pages, current_readings)
        if index:
            await asyncio.to_thread(self._publisher.write_index, self.list_documents())
