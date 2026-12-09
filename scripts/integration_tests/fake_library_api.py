"""Test support of the end-to-end test's integration tests: a fake api that answers what the phone asks of it and
writes the library of the pages it receives, each file in the store and published in its document's folder.

It reads no page: an uploaded page is done at once, with a Markdown, a raw OCR result, a scan and one illustration.
Every file is published as a hard link to the store's file, apart from the Markdown, which the test publishes as it
says, so that a test shows the end-to-end test a library whose per-page file is not a link.

A change of a document waits until its Markdown is read, as the api's assembly does: the fake then publishes the
document's folder again as the test says, and writes document.md, so that a test shows the end-to-end test an output
whose deleted file does not come back, or one that lost the file that someone else put in it.

It writes each document's book.json in the store at each assembly, as the api does, naming the document, its pages in
the order it reports them and the files of each page's one reading, and leaves out of it the pages that the test says,
so that a test shows the end-to-end test a book.json that lacks a page.

It reports the slug of a document as the test says, so that a test shows the end-to-end test a slug that leads to the
document's folder without naming a folder of the library. It arranges a new document's folder as the test says, so
that a test shows it a symbolic link where it would write or delete, and it leaves out of document.md the pages that
the test says, as the api leaves out a duplicate. It arranges that folder again as the test says while it answers the
first read of the Markdown of a document that did not change, so that a test shows the end-to-end test a folder swapped,
between its look at it and its writes, for a symbolic link to a copy of it outside the library.
"""

from __future__ import annotations

import hashlib
import http.server
import json
import os
import re
import shutil
import threading
import unittest
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

Publication = Callable[[Path, Path], object]
Republication = Callable[[Path, Mapping[str, Path]], object]
SlugReport = Callable[[str], str]
FolderArrangement = Callable[[Path], object]
AssembledKeySelection = Callable[[Sequence[str]], Sequence[str]]
DescribedPageSelection = Callable[[Sequence[str]], Sequence[str]]

_DOCUMENT_PATH = re.compile(r"^/api/documents/(?P<document_id>[0-9a-f-]{36})(?P<part>/pages|/markdown)?$")
_PAGE_ID_FIELD = re.compile(rb'name="page_id"\r\n\r\n(?P<page_id>[0-9a-f-]{36})\r\n')
_CAPTURE_TIME = "20260101-000000"
_ASSEMBLED_FILE_NAMES = frozenset({"document.md", "document.json"})
NAME_OF_THE_FILE_OF_SOMEONE_ELSE = "note-of-the-end-to-end-test.txt"
FOLDER_OUTSIDE_THE_LIBRARY_NAME = "folder-outside-the-library"
TEXT_OF_A_MARKDOWN_FILE_OUTSIDE_THE_LIBRARY = "A file that the library does not hold.\n"


def put_missing_names_back(document_folder: Path, stored_files: Mapping[str, Path]) -> None:
    for published_name, stored_file in stored_files.items():
        if not os.path.lexists(document_folder / published_name):
            os.link(stored_file, document_folder / published_name)


def leave_missing_names_missing(document_folder: Path, stored_files: Mapping[str, Path]) -> None:
    pass


def keep_only_its_own_files(document_folder: Path, stored_files: Mapping[str, Path]) -> None:
    put_missing_names_back(document_folder, stored_files)
    for path in document_folder.iterdir():
        if path.is_file() and path.name not in _ASSEMBLED_FILE_NAMES:
            path.unlink()


def report_slug_as_it_is(slug: str) -> str:
    return slug


def report_slug_through_its_parent(slug: str) -> str:
    return f"{slug}/../{slug}"


def report_slug_of_a_link_to_the_folder(slug: str) -> str:
    return f"link-to-{slug}"


def leave_folder_as_it_is(document_folder: Path) -> None:
    pass


def link_another_name_of_the_library_to_the_folder(document_folder: Path) -> None:
    document_folder.with_name(report_slug_of_a_link_to_the_folder(document_folder.name)).symlink_to(document_folder)


def link_pages_folder_out_of_the_document(document_folder: Path) -> None:
    folder_outside_the_document = document_folder.with_name(f"pages-of-{document_folder.name}")
    folder_outside_the_document.mkdir()
    (document_folder / "pages").symlink_to(folder_outside_the_document)


def link_the_name_of_the_file_of_someone_else_out_of_the_document(document_folder: Path) -> None:
    (document_folder / NAME_OF_THE_FILE_OF_SOMEONE_ELSE).symlink_to(
        document_folder.with_name(f"file-outside-{document_folder.name}.txt")
    )


def _find_folder_outside_the_library(document_folder: Path) -> Path:
    library = document_folder.parent
    return library.with_name(FOLDER_OUTSIDE_THE_LIBRARY_NAME)


def _swap_for_a_link_to_a_copy_outside_the_library(folder: Path, document_folder: Path) -> None:
    folder_outside_the_library = _find_folder_outside_the_library(document_folder)
    shutil.copytree(folder, folder_outside_the_library)
    for markdown_file_outside_the_library in folder_outside_the_library.rglob("*.md"):
        markdown_file_outside_the_library.write_text(TEXT_OF_A_MARKDOWN_FILE_OUTSIDE_THE_LIBRARY)
    folder.rename(folder.with_name(f"{folder.name}-before-the-swap"))
    folder.symlink_to(folder_outside_the_library)


def swap_folder_for_a_link_out_of_the_library(document_folder: Path) -> None:
    _swap_for_a_link_to_a_copy_outside_the_library(document_folder, document_folder)


def swap_pages_folder_for_a_link_out_of_the_library(document_folder: Path) -> None:
    _swap_for_a_link_to_a_copy_outside_the_library(document_folder / "pages", document_folder)


def assemble_every_page(keys: Sequence[str]) -> Sequence[str]:
    return keys


def leave_out_the_page_of_the_first_file(keys: Sequence[str]) -> Sequence[str]:
    return [key for key in keys if key != min(keys)]


def describe_every_page(page_ids: Sequence[str]) -> Sequence[str]:
    return page_ids


def leave_out_the_first_page(page_ids: Sequence[str]) -> Sequence[str]:
    return page_ids[1:]


@dataclass(frozen=True)
class StoredReading:
    reading_id: str
    stored_files: Mapping[str, Path]


@dataclass(frozen=True)
class FakeLibrary:
    publish_markdown: Publication = os.link
    republish: Republication = put_missing_names_back
    report_slug: SlugReport = report_slug_as_it_is
    arrange_folder: FolderArrangement = leave_folder_as_it_is
    rearrange_folder_while_its_markdown_is_read: FolderArrangement = leave_folder_as_it_is
    select_assembled_keys: AssembledKeySelection = assemble_every_page
    select_described_page_ids: DescribedPageSelection = describe_every_page


class FakeLibraryApi:
    def __init__(self, library: Path, token: str, fake_library: FakeLibrary) -> None:
        self.library = library
        self.token = token
        self.publish_markdown = fake_library.publish_markdown
        self.republish = fake_library.republish
        self.report_slug = fake_library.report_slug
        self.arrange_folder = fake_library.arrange_folder
        self.rearrange_folder_while_its_markdown_is_read = fake_library.rearrange_folder_while_its_markdown_is_read
        self.select_assembled_keys = fake_library.select_assembled_keys
        self.select_described_page_ids = fake_library.select_described_page_ids
        self.titles: dict[str, str] = {}
        self.page_ids: dict[str, list[str]] = {}
        self.stored_files: dict[str, dict[str, Path]] = {}
        self.readings: dict[str, StoredReading] = {}
        self.changed_document_ids: set[str] = set()
        self.rearranged_document_ids: set[str] = set()
        fake_api = self

        class PhoneRequestResponder(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path == "/api/health":
                    self._answer(200, {"name": "ScanMyLib", "version": "0.0.0", "api": 1, "apk": None})
                elif not self._is_signed_in():
                    self._answer(401, {})
                elif self.path == "/api/status":
                    self._answer(200, {"library_dir": str(fake_api.library)})
                elif (document := _DOCUMENT_PATH.match(self.path)) and document["document_id"] in fake_api.titles:
                    if document["part"] == "/markdown":
                        self._answer_markdown(fake_api.read_document_markdown(document["document_id"]))
                    else:
                        self._answer(200, fake_api.describe_document(document["document_id"]))
                else:
                    self._answer(404, {})

            def do_PATCH(self) -> None:
                document = _DOCUMENT_PATH.match(self.path)
                self._read_body()
                if document is None or document["document_id"] not in fake_api.titles or not self._is_signed_in():
                    self._answer(401 if document else 404, {})
                    return
                fake_api.changed_document_ids.add(document["document_id"])
                self._answer(200, fake_api.describe_document(document["document_id"]))

            def do_PUT(self) -> None:
                document = _DOCUMENT_PATH.match(self.path)
                body = self._read_body()
                if document is None or not self._is_signed_in():
                    self._answer(404 if document is None else 401, {})
                    return
                document_id = document["document_id"]
                is_new = document_id not in fake_api.titles
                if is_new:
                    fake_api.add_document(document_id, json.loads(body)["title"])
                self._answer(201 if is_new else 200, fake_api.describe_document(document_id))

            def do_POST(self) -> None:
                document = _DOCUMENT_PATH.match(self.path)
                page = _PAGE_ID_FIELD.search(self._read_body())
                if document is None or page is None or not self._is_signed_in():
                    self._answer(401 if document and page else 404, {})
                    return
                document_id, page_id = document["document_id"], page["page_id"].decode()
                is_new = page_id not in fake_api.page_ids[document_id]
                if is_new:
                    fake_api.add_page(document_id, page_id)
                self._answer(201 if is_new else 200, {"id": page_id})

            def _is_signed_in(self) -> bool:
                return self.headers.get("Authorization") == f"Bearer {fake_api.token}"

            def _read_body(self) -> bytes:
                return self.rfile.read(int(self.headers.get("Content-Length", "0")))

            def _answer(self, status: int, answer: dict[str, object]) -> None:
                body = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _answer_markdown(self, markdown: str) -> None:
                body = markdown.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/markdown; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                pass

        # Port 0: the system gives a free one, so that two tests running at the same time never take the same.
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), PhoneRequestResponder)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def describe_document(self, document_id: str) -> dict[str, object]:
        page_ids = self.page_ids[document_id]
        return {
            "id": document_id,
            "slug": self.report_slug(_build_slug(document_id)),
            "stats": {"done": len(page_ids), "queued": 0, "processing": 0},
            "pages": [{"id": page_id, "key": _build_key(page_id), "status": "done"} for page_id in page_ids],
            "coverage": None,
        }

    def add_document(self, document_id: str, title: str) -> None:
        self.titles[document_id] = title
        self.page_ids[document_id] = []
        self.stored_files[document_id] = {}
        (self.library / _build_slug(document_id)).mkdir(parents=True)
        self.arrange_folder(self.library / _build_slug(document_id))
        (self.library / _build_slug(document_id) / "document.json").write_text("{}")
        (self.library / "INDEX.md").write_text("".join(f"- {title}\n" for title in self.titles.values()))
        self._assemble_document(document_id)

    def add_page(self, document_id: str, page_id: str) -> None:
        key = _build_key(page_id)
        page_folder = self.library / ".store" / document_id / page_id
        reading_id = str(uuid.uuid4())
        reading_folder = page_folder / "readings" / reading_id
        stored_reading_files = {
            path: reading_folder / path for path in (f"images/{key}_0.jpg", f"ocr/{key}.json", f"pages/{key}.md")
        }
        stored_files = {f"scans/{key}.jpg": page_folder / "scan.jpg", **stored_reading_files}
        for published_name, stored_file in stored_files.items():
            stored_file.parent.mkdir(parents=True, exist_ok=True)
            stored_file.write_text(published_name)
            published_file = self.library / _build_slug(document_id) / published_name
            published_file.parent.mkdir(exist_ok=True)
            publish = self.publish_markdown if published_name.startswith("pages/") else os.link
            publish(stored_file, published_file)
        self.stored_files[document_id].update(stored_files)
        self.readings[page_id] = StoredReading(reading_id, stored_reading_files)
        self.page_ids[document_id].append(page_id)
        self._assemble_document(document_id)

    def read_document_markdown(self, document_id: str) -> str:
        if document_id in self.changed_document_ids:
            self.changed_document_ids.discard(document_id)
            self.republish(self.library / _build_slug(document_id), self.stored_files[document_id])
            self._assemble_document(document_id)
            return self._read_assembled_markdown(document_id)
        markdown = self._read_assembled_markdown(document_id)
        if document_id not in self.rearranged_document_ids:
            self.rearranged_document_ids.add(document_id)
            self.rearrange_folder_while_its_markdown_is_read(self.library / _build_slug(document_id))
        return markdown

    def _read_assembled_markdown(self, document_id: str) -> str:
        return (self.library / _build_slug(document_id) / "document.md").read_text()

    def _assemble_document(self, document_id: str) -> None:
        keys = [_build_key(page_id) for page_id in self.page_ids[document_id]]
        pages = "".join(
            f"<!-- scan {key} -->\n\n![](images/{key}_0.jpg)\n\n" for key in self.select_assembled_keys(keys)
        )
        (self.library / _build_slug(document_id) / "document.md").write_text(
            f'---\ntitle: "{self.titles[document_id]}"\n---\n\n{pages}'
        )
        self._write_book_file(document_id)

    def _write_book_file(self, document_id: str) -> None:
        book = {
            "format": "scanmylib-book",
            "version": 1,
            "document": {"id": document_id, "slug": _build_slug(document_id), "title": self.titles[document_id]},
            "pages": [
                self._describe_page(page_id) for page_id in self.select_described_page_ids(self.page_ids[document_id])
            ],
        }
        store_folder = self.library / ".store" / document_id
        store_folder.mkdir(parents=True, exist_ok=True)
        (store_folder / "book.json").write_text(json.dumps(book, indent=2) + "\n")

    def _describe_page(self, page_id: str) -> dict[str, object]:
        reading = self.readings[page_id]
        return {
            "id": page_id,
            "key": _build_key(page_id),
            "current_reading_id": reading.reading_id,
            "readings": [
                {
                    "id": reading.reading_id,
                    "files": [
                        {
                            "path": path,
                            "sha256": hashlib.sha256(stored_file.read_bytes()).hexdigest(),
                            "size_bytes": stored_file.stat().st_size,
                        }
                        for path, stored_file in sorted(reading.stored_files.items())
                    ],
                }
            ],
        }


def _build_slug(document_id: str) -> str:
    return f"document-{document_id[:8]}"


def _build_key(page_id: str) -> str:
    return f"{_CAPTURE_TIME}_{page_id[:8]}"


def start_fake_library_api(
    test_case: type[unittest.TestCase], library: Path, token: str, fake_library: FakeLibrary
) -> FakeLibraryApi:
    fake_api = FakeLibraryApi(library, token, fake_library)
    test_case.addClassCleanup(fake_api.close)
    return fake_api
