"""The re-read of a book's stale pages, launched behind a restore point of every page of the book, as one re-read
request of each page that the selection takes, which the OCR loop reads as it reads a page's own.

The launch is one transaction, which touches no document, so that the book keeps its place in the library's list:
either every page has its row in the restore point and every selected page its request, or nothing changed. A selected
page whose request waits or is being read keeps it, its place in the line and its attempts included, and only joins the
re-read: its request made again would put a request being read back to waiting, whose landing would then be dropped
and the page read twice. Any other selected page gets a new request, which revives a failed one."""

from __future__ import annotations

from collections.abc import Callable

from ..domain.document_rereads import derive_reread_state, select_pages_to_reread
from ..domain.readings import EngineIdentity
from ..domain.records import Conflict, NotFound
from ..domain.rereads import needs_new_reread_request
from ..domain.restore_points import capture_restore_point
from .catalog import DocumentRereadsCatalog, NewDocumentReread
from .clock import Clock
from .document_readings import read_current_engine
from .ocr_engine import OcrEngineMonitor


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

    async def launch(self, document_id: str, engine: EngineIdentity, *, includes_kept: bool) -> None:
        """`engine` is the one the owner saw: a sandbox swapped since then never re-reads toward an engine they did not
        choose."""
        self._require_document(document_id)
        current_engine = await read_current_engine(self._engine_monitor)
        if current_engine is None:
            raise Conflict("the OCR engine cannot be reached, or names no engine to re-read the book with")
        if engine != current_engine:
            raise Conflict("the OCR engine is no longer the one the re-read was asked with")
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
                )
            )
            requests = {page.id: page.reread for page in pages}
            for page_id in selection.pages.page_ids:
                if needs_new_reread_request(requests[page_id]):
                    self._catalog.request_reread(page_id, now, document_reread_id)
                else:
                    self._catalog.link_reread_request(page_id, document_reread_id)
        self._work_queued()

    def _require_document(self, document_id: str) -> None:
        if self._catalog.get_document(document_id) is None:
            raise NotFound("document not found")

    def _refuse_a_reread_under_way(self, document_id: str) -> None:
        latest_reread = self._catalog.get_latest_document_reread(document_id)
        if latest_reread is None:
            return
        pending_request_count = self._catalog.count_pending_reread_requests(latest_reread.id)
        if derive_reread_state(latest_reread, pending_request_count).is_under_way:
            raise Conflict("a re-read of this book is under way")
