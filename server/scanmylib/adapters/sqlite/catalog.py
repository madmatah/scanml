"""The catalog of documents, pages and their kept state, readings, re-read requests and the journal of the readings, the
re-reads of whole books and the restore points saved before them, and what readings cost, in the SQLite database."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from datetime import datetime

from ...application.catalog import (
    InterruptedReadings,
    ListedReading,
    NewDocumentReread,
    NewPage,
    NewReading,
    QueueCounts,
)
from ...domain import timestamps
from ...domain.document_rereads import (
    DocumentRereadRecord,
    DocumentRereadState,
    RereadRequestCounts,
    derive_reread_state,
)
from ...domain.documents import LayoutSummary, NewDocument
from ...domain.ordering import Placement
from ...domain.pages import AttemptOutcome
from ...domain.reading_journal import ReadingChange, ReadingChangeCause, ReadingChangeRecord
from ...domain.readings import EngineIdentity
from ...domain.records import (
    UNCHANGED,
    DocumentChanges,
    DocumentRecord,
    OcrSummary,
    PageChanges,
    PageClaim,
    PageRecord,
    ReadingRecord,
    ReadingSettings,
    RereadState,
    ScanRecord,
)
from ...domain.reread_estimates import ReadingCost
from ...domain.rereads import RereadOutcome
from ...domain.restore_points import RestorePointPage
from .database import Database
from .rows import (
    build_document_record,
    build_document_reread_record,
    build_page_claim,
    build_page_record,
    build_reading_change_record,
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
#: The readings and rereads tables repeat some of the pages' column names, so that only the reading's engine columns
#: are taken, and the kept reading's and the request's under aliases.
_SELECT_PAGES = (
    "SELECT pages.*, readings.engine_name, readings.engine_model, readings.engine_pipeline_version,"
    " kept.engine_name AS kept_engine_name, kept.engine_model AS kept_engine_model,"
    " kept.engine_pipeline_version AS kept_engine_pipeline_version,"
    " rereads.state AS reread_state, rereads.error AS reread_error,"
    " rereads.document_reread_id AS reread_document_reread_id"
    " FROM pages LEFT JOIN readings ON readings.id = pages.reading_id"
    " LEFT JOIN readings kept ON kept.id = pages.kept_reading_id"
    " LEFT JOIN rereads ON rereads.page_id = pages.id"
)
_SELECT_NEXT_QUEUED_PAGE = (
    "SELECT p.id, p.document_id, p.generation, p.attempts, p.key, p.scan_ext, p.rotation, d.slug, d.unwarp"
    " FROM pages p JOIN documents d ON d.id = p.document_id"
    " WHERE p.status = 'queued' ORDER BY p.uploaded_ts, p.id LIMIT 1"
)
#: A re-read's attempts are its request's, never the page's.
_SELECT_NEXT_WAITING_REREAD = (
    "SELECT p.id, p.document_id, p.generation, r.attempts, p.key, p.scan_ext, p.rotation, d.slug, d.unwarp"
    " FROM rereads r JOIN pages p ON p.id = r.page_id JOIN documents d ON d.id = p.document_id"
    " WHERE r.state = 'waiting' AND p.status = 'done'"
    " AND NOT EXISTS (SELECT 1 FROM document_rereads b WHERE b.id = r.document_reread_id"
    " AND (b.paused_at IS NOT NULL OR b.canceled_at IS NOT NULL))"
    " ORDER BY r.requested_ts, r.document_reread_id, p.rank, r.page_id LIMIT 1"
)
#: Only these can run or be paused: a book's re-read without a pending request is over, whatever its moments say.
_SELECT_DOCUMENT_REREADS_WITH_PENDING_REQUESTS = (
    "SELECT b.*, COUNT(*) AS pending_count FROM document_rereads b JOIN rereads r ON r.document_reread_id = b.id"
    " WHERE r.state IN ('waiting', 'reading') GROUP BY b.id"
)
_SELECT_READING_CHANGES = (
    "SELECT c.page_id, c.from_reading_id, c.to_reading_id, c.cause, c.changed_at,"
    " f.engine_name AS from_engine_name, f.engine_model AS from_engine_model,"
    " f.engine_pipeline_version AS from_engine_pipeline_version,"
    " t.engine_name AS to_engine_name, t.engine_model AS to_engine_model,"
    " t.engine_pipeline_version AS to_engine_pipeline_version"
    " FROM reading_changes c LEFT JOIN readings f ON f.id = c.from_reading_id"
    " JOIN readings t ON t.id = c.to_reading_id"
    " WHERE c.page_id = ? ORDER BY c.id"
)
_SELECT_PAGE_READINGS = (
    "SELECT r.*, EXISTS (SELECT 1 FROM reading_changes c WHERE c.to_reading_id = r.id AND c.cause = ?)"
    " AS is_imported FROM readings r WHERE r.page_id = ?"
)


def _encode_summary(summary: OcrSummary | None) -> str | None:
    return None if summary is None else json.dumps(summary)


def _encode_settings(settings: ReadingSettings | None) -> tuple[bool | None, bool | None, int | None]:
    if settings is None:
        return None, None, None
    return settings.should_unwarp, settings.should_detect_orientation, settings.max_side_pixels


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
            f"{_SELECT_PAGES} WHERE pages.document_id = ? ORDER BY pages.rank, pages.captured_ts, pages.id",
            (document_id,),
        )
        return [build_page_record(row) for row in rows]

    def get_page(self, page_id: str) -> PageRecord | None:
        row = self._database.one(f"{_SELECT_PAGES} WHERE pages.id = ?", (page_id,))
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
        reread_counts = dict.fromkeys(RereadState, 0)
        for row in self._database.all("SELECT state, COUNT(*) AS n FROM rereads GROUP BY state"):
            reread_counts[RereadState(row["state"])] = row["n"]
        document_reread_states = Counter(
            derive_reread_state(build_document_reread_record(row), row["pending_count"])
            for row in self._database.all(_SELECT_DOCUMENT_REREADS_WITH_PENDING_REQUESTS)
        )
        return QueueCounts(
            queued_count=counts["queued"],
            processing_count=counts["processing"],
            error_count=counts["error"],
            done_count=counts["done"],
            reread_waiting_count=reread_counts[RereadState.WAITING],
            reread_reading_count=reread_counts[RereadState.READING],
            reread_failed_count=reread_counts[RereadState.FAILED],
            document_reread_running_count=document_reread_states[DocumentRereadState.RUNNING],
            document_reread_paused_count=document_reread_states[DocumentRereadState.PAUSED],
        )

    def requeue_interrupted_pages(self) -> InterruptedReadings:
        with self._database.transaction():
            requeued_page_count = self._database.execute(
                "UPDATE pages SET status = 'queued' WHERE status = 'processing'"
            ).rowcount
            waiting_again_count = self._database.execute(
                "UPDATE rereads SET state = 'waiting' WHERE state = 'reading'"
            ).rowcount
            return InterruptedReadings(requeued_page_count, waiting_again_count)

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
        with self._database.transaction():
            row = self._database.one(_SELECT_NEXT_QUEUED_PAGE)
            if row is not None:
                self._database.execute("UPDATE pages SET status = 'processing' WHERE id = ?", (row["id"],))
                return build_page_claim(row, is_reread=False)
            row = self._database.one(_SELECT_NEXT_WAITING_REREAD)
            if row is None:
                return None
            self._database.execute("UPDATE rereads SET state = 'reading' WHERE page_id = ?", (row["id"],))
            return build_page_claim(row, is_reread=True)

    def request_reread(self, page_id: str, requested_at: datetime, document_reread_id: int | None = None) -> None:
        self._database.execute(
            "INSERT INTO rereads (page_id, state, attempts, error, requested_ts, document_reread_id)"
            " VALUES (?, 'waiting', 0, NULL, ?, ?)"
            " ON CONFLICT (page_id) DO UPDATE SET state = 'waiting', attempts = 0, error = NULL,"
            " requested_ts = excluded.requested_ts, document_reread_id = excluded.document_reread_id",
            (page_id, requested_at.timestamp(), document_reread_id),
        )

    def link_reread_request(self, page_id: str, document_reread_id: int) -> None:
        self._database.execute(
            "UPDATE rereads SET document_reread_id = ? WHERE page_id = ?", (document_reread_id, page_id)
        )

    def unlink_reread_request(self, page_id: str) -> None:
        self._database.execute("UPDATE rereads SET document_reread_id = NULL WHERE page_id = ?", (page_id,))

    def add_restore_point(self, document_id: str, saved_at: datetime, pages: Sequence[RestorePointPage]) -> int:
        with self._database.transaction():
            restore_point_id = self._insert(
                "INSERT INTO restore_points (document_id, saved_at, saved_ts) VALUES (?, ?, ?)",
                (document_id, timestamps.iso(saved_at), saved_at.timestamp()),
            )
            for page in pages:
                self._database.execute(
                    "INSERT INTO restore_point_pages (restore_point_id, page_id, reading_id, rotation, manual_number,"
                    " excluded, position, kept_at, kept_reading_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        restore_point_id,
                        page.page_id,
                        page.reading_id,
                        page.rotation,
                        page.manual_number,
                        int(page.is_excluded),
                        page.position,
                        page.kept_at,
                        page.kept_reading_id,
                    ),
                )
            return restore_point_id

    def add_document_reread(self, reread: NewDocumentReread) -> int:
        return self._insert(
            "INSERT INTO document_rereads (document_id, restore_point_id, engine_name, engine_model,"
            " engine_pipeline_version, includes_kept, page_count, started_at, started_ts, estimated_seconds_per_page)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                reread.document_id,
                reread.restore_point_id,
                reread.engine.name,
                reread.engine.model,
                reread.engine.pipeline_version,
                int(reread.includes_kept),
                reread.page_count,
                timestamps.iso(reread.started_at),
                reread.started_at.timestamp(),
                reread.estimated_seconds_per_page,
            ),
        )

    def _insert(self, sql: str, params: Sequence[object]) -> int:
        row_id = self._database.execute(sql, params).lastrowid
        if row_id is None:
            raise RuntimeError("SQLite gave no id to the inserted row")
        return row_id

    def pause_document_reread(self, document_reread_id: int, paused_at: datetime) -> None:
        self._database.execute(
            "UPDATE document_rereads SET paused_at = ? WHERE id = ?", (timestamps.iso(paused_at), document_reread_id)
        )

    def resume_document_reread(self, document_reread_id: int) -> None:
        self._database.execute("UPDATE document_rereads SET paused_at = NULL WHERE id = ?", (document_reread_id,))

    def cancel_document_reread(self, document_reread_id: int, canceled_at: datetime) -> None:
        self._database.execute(
            "UPDATE document_rereads SET canceled_at = ? WHERE id = ?",
            (timestamps.iso(canceled_at), document_reread_id),
        )

    def delete_canceled_reread_requests(self) -> frozenset[str]:
        rows = self._database.all(
            "DELETE FROM rereads WHERE state = 'waiting'"
            " AND document_reread_id IN (SELECT id FROM document_rereads WHERE canceled_at IS NOT NULL)"
            " RETURNING page_id"
        )
        return frozenset(row["page_id"] for row in rows)

    def get_latest_document_reread(self, document_id: str) -> DocumentRereadRecord | None:
        row = self._database.one(
            "SELECT * FROM document_rereads WHERE document_id = ? ORDER BY id DESC LIMIT 1", (document_id,)
        )
        return build_document_reread_record(row) if row else None

    def count_reread_requests(self, document_reread_id: int) -> RereadRequestCounts:
        (row,) = self._database.all(
            "SELECT COALESCE(SUM(state IN ('waiting', 'reading')), 0) AS pending_count,"
            " COALESCE(SUM(state = 'failed'), 0) AS failed_count"
            " FROM rereads WHERE document_reread_id = ?",
            (document_reread_id,),
        )
        return RereadRequestCounts(pending_count=int(row["pending_count"]), failed_count=int(row["failed_count"]))

    def list_reread_durations(self, document_reread_id: int) -> list[float | None]:
        rows = self._database.all(
            "SELECT json_extract(r.summary, '$.duration_s') AS duration_seconds"
            " FROM document_rereads d JOIN pages p ON p.document_id = d.document_id JOIN readings r ON r.page_id = p.id"
            " WHERE d.id = ? AND r.engine_name IS d.engine_name AND r.engine_model IS d.engine_model"
            " AND r.engine_pipeline_version IS d.engine_pipeline_version AND r.created_ts >= d.started_ts",
            (document_reread_id,),
        )
        return [None if row["duration_seconds"] is None else float(row["duration_seconds"]) for row in rows]

    def list_reading_costs(self, engine: EngineIdentity) -> list[ReadingCost]:
        rows = self._database.all(
            "SELECT json_extract(r.summary, '$.duration_s') AS duration_seconds,"
            " (SELECT COALESCE(SUM(f.size_bytes), 0) FROM reading_files f WHERE f.reading_id = r.id) AS size_bytes"
            " FROM readings r"
            " WHERE r.engine_name IS ? AND r.engine_model IS ? AND r.engine_pipeline_version IS ?",
            (engine.name, engine.model, engine.pipeline_version),
        )
        return [
            ReadingCost(
                duration_seconds=None if row["duration_seconds"] is None else float(row["duration_seconds"]),
                size_bytes=int(row["size_bytes"]),
            )
            for row in rows
        ]

    def sum_current_reading_sizes(self, document_id: str) -> Mapping[str, int]:
        rows = self._database.all(
            "SELECT p.id, SUM(f.size_bytes) AS size_bytes"
            " FROM pages p JOIN reading_files f ON f.reading_id = p.reading_id"
            " WHERE p.document_id = ? GROUP BY p.id",
            (document_id,),
        )
        return {row["id"]: int(row["size_bytes"]) for row in rows}

    def end_reread_attempt(self, claim: PageClaim, outcome: RereadOutcome) -> bool:
        return (
            self._database.execute(
                "UPDATE rereads SET state = ?, attempts = ?, error = ? WHERE page_id = ? AND state = 'reading'"
                " AND EXISTS (SELECT 1 FROM pages WHERE id = rereads.page_id AND generation = ? AND status = 'done')",
                (outcome.state.value, outcome.attempt_count, outcome.error, claim.page_id, claim.generation),
            ).rowcount
            > 0
        )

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
                "UPDATE pages SET status = 'done', error = NULL, attempts = 0 WHERE id = ?", (claim.page_id,)
            )
            self._make_reading_current(claim.page_id, reading)
            return True

    def complete_reread(self, claim: PageClaim, reading: NewReading) -> bool:
        with self._database.transaction():
            is_current = self._database.one(
                "SELECT 1 FROM pages JOIN rereads ON rereads.page_id = pages.id"
                " WHERE pages.id = ? AND pages.generation = ? AND pages.status = 'done' AND rereads.state = 'reading'",
                (claim.page_id, claim.generation),
            )
            if is_current is None:
                return False
            self._insert_reading(claim.page_id, reading)
            self._make_reading_current(claim.page_id, reading)
            self._database.execute("DELETE FROM rereads WHERE page_id = ?", (claim.page_id,))
            return True

    def _make_reading_current(self, page_id: str, reading: NewReading) -> None:
        self._database.execute(
            "UPDATE pages SET detected_numbers = ?, ocr = ?, reading_id = ? WHERE id = ?",
            (json.dumps(list(reading.detected_numbers)), _encode_summary(reading.summary), reading.id, page_id),
        )

    def choose_reading(self, page_id: str, reading: ReadingRecord, chosen_at: datetime) -> None:
        with self._database.transaction():
            self._database.execute(
                "UPDATE pages SET detected_numbers = ?, ocr = ?, reading_id = ?, kept_at = ?, kept_reading_id = ?"
                " WHERE id = ?",
                (
                    json.dumps(list(reading.detected_numbers)),
                    _encode_summary(reading.summary),
                    reading.id,
                    timestamps.iso(chosen_at),
                    reading.id,
                    page_id,
                ),
            )
            self._database.execute("DELETE FROM rereads WHERE page_id = ?", (page_id,))

    def end_kept_state(self, page_id: str) -> None:
        self._database.execute("UPDATE pages SET kept_at = NULL, kept_reading_id = NULL WHERE id = ?", (page_id,))

    def adopt_reading(self, page_id: str, reading: NewReading) -> None:
        with self._database.transaction():
            self._insert_reading(page_id, reading)
            self._database.execute("UPDATE pages SET reading_id = ? WHERE id = ?", (reading.id, page_id))

    def _insert_reading(self, page_id: str, reading: NewReading) -> None:
        self._database.execute(
            "INSERT INTO readings (id, page_id, engine_name, engine_model, engine_pipeline_version, rotation,"
            " detected_numbers, summary, created_at, created_ts, unwarp, detect_orientation, max_side_pixels)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                *_encode_settings(reading.settings),
            ),
        )
        for file in reading.files:
            self._database.execute(
                "INSERT INTO reading_files (reading_id, path, sha256, size_bytes) VALUES (?, ?, ?, ?)",
                (reading.id, file.path, file.sha256, file.size_bytes),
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

    def list_page_readings(self, page_id: str) -> list[ListedReading]:
        rows = self._database.all(
            f"{_SELECT_PAGE_READINGS} ORDER BY r.created_ts, r.id", (ReadingChangeCause.ADOPTION.value, page_id)
        )
        file_rows = self._database.all(
            "SELECT f.reading_id, f.path, f.sha256, f.size_bytes FROM reading_files f"
            " JOIN readings r ON r.id = f.reading_id WHERE r.page_id = ? ORDER BY f.path",
            (page_id,),
        )
        file_rows_by_reading: dict[str, list[sqlite3.Row]] = {row["id"]: [] for row in rows}
        for file_row in file_rows:
            file_rows_by_reading[file_row["reading_id"]].append(file_row)
        return [
            ListedReading(
                reading=build_reading_record(row, file_rows_by_reading[row["id"]]), is_imported=bool(row["is_imported"])
            )
            for row in rows
        ]

    def get_page_reading(self, page_id: str, reading_id: str) -> ListedReading | None:
        row = self._database.one(
            f"{_SELECT_PAGE_READINGS} AND r.id = ?", (ReadingChangeCause.ADOPTION.value, page_id, reading_id)
        )
        if row is None:
            return None
        file_rows = self._database.all(
            "SELECT path, sha256, size_bytes FROM reading_files WHERE reading_id = ? ORDER BY path", (reading_id,)
        )
        return ListedReading(reading=build_reading_record(row, file_rows), is_imported=bool(row["is_imported"]))

    def record_reading_change(self, change: ReadingChange) -> None:
        self._database.execute(
            "INSERT INTO reading_changes (page_id, from_reading_id, to_reading_id, cause, changed_at, changed_ts)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                change.page_id,
                change.from_reading_id,
                change.to_reading_id,
                change.cause.value,
                timestamps.iso(change.changed_at),
                change.changed_at.timestamp(),
            ),
        )

    def list_reading_changes(self, page_id: str) -> list[ReadingChangeRecord]:
        rows = self._database.all(_SELECT_READING_CHANGES, (page_id,))
        return [build_reading_change_record(row) for row in rows]

    def list_reading_ids(self, page_id: str) -> list[str]:
        return [row["id"] for row in self._database.all("SELECT id FROM readings WHERE page_id = ?", (page_id,))]

    def requeue_page(self, page_id: str) -> None:
        with self._database.transaction():
            self._database.execute(
                "UPDATE pages SET status = 'queued', error = NULL, attempts = 0, generation = generation + 1"
                " WHERE id = ?",
                (page_id,),
            )
            self._database.execute("DELETE FROM rereads WHERE page_id = ?", (page_id,))
