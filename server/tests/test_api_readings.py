"""A page's readings, through the HTTP API, the library on disk and the catalog: the real app, the OCR loop and the fake
sandbox on a Unix socket."""

from __future__ import annotations

import errno
import hashlib
import os
import sqlite3
import threading
from collections.abc import Callable, Collection, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path, PurePath

import pytest

from scanmylib.adapters.filesystem.library_files import FilesystemLibrary
from scanmylib.adapters.sqlite.catalog import SqliteCatalog
from scanmylib.adapters.sqlite.database import Database
from scanmylib.application.catalog import NewReading
from scanmylib.application.library import LibraryService
from scanmylib.config import Settings
from scanmylib.domain.pages import MAX_OCR_RETRIES
from scanmylib.domain.readings import EngineIdentity
from scanmylib.domain.records import PageClaim, PageRecord, ReadingFile, ReadingRecord
from support import AUTH, create_document, page_image, running_api, upload, wait_for, wait_until_processed

SLUG = "sample-cafe-guide"
PAGE_NUMBER = 7
#: What the fake OCR declares of its engine (devtools/fake_ocr.py).
FAKE_ENGINE_IDENTITY = EngineIdentity(name="fake-ocr", model="FakeOCR", pipeline_version="0")
READING_FOLDERS = ("images", "ocr", "pages")
ATTEMPT_COUNT = MAX_OCR_RETRIES + 1

FileIdentities = dict[str, tuple[int, int]]


def identify_files_under(folder: Path) -> FileIdentities:
    identities = {}
    for path in folder.rglob("*"):
        status = path.lstat()
        if not path.is_dir():
            identities[path.relative_to(folder).as_posix()] = (status.st_dev, status.st_ino)
    return identities


def identify_published_reading(settings: Settings) -> FileIdentities:
    document_folder = settings.library_dir / SLUG
    return {
        path: identity
        for path, identity in identify_files_under(document_folder).items()
        if path.split("/")[0] in READING_FOLDERS
    }


def locate_readings(settings: Settings, document_id: str, page_id: str) -> Path:
    return settings.library_dir / ".store" / document_id / page_id / "readings"


def identify_stored_readings(settings: Settings, document_id: str, page_id: str) -> dict[str, FileIdentities]:
    readings = locate_readings(settings, document_id, page_id)
    return {folder.name: identify_files_under(folder) for folder in sorted(readings.iterdir())}


def read_stored_files(folder: Path) -> dict[str, bytes]:
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def refuse_the_links_of_new_readings_into(
    folder: Path, kept_readings: Collection[Path], link: Callable[..., None]
) -> Callable[..., None]:
    def link_all_but_a_new_reading_into_the_folder(
        source: str | Path, destination: str | Path, **options: object
    ) -> None:
        if Path(destination).parent == folder and Path(source).parent.parent not in kept_readings:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        link(source, destination, **options)

    return link_all_but_a_new_reading_into_the_folder


def refuse_every_completion(self: SqliteCatalog, claim: PageClaim, reading: NewReading) -> bool:
    raise sqlite3.OperationalError("disk I/O error")


def break_the_markdown_s_link(patch: pytest.MonkeyPatch, settings: Settings, kept_readings: Collection[Path]) -> None:
    pages_folder = settings.library_dir / SLUG / "pages"
    patch.setattr(os, "link", refuse_the_links_of_new_readings_into(pages_folder, kept_readings, os.link))


def break_the_transaction(patch: pytest.MonkeyPatch, settings: Settings, kept_readings: Collection[Path]) -> None:
    patch.setattr(SqliteCatalog, "complete_page", refuse_every_completion)


@dataclass(frozen=True)
class RecordedReadings:
    page: PageRecord | None
    readings: dict[str, ReadingRecord | None]


def read_recorded_readings(settings: Settings, page_id: str, reading_ids: Sequence[str]) -> RecordedReadings:
    with closing(Database(settings.db_path)) as database:
        catalog = SqliteCatalog(database)
        return RecordedReadings(
            page=catalog.get_page(page_id),
            readings={reading_id: catalog.get_reading(reading_id) for reading_id in reading_ids},
        )


@dataclass(frozen=True)
class StoredReading:
    page_id: str
    key: str
    store_names: list[str]
    stored_files: dict[str, bytes]
    stored_modes: set[str]
    stored_identities: FileIdentities
    published_identities: FileIdentities
    served_markdown: str
    recorded: RecordedReadings
    reading: ReadingRecord | None


@pytest.fixture(scope="module")
def stored_reading(tmp_path_factory: pytest.TempPathFactory) -> StoredReading:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        document_id = create_document(api.client)
        page = upload(api.client, document_id, page_image(PAGE_NUMBER)).json()
        wait_until_processed(api.client, document_id)
        page_folder = api.settings.library_dir / ".store" / document_id / page["id"]
        store_names = sorted(
            path.relative_to(api.settings.library_dir).as_posix() for path in page_folder.rglob("*") if path.is_file()
        )
        reading_folders = sorted((page_folder / "readings").iterdir())
        reading_folder = reading_folders[0]
        served_markdown = api.client.get(f"/api/pages/{page['id']}", headers=AUTH).json()["markdown"]
        stored_files = read_stored_files(reading_folder)
        stored_modes = {oct(path.stat().st_mode & 0o777) for path in reading_folder.rglob("*") if path.is_file()}
        stored_identities = identify_files_under(reading_folder)
        published_identities = identify_published_reading(api.settings)
    recorded = read_recorded_readings(api.settings, page["id"], [folder.name for folder in reading_folders])
    return StoredReading(
        page_id=page["id"],
        key=page["key"],
        store_names=[name.removeprefix(f".store/{document_id}/{page['id']}/") for name in store_names],
        stored_files=stored_files,
        stored_modes=stored_modes,
        stored_identities=stored_identities,
        published_identities=published_identities,
        served_markdown=served_markdown,
        recorded=recorded,
        reading=recorded.readings[reading_folder.name],
    )


@dataclass(frozen=True)
class FailedFirstReading:
    key: str
    status: str
    parse_request_count: int
    stored_readings: dict[str, FileIdentities]
    stored_paths: list[list[str]]
    published_identities: FileIdentities
    recorded: RecordedReadings


@dataclass(frozen=True)
class FailedLaterReading:
    status: str
    first_reading_id: str
    first_reading_files: dict[str, bytes]
    first_reading_files_once_failed: dict[str, bytes]
    detected_numbers_before: list[str]
    stored_readings: dict[str, FileIdentities]
    published_identities: FileIdentities
    recorded: RecordedReadings


@dataclass(frozen=True)
class CancelledCompletion:
    first_reading_id: str
    publications_once_cancelled: list[str]
    stored_readings: dict[str, FileIdentities]
    published_identities: FileIdentities
    recorded: RecordedReadings


def select_unrecorded(recorded: RecordedReadings) -> list[str]:
    return [reading_id for reading_id, reading in recorded.readings.items() if reading is None]


class TestAPageThatIsRead:
    class TestWhenItsReadingIsKept:
        def test_should_keep_its_scan_and_its_reading_in_the_store_under_the_ids_of_its_document_and_its_page(
            self, stored_reading: StoredReading
        ) -> None:
            reading = stored_reading.reading
            assert reading is not None
            folder, key = f"readings/{reading.id}", stored_reading.key
            assert stored_reading.store_names == [
                f"{folder}/images/{key}_1.jpg",
                f"{folder}/ocr/{key}.json",
                f"{folder}/pages/{key}.md",
                "scan.jpg",
            ]

        def test_should_make_every_file_of_the_stored_reading_read_only(self, stored_reading: StoredReading) -> None:
            assert stored_reading.stored_modes == {"0o444"}

        def test_should_publish_each_file_of_the_reading_in_its_document_as_the_stored_file_itself(
            self, stored_reading: StoredReading
        ) -> None:
            assert stored_reading.published_identities == stored_reading.stored_identities

        def test_should_record_each_file_of_the_reading_with_its_hash_and_its_size(
            self, stored_reading: StoredReading
        ) -> None:
            reading = stored_reading.reading
            assert reading is not None
            assert reading.files == tuple(
                ReadingFile(path, hashlib.sha256(content).hexdigest(), len(content))
                for path, content in sorted(stored_reading.stored_files.items())
            )

        def test_should_record_the_name_the_model_and_the_pipeline_version_that_the_result_declares_of_its_engine(
            self, stored_reading: StoredReading
        ) -> None:
            reading = stored_reading.reading
            assert reading is not None
            assert reading.engine == FAKE_ENGINE_IDENTITY

        def test_should_record_the_rotation_it_was_read_with_and_the_numbers_detected_on_it(
            self, stored_reading: StoredReading
        ) -> None:
            reading = stored_reading.reading
            assert reading is not None
            assert (reading.rotation, reading.detected_numbers) == (0, (str(PAGE_NUMBER),))

        def test_should_record_the_summary_of_its_ocr_with_the_reading_as_with_the_page(
            self, stored_reading: StoredReading
        ) -> None:
            reading, page = stored_reading.reading, stored_reading.recorded.page
            assert reading is not None
            assert page is not None
            assert (reading.summary is not None, reading.summary) == (True, page.ocr)

        def test_should_make_the_reading_the_current_one_of_its_page(self, stored_reading: StoredReading) -> None:
            reading, page = stored_reading.reading, stored_reading.recorded.page
            assert reading is not None
            assert page is not None
            assert (page.reading_id, reading.page_id) == (reading.id, stored_reading.page_id)

        def test_should_serve_the_markdown_that_the_store_keeps(self, stored_reading: StoredReading) -> None:
            stored_markdown = stored_reading.stored_files[f"pages/{stored_reading.key}.md"]
            assert stored_reading.served_markdown.encode("utf-8") == stored_markdown


class TestAPageWhoseReadingCannotBePublished:
    class TestWhenThePageHasNoReadingYet:
        @pytest.fixture(scope="class")
        @classmethod
        def failed_reading(cls, tmp_path_factory: pytest.TempPathFactory) -> FailedFirstReading:
            with pytest.MonkeyPatch.context() as patch, running_api(tmp_path_factory.mktemp("api")) as api:
                document_id = create_document(api.client)
                break_the_markdown_s_link(patch, api.settings, ())
                page = upload(api.client, document_id, page_image(PAGE_NUMBER)).json()
                wait_until_processed(api.client, document_id)
                status = api.client.get(f"/api/pages/{page['id']}", headers=AUTH).json()["status"]
                parse_request_count = len(api.fake_ocr.requests)
                stored_readings = identify_stored_readings(api.settings, document_id, page["id"])
                published_identities = identify_published_reading(api.settings)
            return FailedFirstReading(
                key=page["key"],
                status=status,
                parse_request_count=parse_request_count,
                stored_readings=stored_readings,
                stored_paths=[sorted(files) for files in stored_readings.values()],
                published_identities=published_identities,
                recorded=read_recorded_readings(api.settings, page["id"], list(stored_readings)),
            )

        def test_should_read_the_page_again_until_its_retries_are_spent(
            self, failed_reading: FailedFirstReading
        ) -> None:
            assert failed_reading.parse_request_count == ATTEMPT_COUNT

        def test_should_leave_the_page_in_error_once_its_retries_are_spent(
            self, failed_reading: FailedFirstReading
        ) -> None:
            assert failed_reading.status == "error"

        def test_should_keep_the_whole_reading_of_each_attempt_in_the_store_and_remove_none(
            self, failed_reading: FailedFirstReading
        ) -> None:
            key = failed_reading.key
            whole_reading = [f"images/{key}_1.jpg", f"ocr/{key}.json", f"pages/{key}.md"]
            assert failed_reading.stored_paths == [whole_reading] * ATTEMPT_COUNT

        def test_should_record_no_reading_so_that_no_row_names_a_reading_that_was_not_published(
            self, failed_reading: FailedFirstReading
        ) -> None:
            page = failed_reading.recorded.page
            assert page is not None
            assert (page.reading_id, len(select_unrecorded(failed_reading.recorded))) == (None, ATTEMPT_COUNT)

        def test_should_leave_the_names_of_one_attempt_in_the_document_without_its_markdown(
            self, failed_reading: FailedFirstReading
        ) -> None:
            attempts_without_markdown = [
                {path: identity for path, identity in files.items() if not path.startswith("pages/")}
                for files in failed_reading.stored_readings.values()
            ]
            published = failed_reading.published_identities
            assert (len(published), attempts_without_markdown.count(published)) == (2, 1)

    class TestWhenThePageHasAReading:
        failures = (
            ("midway, at the link of its markdown", break_the_markdown_s_link),
            ("after a whole publication, in its transaction", break_the_transaction),
        )

        @pytest.fixture(scope="class", params=[failure for _, failure in failures], ids=[name for name, _ in failures])
        @classmethod
        def failed_reading(
            cls, request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
        ) -> FailedLaterReading:
            break_the_publication: Callable[[pytest.MonkeyPatch, Settings, Collection[Path]], None] = request.param
            with pytest.MonkeyPatch.context() as patch, running_api(tmp_path_factory.mktemp("api")) as api:
                document_id = create_document(api.client)
                page = upload(api.client, document_id, page_image(PAGE_NUMBER)).json()
                wait_until_processed(api.client, document_id)
                read_page = api.client.get(f"/api/pages/{page['id']}", headers=AUTH).json()
                first_reading_folder = next(locate_readings(api.settings, document_id, page["id"]).iterdir())
                first_reading_files = read_stored_files(first_reading_folder)
                break_the_publication(patch, api.settings, [first_reading_folder])
                api.client.post(f"/api/pages/{page['id']}/reprocess", headers=AUTH)
                wait_until_processed(api.client, document_id)
                status = api.client.get(f"/api/pages/{page['id']}", headers=AUTH).json()["status"]
                stored_readings = identify_stored_readings(api.settings, document_id, page["id"])
                published_identities = identify_published_reading(api.settings)
                first_reading_files_once_failed = read_stored_files(first_reading_folder)
            return FailedLaterReading(
                status=status,
                first_reading_id=first_reading_folder.name,
                first_reading_files=first_reading_files,
                first_reading_files_once_failed=first_reading_files_once_failed,
                detected_numbers_before=read_page["detected_numbers"],
                stored_readings=stored_readings,
                published_identities=published_identities,
                recorded=read_recorded_readings(api.settings, page["id"], list(stored_readings)),
            )

        def test_should_leave_the_page_in_error_once_its_retries_are_spent(
            self, failed_reading: FailedLaterReading
        ) -> None:
            assert failed_reading.status == "error"

        def test_should_put_the_names_of_the_page_back_on_its_current_reading_whole(
            self, failed_reading: FailedLaterReading
        ) -> None:
            current_reading = failed_reading.stored_readings[failed_reading.first_reading_id]
            assert (len(current_reading), failed_reading.published_identities) == (3, current_reading)

        def test_should_leave_the_files_of_its_current_reading_as_they_were(
            self, failed_reading: FailedLaterReading
        ) -> None:
            assert failed_reading.first_reading_files_once_failed == failed_reading.first_reading_files

        def test_should_leave_its_row_on_its_current_reading_with_the_numbers_and_the_summary_of_that_reading(
            self, failed_reading: FailedLaterReading
        ) -> None:
            page = failed_reading.recorded.page
            current_reading = failed_reading.recorded.readings[failed_reading.first_reading_id]
            assert page is not None
            assert current_reading is not None
            assert (page.reading_id, list(page.detected_numbers), page.ocr) == (
                failed_reading.first_reading_id,
                failed_reading.detected_numbers_before,
                current_reading.summary,
            )

        def test_should_keep_the_reading_of_each_attempt_in_the_store_where_no_row_names_it(
            self, failed_reading: FailedLaterReading
        ) -> None:
            unrecorded = select_unrecorded(failed_reading.recorded)
            assert (len(failed_reading.stored_readings), len(unrecorded)) == (1 + ATTEMPT_COUNT, ATTEMPT_COUNT)

    class TestWhenItsCompletionIsCancelledWhileItIsPublished:
        @pytest.fixture(scope="class")
        @classmethod
        def cancelled_completion(cls, tmp_path_factory: pytest.TempPathFactory) -> CancelledCompletion:
            publications: list[str] = []
            is_held = threading.Event()
            is_released = threading.Event()
            is_published = threading.Event()
            publish_reading = FilesystemLibrary.publish_reading
            close = LibraryService.aclose

            def held_publish_reading(
                self: FilesystemLibrary, slug: str, key: str, stored_reading: PurePath, paths: Sequence[str]
            ) -> None:
                publications.append(stored_reading.name)
                if len(publications) == 1:  # only the attempt is held: a reading put back would be published at once
                    is_held.set()
                    is_released.wait()
                publish_reading(self, slug, key, stored_reading, paths)
                is_published.set()

            # The OCR loop is closed, and its completion cancelled with it, before the library is: what would put the
            # current reading back has run by then.
            async def release_the_publication_then_close(self: LibraryService) -> None:
                is_released.set()
                await close(self)

            with pytest.MonkeyPatch.context() as patch:
                try:
                    with running_api(tmp_path_factory.mktemp("api")) as api:
                        document_id = create_document(api.client)
                        page = upload(api.client, document_id, page_image(PAGE_NUMBER)).json()
                        wait_until_processed(api.client, document_id)
                        first_reading_folder = next(locate_readings(api.settings, document_id, page["id"]).iterdir())
                        patch.setattr(FilesystemLibrary, "publish_reading", held_publish_reading)
                        patch.setattr(LibraryService, "aclose", release_the_publication_then_close)
                        api.client.post(f"/api/pages/{page['id']}/reprocess", headers=AUTH)
                        wait_for(is_held.is_set)
                finally:
                    is_released.set()
                wait_for(is_published.is_set)
            stored_readings = identify_stored_readings(api.settings, document_id, page["id"])
            return CancelledCompletion(
                first_reading_id=first_reading_folder.name,
                publications_once_cancelled=list(publications),
                stored_readings=stored_readings,
                published_identities=identify_published_reading(api.settings),
                recorded=read_recorded_readings(api.settings, page["id"], list(stored_readings)),
            )

        def test_should_not_put_its_current_reading_back_since_the_cancelled_publication_may_still_be_writing(
            self, cancelled_completion: CancelledCompletion
        ) -> None:
            attempts = [
                name for name in cancelled_completion.stored_readings if name != cancelled_completion.first_reading_id
            ]
            assert (len(attempts), cancelled_completion.publications_once_cancelled) == (1, attempts)

        def test_should_leave_the_names_of_the_page_on_the_attempt_whole_once_its_publication_ends(
            self, cancelled_completion: CancelledCompletion
        ) -> None:
            attempts = [
                files
                for name, files in cancelled_completion.stored_readings.items()
                if name != cancelled_completion.first_reading_id
            ]
            assert [(len(files), files) for files in attempts] == [(3, cancelled_completion.published_identities)]

        def test_should_leave_its_row_on_its_current_reading_and_record_none_for_the_attempt(
            self, cancelled_completion: CancelledCompletion
        ) -> None:
            page = cancelled_completion.recorded.page
            assert page is not None
            assert (page.reading_id, len(select_unrecorded(cancelled_completion.recorded))) == (
                cancelled_completion.first_reading_id,
                1,
            )
