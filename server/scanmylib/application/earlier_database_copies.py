"""The copies of an earlier database, set aside when the api starts on a new one.

A start on a new database first sets aside the copies that an earlier database left at the top level of the folder of
the copies, before the new one is created: otherwise the new database's copies would replace them as the latest,
though they may be all that remains of a database whose state directory was lost. A set-aside that fails stops the
start, so that the next start, still on no database, tries again; once it succeeded, nothing is left pending.
"""

from __future__ import annotations

import logging

from .clock import Clock
from .database_copy_set_aside import DatabaseCopySetAside

log = logging.getLogger(__name__)


def set_aside_copies_of_an_earlier_database(
    set_aside: DatabaseCopySetAside, clock: Clock, *, is_database_new: bool
) -> None:
    if not is_database_new:
        return
    earlier_copies = set_aside.set_aside_copies(clock.now())
    if earlier_copies is not None:
        log.warning("the copies of an earlier database were moved to %s", earlier_copies)
