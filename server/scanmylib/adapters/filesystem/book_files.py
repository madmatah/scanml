"""Each book's book.json in its document's folder of the store (LIBRARY_DIR/.store/<document id>/book.json): the format
of version 1, and its write.

The format is one JSON object, UTF-8, indented by two spaces with a final line end, so that a person reads the export.
It names its format and its version, then holds the document, then its pages in the catalog's order, each with its
scan, named by its extension, SHA-256 and size, and its readings, each with its files, named by their path in the
reading's folder, SHA-256 and size. The fields keep the names that the database and the HTTP API give them, and the
order of the state given, so that the same state always gives the same bytes.
"""

from __future__ import annotations

import json
import logging
import os
import stat
from pathlib import Path

from ...application.store import StorePathRefused
from ...domain.book_state import BookDocument, BookPage, BookReading, BookState
from ...domain.readings import EngineIdentity
from ...domain.records import OcrSummary, ReadingFile, ScanRecord
from .directory_sync import sync_directory
from .library_files import atomic_write, create_synced_folder
from .store import FilesystemStore

log = logging.getLogger(__name__)

BOOK_FILE_NAME = "book.json"
FORMAT_NAME = "scanmylib-book"
FORMAT_VERSION = 1

#: Without following a link, and without waiting for a writer when a FIFO stands at the name.
_OPEN_TO_COMPARE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


class FilesystemBookFiles:
    def __init__(self, store: FilesystemStore) -> None:
        self._store = store

    def write_book(self, book: BookState) -> None:
        try:
            document_folder = self._store.locate_document(book.document.id)
        except StorePathRefused as exc:
            log.warning("document %s: no book.json describes it, since %s", book.document.slug, exc)
            return
        encoded_book = _encode_book(book)
        book_file = document_folder / BOOK_FILE_NAME
        if _holds_bytes(book_file, encoded_book):
            return
        create_synced_folder(document_folder)
        atomic_write(book_file, encoded_book)
        sync_directory(document_folder)


def _encode_book(book: BookState) -> bytes:
    described_book = {
        "format": FORMAT_NAME,
        "version": FORMAT_VERSION,
        "document": _describe_document(book.document),
        "pages": [_describe_page(page) for page in book.pages],
    }
    return (json.dumps(described_book, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _describe_document(document: BookDocument) -> dict[str, object]:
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
        "updated_at_unix_seconds": document.updated_at_unix_seconds,
    }


def _describe_page(page: BookPage) -> dict[str, object]:
    return {
        "id": page.id,
        "key": page.key,
        "scan": _describe_scan(page.scan_extension, page.scan_record),
        "width": page.width,
        "height": page.height,
        "session_id": page.session_id,
        "seq": page.seq,
        "captured_at": page.captured_at,
        "captured_at_unix_seconds": page.captured_at_unix_seconds,
        "uploaded_at": page.uploaded_at,
        "uploaded_at_unix_seconds": page.uploaded_at_unix_seconds,
        "status": page.status,
        "error": page.error,
        "attempts": page.attempts,
        "rotation": page.rotation,
        "excluded": page.excluded,
        "hint_number": page.hint_number,
        "manual_number": page.manual_number,
        "position": page.position,
        "detected_numbers": list(page.detected_numbers),
        "ocr": _describe_summary(page.ocr),
        "current_reading_id": page.current_reading_id,
        "readings": [_describe_reading(reading) for reading in page.readings],
    }


def _describe_scan(extension: str, scan_record: ScanRecord | None) -> dict[str, object]:
    return {
        "extension": extension,
        "sha256": None if scan_record is None else scan_record.sha256,
        "size_bytes": None if scan_record is None else scan_record.size_bytes,
    }


def _describe_reading(reading: BookReading) -> dict[str, object]:
    return {
        "id": reading.id,
        "engine": _describe_engine(reading.engine),
        "rotation": reading.rotation,
        "detected_numbers": list(reading.detected_numbers),
        "summary": _describe_summary(reading.summary),
        "created_at": reading.created_at,
        "created_at_unix_seconds": reading.created_at_unix_seconds,
        "files": [_describe_file(file) for file in reading.files],
    }


def _describe_engine(engine: EngineIdentity) -> dict[str, object]:
    return {"name": engine.name, "model": engine.model, "pipeline_version": engine.pipeline_version}


def _describe_summary(summary: OcrSummary | None) -> dict[str, object] | None:
    if summary is None:
        return None
    return {
        "engine": summary["engine"],
        "model": summary["model"],
        "duration_s": summary["duration_s"],
        "at": summary["at"],
        "images": summary["images"],
        "chars": summary["chars"],
    }


def _describe_file(file: ReadingFile) -> dict[str, object]:
    return {"path": file.path, "sha256": file.sha256, "size_bytes": file.size_bytes}


def _holds_bytes(path: Path, expected_bytes: bytes) -> bool:
    """A name that cannot be read as a regular file counts as holding other bytes: the write then replaces it, which
    needs only its folder to be writable, rather than failing at each assembly of the document."""
    try:
        descriptor = os.open(path, _OPEN_TO_COMPARE)
    except OSError:
        return False
    try:
        status = os.fstat(descriptor)
        if not stat.S_ISREG(status.st_mode) or status.st_size != len(expected_bytes):
            return False
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            return stream.read(len(expected_bytes) + 1) == expected_bytes
    except OSError:
        return False
    finally:
        os.close(descriptor)
