"""Test support of the end-to-end test's integration tests: a fake api that answers what the phone asks of it and
writes the library of the pages it receives, each file in the store and published in its document's folder.

It reads no page: an uploaded page is done at once, with a Markdown, a raw OCR result, a scan and one illustration.
Every file is published as a hard link to the store's file, apart from the Markdown, which the test publishes as it
says, so that a test shows the end-to-end test a library whose per-page file is not a link.
"""

from __future__ import annotations

import http.server
import json
import os
import re
import threading
import unittest
import uuid
from collections.abc import Callable
from pathlib import Path

Publication = Callable[[Path, Path], object]

_DOCUMENT_PATH = re.compile(r"^/api/documents/(?P<document_id>[0-9a-f-]{36})(?P<pages>/pages)?$")
_PAGE_ID_FIELD = re.compile(rb'name="page_id"\r\n\r\n(?P<page_id>[0-9a-f-]{36})\r\n')
_CAPTURE_TIME = "20260101-000000"


class FakeLibraryApi:
    def __init__(self, library: Path, token: str, publish_markdown: Publication) -> None:
        self.library = library
        self.token = token
        self.publish_markdown = publish_markdown
        self.titles: dict[str, str] = {}
        self.page_ids: dict[str, list[str]] = {}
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
                    self._answer(200, fake_api.describe_document(document["document_id"]))
                else:
                    self._answer(404, {})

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
            "slug": _build_slug(document_id),
            "stats": {"done": len(page_ids), "queued": 0, "processing": 0},
            "pages": [{"id": page_id, "key": _build_key(page_id), "status": "done"} for page_id in page_ids],
            "coverage": None,
        }

    def add_document(self, document_id: str, title: str) -> None:
        self.titles[document_id] = title
        self.page_ids[document_id] = []
        (self.library / _build_slug(document_id)).mkdir(parents=True)
        (self.library / _build_slug(document_id) / "document.json").write_text("{}")
        (self.library / "INDEX.md").write_text("".join(f"- {title}\n" for title in self.titles.values()))
        self._assemble_document(document_id)

    def add_page(self, document_id: str, page_id: str) -> None:
        key = _build_key(page_id)
        page_folder = self.library / ".store" / document_id / page_id
        reading_folder = page_folder / "readings" / str(uuid.uuid4())
        stored_files = {
            f"scans/{key}.jpg": page_folder / "scan.jpg",
            f"images/{key}_0.jpg": reading_folder / "images" / f"{key}_0.jpg",
            f"ocr/{key}.json": reading_folder / "ocr" / f"{key}.json",
            f"pages/{key}.md": reading_folder / "pages" / f"{key}.md",
        }
        for published_name, stored_file in stored_files.items():
            stored_file.parent.mkdir(parents=True, exist_ok=True)
            stored_file.write_text(published_name)
            published_file = self.library / _build_slug(document_id) / published_name
            published_file.parent.mkdir(exist_ok=True)
            publish = self.publish_markdown if published_name.startswith("pages/") else os.link
            publish(stored_file, published_file)
        self.page_ids[document_id].append(page_id)
        self._assemble_document(document_id)

    def _assemble_document(self, document_id: str) -> None:
        illustrations = "".join(f"![](images/{_build_key(page_id)}_0.jpg)\n" for page_id in self.page_ids[document_id])
        (self.library / _build_slug(document_id) / "document.md").write_text(
            f'---\ntitle: "{self.titles[document_id]}"\n---\n\n{illustrations}'
        )


def _build_slug(document_id: str) -> str:
    return f"document-{document_id[:8]}"


def _build_key(page_id: str) -> str:
    return f"{_CAPTURE_TIME}_{page_id[:8]}"


def start_fake_library_api(
    test_case: type[unittest.TestCase], library: Path, token: str, publish_markdown: Publication
) -> FakeLibraryApi:
    fake_api = FakeLibraryApi(library, token, publish_markdown)
    test_case.addClassCleanup(fake_api.close)
    return fake_api
