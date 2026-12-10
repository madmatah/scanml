"""The rules of the database's copies (domain/database_copies.py)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from scanmylib.domain.database_copies import is_copy_due, select_copies_to_remove

REVISION = 41
LATER_REVISION = 42
OWNER_OFFSET = timezone(timedelta(hours=2))


def make_listed_moment(month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=OWNER_OFFSET).astimezone(UTC)


LATEST = datetime(2026, 12, 10, 9, 0, tzinfo=OWNER_OFFSET)
EARLIER_COPIES_OF_THE_LATEST_DAY = [make_listed_moment(12, 10, 6), make_listed_moment(12, 10, 8)]
NEWEST_OF_THE_SEVEN_DAYS_BEFORE = [
    make_listed_moment(12, 9, 22),
    make_listed_moment(12, 8, 12),
    make_listed_moment(12, 7, 12),
    make_listed_moment(12, 6, 12),
    make_listed_moment(12, 5, 12),
    make_listed_moment(12, 4, 12),
    make_listed_moment(12, 3, 20),
]
EARLIER_COPIES_OF_THE_SEVEN_DAYS_BEFORE = [make_listed_moment(12, 9, 10), make_listed_moment(12, 3, 8)]
COPIES_OLDER_THAN_THE_SEVEN_DAYS = [
    make_listed_moment(12, 2, 23),
    make_listed_moment(12, 1, 12),
    make_listed_moment(11, 30, 12),
]
COPIES_OVER_TEN_DAYS = sorted(
    [
        LATEST.astimezone(UTC),
        *EARLIER_COPIES_OF_THE_LATEST_DAY,
        *NEWEST_OF_THE_SEVEN_DAYS_BEFORE,
        *EARLIER_COPIES_OF_THE_SEVEN_DAYS_BEFORE,
        *COPIES_OLDER_THAN_THE_SEVEN_DAYS,
    ]
)
AN_OLD_COPY = datetime(2026, 11, 20, 12, 0, tzinfo=OWNER_OFFSET)
COPY_SEVEN_DAYS_BEFORE_THE_OLD_COPY = make_listed_moment(11, 13, 12)
COPY_EIGHT_DAYS_BEFORE_THE_OLD_COPY = make_listed_moment(11, 12, 12)
COPIES_BEFORE_AN_OLD_COPY = [COPY_EIGHT_DAYS_BEFORE_THE_OLD_COPY, COPY_SEVEN_DAYS_BEFORE_THE_OLD_COPY]
#: 00:30 and 03:00 on the 9th at the owner's offset, but on the 8th and the 9th in UTC.
BEFORE_MIDNIGHT_IN_UTC = make_listed_moment(12, 9, 0, 30)
AFTER_MIDNIGHT_IN_UTC = make_listed_moment(12, 9, 3)
LATER_ON_THE_LATEST_DAY = make_listed_moment(12, 10, 15)
ON_A_LATER_DAY = make_listed_moment(12, 12, 9)


class TestTheDatabaseCopies:
    class TestTheIsCopyDueFunction:
        class TestWhenNoCopyWasTakenYet:
            @pytest.fixture
            def is_due(self) -> bool:
                return is_copy_due(None, REVISION)

            def test_should_be_due_so_that_what_a_crash_left_uncopied_is_copied(self, is_due: bool) -> None:
                assert is_due

        class TestWhenTheDatabaseWasWrittenSinceTheLastCopy:
            @pytest.fixture
            def is_due(self) -> bool:
                return is_copy_due(REVISION, LATER_REVISION)

            def test_should_be_due(self, is_due: bool) -> None:
                assert is_due

        class TestWhenTheDatabaseWasNotWrittenSinceTheLastCopy:
            @pytest.fixture
            def is_due(self) -> bool:
                return is_copy_due(REVISION, REVISION)

            def test_should_not_be_due_so_that_a_sync_tool_has_nothing_to_upload(self, is_due: bool) -> None:
                assert not is_due

    class TestTheSelectCopiesToRemoveFunction:
        class TestWhenCopiesSpreadOverTenDaysWithSeveralADay:
            @pytest.fixture
            def removed(self) -> list[datetime]:
                return select_copies_to_remove(COPIES_OVER_TEN_DAYS, LATEST)

            def test_should_keep_the_copy_just_written_and_the_newest_of_each_of_the_seven_days_before_its_day(
                self, removed: list[datetime]
            ) -> None:
                remaining = sorted(set(COPIES_OVER_TEN_DAYS) - set(removed))
                assert remaining == sorted([LATEST, *NEWEST_OF_THE_SEVEN_DAYS_BEFORE])

            def test_should_remove_the_earlier_copies_of_the_day_of_the_copy_just_written(
                self, removed: list[datetime]
            ) -> None:
                assert set(EARLIER_COPIES_OF_THE_LATEST_DAY) <= set(removed)

            def test_should_remove_the_earlier_copies_of_each_of_the_seven_days_before(
                self, removed: list[datetime]
            ) -> None:
                assert set(EARLIER_COPIES_OF_THE_SEVEN_DAYS_BEFORE) <= set(removed)

            def test_should_remove_every_copy_older_than_the_seven_days_before(self, removed: list[datetime]) -> None:
                assert set(COPIES_OLDER_THAN_THE_SEVEN_DAYS) <= set(removed)

        class TestWhenThereIsNoCopy:
            @pytest.fixture
            def removed(self) -> list[datetime]:
                return select_copies_to_remove([], LATEST)

            def test_should_remove_nothing(self, removed: list[datetime]) -> None:
                assert removed == []

        class TestWhenTheCopyJustWrittenIsTheOnlyOne:
            @pytest.fixture
            def removed(self) -> list[datetime]:
                return select_copies_to_remove([LATEST], LATEST)

            def test_should_keep_it(self, removed: list[datetime]) -> None:
                assert removed == []

        class TestWhenTheCopyJustWrittenIsSeveralDaysOld:
            @pytest.fixture
            def removed(self) -> list[datetime]:
                return select_copies_to_remove([*COPIES_BEFORE_AN_OLD_COPY, AN_OLD_COPY], AN_OLD_COPY)

            def test_should_count_the_seven_days_before_its_own_day_since_the_rule_reads_no_clock(
                self, removed: list[datetime]
            ) -> None:
                assert removed == [COPY_EIGHT_DAYS_BEFORE_THE_OLD_COPY]

        class TestWhenTwoCopiesFallOnBothSidesOfMidnightInUtcButOnOneDayAtTheOffsetOfTheCopyJustWritten:
            @pytest.fixture
            def removed(self) -> list[datetime]:
                return select_copies_to_remove([BEFORE_MIDNIGHT_IN_UTC, AFTER_MIDNIGHT_IN_UTC, LATEST], LATEST)

            def test_should_keep_only_the_newer_since_a_day_is_the_owner_s(self, removed: list[datetime]) -> None:
                assert removed == [BEFORE_MIDNIGHT_IN_UTC]

        class TestWhenCopiesAreDatedAfterTheCopyJustWritten:
            @pytest.fixture
            def removed(self) -> list[datetime]:
                return select_copies_to_remove([LATEST, LATER_ON_THE_LATEST_DAY, ON_A_LATER_DAY], LATEST)

            def test_should_remove_only_them_so_that_a_clock_set_back_never_freezes_the_copies(
                self, removed: list[datetime]
            ) -> None:
                assert removed == [LATER_ON_THE_LATEST_DAY, ON_A_LATER_DAY]
