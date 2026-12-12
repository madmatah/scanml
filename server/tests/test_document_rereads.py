"""The re-read of a book's rules, on plain values."""

from __future__ import annotations

from dataclasses import replace

import pytest

from scanmylib.domain.document_rereads import (
    DocumentRereadProgress,
    DocumentRereadRecord,
    DocumentRereadState,
    RereadRequestCounts,
    RereadSelection,
    derive_reread_state,
    measure_reread_progress,
    select_pages_to_reread,
)
from scanmylib.domain.readings import EngineIdentity, EnginePageCount
from scanmylib.domain.records import KeptState, PageRecord, RereadRequest, RereadState
from support import make_page_record

DOCUMENT_ID = "5f6e7d8c-9b0a-4c1d-8e2f-3a4b5c6d7e8f"
CURRENT_ENGINE = EngineIdentity(name="fake-ocr", model="FakeOCR-2", pipeline_version="1")
EARLIER_ENGINE = EngineIdentity(name="fake-ocr", model="FakeOCR", pipeline_version="0")
OTHER_EARLIER_ENGINE = EngineIdentity(name="other-ocr", model="OtherOCR", pipeline_version="3")
ENGINE_THAT_NAMES_NOTHING = EngineIdentity(name=None, model=None, pipeline_version=None)
KEPT_STATE = KeptState(
    kept_at="2026-10-12T20:30:00+02:00",
    reading_id="9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d",
    engine=EARLIER_ENGINE,
)


def make_page(
    number: int,
    *,
    status: str = "done",
    reading_engine: EngineIdentity | None = EARLIER_ENGINE,
    excluded: bool = False,
    duplicate_of: str | None = None,
    kept: KeptState | None = None,
    reread: RereadRequest | None = None,
) -> PageRecord:
    page_id = f"00000000-0000-4000-8000-{number:012d}"
    page = make_page_record(
        page_id=page_id, document_id=DOCUMENT_ID, key=f"20261012-2015{number:02d}_{page_id[-8:]}", status=status,
        generation=1, reread=reread,
    )  # fmt: skip
    return replace(
        page,
        reading_id=None if reading_engine is None else f"10000000-0000-4000-8000-{number:012d}",
        reading_engine=reading_engine,
        excluded=excluded,
        duplicate_of=duplicate_of,
        kept=kept,
        rank=number,
    )


READ_BY_AN_EARLIER_ENGINE = make_page(1)
READ_BY_THE_CURRENT_ENGINE = make_page(2, reading_engine=CURRENT_ENGINE)
EXCLUDED = make_page(3, excluded=True)
DUPLICATE = make_page(4, duplicate_of=READ_BY_AN_EARLIER_ENGINE.id)
IN_ERROR = make_page(5, status="error")
QUEUED = make_page(6, status="queued")
BEING_READ = make_page(7, status="processing")
KEPT = make_page(8, kept=KEPT_STATE)
WITHOUT_A_READING = make_page(9, reading_engine=None)
READ_BY_ANOTHER_EARLIER_ENGINE = make_page(10, reading_engine=OTHER_EARLIER_ENGINE)
WAITING_FOR_ITS_OWN_RE_READ = make_page(11, reread=RereadRequest(state=RereadState.WAITING, error=None))
WHOSE_OWN_RE_READ_FAILED = make_page(12, reread=RereadRequest(state=RereadState.FAILED, error="OCR failed"))
KEPT_ON_THE_CURRENT_ENGINE = make_page(13, reading_engine=CURRENT_ENGINE, kept=KEPT_STATE)
READ_BY_AN_ENGINE_THAT_NAMES_NOTHING = make_page(14, reading_engine=ENGINE_THAT_NAMES_NOTHING)
BOOK = [
    READ_BY_AN_EARLIER_ENGINE,
    READ_BY_THE_CURRENT_ENGINE,
    EXCLUDED,
    DUPLICATE,
    IN_ERROR,
    QUEUED,
    BEING_READ,
    KEPT,
    WITHOUT_A_READING,
    READ_BY_ANOTHER_EARLIER_ENGINE,
    WAITING_FOR_ITS_OWN_RE_READ,
    WHOSE_OWN_RE_READ_FAILED,
    KEPT_ON_THE_CURRENT_ENGINE,
    READ_BY_AN_ENGINE_THAT_NAMES_NOTHING,
]
STALE_PAGES_NOT_KEPT = [
    READ_BY_AN_EARLIER_ENGINE,
    EXCLUDED,
    DUPLICATE,
    READ_BY_ANOTHER_EARLIER_ENGINE,
    WAITING_FOR_ITS_OWN_RE_READ,
    WHOSE_OWN_RE_READ_FAILED,
    READ_BY_AN_ENGINE_THAT_NAMES_NOTHING,
]


LAUNCH_SECONDS_PER_PAGE = 2.4
REREAD = DocumentRereadRecord(
    id=1,
    document_id=DOCUMENT_ID,
    restore_point_id=1,
    engine=CURRENT_ENGINE,
    includes_kept=False,
    page_count=212,
    started_at="2026-10-13T14:02:00+02:00",
    estimated_seconds_per_page=LAUNCH_SECONDS_PER_PAGE,
    paused_at=None,
    canceled_at=None,
)
PAUSED_AT = "2026-10-13T14:30:00+02:00"
CANCELED_AT = "2026-10-13T14:40:00+02:00"
PENDING_REQUEST_COUNT = 125
FAILED_REQUEST_COUNT = 2
#: The pages launched less those pending: 212 - 125, the failed ones among them.
DONE_PAGE_COUNT = 87


def list_ids(pages: list[PageRecord]) -> tuple[str, ...]:
    return tuple(page.id for page in pages)


class TestTheDocumentRereads:
    class TestTheSelectPagesToRereadFunction:
        class TestWhenTheKeptPagesAreLeftOut:
            @pytest.fixture
            def selection(self) -> RereadSelection | None:
                return select_pages_to_reread(BOOK, CURRENT_ENGINE, includes_kept=False)

            @pytest.mark.parametrize(
                "page",
                [
                    READ_BY_AN_EARLIER_ENGINE,
                    EXCLUDED,
                    DUPLICATE,
                    READ_BY_ANOTHER_EARLIER_ENGINE,
                    WAITING_FOR_ITS_OWN_RE_READ,
                    WHOSE_OWN_RE_READ_FAILED,
                    READ_BY_AN_ENGINE_THAT_NAMES_NOTHING,
                ],
                ids=[
                    "a read page whose reading another engine made",
                    "an excluded page, which stays a page of the book",
                    "a duplicate, which stays a page of the book",
                    "a page read by any other engine",
                    "a page whose own re-read waits, which the book's re-read takes over",
                    "a page whose own re-read failed, which the book's re-read tries again",
                    "a page whose reading names no engine, which no reading of the current one can be",
                ],
            )
            def test_should_select_each_read_page_that_another_engine_read(
                self, selection: RereadSelection | None, page: PageRecord
            ) -> None:
                assert selection is not None and page.id in selection.pages.page_ids

            @pytest.mark.parametrize(
                "page",
                [
                    READ_BY_THE_CURRENT_ENGINE,
                    IN_ERROR,
                    QUEUED,
                    BEING_READ,
                    KEPT,
                    WITHOUT_A_READING,
                    KEPT_ON_THE_CURRENT_ENGINE,
                ],
                ids=[
                    "a page that the current engine read, which is not stale",
                    "a page in error, which the current engine reads once it is tried again",
                    "a queued page, which the current engine reads anyway",
                    "a page being read, which the current engine reads anyway",
                    "a page kept by its owner, unless the kept pages are included",
                    "a page without a reading, which no engine is known to have read",
                    "a page kept on the current engine's reading, which is not stale",
                ],
            )
            def test_should_leave_out_each_page_that_is_not_read_by_another_engine_or_is_kept(
                self, selection: RereadSelection | None, page: PageRecord
            ) -> None:
                assert selection is not None and page.id not in selection.pages.page_ids

            def test_should_give_the_selected_pages_in_the_order_of_the_book(
                self, selection: RereadSelection | None
            ) -> None:
                assert selection is not None and selection.pages.page_ids == list_ids(STALE_PAGES_NOT_KEPT)

            def test_should_count_the_pages_that_each_identity_left_reads_most_pages_first(
                self, selection: RereadSelection | None
            ) -> None:
                assert selection is not None and selection.pages.engines_left == (
                    EnginePageCount(EARLIER_ENGINE, 5),
                    EnginePageCount(OTHER_EARLIER_ENGINE, 1),
                    EnginePageCount(ENGINE_THAT_NAMES_NOTHING, 1),
                )

            def test_should_give_the_stale_kept_pages_it_leaves_out_with_their_identities(
                self, selection: RereadSelection | None
            ) -> None:
                assert selection is not None and (
                    selection.kept_pages_left_out.page_ids,
                    selection.kept_pages_left_out.engines_left,
                ) == ((KEPT.id,), (EnginePageCount(EARLIER_ENGINE, 1),))

            def test_should_read_with_the_current_engine(self, selection: RereadSelection | None) -> None:
                assert selection is not None and selection.current_engine == CURRENT_ENGINE

        class TestWhenTheKeptPagesAreIncluded:
            @pytest.fixture
            def selection(self) -> RereadSelection | None:
                return select_pages_to_reread(BOOK, CURRENT_ENGINE, includes_kept=True)

            def test_should_select_the_stale_kept_pages_too_in_the_order_of_the_book(
                self, selection: RereadSelection | None
            ) -> None:
                assert selection is not None and selection.pages.page_ids == list_ids(
                    [page for page in BOOK if page in STALE_PAGES_NOT_KEPT or page is KEPT]
                )

            def test_should_leave_no_kept_page_out(self, selection: RereadSelection | None) -> None:
                assert selection is not None and selection.kept_pages_left_out.page_count == 0

        @pytest.mark.parametrize(
            "current_engine",
            [None, ENGINE_THAT_NAMES_NOTHING],
            ids=["when the sandbox does not answer", "when the sandbox names no engine"],
        )
        class TestWhenTheCurrentEngineIsUnknown:
            @pytest.fixture
            def selection(self, current_engine: EngineIdentity | None) -> RereadSelection | None:
                return select_pages_to_reread(BOOK, current_engine, includes_kept=False)

            def test_should_select_nothing_since_no_reading_can_be_told_stale(
                self, selection: RereadSelection | None
            ) -> None:
                assert selection is None

    class TestTheDeriveRereadStateFunction:
        @pytest.fixture(
            params=[
                (REREAD, PENDING_REQUEST_COUNT, DocumentRereadState.RUNNING),
                (replace(REREAD, paused_at=PAUSED_AT), PENDING_REQUEST_COUNT, DocumentRereadState.PAUSED),
                (REREAD, 0, DocumentRereadState.FINISHED),
                (replace(REREAD, paused_at=PAUSED_AT), 0, DocumentRereadState.FINISHED),
                (replace(REREAD, canceled_at=CANCELED_AT), PENDING_REQUEST_COUNT, DocumentRereadState.CANCELED),
                (
                    replace(REREAD, paused_at=PAUSED_AT, canceled_at=CANCELED_AT),
                    0,
                    DocumentRereadState.CANCELED,
                ),
            ],
            ids=[
                "running while a page waits or is being read",
                "paused while a page waits, once paused",
                "finished once no page waits nor is being read",
                "finished once no page waits, even paused",
                "canceled once canceled, whatever waits",
                "canceled once canceled, even paused and with no page left",
            ],
        )
        def compared_states(self, request: pytest.FixtureRequest) -> tuple[DocumentRereadState, DocumentRereadState]:
            reread, pending_request_count, expected_state = request.param
            return derive_reread_state(reread, pending_request_count), expected_state

        def test_should_derive_the_state_from_its_moments_and_its_pending_requests(
            self, compared_states: tuple[DocumentRereadState, DocumentRereadState]
        ) -> None:
            state, expected_state = compared_states
            assert state is expected_state

    class TestTheMeasureRereadProgressFunction:
        class TestWhenPagesLandedOrFailedAndOthersWait:
            @pytest.fixture
            def progress(self) -> DocumentRereadProgress:
                return measure_reread_progress(
                    REREAD,
                    RereadRequestCounts(pending_count=PENDING_REQUEST_COUNT, failed_count=FAILED_REQUEST_COUNT),
                    (),
                )

            def test_should_count_as_done_every_page_launched_whose_request_no_longer_waits_nor_is_read_failed_included(
                self, progress: DocumentRereadProgress
            ) -> None:
                assert progress.done_count == DONE_PAGE_COUNT

            def test_should_count_the_failed_requests_apart(self, progress: DocumentRereadProgress) -> None:
                assert progress.failed_count == FAILED_REQUEST_COUNT

            def test_should_give_the_state_that_its_moments_and_its_pending_requests_derive(
                self, progress: DocumentRereadProgress
            ) -> None:
                assert progress.state is DocumentRereadState.RUNNING

            def test_should_give_the_time_left_of_its_pending_pages(self, progress: DocumentRereadProgress) -> None:
                assert progress.seconds_left == pytest.approx(LAUNCH_SECONDS_PER_PAGE * PENDING_REQUEST_COUNT)

        class TestWhenNoRequestIsPendingAnyMore:
            @pytest.fixture
            def progress(self) -> DocumentRereadProgress:
                return measure_reread_progress(
                    REREAD, RereadRequestCounts(pending_count=0, failed_count=FAILED_REQUEST_COUNT), ()
                )

            def test_should_count_every_page_launched_as_done_so_that_the_progress_ends_full_with_failures(
                self, progress: DocumentRereadProgress
            ) -> None:
                assert (progress.done_count, progress.state) == (REREAD.page_count, DocumentRereadState.FINISHED)

    class TestTheDocumentRereadState:
        @pytest.mark.parametrize(
            ("state", "is_under_way"),
            [
                (DocumentRereadState.RUNNING, True),
                (DocumentRereadState.PAUSED, True),
                (DocumentRereadState.FINISHED, False),
                (DocumentRereadState.CANCELED, False),
            ],
            ids=["running", "paused, which a restart keeps", "finished", "canceled"],
        )
        def test_should_be_under_way_while_running_or_paused_so_that_a_book_has_one_re_read_at_a_time(
            self, state: DocumentRereadState, is_under_way: bool
        ) -> None:
            assert state.is_under_way is is_under_way
