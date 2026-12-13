"""Documents are listed most recently updated first, then by id, and the pages of a document by their rank in it, then
by capture time, then by id; a list of ids comes in no particular order. A document or a page that does not exist reads
as None. A slug is taken when a document has it, and a key when a page of the same document has it. The queue counts the
pages in each status, and the re-read requests in each state, with those of a paused book re-read among the waiting
ones counted apart too, zero for a status or a state that none has. Requeueing
the interrupted pages queues again every page whose
reading was under way, makes wait again every re-read request that was being read, under the moment it was requested,
and returns how many pages it queued again and how many re-reads wait again. Storing a layout gives each page of the
document its placement, which the layout holds for every one of them, and the document its summary. Adding a document
records it as created and last updated at the moment given, touching it records the moment of its last update, and
removing it removes its pages with it. Adding a page records it queued for reading, with the record of its scan, which a
page of an older library lacks until its scan is in the store: recording a scan then gives such a page the record of its
own, and keeps the rest of the page as it is. Updating a document or a page raises ValueError when its changes
hold no field, and otherwise sets the fields they hold, at least one, and keeps the others; a manual number of None
clears the page's. Setting the positions of pages gives each its own, None clearing it, and clearing those of a document
returns how many of its pages had one. Claiming takes the queued page uploaded first, then the one of smallest id, marks
it as being read, and returns its claim; when no page is queued, it takes the waiting re-read request made first, then a
page's own before a book's, then the book's re-read launched first, then the page first in its document's reading order,
then the one of the smallest page id, leaving out the requests of a paused or canceled book re-read, marks it as being
read, and returns the claim of a re-read, with the page's generation and the request's attempts; and it returns None
when neither is there. A claim is current while its page is
being read under the claim's generation, and a re-read's claim while its page is read, under the claim's generation, and
its request is being read: only then does ending its attempt record the outcome, or completing its page or its re-read
record its reading, and each says whether it did. Completing a page records the reading with its files, makes it the
page's current reading, and marks the page read, with its attempts cleared and, as its own, the reading's detected
numbers and summary: all of it together, or nothing when the claim is no longer current. Completing a re-read records
the reading with its files and makes it the page's current reading, with its detected numbers and summary as the page's
own, and deletes the request: all of it together, or nothing when the claim is no longer current, and the page's status,
error and attempts stay as they are. Choosing a reading of a page makes it the page's current reading, with its
detected numbers and summary as the page's own, keeps the page, under the moment given, on that reading, and deletes
the page's re-read request: all of it together, and the page's status, error and attempts stay as they are. A kept
page reads with the moment and the reading it was kept on, and the identity of that reading's engine; any other page
reads as not kept. Ending a page's kept state leaves its current reading as it is. Ending a re-read's attempt
records its request's state, attempts and error, and
leaves its page as it is. Requesting a re-read of a page makes its request wait under the moment given, with its
attempts and error cleared, in place of the request it had, as one page of the book re-read given, or as the page's own
when none is given. Linking a page's request to a book re-read makes it one page of that re-read and leaves its state,
attempts, error and moment as they are; unlinking it makes it the page's own, and leaves them as they are too. A
request goes with its page, and stays when its book re-read goes, as the
page's own. Adding a restore point records, under the moment given, the state of each page given, and adding a book
re-read records it as started at the moment given: each returns the id it records it under, each larger than the ids
before it. Pausing a book re-read records it as paused at the moment given, and resuming it records it as not paused.
Canceling a book re-read records it as canceled at the moment given, and deleting the canceled re-reads' requests
deletes those of every canceled book re-read that wait, and leaves the others as they are, those being read or failed
included; it returns the pages whose request it deleted.
The latest re-read of a document is the one added last, None when the document has none, and the pending requests of a
book re-read are those of its pages that wait or are being read. A restore point and a book re-read go
with their document, and a page's row of a restore point with its page. The costs of the readings of an identity are,
for each reading that the identity, compared part by part, a null part matching only a null one, made in the whole
library, whether current or not, the duration that its summary recorded, None when it recorded none, and the total size
of its files. The sizes of a document's current readings are the total size of the files of each of its pages' current
reading, by page id, for the pages that have one. The failed requests of a book re-read are those of its pages whose
re-read failed. The durations of a book re-read's readings are, for each reading of a page of its document that
the re-read's identity, compared part by part, a null part matching only a null one, made at or after the moment of
its launch, the duration that its summary recorded, None when it recorded none. Adopting a reading records,
with its files, the reading that the OCR output of a page of an older library already is, and makes it the page's
current reading, all of it together: the rest of the page stays as it is, its status, its detected numbers and its
summary included, and a reading whose rotation or summary is unknown is recorded without one. A reading is recorded
with the settings it was asked for, or without any when they are unknown, and reads with them. A reading that does not
exist reads as None, a reading goes with its page, and the readings of a page are all those recorded for it, its current
one and the earlier ones. Listing them gives each as it reads alone, oldest first, by the moment it was made, then by
id, with whether it was imported: adopted from the OCR output of an older library, as the line of the page's journal
that brought it in says; a page that does not exist, or has no reading, has none. The current readings of a document
are those of its pages that have one, each as it reads alone, with its files, and in no particular order; a page
without a current reading gives none. Requeueing a page queues
it for reading again, with its error and its attempts cleared, under a new generation, so that no claim taken before is
current, and deletes its re-read request; it keeps its current reading. Recording a change of a page's current reading
appends a line to the page's journal, and the journal of a page lists its lines in the order they were recorded,
oldest first, each with the reading the page left, none when it had none, and the reading it took, each with its
engine, and the change's cause and moment; a page that does not exist, or has no line, has an empty journal. A line
goes with its page, and with either of its readings. A transaction's changes take effect together when its block ends,
or none of them when it raises, and a transaction opened inside another joins it. The catalog is called from the event
loop's thread only, and nothing is awaited inside a transaction, so that a transaction is atomic for the other
coroutines.

Four ports share this contract, so that each holds only what its client calls.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from ..domain.document_rereads import DocumentRereadRecord, RereadRequestCounts
from ..domain.documents import LayoutSummary, NewDocument
from ..domain.ordering import Placement
from ..domain.pages import AttemptOutcome
from ..domain.reading_journal import ReadingChange, ReadingChangeRecord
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
    ReadingSettings,
    ScanRecord,
)
from ..domain.reread_estimates import ReadingCost
from ..domain.rereads import RereadOutcome
from ..domain.restore_points import RestorePointPage
from .scan_images import ScanInfo


@dataclass(frozen=True)
class QueueCounts:
    queued_count: int
    processing_count: int
    error_count: int
    done_count: int
    reread_waiting_count: int
    reread_reading_count: int
    reread_failed_count: int
    document_reread_running_count: int
    document_reread_paused_count: int


@dataclass(frozen=True)
class InterruptedReadings:
    requeued_page_count: int
    waiting_again_reread_count: int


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
    settings: ReadingSettings | None
    detected_numbers: tuple[str, ...]
    summary: OcrSummary | None
    created_at: datetime
    files: tuple[ReadingFile, ...]


@dataclass(frozen=True)
class NewDocumentReread:
    document_id: str
    restore_point_id: int
    engine: EngineIdentity
    includes_kept: bool
    page_count: int
    started_at: datetime
    #: None while unknown.
    estimated_seconds_per_page: float | None


@dataclass(frozen=True)
class ListedReading:
    reading: ReadingRecord
    is_imported: bool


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
    def requeue_interrupted_pages(self) -> InterruptedReadings: ...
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
    def request_reread(self, page_id: str, requested_at: datetime) -> None: ...
    def unlink_reread_request(self, page_id: str) -> None: ...
    def end_reread_attempt(self, claim: PageClaim, outcome: RereadOutcome) -> bool: ...
    def delete_canceled_reread_requests(self) -> frozenset[str]: ...
    def complete_reread(self, claim: PageClaim, reading: NewReading) -> bool: ...
    def choose_reading(self, page_id: str, reading: ReadingRecord, chosen_at: datetime) -> None: ...
    def end_kept_state(self, page_id: str) -> None: ...
    def get_reading(self, reading_id: str) -> ReadingRecord | None: ...
    def list_current_readings(self, document_id: str) -> list[ReadingRecord]: ...
    def requeue_page(self, page_id: str) -> None: ...
    def record_reading_change(self, change: ReadingChange) -> None: ...
    def list_reading_changes(self, page_id: str) -> list[ReadingChangeRecord]: ...


class ReconciledCatalog(Protocol):
    def open_transaction(self) -> AbstractContextManager[None]: ...
    def get_document(self, document_id: str) -> DocumentRecord | None: ...
    def list_document_ids(self) -> list[str]: ...
    def list_pages(self, document_id: str) -> list[PageRecord]: ...
    def get_page(self, page_id: str) -> PageRecord | None: ...
    def list_page_ids(self, document_id: str) -> list[str]: ...
    def record_scan(self, page_id: str, scan_record: ScanRecord) -> None: ...
    def adopt_reading(self, page_id: str, reading: NewReading) -> None: ...
    def record_reading_change(self, change: ReadingChange) -> None: ...
    def get_reading(self, reading_id: str) -> ReadingRecord | None: ...
    def list_reading_ids(self, page_id: str) -> list[str]: ...


class PageReadingsCatalog(Protocol):
    def get_page(self, page_id: str) -> PageRecord | None: ...
    def list_page_readings(self, page_id: str) -> list[ListedReading]: ...
    def get_page_reading(self, page_id: str, reading_id: str) -> ListedReading | None: ...


class DocumentRereadsCatalog(Protocol):
    def open_transaction(self) -> AbstractContextManager[None]: ...
    def get_document(self, document_id: str) -> DocumentRecord | None: ...
    def list_pages(self, document_id: str) -> list[PageRecord]: ...
    def get_latest_document_reread(self, document_id: str) -> DocumentRereadRecord | None: ...
    def count_reread_requests(self, document_reread_id: int) -> RereadRequestCounts: ...
    def list_reread_durations(self, document_reread_id: int) -> list[float | None]: ...
    def add_restore_point(self, document_id: str, saved_at: datetime, pages: Sequence[RestorePointPage]) -> int: ...
    def add_document_reread(self, reread: NewDocumentReread) -> int: ...
    def request_reread(self, page_id: str, requested_at: datetime, document_reread_id: int | None = None) -> None: ...
    def link_reread_request(self, page_id: str, document_reread_id: int) -> None: ...
    def pause_document_reread(self, document_reread_id: int, paused_at: datetime) -> None: ...
    def resume_document_reread(self, document_reread_id: int) -> None: ...
    def cancel_document_reread(self, document_reread_id: int, canceled_at: datetime) -> None: ...
    def delete_canceled_reread_requests(self) -> frozenset[str]: ...
    def list_reading_costs(self, engine: EngineIdentity) -> list[ReadingCost]: ...
    def sum_current_reading_sizes(self, document_id: str) -> Mapping[str, int]: ...
