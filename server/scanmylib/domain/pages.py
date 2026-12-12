"""A page's rules: its key, the range of its numbers and of its seq, its OCR attempts, whether the OCR loop's claim on
it is still current, and the summary of its OCR, the settings that a reading of it asks for, the orientation the
sandbox detects among them, whether a reading was made at its current rotation, whether its owner may choose one of its
readings and whether the page is still as that choice saw it, and the rotation and the moment of an OCR output that an
older library holds."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from . import timestamps
from .records import OcrSummary, PageClaim, PageRecord, ReadingSettings, RereadState

MAX_OCR_RETRIES = 3
MIN_PAGE_NUMBER = 1
MAX_PAGE_NUMBER = 9999
MIN_SEQ = 0
MAX_SEQ = 1_000_000
_PAGE_ID_PREFIX_LENGTHS = (8, 12, 16, 32)


@dataclass(frozen=True)
class AttemptOutcome:
    status: str
    attempt_count: int
    error: str | None


def conclude_failed_attempt(previous_attempt_count: int, message: str, *, is_retryable: bool) -> AttemptOutcome:
    attempt_count = previous_attempt_count + 1
    if is_retryable and attempt_count <= MAX_OCR_RETRIES:
        return AttemptOutcome("queued", attempt_count, None)
    return AttemptOutcome("error", attempt_count, message)


def conclude_released_attempt(attempt_count: int) -> AttemptOutcome:
    return AttemptOutcome("queued", attempt_count, None)


def is_claim_current(claim: PageClaim, page: PageRecord) -> bool:
    if page.generation != claim.generation:
        return False
    if claim.is_reread:
        return page.status == "done" and page.reread is not None and page.reread.state is RereadState.READING
    return page.status == "processing"


def propose_page_keys(captured_at: datetime, page_id: str) -> tuple[str, ...]:
    hex_id = page_id.replace("-", "")
    return tuple(f"{timestamps.compact(captured_at)}_{hex_id[:length]}" for length in _PAGE_ID_PREFIX_LENGTHS)


def summarize_ocr(
    *, engine: str, markdown: str, image_count: int, duration_seconds: float, finished_at: datetime
) -> OcrSummary:
    return {
        "engine": engine.lower(),
        "model": engine,
        "duration_s": round(duration_seconds, 2),
        "at": timestamps.iso(finished_at),
        "images": image_count,
        "chars": len(markdown),
    }


def recall_rotation_of_ocr_output(status: str, rotation_degrees: int) -> int | None:
    """The rotation under which the OCR output that a page shows was read, for an output that nothing recorded it
    for: the page's own once it is read, and unknown otherwise, since a page queued again after a rotation still
    shows the output of its earlier one."""
    return rotation_degrees if status == "done" else None


def date_ocr_output(summary: OcrSummary | None, found_at: datetime) -> datetime:
    """The moment an OCR output was made, for an output that nothing dated: the one its page's summary gives, and
    the moment it was found when the page has no summary, or one whose moment does not read."""
    written_moment = None if summary is None else summary.get("at")
    if not isinstance(written_moment, str):
        return found_at
    try:
        moment = datetime.fromisoformat(written_moment)
    except ValueError:
        return found_at
    return found_at if moment.utcoffset() is None else moment


def should_detect_orientation(rotation_degrees: int) -> bool:
    return rotation_degrees == 0


def choose_reading_settings(claim: PageClaim, max_side_pixels: int) -> ReadingSettings:
    return ReadingSettings(
        should_unwarp=claim.unwarp,
        should_detect_orientation=should_detect_orientation(claim.rotation),
        max_side_pixels=max_side_pixels,
    )


def matches_page_rotation(reading_rotation_degrees: int | None, page_rotation_degrees: int) -> bool:
    """A reading whose rotation is unknown may have been made at any rotation, so it matches none."""
    return reading_rotation_degrees is not None and reading_rotation_degrees == page_rotation_degrees


def find_reading_choice_refusal(page: PageRecord, reading_rotation_degrees: int | None) -> str | None:
    """A reading under way would replace the one the owner chose, and the text of a reading made at another rotation
    would not be the text of the page as it is turned."""
    if page.status in ("queued", "processing"):
        return "the page is being read"
    if page.status != "done":
        return "the page is not read: its last reading failed"
    if not matches_page_rotation(reading_rotation_degrees, page.rotation):
        return "the reading was made at another rotation of the page"
    return None


def is_page_as_seen(page_as_seen: PageRecord, page: PageRecord) -> bool:
    """A change of rotation, or a page queued again, takes no document's lock, so a choice of reading finds out only
    by reading the page again whether it is still the page it checked."""
    return (page.generation, page.status, page.rotation, page.reading_id) == (
        page_as_seen.generation,
        page_as_seen.status,
        page_as_seen.rotation,
        page_as_seen.reading_id,
    )
