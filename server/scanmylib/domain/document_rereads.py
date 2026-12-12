"""The re-read of a book: which of its pages it reads, those whose current reading another engine made, which kept
pages it leaves out unless they are included, its state, derived from its moments and from its requests that wait or
are being read, and its progress, from the same requests and from what its own readings took."""

from __future__ import annotations

import enum
from collections.abc import Collection, Iterable
from dataclasses import dataclass

from .readings import EngineIdentity, EnginePageCount, count_pages_by_engine, names_an_engine
from .records import PageRecord
from .reread_estimates import estimate_seconds_left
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


class DocumentRereadState(enum.Enum):
    RUNNING = "running"
    PAUSED = "paused"
    FINISHED = "finished"
    CANCELED = "canceled"

    @property
    def is_under_way(self) -> bool:
        return self in (DocumentRereadState.RUNNING, DocumentRereadState.PAUSED)


@dataclass(frozen=True)
class DocumentRereadRecord:
    id: int
    document_id: str
    restore_point_id: int
    #: The identity it reads with, as the engine declared it at the launch.
    engine: EngineIdentity
    includes_kept: bool
    page_count: int
    started_at: str
    #: As the launch estimated it, None while unknown.
    estimated_seconds_per_page: float | None
    paused_at: str | None
    canceled_at: str | None


def derive_reread_state(reread: DocumentRereadRecord, pending_request_count: int) -> DocumentRereadState:
    """The state is never stored, so that no landing, failure or deletion of a page has to end the re-read."""
    if reread.canceled_at is not None:
        return DocumentRereadState.CANCELED
    if pending_request_count == 0:
        return DocumentRereadState.FINISHED
    if reread.paused_at is not None:
        return DocumentRereadState.PAUSED
    return DocumentRereadState.RUNNING


@dataclass(frozen=True)
class RereadRequestCounts:
    #: The requests that wait or are being read.
    pending_count: int
    failed_count: int


@dataclass(frozen=True)
class DocumentRereadProgress:
    reread: DocumentRereadRecord
    state: DocumentRereadState
    #: The pages whose re-read is over, landed, failed for good or ended otherwise, such as a page deleted meanwhile.
    done_count: int
    failed_count: int
    #: None while neither the launch nor the re-read's own readings tell the seconds a page takes.
    seconds_left: float | None


def measure_reread_progress(
    reread: DocumentRereadRecord,
    request_counts: RereadRequestCounts,
    reread_durations_seconds: Collection[float | None],
) -> DocumentRereadProgress:
    """The pages done are the pages launched less the requests still pending, never a counter that each way out of the
    line would have to bump; failed pages count among them, so that the progress reaches its end with failures."""
    return DocumentRereadProgress(
        reread=reread,
        state=derive_reread_state(reread, request_counts.pending_count),
        done_count=reread.page_count - request_counts.pending_count,
        failed_count=request_counts.failed_count,
        seconds_left=estimate_seconds_left(
            reread.estimated_seconds_per_page, reread_durations_seconds, request_counts.pending_count
        ),
    )
