"""The folder of the database's copies (adapters/filesystem/database_copy_folder.py): which names are copies, the aside
file, a copy kept under the name of its moment, and a folder that is a symbolic link or a file."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path, PurePath
from typing import NamedTuple

import pytest

from scanmylib.adapters.filesystem.database_copy_folder import DATABASE_COPIES_DIR, FilesystemDatabaseCopyFolder

ASIDE_NAME = "unfinished-copy.partial"
MOMENT = datetime(2026, 12, 10, 3, 15, 0, 250_000, tzinfo=timezone(timedelta(hours=2)))
LATER_IN_THE_SAME_SECOND = MOMENT + timedelta(milliseconds=500)
COPY_NAME = "scanmylib-20261210T011500Z.db"
FIRST_COPY = b"the first copy"
SECOND_COPY = b"the second copy, of the same second"
LEFTOVER = b"what a stopped api left"
OUTSIDE_THE_LIBRARY = b"a file outside the library"
SYNC_OF_A_FOLDER = "scanmylib.adapters.filesystem.database_copy_folder.sync_directory"
REFUSED_SYNC = OSError("the library's disk cannot sync")

Operation = Callable[[FilesystemDatabaseCopyFolder, PurePath], object]


class FolderContents(NamedTuple):
    names: list[str]
    copy_bytes: bytes


class OutsideTheLibrary(NamedTuple):
    act: Callable[[], object]
    folder: Path


def read_folder(folder: Path) -> FolderContents:
    names = sorted(name.name for name in folder.iterdir())
    copy = folder / COPY_NAME
    return FolderContents(names, copy.read_bytes() if copy.exists() else b"")


def write_and_keep_copy(folder: FilesystemDatabaseCopyFolder, copy: bytes, taken_at: datetime) -> None:
    aside = Path(folder.prepare_aside())
    aside.write_bytes(copy)
    folder.keep(aside, taken_at)


def make_folder_at(name: Path, elsewhere: Path) -> None:
    name.mkdir()


def link_to_a_copy_at(name: Path, elsewhere: Path) -> None:
    elsewhere.write_bytes(OUTSIDE_THE_LIBRARY)
    name.symlink_to(elsewhere)


def leave_the_folder_to_the_first_copy(folder: Path) -> None:
    return None


def make_an_empty_folder(folder: Path) -> None:
    folder.mkdir()


class SyncedFolder(NamedTuple):
    folder: Path
    names: list[str]


def record_folder_syncs(monkeypatch: pytest.MonkeyPatch) -> list[SyncedFolder]:
    synced_folders: list[SyncedFolder] = []

    def record(folder: Path) -> None:
        synced_folders.append(SyncedFolder(folder, sorted(name.name for name in folder.iterdir())))

    monkeypatch.setattr(SYNC_OF_A_FOLDER, record)
    return synced_folders


def refuse_folder_syncs(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(folder: Path) -> None:
        raise REFUSED_SYNC

    monkeypatch.setattr(SYNC_OF_A_FOLDER, refuse)


def read_files(folder: Path) -> dict[str, bytes]:
    return {name.name: name.read_bytes() for name in folder.iterdir()}


class TestTheFilesystemDatabaseCopyFolder:
    @pytest.fixture
    def library_root(self, tmp_path: Path) -> Path:
        root = tmp_path / "library"
        root.mkdir()
        return root

    @pytest.fixture
    def copies_folder(self, library_root: Path) -> Path:
        return library_root / DATABASE_COPIES_DIR

    class TestTheListCopiesMethod:
        class TestWhenTheFolderIsMissing:
            @pytest.fixture
            def copies(self, library_root: Path) -> list[datetime]:
                return FilesystemDatabaseCopyFolder(library_root).list_copies()

            def test_should_list_no_copy_since_the_folder_comes_with_the_first_copy(
                self, copies: list[datetime]
            ) -> None:
                assert copies == []

        class TestWhenTheFolderHoldsTheNameOfACopy:
            @pytest.fixture(
                params=[
                    ("scanmylib-20261210T011500Z.db", datetime(2026, 12, 10, 1, 15, tzinfo=UTC)),
                    ("scanmylib-20280229T235959Z.db", datetime(2028, 2, 29, 23, 59, 59, tzinfo=UTC)),
                ],
                ids=["a moment in UTC", "the last second of a leap day"],
            )
            def listed_copies(
                self, request: pytest.FixtureRequest, library_root: Path, copies_folder: Path
            ) -> tuple[list[datetime], datetime]:
                name, moment = request.param
                copies_folder.mkdir()
                (copies_folder / name).write_bytes(FIRST_COPY)
                return FilesystemDatabaseCopyFolder(library_root).list_copies(), moment

            def test_should_list_the_moment_its_name_carries(
                self, listed_copies: tuple[list[datetime], datetime]
            ) -> None:
                copies, moment = listed_copies
                assert copies == [moment]

        class TestWhenTheFolderHoldsANameThatIsNotACopy:
            @pytest.fixture(
                params=[
                    "notes.txt",
                    ASIDE_NAME,
                    "scanmylib-20261210T011500Z.sqlite",
                    "scanmylib-20261332T011500Z.db",
                    "scanmylib-20270229T011500Z.db",
                    "scanmylib-20261210T011500.db",
                    "scanmylib-20261210T011500Z.db~",
                    "scanmylib-20261210T011500Z.db-wal",
                    "backup-20261210T011500Z.db",
                    "scanmylib-2026-12-10T01:15:00Z.db",
                ],
                ids=[
                    "a file of someone else",
                    "the aside file",
                    "another extension",
                    "an impossible month",
                    "the 29th of February of a common year",
                    "a moment without its Z",
                    "an extra character",
                    "a side file of SQLite",
                    "another prefix",
                    "the extended form of ISO 8601",
                ],
            )
            def copies(self, request: pytest.FixtureRequest, library_root: Path, copies_folder: Path) -> list[datetime]:
                copies_folder.mkdir()
                (copies_folder / request.param).write_bytes(FIRST_COPY)
                return FilesystemDatabaseCopyFolder(library_root).list_copies()

            def test_should_list_no_copy_so_that_nothing_else_is_ever_taken_for_one(
                self, copies: list[datetime]
            ) -> None:
                assert copies == []

        class TestWhenSomethingElseThanAFileStandsAtTheNameOfACopy:
            @pytest.fixture(params=[make_folder_at, link_to_a_copy_at], ids=["a folder", "a symbolic link to a copy"])
            def copies(
                self, request: pytest.FixtureRequest, tmp_path: Path, library_root: Path, copies_folder: Path
            ) -> list[datetime]:
                copies_folder.mkdir()
                request.param(copies_folder / COPY_NAME, tmp_path / "elsewhere")
                return FilesystemDatabaseCopyFolder(library_root).list_copies()

            def test_should_list_no_copy_so_that_only_a_file_the_api_wrote_is_taken_for_one(
                self, copies: list[datetime]
            ) -> None:
                assert copies == []

    class TestThePrepareAsideMethod:
        class TestWhenTheFolderIsMissing:
            @pytest.fixture
            def aside(self, library_root: Path) -> PurePath:
                return FilesystemDatabaseCopyFolder(library_root).prepare_aside()

            def test_should_make_the_folder(self, aside: PurePath, copies_folder: Path) -> None:
                assert copies_folder.is_dir()

            def test_should_give_the_aside_file_of_the_folder(self, aside: PurePath, copies_folder: Path) -> None:
                assert aside == copies_folder / ASIDE_NAME

            def test_should_give_a_name_that_nothing_stands_at(self, aside: PurePath) -> None:
                assert not Path(aside).exists()

        class TestWhenAStoppedApiLeftTheAsideFile:
            @pytest.fixture
            def aside(self, library_root: Path, copies_folder: Path) -> PurePath:
                copies_folder.mkdir()
                (copies_folder / ASIDE_NAME).write_bytes(LEFTOVER)
                return FilesystemDatabaseCopyFolder(library_root).prepare_aside()

            def test_should_clear_it_so_that_the_copier_writes_at_a_name_that_nothing_stands_at(
                self, aside: PurePath
            ) -> None:
                assert not Path(aside).exists()

    class TestTheKeepMethod:
        class TestWhenACopyIsKept:
            @pytest.fixture(
                params=[leave_the_folder_to_the_first_copy, make_an_empty_folder],
                ids=["in the folder that its preparation made", "in a folder that a stopped api made and never synced"],
            )
            def synced_folders(
                self,
                request: pytest.FixtureRequest,
                library_root: Path,
                copies_folder: Path,
                monkeypatch: pytest.MonkeyPatch,
            ) -> list[SyncedFolder]:
                request.param(copies_folder)
                synced_folders = record_folder_syncs(monkeypatch)
                write_and_keep_copy(FilesystemDatabaseCopyFolder(library_root), FIRST_COPY, MOMENT)
                return synced_folders

            def test_should_sync_the_folder_then_the_library_s_root_so_that_a_power_loss_never_takes_either_name(
                self, synced_folders: list[SyncedFolder], library_root: Path, copies_folder: Path
            ) -> None:
                assert synced_folders == [
                    SyncedFolder(copies_folder, [COPY_NAME]),
                    SyncedFolder(library_root, [DATABASE_COPIES_DIR]),
                ]

        class TestWhenTheLibraryCannotSyncAFolder:
            @pytest.fixture
            def keep(self, library_root: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[], object]:
                folder = FilesystemDatabaseCopyFolder(library_root)
                aside = Path(folder.prepare_aside())
                aside.write_bytes(FIRST_COPY)
                refuse_folder_syncs(monkeypatch)
                return lambda: folder.keep(aside, MOMENT)

            def test_should_fail_so_that_a_copy_is_never_reported_kept_before_its_name_lasts(
                self, keep: Callable[[], object]
            ) -> None:
                with pytest.raises(OSError, match="cannot sync"):
                    keep()

        class TestWhenACopyWasWrittenAside:
            @pytest.fixture
            def folder_contents(self, library_root: Path, copies_folder: Path) -> FolderContents:
                write_and_keep_copy(FilesystemDatabaseCopyFolder(library_root), FIRST_COPY, MOMENT)
                return read_folder(copies_folder)

            def test_should_give_it_the_name_of_its_moment_in_utc_to_the_second_and_leave_no_aside_file(
                self, folder_contents: FolderContents
            ) -> None:
                assert folder_contents.names == [COPY_NAME]

            def test_should_keep_the_copy_as_it_was_written(self, folder_contents: FolderContents) -> None:
                assert folder_contents.copy_bytes == FIRST_COPY

        class TestWhenACopyHasBeenKept:
            @pytest.fixture
            def kept_copy(self, library_root: Path) -> PurePath:
                folder = FilesystemDatabaseCopyFolder(library_root)
                aside = Path(folder.prepare_aside())
                aside.write_bytes(FIRST_COPY)
                return folder.keep(aside, MOMENT)

            def test_should_give_its_location_so_that_the_api_names_it_in_its_log(
                self, kept_copy: PurePath, copies_folder: Path
            ) -> None:
                assert kept_copy == copies_folder / COPY_NAME

        class TestWhenACopyOfTheSameSecondStands:
            @pytest.fixture
            def folder_contents(self, library_root: Path, copies_folder: Path) -> FolderContents:
                folder = FilesystemDatabaseCopyFolder(library_root)
                write_and_keep_copy(folder, FIRST_COPY, MOMENT)
                write_and_keep_copy(folder, SECOND_COPY, LATER_IN_THE_SAME_SECOND)
                return read_folder(copies_folder)

            def test_should_leave_one_copy_under_that_name(self, folder_contents: FolderContents) -> None:
                assert folder_contents.names == [COPY_NAME]

            def test_should_replace_it_with_the_newer_copy_which_holds_all_the_older_held(
                self, folder_contents: FolderContents
            ) -> None:
                assert folder_contents.copy_bytes == SECOND_COPY

    class TestTheDiscardMethod:
        class TestWhenTheAsideFileStands:
            @pytest.fixture
            def names(self, library_root: Path, copies_folder: Path) -> list[str]:
                folder = FilesystemDatabaseCopyFolder(library_root)
                aside = folder.prepare_aside()
                Path(aside).write_bytes(FIRST_COPY)
                folder.discard(aside)
                return sorted(name.name for name in copies_folder.iterdir())

            def test_should_remove_it(self, names: list[str]) -> None:
                assert names == []

        class TestWhenTheAsideFileIsMissing:
            @pytest.fixture
            def names(self, library_root: Path, copies_folder: Path) -> list[str]:
                folder = FilesystemDatabaseCopyFolder(library_root)
                folder.discard(folder.prepare_aside())
                return sorted(name.name for name in copies_folder.iterdir())

            def test_should_leave_the_folder_empty_without_an_error(self, names: list[str]) -> None:
                assert names == []

    class TestWhenSomethingElseThanAFolderStandsAtTheFolderSName:
        @pytest.fixture(
            params=[
                lambda folder, aside: folder.list_copies(),
                lambda folder, aside: folder.prepare_aside(),
                lambda folder, aside: folder.keep(aside, MOMENT),
                lambda folder, aside: folder.discard(aside),
            ],
            ids=["listing the copies", "preparing the aside file", "keeping a copy", "discarding the aside file"],
        )
        def operation(self, request: pytest.FixtureRequest) -> Operation:
            operation: Operation = request.param
            return operation

        class TestWhenASymbolicLinkStandsThere:
            @pytest.fixture
            def outside_the_library(
                self, tmp_path: Path, library_root: Path, copies_folder: Path, operation: Operation
            ) -> OutsideTheLibrary:
                elsewhere = tmp_path / "elsewhere"
                elsewhere.mkdir()
                (elsewhere / ASIDE_NAME).write_bytes(OUTSIDE_THE_LIBRARY)
                copies_folder.symlink_to(elsewhere, target_is_directory=True)
                folder = FilesystemDatabaseCopyFolder(library_root)
                return OutsideTheLibrary(lambda: operation(folder, copies_folder / ASIDE_NAME), elsewhere)

            def test_should_fail_so_that_nothing_is_written_through_a_link(
                self, outside_the_library: OutsideTheLibrary
            ) -> None:
                with pytest.raises(NotADirectoryError, match="a symbolic link or a file stands at the name"):
                    outside_the_library.act()

            class TestWhenTheOperationHasFailed:
                @pytest.fixture
                def files_outside(self, outside_the_library: OutsideTheLibrary) -> dict[str, bytes]:
                    with contextlib.suppress(NotADirectoryError):
                        outside_the_library.act()
                    return read_files(outside_the_library.folder)

                def test_should_have_changed_nothing_where_the_link_leads(
                    self, files_outside: dict[str, bytes]
                ) -> None:
                    assert files_outside == {ASIDE_NAME: OUTSIDE_THE_LIBRARY}

        class TestWhenAFileStandsThere:
            @pytest.fixture
            def act(self, library_root: Path, copies_folder: Path, operation: Operation) -> Callable[[], object]:
                copies_folder.write_bytes(OUTSIDE_THE_LIBRARY)
                folder = FilesystemDatabaseCopyFolder(library_root)
                return lambda: operation(folder, copies_folder / ASIDE_NAME)

            def test_should_fail(self, act: Callable[[], object]) -> None:
                with pytest.raises(NotADirectoryError, match="a symbolic link or a file stands at the name"):
                    act()
