"""The copies of the database in the library, through the HTTP API and on the disk: a change copied within an
interval and no copy while nothing changes, each copy whole and without web sessions, a copy that fails without
stopping the api nor leaving an unfinished copy, the last copy at the stop, the latest copy and one per day over the
seven days before it kept, a removal that fails warned of without another copy, and the copies of an earlier database
set aside when the api starts on a new one."""

from __future__ import annotations

import contextlib
import errno
import logging
import re
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path, PurePath
from typing import NamedTuple

import pytest
from fastapi.testclient import TestClient

from scanmylib.adapters.filesystem.database_copy_folder import FilesystemDatabaseCopyFolder
from scanmylib.adapters.sqlite.database_copier import SqliteDatabaseCopier
from scanmylib.app import create_app
from scanmylib.application.clock import Clock
from scanmylib.config import Settings
from scanmylib.devtools.fake_ocr import FakeOcrServer
from support import (
    AUTH,
    TOKEN,
    AdjustableClock,
    FixedClock,
    RunningApi,
    build_client,
    capturing_the_database_copies_log,
    capturing_the_earlier_database_copies_log,
    create_document,
    identify,
    preparing_settings,
    read_until,
    select_messages,
    serving_fake_ocr,
    wait_for,
)

COPIES_DIR = ".database-copies"
COPY_NAME = re.compile(r"scanmylib-\d{8}T\d{6}Z\.db")
SHORT_INTERVAL_SECONDS = 0.05
#: The promised delay: a change of a book reaches the copy within five minutes.
PROMISED_DELAY_SECONDS = 300.0
#: What a copy itself may take on top of the interval, with margin.
COPY_DURATION_MARGIN_SECONDS = 60.0
TITLE = "Example Book"
CHANGED_TITLE = "Example Book, Revised Edition"
CHANGE_COUNT = 30
#: Checks enough for a copy that a check took without a change to show.
CHECK_COUNT = 3
ASIDE_NAME = "unfinished-copy.partial"
PART_OF_A_COPY = b"the first pages of a copy"
REFUSED_REMOVAL = PermissionError(errno.EACCES, "the copy cannot be removed")
MOMENT = datetime(2026, 12, 10, 4, 15, 30, 250_000, tzinfo=timezone(timedelta(hours=2)))
A_DAY_LATER = MOMENT + timedelta(days=1)
COPY_AT_THE_MOMENT = "scanmylib-20261210T021530Z.db"
COPY_A_DAY_LATER = "scanmylib-20261211T021530Z.db"
EARLIER_COPIES_NAME = "earlier-20261210T021530Z"
#: Copies that a database whose state directory was lost left in the library.
EARLIER_DATABASE_COPIES = {
    "scanmylib-20261208T190000Z.db": b"a copy of the earlier database, two days old",
    "scanmylib-20261209T190000Z.db": b"a copy of the earlier database, a day old",
}
MOMENT_DAY = datetime(2026, 12, 10, tzinfo=MOMENT.tzinfo)
SEEDED_DAY_COUNT = 10
RETAINED_DAY_COUNT = 7
FOREIGN_NAME = "notes.txt"


def name_copy(taken_at: datetime) -> str:
    return f"scanmylib-{taken_at.astimezone(UTC):%Y%m%dT%H%M%SZ}.db"


def name_copy_of_a_day_before(day_count: int, hour: int) -> str:
    return name_copy(MOMENT_DAY - timedelta(days=day_count) + timedelta(hours=hour))


EARLIER_COPY_OF_THE_MOMENT_DAY = name_copy(MOMENT_DAY + timedelta(hours=3))
MORNING_COPIES = [name_copy_of_a_day_before(day_count, 8) for day_count in range(1, SEEDED_DAY_COUNT + 1)]
EVENING_COPIES = [name_copy_of_a_day_before(day_count, 20) for day_count in range(1, SEEDED_DAY_COUNT + 1)]
EVENING_COPIES_OF_THE_SEVEN_DAYS_BEFORE = EVENING_COPIES[:RETAINED_DAY_COUNT]
STUCK_COPY_MOMENT = MOMENT_DAY - timedelta(days=SEEDED_DAY_COUNT) + timedelta(hours=8)
STUCK_COPY = name_copy(STUCK_COPY_MOMENT)
#: A day younger than the stuck copy, so that the retention comes to it after the stuck one.
NEXT_OLD_COPY = name_copy(STUCK_COPY_MOMENT + timedelta(days=1))
REMOVE_A_COPY = FilesystemDatabaseCopyFolder.remove


class CopyReading(NamedTuple):
    titles: list[str]
    session_count: int
    integrity: str


def change_title(api: RunningApi, document_id: str, title: str) -> None:
    api.client.patch(f"/api/documents/{document_id}", json={"title": title}, headers=AUTH).raise_for_status()


@contextmanager
def running_api_copying_every(
    directory: Path, interval_seconds: float, clock: Clock | None = None
) -> Iterator[RunningApi]:
    with preparing_settings(directory) as prepared, serving_fake_ocr(prepared.ocr_socket) as fake_ocr:
        settings = replace(prepared, database_copy_interval_seconds=interval_seconds)
        with build_client(settings, clock) as client:
            yield RunningApi(client, fake_ocr, settings)


def start_and_stop_the_api_at(directory: Path, moment: datetime) -> None:
    # The api copies once at least, at its first check or else at the stop, which waits for a copy in progress: the
    # folder holds that copy, pruned, once the api has stopped.
    with running_api_copying_every(directory, Settings().database_copy_interval_seconds, FixedClock(moment)):
        pass


def seed_earlier_database_copies(library: Path) -> None:
    folder = library / COPIES_DIR
    folder.mkdir(parents=True)
    for name, copy_bytes in EARLIER_DATABASE_COPIES.items():
        (folder / name).write_bytes(copy_bytes)


def read_files(folder: Path) -> dict[str, bytes]:
    return {name.name: name.read_bytes() for name in folder.iterdir()}


def list_copy_names(library: Path) -> list[str]:
    return [copy.name for copy in list_copies(library)]


def list_copies(library: Path) -> list[Path]:
    folder = library / COPIES_DIR
    if not folder.is_dir():
        return []
    return sorted(name for name in folder.iterdir() if COPY_NAME.fullmatch(name.name))


def read_copy(copy_bytes: bytes) -> CopyReading:
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.deserialize(copy_bytes)
        return CopyReading(
            titles=[row[0] for row in connection.execute("SELECT title FROM documents ORDER BY title")],
            session_count=connection.execute("SELECT count(*) FROM sessions").fetchone()[0],
            integrity=connection.execute("PRAGMA integrity_check").fetchone()[0],
        )


def read_copy_files(library: Path) -> dict[str, bytes]:
    copy_files: dict[str, bytes] = {}
    for copy in list_copies(library):
        # A copy listed may be gone before it is read, removed by the retention once a newer one of its day is kept.
        with contextlib.suppress(FileNotFoundError):
            copy_files[copy.name] = copy.read_bytes()
    return copy_files


def read_latest_copy(library: Path) -> CopyReading | None:
    copy_files = read_copy_files(library)
    return read_copy(copy_files[max(copy_files)]) if copy_files else None


def holds_title(reading: CopyReading | None, title: str) -> bool:
    return reading is not None and title in reading.titles


def identify_copies(library: Path) -> dict[str, tuple[int, int]]:
    copies: dict[str, tuple[int, int]] = {}
    for copy in list_copies(library):
        # A copy listed may be gone before it is read, replaced by a copy of the same second.
        with contextlib.suppress(FileNotFoundError):
            copies[copy.name] = identify(copy)
    return copies


def list_names(folder: Path) -> list[str]:
    return sorted(name.name for name in folder.iterdir())


@contextmanager
def counting_the_checks() -> Iterator[list[int]]:
    revisions_read: list[int] = []
    read_revision = SqliteDatabaseCopier.revision

    def read_and_record_the_revision(copier: SqliteDatabaseCopier) -> int:
        revision = read_revision(copier)
        revisions_read.append(revision)
        return revision

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(SqliteDatabaseCopier, "revision", read_and_record_the_revision)
        yield revisions_read


def wait_for_checks(revisions_read: list[int], check_count: int) -> None:
    first_check_count = len(revisions_read)
    wait_for(lambda: len(revisions_read) >= first_check_count + check_count)


def write_part_of_a_copy_then_fail(copier: SqliteDatabaseCopier, target: PurePath) -> None:
    Path(target).write_bytes(PART_OF_A_COPY)
    raise OSError(errno.ENOSPC, "no space left on the device")


def refuse_to_remove_the_stuck_copy(folder: FilesystemDatabaseCopyFolder, taken_at: datetime) -> None:
    if name_copy(taken_at) == STUCK_COPY:
        raise REFUSED_REMOVAL
    REMOVE_A_COPY(folder, taken_at)


def count_live_sessions(settings: Settings) -> int:
    with closing(sqlite3.connect(settings.db_path)) as connection:
        count: int = connection.execute("SELECT count(*) FROM sessions").fetchone()[0]
        return count


class SessionCounts(NamedTuple):
    live_database: int
    latest_copy: int | None


class StopAfterAChange(NamedTuple):
    infos: list[str]
    latest_copy: Path


class UnchangedDatabase(NamedTuple):
    copies_before: dict[str, tuple[int, int]]
    copies_while_unchanged: dict[str, tuple[int, int]]
    copies_after_a_change: dict[str, tuple[int, int]]


class FailedStartedCopy(NamedTuple):
    names_before: list[str]
    names_after: list[str]


class FailedRetention(NamedTuple):
    warnings: list[str]
    names_once_it_failed: list[str]
    names_after_the_checks: list[str]


class FailedCopies(NamedTuple):
    answer_status: int
    warnings: list[str]
    copy_names_once_the_file_is_gone: list[str]


class StartOnANewDatabase(NamedTuple):
    earlier_copies_folder: Path
    earlier_files: dict[str, bytes]
    top_level_copy_names: list[str]
    warnings: list[str]


class RefusedSetAside(NamedTuple):
    start_the_api: Callable[[], object]
    settings: Settings
    in_the_way: Path


class StartAfterARefusedSetAside(NamedTuple):
    earlier_files: dict[str, bytes]
    top_level_copy_names: list[str]


class RestartOnAnExistingDatabase(NamedTuple):
    names_in_the_folder: list[str]
    warnings: list[str]


class TestTheCopiesOfTheDatabase:
    class TestWhenABookIsChangedThroughTheHttpApi:
        @pytest.fixture(scope="class")
        @classmethod
        def latest_copy(cls, tmp_path_factory: pytest.TempPathFactory) -> CopyReading | None:
            with running_api_copying_every(tmp_path_factory.mktemp("api"), SHORT_INTERVAL_SECONDS) as api:
                document_id = create_document(api.client, TITLE)
                change_title(api, document_id, CHANGED_TITLE)
                return read_until(
                    lambda: read_latest_copy(api.settings.library_dir),
                    lambda reading: holds_title(reading, CHANGED_TITLE),
                )

        def test_should_reach_a_copy_in_the_library_within_an_interval(self, latest_copy: CopyReading | None) -> None:
            assert latest_copy is not None and latest_copy.titles == [CHANGED_TITLE]

    class TestWhenTheDatabaseIsUnchangedBetweenChecks:
        @pytest.fixture(scope="class")
        @classmethod
        def unchanged_database(cls, tmp_path_factory: pytest.TempPathFactory) -> UnchangedDatabase:
            with (
                counting_the_checks() as revisions_read,
                running_api_copying_every(tmp_path_factory.mktemp("api"), SHORT_INTERVAL_SECONDS) as api,
            ):
                library = api.settings.library_dir
                wait_for(lambda: list_copies(library))
                wait_for_checks(revisions_read, CHECK_COUNT)
                copies_before = identify_copies(library)
                wait_for_checks(revisions_read, CHECK_COUNT)
                copies_while_unchanged = identify_copies(library)
                create_document(api.client, TITLE)
                copies_after_a_change = read_until(
                    lambda: identify_copies(library), lambda copies: copies != copies_while_unchanged
                )
            return UnchangedDatabase(copies_before, copies_while_unchanged, copies_after_a_change)

        def test_should_take_no_copy_so_that_a_sync_tool_has_nothing_new_to_upload(
            self, unchanged_database: UnchangedDatabase
        ) -> None:
            assert unchanged_database.copies_while_unchanged == unchanged_database.copies_before

        def test_should_take_a_new_copy_once_the_database_changes(self, unchanged_database: UnchangedDatabase) -> None:
            copies_before = set(unchanged_database.copies_before.items())
            assert set(unchanged_database.copies_after_a_change.items()) - copies_before != set()

    class TestWhenTheIntervalIsTheDefaultOne:
        def test_should_leave_room_for_a_copy_s_duration_within_the_five_minutes_a_change_may_take_to_reach_a_copy(
            self,
        ) -> None:
            assert Settings().database_copy_interval_seconds + COPY_DURATION_MARGIN_SECONDS <= PROMISED_DELAY_SECONDS

    class TestWhenCopiesAreTakenWhileTheApiWrites:
        @pytest.fixture(scope="class")
        @classmethod
        def integrity_checks(cls, tmp_path_factory: pytest.TempPathFactory) -> list[str]:
            with running_api_copying_every(tmp_path_factory.mktemp("api"), SHORT_INTERVAL_SECONDS) as api:
                document_id = create_document(api.client, TITLE)
                copies_read: dict[str, bytes] = {}
                for change in range(CHANGE_COUNT):
                    change_title(api, document_id, f"{TITLE}, change {change}")
                    copies_read.update(read_copy_files(api.settings.library_dir))
                    time.sleep(SHORT_INTERVAL_SECONDS / 2)
                last_title = f"{TITLE}, change {CHANGE_COUNT - 1}"
                read_until(
                    lambda: read_latest_copy(api.settings.library_dir), lambda reading: holds_title(reading, last_title)
                )
                copies_read.update(read_copy_files(api.settings.library_dir))
            return [read_copy(copy_bytes).integrity for copy_bytes in copies_read.values()]

        def test_should_find_each_copy_whole(self, integrity_checks: list[str]) -> None:
            failed_checks = [check for check in integrity_checks if check != "ok"]
            assert failed_checks == []
            assert len(integrity_checks) > 0

    class TestWhenAWebSessionIsOpen:
        @pytest.fixture(scope="class")
        @classmethod
        def session_counts(cls, tmp_path_factory: pytest.TempPathFactory) -> SessionCounts:
            with running_api_copying_every(tmp_path_factory.mktemp("api"), SHORT_INTERVAL_SECONDS) as api:
                api.client.post("/api/session", json={"token": TOKEN}).raise_for_status()
                document_id = create_document(api.client, TITLE)
                change_title(api, document_id, CHANGED_TITLE)
                latest_copy = read_until(
                    lambda: read_latest_copy(api.settings.library_dir),
                    lambda reading: holds_title(reading, CHANGED_TITLE),
                )
                return SessionCounts(
                    count_live_sessions(api.settings), None if latest_copy is None else latest_copy.session_count
                )

        def test_should_hold_it_in_the_database_of_the_running_api(self, session_counts: SessionCounts) -> None:
            assert session_counts.live_database == 1

        def test_should_leave_it_out_of_the_copy_so_that_it_never_travels_with_the_library(
            self, session_counts: SessionCounts
        ) -> None:
            assert session_counts.latest_copy == 0

    class TestWhenTheApiStops:
        class TestWhenTheDatabaseChangedSinceItsLastCopy:
            @pytest.fixture(scope="class")
            @classmethod
            def stop(cls, tmp_path_factory: pytest.TempPathFactory) -> StopAfterAChange:
                with (
                    capturing_the_database_copies_log() as records,
                    running_api_copying_every(
                        tmp_path_factory.mktemp("api"), Settings().database_copy_interval_seconds
                    ) as api,
                ):
                    library = api.settings.library_dir
                    wait_for(lambda: list_copies(library))
                    create_document(api.client, TITLE)
                return StopAfterAChange(select_messages(records, logging.INFO), list_copies(library)[-1])

            def test_should_name_the_last_copy_in_the_log_so_that_the_owner_sees_it_complete_before_moving_the_library(
                self, stop: StopAfterAChange
            ) -> None:
                assert stop.infos == [f"the database was copied into the library at the stop: {stop.latest_copy}"]

        class TestWhenTheDatabaseIsUnchangedSinceItsLastCopy:
            @pytest.fixture(scope="class")
            @classmethod
            def infos(cls, tmp_path_factory: pytest.TempPathFactory) -> list[str]:
                with (
                    capturing_the_database_copies_log() as records,
                    counting_the_checks() as revisions_read,
                    running_api_copying_every(tmp_path_factory.mktemp("api"), SHORT_INTERVAL_SECONDS) as api,
                ):
                    wait_for(lambda: list_copies(api.settings.library_dir))
                    wait_for_checks(revisions_read, CHECK_COUNT)
                return select_messages(records, logging.INFO)

            def test_should_say_so_in_the_log_so_that_the_owner_knows_the_latest_copy_holds_every_change(
                self, infos: list[str]
            ) -> None:
                assert infos == [
                    "the database is unchanged at the stop since its last copy into the library, the latest there"
                ]

    class TestWhenAFileStandsAtTheNameOfTheFolderOfTheCopies:
        @pytest.fixture(scope="class")
        @classmethod
        def failed_copies(cls, tmp_path_factory: pytest.TempPathFactory) -> FailedCopies:
            directory = tmp_path_factory.mktemp("api")
            in_the_way = directory / "library" / COPIES_DIR
            in_the_way.parent.mkdir()
            in_the_way.write_text("a file of someone else\n", encoding="utf-8")
            with capturing_the_database_copies_log() as records:
                with running_api_copying_every(directory, SHORT_INTERVAL_SECONDS) as api:
                    warnings = wait_for(lambda: select_messages(records, logging.WARNING))
                    answer_status = api.client.get("/api/documents", headers=AUTH).status_code
                    in_the_way.unlink()
                    copies = wait_for(lambda: list_copies(api.settings.library_dir))
            return FailedCopies(answer_status, warnings, [copy.name for copy in copies])

        def test_should_keep_the_api_answering(self, failed_copies: FailedCopies) -> None:
            assert failed_copies.answer_status == 200

        def test_should_warn_with_what_failed(self, failed_copies: FailedCopies) -> None:
            assert "a symbolic link or a file stands at the name" in failed_copies.warnings[0]

        def test_should_copy_at_a_later_check_once_the_folder_can_be_made(self, failed_copies: FailedCopies) -> None:
            assert len(failed_copies.copy_names_once_the_file_is_gone) == 1

    class TestWhenACopyFailsOnceItHasStarted:
        @pytest.fixture(scope="class")
        @classmethod
        def failed_copy(cls, tmp_path_factory: pytest.TempPathFactory) -> FailedStartedCopy:
            directory = tmp_path_factory.mktemp("api")
            copies_folder = directory / "library" / COPIES_DIR
            start_and_stop_the_api_at(directory, MOMENT)
            for name in [EARLIER_COPY_OF_THE_MOMENT_DAY, *MORNING_COPIES, *EVENING_COPIES]:
                (copies_folder / name).write_bytes(b"a copy seeded in the library")
            names_before = list_names(copies_folder)
            with (
                capturing_the_database_copies_log() as records,
                pytest.MonkeyPatch.context() as patch,
            ):
                patch.setattr(SqliteDatabaseCopier, "write_copy", write_part_of_a_copy_then_fail)
                with running_api_copying_every(directory, SHORT_INTERVAL_SECONDS, FixedClock(MOMENT)):
                    wait_for(lambda: select_messages(records, logging.WARNING))
            return FailedStartedCopy(names_before, list_names(copies_folder))

        def test_should_leave_no_unfinished_copy_behind(self, failed_copy: FailedStartedCopy) -> None:
            assert ASIDE_NAME not in failed_copy.names_after

        def test_should_remove_none_of_the_copies_already_taken_since_no_new_copy_holds_what_they_hold(
            self, failed_copy: FailedStartedCopy
        ) -> None:
            assert failed_copy.names_after == failed_copy.names_before

    class TestWhenTheRetentionFailsToRemoveACopy:
        @pytest.fixture(scope="class")
        @classmethod
        def failed_retention(cls, tmp_path_factory: pytest.TempPathFactory) -> FailedRetention:
            directory = tmp_path_factory.mktemp("api")
            copies_folder = directory / "library" / COPIES_DIR
            start_and_stop_the_api_at(directory, MOMENT)
            for name in [STUCK_COPY, NEXT_OLD_COPY]:
                (copies_folder / name).write_bytes(b"a copy seeded in the library")
            clock = AdjustableClock(A_DAY_LATER)
            with (
                capturing_the_database_copies_log() as records,
                counting_the_checks() as revisions_read,
                pytest.MonkeyPatch.context() as patch,
            ):
                patch.setattr(FilesystemDatabaseCopyFolder, "remove", refuse_to_remove_the_stuck_copy)
                with running_api_copying_every(directory, SHORT_INTERVAL_SECONDS, clock):
                    wait_for(lambda: select_messages(records, logging.WARNING))
                    # The next check starts once the retention that warned has gone through every copy.
                    wait_for_checks(revisions_read, 1)
                    names_once_it_failed = list_names(copies_folder)
                    clock.move_to(A_DAY_LATER + timedelta(hours=1))
                    wait_for_checks(revisions_read, CHECK_COUNT)
                    names_after_the_checks = list_names(copies_folder)
                return FailedRetention(
                    warnings=select_messages(records, logging.WARNING),
                    names_once_it_failed=names_once_it_failed,
                    names_after_the_checks=names_after_the_checks,
                )

        def test_should_warn_of_the_copy_that_could_not_be_removed_rather_than_of_the_copy_taken(
            self, failed_retention: FailedRetention
        ) -> None:
            stuck_moment = STUCK_COPY_MOMENT.astimezone(UTC).isoformat()
            assert failed_retention.warnings == [
                f"cannot remove the copy of the database taken at {stuck_moment}: {REFUSED_REMOVAL}"
            ]

        def test_should_still_remove_the_copies_after_it_so_that_one_stuck_copy_never_keeps_the_others(
            self, failed_retention: FailedRetention
        ) -> None:
            old_copies_left = [
                name for name in failed_retention.names_once_it_failed if name in {STUCK_COPY, NEXT_OLD_COPY}
            ]
            assert old_copies_left == [STUCK_COPY]

        def test_should_take_no_other_copy_while_the_database_is_unchanged_so_that_the_copies_never_pile_up(
            self, failed_retention: FailedRetention
        ) -> None:
            assert failed_retention.names_after_the_checks == failed_retention.names_once_it_failed

    class TestWhenTheApiStopsAfterAChange:
        @pytest.fixture(scope="class")
        @classmethod
        def latest_copy(cls, tmp_path_factory: pytest.TempPathFactory) -> CopyReading | None:
            with running_api_copying_every(
                tmp_path_factory.mktemp("api"), Settings().database_copy_interval_seconds
            ) as api:
                wait_for(lambda: list_copies(api.settings.library_dir))
                document_id = create_document(api.client, TITLE)
                change_title(api, document_id, CHANGED_TITLE)
                library = api.settings.library_dir
            return read_latest_copy(library)

        def test_should_take_a_last_copy_that_holds_the_change_so_that_the_library_can_move_at_once(
            self, latest_copy: CopyReading | None
        ) -> None:
            assert latest_copy is not None and latest_copy.titles == [CHANGED_TITLE]

    class TestWhenTheLibraryHoldsCopiesOverMoreThanSevenDays:
        @pytest.fixture(scope="class")
        @classmethod
        def names_in_the_folder(cls, tmp_path_factory: pytest.TempPathFactory) -> list[str]:
            directory = tmp_path_factory.mktemp("api")
            copies_folder = directory / "library" / COPIES_DIR
            start_and_stop_the_api_at(directory, MOMENT)
            for name in [EARLIER_COPY_OF_THE_MOMENT_DAY, *MORNING_COPIES, *EVENING_COPIES, FOREIGN_NAME]:
                (copies_folder / name).write_bytes(b"a copy seeded in the library")
            start_and_stop_the_api_at(directory, MOMENT)
            return sorted(name.name for name in copies_folder.iterdir())

        def test_should_keep_the_copy_just_written_and_the_newest_of_each_of_the_seven_days_before_and_nothing_else(
            self, names_in_the_folder: list[str]
        ) -> None:
            assert names_in_the_folder == sorted(
                [COPY_AT_THE_MOMENT, *EVENING_COPIES_OF_THE_SEVEN_DAYS_BEFORE, FOREIGN_NAME]
            )

    class TestWhenTheApiStartsOnANewDatabaseWhileTheLibraryHoldsCopies:
        @pytest.fixture(scope="class")
        @classmethod
        def start(cls, tmp_path_factory: pytest.TempPathFactory) -> StartOnANewDatabase:
            directory = tmp_path_factory.mktemp("api")
            seed_earlier_database_copies(directory / "library")
            with (
                capturing_the_earlier_database_copies_log() as records,
                running_api_copying_every(
                    directory, Settings().database_copy_interval_seconds, FixedClock(MOMENT)
                ) as api,
            ):
                top_level_copy_names = [copy.name for copy in wait_for(lambda: list_copies(api.settings.library_dir))]
                earlier_copies_folder = api.settings.library_dir / COPIES_DIR / EARLIER_COPIES_NAME
                return StartOnANewDatabase(
                    earlier_copies_folder=earlier_copies_folder,
                    earlier_files=read_files(earlier_copies_folder),
                    top_level_copy_names=top_level_copy_names,
                    warnings=select_messages(records, logging.WARNING),
                )

        def test_should_set_the_earlier_database_s_copies_aside_untouched_so_that_the_new_one_never_replaces_them(
            self, start: StartOnANewDatabase
        ) -> None:
            assert start.earlier_files == EARLIER_DATABASE_COPIES

        def test_should_warn_with_the_folder_they_were_moved_to(self, start: StartOnANewDatabase) -> None:
            assert start.warnings == [f"the copies of an earlier database were moved to {start.earlier_copies_folder}"]

        def test_should_copy_the_new_database_at_the_top_level(self, start: StartOnANewDatabase) -> None:
            assert start.top_level_copy_names == [COPY_AT_THE_MOMENT]

    class TestWhenTheEarlierDatabaseSCopiesCannotBeSetAside:
        @pytest.fixture
        def refused_set_aside(self, settings: Settings) -> RefusedSetAside:
            seed_earlier_database_copies(settings.library_dir)
            in_the_way = settings.library_dir / COPIES_DIR / EARLIER_COPIES_NAME
            in_the_way.write_text("a file of someone else\n", encoding="utf-8")
            return RefusedSetAside(
                start_the_api=TestClient(create_app(settings, FixedClock(MOMENT))).__enter__,
                settings=settings,
                in_the_way=in_the_way,
            )

        def test_should_refuse_to_start(self, refused_set_aside: RefusedSetAside) -> None:
            with pytest.raises(FileExistsError, match=EARLIER_COPIES_NAME):
                refused_set_aside.start_the_api()

        class TestWhenTheStartHasFailed:
            @pytest.fixture(autouse=True)
            def fail_to_start(self, refused_set_aside: RefusedSetAside) -> None:
                with contextlib.suppress(FileExistsError):
                    refused_set_aside.start_the_api()

            def test_should_create_no_database_so_that_the_next_start_tries_again(
                self, refused_set_aside: RefusedSetAside
            ) -> None:
                assert not refused_set_aside.settings.db_path.exists()

            def test_should_leave_the_earlier_copies_at_the_top_level(self, refused_set_aside: RefusedSetAside) -> None:
                assert list_copy_names(refused_set_aside.settings.library_dir) == sorted(EARLIER_DATABASE_COPIES)

            class TestWhenTheApiStartsAgainOnceTheNameIsFree:
                @pytest.fixture
                def start(
                    self, refused_set_aside: RefusedSetAside, fake_ocr: FakeOcrServer
                ) -> StartAfterARefusedSetAside:
                    refused_set_aside.in_the_way.unlink()
                    settings = refused_set_aside.settings
                    with build_client(settings, FixedClock(MOMENT)):
                        top_level_copy_names = [
                            copy.name for copy in wait_for(lambda: list_copies(settings.library_dir))
                        ]
                    return StartAfterARefusedSetAside(
                        earlier_files=read_files(refused_set_aside.in_the_way),
                        top_level_copy_names=top_level_copy_names,
                    )

                def test_should_set_the_earlier_copies_aside(self, start: StartAfterARefusedSetAside) -> None:
                    assert start.earlier_files == EARLIER_DATABASE_COPIES

                def test_should_leave_only_the_new_database_s_copy_at_the_top_level(
                    self, start: StartAfterARefusedSetAside
                ) -> None:
                    assert start.top_level_copy_names == [COPY_AT_THE_MOMENT]

    class TestWhenTheApiStartsAgainOnTheDatabaseItCreated:
        @pytest.fixture(scope="class")
        @classmethod
        def restart(cls, tmp_path_factory: pytest.TempPathFactory) -> RestartOnAnExistingDatabase:
            directory = tmp_path_factory.mktemp("api")
            default_interval_seconds = Settings().database_copy_interval_seconds
            with running_api_copying_every(directory, default_interval_seconds, FixedClock(MOMENT)) as api:
                wait_for(lambda: list_copies(api.settings.library_dir))
            with (
                capturing_the_earlier_database_copies_log() as set_aside_records,
                capturing_the_database_copies_log() as copy_records,
                running_api_copying_every(directory, default_interval_seconds, FixedClock(A_DAY_LATER)) as api,
            ):
                copies_folder = api.settings.library_dir / COPIES_DIR
                wait_for(lambda: len(list_copies(api.settings.library_dir)) == 2)
                return RestartOnAnExistingDatabase(
                    names_in_the_folder=sorted(name.name for name in copies_folder.iterdir()),
                    warnings=select_messages([*set_aside_records, *copy_records], logging.WARNING),
                )

        def test_should_keep_the_first_run_s_copy_at_the_top_level_beside_the_new_one(
            self, restart: RestartOnAnExistingDatabase
        ) -> None:
            assert restart.names_in_the_folder == [COPY_AT_THE_MOMENT, COPY_A_DAY_LATER]

        def test_should_set_nothing_aside_and_warn_of_nothing(self, restart: RestartOnAnExistingDatabase) -> None:
            assert restart.warnings == []
