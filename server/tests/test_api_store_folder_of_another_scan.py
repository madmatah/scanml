"""A page whose folder of the store already holds a scan that no row names, as a database put back from before the
store leaves one: when the phone sends the page again under its id, and when the api adopts the page at its start,
through the HTTP API, the library on disk, the database and the log, with the real app, the OCR loop and the fake
sandbox on a Unix socket."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path

import pytest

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
    preparing_settings,
    read_page_record,
    running_api,
    select_messages,
    select_summaries,
    upload,
    wait_for,
    wait_until_processed,
)
from version_2_library import Version2Document, build_version_2_library, make_read_page

PAGE_ID = "1c000000-0000-4000-8000-000000000000"
READING_OF_THE_EARLIER_PAGE_ID = "4c000000-0000-4000-8000-000000000000"
EARLIER_SCAN = b"the scan of the page that an earlier release deleted"
EARLIER_MARKDOWN = b"## Chapter 9\n\nThe text of the page that an earlier release deleted.\n"
CREATED_STATUS = 201
READ_ONLY_MODE = 0o444
PAGE_WHOSE_STORED_SCAN_DIFFERS = make_read_page("1d000000-0000-4000-8000-000000000000", 1)
PAGE_WHOSE_STORED_SCAN_IS_A_COPY = make_read_page("1e000000-0000-4000-8000-000000000000", 2)
BOOK = Version2Document(
    id="0d000000-0000-4000-8000-000000000000",
    slug="example-book",
    title="Example Book",
    author="Jane Doe",
    pages=(PAGE_WHOSE_STORED_SCAN_DIFFERS, PAGE_WHOSE_STORED_SCAN_IS_A_COPY),
)
EXPECTED_SUMMARY = (
    "1 document(s) reconciled, 0 failed, 2 scan(s) and 2 reading(s) adopted, 0 page(s) without a reading,"
    " 0 file(s) of someone else left alone, 1 folder(s) of the store that no row names"
)


def hash_content(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def read_recorded_scan_hash(page: PageRecord) -> str | None:
    return None if page.scan_record is None else page.scan_record.sha256


def keep_an_earlier_page_in_the_store(settings: Settings, document_id: str, page_id: str, scan: bytes) -> Path:
    """The folder of the store of a page that the api read, then lost the row of: its scan and one reading."""
    stored_page = settings.library_dir / ".store" / document_id / page_id
    markdown = stored_page / "readings" / READING_OF_THE_EARLIER_PAGE_ID / "pages" / "earlier.md"
    markdown.parent.mkdir(parents=True)
    for stored_file, content in ((stored_page / "scan.jpg", scan), (markdown, EARLIER_MARKDOWN)):
        stored_file.write_bytes(content)
        stored_file.chmod(READ_ONLY_MODE)
    return stored_page


def read_files_under(folder: Path) -> dict[str, bytes]:
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def list_trash_folders(settings: Settings) -> list[Path]:
    return sorted((settings.library_dir / ".trash").iterdir())


@dataclass(frozen=True)
class TrashedStoreFolder:
    files_once_kept: FileIdentities
    contents_once_kept: dict[str, bytes]
    trash_folder_names: list[str]
    expected_trash_folder_name_end: str
    trashed_files: FileIdentities
    trashed_contents: dict[str, bytes]


def capture_trashed_store_folder(
    settings: Settings,
    page: PageRecord,
    files_once_kept: FileIdentities,
    contents_once_kept: dict[str, bytes],
) -> TrashedStoreFolder:
    trash_folders = list_trash_folders(settings)
    trashed_page = trash_folders[0] / "store" / page.document_id / page.id
    return TrashedStoreFolder(
        files_once_kept=files_once_kept,
        contents_once_kept=contents_once_kept,
        trash_folder_names=[folder.name for folder in trash_folders],
        expected_trash_folder_name_end=f"-page-{page.key}",
        trashed_files=identify_files_under(trashed_page),
        trashed_contents=read_files_under(trashed_page),
    )


@dataclass(frozen=True)
class PageSentAgain:
    status: int
    trashed_store_folder: TrashedStoreFolder
    slug: str
    sent_scan_hash: str
    recorded_scan_hash: str | None
    stored_scan_hash: str
    stored_scan: tuple[int, int]
    published_scan: tuple[int, int]
    page_status: str


@pytest.fixture(scope="module")
def page_sent_again(tmp_path_factory: pytest.TempPathFactory) -> PageSentAgain:
    sent_scan = page_image(1)
    with running_api(tmp_path_factory.mktemp("api")) as api:
        settings = api.settings
        document_id = create_document(api.client)
        slug: str = api.client.get(f"/api/documents/{document_id}", headers=AUTH).json()["slug"]
        stored_page = keep_an_earlier_page_in_the_store(settings, document_id, PAGE_ID, EARLIER_SCAN)
        files_once_kept = identify_files_under(stored_page)
        contents_once_kept = read_files_under(stored_page)
        response = upload(api.client, document_id, sent_scan, page_id=PAGE_ID)
        wait_until_processed(api.client, document_id)
        page_status: str = api.client.get(f"/api/pages/{PAGE_ID}", headers=AUTH).json()["status"]
    page = read_page_record(settings, PAGE_ID)
    stored_scan = stored_page / "scan.jpg"
    return PageSentAgain(
        status=response.status_code,
        trashed_store_folder=capture_trashed_store_folder(settings, page, files_once_kept, contents_once_kept),
        slug=slug,
        sent_scan_hash=hash_content(sent_scan),
        recorded_scan_hash=read_recorded_scan_hash(page),
        stored_scan_hash=hash_content(stored_scan.read_bytes()),
        stored_scan=identify(stored_scan),
        published_scan=identify(settings.library_dir / slug / "scans" / f"{page.key}.jpg"),
        page_status=page_status,
    )


@dataclass(frozen=True)
class AdoptedPages:
    trashed_store_folder: TrashedStoreFolder
    scan_hash_of_the_page_whose_stored_scan_differed: str | None
    stored_scan_of_the_page_whose_stored_scan_differed: tuple[int, int]
    published_scan_of_the_page_whose_stored_scan_differed: tuple[int, int]
    copy_once_kept: tuple[int, int]
    stored_scan_of_the_page_whose_stored_scan_was_a_copy: tuple[int, int]
    published_scan_of_the_page_whose_stored_scan_was_a_copy: tuple[int, int]
    published_scan_of_the_page_whose_stored_scan_was_a_copy_before: tuple[int, int]
    scan_hash_of_the_page_whose_stored_scan_was_a_copy: str | None
    warnings: list[str]
    summaries: list[str]


@pytest.fixture(scope="module")
def adopted_pages(tmp_path_factory: pytest.TempPathFactory) -> AdoptedPages:
    directory = tmp_path_factory.mktemp("api")
    with preparing_settings(directory) as settings:
        build_version_2_library(settings, [BOOK])
    document_folder = settings.library_dir / BOOK.slug
    stored_page = keep_an_earlier_page_in_the_store(settings, BOOK.id, PAGE_WHOSE_STORED_SCAN_DIFFERS.id, EARLIER_SCAN)
    files_once_kept = identify_files_under(stored_page)
    contents_once_kept = read_files_under(stored_page)
    published_copy = document_folder / PAGE_WHOSE_STORED_SCAN_IS_A_COPY.scan_path
    stored_page_of_the_copy = keep_an_earlier_page_in_the_store(
        settings, BOOK.id, PAGE_WHOSE_STORED_SCAN_IS_A_COPY.id, published_copy.read_bytes()
    )
    copy_once_kept = identify(stored_page_of_the_copy / "scan.jpg")
    published_copy_before = identify(published_copy)

    with capturing_the_reconciliation_s_log() as records, running_api(directory):
        wait_for(lambda: select_summaries(records))
    page_whose_stored_scan_differed = read_page_record(settings, PAGE_WHOSE_STORED_SCAN_DIFFERS.id)
    return AdoptedPages(
        trashed_store_folder=capture_trashed_store_folder(
            settings, page_whose_stored_scan_differed, files_once_kept, contents_once_kept
        ),
        scan_hash_of_the_page_whose_stored_scan_differed=read_recorded_scan_hash(page_whose_stored_scan_differed),
        stored_scan_of_the_page_whose_stored_scan_differed=identify(stored_page / "scan.jpg"),
        published_scan_of_the_page_whose_stored_scan_differed=identify(
            document_folder / PAGE_WHOSE_STORED_SCAN_DIFFERS.scan_path
        ),
        copy_once_kept=copy_once_kept,
        stored_scan_of_the_page_whose_stored_scan_was_a_copy=identify(stored_page_of_the_copy / "scan.jpg"),
        published_scan_of_the_page_whose_stored_scan_was_a_copy=identify(published_copy),
        published_scan_of_the_page_whose_stored_scan_was_a_copy_before=published_copy_before,
        scan_hash_of_the_page_whose_stored_scan_was_a_copy=read_recorded_scan_hash(
            read_page_record(settings, PAGE_WHOSE_STORED_SCAN_IS_A_COPY.id)
        ),
        warnings=select_messages(records, logging.WARNING),
        summaries=select_summaries(records),
    )


class TestAPageSentAgainUnderAnIdWhoseFolderOfTheStoreHoldsAnotherScan:
    class TestWhenItIsUploaded:
        def test_should_accept_the_page(self, page_sent_again: PageSentAgain) -> None:
            assert (page_sent_again.status, page_sent_again.page_status) == (CREATED_STATUS, "done")

        def test_should_move_the_folder_to_one_trash_folder_named_as_a_deleted_page_s(
            self, page_sent_again: PageSentAgain
        ) -> None:
            trashed = page_sent_again.trashed_store_folder
            assert [
                (name.startswith(f"{page_sent_again.slug}-"), name.endswith(trashed.expected_trash_folder_name_end))
                for name in trashed.trash_folder_names
            ] == [(True, True)]

        def test_should_keep_the_folder_whole_there_each_file_the_same_with_the_same_content(
            self, page_sent_again: PageSentAgain
        ) -> None:
            trashed = page_sent_again.trashed_store_folder
            assert (len(trashed.files_once_kept), trashed.trashed_files, trashed.trashed_contents) == (
                2,
                trashed.files_once_kept,
                trashed.contents_once_kept,
            )

        def test_should_keep_the_scan_that_was_sent_in_the_store_and_record_it(
            self, page_sent_again: PageSentAgain
        ) -> None:
            assert (page_sent_again.stored_scan_hash, page_sent_again.recorded_scan_hash) == (
                page_sent_again.sent_scan_hash,
                page_sent_again.sent_scan_hash,
            )

        def test_should_publish_that_scan_in_the_document_s_folder(self, page_sent_again: PageSentAgain) -> None:
            assert page_sent_again.published_scan == page_sent_again.stored_scan


class TestALibraryWhoseStoreAlreadyHoldsAScanForAPageItAdopts:
    class TestWhenTheApiStartsOnIt:
        def test_should_sum_up_both_pages_as_adopted_and_count_the_reading_folder_that_stays_beside_the_kept_scan(
            self, adopted_pages: AdoptedPages
        ) -> None:
            assert [summary.split(": ", 1)[1] for summary in adopted_pages.summaries] == [EXPECTED_SUMMARY]

        class TestWhenTheStoredScanHoldsAnotherContentThanTheDocumentS:
            def test_should_move_the_folder_of_the_store_whole_to_a_trash_folder_named_as_a_deleted_page_s(
                self, adopted_pages: AdoptedPages
            ) -> None:
                trashed = adopted_pages.trashed_store_folder
                assert (
                    [
                        (name.startswith(f"{BOOK.slug}-"), name.endswith(trashed.expected_trash_folder_name_end))
                        for name in trashed.trash_folder_names
                    ],
                    len(trashed.files_once_kept),
                    trashed.trashed_files,
                    trashed.trashed_contents,
                ) == ([(True, True)], 2, trashed.files_once_kept, trashed.contents_once_kept)

            def test_should_adopt_the_scan_of_the_document_s_folder_as_the_same_file(
                self, adopted_pages: AdoptedPages
            ) -> None:
                assert (
                    adopted_pages.stored_scan_of_the_page_whose_stored_scan_differed,
                    adopted_pages.scan_hash_of_the_page_whose_stored_scan_differed,
                ) == (
                    adopted_pages.published_scan_of_the_page_whose_stored_scan_differed,
                    hash_content(PAGE_WHOSE_STORED_SCAN_DIFFERS.files[PAGE_WHOSE_STORED_SCAN_DIFFERS.scan_path]),
                )

            def test_should_log_the_page_and_where_its_folder_went(self, adopted_pages: AdoptedPages) -> None:
                warnings_about_pages = [warning for warning in adopted_pages.warnings if warning.startswith("page ")]
                assert [
                    warning.startswith(f"page {PAGE_WHOSE_STORED_SCAN_DIFFERS.key} of {BOOK.slug}: the store kept")
                    for warning in warnings_about_pages
                ] == [True]

        class TestWhenTheStoredScanHoldsTheContentOfTheDocumentSAsAnotherFile:
            def test_should_keep_the_file_of_the_store_and_record_it(self, adopted_pages: AdoptedPages) -> None:
                assert (
                    adopted_pages.stored_scan_of_the_page_whose_stored_scan_was_a_copy,
                    adopted_pages.scan_hash_of_the_page_whose_stored_scan_was_a_copy,
                ) == (
                    adopted_pages.copy_once_kept,
                    hash_content(PAGE_WHOSE_STORED_SCAN_IS_A_COPY.files[PAGE_WHOSE_STORED_SCAN_IS_A_COPY.scan_path]),
                )

            def test_should_give_the_name_of_the_document_s_folder_to_that_file_since_both_held_the_same_content(
                self, adopted_pages: AdoptedPages
            ) -> None:
                assert (
                    adopted_pages.published_scan_of_the_page_whose_stored_scan_was_a_copy,
                    adopted_pages.published_scan_of_the_page_whose_stored_scan_was_a_copy_before
                    != adopted_pages.copy_once_kept,
                ) == (adopted_pages.copy_once_kept, True)
