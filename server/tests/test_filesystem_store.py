"""The store on disk (adapters/filesystem/store.py): its layout, its read-only files, a scan and a reading written
twice, the ids, extensions, keys and illustration names it refuses, what it tolerates of a filesystem, and a library
that cannot make hard links."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import shutil
import stat
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import pytest

from scanmylib.adapters.filesystem.store import FilesystemStore, HardLinksUnavailable
from scanmylib.application.ocr_engine import OutputImage, RawOcrResult
from scanmylib.application.store import (
    PublishedOcrOutput,
    ReadingAddress,
    StoredReading,
    StoredScan,
    StoreHoldsAnotherScan,
    StoreHoldsTheReading,
    StorePathRefused,
)
from scanmylib.domain.readings import FileIdentity
from scanmylib.domain.records import ReadingFile, ScanRecord
from support import fail_directory_syncs

DOCUMENT_ID = "0f000000-0000-4000-8000-000000000000"
PAGE_ID = "1f000000-0000-4000-8000-000000000000"
OTHER_PAGE_ID = "2f000000-0000-4000-8000-000000000000"
FOLDER_THAT_NO_ID_NAMES = "notes"
SCAN = b"scan"
OTHER_SCAN = b"another scan"
SCAN_RECORD = ScanRecord(sha256=hashlib.sha256(SCAN).hexdigest(), size_bytes=len(SCAN))
STORED_SCAN_PATH = f".store/{DOCUMENT_ID}/{PAGE_ID}/scan.jpg"
PUBLISHED_SCAN_PATH = "example-book/scans/20261012-201530_1f000000.jpg"
SOMEONE_S_FILE = b"a file that someone keeps"
WRITABLE_MODE = 0o644
WRITABLE_MODE_TEXT = "0o644"
READING_ID = "4f000000-0000-4000-8000-000000000000"
READING_ADDRESS = ReadingAddress(DOCUMENT_ID, PAGE_ID, READING_ID)
READING_FOLDER = f".store/{DOCUMENT_ID}/{PAGE_ID}/readings/{READING_ID}"
KEY = "20261012-201530_1f000000"
MARKDOWN = "## Chapter 1\n\nA café, as the page prints it.\n"
OTHER_MARKDOWN = "## Chapter 2\n"
FIRST_ILLUSTRATION = OutputImage(f"{KEY}_1.jpg", b"first illustration")
SECOND_ILLUSTRATION = OutputImage(f"{KEY}_2.jpg", b"second illustration")
ILLUSTRATIONS = (FIRST_ILLUSTRATION, SECOND_ILLUSTRATION)
RAW_RESULT: RawOcrResult = {
    "key": KEY,
    "request_id": None,
    "width": 1200,
    "height": 1600,
    "engine": {"name": "example-ocr", "pipeline_version": "1", "model": "Example-OCR", "backend": None},
    "timings": {"queue_s": None, "load_s": None, "infer_s": 1.5},
    "preprocess": None,
    "page_continuation": None,
    "page_numbers": ["12"],
    "images": [],
    "rejected_images": [],
    "blocks": [{"label": "text", "content": "A café", "bbox": None, "order": 1}],
}
ENCODED_MARKDOWN = MARKDOWN.encode("utf-8")
READING_CONTENTS = {
    f"images/{KEY}_1.jpg": FIRST_ILLUSTRATION.data,
    f"images/{KEY}_2.jpg": SECOND_ILLUSTRATION.data,
    f"ocr/{KEY}.json": (json.dumps(RAW_RESULT, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
    f"pages/{KEY}.md": ENCODED_MARKDOWN,
}


FIRST_ILLUSTRATION_PATH = f"images/{KEY}_1.jpg"
SECOND_ILLUSTRATION_PATH = f"images/{KEY}_2.jpg"
RAW_RESULT_PATH = f"ocr/{KEY}.json"
MARKDOWN_PATH = f"pages/{KEY}.md"
OTHER_NAMES_OF_THE_IMAGES_FOLDER = (f"{KEY}_cover.jpg", f"{KEY}0_1.jpg", f"{KEY}_1.png")
RAW_RESULT_BYTES_LIMIT = 16 * 1024 * 1024
NESTING_DEPTH_BEYOND_WHAT_THE_JSON_PARSER_READS = 200_000


class WrittenReading(NamedTuple):
    stored_reading: StoredReading
    library_files: dict[str, bytes]
    modes: set[str]


class RefusedReading(NamedTuple):
    write_the_reading: Callable[[], StoredReading]
    library_files: dict[str, bytes]
    held_files: dict[str, tuple[int, int]]


class RefusedReadingPath(NamedTuple):
    address: ReadingAddress
    key: str
    illustration_name: str
    refusal: str


ACCEPTED_KEYS = (KEY, "example-page.2")
ACCEPTED_KEY_IDS = ("a compact time and a prefix of the page's id", "another name that a document's folder serves")
REFUSED_READING_PATHS = (
    RefusedReadingPath(ReadingAddress("..", PAGE_ID, READING_ID), KEY, f"{KEY}_1.jpg", "not the id of a document"),
    RefusedReadingPath(ReadingAddress(DOCUMENT_ID, "..", READING_ID), KEY, f"{KEY}_1.jpg", "not the id of a page"),
    RefusedReadingPath(ReadingAddress(DOCUMENT_ID, PAGE_ID, ".."), KEY, f"{KEY}_1.jpg", "not the id of a reading"),
    RefusedReadingPath(
        ReadingAddress(DOCUMENT_ID, PAGE_ID, READING_ID.upper()), KEY, f"{KEY}_1.jpg", "not the id of a reading"
    ),
    RefusedReadingPath(
        ReadingAddress(DOCUMENT_ID, PAGE_ID, f"{READING_ID}/x"), KEY, f"{KEY}_1.jpg", "not the id of a reading"
    ),
    RefusedReadingPath(READING_ADDRESS, "../escaped", "../escaped_1.jpg", "not the key of a page"),
    RefusedReadingPath(READING_ADDRESS, "sub/page", "sub/page_1.jpg", "not the key of a page"),
    RefusedReadingPath(READING_ADDRESS, ".hidden", ".hidden_1.jpg", "not the key of a page"),
    RefusedReadingPath(READING_ADDRESS, "", "_1.jpg", "not the key of a page"),
    RefusedReadingPath(READING_ADDRESS, f"{KEY}\n", f"{KEY}\n_1.jpg", "not the key of a page"),
    RefusedReadingPath(READING_ADDRESS, KEY, "20261012-201530_2f000000_1.jpg", "not the name of an illustration"),
    RefusedReadingPath(READING_ADDRESS, KEY, f"{KEY}_1.png", "not the name of an illustration"),
    RefusedReadingPath(READING_ADDRESS, KEY, f"{KEY}_one.jpg", "not the name of an illustration"),
    RefusedReadingPath(READING_ADDRESS, KEY, f"{KEY}_.jpg", "not the name of an illustration"),
    RefusedReadingPath(READING_ADDRESS, KEY, f"{KEY}_1.jpg/../../x.jpg", "not the name of an illustration"),
    RefusedReadingPath(READING_ADDRESS, KEY, f"../{KEY}_1.jpg", "not the name of an illustration"),
)
REFUSED_READING_PATH_IDS = (
    "a document id that leads out of the store",
    "a page id that leads out of its document",
    "a reading id that leads out of its page",
    "a reading id in uppercase",
    "a reading id that names a folder inside another",
    "a key that leads out of the reading",
    "a key with a separator",
    "a key that starts with a dot",
    "an empty key",
    "a key that ends a line",
    "an illustration named after another page",
    "an illustration that is no jpg",
    "an illustration whose number is a word",
    "an illustration without a number",
    "an illustration whose name leads out of the reading",
    "an illustration whose name starts outside the reading",
)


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


class NameState(NamedTuple):
    file: tuple[int, int]
    mode: str
    link_count: int
    content: bytes


class AdoptedScan(NamedTuple):
    stored_scan: StoredScan | None
    published_file: tuple[int, int]
    stored_file: tuple[int, int]
    link_count: int
    library_files: dict[str, bytes]
    mode: str


class ScanLeftAlone(NamedTuple):
    stored_scan: StoredScan | None
    stored_names: list[str]
    target_before: NameState
    target: NameState


class ScanKept(NamedTuple):
    stored_scan: StoredScan | None
    held_scan: Path
    held_file: tuple[int, int]
    kept_file: tuple[int, int]
    published_before: NameState
    published_after: NameState


class RefusedAdoption(NamedTuple):
    adopt_the_scan: Callable[[], StoredScan | None]
    held_scan: Path
    held_file: tuple[int, int]
    published_scan: Path


class InterruptedAdoption(NamedTuple):
    adopt_the_scan: Callable[[], StoredScan | None]
    message: str
    store_root: Path
    taker: Path
    published_scan: Path


def write_a_writable_file(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    path.chmod(WRITABLE_MODE)


def capture_name(path: Path) -> NameState:
    status = path.lstat()
    return NameState((status.st_dev, status.st_ino), oct(status.st_mode & 0o777), status.st_nlink, path.read_bytes())


def list_names_under(folder: Path) -> list[str]:
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*"))


def capture_adopted_scan(library: Path, published_scan: Path, stored_scan: StoredScan | None) -> AdoptedScan:
    stored = library / STORED_SCAN_PATH
    return AdoptedScan(
        stored_scan=stored_scan,
        published_file=identify_file(published_scan),
        stored_file=identify_file(stored),
        link_count=stored.lstat().st_nlink,
        library_files=read_files_under(library),
        mode=oct(stored.lstat().st_mode & 0o777),
    )


def link_to_a_file_of_the_library(library: Path, published_scan: Path, bystander: Path) -> Path:
    target = library / "example-book" / "notes.jpg"
    write_a_writable_file(target, SOMEONE_S_FILE)
    published_scan.symlink_to(target)
    return target


def link_to_a_file_outside_the_library(library: Path, published_scan: Path, bystander: Path) -> Path:
    write_a_writable_file(bystander, SOMEONE_S_FILE)
    published_scan.symlink_to(bystander)
    return bystander


def make_a_directory(library: Path, published_scan: Path, bystander: Path) -> Path:
    write_a_writable_file(bystander, SOMEONE_S_FILE)
    published_scan.mkdir()
    return bystander


def leave_free(library: Path, published_scan: Path, bystander: Path) -> Path:
    write_a_writable_file(bystander, SOMEONE_S_FILE)
    return bystander


def replace_with_a_link_to(folder: Path, moved_folder: Path) -> None:
    moved_folder.parent.mkdir(parents=True, exist_ok=True)
    os.rename(folder, moved_folder)
    folder.symlink_to(moved_folder, target_is_directory=True)


def link_the_folder_of_the_document_into_the_library(library: Path, published_scan: Path, outside: Path) -> Path:
    replace_with_a_link_to(published_scan.parent.parent, library / "shelf" / "book")
    return library / "shelf" / "book" / "scans" / published_scan.name


def link_the_folder_of_the_document_out_of_the_library(library: Path, published_scan: Path, outside: Path) -> Path:
    replace_with_a_link_to(published_scan.parent.parent, outside / "book")
    return outside / "book" / "scans" / published_scan.name


def link_the_folder_of_scans_out_of_the_library(library: Path, published_scan: Path, outside: Path) -> Path:
    replace_with_a_link_to(published_scan.parent, outside / "scans")
    return outside / "scans" / published_scan.name


def replace_with_a_symbolic_link(name: Path, target: Path) -> None:
    Path(name).unlink()
    Path(name).symlink_to(target)


def replace_its_folder_with_a_link(name: Path, target: Path) -> None:
    replace_with_a_link_to(name.parent, target.parent / "moved-folder")


def identify(path: Path) -> FileIdentity:
    status = path.lstat()
    return FileIdentity(status.st_dev, status.st_ino)


class IdentifiedOutput(NamedTuple):
    ocr_output: PublishedOcrOutput
    published_files: dict[str, FileIdentity]


class IdentifiedFolders(NamedTuple):
    folders: dict[str, dict[str, FileIdentity]]
    stored_files: dict[str, FileIdentity]


class AdoptedReading(NamedTuple):
    stored_reading: StoredReading
    published_files: dict[str, FileIdentity]
    stored_files: dict[str, FileIdentity]
    link_counts: set[int]
    modes: set[str]


class RefusedReadingAdoption(NamedTuple):
    adopt_the_reading: Callable[[], StoredReading]
    reading_folder: Path
    taker: Path


def publish_the_example_output(library: Path) -> Path:
    document_folder = library / "example-book"
    for path, content in READING_CONTENTS.items():
        write_a_writable_file(document_folder / path, content)
    return document_folder


FOLDERS_THAT_LEAD_TO_THE_READING = (
    ".store",
    f".store/{DOCUMENT_ID}",
    f".store/{DOCUMENT_ID}/{PAGE_ID}",
    f".store/{DOCUMENT_ID}/{PAGE_ID}/readings",
    READING_FOLDER,
)


def record_directory_syncs(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int]]:
    """The directories synced from now on, each by its device and its inode, the syncs going on as they are."""
    sync = os.fsync
    synced_directories = []

    def sync_and_record(descriptor: int) -> None:
        status = os.fstat(descriptor)
        if stat.S_ISDIR(status.st_mode):
            synced_directories.append((status.st_dev, status.st_ino))
        sync(descriptor)

    monkeypatch.setattr(os, "fsync", sync_and_record)
    return synced_directories


def capture_adopted_reading(library: Path, document_folder: Path, stored_reading: StoredReading) -> AdoptedReading:
    stored_names = [path for path in (library / READING_FOLDER).rglob("*") if not path.is_dir()]
    return AdoptedReading(
        stored_reading=stored_reading,
        published_files={path: identify(document_folder / path) for path in READING_CONTENTS},
        stored_files={path.relative_to(library / READING_FOLDER).as_posix(): identify(path) for path in stored_names},
        link_counts={path.lstat().st_nlink for path in stored_names},
        modes={oct(path.lstat().st_mode & 0o777) for path in stored_names},
    )


def replace_with_another_file(name: Path, target: Path) -> None:
    Path(name).unlink()
    write_a_writable_file(Path(name), SOMEONE_S_FILE)


def put_a_link_to_a_raw_result_that_declares_an_engine(raw_result: Path) -> None:
    declaring_result = raw_result.parent.parent / "result-kept-elsewhere.json"
    write_a_writable_file(declaring_result, READING_CONTENTS[RAW_RESULT_PATH])
    raw_result.symlink_to(declaring_result)


def put_a_folder(raw_result: Path) -> None:
    raw_result.mkdir()


def put_a_pipe(raw_result: Path) -> None:
    os.mkfifo(raw_result)


NAMES_THAT_ARE_NO_REGULAR_FILE = (
    ("a symbolic link to a raw result that declares an engine", put_a_link_to_a_raw_result_that_declares_an_engine),
    ("a folder", put_a_folder),
    ("a pipe", put_a_pipe),
)


def put_a_link_to_a_markdown_kept_elsewhere(markdown_name: Path) -> None:
    markdown_kept_elsewhere = markdown_name.parent.parent / "markdown-kept-elsewhere.md"
    write_a_writable_file(markdown_kept_elsewhere, ENCODED_MARKDOWN)
    markdown_name.symlink_to(markdown_kept_elsewhere)


NAMES_THAT_ARE_NO_MARKDOWN_FILE = (
    ("a symbolic link to a Markdown file", put_a_link_to_a_markdown_kept_elsewhere),
    ("a folder", put_a_folder),
    ("a pipe", put_a_pipe),
)


def put_a_link_to_an_illustration_kept_elsewhere(illustration_name: Path) -> None:
    illustration_kept_elsewhere = illustration_name.parent.parent / "illustration-kept-elsewhere.jpg"
    write_a_writable_file(illustration_kept_elsewhere, FIRST_ILLUSTRATION.data)
    illustration_name.symlink_to(illustration_kept_elsewhere)


NAMES_THAT_ARE_NO_ILLUSTRATION_FILE = (
    ("a symbolic link to an illustration", put_a_link_to_an_illustration_kept_elsewhere),
    ("a folder", put_a_folder),
    ("a pipe", put_a_pipe),
)


class RefusedIllustrationRead(NamedTuple):
    read_the_illustration: Callable[[], bytes | None]
    refusal: str


class RefusedMarkdownRead(NamedTuple):
    read_the_markdown: Callable[[], str | None]
    refusal: str


def write_the_example_reading(store: FilesystemStore) -> StoredReading:
    return store.write_reading(READING_ADDRESS, KEY, MARKDOWN, ILLUSTRATIONS, RAW_RESULT)


def capture_written_reading(library: Path, stored_reading: StoredReading) -> WrittenReading:
    folder = Path(stored_reading.folder)
    return WrittenReading(
        stored_reading=stored_reading,
        library_files=read_files_under(library),
        modes={oct(path.stat().st_mode & 0o777) for path in folder.rglob("*") if path.is_file()},
    )


def refuse_the_link_of_a_markdown(link: Callable[..., None]) -> Callable[..., None]:
    def link_all_but_a_markdown(source: object, destination: object, **options: object) -> None:
        if str(destination).endswith(".md"):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        link(source, destination, **options)

    return link_all_but_a_markdown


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

    class TestTheAdoptScanMethod:
        @pytest.fixture
        def published_scan(self, library: Path) -> Path:
            path = library / PUBLISHED_SCAN_PATH
            path.parent.mkdir(parents=True)
            return path

        @pytest.fixture
        def bystander(self, tmp_path: Path) -> Path:
            return tmp_path / "outside" / "notes.jpg"

        class TestWhenTheFolderOfTheDocumentHoldsTheScanAsARegularFile:
            @pytest.fixture
            def adopted_scan(self, store: FilesystemStore, library: Path, published_scan: Path) -> AdoptedScan:
                write_a_writable_file(published_scan, SCAN)
                return capture_adopted_scan(
                    library, published_scan, store.adopt_scan(DOCUMENT_ID, PAGE_ID, "jpg", published_scan)
                )

            def test_should_return_where_it_keeps_the_scan_and_the_record_of_its_content(
                self, adopted_scan: AdoptedScan, library: Path
            ) -> None:
                assert adopted_scan.stored_scan == StoredScan(library / STORED_SCAN_PATH, SCAN_RECORD)

            def test_should_keep_the_scan_as_the_same_file_under_a_second_name_so_that_nothing_is_copied(
                self, adopted_scan: AdoptedScan
            ) -> None:
                assert (adopted_scan.stored_file, adopted_scan.link_count) == (adopted_scan.published_file, 2)

            def test_should_leave_the_scan_at_its_name_in_the_folder_of_its_document(
                self, adopted_scan: AdoptedScan
            ) -> None:
                assert adopted_scan.library_files == {PUBLISHED_SCAN_PATH: SCAN, STORED_SCAN_PATH: SCAN}

            def test_should_make_the_scan_read_only(self, adopted_scan: AdoptedScan) -> None:
                assert adopted_scan.mode == "0o444"

            class TestWhenItIsAdoptedAgainAfterAStopThatLeftItWritable:
                @pytest.fixture
                def scan_adopted_again(
                    self, store: FilesystemStore, library: Path, published_scan: Path, adopted_scan: AdoptedScan
                ) -> AdoptedScan:
                    published_scan.chmod(WRITABLE_MODE)
                    return capture_adopted_scan(
                        library, published_scan, store.adopt_scan(DOCUMENT_ID, PAGE_ID, "jpg", published_scan)
                    )

                def test_should_return_the_same_place_and_record(
                    self, scan_adopted_again: AdoptedScan, adopted_scan: AdoptedScan
                ) -> None:
                    assert scan_adopted_again.stored_scan == adopted_scan.stored_scan

                def test_should_keep_the_file_it_holds_and_make_no_other(
                    self, scan_adopted_again: AdoptedScan, adopted_scan: AdoptedScan
                ) -> None:
                    assert (scan_adopted_again.stored_file, scan_adopted_again.library_files) == (
                        adopted_scan.stored_file,
                        adopted_scan.library_files,
                    )

                def test_should_make_the_scan_read_only_again(self, scan_adopted_again: AdoptedScan) -> None:
                    assert scan_adopted_again.mode == "0o444"

        class TestWhenTheNameOfTheScanHoldsNoRegularFile:
            @pytest.fixture(
                params=[
                    link_to_a_file_of_the_library,
                    link_to_a_file_outside_the_library,
                    make_a_directory,
                    leave_free,
                ],
                ids=[
                    "but a symbolic link to a file of the library",
                    "but a symbolic link to a file outside the library",
                    "but a directory",
                    "nor anything else",
                ],
            )
            def scan_left_alone(
                self,
                request: pytest.FixtureRequest,
                store: FilesystemStore,
                library: Path,
                published_scan: Path,
                bystander: Path,
            ) -> ScanLeftAlone:
                target = request.param(library, published_scan, bystander)
                target_before = capture_name(target)
                stored_scan = store.adopt_scan(DOCUMENT_ID, PAGE_ID, "jpg", published_scan)
                return ScanLeftAlone(stored_scan, list_names_under(store.root), target_before, capture_name(target))

            def test_should_adopt_nothing(self, scan_left_alone: ScanLeftAlone) -> None:
                assert scan_left_alone.stored_scan is None

            def test_should_keep_nothing_in_the_store_for_the_page(self, scan_left_alone: ScanLeftAlone) -> None:
                assert scan_left_alone.stored_names == []

            def test_should_leave_the_file_that_a_link_leads_to_writable_and_under_its_one_name(
                self, scan_left_alone: ScanLeftAlone
            ) -> None:
                assert (scan_left_alone.target_before.mode, scan_left_alone.target) == (
                    WRITABLE_MODE_TEXT,
                    scan_left_alone.target_before,
                )

        class TestWhenThePathOfTheScanLeavesTheLibraryThroughAParentFolder:
            @pytest.fixture
            def scan_left_alone(self, store: FilesystemStore, library: Path) -> ScanLeftAlone:
                scan_outside = library / ".." / "outside" / "scans" / "20261012-201530_1f000000.jpg"
                write_a_writable_file(scan_outside, SCAN)
                target_before = capture_name(scan_outside)
                stored_scan = store.adopt_scan(DOCUMENT_ID, PAGE_ID, "jpg", scan_outside)
                return ScanLeftAlone(
                    stored_scan, list_names_under(store.root), target_before, capture_name(scan_outside)
                )

            def test_should_adopt_nothing_as_through_a_link_so_that_no_file_outside_the_library_is_taken_in(
                self, scan_left_alone: ScanLeftAlone
            ) -> None:
                assert (scan_left_alone.stored_scan, scan_left_alone.stored_names) == (None, [])

            def test_should_leave_the_file_outside_writable_and_under_its_one_name(
                self, scan_left_alone: ScanLeftAlone
            ) -> None:
                assert (
                    scan_left_alone.target_before.mode,
                    scan_left_alone.target_before.link_count,
                    scan_left_alone.target,
                ) == (WRITABLE_MODE_TEXT, 1, scan_left_alone.target_before)

        class TestWhenAFolderThatLeadsToTheScanIsASymbolicLink:
            @pytest.fixture(
                params=[
                    link_the_folder_of_the_document_into_the_library,
                    link_the_folder_of_the_document_out_of_the_library,
                    link_the_folder_of_scans_out_of_the_library,
                ],
                ids=[
                    "the folder of its document, to a directory of the library",
                    "the folder of its document, to a directory outside the library",
                    "the folder of the scans of its document",
                ],
            )
            def scan_left_alone(
                self,
                request: pytest.FixtureRequest,
                store: FilesystemStore,
                library: Path,
                published_scan: Path,
                tmp_path: Path,
            ) -> ScanLeftAlone:
                write_a_writable_file(published_scan, SCAN)
                target = request.param(library, published_scan, tmp_path / "outside")
                target_before = capture_name(target)
                stored_scan = store.adopt_scan(DOCUMENT_ID, PAGE_ID, "jpg", published_scan)
                return ScanLeftAlone(stored_scan, list_names_under(store.root), target_before, capture_name(target))

            def test_should_adopt_nothing(self, scan_left_alone: ScanLeftAlone) -> None:
                assert scan_left_alone.stored_scan is None

            def test_should_keep_nothing_in_the_store_for_the_page(self, scan_left_alone: ScanLeftAlone) -> None:
                assert scan_left_alone.stored_names == []

            def test_should_leave_the_scan_that_the_link_leads_to_writable_and_under_its_one_name(
                self, scan_left_alone: ScanLeftAlone
            ) -> None:
                assert (
                    scan_left_alone.target_before.mode,
                    scan_left_alone.target_before.link_count,
                    scan_left_alone.target,
                ) == (WRITABLE_MODE_TEXT, 1, scan_left_alone.target_before)

        class TestWhenTheStoreHoldsTheContentOfTheScanAsAnotherFile:
            @pytest.fixture
            def scan_kept(self, store: FilesystemStore, library: Path, published_scan: Path) -> ScanKept:
                held_scan = Path(store.write_scan(DOCUMENT_ID, PAGE_ID, "jpg", SCAN).location)
                held_file = identify_file(held_scan)
                write_a_writable_file(published_scan, SCAN)
                published_before = capture_name(published_scan)
                stored_scan = store.adopt_scan(DOCUMENT_ID, PAGE_ID, "jpg", published_scan)
                return ScanKept(
                    stored_scan=stored_scan,
                    held_scan=held_scan,
                    held_file=held_file,
                    kept_file=identify_file(held_scan),
                    published_before=published_before,
                    published_after=capture_name(published_scan),
                )

            def test_should_keep_the_file_it_held_and_return_its_record_since_the_store_never_overwrites_a_file(
                self, scan_kept: ScanKept
            ) -> None:
                assert (scan_kept.kept_file, scan_kept.stored_scan) == (
                    scan_kept.held_file,
                    StoredScan(scan_kept.held_scan, SCAN_RECORD),
                )

            def test_should_leave_the_copy_in_the_document_s_folder_as_it_is_a_file_of_its_own_still_writable(
                self, scan_kept: ScanKept
            ) -> None:
                assert (scan_kept.published_after, scan_kept.published_after.file != scan_kept.held_file) == (
                    scan_kept.published_before,
                    True,
                )

        class TestWhenTheStoreHoldsAnotherScanForThePage:
            @pytest.fixture
            def refused_adoption(self, store: FilesystemStore, library: Path, published_scan: Path) -> RefusedAdoption:
                held_scan = Path(store.write_scan(DOCUMENT_ID, PAGE_ID, "jpg", OTHER_SCAN).location)
                write_a_writable_file(published_scan, SCAN)
                return RefusedAdoption(
                    adopt_the_scan=lambda: store.adopt_scan(DOCUMENT_ID, PAGE_ID, "jpg", published_scan),
                    held_scan=held_scan,
                    held_file=identify_file(held_scan),
                    published_scan=published_scan,
                )

            def test_should_refuse_the_scan(self, refused_adoption: RefusedAdoption) -> None:
                with pytest.raises(StoreHoldsAnotherScan, match="the store holds another scan for the page"):
                    refused_adoption.adopt_the_scan()

            class TestWhenTheRefusalIsOver:
                @pytest.fixture(autouse=True)
                def fail_to_adopt(self, refused_adoption: RefusedAdoption) -> None:
                    with contextlib.suppress(StoreHoldsAnotherScan):
                        refused_adoption.adopt_the_scan()

                def test_should_keep_the_scan_it_held_since_the_store_never_overwrites_a_file(
                    self, refused_adoption: RefusedAdoption
                ) -> None:
                    assert (identify_file(refused_adoption.held_scan), refused_adoption.held_scan.read_bytes()) == (
                        refused_adoption.held_file,
                        OTHER_SCAN,
                    )

                def test_should_leave_the_scan_that_it_did_not_adopt_writable(
                    self, refused_adoption: RefusedAdoption
                ) -> None:
                    assert capture_name(refused_adoption.published_scan).mode == WRITABLE_MODE_TEXT

        class TestWhenAnotherFileTakesTheNameOfTheScanWhileItIsAdopted:
            @pytest.fixture(
                params=[
                    (replace_with_a_symbolic_link, os.strerror(errno.ELOOP)),
                    (replace_with_another_file, "the file changed while the store took it in"),
                ],
                ids=["a symbolic link", "another regular file"],
            )
            def interrupted_adoption(
                self,
                request: pytest.FixtureRequest,
                store: FilesystemStore,
                published_scan: Path,
                bystander: Path,
                monkeypatch: pytest.MonkeyPatch,
            ) -> InterruptedAdoption:
                replace_the_name, message = request.param
                write_a_writable_file(published_scan, SCAN)
                write_a_writable_file(bystander, SOMEONE_S_FILE)
                link: Callable[..., None] = os.link

                def replace_the_name_then_link(source: str, destination: Path, **options: object) -> None:
                    replace_the_name(published_scan, bystander)
                    link(source, destination, **options)

                monkeypatch.setattr(os, "link", replace_the_name_then_link)
                return InterruptedAdoption(
                    adopt_the_scan=lambda: store.adopt_scan(DOCUMENT_ID, PAGE_ID, "jpg", published_scan),
                    message=message,
                    store_root=store.root,
                    taker=bystander,
                    published_scan=published_scan,
                )

            def test_should_refuse_the_file_that_it_did_not_look_at(
                self, interrupted_adoption: InterruptedAdoption
            ) -> None:
                with pytest.raises(OSError, match=interrupted_adoption.message):
                    interrupted_adoption.adopt_the_scan()

            class TestWhenTheRefusalIsOver:
                @pytest.fixture(autouse=True)
                def fail_to_adopt(self, interrupted_adoption: InterruptedAdoption) -> None:
                    with contextlib.suppress(OSError):
                        interrupted_adoption.adopt_the_scan()

                def test_should_keep_no_scan_in_the_store_for_the_page(
                    self, interrupted_adoption: InterruptedAdoption
                ) -> None:
                    assert [path.name for path in interrupted_adoption.store_root.rglob("*") if not path.is_dir()] == []

                def test_should_leave_the_files_that_took_the_name_writable(
                    self, interrupted_adoption: InterruptedAdoption
                ) -> None:
                    assert {
                        capture_name(interrupted_adoption.taker).mode,
                        capture_name(interrupted_adoption.published_scan.resolve()).mode,
                    } == {WRITABLE_MODE_TEXT}

    class TestTheFindLinkedFoldersMethod:
        @pytest.fixture
        def document_folder(self, library: Path) -> Path:
            folder = library / "example-book"
            (folder / "scans").mkdir(parents=True)
            return folder

        class TestWhenNoFolderOfTheDocumentIsASymbolicLink:
            @pytest.fixture
            def linked_folders(self, store: FilesystemStore, document_folder: Path) -> list[Path]:
                return [Path(folder) for folder in store.find_linked_folders(document_folder)]

            def test_should_find_none(self, linked_folders: list[Path]) -> None:
                assert linked_folders == []

        class TestWhenTheFolderOfTheScansIsASymbolicLink:
            @pytest.fixture
            def linked_folders(self, store: FilesystemStore, document_folder: Path, tmp_path: Path) -> list[Path]:
                replace_with_a_link_to(document_folder / "scans", tmp_path / "outside" / "scans")
                return [Path(folder) for folder in store.find_linked_folders(document_folder)]

            def test_should_find_that_folder(self, linked_folders: list[Path], document_folder: Path) -> None:
                assert linked_folders == [document_folder / "scans"]

        class TestWhenTheFolderOfTheDocumentIsASymbolicLink:
            @pytest.fixture
            def linked_folders(self, store: FilesystemStore, document_folder: Path, tmp_path: Path) -> list[Path]:
                replace_with_a_link_to(document_folder, tmp_path / "outside" / "book")
                return [Path(folder) for folder in store.find_linked_folders(document_folder)]

            def test_should_find_the_folder_of_the_document_alone_since_nothing_under_it_is_adopted(
                self, linked_folders: list[Path], document_folder: Path
            ) -> None:
                assert linked_folders == [document_folder]

    class TestTheCheckKeyMethod:
        class TestWhenTheKeyNamesNoFileOfAPage:
            @pytest.fixture
            def check_the_key(self, store: FilesystemStore) -> Callable[[], None]:
                return lambda: store.check_key("a key/of another folder")

            def test_should_refuse_it(self, check_the_key: Callable[[], None]) -> None:
                with pytest.raises(StorePathRefused, match="not the key of a page: 'a key/of another folder'"):
                    check_the_key()

    class TestTheIdentifyPublishedOcrOutputMethod:
        class TestWhenTheFolderOfTheDocumentHoldsTheOutputOfThePageBesideOtherFiles:
            @pytest.fixture
            def identified_output(self, store: FilesystemStore, library: Path) -> IdentifiedOutput:
                document_folder = publish_the_example_output(library)
                for other_name in OTHER_NAMES_OF_THE_IMAGES_FOLDER:
                    write_a_writable_file(document_folder / "images" / other_name, SOMEONE_S_FILE)
                return IdentifiedOutput(
                    store.identify_published_ocr_output(KEY, document_folder),
                    {path: identify(document_folder / path) for path in READING_CONTENTS},
                )

            def test_should_identify_its_markdown_its_raw_result_and_its_numbered_illustrations_and_nothing_else(
                self, identified_output: IdentifiedOutput
            ) -> None:
                assert identified_output.ocr_output == PublishedOcrOutput(
                    MARKDOWN_PATH, identified_output.published_files, ()
                )

        class TestWhenSomethingElseThanARegularFileStandsAtANameOfThePage:
            @pytest.fixture
            def ocr_output(self, store: FilesystemStore, library: Path, tmp_path: Path) -> PublishedOcrOutput:
                document_folder = publish_the_example_output(library)
                write_a_writable_file(tmp_path / "outside" / "notes.json", SOMEONE_S_FILE)
                replace_with_a_symbolic_link(document_folder / RAW_RESULT_PATH, tmp_path / "outside" / "notes.json")
                (document_folder / FIRST_ILLUSTRATION_PATH).unlink()
                (document_folder / FIRST_ILLUSTRATION_PATH).mkdir()
                return store.identify_published_ocr_output(KEY, document_folder)

            def test_should_leave_it_out_of_the_files_and_name_it_among_the_paths_left_alone(
                self, ocr_output: PublishedOcrOutput
            ) -> None:
                assert (sorted(ocr_output.files), ocr_output.paths_left_alone) == (
                    [SECOND_ILLUSTRATION_PATH, MARKDOWN_PATH],
                    (FIRST_ILLUSTRATION_PATH, RAW_RESULT_PATH),
                )

        class TestWhenTheFolderOfTheMarkdownIsASymbolicLink:
            @pytest.fixture
            def ocr_output(self, store: FilesystemStore, library: Path, tmp_path: Path) -> PublishedOcrOutput:
                document_folder = publish_the_example_output(library)
                replace_with_a_link_to(document_folder / "pages", tmp_path / "outside" / "pages")
                return store.identify_published_ocr_output(KEY, document_folder)

            def test_should_identify_no_markdown_so_that_no_file_is_taken_in_through_the_link(
                self, ocr_output: PublishedOcrOutput
            ) -> None:
                assert sorted(ocr_output.files) == [FIRST_ILLUSTRATION_PATH, SECOND_ILLUSTRATION_PATH, RAW_RESULT_PATH]

    class TestTheIdentifyReadingFoldersMethod:
        class TestWhenTheStoreKeepsAReadingOfThePageAndAFolderThatNoIdNames:
            @pytest.fixture
            def identified_folders(self, store: FilesystemStore, library: Path) -> IdentifiedFolders:
                folder = Path(write_the_example_reading(store).folder)
                (folder.parent / FOLDER_THAT_NO_ID_NAMES).mkdir()
                return IdentifiedFolders(
                    {
                        reading_id: dict(files)
                        for reading_id, files in store.identify_reading_folders(DOCUMENT_ID, PAGE_ID).items()
                    },
                    {path: identify(folder / path) for path in READING_CONTENTS},
                )

            def test_should_give_each_file_of_the_reading_with_its_identity_under_the_id_of_the_reading(
                self, identified_folders: IdentifiedFolders
            ) -> None:
                assert identified_folders.folders == {READING_ID: identified_folders.stored_files}

        class TestWhenTheStoreKeepsNothingOfThePage:
            @pytest.fixture
            def folders(self, store: FilesystemStore) -> dict[str, dict[str, FileIdentity]]:
                return {
                    reading_id: dict(files)
                    for reading_id, files in store.identify_reading_folders(DOCUMENT_ID, PAGE_ID).items()
                }

            def test_should_give_none(self, folders: dict[str, dict[str, FileIdentity]]) -> None:
                assert folders == {}

    class TestTheAdoptReadingMethod:
        class TestWhenTheFolderOfTheDocumentHoldsTheOutputAsRegularFiles:
            @pytest.fixture
            def adopted_reading(self, store: FilesystemStore, library: Path) -> AdoptedReading:
                document_folder = publish_the_example_output(library)
                published_files = store.identify_published_ocr_output(KEY, document_folder).files
                stored_reading = store.adopt_reading(READING_ADDRESS, KEY, document_folder, published_files)
                return capture_adopted_reading(library, document_folder, stored_reading)

            def test_should_return_its_folder_and_the_record_of_each_file_the_markdown_last(
                self, adopted_reading: AdoptedReading, library: Path
            ) -> None:
                assert adopted_reading.stored_reading == StoredReading(
                    library / READING_FOLDER,
                    tuple(
                        ReadingFile(path, hashlib.sha256(content).hexdigest(), len(content))
                        for path, content in READING_CONTENTS.items()
                    ),
                )

            def test_should_keep_each_file_as_the_published_file_itself_under_a_second_name(
                self, adopted_reading: AdoptedReading
            ) -> None:
                assert (adopted_reading.stored_files, adopted_reading.link_counts) == (
                    adopted_reading.published_files,
                    {2},
                )

            def test_should_make_each_file_read_only(self, adopted_reading: AdoptedReading) -> None:
                assert adopted_reading.modes == {"0o444"}

        class TestWhenAStopLeftTheFolderWithSomeOfTheFilesOneStillWritable:
            @pytest.fixture
            def adopted_reading(self, store: FilesystemStore, library: Path) -> AdoptedReading:
                document_folder = publish_the_example_output(library)
                published_files = store.identify_published_ocr_output(KEY, document_folder).files
                for path in (FIRST_ILLUSTRATION_PATH, RAW_RESULT_PATH):
                    (library / READING_FOLDER / path).parent.mkdir(parents=True, exist_ok=True)
                    os.link(document_folder / path, library / READING_FOLDER / path)
                (document_folder / FIRST_ILLUSTRATION_PATH).chmod(0o444)
                stored_reading = store.adopt_reading(READING_ADDRESS, KEY, document_folder, published_files)
                return capture_adopted_reading(library, document_folder, stored_reading)

            def test_should_complete_the_folder_with_the_files_it_lacks_and_make_no_other_file(
                self, adopted_reading: AdoptedReading
            ) -> None:
                assert (adopted_reading.stored_files, adopted_reading.link_counts) == (
                    adopted_reading.published_files,
                    {2},
                )

            def test_should_record_every_file_of_the_folder(self, adopted_reading: AdoptedReading) -> None:
                assert [file.path for file in adopted_reading.stored_reading.files] == list(READING_CONTENTS)

            def test_should_end_with_every_file_read_only(self, adopted_reading: AdoptedReading) -> None:
                assert adopted_reading.modes == {"0o444"}

        class TestWhenAStopLeftTheWholeFolderBeforeTheNamesThatLeadToItWereSynced:
            @pytest.fixture
            def folders_never_synced(
                self, store: FilesystemStore, library: Path, monkeypatch: pytest.MonkeyPatch
            ) -> list[str]:
                document_folder = publish_the_example_output(library)
                published_files = store.identify_published_ocr_output(KEY, document_folder).files
                for path in READING_CONTENTS:
                    (library / READING_FOLDER / path).parent.mkdir(parents=True, exist_ok=True)
                    os.link(document_folder / path, library / READING_FOLDER / path)
                synced_directories = record_directory_syncs(monkeypatch)
                store.adopt_reading(READING_ADDRESS, KEY, document_folder, published_files)
                return [
                    folder
                    for folder in FOLDERS_THAT_LEAD_TO_THE_READING
                    if ((library / folder).stat().st_dev, (library / folder).stat().st_ino) not in synced_directories
                ]

            def test_should_sync_every_folder_that_leads_to_the_reading_so_that_its_row_never_outlives_its_files(
                self, folders_never_synced: list[str]
            ) -> None:
                assert folders_never_synced == []

        class TestWhenAFileIsNoLongerTheOneThatWasIdentified:
            @pytest.fixture(
                params=[replace_with_another_file, replace_with_a_symbolic_link, replace_its_folder_with_a_link],
                ids=["but another regular file", "but a symbolic link", "but reached through a linked folder"],
            )
            def refused_adoption(
                self, request: pytest.FixtureRequest, store: FilesystemStore, library: Path, tmp_path: Path
            ) -> RefusedReadingAdoption:
                document_folder = publish_the_example_output(library)
                published_files = store.identify_published_ocr_output(KEY, document_folder).files
                taker = tmp_path / "outside" / "notes.md"
                write_a_writable_file(taker, SOMEONE_S_FILE)
                request.param(document_folder / MARKDOWN_PATH, taker)
                return RefusedReadingAdoption(
                    adopt_the_reading=lambda: store.adopt_reading(
                        READING_ADDRESS, KEY, document_folder, published_files
                    ),
                    reading_folder=library / READING_FOLDER,
                    taker=taker,
                )

            def test_should_refuse_the_file_that_it_did_not_identify(
                self, refused_adoption: RefusedReadingAdoption
            ) -> None:
                with pytest.raises(OSError, match="the file changed while the store took it in"):
                    refused_adoption.adopt_the_reading()

            class TestWhenTheRefusalIsOver:
                @pytest.fixture(autouse=True)
                def fail_to_adopt(self, refused_adoption: RefusedReadingAdoption) -> None:
                    with contextlib.suppress(OSError):
                        refused_adoption.adopt_the_reading()

                def test_should_keep_in_the_folder_the_files_taken_in_before_it_and_no_markdown(
                    self, refused_adoption: RefusedReadingAdoption
                ) -> None:
                    assert sorted(read_files_under(refused_adoption.reading_folder)) == [
                        FIRST_ILLUSTRATION_PATH,
                        SECOND_ILLUSTRATION_PATH,
                        RAW_RESULT_PATH,
                    ]

                def test_should_leave_the_file_that_took_the_name_writable_and_under_its_one_name(
                    self, refused_adoption: RefusedReadingAdoption
                ) -> None:
                    taker = capture_name(refused_adoption.taker)
                    assert (taker.mode, taker.link_count) == (WRITABLE_MODE_TEXT, 1)

        class TestWhenTheFolderHoldsAnotherFileAtThePathOfOne:
            @pytest.fixture
            def refused_adoption(self, store: FilesystemStore, library: Path) -> RefusedReadingAdoption:
                document_folder = publish_the_example_output(library)
                published_files = store.identify_published_ocr_output(KEY, document_folder).files
                held_file = library / READING_FOLDER / FIRST_ILLUSTRATION_PATH
                write_a_writable_file(held_file, SOMEONE_S_FILE)
                return RefusedReadingAdoption(
                    adopt_the_reading=lambda: store.adopt_reading(
                        READING_ADDRESS, KEY, document_folder, published_files
                    ),
                    reading_folder=library / READING_FOLDER,
                    taker=held_file,
                )

            def test_should_refuse_to_replace_it(self, refused_adoption: RefusedReadingAdoption) -> None:
                with pytest.raises(FileExistsError, match=os.strerror(errno.EEXIST)):
                    refused_adoption.adopt_the_reading()

            class TestWhenTheRefusalIsOver:
                @pytest.fixture(autouse=True)
                def fail_to_adopt(self, refused_adoption: RefusedReadingAdoption) -> None:
                    with contextlib.suppress(FileExistsError):
                        refused_adoption.adopt_the_reading()

                def test_should_keep_the_file_it_held_as_it_was_since_the_store_never_overwrites_a_file(
                    self, refused_adoption: RefusedReadingAdoption
                ) -> None:
                    assert (
                        read_files_under(refused_adoption.reading_folder),
                        capture_name(refused_adoption.taker).mode,
                    ) == ({FIRST_ILLUSTRATION_PATH: SOMEONE_S_FILE}, WRITABLE_MODE_TEXT)

        class TestWhenAPathIsNotOneOfAReadingOfThePage:
            @pytest.fixture
            def refused_adoption(self, store: FilesystemStore, library: Path) -> RefusedReadingAdoption:
                document_folder = publish_the_example_output(library)
                published_files = dict(store.identify_published_ocr_output(KEY, document_folder).files)
                write_a_writable_file(document_folder / "notes.md", SOMEONE_S_FILE)
                published_files["notes.md"] = identify(document_folder / "notes.md")
                return RefusedReadingAdoption(
                    adopt_the_reading=lambda: store.adopt_reading(
                        READING_ADDRESS, KEY, document_folder, published_files
                    ),
                    reading_folder=library / READING_FOLDER,
                    taker=document_folder / "notes.md",
                )

            def test_should_refuse_the_path(self, refused_adoption: RefusedReadingAdoption) -> None:
                with pytest.raises(StorePathRefused, match="not a file of a reading of the page"):
                    refused_adoption.adopt_the_reading()

            class TestWhenTheRefusalIsOver:
                @pytest.fixture(autouse=True)
                def fail_to_adopt(self, refused_adoption: RefusedReadingAdoption) -> None:
                    with contextlib.suppress(StorePathRefused):
                        refused_adoption.adopt_the_reading()

                def test_should_have_made_no_folder_for_the_reading(
                    self, refused_adoption: RefusedReadingAdoption
                ) -> None:
                    assert refused_adoption.reading_folder.exists() is False

    class TestTheReadDeclaredEngineMethod:
        class TestWhenTheRawResultOfTheReadingDeclaresItsEngine:
            @pytest.fixture
            def declared_engine(self, store: FilesystemStore) -> object:
                write_the_example_reading(store)
                return store.read_declared_engine(READING_ADDRESS, KEY)

            def test_should_give_what_it_declares_as_it_is(self, declared_engine: object) -> None:
                assert declared_engine == RAW_RESULT["engine"]

        class TestWhenTheReadingHasNoRawResult:
            @pytest.fixture
            def declared_engine(self, store: FilesystemStore) -> object:
                return store.read_declared_engine(READING_ADDRESS, KEY)

            def test_should_give_nothing(self, declared_engine: object) -> None:
                assert declared_engine is None

        class TestWhenSomethingElseThanARegularFileStandsAtTheNameOfItsRawResult:
            @pytest.fixture(
                params=[put_the_name for _, put_the_name in NAMES_THAT_ARE_NO_REGULAR_FILE],
                ids=[name for name, _ in NAMES_THAT_ARE_NO_REGULAR_FILE],
            )
            def declared_engine(self, request: pytest.FixtureRequest, store: FilesystemStore, library: Path) -> object:
                put_the_name: Callable[[Path], None] = request.param
                raw_result = library / READING_FOLDER / RAW_RESULT_PATH
                raw_result.parent.mkdir(parents=True)
                put_the_name(raw_result)
                return store.read_declared_engine(READING_ADDRESS, KEY)

            def test_should_give_nothing_since_it_reads_no_link_and_nothing_that_is_no_file(
                self, declared_engine: object
            ) -> None:
                assert declared_engine is None

        class TestWhenTheRawResultOfTheReadingDoesNotRead:
            @pytest.fixture(
                params=[
                    b'{"engine": {"name": "example-ocr"',
                    b'[{"engine": {"name": "example-ocr"}}]',
                    b"\xff\xfe not text",
                    b"[" * NESTING_DEPTH_BEYOND_WHAT_THE_JSON_PARSER_READS,
                    b'{"engine": {"name": "example-ocr"}}' + b" " * RAW_RESULT_BYTES_LIMIT,
                ],
                ids=["cut short", "no object", "no text", "nested too deep", "larger than a result may be"],
            )
            def declared_engine(self, request: pytest.FixtureRequest, store: FilesystemStore, library: Path) -> object:
                write_a_writable_file(library / READING_FOLDER / RAW_RESULT_PATH, request.param)
                return store.read_declared_engine(READING_ADDRESS, KEY)

            def test_should_give_nothing_so_that_the_identity_of_its_engine_stays_unknown(
                self, declared_engine: object
            ) -> None:
                assert declared_engine is None

    class TestTheReadReadingMarkdownMethod:
        class TestWhenTheStoreKeepsTheMarkdownOfTheReading:
            @pytest.fixture
            def markdown(self, store: FilesystemStore) -> str | None:
                write_the_example_reading(store)
                return store.read_reading_markdown(READING_ADDRESS, KEY)

            def test_should_give_its_text(self, markdown: str | None) -> None:
                assert markdown == MARKDOWN

        class TestWhenTheStoreKeepsNoMarkdownForTheReading:
            @pytest.fixture
            def markdown(self, store: FilesystemStore) -> str | None:
                return store.read_reading_markdown(READING_ADDRESS, KEY)

            def test_should_give_nothing_so_that_a_missing_text_is_told_from_an_empty_one(
                self, markdown: str | None
            ) -> None:
                assert markdown is None

        class TestWhenTheMarkdownOfTheReadingIsEmpty:
            @pytest.fixture
            def markdown(self, store: FilesystemStore) -> str | None:
                store.write_reading(READING_ADDRESS, KEY, "", (), RAW_RESULT)
                return store.read_reading_markdown(READING_ADDRESS, KEY)

            def test_should_give_an_empty_text_as_a_blank_page_has(self, markdown: str | None) -> None:
                assert markdown == ""

        class TestWhenSomethingElseThanARegularFileStandsAtTheNameOfItsMarkdown:
            @pytest.fixture(
                params=[put_the_name for _, put_the_name in NAMES_THAT_ARE_NO_MARKDOWN_FILE],
                ids=[name for name, _ in NAMES_THAT_ARE_NO_MARKDOWN_FILE],
            )
            def markdown(self, request: pytest.FixtureRequest, store: FilesystemStore, library: Path) -> str | None:
                put_the_name: Callable[[Path], None] = request.param
                markdown_name = library / READING_FOLDER / MARKDOWN_PATH
                markdown_name.parent.mkdir(parents=True)
                put_the_name(markdown_name)
                return store.read_reading_markdown(READING_ADDRESS, KEY)

            def test_should_give_nothing_since_it_reads_no_link_and_nothing_that_is_no_file(
                self, markdown: str | None
            ) -> None:
                assert markdown is None

        class TestWhenTheMarkdownHoldsBytesThatAreNoText:
            @pytest.fixture
            def markdown(self, store: FilesystemStore, library: Path) -> str | None:
                write_a_writable_file(library / READING_FOLDER / MARKDOWN_PATH, b"A caf\xff, as the disk kept it.\n")
                return store.read_reading_markdown(READING_ADDRESS, KEY)

            def test_should_replace_them_and_give_the_rest_of_the_text(self, markdown: str | None) -> None:
                assert markdown == "A caf\N{REPLACEMENT CHARACTER}, as the disk kept it.\n"

        class TestWhenAnIdOrTheKeyIsOutsideItsFormat:
            @pytest.fixture(
                params=[
                    (ReadingAddress("..", PAGE_ID, READING_ID), KEY, "not the id of a document"),
                    (ReadingAddress(DOCUMENT_ID, "example-book", READING_ID), KEY, "not the id of a page"),
                    (ReadingAddress(DOCUMENT_ID, PAGE_ID, "../.."), KEY, "not the id of a reading"),
                    (READING_ADDRESS, "../escaped", "not the key of a page"),
                ],
                ids=[
                    "a document id that leads out of the store",
                    "a page id that is a slug",
                    "a reading id that leads out of its page",
                    "a key that leads out of its reading",
                ],
            )
            def refused_read(self, request: pytest.FixtureRequest, store: FilesystemStore) -> RefusedMarkdownRead:
                address, key, refusal = request.param
                return RefusedMarkdownRead(lambda: store.read_reading_markdown(address, key), refusal)

            def test_should_refuse_to_build_a_path_from_it(self, refused_read: RefusedMarkdownRead) -> None:
                with pytest.raises(StorePathRefused, match=refused_read.refusal):
                    refused_read.read_the_markdown()

    class TestTheReadReadingIllustrationMethod:
        class TestWhenTheStoreKeepsTheIllustrationOfTheReading:
            @pytest.fixture
            def illustration(self, store: FilesystemStore) -> bytes | None:
                write_the_example_reading(store)
                return store.read_reading_illustration(READING_ADDRESS, KEY, SECOND_ILLUSTRATION.filename)

            def test_should_give_its_bytes(self, illustration: bytes | None) -> None:
                assert illustration == SECOND_ILLUSTRATION.data

        class TestWhenTheStoreKeepsNoSuchIllustrationForTheReading:
            @pytest.fixture
            def illustration(self, store: FilesystemStore) -> bytes | None:
                store.write_reading(READING_ADDRESS, KEY, MARKDOWN, (FIRST_ILLUSTRATION,), RAW_RESULT)
                return store.read_reading_illustration(READING_ADDRESS, KEY, SECOND_ILLUSTRATION.filename)

            def test_should_give_nothing(self, illustration: bytes | None) -> None:
                assert illustration is None

        class TestWhenSomethingElseThanARegularFileStandsAtTheNameOfTheIllustration:
            @pytest.fixture(
                params=[put_the_name for _, put_the_name in NAMES_THAT_ARE_NO_ILLUSTRATION_FILE],
                ids=[name for name, _ in NAMES_THAT_ARE_NO_ILLUSTRATION_FILE],
            )
            def illustration(
                self, request: pytest.FixtureRequest, store: FilesystemStore, library: Path
            ) -> bytes | None:
                put_the_name: Callable[[Path], None] = request.param
                illustration_name = library / READING_FOLDER / "images" / FIRST_ILLUSTRATION.filename
                illustration_name.parent.mkdir(parents=True)
                put_the_name(illustration_name)
                return store.read_reading_illustration(READING_ADDRESS, KEY, FIRST_ILLUSTRATION.filename)

            def test_should_give_nothing_since_it_reads_no_link_and_nothing_that_is_no_file(
                self, illustration: bytes | None
            ) -> None:
                assert illustration is None

        class TestWhenTheKeyOrTheNameIsOutsideItsFormat:
            @pytest.fixture(
                params=[
                    ("../escaped", FIRST_ILLUSTRATION.filename, "not the key of a page"),
                    (KEY, "../../pages/escaped.jpg", "not the name of an illustration"),
                    (KEY, f"{KEY}_cover.jpg", "not the name of an illustration"),
                ],
                ids=[
                    "a key that leads out of its reading",
                    "a name that leads out of the illustrations",
                    "a name that is not the page's key and a number",
                ],
            )
            def refused_read(self, request: pytest.FixtureRequest, store: FilesystemStore) -> RefusedIllustrationRead:
                key, name, refusal = request.param
                return RefusedIllustrationRead(
                    lambda: store.read_reading_illustration(READING_ADDRESS, key, name), refusal
                )

            def test_should_refuse_to_build_a_path_from_it(self, refused_read: RefusedIllustrationRead) -> None:
                with pytest.raises(StorePathRefused, match=refused_read.refusal):
                    refused_read.read_the_illustration()

    class TestTheWriteReadingMethod:
        class TestWhenThePageHasNoReadingUnderTheId:
            @pytest.fixture
            def written_reading(self, store: FilesystemStore, library: Path) -> WrittenReading:
                return capture_written_reading(library, write_the_example_reading(store))

            def test_should_keep_the_reading_in_a_folder_of_its_page_named_after_its_id_as_a_document_lays_a_page_out(
                self, written_reading: WrittenReading
            ) -> None:
                assert written_reading.library_files == {
                    f"{READING_FOLDER}/{path}": content for path, content in READING_CONTENTS.items()
                }

            def test_should_return_the_folder_that_holds_the_reading(
                self, written_reading: WrittenReading, library: Path
            ) -> None:
                assert written_reading.stored_reading.folder == library / READING_FOLDER

            def test_should_return_the_hash_and_the_size_of_each_file_with_the_markdown_last_since_it_is_written_last(
                self, written_reading: WrittenReading
            ) -> None:
                assert written_reading.stored_reading.files == tuple(
                    ReadingFile(path, hashlib.sha256(content).hexdigest(), len(content))
                    for path, content in READING_CONTENTS.items()
                )

            def test_should_make_every_file_read_only_so_that_no_write_through_another_of_its_names_changes_it(
                self, written_reading: WrittenReading
            ) -> None:
                assert written_reading.modes == {"0o444"}

            class TestWhenAReadingIsWrittenUnderTheSameId:
                @pytest.fixture
                def refused_reading(
                    self, store: FilesystemStore, library: Path, written_reading: WrittenReading
                ) -> RefusedReading:
                    return RefusedReading(
                        write_the_reading=lambda: store.write_reading(
                            READING_ADDRESS, KEY, OTHER_MARKDOWN, (), RAW_RESULT
                        ),
                        library_files=read_files_under(library),
                        held_files={path.as_posix(): identify_file(path) for path in library.rglob("*")},
                    )

                def test_should_refuse_it(self, refused_reading: RefusedReading) -> None:
                    with pytest.raises(StoreHoldsTheReading, match="already holds a reading of the page under this id"):
                        refused_reading.write_the_reading()

                class TestWhenTheRefusalIsOver:
                    @pytest.fixture(autouse=True)
                    def refusal(self, refused_reading: RefusedReading) -> None:
                        with contextlib.suppress(StoreHoldsTheReading):
                            refused_reading.write_the_reading()

                    def test_should_leave_every_file_it_holds_untouched_since_the_store_never_overwrites_a_file(
                        self, refused_reading: RefusedReading, library: Path
                    ) -> None:
                        held_files = {path.as_posix(): identify_file(path) for path in library.rglob("*")}
                        assert (held_files, read_files_under(library)) == (
                            refused_reading.held_files,
                            refused_reading.library_files,
                        )

        class TestWhenTheReadingHasNoIllustration:
            @pytest.fixture
            def written_reading(self, store: FilesystemStore, library: Path) -> WrittenReading:
                stored_reading = store.write_reading(READING_ADDRESS, KEY, MARKDOWN, (), RAW_RESULT)
                return capture_written_reading(library, stored_reading)

            def test_should_keep_its_raw_ocr_result_and_its_markdown_only(
                self, written_reading: WrittenReading
            ) -> None:
                assert sorted(written_reading.library_files) == [
                    f"{READING_FOLDER}/ocr/{KEY}.json",
                    f"{READING_FOLDER}/pages/{KEY}.md",
                ]

        class TestWhenTheKeyIsOneThatNamesAFileOfADocument:
            @pytest.fixture(params=ACCEPTED_KEYS, ids=ACCEPTED_KEY_IDS)
            def key(self, request: pytest.FixtureRequest) -> str:
                key: str = request.param
                return key

            @pytest.fixture
            def written_reading(self, store: FilesystemStore, library: Path, key: str) -> WrittenReading:
                illustrations = (OutputImage(f"{key}_1.jpg", FIRST_ILLUSTRATION.data),)
                stored_reading = store.write_reading(READING_ADDRESS, key, MARKDOWN, illustrations, RAW_RESULT)
                return capture_written_reading(library, stored_reading)

            def test_should_keep_the_reading_under_it_so_that_a_page_of_an_older_library_can_be_read_again(
                self, written_reading: WrittenReading, key: str
            ) -> None:
                assert sorted(written_reading.library_files) == [
                    f"{READING_FOLDER}/images/{key}_1.jpg",
                    f"{READING_FOLDER}/ocr/{key}.json",
                    f"{READING_FOLDER}/pages/{key}.md",
                ]

        class TestWhenAnIdTheKeyOrAnIllustrationNameIsOutsideItsFormat:
            @pytest.fixture(params=REFUSED_READING_PATHS, ids=REFUSED_READING_PATH_IDS)
            def refused_path(self, request: pytest.FixtureRequest) -> RefusedReadingPath:
                path: RefusedReadingPath = request.param
                return path

            @pytest.fixture
            def write_the_reading(
                self, store: FilesystemStore, refused_path: RefusedReadingPath
            ) -> Callable[[], StoredReading]:
                illustrations = (OutputImage(refused_path.illustration_name, FIRST_ILLUSTRATION.data),)
                return lambda: store.write_reading(
                    refused_path.address, refused_path.key, MARKDOWN, illustrations, RAW_RESULT
                )

            def test_should_refuse_to_build_a_path_from_it(
                self, write_the_reading: Callable[[], StoredReading], refused_path: RefusedReadingPath
            ) -> None:
                with pytest.raises(StorePathRefused, match=refused_path.refusal):
                    write_the_reading()

            class TestWhenTheRefusalIsOver:
                @pytest.fixture
                def library_names(self, write_the_reading: Callable[[], StoredReading], tmp_path: Path) -> list[str]:
                    with contextlib.suppress(StorePathRefused):
                        write_the_reading()
                    return sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*"))

                def test_should_have_created_no_file_and_no_folder(self, library_names: list[str]) -> None:
                    assert library_names == ["library", "library/.store"]

        class TestWhenTheDiskFailsOnTheMarkdown:
            @pytest.fixture
            def write_the_reading(
                self, store: FilesystemStore, monkeypatch: pytest.MonkeyPatch
            ) -> Callable[[], StoredReading]:
                monkeypatch.setattr(os, "link", refuse_the_link_of_a_markdown(os.link))
                return lambda: write_the_example_reading(store)

            def test_should_fail_with_the_error_of_the_disk(
                self, write_the_reading: Callable[[], StoredReading]
            ) -> None:
                with pytest.raises(OSError, match=os.strerror(errno.ENOSPC)):
                    write_the_reading()

            class TestWhenItHasFailed:
                @pytest.fixture
                def library_files(
                    self, write_the_reading: Callable[[], StoredReading], library: Path
                ) -> dict[str, bytes]:
                    with contextlib.suppress(OSError):
                        write_the_reading()
                    return read_files_under(library)

                def test_should_leave_the_reading_without_its_markdown_since_the_markdown_marks_a_whole_reading(
                    self, library_files: dict[str, bytes]
                ) -> None:
                    assert sorted(library_files) == [
                        f"{READING_FOLDER}/images/{KEY}_1.jpg",
                        f"{READING_FOLDER}/images/{KEY}_2.jpg",
                        f"{READING_FOLDER}/ocr/{KEY}.json",
                    ]

        class TestWhenTheFilesystemCannotSyncADirectory:
            @pytest.fixture
            def written_reading(
                self, store: FilesystemStore, library: Path, monkeypatch: pytest.MonkeyPatch
            ) -> WrittenReading:
                fail_directory_syncs(monkeypatch, errno.EINVAL)
                return capture_written_reading(library, write_the_example_reading(store))

            def test_should_keep_the_reading_all_the_same_since_every_write_would_fail_there_otherwise(
                self, written_reading: WrittenReading
            ) -> None:
                assert sorted(written_reading.library_files) == [
                    f"{READING_FOLDER}/{path}" for path in READING_CONTENTS
                ]

    class TestTheLocateReadingMethod:
        class TestWhenTheStoreHoldsNoSuchReading:
            @pytest.fixture
            def located_reading(self, store: FilesystemStore, library: Path) -> tuple[Path, list[str]]:
                folder = store.locate_reading(READING_ADDRESS)
                return folder, sorted(path.relative_to(library).as_posix() for path in library.rglob("*"))

            def test_should_name_the_folder_of_the_reading_and_create_nothing_since_locating_touches_no_disk(
                self, located_reading: tuple[Path, list[str]], library: Path
            ) -> None:
                assert located_reading == (library / READING_FOLDER, [".store"])

        class TestWhenAnIdIsOutsideItsFormat:
            @pytest.fixture
            def locate_the_reading(self, store: FilesystemStore) -> Callable[[], Path]:
                return lambda: store.locate_reading(ReadingAddress(DOCUMENT_ID, PAGE_ID, "../.."))

            def test_should_refuse_to_build_a_path_from_it(self, locate_the_reading: Callable[[], Path]) -> None:
                with pytest.raises(StorePathRefused, match="not the id of a reading"):
                    locate_the_reading()

    class TestTheLocateScanMethod:
        class TestWhenTheStoreHoldsNoScanOfThePage:
            @pytest.fixture
            def located_scan(self, store: FilesystemStore, library: Path) -> tuple[Path, list[str]]:
                scan = store.locate_scan(DOCUMENT_ID, PAGE_ID, "jpg")
                return scan, sorted(path.relative_to(library).as_posix() for path in library.rglob("*"))

            def test_should_name_the_file_of_the_scan_and_create_nothing_since_locating_touches_no_disk(
                self, located_scan: tuple[Path, list[str]], library: Path
            ) -> None:
                assert located_scan == (library / STORED_SCAN_PATH, [".store"])

        class TestWhenItsExtensionIsOutsideItsFormat:
            @pytest.fixture
            def locate_the_scan(self, store: FilesystemStore) -> Callable[[], Path]:
                return lambda: store.locate_scan(DOCUMENT_ID, PAGE_ID, "jpg/../..")

            def test_should_refuse_to_build_a_path_from_it(self, locate_the_scan: Callable[[], Path]) -> None:
                with pytest.raises(StorePathRefused, match="not the extension of a scan"):
                    locate_the_scan()

    class TestTheMeasureScanBytesMethod:
        class TestWhenTheStoreKeepsTheScan:
            @pytest.fixture
            def size_bytes(self, store: FilesystemStore) -> int | None:
                store.write_scan(DOCUMENT_ID, PAGE_ID, "jpg", SCAN)
                return store.measure_scan_bytes(DOCUMENT_ID, PAGE_ID, "jpg")

            def test_should_give_the_size_of_the_file_it_keeps(self, size_bytes: int | None) -> None:
                assert size_bytes == len(SCAN)

        class TestWhenTheStoreKeepsNoScanOfThePage:
            @pytest.fixture
            def size_bytes(self, store: FilesystemStore) -> int | None:
                return store.measure_scan_bytes(DOCUMENT_ID, PAGE_ID, "jpg")

            def test_should_give_none(self, size_bytes: int | None) -> None:
                assert size_bytes is None

        class TestWhenASymbolicLinkStandsWhereTheScanWouldBe:
            @pytest.fixture
            def size_bytes(self, store: FilesystemStore, library: Path, tmp_path: Path) -> int | None:
                file_outside_the_store = tmp_path / "scan.jpg"
                file_outside_the_store.write_bytes(SCAN)
                (library / STORED_SCAN_PATH).parent.mkdir(parents=True)
                (library / STORED_SCAN_PATH).symlink_to(file_outside_the_store)
                return store.measure_scan_bytes(DOCUMENT_ID, PAGE_ID, "jpg")

            def test_should_give_none_since_the_store_keeps_regular_files_only(self, size_bytes: int | None) -> None:
                assert size_bytes is None

    class TestTheMeasureReadingBytesMethod:
        class TestWhenTheStoreKeepsTheReading:
            @pytest.fixture
            def sizes_bytes(self, store: FilesystemStore) -> dict[str, int]:
                write_the_example_reading(store)
                return store.measure_reading_bytes(READING_ADDRESS, READING_CONTENTS.keys())

            def test_should_give_the_size_of_each_of_its_files_under_its_path_in_the_reading(
                self, sizes_bytes: dict[str, int]
            ) -> None:
                assert sizes_bytes == {path: len(content) for path, content in READING_CONTENTS.items()}

        class TestWhenTheStoreKeepsNoSuchReading:
            @pytest.fixture
            def sizes_bytes(self, store: FilesystemStore) -> dict[str, int]:
                return store.measure_reading_bytes(READING_ADDRESS, READING_CONTENTS.keys())

            def test_should_give_no_file(self, sizes_bytes: dict[str, int]) -> None:
                assert sizes_bytes == {}

        class TestWhenOnlySomeOfItsFilesAreAskedFor:
            @pytest.fixture
            def sizes_bytes(self, store: FilesystemStore) -> dict[str, int]:
                write_the_example_reading(store)
                return store.measure_reading_bytes(READING_ADDRESS, [MARKDOWN_PATH])

            def test_should_give_the_size_of_those_alone(self, sizes_bytes: dict[str, int]) -> None:
                assert sizes_bytes == {MARKDOWN_PATH: len(ENCODED_MARKDOWN)}

        class TestWhenEveryFileOfTheReadingIsAskedFor:
            @pytest.fixture
            def listed_folders(self, store: FilesystemStore) -> list[object]:
                write_the_example_reading(store)
                listed_folders: list[object] = []
                with pytest.MonkeyPatch.context() as patch:
                    patch.setattr(os, "scandir", listed_folders.append)
                    store.measure_reading_bytes(READING_ADDRESS, READING_CONTENTS.keys())
                return listed_folders

            def test_should_list_no_folder_so_that_a_page_costs_what_its_recorded_files_cost(
                self, listed_folders: list[object]
            ) -> None:
                assert listed_folders == []

        class TestWhenAPathAskedForIsOneThatTheStoreKeepsNoFileAt:
            @pytest.fixture
            def sizes_bytes(self, store: FilesystemStore, library: Path) -> dict[str, int]:
                write_the_example_reading(store)
                (library / READING_FOLDER / RAW_RESULT_PATH).unlink()
                return store.measure_reading_bytes(READING_ADDRESS, READING_CONTENTS.keys())

            def test_should_give_no_size_for_it(self, sizes_bytes: dict[str, int]) -> None:
                assert sorted(sizes_bytes) == sorted(set(READING_CONTENTS) - {RAW_RESULT_PATH})

        class TestWhenAPathAskedForNamesNoFileOfAReading:
            paths_out_of_the_reading = ("../../scan.jpg", "scan.jpg", f"pages/../pages/{KEY}.md", f"/pages/{KEY}.md")

            @pytest.fixture
            def sizes_bytes(self, store: FilesystemStore) -> dict[str, int]:
                write_the_example_reading(store)
                store.write_scan(DOCUMENT_ID, PAGE_ID, "jpg", SCAN)
                return store.measure_reading_bytes(READING_ADDRESS, [*self.paths_out_of_the_reading, MARKDOWN_PATH])

            def test_should_give_no_size_for_it_so_that_no_file_is_looked_at_out_of_the_folder_of_the_reading(
                self, sizes_bytes: dict[str, int]
            ) -> None:
                assert sizes_bytes == {MARKDOWN_PATH: len(ENCODED_MARKDOWN)}

        class TestWhenASymbolicLinkStandsWhereAFileOrAFolderOfTheReadingWouldBe:
            @pytest.fixture(
                params=[MARKDOWN_PATH, "pages", "."],
                ids=["at the Markdown", "at its folder", "at the reading's folder"],
            )
            def sizes_bytes(
                self, store: FilesystemStore, library: Path, tmp_path: Path, request: pytest.FixtureRequest
            ) -> dict[str, int]:
                write_the_example_reading(store)
                reading_folder = library / READING_FOLDER
                copy_outside_the_store = tmp_path / "reading"
                shutil.copytree(reading_folder, copy_outside_the_store)
                linked_name = reading_folder / request.param
                linked_name.rename(tmp_path / "moved-out-of-the-store")
                linked_name.symlink_to(copy_outside_the_store / request.param)
                return store.measure_reading_bytes(READING_ADDRESS, [MARKDOWN_PATH])

            def test_should_give_no_size_for_what_the_link_leads_to_since_the_store_keeps_regular_files_only(
                self, sizes_bytes: dict[str, int]
            ) -> None:
                assert sizes_bytes == {}

    class TestTheListDocumentFoldersMethod:
        class TestWhenTheStoreKeepsAScanAndAFolderThatNoIdNames:
            @pytest.fixture
            def document_folders(self, store: FilesystemStore, library: Path) -> list[str]:
                store.write_scan(DOCUMENT_ID, PAGE_ID, "jpg", SCAN)
                (library / ".store" / FOLDER_THAT_NO_ID_NAMES).mkdir()
                (library / ".store" / "notes.txt").write_bytes(b"notes")
                return list(store.list_document_folders())

            def test_should_name_every_folder_of_the_store_whatever_its_name_and_no_file(
                self, document_folders: list[str]
            ) -> None:
                assert document_folders == [DOCUMENT_ID, FOLDER_THAT_NO_ID_NAMES]

    class TestTheListPageFoldersMethod:
        class TestWhenTheStoreKeepsAPageWithAReadingAndOneWithAScanOnly:
            @pytest.fixture
            def page_folders(self, store: FilesystemStore) -> dict[str, list[str]]:
                write_the_example_reading(store)
                store.write_scan(DOCUMENT_ID, OTHER_PAGE_ID, "jpg", SCAN)
                return {page: list(readings) for page, readings in store.list_page_folders(DOCUMENT_ID).items()}

            def test_should_name_the_folder_of_each_page_with_those_of_its_readings(
                self, page_folders: dict[str, list[str]]
            ) -> None:
                assert page_folders == {PAGE_ID: [READING_ID], OTHER_PAGE_ID: []}

        class TestWhenTheStoreKeepsNothingOfTheDocument:
            @pytest.fixture
            def page_folders(self, store: FilesystemStore) -> dict[str, list[str]]:
                return dict(store.list_page_folders(DOCUMENT_ID))

            def test_should_name_no_folder(self, page_folders: dict[str, list[str]]) -> None:
                assert page_folders == {}

        class TestWhenTheIdOfTheDocumentIsOutsideItsFormat:
            @pytest.fixture
            def list_the_page_folders(self, store: FilesystemStore) -> Callable[[], object]:
                return lambda: store.list_page_folders("..")

            def test_should_refuse_to_build_a_path_from_it(self, list_the_page_folders: Callable[[], object]) -> None:
                with pytest.raises(StorePathRefused, match="not the id of a document"):
                    list_the_page_folders()

    class TestTheLocateDocumentMethod:
        class TestWhenTheStoreHoldsNothingOfTheDocument:
            @pytest.fixture
            def located_document(self, store: FilesystemStore, library: Path) -> tuple[Path, list[str]]:
                folder = store.locate_document(DOCUMENT_ID)
                return folder, sorted(path.relative_to(library).as_posix() for path in library.rglob("*"))

            def test_should_name_the_folder_that_holds_its_pages_and_create_nothing_since_locating_touches_no_disk(
                self, located_document: tuple[Path, list[str]], library: Path
            ) -> None:
                assert located_document == (library / ".store" / DOCUMENT_ID, [".store"])

        class TestWhenItsIdIsOutsideItsFormat:
            @pytest.fixture
            def locate_the_document(self, store: FilesystemStore) -> Callable[[], Path]:
                return lambda: store.locate_document("..")

            def test_should_refuse_to_build_a_path_from_it(self, locate_the_document: Callable[[], Path]) -> None:
                with pytest.raises(StorePathRefused, match="not the id of a document"):
                    locate_the_document()
