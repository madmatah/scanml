"""Each book's book.json in its document's folder of the store (adapters/filesystem/book_files.py): its format, of which
book_file_version_1.json is the committed example of version 1, its write, and its read, which takes the file as
input from outside the program, on a library in a temporary directory."""

from __future__ import annotations

import copy
import json
import logging
import os
import stat
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from sample_books import COMMITTED_VERSION_1_FILE, DOCUMENT_ID, READ_PAGE_KEY, VERSION_1_BOOK
from scanmylib.adapters.filesystem.book_files import FilesystemBookFiles
from scanmylib.adapters.filesystem.store import FilesystemStore
from scanmylib.application.book_files import BookFileRefused, BookFileTooNew
from scanmylib.domain.book_state import BookState

BOOK_FILE_LOGGER = "scanmylib.adapters.filesystem.book_files"
NEW_TITLE = "Sample Café Guide, Second Edition"
UNREADABLE_MODE = 0o000
REFUSED_DOCUMENT_ID = "not-a-uuid"
SOMEONE_ELSE_S_TEXT = b"A file that someone else keeps."
COMMITTED_BOOK_TEXT = COMMITTED_VERSION_1_FILE.read_text(encoding="utf-8")
COMMITTED_BOOK: dict[str, Any] = json.loads(COMMITTED_BOOK_TEXT)
READ_PAGE: dict[str, Any] = COMMITTED_BOOK["pages"][0]
FAILED_PAGE: dict[str, Any] = COMMITTED_BOOK["pages"][1]
OTHER_FOLDER_ID = "0b000000-0000-4000-8000-000000000000"
NEXT_FORMAT_VERSION = 2
LONGEST_KEY_LENGTH = 48
LONGEST_SLUG_LENGTH = 128
LONGEST_FILE_NAME_BYTES = 255
ILLUSTRATION_NAME_AROUND_ITS_INDEX = f"{READ_PAGE_KEY}_.jpg"
DIGITS_OF_A_TOO_LONG_INDEX = LONGEST_FILE_NAME_BYTES + 1 - len(ILLUSTRATION_NAME_AROUND_ITS_INDEX)
DIGITS_PAST_PYTHON_S_LIMIT = 5_000
NESTING_PAST_THE_RECURSION_LIMIT = 100_000
LARGEST_BOOK_FILE_BYTES = 128 * 1024 * 1024


def prepare_store(directory: Path) -> tuple[FilesystemBookFiles, Path]:
    store = FilesystemStore(directory / "library")
    store.prepare()
    return FilesystemBookFiles(store), store.root


def prepare_book_files(directory: Path) -> tuple[FilesystemBookFiles, Path]:
    book_files, store_root = prepare_store(directory)
    return book_files, store_root / DOCUMENT_ID / "book.json"


def write_book_with(location: Sequence[str | int], replacement: object) -> Callable[[Path], None]:
    book = copy.deepcopy(COMMITTED_BOOK)
    parent: Any = book
    for step in location[:-1]:
        parent = parent[step]
    parent[location[-1]] = replacement
    return write_bytes(json.dumps(book).encode("utf-8"))


def write_book_without(location: Sequence[str | int]) -> Callable[[Path], None]:
    book = copy.deepcopy(COMMITTED_BOOK)
    parent: Any = book
    for step in location[:-1]:
        parent = parent[step]
    del parent[location[-1]]
    return write_bytes(json.dumps(book).encode("utf-8"))


def write_book_text_with(text: str, replacement: str) -> Callable[[Path], None]:
    """For what JSON's own writer never writes."""
    return write_bytes(COMMITTED_BOOK_TEXT.replace(text, replacement, 1).encode("utf-8"))


def write_bytes(content: bytes) -> Callable[[Path], None]:
    def write(book_file: Path) -> None:
        book_file.write_bytes(content)

    return write


def write_unreadable_book(book_file: Path) -> None:
    book_file.write_bytes(COMMITTED_VERSION_1_FILE.read_bytes())
    book_file.chmod(UNREADABLE_MODE)


def write_link_to_a_book(book_file: Path) -> None:
    link_target = book_file.parent.parent / "book-kept-elsewhere.json"
    link_target.write_bytes(COMMITTED_VERSION_1_FILE.read_bytes())
    book_file.symlink_to(link_target)


def write_folder(book_file: Path) -> None:
    book_file.mkdir()


def write_book_larger_than_a_book_takes(book_file: Path) -> None:
    with book_file.open("wb") as stream:
        stream.truncate(LARGEST_BOOK_FILE_BYTES + 1)


def write_committed_book(book_file: Path) -> None:
    book_file.write_bytes(COMMITTED_VERSION_1_FILE.read_bytes())


@dataclass(frozen=True)
class RefusedBookFile:
    description: str
    write: Callable[[Path], None]
    reason: str
    folder_name: str = DOCUMENT_ID


REFUSED_BOOK_FILES = (
    RefusedBookFile(
        "a folder whose name is not an id", write_committed_book, "not the id of a document", "not-a-document-id"
    ),
    RefusedBookFile(
        "a document whose id is not its folder's name",
        write_committed_book,
        f"document.id: not the name of its folder, {OTHER_FOLDER_ID}",
        OTHER_FOLDER_ID,
    ),
    RefusedBookFile("a book.json the api may not read", write_unreadable_book, "cannot be opened: Permission denied"),
    RefusedBookFile("a symbolic link", write_link_to_a_book, "a symbolic link, which a rebuild never follows"),
    RefusedBookFile("a folder", write_folder, "not a regular file"),
    RefusedBookFile(
        "a file larger than a book takes", write_book_larger_than_a_book_takes, "larger than the 134217728 bytes"
    ),
    RefusedBookFile("bytes that are not utf-8", write_bytes(b'{"format": "\xff"}'), "not standard JSON in UTF-8"),
    RefusedBookFile("text that is not json", write_bytes(b"A note, not a book."), "not standard JSON in UTF-8"),
    RefusedBookFile(
        "a nesting deeper than the recursion limit",
        write_bytes(b"[" * NESTING_PAST_THE_RECURSION_LIMIT + b"]" * NESTING_PAST_THE_RECURSION_LIMIT),
        "not standard JSON in UTF-8: maximum recursion depth exceeded",
    ),
    RefusedBookFile(
        "an integer of 5 000 digits",
        write_book_text_with('"attempts": 3', f'"attempts": {"7" * DIGITS_PAST_PYTHON_S_LIMIT}'),
        "not standard JSON in UTF-8: Exceeds the limit",
    ),
    RefusedBookFile(
        "a NaN", write_book_text_with('"position": 12.5', '"position": NaN'), "NaN is no number of standard JSON"
    ),
    RefusedBookFile(
        "an Infinity",
        write_book_text_with('"position": 12.5', '"position": -Infinity'),
        "-Infinity is no number of standard JSON",
    ),
    RefusedBookFile(
        "a number beyond what a float holds",
        write_book_text_with('"position": 12.5', '"position": 1e400'),
        "a number beyond what a float holds: 1e400",
    ),
    RefusedBookFile("a book that is not an object", write_bytes(b"[]"), "the book: not an object"),
    RefusedBookFile("another format", write_book_with(["format"], "another-format"), "format: not scanmylib-book"),
    RefusedBookFile("a version below the first", write_book_with(["version"], 0), "version: no version of the format"),
    RefusedBookFile("a missing field", write_book_without(["document", "title"]), "document.title: missing"),
    RefusedBookFile(
        "a boolean for an integer",
        write_book_with(["pages", 1, "attempts"], True),
        "pages\\[1\\].attempts: not an integer",
    ),
    RefusedBookFile(
        "a slug of 129 characters",
        write_book_with(["document", "slug"], "a" * (LONGEST_SLUG_LENGTH + 1)),
        "document.slug: not a slug of at most 128 characters",
    ),
    RefusedBookFile(
        "a slug that is not lowercase words joined by dashes",
        write_book_with(["document", "slug"], "Sample--Guide"),
        "document.slug: not a slug",
    ),
    RefusedBookFile(
        "a kind of no document", write_book_with(["document", "kind"], "magazine"), "document.kind: not one of"
    ),
    RefusedBookFile(
        "a page id that is not an id",
        write_book_with(["pages", 1, "id"], "page-two"),
        "not the id of a page: 'page-two'",
    ),
    RefusedBookFile(
        "a key of 49 characters",
        write_book_with(["pages", 1, "key"], "k" * (LONGEST_KEY_LENGTH + 1)),
        "pages\\[1\\].key: longer than the 48 characters of a key",
    ),
    RefusedBookFile(
        "a key that names no file", write_book_with(["pages", 1, "key"], "../page"), "not the key of a page: '../page'"
    ),
    RefusedBookFile(
        "a scan of another extension",
        write_book_with(["pages", 1, "scan", "extension"], "gif"),
        "not the extension of a scan: 'gif'",
    ),
    RefusedBookFile(
        "a scan's SHA-256 in uppercase",
        write_book_with(["pages", 0, "scan", "sha256"], "A1" * 32),
        "pages\\[0\\].scan.sha256: not a SHA-256",
    ),
    RefusedBookFile(
        "a scan's SHA-256 without its size",
        write_book_with(["pages", 0, "scan", "size_bytes"], None),
        "pages\\[0\\].scan: a SHA-256 and a size, both null or neither",
    ),
    RefusedBookFile(
        "a status of no page", write_book_with(["pages", 1, "status"], "lost"), "pages\\[1\\].status: not one of"
    ),
    RefusedBookFile(
        "a rotation of no page", write_book_with(["pages", 1, "rotation"], 45), "pages\\[1\\].rotation: not one of"
    ),
    RefusedBookFile(
        "a reading id that is not an id",
        write_book_with(["pages", 0, "readings", 0, "id"], "reading-one"),
        "not the id of a reading: 'reading-one'",
    ),
    RefusedBookFile(
        "a reading's file that is none of a reading's",
        write_book_with(["pages", 0, "readings", 0, "files", 0, "path"], "../scan.jpg"),
        f"not a file of a reading of the page {READ_PAGE_KEY}: '../scan.jpg'",
    ),
    RefusedBookFile(
        "an illustration's name of 256 bytes",
        write_book_with(
            ["pages", 0, "readings", 1, "files", 0, "path"],
            f"images/{READ_PAGE_KEY}_{'1' * DIGITS_OF_A_TOO_LONG_INDEX}.jpg",
        ),
        "pages\\[0\\].readings\\[1\\].files: the name of images/.* longer than 255 bytes",
    ),
    RefusedBookFile(
        "a file path twice in one reading",
        write_book_with(
            ["pages", 0, "readings", 1, "files"],
            [READ_PAGE["readings"][1]["files"][2], READ_PAGE["readings"][1]["files"][2]],
        ),
        f"pages\\[0\\].readings\\[1\\].files: the path pages/{READ_PAGE_KEY}.md twice",
    ),
    RefusedBookFile(
        "a page id twice",
        write_book_with(["pages"], [READ_PAGE, {**FAILED_PAGE, "id": READ_PAGE["id"]}]),
        f"pages: the page id {READ_PAGE['id']} twice",
    ),
    RefusedBookFile(
        "a key twice",
        write_book_with(["pages"], [READ_PAGE, {**FAILED_PAGE, "key": READ_PAGE_KEY}]),
        f"pages: the key {READ_PAGE_KEY} twice",
    ),
    RefusedBookFile(
        "a reading id twice",
        write_book_with(["pages", 0, "readings", 0, "id"], READ_PAGE["readings"][1]["id"]),
        f"pages: the reading id {READ_PAGE['readings'][1]['id']} twice",
    ),
    RefusedBookFile(
        "a current reading that is none of the page's",
        write_book_with(["pages", 0, "current_reading_id"], OTHER_FOLDER_ID),
        "pages\\[0\\].current_reading_id: not one of the page's readings",
    ),
)


@dataclass(frozen=True)
class WrittenBookFile:
    content: bytes
    mode: int


@dataclass(frozen=True)
class FileState:
    inode: int
    modified_nanoseconds: int


@dataclass(frozen=True)
class BookFileAndLinkTarget:
    is_regular_file: bool
    content: bytes
    link_target_content: bytes


@dataclass(frozen=True)
class SkippedBook:
    stored_names: list[str]
    warnings: list[str]


def read_written_book_file(book_file: Path) -> WrittenBookFile:
    return WrittenBookFile(book_file.read_bytes(), stat.S_IMODE(book_file.lstat().st_mode))


def read_file_state(book_file: Path) -> FileState:
    status = book_file.lstat()
    return FileState(status.st_ino, status.st_mtime_ns)


class TestTheBookFiles:
    class TestTheWriteBookMethod:
        class TestWhenTheDocumentHasNoFolderInTheStoreYet:
            @pytest.fixture
            def written_book_file(self, tmp_path: Path) -> WrittenBookFile:
                book_files, book_file = prepare_book_files(tmp_path)
                book_files.write_book(VERSION_1_BOOK)
                return read_written_book_file(book_file)

            def test_should_write_the_book_as_the_committed_file_of_version_1_byte_for_byte(
                self, written_book_file: WrittenBookFile
            ) -> None:
                assert written_book_file.content == COMMITTED_VERSION_1_FILE.read_bytes()

            def test_should_leave_it_writable_since_it_is_the_one_file_of_the_store_that_is_replaced(
                self, written_book_file: WrittenBookFile
            ) -> None:
                assert written_book_file.mode == 0o644

        class TestWhenTheBookJsonAlreadySaysTheState:
            @pytest.fixture
            def file_states(self, tmp_path: Path) -> tuple[FileState, FileState]:
                book_files, book_file = prepare_book_files(tmp_path)
                book_files.write_book(VERSION_1_BOOK)
                state_before = read_file_state(book_file)
                book_files.write_book(VERSION_1_BOOK)
                return state_before, read_file_state(book_file)

            def test_should_leave_the_file_as_it_is_so_that_a_start_rewrites_nothing_up_to_date(
                self, file_states: tuple[FileState, FileState]
            ) -> None:
                state_before, state_after = file_states
                assert state_after == state_before

        class TestWhenTheBookJsonSaysAnEarlierState:
            @pytest.fixture
            def written_title(self, tmp_path: Path) -> str:
                book_files, book_file = prepare_book_files(tmp_path)
                book_files.write_book(VERSION_1_BOOK)
                book_files.write_book(
                    replace(VERSION_1_BOOK, document=replace(VERSION_1_BOOK.document, title=NEW_TITLE))
                )
                title: str = json.loads(book_file.read_bytes())["document"]["title"]
                return title

            def test_should_replace_it_with_the_new_state(self, written_title: str) -> None:
                assert written_title == NEW_TITLE

        class TestWhenTheApiMayNotReadTheBookJson:
            @pytest.fixture
            def written_book_file(self, tmp_path: Path) -> WrittenBookFile:
                book_files, book_file = prepare_book_files(tmp_path)
                book_file.parent.mkdir()
                book_file.write_bytes(SOMEONE_ELSE_S_TEXT)
                book_file.chmod(UNREADABLE_MODE)
                book_files.write_book(VERSION_1_BOOK)
                return read_written_book_file(book_file)

            def test_should_count_it_as_different_and_replace_it_with_the_book(
                self, written_book_file: WrittenBookFile
            ) -> None:
                assert written_book_file == WrittenBookFile(COMMITTED_VERSION_1_FILE.read_bytes(), 0o644)

        class TestWhenASymbolicLinkStandsAtTheName:
            @pytest.fixture
            def book_file_and_link_target(self, tmp_path: Path) -> BookFileAndLinkTarget:
                book_files, book_file = prepare_book_files(tmp_path)
                link_target = tmp_path / "kept-elsewhere.json"
                link_target.write_bytes(SOMEONE_ELSE_S_TEXT)
                book_file.parent.mkdir()
                book_file.symlink_to(link_target)
                book_files.write_book(VERSION_1_BOOK)
                return BookFileAndLinkTarget(
                    is_regular_file=stat.S_ISREG(book_file.lstat().st_mode),
                    content=book_file.read_bytes(),
                    link_target_content=link_target.read_bytes(),
                )

            def test_should_replace_the_link_with_the_book(
                self, book_file_and_link_target: BookFileAndLinkTarget
            ) -> None:
                assert (book_file_and_link_target.is_regular_file, book_file_and_link_target.content) == (
                    True,
                    COMMITTED_VERSION_1_FILE.read_bytes(),
                )

            def test_should_leave_where_the_link_led_as_it_was(
                self, book_file_and_link_target: BookFileAndLinkTarget
            ) -> None:
                assert book_file_and_link_target.link_target_content == SOMEONE_ELSE_S_TEXT

        class TestWhenAFolderStandsAtTheName:
            @pytest.fixture
            def write(self, tmp_path: Path) -> Callable[[], None]:
                book_files, book_file = prepare_book_files(tmp_path)
                book_file.mkdir(parents=True)
                return lambda: book_files.write_book(VERSION_1_BOOK)

            def test_should_raise_so_that_the_assembly_tries_again_later(self, write: Callable[[], None]) -> None:
                with pytest.raises(IsADirectoryError, match="Is a directory"):
                    write()

        class TestWhenTheStoreBuildsNoPathFromTheDocumentsId:
            @pytest.fixture
            def skipped_book(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> SkippedBook:
                caplog.set_level(logging.WARNING, logger=BOOK_FILE_LOGGER)
                book_files, book_file = prepare_book_files(tmp_path)
                book_files.write_book(
                    replace(VERSION_1_BOOK, document=replace(VERSION_1_BOOK.document, id=REFUSED_DOCUMENT_ID))
                )
                return SkippedBook(
                    stored_names=sorted(os.listdir(book_file.parent.parent)),
                    warnings=[record.getMessage() for record in caplog.records if record.levelno == logging.WARNING],
                )

            def test_should_write_nothing_in_the_store(self, skipped_book: SkippedBook) -> None:
                assert skipped_book.stored_names == []

            def test_should_log_it_with_the_store_s_reason_rather_than_fail_an_assembly_that_no_retry_mends(
                self, skipped_book: SkippedBook
            ) -> None:
                assert skipped_book.warnings == [
                    "document sample-cafe-guide: no book.json describes it, since not the id of a document:"
                    f" {REFUSED_DOCUMENT_ID!r}"
                ]

    class TestTheListBookFoldersMethod:
        class TestWhenTheStoreHoldsAFolderAFileAndALinkToAFolder:
            @pytest.fixture
            def book_folders(self, tmp_path: Path) -> list[str]:
                book_files, store_root = prepare_store(tmp_path)
                (store_root / DOCUMENT_ID).mkdir()
                (store_root / "notes.txt").write_bytes(SOMEONE_ELSE_S_TEXT)
                (store_root / OTHER_FOLDER_ID).symlink_to(store_root / DOCUMENT_ID)
                return book_files.list_book_folders()

            def test_should_list_the_folder_alone_so_that_a_rebuild_never_reads_through_a_link(
                self, book_folders: list[str]
            ) -> None:
                assert book_folders == [DOCUMENT_ID]

    class TestTheReadBookMethod:
        class TestWhenTheFolderHoldsTheCommittedFileOfVersion1:
            @pytest.fixture
            def book(self, tmp_path: Path) -> BookState | None:
                book_files, book_file = prepare_book_files(tmp_path)
                book_file.parent.mkdir()
                write_committed_book(book_file)
                return book_files.read_book(DOCUMENT_ID)

            def test_should_read_it_to_the_book_it_was_written_from_so_that_every_later_api_reads_version_1(
                self, book: BookState | None
            ) -> None:
                assert book == VERSION_1_BOOK

        class TestWhenTheFolderHoldsNoBookJson:
            @pytest.fixture
            def book(self, tmp_path: Path) -> BookState | None:
                book_files, book_file = prepare_book_files(tmp_path)
                book_file.parent.mkdir()
                return book_files.read_book(DOCUMENT_ID)

            def test_should_give_no_book(self, book: BookState | None) -> None:
                assert book is None

        class TestWhenTheBookJsonIsOfANewerVersion:
            @pytest.fixture
            def read(self, tmp_path: Path) -> Callable[[], BookState | None]:
                book_files, book_file = prepare_book_files(tmp_path)
                book_file.parent.mkdir()
                write_book_with(["version"], NEXT_FORMAT_VERSION)(book_file)
                return lambda: book_files.read_book(DOCUMENT_ID)

            def test_should_refuse_it_as_too_new_so_that_the_start_stops_rather_than_drop_what_it_does_not_know(
                self, read: Callable[[], BookState | None]
            ) -> None:
                with pytest.raises(
                    BookFileTooNew,
                    match=f"{DOCUMENT_ID}/book.json: a book.json of version 2, newer than the version 1 that this api"
                    " reads: run the release that wrote it, or move the file aside",
                ):
                    read()

        class TestWhenTheBookJsonIsNotABookTheApiWrote:
            @pytest.fixture(params=REFUSED_BOOK_FILES, ids=[row.description for row in REFUSED_BOOK_FILES])
            def refused_book_file(self, request: pytest.FixtureRequest) -> RefusedBookFile:
                row: RefusedBookFile = request.param
                return row

            @pytest.fixture
            def read(self, tmp_path: Path, refused_book_file: RefusedBookFile) -> Callable[[], BookState | None]:
                book_files, store_root = prepare_store(tmp_path)
                book_folder = store_root / refused_book_file.folder_name
                book_folder.mkdir()
                refused_book_file.write(book_folder / "book.json")
                return lambda: book_files.read_book(refused_book_file.folder_name)

            def test_should_refuse_it_with_its_reason_so_that_the_log_says_what_to_mend(
                self, read: Callable[[], BookState | None], refused_book_file: RefusedBookFile
            ) -> None:
                with pytest.raises(BookFileRefused, match=refused_book_file.reason):
                    read()
