"""Documents are listed most recently updated first, then by id, and the pages of a document by their rank in it, then
by capture time, then by id; a list of ids comes in no particular order. A document or a page that does not exist reads
as None. A slug is taken when a document has it, and a key when a page of the same document has it. The queue counts the
pages in each status, zero for a status that no page has. Requeueing the interrupted pages queues again every page whose
reading was under way, and returns how many there were. Storing a layout gives each page of the document its placement,
which the layout holds for every one of them, and the document its summary. Adding a document records it as created and
last updated at the moment given, touching it records the moment of its last update, and removing it removes its pages
with it. Adding a page records it queued for reading, with the record of its scan, which a page of an older library
lacks until its scan is in the store. Updating a document or a page raises ValueError when its changes
hold no field, and otherwise sets the fields they hold, at least one, and keeps the others; a manual number of None
clears the page's. Setting the positions of pages gives each its own, None clearing it, and clearing those of a document
returns how many of its pages had one. Claiming takes the queued page uploaded first, then the one of smallest id, marks
it as being read, and returns its claim, or None when no page is queued. A claim is current while its page is being read
under the claim's generation: only then does ending its attempt record the outcome, or completing its page mark the page
read, with its attempts cleared, the numbers detected on it and the summary of its OCR, and each says whether it did.
Requeueing a page queues it for reading again, with its error and its attempts cleared, under a new generation, so that
no claim taken before is current. A transaction's changes take effect together when its block ends, or none of them when
it raises, and a transaction opened inside another joins it. The catalog is called from the event loop's thread only,
and nothing is awaited inside a transaction, so that a transaction is atomic for the other coroutines.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from ..domain.documents import LayoutSummary, NewDocument
from ..domain.ordering import Placement
from ..domain.pages import AttemptOutcome
from ..domain.records import (
    DocumentChanges,
    DocumentRecord,
    OcrSummary,
    PageChanges,
    PageClaim,
    PageRecord,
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
    def complete_page(self, claim: PageClaim, detected_numbers: Sequence[str], ocr: OcrSummary) -> bool: ...
    def requeue_page(self, page_id: str) -> None: ...
