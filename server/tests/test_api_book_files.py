"""Each book's book.json in the store, which the api writes from the database once a change of the book is assembled,
and again at each start where it is behind: read as JSON from LIBRARY_DIR/.store/<document id>/book.json, with the
real app, the OCR loop and the fake sandbox on a Unix socket."""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from scanmylib.adapters.sqlite.catalog import SqliteCatalog
from scanmylib.adapters.sqlite.database import Database
from scanmylib.config import Settings
from scanmylib.domain.records import PageChanges
from support import (
    AUTH,
    RunningApi,
    create_document,
    new_id,
    page_image,
    running_api,
    select_reading_order,
    upload,
    wait_for,
    wait_until_assembled,
    wait_until_processed,
)

DOCUMENT_FIELDS = ("id", "slug", "title", "author", "kind", "notes", "unwarp", "created_at", "updated_at")
TITLE = "Example Book"
NEW_TITLE = "Example Book, Second Edition"
CHANGE_COUNT = 14
MANUAL_NUMBER = 12
QUARTER_TURN_DEGREES = 90
FIRST_PAGE_NUMBER = 1
SEQ = 0


def locate_book_file(settings: Settings, document_id: str) -> Path:
    return settings.library_dir / ".store" / document_id / "book.json"


def read_book_file(settings: Settings, document_id: str) -> dict[str, Any]:
    book: dict[str, Any] = json.loads(locate_book_file(settings, document_id).read_bytes())
    return book


def read_assembled_book(api: RunningApi, document_id: str) -> dict[str, Any]:
    wait_until_assembled(api.client, document_id)
    return read_book_file(api.settings, document_id)


def read_new_title(settings: Settings, document_id: str) -> str | None:
    if not locate_book_file(settings, document_id).is_file():
        return None
    title: str = read_book_file(settings, document_id)["document"]["title"]
    return title if title == NEW_TITLE else None


def read_document(api: RunningApi, document_id: str) -> dict[str, Any]:
    document: dict[str, Any] = api.client.get(f"/api/documents/{document_id}", headers=AUTH).json()
    return document


def select_document_fields(document: Mapping[str, Any]) -> dict[str, Any]:
    return {field: document[field] for field in DOCUMENT_FIELDS}


def find_page(book: Mapping[str, Any], page_id: str) -> dict[str, Any]:
    (page,) = (page for page in book["pages"] if page["id"] == page_id)
    found: dict[str, Any] = page
    return found


def list_reading_ids(book: Mapping[str, Any], page_id: str) -> list[str]:
    return [reading["id"] for reading in find_page(book, page_id)["readings"]]


def describe_file(path: str, content: bytes) -> dict[str, object]:
    return {"path": path, "sha256": hashlib.sha256(content).hexdigest(), "size_bytes": len(content)}


def describe_stored_scan(settings: Settings, document_id: str, page_id: str) -> dict[str, object]:
    content = (settings.library_dir / ".store" / document_id / page_id / "scan.jpg").read_bytes()
    return {"extension": "jpg", "sha256": hashlib.sha256(content).hexdigest(), "size_bytes": len(content)}


def list_stored_reading_ids(settings: Settings, document_id: str, page_id: str) -> set[str]:
    return {folder.name for folder in (settings.library_dir / ".store" / document_id / page_id / "readings").iterdir()}


def describe_stored_reading_files(
    settings: Settings, document_id: str, page_id: str, reading_id: str
) -> list[dict[str, object]]:
    folder = settings.library_dir / ".store" / document_id / page_id / "readings" / reading_id
    paths = sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file())
    return [describe_file(path, (folder / path).read_bytes()) for path in paths]


def find_new_reading_id(settings: Settings, document_id: str, page_id: str, earlier_reading_ids: list[str]) -> str:
    (new_reading_id,) = list_stored_reading_ids(settings, document_id, page_id) - set(earlier_reading_ids)
    return new_reading_id


def list_positions(pages: list[Mapping[str, Any]]) -> dict[str, float | None]:
    return {page["id"]: page["position"] for page in pages}


def list_trashed_book_ids(settings: Settings, document_id: str) -> list[str]:
    return [
        json.loads(book_file.read_bytes())["document"]["id"]
        for book_file in (settings.library_dir / ".trash").glob(f"*/store/{document_id}/book.json")
    ]


@dataclass(frozen=True)
class CapturedChange:
    said_by_the_book_json: object
    expected: object


@pytest.fixture(scope="module")
def changes_of_a_book(tmp_path_factory: pytest.TempPathFactory) -> dict[str, CapturedChange]:
    changes: dict[str, CapturedChange] = {}
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client, settings = api.client, api.settings
        document_id = create_document(client, TITLE, author="Jane Doe", kind="document", notes="On loan.", unwarp=True)
        book = read_assembled_book(api, document_id)
        changes["a document created"] = CapturedChange(
            (select_document_fields(book["document"]), book["pages"]),
            (select_document_fields(read_document(api, document_id)), []),
        )

        page = upload(
            client, document_id, page_image(FIRST_PAGE_NUMBER), session_id=new_id(), seq=SEQ, hint=FIRST_PAGE_NUMBER
        ).json()
        page_id = page["id"]
        page_fields = ("id", "key", "width", "height", "session_id", "seq", "hint_number", "captured_at", "uploaded_at")
        book_page = find_page(read_assembled_book(api, document_id), page_id)
        changes["a page added"] = CapturedChange(
            ({field: book_page[field] for field in page_fields}, book_page["scan"]),
            ({field: page[field] for field in page_fields}, describe_stored_scan(settings, document_id, page_id)),
        )

        wait_until_processed(client, document_id)
        book_page = find_page(read_assembled_book(api, document_id), page_id)
        (first_reading_id,) = list_stored_reading_ids(settings, document_id, page_id)
        current_reading = book_page["readings"][-1]
        stored_files = describe_stored_reading_files(settings, document_id, page_id, first_reading_id)
        changes["a page read"] = CapturedChange(
            (book_page["status"], book_page["current_reading_id"], current_reading["id"], current_reading["files"]),
            ("done", first_reading_id, first_reading_id, stored_files),
        )

        for description, page_changes, field in (
            ("a page renumbered", {"manual_number": MANUAL_NUMBER}, "manual_number"),
            ("a manual number cleared", {"manual_number": None}, "manual_number"),
            ("a page excluded", {"excluded": True}, "excluded"),
            ("a page turned", {"rotation": QUARTER_TURN_DEGREES}, "rotation"),
        ):
            changed_page = client.patch(f"/api/pages/{page_id}", json=page_changes, headers=AUTH).json()
            book_page = find_page(read_assembled_book(api, document_id), page_id)
            changes[description] = CapturedChange(book_page[field], changed_page[field])

        wait_until_processed(client, document_id)
        book_page = find_page(read_assembled_book(api, document_id), page_id)
        turned_reading_id = find_new_reading_id(settings, document_id, page_id, [first_reading_id])
        readings_with_their_rotation = [(reading["id"], reading["rotation"]) for reading in book_page["readings"]]
        changes["a turned page read again"] = CapturedChange(
            (readings_with_their_rotation, book_page["current_reading_id"]),
            ([(first_reading_id, 0), (turned_reading_id, QUARTER_TURN_DEGREES)], turned_reading_id),
        )

        client.post(f"/api/pages/{page_id}/reprocess", headers=AUTH).raise_for_status()
        wait_until_processed(client, document_id)
        book = read_assembled_book(api, document_id)
        earlier_reading_ids = [first_reading_id, turned_reading_id]
        reprocessed_reading_id = find_new_reading_id(settings, document_id, page_id, earlier_reading_ids)
        changes["a page read again"] = CapturedChange(
            (list_reading_ids(book, page_id), find_page(book, page_id)["current_reading_id"]),
            ([*earlier_reading_ids, reprocessed_reading_id], reprocessed_reading_id),
        )

        for number in (FIRST_PAGE_NUMBER + 1, FIRST_PAGE_NUMBER + 2):
            upload(client, document_id, page_image(number)).raise_for_status()
        wait_until_processed(client, document_id)
        reading_order = [page["id"] for page in select_reading_order(read_document(api, document_id))]
        reordered = client.put(
            f"/api/documents/{document_id}/order", json={"page_ids": reading_order[::-1]}, headers=AUTH
        ).json()
        changes["pages reordered"] = CapturedChange(
            list_positions(read_assembled_book(api, document_id)["pages"]), list_positions(reordered["pages"])
        )

        restored = client.delete(f"/api/documents/{document_id}/order", headers=AUTH).json()
        changes["the order restored"] = CapturedChange(
            list_positions(read_assembled_book(api, document_id)["pages"]), list_positions(restored["pages"])
        )

        edit = {"title": NEW_TITLE, "author": "John Roe", "kind": "book", "notes": "Returned.", "unwarp": False}
        client.patch(f"/api/documents/{document_id}", json=edit, headers=AUTH).raise_for_status()
        changes["the book edited"] = CapturedChange(
            select_document_fields(read_assembled_book(api, document_id)["document"]),
            select_document_fields(read_document(api, document_id)),
        )

        client.delete(f"/api/pages/{reading_order[-1]}", headers=AUTH).raise_for_status()
        changes["a page deleted"] = CapturedChange(
            [page["id"] for page in read_assembled_book(api, document_id)["pages"]],
            [page["id"] for page in read_document(api, document_id)["pages"]],
        )

        deleted_document_id = create_document(client, "Sample Atlas")
        read_assembled_book(api, deleted_document_id)
        client.patch(f"/api/documents/{deleted_document_id}", json={"notes": "Lost."}, headers=AUTH)
        client.delete(f"/api/documents/{deleted_document_id}", headers=AUTH).raise_for_status()
    is_in_the_store = locate_book_file(settings, deleted_document_id).parent.exists()
    changes["a document deleted"] = CapturedChange(
        (is_in_the_store, list_trashed_book_ids(settings, deleted_document_id)), (False, [deleted_document_id])
    )
    return changes


@dataclass(frozen=True)
class FileState:
    inode: int
    modified_nanoseconds: int


def read_file_state(path: Path) -> FileState:
    status = path.lstat()
    return FileState(status.st_ino, status.st_mtime_ns)


@dataclass(frozen=True)
class BookJsonAcrossARestart:
    state_before_the_stop: FileState
    state_once_restarted: FileState


@pytest.fixture(scope="module")
def book_json_across_a_restart(tmp_path_factory: pytest.TempPathFactory) -> BookJsonAcrossARestart:
    directory = tmp_path_factory.mktemp("api")
    with running_api(directory) as api:
        document_id = create_document(api.client, TITLE)
        upload(api.client, document_id, page_image(FIRST_PAGE_NUMBER)).raise_for_status()
        wait_until_processed(api.client, document_id)
        wait_until_assembled(api.client, document_id)
        state_before_the_stop = read_file_state(locate_book_file(api.settings, document_id))
    with running_api(directory) as api:
        wait_until_assembled(api.client, document_id)
        return BookJsonAcrossARestart(
            state_before_the_stop, read_file_state(locate_book_file(api.settings, document_id))
        )


@dataclass(frozen=True)
class BookJsonThatCannotBeWritten:
    document_markdown: str
    title_once_writable: str


@pytest.fixture(scope="module")
def book_json_that_cannot_be_written(tmp_path_factory: pytest.TempPathFactory) -> BookJsonThatCannotBeWritten:
    with running_api(tmp_path_factory.mktemp("api")) as api:
        client = api.client
        document_id = create_document(client, TITLE)
        wait_until_assembled(client, document_id)
        book_file = locate_book_file(api.settings, document_id)
        book_file.unlink()
        book_file.mkdir()
        client.patch(f"/api/documents/{document_id}", json={"title": NEW_TITLE}, headers=AUTH).raise_for_status()
        document_markdown = client.get(f"/api/documents/{document_id}/markdown", headers=AUTH).text
        book_file.rmdir()
        return BookJsonThatCannotBeWritten(
            document_markdown, wait_for(lambda: read_new_title(api.settings, document_id))
        )


@pytest.fixture(scope="module")
def title_with_the_output_folder_replaced_by_a_file(tmp_path_factory: pytest.TempPathFactory) -> str:
    directory = tmp_path_factory.mktemp("api")
    with running_api(directory) as api:
        client = api.client
        document_id = create_document(client, TITLE)
        wait_until_assembled(client, document_id)
        output_folder = api.settings.library_dir / read_document(api, document_id)["slug"]
        shutil.move(output_folder, directory / "output-folder-kept-elsewhere")
        output_folder.write_text("A file that someone put where the book's folder was.\n", encoding="utf-8")
        client.patch(f"/api/documents/{document_id}", json={"title": NEW_TITLE}, headers=AUTH).raise_for_status()
        return wait_for(lambda: read_new_title(api.settings, document_id))


@dataclass(frozen=True)
class BookJsonBehindTheDatabase:
    manual_number_before_the_stop: int | None
    manual_number_once_restarted: int | None


@pytest.fixture(scope="module")
def book_json_behind_the_database(tmp_path_factory: pytest.TempPathFactory) -> BookJsonBehindTheDatabase:
    directory = tmp_path_factory.mktemp("api")
    with running_api(directory) as api:
        settings = api.settings
        document_id = create_document(api.client, TITLE)
        page_id = upload(api.client, document_id, page_image(FIRST_PAGE_NUMBER)).json()["id"]
        wait_until_processed(api.client, document_id)
        manual_number_before_the_stop = find_page(read_assembled_book(api, document_id), page_id)["manual_number"]
    with closing(Database(settings.db_path)) as database:
        SqliteCatalog(database).update_page(page_id, PageChanges(manual_number=MANUAL_NUMBER))
    with running_api(directory) as api:
        return BookJsonBehindTheDatabase(
            manual_number_before_the_stop,
            find_page(read_assembled_book(api, document_id), page_id)["manual_number"],
        )


class TestTheBookJsonOfABook:
    class TestWhenItsBookChanges:
        def test_should_say_the_new_state_once_each_kind_of_change_is_assembled(
            self, changes_of_a_book: dict[str, CapturedChange]
        ) -> None:
            mismatches = {
                description: change
                for description, change in changes_of_a_book.items()
                if change.said_by_the_book_json != change.expected
            }
            assert (len(changes_of_a_book), mismatches) == (CHANGE_COUNT, {})

    class TestWhenTheApiStartsAgainOnABookJsonThatSaysTheState:
        def test_should_leave_it_as_it_is_so_that_no_sync_or_backup_tool_reads_every_book_again(
            self, book_json_across_a_restart: BookJsonAcrossARestart
        ) -> None:
            assert book_json_across_a_restart.state_once_restarted == book_json_across_a_restart.state_before_the_stop

    class TestWhenItsBookJsonCannotBeWritten:
        def test_should_still_publish_the_change_in_the_document_s_folder(
            self, book_json_that_cannot_be_written: BookJsonThatCannotBeWritten
        ) -> None:
            assert f"# {NEW_TITLE}\n" in book_json_that_cannot_be_written.document_markdown

        class TestWhenItCanBeWrittenAgain:
            def test_should_say_the_change_once_the_assembly_tries_again(
                self, book_json_that_cannot_be_written: BookJsonThatCannotBeWritten
            ) -> None:
                assert book_json_that_cannot_be_written.title_once_writable == NEW_TITLE

    class TestWhenTheDocumentsFolderOfTheOutputIsReplacedByAFile:
        def test_should_still_say_the_change_since_the_output_is_a_place_others_write(
            self, title_with_the_output_folder_replaced_by_a_file: str
        ) -> None:
            assert title_with_the_output_folder_replaced_by_a_file == NEW_TITLE

    class TestWhenTheDatabaseChangedWithoutItsRewrite:
        def test_should_say_the_change_once_the_api_starts_again(
            self, book_json_behind_the_database: BookJsonBehindTheDatabase
        ) -> None:
            assert (
                book_json_behind_the_database.manual_number_before_the_stop,
                book_json_behind_the_database.manual_number_once_restarted,
            ) == (None, MANUAL_NUMBER)
