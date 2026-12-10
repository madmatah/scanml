"""The set-aside of the copies that an earlier database left in the library.

Setting the copies aside first finishes each set-aside that an earlier start left pending, then moves the copies at the
top level of the folder of the database's copies into a folder of their own, failing, before it moves any, when
anything stands at the name `earlier-<moment>/`: it moves them into `earlier-<moment>.pending/`, syncs that folder and
the folder of the copies, then renames it `earlier-<moment>/` and syncs the folder of the copies again, so that the
moves last before a new database is created, and a set-aside whose sync failed is left under the pending name, which
the next start finishes in the same steps. It never opens a finished `earlier-<moment>/`, whose moves already last,
so that one that cannot be read, as its owner may leave it, never stops a start. It returns the folder of this start's
copies, or None, making nothing, when there is no copy to move; it then syncs the folder of the copies all the same,
so that a rename whose sync failed lasts too. A missing folder, or a symbolic link or a file at its name, holds no copy
to set aside, since the api never writes one there.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import PurePath
from typing import Protocol


class DatabaseCopySetAside(Protocol):
    def set_aside_copies(self, moment: datetime) -> PurePath | None: ...
