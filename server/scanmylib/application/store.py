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
reading the size of the file that the store keeps at each of the paths given, under that path, and none for a path
where it keeps no file or that names no file of a reading: only regular files count, read without following a link,
neither at the name nor at the folder that holds it nor at the folder of the reading, and no folder is listed, so that
a page costs what its recorded files cost, whatever else its reading's folder holds. Listing the folders of documents
gives the name of every folder of the store, whatever its name, and listing those of the pages of a document the name
of each folder of its own, with the names of the folders of its readings, none when the store holds nothing of the
document. Measuring and listing change nothing.

Adopting a scan takes in the file that a library written before the store holds for a page, at the location given
in its document's folder: the store gives that file a second name, its own, makes it read-only, and returns where it
keeps it and the record of its content, read from its own name, once that name would survive a power loss. Only a
regular file is adopted, read without following a link: a symbolic link, a directory, anything else or nothing at the
location returns None, and changes nothing, neither there nor where a link leads. The folders that lead to the
location from the library's root are held to the same rule: a location reached through a folder that is a symbolic
link returns None too, so that no file is taken in from where such a link leads. Finding the linked folders of a
document's folder, given by its location, returns that folder alone when it is a symbolic link itself, and otherwise
those of its folders an adoption takes files from that are one: nothing is adopted from them. Checking a key raises
StorePathRefused for one that names no file of a page. A scan that the store already keeps
for the page as that same file, as an adoption that stopped midway leaves it, is completed and recorded. One that it
keeps as another file of the same content, by size then SHA-256, both computed from the two files at that moment, is
kept, made read-only and recorded in its place, and the file at the location stays as it is, a copy that publishing
the scan again turns into the store's file; one of another content, or under another extension, raises
StoreHoldsAnotherScan, and changes nothing: the store never overwrites a file, and whoever adopts or writes the scan
moves the page's folder of the store to the trash first.

Adopting a reading takes in the OCR output that a library written before the store holds for a page, as its first
reading. Identifying the published OCR output of a page, in the document's folder given by its location, gives the
regular files that stand at the page's names there, its Markdown, its raw OCR result and its illustrations named
<key>_<n>.jpg, each under its path in that folder with the identity of the file, read without following a link,
neither at the name nor at a folder that leads to it; the path of the Markdown, whether a file stands there or not;
and the paths where something else than a regular file stands, which is left alone. Identifying the reading folders
of a page gives, for each folder of its readings that an id names, the identity of everything it holds that is no
directory, under its path there; none when the store holds nothing of the page. Neither changes anything. Adopting a
reading under an address gives each file given, by its path and its identity, a second name in the folder of that
reading, its own path there, makes it read-only, and returns the folder and the record of each file, read from the
store's name, in the order they were taken in, the Markdown last, once the names would survive a power loss. The
folder may exist, as an adoption that stopped midway leaves it: a file that already has its name there is not linked
again, and is made read-only and recorded as the others. A file that is no longer the one identified, or that is
reached through a symbolic link, raises OSError, and so does a name of the folder that another file holds, which is
never replaced; the files taken in before stay in the folder. Reading the declared engine of a reading gives what its
raw OCR result declares of its engine, as it is, untrusted, and None when the reading has no raw result, or one
that is no regular file, that is larger than a result may be, or that does not read as a JSON object. Reading the
Markdown of a reading gives the text of the file that the store keeps for it, read without following a link, its
invalid bytes replaced, and None when the store keeps no regular file there. Reading an illustration of a reading,
given by its name, gives the bytes of the file that the store keeps for it, read the same way, and None when the store
keeps no regular file there.

The store never overwrites a file: a scan written where the store holds the same content keeps the file it holds, one
written where the page holds another scan raises StoreHoldsAnotherScan, and a reading written under an id that the page
already holds raises StoreHoldsTheReading; each changes nothing. A file of the store is read-only, so that no write
through another of its names changes it. Another failure of the disk raises OSError, and may leave a part of a reading
in its folder.

Six ports share this contract, each with what its client calls: Store, for the library that receives and reads the
pages, ReconciledStore, for the reconciliation at the start of the api, PublishedStore, for the publisher that assembles
a document from the text of its pages and puts back the names that its pages lost, MeasuredStore, which the last two
extend, for the guard on a page's stored files, MeasuredReadingStore, which MeasuredStore and Store extend, for the
guard on the files of a reading, and PageReadingsStore, for the queries of a page's readings. The guard is the two
functions that follow the ports, which are no port themselves: whoever gives a page's names to the files that the store
keeps for it asks the guard first whether the store still keeps the scan, and each file of the reading, under the size
that was recorded, and leaves the page as it is when it does not.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePath
from typing import Protocol

from ..domain.readings import FileIdentity, find_files_not_as_recorded, is_scan_as_recorded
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


@dataclass(frozen=True)
class PublishedOcrOutput:
    markdown_path: str
    files: Mapping[str, FileIdentity]
    paths_left_alone: tuple[str, ...]


class MeasuredReadingStore(Protocol):
    def measure_reading_bytes(self, address: ReadingAddress, paths: Collection[str]) -> Mapping[str, int]: ...


class MeasuredStore(MeasuredReadingStore, Protocol):
    def measure_scan_bytes(self, document_id: str, page_id: str, extension: str) -> int | None: ...


class Store(MeasuredReadingStore, Protocol):
    def write_scan(self, document_id: str, page_id: str, extension: str, encoded_scan: bytes) -> StoredScan: ...
    def write_reading(
        self, address: ReadingAddress, key: str, markdown: str, illustrations: Sequence[OutputImage], raw: RawOcrResult
    ) -> StoredReading: ...
    def locate_reading(self, address: ReadingAddress) -> PurePath: ...
    def locate_page(self, document_id: str, page_id: str) -> PurePath: ...
    def locate_document(self, document_id: str) -> PurePath: ...


class ReconciledStore(MeasuredStore, Protocol):
    def adopt_scan(
        self, document_id: str, page_id: str, extension: str, published_scan: PurePath
    ) -> StoredScan | None: ...
    def find_linked_folders(self, published_document: PurePath) -> Sequence[PurePath]: ...
    def check_key(self, key: str) -> None: ...
    def identify_published_ocr_output(self, key: str, published_document: PurePath) -> PublishedOcrOutput: ...
    def identify_reading_folders(self, document_id: str, page_id: str) -> Mapping[str, Mapping[str, FileIdentity]]: ...
    def adopt_reading(
        self,
        address: ReadingAddress,
        key: str,
        published_document: PurePath,
        published_files: Mapping[str, FileIdentity],
    ) -> StoredReading: ...
    def read_declared_engine(self, address: ReadingAddress, key: str) -> object: ...
    def locate_scan(self, document_id: str, page_id: str, extension: str) -> PurePath: ...
    def locate_reading(self, address: ReadingAddress) -> PurePath: ...
    def locate_page(self, document_id: str, page_id: str) -> PurePath: ...
    def locate_document(self, document_id: str) -> PurePath: ...
    def list_document_folders(self) -> Sequence[str]: ...
    def list_page_folders(self, document_id: str) -> Mapping[str, Sequence[str]]: ...


class PublishedStore(MeasuredStore, Protocol):
    def read_reading_markdown(self, address: ReadingAddress, key: str) -> str | None: ...
    def check_key(self, key: str) -> None: ...
    def locate_scan(self, document_id: str, page_id: str, extension: str) -> PurePath: ...
    def locate_reading(self, address: ReadingAddress) -> PurePath: ...
    def locate_page(self, document_id: str, page_id: str) -> PurePath: ...


class PageReadingsStore(Protocol):
    def read_reading_markdown(self, address: ReadingAddress, key: str) -> str | None: ...
    def read_reading_illustration(self, address: ReadingAddress, key: str, name: str) -> bytes | None: ...


@dataclass(frozen=True)
class ScanNotAsRecorded:
    recorded_size_bytes: int
    stored_size_bytes: int | None


def find_scan_not_as_recorded(
    store: MeasuredStore, document_id: str, page_id: str, extension: str, scan_record: ScanRecord
) -> ScanNotAsRecorded | None:
    stored_size_bytes = store.measure_scan_bytes(document_id, page_id, extension)
    if is_scan_as_recorded(scan_record.size_bytes, stored_size_bytes):
        return None
    return ScanNotAsRecorded(scan_record.size_bytes, stored_size_bytes)


def find_reading_files_not_as_recorded(
    store: MeasuredReadingStore, address: ReadingAddress, recorded_files: Sequence[ReadingFile]
) -> list[str]:
    recorded_sizes_bytes = {file.path: file.size_bytes for file in recorded_files}
    return find_files_not_as_recorded(
        recorded_sizes_bytes, store.measure_reading_bytes(address, recorded_sizes_bytes.keys())
    )
