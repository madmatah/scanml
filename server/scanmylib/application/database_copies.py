"""The copies of the database in the library, refreshed in the background, so that the library folder alone holds
everything that restoring a copy (planned) will bring back.

The task checks every interval, timed from the start of the check before, or at once when a check took longer, on
the event loop's own time, which a wall clock set back or forward never moves, so that the checks keep their beat
whatever a check lasts and a change is copied within one interval and one check: within the promised delay while a
check, its copy and its retention included, takes less than what the interval leaves of it, and a check that takes
longer is logged as a warning, so that the copies falling behind show. The stop logs the last copy it took, or that
the database is unchanged since the copy before, so that the owner who moves the library sees that copy complete. A
check copies when a copy is due, and the revision is read before the copy starts: a write that lands meanwhile is copied
again at the next check, never missed. A copy that fails is logged and tried again at the next check, and the api goes
on answering. Each copy kept removes the copies that the retention no longer keeps, and a copy that failed removes
none. A removal that fails is logged on its own, apart from the copy it follows, which stays copied, and from the
other removals, which go on, and is tried again after the next copy. The stop lets a copy in progress finish rather
than cancel it, since its worker thread would go on and race the last copy for the aside file, then takes that last
copy when the database changed since the one before, for the owner who stops the api to move the library.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import PurePath

from ..domain.database_copies import is_copy_due, select_copies_to_remove
from ..domain.database_copy_schedule import (
    PROMISED_COPY_DELAY,
    is_falling_behind,
    measure_check_margin,
    measure_wait_before_next_check,
)
from .clock import Clock
from .database_copier import DatabaseCopier
from .database_copy_folder import DatabaseCopyFolder

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class _CheckOutcome:
    kept_copy: PurePath | None = None
    is_database_unchanged: bool = False


class DatabaseCopies:
    def __init__(
        self, copier: DatabaseCopier, folder: DatabaseCopyFolder, clock: Clock, *, interval_seconds: float
    ) -> None:
        self._copier = copier
        self._folder = folder
        self._clock = clock
        self._interval = timedelta(seconds=interval_seconds)
        self._last_copied_revision: int | None = None
        self._last_check = _CheckOutcome()
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="database-copies")

    async def aclose(self) -> None:
        self._stop.set()
        if self._task is not None:
            await self._task
        await self._copy_if_due()
        if self._last_check.kept_copy is not None:
            log.info("the database was copied into the library at the stop: %s", self._last_check.kept_copy)
        elif self._last_check.is_database_unchanged:
            log.info("the database is unchanged at the stop since its last copy into the library, the latest there")

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while not self._stop.is_set():
            check_started = loop.time()
            await self._copy_if_due()
            check_duration = timedelta(seconds=loop.time() - check_started)
            if is_falling_behind(self._interval, check_duration):
                self._warn_of_a_long_check(check_duration)
            wait_before_next_check = measure_wait_before_next_check(self._interval, check_duration)
            if wait_before_next_check > timedelta(0):
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(wait_before_next_check.total_seconds()):
                        await self._stop.wait()

    def _warn_of_a_long_check(self, check_duration: timedelta) -> None:
        log.warning(
            "a check for a copy of the database took %.0f seconds, more than the %.0f seconds that keep a change "
            "within %.0f minutes of reaching a copy",
            check_duration.total_seconds(),
            measure_check_margin(self._interval).total_seconds(),
            PROMISED_COPY_DELAY.total_seconds() / 60,
        )

    async def _copy_if_due(self) -> None:
        try:
            revision = self._copier.revision()
            if not is_copy_due(self._last_copied_revision, revision):
                self._last_check = _CheckOutcome(is_database_unchanged=True)
                return
            # A copy's name keeps the second only: the moment that names it is then the one that the folder lists back,
            # which the retention keeps as the copy just written rather than removing it as an earlier copy of its day.
            moment = self._clock.now().replace(microsecond=0)
            kept_copy = await asyncio.to_thread(self._take_copy, moment)
        except Exception as exc:  # noqa: BLE001 (a boundary that must keep running: a failed copy never stops the api)
            log.warning("cannot copy the database into the library: %s", exc)
            self._last_check = _CheckOutcome()
            return
        self._last_copied_revision = revision
        self._last_check = _CheckOutcome(kept_copy=kept_copy)
        log.debug("database copied into the library at %s", moment.isoformat())
        try:
            await asyncio.to_thread(self._remove_older_copies, moment)
        except Exception as exc:  # noqa: BLE001 (a boundary that must keep running: the copy it follows stays kept)
            log.warning("cannot remove the older copies of the database: %s", exc)

    def _take_copy(self, moment: datetime) -> PurePath:
        aside = self._folder.prepare_aside()
        try:
            self._copier.write_copy(aside)
            return self._folder.keep(aside, moment)
        except BaseException:
            with contextlib.suppress(OSError):
                self._folder.discard(aside)
            raise

    def _remove_older_copies(self, latest: datetime) -> None:
        for taken_at in select_copies_to_remove(self._folder.list_copies(), latest):
            try:
                self._folder.remove(taken_at)
            except OSError as exc:
                log.warning("cannot remove the copy of the database taken at %s: %s", taken_at.isoformat(), exc)
