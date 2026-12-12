"""The re-read of a book: which of its pages it reads, those whose current reading another engine made, and which kept
pages it leaves out unless they are included."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from .readings import EngineIdentity, EnginePageCount, count_pages_by_engine, names_an_engine
from .records import PageRecord
from .rereads import is_read_again_by_a_reread


@dataclass(frozen=True)
class RereadPages:
    #: In the order the pages were given.
    page_ids: tuple[str, ...]
    #: The identities whose readings the pages leave, most pages first.
    engines_left: tuple[EnginePageCount, ...]

    @property
    def page_count(self) -> int:
        return len(self.page_ids)


@dataclass(frozen=True)
class RereadSelection:
    current_engine: EngineIdentity
    pages: RereadPages
    #: Empty when the kept pages are included.
    kept_pages_left_out: RereadPages


def select_pages_to_reread(
    pages: Iterable[PageRecord], current_engine: EngineIdentity | None, *, includes_kept: bool
) -> RereadSelection | None:
    """None while the current engine is unknown: no reading could be told stale against it."""
    if current_engine is None or not names_an_engine(current_engine):
        return None
    stale_pages = [page for page in pages if _is_stale(page, current_engine)]
    return RereadSelection(
        current_engine=current_engine,
        pages=_group([page for page in stale_pages if includes_kept or page.kept is None]),
        kept_pages_left_out=_group([page for page in stale_pages if not includes_kept and page.kept is not None]),
    )


def _is_stale(page: PageRecord, current_engine: EngineIdentity) -> bool:
    return is_read_again_by_a_reread(page) and page.reading_engine is not None and page.reading_engine != current_engine


def _group(pages: list[PageRecord]) -> RereadPages:
    return RereadPages(
        page_ids=tuple(page.id for page in pages),
        engines_left=count_pages_by_engine(page.reading_engine for page in pages if page.reading_engine is not None),
    )
