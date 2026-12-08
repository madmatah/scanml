"""The library's files on disk (adapters/filesystem/library_files.py): atomic writes, the scan and the reading published
as links to the store's files, trash, safe file resolution."""

from __future__ import annotations

import contextlib
import errno
import functools
import hashlib
import os
import stat
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from io import BufferedReader
from pathlib import Path
from typing import NamedTuple

import pytest

from scanmylib.adapters.filesystem.library_files import TRASH_DIR, FilesystemLibrary, atomic_write
from scanmylib.application.library_files import ReadingPathRefused, Republication
from support import FixedClock, fail_directory_syncs

SLUG = "book"
KEY = "20261012-201530_1a2b3c4d"
SCAN = b"scan"
OTHER_SCAN = b"another scan"
SCAN_WRITTEN_MEANWHILE = b"nacs"
MARKDOWN_OF_THE_SAME_SIZE = b"txet"
ONE_SECOND_NANOSECONDS = 1_000_000_000
SCAN_PATH = f"scans/{KEY}.jpg"
ILLUSTRATION = b"img"
PAGE_MARKDOWN = "text"
MARKDOWN_PATH = f"pages/{KEY}.md"
RAW_RESULT_PATH = f"ocr/{KEY}.json"
FIRST_ILLUSTRATION_PATH = f"images/{KEY}_1.jpg"
SECOND_ILLUSTRATION_PATH = f"images/{KEY}_2.jpg"
READING = {FIRST_ILLUSTRATION_PATH: ILLUSTRATION, RAW_RESULT_PATH: b"{}", MARKDOWN_PATH: PAGE_MARKDOWN.encode()}
READING_WITHOUT_ILLUSTRATION = {RAW_RESULT_PATH: b"{}", MARKDOWN_PATH: PAGE_MARKDOWN.encode()}
EARLIER_READING = {
    FIRST_ILLUSTRATION_PATH: b"i1",
    SECOND_ILLUSTRATION_PATH: b"i2",
    RAW_RESULT_PATH: b'{"v": 1}',
    MARKDOWN_PATH: b"v1",
}
LATER_READING = {FIRST_ILLUSTRATION_PATH: b"j1", RAW_RESULT_PATH: b'{"v": 2}', MARKDOWN_PATH: b"v2"}
DOCUMENT_FILES = ("document.md", "document.json")
DOCUMENT_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"
PAGE_ID = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
SCAN_AND_CURRENT_READING_FILE_COUNT = 1 + len(LATER_READING)
SCAN_AND_EVERY_READING_FILE_COUNT = 1 + len(EARLIER_READING) + len(LATER_READING)
LONGER_KEY = f"{KEY}_1"
LONGER_KEY_ILLUSTRATION_PATH = f"images/{LONGER_KEY}_2.jpg"
SOMEONE_S_NOTES = b"notes that someone keeps beside the page"
BOOK_MARKDOWN = "# Book\n"
BOOK_METADATA = {"title": "Book"}
TRASHED_AT = datetime(2026, 10, 12, 20, 15, 30, tzinfo=timezone(timedelta(hours=2)))


class RefusedPath(NamedTuple):
    path: str
    files_it_names: tuple[str, ...]


class PublishedScan(NamedTuple):
    stored_file: tuple[int, int]
    published_file: tuple[int, int]
    scan_names: list[str]
    trash_folders: list[Path]


class ScanPublishedOverAFile(NamedTuple):
    stored_file: tuple[int, int]
    published_file: tuple[int, int]
    found_file: tuple[int, int]
    trash_folder_names: list[str]
    trashed_files: list[tuple[int, int]]


def put_a_scan_of_other_content(scan_name: Path, stored_scan: Path) -> None:
    scan_name.write_bytes(OTHER_SCAN)


def put_a_copy_of_the_stored_scan(scan_name: Path, stored_scan: Path) -> None:
    scan_name.write_bytes(stored_scan.read_bytes())


def put_a_symbolic_link_to_the_stored_scan(scan_name: Path, stored_scan: Path) -> None:
    scan_name.symlink_to(stored_scan)


def put_a_scan_of_other_content_and_the_same_size(scan_name: Path, stored_scan: Path) -> None:
    scan_name.write_bytes(SCAN_WRITTEN_MEANWHILE)


def put_a_copy_of_the_stored_scan_in_a_folder_that_is_a_symbolic_link(scan_name: Path, stored_scan: Path) -> None:
    folder_elsewhere = scan_name.parent.parent.with_name("scans-kept-elsewhere")
    folder_elsewhere.mkdir()
    scan_name.parent.rmdir()
    scan_name.parent.symlink_to(folder_elsewhere)
    scan_name.write_bytes(stored_scan.read_bytes())


def write_other_content_in_place(copy: Path) -> None:
    modified_at_nanoseconds = copy.stat().st_mtime_ns
    copy.write_bytes(SCAN_WRITTEN_MEANWHILE)
    # A later time, set here: two writes in one tick of the kernel's clock may bear the same time.
    os.utime(copy, ns=(modified_at_nanoseconds, modified_at_nanoseconds + ONE_SECOND_NANOSECONDS))


def replace_with_a_file_of_other_content(copy: Path) -> None:
    modified_at_nanoseconds = copy.stat().st_mtime_ns
    replacement = copy.with_name("replacement")
    replacement.write_bytes(SCAN_WRITTEN_MEANWHILE)
    os.utime(replacement, ns=(modified_at_nanoseconds, modified_at_nanoseconds))
    os.replace(replacement, copy)


def change_the_copy_once_hashed(
    hashed_path: Path, copy: Path, change_the_copy: Callable[[Path], None]
) -> Callable[..., object]:
    """A file_digest that hashes as the real one, and changes the copy once it has hashed the file at the path."""
    hash_file = hashlib.file_digest
    hashed_file = identify_file(hashed_path)

    def hash_then_change_the_copy(stream: BufferedReader, algorithm: str) -> object:
        digest = hash_file(stream, algorithm)
        status = os.fstat(stream.fileno())
        if (status.st_dev, status.st_ino) == hashed_file:
            change_the_copy(copy)
        return digest

    return hash_then_change_the_copy


def capture_published_scan(files: FilesystemLibrary, stored_scan: Path) -> PublishedScan:
    scans_folder = files.root / SLUG / "scans"
    return PublishedScan(
        stored_file=identify_file(stored_scan),
        published_file=identify_file(scans_folder / f"{KEY}.jpg"),
        scan_names=os.listdir(scans_folder),
        trash_folders=sorted(files.trash.iterdir()),
    )


class PublishedReading(NamedTuple):
    stored_files: dict[str, tuple[int, int]]
    published_files: dict[str, tuple[int, int]]
    trash_folders: list[Path]


def capture_published_reading(files: FilesystemLibrary, stored_reading: Path) -> PublishedReading:
    return PublishedReading(
        stored_files=identify_files_under(stored_reading),
        published_files=identify_files_under(files.document_dir(SLUG)),
        trash_folders=sorted(files.trash.iterdir()),
    )


class TrashedTwice(NamedTuple):
    first_trash: Path | None
    second_trash: Path | None


class Trashed(NamedTuple):
    returned_trash_folder: Path | None
    trash_folders: list[Path]
    trashed_files: dict[str, tuple[int, int]]
    published_files: dict[str, tuple[int, int]]
    stored_files: dict[str, tuple[int, int]]
    left_files: dict[str, tuple[int, int]]
    left_stored_files: dict[str, tuple[int, int]]


class DocumentTrashedApartFromItsStore(NamedTuple):
    returned_trash_folder: Path | None
    trash_folder_names: list[str]
    stored_files: dict[str, tuple[int, int]]
    files_of_the_store_s_trash_folder: dict[str, tuple[int, int]]
    left_stored_files: dict[str, tuple[int, int]]
    is_a_name_left_to_the_document: bool
    what_stood_at_the_document_s_name: tuple[int, int]
    trash_folders: dict[str, tuple[int, int]]


class DocumentTrashedBesideALink(NamedTuple):
    trash_folder_names: list[str]
    names_where_the_link_leads_before: list[str]
    names_where_the_link_leads: list[str]


class TrashedAgain(NamedTuple):
    returned_trash_folder: Path | None
    trashed_files: dict[str, tuple[int, int]]


class PageTrashedBesideAnImage(NamedTuple):
    found_images: dict[str, tuple[int, int]]
    left_images: dict[str, tuple[int, int]]


def locate_stored_document(files: FilesystemLibrary) -> Path:
    return files.root / ".store" / DOCUMENT_ID


def locate_stored_page_of_the_document(files: FilesystemLibrary) -> Path:
    return locate_stored_document(files) / PAGE_ID


def store_the_scan_of_the_page_of_the_document(files: FilesystemLibrary) -> Path:
    stored_scan = locate_stored_page_of_the_document(files) / "scan.jpg"
    stored_scan.parent.mkdir(parents=True)
    stored_scan.write_bytes(SCAN)
    return stored_scan


def store_and_publish_a_page_read_twice(files: FilesystemLibrary) -> None:
    stored_page = locate_stored_page_of_the_document(files)
    files.publish_scan(SLUG, KEY, "jpg", store_the_scan_of_the_page_of_the_document(files))
    for name, contents in (("earlier", EARLIER_READING), ("later", LATER_READING)):
        stored_reading = stored_page / "readings" / name
        for path, content in contents.items():
            (stored_reading / path).parent.mkdir(parents=True, exist_ok=True)
            (stored_reading / path).write_bytes(content)
        files.publish_reading(
            SLUG, KEY, stored_reading, list(contents), stored_page=stored_page, page_has_reading=name == "later"
        )


def locate_folder_elsewhere(files: FilesystemLibrary) -> Path:
    return files.root.with_name("kept-elsewhere")


def replace_the_document_s_folder_with_a_link_to_a_folder_elsewhere(files: FilesystemLibrary) -> None:
    files.document_dir(SLUG).rmdir()
    files.document_dir(SLUG).symlink_to(locate_folder_elsewhere(files))


def replace_the_document_s_folder_with_a_link_to_nothing(files: FilesystemLibrary) -> None:
    files.document_dir(SLUG).rmdir()
    files.document_dir(SLUG).symlink_to(locate_folder_elsewhere(files) / "missing")


def replace_the_document_s_folder_with_a_file(files: FilesystemLibrary) -> None:
    files.document_dir(SLUG).rmdir()
    files.document_dir(SLUG).write_bytes(SOMEONE_S_NOTES)


def put_a_folder_named_store_in_the_document_s_folder(files: FilesystemLibrary) -> None:
    put_file(files, "store/notes", SOMEONE_S_NOTES)


def put_a_file_named_store_in_the_document_s_folder(files: FilesystemLibrary) -> None:
    put_file(files, "store", SOMEONE_S_NOTES)


def put_a_link_named_store_in_the_document_s_folder(files: FilesystemLibrary) -> None:
    (files.document_dir(SLUG) / "store").symlink_to(locate_folder_elsewhere(files))


DOCUMENT_FOLDERS_THAT_HOLD_A_LINK_ON_THE_WAY_OF_THE_STORE = (
    ("a symbolic link to a folder elsewhere", replace_the_document_s_folder_with_a_link_to_a_folder_elsewhere),
    ("a symbolic link to nothing", replace_the_document_s_folder_with_a_link_to_nothing),
    ("a folder that holds a symbolic link named store", put_a_link_named_store_in_the_document_s_folder),
)
DOCUMENT_FOLDERS_THAT_CANNOT_TAKE_THE_STORE = (
    *DOCUMENT_FOLDERS_THAT_HOLD_A_LINK_ON_THE_WAY_OF_THE_STORE,
    ("a file", replace_the_document_s_folder_with_a_file),
    ("a folder that holds a folder named store", put_a_folder_named_store_in_the_document_s_folder),
    ("a folder that holds a file named store", put_a_file_named_store_in_the_document_s_folder),
)


def make_folder_elsewhere_with_someone_s_notes(files: FilesystemLibrary) -> Path:
    folder_elsewhere = locate_folder_elsewhere(files)
    folder_elsewhere.mkdir()
    (folder_elsewhere / "notes").write_bytes(SOMEONE_S_NOTES)
    return folder_elsewhere


def put_a_link_at_the_name_once_its_folder_is_asked_for(
    monkeypatch: pytest.MonkeyPatch, name: Path, link_target: Path
) -> None:
    """An os.mkdir that makes folders as the real one, once a link took the name, as another process would."""
    make_folder = os.mkdir

    def put_the_link_then_make_the_folder(path: str | os.PathLike[str], mode: int = 0o777) -> None:
        if Path(path) == name:
            name.symlink_to(link_target)
        make_folder(path, mode)

    monkeypatch.setattr(os, "mkdir", put_the_link_then_make_the_folder)


def identify_trashed_files(files: FilesystemLibrary) -> dict[str, tuple[int, int]]:
    return {
        path.relative_to(trash_folder).as_posix(): identify_file(path)
        for trash_folder in files.trash.iterdir()
        for path in trash_folder.rglob("*")
        if not path.is_dir()
    }


def capture_trashed(
    files: FilesystemLibrary,
    returned_trash_folder: Path | None,
    published_files: dict[str, tuple[int, int]],
    stored_files: dict[str, tuple[int, int]],
) -> Trashed:
    document_folder = files.document_dir(SLUG)
    return Trashed(
        returned_trash_folder=returned_trash_folder,
        trash_folders=sorted(files.trash.iterdir()),
        trashed_files=identify_trashed_files(files),
        published_files=published_files,
        stored_files=stored_files,
        left_files=identify_files_under(document_folder) if document_folder.exists() else {},
        left_stored_files=identify_files_under(files.root / ".store"),
    )


def select_trashed_names_of_the_document(trashed: Trashed) -> dict[str, tuple[int, int]]:
    return {path: file for path, file in trashed.trashed_files.items() if not path.startswith("store/")}


def select_trashed_store(trashed: Trashed) -> dict[str, tuple[int, int]]:
    return {
        path.removeprefix("store/"): file for path, file in trashed.trashed_files.items() if path.startswith("store/")
    }


def read_files_under(folder: Path) -> dict[str, bytes]:
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def write_files(document_folder: Path, relative_paths: tuple[str, ...]) -> None:
    for relative_path in relative_paths:
        path = document_folder / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")


def refuse_the_links_into_a_pages_folder(link: Callable[..., None]) -> Callable[..., None]:
    def link_all_but_into_a_pages_folder(source: object, destination: str | Path, **options: object) -> None:
        if Path(destination).parent.name == "pages":
            raise OSError(errno.ENOSPC, "No space left on device")
        link(source, destination, **options)

    return link_all_but_into_a_pages_folder


def locate_stored_page(files: FilesystemLibrary) -> Path:
    return files.root / ".store" / "page"


def store_reading(files: FilesystemLibrary, name: str, contents: Mapping[str, bytes]) -> Path:
    stored_reading = locate_stored_page(files) / "readings" / name
    for path, content in contents.items():
        (stored_reading / path).parent.mkdir(parents=True, exist_ok=True)
        (stored_reading / path).write_bytes(content)
    return stored_reading


def publish_a_reading(
    files: FilesystemLibrary, name: str, contents: Mapping[str, bytes], *, page_has_reading: bool = False
) -> Path:
    stored_reading = store_reading(files, name, contents)
    files.publish_reading(
        SLUG,
        KEY,
        stored_reading,
        list(contents),
        stored_page=locate_stored_page(files),
        page_has_reading=page_has_reading,
    )
    return stored_reading


def identify_files_under(folder: Path) -> dict[str, tuple[int, int]]:
    return {path.relative_to(folder).as_posix(): identify_file(path) for path in folder.rglob("*") if not path.is_dir()}


def store_scan(files: FilesystemLibrary) -> Path:
    stored_scan = files.root / ".store" / "scan.jpg"
    stored_scan.parent.mkdir(exist_ok=True)
    stored_scan.write_bytes(SCAN)
    return stored_scan


def identify_file(path: Path) -> tuple[int, int]:
    status = path.lstat()
    return status.st_dev, status.st_ino


def write_a_page_and_its_document(files: FilesystemLibrary) -> None:
    files.publish_scan(SLUG, KEY, "jpg", store_scan(files))
    publish_a_reading(files, "reading", READING)
    files.write_document(SLUG, BOOK_MARKDOWN, BOOK_METADATA)


class ReadingPublishedOverAnother(NamedTuple):
    stored_files: dict[str, tuple[int, int]]
    published_files: dict[str, tuple[int, int]]
    earlier_reading_contents: dict[str, bytes]
    trash_folders: list[Path]


class ReadingPublishedOverFiles(NamedTuple):
    stored_files: dict[str, tuple[int, int]]
    published_files: dict[str, tuple[int, int]]
    found_files: dict[str, tuple[int, int]]
    trash_folder_names: list[str]
    trashed_files: list[dict[str, tuple[int, int]]]


class ReadingPublishedBesideAnImage(NamedTuple):
    found_images: dict[str, tuple[int, int]]
    left_images: dict[str, tuple[int, int]]
    trash_folders: list[Path]


class EarlierOutput(NamedTuple):
    put_the_output: Callable[[FilesystemLibrary, Path], None]
    trashed_markdowns: list[bytes]


class MarkdownLeftByAFailure(NamedTuple):
    is_at_its_name: bool
    trashed_markdowns: list[bytes]


class FailedPublicationOverAReading(NamedTuple):
    earlier_markdown: tuple[int, int]
    published_markdowns: list[tuple[int, int]]
    trash_folders: list[Path]


def put_file(files: FilesystemLibrary, path: str, content: bytes) -> None:
    name = files.document_dir(SLUG) / path
    name.parent.mkdir(parents=True, exist_ok=True)
    name.write_bytes(content)


def put_notes_at_the_raw_result(files: FilesystemLibrary, stored_reading: Path) -> None:
    put_file(files, RAW_RESULT_PATH, SOMEONE_S_NOTES)


def put_a_copy_of_the_stored_markdown(files: FilesystemLibrary, stored_reading: Path) -> None:
    put_file(files, MARKDOWN_PATH, (stored_reading / MARKDOWN_PATH).read_bytes())


def put_a_markdown_of_other_content_and_the_same_size(files: FilesystemLibrary, stored_reading: Path) -> None:
    put_file(files, MARKDOWN_PATH, MARKDOWN_OF_THE_SAME_SIZE)


def put_a_copy_of_the_stored_markdown_in_a_folder_that_is_a_symbolic_link(
    files: FilesystemLibrary, stored_reading: Path
) -> None:
    folder_elsewhere = files.root / "pages-kept-elsewhere"
    folder_elsewhere.mkdir()
    (files.document_dir(SLUG) / "pages").symlink_to(folder_elsewhere)
    put_file(files, MARKDOWN_PATH, (stored_reading / MARKDOWN_PATH).read_bytes())


def put_a_symbolic_link_to_the_stored_markdown(files: FilesystemLibrary, stored_reading: Path) -> None:
    name = files.document_dir(SLUG) / MARKDOWN_PATH
    name.parent.mkdir()
    name.symlink_to(stored_reading / MARKDOWN_PATH)


def put_a_file_of_another_stored_page(files: FilesystemLibrary, stored_reading: Path) -> None:
    stored_file = files.root / ".store" / "another-page" / "readings" / "reading" / MARKDOWN_PATH
    stored_file.parent.mkdir(parents=True)
    stored_file.write_bytes(SOMEONE_S_NOTES)
    name = files.document_dir(SLUG) / MARKDOWN_PATH
    name.parent.mkdir()
    os.link(stored_file, name)


def put_a_folder_at_the_raw_result(files: FilesystemLibrary, stored_reading: Path) -> None:
    put_file(files, f"{RAW_RESULT_PATH}/notes", SOMEONE_S_NOTES)


def put_notes_at_another_illustration(files: FilesystemLibrary, stored_reading: Path) -> None:
    put_file(files, SECOND_ILLUSTRATION_PATH, SOMEONE_S_NOTES)


def put_a_symbolic_link_into_the_store_at_another_illustration(files: FilesystemLibrary, stored_reading: Path) -> None:
    name = files.document_dir(SLUG) / SECOND_ILLUSTRATION_PATH
    name.parent.mkdir()
    name.symlink_to(stored_reading / FIRST_ILLUSTRATION_PATH)


def replace_with_a_link_to_a_folder_elsewhere(files: FilesystemLibrary, folder_name: str) -> Path:
    folder_elsewhere = files.root / f"{folder_name}-kept-elsewhere"
    folder_elsewhere.mkdir()
    files.document_dir(SLUG).mkdir(exist_ok=True)
    (files.document_dir(SLUG) / folder_name).symlink_to(folder_elsewhere)
    return folder_elsewhere


def put_a_link_to_a_file_at_the_folder_of_scans(files: FilesystemLibrary) -> None:
    notes = files.root / "notes-kept-elsewhere"
    notes.write_bytes(SOMEONE_S_NOTES)
    (files.document_dir(SLUG) / "scans").symlink_to(notes)


def put_a_link_to_itself_at_the_folder_of_scans(files: FilesystemLibrary) -> None:
    (files.document_dir(SLUG) / "scans").symlink_to("scans")


LINKS_THAT_LEAD_TO_NO_FOLDER = (
    ("a symbolic link to a file", put_a_link_to_a_file_at_the_folder_of_scans),
    ("a symbolic link to itself", put_a_link_to_itself_at_the_folder_of_scans),
)


def store_scan_in_the_folder_of_the_page(files: FilesystemLibrary) -> Path:
    stored_scan = locate_stored_page(files) / "scan.jpg"
    stored_scan.parent.mkdir(parents=True)
    stored_scan.write_bytes(SCAN)
    return stored_scan


def read_name(name: Path) -> object:
    if name.is_symlink():
        return os.readlink(name)
    if name.is_dir():
        return {child.name: read_name(child) for child in sorted(name.iterdir())}
    return identify_file(name), name.read_bytes()


def read_names_under(document_folder: Path) -> dict[str, object]:
    """What stands at each name of the document's subfolders: a file with its bytes, a link with its target, or a
    folder with what it holds."""
    return {
        name.relative_to(document_folder).as_posix(): read_name(name)
        for subfolder in sorted(document_folder.iterdir())
        if subfolder.is_dir()
        for name in sorted(subfolder.iterdir())
    }


class RepublishedScan(NamedTuple):
    republication: Republication
    stored_file: tuple[int, int]
    published_file: tuple[int, int] | None
    scan_names: list[str]
    trash_folders: list[Path]


class ScanRepublishedOverAFile(NamedTuple):
    republished_scan: RepublishedScan
    found_names: dict[str, object]
    left_names: dict[str, object]


def republish_the_scan(files: FilesystemLibrary, stored_scan: Path) -> RepublishedScan:
    republication = files.republish_scan(SLUG, KEY, "jpg", stored_scan, stored_page=locate_stored_page(files))
    scan_name = files.root / SLUG / SCAN_PATH
    return RepublishedScan(
        republication=republication,
        stored_file=identify_file(stored_scan),
        published_file=identify_file(scan_name) if os.path.lexists(scan_name) else None,
        scan_names=os.listdir(scan_name.parent),
        trash_folders=sorted(files.trash.iterdir()),
    )


class RepublishedReading(NamedTuple):
    republication: Republication
    stored_files: dict[str, tuple[int, int]]
    published_files: dict[str, tuple[int, int]]
    trash_folders: list[Path]


class ReadingRepublishedOverAnother(NamedTuple):
    republished_reading: RepublishedReading
    other_reading_contents: dict[str, bytes]


class ReadingRepublishedOverFiles(NamedTuple):
    republished_reading: RepublishedReading
    found_names: dict[str, object]
    left_names: dict[str, object]


class ReadingRepublishedUnderALinkedFolder(NamedTuple):
    republished_reading: RepublishedReading
    files_where_the_link_leads: dict[str, tuple[int, int]]
    file_of_the_other_reading: tuple[int, int]


def republish_the_reading(
    files: FilesystemLibrary, stored_reading: Path, contents: Mapping[str, bytes]
) -> RepublishedReading:
    republication = files.republish_reading(
        SLUG, KEY, stored_reading, list(contents), stored_page=locate_stored_page(files)
    )
    return RepublishedReading(
        republication=republication,
        stored_files=identify_files_under(stored_reading),
        published_files=identify_files_under(files.document_dir(SLUG)),
        trash_folders=sorted(files.trash.iterdir()),
    )


def put_notes_named_after_the_page(files: FilesystemLibrary) -> None:
    put_file(files, f"images/{KEY}_notes.jpg", SOMEONE_S_NOTES)


def publish_an_illustration_of_the_longer_keyed_page(files: FilesystemLibrary) -> None:
    stored_reading = files.root / ".store" / "longer-keyed-page" / "readings" / "reading"
    (stored_reading / "images").mkdir(parents=True)
    (stored_reading / LONGER_KEY_ILLUSTRATION_PATH).write_bytes(ILLUSTRATION)
    files.publish_reading(
        SLUG,
        LONGER_KEY,
        stored_reading,
        [LONGER_KEY_ILLUSTRATION_PATH],
        stored_page=stored_reading.parent.parent,
        page_has_reading=False,
    )


IMAGES_OF_ANOTHER_NAME = (
    (
        "an illustration of a page whose key is the page's, an underscore and a number",
        publish_an_illustration_of_the_longer_keyed_page,
    ),
    ("an image that someone named after the page", put_notes_named_after_the_page),
)


def put_an_output_that_the_store_lacks(files: FilesystemLibrary, stored_reading: Path) -> None:
    for path, content in EARLIER_READING.items():
        put_file(files, path, content)


def publish_the_earlier_reading(files: FilesystemLibrary, stored_reading: Path) -> None:
    publish_a_reading(files, "earlier", EARLIER_READING)


def raise_a_full_disk(*arguments: object, **options: object) -> None:
    raise OSError(errno.ENOSPC, "No space left on device")


def refuse_every_link(patch: pytest.MonkeyPatch) -> None:
    patch.setattr(os, "link", raise_a_full_disk)


def refuse_to_take_the_second_illustration_away(remove: Callable[..., None]) -> Callable[..., None]:
    def remove_all_but_the_second_illustration(name: str | Path, *arguments: object, **options: object) -> None:
        if Path(name).name == Path(SECOND_ILLUSTRATION_PATH).name:
            raise_a_full_disk()
        remove(name, *arguments, **options)

    return remove_all_but_the_second_illustration


def refuse_the_removal_of_the_second_illustration(patch: pytest.MonkeyPatch) -> None:
    patch.setattr(os, "unlink", refuse_to_take_the_second_illustration_away(os.unlink))
    patch.setattr(os, "rename", refuse_to_take_the_second_illustration_away(os.rename))


class DiskUse(NamedTuple):
    listed_document_folders: list[str]
    synced_folders: list[tuple[int, int]]


def watch_the_disk(patch: pytest.MonkeyPatch, document_folder: Path) -> DiskUse:
    disk_use = DiskUse([], [])
    list_folder, scan_folder, sync = os.listdir, os.scandir, os.fsync

    def record_listing(folder: str | Path) -> None:
        if Path(folder).is_relative_to(document_folder):
            disk_use.listed_document_folders.append(Path(folder).relative_to(document_folder).as_posix())

    def list_recorded_folder(folder: str | Path) -> list[str]:
        record_listing(folder)
        return list_folder(folder)

    def scan_recorded_folder(folder: str | Path) -> object:
        record_listing(folder)
        return scan_folder(folder)

    def sync_recorded_folder(descriptor: int) -> None:
        status = os.fstat(descriptor)
        if stat.S_ISDIR(status.st_mode):
            disk_use.synced_folders.append((status.st_dev, status.st_ino))
        sync(descriptor)

    patch.setattr(os, "listdir", list_recorded_folder)
    patch.setattr(os, "scandir", scan_recorded_folder)
    patch.setattr(os, "fsync", sync_recorded_folder)
    return disk_use


class ScanPutBack(NamedTuple):
    changed_paths: tuple[str, ...]
    disk_use: DiskUse
    stored_file: tuple[int, int]
    published_file: tuple[int, int] | None
    scan_names: list[str]
    trash_folders: list[Path]


class ScanPutBackOverAFile(NamedTuple):
    scan_put_back: ScanPutBack
    found_names: dict[str, object]
    left_names: dict[str, object]


def put_the_scan_back(files: FilesystemLibrary, stored_scan: Path) -> ScanPutBack:
    with pytest.MonkeyPatch.context() as patch:
        disk_use = watch_the_disk(patch, files.document_dir(SLUG))
        changed_paths = files.put_back_scan(SLUG, KEY, "jpg", stored_scan, stored_page=locate_stored_page(files))
    scan_name = files.root / SLUG / SCAN_PATH
    return ScanPutBack(
        changed_paths=changed_paths,
        disk_use=disk_use,
        stored_file=identify_file(stored_scan),
        published_file=identify_file(scan_name) if os.path.lexists(scan_name) else None,
        scan_names=os.listdir(scan_name.parent),
        trash_folders=sorted(files.trash.iterdir()),
    )


class ReadingPutBack(NamedTuple):
    changed_paths: tuple[str, ...]
    disk_use: DiskUse
    stored_files: dict[str, tuple[int, int]]
    published_files: dict[str, tuple[int, int]]
    trash_folders: list[Path]


class ReadingPutBackOverAnother(NamedTuple):
    reading_put_back: ReadingPutBack
    files_of_the_other_reading: dict[str, tuple[int, int]]
    folders_whose_names_changed: list[tuple[int, int]]


class ReadingPutBackOverFiles(NamedTuple):
    reading_put_back: ReadingPutBack
    found_names: dict[str, object]
    left_names: dict[str, object]


class ReadingPutBackUnderALinkedFolder(NamedTuple):
    reading_put_back: ReadingPutBack
    names_where_the_link_leads: list[str]


def put_the_reading_back(
    files: FilesystemLibrary, stored_reading: Path, contents: Mapping[str, bytes]
) -> ReadingPutBack:
    with pytest.MonkeyPatch.context() as patch:
        disk_use = watch_the_disk(patch, files.document_dir(SLUG))
        changed_paths = files.put_back_reading(
            SLUG, KEY, stored_reading, list(contents), stored_page=locate_stored_page(files)
        )
    return ReadingPutBack(
        changed_paths=changed_paths,
        disk_use=disk_use,
        stored_files=identify_files_under(stored_reading),
        published_files=identify_files_under(files.document_dir(SLUG)),
        trash_folders=sorted(files.trash.iterdir()),
    )


def put_a_copy_of_each_stored_file(files: FilesystemLibrary, stored_reading: Path) -> None:
    for path, content in read_files_under(stored_reading).items():
        put_file(files, path, content)


class TestTheLibraryFiles:
    @pytest.fixture
    def files(self, tmp_path: Path) -> FilesystemLibrary:
        library = FilesystemLibrary(tmp_path / "library", FixedClock(TRASHED_AT))
        library.prepare()
        library.create_folder(SLUG)
        return library

    class TestTheAtomicWriteFunction:
        class TestWhenTheFileExists:
            @pytest.fixture
            def written_file(self, tmp_path: Path) -> Path:
                target = tmp_path / "a" / "b.txt"
                atomic_write(target, b"one")
                atomic_write(target, b"two")
                return target

            def test_should_replace_its_content(self, written_file: Path) -> None:
                assert written_file.read_bytes() == b"two"

            def test_should_leave_no_temporary_file_beside_it(self, written_file: Path) -> None:
                assert os.listdir(written_file.parent) == ["b.txt"]

            def test_should_let_everyone_read_it_and_only_its_owner_write_it(self, written_file: Path) -> None:
                assert oct(written_file.stat().st_mode & 0o777) == "0o644"

    class TestTheLocateScanMethod:
        @pytest.fixture
        def scan_path(self, files: FilesystemLibrary) -> Path:
            return files.locate_scan(SLUG, KEY, "jpg")

        def test_should_name_the_scan_after_the_page_key_in_the_scans_folder_of_the_document(
            self, scan_path: Path, files: FilesystemLibrary
        ) -> None:
            assert scan_path.relative_to(files.root).as_posix() == f"{SLUG}/scans/{KEY}.jpg"

        def test_should_create_no_file_or_folder_since_locating_a_scan_touches_no_disk(
            self, scan_path: Path, files: FilesystemLibrary
        ) -> None:
            assert list(files.document_dir(SLUG).iterdir()) == []

    class TestThePublishScanMethod:
        @pytest.fixture
        def stored_scan(self, files: FilesystemLibrary) -> Path:
            return store_scan(files)

        class TestWhenItsNameIsFree:
            @pytest.fixture
            def published_scan(self, files: FilesystemLibrary, stored_scan: Path) -> PublishedScan:
                files.publish_scan(SLUG, KEY, "jpg", stored_scan)
                return capture_published_scan(files, stored_scan)

            def test_should_give_the_file_that_the_store_keeps_a_second_name_in_the_scans_folder_of_the_document(
                self, published_scan: PublishedScan
            ) -> None:
                assert published_scan.published_file == published_scan.stored_file

            def test_should_move_nothing_to_the_trash(self, published_scan: PublishedScan) -> None:
                assert published_scan.trash_folders == []

            class TestWhenItIsPublishedAgain:
                @pytest.fixture
                def published_again(
                    self, files: FilesystemLibrary, stored_scan: Path, published_scan: PublishedScan
                ) -> PublishedScan:
                    files.publish_scan(SLUG, KEY, "jpg", stored_scan)
                    return capture_published_scan(files, stored_scan)

                def test_should_leave_its_name_on_the_stored_file(self, published_again: PublishedScan) -> None:
                    assert published_again.published_file == published_again.stored_file

                def test_should_move_nothing_to_the_trash_since_its_name_already_is_the_stored_file(
                    self, published_again: PublishedScan
                ) -> None:
                    assert published_again.trash_folders == []

                def test_should_leave_no_other_name_in_the_scans_folder(self, published_again: PublishedScan) -> None:
                    assert published_again.scan_names == [f"{KEY}.jpg"]

        class TestWhenTheFilesystemCannotSyncADirectory:
            @pytest.fixture
            def published_scan(
                self, files: FilesystemLibrary, stored_scan: Path, monkeypatch: pytest.MonkeyPatch
            ) -> PublishedScan:
                fail_directory_syncs(monkeypatch, errno.EINVAL)
                files.publish_scan(SLUG, KEY, "jpg", stored_scan)
                return capture_published_scan(files, stored_scan)

            def test_should_publish_the_scan_all_the_same_since_every_upload_would_fail_there_otherwise(
                self, published_scan: PublishedScan
            ) -> None:
                assert published_scan.published_file == published_scan.stored_file

        class TestWhenAnotherFileIsAtItsName:
            @pytest.fixture(
                params=[
                    put_a_scan_of_other_content,
                    put_a_copy_of_the_stored_scan,
                    put_a_symbolic_link_to_the_stored_scan,
                ],
                ids=["of other content", "a copy of the stored scan", "a symbolic link to the stored scan"],
            )
            def published_scan(
                self, request: pytest.FixtureRequest, files: FilesystemLibrary, stored_scan: Path
            ) -> ScanPublishedOverAFile:
                put_a_file_at_the_name: Callable[[Path, Path], None] = request.param
                scan_name = files.root / SLUG / "scans" / f"{KEY}.jpg"
                scan_name.parent.mkdir()
                put_a_file_at_the_name(scan_name, stored_scan)
                found_file = identify_file(scan_name)
                files.publish_scan(SLUG, KEY, "jpg", stored_scan)
                trash_folders = sorted(files.trash.iterdir())
                return ScanPublishedOverAFile(
                    stored_file=identify_file(stored_scan),
                    published_file=identify_file(scan_name),
                    found_file=found_file,
                    trash_folder_names=[folder.name for folder in trash_folders],
                    trashed_files=[identify_file(path) for path in files.trash.glob(f"*/scans/{KEY}.jpg")],
                )

            def test_should_give_its_name_to_the_stored_file(self, published_scan: ScanPublishedOverAFile) -> None:
                assert published_scan.published_file == published_scan.stored_file

            def test_should_move_the_file_it_found_to_the_trash_since_it_may_be_all_that_someone_has_of_it(
                self, published_scan: ScanPublishedOverAFile
            ) -> None:
                assert published_scan.trashed_files == [published_scan.found_file]

            def test_should_name_the_trash_folder_as_the_one_of_a_deleted_page(
                self, published_scan: ScanPublishedOverAFile
            ) -> None:
                names = published_scan.trash_folder_names
                assert [(name.startswith(f"{SLUG}-"), name.endswith(f"-page-{KEY}")) for name in names] == [
                    (True, True)
                ]

    class TestTheRepublishScanMethod:
        @pytest.fixture
        def stored_scan(self, files: FilesystemLibrary) -> Path:
            return store_scan_in_the_folder_of_the_page(files)

        class TestWhenItsNameIsMissing:
            @pytest.fixture
            def republished_scan(self, files: FilesystemLibrary, stored_scan: Path) -> RepublishedScan:
                return republish_the_scan(files, stored_scan)

            def test_should_give_the_name_back_to_the_file_that_the_store_keeps(
                self, republished_scan: RepublishedScan
            ) -> None:
                assert republished_scan.published_file == republished_scan.stored_file

            def test_should_report_the_name_as_changed(self, republished_scan: RepublishedScan) -> None:
                assert republished_scan.republication == Republication((SCAN_PATH,), ())

        class TestWhenItsNameIsMissingInAFolderOfScansThatIsASymbolicLink:
            @pytest.fixture
            def republished_scan(self, files: FilesystemLibrary, stored_scan: Path) -> RepublishedScan:
                replace_with_a_link_to_a_folder_elsewhere(files, "scans")
                return republish_the_scan(files, stored_scan)

            def test_should_make_no_name_where_the_link_leads_which_may_be_where_no_link_to_the_store_can_be_made(
                self, republished_scan: RepublishedScan
            ) -> None:
                assert republished_scan.scan_names == []

            def test_should_report_nothing_since_no_file_stands_at_the_name(
                self, republished_scan: RepublishedScan
            ) -> None:
                assert republished_scan.republication == Republication((), ())

        class TestWhenItsFolderOfScansIsASymbolicLinkThatLeadsToNoFolder:
            @pytest.fixture(
                params=[put_the_link for _, put_the_link in LINKS_THAT_LEAD_TO_NO_FOLDER],
                ids=[name for name, _ in LINKS_THAT_LEAD_TO_NO_FOLDER],
            )
            def republication(
                self, request: pytest.FixtureRequest, files: FilesystemLibrary, stored_scan: Path
            ) -> Republication:
                put_the_link: Callable[[FilesystemLibrary], None] = request.param
                put_the_link(files)
                return files.republish_scan(SLUG, KEY, "jpg", stored_scan, stored_page=locate_stored_page(files))

            def test_should_report_nothing_instead_of_failing_so_that_the_rest_of_the_document_is_reconciled(
                self, republication: Republication
            ) -> None:
                assert republication == Republication((), ())

        class TestWhenItsNameIsTheStoredFileInAFolderOfScansThatIsASymbolicLink:
            @pytest.fixture
            def republished_scan(self, files: FilesystemLibrary, stored_scan: Path) -> RepublishedScan:
                folder_elsewhere = replace_with_a_link_to_a_folder_elsewhere(files, "scans")
                os.link(stored_scan, folder_elsewhere / f"{KEY}.jpg")
                return republish_the_scan(files, stored_scan)

            def test_should_report_the_name_as_left_alone_as_every_name_that_stands_under_a_link(
                self, republished_scan: RepublishedScan
            ) -> None:
                assert republished_scan.republication == Republication((), (SCAN_PATH,))

        class TestWhenItsNameIsTheStoredFile:
            @pytest.fixture
            def republished_scan(self, files: FilesystemLibrary, stored_scan: Path) -> RepublishedScan:
                files.publish_scan(SLUG, KEY, "jpg", stored_scan)
                return republish_the_scan(files, stored_scan)

            def test_should_change_nothing(self, republished_scan: RepublishedScan) -> None:
                assert (republished_scan.republication, republished_scan.published_file) == (
                    Republication((), ()),
                    republished_scan.stored_file,
                )

            def test_should_leave_no_other_name_in_the_scans_folder(self, republished_scan: RepublishedScan) -> None:
                assert republished_scan.scan_names == [f"{KEY}.jpg"]

        class TestWhenItsNameIsAnotherFileThatTheStoreKeepsForThePage:
            @pytest.fixture
            def republished_scan(self, files: FilesystemLibrary, stored_scan: Path) -> RepublishedScan:
                stored_reading = store_reading(files, "reading", READING)
                scan_name = files.root / SLUG / SCAN_PATH
                scan_name.parent.mkdir()
                os.link(stored_reading / FIRST_ILLUSTRATION_PATH, scan_name)
                return republish_the_scan(files, stored_scan)

            def test_should_give_the_name_to_the_stored_scan_since_the_store_keeps_the_other_file(
                self, republished_scan: RepublishedScan
            ) -> None:
                assert (republished_scan.published_file, republished_scan.scan_names) == (
                    republished_scan.stored_file,
                    [f"{KEY}.jpg"],
                )

            def test_should_move_nothing_to_the_trash(self, republished_scan: RepublishedScan) -> None:
                assert republished_scan.trash_folders == []

        class TestWhenItsNameIsACopyOfTheStoredScanAsARestoreWithoutHardLinksLeavesIt:
            @pytest.fixture
            def republished_scan(self, files: FilesystemLibrary, stored_scan: Path) -> RepublishedScan:
                scan_name = files.root / SLUG / SCAN_PATH
                scan_name.parent.mkdir()
                put_a_copy_of_the_stored_scan(scan_name, stored_scan)
                return republish_the_scan(files, stored_scan)

            def test_should_give_the_name_to_the_stored_file_since_nothing_is_lost_with_a_copy_of_its_content(
                self, republished_scan: RepublishedScan
            ) -> None:
                assert republished_scan.published_file == republished_scan.stored_file

            def test_should_leave_no_other_name_in_the_scans_folder(self, republished_scan: RepublishedScan) -> None:
                assert republished_scan.scan_names == [f"{KEY}.jpg"]

            def test_should_move_nothing_to_the_trash(self, republished_scan: RepublishedScan) -> None:
                assert republished_scan.trash_folders == []

            def test_should_report_the_name_as_changed(self, republished_scan: RepublishedScan) -> None:
                assert republished_scan.republication == Republication((SCAN_PATH,), ())

        class TestWhenACopyOfTheStoredScanAtItsNameChangesWhileItIsHashed:
            @pytest.fixture(
                params=[write_other_content_in_place, replace_with_a_file_of_other_content],
                ids=["written in place", "replaced by another file"],
            )
            def republished_scan(
                self,
                request: pytest.FixtureRequest,
                monkeypatch: pytest.MonkeyPatch,
                files: FilesystemLibrary,
                stored_scan: Path,
            ) -> ScanRepublishedOverAFile:
                change_the_copy: Callable[[Path], None] = request.param
                scan_name = files.root / SLUG / SCAN_PATH
                scan_name.parent.mkdir()
                put_a_copy_of_the_stored_scan(scan_name, stored_scan)
                monkeypatch.setattr(
                    hashlib, "file_digest", change_the_copy_once_hashed(scan_name, scan_name, change_the_copy)
                )
                republished_scan = republish_the_scan(files, stored_scan)
                return ScanRepublishedOverAFile(
                    republished_scan,
                    found_names={SCAN_PATH: SCAN_WRITTEN_MEANWHILE},
                    left_names={SCAN_PATH: scan_name.read_bytes()},
                )

            def test_should_leave_at_the_name_what_was_written_there_meanwhile_which_the_store_does_not_keep(
                self, republished_scan: ScanRepublishedOverAFile
            ) -> None:
                assert republished_scan.left_names == republished_scan.found_names

            def test_should_report_the_name_as_left_alone(self, republished_scan: ScanRepublishedOverAFile) -> None:
                assert republished_scan.republished_scan.republication == Republication((), (SCAN_PATH,))

        class TestWhenACopyOfTheStoredScanAtItsNameChangesWhileTheStoredScanIsHashed:
            @pytest.fixture(
                params=[write_other_content_in_place, replace_with_a_file_of_other_content],
                ids=["written in place", "replaced by another file"],
            )
            def republished_scan(
                self,
                request: pytest.FixtureRequest,
                monkeypatch: pytest.MonkeyPatch,
                files: FilesystemLibrary,
                stored_scan: Path,
            ) -> ScanRepublishedOverAFile:
                change_the_copy: Callable[[Path], None] = request.param
                scan_name = files.root / SLUG / SCAN_PATH
                scan_name.parent.mkdir()
                put_a_copy_of_the_stored_scan(scan_name, stored_scan)
                monkeypatch.setattr(
                    hashlib, "file_digest", change_the_copy_once_hashed(stored_scan, scan_name, change_the_copy)
                )
                republished_scan = republish_the_scan(files, stored_scan)
                return ScanRepublishedOverAFile(
                    republished_scan,
                    found_names={SCAN_PATH: SCAN_WRITTEN_MEANWHILE},
                    left_names={SCAN_PATH: scan_name.read_bytes()},
                )

            def test_should_leave_at_the_name_what_was_written_there_meanwhile_which_the_store_does_not_keep(
                self, republished_scan: ScanRepublishedOverAFile
            ) -> None:
                assert republished_scan.left_names == republished_scan.found_names

            def test_should_report_the_name_as_left_alone(self, republished_scan: ScanRepublishedOverAFile) -> None:
                assert republished_scan.republished_scan.republication == Republication((), (SCAN_PATH,))

        class TestWhenAFileOfSomeoneElseIsAtItsName:
            @pytest.fixture(
                params=[
                    put_a_scan_of_other_content,
                    put_a_scan_of_other_content_and_the_same_size,
                    put_a_copy_of_the_stored_scan_in_a_folder_that_is_a_symbolic_link,
                    put_a_symbolic_link_to_the_stored_scan,
                ],
                ids=[
                    "of other content",
                    "of other content and the size of the stored scan",
                    "a copy of the stored scan in a folder of scans that is a symbolic link",
                    "a symbolic link to the stored scan",
                ],
            )
            def republished_scan(
                self, request: pytest.FixtureRequest, files: FilesystemLibrary, stored_scan: Path
            ) -> ScanRepublishedOverAFile:
                put_a_file_at_the_name: Callable[[Path, Path], None] = request.param
                scan_name = files.root / SLUG / SCAN_PATH
                scan_name.parent.mkdir()
                put_a_file_at_the_name(scan_name, stored_scan)
                found_names = read_names_under(files.document_dir(SLUG))
                republished_scan = republish_the_scan(files, stored_scan)
                return ScanRepublishedOverAFile(
                    republished_scan, found_names, left_names=read_names_under(files.document_dir(SLUG))
                )

            def test_should_leave_the_file_at_its_name_as_it_was_since_the_start_sends_nothing_to_the_trash(
                self, republished_scan: ScanRepublishedOverAFile
            ) -> None:
                assert (list(republished_scan.found_names), republished_scan.left_names) == (
                    [SCAN_PATH],
                    republished_scan.found_names,
                )

            def test_should_move_nothing_to_the_trash(self, republished_scan: ScanRepublishedOverAFile) -> None:
                assert republished_scan.republished_scan.trash_folders == []

            def test_should_report_the_name_as_left_alone(self, republished_scan: ScanRepublishedOverAFile) -> None:
                assert republished_scan.republished_scan.republication == Republication((), (SCAN_PATH,))

    class TestTheReadPageMarkdownMethod:
        class TestWhenThePageHasNoOcrOutputYet:
            @pytest.fixture
            def page_markdown(self, files: FilesystemLibrary) -> str:
                return files.read_page_markdown(SLUG, KEY)

            def test_should_return_an_empty_markdown(self, page_markdown: str) -> None:
                assert page_markdown == ""

        class TestWhenThePageHasItsOcrOutput:
            @pytest.fixture
            def page_markdown(self, files: FilesystemLibrary) -> str:
                publish_a_reading(files, "reading", READING_WITHOUT_ILLUSTRATION)
                return files.read_page_markdown(SLUG, KEY)

            def test_should_return_its_markdown(self, page_markdown: str) -> None:
                assert page_markdown == PAGE_MARKDOWN

    class TestThePublishReadingMethod:
        class TestWhenThePageHasNoOcrOutputYet:
            @pytest.fixture
            def published_reading(self, files: FilesystemLibrary) -> PublishedReading:
                stored_reading = publish_a_reading(files, "reading", READING)
                return capture_published_reading(files, stored_reading)

            def test_should_give_each_file_that_the_store_keeps_a_second_name_under_its_path_in_the_document(
                self, published_reading: PublishedReading
            ) -> None:
                assert published_reading.published_files == published_reading.stored_files

            def test_should_publish_every_file_of_the_reading(self, published_reading: PublishedReading) -> None:
                assert sorted(published_reading.published_files) == sorted(READING)

            def test_should_move_nothing_to_the_trash(self, published_reading: PublishedReading) -> None:
                assert published_reading.trash_folders == []

        class TestWhenTheNamesOfThePageAreFilesThatTheStoreKeepsForIt:
            @pytest.fixture(params=[False, True], ids=["on a page that has no reading", "on a page that has a reading"])
            def published_reading(
                self, request: pytest.FixtureRequest, files: FilesystemLibrary
            ) -> ReadingPublishedOverAnother:
                earlier_reading = publish_a_reading(files, "earlier", EARLIER_READING)
                stored_reading = publish_a_reading(files, "later", LATER_READING, page_has_reading=request.param)
                return ReadingPublishedOverAnother(
                    stored_files=identify_files_under(stored_reading),
                    published_files=identify_files_under(files.document_dir(SLUG)),
                    earlier_reading_contents=read_files_under(earlier_reading),
                    trash_folders=sorted(files.trash.iterdir()),
                )

            def test_should_leave_the_names_of_the_page_on_the_files_of_the_new_reading_only(
                self, published_reading: ReadingPublishedOverAnother
            ) -> None:
                assert published_reading.published_files == published_reading.stored_files

            def test_should_move_nothing_to_the_trash_since_the_store_keeps_the_earlier_reading(
                self, published_reading: ReadingPublishedOverAnother
            ) -> None:
                assert published_reading.trash_folders == []

            def test_should_leave_every_file_of_the_earlier_reading_in_the_store_as_it_was(
                self, published_reading: ReadingPublishedOverAnother
            ) -> None:
                assert published_reading.earlier_reading_contents == EARLIER_READING

        class TestWhenTheReadingIsPublishedAgain:
            @pytest.fixture
            def published_reading(self, files: FilesystemLibrary) -> PublishedReading:
                publish_a_reading(files, "reading", READING)
                stored_reading = publish_a_reading(files, "reading", READING, page_has_reading=True)
                return capture_published_reading(files, stored_reading)

            def test_should_leave_each_name_on_its_file_and_no_temporary_name_beside_it(
                self, published_reading: PublishedReading
            ) -> None:
                assert published_reading.published_files == published_reading.stored_files

            def test_should_move_nothing_to_the_trash(self, published_reading: PublishedReading) -> None:
                assert published_reading.trash_folders == []

        class TestWhenAFileThatTheStoreDoesNotKeepForThePageIsAtOneOfItsNames:
            files_of_someone_else = (
                ("of other content, at a path of the reading", put_notes_at_the_raw_result),
                ("a copy of the reading's own file, at its path", put_a_copy_of_the_stored_markdown),
                ("a symbolic link to the reading's own file, at its path", put_a_symbolic_link_to_the_stored_markdown),
                ("a file that the store keeps for another page", put_a_file_of_another_stored_page),
                ("a folder, at a path of the reading", put_a_folder_at_the_raw_result),
                ("at an illustration of the page that the reading lacks", put_notes_at_another_illustration),
                ("the whole output of a reading that the store does not keep", put_an_output_that_the_store_lacks),
            )

            @pytest.fixture(params=[False, True], ids=["on a page that has no reading", "on a page that has a reading"])
            def page_has_reading(self, request: pytest.FixtureRequest) -> bool:
                page_has_reading: bool = request.param
                return page_has_reading

            @pytest.fixture(
                params=[put_the_files for _, put_the_files in files_of_someone_else],
                ids=[name for name, _ in files_of_someone_else],
            )
            def published_reading(
                self, request: pytest.FixtureRequest, files: FilesystemLibrary, page_has_reading: bool
            ) -> ReadingPublishedOverFiles:
                put_the_files: Callable[[FilesystemLibrary, Path], None] = request.param
                stored_reading = store_reading(files, "reading", READING)
                put_the_files(files, stored_reading)
                found_files = identify_files_under(files.document_dir(SLUG))
                files.publish_reading(
                    SLUG,
                    KEY,
                    stored_reading,
                    list(READING),
                    stored_page=locate_stored_page(files),
                    page_has_reading=page_has_reading,
                )
                trash_folders = sorted(files.trash.iterdir())
                return ReadingPublishedOverFiles(
                    stored_files=identify_files_under(stored_reading),
                    published_files=identify_files_under(files.document_dir(SLUG)),
                    found_files=found_files,
                    trash_folder_names=[folder.name for folder in trash_folders],
                    trashed_files=[identify_files_under(folder) for folder in trash_folders],
                )

            def test_should_move_it_to_one_trash_folder_since_it_may_be_all_that_someone_has_of_it(
                self, published_reading: ReadingPublishedOverFiles
            ) -> None:
                assert (len(published_reading.found_files) > 0, published_reading.trashed_files) == (
                    True,
                    [published_reading.found_files],
                )

            def test_should_name_the_trash_folder_after_the_document_and_the_page(
                self, published_reading: ReadingPublishedOverFiles
            ) -> None:
                names = published_reading.trash_folder_names
                assert [(name.startswith(f"{SLUG}-"), name.endswith(f"-ocr-{KEY}")) for name in names] == [(True, True)]

            def test_should_leave_the_names_of_the_page_on_the_files_of_the_reading_only(
                self, published_reading: ReadingPublishedOverFiles
            ) -> None:
                assert published_reading.published_files == published_reading.stored_files

        class TestWhenAnImageWhoseNameOnlyStartsAsAnIllustrationOfThePageStands:
            @pytest.fixture(
                params=[put_the_image for _, put_the_image in IMAGES_OF_ANOTHER_NAME],
                ids=[name for name, _ in IMAGES_OF_ANOTHER_NAME],
            )
            def published_reading(
                self, request: pytest.FixtureRequest, files: FilesystemLibrary
            ) -> ReadingPublishedBesideAnImage:
                put_the_image: Callable[[FilesystemLibrary], None] = request.param
                publish_a_reading(files, "earlier", EARLIER_READING)
                put_the_image(files)
                found_images = identify_files_under(files.document_dir(SLUG) / "images")
                publish_a_reading(files, "later", READING_WITHOUT_ILLUSTRATION, page_has_reading=True)
                return ReadingPublishedBesideAnImage(
                    found_images=found_images,
                    left_images=identify_files_under(files.document_dir(SLUG) / "images"),
                    trash_folders=sorted(files.trash.iterdir()),
                )

            def test_should_leave_it_at_its_name_since_it_is_not_a_file_of_the_page(
                self, published_reading: ReadingPublishedBesideAnImage
            ) -> None:
                other_images = {
                    name: image
                    for name, image in published_reading.found_images.items()
                    if f"images/{name}" not in EARLIER_READING
                }
                assert (len(other_images), published_reading.left_images) == (1, other_images)

            def test_should_move_nothing_to_the_trash(self, published_reading: ReadingPublishedBesideAnImage) -> None:
                assert published_reading.trash_folders == []

        class TestWhenItFailsOnAPageThatHasNoReadingAndWhoseEarlierMarkdownStands:
            earlier_outputs = (
                ("of an earlier attempt, which the store keeps", EarlierOutput(publish_the_earlier_reading, [])),
                (
                    "of someone else",
                    EarlierOutput(put_an_output_that_the_store_lacks, [EARLIER_READING[MARKDOWN_PATH]]),
                ),
            )
            failures = (
                ("at its first link", refuse_every_link),
                (
                    "at the removal of an illustration that the reading lacks",
                    refuse_the_removal_of_the_second_illustration,
                ),
            )

            @pytest.fixture(params=[failure for _, failure in failures], ids=[name for name, _ in failures])
            def break_the_publication(self, request: pytest.FixtureRequest) -> Callable[[pytest.MonkeyPatch], None]:
                break_the_publication: Callable[[pytest.MonkeyPatch], None] = request.param
                return break_the_publication

            @pytest.fixture(params=[output for _, output in earlier_outputs], ids=[name for name, _ in earlier_outputs])
            def earlier_output(self, request: pytest.FixtureRequest) -> EarlierOutput:
                earlier_output: EarlierOutput = request.param
                return earlier_output

            @pytest.fixture
            def publish_the_reading(
                self,
                files: FilesystemLibrary,
                earlier_output: EarlierOutput,
                break_the_publication: Callable[[pytest.MonkeyPatch], None],
                monkeypatch: pytest.MonkeyPatch,
            ) -> Callable[[], None]:
                stored_reading = store_reading(files, "later", LATER_READING)
                earlier_output.put_the_output(files, stored_reading)
                break_the_publication(monkeypatch)
                return functools.partial(
                    files.publish_reading,
                    SLUG,
                    KEY,
                    stored_reading,
                    list(LATER_READING),
                    stored_page=locate_stored_page(files),
                    page_has_reading=False,
                )

            def test_should_fail_with_the_error_of_the_disk(self, publish_the_reading: Callable[[], None]) -> None:
                with pytest.raises(OSError, match="No space left on device"):
                    publish_the_reading()

            class TestWhenItHasFailed:
                @pytest.fixture
                def left_markdown(
                    self, publish_the_reading: Callable[[], None], files: FilesystemLibrary
                ) -> MarkdownLeftByAFailure:
                    with contextlib.suppress(OSError):
                        publish_the_reading()
                    return MarkdownLeftByAFailure(
                        is_at_its_name=os.path.lexists(files.document_dir(SLUG) / MARKDOWN_PATH),
                        trashed_markdowns=[path.read_bytes() for path in files.trash.glob(f"*/{MARKDOWN_PATH}")],
                    )

                def test_should_leave_no_markdown_at_its_name_so_that_none_stands_above_files_of_another_reading(
                    self, left_markdown: MarkdownLeftByAFailure
                ) -> None:
                    assert left_markdown.is_at_its_name is False

                def test_should_have_moved_the_markdown_to_the_trash_unless_the_store_keeps_it(
                    self, left_markdown: MarkdownLeftByAFailure, earlier_output: EarlierOutput
                ) -> None:
                    assert left_markdown.trashed_markdowns == earlier_output.trashed_markdowns

        class TestWhenItFailsOnTheMarkdownOfAPageThatHasAReading:
            @pytest.fixture
            def failed_publication(
                self, files: FilesystemLibrary, monkeypatch: pytest.MonkeyPatch
            ) -> FailedPublicationOverAReading:
                earlier_reading = publish_a_reading(files, "earlier", EARLIER_READING)
                monkeypatch.setattr(os, "link", refuse_the_links_into_a_pages_folder(os.link))
                with contextlib.suppress(OSError):
                    publish_a_reading(files, "later", LATER_READING, page_has_reading=True)
                markdown_name = files.document_dir(SLUG) / MARKDOWN_PATH
                return FailedPublicationOverAReading(
                    earlier_markdown=identify_file(earlier_reading / MARKDOWN_PATH),
                    published_markdowns=[identify_file(path) for path in markdown_name.parent.iterdir()],
                    trash_folders=sorted(files.trash.iterdir()),
                )

            def test_should_leave_the_markdown_of_its_reading_at_its_name_so_that_the_page_always_shows_a_text(
                self, failed_publication: FailedPublicationOverAReading
            ) -> None:
                assert failed_publication.published_markdowns == [failed_publication.earlier_markdown]

            def test_should_move_nothing_to_the_trash(self, failed_publication: FailedPublicationOverAReading) -> None:
                assert failed_publication.trash_folders == []

        class TestWhenAPathIsNotThatOfAFileOfThePage:
            refused_paths = (
                ("a path out of the document", f"../{MARKDOWN_PATH}"),
                ("an absolute path", "/etc/passwd"),
                ("the markdown of another page", "pages/20261012-201530_ffffffff.md"),
                ("the markdown of the document", "document.md"),
                ("a scan", f"scans/{KEY}.jpg"),
                ("an illustration without a number", f"images/{KEY}_.jpg"),
                ("an illustration in a nested folder", f"images/a/{KEY}_1.jpg"),
                ("a path that ends a line", f"{MARKDOWN_PATH}\n"),
                ("an empty path", ""),
            )

            @pytest.fixture(params=[path for _, path in refused_paths], ids=[name for name, _ in refused_paths])
            def publish_the_reading(
                self, request: pytest.FixtureRequest, files: FilesystemLibrary
            ) -> Callable[[], None]:
                files.write_document(SLUG, BOOK_MARKDOWN, BOOK_METADATA)
                stored_reading = store_reading(files, "reading", READING)
                (files.root / SLUG / "scans").mkdir()
                (files.root / SLUG / "scans" / f"{KEY}.jpg").write_bytes(SCAN)
                return functools.partial(
                    files.publish_reading,
                    SLUG,
                    KEY,
                    stored_reading,
                    [*READING, request.param],
                    stored_page=locate_stored_page(files),
                    page_has_reading=False,
                )

            def test_should_refuse_it(self, publish_the_reading: Callable[[], None]) -> None:
                with pytest.raises(ReadingPathRefused, match="not a file of a reading of the page"):
                    publish_the_reading()

            class TestWhenTheRefusalIsOver:
                @pytest.fixture
                def document_files(
                    self, publish_the_reading: Callable[[], None], files: FilesystemLibrary
                ) -> dict[str, bytes]:
                    with contextlib.suppress(ReadingPathRefused):
                        publish_the_reading()
                    return read_files_under(files.document_dir(SLUG))

                def test_should_have_published_nothing_and_touched_no_file_of_the_document(
                    self, document_files: dict[str, bytes]
                ) -> None:
                    assert sorted(document_files) == ["document.json", "document.md", f"scans/{KEY}.jpg"]

        class TestWhenTheDiskFailsOnThePageMarkdown:
            @pytest.fixture
            def publish_the_reading(
                self, files: FilesystemLibrary, monkeypatch: pytest.MonkeyPatch
            ) -> Callable[[], None]:
                stored_reading = store_reading(files, "reading", READING)
                monkeypatch.setattr(os, "link", refuse_the_links_into_a_pages_folder(os.link))
                return functools.partial(
                    files.publish_reading,
                    SLUG,
                    KEY,
                    stored_reading,
                    list(READING),
                    stored_page=locate_stored_page(files),
                    page_has_reading=False,
                )

            def test_should_fail_with_the_error_of_the_disk(self, publish_the_reading: Callable[[], None]) -> None:
                with pytest.raises(OSError, match="No space left on device"):
                    publish_the_reading()

            class TestWhenItHasFailed:
                @pytest.fixture
                def left_files(self, publish_the_reading: Callable[[], None], files: FilesystemLibrary) -> list[str]:
                    with contextlib.suppress(OSError):
                        publish_the_reading()
                    return sorted(read_files_under(files.document_dir(SLUG)))

                def test_should_leave_the_ocr_output_without_its_markdown_since_the_markdown_marks_a_complete_page(
                    self, left_files: list[str]
                ) -> None:
                    assert left_files == [f"images/{KEY}_1.jpg", f"ocr/{KEY}.json"]

        class TestWhenTheFilesystemCannotSyncADirectory:
            @pytest.fixture
            def published_reading(self, files: FilesystemLibrary, monkeypatch: pytest.MonkeyPatch) -> PublishedReading:
                publish_a_reading(files, "earlier", EARLIER_READING)
                fail_directory_syncs(monkeypatch, errno.EINVAL)
                stored_reading = publish_a_reading(files, "later", LATER_READING)
                return capture_published_reading(files, stored_reading)

            def test_should_publish_the_reading_all_the_same_since_every_reading_would_fail_there_otherwise(
                self, published_reading: PublishedReading
            ) -> None:
                assert published_reading.published_files == published_reading.stored_files

    class TestTheRepublishReadingMethod:
        class TestWhenTheDocumentLostTheNamesOfThePage:
            @pytest.fixture
            def republished_reading(self, files: FilesystemLibrary) -> RepublishedReading:
                stored_reading = store_reading(files, "reading", READING)
                return republish_the_reading(files, stored_reading, READING)

            def test_should_give_each_file_that_the_store_keeps_its_name_back(
                self, republished_reading: RepublishedReading
            ) -> None:
                assert republished_reading.published_files == republished_reading.stored_files

            def test_should_report_each_name_as_changed_the_markdown_last_as_it_is_made_last(
                self, republished_reading: RepublishedReading
            ) -> None:
                assert republished_reading.republication == Republication(
                    (FIRST_ILLUSTRATION_PATH, RAW_RESULT_PATH, MARKDOWN_PATH), ()
                )

        class TestWhenTheNamesOfThePageAreCopiesOfTheStoredFilesAsARestoreWithoutHardLinksLeavesThem:
            @pytest.fixture
            def republished_reading(self, files: FilesystemLibrary) -> RepublishedReading:
                stored_reading = store_reading(files, "reading", READING)
                for path, content in READING.items():
                    put_file(files, path, content)
                return republish_the_reading(files, stored_reading, READING)

            def test_should_give_each_name_to_the_stored_file_and_leave_no_other_name(
                self, republished_reading: RepublishedReading
            ) -> None:
                assert republished_reading.published_files == republished_reading.stored_files

            def test_should_move_nothing_to_the_trash(self, republished_reading: RepublishedReading) -> None:
                assert republished_reading.trash_folders == []

            def test_should_report_each_name_as_changed(self, republished_reading: RepublishedReading) -> None:
                assert republished_reading.republication == Republication(
                    (FIRST_ILLUSTRATION_PATH, RAW_RESULT_PATH, MARKDOWN_PATH), ()
                )

        class TestWhenTheNamesOfThePageAreThoseOfTheReading:
            @pytest.fixture
            def republished_reading(self, files: FilesystemLibrary) -> RepublishedReading:
                stored_reading = publish_a_reading(files, "reading", READING)
                return republish_the_reading(files, stored_reading, READING)

            def test_should_change_nothing_and_leave_no_temporary_name(
                self, republished_reading: RepublishedReading
            ) -> None:
                assert (republished_reading.republication, republished_reading.published_files) == (
                    Republication((), ()),
                    republished_reading.stored_files,
                )

        class TestWhenTheNamesOfThePageAreLeftOnAnotherReadingThatTheStoreKeepsForIt:
            @pytest.fixture
            def republished_reading(self, files: FilesystemLibrary) -> ReadingRepublishedOverAnother:
                stored_reading = store_reading(files, "current", LATER_READING)
                other_reading = publish_a_reading(files, "other", EARLIER_READING)
                republished_reading = republish_the_reading(files, stored_reading, LATER_READING)
                return ReadingRepublishedOverAnother(republished_reading, read_files_under(other_reading))

            def test_should_leave_the_names_of_the_page_on_the_files_of_its_reading_only(
                self, republished_reading: ReadingRepublishedOverAnother
            ) -> None:
                republished = republished_reading.republished_reading
                assert republished.published_files == republished.stored_files

            def test_should_report_the_illustration_that_the_reading_lacks_among_the_names_it_changed(
                self, republished_reading: ReadingRepublishedOverAnother
            ) -> None:
                assert republished_reading.republished_reading.republication == Republication(
                    (FIRST_ILLUSTRATION_PATH, RAW_RESULT_PATH, SECOND_ILLUSTRATION_PATH, MARKDOWN_PATH), ()
                )

            def test_should_move_nothing_to_the_trash_since_the_store_keeps_the_other_reading(
                self, republished_reading: ReadingRepublishedOverAnother
            ) -> None:
                assert republished_reading.republished_reading.trash_folders == []

            def test_should_leave_every_file_of_the_other_reading_in_the_store_as_it_was(
                self, republished_reading: ReadingRepublishedOverAnother
            ) -> None:
                assert republished_reading.other_reading_contents == EARLIER_READING

        class TestWhenTheFolderOfTheIllustrationsIsASymbolicLinkAndHoldsOneOfAnotherReadingThatTheStoreKeeps:
            @pytest.fixture
            def republished_reading(self, files: FilesystemLibrary) -> ReadingRepublishedUnderALinkedFolder:
                stored_reading = store_reading(files, "current", LATER_READING)
                other_reading = store_reading(files, "other", EARLIER_READING)
                illustrations_elsewhere = replace_with_a_link_to_a_folder_elsewhere(files, "images")
                os.link(other_reading / SECOND_ILLUSTRATION_PATH, files.document_dir(SLUG) / SECOND_ILLUSTRATION_PATH)
                republished_reading = republish_the_reading(files, stored_reading, LATER_READING)
                return ReadingRepublishedUnderALinkedFolder(
                    republished_reading,
                    files_where_the_link_leads=identify_files_under(illustrations_elsewhere),
                    file_of_the_other_reading=identify_file(other_reading / SECOND_ILLUSTRATION_PATH),
                )

            def test_should_make_no_name_and_remove_none_where_the_link_leads_which_is_not_a_folder_of_the_library(
                self, republished_reading: ReadingRepublishedUnderALinkedFolder
            ) -> None:
                assert republished_reading.files_where_the_link_leads == {
                    Path(SECOND_ILLUSTRATION_PATH).name: republished_reading.file_of_the_other_reading
                }

            def test_should_report_the_name_that_stands_there_as_left_alone_and_the_other_names_as_changed(
                self, republished_reading: ReadingRepublishedUnderALinkedFolder
            ) -> None:
                assert republished_reading.republished_reading.republication == Republication(
                    (RAW_RESULT_PATH, MARKDOWN_PATH), (SECOND_ILLUSTRATION_PATH,)
                )

        class TestWhenAFileThatTheStoreDoesNotKeepForThePageIsAtOneOfItsNames:
            files_of_someone_else = (
                ("of other content, at a path of the reading", put_notes_at_the_raw_result),
                (
                    "of other content and the size of the reading's own file, at its path",
                    put_a_markdown_of_other_content_and_the_same_size,
                ),
                (
                    "a copy of the reading's own file, in a folder of pages that is a symbolic link",
                    put_a_copy_of_the_stored_markdown_in_a_folder_that_is_a_symbolic_link,
                ),
                ("a symbolic link to the reading's own file, at its path", put_a_symbolic_link_to_the_stored_markdown),
                ("a file that the store keeps for another page", put_a_file_of_another_stored_page),
                ("a folder, at a path of the reading", put_a_folder_at_the_raw_result),
                ("at an illustration of the page that the reading lacks", put_notes_at_another_illustration),
                (
                    "a symbolic link into the store, at an illustration of the page that the reading lacks",
                    put_a_symbolic_link_into_the_store_at_another_illustration,
                ),
                ("the whole output of a reading that the store does not keep", put_an_output_that_the_store_lacks),
            )

            @pytest.fixture(
                params=[put_the_files for _, put_the_files in files_of_someone_else],
                ids=[name for name, _ in files_of_someone_else],
            )
            def republished_reading(
                self, request: pytest.FixtureRequest, files: FilesystemLibrary
            ) -> ReadingRepublishedOverFiles:
                put_the_files: Callable[[FilesystemLibrary, Path], None] = request.param
                stored_reading = store_reading(files, "reading", READING)
                put_the_files(files, stored_reading)
                found_names = read_names_under(files.document_dir(SLUG))
                republished_reading = republish_the_reading(files, stored_reading, READING)
                return ReadingRepublishedOverFiles(
                    republished_reading, found_names, left_names=read_names_under(files.document_dir(SLUG))
                )

            def test_should_leave_it_at_its_name_as_it_was_since_it_may_be_all_that_someone_has_of_it(
                self, republished_reading: ReadingRepublishedOverFiles
            ) -> None:
                found_names = republished_reading.found_names
                still_there = {
                    path: name for path, name in republished_reading.left_names.items() if path in found_names
                }
                assert (len(found_names) > 0, still_there) == (True, found_names)

            def test_should_move_nothing_to_the_trash(self, republished_reading: ReadingRepublishedOverFiles) -> None:
                assert republished_reading.republished_reading.trash_folders == []

            def test_should_report_each_of_its_names_as_left_alone(
                self, republished_reading: ReadingRepublishedOverFiles
            ) -> None:
                paths_left_alone = republished_reading.republished_reading.republication.paths_left_alone
                assert sorted(paths_left_alone) == sorted(republished_reading.found_names)

            def test_should_give_every_other_name_of_the_reading_back_to_the_stored_file(
                self, republished_reading: ReadingRepublishedOverFiles
            ) -> None:
                republished = republished_reading.republished_reading
                other_stored_files = {
                    path: file
                    for path, file in republished.stored_files.items()
                    if path not in republished_reading.found_names
                }
                republished_files = {
                    path: file for path, file in republished.published_files.items() if path in other_stored_files
                }
                assert republished_files == other_stored_files

        class TestWhenAnImageWhoseNameOnlyStartsAsAnIllustrationOfThePageStands:
            @pytest.fixture(
                params=[put_the_image for _, put_the_image in IMAGES_OF_ANOTHER_NAME],
                ids=[name for name, _ in IMAGES_OF_ANOTHER_NAME],
            )
            def republished_reading(
                self, request: pytest.FixtureRequest, files: FilesystemLibrary
            ) -> ReadingRepublishedOverFiles:
                put_the_image: Callable[[FilesystemLibrary], None] = request.param
                stored_reading = publish_a_reading(files, "reading", READING_WITHOUT_ILLUSTRATION)
                put_the_image(files)
                found_names = read_names_under(files.document_dir(SLUG))
                republished_reading = republish_the_reading(files, stored_reading, READING_WITHOUT_ILLUSTRATION)
                return ReadingRepublishedOverFiles(
                    republished_reading, found_names, left_names=read_names_under(files.document_dir(SLUG))
                )

            def test_should_leave_it_at_its_name_since_it_is_not_a_file_of_the_page(
                self, republished_reading: ReadingRepublishedOverFiles
            ) -> None:
                found_images = [path for path in republished_reading.found_names if path.startswith("images/")]
                assert (len(found_images), republished_reading.left_names) == (1, republished_reading.found_names)

            def test_should_report_nothing_since_the_name_is_not_one_of_the_page(
                self, republished_reading: ReadingRepublishedOverFiles
            ) -> None:
                assert republished_reading.republished_reading.republication == Republication((), ())

        class TestWhenTheKeyOfThePageIsNoNameOfAFile:
            @pytest.fixture
            def republish_the_reading_of_a_page_keyed_as_the_folder_above(
                self, files: FilesystemLibrary
            ) -> Callable[[], Republication]:
                key_of_the_folder_above = ".."
                paths = [f"pages/{key_of_the_folder_above}.md"]
                stored_reading = store_reading(files, "reading", dict.fromkeys(paths, PAGE_MARKDOWN.encode()))
                return lambda: files.republish_reading(
                    SLUG, key_of_the_folder_above, stored_reading, paths, stored_page=locate_stored_page(files)
                )

            def test_should_refuse_it_so_that_no_path_built_from_the_key_leaves_its_folder(
                self, republish_the_reading_of_a_page_keyed_as_the_folder_above: Callable[[], Republication]
            ) -> None:
                with pytest.raises(ReadingPathRefused, match="not the key of a page"):
                    republish_the_reading_of_a_page_keyed_as_the_folder_above()

        class TestWhenAPathIsNotThatOfAFileOfThePage:
            @pytest.fixture
            def republish_the_reading_under_a_path_outside_the_document(
                self, files: FilesystemLibrary
            ) -> Callable[[], Republication]:
                stored_reading = store_reading(files, "reading", READING)
                return lambda: files.republish_reading(
                    SLUG, KEY, stored_reading, [*READING, "../outside.md"], stored_page=locate_stored_page(files)
                )

            def test_should_refuse_it(
                self, republish_the_reading_under_a_path_outside_the_document: Callable[[], Republication]
            ) -> None:
                with pytest.raises(ReadingPathRefused, match="not a file of a reading of the page"):
                    republish_the_reading_under_a_path_outside_the_document()

            class TestWhenTheRefusalIsOver:
                @pytest.fixture
                def published_names(
                    self,
                    files: FilesystemLibrary,
                    republish_the_reading_under_a_path_outside_the_document: Callable[[], Republication],
                ) -> list[str]:
                    with contextlib.suppress(ReadingPathRefused):
                        republish_the_reading_under_a_path_outside_the_document()
                    return sorted(read_names_under(files.document_dir(SLUG)))

                def test_should_have_made_no_name(self, published_names: list[str]) -> None:
                    assert published_names == []

    class TestThePutBackScanMethod:
        @pytest.fixture
        def stored_scan(self, files: FilesystemLibrary) -> Path:
            return store_scan_in_the_folder_of_the_page(files)

        class TestWhenItsNameIsMissing:
            @pytest.fixture
            def scan_put_back(self, files: FilesystemLibrary, stored_scan: Path) -> ScanPutBack:
                return put_the_scan_back(files, stored_scan)

            def test_should_give_the_name_back_to_the_file_that_the_store_keeps(
                self, scan_put_back: ScanPutBack
            ) -> None:
                assert (scan_put_back.published_file, scan_put_back.scan_names) == (
                    scan_put_back.stored_file,
                    [f"{KEY}.jpg"],
                )

            def test_should_return_the_name_as_changed(self, scan_put_back: ScanPutBack) -> None:
                assert scan_put_back.changed_paths == (SCAN_PATH,)

        class TestWhenItsNameIsMissingInAFolderOfScansThatIsASymbolicLink:
            @pytest.fixture
            def scan_put_back(self, files: FilesystemLibrary, stored_scan: Path) -> ScanPutBack:
                replace_with_a_link_to_a_folder_elsewhere(files, "scans")
                return put_the_scan_back(files, stored_scan)

            def test_should_make_no_name_where_the_link_leads_which_may_be_where_no_link_to_the_store_can_be_made(
                self, scan_put_back: ScanPutBack
            ) -> None:
                assert (scan_put_back.scan_names, scan_put_back.changed_paths) == ([], ())

        class TestWhenItsNameIsTheStoredFile:
            @pytest.fixture
            def scan_put_back(self, files: FilesystemLibrary, stored_scan: Path) -> ScanPutBack:
                files.publish_scan(SLUG, KEY, "jpg", stored_scan)
                return put_the_scan_back(files, stored_scan)

            def test_should_change_nothing_and_leave_no_temporary_name(self, scan_put_back: ScanPutBack) -> None:
                assert (scan_put_back.changed_paths, scan_put_back.published_file, scan_put_back.scan_names) == (
                    (),
                    scan_put_back.stored_file,
                    [f"{KEY}.jpg"],
                )

            def test_should_sync_no_folder_so_that_a_book_whose_names_all_stand_costs_no_write(
                self, scan_put_back: ScanPutBack
            ) -> None:
                assert scan_put_back.disk_use.synced_folders == []

        class TestWhenItsNameIsAnotherFileThatTheStoreKeepsForThePage:
            @pytest.fixture
            def scan_put_back(self, files: FilesystemLibrary, stored_scan: Path) -> ScanPutBack:
                stored_reading = store_reading(files, "reading", READING)
                scan_name = files.root / SLUG / SCAN_PATH
                scan_name.parent.mkdir()
                os.link(stored_reading / FIRST_ILLUSTRATION_PATH, scan_name)
                return put_the_scan_back(files, stored_scan)

            def test_should_give_the_name_to_the_stored_scan_since_the_store_keeps_the_other_file(
                self, scan_put_back: ScanPutBack
            ) -> None:
                assert (scan_put_back.published_file, scan_put_back.scan_names, scan_put_back.changed_paths) == (
                    scan_put_back.stored_file,
                    [f"{KEY}.jpg"],
                    (SCAN_PATH,),
                )

            def test_should_move_nothing_to_the_trash(self, scan_put_back: ScanPutBack) -> None:
                assert scan_put_back.trash_folders == []

        class TestWhenAnotherWriterGivesItsNameToTheStoredFileWhileItIsMade:
            @pytest.fixture
            def scan_put_back(self, files: FilesystemLibrary, stored_scan: Path) -> ScanPutBack:
                scan_name = files.root / SLUG / SCAN_PATH
                link = os.link

                def link_then_let_another_writer_take_the_name(
                    source: str | os.PathLike[str], name: str | os.PathLike[str], *, follow_symlinks: bool
                ) -> None:
                    link(source, name, follow_symlinks=follow_symlinks)
                    link(stored_scan, scan_name)

                with pytest.MonkeyPatch.context() as patch:
                    patch.setattr(os, "link", link_then_let_another_writer_take_the_name)
                    return put_the_scan_back(files, stored_scan)

            def test_should_leave_no_temporary_name_beside_it_though_a_rename_between_two_names_of_one_file_keeps_both(
                self, scan_put_back: ScanPutBack
            ) -> None:
                assert (scan_put_back.published_file, scan_put_back.scan_names) == (
                    scan_put_back.stored_file,
                    [f"{KEY}.jpg"],
                )

        class TestWhenAFileOfSomeoneElseIsAtItsName:
            @pytest.fixture(
                params=[
                    put_a_scan_of_other_content,
                    put_a_scan_of_other_content_and_the_same_size,
                    put_a_copy_of_the_stored_scan,
                    put_a_copy_of_the_stored_scan_in_a_folder_that_is_a_symbolic_link,
                    put_a_symbolic_link_to_the_stored_scan,
                ],
                ids=[
                    "of other content",
                    "of other content and the size of the stored scan",
                    "a copy of the stored scan, whose content only the start of the api compares",
                    "a copy of the stored scan in a folder of scans that is a symbolic link",
                    "a symbolic link to the stored scan",
                ],
            )
            def scan_put_back(
                self, request: pytest.FixtureRequest, files: FilesystemLibrary, stored_scan: Path
            ) -> ScanPutBackOverAFile:
                put_a_file_at_the_name: Callable[[Path, Path], None] = request.param
                scan_name = files.root / SLUG / SCAN_PATH
                scan_name.parent.mkdir()
                put_a_file_at_the_name(scan_name, stored_scan)
                found_names = read_names_under(files.document_dir(SLUG))
                scan_put_back = put_the_scan_back(files, stored_scan)
                return ScanPutBackOverAFile(
                    scan_put_back, found_names, left_names=read_names_under(files.document_dir(SLUG))
                )

            def test_should_leave_the_file_at_its_name_as_it_was(self, scan_put_back: ScanPutBackOverAFile) -> None:
                assert (list(scan_put_back.found_names), scan_put_back.left_names) == (
                    [SCAN_PATH],
                    scan_put_back.found_names,
                )

            def test_should_move_nothing_to_the_trash(self, scan_put_back: ScanPutBackOverAFile) -> None:
                assert scan_put_back.scan_put_back.trash_folders == []

            def test_should_return_no_changed_name(self, scan_put_back: ScanPutBackOverAFile) -> None:
                assert scan_put_back.scan_put_back.changed_paths == ()

    class TestThePutBackReadingMethod:
        class TestWhenTheDocumentLostTheNamesOfThePage:
            @pytest.fixture
            def reading_put_back(self, files: FilesystemLibrary) -> ReadingPutBack:
                stored_reading = store_reading(files, "reading", READING)
                return put_the_reading_back(files, stored_reading, READING)

            def test_should_give_each_file_that_the_store_keeps_its_name_back(
                self, reading_put_back: ReadingPutBack
            ) -> None:
                assert reading_put_back.published_files == reading_put_back.stored_files

            def test_should_return_each_name_as_changed_the_markdown_last_as_it_is_made_last(
                self, reading_put_back: ReadingPutBack
            ) -> None:
                assert reading_put_back.changed_paths == (FIRST_ILLUSTRATION_PATH, RAW_RESULT_PATH, MARKDOWN_PATH)

        class TestWhenOnlyAnIllustrationOfThePageIsMissing:
            @pytest.fixture
            def reading_put_back(self, files: FilesystemLibrary) -> ReadingPutBack:
                stored_reading = publish_a_reading(files, "reading", READING)
                (files.document_dir(SLUG) / FIRST_ILLUSTRATION_PATH).unlink()
                return put_the_reading_back(files, stored_reading, READING)

            def test_should_give_the_illustration_its_name_back_and_change_no_other(
                self, reading_put_back: ReadingPutBack
            ) -> None:
                assert (reading_put_back.published_files, reading_put_back.changed_paths) == (
                    reading_put_back.stored_files,
                    (FIRST_ILLUSTRATION_PATH,),
                )

        class TestWhenTheNamesOfThePageAreThoseOfTheReading:
            @pytest.fixture
            def reading_put_back(self, files: FilesystemLibrary) -> ReadingPutBack:
                stored_reading = publish_a_reading(files, "reading", READING)
                return put_the_reading_back(files, stored_reading, READING)

            def test_should_change_nothing_and_leave_no_temporary_name(self, reading_put_back: ReadingPutBack) -> None:
                assert (reading_put_back.changed_paths, reading_put_back.published_files) == (
                    (),
                    reading_put_back.stored_files,
                )

            def test_should_sync_no_folder_so_that_a_book_whose_names_all_stand_costs_no_write(
                self, reading_put_back: ReadingPutBack
            ) -> None:
                assert reading_put_back.disk_use.synced_folders == []

            def test_should_list_no_folder_of_the_document(self, reading_put_back: ReadingPutBack) -> None:
                assert reading_put_back.disk_use.listed_document_folders == []

        class TestWhenTheNamesOfThePageAreLeftOnAnotherReadingThatTheStoreKeepsForIt:
            @pytest.fixture
            def reading_put_back(self, files: FilesystemLibrary) -> ReadingPutBackOverAnother:
                stored_reading = store_reading(files, "current", LATER_READING)
                other_reading = publish_a_reading(files, "other", EARLIER_READING)
                reading_put_back = put_the_reading_back(files, stored_reading, LATER_READING)
                document_folder = files.document_dir(SLUG)
                return ReadingPutBackOverAnother(
                    reading_put_back,
                    files_of_the_other_reading=identify_files_under(other_reading),
                    folders_whose_names_changed=[
                        identify_file(document_folder / folder_name) for folder_name in ("images", "ocr", "pages")
                    ],
                )

            def test_should_give_each_name_of_the_reading_to_its_stored_file(
                self, reading_put_back: ReadingPutBackOverAnother
            ) -> None:
                put_back = reading_put_back.reading_put_back
                names_of_the_reading = {
                    path: file for path, file in put_back.published_files.items() if path in LATER_READING
                }
                assert names_of_the_reading == put_back.stored_files

            def test_should_return_each_name_of_the_reading_as_changed_the_markdown_last(
                self, reading_put_back: ReadingPutBackOverAnother
            ) -> None:
                assert reading_put_back.reading_put_back.changed_paths == (
                    FIRST_ILLUSTRATION_PATH,
                    RAW_RESULT_PATH,
                    MARKDOWN_PATH,
                )

            def test_should_leave_the_illustration_that_the_reading_lacks_since_only_the_start_removes_a_name(
                self, reading_put_back: ReadingPutBackOverAnother
            ) -> None:
                published_files = reading_put_back.reading_put_back.published_files
                assert (
                    published_files.get(SECOND_ILLUSTRATION_PATH)
                    == (reading_put_back.files_of_the_other_reading[SECOND_ILLUSTRATION_PATH])
                )

            def test_should_list_no_folder_of_the_document_which_a_book_would_pay_once_per_page(
                self, reading_put_back: ReadingPutBackOverAnother
            ) -> None:
                assert reading_put_back.reading_put_back.disk_use.listed_document_folders == []

            def test_should_sync_each_folder_whose_names_changed_that_of_the_markdown_last(
                self, reading_put_back: ReadingPutBackOverAnother
            ) -> None:
                assert (
                    reading_put_back.reading_put_back.disk_use.synced_folders
                    == reading_put_back.folders_whose_names_changed
                )

            def test_should_move_nothing_to_the_trash_since_the_store_keeps_the_other_reading(
                self, reading_put_back: ReadingPutBackOverAnother
            ) -> None:
                assert reading_put_back.reading_put_back.trash_folders == []

        class TestWhenTheFolderOfTheIllustrationsIsASymbolicLink:
            @pytest.fixture
            def reading_put_back(self, files: FilesystemLibrary) -> ReadingPutBackUnderALinkedFolder:
                stored_reading = store_reading(files, "reading", READING)
                illustrations_elsewhere = replace_with_a_link_to_a_folder_elsewhere(files, "images")
                reading_put_back = put_the_reading_back(files, stored_reading, READING)
                return ReadingPutBackUnderALinkedFolder(
                    reading_put_back, names_where_the_link_leads=os.listdir(illustrations_elsewhere)
                )

            def test_should_make_no_name_where_the_link_leads_which_is_not_a_folder_of_the_library(
                self, reading_put_back: ReadingPutBackUnderALinkedFolder
            ) -> None:
                assert reading_put_back.names_where_the_link_leads == []

            def test_should_give_the_other_names_back_all_the_same(
                self, reading_put_back: ReadingPutBackUnderALinkedFolder
            ) -> None:
                assert reading_put_back.reading_put_back.changed_paths == (RAW_RESULT_PATH, MARKDOWN_PATH)

        class TestWhenAFileThatTheStoreDoesNotKeepForThePageIsAtOneOfItsNames:
            files_of_someone_else = (
                ("of other content, at a path of the reading", put_notes_at_the_raw_result),
                (
                    "of other content and the size of the reading's own file, at its path",
                    put_a_markdown_of_other_content_and_the_same_size,
                ),
                (
                    "a copy of the reading's own file, whose content only the start of the api compares",
                    put_a_copy_of_the_stored_markdown,
                ),
                (
                    "a copy of the reading's own file, in a folder of pages that is a symbolic link",
                    put_a_copy_of_the_stored_markdown_in_a_folder_that_is_a_symbolic_link,
                ),
                ("a symbolic link to the reading's own file, at its path", put_a_symbolic_link_to_the_stored_markdown),
                ("a file that the store keeps for another page", put_a_file_of_another_stored_page),
                ("a folder, at a path of the reading", put_a_folder_at_the_raw_result),
                ("at an illustration of the page that the reading lacks", put_notes_at_another_illustration),
                (
                    "a symbolic link into the store, at an illustration of the page that the reading lacks",
                    put_a_symbolic_link_into_the_store_at_another_illustration,
                ),
                ("the whole output of a reading that the store does not keep", put_an_output_that_the_store_lacks),
                (
                    "a copy of each file of the reading, as a restore without hard links leaves them",
                    put_a_copy_of_each_stored_file,
                ),
            )

            @pytest.fixture(
                params=[put_the_files for _, put_the_files in files_of_someone_else],
                ids=[name for name, _ in files_of_someone_else],
            )
            def reading_put_back(
                self, request: pytest.FixtureRequest, files: FilesystemLibrary
            ) -> ReadingPutBackOverFiles:
                put_the_files: Callable[[FilesystemLibrary, Path], None] = request.param
                stored_reading = store_reading(files, "reading", READING)
                put_the_files(files, stored_reading)
                found_names = read_names_under(files.document_dir(SLUG))
                reading_put_back = put_the_reading_back(files, stored_reading, READING)
                return ReadingPutBackOverFiles(
                    reading_put_back, found_names, left_names=read_names_under(files.document_dir(SLUG))
                )

            def test_should_leave_it_at_its_name_as_it_was_since_it_may_be_all_that_someone_has_of_it(
                self, reading_put_back: ReadingPutBackOverFiles
            ) -> None:
                found_names = reading_put_back.found_names
                still_there = {path: name for path, name in reading_put_back.left_names.items() if path in found_names}
                assert (len(found_names) > 0, still_there) == (True, found_names)

            def test_should_move_nothing_to_the_trash(self, reading_put_back: ReadingPutBackOverFiles) -> None:
                assert reading_put_back.reading_put_back.trash_folders == []

            def test_should_return_none_of_its_names_as_changed(
                self, reading_put_back: ReadingPutBackOverFiles
            ) -> None:
                changed_paths = reading_put_back.reading_put_back.changed_paths
                assert sorted(set(changed_paths) & set(reading_put_back.found_names)) == []

            def test_should_give_every_other_name_of_the_reading_back_to_the_stored_file(
                self, reading_put_back: ReadingPutBackOverFiles
            ) -> None:
                put_back = reading_put_back.reading_put_back
                other_stored_files = {
                    path: file
                    for path, file in put_back.stored_files.items()
                    if path not in reading_put_back.found_names
                }
                files_put_back = {
                    path: file for path, file in put_back.published_files.items() if path in other_stored_files
                }
                assert (files_put_back, sorted(put_back.changed_paths)) == (
                    other_stored_files,
                    sorted(other_stored_files),
                )

        class TestWhenTheKeyOfThePageIsNoNameOfAFile:
            @pytest.fixture
            def put_back_the_reading_of_a_page_keyed_as_the_folder_above(
                self, files: FilesystemLibrary
            ) -> Callable[[], tuple[str, ...]]:
                key_of_the_folder_above = ".."
                paths = [f"pages/{key_of_the_folder_above}.md"]
                stored_reading = store_reading(files, "reading", dict.fromkeys(paths, PAGE_MARKDOWN.encode()))
                return lambda: files.put_back_reading(
                    SLUG, key_of_the_folder_above, stored_reading, paths, stored_page=locate_stored_page(files)
                )

            def test_should_refuse_it_so_that_no_path_built_from_the_key_leaves_its_folder(
                self, put_back_the_reading_of_a_page_keyed_as_the_folder_above: Callable[[], tuple[str, ...]]
            ) -> None:
                with pytest.raises(ReadingPathRefused, match="not the key of a page"):
                    put_back_the_reading_of_a_page_keyed_as_the_folder_above()

        class TestWhenAPathIsNotThatOfAFileOfThePage:
            @pytest.fixture
            def put_the_reading_back_under_a_path_outside_the_document(
                self, files: FilesystemLibrary
            ) -> Callable[[], tuple[str, ...]]:
                stored_reading = store_reading(files, "reading", READING)
                return lambda: files.put_back_reading(
                    SLUG, KEY, stored_reading, [*READING, "../outside.md"], stored_page=locate_stored_page(files)
                )

            def test_should_refuse_it(
                self, put_the_reading_back_under_a_path_outside_the_document: Callable[[], tuple[str, ...]]
            ) -> None:
                with pytest.raises(ReadingPathRefused, match="not a file of a reading of the page"):
                    put_the_reading_back_under_a_path_outside_the_document()

            class TestWhenTheRefusalIsOver:
                @pytest.fixture
                def published_names(
                    self,
                    files: FilesystemLibrary,
                    put_the_reading_back_under_a_path_outside_the_document: Callable[[], tuple[str, ...]],
                ) -> list[str]:
                    with contextlib.suppress(ReadingPathRefused):
                        put_the_reading_back_under_a_path_outside_the_document()
                    return sorted(read_names_under(files.document_dir(SLUG)))

                def test_should_have_made_no_name(self, published_names: list[str]) -> None:
                    assert published_names == []

    class TestTheTrashStoredPageMethod:
        class TestWhenTheStoreKeepsThePageAndItsTwoReadings:
            @pytest.fixture
            def trashed_page(self, files: FilesystemLibrary) -> Trashed:
                store_and_publish_a_page_read_twice(files)
                published_files = identify_files_under(files.document_dir(SLUG))
                stored_files = identify_files_under(files.root / ".store")
                page_trash = files.trash_stored_page(SLUG, KEY, locate_stored_page_of_the_document(files))
                return capture_trashed(files, page_trash, published_files, stored_files)

            def test_should_move_its_folder_of_the_store_whole_to_a_trash_folder_named_as_a_deleted_page_s(
                self, trashed_page: Trashed
            ) -> None:
                assert (
                    [folder.name for folder in trashed_page.trash_folders],
                    trashed_page.trashed_files,
                ) == (
                    [f"{SLUG}-20261012-201530-page-{KEY}"],
                    {f"store/{path}": file for path, file in trashed_page.stored_files.items()},
                )

            def test_should_leave_the_store_without_a_folder_for_the_page(self, trashed_page: Trashed) -> None:
                assert (len(trashed_page.stored_files), trashed_page.left_stored_files) == (
                    SCAN_AND_EVERY_READING_FILE_COUNT,
                    {},
                )

            def test_should_leave_every_name_of_the_document_s_folder_where_it_is(self, trashed_page: Trashed) -> None:
                assert (len(trashed_page.published_files), trashed_page.left_files) == (
                    SCAN_AND_CURRENT_READING_FILE_COUNT,
                    trashed_page.published_files,
                )

            def test_should_return_the_trash_folder(self, trashed_page: Trashed) -> None:
                assert [trashed_page.returned_trash_folder] == trashed_page.trash_folders

    class TestTheTrashPageMethod:
        class TestWhenTheStoreKeepsThePageAndItsTwoReadings:
            @pytest.fixture
            def trashed_page(self, files: FilesystemLibrary) -> Trashed:
                store_and_publish_a_page_read_twice(files)
                published_files = identify_files_under(files.document_dir(SLUG))
                stored_files = identify_files_under(files.root / ".store")
                page_trash = files.trash_page(SLUG, KEY, "jpg", locate_stored_page_of_the_document(files))
                return capture_trashed(files, page_trash, published_files, stored_files)

            def test_should_move_its_scan_and_the_names_of_its_current_reading_to_the_trash_under_their_paths(
                self, trashed_page: Trashed
            ) -> None:
                assert (len(trashed_page.published_files), select_trashed_names_of_the_document(trashed_page)) == (
                    SCAN_AND_CURRENT_READING_FILE_COUNT,
                    trashed_page.published_files,
                )

            def test_should_move_its_folder_of_the_store_there_with_every_reading_under_its_id_and_its_document_s(
                self, trashed_page: Trashed
            ) -> None:
                assert (
                    [path.startswith(f"{DOCUMENT_ID}/{PAGE_ID}/") for path in trashed_page.stored_files],
                    select_trashed_store(trashed_page),
                ) == ([True] * SCAN_AND_EVERY_READING_FILE_COUNT, trashed_page.stored_files)

            def test_should_move_them_to_the_one_trash_folder_it_returns(self, trashed_page: Trashed) -> None:
                assert trashed_page.trash_folders == [trashed_page.returned_trash_folder]

            def test_should_name_the_trash_folder_after_the_document_and_the_page(self, trashed_page: Trashed) -> None:
                names = [folder.name for folder in trashed_page.trash_folders]
                assert [(name.startswith(f"{SLUG}-"), name.endswith(f"-page-{KEY}")) for name in names] == [
                    (True, True)
                ]

            def test_should_leave_nothing_of_the_page_in_the_store(self, trashed_page: Trashed) -> None:
                assert trashed_page.left_stored_files == {}

            def test_should_leave_none_of_its_names_in_the_folder_of_its_document(self, trashed_page: Trashed) -> None:
                assert trashed_page.left_files == {}

            class TestWhenThePageIsTrashedAgain:
                @pytest.fixture
                def trashed_again(self, files: FilesystemLibrary, trashed_page: Trashed) -> TrashedAgain:
                    page_trash = files.trash_page(SLUG, KEY, "jpg", locate_stored_page_of_the_document(files))
                    return TrashedAgain(returned_trash_folder=page_trash, trashed_files=identify_trashed_files(files))

                def test_should_move_nothing_and_return_none_since_nothing_of_the_page_is_left(
                    self, trashed_page: Trashed, trashed_again: TrashedAgain
                ) -> None:
                    assert trashed_again == TrashedAgain(
                        returned_trash_folder=None, trashed_files=trashed_page.trashed_files
                    )

        class TestWhenTheStoreKeepsNothingForThePage:
            @pytest.fixture
            def trashed_page(self, files: FilesystemLibrary) -> Trashed:
                put_file(files, f"scans/{KEY}.jpg", SCAN)
                put_an_output_that_the_store_lacks(files, locate_stored_page_of_the_document(files))
                published_files = identify_files_under(files.document_dir(SLUG))
                page_trash = files.trash_page(SLUG, KEY, "jpg", locate_stored_page_of_the_document(files))
                return capture_trashed(files, page_trash, published_files, stored_files={})

            def test_should_move_its_scan_and_its_ocr_output_to_the_trash_folder_it_returns_and_nothing_else(
                self, trashed_page: Trashed
            ) -> None:
                assert (
                    len(trashed_page.published_files),
                    trashed_page.trashed_files,
                    trashed_page.trash_folders,
                ) == (1 + len(EARLIER_READING), trashed_page.published_files, [trashed_page.returned_trash_folder])

            def test_should_leave_none_of_its_names_in_the_folder_of_its_document(self, trashed_page: Trashed) -> None:
                assert trashed_page.left_files == {}

        class TestWhenOnlyItsFolderOfTheStoreIsLeftByADeletionThatFailedMidway:
            @pytest.fixture
            def trashed_page(self, files: FilesystemLibrary) -> Trashed:
                store_the_scan_of_the_page_of_the_document(files)
                stored_files = identify_files_under(files.root / ".store")
                page_trash = files.trash_page(SLUG, KEY, "jpg", locate_stored_page_of_the_document(files))
                return capture_trashed(files, page_trash, published_files={}, stored_files=stored_files)

            def test_should_move_it_to_the_trash_folder_it_returns_so_that_the_deletion_ends(
                self, trashed_page: Trashed
            ) -> None:
                assert (
                    list(trashed_page.stored_files),
                    select_trashed_store(trashed_page),
                    trashed_page.trash_folders,
                ) == (
                    [f"{DOCUMENT_ID}/{PAGE_ID}/scan.jpg"],
                    trashed_page.stored_files,
                    [trashed_page.returned_trash_folder],
                )

            def test_should_leave_nothing_of_the_page_in_the_store(self, trashed_page: Trashed) -> None:
                assert trashed_page.left_stored_files == {}

        class TestWhenAnImageWhoseNameOnlyStartsAsAnIllustrationOfThePageStands:
            @pytest.fixture(
                params=[put_the_image for _, put_the_image in IMAGES_OF_ANOTHER_NAME],
                ids=[name for name, _ in IMAGES_OF_ANOTHER_NAME],
            )
            def trashed_page(
                self, request: pytest.FixtureRequest, files: FilesystemLibrary
            ) -> PageTrashedBesideAnImage:
                put_the_image: Callable[[FilesystemLibrary], None] = request.param
                store_and_publish_a_page_read_twice(files)
                put_the_image(files)
                images_folder = files.document_dir(SLUG) / "images"
                found_images = identify_files_under(images_folder)
                files.trash_page(SLUG, KEY, "jpg", locate_stored_page_of_the_document(files))
                return PageTrashedBesideAnImage(
                    found_images=found_images, left_images=identify_files_under(images_folder)
                )

            def test_should_leave_it_at_its_name_since_it_is_not_a_file_of_the_page(
                self, trashed_page: PageTrashedBesideAnImage
            ) -> None:
                other_images = {
                    name: image
                    for name, image in trashed_page.found_images.items()
                    if f"images/{name}" not in LATER_READING
                }
                assert (len(other_images), trashed_page.left_images) == (1, other_images)

        class TestWhenThePageHasNoFile:
            @pytest.fixture
            def page_trash(self, files: FilesystemLibrary) -> Path | None:
                return files.trash_page(SLUG, KEY, "jpg", locate_stored_page_of_the_document(files))

            def test_should_return_none_since_there_is_nothing_to_move(self, page_trash: Path | None) -> None:
                assert page_trash is None

    class TestTheTrashDocumentMethod:
        class TestWhenTheStoreKeepsAPageOfTheDocumentAndItsTwoReadings:
            @pytest.fixture
            def trashed_document(self, files: FilesystemLibrary) -> Trashed:
                store_and_publish_a_page_read_twice(files)
                files.write_document(SLUG, BOOK_MARKDOWN, BOOK_METADATA)
                published_files = identify_files_under(files.document_dir(SLUG))
                stored_files = identify_files_under(files.root / ".store")
                document_trash = files.trash_document(SLUG, locate_stored_document(files))
                return capture_trashed(files, document_trash, published_files, stored_files)

            def test_should_move_the_folder_of_the_document_to_the_trash_as_it_was(
                self, trashed_document: Trashed
            ) -> None:
                assert (
                    len(trashed_document.published_files),
                    select_trashed_names_of_the_document(trashed_document),
                ) == (SCAN_AND_CURRENT_READING_FILE_COUNT + len(DOCUMENT_FILES), trashed_document.published_files)

            def test_should_move_its_folder_of_the_store_inside_it_with_every_reading_under_the_id_of_the_document(
                self, trashed_document: Trashed
            ) -> None:
                assert (
                    [path.startswith(f"{DOCUMENT_ID}/{PAGE_ID}/") for path in trashed_document.stored_files],
                    select_trashed_store(trashed_document),
                ) == ([True] * SCAN_AND_EVERY_READING_FILE_COUNT, trashed_document.stored_files)

            def test_should_move_them_to_the_one_trash_folder_it_returns(self, trashed_document: Trashed) -> None:
                assert trashed_document.trash_folders == [trashed_document.returned_trash_folder]

            def test_should_leave_nothing_of_the_document_in_the_store(
                self, files: FilesystemLibrary, trashed_document: Trashed
            ) -> None:
                assert not locate_stored_document(files).exists()

            def test_should_leave_no_document_folder(self, files: FilesystemLibrary, trashed_document: Trashed) -> None:
                assert not files.document_dir(SLUG).exists()

            class TestWhenTheDocumentIsTrashedAgain:
                @pytest.fixture
                def trashed_again(self, files: FilesystemLibrary, trashed_document: Trashed) -> TrashedAgain:
                    document_trash = files.trash_document(SLUG, locate_stored_document(files))
                    return TrashedAgain(
                        returned_trash_folder=document_trash, trashed_files=identify_trashed_files(files)
                    )

                def test_should_move_nothing_and_return_none_since_nothing_of_the_document_is_left(
                    self, trashed_document: Trashed, trashed_again: TrashedAgain
                ) -> None:
                    assert trashed_again == TrashedAgain(
                        returned_trash_folder=None, trashed_files=trashed_document.trashed_files
                    )

        class TestWhenOnlyItsFolderOfTheStoreIsLeftByADeletionThatFailedMidway:
            @pytest.fixture
            def trashed_document(self, files: FilesystemLibrary) -> Trashed:
                files.document_dir(SLUG).rmdir()
                store_the_scan_of_the_page_of_the_document(files)
                stored_files = identify_files_under(files.root / ".store")
                document_trash = files.trash_document(SLUG, locate_stored_document(files))
                return capture_trashed(files, document_trash, published_files={}, stored_files=stored_files)

            def test_should_move_it_to_the_trash_folder_it_returns_so_that_the_deletion_ends(
                self, trashed_document: Trashed
            ) -> None:
                assert (
                    list(trashed_document.stored_files),
                    select_trashed_store(trashed_document),
                    trashed_document.trash_folders,
                ) == (
                    [f"{DOCUMENT_ID}/{PAGE_ID}/scan.jpg"],
                    trashed_document.stored_files,
                    [trashed_document.returned_trash_folder],
                )

            def test_should_leave_nothing_of_the_document_in_the_store(
                self, files: FilesystemLibrary, trashed_document: Trashed
            ) -> None:
                assert not locate_stored_document(files).exists()

        class TestWhenALinkOrAFileStandsAtItsNameOrItsFolderHoldsTheNameThatTheStoreTakesInTheTrash:
            @pytest.fixture(
                params=[change_the_folder for _, change_the_folder in DOCUMENT_FOLDERS_THAT_CANNOT_TAKE_THE_STORE],
                ids=[name for name, _ in DOCUMENT_FOLDERS_THAT_CANNOT_TAKE_THE_STORE],
            )
            def trashed_document(
                self, request: pytest.FixtureRequest, files: FilesystemLibrary
            ) -> DocumentTrashedApartFromItsStore:
                change_the_folder: Callable[[FilesystemLibrary], None] = request.param
                make_folder_elsewhere_with_someone_s_notes(files)
                change_the_folder(files)
                store_the_scan_of_the_page_of_the_document(files)
                stored_files = identify_files_under(files.root / ".store")
                what_stood_at_the_document_s_name = identify_file(files.document_dir(SLUG))
                document_trash = files.trash_document(SLUG, locate_stored_document(files))
                trash_folder_names = sorted(os.listdir(files.trash))
                return DocumentTrashedApartFromItsStore(
                    returned_trash_folder=document_trash,
                    trash_folder_names=trash_folder_names,
                    stored_files=stored_files,
                    files_of_the_store_s_trash_folder=identify_files_under(files.trash / trash_folder_names[-1]),
                    left_stored_files=identify_files_under(files.root / ".store"),
                    is_a_name_left_to_the_document=os.path.lexists(files.document_dir(SLUG)),
                    what_stood_at_the_document_s_name=what_stood_at_the_document_s_name,
                    trash_folders={name: identify_file(files.trash / name) for name in trash_folder_names},
                )

            def test_should_move_what_stands_at_the_document_s_name_to_the_trash_folder_it_returns(
                self, files: FilesystemLibrary, trashed_document: DocumentTrashedApartFromItsStore
            ) -> None:
                document_trash_name = f"{SLUG}-20261012-201530"
                assert (
                    trashed_document.is_a_name_left_to_the_document,
                    trashed_document.returned_trash_folder,
                    trashed_document.trash_folders.get(document_trash_name),
                ) == (False, files.trash / document_trash_name, trashed_document.what_stood_at_the_document_s_name)

            def test_should_move_its_folder_of_the_store_whole_to_a_trash_folder_of_its_own_under_the_same_ids(
                self, trashed_document: DocumentTrashedApartFromItsStore
            ) -> None:
                assert (
                    len(trashed_document.stored_files),
                    trashed_document.trash_folder_names,
                    trashed_document.files_of_the_store_s_trash_folder,
                ) == (
                    1,
                    [f"{SLUG}-20261012-201530", f"{SLUG}-20261012-201530-store"],
                    {f"store/{path}": file for path, file in trashed_document.stored_files.items()},
                )

            def test_should_leave_nothing_of_the_document_in_the_store(
                self, trashed_document: DocumentTrashedApartFromItsStore
            ) -> None:
                assert trashed_document.left_stored_files == {}

        class TestWhenALinkStandsAtItsNameOrAtTheNameThatTheStoreTakesInTheTrash:
            @pytest.fixture(
                params=[put_the_link for _, put_the_link in DOCUMENT_FOLDERS_THAT_HOLD_A_LINK_ON_THE_WAY_OF_THE_STORE],
                ids=[name for name, _ in DOCUMENT_FOLDERS_THAT_HOLD_A_LINK_ON_THE_WAY_OF_THE_STORE],
            )
            def trashed_document(
                self, request: pytest.FixtureRequest, files: FilesystemLibrary
            ) -> DocumentTrashedBesideALink:
                put_the_link: Callable[[FilesystemLibrary], None] = request.param
                folder_elsewhere = make_folder_elsewhere_with_someone_s_notes(files)
                put_the_link(files)
                store_the_scan_of_the_page_of_the_document(files)
                names_where_the_link_leads_before = sorted(os.listdir(folder_elsewhere))
                files.trash_document(SLUG, locate_stored_document(files))
                return DocumentTrashedBesideALink(
                    trash_folder_names=sorted(os.listdir(files.trash)),
                    names_where_the_link_leads_before=names_where_the_link_leads_before,
                    names_where_the_link_leads=sorted(os.listdir(folder_elsewhere)),
                )

            def test_should_move_nothing_where_the_link_leads_so_that_the_store_s_folder_never_leaves_the_trash(
                self, trashed_document: DocumentTrashedBesideALink
            ) -> None:
                assert (
                    trashed_document.names_where_the_link_leads_before,
                    trashed_document.names_where_the_link_leads,
                ) == (["notes"], trashed_document.names_where_the_link_leads_before)

        class TestWhenALinkTakesTheNameOfTheStoreInItsTrashFolderWhileTheDocumentIsTrashed:
            @pytest.fixture
            def trashed_document(
                self, files: FilesystemLibrary, monkeypatch: pytest.MonkeyPatch
            ) -> DocumentTrashedBesideALink:
                folder_elsewhere = make_folder_elsewhere_with_someone_s_notes(files)
                store_the_scan_of_the_page_of_the_document(files)
                names_where_the_link_leads_before = sorted(os.listdir(folder_elsewhere))
                put_a_link_at_the_name_once_its_folder_is_asked_for(
                    monkeypatch, files.trash / f"{SLUG}-20261012-201530" / "store", folder_elsewhere
                )
                files.trash_document(SLUG, locate_stored_document(files))
                return DocumentTrashedBesideALink(
                    trash_folder_names=sorted(os.listdir(files.trash)),
                    names_where_the_link_leads_before=names_where_the_link_leads_before,
                    names_where_the_link_leads=sorted(os.listdir(folder_elsewhere)),
                )

            def test_should_move_nothing_where_the_link_leads_so_that_the_store_s_folder_never_leaves_the_trash(
                self, trashed_document: DocumentTrashedBesideALink
            ) -> None:
                assert (
                    trashed_document.names_where_the_link_leads_before,
                    trashed_document.names_where_the_link_leads,
                ) == (["notes"], trashed_document.names_where_the_link_leads_before)

            def test_should_move_its_folder_of_the_store_to_a_trash_folder_of_its_own(
                self, trashed_document: DocumentTrashedBesideALink
            ) -> None:
                assert trashed_document.trash_folder_names == [
                    f"{SLUG}-20261012-201530",
                    f"{SLUG}-20261012-201530-store",
                ]

        class TestWhenItsFolderHoldsTheNameOfTheStoreAndTheNameOfTheStoreSTrashFolderIsTaken:
            @pytest.fixture
            def trashed_document(self, files: FilesystemLibrary) -> DocumentTrashedApartFromItsStore:
                put_a_file_named_store_in_the_document_s_folder(files)
                (files.trash / f"{SLUG}-20261012-201530-store").mkdir()
                store_the_scan_of_the_page_of_the_document(files)
                stored_files = identify_files_under(files.root / ".store")
                what_stood_at_the_document_s_name = identify_file(files.document_dir(SLUG))
                document_trash = files.trash_document(SLUG, locate_stored_document(files))
                trash_folder_names = sorted(os.listdir(files.trash))
                return DocumentTrashedApartFromItsStore(
                    returned_trash_folder=document_trash,
                    trash_folder_names=trash_folder_names,
                    stored_files=stored_files,
                    files_of_the_store_s_trash_folder=identify_files_under(files.trash / trash_folder_names[-1]),
                    left_stored_files=identify_files_under(files.root / ".store"),
                    is_a_name_left_to_the_document=os.path.lexists(files.document_dir(SLUG)),
                    what_stood_at_the_document_s_name=what_stood_at_the_document_s_name,
                    trash_folders={name: identify_file(files.trash / name) for name in trash_folder_names},
                )

            def test_should_move_its_folder_of_the_store_to_a_trash_folder_of_the_next_free_name(
                self, trashed_document: DocumentTrashedApartFromItsStore
            ) -> None:
                assert (
                    len(trashed_document.stored_files),
                    trashed_document.trash_folder_names,
                    trashed_document.files_of_the_store_s_trash_folder,
                ) == (
                    1,
                    [f"{SLUG}-20261012-201530", f"{SLUG}-20261012-201530-store", f"{SLUG}-20261012-201530-store-2"],
                    {f"store/{path}": file for path, file in trashed_document.stored_files.items()},
                )

        class TestWhenALinkStandsInTheTrashAtTheNameOfItsTrashFolder:
            @pytest.fixture
            def trash_folder_names(self, files: FilesystemLibrary) -> list[str]:
                (files.trash / f"{SLUG}-20261012-201530").symlink_to(locate_folder_elsewhere(files) / "missing")
                files.trash_document(SLUG, locate_stored_document(files))
                return sorted(os.listdir(files.trash))

            def test_should_give_its_trash_folder_another_name(self, trash_folder_names: list[str]) -> None:
                assert trash_folder_names == [f"{SLUG}-20261012-201530", f"{SLUG}-20261012-201530-2"]

        class TestWhenTheStoreKeepsNothingForTheDocument:
            @pytest.fixture(autouse=True)
            def document_trash(self, files: FilesystemLibrary) -> Path | None:
                return files.trash_document(SLUG, locate_stored_document(files))

            def test_should_move_the_folder_into_the_trash(
                self, files: FilesystemLibrary, document_trash: Path | None
            ) -> None:
                assert document_trash is not None
                assert document_trash.parent == files.root / TRASH_DIR

            def test_should_leave_no_document_folder(self, files: FilesystemLibrary) -> None:
                assert not (files.root / SLUG).exists()

            class TestWhenTheDocumentIsTrashedAgain:
                @pytest.fixture
                def second_trash(self, files: FilesystemLibrary, document_trash: Path | None) -> Path | None:
                    return files.trash_document(SLUG, locate_stored_document(files))

                def test_should_return_none_since_there_is_no_folder_left(self, second_trash: Path | None) -> None:
                    assert second_trash is None

        class TestWhenADocumentOfTheSameSlugWasTrashedJustBefore:
            @pytest.fixture
            def trashed_twice(self, files: FilesystemLibrary) -> TrashedTwice:
                stored_document = locate_stored_document(files)
                first_trash = files.trash_document(SLUG, stored_document)
                files.create_folder(SLUG)
                return TrashedTwice(first_trash=first_trash, second_trash=files.trash_document(SLUG, stored_document))

            def test_should_give_the_second_trash_folder_another_name(self, trashed_twice: TrashedTwice) -> None:
                assert None not in trashed_twice
                assert trashed_twice.first_trash != trashed_twice.second_trash

            def test_should_keep_both_trash_folders(self, trashed_twice: TrashedTwice) -> None:
                assert [folder is not None and folder.exists() for folder in trashed_twice] == [True, True]

    class TestTheHasDocumentMarkdownMethod:
        class TestWhenTheDocumentIsWritten:
            @pytest.fixture
            def has_document_markdown(self, files: FilesystemLibrary) -> bool:
                files.write_document(SLUG, BOOK_MARKDOWN, BOOK_METADATA)
                return files.has_document_markdown(SLUG)

            def test_should_return_true(self, has_document_markdown: bool) -> None:
                assert has_document_markdown is True

        class TestWhenTheDocumentIsNotWrittenYet:
            @pytest.fixture
            def has_document_markdown(self, files: FilesystemLibrary) -> bool:
                return files.has_document_markdown(SLUG)

            def test_should_return_false(self, has_document_markdown: bool) -> None:
                assert has_document_markdown is False

    class TestTheReadDocumentMarkdownMethod:
        class TestWhenTheDocumentIsWritten:
            @pytest.fixture
            def document_markdown(self, files: FilesystemLibrary) -> str:
                files.write_document(SLUG, BOOK_MARKDOWN, BOOK_METADATA)
                return files.read_document_markdown(SLUG)

            def test_should_return_its_markdown(self, document_markdown: str) -> None:
                assert document_markdown == BOOK_MARKDOWN

        class TestWhenTheDocumentIsNotWrittenYet:
            @pytest.fixture
            def read_document_markdown(self, files: FilesystemLibrary) -> Callable[[], str]:
                return functools.partial(files.read_document_markdown, SLUG)

            def test_should_raise_file_not_found_error(self, read_document_markdown: Callable[[], str]) -> None:
                with pytest.raises(FileNotFoundError, match=r"document\.md"):
                    read_document_markdown()

    class TestTheResolveDocumentFileMethod:
        class TestWhenThePathIsNotThatOfAServableFile:
            refused_paths = (
                ("a path through the parent folder", RefusedPath("../book/document.md", ("document.md",))),
                ("an absolute path", RefusedPath("/etc/passwd", ())),
                ("a path climbing out of a subfolder", RefusedPath("pages/../../../etc/passwd", ("../../etc/passwd",))),
                (
                    "an encoded path climbing out of a subfolder",
                    RefusedPath("pages/..%2f..%2fx.md", ("pages/..%2f..%2fx.md",)),
                ),
                ("a page that is not markdown", RefusedPath("pages/x.txt", ("pages/x.txt",))),
                ("a hidden illustration", RefusedPath("images/.hidden.jpg", ("images/.hidden.jpg",))),
                ("a scan that is not a jpeg png or webp image", RefusedPath("scans/x.gif", ("scans/x.gif",))),
                ("an ocr result that is not json", RefusedPath("ocr/x.md", ("ocr/x.md",))),
                ("a file named as a folder", RefusedPath("document.md/", ("document.md",))),
                ("a subfolder", RefusedPath("pages/", ("pages/x.txt",))),
                ("an illustration in a nested folder", RefusedPath("images/a/b.jpg", ("images/a/b.jpg",))),
                ("a backslash", RefusedPath("pages\\x.md", ("pages\\x.md",))),
                ("an empty path", RefusedPath("", ())),
            )

            @pytest.fixture(
                params=[refused_path for _, refused_path in refused_paths], ids=[name for name, _ in refused_paths]
            )
            def resolved_file(self, request: pytest.FixtureRequest, files: FilesystemLibrary) -> Path | None:
                refused_path: RefusedPath = request.param
                write_files(files.document_dir(SLUG), refused_path.files_it_names)
                return files.resolve_document_file(SLUG, refused_path.path)

            def test_should_return_none(self, resolved_file: Path | None) -> None:
                assert resolved_file is None

        class TestWhenAPageIsALinkOutOfTheFolder:
            @pytest.fixture
            def resolved_file(self, files: FilesystemLibrary, tmp_path: Path) -> Path | None:
                secret = tmp_path / "secret.md"
                secret.write_text("secret")
                pages = files.document_dir(SLUG) / "pages"
                pages.mkdir()
                (pages / "evil.md").symlink_to(secret)
                return files.resolve_document_file(SLUG, "pages/evil.md")

            def test_should_return_none(self, resolved_file: Path | None) -> None:
                assert resolved_file is None

        class TestWhenThePathIsThatOfAnIllustrationOfAPage:
            @pytest.fixture
            def illustration(self, files: FilesystemLibrary) -> Path | None:
                write_a_page_and_its_document(files)
                return files.resolve_document_file(SLUG, f"images/{KEY}_1.jpg")

            def test_should_return_the_path_of_the_illustration(self, illustration: Path | None) -> None:
                assert illustration is not None
                assert illustration.read_bytes() == ILLUSTRATION

    class TestTheExportEntriesMethod:
        class TestWhenTheScansAreLeftOut:
            @pytest.fixture
            def archive_names(self, files: FilesystemLibrary) -> list[str]:
                write_a_page_and_its_document(files)
                return [name for name, _ in files.export_entries(SLUG, include_scans=False)]

            def test_should_list_the_document_then_each_page_s_markdown_illustrations_and_ocr_result(
                self, archive_names: list[str]
            ) -> None:
                assert archive_names == [
                    "book/document.md",
                    "book/document.json",
                    f"book/pages/{KEY}.md",
                    f"book/images/{KEY}_1.jpg",
                    f"book/ocr/{KEY}.json",
                ]

        class TestWhenTheScansAreIncluded:
            @pytest.fixture
            def archive_names(self, files: FilesystemLibrary) -> list[str]:
                write_a_page_and_its_document(files)
                return [name for name, _ in files.export_entries(SLUG, include_scans=True)]

            def test_should_list_the_scans_too(self, archive_names: list[str]) -> None:
                assert f"book/scans/{KEY}.jpg" in archive_names
