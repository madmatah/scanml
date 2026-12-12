"""The readings of a page, as its owner compares them: each with whether it is the page's current one, whether it was
imported from the output of an older library and whether it was made at the page's current rotation, the text and the
illustrations of any of them, which the store keeps, and the texts of one of them and of the current one, to compare."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass

from ..domain.pages import matches_page_rotation
from ..domain.records import Conflict, NotFound, PageRecord, ReadingRecord
from .catalog import ListedReading, PageReadingsCatalog
from .store import PageReadingsStore, ReadingAddress, StorePathRefused

_ILLUSTRATIONS_FOLDER = "images"


@dataclass(frozen=True)
class PageReading:
    reading: ReadingRecord
    is_current: bool
    is_imported: bool
    matches_page_rotation: bool


@dataclass(frozen=True)
class PageReadingText:
    page_reading: PageReading
    markdown: str


@dataclass(frozen=True)
class ComparedReadingTexts:
    current: PageReadingText
    picked: PageReadingText

    @property
    def is_same_reading(self) -> bool:
        return self.current.page_reading.reading.id == self.picked.page_reading.reading.id


class PageReadings:
    def __init__(self, catalog: PageReadingsCatalog, store: PageReadingsStore) -> None:
        self._catalog = catalog
        self._store = store

    def list_readings(self, page_id: str) -> list[PageReading]:
        page = self._require_page(page_id)
        return [_describe(page, listed) for listed in self._catalog.list_page_readings(page_id)]

    async def read_text(self, page_id: str, reading_id: str) -> PageReadingText:
        page = self._require_page(page_id)
        return await self._read_text(page, self._require_reading(page, reading_id))

    async def read_compared_texts(self, page_id: str, reading_id: str) -> ComparedReadingTexts:
        page = self._require_page(page_id)
        if page.reading_id is None:
            raise Conflict("the page has no current reading to compare with")
        listed_readings = self._catalog.list_page_readings(page.id)
        picked = await self._read_text(page, _find_reading(page, listed_readings, reading_id))
        if reading_id == page.reading_id:
            return ComparedReadingTexts(current=picked, picked=picked)
        current = await self._read_text(page, _find_reading(page, listed_readings, page.reading_id))
        return ComparedReadingTexts(current=current, picked=picked)

    async def _read_text(self, page: PageRecord, page_reading: PageReading) -> PageReadingText:
        address = ReadingAddress(page.document_id, page.id, page_reading.reading.id)
        try:
            markdown = await asyncio.to_thread(self._store.read_reading_markdown, address, page.key)
        except StorePathRefused:
            markdown = None
        if markdown is None:
            raise NotFound("the store lacks the text of this reading")
        return PageReadingText(page_reading, markdown)

    async def read_illustration(self, page_id: str, reading_id: str, name: str) -> bytes:
        page = self._require_page(page_id)
        reading = self._catalog.get_reading(reading_id)
        if reading is None or reading.page_id != page.id:
            raise NotFound("the page has no reading of this id")
        if f"{_ILLUSTRATIONS_FOLDER}/{name}" not in {file.path for file in reading.files}:
            raise NotFound("the reading records no illustration of this name")
        address = ReadingAddress(page.document_id, page.id, reading_id)
        try:
            illustration = await asyncio.to_thread(self._store.read_reading_illustration, address, page.key, name)
        except StorePathRefused:
            illustration = None
        if illustration is None:
            raise NotFound("the store lacks this illustration of the reading")
        return illustration

    def _require_page(self, page_id: str) -> PageRecord:
        page = self._catalog.get_page(page_id)
        if page is None:
            raise NotFound("page not found")
        return page

    def _require_reading(self, page: PageRecord, reading_id: str) -> PageReading:
        return _find_reading(page, self._catalog.list_page_readings(page.id), reading_id)


def _find_reading(page: PageRecord, listed_readings: Sequence[ListedReading], reading_id: str) -> PageReading:
    listed = next((listed for listed in listed_readings if listed.reading.id == reading_id), None)
    if listed is None:
        raise NotFound("the page has no reading of this id")
    return _describe(page, listed)


def _describe(page: PageRecord, listed: ListedReading) -> PageReading:
    return PageReading(
        reading=listed.reading,
        is_current=listed.reading.id == page.reading_id,
        is_imported=listed.is_imported,
        matches_page_rotation=matches_page_rotation(listed.reading.rotation, page.rotation),
    )
