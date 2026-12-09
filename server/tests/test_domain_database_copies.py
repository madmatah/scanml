"""The rules of the database's copies (domain/database_copies.py)."""

from __future__ import annotations

import pytest

from scanmylib.domain.database_copies import is_copy_due

REVISION = 41
LATER_REVISION = 42


class TestTheDatabaseCopies:
    class TestTheIsCopyDueFunction:
        class TestWhenNoCopyWasTakenYet:
            @pytest.fixture
            def is_due(self) -> bool:
                return is_copy_due(None, REVISION)

            def test_should_be_due_so_that_what_a_crash_left_uncopied_is_copied(self, is_due: bool) -> None:
                assert is_due

        class TestWhenTheDatabaseWasWrittenSinceTheLastCopy:
            @pytest.fixture
            def is_due(self) -> bool:
                return is_copy_due(REVISION, LATER_REVISION)

            def test_should_be_due(self, is_due: bool) -> None:
                assert is_due

        class TestWhenTheDatabaseWasNotWrittenSinceTheLastCopy:
            @pytest.fixture
            def is_due(self) -> bool:
                return is_copy_due(REVISION, REVISION)

            def test_should_not_be_due_so_that_a_sync_tool_has_nothing_to_upload(self, is_due: bool) -> None:
                assert not is_due
