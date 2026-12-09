"""A page's rules: its key, the range of its numbers and of its seq, its OCR attempts, the longest error that a rebuild
takes, and the summary of its OCR, the
orientation the sandbox detects, and the rotation and the moment of an OCR output that an older library holds."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from . import timestamps
from .records import OcrSummary

MAX_OCR_RETRIES = 3
MIN_PAGE_NUMBER = 1
MAX_PAGE_NUMBER = 9999
MIN_SEQ = 0
MAX_SEQ = 1_000_000
PAGE_STATUSES = ("queued", "processing", "done", "error")
PAGE_ROTATIONS_DEGREES = (0, 90, 180, 270)
_PAGE_ID_PREFIX_LENGTHS = (8, 12, 16, 32)
_COMPACT_MOMENT_LENGTH = len("YYYYMMDD-HHMMSS")
#: The longest key that propose_page_keys makes: a longer one would make each publication of its document fail on a
#: name longer than a filesystem takes.
MAX_PAGE_KEY_LENGTH = _COMPACT_MOMENT_LENGTH + len("_") + max(_PAGE_ID_PREFIX_LENGTHS)
#: The longest page error that a rebuild takes from a book.json, so that a file that someone else wrote puts no
#: unbounded text into a page that the HTTP API serves. A longer one is cut, not refused: the OCR loop records the text
#: of an exception without a bound, so the api itself may have written it.
MAX_PAGE_ERROR_LENGTH = 4096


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
