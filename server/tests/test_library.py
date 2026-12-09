"""The library service (application/library.py) on the real adapters: a library and a database in a temporary
directory, and the readings that the OCR loop would bring given by hand, so that a completion is canceled, and its
document assembled, at known moments."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from itertools import chain, repeat
from pathlib import Path, PurePath

import pytest

from scanmylib.adapters.filesystem.book_files import FilesystemBookFiles
from scanmylib.adapters.filesystem.library_files import FilesystemLibrary
from scanmylib.adapters.filesystem.store import FilesystemStore
from scanmylib.adapters.filesystem.thumbnails import FilesystemThumbnails
from scanmylib.adapters.pillow_images import PillowImages
from scanmylib.adapters.sqlite.catalog import SqliteCatalog
from scanmylib.adapters.sqlite.database import Database
from scanmylib.application.library import LibraryService
from scanmylib.application.ocr_engine import OutputImage, PageOcrOutput
from scanmylib.application.publisher import Publisher
from scanmylib.domain.readings import EngineIdentity
from scanmylib.domain.records import (
    DocumentChanges,
    DocumentRecord,
    PageClaim,
    PageRecord,
    PageUpload,
    ReadingRecord,
)
from support import FileIdentities, FixedClock, identify_files_under, jpeg, wait_for

MOMENT = datetime(2026, 10, 12, 20, 15, 30, tzinfo=timezone(timedelta(hours=2)))
DOCUMENT_ID = "0a000000-0000-4000-8000-000000000000"
PAGE_ID = "1a000000-0000-4000-8000-000000000000"
TITLE = "Example Book"
TITLE_ONCE_CHANGED = "Example Book, Second Edition"
READING_FOLDERS = ("images", "ocr", "pages")
OCR_DURATION_SECONDS = 0.5

PublicationStep = Callable[[Callable[[], None]], None]


def build_ocr_output(key: str, text: str) -> PageOcrOutput:
    return PageOcrOutput(
        markdown=f"{text}\n\n![](../images/{key}_1.jpg)\n",
        images=(OutputImage(f"{key}_1.jpg", jpeg(64, 48)),),
        detected_numbers=(),
        engine="FakeOCR",
        engine_identity=EngineIdentity(name="fake-ocr", model="FakeOCR", pipeline_version="0"),
        duration_s=OCR_DURATION_SECONDS,
        raw={
            "key": key,
            "request_id": None,
            "width": None,
            "height": None,
            "engine": {},
            "timings": {},
            "preprocess": None,
            "page_continuation": None,
            "page_numbers": [],
            "images": [],
            "rejected_images": [],
            "blocks": [],
        },
    )


def claim_the_page(library: LibraryService) -> PageClaim:
    claim = library.claim_next_page()
    if claim is None:
        raise LookupError("no page waits to be read")
    return claim


def identify_published_reading(document_folder: Path) -> FileIdentities:
    return {
        path: identity
        for path, identity in identify_files_under(document_folder).items()
        if path.split("/")[0] in READING_FOLDERS
    }


@contextlib.contextmanager
def opening_library(directory: Path) -> Iterator[LibraryService]:
    clock = FixedClock(MOMENT)
    files = FilesystemLibrary(directory / "library", clock)
    store = FilesystemStore(directory / "library")
    store.prepare()
    with closing(Database(directory / "scanmylib.db")) as database:
        yield LibraryService(
            SqliteCatalog(database),
            files,
            store,
            FilesystemBookFiles(store),
            FilesystemThumbnails(directory / "thumbnails"),
            Publisher(files, store, clock),
            clock,
            PillowImages(),
            assembly_delay_seconds=0.05,
        )


class HeldPublication:
    def __init__(self) -> None:
        self.is_held = threading.Event()
        self.is_released = threading.Event()
        self.has_ended = threading.Event()

    def hold_then_publish(self, publish: Callable[[], None]) -> None:
        self.is_held.set()
        self.is_released.wait()
        try:
            publish()
        finally:
            self.has_ended.set()


def publish_at_once(publish: Callable[[], None]) -> None:
    publish()


def publish_then_fail(publish: Callable[[], None]) -> None:
    publish()
    raise OSError(errno.EIO, "the disk failed once the names of the reading were made")


def patch_publish_reading(patch: pytest.MonkeyPatch, steps: Iterator[PublicationStep]) -> None:
    publish_reading = FilesystemLibrary.publish_reading

    def run_next_step(
        self: FilesystemLibrary,
        slug: str,
        key: str,
        stored_reading: PurePath,
        paths: Sequence[str],
        *,
        stored_page: PurePath,
        page_has_reading: bool,
    ) -> None:
        next(steps)(
            lambda: publish_reading(
                self, slug, key, stored_reading, paths, stored_page=stored_page, page_has_reading=page_has_reading
            )
        )

    patch.setattr(FilesystemLibrary, "publish_reading", run_next_step)


def patch_publish_document(patch: pytest.MonkeyPatch, steps: Iterator[PublicationStep]) -> None:
    publish_document = Publisher.publish_document

    def run_next_step(
        self: Publisher,
        document: DocumentRecord,
        pages: Sequence[PageRecord],
        current_readings: Sequence[ReadingRecord],
    ) -> None:
        next(steps)(lambda: publish_document(self, document, pages, current_readings))

    patch.setattr(Publisher, "publish_document", run_next_step)


@dataclass(frozen=True)
class PageClaimedAgain:
    document: DocumentRecord
    first_reading_id: str
    second_claim: PageClaim


async def read_the_page_then_claim_it_again(library: LibraryService, directory: Path) -> PageClaimedAgain:
    document, _ = await library.put_document(DOCUMENT_ID, DocumentChanges(title=TITLE))
    await library.add_page(DOCUMENT_ID, PageUpload(PAGE_ID, jpeg()))
    first_claim = claim_the_page(library)
    await library.complete_page(
        first_claim, build_ocr_output(first_claim.key, "A first reading."), OCR_DURATION_SECONDS
    )
    (first_reading_folder,) = locate_readings_folder(directory).iterdir()
    library.reprocess_page(PAGE_ID)
    return PageClaimedAgain(document, first_reading_folder.name, claim_the_page(library))


async def cancel_once_held(task: asyncio.Task[object], publication: HeldPublication) -> None:
    await asyncio.to_thread(wait_for, publication.is_held.is_set)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


def locate_readings_folder(directory: Path) -> Path:
    return directory / "library" / ".store" / DOCUMENT_ID / PAGE_ID / "readings"


@dataclass(frozen=True)
class AssemblyAfterACanceledCompletion:
    first_reading_id: str
    stored_readings: dict[str, FileIdentities]
    published_reading: FileIdentities
    assembled_markdown: str
    assembled_title: str


async def change_the_title_then_assemble(
    library: LibraryService, directory: Path, page: PageClaimedAgain
) -> AssemblyAfterACanceledCompletion:
    library.update_document(DOCUMENT_ID, DocumentChanges(title=TITLE_ONCE_CHANGED))
    assembled_markdown = await library.document_markdown(page.document)
    document_folder = directory / "library" / page.document.slug
    return AssemblyAfterACanceledCompletion(
        first_reading_id=page.first_reading_id,
        stored_readings={
            folder.name: identify_files_under(folder) for folder in locate_readings_folder(directory).iterdir()
        },
        published_reading=identify_published_reading(document_folder),
        assembled_markdown=assembled_markdown,
        assembled_title=json.loads((document_folder / "document.json").read_text(encoding="utf-8"))["title"],
    )


@dataclass(frozen=True)
class BookTitlesAroundACanceledAssembly:
    title_once_canceled: str
    title_once_assembled_again: str


def read_book_title(directory: Path) -> str:
    book_file = directory / "library" / ".store" / DOCUMENT_ID / "book.json"
    title: str = json.loads(book_file.read_bytes())["document"]["title"]
    return title


def list_canceled_attempts(assembly: AssemblyAfterACanceledCompletion) -> list[tuple[int, FileIdentities]]:
    return [
        (len(files), files) for name, files in assembly.stored_readings.items() if name != assembly.first_reading_id
    ]


class TestTheLibraryService:
    class TestWhenACompletionIsCanceledWhileItPublishesItsReading:
        class TestWhenItsDocumentIsAssembledOnceThePublicationHasEnded:
            @pytest.fixture(scope="class")
            @classmethod
            def assembly(cls, tmp_path_factory: pytest.TempPathFactory) -> AssemblyAfterACanceledCompletion:
                directory = tmp_path_factory.mktemp("library")

                async def cancel_a_completion_then_assemble(
                    library: LibraryService, patch: pytest.MonkeyPatch
                ) -> AssemblyAfterACanceledCompletion:
                    library.start()
                    try:
                        page = await read_the_page_then_claim_it_again(library, directory)
                        publication = HeldPublication()
                        patch_publish_reading(patch, iter([publication.hold_then_publish]))
                        completion = asyncio.create_task(
                            library.complete_page(
                                page.second_claim,
                                build_ocr_output(page.second_claim.key, "A second reading."),
                                OCR_DURATION_SECONDS,
                            )
                        )
                        try:
                            await cancel_once_held(completion, publication)
                        finally:
                            publication.is_released.set()
                        await asyncio.to_thread(wait_for, publication.has_ended.is_set)
                        return await change_the_title_then_assemble(library, directory, page)
                    finally:
                        await library.aclose()

                with pytest.MonkeyPatch.context() as patch, opening_library(directory) as library:
                    return asyncio.run(cancel_a_completion_then_assemble(library, patch))

            def test_should_leave_the_names_of_the_page_on_the_canceled_attempt_and_put_none_back_until_the_api_stops(
                self, assembly: AssemblyAfterACanceledCompletion
            ) -> None:
                assert list_canceled_attempts(assembly) == [(3, assembly.published_reading)]

            def test_should_write_document_md_all_the_same(self, assembly: AssemblyAfterACanceledCompletion) -> None:
                assert TITLE_ONCE_CHANGED in assembly.assembled_markdown

            def test_should_write_document_json_all_the_same(self, assembly: AssemblyAfterACanceledCompletion) -> None:
                assert assembly.assembled_title == TITLE_ONCE_CHANGED

    class TestWhenACompletionIsCanceledWhileItPublishesItsCurrentReadingAgainAfterAFailedPublication:
        class TestWhenItsDocumentIsAssembledWhileThatPublicationMayStillWrite:
            @pytest.fixture(scope="class")
            @classmethod
            def assembly(cls, tmp_path_factory: pytest.TempPathFactory) -> AssemblyAfterACanceledCompletion:
                directory = tmp_path_factory.mktemp("library")

                async def cancel_a_completion_then_assemble(
                    library: LibraryService, patch: pytest.MonkeyPatch
                ) -> AssemblyAfterACanceledCompletion:
                    library.start()
                    try:
                        page = await read_the_page_then_claim_it_again(library, directory)
                        publication = HeldPublication()
                        patch_publish_reading(patch, iter([publish_then_fail, publication.hold_then_publish]))
                        completion = asyncio.create_task(
                            library.complete_page(
                                page.second_claim,
                                build_ocr_output(page.second_claim.key, "A second reading."),
                                OCR_DURATION_SECONDS,
                            )
                        )
                        try:
                            await cancel_once_held(completion, publication)
                            assembly = await change_the_title_then_assemble(library, directory, page)
                        finally:
                            publication.is_released.set()
                        await asyncio.to_thread(wait_for, publication.has_ended.is_set)
                        return assembly
                    finally:
                        await library.aclose()

                with pytest.MonkeyPatch.context() as patch, opening_library(directory) as library:
                    return asyncio.run(cancel_a_completion_then_assemble(library, patch))

            def test_should_leave_the_names_of_the_page_on_the_failed_attempt_and_put_none_back_beside_that_publication(
                self, assembly: AssemblyAfterACanceledCompletion
            ) -> None:
                assert list_canceled_attempts(assembly) == [(3, assembly.published_reading)]

            def test_should_write_document_json_all_the_same(self, assembly: AssemblyAfterACanceledCompletion) -> None:
                assert assembly.assembled_title == TITLE_ONCE_CHANGED

    class TestWhenAnAssemblyIsCanceledWhileItPublishesItsDocument:
        @pytest.fixture(scope="class")
        @classmethod
        def book_titles(cls, tmp_path_factory: pytest.TempPathFactory) -> BookTitlesAroundACanceledAssembly:
            directory = tmp_path_factory.mktemp("library")

            async def cancel_an_assembly_then_assemble_again(
                library: LibraryService, patch: pytest.MonkeyPatch
            ) -> BookTitlesAroundACanceledAssembly:
                try:
                    document, _ = await library.put_document(DOCUMENT_ID, DocumentChanges(title=TITLE))
                    await library.document_markdown(document)
                    publication = HeldPublication()
                    patch_publish_document(patch, chain([publication.hold_then_publish], repeat(publish_at_once)))
                    library.update_document(DOCUMENT_ID, DocumentChanges(title=TITLE_ONCE_CHANGED))
                    assembly = asyncio.create_task(library.document_markdown(document))
                    try:
                        await cancel_once_held(assembly, publication)
                    finally:
                        publication.is_released.set()
                    await asyncio.to_thread(wait_for, publication.has_ended.is_set)
                    title_once_canceled = read_book_title(directory)
                    await library.document_markdown(document)
                    return BookTitlesAroundACanceledAssembly(title_once_canceled, read_book_title(directory))
                finally:
                    await library.aclose()

            with pytest.MonkeyPatch.context() as patch, opening_library(directory) as library:
                return asyncio.run(cancel_an_assembly_then_assemble_again(library, patch))

        def test_should_leave_the_book_json_as_it_was_so_that_a_failure_of_its_write_never_replaces_the_cancellation(
            self, book_titles: BookTitlesAroundACanceledAssembly
        ) -> None:
            assert book_titles.title_once_canceled == TITLE

        def test_should_write_the_book_json_at_the_next_assembly_so_that_it_never_stays_behind_the_database(
            self, book_titles: BookTitlesAroundACanceledAssembly
        ) -> None:
            assert book_titles.title_once_assembled_again == TITLE_ONCE_CHANGED
