"""A library as the api wrote it before the store, with its version 2 database, for the tests of what a later api
does with it: each document's folder with the scan, the illustrations, the raw OCR result and the Markdown of each
page, files of their own, written in that order and with that mode, and the rows as an upload then a reading left
them. The layout columns of a row keep their defaults, and a document's assembled files and the index hold a
stand-in: the api computes the first and writes the others again at each start.

It also does to such a library what that api did to it, for the tests of a library that went back to it after a later
api took it over: the database put back as a rollback puts it, a page read again, a page deleted, a document deleted
and a page uploaded, each with the renames, the new files and the row of that api, and none of its assembled files."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
from collections.abc import Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scanmylib.config import Settings
from scanmylib.domain import timestamps
from scanmylib.domain.pages import propose_page_keys
from support import jpeg

# The schema of version 2, as created by the api before the store (verbatim).
VERSION_2_SCHEMA = """
CREATE TABLE documents (
    id          TEXT PRIMARY KEY,
    slug        TEXT NOT NULL UNIQUE,
    title       TEXT NOT NULL,
    author      TEXT NOT NULL DEFAULT '',
    kind        TEXT NOT NULL CHECK (kind IN ('book', 'document')),
    notes       TEXT NOT NULL DEFAULT '',
    unwarp      INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    updated_ts  REAL NOT NULL,
    -- computed from the pages by ordering.compute_layout (JSON):
    -- {"stats": {...}, "coverage": {...}, "cover_page_id": ..., "pages_in_document": n}
    layout      TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE pages (
    id               TEXT PRIMARY KEY,
    document_id      TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    key              TEXT NOT NULL,
    scan_ext         TEXT NOT NULL,
    session_id       TEXT,
    seq              INTEGER,
    captured_at      TEXT NOT NULL,
    captured_ts      REAL NOT NULL,
    uploaded_at      TEXT NOT NULL,
    uploaded_ts      REAL NOT NULL,
    width            INTEGER NOT NULL,
    height           INTEGER NOT NULL,
    status           TEXT NOT NULL CHECK (status IN ('queued', 'processing', 'done', 'error')),
    error            TEXT,
    attempts         INTEGER NOT NULL DEFAULT 0,
    -- bumped each time the page is queued again, so that a result computed
    -- for an outdated request (old rotation, deleted page...) is discarded
    generation       INTEGER NOT NULL DEFAULT 0,
    rotation         INTEGER NOT NULL DEFAULT 0 CHECK (rotation IN (0, 90, 180, 270)),
    excluded         INTEGER NOT NULL DEFAULT 0,
    hint_number      INTEGER,
    manual_number    INTEGER,
    detected_numbers TEXT NOT NULL DEFAULT '[]',
    ocr              TEXT,
    -- place on the number line chosen by the user (page n at n, roman front
    -- matter v at v - 10000), set by PUT /api/documents/{id}/order:
    position         REAL,
    -- computed by ordering.compute_layout:
    number           INTEGER,
    number_end       INTEGER,
    front_matter     INTEGER NOT NULL DEFAULT 0,
    number_source    TEXT,
    page_label       TEXT,
    duplicate_of     TEXT,
    in_document      INTEGER NOT NULL DEFAULT 0,
    placement        TEXT,
    rank             INTEGER NOT NULL DEFAULT 0,
    UNIQUE (document_id, key)
);

CREATE INDEX pages_by_document ON pages (document_id, rank);
CREATE INDEX pages_by_status ON pages (status, uploaded_ts);

CREATE TABLE sessions (
    id_hash            TEXT PRIMARY KEY,
    token_fingerprint  TEXT NOT NULL,
    created_at         TEXT NOT NULL,
    expires_ts         REAL NOT NULL
);
"""

VERSION_2_PAGE_COLUMNS = (
    "id, document_id, key, scan_ext, session_id, seq, captured_at, captured_ts, uploaded_at, uploaded_ts, width,"
    " height, status, error, attempts, generation, rotation, excluded, hint_number, manual_number, detected_numbers,"
    " ocr, position, number, number_end, front_matter, number_source, page_label, duplicate_of, in_document,"
    " placement, rank"
)

FIRST_CAPTURE = datetime(2026, 10, 12, 20, 0, 0, tzinfo=timezone(timedelta(hours=2)))
_UPLOAD_DELAY = timedelta(minutes=1)
_READING_DELAY = timedelta(minutes=2)
_SCAN_WIDTH_PIXELS = 1200
_SCAN_HEIGHT_PIXELS = 1000
_ENGINE_MODEL = "ExampleOCR-1"
_PREVIOUS_API_FILE_MODE = 0o644


@dataclass(frozen=True)
class Version2OcrOutput:
    markdown: str
    raw: Mapping[str, object]
    illustrations: Mapping[str, bytes]
    detected_numbers: tuple[str, ...]
    summary: Mapping[str, object]


@dataclass(frozen=True)
class Version2Page:
    id: str
    key: str
    captured_at: datetime
    scan_extension: str
    scan: bytes | None
    width_pixels: int
    height_pixels: int
    status: str
    rotation: int
    ocr_output: Version2OcrOutput | None

    @property
    def scan_path(self) -> str:
        return f"scans/{self.key}.{self.scan_extension}"

    @property
    def markdown_path(self) -> str:
        return f"pages/{self.key}.md"

    @property
    def files(self) -> dict[str, bytes]:
        """The page's files under their paths in its document's folder, in the order the previous api wrote them."""
        files = {} if self.scan is None else {self.scan_path: self.scan}
        if self.ocr_output is not None:
            for name, illustration in self.ocr_output.illustrations.items():
                files[f"images/{name}"] = illustration
            files[f"ocr/{self.key}.json"] = _encode_json(self.ocr_output.raw)
            files[self.markdown_path] = self.ocr_output.markdown.encode("utf-8")
        return files


@dataclass(frozen=True)
class Version2Document:
    id: str
    slug: str
    title: str
    author: str
    pages: tuple[Version2Page, ...]


def make_read_page(page_id: str, number: int, *, rotation: int = 0) -> Version2Page:
    """A page that the previous api read, as page `number`, with one illustration."""
    captured_at = FIRST_CAPTURE + timedelta(seconds=number)
    key = propose_page_keys(captured_at, page_id)[0]
    illustration_name = f"{key}_1.jpg"
    markdown = (
        f"## Chapter {number}\n\nThe carpenter measures twice and cuts once.\n\n"
        f'<img src="../images/{illustration_name}" alt="Image" />\n\nFigure {number}: a mortise and tenon joint.\n'
    )
    raw = {
        "key": key,
        "request_id": f"request-{number}",
        "width": _SCAN_WIDTH_PIXELS,
        "height": _SCAN_HEIGHT_PIXELS + number,
        "engine": {"name": "example-ocr", "pipeline_version": "1.0", "model": _ENGINE_MODEL, "backend": None},
        "timings": {"queue_s": 0.0, "load_s": 0.0, "infer_s": 2.5},
        "preprocess": None,
        "page_continuation": None,
        "page_numbers": [str(number)],
        "images": [{"name": "figure.jpg", "file": f"images/{illustration_name}"}],
        "rejected_images": [],
        "blocks": [{"label": "number", "content": str(number), "bbox": [570, 940, 630, 980], "order": None}],
    }
    summary = {
        "engine": _ENGINE_MODEL.lower(),
        "model": _ENGINE_MODEL,
        "duration_s": 2.5,
        "at": timestamps.iso(captured_at + _READING_DELAY),
        "images": 1,
        "chars": len(markdown),
    }
    return Version2Page(
        id=page_id,
        key=key,
        captured_at=captured_at,
        scan_extension="jpg",
        scan=jpeg(_SCAN_WIDTH_PIXELS, _SCAN_HEIGHT_PIXELS + number),
        width_pixels=_SCAN_WIDTH_PIXELS,
        height_pixels=_SCAN_HEIGHT_PIXELS + number,
        status="done",
        rotation=rotation,
        ocr_output=Version2OcrOutput(
            markdown=markdown,
            raw=raw,
            illustrations={illustration_name: jpeg(320, 200 + number)},
            detected_numbers=(str(number),),
            summary=summary,
        ),
    )


def build_version_2_library(settings: Settings, documents: Sequence[Version2Document]) -> None:
    settings.library_dir.mkdir(parents=True)
    (settings.library_dir / ".trash").mkdir()
    for document in documents:
        folder = settings.library_dir / document.slug
        for page in document.pages:
            for path, content in page.files.items():
                _write_as_the_previous_api(folder / path, content)
            if page.scan is not None:
                _write_as_the_previous_api(settings.thumbs_dir / f"{page.id}.jpg", jpeg(120, 100))
        _write_as_the_previous_api(folder / "document.json", _encode_json({"title": document.title}))
        _write_as_the_previous_api(folder / "document.md", f"# {document.title}\n".encode())
    titles = [document.title for document in documents]
    _write_as_the_previous_api(settings.library_dir / "library.json", _encode_json({"documents": titles}))
    _write_as_the_previous_api(settings.library_dir / "INDEX.md", "".join(f"- {title}\n" for title in titles).encode())
    _make_database(settings.db_path, documents)


def put_version_2_database_back(settings: Settings) -> None:
    """The database as a rollback leaves it: the copy that the upgrade saved, with no file of the upgraded one."""
    saved_copy = settings.db_path.with_name(f"{settings.db_path.name}.v2.bak")
    for suffix in ("", "-wal", "-shm"):
        settings.db_path.with_name(f"{settings.db_path.name}{suffix}").unlink(missing_ok=True)
    shutil.copyfile(saved_copy, settings.db_path)


def read_page_again_as_the_previous_api(
    settings: Settings, document: Version2Document, page: Version2Page, ocr_output: Version2OcrOutput, moment: datetime
) -> None:
    """The page's earlier OCR output renamed to the trash, then the new one written as new files, the Markdown last,
    and its row."""
    folder = settings.library_dir / document.slug
    trash_folder = settings.library_dir / ".trash" / f"{document.slug}-{timestamps.compact(moment)}-ocr-{page.key}"
    _rename_under(trash_folder, folder, _list_ocr_output_as_the_previous_api(folder, page.key))
    page_read_again = replace(page, scan=None, ocr_output=ocr_output)
    for path, content in page_read_again.files.items():
        _write_as_the_previous_api(folder / path, content)
    with closing(sqlite3.connect(settings.db_path, isolation_level=None)) as connection:
        connection.execute(
            "UPDATE pages SET status = 'done', error = NULL, attempts = 0, detected_numbers = ?, ocr = ? WHERE id = ?",
            (json.dumps(list(ocr_output.detected_numbers)), json.dumps(ocr_output.summary), page.id),
        )


def delete_page_as_the_previous_api(
    settings: Settings, document: Version2Document, page: Version2Page, moment: datetime
) -> None:
    """The page's OCR output and its scan renamed to the trash, then its row removed."""
    folder = settings.library_dir / document.slug
    trash_folder = settings.library_dir / ".trash" / f"{document.slug}-{timestamps.compact(moment)}-page-{page.key}"
    scans = [scan for scan in [folder / page.scan_path] if scan.is_file()]
    _rename_under(trash_folder, folder, [*_list_ocr_output_as_the_previous_api(folder, page.key), *scans])
    with closing(sqlite3.connect(settings.db_path, isolation_level=None)) as connection:
        connection.execute("DELETE FROM pages WHERE id = ?", (page.id,))


def delete_document_as_the_previous_api(settings: Settings, document: Version2Document, moment: datetime) -> None:
    """The document's folder renamed to the trash, then its rows removed."""
    trash_folder = settings.library_dir / ".trash" / f"{document.slug}-{timestamps.compact(moment)}"
    os.rename(settings.library_dir / document.slug, trash_folder)
    with closing(sqlite3.connect(settings.db_path, isolation_level=None)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("DELETE FROM documents WHERE id = ?", (document.id,))


def upload_page_as_the_previous_api(settings: Settings, document: Version2Document, page: Version2Page) -> None:
    """The page's scan written as a new file, then its row, which waits to be read."""
    for path, content in page.files.items():
        _write_as_the_previous_api(settings.library_dir / document.slug / path, content)
    with closing(sqlite3.connect(settings.db_path, isolation_level=None)) as connection:
        _insert_page(connection, document.id, page)


def _list_ocr_output_as_the_previous_api(folder: Path, key: str) -> list[Path]:
    candidates = [folder / "pages" / f"{key}.md", folder / "ocr" / f"{key}.json"]
    candidates += sorted((folder / "images").glob(f"{key}_*.jpg"))
    return [path for path in candidates if path.is_file()]


def _rename_under(trash_folder: Path, folder: Path, files: Sequence[Path]) -> None:
    for path in files:
        destination = trash_folder / path.relative_to(folder)
        destination.parent.mkdir(parents=True, exist_ok=True)
        os.rename(path, destination)


def read_version_2_page_rows(database_path: Path) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(database_path)) as connection:
        query = f"SELECT {VERSION_2_PAGE_COLUMNS} FROM pages ORDER BY id"  # noqa: S608 (names from this file's constant, no outside text)
        return connection.execute(query).fetchall()


def _encode_json(content: object) -> bytes:
    return (json.dumps(content, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _write_as_the_previous_api(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(content)
    os.chmod(temporary, _PREVIOUS_API_FILE_MODE)
    os.replace(temporary, path)


def _make_database(path: Path, documents: Sequence[Version2Document]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, isolation_level=None)) as connection:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.executescript(f"BEGIN IMMEDIATE; {VERSION_2_SCHEMA} PRAGMA user_version = 2; COMMIT;")
        for document in documents:
            _insert_document(connection, document)
            for page in document.pages:
                _insert_page(connection, document.id, page)


def _insert_document(connection: sqlite3.Connection, document: Version2Document) -> None:
    created_at = timestamps.iso(FIRST_CAPTURE)
    connection.execute(
        "INSERT INTO documents (id, slug, title, author, kind, notes, unwarp, created_at, updated_at, updated_ts)"
        " VALUES (?, ?, ?, ?, 'book', '', 0, ?, ?, ?)",
        (
            document.id,
            document.slug,
            document.title,
            document.author,
            created_at,
            created_at,
            FIRST_CAPTURE.timestamp(),
        ),
    )


def _insert_page(connection: sqlite3.Connection, document_id: str, page: Version2Page) -> None:
    uploaded_at = page.captured_at + _UPLOAD_DELAY
    ocr_output = page.ocr_output
    connection.execute(
        "INSERT INTO pages (id, document_id, key, scan_ext, session_id, seq, captured_at, captured_ts, uploaded_at,"
        " uploaded_ts, width, height, status, hint_number, rotation, detected_numbers, ocr)"
        " VALUES (?, ?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)",
        (
            page.id,
            document_id,
            page.key,
            page.scan_extension,
            timestamps.iso(page.captured_at),
            page.captured_at.timestamp(),
            timestamps.iso(uploaded_at),
            uploaded_at.timestamp(),
            page.width_pixels,
            page.height_pixels,
            page.status,
            page.rotation,
            json.dumps([] if ocr_output is None else list(ocr_output.detected_numbers)),
            None if ocr_output is None else json.dumps(ocr_output.summary),
        ),
    )
