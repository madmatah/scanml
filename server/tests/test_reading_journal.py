"""The journal of a page's readings: the cause of a reading that the OCR loop brings, and whether a reading of that
cause ends the page's kept state, on plain values."""

from __future__ import annotations

import pytest

from scanmylib.domain.reading_journal import ReadingChangeCause, choose_new_reading_cause, ends_the_kept_state
from scanmylib.domain.records import PageClaim

PAGE_ID = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
DOCUMENT_ID = "5f6e7d8c-9b0a-4c1d-8e2f-3a4b5c6d7e8f"
PREVIOUS_READING_ID = "7a000000-0000-4000-8000-000000000000"


def make_claim(*, is_reread: bool) -> PageClaim:
    return PageClaim(
        page_id=PAGE_ID,
        document_id=DOCUMENT_ID,
        generation=2,
        attempts=0,
        key="20261012-201530_0a1b2c3d",
        slug="example-book",
        scan_ext="jpg",
        rotation=0,
        unwarp=False,
        is_reread=is_reread,
    )


class TestTheReadingJournal:
    class TestTheChooseNewReadingCauseFunction:
        class TestWhenAPageWithoutAReadingIsRead:
            @pytest.fixture
            def cause(self) -> ReadingChangeCause:
                return choose_new_reading_cause(make_claim(is_reread=False), None)

            def test_should_name_its_first_reading(self, cause: ReadingChangeCause) -> None:
                assert cause is ReadingChangeCause.FIRST_READING

        class TestWhenAPageWithAReadingIsReadForItsReadingAgain:
            @pytest.fixture
            def cause(self) -> ReadingChangeCause:
                return choose_new_reading_cause(make_claim(is_reread=False), PREVIOUS_READING_ID)

            def test_should_name_its_rotation_since_only_a_change_of_rotation_queues_a_read_page_again(
                self, cause: ReadingChangeCause
            ) -> None:
                assert cause is ReadingChangeCause.ROTATION

        class TestWhenAPageIsReRead:
            @pytest.fixture
            def cause(self) -> ReadingChangeCause:
                return choose_new_reading_cause(make_claim(is_reread=True), PREVIOUS_READING_ID)

            def test_should_name_its_re_read(self, cause: ReadingChangeCause) -> None:
                assert cause is ReadingChangeCause.REREAD

        class TestWhenAReadPageWithoutAReadingIsReRead:
            @pytest.fixture
            def cause(self) -> ReadingChangeCause:
                return choose_new_reading_cause(make_claim(is_reread=True), None)

            def test_should_name_its_first_reading_since_it_leaves_no_reading(self, cause: ReadingChangeCause) -> None:
                assert cause is ReadingChangeCause.FIRST_READING

    class TestTheEndsTheKeptStateFunction:
        class TestWhenTheOwnerAskedForTheReading:
            @pytest.fixture(
                params=[ReadingChangeCause.REREAD, ReadingChangeCause.ROTATION],
                ids=["the page's re-read or its book's", "a turn of the page"],
            )
            def ends_it(self, request: pytest.FixtureRequest) -> bool:
                return ends_the_kept_state(request.param)

            def test_should_end_it_so_that_the_reading_the_owner_asked_for_stands(self, ends_it: bool) -> None:
                assert ends_it

        class TestWhenTheOwnerAskedForNoNewReading:
            @pytest.fixture(
                params=[
                    ReadingChangeCause.FIRST_READING,
                    ReadingChangeCause.ADOPTION,
                    ReadingChangeCause.CHOSEN_BY_OWNER,
                ],
                ids=["a first reading", "an adoption", "the owner's choice, which keeps the page itself"],
            )
            def ends_it(self, request: pytest.FixtureRequest) -> bool:
                return ends_the_kept_state(request.param)

            def test_should_leave_it(self, ends_it: bool) -> None:
                assert not ends_it
