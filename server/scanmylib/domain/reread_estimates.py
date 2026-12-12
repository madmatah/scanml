"""A re-read's estimates: the seconds that a page takes and the disk space that a re-read adds, from what the readings
that the current engine already made cost, known once it made a few, and, while the re-read runs, the time it has left,
from what its own readings took once they are a few."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass

#: One reading, or two, may have waited for the engine to load on demand: three give a median that such a reading
#: cannot pull.
MIN_READING_COUNT = 3
#: Far above what any engine takes on a page, even one that waited for the engine to load: the sandbox's reading time
#: is untrusted, and one near the largest float would make the time of a re-read infinite, which JSON cannot carry.
MAX_PLAUSIBLE_SECONDS_PER_PAGE = 3600.0


@dataclass(frozen=True)
class ReadingCost:
    #: None when the reading recorded no duration, as the adopted output of an older library.
    duration_seconds: float | None
    #: The total size of the reading's files.
    size_bytes: int


@dataclass(frozen=True)
class PageCostEstimate:
    #: None until the engine recorded the duration of a few readings.
    seconds_per_page: float | None
    #: None until the engine made a few readings.
    bytes_per_page: float | None


def estimate_page_cost(readings: Collection[ReadingCost]) -> PageCostEstimate:
    """The median of the durations, since a reading that waited for the engine to load would pull a mean far up; the
    mean of the sizes, since the space a re-read adds is their sum."""
    durations_seconds = _list_recorded_durations(reading.duration_seconds for reading in readings)
    return PageCostEstimate(
        seconds_per_page=_find_median(durations_seconds) if len(durations_seconds) >= MIN_READING_COUNT else None,
        bytes_per_page=sum(reading.size_bytes for reading in readings) / len(readings)
        if len(readings) >= MIN_READING_COUNT
        else None,
    )


def _list_recorded_durations(durations_seconds: Iterable[float | None]) -> list[float]:
    """The sandbox's output is untrusted, and its reading time is only checked to be finite: a duration of zero or less
    tells nothing of what a page takes, and would make the time of a re-read zero or negative, and an implausibly long
    one would make it overflow."""
    return [
        duration
        for duration in durations_seconds
        if duration is not None and 0 < duration <= MAX_PLAUSIBLE_SECONDS_PER_PAGE
    ]


def _find_median(durations_seconds: Sequence[float]) -> float:
    ordered_durations_seconds = sorted(durations_seconds)
    middle_index = len(ordered_durations_seconds) // 2
    if len(ordered_durations_seconds) % 2 == 1:
        return ordered_durations_seconds[middle_index]
    return (ordered_durations_seconds[middle_index - 1] + ordered_durations_seconds[middle_index]) / 2


@dataclass(frozen=True)
class RereadCost:
    added_bytes: int
    #: None while the seconds a page are unknown.
    estimated_seconds: float | None


def estimate_reread_cost(
    page_cost: PageCostEstimate, page_count: int, current_reading_sizes_bytes: Iterable[int]
) -> RereadCost:
    """Before the engine made a few readings, the space is that of the pages' current readings, which a new reading
    roughly repeats: never unknown, so that the owner always sees what the re-read adds."""
    added_bytes = (
        sum(current_reading_sizes_bytes)
        if page_cost.bytes_per_page is None
        else round(page_cost.bytes_per_page * page_count)
    )
    return RereadCost(
        added_bytes=added_bytes,
        estimated_seconds=None if page_cost.seconds_per_page is None else page_cost.seconds_per_page * page_count,
    )


def estimate_seconds_left(
    launch_seconds_per_page: float | None, reread_durations_seconds: Collection[float | None], pending_page_count: int
) -> float | None:
    """The median of the re-read's own readings replaces the launch's figure once they are a few, rather than blending
    with it: a blend would need a weight to tune, for a figure that the owner reads in minutes."""
    durations_seconds = _list_recorded_durations(reread_durations_seconds)
    seconds_per_page = (
        _find_median(durations_seconds) if len(durations_seconds) >= MIN_READING_COUNT else launch_seconds_per_page
    )
    return None if seconds_per_page is None else seconds_per_page * pending_page_count
