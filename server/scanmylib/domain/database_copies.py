"""The rules of the database's copies in the library."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta

RETAINED_DAY_COUNT = 7


def is_copy_due(last_copied_revision: int | None, revision: int) -> bool:
    return last_copied_revision is None or revision != last_copied_revision


def select_copies_to_remove(copies: Sequence[datetime], latest: datetime) -> list[datetime]:
    kept = {latest, *_select_newest_copy_of_each_retained_day(copies, latest)}
    return [taken_at for taken_at in copies if taken_at not in kept]


def _select_newest_copy_of_each_retained_day(copies: Sequence[datetime], latest: datetime) -> list[datetime]:
    latest_day = latest.date()
    first_retained_day = latest_day - timedelta(days=RETAINED_DAY_COUNT)
    newest_by_day: dict[date, datetime] = {}
    for taken_at in copies:
        day = taken_at.astimezone(latest.tzinfo).date()
        if first_retained_day <= day < latest_day and (day not in newest_by_day or taken_at > newest_by_day[day]):
            newest_by_day[day] = taken_at
    return list(newest_by_day.values())
