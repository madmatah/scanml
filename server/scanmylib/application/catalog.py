"""Documents are listed most recently updated first, then by id, and the pages of a document by their rank in it, then
by capture time, then by id; a list of ids comes in no particular order. A document or a page that does not exist reads
as None. A slug is taken when a document has it, and a key when a page of the same document has it. The queue counts the
pages in each status, zero for a status that no page has. Requeueing the interrupted pages queues again every page whose
reading was under way, and returns how many there were. Storing a layout gives each page of the document its placement,
which the layout holds for every one of them, and the document its summary. Adding a document records it as created and
last updated at the moment given, touching it records the moment of its last update, and removing it removes its pages
with it. Adding a page records it queued for reading, with the record of its scan, which a page of an older library
lacks until its scan is in the store: recording a scan then gives such a page the record of its own, and keeps the
rest of the page as it is. Updating a document or a page raises ValueError when its changes
hold no field, and otherwise sets the fields they hold, at least one, and keeps the others; a manual number of None
clears the page's. Setting the positions of pages gives each its own, None clearing it, and clearing those of a document
returns how many of its pages had one. Claiming takes the queued page uploaded first, then the one of smallest id, marks
it as being read, and returns its claim, or None when no page is queued. A claim is current while its page is being read
under the claim's generation: only then does ending its attempt record the outcome, or completing its page record its
reading, and each says whether it did. Completing a page records the reading with its files, makes it the page's
current reading, and marks the page read, with its attempts cleared and, as its own, the reading's detected numbers and
summary: all of it together, or nothing when the claim is no longer current. Adopting a reading records, with its
files, the reading that the OCR output of a page of an older library already is, and makes it the page's current
reading, all of it together: the rest of the page stays as it is, its status, its detected numbers and its summary
included, and a reading whose rotation or summary is unknown is recorded without one. A reading that does not exist
reads as None, a reading goes with its page, and the readings of a page are all those recorded for it, its current one
and the earlier ones. The current readings of a document are those of its pages that have one, each as it reads alone,
with its files, and in no particular order; a page without a current reading gives none. Requeueing a page queues it
for reading again, with its error and its attempts cleared, under a new generation, so that no claim taken before is
current; it keeps its current reading. Describing a book gives all that the catalog holds of a document but what the
layout computes from the rest and the generation of its pages, which only tells a claim of the running api from a
later change: its pages in the order of the list of its pages, each with all its readings, by their moment of
creation, then by id, and the files of each reading by their path; a document that does not exist describes as None.
Restoring a book records all that it describes, as it describes it, so that describing it again gives the same book:
its pages, each under a new generation, and their readings with their files, each page with its current reading; what
the layout computes from the rest is left to the next layout stored. A transaction's changes take effect together when
its block ends, or none of them when it raises, and a transaction opened inside another joins it. The catalog is called
from the event loop's thread only, and nothing is awaited inside a transaction, so that a transaction is atomic for the
other coroutines.

Three ports share this contract, so that each holds only what its client calls.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from ..domain.book_state import BookState
from ..domain.documents import LayoutSummary, NewDocument
from ..domain.ordering import Placement
from ..domain.pages import AttemptOutcome
from ..domain.readings import EngineIdentity
from ..domain.records import (
    DocumentChanges,
    DocumentRecord,
    OcrSummary,
    PageChanges,
    PageClaim,
    PageRecord,
    ReadingFile,
    ReadingRecord,
    ScanRecord,
)
from .scan_images import ScanInfo


@dataclass(frozen=True)
class QueueCounts:
    queued_count: int
    processing_count: int
    error_count: int
    done_count: int


@dataclass(frozen=True)
class NewPage:
    id: str
    document_id: str
    key: str
    scan: ScanInfo
    scan_record: ScanRecord
    session_id: str | None
    seq: int | None
    hint_number: int | None
    captured_at: datetime
    uploaded_at: datetime


@dataclass(frozen=True)
class NewReading:
    id: str
    engine: EngineIdentity
    rotation: int | None
    detected_numbers: tuple[str, ...]
    summary: OcrSummary | None
    created_at: datetime
    files: tuple[ReadingFile, ...]


class Catalog(Protocol):
    def open_transaction(self) -> AbstractContextManager[None]: ...
    def list_documents(self) -> list[DocumentRecord]: ...
    def get_document(self, document_id: str) -> DocumentRecord | None: ...
    def list_document_ids(self) -> list[str]: ...
    def is_slug_taken(self, slug: str) -> bool: ...
    def list_pages(self, document_id: str) -> list[PageRecord]: ...
    def get_page(self, page_id: str) -> PageRecord | None: ...
    def list_page_ids(self, document_id: str) -> list[str]: ...
    def is_key_taken(self, document_id: str, key: str) -> bool: ...
    def count_queue(self) -> QueueCounts: ...
    def requeue_interrupted_pages(self) -> int: ...
    def store_layout(self, document_id: str, placements: Mapping[str, Placement], summary: LayoutSummary) -> None: ...
    def add_document(self, document_id: str, slug: str, document: NewDocument, created_at: datetime) -> None: ...
    def update_document(self, document_id: str, changes: DocumentChanges) -> None: ...
    def touch_document(self, document_id: str, updated_at: datetime) -> None: ...
    def remove_document(self, document_id: str) -> None: ...
    def add_page(self, page: NewPage) -> None: ...
    def update_page(self, page_id: str, changes: PageChanges) -> None: ...
    def set_page_positions(self, positions: Mapping[str, float | None]) -> None: ...
    def clear_page_positions(self, document_id: str) -> int: ...
    def remove_page(self, page_id: str) -> None: ...
    def claim_next_page(self) -> PageClaim | None: ...
    def end_attempt(self, claim: PageClaim, outcome: AttemptOutcome) -> bool: ...
    def complete_page(self, claim: PageClaim, reading: NewReading) -> bool: ...
    def get_reading(self, reading_id: str) -> ReadingRecord | None: ...
    def list_current_readings(self, document_id: str) -> list[ReadingRecord]: ...
    def requeue_page(self, page_id: str) -> None: ...
    def describe_book(self, document_id: str) -> BookState | None: ...


class ReconciledCatalog(Protocol):
    def open_transaction(self) -> AbstractContextManager[None]: ...
    def get_document(self, document_id: str) -> DocumentRecord | None: ...
    def list_document_ids(self) -> list[str]: ...
    def list_pages(self, document_id: str) -> list[PageRecord]: ...
    def get_page(self, page_id: str) -> PageRecord | None: ...
    def list_page_ids(self, document_id: str) -> list[str]: ...
    def record_scan(self, page_id: str, scan_record: ScanRecord) -> None: ...
    def adopt_reading(self, page_id: str, reading: NewReading) -> None: ...
    def get_reading(self, reading_id: str) -> ReadingRecord | None: ...
    def list_reading_ids(self, page_id: str) -> list[str]: ...
    def describe_book(self, document_id: str) -> BookState | None: ...


class RebuiltCatalog(Protocol):
    def open_transaction(self) -> AbstractContextManager[None]: ...
    def list_document_ids(self) -> list[str]: ...
    def restore_book(self, book: BookState) -> None: ...
