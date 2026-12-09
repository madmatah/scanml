"""The book of the committed example of version 1 of book.json, book_file_version_1.json, which the api writes byte for
byte and reads back, and the same book under other ids, for the tests of a store that holds several books."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from scanmylib.domain.book_state import BookDocument, BookPage, BookReading, BookState
from scanmylib.domain.readings import EngineIdentity
from scanmylib.domain.records import ReadingFile, ScanRecord

COMMITTED_VERSION_1_FILE = Path(__file__).parent / "book_file_version_1.json"
DOCUMENT_ID = "0a000000-0000-4000-8000-000000000000"
READ_PAGE_ID = "1a000000-0000-4000-8000-000000000000"
READ_PAGE_KEY = "20261209-100102_1a000000"
FAILED_PAGE_ID = "1b000000-0000-4000-8000-000000000000"
ADOPTED_READING_ID = "4a000000-0000-4000-8000-000000000000"
LATER_READING_ID = "4b000000-0000-4000-8000-000000000000"
VERSION_1_BOOK = BookState(
    document=BookDocument(
        id=DOCUMENT_ID,
        slug="sample-cafe-guide",
        title="Sample Café Guide",
        author="Jane Doe",
        kind="book",
        notes="Bought second-hand.\nThe cover is torn.",
        unwarp=True,
        created_at="2026-12-09T10:00:00+01:00",
        updated_at="2026-12-09T10:05:00+01:00",
        updated_at_unix_seconds=1796807100.123456,
    ),
    pages=(
        BookPage(
            id=READ_PAGE_ID,
            key=READ_PAGE_KEY,
            scan_extension="jpg",
            scan_record=ScanRecord(sha256="a1" * 32, size_bytes=123456),
            width=3000,
            height=4000,
            session_id="5e000000-0000-4000-8000-000000000000",
            seq=0,
            captured_at="2026-12-09T10:01:02+01:00",
            captured_at_unix_seconds=1796806862.5,
            uploaded_at="2026-12-09T10:01:10+01:00",
            uploaded_at_unix_seconds=1796806870.25,
            status="done",
            error=None,
            attempts=0,
            rotation=90,
            excluded=False,
            hint_number=11,
            manual_number=12,
            position=12.5,
            detected_numbers=("12",),
            ocr={
                "engine": "example-ocr",
                "model": "ExampleOCR-1",
                "duration_s": 3.2,
                "at": "2026-12-09T10:03:00+01:00",
                "images": 1,
                "chars": 1800,
            },
            current_reading_id=LATER_READING_ID,
            readings=(
                BookReading(
                    id=ADOPTED_READING_ID,
                    engine=EngineIdentity(name=None, model=None, pipeline_version=None),
                    rotation=None,
                    detected_numbers=(),
                    summary=None,
                    created_at="2026-12-09T10:01:30+01:00",
                    created_at_unix_seconds=1796806890.0,
                    files=(ReadingFile(f"pages/{READ_PAGE_KEY}.md", "b2" * 32, 1500),),
                ),
                BookReading(
                    id=LATER_READING_ID,
                    engine=EngineIdentity(name="example-ocr", model="ExampleOCR-1", pipeline_version="1.0"),
                    rotation=90,
                    detected_numbers=("12",),
                    summary={
                        "engine": "example-ocr",
                        "model": "ExampleOCR-1",
                        "duration_s": 3.2,
                        "at": "2026-12-09T10:03:00+01:00",
                        "images": 1,
                        "chars": 1800,
                    },
                    created_at="2026-12-09T10:03:00+01:00",
                    created_at_unix_seconds=1796806980.75,
                    files=(
                        ReadingFile(f"images/{READ_PAGE_KEY}_1.jpg", "c3" * 32, 20480),
                        ReadingFile(f"ocr/{READ_PAGE_KEY}.json", "d4" * 32, 4096),
                        ReadingFile(f"pages/{READ_PAGE_KEY}.md", "e5" * 32, 1800),
                    ),
                ),
            ),
        ),
        BookPage(
            id=FAILED_PAGE_ID,
            key="20261209-095800_1b000000",
            scan_extension="png",
            scan_record=None,
            width=2480,
            height=3508,
            session_id=None,
            seq=None,
            captured_at="2026-12-09T09:58:00+01:00",
            captured_at_unix_seconds=1796806680.0,
            uploaded_at="2026-12-09T10:00:15+01:00",
            uploaded_at_unix_seconds=1796806815.0,
            status="error",
            error="OCR failed: the sandbox did not answer in time",
            attempts=3,
            rotation=0,
            excluded=True,
            hint_number=None,
            manual_number=None,
            position=None,
            detected_numbers=(),
            ocr=None,
            current_reading_id=None,
            readings=(),
        ),
    ),
)


def relabel_book(book: BookState, identifiers: Mapping[str, str], slug: str) -> BookState:
    """The same book under the ids that the mapping gives in place of its own, and another slug, so that a store holds
    it beside the first without sharing an id or a slug with it."""
    return replace(
        book,
        document=replace(book.document, id=identifiers[book.document.id], slug=slug),
        pages=tuple(
            replace(
                page,
                id=identifiers[page.id],
                current_reading_id=None if page.current_reading_id is None else identifiers[page.current_reading_id],
                readings=tuple(replace(reading, id=identifiers[reading.id]) for reading in page.readings),
            )
            for page in book.pages
        ),
    )
