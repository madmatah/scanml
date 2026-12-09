"""Each book's book.json lies in its document's folder of the store, beside the folders of its pages, and says all that
its state holds, so that the store describes itself and a book's folder there is a complete export of it.

Writing a book gives its book.json the state given, and returns once the file and the name that leads to it would
survive a power loss; a reader of the name finds the earlier file or the new one, never a part of either. The write
creates the document's folder of the store when it is missing, as for a document with no page yet, and replaces
whatever stands at the name, a file it may not read or a symbolic link included, but a folder, on which it raises
OSError, as on another failure of the disk. It writes nothing when the regular file at the name already holds the
bytes it would write, so that a state written once is never written again. A book whose document has an id that the
store builds no path from gets no book.json: the write is logged and skipped, since no retry would mend it.
"""

from __future__ import annotations

from typing import Protocol

from ..domain.book_state import BookState


class BookFiles(Protocol):
    def write_book(self, book: BookState) -> None: ...
