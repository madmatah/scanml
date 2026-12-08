"""A document's folder is named after its slug, and a page's files after its key. Locating a document's folder or a
scan touches no disk. A scan is published as a second name of the file that the store keeps, which would survive a
power loss once it is published: a name that already is that file is left as it is, and another file found at it moves
to the trash first, as a deleted page's does.

A reading is published as second names of the files that the store keeps in the reading's folder, each under the path
it has there: the page's Markdown at pages/<key>.md, its raw OCR result at ocr/<key>.json and its illustrations at
images/<key>_<n>.jpg; any other path raises ReadingPathRefused, before any file is touched, and so does a key that
names no file of a page.

A publication takes over the page's names: its Markdown, its raw OCR result, and every illustration named
<key>_<n>.jpg, where n is a number, those that the reading lacks included, which it removes; no other name is one of
the page's, whatever it starts with. A name that already is the reading's file is left as it is. A name that is another
file of the store's folder of the page, given as stored_page, is replaced at once or removed, without the trash, since
the store keeps that file. Whatever else stands at one of these names, a copy of the store's content and a symbolic
link into the store included, moves to the trash first, to one folder for the whole publication.

The raw OCR result and the illustrations are published first, then the names that the reading lacks are removed, and
the Markdown is published last. On a page that has a reading, the Markdown's name goes from that reading's file to the
new one's at once, so that the page shows a text at every moment, and a publication that fails leaves names that the
page's current reading, published again, takes back. On a page that has none, the Markdown found at the name is taken
away before anything else, so that the Markdown's presence means that the page's OCR output is one whole reading; a
publication that fails there leaves the names it made, without a Markdown unless the failure came after its link. The
names would survive a power loss once the reading is published. A page's Markdown reads as empty until it is published.

Publishing a scan or a reading again, as the start of the api does for what the catalog records, makes the same names
in the same order, with one difference: it sends nothing to the trash. A name that is missing, or that is another file
of the store's folder of the page, becomes the stored file; a name that the reading lacks is removed when it is a file
of that folder, read without following a link; and whatever else stands at one of the page's names, a symbolic link
into the store included, is a file of someone else, and stays as it is. One file of someone else becomes the stored
file all the same, since nothing is lost with it: a regular file of the stored file's own content under another inode,
as a restore without hard links leaves it, by its size then its SHA-256. Both hashes are computed from the two files
at that moment, so a stored file whose content changed leaves the copy as it is; the copy is read without following a
link, under folders of which none is a symbolic link, and one whose inode, size, modification time or change time
differs before and after its hash stays as it is. Only a publication again compares contents: a publication sends such
a copy to the trash. Under a folder of the library that is a symbolic link, it makes no name and removes none: a name
that is missing there stays missing, and whatever stands there is left alone, a file of the store's folder of the page
included. It returns the paths it changed and those it left alone, each relative to the document's folder,
and syncs only the folders whose names it changed.

Putting a scan or a reading back gives a page the names it lost, from what the catalog records, and is cheap enough to
run on every page of a book: it makes the names that publishing again makes, in the same order, the Markdown last, and
does nothing else. A name that is missing, or that is another file of the store's folder of the page, becomes the
stored file. It compares no content, so a copy of the stored file stays as it is, as every file of someone else does;
it removes no name, so one that the reading lacks waits for the start of the api; and it lists no folder of the
document. Under a folder of the library that is a symbolic link, it makes no name. A path that is not one of the
page's raises ReadingPathRefused before any file is touched. It returns the paths it changed, each relative to the
document's folder, and syncs only the folders whose names it changed: none when no name is missing.

A write of a document or of the index replaces a file at once, so that a reader sees the old content or the new.
Nothing is deleted: a file of someone else found at a published name, a deleted page and a deleted document move to the
library's trash. A deleted page's scan, Markdown, raw OCR result and illustrations, those named <key>_<n>.jpg and no
other, move to a trash folder of their own, and a deleted document's folder moves there whole. The folder that the
store keeps for the page, or for the document, moves into that trash folder after them, with everything it holds,
under store/ and the names it has in the store: store/<document id>/<page id>/ for a page, and store/<document id>/
for a document. Where what stands at a deleted document's name is a symbolic link or a file, not a folder, or holds a
name store, the store's folder moves to a trash folder of its own beside it, under the same store/<document id>/, never
through a link. A trash method returns the folder it moved them to, or None when there was nothing to move, neither in
the document's folder nor in the store; one that fails midway leaves the rest where it was, and moves it when it is
called again. Trashing a stored page moves only the folder that the store keeps for a page, with everything it holds,
to a trash folder of the same name and form as a deleted page's, under store/<document id>/<page id>/, and returns
that trash folder: it makes room for the scan of a page whose id the store already keeps another scan under, and
touches no name of the document's folder. Only the files the api serves resolve, and only inside their document's
folder. A failure of the disk raises OSError, and reading the Markdown of a document whose file is missing raises
FileNotFoundError.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePath
from typing import Protocol

from ..domain.assemble import DocumentMetadata, IndexMetadata


class ReadingPathRefused(ValueError):
    """A path that is not one of the page's Markdown, raw OCR result or illustrations."""


@dataclass(frozen=True)
class Republication:
    changed_paths: tuple[str, ...]
    paths_left_alone: tuple[str, ...]


class LibraryFiles(Protocol):
    def prepare(self) -> None: ...
    def has_folder(self, slug: str) -> bool: ...
    def create_folder(self, slug: str) -> None: ...
    def locate_scan(self, slug: str, key: str, extension: str) -> PurePath: ...
    def publish_scan(self, slug: str, key: str, extension: str, stored_scan: PurePath) -> None: ...
    def read_page_markdown(self, slug: str, key: str) -> str: ...
    def publish_reading(
        self,
        slug: str,
        key: str,
        stored_reading: PurePath,
        paths: Sequence[str],
        *,
        stored_page: PurePath,
        page_has_reading: bool,
    ) -> None: ...
    def trash_page(self, slug: str, key: str, extension: str, stored_page: PurePath) -> PurePath | None: ...
    def trash_stored_page(self, slug: str, key: str, stored_page: PurePath) -> PurePath: ...
    def trash_document(self, slug: str, stored_document: PurePath) -> PurePath | None: ...
    def has_document_markdown(self, slug: str) -> bool: ...
    def read_document_markdown(self, slug: str) -> str: ...
    def resolve_document_file(self, slug: str, relative: str) -> PurePath | None: ...
    def export_entries(self, slug: str, include_scans: bool) -> Sequence[tuple[str, PurePath]]: ...


class ReconciledLibraryFiles(Protocol):
    def locate_document(self, slug: str) -> PurePath: ...
    def locate_scan(self, slug: str, key: str, extension: str) -> PurePath: ...
    def republish_scan(
        self, slug: str, key: str, extension: str, stored_scan: PurePath, *, stored_page: PurePath
    ) -> Republication: ...
    def republish_reading(
        self, slug: str, key: str, stored_reading: PurePath, paths: Sequence[str], *, stored_page: PurePath
    ) -> Republication: ...
    def trash_stored_page(self, slug: str, key: str, stored_page: PurePath) -> PurePath: ...


class PublishedFiles(Protocol):
    def read_page_markdown(self, slug: str, key: str) -> str: ...
    def put_back_scan(
        self, slug: str, key: str, extension: str, stored_scan: PurePath, *, stored_page: PurePath
    ) -> tuple[str, ...]: ...
    def put_back_reading(
        self, slug: str, key: str, stored_reading: PurePath, paths: Sequence[str], *, stored_page: PurePath
    ) -> tuple[str, ...]: ...
    def write_document(self, slug: str, markdown: str, metadata: DocumentMetadata) -> None: ...
    def write_index(self, markdown: str, metadata: IndexMetadata) -> None: ...
