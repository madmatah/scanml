"""A library whose database is lost, rebuilt at the start of the api from each book's book.json, and a library whose
database is put back from a copy, as a rollback puts it: with the real app, the OCR loop and the fake sandbox on a Unix
socket, the database deleted or replaced between two runs of the api on the same library."""

from __future__ import annotations

import contextlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from scanmylib.adapters.system_clock import SystemClock
from scanmylib.config import Settings
from scanmylib.domain.book_state import BookState
from support import (
    AUTH,
    TOKEN,
    AdjustableClock,
    RunningApi,
    capturing_the_rebuild_s_log,
    create_document,
    describe_book_record,
    jpeg,
    new_id,
    page_image,
    remove_database,
    running_api,
    select_reading_order,
    upload,
    wait_until_assembled,
    wait_until_processed,
)

SUMMARY_PREFIX = "database rebuilt from the store in "
FIRST_SESSION_PAGE_NUMBERS = (1, 2, 3, 4)
UNNUMBERED_PAGE_HEIGHT = 1000
SAME_SECOND_CAPTURES = ("2026-12-09T10:00:00.250+01:00", "2026-12-09T10:00:00.750+01:00")
SAME_SECOND_COLORS = ((235, 232, 220), (220, 222, 235))
#: The page captured first has the larger id, so that a capture moment cut to the second would turn their order.
SAME_SECOND_PAGE_IDS = ("f1000000-0000-4000-8000-000000000000", "01000000-0000-4000-8000-000000000000")
SAME_SECOND_OFFSET = timezone(timedelta(hours=1))
#: The document whose id comes first is changed first, so that a moment cut to the second would turn their order.
SAME_SECOND_CHANGES = (
    datetime(2026, 12, 9, 11, 0, 0, 250_000, tzinfo=SAME_SECOND_OFFSET),
    datetime(2026, 12, 9, 11, 0, 0, 750_000, tzinfo=SAME_SECOND_OFFSET),
)
SAME_SECOND_NOTES = "Shelved beside the atlases."
MANUAL_NUMBER = 7
QUARTER_TURN_DEGREES = 90
DELETED_PAGE_NUMBER = 9
OTHER_BOOK_PAGE_NUMBER = 1
LOGIN_ACCEPTED_STATUS = 204
SESSION_REFUSED_STATUS = 401


def read_json(client: TestClient, path: str) -> dict[str, Any]:
    response = client.get(path, headers=AUTH)
    response.raise_for_status()
    answer: dict[str, Any] = response.json()
    return answer


def build_cookie_header(session_id: str) -> dict[str, str]:
    return {"Cookie": f"scanmylib_session={session_id}"}


def locate_book_file(settings: Settings, document_id: str) -> Path:
    return settings.library_dir / ".store" / document_id / "book.json"


@dataclass(frozen=True)
class LibraryAsShown:
    documents: list[dict[str, Any]]
    documents_with_their_pages: dict[str, dict[str, Any]]
    pages_with_their_text: dict[str, dict[str, Any]]
    documents_markdown: dict[str, str]
    books: dict[str, BookState]


def capture_library(api: RunningApi, document_ids: list[str]) -> LibraryAsShown:
    client = api.client
    for document_id in document_ids:
        wait_until_assembled(client, document_id)
    documents_with_their_pages = {
        document_id: read_json(client, f"/api/documents/{document_id}") for document_id in document_ids
    }
    page_ids = [page["id"] for document in documents_with_their_pages.values() for page in document["pages"]]
    return LibraryAsShown(
        documents=read_json(client, "/api/documents")["documents"],
        documents_with_their_pages=documents_with_their_pages,
        pages_with_their_text={page_id: read_json(client, f"/api/pages/{page_id}") for page_id in page_ids},
        documents_markdown={
            document_id: client.get(f"/api/documents/{document_id}/markdown", headers=AUTH).text
            for document_id in document_ids
        },
        books={document_id: describe_book_record(api.settings, document_id) for document_id in document_ids},
    )


def make_a_book_of_every_kind_of_change(api: RunningApi) -> str:
    client = api.client
    document_id = create_document(client, "Sample Field Guide", author="Jane Doe", kind="book")
    first_session = new_id()
    reread_page_id, turned_page_id, renumbered_page_id, excluded_page_id = (
        upload(client, document_id, page_image(number), session_id=first_session, seq=seq).json()["id"]
        for seq, number in enumerate(FIRST_SESSION_PAGE_NUMBERS)
    )
    second_session = new_id()
    for page_id, captured_at, color in zip(SAME_SECOND_PAGE_IDS, SAME_SECOND_CAPTURES, SAME_SECOND_COLORS, strict=True):
        unnumbered_scan = jpeg(height=UNNUMBERED_PAGE_HEIGHT, color=color)
        upload(
            client, document_id, unnumbered_scan, page_id=page_id, session_id=second_session, captured_at=captured_at
        ).raise_for_status()
    deleted_page_id = upload(client, document_id, page_image(DELETED_PAGE_NUMBER)).json()["id"]
    wait_until_processed(client, document_id)
    client.post(f"/api/pages/{reread_page_id}/reprocess", headers=AUTH).raise_for_status()
    wait_until_processed(client, document_id)
    turned = {"rotation": QUARTER_TURN_DEGREES}
    client.patch(f"/api/pages/{turned_page_id}", json=turned, headers=AUTH).raise_for_status()
    wait_until_processed(client, document_id)
    renumbered = {"manual_number": MANUAL_NUMBER}
    client.patch(f"/api/pages/{renumbered_page_id}", json=renumbered, headers=AUTH).raise_for_status()
    client.patch(f"/api/pages/{excluded_page_id}", json={"excluded": True}, headers=AUTH).raise_for_status()
    client.delete(f"/api/pages/{deleted_page_id}", headers=AUTH).raise_for_status()
    reading_order = [page["id"] for page in select_reading_order(read_json(client, f"/api/documents/{document_id}"))]
    reordered = {"page_ids": [reading_order[1], reading_order[0], *reading_order[2:]]}
    client.put(f"/api/documents/{document_id}/order", json=reordered, headers=AUTH).raise_for_status()
    edit = {"title": "Sample Field Guide, Revised", "notes": "Lent to a friend.", "unwarp": False}
    client.patch(f"/api/documents/{document_id}", json=edit, headers=AUTH).raise_for_status()
    return document_id


def change_in_the_same_second(client: TestClient, document_ids: list[str]) -> None:
    clock = AdjustableClock(SAME_SECOND_CHANGES[0])
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(SystemClock, "now", lambda self: clock.now())
        for document_id, moment in zip(sorted(document_ids), SAME_SECOND_CHANGES, strict=True):
            clock.move_to(moment)
            notes = {"notes": SAME_SECOND_NOTES}
            client.patch(f"/api/documents/{document_id}", json=notes, headers=AUTH).raise_for_status()


@dataclass(frozen=True)
class LostDatabase:
    before_the_loss: LibraryAsShown
    once_rebuilt: LibraryAsShown
    rebuild_summaries: list[str]
    session_status_once_rebuilt: int
    login_status_once_rebuilt: int


@pytest.fixture(scope="module")
def lost_database(tmp_path_factory: pytest.TempPathFactory) -> LostDatabase:
    directory = tmp_path_factory.mktemp("api")
    with running_api(directory) as api:
        document_ids = [make_a_book_of_every_kind_of_change(api)]
        other_document_id = create_document(api.client, "Sample Atlas", kind="document")
        upload(api.client, other_document_id, page_image(OTHER_BOOK_PAGE_NUMBER)).raise_for_status()
        wait_until_processed(api.client, other_document_id)
        document_ids.append(other_document_id)
        change_in_the_same_second(api.client, document_ids)
        before_the_loss = capture_library(api, document_ids)
        api.client.post("/api/session", json={"token": TOKEN}).raise_for_status()
        session_id = api.client.cookies["scanmylib_session"]
        settings = api.settings
    remove_database(settings)
    with capturing_the_rebuild_s_log() as records, running_api(directory) as api:
        once_rebuilt = capture_library(api, document_ids)
        session_status = api.client.get("/api/documents", headers=build_cookie_header(session_id)).status_code
        login_status = api.client.post("/api/session", json={"token": TOKEN}).status_code
        summaries = [record.getMessage() for record in records if record.getMessage().startswith(SUMMARY_PREFIX)]
    return LostDatabase(before_the_loss, once_rebuilt, summaries, session_status, login_status)


@dataclass(frozen=True)
class RolledBackDatabase:
    document_ids: list[str]
    page_ids_of_the_first_document: list[str]
    page_ids_in_its_book_json: list[str]
    later_book_json_before: bytes
    later_book_json_after: bytes
    rebuild_summaries: list[str]
    document_ids_in_the_copy: list[str]
    page_ids_in_the_copy: list[str]


def copy_database(settings: Settings, copy: Path) -> None:
    with (
        contextlib.closing(sqlite3.connect(settings.db_path)) as source,
        contextlib.closing(sqlite3.connect(copy)) as target,
    ):
        source.backup(target)


@pytest.fixture(scope="module")
def rolled_back_database(tmp_path_factory: pytest.TempPathFactory) -> RolledBackDatabase:
    directory = tmp_path_factory.mktemp("api")
    copy = directory / "scanmylib-copy.db"
    with running_api(directory) as api:
        document_id = create_document(api.client, "Sample Field Guide")
        first_page_id = upload(api.client, document_id, page_image(FIRST_SESSION_PAGE_NUMBERS[0])).json()["id"]
        wait_until_processed(api.client, document_id)
        wait_until_assembled(api.client, document_id)
        settings = api.settings
    copy_database(settings, copy)
    with running_api(directory) as api:
        upload(api.client, document_id, page_image(FIRST_SESSION_PAGE_NUMBERS[1])).raise_for_status()
        later_document_id = create_document(api.client, "Sample Atlas")
        upload(api.client, later_document_id, page_image(OTHER_BOOK_PAGE_NUMBER)).raise_for_status()
        for changed_document_id in (document_id, later_document_id):
            wait_until_processed(api.client, changed_document_id)
            wait_until_assembled(api.client, changed_document_id)
    later_book_json_before = locate_book_file(settings, later_document_id).read_bytes()
    remove_database(settings)
    copy.rename(settings.db_path)
    with capturing_the_rebuild_s_log() as records, running_api(directory) as api:
        wait_until_assembled(api.client, document_id)
        documents = read_json(api.client, "/api/documents")["documents"]
        first_document = read_json(api.client, f"/api/documents/{document_id}")
        book_json = locate_book_file(settings, document_id).read_text(encoding="utf-8")
        summaries = [record.getMessage() for record in records if record.getMessage().startswith(SUMMARY_PREFIX)]
    return RolledBackDatabase(
        document_ids=[document["id"] for document in documents],
        page_ids_of_the_first_document=[page["id"] for page in first_document["pages"]],
        page_ids_in_its_book_json=[page["id"] for page in json.loads(book_json)["pages"]],
        later_book_json_before=later_book_json_before,
        later_book_json_after=locate_book_file(settings, later_document_id).read_bytes(),
        rebuild_summaries=summaries,
        document_ids_in_the_copy=[document_id],
        page_ids_in_the_copy=[first_page_id],
    )


@dataclass(frozen=True)
class NewLibrary:
    documents: list[dict[str, Any]]
    rebuild_messages: list[str]


@pytest.fixture(scope="module")
def new_library(tmp_path_factory: pytest.TempPathFactory) -> NewLibrary:
    with capturing_the_rebuild_s_log() as records, running_api(tmp_path_factory.mktemp("api")) as api:
        documents = read_json(api.client, "/api/documents")["documents"]
        return NewLibrary(documents, [record.getMessage() for record in records])


class TestALibraryWhoseDatabaseIsLost:
    class TestWhenTheApiStartsOnIt:
        def test_should_list_the_same_documents_in_the_same_order(self, lost_database: LostDatabase) -> None:
            assert lost_database.once_rebuilt.documents == lost_database.before_the_loss.documents

        def test_should_list_documents_changed_in_the_same_second_in_the_order_of_their_changes(
            self, lost_database: LostDatabase
        ) -> None:
            assert [document["id"] for document in lost_database.once_rebuilt.documents] == [
                document["id"] for document in lost_database.before_the_loss.documents
            ]

        def test_should_give_each_document_its_pages_in_the_same_order_numbers_exclusions_rotations_and_positions(
            self, lost_database: LostDatabase
        ) -> None:
            assert (
                lost_database.once_rebuilt.documents_with_their_pages
                == lost_database.before_the_loss.documents_with_their_pages
            )

        def test_should_give_each_page_the_same_text(self, lost_database: LostDatabase) -> None:
            assert (
                lost_database.once_rebuilt.pages_with_their_text == lost_database.before_the_loss.pages_with_their_text
            )

        def test_should_assemble_each_document_md_as_before(self, lost_database: LostDatabase) -> None:
            assert lost_database.once_rebuilt.documents_markdown == lost_database.before_the_loss.documents_markdown

        def test_should_keep_every_reading_of_each_page_and_its_current_one(self, lost_database: LostDatabase) -> None:
            assert lost_database.once_rebuilt.books == lost_database.before_the_loss.books

        def test_should_sum_up_the_rebuild_in_one_line_that_counts_its_documents_pages_and_readings(
            self, lost_database: LostDatabase
        ) -> None:
            books = lost_database.before_the_loss.books.values()
            page_count = sum(len(book.pages) for book in books)
            reading_count = sum(len(page.readings) for book in books for page in book.pages)
            assert [summary.split(": ", 1)[1] for summary in lost_database.rebuild_summaries] == [
                f"{len(books)} document(s), {page_count} page(s), {reading_count} reading(s), 0 folder(s) refused,"
                " 0 folder(s) without a book.json"
            ]

        def test_should_refuse_a_web_session_opened_before_the_loss_since_sessions_are_no_part_of_a_book(
            self, lost_database: LostDatabase
        ) -> None:
            assert lost_database.session_status_once_rebuilt == SESSION_REFUSED_STATUS

        def test_should_open_a_new_web_session_with_the_token_which_the_database_never_held(
            self, lost_database: LostDatabase
        ) -> None:
            assert lost_database.login_status_once_rebuilt == LOGIN_ACCEPTED_STATUS


class TestALibraryWhoseDatabaseIsPutBackFromACopy:
    class TestWhenTheApiStartsOnIt:
        def test_should_show_the_documents_of_the_copy_alone(self, rolled_back_database: RolledBackDatabase) -> None:
            assert rolled_back_database.document_ids == rolled_back_database.document_ids_in_the_copy

        def test_should_show_the_pages_of_the_copy_since_the_database_wins_over_book_json(
            self, rolled_back_database: RolledBackDatabase
        ) -> None:
            assert rolled_back_database.page_ids_of_the_first_document == rolled_back_database.page_ids_in_the_copy

        def test_should_write_the_book_json_of_a_document_of_the_copy_again_as_the_copy_says(
            self, rolled_back_database: RolledBackDatabase
        ) -> None:
            assert rolled_back_database.page_ids_in_its_book_json == rolled_back_database.page_ids_in_the_copy

        def test_should_leave_the_book_json_of_a_later_document_as_it_was_as_an_export(
            self, rolled_back_database: RolledBackDatabase
        ) -> None:
            assert rolled_back_database.later_book_json_after == rolled_back_database.later_book_json_before

        def test_should_rebuild_nothing(self, rolled_back_database: RolledBackDatabase) -> None:
            assert rolled_back_database.rebuild_summaries == []


class TestANewLibrary:
    class TestWhenTheApiStartsOnIt:
        def test_should_hold_no_document(self, new_library: NewLibrary) -> None:
            assert new_library.documents == []

        def test_should_log_no_rebuild(self, new_library: NewLibrary) -> None:
            assert new_library.rebuild_messages == []
