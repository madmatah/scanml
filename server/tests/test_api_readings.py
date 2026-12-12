"""A page's readings, through the HTTP API, the library on disk and the catalog: the real app, the OCR loop and the fake
sandbox on a Unix socket."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import os
import sqlite3
import threading
from collections.abc import Callable, Collection, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Any

import pytest
from fastapi.testclient import TestClient

from scanmylib.adapters.filesystem.library_files import FilesystemLibrary
from scanmylib.adapters.ocr_sandbox.engine import SandboxOcrEngine
from scanmylib.adapters.sqlite.catalog import SqliteCatalog
from scanmylib.adapters.sqlite.database import Database
from scanmylib.application import document_readings
from scanmylib.application.catalog import NewReading
from scanmylib.application.library import LibraryService
from scanmylib.application.ocr_engine import EngineStatus
from scanmylib.config import Settings
from scanmylib.domain.pages import MAX_OCR_RETRIES
from scanmylib.domain.readings import EngineIdentity
from scanmylib.domain.records import PageClaim, PageRecord, ReadingFile, ReadingRecord
from support import (
    AUTH,
    create_document,
    page_image,
    running_api,
    select_reading_order,
    upload,
    wait_for,
    wait_until_assembled,
    wait_until_processed,
)

SLUG = "sample-cafe-guide"
PAGE_NUMBER = 7
#: What the fake OCR declares of its engine (devtools/fake_ocr.py).
FAKE_ENGINE_IDENTITY = EngineIdentity(name="fake-ocr", model="FakeOCR", pipeline_version="0")
READING_FOLDERS = ("images", "ocr", "pages")
ATTEMPT_COUNT = MAX_OCR_RETRIES + 1
QUARTER_TURN_DEGREES = 90
SOMEONE_S_NOTES = b"notes that someone keeps beside the page"
FAKE_ENGINE_JSON = {"name": "fake-ocr", "model": "FakeOCR", "pipeline_version": "0"}
SECOND_MODEL = "FakeOCR-2"
SECOND_PIPELINE_VERSION = "1"
SECOND_ENGINE_JSON = {"name": "fake-ocr", "model": SECOND_MODEL, "pipeline_version": SECOND_PIPELINE_VERSION}
ENGINE_THAT_NAMES_NOTHING_JSON = {"name": None, "model": None, "pipeline_version": None}
FIRST_ENGINE_PAGE_NUMBERS = (1, 2)
SECOND_ENGINE_PAGE_NUMBERS = (3,)
FORGOTTEN_ENGINE_PAGE_COUNT = 1
FIRST_ENGINE_PAGE_COUNT_ONCE_ONE_IS_FORGOTTEN = len(FIRST_ENGINE_PAGE_NUMBERS) - FORGOTTEN_ENGINE_PAGE_COUNT
NAME_WITH_MARKUP = "<b onclick=alert(1)>fake-ocr</b>"
MODEL_WITH_A_URL_IN_MARKUP = "<img src=https://evil.example/p.png>"
PIPELINE_VERSION_WITH_TERMINAL_CONTROLS = "v1\N{ESCAPE}[31m\N{BELL}"
HOSTILE_HEALTH = json.dumps(
    {
        "engine": {
            "name": NAME_WITH_MARKUP,
            "model": MODEL_WITH_A_URL_IN_MARKUP,
            "pipeline_version": PIPELINE_VERSION_WITH_TERMINAL_CONTROLS,
            "state": "ready",
        }
    }
).encode()
CLEANED_HOSTILE_ENGINE_JSON = {
    "name": "b onclickalert1fake-ocrb",
    "model": "img srchttpsevil.examplep.png",
    "pipeline_version": "v131m",
}

#: Short enough that the book's routes answer at once, long enough to let a health that answers in time through.
SHORT_DEADLINE_SECONDS = 0.05
#: A health that keeps answering, slowly, well past the deadline.
SLOW_HEALTH_SECONDS = 5.0
READINGS_WHILE_THE_CURRENT_ENGINE_IS_UNKNOWN = {
    "current_engine": None,
    "engines": [{"engine": FAKE_ENGINE_JSON, "pages": len(FIRST_ENGINE_PAGE_NUMBERS), "current": None}],
    "stale_pages": None,
    "rereadable_pages": None,
}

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


def list_trashed_names(settings: Settings) -> list[str]:
    return sorted(path.name for path in (settings.library_dir / ".trash").iterdir())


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
    patch.setattr(SqliteCatalog, "complete_reread", refuse_every_completion)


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
        wait_until_assembled(api.client, document_id)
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
    trashed_names: list[str]
    recorded: RecordedReadings


@dataclass(frozen=True)
class FailedLaterReading:
    status: str
    reread: dict[str, Any] | None
    first_reading_id: str
    first_reading_files: dict[str, bytes]
    first_reading_files_once_failed: dict[str, bytes]
    detected_numbers_before: list[str]
    stored_readings: dict[str, FileIdentities]
    published_identities: FileIdentities
    trashed_names: list[str]
    recorded: RecordedReadings


@dataclass(frozen=True)
class CanceledCompletion:
    first_reading_id: str
    publications_once_canceled: list[str]
    stored_readings: dict[str, FileIdentities]
    published_identities: FileIdentities
    recorded: RecordedReadings


def select_unrecorded(recorded: RecordedReadings) -> list[str]:
    return [reading_id for reading_id, reading in recorded.readings.items() if reading is None]


def ask_to_read_the_page_again(client: TestClient, page_id: str) -> None:
    client.post(f"/api/pages/{page_id}/reprocess", headers=AUTH).raise_for_status()


def turn_the_page(client: TestClient, page_id: str) -> None:
    client.patch(f"/api/pages/{page_id}", json={"rotation": QUARTER_TURN_DEGREES}, headers=AUTH).raise_for_status()


@dataclass(frozen=True)
class RereadRow:
    read_the_page_again: Callable[[TestClient, str], None]
    gives_another_text: bool


@dataclass(frozen=True)
class PageReadAgain:
    first_reading_id: str
    first_reading_files: dict[str, bytes]
    first_reading_files_once_read_again: dict[str, bytes]
    stored_readings: dict[str, FileIdentities]
    is_text_another: bool
    gives_another_text: bool
    published_identities: FileIdentities
    trashed_names: list[str]
    recorded: RecordedReadings


@dataclass(frozen=True)
class PageReadAgainOverFiles:
    first_reading_id: str
    files_of_someone_else: dict[str, bytes]
    trashed_files: list[dict[str, bytes]]
    stored_readings: dict[str, FileIdentities]
    published_identities: FileIdentities


@dataclass(frozen=True)
class Refusal:
    page: PageRecord | None
    published_identities: FileIdentities


@dataclass(frozen=True)
class RefusedResult:
    first_reading_id: str
    refusals: list[Refusal]
    publications: list[str]
    stored_readings: dict[str, FileIdentities]
    trashed_names: list[str]
    recorded: RecordedReadings


@dataclass(frozen=True)
class DeletedPageThenBook:
    document_id: str
    deleted_page_id: str
    kept_page_id: str
    page_trash_suffix: str
    stored_files: FileIdentities
    names_of_the_deleted_page: FileIdentities
    trashed_once_the_page_is_deleted: dict[str, FileIdentities]
    stored_files_once_the_page_is_deleted: FileIdentities
    trashed_once_the_book_is_deleted: dict[str, FileIdentities]
    stored_names_once_the_book_is_deleted: list[str]


def identify_trashed_files(settings: Settings) -> dict[str, FileIdentities]:
    trash = settings.library_dir / ".trash"
    return {folder.name: identify_files_under(folder) for folder in sorted(trash.iterdir())}


def select_under(files: FileIdentities, prefix: str) -> FileIdentities:
    return {path: identity for path, identity in files.items() if path.startswith(prefix)}


def select_trashed_store(trashed_files: FileIdentities) -> FileIdentities:
    return {path.removeprefix("store/"): identity for path, identity in select_under(trashed_files, "store/").items()}


def select_outside(files: FileIdentities, prefix: str) -> FileIdentities:
    return {path: identity for path, identity in files.items() if not path.startswith(prefix)}


def count_readings(stored_page: FileIdentities) -> int:
    return len({PurePath(path).parts[3] for path in stored_page if PurePath(path).parts[2] == "readings"})


def read_document(client: TestClient, document_id: str) -> dict[str, Any]:
    document: dict[str, Any] = client.get(f"/api/documents/{document_id}", headers=AUTH).json()
    return document


def upload_pages_and_wait_until_read(client: TestClient, document_id: str, page_numbers: Sequence[int]) -> None:
    for page_number in page_numbers:
        upload(client, document_id, page_image(page_number)).raise_for_status()
    wait_until_processed(client, document_id)


def forget_the_engine_of_the_reading(settings: Settings, page_id: str) -> None:
    with closing(sqlite3.connect(settings.db_path)) as connection, connection:
        connection.execute(
            "UPDATE readings SET engine_name = NULL, engine_model = NULL, engine_pipeline_version = NULL"
            " WHERE id = (SELECT reading_id FROM pages WHERE id = ?)",
            (page_id,),
        )


@dataclass(frozen=True)
class BookWhoseSettingsChanged:
    readings_before: dict[str, Any]
    readings_once_changed: dict[str, Any]


@pytest.fixture(scope="module")
def book_whose_settings_changed(tmp_path_factory: pytest.TempPathFactory) -> BookWhoseSettingsChanged:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        document_id = create_document(api.client, kind="book")
        upload_pages_and_wait_until_read(api.client, document_id, FIRST_ENGINE_PAGE_NUMBERS)
        readings_before = read_document(api.client, document_id)["readings"]
        is_unwarped = read_document(api.client, document_id)["unwarp"]
        api.client.patch(
            f"/api/documents/{document_id}", json={"unwarp": not is_unwarped}, headers=AUTH
        ).raise_for_status()
        readings_once_changed = read_document(api.client, document_id)["readings"]
    return BookWhoseSettingsChanged(readings_before=readings_before, readings_once_changed=readings_once_changed)


@dataclass(frozen=True)
class BookReadByTwoEngines:
    document: dict[str, Any]
    readings_of_the_order_set: dict[str, Any]
    readings_of_the_order_cleared: dict[str, Any]
    readings_under_a_hostile_health: dict[str, Any]
    document_once_a_reading_names_nothing: dict[str, Any]
    readings_once_the_sandbox_stopped: dict[str, Any]


@pytest.fixture(scope="module")
def book_read_by_two_engines(tmp_path_factory: pytest.TempPathFactory) -> BookReadByTwoEngines:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        document_id = create_document(api.client, kind="book")
        upload_pages_and_wait_until_read(api.client, document_id, FIRST_ENGINE_PAGE_NUMBERS)
        api.fake_ocr.model, api.fake_ocr.pipeline_version = SECOND_MODEL, SECOND_PIPELINE_VERSION
        upload_pages_and_wait_until_read(api.client, document_id, SECOND_ENGINE_PAGE_NUMBERS)
        document = read_document(api.client, document_id)
        reading_order = [page["id"] for page in select_reading_order(document)]
        order_set = api.client.put(
            f"/api/documents/{document_id}/order", json={"page_ids": reading_order}, headers=AUTH
        ).json()
        order_cleared = api.client.delete(f"/api/documents/{document_id}/order", headers=AUTH).json()
        api.fake_ocr.status_body = HOSTILE_HEALTH
        readings_under_a_hostile_health = read_document(api.client, document_id)["readings"]
        api.fake_ocr.status_body = None
        forget_the_engine_of_the_reading(api.settings, reading_order[0])
        document_once_a_reading_names_nothing = read_document(api.client, document_id)
        api.fake_ocr.stop()
        readings_once_the_sandbox_stopped = read_document(api.client, document_id)["readings"]
    return BookReadByTwoEngines(
        document=document,
        readings_of_the_order_set=order_set["readings"],
        readings_of_the_order_cleared=order_cleared["readings"],
        readings_under_a_hostile_health=readings_under_a_hostile_health,
        document_once_a_reading_names_nothing=document_once_a_reading_names_nothing,
        readings_once_the_sandbox_stopped=readings_once_the_sandbox_stopped,
    )


@dataclass(frozen=True)
class BookOfASlowSandbox:
    readings_of_the_book: dict[str, Any]
    readings_of_the_order_set: dict[str, Any]
    readings_of_the_order_cleared: dict[str, Any]


def answer_the_health_slowly(read_status: Callable[[SandboxOcrEngine], Any]) -> Callable[..., Any]:
    async def read_status_slowly(engine: SandboxOcrEngine) -> EngineStatus:
        await asyncio.sleep(SLOW_HEALTH_SECONDS)
        status: EngineStatus = await read_status(engine)
        return status

    return read_status_slowly


@pytest.fixture(scope="module")
def book_of_a_slow_sandbox(tmp_path_factory: pytest.TempPathFactory) -> BookOfASlowSandbox:
    with running_api(tmp_path_factory.mktemp("api")) as api, pytest.MonkeyPatch.context() as monkeypatch:
        document_id = create_document(api.client, kind="book")
        upload_pages_and_wait_until_read(api.client, document_id, FIRST_ENGINE_PAGE_NUMBERS)
        reading_order = [page["id"] for page in select_reading_order(read_document(api.client, document_id))]
        monkeypatch.setattr(document_readings, "CURRENT_ENGINE_DEADLINE_SECONDS", SHORT_DEADLINE_SECONDS)
        monkeypatch.setattr(SandboxOcrEngine, "read_status", answer_the_health_slowly(SandboxOcrEngine.read_status))
        readings_of_the_book = read_document(api.client, document_id)["readings"]
        order_set = api.client.put(
            f"/api/documents/{document_id}/order", json={"page_ids": reading_order}, headers=AUTH
        ).json()
        order_cleared = api.client.delete(f"/api/documents/{document_id}/order", headers=AUTH).json()
    return BookOfASlowSandbox(
        readings_of_the_book=readings_of_the_book,
        readings_of_the_order_set=order_set["readings"],
        readings_of_the_order_cleared=order_cleared["readings"],
    )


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
                wait_until_assembled(api.client, document_id)
                published_identities = identify_published_reading(api.settings)
                trashed_names = list_trashed_names(api.settings)
            return FailedFirstReading(
                key=page["key"],
                status=status,
                parse_request_count=parse_request_count,
                stored_readings=stored_readings,
                stored_paths=[sorted(files) for files in stored_readings.values()],
                published_identities=published_identities,
                trashed_names=trashed_names,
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

        def test_should_move_nothing_to_the_trash_since_each_retry_replaces_names_whose_files_the_store_keeps(
            self, failed_reading: FailedFirstReading
        ) -> None:
            assert failed_reading.trashed_names == []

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
                page_once_failed = api.client.get(f"/api/pages/{page['id']}", headers=AUTH).json()
                stored_readings = identify_stored_readings(api.settings, document_id, page["id"])
                wait_until_assembled(api.client, document_id)
                published_identities = identify_published_reading(api.settings)
                first_reading_files_once_failed = read_stored_files(first_reading_folder)
                trashed_names = list_trashed_names(api.settings)
            return FailedLaterReading(
                status=page_once_failed["status"],
                reread=page_once_failed["reread"],
                first_reading_id=first_reading_folder.name,
                first_reading_files=first_reading_files,
                first_reading_files_once_failed=first_reading_files_once_failed,
                detected_numbers_before=read_page["detected_numbers"],
                stored_readings=stored_readings,
                published_identities=published_identities,
                trashed_names=trashed_names,
                recorded=read_recorded_readings(api.settings, page["id"], list(stored_readings)),
            )

        def test_should_leave_the_page_read_and_its_re_read_failed_once_its_retries_are_spent(
            self, failed_reading: FailedLaterReading
        ) -> None:
            reread = failed_reading.reread
            assert reread is not None
            assert (failed_reading.status, reread["state"]) == ("done", "failed")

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

        def test_should_move_nothing_to_the_trash_since_the_store_keeps_every_file_that_a_name_leaves(
            self, failed_reading: FailedLaterReading
        ) -> None:
            assert failed_reading.trashed_names == []

    class TestWhenItsCompletionIsCanceledWhileItIsPublished:
        @pytest.fixture(scope="class")
        @classmethod
        def canceled_completion(cls, tmp_path_factory: pytest.TempPathFactory) -> CanceledCompletion:
            publications: list[str] = []
            is_held = threading.Event()
            is_released = threading.Event()
            is_published = threading.Event()
            publish_reading = FilesystemLibrary.publish_reading
            close = LibraryService.aclose

            def held_publish_reading(
                self: FilesystemLibrary,
                slug: str,
                key: str,
                stored_reading: PurePath,
                paths: Sequence[str],
                *,
                stored_page: PurePath,
                page_has_reading: bool,
            ) -> None:
                publications.append(stored_reading.name)
                if len(publications) == 1:  # only the attempt is held: a reading put back would be published at once
                    is_held.set()
                    is_released.wait()
                publish_reading(
                    self, slug, key, stored_reading, paths, stored_page=stored_page, page_has_reading=page_has_reading
                )
                is_published.set()

            # The OCR loop is closed, and its completion canceled with it, before the library is: what would put the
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
            return CanceledCompletion(
                first_reading_id=first_reading_folder.name,
                publications_once_canceled=list(publications),
                stored_readings=stored_readings,
                published_identities=identify_published_reading(api.settings),
                recorded=read_recorded_readings(api.settings, page["id"], list(stored_readings)),
            )

        def test_should_not_put_its_current_reading_back_since_the_canceled_publication_may_still_be_writing(
            self, canceled_completion: CanceledCompletion
        ) -> None:
            attempts = [
                name for name in canceled_completion.stored_readings if name != canceled_completion.first_reading_id
            ]
            assert (len(attempts), canceled_completion.publications_once_canceled) == (1, attempts)

        def test_should_leave_the_names_of_the_page_on_the_attempt_whole_once_its_publication_ends(
            self, canceled_completion: CanceledCompletion
        ) -> None:
            attempts = [
                files
                for name, files in canceled_completion.stored_readings.items()
                if name != canceled_completion.first_reading_id
            ]
            assert [(len(files), files) for files in attempts] == [(3, canceled_completion.published_identities)]

        def test_should_leave_its_row_on_its_current_reading_and_record_none_for_the_attempt(
            self, canceled_completion: CanceledCompletion
        ) -> None:
            page = canceled_completion.recorded.page
            assert page is not None
            assert (page.reading_id, len(select_unrecorded(canceled_completion.recorded))) == (
                canceled_completion.first_reading_id,
                1,
            )


class TestAPageThatIsReadAgain:
    class TestWhenTheStoreKeepsItsFirstReading:
        rereads = (
            ("when it is asked to be read again", RereadRow(ask_to_read_the_page_again, gives_another_text=False)),
            ("when its rotation changes", RereadRow(turn_the_page, gives_another_text=True)),
        )

        @pytest.fixture(scope="class", params=[row for _, row in rereads], ids=[name for name, _ in rereads])
        @classmethod
        def page_read_again(
            cls, request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
        ) -> PageReadAgain:
            row: RereadRow = request.param
            with running_api(tmp_path_factory.mktemp("api")) as api:
                document_id = create_document(api.client)
                page = upload(api.client, document_id, page_image(PAGE_NUMBER)).json()
                wait_until_processed(api.client, document_id)
                first_reading_folder = next(locate_readings(api.settings, document_id, page["id"]).iterdir())
                first_reading_files = read_stored_files(first_reading_folder)
                row.read_the_page_again(api.client, page["id"])
                wait_until_processed(api.client, document_id)
                stored_readings = identify_stored_readings(api.settings, document_id, page["id"])
                markdown_path = f"pages/{page['key']}.md"
                texts = {
                    folder.name: (folder / markdown_path).read_bytes()
                    for folder in locate_readings(api.settings, document_id, page["id"]).iterdir()
                }
                wait_until_assembled(api.client, document_id)
                published_identities = identify_published_reading(api.settings)
                trashed_names = list_trashed_names(api.settings)
                first_reading_files_once_read_again = read_stored_files(first_reading_folder)
            return PageReadAgain(
                first_reading_id=first_reading_folder.name,
                first_reading_files=first_reading_files,
                first_reading_files_once_read_again=first_reading_files_once_read_again,
                stored_readings=stored_readings,
                is_text_another=len(set(texts.values())) == len(texts),
                gives_another_text=row.gives_another_text,
                published_identities=published_identities,
                trashed_names=trashed_names,
                recorded=read_recorded_readings(api.settings, page["id"], list(stored_readings)),
            )

        def test_should_keep_both_readings_in_the_store_each_on_record(self, page_read_again: PageReadAgain) -> None:
            unrecorded = select_unrecorded(page_read_again.recorded)
            assert (len(page_read_again.stored_readings), unrecorded) == (2, [])

        def test_should_keep_each_reading_in_a_folder_of_its_own_whether_its_text_is_another_or_not(
            self, page_read_again: PageReadAgain
        ) -> None:
            assert page_read_again.is_text_another == page_read_again.gives_another_text

        def test_should_leave_its_first_reading_unchanged_byte_for_byte(self, page_read_again: PageReadAgain) -> None:
            assert (len(page_read_again.first_reading_files), page_read_again.first_reading_files_once_read_again) == (
                3,
                page_read_again.first_reading_files,
            )

        def test_should_move_nothing_of_its_first_reading_to_the_trash_since_the_store_keeps_it(
            self, page_read_again: PageReadAgain
        ) -> None:
            assert page_read_again.trashed_names == []

        def test_should_make_the_second_reading_its_current_one(self, page_read_again: PageReadAgain) -> None:
            page = page_read_again.recorded.page
            later_readings = [
                name for name in page_read_again.stored_readings if name != page_read_again.first_reading_id
            ]
            assert page is not None
            assert [page.reading_id] == later_readings

        def test_should_leave_its_names_in_its_document_on_the_files_of_the_second_reading_only(
            self, page_read_again: PageReadAgain
        ) -> None:
            later_readings = [
                files
                for name, files in page_read_again.stored_readings.items()
                if name != page_read_again.first_reading_id
            ]
            assert [(len(files), files) for files in later_readings] == [(3, page_read_again.published_identities)]

    class TestWhenFilesThatTheStoreDoesNotKeepForItAreAtItsNames:
        @pytest.fixture(scope="class")
        @classmethod
        def page_read_over_files(cls, tmp_path_factory: pytest.TempPathFactory) -> PageReadAgainOverFiles:
            with running_api(tmp_path_factory.mktemp("api")) as api:
                document_id = create_document(api.client)
                page = upload(api.client, document_id, page_image(PAGE_NUMBER)).json()
                wait_until_processed(api.client, document_id)
                key = page["key"]
                document_folder = api.settings.library_dir / SLUG
                first_reading_folder = next(locate_readings(api.settings, document_id, page["id"]).iterdir())
                markdown_name = document_folder / "pages" / f"{key}.md"
                raw_result_name = document_folder / "ocr" / f"{key}.json"
                markdown_copy = markdown_name.read_bytes()
                markdown_name.unlink()
                markdown_name.write_bytes(markdown_copy)
                raw_result_name.unlink()
                raw_result_name.write_bytes(SOMEONE_S_NOTES)
                (document_folder / "images" / f"{key}_7.jpg").write_bytes(SOMEONE_S_NOTES)
                os.link(first_reading_folder / "images" / f"{key}_1.jpg", document_folder / "images" / f"{key}_9.jpg")
                ask_to_read_the_page_again(api.client, page["id"])
                wait_until_processed(api.client, document_id)
                trash = api.settings.library_dir / ".trash"
                trashed_files = [read_stored_files(folder) for folder in sorted(trash.iterdir())]
                stored_readings = identify_stored_readings(api.settings, document_id, page["id"])
                wait_until_assembled(api.client, document_id)
                published_identities = identify_published_reading(api.settings)
            return PageReadAgainOverFiles(
                first_reading_id=first_reading_folder.name,
                files_of_someone_else={
                    f"pages/{key}.md": markdown_copy,
                    f"ocr/{key}.json": SOMEONE_S_NOTES,
                    f"images/{key}_7.jpg": SOMEONE_S_NOTES,
                },
                trashed_files=trashed_files,
                stored_readings=stored_readings,
                published_identities=published_identities,
            )

        def test_should_move_to_one_trash_folder_those_files_only_a_copy_of_a_stored_file_included(
            self, page_read_over_files: PageReadAgainOverFiles
        ) -> None:
            assert page_read_over_files.trashed_files == [page_read_over_files.files_of_someone_else]

        def test_should_leave_its_names_on_the_second_reading_only_and_none_that_the_reading_lacks(
            self, page_read_over_files: PageReadAgainOverFiles
        ) -> None:
            later_readings = [
                files
                for name, files in page_read_over_files.stored_readings.items()
                if name != page_read_over_files.first_reading_id
            ]
            assert [(len(files), files) for files in later_readings] == [(3, page_read_over_files.published_identities)]


class TestAPageWhoseResultIsRefused:
    class TestWhenThePageHasAReadingAndChangesWhileItsNewReadingIsPublished:
        @pytest.fixture(scope="class")
        @classmethod
        def refused_result(cls, tmp_path_factory: pytest.TempPathFactory) -> RefusedResult:
            publications: list[str] = []
            refusals: list[Refusal] = []
            is_held = threading.Event()
            is_released = threading.Event()
            publish_reading = FilesystemLibrary.publish_reading
            complete_reread = SqliteCatalog.complete_reread

            def held_publish_reading(
                self: FilesystemLibrary,
                slug: str,
                key: str,
                stored_reading: PurePath,
                paths: Sequence[str],
                *,
                stored_page: PurePath,
                page_has_reading: bool,
            ) -> None:
                publications.append(stored_reading.name)
                is_held.set()
                is_released.wait()
                publish_reading(
                    self, slug, key, stored_reading, paths, stored_page=stored_page, page_has_reading=page_has_reading
                )

            def complete_reread_and_capture_a_refusal(
                self: SqliteCatalog, claim: PageClaim, reading: NewReading
            ) -> bool:
                is_completed = complete_reread(self, claim, reading)
                if not is_completed:
                    page = self.get_page(claim.page_id)
                    refusals.append(Refusal(page, identify_published_reading(api.settings)))
                return is_completed

            with pytest.MonkeyPatch.context() as patch, running_api(tmp_path_factory.mktemp("api")) as api:
                document_id = create_document(api.client)
                page = upload(api.client, document_id, page_image(PAGE_NUMBER)).json()
                wait_until_processed(api.client, document_id)
                first_reading_folder = next(locate_readings(api.settings, document_id, page["id"]).iterdir())
                patch.setattr(FilesystemLibrary, "publish_reading", held_publish_reading)
                patch.setattr(SqliteCatalog, "complete_reread", complete_reread_and_capture_a_refusal)
                try:
                    ask_to_read_the_page_again(api.client, page["id"])
                    wait_for(is_held.is_set)
                    turn_the_page(api.client, page["id"])
                finally:
                    is_released.set()
                wait_until_processed(api.client, document_id)
                stored_readings = identify_stored_readings(api.settings, document_id, page["id"])
                trashed_names = list_trashed_names(api.settings)
            return RefusedResult(
                first_reading_id=first_reading_folder.name,
                refusals=list(refusals),
                publications=list(publications),
                stored_readings=stored_readings,
                trashed_names=trashed_names,
                recorded=read_recorded_readings(api.settings, page["id"], list(stored_readings)),
            )

        def test_should_leave_the_current_reading_of_the_page_as_it_was(self, refused_result: RefusedResult) -> None:
            current_reading_ids = [
                refusal.page.reading_id for refusal in refused_result.refusals if refusal.page is not None
            ]
            assert current_reading_ids == [refused_result.first_reading_id]

        def test_should_leave_the_refused_reading_whole_at_the_names_of_the_page_at_the_moment_of_the_refusal(
            self, refused_result: RefusedResult
        ) -> None:
            refused_reading = refused_result.stored_readings[refused_result.publications[0]]
            published = [refusal.published_identities for refusal in refused_result.refusals]
            assert (len(refused_reading), published) == (3, [refused_reading])

        def test_should_keep_the_refused_reading_in_the_store_where_no_row_names_it(
            self, refused_result: RefusedResult
        ) -> None:
            unrecorded = select_unrecorded(refused_result.recorded)
            assert (len(refused_result.stored_readings), unrecorded) == (3, refused_result.publications[:1])

        def test_should_publish_the_current_reading_no_second_time(self, refused_result: RefusedResult) -> None:
            publications = refused_result.publications
            assert (len(publications), refused_result.first_reading_id in publications) == (2, False)

        def test_should_move_nothing_to_the_trash(self, refused_result: RefusedResult) -> None:
            assert refused_result.trashed_names == []


@pytest.fixture(scope="module")
def deletions(tmp_path_factory: pytest.TempPathFactory) -> DeletedPageThenBook:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        store = api.settings.library_dir / ".store"
        document_id = create_document(api.client)
        deleted_page = upload(api.client, document_id, page_image(PAGE_NUMBER)).json()
        kept_page = upload(api.client, document_id, page_image(PAGE_NUMBER + 1)).json()
        wait_until_processed(api.client, document_id)
        turn_the_page(api.client, deleted_page["id"])
        wait_until_processed(api.client, document_id)
        stored_files = identify_files_under(store)
        wait_until_assembled(api.client, document_id)
        names_of_the_deleted_page = {
            path: identity
            for path, identity in identify_files_under(api.settings.library_dir / SLUG).items()
            if PurePath(path).name.startswith(deleted_page["key"])
        }
        api.client.delete(f"/api/pages/{deleted_page['id']}", headers=AUTH).raise_for_status()
        trashed_once_the_page_is_deleted = identify_trashed_files(api.settings)
        stored_files_once_the_page_is_deleted = identify_files_under(store)
        api.client.delete(f"/api/documents/{document_id}", headers=AUTH).raise_for_status()
        return DeletedPageThenBook(
            document_id=document_id,
            deleted_page_id=deleted_page["id"],
            kept_page_id=kept_page["id"],
            page_trash_suffix=f"-page-{deleted_page['key']}",
            stored_files=stored_files,
            names_of_the_deleted_page=names_of_the_deleted_page,
            trashed_once_the_page_is_deleted=trashed_once_the_page_is_deleted,
            stored_files_once_the_page_is_deleted=stored_files_once_the_page_is_deleted,
            trashed_once_the_book_is_deleted=identify_trashed_files(api.settings),
            stored_names_once_the_book_is_deleted=sorted(path.name for path in store.iterdir()),
        )


class TestAPageThenItsBookThatAreDeleted:
    class TestWhenThePageThatWasReadTwiceIsDeleted:
        def test_should_move_its_folder_of_the_store_to_the_trash_with_both_readings_under_its_id_and_its_book_s(
            self, deletions: DeletedPageThenBook
        ) -> None:
            stored_page = select_under(deletions.stored_files, f"{deletions.document_id}/{deletions.deleted_page_id}/")
            trashed_folders = list(deletions.trashed_once_the_page_is_deleted.values())
            assert (
                count_readings(stored_page),
                [select_trashed_store(trashed) for trashed in trashed_folders],
            ) == (2, [stored_page])

        def test_should_move_its_scan_and_the_names_of_its_current_reading_to_the_same_trash_folder(
            self, deletions: DeletedPageThenBook
        ) -> None:
            trashed_folders = list(deletions.trashed_once_the_page_is_deleted.values())
            assert (
                len(deletions.names_of_the_deleted_page) > 0,
                [select_outside(trashed, "store/") for trashed in trashed_folders],
            ) == (True, [deletions.names_of_the_deleted_page])

        def test_should_leave_in_the_store_what_it_keeps_for_the_other_page_and_nothing_else(
            self, deletions: DeletedPageThenBook
        ) -> None:
            stored_kept_page = select_under(
                deletions.stored_files, f"{deletions.document_id}/{deletions.kept_page_id}/"
            )
            assert (len(stored_kept_page) > 0, deletions.stored_files_once_the_page_is_deleted) == (
                True,
                stored_kept_page,
            )

        class TestWhenItsBookIsThenDeleted:
            def test_should_move_the_folder_of_the_store_of_the_book_into_the_trash_folder_of_the_book_under_its_id(
                self, deletions: DeletedPageThenBook
            ) -> None:
                trashed_stores = [
                    select_trashed_store(trashed)
                    for name, trashed in deletions.trashed_once_the_book_is_deleted.items()
                    if not name.endswith(deletions.page_trash_suffix)
                ]
                assert trashed_stores == [deletions.stored_files_once_the_page_is_deleted]

            def test_should_leave_nothing_in_the_store(self, deletions: DeletedPageThenBook) -> None:
                assert deletions.stored_names_once_the_book_is_deleted == []

            def test_should_leave_the_trash_folder_of_the_page_as_it_was(self, deletions: DeletedPageThenBook) -> None:
                trashed_pages = {
                    name: trashed
                    for name, trashed in deletions.trashed_once_the_book_is_deleted.items()
                    if name.endswith(deletions.page_trash_suffix)
                }
                assert trashed_pages == deletions.trashed_once_the_page_is_deleted


class TestABookWhoseReadingSettingsChange:
    class TestWhenItsPagesWereAllReadByTheCurrentEngine:
        def test_should_find_none_of_its_pages_stale_before_the_change(
            self, book_whose_settings_changed: BookWhoseSettingsChanged
        ) -> None:
            assert book_whose_settings_changed.readings_before["stale_pages"] == 0

        def test_should_still_find_none_of_its_pages_stale_since_the_settings_are_no_part_of_an_engine_s_identity(
            self, book_whose_settings_changed: BookWhoseSettingsChanged
        ) -> None:
            assert book_whose_settings_changed.readings_once_changed["stale_pages"] == 0


class TestABookReadByTwoEngines:
    class TestWhenItIsRead:
        def test_should_count_the_pages_of_each_engine_and_say_which_is_the_current_one(
            self, book_read_by_two_engines: BookReadByTwoEngines
        ) -> None:
            assert book_read_by_two_engines.document["readings"]["engines"] == [
                {"engine": FAKE_ENGINE_JSON, "pages": len(FIRST_ENGINE_PAGE_NUMBERS), "current": False},
                {"engine": SECOND_ENGINE_JSON, "pages": len(SECOND_ENGINE_PAGE_NUMBERS), "current": True},
            ]

        def test_should_name_the_engine_that_reads_pages_now(
            self, book_read_by_two_engines: BookReadByTwoEngines
        ) -> None:
            assert book_read_by_two_engines.document["readings"]["current_engine"] == SECOND_ENGINE_JSON

        def test_should_count_as_stale_the_pages_that_the_other_engine_read(
            self, book_read_by_two_engines: BookReadByTwoEngines
        ) -> None:
            assert book_read_by_two_engines.document["readings"]["stale_pages"] == len(FIRST_ENGINE_PAGE_NUMBERS)

        def test_should_offer_to_re_read_the_pages_that_the_other_engine_read(
            self, book_read_by_two_engines: BookReadByTwoEngines
        ) -> None:
            assert book_read_by_two_engines.document["readings"]["rereadable_pages"] == len(FIRST_ENGINE_PAGE_NUMBERS)

        def test_should_give_each_page_the_engine_of_its_current_reading(
            self, book_read_by_two_engines: BookReadByTwoEngines
        ) -> None:
            assert [page["reading_engine"] for page in book_read_by_two_engines.document["pages"]] == [
                FAKE_ENGINE_JSON
            ] * len(FIRST_ENGINE_PAGE_NUMBERS) + [SECOND_ENGINE_JSON] * len(SECOND_ENGINE_PAGE_NUMBERS)

    class TestWhenItsOrderIsSetThenCleared:
        def test_should_answer_both_with_the_readings_of_its_pages_as_the_book_gives_them(
            self, book_read_by_two_engines: BookReadByTwoEngines
        ) -> None:
            readings = book_read_by_two_engines.document["readings"]
            assert (
                book_read_by_two_engines.readings_of_the_order_set,
                book_read_by_two_engines.readings_of_the_order_cleared,
            ) == (readings, readings)

    class TestWhenTheSandboxDeclaresAHostileIdentity:
        def test_should_name_the_current_engine_only_with_short_identifiers_of_plain_characters(
            self, book_read_by_two_engines: BookReadByTwoEngines
        ) -> None:
            assert book_read_by_two_engines.readings_under_a_hostile_health["current_engine"] == (
                CLEANED_HOSTILE_ENGINE_JSON
            )

    class TestWhenTheEngineOfOneOfItsReadingsIsUnknown:
        def test_should_give_that_page_an_engine_that_names_nothing(
            self, book_read_by_two_engines: BookReadByTwoEngines
        ) -> None:
            pages = book_read_by_two_engines.document_once_a_reading_names_nothing["pages"]
            assert pages[0]["reading_engine"] == ENGINE_THAT_NAMES_NOTHING_JSON

        def test_should_count_that_page_on_an_entry_of_its_own_that_is_not_the_current_engine(
            self, book_read_by_two_engines: BookReadByTwoEngines
        ) -> None:
            readings = book_read_by_two_engines.document_once_a_reading_names_nothing["readings"]
            assert readings["engines"] == [
                {
                    "engine": FAKE_ENGINE_JSON,
                    "pages": FIRST_ENGINE_PAGE_COUNT_ONCE_ONE_IS_FORGOTTEN,
                    "current": False,
                },
                {"engine": SECOND_ENGINE_JSON, "pages": len(SECOND_ENGINE_PAGE_NUMBERS), "current": True},
                {"engine": ENGINE_THAT_NAMES_NOTHING_JSON, "pages": FORGOTTEN_ENGINE_PAGE_COUNT, "current": False},
            ]

        def test_should_count_that_page_as_stale(self, book_read_by_two_engines: BookReadByTwoEngines) -> None:
            readings = book_read_by_two_engines.document_once_a_reading_names_nothing["readings"]
            assert readings["stale_pages"] == len(FIRST_ENGINE_PAGE_NUMBERS)

        class TestWhenTheSandboxStops:
            def test_should_still_count_the_pages_of_each_engine_without_saying_which_is_current(
                self, book_read_by_two_engines: BookReadByTwoEngines
            ) -> None:
                assert book_read_by_two_engines.readings_once_the_sandbox_stopped["engines"] == [
                    {
                        "engine": FAKE_ENGINE_JSON,
                        "pages": FIRST_ENGINE_PAGE_COUNT_ONCE_ONE_IS_FORGOTTEN,
                        "current": None,
                    },
                    {"engine": SECOND_ENGINE_JSON, "pages": len(SECOND_ENGINE_PAGE_NUMBERS), "current": None},
                    {"engine": ENGINE_THAT_NAMES_NOTHING_JSON, "pages": FORGOTTEN_ENGINE_PAGE_COUNT, "current": None},
                ]

            def test_should_give_the_current_engine_and_the_count_of_stale_pages_as_unknown_rather_than_zero(
                self, book_read_by_two_engines: BookReadByTwoEngines
            ) -> None:
                readings = book_read_by_two_engines.readings_once_the_sandbox_stopped
                assert (readings["current_engine"], readings["stale_pages"]) == (None, None)

            def test_should_give_the_count_of_pages_to_re_read_as_unknown_rather_than_zero(
                self, book_read_by_two_engines: BookReadByTwoEngines
            ) -> None:
                assert book_read_by_two_engines.readings_once_the_sandbox_stopped["rereadable_pages"] is None


class TestABookWhoseSandboxIsSlowToAnswerItsHealth:
    class TestWhenItIsReadAndItsOrderSetThenCleared:
        def test_should_answer_each_with_the_counts_once_the_deadline_passes_and_the_current_engine_unknown(
            self, book_of_a_slow_sandbox: BookOfASlowSandbox
        ) -> None:
            assert (
                book_of_a_slow_sandbox.readings_of_the_book,
                book_of_a_slow_sandbox.readings_of_the_order_set,
                book_of_a_slow_sandbox.readings_of_the_order_cleared,
            ) == (READINGS_WHILE_THE_CURRENT_ENGINE_IS_UNKNOWN,) * 3
