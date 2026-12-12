"""JSON shapes of the Document and Page objects, of a page's journal, of its readings and of their comparison, and of
the preview and the progress of a book's re-read (docs/API.md)."""

from __future__ import annotations

from ...application.document_readings import DocumentReadings
from ...application.document_rereads import RereadPreview, RereadPreviewGroup
from ...application.page_readings import ComparedReadingTexts, PageReading, PageReadingText
from ...domain.document_rereads import DocumentRereadProgress
from ...domain.reading_journal import JournalReading, ReadingChangeRecord
from ...domain.readings import EngineIdentity
from ...domain.records import DocumentRecord, KeptState, PageRecord, ReadingSettings, RereadRequest, RereadState
from .reading_comparison import ComparedSide, ReadingComparison

_OCR_FIELDS = ("engine", "duration_s", "at", "images", "chars")


def document_json(document: DocumentRecord, library_host_path: str) -> dict[str, object]:
    return {
        "id": document.id,
        "slug": document.slug,
        "title": document.title,
        "author": document.author,
        "kind": document.kind,
        "notes": document.notes,
        "unwarp": document.unwarp,
        "created_at": document.created_at,
        "updated_at": document.updated_at,
        "stats": {
            "pages": document.stats.page_count,
            "done": document.stats.done_count,
            "queued": document.stats.queued_count,
            "processing": document.stats.processing_count,
            "error": document.stats.error_count,
            "excluded": document.stats.excluded_count,
            "duplicates": document.stats.duplicate_count,
        },
        "coverage": document.coverage.to_json(),
        "cover_thumb_url": f"/api/pages/{document.cover_page_id}/thumb" if document.cover_page_id else None,
        "folder": f"{library_host_path.rstrip('/')}/{document.slug}",
    }


def page_json(page: PageRecord) -> dict[str, object]:
    width, height = page.displayed_size
    done = page.status == "done"
    return {
        "id": page.id,
        "document_id": page.document_id,
        "key": page.key,
        "session_id": page.session_id,
        "seq": page.seq,
        "captured_at": page.captured_at,
        "uploaded_at": page.uploaded_at,
        "status": page.status,
        "error": page.error if page.status == "error" else None,
        "number": page.number.value if page.number else None,
        "number_end": page.number.end if page.number else None,
        "page_label": page.number.label if page.number else None,
        "number_source": page.number_source,
        "detected_numbers": list(page.detected_numbers),
        "hint_number": page.hint_number,
        "manual_number": page.manual_number,
        "excluded": page.excluded,
        "duplicate_of": page.duplicate_of,
        "in_document": page.in_document,
        "position": page.position,
        "placement": page.placement,
        "rotation": page.rotation,
        "width": width,
        "height": height,
        "ocr": {name: page.ocr.get(name) for name in _OCR_FIELDS} if done and page.ocr else None,
        "reading_engine": None if page.reading_engine is None else _engine_identity_json(page.reading_engine),
        "reread": None if page.reread is None else _reread_json(page.reread),
        "kept": None if page.kept is None else _kept_json(page.kept),
        "thumb_url": f"/api/pages/{page.id}/thumb",
        "image_url": f"/api/pages/{page.id}/image",
    }


def _kept_json(kept: KeptState) -> dict[str, object]:
    return {"at": kept.kept_at, "reading_id": kept.reading_id, "engine": _engine_identity_json(kept.engine)}


def _reread_json(request: RereadRequest) -> dict[str, object]:
    return {
        "state": request.state.value,
        "error": request.error if request.state is RereadState.FAILED else None,
        "document_reread_id": request.document_reread_id,
    }


def journal_json(page_id: str, changes: list[ReadingChangeRecord]) -> dict[str, object]:
    return {
        "page_id": page_id,
        "changes": [
            {
                "from_reading": None if change.from_reading is None else _journal_reading_json(change.from_reading),
                "to_reading": _journal_reading_json(change.to_reading),
                "cause": change.cause.value,
                "changed_at": change.changed_at,
            }
            for change in changes
        ],
    }


def _journal_reading_json(reading: JournalReading) -> dict[str, object]:
    return {"id": reading.id, "engine": _engine_identity_json(reading.engine)}


def page_readings_json(page_id: str, page_readings: list[PageReading]) -> dict[str, object]:
    return {"page_id": page_id, "readings": [_page_reading_json(page_reading) for page_reading in page_readings]}


def page_reading_text_json(text: PageReadingText) -> dict[str, object]:
    return {**_page_reading_json(text.page_reading), "markdown": text.markdown}


def reading_comparison_json(texts: ComparedReadingTexts, comparison: ReadingComparison) -> dict[str, object]:
    return {
        "current": _compared_side_json(texts.current.page_reading.reading.id, comparison.current),
        "picked": _compared_side_json(texts.picked.page_reading.reading.id, comparison.picked),
        "is_marked": comparison.is_marked,
    }


def _compared_side_json(reading_id: str, side: ComparedSide) -> dict[str, object]:
    return {"reading_id": reading_id, "html": side.html, "characters": side.character_count}


def _page_reading_json(page_reading: PageReading) -> dict[str, object]:
    reading = page_reading.reading
    return {
        "id": reading.id,
        "created_at": reading.created_at,
        "engine": _engine_identity_json(reading.engine),
        "rotation": reading.rotation,
        "settings": None if reading.settings is None else _reading_settings_json(reading.settings),
        "current": page_reading.is_current,
        "imported": page_reading.is_imported,
        "matches_page_rotation": page_reading.matches_page_rotation,
    }


def _reading_settings_json(settings: ReadingSettings) -> dict[str, object]:
    return {
        "unwarp": settings.should_unwarp,
        "detect_orientation": settings.should_detect_orientation,
        "max_side_pixels": settings.max_side_pixels,
    }


def _engine_identity_json(identity: EngineIdentity) -> dict[str, object]:
    return {"name": identity.name, "model": identity.model, "pipeline_version": identity.pipeline_version}


def readings_json(readings: DocumentReadings) -> dict[str, object]:
    summary = readings.summary
    return {
        "current_engine": None if summary.current_engine is None else _engine_identity_json(summary.current_engine),
        "engines": [
            {"engine": _engine_identity_json(entry.engine), "pages": entry.page_count, "current": entry.is_current}
            for entry in summary.engines
        ],
        "stale_pages": summary.stale_page_count,
        "rereadable_pages": readings.rereadable_page_count,
    }


def document_reread_json(progress: DocumentRereadProgress) -> dict[str, object]:
    reread = progress.reread
    return {
        "id": reread.id,
        "state": progress.state.value,
        "engine": _engine_identity_json(reread.engine),
        "page_count": reread.page_count,
        "done_count": progress.done_count,
        "failed_count": progress.failed_count,
        "seconds_left": progress.seconds_left,
        "started_at": reread.started_at,
    }


def reread_preview_json(preview: RereadPreview) -> dict[str, object]:
    return {
        "engine": _engine_identity_json(preview.engine),
        "seconds_per_page": preview.seconds_per_page,
        "pages": _reread_preview_group_json(preview.pages),
        "kept_pages": _reread_preview_group_json(preview.kept_pages),
    }


def _reread_preview_group_json(group: RereadPreviewGroup) -> dict[str, object]:
    return {
        "engines": [
            {"engine": _engine_identity_json(entry.engine), "pages": entry.page_count}
            for entry in group.pages.engines_left
        ],
        "page_count": group.pages.page_count,
        "added_bytes": group.cost.added_bytes,
        "estimated_seconds": group.cost.estimated_seconds,
    }
