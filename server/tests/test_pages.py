"""A page's rules, on plain values."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

import pytest

from scanmylib.domain.pages import (
    AttemptOutcome,
    choose_reading_settings,
    conclude_failed_attempt,
    conclude_released_attempt,
    date_ocr_output,
    find_reading_choice_refusal,
    is_claim_current,
    is_page_as_seen,
    matches_page_rotation,
    propose_page_keys,
    recall_rotation_of_ocr_output,
    should_detect_orientation,
    summarize_ocr,
)
from scanmylib.domain.records import (
    OcrSummary,
    PageClaim,
    PageRecord,
    ReadingSettings,
    RereadRequest,
    RereadState,
)
from support import make_page_record

OFFSET = timezone(timedelta(hours=2))
CAPTURED_AT = datetime(2026, 10, 12, 20, 15, 30, tzinfo=OFFSET)
FOUND_AT = datetime(2026, 12, 1, 9, 0, 0, tzinfo=OFFSET)
PAGE_ID = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
FAILURE_MESSAGE = "OCR failed: HTTP 500 (processing_failed: simulated failure)"
ENGINE = "PaddleOCR-VL-1.6"
MARKDOWN = "## Chapter 1\n\nThe carpenter measures twice.\n"
MARKDOWN_CHARACTER_COUNT = 44
IMAGE_COUNT = 2
DURATION_SECONDS = 12.3456
FINISHED_AT = datetime(2026, 10, 12, 20, 15, 30, 123456, tzinfo=OFFSET)
RELEASED_ATTEMPT_COUNT = 2
DOCUMENT_ID = "5f6e7d8c-9b0a-4c1d-8e2f-3a4b5c6d7e8f"
PAGE_KEY = "20261012-201530_0a1b2c3d"
CLAIMED_GENERATION = 4
LATER_GENERATION = 5
MAX_SIDE_PIXELS = 4096
QUARTER_TURN_DEGREES = 90
PAGE_NUMBER = 42
READING_ID = "7b000000-0000-4000-8000-000000000001"
OTHER_READING_ID = "7b000000-0000-4000-8000-000000000002"


def make_page(*, status: str, generation: int, reread: RereadRequest | None = None) -> PageRecord:
    return make_page_record(
        page_id=PAGE_ID, document_id=DOCUMENT_ID, key=PAGE_KEY, status=status, generation=generation, reread=reread
    )


READING_CLAIM = PageClaim(
    page_id=PAGE_ID,
    document_id=DOCUMENT_ID,
    generation=CLAIMED_GENERATION,
    attempts=0,
    key=PAGE_KEY,
    slug="example-book",
    scan_ext="jpg",
    rotation=0,
    unwarp=False,
    is_reread=False,
)
REREAD_CLAIM = replace(READING_CLAIM, is_reread=True)
REREAD_BEING_READ = RereadRequest(RereadState.READING, None)


@dataclass(frozen=True)
class FailedAttempt:
    previous_attempt_count: int
    is_retryable: bool
    expected_outcome: AttemptOutcome


@dataclass(frozen=True)
class ConcludedAttempt:
    attempt: FailedAttempt
    outcome: AttemptOutcome


class TestThePages:
    class TestTheProposePageKeysFunction:
        class TestWhenAPageIsCaptured:
            @pytest.fixture
            def keys(self) -> tuple[str, ...]:
                return propose_page_keys(CAPTURED_AT, PAGE_ID)

            def test_should_name_it_after_its_capture_time_then_a_longer_and_longer_prefix_of_its_id(
                self, keys: tuple[str, ...]
            ) -> None:
                assert keys == (
                    "20261012-201530_0a1b2c3d",
                    "20261012-201530_0a1b2c3d4e5f",
                    "20261012-201530_0a1b2c3d4e5f4a6b",
                    "20261012-201530_0a1b2c3d4e5f4a6b8c7d9e0f1a2b3c4d",
                )

    class TestTheConcludeFailedAttemptFunction:
        class TestWhenAnAttemptFails:
            @pytest.fixture(
                params=[
                    FailedAttempt(0, True, AttemptOutcome("queued", 1, None)),
                    FailedAttempt(2, True, AttemptOutcome("queued", 3, None)),
                    FailedAttempt(3, True, AttemptOutcome("error", 4, FAILURE_MESSAGE)),
                    FailedAttempt(0, False, AttemptOutcome("error", 1, FAILURE_MESSAGE)),
                ],
                ids=[
                    "a-first-failure-that-may-be-retried",
                    "the-last-retry-allowed",
                    "a-failure-past-the-retries",
                    "a-failure-that-retrying-cannot-help",
                ],
            )
            def concluded(self, request: pytest.FixtureRequest) -> ConcludedAttempt:
                attempt: FailedAttempt = request.param
                outcome = conclude_failed_attempt(
                    attempt.previous_attempt_count, FAILURE_MESSAGE, is_retryable=attempt.is_retryable
                )
                return ConcludedAttempt(attempt, outcome)

            def test_should_count_it_and_queue_the_page_again_only_while_retries_remain(
                self, concluded: ConcludedAttempt
            ) -> None:
                assert concluded.outcome == concluded.attempt.expected_outcome

    class TestTheConcludeReleasedAttemptFunction:
        class TestWhenTheSandboxCouldNotTakeThePage:
            @pytest.fixture
            def outcome(self) -> AttemptOutcome:
                return conclude_released_attempt(RELEASED_ATTEMPT_COUNT)

            def test_should_queue_the_page_again_without_counting_the_attempt(self, outcome: AttemptOutcome) -> None:
                assert outcome == AttemptOutcome("queued", RELEASED_ATTEMPT_COUNT, None)

    class TestTheIsClaimCurrentFunction:
        class TestWhenTheClaimIsForAReading:
            class TestWhenThePageIsStillBeingReadUnderTheClaimsGeneration:
                @pytest.fixture
                def is_current(self) -> bool:
                    page = make_page(status="processing", generation=CLAIMED_GENERATION)
                    return is_claim_current(READING_CLAIM, page)

                def test_should_keep_the_claim_current_so_that_its_reading_is_recorded(self, is_current: bool) -> None:
                    assert is_current is True

            class TestWhenThePageChangedSinceItWasClaimed:
                @pytest.fixture
                def is_current(self) -> bool:
                    page = make_page(status="processing", generation=LATER_GENERATION)
                    return is_claim_current(READING_CLAIM, page)

                def test_should_no_longer_hold_the_claim_so_that_a_reading_of_its_earlier_state_is_dropped(
                    self, is_current: bool
                ) -> None:
                    assert is_current is False

            class TestWhenThePageIsNoLongerBeingRead:
                @pytest.fixture(
                    params=["queued", "done", "error"],
                    ids=["a page queued again", "a page read meanwhile", "a page whose reading failed"],
                )
                def is_current(self, request: pytest.FixtureRequest) -> bool:
                    page = make_page(status=request.param, generation=CLAIMED_GENERATION)
                    return is_claim_current(READING_CLAIM, page)

                def test_should_no_longer_hold_the_claim(self, is_current: bool) -> None:
                    assert is_current is False

        class TestWhenTheClaimIsForAReread:
            class TestWhenThePageIsReadUnderTheClaimsGenerationAndItsRequestIsBeingRead:
                @pytest.fixture
                def is_current(self) -> bool:
                    page = make_page(status="done", generation=CLAIMED_GENERATION, reread=REREAD_BEING_READ)
                    return is_claim_current(REREAD_CLAIM, page)

                def test_should_keep_the_claim_current_so_that_its_reading_becomes_the_page_s(
                    self, is_current: bool
                ) -> None:
                    assert is_current is True

            class TestWhenThePageChangedSinceItWasClaimed:
                @pytest.fixture
                def is_current(self) -> bool:
                    page = make_page(status="done", generation=LATER_GENERATION, reread=REREAD_BEING_READ)
                    return is_claim_current(REREAD_CLAIM, page)

                def test_should_no_longer_hold_the_claim_so_that_a_reading_of_its_earlier_state_is_dropped(
                    self, is_current: bool
                ) -> None:
                    assert is_current is False

            class TestWhenItsRequestIsNoLongerBeingRead:
                @pytest.fixture(
                    params=[
                        RereadRequest(RereadState.WAITING, None),
                        RereadRequest(RereadState.FAILED, FAILURE_MESSAGE),
                    ],
                    ids=["a request waiting again", "a request whose re-read failed"],
                )
                def is_current(self, request: pytest.FixtureRequest) -> bool:
                    page = make_page(status="done", generation=CLAIMED_GENERATION, reread=request.param)
                    return is_claim_current(REREAD_CLAIM, page)

                def test_should_no_longer_hold_the_claim(self, is_current: bool) -> None:
                    assert is_current is False

            class TestWhenThePageHasNoRequestAnyMore:
                @pytest.fixture
                def is_current(self) -> bool:
                    page = make_page(status="done", generation=CLAIMED_GENERATION)
                    return is_claim_current(REREAD_CLAIM, page)

                def test_should_no_longer_hold_the_claim_so_that_a_re_read_already_landed_lands_once(
                    self, is_current: bool
                ) -> None:
                    assert is_current is False

            class TestWhenThePageIsNoLongerRead:
                @pytest.fixture(
                    params=["queued", "processing", "error"],
                    ids=["a page queued again", "a page being read", "a page whose reading failed"],
                )
                def is_current(self, request: pytest.FixtureRequest) -> bool:
                    page = make_page(status=request.param, generation=CLAIMED_GENERATION, reread=REREAD_BEING_READ)
                    return is_claim_current(REREAD_CLAIM, page)

                def test_should_no_longer_hold_the_claim(self, is_current: bool) -> None:
                    assert is_current is False

    class TestTheSummarizeOcrFunction:
        class TestWhenAPageIsRead:
            @pytest.fixture
            def summary(self) -> OcrSummary:
                return summarize_ocr(
                    engine=ENGINE,
                    markdown=MARKDOWN,
                    image_count=IMAGE_COUNT,
                    duration_seconds=DURATION_SECONDS,
                    finished_at=FINISHED_AT,
                )

            def test_should_name_the_engine_in_lowercase_and_keep_its_model_name(self, summary: OcrSummary) -> None:
                assert (summary["engine"], summary["model"]) == ("paddleocr-vl-1.6", ENGINE)

            def test_should_round_its_duration_to_hundredths_of_a_second(self, summary: OcrSummary) -> None:
                assert summary["duration_s"] == pytest.approx(12.35)

            def test_should_date_it_to_the_second_in_its_offset(self, summary: OcrSummary) -> None:
                assert summary["at"] == "2026-10-12T20:15:30+02:00"

            def test_should_count_its_images_and_the_characters_of_its_markdown(self, summary: OcrSummary) -> None:
                assert (summary["images"], summary["chars"]) == (IMAGE_COUNT, MARKDOWN_CHARACTER_COUNT)

    class TestTheShouldDetectOrientationFunction:
        class TestWhenThePageIsAsScanned:
            @pytest.fixture
            def is_detected(self) -> bool:
                return should_detect_orientation(0)

            def test_should_let_the_sandbox_detect_its_orientation(self, is_detected: bool) -> None:
                assert is_detected is True

        class TestWhenTheUserTurnedIt:
            @pytest.fixture(params=[90, 180, 270], ids=["a-quarter-turn", "a-half-turn", "three-quarters-of-a-turn"])
            def is_detected(self, request: pytest.FixtureRequest) -> bool:
                return should_detect_orientation(request.param)

            def test_should_not_let_the_sandbox_detect_it_so_that_it_never_undoes_a_rotation_the_user_chose(
                self, is_detected: bool
            ) -> None:
                assert is_detected is False

    class TestTheChooseReadingSettingsFunction:
        class TestWhenThePageIsAsScannedInADocumentWhoseCurvedPagesAreFlattened:
            @pytest.fixture
            def settings(self) -> ReadingSettings:
                return choose_reading_settings(replace(READING_CLAIM, rotation=0, unwarp=True), MAX_SIDE_PIXELS)

            def test_should_ask_to_flatten_it_detect_its_orientation_and_bound_its_image_by_the_api_s_limit(
                self, settings: ReadingSettings
            ) -> None:
                assert settings == ReadingSettings(
                    should_unwarp=True, should_detect_orientation=True, max_side_pixels=MAX_SIDE_PIXELS
                )

        class TestWhenTheUserTurnedThePageOfADocumentWhoseCurvedPagesAreLeftAsTheyAre:
            @pytest.fixture
            def settings(self) -> ReadingSettings:
                claim = replace(READING_CLAIM, rotation=QUARTER_TURN_DEGREES, unwarp=False)
                return choose_reading_settings(claim, MAX_SIDE_PIXELS)

            def test_should_ask_neither_to_flatten_it_nor_to_detect_its_orientation(
                self, settings: ReadingSettings
            ) -> None:
                assert (settings.should_unwarp, settings.should_detect_orientation) == (False, False)

    class TestTheMatchesPageRotationFunction:
        class TestWhenTheReadingWasMadeAtTheRotationOfThePage:
            @pytest.fixture
            def is_matching(self) -> bool:
                return matches_page_rotation(QUARTER_TURN_DEGREES, QUARTER_TURN_DEGREES)

            def test_should_say_that_it_matches(self, is_matching: bool) -> None:
                assert is_matching is True

        class TestWhenTheReadingWasMadeAtAnotherRotation:
            @pytest.fixture
            def is_matching(self) -> bool:
                return matches_page_rotation(0, QUARTER_TURN_DEGREES)

            def test_should_say_that_it_does_not(self, is_matching: bool) -> None:
                assert is_matching is False

        class TestWhenTheRotationOfTheReadingIsUnknown:
            @pytest.fixture
            def is_matching(self) -> bool:
                return matches_page_rotation(None, 0)

            def test_should_say_that_it_does_not_since_it_may_have_been_made_at_any_rotation(
                self, is_matching: bool
            ) -> None:
                assert is_matching is False

    class TestTheFindReadingChoiceRefusalFunction:
        class TestWhenThePageIsReadAndTheReadingWasMadeAtItsRotation:
            @pytest.fixture
            def refusal(self) -> str | None:
                page = make_page(status="done", generation=CLAIMED_GENERATION)
                return find_reading_choice_refusal(page, page.rotation)

            def test_should_find_none_so_that_the_owner_may_choose_it(self, refusal: str | None) -> None:
                assert refusal is None

        class TestWhenThePageIsBeingRead:
            @pytest.fixture(params=["queued", "processing"], ids=["a page queued", "a page under way"])
            def refusal(self, request: pytest.FixtureRequest) -> str | None:
                page = make_page(status=request.param, generation=CLAIMED_GENERATION)
                return find_reading_choice_refusal(page, page.rotation)

            def test_should_refuse_the_choice_since_the_reading_under_way_would_replace_it(
                self, refusal: str | None
            ) -> None:
                assert refusal == "the page is being read"

        class TestWhenThePageLastReadingFailed:
            @pytest.fixture
            def refusal(self) -> str | None:
                page = make_page(status="error", generation=CLAIMED_GENERATION)
                return find_reading_choice_refusal(page, page.rotation)

            def test_should_refuse_the_choice_since_the_page_is_not_read(self, refusal: str | None) -> None:
                assert refusal == "the page is not read: its last reading failed"

        class TestWhenTheReadingWasMadeAtAnotherRotationOrAnUnknownOne:
            @pytest.fixture(params=[QUARTER_TURN_DEGREES, None], ids=["another rotation", "an unknown rotation"])
            def refusal(self, request: pytest.FixtureRequest) -> str | None:
                page = make_page(status="done", generation=CLAIMED_GENERATION)
                return find_reading_choice_refusal(page, request.param)

            def test_should_refuse_the_choice_since_its_text_is_not_that_of_the_page_as_it_is_turned(
                self, refusal: str | None
            ) -> None:
                assert refusal == "the reading was made at another rotation of the page"

    class TestTheIsPageAsSeenFunction:
        class TestWhenNothingThatTheChoiceCheckedChanged:
            @pytest.fixture
            def is_as_seen(self) -> bool:
                page_as_seen = make_page(status="done", generation=CLAIMED_GENERATION)
                return is_page_as_seen(page_as_seen, replace(page_as_seen, excluded=True, manual_number=PAGE_NUMBER))

            def test_should_say_that_the_page_is_as_seen(self, is_as_seen: bool) -> None:
                assert is_as_seen is True

        class TestWhenThePageChanged:
            changes = (
                ("queued again", {"generation": LATER_GENERATION, "status": "queued"}),
                ("taken by the OCR loop", {"status": "processing"}),
                ("turned", {"rotation": QUARTER_TURN_DEGREES}),
                ("given another current reading", {"reading_id": OTHER_READING_ID}),
            )

            @pytest.fixture(params=[change for _, change in changes], ids=[name for name, _ in changes])
            def is_as_seen(self, request: pytest.FixtureRequest) -> bool:
                page_as_seen = replace(make_page(status="done", generation=CLAIMED_GENERATION), reading_id=READING_ID)
                return is_page_as_seen(page_as_seen, replace(page_as_seen, **request.param))

            def test_should_say_that_it_is_not_so_that_the_choice_records_nothing(self, is_as_seen: bool) -> None:
                assert is_as_seen is False

    class TestTheRecallRotationOfOcrOutputFunction:
        class TestWhenThePageIsRead:
            @pytest.fixture
            def rotation(self) -> int | None:
                return recall_rotation_of_ocr_output("done", 90)

            def test_should_recall_the_rotation_of_the_page(self, rotation: int | None) -> None:
                assert rotation == 90

        class TestWhenThePageWaitsToBeReadAgainOrFailed:
            @pytest.fixture(
                params=["queued", "error", "processing"],
                ids=["a page queued to be read again", "a page whose reading failed", "a page that is being read"],
            )
            def rotation(self, request: pytest.FixtureRequest) -> int | None:
                return recall_rotation_of_ocr_output(request.param, 90)

            def test_should_recall_none_since_its_output_may_be_that_of_an_earlier_rotation(
                self, rotation: int | None
            ) -> None:
                assert rotation is None

    class TestTheDateOcrOutputFunction:
        class TestWhenTheSummaryOfThePageGivesAMoment:
            @pytest.fixture
            def moment(self) -> datetime:
                summary = summarize_ocr(
                    engine=ENGINE,
                    markdown=MARKDOWN,
                    image_count=IMAGE_COUNT,
                    duration_seconds=1.0,
                    finished_at=CAPTURED_AT,
                )
                return date_ocr_output(summary, FOUND_AT)

            def test_should_date_the_output_at_that_moment(self, moment: datetime) -> None:
                assert moment == CAPTURED_AT

        class TestWhenThePageHasNoSummaryOrOneWhoseMomentDoesNotRead:
            @pytest.fixture(
                params=[None, {}, {"at": 20261012}, {"at": "last autumn"}, {"at": "2026-10-12T20:15:30"}],
                ids=["no summary", "no moment", "a number", "words", "a moment without its offset"],
            )
            def moment(self, request: pytest.FixtureRequest) -> datetime:
                return date_ocr_output(request.param, FOUND_AT)

            def test_should_date_the_output_at_the_moment_it_was_found(self, moment: datetime) -> None:
                assert moment == FOUND_AT
