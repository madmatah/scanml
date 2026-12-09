"""The copy of the SQLite database, built and cleaned of its web sessions in a scratch file beside the live database, in
the state directory, so that neither a session nor a side file of SQLite ever stands in the library, where a sync tool
could upload it and where SQLite would replay a stale log onto a later file of the same name.

`VACUUM INTO` reads one consistent snapshot from a connection of its own, without blocking the api's writes, which WAL
allows, and rebuilds the copy without the free pages of the live database, which can still hold the bytes of expired
sessions; the backup API would copy those pages as they are. The `VACUUM` that follows the deletion of the sessions
leaves no page that held one.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path, PurePath

from .database import BUSY_TIMEOUT_MILLISECONDS, Database

_SCRATCH_SUFFIX = ".copy-scratch"
_SIDE_FILE_SUFFIXES = ("-wal", "-shm", "-journal")


class SqliteDatabaseCopier:
    def __init__(self, database: Database) -> None:
        self._database = database
        self._scratch = database.path.with_name(database.path.name + _SCRATCH_SUFFIX)
        self._scratch_files = (
            self._scratch,
            *(self._scratch.with_name(self._scratch.name + suffix) for suffix in _SIDE_FILE_SUFFIXES),
        )

    def revision(self) -> int:
        return self._database.change_count

    def write_copy(self, target: PurePath) -> None:
        # Only a crash leaves a scratch file: VACUUM INTO refuses a target that holds anything, and a stale log beside
        # it would be replayed onto the new copy.
        self._remove_scratch()
        try:
            self._snapshot_into_scratch()
            self._remove_web_sessions_from_scratch()
            self._write_scratch_at(Path(target))
        finally:
            self._remove_scratch()

    def _snapshot_into_scratch(self) -> None:
        # The api's connection belongs to the event loop's thread, which sqlite3 enforces.
        with _connecting(self._database.path) as live:
            live.execute("VACUUM INTO ?", (str(self._scratch),))

    def _remove_web_sessions_from_scratch(self) -> None:
        with _connecting(self._scratch) as scratch:
            scratch.execute("PRAGMA journal_mode = DELETE")
            scratch.execute("DELETE FROM sessions")
            scratch.execute("VACUUM")

    def _write_scratch_at(self, target: Path) -> None:
        with open(self._scratch, "rb") as scratch:
            descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666)
            with os.fdopen(descriptor, "wb") as copy:
                shutil.copyfileobj(scratch, copy)

    def _remove_scratch(self) -> None:
        for name in self._scratch_files:
            name.unlink(missing_ok=True)


@contextmanager
def _connecting(path: Path) -> Iterator[sqlite3.Connection]:
    # Autocommit, so that no implicit transaction is open when a VACUUM runs.
    with closing(sqlite3.connect(path, isolation_level=None)) as connection:
        # A reader of a WAL database can meet SQLITE_BUSY while the api's connection resets the log.
        connection.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MILLISECONDS}")
        yield connection
