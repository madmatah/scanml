"""The copy of the SQLite database (adapters/sqlite/database_copier.py): a consistent snapshot, without web sessions,
that reaches its target finished and leaves nothing else, neither beside it nor in the state directory."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple

import pytest

from scanmylib.adapters.sqlite.catalog import SqliteCatalog
from scanmylib.adapters.sqlite.database import SCHEMA_VERSION, Database
from scanmylib.adapters.sqlite.database_copier import SqliteDatabaseCopier
from scanmylib.adapters.sqlite.web_sessions import SqliteWebSessions
from scanmylib.domain.documents import NewDocument

DOCUMENT_ID = "6f1c0000-0000-4000-8000-000000000001"
OTHER_DOCUMENT_ID = "6f1c0000-0000-4000-8000-000000000002"
TITLE = "Example Book"
UNCOMMITTED_TITLE = "A Title Not Yet Committed"
NEW_DOCUMENT = NewDocument(TITLE, "Jane Doe", "book", "", False)
OTHER_DOCUMENT = NewDocument("Another Example Book", "John Doe", "book", "", False)
CREATED_AT = datetime(2026, 12, 10, 3, 15, tzinfo=timezone(timedelta(hours=2)))
SESSION_ID_HASH = "5e55104d" * 8
TOKEN_FINGERPRINT = "f1n9e9p1" * 8
DATABASE_NAME = "scanmylib.db"
SCRATCH_NAME = f"{DATABASE_NAME}.copy-scratch"
COPY_NAME = "scanmylib-20261210T011500Z.db"
#: Bytes 18 and 19 of a database's header: 1 for a rollback journal, 2 for WAL (https://www.sqlite.org/fileformat.html).
ROLLBACK_JOURNAL_FORMAT = b"\x01\x01"
LEFTOVER_TABLE = "leftover"


class CopyContents(NamedTuple):
    titles: list[str]
    table_names: set[str]
    session_count: int
    integrity: str
    user_version: int
    format_bytes: bytes
    holds_the_session_id_hash: bool


@dataclass(frozen=True)
class WrittenCopy:
    contents: CopyContents
    names_beside_the_copy: list[str]
    state_names_before: set[str]
    state_names_after: set[str]


def read_copy(copy: Path) -> CopyContents:
    copy_bytes = copy.read_bytes()
    with closing(sqlite3.connect(f"{copy.as_uri()}?mode=ro", uri=True)) as connection:
        return CopyContents(
            titles=[row[0] for row in connection.execute("SELECT title FROM documents ORDER BY title")],
            table_names={row[0] for row in connection.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")},
            session_count=connection.execute("SELECT count(*) FROM sessions").fetchone()[0],
            integrity=connection.execute("PRAGMA integrity_check").fetchone()[0],
            user_version=connection.execute("PRAGMA user_version").fetchone()[0],
            format_bytes=copy_bytes[18:20],
            holds_the_session_id_hash=SESSION_ID_HASH.encode() in copy_bytes,
        )


def write_and_read_copy(copier: SqliteDatabaseCopier, state_directory: Path, copies_folder: Path) -> WrittenCopy:
    state_names_before = {name.name for name in state_directory.iterdir()}
    copy = copies_folder / COPY_NAME
    copier.write_copy(copy)
    return WrittenCopy(
        contents=read_copy(copy),
        names_beside_the_copy=sorted(name.name for name in copies_folder.iterdir()),
        state_names_before=state_names_before,
        state_names_after={name.name for name in state_directory.iterdir()},
    )


def leave_a_crashed_scratch_file(scratch: Path) -> None:
    log = scratch.with_name(f"{scratch.name}-wal")
    with closing(sqlite3.connect(scratch, isolation_level=None)) as connection:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("CREATE TABLE leftover (content TEXT)")
        connection.execute("INSERT INTO leftover VALUES ('from a crashed copy')")
        scratch_bytes = scratch.read_bytes()
        log_bytes = log.read_bytes()
    scratch.write_bytes(scratch_bytes)
    log.write_bytes(log_bytes)


class TestTheSqliteDatabaseCopier:
    @pytest.fixture
    def state_directory(self, tmp_path: Path) -> Path:
        return tmp_path / "state"

    @pytest.fixture
    def copies_folder(self, tmp_path: Path) -> Path:
        folder = tmp_path / "library" / ".database-copies"
        folder.mkdir(parents=True)
        return folder

    @pytest.fixture
    def database(self, state_directory: Path) -> Iterator[Database]:
        with closing(Database(state_directory / DATABASE_NAME)) as database:
            SqliteCatalog(database).add_document(DOCUMENT_ID, "example-book", NEW_DOCUMENT, CREATED_AT)
            SqliteWebSessions(database).add(SESSION_ID_HASH, TOKEN_FINGERPRINT, CREATED_AT, CREATED_AT)
            yield database

    class TestTheWriteCopyMethod:
        class TestWhenTheDatabaseHoldsADocumentAndAWebSession:
            @pytest.fixture
            def written_copy(self, database: Database, state_directory: Path, copies_folder: Path) -> WrittenCopy:
                return write_and_read_copy(SqliteDatabaseCopier(database), state_directory, copies_folder)

            def test_should_hold_the_committed_document(self, written_copy: WrittenCopy) -> None:
                assert written_copy.contents.titles == [TITLE]

            def test_should_hold_no_web_session_so_that_the_sessions_never_travel_with_the_library(
                self, written_copy: WrittenCopy
            ) -> None:
                assert written_copy.contents.session_count == 0

            def test_should_hold_no_byte_of_a_session_s_id_hash_so_that_no_freed_page_keeps_one(
                self, written_copy: WrittenCopy
            ) -> None:
                assert not written_copy.contents.holds_the_session_id_hash

            def test_should_pass_its_integrity_check(self, written_copy: WrittenCopy) -> None:
                assert written_copy.contents.integrity == "ok"

            def test_should_keep_the_schema_version_so_that_a_restore_knows_what_it_opens(
                self, written_copy: WrittenCopy
            ) -> None:
                assert written_copy.contents.user_version == SCHEMA_VERSION

            def test_should_be_one_standalone_file_that_needs_no_log_beside_it(self, written_copy: WrittenCopy) -> None:
                assert written_copy.contents.format_bytes == ROLLBACK_JOURNAL_FORMAT

            def test_should_write_nothing_but_the_copy_in_its_folder_so_that_no_unfinished_database_reaches_the_library(
                self, written_copy: WrittenCopy
            ) -> None:
                assert written_copy.names_beside_the_copy == [COPY_NAME]

            def test_should_leave_nothing_of_its_own_in_the_state_directory(self, written_copy: WrittenCopy) -> None:
                assert written_copy.state_names_after == written_copy.state_names_before

        class TestWhenAnotherConnectionHoldsAWriteThatIsNotCommitted:
            @pytest.fixture
            def written_copy(self, database: Database, state_directory: Path, copies_folder: Path) -> WrittenCopy:
                with closing(sqlite3.connect(database.path, isolation_level=None)) as writer:
                    writer.execute("BEGIN IMMEDIATE")
                    writer.execute("UPDATE documents SET title = ? WHERE id = ?", (UNCOMMITTED_TITLE, DOCUMENT_ID))
                    written_copy = write_and_read_copy(SqliteDatabaseCopier(database), state_directory, copies_folder)
                    writer.execute("ROLLBACK")
                return written_copy

            def test_should_hold_the_document_as_last_committed(self, written_copy: WrittenCopy) -> None:
                assert written_copy.contents.titles == [TITLE]

            def test_should_pass_its_integrity_check(self, written_copy: WrittenCopy) -> None:
                assert written_copy.contents.integrity == "ok"

        class TestWhenACrashLeftAScratchFile:
            @pytest.fixture(
                params=[(SCRATCH_NAME, f"{SCRATCH_NAME}-wal"), (f"{SCRATCH_NAME}-wal",)],
                ids=["the scratch file and its log", "only the scratch file's log"],
            )
            def written_copy(
                self,
                request: pytest.FixtureRequest,
                database: Database,
                state_directory: Path,
                copies_folder: Path,
                tmp_path: Path,
            ) -> WrittenCopy:
                state_names_before_the_crash = {name.name for name in state_directory.iterdir()}
                crashed = tmp_path / "crashed"
                crashed.mkdir()
                leave_a_crashed_scratch_file(crashed / SCRATCH_NAME)
                for name in request.param:
                    (state_directory / name).write_bytes((crashed / name).read_bytes())
                written_copy = write_and_read_copy(SqliteDatabaseCopier(database), state_directory, copies_folder)
                return replace(written_copy, state_names_before=state_names_before_the_crash)

            def test_should_hold_the_current_documents(self, written_copy: WrittenCopy) -> None:
                assert written_copy.contents.titles == [TITLE]

            def test_should_hold_nothing_of_the_crashed_copy(self, written_copy: WrittenCopy) -> None:
                assert LEFTOVER_TABLE not in written_copy.contents.table_names

            def test_should_clear_what_the_crash_left_in_the_state_directory(self, written_copy: WrittenCopy) -> None:
                assert written_copy.state_names_after == written_copy.state_names_before

    class TestTheRevisionMethod:
        class TestWhenTheDatabaseIsWritten:
            @pytest.fixture
            def revisions(self, database: Database) -> tuple[int, int]:
                copier = SqliteDatabaseCopier(database)
                revision_before = copier.revision()
                SqliteCatalog(database).add_document(
                    OTHER_DOCUMENT_ID, "another-example-book", OTHER_DOCUMENT, CREATED_AT
                )
                return revision_before, copier.revision()

            def test_should_change(self, revisions: tuple[int, int]) -> None:
                revision_before, revision_after = revisions
                assert revision_after != revision_before

        class TestWhenTheDatabaseIsOnlyRead:
            @pytest.fixture
            def revisions(self, database: Database) -> tuple[int, int]:
                copier = SqliteDatabaseCopier(database)
                revision_before = copier.revision()
                SqliteCatalog(database).list_documents()
                return revision_before, copier.revision()

            def test_should_stay_the_same_so_that_no_copy_is_taken_for_nothing(
                self, revisions: tuple[int, int]
            ) -> None:
                revision_before, revision_after = revisions
                assert revision_after == revision_before
