"""The sync of a directory (adapters/filesystem/directory_sync.py): what it tolerates of a filesystem, and what it does
not."""

from __future__ import annotations

import errno
import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import pytest

from scanmylib.adapters.filesystem.directory_sync import sync_directory
from support import fail_directory_syncs


class ToleratedSync(NamedTuple):
    directory: Path
    warnings: list[str]


class TestTheDirectorySync:
    class TestTheSyncDirectoryFunction:
        class TestWhenTheFilesystemSyncsDirectories:
            @pytest.fixture
            def warnings(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> list[str]:
                with caplog.at_level(logging.WARNING):
                    sync_directory(tmp_path)
                return [record.getMessage() for record in caplog.records]

            def test_should_warn_of_nothing(self, warnings: list[str]) -> None:
                assert warnings == []

        class TestWhenTheFilesystemCannotSyncADirectory:
            @pytest.fixture(params=[errno.EINVAL, errno.ENOTSUP], ids=["an invalid argument", "not supported"])
            def tolerated_sync(
                self,
                request: pytest.FixtureRequest,
                tmp_path: Path,
                monkeypatch: pytest.MonkeyPatch,
                caplog: pytest.LogCaptureFixture,
            ) -> ToleratedSync:
                fail_directory_syncs(monkeypatch, request.param)
                with caplog.at_level(logging.WARNING):
                    sync_directory(tmp_path)
                return ToleratedSync(tmp_path, [record.getMessage() for record in caplog.records])

            def test_should_go_on_with_a_warning_that_names_the_directory_so_that_a_write_does_not_fail_there(
                self, tolerated_sync: ToleratedSync
            ) -> None:
                warnings = tolerated_sync.warnings
                assert [str(tolerated_sync.directory) in warning for warning in warnings] == [True]

        class TestWhenTheSyncFailsForAnotherReason:
            @pytest.fixture
            def sync_the_directory(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
                fail_directory_syncs(monkeypatch, errno.EIO)
                return lambda: sync_directory(tmp_path)

            def test_should_raise_the_error_since_the_names_may_not_survive_a_power_loss(
                self, sync_the_directory: Callable[[], None]
            ) -> None:
                with pytest.raises(OSError, match=os.strerror(errno.EIO)):
                    sync_the_directory()
