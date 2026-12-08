"""The reconciliation of the store (application/reconciliation.py) and what runs once it has ended, on the real
adapters: a library and a database in a temporary directory."""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import threading
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scanmylib.adapters.filesystem.library_files import FilesystemLibrary
from scanmylib.adapters.filesystem.store import FilesystemStore
from scanmylib.adapters.filesystem.thumbnails import FilesystemThumbnails
from scanmylib.adapters.pillow_images import PillowImages
from scanmylib.adapters.sqlite.catalog import SqliteCatalog
from scanmylib.adapters.sqlite.database import Database
from scanmylib.application.library import LibraryService
from scanmylib.application.library_files import Republication
from scanmylib.application.publisher import Publisher
from scanmylib.application.reconciliation import StoreReconciliation
from scanmylib.domain.records import DocumentChanges, PageUpload
from support import RECONCILIATION_LOGGER, FixedClock, page_image

MOMENT = datetime(2026, 10, 12, 20, 15, 30, tzinfo=timezone(timedelta(hours=2)))
READING_OF_THE_PAGES = "the pages are read"
DOCUMENT_ID = "0b000000-0000-4000-8000-000000000000"
PAGE_ID = "1b000000-0000-4000-8000-000000000000"


@contextmanager
def preparing_reconciliation(directory: Path) -> Iterator[StoreReconciliation]:
    with preparing_library_and_reconciliation(directory) as (_, reconciliation):
        yield reconciliation


@contextmanager
def preparing_library_and_reconciliation(directory: Path) -> Iterator[tuple[LibraryService, StoreReconciliation]]:
    clock = FixedClock(MOMENT)
    files = FilesystemLibrary(directory / "library", clock)
    store = FilesystemStore(directory / "library")
    store.prepare()
    with closing(Database(directory / "scanmylib.db")) as database:
        catalog = SqliteCatalog(database)
        library = LibraryService(
            catalog,
            files,
            store,
            FilesystemThumbnails(directory / "thumbnails"),
            Publisher(files, store, clock),
            clock,
            PillowImages(),
            assembly_delay_seconds=0.05,
        )
        yield library, StoreReconciliation(catalog, files, store, library, clock)


def leave_the_folder_as_it_is(scan: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pass


def remove_the_name_of_the_scan(scan: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scan.unlink()


def refuse_to_publish_the_scan_again(scan: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(self: FilesystemLibrary, *arguments: object, **options: object) -> Republication:
        raise OSError(errno.EIO, os.strerror(errno.EIO))

    monkeypatch.setattr(FilesystemLibrary, "republish_scan", refuse)


def reconcile_a_document_of_one_page(
    directory: Path, monkeypatch: pytest.MonkeyPatch, change_the_folder: Callable[[Path, pytest.MonkeyPatch], None]
) -> list[str]:
    """The ids of the documents whose assembly the reconciliation asked for."""
    document_ids_to_assemble: list[str] = []

    def record_the_document(self: LibraryService, document_id: str) -> None:
        document_ids_to_assemble.append(document_id)

    async def receive_a_page_then_reconcile(library: LibraryService, reconciliation: StoreReconciliation) -> None:
        document, _ = await library.put_document(DOCUMENT_ID, DocumentChanges(title="Example Book"))
        page, _ = await library.add_page(DOCUMENT_ID, PageUpload(PAGE_ID, page_image(1)))
        change_the_folder(Path(library.scan_path(page, document)), monkeypatch)
        monkeypatch.setattr(LibraryService, "schedule_assembly", record_the_document)
        await reconciliation.run()

    with preparing_library_and_reconciliation(directory) as (library, reconciliation):
        asyncio.run(receive_a_page_then_reconcile(library, reconciliation))
    return document_ids_to_assemble


def refuse_to_list_the_store(self: FilesystemStore) -> list[str]:
    raise OSError(errno.EIO, os.strerror(errno.EIO))


@dataclass(frozen=True)
class EndedReconciliation:
    runs: list[str]
    errors: list[str]
    summary_count: int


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
        class TestWhenTheFolderOfADocumentAlreadyShowsWhatTheStoreKeeps:
            @pytest.fixture
            def document_ids_to_assemble(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
                return reconcile_a_document_of_one_page(tmp_path, monkeypatch, leave_the_folder_as_it_is)

            def test_should_ask_for_no_assembly_since_the_start_already_assembles_what_did_not_change(
                self, document_ids_to_assemble: list[str]
            ) -> None:
                assert document_ids_to_assemble == []

        class TestWhenANameOfADocumentIsMadeAgain:
            @pytest.fixture
            def document_ids_to_assemble(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
                return reconcile_a_document_of_one_page(tmp_path, monkeypatch, remove_the_name_of_the_scan)

            def test_should_ask_for_the_assembly_of_the_document_whose_files_are_back(
                self, document_ids_to_assemble: list[str]
            ) -> None:
                assert document_ids_to_assemble == [DOCUMENT_ID]

        class TestWhenTheReconciliationOfADocumentFails:
            @pytest.fixture
            def document_ids_to_assemble(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
                return reconcile_a_document_of_one_page(tmp_path, monkeypatch, refuse_to_publish_the_scan_again)

            def test_should_ask_for_the_assembly_of_the_document_since_some_of_its_names_may_be_made_again(
                self, document_ids_to_assemble: list[str]
            ) -> None:
                assert document_ids_to_assemble == [DOCUMENT_ID]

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
