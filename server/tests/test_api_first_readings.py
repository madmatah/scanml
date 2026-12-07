"""The OCR output of a library that the api wrote before the store (version_2_library.py), adopted as the first
reading of each page when the api starts: through the library on disk, the database and the log, with the real app and
the fake sandbox on a Unix socket. The OCR loop is kept from starting, so that no page is read after the adoption and
each page shows what the adoption left."""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePath

import pytest

from scanmylib.adapters.filesystem.store import FilesystemStore
from scanmylib.adapters.sqlite.catalog import SqliteCatalog
from scanmylib.adapters.sqlite.database import Database
from scanmylib.adapters.system_clock import SystemClock
from scanmylib.application.catalog import NewReading
from scanmylib.application.ocr_loop import OcrLoop
from scanmylib.application.store import ReadingAddress, StoredReading
from scanmylib.config import Settings
from scanmylib.domain import timestamps
from scanmylib.domain.readings import EngineIdentity, FileIdentity
from scanmylib.domain.records import PageRecord, ReadingRecord
from support import (
    FileIdentities,
    capturing_the_reconciliation_s_log,
    identify,
    identify_files_under,
    preparing_settings,
    read_page_record,
    running_api,
    select_messages,
    select_summaries,
    wait_for,
)
from version_2_library import Version2Document, Version2Page, build_version_2_library, make_read_page

ADOPTION_MOMENT = datetime(2026, 12, 1, 9, 30, 0, tzinfo=timezone(timedelta(hours=1)))
DECLARED_ENGINE = EngineIdentity(name="example-ocr", model="ExampleOCR-1", pipeline_version="1.0")
UNKNOWN_ENGINE = EngineIdentity(name=None, model=None, pipeline_version=None)
HOSTILE_ENGINE = {"name": "<b>example</b>-ocr", "model": "Example](http://x) 1", "pipeline_version": 7}
CLEANED_ENGINE = EngineIdentity(name="bexampleb-ocr", model="Examplehttpx 1", pipeline_version=None)
RAW_RESULT_BYTES_LIMIT = 16 * 1024 * 1024
SOMEONE_S_NOTES = b"notes that someone keeps"
FOLDER_OF_A_FAILED_ATTEMPT_ID = "4f000000-0000-4000-8000-000000000000"
FOLDER_LEFT_WRITABLE_ID = "4e000000-0000-4000-8000-000000000000"
EMPTY_FOLDER_ID = "4d000000-0000-4000-8000-000000000000"
PARTIAL_FOLDER_ID = "4a000000-0000-4000-8000-000000000000"
WHOLE_FOLDER_ID = "4b000000-0000-4000-8000-000000000000"
WRITABLE_MODE = "0o644"
READ_ONLY_MODE = "0o444"
QUARTER_TURN_DEGREES = 90
HALF_TURN_DEGREES = 180


def make_page(row_index: int, *, status: str = "done", rotation: int = 0) -> Version2Page:
    page = make_read_page(f"6a000000-0000-4000-8000-{row_index:012d}", row_index, rotation=rotation)
    return replace(page, status=status)


def declare_in_the_raw_result(page: Version2Page, declarations: dict[str, object]) -> Version2Page:
    if page.ocr_output is None:
        raise ValueError("the page has no OCR output")
    raw = {name: content for name, content in page.ocr_output.raw.items() if name != "engine"} | declarations
    return replace(page, ocr_output=replace(page.ocr_output, raw=raw))


def give_other_illustrations(page: Version2Page, names: tuple[str, ...]) -> Version2Page:
    if page.ocr_output is None:
        raise ValueError("the page has no OCR output")
    illustrations = {name.format(key=page.key): f"illustration {name}".encode() for name in names}
    return replace(page, ocr_output=replace(page.ocr_output, illustrations=illustrations))


def build_raw_result_path(page: Version2Page) -> str:
    return f"ocr/{page.key}.json"


def build_illustration_path(page: Version2Page, number: int = 1) -> str:
    return f"images/{page.key}_{number}.jpg"


def list_reading_paths(page: Version2Page) -> list[str]:
    return [path for path in page.files if path != page.scan_path]


READ_PAGE = make_page(1, rotation=QUARTER_TURN_DEGREES)
PAGE_NEVER_READ = replace(make_page(2, status="queued"), ocr_output=None)
PAGE_OF_A_FAILED_ATTEMPT = make_page(3, status="error")
PAGE_WITHOUT_A_RAW_RESULT = make_page(4)
PAGE_WITH_A_MALFORMED_RAW_RESULT = make_page(5)
PAGE_WITH_AN_OVERSIZED_RAW_RESULT = make_page(6)
PAGE_WHOSE_RAW_RESULT_DECLARES_NO_ENGINE = declare_in_the_raw_result(make_page(7), {})
PAGE_WHOSE_ENGINE_HOLDS_MARKUP = declare_in_the_raw_result(make_page(8), {"engine": HOSTILE_ENGINE})
PAGE_WITHOUT_AN_ILLUSTRATION = give_other_illustrations(make_page(9), ())
PAGE_WITH_SEVERAL_ILLUSTRATIONS = give_other_illustrations(make_page(10), ("{key}_1.jpg", "{key}_2.jpg"))
ILLUSTRATION_OUTSIDE_THE_FORMAT = f"images/{PAGE_WITH_SEVERAL_ILLUSTRATIONS.key}_cover.jpg"
PAGE_WITHOUT_ITS_SCAN = replace(make_page(11), scan=None)
PAGE_QUEUED_AGAIN = make_page(12, status="queued", rotation=HALF_TURN_DEGREES)
PAGE_IN_ERROR_WITHOUT_A_SUMMARY = make_page(13, status="error", rotation=HALF_TURN_DEGREES)
PAGE_READ_WITHOUT_A_SUMMARY = make_page(14, rotation=HALF_TURN_DEGREES)
PAGE_WHOSE_RAW_RESULT_IS_A_LINK_INTO_THE_LIBRARY = make_page(15)
PAGE_WHOSE_ILLUSTRATION_IS_A_LINK_OUT_OF_THE_LIBRARY = make_page(16)
PAGE_WHOSE_MARKDOWN_IS_A_DIRECTORY = make_page(17)
PAGE_WHOSE_MARKDOWN_HAS_ANOTHER_NAME = make_page(18)
PAGES_WITHOUT_A_SUMMARY = (PAGE_IN_ERROR_WITHOUT_A_SUMMARY, PAGE_READ_WITHOUT_A_SUMMARY)
BOOK = Version2Document(
    id="0a000000-0000-4000-8000-000000000000",
    slug="example-book",
    title="Example Book",
    author="Jane Doe",
    pages=(
        READ_PAGE,
        PAGE_NEVER_READ,
        PAGE_OF_A_FAILED_ATTEMPT,
        PAGE_WITHOUT_A_RAW_RESULT,
        PAGE_WITH_A_MALFORMED_RAW_RESULT,
        PAGE_WITH_AN_OVERSIZED_RAW_RESULT,
        PAGE_WHOSE_RAW_RESULT_DECLARES_NO_ENGINE,
        PAGE_WHOSE_ENGINE_HOLDS_MARKUP,
        PAGE_WITHOUT_AN_ILLUSTRATION,
        PAGE_WITH_SEVERAL_ILLUSTRATIONS,
        PAGE_WITHOUT_ITS_SCAN,
        PAGE_QUEUED_AGAIN,
        PAGE_IN_ERROR_WITHOUT_A_SUMMARY,
        PAGE_READ_WITHOUT_A_SUMMARY,
        PAGE_WHOSE_RAW_RESULT_IS_A_LINK_INTO_THE_LIBRARY,
        PAGE_WHOSE_ILLUSTRATION_IS_A_LINK_OUT_OF_THE_LIBRARY,
        PAGE_WHOSE_MARKDOWN_IS_A_DIRECTORY,
        PAGE_WHOSE_MARKDOWN_HAS_ANOTHER_NAME,
    ),
)


@dataclass(frozen=True)
class FirstReading:
    paths: tuple[str, ...]
    engine: EngineIdentity
    rotation: int | None
    created_at: str
    summary: object
    detected_numbers: tuple[str, ...]


def expect_first_reading(
    page: Version2Page,
    *,
    lacking: tuple[str, ...] = (),
    engine: EngineIdentity = DECLARED_ENGINE,
    rotation: int | None = 0,
    has_summary: bool = True,
) -> FirstReading:
    if page.ocr_output is None:
        raise ValueError("the page has no OCR output")
    summary = page.ocr_output.summary
    return FirstReading(
        paths=tuple(sorted(path for path in list_reading_paths(page) if path not in lacking)),
        engine=engine,
        rotation=rotation,
        created_at=str(summary["at"]) if has_summary else timestamps.iso(ADOPTION_MOMENT),
        summary=dict(summary) if has_summary else None,
        detected_numbers=page.ocr_output.detected_numbers,
    )


EXPECTED_READINGS: dict[str, FirstReading | None] = {
    READ_PAGE.id: expect_first_reading(READ_PAGE, rotation=QUARTER_TURN_DEGREES),
    PAGE_NEVER_READ.id: None,
    PAGE_OF_A_FAILED_ATTEMPT.id: None,
    PAGE_WITHOUT_A_RAW_RESULT.id: expect_first_reading(
        PAGE_WITHOUT_A_RAW_RESULT, lacking=(build_raw_result_path(PAGE_WITHOUT_A_RAW_RESULT),), engine=UNKNOWN_ENGINE
    ),
    PAGE_WITH_A_MALFORMED_RAW_RESULT.id: expect_first_reading(PAGE_WITH_A_MALFORMED_RAW_RESULT, engine=UNKNOWN_ENGINE),
    PAGE_WITH_AN_OVERSIZED_RAW_RESULT.id: expect_first_reading(
        PAGE_WITH_AN_OVERSIZED_RAW_RESULT, engine=UNKNOWN_ENGINE
    ),
    PAGE_WHOSE_RAW_RESULT_DECLARES_NO_ENGINE.id: expect_first_reading(
        PAGE_WHOSE_RAW_RESULT_DECLARES_NO_ENGINE, engine=UNKNOWN_ENGINE
    ),
    PAGE_WHOSE_ENGINE_HOLDS_MARKUP.id: expect_first_reading(PAGE_WHOSE_ENGINE_HOLDS_MARKUP, engine=CLEANED_ENGINE),
    PAGE_WITHOUT_AN_ILLUSTRATION.id: expect_first_reading(PAGE_WITHOUT_AN_ILLUSTRATION),
    PAGE_WITH_SEVERAL_ILLUSTRATIONS.id: expect_first_reading(PAGE_WITH_SEVERAL_ILLUSTRATIONS),
    PAGE_WITHOUT_ITS_SCAN.id: expect_first_reading(PAGE_WITHOUT_ITS_SCAN),
    PAGE_QUEUED_AGAIN.id: expect_first_reading(PAGE_QUEUED_AGAIN, rotation=None),
    PAGE_IN_ERROR_WITHOUT_A_SUMMARY.id: expect_first_reading(
        PAGE_IN_ERROR_WITHOUT_A_SUMMARY, rotation=None, has_summary=False
    ),
    PAGE_READ_WITHOUT_A_SUMMARY.id: expect_first_reading(
        PAGE_READ_WITHOUT_A_SUMMARY, rotation=HALF_TURN_DEGREES, has_summary=False
    ),
    PAGE_WHOSE_RAW_RESULT_IS_A_LINK_INTO_THE_LIBRARY.id: expect_first_reading(
        PAGE_WHOSE_RAW_RESULT_IS_A_LINK_INTO_THE_LIBRARY,
        lacking=(build_raw_result_path(PAGE_WHOSE_RAW_RESULT_IS_A_LINK_INTO_THE_LIBRARY),),
        engine=UNKNOWN_ENGINE,
    ),
    PAGE_WHOSE_ILLUSTRATION_IS_A_LINK_OUT_OF_THE_LIBRARY.id: expect_first_reading(
        PAGE_WHOSE_ILLUSTRATION_IS_A_LINK_OUT_OF_THE_LIBRARY,
        lacking=(build_illustration_path(PAGE_WHOSE_ILLUSTRATION_IS_A_LINK_OUT_OF_THE_LIBRARY),),
    ),
    PAGE_WHOSE_MARKDOWN_IS_A_DIRECTORY.id: None,
    PAGE_WHOSE_MARKDOWN_HAS_ANOTHER_NAME.id: expect_first_reading(PAGE_WHOSE_MARKDOWN_HAS_ANOTHER_NAME),
}
PATHS_THAT_HOLD_NO_REGULAR_FILE = sorted(
    (
        build_raw_result_path(PAGE_WHOSE_RAW_RESULT_IS_A_LINK_INTO_THE_LIBRARY),
        build_illustration_path(PAGE_WHOSE_ILLUSTRATION_IS_A_LINK_OUT_OF_THE_LIBRARY),
        PAGE_WHOSE_MARKDOWN_IS_A_DIRECTORY.markdown_path,
    )
)
ADOPTED_READING_COUNT = sum(reading is not None for reading in EXPECTED_READINGS.values())
SUMMARY_OF_THE_FIRST_START = (
    f"1 document(s) reconciled, 0 failed, 17 scan(s) and {ADOPTED_READING_COUNT} reading(s) adopted,"
    " 3 page(s) without a reading, 0 file(s) of someone else left alone, 1 folder(s) of the store that no row names"
)
SUMMARY_OF_THE_SECOND_START = (
    "1 document(s) reconciled, 0 failed, 0 scan(s) and 0 reading(s) adopted,"
    " 3 page(s) without a reading, 3 file(s) of someone else left alone, 1 folder(s) of the store that no row names"
)


def replace_as_the_previous_api(name: Path, content: bytes) -> None:
    name.unlink()
    name.write_bytes(content)
    name.chmod(0o644)


def write_someone_s_notes(name: Path) -> Path:
    name.parent.mkdir(parents=True, exist_ok=True)
    name.write_bytes(SOMEONE_S_NOTES)
    name.chmod(0o644)
    return name


def link_into_a_reading_folder(
    settings: Settings, document: Version2Document, page: Version2Page, reading_id: str, paths: list[str]
) -> Path:
    reading_folder = settings.library_dir / ".store" / document.id / page.id / "readings" / reading_id
    for path in paths:
        (reading_folder / path).parent.mkdir(parents=True, exist_ok=True)
        os.link(settings.library_dir / document.slug / path, reading_folder / path)
    return reading_folder


def remove_the_summaries(settings: Settings, pages: tuple[Version2Page, ...]) -> None:
    with closing(sqlite3.connect(settings.db_path)) as connection, connection:
        connection.executemany("UPDATE pages SET ocr = NULL WHERE id = ?", [(page.id,) for page in pages])


@dataclass(frozen=True)
class Bystanders:
    file_of_the_library: Path
    file_outside_the_library: Path
    other_name_of_a_markdown: Path


def arrange_the_states_of_the_pages(settings: Settings, outside: Path) -> Bystanders:
    folder = settings.library_dir / BOOK.slug
    bystanders = Bystanders(
        file_of_the_library=write_someone_s_notes(folder / "notes-of-the-reader.json"),
        file_outside_the_library=write_someone_s_notes(outside / "notes-of-the-reader.jpg"),
        other_name_of_a_markdown=outside / "markdown-linked-elsewhere.md",
    )
    (folder / PAGE_OF_A_FAILED_ATTEMPT.markdown_path).unlink()
    link_into_a_reading_folder(
        settings,
        BOOK,
        PAGE_OF_A_FAILED_ATTEMPT,
        FOLDER_OF_A_FAILED_ATTEMPT_ID,
        [build_raw_result_path(PAGE_OF_A_FAILED_ATTEMPT), build_illustration_path(PAGE_OF_A_FAILED_ATTEMPT)],
    )
    (folder / build_raw_result_path(PAGE_WITHOUT_A_RAW_RESULT)).unlink()
    replace_as_the_previous_api(
        folder / build_raw_result_path(PAGE_WITH_A_MALFORMED_RAW_RESULT), b'{"engine": {"name": '
    )
    oversized_raw_result = json.dumps({"engine": {"name": "example-ocr"}}).encode() + b" " * RAW_RESULT_BYTES_LIMIT
    replace_as_the_previous_api(folder / build_raw_result_path(PAGE_WITH_AN_OVERSIZED_RAW_RESULT), oversized_raw_result)
    write_someone_s_notes(folder / ILLUSTRATION_OUTSIDE_THE_FORMAT)
    raw_result = folder / build_raw_result_path(PAGE_WHOSE_RAW_RESULT_IS_A_LINK_INTO_THE_LIBRARY)
    raw_result.unlink()
    raw_result.symlink_to(bystanders.file_of_the_library)
    illustration = folder / build_illustration_path(PAGE_WHOSE_ILLUSTRATION_IS_A_LINK_OUT_OF_THE_LIBRARY)
    illustration.unlink()
    illustration.symlink_to(bystanders.file_outside_the_library)
    markdown = folder / PAGE_WHOSE_MARKDOWN_IS_A_DIRECTORY.markdown_path
    markdown.unlink()
    markdown.mkdir()
    os.link(folder / PAGE_WHOSE_MARKDOWN_HAS_ANOTHER_NAME.markdown_path, bystanders.other_name_of_a_markdown)
    remove_the_summaries(settings, PAGES_WITHOUT_A_SUMMARY)
    return bystanders


@contextmanager
def starting_the_api_without_reading_pages(directory: Path) -> Iterator[list[logging.LogRecord]]:
    with pytest.MonkeyPatch.context() as patch, capturing_the_reconciliation_s_log() as records:
        patch.setattr(OcrLoop, "start", lambda self: None)
        patch.setattr(SystemClock, "now", lambda self: ADOPTION_MOMENT)
        with running_api(directory):
            wait_for(lambda: select_summaries(records))
        yield records


def read_reading(settings: Settings, page: PageRecord) -> ReadingRecord | None:
    if page.reading_id is None:
        return None
    with closing(Database(settings.db_path)) as database:
        return SqliteCatalog(database).get_reading(page.reading_id)


def describe_file(name: Path) -> tuple[str, int, bytes]:
    status = name.lstat()
    return oct(status.st_mode & 0o777), status.st_nlink, name.read_bytes()


@dataclass(frozen=True)
class AdoptedPage:
    status: str
    has_scan_record: bool
    reading_id: str | None
    reading: FirstReading | None
    recorded_files: dict[str, tuple[str, int]]
    stored_files: dict[str, tuple[str, int]]
    reading_folders: dict[str, FileIdentities]
    published_names: FileIdentities
    published_modes: dict[str, str]


def capture_page(settings: Settings, document: Version2Document, page: Version2Page) -> AdoptedPage:
    record = read_page_record(settings, page.id)
    reading = read_reading(settings, record)
    document_folder = settings.library_dir / document.slug
    readings_folder = settings.library_dir / ".store" / document.id / page.id / "readings"
    reading_folders = {
        folder.name: identify_files_under(folder) for folder in sorted(readings_folder.glob("*")) if folder.is_dir()
    }
    published_paths = [
        path
        for path in list_reading_paths(page)
        if (document_folder / path).is_file() and not (document_folder / path).is_symlink()
    ]
    stored_folder = readings_folder / (record.reading_id or "none")
    return AdoptedPage(
        status=record.status,
        has_scan_record=record.scan_record is not None,
        reading_id=record.reading_id,
        reading=None
        if reading is None
        else FirstReading(
            paths=tuple(sorted(file.path for file in reading.files)),
            engine=reading.engine,
            rotation=reading.rotation,
            created_at=reading.created_at,
            summary=reading.summary,
            detected_numbers=reading.detected_numbers,
        ),
        recorded_files={} if reading is None else {file.path: (file.sha256, file.size_bytes) for file in reading.files},
        stored_files={
            path: (
                hashlib.sha256((stored_folder / path).read_bytes()).hexdigest(),
                (stored_folder / path).stat().st_size,
            )
            for path in reading_folders.get(record.reading_id or "none", {})
        },
        reading_folders=reading_folders,
        published_names={path: identify(document_folder / path) for path in published_paths},
        published_modes={path: oct((document_folder / path).lstat().st_mode & 0o777) for path in published_paths},
    )


def select_what_is_stored(page: AdoptedPage) -> tuple[object, ...]:
    return (page.status, page.reading_id, page.reading, page.recorded_files, page.stored_files, page.reading_folders)


@dataclass(frozen=True)
class AdoptedLibrary:
    pages: dict[str, AdoptedPage]
    bystanders_before: list[tuple[str, int, bytes]]
    bystanders: list[tuple[str, int, bytes]]
    illustration_outside_the_format: tuple[str, int, bytes]
    other_name_of_a_markdown: tuple[int, int]
    warnings: list[str]
    summaries: list[str]
    pages_once_restarted: dict[str, AdoptedPage]
    files_of_someone_else_once_restarted: list[str]
    someone_s_raw_result_before: tuple[tuple[int, int], tuple[str, int, bytes]]
    someone_s_raw_result_once_restarted: tuple[tuple[int, int], tuple[str, int, bytes]]
    trashed_names_once_restarted: list[str]
    summaries_once_restarted: list[str]


@pytest.fixture(scope="module")
def adopted_library(tmp_path_factory: pytest.TempPathFactory) -> AdoptedLibrary:
    directory = tmp_path_factory.mktemp("api")
    with preparing_settings(directory) as settings:
        build_version_2_library(settings, (BOOK,))
    bystanders = arrange_the_states_of_the_pages(settings, directory / "outside")
    links_targets = (bystanders.file_of_the_library, bystanders.file_outside_the_library)
    bystanders_before = [describe_file(name) for name in links_targets]
    document_folder = settings.library_dir / BOOK.slug

    with starting_the_api_without_reading_pages(directory) as records:
        pages = {page.id: capture_page(settings, BOOK, page) for page in BOOK.pages}
        captured_bystanders = [describe_file(name) for name in links_targets]
        illustration_outside_the_format = describe_file(document_folder / ILLUSTRATION_OUTSIDE_THE_FORMAT)
        other_name_of_a_markdown = identify(bystanders.other_name_of_a_markdown)
        warnings = select_messages(records, logging.WARNING)
        summaries = select_summaries(records)
    someone_s_raw_result = write_someone_s_notes(document_folder / build_raw_result_path(PAGE_WITHOUT_A_RAW_RESULT))
    someone_s_raw_result_before = (identify(someone_s_raw_result), describe_file(someone_s_raw_result))
    with starting_the_api_without_reading_pages(directory) as records:
        return AdoptedLibrary(
            pages=pages,
            bystanders_before=bystanders_before,
            bystanders=captured_bystanders,
            illustration_outside_the_format=illustration_outside_the_format,
            other_name_of_a_markdown=other_name_of_a_markdown,
            warnings=warnings,
            summaries=summaries,
            pages_once_restarted={page.id: capture_page(settings, BOOK, page) for page in BOOK.pages},
            files_of_someone_else_once_restarted=sorted(
                message.split(": ", 1)[1].split(" is a file of someone else")[0]
                for message in select_messages(records, logging.INFO)
                if " is a file of someone else" in message
            ),
            someone_s_raw_result_before=someone_s_raw_result_before,
            someone_s_raw_result_once_restarted=(identify(someone_s_raw_result), describe_file(someone_s_raw_result)),
            trashed_names_once_restarted=sorted(path.name for path in (settings.library_dir / ".trash").iterdir()),
            summaries_once_restarted=select_summaries(records),
        )


def make_book(row_index: int, slug: str) -> Version2Document:
    return Version2Document(
        id=f"0b000000-0000-4000-8000-{row_index:012d}",
        slug=slug,
        title=slug.replace("-", " ").title(),
        author="John Roe",
        pages=(make_read_page(f"6b000000-0000-4000-8000-{row_index:012d}", row_index),),
    )


BOOK_STOPPED_BEFORE_ITS_ROWS = make_book(1, "sample-atlas")
BOOK_STOPPED_BEFORE_ITS_READING = make_book(2, "sample-guide")
BOOK_STOPPED_BEFORE_ITS_MARKDOWN = make_book(3, "sample-almanac")
BOOK_STOPPED_BEFORE_THE_MODE_OF_ITS_FILES = make_book(4, "sample-herbal")
BOOK_BESIDE_AN_EMPTY_FOLDER = make_book(5, "sample-bestiary")
BOOK_BESIDE_A_PARTIAL_FOLDER = make_book(6, "sample-lexicon")
INTERRUPTED_BOOKS = (
    BOOK_STOPPED_BEFORE_ITS_ROWS,
    BOOK_STOPPED_BEFORE_ITS_READING,
    BOOK_STOPPED_BEFORE_ITS_MARKDOWN,
    BOOK_STOPPED_BEFORE_THE_MODE_OF_ITS_FILES,
    BOOK_BESIDE_AN_EMPTY_FOLDER,
    BOOK_BESIDE_A_PARTIAL_FOLDER,
)
BOOKS_THAT_FAIL_AT_THE_FIRST_START = INTERRUPTED_BOOKS[:3]
SUMMARY_OF_THE_INTERRUPTED_START = (
    "3 document(s) reconciled, 3 failed, 3 scan(s) and 3 reading(s) adopted,"
    " 0 page(s) without a reading, 0 file(s) of someone else left alone, 4 folder(s) of the store that no row names"
)
SUMMARY_OF_THE_RESUMED_START = (
    "6 document(s) reconciled, 0 failed, 3 scan(s) and 3 reading(s) adopted,"
    " 0 page(s) without a reading, 0 file(s) of someone else left alone, 2 folder(s) of the store that no row names"
)


def refuse_to_adopt_the_reading_of(
    refused_page_id: str, adopt_reading: Callable[[SqliteCatalog, str, NewReading], None]
) -> Callable[[SqliteCatalog, str, NewReading], None]:
    def adopt_all_but_the_reading_of_the_page(self: SqliteCatalog, page_id: str, reading: NewReading) -> None:
        if page_id == refused_page_id:
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        adopt_reading(self, page_id, reading)

    return adopt_all_but_the_reading_of_the_page


def refuse_to_store_the_reading_of(
    refused_page_id: str, adopt_reading: Callable[..., StoredReading]
) -> Callable[..., StoredReading]:
    def store_all_but_the_reading_of_the_page(
        self: FilesystemStore,
        address: ReadingAddress,
        key: str,
        published_document: PurePath,
        published_files: dict[str, FileIdentity],
    ) -> StoredReading:
        if address.page_id == refused_page_id:
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        return adopt_reading(self, address, key, published_document, published_files)

    return store_all_but_the_reading_of_the_page


def refuse_the_markdown_links_into(folder: Path, link: Callable[..., None]) -> Callable[..., None]:
    def link_all_but_a_markdown_into_the_folder(source: str | Path, destination: str | Path, **options: object) -> None:
        if Path(destination).is_relative_to(folder) and Path(destination).suffix == ".md":
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        link(source, destination, **options)

    return link_all_but_a_markdown_into_the_folder


@dataclass(frozen=True)
class InterruptedLibrary:
    pages_once_stopped: dict[str, AdoptedPage]
    errors_once_stopped: list[str]
    summaries_once_stopped: list[str]
    files_of_the_folders_arranged: dict[str, FileIdentities]
    pages: dict[str, AdoptedPage]
    errors: list[str]
    summaries: list[str]


@pytest.fixture(scope="module")
def interrupted_library(tmp_path_factory: pytest.TempPathFactory) -> InterruptedLibrary:
    directory = tmp_path_factory.mktemp("api")
    with preparing_settings(directory) as settings:
        build_version_2_library(settings, INTERRUPTED_BOOKS)
    store = settings.library_dir / ".store"
    arranged_folders = {
        "left writable": link_into_a_reading_folder(
            settings,
            BOOK_STOPPED_BEFORE_THE_MODE_OF_ITS_FILES,
            BOOK_STOPPED_BEFORE_THE_MODE_OF_ITS_FILES.pages[0],
            FOLDER_LEFT_WRITABLE_ID,
            list_reading_paths(BOOK_STOPPED_BEFORE_THE_MODE_OF_ITS_FILES.pages[0]),
        ),
        "empty": link_into_a_reading_folder(
            settings, BOOK_BESIDE_AN_EMPTY_FOLDER, BOOK_BESIDE_AN_EMPTY_FOLDER.pages[0], EMPTY_FOLDER_ID, []
        ),
        "partial": link_into_a_reading_folder(
            settings,
            BOOK_BESIDE_A_PARTIAL_FOLDER,
            BOOK_BESIDE_A_PARTIAL_FOLDER.pages[0],
            PARTIAL_FOLDER_ID,
            [build_raw_result_path(BOOK_BESIDE_A_PARTIAL_FOLDER.pages[0])],
        ),
        "whole": link_into_a_reading_folder(
            settings,
            BOOK_BESIDE_A_PARTIAL_FOLDER,
            BOOK_BESIDE_A_PARTIAL_FOLDER.pages[0],
            WHOLE_FOLDER_ID,
            list_reading_paths(BOOK_BESIDE_A_PARTIAL_FOLDER.pages[0]),
        ),
    }
    arranged_folders["empty"].mkdir(parents=True)
    files_of_the_folders_arranged = {name: identify_files_under(folder) for name, folder in arranged_folders.items()}
    pages = [(document, document.pages[0]) for document in INTERRUPTED_BOOKS]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            SqliteCatalog,
            "adopt_reading",
            refuse_to_adopt_the_reading_of(BOOK_STOPPED_BEFORE_ITS_ROWS.pages[0].id, SqliteCatalog.adopt_reading),
        )
        patch.setattr(
            FilesystemStore,
            "adopt_reading",
            refuse_to_store_the_reading_of(BOOK_STOPPED_BEFORE_ITS_READING.pages[0].id, FilesystemStore.adopt_reading),
        )
        patch.setattr(os, "link", refuse_the_markdown_links_into(store / BOOK_STOPPED_BEFORE_ITS_MARKDOWN.id, os.link))
        with starting_the_api_without_reading_pages(directory) as records:
            pages_once_stopped = {page.id: capture_page(settings, document, page) for document, page in pages}
            errors_once_stopped = select_messages(records, logging.ERROR)
            summaries_once_stopped = select_summaries(records)
    with starting_the_api_without_reading_pages(directory) as records:
        return InterruptedLibrary(
            pages_once_stopped=pages_once_stopped,
            errors_once_stopped=errors_once_stopped,
            summaries_once_stopped=summaries_once_stopped,
            files_of_the_folders_arranged=files_of_the_folders_arranged,
            pages={page.id: capture_page(settings, document, page) for document, page in pages},
            errors=select_messages(records, logging.ERROR),
            summaries=select_summaries(records),
        )


class TestALibraryThatTheApiWroteBeforeTheStore:
    class TestWhenTheApiStartsOnIt:
        def test_should_record_as_its_first_reading_the_output_of_each_page_whose_markdown_is_a_regular_file(
            self, adopted_library: AdoptedLibrary
        ) -> None:
            readings = {page_id: page.reading for page_id, page in adopted_library.pages.items()}
            mismatches = {
                page_id: (readings[page_id], expected_reading)
                for page_id, expected_reading in EXPECTED_READINGS.items()
                if readings[page_id] != expected_reading
            }
            assert (len(readings), mismatches) == (len(BOOK.pages), {})

        def test_should_keep_each_file_of_a_reading_in_the_store_as_the_file_that_its_document_holds(
            self, adopted_library: AdoptedLibrary
        ) -> None:
            adopted_pages = [page for page in adopted_library.pages.values() if page.reading_id is not None]
            mismatches = [
                (page.reading_folders, page.published_names)
                for page in adopted_pages
                if page.reading_folders != {page.reading_id: page.published_names}
            ]
            assert (len(adopted_pages), mismatches) == (ADOPTED_READING_COUNT, [])

        def test_should_make_each_file_of_a_reading_read_only(self, adopted_library: AdoptedLibrary) -> None:
            modes = [
                mode
                for page in adopted_library.pages.values()
                if page.reading_id is not None
                for mode in page.published_modes.values()
            ]
            assert (len(modes) > ADOPTED_READING_COUNT, set(modes)) == (True, {READ_ONLY_MODE})

        def test_should_record_the_hash_and_the_size_of_each_file_as_the_store_holds_it(
            self, adopted_library: AdoptedLibrary
        ) -> None:
            adopted_pages = [page for page in adopted_library.pages.values() if page.reading_id is not None]
            mismatches = [page for page in adopted_pages if page.recorded_files != page.stored_files]
            assert (sum(len(page.recorded_files) for page in adopted_pages) > ADOPTED_READING_COUNT, mismatches) == (
                True,
                [],
            )

        def test_should_leave_the_status_of_each_page_as_it_was(self, adopted_library: AdoptedLibrary) -> None:
            statuses = {page_id: page.status for page_id, page in adopted_library.pages.items()}
            assert statuses == {page.id: page.status for page in BOOK.pages}

        def test_should_sum_up_what_it_adopted(self, adopted_library: AdoptedLibrary) -> None:
            assert [summary.split(": ", 1)[1] for summary in adopted_library.summaries] == [SUMMARY_OF_THE_FIRST_START]

        class TestWhenAPageHasNoMarkdownBesideTheFilesOfAFailedAttemptThatAnUnnamedFolderHolds:
            def test_should_record_no_reading_and_make_no_folder_for_it(self, adopted_library: AdoptedLibrary) -> None:
                page = adopted_library.pages[PAGE_OF_A_FAILED_ATTEMPT.id]
                assert (page.reading_id, page.reading_folders) == (
                    None,
                    {FOLDER_OF_A_FAILED_ATTEMPT_ID: page.published_names},
                )

            def test_should_leave_its_files_writable_as_they_were(self, adopted_library: AdoptedLibrary) -> None:
                page = adopted_library.pages[PAGE_OF_A_FAILED_ATTEMPT.id]
                assert list(page.published_modes.values()) == [WRITABLE_MODE, WRITABLE_MODE]

        class TestWhenAPageHasNoScan:
            def test_should_adopt_its_output_all_the_same_and_record_no_scan(
                self, adopted_library: AdoptedLibrary
            ) -> None:
                page = adopted_library.pages[PAGE_WITHOUT_ITS_SCAN.id]
                assert (page.reading_id is not None, page.has_scan_record) == (True, False)

        class TestWhenAnIllustrationIsNamedOutsideTheFormat:
            def test_should_leave_it_writable_under_its_one_name(self, adopted_library: AdoptedLibrary) -> None:
                assert adopted_library.illustration_outside_the_format[:2] == (WRITABLE_MODE, 1)

        class TestWhenSomethingElseThanARegularFileStandsAtANameOfAPage:
            def test_should_leave_what_a_symbolic_link_leads_to_with_its_mode_and_no_other_name(
                self, adopted_library: AdoptedLibrary
            ) -> None:
                assert (adopted_library.bystanders_before, adopted_library.bystanders) == (
                    [(WRITABLE_MODE, 1, SOMEONE_S_NOTES)] * 2,
                    adopted_library.bystanders_before,
                )

            def test_should_log_the_name(self, adopted_library: AdoptedLibrary) -> None:
                warnings = [warning for warning in adopted_library.warnings if "is not adopted, and" in warning]
                paths = [warning.split("holds no regular file at ")[1].split(":")[0] for warning in warnings]
                assert sorted(paths) == PATHS_THAT_HOLD_NO_REGULAR_FILE

        class TestWhenTheMarkdownOfAPageHasAnotherNameOutsideTheLibrary:
            def test_should_adopt_it_as_any_other_and_leave_its_other_name_on_the_same_file(
                self, adopted_library: AdoptedLibrary
            ) -> None:
                page = adopted_library.pages[PAGE_WHOSE_MARKDOWN_HAS_ANOTHER_NAME.id]
                markdown_path = PAGE_WHOSE_MARKDOWN_HAS_ANOTHER_NAME.markdown_path
                assert adopted_library.other_name_of_a_markdown == page.published_names[markdown_path]

        class TestWhenTheApiStartsAgain:
            def test_should_leave_every_page_with_the_reading_and_the_folders_it_had(
                self, adopted_library: AdoptedLibrary
            ) -> None:
                stored_pages = {page_id: select_what_is_stored(page) for page_id, page in adopted_library.pages.items()}
                stored_pages_once_restarted = {
                    page_id: select_what_is_stored(page)
                    for page_id, page in adopted_library.pages_once_restarted.items()
                }
                assert (len(stored_pages), stored_pages_once_restarted) == (len(BOOK.pages), stored_pages)

            def test_should_adopt_nothing_more(self, adopted_library: AdoptedLibrary) -> None:
                summaries = [summary.split(": ", 1)[1] for summary in adopted_library.summaries_once_restarted]
                assert summaries == [SUMMARY_OF_THE_SECOND_START]

            def test_should_count_as_someone_s_what_stands_at_a_name_of_a_page_that_its_reading_lacks(
                self, adopted_library: AdoptedLibrary
            ) -> None:
                assert adopted_library.files_of_someone_else_once_restarted == sorted(
                    (
                        build_raw_result_path(PAGE_WITHOUT_A_RAW_RESULT),
                        build_raw_result_path(PAGE_WHOSE_RAW_RESULT_IS_A_LINK_INTO_THE_LIBRARY),
                        build_illustration_path(PAGE_WHOSE_ILLUSTRATION_IS_A_LINK_OUT_OF_THE_LIBRARY),
                    )
                )

            class TestWhenSomeonePutAFileAtTheNameOfTheRawResultThatAnAdoptedReadingLacks:
                def test_should_leave_it_at_its_name_the_same_file_with_the_same_content(
                    self, adopted_library: AdoptedLibrary
                ) -> None:
                    assert (
                        adopted_library.someone_s_raw_result_before[1],
                        adopted_library.someone_s_raw_result_once_restarted,
                    ) == ((WRITABLE_MODE, 1, SOMEONE_S_NOTES), adopted_library.someone_s_raw_result_before)

                def test_should_send_nothing_to_the_trash(self, adopted_library: AdoptedLibrary) -> None:
                    assert adopted_library.trashed_names_once_restarted == []

    class TestWhenTheApiStopsWhileItAdoptsTheOutputOfAPage:
        def test_should_record_no_reading_for_a_page_whose_book_failed(
            self, interrupted_library: InterruptedLibrary
        ) -> None:
            reading_ids = [
                interrupted_library.pages_once_stopped[book.pages[0].id].reading_id
                for book in BOOKS_THAT_FAIL_AT_THE_FIRST_START
            ]
            assert (reading_ids, interrupted_library.errors_once_stopped) == (
                [None, None, None],
                [
                    f"document {book.id}: cannot reconcile its folder with the store"
                    for book in BOOKS_THAT_FAIL_AT_THE_FIRST_START
                ],
            )

        def test_should_leave_in_the_store_what_was_linked_before_the_stop(
            self, interrupted_library: InterruptedLibrary
        ) -> None:
            folders = [
                [
                    sorted(files)
                    for files in interrupted_library.pages_once_stopped[book.pages[0].id].reading_folders.values()
                ]
                for book in BOOKS_THAT_FAIL_AT_THE_FIRST_START
            ]
            assert folders == [
                [sorted(list_reading_paths(BOOK_STOPPED_BEFORE_ITS_ROWS.pages[0]))],
                [],
                [
                    sorted(
                        path
                        for path in list_reading_paths(BOOK_STOPPED_BEFORE_ITS_MARKDOWN.pages[0])
                        if not path.endswith(".md")
                    )
                ],
            ]

        def test_should_sum_up_the_books_that_failed_and_the_folders_left_unnamed(
            self, interrupted_library: InterruptedLibrary
        ) -> None:
            summaries = [summary.split(": ", 1)[1] for summary in interrupted_library.summaries_once_stopped]
            assert summaries == [SUMMARY_OF_THE_INTERRUPTED_START]

        class TestWhenTheApiStartsAgain:
            def test_should_give_every_page_one_current_reading_and_the_record_of_its_scan(
                self, interrupted_library: InterruptedLibrary
            ) -> None:
                pages = interrupted_library.pages.values()
                assert [(page.reading_id is not None, page.has_scan_record) for page in pages] == [(True, True)] * len(
                    INTERRUPTED_BOOKS
                )

            def test_should_record_each_reading_whole_as_the_files_that_its_document_holds(
                self, interrupted_library: InterruptedLibrary
            ) -> None:
                mismatches = [
                    page
                    for page in interrupted_library.pages.values()
                    if page.reading_folders.get(page.reading_id or "none") != page.published_names
                    or sorted(page.recorded_files) != sorted(page.published_names)
                    or len(page.published_names) != len(list_reading_paths(INTERRUPTED_BOOKS[0].pages[0]))
                ]
                assert (len(interrupted_library.pages), mismatches) == (len(INTERRUPTED_BOOKS), [])

            def test_should_complete_the_folder_that_a_stop_left_and_make_no_other(
                self, interrupted_library: InterruptedLibrary
            ) -> None:
                books = (BOOK_STOPPED_BEFORE_ITS_ROWS, BOOK_STOPPED_BEFORE_ITS_MARKDOWN)
                folders_once_stopped = [
                    list(interrupted_library.pages_once_stopped[book.pages[0].id].reading_folders) for book in books
                ]
                folders = [list(interrupted_library.pages[book.pages[0].id].reading_folders) for book in books]
                reading_ids = [[interrupted_library.pages[book.pages[0].id].reading_id] for book in books]
                assert (len(folders_once_stopped[0]), folders, reading_ids) == (
                    1,
                    folders_once_stopped,
                    folders_once_stopped,
                )

            def test_should_make_one_folder_for_the_page_whose_reading_was_not_begun(
                self, interrupted_library: InterruptedLibrary
            ) -> None:
                page = interrupted_library.pages[BOOK_STOPPED_BEFORE_ITS_READING.pages[0].id]
                assert list(page.reading_folders) == [page.reading_id]

            def test_should_end_with_every_file_of_every_reading_read_only(
                self, interrupted_library: InterruptedLibrary
            ) -> None:
                modes = {mode for page in interrupted_library.pages.values() for mode in page.published_modes.values()}
                assert modes == {READ_ONLY_MODE}

            def test_should_reconcile_every_book_and_count_the_two_folders_it_did_not_take(
                self, interrupted_library: InterruptedLibrary
            ) -> None:
                summaries = [summary.split(": ", 1)[1] for summary in interrupted_library.summaries]
                assert (summaries, interrupted_library.errors) == ([SUMMARY_OF_THE_RESUMED_START], [])

        class TestWhenAStopLeftTheFilesLinkedAndStillWritable:
            def test_should_use_that_folder_and_make_no_other(self, interrupted_library: InterruptedLibrary) -> None:
                page = interrupted_library.pages_once_stopped[BOOK_STOPPED_BEFORE_THE_MODE_OF_ITS_FILES.pages[0].id]
                assert (page.reading_id, page.reading_folders) == (
                    FOLDER_LEFT_WRITABLE_ID,
                    {FOLDER_LEFT_WRITABLE_ID: interrupted_library.files_of_the_folders_arranged["left writable"]},
                )

            def test_should_make_each_of_its_files_read_only(self, interrupted_library: InterruptedLibrary) -> None:
                page = interrupted_library.pages_once_stopped[BOOK_STOPPED_BEFORE_THE_MODE_OF_ITS_FILES.pages[0].id]
                assert set(page.published_modes.values()) == {READ_ONLY_MODE}

        class TestWhenAnEmptyUnnamedFolderStandsBesideTheOutputOfThePage:
            def test_should_not_take_it_and_leave_it_where_it_is(self, interrupted_library: InterruptedLibrary) -> None:
                page = interrupted_library.pages_once_stopped[BOOK_BESIDE_AN_EMPTY_FOLDER.pages[0].id]
                other_folders = {name: files for name, files in page.reading_folders.items() if name != page.reading_id}
                assert (page.reading_id not in (None, EMPTY_FOLDER_ID), other_folders) == (True, {EMPTY_FOLDER_ID: {}})

        class TestWhenAPartialUnnamedFolderStandsBesideAWholeOne:
            def test_should_take_the_whole_one_and_leave_the_partial_one_where_it_is(
                self, interrupted_library: InterruptedLibrary
            ) -> None:
                page = interrupted_library.pages_once_stopped[BOOK_BESIDE_A_PARTIAL_FOLDER.pages[0].id]
                assert (page.reading_id, page.reading_folders) == (
                    WHOLE_FOLDER_ID,
                    {
                        PARTIAL_FOLDER_ID: interrupted_library.files_of_the_folders_arranged["partial"],
                        WHOLE_FOLDER_ID: interrupted_library.files_of_the_folders_arranged["whole"],
                    },
                )
