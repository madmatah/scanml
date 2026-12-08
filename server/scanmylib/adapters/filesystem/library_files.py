"""Files of the library (LIBRARY_DIR): document folders, atomic writes, trash.

Nothing is ever deleted here: removed documents, removed pages and the files
that a new reading finds at a page's names are moved to ``.trash/`` with a
timestamp, a removed document or page with the folder that the store keeps
for it. Two names only go without the trash. The first, at any time, is a
hard link to a file that the store keeps for the same page. The second, when
the start of the api publishes a page again and at no other time, is a
regular file that holds the content of the stored file it becomes, under
another inode, as a restore without hard links leaves it. What arrives at
that name between the last look at the copy and the rename is replaced
without the trash: that moment is accepted, since closing it would leave the
page's name missing for a moment, where the rename never leaves the name
without a file.
Every file of a document or of the index is written atomically (temporary
file in the same folder, then rename), so agents reading the library never
see half-written files. A scan and the files of a page's reading are hard
links to the files that the store keeps, whole from their first moment.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import secrets
import stat
import tempfile
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path, PurePath

from ...application.clock import Clock
from ...application.library_files import ReadingPathRefused, Republication
from ...domain import timestamps
from .directory_sync import sync_directory

TRASH_DIR = ".trash"
_TRASHED_STORE_DIR = "store"
DOCUMENT_MARKDOWN = "document.md"
DOCUMENT_METADATA = "document.json"
INDEX_MARKDOWN = "INDEX.md"
INDEX_METADATA = "library.json"

#: What names a per-page file, and so what a page's key may be: it holds no separator and starts with no dot, so that
#: no path built from it leaves its folder.
PAGE_FILE_NAME = r"[A-Za-z0-9_-][A-Za-z0-9._-]*"
# Files of a document folder that may be served or exported.
_DOCUMENT_FILE = re.compile(
    rf"document\.md|document\.json|pages/{PAGE_FILE_NAME}\.md|images/{PAGE_FILE_NAME}\.jpg"
    rf"|ocr/{PAGE_FILE_NAME}\.json|scans/{PAGE_FILE_NAME}\.(?:jpg|png|webp)"
)
_SUBFOLDERS = ("pages", "images", "ocr", "scans")
#: What opening a name as a directory, without following a link, answers when it is a symbolic link, another kind of
#: file, or nothing.
_NOT_A_FOLDER = frozenset({errno.ELOOP, errno.ENOTDIR, errno.ENOENT})
#: What reading a name without following a link answers when it became a symbolic link, or went, since it was looked
#: at.
_NOT_A_FILE_TO_READ = frozenset({errno.ELOOP, errno.ENOENT, errno.ENOTDIR})
_RELATIVE_NAMES = frozenset({os.curdir, os.pardir})


def atomic_write(path: Path, data: bytes) -> None:
    """Write `data` to `path` so that readers see either the old or the new file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def create_synced_folder(folder: Path) -> None:
    missing = []
    directory = folder
    while not directory.exists():
        missing.append(directory)
        directory = directory.parent
    for directory in reversed(missing):
        directory.mkdir(exist_ok=True)
        sync_directory(directory.parent)


def _sync_parents(names: Iterable[Path]) -> None:
    for directory in sorted({name.parent for name in names}):
        sync_directory(directory)


def _is_same_file(path: Path, other_path: Path) -> bool:
    """Whether the two names are one file, a symbolic link being a file of its own, whatever it points to."""
    try:
        status = os.lstat(path)
    except FileNotFoundError:
        return False
    other_status = os.lstat(other_path)
    return (status.st_dev, status.st_ino) == (other_status.st_dev, other_status.st_ino)


def _is_reached_through_link(library_root: Path, name: Path) -> bool:
    return any(folder.is_symlink() for folder in name.parents if library_root in folder.parents)


def _identify_regular_files_under(folder: Path) -> frozenset[tuple[int, int]]:
    identities = set()
    for directory, _, file_names in os.walk(folder):
        for file_name in file_names:
            status = os.lstat(Path(directory) / file_name)
            if stat.S_ISREG(status.st_mode):
                identities.add((status.st_dev, status.st_ino))
    return frozenset(identities)


class _StoredFiles:
    """The files that the store keeps for a page, listed at the first name that is checked against them: a start
    that finds every name already at its stored file never walks the page's folder of the store, which grows with each
    reading."""

    def __init__(self, stored_page: Path) -> None:
        self._stored_page = stored_page
        self._identities: frozenset[tuple[int, int]] | None = None

    def holds(self, name: Path) -> bool:
        # Read without following a link: a symbolic link is a file of someone else, whatever it points to.
        status = os.lstat(name)
        if not stat.S_ISREG(status.st_mode):
            return False
        if self._identities is None:
            self._identities = _identify_regular_files_under(self._stored_page)
        return (status.st_dev, status.st_ino) in self._identities


@dataclass(frozen=True)
class _ReplacedNames:
    """The names that one publication takes over in a document's folder. A name that is one of the files that the
    store keeps for the page loses nothing when it goes; whatever else stands at a name moves to the publication's one
    trash folder, with its path in the document."""

    stored_files: _StoredFiles
    trash_folder: Path
    document_folder: Path

    def link(self, name: Path, stored_file: Path) -> None:
        if _is_same_file(name, stored_file):
            return
        if os.path.lexists(name) and not self.stored_files.holds(name):
            self._move_to_trash(name)
        _replace_with_link(name, stored_file)

    def remove(self, name: Path) -> None:
        if self.stored_files.holds(name):
            name.unlink()
        else:
            self._move_to_trash(name)

    def _move_to_trash(self, name: Path) -> None:
        destination = self.trash_folder / name.relative_to(self.document_folder)
        destination.parent.mkdir(parents=True, exist_ok=True)
        os.rename(name, destination)


class _RestoredNames:
    """The names that the api gives back to a page in a document's folder, at its start or when it puts the missing
    ones back. Only a name that is free, that is one of the files that the store keeps for the page, or, at the start
    only, that is a copy of the stored file it becomes, changes; whatever else stands at a name is a file of someone
    else, which stays where it is, since nothing here goes to the trash. No name is made or removed under a folder
    that is a symbolic link: where it leads is no folder of the library, and may lie on another filesystem, where no
    link to the store can be made."""

    def __init__(self, stored_files: _StoredFiles, library_root: Path, *, should_replace_copies: bool) -> None:
        self._stored_files = stored_files
        self._library_root = library_root
        self._should_replace_copies = should_replace_copies
        self.changed: list[Path] = []
        self.left_alone: list[Path] = []

    def link(self, name: Path, stored_file: Path) -> None:
        if _is_reached_through_link(self._library_root, name):
            if os.path.lexists(name):
                self.left_alone.append(name)
            return
        if _is_same_file(name, stored_file):
            return
        if os.path.lexists(name) and not self._stored_files.holds(name):
            if self._should_replace_copies and _replace_unchanged_copy_with_link(self._library_root, name, stored_file):
                self.changed.append(name)
            else:
                self.left_alone.append(name)
            return
        create_synced_folder(name.parent)
        _replace_with_link(name, stored_file)
        self.changed.append(name)

    def remove(self, name: Path) -> None:
        if self._stored_files.holds(name) and not _is_reached_through_link(self._library_root, name):
            name.unlink()
            self.changed.append(name)
        else:
            self.left_alone.append(name)

    def report(self, document_folder: Path) -> Republication:
        return Republication(
            changed_paths=tuple(name.relative_to(document_folder).as_posix() for name in self.changed),
            paths_left_alone=tuple(name.relative_to(document_folder).as_posix() for name in self.left_alone),
        )


def _build_markdown_path(key: str) -> str:
    return f"pages/{key}.md"


def _link_all_but_the_markdown(
    restored_names: _RestoredNames, document_folder: Path, key: str, stored_reading: Path, paths: Sequence[str]
) -> None:
    markdown_path = _build_markdown_path(key)
    for path in paths:
        if path != markdown_path:
            restored_names.link(document_folder / path, stored_reading / path)


def _link_the_markdown_last(
    restored_names: _RestoredNames, document_folder: Path, key: str, stored_reading: Path, paths: Sequence[str]
) -> None:
    markdown_path = _build_markdown_path(key)
    names_changed_before_the_markdown = list(restored_names.changed)
    _sync_parents(names_changed_before_the_markdown)
    if markdown_path in paths:
        restored_names.link(document_folder / markdown_path, stored_reading / markdown_path)
        _sync_parents(restored_names.changed[len(names_changed_before_the_markdown) :])


@contextmanager
def opening_library_folder(library_root: Path, folder: Path) -> Iterator[int | None]:
    """A descriptor of a folder of the library, reached from the library's root one name at a time, none through a
    symbolic link, or None when a name on the way is one, is no directory, or names its own folder or the one above:
    what is read or taken in through the descriptor is a file of the library, where a path would follow a link, or a
    parent folder, out of it."""
    names = folder.relative_to(library_root).parts
    if not _RELATIVE_NAMES.isdisjoint(names):
        yield None
        return
    descriptors = [os.open(library_root, os.O_RDONLY | os.O_DIRECTORY)]
    try:
        for name in names:
            try:
                descriptors.append(os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptors[-1]))
            except OSError as exc:
                if exc.errno not in _NOT_A_FOLDER:
                    raise
                yield None
                return
        yield descriptors[-1]
    finally:
        for descriptor in descriptors:
            os.close(descriptor)


def _replace_unchanged_copy_with_link(library_root: Path, name: Path, stored_file: Path) -> bool:
    """Whether the name became the stored file, which it does only as a regular file of the same content under another
    inode, as a restore without hard links leaves it: nothing is lost with it. Both hashes are read from the two
    files now, never from a record: a stored file that changed since it was recorded then differs from the copy,
    which may be the last good one, and stays. A copy that changed while it was hashed stays too."""
    with opening_library_folder(library_root, name.parent) as folder:
        if folder is None:
            return False
        copy_size_bytes = measure_regular_file_bytes(name.name, folder)
        if copy_size_bytes is None or copy_size_bytes != measure_regular_file_bytes(stored_file, None):
            return False
        stored_hash = hash_file_that_stays_unchanged(stored_file, None)
        if stored_hash is None or stored_hash != hash_file_that_stays_unchanged(name.name, folder):
            return False
        temporary_name = f".{name.name}.{secrets.token_hex(8)}.tmp"
        os.link(stored_file, temporary_name, dst_dir_fd=folder, follow_symlinks=False)
        try:
            # Nothing makes a rename conditional: what takes the name between the last look at the copy and this
            # rename is replaced with it.
            os.replace(temporary_name, name.name, src_dir_fd=folder, dst_dir_fd=folder)
        except BaseException:
            with suppress(FileNotFoundError):
                os.unlink(temporary_name, dir_fd=folder)
            raise
    return True


def measure_regular_file_bytes(path: Path | str, folder: int | None) -> int | None:
    try:
        status = os.lstat(path, dir_fd=folder)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return status.st_size if stat.S_ISREG(status.st_mode) else None


def hash_file_that_stays_unchanged(path: Path | str, folder: int | None) -> tuple[int, str] | None:
    """The size and the SHA-256 of a regular file, read without following a link, or None for anything else, and for a
    file that is not the same before and after its hash, by its inode, its size, its modification time or its change
    time."""
    try:
        status = os.lstat(path, dir_fd=folder)
        if not stat.S_ISREG(status.st_mode):
            return None
        # Without blocking: a name that became a pipe since it was looked at is refused below instead of waited on.
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        with os.fdopen(descriptor, "rb") as stream:
            if _describe_file_state(os.fstat(stream.fileno())) != _describe_file_state(status):
                return None
            sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
        if _describe_file_state(os.lstat(path, dir_fd=folder)) != _describe_file_state(status):
            return None
    except OSError as exc:
        if exc.errno not in _NOT_A_FILE_TO_READ:
            raise
        return None
    return status.st_size, sha256


def _describe_file_state(status: os.stat_result) -> tuple[int, int, int, int, int]:
    return status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns, status.st_ctime_ns


def _replace_with_link(name: Path, stored_file: Path) -> None:
    # A rename replaces the name at once, so that a reader finds the earlier file or the new one, never neither.
    temporary = name.with_name(f".{name.name}.{secrets.token_hex(8)}.tmp")
    os.link(stored_file, temporary, follow_symlinks=False)
    try:
        os.replace(temporary, name)
    finally:
        # A rename between two names of one file changes nothing and keeps both (rename(2)): the temporary name would
        # stay where another writer, such as a start whose thread outlived its cancellation, gave the name to the
        # same stored file in the meantime.
        temporary.unlink(missing_ok=True)


def build_illustration_name_pattern(key: str) -> str:
    """What names an illustration of the page: its key, then a number, so that no page takes for its own the
    illustration of a page whose key starts with its key, nor a file that someone named after it."""
    return rf"{re.escape(key)}_[0-9]+\.jpg"


def _check_reading_paths(key: str, paths: Sequence[str]) -> None:
    if not re.fullmatch(PAGE_FILE_NAME, key):
        raise ReadingPathRefused(f"not the key of a page: {key!r}")
    escaped_key = re.escape(key)
    reading_path = re.compile(
        rf"pages/{escaped_key}\.md|ocr/{escaped_key}\.json|images/{build_illustration_name_pattern(key)}"
    )
    for path in paths:
        if not reading_path.fullmatch(path):
            raise ReadingPathRefused(f"not a file of a reading of the page {key}: {path!r}")


def _list_illustration_names(images_folder: Path, key: str) -> list[Path]:
    illustration_name = re.compile(build_illustration_name_pattern(key))
    if not images_folder.is_dir():
        return []
    return sorted(name for name in images_folder.iterdir() if illustration_name.fullmatch(name.name))


def _move_under(folder: Path, moved_folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    os.rename(moved_folder, folder / moved_folder.name)


def _make_folder_for_the_trashed_store(trash_folder: Path) -> Path | None:
    if os.path.lexists(trash_folder) and (trash_folder.is_symlink() or not trash_folder.is_dir()):
        return None
    folder = trash_folder / _TRASHED_STORE_DIR
    try:
        trash_folder.mkdir(exist_ok=True)
        # Made here, never found: a link that stands at this name would lead the store's folder out of the trash.
        os.mkdir(folder)
    except FileExistsError:
        return None
    return folder


def _json_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


class FilesystemLibrary:
    """Paths and file operations under the library root."""

    def __init__(self, root: Path, clock: Clock) -> None:
        self.root = root
        self._clock = clock

    @property
    def trash(self) -> Path:
        return self.root / TRASH_DIR

    def prepare(self) -> None:
        self.trash.mkdir(parents=True, exist_ok=True)

    def document_dir(self, slug: str) -> Path:
        return self.root / slug

    def locate_document(self, slug: str) -> Path:
        return self.document_dir(slug)

    def has_folder(self, slug: str) -> bool:
        return self.document_dir(slug).exists()

    def create_folder(self, slug: str) -> None:
        create_synced_folder(self.document_dir(slug))

    # -- pages -------------------------------------------------------------

    def locate_scan(self, slug: str, key: str, extension: str) -> Path:
        return self.document_dir(slug) / "scans" / f"{key}.{extension}"

    def publish_scan(self, slug: str, key: str, extension: str, stored_scan: PurePath) -> None:
        scan = self.locate_scan(slug, key, extension)
        create_synced_folder(scan.parent)
        if not _is_same_file(scan, Path(stored_scan)):
            if os.path.lexists(scan):
                self._move_to_trash(slug, [scan], f"{slug}-{timestamps.compact(self._clock.now())}-page-{key}")
            os.link(stored_scan, scan, follow_symlinks=False)
        sync_directory(scan.parent)

    def page_markdown_path(self, slug: str, key: str) -> Path:
        return self.document_dir(slug) / "pages" / f"{key}.md"

    def read_page_markdown(self, slug: str, key: str) -> str:
        """Content of pages/<key>.md, empty if the page has no OCR output (yet)."""
        try:
            return self.page_markdown_path(slug, key).read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return ""

    def _page_outputs(self, slug: str, key: str) -> list[Path]:
        folder = self.document_dir(slug)
        candidates = [folder / "pages" / f"{key}.md", folder / "ocr" / f"{key}.json"]
        candidates += _list_illustration_names(folder / "images", key)
        return [path for path in candidates if path.is_file()]

    def publish_reading(
        self,
        slug: str,
        key: str,
        stored_reading: PurePath,
        paths: Sequence[str],
        *,
        stored_page: PurePath,
        page_has_reading: bool,
    ) -> None:
        folder = self.document_dir(slug)
        markdown_path = f"pages/{key}.md"
        _check_reading_paths(key, paths)
        replaced_names = _ReplacedNames(
            stored_files=_StoredFiles(Path(stored_page)),
            trash_folder=self._unique_trash_dir(f"{slug}-{timestamps.compact(self._clock.now())}-ocr-{key}"),
            document_folder=folder,
        )
        markdown_name = folder / markdown_path
        if not page_has_reading and os.path.lexists(markdown_name):
            # A page that no reading backs has nothing to put back: its Markdown goes first, so that a publication
            # that stops midway never leaves it above the files of another reading, after a power loss too.
            replaced_names.remove(markdown_name)
            sync_directory(markdown_name.parent)
        other_names = [folder / path for path in paths if path != markdown_path]
        for name in other_names:
            create_synced_folder(name.parent)
            replaced_names.link(name, Path(stored_reading) / name.relative_to(folder))
        lacking_names = [
            name
            for name in self._list_standing_reading_names(slug, key)
            if name.relative_to(folder).as_posix() not in paths
        ]
        for name in lacking_names:
            replaced_names.remove(name)
        _sync_parents([*other_names, *lacking_names])
        if markdown_path in paths:
            create_synced_folder(markdown_name.parent)
            replaced_names.link(markdown_name, Path(stored_reading) / markdown_path)
            sync_directory(markdown_name.parent)

    def republish_scan(
        self, slug: str, key: str, extension: str, stored_scan: PurePath, *, stored_page: PurePath
    ) -> Republication:
        return self._restore_scan(slug, key, extension, stored_scan, stored_page, should_replace_copies=True)

    def put_back_scan(
        self, slug: str, key: str, extension: str, stored_scan: PurePath, *, stored_page: PurePath
    ) -> tuple[str, ...]:
        republication = self._restore_scan(slug, key, extension, stored_scan, stored_page, should_replace_copies=False)
        return republication.changed_paths

    def _restore_scan(
        self,
        slug: str,
        key: str,
        extension: str,
        stored_scan: PurePath,
        stored_page: PurePath,
        *,
        should_replace_copies: bool,
    ) -> Republication:
        restored_names = _RestoredNames(
            _StoredFiles(Path(stored_page)), self.root, should_replace_copies=should_replace_copies
        )
        restored_names.link(self.locate_scan(slug, key, extension), Path(stored_scan))
        _sync_parents(restored_names.changed)
        return restored_names.report(self.document_dir(slug))

    def republish_reading(
        self, slug: str, key: str, stored_reading: PurePath, paths: Sequence[str], *, stored_page: PurePath
    ) -> Republication:
        folder = self.document_dir(slug)
        _check_reading_paths(key, paths)
        restored_names = _RestoredNames(_StoredFiles(Path(stored_page)), self.root, should_replace_copies=True)
        _link_all_but_the_markdown(restored_names, folder, key, Path(stored_reading), paths)
        for name in self._list_standing_reading_names(slug, key):
            if name.relative_to(folder).as_posix() not in paths:
                restored_names.remove(name)
        _link_the_markdown_last(restored_names, folder, key, Path(stored_reading), paths)
        return restored_names.report(folder)

    def put_back_reading(
        self, slug: str, key: str, stored_reading: PurePath, paths: Sequence[str], *, stored_page: PurePath
    ) -> tuple[str, ...]:
        folder = self.document_dir(slug)
        _check_reading_paths(key, paths)
        restored_names = _RestoredNames(_StoredFiles(Path(stored_page)), self.root, should_replace_copies=False)
        _link_all_but_the_markdown(restored_names, folder, key, Path(stored_reading), paths)
        _link_the_markdown_last(restored_names, folder, key, Path(stored_reading), paths)
        return restored_names.report(folder).changed_paths

    def _list_standing_reading_names(self, slug: str, key: str) -> list[Path]:
        folder = self.document_dir(slug)
        candidates = [folder / "pages" / f"{key}.md", folder / "ocr" / f"{key}.json"]
        candidates += _list_illustration_names(folder / "images", key)
        return [name for name in candidates if os.path.lexists(name)]

    def trash_page(self, slug: str, key: str, extension: str, stored_page: PurePath) -> Path | None:
        files = self._page_outputs(slug, key)
        scan = self.locate_scan(slug, key, extension)
        if scan.is_file():
            files.append(scan)
        stored_folder = Path(stored_page)
        if not files and not os.path.lexists(stored_folder):
            return None
        trash_folder = self._move_to_trash(slug, files, f"{slug}-{timestamps.compact(self._clock.now())}-page-{key}")
        if os.path.lexists(stored_folder):
            _move_under(trash_folder / _TRASHED_STORE_DIR / stored_folder.parent.name, stored_folder)
        return trash_folder

    def trash_stored_page(self, slug: str, key: str, stored_page: PurePath) -> Path:
        stored_folder = Path(stored_page)
        trash_folder = self._unique_trash_dir(f"{slug}-{timestamps.compact(self._clock.now())}-page-{key}")
        _move_under(trash_folder / _TRASHED_STORE_DIR / stored_folder.parent.name, stored_folder)
        return trash_folder

    # -- documents ---------------------------------------------------------

    def trash_document(self, slug: str, stored_document: PurePath) -> Path | None:
        folder = self.document_dir(slug)
        stored_folder = Path(stored_document)
        has_folder = os.path.lexists(folder)
        if not has_folder and not os.path.lexists(stored_folder):
            return None
        timestamp = timestamps.compact(self._clock.now())
        trash_folder = self._unique_trash_dir(f"{slug}-{timestamp}")
        if has_folder:
            os.rename(folder, trash_folder)
        if os.path.lexists(stored_folder):
            folder_for_the_store = _make_folder_for_the_trashed_store(trash_folder)
            if folder_for_the_store is None:
                folder_for_the_store = self._unique_trash_dir(f"{slug}-{timestamp}-store") / _TRASHED_STORE_DIR
            _move_under(folder_for_the_store, stored_folder)
        return trash_folder

    def has_document_markdown(self, slug: str) -> bool:
        return (self.document_dir(slug) / DOCUMENT_MARKDOWN).is_file()

    def read_document_markdown(self, slug: str) -> str:
        return (self.document_dir(slug) / DOCUMENT_MARKDOWN).read_text(encoding="utf-8")

    def write_document(self, slug: str, markdown: str, metadata: Mapping[str, object]) -> None:
        folder = self.document_dir(slug)
        atomic_write(folder / DOCUMENT_METADATA, _json_bytes(metadata))
        atomic_write(folder / DOCUMENT_MARKDOWN, markdown.encode("utf-8"))

    def write_index(self, markdown: str, metadata: Mapping[str, object]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        atomic_write(self.root / INDEX_METADATA, _json_bytes(metadata))
        atomic_write(self.root / INDEX_MARKDOWN, markdown.encode("utf-8"))

    def resolve_document_file(self, slug: str, relative: str) -> Path | None:
        """Path of a servable file of the document, or None (unknown, missing, traversal)."""
        if not _DOCUMENT_FILE.fullmatch(relative):
            return None
        folder = self.document_dir(slug).resolve()
        path = (folder / relative).resolve()
        if not path.is_relative_to(folder) or not path.is_file():
            return None
        return path

    def export_entries(self, slug: str, include_scans: bool) -> list[tuple[str, Path]]:
        """(archive name, path) of the document's files, for export.zip."""
        folder = self.document_dir(slug)
        entries: list[tuple[str, Path]] = []
        for name in (DOCUMENT_MARKDOWN, DOCUMENT_METADATA):
            if (folder / name).is_file():
                entries.append((f"{slug}/{name}", folder / name))
        for subfolder in _SUBFOLDERS:
            if subfolder == "scans" and not include_scans:
                continue
            for path in self._regular_files(folder / subfolder):
                relative = f"{subfolder}/{path.name}"
                if _DOCUMENT_FILE.fullmatch(relative):
                    entries.append((f"{slug}/{relative}", path))
        return entries

    @staticmethod
    def _regular_files(folder: Path) -> Iterable[Path]:
        if not folder.is_dir():
            return []
        with os.scandir(folder) as scan:
            names = sorted(e.name for e in scan if e.is_file(follow_symlinks=False))
        return [folder / name for name in names]

    # -- trash -------------------------------------------------------------

    def _unique_trash_dir(self, name: str) -> Path:
        self.prepare()
        target = self.trash / name
        suffix = 2
        while os.path.lexists(target):
            target = self.trash / f"{name}-{suffix}"
            suffix += 1
        return target

    def _move_to_trash(self, slug: str, files: Sequence[Path], name: str) -> Path:
        """Move files of a document folder into a new trash folder, keeping their layout."""
        target = self._unique_trash_dir(name)
        folder = self.document_dir(slug)
        for path in files:
            destination = target / path.relative_to(folder)
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.rename(path, destination)
        return target
