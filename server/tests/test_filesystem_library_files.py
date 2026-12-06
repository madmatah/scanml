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
LONGER_KEY = f"{KEY}_1"
LONGER_KEY_ILLUSTRATION_PATH = f"images/{LONGER_KEY}_2.jpg"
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


def refuse_the_links_into_a_pages_folder(link: Callable[..., None]) -> Callable[..., None]:
    def link_all_but_into_a_pages_folder(source: object, destination: str | Path, **options: object) -> None:
        if Path(destination).parent.name == "pages":
            raise OSError(errno.ENOSPC, "No space left on device")
        link(source, destination, **options)

    return link_all_but_into_a_pages_folder


def locate_stored_page(files: FilesystemLibrary) -> Path:
    return files.root / ".store" / "page"


def store_reading(files: FilesystemLibrary, name: str, contents: Mapping[str, bytes]) -> Path:
    stored_reading = locate_stored_page(files) / "readings" / name
    for path, content in contents.items():
        (stored_reading / path).parent.mkdir(parents=True, exist_ok=True)
        (stored_reading / path).write_bytes(content)
    return stored_reading


def publish_a_reading(
    files: FilesystemLibrary, name: str, contents: Mapping[str, bytes], *, page_has_reading: bool = False
) -> Path:
    stored_reading = store_reading(files, name, contents)
    files.publish_reading(
        SLUG,
        KEY,
        stored_reading,
        list(contents),
        stored_page=locate_stored_page(files),
        page_has_reading=page_has_reading,
    )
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


class ReadingPublishedOverAnother(NamedTuple):
    stored_files: dict[str, tuple[int, int]]
    published_files: dict[str, tuple[int, int]]
    earlier_reading_contents: dict[str, bytes]
    trash_folders: list[Path]


class ReadingPublishedOverFiles(NamedTuple):
    stored_files: dict[str, tuple[int, int]]
    published_files: dict[str, tuple[int, int]]
    found_files: dict[str, tuple[int, int]]
    trash_folder_names: list[str]
    trashed_files: list[dict[str, tuple[int, int]]]


class ReadingPublishedBesideAnImage(NamedTuple):
    found_images: dict[str, tuple[int, int]]
    left_images: dict[str, tuple[int, int]]
    trash_folders: list[Path]


class EarlierOutput(NamedTuple):
    put_the_output: Callable[[FilesystemLibrary, Path], None]
    trashed_markdowns: list[bytes]


class MarkdownLeftByAFailure(NamedTuple):
    is_at_its_name: bool
    trashed_markdowns: list[bytes]


class FailedPublicationOverAReading(NamedTuple):
    earlier_markdown: tuple[int, int]
    published_markdowns: list[tuple[int, int]]
    trash_folders: list[Path]


def put_file(files: FilesystemLibrary, path: str, content: bytes) -> None:
    name = files.document_dir(SLUG) / path
    name.parent.mkdir(parents=True, exist_ok=True)
    name.write_bytes(content)


def put_notes_at_the_raw_result(files: FilesystemLibrary, stored_reading: Path) -> None:
    put_file(files, RAW_RESULT_PATH, SOMEONE_S_NOTES)


def put_a_copy_of_the_stored_markdown(files: FilesystemLibrary, stored_reading: Path) -> None:
    put_file(files, MARKDOWN_PATH, (stored_reading / MARKDOWN_PATH).read_bytes())


def put_a_symbolic_link_to_the_stored_markdown(files: FilesystemLibrary, stored_reading: Path) -> None:
    name = files.document_dir(SLUG) / MARKDOWN_PATH
    name.parent.mkdir()
    name.symlink_to(stored_reading / MARKDOWN_PATH)


def put_a_file_of_another_stored_page(files: FilesystemLibrary, stored_reading: Path) -> None:
    stored_file = files.root / ".store" / "another-page" / "readings" / "reading" / MARKDOWN_PATH
    stored_file.parent.mkdir(parents=True)
    stored_file.write_bytes(SOMEONE_S_NOTES)
    name = files.document_dir(SLUG) / MARKDOWN_PATH
    name.parent.mkdir()
    os.link(stored_file, name)


def put_a_folder_at_the_raw_result(files: FilesystemLibrary, stored_reading: Path) -> None:
    put_file(files, f"{RAW_RESULT_PATH}/notes", SOMEONE_S_NOTES)


def put_notes_at_another_illustration(files: FilesystemLibrary, stored_reading: Path) -> None:
    put_file(files, SECOND_ILLUSTRATION_PATH, SOMEONE_S_NOTES)


def put_notes_named_after_the_page(files: FilesystemLibrary) -> None:
    put_file(files, f"images/{KEY}_notes.jpg", SOMEONE_S_NOTES)


def publish_an_illustration_of_the_longer_keyed_page(files: FilesystemLibrary) -> None:
    stored_reading = files.root / ".store" / "longer-keyed-page" / "readings" / "reading"
    (stored_reading / "images").mkdir(parents=True)
    (stored_reading / LONGER_KEY_ILLUSTRATION_PATH).write_bytes(ILLUSTRATION)
    files.publish_reading(
        SLUG,
        LONGER_KEY,
        stored_reading,
        [LONGER_KEY_ILLUSTRATION_PATH],
        stored_page=stored_reading.parent.parent,
        page_has_reading=False,
    )


IMAGES_OF_ANOTHER_NAME = (
    (
        "an illustration of a page whose key is the page's, an underscore and a number",
        publish_an_illustration_of_the_longer_keyed_page,
    ),
    ("an image that someone named after the page", put_notes_named_after_the_page),
)


def put_an_output_that_the_store_lacks(files: FilesystemLibrary, stored_reading: Path) -> None:
    for path, content in EARLIER_READING.items():
        put_file(files, path, content)


def publish_the_earlier_reading(files: FilesystemLibrary, stored_reading: Path) -> None:
    publish_a_reading(files, "earlier", EARLIER_READING)


def raise_a_full_disk(*arguments: object, **options: object) -> None:
    raise OSError(errno.ENOSPC, "No space left on device")


def refuse_every_link(patch: pytest.MonkeyPatch) -> None:
    patch.setattr(os, "link", raise_a_full_disk)


def refuse_to_take_the_second_illustration_away(remove: Callable[..., None]) -> Callable[..., None]:
    def remove_all_but_the_second_illustration(name: str | Path, *arguments: object, **options: object) -> None:
        if Path(name).name == Path(SECOND_ILLUSTRATION_PATH).name:
            raise_a_full_disk()
        remove(name, *arguments, **options)

    return remove_all_but_the_second_illustration


def refuse_the_removal_of_the_second_illustration(patch: pytest.MonkeyPatch) -> None:
    patch.setattr(os, "unlink", refuse_to_take_the_second_illustration_away(os.unlink))
    patch.setattr(os, "rename", refuse_to_take_the_second_illustration_away(os.rename))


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

        class TestWhenTheNamesOfThePageAreFilesThatTheStoreKeepsForIt:
            @pytest.fixture(params=[False, True], ids=["on a page that has no reading", "on a page that has a reading"])
            def published_reading(
                self, request: pytest.FixtureRequest, files: FilesystemLibrary
            ) -> ReadingPublishedOverAnother:
                earlier_reading = publish_a_reading(files, "earlier", EARLIER_READING)
                stored_reading = publish_a_reading(files, "later", LATER_READING, page_has_reading=request.param)
                return ReadingPublishedOverAnother(
                    stored_files=identify_files_under(stored_reading),
                    published_files=identify_files_under(files.document_dir(SLUG)),
                    earlier_reading_contents=read_files_under(earlier_reading),
                    trash_folders=sorted(files.trash.iterdir()),
                )

            def test_should_leave_the_names_of_the_page_on_the_files_of_the_new_reading_only(
                self, published_reading: ReadingPublishedOverAnother
            ) -> None:
                assert published_reading.published_files == published_reading.stored_files

            def test_should_move_nothing_to_the_trash_since_the_store_keeps_the_earlier_reading(
                self, published_reading: ReadingPublishedOverAnother
            ) -> None:
                assert published_reading.trash_folders == []

            def test_should_leave_every_file_of_the_earlier_reading_in_the_store_as_it_was(
                self, published_reading: ReadingPublishedOverAnother
            ) -> None:
                assert published_reading.earlier_reading_contents == EARLIER_READING

        class TestWhenTheReadingIsPublishedAgain:
            @pytest.fixture
            def published_reading(self, files: FilesystemLibrary) -> PublishedReading:
                publish_a_reading(files, "reading", READING)
                stored_reading = publish_a_reading(files, "reading", READING, page_has_reading=True)
                return capture_published_reading(files, stored_reading)

            def test_should_leave_each_name_on_its_file_and_no_temporary_name_beside_it(
                self, published_reading: PublishedReading
            ) -> None:
                assert published_reading.published_files == published_reading.stored_files

            def test_should_move_nothing_to_the_trash(self, published_reading: PublishedReading) -> None:
                assert published_reading.trash_folders == []

        class TestWhenAFileThatTheStoreDoesNotKeepForThePageIsAtOneOfItsNames:
            files_of_someone_else = (
                ("of other content, at a path of the reading", put_notes_at_the_raw_result),
                ("a copy of the reading's own file, at its path", put_a_copy_of_the_stored_markdown),
                ("a symbolic link to the reading's own file, at its path", put_a_symbolic_link_to_the_stored_markdown),
                ("a file that the store keeps for another page", put_a_file_of_another_stored_page),
                ("a folder, at a path of the reading", put_a_folder_at_the_raw_result),
                ("at an illustration of the page that the reading lacks", put_notes_at_another_illustration),
                ("the whole output of a reading that the store does not keep", put_an_output_that_the_store_lacks),
            )

            @pytest.fixture(params=[False, True], ids=["on a page that has no reading", "on a page that has a reading"])
            def page_has_reading(self, request: pytest.FixtureRequest) -> bool:
                page_has_reading: bool = request.param
                return page_has_reading

            @pytest.fixture(
                params=[put_the_files for _, put_the_files in files_of_someone_else],
                ids=[name for name, _ in files_of_someone_else],
            )
            def published_reading(
                self, request: pytest.FixtureRequest, files: FilesystemLibrary, page_has_reading: bool
            ) -> ReadingPublishedOverFiles:
                put_the_files: Callable[[FilesystemLibrary, Path], None] = request.param
                stored_reading = store_reading(files, "reading", READING)
                put_the_files(files, stored_reading)
                found_files = identify_files_under(files.document_dir(SLUG))
                files.publish_reading(
                    SLUG,
                    KEY,
                    stored_reading,
                    list(READING),
                    stored_page=locate_stored_page(files),
                    page_has_reading=page_has_reading,
                )
                trash_folders = sorted(files.trash.iterdir())
                return ReadingPublishedOverFiles(
                    stored_files=identify_files_under(stored_reading),
                    published_files=identify_files_under(files.document_dir(SLUG)),
                    found_files=found_files,
                    trash_folder_names=[folder.name for folder in trash_folders],
                    trashed_files=[identify_files_under(folder) for folder in trash_folders],
                )

            def test_should_move_it_to_one_trash_folder_since_it_may_be_all_that_someone_has_of_it(
                self, published_reading: ReadingPublishedOverFiles
            ) -> None:
                assert (len(published_reading.found_files) > 0, published_reading.trashed_files) == (
                    True,
                    [published_reading.found_files],
                )

            def test_should_name_the_trash_folder_after_the_document_and_the_page(
                self, published_reading: ReadingPublishedOverFiles
            ) -> None:
                names = published_reading.trash_folder_names
                assert [(name.startswith(f"{SLUG}-"), name.endswith(f"-ocr-{KEY}")) for name in names] == [(True, True)]

            def test_should_leave_the_names_of_the_page_on_the_files_of_the_reading_only(
                self, published_reading: ReadingPublishedOverFiles
            ) -> None:
                assert published_reading.published_files == published_reading.stored_files

        class TestWhenAnImageWhoseNameOnlyStartsAsAnIllustrationOfThePageStands:
            @pytest.fixture(
                params=[put_the_image for _, put_the_image in IMAGES_OF_ANOTHER_NAME],
                ids=[name for name, _ in IMAGES_OF_ANOTHER_NAME],
            )
            def published_reading(
                self, request: pytest.FixtureRequest, files: FilesystemLibrary
            ) -> ReadingPublishedBesideAnImage:
                put_the_image: Callable[[FilesystemLibrary], None] = request.param
                publish_a_reading(files, "earlier", EARLIER_READING)
                put_the_image(files)
                found_images = identify_files_under(files.document_dir(SLUG) / "images")
                publish_a_reading(files, "later", READING_WITHOUT_ILLUSTRATION, page_has_reading=True)
                return ReadingPublishedBesideAnImage(
                    found_images=found_images,
                    left_images=identify_files_under(files.document_dir(SLUG) / "images"),
                    trash_folders=sorted(files.trash.iterdir()),
                )

            def test_should_leave_it_at_its_name_since_it_is_not_a_file_of_the_page(
                self, published_reading: ReadingPublishedBesideAnImage
            ) -> None:
                other_images = {
                    name: image
                    for name, image in published_reading.found_images.items()
                    if f"images/{name}" not in EARLIER_READING
                }
                assert (len(other_images), published_reading.left_images) == (1, other_images)

            def test_should_move_nothing_to_the_trash(self, published_reading: ReadingPublishedBesideAnImage) -> None:
                assert published_reading.trash_folders == []

        class TestWhenItFailsOnAPageThatHasNoReadingAndWhoseEarlierMarkdownStands:
            earlier_outputs = (
                ("of an earlier attempt, which the store keeps", EarlierOutput(publish_the_earlier_reading, [])),
                (
                    "of someone else",
                    EarlierOutput(put_an_output_that_the_store_lacks, [EARLIER_READING[MARKDOWN_PATH]]),
                ),
            )
            failures = (
                ("at its first link", refuse_every_link),
                (
                    "at the removal of an illustration that the reading lacks",
                    refuse_the_removal_of_the_second_illustration,
                ),
            )

            @pytest.fixture(params=[failure for _, failure in failures], ids=[name for name, _ in failures])
            def break_the_publication(self, request: pytest.FixtureRequest) -> Callable[[pytest.MonkeyPatch], None]:
                break_the_publication: Callable[[pytest.MonkeyPatch], None] = request.param
                return break_the_publication

            @pytest.fixture(params=[output for _, output in earlier_outputs], ids=[name for name, _ in earlier_outputs])
            def earlier_output(self, request: pytest.FixtureRequest) -> EarlierOutput:
                earlier_output: EarlierOutput = request.param
                return earlier_output

            @pytest.fixture
            def publish_the_reading(
                self,
                files: FilesystemLibrary,
                earlier_output: EarlierOutput,
                break_the_publication: Callable[[pytest.MonkeyPatch], None],
                monkeypatch: pytest.MonkeyPatch,
            ) -> Callable[[], None]:
                stored_reading = store_reading(files, "later", LATER_READING)
                earlier_output.put_the_output(files, stored_reading)
                break_the_publication(monkeypatch)
                return functools.partial(
                    files.publish_reading,
                    SLUG,
                    KEY,
                    stored_reading,
                    list(LATER_READING),
                    stored_page=locate_stored_page(files),
                    page_has_reading=False,
                )

            def test_should_fail_with_the_error_of_the_disk(self, publish_the_reading: Callable[[], None]) -> None:
                with pytest.raises(OSError, match="No space left on device"):
                    publish_the_reading()

            class TestWhenItHasFailed:
                @pytest.fixture
                def left_markdown(
                    self, publish_the_reading: Callable[[], None], files: FilesystemLibrary
                ) -> MarkdownLeftByAFailure:
                    with contextlib.suppress(OSError):
                        publish_the_reading()
                    return MarkdownLeftByAFailure(
                        is_at_its_name=os.path.lexists(files.document_dir(SLUG) / MARKDOWN_PATH),
                        trashed_markdowns=[path.read_bytes() for path in files.trash.glob(f"*/{MARKDOWN_PATH}")],
                    )

                def test_should_leave_no_markdown_at_its_name_so_that_none_stands_above_files_of_another_reading(
                    self, left_markdown: MarkdownLeftByAFailure
                ) -> None:
                    assert left_markdown.is_at_its_name is False

                def test_should_have_moved_the_markdown_to_the_trash_unless_the_store_keeps_it(
                    self, left_markdown: MarkdownLeftByAFailure, earlier_output: EarlierOutput
                ) -> None:
                    assert left_markdown.trashed_markdowns == earlier_output.trashed_markdowns

        class TestWhenItFailsOnTheMarkdownOfAPageThatHasAReading:
            @pytest.fixture
            def failed_publication(
                self, files: FilesystemLibrary, monkeypatch: pytest.MonkeyPatch
            ) -> FailedPublicationOverAReading:
                earlier_reading = publish_a_reading(files, "earlier", EARLIER_READING)
                monkeypatch.setattr(os, "link", refuse_the_links_into_a_pages_folder(os.link))
                with contextlib.suppress(OSError):
                    publish_a_reading(files, "later", LATER_READING, page_has_reading=True)
                markdown_name = files.document_dir(SLUG) / MARKDOWN_PATH
                return FailedPublicationOverAReading(
                    earlier_markdown=identify_file(earlier_reading / MARKDOWN_PATH),
                    published_markdowns=[identify_file(path) for path in markdown_name.parent.iterdir()],
                    trash_folders=sorted(files.trash.iterdir()),
                )

            def test_should_leave_the_markdown_of_its_reading_at_its_name_so_that_the_page_always_shows_a_text(
                self, failed_publication: FailedPublicationOverAReading
            ) -> None:
                assert failed_publication.published_markdowns == [failed_publication.earlier_markdown]

            def test_should_move_nothing_to_the_trash(self, failed_publication: FailedPublicationOverAReading) -> None:
                assert failed_publication.trash_folders == []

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
                return functools.partial(
                    files.publish_reading,
                    SLUG,
                    KEY,
                    stored_reading,
                    [*READING, request.param],
                    stored_page=locate_stored_page(files),
                    page_has_reading=False,
                )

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
                monkeypatch.setattr(os, "link", refuse_the_links_into_a_pages_folder(os.link))
                return functools.partial(
                    files.publish_reading,
                    SLUG,
                    KEY,
                    stored_reading,
                    list(READING),
                    stored_page=locate_stored_page(files),
                    page_has_reading=False,
                )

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
