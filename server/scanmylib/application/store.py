"""The store keeps the scan of each page under the ids of its document and of its page, which are lowercase hyphenated
UUIDs, and under the scan's extension, jpg, png or webp: any other id or extension raises StorePathRefused, before any
file is touched. Writing a scan returns where the store keeps it and the record of its content, once the file and the
names that lead to it would survive a power loss. The store never overwrites a file: a scan written where the store
holds the same content keeps the file it holds, and one written where the page holds another scan raises
StoreHoldsAnotherScan and changes nothing. A file of the store is read-only, so that no write through another of its
names changes it. Another failure of the disk raises OSError.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePath
from typing import Protocol

from ..domain.records import ScanRecord


class StorePathRefused(ValueError):
    """An id or an extension that the store builds no path from."""


class StoreHoldsAnotherScan(FileExistsError):
    """The store already holds a scan of other content for the page."""


@dataclass(frozen=True)
class StoredScan:
    location: PurePath
    record: ScanRecord


class Store(Protocol):
    def write_scan(self, document_id: str, page_id: str, extension: str, encoded_scan: bytes) -> StoredScan: ...
