"""The stop of the api (app.py): each of its steps runs even when one before it failed, so that the last copy of the
database is taken whatever failed, and the failure still stops the api with its error."""

from __future__ import annotations

import contextlib
import logging
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import NamedTuple

import pytest

from scanmylib.application.reconciliation import StoreReconciliation
from scanmylib.config import Settings
from scanmylib.devtools.fake_ocr import FakeOcrServer
from support import AUTH, build_client, capturing_the_database_copies_log, create_document, select_messages, wait_for

COPIES_DIR = ".database-copies"
TITLE = "Example Book"
CHANGED_TITLE = "Example Book, Revised Edition"
REFUSED_STOP = RuntimeError("the store's reconciliation cannot stop")
STOP_THE_RECONCILIATION = StoreReconciliation.aclose


async def stop_then_fail(reconciliation: StoreReconciliation) -> None:
    await STOP_THE_RECONCILIATION(reconciliation)
    raise REFUSED_STOP


def list_copies(library: Path) -> list[Path]:
    return sorted((library / COPIES_DIR).glob("scanmylib-*.db"))


def read_titles(copy: Path) -> list[str]:
    with closing(sqlite3.connect(f"file:{copy}?mode=ro", uri=True)) as connection:
        return [row[0] for row in connection.execute("SELECT title FROM documents ORDER BY title")]


def change_a_book_then_stop(settings: Settings) -> None:
    with build_client(settings) as client:
        wait_for(lambda: list_copies(settings.library_dir))
        document_id = create_document(client, TITLE)
        client.patch(f"/api/documents/{document_id}", json={"title": CHANGED_TITLE}, headers=AUTH).raise_for_status()


class FailedStop(NamedTuple):
    latest_copy: Path
    titles_of_the_latest_copy: list[str]
    infos: list[str]


class TestTheStopOfTheApi:
    class TestWhenAnEarlierStepThanTheLastCopyFails:
        @pytest.fixture
        def change_a_book_then_stop(
            self, settings: Settings, fake_ocr: FakeOcrServer, monkeypatch: pytest.MonkeyPatch
        ) -> Callable[[], object]:
            monkeypatch.setattr(StoreReconciliation, "aclose", stop_then_fail)
            return lambda: change_a_book_then_stop(settings)

        def test_should_still_stop_the_api_with_its_error(self, change_a_book_then_stop: Callable[[], object]) -> None:
            with pytest.raises(RuntimeError, match="the store's reconciliation cannot stop"):
                change_a_book_then_stop()

        class TestWhenTheStopHasFailed:
            @pytest.fixture
            def failed_stop(self, change_a_book_then_stop: Callable[[], object], settings: Settings) -> FailedStop:
                with capturing_the_database_copies_log() as records, contextlib.suppress(RuntimeError):
                    change_a_book_then_stop()
                latest_copy = list_copies(settings.library_dir)[-1]
                return FailedStop(latest_copy, read_titles(latest_copy), select_messages(records, logging.INFO))

            def test_should_still_take_the_last_copy_so_that_it_holds_every_change(
                self, failed_stop: FailedStop
            ) -> None:
                assert failed_stop.titles_of_the_latest_copy == [CHANGED_TITLE]

            def test_should_still_log_it_so_that_the_owner_sees_it_complete(self, failed_stop: FailedStop) -> None:
                assert failed_stop.infos == [
                    f"the database was copied into the library at the stop: {failed_stop.latest_copy}"
                ]
