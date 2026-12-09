"""Each book's book.json in its document's folder of the store (adapters/filesystem/book_files.py): its format, of which
book_file_version_1.json is the committed example of version 1, its write, and its read, which takes the file as
input from outside the program, on a library in a temporary directory."""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import stat
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from sample_books import COMMITTED_VERSION_1_FILE, DOCUMENT_ID, READ_PAGE_KEY, VERSION_1_BOOK
from scanmylib.adapters.filesystem.book_files import FilesystemBookFiles
from scanmylib.adapters.filesystem.store import FilesystemStore
from scanmylib.application.book_files import BookFileRefused, BookFileTooNew
from scanmylib.domain.book_state import BookPage, BookReading, BookState
from scanmylib.domain.readings import EngineIdentity
from scanmylib.domain.records import OcrSummary, ReadingFile, ScanRecord

BOOK_FILE_LOGGER = "scanmylib.adapters.filesystem.book_files"
NEW_TITLE = "Sample Café Guide, Second Edition"
UNREADABLE_MODE = 0o000
REFUSED_DOCUMENT_ID = "not-a-uuid"
SOMEONE_ELSE_S_TEXT = b"A file that someone else keeps."
COMMITTED_BOOK_TEXT = COMMITTED_VERSION_1_FILE.read_text(encoding="utf-8")
COMMITTED_BOOK: dict[str, Any] = json.loads(COMMITTED_BOOK_TEXT)
READ_PAGE: dict[str, Any] = COMMITTED_BOOK["pages"][0]
FAILED_PAGE: dict[str, Any] = COMMITTED_BOOK["pages"][1]
OTHER_FOLDER_ID = "0b000000-0000-4000-8000-000000000000"
NEXT_FORMAT_VERSION = 2
LONGEST_KEY_LENGTH = 48
LONGEST_SLUG_LENGTH = 128
LONGEST_FILE_NAME_BYTES = 255
ILLUSTRATION_NAME_AROUND_ITS_INDEX = f"{READ_PAGE_KEY}_.jpg"
DIGITS_OF_A_TOO_LONG_INDEX = LONGEST_FILE_NAME_BYTES + 1 - len(ILLUSTRATION_NAME_AROUND_ITS_INDEX)
DIGITS_PAST_PYTHON_S_LIMIT = 5_000
NESTING_PAST_THE_RECURSION_LIMIT = 100_000
LARGEST_BOOK_FILE_BYTES = 128 * 1024 * 1024
LARGEST_STORED_INTEGER = 2**63 - 1
LARGEST_POSITION_MAGNITUDE = 2**53
INTEGER_THAT_NO_FLOAT_HOLDS = 10**400
LONGEST_TITLE_LENGTH = 300
LONGEST_AUTHOR_LENGTH = 300
LONGEST_NOTES_LENGTH = 20_000
LARGEST_PAGE_NUMBER = 9999
LARGEST_SEQ = 1_000_000
MOST_DETECTED_NUMBERS = 8
LONGEST_DETECTED_NUMBER_LENGTH = 32
LONGEST_IDENTIFIER_LENGTH = 64
LONGEST_PAGE_ERROR_LENGTH = 4096
PAGE_ERROR_FIRST_LINE = "Unreadable scan:\n"
LONGEST_PAGE_ERROR_ON_TWO_LINES = PAGE_ERROR_FIRST_LINE + "E" * (LONGEST_PAGE_ERROR_LENGTH - len(PAGE_ERROR_FIRST_LINE))
LONE_SURROGATE = "\ud800"
LITERAL_IN_PLACE = "a literal of JSON goes here"
EMPTY_FILE_SHA256 = hashlib.sha256(b"").hexdigest()
NO_BOOK = "no book was read"
FLOAT_FIELDS = (
    ("document", "updated_at_unix_seconds"),
    ("pages", 0, "captured_at_unix_seconds"),
    ("pages", 0, "uploaded_at_unix_seconds"),
    ("pages", 0, "ocr", "duration_s"),
    ("pages", 0, "readings", 1, "summary", "duration_s"),
    ("pages", 0, "readings", 1, "created_at_unix_seconds"),
)
POSITION = ("pages", 0, "position")
MOMENT_FIELDS = (
    ("document", "created_at"),
    ("document", "updated_at"),
    ("pages", 0, "captured_at"),
    ("pages", 0, "uploaded_at"),
    ("pages", 0, "ocr", "at"),
    ("pages", 0, "readings", 1, "summary", "at"),
    ("pages", 0, "readings", 1, "created_at"),
)
MOMENT_WITH_A_LINE_END = "2026-12-09T10:01:02+01:00\nupdated: never"
MOMENT_WITHOUT_ITS_OFFSET = "2026-12-09T10:01:02"
NOT_A_MOMENT_OF_THE_API = "not a moment in the form the api writes"


def prepare_store(directory: Path) -> tuple[FilesystemBookFiles, Path]:
    store = FilesystemStore(directory / "library")
    store.prepare()
    return FilesystemBookFiles(store), store.root


def prepare_book_files(directory: Path) -> tuple[FilesystemBookFiles, Path]:
    book_files, store_root = prepare_store(directory)
    return book_files, store_root / DOCUMENT_ID / "book.json"


def write_book_with(location: Sequence[str | int], replacement: object) -> Callable[[Path], None]:
    book = copy.deepcopy(COMMITTED_BOOK)
    parent: Any = book
    for step in location[:-1]:
        parent = parent[step]
    parent[location[-1]] = replacement
    return write_bytes(json.dumps(book).encode("utf-8"))


def write_book_without(location: Sequence[str | int]) -> Callable[[Path], None]:
    book = copy.deepcopy(COMMITTED_BOOK)
    parent: Any = book
    for step in location[:-1]:
        parent = parent[step]
    del parent[location[-1]]
    return write_bytes(json.dumps(book).encode("utf-8"))


def write_book_with_literal(location: Sequence[str | int], literal: str) -> Callable[[Path], None]:
    """For a literal of JSON that json.dumps never writes, such as 1e400."""
    book = copy.deepcopy(COMMITTED_BOOK)
    parent: Any = book
    for step in location[:-1]:
        parent = parent[step]
    parent[location[-1]] = LITERAL_IN_PLACE
    return write_bytes(json.dumps(book).replace(f'"{LITERAL_IN_PLACE}"', literal).encode("utf-8"))


def describe_location(location: Sequence[str | int]) -> str:
    described = ""
    for step in location:
        described += f"[{step}]" if isinstance(step, int) else f"{'.' if described else ''}{step}"
    return described


def write_book_text_with(text: str, replacement: str) -> Callable[[Path], None]:
    """For what JSON's own writer never writes."""
    return write_bytes(COMMITTED_BOOK_TEXT.replace(text, replacement, 1).encode("utf-8"))


def write_bytes(content: bytes) -> Callable[[Path], None]:
    def write(book_file: Path) -> None:
        book_file.write_bytes(content)

    return write


def write_unreadable_book(book_file: Path) -> None:
    book_file.write_bytes(COMMITTED_VERSION_1_FILE.read_bytes())
    book_file.chmod(UNREADABLE_MODE)


def write_link_to_a_book(book_file: Path) -> None:
    link_target = book_file.parent.parent / "book-kept-elsewhere.json"
    link_target.write_bytes(COMMITTED_VERSION_1_FILE.read_bytes())
    book_file.symlink_to(link_target)


def write_folder(book_file: Path) -> None:
    book_file.mkdir()


def write_book_larger_than_a_book_takes(book_file: Path) -> None:
    with book_file.open("wb") as stream:
        stream.truncate(LARGEST_BOOK_FILE_BYTES + 1)


def write_committed_book(book_file: Path) -> None:
    book_file.write_bytes(COMMITTED_VERSION_1_FILE.read_bytes())


@dataclass(frozen=True)
class RefusedBookFile:
    description: str
    write: Callable[[Path], None]
    reason: str
    folder_name: str = DOCUMENT_ID


REFUSED_BOOK_FILES = (
    RefusedBookFile(
        "a folder whose name is not an id", write_committed_book, "not the id of a document", "not-a-document-id"
    ),
    RefusedBookFile(
        "a document whose id is not its folder's name",
        write_committed_book,
        f"document.id: not the name of its folder, {OTHER_FOLDER_ID}",
        OTHER_FOLDER_ID,
    ),
    RefusedBookFile("a book.json the api may not read", write_unreadable_book, "cannot be opened: Permission denied"),
    RefusedBookFile("a symbolic link", write_link_to_a_book, "a symbolic link, which a rebuild never follows"),
    RefusedBookFile("a folder", write_folder, "not a regular file"),
    RefusedBookFile(
        "a file larger than a book takes", write_book_larger_than_a_book_takes, "larger than the 134217728 bytes"
    ),
    RefusedBookFile("bytes that are not utf-8", write_bytes(b'{"format": "\xff"}'), "not standard JSON in UTF-8"),
    RefusedBookFile("text that is not json", write_bytes(b"A note, not a book."), "not standard JSON in UTF-8"),
    RefusedBookFile(
        "a nesting deeper than the recursion limit",
        write_bytes(b"[" * NESTING_PAST_THE_RECURSION_LIMIT + b"]" * NESTING_PAST_THE_RECURSION_LIMIT),
        "not standard JSON in UTF-8: maximum recursion depth exceeded",
    ),
    RefusedBookFile(
        "an integer of 5 000 digits",
        write_book_text_with('"attempts": 3', f'"attempts": {"7" * DIGITS_PAST_PYTHON_S_LIMIT}'),
        "not standard JSON in UTF-8: Exceeds the limit",
    ),
    RefusedBookFile("a book that is not an object", write_bytes(b"[]"), "the book: not an object"),
    RefusedBookFile("another format", write_book_with(["format"], "another-format"), "format: not scanmylib-book"),
    RefusedBookFile("a version below the first", write_book_with(["version"], 0), "version: no version of the format"),
    RefusedBookFile("a missing field", write_book_without(["document", "title"]), "document.title: missing"),
    RefusedBookFile(
        "a boolean for an integer",
        write_book_with(["pages", 1, "attempts"], True),
        "pages\\[1\\].attempts: not an integer",
    ),
    RefusedBookFile(
        "a slug of 129 characters",
        write_book_with(["document", "slug"], "a" * (LONGEST_SLUG_LENGTH + 1)),
        "document.slug: not a slug of at most 128 characters",
    ),
    RefusedBookFile(
        "a slug that is not lowercase words joined by dashes",
        write_book_with(["document", "slug"], "Sample--Guide"),
        "document.slug: not a slug",
    ),
    RefusedBookFile(
        "a kind of no document", write_book_with(["document", "kind"], "magazine"), "document.kind: not one of"
    ),
    RefusedBookFile(
        "a page id that is not an id",
        write_book_with(["pages", 1, "id"], "page-two"),
        "not the id of a page: 'page-two'",
    ),
    RefusedBookFile(
        "a key of 49 characters",
        write_book_with(["pages", 1, "key"], "k" * (LONGEST_KEY_LENGTH + 1)),
        "pages\\[1\\].key: longer than the 48 characters of a key",
    ),
    RefusedBookFile(
        "a key that names no file", write_book_with(["pages", 1, "key"], "../page"), "not the key of a page: '../page'"
    ),
    RefusedBookFile(
        "a scan of another extension",
        write_book_with(["pages", 1, "scan", "extension"], "gif"),
        "not the extension of a scan: 'gif'",
    ),
    RefusedBookFile(
        "a scan's SHA-256 in uppercase",
        write_book_with(["pages", 0, "scan", "sha256"], "A1" * 32),
        "pages\\[0\\].scan.sha256: not a SHA-256",
    ),
    RefusedBookFile(
        "a scan's SHA-256 without its size",
        write_book_with(["pages", 0, "scan", "size_bytes"], None),
        "pages\\[0\\].scan: a SHA-256 and a size, both null or neither",
    ),
    RefusedBookFile(
        "a status of no page", write_book_with(["pages", 1, "status"], "lost"), "pages\\[1\\].status: not one of"
    ),
    RefusedBookFile(
        "a rotation of no page", write_book_with(["pages", 1, "rotation"], 45), "pages\\[1\\].rotation: not one of"
    ),
    RefusedBookFile(
        "a reading id that is not an id",
        write_book_with(["pages", 0, "readings", 0, "id"], "reading-one"),
        "not the id of a reading: 'reading-one'",
    ),
    RefusedBookFile(
        "a reading's file that is none of a reading's",
        write_book_with(["pages", 0, "readings", 0, "files", 0, "path"], "../scan.jpg"),
        f"not a file of a reading of the page {READ_PAGE_KEY}: '../scan.jpg'",
    ),
    RefusedBookFile(
        "an illustration's name of 256 bytes",
        write_book_with(
            ["pages", 0, "readings", 1, "files", 0, "path"],
            f"images/{READ_PAGE_KEY}_{'1' * DIGITS_OF_A_TOO_LONG_INDEX}.jpg",
        ),
        "pages\\[0\\].readings\\[1\\].files: the name of images/.* longer than 255 bytes",
    ),
    RefusedBookFile(
        "a file path twice in one reading",
        write_book_with(
            ["pages", 0, "readings", 1, "files"],
            [READ_PAGE["readings"][1]["files"][2], READ_PAGE["readings"][1]["files"][2]],
        ),
        f"pages\\[0\\].readings\\[1\\].files: the path pages/{READ_PAGE_KEY}.md twice",
    ),
    RefusedBookFile(
        "a page id twice",
        write_book_with(["pages"], [READ_PAGE, {**FAILED_PAGE, "id": READ_PAGE["id"]}]),
        f"pages: the page id {READ_PAGE['id']} twice",
    ),
    RefusedBookFile(
        "a key twice",
        write_book_with(["pages"], [READ_PAGE, {**FAILED_PAGE, "key": READ_PAGE_KEY}]),
        f"pages: the key {READ_PAGE_KEY} twice",
    ),
    RefusedBookFile(
        "a reading id twice",
        write_book_with(["pages", 0, "readings", 0, "id"], READ_PAGE["readings"][1]["id"]),
        f"pages: the reading id {READ_PAGE['readings'][1]['id']} twice",
    ),
    RefusedBookFile(
        "a current reading that is none of the page's",
        write_book_with(["pages", 0, "current_reading_id"], OTHER_FOLDER_ID),
        "pages\\[0\\].current_reading_id: not one of the page's readings",
    ),
)


def refuse_numbers_that_no_float_field_takes(location: Sequence[str | int]) -> tuple[RefusedBookFile, ...]:
    field = describe_location(location)
    return (
        RefusedBookFile(f"a NaN in {field}", write_book_with_literal(location, "NaN"), "NaN is no number"),
        RefusedBookFile(
            f"an Infinity in {field}", write_book_with_literal(location, "-Infinity"), "-Infinity is no number"
        ),
        RefusedBookFile(
            f"a 1e400 in {field}",
            write_book_with_literal(location, "1e400"),
            "a number beyond what a float holds: 1e400",
        ),
    )


def refuse_moments_in_another_form(location: Sequence[str | int]) -> tuple[RefusedBookFile, ...]:
    field = describe_location(location)
    return (
        RefusedBookFile(
            f"{field} with a line end",
            write_book_with(location, MOMENT_WITH_A_LINE_END),
            f"{re.escape(field)}: {NOT_A_MOMENT_OF_THE_API}",
        ),
        RefusedBookFile(
            f"{field} without its offset",
            write_book_with(location, MOMENT_WITHOUT_ITS_OFFSET),
            f"{re.escape(field)}: {NOT_A_MOMENT_OF_THE_API}",
        ),
    )


def refuse_integer_out_of_range(
    location: Sequence[str | int], wrong_integer: int, smallest: int, largest: int
) -> RefusedBookFile:
    field = describe_location(location)
    return RefusedBookFile(
        f"{field} of {wrong_integer}",
        write_book_with(location, wrong_integer),
        f"{re.escape(field)}: not from {smallest} to {largest}",
    )


REFUSED_FLOATS = tuple(
    row
    for location in (*FLOAT_FIELDS, POSITION)
    for row in (
        *refuse_numbers_that_no_float_field_takes(location),
        RefusedBookFile(
            f"an integer that no float holds in {describe_location(location)}",
            write_book_with(location, INTEGER_THAT_NO_FLOAT_HOLDS),
            f"{re.escape(describe_location(location))}: "
            + ("of a magnitude beyond 9007199254740992" if location == POSITION else "beyond what a float holds"),
        ),
    )
)
REFUSED_MOMENTS = tuple(row for location in MOMENT_FIELDS for row in refuse_moments_in_another_form(location))
REFUSED_INTEGERS = (
    refuse_integer_out_of_range(("pages", 0, "width"), 0, 1, LARGEST_STORED_INTEGER),
    refuse_integer_out_of_range(("pages", 0, "height"), 0, 1, LARGEST_STORED_INTEGER),
    refuse_integer_out_of_range(("pages", 1, "attempts"), -1, 0, LARGEST_STORED_INTEGER),
    refuse_integer_out_of_range(("pages", 0, "seq"), -1, 0, LARGEST_SEQ),
    refuse_integer_out_of_range(("pages", 0, "seq"), LARGEST_SEQ + 1, 0, LARGEST_SEQ),
    refuse_integer_out_of_range(("pages", 0, "hint_number"), 0, 1, LARGEST_PAGE_NUMBER),
    refuse_integer_out_of_range(("pages", 0, "hint_number"), LARGEST_PAGE_NUMBER + 1, 1, LARGEST_PAGE_NUMBER),
    refuse_integer_out_of_range(("pages", 0, "manual_number"), 0, 1, LARGEST_PAGE_NUMBER),
    refuse_integer_out_of_range(("pages", 0, "manual_number"), LARGEST_PAGE_NUMBER + 1, 1, LARGEST_PAGE_NUMBER),
    refuse_integer_out_of_range(("pages", 0, "scan", "size_bytes"), -1, 0, LARGEST_STORED_INTEGER),
    refuse_integer_out_of_range(("pages", 0, "readings", 1, "files", 0, "size_bytes"), -1, 0, LARGEST_STORED_INTEGER),
    refuse_integer_out_of_range(("pages", 0, "ocr", "images"), -1, 0, LARGEST_STORED_INTEGER),
    refuse_integer_out_of_range(("pages", 0, "readings", 1, "summary", "chars"), -1, 0, LARGEST_STORED_INTEGER),
    RefusedBookFile(
        "an integer beyond SQLite's",
        write_book_with(["pages", 1, "attempts"], LARGEST_STORED_INTEGER + 1),
        "pages\\[1\\].attempts: beyond the integers that the database stores",
    ),
    RefusedBookFile(
        "a size beyond SQLite's",
        write_book_with(["pages", 0, "scan", "size_bytes"], LARGEST_STORED_INTEGER + 1),
        "pages\\[0\\].scan.size_bytes: beyond the integers that the database stores",
    ),
)
REFUSED_VALUES = (
    RefusedBookFile(
        "a title of 301 characters",
        write_book_with(["document", "title"], "T" * (LONGEST_TITLE_LENGTH + 1)),
        "document.title: longer than 300 characters",
    ),
    RefusedBookFile(
        "a title of nothing but spaces",
        write_book_with(["document", "title"], " \t\n "),
        "document.title: empty, where a document needs one",
    ),
    RefusedBookFile(
        "an author of 301 characters",
        write_book_with(["document", "author"], "A" * (LONGEST_AUTHOR_LENGTH + 1)),
        "document.author: longer than 300 characters",
    ),
    RefusedBookFile(
        "notes of 20 001 characters",
        write_book_with(["document", "notes"], "N" * (LONGEST_NOTES_LENGTH + 1)),
        "document.notes: longer than 20000 characters",
    ),
    RefusedBookFile(
        "a session id that is not an id",
        write_book_with(["pages", 0, "session_id"], "session-one"),
        "pages\\[0\\].session_id: not a lowercase hyphenated UUID",
    ),
    RefusedBookFile(
        "a moment written with a space for the T",
        write_book_with(["document", "created_at"], "2026-12-09 10:00:00+01:00"),
        f"document.created_at: {NOT_A_MOMENT_OF_THE_API}",
    ),
    RefusedBookFile(
        "a position beyond 2^53",
        write_book_with(POSITION, LARGEST_POSITION_MAGNITUDE + 1),
        "pages\\[0\\].position: of a magnitude beyond 9007199254740992",
    ),
    RefusedBookFile(
        "a position below -2^53 as a float",
        write_book_with(POSITION, -1e16),
        "pages\\[0\\].position: of a magnitude beyond 9007199254740992",
    ),
    RefusedBookFile(
        "a lone surrogate in the title",
        write_book_with(["document", "title"], f"Sample{LONE_SURROGATE}"),
        "document.title: a lone surrogate",
    ),
    RefusedBookFile(
        "a lone surrogate in a page's error",
        write_book_with(["pages", 1, "error"], f"OCR failed{LONE_SURROGATE}"),
        "pages\\[1\\].error: a lone surrogate",
    ),
    RefusedBookFile(
        "a lone surrogate in a detected number, before any cleaning",
        write_book_with(["pages", 0, "detected_numbers"], [f"12{LONE_SURROGATE}"]),
        "pages\\[0\\].detected_numbers: a lone surrogate",
    ),
    RefusedBookFile(
        "a lone surrogate in an engine's identifier, before any cleaning",
        write_book_with(["pages", 0, "readings", 1, "engine", "model"], f"Example{LONE_SURROGATE}"),
        "pages\\[0\\].readings\\[1\\].engine.model: a lone surrogate",
    ),
    RefusedBookFile(
        "a summary that is not an object",
        write_book_with(["pages", 0, "ocr"], "example-ocr"),
        "pages\\[0\\].ocr: not an object",
    ),
    RefusedBookFile(
        "a summary without one of its keys",
        write_book_without(["pages", 0, "readings", 1, "summary", "chars"]),
        "pages\\[0\\].readings\\[1\\].summary.chars: missing",
    ),
    RefusedBookFile(
        "a summary with a key of another type",
        write_book_with(["pages", 0, "ocr", "images"], "1"),
        "pages\\[0\\].ocr.images: not an integer",
    ),
    RefusedBookFile(
        "a summary without an engine",
        write_book_with(["pages", 0, "ocr", "engine"], None),
        "pages\\[0\\].ocr.engine: not a string",
    ),
    RefusedBookFile(
        "a summary whose model is nothing once cleaned",
        write_book_with(["pages", 0, "readings", 1, "summary", "model"], "<>"),
        "pages\\[0\\].readings\\[1\\].summary.model: no engine's identifier once cleaned",
    ),
)
EVERY_REFUSED_BOOK_FILE = (*REFUSED_BOOK_FILES, *REFUSED_FLOATS, *REFUSED_MOMENTS, *REFUSED_INTEGERS, *REFUSED_VALUES)


@dataclass(frozen=True)
class CleanedField:
    description: str
    location: Sequence[str | int]
    written: object
    read: Callable[[BookState], object]
    cleaned: object


def read_field_of(book: BookState | None, cleaned_field: CleanedField) -> object:
    return NO_BOOK if book is None else cleaned_field.read(book)


def read_page(book: BookState) -> BookPage:
    return book.pages[0]


def read_later_reading(book: BookState) -> BookReading:
    return book.pages[0].readings[1]


def read_failed_page_s_error(book: BookState) -> str | None:
    return book.pages[1].error


def read_page_summary_s_engine(book: BookState) -> str | None:
    summary = read_page(book).ocr
    return None if summary is None else summary["engine"]


def read_reading_summary_s_model(book: BookState) -> str | None:
    summary = read_later_reading(book).summary
    return None if summary is None else summary["model"]


CLEANED_FIELDS = (
    CleanedField(
        "a title on several lines, with spaces around it",
        ("document", "title"),
        "  Sample\tCafé\nGuide  ",
        lambda book: book.document.title,
        "Sample Café Guide",
    ),
    CleanedField(
        "an author with a control character",
        ("document", "author"),
        "Jane\x07 Doe",
        lambda book: book.document.author,
        "Jane Doe",
    ),
    CleanedField(
        "notes with carriage returns, a control character and a line end at their end",
        ("document", "notes"),
        "Line one\r\nLine two\x07\n",
        lambda book: book.document.notes,
        "Line one\nLine two",
    ),
    CleanedField(
        "a page's detected numbers with spaces, an empty one, a long one and more than eight",
        ("pages", 0, "detected_numbers"),
        [" 12 ", "", "9" * 40, " x ", "1", "2", "3", "4", "5", "6"],
        lambda book: read_page(book).detected_numbers,
        ("12", "9" * LONGEST_DETECTED_NUMBER_LENGTH, "x", "1", "2", "3", "4", "5"),
    ),
    CleanedField(
        "a reading's detected number that its cut leaves on a space",
        ("pages", 0, "readings", 1, "detected_numbers"),
        ["1" * 31 + " " + "2" * 8],
        lambda book: read_later_reading(book).detected_numbers,
        ("1" * 31,),
    ),
    CleanedField(
        "an engine's name with markup",
        ("pages", 0, "readings", 1, "engine", "name"),
        "<b>Example</b> OCR",
        lambda book: read_later_reading(book).engine.name,
        "bExampleb OCR",
    ),
    CleanedField(
        "an engine's model of nothing but spaces",
        ("pages", 0, "readings", 1, "engine", "model"),
        "   ",
        lambda book: read_later_reading(book).engine.model,
        None,
    ),
    CleanedField(
        "an engine's pipeline version longer than 64 characters",
        ("pages", 0, "readings", 1, "engine", "pipeline_version"),
        "1." + "0" * LONGEST_IDENTIFIER_LENGTH,
        lambda book: read_later_reading(book).engine.pipeline_version,
        "1." + "0" * (LONGEST_IDENTIFIER_LENGTH - 2),
    ),
    CleanedField(
        "a page summary's engine with markup",
        ("pages", 0, "ocr", "engine"),
        "example-ocr<script>",
        read_page_summary_s_engine,
        "example-ocrscript",
    ),
    CleanedField(
        "a reading summary's model longer than 64 characters",
        ("pages", 0, "readings", 1, "summary", "model"),
        "M" * (LONGEST_IDENTIFIER_LENGTH + 6),
        read_reading_summary_s_model,
        "M" * LONGEST_IDENTIFIER_LENGTH,
    ),
    CleanedField(
        "a page's error one character longer than 4096, cut rather than refused since the api bounds none it records",
        ("pages", 1, "error"),
        "E" * (LONGEST_PAGE_ERROR_LENGTH + 1),
        read_failed_page_s_error,
        "E" * LONGEST_PAGE_ERROR_LENGTH,
    ),
    CleanedField(
        "a page's error of 4096 characters on several lines, taken as it is",
        ("pages", 1, "error"),
        LONGEST_PAGE_ERROR_ON_TWO_LINES,
        read_failed_page_s_error,
        LONGEST_PAGE_ERROR_ON_TWO_LINES,
    ),
)


SAMPLE_READ_PAGE, SAMPLE_FAILED_PAGE = VERSION_1_BOOK.pages
SAMPLE_ADOPTED_READING, SAMPLE_LATER_READING = SAMPLE_READ_PAGE.readings


def with_read_page(read_page: BookPage) -> BookState:
    return replace(VERSION_1_BOOK, pages=(read_page, SAMPLE_FAILED_PAGE))


def with_later_reading(later_reading: BookReading) -> BookState:
    return with_read_page(replace(SAMPLE_READ_PAGE, readings=(SAMPLE_ADOPTED_READING, later_reading)))


def rename_read_page_s_key(key: str) -> BookState:
    return with_read_page(
        replace(
            SAMPLE_READ_PAGE,
            key=key,
            readings=tuple(
                replace(
                    reading,
                    files=tuple(replace(file, path=file.path.replace(READ_PAGE_KEY, key)) for file in reading.files),
                )
                for reading in SAMPLE_READ_PAGE.readings
            ),
        )
    )


LONGEST_DETECTED_NUMBERS = tuple(
    f"{index}".rjust(LONGEST_DETECTED_NUMBER_LENGTH, "0") for index in range(MOST_DETECTED_NUMBERS)
)
LONGEST_IDENTIFIER = "E" * LONGEST_IDENTIFIER_LENGTH
LONGEST_KEY = f"20261209-100102_{'1a000000' * 4}"
LONGEST_ILLUSTRATION_NAME = f"{READ_PAGE_KEY}_{'1' * (DIGITS_OF_A_TOO_LONG_INDEX - 1)}.jpg"
SUMMARY_AT_ITS_LIMITS: OcrSummary = {
    "engine": LONGEST_IDENTIFIER.lower(),
    "model": LONGEST_IDENTIFIER,
    "duration_s": 3.2,
    "at": "2026-12-09T10:03:00+01:00",
    "images": LARGEST_STORED_INTEGER,
    "chars": 0,
}


@dataclass(frozen=True)
class BookAtItsLimits:
    description: str
    book: BookState


BOOKS_AT_THEIR_LIMITS = (
    BookAtItsLimits(
        "a title, an author and notes at their longest",
        replace(
            VERSION_1_BOOK,
            document=replace(
                VERSION_1_BOOK.document,
                title="T" * LONGEST_TITLE_LENGTH,
                author="A" * LONGEST_AUTHOR_LENGTH,
                notes="N" * LONGEST_NOTES_LENGTH,
            ),
        ),
    ),
    BookAtItsLimits(
        "page numbers and a seq at their largest",
        with_read_page(
            replace(
                SAMPLE_READ_PAGE,
                manual_number=LARGEST_PAGE_NUMBER,
                hint_number=LARGEST_PAGE_NUMBER,
                seq=LARGEST_SEQ,
            )
        ),
    ),
    BookAtItsLimits(
        "page numbers and a seq at their smallest",
        with_read_page(replace(SAMPLE_READ_PAGE, manual_number=1, hint_number=1, seq=0)),
    ),
    BookAtItsLimits(
        "eight detected numbers of 32 characters on the page and on its reading",
        with_read_page(
            replace(
                SAMPLE_READ_PAGE,
                detected_numbers=LONGEST_DETECTED_NUMBERS,
                readings=(
                    SAMPLE_ADOPTED_READING,
                    replace(SAMPLE_LATER_READING, detected_numbers=LONGEST_DETECTED_NUMBERS),
                ),
            )
        ),
    ),
    BookAtItsLimits(
        "an engine's identifiers of 64 characters, in the reading and in its summary",
        with_later_reading(
            replace(
                SAMPLE_LATER_READING,
                engine=EngineIdentity(
                    name=LONGEST_IDENTIFIER, model=LONGEST_IDENTIFIER, pipeline_version=LONGEST_IDENTIFIER
                ),
                summary=SUMMARY_AT_ITS_LIMITS,
            )
        ),
    ),
    BookAtItsLimits("a key of 48 characters", rename_read_page_s_key(LONGEST_KEY)),
    BookAtItsLimits(
        "a page's error of 4096 characters",
        replace(
            VERSION_1_BOOK,
            pages=(SAMPLE_READ_PAGE, replace(SAMPLE_FAILED_PAGE, error="E" * LONGEST_PAGE_ERROR_LENGTH)),
        ),
    ),
    BookAtItsLimits(
        "a slug of 128 characters",
        replace(VERSION_1_BOOK, document=replace(VERSION_1_BOOK.document, slug="s" * LONGEST_SLUG_LENGTH)),
    ),
    BookAtItsLimits(
        "an illustration's name of 255 bytes",
        with_later_reading(
            replace(
                SAMPLE_LATER_READING,
                files=(
                    ReadingFile(f"images/{LONGEST_ILLUSTRATION_NAME}", "c3" * 32, 20480),
                    *SAMPLE_LATER_READING.files[1:],
                ),
            )
        ),
    ),
    BookAtItsLimits(
        "positions of 2^53 and -2^53",
        replace(
            VERSION_1_BOOK,
            pages=(
                replace(SAMPLE_READ_PAGE, position=float(LARGEST_POSITION_MAGNITUDE)),
                replace(SAMPLE_FAILED_PAGE, position=float(-LARGEST_POSITION_MAGNITUDE)),
            ),
        ),
    ),
    BookAtItsLimits(
        "sizes, dimensions and attempts at the largest integer that the database stores",
        with_read_page(
            replace(
                SAMPLE_READ_PAGE,
                scan_record=ScanRecord(sha256="a1" * 32, size_bytes=LARGEST_STORED_INTEGER),
                width=LARGEST_STORED_INTEGER,
                height=LARGEST_STORED_INTEGER,
                attempts=LARGEST_STORED_INTEGER,
            )
        ),
    ),
    BookAtItsLimits(
        "a reading's file of no byte, as the Markdown of a page with no text",
        with_later_reading(
            replace(
                SAMPLE_LATER_READING,
                files=(
                    *SAMPLE_LATER_READING.files[:2],
                    ReadingFile(f"pages/{READ_PAGE_KEY}.md", EMPTY_FILE_SHA256, 0),
                ),
            )
        ),
    ),
)


@dataclass(frozen=True)
class WrittenBookFile:
    content: bytes
    mode: int


@dataclass(frozen=True)
class FileState:
    inode: int
    modified_nanoseconds: int


@dataclass(frozen=True)
class BookFileAndLinkTarget:
    is_regular_file: bool
    content: bytes
    link_target_content: bytes


@dataclass(frozen=True)
class SkippedBook:
    stored_names: list[str]
    warnings: list[str]


def read_written_book_file(book_file: Path) -> WrittenBookFile:
    return WrittenBookFile(book_file.read_bytes(), stat.S_IMODE(book_file.lstat().st_mode))


def read_file_state(book_file: Path) -> FileState:
    status = book_file.lstat()
    return FileState(status.st_ino, status.st_mtime_ns)


class TestTheBookFiles:
    class TestTheWriteBookMethod:
        class TestWhenTheDocumentHasNoFolderInTheStoreYet:
            @pytest.fixture
            def written_book_file(self, tmp_path: Path) -> WrittenBookFile:
                book_files, book_file = prepare_book_files(tmp_path)
                book_files.write_book(VERSION_1_BOOK)
                return read_written_book_file(book_file)

            def test_should_write_the_book_as_the_committed_file_of_version_1_byte_for_byte(
                self, written_book_file: WrittenBookFile
            ) -> None:
                assert written_book_file.content == COMMITTED_VERSION_1_FILE.read_bytes()

            def test_should_leave_it_writable_since_it_is_the_one_file_of_the_store_that_is_replaced(
                self, written_book_file: WrittenBookFile
            ) -> None:
                assert written_book_file.mode == 0o644

        class TestWhenTheBookJsonAlreadySaysTheState:
            @pytest.fixture
            def file_states(self, tmp_path: Path) -> tuple[FileState, FileState]:
                book_files, book_file = prepare_book_files(tmp_path)
                book_files.write_book(VERSION_1_BOOK)
                state_before = read_file_state(book_file)
                book_files.write_book(VERSION_1_BOOK)
                return state_before, read_file_state(book_file)

            def test_should_leave_the_file_as_it_is_so_that_a_start_rewrites_nothing_up_to_date(
                self, file_states: tuple[FileState, FileState]
            ) -> None:
                state_before, state_after = file_states
                assert state_after == state_before

        class TestWhenTheBookJsonSaysAnEarlierState:
            @pytest.fixture
            def written_title(self, tmp_path: Path) -> str:
                book_files, book_file = prepare_book_files(tmp_path)
                book_files.write_book(VERSION_1_BOOK)
                book_files.write_book(
                    replace(VERSION_1_BOOK, document=replace(VERSION_1_BOOK.document, title=NEW_TITLE))
                )
                title: str = json.loads(book_file.read_bytes())["document"]["title"]
                return title

            def test_should_replace_it_with_the_new_state(self, written_title: str) -> None:
                assert written_title == NEW_TITLE

        class TestWhenTheApiMayNotReadTheBookJson:
            @pytest.fixture
            def written_book_file(self, tmp_path: Path) -> WrittenBookFile:
                book_files, book_file = prepare_book_files(tmp_path)
                book_file.parent.mkdir()
                book_file.write_bytes(SOMEONE_ELSE_S_TEXT)
                book_file.chmod(UNREADABLE_MODE)
                book_files.write_book(VERSION_1_BOOK)
                return read_written_book_file(book_file)

            def test_should_count_it_as_different_and_replace_it_with_the_book(
                self, written_book_file: WrittenBookFile
            ) -> None:
                assert written_book_file == WrittenBookFile(COMMITTED_VERSION_1_FILE.read_bytes(), 0o644)

        class TestWhenASymbolicLinkStandsAtTheName:
            @pytest.fixture
            def book_file_and_link_target(self, tmp_path: Path) -> BookFileAndLinkTarget:
                book_files, book_file = prepare_book_files(tmp_path)
                link_target = tmp_path / "kept-elsewhere.json"
                link_target.write_bytes(SOMEONE_ELSE_S_TEXT)
                book_file.parent.mkdir()
                book_file.symlink_to(link_target)
                book_files.write_book(VERSION_1_BOOK)
                return BookFileAndLinkTarget(
                    is_regular_file=stat.S_ISREG(book_file.lstat().st_mode),
                    content=book_file.read_bytes(),
                    link_target_content=link_target.read_bytes(),
                )

            def test_should_replace_the_link_with_the_book(
                self, book_file_and_link_target: BookFileAndLinkTarget
            ) -> None:
                assert (book_file_and_link_target.is_regular_file, book_file_and_link_target.content) == (
                    True,
                    COMMITTED_VERSION_1_FILE.read_bytes(),
                )

            def test_should_leave_where_the_link_led_as_it_was(
                self, book_file_and_link_target: BookFileAndLinkTarget
            ) -> None:
                assert book_file_and_link_target.link_target_content == SOMEONE_ELSE_S_TEXT

        class TestWhenAFolderStandsAtTheName:
            @pytest.fixture
            def write(self, tmp_path: Path) -> Callable[[], None]:
                book_files, book_file = prepare_book_files(tmp_path)
                book_file.mkdir(parents=True)
                return lambda: book_files.write_book(VERSION_1_BOOK)

            def test_should_raise_so_that_the_assembly_tries_again_later(self, write: Callable[[], None]) -> None:
                with pytest.raises(IsADirectoryError, match="Is a directory"):
                    write()

        class TestWhenTheStoreBuildsNoPathFromTheDocumentsId:
            @pytest.fixture
            def skipped_book(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> SkippedBook:
                caplog.set_level(logging.WARNING, logger=BOOK_FILE_LOGGER)
                book_files, book_file = prepare_book_files(tmp_path)
                book_files.write_book(
                    replace(VERSION_1_BOOK, document=replace(VERSION_1_BOOK.document, id=REFUSED_DOCUMENT_ID))
                )
                return SkippedBook(
                    stored_names=sorted(os.listdir(book_file.parent.parent)),
                    warnings=[record.getMessage() for record in caplog.records if record.levelno == logging.WARNING],
                )

            def test_should_write_nothing_in_the_store(self, skipped_book: SkippedBook) -> None:
                assert skipped_book.stored_names == []

            def test_should_log_it_with_the_store_s_reason_rather_than_fail_an_assembly_that_no_retry_mends(
                self, skipped_book: SkippedBook
            ) -> None:
                assert skipped_book.warnings == [
                    "document sample-cafe-guide: no book.json describes it, since not the id of a document:"
                    f" {REFUSED_DOCUMENT_ID!r}"
                ]

    class TestTheListBookFoldersMethod:
        class TestWhenTheStoreHoldsAFolderAFileAndALinkToAFolder:
            @pytest.fixture
            def book_folders(self, tmp_path: Path) -> list[str]:
                book_files, store_root = prepare_store(tmp_path)
                (store_root / DOCUMENT_ID).mkdir()
                (store_root / "notes.txt").write_bytes(SOMEONE_ELSE_S_TEXT)
                (store_root / OTHER_FOLDER_ID).symlink_to(store_root / DOCUMENT_ID)
                return book_files.list_book_folders()

            def test_should_list_the_folder_alone_so_that_a_rebuild_never_reads_through_a_link(
                self, book_folders: list[str]
            ) -> None:
                assert book_folders == [DOCUMENT_ID]

    class TestTheReadBookMethod:
        class TestWhenTheFolderHoldsTheCommittedFileOfVersion1:
            @pytest.fixture
            def book(self, tmp_path: Path) -> BookState | None:
                book_files, book_file = prepare_book_files(tmp_path)
                book_file.parent.mkdir()
                write_committed_book(book_file)
                return book_files.read_book(DOCUMENT_ID)

            def test_should_read_it_to_the_book_it_was_written_from_so_that_every_later_api_reads_version_1(
                self, book: BookState | None
            ) -> None:
                assert book == VERSION_1_BOOK

        class TestWhenTheFolderHoldsNoBookJson:
            @pytest.fixture
            def book(self, tmp_path: Path) -> BookState | None:
                book_files, book_file = prepare_book_files(tmp_path)
                book_file.parent.mkdir()
                return book_files.read_book(DOCUMENT_ID)

            def test_should_give_no_book(self, book: BookState | None) -> None:
                assert book is None

        class TestWhenTheBookJsonIsOfANewerVersion:
            @pytest.fixture
            def read(self, tmp_path: Path) -> Callable[[], BookState | None]:
                book_files, book_file = prepare_book_files(tmp_path)
                book_file.parent.mkdir()
                write_book_with(["version"], NEXT_FORMAT_VERSION)(book_file)
                return lambda: book_files.read_book(DOCUMENT_ID)

            def test_should_refuse_it_as_too_new_so_that_the_start_stops_rather_than_drop_what_it_does_not_know(
                self, read: Callable[[], BookState | None]
            ) -> None:
                with pytest.raises(
                    BookFileTooNew,
                    match=f"{DOCUMENT_ID}/book.json: a book.json of version 2, newer than the version 1 that this api"
                    " reads: run the release that wrote it, or move the file aside",
                ):
                    read()

        class TestWhenAFieldHoldsWhatTheApiCleansWhereItTakesItIn:
            @pytest.fixture(params=CLEANED_FIELDS, ids=[row.description for row in CLEANED_FIELDS])
            def cleaned_field(self, request: pytest.FixtureRequest) -> CleanedField:
                row: CleanedField = request.param
                return row

            @pytest.fixture
            def read_field(self, tmp_path: Path, cleaned_field: CleanedField) -> object:
                book_files, book_file = prepare_book_files(tmp_path)
                book_file.parent.mkdir()
                write_book_with(cleaned_field.location, cleaned_field.written)(book_file)
                return read_field_of(book_files.read_book(DOCUMENT_ID), cleaned_field)

            def test_should_clean_it_as_the_api_does_so_that_nothing_it_would_not_have_stored_reaches_an_output(
                self, read_field: object, cleaned_field: CleanedField
            ) -> None:
                assert read_field == cleaned_field.cleaned

        class TestWhenTheApiWroteABookAtItsLimits:
            @pytest.fixture(params=BOOKS_AT_THEIR_LIMITS, ids=[row.description for row in BOOKS_AT_THEIR_LIMITS])
            def book_at_its_limits(self, request: pytest.FixtureRequest) -> BookAtItsLimits:
                row: BookAtItsLimits = request.param
                return row

            @pytest.fixture
            def book(self, tmp_path: Path, book_at_its_limits: BookAtItsLimits) -> BookState | None:
                book_files, _ = prepare_book_files(tmp_path)
                book_files.write_book(book_at_its_limits.book)
                return book_files.read_book(DOCUMENT_ID)

            def test_should_read_it_back_as_it_was_so_that_a_rebuild_never_refuses_a_book_the_api_wrote(
                self, book: BookState | None, book_at_its_limits: BookAtItsLimits
            ) -> None:
                assert book == book_at_its_limits.book

        class TestWhenTheBookJsonIsNotABookTheApiWrote:
            @pytest.fixture(params=EVERY_REFUSED_BOOK_FILE, ids=[row.description for row in EVERY_REFUSED_BOOK_FILE])
            def refused_book_file(self, request: pytest.FixtureRequest) -> RefusedBookFile:
                row: RefusedBookFile = request.param
                return row

            @pytest.fixture
            def read(self, tmp_path: Path, refused_book_file: RefusedBookFile) -> Callable[[], BookState | None]:
                book_files, store_root = prepare_store(tmp_path)
                book_folder = store_root / refused_book_file.folder_name
                book_folder.mkdir()
                refused_book_file.write(book_folder / "book.json")
                return lambda: book_files.read_book(refused_book_file.folder_name)

            def test_should_refuse_it_with_its_reason_so_that_the_log_says_what_to_mend(
                self, read: Callable[[], BookState | None], refused_book_file: RefusedBookFile
            ) -> None:
                with pytest.raises(BookFileRefused, match=refused_book_file.reason):
                    read()
