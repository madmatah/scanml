"""The store reconciled with the documents' folders when the api starts, through the HTTP API, the library on disk and
the log: the real app, the OCR loop and the fake sandbox on a Unix socket."""

from __future__ import annotations

import errno
import logging
import os
import sqlite3
import threading
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path, PurePath

import pytest
from fastapi.testclient import TestClient

from scanmylib.adapters.filesystem.library_files import FilesystemLibrary
from scanmylib.application.library_files import Republication
from scanmylib.config import Settings
from scanmylib.domain.records import PageRecord
from support import (
    AUTH,
    FileIdentities,
    capturing_the_reconciliation_s_log,
    create_document,
    identify,
    identify_files_under,
    page_image,
    read_page_record,
    running_api,
    select_messages,
    select_summaries,
    upload,
    wait_for,
    wait_until_processed,
)

FAILING_DOCUMENT_ID = "0a000000-0000-4000-8000-000000000000"
DOCUMENT_ID = "0b000000-0000-4000-8000-000000000000"
UNNAMED_READING_ID = "4f000000-0000-4000-8000-000000000000"
REFUSED_PAGE_ID = "page-of-an-older-library"
REFUSED_KEY = "a key of an older library"
REFUSED_SCAN_EXTENSION = "gif"
REFUSED_DOCUMENT_ID = "document-of-an-older-library"
REFUSAL_STATUS = 400
SOMEONE_S_NOTES = b"notes that someone keeps beside the page"
ILLUSTRATION_OF_A_FAILED_ATTEMPT = b"an illustration that a failed attempt left"
SCAN_OF_ANOTHER_SIZE = b"a scan of another size"
EXPECTED_SUMMARY = (
    "1 document(s) reconciled, 1 failed, 0 scan(s) and 0 reading(s) adopted, 1 page(s) without a reading,"
    " 3 file(s) of someone else left alone, 1 folder(s) of the store that no row names"
)


def put_document(client: TestClient, document_id: str, title: str) -> str:
    client.put(f"/api/documents/{document_id}", json={"title": title}, headers=AUTH).raise_for_status()
    slug: str = client.get(f"/api/documents/{document_id}", headers=AUTH).json()["slug"]
    return slug


def identify_names_of_the_page(document_folder: Path, key: str) -> FileIdentities:
    return {
        path: identity
        for path, identity in identify_files_under(document_folder).items()
        if PurePath(path).name.startswith(key)
    }


def locate_stored_page(settings: Settings, page: PageRecord) -> Path:
    return settings.library_dir / ".store" / page.document_id / page.id


def locate_current_reading(settings: Settings, page: PageRecord) -> Path:
    if page.reading_id is None:
        raise LookupError(f"the page {page.id} has no reading")
    return locate_stored_page(settings, page) / "readings" / page.reading_id


def identify_recorded_files(settings: Settings, page: PageRecord) -> FileIdentities:
    """The names that a document's folder gives a page whose scan and current reading are published."""
    stored_page = locate_stored_page(settings, page)
    return {
        f"scans/{page.key}.{page.scan_ext}": identify(stored_page / f"scan.{page.scan_ext}"),
        **identify_files_under(locate_current_reading(settings, page)),
    }


def remove_the_names_of_the_page(document_folder: Path, key: str) -> None:
    for path in identify_names_of_the_page(document_folder, key):
        (document_folder / path).unlink()


def leave_the_names_on_the_other_reading(settings: Settings, document_folder: Path, page: PageRecord) -> None:
    current_reading = locate_current_reading(settings, page)
    (other_reading,) = (folder for folder in current_reading.parent.iterdir() if folder != current_reading)
    for path in identify_files_under(other_reading):
        (document_folder / path).unlink()
        os.link(other_reading / path, document_folder / path)


def leave_an_illustration_of_a_failed_attempt(settings: Settings, document_folder: Path, page: PageRecord) -> Path:
    unnamed_reading = locate_current_reading(settings, page).parent / UNNAMED_READING_ID
    path = f"images/{page.key}_9.jpg"
    (unnamed_reading / path).parent.mkdir(parents=True)
    (unnamed_reading / path).write_bytes(ILLUSTRATION_OF_A_FAILED_ATTEMPT)
    os.link(unnamed_reading / path, document_folder / path)
    return unnamed_reading


def put_files_of_someone_else(settings: Settings, document_folder: Path, page: PageRecord) -> list[Path]:
    illustration_that_the_reading_lacks = document_folder / "images" / f"{page.key}_7.jpg"
    illustration_that_the_reading_lacks.write_bytes(SOMEONE_S_NOTES)
    raw_result = document_folder / "ocr" / f"{page.key}.json"
    raw_result.unlink()
    raw_result.write_bytes(SOMEONE_S_NOTES)
    link_into_the_store = document_folder / "images" / f"{page.key}_8.jpg"
    link_into_the_store.symlink_to(locate_current_reading(settings, page) / "images" / f"{page.key}_1.jpg")
    return [illustration_that_the_reading_lacks, raw_result, link_into_the_store]


def read_name(name: Path) -> object:
    if not os.path.lexists(name):
        return None
    if name.is_symlink():
        return os.readlink(name)
    return identify(name), name.read_bytes()


def lose_stored_files_of_the_page(settings: Settings, page: PageRecord) -> None:
    (locate_current_reading(settings, page) / "pages" / f"{page.key}.md").unlink()
    stored_scan = locate_stored_page(settings, page) / f"scan.{page.scan_ext}"
    stored_scan.unlink()
    stored_scan.write_bytes(SCAN_OF_ANOTHER_SIZE)


def refuse_the_links_into(folder: Path, link: Callable[..., None]) -> Callable[..., None]:
    def link_all_but_into_the_folder(source: str | Path, destination: str | Path, **options: object) -> None:
        if Path(destination).is_relative_to(folder):
            raise OSError(errno.EPERM, os.strerror(errno.EPERM))
        link(source, destination, **options)

    return link_all_but_into_the_folder


@dataclass(frozen=True)
class ReconciledPage:
    names: FileIdentities
    recorded_files: FileIdentities


@dataclass(frozen=True)
class RestartedLibrary:
    lost_page: ReconciledPage
    markdown_of_the_lost_page_once_read: str
    markdown_of_the_lost_page_once_restarted: str
    page_left_on_another_reading: ReconciledPage
    unnamed_reading_files: FileIdentities
    unnamed_reading_files_once_restarted: FileIdentities
    page_beside_files_of_someone_else: ReconciledPage
    files_of_someone_else: list[object]
    files_of_someone_else_once_restarted: list[object]
    key_of_the_page_whose_stored_files_are_lost: str
    names_of_the_page_whose_stored_files_are_lost: FileIdentities
    page_of_the_failing_document: ReconciledPage
    page_of_the_failing_document_once_restarted_again: ReconciledPage
    trashed_names: list[str]
    summaries: list[str]
    warnings: list[str]
    errors: list[str]


def capture_reconciled_page(settings: Settings, document_folder: Path, page: PageRecord) -> ReconciledPage:
    return ReconciledPage(
        names=identify_names_of_the_page(document_folder, page.key),
        recorded_files=identify_recorded_files(settings, page),
    )


@pytest.fixture(scope="module")
def restarted_library(tmp_path_factory: pytest.TempPathFactory) -> RestartedLibrary:
    directory = tmp_path_factory.mktemp("api")
    with running_api(directory) as api:
        settings = api.settings
        failing_slug = put_document(api.client, FAILING_DOCUMENT_ID, "Failing Atlas")
        slug = put_document(api.client, DOCUMENT_ID, "Sample Café Guide")
        page_ids = [upload(api.client, DOCUMENT_ID, page_image(number)).json()["id"] for number in (1, 2, 3, 4)]
        wait_until_processed(api.client, DOCUMENT_ID)
        api.client.post(f"/api/pages/{page_ids[1]}/reprocess", headers=AUTH).raise_for_status()
        wait_until_processed(api.client, DOCUMENT_ID)
        api.fake_ocr.fail_next(REFUSAL_STATUS)
        upload(api.client, DOCUMENT_ID, page_image(5)).raise_for_status()
        wait_until_processed(api.client, DOCUMENT_ID)
        failing_page_id = upload(api.client, FAILING_DOCUMENT_ID, page_image(6)).json()["id"]
        wait_until_processed(api.client, FAILING_DOCUMENT_ID)
        markdown_once_read: str = api.client.get(f"/api/pages/{page_ids[0]}", headers=AUTH).json()["markdown"]
    lost_page, page_left_on_another_reading, page_beside_files, page_whose_stored_files_are_lost = (
        read_page_record(settings, page_id) for page_id in page_ids
    )
    page_of_the_failing_document = read_page_record(settings, failing_page_id)
    document_folder = settings.library_dir / slug
    failing_document_folder = settings.library_dir / failing_slug

    remove_the_names_of_the_page(document_folder, lost_page.key)
    leave_the_names_on_the_other_reading(settings, document_folder, page_left_on_another_reading)
    unnamed_reading = leave_an_illustration_of_a_failed_attempt(settings, document_folder, page_left_on_another_reading)
    unnamed_reading_files = identify_files_under(unnamed_reading)
    names_of_someone_else = put_files_of_someone_else(settings, document_folder, page_beside_files)
    files_of_someone_else = [read_name(name) for name in names_of_someone_else]
    remove_the_names_of_the_page(document_folder, page_whose_stored_files_are_lost.key)
    lose_stored_files_of_the_page(settings, page_whose_stored_files_are_lost)
    remove_the_names_of_the_page(failing_document_folder, page_of_the_failing_document.key)

    with pytest.MonkeyPatch.context() as patch, capturing_the_reconciliation_s_log() as records:
        patch.setattr(os, "link", refuse_the_links_into(failing_document_folder, os.link))
        with running_api(directory) as api:
            wait_for(lambda: select_summaries(records))
            markdown_once_restarted: str = api.client.get(f"/api/pages/{page_ids[0]}", headers=AUTH).json()["markdown"]
        restarted_library = RestartedLibrary(
            lost_page=capture_reconciled_page(settings, document_folder, lost_page),
            markdown_of_the_lost_page_once_read=markdown_once_read,
            markdown_of_the_lost_page_once_restarted=markdown_once_restarted,
            page_left_on_another_reading=capture_reconciled_page(
                settings, document_folder, page_left_on_another_reading
            ),
            unnamed_reading_files=unnamed_reading_files,
            unnamed_reading_files_once_restarted=identify_files_under(unnamed_reading),
            page_beside_files_of_someone_else=capture_reconciled_page(settings, document_folder, page_beside_files),
            files_of_someone_else=files_of_someone_else,
            files_of_someone_else_once_restarted=[read_name(name) for name in names_of_someone_else],
            key_of_the_page_whose_stored_files_are_lost=page_whose_stored_files_are_lost.key,
            names_of_the_page_whose_stored_files_are_lost=identify_names_of_the_page(
                document_folder, page_whose_stored_files_are_lost.key
            ),
            page_of_the_failing_document=capture_reconciled_page(
                settings, failing_document_folder, page_of_the_failing_document
            ),
            page_of_the_failing_document_once_restarted_again=ReconciledPage({}, {}),
            trashed_names=sorted(path.name for path in (settings.library_dir / ".trash").iterdir()),
            summaries=select_summaries(records),
            warnings=select_messages(records, logging.WARNING),
            errors=select_messages(records, logging.ERROR),
        )
    with capturing_the_reconciliation_s_log() as records, running_api(directory):
        wait_for(lambda: select_summaries(records))
    return replace(
        restarted_library,
        page_of_the_failing_document_once_restarted_again=capture_reconciled_page(
            settings, failing_document_folder, page_of_the_failing_document
        ),
    )


def rename_page_in_the_database(settings: Settings, page_id: str, new_page_id: str) -> None:
    with closing(sqlite3.connect(settings.db_path)) as connection, connection:
        connection.execute("UPDATE pages SET id = ? WHERE id = ?", (new_page_id, page_id))
        connection.execute("UPDATE readings SET page_id = ? WHERE page_id = ?", (new_page_id, page_id))


def rename_document_in_the_database(settings: Settings, document_id: str, new_document_id: str) -> None:
    with closing(sqlite3.connect(settings.db_path)) as connection, connection:
        connection.execute("UPDATE documents SET id = ? WHERE id = ?", (new_document_id, document_id))
        connection.execute("UPDATE pages SET document_id = ? WHERE document_id = ?", (new_document_id, document_id))


def give_the_page_a_refused_id(settings: Settings, page: PageRecord) -> str:
    rename_page_in_the_database(settings, page.id, REFUSED_PAGE_ID)
    return page.key


def give_the_page_a_refused_key(settings: Settings, page: PageRecord) -> str:
    with closing(sqlite3.connect(settings.db_path)) as connection, connection:
        connection.execute("UPDATE pages SET key = ? WHERE id = ?", (REFUSED_KEY, page.id))
    return REFUSED_KEY


def give_the_page_a_refused_scan_extension(settings: Settings, page: PageRecord) -> str:
    with closing(sqlite3.connect(settings.db_path)) as connection, connection:
        connection.execute("UPDATE pages SET scan_ext = ? WHERE id = ?", (REFUSED_SCAN_EXTENSION, page.id))
    return page.key


REFUSED_NAMES = {
    "its id": give_the_page_a_refused_id,
    "its key": give_the_page_a_refused_key,
    "the extension of its scan": give_the_page_a_refused_scan_extension,
}


@dataclass(frozen=True)
class LibraryWithRefusedIds:
    logged_keys_of_the_refused_pages: dict[str, str]
    names_of_the_refused_pages: dict[str, FileIdentities]
    other_page_of_its_document: ReconciledPage
    names_of_the_page_of_the_refused_document: FileIdentities
    warnings: list[str]
    errors: list[str]


@pytest.fixture(scope="module")
def library_with_refused_ids(tmp_path_factory: pytest.TempPathFactory) -> LibraryWithRefusedIds:
    directory = tmp_path_factory.mktemp("api")
    with running_api(directory) as api:
        settings = api.settings
        slug = put_document(api.client, DOCUMENT_ID, "Sample Café Guide")
        refused_slug = put_document(api.client, FAILING_DOCUMENT_ID, "Failing Atlas")
        page_ids = [upload(api.client, DOCUMENT_ID, page_image(number)).json()["id"] for number in (1, 2, 3, 4)]
        page_ids.append(upload(api.client, FAILING_DOCUMENT_ID, page_image(5)).json()["id"])
        wait_until_processed(api.client, DOCUMENT_ID)
        wait_until_processed(api.client, FAILING_DOCUMENT_ID)
    *refused_pages, other_page, page_of_the_refused_document = (
        read_page_record(settings, page_id) for page_id in page_ids
    )
    document_folder = settings.library_dir / slug
    refused_document_folder = settings.library_dir / refused_slug
    logged_keys_of_the_refused_pages = {
        refused_name: give_the_page_the_refused_name(settings, refused_page)
        for (refused_name, give_the_page_the_refused_name), refused_page in zip(
            REFUSED_NAMES.items(), refused_pages, strict=True
        )
    }
    rename_document_in_the_database(settings, FAILING_DOCUMENT_ID, REFUSED_DOCUMENT_ID)
    for refused_page in refused_pages:
        remove_the_names_of_the_page(document_folder, refused_page.key)
    remove_the_names_of_the_page(document_folder, other_page.key)
    remove_the_names_of_the_page(refused_document_folder, page_of_the_refused_document.key)

    with capturing_the_reconciliation_s_log() as records, running_api(directory):
        wait_for(lambda: select_summaries(records))
    return LibraryWithRefusedIds(
        logged_keys_of_the_refused_pages=logged_keys_of_the_refused_pages,
        names_of_the_refused_pages={
            refused_name: identify_names_of_the_page(document_folder, refused_page.key)
            for refused_name, refused_page in zip(REFUSED_NAMES, refused_pages, strict=True)
        },
        other_page_of_its_document=capture_reconciled_page(settings, document_folder, other_page),
        names_of_the_page_of_the_refused_document=identify_names_of_the_page(
            refused_document_folder, page_of_the_refused_document.key
        ),
        warnings=select_messages(records, logging.WARNING),
        errors=select_messages(records, logging.ERROR),
    )


@dataclass(frozen=True)
class HeldReconciliation:
    health_status: int
    upload_status: int
    page_status_while_held: str
    parse_request_count_while_held: int
    engine_load_count_while_held: int
    page_status_once_released: str


@pytest.fixture(scope="module")
def held_reconciliation(tmp_path_factory: pytest.TempPathFactory) -> HeldReconciliation:
    directory = tmp_path_factory.mktemp("api")
    with running_api(directory) as api:
        document_id = create_document(api.client)
        upload(api.client, document_id, page_image(1)).raise_for_status()
        wait_until_processed(api.client, document_id)
    reached = threading.Event()
    released = threading.Event()
    republish_scan = FilesystemLibrary.republish_scan

    def held_republish_scan(
        self: FilesystemLibrary, slug: str, key: str, extension: str, stored_scan: PurePath, *, stored_page: PurePath
    ) -> Republication:
        reached.set()
        released.wait()
        return republish_scan(self, slug, key, extension, stored_scan, stored_page=stored_page)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(FilesystemLibrary, "republish_scan", held_republish_scan)
        with running_api(directory) as api:
            try:
                wait_for(reached.is_set)
                health_status = api.client.get("/api/health").status_code
                other_document_id = create_document(api.client, title="Another Guide")
                uploaded_page = upload(api.client, other_document_id, page_image(2))
                page_id = uploaded_page.json()["id"]
                page_status_while_held = api.client.get(f"/api/pages/{page_id}", headers=AUTH).json()["status"]
                parse_request_count_while_held = len(api.fake_ocr.requests)
                engine_load_count_while_held = api.fake_ocr.load_requests
            finally:
                released.set()
            document = wait_until_processed(api.client, other_document_id)
    return HeldReconciliation(
        health_status=health_status,
        upload_status=uploaded_page.status_code,
        page_status_while_held=page_status_while_held,
        parse_request_count_while_held=parse_request_count_while_held,
        engine_load_count_while_held=engine_load_count_while_held,
        page_status_once_released=document["pages"][0]["status"],
    )


class TestALibraryWhoseApiStartsAgain:
    class TestWhenItsFolderLostTheFilesOfAPage:
        def test_should_give_the_page_its_scan_and_the_files_of_its_reading_back_as_the_stored_files_themselves(
            self, restarted_library: RestartedLibrary
        ) -> None:
            lost_page = restarted_library.lost_page
            assert (len(lost_page.names), lost_page.names) == (4, lost_page.recorded_files)

        def test_should_serve_the_text_of_the_page_again(self, restarted_library: RestartedLibrary) -> None:
            assert (
                len(restarted_library.markdown_of_the_lost_page_once_read) > 0,
                restarted_library.markdown_of_the_lost_page_once_restarted,
            ) == (True, restarted_library.markdown_of_the_lost_page_once_read)

    class TestWhenTheNamesOfAPageWereLeftOnAnotherReadingWithAnIllustrationThatItsCurrentReadingLacks:
        def test_should_leave_the_names_of_the_page_on_its_current_reading_only_that_illustration_gone(
            self, restarted_library: RestartedLibrary
        ) -> None:
            page = restarted_library.page_left_on_another_reading
            assert (len(page.names), page.names) == (4, page.recorded_files)

        def test_should_send_nothing_to_the_trash_since_the_store_keeps_every_file_that_lost_its_name(
            self, restarted_library: RestartedLibrary
        ) -> None:
            assert restarted_library.trashed_names == []

    class TestWhenTheStoreKeepsAFolderThatNoRowNames:
        def test_should_leave_the_folder_where_it_is_with_its_files(self, restarted_library: RestartedLibrary) -> None:
            assert (
                len(restarted_library.unnamed_reading_files),
                restarted_library.unnamed_reading_files_once_restarted,
            ) == (1, restarted_library.unnamed_reading_files)

        def test_should_log_the_folder(self, restarted_library: RestartedLibrary) -> None:
            warnings = [warning for warning in restarted_library.warnings if "no row names" in warning]
            assert [f": that of the reading {UNNAMED_READING_ID} of the page " in warning for warning in warnings] == [
                True
            ]

    class TestWhenFilesOfSomeoneElseStandAtNamesOfAPageThatHasAReading:
        def test_should_leave_each_at_its_name_the_same_file_with_the_same_content(
            self, restarted_library: RestartedLibrary
        ) -> None:
            assert (
                len(restarted_library.files_of_someone_else),
                restarted_library.files_of_someone_else_once_restarted,
            ) == (3, restarted_library.files_of_someone_else)

        def test_should_leave_the_other_names_of_the_page_on_its_stored_files(
            self, restarted_library: RestartedLibrary
        ) -> None:
            page = restarted_library.page_beside_files_of_someone_else
            other_recorded_files = {
                path: file for path, file in page.recorded_files.items() if not path.startswith("ocr/")
            }
            other_names = {path: file for path, file in page.names.items() if path in other_recorded_files}
            assert (len(other_recorded_files), other_names) == (3, other_recorded_files)

    class TestWhenTheStoreLacksAFileOfAReadingAndKeepsAScanOfAnotherSize:
        def test_should_make_no_name_for_the_page_since_its_files_are_not_those_recorded(
            self, restarted_library: RestartedLibrary
        ) -> None:
            assert restarted_library.names_of_the_page_whose_stored_files_are_lost == {}

        def test_should_log_the_scan_and_the_reading_of_the_page(self, restarted_library: RestartedLibrary) -> None:
            key = restarted_library.key_of_the_page_whose_stored_files_are_lost
            warnings = [warning for warning in restarted_library.warnings if warning.startswith(f"page {key} ")]
            assert ["keeps a scan of" in warnings[0], "lacks files of its reading" in warnings[1], len(warnings)] == [
                True,
                True,
                2,
            ]

    class TestWhenTheFolderOfADocumentCannotBeLinked:
        def test_should_log_the_document_with_its_id(self, restarted_library: RestartedLibrary) -> None:
            assert restarted_library.errors == [
                f"document {FAILING_DOCUMENT_ID}: cannot reconcile its folder with the store"
            ]

        def test_should_leave_the_document_as_it_was(self, restarted_library: RestartedLibrary) -> None:
            assert restarted_library.page_of_the_failing_document.names == {}

        class TestWhenTheApiStartsOnceMore:
            def test_should_reconcile_the_document_then(self, restarted_library: RestartedLibrary) -> None:
                page = restarted_library.page_of_the_failing_document_once_restarted_again
                assert (len(page.names), page.names) == (4, page.recorded_files)

    class TestWhenARowHoldsANameOfAPageThatTheStoreBuildsNoPathFrom:
        def test_should_log_the_page_with_the_id_of_its_document_whichever_of_its_names_is_refused(
            self, library_with_refused_ids: LibraryWithRefusedIds
        ) -> None:
            keys = library_with_refused_ids.logged_keys_of_the_refused_pages
            warnings = [warning for warning in library_with_refused_ids.warnings if "builds no path from" in warning]
            assert (list(keys), sorted(warning.split(":")[0] for warning in warnings)) == (
                list(REFUSED_NAMES),
                sorted(f"page {key} of the document {DOCUMENT_ID}" for key in keys.values()),
            )

        def test_should_leave_the_page_as_it_is(self, library_with_refused_ids: LibraryWithRefusedIds) -> None:
            assert library_with_refused_ids.names_of_the_refused_pages == {
                "its id": {},
                "its key": {},
                "the extension of its scan": {},
            }

        def test_should_reconcile_the_other_pages_of_its_document(
            self, library_with_refused_ids: LibraryWithRefusedIds
        ) -> None:
            page = library_with_refused_ids.other_page_of_its_document
            assert (len(page.names), page.names) == (4, page.recorded_files)

    class TestWhenARowHoldsADocumentIdThatTheStoreBuildsNoPathFrom:
        def test_should_log_the_document_as_one_that_fails(
            self, library_with_refused_ids: LibraryWithRefusedIds
        ) -> None:
            assert library_with_refused_ids.errors == [
                f"document {REFUSED_DOCUMENT_ID}: cannot reconcile its folder with the store"
            ]

        def test_should_leave_its_pages_as_they_are(self, library_with_refused_ids: LibraryWithRefusedIds) -> None:
            assert library_with_refused_ids.names_of_the_page_of_the_refused_document == {}

    class TestWhenTheReconciliationEnds:
        def test_should_sum_it_up_in_one_line_with_its_counts(self, restarted_library: RestartedLibrary) -> None:
            assert [summary.split(": ", 1)[1] for summary in restarted_library.summaries] == [EXPECTED_SUMMARY]

    class TestWhenTheReconciliationIsStillRunning:
        def test_should_answer_the_health_route(self, held_reconciliation: HeldReconciliation) -> None:
            assert held_reconciliation.health_status == 200

        def test_should_accept_a_page_uploaded_to_another_document(
            self, held_reconciliation: HeldReconciliation
        ) -> None:
            assert held_reconciliation.upload_status == 201

        def test_should_read_no_page_so_that_none_is_read_while_its_files_are_looked_at(
            self, held_reconciliation: HeldReconciliation
        ) -> None:
            assert (
                held_reconciliation.page_status_while_held,
                held_reconciliation.parse_request_count_while_held,
            ) == ("queued", 0)

        def test_should_not_ask_the_sandbox_to_load_its_engine_for_a_page_that_cannot_be_read_yet(
            self, held_reconciliation: HeldReconciliation
        ) -> None:
            assert held_reconciliation.engine_load_count_while_held == 0

        class TestWhenItHasEnded:
            def test_should_read_the_pages_that_waited(self, held_reconciliation: HeldReconciliation) -> None:
                assert held_reconciliation.page_status_once_released == "done"
