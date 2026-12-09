"""The timestamps: moments written as text, in ISO 8601 and in the names of page keys and folders."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from scanmylib.domain.timestamps import compact, is_iso, iso

MOMENT = datetime(2026, 10, 12, 20, 15, 30, 123456, tzinfo=timezone(timedelta(hours=2)))
TEXTS_IN_ANOTHER_FORM = {
    "without its offset": "2026-10-12T20:15:30",
    "with its microseconds": "2026-10-12T20:15:30.123456+02:00",
    "with a space for the T": "2026-10-12 20:15:30+02:00",
    "with Z for its offset": "2026-10-12T18:15:30Z",
    "with a compact offset": "2026-10-12T20:15:30+0200",
    "with a line end and more after it": "2026-10-12T20:15:30+02:00\nupdated: never",
    "that is no moment": "yesterday",
}


class TestTheTimestamps:
    class TestTheIsoFunction:
        class TestWhenTheMomentHasMicrosecondsAndAnOffset:
            @pytest.fixture
            def text(self) -> str:
                return iso(MOMENT)

            def test_should_write_it_to_the_second_with_its_offset(self, text: str) -> None:
                assert text == "2026-10-12T20:15:30+02:00"

    class TestTheIsIsoFunction:
        class TestWhenTheTextIsTheOneThatIsoWrites:
            @pytest.fixture
            def is_in_the_api_s_form(self) -> bool:
                return is_iso(iso(MOMENT))

            def test_should_take_it(self, is_in_the_api_s_form: bool) -> None:
                assert is_in_the_api_s_form

        class TestWhenTheTextIsInAnotherForm:
            @pytest.fixture(params=list(TEXTS_IN_ANOTHER_FORM.values()), ids=list(TEXTS_IN_ANOTHER_FORM))
            def is_in_the_api_s_form(self, request: pytest.FixtureRequest) -> bool:
                return is_iso(request.param)

            def test_should_refuse_it_so_that_no_other_text_reaches_an_output_as_a_moment(
                self, is_in_the_api_s_form: bool
            ) -> None:
                assert not is_in_the_api_s_form

    class TestTheCompactFunction:
        class TestWhenTheMomentHasAnOffset:
            @pytest.fixture
            def text(self) -> str:
                return compact(MOMENT)

            def test_should_write_its_date_and_time_in_its_own_offset(self, text: str) -> None:
                assert text == "20261012-201530"
