"""The library's files on disk (adapters/filesystem/library_files.py): atomic writes, the scan and the reading published
as links to the store's files, trash, safe file resolution."""

from __future__ import annotations

import contextlib
import errno
import functools
import os
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple

import pytest

from scanmylib.adapters.filesystem.library_files import TRASH_DIR, FilesystemLibrary, atomic_write
from scanmylib.application.library_files import ReadingPathRefused
from support import FixedClock, fail_directory_syncs

SLUG = "book"
KEY = "20261012-201530_1a2b3c4d"
SCAN = b"scan"
OTHER_SCAN = b"another scan"
ILLUSTRATION = b"img"
PAGE_MARKDOWN = "text"
MARKDOWN_PATH = f"pages/{KEY}.md"
RAW_RESULT_PATH = f"ocr/{KEY}.json"
FIRST_ILLUSTRATION_PATH = f"images/{KEY}_1.jpg"
SECOND_ILLUSTRATION_PATH = f"images/{KEY}_2.jpg"
READING = {FIRST_ILLUSTRATION_PATH: ILLUSTRATION, RAW_RESULT_PATH: b"{}", MARKDOWN_PATH: PAGE_MARKDOWN.encode()}
READING_WITHOUT_ILLUSTRATION = {RAW_RESULT_PATH: b"{}", MARKDOWN_PATH: PAGE_MARKDOWN.encode()}
EARLIER_READING = {
    FIRST_ILLUSTRATION_PATH: b"i1",
    SECOND_ILLUSTRATION_PATH: b"i2",
    RAW_RESULT_PATH: b'{"v": 1}',
    MARKDOWN_PATH: b"v1",
}
LATER_READING = {FIRST_ILLUSTRATION_PATH: b"j1", RAW_RESULT_PATH: b'{"v": 2}', MARKDOWN_PATH: b"v2"}
SOMEONE_S_NOTES = b"notes that someone keeps beside the page"
BOOK_MARKDOWN = "# Book\n"
BOOK_METADATA = {"title": "Book"}
TRASHED_AT = datetime(2026, 10, 12, 20, 15, 30, tzinfo=timezone(timedelta(hours=2)))


class RefusedPath(NamedTuple):
    path: str
    files_it_names: tuple[str, ...]


class PublishedScan(NamedTuple):
    stored_file: tuple[int, int]
    published_file: tuple[int, int]
    scan_names: list[str]
    trash_folders: list[Path]


class ScanPublishedOverAFile(NamedTuple):
    stored_file: tuple[int, int]
    published_file: tuple[int, int]
    found_file: tuple[int, int]
    trash_folder_names: list[str]
    trashed_files: list[tuple[int, int]]


def put_a_scan_of_other_content(scan_name: Path, stored_scan: Path) -> None:
    scan_name.write_bytes(OTHER_SCAN)


def put_a_copy_of_the_stored_scan(scan_name: Path, stored_scan: Path) -> None:
    scan_name.write_bytes(stored_scan.read_bytes())


def put_a_symbolic_link_to_the_stored_scan(scan_name: Path, stored_scan: Path) -> None:
    scan_name.symlink_to(stored_scan)


def capture_published_scan(files: FilesystemLibrary, stored_scan: Path) -> PublishedScan:
    scans_folder = files.root / SLUG / "scans"
    return PublishedScan(
        stored_file=identify_file(stored_scan),
        published_file=identify_file(scans_folder / f"{KEY}.jpg"),
        scan_names=os.listdir(scans_folder),
        trash_folders=sorted(files.trash.iterdir()),
    )


class PublishedReading(NamedTuple):
    stored_files: dict[str, tuple[int, int]]
    published_files: dict[str, tuple[int, int]]
    trash_folders: list[Path]


class TrashedFile(NamedTuple):
    found_path: str
    trashed_contents: list[dict[str, bytes]]


def capture_published_reading(files: FilesystemLibrary, stored_reading: Path) -> PublishedReading:
    return PublishedReading(
        stored_files=identify_files_under(stored_reading),
        published_files=identify_files_under(files.document_dir(SLUG)),
        trash_folders=sorted(files.trash.iterdir()),
    )


class TrashedTwice(NamedTuple):
    first_trash: Path | None
    second_trash: Path | None


def read_files_under(folder: Path) -> dict[str, bytes]:
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def write_files(document_folder: Path, relative_paths: tuple[str, ...]) -> None:
    for relative_path in relative_paths:
        path = document_folder / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")


def refuse_the_link_of_a_markdown(link: Callable[..., None]) -> Callable[..., None]:
    def link_all_but_a_markdown(source: object, destination: object, **options: object) -> None:
        if str(destination).endswith(".md"):
            raise OSError(errno.ENOSPC, "No space left on device")
        link(source, destination, **options)

    return link_all_but_a_markdown


def store_reading(files: FilesystemLibrary, name: str, contents: Mapping[str, bytes]) -> Path:
    stored_reading = files.root / ".store" / "readings" / name
    for path, content in contents.items():
        (stored_reading / path).parent.mkdir(parents=True, exist_ok=True)
        (stored_reading / path).write_bytes(content)
    return stored_reading


def publish_a_reading(files: FilesystemLibrary, name: str, contents: Mapping[str, bytes]) -> Path:
    stored_reading = store_reading(files, name, contents)
    files.publish_reading(SLUG, KEY, stored_reading, list(contents))
    return stored_reading


def identify_files_under(folder: Path) -> dict[str, tuple[int, int]]:
    return {path.relative_to(folder).as_posix(): identify_file(path) for path in folder.rglob("*") if not path.is_dir()}


def store_scan(files: FilesystemLibrary) -> Path:
    stored_scan = files.root / ".store" / "scan.jpg"
    stored_scan.parent.mkdir(exist_ok=True)
    stored_scan.write_bytes(SCAN)
    return stored_scan


def identify_file(path: Path) -> tuple[int, int]:
    status = path.lstat()
    return status.st_dev, status.st_ino


def write_a_page_and_its_document(files: FilesystemLibrary) -> None:
    files.publish_scan(SLUG, KEY, "jpg", store_scan(files))
    publish_a_reading(files, "reading", READING)
    files.write_document(SLUG, BOOK_MARKDOWN, BOOK_METADATA)


class TestTheLibraryFiles:
    @pytest.fixture
    def files(self, tmp_path: Path) -> FilesystemLibrary:
        library = FilesystemLibrary(tmp_path / "library", FixedClock(TRASHED_AT))
        library.prepare()
        library.create_folder(SLUG)
        return library

    class TestTheAtomicWriteFunction:
        class TestWhenTheFileExists:
            @pytest.fixture
            def written_file(self, tmp_path: Path) -> Path:
                target = tmp_path / "a" / "b.txt"
                atomic_write(target, b"one")
                atomic_write(target, b"two")
                return target

            def test_should_replace_its_content(self, written_file: Path) -> None:
                assert written_file.read_bytes() == b"two"

            def test_should_leave_no_temporary_file_beside_it(self, written_file: Path) -> None:
                assert os.listdir(written_file.parent) == ["b.txt"]

            def test_should_let_everyone_read_it_and_only_its_owner_write_it(self, written_file: Path) -> None:
                assert oct(written_file.stat().st_mode & 0o777) == "0o644"

    class TestTheLocateScanMethod:
        @pytest.fixture
        def scan_path(self, files: FilesystemLibrary) -> Path:
            return files.locate_scan(SLUG, KEY, "jpg")

        def test_should_name_the_scan_after_the_page_key_in_the_scans_folder_of_the_document(
            self, scan_path: Path, files: FilesystemLibrary
        ) -> None:
            assert scan_path.relative_to(files.root).as_posix() == f"{SLUG}/scans/{KEY}.jpg"

        def test_should_create_no_file_or_folder_since_locating_a_scan_touches_no_disk(
            self, scan_path: Path, files: FilesystemLibrary
        ) -> None:
            assert list(files.document_dir(SLUG).iterdir()) == []

    class TestThePublishScanMethod:
        @pytest.fixture
        def stored_scan(self, files: FilesystemLibrary) -> Path:
            return store_scan(files)

        class TestWhenItsNameIsFree:
            @pytest.fixture
            def published_scan(self, files: FilesystemLibrary, stored_scan: Path) -> PublishedScan:
                files.publish_scan(SLUG, KEY, "jpg", stored_scan)
                return capture_published_scan(files, stored_scan)

            def test_should_give_the_file_that_the_store_keeps_a_second_name_in_the_scans_folder_of_the_document(
                self, published_scan: PublishedScan
            ) -> None:
                assert published_scan.published_file == published_scan.stored_file

            def test_should_move_nothing_to_the_trash(self, published_scan: PublishedScan) -> None:
                assert published_scan.trash_folders == []

            class TestWhenItIsPublishedAgain:
                @pytest.fixture
                def published_again(
                    self, files: FilesystemLibrary, stored_scan: Path, published_scan: PublishedScan
                ) -> PublishedScan:
                    files.publish_scan(SLUG, KEY, "jpg", stored_scan)
                    return capture_published_scan(files, stored_scan)

                def test_should_leave_its_name_on_the_stored_file(self, published_again: PublishedScan) -> None:
                    assert published_again.published_file == published_again.stored_file

                def test_should_move_nothing_to_the_trash_since_its_name_already_is_the_stored_file(
                    self, published_again: PublishedScan
                ) -> None:
                    assert published_again.trash_folders == []

                def test_should_leave_no_other_name_in_the_scans_folder(self, published_again: PublishedScan) -> None:
                    assert published_again.scan_names == [f"{KEY}.jpg"]

        class TestWhenTheFilesystemCannotSyncADirectory:
            @pytest.fixture
            def published_scan(
                self, files: FilesystemLibrary, stored_scan: Path, monkeypatch: pytest.MonkeyPatch
            ) -> PublishedScan:
                fail_directory_syncs(monkeypatch, errno.EINVAL)
                files.publish_scan(SLUG, KEY, "jpg", stored_scan)
                return capture_published_scan(files, stored_scan)

            def test_should_publish_the_scan_all_the_same_since_every_upload_would_fail_there_otherwise(
                self, published_scan: PublishedScan
            ) -> None:
                assert published_scan.published_file == published_scan.stored_file

        class TestWhenAnotherFileIsAtItsName:
            @pytest.fixture(
                params=[
                    put_a_scan_of_other_content,
                    put_a_copy_of_the_stored_scan,
                    put_a_symbolic_link_to_the_stored_scan,
                ],
                ids=["of other content", "a copy of the stored scan", "a symbolic link to the stored scan"],
            )
            def published_scan(
                self, request: pytest.FixtureRequest, files: FilesystemLibrary, stored_scan: Path
            ) -> ScanPublishedOverAFile:
                put_a_file_at_the_name: Callable[[Path, Path], None] = request.param
                scan_name = files.root / SLUG / "scans" / f"{KEY}.jpg"
                scan_name.parent.mkdir()
                put_a_file_at_the_name(scan_name, stored_scan)
                found_file = identify_file(scan_name)
                files.publish_scan(SLUG, KEY, "jpg", stored_scan)
                trash_folders = sorted(files.trash.iterdir())
                return ScanPublishedOverAFile(
                    stored_file=identify_file(stored_scan),
                    published_file=identify_file(scan_name),
                    found_file=found_file,
                    trash_folder_names=[folder.name for folder in trash_folders],
                    trashed_files=[identify_file(path) for path in files.trash.glob(f"*/scans/{KEY}.jpg")],
                )

            def test_should_give_its_name_to_the_stored_file(self, published_scan: ScanPublishedOverAFile) -> None:
                assert published_scan.published_file == published_scan.stored_file

            def test_should_move_the_file_it_found_to_the_trash_since_it_may_be_all_that_someone_has_of_it(
                self, published_scan: ScanPublishedOverAFile
            ) -> None:
                assert published_scan.trashed_files == [published_scan.found_file]

            def test_should_name_the_trash_folder_as_the_one_of_a_deleted_page(
                self, published_scan: ScanPublishedOverAFile
            ) -> None:
                names = published_scan.trash_folder_names
                assert [(name.startswith(f"{SLUG}-"), name.endswith(f"-page-{KEY}")) for name in names] == [
                    (True, True)
                ]

    class TestTheReadPageMarkdownMethod:
        class TestWhenThePageHasNoOcrOutputYet:
            @pytest.fixture
            def page_markdown(self, files: FilesystemLibrary) -> str:
                return files.read_page_markdown(SLUG, KEY)

            def test_should_return_an_empty_markdown(self, page_markdown: str) -> None:
                assert page_markdown == ""

        class TestWhenThePageHasItsOcrOutput:
            @pytest.fixture
            def page_markdown(self, files: FilesystemLibrary) -> str:
                publish_a_reading(files, "reading", READING_WITHOUT_ILLUSTRATION)
                return files.read_page_markdown(SLUG, KEY)

            def test_should_return_its_markdown(self, page_markdown: str) -> None:
                assert page_markdown == PAGE_MARKDOWN

    class TestThePublishReadingMethod:
        class TestWhenThePageHasNoOcrOutputYet:
            @pytest.fixture
            def published_reading(self, files: FilesystemLibrary) -> PublishedReading:
                stored_reading = publish_a_reading(files, "reading", READING)
                return capture_published_reading(files, stored_reading)

            def test_should_give_each_file_that_the_store_keeps_a_second_name_under_its_path_in_the_document(
                self, published_reading: PublishedReading
            ) -> None:
                assert published_reading.published_files == published_reading.stored_files

            def test_should_publish_every_file_of_the_reading(self, published_reading: PublishedReading) -> None:
                assert sorted(published_reading.published_files) == sorted(READING)

            def test_should_move_nothing_to_the_trash(self, published_reading: PublishedReading) -> None:
                assert published_reading.trash_folders == []

        class TestWhenThePageHasAnEarlierOcrOutput:
            @pytest.fixture
            def published_reading(self, files: FilesystemLibrary) -> PublishedReading:
                publish_a_reading(files, "earlier", EARLIER_READING)
                stored_reading = publish_a_reading(files, "later", LATER_READING)
                return capture_published_reading(files, stored_reading)

            def test_should_leave_the_names_of_the_page_on_the_files_of_the_new_reading_only(
                self, published_reading: PublishedReading
            ) -> None:
                assert published_reading.published_files == published_reading.stored_files

            def test_should_keep_only_the_new_markdown(
                self, published_reading: PublishedReading, files: FilesystemLibrary
            ) -> None:
                assert files.read_page_markdown(SLUG, KEY) == "v2"

            def test_should_keep_only_the_new_illustrations(self, published_reading: PublishedReading) -> None:
                illustrations = [path for path in published_reading.published_files if path.startswith("images/")]
                assert illustrations == [FIRST_ILLUSTRATION_PATH]

            def test_should_move_the_earlier_output_to_one_trash_folder_named_after_the_document_and_the_page(
                self, published_reading: PublishedReading
            ) -> None:
                names = [folder.name for folder in published_reading.trash_folders]
                assert [(name.startswith(f"{SLUG}-"), name.endswith(f"-ocr-{KEY}")) for name in names] == [(True, True)]

            def test_should_keep_every_file_of_the_earlier_output_in_the_trash(
                self, published_reading: PublishedReading
            ) -> None:
                assert [read_files_under(folder) for folder in published_reading.trash_folders] == [EARLIER_READING]

        class TestWhenSomeoneElsePutAFileAtANameOfThePage:
            someone_s_files = (
                ("at a path of the reading", RAW_RESULT_PATH),
                ("at an illustration named after the page that the reading lacks", f"images/{KEY}_notes.jpg"),
            )

            @pytest.fixture(params=[path for _, path in someone_s_files], ids=[name for name, _ in someone_s_files])
            def trashed_files(self, request: pytest.FixtureRequest, files: FilesystemLibrary) -> TrashedFile:
                found_path: str = request.param
                found_name = files.root / SLUG / found_path
                found_name.parent.mkdir()
                found_name.write_bytes(SOMEONE_S_NOTES)
                publish_a_reading(files, "reading", READING)
                return TrashedFile(found_path, [read_files_under(folder) for folder in sorted(files.trash.iterdir())])

            def test_should_move_it_to_the_trash_since_it_may_be_all_that_someone_has_of_it(
                self, trashed_files: TrashedFile
            ) -> None:
                assert trashed_files.trashed_contents == [{trashed_files.found_path: SOMEONE_S_NOTES}]

        class TestWhenAPathIsNotThatOfAFileOfThePage:
            refused_paths = (
                ("a path out of the document", f"../{MARKDOWN_PATH}"),
                ("an absolute path", "/etc/passwd"),
                ("the markdown of another page", "pages/20261012-201530_ffffffff.md"),
                ("the markdown of the document", "document.md"),
                ("a scan", f"scans/{KEY}.jpg"),
                ("an illustration without a number", f"images/{KEY}_.jpg"),
                ("an illustration in a nested folder", f"images/a/{KEY}_1.jpg"),
                ("a path that ends a line", f"{MARKDOWN_PATH}\n"),
                ("an empty path", ""),
            )

            @pytest.fixture(params=[path for _, path in refused_paths], ids=[name for name, _ in refused_paths])
            def publish_the_reading(
                self, request: pytest.FixtureRequest, files: FilesystemLibrary
            ) -> Callable[[], None]:
                files.write_document(SLUG, BOOK_MARKDOWN, BOOK_METADATA)
                stored_reading = store_reading(files, "reading", READING)
                (files.root / SLUG / "scans").mkdir()
                (files.root / SLUG / "scans" / f"{KEY}.jpg").write_bytes(SCAN)
                return functools.partial(files.publish_reading, SLUG, KEY, stored_reading, [*READING, request.param])

            def test_should_refuse_it(self, publish_the_reading: Callable[[], None]) -> None:
                with pytest.raises(ReadingPathRefused, match="not a file of a reading of the page"):
                    publish_the_reading()

            class TestWhenTheRefusalIsOver:
                @pytest.fixture
                def document_files(
                    self, publish_the_reading: Callable[[], None], files: FilesystemLibrary
                ) -> dict[str, bytes]:
                    with contextlib.suppress(ReadingPathRefused):
                        publish_the_reading()
                    return read_files_under(files.document_dir(SLUG))

                def test_should_have_published_nothing_and_touched_no_file_of_the_document(
                    self, document_files: dict[str, bytes]
                ) -> None:
                    assert sorted(document_files) == ["document.json", "document.md", f"scans/{KEY}.jpg"]

        class TestWhenTheDiskFailsOnThePageMarkdown:
            @pytest.fixture
            def publish_the_reading(
                self, files: FilesystemLibrary, monkeypatch: pytest.MonkeyPatch
            ) -> Callable[[], None]:
                stored_reading = store_reading(files, "reading", READING)
                monkeypatch.setattr(os, "link", refuse_the_link_of_a_markdown(os.link))
                return functools.partial(files.publish_reading, SLUG, KEY, stored_reading, list(READING))

            def test_should_fail_with_the_error_of_the_disk(self, publish_the_reading: Callable[[], None]) -> None:
                with pytest.raises(OSError, match="No space left on device"):
                    publish_the_reading()

            class TestWhenItHasFailed:
                @pytest.fixture
                def left_files(self, publish_the_reading: Callable[[], None], files: FilesystemLibrary) -> list[str]:
                    with contextlib.suppress(OSError):
                        publish_the_reading()
                    return sorted(read_files_under(files.document_dir(SLUG)))

                def test_should_leave_the_ocr_output_without_its_markdown_since_the_markdown_marks_a_complete_page(
                    self, left_files: list[str]
                ) -> None:
                    assert left_files == [f"images/{KEY}_1.jpg", f"ocr/{KEY}.json"]

        class TestWhenTheFilesystemCannotSyncADirectory:
            @pytest.fixture
            def published_reading(self, files: FilesystemLibrary, monkeypatch: pytest.MonkeyPatch) -> PublishedReading:
                publish_a_reading(files, "earlier", EARLIER_READING)
                fail_directory_syncs(monkeypatch, errno.EINVAL)
                stored_reading = publish_a_reading(files, "later", LATER_READING)
                return capture_published_reading(files, stored_reading)

            def test_should_publish_the_reading_all_the_same_since_every_reading_would_fail_there_otherwise(
                self, published_reading: PublishedReading
            ) -> None:
                assert published_reading.published_files == published_reading.stored_files

    class TestTheTrashPageMethod:
        class TestWhenThePageHasAScanAndAnOcrOutput:
            @pytest.fixture(autouse=True)
            def page_trash(self, files: FilesystemLibrary) -> Path | None:
                files.publish_scan(SLUG, KEY, "jpg", store_scan(files))
                publish_a_reading(files, "reading", READING_WITHOUT_ILLUSTRATION)
                return files.trash_page(SLUG, KEY, "jpg")

            def test_should_move_the_scan_to_the_trash_folder_it_returns(self, page_trash: Path | None) -> None:
                assert page_trash is not None
                assert read_files_under(page_trash).get(f"scans/{KEY}.jpg") == SCAN

            def test_should_move_the_markdown_to_the_trash_folder_it_returns(self, page_trash: Path | None) -> None:
                assert page_trash is not None
                assert f"pages/{KEY}.md" in read_files_under(page_trash)

            def test_should_leave_no_scan_in_the_document_folder(self, files: FilesystemLibrary) -> None:
                assert not (files.root / SLUG / "scans" / f"{KEY}.jpg").exists()

        class TestWhenThePageHasNoFile:
            @pytest.fixture
            def page_trash(self, files: FilesystemLibrary) -> Path | None:
                return files.trash_page(SLUG, KEY, "jpg")

            def test_should_return_none_since_there_is_nothing_to_move(self, page_trash: Path | None) -> None:
                assert page_trash is None

    class TestTheTrashDocumentMethod:
        class TestWhenTheDocumentFolderExists:
            @pytest.fixture(autouse=True)
            def document_trash(self, files: FilesystemLibrary) -> Path | None:
                return files.trash_document(SLUG)

            def test_should_move_the_folder_into_the_trash(
                self, files: FilesystemLibrary, document_trash: Path | None
            ) -> None:
                assert document_trash is not None
                assert document_trash.parent == files.root / TRASH_DIR

            def test_should_leave_no_document_folder(self, files: FilesystemLibrary) -> None:
                assert not (files.root / SLUG).exists()

            class TestWhenTheDocumentIsTrashedAgain:
                @pytest.fixture
                def second_trash(self, files: FilesystemLibrary, document_trash: Path | None) -> Path | None:
                    return files.trash_document(SLUG)

                def test_should_return_none_since_there_is_no_folder_left(self, second_trash: Path | None) -> None:
                    assert second_trash is None

        class TestWhenADocumentOfTheSameSlugWasTrashedJustBefore:
            @pytest.fixture
            def trashed_twice(self, files: FilesystemLibrary) -> TrashedTwice:
                first_trash = files.trash_document(SLUG)
                files.create_folder(SLUG)
                return TrashedTwice(first_trash=first_trash, second_trash=files.trash_document(SLUG))

            def test_should_give_the_second_trash_folder_another_name(self, trashed_twice: TrashedTwice) -> None:
                assert None not in trashed_twice
                assert trashed_twice.first_trash != trashed_twice.second_trash

            def test_should_keep_both_trash_folders(self, trashed_twice: TrashedTwice) -> None:
                assert [folder is not None and folder.exists() for folder in trashed_twice] == [True, True]

    class TestTheHasDocumentMarkdownMethod:
        class TestWhenTheDocumentIsWritten:
            @pytest.fixture
            def has_document_markdown(self, files: FilesystemLibrary) -> bool:
                files.write_document(SLUG, BOOK_MARKDOWN, BOOK_METADATA)
                return files.has_document_markdown(SLUG)

            def test_should_return_true(self, has_document_markdown: bool) -> None:
                assert has_document_markdown is True

        class TestWhenTheDocumentIsNotWrittenYet:
            @pytest.fixture
            def has_document_markdown(self, files: FilesystemLibrary) -> bool:
                return files.has_document_markdown(SLUG)

            def test_should_return_false(self, has_document_markdown: bool) -> None:
                assert has_document_markdown is False

    class TestTheReadDocumentMarkdownMethod:
        class TestWhenTheDocumentIsWritten:
            @pytest.fixture
            def document_markdown(self, files: FilesystemLibrary) -> str:
                files.write_document(SLUG, BOOK_MARKDOWN, BOOK_METADATA)
                return files.read_document_markdown(SLUG)

            def test_should_return_its_markdown(self, document_markdown: str) -> None:
                assert document_markdown == BOOK_MARKDOWN

        class TestWhenTheDocumentIsNotWrittenYet:
            @pytest.fixture
            def read_document_markdown(self, files: FilesystemLibrary) -> Callable[[], str]:
                return functools.partial(files.read_document_markdown, SLUG)

            def test_should_raise_file_not_found_error(self, read_document_markdown: Callable[[], str]) -> None:
                with pytest.raises(FileNotFoundError, match=r"document\.md"):
                    read_document_markdown()

    class TestTheResolveDocumentFileMethod:
        class TestWhenThePathIsNotThatOfAServableFile:
            refused_paths = (
                ("a path through the parent folder", RefusedPath("../book/document.md", ("document.md",))),
                ("an absolute path", RefusedPath("/etc/passwd", ())),
                ("a path climbing out of a subfolder", RefusedPath("pages/../../../etc/passwd", ("../../etc/passwd",))),
                (
                    "an encoded path climbing out of a subfolder",
                    RefusedPath("pages/..%2f..%2fx.md", ("pages/..%2f..%2fx.md",)),
                ),
                ("a page that is not markdown", RefusedPath("pages/x.txt", ("pages/x.txt",))),
                ("a hidden illustration", RefusedPath("images/.hidden.jpg", ("images/.hidden.jpg",))),
                ("a scan that is not a jpeg png or webp image", RefusedPath("scans/x.gif", ("scans/x.gif",))),
                ("an ocr result that is not json", RefusedPath("ocr/x.md", ("ocr/x.md",))),
                ("a file named as a folder", RefusedPath("document.md/", ("document.md",))),
                ("a subfolder", RefusedPath("pages/", ("pages/x.txt",))),
                ("an illustration in a nested folder", RefusedPath("images/a/b.jpg", ("images/a/b.jpg",))),
                ("a backslash", RefusedPath("pages\\x.md", ("pages\\x.md",))),
                ("an empty path", RefusedPath("", ())),
            )

            @pytest.fixture(
                params=[refused_path for _, refused_path in refused_paths], ids=[name for name, _ in refused_paths]
            )
            def resolved_file(self, request: pytest.FixtureRequest, files: FilesystemLibrary) -> Path | None:
                refused_path: RefusedPath = request.param
                write_files(files.document_dir(SLUG), refused_path.files_it_names)
                return files.resolve_document_file(SLUG, refused_path.path)

            def test_should_return_none(self, resolved_file: Path | None) -> None:
                assert resolved_file is None

        class TestWhenAPageIsALinkOutOfTheFolder:
            @pytest.fixture
            def resolved_file(self, files: FilesystemLibrary, tmp_path: Path) -> Path | None:
                secret = tmp_path / "secret.md"
                secret.write_text("secret")
                pages = files.document_dir(SLUG) / "pages"
                pages.mkdir()
                (pages / "evil.md").symlink_to(secret)
                return files.resolve_document_file(SLUG, "pages/evil.md")

            def test_should_return_none(self, resolved_file: Path | None) -> None:
                assert resolved_file is None

        class TestWhenThePathIsThatOfAnIllustrationOfAPage:
            @pytest.fixture
            def illustration(self, files: FilesystemLibrary) -> Path | None:
                write_a_page_and_its_document(files)
                return files.resolve_document_file(SLUG, f"images/{KEY}_1.jpg")

            def test_should_return_the_path_of_the_illustration(self, illustration: Path | None) -> None:
                assert illustration is not None
                assert illustration.read_bytes() == ILLUSTRATION

    class TestTheExportEntriesMethod:
        class TestWhenTheScansAreLeftOut:
            @pytest.fixture
            def archive_names(self, files: FilesystemLibrary) -> list[str]:
                write_a_page_and_its_document(files)
                return [name for name, _ in files.export_entries(SLUG, include_scans=False)]

            def test_should_list_the_document_then_each_page_s_markdown_illustrations_and_ocr_result(
                self, archive_names: list[str]
            ) -> None:
                assert archive_names == [
                    "book/document.md",
                    "book/document.json",
                    f"book/pages/{KEY}.md",
                    f"book/images/{KEY}_1.jpg",
                    f"book/ocr/{KEY}.json",
                ]

        class TestWhenTheScansAreIncluded:
            @pytest.fixture
            def archive_names(self, files: FilesystemLibrary) -> list[str]:
                write_a_page_and_its_document(files)
                return [name for name, _ in files.export_entries(SLUG, include_scans=True)]

            def test_should_list_the_scans_too(self, archive_names: list[str]) -> None:
                assert f"book/scans/{KEY}.jpg" in archive_names
