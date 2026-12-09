"""Each book's book.json in its document's folder of the store (LIBRARY_DIR/.store/<document id>/book.json): the format
of version 1, its write and its read.

The format is one JSON object, UTF-8, indented by two spaces with a final line end, so that a person reads the export.
It names its format and its version, then holds the document, then its pages in the catalog's order, each with its
scan, named by its extension, SHA-256 and size, and its readings, each with its files, named by their path in the
reading's folder, SHA-256 and size. The fields keep the names that the database and the HTTP API give them, and the
order of the state given, so that the same state always gives the same bytes.

The read takes the file as input from outside the program, since the library is a place that others write: it reads
only a regular file, without following a link, parses standard JSON only, and holds what builds a path or a key of
the database to the rules of the store and of the database before it gives a typed state.
"""

from __future__ import annotations

import errno
import json
import logging
import math
import os
import re
import stat
from pathlib import Path
from typing import NoReturn

from ...application.book_files import BookFileRefused, BookFileTooNew
from ...application.library_files import ReadingPathRefused
from ...application.store import ReadingAddress, StorePathRefused
from ...domain.book_state import BookDocument, BookPage, BookReading, BookState
from ...domain.documents import DOCUMENT_KINDS, MAX_SLUG_LENGTH
from ...domain.pages import MAX_PAGE_KEY_LENGTH, PAGE_ROTATIONS_DEGREES, PAGE_STATUSES
from ...domain.readings import EngineIdentity
from ...domain.records import OcrSummary, ReadingFile, ScanRecord
from ...domain.text import is_slug
from .directory_sync import sync_directory
from .library_files import atomic_write, check_reading_paths, create_synced_folder
from .store import FilesystemStore

log = logging.getLogger(__name__)

BOOK_FILE_NAME = "book.json"
FORMAT_NAME = "scanmylib-book"
FORMAT_VERSION = 1

#: Without following a link, and without waiting for a writer when a FIFO stands at the name.
_OPEN_AS_IT_STANDS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
#: Far above the book.json of a book of 10 000 pages with several readings each, so that no book the api wrote is
#: refused, and a file that someone else put there is never read whole into memory.
_MAX_BOOK_FILE_BYTES = 128 * 1024 * 1024
#: NAME_MAX of ext4, XFS and Btrfs: every name that the api wrote or adopted exists on such a filesystem, and a longer
#: one would make each publication of its document fail.
_MAX_FILE_NAME_BYTES = 255
_SHA256 = re.compile(r"[0-9a-f]{64}")


class _MalformedBook(ValueError):
    """A field of a book.json that the api did not write, named by where it lies in the file."""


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

    def list_book_folders(self) -> list[str]:
        return self._store.list_document_folders()

    def read_book(self, folder_name: str) -> BookState | None:
        try:
            document_folder = self._store.locate_document(folder_name)
        except StorePathRefused as exc:
            raise BookFileRefused(f"{self._store.root / folder_name}: {exc}") from exc
        book_file = document_folder / BOOK_FILE_NAME
        encoded_book = _read_book_file(book_file)
        if encoded_book is None:
            return None
        described_book = _parse_book_file(book_file, encoded_book)
        try:
            book_fields = _Fields(described_book, "")
            _check_format(book_fields, book_file)
            return _decode_book(book_fields, folder_name, self._store)
        except (_MalformedBook, StorePathRefused, ReadingPathRefused) as exc:
            raise BookFileRefused(f"{book_file}: {exc}") from exc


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
        descriptor = os.open(path, _OPEN_AS_IT_STANDS)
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


def _read_book_file(path: Path) -> bytes | None:
    try:
        descriptor = os.open(path, _OPEN_AS_IT_STANDS)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise BookFileRefused(f"{path}: a symbolic link, which a rebuild never follows") from exc
        raise BookFileRefused(f"{path}: cannot be opened: {exc.strerror}") from exc
    try:
        status = os.fstat(descriptor)
        if not stat.S_ISREG(status.st_mode):
            raise BookFileRefused(f"{path}: not a regular file")
        if status.st_size > _MAX_BOOK_FILE_BYTES:
            raise BookFileRefused(f"{path}: larger than the {_MAX_BOOK_FILE_BYTES} bytes a book takes")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            encoded_book = stream.read(_MAX_BOOK_FILE_BYTES + 1)
    except OSError as exc:
        raise BookFileRefused(f"{path}: cannot be read: {exc.strerror}") from exc
    finally:
        os.close(descriptor)
    if len(encoded_book) > _MAX_BOOK_FILE_BYTES:
        raise BookFileRefused(f"{path}: larger than the {_MAX_BOOK_FILE_BYTES} bytes a book takes")
    return encoded_book


def _parse_book_file(path: Path, encoded_book: bytes) -> object:
    try:
        described_book: object = json.loads(
            encoded_book.decode("utf-8"), parse_constant=_refuse_constant, parse_float=_parse_finite_float
        )
    # json.loads raises a plain ValueError on an integer past the digits that Python converts, and RecursionError on a
    # nesting deeper than its recursion limit, beside JSONDecodeError and the UnicodeDecodeError of the decoding.
    except (ValueError, RecursionError) as exc:
        raise BookFileRefused(f"{path}: not standard JSON in UTF-8: {exc}") from exc
    return described_book


def _refuse_constant(constant: str) -> NoReturn:
    raise ValueError(f"{constant} is no number of standard JSON")


def _parse_finite_float(literal: str) -> float:
    number = float(literal)
    if not math.isfinite(number):
        raise ValueError(f"a number beyond what a float holds: {literal[:32]}")
    return number


def _check_format(book: _Fields, path: Path) -> None:
    if book.take("format") != FORMAT_NAME:
        raise _MalformedBook(f"format: not {FORMAT_NAME}")
    version = book.read_integer("version")
    if version > FORMAT_VERSION:
        raise BookFileTooNew(
            f"{path}: a book.json of version {version}, newer than the version {FORMAT_VERSION} that this api reads:"
            " run the release that wrote it, or move the file aside"
        )
    if version < 1:
        raise _MalformedBook(f"version: no version of the format: {version}")


def _decode_book(book: _Fields, folder_name: str, store: FilesystemStore) -> BookState:
    document = _decode_document(book.read_object("document"), folder_name)
    pages = tuple(_decode_page(page, document.id, store) for page in book.read_objects("pages"))
    _check_unique("pages", "page id", [page.id for page in pages])
    _check_unique("pages", "key", [page.key for page in pages])
    _check_unique("pages", "reading id", [reading.id for page in pages for reading in page.readings])
    return BookState(document=document, pages=pages)


def _decode_document(document: _Fields, folder_name: str) -> BookDocument:
    document_id = document.read_string("id")
    if document_id != folder_name:
        raise document.refuse("id", f"not the name of its folder, {folder_name}")
    slug = document.read_string("slug")
    if not is_slug(slug) or len(slug) > MAX_SLUG_LENGTH:
        raise document.refuse("slug", f"not a slug of at most {MAX_SLUG_LENGTH} characters")
    return BookDocument(
        id=document_id,
        slug=slug,
        title=document.read_string("title"),
        author=document.read_string("author"),
        kind=document.read_string_among("kind", DOCUMENT_KINDS),
        notes=document.read_string("notes"),
        unwarp=document.read_boolean("unwarp"),
        created_at=document.read_string("created_at"),
        updated_at=document.read_string("updated_at"),
        updated_at_unix_seconds=document.read_number("updated_at_unix_seconds"),
    )


def _decode_page(page: _Fields, document_id: str, store: FilesystemStore) -> BookPage:
    page_id = page.read_string("id")
    store.locate_page(document_id, page_id)
    key = page.read_string("key")
    store.check_key(key)
    if len(key) > MAX_PAGE_KEY_LENGTH:
        raise page.refuse("key", f"longer than the {MAX_PAGE_KEY_LENGTH} characters of a key")
    scan = page.read_object("scan")
    scan_extension = scan.read_string("extension")
    store.locate_scan(document_id, page_id, scan_extension)
    readings = tuple(
        _decode_reading(reading, ReadingAddress(document_id, page_id, reading.read_string("id")), key, store)
        for reading in page.read_objects("readings")
    )
    current_reading_id = page.read_optional_string("current_reading_id")
    if current_reading_id is not None and current_reading_id not in {reading.id for reading in readings}:
        raise page.refuse("current_reading_id", "not one of the page's readings")
    return BookPage(
        id=page_id,
        key=key,
        scan_extension=scan_extension,
        scan_record=_decode_scan_record(scan),
        width=page.read_integer("width"),
        height=page.read_integer("height"),
        session_id=page.read_optional_string("session_id"),
        seq=page.read_optional_integer("seq"),
        captured_at=page.read_string("captured_at"),
        captured_at_unix_seconds=page.read_number("captured_at_unix_seconds"),
        uploaded_at=page.read_string("uploaded_at"),
        uploaded_at_unix_seconds=page.read_number("uploaded_at_unix_seconds"),
        status=page.read_string_among("status", PAGE_STATUSES),
        error=page.read_optional_string("error"),
        attempts=page.read_integer("attempts"),
        rotation=page.read_integer_among("rotation", PAGE_ROTATIONS_DEGREES),
        excluded=page.read_boolean("excluded"),
        hint_number=page.read_optional_integer("hint_number"),
        manual_number=page.read_optional_integer("manual_number"),
        position=page.read_optional_number("position"),
        detected_numbers=page.read_strings("detected_numbers"),
        ocr=_decode_summary(page.read_optional_object("ocr")),
        current_reading_id=current_reading_id,
        readings=readings,
    )


def _decode_scan_record(scan: _Fields) -> ScanRecord | None:
    sha256 = scan.read_optional_sha256("sha256")
    size_bytes = scan.read_optional_integer("size_bytes")
    if sha256 is None and size_bytes is None:
        return None
    if sha256 is None or size_bytes is None:
        raise _MalformedBook(f"{scan.location}: a SHA-256 and a size, both null or neither")
    return ScanRecord(sha256=sha256, size_bytes=size_bytes)


def _decode_reading(reading: _Fields, address: ReadingAddress, key: str, store: FilesystemStore) -> BookReading:
    store.locate_reading(address)
    files = tuple(_decode_reading_file(file) for file in reading.read_objects("files"))
    paths = [file.path for file in files]
    check_reading_paths(key, paths)
    for path in paths:
        if len(path.rsplit("/", 1)[-1].encode("utf-8")) > _MAX_FILE_NAME_BYTES:
            raise reading.refuse("files", f"the name of {path} longer than {_MAX_FILE_NAME_BYTES} bytes")
    _check_unique(reading.locate("files"), "path", paths)
    engine = reading.read_object("engine")
    return BookReading(
        id=address.reading_id,
        engine=EngineIdentity(
            name=engine.read_optional_string("name"),
            model=engine.read_optional_string("model"),
            pipeline_version=engine.read_optional_string("pipeline_version"),
        ),
        rotation=reading.read_optional_integer_among("rotation", PAGE_ROTATIONS_DEGREES),
        detected_numbers=reading.read_strings("detected_numbers"),
        summary=_decode_summary(reading.read_optional_object("summary")),
        created_at=reading.read_string("created_at"),
        created_at_unix_seconds=reading.read_number("created_at_unix_seconds"),
        files=files,
    )


def _decode_reading_file(file: _Fields) -> ReadingFile:
    return ReadingFile(
        path=file.read_string("path"), sha256=file.read_sha256("sha256"), size_bytes=file.read_integer("size_bytes")
    )


def _decode_summary(summary: _Fields | None) -> OcrSummary | None:
    if summary is None:
        return None
    return {
        "engine": summary.read_string("engine"),
        "model": summary.read_string("model"),
        "duration_s": summary.read_number("duration_s"),
        "at": summary.read_string("at"),
        "images": summary.read_integer("images"),
        "chars": summary.read_integer("chars"),
    }


def _check_unique(location: str, name: str, identifiers: list[str]) -> None:
    seen_identifiers = set()
    for identifier in identifiers:
        if identifier in seen_identifiers:
            raise _MalformedBook(f"{location}: the {name} {identifier} twice")
        seen_identifiers.add(identifier)


class _Fields:
    """The fields of one object of a book.json, each read as the type that the format gives it, and never a boolean
    for a number, which JSON tells apart and Python does not."""

    def __init__(self, described: object, location: str) -> None:
        if not isinstance(described, dict):
            raise _MalformedBook(f"{location or 'the book'}: not an object")
        self._fields: dict[str, object] = described
        self.location = location

    def locate(self, name: str) -> str:
        return f"{self.location}.{name}" if self.location else name

    def refuse(self, name: str, reason: str) -> _MalformedBook:
        return _MalformedBook(f"{self.locate(name)}: {reason}")

    def take(self, name: str) -> object:
        if name not in self._fields:
            raise self.refuse(name, "missing")
        return self._fields[name]

    def read_string(self, name: str) -> str:
        field = self.take(name)
        if not isinstance(field, str):
            raise self.refuse(name, "not a string")
        return field

    def read_optional_string(self, name: str) -> str | None:
        return None if self.take(name) is None else self.read_string(name)

    def read_string_among(self, name: str, choices: tuple[str, ...]) -> str:
        field = self.read_string(name)
        if field not in choices:
            raise self.refuse(name, f"not one of {', '.join(choices)}")
        return field

    def read_sha256(self, name: str) -> str:
        field = self.read_string(name)
        if not _SHA256.fullmatch(field):
            raise self.refuse(name, "not a SHA-256 in 64 lowercase hexadecimal digits")
        return field

    def read_optional_sha256(self, name: str) -> str | None:
        return None if self.take(name) is None else self.read_sha256(name)

    def read_integer(self, name: str) -> int:
        field = self.take(name)
        if not isinstance(field, int) or isinstance(field, bool):
            raise self.refuse(name, "not an integer")
        return field

    def read_optional_integer(self, name: str) -> int | None:
        return None if self.take(name) is None else self.read_integer(name)

    def read_integer_among(self, name: str, choices: tuple[int, ...]) -> int:
        field = self.read_integer(name)
        if field not in choices:
            raise self.refuse(name, f"not one of {', '.join(str(choice) for choice in choices)}")
        return field

    def read_optional_integer_among(self, name: str, choices: tuple[int, ...]) -> int | None:
        return None if self.take(name) is None else self.read_integer_among(name, choices)

    def read_number(self, name: str) -> float:
        field = self.take(name)
        if not isinstance(field, int | float) or isinstance(field, bool):
            raise self.refuse(name, "not a number")
        try:
            return float(field)
        except OverflowError:
            raise self.refuse(name, "beyond what a float holds") from None

    def read_optional_number(self, name: str) -> float | None:
        return None if self.take(name) is None else self.read_number(name)

    def read_boolean(self, name: str) -> bool:
        field = self.take(name)
        if not isinstance(field, bool):
            raise self.refuse(name, "not a boolean")
        return field

    def read_strings(self, name: str) -> tuple[str, ...]:
        field = self.take(name)
        if not isinstance(field, list) or not all(isinstance(text, str) for text in field):
            raise self.refuse(name, "not a list of strings")
        return tuple(field)

    def read_object(self, name: str) -> _Fields:
        return _Fields(self.take(name), self.locate(name))

    def read_optional_object(self, name: str) -> _Fields | None:
        return None if self.take(name) is None else self.read_object(name)

    def read_objects(self, name: str) -> list[_Fields]:
        field = self.take(name)
        if not isinstance(field, list):
            raise self.refuse(name, "not a list")
        return [_Fields(entry, f"{self.locate(name)}[{index}]") for index, entry in enumerate(field)]
