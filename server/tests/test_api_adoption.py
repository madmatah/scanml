"""The scans of a library that the api wrote before the store (version_2_library.py), adopted into the store when
the api starts: through the library on disk, the database and the log, with the real app, the OCR loop and the fake
sandbox on a Unix socket. The names that the store keeps for a page are read beside its readings, which
test_api_first_readings.py covers, but for the line that the adoption of a reading writes in its page's journal."""

from __future__ import annotations

import errno
import hashlib
import logging
import os
import stat
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path, PurePath

import pytest

from scanmylib.adapters.filesystem.store import FilesystemStore
from scanmylib.adapters.sqlite.catalog import SqliteCatalog
from scanmylib.application.reconciliation import StoreReconciliation
from scanmylib.application.store import StoredScan
from scanmylib.config import Settings
from scanmylib.domain.reading_journal import ReadingChangeCause, ReadingChangeRecord
from scanmylib.domain.records import ScanRecord
from support import (
    capturing_the_reconciliation_s_log,
    preparing_settings,
    read_page_record,
    read_reading_changes,
    running_api,
    select_messages,
    select_summaries,
    wait_for,
)
from version_2_library import (
    Version2Document,
    Version2Page,
    build_version_2_library,
    make_read_page,
    read_version_2_page_rows,
)

PAGE_WITH_A_SCAN = make_read_page("1a000000-0000-4000-8000-000000000000", 1)
PAGE_WITHOUT_A_SCAN = replace(make_read_page("1b000000-0000-4000-8000-000000000000", 2), scan=None)
PAGE_WITH_A_LINK_INTO_THE_LIBRARY = make_read_page("1c000000-0000-4000-8000-000000000000", 3)
PAGE_WITH_A_LINK_OUT_OF_THE_LIBRARY = make_read_page("1d000000-0000-4000-8000-000000000000", 4)
PAGE_WITH_A_DIRECTORY = make_read_page("1e000000-0000-4000-8000-000000000000", 5)
PAGE_WITH_A_SCAN_LINKED_ELSEWHERE = make_read_page("1f000000-0000-4000-8000-000000000000", 6)
BOOK = Version2Document(
    id="0a000000-0000-4000-8000-000000000000",
    slug="example-book",
    title="Example Book",
    author="Jane Doe",
    pages=(
        PAGE_WITH_A_SCAN,
        PAGE_WITHOUT_A_SCAN,
        PAGE_WITH_A_LINK_INTO_THE_LIBRARY,
        PAGE_WITH_A_LINK_OUT_OF_THE_LIBRARY,
        PAGE_WITH_A_DIRECTORY,
        PAGE_WITH_A_SCAN_LINKED_ELSEWHERE,
    ),
)
ADOPTED_PAGES = (PAGE_WITH_A_SCAN, PAGE_WITH_A_SCAN_LINKED_ELSEWHERE)
PAGES_LEFT_ALONE = (
    PAGE_WITHOUT_A_SCAN,
    PAGE_WITH_A_LINK_INTO_THE_LIBRARY,
    PAGE_WITH_A_LINK_OUT_OF_THE_LIBRARY,
    PAGE_WITH_A_DIRECTORY,
)
PAGE_OF_THE_BOOK_THAT_CANNOT_BE_LINKED = make_read_page("2a000000-0000-4000-8000-000000000000", 7)
BOOK_THAT_CANNOT_BE_LINKED = Version2Document(
    id="0b000000-0000-4000-8000-000000000000",
    slug="sample-atlas",
    title="Sample Atlas",
    author="John Roe",
    pages=(PAGE_OF_THE_BOOK_THAT_CANNOT_BE_LINKED,),
)
PAGE_OF_THE_BOOK_STOPPED_BEFORE_ITS_ROWS = make_read_page("3a000000-0000-4000-8000-000000000000", 8)
BOOK_STOPPED_BEFORE_ITS_ROWS = Version2Document(
    id="0c000000-0000-4000-8000-000000000000",
    slug="sample-guide",
    title="Sample Guide",
    author="Jane Doe",
    pages=(PAGE_OF_THE_BOOK_STOPPED_BEFORE_ITS_ROWS,),
)
DOCUMENTS = (BOOK, BOOK_THAT_CANNOT_BE_LINKED, BOOK_STOPPED_BEFORE_ITS_ROWS)
ASSEMBLED_FILE_NAMES = frozenset({"document.md", "document.json", "INDEX.md", "library.json"})
NOTES_OF_THE_READER = b"notes that the reader keeps"
WRITABLE_MODE = "0o644"
READ_ONLY_MODE = "0o444"
SUMMARY_ONCE_EVERY_BOOK_IS_ADOPTED = (
    "3 document(s) reconciled, 0 failed, 2 scan(s) and 2 reading(s) adopted, 0 page(s) without a reading,"
    " 0 file(s) of someone else left alone,"
    " 0 folder(s) of the store that no row names"
)

NameStates = dict[str, tuple[object, ...]]


def describe_name(name: Path) -> tuple[object, ...]:
    status = name.lstat()
    if stat.S_ISLNK(status.st_mode):
        return ("symbolic link", os.readlink(name))
    if stat.S_ISDIR(status.st_mode):
        return ("directory",)
    return ("regular file", (status.st_dev, status.st_ino), name.read_bytes())


def describe_names_under(folder: Path, paths: list[str]) -> NameStates:
    return {path: describe_name(folder / path) for path in paths if os.path.lexists(folder / path)}


def list_paths_under(folder: Path) -> list[str]:
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*"))


def read_mode(name: Path) -> str:
    return oct(name.lstat().st_mode & 0o777)


def read_modes_of_regular_files(folder: Path, paths: list[str]) -> dict[str, str]:
    return {path: read_mode(folder / path) for path in paths if stat.S_ISREG((folder / path).lstat().st_mode)}


def describe_bystander(name: Path) -> tuple[str, int, bytes]:
    return read_mode(name), name.lstat().st_nlink, name.read_bytes()


def locate_published_scan(settings: Settings, document: Version2Document, page: Version2Page) -> Path:
    return settings.library_dir / document.slug / page.scan_path


def locate_stored_page(settings: Settings, document: Version2Document, page: Version2Page) -> Path:
    return settings.library_dir / ".store" / document.id / page.id


def compute_scan_record(page: Version2Page) -> ScanRecord:
    scan = page.files[page.scan_path]
    return ScanRecord(hashlib.sha256(scan).hexdigest(), len(scan))


@dataclass(frozen=True)
class Bystanders:
    file_of_the_library: Path
    file_outside_the_library: Path
    other_name_of_a_scan: Path


def put_what_stands_at_the_names_of_the_scans(settings: Settings, outside: Path) -> Bystanders:
    bystanders = Bystanders(
        file_of_the_library=settings.library_dir / BOOK.slug / "notes-of-the-reader.jpg",
        file_outside_the_library=outside / "notes-of-the-reader.jpg",
        other_name_of_a_scan=outside / "scan-linked-elsewhere.jpg",
    )
    outside.mkdir()
    for notes, page in (
        (bystanders.file_of_the_library, PAGE_WITH_A_LINK_INTO_THE_LIBRARY),
        (bystanders.file_outside_the_library, PAGE_WITH_A_LINK_OUT_OF_THE_LIBRARY),
    ):
        notes.write_bytes(NOTES_OF_THE_READER)
        notes.chmod(0o644)
        scan = locate_published_scan(settings, BOOK, page)
        scan.unlink()
        scan.symlink_to(notes)
    scan_replaced_by_a_directory = locate_published_scan(settings, BOOK, PAGE_WITH_A_DIRECTORY)
    scan_replaced_by_a_directory.unlink()
    scan_replaced_by_a_directory.mkdir()
    os.link(locate_published_scan(settings, BOOK, PAGE_WITH_A_SCAN_LINKED_ELSEWHERE), bystanders.other_name_of_a_scan)
    return bystanders


def refuse_the_links_into(folder: Path, link: Callable[..., None]) -> Callable[..., None]:
    def link_all_but_into_the_folder(source: str | Path, destination: str | Path, **options: object) -> None:
        if Path(destination).is_relative_to(folder):
            raise OSError(errno.EPERM, os.strerror(errno.EPERM))
        link(source, destination, **options)

    return link_all_but_into_the_folder


def refuse_to_record_the_scan_of(
    refused_page_id: str, record_scan: Callable[[SqliteCatalog, str, ScanRecord], None]
) -> Callable[[SqliteCatalog, str, ScanRecord], None]:
    def record_all_but_the_scan_of_the_page(self: SqliteCatalog, page_id: str, scan_record: ScanRecord) -> None:
        if page_id == refused_page_id:
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        record_scan(self, page_id, scan_record)

    return record_all_but_the_scan_of_the_page


@dataclass(frozen=True)
class AdoptedScan:
    record: ScanRecord | None
    published_name: tuple[object, ...]
    stored_names: NameStates
    mode: str | None


def capture_scan(settings: Settings, document: Version2Document, page: Version2Page) -> AdoptedScan:
    stored_page = locate_stored_page(settings, document, page)
    published_scan = locate_published_scan(settings, document, page)
    return AdoptedScan(
        record=read_page_record(settings, page.id).scan_record,
        published_name=describe_name(published_scan) if os.path.lexists(published_scan) else ("nothing",),
        stored_names=describe_names_under(
            stored_page, [path for path in list_paths_under(stored_page) if PurePath(path).parts[0] != "readings"]
        ),
        mode=read_mode(stored_page / "scan.jpg") if os.path.lexists(stored_page / "scan.jpg") else None,
    )


@dataclass(frozen=True)
class AdoptedLibrary:
    scans: dict[str, AdoptedScan]
    names_before: NameStates
    names: NameStates
    modes_of_the_book: dict[str, str]
    page_rows_before: list[tuple[object, ...]]
    page_rows_of_the_copy: list[tuple[object, ...]]
    bystanders_before: list[tuple[str, int, bytes]]
    bystanders: list[tuple[str, int, bytes]]
    other_name_of_a_scan: tuple[object, ...]
    warnings: list[str]
    errors: list[str]
    adopted_page_changes: list[ReadingChangeRecord]
    adopted_page_reading_id: str | None
    scans_once_restarted: dict[str, AdoptedScan]
    summaries_once_restarted: list[str]
    errors_once_restarted: list[str]


@pytest.fixture(scope="module")
def adopted_library(tmp_path_factory: pytest.TempPathFactory) -> AdoptedLibrary:
    directory = tmp_path_factory.mktemp("api")
    with preparing_settings(directory) as settings:
        build_version_2_library(settings, DOCUMENTS)
    bystanders = put_what_stands_at_the_names_of_the_scans(settings, directory / "outside")
    library = settings.library_dir
    paths_before = list_paths_under(library)
    names_before = describe_names_under(library, paths_before)
    page_rows_before = read_version_2_page_rows(settings.db_path)
    bystanders_before = [
        describe_bystander(name) for name in (bystanders.file_of_the_library, bystanders.file_outside_the_library)
    ]
    pages = [(document, page) for document in DOCUMENTS for page in document.pages]

    with pytest.MonkeyPatch.context() as patch, capturing_the_reconciliation_s_log() as records:
        patch.setattr(os, "link", refuse_the_links_into(library / ".store" / BOOK_THAT_CANNOT_BE_LINKED.id, os.link))
        patch.setattr(
            SqliteCatalog,
            "record_scan",
            refuse_to_record_the_scan_of(PAGE_OF_THE_BOOK_STOPPED_BEFORE_ITS_ROWS.id, SqliteCatalog.record_scan),
        )
        with running_api(directory):
            wait_for(lambda: select_summaries(records))
        adopted_library = AdoptedLibrary(
            scans={page.id: capture_scan(settings, document, page) for document, page in pages},
            names_before=names_before,
            names=describe_names_under(library, paths_before),
            modes_of_the_book=read_modes_of_regular_files(
                library, [path for path in paths_before if path.startswith(f"{BOOK.slug}/")]
            ),
            page_rows_before=page_rows_before,
            page_rows_of_the_copy=read_version_2_page_rows(settings.db_path.with_name("scanmylib.db.v2.bak")),
            bystanders_before=bystanders_before,
            bystanders=[
                describe_bystander(name)
                for name in (bystanders.file_of_the_library, bystanders.file_outside_the_library)
            ],
            other_name_of_a_scan=describe_name(bystanders.other_name_of_a_scan),
            warnings=select_messages(records, logging.WARNING),
            errors=select_messages(records, logging.ERROR),
            adopted_page_changes=read_reading_changes(settings, PAGE_WITH_A_SCAN.id),
            adopted_page_reading_id=read_page_record(settings, PAGE_WITH_A_SCAN.id).reading_id,
            scans_once_restarted={},
            summaries_once_restarted=[],
            errors_once_restarted=[],
        )
    with capturing_the_reconciliation_s_log() as records, running_api(directory):
        wait_for(lambda: select_summaries(records))
    return replace(
        adopted_library,
        scans_once_restarted={page.id: capture_scan(settings, document, page) for document, page in pages},
        summaries_once_restarted=select_summaries(records),
        errors_once_restarted=select_messages(records, logging.ERROR),
    )


FIRST_BOOK = Version2Document(
    id="0a000000-0000-4000-8000-000000000000",
    slug="example-book",
    title="Example Book",
    author="Jane Doe",
    pages=(PAGE_WITH_A_SCAN,),
)
PAGE_OF_THE_SECOND_BOOK = make_read_page("4a000000-0000-4000-8000-000000000000", 9)
SECOND_BOOK = Version2Document(
    id="0d000000-0000-4000-8000-000000000000",
    slug="sample-almanac",
    title="Sample Almanac",
    author="John Roe",
    pages=(PAGE_OF_THE_SECOND_BOOK,),
)
TWO_BOOKS = (FIRST_BOOK, SECOND_BOOK)


@dataclass(frozen=True)
class LibraryStoppedBetweenTwoBooks:
    scans_once_stopped: list[AdoptedScan]
    scans_once_restarted: list[AdoptedScan]
    reading_ids_once_stopped: list[str | None]
    reading_ids_once_restarted: list[str | None]
    stored_paths_once_restarted: list[str]


@pytest.fixture(scope="module")
def library_stopped_between_two_books(tmp_path_factory: pytest.TempPathFactory) -> LibraryStoppedBetweenTwoBooks:
    directory = tmp_path_factory.mktemp("api")
    with preparing_settings(directory) as settings:
        build_version_2_library(settings, TWO_BOOKS)
    pages = [(document, page) for document in TWO_BOOKS for page in document.pages]
    reached = threading.Event()
    released = threading.Event()
    adopt_scan = FilesystemStore.adopt_scan
    close_the_reconciliation = StoreReconciliation.aclose

    def adopt_the_first_book_and_hold_the_second(
        self: FilesystemStore, document_id: str, page_id: str, extension: str, published_scan: PurePath
    ) -> StoredScan | None:
        if document_id == FIRST_BOOK.id:
            return adopt_scan(self, document_id, page_id, extension, published_scan)
        reached.set()
        released.wait()
        raise OSError(errno.EINTR, os.strerror(errno.EINTR))

    async def close_the_reconciliation_then_release(self: StoreReconciliation) -> None:
        try:
            await close_the_reconciliation(self)
        finally:
            released.set()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(FilesystemStore, "adopt_scan", adopt_the_first_book_and_hold_the_second)
        patch.setattr(StoreReconciliation, "aclose", close_the_reconciliation_then_release)
        try:
            with running_api(directory):
                wait_for(reached.is_set)
        finally:
            released.set()
    scans_once_stopped = [capture_scan(settings, document, page) for document, page in pages]
    reading_ids_once_stopped = [read_page_record(settings, page.id).reading_id for _, page in pages]
    with capturing_the_reconciliation_s_log() as records, running_api(directory):
        wait_for(lambda: select_summaries(records))
    return LibraryStoppedBetweenTwoBooks(
        scans_once_stopped=scans_once_stopped,
        scans_once_restarted=[capture_scan(settings, document, page) for document, page in pages],
        reading_ids_once_stopped=reading_ids_once_stopped,
        reading_ids_once_restarted=[read_page_record(settings, page.id).reading_id for _, page in pages],
        stored_paths_once_restarted=[
            path
            for path in list_paths_under(settings.library_dir / ".store")
            if not (settings.library_dir / ".store" / path).is_dir()
        ],
    )


BOOK_WHOSE_FOLDER_LINKS_INTO_THE_LIBRARY = Version2Document(
    id="0e000000-0000-4000-8000-000000000000",
    slug="sample-herbal",
    title="Sample Herbal",
    author="Jane Doe",
    pages=(make_read_page("5a000000-0000-4000-8000-000000000000", 10),),
)
BOOK_WHOSE_FOLDER_LINKS_OUT_OF_THE_LIBRARY = Version2Document(
    id="0f000000-0000-4000-8000-000000000000",
    slug="sample-bestiary",
    title="Sample Bestiary",
    author="John Roe",
    pages=(make_read_page("5b000000-0000-4000-8000-000000000000", 11),),
)
BOOK_WHOSE_FOLDER_OF_SCANS_IS_A_LINK = Version2Document(
    id="1a000000-0000-4000-8000-00000000000a",
    slug="sample-lexicon",
    title="Sample Lexicon",
    author="Jane Doe",
    pages=(make_read_page("5c000000-0000-4000-8000-000000000000", 12),),
)
BOOK_WHOSE_FOLDER_OF_MARKDOWN_IS_A_LINK = Version2Document(
    id="1a000000-0000-4000-8000-00000000000b",
    slug="sample-gazetteer",
    title="Sample Gazetteer",
    author="John Roe",
    pages=(make_read_page("5d000000-0000-4000-8000-000000000000", 13),),
)
BOOKS_WITH_NO_SCAN_TO_ADOPT = (
    BOOK_WHOSE_FOLDER_LINKS_INTO_THE_LIBRARY,
    BOOK_WHOSE_FOLDER_LINKS_OUT_OF_THE_LIBRARY,
    BOOK_WHOSE_FOLDER_OF_SCANS_IS_A_LINK,
)
BOOKS_WITH_NO_OCR_OUTPUT_TO_ADOPT = (
    BOOK_WHOSE_FOLDER_LINKS_INTO_THE_LIBRARY,
    BOOK_WHOSE_FOLDER_LINKS_OUT_OF_THE_LIBRARY,
    BOOK_WHOSE_FOLDER_OF_MARKDOWN_IS_A_LINK,
)
BOOKS_WITH_A_LINKED_FOLDER = (
    BOOK_WHOSE_FOLDER_LINKS_INTO_THE_LIBRARY,
    BOOK_WHOSE_FOLDER_LINKS_OUT_OF_THE_LIBRARY,
    BOOK_WHOSE_FOLDER_OF_SCANS_IS_A_LINK,
    BOOK_WHOSE_FOLDER_OF_MARKDOWN_IS_A_LINK,
)


def replace_with_a_link_to(folder: Path, moved_folder: Path) -> None:
    moved_folder.parent.mkdir(parents=True, exist_ok=True)
    os.rename(folder, moved_folder)
    folder.symlink_to(moved_folder, target_is_directory=True)


def describe_page_files_under(folder: Path) -> dict[str, tuple[str, int, bytes]]:
    return {
        path: describe_bystander(folder / path)
        for path in list_paths_under(folder)
        if (folder / path).is_file() and PurePath(path).name not in ASSEMBLED_FILE_NAMES
    }


@dataclass(frozen=True)
class BookWithALinkedFolder:
    linked_folder: str
    scan_record: ScanRecord | None
    stored_scan_names: list[str]
    reading_id: str | None
    stored_reading_names: list[str]
    page_files_where_the_link_leads_before: dict[str, tuple[str, int, bytes]]
    page_files_where_the_link_leads: dict[str, tuple[str, int, bytes]]


@dataclass(frozen=True)
class LibraryWithLinkedFolders:
    books: dict[str, BookWithALinkedFolder]
    warnings: list[str]


@pytest.fixture(scope="module")
def library_with_linked_folders(tmp_path_factory: pytest.TempPathFactory) -> LibraryWithLinkedFolders:
    directory = tmp_path_factory.mktemp("api")
    with preparing_settings(directory) as settings:
        build_version_2_library(settings, BOOKS_WITH_A_LINKED_FOLDER)
    library = settings.library_dir
    moved_folders = {
        BOOK_WHOSE_FOLDER_LINKS_INTO_THE_LIBRARY.id: (
            library / BOOK_WHOSE_FOLDER_LINKS_INTO_THE_LIBRARY.slug,
            library / "shelf" / "herbal",
        ),
        BOOK_WHOSE_FOLDER_LINKS_OUT_OF_THE_LIBRARY.id: (
            library / BOOK_WHOSE_FOLDER_LINKS_OUT_OF_THE_LIBRARY.slug,
            directory / "outside" / "bestiary",
        ),
        BOOK_WHOSE_FOLDER_OF_SCANS_IS_A_LINK.id: (
            library / BOOK_WHOSE_FOLDER_OF_SCANS_IS_A_LINK.slug / "scans",
            directory / "outside" / "scans-of-the-lexicon",
        ),
        BOOK_WHOSE_FOLDER_OF_MARKDOWN_IS_A_LINK.id: (
            library / BOOK_WHOSE_FOLDER_OF_MARKDOWN_IS_A_LINK.slug / "pages",
            directory / "outside" / "pages-of-the-gazetteer",
        ),
    }
    for linked_folder, moved_folder in moved_folders.values():
        replace_with_a_link_to(linked_folder, moved_folder)
    page_files_before = {
        book_id: describe_page_files_under(moved_folder) for book_id, (_, moved_folder) in moved_folders.items()
    }
    with capturing_the_reconciliation_s_log() as records, running_api(directory):
        wait_for(lambda: select_summaries(records))
    return LibraryWithLinkedFolders(
        books={
            book.id: BookWithALinkedFolder(
                linked_folder=str(moved_folders[book.id][0]),
                scan_record=read_page_record(settings, book.pages[0].id).scan_record,
                stored_scan_names=[
                    path.name for path in locate_stored_page(settings, book, book.pages[0]).glob("scan.*")
                ],
                reading_id=read_page_record(settings, book.pages[0].id).reading_id,
                stored_reading_names=[
                    path.name for path in locate_stored_page(settings, book, book.pages[0]).glob("readings/*")
                ],
                page_files_where_the_link_leads_before=page_files_before[book.id],
                page_files_where_the_link_leads=describe_page_files_under(moved_folders[book.id][1]),
            )
            for book in BOOKS_WITH_A_LINKED_FOLDER
        },
        warnings=select_messages(records, logging.WARNING),
    )


class TestALibraryThatTheApiWroteBeforeTheStore:
    class TestWhenTheFolderOfABookOrAFolderOfItsPagesFilesIsASymbolicLink:
        def test_should_record_no_scan_for_the_pages_of_a_book_whose_scans_a_link_leads_to(
            self, library_with_linked_folders: LibraryWithLinkedFolders
        ) -> None:
            records = [library_with_linked_folders.books[book.id].scan_record for book in BOOKS_WITH_NO_SCAN_TO_ADOPT]
            assert records == [None, None, None]

        def test_should_keep_no_scan_of_such_a_book_in_the_store_so_that_no_file_is_taken_in_through_a_link(
            self, library_with_linked_folders: LibraryWithLinkedFolders
        ) -> None:
            stored_scan_names = [
                library_with_linked_folders.books[book.id].stored_scan_names for book in BOOKS_WITH_NO_SCAN_TO_ADOPT
            ]
            assert stored_scan_names == [[], [], []]

        def test_should_record_no_reading_for_the_pages_of_a_book_whose_markdown_a_link_leads_to(
            self, library_with_linked_folders: LibraryWithLinkedFolders
        ) -> None:
            books = [library_with_linked_folders.books[book.id] for book in BOOKS_WITH_NO_OCR_OUTPUT_TO_ADOPT]
            assert [(book.reading_id, book.stored_reading_names) for book in books] == [(None, [])] * 3

        def test_should_adopt_from_the_other_folders_of_the_book_as_from_any_other(
            self, library_with_linked_folders: LibraryWithLinkedFolders
        ) -> None:
            book_without_its_scans = library_with_linked_folders.books[BOOK_WHOSE_FOLDER_OF_SCANS_IS_A_LINK.id]
            book_without_its_markdown = library_with_linked_folders.books[BOOK_WHOSE_FOLDER_OF_MARKDOWN_IS_A_LINK.id]
            assert (
                [book_without_its_scans.reading_id],
                compute_scan_record(BOOK_WHOSE_FOLDER_OF_MARKDOWN_IS_A_LINK.pages[0]),
            ) == (book_without_its_scans.stored_reading_names, book_without_its_markdown.scan_record)

        def test_should_leave_each_file_where_the_link_leads_writable_under_its_one_name_with_its_content(
            self, library_with_linked_folders: LibraryWithLinkedFolders
        ) -> None:
            books = library_with_linked_folders.books.values()
            modes_and_link_counts_before = [
                [file[:2] for file in book.page_files_where_the_link_leads_before.values()] for book in books
            ]
            assert (modes_and_link_counts_before, [book.page_files_where_the_link_leads for book in books]) == (
                [[(WRITABLE_MODE, 1)] * 4, [(WRITABLE_MODE, 1)] * 4, [(WRITABLE_MODE, 1)], [(WRITABLE_MODE, 1)]],
                [book.page_files_where_the_link_leads_before for book in books],
            )

        def test_should_log_the_linked_folder_with_the_id_of_its_book(
            self, library_with_linked_folders: LibraryWithLinkedFolders
        ) -> None:
            warnings = [
                warning.split(" is a symbolic link")[0]
                for warning in library_with_linked_folders.warnings
                if " is a symbolic link" in warning
            ]
            assert sorted(warnings) == sorted(
                f"document {book_id}: {book.linked_folder}"
                for book_id, book in library_with_linked_folders.books.items()
            )

    class TestWhenTheApiStartsOnIt:
        def test_should_record_the_hash_and_the_size_of_each_scan_that_is_a_regular_file(
            self, adopted_library: AdoptedLibrary
        ) -> None:
            records = {page.id: adopted_library.scans[page.id].record for page in ADOPTED_PAGES}
            assert (len(records), records) == (2, {page.id: compute_scan_record(page) for page in ADOPTED_PAGES})

        def test_should_keep_each_of_these_scans_in_the_store_as_the_file_that_its_document_holds(
            self, adopted_library: AdoptedLibrary
        ) -> None:
            scans = [adopted_library.scans[page.id] for page in ADOPTED_PAGES]
            assert [scan.stored_names for scan in scans] == [{"scan.jpg": scan.published_name} for scan in scans]

        def test_should_make_what_it_adopts_read_only_and_change_the_mode_of_no_other_file_of_the_book(
            self, adopted_library: AdoptedLibrary
        ) -> None:
            adopted_paths = {f"{BOOK.slug}/{page.scan_path}" for page in ADOPTED_PAGES} | {
                f"{BOOK.slug}/{path}" for page in BOOK.pages for path in page.files if path != page.scan_path
            }
            read_only_paths = {
                path for path, mode in adopted_library.modes_of_the_book.items() if mode == READ_ONLY_MODE
            }
            writable_paths = {path for path, mode in adopted_library.modes_of_the_book.items() if mode == WRITABLE_MODE}
            assert (read_only_paths, len(writable_paths)) == (
                adopted_paths,
                len(adopted_library.modes_of_the_book) - len(adopted_paths),
            )

        def test_should_leave_every_file_of_a_page_at_its_name_the_same_file_with_the_same_content(
            self, adopted_library: AdoptedLibrary
        ) -> None:
            names_before = {
                path: name
                for path, name in adopted_library.names_before.items()
                if PurePath(path).name not in ASSEMBLED_FILE_NAMES
            }
            names = {path: name for path, name in adopted_library.names.items() if path in names_before}
            assert (len(names_before) > len(DOCUMENTS), names) == (True, names_before)

        def test_should_leave_a_regular_file_wherever_the_library_held_one_so_that_the_previous_api_still_reads_it(
            self, adopted_library: AdoptedLibrary
        ) -> None:
            kinds_before = {path: name[0] for path, name in adopted_library.names_before.items()}
            kinds = {path: name[0] for path, name in adopted_library.names.items()}
            assert (len(kinds_before) > len(ASSEMBLED_FILE_NAMES), kinds) == (True, kinds_before)

        def test_should_write_in_the_journal_of_a_page_whose_reading_it_adopts_a_line_from_no_reading_to_that_one(
            self, adopted_library: AdoptedLibrary
        ) -> None:
            assert [
                (change.from_reading, change.to_reading.id, change.cause)
                for change in adopted_library.adopted_page_changes
            ] == [(None, adopted_library.adopted_page_reading_id, ReadingChangeCause.ADOPTION)]

        def test_should_keep_the_rows_of_before_in_the_copy_of_the_database(
            self, adopted_library: AdoptedLibrary
        ) -> None:
            assert (len(adopted_library.page_rows_before), adopted_library.page_rows_of_the_copy) == (
                8,
                adopted_library.page_rows_before,
            )

        class TestWhenTheScanOfAPageHasAnotherNameOutsideTheLibrary:
            def test_should_adopt_it_as_any_other_and_leave_its_other_name_on_the_same_file(
                self, adopted_library: AdoptedLibrary
            ) -> None:
                scan = adopted_library.scans[PAGE_WITH_A_SCAN_LINKED_ELSEWHERE.id]
                assert adopted_library.other_name_of_a_scan == scan.stored_names["scan.jpg"]

        class TestWhenTheNameOfAScanHoldsNoRegularFile:
            def test_should_record_no_scan_for_the_page(self, adopted_library: AdoptedLibrary) -> None:
                records = [adopted_library.scans[page.id].record for page in PAGES_LEFT_ALONE]
                assert records == [None, None, None, None]

            def test_should_keep_nothing_in_the_store_for_the_page(self, adopted_library: AdoptedLibrary) -> None:
                stored_names = [adopted_library.scans[page.id].stored_names for page in PAGES_LEFT_ALONE]
                assert stored_names == [{}, {}, {}, {}]

            def test_should_leave_what_a_symbolic_link_leads_to_with_its_mode_and_no_other_name(
                self, adopted_library: AdoptedLibrary
            ) -> None:
                assert (adopted_library.bystanders_before, adopted_library.bystanders) == (
                    [(WRITABLE_MODE, 1, NOTES_OF_THE_READER)] * 2,
                    adopted_library.bystanders_before,
                )

            def test_should_log_the_page(self, adopted_library: AdoptedLibrary) -> None:
                warnings = [warning for warning in adopted_library.warnings if "no scan is adopted" in warning]
                assert sorted(warning.split(":")[0] for warning in warnings) == [
                    f"page {page.key} of {BOOK.slug}" for page in PAGES_LEFT_ALONE
                ]

        class TestWhenTheScansOfABookCannotBeLinkedIntoTheStore:
            def test_should_log_the_book_with_its_id_and_leave_it_to_the_next_start(
                self, adopted_library: AdoptedLibrary
            ) -> None:
                scan = adopted_library.scans[PAGE_OF_THE_BOOK_THAT_CANNOT_BE_LINKED.id]
                assert (adopted_library.errors[0], scan.record, scan.stored_names) == (
                    f"document {BOOK_THAT_CANNOT_BE_LINKED.id}: cannot reconcile its folder with the store",
                    None,
                    {},
                )

            class TestWhenTheApiStartsAgain:
                def test_should_adopt_the_scans_of_the_book_then(self, adopted_library: AdoptedLibrary) -> None:
                    page = PAGE_OF_THE_BOOK_THAT_CANNOT_BE_LINKED
                    scan = adopted_library.scans_once_restarted[page.id]
                    assert (scan.record, scan.stored_names, scan.mode) == (
                        compute_scan_record(page),
                        {"scan.jpg": scan.published_name},
                        READ_ONLY_MODE,
                    )

        class TestWhenTheApiStopsOnceTheScansOfABookAreInTheStoreAndBeforeItsRows:
            def test_should_leave_the_book_without_a_record_of_its_scans(self, adopted_library: AdoptedLibrary) -> None:
                scan = adopted_library.scans[PAGE_OF_THE_BOOK_STOPPED_BEFORE_ITS_ROWS.id]
                assert (adopted_library.errors[1:], scan.record, scan.stored_names) == (
                    [f"document {BOOK_STOPPED_BEFORE_ITS_ROWS.id}: cannot reconcile its folder with the store"],
                    None,
                    {"scan.jpg": scan.published_name},
                )

            class TestWhenTheApiStartsAgain:
                def test_should_record_the_scans_that_the_store_already_holds_and_make_no_other_file(
                    self, adopted_library: AdoptedLibrary
                ) -> None:
                    page = PAGE_OF_THE_BOOK_STOPPED_BEFORE_ITS_ROWS
                    scan = adopted_library.scans_once_restarted[page.id]
                    assert (scan.record, scan.stored_names) == (
                        compute_scan_record(page),
                        adopted_library.scans[page.id].stored_names,
                    )

        class TestWhenTheApiStartsAgain:
            def test_should_leave_the_scans_adopted_before_as_they_are(self, adopted_library: AdoptedLibrary) -> None:
                scans = {page.id: adopted_library.scans_once_restarted[page.id] for page in ADOPTED_PAGES}
                assert (len(scans), scans) == (2, {page.id: adopted_library.scans[page.id] for page in ADOPTED_PAGES})

            def test_should_reconcile_every_book_without_an_error(self, adopted_library: AdoptedLibrary) -> None:
                summaries = [summary.split(": ", 1)[1] for summary in adopted_library.summaries_once_restarted]
                assert (summaries, adopted_library.errors_once_restarted) == (
                    [SUMMARY_ONCE_EVERY_BOOK_IS_ADOPTED],
                    [],
                )

    class TestWhenTheApiStopsBetweenTwoBooks:
        def test_should_have_recorded_the_scans_of_the_first_book_and_none_of_the_second(
            self, library_stopped_between_two_books: LibraryStoppedBetweenTwoBooks
        ) -> None:
            records = [scan.record for scan in library_stopped_between_two_books.scans_once_stopped]
            assert records == [compute_scan_record(PAGE_WITH_A_SCAN), None]

        class TestWhenTheApiStartsAgain:
            def test_should_record_the_scan_of_every_page_once(
                self, library_stopped_between_two_books: LibraryStoppedBetweenTwoBooks
            ) -> None:
                records = [scan.record for scan in library_stopped_between_two_books.scans_once_restarted]
                assert records == [
                    compute_scan_record(PAGE_WITH_A_SCAN),
                    compute_scan_record(PAGE_OF_THE_SECOND_BOOK),
                ]

            def test_should_keep_one_scan_and_one_reading_for_each_page_in_the_store_and_nothing_else(
                self, library_stopped_between_two_books: LibraryStoppedBetweenTwoBooks
            ) -> None:
                pages = [(document, page) for document in TWO_BOOKS for page in document.pages]
                reading_ids = library_stopped_between_two_books.reading_ids_once_restarted
                assert library_stopped_between_two_books.stored_paths_once_restarted == sorted(
                    f"{document.id}/{page.id}/{stored_path}"
                    for (document, page), reading_id in zip(pages, reading_ids, strict=True)
                    for stored_path in (
                        "scan.jpg",
                        *(f"readings/{reading_id}/{path}" for path in page.files if path != page.scan_path),
                    )
                )

            def test_should_keep_the_reading_of_the_first_book_as_recorded_before_the_stop(
                self, library_stopped_between_two_books: LibraryStoppedBetweenTwoBooks
            ) -> None:
                reading_ids_once_stopped = library_stopped_between_two_books.reading_ids_once_stopped
                assert (
                    reading_ids_once_stopped[0] is not None,
                    reading_ids_once_stopped[1],
                    library_stopped_between_two_books.reading_ids_once_restarted[0],
                ) == (True, None, reading_ids_once_stopped[0])

            def test_should_keep_the_scan_of_the_first_book_as_the_file_adopted_before_the_stop(
                self, library_stopped_between_two_books: LibraryStoppedBetweenTwoBooks
            ) -> None:
                assert (
                    library_stopped_between_two_books.scans_once_restarted[0]
                    == library_stopped_between_two_books.scans_once_stopped[0]
                )
