"""Each book's book.json in its document's folder of the store (adapters/filesystem/book_files.py): its format, of which
book_file_version_1.json is the committed example of version 1, and its write, on a library in a temporary
directory."""

from __future__ import annotations

import json
import logging
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from scanmylib.adapters.filesystem.book_files import FilesystemBookFiles
from scanmylib.adapters.filesystem.store import FilesystemStore
from scanmylib.domain.book_state import BookDocument, BookPage, BookReading, BookState
from scanmylib.domain.readings import EngineIdentity
from scanmylib.domain.records import ReadingFile, ScanRecord

BOOK_FILE_LOGGER = "scanmylib.adapters.filesystem.book_files"
COMMITTED_VERSION_1_FILE = Path(__file__).parent / "book_file_version_1.json"
DOCUMENT_ID = "0a000000-0000-4000-8000-000000000000"
READ_PAGE_ID = "1a000000-0000-4000-8000-000000000000"
READ_PAGE_KEY = "20261209-100102_1a000000"
FAILED_PAGE_ID = "1b000000-0000-4000-8000-000000000000"
ADOPTED_READING_ID = "4a000000-0000-4000-8000-000000000000"
LATER_READING_ID = "4b000000-0000-4000-8000-000000000000"
VERSION_1_BOOK = BookState(
    document=BookDocument(
        id=DOCUMENT_ID,
        slug="sample-cafe-guide",
        title="Sample Café Guide",
        author="Jane Doe",
        kind="book",
        notes="Bought second-hand.\nThe cover is torn.",
        unwarp=True,
        created_at="2026-12-09T10:00:00+01:00",
        updated_at="2026-12-09T10:05:00+01:00",
        updated_at_unix_seconds=1796807100.123456,
    ),
    pages=(
        BookPage(
            id=READ_PAGE_ID,
            key=READ_PAGE_KEY,
            scan_extension="jpg",
            scan_record=ScanRecord(sha256="a1" * 32, size_bytes=123456),
            width=3000,
            height=4000,
            session_id="5e000000-0000-4000-8000-000000000000",
            seq=0,
            captured_at="2026-12-09T10:01:02+01:00",
            captured_at_unix_seconds=1796806862.5,
            uploaded_at="2026-12-09T10:01:10+01:00",
            uploaded_at_unix_seconds=1796806870.25,
            status="done",
            error=None,
            attempts=0,
            rotation=90,
            excluded=False,
            hint_number=11,
            manual_number=12,
            position=12.5,
            detected_numbers=("12",),
            ocr={
                "engine": "example-ocr",
                "model": "ExampleOCR-1",
                "duration_s": 3.2,
                "at": "2026-12-09T10:03:00+01:00",
                "images": 1,
                "chars": 1800,
            },
            current_reading_id=LATER_READING_ID,
            readings=(
                BookReading(
                    id=ADOPTED_READING_ID,
                    engine=EngineIdentity(name=None, model=None, pipeline_version=None),
                    rotation=None,
                    detected_numbers=(),
                    summary=None,
                    created_at="2026-12-09T10:01:30+01:00",
                    created_at_unix_seconds=1796806890.0,
                    files=(ReadingFile(f"pages/{READ_PAGE_KEY}.md", "b2" * 32, 1500),),
                ),
                BookReading(
                    id=LATER_READING_ID,
                    engine=EngineIdentity(name="example-ocr", model="ExampleOCR-1", pipeline_version="1.0"),
                    rotation=90,
                    detected_numbers=("12",),
                    summary={
                        "engine": "example-ocr",
                        "model": "ExampleOCR-1",
                        "duration_s": 3.2,
                        "at": "2026-12-09T10:03:00+01:00",
                        "images": 1,
                        "chars": 1800,
                    },
                    created_at="2026-12-09T10:03:00+01:00",
                    created_at_unix_seconds=1796806980.75,
                    files=(
                        ReadingFile(f"images/{READ_PAGE_KEY}_1.jpg", "c3" * 32, 20480),
                        ReadingFile(f"ocr/{READ_PAGE_KEY}.json", "d4" * 32, 4096),
                        ReadingFile(f"pages/{READ_PAGE_KEY}.md", "e5" * 32, 1800),
                    ),
                ),
            ),
        ),
        BookPage(
            id=FAILED_PAGE_ID,
            key="20261209-095800_1b000000",
            scan_extension="png",
            scan_record=None,
            width=2480,
            height=3508,
            session_id=None,
            seq=None,
            captured_at="2026-12-09T09:58:00+01:00",
            captured_at_unix_seconds=1796806680.0,
            uploaded_at="2026-12-09T10:00:15+01:00",
            uploaded_at_unix_seconds=1796806815.0,
            status="error",
            error="OCR failed: the sandbox did not answer in time",
            attempts=3,
            rotation=0,
            excluded=True,
            hint_number=None,
            manual_number=None,
            position=None,
            detected_numbers=(),
            ocr=None,
            current_reading_id=None,
            readings=(),
        ),
    ),
)
NEW_TITLE = "Sample Café Guide, Second Edition"
UNREADABLE_MODE = 0o000
REFUSED_DOCUMENT_ID = "not-a-uuid"
SOMEONE_ELSE_S_TEXT = b"A file that someone else keeps."


def prepare_book_files(directory: Path) -> tuple[FilesystemBookFiles, Path]:
    store = FilesystemStore(directory / "library")
    store.prepare()
    return FilesystemBookFiles(store), store.root / DOCUMENT_ID / "book.json"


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
