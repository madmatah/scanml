"""The store keeps the scan and every reading of each page under the ids of its document and of its page, which are
lowercase hyphenated UUIDs. A scan is kept under its extension, jpg, png or webp. A reading is kept in a folder of its
own, named after its id, a lowercase hyphenated UUID too, which mirrors the folder of a document for one page: its
Markdown at pages/<key>.md, its raw OCR result at ocr/<key>.json and each illustration at images/<key>_<n>.jpg, where
the key is the page's, which names its files in its document's folder too: letters, digits, underscores, hyphens and
dots, without a dot first. Any other id, extension, key or illustration name raises StorePathRefused, before any file
is touched.

Writing a scan returns where the store keeps it and the record of its content, and writing a reading the folder that
holds it and the record of each of its files, in the order they were written, the Markdown last, so that a reading whose
Markdown is there is whole. Both return once the files and the names that lead to them would survive a power loss.
Locating a scan, a reading, the folder of a page, which holds its scan and all its readings, or the folder of a
document, which holds those of its pages, touches no disk.

Measuring a scan gives the size of the file that the store keeps for it, or None when it keeps none, and measuring a
reading the size of each file of its folder, under its path there, none when the folder is missing: only regular
files count, read without following a link. Listing the folders of documents gives the name of every folder of the
store, whatever its name, and listing those of the pages of a document the name of each folder of its own, with the
names of the folders of its readings, none when the store holds nothing of the document. Measuring and listing change
nothing.

The store never overwrites a file: a scan written where the store holds the same content keeps the file it holds, one
written where the page holds another scan raises StoreHoldsAnotherScan, and a reading written under an id that the page
already holds raises StoreHoldsTheReading; each changes nothing. A file of the store is read-only, so that no write
through another of its names changes it. Another failure of the disk raises OSError, and may leave a part of a reading
in its folder.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePath
from typing import Protocol

from ..domain.records import ReadingFile, ScanRecord
from .ocr_engine import OutputImage, RawOcrResult


class StorePathRefused(ValueError):
    """An id, an extension, a key or an illustration's name that the store builds no path from."""


class StoreHoldsAnotherScan(FileExistsError):
    """The store already holds a scan of other content for the page."""


class StoreHoldsTheReading(FileExistsError):
    """The store already holds a reading of the page under this id."""


@dataclass(frozen=True)
class StoredScan:
    location: PurePath
    record: ScanRecord


@dataclass(frozen=True)
class ReadingAddress:
    document_id: str
    page_id: str
    reading_id: str


@dataclass(frozen=True)
class StoredReading:
    folder: PurePath
    files: tuple[ReadingFile, ...]


class Store(Protocol):
    def write_scan(self, document_id: str, page_id: str, extension: str, encoded_scan: bytes) -> StoredScan: ...
    def write_reading(
        self, address: ReadingAddress, key: str, markdown: str, illustrations: Sequence[OutputImage], raw: RawOcrResult
    ) -> StoredReading: ...
    def locate_scan(self, document_id: str, page_id: str, extension: str) -> PurePath: ...
    def locate_reading(self, address: ReadingAddress) -> PurePath: ...
    def locate_page(self, document_id: str, page_id: str) -> PurePath: ...
    def locate_document(self, document_id: str) -> PurePath: ...
    def measure_scan_bytes(self, document_id: str, page_id: str, extension: str) -> int | None: ...
    def measure_reading_bytes(self, address: ReadingAddress) -> Mapping[str, int]: ...
    def list_document_folders(self) -> Sequence[str]: ...
    def list_page_folders(self, document_id: str) -> Mapping[str, Sequence[str]]: ...
