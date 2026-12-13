"""The catalog of documents, pages and readings in SQLite (adapters/sqlite/catalog.py): its transactions, the order of
its lists, the changes of its documents and pages, its queue of pages to read and of re-read requests, the readings it
records and what they cost, and the journal of the readings."""

from __future__ import annotations

import contextlib
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from types import MappingProxyType

import pytest

from scanmylib.adapters.sqlite.catalog import SqliteCatalog
from scanmylib.adapters.sqlite.database import Database
from scanmylib.application.catalog import (
    InterruptedReadings,
    ListedReading,
    NewDocumentReread,
    NewPage,
    NewReading,
)
from scanmylib.application.scan_images import ScanInfo
from scanmylib.domain.document_rereads import DocumentRereadRecord, RereadRequestCounts
from scanmylib.domain.documents import NewDocument
from scanmylib.domain.pages import AttemptOutcome
from scanmylib.domain.reading_journal import JournalReading, ReadingChange, ReadingChangeCause, ReadingChangeRecord
from scanmylib.domain.readings import EngineIdentity
from scanmylib.domain.records import (
    DocumentChanges,
    DocumentRecord,
    KeptState,
    OcrSummary,
    PageChanges,
    PageClaim,
    PageRecord,
    ReadingFile,
    ReadingRecord,
    ReadingSettings,
    RereadRequest,
    RereadState,
    ScanRecord,
)
from scanmylib.domain.reread_estimates import ReadingCost
from scanmylib.domain.rereads import RereadOutcome
from scanmylib.domain.restore_points import RestorePointPage

DOCUMENT_ID = "0f000000-0000-4000-8000-000000000000"
MOMENT = "2026-10-12T20:00:00+02:00"
MOMENT_TIMESTAMP_SECONDS = datetime.fromisoformat(MOMENT).timestamp()
PAGE_BEING_READ_ID = "1f000000-0000-4000-8000-000000000000"
EARLIER_UPDATED_DOCUMENT_ID = "0a000000-0000-4000-8000-000000000000"
FIRST_TIED_DOCUMENT_ID = "0b000000-0000-4000-8000-000000000000"
SECOND_TIED_DOCUMENT_ID = "0c000000-0000-4000-8000-000000000000"
EARLIER_UPDATE_SECONDS = 100.0
LATER_UPDATE_SECONDS = 200.0
SECOND_RANK_PAGE_ID = "1a000000-0000-4000-8000-000000000000"
LATER_CAPTURE_PAGE_ID = "1b000000-0000-4000-8000-000000000000"
FIRST_TIED_PAGE_ID = "1c000000-0000-4000-8000-000000000001"
SECOND_TIED_PAGE_ID = "1c000000-0000-4000-8000-000000000002"
EARLIEST_CAPTURE_SECONDS = 1.0
TIED_CAPTURE_SECONDS = 5.0
LATER_CAPTURE_SECONDS = 9.0
STATUSES_BY_RANK = ("processing", "processing", "queued", "done", "error")
EXAMPLE_SLUG_PREFIX = "example-book-"
NEW_DOCUMENT = NewDocument("Example Book", "Jane Doe", "book", "Bought second-hand", True)
OTHER_AUTHOR = "John Roe"
FIRST_MOMENT_TEXT = "2026-10-13T09:00:00+02:00"
LATER_MOMENT_TEXT = "2026-10-13T10:30:00+02:00"
LATEST_MOMENT_TEXT = "2026-10-14T08:15:00+02:00"
FIRST_MOMENT = datetime.fromisoformat(FIRST_MOMENT_TEXT)
LATER_MOMENT = datetime.fromisoformat(LATER_MOMENT_TEXT)
LATEST_MOMENT = datetime.fromisoformat(LATEST_MOMENT_TEXT)
FIRST_ADDED_DOCUMENT_ID = "0d000000-0000-4000-8000-000000000001"
LATER_ADDED_DOCUMENT_ID = "0d000000-0000-4000-8000-000000000002"
OTHER_DOCUMENT_ID = "0e000000-0000-4000-8000-000000000000"
NEW_PAGE_ID = "1d000000-0000-4000-8000-000000000000"
SCAN = ScanInfo("jpg", 1200, 1600)
SCAN_RECORD = ScanRecord(sha256="e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855", size_bytes=0)
SEQ = 3
HINT_NUMBER = 12
SESSION_ID = "5e000000-0000-4000-8000-000000000000"
CAPTURED_MOMENT_TEXT = "2026-10-13T08:45:10+02:00"
CAPTURED_MOMENT = datetime.fromisoformat(CAPTURED_MOMENT_TEXT)
CAPTURED_TIMESTAMP_SECONDS = CAPTURED_MOMENT.timestamp()
UPLOADED_MOMENT_TEXT = "2026-10-13T08:45:40+02:00"
UPLOADED_MOMENT = datetime.fromisoformat(UPLOADED_MOMENT_TEXT)
MANUAL_NUMBER = 7
QUARTER_TURN_DEGREES = 90
REMOVED_PAGE_ID = "1f000000-0000-4000-8000-000000000001"
KEPT_PAGE_ID = "1f000000-0000-4000-8000-000000000002"
POSITIONS = MappingProxyType({"1e000000-0000-4000-8000-000000000001": 1.5, "1e000000-0000-4000-8000-000000000002": 2.5})
POSITIONED_PAGE_IDS = tuple(POSITIONS)
UNPOSITIONED_PAGE_ID = "1e000000-0000-4000-8000-000000000003"
POSITION_TO_CLEAR = 3.5
OTHER_DOCUMENT_PAGE_ID = "1e000000-0000-4000-8000-000000000004"
OTHER_DOCUMENT_POSITION = 0.5
ALREADY_READ_PAGE_ID = "3a000000-0000-4000-8000-000000000000"
FIRST_TIED_QUEUED_PAGE_ID = "3b000000-0000-4000-8000-000000000001"
SECOND_TIED_QUEUED_PAGE_ID = "3b000000-0000-4000-8000-000000000002"
EARLIER_UPLOADED_PAGE_ID = "3c000000-0000-4000-8000-000000000000"
QUEUED_PAGE_IDS = (EARLIER_UPLOADED_PAGE_ID, SECOND_TIED_QUEUED_PAGE_ID, FIRST_TIED_QUEUED_PAGE_ID)
EARLIEST_UPLOAD_MOMENT = datetime.fromisoformat("2026-10-13T08:46:00+02:00")
EARLIER_UPLOAD_MOMENT = datetime.fromisoformat("2026-10-13T08:47:00+02:00")
LATER_UPLOAD_MOMENT = datetime.fromisoformat("2026-10-13T08:48:00+02:00")
FAILURE_MESSAGE = "the sandbox could not read the page"
FAILED_OUTCOME = AttemptOutcome("error", 1, FAILURE_MESSAGE)
RETRIED_OUTCOME = AttemptOutcome("queued", 1, None)
DETECTED_NUMBERS = ("12",)
OCR_SUMMARY: OcrSummary = {
    "engine": "fake",
    "model": "Fake",
    "duration_s": 1.25,
    "at": "2026-10-13T08:49:00+02:00",
    "images": 0,
    "chars": 42,
}
READING_ID = "4a000000-0000-4000-8000-000000000000"
LATER_READING_ID = "4b000000-0000-4000-8000-000000000000"
UNKNOWN_READING_ID = "4c000000-0000-4000-8000-000000000000"
OTHER_PAGE_READING_ID = "4d000000-0000-4000-8000-000000000000"
OTHER_DOCUMENT_READING_ID = "4e000000-0000-4000-8000-000000000000"
UNREAD_PAGE_ID = "1f000000-0000-4000-8000-000000000003"
LATEST_UPLOAD_MOMENT = datetime.fromisoformat("2026-10-13T08:49:00+02:00")
ENGINE_IDENTITY = EngineIdentity(name="example-ocr", model="Example-OCR 1.0", pipeline_version="3.2")
READING_MOMENT_TEXT = "2026-10-13T08:49:00+02:00"
READING_FILES = (
    ReadingFile("images/20261013-084510_1d000000_1.jpg", "a" * 64, 2048),
    ReadingFile("ocr/20261013-084510_1d000000.json", "b" * 64, 512),
    ReadingFile("pages/20261013-084510_1d000000.md", "c" * 64, 42),
)
READING_SETTINGS = ReadingSettings(should_unwarp=True, should_detect_orientation=False, max_side_pixels=4096)
NEW_READING = NewReading(
    id=READING_ID,
    engine=ENGINE_IDENTITY,
    rotation=QUARTER_TURN_DEGREES,
    settings=READING_SETTINGS,
    detected_numbers=DETECTED_NUMBERS,
    summary=OCR_SUMMARY,
    created_at=datetime.fromisoformat(READING_MOMENT_TEXT),
    files=READING_FILES,
)
LATER_NUMBERS = ("13",)
LATER_READING = NewReading(
    id=LATER_READING_ID,
    engine=EngineIdentity(name=None, model=None, pipeline_version=None),
    rotation=0,
    settings=ReadingSettings(should_unwarp=False, should_detect_orientation=True, max_side_pixels=2048),
    detected_numbers=LATER_NUMBERS,
    summary={**OCR_SUMMARY, "chars": 43},
    created_at=datetime.fromisoformat(LATEST_MOMENT_TEXT),
    files=(),
)
LATER_READING_WITH_A_FILE = replace(LATER_READING, files=READING_FILES[:1])
ENGINE_WITH_ONE_PART_UNKNOWN = replace(ENGINE_IDENTITY, pipeline_version=None)
FIRST_GENERATION = 0
SECOND_GENERATION = 1
FIRST_TIED_REREAD_PAGE_ID = "5a000000-0000-4000-8000-000000000001"
SECOND_TIED_REREAD_PAGE_ID = "5a000000-0000-4000-8000-000000000002"
EARLIER_REREAD_PAGE_ID = "5b000000-0000-4000-8000-000000000000"
FRESH_SCAN_PAGE_ID = "5c000000-0000-4000-8000-000000000000"
REREAD_READING_ID = "6a000000-0000-4000-8000-000000000000"
FIRST_READING_IDS = MappingProxyType(
    {
        FIRST_TIED_REREAD_PAGE_ID: "6b000000-0000-4000-8000-000000000001",
        SECOND_TIED_REREAD_PAGE_ID: "6b000000-0000-4000-8000-000000000002",
        EARLIER_REREAD_PAGE_ID: "6b000000-0000-4000-8000-000000000003",
    }
)
FAILED_REREAD = RereadOutcome(RereadState.FAILED, 1, FAILURE_MESSAGE)
RETRIED_REREAD = RereadOutcome(RereadState.WAITING, 1, None)
REREAD_BEING_READ = RereadRequest(RereadState.READING, None)
WAITING_REREAD = RereadRequest(RereadState.WAITING, None)
FIRST_READING_CHANGE = ReadingChange(
    page_id=NEW_PAGE_ID,
    from_reading_id=None,
    to_reading_id=READING_ID,
    cause=ReadingChangeCause.FIRST_READING,
    changed_at=FIRST_MOMENT,
)
OTHER_PAGE_READING_CHANGE = ReadingChange(
    page_id=KEPT_PAGE_ID,
    from_reading_id=None,
    to_reading_id=OTHER_PAGE_READING_ID,
    cause=ReadingChangeCause.FIRST_READING,
    changed_at=LATER_MOMENT,
)
REREAD_READING_CHANGE = ReadingChange(
    page_id=NEW_PAGE_ID,
    from_reading_id=READING_ID,
    to_reading_id=LATER_READING_ID,
    cause=ReadingChangeCause.REREAD,
    changed_at=LATEST_MOMENT,
)


RESTORED_PAGE = RestorePointPage(
    page_id=NEW_PAGE_ID,
    reading_id=READING_ID,
    rotation=QUARTER_TURN_DEGREES,
    manual_number=MANUAL_NUMBER,
    is_excluded=True,
    position=POSITION_TO_CLEAR,
    kept_at=FIRST_MOMENT_TEXT,
    kept_reading_id=READING_ID,
)
OTHER_ENGINE_IDENTITY = EngineIdentity(name="example-ocr", model="Example-OCR 2.0", pipeline_version="4.0")
REREAD_PAGE_COUNT = 3
LAUNCH_SECONDS_PER_PAGE = 2.4
#: Ranks that order the pages neither as their ids nor as their book re-reads do.
RANKS_OF_TIED_REQUESTS = MappingProxyType(
    {NEW_PAGE_ID: 0, SECOND_TIED_REREAD_PAGE_ID: 1, FIRST_TIED_REREAD_PAGE_ID: 2, EARLIER_REREAD_PAGE_ID: 3}
)


@dataclass(frozen=True)
class ChangeUnderAClaim:
    description: str
    apply: Callable[[SqliteCatalog, PageClaim], bool]


CHANGES_UNDER_A_CLAIM = (
    ChangeUnderAClaim("ending-its-attempt", lambda catalog, claim: catalog.end_attempt(claim, FAILED_OUTCOME)),
    ChangeUnderAClaim("completing-its-page", lambda catalog, claim: catalog.complete_page(claim, NEW_READING)),
)
CHANGES_UNDER_A_REREAD_CLAIM = (
    ChangeUnderAClaim("ending-its-attempt", lambda catalog, claim: catalog.end_reread_attempt(claim, FAILED_REREAD)),
    ChangeUnderAClaim(
        "completing-its-re-read",
        lambda catalog, claim: catalog.complete_reread(claim, replace(LATER_READING, id=REREAD_READING_ID)),
    ),
)


def insert_document(database: Database, document_id: str, *, updated_timestamp_seconds: float) -> None:
    database.execute(
        "INSERT INTO documents (id, slug, title, kind, created_at, updated_at, updated_ts)"
        " VALUES (?, ?, 'Example Book', 'book', ?, ?, ?)",
        (document_id, document_id, MOMENT, MOMENT, updated_timestamp_seconds),
    )


def insert_page(
    database: Database, document_id: str, page_id: str, *, status: str, rank: int, captured_timestamp_seconds: float
) -> None:
    database.execute(
        "INSERT INTO pages (id, document_id, key, scan_ext, captured_at, captured_ts, uploaded_at, uploaded_ts,"
        " width, height, status, rank) VALUES (?, ?, ?, 'jpg', ?, ?, ?, ?, 1200, 1000, ?, ?)",
        (
            page_id,
            document_id,
            page_id,
            MOMENT,
            captured_timestamp_seconds,
            MOMENT,
            MOMENT_TIMESTAMP_SECONDS,
            status,
            rank,
        ),
    )


def insert_a_page_being_read(database: Database) -> None:
    insert_document(database, DOCUMENT_ID, updated_timestamp_seconds=MOMENT_TIMESTAMP_SECONDS)
    insert_page(
        database,
        DOCUMENT_ID,
        PAGE_BEING_READ_ID,
        status="processing",
        rank=0,
        captured_timestamp_seconds=MOMENT_TIMESTAMP_SECONDS,
    )


def add_example_document(catalog: SqliteCatalog, document_id: str, *, added_at: datetime) -> None:
    catalog.add_document(document_id, f"{EXAMPLE_SLUG_PREFIX}{document_id}", NEW_DOCUMENT, added_at)


def add_example_page(
    catalog: SqliteCatalog, page_id: str, *, document_id: str = DOCUMENT_ID, uploaded_at: datetime = UPLOADED_MOMENT
) -> None:
    catalog.add_page(
        NewPage(
            id=page_id,
            document_id=document_id,
            key=page_id,
            scan=SCAN,
            scan_record=SCAN_RECORD,
            session_id=SESSION_ID,
            seq=SEQ,
            hint_number=HINT_NUMBER,
            captured_at=CAPTURED_MOMENT,
            uploaded_at=uploaded_at,
        )
    )


def claim_the_next_page(catalog: SqliteCatalog) -> PageClaim:
    claim = catalog.claim_next_page()
    if claim is None:
        raise LookupError("no queued page to claim")
    return claim


def read_example_page(catalog: SqliteCatalog, page_id: str, *, uploaded_at: datetime) -> None:
    add_example_page(catalog, page_id, uploaded_at=uploaded_at)
    catalog.complete_page(claim_the_next_page(catalog), replace(NEW_READING, id=FIRST_READING_IDS[page_id]))


def reread_the_next_page(catalog: SqliteCatalog) -> PageClaim:
    return claim_the_next_page(catalog)


def read_a_page_then_read_it_again_with_another_page_read_between(catalog: SqliteCatalog) -> None:
    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
    add_example_page(catalog, NEW_PAGE_ID, uploaded_at=EARLIER_UPLOAD_MOMENT)
    catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
    catalog.record_reading_change(FIRST_READING_CHANGE)
    add_example_page(catalog, KEPT_PAGE_ID, uploaded_at=LATER_UPLOAD_MOMENT)
    catalog.complete_page(claim_the_next_page(catalog), replace(NEW_READING, id=OTHER_PAGE_READING_ID))
    catalog.record_reading_change(OTHER_PAGE_READING_CHANGE)
    catalog.request_reread(NEW_PAGE_ID, LATER_MOMENT)
    catalog.complete_reread(reread_the_next_page(catalog), LATER_READING)
    catalog.record_reading_change(REREAD_READING_CHANGE)


def import_a_reading_then_read_its_page_again_and_read_another_page(database: Database) -> None:
    imported_reading = replace(NEW_READING, id=UNKNOWN_READING_ID, settings=None)
    insert_document(database, DOCUMENT_ID, updated_timestamp_seconds=MOMENT_TIMESTAMP_SECONDS)
    insert_page(
        database,
        DOCUMENT_ID,
        NEW_PAGE_ID,
        status="queued",
        rank=0,
        captured_timestamp_seconds=MOMENT_TIMESTAMP_SECONDS,
    )
    catalog = SqliteCatalog(database)
    catalog.adopt_reading(NEW_PAGE_ID, imported_reading)
    catalog.record_reading_change(
        replace(FIRST_READING_CHANGE, to_reading_id=imported_reading.id, cause=ReadingChangeCause.ADOPTION)
    )
    catalog.complete_page(claim_the_next_page(catalog), LATER_READING)
    catalog.record_reading_change(
        replace(REREAD_READING_CHANGE, from_reading_id=imported_reading.id, cause=ReadingChangeCause.REREAD)
    )
    insert_page(
        database,
        DOCUMENT_ID,
        KEPT_PAGE_ID,
        status="queued",
        rank=1,
        captured_timestamp_seconds=MOMENT_TIMESTAMP_SECONDS,
    )
    catalog.complete_page(claim_the_next_page(catalog), replace(NEW_READING, id=OTHER_PAGE_READING_ID))


def launch_a_book_reread(
    catalog: SqliteCatalog, *, started_at: datetime, engine: EngineIdentity = ENGINE_IDENTITY
) -> int:
    restore_point_id = catalog.add_restore_point(DOCUMENT_ID, started_at, ())
    return catalog.add_document_reread(
        NewDocumentReread(
            document_id=DOCUMENT_ID,
            restore_point_id=restore_point_id,
            engine=engine,
            includes_kept=False,
            page_count=REREAD_PAGE_COUNT,
            started_at=started_at,
            estimated_seconds_per_page=LAUNCH_SECONDS_PER_PAGE,
        )
    )


def read_request_rows(database: Database) -> list[tuple[object, ...]]:
    rows = database.all(
        "SELECT page_id, state, attempts, error, requested_ts, document_reread_id FROM rereads ORDER BY page_id"
    )
    return [tuple(row) for row in rows]


def count_rows_of(database: Database, table: str) -> int:
    row = database.one(f"SELECT COUNT(*) AS n FROM {table}")  # noqa: S608 (names from this file, no outside text)
    return 0 if row is None else int(row["n"])


def count_reading_changes(database: Database) -> int:
    row = database.one("SELECT COUNT(*) AS line_count FROM reading_changes")
    return 0 if row is None else int(row["line_count"])


class AbandonedTransaction(Exception):
    pass


@dataclass(frozen=True)
class RequeuedPages:
    interrupted_readings: InterruptedReadings
    page_statuses: list[str]


@dataclass(frozen=True)
class ClearedPositions:
    cleared_count: int
    other_document_positions: list[float | None]


@dataclass(frozen=True)
class ClaimedPages:
    claimed_page_ids: list[str]
    claim_once_none_is_queued: PageClaim | None


@dataclass(frozen=True)
class ChangedPage:
    is_changed: bool
    pages: list[PageRecord]
    reading: ReadingRecord | None


@dataclass(frozen=True)
class PageReadTwice:
    pages: list[PageRecord]
    page_read_alone: PageRecord | None
    first_reading: ReadingRecord | None
    later_reading: ReadingRecord | None


@dataclass(frozen=True)
class RemovedPageWithAReading:
    reading_before: ReadingRecord | None
    reading_after: ReadingRecord | None


@dataclass(frozen=True)
class ClaimedRereads:
    claims: list[tuple[str, bool]]
    rereads: list[tuple[str, str, RereadRequest | None]]
    claim_once_none_waits: PageClaim | None


@dataclass(frozen=True)
class ClaimsAroundAPause:
    page_id_claimed_while_paused: str
    claim_once_only_the_paused_requests_wait: PageClaim | None
    page_id_claimed_once_resumed: str


@dataclass(frozen=True)
class LinkedRequest:
    rows_before: list[tuple[object, ...]]
    rows_once_linked: list[tuple[object, ...]]
    document_reread_id: int


@dataclass(frozen=True)
class AbandonedLaunch:
    restore_point_count: int
    restore_point_page_count: int
    document_reread_count: int
    request_rows: list[tuple[object, ...]]


@dataclass(frozen=True)
class SavedRestorePoint:
    restore_point_id: int
    rows: list[tuple[object, ...]]


@dataclass(frozen=True)
class LatestReread:
    reread: DocumentRereadRecord | None
    later_reread_id: int


@dataclass(frozen=True)
class RequestedReread:
    page: PageRecord | None
    attempts_when_claimed: int


@dataclass(frozen=True)
class EndedReread:
    is_changed: bool
    page: PageRecord | None
    next_claim: PageClaim | None


@dataclass(frozen=True)
class CompletedReread:
    is_changed: bool
    page: PageRecord | None
    first_reading: ReadingRecord | None
    reread_reading: ReadingRecord | None


@dataclass(frozen=True)
class ChosenReading:
    page_before: PageRecord | None
    page: PageRecord | None


@dataclass(frozen=True)
class InterruptedRereads:
    interrupted_readings: InterruptedReadings
    interrupted_reread: RereadRequest | None
    next_claim: PageClaim | None


@dataclass(frozen=True)
class RemovedPageWithAJournal:
    line_count_before: int
    line_count_after: int


@dataclass(frozen=True)
class ListedPageReadings:
    listed: list[ListedReading]
    read_alone: list[ReadingRecord | None]


@dataclass(frozen=True)
class GottenPageReadings:
    gotten: list[ListedReading | None]
    listed: list[ListedReading]
    of_another_page: ListedReading | None


@dataclass(frozen=True)
class ReadingCosts:
    of_the_engine: list[ReadingCost]
    of_the_engine_that_names_nothing: list[ReadingCost]


@dataclass(frozen=True)
class CurrentReadings:
    listed: list[ReadingRecord]
    read_alone: list[ReadingRecord | None]


@dataclass(frozen=True)
class CanceledRequestsDeletion:
    deleted_page_ids: frozenset[str]
    request_rows: list[tuple[object, ...]]


class TestTheSqliteCatalog:
    class TestTheOpenTransactionMethod:
        class TestWhenItsBlockRaises:
            @pytest.fixture
            def page_statuses(self, tmp_path: Path) -> list[str]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    insert_a_page_being_read(database)
                    catalog = SqliteCatalog(database)
                    with contextlib.suppress(AbandonedTransaction), catalog.open_transaction():
                        catalog.requeue_interrupted_pages()
                        raise AbandonedTransaction
                    return [page.status for page in catalog.list_pages(DOCUMENT_ID)]

            def test_should_drop_its_changes(self, page_statuses: list[str]) -> None:
                assert page_statuses == ["processing"]

        class TestWhenItIsOpenedInsideAnotherWhoseBlockRaises:
            @pytest.fixture
            def page_statuses(self, tmp_path: Path) -> list[str]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    insert_a_page_being_read(database)
                    catalog = SqliteCatalog(database)
                    with contextlib.suppress(AbandonedTransaction), catalog.open_transaction():
                        with catalog.open_transaction():
                            catalog.requeue_interrupted_pages()
                        raise AbandonedTransaction
                    return [page.status for page in catalog.list_pages(DOCUMENT_ID)]

            def test_should_drop_the_changes_of_the_inner_one_too_since_it_joined_the_outer_one(
                self, page_statuses: list[str]
            ) -> None:
                assert page_statuses == ["processing"]

    class TestTheListDocumentsMethod:
        class TestWhenTwoDocumentsWereUpdatedAtTheSameMoment:
            @pytest.fixture
            def listed_document_ids(self, tmp_path: Path) -> list[str]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    insert_document(database, SECOND_TIED_DOCUMENT_ID, updated_timestamp_seconds=LATER_UPDATE_SECONDS)
                    insert_document(
                        database, EARLIER_UPDATED_DOCUMENT_ID, updated_timestamp_seconds=EARLIER_UPDATE_SECONDS
                    )
                    insert_document(database, FIRST_TIED_DOCUMENT_ID, updated_timestamp_seconds=LATER_UPDATE_SECONDS)
                    return [document.id for document in SqliteCatalog(database).list_documents()]

            def test_should_list_the_most_recently_updated_first_and_those_updated_together_by_id(
                self, listed_document_ids: list[str]
            ) -> None:
                assert listed_document_ids == [
                    FIRST_TIED_DOCUMENT_ID,
                    SECOND_TIED_DOCUMENT_ID,
                    EARLIER_UPDATED_DOCUMENT_ID,
                ]

    class TestTheListPagesMethod:
        class TestWhenPagesShareARank:
            @pytest.fixture
            def listed_page_ids(self, tmp_path: Path) -> list[str]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    insert_document(database, DOCUMENT_ID, updated_timestamp_seconds=MOMENT_TIMESTAMP_SECONDS)
                    for page_id, rank, captured_timestamp_seconds in (
                        (SECOND_RANK_PAGE_ID, 1, EARLIEST_CAPTURE_SECONDS),
                        (LATER_CAPTURE_PAGE_ID, 0, LATER_CAPTURE_SECONDS),
                        (SECOND_TIED_PAGE_ID, 0, TIED_CAPTURE_SECONDS),
                        (FIRST_TIED_PAGE_ID, 0, TIED_CAPTURE_SECONDS),
                    ):
                        insert_page(
                            database,
                            DOCUMENT_ID,
                            page_id,
                            status="done",
                            rank=rank,
                            captured_timestamp_seconds=captured_timestamp_seconds,
                        )
                    return [page.id for page in SqliteCatalog(database).list_pages(DOCUMENT_ID)]

            def test_should_list_them_by_rank_then_by_capture_then_by_id(self, listed_page_ids: list[str]) -> None:
                assert listed_page_ids == [
                    FIRST_TIED_PAGE_ID,
                    SECOND_TIED_PAGE_ID,
                    LATER_CAPTURE_PAGE_ID,
                    SECOND_RANK_PAGE_ID,
                ]

    class TestTheRequeueInterruptedPagesMethod:
        class TestWhenPagesAreBeingRead:
            @pytest.fixture
            def requeued_pages(self, tmp_path: Path) -> RequeuedPages:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    insert_document(database, DOCUMENT_ID, updated_timestamp_seconds=MOMENT_TIMESTAMP_SECONDS)
                    for rank, status in enumerate(STATUSES_BY_RANK):
                        insert_page(
                            database,
                            DOCUMENT_ID,
                            f"2a000000-0000-4000-8000-{rank:012d}",
                            status=status,
                            rank=rank,
                            captured_timestamp_seconds=MOMENT_TIMESTAMP_SECONDS,
                        )
                    catalog = SqliteCatalog(database)
                    interrupted_readings = catalog.requeue_interrupted_pages()
                    return RequeuedPages(
                        interrupted_readings, [page.status for page in catalog.list_pages(DOCUMENT_ID)]
                    )

            def test_should_queue_again_the_pages_being_read_and_only_those(
                self, requeued_pages: RequeuedPages
            ) -> None:
                assert requeued_pages.page_statuses == ["queued", "queued", "queued", "done", "error"]

            def test_should_count_the_pages_it_queued_again(self, requeued_pages: RequeuedPages) -> None:
                assert requeued_pages.interrupted_readings == InterruptedReadings(
                    requeued_page_count=2, waiting_again_reread_count=0
                )

        class TestWhenAReReadIsBeingRead:
            @pytest.fixture
            def interrupted_rereads(self, tmp_path: Path) -> InterruptedRereads:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    read_example_page(catalog, EARLIER_REREAD_PAGE_ID, uploaded_at=EARLIEST_UPLOAD_MOMENT)
                    read_example_page(catalog, FIRST_TIED_REREAD_PAGE_ID, uploaded_at=EARLIER_UPLOAD_MOMENT)
                    catalog.request_reread(EARLIER_REREAD_PAGE_ID, FIRST_MOMENT)
                    reread_the_next_page(catalog)
                    catalog.request_reread(FIRST_TIED_REREAD_PAGE_ID, LATER_MOMENT)
                    interrupted_readings = catalog.requeue_interrupted_pages()
                    interrupted_page = catalog.get_page(EARLIER_REREAD_PAGE_ID)
                    return InterruptedRereads(
                        interrupted_readings=interrupted_readings,
                        interrupted_reread=None if interrupted_page is None else interrupted_page.reread,
                        next_claim=catalog.claim_next_page(),
                    )

            def test_should_make_its_request_wait_again(self, interrupted_rereads: InterruptedRereads) -> None:
                assert interrupted_rereads.interrupted_reread == WAITING_REREAD

            def test_should_count_it_among_the_re_reads_that_wait_again_and_not_among_the_queued_pages(
                self, interrupted_rereads: InterruptedRereads
            ) -> None:
                assert interrupted_rereads.interrupted_readings == InterruptedReadings(
                    requeued_page_count=0, waiting_again_reread_count=1
                )

            def test_should_keep_its_place_in_the_line_since_it_was_requested_first(
                self, interrupted_rereads: InterruptedRereads
            ) -> None:
                next_claim = interrupted_rereads.next_claim
                assert next_claim is not None
                assert next_claim.page_id == EARLIER_REREAD_PAGE_ID

    class TestTheAddDocumentMethod:
        class TestWhenTwoAreAddedOneAfterTheOther:
            @pytest.fixture
            def documents(self, tmp_path: Path) -> list[DocumentRecord]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, FIRST_ADDED_DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_document(catalog, LATER_ADDED_DOCUMENT_ID, added_at=LATER_MOMENT)
                    return catalog.list_documents()

            def test_should_record_each_created_and_last_updated_at_the_moment_it_was_added(
                self, documents: list[DocumentRecord]
            ) -> None:
                assert [(document.id, document.created_at, document.updated_at) for document in documents] == [
                    (LATER_ADDED_DOCUMENT_ID, LATER_MOMENT_TEXT, LATER_MOMENT_TEXT),
                    (FIRST_ADDED_DOCUMENT_ID, FIRST_MOMENT_TEXT, FIRST_MOMENT_TEXT),
                ]

            def test_should_record_each_with_its_slug_and_the_fields_of_the_new_document(
                self, documents: list[DocumentRecord]
            ) -> None:
                assert {
                    document.id: (
                        document.slug,
                        document.title,
                        document.author,
                        document.kind,
                        document.notes,
                        document.unwarp,
                    )
                    for document in documents
                } == {
                    document_id: (
                        f"{EXAMPLE_SLUG_PREFIX}{document_id}",
                        NEW_DOCUMENT.title,
                        NEW_DOCUMENT.author,
                        NEW_DOCUMENT.kind,
                        NEW_DOCUMENT.notes,
                        NEW_DOCUMENT.unwarp,
                    )
                    for document_id in (FIRST_ADDED_DOCUMENT_ID, LATER_ADDED_DOCUMENT_ID)
                }

    class TestTheTouchDocumentMethod:
        class TestWhenTheFirstOfTwoDocumentsIsTouched:
            @pytest.fixture
            def documents(self, tmp_path: Path) -> list[DocumentRecord]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, FIRST_ADDED_DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_document(catalog, LATER_ADDED_DOCUMENT_ID, added_at=LATER_MOMENT)
                    catalog.touch_document(FIRST_ADDED_DOCUMENT_ID, LATEST_MOMENT)
                    return catalog.list_documents()

            def test_should_record_the_moment_of_its_last_update_and_keep_that_of_its_creation(
                self, documents: list[DocumentRecord]
            ) -> None:
                assert [(document.id, document.created_at, document.updated_at) for document in documents] == [
                    (FIRST_ADDED_DOCUMENT_ID, FIRST_MOMENT_TEXT, LATEST_MOMENT_TEXT),
                    (LATER_ADDED_DOCUMENT_ID, LATER_MOMENT_TEXT, LATER_MOMENT_TEXT),
                ]

    class TestTheUpdateDocumentMethod:
        class TestWhenItsChangesHoldSomeOfItsFields:
            @pytest.fixture
            def documents(self, tmp_path: Path) -> list[DocumentRecord]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, FIRST_ADDED_DOCUMENT_ID, added_at=FIRST_MOMENT)
                    catalog.update_document(FIRST_ADDED_DOCUMENT_ID, DocumentChanges(author=OTHER_AUTHOR, unwarp=False))
                    return catalog.list_documents()

            def test_should_set_those_fields_and_keep_the_others(self, documents: list[DocumentRecord]) -> None:
                assert [
                    (document.title, document.author, document.kind, document.notes, document.unwarp)
                    for document in documents
                ] == [(NEW_DOCUMENT.title, OTHER_AUTHOR, NEW_DOCUMENT.kind, NEW_DOCUMENT.notes, False)]

        class TestWhenItsChangesHoldNoField:
            @pytest.fixture
            def update_the_document(self, tmp_path: Path, request: pytest.FixtureRequest) -> Callable[[], None]:
                database = Database(tmp_path / "scanmylib.db")
                request.addfinalizer(database.close)
                catalog = SqliteCatalog(database)
                add_example_document(catalog, FIRST_ADDED_DOCUMENT_ID, added_at=FIRST_MOMENT)
                return lambda: catalog.update_document(FIRST_ADDED_DOCUMENT_ID, DocumentChanges())

            def test_should_refuse_them_since_an_update_sets_at_least_one(
                self, update_the_document: Callable[[], None]
            ) -> None:
                with pytest.raises(ValueError, match="at least one"):
                    update_the_document()

    class TestTheRemoveDocumentMethod:
        class TestWhenItHasAPage:
            @pytest.fixture
            def page(self, tmp_path: Path) -> PageRecord | None:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    insert_a_page_being_read(database)
                    catalog = SqliteCatalog(database)
                    catalog.remove_document(DOCUMENT_ID)
                    return catalog.get_page(PAGE_BEING_READ_ID)

            def test_should_remove_its_page_with_it(self, page: PageRecord | None) -> None:
                assert page is None

        class TestWhenItHasARestorePointAndABookReRead:
            @pytest.fixture
            def row_counts(self, tmp_path: Path) -> tuple[int, ...]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID)
                    catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
                    catalog.add_restore_point(DOCUMENT_ID, FIRST_MOMENT, (RESTORED_PAGE,))
                    document_reread_id = launch_a_book_reread(catalog, started_at=FIRST_MOMENT)
                    catalog.request_reread(NEW_PAGE_ID, FIRST_MOMENT, document_reread_id)
                    catalog.remove_document(DOCUMENT_ID)
                    return tuple(
                        count_rows_of(database, table)
                        for table in ("restore_points", "restore_point_pages", "document_rereads", "rereads")
                    )

            def test_should_remove_its_restore_points_and_its_re_reads_with_it(
                self, row_counts: tuple[int, ...]
            ) -> None:
                assert row_counts == (0, 0, 0, 0)

    class TestTheAddPageMethod:
        class TestWhenAPageIsAdded:
            @pytest.fixture
            def pages(self, tmp_path: Path) -> list[PageRecord]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID)
                    return catalog.list_pages(DOCUMENT_ID)

            def test_should_record_it_queued_for_reading_with_the_fields_of_its_upload(
                self, pages: list[PageRecord]
            ) -> None:
                assert [
                    (
                        page.id,
                        page.key,
                        page.scan_ext,
                        page.width,
                        page.height,
                        page.session_id,
                        page.seq,
                        page.hint_number,
                        page.captured_at,
                        page.captured_ts,
                        page.uploaded_at,
                        page.status,
                    )
                    for page in pages
                ] == [
                    (
                        NEW_PAGE_ID,
                        NEW_PAGE_ID,
                        SCAN.ext,
                        SCAN.width,
                        SCAN.height,
                        SESSION_ID,
                        SEQ,
                        HINT_NUMBER,
                        CAPTURED_MOMENT_TEXT,
                        CAPTURED_TIMESTAMP_SECONDS,
                        UPLOADED_MOMENT_TEXT,
                        "queued",
                    )
                ]

            def test_should_record_what_the_store_holds_of_its_scan(self, pages: list[PageRecord]) -> None:
                assert [page.scan_record for page in pages] == [SCAN_RECORD]

            def test_should_give_it_no_reading_engine_since_no_engine_has_read_it_yet(
                self, pages: list[PageRecord]
            ) -> None:
                assert [page.reading_engine for page in pages] == [None]

        class TestWhenThePageComesFromALibraryWhoseScansAreNotInTheStore:
            @pytest.fixture
            def pages(self, tmp_path: Path) -> list[PageRecord]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    insert_a_page_being_read(database)
                    return SqliteCatalog(database).list_pages(DOCUMENT_ID)

            def test_should_read_it_without_a_record_of_its_scan(self, pages: list[PageRecord]) -> None:
                assert [(page.id, page.scan_record) for page in pages] == [(PAGE_BEING_READ_ID, None)]

    class TestTheUpdatePageMethod:
        class TestWhenItsChangesLeaveItsManualNumberAsItIs:
            @pytest.fixture
            def pages(self, tmp_path: Path) -> list[PageRecord]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID)
                    catalog.update_page(NEW_PAGE_ID, PageChanges(manual_number=MANUAL_NUMBER))
                    catalog.update_page(NEW_PAGE_ID, PageChanges(excluded=True))
                    return catalog.list_pages(DOCUMENT_ID)

            def test_should_keep_its_manual_number_and_set_the_field_they_hold(self, pages: list[PageRecord]) -> None:
                assert [(page.manual_number, page.excluded) for page in pages] == [(MANUAL_NUMBER, True)]

        class TestWhenItsChangesHoldNoField:
            @pytest.fixture
            def update_the_page(self, tmp_path: Path, request: pytest.FixtureRequest) -> Callable[[], None]:
                database = Database(tmp_path / "scanmylib.db")
                request.addfinalizer(database.close)
                catalog = SqliteCatalog(database)
                add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                add_example_page(catalog, NEW_PAGE_ID)
                return lambda: catalog.update_page(NEW_PAGE_ID, PageChanges())

            def test_should_refuse_them_since_an_update_sets_at_least_one(
                self, update_the_page: Callable[[], None]
            ) -> None:
                with pytest.raises(ValueError, match="at least one"):
                    update_the_page()

        class TestWhenItsManualNumberIsNone:
            @pytest.fixture
            def pages(self, tmp_path: Path) -> list[PageRecord]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID)
                    catalog.update_page(NEW_PAGE_ID, PageChanges(manual_number=MANUAL_NUMBER))
                    catalog.update_page(NEW_PAGE_ID, PageChanges(manual_number=None))
                    return catalog.list_pages(DOCUMENT_ID)

            def test_should_clear_the_manual_number_of_the_page(self, pages: list[PageRecord]) -> None:
                assert [page.manual_number for page in pages] == [None]

        class TestWhenItsChangesHoldARotation:
            @pytest.fixture
            def pages(self, tmp_path: Path) -> list[PageRecord]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID)
                    catalog.update_page(NEW_PAGE_ID, PageChanges(rotation=QUARTER_TURN_DEGREES))
                    return catalog.list_pages(DOCUMENT_ID)

            def test_should_set_the_rotation_of_the_page(self, pages: list[PageRecord]) -> None:
                assert [page.rotation for page in pages] == [QUARTER_TURN_DEGREES]

    class TestTheSetPagePositionsMethod:
        class TestWhenOneOfThePositionsIsNone:
            @pytest.fixture
            def positions_by_page_id(self, tmp_path: Path) -> dict[str, float | None]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    for page_id in (*POSITIONED_PAGE_IDS, UNPOSITIONED_PAGE_ID):
                        add_example_page(catalog, page_id)
                    catalog.set_page_positions({UNPOSITIONED_PAGE_ID: POSITION_TO_CLEAR})
                    catalog.set_page_positions({**POSITIONS, UNPOSITIONED_PAGE_ID: None})
                    return {page.id: page.position for page in catalog.list_pages(DOCUMENT_ID)}

            def test_should_give_each_page_its_own_position(
                self, positions_by_page_id: dict[str, float | None]
            ) -> None:
                assert {page_id: positions_by_page_id[page_id] for page_id in POSITIONED_PAGE_IDS} == POSITIONS

            def test_should_clear_the_position_of_the_page_given_none(
                self, positions_by_page_id: dict[str, float | None]
            ) -> None:
                assert positions_by_page_id[UNPOSITIONED_PAGE_ID] is None

    class TestTheRemovePageMethod:
        class TestWhenItsDocumentHasAnotherPage:
            @pytest.fixture
            def page_ids(self, tmp_path: Path) -> list[str]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, REMOVED_PAGE_ID)
                    add_example_page(catalog, KEPT_PAGE_ID)
                    catalog.remove_page(REMOVED_PAGE_ID)
                    return [page.id for page in catalog.list_pages(DOCUMENT_ID)]

            def test_should_remove_that_page_and_keep_the_other(self, page_ids: list[str]) -> None:
                assert page_ids == [KEPT_PAGE_ID]

        class TestWhenThePageHasAReading:
            @pytest.fixture
            def removed_page(self, tmp_path: Path) -> RemovedPageWithAReading:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID)
                    catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
                    reading_before = catalog.get_reading(READING_ID)
                    catalog.remove_page(NEW_PAGE_ID)
                    return RemovedPageWithAReading(reading_before, catalog.get_reading(READING_ID))

            def test_should_remove_its_reading_with_it(self, removed_page: RemovedPageWithAReading) -> None:
                assert (removed_page.reading_before is not None, removed_page.reading_after) == (True, None)

        class TestWhenThePageHasAReReadRequest:
            @pytest.fixture
            def next_claim(self, tmp_path: Path) -> PageClaim | None:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    read_example_page(catalog, EARLIER_REREAD_PAGE_ID, uploaded_at=EARLIER_UPLOAD_MOMENT)
                    catalog.request_reread(EARLIER_REREAD_PAGE_ID, FIRST_MOMENT)
                    catalog.remove_page(EARLIER_REREAD_PAGE_ID)
                    return catalog.claim_next_page()

            def test_should_remove_its_request_with_it_so_that_nothing_is_left_to_re_read(
                self, next_claim: PageClaim | None
            ) -> None:
                assert next_claim is None

        class TestWhenThePageIsSavedInARestorePoint:
            @pytest.fixture
            def restore_point_page_count(self, tmp_path: Path) -> int:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID)
                    catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
                    catalog.add_restore_point(DOCUMENT_ID, FIRST_MOMENT, (RESTORED_PAGE,))
                    catalog.remove_page(NEW_PAGE_ID)
                    return count_rows_of(database, "restore_point_pages")

            def test_should_remove_its_row_of_the_restore_point_with_the_readings_it_names(
                self, restore_point_page_count: int
            ) -> None:
                assert restore_point_page_count == 0

        class TestWhenThePageHasAJournal:
            @pytest.fixture
            def removed_page(self, tmp_path: Path) -> RemovedPageWithAJournal:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    read_a_page_then_read_it_again_with_another_page_read_between(catalog)
                    line_count_before = count_reading_changes(database)
                    catalog.remove_page(NEW_PAGE_ID)
                    return RemovedPageWithAJournal(line_count_before, count_reading_changes(database))

            def test_should_remove_its_lines_with_it_and_keep_those_of_the_other_page(
                self, removed_page: RemovedPageWithAJournal
            ) -> None:
                assert (removed_page.line_count_before, removed_page.line_count_after) == (3, 1)

    class TestTheClearPagePositionsMethod:
        class TestWhenSomeOfItsPagesHaveAPosition:
            @pytest.fixture
            def cleared_positions(self, tmp_path: Path) -> ClearedPositions:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_document(catalog, OTHER_DOCUMENT_ID, added_at=FIRST_MOMENT)
                    for page_id in (*POSITIONED_PAGE_IDS, UNPOSITIONED_PAGE_ID):
                        add_example_page(catalog, page_id)
                    add_example_page(catalog, OTHER_DOCUMENT_PAGE_ID, document_id=OTHER_DOCUMENT_ID)
                    catalog.set_page_positions({**POSITIONS, OTHER_DOCUMENT_PAGE_ID: OTHER_DOCUMENT_POSITION})
                    cleared_count = catalog.clear_page_positions(DOCUMENT_ID)
                    return ClearedPositions(
                        cleared_count, [page.position for page in catalog.list_pages(OTHER_DOCUMENT_ID)]
                    )

            def test_should_count_the_pages_that_had_one(self, cleared_positions: ClearedPositions) -> None:
                assert cleared_positions.cleared_count == len(POSITIONS)

            def test_should_keep_the_positions_of_another_document(self, cleared_positions: ClearedPositions) -> None:
                assert cleared_positions.other_document_positions == [OTHER_DOCUMENT_POSITION]

    class TestTheClaimNextPageMethod:
        class TestWhenPagesAreQueued:
            @pytest.fixture
            def claimed_pages(self, tmp_path: Path) -> ClaimedPages:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, ALREADY_READ_PAGE_ID, uploaded_at=EARLIEST_UPLOAD_MOMENT)
                    catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
                    add_example_page(catalog, EARLIER_UPLOADED_PAGE_ID, uploaded_at=EARLIER_UPLOAD_MOMENT)
                    add_example_page(catalog, SECOND_TIED_QUEUED_PAGE_ID, uploaded_at=LATER_UPLOAD_MOMENT)
                    add_example_page(catalog, FIRST_TIED_QUEUED_PAGE_ID, uploaded_at=LATER_UPLOAD_MOMENT)
                    claimed_page_ids = [claim_the_next_page(catalog).page_id for _ in QUEUED_PAGE_IDS]
                    return ClaimedPages(claimed_page_ids, catalog.claim_next_page())

            def test_should_claim_each_queued_page_once_by_upload_then_by_id(self, claimed_pages: ClaimedPages) -> None:
                assert claimed_pages.claimed_page_ids == [
                    EARLIER_UPLOADED_PAGE_ID,
                    FIRST_TIED_QUEUED_PAGE_ID,
                    SECOND_TIED_QUEUED_PAGE_ID,
                ]

            def test_should_claim_none_once_every_queued_page_is_claimed(self, claimed_pages: ClaimedPages) -> None:
                assert claimed_pages.claim_once_none_is_queued is None

        class TestWhenReReadsWaitAndAPageIsQueuedAfterThem:
            @pytest.fixture
            def claimed_rereads(self, tmp_path: Path) -> ClaimedRereads:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    read_example_page(catalog, EARLIER_REREAD_PAGE_ID, uploaded_at=EARLIEST_UPLOAD_MOMENT)
                    read_example_page(catalog, SECOND_TIED_REREAD_PAGE_ID, uploaded_at=EARLIER_UPLOAD_MOMENT)
                    read_example_page(catalog, FIRST_TIED_REREAD_PAGE_ID, uploaded_at=LATER_UPLOAD_MOMENT)
                    catalog.request_reread(EARLIER_REREAD_PAGE_ID, LATER_MOMENT)
                    catalog.request_reread(SECOND_TIED_REREAD_PAGE_ID, FIRST_MOMENT)
                    catalog.request_reread(FIRST_TIED_REREAD_PAGE_ID, FIRST_MOMENT)
                    add_example_page(catalog, FRESH_SCAN_PAGE_ID, uploaded_at=LATEST_MOMENT)
                    claims = [claim_the_next_page(catalog) for _ in range(len(FIRST_READING_IDS) + 1)]
                    return ClaimedRereads(
                        claims=[(claim.page_id, claim.is_reread) for claim in claims],
                        rereads=[
                            (page.id, page.status, page.reread)
                            for page in sorted(catalog.list_pages(DOCUMENT_ID), key=lambda page: page.id)
                            if page.id in FIRST_READING_IDS
                        ],
                        claim_once_none_waits=catalog.claim_next_page(),
                    )

            def test_should_claim_the_queued_page_first_whatever_the_moments_then_the_requests_by_moment_then_by_page(
                self, claimed_rereads: ClaimedRereads
            ) -> None:
                assert claimed_rereads.claims == [
                    (FRESH_SCAN_PAGE_ID, False),
                    (FIRST_TIED_REREAD_PAGE_ID, True),
                    (SECOND_TIED_REREAD_PAGE_ID, True),
                    (EARLIER_REREAD_PAGE_ID, True),
                ]

            def test_should_mark_each_claimed_request_as_being_read_and_leave_its_page_read(
                self, claimed_rereads: ClaimedRereads
            ) -> None:
                assert claimed_rereads.rereads == [
                    (FIRST_TIED_REREAD_PAGE_ID, "done", REREAD_BEING_READ),
                    (SECOND_TIED_REREAD_PAGE_ID, "done", REREAD_BEING_READ),
                    (EARLIER_REREAD_PAGE_ID, "done", REREAD_BEING_READ),
                ]

            def test_should_claim_none_once_no_request_waits(self, claimed_rereads: ClaimedRereads) -> None:
                assert claimed_rereads.claim_once_none_waits is None

        class TestWhenTheRequestsOfTwoBookReReadsAndOfAPageWaitFromTheSameInstant:
            @pytest.fixture
            def claimed_page_ids(self, tmp_path: Path) -> list[str]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID, uploaded_at=EARLIEST_UPLOAD_MOMENT)
                    catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
                    for page_id in (FIRST_TIED_REREAD_PAGE_ID, SECOND_TIED_REREAD_PAGE_ID, EARLIER_REREAD_PAGE_ID):
                        read_example_page(catalog, page_id, uploaded_at=EARLIER_UPLOAD_MOMENT)
                    for page_id, rank in RANKS_OF_TIED_REQUESTS.items():
                        database.execute("UPDATE pages SET rank = ? WHERE id = ?", (rank, page_id))
                    first_reread_id = launch_a_book_reread(catalog, started_at=FIRST_MOMENT)
                    second_reread_id = launch_a_book_reread(catalog, started_at=FIRST_MOMENT)
                    catalog.request_reread(NEW_PAGE_ID, FIRST_MOMENT, second_reread_id)
                    catalog.request_reread(FIRST_TIED_REREAD_PAGE_ID, FIRST_MOMENT, first_reread_id)
                    catalog.request_reread(SECOND_TIED_REREAD_PAGE_ID, FIRST_MOMENT, first_reread_id)
                    catalog.request_reread(EARLIER_REREAD_PAGE_ID, FIRST_MOMENT)
                    return [reread_the_next_page(catalog).page_id for _ in RANKS_OF_TIED_REQUESTS]

            def test_should_claim_the_page_s_own_first_then_each_book_s_in_launch_order_each_in_its_reading_order(
                self, claimed_page_ids: list[str]
            ) -> None:
                assert claimed_page_ids == [
                    EARLIER_REREAD_PAGE_ID,
                    SECOND_TIED_REREAD_PAGE_ID,
                    FIRST_TIED_REREAD_PAGE_ID,
                    NEW_PAGE_ID,
                ]

        class TestWhenTheRequestsOfAPausedBookReReadWaitBeforeAPageSOwn:
            @pytest.fixture
            def claims_around_a_pause(self, tmp_path: Path) -> ClaimsAroundAPause:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    read_example_page(catalog, FIRST_TIED_REREAD_PAGE_ID, uploaded_at=EARLIEST_UPLOAD_MOMENT)
                    read_example_page(catalog, EARLIER_REREAD_PAGE_ID, uploaded_at=EARLIER_UPLOAD_MOMENT)
                    document_reread_id = launch_a_book_reread(catalog, started_at=FIRST_MOMENT)
                    catalog.request_reread(FIRST_TIED_REREAD_PAGE_ID, FIRST_MOMENT, document_reread_id)
                    catalog.request_reread(EARLIER_REREAD_PAGE_ID, LATER_MOMENT)
                    catalog.pause_document_reread(document_reread_id, LATER_MOMENT)
                    page_id_claimed_while_paused = reread_the_next_page(catalog).page_id
                    claim_once_only_the_paused_requests_wait = catalog.claim_next_page()
                    catalog.resume_document_reread(document_reread_id)
                    return ClaimsAroundAPause(
                        page_id_claimed_while_paused=page_id_claimed_while_paused,
                        claim_once_only_the_paused_requests_wait=claim_once_only_the_paused_requests_wait,
                        page_id_claimed_once_resumed=reread_the_next_page(catalog).page_id,
                    )

            def test_should_claim_the_page_s_own_request_though_the_book_s_was_made_first(
                self, claims_around_a_pause: ClaimsAroundAPause
            ) -> None:
                assert claims_around_a_pause.page_id_claimed_while_paused == EARLIER_REREAD_PAGE_ID

            def test_should_claim_none_while_only_the_requests_of_the_paused_re_read_wait(
                self, claims_around_a_pause: ClaimsAroundAPause
            ) -> None:
                assert claims_around_a_pause.claim_once_only_the_paused_requests_wait is None

            def test_should_claim_the_book_s_requests_again_once_its_re_read_is_resumed(
                self, claims_around_a_pause: ClaimsAroundAPause
            ) -> None:
                assert claims_around_a_pause.page_id_claimed_once_resumed == FIRST_TIED_REREAD_PAGE_ID

        class TestWhenOnlyTheRequestsOfACanceledBookReReadWait:
            @pytest.fixture
            def claim(self, tmp_path: Path) -> PageClaim | None:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    read_example_page(catalog, FIRST_TIED_REREAD_PAGE_ID, uploaded_at=EARLIEST_UPLOAD_MOMENT)
                    document_reread_id = launch_a_book_reread(catalog, started_at=FIRST_MOMENT)
                    catalog.request_reread(FIRST_TIED_REREAD_PAGE_ID, FIRST_MOMENT, document_reread_id)
                    catalog.cancel_document_reread(document_reread_id, LATER_MOMENT)
                    return catalog.claim_next_page()

            def test_should_claim_none_so_that_a_canceled_re_read_reads_no_page_again(
                self, claim: PageClaim | None
            ) -> None:
                assert claim is None

        class TestWhenAReReadWaitsOnAPageThatIsNotRead:
            @pytest.fixture
            def claim(self, tmp_path: Path) -> PageClaim | None:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    read_example_page(catalog, EARLIER_REREAD_PAGE_ID, uploaded_at=EARLIER_UPLOAD_MOMENT)
                    catalog.request_reread(EARLIER_REREAD_PAGE_ID, FIRST_MOMENT)
                    database.execute("UPDATE pages SET status = 'error' WHERE id = ?", (EARLIER_REREAD_PAGE_ID,))
                    return catalog.claim_next_page()

            def test_should_claim_none_so_that_the_ocr_loop_never_holds_a_claim_it_cannot_complete(
                self, claim: PageClaim | None
            ) -> None:
                assert claim is None

    class TestTheRequestRereadMethod:
        class TestWhenThePageHasNoRequest:
            @pytest.fixture
            def page(self, tmp_path: Path) -> PageRecord | None:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    read_example_page(catalog, EARLIER_REREAD_PAGE_ID, uploaded_at=EARLIER_UPLOAD_MOMENT)
                    catalog.request_reread(EARLIER_REREAD_PAGE_ID, FIRST_MOMENT)
                    return catalog.get_page(EARLIER_REREAD_PAGE_ID)

            def test_should_make_its_request_wait_and_leave_the_page_read(self, page: PageRecord | None) -> None:
                assert page is not None
                assert (page.status, page.reread) == ("done", WAITING_REREAD)

        class TestWhenItsRequestFailed:
            @pytest.fixture
            def requested_reread(self, tmp_path: Path) -> RequestedReread:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    read_example_page(catalog, EARLIER_REREAD_PAGE_ID, uploaded_at=EARLIER_UPLOAD_MOMENT)
                    catalog.request_reread(EARLIER_REREAD_PAGE_ID, FIRST_MOMENT)
                    catalog.end_reread_attempt(reread_the_next_page(catalog), FAILED_REREAD)
                    catalog.request_reread(EARLIER_REREAD_PAGE_ID, LATER_MOMENT)
                    page = catalog.get_page(EARLIER_REREAD_PAGE_ID)
                    return RequestedReread(page, reread_the_next_page(catalog).attempts)

            def test_should_make_it_wait_again_without_its_error(self, requested_reread: RequestedReread) -> None:
                page = requested_reread.page
                assert page is not None
                assert page.reread == WAITING_REREAD

            def test_should_clear_its_attempts(self, requested_reread: RequestedReread) -> None:
                assert requested_reread.attempts_when_claimed == 0

        class TestWhenAPageOfTheReReadIsAskedToBeReadAgainAlone:
            @pytest.fixture
            def request_rows(self, tmp_path: Path) -> list[tuple[object, ...]]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    read_example_page(catalog, EARLIER_REREAD_PAGE_ID, uploaded_at=EARLIER_UPLOAD_MOMENT)
                    document_reread_id = launch_a_book_reread(catalog, started_at=FIRST_MOMENT)
                    catalog.request_reread(EARLIER_REREAD_PAGE_ID, FIRST_MOMENT, document_reread_id)
                    catalog.end_reread_attempt(reread_the_next_page(catalog), FAILED_REREAD)
                    catalog.request_reread(EARLIER_REREAD_PAGE_ID, LATER_MOMENT)
                    return read_request_rows(database)

            def test_should_make_it_the_page_s_own_so_that_trying_one_page_again_revives_no_book_re_read(
                self, request_rows: list[tuple[object, ...]]
            ) -> None:
                assert request_rows == [(EARLIER_REREAD_PAGE_ID, "waiting", 0, None, LATER_MOMENT.timestamp(), None)]

    class TestTheUnlinkRereadRequestMethod:
        class TestWhenTheRequestOfABookReReadWaits:
            @pytest.fixture
            def request_rows(self, tmp_path: Path) -> list[tuple[object, ...]]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    read_example_page(catalog, EARLIER_REREAD_PAGE_ID, uploaded_at=EARLIER_UPLOAD_MOMENT)
                    document_reread_id = launch_a_book_reread(catalog, started_at=FIRST_MOMENT)
                    catalog.request_reread(EARLIER_REREAD_PAGE_ID, FIRST_MOMENT, document_reread_id)
                    catalog.unlink_reread_request(EARLIER_REREAD_PAGE_ID)
                    return read_request_rows(database)

            def test_should_make_it_the_page_s_own_with_its_state_and_its_place_in_the_line_as_they_were(
                self, request_rows: list[tuple[object, ...]]
            ) -> None:
                assert request_rows == [(EARLIER_REREAD_PAGE_ID, "waiting", 0, None, FIRST_MOMENT.timestamp(), None)]

    class TestTheEndRereadAttemptMethod:
        class TestWhenItsReReadFails:
            @pytest.fixture
            def ended_reread(self, tmp_path: Path) -> EndedReread:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    read_example_page(catalog, EARLIER_REREAD_PAGE_ID, uploaded_at=EARLIER_UPLOAD_MOMENT)
                    catalog.request_reread(EARLIER_REREAD_PAGE_ID, FIRST_MOMENT)
                    is_changed = catalog.end_reread_attempt(reread_the_next_page(catalog), FAILED_REREAD)
                    return EndedReread(is_changed, catalog.get_page(EARLIER_REREAD_PAGE_ID), catalog.claim_next_page())

            def test_should_record_the_failure_on_the_request(self, ended_reread: EndedReread) -> None:
                page = ended_reread.page
                assert page is not None
                assert page.reread == RereadRequest(RereadState.FAILED, FAILURE_MESSAGE)

            def test_should_leave_the_page_read_with_its_own_error_and_attempts_and_its_current_reading(
                self, ended_reread: EndedReread
            ) -> None:
                page = ended_reread.page
                assert page is not None
                assert (page.status, page.error, page.attempts, page.reading_id) == (
                    "done",
                    None,
                    0,
                    FIRST_READING_IDS[EARLIER_REREAD_PAGE_ID],
                )

            def test_should_say_that_it_did(self, ended_reread: EndedReread) -> None:
                assert ended_reread.is_changed is True

            def test_should_leave_nothing_to_claim_until_it_is_requested_again(self, ended_reread: EndedReread) -> None:
                assert ended_reread.next_claim is None

        class TestWhenItsReReadIsTriedAgain:
            @pytest.fixture
            def ended_reread(self, tmp_path: Path) -> EndedReread:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    read_example_page(catalog, EARLIER_REREAD_PAGE_ID, uploaded_at=EARLIEST_UPLOAD_MOMENT)
                    read_example_page(catalog, FIRST_TIED_REREAD_PAGE_ID, uploaded_at=EARLIER_UPLOAD_MOMENT)
                    catalog.request_reread(EARLIER_REREAD_PAGE_ID, FIRST_MOMENT)
                    catalog.request_reread(FIRST_TIED_REREAD_PAGE_ID, LATER_MOMENT)
                    is_changed = catalog.end_reread_attempt(reread_the_next_page(catalog), RETRIED_REREAD)
                    return EndedReread(is_changed, catalog.get_page(EARLIER_REREAD_PAGE_ID), catalog.claim_next_page())

            def test_should_keep_its_place_in_the_line(self, ended_reread: EndedReread) -> None:
                next_claim = ended_reread.next_claim
                assert next_claim is not None
                assert next_claim.page_id == EARLIER_REREAD_PAGE_ID

            def test_should_count_its_attempt_on_the_request(self, ended_reread: EndedReread) -> None:
                next_claim = ended_reread.next_claim
                assert next_claim is not None
                assert next_claim.attempts == RETRIED_REREAD.attempt_count

    class TestTheCompleteRereadMethod:
        class TestWhenItsClaimIsCurrent:
            @pytest.fixture
            def completed_reread(self, tmp_path: Path) -> CompletedReread:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID)
                    catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
                    catalog.request_reread(NEW_PAGE_ID, FIRST_MOMENT)
                    is_changed = catalog.complete_reread(
                        reread_the_next_page(catalog), replace(LATER_READING, id=REREAD_READING_ID)
                    )
                    return CompletedReread(
                        is_changed=is_changed,
                        page=catalog.get_page(NEW_PAGE_ID),
                        first_reading=catalog.get_reading(READING_ID),
                        reread_reading=catalog.get_reading(REREAD_READING_ID),
                    )

            def test_should_make_the_new_reading_the_current_one_with_its_numbers_and_summary(
                self, completed_reread: CompletedReread
            ) -> None:
                page = completed_reread.page
                assert page is not None
                assert (page.reading_id, page.detected_numbers, page.ocr) == (
                    REREAD_READING_ID,
                    LATER_NUMBERS,
                    LATER_READING.summary,
                )

            def test_should_record_the_new_reading_of_the_page(self, completed_reread: CompletedReread) -> None:
                reread_reading = completed_reread.reread_reading
                assert reread_reading is not None
                assert reread_reading.page_id == NEW_PAGE_ID

            def test_should_keep_the_record_of_the_reading_it_replaces(self, completed_reread: CompletedReread) -> None:
                first_reading = completed_reread.first_reading
                assert first_reading is not None
                assert first_reading.id == READING_ID

            def test_should_delete_its_request(self, completed_reread: CompletedReread) -> None:
                page = completed_reread.page
                assert page is not None
                assert page.reread is None

            def test_should_leave_the_page_read_without_error_or_attempts(
                self, completed_reread: CompletedReread
            ) -> None:
                page = completed_reread.page
                assert page is not None
                assert (page.status, page.error, page.attempts, page.generation) == ("done", None, 0, FIRST_GENERATION)

            def test_should_say_that_it_did(self, completed_reread: CompletedReread) -> None:
                assert completed_reread.is_changed is True

    class TestTheChooseReadingMethod:
        class TestWhenTheOwnerChoosesTheEarlierReadingOfAPageWhoseReReadWaits:
            @pytest.fixture
            def chosen_reading(self, tmp_path: Path) -> ChosenReading:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID)
                    catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
                    catalog.request_reread(NEW_PAGE_ID, FIRST_MOMENT)
                    catalog.complete_reread(reread_the_next_page(catalog), LATER_READING)
                    catalog.request_reread(NEW_PAGE_ID, LATER_MOMENT)
                    page_before = catalog.get_page(NEW_PAGE_ID)
                    earlier_reading = catalog.get_reading(READING_ID)
                    if earlier_reading is None:
                        raise LookupError(f"no reading {READING_ID}")
                    catalog.choose_reading(NEW_PAGE_ID, earlier_reading, LATEST_MOMENT)
                    return ChosenReading(page_before=page_before, page=catalog.get_page(NEW_PAGE_ID))

            def test_should_read_the_page_as_not_kept_before_its_owner_chose_a_reading(
                self, chosen_reading: ChosenReading
            ) -> None:
                page_before = chosen_reading.page_before
                assert page_before is not None
                assert page_before.kept is None

            def test_should_make_the_chosen_reading_the_current_one_with_its_numbers_and_summary(
                self, chosen_reading: ChosenReading
            ) -> None:
                page = chosen_reading.page
                assert page is not None
                assert (page.reading_id, page.detected_numbers, page.ocr) == (READING_ID, DETECTED_NUMBERS, OCR_SUMMARY)

            def test_should_keep_the_page_on_it_under_the_moment_given_with_the_identity_of_its_engine(
                self, chosen_reading: ChosenReading
            ) -> None:
                page = chosen_reading.page
                assert page is not None
                assert page.kept == KeptState(kept_at=LATEST_MOMENT_TEXT, reading_id=READING_ID, engine=ENGINE_IDENTITY)

            def test_should_delete_its_re_read_request_so_that_no_re_read_undoes_the_choice(
                self, chosen_reading: ChosenReading
            ) -> None:
                page = chosen_reading.page
                assert page is not None
                assert page.reread is None

            def test_should_leave_the_page_read_without_error_or_attempts_under_its_generation(
                self, chosen_reading: ChosenReading
            ) -> None:
                page = chosen_reading.page
                assert page is not None
                assert (page.status, page.error, page.attempts, page.generation) == ("done", None, 0, FIRST_GENERATION)

    class TestTheEndKeptStateMethod:
        class TestWhenThePageIsKeptOnTheReadingItsOwnerChose:
            @pytest.fixture
            def page(self, tmp_path: Path) -> PageRecord | None:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID)
                    catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
                    catalog.request_reread(NEW_PAGE_ID, FIRST_MOMENT)
                    catalog.complete_reread(reread_the_next_page(catalog), LATER_READING)
                    earlier_reading = catalog.get_reading(READING_ID)
                    if earlier_reading is None:
                        raise LookupError(f"no reading {READING_ID}")
                    catalog.choose_reading(NEW_PAGE_ID, earlier_reading, LATEST_MOMENT)
                    catalog.end_kept_state(NEW_PAGE_ID)
                    return catalog.get_page(NEW_PAGE_ID)

            def test_should_read_the_page_as_not_kept(self, page: PageRecord | None) -> None:
                assert page is not None
                assert page.kept is None

            def test_should_leave_the_chosen_reading_current_with_its_numbers_and_summary(
                self, page: PageRecord | None
            ) -> None:
                assert page is not None
                assert (page.reading_id, page.detected_numbers, page.ocr) == (READING_ID, DETECTED_NUMBERS, OCR_SUMMARY)

    class TestTheRecordScanMethod:
        class TestWhenAPageOfAnOlderLibraryHasNoRecordOfItsScan:
            @pytest.fixture
            def scan_records(self, tmp_path: Path) -> list[ScanRecord | None]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    insert_document(database, DOCUMENT_ID, updated_timestamp_seconds=MOMENT_TIMESTAMP_SECONDS)
                    for rank, page_id in enumerate((FIRST_TIED_PAGE_ID, SECOND_TIED_PAGE_ID)):
                        insert_page(
                            database,
                            DOCUMENT_ID,
                            page_id,
                            status="done",
                            rank=rank,
                            captured_timestamp_seconds=MOMENT_TIMESTAMP_SECONDS,
                        )
                    catalog = SqliteCatalog(database)
                    catalog.record_scan(FIRST_TIED_PAGE_ID, SCAN_RECORD)
                    return [page.scan_record for page in catalog.list_pages(DOCUMENT_ID)]

            def test_should_give_the_page_the_record_and_leave_the_other_pages_without_one(
                self, scan_records: list[ScanRecord | None]
            ) -> None:
                assert scan_records == [SCAN_RECORD, None]

    class TestTheAdoptReadingMethod:
        class TestWhenAPageOfAnOlderLibraryIsQueuedAgainWithTheOutputOfAnEarlierReading:
            @pytest.fixture
            def adopted_page(self, tmp_path: Path) -> tuple[PageRecord | None, ReadingRecord | None]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    insert_document(database, DOCUMENT_ID, updated_timestamp_seconds=MOMENT_TIMESTAMP_SECONDS)
                    insert_page(
                        database,
                        DOCUMENT_ID,
                        NEW_PAGE_ID,
                        status="queued",
                        rank=0,
                        captured_timestamp_seconds=MOMENT_TIMESTAMP_SECONDS,
                    )
                    catalog = SqliteCatalog(database)
                    catalog.adopt_reading(NEW_PAGE_ID, replace(NEW_READING, rotation=None, settings=None, summary=None))
                    return catalog.get_page(NEW_PAGE_ID), catalog.get_reading(NEW_READING.id)

            def test_should_make_the_reading_the_current_one_of_the_page_and_leave_the_page_queued_without_a_summary(
                self, adopted_page: tuple[PageRecord | None, ReadingRecord | None]
            ) -> None:
                page, _ = adopted_page
                assert page is not None
                assert (page.reading_id, page.status, page.ocr, page.detected_numbers) == (
                    NEW_READING.id,
                    "queued",
                    None,
                    (),
                )

            def test_should_record_the_reading_with_its_files_and_without_the_rotation_settings_and_summary_it_lacks(
                self, adopted_page: tuple[PageRecord | None, ReadingRecord | None]
            ) -> None:
                _, reading = adopted_page
                assert reading is not None
                assert (
                    reading.page_id,
                    reading.engine,
                    reading.rotation,
                    reading.settings,
                    reading.summary,
                    set(reading.files),
                ) == (NEW_PAGE_ID, NEW_READING.engine, None, None, None, set(NEW_READING.files))

    class TestTheRequeuePageMethod:
        class TestWhenItsReadingFailed:
            @pytest.fixture
            def pages(self, tmp_path: Path) -> list[PageRecord]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID)
                    catalog.end_attempt(claim_the_next_page(catalog), FAILED_OUTCOME)
                    catalog.requeue_page(NEW_PAGE_ID)
                    return catalog.list_pages(DOCUMENT_ID)

            def test_should_queue_it_again_with_its_error_and_attempts_cleared_under_a_new_generation(
                self, pages: list[PageRecord]
            ) -> None:
                assert [(page.status, page.error, page.attempts, page.generation) for page in pages] == [
                    ("queued", None, 0, SECOND_GENERATION)
                ]

        class TestWhenThePageHasAReReadRequest:
            @pytest.fixture
            def page(self, tmp_path: Path) -> PageRecord | None:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    read_example_page(catalog, EARLIER_REREAD_PAGE_ID, uploaded_at=EARLIER_UPLOAD_MOMENT)
                    catalog.request_reread(EARLIER_REREAD_PAGE_ID, FIRST_MOMENT)
                    catalog.requeue_page(EARLIER_REREAD_PAGE_ID)
                    return catalog.get_page(EARLIER_REREAD_PAGE_ID)

            def test_should_delete_the_request_since_the_page_is_read_anyway(self, page: PageRecord | None) -> None:
                assert page is not None
                assert (page.status, page.reread) == ("queued", None)

        class TestWhenThePageHasAReading:
            @pytest.fixture
            def pages(self, tmp_path: Path) -> list[PageRecord]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID)
                    catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
                    catalog.requeue_page(NEW_PAGE_ID)
                    return catalog.list_pages(DOCUMENT_ID)

            def test_should_keep_its_current_reading_until_a_new_one_is_recorded(self, pages: list[PageRecord]) -> None:
                assert [(page.status, page.reading_id) for page in pages] == [("queued", READING_ID)]

    class TestTheEndAttemptMethod:
        class TestWhenItsClaimIsCurrent:
            @pytest.fixture
            def changed_page(self, tmp_path: Path) -> ChangedPage:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID)
                    is_changed = catalog.end_attempt(claim_the_next_page(catalog), FAILED_OUTCOME)
                    return ChangedPage(is_changed, catalog.list_pages(DOCUMENT_ID), catalog.get_reading(READING_ID))

            def test_should_record_its_outcome(self, changed_page: ChangedPage) -> None:
                assert [(page.status, page.attempts, page.error) for page in changed_page.pages] == [
                    ("error", FAILED_OUTCOME.attempt_count, FAILURE_MESSAGE)
                ]

            def test_should_say_that_it_did(self, changed_page: ChangedPage) -> None:
                assert changed_page.is_changed is True

    class TestTheCompletePageMethod:
        class TestWhenItsClaimIsCurrent:
            @pytest.fixture
            def changed_page(self, tmp_path: Path) -> ChangedPage:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID)
                    catalog.end_attempt(claim_the_next_page(catalog), RETRIED_OUTCOME)
                    is_changed = catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
                    return ChangedPage(is_changed, catalog.list_pages(DOCUMENT_ID), catalog.get_reading(READING_ID))

            def test_should_mark_the_page_read_with_its_numbers_and_ocr_summary_and_no_attempts(
                self, changed_page: ChangedPage
            ) -> None:
                assert [
                    (page.status, page.attempts, page.detected_numbers, page.ocr) for page in changed_page.pages
                ] == [("done", 0, DETECTED_NUMBERS, OCR_SUMMARY)]

            def test_should_say_that_it_did(self, changed_page: ChangedPage) -> None:
                assert changed_page.is_changed is True

            def test_should_record_its_reading_with_its_engine_rotation_settings_numbers_summary_and_files(
                self, changed_page: ChangedPage
            ) -> None:
                assert changed_page.reading == ReadingRecord(
                    id=READING_ID,
                    page_id=NEW_PAGE_ID,
                    engine=ENGINE_IDENTITY,
                    rotation=QUARTER_TURN_DEGREES,
                    settings=READING_SETTINGS,
                    detected_numbers=DETECTED_NUMBERS,
                    summary=OCR_SUMMARY,
                    created_at=READING_MOMENT_TEXT,
                    files=READING_FILES,
                )

            def test_should_make_that_reading_the_current_one_of_the_page(self, changed_page: ChangedPage) -> None:
                assert [page.reading_id for page in changed_page.pages] == [READING_ID]

            def test_should_give_the_page_the_identity_that_the_engine_of_that_reading_declared(
                self, changed_page: ChangedPage
            ) -> None:
                assert [page.reading_engine for page in changed_page.pages] == [ENGINE_IDENTITY]

            class TestWhenThePageIsReadAgain:
                @pytest.fixture
                def page_read_twice(self, tmp_path: Path, changed_page: ChangedPage) -> PageReadTwice:
                    with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                        catalog = SqliteCatalog(database)
                        catalog.requeue_page(NEW_PAGE_ID)
                        catalog.complete_page(claim_the_next_page(catalog), LATER_READING)
                        return PageReadTwice(
                            pages=catalog.list_pages(DOCUMENT_ID),
                            page_read_alone=catalog.get_page(NEW_PAGE_ID),
                            first_reading=catalog.get_reading(READING_ID),
                            later_reading=catalog.get_reading(LATER_READING_ID),
                        )

                def test_should_make_the_later_reading_the_current_one_with_its_numbers_and_summary(
                    self, page_read_twice: PageReadTwice
                ) -> None:
                    assert [(page.reading_id, page.detected_numbers, page.ocr) for page in page_read_twice.pages] == [
                        (LATER_READING_ID, LATER_NUMBERS, LATER_READING.summary)
                    ]

                def test_should_keep_the_record_of_the_first_reading_as_it_was(
                    self, page_read_twice: PageReadTwice, changed_page: ChangedPage
                ) -> None:
                    assert page_read_twice.first_reading == changed_page.reading

                def test_should_record_no_identity_for_a_reading_whose_result_declares_none(
                    self, page_read_twice: PageReadTwice
                ) -> None:
                    later_reading = page_read_twice.later_reading
                    assert later_reading is not None
                    assert later_reading.engine == EngineIdentity(None, None, None)

                def test_should_give_the_page_the_later_reading_s_identity_that_names_nothing_rather_than_none(
                    self, page_read_twice: PageReadTwice
                ) -> None:
                    assert [page.reading_engine for page in page_read_twice.pages] == [EngineIdentity(None, None, None)]

                def test_should_give_it_the_same_identity_when_it_reads_the_page_alone(
                    self, page_read_twice: PageReadTwice
                ) -> None:
                    page_read_alone = page_read_twice.page_read_alone
                    assert page_read_alone is not None
                    assert page_read_alone.reading_engine == EngineIdentity(None, None, None)

    class TestTheGetReadingMethod:
        class TestWhenNoReadingHasTheId:
            @pytest.fixture
            def reading(self, tmp_path: Path) -> ReadingRecord | None:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    return SqliteCatalog(database).get_reading(UNKNOWN_READING_ID)

            def test_should_return_none(self, reading: ReadingRecord | None) -> None:
                assert reading is None

    class TestTheListReadingIdsMethod:
        class TestWhenAPageWasReadTwiceAndAnotherOnce:
            @pytest.fixture
            def reading_ids(self, tmp_path: Path) -> list[str]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID, uploaded_at=EARLIER_UPLOAD_MOMENT)
                    catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
                    catalog.requeue_page(NEW_PAGE_ID)
                    catalog.complete_page(claim_the_next_page(catalog), LATER_READING)
                    add_example_page(catalog, KEPT_PAGE_ID, uploaded_at=LATER_UPLOAD_MOMENT)
                    catalog.complete_page(claim_the_next_page(catalog), replace(NEW_READING, id=OTHER_PAGE_READING_ID))
                    return catalog.list_reading_ids(NEW_PAGE_ID)

            def test_should_list_the_current_reading_of_the_page_and_its_earlier_one_and_none_of_the_other_page(
                self, reading_ids: list[str]
            ) -> None:
                assert sorted(reading_ids) == [READING_ID, LATER_READING_ID]

    class TestTheListPageReadingsMethod:
        class TestWhenAPageImportedAReadingThenWasReadAgainAndAnotherPageWasRead:
            @pytest.fixture
            def page_readings(self, tmp_path: Path) -> ListedPageReadings:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    import_a_reading_then_read_its_page_again_and_read_another_page(database)
                    catalog = SqliteCatalog(database)
                    return ListedPageReadings(
                        listed=catalog.list_page_readings(NEW_PAGE_ID),
                        read_alone=[catalog.get_reading(UNKNOWN_READING_ID), catalog.get_reading(LATER_READING_ID)],
                    )

            def test_should_list_the_readings_of_the_page_oldest_first_whatever_their_ids_and_none_of_the_other_page(
                self, page_readings: ListedPageReadings
            ) -> None:
                assert [listed.reading.id for listed in page_readings.listed] == [UNKNOWN_READING_ID, LATER_READING_ID]

            def test_should_say_that_the_reading_its_journal_brought_in_by_adoption_was_imported_and_no_other(
                self, page_readings: ListedPageReadings
            ) -> None:
                assert [listed.is_imported for listed in page_readings.listed] == [True, False]

            def test_should_give_each_reading_as_it_reads_alone_with_its_own_files(
                self, page_readings: ListedPageReadings
            ) -> None:
                assert [listed.reading for listed in page_readings.listed] == page_readings.read_alone

        class TestWhenThePageDoesNotExist:
            @pytest.fixture
            def page_readings(self, tmp_path: Path) -> list[ListedReading]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    return SqliteCatalog(database).list_page_readings(UNREAD_PAGE_ID)

            def test_should_list_none(self, page_readings: list[ListedReading]) -> None:
                assert page_readings == []

    class TestTheGetPageReadingMethod:
        class TestWhenAPageImportedAReadingThenWasReadAgainAndAnotherPageWasRead:
            @pytest.fixture
            def page_readings(self, tmp_path: Path) -> GottenPageReadings:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    import_a_reading_then_read_its_page_again_and_read_another_page(database)
                    catalog = SqliteCatalog(database)
                    return GottenPageReadings(
                        gotten=[
                            catalog.get_page_reading(NEW_PAGE_ID, UNKNOWN_READING_ID),
                            catalog.get_page_reading(NEW_PAGE_ID, LATER_READING_ID),
                        ],
                        listed=catalog.list_page_readings(NEW_PAGE_ID),
                        of_another_page=catalog.get_page_reading(NEW_PAGE_ID, OTHER_PAGE_READING_ID),
                    )

            def test_should_say_that_the_reading_its_journal_brought_in_by_adoption_was_imported_and_no_other(
                self, page_readings: GottenPageReadings
            ) -> None:
                imported_flags = [None if gotten is None else gotten.is_imported for gotten in page_readings.gotten]
                assert imported_flags == [True, False]

            def test_should_give_each_reading_of_the_page_as_its_list_gives_it_with_its_own_files(
                self, page_readings: GottenPageReadings
            ) -> None:
                assert page_readings.gotten == page_readings.listed

            def test_should_give_none_for_a_reading_of_another_page_so_that_no_page_shows_another_s(
                self, page_readings: GottenPageReadings
            ) -> None:
                assert page_readings.of_another_page is None

    class TestTheListCurrentReadingsMethod:
        class TestWhenOneOfItsPagesWasReadTwiceAnotherOnceAndAThirdNotYet:
            @pytest.fixture
            def current_readings(self, tmp_path: Path) -> CurrentReadings:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID, uploaded_at=EARLIEST_UPLOAD_MOMENT)
                    catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
                    catalog.requeue_page(NEW_PAGE_ID)
                    catalog.complete_page(claim_the_next_page(catalog), LATER_READING)
                    add_example_page(catalog, KEPT_PAGE_ID, uploaded_at=EARLIER_UPLOAD_MOMENT)
                    catalog.complete_page(claim_the_next_page(catalog), replace(NEW_READING, id=OTHER_PAGE_READING_ID))
                    add_example_document(catalog, OTHER_DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(
                        catalog, OTHER_DOCUMENT_PAGE_ID, document_id=OTHER_DOCUMENT_ID, uploaded_at=LATER_UPLOAD_MOMENT
                    )
                    catalog.complete_page(
                        claim_the_next_page(catalog), replace(NEW_READING, id=OTHER_DOCUMENT_READING_ID)
                    )
                    add_example_page(catalog, UNREAD_PAGE_ID, uploaded_at=LATEST_UPLOAD_MOMENT)
                    return CurrentReadings(
                        listed=catalog.list_current_readings(DOCUMENT_ID),
                        read_alone=[catalog.get_reading(LATER_READING_ID), catalog.get_reading(OTHER_PAGE_READING_ID)],
                    )

            def test_should_list_the_current_reading_of_each_page_that_has_one_and_none_of_another_document(
                self, current_readings: CurrentReadings
            ) -> None:
                assert sorted((reading.page_id, reading.id) for reading in current_readings.listed) == [
                    (NEW_PAGE_ID, LATER_READING_ID),
                    (KEPT_PAGE_ID, OTHER_PAGE_READING_ID),
                ]

            def test_should_give_each_reading_as_it_reads_alone_with_its_own_files(
                self, current_readings: CurrentReadings
            ) -> None:
                listed_by_id = sorted(current_readings.listed, key=lambda reading: reading.id)
                assert ([len(reading.files) for reading in listed_by_id], listed_by_id) == (
                    [len(LATER_READING.files), len(NEW_READING.files)],
                    current_readings.read_alone,
                )

    class TestTheListRereadDurationsMethod:
        class TestWhenPagesOfItsBookAndOfAnotherWereReadBeforeAndSinceItsLaunchByItsEngineAndAnother:
            @pytest.fixture
            def reread_durations(self, tmp_path: Path) -> list[float | None]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID, uploaded_at=EARLIEST_UPLOAD_MOMENT)
                    catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
                    add_example_page(catalog, KEPT_PAGE_ID, uploaded_at=EARLIER_UPLOAD_MOMENT)
                    add_example_page(catalog, UNREAD_PAGE_ID, uploaded_at=LATER_UPLOAD_MOMENT)
                    document_reread_id = launch_a_book_reread(catalog, started_at=LATER_MOMENT)
                    catalog.complete_page(
                        claim_the_next_page(catalog), replace(LATER_READING, id=OTHER_PAGE_READING_ID)
                    )
                    catalog.complete_page(
                        claim_the_next_page(catalog),
                        replace(NEW_READING, id=UNKNOWN_READING_ID, summary=None, created_at=LATEST_MOMENT),
                    )
                    catalog.request_reread(NEW_PAGE_ID, LATER_MOMENT, document_reread_id)
                    catalog.complete_reread(
                        reread_the_next_page(catalog),
                        replace(NEW_READING, id=REREAD_READING_ID, created_at=LATEST_MOMENT),
                    )
                    add_example_document(catalog, OTHER_DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(
                        catalog, OTHER_DOCUMENT_PAGE_ID, document_id=OTHER_DOCUMENT_ID, uploaded_at=LATEST_UPLOAD_MOMENT
                    )
                    catalog.complete_page(
                        claim_the_next_page(catalog),
                        replace(NEW_READING, id=OTHER_DOCUMENT_READING_ID, created_at=LATEST_MOMENT),
                    )
                    return catalog.list_reread_durations(document_reread_id)

            def test_should_give_the_duration_of_each_reading_its_engine_made_of_its_book_since_its_launch(
                self, reread_durations: list[float | None]
            ) -> None:
                assert Counter(reread_durations) == Counter([OCR_SUMMARY["duration_s"], None])

    class TestTheListReadingCostsMethod:
        class TestWhenEnginesOfIdentitiesThatDifferInOnePartReadPagesOfTwoDocuments:
            @pytest.fixture
            def reading_costs(self, tmp_path: Path) -> ReadingCosts:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID, uploaded_at=EARLIEST_UPLOAD_MOMENT)
                    catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
                    catalog.requeue_page(NEW_PAGE_ID)
                    catalog.complete_page(claim_the_next_page(catalog), LATER_READING_WITH_A_FILE)
                    add_example_page(catalog, KEPT_PAGE_ID, uploaded_at=EARLIER_UPLOAD_MOMENT)
                    catalog.complete_page(
                        claim_the_next_page(catalog), replace(NEW_READING, id=OTHER_PAGE_READING_ID, summary=None)
                    )
                    add_example_document(catalog, OTHER_DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(
                        catalog, OTHER_DOCUMENT_PAGE_ID, document_id=OTHER_DOCUMENT_ID, uploaded_at=LATER_UPLOAD_MOMENT
                    )
                    catalog.complete_page(
                        claim_the_next_page(catalog),
                        replace(NEW_READING, id=OTHER_DOCUMENT_READING_ID, engine=ENGINE_WITH_ONE_PART_UNKNOWN),
                    )
                    return ReadingCosts(
                        of_the_engine=catalog.list_reading_costs(ENGINE_IDENTITY),
                        of_the_engine_that_names_nothing=catalog.list_reading_costs(LATER_READING.engine),
                    )

            def test_should_give_each_reading_of_the_engine_current_or_not_with_its_duration_and_its_files_total_size(
                self, reading_costs: ReadingCosts
            ) -> None:
                size_bytes = sum(file.size_bytes for file in READING_FILES)
                assert Counter(reading_costs.of_the_engine) == Counter(
                    [
                        ReadingCost(duration_seconds=OCR_SUMMARY["duration_s"], size_bytes=size_bytes),
                        ReadingCost(duration_seconds=None, size_bytes=size_bytes),
                    ]
                )

            def test_should_match_an_unknown_part_of_an_identity_only_with_an_unknown_one(
                self, reading_costs: ReadingCosts
            ) -> None:
                assert reading_costs.of_the_engine_that_names_nothing == [
                    ReadingCost(duration_seconds=OCR_SUMMARY["duration_s"], size_bytes=READING_FILES[0].size_bytes)
                ]

    class TestTheSumCurrentReadingSizesMethod:
        class TestWhenOneOfItsPagesWasReadTwiceAnotherOnceAndAThirdNotYet:
            @pytest.fixture
            def current_reading_sizes(self, tmp_path: Path) -> Mapping[str, int]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID, uploaded_at=EARLIEST_UPLOAD_MOMENT)
                    catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
                    catalog.requeue_page(NEW_PAGE_ID)
                    catalog.complete_page(claim_the_next_page(catalog), LATER_READING_WITH_A_FILE)
                    add_example_page(catalog, KEPT_PAGE_ID, uploaded_at=EARLIER_UPLOAD_MOMENT)
                    catalog.complete_page(claim_the_next_page(catalog), replace(NEW_READING, id=OTHER_PAGE_READING_ID))
                    add_example_document(catalog, OTHER_DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(
                        catalog, OTHER_DOCUMENT_PAGE_ID, document_id=OTHER_DOCUMENT_ID, uploaded_at=LATER_UPLOAD_MOMENT
                    )
                    catalog.complete_page(
                        claim_the_next_page(catalog), replace(NEW_READING, id=OTHER_DOCUMENT_READING_ID)
                    )
                    add_example_page(catalog, UNREAD_PAGE_ID, uploaded_at=LATEST_UPLOAD_MOMENT)
                    return dict(catalog.sum_current_reading_sizes(DOCUMENT_ID))

            def test_should_give_the_total_size_of_each_page_s_current_reading_and_none_of_another_document(
                self, current_reading_sizes: Mapping[str, int]
            ) -> None:
                assert current_reading_sizes == {
                    NEW_PAGE_ID: READING_FILES[0].size_bytes,
                    KEPT_PAGE_ID: sum(file.size_bytes for file in READING_FILES),
                }

    class TestTheListReadingChangesMethod:
        class TestWhenAPageWasReadThenReadAgainWithAnotherPageReadBetween:
            @pytest.fixture
            def reading_changes(self, tmp_path: Path) -> list[ReadingChangeRecord]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    read_a_page_then_read_it_again_with_another_page_read_between(catalog)
                    return catalog.list_reading_changes(NEW_PAGE_ID)

            def test_should_list_the_lines_of_the_page_oldest_first_each_reading_with_its_engine(
                self, reading_changes: list[ReadingChangeRecord]
            ) -> None:
                first_reading = JournalReading(READING_ID, ENGINE_IDENTITY)
                assert reading_changes == [
                    ReadingChangeRecord(
                        page_id=NEW_PAGE_ID,
                        from_reading=None,
                        to_reading=first_reading,
                        cause=ReadingChangeCause.FIRST_READING,
                        changed_at=FIRST_MOMENT_TEXT,
                    ),
                    ReadingChangeRecord(
                        page_id=NEW_PAGE_ID,
                        from_reading=first_reading,
                        to_reading=JournalReading(LATER_READING_ID, LATER_READING.engine),
                        cause=ReadingChangeCause.REREAD,
                        changed_at=LATEST_MOMENT_TEXT,
                    ),
                ]

        class TestWhenThePageHasNoLine:
            @pytest.fixture
            def reading_changes(self, tmp_path: Path) -> list[ReadingChangeRecord]:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    read_a_page_then_read_it_again_with_another_page_read_between(catalog)
                    add_example_page(catalog, UNREAD_PAGE_ID, uploaded_at=LATEST_UPLOAD_MOMENT)
                    return catalog.list_reading_changes(UNREAD_PAGE_ID)

            def test_should_list_none(self, reading_changes: list[ReadingChangeRecord]) -> None:
                assert reading_changes == []

        class TestWhenALineHoldsACauseThatTheApiDoesNotKnow:
            UNKNOWN_CAUSE = "merge"

            @pytest.fixture
            def list_the_reading_changes(
                self, tmp_path: Path, request: pytest.FixtureRequest
            ) -> Callable[[], list[ReadingChangeRecord]]:
                database = Database(tmp_path / "scanmylib.db")
                request.addfinalizer(database.close)
                catalog = SqliteCatalog(database)
                read_a_page_then_read_it_again_with_another_page_read_between(catalog)
                database.execute(
                    "UPDATE reading_changes SET cause = ? WHERE page_id = ?", (self.UNKNOWN_CAUSE, NEW_PAGE_ID)
                )
                return lambda: catalog.list_reading_changes(NEW_PAGE_ID)

            def test_should_refuse_it_rather_than_give_a_line_without_its_cause(
                self, list_the_reading_changes: Callable[[], list[ReadingChangeRecord]]
            ) -> None:
                with pytest.raises(ValueError, match=f"'{self.UNKNOWN_CAUSE}' is not a valid ReadingChangeCause"):
                    list_the_reading_changes()

    class TestWhenAClaimIsNoLongerCurrent:
        @pytest.fixture(params=CHANGES_UNDER_A_CLAIM, ids=[change.description for change in CHANGES_UNDER_A_CLAIM])
        def change_under_a_claim(self, request: pytest.FixtureRequest) -> ChangeUnderAClaim:
            change: ChangeUnderAClaim = request.param
            return change

        class TestWhenItsPageWasQueuedAgainAndClaimedAnew:
            @pytest.fixture
            def changed_page(self, tmp_path: Path, change_under_a_claim: ChangeUnderAClaim) -> ChangedPage:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID)
                    stale_claim = claim_the_next_page(catalog)
                    catalog.requeue_page(NEW_PAGE_ID)
                    claim_the_next_page(catalog)
                    is_changed = change_under_a_claim.apply(catalog, stale_claim)
                    return ChangedPage(is_changed, catalog.list_pages(DOCUMENT_ID), catalog.get_reading(READING_ID))

            def test_should_say_that_it_changed_nothing(self, changed_page: ChangedPage) -> None:
                assert changed_page.is_changed is False

            def test_should_record_no_reading(self, changed_page: ChangedPage) -> None:
                assert changed_page.reading is None

            def test_should_leave_the_page_being_read_under_its_new_claim(self, changed_page: ChangedPage) -> None:
                assert [
                    (page.status, page.generation, page.attempts, page.error, page.detected_numbers)
                    for page in changed_page.pages
                ] == [("processing", SECOND_GENERATION, 0, None, ())]

        class TestWhenItsAttemptHasAlreadyEnded:
            @pytest.fixture
            def changed_page(self, tmp_path: Path, change_under_a_claim: ChangeUnderAClaim) -> ChangedPage:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID)
                    claim = claim_the_next_page(catalog)
                    catalog.end_attempt(claim, RETRIED_OUTCOME)
                    is_changed = change_under_a_claim.apply(catalog, claim)
                    return ChangedPage(is_changed, catalog.list_pages(DOCUMENT_ID), catalog.get_reading(READING_ID))

            def test_should_say_that_it_changed_nothing(self, changed_page: ChangedPage) -> None:
                assert changed_page.is_changed is False

            def test_should_record_no_reading(self, changed_page: ChangedPage) -> None:
                assert changed_page.reading is None

            def test_should_leave_the_page_queued_as_its_ended_attempt_left_it(self, changed_page: ChangedPage) -> None:
                assert [
                    (page.status, page.generation, page.attempts, page.error, page.detected_numbers)
                    for page in changed_page.pages
                ] == [("queued", FIRST_GENERATION, RETRIED_OUTCOME.attempt_count, None, ())]

    class TestWhenAReReadClaimIsNoLongerCurrent:
        @pytest.fixture(
            params=CHANGES_UNDER_A_REREAD_CLAIM, ids=[change.description for change in CHANGES_UNDER_A_REREAD_CLAIM]
        )
        def change_under_a_claim(self, request: pytest.FixtureRequest) -> ChangeUnderAClaim:
            change: ChangeUnderAClaim = request.param
            return change

        class TestWhenItsPageWasTurnedMeanwhile:
            @pytest.fixture
            def changed_page(self, tmp_path: Path, change_under_a_claim: ChangeUnderAClaim) -> ChangedPage:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID)
                    catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
                    catalog.request_reread(NEW_PAGE_ID, FIRST_MOMENT)
                    stale_claim = reread_the_next_page(catalog)
                    catalog.update_page(NEW_PAGE_ID, PageChanges(rotation=QUARTER_TURN_DEGREES))
                    catalog.requeue_page(NEW_PAGE_ID)
                    is_changed = change_under_a_claim.apply(catalog, stale_claim)
                    return ChangedPage(
                        is_changed, catalog.list_pages(DOCUMENT_ID), catalog.get_reading(REREAD_READING_ID)
                    )

            def test_should_say_that_it_changed_nothing(self, changed_page: ChangedPage) -> None:
                assert changed_page.is_changed is False

            def test_should_record_no_reading(self, changed_page: ChangedPage) -> None:
                assert changed_page.reading is None

            def test_should_leave_the_page_queued_under_its_new_generation_without_a_request_with_its_reading(
                self, changed_page: ChangedPage
            ) -> None:
                assert [
                    (page.status, page.generation, page.reread, page.reading_id) for page in changed_page.pages
                ] == [("queued", SECOND_GENERATION, None, READING_ID)]

        class TestWhenItsPageWasRemovedMeanwhile:
            @pytest.fixture
            def changed_page(self, tmp_path: Path, change_under_a_claim: ChangeUnderAClaim) -> ChangedPage:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID)
                    catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
                    catalog.request_reread(NEW_PAGE_ID, FIRST_MOMENT)
                    stale_claim = reread_the_next_page(catalog)
                    catalog.remove_page(NEW_PAGE_ID)
                    is_changed = change_under_a_claim.apply(catalog, stale_claim)
                    return ChangedPage(
                        is_changed, catalog.list_pages(DOCUMENT_ID), catalog.get_reading(REREAD_READING_ID)
                    )

            def test_should_say_that_it_changed_nothing(self, changed_page: ChangedPage) -> None:
                assert changed_page.is_changed is False

            def test_should_record_no_reading(self, changed_page: ChangedPage) -> None:
                assert changed_page.reading is None

        class TestWhenItsAttemptHasAlreadyEnded:
            @pytest.fixture
            def changed_page(self, tmp_path: Path, change_under_a_claim: ChangeUnderAClaim) -> ChangedPage:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID)
                    catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
                    catalog.request_reread(NEW_PAGE_ID, FIRST_MOMENT)
                    claim = reread_the_next_page(catalog)
                    catalog.end_reread_attempt(claim, RETRIED_REREAD)
                    is_changed = change_under_a_claim.apply(catalog, claim)
                    return ChangedPage(
                        is_changed, catalog.list_pages(DOCUMENT_ID), catalog.get_reading(REREAD_READING_ID)
                    )

            def test_should_say_that_it_changed_nothing(self, changed_page: ChangedPage) -> None:
                assert changed_page.is_changed is False

            def test_should_record_no_reading(self, changed_page: ChangedPage) -> None:
                assert changed_page.reading is None

            def test_should_leave_the_page_read_and_its_request_waiting_as_its_ended_attempt_left_it(
                self, changed_page: ChangedPage
            ) -> None:
                assert [(page.status, page.reading_id, page.reread) for page in changed_page.pages] == [
                    ("done", READING_ID, WAITING_REREAD)
                ]

    class TestTheLinkRereadRequestMethod:
        class TestWhenTheRequestIsBeingReadAfterARetry:
            @pytest.fixture
            def linked_request(self, tmp_path: Path) -> LinkedRequest:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    read_example_page(catalog, EARLIER_REREAD_PAGE_ID, uploaded_at=EARLIER_UPLOAD_MOMENT)
                    catalog.request_reread(EARLIER_REREAD_PAGE_ID, FIRST_MOMENT)
                    catalog.end_reread_attempt(reread_the_next_page(catalog), RETRIED_REREAD)
                    reread_the_next_page(catalog)
                    document_reread_id = launch_a_book_reread(catalog, started_at=LATER_MOMENT)
                    rows_before = read_request_rows(database)
                    catalog.link_reread_request(EARLIER_REREAD_PAGE_ID, document_reread_id)
                    return LinkedRequest(rows_before, read_request_rows(database), document_reread_id)

            def test_should_make_it_one_page_of_the_book_re_read_with_its_state_attempts_error_and_moment_as_they_were(
                self, linked_request: LinkedRequest
            ) -> None:
                assert linked_request.rows_once_linked == [
                    (*row[:-1], linked_request.document_reread_id) for row in linked_request.rows_before
                ]

    class TestTheAddRestorePointMethod:
        class TestWhenAPageIsGiven:
            @pytest.fixture
            def saved_restore_point(self, tmp_path: Path) -> SavedRestorePoint:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID)
                    catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
                    restore_point_id = catalog.add_restore_point(DOCUMENT_ID, LATER_MOMENT, (RESTORED_PAGE,))
                    rows = database.all(
                        "SELECT p.document_id, p.saved_at, r.page_id, r.reading_id, r.rotation, r.manual_number,"
                        " r.excluded, r.position, r.kept_at, r.kept_reading_id FROM restore_points p"
                        " JOIN restore_point_pages r ON r.restore_point_id = p.id"
                    )
                    return SavedRestorePoint(restore_point_id, [tuple(row) for row in rows])

            def test_should_record_the_state_of_the_page_under_the_moment_given(
                self, saved_restore_point: SavedRestorePoint
            ) -> None:
                assert saved_restore_point.rows == [
                    (
                        DOCUMENT_ID,
                        LATER_MOMENT_TEXT,
                        NEW_PAGE_ID,
                        READING_ID,
                        QUARTER_TURN_DEGREES,
                        MANUAL_NUMBER,
                        1,
                        POSITION_TO_CLEAR,
                        FIRST_MOMENT_TEXT,
                        READING_ID,
                    )
                ]

    class TestTheAddDocumentRereadMethod:
        class TestWhenTheLaunchSTransactionRaisesHalfWay:
            @pytest.fixture
            def abandoned_launch(self, tmp_path: Path) -> AbandonedLaunch:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID)
                    catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
                    with contextlib.suppress(AbandonedTransaction), catalog.open_transaction():
                        restore_point_id = catalog.add_restore_point(DOCUMENT_ID, LATER_MOMENT, (RESTORED_PAGE,))
                        document_reread_id = catalog.add_document_reread(
                            NewDocumentReread(
                                document_id=DOCUMENT_ID,
                                restore_point_id=restore_point_id,
                                engine=ENGINE_IDENTITY,
                                includes_kept=False,
                                page_count=REREAD_PAGE_COUNT,
                                started_at=LATER_MOMENT,
                                estimated_seconds_per_page=None,
                            )
                        )
                        catalog.request_reread(NEW_PAGE_ID, LATER_MOMENT, document_reread_id)
                        raise AbandonedTransaction
                    return AbandonedLaunch(
                        restore_point_count=count_rows_of(database, "restore_points"),
                        restore_point_page_count=count_rows_of(database, "restore_point_pages"),
                        document_reread_count=count_rows_of(database, "document_rereads"),
                        request_rows=read_request_rows(database),
                    )

            def test_should_leave_no_restore_point_no_re_read_and_no_request(
                self, abandoned_launch: AbandonedLaunch
            ) -> None:
                assert abandoned_launch == AbandonedLaunch(0, 0, 0, [])

    class TestTheGetLatestDocumentRereadMethod:
        class TestWhenTheBookWasReReadTwice:
            @pytest.fixture
            def latest_reread(self, tmp_path: Path) -> LatestReread:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    launch_a_book_reread(catalog, started_at=FIRST_MOMENT)
                    later_reread_id = launch_a_book_reread(
                        catalog, started_at=LATER_MOMENT, engine=OTHER_ENGINE_IDENTITY
                    )
                    return LatestReread(catalog.get_latest_document_reread(DOCUMENT_ID), later_reread_id)

            def test_should_read_the_one_launched_last_as_it_was_recorded(self, latest_reread: LatestReread) -> None:
                reread = latest_reread.reread
                assert reread is not None
                assert (
                    reread.id,
                    reread.engine,
                    reread.includes_kept,
                    reread.page_count,
                    reread.started_at,
                    reread.estimated_seconds_per_page,
                ) == (
                    latest_reread.later_reread_id,
                    OTHER_ENGINE_IDENTITY,
                    False,
                    REREAD_PAGE_COUNT,
                    LATER_MOMENT_TEXT,
                    LAUNCH_SECONDS_PER_PAGE,
                )

            def test_should_read_it_neither_paused_nor_canceled(self, latest_reread: LatestReread) -> None:
                reread = latest_reread.reread
                assert reread is not None
                assert (reread.paused_at, reread.canceled_at) == (None, None)

        class TestWhenTheBookWasNeverReRead:
            @pytest.fixture
            def reread(self, tmp_path: Path) -> DocumentRereadRecord | None:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    return catalog.get_latest_document_reread(DOCUMENT_ID)

            def test_should_read_none(self, reread: DocumentRereadRecord | None) -> None:
                assert reread is None

    class TestThePauseDocumentRereadMethod:
        class TestWhenTheReReadRuns:
            @pytest.fixture
            def reread(self, tmp_path: Path) -> DocumentRereadRecord | None:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    catalog.pause_document_reread(launch_a_book_reread(catalog, started_at=FIRST_MOMENT), LATER_MOMENT)
                    return catalog.get_latest_document_reread(DOCUMENT_ID)

            def test_should_record_it_paused_at_the_moment_given(self, reread: DocumentRereadRecord | None) -> None:
                assert reread is not None and reread.paused_at == LATER_MOMENT_TEXT

    class TestTheResumeDocumentRereadMethod:
        class TestWhenTheReReadIsPaused:
            @pytest.fixture
            def reread(self, tmp_path: Path) -> DocumentRereadRecord | None:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    document_reread_id = launch_a_book_reread(catalog, started_at=FIRST_MOMENT)
                    catalog.pause_document_reread(document_reread_id, LATER_MOMENT)
                    catalog.resume_document_reread(document_reread_id)
                    return catalog.get_latest_document_reread(DOCUMENT_ID)

            def test_should_record_it_no_longer_paused(self, reread: DocumentRereadRecord | None) -> None:
                assert reread is not None and reread.paused_at is None

    class TestTheCancelDocumentRereadMethod:
        class TestWhenTheReReadRuns:
            @pytest.fixture
            def reread(self, tmp_path: Path) -> DocumentRereadRecord | None:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    catalog.cancel_document_reread(launch_a_book_reread(catalog, started_at=FIRST_MOMENT), LATER_MOMENT)
                    return catalog.get_latest_document_reread(DOCUMENT_ID)

            def test_should_record_it_canceled_at_the_moment_given(self, reread: DocumentRereadRecord | None) -> None:
                assert reread is not None and reread.canceled_at == LATER_MOMENT_TEXT

    class TestTheDeleteCanceledRereadRequestsMethod:
        class TestWhenACanceledReReadHasRequestsThatWaitAreReadOrFailedAndAnotherReReadHasOneThatWaits:
            @pytest.fixture
            def deletion(self, tmp_path: Path) -> CanceledRequestsDeletion:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID, uploaded_at=EARLIEST_UPLOAD_MOMENT)
                    catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
                    read_example_page(catalog, EARLIER_REREAD_PAGE_ID, uploaded_at=EARLIER_UPLOAD_MOMENT)
                    read_example_page(catalog, FIRST_TIED_REREAD_PAGE_ID, uploaded_at=EARLIER_UPLOAD_MOMENT)
                    read_example_page(catalog, SECOND_TIED_REREAD_PAGE_ID, uploaded_at=LATER_UPLOAD_MOMENT)
                    canceled_reread_id = launch_a_book_reread(catalog, started_at=FIRST_MOMENT)
                    other_reread_id = launch_a_book_reread(catalog, started_at=FIRST_MOMENT)
                    catalog.request_reread(SECOND_TIED_REREAD_PAGE_ID, FIRST_MOMENT, canceled_reread_id)
                    catalog.end_reread_attempt(reread_the_next_page(catalog), FAILED_REREAD)
                    catalog.request_reread(EARLIER_REREAD_PAGE_ID, FIRST_MOMENT, canceled_reread_id)
                    reread_the_next_page(catalog)
                    catalog.request_reread(FIRST_TIED_REREAD_PAGE_ID, LATER_MOMENT, canceled_reread_id)
                    catalog.request_reread(NEW_PAGE_ID, LATER_MOMENT, other_reread_id)
                    catalog.cancel_document_reread(canceled_reread_id, LATER_MOMENT)
                    deleted_page_ids = catalog.delete_canceled_reread_requests()
                    reread_names: dict[object, str] = {canceled_reread_id: "canceled", other_reread_id: "other"}
                    return CanceledRequestsDeletion(
                        deleted_page_ids=deleted_page_ids,
                        request_rows=[
                            (row[0], row[1], reread_names.get(row[5])) for row in read_request_rows(database)
                        ],
                    )

            def test_should_delete_only_the_canceled_re_read_s_request_that_waits(
                self, deletion: CanceledRequestsDeletion
            ) -> None:
                assert deletion.request_rows == [
                    (NEW_PAGE_ID, "waiting", "other"),
                    (SECOND_TIED_REREAD_PAGE_ID, "failed", "canceled"),
                    (EARLIER_REREAD_PAGE_ID, "reading", "canceled"),
                ]

            def test_should_return_the_page_whose_request_it_deleted(self, deletion: CanceledRequestsDeletion) -> None:
                assert deletion.deleted_page_ids == {FIRST_TIED_REREAD_PAGE_ID}

    class TestTheCountRereadRequestsMethod:
        class TestWhenItsPagesWaitAreReadOrFailed:
            @pytest.fixture
            def request_counts(self, tmp_path: Path) -> RereadRequestCounts:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    read_example_page(catalog, EARLIER_REREAD_PAGE_ID, uploaded_at=EARLIEST_UPLOAD_MOMENT)
                    read_example_page(catalog, FIRST_TIED_REREAD_PAGE_ID, uploaded_at=EARLIER_UPLOAD_MOMENT)
                    read_example_page(catalog, SECOND_TIED_REREAD_PAGE_ID, uploaded_at=LATER_UPLOAD_MOMENT)
                    document_reread_id = launch_a_book_reread(catalog, started_at=FIRST_MOMENT)
                    catalog.request_reread(EARLIER_REREAD_PAGE_ID, FIRST_MOMENT, document_reread_id)
                    catalog.end_reread_attempt(reread_the_next_page(catalog), FAILED_REREAD)
                    catalog.request_reread(FIRST_TIED_REREAD_PAGE_ID, LATER_MOMENT, document_reread_id)
                    reread_the_next_page(catalog)
                    catalog.request_reread(SECOND_TIED_REREAD_PAGE_ID, LATER_MOMENT, document_reread_id)
                    return catalog.count_reread_requests(document_reread_id)

            def test_should_count_as_pending_those_that_wait_or_are_being_read(
                self, request_counts: RereadRequestCounts
            ) -> None:
                assert request_counts.pending_count == 2

            def test_should_count_apart_those_that_failed(self, request_counts: RereadRequestCounts) -> None:
                assert request_counts.failed_count == 1

        class TestWhenNoneOfItsRequestsIsLeft:
            @pytest.fixture
            def request_counts(self, tmp_path: Path) -> RereadRequestCounts:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    return catalog.count_reread_requests(launch_a_book_reread(catalog, started_at=FIRST_MOMENT))

            def test_should_count_none(self, request_counts: RereadRequestCounts) -> None:
                assert request_counts == RereadRequestCounts(pending_count=0, failed_count=0)
