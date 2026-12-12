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
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path, PurePath

from ...application.ocr_engine import OutputImage, RawOcrResult
from ...application.store import (
    PublishedOcrOutput,
    ReadingAddress,
    StoredReading,
    StoredScan,
    StoreHoldsAnotherScan,
    StoreHoldsTheReading,
    StorePathRefused,
)
from ...domain.readings import FileIdentity
from ...domain.records import ReadingFile, ScanRecord
from ...domain.text import is_uuid
from .directory_sync import sync_directory
from .library_files import (
    PAGE_FILE_NAME,
    build_illustration_name_pattern,
    create_synced_folder,
    hash_file_that_stays_unchanged,
    measure_regular_file_bytes,
    opening_library_folder,
)

log = logging.getLogger(__name__)

STORE_DIR = ".store"

_KEY = re.compile(PAGE_FILE_NAME)
_SCAN_EXTENSIONS = frozenset({"jpg", "png", "webp"})
_SCAN_PREFIX = "scan."
_READINGS_FOLDER = "readings"
_READ_ONLY_MODE = 0o444
#: What a filesystem that keeps no permissions answers, such as some network shares, and what a file that another
#: user owns answers too: the file stays writable, and failing instead would fail every write there.
_MODE_UNSUPPORTED = frozenset({errno.EPERM, errno.ENOTSUP})
_ILLUSTRATIONS_FOLDER = "images"
_RAW_RESULTS_FOLDER = "ocr"
_MARKDOWN_FOLDER = "pages"
#: The folders of a document's folder that hold the files that an adoption takes in.
_ADOPTED_FOLDERS = ("scans", _ILLUSTRATIONS_FOLDER, _RAW_RESULTS_FOLDER, _MARKDOWN_FOLDER)
_READING_FILE_PATH = re.compile(
    rf"(?P<folder>{_ILLUSTRATIONS_FOLDER}|{_RAW_RESULTS_FOLDER}|{_MARKDOWN_FOLDER})/(?P<file_name>{PAGE_FILE_NAME})"
)
#: What opening a name as a directory, without following a link, answers when it is nothing, another kind of file, or
#: a symbolic link.
_NOT_A_FOLDER_TO_OPEN = frozenset({errno.ENOENT, errno.ENOTDIR, errno.ELOOP})
_CHANGED_MEANWHILE = "the file changed while the store took it in"
#: What opening a name to read it, without following a link and without blocking, answers when it is nothing, a
#: symbolic link, or a socket.
_NOT_A_FILE_TO_OPEN = frozenset({errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.ENXIO})
#: Beyond what a result of the sandbox holds once the api rebuilt it: a larger file at a raw OCR result's name is not
#: read for the identity of its engine.
_MAX_RAW_RESULT_BYTES = 16 * 1024 * 1024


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
        create_synced_folder(folder)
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
            create_synced_folder(folder)
            stored_names = _list_scan_names(folder)
            file_to_seal: FileIdentity | None = file_looked_at
            if stored_names and (stored_names != [scan.name] or _identify_regular_file(scan) != file_looked_at):
                # The scan that the store keeps stays when it holds the content of the one adopted, as a library
                # restored without its hard links leaves the two: the store never overwrites a file.
                if stored_names != [scan.name] or not _is_copy_of(scan, published.name, published_folder):
                    raise StoreHoldsAnotherScan(errno.EEXIST, "the store holds another scan for the page", str(folder))
                file_to_seal = _identify_regular_file(scan)
            if not stored_names:
                # Without following a link: what replaced the file since it was looked at is never taken in through
                # one.
                os.link(published.name, scan, src_dir_fd=published_folder, follow_symlinks=False)
        if file_to_seal is None:
            raise OSError(errno.ESTALE, _CHANGED_MEANWHILE, str(scan))
        try:
            record = _seal_adopted_file(scan, file_to_seal)
        except BaseException:
            if not stored_names:
                scan.unlink(missing_ok=True)
            raise
        for directory in (folder, folder.parent, self.root):
            sync_directory(directory)
        return StoredScan(scan, record)

    def identify_published_ocr_output(self, key: str, published_document: PurePath) -> PublishedOcrOutput:
        self.check_key(key)
        illustration_name = re.compile(build_illustration_name_pattern(key))
        files: dict[str, FileIdentity] = {}
        paths_left_alone = []
        for folder_name, expected_names in (
            (_ILLUSTRATIONS_FOLDER, None),
            (_RAW_RESULTS_FOLDER, [f"{key}.json"]),
            (_MARKDOWN_FOLDER, [f"{key}.md"]),
        ):
            with self._opening_published_folder(Path(published_document) / folder_name) as published_folder:
                if published_folder is None:
                    continue
                names = expected_names or sorted(
                    name for name in _list_names_in(published_folder) if illustration_name.fullmatch(name)
                )
                for name in names:
                    if not _stands_in(published_folder, name):
                        continue
                    file = _identify_regular_file(name, folder=published_folder)
                    if file is None:
                        paths_left_alone.append(f"{folder_name}/{name}")
                    else:
                        files[f"{folder_name}/{name}"] = file
        return PublishedOcrOutput(f"{_MARKDOWN_FOLDER}/{key}.md", files, tuple(paths_left_alone))

    def identify_reading_folders(self, document_id: str, page_id: str) -> dict[str, dict[str, FileIdentity]]:
        readings_folder = self.locate_page(document_id, page_id) / _READINGS_FOLDER
        return {
            name: _identify_names_under(readings_folder / name)
            for name in _list_folder_names(readings_folder)
            if is_uuid(name)
        }

    def adopt_reading(
        self,
        address: ReadingAddress,
        key: str,
        published_document: PurePath,
        published_files: Mapping[str, FileIdentity],
    ) -> StoredReading:
        folder = self.locate_reading(address)
        self.check_key(key)
        paths = _order_reading_paths(key, published_files)
        create_synced_folder(folder)
        files = []
        for path in paths:
            stored = folder / path
            published = Path(published_document) / path
            file_looked_at = published_files[path]
            create_synced_folder(stored.parent)
            is_linked_by_this_call = False
            with self._opening_published_folder(published.parent) as published_folder:
                if (
                    published_folder is None
                    or _identify_regular_file(published.name, folder=published_folder) != file_looked_at
                ):
                    raise OSError(errno.ESTALE, _CHANGED_MEANWHILE, str(published))
                if _identify_regular_file(stored) != file_looked_at:
                    # A link fails where a name is taken: the store never overwrites a file. And without following
                    # a link: what replaced the file since it was looked at is never taken in through one.
                    os.link(published.name, stored, src_dir_fd=published_folder, follow_symlinks=False)
                    is_linked_by_this_call = True
            try:
                record = _seal_adopted_file(stored, file_looked_at)
            except BaseException:
                if is_linked_by_this_call:
                    stored.unlink(missing_ok=True)
                raise
            sync_directory(stored.parent)
            files.append(ReadingFile(path, record.sha256, record.size_bytes))
        # A stop may have come before the names that lead to the reading were synced.
        for directory in (folder, folder.parent, folder.parent.parent, folder.parent.parent.parent, self.root):
            sync_directory(directory)
        return StoredReading(folder, tuple(files))

    def read_declared_engine(self, address: ReadingAddress, key: str) -> object:
        self.check_key(key)
        raw_result = self.locate_reading(address) / _RAW_RESULTS_FOLDER / f"{key}.json"
        encoded_result = _read_regular_file(raw_result, _MAX_RAW_RESULT_BYTES + 1)
        if encoded_result is None:
            return None
        if len(encoded_result) > _MAX_RAW_RESULT_BYTES:
            return None
        try:
            declared_result = json.loads(encoded_result)
        # A file of the library is read as it is: one that is no JSON, or that nests deeper than the parser goes,
        # declares nothing.
        except (ValueError, RecursionError):
            return None
        return declared_result.get("engine") if isinstance(declared_result, dict) else None

    def read_reading_markdown(self, address: ReadingAddress, key: str) -> str | None:
        self.check_key(key)
        encoded_markdown = _read_regular_file(self.locate_reading(address) / _MARKDOWN_FOLDER / f"{key}.md")
        return None if encoded_markdown is None else encoded_markdown.decode("utf-8", errors="replace")

    def read_reading_illustration(self, address: ReadingAddress, key: str, name: str) -> bytes | None:
        self.check_key(key)
        folder = self.locate_reading(address) / _ILLUSTRATIONS_FOLDER
        return _read_regular_file(folder / _check_illustration_name(key, name))

    def write_reading(
        self, address: ReadingAddress, key: str, markdown: str, illustrations: Sequence[OutputImage], raw: RawOcrResult
    ) -> StoredReading:
        folder = self.locate_reading(address)
        self.check_key(key)
        contents = {f"images/{_check_illustration_name(key, image.filename)}": image.data for image in illustrations}
        contents[f"ocr/{key}.json"] = (json.dumps(raw, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        contents[f"pages/{key}.md"] = markdown.encode("utf-8")
        create_synced_folder(folder.parent)
        try:
            folder.mkdir()
        except FileExistsError as exc:
            raise StoreHoldsTheReading(
                errno.EEXIST, "the store already holds a reading of the page under this id", str(folder)
            ) from exc
        sync_directory(folder.parent)
        files = []
        for path, content in contents.items():
            create_synced_folder((folder / path).parent)
            _write_read_only_file(folder / path, content)
            files.append(ReadingFile(path, hashlib.sha256(content).hexdigest(), len(content)))
        return StoredReading(folder, tuple(files))

    def locate_scan(self, document_id: str, page_id: str, extension: str) -> Path:
        folder = self.locate_page(document_id, page_id)
        if extension not in _SCAN_EXTENSIONS:
            raise StorePathRefused(f"not the extension of a scan: {extension!r}")
        return folder / f"{_SCAN_PREFIX}{extension}"

    def measure_scan_bytes(self, document_id: str, page_id: str, extension: str) -> int | None:
        return measure_regular_file_bytes(self.locate_scan(document_id, page_id, extension), None)

    def measure_reading_bytes(self, address: ReadingAddress, paths: Collection[str]) -> dict[str, int]:
        file_names_by_folder: dict[str, list[str]] = {}
        for path in paths:
            reading_file = _READING_FILE_PATH.fullmatch(path)
            if reading_file is not None:
                file_names_by_folder.setdefault(reading_file["folder"], []).append(reading_file["file_name"])
        sizes_bytes = {}
        with _opening_folder(self.locate_reading(address), None) as reading_folder:
            if reading_folder is None:
                return {}
            for folder_name, file_names in file_names_by_folder.items():
                with _opening_folder(folder_name, reading_folder) as folder:
                    if folder is None:
                        continue
                    for file_name in file_names:
                        size_bytes = measure_regular_file_bytes(file_name, folder)
                        if size_bytes is not None:
                            sizes_bytes[f"{folder_name}/{file_name}"] = size_bytes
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
        if not is_uuid(address.reading_id):
            raise StorePathRefused(f"not the id of a reading: {address.reading_id!r}")
        return page_folder / _READINGS_FOLDER / address.reading_id

    def locate_page(self, document_id: str, page_id: str) -> Path:
        document_folder = self.locate_document(document_id)
        if not is_uuid(page_id):
            raise StorePathRefused(f"not the id of a page: {page_id!r}")
        return document_folder / page_id

    def locate_document(self, document_id: str) -> Path:
        if not is_uuid(document_id):
            raise StorePathRefused(f"not the id of a document: {document_id!r}")
        return self.root / document_id

    def check_key(self, key: str) -> None:
        if not _KEY.fullmatch(key):
            raise StorePathRefused(f"not the key of a page: {key!r}")

    def _opening_published_folder(self, folder: Path) -> AbstractContextManager[int | None]:
        return opening_library_folder(self._library_root, folder)

    @staticmethod
    def _holds_scan(folder: Path, scan: Path, encoded_scan: bytes) -> bool:
        stored_names = _list_scan_names(folder)
        if not stored_names:
            return False
        if stored_names != [scan.name] or not _holds_content(scan, encoded_scan):
            raise StoreHoldsAnotherScan(errno.EEXIST, "the store holds another scan for the page", str(folder))
        return True


def _is_illustration_name(key: str, name: str) -> bool:
    return re.fullmatch(build_illustration_name_pattern(key), name) is not None


def _check_illustration_name(key: str, name: str) -> str:
    if not _is_illustration_name(key, name):
        raise StorePathRefused(f"not the name of an illustration of the page {key}: {name!r}")
    return name


def _order_reading_paths(key: str, paths: Collection[str]) -> list[str]:
    """The paths of a reading in the order its files enter the store: the Markdown last, whose presence tells a whole
    reading."""
    last_paths = (f"{_RAW_RESULTS_FOLDER}/{key}.json", f"{_MARKDOWN_FOLDER}/{key}.md")
    illustration_paths = sorted(set(paths).difference(last_paths))
    for path in illustration_paths:
        if not path.startswith(f"{_ILLUSTRATIONS_FOLDER}/"):
            raise StorePathRefused(f"not a file of a reading of the page {key}: {path!r}")
        _check_illustration_name(key, path.removeprefix(f"{_ILLUSTRATIONS_FOLDER}/"))
    return [*illustration_paths, *(path for path in last_paths if path in paths)]


@contextmanager
def _opening_folder(name: Path | str, parent: int | None) -> Iterator[int | None]:
    """A descriptor of the folder, or None when its name is a symbolic link, another kind of file or nothing: what is
    measured through the descriptor is a file of that folder, where a path would follow a link out of it."""
    try:
        descriptor = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    except OSError as exc:
        if exc.errno not in _NOT_A_FOLDER_TO_OPEN:
            raise
        yield None
        return
    try:
        yield descriptor
    finally:
        os.close(descriptor)


def _stands_in(folder: int, name: str) -> bool:
    try:
        os.lstat(name, dir_fd=folder)
    except FileNotFoundError:
        return False
    return True


def _list_names_in(folder: int) -> list[str]:
    with os.scandir(folder) as entries:
        return [entry.name for entry in entries]


def _identify_names_under(folder: Path) -> dict[str, FileIdentity]:
    """Each name of the folder that is no directory, a symbolic link as the link it is."""
    identities = {}
    for directory, folder_names, file_names in os.walk(folder):
        for name in (*folder_names, *file_names):
            status = os.lstat(Path(directory) / name)
            if not stat.S_ISDIR(status.st_mode):
                identities[(Path(directory) / name).relative_to(folder).as_posix()] = FileIdentity(
                    status.st_dev, status.st_ino
                )
    return identities


def _list_scan_names(folder: Path) -> list[str]:
    with os.scandir(folder) as entries:
        return sorted(entry.name for entry in entries if entry.name.startswith(_SCAN_PREFIX))


def _identify_regular_file(path: Path | str, *, folder: int | None = None) -> FileIdentity | None:
    # Without following a link: a symbolic link is never taken for the file it leads to.
    try:
        status = os.lstat(path, dir_fd=folder)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return FileIdentity(status.st_dev, status.st_ino) if stat.S_ISREG(status.st_mode) else None


def _read_regular_file(path: Path, max_bytes: int | None = None) -> bytes | None:
    try:
        # Without blocking: a name that is a pipe is refused below instead of waited on.
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        if exc.errno not in _NOT_A_FILE_TO_OPEN:
            raise
        return None
    try:
        is_regular_file = stat.S_ISREG(os.fstat(descriptor).st_mode)
    except BaseException:
        os.close(descriptor)
        raise
    if not is_regular_file:
        os.close(descriptor)
        return None
    with os.fdopen(descriptor, "rb") as stream:
        return stream.read(max_bytes)


def _is_copy_of(stored: Path, published_name: str, published_folder: int) -> bool:
    """By size, then by SHA-256, so that two files of different sizes are never read."""
    published_size_bytes = measure_regular_file_bytes(published_name, published_folder)
    if published_size_bytes is None or published_size_bytes != measure_regular_file_bytes(stored, None):
        return False
    published_hash = hash_file_that_stays_unchanged(published_name, published_folder)
    return published_hash is not None and published_hash == hash_file_that_stays_unchanged(stored, None)


def _seal_adopted_file(stored: Path, file_looked_at: FileIdentity) -> ScanRecord:
    """One descriptor for the check, the mode and the hash: what is made read-only and recorded is the file that was
    looked at, whatever takes its name meanwhile."""
    # Without blocking: a name that became a pipe since it was looked at is refused below instead of waited on.
    descriptor = os.open(stored, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        status = os.fstat(stream.fileno())
        if not stat.S_ISREG(status.st_mode) or FileIdentity(status.st_dev, status.st_ino) != file_looked_at:
            raise OSError(errno.ESTALE, _CHANGED_MEANWHILE, str(stored))
        _make_read_only(stream.fileno(), stored)
        os.fsync(stream.fileno())
        sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
        return ScanRecord(sha256, os.fstat(stream.fileno()).st_size)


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
