"""The rows of the SQLite database, read into the records of documents, pages, readings, the lines of the readings'
journal and the re-reads of whole books, and the summary of a document's layout written into them."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence

from ...domain.document_rereads import DocumentRereadRecord
from ...domain.documents import LayoutSummary
from ...domain.ordering import Coverage, PageNumber
from ...domain.reading_journal import JournalReading, ReadingChangeCause, ReadingChangeRecord
from ...domain.readings import EngineIdentity
from ...domain.records import (
    DocumentRecord,
    DocumentStats,
    KeptState,
    PageClaim,
    PageRecord,
    ReadingFile,
    ReadingRecord,
    ReadingSettings,
    RereadRequest,
    RereadState,
    ScanRecord,
)


def build_document_stats(stats: Mapping[str, int]) -> DocumentStats:
    return DocumentStats(
        page_count=stats.get("pages", 0),
        done_count=stats.get("done", 0),
        queued_count=stats.get("queued", 0),
        processing_count=stats.get("processing", 0),
        error_count=stats.get("error", 0),
        excluded_count=stats.get("excluded", 0),
        duplicate_count=stats.get("duplicates", 0),
    )


def encode_layout_summary(summary: LayoutSummary) -> str:
    return json.dumps(
        {
            "stats": {
                "pages": summary.stats.page_count,
                "done": summary.stats.done_count,
                "queued": summary.stats.queued_count,
                "processing": summary.stats.processing_count,
                "error": summary.stats.error_count,
                "excluded": summary.stats.excluded_count,
                "duplicates": summary.stats.duplicate_count,
            },
            "coverage": summary.coverage.to_json(),
            "cover_page_id": summary.cover_page_id,
            "pages_in_document": summary.pages_in_document,
        }
    )


def build_document_record(row: sqlite3.Row) -> DocumentRecord:
    layout = json.loads(row["layout"])
    coverage = layout.get("coverage") or {}
    return DocumentRecord(
        id=row["id"],
        slug=row["slug"],
        title=row["title"],
        author=row["author"],
        kind=row["kind"],
        notes=row["notes"],
        unwarp=bool(row["unwarp"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        stats=build_document_stats(layout.get("stats") or {}),
        coverage=Coverage(
            ranges=tuple((start, end) for start, end in coverage.get("ranges", [])),
            unnumbered=coverage.get("unnumbered", 0),
        ),
        cover_page_id=layout.get("cover_page_id"),
        pages_in_document=layout.get("pages_in_document", 0),
    )


def build_page_record(row: sqlite3.Row) -> PageRecord:
    number = None
    if row["number"] is not None:
        number = PageNumber(row["number"], row["number_end"], bool(row["front_matter"]))
    scan_record = None
    if row["scan_sha256"] is not None:
        scan_record = ScanRecord(sha256=row["scan_sha256"], size_bytes=row["scan_size_bytes"])
    return PageRecord(
        id=row["id"],
        document_id=row["document_id"],
        key=row["key"],
        scan_ext=row["scan_ext"],
        scan_record=scan_record,
        reading_id=row["reading_id"],
        reading_engine=_build_reading_engine(row),
        session_id=row["session_id"],
        seq=row["seq"],
        captured_at=row["captured_at"],
        captured_ts=row["captured_ts"],
        uploaded_at=row["uploaded_at"],
        width=row["width"],
        height=row["height"],
        status=row["status"],
        error=row["error"],
        attempts=row["attempts"],
        generation=row["generation"],
        rotation=row["rotation"],
        excluded=bool(row["excluded"]),
        hint_number=row["hint_number"],
        manual_number=row["manual_number"],
        detected_numbers=tuple(json.loads(row["detected_numbers"])),
        ocr=json.loads(row["ocr"]) if row["ocr"] else None,
        position=row["position"],
        number=number,
        number_source=row["number_source"],
        duplicate_of=row["duplicate_of"],
        in_document=bool(row["in_document"]),
        placement=row["placement"],
        rank=row["rank"],
        reread=_build_reread_request(row),
        kept=_build_kept_state(row),
    )


def _build_reread_request(row: sqlite3.Row) -> RereadRequest | None:
    """The joined request's columns are read under their aliases, since the pages' own `error` and `attempts` share
    their names."""
    if row["reread_state"] is None:
        return None
    return RereadRequest(
        state=RereadState(row["reread_state"]),
        error=row["reread_error"],
        document_reread_id=row["reread_document_reread_id"],
    )


def _build_kept_state(row: sqlite3.Row) -> KeptState | None:
    """The kept reading's engine columns are read under aliases, since the current reading's share their names."""
    if row["kept_reading_id"] is None:
        return None
    return KeptState(
        kept_at=row["kept_at"],
        reading_id=row["kept_reading_id"],
        engine=EngineIdentity(
            name=row["kept_engine_name"],
            model=row["kept_engine_model"],
            pipeline_version=row["kept_engine_pipeline_version"],
        ),
    )


def _build_reading_engine(row: sqlite3.Row) -> EngineIdentity | None:
    """The joined reading's three columns are null both for a page without a reading and for a reading whose engine
    declared nothing: only the page's own reference to its reading tells the two apart."""
    if row["reading_id"] is None:
        return None
    return _read_engine_columns(row)


def _read_engine_columns(row: sqlite3.Row) -> EngineIdentity:
    return EngineIdentity(
        name=row["engine_name"], model=row["engine_model"], pipeline_version=row["engine_pipeline_version"]
    )


def build_reading_record(row: sqlite3.Row, file_rows: Sequence[sqlite3.Row]) -> ReadingRecord:
    return ReadingRecord(
        id=row["id"],
        page_id=row["page_id"],
        engine=_read_engine_columns(row),
        rotation=row["rotation"],
        settings=_read_settings_columns(row),
        detected_numbers=tuple(json.loads(row["detected_numbers"])),
        summary=json.loads(row["summary"]) if row["summary"] else None,
        created_at=row["created_at"],
        files=tuple(
            ReadingFile(path=file_row["path"], sha256=file_row["sha256"], size_bytes=file_row["size_bytes"])
            for file_row in file_rows
        ),
    )


def _read_settings_columns(row: sqlite3.Row) -> ReadingSettings | None:
    if row["max_side_pixels"] is None:
        return None
    return ReadingSettings(
        should_unwarp=bool(row["unwarp"]),
        should_detect_orientation=bool(row["detect_orientation"]),
        max_side_pixels=row["max_side_pixels"],
    )


def build_reading_change_record(row: sqlite3.Row) -> ReadingChangeRecord:
    return ReadingChangeRecord(
        page_id=row["page_id"],
        from_reading=None if row["from_reading_id"] is None else _build_journal_reading(row, "from"),
        to_reading=_build_journal_reading(row, "to"),
        cause=ReadingChangeCause(row["cause"]),
        changed_at=row["changed_at"],
    )


def _build_journal_reading(row: sqlite3.Row, side: str) -> JournalReading:
    """Both joined readings have the same columns, so each side's are read under aliases that it prefixes."""
    return JournalReading(
        id=row[f"{side}_reading_id"],
        engine=EngineIdentity(
            name=row[f"{side}_engine_name"],
            model=row[f"{side}_engine_model"],
            pipeline_version=row[f"{side}_engine_pipeline_version"],
        ),
    )


def build_page_claim(row: sqlite3.Row, *, is_reread: bool) -> PageClaim:
    return PageClaim(
        page_id=row["id"],
        document_id=row["document_id"],
        generation=row["generation"],
        attempts=row["attempts"],
        key=row["key"],
        slug=row["slug"],
        scan_ext=row["scan_ext"],
        rotation=row["rotation"],
        unwarp=bool(row["unwarp"]),
        is_reread=is_reread,
    )


def build_document_reread_record(row: sqlite3.Row) -> DocumentRereadRecord:
    return DocumentRereadRecord(
        id=row["id"],
        document_id=row["document_id"],
        restore_point_id=row["restore_point_id"],
        engine=_read_engine_columns(row),
        includes_kept=bool(row["includes_kept"]),
        page_count=row["page_count"],
        started_at=row["started_at"],
        estimated_seconds_per_page=row["estimated_seconds_per_page"],
        paused_at=row["paused_at"],
        canceled_at=row["canceled_at"],
    )
