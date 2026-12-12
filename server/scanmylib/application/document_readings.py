"""How many pages of a document each engine read, against the one that reads now, how many of them a re-read of the
book would read, and the read of that engine, which is unknown while the sandbox does not answer in time or names no
engine."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass

from ..domain.document_rereads import select_pages_to_reread
from ..domain.readings import EngineIdentity, ReadingsSummary, names_an_engine, summarize_readings
from ..domain.records import PageRecord
from .ocr_engine import OcrEngineMonitor

#: The monitor bounds each wait on the sandbox, not their sum: a health that answers slowly would otherwise hold the
#: book's answer, after an order change is already saved, for as long as it trickles in.
CURRENT_ENGINE_DEADLINE_SECONDS = 3.0


async def read_current_engine(engine_monitor: OcrEngineMonitor) -> EngineIdentity | None:
    try:
        async with asyncio.timeout(CURRENT_ENGINE_DEADLINE_SECONDS):
            engine_status = await engine_monitor.read_status()
    except TimeoutError:
        return None
    identity = engine_status.identity
    return identity if identity is not None and names_an_engine(identity) else None


@dataclass(frozen=True)
class DocumentReadings:
    summary: ReadingsSummary
    #: The pages that a re-read of the book would read without its kept pages, None while the current engine is
    #: unknown: the count that the launch of a re-read offers, by the selection the launch makes.
    rereadable_page_count: int | None


async def summarize_document_readings(
    engine_monitor: OcrEngineMonitor, pages: Sequence[PageRecord]
) -> DocumentReadings:
    current_engine = await read_current_engine(engine_monitor)
    selection = select_pages_to_reread(pages, current_engine, includes_kept=False)
    return DocumentReadings(
        summary=summarize_readings([page.reading_engine for page in pages], current_engine),
        rereadable_page_count=None if selection is None else selection.pages.page_count,
    )
