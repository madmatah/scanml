"""A read page read again, and its book and the library meanwhile: through the HTTP API, with the real app, the OCR loop
and the fake sandbox on a Unix socket, whose parses a test holds, fails or refuses."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from scanmylib.devtools.fake_ocr import FakeOcrServer
from scanmylib.domain.pages import MAX_OCR_RETRIES
from support import (
    AUTH,
    Answer,
    capture_answer,
    create_document,
    has_pending_reread,
    page_image,
    read_page_record,
    running_api,
    upload,
    wait_for,
    wait_until_processed,
)

BOOK_PAGE_NUMBERS = (1, 2, 3)
REREAD_PAGE_NUMBER = 2
WAITING_PAGE_NUMBER = 3
LATER_WAITING_PAGE_NUMBER = 1
FRESH_SCAN_PAGE_NUMBER = 7
FIRST_ENGINE_JSON = {"name": "fake-ocr", "model": "FakeOCR", "pipeline_version": "0"}
SECOND_MODEL = "FakeOCR-2"
SECOND_PIPELINE_VERSION = "1"
SECOND_ENGINE_JSON = {"name": "fake-ocr", "model": SECOND_MODEL, "pipeline_version": SECOND_PIPELINE_VERSION}
FAILURE_STATUS = 500
REFUSAL_STATUS = 415
FAILURE_MESSAGE = "OCR failed: HTTP 500 (processing_failed: simulated failure)"
REFUSAL_MESSAGE_START = "Image refused by the OCR:"
WAITING_REREAD_JSON = {"state": "waiting", "error": None, "document_reread_id": None}
READING_REREAD_JSON = {"state": "reading", "error": None, "document_reread_id": None}
SOURCE_OF_THE_FIRST_READINGS = 'source: "ScanMyLib — OCR FakeOCR"'
SOURCE_ONCE_A_PAGE_IS_READ_AGAIN = 'source: "ScanMyLib — OCR FakeOCR, FakeOCR-2"'


def measure_page_height(page_number: int) -> int:
    return 1000 + page_number


def read_page(client: TestClient, page_id: str) -> dict[str, Any]:
    page: dict[str, Any] = client.get(f"/api/pages/{page_id}", headers=AUTH).json()
    return page


def read_document(client: TestClient, document_id: str) -> dict[str, Any]:
    document: dict[str, Any] = client.get(f"/api/documents/{document_id}", headers=AUTH).json()
    return document


def read_markdown(client: TestClient, document_id: str) -> str:
    return client.get(f"/api/documents/{document_id}/markdown", headers=AUTH).text


def list_documents_in_order(client: TestClient) -> list[tuple[str, str]]:
    documents = client.get("/api/documents", headers=AUTH).json()["documents"]
    return [(document["id"], document["updated_at"]) for document in documents]


def select_source_line(markdown: str) -> str:
    return next((line for line in markdown.splitlines() if line.startswith("source:")), "")


def read_a_book(client: TestClient) -> tuple[str, dict[int, str]]:
    document_id = create_document(client)
    page_ids = {number: upload(client, document_id, page_image(number)).json()["id"] for number in BOOK_PAGE_NUMBERS}
    wait_until_processed(client, document_id)
    return document_id, page_ids


def switch_to_the_second_engine(fake_ocr: FakeOcrServer) -> None:
    fake_ocr.model, fake_ocr.pipeline_version = SECOND_MODEL, SECOND_PIPELINE_VERSION


def read_again(client: TestClient, page_id: str) -> Answer:
    return capture_answer(client.post(f"/api/pages/{page_id}/reprocess", headers=AUTH))


def select_book_numbers(document: dict[str, Any]) -> tuple[object, object]:
    return document["stats"], document["coverage"]


def list_request_heights(fake_ocr: FakeOcrServer, *, after: int) -> list[int]:
    return [request["height"] for request in fake_ocr.requests[after:]]


@dataclass(frozen=True)
class HeldRereads:
    book_numbers_before: tuple[object, object]
    markdown_before: str
    answer: Answer
    page_being_read: dict[str, Any]
    book_numbers_while_read: tuple[object, object]
    markdown_while_read: str
    waiting_page: dict[str, Any]
    book_numbers_while_waiting: tuple[object, object]
    markdown_while_waiting: str
    heights_read_once_released: list[int]
    landed_page: dict[str, Any]
    markdown_once_landed: str


@dataclass(frozen=True)
class RereadsAskedAgain:
    answer_for_the_page_being_read: Answer
    answer_for_the_waiting_page: Answer
    heights_read_once_released: list[int]


@dataclass(frozen=True)
class FailedReread:
    page_once_failed: dict[str, Any]
    markdown_before: str
    markdown_once_failed: str
    attempt_count: int
    answer_to_try_again: Answer
    page_tried_again: dict[str, Any]


@dataclass(frozen=True)
class RefusedReread:
    page_once_refused: dict[str, Any]
    attempt_count: int


@dataclass(frozen=True)
class LibraryOrder:
    documents_before: list[tuple[str, str]]
    documents_once_landed: list[tuple[str, str]]
    landed_page: dict[str, Any]


@dataclass(frozen=True)
class RestartedReread:
    page_at_the_stop: dict[str, Any]
    heights_read_after_the_restart: list[int]
    page_after_the_restart: dict[str, Any]
    reading_id_before: str | None
    reading_id_after: str | None


@pytest.fixture(scope="module")
def held_rereads(tmp_path_factory: pytest.TempPathFactory) -> HeldRereads:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client, fake_ocr = api.client, api.fake_ocr
        document_id, page_ids = read_a_book(client)
        book_numbers_before = select_book_numbers(read_document(client, document_id))
        markdown_before = read_markdown(client, document_id)
        first_reading_count = len(fake_ocr.requests)
        switch_to_the_second_engine(fake_ocr)
        fake_ocr.parses_released.clear()
        try:
            answer = read_again(client, page_ids[REREAD_PAGE_NUMBER])
            wait_for(lambda: len(fake_ocr.requests) > first_reading_count)
            page_being_read = read_page(client, page_ids[REREAD_PAGE_NUMBER])
            book_numbers_while_read = select_book_numbers(read_document(client, document_id))
            markdown_while_read = read_markdown(client, document_id)
            read_again(client, page_ids[WAITING_PAGE_NUMBER])
            waiting_page = read_page(client, page_ids[WAITING_PAGE_NUMBER])
            book_numbers_while_waiting = select_book_numbers(read_document(client, document_id))
            markdown_while_waiting = read_markdown(client, document_id)
            other_document_id = create_document(client, "Another Example Book")
            upload(client, other_document_id, page_image(FRESH_SCAN_PAGE_NUMBER)).raise_for_status()
        finally:
            fake_ocr.parses_released.set()
        wait_until_processed(client, other_document_id)
        wait_until_processed(client, document_id)
        return HeldRereads(
            book_numbers_before=book_numbers_before,
            markdown_before=markdown_before,
            answer=answer,
            page_being_read=page_being_read,
            book_numbers_while_read=book_numbers_while_read,
            markdown_while_read=markdown_while_read,
            waiting_page=waiting_page,
            book_numbers_while_waiting=book_numbers_while_waiting,
            markdown_while_waiting=markdown_while_waiting,
            heights_read_once_released=list_request_heights(fake_ocr, after=first_reading_count),
            landed_page=read_page(client, page_ids[REREAD_PAGE_NUMBER]),
            markdown_once_landed=read_markdown(client, document_id),
        )


@pytest.fixture(scope="module")
def rereads_asked_again(tmp_path_factory: pytest.TempPathFactory) -> RereadsAskedAgain:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client, fake_ocr = api.client, api.fake_ocr
        document_id, page_ids = read_a_book(client)
        first_reading_count = len(fake_ocr.requests)
        switch_to_the_second_engine(fake_ocr)
        fake_ocr.parses_released.clear()
        try:
            read_again(client, page_ids[REREAD_PAGE_NUMBER])
            wait_for(lambda: len(fake_ocr.requests) > first_reading_count)
            read_again(client, page_ids[WAITING_PAGE_NUMBER])
            read_again(client, page_ids[LATER_WAITING_PAGE_NUMBER])
            answer_for_the_waiting_page = read_again(client, page_ids[WAITING_PAGE_NUMBER])
            answer_for_the_page_being_read = read_again(client, page_ids[REREAD_PAGE_NUMBER])
        finally:
            fake_ocr.parses_released.set()
        wait_until_processed(client, document_id)
        return RereadsAskedAgain(
            answer_for_the_page_being_read=answer_for_the_page_being_read,
            answer_for_the_waiting_page=answer_for_the_waiting_page,
            heights_read_once_released=list_request_heights(fake_ocr, after=first_reading_count),
        )


@pytest.fixture(scope="module")
def failed_reread(tmp_path_factory: pytest.TempPathFactory) -> FailedReread:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client, fake_ocr = api.client, api.fake_ocr
        document_id, page_ids = read_a_book(client)
        markdown_before = read_markdown(client, document_id)
        first_reading_count = len(fake_ocr.requests)
        switch_to_the_second_engine(fake_ocr)
        fake_ocr.fail_next(FAILURE_STATUS, MAX_OCR_RETRIES + 1)
        read_again(client, page_ids[REREAD_PAGE_NUMBER])
        wait_until_processed(client, document_id)
        page_once_failed = read_page(client, page_ids[REREAD_PAGE_NUMBER])
        markdown_once_failed = read_markdown(client, document_id)
        attempt_count = len(fake_ocr.requests) - first_reading_count
        answer_to_try_again = read_again(client, page_ids[REREAD_PAGE_NUMBER])
        wait_until_processed(client, document_id)
        return FailedReread(
            page_once_failed=page_once_failed,
            markdown_before=markdown_before,
            markdown_once_failed=markdown_once_failed,
            attempt_count=attempt_count,
            answer_to_try_again=answer_to_try_again,
            page_tried_again=read_page(client, page_ids[REREAD_PAGE_NUMBER]),
        )


@pytest.fixture(scope="module")
def refused_reread(tmp_path_factory: pytest.TempPathFactory) -> RefusedReread:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client, fake_ocr = api.client, api.fake_ocr
        document_id, page_ids = read_a_book(client)
        first_reading_count = len(fake_ocr.requests)
        fake_ocr.fail_next(REFUSAL_STATUS)
        read_again(client, page_ids[REREAD_PAGE_NUMBER])
        wait_until_processed(client, document_id)
        return RefusedReread(
            page_once_refused=read_page(client, page_ids[REREAD_PAGE_NUMBER]),
            attempt_count=len(fake_ocr.requests) - first_reading_count,
        )


@pytest.fixture(scope="module")
def library_order(tmp_path_factory: pytest.TempPathFactory) -> LibraryOrder:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client = api.client
        older_document_id, older_page_ids = read_a_book(client)
        read_a_book(client)
        documents_before = list_documents_in_order(client)
        switch_to_the_second_engine(api.fake_ocr)
        read_again(client, older_page_ids[REREAD_PAGE_NUMBER])
        wait_until_processed(client, older_document_id)
        return LibraryOrder(
            documents_before=documents_before,
            documents_once_landed=list_documents_in_order(client),
            landed_page=read_page(client, older_page_ids[REREAD_PAGE_NUMBER]),
        )


@pytest.fixture(scope="module")
def restarted_reread(tmp_path_factory: pytest.TempPathFactory) -> RestartedReread:
    directory: Path = tmp_path_factory.mktemp("api")
    with running_api(directory) as api:
        document_id, page_ids = read_a_book(api.client)
        reread_page_id = page_ids[REREAD_PAGE_NUMBER]
        api.fake_ocr.unavailable = True
        read_again(api.client, reread_page_id)
        page_at_the_stop = read_page(api.client, reread_page_id)
    reading_id_before = read_page_record(api.settings, reread_page_id).reading_id
    with running_api(directory) as api:
        wait_until_processed(api.client, document_id)
        heights_read_after_the_restart = list_request_heights(api.fake_ocr, after=0)
        page_after_the_restart = read_page(api.client, reread_page_id)
    return RestartedReread(
        page_at_the_stop=page_at_the_stop,
        heights_read_after_the_restart=heights_read_after_the_restart,
        page_after_the_restart=page_after_the_restart,
        reading_id_before=reading_id_before,
        reading_id_after=read_page_record(api.settings, reread_page_id).reading_id,
    )


class TestAReadPageReadAgain:
    class TestWhenItIsAskedToBeReadAgain:
        def test_should_answer_that_it_stays_read_and_waits_for_its_re_read(self, held_rereads: HeldRereads) -> None:
            answer = held_rereads.answer
            assert (answer.status, answer.body["status"], answer.body["reread"]) == (202, "done", WAITING_REREAD_JSON)

    class TestWhenItsReReadIsBeingRead:
        def test_should_give_it_as_read_in_its_book_with_its_re_read_being_read(
            self, held_rereads: HeldRereads
        ) -> None:
            page = held_rereads.page_being_read
            assert (page["status"], page["in_document"], page["reread"]) == (
                "done",
                True,
                {"state": "reading", "error": None, "document_reread_id": None},
            )

        def test_should_keep_its_current_reading(self, held_rereads: HeldRereads) -> None:
            assert held_rereads.page_being_read["reading_engine"] == FIRST_ENGINE_JSON

        def test_should_leave_the_numbers_and_the_coverage_of_its_book_as_they_were(
            self, held_rereads: HeldRereads
        ) -> None:
            assert held_rereads.book_numbers_while_read == held_rereads.book_numbers_before

        def test_should_keep_its_text_in_the_document_s_markdown(self, held_rereads: HeldRereads) -> None:
            assert held_rereads.markdown_while_read == held_rereads.markdown_before

    class TestWhenItsReReadWaitsBehindAnother:
        def test_should_give_it_as_read_in_its_book_with_its_re_read_waiting(self, held_rereads: HeldRereads) -> None:
            page = held_rereads.waiting_page
            assert (page["status"], page["in_document"], page["reread"]) == ("done", True, WAITING_REREAD_JSON)

        def test_should_leave_the_numbers_and_the_coverage_of_its_book_as_they_were(
            self, held_rereads: HeldRereads
        ) -> None:
            assert held_rereads.book_numbers_while_waiting == held_rereads.book_numbers_before

        def test_should_keep_its_text_in_the_document_s_markdown(self, held_rereads: HeldRereads) -> None:
            assert held_rereads.markdown_while_waiting == held_rereads.markdown_before

        class TestWhenAScanIsUploadedAfterItsRequest:
            def test_should_read_the_scan_before_the_re_read_that_waits(self, held_rereads: HeldRereads) -> None:
                assert held_rereads.heights_read_once_released == [
                    measure_page_height(REREAD_PAGE_NUMBER),
                    measure_page_height(FRESH_SCAN_PAGE_NUMBER),
                    measure_page_height(WAITING_PAGE_NUMBER),
                ]

    class TestWhenItsReReadLands:
        def test_should_make_the_new_reading_its_current_one(self, held_rereads: HeldRereads) -> None:
            assert held_rereads.landed_page["reading_engine"] == SECOND_ENGINE_JSON

        def test_should_leave_it_read_in_its_book_without_a_re_read(self, held_rereads: HeldRereads) -> None:
            page = held_rereads.landed_page
            assert (page["status"], page["in_document"], page["reread"]) == ("done", True, None)

        def test_should_publish_the_new_reading_in_the_document_s_markdown(self, held_rereads: HeldRereads) -> None:
            assert (
                select_source_line(held_rereads.markdown_before),
                select_source_line(held_rereads.markdown_once_landed),
            ) == (SOURCE_OF_THE_FIRST_READINGS, SOURCE_ONCE_A_PAGE_IS_READ_AGAIN)

    class TestWhenItIsAskedAgainWhileItsReReadIsPending:
        def test_should_answer_with_its_re_read_as_it_was(self, rereads_asked_again: RereadsAskedAgain) -> None:
            assert (
                rereads_asked_again.answer_for_the_page_being_read.body["reread"],
                rereads_asked_again.answer_for_the_waiting_page.body["reread"],
            ) == (READING_REREAD_JSON, WAITING_REREAD_JSON)

        def test_should_read_each_page_once_in_the_order_its_re_read_was_first_asked(
            self, rereads_asked_again: RereadsAskedAgain
        ) -> None:
            assert rereads_asked_again.heights_read_once_released == [
                measure_page_height(REREAD_PAGE_NUMBER),
                measure_page_height(WAITING_PAGE_NUMBER),
                measure_page_height(LATER_WAITING_PAGE_NUMBER),
            ]

    class TestWhenItsReReadFailsEachTime:
        def test_should_keep_it_read_in_its_book_without_the_error_of_a_failed_first_reading(
            self, failed_reread: FailedReread
        ) -> None:
            page = failed_reread.page_once_failed
            assert (page["status"], page["error"], page["in_document"]) == ("done", None, True)

        def test_should_report_the_failed_re_read_with_its_error(self, failed_reread: FailedReread) -> None:
            assert failed_reread.page_once_failed["reread"] == {
                "state": "failed",
                "error": FAILURE_MESSAGE,
                "document_reread_id": None,
            }

        def test_should_try_it_as_many_times_as_a_first_reading(self, failed_reread: FailedReread) -> None:
            assert failed_reread.attempt_count == MAX_OCR_RETRIES + 1

        def test_should_keep_its_current_reading(self, failed_reread: FailedReread) -> None:
            assert failed_reread.page_once_failed["reading_engine"] == FIRST_ENGINE_JSON

        def test_should_keep_its_text_in_the_document_s_markdown(self, failed_reread: FailedReread) -> None:
            assert failed_reread.markdown_once_failed == failed_reread.markdown_before

        class TestWhenItIsTriedAgain:
            def test_should_make_its_re_read_wait_again(self, failed_reread: FailedReread) -> None:
                answer = failed_reread.answer_to_try_again
                assert (answer.status, answer.body["reread"]) == (202, WAITING_REREAD_JSON)

            def test_should_read_it_again_with_the_current_engine(self, failed_reread: FailedReread) -> None:
                page = failed_reread.page_tried_again
                assert (page["reading_engine"], page["reread"]) == (SECOND_ENGINE_JSON, None)

    class TestWhenTheOcrRefusesIt:
        def test_should_fail_its_re_read_at_once(self, refused_reread: RefusedReread) -> None:
            reread = refused_reread.page_once_refused["reread"]
            assert (
                refused_reread.attempt_count,
                reread["state"],
                reread["error"].startswith(REFUSAL_MESSAGE_START),
            ) == (
                1,
                "failed",
                True,
            )

        def test_should_keep_it_read_in_its_book(self, refused_reread: RefusedReread) -> None:
            page = refused_reread.page_once_refused
            assert (page["status"], page["error"], page["in_document"]) == ("done", None, True)

    class TestWhenTheApiRestartsWhileItsReReadIsPending:
        def test_should_hold_its_re_read_pending_at_the_stop(self, restarted_reread: RestartedReread) -> None:
            assert has_pending_reread(restarted_reread.page_at_the_stop) is True

        def test_should_read_it_once_the_api_is_back(self, restarted_reread: RestartedReread) -> None:
            assert restarted_reread.heights_read_after_the_restart == [measure_page_height(REREAD_PAGE_NUMBER)]

        def test_should_make_the_new_reading_its_current_one_and_drop_its_request(
            self, restarted_reread: RestartedReread
        ) -> None:
            page = restarted_reread.page_after_the_restart
            assert (
                restarted_reread.reading_id_after not in (None, restarted_reread.reading_id_before),
                page["reread"],
            ) == (True, None)


class TestTheLibrary:
    class TestWhenAPageOfItsOlderBookIsReadAgain:
        def test_should_keep_each_book_in_its_place_with_its_last_update(self, library_order: LibraryOrder) -> None:
            assert (len(library_order.documents_before), library_order.documents_once_landed) == (
                2,
                library_order.documents_before,
            )

        def test_should_read_it_again(self, library_order: LibraryOrder) -> None:
            assert library_order.landed_page["reading_engine"] == SECOND_ENGINE_JSON
