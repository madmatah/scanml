"""A book's document.md, which the api assembles from the text that its store keeps of each page, and a library that
the api wrote before the store (version_2_library.py) once a book of it changes: through the HTTP API and the library
on disk, with the real app, the OCR loop and the fake sandbox on a Unix socket. Each document.md is read through the
API right after a change of its book, which assembles the book before it answers."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from scanmylib.config import Settings
from support import (
    AUTH,
    FileIdentities,
    capturing_the_publisher_s_log,
    capturing_the_reconciliation_s_log,
    create_document,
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
