"""The SQLite database: the creation of its schema, the in-place upgrade of a database made by an older api, and
whether a database stands at its path before it opens."""

from __future__ import annotations

import contextlib
import errno
import json
import os
import re
import shutil
import sqlite3
import tempfile
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from fastapi.testclient import TestClient

from scanmylib.adapters.filesystem.store import HardLinksUnavailable
from scanmylib.adapters.sqlite import database
from scanmylib.adapters.sqlite.database import SCHEMA_VERSION, Database, is_database_present
from scanmylib.app import create_app
from scanmylib.config import Settings
from scanmylib.devtools.fake_ocr import FakeOcrServer
from scanmylib.domain.pages import MAX_OCR_RETRIES
from support import AUTH, TOKEN
from version_2_library import VERSION_2_PAGE_COLUMNS, VERSION_2_SCHEMA

# The schema of version 1, as created by the api before manual page order (verbatim).
VERSION_1_SCHEMA = """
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
    -- computed by ordering.compute_layout:
    number           INTEGER,
    number_end       INTEGER,
    front_matter     INTEGER NOT NULL DEFAULT 0,
    number_source    TEXT,
    page_label       TEXT,
    duplicate_of     TEXT,
    in_document      INTEGER NOT NULL DEFAULT 0,
    position         INTEGER NOT NULL DEFAULT 0,
    UNIQUE (document_id, key)
);

CREATE INDEX pages_by_document ON pages (document_id, position);
CREATE INDEX pages_by_status ON pages (status, uploaded_ts);

CREATE TABLE sessions (
    id_hash            TEXT PRIMARY KEY,
    token_fingerprint  TEXT NOT NULL,
    created_at         TEXT NOT NULL,
    expires_ts         REAL NOT NULL
);
"""

DOCUMENT_ID = "6f1c0000-0000-4000-8000-000000000001"
#: What `PRAGMA synchronous` answers for FULL (https://www.sqlite.org/pragma.html#pragma_synchronous).
SQLITE_SYNCHRONOUS_FULL = 2
SESSION_ID = "5e550000-0000-4000-8000-000000000001"


class Version1Page(NamedTuple):
    id: str
    seq: int
    detected_numbers: list[str]
    manual_number: int | None
    number: int | None
    in_document: int
    position: int


VERSION_1_PAGES = [
    Version1Page("0a000000-0000-4000-8000-000000000000", 0, [], None, None, 1, 3),
    Version1Page("0a000000-0000-4000-8000-000000000001", 1, ["1"], None, 1, 1, 0),
    Version1Page("0a000000-0000-4000-8000-000000000002", 2, ["2"], None, 2, 1, 1),
    Version1Page("0a000000-0000-4000-8000-000000000003", 3, [], 3, 3, 1, 2),
]
TITLE_PAGE, PAGE_1, PAGE_2, PAGE_3 = (page.id for page in VERSION_1_PAGES)


def make_key(seq: int, page_id: str) -> str:
    return f"20261012-20000{seq}_{page_id[:8]}"


def make_version_1_database(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, isolation_level=None)) as connection:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.executescript(f"BEGIN IMMEDIATE; {VERSION_1_SCHEMA} PRAGMA user_version = 1; COMMIT;")
        layout = {
            "stats": {"pages": 4, "done": 4},
            "coverage": {"ranges": [[1, 3]], "unnumbered": 1},
            "cover_page_id": PAGE_1,
            "pages_in_document": 4,
        }
        connection.execute(
            "INSERT INTO documents (id, slug, title, author, kind, notes, unwarp, created_at, updated_at,"
            " updated_ts, layout) VALUES (?, 'sample-cafe-guide', 'Sample Café Guide', 'Jane Doe', 'book',"
            " '', 1, '2026-10-12T20:00:00+02:00', '2026-10-12T20:10:00+02:00', 1792000000.0, ?)",
            (DOCUMENT_ID, json.dumps(layout)),
        )
        ocr = {
            "engine": "paddleocr-vl-1.6",
            "model": "PaddleOCR-VL-1.6",
            "duration_s": 2.1,
            "at": "2026-10-12T20:05:00+02:00",
            "images": 0,
            "chars": 1200,
        }
        for page_id, seq, detected, manual, number, in_document, position in VERSION_1_PAGES:
            connection.execute(
                "INSERT INTO pages (id, document_id, key, scan_ext, session_id, seq, captured_at, captured_ts,"
                " uploaded_at, uploaded_ts, width, height, status, manual_number, detected_numbers, ocr,"
                " number, number_source, page_label, in_document, position)"
                " VALUES (?, ?, ?, 'jpg', ?, ?, ?, ?, ?, ?, 1200, 1600, 'done', ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    page_id,
                    DOCUMENT_ID,
                    make_key(seq, page_id),
                    SESSION_ID,
                    seq,
                    f"2026-10-12T20:00:0{seq}+02:00",
                    1792000000.0 + seq,
                    "2026-10-12T20:01:00+02:00",
                    1792000060.0 + seq,
                    manual,
                    json.dumps(detected),
                    json.dumps(ocr),
                    number,
                    None if number is None else ("manual" if manual else "detected"),
                    None if number is None else str(number),
                    in_document,
                    position,
                ),
            )


VERSION_2_DOCUMENT_ID = "6f2c0000-0000-4000-8000-000000000001"
READ_PAGE_ID = "0b000000-0000-4000-8000-000000000001"
QUEUED_PAGE_ID = "0b000000-0000-4000-8000-000000000002"
VERSION_2_DOCUMENT_COLUMNS = "id, slug, title, author, kind, notes, unwarp, created_at, updated_at, updated_ts, layout"
EARLIER_READING_ID = "7a000000-0000-4000-8000-000000000001"
CURRENT_READING_ID = "7a000000-0000-4000-8000-000000000002"
MISSING_READING_ID = "7a000000-0000-4000-8000-00000000ffff"
KEPT_AT = "2026-12-06T10:00:00+02:00"
READING_FILE_PATHS = ("ocr/page.json", "pages/page.md")
SHA256_OF_NO_BYTES = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def insert_version_2_rows(execute: Callable[[str, Sequence[object]], object]) -> None:
    layout = {
        "stats": {"pages": 2, "done": 1, "queued": 1},
        "coverage": {"ranges": [[7, 7]], "unnumbered": 0},
        "cover_page_id": READ_PAGE_ID,
        "pages_in_document": 1,
    }
    execute(
        "INSERT INTO documents (id, slug, title, author, kind, notes, unwarp, created_at, updated_at,"
        " updated_ts, layout) VALUES (?, 'example-book', 'Example Book', 'Jane Doe', 'book',"
        " 'Bought second-hand', 1, '2026-10-12T20:00:00+02:00', '2026-10-12T20:10:00+02:00', 1792000000.0, ?)",
        (VERSION_2_DOCUMENT_ID, json.dumps(layout)),
    )
    ocr = {
        "engine": "fake-ocr",
        "model": "FakeOCR",
        "duration_s": 2.1,
        "at": "2026-10-12T20:05:00+02:00",
        "images": 1,
        "chars": 1200,
    }
    execute(
        "INSERT INTO pages (id, document_id, key, scan_ext, session_id, seq, captured_at, captured_ts,"
        " uploaded_at, uploaded_ts, width, height, status, attempts, generation, rotation, excluded, hint_number,"
        " manual_number, detected_numbers, ocr, position, number, number_end, front_matter, number_source,"
        " page_label, in_document, placement, rank)"
        " VALUES (?, ?, '20261012-200001_0b000000', 'jpg', ?, 1, '2026-10-12T20:00:01+02:00', 1792000001.0,"
        " '2026-10-12T20:01:00+02:00', 1792000060.0, 1200, 1600, 'done', 0, 2, 90, 0, 6, 7, '[\"7\"]', ?, 7.5,"
        " 7, 8, 0, 'manual', '7', 1, 'position', 0)",
        (READ_PAGE_ID, VERSION_2_DOCUMENT_ID, SESSION_ID, json.dumps(ocr)),
    )
    execute(
        "INSERT INTO pages (id, document_id, key, scan_ext, captured_at, captured_ts, uploaded_at, uploaded_ts,"
        " width, height, status, error, attempts, excluded, rank)"
        " VALUES (?, ?, '20261012-200002_0b000000', 'png', '2026-10-12T20:00:02+02:00', 1792000002.0,"
        " '2026-10-12T20:01:01+02:00', 1792000061.0, 800, 600, 'queued', NULL, 1, 1, 1)",
        (QUEUED_PAGE_ID, VERSION_2_DOCUMENT_ID),
    )


def make_version_2_database(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, isolation_level=None)) as connection:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.executescript(f"BEGIN IMMEDIATE; {VERSION_2_SCHEMA} PRAGMA user_version = 2; COMMIT;")
        insert_version_2_rows(connection.execute)


# The schema of version 3, as created by the api before the re-read requests (verbatim).
VERSION_3_SCHEMA = """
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
    -- null until the page's scan is in the store:
    scan_sha256      TEXT,
    scan_size_bytes  INTEGER,
    -- the page's current reading, null until one is in the store:
    reading_id       TEXT REFERENCES readings(id) ON DELETE SET NULL,
    UNIQUE (document_id, key)
);

CREATE INDEX pages_by_document ON pages (document_id, rank);
CREATE INDEX pages_by_status ON pages (status, uploaded_ts);
CREATE INDEX pages_by_reading ON pages (reading_id);

-- One OCR result of a page, whose files the store keeps and which never changes once written.
CREATE TABLE readings (
    id                       TEXT PRIMARY KEY,
    page_id                  TEXT NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
    -- what the result declares of its engine, each null when it declares none:
    engine_name              TEXT,
    engine_model             TEXT,
    engine_pipeline_version  TEXT,
    -- the page's rotation when it was read, null when unknown:
    rotation                 INTEGER CHECK (rotation IN (0, 90, 180, 270)),
    detected_numbers         TEXT NOT NULL DEFAULT '[]',
    summary                  TEXT,
    created_at               TEXT NOT NULL,
    created_ts               REAL NOT NULL
);

CREATE INDEX readings_by_page ON readings (page_id);

CREATE TABLE reading_files (
    reading_id  TEXT NOT NULL REFERENCES readings(id) ON DELETE CASCADE,
    -- relative to the reading's folder in the store:
    path        TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    size_bytes  INTEGER NOT NULL,
    PRIMARY KEY (reading_id, path)
);

CREATE TABLE sessions (
    id_hash            TEXT PRIMARY KEY,
    token_fingerprint  TEXT NOT NULL,
    created_at         TEXT NOT NULL,
    expires_ts         REAL NOT NULL
);
"""

VERSION_3_DOCUMENT_ID = "6f3c0000-0000-4000-8000-000000000001"
VERSION_3_PAGE_COLUMNS = "id, status, error, attempts, generation, rotation, reading_id, uploaded_ts"
FAILED_READING_ERROR = "The engine stopped before the end of this page."


class Version3Page(NamedTuple):
    id: str
    status: str
    error: str | None
    attempts: int
    rotation: int
    reading_id: str | None
    reading_rotation: int | None
    uploaded_ts: float


def make_version_3_page(
    number: int,
    status: str,
    *,
    rotation: int,
    reading_rotation: int | None,
    is_read: bool = True,
    attempts: int = 0,
    error: str | None = None,
) -> Version3Page:
    return Version3Page(
        id=f"0c000000-0000-4000-8000-{number:012d}",
        status=status,
        error=error,
        attempts=attempts,
        rotation=rotation,
        reading_id=f"7c000000-0000-4000-8000-{number:012d}" if is_read else None,
        reading_rotation=reading_rotation,
        uploaded_ts=1792000060.0 + number,
    )


QUEUED_TO_BE_READ_AGAIN = make_version_3_page(1, "queued", rotation=90, reading_rotation=90, attempts=1)
BEING_READ_AGAIN = make_version_3_page(2, "processing", rotation=0, reading_rotation=0)
FAILED_TO_BE_READ_AGAIN = make_version_3_page(
    3, "error", rotation=180, reading_rotation=180, attempts=MAX_OCR_RETRIES + 1, error=FAILED_READING_ERROR
)
QUEUED_AFTER_ITS_ROTATION_CHANGED = make_version_3_page(4, "queued", rotation=270, reading_rotation=0)
QUEUED_WITH_A_READING_OF_UNKNOWN_ROTATION = make_version_3_page(5, "queued", rotation=0, reading_rotation=None)
QUEUED_NEVER_READ = make_version_3_page(6, "queued", rotation=0, reading_rotation=None, is_read=False)
VERSION_3_PAGES = [
    QUEUED_TO_BE_READ_AGAIN,
    BEING_READ_AGAIN,
    FAILED_TO_BE_READ_AGAIN,
    QUEUED_AFTER_ITS_ROTATION_CHANGED,
    QUEUED_WITH_A_READING_OF_UNKNOWN_ROTATION,
    QUEUED_NEVER_READ,
]
PAGES_READ_AGAIN = [QUEUED_TO_BE_READ_AGAIN, BEING_READ_AGAIN, FAILED_TO_BE_READ_AGAIN]
VERSION_3_READING_COUNT = len([page for page in VERSION_3_PAGES if page.reading_id is not None])
PAGES_NOT_READ_AGAIN = [
    QUEUED_AFTER_ITS_ROTATION_CHANGED,
    QUEUED_WITH_A_READING_OF_UNKNOWN_ROTATION,
    QUEUED_NEVER_READ,
]


# The schema of version 5, as created by the api before the settings of the readings: that of version 3, with the
# re-read requests and the journal of the readings (verbatim).
VERSION_5_SCHEMA = (
    VERSION_3_SCHEMA
    + """
-- A read page's request to be read again: the page stays read, and in its book, until its new reading lands, which
-- deletes the request.
CREATE TABLE rereads (
    page_id       TEXT PRIMARY KEY REFERENCES pages(id) ON DELETE CASCADE,
    state         TEXT NOT NULL CHECK (state IN ('waiting', 'reading', 'failed')),
    attempts      INTEGER NOT NULL DEFAULT 0,
    error         TEXT,
    -- orders the waiting requests:
    requested_ts  REAL NOT NULL
);

CREATE INDEX rereads_by_state ON rereads (state, requested_ts);

-- The journal of the pages' readings: one line for each change of a page's current reading, whose id orders the lines.
-- Its cause is not checked, so that a new cause needs no rebuild of the table.
CREATE TABLE reading_changes (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    page_id          TEXT NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
    from_reading_id  TEXT REFERENCES readings(id) ON DELETE CASCADE,
    to_reading_id    TEXT NOT NULL REFERENCES readings(id) ON DELETE CASCADE,
    cause            TEXT NOT NULL,
    changed_at       TEXT NOT NULL,
    changed_ts       REAL NOT NULL
);

CREATE INDEX reading_changes_by_page ON reading_changes (page_id, id);
CREATE INDEX reading_changes_by_from_reading ON reading_changes (from_reading_id);
CREATE INDEX reading_changes_by_to_reading ON reading_changes (to_reading_id);
"""
)
# The schema of version 6, as the api upgraded version 5 before the pages could be kept: the settings of the readings
# added to it (verbatim).
VERSION_6_SCHEMA = (
    VERSION_5_SCHEMA
    + """
ALTER TABLE readings ADD COLUMN unwarp INTEGER CHECK (unwarp IN (0, 1));
ALTER TABLE readings ADD COLUMN detect_orientation INTEGER CHECK (detect_orientation IN (0, 1));
ALTER TABLE readings ADD COLUMN max_side_pixels INTEGER CHECK (max_side_pixels > 0)
    CHECK ((unwarp IS NULL) = (max_side_pixels IS NULL))
    CHECK ((detect_orientation IS NULL) = (max_side_pixels IS NULL));
"""
)
# The schema of version 7, as the api upgraded version 6 before the re-reads of whole books: the kept state of the
# pages added to it (verbatim).
VERSION_7_SCHEMA = (
    VERSION_6_SCHEMA
    + """
ALTER TABLE pages ADD COLUMN kept_at TEXT;
ALTER TABLE pages ADD COLUMN kept_reading_id TEXT REFERENCES readings(id)
    CHECK ((kept_at IS NULL) = (kept_reading_id IS NULL));
CREATE INDEX pages_by_kept_reading ON pages (kept_reading_id);
"""
)
VERSION_7_REREAD_REQUEST = (BEING_READ_AGAIN.id, "waiting", 1, None, 1792000400.0)
VERSION_5_READING_COLUMNS = (
    "id, page_id, engine_name, engine_model, engine_pipeline_version, rotation, detected_numbers, summary,"
    " created_at, created_ts"
)


def make_version_3_database(path: Path) -> None:
    make_database_with_the_version_3_rows(path, VERSION_3_SCHEMA, 3)


def make_version_5_database(path: Path) -> None:
    make_database_with_the_version_3_rows(path, VERSION_5_SCHEMA, 5)


def make_version_6_database(path: Path) -> None:
    make_database_with_the_version_3_rows(path, VERSION_6_SCHEMA, 6)


def make_version_7_database(path: Path) -> None:
    make_database_with_the_version_3_rows(path, VERSION_7_SCHEMA, 7)
    with closing(sqlite3.connect(path, isolation_level=None)) as connection:
        connection.execute(
            "INSERT INTO rereads (page_id, state, attempts, error, requested_ts) VALUES (?, ?, ?, ?, ?)",
            VERSION_7_REREAD_REQUEST,
        )


def make_database_with_the_version_3_rows(path: Path, schema: str, version: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, isolation_level=None)) as connection:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.executescript(f"BEGIN IMMEDIATE; {schema} PRAGMA user_version = {version}; COMMIT;")
        connection.execute(
            "INSERT INTO documents (id, slug, title, author, kind, created_at, updated_at, updated_ts)"
            " VALUES (?, 'example-book', 'Example Book', 'Jane Doe', 'book', '2026-10-12T20:00:00+02:00',"
            " '2026-10-12T20:10:00+02:00', 1792000000.0)",
            (VERSION_3_DOCUMENT_ID,),
        )
        for seq, page in enumerate(VERSION_3_PAGES):
            connection.execute(
                "INSERT INTO pages (id, document_id, key, scan_ext, seq, captured_at, captured_ts, uploaded_at,"
                " uploaded_ts, width, height, status, error, attempts, generation, rotation, rank, reading_id)"
                " VALUES (?, ?, ?, 'jpg', ?, '2026-10-12T20:00:00+02:00', 1792000000.0, '2026-10-12T20:01:00+02:00',"
                " ?, 1200, 1600, ?, ?, ?, 1, ?, ?, ?)",
                (
                    page.id,
                    VERSION_3_DOCUMENT_ID,
                    make_key(seq, page.id),
                    seq,
                    page.uploaded_ts,
                    page.status,
                    page.error,
                    page.attempts,
                    page.rotation,
                    seq,
                    page.reading_id,
                ),
            )
            if page.reading_id is not None:
                connection.execute(
                    "INSERT INTO readings (id, page_id, engine_name, engine_model, engine_pipeline_version, rotation,"
                    " created_at, created_ts) VALUES (?, ?, 'fake-ocr', 'FakeOCR', '1', ?,"
                    " '2026-10-12T20:05:00+02:00', 1792000300.0)",
                    (page.reading_id, page.id, page.reading_rotation),
                )


def read_reread_requests(path: Path) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute(
            "SELECT page_id, state, attempts, error, requested_ts FROM rereads ORDER BY page_id"
        ).fetchall()


def read_reread_request_links(path: Path) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute("SELECT page_id, document_reread_id FROM rereads ORDER BY page_id").fetchall()


def read_rows(path: Path, table: str, columns: str) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(path)) as connection:
        query = f"SELECT {columns} FROM {table} ORDER BY id"  # noqa: S608 (names from this file's constants, no outside text)
        return connection.execute(query).fetchall()


def count_rows(path: Path, table: str) -> int:
    with closing(sqlite3.connect(path)) as connection:
        query = f"SELECT COUNT(*) FROM {table}"  # noqa: S608 (names from this file's constants, no outside text)
        row_count: int = connection.execute(query).fetchone()[0]
        return row_count


def insert_reading(database: Database, reading_id: str, page_id: str) -> None:
    database.execute(
        "INSERT INTO readings (id, page_id, created_at, created_ts) VALUES (?, ?, ?, ?)",
        (reading_id, page_id, "2026-10-12T20:05:00+02:00", 1792000300.0),
    )
    for path in READING_FILE_PATHS:
        database.execute(
            "INSERT INTO reading_files (reading_id, path, sha256, size_bytes) VALUES (?, ?, ?, 0)",
            (reading_id, path, SHA256_OF_NO_BYTES),
        )


def list_ids(database: Database, table: str, id_column: str = "id") -> list[str]:
    query = f"SELECT DISTINCT {id_column} FROM {table} ORDER BY 1"  # noqa: S608 (names from this file's constants, no outside text)
    return [row[0] for row in database.all(query)]


def open_a_new_database(path: Path) -> Database:
    opened = Database(path)
    insert_version_2_rows(opened.execute)
    return opened


def open_a_database_upgraded_from_version_2(path: Path) -> Database:
    make_version_2_database(path)
    return Database(path)


def read_user_version(path: Path) -> int:
    with closing(sqlite3.connect(path)) as connection:
        version: int = connection.execute("PRAGMA user_version").fetchone()[0]
        return version


def read_columns_indexes_and_foreign_keys(path: Path) -> dict[str, tuple[set[tuple[object, ...]], ...]]:
    with closing(sqlite3.connect(path)) as connection:
        tables = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        return {
            table: (
                {row[1:] for row in connection.execute(f"PRAGMA table_info({table})")},
                {
                    (
                        index[1],
                        index[2],
                        tuple(column[2] for column in connection.execute(f"PRAGMA index_info({index[1]})")),
                    )
                    for index in connection.execute(f"PRAGMA index_list({table})")
                },
                {row[2:] for row in connection.execute(f"PRAGMA foreign_key_list({table})")},
            )
            for table in tables
        }


class UpgradedDatabase(NamedTuple):
    path: Path
    fresh_path: Path
    backup_path: Path


class UpgradedFromVersion2(NamedTuple):
    path: Path
    fresh_path: Path
    backup_path: Path
    page_rows_before: list[tuple[object, ...]]
    document_rows_before: list[tuple[object, ...]]


class UpgradedFromVersion3(NamedTuple):
    path: Path
    fresh_path: Path
    backup_path: Path
    page_rows_before: list[tuple[object, ...]]


class UpgradedFromVersion5(NamedTuple):
    path: Path
    fresh_path: Path
    backup_path: Path
    reading_rows_before: list[tuple[object, ...]]


class UpgradedFromVersion6(NamedTuple):
    path: Path
    fresh_path: Path
    backup_path: Path
    page_rows_before: list[tuple[object, ...]]


class UpgradedFromVersion7(NamedTuple):
    path: Path
    fresh_path: Path
    backup_path: Path
    reread_requests_before: list[tuple[object, ...]]


class Opening(NamedTuple):
    path: Path
    schema_version: int
    open_the_database: Callable[[], object]


def read_page_rows(path: Path) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute(
            "SELECT id, seq, detected_numbers, manual_number, number, in_document, rank, position, placement"
            " FROM pages ORDER BY id"
        ).fetchall()


def read_document_titles(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as connection:
        return [row[0] for row in connection.execute("SELECT title FROM documents")]


def read_page_ids_and_positions(path: Path) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute("SELECT id, position FROM pages ORDER BY id").fetchall()


def read_page_columns(path: Path) -> set[str]:
    with closing(sqlite3.connect(path)) as connection:
        return {row[1] for row in connection.execute("PRAGMA table_info(pages)")}


def write_schema_version(path: Path, version: int) -> None:
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(f"PRAGMA user_version = {version}")


class RefusedStart(NamedTuple):
    start_the_api: Callable[[], object]
    database_path: Path
    database_before: bytes


def refuse_every_hard_link(source: object, destination: object, **options: object) -> None:
    raise OSError(errno.EPERM, os.strerror(errno.EPERM))


class Reordered(NamedTuple):
    status_code: int
    text: str


class ApiRun(NamedTuple):
    document: dict[str, Any]
    reordered: Reordered
    markdown: str
    schema_version: int


@pytest.fixture(scope="module")
def api_on_a_version_1_database(tmp_path_factory: pytest.TempPathFactory, request: pytest.FixtureRequest) -> ApiRun:
    # The settings of conftest.py, whose fixtures serve a single test. Unix socket paths are limited to ~107 bytes,
    # which pytest's temporary paths can exceed.
    socket_dir = Path(tempfile.mkdtemp(prefix="sml-", dir="/tmp"))
    request.addfinalizer(lambda: shutil.rmtree(socket_dir, ignore_errors=True))
    state_root = tmp_path_factory.mktemp("api")
    settings = Settings(
        library_dir=state_root / "library",
        library_host_path="/home/user/Documents/ScanMyLib",
        state_dir=state_root / "state",
        ocr_socket=socket_dir / "ocr.sock",
        public_url="http://192.168.1.10:8765",
        apk_path=state_root / "app" / "scanmylib.apk",
        web_dir=state_root / "web",
        token=TOKEN,
        assemble_delay_s=0.05,
        ocr_retry_max_s=0.2,
    )
    fake_ocr = FakeOcrServer(settings.ocr_socket)
    request.addfinalizer(fake_ocr.stop)
    fake_ocr.start()
    make_version_1_database(settings.db_path)
    with TestClient(create_app(settings)) as client:
        document: dict[str, Any] = client.get(f"/api/documents/{DOCUMENT_ID}", headers=AUTH).json()
        order = {"page_ids": [PAGE_1, TITLE_PAGE, PAGE_2, PAGE_3]}
        response = client.put(f"/api/documents/{DOCUMENT_ID}/order", json=order, headers=AUTH)
        reordered = Reordered(status_code=response.status_code, text=response.text)
        markdown = client.get(f"/api/documents/{DOCUMENT_ID}/markdown", headers=AUTH).text
    return ApiRun(
        document=document, reordered=reordered, markdown=markdown, schema_version=read_user_version(settings.db_path)
    )


class TestTheSqliteDatabase:
    class TestTheDatabaseConstructor:
        class TestWhenADatabaseIsOpened:
            @pytest.fixture
            def synchronous_settings(self, tmp_path: Path) -> list[int]:
                with closing(Database(tmp_path / "scanmylib.db")) as opened:
                    return [row[0] for row in opened.all("PRAGMA synchronous")]

            def test_should_sync_each_commit_to_the_disk_so_that_a_received_page_survives_a_power_loss(
                self, synchronous_settings: list[int]
            ) -> None:
                assert synchronous_settings == [SQLITE_SYNCHRONOUS_FULL]

        class TestWhenTheFileHoldsAVersion1Database:
            @pytest.fixture
            def upgraded_database(self, tmp_path: Path) -> UpgradedDatabase:
                path = tmp_path / "scanmylib.db"
                make_version_1_database(path)
                Database(path).close()
                fresh_path = tmp_path / "fresh.db"
                Database(fresh_path).close()
                return UpgradedDatabase(path=path, fresh_path=fresh_path, backup_path=tmp_path / "scanmylib.db.v1.bak")

            def test_should_bring_it_to_the_current_schema_version_8(self, upgraded_database: UpgradedDatabase) -> None:
                assert read_user_version(upgraded_database.path) == SCHEMA_VERSION == 8

            def test_should_give_it_the_schema_of_a_new_database(self, upgraded_database: UpgradedDatabase) -> None:
                assert read_columns_indexes_and_foreign_keys(
                    upgraded_database.path
                ) == read_columns_indexes_and_foreign_keys(upgraded_database.fresh_path)

            def test_should_keep_the_pages_with_their_position_as_their_rank_and_no_place_chosen_by_the_user(
                self, upgraded_database: UpgradedDatabase
            ) -> None:
                assert read_page_rows(upgraded_database.path) == [
                    (page_id, seq, json.dumps(detected), manual, number, in_document, rank, None, None)
                    for page_id, seq, detected, manual, number, in_document, rank in VERSION_1_PAGES
                ]

            def test_should_keep_the_documents(self, upgraded_database: UpgradedDatabase) -> None:
                assert read_document_titles(upgraded_database.path) == ["Sample Café Guide"]

            def test_should_keep_a_copy_of_the_version_1_database_for_the_previous_api_version(
                self, upgraded_database: UpgradedDatabase
            ) -> None:
                assert read_user_version(upgraded_database.backup_path) == 1

            def test_should_keep_the_pages_of_the_copy_as_they_were(self, upgraded_database: UpgradedDatabase) -> None:
                positions = read_page_ids_and_positions(upgraded_database.backup_path)
                assert positions == [(page.id, page.position) for page in VERSION_1_PAGES]

            class TestWhenTheUpgradedDatabaseIsOpenedAgain:
                @pytest.fixture(autouse=True)
                def reopen(self, upgraded_database: UpgradedDatabase) -> None:
                    upgraded_database.backup_path.unlink()
                    Database(upgraded_database.path).close()

                def test_should_make_no_copy_since_it_is_up_to_date(self, upgraded_database: UpgradedDatabase) -> None:
                    assert not upgraded_database.backup_path.exists()

        class TestWhenTheFileHoldsAVersion2Database:
            @pytest.fixture
            def upgraded_database(self, tmp_path: Path) -> UpgradedFromVersion2:
                path = tmp_path / "scanmylib.db"
                make_version_2_database(path)
                page_rows_before = read_rows(path, "pages", VERSION_2_PAGE_COLUMNS)
                document_rows_before = read_rows(path, "documents", VERSION_2_DOCUMENT_COLUMNS)
                Database(path).close()
                fresh_path = tmp_path / "fresh.db"
                Database(fresh_path).close()
                return UpgradedFromVersion2(
                    path=path,
                    fresh_path=fresh_path,
                    backup_path=tmp_path / "scanmylib.db.v2.bak",
                    page_rows_before=page_rows_before,
                    document_rows_before=document_rows_before,
                )

            def test_should_bring_it_to_the_current_schema_version_8(
                self, upgraded_database: UpgradedFromVersion2
            ) -> None:
                assert read_user_version(upgraded_database.path) == SCHEMA_VERSION == 8

            def test_should_give_it_the_schema_of_a_new_database(self, upgraded_database: UpgradedFromVersion2) -> None:
                assert read_columns_indexes_and_foreign_keys(
                    upgraded_database.path
                ) == read_columns_indexes_and_foreign_keys(upgraded_database.fresh_path)

            def test_should_keep_every_page_as_it_was(self, upgraded_database: UpgradedFromVersion2) -> None:
                page_rows = read_rows(upgraded_database.path, "pages", VERSION_2_PAGE_COLUMNS)
                assert (len(page_rows), page_rows) == (2, upgraded_database.page_rows_before)

            def test_should_keep_every_document_as_it_was(self, upgraded_database: UpgradedFromVersion2) -> None:
                document_rows = read_rows(upgraded_database.path, "documents", VERSION_2_DOCUMENT_COLUMNS)
                assert (len(document_rows), document_rows) == (1, upgraded_database.document_rows_before)

            def test_should_record_no_scan_and_no_current_reading_since_the_upgrade_moves_no_file_into_the_store(
                self, upgraded_database: UpgradedFromVersion2
            ) -> None:
                records = read_rows(upgraded_database.path, "pages", "id, scan_sha256, scan_size_bytes, reading_id")
                assert records == [(READ_PAGE_ID, None, None, None), (QUEUED_PAGE_ID, None, None, None)]

            def test_should_hold_no_reading_yet(self, upgraded_database: UpgradedFromVersion2) -> None:
                reading_count = count_rows(upgraded_database.path, "readings")
                reading_file_count = count_rows(upgraded_database.path, "reading_files")
                assert (reading_count, reading_file_count) == (0, 0)

            def test_should_keep_a_copy_of_the_version_2_database_for_the_previous_api_version(
                self, upgraded_database: UpgradedFromVersion2
            ) -> None:
                assert read_user_version(upgraded_database.backup_path) == 2

            def test_should_keep_the_pages_of_the_copy_as_they_were(
                self, upgraded_database: UpgradedFromVersion2
            ) -> None:
                page_rows = read_rows(upgraded_database.backup_path, "pages", VERSION_2_PAGE_COLUMNS)
                assert page_rows == upgraded_database.page_rows_before

            def test_should_leave_the_copy_without_the_columns_of_the_store_which_the_previous_api_version_ignores(
                self, upgraded_database: UpgradedFromVersion2
            ) -> None:
                assert read_page_columns(upgraded_database.backup_path).isdisjoint(
                    {"scan_sha256", "scan_size_bytes", "reading_id"}
                )

        class TestWhenTheFileHoldsAVersion3Database:
            @pytest.fixture
            def upgraded_database(self, tmp_path: Path) -> UpgradedFromVersion3:
                path = tmp_path / "scanmylib.db"
                make_version_3_database(path)
                page_rows_before = read_rows(path, "pages", VERSION_3_PAGE_COLUMNS)
                Database(path).close()
                fresh_path = tmp_path / "fresh.db"
                Database(fresh_path).close()
                return UpgradedFromVersion3(
                    path=path,
                    fresh_path=fresh_path,
                    backup_path=tmp_path / "scanmylib.db.v3.bak",
                    page_rows_before=page_rows_before,
                )

            def test_should_bring_it_to_the_current_schema_version_8(
                self, upgraded_database: UpgradedFromVersion3
            ) -> None:
                assert read_user_version(upgraded_database.path) == SCHEMA_VERSION == 8

            def test_should_give_it_the_schema_of_a_new_database(self, upgraded_database: UpgradedFromVersion3) -> None:
                assert read_columns_indexes_and_foreign_keys(
                    upgraded_database.path
                ) == read_columns_indexes_and_foreign_keys(upgraded_database.fresh_path)

            def test_should_make_a_waiting_re_read_of_each_page_queued_or_being_read_again_under_its_own_rotation(
                self, upgraded_database: UpgradedFromVersion3
            ) -> None:
                requests = read_reread_requests(upgraded_database.path)
                waiting_requests = [request for request in requests if request[1] == "waiting"]
                assert waiting_requests == [
                    (page.id, "waiting", page.attempts, None, page.uploaded_ts)
                    for page in (QUEUED_TO_BE_READ_AGAIN, BEING_READ_AGAIN)
                ]

            def test_should_make_a_failed_re_read_that_keeps_the_error_and_the_attempts_of_a_page_that_failed(
                self, upgraded_database: UpgradedFromVersion3
            ) -> None:
                requests = read_reread_requests(upgraded_database.path)
                failed_requests = [request for request in requests if request[1] == "failed"]
                page = FAILED_TO_BE_READ_AGAIN
                assert failed_requests == [(page.id, "failed", page.attempts, FAILED_READING_ERROR, page.uploaded_ts)]

            def test_should_put_the_pages_read_again_back_in_their_book_as_read_with_their_current_reading(
                self, upgraded_database: UpgradedFromVersion3
            ) -> None:
                page_rows = read_rows(upgraded_database.path, "pages", VERSION_3_PAGE_COLUMNS)
                read_again_ids = {page.id for page in PAGES_READ_AGAIN}
                assert [row for row in page_rows if row[0] in read_again_ids] == [
                    (page.id, "done", None, 0, 1, page.rotation, page.reading_id, page.uploaded_ts)
                    for page in PAGES_READ_AGAIN
                ]

            def test_should_leave_a_page_queued_by_a_rotation_by_an_unknown_one_or_never_read_as_it_was(
                self, upgraded_database: UpgradedFromVersion3
            ) -> None:
                page_rows = read_rows(upgraded_database.path, "pages", VERSION_3_PAGE_COLUMNS)
                other_ids = {page.id for page in PAGES_NOT_READ_AGAIN}
                rows_before = [row for row in upgraded_database.page_rows_before if row[0] in other_ids]
                assert (len(rows_before), [row for row in page_rows if row[0] in other_ids]) == (3, rows_before)

            def test_should_write_no_journal_line_for_the_readings_the_pages_had_since_it_would_invent_their_cause(
                self, upgraded_database: UpgradedFromVersion3
            ) -> None:
                reading_count = count_rows(upgraded_database.path, "readings")
                line_count = count_rows(upgraded_database.path, "reading_changes")
                assert (reading_count > 0, line_count) == (True, 0)

            def test_should_keep_a_copy_of_the_version_3_database_for_the_previous_api_version(
                self, upgraded_database: UpgradedFromVersion3
            ) -> None:
                assert read_user_version(upgraded_database.backup_path) == 3

            def test_should_keep_the_pages_of_the_copy_as_the_previous_api_version_left_them(
                self, upgraded_database: UpgradedFromVersion3
            ) -> None:
                page_rows = read_rows(upgraded_database.backup_path, "pages", VERSION_3_PAGE_COLUMNS)
                assert page_rows == upgraded_database.page_rows_before

        class TestWhenTheFileHoldsAVersion5Database:
            @pytest.fixture
            def upgraded_database(self, tmp_path: Path) -> UpgradedFromVersion5:
                path = tmp_path / "scanmylib.db"
                make_version_5_database(path)
                reading_rows_before = read_rows(path, "readings", VERSION_5_READING_COLUMNS)
                Database(path).close()
                fresh_path = tmp_path / "fresh.db"
                Database(fresh_path).close()
                return UpgradedFromVersion5(
                    path=path,
                    fresh_path=fresh_path,
                    backup_path=tmp_path / "scanmylib.db.v5.bak",
                    reading_rows_before=reading_rows_before,
                )

            def test_should_bring_it_to_the_current_schema_version_8(
                self, upgraded_database: UpgradedFromVersion5
            ) -> None:
                assert read_user_version(upgraded_database.path) == SCHEMA_VERSION == 8

            def test_should_give_it_the_schema_of_a_new_database(self, upgraded_database: UpgradedFromVersion5) -> None:
                assert read_columns_indexes_and_foreign_keys(
                    upgraded_database.path
                ) == read_columns_indexes_and_foreign_keys(upgraded_database.fresh_path)

            def test_should_keep_every_reading_as_it_was(self, upgraded_database: UpgradedFromVersion5) -> None:
                reading_rows = read_rows(upgraded_database.path, "readings", VERSION_5_READING_COLUMNS)
                assert (len(reading_rows), reading_rows) == (
                    VERSION_3_READING_COUNT,
                    upgraded_database.reading_rows_before,
                )

            def test_should_record_no_settings_for_any_reading_since_none_were_recorded_and_a_default_would_invent_them(
                self, upgraded_database: UpgradedFromVersion5
            ) -> None:
                settings = read_rows(upgraded_database.path, "readings", "unwarp, detect_orientation, max_side_pixels")
                assert (len(settings), set(settings)) == (VERSION_3_READING_COUNT, {(None, None, None)})

            def test_should_keep_a_copy_of_the_version_5_database_for_the_previous_api_version(
                self, upgraded_database: UpgradedFromVersion5
            ) -> None:
                assert read_user_version(upgraded_database.backup_path) == 5

        class TestWhenTheFileHoldsAVersion6Database:
            @pytest.fixture
            def upgraded_database(self, tmp_path: Path) -> UpgradedFromVersion6:
                path = tmp_path / "scanmylib.db"
                make_version_6_database(path)
                page_rows_before = read_rows(path, "pages", VERSION_3_PAGE_COLUMNS)
                Database(path).close()
                fresh_path = tmp_path / "fresh.db"
                Database(fresh_path).close()
                return UpgradedFromVersion6(
                    path=path,
                    fresh_path=fresh_path,
                    backup_path=tmp_path / "scanmylib.db.v6.bak",
                    page_rows_before=page_rows_before,
                )

            def test_should_bring_it_to_the_current_schema_version_8(
                self, upgraded_database: UpgradedFromVersion6
            ) -> None:
                assert read_user_version(upgraded_database.path) == SCHEMA_VERSION == 8

            def test_should_give_it_the_schema_of_a_new_database(self, upgraded_database: UpgradedFromVersion6) -> None:
                assert read_columns_indexes_and_foreign_keys(
                    upgraded_database.path
                ) == read_columns_indexes_and_foreign_keys(upgraded_database.fresh_path)

            def test_should_keep_every_page_as_it_was(self, upgraded_database: UpgradedFromVersion6) -> None:
                page_rows = read_rows(upgraded_database.path, "pages", VERSION_3_PAGE_COLUMNS)
                assert (len(page_rows), page_rows) == (len(VERSION_3_PAGES), upgraded_database.page_rows_before)

            def test_should_keep_no_page_since_no_owner_chose_a_reading_before(
                self, upgraded_database: UpgradedFromVersion6
            ) -> None:
                kept_states = read_rows(upgraded_database.path, "pages", "kept_at, kept_reading_id")
                assert (len(kept_states), set(kept_states)) == (len(VERSION_3_PAGES), {(None, None)})

            def test_should_keep_a_copy_of_the_version_6_database_for_the_previous_api_version(
                self, upgraded_database: UpgradedFromVersion6
            ) -> None:
                assert read_user_version(upgraded_database.backup_path) == 6

        class TestWhenTheFileHoldsAVersion7Database:
            @pytest.fixture
            def upgraded_database(self, tmp_path: Path) -> UpgradedFromVersion7:
                path = tmp_path / "scanmylib.db"
                make_version_7_database(path)
                reread_requests_before = read_reread_requests(path)
                Database(path).close()
                fresh_path = tmp_path / "fresh.db"
                Database(fresh_path).close()
                return UpgradedFromVersion7(
                    path=path,
                    fresh_path=fresh_path,
                    backup_path=tmp_path / "scanmylib.db.v7.bak",
                    reread_requests_before=reread_requests_before,
                )

            def test_should_bring_it_to_the_current_schema_version_8(
                self, upgraded_database: UpgradedFromVersion7
            ) -> None:
                assert read_user_version(upgraded_database.path) == SCHEMA_VERSION == 8

            def test_should_give_it_the_schema_of_a_new_database(self, upgraded_database: UpgradedFromVersion7) -> None:
                assert read_columns_indexes_and_foreign_keys(
                    upgraded_database.path
                ) == read_columns_indexes_and_foreign_keys(upgraded_database.fresh_path)

            def test_should_keep_every_re_read_request_as_it_was(self, upgraded_database: UpgradedFromVersion7) -> None:
                assert (
                    read_reread_requests(upgraded_database.path)
                    == upgraded_database.reread_requests_before
                    == [VERSION_7_REREAD_REQUEST]
                )

            def test_should_leave_each_request_a_page_s_own_since_no_book_was_re_read_before(
                self, upgraded_database: UpgradedFromVersion7
            ) -> None:
                assert read_reread_request_links(upgraded_database.path) == [(BEING_READ_AGAIN.id, None)]

            def test_should_hold_no_book_re_read_and_no_restore_point_yet(
                self, upgraded_database: UpgradedFromVersion7
            ) -> None:
                assert (
                    count_rows(upgraded_database.path, "document_rereads"),
                    count_rows(upgraded_database.path, "restore_points"),
                    count_rows(upgraded_database.path, "restore_point_pages"),
                ) == (0, 0, 0)

            def test_should_keep_a_copy_of_the_version_7_database_for_the_previous_api_version(
                self, upgraded_database: UpgradedFromVersion7
            ) -> None:
                assert read_user_version(upgraded_database.backup_path) == 7

        class TestWhenTheUpgradeFails:
            @pytest.fixture
            def opening(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Opening:
                path = tmp_path / "scanmylib.db"
                make_version_1_database(path)
                failing_upgrade = "ALTER TABLE pages RENAME COLUMN position TO rank; ALTER TABLE nothing ADD COLUMN x;"
                monkeypatch.setitem(database._UPGRADES, 1, failing_upgrade)
                return Opening(path=path, schema_version=1, open_the_database=lambda: Database(path))

            def test_should_raise_the_error_of_sqlite(self, opening: Opening) -> None:
                with pytest.raises(sqlite3.OperationalError, match="nothing"):
                    opening.open_the_database()

            class TestWhenTheFailedUpgradeIsOver:
                @pytest.fixture(autouse=True)
                def fail_to_open(self, opening: Opening) -> None:
                    with contextlib.suppress(sqlite3.OperationalError):
                        opening.open_the_database()

                def test_should_leave_the_schema_version_at_1(self, opening: Opening) -> None:
                    assert read_user_version(opening.path) == 1

                def test_should_leave_the_columns_as_they_were_since_the_upgrade_is_one_transaction(
                    self, opening: Opening
                ) -> None:
                    columns = read_page_columns(opening.path)
                    assert ("position" in columns, "rank" in columns) == (True, False)

        class TestWhenTheFileHoldsAnUnknownSchemaVersion:
            @pytest.fixture(params=[SCHEMA_VERSION + 1, -1], ids=["a newer version", "a negative version"])
            def opening(self, request: pytest.FixtureRequest, tmp_path: Path) -> Opening:
                path = tmp_path / "scanmylib.db"
                version: int = request.param
                write_schema_version(path, version)
                return Opening(path=path, schema_version=version, open_the_database=lambda: Database(path))

            def test_should_refuse_it(self, opening: Opening) -> None:
                with pytest.raises(RuntimeError, match=f"unsupported database schema version {opening.schema_version}"):
                    opening.open_the_database()

            class TestWhenTheRefusalIsOver:
                @pytest.fixture(autouse=True)
                def fail_to_open(self, opening: Opening) -> None:
                    with contextlib.suppress(RuntimeError):
                        opening.open_the_database()

                def test_should_leave_the_schema_version_as_it_was(self, opening: Opening) -> None:
                    assert read_user_version(opening.path) == opening.schema_version

                def test_should_make_no_copy(self, opening: Opening) -> None:
                    assert list(opening.path.parent.glob("*.bak")) == []

    class TestTheIsDatabasePresentFunction:
        class TestWhenNoDatabaseWasOpenedAtThePath:
            @pytest.fixture
            def is_present(self, tmp_path: Path) -> bool:
                return is_database_present(tmp_path / "scanmylib.db")

            def test_should_say_that_none_is_so_that_a_start_knows_its_database_is_new(self, is_present: bool) -> None:
                assert is_present is False

        class TestWhenADatabaseWasOpenedAtThePath:
            @pytest.fixture
            def is_present(self, tmp_path: Path) -> bool:
                path = tmp_path / "scanmylib.db"
                Database(path).close()
                return is_database_present(path)

            def test_should_say_that_one_is(self, is_present: bool) -> None:
                assert is_present is True

    class TestWhenAPageHasReadings:
        @pytest.fixture(
            params=[open_a_new_database, open_a_database_upgraded_from_version_2],
            ids=["in a new database", "in a database upgraded from version 2"],
        )
        def database_with_readings(self, request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Database]:
            open_the_database: Callable[[Path], Database] = request.param
            with closing(open_the_database(tmp_path / "scanmylib.db")) as opened:
                insert_reading(opened, EARLIER_READING_ID, READ_PAGE_ID)
                insert_reading(opened, CURRENT_READING_ID, READ_PAGE_ID)
                opened.execute("UPDATE pages SET reading_id = ? WHERE id = ?", (CURRENT_READING_ID, READ_PAGE_ID))
                yield opened

        class TestWhenThePageIsDeleted:
            @pytest.fixture(autouse=True)
            def delete_the_page(self, database_with_readings: Database) -> None:
                database_with_readings.execute("DELETE FROM pages WHERE id = ?", (READ_PAGE_ID,))

            def test_should_delete_the_page_though_its_readings_and_it_refer_to_each_other(
                self, database_with_readings: Database
            ) -> None:
                assert list_ids(database_with_readings, "pages") == [QUEUED_PAGE_ID]

            def test_should_delete_its_readings_with_it(self, database_with_readings: Database) -> None:
                assert list_ids(database_with_readings, "readings") == []

            def test_should_delete_the_files_of_its_readings_with_them(self, database_with_readings: Database) -> None:
                assert list_ids(database_with_readings, "reading_files", "reading_id") == []

        class TestWhenItsDocumentIsDeleted:
            @pytest.fixture(autouse=True)
            def delete_the_document(self, database_with_readings: Database) -> None:
                database_with_readings.execute("DELETE FROM documents WHERE id = ?", (VERSION_2_DOCUMENT_ID,))

            def test_should_delete_its_readings_with_its_pages(self, database_with_readings: Database) -> None:
                remaining = (list_ids(database_with_readings, "pages"), list_ids(database_with_readings, "readings"))
                assert remaining == ([], [])

        class TestWhenItsCurrentReadingIsDeleted:
            @pytest.fixture(autouse=True)
            def delete_the_current_reading(self, database_with_readings: Database) -> None:
                database_with_readings.execute("DELETE FROM readings WHERE id = ?", (CURRENT_READING_ID,))

            def test_should_leave_the_page_without_a_current_reading(self, database_with_readings: Database) -> None:
                page = database_with_readings.one("SELECT id, reading_id FROM pages WHERE id = ?", (READ_PAGE_ID,))
                assert page is not None
                assert tuple(page) == (READ_PAGE_ID, None)

            def test_should_keep_its_earlier_reading(self, database_with_readings: Database) -> None:
                assert list_ids(database_with_readings, "readings") == [EARLIER_READING_ID]

            def test_should_delete_the_files_of_that_reading_only(self, database_with_readings: Database) -> None:
                assert list_ids(database_with_readings, "reading_files", "reading_id") == [EARLIER_READING_ID]

        class TestWhenItIsGivenACurrentReadingThatHasNoRow:
            @pytest.fixture
            def give_a_missing_reading(self, database_with_readings: Database) -> Callable[[], object]:
                return lambda: database_with_readings.execute(
                    "UPDATE pages SET reading_id = ? WHERE id = ?", (MISSING_READING_ID, READ_PAGE_ID)
                )

            def test_should_refuse_it(self, give_a_missing_reading: Callable[[], object]) -> None:
                with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
                    give_a_missing_reading()

        class TestWhenAReadingIsRecordedForAPageThatHasNoRow:
            @pytest.fixture
            def record_a_reading_of_no_page(self, database_with_readings: Database) -> Callable[[], object]:
                return lambda: insert_reading(database_with_readings, MISSING_READING_ID, MISSING_READING_ID)

            def test_should_refuse_it(self, record_a_reading_of_no_page: Callable[[], object]) -> None:
                with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
                    record_a_reading_of_no_page()

        class TestWhenThePageIsKeptOnItsEarlierReading:
            @pytest.fixture(autouse=True)
            def keep_the_page(self, database_with_readings: Database) -> None:
                database_with_readings.execute(
                    "UPDATE pages SET kept_at = ?, kept_reading_id = ? WHERE id = ?",
                    (KEPT_AT, EARLIER_READING_ID, READ_PAGE_ID),
                )

            class TestWhenThePageIsDeleted:
                @pytest.fixture(autouse=True)
                def delete_the_page(self, database_with_readings: Database) -> None:
                    database_with_readings.execute("DELETE FROM pages WHERE id = ?", (READ_PAGE_ID,))

                def test_should_delete_the_page_with_its_readings_though_it_refers_to_the_one_it_is_kept_on(
                    self, database_with_readings: Database
                ) -> None:
                    remaining = (
                        list_ids(database_with_readings, "pages"),
                        list_ids(database_with_readings, "readings"),
                    )
                    assert remaining == ([QUEUED_PAGE_ID], [])

            class TestWhenTheReadingItIsKeptOnIsDeleted:
                @pytest.fixture
                def delete_the_kept_reading(self, database_with_readings: Database) -> Callable[[], object]:
                    return lambda: database_with_readings.execute(
                        "DELETE FROM readings WHERE id = ?", (EARLIER_READING_ID,)
                    )

                def test_should_refuse_it_so_that_a_kept_page_never_loses_the_reading_its_owner_chose(
                    self, delete_the_kept_reading: Callable[[], object]
                ) -> None:
                    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
                        delete_the_kept_reading()

        class TestWhenThePageIsGivenAMomentOfKeepingWithoutAReading:
            @pytest.fixture
            def keep_the_page_on_no_reading(self, database_with_readings: Database) -> Callable[[], object]:
                return lambda: database_with_readings.execute(
                    "UPDATE pages SET kept_at = ? WHERE id = ?", (KEPT_AT, READ_PAGE_ID)
                )

            def test_should_refuse_it_since_a_kept_page_is_kept_on_a_reading(
                self, keep_the_page_on_no_reading: Callable[[], object]
            ) -> None:
                with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
                    keep_the_page_on_no_reading()

    class TestWhenTheApiStartsOnAVersion2DatabaseInALibraryThatCannotMakeHardLinks:
        @pytest.fixture
        def refused_start(self, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> RefusedStart:
            make_version_2_database(settings.db_path)
            monkeypatch.setattr(os, "link", refuse_every_hard_link)
            return RefusedStart(
                start_the_api=TestClient(create_app(settings)).__enter__,
                database_path=settings.db_path,
                database_before=settings.db_path.read_bytes(),
            )

        def test_should_refuse_to_start(self, refused_start: RefusedStart) -> None:
            with pytest.raises(HardLinksUnavailable, match="cannot make a hard link from the library's store"):
                refused_start.start_the_api()

        class TestWhenTheRefusalIsOver:
            @pytest.fixture(autouse=True)
            def fail_to_start(self, refused_start: RefusedStart) -> None:
                with contextlib.suppress(HardLinksUnavailable):
                    refused_start.start_the_api()

            def test_should_leave_the_database_untouched_so_that_the_previous_api_version_still_opens_it(
                self, refused_start: RefusedStart
            ) -> None:
                assert refused_start.database_path.read_bytes() == refused_start.database_before

            def test_should_make_no_copy_of_the_database_since_it_upgraded_nothing(
                self, refused_start: RefusedStart
            ) -> None:
                assert sorted(path.name for path in refused_start.database_path.parent.iterdir()) == ["scanmylib.db"]

    class TestWhenTheApiStartsOnAVersion1Database:
        def test_should_open_the_book_with_the_title_page_scanned_just_before_page_1(
            self, api_on_a_version_1_database: ApiRun
        ) -> None:
            document = api_on_a_version_1_database.document
            assert [page["id"] for page in document["pages"]] == [TITLE_PAGE, PAGE_1, PAGE_2, PAGE_3]

        def test_should_place_the_title_page_by_its_session_and_the_others_by_their_number(
            self, api_on_a_version_1_database: ApiRun
        ) -> None:
            document = api_on_a_version_1_database.document
            assert [page["placement"] for page in document["pages"]] == ["session", "number", "number", "number"]

        def test_should_give_no_page_a_place_chosen_by_the_user(self, api_on_a_version_1_database: ApiRun) -> None:
            document = api_on_a_version_1_database.document
            assert [page["position"] for page in document["pages"]] == [None] * 4

        def test_should_keep_the_labels_of_the_pages(self, api_on_a_version_1_database: ApiRun) -> None:
            document = api_on_a_version_1_database.document
            assert [page["page_label"] for page in document["pages"]] == [None, "1", "2", "3"]

        def test_should_keep_the_coverage(self, api_on_a_version_1_database: ApiRun) -> None:
            assert api_on_a_version_1_database.document["coverage"]["label"] == "1–3"

        def test_should_take_the_first_page_as_the_cover(self, api_on_a_version_1_database: ApiRun) -> None:
            assert api_on_a_version_1_database.document["cover_thumb_url"] == f"/api/pages/{TITLE_PAGE}/thumb"

        class TestWhenTheUserMovesTheTitlePageAfterPage1:
            def test_should_accept_the_order(self, api_on_a_version_1_database: ApiRun) -> None:
                reordered = api_on_a_version_1_database.reordered
                assert reordered.status_code == 200, reordered.text

            def test_should_give_a_position_to_the_title_page_only(self, api_on_a_version_1_database: ApiRun) -> None:
                pages = json.loads(api_on_a_version_1_database.reordered.text)["pages"]
                assert [(page["id"], page["position"]) for page in pages] == [
                    (PAGE_1, None),
                    (TITLE_PAGE, 1.5),
                    (PAGE_2, None),
                    (PAGE_3, None),
                ]

            class TestWhenTheDocumentMarkdownIsRead:
                def test_should_write_the_pages_in_the_new_order(self, api_on_a_version_1_database: ApiRun) -> None:
                    keys = {page_id: make_key(seq, page_id) for page_id, seq, *_ in VERSION_1_PAGES}
                    assert re.findall(r"scan (\S+) -->", api_on_a_version_1_database.markdown) == [
                        keys[PAGE_1],
                        keys[TITLE_PAGE],
                        keys[PAGE_2],
                        keys[PAGE_3],
                    ]

                class TestWhenTheApiStops:
                    def test_should_leave_the_database_at_the_current_schema_version(
                        self, api_on_a_version_1_database: ApiRun
                    ) -> None:
                        assert api_on_a_version_1_database.schema_version == SCHEMA_VERSION
