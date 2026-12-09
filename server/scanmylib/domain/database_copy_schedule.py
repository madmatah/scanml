"""The schedule of the checks for a copy of the database.

A change reaches a copy within the promised delay while each check, its copy included, takes less than what the
interval between two checks leaves of that delay: the change may land just after a check read the revision, waits for
the next check, one interval after the start of that one, then for that check's copy.
"""

from __future__ import annotations

from datetime import timedelta

PROMISED_COPY_DELAY = timedelta(minutes=5)


def measure_wait_before_next_check(interval: timedelta, check_duration: timedelta) -> timedelta:
    return min(max(interval - check_duration, timedelta(0)), interval)


def measure_check_margin(interval: timedelta) -> timedelta:
    return PROMISED_COPY_DELAY - interval


def is_falling_behind(interval: timedelta, check_duration: timedelta) -> bool:
    return check_duration > measure_check_margin(interval)
