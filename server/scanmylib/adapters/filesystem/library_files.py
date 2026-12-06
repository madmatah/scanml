"""Files of the library (LIBRARY_DIR): document folders, atomic writes, trash.

Nothing is ever deleted here: removed documents, removed pages and OCR
results replaced by a new run are moved to ``.trash/`` with a timestamp.
Every file of a document or of the index is written atomically (temporary
file in the same folder, then rename), so agents reading the library never
see half-written files. A scan and the files of a page's reading are hard
links to the files that the store keeps, whole from their first moment.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path, PurePath

from ...application.clock import Clock
from ...application.library_files import ReadingPathRefused
from ...domain import timestamps
from .directory_sync import sync_directory

TRASH_DIR = ".trash"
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
        images = folder / "images"
        if images.is_dir():
            candidates += sorted(images.glob(f"{key}_*.jpg"))
        return [path for path in candidates if path.is_file()]

    def publish_reading(self, slug: str, key: str, stored_reading: PurePath, paths: Sequence[str]) -> None:
        folder = self.document_dir(slug)
        markdown_path = f"pages/{key}.md"
        escaped_key = re.escape(key)
        reading_path = re.compile(rf"pages/{escaped_key}\.md|ocr/{escaped_key}\.json|images/{escaped_key}_[0-9]+\.jpg")
        for path in paths:
            if not reading_path.fullmatch(path):
                raise ReadingPathRefused(f"not a file of a reading of the page {key}: {path!r}")
        standing = self._standing_reading_names(slug, key, paths)
        if standing:
            self._move_to_trash(slug, standing, f"{slug}-{timestamps.compact(self._clock.now())}-ocr-{key}")
            _sync_parents(standing)
        # The Markdown comes last, after the other names are synced: its presence means that the page's output is
        # whole, after a power loss too.
        markdown_last = (
            [path for path in paths if path != markdown_path],
            [path for path in paths if path == markdown_path],
        )
        for group in markdown_last:
            names = [folder / path for path in group]
            for path, name in zip(group, names, strict=True):
                _create_synced_folder(name.parent)
                os.link(Path(stored_reading) / path, name, follow_symlinks=False)
            _sync_parents(names)

    def _standing_reading_names(self, slug: str, key: str, paths: Sequence[str]) -> list[Path]:
        folder = self.document_dir(slug)
        candidates = [folder / "pages" / f"{key}.md", folder / "ocr" / f"{key}.json"]
        candidates += sorted((folder / "images").glob(f"{key}_*.jpg"))
        candidates += [folder / path for path in paths]
        return [name for name in dict.fromkeys(candidates) if os.path.lexists(name)]

    def trash_page(self, slug: str, key: str, extension: str) -> Path | None:
        """Move a page's scan and OCR outputs to the trash."""
        files = self._page_outputs(slug, key)
        scan = self.locate_scan(slug, key, extension)
        if scan.is_file():
            files.append(scan)
        if not files:
            return None
        return self._move_to_trash(slug, files, f"{slug}-{timestamps.compact(self._clock.now())}-page-{key}")

    # -- documents ---------------------------------------------------------

    def trash_document(self, slug: str) -> Path | None:
        """Move a whole document folder to the trash."""
        folder = self.document_dir(slug)
        if not folder.exists():
            return None
        target = self._unique_trash_dir(f"{slug}-{timestamps.compact(self._clock.now())}")
        os.rename(folder, target)
        return target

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
        while target.exists():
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
