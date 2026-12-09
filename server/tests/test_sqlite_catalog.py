"""The catalog of documents, pages and readings in SQLite (adapters/sqlite/catalog.py): its transactions, the order of
its lists, the changes of its documents and pages, its queue of pages to read, and the readings it records."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from types import MappingProxyType

import pytest

from scanmylib.adapters.sqlite.catalog import SqliteCatalog
from scanmylib.adapters.sqlite.database import Database
from scanmylib.application.catalog import NewPage, NewReading
from scanmylib.application.scan_images import ScanInfo
from scanmylib.domain.book_state import BookDocument, BookPage, BookReading, BookState
from scanmylib.domain.documents import NewDocument
from scanmylib.domain.pages import AttemptOutcome
from scanmylib.domain.readings import EngineIdentity
from scanmylib.domain.records import (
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
NEW_READING = NewReading(
    id=READING_ID,
    engine=ENGINE_IDENTITY,
    rotation=QUARTER_TURN_DEGREES,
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
    detected_numbers=LATER_NUMBERS,
    summary={**OCR_SUMMARY, "chars": 43},
    created_at=datetime.fromisoformat(LATEST_MOMENT_TEXT),
    files=(),
)
FIRST_GENERATION = 0
SECOND_GENERATION = 1
FAILED_PAGE_ID = "1d000000-0000-4000-8000-000000000001"
READ_PAGE_POSITION = 1.5


@dataclass(frozen=True)
class ChangeUnderAClaim:
    description: str
    apply: Callable[[SqliteCatalog, PageClaim], bool]


CHANGES_UNDER_A_CLAIM = (
    ChangeUnderAClaim("ending-its-attempt", lambda catalog, claim: catalog.end_attempt(claim, FAILED_OUTCOME)),
    ChangeUnderAClaim("completing-its-page", lambda catalog, claim: catalog.complete_page(claim, NEW_READING)),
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


class AbandonedTransaction(Exception):
    pass


@dataclass(frozen=True)
class RequeuedPages:
    requeued_count: int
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
    first_reading: ReadingRecord | None
    later_reading: ReadingRecord | None


@dataclass(frozen=True)
class RemovedPageWithAReading:
    reading_before: ReadingRecord | None
    reading_after: ReadingRecord | None


@dataclass(frozen=True)
class CurrentReadings:
    listed: list[ReadingRecord]
    read_alone: list[ReadingRecord | None]


#: Every row of a table that belongs to a book, by its primary key, each with every column of the table: a column that a
#: later schema adds is read here without a change.
ROWS_OF_A_BOOK_QUERIES = MappingProxyType(
    {
        "documents": "SELECT * FROM documents ORDER BY id",
        "pages": "SELECT * FROM pages ORDER BY id",
        "readings": "SELECT * FROM readings ORDER BY id",
        "reading_files": "SELECT * FROM reading_files ORDER BY reading_id, path",
    }
)
COLUMNS_LEFT_OUT_OF_A_BOOK = MappingProxyType(
    {
        "documents": frozenset({"layout"}),
        "pages": frozenset(
            {
                "number",
                "number_end",
                "front_matter",
                "number_source",
                "page_label",
                "duplicate_of",
                "in_document",
                "placement",
                "rank",
                "generation",
            }
        ),
    }
)


def read_rows_kept_in_a_book(database: Database) -> dict[str, list[dict[str, object]]]:
    return {
        table: [
            {column: row[column] for column in row.keys() if column not in COLUMNS_LEFT_OUT_OF_A_BOOK.get(table, ())}
            for row in database.all(query)
        ]
        for table, query in ROWS_OF_A_BOOK_QUERIES.items()
    }


@dataclass(frozen=True)
class RestoredBook:
    described_rows: dict[str, list[dict[str, object]]]
    restored_rows: dict[str, list[dict[str, object]]]
    book: BookState
    book_described_again: BookState | None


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
                    requeued_count = catalog.requeue_interrupted_pages()
                    return RequeuedPages(requeued_count, [page.status for page in catalog.list_pages(DOCUMENT_ID)])

            def test_should_queue_again_the_pages_being_read_and_only_those(
                self, requeued_pages: RequeuedPages
            ) -> None:
                assert requeued_pages.page_statuses == ["queued", "queued", "queued", "done", "error"]

            def test_should_count_the_pages_it_queued_again(self, requeued_pages: RequeuedPages) -> None:
                assert requeued_pages.requeued_count == 2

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
                    catalog.adopt_reading(NEW_PAGE_ID, replace(NEW_READING, rotation=None, summary=None))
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

            def test_should_record_the_reading_with_its_files_and_without_the_rotation_and_the_summary_it_lacks(
                self, adopted_page: tuple[PageRecord | None, ReadingRecord | None]
            ) -> None:
                _, reading = adopted_page
                assert reading is not None
                assert (reading.page_id, reading.engine, reading.rotation, reading.summary, set(reading.files)) == (
                    NEW_PAGE_ID,
                    NEW_READING.engine,
                    None,
                    None,
                    set(NEW_READING.files),
                )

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

            def test_should_record_its_reading_with_its_engine_its_rotation_its_numbers_its_summary_and_its_files(
                self, changed_page: ChangedPage
            ) -> None:
                assert changed_page.reading == ReadingRecord(
                    id=READING_ID,
                    page_id=NEW_PAGE_ID,
                    engine=ENGINE_IDENTITY,
                    rotation=QUARTER_TURN_DEGREES,
                    detected_numbers=DETECTED_NUMBERS,
                    summary=OCR_SUMMARY,
                    created_at=READING_MOMENT_TEXT,
                    files=READING_FILES,
                )

            def test_should_make_that_reading_the_current_one_of_the_page(self, changed_page: ChangedPage) -> None:
                assert [page.reading_id for page in changed_page.pages] == [READING_ID]

            class TestWhenThePageIsReadAgain:
                @pytest.fixture
                def page_read_twice(self, tmp_path: Path, changed_page: ChangedPage) -> PageReadTwice:
                    with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                        catalog = SqliteCatalog(database)
                        catalog.requeue_page(NEW_PAGE_ID)
                        catalog.complete_page(claim_the_next_page(catalog), LATER_READING)
                        return PageReadTwice(
                            pages=catalog.list_pages(DOCUMENT_ID),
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

    class TestTheDescribeBookMethod:
        class TestWhenTheDocumentDoesNotExist:
            @pytest.fixture
            def book(self, tmp_path: Path) -> BookState | None:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    return SqliteCatalog(database).describe_book(DOCUMENT_ID)

            def test_should_return_none(self, book: BookState | None) -> None:
                assert book is None

        class TestWhenItsPagesWereReadTwiceRenumberedExcludedPlacedAndFailed:
            @pytest.fixture
            def book(self, tmp_path: Path) -> BookState:
                with contextlib.closing(Database(tmp_path / "scanmylib.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID)
                    add_example_page(catalog, FAILED_PAGE_ID, uploaded_at=LATER_UPLOAD_MOMENT)
                    catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
                    catalog.requeue_page(NEW_PAGE_ID)
                    catalog.complete_page(claim_the_next_page(catalog), LATER_READING)
                    catalog.end_attempt(claim_the_next_page(catalog), FAILED_OUTCOME)
                    catalog.update_page(FAILED_PAGE_ID, PageChanges(manual_number=MANUAL_NUMBER, excluded=True))
                    catalog.set_page_positions({NEW_PAGE_ID: READ_PAGE_POSITION})
                    catalog.touch_document(DOCUMENT_ID, LATER_MOMENT)
                    book = catalog.describe_book(DOCUMENT_ID)
                if book is None:
                    raise LookupError(f"no book {DOCUMENT_ID}")
                return book

            def test_should_describe_the_document_as_recorded_with_the_moment_of_its_last_update(
                self, book: BookState
            ) -> None:
                assert book.document == BookDocument(
                    id=DOCUMENT_ID,
                    slug=f"{EXAMPLE_SLUG_PREFIX}{DOCUMENT_ID}",
                    title=NEW_DOCUMENT.title,
                    author=NEW_DOCUMENT.author,
                    kind=NEW_DOCUMENT.kind,
                    notes=NEW_DOCUMENT.notes,
                    unwarp=NEW_DOCUMENT.unwarp,
                    created_at=FIRST_MOMENT_TEXT,
                    updated_at=LATER_MOMENT_TEXT,
                    updated_at_unix_seconds=LATER_MOMENT.timestamp(),
                )

            def test_should_describe_each_page_as_recorded_in_the_order_of_the_list_of_its_pages(
                self, book: BookState
            ) -> None:
                assert [replace(page, readings=()) for page in book.pages] == [
                    BookPage(
                        id=NEW_PAGE_ID,
                        key=NEW_PAGE_ID,
                        scan_extension=SCAN.ext,
                        scan_record=SCAN_RECORD,
                        width=SCAN.width,
                        height=SCAN.height,
                        session_id=SESSION_ID,
                        seq=SEQ,
                        captured_at=CAPTURED_MOMENT_TEXT,
                        captured_at_unix_seconds=CAPTURED_TIMESTAMP_SECONDS,
                        uploaded_at=UPLOADED_MOMENT_TEXT,
                        uploaded_at_unix_seconds=UPLOADED_MOMENT.timestamp(),
                        status="done",
                        error=None,
                        attempts=0,
                        rotation=0,
                        excluded=False,
                        hint_number=HINT_NUMBER,
                        manual_number=None,
                        position=READ_PAGE_POSITION,
                        detected_numbers=LATER_NUMBERS,
                        ocr=LATER_READING.summary,
                        current_reading_id=LATER_READING_ID,
                        readings=(),
                    ),
                    BookPage(
                        id=FAILED_PAGE_ID,
                        key=FAILED_PAGE_ID,
                        scan_extension=SCAN.ext,
                        scan_record=SCAN_RECORD,
                        width=SCAN.width,
                        height=SCAN.height,
                        session_id=SESSION_ID,
                        seq=SEQ,
                        captured_at=CAPTURED_MOMENT_TEXT,
                        captured_at_unix_seconds=CAPTURED_TIMESTAMP_SECONDS,
                        uploaded_at=LATER_UPLOAD_MOMENT.isoformat(),
                        uploaded_at_unix_seconds=LATER_UPLOAD_MOMENT.timestamp(),
                        status="error",
                        error=FAILURE_MESSAGE,
                        attempts=1,
                        rotation=0,
                        excluded=True,
                        hint_number=HINT_NUMBER,
                        manual_number=MANUAL_NUMBER,
                        position=None,
                        detected_numbers=(),
                        ocr=None,
                        current_reading_id=None,
                        readings=(),
                    ),
                ]

            def test_should_give_a_page_all_its_readings_by_their_moment_with_their_files_by_path(
                self, book: BookState
            ) -> None:
                assert [page.readings for page in book.pages] == [
                    (
                        BookReading(
                            id=READING_ID,
                            engine=ENGINE_IDENTITY,
                            rotation=QUARTER_TURN_DEGREES,
                            detected_numbers=DETECTED_NUMBERS,
                            summary=OCR_SUMMARY,
                            created_at=READING_MOMENT_TEXT,
                            created_at_unix_seconds=datetime.fromisoformat(READING_MOMENT_TEXT).timestamp(),
                            files=READING_FILES,
                        ),
                        BookReading(
                            id=LATER_READING_ID,
                            engine=LATER_READING.engine,
                            rotation=LATER_READING.rotation,
                            detected_numbers=LATER_NUMBERS,
                            summary=LATER_READING.summary,
                            created_at=LATEST_MOMENT_TEXT,
                            created_at_unix_seconds=LATEST_MOMENT.timestamp(),
                            files=(),
                        ),
                    ),
                    (),
                ]

    class TestTheRestoreBookMethod:
        class TestWhenTheBookThatADatabaseDescribesIsRestoredIntoAnother:
            @pytest.fixture
            def restored_book(self, tmp_path: Path) -> RestoredBook:
                with contextlib.closing(Database(tmp_path / "described.db")) as database:
                    catalog = SqliteCatalog(database)
                    add_example_document(catalog, DOCUMENT_ID, added_at=FIRST_MOMENT)
                    add_example_page(catalog, NEW_PAGE_ID)
                    add_example_page(catalog, FAILED_PAGE_ID, uploaded_at=LATER_UPLOAD_MOMENT)
                    catalog.complete_page(claim_the_next_page(catalog), NEW_READING)
                    catalog.requeue_page(NEW_PAGE_ID)
                    catalog.complete_page(claim_the_next_page(catalog), LATER_READING)
                    catalog.end_attempt(claim_the_next_page(catalog), FAILED_OUTCOME)
                    insert_page(
                        database,
                        DOCUMENT_ID,
                        UNREAD_PAGE_ID,
                        status="queued",
                        rank=0,
                        captured_timestamp_seconds=LATER_CAPTURE_SECONDS,
                    )
                    catalog.update_page(FAILED_PAGE_ID, PageChanges(manual_number=MANUAL_NUMBER, excluded=True))
                    catalog.update_page(NEW_PAGE_ID, PageChanges(rotation=QUARTER_TURN_DEGREES))
                    catalog.set_page_positions({NEW_PAGE_ID: READ_PAGE_POSITION})
                    catalog.touch_document(DOCUMENT_ID, LATER_MOMENT)
                    described_rows = read_rows_kept_in_a_book(database)
                    book = catalog.describe_book(DOCUMENT_ID)
                if book is None:
                    raise LookupError(f"no book {DOCUMENT_ID}")
                with contextlib.closing(Database(tmp_path / "restored.db")) as database:
                    catalog = SqliteCatalog(database)
                    catalog.restore_book(book)
                    return RestoredBook(
                        described_rows, read_rows_kept_in_a_book(database), book, catalog.describe_book(DOCUMENT_ID)
                    )

            def test_should_restore_each_row_but_layout_and_generation_so_that_a_column_missing_in_book_json_fails(
                self, restored_book: RestoredBook
            ) -> None:
                row_counts = {table: len(rows) for table, rows in restored_book.described_rows.items()}
                assert (row_counts, restored_book.restored_rows) == (
                    {"documents": 1, "pages": 3, "readings": 2, "reading_files": 3},
                    restored_book.described_rows,
                )

            def test_should_describe_the_restored_book_as_the_book_it_restored(
                self, restored_book: RestoredBook
            ) -> None:
                assert restored_book.book_described_again == restored_book.book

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
