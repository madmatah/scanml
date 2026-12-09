"""A library that the api wrote before the store (version_2_library.py), served by the api of today: through the
HTTP API, with the real app, the OCR loop and the fake sandbox on a Unix socket."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient

from support import (
    AUTH,
    capturing_the_reconciliation_s_log,
    list_labels,
    preparing_settings,
    read_until,
    running_api,
    select_summaries,
    wait_for,
)
from version_2_library import Version2Document, Version2Page, build_version_2_library, make_read_page

BOOK = Version2Document(
    id="0a000000-0000-4000-8000-000000000000",
    slug="example-book",
    title="Example Book",
    author="Jane Doe",
    pages=(
        make_read_page("1a000000-0000-4000-8000-000000000000", 1),
        make_read_page("1b000000-0000-4000-8000-000000000000", 2),
    ),
)
ATLAS = Version2Document(
    id="0b000000-0000-4000-8000-000000000000",
    slug="sample-atlas",
    title="Sample Atlas",
    author="John Roe",
    pages=(make_read_page("1c000000-0000-4000-8000-000000000000", 7),),
)
DOCUMENTS = (BOOK, ATLAS)
PAGES = (*BOOK.pages, *ATLAS.pages)
TEXT_OF_EVERY_PAGE = "The carpenter measures twice and cuts once."


@dataclass(frozen=True)
class ServedPage:
    status: str
    markdown: str
    files: dict[str, bytes]
    scan: bytes


@dataclass(frozen=True)
class ServedLibrary:
    titles_and_authors: list[tuple[str, str]]
    labels_by_document: dict[str, list[str | None]]
    pages: dict[str, ServedPage]
    assembled_markdown_by_document: dict[str, str]
    book_files_once_reconciled: dict[str, dict[str, Any]]


def list_described_files(page: Mapping[str, Any]) -> dict[str, tuple[str, int]]:
    scan = page["scan"]
    readings = {reading["id"]: reading for reading in page["readings"]}
    current_reading = readings[page["current_reading_id"]]
    return {
        f"scans/{page['key']}.{scan['extension']}": (scan["sha256"], scan["size_bytes"]),
        **{file["path"]: (file["sha256"], file["size_bytes"]) for file in current_reading["files"]},
    }


def list_library_files(page: Version2Page) -> dict[str, tuple[str, int]]:
    return {path: (hashlib.sha256(content).hexdigest(), len(content)) for path, content in page.files.items()}


def read_assembled_markdown(client: TestClient, document_id: str) -> str:
    return read_until(
        lambda: client.get(f"/api/documents/{document_id}/markdown", headers=AUTH).text,
        lambda markdown: TEXT_OF_EVERY_PAGE in markdown,
    )


@pytest.fixture(scope="module")
def served_library(tmp_path_factory: pytest.TempPathFactory) -> ServedLibrary:
    directory = tmp_path_factory.mktemp("api")
    with preparing_settings(directory) as settings:
        build_version_2_library(settings, DOCUMENTS)
    with capturing_the_reconciliation_s_log() as records, running_api(directory) as api:
        wait_for(lambda: select_summaries(records))
        book_files_once_reconciled = {
            document.id: json.loads((settings.library_dir / ".store" / document.id / "book.json").read_bytes())
            for document in DOCUMENTS
        }
        client = api.client
        listed_documents = client.get("/api/documents", headers=AUTH).json()["documents"]
        return ServedLibrary(
            titles_and_authors=sorted((document["title"], document["author"]) for document in listed_documents),
            labels_by_document={
                document.id: list_labels(client.get(f"/api/documents/{document.id}", headers=AUTH).json())
                for document in DOCUMENTS
            },
            pages={
                page.id: ServedPage(
                    status=client.get(f"/api/pages/{page.id}", headers=AUTH).json()["status"],
                    markdown=client.get(f"/api/pages/{page.id}", headers=AUTH).json()["markdown"],
                    files={
                        path: client.get(f"/api/documents/{document.id}/files/{path}", headers=AUTH).content
                        for path in page.files
                    },
                    scan=client.get(f"/api/pages/{page.id}/image", headers=AUTH).content,
                )
                for document in DOCUMENTS
                for page in document.pages
            },
            assembled_markdown_by_document={
                document.id: read_assembled_markdown(client, document.id) for document in DOCUMENTS
            },
            book_files_once_reconciled=book_files_once_reconciled,
        )


class TestALibraryThatTheApiWroteBeforeTheStore:
    class TestWhenTheApiStartsOnIt:
        def test_should_list_its_documents_with_their_titles_and_their_authors(
            self, served_library: ServedLibrary
        ) -> None:
            assert served_library.titles_and_authors == [("Example Book", "Jane Doe"), ("Sample Atlas", "John Roe")]

        def test_should_number_the_pages_of_each_document_as_they_were_read(
            self, served_library: ServedLibrary
        ) -> None:
            assert served_library.labels_by_document == {BOOK.id: ["1", "2"], ATLAS.id: ["7"]}

        def test_should_serve_each_page_as_read_with_the_text_of_its_markdown(
            self, served_library: ServedLibrary
        ) -> None:
            served = {page_id: (page.status, page.markdown.encode()) for page_id, page in served_library.pages.items()}
            assert (len(served), served) == (3, {page.id: ("done", page.files[page.markdown_path]) for page in PAGES})

        def test_should_serve_every_file_of_each_page_as_the_library_holds_it(
            self, served_library: ServedLibrary
        ) -> None:
            served = {page_id: page.files for page_id, page in served_library.pages.items()}
            assert (sum(len(files) for files in served.values()), served) == (
                12,
                {page.id: page.files for page in PAGES},
            )

        def test_should_serve_the_scan_of_each_page(self, served_library: ServedLibrary) -> None:
            served = {page_id: page.scan for page_id, page in served_library.pages.items()}
            assert (len(served), served) == (3, {page.id: page.files[page.scan_path] for page in PAGES})

        def test_should_assemble_each_document_from_the_text_of_its_pages(self, served_library: ServedLibrary) -> None:
            pages_left_out = [
                (document.title, f"Chapter {number}")
                for document, numbers in ((BOOK, (1, 2)), (ATLAS, (7,)))
                for number in numbers
                if f"## Chapter {number}\n" not in served_library.assembled_markdown_by_document[document.id]
            ]
            assert (len(served_library.assembled_markdown_by_document), pages_left_out) == (2, [])

        def test_should_name_in_each_book_json_the_scan_and_the_reading_adopted_for_each_page(
            self, served_library: ServedLibrary
        ) -> None:
            described = {
                page["id"]: list_described_files(page)
                for book in served_library.book_files_once_reconciled.values()
                for page in book["pages"]
            }
            assert (len(described), described) == (3, {page.id: list_library_files(page) for page in PAGES})
