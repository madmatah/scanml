"""The schedule of the checks for a copy of the database (domain/database_copy_schedule.py)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from scanmylib.domain.database_copy_schedule import (
    PROMISED_COPY_DELAY,
    is_falling_behind,
    measure_wait_before_next_check,
)

INTERVAL = timedelta(minutes=4)
#: What the interval leaves of the five minutes a change may take to reach a copy.
MARGIN = timedelta(minutes=1)
A_SECOND = timedelta(seconds=1)
A_SHORT_CHECK = timedelta(seconds=3)


class TestTheDatabaseCopySchedule:
    class TestThePromisedCopyDelayConstant:
        def test_should_be_five_minutes_as_the_documents_promise(self) -> None:
            assert PROMISED_COPY_DELAY == timedelta(minutes=5)

    class TestTheMeasureWaitBeforeNextCheckFunction:
        class TestWhenTheCheckTookLessThanTheInterval:
            @pytest.fixture
            def wait_before_next_check(self) -> timedelta:
                return measure_wait_before_next_check(INTERVAL, A_SHORT_CHECK)

            def test_should_start_the_next_check_one_interval_after_the_start_of_the_one_before(
                self, wait_before_next_check: timedelta
            ) -> None:
                assert wait_before_next_check == INTERVAL - A_SHORT_CHECK

        class TestWhenTheCheckTookLongerThanTheInterval:
            @pytest.fixture
            def wait_before_next_check(self) -> timedelta:
                return measure_wait_before_next_check(INTERVAL, INTERVAL + A_SECOND)

            def test_should_start_the_next_check_at_once(self, wait_before_next_check: timedelta) -> None:
                assert wait_before_next_check == timedelta(0)

        class TestWhenTheClockWasSetBackDuringTheCheck:
            @pytest.fixture
            def wait_before_next_check(self) -> timedelta:
                return measure_wait_before_next_check(INTERVAL, -timedelta(hours=1))

            def test_should_wait_one_interval_at_most_so_that_a_clock_set_back_never_delays_a_copy(
                self, wait_before_next_check: timedelta
            ) -> None:
                assert wait_before_next_check == INTERVAL

    class TestTheIsFallingBehindFunction:
        class TestWhenTheCheckTookLessThanWhatTheIntervalLeavesOfTheFiveMinutes:
            @pytest.fixture
            def is_behind(self) -> bool:
                return is_falling_behind(INTERVAL, MARGIN - A_SECOND)

            def test_should_be_false_since_a_change_still_reaches_a_copy_within_five_minutes(
                self, is_behind: bool
            ) -> None:
                assert is_behind is False

        class TestWhenTheCheckTookExactlyWhatTheIntervalLeaves:
            @pytest.fixture
            def is_behind(self) -> bool:
                return is_falling_behind(INTERVAL, MARGIN)

            def test_should_be_false_since_a_change_reaches_a_copy_in_five_minutes_at_most(
                self, is_behind: bool
            ) -> None:
                assert is_behind is False

        class TestWhenTheCheckTookLongerThanWhatTheIntervalLeaves:
            @pytest.fixture
            def is_behind(self) -> bool:
                return is_falling_behind(INTERVAL, MARGIN + A_SECOND)

            def test_should_be_true_since_a_change_may_then_take_longer_than_five_minutes_to_reach_a_copy(
                self, is_behind: bool
            ) -> None:
                assert is_behind is True
