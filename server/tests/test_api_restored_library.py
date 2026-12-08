"""A library whose documents' folders were restored without their hard links, as a backup or sync tool that keeps none
puts them back, when the api starts on it: through the HTTP API, the library on disk, the database and the log, with
the real app, the OCR loop and the fake sandbox on a Unix socket."""

from __future__ import annotations

import hashlib
import logging
import os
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
    read_page_record,
    running_api,
    select_messages,
    select_summaries,
    upload,
    wait_for,
    wait_until_assembled,
    wait_until_processed,
)

READ_ONLY_MODE = 0o444
RESTORED_FILE_MODE = 0o644
EXPECTED_SUMMARY = (
    "1 document(s) reconciled, 0 failed, 0 scan(s) and 0 reading(s) adopted, 0 page(s) without a reading,"
    " 1 file(s) of someone else left alone, 0 folder(s) of the store that no row names"
)


def locate_stored_page(settings: Settings, page: PageRecord) -> Path:
    return settings.library_dir / ".store" / page.document_id / page.id


def identify_recorded_files(settings: Settings, page: PageRecord) -> FileIdentities:
    """The names that a document's folder gives a page whose scan and current reading are published."""
    if page.reading_id is None:
        raise LookupError(f"the page {page.id} has no reading")
    stored_page = locate_stored_page(settings, page)
    return {
        f"scans/{page.key}.{page.scan_ext}": identify(stored_page / f"scan.{page.scan_ext}"),
        **identify_files_under(stored_page / "readings" / page.reading_id),
    }


def identify_names_of_the_page(document_folder: Path, key: str) -> FileIdentities:
    return {
        path: identity
        for path, identity in identify_files_under(document_folder).items()
        if Path(path).name.startswith(key)
    }


def restore_without_hard_links(name: Path) -> None:
    """The name as a tool that keeps no hard link restores it: a file of its own, of the same content."""
    content = name.read_bytes()
    name.unlink()
    name.write_bytes(content)
    name.chmod(RESTORED_FILE_MODE)


def change_in_place_at_the_same_size(stored_file: Path) -> None:
    content = stored_file.read_bytes()
    stored_file.chmod(RESTORED_FILE_MODE)
    stored_file.write_bytes(content[:-1] + bytes([content[-1] ^ 0xFF]))
    stored_file.chmod(READ_ONLY_MODE)


@dataclass(frozen=True)
class RestoredLibrary:
    names_of_the_restored_page_once_restored: FileIdentities
    names_of_the_restored_page: FileIdentities
    recorded_files_of_the_restored_page: FileIdentities
    markdown_of_the_restored_page_once_read: str
    markdown_of_the_restored_page: str
    path_of_the_last_good_scan: str
    recorded_hash_of_the_last_good_scan: str
    hash_of_the_changed_stored_scan: str
    last_good_scan_once_restored: tuple[tuple[int, int], str]
    last_good_scan: tuple[tuple[int, int], str]
    summaries: list[str]
    lines_about_files_left_alone: list[str]
    trashed_names: list[str]
    reading_count_of_the_restored_page_once_read_again: int
    trashed_names_once_read_again: list[str]


def hash_file(name: Path) -> str:
    return hashlib.sha256(name.read_bytes()).hexdigest()


def read_recorded_scan_hash(page: PageRecord) -> str:
    if page.scan_record is None:
        raise LookupError(f"the page {page.id} has no record of its scan")
    return page.scan_record.sha256


@pytest.fixture(scope="module")
def restored_library(tmp_path_factory: pytest.TempPathFactory) -> RestoredLibrary:
    directory = tmp_path_factory.mktemp("api")
    with running_api(directory) as api:
        settings = api.settings
        document_id = create_document(api.client)
        slug: str = api.client.get(f"/api/documents/{document_id}", headers=AUTH).json()["slug"]
        page_ids = [upload(api.client, document_id, page_image(number)).json()["id"] for number in (1, 2)]
        wait_until_processed(api.client, document_id)
        markdown_once_read: str = api.client.get(f"/api/pages/{page_ids[0]}", headers=AUTH).json()["markdown"]
    restored_page, page_whose_stored_scan_changed = (read_page_record(settings, page_id) for page_id in page_ids)
    document_folder = settings.library_dir / slug
    trash = settings.library_dir / ".trash"

    for path in identify_names_of_the_page(document_folder, restored_page.key):
        restore_without_hard_links(document_folder / path)
    names_once_restored = identify_names_of_the_page(document_folder, restored_page.key)
    last_good_scan = document_folder / "scans" / f"{page_whose_stored_scan_changed.key}.jpg"
    restore_without_hard_links(last_good_scan)
    stored_scan = locate_stored_page(settings, page_whose_stored_scan_changed) / "scan.jpg"
    change_in_place_at_the_same_size(stored_scan)
    last_good_scan_once_restored = (identify(last_good_scan), hash_file(last_good_scan))

    with capturing_the_reconciliation_s_log() as records, running_api(directory) as api:
        wait_for(lambda: select_summaries(records))
        wait_until_assembled(api.client, document_id)
        names = identify_names_of_the_page(document_folder, restored_page.key)
        markdown: str = api.client.get(f"/api/pages/{page_ids[0]}", headers=AUTH).json()["markdown"]
        trashed_names = sorted(path.name for path in trash.iterdir())
        api.client.post(f"/api/pages/{restored_page.id}/reprocess", headers=AUTH).raise_for_status()
        wait_until_processed(api.client, document_id)
        reading_folders = list((locate_stored_page(settings, restored_page) / "readings").iterdir())
        return RestoredLibrary(
            names_of_the_restored_page_once_restored=names_once_restored,
            names_of_the_restored_page=names,
            recorded_files_of_the_restored_page=identify_recorded_files(settings, restored_page),
            markdown_of_the_restored_page_once_read=markdown_once_read,
            markdown_of_the_restored_page=markdown,
            path_of_the_last_good_scan=last_good_scan.relative_to(document_folder).as_posix(),
            recorded_hash_of_the_last_good_scan=read_recorded_scan_hash(page_whose_stored_scan_changed),
            hash_of_the_changed_stored_scan=hash_file(stored_scan),
            last_good_scan_once_restored=last_good_scan_once_restored,
            last_good_scan=(identify(last_good_scan), hash_file(last_good_scan)),
            summaries=select_summaries(records),
            lines_about_files_left_alone=[
                message for message in select_messages(records, logging.INFO) if "file of someone else" in message
            ],
            trashed_names=trashed_names,
            reading_count_of_the_restored_page_once_read_again=len(reading_folders),
            trashed_names_once_read_again=sorted(os.listdir(trash)),
        )


class TestALibraryRestoredWithoutItsHardLinks:
    class TestWhenTheApiStartsOnIt:
        def test_should_give_each_name_of_a_page_back_to_the_stored_file_whose_content_the_restored_copy_holds(
            self, restored_library: RestoredLibrary
        ) -> None:
            assert (
                len(restored_library.names_of_the_restored_page),
                restored_library.names_of_the_restored_page,
            ) == (4, restored_library.recorded_files_of_the_restored_page)

        def test_should_have_found_a_file_of_its_own_at_each_of_those_names(
            self, restored_library: RestoredLibrary
        ) -> None:
            recorded_files = restored_library.recorded_files_of_the_restored_page
            names_that_were_already_the_stored_file = [
                path
                for path, file in restored_library.names_of_the_restored_page_once_restored.items()
                if file == recorded_files[path]
            ]
            assert (len(recorded_files), names_that_were_already_the_stored_file) == (4, [])

        def test_should_serve_the_same_text_of_the_page(self, restored_library: RestoredLibrary) -> None:
            assert (
                len(restored_library.markdown_of_the_restored_page_once_read) > 0,
                restored_library.markdown_of_the_restored_page,
            ) == (True, restored_library.markdown_of_the_restored_page_once_read)

        def test_should_send_nothing_to_the_trash_since_the_store_keeps_the_content_of_each_copy(
            self, restored_library: RestoredLibrary
        ) -> None:
            assert restored_library.trashed_names == []

        class TestWhenAStoredScanNoLongerHoldsTheContentRecordedForItAtTheSameSize:
            def test_should_leave_the_copy_of_the_recorded_content_as_it_is_since_it_may_be_the_last_good_one(
                self, restored_library: RestoredLibrary
            ) -> None:
                assert restored_library.last_good_scan == restored_library.last_good_scan_once_restored

            def test_should_have_compared_a_copy_that_holds_the_recorded_content_with_a_stored_scan_that_does_not(
                self, restored_library: RestoredLibrary
            ) -> None:
                recorded_hash = restored_library.recorded_hash_of_the_last_good_scan
                assert (
                    restored_library.last_good_scan_once_restored[1],
                    restored_library.hash_of_the_changed_stored_scan != recorded_hash,
                ) == (recorded_hash, True)

            def test_should_log_the_copy_that_it_leaves(self, restored_library: RestoredLibrary) -> None:
                assert [
                    restored_library.path_of_the_last_good_scan in line
                    for line in restored_library.lines_about_files_left_alone
                ] == [True]

            def test_should_count_it_in_the_line_that_sums_the_reconciliation_up(
                self, restored_library: RestoredLibrary
            ) -> None:
                assert [summary.split(": ", 1)[1] for summary in restored_library.summaries] == [EXPECTED_SUMMARY]

        class TestWhenAPageWhoseNamesWereLinkedAgainIsThenReadAgain:
            def test_should_keep_both_readings_in_the_store(self, restored_library: RestoredLibrary) -> None:
                assert restored_library.reading_count_of_the_restored_page_once_read_again == 2

            def test_should_send_nothing_to_the_trash_since_each_name_it_replaces_is_a_file_of_the_store(
                self, restored_library: RestoredLibrary
            ) -> None:
                assert restored_library.trashed_names_once_read_again == []
