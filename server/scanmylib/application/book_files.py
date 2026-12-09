"""Each book's book.json lies in its document's folder of the store, beside the folders of its pages, and says all that
its state holds, so that the store describes itself and a book's folder there is a complete export of it.

Writing a book gives its book.json the state given, and returns once the file and the name that leads to it would
survive a power loss; a reader of the name finds the earlier file or the new one, never a part of either. The write
creates the document's folder of the store when it is missing, as for a document with no page yet, and replaces
whatever stands at the name, a file it may not read or a symbolic link included, but a folder, on which it raises
OSError, as on another failure of the disk. It writes nothing when the regular file at the name already holds the
bytes it would write, so that a state written once is never written again. A book whose document has an id that the
store builds no path from gets no book.json: the write is logged and skipped, since no retry would mend it.

Listing the folders of books gives the name of every folder of the store, whatever its name, in the order of their
names; a symbolic link or a file there is no folder. Reading the book of a folder, by its name, gives the state that
its book.json says, and None when the folder holds nothing at that name. A book.json lies in the library, which other
people and tools write, so whatever cannot be taken as a book the api wrote raises BookFileRefused, which names the
file and the reason, and changes nothing: a folder whose name is not an id, anything but a regular file at the name, a
symbolic link included, a file larger than a book is, one that cannot be read, one that is not standard JSON in UTF-8,
or not of this format, and a book whose document's id is not its folder's name, or that names what the store builds no
path from or a file of a reading by another path than a reading's, or that holds a key, a page id, a reading id or a
file's path twice where each is unique, or a current reading that is not one of its page's, or a value that the api
would not have taken in: a text longer than the api takes, an empty title, a number out of its range, a moment's text
in another form than the api writes, a summary of another shape, a lone surrogate, an integer that the database
cannot store. What came from the OCR sandbox, the detected numbers and the engine's identifiers, comes back cleaned as
the api cleans a result, and the texts that a person typed as the api cleans them when it takes them in, and a page's
error longer than 4,096 characters comes back cut to 4,096, since the api bounds none that it records: a value that the
api wrote comes back as it is, except such an error, and a detected number or an engine's identifier that a release
from before book.json cut just after a space, which comes back without that space. A file of a newer version
than the api reads raises BookFileTooNew, since an api that skipped what it does not know would drop it for good at its
next write. A field that the api does not know, in a file of its own version, is ignored.
"""

from __future__ import annotations

from typing import Protocol

from ..domain.book_state import BookState


class BookFileRefused(ValueError):
    """A book.json that a rebuild cannot take as a book the api wrote."""


class BookFileTooNew(BookFileRefused):
    """A book.json of a newer version than the api reads."""


class BookFiles(Protocol):
    def write_book(self, book: BookState) -> None: ...


class StoredBookFiles(Protocol):
    def list_book_folders(self) -> list[str]: ...
    def read_book(self, folder_name: str) -> BookState | None: ...
