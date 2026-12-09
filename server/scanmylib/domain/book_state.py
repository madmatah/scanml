"""Everything the database holds of one book, a document of any kind: its metadata, its pages with their state, and the
readings of each page with what they were read with, but what the layout computes from the rest and what only a run of
the api needs. Each moment is the text that the API shows and, where the database keeps one, the number that orders
it."""

from __future__ import annotations

from dataclasses import dataclass

from .readings import EngineIdentity
from .records import OcrSummary, ReadingFile, ScanRecord


@dataclass(frozen=True)
class BookDocument:
    id: str
    slug: str
    title: str
    author: str
    kind: str
    notes: str
    unwarp: bool
    created_at: str
    updated_at: str
    updated_at_unix_seconds: float


@dataclass(frozen=True)
class BookReading:
    id: str
    engine: EngineIdentity
    rotation: int | None
    detected_numbers: tuple[str, ...]
    summary: OcrSummary | None
    created_at: str
    created_at_unix_seconds: float
    files: tuple[ReadingFile, ...]


@dataclass(frozen=True)
class BookPage:
    id: str
    key: str
    scan_extension: str
    #: None until the page's scan is in the store.
    scan_record: ScanRecord | None
    width: int
    height: int
    session_id: str | None
    seq: int | None
    captured_at: str
    captured_at_unix_seconds: float
    uploaded_at: str
    uploaded_at_unix_seconds: float
    status: str
    error: str | None
    attempts: int
    rotation: int
    excluded: bool
    hint_number: int | None
    manual_number: int | None
    position: float | None
    detected_numbers: tuple[str, ...]
    ocr: OcrSummary | None
    current_reading_id: str | None
    #: The current reading and the earlier ones, by their moment, then by id.
    readings: tuple[BookReading, ...]


@dataclass(frozen=True)
class BookState:
    document: BookDocument
    #: In the catalog's order, the reading order first.
    pages: tuple[BookPage, ...]
