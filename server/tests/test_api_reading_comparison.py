"""The comparison of a reading of a page with its current one, given by the HTTP API: with the real app, the OCR loop
and the fake sandbox on a Unix socket, whose text revision makes a page read again differ from its first reading."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from hostile_markup import parse_markup
from scanmylib.devtools.fake_ocr import FakeOcrServer
from support import (
    AUTH,
    Answer,
    capture_answer,
    create_document,
    page_image,
    running_api,
    upload,
    wait_for,
    wait_until_processed,
)

READ_PAGE_NUMBER = 1
UNREAD_PAGE_NUMBER = 2
REVISED_TEXT = 1
SECOND_MODEL = "FakeOCR-2"
SECOND_PIPELINE_VERSION = "1"
UNKNOWN_PAGE_ID = "9f000000-0000-4000-8000-000000000000"
UNKNOWN_READING_ID = "9e000000-0000-4000-8000-000000000000"
MARKS = frozenset({"ins", "del"})


@dataclass(frozen=True)
class ComparedReadings:
    page_id: str
    earlier_reading_id: str
    current_reading_id: str
    earlier_markdown: str
    current_markdown: str
    comparison: dict[str, Any]
    comparison_with_itself: dict[str, Any]
    unknown_reading: Answer
    unknown_page: Answer
    page_being_read: Answer


def read_with_a_revised_text_by_a_second_engine(fake_ocr: FakeOcrServer) -> None:
    fake_ocr.model, fake_ocr.pipeline_version = SECOND_MODEL, SECOND_PIPELINE_VERSION
    fake_ocr.text_revision = REVISED_TEXT


def list_sources(html: str) -> list[str | None]:
    return [dict(attributes).get("src") for tag, attributes in parse_markup(html).tags if tag == "img"]


def list_marks(html: str) -> list[str]:
    return [tag for tag, _ in parse_markup(html).tags if tag in MARKS]


@pytest.fixture(scope="module")
def compared_readings(tmp_path_factory: pytest.TempPathFactory) -> ComparedReadings:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client, fake_ocr = api.client, api.fake_ocr
        document_id = create_document(client, kind="book", unwarp=True)
        page_id = upload(client, document_id, page_image(READ_PAGE_NUMBER)).json()["id"]
        wait_until_processed(client, document_id)
        read_with_a_revised_text_by_a_second_engine(fake_ocr)
        client.post(f"/api/pages/{page_id}/reprocess", headers=AUTH).raise_for_status()
        wait_until_processed(client, document_id)
        readings_url = f"/api/pages/{page_id}/readings"
        earlier_reading_id, current_reading_id = (
            reading["id"] for reading in client.get(readings_url, headers=AUTH).json()["readings"]
        )
        requests_before = len(fake_ocr.requests)
        fake_ocr.parses_released.clear()
        try:
            unread_page_id = upload(client, document_id, page_image(UNREAD_PAGE_NUMBER)).json()["id"]
            wait_for(lambda: len(fake_ocr.requests) > requests_before)
            page_being_read = capture_answer(
                client.get(f"/api/pages/{unread_page_id}/readings/{earlier_reading_id}/comparison", headers=AUTH)
            )
        finally:
            fake_ocr.parses_released.set()
        wait_until_processed(client, document_id)
        return ComparedReadings(
            page_id=page_id,
            earlier_reading_id=earlier_reading_id,
            current_reading_id=current_reading_id,
            earlier_markdown=client.get(f"{readings_url}/{earlier_reading_id}", headers=AUTH).json()["markdown"],
            current_markdown=client.get(f"{readings_url}/{current_reading_id}", headers=AUTH).json()["markdown"],
            comparison=client.get(f"{readings_url}/{earlier_reading_id}/comparison", headers=AUTH).json(),
            comparison_with_itself=client.get(f"{readings_url}/{current_reading_id}/comparison", headers=AUTH).json(),
            unknown_reading=capture_answer(client.get(f"{readings_url}/{UNKNOWN_READING_ID}/comparison", headers=AUTH)),
            unknown_page=capture_answer(
                client.get(f"/api/pages/{UNKNOWN_PAGE_ID}/readings/{earlier_reading_id}/comparison", headers=AUTH)
            ),
            page_being_read=page_being_read,
        )


class TestTheComparisonOfAPageSReadings:
    class TestWhenAnEarlierReadingIsComparedWithTheCurrentOne:
        def test_should_name_the_reading_of_each_side(self, compared_readings: ComparedReadings) -> None:
            comparison = compared_readings.comparison
            assert (comparison["current"]["reading_id"], comparison["picked"]["reading_id"]) == (
                compared_readings.current_reading_id,
                compared_readings.earlier_reading_id,
            )

        def test_should_say_that_it_marked_the_differences(self, compared_readings: ComparedReadings) -> None:
            assert compared_readings.comparison["is_marked"] is True

        def test_should_mark_the_changed_word_on_each_side(self, compared_readings: ComparedReadings) -> None:
            comparison = compared_readings.comparison
            assert (
                "The <ins>joiner</ins> measures" in comparison["current"]["html"],
                "The <del>carpenter</del> measures" in comparison["picked"]["html"],
            ) == (True, True)

        def test_should_shorten_the_added_paragraph_with_the_count_of_its_hidden_characters(
            self, compared_readings: ComparedReadings
        ) -> None:
            assert (
                '<ins>The mill stood dry on its hill, its</ins> <span class="hidden-characters" data-count="359">'
                in compared_readings.comparison["current"]["html"]
            )

        def test_should_point_each_side_s_illustration_at_the_files_of_its_reading(
            self, compared_readings: ComparedReadings
        ) -> None:
            comparison = compared_readings.comparison
            readings_url = f"/api/pages/{compared_readings.page_id}/readings"
            assert [
                source.removesuffix(source.rsplit("/", 1)[-1])
                for side in ("current", "picked")
                for source in list_sources(comparison[side]["html"])
                if source is not None
            ] == [
                f"{readings_url}/{compared_readings.current_reading_id}/files/images/",
                f"{readings_url}/{compared_readings.earlier_reading_id}/files/images/",
            ]

        def test_should_give_the_length_of_each_reading_s_text(self, compared_readings: ComparedReadings) -> None:
            comparison = compared_readings.comparison
            assert (comparison["current"]["characters"], comparison["picked"]["characters"]) == (
                len(compared_readings.current_markdown),
                len(compared_readings.earlier_markdown),
            )

    class TestWhenTheCurrentReadingIsComparedWithItself:
        def test_should_mark_nothing_and_say_that_there_was_nothing_to_mark(
            self, compared_readings: ComparedReadings
        ) -> None:
            comparison = compared_readings.comparison_with_itself
            assert (
                comparison["is_marked"],
                list_marks(comparison["current"]["html"]) + list_marks(comparison["picked"]["html"]),
            ) == (True, [])

    class TestWhenTheReadingIsNotThePageS:
        def test_should_refuse_to_compare_it(self, compared_readings: ComparedReadings) -> None:
            assert compared_readings.unknown_reading == Answer(404, {"detail": "the page has no reading of this id"})

    class TestWhenThePageDoesNotExist:
        def test_should_refuse_to_compare_its_readings(self, compared_readings: ComparedReadings) -> None:
            assert compared_readings.unknown_page == Answer(404, {"detail": "page not found"})

    class TestWhenThePageHasNoCurrentReadingYet:
        def test_should_refuse_to_compare_since_there_is_nothing_to_compare_with(
            self, compared_readings: ComparedReadings
        ) -> None:
            assert compared_readings.page_being_read == Answer(
                409, {"detail": "the page has no current reading to compare with"}
            )
