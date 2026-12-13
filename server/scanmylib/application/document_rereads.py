"""The re-read of a book's stale pages, previewed with what it costs, then launched behind a restore point of every page
of the book, as one re-read request of each page that the selection takes, which the OCR loop reads as it reads a page's
own.

The preview gives the pages that the launch takes and, apart, the kept pages that it leaves out unless they are
included, each with its time and its disk space, so that the owner sees both before choosing.

The launch is one transaction, which touches no document, so that the book keeps its place in the library's list:
either every page has its row in the restore point and every selected page its request, or nothing changed. A selected
page whose request waits or is being read keeps it, its place in the line and its attempts included, and only joins the
re-read: its request made again would put a request being read back to waiting, whose landing would then be dropped
and the page read twice. Any other selected page gets a new request, which revives a failed one.

The launch keeps the seconds a page that it estimated, so that the time left of a running re-read never needs the
median of every reading in the library again: once the re-read's own readings are a few, their median takes over.

While the book's latest re-read is under way, its progress follows it on the book; once it is over, nothing does, and
the book shows its readings again.

A pause holds the requests that wait, and lets the one being read land: the OCR loop skips the requests of a paused
re-read, and sleeps once none other is left, so that the resume wakes it, as the launch does.

A canceled re-read never reads a page again after the one being read. That request is left in place, so that its
landing, if it lands, makes the new reading current and never races a deleted row; its requests that wait are deleted,
here and wherever one of them waits again (`LibraryService`), and the claim skips them meanwhile. Deleting them loses
nothing: they are requests, not readings, and the pages they leave keep their reading."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from ..domain.document_rereads import (
    DocumentRereadProgress,
    DocumentRereadRecord,
    RereadPages,
    derive_reread_state,
    measure_reread_progress,
    select_pages_to_reread,
)
from ..domain.readings import EngineIdentity
from ..domain.records import Conflict, NotFound
from ..domain.reread_estimates import PageCostEstimate, RereadCost, estimate_page_cost, estimate_reread_cost
from ..domain.rereads import needs_new_reread_request
from ..domain.restore_points import capture_restore_point
from .catalog import DocumentRereadsCatalog, NewDocumentReread
from .clock import Clock
from .document_readings import read_current_engine
from .ocr_engine import OcrEngineMonitor

_UNKNOWN_ENGINE = "the OCR engine cannot be reached, or names no engine to re-read the book with"


@dataclass(frozen=True)
class RereadPreviewGroup:
    pages: RereadPages
    cost: RereadCost


@dataclass(frozen=True)
class RereadPreview:
    #: The engine that the re-read reads with.
    engine: EngineIdentity
    #: None until the engine has read a few pages.
    seconds_per_page: float | None
    pages: RereadPreviewGroup
    #: The kept pages that the re-read leaves out unless they are included.
    kept_pages: RereadPreviewGroup


class DocumentRereads:
    def __init__(self, catalog: DocumentRereadsCatalog, engine_monitor: OcrEngineMonitor, clock: Clock) -> None:
        self._catalog = catalog
        self._engine_monitor = engine_monitor
        self._clock = clock
        self._work_listeners: list[Callable[[], None]] = []

    def add_work_listener(self, listener: Callable[[], None]) -> None:
        self._work_listeners.append(listener)

    def _work_queued(self) -> None:
        for listener in self._work_listeners:
            listener()

    async def preview(self, document_id: str) -> RereadPreview:
        self._require_document(document_id)
        current_engine = await read_current_engine(self._engine_monitor)
        self._require_document(document_id)
        selection = select_pages_to_reread(self._catalog.list_pages(document_id), current_engine, includes_kept=False)
        if selection is None:
            raise Conflict(_UNKNOWN_ENGINE)
        page_cost = estimate_page_cost(self._catalog.list_reading_costs(selection.current_engine))
        current_reading_sizes_bytes = self._catalog.sum_current_reading_sizes(document_id)
        return RereadPreview(
            engine=selection.current_engine,
            seconds_per_page=page_cost.seconds_per_page,
            pages=_preview_group(selection.pages, page_cost, current_reading_sizes_bytes),
            kept_pages=_preview_group(selection.kept_pages_left_out, page_cost, current_reading_sizes_bytes),
        )

    async def launch(self, document_id: str, engine: EngineIdentity, *, includes_kept: bool) -> None:
        """`engine` is the one the owner saw: a sandbox swapped since then never re-reads toward an engine they did not
        choose."""
        self._require_document(document_id)
        current_engine = await read_current_engine(self._engine_monitor)
        if current_engine is None:
            raise Conflict(_UNKNOWN_ENGINE)
        if engine != current_engine:
            raise Conflict("the OCR engine is no longer the one the re-read was asked with")
        seconds_per_page = estimate_page_cost(self._catalog.list_reading_costs(current_engine)).seconds_per_page
        with self._catalog.open_transaction():
            self._require_document(document_id)
            self._refuse_a_reread_under_way(document_id)
            pages = self._catalog.list_pages(document_id)
            selection = select_pages_to_reread(pages, current_engine, includes_kept=includes_kept)
            if selection is None or selection.pages.page_count == 0:
                raise Conflict("no page of the book to re-read: another engine read none of them")
            now = self._clock.now()
            restore_point_id = self._catalog.add_restore_point(document_id, now, capture_restore_point(pages))
            document_reread_id = self._catalog.add_document_reread(
                NewDocumentReread(
                    document_id=document_id,
                    restore_point_id=restore_point_id,
                    engine=current_engine,
                    includes_kept=includes_kept,
                    page_count=selection.pages.page_count,
                    started_at=now,
                    estimated_seconds_per_page=seconds_per_page,
                )
            )
            requests = {page.id: page.reread for page in pages}
            for page_id in selection.pages.page_ids:
                if needs_new_reread_request(requests[page_id]):
                    self._catalog.request_reread(page_id, now, document_reread_id)
                else:
                    self._catalog.link_reread_request(page_id, document_reread_id)
        self._work_queued()

    def pause(self, document_id: str, reread_id: int) -> None:
        with self._catalog.open_transaction():
            reread = self._require_reread_under_way(document_id, reread_id)
            if reread.paused_at is None:
                self._catalog.pause_document_reread(reread.id, self._clock.now())

    def resume(self, document_id: str, reread_id: int) -> None:
        with self._catalog.open_transaction():
            reread = self._require_reread_under_way(document_id, reread_id)
            self._catalog.resume_document_reread(reread.id)
        self._work_queued()

    def cancel(self, document_id: str, reread_id: int) -> None:
        with self._catalog.open_transaction():
            reread = self._require_reread_under_way(document_id, reread_id)
            self._catalog.cancel_document_reread(reread.id, self._clock.now())
            self._catalog.delete_canceled_reread_requests()

    def read_progress(self, document_id: str) -> DocumentRereadProgress | None:
        """None when the book's latest re-read is over, or when it has none."""
        latest_reread = self._catalog.get_latest_document_reread(document_id)
        if latest_reread is None:
            return None
        request_counts = self._catalog.count_reread_requests(latest_reread.id)
        if not derive_reread_state(latest_reread, request_counts.pending_count).is_under_way:
            return None
        return measure_reread_progress(
            latest_reread, request_counts, self._catalog.list_reread_durations(latest_reread.id)
        )

    def _require_document(self, document_id: str) -> None:
        if self._catalog.get_document(document_id) is None:
            raise NotFound("document not found")

    def _refuse_a_reread_under_way(self, document_id: str) -> None:
        if self._find_reread_under_way(document_id) is not None:
            raise Conflict("a re-read of this book is under way")

    def _require_reread_under_way(self, document_id: str, reread_id: int) -> DocumentRereadRecord:
        """`reread_id` is the re-read the owner saw: an action sent from a screen that still shows an earlier re-read
        never acts on a later one."""
        self._require_document(document_id)
        reread = self._find_reread_under_way(document_id)
        if reread is None:
            raise Conflict("no re-read of this book is under way")
        if reread.id != reread_id:
            raise Conflict("another re-read of this book is under way")
        return reread

    def _find_reread_under_way(self, document_id: str) -> DocumentRereadRecord | None:
        latest_reread = self._catalog.get_latest_document_reread(document_id)
        if latest_reread is None:
            return None
        request_counts = self._catalog.count_reread_requests(latest_reread.id)
        if not derive_reread_state(latest_reread, request_counts.pending_count).is_under_way:
            return None
        return latest_reread


def _preview_group(
    pages: RereadPages, page_cost: PageCostEstimate, current_reading_sizes_bytes: Mapping[str, int]
) -> RereadPreviewGroup:
    return RereadPreviewGroup(
        pages=pages,
        cost=estimate_reread_cost(
            page_cost, pages.page_count, (current_reading_sizes_bytes.get(page_id, 0) for page_id in pages.page_ids)
        ),
    )
