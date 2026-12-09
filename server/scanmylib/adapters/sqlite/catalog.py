"""The catalog of documents, pages and readings, in the SQLite database."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from contextlib import AbstractContextManager
from datetime import datetime

from ...application.catalog import NewPage, NewReading, QueueCounts
from ...domain import timestamps
from ...domain.book_state import BookDocument, BookPage, BookReading, BookState
from ...domain.documents import LayoutSummary, NewDocument
from ...domain.ordering import Placement
from ...domain.pages import AttemptOutcome
from ...domain.readings import EngineIdentity
from ...domain.records import (
    UNCHANGED,
    DocumentChanges,
    DocumentRecord,
    OcrSummary,
    PageChanges,
    PageClaim,
    PageRecord,
    ReadingFile,
    ReadingRecord,
    ScanRecord,
)
from .database import Database
from .rows import (
    build_document_record,
    build_page_claim,
    build_page_record,
    build_reading_record,
    encode_layout_summary,
)

_LAYOUT_COLUMNS = (
    "number",
    "number_end",
    "front_matter",
    "number_source",
    "page_label",
    "duplicate_of",
    "in_document",
    "placement",
    "rank",
)


def _encode_summary(summary: OcrSummary | None) -> str | None:
    return None if summary is None else json.dumps(summary)


def _decode_summary(encoded_summary: str | None) -> OcrSummary | None:
    summary: OcrSummary | None = json.loads(encoded_summary) if encoded_summary else None
    return summary


class SqliteCatalog:
    def __init__(self, database: Database) -> None:
        self._database = database

    def open_transaction(self) -> AbstractContextManager[None]:
        return self._database.transaction()

    def list_documents(self) -> list[DocumentRecord]:
        rows = self._database.all("SELECT * FROM documents ORDER BY updated_ts DESC, id")
        return [build_document_record(row) for row in rows]

    def get_document(self, document_id: str) -> DocumentRecord | None:
        row = self._database.one("SELECT * FROM documents WHERE id = ?", (document_id,))
        return build_document_record(row) if row else None

    def list_document_ids(self) -> list[str]:
        return [row["id"] for row in self._database.all("SELECT id FROM documents")]

    def is_slug_taken(self, slug: str) -> bool:
        return self._database.one("SELECT 1 FROM documents WHERE slug = ?", (slug,)) is not None

    def list_pages(self, document_id: str) -> list[PageRecord]:
        rows = self._database.all(
            "SELECT * FROM pages WHERE document_id = ? ORDER BY rank, captured_ts, id",
            (document_id,),
        )
        return [build_page_record(row) for row in rows]

    def get_page(self, page_id: str) -> PageRecord | None:
        row = self._database.one("SELECT * FROM pages WHERE id = ?", (page_id,))
        return build_page_record(row) if row else None

    def list_page_ids(self, document_id: str) -> list[str]:
        return [row["id"] for row in self._database.all("SELECT id FROM pages WHERE document_id = ?", (document_id,))]

    def is_key_taken(self, document_id: str, key: str) -> bool:
        clash = self._database.one("SELECT 1 FROM pages WHERE document_id = ? AND key = ?", (document_id, key))
        return clash is not None

    def count_queue(self) -> QueueCounts:
        counts = dict.fromkeys(("queued", "processing", "error", "done"), 0)
        for row in self._database.all("SELECT status, COUNT(*) AS n FROM pages GROUP BY status"):
            counts[row["status"]] = row["n"]
        return QueueCounts(
            queued_count=counts["queued"],
            processing_count=counts["processing"],
            error_count=counts["error"],
            done_count=counts["done"],
        )

    def requeue_interrupted_pages(self) -> int:
        return self._database.execute("UPDATE pages SET status = 'queued' WHERE status = 'processing'").rowcount

    def store_layout(self, document_id: str, placements: Mapping[str, Placement], summary: LayoutSummary) -> None:
        rows = self._database.all("SELECT * FROM pages WHERE document_id = ?", (document_id,))
        for row in rows:
            placement = placements[row["id"]]
            number = placement.number
            values = (
                number.value if number else None,
                number.end if number else None,
                int(bool(number and number.front_matter)),
                placement.source,
                number.label if number else None,
                placement.duplicate_of,
                int(placement.in_document),
                placement.placed_by,
                placement.rank,
            )
            if values != tuple(row[column] for column in _LAYOUT_COLUMNS):
                assignments = ", ".join(f"{column} = ?" for column in _LAYOUT_COLUMNS)
                self._database.execute(
                    f"UPDATE pages SET {assignments} WHERE id = ?",  # noqa: S608 (column names from the code, values as ? parameters)
                    (*values, row["id"]),
                )
        self._database.execute(
            "UPDATE documents SET layout = ? WHERE id = ?", (encode_layout_summary(summary), document_id)
        )

    def add_document(self, document_id: str, slug: str, document: NewDocument, created_at: datetime) -> None:
        self._database.execute(
            "INSERT INTO documents (id, slug, title, author, kind, notes, unwarp,"
            " created_at, updated_at, updated_ts) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                document_id,
                slug,
                document.title,
                document.author,
                document.kind,
                document.notes,
                int(document.unwarp),
                timestamps.iso(created_at),
                timestamps.iso(created_at),
                created_at.timestamp(),
            ),
        )

    def update_document(self, document_id: str, changes: DocumentChanges) -> None:
        values: dict[str, object] = {
            name: value
            for name, value in (
                ("title", changes.title),
                ("author", changes.author),
                ("kind", changes.kind),
                ("notes", changes.notes),
                ("unwarp", None if changes.unwarp is None else int(changes.unwarp)),
            )
            if value is not None
        }
        if not values:
            raise ValueError("an update of a document sets at least one of its fields")
        assignments = ", ".join(f"{name} = ?" for name in values)
        self._database.execute(
            f"UPDATE documents SET {assignments} WHERE id = ?",  # noqa: S608 (column names from the code, values as ? parameters)
            (*values.values(), document_id),
        )

    def touch_document(self, document_id: str, updated_at: datetime) -> None:
        self._database.execute(
            "UPDATE documents SET updated_at = ?, updated_ts = ? WHERE id = ?",
            (timestamps.iso(updated_at), updated_at.timestamp(), document_id),
        )

    def remove_document(self, document_id: str) -> None:
        self._database.execute("DELETE FROM documents WHERE id = ?", (document_id,))

    def add_page(self, page: NewPage) -> None:
        self._database.execute(
            "INSERT INTO pages (id, document_id, key, scan_ext, session_id, seq,"
            " captured_at, captured_ts, uploaded_at, uploaded_ts, width, height,"
            " status, hint_number, scan_sha256, scan_size_bytes)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?)",
            (
                page.id,
                page.document_id,
                page.key,
                page.scan.ext,
                page.session_id,
                page.seq,
                timestamps.iso(page.captured_at),
                page.captured_at.timestamp(),
                timestamps.iso(page.uploaded_at),
                page.uploaded_at.timestamp(),
                page.scan.width,
                page.scan.height,
                page.hint_number,
                page.scan_record.sha256,
                page.scan_record.size_bytes,
            ),
        )

    def record_scan(self, page_id: str, scan_record: ScanRecord) -> None:
        self._database.execute(
            "UPDATE pages SET scan_sha256 = ?, scan_size_bytes = ? WHERE id = ?",
            (scan_record.sha256, scan_record.size_bytes, page_id),
        )

    def update_page(self, page_id: str, changes: PageChanges) -> None:
        values: dict[str, object] = {}
        if changes.manual_number is not UNCHANGED:
            values["manual_number"] = changes.manual_number
        if changes.excluded is not None:
            values["excluded"] = int(changes.excluded)
        if changes.rotation is not None:
            values["rotation"] = changes.rotation
        if not values:
            raise ValueError("an update of a page sets at least one of its fields")
        assignments = ", ".join(f"{name} = ?" for name in values)
        self._database.execute(
            f"UPDATE pages SET {assignments} WHERE id = ?",  # noqa: S608 (column names from the code, values as ? parameters)
            (*values.values(), page_id),
        )

    def set_page_positions(self, positions: Mapping[str, float | None]) -> None:
        for page_id, position in positions.items():
            self._database.execute("UPDATE pages SET position = ? WHERE id = ?", (position, page_id))

    def clear_page_positions(self, document_id: str) -> int:
        return self._database.execute(
            "UPDATE pages SET position = NULL WHERE document_id = ? AND position IS NOT NULL",
            (document_id,),
        ).rowcount

    def remove_page(self, page_id: str) -> None:
        self._database.execute("DELETE FROM pages WHERE id = ?", (page_id,))

    def claim_next_page(self) -> PageClaim | None:
        row = self._database.one(
            "SELECT p.id, p.document_id, p.generation, p.attempts, p.key, p.scan_ext,"
            " p.rotation, d.slug, d.unwarp FROM pages p JOIN documents d ON d.id = p.document_id"
            " WHERE p.status = 'queued' ORDER BY p.uploaded_ts, p.id LIMIT 1"
        )
        if row is None:
            return None
        self._database.execute("UPDATE pages SET status = 'processing' WHERE id = ?", (row["id"],))
        return build_page_claim(row)

    def end_attempt(self, claim: PageClaim, outcome: AttemptOutcome) -> bool:
        return (
            self._database.execute(
                "UPDATE pages SET status = ?, attempts = ?, error = ?"
                " WHERE id = ? AND generation = ? AND status = 'processing'",
                (outcome.status, outcome.attempt_count, outcome.error, claim.page_id, claim.generation),
            ).rowcount
            > 0
        )

    def complete_page(self, claim: PageClaim, reading: NewReading) -> bool:
        with self._database.transaction():
            is_current = self._database.one(
                "SELECT 1 FROM pages WHERE id = ? AND generation = ? AND status = 'processing'",
                (claim.page_id, claim.generation),
            )
            if is_current is None:
                return False
            self._insert_reading(claim.page_id, reading)
            self._database.execute(
                "UPDATE pages SET status = 'done', error = NULL, attempts = 0,"
                " detected_numbers = ?, ocr = ?, reading_id = ? WHERE id = ?",
                (
                    json.dumps(list(reading.detected_numbers)),
                    _encode_summary(reading.summary),
                    reading.id,
                    claim.page_id,
                ),
            )
            return True

    def adopt_reading(self, page_id: str, reading: NewReading) -> None:
        with self._database.transaction():
            self._insert_reading(page_id, reading)
            self._database.execute("UPDATE pages SET reading_id = ? WHERE id = ?", (reading.id, page_id))

    def _insert_reading(self, page_id: str, reading: NewReading) -> None:
        self._database.execute(
            "INSERT INTO readings (id, page_id, engine_name, engine_model, engine_pipeline_version, rotation,"
            " detected_numbers, summary, created_at, created_ts) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                reading.id,
                page_id,
                reading.engine.name,
                reading.engine.model,
                reading.engine.pipeline_version,
                reading.rotation,
                json.dumps(list(reading.detected_numbers)),
                _encode_summary(reading.summary),
                timestamps.iso(reading.created_at),
                reading.created_at.timestamp(),
            ),
        )
        self._insert_reading_files(reading.id, reading.files)

    def _insert_reading_files(self, reading_id: str, files: tuple[ReadingFile, ...]) -> None:
        for file in files:
            self._database.execute(
                "INSERT INTO reading_files (reading_id, path, sha256, size_bytes) VALUES (?, ?, ?, ?)",
                (reading_id, file.path, file.sha256, file.size_bytes),
            )

    def get_reading(self, reading_id: str) -> ReadingRecord | None:
        row = self._database.one("SELECT * FROM readings WHERE id = ?", (reading_id,))
        if row is None:
            return None
        file_rows = self._database.all(
            "SELECT path, sha256, size_bytes FROM reading_files WHERE reading_id = ? ORDER BY path", (reading_id,)
        )
        return build_reading_record(row, file_rows)

    def list_current_readings(self, document_id: str) -> list[ReadingRecord]:
        rows = self._database.all(
            "SELECT r.* FROM readings r JOIN pages p ON p.reading_id = r.id WHERE p.document_id = ?", (document_id,)
        )
        file_rows = self._database.all(
            "SELECT f.reading_id, f.path, f.sha256, f.size_bytes FROM reading_files f"
            " JOIN pages p ON p.reading_id = f.reading_id WHERE p.document_id = ? ORDER BY f.path",
            (document_id,),
        )
        file_rows_by_reading: dict[str, list[sqlite3.Row]] = {row["id"]: [] for row in rows}
        for file_row in file_rows:
            file_rows_by_reading[file_row["reading_id"]].append(file_row)
        return [build_reading_record(row, file_rows_by_reading[row["id"]]) for row in rows]

    def list_reading_ids(self, page_id: str) -> list[str]:
        return [row["id"] for row in self._database.all("SELECT id FROM readings WHERE page_id = ?", (page_id,))]

    def requeue_page(self, page_id: str) -> None:
        self._database.execute(
            "UPDATE pages SET status = 'queued', error = NULL, attempts = 0, generation = generation + 1 WHERE id = ?",
            (page_id,),
        )

    def describe_book(self, document_id: str) -> BookState | None:
        document_row = self._database.one("SELECT * FROM documents WHERE id = ?", (document_id,))
        if document_row is None:
            return None
        page_rows = self._database.all(
            "SELECT * FROM pages WHERE document_id = ? ORDER BY rank, captured_ts, id", (document_id,)
        )
        reading_rows = self._database.all(
            "SELECT r.* FROM readings r JOIN pages p ON p.id = r.page_id WHERE p.document_id = ?"
            " ORDER BY r.created_ts, r.id",
            (document_id,),
        )
        file_rows = self._database.all(
            "SELECT f.reading_id, f.path, f.sha256, f.size_bytes FROM reading_files f"
            " JOIN readings r ON r.id = f.reading_id JOIN pages p ON p.id = r.page_id WHERE p.document_id = ?"
            " ORDER BY f.path",
            (document_id,),
        )
        files_by_reading: dict[str, list[ReadingFile]] = {row["id"]: [] for row in reading_rows}
        for file_row in file_rows:
            files_by_reading[file_row["reading_id"]].append(
                ReadingFile(path=file_row["path"], sha256=file_row["sha256"], size_bytes=file_row["size_bytes"])
            )
        readings_by_page: dict[str, list[BookReading]] = {row["id"]: [] for row in page_rows}
        for reading_row in reading_rows:
            readings_by_page[reading_row["page_id"]].append(
                _build_book_reading(reading_row, tuple(files_by_reading[reading_row["id"]]))
            )
        return BookState(
            document=_build_book_document(document_row),
            pages=tuple(_build_book_page(row, tuple(readings_by_page[row["id"]])) for row in page_rows),
        )

    def restore_book(self, book: BookState) -> None:
        with self._database.transaction():
            self._restore_document(book.document)
            for page in book.pages:
                self._restore_page(book.document.id, page)
            for page in book.pages:
                for reading in page.readings:
                    self._restore_reading(page.id, reading)
            for page in book.pages:
                if page.current_reading_id is not None:
                    self._database.execute(
                        "UPDATE pages SET reading_id = ? WHERE id = ?", (page.current_reading_id, page.id)
                    )

    def _restore_document(self, document: BookDocument) -> None:
        self._database.execute(
            "INSERT INTO documents (id, slug, title, author, kind, notes, unwarp,"
            " created_at, updated_at, updated_ts) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                document.id,
                document.slug,
                document.title,
                document.author,
                document.kind,
                document.notes,
                int(document.unwarp),
                document.created_at,
                document.updated_at,
                document.updated_at_unix_seconds,
            ),
        )

    def _restore_page(self, document_id: str, page: BookPage) -> None:
        self._database.execute(
            "INSERT INTO pages (id, document_id, key, scan_ext, session_id, seq, captured_at, captured_ts,"
            " uploaded_at, uploaded_ts, width, height, status, error, attempts, rotation, excluded, hint_number,"
            " manual_number, detected_numbers, ocr, position, scan_sha256, scan_size_bytes)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                page.id,
                document_id,
                page.key,
                page.scan_extension,
                page.session_id,
                page.seq,
                page.captured_at,
                page.captured_at_unix_seconds,
                page.uploaded_at,
                page.uploaded_at_unix_seconds,
                page.width,
                page.height,
                page.status,
                page.error,
                page.attempts,
                page.rotation,
                int(page.excluded),
                page.hint_number,
                page.manual_number,
                json.dumps(list(page.detected_numbers)),
                _encode_summary(page.ocr),
                page.position,
                None if page.scan_record is None else page.scan_record.sha256,
                None if page.scan_record is None else page.scan_record.size_bytes,
            ),
        )

    def _restore_reading(self, page_id: str, reading: BookReading) -> None:
        self._database.execute(
            "INSERT INTO readings (id, page_id, engine_name, engine_model, engine_pipeline_version, rotation,"
            " detected_numbers, summary, created_at, created_ts) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                reading.id,
                page_id,
                reading.engine.name,
                reading.engine.model,
                reading.engine.pipeline_version,
                reading.rotation,
                json.dumps(list(reading.detected_numbers)),
                _encode_summary(reading.summary),
                reading.created_at,
                reading.created_at_unix_seconds,
            ),
        )
        self._insert_reading_files(reading.id, reading.files)


def _build_book_document(row: sqlite3.Row) -> BookDocument:
    return BookDocument(
        id=row["id"],
        slug=row["slug"],
        title=row["title"],
        author=row["author"],
        kind=row["kind"],
        notes=row["notes"],
        unwarp=bool(row["unwarp"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        updated_at_unix_seconds=row["updated_ts"],
    )


def _build_book_page(row: sqlite3.Row, readings: tuple[BookReading, ...]) -> BookPage:
    scan_record = None
    if row["scan_sha256"] is not None:
        scan_record = ScanRecord(sha256=row["scan_sha256"], size_bytes=row["scan_size_bytes"])
    return BookPage(
        id=row["id"],
        key=row["key"],
        scan_extension=row["scan_ext"],
        scan_record=scan_record,
        width=row["width"],
        height=row["height"],
        session_id=row["session_id"],
        seq=row["seq"],
        captured_at=row["captured_at"],
        captured_at_unix_seconds=row["captured_ts"],
        uploaded_at=row["uploaded_at"],
        uploaded_at_unix_seconds=row["uploaded_ts"],
        status=row["status"],
        error=row["error"],
        attempts=row["attempts"],
        rotation=row["rotation"],
        excluded=bool(row["excluded"]),
        hint_number=row["hint_number"],
        manual_number=row["manual_number"],
        position=row["position"],
        detected_numbers=tuple(json.loads(row["detected_numbers"])),
        ocr=_decode_summary(row["ocr"]),
        current_reading_id=row["reading_id"],
        readings=readings,
    )


def _build_book_reading(row: sqlite3.Row, files: tuple[ReadingFile, ...]) -> BookReading:
    return BookReading(
        id=row["id"],
        engine=EngineIdentity(
            name=row["engine_name"], model=row["engine_model"], pipeline_version=row["engine_pipeline_version"]
        ),
        rotation=row["rotation"],
        detected_numbers=tuple(json.loads(row["detected_numbers"])),
        summary=_decode_summary(row["summary"]),
        created_at=row["created_at"],
        created_at_unix_seconds=row["created_ts"],
        files=files,
    )
