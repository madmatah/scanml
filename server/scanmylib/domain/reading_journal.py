"""The journal of a page's readings: each change of its current reading, from the one it left to the one it took, and
the cause of that change, with the choice of the cause of a reading that the OCR loop brings, and whether a reading of
that cause ends the page's kept state."""

from __future__ import annotations

import enum
from dataclasses import dataclass
from datetime import datetime

from .readings import EngineIdentity
from .records import PageClaim


class ReadingChangeCause(enum.Enum):
    FIRST_READING = "first_reading"
    REREAD = "reread"
    ROTATION = "rotation"
    ADOPTION = "adoption"
    CHOSEN_BY_OWNER = "chosen_by_owner"


@dataclass(frozen=True)
class ReadingChange:
    page_id: str
    from_reading_id: str | None
    to_reading_id: str
    cause: ReadingChangeCause
    changed_at: datetime


@dataclass(frozen=True)
class JournalReading:
    id: str
    engine: EngineIdentity


@dataclass(frozen=True)
class ReadingChangeRecord:
    page_id: str
    from_reading: JournalReading | None
    to_reading: JournalReading
    cause: ReadingChangeCause
    changed_at: str


def choose_new_reading_cause(claim: PageClaim, previous_reading_id: str | None) -> ReadingChangeCause:
    if previous_reading_id is None:
        return ReadingChangeCause.FIRST_READING
    if claim.is_reread:
        return ReadingChangeCause.REREAD
    return ReadingChangeCause.ROTATION


def ends_the_kept_state(cause: ReadingChangeCause) -> bool:
    """A first reading and an adoption never meet a kept page, which has a current reading."""
    return cause in (ReadingChangeCause.REREAD, ReadingChangeCause.ROTATION)
