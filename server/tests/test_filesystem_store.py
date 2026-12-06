"""The store on disk (adapters/filesystem/store.py): its layout, its read-only files, a scan written twice, the ids and
extensions it refuses, what it tolerates of a filesystem, and a library that cannot make hard links."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import pytest

from scanmylib.adapters.filesystem.store import FilesystemStore, HardLinksUnavailable
from scanmylib.application.store import StoredScan, StoreHoldsAnotherScan, StorePathRefused
from scanmylib.domain.records import ScanRecord
from support import fail_directory_syncs

DOCUMENT_ID = "0f000000-0000-4000-8000-000000000000"
PAGE_ID = "1f000000-0000-4000-8000-000000000000"
SCAN = b"scan"
OTHER_SCAN = b"another scan"
SCAN_RECORD = ScanRecord(sha256=hashlib.sha256(SCAN).hexdigest(), size_bytes=len(SCAN))
STORED_SCAN_PATH = f".store/{DOCUMENT_ID}/{PAGE_ID}/scan.jpg"


class WrittenScan(NamedTuple):
    stored_scan: StoredScan
    file: tuple[int, int]
    library_files: dict[str, bytes]
    mode: str


class RefusedScan(NamedTuple):
    write_the_scan: Callable[[], StoredScan]
    library_files: dict[str, bytes]
    held_file: tuple[int, int]
    held_scan: Path


class RefusedPath(NamedTuple):
    document_id: str
    page_id: str
    extension: str
    refusal: str


REFUSED_PATHS = (
    RefusedPath("0F000000-0000-4000-8000-000000000000", PAGE_ID, "jpg", "not the id of a document"),
    RefusedPath("0f00000000004000800000000000000", PAGE_ID, "jpg", "not the id of a document"),
    RefusedPath("..", PAGE_ID, "jpg", "not the id of a document"),
    RefusedPath("", PAGE_ID, "jpg", "not the id of a document"),
    RefusedPath(DOCUMENT_ID, f"{PAGE_ID}/..", "jpg", "not the id of a page"),
    RefusedPath(DOCUMENT_ID, f"{PAGE_ID}\n", "jpg", "not the id of a page"),
    RefusedPath(DOCUMENT_ID, "example-book", "jpg", "not the id of a page"),
    RefusedPath(DOCUMENT_ID, PAGE_ID, "jpeg", "not the extension of a scan"),
    RefusedPath(DOCUMENT_ID, PAGE_ID, "JPG", "not the extension of a scan"),
    RefusedPath(DOCUMENT_ID, PAGE_ID, "jpg/../../escaped", "not the extension of a scan"),
    RefusedPath(DOCUMENT_ID, PAGE_ID, "", "not the extension of a scan"),
)
REFUSED_PATH_IDS = (
    "a document id in uppercase",
    "a document id without hyphens",
    "a document id that leads out of the store",
    "an empty document id",
    "a page id that leads out of its document",
    "a page id that ends a line",
    "a page id that is a slug",
    "an extension the api gives no scan",
    "an extension in uppercase",
    "an extension that leads out of the store",
    "an empty extension",
)


def read_files_under(folder: Path) -> dict[str, bytes]:
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def identify_file(path: Path) -> tuple[int, int]:
    status = path.lstat()
    return status.st_dev, status.st_ino


def capture_written_scan(library: Path, stored_scan: StoredScan) -> WrittenScan:
    location = Path(stored_scan.location)
    return WrittenScan(
        stored_scan=stored_scan,
        file=identify_file(location),
        library_files=read_files_under(library),
        mode=oct(location.stat().st_mode & 0o777),
    )


def refuse_every_hard_link(source: object, destination: object, **options: object) -> None:
    raise OSError(errno.EPERM, os.strerror(errno.EPERM))


def refuse_every_change_of_mode(error_number: int) -> Callable[[int, int], None]:
    def refuse(descriptor: int, mode: int) -> None:
        raise OSError(error_number, os.strerror(error_number))

    return refuse


class TestTheStore:
    @pytest.fixture
    def library(self, tmp_path: Path) -> Path:
        return tmp_path / "library"

    @pytest.fixture
    def store(self, library: Path) -> FilesystemStore:
        prepared_store = FilesystemStore(library)
        prepared_store.prepare()
        return prepared_store

    class TestThePrepareMethod:
        class TestWhenTheLibraryMakesHardLinks:
            @pytest.fixture
            def library_names(self, library: Path) -> list[str]:
                FilesystemStore(library).prepare()
                return sorted(path.relative_to(library).as_posix() for path in library.rglob("*"))

            def test_should_create_the_store_as_a_hidden_folder_of_the_library_and_leave_nothing_of_its_check(
                self, library_names: list[str]
            ) -> None:
                assert library_names == [".store"]

        class TestWhenTheLibraryCannotMakeHardLinks:
            @pytest.fixture
            def prepare_the_store(self, library: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
                monkeypatch.setattr(os, "link", refuse_every_hard_link)
                return FilesystemStore(library).prepare

            def test_should_refuse_and_say_that_the_library_needs_a_filesystem_that_makes_them(
                self, prepare_the_store: Callable[[], None]
            ) -> None:
                with pytest.raises(HardLinksUnavailable, match="must be on one filesystem that makes them"):
                    prepare_the_store()

            class TestWhenTheRefusalIsOver:
                @pytest.fixture
                def library_names(self, prepare_the_store: Callable[[], None], library: Path) -> list[str]:
                    with contextlib.suppress(HardLinksUnavailable):
                        prepare_the_store()
                    return sorted(path.relative_to(library).as_posix() for path in library.rglob("*"))

                def test_should_leave_nothing_of_its_check_in_the_library(self, library_names: list[str]) -> None:
                    assert library_names == [".store"]

    class TestTheWriteScanMethod:
        class TestWhenThePageHasNoScanInTheStore:
            @pytest.fixture
            def written_scan(self, store: FilesystemStore, library: Path) -> WrittenScan:
                return capture_written_scan(library, store.write_scan(DOCUMENT_ID, PAGE_ID, "jpg", SCAN))

            def test_should_keep_the_scan_under_the_ids_of_its_document_and_its_page_and_leave_no_other_file(
                self, written_scan: WrittenScan
            ) -> None:
                assert written_scan.library_files == {STORED_SCAN_PATH: SCAN}

            def test_should_return_where_it_keeps_the_scan(self, written_scan: WrittenScan, library: Path) -> None:
                assert written_scan.stored_scan.location == library / STORED_SCAN_PATH

            def test_should_return_the_hash_and_the_size_of_the_scan(self, written_scan: WrittenScan) -> None:
                assert written_scan.stored_scan.record == SCAN_RECORD

            def test_should_make_the_scan_read_only_so_that_no_write_through_another_of_its_names_changes_it(
                self, written_scan: WrittenScan
            ) -> None:
                assert written_scan.mode == "0o444"

            class TestWhenTheSameScanIsWrittenAgain:
                @pytest.fixture
                def scan_written_again(
                    self, store: FilesystemStore, library: Path, written_scan: WrittenScan
                ) -> WrittenScan:
                    return capture_written_scan(library, store.write_scan(DOCUMENT_ID, PAGE_ID, "jpg", SCAN))

                def test_should_keep_the_file_it_holds(
                    self, scan_written_again: WrittenScan, written_scan: WrittenScan
                ) -> None:
                    assert scan_written_again.file == written_scan.file

                def test_should_return_the_same_place_and_record(
                    self, scan_written_again: WrittenScan, written_scan: WrittenScan
                ) -> None:
                    assert scan_written_again.stored_scan == written_scan.stored_scan

                def test_should_leave_no_other_file(self, scan_written_again: WrittenScan) -> None:
                    assert scan_written_again.library_files == {STORED_SCAN_PATH: SCAN}

        class TestWhenThePageHoldsAnotherScanInTheStore:
            @pytest.fixture(
                params=[(OTHER_SCAN, "jpg"), (SCAN, "png")], ids=["of other content", "of another extension"]
            )
            def refused_scan(
                self, request: pytest.FixtureRequest, store: FilesystemStore, library: Path
            ) -> RefusedScan:
                held_content, held_extension = request.param
                held_scan = Path(store.write_scan(DOCUMENT_ID, PAGE_ID, held_extension, held_content).location)
                return RefusedScan(
                    write_the_scan=lambda: store.write_scan(DOCUMENT_ID, PAGE_ID, "jpg", SCAN),
                    library_files=read_files_under(library),
                    held_file=identify_file(held_scan),
                    held_scan=held_scan,
                )

            def test_should_refuse_the_scan(self, refused_scan: RefusedScan) -> None:
                with pytest.raises(StoreHoldsAnotherScan, match="the store holds another scan for the page"):
                    refused_scan.write_the_scan()

            class TestWhenTheRefusalIsOver:
                @pytest.fixture(autouse=True)
                def fail_to_write(self, refused_scan: RefusedScan) -> None:
                    with contextlib.suppress(StoreHoldsAnotherScan):
                        refused_scan.write_the_scan()

                def test_should_leave_the_scan_it_holds_untouched_since_the_store_never_overwrites_a_file(
                    self, refused_scan: RefusedScan
                ) -> None:
                    assert identify_file(refused_scan.held_scan) == refused_scan.held_file

                def test_should_leave_the_files_of_the_library_as_they_were(
                    self, refused_scan: RefusedScan, library: Path
                ) -> None:
                    assert read_files_under(library) == refused_scan.library_files

        class TestWhenAnIdOrTheExtensionIsOutsideItsFormat:
            @pytest.fixture(params=REFUSED_PATHS, ids=REFUSED_PATH_IDS)
            def refused_path(self, request: pytest.FixtureRequest) -> RefusedPath:
                path: RefusedPath = request.param
                return path

            @pytest.fixture
            def write_the_scan(self, store: FilesystemStore, refused_path: RefusedPath) -> Callable[[], StoredScan]:
                return lambda: store.write_scan(
                    refused_path.document_id, refused_path.page_id, refused_path.extension, SCAN
                )

            def test_should_refuse_to_build_a_path_from_it(
                self, write_the_scan: Callable[[], StoredScan], refused_path: RefusedPath
            ) -> None:
                with pytest.raises(StorePathRefused, match=refused_path.refusal):
                    write_the_scan()

            class TestWhenTheRefusalIsOver:
                @pytest.fixture
                def library_names(self, write_the_scan: Callable[[], StoredScan], tmp_path: Path) -> list[str]:
                    with contextlib.suppress(StorePathRefused):
                        write_the_scan()
                    return sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*"))

                def test_should_have_created_no_file_and_no_folder(self, library_names: list[str]) -> None:
                    assert library_names == ["library", "library/.store"]

        class TestWhenTheFilesystemCannotSyncADirectory:
            @pytest.fixture
            def written_scan(
                self, store: FilesystemStore, library: Path, monkeypatch: pytest.MonkeyPatch
            ) -> WrittenScan:
                fail_directory_syncs(monkeypatch, errno.EINVAL)
                return capture_written_scan(library, store.write_scan(DOCUMENT_ID, PAGE_ID, "jpg", SCAN))

            def test_should_keep_the_scan_all_the_same_since_every_write_would_fail_there_otherwise(
                self, written_scan: WrittenScan
            ) -> None:
                assert written_scan.library_files == {STORED_SCAN_PATH: SCAN}

        class TestWhenTheFilesystemKeepsNoPermissions:
            @pytest.fixture(params=[errno.EPERM, errno.ENOTSUP], ids=["not permitted", "not supported"])
            def written_scan(
                self,
                request: pytest.FixtureRequest,
                store: FilesystemStore,
                library: Path,
                monkeypatch: pytest.MonkeyPatch,
            ) -> WrittenScan:
                monkeypatch.setattr(os, "fchmod", refuse_every_change_of_mode(request.param))
                return capture_written_scan(library, store.write_scan(DOCUMENT_ID, PAGE_ID, "jpg", SCAN))

            def test_should_keep_the_scan_all_the_same_since_every_write_would_fail_there_otherwise(
                self, written_scan: WrittenScan
            ) -> None:
                assert written_scan.library_files == {STORED_SCAN_PATH: SCAN}

        class TestWhenMakingTheScanReadOnlyFailsForAnotherReason:
            @pytest.fixture
            def write_the_scan(
                self, store: FilesystemStore, monkeypatch: pytest.MonkeyPatch
            ) -> Callable[[], StoredScan]:
                monkeypatch.setattr(os, "fchmod", refuse_every_change_of_mode(errno.EIO))
                return lambda: store.write_scan(DOCUMENT_ID, PAGE_ID, "jpg", SCAN)

            def test_should_raise_the_error(self, write_the_scan: Callable[[], StoredScan]) -> None:
                with pytest.raises(OSError, match=os.strerror(errno.EIO)):
                    write_the_scan()

            class TestWhenTheFailureIsOver:
                @pytest.fixture
                def library_files(self, write_the_scan: Callable[[], StoredScan], library: Path) -> dict[str, bytes]:
                    with contextlib.suppress(OSError):
                        write_the_scan()
                    return read_files_under(library)

                def test_should_leave_no_scan_and_no_temporary_file_in_the_store(
                    self, library_files: dict[str, bytes]
                ) -> None:
                    assert library_files == {}
