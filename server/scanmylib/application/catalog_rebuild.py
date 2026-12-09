"""The rebuild of a lost database from each book's book.json, at the start of the api, before anything else reads the
catalog.

It runs only when the catalog holds no document and the store holds a folder: a new library has none, so nothing is
rebuilt there and nothing is logged, and a database that holds documents is the system of record, whatever a
book.json says, so that a database put back from a backup wins over the books that it does not hold. Every book is
read and checked first, each in a thread, then every book taken is restored in one transaction, so that a stop leaves
an empty database, which the next start rebuilds again. A book.json that cannot be taken is logged as a warning with
the reason, left as it is, and the other books are rebuilt; so is a folder of the store without one, as a release
from before book.json leaves it. A book.json of a newer version than the api reads stops the start before anything is
restored, since the api would rebuild without what it does not know, then write every book.json again without it.

One line of the log sums it up, a warning when no document was rebuilt, so that a library whose folders hold no
book.json says why it came back empty.
"""

from __future__ import annotations

import asyncio
import logging

from ..domain.book_state import BookState
from .book_files import BookFileRefused, BookFileTooNew, StoredBookFiles
from .catalog import RebuiltCatalog

log = logging.getLogger(__name__)


class CatalogRebuild:
    def __init__(self, catalog: RebuiltCatalog, book_files: StoredBookFiles) -> None:
        self._catalog = catalog
        self._book_files = book_files

    async def run(self) -> None:
        if self._catalog.list_document_ids():
            return
        folder_names = await asyncio.to_thread(self._book_files.list_book_folders)
        if not folder_names:
            return
        read_time = asyncio.get_running_loop().time
        started_at = read_time()
        books: list[BookState] = []
        refused_folder_count = 0
        folder_without_book_count = 0
        for folder_name in folder_names:
            try:
                book = await asyncio.to_thread(self._book_files.read_book, folder_name)
            except BookFileTooNew:
                raise
            except BookFileRefused as exc:
                log.warning("store folder %s: left out of the rebuilt database, since %s", folder_name, exc)
                refused_folder_count += 1
                continue
            if book is None:
                log.warning("store folder %s: left out of the rebuilt database, as it holds no book.json", folder_name)
                folder_without_book_count += 1
                continue
            books.append(book)
        with self._catalog.open_transaction():
            for book in books:
                self._catalog.restore_book(book)
        log.log(
            logging.INFO if books else logging.WARNING,
            "database rebuilt from the store in %.1f s: %d document(s), %d page(s), %d reading(s),"
            " %d folder(s) refused, %d folder(s) without a book.json",
            read_time() - started_at,
            len(books),
            sum(len(book.pages) for book in books),
            sum(len(page.readings) for book in books for page in book.pages),
            refused_folder_count,
            folder_without_book_count,
        )
