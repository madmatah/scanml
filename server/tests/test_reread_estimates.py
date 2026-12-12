"""A re-read's estimates, on plain values."""

from __future__ import annotations

import pytest

from scanmylib.domain.reread_estimates import (
    PageCostEstimate,
    ReadingCost,
    RereadCost,
    estimate_page_cost,
    estimate_reread_cost,
    estimate_seconds_left,
)

TYPICAL_SECONDS = (2.2, 2.4, 2.6)
#: A reading that waited for the engine to load on demand.
LOADING_SECONDS = 95.0
#: Reading times that the sandbox may report, which it only checks to be finite.
UNRECORDED_SECONDS = (0.0, -1.0)
#: Reading times above an hour a page, which the sandbox may report too, the last one large enough to overflow a sum.
IMPLAUSIBLE_SECONDS = (3600.5, 1e308)
THREE_READINGS_SECONDS = (TYPICAL_SECONDS[0], LOADING_SECONDS, TYPICAL_SECONDS[1])
READING_SIZES_BYTES = (140_000, 150_000, 160_000, 158_000)
MEAN_READING_SIZE_BYTES = 152_000
PAGE_COUNT = 212
CURRENT_READING_SIZES_BYTES = (120_000, 130_000, 125_000)
KNOWN_PAGE_COST = PageCostEstimate(seconds_per_page=2.4, bytes_per_page=146_500.3)
UNKNOWN_PAGE_COST = PageCostEstimate(seconds_per_page=None, bytes_per_page=None)
LAUNCH_SECONDS_PER_PAGE = 2.4
REREAD_SECONDS = (3.0, 3.4, 3.2)
REREAD_MEDIAN_SECONDS = 3.2
PENDING_PAGE_COUNT = 125


class TestTheRereadEstimates:
    class TestTheEstimatePageCostFunction:
        class TestWhenTheEngineMadeAFewReadings:
            @pytest.fixture
            def page_cost(self) -> PageCostEstimate:
                return estimate_page_cost(
                    [
                        ReadingCost(duration_seconds=duration_seconds, size_bytes=size_bytes)
                        for duration_seconds, size_bytes in zip(
                            (*TYPICAL_SECONDS, LOADING_SECONDS), READING_SIZES_BYTES, strict=True
                        )
                    ]
                )

            def test_should_give_the_median_of_their_durations_so_that_one_that_waited_for_the_engine_counts_little(
                self, page_cost: PageCostEstimate
            ) -> None:
                assert page_cost.seconds_per_page == pytest.approx(2.5)

            def test_should_give_the_mean_size_of_their_files(self, page_cost: PageCostEstimate) -> None:
                assert page_cost.bytes_per_page == pytest.approx(MEAN_READING_SIZE_BYTES)

        class TestWhenTheEngineMadeAnOddNumberOfReadings:
            @pytest.fixture
            def page_cost(self) -> PageCostEstimate:
                return estimate_page_cost(
                    [
                        ReadingCost(duration_seconds=duration_seconds, size_bytes=size_bytes)
                        for duration_seconds, size_bytes in zip(
                            THREE_READINGS_SECONDS, READING_SIZES_BYTES[:3], strict=True
                        )
                    ]
                )

            def test_should_give_the_duration_in_the_middle(self, page_cost: PageCostEstimate) -> None:
                assert page_cost.seconds_per_page == pytest.approx(TYPICAL_SECONDS[1])

        class TestWhenTheEngineMadeFewerThanThreeReadings:
            @pytest.fixture
            def page_cost(self) -> PageCostEstimate:
                return estimate_page_cost(
                    [
                        ReadingCost(duration_seconds=duration_seconds, size_bytes=size_bytes)
                        for duration_seconds, size_bytes in zip(
                            TYPICAL_SECONDS[:2], READING_SIZES_BYTES[:2], strict=True
                        )
                    ]
                )

            def test_should_give_neither_the_seconds_nor_the_size_of_a_page(self, page_cost: PageCostEstimate) -> None:
                assert page_cost == UNKNOWN_PAGE_COST

        class TestWhenOnlyTwoOfItsReadingsRecordedTheirDuration:
            @pytest.fixture
            def page_cost(self) -> PageCostEstimate:
                return estimate_page_cost(
                    [
                        ReadingCost(duration_seconds=TYPICAL_SECONDS[0], size_bytes=READING_SIZES_BYTES[0]),
                        ReadingCost(duration_seconds=TYPICAL_SECONDS[1], size_bytes=READING_SIZES_BYTES[1]),
                        ReadingCost(duration_seconds=None, size_bytes=READING_SIZES_BYTES[2]),
                    ]
                )

            def test_should_give_the_seconds_of_a_page_as_unknown(self, page_cost: PageCostEstimate) -> None:
                assert page_cost.seconds_per_page is None

            def test_should_still_give_the_mean_size_of_their_files(self, page_cost: PageCostEstimate) -> None:
                assert page_cost.bytes_per_page == pytest.approx(sum(READING_SIZES_BYTES[:3]) / 3)

        class TestWhenSomeOfItsReadingsReportedADurationOfZeroOrLess:
            @pytest.fixture
            def page_cost(self) -> PageCostEstimate:
                return estimate_page_cost(
                    [
                        ReadingCost(duration_seconds=duration_seconds, size_bytes=READING_SIZES_BYTES[0])
                        for duration_seconds in (*TYPICAL_SECONDS, *UNRECORDED_SECONDS)
                    ]
                )

            def test_should_leave_them_out_of_the_median_as_durations_never_recorded(
                self, page_cost: PageCostEstimate
            ) -> None:
                assert page_cost.seconds_per_page == pytest.approx(TYPICAL_SECONDS[1])

        class TestWhenOnlyTwoOfItsReadingsReportedADurationAboveZero:
            @pytest.fixture
            def page_cost(self) -> PageCostEstimate:
                return estimate_page_cost(
                    [
                        ReadingCost(duration_seconds=duration_seconds, size_bytes=READING_SIZES_BYTES[0])
                        for duration_seconds in (*TYPICAL_SECONDS[:2], *UNRECORDED_SECONDS)
                    ]
                )

            def test_should_give_the_seconds_of_a_page_as_unknown_so_that_no_time_is_zero_or_negative(
                self, page_cost: PageCostEstimate
            ) -> None:
                assert page_cost.seconds_per_page is None

        class TestWhenSomeOfItsReadingsReportedADurationAboveAnHour:
            @pytest.fixture
            def page_cost(self) -> PageCostEstimate:
                return estimate_page_cost(
                    [
                        ReadingCost(duration_seconds=duration_seconds, size_bytes=READING_SIZES_BYTES[0])
                        for duration_seconds in (*TYPICAL_SECONDS, *IMPLAUSIBLE_SECONDS)
                    ]
                )

            def test_should_leave_them_out_of_the_median_as_durations_never_recorded(
                self, page_cost: PageCostEstimate
            ) -> None:
                assert page_cost.seconds_per_page == pytest.approx(TYPICAL_SECONDS[1])

        class TestWhenOnlyTwoOfItsReadingsReportedADurationOfAnHourOrLess:
            @pytest.fixture
            def page_cost(self) -> PageCostEstimate:
                return estimate_page_cost(
                    [
                        ReadingCost(duration_seconds=duration_seconds, size_bytes=READING_SIZES_BYTES[0])
                        for duration_seconds in (*TYPICAL_SECONDS[:2], *IMPLAUSIBLE_SECONDS)
                    ]
                )

            def test_should_give_the_seconds_of_a_page_as_unknown_as_with_durations_never_recorded(
                self, page_cost: PageCostEstimate
            ) -> None:
                assert page_cost.seconds_per_page is None

    class TestTheEstimateRereadCostFunction:
        class TestWhenTheCostOfAPageIsKnown:
            @pytest.fixture
            def reread_cost(self) -> RereadCost:
                return estimate_reread_cost(KNOWN_PAGE_COST, PAGE_COUNT, CURRENT_READING_SIZES_BYTES)

            def test_should_give_the_seconds_of_a_page_times_the_pages(self, reread_cost: RereadCost) -> None:
                assert reread_cost.estimated_seconds == pytest.approx(508.8)

            def test_should_give_the_mean_size_of_a_reading_times_the_pages_rounded_to_the_byte(
                self, reread_cost: RereadCost
            ) -> None:
                assert reread_cost.added_bytes == 31_058_064

        class TestWhenTheCostOfAPageIsUnknown:
            @pytest.fixture
            def reread_cost(self) -> RereadCost:
                return estimate_reread_cost(
                    UNKNOWN_PAGE_COST, len(CURRENT_READING_SIZES_BYTES), CURRENT_READING_SIZES_BYTES
                )

            def test_should_give_the_time_as_unknown(self, reread_cost: RereadCost) -> None:
                assert reread_cost.estimated_seconds is None

            def test_should_give_the_size_of_the_pages_current_readings_which_a_new_reading_roughly_repeats(
                self, reread_cost: RereadCost
            ) -> None:
                assert reread_cost.added_bytes == sum(CURRENT_READING_SIZES_BYTES)

    class TestTheEstimateSecondsLeftFunction:
        class TestWhenTheReReadHasLandedFewerThanThreeReadings:
            @pytest.fixture
            def seconds_left(self) -> float | None:
                return estimate_seconds_left(LAUNCH_SECONDS_PER_PAGE, REREAD_SECONDS[:2], PENDING_PAGE_COUNT)

            def test_should_give_the_seconds_a_page_that_the_launch_estimated_times_the_pages_left(
                self, seconds_left: float | None
            ) -> None:
                assert seconds_left == pytest.approx(LAUNCH_SECONDS_PER_PAGE * PENDING_PAGE_COUNT)

        class TestWhenTheReReadHasLandedThreeReadings:
            @pytest.fixture
            def seconds_left(self) -> float | None:
                return estimate_seconds_left(LAUNCH_SECONDS_PER_PAGE, REREAD_SECONDS, PENDING_PAGE_COUNT)

            def test_should_give_their_median_times_the_pages_left_in_place_of_the_launch_s_figure(
                self, seconds_left: float | None
            ) -> None:
                assert seconds_left == pytest.approx(REREAD_MEDIAN_SECONDS * PENDING_PAGE_COUNT)

        class TestWhenTheLaunchDidNotKnowTheSecondsOfAPageAndTheReReadHasLandedThreeReadings:
            @pytest.fixture
            def seconds_left(self) -> float | None:
                return estimate_seconds_left(None, REREAD_SECONDS, PENDING_PAGE_COUNT)

            def test_should_give_their_median_times_the_pages_left(self, seconds_left: float | None) -> None:
                assert seconds_left == pytest.approx(REREAD_MEDIAN_SECONDS * PENDING_PAGE_COUNT)

        class TestWhenOnlyTwoOfTheReReadSReadingsRecordedTheirDuration:
            @pytest.fixture
            def seconds_left(self) -> float | None:
                return estimate_seconds_left(LAUNCH_SECONDS_PER_PAGE, (*REREAD_SECONDS[:2], None), PENDING_PAGE_COUNT)

            def test_should_keep_the_launch_s_figure(self, seconds_left: float | None) -> None:
                assert seconds_left == pytest.approx(LAUNCH_SECONDS_PER_PAGE * PENDING_PAGE_COUNT)

        class TestWhenAReadingOfTheReReadReportedADurationOfZeroOrLess:
            @pytest.fixture
            def seconds_left(self) -> float | None:
                return estimate_seconds_left(
                    LAUNCH_SECONDS_PER_PAGE, (*REREAD_SECONDS[:2], UNRECORDED_SECONDS[0]), PENDING_PAGE_COUNT
                )

            def test_should_keep_the_launch_s_figure_as_for_a_duration_never_recorded(
                self, seconds_left: float | None
            ) -> None:
                assert seconds_left == pytest.approx(LAUNCH_SECONDS_PER_PAGE * PENDING_PAGE_COUNT)

        class TestWhenTheReReadSReadingsReportedDurationsAboveAnHour:
            @pytest.fixture
            def seconds_left(self) -> float | None:
                return estimate_seconds_left(
                    LAUNCH_SECONDS_PER_PAGE, (*IMPLAUSIBLE_SECONDS, IMPLAUSIBLE_SECONDS[-1]), PENDING_PAGE_COUNT
                )

            def test_should_keep_the_launch_s_figure_so_that_the_time_left_never_overflows(
                self, seconds_left: float | None
            ) -> None:
                assert seconds_left == pytest.approx(LAUNCH_SECONDS_PER_PAGE * PENDING_PAGE_COUNT)

        class TestWhenNeitherTheLaunchNorTheReReadSReadingsTellTheSecondsOfAPage:
            @pytest.fixture
            def seconds_left(self) -> float | None:
                return estimate_seconds_left(None, REREAD_SECONDS[:2], PENDING_PAGE_COUNT)

            def test_should_give_the_time_left_as_unknown(self, seconds_left: float | None) -> None:
                assert seconds_left is None
