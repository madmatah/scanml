"""The database's own copy of itself, which each engine that has one provides.

The revision changes whenever the database is written: it is compared only for equality, and read on the event loop's
thread. Writing a copy blocks, and runs in a worker thread. It writes at the target, which does not exist yet, a
consistent copy of the database as it stands at one moment, taken while the api writes, that holds no web session, so
that the sessions never travel with the library. It writes nothing else beside the target, and what it writes there is
already that finished copy: no unfinished copy and no file of the engine ever reaches the target's folder. It neither
syncs the copy nor names it, which the folder of the copies does.
"""

from __future__ import annotations

from pathlib import PurePath
from typing import Protocol


class DatabaseCopier(Protocol):
    def revision(self) -> int: ...
    def write_copy(self, target: PurePath) -> None: ...
