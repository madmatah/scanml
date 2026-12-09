"""The copies of the database in the library, through the HTTP API and on the disk: a change copied within an
interval and no copy while nothing changes, each copy whole and without web sessions, a copy that fails without
stopping the api nor leaving an unfinished copy, and the last copy at the stop."""

from __future__ import annotations

import contextlib
import errno
import logging
import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path, PurePath
from typing import NamedTuple

import pytest

from scanmylib.adapters.sqlite.database_copier import SqliteDatabaseCopier
from scanmylib.config import Settings
from support import (
    AUTH,
    TOKEN,
    RunningApi,
    build_client,
    capturing_the_database_copies_log,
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


class CopyReading(NamedTuple):
    titles: list[str]
    session_count: int
    integrity: str


def change_title(api: RunningApi, document_id: str, title: str) -> None:
    api.client.patch(f"/api/documents/{document_id}", json={"title": title}, headers=AUTH).raise_for_status()


@contextmanager
def running_api_copying_every(directory: Path, interval_seconds: float) -> Iterator[RunningApi]:
    with preparing_settings(directory) as prepared, serving_fake_ocr(prepared.ocr_socket) as fake_ocr:
        settings = replace(prepared, database_copy_interval_seconds=interval_seconds)
        with build_client(settings) as client:
            yield RunningApi(client, fake_ocr, settings)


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


def read_latest_copy(library: Path) -> CopyReading | None:
    copies = list_copies(library)
    return read_copy(copies[-1].read_bytes()) if copies else None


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


class FailedCopies(NamedTuple):
    answer_status: int
    warnings: list[str]
    copy_names_once_the_file_is_gone: list[str]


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
                    copies_read.update((copy.name, copy.read_bytes()) for copy in list_copies(api.settings.library_dir))
                    time.sleep(SHORT_INTERVAL_SECONDS / 2)
                last_title = f"{TITLE}, change {CHANGE_COUNT - 1}"
                read_until(
                    lambda: read_latest_copy(api.settings.library_dir), lambda reading: holds_title(reading, last_title)
                )
                copies_read.update((copy.name, copy.read_bytes()) for copy in list_copies(api.settings.library_dir))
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
            with running_api_copying_every(directory, SHORT_INTERVAL_SECONDS) as api:
                wait_for(lambda: list_copies(api.settings.library_dir))
            names_before = list_names(copies_folder)
            with (
                capturing_the_database_copies_log() as records,
                pytest.MonkeyPatch.context() as patch,
            ):
                patch.setattr(SqliteDatabaseCopier, "write_copy", write_part_of_a_copy_then_fail)
                with running_api_copying_every(directory, SHORT_INTERVAL_SECONDS):
                    wait_for(lambda: select_messages(records, logging.WARNING))
            return FailedStartedCopy(names_before, list_names(copies_folder))

        def test_should_leave_no_unfinished_copy_behind(self, failed_copy: FailedStartedCopy) -> None:
            assert ASIDE_NAME not in failed_copy.names_after

        def test_should_leave_the_copies_already_taken_as_they_were(self, failed_copy: FailedStartedCopy) -> None:
            assert failed_copy.names_after == failed_copy.names_before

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
