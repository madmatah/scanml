"""The store of the library (LIBRARY_DIR/.store): the scan and the readings of each page, in the folder of its document
and its page.

The store lies inside the library, so that the library's folders can publish its files as hard links, which never
cross a filesystem.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import re
import stat
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path, PurePath

from ...application.ocr_engine import OutputImage, RawOcrResult
from ...application.store import (
    ReadingAddress,
    StoredReading,
    StoredScan,
    StoreHoldsAnotherScan,
    StoreHoldsTheReading,
    StorePathRefused,
)
from ...domain.records import ReadingFile, ScanRecord
from .directory_sync import sync_directory
from .library_files import PAGE_FILE_NAME

log = logging.getLogger(__name__)

STORE_DIR = ".store"

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_KEY = re.compile(PAGE_FILE_NAME)
_ILLUSTRATION_NUMBER = re.compile(r"[0-9]+")
_SCAN_EXTENSIONS = frozenset({"jpg", "png", "webp"})
_SCAN_PREFIX = "scan."
_READINGS_FOLDER = "readings"
_READ_ONLY_MODE = 0o444
#: What a filesystem that keeps no permissions answers, such as some network shares, and what a file that another
#: user owns answers too: the file stays writable, and failing instead would fail every write there.
_MODE_UNSUPPORTED = frozenset({errno.EPERM, errno.ENOTSUP})
#: The folders of a document's folder that hold the files that an adoption takes in.
_ADOPTED_FOLDERS = ("scans",)
#: What opening a name as a directory, without following a link, answers when it is a symbolic link, another kind of
#: file, or nothing.
_NOT_A_FOLDER = frozenset({errno.ELOOP, errno.ENOTDIR, errno.ENOENT})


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
        scan = self.locate_scan(document_id, page_id, extension)
        folder = scan.parent
        self._create_folder(folder)
        if self._holds_scan(folder, scan, encoded_scan):
            # A stop may have come before the names that lead to the scan were synced.
            for directory in (folder, folder.parent, self.root):
                sync_directory(directory)
        else:
            _write_read_only_file(scan, encoded_scan)
        return StoredScan(scan, ScanRecord(hashlib.sha256(encoded_scan).hexdigest(), len(encoded_scan)))

    def find_linked_folders(self, published_document: PurePath) -> list[PurePath]:
        document_folder = Path(published_document)
        if document_folder.is_symlink():
            return [document_folder]
        return [folder for name in _ADOPTED_FOLDERS if (folder := document_folder / name).is_symlink()]

    def adopt_scan(self, document_id: str, page_id: str, extension: str, published_scan: PurePath) -> StoredScan | None:
        scan = self.locate_scan(document_id, page_id, extension)
        published = Path(published_scan)
        with self._opening_published_folder(published.parent) as published_folder:
            if published_folder is None:
                return None
            file_looked_at = _identify_regular_file(published.name, folder=published_folder)
            if file_looked_at is None:
                return None
            folder = scan.parent
            self._create_folder(folder)
            stored_names = _list_scan_names(folder)
            if stored_names and (stored_names != [scan.name] or _identify_regular_file(scan) != file_looked_at):
                raise StoreHoldsAnotherScan(errno.EEXIST, "the store holds another scan for the page", str(folder))
            if not stored_names:
                # Without following a link: what replaced the file since it was looked at is never taken in through
                # one.
                os.link(published.name, scan, src_dir_fd=published_folder, follow_symlinks=False)
        try:
            record = _seal_adopted_file(scan, file_looked_at)
        except BaseException:
            if not stored_names:
                scan.unlink(missing_ok=True)
            raise
        for directory in (folder, folder.parent, self.root):
            sync_directory(directory)
        return StoredScan(scan, record)

    def write_reading(
        self, address: ReadingAddress, key: str, markdown: str, illustrations: Sequence[OutputImage], raw: RawOcrResult
    ) -> StoredReading:
        folder = self.locate_reading(address)
        self.check_key(key)
        contents = {f"images/{_check_illustration_name(key, image.filename)}": image.data for image in illustrations}
        contents[f"ocr/{key}.json"] = (json.dumps(raw, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        contents[f"pages/{key}.md"] = markdown.encode("utf-8")
        self._create_folder(folder.parent)
        try:
            folder.mkdir()
        except FileExistsError as exc:
            raise StoreHoldsTheReading(
                errno.EEXIST, "the store already holds a reading of the page under this id", str(folder)
            ) from exc
        sync_directory(folder.parent)
        files = []
        for path, content in contents.items():
            self._create_folder((folder / path).parent)
            _write_read_only_file(folder / path, content)
            files.append(ReadingFile(path, hashlib.sha256(content).hexdigest(), len(content)))
        return StoredReading(folder, tuple(files))

    def locate_scan(self, document_id: str, page_id: str, extension: str) -> Path:
        folder = self.locate_page(document_id, page_id)
        if extension not in _SCAN_EXTENSIONS:
            raise StorePathRefused(f"not the extension of a scan: {extension!r}")
        return folder / f"{_SCAN_PREFIX}{extension}"

    def measure_scan_bytes(self, document_id: str, page_id: str, extension: str) -> int | None:
        return _measure_regular_file_bytes(self.locate_scan(document_id, page_id, extension))

    def measure_reading_bytes(self, address: ReadingAddress) -> dict[str, int]:
        folder = self.locate_reading(address)
        sizes_bytes = {}
        for directory, _, file_names in os.walk(folder):
            for file_name in file_names:
                file = Path(directory) / file_name
                size_bytes = _measure_regular_file_bytes(file)
                if size_bytes is not None:
                    sizes_bytes[file.relative_to(folder).as_posix()] = size_bytes
        return sizes_bytes

    def list_document_folders(self) -> list[str]:
        return _list_folder_names(self.root)

    def list_page_folders(self, document_id: str) -> dict[str, list[str]]:
        folder = self.locate_document(document_id)
        return {
            page_folder: _list_folder_names(folder / page_folder / _READINGS_FOLDER)
            for page_folder in _list_folder_names(folder)
        }

    def locate_reading(self, address: ReadingAddress) -> Path:
        page_folder = self.locate_page(address.document_id, address.page_id)
        if not _UUID.fullmatch(address.reading_id):
            raise StorePathRefused(f"not the id of a reading: {address.reading_id!r}")
        return page_folder / _READINGS_FOLDER / address.reading_id

    def locate_page(self, document_id: str, page_id: str) -> Path:
        document_folder = self.locate_document(document_id)
        if not _UUID.fullmatch(page_id):
            raise StorePathRefused(f"not the id of a page: {page_id!r}")
        return document_folder / page_id

    def locate_document(self, document_id: str) -> Path:
        if not _UUID.fullmatch(document_id):
            raise StorePathRefused(f"not the id of a document: {document_id!r}")
        return self.root / document_id

    def check_key(self, key: str) -> None:
        if not _KEY.fullmatch(key):
            raise StorePathRefused(f"not the key of a page: {key!r}")

    @contextmanager
    def _opening_published_folder(self, folder: Path) -> Iterator[int | None]:
        """A descriptor of a folder of the library, reached from the library's root one name at a time, none through a
        symbolic link, or None when a name on the way is one, or is no directory: what is adopted through the
        descriptor is a file of the library, where a path would follow a link out of it."""
        descriptors = [os.open(self._library_root, os.O_RDONLY | os.O_DIRECTORY)]
        try:
            for name in folder.relative_to(self._library_root).parts:
                try:
                    descriptors.append(
                        os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptors[-1])
                    )
                except OSError as exc:
                    if exc.errno not in _NOT_A_FOLDER:
                        raise
                    yield None
                    return
            yield descriptors[-1]
        finally:
            for descriptor in descriptors:
                os.close(descriptor)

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
        stored_names = _list_scan_names(folder)
        if not stored_names:
            return False
        if stored_names != [scan.name] or not _holds_content(scan, encoded_scan):
            raise StoreHoldsAnotherScan(errno.EEXIST, "the store holds another scan for the page", str(folder))
        return True


def _check_illustration_name(key: str, name: str) -> str:
    number = name.removeprefix(f"{key}_").removesuffix(".jpg")
    if name != f"{key}_{number}.jpg" or not _ILLUSTRATION_NUMBER.fullmatch(number):
        raise StorePathRefused(f"not the name of an illustration of the page {key}: {name!r}")
    return name


def _list_scan_names(folder: Path) -> list[str]:
    with os.scandir(folder) as entries:
        return sorted(entry.name for entry in entries if entry.name.startswith(_SCAN_PREFIX))


def _identify_regular_file(path: Path | str, *, folder: int | None = None) -> tuple[int, int] | None:
    # Without following a link: a symbolic link is never taken for the file it leads to.
    try:
        status = os.lstat(path, dir_fd=folder)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return (status.st_dev, status.st_ino) if stat.S_ISREG(status.st_mode) else None


def _seal_adopted_file(stored: Path, file_looked_at: tuple[int, int]) -> ScanRecord:
    """One descriptor for the check, the mode and the hash: what is made read-only and recorded is the file that was
    looked at, whatever takes its name meanwhile."""
    # Without blocking: a name that became a pipe since it was looked at is refused below instead of waited on.
    descriptor = os.open(stored, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        status = os.fstat(stream.fileno())
        if not stat.S_ISREG(status.st_mode) or (status.st_dev, status.st_ino) != file_looked_at:
            raise OSError(errno.ESTALE, "the scan changed while the store took it in", str(stored))
        _make_read_only(stream.fileno(), stored)
        os.fsync(stream.fileno())
        sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
        return ScanRecord(sha256, os.fstat(stream.fileno()).st_size)


def _measure_regular_file_bytes(path: Path) -> int | None:
    try:
        status = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return status.st_size if stat.S_ISREG(status.st_mode) else None


def _list_folder_names(folder: Path) -> list[str]:
    try:
        with os.scandir(folder) as entries:
            return sorted(entry.name for entry in entries if entry.is_dir(follow_symlinks=False))
    except (FileNotFoundError, NotADirectoryError):
        return []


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
        log.warning("cannot make %s read-only, and keep it as it is: %s", path, exc)
