"""SQLite state of the api (STATE_DIR/scanmylib.db): documents, pages and whether their owner keeps them, their
readings, re-read requests and the journal of their readings, the re-reads of whole books and the restore points saved
before them, web sessions.

The connection is only used from the event loop thread (sqlite3 enforces
it), and no coroutine awaits inside a transaction, so every transaction is
atomic with respect to the other coroutines.

A database of an older schema version is upgraded in place when the api
starts, after a copy of it is saved next to it (``scanmylib.db.v<N>.bak``).
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

SCHEMA_VERSION = 8
BUSY_TIMEOUT_MILLISECONDS = 5000

_SCHEMA = """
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
    -- the moment the owner chose the page's reading, and the reading they chose, both null unless the page is kept:
    kept_at          TEXT,
    kept_reading_id  TEXT REFERENCES readings(id)
        CHECK ((kept_at IS NULL) = (kept_reading_id IS NULL)),
    UNIQUE (document_id, key)
);

CREATE INDEX pages_by_document ON pages (document_id, rank);
CREATE INDEX pages_by_status ON pages (status, uploaded_ts);
CREATE INDEX pages_by_reading ON pages (reading_id);
CREATE INDEX pages_by_kept_reading ON pages (kept_reading_id);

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
    created_ts               REAL NOT NULL,
    -- the settings the api asked the engine for, all null when unknown:
    unwarp                   INTEGER CHECK (unwarp IN (0, 1)),
    detect_orientation       INTEGER CHECK (detect_orientation IN (0, 1)),
    max_side_pixels          INTEGER CHECK (max_side_pixels > 0)
        CHECK ((unwarp IS NULL) = (max_side_pixels IS NULL))
        CHECK ((detect_orientation IS NULL) = (max_side_pixels IS NULL))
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

-- A read page's request to be read again: the page stays read, and in its book, until its new reading lands, which
-- deletes the request.
CREATE TABLE rereads (
    page_id       TEXT PRIMARY KEY REFERENCES pages(id) ON DELETE CASCADE,
    state         TEXT NOT NULL CHECK (state IN ('waiting', 'reading', 'failed')),
    attempts      INTEGER NOT NULL DEFAULT 0,
    error         TEXT,
    -- orders the waiting requests:
    requested_ts  REAL NOT NULL,
    -- the re-read of a book that the request is one page of, null for a page's own:
    document_reread_id  INTEGER REFERENCES document_rereads(id) ON DELETE SET NULL
);

CREATE INDEX rereads_by_state ON rereads (state, requested_ts);
CREATE INDEX rereads_by_document_reread ON rereads (document_reread_id);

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

-- The state of every page of a document at a moment, saved before a change of many of its pages: one row per page,
-- whatever its status.
CREATE TABLE restore_points (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id  TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    saved_at     TEXT NOT NULL,
    saved_ts     REAL NOT NULL
);

CREATE INDEX restore_points_by_document ON restore_points (document_id, id);

CREATE TABLE restore_point_pages (
    restore_point_id  INTEGER NOT NULL REFERENCES restore_points(id) ON DELETE CASCADE,
    page_id           TEXT NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
    -- the page's current reading, null when it had none:
    reading_id        TEXT REFERENCES readings(id),
    rotation          INTEGER NOT NULL CHECK (rotation IN (0, 90, 180, 270)),
    manual_number     INTEGER,
    excluded          INTEGER NOT NULL CHECK (excluded IN (0, 1)),
    position          REAL,
    kept_at           TEXT,
    kept_reading_id   TEXT REFERENCES readings(id)
        CHECK ((kept_at IS NULL) = (kept_reading_id IS NULL)),
    PRIMARY KEY (restore_point_id, page_id)
);

CREATE INDEX restore_point_pages_by_page ON restore_point_pages (page_id);
CREATE INDEX restore_point_pages_by_reading ON restore_point_pages (reading_id);
CREATE INDEX restore_point_pages_by_kept_reading ON restore_point_pages (kept_reading_id);

-- The re-read of a book's pages, launched behind a restore point, whose pages are the re-read requests that name it.
-- Its state is derived from its moments and its requests, never stored, and the row stays once it is over.
CREATE TABLE document_rereads (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id                 TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    restore_point_id            INTEGER NOT NULL REFERENCES restore_points(id),
    -- the identity of the engine it reads with, as the engine declared it at the launch:
    engine_name                 TEXT,
    engine_model                TEXT,
    engine_pipeline_version     TEXT,
    includes_kept               INTEGER NOT NULL CHECK (includes_kept IN (0, 1)),
    -- the pages it was launched on:
    page_count                  INTEGER NOT NULL CHECK (page_count > 0),
    started_at                  TEXT NOT NULL,
    started_ts                  REAL NOT NULL,
    -- the time a page takes, as the launch estimated it, null while unknown:
    estimated_seconds_per_page  REAL CHECK (estimated_seconds_per_page > 0),
    paused_at                   TEXT,
    canceled_at                 TEXT
);

CREATE INDEX document_rereads_by_document ON document_rereads (document_id, id);
CREATE INDEX document_rereads_by_restore_point ON document_rereads (restore_point_id);
"""

#: Upgrade from schema version N to N + 1 (computed columns are filled by
#: LibraryService.start, which recomputes the layout of every document).
_UPGRADES = {
    # Manual page order: "position" is now the place chosen by the user, and
    # the index of a page in its document's page list is called "rank".
    1: """
ALTER TABLE pages RENAME COLUMN position TO rank;
ALTER TABLE pages ADD COLUMN position REAL;
ALTER TABLE pages ADD COLUMN placement TEXT;
""",
    # The store: the record of each page's scan, and of its readings with their files. The columns stay null and the
    # tables empty until the files are in the store, so the upgrade moves nothing.
    2: """
ALTER TABLE pages ADD COLUMN scan_sha256 TEXT;
ALTER TABLE pages ADD COLUMN scan_size_bytes INTEGER;
ALTER TABLE pages ADD COLUMN reading_id TEXT REFERENCES readings(id) ON DELETE SET NULL;
CREATE INDEX pages_by_reading ON pages (reading_id);
CREATE TABLE readings (
    id                       TEXT PRIMARY KEY,
    page_id                  TEXT NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
    engine_name              TEXT,
    engine_model             TEXT,
    engine_pipeline_version  TEXT,
    rotation                 INTEGER CHECK (rotation IN (0, 90, 180, 270)),
    detected_numbers         TEXT NOT NULL DEFAULT '[]',
    summary                  TEXT,
    created_at               TEXT NOT NULL,
    created_ts               REAL NOT NULL
);
CREATE INDEX readings_by_page ON readings (page_id);
CREATE TABLE reading_files (
    reading_id  TEXT NOT NULL REFERENCES readings(id) ON DELETE CASCADE,
    path        TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    size_bytes  INTEGER NOT NULL,
    PRIMARY KEY (reading_id, path)
);
""",
    # Re-read requests. An older api read a page again by queuing it with its current reading kept, so a page queued,
    # being read or failed whose current reading was read under its own rotation was being read again: it goes back to
    # its book, with a request that waits or failed. The older api recorded no moment of its request, so the page's
    # upload stands for it. A page queued by a change of rotation, or whose reading's rotation is unknown, stays queued.
    3: """
CREATE TABLE rereads (
    page_id       TEXT PRIMARY KEY REFERENCES pages(id) ON DELETE CASCADE,
    state         TEXT NOT NULL CHECK (state IN ('waiting', 'reading', 'failed')),
    attempts      INTEGER NOT NULL DEFAULT 0,
    error         TEXT,
    requested_ts  REAL NOT NULL
);
CREATE INDEX rereads_by_state ON rereads (state, requested_ts);
INSERT INTO rereads (page_id, state, attempts, error, requested_ts)
    SELECT pages.id, 'waiting', pages.attempts, NULL, pages.uploaded_ts
    FROM pages JOIN readings ON readings.id = pages.reading_id
    WHERE pages.status IN ('queued', 'processing') AND readings.rotation = pages.rotation;
INSERT INTO rereads (page_id, state, attempts, error, requested_ts)
    SELECT pages.id, 'failed', pages.attempts, pages.error, pages.uploaded_ts
    FROM pages JOIN readings ON readings.id = pages.reading_id
    WHERE pages.status = 'error' AND readings.rotation = pages.rotation;
UPDATE pages SET status = 'done', error = NULL, attempts = 0 WHERE id IN (SELECT page_id FROM rereads);
""",
    # The journal of the pages' readings. It starts empty: a line for a reading that a page already has would invent
    # its cause and its moment.
    4: """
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
""",
    # The settings of a reading. Nothing recorded those of the readings already there, so they stay unknown: a default
    # would invent what they were read with.
    5: """
ALTER TABLE readings ADD COLUMN unwarp INTEGER CHECK (unwarp IN (0, 1));
ALTER TABLE readings ADD COLUMN detect_orientation INTEGER CHECK (detect_orientation IN (0, 1));
ALTER TABLE readings ADD COLUMN max_side_pixels INTEGER CHECK (max_side_pixels > 0)
    CHECK ((unwarp IS NULL) = (max_side_pixels IS NULL))
    CHECK ((detect_orientation IS NULL) = (max_side_pixels IS NULL));
""",
    # The pages that their owner keeps on the reading they chose. No page was kept before.
    6: """
ALTER TABLE pages ADD COLUMN kept_at TEXT;
ALTER TABLE pages ADD COLUMN kept_reading_id TEXT REFERENCES readings(id)
    CHECK ((kept_at IS NULL) = (kept_reading_id IS NULL));
CREATE INDEX pages_by_kept_reading ON pages (kept_reading_id);
""",
    # The re-reads of whole books and their restore points. None was launched before, so each request stays a page's
    # own.
    7: """
CREATE TABLE restore_points (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id  TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    saved_at     TEXT NOT NULL,
    saved_ts     REAL NOT NULL
);
CREATE INDEX restore_points_by_document ON restore_points (document_id, id);
CREATE TABLE restore_point_pages (
    restore_point_id  INTEGER NOT NULL REFERENCES restore_points(id) ON DELETE CASCADE,
    page_id           TEXT NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
    reading_id        TEXT REFERENCES readings(id),
    rotation          INTEGER NOT NULL CHECK (rotation IN (0, 90, 180, 270)),
    manual_number     INTEGER,
    excluded          INTEGER NOT NULL CHECK (excluded IN (0, 1)),
    position          REAL,
    kept_at           TEXT,
    kept_reading_id   TEXT REFERENCES readings(id)
        CHECK ((kept_at IS NULL) = (kept_reading_id IS NULL)),
    PRIMARY KEY (restore_point_id, page_id)
);
CREATE INDEX restore_point_pages_by_page ON restore_point_pages (page_id);
CREATE INDEX restore_point_pages_by_reading ON restore_point_pages (reading_id);
CREATE INDEX restore_point_pages_by_kept_reading ON restore_point_pages (kept_reading_id);
CREATE TABLE document_rereads (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id                 TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    restore_point_id            INTEGER NOT NULL REFERENCES restore_points(id),
    engine_name                 TEXT,
    engine_model                TEXT,
    engine_pipeline_version     TEXT,
    includes_kept               INTEGER NOT NULL CHECK (includes_kept IN (0, 1)),
    page_count                  INTEGER NOT NULL CHECK (page_count > 0),
    started_at                  TEXT NOT NULL,
    started_ts                  REAL NOT NULL,
    estimated_seconds_per_page  REAL CHECK (estimated_seconds_per_page > 0),
    paused_at                   TEXT,
    canceled_at                 TEXT
);
CREATE INDEX document_rereads_by_document ON document_rereads (document_id, id);
CREATE INDEX document_rereads_by_restore_point ON document_rereads (restore_point_id);
ALTER TABLE rereads ADD COLUMN document_reread_id INTEGER REFERENCES document_rereads(id) ON DELETE SET NULL;
CREATE INDEX rereads_by_document_reread ON rereads (document_reread_id);
""",
}


def is_database_present(path: Path) -> bool:
    """Opening a database creates its file, so whether one stood there is read before it opens."""
    return path.exists()


class Database:
    """Thin wrapper around one sqlite3 connection."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._path = path
        self._conn = sqlite3.connect(path, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode = WAL")
        # FULL syncs the log at each commit: with NORMAL, a power loss could undo the row of a page whose receipt the
        # phone already got, and the phone would never send that page again.
        self._conn.execute("PRAGMA synchronous = FULL")
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MILLISECONDS}")
        try:
            self._migrate()
        except BaseException:
            self._conn.close()
            raise

    @property
    def path(self) -> Path:
        return self._path

    @property
    def change_count(self) -> int:
        return self._conn.total_changes

    def _migrate(self) -> None:
        version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if version == SCHEMA_VERSION:
            return
        backup: Path | None = None
        if version == 0:
            script = _SCHEMA
        elif 0 < version < SCHEMA_VERSION and all(step in _UPGRADES for step in range(version, SCHEMA_VERSION)):
            backup = self._backup(version)
            script = "".join(_UPGRADES[step] for step in range(version, SCHEMA_VERSION))
        else:
            raise RuntimeError(f"unsupported database schema version {version}")
        # DDL is transactional in SQLite: the schema is created or upgraded entirely or not at all.
        try:
            self._conn.executescript(f"BEGIN IMMEDIATE; {script} PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;")
        except BaseException:
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK")
            raise
        if backup is not None:
            log.info(
                "database upgraded from schema version %d to %d, previous version saved as %s",
                version,
                SCHEMA_VERSION,
                backup,
            )

    def _backup(self, version: int) -> Path:
        """Copy the database before upgrading it: the previous api version can still use the copy."""
        target = self._path.with_name(f"{self._path.name}.v{version}.bak")
        with closing(sqlite3.connect(target)) as copy:
            self._conn.backup(copy)
        return target

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """A write transaction; nested uses join the outer one."""
        if self._conn.in_transaction:
            yield
            return
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")

    def execute(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        return self._conn.execute(sql, params)

    def one(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self._conn.execute(sql, params).fetchone()
        return row

    def all(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        return self._conn.execute(sql, params).fetchall()

    def close(self) -> None:
        self._conn.close()
