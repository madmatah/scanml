"""The rebuild of a lost database from each book's book.json at the start (application/catalog_rebuild.py), on a real
SQLite catalog and book.json files in a library under a temporary directory."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from sample_books import (
    ADOPTED_READING_ID,
    DOCUMENT_ID,
    FAILED_PAGE_ID,
    LATER_READING_ID,
    READ_PAGE_ID,
    VERSION_1_BOOK,
    relabel_book,
)
from scanmylib.adapters.filesystem.book_files import FilesystemBookFiles
from scanmylib.adapters.filesystem.store import FilesystemStore
from scanmylib.adapters.sqlite.catalog import SqliteCatalog
from scanmylib.adapters.sqlite.database import Database
from scanmylib.application.book_files import BookFileTooNew
from scanmylib.application.catalog_rebuild import CatalogRebuild
from scanmylib.domain.book_state import BookState

REBUILD_LOGGER = "scanmylib.application.catalog_rebuild"
SECOND_DOCUMENT_ID = "0b000000-0000-4000-8000-000000000000"
SECOND_BOOK = relabel_book(
    VERSION_1_BOOK,
    {
        DOCUMENT_ID: SECOND_DOCUMENT_ID,
        READ_PAGE_ID: "1c000000-0000-4000-8000-000000000000",
        FAILED_PAGE_ID: "1d000000-0000-4000-8000-000000000000",
        ADOPTED_READING_ID: "4c000000-0000-4000-8000-000000000000",
        LATER_READING_ID: "4d000000-0000-4000-8000-000000000000",
    },
    "sample-atlas",
)
REFUSED_FOLDER_ID = "0c000000-0000-4000-8000-000000000000"
FOLDER_WITHOUT_BOOK_ID = "0d000000-0000-4000-8000-000000000000"
LINKED_BOOK = relabel_book(
    VERSION_1_BOOK,
    {
        DOCUMENT_ID: "0e000000-0000-4000-8000-000000000000",
        READ_PAGE_ID: "1e000000-0000-4000-8000-000000000000",
        FAILED_PAGE_ID: "1f000000-0000-4000-8000-000000000000",
        ADOPTED_READING_ID: "4e000000-0000-4000-8000-000000000000",
        LATER_READING_ID: "4f000000-0000-4000-8000-000000000000",
    },
    "sample-gazetteer",
)
FOLDER_NAMED_BY_NO_ID = "kept-by-someone"
FOLDERS_LEFT_OUT = (REFUSED_FOLDER_ID, FOLDER_WITHOUT_BOOK_ID, LINKED_BOOK.document.id, FOLDER_NAMED_BY_NO_ID)
NEWER_FORMAT_VERSION = 2
A_DURATION = re.compile(r"in [0-9]+\.[0-9] s:")


def open_catalog(directory: Path) -> contextlib.closing[Database]:
    return contextlib.closing(Database(directory / "state" / "scanmylib.db"))


def prepare_book_files(directory: Path) -> tuple[FilesystemBookFiles, Path]:
    store = FilesystemStore(directory / "library")
    store.prepare()
    return FilesystemBookFiles(store), store.root


def rebuild(catalog: SqliteCatalog, book_files: FilesystemBookFiles) -> None:
    asyncio.run(CatalogRebuild(catalog, book_files).run())


def describe_books(catalog: SqliteCatalog) -> dict[str, BookState]:
    """Each book with its pages by id, since their order is the layout's, which the start computes after the rebuild."""
    books = {}
    for document_id in sorted(catalog.list_document_ids()):
        book = catalog.describe_book(document_id)
        if book is not None:
            books[document_id] = order_pages_by_id(book)
    return books


def order_pages_by_id(book: BookState) -> BookState:
    return replace(book, pages=tuple(sorted(book.pages, key=lambda page: page.id)))


def read_rebuild_s_log(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    return [
        (record.levelno, A_DURATION.sub("in … s:", record.getMessage()))
        for record in caplog.records
        if record.name == REBUILD_LOGGER
    ]


def describe_entry(path: Path) -> tuple[str, bytes]:
    if path.is_symlink():
        return "link", os.fsencode(os.readlink(path))
    if path.is_dir():
        return "folder", b""
    return "file", path.read_bytes()


def describe_folders(store_root: Path, names: Sequence[str]) -> dict[str, tuple[str, bytes]]:
    return {
        path.relative_to(store_root).as_posix(): describe_entry(path)
        for name in names
        for path in (store_root / name, *(store_root / name).rglob("*"))
    }


def link_the_book_file_from_outside(store_root: Path, document_id: str, outside: Path) -> None:
    book_file = store_root / document_id / "book.json"
    book_file.rename(outside)
    book_file.symlink_to(outside)


@dataclass(frozen=True)
class Rebuild:
    books: dict[str, BookState]
    log: list[tuple[int, str]]
    store_root: Path


@dataclass(frozen=True)
class RebuildBesideFoldersLeftOut(Rebuild):
    folders_left_out_before: dict[str, tuple[str, bytes]]
    folders_left_out_after: dict[str, tuple[str, bytes]]


class TestTheCatalogRebuild:
    class TestTheRunMethod:
        class TestWhenTheStoreHoldsBooksBesideFoldersThatItCannotTake:
            @pytest.fixture
            def outcome(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> RebuildBesideFoldersLeftOut:
                caplog.set_level(logging.INFO, logger=REBUILD_LOGGER)
                book_files, store_root = prepare_book_files(tmp_path)
                book_files.write_book(VERSION_1_BOOK)
                book_files.write_book(SECOND_BOOK)
                (store_root / REFUSED_FOLDER_ID).mkdir()
                (store_root / REFUSED_FOLDER_ID / "book.json").write_bytes(b"A note, not a book.")
                (store_root / FOLDER_WITHOUT_BOOK_ID).mkdir()
                book_files.write_book(LINKED_BOOK)
                link_the_book_file_from_outside(store_root, LINKED_BOOK.document.id, tmp_path / "book-elsewhere.json")
                (store_root / FOLDER_NAMED_BY_NO_ID).mkdir()
                folders_left_out_before = describe_folders(store_root, FOLDERS_LEFT_OUT)
                with open_catalog(tmp_path) as database:
                    catalog = SqliteCatalog(database)
                    rebuild(catalog, book_files)
                    return RebuildBesideFoldersLeftOut(
                        describe_books(catalog),
                        read_rebuild_s_log(caplog),
                        store_root,
                        folders_left_out_before,
                        describe_folders(store_root, FOLDERS_LEFT_OUT),
                    )

            def test_should_restore_each_book_that_it_takes_as_its_book_json_says(self, outcome: Rebuild) -> None:
                assert outcome.books == {
                    DOCUMENT_ID: order_pages_by_id(VERSION_1_BOOK),
                    SECOND_DOCUMENT_ID: order_pages_by_id(SECOND_BOOK),
                }

            def test_should_leave_each_folder_that_it_leaves_out_and_what_it_holds_as_they_were(
                self, outcome: RebuildBesideFoldersLeftOut
            ) -> None:
                assert outcome.folders_left_out_after == outcome.folders_left_out_before

            def test_should_log_each_folder_that_it_leaves_out_with_its_reason(self, outcome: Rebuild) -> None:
                assert [message for level, message in outcome.log if level == logging.WARNING] == [
                    f"store folder {REFUSED_FOLDER_ID}: left out of the rebuilt database, since"
                    f" {outcome.store_root / REFUSED_FOLDER_ID / 'book.json'}: not standard JSON in UTF-8:"
                    " Expecting value: line 1 column 1 (char 0)",
                    f"store folder {FOLDER_WITHOUT_BOOK_ID}: left out of the rebuilt database,"
                    " as it holds no book.json",
                    f"store folder {LINKED_BOOK.document.id}: left out of the rebuilt database, since"
                    f" {outcome.store_root / LINKED_BOOK.document.id / 'book.json'}: a symbolic link,"
                    " which a rebuild never follows",
                    f"store folder {FOLDER_NAMED_BY_NO_ID}: left out of the rebuilt database, since"
                    f" {outcome.store_root / FOLDER_NAMED_BY_NO_ID}: not the id of a document:"
                    f" '{FOLDER_NAMED_BY_NO_ID}'",
                ]

            def test_should_sum_it_up_in_one_line_that_counts_the_folders_refused_and_those_without_a_book_json(
                self, outcome: Rebuild
            ) -> None:
                assert [message for level, message in outcome.log if level == logging.INFO] == [
                    "database rebuilt from the store in … s: 2 document(s), 4 page(s), 4 reading(s),"
                    " 3 folder(s) refused, 1 folder(s) without a book.json"
                ]

        class TestWhenTwoBooksOfTheStoreHoldOneSlug:
            @pytest.fixture
            def outcome(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> Rebuild:
                caplog.set_level(logging.INFO, logger=REBUILD_LOGGER)
                book_files, store_root = prepare_book_files(tmp_path)
                book_files.write_book(VERSION_1_BOOK)
                book_files.write_book(
                    replace(SECOND_BOOK, document=replace(SECOND_BOOK.document, slug=VERSION_1_BOOK.document.slug))
                )
                with open_catalog(tmp_path) as database:
                    catalog = SqliteCatalog(database)
                    rebuild(catalog, book_files)
                    return Rebuild(describe_books(catalog), read_rebuild_s_log(caplog), store_root)

            def test_should_restore_the_book_of_the_first_folder_alone(self, outcome: Rebuild) -> None:
                assert outcome.books == {DOCUMENT_ID: order_pages_by_id(VERSION_1_BOOK)}

            def test_should_log_the_book_it_leaves_out_and_count_its_folder_as_refused(self, outcome: Rebuild) -> None:
                assert outcome.log == [
                    (
                        logging.WARNING,
                        f"store folder {SECOND_DOCUMENT_ID}: left out of the rebuilt database, since its slug"
                        f" {VERSION_1_BOOK.document.slug} is the one of the book of the store folder {DOCUMENT_ID}",
                    ),
                    (
                        logging.INFO,
                        "database rebuilt from the store in … s: 1 document(s), 2 page(s), 2 reading(s),"
                        " 1 folder(s) refused, 0 folder(s) without a book.json",
                    ),
                ]

        class TestWhenTheDatabaseHoldsADocument:
            @pytest.fixture
            def outcome(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> Rebuild:
                caplog.set_level(logging.INFO, logger=REBUILD_LOGGER)
                book_files, store_root = prepare_book_files(tmp_path)
                book_files.write_book(SECOND_BOOK)
                with open_catalog(tmp_path) as database:
                    catalog = SqliteCatalog(database)
                    catalog.restore_book(VERSION_1_BOOK)
                    rebuild(catalog, book_files)
                    return Rebuild(describe_books(catalog), read_rebuild_s_log(caplog), store_root)

            def test_should_restore_nothing_so_that_the_database_stays_the_system_of_record(
                self, outcome: Rebuild
            ) -> None:
                assert outcome.books == {DOCUMENT_ID: order_pages_by_id(VERSION_1_BOOK)}

            def test_should_log_nothing(self, outcome: Rebuild) -> None:
                assert outcome.log == []

        class TestWhenABookIsOfANewerVersion:
            @pytest.fixture
            def rebuild_of_a_store_with_a_newer_book(self, tmp_path: Path) -> Callable[[], None]:
                book_files, store_root = prepare_book_files(tmp_path)
                book_files.write_book(VERSION_1_BOOK)
                book_files.write_book(SECOND_BOOK)
                newer_book_file = store_root / SECOND_DOCUMENT_ID / "book.json"
                newer_book_file.write_bytes(
                    newer_book_file.read_bytes().replace(
                        b'"version": 1,', f'"version": {NEWER_FORMAT_VERSION},'.encode()
                    )
                )

                def rebuild_on_its_own_catalog() -> None:
                    with open_catalog(tmp_path) as database:
                        rebuild(SqliteCatalog(database), book_files)

                return rebuild_on_its_own_catalog

            @pytest.fixture
            def books_once_refused(
                self, tmp_path: Path, rebuild_of_a_store_with_a_newer_book: Callable[[], None]
            ) -> dict[str, BookState]:
                with contextlib.suppress(BookFileTooNew):
                    rebuild_of_a_store_with_a_newer_book()
                with open_catalog(tmp_path) as database:
                    return describe_books(SqliteCatalog(database))

            def test_should_stop_naming_the_newer_file_and_the_release_to_run(
                self, rebuild_of_a_store_with_a_newer_book: Callable[[], None]
            ) -> None:
                with pytest.raises(BookFileTooNew, match=f"{SECOND_DOCUMENT_ID}/book.json: a book.json of version 2"):
                    rebuild_of_a_store_with_a_newer_book()

            def test_should_restore_no_book_so_that_the_next_start_rebuilds_them_all(
                self, books_once_refused: dict[str, BookState]
            ) -> None:
                assert books_once_refused == {}

        class TestWhenTheOnlyFolderOfTheStoreHoldsNoBookJson:
            @pytest.fixture
            def outcome(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> Rebuild:
                caplog.set_level(logging.INFO, logger=REBUILD_LOGGER)
                book_files, store_root = prepare_book_files(tmp_path)
                (store_root / FOLDER_WITHOUT_BOOK_ID).mkdir()
                with open_catalog(tmp_path) as database:
                    catalog = SqliteCatalog(database)
                    rebuild(catalog, book_files)
                    return Rebuild(describe_books(catalog), read_rebuild_s_log(caplog), store_root)

            def test_should_sum_it_up_as_a_warning_so_that_a_library_from_before_book_json_says_why_it_is_empty(
                self, outcome: Rebuild
            ) -> None:
                assert outcome.log[-1:] == [
                    (
                        logging.WARNING,
                        "database rebuilt from the store in … s: 0 document(s), 0 page(s), 0 reading(s),"
                        " 0 folder(s) refused, 1 folder(s) without a book.json",
                    )
                ]

        class TestWhenTheStoreHoldsNoFolder:
            @pytest.fixture
            def outcome(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> Rebuild:
                caplog.set_level(logging.INFO, logger=REBUILD_LOGGER)
                book_files, store_root = prepare_book_files(tmp_path)
                with open_catalog(tmp_path) as database:
                    catalog = SqliteCatalog(database)
                    rebuild(catalog, book_files)
                    return Rebuild(describe_books(catalog), read_rebuild_s_log(caplog), store_root)

            def test_should_log_nothing_so_that_a_new_library_starts_quietly(self, outcome: Rebuild) -> None:
                assert outcome.log == []
