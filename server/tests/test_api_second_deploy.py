"""A library that the api took into its store, then gave back to the api of before the store with the database of
before, as a rollback does, and that this earlier api wrote to (version_2_library.py), when the api starts on it
again: through the HTTP API, the library on disk, the database and the log, with the real app, the OCR loop and the
fake sandbox on a Unix socket."""

from __future__ import annotations

import hashlib
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePath

import pytest

from scanmylib.adapters.sqlite.catalog import SqliteCatalog
from scanmylib.adapters.sqlite.database import Database
from scanmylib.config import Settings
from support import (
    AUTH,
    FileIdentities,
    capturing_the_reconciliation_s_log,
    identify_files_under,
    jpeg,
    preparing_settings,
    read_page_record,
    running_api,
    select_summaries,
    wait_for,
    wait_until_processed,
)
from version_2_library import (
    Version2Document,
    Version2OcrOutput,
    Version2Page,
    build_version_2_library,
    delete_document_as_the_previous_api,
    delete_page_as_the_previous_api,
    make_read_page,
    put_version_2_database_back,
    read_page_again_as_the_previous_api,
    upload_page_as_the_previous_api,
)

ROLLBACK_MOMENT = datetime(2026, 12, 2, 9, 30, 0, tzinfo=timezone(timedelta(hours=1)))
UNTOUCHED_PAGE = make_read_page("1a000000-0000-4000-8000-000000000001", 1)
PAGE_READ_AGAIN_WITH_OTHER_BYTES = make_read_page("1a000000-0000-4000-8000-000000000002", 2)
PAGE_READ_AGAIN_WITH_THE_SAME_BYTES = make_read_page("1a000000-0000-4000-8000-000000000003", 3)
DELETED_PAGE = make_read_page("1a000000-0000-4000-8000-000000000004", 4)
UPLOADED_PAGE = replace(make_read_page("1a000000-0000-4000-8000-000000000005", 5), status="queued", ocr_output=None)
PAGE_OF_THE_DELETED_BOOK = make_read_page("1a000000-0000-4000-8000-000000000006", 6)
BOOK = Version2Document(
    id="0a000000-0000-4000-8000-000000000001",
    slug="example-book",
    title="Example Book",
    author="Jane Doe",
    pages=(UNTOUCHED_PAGE, PAGE_READ_AGAIN_WITH_OTHER_BYTES, PAGE_READ_AGAIN_WITH_THE_SAME_BYTES, DELETED_PAGE),
)
DELETED_BOOK = Version2Document(
    id="0a000000-0000-4000-8000-000000000002",
    slug="sample-atlas",
    title="Sample Atlas",
    author="John Roe",
    pages=(PAGE_OF_THE_DELETED_BOOK,),
)
PAGES_LEFT = (UNTOUCHED_PAGE, PAGE_READ_AGAIN_WITH_OTHER_BYTES, PAGE_READ_AGAIN_WITH_THE_SAME_BYTES, UPLOADED_PAGE)
TEXT_READ_AGAIN = "## Chapter 2\n\nThe carpenter measures three times, as the earlier api read the page again.\n"
EXPECTED_SUMMARY = (
    "1 document(s) reconciled, 0 failed, 4 scan(s) and 3 reading(s) adopted, 1 page(s) without a reading,"
    " 0 file(s) of someone else left alone, 5 folder(s) of the store that no row names"
)
OK_STATUS = 200
FEWEST_FILES_OF_AN_OCR_OUTPUT = 2


def build_other_ocr_output(page: Version2Page) -> Version2OcrOutput:
    """Another OCR output of the page, of other bytes at each of the names of the first."""
    ocr_output = require_ocr_output(page)
    return replace(
        ocr_output,
        markdown=TEXT_READ_AGAIN,
        raw={**ocr_output.raw, "request_id": "request-read-again"},
        illustrations={name: jpeg(320, 300) for name in ocr_output.illustrations},
    )


def require_ocr_output(page: Version2Page) -> Version2OcrOutput:
    if page.ocr_output is None:
        raise LookupError(f"the page {page.id} has no OCR output")
    return page.ocr_output


def hash_files_under(folder: Path) -> dict[str, str]:
    return {
        path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def list_trashed_names(settings: Settings) -> list[str]:
    return sorted(path.name for path in (settings.library_dir / ".trash").iterdir())


def read_current_readings(settings: Settings, pages: tuple[Version2Page, ...]) -> dict[str, str | None]:
    return {page.id: read_page_record(settings, page.id).reading_id for page in pages}


def count_recorded_readings(settings: Settings, pages: tuple[Version2Page, ...]) -> dict[str, int]:
    with closing(Database(settings.db_path)) as database:
        catalog = SqliteCatalog(database)
        return {page.id: len(catalog.list_reading_ids(page.id)) for page in pages}


def identify_ocr_output(settings: Settings, page: Version2Page) -> FileIdentities:
    """What the document's folder holds at the names of the page's OCR output."""
    return {
        path: identity
        for path, identity in identify_files_under(settings.library_dir / BOOK.slug).items()
        if Path(path).name.startswith(page.key) and not path.startswith("scans/")
    }


def identify_current_readings(settings: Settings, pages: tuple[Version2Page, ...]) -> dict[str, FileIdentities]:
    stored_book = settings.library_dir / ".store" / BOOK.id
    return {
        page.id: identify_files_under(
            stored_book / page.id / "readings" / str(read_page_record(settings, page.id).reading_id)
        )
        for page in pages
    }


def count_reading_folders(settings: Settings, pages: tuple[Version2Page, ...]) -> dict[str, int]:
    stored_book = settings.library_dir / ".store" / BOOK.id
    return {page.id: len(list((stored_book / page.id / "readings").iterdir())) for page in pages}


@dataclass(frozen=True)
class SecondDeploy:
    stored_hashes_before_the_rollback: dict[str, str]
    stored_hashes: dict[str, str]
    current_readings_before_the_rollback: dict[str, str | None]
    current_readings: dict[str, str | None]
    recorded_reading_counts: dict[str, int]
    ocr_outputs: dict[str, FileIdentities]
    files_of_the_current_readings: dict[str, FileIdentities]
    reading_folder_counts: dict[str, int]
    trashed_names_under_the_previous_api: list[str]
    trashed_names: list[str]
    summaries: list[str]
    document_titles: list[str]
    served_page_ids: list[str]
    markdown_of_the_page_read_again_with_other_bytes: str
    assembled_markdown: str


@pytest.fixture(scope="module")
def second_deploy(tmp_path_factory: pytest.TempPathFactory) -> SecondDeploy:
    directory = tmp_path_factory.mktemp("api")
    with preparing_settings(directory) as settings:
        build_version_2_library(settings, [BOOK, DELETED_BOOK])
    with capturing_the_reconciliation_s_log() as records, running_api(directory) as api:
        wait_for(lambda: select_summaries(records))
        api.client.post(f"/api/pages/{UNTOUCHED_PAGE.id}/reprocess", headers=AUTH).raise_for_status()
        wait_until_processed(api.client, BOOK.id)
    stored_hashes_before_the_rollback = hash_files_under(settings.library_dir / ".store")
    current_readings_before_the_rollback = read_current_readings(settings, BOOK.pages)

    put_version_2_database_back(settings)
    read_page_again_as_the_previous_api(
        settings,
        BOOK,
        PAGE_READ_AGAIN_WITH_OTHER_BYTES,
        build_other_ocr_output(PAGE_READ_AGAIN_WITH_OTHER_BYTES),
        ROLLBACK_MOMENT,
    )
    read_page_again_as_the_previous_api(
        settings,
        BOOK,
        PAGE_READ_AGAIN_WITH_THE_SAME_BYTES,
        require_ocr_output(PAGE_READ_AGAIN_WITH_THE_SAME_BYTES),
        ROLLBACK_MOMENT,
    )
    delete_page_as_the_previous_api(settings, BOOK, DELETED_PAGE, ROLLBACK_MOMENT)
    delete_document_as_the_previous_api(settings, DELETED_BOOK, ROLLBACK_MOMENT)
    upload_page_as_the_previous_api(settings, BOOK, UPLOADED_PAGE)
    trashed_names_under_the_previous_api = list_trashed_names(settings)

    with capturing_the_reconciliation_s_log() as records, running_api(directory) as api:
        summaries = wait_for(lambda: select_summaries(records))
        wait_until_processed(api.client, BOOK.id)
        documents = api.client.get("/api/documents", headers=AUTH).json()["documents"]
        page_statuses = {
            page.id: api.client.get(f"/api/pages/{page.id}", headers=AUTH).status_code
            for page in (*BOOK.pages, UPLOADED_PAGE, PAGE_OF_THE_DELETED_BOOK)
        }
        page_read_again = api.client.get(f"/api/pages/{PAGE_READ_AGAIN_WITH_OTHER_BYTES.id}", headers=AUTH).json()
        assembled_markdown = api.client.get(f"/api/documents/{BOOK.id}/markdown", headers=AUTH).text
    return SecondDeploy(
        stored_hashes_before_the_rollback=stored_hashes_before_the_rollback,
        stored_hashes=hash_files_under(settings.library_dir / ".store"),
        current_readings_before_the_rollback=current_readings_before_the_rollback,
        current_readings=read_current_readings(settings, PAGES_LEFT),
        recorded_reading_counts=count_recorded_readings(settings, PAGES_LEFT),
        ocr_outputs={page.id: identify_ocr_output(settings, page) for page in PAGES_LEFT},
        files_of_the_current_readings=identify_current_readings(settings, PAGES_LEFT),
        reading_folder_counts=count_reading_folders(settings, PAGES_LEFT),
        trashed_names_under_the_previous_api=trashed_names_under_the_previous_api,
        trashed_names=list_trashed_names(settings),
        summaries=summaries,
        document_titles=[document["title"] for document in documents],
        served_page_ids=sorted(page_id for page_id, status in page_statuses.items() if status == OK_STATUS),
        markdown_of_the_page_read_again_with_other_bytes=page_read_again["markdown"],
        assembled_markdown=assembled_markdown,
    )


class TestAMigratedLibraryThatThePreviousApiWroteToAfterARollback:
    class TestWhenTheApiStartsOnItAgain:
        def test_should_give_each_page_one_reading_its_current_one(self, second_deploy: SecondDeploy) -> None:
            assert (
                len(second_deploy.recorded_reading_counts),
                [page_id for page_id, reading_id in second_deploy.current_readings.items() if reading_id is None],
                [page_id for page_id, count in second_deploy.recorded_reading_counts.items() if count != 1],
            ) == (len(PAGES_LEFT), [], [])

        def test_should_show_each_page_s_ocr_output_from_its_current_reading_folder_alone(
            self, second_deploy: SecondDeploy
        ) -> None:
            pages_shown_from_elsewhere = [
                page_id
                for page_id, ocr_output in second_deploy.ocr_outputs.items()
                if ocr_output != second_deploy.files_of_the_current_readings[page_id]
            ]
            assert (
                [len(ocr_output) >= FEWEST_FILES_OF_AN_OCR_OUTPUT for ocr_output in second_deploy.ocr_outputs.values()],
                pages_shown_from_elsewhere,
            ) == ([True, True, True, True], [])

        def test_should_keep_every_scan_and_reading_that_the_store_held_before_the_rollback_byte_for_byte(
            self, second_deploy: SecondDeploy
        ) -> None:
            hashes_before = {
                path: file_hash
                for path, file_hash in second_deploy.stored_hashes_before_the_rollback.items()
                if PurePath(path).name != "book.json"
            }
            hashes_of_the_same_paths = {
                path: file_hash for path, file_hash in second_deploy.stored_hashes.items() if path in hashes_before
            }
            assert (len(hashes_before) > 0, hashes_of_the_same_paths) == (True, hashes_before)

        def test_should_count_the_folders_that_no_row_names_any_more_and_adopt_what_the_previous_api_wrote(
            self, second_deploy: SecondDeploy
        ) -> None:
            assert [summary.split(": ", 1)[1] for summary in second_deploy.summaries] == [EXPECTED_SUMMARY]

        def test_should_send_nothing_to_the_trash_beyond_what_the_previous_api_moved_there(
            self, second_deploy: SecondDeploy
        ) -> None:
            assert (len(second_deploy.trashed_names), second_deploy.trashed_names) == (
                4,
                second_deploy.trashed_names_under_the_previous_api,
            )

        def test_should_serve_the_books_and_the_pages_that_the_previous_api_left(
            self, second_deploy: SecondDeploy
        ) -> None:
            assert (second_deploy.document_titles, second_deploy.served_page_ids) == (
                [BOOK.title],
                sorted(page.id for page in PAGES_LEFT),
            )

        class TestWhenAPageWasNotTouchedSinceTheApiReadItAgainBeforeTheRollback:
            def test_should_record_the_reading_folder_that_its_output_links_under_its_id_and_make_no_other(
                self, second_deploy: SecondDeploy
            ) -> None:
                page_id = UNTOUCHED_PAGE.id
                assert (
                    second_deploy.current_readings[page_id],
                    second_deploy.reading_folder_counts[page_id],
                ) == (second_deploy.current_readings_before_the_rollback[page_id], 2)

        class TestWhenThePreviousApiReadAPageAgain:
            def test_should_adopt_its_output_in_a_new_reading_folder_whether_its_bytes_are_others_or_the_same(
                self, second_deploy: SecondDeploy
            ) -> None:
                pages_read_again = (PAGE_READ_AGAIN_WITH_OTHER_BYTES.id, PAGE_READ_AGAIN_WITH_THE_SAME_BYTES.id)
                assert [
                    (
                        second_deploy.current_readings[page_id]
                        != second_deploy.current_readings_before_the_rollback[page_id],
                        second_deploy.reading_folder_counts[page_id],
                    )
                    for page_id in pages_read_again
                ] == [(True, 2), (True, 2)]

            def test_should_serve_the_text_that_the_previous_api_read(self, second_deploy: SecondDeploy) -> None:
                assert second_deploy.markdown_of_the_page_read_again_with_other_bytes == TEXT_READ_AGAIN

            def test_should_assemble_the_book_with_the_text_that_the_previous_api_read(
                self, second_deploy: SecondDeploy
            ) -> None:
                assert TEXT_READ_AGAIN.strip() in second_deploy.assembled_markdown
