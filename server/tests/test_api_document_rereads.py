"""The re-read of a book's stale pages, through the HTTP API, with the real app, the OCR loop and the fake sandbox on a
Unix socket, whose parses a test holds, fails or refuses, and whose engine a test changes."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from scanmylib.config import Settings
from scanmylib.devtools.fake_ocr import FakeOcrServer
from support import (
    AUTH,
    PENDING_REREAD_STATES,
    Answer,
    build_client,
    capture_answer,
    create_document,
    has_pending_reread,
    new_id,
    page_image,
    preparing_settings,
    read_until,
    running_api,
    serving_fake_ocr,
    upload,
    wait_for,
    wait_until_processed,
)

FIRST_ENGINE_JSON = {"name": "fake-ocr", "model": "FakeOCR", "pipeline_version": "0"}
SECOND_MODEL = "FakeOCR-2"
SECOND_PIPELINE_VERSION = "1"
SECOND_ENGINE_JSON = {"name": "fake-ocr", "model": SECOND_MODEL, "pipeline_version": SECOND_PIPELINE_VERSION}
REFUSAL_STATUS = 415
#: A failure that the OCR loop tries again.
FAILURE_STATUS = 500
QUARTER_TURN_DEGREES = 90
STALE_PAGE_NUMBER = 1
EXCLUDED_PAGE_NUMBER = 2
DUPLICATED_PAGE_NUMBER = 3
KEPT_PAGE_NUMBER = 4
PAGE_IN_ERROR_NUMBER = 5
CURRENT_PAGE_NUMBER = 6
FRESH_SCAN_PAGE_NUMBER = 9
BOOK_PAGE_NUMBERS = (1, 2, 3)
PAGE_NUMBERS_IN_UPLOAD_ORDER = (4, 2, 5, 1, 3)
HELD_OWN_REREAD_PAGE_NUMBER = 2
WAITING_OWN_REREAD_PAGE_NUMBER = 3
LAUNCHED_PAGE_NUMBER = 1
JOINED_PAGE_NUMBERS = (HELD_OWN_REREAD_PAGE_NUMBER, WAITING_OWN_REREAD_PAGE_NUMBER)
FOLLOWED_PAGE_NUMBERS = (1, 2, 3, 4, 5)
FAILING_PAGE_NUMBER = 1
LAST_PAGE_NUMBER = 5
OWN_REREAD_DURING_A_PAUSE_PAGE_NUMBER = 2
HEALTH_THAT_NAMES_NO_ENGINE = json.dumps({"status": "ok", "engine": {"state": "ready"}}).encode()
PAGE_STATE_QUERY = (
    "SELECT id, reading_id, rotation, manual_number, excluded, position, kept_at, kept_reading_id"
    " FROM pages WHERE document_id = ?"
)
RESTORE_POINT_PAGE_QUERY = (
    "SELECT page_id, reading_id, rotation, manual_number, excluded, position, kept_at, kept_reading_id"
    " FROM restore_point_pages WHERE restore_point_id = ?"
)
CURRENT_READING_SIZES_QUERY = (
    "SELECT p.id, SUM(f.size_bytes) FROM pages p JOIN reading_files f ON f.reading_id = p.reading_id"
    " WHERE p.document_id = ? GROUP BY p.id"
)
READING_SIZES_OF_A_MODEL_QUERY = (
    "SELECT SUM(f.size_bytes) FROM readings r JOIN reading_files f ON f.reading_id = r.id"
    " WHERE r.engine_model = ? GROUP BY r.id"
)
#: What the fake OCR declares as the time it spent on each page.
FAKE_SECONDS_PER_PAGE = 0.01
UNDER_WAY_ANSWER = Answer(409, {"detail": "a re-read of this book is under way"})
UNKNOWN_ENGINE_ANSWER = Answer(
    409, {"detail": "the OCR engine cannot be reached, or names no engine to re-read the book with"}
)
NO_REREAD_UNDER_WAY_ANSWER = Answer(409, {"detail": "no re-read of this book is under way"})
UNKNOWN_DOCUMENT_ANSWER = Answer(404, {"detail": "document not found"})
#: The actions on a re-read under way, each a route of its own.
REREAD_ACTIONS = ("pause", "resume", "cancel")
OCR_LOOP_LOGGER = "scanmylib.application.ocr_loop"
APP_LOGGER = "scanmylib.app"
#: The count of interrupted re-reads that wait again, in the line that the api logs at its start.
WAITING_AGAIN_PATTERN = re.compile(r"(\d+) interrupted re-read\(s\) waiting again")
#: Where no re-read is under way, the one an action names changes nothing.
ANY_REREAD_ID = 1
OTHER_REREAD_UNDER_WAY_ANSWER = Answer(409, {"detail": "another re-read of this book is under way"})
MALFORMED_BODY_STATUS = 422
#: The bodies that name no re-read an action could act on, each under its row's name; `None` sends no body at all.
MALFORMED_REREAD_ACTION_BODIES: dict[str, dict[str, object] | None] = {
    "no body": None,
    "an empty body": {},
    "a re-read id of zero": {"reread_id": 0},
    "a null re-read id": {"reread_id": None},
    "a re-read id that is no number": {"reread_id": "first"},
    "a fractional re-read id": {"reread_id": 1.5},
}


class MessageRecorder(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


@contextmanager
def recording_messages(logger_name: str) -> Iterator[list[str]]:
    logger = logging.getLogger(logger_name)
    recorder = MessageRecorder()
    level = logger.level
    logger.addHandler(recorder)
    logger.setLevel(logging.INFO)
    try:
        yield recorder.messages
    finally:
        logger.removeHandler(recorder)
        logger.setLevel(level)


def measure_page_height(page_number: int) -> int:
    return 1000 + page_number


def read_document(client: TestClient, document_id: str) -> dict[str, Any]:
    document: dict[str, Any] = client.get(f"/api/documents/{document_id}", headers=AUTH).json()
    return document


def list_documents_in_order(client: TestClient) -> list[tuple[str, str]]:
    documents = client.get("/api/documents", headers=AUTH).json()["documents"]
    return [(document["id"], document["updated_at"]) for document in documents]


def upload_and_read(client: TestClient, document_id: str, page_number: int) -> str:
    page_id: str = upload(client, document_id, page_image(page_number)).json()["id"]
    wait_until_processed(client, document_id)
    return page_id


def switch_to_the_second_engine(fake_ocr: FakeOcrServer) -> None:
    fake_ocr.model, fake_ocr.pipeline_version = SECOND_MODEL, SECOND_PIPELINE_VERSION


def launch(client: TestClient, document_id: str, engine: dict[str, Any], *, include_kept: bool = False) -> Answer:
    return capture_answer(
        client.post(
            f"/api/documents/{document_id}/reread",
            json={"engine": engine, "include_kept": include_kept},
            headers=AUTH,
        )
    )


def launch_and_read_its_id(client: TestClient, document_id: str, engine: dict[str, Any]) -> int:
    reread_id: int = launch(client, document_id, engine).body["reread"]["id"]
    return reread_id


def act_on_the_reread(client: TestClient, document_id: str, action: str, reread_id: int) -> Answer:
    return capture_answer(
        client.post(f"/api/documents/{document_id}/reread/{action}", json={"reread_id": reread_id}, headers=AUTH)
    )


def send_reread_action_body(client: TestClient, document_id: str, action: str, body: dict[str, object] | None) -> int:
    return client.post(f"/api/documents/{document_id}/reread/{action}", json=body, headers=AUTH).status_code


def preview(client: TestClient, document_id: str) -> Answer:
    return capture_answer(client.get(f"/api/documents/{document_id}/reread-preview", headers=AUTH))


def read_again_and_keep_on_its_first_reading(client: TestClient, document_id: str, page_id: str) -> None:
    """Choosing the current reading keeps nothing, so the page is kept on the reading that its re-read replaced."""
    client.post(f"/api/pages/{page_id}/reprocess", headers=AUTH).raise_for_status()
    wait_until_processed(client, document_id)
    reading_id = client.get(f"/api/pages/{page_id}/readings", headers=AUTH).json()["readings"][0]["id"]
    client.put(
        f"/api/pages/{page_id}/current-reading", json={"reading_id": reading_id}, headers=AUTH
    ).raise_for_status()


def wait_until_the_sandbox_holds_a_parse(fake_ocr: FakeOcrServer, *, after: int) -> None:
    wait_for(lambda: len(fake_ocr.requests) > after)


def list_request_heights(fake_ocr: FakeOcrServer, *, after: int) -> list[int]:
    return [request["height"] for request in fake_ocr.requests[after:]]


def map_rereads(document: dict[str, Any]) -> dict[str, dict[str, Any] | None]:
    return {page["id"]: page["reread"] for page in document["pages"]}


def map_reading_engines(document: dict[str, Any]) -> dict[str, dict[str, Any] | None]:
    return {page["id"]: page["reading_engine"] for page in document["pages"]}


def read_database_rows(settings: Settings, query: str, parameters: tuple[object, ...]) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(settings.db_path)) as connection:
        return connection.execute(query, parameters).fetchall()


def read_page_states(settings: Settings, document_id: str) -> dict[object, tuple[object, ...]]:
    rows = read_database_rows(settings, PAGE_STATE_QUERY, (document_id,))
    return {row[0]: row[1:] for row in rows}


def read_restore_points(settings: Settings, document_id: str) -> list[dict[object, tuple[object, ...]]]:
    point_ids = read_database_rows(
        settings, "SELECT id FROM restore_points WHERE document_id = ? ORDER BY id", (document_id,)
    )
    return [
        {row[0]: row[1:] for row in read_database_rows(settings, RESTORE_POINT_PAGE_QUERY, (point_id,))}
        for (point_id,) in point_ids
    ]


def read_requests(settings: Settings) -> dict[object, tuple[object, ...]]:
    rows = read_database_rows(settings, "SELECT page_id, state, attempts, document_reread_id FROM rereads", ())
    return {row[0]: row[1:] for row in rows}


def read_current_reading_sizes(settings: Settings, document_id: str) -> dict[object, int]:
    rows = read_database_rows(settings, CURRENT_READING_SIZES_QUERY, (document_id,))
    return {row[0]: int(str(row[1])) for row in rows}


def read_reading_sizes_of_the_model(settings: Settings, model: str) -> list[int]:
    return [int(str(row[0])) for row in read_database_rows(settings, READING_SIZES_OF_A_MODEL_QUERY, (model,))]


def read_started_at(settings: Settings, document_id: str) -> object:
    ((started_at,),) = read_database_rows(
        settings, "SELECT started_at FROM document_rereads WHERE document_id = ?", (document_id,)
    )
    return started_at


def read_until_done(client: TestClient, document_id: str, done_count: int) -> dict[str, Any]:
    return read_until(
        lambda: read_document(client, document_id),
        lambda document: document["reread"] is not None and document["reread"]["done_count"] == done_count,
    )


def read_document_reread_ids(settings: Settings, document_id: str) -> list[object]:
    rows = read_database_rows(settings, "SELECT id FROM document_rereads WHERE document_id = ?", (document_id,))
    return [row[0] for row in rows]


@dataclass(frozen=True)
class LaunchedReread:
    page_ids: dict[str, str]
    duplicate_page_ids: tuple[str, str]
    rereadable_pages_before: int | None
    answer: Answer
    rereads_once_launched: dict[str, dict[str, Any] | None]
    page_states_before: dict[object, tuple[object, ...]]
    restore_points_while_the_first_page_is_read: list[dict[object, tuple[object, ...]]]
    second_launch_answer: Answer
    heights_read_once_released: list[int]
    reading_engines_once_over: dict[str, dict[str, Any] | None]
    rereads_once_over: dict[str, dict[str, Any] | None]


@pytest.fixture(scope="module")
def launched_reread(tmp_path_factory: pytest.TempPathFactory) -> LaunchedReread:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client, fake_ocr = api.client, api.fake_ocr
        document_id = create_document(client, "Example Book", kind="book")
        page_ids = {
            "stale": upload_and_read(client, document_id, STALE_PAGE_NUMBER),
            "excluded": upload_and_read(client, document_id, EXCLUDED_PAGE_NUMBER),
            "kept": upload_and_read(client, document_id, KEPT_PAGE_NUMBER),
            "in error": upload_and_read(client, document_id, PAGE_IN_ERROR_NUMBER),
        }
        duplicate_page_ids = (
            upload_and_read(client, document_id, DUPLICATED_PAGE_NUMBER),
            upload_and_read(client, document_id, DUPLICATED_PAGE_NUMBER),
        )
        client.patch(f"/api/pages/{page_ids['excluded']}", json={"excluded": True}, headers=AUTH).raise_for_status()
        read_again_and_keep_on_its_first_reading(client, document_id, page_ids["kept"])
        fake_ocr.fail_next(REFUSAL_STATUS)
        client.patch(
            f"/api/pages/{page_ids['in error']}", json={"rotation": QUARTER_TURN_DEGREES}, headers=AUTH
        ).raise_for_status()
        wait_until_processed(client, document_id)
        switch_to_the_second_engine(fake_ocr)
        page_ids["current"] = upload_and_read(client, document_id, CURRENT_PAGE_NUMBER)
        other_document_id = create_document(client, "Another Example Book", kind="book")
        upload_and_read(client, other_document_id, STALE_PAGE_NUMBER)
        page_states_before = read_page_states(api.settings, document_id)
        rereadable_pages_before = read_document(client, document_id)["readings"]["rereadable_pages"]
        reading_count_before = len(fake_ocr.requests)
        fake_ocr.parses_released.clear()
        try:
            answer = launch(client, document_id, SECOND_ENGINE_JSON)
            wait_until_the_sandbox_holds_a_parse(fake_ocr, after=reading_count_before)
            rereads_once_launched = map_rereads(read_document(client, document_id))
            restore_points = read_restore_points(api.settings, document_id)
            second_launch_answer = launch(client, document_id, SECOND_ENGINE_JSON)
            upload(client, other_document_id, page_image(FRESH_SCAN_PAGE_NUMBER)).raise_for_status()
        finally:
            fake_ocr.parses_released.set()
        wait_until_processed(client, other_document_id)
        document_once_over = wait_until_processed(client, document_id)
        return LaunchedReread(
            page_ids=page_ids,
            duplicate_page_ids=duplicate_page_ids,
            rereadable_pages_before=rereadable_pages_before,
            answer=answer,
            rereads_once_launched=rereads_once_launched,
            page_states_before=page_states_before,
            restore_points_while_the_first_page_is_read=restore_points,
            second_launch_answer=second_launch_answer,
            heights_read_once_released=list_request_heights(fake_ocr, after=reading_count_before),
            reading_engines_once_over=map_reading_engines(document_once_over),
            rereads_once_over=map_rereads(document_once_over),
        )


@dataclass(frozen=True)
class LibraryOrder:
    documents_before: list[tuple[str, str]]
    documents_once_over: list[tuple[str, str]]


@pytest.fixture(scope="module")
def library_order(tmp_path_factory: pytest.TempPathFactory) -> LibraryOrder:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client = api.client
        older_document_id = create_document(client, "Example Book", kind="book")
        upload_and_read(client, older_document_id, STALE_PAGE_NUMBER)
        newer_document_id = create_document(client, "Another Example Book", kind="book")
        upload_and_read(client, newer_document_id, STALE_PAGE_NUMBER)
        documents_before = list_documents_in_order(client)
        switch_to_the_second_engine(api.fake_ocr)
        launch(client, older_document_id, SECOND_ENGINE_JSON)
        wait_until_processed(client, older_document_id)
        return LibraryOrder(documents_before=documents_before, documents_once_over=list_documents_in_order(client))


@dataclass(frozen=True)
class RereadInReadingOrder:
    page_numbers_in_reading_order: list[int]
    heights_read: list[int]


@pytest.fixture(scope="module")
def reread_in_reading_order(tmp_path_factory: pytest.TempPathFactory) -> RereadInReadingOrder:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client, fake_ocr = api.client, api.fake_ocr
        document_id = create_document(client, kind="book")
        for number in PAGE_NUMBERS_IN_UPLOAD_ORDER:
            upload_and_read(client, document_id, number)
        pages = read_document(client, document_id)["pages"]
        switch_to_the_second_engine(fake_ocr)
        reading_count_before = len(fake_ocr.requests)
        launch(client, document_id, SECOND_ENGINE_JSON)
        wait_until_processed(client, document_id)
        return RereadInReadingOrder(
            page_numbers_in_reading_order=[page["number"] for page in pages],
            heights_read=list_request_heights(fake_ocr, after=reading_count_before),
        )


@dataclass(frozen=True)
class RereadOfKeptPages:
    kept_page_once_over: dict[str, Any]


@pytest.fixture(scope="module")
def reread_of_kept_pages(tmp_path_factory: pytest.TempPathFactory) -> RereadOfKeptPages:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client = api.client
        document_id = create_document(client, kind="book")
        upload_and_read(client, document_id, STALE_PAGE_NUMBER)
        kept_page_id = upload_and_read(client, document_id, KEPT_PAGE_NUMBER)
        read_again_and_keep_on_its_first_reading(client, document_id, kept_page_id)
        switch_to_the_second_engine(api.fake_ocr)
        launch(client, document_id, SECOND_ENGINE_JSON, include_kept=True)
        wait_until_processed(client, document_id)
        kept_page_once_over: dict[str, Any] = client.get(f"/api/pages/{kept_page_id}", headers=AUTH).json()
        return RereadOfKeptPages(kept_page_once_over=kept_page_once_over)


@dataclass(frozen=True)
class RereadJoinedByOwnRequests:
    page_ids: dict[int, str]
    requests_before: dict[object, tuple[object, ...]]
    requests_once_launched: dict[object, tuple[object, ...]]
    reread_once_the_joined_pages_landed: dict[str, Any] | None
    document_reread_ids: list[object]
    heights_read_once_released: list[int]


@pytest.fixture(scope="module")
def reread_joined_by_own_requests(tmp_path_factory: pytest.TempPathFactory) -> RereadJoinedByOwnRequests:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client, fake_ocr = api.client, api.fake_ocr
        document_id = create_document(client, kind="book")
        page_ids = {number: upload_and_read(client, document_id, number) for number in BOOK_PAGE_NUMBERS}
        switch_to_the_second_engine(fake_ocr)
        reading_count_before = len(fake_ocr.requests)
        fake_ocr.parses_released.clear()
        try:
            client.post(f"/api/pages/{page_ids[HELD_OWN_REREAD_PAGE_NUMBER]}/reprocess", headers=AUTH)
            wait_until_the_sandbox_holds_a_parse(fake_ocr, after=reading_count_before)
            client.post(f"/api/pages/{page_ids[WAITING_OWN_REREAD_PAGE_NUMBER]}/reprocess", headers=AUTH)
            requests_before = read_requests(api.settings)
            launch(client, document_id, SECOND_ENGINE_JSON)
            requests_once_launched = read_requests(api.settings)
            fake_ocr.hold_parses_of_heights([measure_page_height(LAUNCHED_PAGE_NUMBER)])
            fake_ocr.parses_released.set()
            reread_once_the_joined_pages_landed = read_until_done(client, document_id, len(JOINED_PAGE_NUMBERS))[
                "reread"
            ]
        finally:
            fake_ocr.parses_released.set()
            fake_ocr.hold_parses_of_heights([])
        wait_until_processed(client, document_id)
        return RereadJoinedByOwnRequests(
            page_ids=page_ids,
            requests_before=requests_before,
            requests_once_launched=requests_once_launched,
            reread_once_the_joined_pages_landed=reread_once_the_joined_pages_landed,
            document_reread_ids=read_document_reread_ids(api.settings, document_id),
            heights_read_once_released=list_request_heights(fake_ocr, after=reading_count_before),
        )


@dataclass(frozen=True)
class BookReadWhileItsLastPageLands:
    document: dict[str, Any]


@pytest.fixture(scope="module")
def book_read_while_its_last_page_lands(tmp_path_factory: pytest.TempPathFactory) -> BookReadWhileItsLastPageLands:
    """The book is read while the answer of the sandbox's health is held, and its last page lands meanwhile."""
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client, fake_ocr = api.client, api.fake_ocr
        document_id = create_document(client, kind="book")
        for number in BOOK_PAGE_NUMBERS:
            upload_and_read(client, document_id, number)
        switch_to_the_second_engine(fake_ocr)
        fake_ocr.hold_parses_of_heights([measure_page_height(BOOK_PAGE_NUMBERS[-1])])
        try:
            launch(client, document_id, SECOND_ENGINE_JSON)
            read_until_done(client, document_id, len(BOOK_PAGE_NUMBERS) - 1)
            health_request_count = fake_ocr.health_requests
            fake_ocr.health_released.clear()
            with ThreadPoolExecutor(max_workers=1) as executor:
                reading = executor.submit(read_document, client, document_id)
                wait_for(lambda: fake_ocr.health_requests > health_request_count)
                fake_ocr.hold_parses_of_heights([])
                wait_for(lambda: read_requests(api.settings) == {})
                fake_ocr.health_released.set()
                document = reading.result()
        finally:
            fake_ocr.health_released.set()
            fake_ocr.hold_parses_of_heights([])
        return BookReadWhileItsLastPageLands(document=document)


def count_pending_pages(document: dict[str, Any]) -> int:
    return sum(1 for page in document["pages"] if has_pending_reread(page))


def count_pending_pages_of_the_reread(document: dict[str, Any]) -> int:
    reread = document["reread"]
    return 0 if reread is None else reread["page_count"] - reread["done_count"]


@dataclass(frozen=True)
class FollowedReread:
    reread_id: object
    started_at: object
    reread_once_launched: dict[str, Any] | None
    reread_while_the_last_page_is_read: dict[str, Any] | None
    failing_page_while_the_last_page_is_read: dict[str, Any]
    reread_once_over: dict[str, Any] | None


@pytest.fixture(scope="module")
def followed_reread(tmp_path_factory: pytest.TempPathFactory) -> FollowedReread:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client, fake_ocr = api.client, api.fake_ocr
        document_id = create_document(client, kind="book")
        page_ids = {number: upload_and_read(client, document_id, number) for number in FOLLOWED_PAGE_NUMBERS}
        switch_to_the_second_engine(fake_ocr)
        fake_ocr.fail_next(REFUSAL_STATUS)
        fake_ocr.hold_parses_of_heights([measure_page_height(FAILING_PAGE_NUMBER)])
        try:
            reread_once_launched = launch(client, document_id, SECOND_ENGINE_JSON).body["reread"]
            fake_ocr.hold_parses_of_heights([measure_page_height(LAST_PAGE_NUMBER)])
            document = read_until_done(client, document_id, len(FOLLOWED_PAGE_NUMBERS) - 1)
        finally:
            fake_ocr.hold_parses_of_heights([])
        failing_page_id = page_ids[FAILING_PAGE_NUMBER]
        return FollowedReread(
            reread_id=read_document_reread_ids(api.settings, document_id)[0],
            started_at=read_started_at(api.settings, document_id),
            reread_once_launched=reread_once_launched,
            reread_while_the_last_page_is_read=document["reread"],
            failing_page_while_the_last_page_is_read=next(
                page for page in document["pages"] if page["id"] == failing_page_id
            ),
            reread_once_over=wait_until_processed(client, document_id)["reread"],
        )


@dataclass(frozen=True)
class RereadEstimatedAtItsLaunch:
    reread_once_launched: dict[str, Any] | None


@pytest.fixture(scope="module")
def reread_estimated_at_its_launch(tmp_path_factory: pytest.TempPathFactory) -> RereadEstimatedAtItsLaunch:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client, fake_ocr = api.client, api.fake_ocr
        document_id = create_document(client, "Example Book", kind="book")
        for number in BOOK_PAGE_NUMBERS:
            upload_and_read(client, document_id, number)
        switch_to_the_second_engine(fake_ocr)
        other_document_id = create_document(client, "Another Example Book", kind="book")
        for number in BOOK_PAGE_NUMBERS:
            upload_and_read(client, other_document_id, number)
        fake_ocr.hold_parses_of_heights([measure_page_height(BOOK_PAGE_NUMBERS[0])])
        try:
            reread_once_launched = launch(client, document_id, SECOND_ENGINE_JSON).body["reread"]
        finally:
            fake_ocr.hold_parses_of_heights([])
        wait_until_processed(client, document_id)
        return RereadEstimatedAtItsLaunch(reread_once_launched=reread_once_launched)


@dataclass(frozen=True)
class RestartedReread:
    rereads_at_the_stop: dict[str, dict[str, Any] | None]
    heights_read_after_the_restart: list[int]
    rereads_after_the_restart: dict[str, dict[str, Any] | None]


@pytest.fixture(scope="module")
def restarted_reread(tmp_path_factory: pytest.TempPathFactory) -> RestartedReread:
    directory: Path = tmp_path_factory.mktemp("api")
    with running_api(directory) as api:
        document_id = create_document(api.client, kind="book")
        for number in BOOK_PAGE_NUMBERS:
            upload_and_read(api.client, document_id, number)
        switch_to_the_second_engine(api.fake_ocr)
        api.fake_ocr.unavailable = True
        launch(api.client, document_id, SECOND_ENGINE_JSON)
        rereads_at_the_stop = map_rereads(read_document(api.client, document_id))
    with running_api(directory) as api:
        document = wait_until_processed(api.client, document_id)
        return RestartedReread(
            rereads_at_the_stop=rereads_at_the_stop,
            heights_read_after_the_restart=list_request_heights(api.fake_ocr, after=0),
            rereads_after_the_restart=map_rereads(document),
        )


@dataclass(frozen=True)
class PausedReread:
    pause_answer: Answer
    second_pause_answer: Answer
    reread_once_the_page_being_read_landed: dict[str, Any] | None
    heights_read_while_paused: list[int]
    resume_answer: Answer
    heights_read_once_resumed: list[int]


@pytest.fixture(scope="module")
def paused_reread(tmp_path_factory: pytest.TempPathFactory) -> PausedReread:
    """The scan uploaded into another book while the re-read is paused is read through the same loop: once it is read,
    the loop has taken its turn after the page that was being read, so that a page of the paused re-read read then
    would show."""
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client, fake_ocr = api.client, api.fake_ocr
        document_id = create_document(client, kind="book")
        for number in BOOK_PAGE_NUMBERS:
            upload_and_read(client, document_id, number)
        other_document_id = create_document(client, "Another Example Book", kind="book")
        switch_to_the_second_engine(fake_ocr)
        reading_count_before = len(fake_ocr.requests)
        fake_ocr.hold_parses_of_heights([measure_page_height(BOOK_PAGE_NUMBERS[0])])
        try:
            reread_id = launch_and_read_its_id(client, document_id, SECOND_ENGINE_JSON)
            wait_until_the_sandbox_holds_a_parse(fake_ocr, after=reading_count_before)
            pause_answer = act_on_the_reread(client, document_id, "pause", reread_id)
            second_pause_answer = act_on_the_reread(client, document_id, "pause", reread_id)
        finally:
            fake_ocr.hold_parses_of_heights([])
        reread_once_the_page_being_read_landed = read_until_done(client, document_id, 1)["reread"]
        upload_and_read(client, other_document_id, FRESH_SCAN_PAGE_NUMBER)
        heights_read_while_paused = list_request_heights(fake_ocr, after=reading_count_before)
        resume_answer = act_on_the_reread(client, document_id, "resume", reread_id)
        wait_until_processed(client, document_id)
        return PausedReread(
            pause_answer=pause_answer,
            second_pause_answer=second_pause_answer,
            reread_once_the_page_being_read_landed=reread_once_the_page_being_read_landed,
            heights_read_while_paused=heights_read_while_paused,
            resume_answer=resume_answer,
            heights_read_once_resumed=list_request_heights(
                fake_ocr, after=reading_count_before + len(heights_read_while_paused)
            ),
        )


@dataclass(frozen=True)
class PageRereadDuringAPause:
    reread_id: object
    page_reread_before: dict[str, Any] | None
    page_reread_once_asked: dict[str, Any] | None
    heights_read_while_paused: list[int]


@pytest.fixture(scope="module")
def page_reread_during_a_pause(tmp_path_factory: pytest.TempPathFactory) -> PageRereadDuringAPause:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client, fake_ocr = api.client, api.fake_ocr
        document_id = create_document(client, kind="book")
        page_ids = {number: upload_and_read(client, document_id, number) for number in BOOK_PAGE_NUMBERS}
        switch_to_the_second_engine(fake_ocr)
        reading_count_before = len(fake_ocr.requests)
        fake_ocr.hold_parses_of_heights([measure_page_height(BOOK_PAGE_NUMBERS[0])])
        try:
            reread_id = launch_and_read_its_id(client, document_id, SECOND_ENGINE_JSON)
            wait_until_the_sandbox_holds_a_parse(fake_ocr, after=reading_count_before)
            act_on_the_reread(client, document_id, "pause", reread_id)
        finally:
            fake_ocr.hold_parses_of_heights([])
        read_until_done(client, document_id, 1)
        reading_count_while_paused = len(fake_ocr.requests)
        page_id = page_ids[OWN_REREAD_DURING_A_PAUSE_PAGE_NUMBER]
        page_reread_before = map_rereads(read_document(client, document_id))[page_id]
        page_reread_once_asked = capture_answer(client.post(f"/api/pages/{page_id}/reprocess", headers=AUTH)).body[
            "reread"
        ]
        read_until(lambda: read_document(client, document_id), lambda document: map_rereads(document)[page_id] is None)
        heights_read_while_paused = list_request_heights(fake_ocr, after=reading_count_while_paused)
        act_on_the_reread(client, document_id, "resume", reread_id)
        wait_until_processed(client, document_id)
        return PageRereadDuringAPause(
            reread_id=read_document_reread_ids(api.settings, document_id)[0],
            page_reread_before=page_reread_before,
            page_reread_once_asked=page_reread_once_asked,
            heights_read_while_paused=heights_read_while_paused,
        )


@dataclass(frozen=True)
class PausedRereadRestarted:
    reread_after_the_restart: dict[str, Any] | None
    heights_read_after_the_restart: list[int]
    heights_read_once_resumed: list[int]


@pytest.fixture(scope="module")
def paused_reread_restarted(tmp_path_factory: pytest.TempPathFactory) -> PausedRereadRestarted:
    directory: Path = tmp_path_factory.mktemp("api")
    with running_api(directory) as api:
        document_id = create_document(api.client, kind="book")
        for number in BOOK_PAGE_NUMBERS:
            upload_and_read(api.client, document_id, number)
        other_document_id = create_document(api.client, "Another Example Book", kind="book")
        switch_to_the_second_engine(api.fake_ocr)
        api.fake_ocr.unavailable = True
        reread_id = launch_and_read_its_id(api.client, document_id, SECOND_ENGINE_JSON)
        act_on_the_reread(api.client, document_id, "pause", reread_id)
    with running_api(directory) as api:
        switch_to_the_second_engine(api.fake_ocr)
        upload_and_read(api.client, other_document_id, FRESH_SCAN_PAGE_NUMBER)
        reread_after_the_restart = read_document(api.client, document_id)["reread"]
        heights_read_after_the_restart = list_request_heights(api.fake_ocr, after=0)
        act_on_the_reread(api.client, document_id, "resume", reread_id)
        wait_until_processed(api.client, document_id)
        return PausedRereadRestarted(
            reread_after_the_restart=reread_after_the_restart,
            heights_read_after_the_restart=heights_read_after_the_restart,
            heights_read_once_resumed=list_request_heights(api.fake_ocr, after=len(heights_read_after_the_restart)),
        )


@dataclass(frozen=True)
class CanceledReread:
    page_ids: dict[int, str]
    cancel_answer: Answer
    reading_engines_once_over: dict[str, dict[str, Any] | None]
    requests_once_over: dict[object, tuple[object, ...]]
    heights_read: list[int]
    answers_once_canceled: dict[str, Answer]


@pytest.fixture(scope="module")
def canceled_reread(tmp_path_factory: pytest.TempPathFactory) -> CanceledReread:
    """Canceled while its second page is read, once its first one landed; the scan uploaded into another book then,
    once read, shows whether the loop read a page of the canceled re-read before it."""
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client, fake_ocr = api.client, api.fake_ocr
        document_id = create_document(client, kind="book")
        page_ids = {number: upload_and_read(client, document_id, number) for number in BOOK_PAGE_NUMBERS}
        other_document_id = create_document(client, "Another Example Book", kind="book")
        switch_to_the_second_engine(fake_ocr)
        reading_count_before = len(fake_ocr.requests)
        held_page_id = page_ids[BOOK_PAGE_NUMBERS[1]]
        fake_ocr.hold_parses_of_heights([measure_page_height(BOOK_PAGE_NUMBERS[1])])
        try:
            reread_id = launch_and_read_its_id(client, document_id, SECOND_ENGINE_JSON)
            wait_until_the_sandbox_holds_a_parse(fake_ocr, after=reading_count_before + 1)
            cancel_answer = act_on_the_reread(client, document_id, "cancel", reread_id)
        finally:
            fake_ocr.hold_parses_of_heights([])
        read_until(
            lambda: read_document(client, document_id),
            lambda document: map_reading_engines(document)[held_page_id] == SECOND_ENGINE_JSON,
        )
        upload_and_read(client, other_document_id, FRESH_SCAN_PAGE_NUMBER)
        return CanceledReread(
            page_ids=page_ids,
            cancel_answer=cancel_answer,
            reading_engines_once_over=map_reading_engines(read_document(client, document_id)),
            requests_once_over=read_requests(api.settings),
            heights_read=list_request_heights(fake_ocr, after=reading_count_before),
            answers_once_canceled={
                action: act_on_the_reread(client, document_id, action, reread_id) for action in REREAD_ACTIONS
            },
        )


@dataclass(frozen=True)
class RereadCanceledWhileItsPageFails:
    failure_messages: list[str]
    reading_engine_once_over: dict[str, Any] | None
    requests_once_over: dict[object, tuple[object, ...]]
    heights_read: list[int]


@pytest.fixture(scope="module")
def reread_canceled_while_its_page_fails(tmp_path_factory: pytest.TempPathFactory) -> RereadCanceledWhileItsPageFails:
    with recording_messages(OCR_LOOP_LOGGER) as loop_messages, running_api(tmp_path_factory.mktemp("api")) as api:
        client, fake_ocr = api.client, api.fake_ocr
        document_id = create_document(client, kind="book")
        page_ids = {number: upload_and_read(client, document_id, number) for number in BOOK_PAGE_NUMBERS}
        other_document_id = create_document(client, "Another Example Book", kind="book")
        switch_to_the_second_engine(fake_ocr)
        reading_count_before = len(fake_ocr.requests)
        fake_ocr.fail_next(FAILURE_STATUS)
        fake_ocr.hold_parses_of_heights([measure_page_height(BOOK_PAGE_NUMBERS[0])])
        try:
            reread_id = launch_and_read_its_id(client, document_id, SECOND_ENGINE_JSON)
            wait_until_the_sandbox_holds_a_parse(fake_ocr, after=reading_count_before)
            act_on_the_reread(client, document_id, "cancel", reread_id)
        finally:
            fake_ocr.hold_parses_of_heights([])
        upload_and_read(client, other_document_id, FRESH_SCAN_PAGE_NUMBER)
        return RereadCanceledWhileItsPageFails(
            failure_messages=[message for message in loop_messages if "OCR failed" in message],
            reading_engine_once_over=map_reading_engines(read_document(client, document_id))[
                page_ids[BOOK_PAGE_NUMBERS[0]]
            ],
            requests_once_over=read_requests(api.settings),
            heights_read=list_request_heights(fake_ocr, after=reading_count_before),
        )


@dataclass(frozen=True)
class CanceledRereadRestarted:
    rereads_waiting_again_at_the_restart: list[int]
    reading_engine_after_the_restart: dict[str, Any] | None
    requests_after_the_restart: dict[object, tuple[object, ...]]
    heights_read_after_the_restart: list[int]


@pytest.fixture(scope="module")
def canceled_reread_restarted(tmp_path_factory: pytest.TempPathFactory) -> CanceledRereadRestarted:
    """The api stops while the page of the canceled re-read is read, so that its request, left being read, waits again
    at the next start."""
    directory: Path = tmp_path_factory.mktemp("api")
    with preparing_settings(directory) as settings, serving_fake_ocr(settings.ocr_socket) as fake_ocr:
        try:
            with build_client(settings) as client:
                document_id = create_document(client, kind="book")
                page_ids = {number: upload_and_read(client, document_id, number) for number in BOOK_PAGE_NUMBERS}
                other_document_id = create_document(client, "Another Example Book", kind="book")
                switch_to_the_second_engine(fake_ocr)
                reading_count_before = len(fake_ocr.requests)
                fake_ocr.hold_parses_of_heights([measure_page_height(BOOK_PAGE_NUMBERS[0])])
                reread_id = launch_and_read_its_id(client, document_id, SECOND_ENGINE_JSON)
                wait_until_the_sandbox_holds_a_parse(fake_ocr, after=reading_count_before)
                act_on_the_reread(client, document_id, "cancel", reread_id)
        finally:
            fake_ocr.hold_parses_of_heights([])
    with recording_messages(APP_LOGGER) as app_messages, running_api(directory) as api:
        switch_to_the_second_engine(api.fake_ocr)
        upload_and_read(api.client, other_document_id, FRESH_SCAN_PAGE_NUMBER)
        return CanceledRereadRestarted(
            rereads_waiting_again_at_the_restart=[
                int(match.group(1)) for message in app_messages if (match := WAITING_AGAIN_PATTERN.search(message))
            ],
            reading_engine_after_the_restart=map_reading_engines(read_document(api.client, document_id))[
                page_ids[BOOK_PAGE_NUMBERS[0]]
            ],
            requests_after_the_restart=read_requests(api.settings),
            heights_read_after_the_restart=list_request_heights(api.fake_ocr, after=0),
        )


@dataclass(frozen=True)
class RefusedRereadActions:
    on_a_book_without_a_reread_under_way: dict[str, Answer]
    on_an_unknown_book: dict[str, Answer]


@pytest.fixture(scope="module")
def refused_reread_actions(tmp_path_factory: pytest.TempPathFactory) -> RefusedRereadActions:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        document_id = create_document(api.client, kind="book")
        upload_and_read(api.client, document_id, STALE_PAGE_NUMBER)
        unknown_document_id = new_id()
        return RefusedRereadActions(
            on_a_book_without_a_reread_under_way={
                action: act_on_the_reread(api.client, document_id, action, ANY_REREAD_ID) for action in REREAD_ACTIONS
            },
            on_an_unknown_book={
                action: act_on_the_reread(api.client, unknown_document_id, action, ANY_REREAD_ID)
                for action in REREAD_ACTIONS
            },
        )


@dataclass(frozen=True)
class ActionsOnAnEarlierReread:
    later_reread_id: int
    answers: dict[str, Answer]
    later_reread_once_acted_on: dict[str, Any] | None


@pytest.fixture(scope="module")
def actions_on_an_earlier_reread(tmp_path_factory: pytest.TempPathFactory) -> ActionsOnAnEarlierReread:
    """The earlier re-read is canceled and the later one launched, as from another tab, while every page is held, so
    that the later one still runs when a screen that shows the earlier one acts on it."""
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client, fake_ocr = api.client, api.fake_ocr
        document_id = create_document(client, kind="book")
        for number in BOOK_PAGE_NUMBERS:
            upload_and_read(client, document_id, number)
        switch_to_the_second_engine(fake_ocr)
        fake_ocr.hold_parses_of_heights([measure_page_height(number) for number in BOOK_PAGE_NUMBERS])
        try:
            earlier_reread_id = launch_and_read_its_id(client, document_id, SECOND_ENGINE_JSON)
            act_on_the_reread(client, document_id, "cancel", earlier_reread_id)
            later_reread_id = launch_and_read_its_id(client, document_id, SECOND_ENGINE_JSON)
            answers = {
                action: act_on_the_reread(client, document_id, action, earlier_reread_id) for action in REREAD_ACTIONS
            }
            later_reread_once_acted_on = read_document(client, document_id)["reread"]
        finally:
            fake_ocr.hold_parses_of_heights([])
        wait_until_processed(client, document_id)
        return ActionsOnAnEarlierReread(
            later_reread_id=later_reread_id,
            answers=answers,
            later_reread_once_acted_on=later_reread_once_acted_on,
        )


@dataclass(frozen=True)
class ActionsWithMalformedBodies:
    statuses: dict[tuple[str, str], int]
    reread_before: dict[str, Any] | None
    reread_once_acted_on: dict[str, Any] | None


@pytest.fixture(scope="module")
def actions_with_malformed_bodies(tmp_path_factory: pytest.TempPathFactory) -> ActionsWithMalformedBodies:
    """Every page is held, so that the re-read stays as it was launched unless an action changes it."""
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client, fake_ocr = api.client, api.fake_ocr
        document_id = create_document(client, kind="book")
        for number in BOOK_PAGE_NUMBERS:
            upload_and_read(client, document_id, number)
        switch_to_the_second_engine(fake_ocr)
        fake_ocr.hold_parses_of_heights([measure_page_height(number) for number in BOOK_PAGE_NUMBERS])
        try:
            launch(client, document_id, SECOND_ENGINE_JSON)
            reread_before = read_document(client, document_id)["reread"]
            statuses = {
                (action, row): send_reread_action_body(client, document_id, action, body)
                for action in REREAD_ACTIONS
                for row, body in MALFORMED_REREAD_ACTION_BODIES.items()
            }
            reread_once_acted_on = read_document(client, document_id)["reread"]
        finally:
            fake_ocr.hold_parses_of_heights([])
        wait_until_processed(client, document_id)
        return ActionsWithMalformedBodies(
            statuses=statuses,
            reread_before=reread_before,
            reread_once_acted_on=reread_once_acted_on,
        )


@dataclass(frozen=True)
class RefusedLaunches:
    of_an_unknown_document: Answer
    of_a_book_without_a_stale_page: Answer
    toward_an_engine_other_than_the_current_one: Answer
    while_the_sandbox_names_no_engine: Answer
    while_the_sandbox_is_stopped: Answer
    document_reread_ids: list[object]


@pytest.fixture(scope="module")
def refused_launches(tmp_path_factory: pytest.TempPathFactory) -> RefusedLaunches:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client, fake_ocr = api.client, api.fake_ocr
        document_id = create_document(client, kind="book")
        upload_and_read(client, document_id, STALE_PAGE_NUMBER)
        of_a_book_without_a_stale_page = launch(client, document_id, FIRST_ENGINE_JSON)
        switch_to_the_second_engine(fake_ocr)
        of_an_unknown_document = launch(client, new_id(), SECOND_ENGINE_JSON)
        toward_another_engine = launch(client, document_id, FIRST_ENGINE_JSON)
        fake_ocr.status_body = HEALTH_THAT_NAMES_NO_ENGINE
        while_the_sandbox_names_no_engine = launch(client, document_id, SECOND_ENGINE_JSON)
        fake_ocr.status_body = None
        fake_ocr.stop()
        while_the_sandbox_is_stopped = launch(client, document_id, SECOND_ENGINE_JSON)
        return RefusedLaunches(
            of_an_unknown_document=of_an_unknown_document,
            of_a_book_without_a_stale_page=of_a_book_without_a_stale_page,
            toward_an_engine_other_than_the_current_one=toward_another_engine,
            while_the_sandbox_names_no_engine=while_the_sandbox_names_no_engine,
            while_the_sandbox_is_stopped=while_the_sandbox_is_stopped,
            document_reread_ids=read_document_reread_ids(api.settings, document_id),
        )


@dataclass(frozen=True)
class PreviewedReread:
    page_ids: dict[str, str]
    rereadable_pages: int | None
    current_reading_sizes: dict[object, int]
    preview_before_the_engine_read_a_few_pages: Answer
    reading_sizes_of_the_current_engine: list[int]
    preview_once_the_engine_read_a_few_pages: Answer
    preview_of_an_unknown_document: Answer
    preview_while_the_sandbox_names_no_engine: Answer
    preview_while_the_sandbox_is_stopped: Answer


@pytest.fixture(scope="module")
def previewed_reread(tmp_path_factory: pytest.TempPathFactory) -> PreviewedReread:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client, fake_ocr = api.client, api.fake_ocr
        document_id = create_document(client, "Example Book", kind="book")
        page_ids = {
            "stale": upload_and_read(client, document_id, STALE_PAGE_NUMBER),
            "excluded": upload_and_read(client, document_id, EXCLUDED_PAGE_NUMBER),
            "kept": upload_and_read(client, document_id, KEPT_PAGE_NUMBER),
        }
        client.patch(f"/api/pages/{page_ids['excluded']}", json={"excluded": True}, headers=AUTH).raise_for_status()
        read_again_and_keep_on_its_first_reading(client, document_id, page_ids["kept"])
        switch_to_the_second_engine(fake_ocr)
        page_ids["current"] = upload_and_read(client, document_id, CURRENT_PAGE_NUMBER)
        preview_before_the_engine_read_a_few_pages = preview(client, document_id)
        rereadable_pages = read_document(client, document_id)["readings"]["rereadable_pages"]
        other_document_id = create_document(client, "Another Example Book", kind="book")
        for number in BOOK_PAGE_NUMBERS[:2]:
            upload_and_read(client, other_document_id, number)
        preview_once_the_engine_read_a_few_pages = preview(client, document_id)
        reading_sizes_of_the_current_engine = read_reading_sizes_of_the_model(api.settings, SECOND_MODEL)
        current_reading_sizes = read_current_reading_sizes(api.settings, document_id)
        preview_of_an_unknown_document = preview(client, new_id())
        fake_ocr.status_body = HEALTH_THAT_NAMES_NO_ENGINE
        preview_while_the_sandbox_names_no_engine = preview(client, document_id)
        fake_ocr.status_body = None
        fake_ocr.stop()
        return PreviewedReread(
            page_ids=page_ids,
            rereadable_pages=rereadable_pages,
            current_reading_sizes=current_reading_sizes,
            preview_before_the_engine_read_a_few_pages=preview_before_the_engine_read_a_few_pages,
            reading_sizes_of_the_current_engine=reading_sizes_of_the_current_engine,
            preview_once_the_engine_read_a_few_pages=preview_once_the_engine_read_a_few_pages,
            preview_of_an_unknown_document=preview_of_an_unknown_document,
            preview_while_the_sandbox_names_no_engine=preview_while_the_sandbox_names_no_engine,
            preview_while_the_sandbox_is_stopped=preview(client, document_id),
        )


class TestABookReRead:
    class TestWhenItIsPreviewed:
        def test_should_answer_with_the_engine_it_reads_with(self, previewed_reread: PreviewedReread) -> None:
            answer = previewed_reread.preview_before_the_engine_read_a_few_pages
            assert (answer.status, answer.body["engine"]) == (200, SECOND_ENGINE_JSON)

        def test_should_give_the_read_pages_that_another_engine_read_excluded_included_with_the_engine_they_leave(
            self, previewed_reread: PreviewedReread
        ) -> None:
            pages = previewed_reread.preview_before_the_engine_read_a_few_pages.body["pages"]
            assert (pages["engines"], pages["page_count"]) == ([{"engine": FIRST_ENGINE_JSON, "pages": 2}], 2)

        def test_should_give_apart_the_kept_pages_it_leaves_out_so_that_the_owner_can_include_them(
            self, previewed_reread: PreviewedReread
        ) -> None:
            kept_pages = previewed_reread.preview_before_the_engine_read_a_few_pages.body["kept_pages"]
            assert (kept_pages["engines"], kept_pages["page_count"]) == ([{"engine": FIRST_ENGINE_JSON, "pages": 1}], 1)

        def test_should_give_as_many_pages_as_the_book_s_readings_offer_to_re_read(
            self, previewed_reread: PreviewedReread
        ) -> None:
            pages = previewed_reread.preview_before_the_engine_read_a_few_pages.body["pages"]
            assert pages["page_count"] == previewed_reread.rereadable_pages

        class TestWhenTheCurrentEngineHasReadFewerThanThreePages:
            def test_should_give_the_time_as_unknown(self, previewed_reread: PreviewedReread) -> None:
                body = previewed_reread.preview_before_the_engine_read_a_few_pages.body
                assert (
                    body["seconds_per_page"],
                    body["pages"]["estimated_seconds"],
                    body["kept_pages"]["estimated_seconds"],
                ) == (None, None, None)

            def test_should_give_as_disk_space_the_size_of_the_pages_current_readings(
                self, previewed_reread: PreviewedReread
            ) -> None:
                body = previewed_reread.preview_before_the_engine_read_a_few_pages.body
                page_ids, sizes = previewed_reread.page_ids, previewed_reread.current_reading_sizes
                assert (body["pages"]["added_bytes"], body["kept_pages"]["added_bytes"]) == (
                    sizes[page_ids["stale"]] + sizes[page_ids["excluded"]],
                    sizes[page_ids["kept"]],
                )

        class TestWhenTheCurrentEngineHasReadThreePages:
            def test_should_give_the_seconds_of_a_page_and_of_each_group_from_what_those_pages_took(
                self, previewed_reread: PreviewedReread
            ) -> None:
                body = previewed_reread.preview_once_the_engine_read_a_few_pages.body
                assert (
                    body["seconds_per_page"],
                    body["pages"]["estimated_seconds"],
                    body["kept_pages"]["estimated_seconds"],
                ) == pytest.approx((FAKE_SECONDS_PER_PAGE, 2 * FAKE_SECONDS_PER_PAGE, FAKE_SECONDS_PER_PAGE))

            def test_should_give_as_disk_space_the_mean_size_of_its_readings_times_the_pages(
                self, previewed_reread: PreviewedReread
            ) -> None:
                body = previewed_reread.preview_once_the_engine_read_a_few_pages.body
                sizes = previewed_reread.reading_sizes_of_the_current_engine
                mean_size_bytes = sum(sizes) / len(sizes)
                assert (body["pages"]["added_bytes"], body["kept_pages"]["added_bytes"]) == (
                    round(mean_size_bytes * 2),
                    round(mean_size_bytes),
                )

        class TestWhenItCannotBePreviewed:
            def test_should_refuse_an_unknown_book(self, previewed_reread: PreviewedReread) -> None:
                assert previewed_reread.preview_of_an_unknown_document == Answer(404, {"detail": "document not found"})

            @pytest.mark.parametrize(
                "situation",
                ["preview_while_the_sandbox_names_no_engine", "preview_while_the_sandbox_is_stopped"],
                ids=["while the sandbox names no engine", "while the sandbox is stopped"],
            )
            def test_should_refuse_while_the_current_engine_is_unknown_as_the_launch_does(
                self, previewed_reread: PreviewedReread, situation: str
            ) -> None:
                assert getattr(previewed_reread, situation) == UNKNOWN_ENGINE_ANSWER

    class TestWhenItIsOfferedOnTheBookSReadings:
        def test_should_count_as_many_pages_as_its_launch_requests(self, launched_reread: LaunchedReread) -> None:
            requested_pages = [
                reread for reread in launched_reread.rereads_once_launched.values() if reread is not None
            ]
            assert launched_reread.rereadable_pages_before == len(requested_pages)

    class TestWhenItIsLaunched:
        def test_should_answer_that_it_is_accepted_with_the_book_and_its_pages(
            self, launched_reread: LaunchedReread
        ) -> None:
            answer = launched_reread.answer
            assert (answer.status, len(answer.body["pages"])) == (202, len(launched_reread.page_states_before))

        def test_should_request_the_re_read_of_each_read_page_that_another_engine_read_excluded_and_duplicates_included(
            self, launched_reread: LaunchedReread
        ) -> None:
            page_ids = launched_reread.page_ids
            requested_page_ids = {
                page_id for page_id, reread in launched_reread.rereads_once_launched.items() if reread is not None
            }
            assert requested_page_ids == {page_ids["stale"], page_ids["excluded"], *launched_reread.duplicate_page_ids}

        @pytest.mark.parametrize(
            "kind",
            ["kept", "in error", "current"],
            ids=[
                "a page kept by its owner, unless the kept pages are included",
                "a page in error, which the current engine reads once it is tried again",
                "a page that the current engine read",
            ],
        )
        def test_should_leave_out_each_page_that_is_kept_in_error_or_current(
            self, launched_reread: LaunchedReread, kind: str
        ) -> None:
            assert launched_reread.rereads_once_launched[launched_reread.page_ids[kind]] is None

        def test_should_save_a_restore_point_of_every_page_of_the_book_before_the_first_page_lands(
            self, launched_reread: LaunchedReread
        ) -> None:
            assert launched_reread.restore_points_while_the_first_page_is_read == [launched_reread.page_states_before]

        def test_should_refuse_a_second_launch_while_it_is_under_way(self, launched_reread: LaunchedReread) -> None:
            assert launched_reread.second_launch_answer == UNDER_WAY_ANSWER

        def test_should_read_a_scan_uploaded_meanwhile_before_the_pages_that_wait(
            self, launched_reread: LaunchedReread
        ) -> None:
            assert launched_reread.heights_read_once_released[1] == measure_page_height(FRESH_SCAN_PAGE_NUMBER)

        def test_should_read_each_selected_page_once(self, launched_reread: LaunchedReread) -> None:
            reread_heights = [
                height
                for height in launched_reread.heights_read_once_released
                if height != measure_page_height(FRESH_SCAN_PAGE_NUMBER)
            ]
            assert sorted(reread_heights) == sorted(
                measure_page_height(number)
                for number in (STALE_PAGE_NUMBER, EXCLUDED_PAGE_NUMBER, DUPLICATED_PAGE_NUMBER, DUPLICATED_PAGE_NUMBER)
            )

    class TestWhenItIsFollowedOnItsBook:
        def test_should_give_with_the_book_its_state_its_engine_its_pages_and_the_moment_of_its_launch(
            self, followed_reread: FollowedReread
        ) -> None:
            assert followed_reread.reread_once_launched == {
                "id": followed_reread.reread_id,
                "state": "running",
                "engine": SECOND_ENGINE_JSON,
                "page_count": len(FOLLOWED_PAGE_NUMBERS),
                "done_count": 0,
                "failed_count": 0,
                "seconds_left": None,
                "started_at": followed_reread.started_at,
            }

        def test_should_give_its_time_left_as_unknown_until_the_launch_or_its_own_readings_tell_the_seconds_of_a_page(
            self, followed_reread: FollowedReread
        ) -> None:
            reread = followed_reread.reread_once_launched
            assert reread is not None and reread["seconds_left"] is None

        class TestWhenTheCurrentEngineHadReadAFewPagesBeforeItsLaunch:
            def test_should_give_as_its_time_left_the_seconds_of_a_page_that_the_launch_estimated_times_the_pages_left(
                self, reread_estimated_at_its_launch: RereadEstimatedAtItsLaunch
            ) -> None:
                reread = reread_estimated_at_its_launch.reread_once_launched
                assert reread is not None and reread["seconds_left"] == pytest.approx(
                    FAKE_SECONDS_PER_PAGE * len(BOOK_PAGE_NUMBERS)
                )

        class TestWhenAPageFailedAndTheLastOneIsBeingRead:
            def test_should_count_as_done_every_page_but_the_one_being_read_the_failed_one_included(
                self, followed_reread: FollowedReread
            ) -> None:
                reread = followed_reread.reread_while_the_last_page_is_read
                assert reread is not None and reread["done_count"] == len(FOLLOWED_PAGE_NUMBERS) - 1

            def test_should_count_the_failed_page(self, followed_reread: FollowedReread) -> None:
                reread = followed_reread.reread_while_the_last_page_is_read
                assert reread is not None and reread["failed_count"] == 1

            def test_should_give_as_its_time_left_the_median_of_its_own_three_readings_times_the_pages_left(
                self, followed_reread: FollowedReread
            ) -> None:
                reread = followed_reread.reread_while_the_last_page_is_read
                assert reread is not None and reread["seconds_left"] == pytest.approx(FAKE_SECONDS_PER_PAGE)

            def test_should_leave_the_failed_page_its_reading(self, followed_reread: FollowedReread) -> None:
                page = followed_reread.failing_page_while_the_last_page_is_read
                assert (page["reading_engine"], page["reread"]["state"]) == (FIRST_ENGINE_JSON, "failed")

        class TestWhenItIsOver:
            def test_should_give_it_no_more_with_the_book(self, followed_reread: FollowedReread) -> None:
                assert followed_reread.reread_once_over is None

        class TestWhenItsLastPageLandsWhileTheBookIsRead:
            def test_should_give_the_pages_and_the_progress_as_they_were_at_one_moment(
                self, book_read_while_its_last_page_lands: BookReadWhileItsLastPageLands
            ) -> None:
                document = book_read_while_its_last_page_lands.document
                assert count_pending_pages(document) == count_pending_pages_of_the_reread(document)

    class TestWhenItIsOver:
        def test_should_give_each_re_read_page_its_new_reading(self, launched_reread: LaunchedReread) -> None:
            page_ids = launched_reread.page_ids
            reread_page_ids = [page_ids["stale"], page_ids["excluded"], *launched_reread.duplicate_page_ids]
            assert [launched_reread.reading_engines_once_over[page_id] for page_id in reread_page_ids] == [
                SECOND_ENGINE_JSON
            ] * len(reread_page_ids)

        def test_should_leave_the_kept_page_and_the_page_in_error_on_their_reading(
            self, launched_reread: LaunchedReread
        ) -> None:
            page_ids = launched_reread.page_ids
            assert (
                launched_reread.reading_engines_once_over[page_ids["kept"]],
                launched_reread.reading_engines_once_over[page_ids["in error"]],
            ) == (FIRST_ENGINE_JSON, FIRST_ENGINE_JSON)

        def test_should_leave_no_request(self, launched_reread: LaunchedReread) -> None:
            assert set(launched_reread.rereads_once_over.values()) == {None}

        def test_should_keep_the_book_in_its_place_in_the_library_with_its_last_update(
            self, library_order: LibraryOrder
        ) -> None:
            assert library_order.documents_once_over == library_order.documents_before

    class TestWhenItsPagesWereScannedOutOfTheirReadingOrder:
        def test_should_read_them_in_the_reading_order_of_the_book(
            self, reread_in_reading_order: RereadInReadingOrder
        ) -> None:
            assert reread_in_reading_order.heights_read == [
                measure_page_height(number) for number in reread_in_reading_order.page_numbers_in_reading_order
            ]

    class TestWhenItIncludesTheKeptPages:
        def test_should_re_read_a_stale_kept_page_and_end_its_kept_state_once_its_new_reading_lands(
            self, reread_of_kept_pages: RereadOfKeptPages
        ) -> None:
            page = reread_of_kept_pages.kept_page_once_over
            assert (page["reading_engine"], page["kept"]) == (SECOND_ENGINE_JSON, None)

    class TestWhenPagesOfTheBookHaveTheirOwnReReadPending:
        def test_should_make_them_join_the_book_s_re_read_with_their_state_and_attempts_as_they_were(
            self, reread_joined_by_own_requests: RereadJoinedByOwnRequests
        ) -> None:
            page_ids = reread_joined_by_own_requests.page_ids
            (document_reread_id,) = reread_joined_by_own_requests.document_reread_ids
            joined_page_ids = (page_ids[HELD_OWN_REREAD_PAGE_NUMBER], page_ids[WAITING_OWN_REREAD_PAGE_NUMBER])
            assert {
                page_id: reread_joined_by_own_requests.requests_once_launched[page_id] for page_id in joined_page_ids
            } == {
                page_id: (*reread_joined_by_own_requests.requests_before[page_id][:2], document_reread_id)
                for page_id in joined_page_ids
            }

        def test_should_count_each_of_them_once_among_the_pages_launched_and_once_among_those_done(
            self, reread_joined_by_own_requests: RereadJoinedByOwnRequests
        ) -> None:
            reread = reread_joined_by_own_requests.reread_once_the_joined_pages_landed
            assert reread is not None and (reread["page_count"], reread["done_count"]) == (
                len(BOOK_PAGE_NUMBERS),
                len(JOINED_PAGE_NUMBERS),
            )

        def test_should_read_each_page_once_the_one_being_read_then_the_one_waiting_in_its_place_then_the_others(
            self, reread_joined_by_own_requests: RereadJoinedByOwnRequests
        ) -> None:
            assert reread_joined_by_own_requests.heights_read_once_released == [
                measure_page_height(HELD_OWN_REREAD_PAGE_NUMBER),
                measure_page_height(WAITING_OWN_REREAD_PAGE_NUMBER),
                measure_page_height(LAUNCHED_PAGE_NUMBER),
            ]

    class TestWhenTheApiRestartsWhileItRuns:
        def test_should_hold_its_pages_pending_at_the_stop(self, restarted_reread: RestartedReread) -> None:
            assert {
                None if reread is None else reread["state"] in PENDING_REREAD_STATES
                for reread in restarted_reread.rereads_at_the_stop.values()
            } == {True}

        def test_should_read_each_of_its_pages_once_the_api_is_back(self, restarted_reread: RestartedReread) -> None:
            assert sorted(restarted_reread.heights_read_after_the_restart) == [
                measure_page_height(number) for number in BOOK_PAGE_NUMBERS
            ]

        def test_should_leave_no_request_once_its_pages_landed(self, restarted_reread: RestartedReread) -> None:
            assert set(restarted_reread.rereads_after_the_restart.values()) == {None}

    class TestWhenItIsPaused:
        def test_should_answer_the_book_with_its_re_read_paused(self, paused_reread: PausedReread) -> None:
            answer = paused_reread.pause_answer
            assert (answer.status, answer.body["reread"]["state"]) == (200, "paused")

        def test_should_answer_a_second_pause_alike_so_that_a_client_may_pause_twice(
            self, paused_reread: PausedReread
        ) -> None:
            assert paused_reread.second_pause_answer == paused_reread.pause_answer

        def test_should_let_the_page_being_read_land(self, paused_reread: PausedReread) -> None:
            reread = paused_reread.reread_once_the_page_being_read_landed
            assert reread is not None and (reread["state"], reread["done_count"]) == ("paused", 1)

        def test_should_read_no_other_page_of_the_book_while_a_scan_uploaded_meanwhile_is_read(
            self, paused_reread: PausedReread
        ) -> None:
            assert paused_reread.heights_read_while_paused == [
                measure_page_height(BOOK_PAGE_NUMBERS[0]),
                measure_page_height(FRESH_SCAN_PAGE_NUMBER),
            ]

        class TestWhenItIsResumed:
            def test_should_answer_the_book_with_its_re_read_running(self, paused_reread: PausedReread) -> None:
                answer = paused_reread.resume_answer
                assert (answer.status, answer.body["reread"]["state"]) == (200, "running")

            def test_should_read_the_pages_left_in_their_order_without_waiting_for_another_event(
                self, paused_reread: PausedReread
            ) -> None:
                assert paused_reread.heights_read_once_resumed == [
                    measure_page_height(number) for number in BOOK_PAGE_NUMBERS[1:]
                ]

        class TestWhenAPageOfTheBookIsAskedToBeReReadOnItsOwn:
            def test_should_name_before_it_the_book_s_re_read_that_its_request_is_one_page_of(
                self, page_reread_during_a_pause: PageRereadDuringAPause
            ) -> None:
                assert page_reread_during_a_pause.page_reread_before == {
                    "state": "waiting",
                    "error": None,
                    "document_reread_id": page_reread_during_a_pause.reread_id,
                }

            def test_should_answer_its_request_as_its_own_so_that_a_client_tells_it_from_the_book_s(
                self, page_reread_during_a_pause: PageRereadDuringAPause
            ) -> None:
                assert page_reread_during_a_pause.page_reread_once_asked == {
                    "state": "waiting",
                    "error": None,
                    "document_reread_id": None,
                }

            def test_should_read_that_page_as_usual_and_no_other_page_of_the_book(
                self, page_reread_during_a_pause: PageRereadDuringAPause
            ) -> None:
                assert page_reread_during_a_pause.heights_read_while_paused == [
                    measure_page_height(OWN_REREAD_DURING_A_PAUSE_PAGE_NUMBER)
                ]

    class TestWhenTheApiRestartsWhileItIsPaused:
        def test_should_keep_it_paused(self, paused_reread_restarted: PausedRereadRestarted) -> None:
            reread = paused_reread_restarted.reread_after_the_restart
            assert reread is not None and reread["state"] == "paused"

        def test_should_read_none_of_its_pages_while_a_scan_uploaded_meanwhile_is_read(
            self, paused_reread_restarted: PausedRereadRestarted
        ) -> None:
            assert paused_reread_restarted.heights_read_after_the_restart == [
                measure_page_height(FRESH_SCAN_PAGE_NUMBER)
            ]

        def test_should_read_each_of_its_pages_once_resumed(
            self, paused_reread_restarted: PausedRereadRestarted
        ) -> None:
            assert sorted(paused_reread_restarted.heights_read_once_resumed) == [
                measure_page_height(number) for number in BOOK_PAGE_NUMBERS
            ]

    class TestWhenItIsCanceled:
        def test_should_answer_the_book_without_a_re_read_under_way(self, canceled_reread: CanceledReread) -> None:
            answer = canceled_reread.cancel_answer
            assert (answer.status, answer.body["reread"]) == (200, None)

        def test_should_leave_the_pages_re_read_the_one_being_read_included_with_their_new_reading_and_the_others_as_is(
            self, canceled_reread: CanceledReread
        ) -> None:
            assert [
                canceled_reread.reading_engines_once_over[canceled_reread.page_ids[number]]
                for number in BOOK_PAGE_NUMBERS
            ] == [SECOND_ENGINE_JSON, SECOND_ENGINE_JSON, FIRST_ENGINE_JSON]

        def test_should_read_no_page_after_the_one_being_read_while_a_scan_uploaded_meanwhile_is_read(
            self, canceled_reread: CanceledReread
        ) -> None:
            assert canceled_reread.heights_read == [
                measure_page_height(BOOK_PAGE_NUMBERS[0]),
                measure_page_height(BOOK_PAGE_NUMBERS[1]),
                measure_page_height(FRESH_SCAN_PAGE_NUMBER),
            ]

        def test_should_leave_no_request(self, canceled_reread: CanceledReread) -> None:
            assert canceled_reread.requests_once_over == {}

        def test_should_refuse_each_action_on_it_since_it_is_no_longer_under_way(
            self, canceled_reread: CanceledReread
        ) -> None:
            answers = canceled_reread.answers_once_canceled
            mismatched_actions = [action for action, answer in answers.items() if answer != NO_REREAD_UNDER_WAY_ANSWER]
            assert len(answers) == len(REREAD_ACTIONS)
            assert mismatched_actions == []

        class TestWhenThePageBeingReadFailsAndWouldBeTriedAgain:
            def test_should_log_its_failure_without_saying_that_it_will_be_tried_again(
                self, reread_canceled_while_its_page_fails: RereadCanceledWhileItsPageFails
            ) -> None:
                failure_messages = reread_canceled_while_its_page_fails.failure_messages
                assert [message.endswith(", will retry") for message in failure_messages] == [False]

            def test_should_leave_no_request(
                self, reread_canceled_while_its_page_fails: RereadCanceledWhileItsPageFails
            ) -> None:
                assert reread_canceled_while_its_page_fails.requests_once_over == {}

            def test_should_leave_the_page_its_reading(
                self, reread_canceled_while_its_page_fails: RereadCanceledWhileItsPageFails
            ) -> None:
                assert reread_canceled_while_its_page_fails.reading_engine_once_over == FIRST_ENGINE_JSON

            def test_should_not_read_the_page_again_while_a_scan_uploaded_meanwhile_is_read(
                self, reread_canceled_while_its_page_fails: RereadCanceledWhileItsPageFails
            ) -> None:
                assert reread_canceled_while_its_page_fails.heights_read == [
                    measure_page_height(BOOK_PAGE_NUMBERS[0]),
                    measure_page_height(FRESH_SCAN_PAGE_NUMBER),
                ]

        class TestWhenTheApiStopsWhileItsPageIsReadThenStartsAgain:
            def test_should_count_no_interrupted_re_read_waiting_again_since_its_request_is_deleted(
                self, canceled_reread_restarted: CanceledRereadRestarted
            ) -> None:
                assert canceled_reread_restarted.rereads_waiting_again_at_the_restart == [0]

            def test_should_leave_no_request(self, canceled_reread_restarted: CanceledRereadRestarted) -> None:
                assert canceled_reread_restarted.requests_after_the_restart == {}

            def test_should_leave_the_page_its_reading(
                self, canceled_reread_restarted: CanceledRereadRestarted
            ) -> None:
                assert canceled_reread_restarted.reading_engine_after_the_restart == FIRST_ENGINE_JSON

            def test_should_not_read_the_page_again_while_a_scan_uploaded_meanwhile_is_read(
                self, canceled_reread_restarted: CanceledRereadRestarted
            ) -> None:
                assert canceled_reread_restarted.heights_read_after_the_restart == [
                    measure_page_height(FRESH_SCAN_PAGE_NUMBER)
                ]

    class TestWhenNoneIsUnderWay:
        def test_should_refuse_each_action_on_it_with_the_reason(
            self, refused_reread_actions: RefusedRereadActions
        ) -> None:
            answers = refused_reread_actions.on_a_book_without_a_reread_under_way
            mismatched_actions = [action for action, answer in answers.items() if answer != NO_REREAD_UNDER_WAY_ANSWER]
            assert len(answers) == len(REREAD_ACTIONS)
            assert mismatched_actions == []

        def test_should_refuse_each_action_on_an_unknown_book(
            self, refused_reread_actions: RefusedRereadActions
        ) -> None:
            answers = refused_reread_actions.on_an_unknown_book
            mismatched_actions = [action for action, answer in answers.items() if answer != UNKNOWN_DOCUMENT_ANSWER]
            assert len(answers) == len(REREAD_ACTIONS)
            assert mismatched_actions == []

    class TestWhenAnActionNamesAnEarlierReReadOfTheBook:
        def test_should_refuse_each_action_with_the_reason(
            self, actions_on_an_earlier_reread: ActionsOnAnEarlierReread
        ) -> None:
            answers = actions_on_an_earlier_reread.answers
            mismatched_actions = [
                action for action, answer in answers.items() if answer != OTHER_REREAD_UNDER_WAY_ANSWER
            ]
            assert len(answers) == len(REREAD_ACTIONS)
            assert mismatched_actions == []

        def test_should_leave_the_later_re_read_running_so_that_a_screen_left_behind_never_stops_it(
            self, actions_on_an_earlier_reread: ActionsOnAnEarlierReread
        ) -> None:
            reread = actions_on_an_earlier_reread.later_reread_once_acted_on
            assert reread is not None and (reread["id"], reread["state"]) == (
                actions_on_an_earlier_reread.later_reread_id,
                "running",
            )

    class TestWhenAnActionNamesNoReReadInItsBody:
        def test_should_refuse_each_action_as_a_malformed_request(
            self, actions_with_malformed_bodies: ActionsWithMalformedBodies
        ) -> None:
            statuses = actions_with_malformed_bodies.statuses
            mismatched_rows = [row for row, status in statuses.items() if status != MALFORMED_BODY_STATUS]
            assert len(statuses) == len(REREAD_ACTIONS) * len(MALFORMED_REREAD_ACTION_BODIES)
            assert mismatched_rows == []

        def test_should_leave_the_re_read_under_way_as_it_was(
            self, actions_with_malformed_bodies: ActionsWithMalformedBodies
        ) -> None:
            reread = actions_with_malformed_bodies.reread_once_acted_on
            assert reread is not None and reread == actions_with_malformed_bodies.reread_before

    class TestWhenItCannotBeLaunched:
        def test_should_refuse_an_unknown_book(self, refused_launches: RefusedLaunches) -> None:
            assert refused_launches.of_an_unknown_document == Answer(404, {"detail": "document not found"})

        def test_should_refuse_a_book_that_no_other_engine_read(self, refused_launches: RefusedLaunches) -> None:
            assert refused_launches.of_a_book_without_a_stale_page == Answer(
                409, {"detail": "no page of the book to re-read: another engine read none of them"}
            )

        def test_should_refuse_an_engine_other_than_the_current_one_so_that_a_swapped_sandbox_reads_nothing_unseen(
            self, refused_launches: RefusedLaunches
        ) -> None:
            assert refused_launches.toward_an_engine_other_than_the_current_one == Answer(
                409, {"detail": "the OCR engine is no longer the one the re-read was asked with"}
            )

        @pytest.mark.parametrize(
            "situation",
            ["while_the_sandbox_names_no_engine", "while_the_sandbox_is_stopped"],
            ids=["while the sandbox names no engine", "while the sandbox is stopped"],
        )
        def test_should_refuse_while_the_current_engine_is_unknown(
            self, refused_launches: RefusedLaunches, situation: str
        ) -> None:
            assert getattr(refused_launches, situation) == Answer(
                409, {"detail": "the OCR engine cannot be reached, or names no engine to re-read the book with"}
            )

        def test_should_launch_nothing(self, refused_launches: RefusedLaunches) -> None:
            assert refused_launches.document_reread_ids == []
