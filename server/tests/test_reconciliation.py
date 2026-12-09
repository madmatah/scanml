"""The reconciliation of the store (application/reconciliation.py) and what runs once it has ended, on the real
adapters: a library and a database in a temporary directory."""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scanmylib.adapters.filesystem.book_files import FilesystemBookFiles
from scanmylib.adapters.filesystem.library_files import FilesystemLibrary
from scanmylib.adapters.filesystem.store import FilesystemStore
from scanmylib.adapters.filesystem.thumbnails import FilesystemThumbnails
from scanmylib.adapters.pillow_images import PillowImages
from scanmylib.adapters.sqlite.catalog import SqliteCatalog
from scanmylib.adapters.sqlite.database import Database
from scanmylib.application.library import LibraryService
from scanmylib.application.publisher import Publisher
from scanmylib.application.reconciliation import StoreReconciliation
from support import RECONCILIATION_LOGGER, FixedClock, make_settings, preparing_settings
from version_2_library import Version2Document, build_version_2_library, make_read_page

MOMENT = datetime(2026, 10, 12, 20, 15, 30, tzinfo=timezone(timedelta(hours=2)))
READING_OF_THE_PAGES = "the pages are read"
BOOK_FILE_WARNING = "document example-book: cannot write its book.json once its adoptions are recorded"
ADOPTED_BOOK = Version2Document(
    id="0a000000-0000-4000-8000-000000000000",
    slug="example-book",
    title="Example Book",
    author="Jane Doe",
    pages=(make_read_page("1a000000-0000-4000-8000-000000000000", 1),),
)


@contextmanager
def preparing_reconciliation(directory: Path) -> Iterator[StoreReconciliation]:
    settings = make_settings(directory, directory)
    clock = FixedClock(MOMENT)
    files = FilesystemLibrary(settings.library_dir, clock)
    store = FilesystemStore(settings.library_dir)
    store.prepare()
    book_files = FilesystemBookFiles(store)
    with closing(Database(settings.db_path)) as database:
        catalog = SqliteCatalog(database)
        library = LibraryService(
            catalog,
            files,
            store,
            book_files,
            FilesystemThumbnails(settings.thumbs_dir),
            Publisher(files, store, clock),
            clock,
            PillowImages(),
            assembly_delay_seconds=0.05,
        )
        yield StoreReconciliation(catalog, files, store, book_files, library, clock)


def refuse_to_list_the_store(self: FilesystemStore) -> list[str]:
    raise OSError(errno.EIO, os.strerror(errno.EIO))


@dataclass(frozen=True)
class EndedReconciliation:
    runs: list[str]
    errors: list[str]
    summary_count: int


@dataclass(frozen=True)
class LoggedReconciliation:
    warnings: list[str]
    summaries: list[str]


@dataclass(frozen=True)
class HeldReconciliation:
    runs_while_held: list[str]
    runs_once_ended: list[str]


class TestTheStoreReconciliation:
    class TestTheStartMethod:
        class TestWhenTheReconciliationIsStillRunning:
            @pytest.fixture
            def held_reconciliation(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HeldReconciliation:
                reached = threading.Event()
                released = threading.Event()

                def hold_the_listing_of_the_store(self: FilesystemStore) -> list[str]:
                    reached.set()
                    released.wait()
                    return []

                async def start_and_release(reconciliation: StoreReconciliation) -> HeldReconciliation:
                    runs: list[str] = []
                    ended = asyncio.Event()

                    def read_the_pages() -> None:
                        runs.append(READING_OF_THE_PAGES)
                        ended.set()

                    reconciliation.start(read_the_pages)
                    try:
                        await asyncio.to_thread(reached.wait)
                        runs_while_held = list(runs)
                    finally:
                        released.set()
                    await ended.wait()
                    return HeldReconciliation(runs_while_held, runs_once_ended=list(runs))

                monkeypatch.setattr(FilesystemStore, "list_document_folders", hold_the_listing_of_the_store)
                with preparing_reconciliation(tmp_path) as reconciliation:
                    return asyncio.run(start_and_release(reconciliation))

            def test_should_not_run_yet_what_it_was_given_so_that_no_page_is_read_meanwhile(
                self, held_reconciliation: HeldReconciliation
            ) -> None:
                assert held_reconciliation.runs_while_held == []

            class TestWhenItHasEnded:
                def test_should_run_it_once(self, held_reconciliation: HeldReconciliation) -> None:
                    assert held_reconciliation.runs_once_ended == [READING_OF_THE_PAGES]

        class TestWhenTheStoreCannotBeListed:
            @pytest.fixture
            def ended_reconciliation(
                self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
            ) -> EndedReconciliation:
                async def start_and_wait(reconciliation: StoreReconciliation) -> list[str]:
                    runs: list[str] = []
                    ended = asyncio.Event()

                    def read_the_pages() -> None:
                        runs.append(READING_OF_THE_PAGES)
                        ended.set()

                    reconciliation.start(read_the_pages)
                    await ended.wait()
                    return runs

                monkeypatch.setattr(FilesystemStore, "list_document_folders", refuse_to_list_the_store)
                caplog.set_level(logging.INFO, logger=RECONCILIATION_LOGGER)
                with preparing_reconciliation(tmp_path) as reconciliation:
                    runs = asyncio.run(start_and_wait(reconciliation))
                messages = [(record.levelno, record.getMessage()) for record in caplog.records]
                return EndedReconciliation(
                    runs=runs,
                    errors=[message for level, message in messages if level == logging.ERROR],
                    summary_count=sum(message.startswith("store reconciled in ") for _, message in messages),
                )

            def test_should_run_what_it_was_given_all_the_same_so_that_pages_are_read_rather_than_never(
                self, ended_reconciliation: EndedReconciliation
            ) -> None:
                assert ended_reconciliation.runs == [READING_OF_THE_PAGES]

            def test_should_log_the_failure_as_an_error(self, ended_reconciliation: EndedReconciliation) -> None:
                assert ended_reconciliation.errors == ["the reconciliation of the store stopped before its end"]

            def test_should_still_end_with_its_summary_line(self, ended_reconciliation: EndedReconciliation) -> None:
                assert ended_reconciliation.summary_count == 1

    class TestTheRunMethod:
        class TestWhenTheBookJsonOfADocumentWhoseFilesItAdoptsCannotBeWritten:
            @pytest.fixture
            def logged_reconciliation(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> LoggedReconciliation:
                with preparing_settings(tmp_path) as settings:
                    build_version_2_library(settings, [ADOPTED_BOOK])
                (settings.library_dir / ".store" / ADOPTED_BOOK.id / "book.json").mkdir(parents=True)
                caplog.set_level(logging.INFO, logger=RECONCILIATION_LOGGER)
                with preparing_reconciliation(tmp_path) as reconciliation:
                    asyncio.run(reconciliation.run())
                messages = [(record.levelno, record.getMessage()) for record in caplog.records]
                return LoggedReconciliation(
                    warnings=[message for level, message in messages if level == logging.WARNING],
                    summaries=[message for _, message in messages if message.startswith("store reconciled in ")],
                )

            def test_should_log_it_with_the_document_and_the_error(
                self, logged_reconciliation: LoggedReconciliation
            ) -> None:
                assert [
                    (warning.startswith(BOOK_FILE_WARNING), warning.endswith(f"/.store/{ADOPTED_BOOK.id}/book.json'"))
                    for warning in logged_reconciliation.warnings
                    if warning.startswith(f"document {ADOPTED_BOOK.slug}: ")
                ] == [(True, True)]

            def test_should_count_the_document_reconciled_with_its_adoptions_which_are_committed(
                self, logged_reconciliation: LoggedReconciliation
            ) -> None:
                assert [
                    summary.partition(": ")[2].partition(", 0 page(s)")[0]
                    for summary in logged_reconciliation.summaries
                ] == ["1 document(s) reconciled, 0 failed, 1 scan(s) and 1 reading(s) adopted"]

    class TestTheAcloseMethod:
        class TestWhenTheReconciliationIsStillRunning:
            @pytest.fixture
            def runs(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
                reached = threading.Event()
                released = threading.Event()

                def hold_the_listing_of_the_store(self: FilesystemStore) -> list[str]:
                    reached.set()
                    released.wait()
                    return []

                async def start_and_close(reconciliation: StoreReconciliation) -> list[str]:
                    runs: list[str] = []
                    reconciliation.start(lambda: runs.append(READING_OF_THE_PAGES))
                    try:
                        await asyncio.to_thread(reached.wait)
                        await reconciliation.aclose()
                    finally:
                        released.set()
                    return runs

                monkeypatch.setattr(FilesystemStore, "list_document_folders", hold_the_listing_of_the_store)
                with preparing_reconciliation(tmp_path) as reconciliation:
                    return asyncio.run(start_and_close(reconciliation))

            def test_should_end_it_without_running_what_it_was_given_since_the_api_is_stopping(
                self, runs: list[str]
            ) -> None:
                assert runs == []
