"""A re-read request's rules, on plain values."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from scanmylib.domain.pages import MAX_OCR_RETRIES, conclude_failed_attempt
from scanmylib.domain.records import PageClaim, PageRecord, RereadRequest, RereadState
from scanmylib.domain.rereads import (
    RereadOutcome,
    conclude_failed_reread,
    conclude_released_reread,
    is_read_again_by_a_reread,
    needs_new_reread_request,
    updates_its_document,
)
from support import make_page_record

PAGE_ID = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
DOCUMENT_ID = "5f6e7d8c-9b0a-4c1d-8e2f-3a4b5c6d7e8f"
PAGE_KEY = "20261012-201530_0a1b2c3d"
GENERATION = 4
FAILURE_MESSAGE = "OCR failed: HTTP 500 (processing_failed: simulated failure)"
RELEASED_ATTEMPT_COUNT = 2
REREAD_STATE_OF_ATTEMPT_STATUS = {"queued": RereadState.WAITING, "error": RereadState.FAILED}


@dataclass(frozen=True)
class ComparedEnds:
    previous_attempt_count: int
    is_retryable: bool
    reread_outcome: RereadOutcome
    expected_outcome: RereadOutcome


def make_page(status: str) -> PageRecord:
    return make_page_record(
        page_id=PAGE_ID, document_id=DOCUMENT_ID, key=PAGE_KEY, status=status, generation=GENERATION
    )


def make_claim(*, is_reread: bool) -> PageClaim:
    return PageClaim(
        page_id=PAGE_ID,
        document_id=DOCUMENT_ID,
        generation=GENERATION,
        attempts=0,
        key=PAGE_KEY,
        slug="example-book",
        scan_ext="jpg",
        rotation=0,
        unwarp=False,
        is_reread=is_reread,
    )


def expect_as_a_first_reading_ends(previous_attempt_count: int, *, is_retryable: bool) -> RereadOutcome:
    outcome = conclude_failed_attempt(previous_attempt_count, FAILURE_MESSAGE, is_retryable=is_retryable)
    return RereadOutcome(REREAD_STATE_OF_ATTEMPT_STATUS[outcome.status], outcome.attempt_count, outcome.error)


class TestTheRereads:
    class TestTheIsReadAgainByARereadFunction:
        class TestWhenThePageIsRead:
            @pytest.fixture
            def is_reread(self) -> bool:
                return is_read_again_by_a_reread(make_page("done"))

            def test_should_re_read_it_so_that_it_keeps_its_reading_and_its_place_in_its_book_meanwhile(
                self, is_reread: bool
            ) -> None:
                assert is_reread is True

        class TestWhenThePageIsNotRead:
            @pytest.fixture(
                params=["queued", "processing", "error"],
                ids=["a page waiting for its reading", "a page being read", "a page whose reading failed"],
            )
            def is_reread(self, request: pytest.FixtureRequest) -> bool:
                return is_read_again_by_a_reread(make_page(request.param))

            def test_should_queue_it_for_its_reading_instead_since_it_has_no_place_in_its_book_to_keep(
                self, is_reread: bool
            ) -> None:
                assert is_reread is False

    class TestTheUpdatesItsDocumentFunction:
        class TestWhenThePageIsReadForItsReading:
            @pytest.fixture
            def is_updated(self) -> bool:
                return updates_its_document(make_claim(is_reread=False))

            def test_should_update_its_document_since_the_page_changes_status_in_it(self, is_updated: bool) -> None:
                assert is_updated is True

        class TestWhenThePageIsReRead:
            @pytest.fixture
            def is_updated(self) -> bool:
                return updates_its_document(make_claim(is_reread=True))

            def test_should_leave_its_document_s_layout_and_last_update_so_that_the_book_keeps_its_place(
                self, is_updated: bool
            ) -> None:
                assert is_updated is False

    class TestTheNeedsNewRereadRequestFunction:
        class TestWhenThePageHasNoRequest:
            @pytest.fixture
            def is_needed(self) -> bool:
                return needs_new_reread_request(None)

            def test_should_make_one(self, is_needed: bool) -> None:
                assert is_needed is True

        class TestWhenItsRequestFailed:
            @pytest.fixture
            def is_needed(self) -> bool:
                return needs_new_reread_request(RereadRequest(RereadState.FAILED, FAILURE_MESSAGE))

            def test_should_make_a_new_one_so_that_try_again_reads_it_again(self, is_needed: bool) -> None:
                assert is_needed is True

        class TestWhenItsRequestIsPending:
            @pytest.fixture(
                params=[RereadState.WAITING, RereadState.READING], ids=["a waiting request", "a request being read"]
            )
            def is_needed(self, request: pytest.FixtureRequest) -> bool:
                return needs_new_reread_request(RereadRequest(request.param, None))

            def test_should_keep_it_as_it_is_so_that_it_keeps_its_place_in_the_line(self, is_needed: bool) -> None:
                assert is_needed is False

    class TestTheConcludeFailedRereadFunction:
        class TestWhenItsAttemptFailsBelowTheBoundOfRetries:
            @pytest.fixture
            def outcome(self) -> RereadOutcome:
                return conclude_failed_reread(0, FAILURE_MESSAGE, is_retryable=True)

            def test_should_make_the_request_wait_again_with_one_more_attempt_and_no_error(
                self, outcome: RereadOutcome
            ) -> None:
                assert outcome == RereadOutcome(RereadState.WAITING, 1, None)

            def test_should_say_that_it_is_retried(self, outcome: RereadOutcome) -> None:
                assert outcome.is_retried is True

        class TestWhenItsLastAllowedAttemptFails:
            @pytest.fixture
            def outcome(self) -> RereadOutcome:
                return conclude_failed_reread(MAX_OCR_RETRIES, FAILURE_MESSAGE, is_retryable=True)

            def test_should_fail_the_request_with_its_message(self, outcome: RereadOutcome) -> None:
                assert outcome == RereadOutcome(RereadState.FAILED, MAX_OCR_RETRIES + 1, FAILURE_MESSAGE)

            def test_should_say_that_it_is_not_retried(self, outcome: RereadOutcome) -> None:
                assert outcome.is_retried is False

        class TestWhenItsFailureCannotBeRetried:
            @pytest.fixture
            def outcome(self) -> RereadOutcome:
                return conclude_failed_reread(0, FAILURE_MESSAGE, is_retryable=False)

            def test_should_fail_the_request_at_once(self, outcome: RereadOutcome) -> None:
                assert outcome == RereadOutcome(RereadState.FAILED, 1, FAILURE_MESSAGE)

        class TestWhenComparedWithTheFailureOfAFirstReading:
            @pytest.fixture
            def compared_ends(self) -> list[ComparedEnds]:
                return [
                    ComparedEnds(
                        previous_attempt_count,
                        is_retryable,
                        conclude_failed_reread(previous_attempt_count, FAILURE_MESSAGE, is_retryable=is_retryable),
                        expect_as_a_first_reading_ends(previous_attempt_count, is_retryable=is_retryable),
                    )
                    for previous_attempt_count in range(MAX_OCR_RETRIES + 2)
                    for is_retryable in (True, False)
                ]

            def test_should_end_as_a_first_reading_s_attempt_ends_so_that_their_retries_never_drift_apart(
                self, compared_ends: list[ComparedEnds]
            ) -> None:
                mismatches = [ends for ends in compared_ends if ends.reread_outcome != ends.expected_outcome]
                assert (len(compared_ends), mismatches) == (2 * (MAX_OCR_RETRIES + 2), [])

    class TestTheConcludeReleasedRereadFunction:
        class TestWhenTheEngineIsUnavailable:
            @pytest.fixture
            def outcome(self) -> RereadOutcome:
                return conclude_released_reread(RELEASED_ATTEMPT_COUNT)

            def test_should_make_the_request_wait_again_without_counting_an_attempt(
                self, outcome: RereadOutcome
            ) -> None:
                assert outcome == RereadOutcome(RereadState.WAITING, RELEASED_ATTEMPT_COUNT, None)
