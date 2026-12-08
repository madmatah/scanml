"""A book's document.md, which the api assembles from the text that its store keeps of each page, the names that a
change of a book puts back in its folder for its pages, and a library that the api wrote before the store
(version_2_library.py) once a book of it changes: through the HTTP API and the library on disk, with the real app,
the OCR loop and the fake sandbox on a Unix socket. Each document.md is read through the API right after a change of
its book, which assembles the book before it answers."""

from __future__ import annotations

import errno
import logging
import os
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path, PurePath

import pytest
from fastapi.testclient import TestClient

from scanmylib.config import Settings
from support import (
    AUTH,
    FileIdentities,
    capturing_the_publisher_s_log,
    capturing_the_reconciliation_s_log,
    create_document,
    identify,
    identify_files_under,
    page_image,
    preparing_settings,
    running_api,
    select_messages,
    select_summaries,
    upload,
    wait_for,
    wait_until_processed,
)
from version_2_library import Version2Document, build_version_2_library, make_read_page

WRITABLE_MODE = 0o644
READ_ONLY_MODE = 0o444
TEXT_OF_SOMEONE_ELSE = "A note that someone keeps where the page's text was.\n"
SOMEONE_S_NOTES = b"notes that someone keeps beside the page"
SCAN_EXTENSION = "jpg"
SCAN_OF_ANOTHER_SIZE = b"a scan of another size"
REFUSED_KEY = "a key of an older library"
TEXT_UNDER_THE_REFUSED_KEY = "The text that an older library kept of the page under its key."
LINK_REFUSAL = "[Errno 1] Operation not permitted"
#: Four of the page whose every name was deleted, three of the page left on another reading, three of the reading
#: of the page whose stored scan changed, three of the reading of the page whose stored scan is missing, one of the
#: scan of the page whose reading lost a file, and three of the reading of the page without a scan record.
NAMES_PUT_BACK_COUNT = 17
SCANS_FOLDER_REFUSAL = "[Errno 20] Not a directory"
ADOPTED_BOOK = Version2Document(
    id="0a000000-0000-4000-8000-000000000000",
    slug="example-book",
    title="Example Book",
    author="Jane Doe",
    pages=(
        make_read_page("1a000000-0000-4000-8000-000000000000", 1),
        make_read_page("1b000000-0000-4000-8000-000000000000", 2),
    ),
)
BOOK_WHOSE_PAGES_FOLDER_IS_A_LINK = Version2Document(
    id="0b000000-0000-4000-8000-000000000000",
    slug="sample-atlas",
    title="Sample Atlas",
    author="John Roe",
    pages=(make_read_page("1c000000-0000-4000-8000-000000000000", 7),),
)


def change_the_book(client: TestClient, document_id: str) -> None:
    """A change that reads no page again."""
    client.patch(f"/api/documents/{document_id}", json={"notes": "Lent to a friend."}, headers=AUTH).raise_for_status()


def read_assembled_markdown(client: TestClient, document_id: str) -> str:
    return client.get(f"/api/documents/{document_id}/markdown", headers=AUTH).text


def read_key(client: TestClient, page_id: str) -> str:
    key: str = client.get(f"/api/pages/{page_id}", headers=AUTH).json()["key"]
    return key


def locate_stored_markdown(settings: Settings, document_id: str, page_id: str, key: str) -> Path:
    (reading_folder,) = (settings.library_dir / ".store" / document_id / page_id / "readings").iterdir()
    return reading_folder / "pages" / f"{key}.md"


def empty_in_place(stored_file: Path) -> None:
    stored_file.chmod(WRITABLE_MODE)
    stored_file.write_bytes(b"")
    stored_file.chmod(READ_ONLY_MODE)


def read_text_of_the_page(assembled_markdown: str, key: str) -> str:
    _, _, markdown_from_the_key_on = assembled_markdown.partition(f"scan {key}")
    _, _, markdown_after_the_marker = markdown_from_the_key_on.partition("-->")
    return markdown_after_the_marker.partition("<!--")[0].strip()


def select_warnings_of_a_missing_reading(records: list[logging.LogRecord]) -> list[str]:
    return [
        message
        for message in select_messages(records, logging.WARNING)
        if "the store lacks the Markdown of its reading" in message
    ]


@dataclass(frozen=True)
class ChangedBook:
    slug: str
    assembled_markdown: str
    key_of_the_blank_page: str
    name_that_someone_took: str
    key_of_the_page_whose_reading_is_missing: str
    missing_reading_id: str
    warnings_of_a_missing_reading: list[str]


@pytest.fixture(scope="module")
def changed_book(tmp_path_factory: pytest.TempPathFactory) -> ChangedBook:
    with capturing_the_publisher_s_log() as records, running_api(tmp_path_factory.mktemp("api")) as api:
        client = api.client
        document_id = create_document(client, "Example Book")
        slug: str = client.get(f"/api/documents/{document_id}", headers=AUTH).json()["slug"]
        page_with_a_deleted_name, page_with_a_name_that_someone_took, blank_page, page_whose_reading_is_missing = (
            upload(client, document_id, page_image(number)).json()["id"] for number in (1, 2, 3, 4)
        )
        wait_until_processed(client, document_id)
        read_assembled_markdown(client, document_id)
        pages_folder = api.settings.library_dir / slug / "pages"
        (pages_folder / f"{read_key(client, page_with_a_deleted_name)}.md").unlink()
        name_that_someone_took = pages_folder / f"{read_key(client, page_with_a_name_that_someone_took)}.md"
        name_that_someone_took.unlink()
        name_that_someone_took.write_text(TEXT_OF_SOMEONE_ELSE, encoding="utf-8")
        key_of_the_blank_page = read_key(client, blank_page)
        empty_in_place(locate_stored_markdown(api.settings, document_id, blank_page, key_of_the_blank_page))
        key_of_the_page_whose_reading_is_missing = read_key(client, page_whose_reading_is_missing)
        markdown_that_the_store_loses = locate_stored_markdown(
            api.settings, document_id, page_whose_reading_is_missing, key_of_the_page_whose_reading_is_missing
        )
        markdown_that_the_store_loses.unlink()
        change_the_book(client, document_id)
        return ChangedBook(
            slug=slug,
            assembled_markdown=read_assembled_markdown(client, document_id),
            key_of_the_blank_page=key_of_the_blank_page,
            name_that_someone_took=name_that_someone_took.read_text(encoding="utf-8"),
            key_of_the_page_whose_reading_is_missing=key_of_the_page_whose_reading_is_missing,
            missing_reading_id=markdown_that_the_store_loses.parent.parent.name,
            warnings_of_a_missing_reading=select_warnings_of_a_missing_reading(records),
        )


@dataclass(frozen=True)
class ChangedVersion2Library:
    files_of_the_adopted_book_as_the_previous_api_wrote_them: FileIdentities
    files_of_the_adopted_book: FileIdentities
    contents_of_the_adopted_book: dict[str, bytes]
    assembled_markdown_of_the_adopted_book: str
    assembled_markdown_of_the_book_whose_pages_folder_is_a_link: str
    trashed_names: list[str]
    warnings_of_a_missing_reading: list[str]


def identify_per_page_files(settings: Settings, document: Version2Document) -> FileIdentities:
    paths = {path for page in document.pages for path in page.files}
    return {
        path: identity
        for path, identity in identify_files_under(settings.library_dir / document.slug).items()
        if path in paths
    }


def move_the_pages_folder_behind_a_link(settings: Settings, document: Version2Document, kept_elsewhere: Path) -> None:
    pages_folder = settings.library_dir / document.slug / "pages"
    pages_folder.rename(kept_elsewhere)
    pages_folder.symlink_to(kept_elsewhere)


@pytest.fixture(scope="module")
def changed_version_2_library(tmp_path_factory: pytest.TempPathFactory) -> ChangedVersion2Library:
    directory = tmp_path_factory.mktemp("api")
    with preparing_settings(directory) as settings:
        build_version_2_library(settings, [ADOPTED_BOOK, BOOK_WHOSE_PAGES_FOLDER_IS_A_LINK])
    move_the_pages_folder_behind_a_link(settings, BOOK_WHOSE_PAGES_FOLDER_IS_A_LINK, directory / "pages-kept-elsewhere")
    files_as_the_previous_api_wrote_them = identify_per_page_files(settings, ADOPTED_BOOK)
    with (
        capturing_the_publisher_s_log() as publisher_records,
        capturing_the_reconciliation_s_log() as records,
        running_api(directory) as api,
    ):
        wait_for(lambda: select_summaries(records))
        assembled_markdown = {}
        for document in (ADOPTED_BOOK, BOOK_WHOSE_PAGES_FOLDER_IS_A_LINK):
            change_the_book(api.client, document.id)
            assembled_markdown[document.id] = read_assembled_markdown(api.client, document.id)
    adopted_folder = settings.library_dir / ADOPTED_BOOK.slug
    return ChangedVersion2Library(
        files_of_the_adopted_book_as_the_previous_api_wrote_them=files_as_the_previous_api_wrote_them,
        files_of_the_adopted_book=identify_per_page_files(settings, ADOPTED_BOOK),
        contents_of_the_adopted_book={
            path: (adopted_folder / path).read_bytes() for page in ADOPTED_BOOK.pages for path in page.files
        },
        assembled_markdown_of_the_adopted_book=assembled_markdown[ADOPTED_BOOK.id],
        assembled_markdown_of_the_book_whose_pages_folder_is_a_link=assembled_markdown[
            BOOK_WHOSE_PAGES_FOLDER_IS_A_LINK.id
        ],
        trashed_names=sorted(path.name for path in (settings.library_dir / ".trash").iterdir()),
        warnings_of_a_missing_reading=select_warnings_of_a_missing_reading(publisher_records),
    )


def locate_stored_page(settings: Settings, document_id: str, page_id: str) -> Path:
    return settings.library_dir / ".store" / document_id / page_id


def list_stored_readings(settings: Settings, document_id: str, page_id: str) -> list[Path]:
    return list((locate_stored_page(settings, document_id, page_id) / "readings").iterdir())


def locate_only_reading(settings: Settings, document_id: str, page_id: str) -> Path:
    (reading_folder,) = list_stored_readings(settings, document_id, page_id)
    return reading_folder


def identify_names_of_the_page(book_folder: Path, key: str) -> FileIdentities:
    return {
        path: identity
        for path, identity in identify_files_under(book_folder).items()
        if PurePath(path).name.startswith(key)
    }


def remove_the_names_of_the_page(book_folder: Path, key: str) -> None:
    for path in identify_names_of_the_page(book_folder, key):
        (book_folder / path).unlink()


def leave_the_names_on_the_reading(book_folder: Path, reading_folder: Path) -> None:
    for path in identify_files_under(reading_folder):
        (book_folder / path).unlink()
        os.link(reading_folder / path, book_folder / path)


def identify_stored_scan(stored_page: Path, key: str) -> FileIdentities:
    return {f"scans/{key}.{SCAN_EXTENSION}": identify(stored_page / f"scan.{SCAN_EXTENSION}")}


def measure_stored_scan_bytes(stored_page: Path) -> int:
    return (stored_page / f"scan.{SCAN_EXTENSION}").stat().st_size


def keep_a_scan_of_another_size(stored_page: Path) -> None:
    stored_scan = stored_page / f"scan.{SCAN_EXTENSION}"
    stored_scan.unlink()
    stored_scan.write_bytes(SCAN_OF_ANOTHER_SIZE)


def give_the_page_a_refused_key(settings: Settings, book_folder: Path, page_id: str) -> None:
    with closing(sqlite3.connect(settings.db_path)) as connection, connection:
        connection.execute("UPDATE pages SET key = ? WHERE id = ?", (REFUSED_KEY, page_id))
    (book_folder / "pages" / f"{REFUSED_KEY}.md").write_text(TEXT_UNDER_THE_REFUSED_KEY, encoding="utf-8")


def forget_the_scan_record_of_the_page(settings: Settings, page_id: str) -> None:
    with closing(sqlite3.connect(settings.db_path)) as connection, connection:
        connection.execute("UPDATE pages SET scan_sha256 = NULL, scan_size_bytes = NULL WHERE id = ?", (page_id,))


def refuse_the_links_into(folder: Path, link: Callable[..., None]) -> Callable[..., None]:
    def link_all_but_into_the_folder(source: str | Path, destination: str | Path, **options: object) -> None:
        if Path(destination).is_relative_to(folder):
            raise OSError(errno.EPERM, os.strerror(errno.EPERM))
        link(source, destination, **options)

    return link_all_but_into_the_folder


def put_files_of_someone_else(library_root: Path, book_folder: Path, key: str) -> list[Path]:
    raw_result_that_the_reading_has = book_folder / "ocr" / f"{key}.json"
    raw_result_that_the_reading_has.unlink()
    raw_result_that_the_reading_has.write_bytes(SOMEONE_S_NOTES)
    illustration_that_the_reading_lacks = book_folder / "images" / f"{key}_7.jpg"
    illustration_that_the_reading_lacks.write_bytes(SOMEONE_S_NOTES)
    copy_of_the_stored_markdown = book_folder / "pages" / f"{key}.md"
    stored_content = copy_of_the_stored_markdown.read_bytes()
    copy_of_the_stored_markdown.unlink()
    copy_of_the_stored_markdown.write_bytes(stored_content)
    file_in_the_book = book_folder / "notes.txt"
    file_in_the_book.write_bytes(SOMEONE_S_NOTES)
    folder_in_the_book = book_folder / "drafts"
    folder_in_the_book.mkdir()
    (folder_in_the_book / "draft.txt").write_bytes(SOMEONE_S_NOTES)
    link_in_the_book = book_folder / "latest-draft.txt"
    link_in_the_book.symlink_to(folder_in_the_book / "draft.txt")
    file_at_the_root = library_root / "notes.txt"
    file_at_the_root.write_bytes(SOMEONE_S_NOTES)
    folder_at_the_root = library_root / "drafts"
    folder_at_the_root.mkdir()
    (folder_at_the_root / "draft.txt").write_bytes(SOMEONE_S_NOTES)
    hidden_name_at_the_root = library_root / ".notes"
    hidden_name_at_the_root.write_bytes(SOMEONE_S_NOTES)
    return [
        raw_result_that_the_reading_has,
        illustration_that_the_reading_lacks,
        copy_of_the_stored_markdown,
        file_in_the_book,
        folder_in_the_book,
        link_in_the_book,
        file_at_the_root,
        folder_at_the_root,
        hidden_name_at_the_root,
    ]


def capture_name(name: Path) -> object:
    if not os.path.lexists(name):
        return None
    if name.is_symlink():
        return os.readlink(name)
    if name.is_dir():
        return {path: (identity, (name / path).read_bytes()) for path, identity in identify_files_under(name).items()}
    return identify(name), name.read_bytes()


def list_unresolved_illustrations(assembled_markdown: str, book_folder: Path, key: str) -> list[str]:
    return [
        reference
        for reference in list_illustrations(assembled_markdown, key)
        if not (book_folder / reference).is_file()
    ]


def list_illustrations(assembled_markdown: str, key: str) -> list[str]:
    return re.findall(rf"(?<=[(\"])images/{re.escape(key)}_[0-9]+\.jpg", assembled_markdown)


def select_warnings_of_the_page(records: list[logging.LogRecord], key: str) -> list[str]:
    return [message for message in select_messages(records, logging.WARNING) if message.startswith(f"page {key} of ")]


@dataclass(frozen=True)
class PageNames:
    names: FileIdentities
    stored_files: FileIdentities


@dataclass(frozen=True)
class GuardedPage:
    key: str
    names: FileIdentities
    stored_files_as_recorded: FileIdentities
    warnings: list[str]


@dataclass(frozen=True)
class BooksWhosePagesLostNames:
    slug: str
    assembled_markdown: str
    page_whose_names_were_deleted: PageNames
    illustrations_of_the_page_whose_names_were_deleted: list[str]
    unresolved_illustrations_of_the_page_whose_names_were_deleted: list[str]
    page_left_on_another_reading: PageNames
    page_whose_stored_scan_changed: GuardedPage
    recorded_scan_size_bytes: int
    page_whose_stored_scan_is_missing: GuardedPage
    recorded_size_bytes_of_the_missing_scan: int
    page_whose_reading_lost_a_file: GuardedPage
    reading_that_lost_a_file: str
    warnings_of_the_page_with_a_refused_key: list[str]
    page_without_a_scan_record: GuardedPage
    slug_of_the_book_whose_scans_folder_is_a_file: str
    page_of_the_book_whose_scans_folder_is_a_file: GuardedPage
    files_of_someone_else: list[object]
    files_of_someone_else_once_changed: list[object]
    trashed_names: list[str]
    lines_of_the_names_put_back: list[str]
    slug_of_the_book_that_takes_no_link: str
    key_of_the_page_of_the_book_that_takes_no_link: str
    names_of_the_page_of_the_book_that_takes_no_link: FileIdentities
    assembled_markdown_of_the_book_that_takes_no_link: str
    warnings_of_the_page_of_the_book_that_takes_no_link: list[str]


@pytest.fixture(scope="module")
def books_whose_pages_lost_names(tmp_path_factory: pytest.TempPathFactory) -> BooksWhosePagesLostNames:
    with (
        pytest.MonkeyPatch.context() as patch,
        capturing_the_publisher_s_log() as records,
        running_api(tmp_path_factory.mktemp("api")) as api,
    ):
        client = api.client
        settings = api.settings
        document_id = create_document(client, "Example Book")
        slug: str = client.get(f"/api/documents/{document_id}", headers=AUTH).json()["slug"]
        (
            page_whose_names_were_deleted,
            page_left_on_another_reading,
            page_whose_stored_scan_changed,
            page_whose_reading_lost_a_file,
            page_with_a_refused_key,
            page_beside_files_of_someone_else,
            page_without_a_scan_record,
            page_whose_stored_scan_is_missing,
        ) = (upload(client, document_id, page_image(number)).json()["id"] for number in (1, 2, 3, 4, 5, 6, 8, 10))
        book_that_takes_no_link = create_document(client, "Sample Atlas")
        slug_of_the_book_that_takes_no_link: str = client.get(
            f"/api/documents/{book_that_takes_no_link}", headers=AUTH
        ).json()["slug"]
        page_of_the_book_that_takes_no_link = upload(client, book_that_takes_no_link, page_image(7)).json()["id"]
        book_whose_scans_folder_is_a_file = create_document(client, "Sample Herbal")
        slug_of_the_book_whose_scans_folder_is_a_file: str = client.get(
            f"/api/documents/{book_whose_scans_folder_is_a_file}", headers=AUTH
        ).json()["slug"]
        page_of_the_book_whose_scans_folder_is_a_file = upload(
            client, book_whose_scans_folder_is_a_file, page_image(9)
        ).json()["id"]
        wait_until_processed(client, document_id)
        wait_until_processed(client, book_that_takes_no_link)
        wait_until_processed(client, book_whose_scans_folder_is_a_file)
        earlier_reading = locate_only_reading(settings, document_id, page_left_on_another_reading)
        client.post(f"/api/pages/{page_left_on_another_reading}/reprocess", headers=AUTH).raise_for_status()
        wait_until_processed(client, document_id)
        read_assembled_markdown(client, document_id)
        read_assembled_markdown(client, book_that_takes_no_link)
        read_assembled_markdown(client, book_whose_scans_folder_is_a_file)
        book_folder = settings.library_dir / slug
        folder_that_takes_no_link = settings.library_dir / slug_of_the_book_that_takes_no_link
        folder_whose_scans_folder_is_a_file = settings.library_dir / slug_of_the_book_whose_scans_folder_is_a_file

        key_of_the_page_whose_names_were_deleted = read_key(client, page_whose_names_were_deleted)
        remove_the_names_of_the_page(book_folder, key_of_the_page_whose_names_were_deleted)

        key_of_the_page_left_on_another_reading = read_key(client, page_left_on_another_reading)
        (current_reading,) = (
            folder
            for folder in list_stored_readings(settings, document_id, page_left_on_another_reading)
            if folder != earlier_reading
        )
        leave_the_names_on_the_reading(book_folder, earlier_reading)

        key_of_the_page_whose_stored_scan_changed = read_key(client, page_whose_stored_scan_changed)
        remove_the_names_of_the_page(book_folder, key_of_the_page_whose_stored_scan_changed)
        stored_page_whose_scan_changed = locate_stored_page(settings, document_id, page_whose_stored_scan_changed)
        recorded_scan_size_bytes = measure_stored_scan_bytes(stored_page_whose_scan_changed)
        keep_a_scan_of_another_size(stored_page_whose_scan_changed)

        key_of_the_page_whose_reading_lost_a_file = read_key(client, page_whose_reading_lost_a_file)
        remove_the_names_of_the_page(book_folder, key_of_the_page_whose_reading_lost_a_file)
        reading_that_lost_a_file = locate_only_reading(settings, document_id, page_whose_reading_lost_a_file)
        (reading_that_lost_a_file / "ocr" / f"{key_of_the_page_whose_reading_lost_a_file}.json").unlink()

        key_of_the_page_whose_stored_scan_is_missing = read_key(client, page_whose_stored_scan_is_missing)
        remove_the_names_of_the_page(book_folder, key_of_the_page_whose_stored_scan_is_missing)
        stored_page_whose_scan_is_missing = locate_stored_page(settings, document_id, page_whose_stored_scan_is_missing)
        recorded_size_bytes_of_the_missing_scan = measure_stored_scan_bytes(stored_page_whose_scan_is_missing)
        (stored_page_whose_scan_is_missing / f"scan.{SCAN_EXTENSION}").unlink()

        give_the_page_a_refused_key(settings, book_folder, page_with_a_refused_key)

        key_of_the_page_without_a_scan_record = read_key(client, page_without_a_scan_record)
        remove_the_names_of_the_page(book_folder, key_of_the_page_without_a_scan_record)
        forget_the_scan_record_of_the_page(settings, page_without_a_scan_record)

        key_of_the_page_of_the_book_whose_scans_folder_is_a_file = read_key(
            client, page_of_the_book_whose_scans_folder_is_a_file
        )
        remove_the_names_of_the_page(
            folder_whose_scans_folder_is_a_file, key_of_the_page_of_the_book_whose_scans_folder_is_a_file
        )
        (folder_whose_scans_folder_is_a_file / "scans").rmdir()
        (folder_whose_scans_folder_is_a_file / "scans").write_bytes(SOMEONE_S_NOTES)

        names_of_someone_else = put_files_of_someone_else(
            settings.library_dir, book_folder, read_key(client, page_beside_files_of_someone_else)
        )
        files_of_someone_else = [capture_name(name) for name in names_of_someone_else]

        key_of_the_page_of_the_book_that_takes_no_link = read_key(client, page_of_the_book_that_takes_no_link)
        remove_the_names_of_the_page(folder_that_takes_no_link, key_of_the_page_of_the_book_that_takes_no_link)
        (folder_that_takes_no_link / "document.md").unlink()
        patch.setattr(os, "link", refuse_the_links_into(folder_that_takes_no_link, os.link))

        change_the_book(client, document_id)
        assembled_markdown = read_assembled_markdown(client, document_id)
        change_the_book(client, book_that_takes_no_link)
        assembled_markdown_of_the_book_that_takes_no_link = read_assembled_markdown(client, book_that_takes_no_link)
        change_the_book(client, book_whose_scans_folder_is_a_file)
        read_assembled_markdown(client, book_whose_scans_folder_is_a_file)

        def capture_guarded_page(key: str, stored_files_as_recorded: FileIdentities) -> GuardedPage:
            return GuardedPage(
                key=key,
                names=identify_names_of_the_page(book_folder, key),
                stored_files_as_recorded=stored_files_as_recorded,
                warnings=select_warnings_of_the_page(records, key),
            )

        return BooksWhosePagesLostNames(
            slug=slug,
            assembled_markdown=assembled_markdown,
            page_whose_names_were_deleted=PageNames(
                names=identify_names_of_the_page(book_folder, key_of_the_page_whose_names_were_deleted),
                stored_files={
                    **identify_stored_scan(
                        locate_stored_page(settings, document_id, page_whose_names_were_deleted),
                        key_of_the_page_whose_names_were_deleted,
                    ),
                    **identify_files_under(locate_only_reading(settings, document_id, page_whose_names_were_deleted)),
                },
            ),
            illustrations_of_the_page_whose_names_were_deleted=list_illustrations(
                assembled_markdown, key_of_the_page_whose_names_were_deleted
            ),
            unresolved_illustrations_of_the_page_whose_names_were_deleted=list_unresolved_illustrations(
                assembled_markdown, book_folder, key_of_the_page_whose_names_were_deleted
            ),
            page_left_on_another_reading=PageNames(
                names=identify_names_of_the_page(book_folder, key_of_the_page_left_on_another_reading),
                stored_files={
                    **identify_stored_scan(
                        locate_stored_page(settings, document_id, page_left_on_another_reading),
                        key_of_the_page_left_on_another_reading,
                    ),
                    **identify_files_under(current_reading),
                },
            ),
            page_whose_stored_scan_changed=capture_guarded_page(
                key_of_the_page_whose_stored_scan_changed,
                identify_files_under(locate_only_reading(settings, document_id, page_whose_stored_scan_changed)),
            ),
            recorded_scan_size_bytes=recorded_scan_size_bytes,
            page_whose_stored_scan_is_missing=capture_guarded_page(
                key_of_the_page_whose_stored_scan_is_missing,
                identify_files_under(locate_only_reading(settings, document_id, page_whose_stored_scan_is_missing)),
            ),
            recorded_size_bytes_of_the_missing_scan=recorded_size_bytes_of_the_missing_scan,
            page_whose_reading_lost_a_file=capture_guarded_page(
                key_of_the_page_whose_reading_lost_a_file,
                identify_stored_scan(
                    locate_stored_page(settings, document_id, page_whose_reading_lost_a_file),
                    key_of_the_page_whose_reading_lost_a_file,
                ),
            ),
            reading_that_lost_a_file=reading_that_lost_a_file.name,
            warnings_of_the_page_with_a_refused_key=select_warnings_of_the_page(records, REFUSED_KEY),
            page_without_a_scan_record=capture_guarded_page(
                key_of_the_page_without_a_scan_record,
                identify_files_under(locate_only_reading(settings, document_id, page_without_a_scan_record)),
            ),
            slug_of_the_book_whose_scans_folder_is_a_file=slug_of_the_book_whose_scans_folder_is_a_file,
            page_of_the_book_whose_scans_folder_is_a_file=GuardedPage(
                key=key_of_the_page_of_the_book_whose_scans_folder_is_a_file,
                names=identify_names_of_the_page(
                    folder_whose_scans_folder_is_a_file, key_of_the_page_of_the_book_whose_scans_folder_is_a_file
                ),
                stored_files_as_recorded=identify_files_under(
                    locate_only_reading(
                        settings, book_whose_scans_folder_is_a_file, page_of_the_book_whose_scans_folder_is_a_file
                    )
                ),
                warnings=select_warnings_of_the_page(records, key_of_the_page_of_the_book_whose_scans_folder_is_a_file),
            ),
            files_of_someone_else=files_of_someone_else,
            files_of_someone_else_once_changed=[capture_name(name) for name in names_of_someone_else],
            trashed_names=sorted(path.name for path in (settings.library_dir / ".trash").iterdir()),
            lines_of_the_names_put_back=[
                message
                for message in select_messages(records, logging.INFO)
                if message.startswith(f"document {slug}:") and "put back" in message
            ],
            slug_of_the_book_that_takes_no_link=slug_of_the_book_that_takes_no_link,
            key_of_the_page_of_the_book_that_takes_no_link=key_of_the_page_of_the_book_that_takes_no_link,
            names_of_the_page_of_the_book_that_takes_no_link=identify_names_of_the_page(
                folder_that_takes_no_link, key_of_the_page_of_the_book_that_takes_no_link
            ),
            assembled_markdown_of_the_book_that_takes_no_link=assembled_markdown_of_the_book_that_takes_no_link,
            warnings_of_the_page_of_the_book_that_takes_no_link=select_warnings_of_the_page(
                records, key_of_the_page_of_the_book_that_takes_no_link
            ),
        )


class TestABookAssembledFromTheStore:
    class TestWhenTheBookChangesAfterTheMarkdownOfAPageWasDeletedFromItsFolder:
        def test_should_publish_the_text_of_that_page_all_the_same_since_it_comes_from_the_store(
            self, changed_book: ChangedBook
        ) -> None:
            assert "## Chapter 1\n" in changed_book.assembled_markdown

    class TestWhenTheBookChangesAfterSomeoneReplacedTheMarkdownOfAPageInItsFolder:
        def test_should_publish_the_text_that_the_store_keeps_and_not_the_text_of_that_file(
            self, changed_book: ChangedBook
        ) -> None:
            assert (
                "## Chapter 2\n" in changed_book.assembled_markdown,
                TEXT_OF_SOMEONE_ELSE.strip() in changed_book.assembled_markdown,
            ) == (True, False)

        def test_should_leave_that_file_where_it_is(self, changed_book: ChangedBook) -> None:
            assert changed_book.name_that_someone_took == TEXT_OF_SOMEONE_ELSE

    class TestWhenTheStoreKeepsAnEmptyMarkdownForAPage:
        def test_should_publish_the_page_as_a_blank_page_with_its_marker_alone(self, changed_book: ChangedBook) -> None:
            marker = f"<!-- page 3 · scan {changed_book.key_of_the_blank_page} -->\n"
            assert (
                marker in changed_book.assembled_markdown,
                read_text_of_the_page(changed_book.assembled_markdown, changed_book.key_of_the_blank_page),
            ) == (True, "")

    class TestWhenTheStoreLacksTheMarkdownOfTheCurrentReadingOfAPage:
        def test_should_mark_the_page_as_one_whose_reading_is_missing_rather_than_publish_it_as_a_blank_page(
            self, changed_book: ChangedBook
        ) -> None:
            key = changed_book.key_of_the_page_whose_reading_is_missing
            assert f"<!-- page 4 · scan {key} · reading missing -->\n" in changed_book.assembled_markdown

        def test_should_publish_no_text_for_it_though_its_file_is_still_in_the_book_s_folder(
            self, changed_book: ChangedBook
        ) -> None:
            key = changed_book.key_of_the_page_whose_reading_is_missing
            assert (
                "## Chapter 4\n" in changed_book.assembled_markdown,
                read_text_of_the_page(changed_book.assembled_markdown, key),
            ) == (False, "")

        def test_should_name_that_page_alone_in_a_warning_of_the_log_with_its_book_and_its_reading(
            self, changed_book: ChangedBook
        ) -> None:
            assert changed_book.warnings_of_a_missing_reading == [
                f"page {changed_book.key_of_the_page_whose_reading_is_missing} of {changed_book.slug}: the store lacks"
                f" the Markdown of its reading {changed_book.missing_reading_id}: document.md marks the page as"
                ' "reading missing", without a text'
            ]


class TestALibraryThatTheApiWroteBeforeTheStore:
    class TestWhenABookChangesOnceTheStoreHasAdoptedIt:
        def test_should_keep_each_file_of_a_page_where_the_previous_api_reads_it_as_the_file_it_wrote(
            self, changed_version_2_library: ChangedVersion2Library
        ) -> None:
            library = changed_version_2_library
            assert (len(library.files_of_the_adopted_book), library.files_of_the_adopted_book) == (
                8,
                library.files_of_the_adopted_book_as_the_previous_api_wrote_them,
            )

        def test_should_keep_the_bytes_that_the_previous_api_wrote_in_each_file_of_a_page(
            self, changed_version_2_library: ChangedVersion2Library
        ) -> None:
            assert changed_version_2_library.contents_of_the_adopted_book == {
                path: content for page in ADOPTED_BOOK.pages for path, content in page.files.items()
            }

        def test_should_publish_the_text_of_every_page(self, changed_version_2_library: ChangedVersion2Library) -> None:
            assembled_markdown = changed_version_2_library.assembled_markdown_of_the_adopted_book
            assert [f"## Chapter {number}\n" in assembled_markdown for number in (1, 2)] == [True, True]

        def test_should_send_nothing_to_the_trash(self, changed_version_2_library: ChangedVersion2Library) -> None:
            assert changed_version_2_library.trashed_names == []

    class TestWhenABookChangesWhileTheStoreCannotAdoptItsPagesSinceItsPagesFolderIsASymbolicLink:
        def test_should_publish_the_text_that_the_book_s_folder_holds_for_each_page_as_before_the_store(
            self, changed_version_2_library: ChangedVersion2Library
        ) -> None:
            assert (
                "## Chapter 7\n"
                in changed_version_2_library.assembled_markdown_of_the_book_whose_pages_folder_is_a_link
            )

        def test_should_warn_of_no_missing_reading_since_such_a_page_has_none_to_miss(
            self, changed_version_2_library: ChangedVersion2Library
        ) -> None:
            assert changed_version_2_library.warnings_of_a_missing_reading == []


class TestABookWhosePagesLostNamesInItsFolder:
    class TestWhenTheBookChangesAfterEveryNameOfAPageWasDeletedFromItsFolder:
        def test_should_put_back_its_markdown_its_raw_result_its_illustration_and_its_scan_each_as_the_store_s_file(
            self, books_whose_pages_lost_names: BooksWhosePagesLostNames
        ) -> None:
            page = books_whose_pages_lost_names.page_whose_names_were_deleted
            assert (len(page.names), page.names) == (4, page.stored_files)

        def test_should_publish_a_document_md_whose_references_to_its_illustrations_resolve(
            self, books_whose_pages_lost_names: BooksWhosePagesLostNames
        ) -> None:
            books = books_whose_pages_lost_names
            assert (
                len(books.illustrations_of_the_page_whose_names_were_deleted),
                books.unresolved_illustrations_of_the_page_whose_names_were_deleted,
            ) == (1, [])

        def test_should_say_in_one_line_of_the_log_how_many_names_it_put_back_in_the_book(
            self, books_whose_pages_lost_names: BooksWhosePagesLostNames
        ) -> None:
            assert books_whose_pages_lost_names.lines_of_the_names_put_back == [
                f"document {books_whose_pages_lost_names.slug}: {NAMES_PUT_BACK_COUNT} missing name(s) of its pages"
                " put back"
            ]

    class TestWhenTheBookChangesWhileTheNamesOfAPageAreOnAnotherOfItsReadings:
        def test_should_put_them_back_on_its_current_reading(
            self, books_whose_pages_lost_names: BooksWhosePagesLostNames
        ) -> None:
            page = books_whose_pages_lost_names.page_left_on_another_reading
            assert (len(page.names), page.names) == (4, page.stored_files)

    class TestWhenTheBookChangesWhileTheStoreKeepsAScanOfAnotherSizeThanRecordedForAPageWhoseNamesWereDeleted:
        def test_should_leave_the_name_of_its_scan_missing_and_put_back_those_of_its_reading(
            self, books_whose_pages_lost_names: BooksWhosePagesLostNames
        ) -> None:
            page = books_whose_pages_lost_names.page_whose_stored_scan_changed
            assert (len(page.names), page.names) == (3, page.stored_files_as_recorded)

        def test_should_warn_of_that_page_with_the_size_that_the_store_keeps_and_the_one_recorded(
            self, books_whose_pages_lost_names: BooksWhosePagesLostNames
        ) -> None:
            books = books_whose_pages_lost_names
            page = books.page_whose_stored_scan_changed
            assert page.warnings == [
                f"page {page.key} of {books.slug}: the store keeps a scan of {len(SCAN_OF_ANOTHER_SIZE)} bytes, not"
                f" the {books.recorded_scan_size_bytes} bytes recorded: the name of its scan is not put back"
            ]

    class TestWhenTheBookChangesWhileTheStoreLacksTheScanRecordedForAPageWhoseNamesWereDeleted:
        def test_should_leave_the_name_of_its_scan_missing_and_put_back_those_of_its_reading(
            self, books_whose_pages_lost_names: BooksWhosePagesLostNames
        ) -> None:
            page = books_whose_pages_lost_names.page_whose_stored_scan_is_missing
            assert (len(page.names), page.names) == (3, page.stored_files_as_recorded)

        def test_should_warn_that_the_store_lacks_the_scan_of_that_page_with_the_size_recorded(
            self, books_whose_pages_lost_names: BooksWhosePagesLostNames
        ) -> None:
            books = books_whose_pages_lost_names
            page = books.page_whose_stored_scan_is_missing
            assert page.warnings == [
                f"page {page.key} of {books.slug}: the store lacks its scan, not the"
                f" {books.recorded_size_bytes_of_the_missing_scan} bytes recorded: the name of its scan is not put"
                " back"
            ]

    class TestWhenTheBookChangesWhileTheStoreLacksAFileOfTheReadingOfAPageWhoseNamesWereDeleted:
        def test_should_leave_the_names_of_its_reading_missing_and_put_back_that_of_its_scan(
            self, books_whose_pages_lost_names: BooksWhosePagesLostNames
        ) -> None:
            page = books_whose_pages_lost_names.page_whose_reading_lost_a_file
            assert (len(page.names), page.names) == (1, page.stored_files_as_recorded)

        def test_should_warn_of_that_page_with_its_reading_and_the_file_that_the_store_lacks(
            self, books_whose_pages_lost_names: BooksWhosePagesLostNames
        ) -> None:
            books = books_whose_pages_lost_names
            page = books.page_whose_reading_lost_a_file
            assert page.warnings == [
                f"page {page.key} of {books.slug}: the store lacks files of its reading"
                f" {books.reading_that_lost_a_file}, or keeps them under another size (ocr/{page.key}.json): the"
                " names of its reading are not put back"
            ]

    class TestWhenTheBookChangesWhileARowHoldsAKeyThatTheStoreBuildsNoPathFrom:
        def test_should_assemble_the_book_all_the_same_with_that_page_under_its_key(
            self, books_whose_pages_lost_names: BooksWhosePagesLostNames
        ) -> None:
            assert f"scan {REFUSED_KEY} -->" in books_whose_pages_lost_names.assembled_markdown

        def test_should_take_the_text_of_that_page_from_its_file_in_the_book_s_folder_since_the_store_holds_none_of_it(
            self, books_whose_pages_lost_names: BooksWhosePagesLostNames
        ) -> None:
            assert TEXT_UNDER_THE_REFUSED_KEY in books_whose_pages_lost_names.assembled_markdown

        def test_should_warn_that_none_of_the_names_of_that_page_is_put_back(
            self, books_whose_pages_lost_names: BooksWhosePagesLostNames
        ) -> None:
            books = books_whose_pages_lost_names
            assert books.warnings_of_the_page_with_a_refused_key == [
                f"page {REFUSED_KEY} of {books.slug}: the store builds no path from one of its names (not the key of"
                f" a page: {REFUSED_KEY!r}): none of its names is put back"
            ]

    class TestWhenTheBookChangesWhileNoScanIsRecordedForAPageWhoseNamesWereDeleted:
        def test_should_leave_the_name_of_its_scan_missing_and_put_back_those_of_its_reading(
            self, books_whose_pages_lost_names: BooksWhosePagesLostNames
        ) -> None:
            page = books_whose_pages_lost_names.page_without_a_scan_record
            assert (len(page.names), page.names) == (3, page.stored_files_as_recorded)

        def test_should_warn_of_nothing_since_no_record_says_what_its_scan_was(
            self, books_whose_pages_lost_names: BooksWhosePagesLostNames
        ) -> None:
            assert books_whose_pages_lost_names.page_without_a_scan_record.warnings == []

    class TestWhenABookChangesWhileAFileStandsWhereItsFolderKeepsTheScans:
        def test_should_put_back_the_names_of_the_reading_of_its_page_though_that_of_its_scan_cannot_be(
            self, books_whose_pages_lost_names: BooksWhosePagesLostNames
        ) -> None:
            page = books_whose_pages_lost_names.page_of_the_book_whose_scans_folder_is_a_file
            assert (len(page.names), page.names) == (3, page.stored_files_as_recorded)

        def test_should_warn_of_the_name_of_the_scan_alone_with_the_failure(
            self, books_whose_pages_lost_names: BooksWhosePagesLostNames
        ) -> None:
            books = books_whose_pages_lost_names
            page = books.page_of_the_book_whose_scans_folder_is_a_file
            assert [warning.partition(": '")[0] for warning in page.warnings] == [
                f"page {page.key} of {books.slug_of_the_book_whose_scans_folder_is_a_file}: cannot put the missing"
                f" name of its scan back ({SCANS_FOLDER_REFUSAL}"
            ]

    class TestWhenTheBookChangesWhileFilesOfSomeoneElseAreInItsFolderAndAtTheRootOfTheLibrary:
        def test_should_leave_each_of_them_as_the_same_file_with_the_same_content_a_copy_of_a_stored_file_included(
            self, books_whose_pages_lost_names: BooksWhosePagesLostNames
        ) -> None:
            books = books_whose_pages_lost_names
            assert (len(books.files_of_someone_else), books.files_of_someone_else_once_changed) == (
                9,
                books.files_of_someone_else,
            )

        def test_should_send_nothing_to_the_trash(self, books_whose_pages_lost_names: BooksWhosePagesLostNames) -> None:
            assert books_whose_pages_lost_names.trashed_names == []

    class TestWhenABookChangesWhileNoNameCanBeLinkedIntoItsFolder:
        def test_should_leave_the_names_of_its_page_missing(
            self, books_whose_pages_lost_names: BooksWhosePagesLostNames
        ) -> None:
            assert books_whose_pages_lost_names.names_of_the_page_of_the_book_that_takes_no_link == {}

        def test_should_write_its_document_md_all_the_same_with_the_text_of_that_page(
            self, books_whose_pages_lost_names: BooksWhosePagesLostNames
        ) -> None:
            assert "## Chapter 7\n" in books_whose_pages_lost_names.assembled_markdown_of_the_book_that_takes_no_link

        def test_should_warn_of_the_page_whose_names_it_could_not_put_back_with_the_failure(
            self, books_whose_pages_lost_names: BooksWhosePagesLostNames
        ) -> None:
            books = books_whose_pages_lost_names
            assert books.warnings_of_the_page_of_the_book_that_takes_no_link == [
                f"page {books.key_of_the_page_of_the_book_that_takes_no_link} of"
                f" {books.slug_of_the_book_that_takes_no_link}: cannot put {missing_names} back ({LINK_REFUSAL}): its"
                " document is written all the same, and its next change tries again"
                for missing_names in ("the missing name of its scan", "the missing names of its reading")
            ]
