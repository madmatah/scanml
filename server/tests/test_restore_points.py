"""A restore point's rules, on plain values."""

from __future__ import annotations

from dataclasses import replace

import pytest

from scanmylib.domain.readings import EngineIdentity
from scanmylib.domain.records import KeptState, PageRecord
from scanmylib.domain.restore_points import RestorePointPage, capture_restore_point
from support import make_page_record

DOCUMENT_ID = "5f6e7d8c-9b0a-4c1d-8e2f-3a4b5c6d7e8f"
KEPT_PAGE_ID = "00000000-0000-4000-8000-000000000001"
QUEUED_PAGE_ID = "00000000-0000-4000-8000-000000000002"
READING_ID = "10000000-0000-4000-8000-000000000001"
KEPT_READING_ID = "10000000-0000-4000-8000-000000000002"
KEPT_AT = "2026-10-12T20:30:00+02:00"
MANUAL_NUMBER = 42
POSITION = 41.5
QUARTER_TURN_DEGREES = 90
KEPT_PAGE = replace(
    make_page_record(page_id=KEPT_PAGE_ID, document_id=DOCUMENT_ID, key="20261012-201501_00000001", status="done",
                     generation=1),
    reading_id=READING_ID,
    rotation=QUARTER_TURN_DEGREES,
    manual_number=MANUAL_NUMBER,
    excluded=True,
    position=POSITION,
    kept=KeptState(kept_at=KEPT_AT, reading_id=KEPT_READING_ID, engine=EngineIdentity("fake-ocr", "FakeOCR", "0")),
)  # fmt: skip
QUEUED_PAGE = make_page_record(
    page_id=QUEUED_PAGE_ID, document_id=DOCUMENT_ID, key="20261012-201502_00000002", status="queued", generation=1
)


class TestTheRestorePoints:
    class TestTheCaptureRestorePointFunction:
        class TestWhenTheBookHoldsAKeptPageAndAQueuedOne:
            @pytest.fixture
            def restore_point_pages(self) -> tuple[RestorePointPage, ...]:
                pages: list[PageRecord] = [KEPT_PAGE, QUEUED_PAGE]
                return capture_restore_point(pages)

            def test_should_keep_every_page_whatever_its_status_with_its_reading_and_what_its_owner_set(
                self, restore_point_pages: tuple[RestorePointPage, ...]
            ) -> None:
                assert restore_point_pages == (
                    RestorePointPage(
                        page_id=KEPT_PAGE_ID,
                        reading_id=READING_ID,
                        rotation=QUARTER_TURN_DEGREES,
                        manual_number=MANUAL_NUMBER,
                        is_excluded=True,
                        position=POSITION,
                        kept_at=KEPT_AT,
                        kept_reading_id=KEPT_READING_ID,
                    ),
                    RestorePointPage(
                        page_id=QUEUED_PAGE_ID,
                        reading_id=None,
                        rotation=0,
                        manual_number=None,
                        is_excluded=False,
                        position=None,
                        kept_at=None,
                        kept_reading_id=None,
                    ),
                )
