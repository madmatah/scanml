"""Everything the database holds of one book, a document of any kind: its metadata, its pages with their state, and the
readings of each page with what they were read with, but what the layout computes from the rest and what only a run of
the api needs. Each moment is the text that the API shows and, where the database keeps one, the number that orders
it. Of several books restored together, those whose identifiers another holds are left out."""

from __future__ import annotations

from collections.abc import Iterable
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


@dataclass(frozen=True)
class BookConflict:
    document_id: str
    identifier_kind: str
    identifier: str
    holder_document_id: str


@dataclass(frozen=True)
class BooksToRestore:
    books: tuple[BookState, ...]
    conflicts: tuple[BookConflict, ...]


def leave_out_books_in_conflict(books: Iterable[BookState]) -> BooksToRestore:
    """A slug, a page id and a reading id each name one row of a library: of two books that hold one, the later in the
    order given is left out, so that a rebuild restores the earlier one whole rather than fail on both. Only the books
    taken hold an identifier, so a book left out keeps no later one out."""
    holders: dict[tuple[str, str], str] = {}
    taken_books: list[BookState] = []
    conflicts: list[BookConflict] = []
    for book in books:
        identifiers = _list_unique_identifiers(book)
        conflict = next(
            (
                BookConflict(book.document.id, identifier_kind, identifier, holders[(identifier_kind, identifier)])
                for identifier_kind, identifier in identifiers
                if (identifier_kind, identifier) in holders
            ),
            None,
        )
        if conflict is not None:
            conflicts.append(conflict)
            continue
        taken_books.append(book)
        holders.update(dict.fromkeys(identifiers, book.document.id))
    return BooksToRestore(tuple(taken_books), tuple(conflicts))


def _list_unique_identifiers(book: BookState) -> list[tuple[str, str]]:
    return [
        ("slug", book.document.slug),
        *(("page id", page.id) for page in book.pages),
        *(("reading id", reading.id) for page in book.pages for reading in page.readings),
    ]
