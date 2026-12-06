"""Files of the library (LIBRARY_DIR): document folders, atomic writes, trash.

Nothing is ever deleted here: removed documents, removed pages and the files
that a new reading finds at a page's names are moved to ``.trash/`` with a
timestamp, a removed document or page with the folder that the store keeps
for it. The one name that goes without the trash is a hard link to a file
that the store keeps for the same page, which loses nothing.
Every file of a document or of the index is written atomically (temporary
file in the same folder, then rename), so agents reading the library never
see half-written files. A scan and the files of a page's reading are hard
links to the files that the store keeps, whole from their first moment.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import stat
import tempfile
from collections.abc import Iterable, Mapping, Sequence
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


def _create_synced_folder(folder: Path) -> None:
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


def _identify_regular_files_under(folder: Path) -> frozenset[tuple[int, int]]:
    identities = set()
    for directory, _, file_names in os.walk(folder):
        for file_name in file_names:
            status = os.lstat(Path(directory) / file_name)
            if stat.S_ISREG(status.st_mode):
                identities.add((status.st_dev, status.st_ino))
    return frozenset(identities)


@dataclass(frozen=True)
class _ReplacedNames:
    """The names that one publication takes over in a document's folder. A name that is one of the files that the
    store keeps for the page loses nothing when it goes; whatever else stands at a name moves to the publication's one
    trash folder, with its path in the document."""

    stored_files: frozenset[tuple[int, int]]
    trash_folder: Path
    document_folder: Path

    def link(self, name: Path, stored_file: Path) -> None:
        if _is_same_file(name, stored_file):
            return
        if os.path.lexists(name) and not _is_one_of(name, self.stored_files):
            self._move_to_trash(name)
        _replace_with_link(name, stored_file)

    def remove(self, name: Path) -> None:
        if _is_one_of(name, self.stored_files):
            name.unlink()
        else:
            self._move_to_trash(name)

    def _move_to_trash(self, name: Path) -> None:
        destination = self.trash_folder / name.relative_to(self.document_folder)
        destination.parent.mkdir(parents=True, exist_ok=True)
        os.rename(name, destination)


class _RestoredNames:
    """The names that the start of the api gives back to a page in a document's folder. Only a name that is free, or
    that is one of the files that the store keeps for the page, changes; whatever else stands at a name is a file of
    someone else, which the start leaves where it is, since nothing here goes to the trash."""

    def __init__(self, stored_files: frozenset[tuple[int, int]]) -> None:
        self._stored_files = stored_files
        self.changed: list[Path] = []
        self.left_alone: list[Path] = []

    def link(self, name: Path, stored_file: Path) -> None:
        if _is_same_file(name, stored_file):
            return
        if os.path.lexists(name) and not _is_one_of(name, self._stored_files):
            self.left_alone.append(name)
            return
        _create_synced_folder(name.parent)
        _replace_with_link(name, stored_file)
        self.changed.append(name)

    def remove(self, name: Path) -> None:
        if _is_one_of(name, self._stored_files):
            name.unlink()
            self.changed.append(name)
        else:
            self.left_alone.append(name)

    def report(self, document_folder: Path) -> Republication:
        return Republication(
            changed_paths=tuple(name.relative_to(document_folder).as_posix() for name in self.changed),
            paths_left_alone=tuple(name.relative_to(document_folder).as_posix() for name in self.left_alone),
        )


def _is_one_of(name: Path, files: frozenset[tuple[int, int]]) -> bool:
    # Read without following a link: a symbolic link is a file of someone else, whatever it points to.
    status = os.lstat(name)
    return stat.S_ISREG(status.st_mode) and (status.st_dev, status.st_ino) in files


def _replace_with_link(name: Path, stored_file: Path) -> None:
    # A rename replaces the name at once, so that a reader finds the earlier file or the new one, never neither.
    temporary = name.with_name(f".{name.name}.{secrets.token_hex(8)}.tmp")
    os.link(stored_file, temporary, follow_symlinks=False)
    try:
        os.replace(temporary, name)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _illustration_name_pattern(key: str) -> str:
    """What names an illustration of the page: its key, then a number, so that no page takes for its own the
    illustration of a page whose key starts with its key, nor a file that someone named after it."""
    return rf"{re.escape(key)}_[0-9]+\.jpg"


def _check_reading_paths(key: str, paths: Sequence[str]) -> None:
    if not re.fullmatch(PAGE_FILE_NAME, key):
        raise ReadingPathRefused(f"not the key of a page: {key!r}")
    escaped_key = re.escape(key)
    reading_path = re.compile(
        rf"pages/{escaped_key}\.md|ocr/{escaped_key}\.json|images/{_illustration_name_pattern(key)}"
    )
    for path in paths:
        if not reading_path.fullmatch(path):
            raise ReadingPathRefused(f"not a file of a reading of the page {key}: {path!r}")


def _list_illustration_names(images_folder: Path, key: str) -> list[Path]:
    illustration_name = re.compile(_illustration_name_pattern(key))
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
        _create_synced_folder(self.document_dir(slug))

    # -- pages -------------------------------------------------------------

    def locate_scan(self, slug: str, key: str, extension: str) -> Path:
        return self.document_dir(slug) / "scans" / f"{key}.{extension}"

    def publish_scan(self, slug: str, key: str, extension: str, stored_scan: PurePath) -> None:
        scan = self.locate_scan(slug, key, extension)
        _create_synced_folder(scan.parent)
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
            stored_files=_identify_regular_files_under(Path(stored_page)),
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
            _create_synced_folder(name.parent)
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
            _create_synced_folder(markdown_name.parent)
            replaced_names.link(markdown_name, Path(stored_reading) / markdown_path)
            sync_directory(markdown_name.parent)

    def republish_scan(
        self, slug: str, key: str, extension: str, stored_scan: PurePath, *, stored_page: PurePath
    ) -> Republication:
        restored_names = _RestoredNames(_identify_regular_files_under(Path(stored_page)))
        restored_names.link(self.locate_scan(slug, key, extension), Path(stored_scan))
        _sync_parents(restored_names.changed)
        return restored_names.report(self.document_dir(slug))

    def republish_reading(
        self, slug: str, key: str, stored_reading: PurePath, paths: Sequence[str], *, stored_page: PurePath
    ) -> Republication:
        folder = self.document_dir(slug)
        markdown_path = f"pages/{key}.md"
        _check_reading_paths(key, paths)
        restored_names = _RestoredNames(_identify_regular_files_under(Path(stored_page)))
        for path in paths:
            if path != markdown_path:
                restored_names.link(folder / path, Path(stored_reading) / path)
        for name in self._list_standing_reading_names(slug, key):
            if name.relative_to(folder).as_posix() not in paths:
                restored_names.remove(name)
        names_changed_before_the_markdown = list(restored_names.changed)
        _sync_parents(names_changed_before_the_markdown)
        if markdown_path in paths:
            restored_names.link(folder / markdown_path, Path(stored_reading) / markdown_path)
            _sync_parents(restored_names.changed[len(names_changed_before_the_markdown) :])
        return restored_names.report(folder)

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
