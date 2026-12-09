"""The checks for a copy of the database (application/database_copies.py), on the real adapters, a database and a
library in a temporary directory, on an event loop whose time each copy moves on as a slow copy would take it, beside a
wall clock that the copy moves too, as much or otherwise: the beat of the checks, and the warning of a check that takes
longer than the five minutes leave room for."""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePath
from typing import NamedTuple

import pytest

from scanmylib.adapters.filesystem.database_copy_folder import FilesystemDatabaseCopyFolder
from scanmylib.adapters.sqlite.database import Database
from scanmylib.adapters.sqlite.database_copier import SqliteDatabaseCopier
from scanmylib.application.database_copies import DatabaseCopies
from support import AdjustableClock, capturing_the_database_copies_log, select_messages

MOMENT = datetime(2026, 12, 10, 4, 15, 30, tzinfo=timezone(timedelta(hours=2)))
INTERVAL = timedelta(minutes=4)
#: What the interval leaves of the five minutes a change may take to reach a copy.
MARGIN = timedelta(minutes=1)
A_SECOND = timedelta(seconds=1)
#: A wall clock set back while a check runs, as a correction of the system's time does.
CLOCK_SET_BACK = -timedelta(hours=1)
#: A copy that takes all of the interval but this leaves the next check this long to start, if it starts on the beat.
WHAT_THE_COPY_LEAVES_OF_THE_INTERVAL = timedelta(milliseconds=50)
TIMEOUT_SECONDS = 20.0
POLL_SECONDS = 0.01
WRITE_COPY = SqliteDatabaseCopier.write_copy
READ_REVISION = SqliteDatabaseCopier.revision


class ChecksRun(NamedTuple):
    check_count: int
    warnings: list[str]


class SteppedEventLoop(asyncio.SelectorEventLoop):
    """So that a check lasts minutes on the loop's own time, on which the checks are timed, without a test waiting for
    them."""

    def __init__(self) -> None:
        super().__init__()
        self._skipped_seconds = 0.0

    def time(self) -> float:
        return super().time() + self._skipped_seconds

    def skip(self, duration: timedelta) -> None:
        self._skipped_seconds += duration.total_seconds()


def run_checks(
    directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    copy_duration: timedelta,
    wall_clock_change: timedelta,
    check_count: int,
) -> ChecksRun:
    clock = AdjustableClock(MOMENT)
    loop = SteppedEventLoop()
    revisions_read: list[int] = []

    def write_a_slow_copy(copier: SqliteDatabaseCopier, target: PurePath) -> None:
        WRITE_COPY(copier, target)
        loop.skip(copy_duration)
        clock.move_to(clock.now() + wall_clock_change)

    def read_and_count_the_revision(copier: SqliteDatabaseCopier) -> int:
        revision = READ_REVISION(copier)
        revisions_read.append(revision)
        return revision

    monkeypatch.setattr(SqliteDatabaseCopier, "write_copy", write_a_slow_copy)
    monkeypatch.setattr(SqliteDatabaseCopier, "revision", read_and_count_the_revision)
    folder = FilesystemDatabaseCopyFolder(directory / "library")
    (directory / "library").mkdir()

    async def check_until_done(copies: DatabaseCopies) -> int:
        deadline = time.monotonic() + TIMEOUT_SECONDS
        copies.start()
        while not (folder.list_copies() and len(revisions_read) >= check_count) and time.monotonic() < deadline:
            await asyncio.sleep(POLL_SECONDS)
        check_count_before_the_stop = len(revisions_read)
        await copies.aclose()
        return check_count_before_the_stop

    with closing(Database(directory / "scanmylib.db")) as database, capturing_the_database_copies_log() as records:
        copier = SqliteDatabaseCopier(database)
        copies = DatabaseCopies(copier, folder, clock, interval_seconds=INTERVAL.total_seconds())
        check_count_before_the_stop = asyncio.run(check_until_done(copies), loop_factory=lambda: loop)
    return ChecksRun(check_count_before_the_stop, select_messages(records, logging.WARNING))


class TestTheDatabaseCopies:
    class TestWhenACopyTakesMostOfTheInterval:
        @pytest.fixture
        def checks_run(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ChecksRun:
            copy_duration = INTERVAL - WHAT_THE_COPY_LEAVES_OF_THE_INTERVAL
            return run_checks(
                tmp_path, monkeypatch, copy_duration=copy_duration, wall_clock_change=copy_duration, check_count=2
            )

        def test_should_start_the_next_check_one_interval_after_the_start_of_the_one_before_not_after_the_copy(
            self, checks_run: ChecksRun
        ) -> None:
            assert checks_run.check_count == 2

    class TestWhenACheckTakesLongerThanWhatTheIntervalLeavesOfTheFiveMinutes:
        @pytest.fixture
        def checks_run(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ChecksRun:
            copy_duration = MARGIN + A_SECOND
            return run_checks(
                tmp_path, monkeypatch, copy_duration=copy_duration, wall_clock_change=copy_duration, check_count=1
            )

        def test_should_warn_that_a_change_may_take_longer_to_reach_a_copy_so_that_the_copies_falling_behind_show(
            self, checks_run: ChecksRun
        ) -> None:
            assert checks_run.warnings == [
                "a check for a copy of the database took 61 seconds, more than the 60 seconds that keep a change "
                "within 5 minutes of reaching a copy"
            ]

    class TestWhenTheWallClockIsSetBackDuringACheckThatTakesMostOfTheInterval:
        @pytest.fixture
        def checks_run(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ChecksRun:
            return run_checks(
                tmp_path,
                monkeypatch,
                copy_duration=INTERVAL - WHAT_THE_COPY_LEAVES_OF_THE_INTERVAL,
                wall_clock_change=CLOCK_SET_BACK,
                check_count=2,
            )

        def test_should_still_start_the_next_check_with_what_is_left_of_the_interval(
            self, checks_run: ChecksRun
        ) -> None:
            assert checks_run.check_count == 2

        def test_should_still_warn_of_the_check_s_duration_so_that_a_clock_set_back_never_hides_a_slow_check(
            self, checks_run: ChecksRun
        ) -> None:
            assert checks_run.warnings == [
                "a check for a copy of the database took 240 seconds, more than the 60 seconds that keep a change "
                "within 5 minutes of reaching a copy"
            ]

    class TestWhenACheckTakesLessThanWhatTheIntervalLeavesOfTheFiveMinutes:
        @pytest.fixture
        def checks_run(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ChecksRun:
            copy_duration = MARGIN - A_SECOND
            return run_checks(
                tmp_path, monkeypatch, copy_duration=copy_duration, wall_clock_change=copy_duration, check_count=1
            )

        def test_should_warn_of_nothing(self, checks_run: ChecksRun) -> None:
            assert checks_run.warnings == []
