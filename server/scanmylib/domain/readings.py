"""A reading's rules: its id, the identity of the engine that made it and the page numbers it detected, as its OCR
result declares them, how many pages of a document each identity read against the current engine's, whether the
store still keeps its files as they were recorded, and, for the OCR output of a page that has no reading, whether it
is whole and which folder of the store already holds it."""

from __future__ import annotations

import itertools
import re
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass

MAX_DETECTED_NUMBERS = 8
MAX_DETECTED_NUMBER_LENGTH = 32
_MAX_IDENTIFIER_LENGTH = 64
_NOT_IDENTIFIER = re.compile(r"[^A-Za-z0-9 ._+-]")
_UUID_BYTE_COUNT = 16
_UUID_VERSION_SHIFT_BITS = 76
_UUID_VARIANT_SHIFT_BITS = 62


@dataclass(frozen=True)
class EngineIdentity:
    name: str | None
    model: str | None
    pipeline_version: str | None


def clean_engine_identifier(declared: object) -> str | None:
    """An engine's identifiers are written into document.md (front matter ``source``), where markup or a URL must
    not get through."""
    if not isinstance(declared, str):
        return None
    cleaned = _NOT_IDENTIFIER.sub("", declared).strip()[:_MAX_IDENTIFIER_LENGTH].strip()
    return cleaned or None


def read_engine_identity(declared_engine: object) -> EngineIdentity:
    declared = declared_engine if isinstance(declared_engine, dict) else {}
    return EngineIdentity(
        name=clean_engine_identifier(declared.get("name")),
        model=clean_engine_identifier(declared.get("model")),
        pipeline_version=clean_engine_identifier(declared.get("pipeline_version")),
    )


def clean_detected_numbers(declared: Iterable[str]) -> tuple[str, ...]:
    """The page numbers that a reading detected come from the sandbox, untrusted, and reach the database and the
    browser: so each is kept short, and a page keeps a few."""
    cut_numbers = (number.strip()[:MAX_DETECTED_NUMBER_LENGTH].strip() for number in declared)
    return tuple(itertools.islice((number for number in cut_numbers if number), MAX_DETECTED_NUMBERS))


@dataclass(frozen=True)
class EngineReadings:
    engine: EngineIdentity
    page_count: int
    #: None while the current engine is unknown.
    is_current: bool | None


@dataclass(frozen=True)
class ReadingsSummary:
    #: None while it is unknown: the sandbox does not answer, or names no engine.
    current_engine: EngineIdentity | None
    engines: tuple[EngineReadings, ...]
    #: The pages whose current reading another identity made, None while the current engine is unknown.
    stale_page_count: int | None


def summarize_readings(
    reading_engines: Iterable[EngineIdentity | None], current_engine: EngineIdentity | None
) -> ReadingsSummary:
    known_current_engine = current_engine if current_engine is not None and names_an_engine(current_engine) else None
    engines = tuple(
        EngineReadings(
            engine=counted.engine,
            page_count=counted.page_count,
            is_current=None if known_current_engine is None else counted.engine == known_current_engine,
        )
        for counted in count_pages_by_engine(engine for engine in reading_engines if engine is not None)
    )
    stale_page_count = (
        None
        if known_current_engine is None
        else sum(entry.page_count for entry in engines if entry.engine != known_current_engine)
    )
    return ReadingsSummary(current_engine=known_current_engine, engines=engines, stale_page_count=stale_page_count)


def names_an_engine(identity: EngineIdentity) -> bool:
    return any(part is not None for part in (identity.name, identity.model, identity.pipeline_version))


@dataclass(frozen=True)
class EnginePageCount:
    engine: EngineIdentity
    page_count: int


def count_pages_by_engine(reading_engines: Iterable[EngineIdentity]) -> tuple[EnginePageCount, ...]:
    page_counts = Counter(reading_engines)
    return tuple(
        EnginePageCount(engine, page_count)
        for engine, page_count in sorted(page_counts.items(), key=_order_engine_page_counts)
    )


def _order_engine_page_counts(
    counted_engine: tuple[EngineIdentity, int],
) -> tuple[int, tuple[bool, str], tuple[bool, str], tuple[bool, str]]:
    engine, page_count = counted_engine
    return (
        -page_count,
        _order_unknown_last(engine.name),
        _order_unknown_last(engine.model),
        _order_unknown_last(engine.pipeline_version),
    )


def _order_unknown_last(identifier: str | None) -> tuple[bool, str]:
    return identifier is None, identifier or ""


def find_files_not_as_recorded(
    recorded_sizes_bytes: Mapping[str, int], stored_sizes_bytes: Mapping[str, int]
) -> list[str]:
    """A reading that the store lacks a file of, or keeps a file of under another size, is not the reading that was
    recorded: nothing publishes it."""
    return [
        path
        for path, recorded_size_bytes in recorded_sizes_bytes.items()
        if stored_sizes_bytes.get(path) != recorded_size_bytes
    ]


def is_scan_as_recorded(recorded_size_bytes: int, stored_size_bytes: int | None) -> bool:
    return stored_size_bytes == recorded_size_bytes


@dataclass(frozen=True)
class FileIdentity:
    """What tells one file from every other, whatever names it has: two names of one identity are one file."""

    device: int
    inode: int


def holds_whole_output(markdown_path: str, published_paths: Collection[str]) -> bool:
    """On a page that has no reading, the Markdown is written last and taken away first: its presence means that the
    page's OCR output is one whole result, and its absence that it may be the rest of a failed attempt."""
    return markdown_path in published_paths


def choose_folder_to_adopt(
    markdown_path: str,
    published_files: Mapping[str, FileIdentity],
    unnamed_folders: Mapping[str, Mapping[str, FileIdentity]],
) -> str | None:
    """The folder of the store that already is the page's OCR output, so that adopting that output makes no second
    one: it holds at least one file, and each file it holds is the file that the page's document publishes under the
    same path. One that holds the Markdown comes before one that does not, which a stop left partial."""
    matching_folders = [
        folder
        for folder, stored_files in unnamed_folders.items()
        if stored_files and all(published_files.get(path) == stored_file for path, stored_file in stored_files.items())
    ]
    whole_folders = [folder for folder in matching_folders if markdown_path in unnamed_folders[folder]]
    return next(iter(whole_folders or matching_folders), None)


def build_reading_id(random_bytes: bytes) -> str:
    """A version 4 UUID (RFC 9562, section 5.4), lowercase and hyphenated, as the ids of documents and pages are."""
    if len(random_bytes) != _UUID_BYTE_COUNT:
        raise ValueError(f"a reading's id is built from {_UUID_BYTE_COUNT} random bytes, not {len(random_bytes)}")
    number = int.from_bytes(random_bytes, "big")
    number = number & ~(0xF << _UUID_VERSION_SHIFT_BITS) | (0x4 << _UUID_VERSION_SHIFT_BITS)
    number = number & ~(0x3 << _UUID_VARIANT_SHIFT_BITS) | (0x2 << _UUID_VARIANT_SHIFT_BITS)
    digits = f"{number:032x}"
    return "-".join((digits[:8], digits[8:12], digits[12:16], digits[16:20], digits[20:]))
