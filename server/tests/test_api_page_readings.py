"""The readings of a page, given by the HTTP API with their text and their illustrations: with the real app, the OCR
loop and the fake sandbox on a Unix socket, for pages that the api read, and for a page of a library written before
the store (version_2_library.py), whose reading the api imports when it starts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from scanmylib.adapters.filesystem.store import STORE_DIR
from scanmylib.devtools.fake_ocr import FakeOcrServer
from support import (
    AUTH,
    Answer,
    capture_answer,
    capturing_the_reconciliation_s_log,
    create_document,
    page_image,
    preparing_settings,
    running_api,
    select_summaries,
    upload,
    wait_for,
    wait_until_processed,
)
from version_2_library import Version2Document, build_version_2_library, make_read_page

REREAD_PAGE_NUMBER = 1
TURNED_PAGE_NUMBER = 2
QUARTER_TURN_DEGREES = 90
DEFAULT_MAX_SIDE_PIXELS = 4096
SECOND_MODEL = "FakeOCR-2"
SECOND_PIPELINE_VERSION = "1"
FIRST_ENGINE_JSON = {"name": "fake-ocr", "model": "FakeOCR", "pipeline_version": "0"}
SECOND_ENGINE_JSON = {"name": "fake-ocr", "model": SECOND_MODEL, "pipeline_version": SECOND_PIPELINE_VERSION}
SETTINGS_OF_AN_UNWARPED_BOOK_AS_SCANNED = {
    "unwarp": True,
    "detect_orientation": True,
    "max_side_pixels": DEFAULT_MAX_SIDE_PIXELS,
}
SETTINGS_OF_AN_UNWARPED_BOOK_TURNED = {**SETTINGS_OF_AN_UNWARPED_BOOK_AS_SCANNED, "detect_orientation": False}
SETTINGS_OF_A_BOOK_LEFT_CURVED_AS_SCANNED = {**SETTINGS_OF_AN_UNWARPED_BOOK_AS_SCANNED, "unwarp": False}
UNKNOWN_PAGE_ID = "9f000000-0000-4000-8000-000000000000"
IMPORTED_PAGE = make_read_page("1a000000-0000-4000-8000-000000000000", 3)
OLDER_LIBRARY_BOOK = Version2Document(
    id="0a000000-0000-4000-8000-000000000000",
    slug="example-book",
    title="Example Book",
    author="Jane Doe",
    pages=(IMPORTED_PAGE,),
)
IMPORTED_MARKDOWN = "" if IMPORTED_PAGE.ocr_output is None else IMPORTED_PAGE.ocr_output.markdown
IMPORTED_ILLUSTRATIONS = {} if IMPORTED_PAGE.ocr_output is None else dict(IMPORTED_PAGE.ocr_output.illustrations)
(IMPORTED_ILLUSTRATION_NAME,) = IMPORTED_ILLUSTRATIONS
UNRECORDED_ILLUSTRATION_NAME = f"{IMPORTED_PAGE.key}_9.jpg"


def switch_to_the_second_engine(fake_ocr: FakeOcrServer) -> None:
    fake_ocr.model, fake_ocr.pipeline_version = SECOND_MODEL, SECOND_PIPELINE_VERSION


def list_reading_ids_of_the_journal(journal: dict[str, Any]) -> list[str]:
    return [change["to_reading"]["id"] for change in journal["changes"]]


@dataclass(frozen=True)
class PagesReadTwice:
    reread_page_id: str
    reread_page_readings: dict[str, Any]
    reread_page_journal_reading_ids: list[str]
    reread_page_summary_moment: str
    turned_page_readings: dict[str, Any]
    unknown_page_readings: Answer
    reading_of_another_page: Answer
    illustration_of_another_page_s_reading: Answer


@dataclass(frozen=True)
class IllustrationAnswer:
    status: int
    media_type: str | None
    cache_control: str | None
    content: bytes


@dataclass(frozen=True)
class ImportedPageReadAgain:
    readings_once_imported: dict[str, Any]
    readings_once_read_again: dict[str, Any]
    imported_reading: Answer
    imported_illustration: IllustrationAnswer
    unrecorded_illustration: Answer
    imported_reading_once_its_text_is_lost: Answer


@pytest.fixture(scope="module")
def pages_read_twice(tmp_path_factory: pytest.TempPathFactory) -> PagesReadTwice:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client = api.client
        document_id = create_document(client, kind="book", unwarp=True)
        reread_page_id = upload(client, document_id, page_image(REREAD_PAGE_NUMBER)).json()["id"]
        turned_page_id = upload(client, document_id, page_image(TURNED_PAGE_NUMBER)).json()["id"]
        wait_until_processed(client, document_id)
        switch_to_the_second_engine(api.fake_ocr)
        client.post(f"/api/pages/{reread_page_id}/reprocess", headers=AUTH).raise_for_status()
        client.patch(
            f"/api/pages/{turned_page_id}", json={"rotation": QUARTER_TURN_DEGREES}, headers=AUTH
        ).raise_for_status()
        wait_until_processed(client, document_id)
        turned_page_journal = client.get(f"/api/pages/{turned_page_id}/journal", headers=AUTH).json()
        another_page_s_reading_url = (
            f"/api/pages/{reread_page_id}/readings/{list_reading_ids_of_the_journal(turned_page_journal)[0]}"
        )
        return PagesReadTwice(
            reread_page_id=reread_page_id,
            reread_page_readings=client.get(f"/api/pages/{reread_page_id}/readings", headers=AUTH).json(),
            reread_page_journal_reading_ids=list_reading_ids_of_the_journal(
                client.get(f"/api/pages/{reread_page_id}/journal", headers=AUTH).json()
            ),
            reread_page_summary_moment=client.get(f"/api/pages/{reread_page_id}", headers=AUTH).json()["ocr"]["at"],
            turned_page_readings=client.get(f"/api/pages/{turned_page_id}/readings", headers=AUTH).json(),
            unknown_page_readings=capture_answer(client.get(f"/api/pages/{UNKNOWN_PAGE_ID}/readings", headers=AUTH)),
            reading_of_another_page=capture_answer(client.get(another_page_s_reading_url, headers=AUTH)),
            illustration_of_another_page_s_reading=capture_answer(
                client.get(f"{another_page_s_reading_url}/files/images/{UNRECORDED_ILLUSTRATION_NAME}", headers=AUTH)
            ),
        )


@pytest.fixture(scope="module")
def imported_page_read_again(tmp_path_factory: pytest.TempPathFactory) -> ImportedPageReadAgain:
    directory = tmp_path_factory.mktemp("api")
    with preparing_settings(directory) as settings:
        build_version_2_library(settings, [OLDER_LIBRARY_BOOK])
    with capturing_the_reconciliation_s_log() as records, running_api(directory) as api:
        wait_for(lambda: select_summaries(records))
        client = api.client
        page_url = f"/api/pages/{IMPORTED_PAGE.id}"
        readings_once_imported = client.get(f"{page_url}/readings", headers=AUTH).json()
        (imported_reading_id,) = (reading["id"] for reading in readings_once_imported["readings"])
        client.post(f"{page_url}/reprocess", headers=AUTH).raise_for_status()
        wait_until_processed(client, OLDER_LIBRARY_BOOK.id)
        imported_reading_url = f"{page_url}/readings/{imported_reading_id}"
        imported_reading = capture_answer(client.get(imported_reading_url, headers=AUTH))
        illustration = client.get(f"{imported_reading_url}/files/images/{IMPORTED_ILLUSTRATION_NAME}", headers=AUTH)
        unrecorded_illustration = capture_answer(
            client.get(f"{imported_reading_url}/files/images/{UNRECORDED_ILLUSTRATION_NAME}", headers=AUTH)
        )
        stored_reading = (
            api.settings.library_dir / STORE_DIR / OLDER_LIBRARY_BOOK.id / IMPORTED_PAGE.id / "readings"
        ) / imported_reading_id
        (stored_reading / IMPORTED_PAGE.markdown_path).unlink()
        return ImportedPageReadAgain(
            readings_once_imported=readings_once_imported,
            readings_once_read_again=client.get(f"{page_url}/readings", headers=AUTH).json(),
            imported_reading=imported_reading,
            imported_illustration=IllustrationAnswer(
                status=illustration.status_code,
                media_type=illustration.headers.get("content-type"),
                cache_control=illustration.headers.get("cache-control"),
                content=illustration.content,
            ),
            unrecorded_illustration=unrecorded_illustration,
            imported_reading_once_its_text_is_lost=capture_answer(client.get(imported_reading_url, headers=AUTH)),
        )


class TestTheReadingsOfAPage:
    class TestWhenThePageIsReadThenReadAgainByAnotherEngine:
        def test_should_list_its_readings_oldest_first_the_one_it_read_again_last_and_current(
            self, pages_read_twice: PagesReadTwice
        ) -> None:
            readings = pages_read_twice.reread_page_readings["readings"]
            assert [(reading["id"], reading["current"]) for reading in readings] == [
                (pages_read_twice.reread_page_journal_reading_ids[0], False),
                (pages_read_twice.reread_page_journal_reading_ids[1], True),
            ]

        def test_should_give_each_the_identity_of_the_engine_that_made_it(
            self, pages_read_twice: PagesReadTwice
        ) -> None:
            readings = pages_read_twice.reread_page_readings["readings"]
            assert [reading["engine"] for reading in readings] == [FIRST_ENGINE_JSON, SECOND_ENGINE_JSON]

        def test_should_give_each_the_settings_it_was_read_with_as_its_document_and_the_api_s_size_limit_ask(
            self, pages_read_twice: PagesReadTwice
        ) -> None:
            readings = pages_read_twice.reread_page_readings["readings"]
            assert [reading["settings"] for reading in readings] == [SETTINGS_OF_AN_UNWARPED_BOOK_AS_SCANNED] * 2

        def test_should_say_that_each_was_made_at_the_page_s_rotation(self, pages_read_twice: PagesReadTwice) -> None:
            readings = pages_read_twice.reread_page_readings["readings"]
            assert [(reading["rotation"], reading["matches_page_rotation"]) for reading in readings] == [
                (0, True),
                (0, True),
            ]

        def test_should_say_that_neither_was_imported(self, pages_read_twice: PagesReadTwice) -> None:
            readings = pages_read_twice.reread_page_readings["readings"]
            assert [reading["imported"] for reading in readings] == [False, False]

        def test_should_date_the_current_reading_at_the_moment_its_page_s_summary_gives(
            self, pages_read_twice: PagesReadTwice
        ) -> None:
            current_reading = pages_read_twice.reread_page_readings["readings"][-1]
            assert current_reading["created_at"] == pages_read_twice.reread_page_summary_moment

        def test_should_name_the_page_they_are_of(self, pages_read_twice: PagesReadTwice) -> None:
            assert pages_read_twice.reread_page_readings["page_id"] == pages_read_twice.reread_page_id

    class TestWhenThePageIsTurnedOnceRead:
        def test_should_say_that_its_earlier_reading_was_made_at_another_rotation_than_the_page_s(
            self, pages_read_twice: PagesReadTwice
        ) -> None:
            readings = pages_read_twice.turned_page_readings["readings"]
            assert [(reading["rotation"], reading["matches_page_rotation"]) for reading in readings] == [
                (0, False),
                (QUARTER_TURN_DEGREES, True),
            ]

        def test_should_have_asked_the_engine_to_detect_the_orientation_of_the_page_as_scanned_only(
            self, pages_read_twice: PagesReadTwice
        ) -> None:
            readings = pages_read_twice.turned_page_readings["readings"]
            assert [reading["settings"] for reading in readings] == [
                SETTINGS_OF_AN_UNWARPED_BOOK_AS_SCANNED,
                SETTINGS_OF_AN_UNWARPED_BOOK_TURNED,
            ]

    class TestWhenThePageDoesNotExist:
        def test_should_refuse_to_list_its_readings(self, pages_read_twice: PagesReadTwice) -> None:
            assert pages_read_twice.unknown_page_readings == Answer(404, {"detail": "page not found"})

    class TestWhenTheReadingIsAnotherPageS:
        def test_should_refuse_to_give_it_under_this_page(self, pages_read_twice: PagesReadTwice) -> None:
            assert pages_read_twice.reading_of_another_page == Answer(
                404, {"detail": "the page has no reading of this id"}
            )

        def test_should_refuse_to_give_its_illustrations_under_this_page(
            self, pages_read_twice: PagesReadTwice
        ) -> None:
            assert pages_read_twice.illustration_of_another_page_s_reading == Answer(
                404, {"detail": "the page has no reading of this id"}
            )

    class TestWhenThePageOfAnOlderLibraryIsImported:
        def test_should_list_its_imported_reading_as_its_current_one_with_its_settings_unknown(
            self, imported_page_read_again: ImportedPageReadAgain
        ) -> None:
            readings = imported_page_read_again.readings_once_imported["readings"]
            assert [(reading["current"], reading["imported"], reading["settings"]) for reading in readings] == [
                (True, True, None)
            ]

        class TestWhenItIsReadAgain:
            def test_should_list_the_imported_reading_first_then_the_new_one_current_with_its_settings(
                self, imported_page_read_again: ImportedPageReadAgain
            ) -> None:
                readings = imported_page_read_again.readings_once_read_again["readings"]
                assert [(reading["current"], reading["imported"], reading["settings"]) for reading in readings] == [
                    (False, True, None),
                    (True, False, SETTINGS_OF_A_BOOK_LEFT_CURVED_AS_SCANNED),
                ]

            def test_should_give_the_text_of_the_imported_reading_as_the_older_library_held_it(
                self, imported_page_read_again: ImportedPageReadAgain
            ) -> None:
                imported_reading = imported_page_read_again.imported_reading
                assert (imported_reading.status, imported_reading.body["markdown"]) == (200, IMPORTED_MARKDOWN)

            def test_should_give_the_imported_reading_with_its_description(
                self, imported_page_read_again: ImportedPageReadAgain
            ) -> None:
                imported_reading = imported_page_read_again.imported_reading.body
                assert {name: imported_reading[name] for name in ("current", "imported", "settings")} == {
                    "current": False,
                    "imported": True,
                    "settings": None,
                }

            def test_should_give_an_illustration_of_the_imported_reading_as_the_older_library_held_it(
                self, imported_page_read_again: ImportedPageReadAgain
            ) -> None:
                illustration = imported_page_read_again.imported_illustration
                assert (illustration.status, illustration.media_type, illustration.content) == (
                    200,
                    "image/jpeg",
                    IMPORTED_ILLUSTRATIONS[IMPORTED_ILLUSTRATION_NAME],
                )

            def test_should_let_the_browser_keep_an_illustration_since_a_reading_never_changes(
                self, imported_page_read_again: ImportedPageReadAgain
            ) -> None:
                assert imported_page_read_again.imported_illustration.cache_control == "private, max-age=86400"

            def test_should_refuse_an_illustration_that_the_reading_does_not_record(
                self, imported_page_read_again: ImportedPageReadAgain
            ) -> None:
                assert imported_page_read_again.unrecorded_illustration == Answer(
                    404, {"detail": "the reading records no illustration of this name"}
                )

            class TestWhenTheStoreLosesTheTextOfTheImportedReading:
                def test_should_say_that_the_store_lacks_it(
                    self, imported_page_read_again: ImportedPageReadAgain
                ) -> None:
                    assert imported_page_read_again.imported_reading_once_its_text_is_lost == Answer(
                        404, {"detail": "the store lacks the text of this reading"}
                    )
