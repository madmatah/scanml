"""The store of the library (LIBRARY_DIR/.store): the scan of each page, in the folder of its document and its page.

The store lies inside the library, so that the library's folders can publish its files as hard links, which never
cross a filesystem.
"""

from __future__ import annotations

import errno
import hashlib
import logging
import os
import re
import stat
import tempfile
from pathlib import Path

from ...application.store import StoredScan, StoreHoldsAnotherScan, StorePathRefused
from ...domain.records import ScanRecord
from .directory_sync import sync_directory

log = logging.getLogger(__name__)

STORE_DIR = ".store"

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_SCAN_EXTENSIONS = frozenset({"jpg", "png", "webp"})
_SCAN_PREFIX = "scan."
_READ_ONLY_MODE = 0o444
#: What a filesystem that keeps no permissions answers, such as some network shares: its files stay writable, and
#: failing instead would fail every write there.
_MODE_UNSUPPORTED = frozenset({errno.EPERM, errno.ENOTSUP})


class HardLinksUnavailable(OSError):
    """The library's filesystem cannot give a file of the store a second name in the library."""


class FilesystemStore:
    def __init__(self, library_root: Path) -> None:
        self._library_root = library_root

    @property
    def root(self) -> Path:
        return self._library_root / STORE_DIR

    def prepare(self) -> None:
        """Create the store, and raise HardLinksUnavailable when the library cannot link its files."""
        is_new = not self.root.exists()
        self.root.mkdir(parents=True, exist_ok=True)
        if is_new:
            sync_directory(self._library_root)
        self._check_hard_links()

    def _check_hard_links(self) -> None:
        descriptor, stored = tempfile.mkstemp(dir=self.root, prefix=".hard-link-check.", suffix=".tmp")
        os.close(descriptor)
        published = self._library_root / Path(stored).name
        try:
            os.link(stored, published)
        except OSError as exc:
            raise HardLinksUnavailable(
                exc.errno,
                f"cannot make a hard link from the library's store, {self.root}, to the library ({exc.strerror}):"
                " the library publishes each file of its store as a hard link, so it must be on one filesystem that"
                " makes them, as ext4, XFS, Btrfs, ZFS and NTFS do, and FAT, exFAT and some network shares do not",
            ) from exc
        finally:
            published.unlink(missing_ok=True)
            Path(stored).unlink(missing_ok=True)

    def write_scan(self, document_id: str, page_id: str, extension: str, encoded_scan: bytes) -> StoredScan:
        folder = self._locate_page_folder(document_id, page_id)
        if extension not in _SCAN_EXTENSIONS:
            raise StorePathRefused(f"not the extension of a scan: {extension!r}")
        scan = folder / f"{_SCAN_PREFIX}{extension}"
        self._create_folder(folder)
        if self._holds_scan(folder, scan, encoded_scan):
            # A stop may have come before the names that lead to the scan were synced.
            for directory in (folder, folder.parent, self.root):
                sync_directory(directory)
        else:
            _write_read_only_file(scan, encoded_scan)
        return StoredScan(scan, ScanRecord(hashlib.sha256(encoded_scan).hexdigest(), len(encoded_scan)))

    def _locate_page_folder(self, document_id: str, page_id: str) -> Path:
        for name, checked_id in (("document", document_id), ("page", page_id)):
            if not _UUID.fullmatch(checked_id):
                raise StorePathRefused(f"not the id of a {name}: {checked_id!r}")
        return self.root / document_id / page_id

    def _create_folder(self, folder: Path) -> None:
        missing = []
        directory = folder
        while not directory.exists():
            missing.append(directory)
            directory = directory.parent
        for directory in reversed(missing):
            directory.mkdir(exist_ok=True)
            sync_directory(directory.parent)

    @staticmethod
    def _holds_scan(folder: Path, scan: Path, encoded_scan: bytes) -> bool:
        with os.scandir(folder) as entries:
            stored_names = sorted(entry.name for entry in entries if entry.name.startswith(_SCAN_PREFIX))
        if not stored_names:
            return False
        if stored_names != [scan.name] or not _holds_content(scan, encoded_scan):
            raise StoreHoldsAnotherScan(errno.EEXIST, "the store holds another scan for the page", str(folder))
        return True


def _holds_content(path: Path, content: bytes) -> bool:
    status = os.lstat(path)
    return stat.S_ISREG(status.st_mode) and status.st_size == len(content) and path.read_bytes() == content


def _write_read_only_file(path: Path, content: bytes) -> None:
    """Write `content` at `path`, which must be free: the file appears whole, read-only and synced, or not at all."""
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            _make_read_only(stream.fileno(), path)
            os.fsync(stream.fileno())
        # A link, unlike a rename, fails when the name is taken: the store never overwrites a file.
        os.link(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    sync_directory(path.parent)


def _make_read_only(descriptor: int, path: Path) -> None:
    try:
        os.fchmod(descriptor, _READ_ONLY_MODE)
    except OSError as exc:
        if exc.errno not in _MODE_UNSUPPORTED:
            raise
        log.warning("cannot make %s read-only, whose filesystem does not support it: %s", path, exc)
