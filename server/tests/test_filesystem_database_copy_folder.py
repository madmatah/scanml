"""The folder of the database's copies (adapters/filesystem/database_copy_folder.py): which names are copies, the aside
file, a copy kept under the name of its moment, a copy removed by it, a folder that is a symbolic link or a file, and
the copies of an earlier database set aside."""

from __future__ import annotations

import contextlib
import os
import stat
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path, PurePath
from typing import NamedTuple

import pytest

from scanmylib.adapters.filesystem.database_copy_folder import DATABASE_COPIES_DIR, FilesystemDatabaseCopyFolder
from support import identify

ASIDE_NAME = "unfinished-copy.partial"
MOMENT = datetime(2026, 12, 10, 3, 15, 0, 250_000, tzinfo=timezone(timedelta(hours=2)))
LATER_IN_THE_SAME_SECOND = MOMENT + timedelta(milliseconds=500)
COPY_NAME = "scanmylib-20261210T011500Z.db"
OLDER_COPY_NAME = "scanmylib-20261208T220000Z.db"
OLDER_MOMENT = datetime(2026, 12, 9, 0, 0, 0, tzinfo=timezone(timedelta(hours=2)))
EARLIER_COPIES_NAME = "earlier-20261210T011500Z"
FOREIGN_NAME = "notes.txt"
PENDING_EARLIER_COPIES_NAME = "earlier-20261210T011500Z.pending"
#: A set-aside of an earlier start, finished, which its owner made unreadable.
UNREADABLE_EARLIER_COPIES_NAME = "earlier-20261201T000000Z"
UNREADABLE_MODE = 0o000
READABLE_MODE = 0o755
FIRST_COPY = b"the first copy"
SECOND_COPY = b"the second copy, of the same second"
OLDER_COPY = b"an older copy"
FOREIGN_FILE = b"a file of someone else"
A_LATER_START = MOMENT + timedelta(minutes=1)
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


def list_names(folder: Path) -> list[str]:
    return sorted(name.name for name in folder.iterdir())


class SyncedDirectory(NamedTuple):
    identity: tuple[int, int]
    names: list[str]


def record_directory_syncs(monkeypatch: pytest.MonkeyPatch) -> list[SyncedDirectory]:
    """Record each directory a sync reaches with the names it holds then: a sync that ran before a move would make
    nothing of it durable."""
    synced: list[SyncedDirectory] = []
    sync = os.fsync

    def record_then_sync(descriptor: int) -> None:
        status = os.fstat(descriptor)
        if stat.S_ISDIR(status.st_mode):
            synced.append(SyncedDirectory((status.st_dev, status.st_ino), sorted(os.listdir(descriptor))))
        sync(descriptor)

    monkeypatch.setattr(os, "fsync", record_then_sync)
    return synced


class SetAside(NamedTuple):
    earlier_copies: PurePath | None
    earlier_files: dict[str, bytes]
    top_level_names: list[str]
    synced_directories: list[SyncedDirectory]
    folder_identity: tuple[int, int]
    earlier_copies_identity: tuple[int, int]


class NothingSetAside(NamedTuple):
    earlier_copies: PurePath | None
    names: list[str]


class OutsideTheLibraryLeftAlone(NamedTuple):
    earlier_copies: PurePath | None
    files_outside: dict[str, bytes]


class NamesAfterASetAside(NamedTuple):
    top_level_names: list[str]
    earlier_names: list[str]


class RetriedSetAside(NamedTuple):
    names_after_the_failure: list[str]
    earlier_copies: PurePath | None
    synced_folders: list[SyncedFolder]
    top_level_names: list[str]
    earlier_names: list[str]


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

    class TestTheRemoveMethod:
        class TestWhenTheFolderHoldsCopiesBesideOtherFiles:
            @pytest.fixture
            def names(self, library_root: Path, copies_folder: Path) -> list[str]:
                copies_folder.mkdir()
                for name in [COPY_NAME, OLDER_COPY_NAME, FOREIGN_NAME, ASIDE_NAME]:
                    (copies_folder / name).write_bytes(FIRST_COPY)
                FilesystemDatabaseCopyFolder(library_root).remove(OLDER_MOMENT)
                return list_names(copies_folder)

            def test_should_take_only_the_copy_of_that_moment(self, names: list[str]) -> None:
                assert names == sorted([COPY_NAME, FOREIGN_NAME, ASIDE_NAME])

        class TestWhenTheCopyIsAlreadyGone:
            @pytest.fixture
            def names(self, library_root: Path, copies_folder: Path) -> list[str]:
                copies_folder.mkdir()
                (copies_folder / COPY_NAME).write_bytes(FIRST_COPY)
                FilesystemDatabaseCopyFolder(library_root).remove(OLDER_MOMENT)
                return list_names(copies_folder)

            def test_should_leave_the_folder_as_it_was_without_an_error(self, names: list[str]) -> None:
                assert names == [COPY_NAME]

    class TestWhenSomethingElseThanAFolderStandsAtTheFolderSName:
        @pytest.fixture(
            params=[
                lambda folder, aside: folder.list_copies(),
                lambda folder, aside: folder.prepare_aside(),
                lambda folder, aside: folder.keep(aside, MOMENT),
                lambda folder, aside: folder.discard(aside),
                lambda folder, aside: folder.remove(MOMENT),
            ],
            ids=[
                "listing the copies",
                "preparing the aside file",
                "keeping a copy",
                "discarding the aside file",
                "removing a copy",
            ],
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
                (elsewhere / COPY_NAME).write_bytes(OUTSIDE_THE_LIBRARY)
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
                    assert files_outside == {ASIDE_NAME: OUTSIDE_THE_LIBRARY, COPY_NAME: OUTSIDE_THE_LIBRARY}

        class TestWhenAFileStandsThere:
            @pytest.fixture
            def act(self, library_root: Path, copies_folder: Path, operation: Operation) -> Callable[[], object]:
                copies_folder.write_bytes(OUTSIDE_THE_LIBRARY)
                folder = FilesystemDatabaseCopyFolder(library_root)
                return lambda: operation(folder, copies_folder / ASIDE_NAME)

            def test_should_fail(self, act: Callable[[], object]) -> None:
                with pytest.raises(NotADirectoryError, match="a symbolic link or a file stands at the name"):
                    act()

    class TestTheSetAsideCopiesMethod:
        class TestWhenTheFolderHoldsCopiesBesideOtherFiles:
            @pytest.fixture
            def set_aside(self, library_root: Path, copies_folder: Path, monkeypatch: pytest.MonkeyPatch) -> SetAside:
                copies_folder.mkdir()
                (copies_folder / COPY_NAME).write_bytes(FIRST_COPY)
                (copies_folder / OLDER_COPY_NAME).write_bytes(OLDER_COPY)
                (copies_folder / FOREIGN_NAME).write_bytes(FOREIGN_FILE)
                (copies_folder / ASIDE_NAME).write_bytes(LEFTOVER)
                synced_directories = record_directory_syncs(monkeypatch)
                earlier_copies = FilesystemDatabaseCopyFolder(library_root).set_aside_copies(MOMENT)
                earlier_folder = copies_folder / EARLIER_COPIES_NAME
                return SetAside(
                    earlier_copies=earlier_copies,
                    earlier_files=read_files(earlier_folder),
                    top_level_names=list_names(copies_folder),
                    synced_directories=synced_directories,
                    folder_identity=identify(copies_folder),
                    earlier_copies_identity=identify(earlier_folder),
                )

            def test_should_give_the_folder_named_by_its_moment_in_utc_to_the_second(
                self, set_aside: SetAside, copies_folder: Path
            ) -> None:
                assert set_aside.earlier_copies == copies_folder / EARLIER_COPIES_NAME

            def test_should_move_every_copy_into_it_as_it_was(self, set_aside: SetAside) -> None:
                assert set_aside.earlier_files == {COPY_NAME: FIRST_COPY, OLDER_COPY_NAME: OLDER_COPY}

            def test_should_leave_the_files_that_are_no_copies_where_they_are(self, set_aside: SetAside) -> None:
                assert set_aside.top_level_names == sorted([ASIDE_NAME, EARLIER_COPIES_NAME, FOREIGN_NAME])

            def test_should_sync_the_folder_of_the_earlier_copies_once_they_are_in_it(
                self, set_aside: SetAside
            ) -> None:
                moved_in = SyncedDirectory(set_aside.earlier_copies_identity, sorted([COPY_NAME, OLDER_COPY_NAME]))
                assert moved_in in set_aside.synced_directories

            def test_should_sync_the_folder_of_the_copies_once_they_left_it_so_that_no_copy_is_back_after_a_power_loss(
                self, set_aside: SetAside
            ) -> None:
                moved_out = SyncedDirectory(set_aside.folder_identity, set_aside.top_level_names)
                assert moved_out in set_aside.synced_directories

        class TestWhenTheFolderHoldsNoCopy:
            @pytest.fixture
            def nothing_set_aside(self, library_root: Path, copies_folder: Path) -> NothingSetAside:
                copies_folder.mkdir()
                (copies_folder / FOREIGN_NAME).write_bytes(FOREIGN_FILE)
                (copies_folder / ASIDE_NAME).write_bytes(LEFTOVER)
                earlier_copies = FilesystemDatabaseCopyFolder(library_root).set_aside_copies(MOMENT)
                return NothingSetAside(earlier_copies, list_names(copies_folder))

            def test_should_give_no_folder(self, nothing_set_aside: NothingSetAside) -> None:
                assert nothing_set_aside.earlier_copies is None

            def test_should_make_nothing_so_that_a_fresh_library_gains_no_empty_folder(
                self, nothing_set_aside: NothingSetAside
            ) -> None:
                assert nothing_set_aside.names == sorted([ASIDE_NAME, FOREIGN_NAME])

        class TestWhenTheFolderIsMissing:
            @pytest.fixture
            def nothing_set_aside(self, library_root: Path) -> NothingSetAside:
                earlier_copies = FilesystemDatabaseCopyFolder(library_root).set_aside_copies(MOMENT)
                return NothingSetAside(earlier_copies, list_names(library_root))

            def test_should_give_no_folder(self, nothing_set_aside: NothingSetAside) -> None:
                assert nothing_set_aside.earlier_copies is None

            def test_should_make_nothing_since_the_folder_comes_with_the_first_copy(
                self, nothing_set_aside: NothingSetAside
            ) -> None:
                assert nothing_set_aside.names == []

        class TestWhenAFileStandsAtTheFolderSName:
            @pytest.fixture
            def earlier_copies(self, library_root: Path, copies_folder: Path) -> PurePath | None:
                copies_folder.write_bytes(OUTSIDE_THE_LIBRARY)
                return FilesystemDatabaseCopyFolder(library_root).set_aside_copies(MOMENT)

            def test_should_give_no_folder_since_the_api_never_writes_a_copy_into_a_file(
                self, earlier_copies: PurePath | None
            ) -> None:
                assert earlier_copies is None

        class TestWhenASymbolicLinkStandsAtTheFolderSName:
            @pytest.fixture
            def outside_the_library(
                self, tmp_path: Path, library_root: Path, copies_folder: Path
            ) -> OutsideTheLibraryLeftAlone:
                elsewhere = tmp_path / "elsewhere"
                elsewhere.mkdir()
                (elsewhere / COPY_NAME).write_bytes(OUTSIDE_THE_LIBRARY)
                copies_folder.symlink_to(elsewhere, target_is_directory=True)
                earlier_copies = FilesystemDatabaseCopyFolder(library_root).set_aside_copies(MOMENT)
                return OutsideTheLibraryLeftAlone(earlier_copies, read_files(elsewhere))

            def test_should_give_no_folder_since_the_api_never_writes_a_copy_through_a_link(
                self, outside_the_library: OutsideTheLibraryLeftAlone
            ) -> None:
                assert outside_the_library.earlier_copies is None

            def test_should_have_changed_nothing_where_the_link_leads(
                self, outside_the_library: OutsideTheLibraryLeftAlone
            ) -> None:
                assert outside_the_library.files_outside == {COPY_NAME: OUTSIDE_THE_LIBRARY}

        class TestWhenSomethingStandsAtTheNameOfTheFolderOfTheEarlierCopies:
            @pytest.fixture
            def set_aside_copies(self, library_root: Path, copies_folder: Path) -> Callable[[], object]:
                copies_folder.mkdir()
                (copies_folder / COPY_NAME).write_bytes(FIRST_COPY)
                (copies_folder / EARLIER_COPIES_NAME).write_bytes(FOREIGN_FILE)
                folder = FilesystemDatabaseCopyFolder(library_root)
                return lambda: folder.set_aside_copies(MOMENT)

            def test_should_fail(self, set_aside_copies: Callable[[], object]) -> None:
                with pytest.raises(FileExistsError, match=EARLIER_COPIES_NAME):
                    set_aside_copies()

            class TestWhenTheSetAsideHasFailed:
                @pytest.fixture
                def names(self, set_aside_copies: Callable[[], object], copies_folder: Path) -> list[str]:
                    with contextlib.suppress(FileExistsError):
                        set_aside_copies()
                    return list_names(copies_folder)

                def test_should_have_moved_no_copy_so_that_the_next_start_finds_them_all_to_set_aside(
                    self, names: list[str]
                ) -> None:
                    assert names == sorted([COPY_NAME, EARLIER_COPIES_NAME])

        class TestWhenSomethingElseThanAFileStandsAtTheNameOfACopy:
            @pytest.fixture(params=[make_folder_at, link_to_a_copy_at], ids=["a folder", "a symbolic link to a copy"])
            def names_after_the_set_aside(
                self, request: pytest.FixtureRequest, tmp_path: Path, library_root: Path, copies_folder: Path
            ) -> NamesAfterASetAside:
                copies_folder.mkdir()
                (copies_folder / COPY_NAME).write_bytes(FIRST_COPY)
                request.param(copies_folder / OLDER_COPY_NAME, tmp_path / "elsewhere")
                FilesystemDatabaseCopyFolder(library_root).set_aside_copies(MOMENT)
                return NamesAfterASetAside(
                    top_level_names=list_names(copies_folder),
                    earlier_names=list_names(copies_folder / EARLIER_COPIES_NAME),
                )

            def test_should_leave_it_where_it_is_so_that_only_a_file_the_api_wrote_is_moved(
                self, names_after_the_set_aside: NamesAfterASetAside
            ) -> None:
                assert names_after_the_set_aside.top_level_names == sorted([EARLIER_COPIES_NAME, OLDER_COPY_NAME])

            def test_should_move_the_copies_beside_it(self, names_after_the_set_aside: NamesAfterASetAside) -> None:
                assert names_after_the_set_aside.earlier_names == [COPY_NAME]

        class TestWhenASyncFailedOnceTheCopiesWereMoved:
            @pytest.fixture
            def retried_set_aside(
                self, library_root: Path, copies_folder: Path, monkeypatch: pytest.MonkeyPatch
            ) -> RetriedSetAside:
                copies_folder.mkdir()
                (copies_folder / COPY_NAME).write_bytes(FIRST_COPY)
                folder = FilesystemDatabaseCopyFolder(library_root)
                refuse_folder_syncs(monkeypatch)
                with contextlib.suppress(OSError):
                    folder.set_aside_copies(MOMENT)
                names_after_the_failure = list_names(copies_folder)
                synced_folders = record_folder_syncs(monkeypatch)
                earlier_copies = folder.set_aside_copies(A_LATER_START)
                return RetriedSetAside(
                    names_after_the_failure=names_after_the_failure,
                    earlier_copies=earlier_copies,
                    synced_folders=synced_folders,
                    top_level_names=list_names(copies_folder),
                    earlier_names=list_names(copies_folder / EARLIER_COPIES_NAME),
                )

            def test_should_have_left_the_moved_copies_under_the_pending_name_so_that_no_start_takes_them_as_finished(
                self, retried_set_aside: RetriedSetAside
            ) -> None:
                assert retried_set_aside.names_after_the_failure == [PENDING_EARLIER_COPIES_NAME]

            def test_should_give_no_folder_since_no_copy_is_left_to_move(
                self, retried_set_aside: RetriedSetAside
            ) -> None:
                assert retried_set_aside.earlier_copies is None

            def test_should_sync_the_pending_folder_and_the_folder_of_the_copies_then_rename_it_and_sync_again(
                self, retried_set_aside: RetriedSetAside, copies_folder: Path
            ) -> None:
                assert retried_set_aside.synced_folders[:3] == [
                    SyncedFolder(copies_folder / PENDING_EARLIER_COPIES_NAME, [COPY_NAME]),
                    SyncedFolder(copies_folder, [PENDING_EARLIER_COPIES_NAME]),
                    SyncedFolder(copies_folder, [EARLIER_COPIES_NAME]),
                ]

            def test_should_finish_it_under_the_name_of_the_start_that_moved_the_copies(
                self, retried_set_aside: RetriedSetAside
            ) -> None:
                assert retried_set_aside.top_level_names == [EARLIER_COPIES_NAME]

            def test_should_keep_every_copy_it_holds(self, retried_set_aside: RetriedSetAside) -> None:
                assert retried_set_aside.earlier_names == [COPY_NAME]

        class TestWhenAFinishedSetAsideOfAnEarlierStartCannotBeRead:
            @pytest.fixture
            def earlier_copies(self, library_root: Path, copies_folder: Path) -> Iterator[PurePath | None]:
                copies_folder.mkdir()
                (copies_folder / COPY_NAME).write_bytes(FIRST_COPY)
                unreadable = copies_folder / UNREADABLE_EARLIER_COPIES_NAME
                unreadable.mkdir()
                unreadable.chmod(UNREADABLE_MODE)
                try:
                    yield FilesystemDatabaseCopyFolder(library_root).set_aside_copies(MOMENT)
                finally:
                    unreadable.chmod(READABLE_MODE)

            def test_should_still_set_the_copies_aside_since_a_start_never_opens_a_finished_set_aside(
                self, earlier_copies: PurePath | None, copies_folder: Path
            ) -> None:
                assert earlier_copies == copies_folder / EARLIER_COPIES_NAME
