"""The journal of a page's readings, written as the OCR loop changes the page's current reading: with the real app,
the OCR loop and the fake sandbox on a Unix socket, read from the database once the api has stopped. The journal of
an adopted reading is read in test_api_adoption.py."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from scanmylib.devtools.fake_ocr import FakeOcrServer
from scanmylib.domain.reading_journal import ReadingChangeCause, ReadingChangeRecord
from scanmylib.domain.readings import EngineIdentity
from support import (
    AUTH,
    create_document,
    page_image,
    read_page_record,
    read_reading_changes,
    running_api,
    upload,
    wait_until_processed,
)

REREAD_PAGE_NUMBER = 1
TURNED_PAGE_NUMBER = 2
QUARTER_TURN_DEGREES = 90
FIRST_ENGINE = EngineIdentity(name="fake-ocr", model="FakeOCR", pipeline_version="0")
SECOND_MODEL = "FakeOCR-2"
SECOND_PIPELINE_VERSION = "1"
SECOND_ENGINE = EngineIdentity(name="fake-ocr", model=SECOND_MODEL, pipeline_version=SECOND_PIPELINE_VERSION)


def switch_to_the_second_engine(fake_ocr: FakeOcrServer) -> None:
    fake_ocr.model, fake_ocr.pipeline_version = SECOND_MODEL, SECOND_PIPELINE_VERSION


@dataclass(frozen=True)
class JournalsOfABook:
    reread_page_changes: list[ReadingChangeRecord]
    reread_page_reading_id: str | None
    turned_page_changes: list[ReadingChangeRecord]
    turned_page_reading_id: str | None


@pytest.fixture(scope="module")
def journals_of_a_book(tmp_path_factory: pytest.TempPathFactory) -> JournalsOfABook:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client = api.client
        document_id = create_document(client)
        reread_page_id = upload(client, document_id, page_image(REREAD_PAGE_NUMBER)).json()["id"]
        turned_page_id = upload(client, document_id, page_image(TURNED_PAGE_NUMBER)).json()["id"]
        wait_until_processed(client, document_id)
        switch_to_the_second_engine(api.fake_ocr)
        client.post(f"/api/pages/{reread_page_id}/reprocess", headers=AUTH).raise_for_status()
        client.patch(
            f"/api/pages/{turned_page_id}", json={"rotation": QUARTER_TURN_DEGREES}, headers=AUTH
        ).raise_for_status()
        wait_until_processed(client, document_id)
    return JournalsOfABook(
        reread_page_changes=read_reading_changes(api.settings, reread_page_id),
        reread_page_reading_id=read_page_record(api.settings, reread_page_id).reading_id,
        turned_page_changes=read_reading_changes(api.settings, turned_page_id),
        turned_page_reading_id=read_page_record(api.settings, turned_page_id).reading_id,
    )


class TestTheJournalOfAPage:
    class TestWhenThePageIsReadThenReadAgain:
        def test_should_hold_a_line_of_its_first_reading_then_one_of_its_re_read(
            self, journals_of_a_book: JournalsOfABook
        ) -> None:
            assert [change.cause for change in journals_of_a_book.reread_page_changes] == [
                ReadingChangeCause.FIRST_READING,
                ReadingChangeCause.REREAD,
            ]

        def test_should_lead_from_no_reading_to_its_first_reading_then_from_that_one_to_its_current_one(
            self, journals_of_a_book: JournalsOfABook
        ) -> None:
            first_change, reread_change = journals_of_a_book.reread_page_changes
            assert (
                first_change.from_reading,
                None if reread_change.from_reading is None else reread_change.from_reading.id,
                reread_change.to_reading.id,
            ) == (None, first_change.to_reading.id, journals_of_a_book.reread_page_reading_id)

        def test_should_name_the_engine_of_each_reading_it_took(self, journals_of_a_book: JournalsOfABook) -> None:
            assert [change.to_reading.engine for change in journals_of_a_book.reread_page_changes] == [
                FIRST_ENGINE,
                SECOND_ENGINE,
            ]

    class TestWhenThePageIsTurnedOnceRead:
        def test_should_hold_a_line_of_its_first_reading_then_one_of_its_rotation(
            self, journals_of_a_book: JournalsOfABook
        ) -> None:
            assert [change.cause for change in journals_of_a_book.turned_page_changes] == [
                ReadingChangeCause.FIRST_READING,
                ReadingChangeCause.ROTATION,
            ]

        def test_should_lead_to_the_reading_of_the_turned_page_from_the_one_it_left(
            self, journals_of_a_book: JournalsOfABook
        ) -> None:
            first_change, rotation_change = journals_of_a_book.turned_page_changes
            assert (
                None if rotation_change.from_reading is None else rotation_change.from_reading.id,
                rotation_change.to_reading.id,
            ) == (first_change.to_reading.id, journals_of_a_book.turned_page_reading_id)
