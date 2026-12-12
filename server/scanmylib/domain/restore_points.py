"""A restore point: the state of every page of a document at a moment, whatever its status, saved before a change of
many of its pages, so that each page could be put back as it was: its current reading, its rotation, its manual number,
whether it is excluded, its place in a manual order and whether its owner keeps it, on which reading."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from .records import PageRecord


@dataclass(frozen=True)
class RestorePointPage:
    page_id: str
    reading_id: str | None
    rotation: int
    manual_number: int | None
    is_excluded: bool
    position: float | None
    #: Both None unless the owner keeps the page.
    kept_at: str | None
    kept_reading_id: str | None


def capture_restore_point(pages: Iterable[PageRecord]) -> tuple[RestorePointPage, ...]:
    return tuple(
        RestorePointPage(
            page_id=page.id,
            reading_id=page.reading_id,
            rotation=page.rotation,
            manual_number=page.manual_number,
            is_excluded=page.excluded,
            position=page.position,
            kept_at=None if page.kept is None else page.kept.kept_at,
            kept_reading_id=None if page.kept is None else page.kept.reading_id,
        )
        for page in pages
    )
