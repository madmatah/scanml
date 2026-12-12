"""The owner's choice of a page's current reading, and the end of the kept state it brings, through the HTTP API:
with the real app, the OCR loop and the fake sandbox on a Unix socket, which reads a second engine's text, revised, once
a test switches it."""

from __future__ import annotations

import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePath
from typing import Any

import pytest
from fastapi.testclient import TestClient

from scanmylib.adapters.filesystem.library_files import FilesystemLibrary
from scanmylib.adapters.filesystem.store import STORE_DIR
from scanmylib.devtools.fake_ocr import FakeOcrServer
from scanmylib.domain import timestamps
from support import (
    AUTH,
    AdjustableClock,
    Answer,
    build_client,
    capture_answer,
    create_document,
    identify,
    page_image,
    preparing_settings,
    read_until,
    running_api,
    serving_fake_ocr,
    upload,
    wait_for,
    wait_until_assembled,
    wait_until_processed,
)

PAGE_NUMBER = 7
OTHER_PAGE_NUMBER = 8
QUARTER_TURN_DEGREES = 90
SECOND_MODEL = "FakeOCR-2"
SECOND_PIPELINE_VERSION = "1"
REVISED_TEXT = 1
FIRST_TEXT = 0
FIRST_ENGINE_JSON = {"name": "fake-ocr", "model": "FakeOCR", "pipeline_version": "0"}
SECOND_ENGINE_JSON = {"name": "fake-ocr", "model": SECOND_MODEL, "pipeline_version": SECOND_PIPELINE_VERSION}
FIRST_TEXT_SENTENCE = "The carpenter measures"
REVISED_TEXT_SENTENCE = "The joiner measures"
OFFSET = timezone(timedelta(hours=2))
START_MOMENT = datetime(2026, 12, 6, 9, 0, 0, tzinfo=OFFSET)
REREAD_MOMENT = datetime(2026, 12, 6, 9, 45, 0, tzinfo=OFFSET)
CHOICE_MOMENT = datetime(2026, 12, 6, 10, 30, 0, tzinfo=OFFSET)
UNKNOWN_PAGE_ID = "9f000000-0000-4000-8000-000000000000"
UNKNOWN_READING_ID = "9e000000-0000-4000-8000-000000000000"
MALFORMED_READING_ID = "the-first-reading"
#: A status that the OCR loop takes as the sandbox's refusal of the scan, which fails the page at once.
REFUSAL_STATUS = 400


def switch_to_the_second_engine(fake_ocr: FakeOcrServer) -> None:
    fake_ocr.model, fake_ocr.pipeline_version, fake_ocr.text_revision = (
        SECOND_MODEL,
        SECOND_PIPELINE_VERSION,
        REVISED_TEXT,
    )


def read_page(client: TestClient, page_id: str) -> dict[str, Any]:
    page: dict[str, Any] = client.get(f"/api/pages/{page_id}", headers=AUTH).json()
    return page


def list_readings(client: TestClient, page_id: str) -> list[dict[str, Any]]:
    readings: list[dict[str, Any]] = client.get(f"/api/pages/{page_id}/readings", headers=AUTH).json()["readings"]
    return readings


def list_reading_ids(client: TestClient, page_id: str) -> list[str]:
    return [reading["id"] for reading in list_readings(client, page_id)]


def read_journal(client: TestClient, page_id: str) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = client.get(f"/api/pages/{page_id}/journal", headers=AUTH).json()["changes"]
    return changes


def list_causes(journal: Sequence[dict[str, Any]]) -> list[str]:
    return [change["cause"] for change in journal]


def choose(client: TestClient, page_id: str, reading_id: str) -> Answer:
    return capture_answer(
        client.put(f"/api/pages/{page_id}/current-reading", json={"reading_id": reading_id}, headers=AUTH)
    )


def read_document_markdown(client: TestClient, document_id: str) -> str:
    return client.get(f"/api/documents/{document_id}/markdown", headers=AUTH).text


def ask_to_read_again(client: TestClient, page_id: str) -> None:
    client.post(f"/api/pages/{page_id}/reprocess", headers=AUTH).raise_for_status()


def turn(client: TestClient, page_id: str, rotation: int) -> None:
    client.patch(f"/api/pages/{page_id}", json={"rotation": rotation}, headers=AUTH).raise_for_status()


def wait_until_its_reread_is_being_read(client: TestClient, page_id: str) -> None:
    read_until(
        lambda: read_page(client, page_id),
        lambda page: page["reread"] is not None and page["reread"]["state"] == "reading",
    )


def locate_stored_markdown(library: Path, document_id: str, page: dict[str, Any], reading_id: str) -> Path:
    page_id: str = page["id"]
    key: str = page["key"]
    return library / STORE_DIR / document_id / page_id / "readings" / reading_id / "pages" / f"{key}.md"


def locate_published_markdown(settings_library: Path, slug: str, page: dict[str, Any]) -> Path:
    return settings_library / slug / "pages" / f"{page['key']}.md"


def read_the_page_then_again_by_the_second_engine(client: TestClient, fake_ocr: FakeOcrServer) -> tuple[str, str]:
    document_id = create_document(client, kind="book")
    page_id = upload(client, document_id, page_image(PAGE_NUMBER)).json()["id"]
    wait_until_processed(client, document_id)
    switch_to_the_second_engine(fake_ocr)
    ask_to_read_again(client, page_id)
    wait_until_processed(client, document_id)
    return document_id, page_id


@dataclass(frozen=True)
class EarlierReadingChosen:
    earlier_reading_id: str
    later_reading_id: str
    reread_before_the_choice: dict[str, Any] | None
    markdown_before_the_choice: str
    choice: Answer
    retry: Answer
    journal_after_the_retry: list[dict[str, Any]]
    page: dict[str, Any]
    readings: list[dict[str, Any]]
    journal: list[dict[str, Any]]
    document_markdown: str
    document_updated_at: str


@dataclass(frozen=True)
class RefusedChoices:
    page_before: dict[str, Any]
    journal_before: list[dict[str, Any]]
    reading_at_another_rotation: Answer
    unknown_reading: Answer
    reading_of_another_page: Answer
    malformed_reading_id_status: int
    unknown_page: Answer
    page_after: dict[str, Any]
    journal_after: list[dict[str, Any]]
    reading_whose_text_the_store_lacks: Answer
    reading_of_a_page_being_read: Answer


@dataclass(frozen=True)
class ChoiceRacingARotation:
    earlier_reading_id: str
    later_reading_id: str
    choice: Answer
    published_reading_ids: list[str]
    page: dict[str, Any]
    journal: list[dict[str, Any]]
    is_the_published_markdown_the_later_reading_s: bool


@dataclass(frozen=True)
class ChoiceDuringAReread:
    earlier_reading_id: str
    choice: Answer
    page: dict[str, Any]
    journal: list[dict[str, Any]]
    reading_count: int


@pytest.fixture(scope="module")
def earlier_reading_chosen(tmp_path_factory: pytest.TempPathFactory) -> EarlierReadingChosen:
    clock = AdjustableClock(START_MOMENT)
    with (
        preparing_settings(tmp_path_factory.mktemp("api")) as settings,
        serving_fake_ocr(settings.ocr_socket) as fake_ocr,
        build_client(settings, clock) as client,
    ):
        document_id = create_document(client, kind="book")
        page_id = upload(client, document_id, page_image(PAGE_NUMBER)).json()["id"]
        wait_until_processed(client, document_id)
        clock.move_to(REREAD_MOMENT)
        switch_to_the_second_engine(fake_ocr)
        ask_to_read_again(client, page_id)
        wait_until_processed(client, document_id)
        fake_ocr.text_revision = FIRST_TEXT
        other_page_id = upload(client, document_id, page_image(OTHER_PAGE_NUMBER)).json()["id"]
        wait_until_processed(client, document_id)
        earlier_reading_id, later_reading_id = list_reading_ids(client, page_id)
        markdown_before_the_choice = read_document_markdown(client, document_id)
        # The other page's re-read, held while the sandbox reads it, keeps the OCR loop busy: the page's own re-read
        # waits in the meantime.
        fake_ocr.parses_released.clear()
        try:
            ask_to_read_again(client, other_page_id)
            wait_until_its_reread_is_being_read(client, other_page_id)
            ask_to_read_again(client, page_id)
            reread_before_the_choice = read_page(client, page_id)["reread"]
            clock.move_to(CHOICE_MOMENT)
            choice = choose(client, page_id, earlier_reading_id)
            retry = choose(client, page_id, earlier_reading_id)
            journal_after_the_retry = read_journal(client, page_id)
        finally:
            fake_ocr.parses_released.set()
        document = wait_until_processed(client, document_id)
        wait_until_assembled(client, document_id)
        return EarlierReadingChosen(
            earlier_reading_id=earlier_reading_id,
            later_reading_id=later_reading_id,
            reread_before_the_choice=reread_before_the_choice,
            markdown_before_the_choice=markdown_before_the_choice,
            choice=choice,
            retry=retry,
            journal_after_the_retry=journal_after_the_retry,
            page=read_page(client, page_id),
            readings=list_readings(client, page_id),
            journal=read_journal(client, page_id),
            document_markdown=read_document_markdown(client, document_id),
            document_updated_at=document["updated_at"],
        )


@pytest.fixture(scope="module")
def refused_choices(tmp_path_factory: pytest.TempPathFactory) -> RefusedChoices:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client = api.client
        document_id = create_document(client, kind="book")
        page_id = upload(client, document_id, page_image(PAGE_NUMBER)).json()["id"]
        other_page = upload(client, document_id, page_image(OTHER_PAGE_NUMBER)).json()
        wait_until_processed(client, document_id)
        turn(client, page_id, QUARTER_TURN_DEGREES)
        ask_to_read_again(client, other_page["id"])
        wait_until_processed(client, document_id)
        earlier_reading_id, _ = list_reading_ids(client, page_id)
        other_page_first_reading_id, _ = list_reading_ids(client, other_page["id"])
        page_before = read_page(client, page_id)
        journal_before = read_journal(client, page_id)
        reading_at_another_rotation = choose(client, page_id, earlier_reading_id)
        unknown_reading = choose(client, page_id, UNKNOWN_READING_ID)
        reading_of_another_page = choose(client, page_id, other_page_first_reading_id)
        malformed_reading_id_status = client.put(
            f"/api/pages/{page_id}/current-reading", json={"reading_id": MALFORMED_READING_ID}, headers=AUTH
        ).status_code
        unknown_page = choose(client, UNKNOWN_PAGE_ID, earlier_reading_id)
        page_after = read_page(client, page_id)
        journal_after = read_journal(client, page_id)
        locate_stored_markdown(api.settings.library_dir, document_id, other_page, other_page_first_reading_id).unlink()
        reading_whose_text_the_store_lacks = choose(client, other_page["id"], other_page_first_reading_id)
        api.fake_ocr.parses_released.clear()
        try:
            turn(client, page_id, 0)
            reading_of_a_page_being_read = choose(client, page_id, earlier_reading_id)
        finally:
            api.fake_ocr.parses_released.set()
        wait_until_processed(client, document_id)
        return RefusedChoices(
            page_before=page_before,
            journal_before=journal_before,
            reading_at_another_rotation=reading_at_another_rotation,
            unknown_reading=unknown_reading,
            reading_of_another_page=reading_of_another_page,
            malformed_reading_id_status=malformed_reading_id_status,
            unknown_page=unknown_page,
            page_after=page_after,
            journal_after=journal_after,
            reading_whose_text_the_store_lacks=reading_whose_text_the_store_lacks,
            reading_of_a_page_being_read=reading_of_a_page_being_read,
        )


@pytest.fixture(scope="module")
def choice_racing_a_rotation(tmp_path_factory: pytest.TempPathFactory) -> ChoiceRacingARotation:
    published_reading_ids: list[str] = []
    is_held = threading.Event()
    is_released = threading.Event()
    publish_reading = FilesystemLibrary.publish_reading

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
        published_reading_ids.append(stored_reading.name)
        if len(published_reading_ids) == 1:  # only the choice's: the put-back that follows is published at once
            is_held.set()
            is_released.wait()
        publish_reading(
            self, slug, key, stored_reading, paths, stored_page=stored_page, page_has_reading=page_has_reading
        )

    with (
        running_api(tmp_path_factory.mktemp("api")) as api,
        pytest.MonkeyPatch.context() as patch,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        client = api.client
        document_id, page_id = read_the_page_then_again_by_the_second_engine(client, api.fake_ocr)
        earlier_reading_id, later_reading_id = list_reading_ids(client, page_id)
        slug = client.get(f"/api/documents/{document_id}", headers=AUTH).json()["slug"]
        patch.setattr(FilesystemLibrary, "publish_reading", held_publish_reading)
        # The reading that the turn queues stays with the sandbox, so that the page is seen as the turn left it.
        api.fake_ocr.parses_released.clear()
        try:
            choosing = pool.submit(choose, client, page_id, earlier_reading_id)
            wait_for(is_held.is_set)
            turn(client, page_id, QUARTER_TURN_DEGREES)
            is_released.set()
            choice = choosing.result()
            page = read_page(client, page_id)
            journal = read_journal(client, page_id)
            published = locate_published_markdown(api.settings.library_dir, slug, page)
            stored = locate_stored_markdown(api.settings.library_dir, document_id, page, later_reading_id)
            is_the_published_markdown_the_later_reading_s = identify(published) == identify(stored)
            published_reading_ids_once_refused = list(published_reading_ids)
        finally:
            is_released.set()
            api.fake_ocr.parses_released.set()
        wait_until_processed(client, document_id)
        return ChoiceRacingARotation(
            earlier_reading_id=earlier_reading_id,
            later_reading_id=later_reading_id,
            choice=choice,
            published_reading_ids=published_reading_ids_once_refused,
            page=page,
            journal=journal,
            is_the_published_markdown_the_later_reading_s=is_the_published_markdown_the_later_reading_s,
        )


@pytest.fixture(scope="module")
def choice_during_a_reread(tmp_path_factory: pytest.TempPathFactory) -> ChoiceDuringAReread:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client = api.client
        document_id, page_id = read_the_page_then_again_by_the_second_engine(client, api.fake_ocr)
        earlier_reading_id, _ = list_reading_ids(client, page_id)
        api.fake_ocr.parses_released.clear()
        try:
            ask_to_read_again(client, page_id)
            wait_until_its_reread_is_being_read(client, page_id)
            choice = choose(client, page_id, earlier_reading_id)
        finally:
            api.fake_ocr.parses_released.set()
        # The OCR loop reads one page at a time: once a page uploaded after the choice is read, the re-read's reading
        # has come back and been dealt with.
        upload(client, document_id, page_image(OTHER_PAGE_NUMBER))
        wait_until_processed(client, document_id)
        return ChoiceDuringAReread(
            earlier_reading_id=earlier_reading_id,
            choice=choice,
            page=read_page(client, page_id),
            journal=read_journal(client, page_id),
            reading_count=len(list_readings(client, page_id)),
        )


@dataclass(frozen=True)
class KeptPageReadAgain:
    kept: dict[str, Any] | None
    page_while_read_again: dict[str, Any]
    page: dict[str, Any]
    journal: list[dict[str, Any]]


@dataclass(frozen=True)
class KeptPageTurned:
    kept: dict[str, Any] | None
    page_once_turned: dict[str, Any]
    page_once_its_reading_failed: dict[str, Any]
    page_once_read_again: dict[str, Any]
    journal: list[dict[str, Any]]


@dataclass(frozen=True)
class KeptStateEnded:
    choice: Answer
    ending: Answer
    second_ending: Answer
    unknown_page: Answer
    journal: list[dict[str, Any]]


def end_kept_state(client: TestClient, page_id: str) -> Answer:
    return capture_answer(client.delete(f"/api/pages/{page_id}/kept", headers=AUTH))


@pytest.fixture(scope="module")
def kept_page_read_again(tmp_path_factory: pytest.TempPathFactory) -> KeptPageReadAgain:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client = api.client
        document_id, page_id = read_the_page_then_again_by_the_second_engine(client, api.fake_ocr)
        earlier_reading_id, _ = list_reading_ids(client, page_id)
        kept = choose(client, page_id, earlier_reading_id).body["kept"]
        api.fake_ocr.parses_released.clear()
        try:
            ask_to_read_again(client, page_id)
            wait_until_its_reread_is_being_read(client, page_id)
            page_while_read_again = read_page(client, page_id)
        finally:
            api.fake_ocr.parses_released.set()
        wait_until_processed(client, document_id)
        return KeptPageReadAgain(
            kept=kept,
            page_while_read_again=page_while_read_again,
            page=read_page(client, page_id),
            journal=read_journal(client, page_id),
        )


@pytest.fixture(scope="module")
def kept_page_turned(tmp_path_factory: pytest.TempPathFactory) -> KeptPageTurned:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client = api.client
        document_id, page_id = read_the_page_then_again_by_the_second_engine(client, api.fake_ocr)
        earlier_reading_id, _ = list_reading_ids(client, page_id)
        kept = choose(client, page_id, earlier_reading_id).body["kept"]
        api.fake_ocr.fail_next(REFUSAL_STATUS)
        page_once_turned: dict[str, Any] = client.patch(
            f"/api/pages/{page_id}", json={"rotation": QUARTER_TURN_DEGREES}, headers=AUTH
        ).json()
        wait_until_processed(client, document_id)
        page_once_its_reading_failed = read_page(client, page_id)
        ask_to_read_again(client, page_id)
        wait_until_processed(client, document_id)
        return KeptPageTurned(
            kept=kept,
            page_once_turned=page_once_turned,
            page_once_its_reading_failed=page_once_its_reading_failed,
            page_once_read_again=read_page(client, page_id),
            journal=read_journal(client, page_id),
        )


@pytest.fixture(scope="module")
def kept_state_ended(tmp_path_factory: pytest.TempPathFactory) -> KeptStateEnded:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client = api.client
        _, page_id = read_the_page_then_again_by_the_second_engine(client, api.fake_ocr)
        earlier_reading_id, _ = list_reading_ids(client, page_id)
        choice = choose(client, page_id, earlier_reading_id)
        ending = end_kept_state(client, page_id)
        return KeptStateEnded(
            choice=choice,
            ending=ending,
            second_ending=end_kept_state(client, page_id),
            unknown_page=end_kept_state(client, UNKNOWN_PAGE_ID),
            journal=read_journal(client, page_id),
        )


class TestAReadingChosenByTheOwner:
    class TestWhenTheOwnerChoosesTheEarlierReadingOfAPageWhoseReReadWaits:
        def test_should_answer_the_page_with_the_chosen_reading_as_its_current_one(
            self, earlier_reading_chosen: EarlierReadingChosen
        ) -> None:
            choice = earlier_reading_chosen.choice
            assert (choice.status, choice.body["reading_engine"]) == (200, FIRST_ENGINE_JSON)

        def test_should_keep_the_page_on_the_chosen_reading_since_the_moment_of_the_choice(
            self, earlier_reading_chosen: EarlierReadingChosen
        ) -> None:
            assert earlier_reading_chosen.choice.body["kept"] == {
                "at": timestamps.iso(CHOICE_MOMENT),
                "reading_id": earlier_reading_chosen.earlier_reading_id,
                "engine": FIRST_ENGINE_JSON,
            }

        def test_should_list_the_chosen_reading_as_the_current_one(
            self, earlier_reading_chosen: EarlierReadingChosen
        ) -> None:
            assert [(reading["id"], reading["current"]) for reading in earlier_reading_chosen.readings] == [
                (earlier_reading_chosen.earlier_reading_id, True),
                (earlier_reading_chosen.later_reading_id, False),
            ]

        def test_should_place_the_page_by_the_numbers_that_the_chosen_reading_detected(
            self, earlier_reading_chosen: EarlierReadingChosen
        ) -> None:
            page = earlier_reading_chosen.page
            assert (page["detected_numbers"], page["number"], page["number_source"], page["in_document"]) == (
                [str(PAGE_NUMBER)],
                PAGE_NUMBER,
                "detected",
                True,
            )

        def test_should_publish_the_book_with_the_text_of_the_chosen_reading(
            self, earlier_reading_chosen: EarlierReadingChosen
        ) -> None:
            markdown_before, markdown_after = (
                earlier_reading_chosen.markdown_before_the_choice,
                earlier_reading_chosen.document_markdown,
            )
            assert (
                REVISED_TEXT_SENTENCE in markdown_before,
                REVISED_TEXT_SENTENCE in markdown_after,
                FIRST_TEXT_SENTENCE in markdown_after,
            ) == (True, False, True)

        def test_should_append_a_line_to_the_journal_from_the_reading_left_to_the_one_chosen(
            self, earlier_reading_chosen: EarlierReadingChosen
        ) -> None:
            assert earlier_reading_chosen.journal[-1] == {
                "from_reading": {"id": earlier_reading_chosen.later_reading_id, "engine": SECOND_ENGINE_JSON},
                "to_reading": {"id": earlier_reading_chosen.earlier_reading_id, "engine": FIRST_ENGINE_JSON},
                "cause": "chosen_by_owner",
                "changed_at": timestamps.iso(CHOICE_MOMENT),
            }

        def test_should_cancel_the_waiting_re_read_so_that_it_never_undoes_the_choice(
            self, earlier_reading_chosen: EarlierReadingChosen
        ) -> None:
            assert (
                earlier_reading_chosen.reread_before_the_choice,
                earlier_reading_chosen.choice.body["reread"],
                list_causes(earlier_reading_chosen.journal),
            ) == (
                {"state": "waiting", "error": None, "document_reread_id": None},
                None,
                ["first_reading", "reread", "chosen_by_owner"],
            )

        def test_should_touch_the_document_as_every_change_by_its_owner_does(
            self, earlier_reading_chosen: EarlierReadingChosen
        ) -> None:
            assert earlier_reading_chosen.document_updated_at == timestamps.iso(CHOICE_MOMENT)

        class TestWhenTheChoiceIsSentAgain:
            def test_should_answer_the_page_as_the_first_choice_left_it(
                self, earlier_reading_chosen: EarlierReadingChosen
            ) -> None:
                assert earlier_reading_chosen.retry == earlier_reading_chosen.choice

            def test_should_append_no_line_to_the_journal(self, earlier_reading_chosen: EarlierReadingChosen) -> None:
                assert list_causes(earlier_reading_chosen.journal_after_the_retry) == [
                    "first_reading",
                    "reread",
                    "chosen_by_owner",
                ]

    class TestWhenTheChoiceCannotHold:
        def test_should_refuse_a_reading_made_at_another_rotation_of_the_page(
            self, refused_choices: RefusedChoices
        ) -> None:
            assert refused_choices.reading_at_another_rotation == Answer(
                409, {"detail": "the reading was made at another rotation of the page"}
            )

        def test_should_leave_the_page_and_its_journal_as_they_were_after_a_refusal(
            self, refused_choices: RefusedChoices
        ) -> None:
            assert (refused_choices.page_after, refused_choices.journal_after) == (
                refused_choices.page_before,
                refused_choices.journal_before,
            )

        def test_should_say_that_the_page_has_no_reading_of_an_unknown_id_or_of_another_page_s(
            self, refused_choices: RefusedChoices
        ) -> None:
            answer = Answer(404, {"detail": "the page has no reading of this id"})
            assert (refused_choices.unknown_reading, refused_choices.reading_of_another_page) == (answer, answer)

        def test_should_refuse_a_reading_id_that_is_no_uuid(self, refused_choices: RefusedChoices) -> None:
            assert refused_choices.malformed_reading_id_status == 422

        def test_should_say_that_an_unknown_page_is_not_found(self, refused_choices: RefusedChoices) -> None:
            assert refused_choices.unknown_page == Answer(404, {"detail": "page not found"})

        def test_should_refuse_a_reading_whose_files_the_store_lacks_so_that_no_page_is_published_empty(
            self, refused_choices: RefusedChoices
        ) -> None:
            assert refused_choices.reading_whose_text_the_store_lacks == Answer(
                409, {"detail": "the store lacks files of the reading, or keeps them under another size"}
            )

        def test_should_refuse_a_reading_of_a_page_being_read_since_that_reading_would_replace_it(
            self, refused_choices: RefusedChoices
        ) -> None:
            assert refused_choices.reading_of_a_page_being_read == Answer(409, {"detail": "the page is being read"})

    class TestWhenThePageIsTurnedWhileTheChosenReadingIsPublished:
        def test_should_refuse_the_choice(self, choice_racing_a_rotation: ChoiceRacingARotation) -> None:
            assert choice_racing_a_rotation.choice == Answer(
                409, {"detail": "the page changed while its reading was being chosen"}
            )

        def test_should_leave_the_page_turned_queued_and_on_its_current_reading_not_kept(
            self, choice_racing_a_rotation: ChoiceRacingARotation
        ) -> None:
            page = choice_racing_a_rotation.page
            assert (
                page["rotation"],
                page["status"] in {"queued", "processing"},
                page["reading_engine"],
                page["kept"],
            ) == (
                QUARTER_TURN_DEGREES,
                True,
                SECOND_ENGINE_JSON,
                None,
            )

        def test_should_publish_the_page_s_current_reading_again_in_its_document_s_folder(
            self, choice_racing_a_rotation: ChoiceRacingARotation
        ) -> None:
            assert (
                choice_racing_a_rotation.published_reading_ids,
                choice_racing_a_rotation.is_the_published_markdown_the_later_reading_s,
            ) == ([choice_racing_a_rotation.earlier_reading_id, choice_racing_a_rotation.later_reading_id], True)

        def test_should_append_no_line_to_the_journal(self, choice_racing_a_rotation: ChoiceRacingARotation) -> None:
            assert list_causes(choice_racing_a_rotation.journal) == ["first_reading", "reread"]

    class TestWhenThePageIsBeingReadAgain:
        def test_should_make_the_chosen_reading_current_and_keep_the_page(
            self, choice_during_a_reread: ChoiceDuringAReread
        ) -> None:
            page = choice_during_a_reread.page
            assert (choice_during_a_reread.choice.status, page["reading_engine"], page["kept"]["reading_id"]) == (
                200,
                FIRST_ENGINE_JSON,
                choice_during_a_reread.earlier_reading_id,
            )

        def test_should_drop_the_re_read_s_reading_so_that_it_never_undoes_the_choice(
            self, choice_during_a_reread: ChoiceDuringAReread
        ) -> None:
            assert (list_causes(choice_during_a_reread.journal), choice_during_a_reread.reading_count) == (
                ["first_reading", "reread", "chosen_by_owner"],
                2,
            )


class TestAKeptPage:
    class TestWhenItsOwnerAsksToReadItAgain:
        def test_should_stay_kept_while_its_re_read_is_under_way(self, kept_page_read_again: KeptPageReadAgain) -> None:
            assert kept_page_read_again.page_while_read_again["kept"] == kept_page_read_again.kept

        def test_should_stop_being_kept_once_the_re_read_s_reading_is_its_current_one(
            self, kept_page_read_again: KeptPageReadAgain
        ) -> None:
            page = kept_page_read_again.page
            assert (page["kept"], page["reading_engine"], list_causes(kept_page_read_again.journal)) == (
                None,
                SECOND_ENGINE_JSON,
                ["first_reading", "reread", "chosen_by_owner", "reread"],
            )

    class TestWhenItsOwnerTurnsIt:
        def test_should_stay_kept_while_its_reading_waits(self, kept_page_turned: KeptPageTurned) -> None:
            page = kept_page_turned.page_once_turned
            assert (page["rotation"], page["kept"]) == (QUARTER_TURN_DEGREES, kept_page_turned.kept)

        def test_should_stay_kept_on_its_chosen_reading_when_its_reading_fails(
            self, kept_page_turned: KeptPageTurned
        ) -> None:
            page = kept_page_turned.page_once_its_reading_failed
            assert (page["status"], page["reading_engine"], page["kept"]) == (
                "error",
                FIRST_ENGINE_JSON,
                kept_page_turned.kept,
            )

        def test_should_stop_being_kept_once_a_reading_of_the_page_as_it_is_turned_is_its_current_one(
            self, kept_page_turned: KeptPageTurned
        ) -> None:
            page = kept_page_turned.page_once_read_again
            assert (page["status"], page["kept"], list_causes(kept_page_turned.journal)) == (
                "done",
                None,
                ["first_reading", "reread", "chosen_by_owner", "rotation"],
            )

    class TestWhenItsOwnerLetsReReadsUpdateItAgain:
        def test_should_answer_the_page_no_longer_kept(self, kept_state_ended: KeptStateEnded) -> None:
            ending = kept_state_ended.ending
            assert (ending.status, ending.body["kept"]) == (200, None)

        def test_should_leave_its_chosen_reading_current_and_its_journal_as_it_was(
            self, kept_state_ended: KeptStateEnded
        ) -> None:
            assert (
                kept_state_ended.ending.body["reading_engine"],
                list_causes(kept_state_ended.journal),
            ) == (FIRST_ENGINE_JSON, ["first_reading", "reread", "chosen_by_owner"])

        def test_should_answer_the_same_page_again_so_that_a_retry_is_harmless(
            self, kept_state_ended: KeptStateEnded
        ) -> None:
            assert kept_state_ended.second_ending == kept_state_ended.ending

        def test_should_say_that_an_unknown_page_is_not_found(self, kept_state_ended: KeptStateEnded) -> None:
            assert kept_state_ended.unknown_page == Answer(404, {"detail": "page not found"})
