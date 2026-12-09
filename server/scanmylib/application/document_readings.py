"""How many pages of a document each engine read, against the one that reads now."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

from ..domain.readings import EngineIdentity, ReadingsSummary, summarize_readings
from ..domain.records import PageRecord
from .ocr_engine import OcrEngineMonitor

#: The monitor bounds each wait on the sandbox, not their sum: a health that answers slowly would otherwise hold the
#: book's answer, after an order change is already saved, for as long as it trickles in.
CURRENT_ENGINE_DEADLINE_SECONDS = 3.0


async def _read_current_engine(engine_monitor: OcrEngineMonitor) -> EngineIdentity | None:
    try:
        async with asyncio.timeout(CURRENT_ENGINE_DEADLINE_SECONDS):
            engine_status = await engine_monitor.read_status()
    except TimeoutError:
        return None
    return engine_status.identity


async def summarize_document_readings(engine_monitor: OcrEngineMonitor, pages: Sequence[PageRecord]) -> ReadingsSummary:
    current_engine = await _read_current_engine(engine_monitor)
    return summarize_readings([page.reading_engine for page in pages], current_engine)
