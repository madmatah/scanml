"""The rows of the SQLite database, read into the records of documents and pages, and the summary of a document's layout
written into them."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping

from ...domain.documents import LayoutSummary
from ...domain.ordering import Coverage, PageNumber
from ...domain.records import DocumentRecord, DocumentStats, PageClaim, PageRecord, ScanRecord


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
    )


def build_page_claim(row: sqlite3.Row) -> PageClaim:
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
    )
