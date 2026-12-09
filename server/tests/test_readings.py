"""A reading's rules, on plain values."""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import NamedTuple

import pytest

from scanmylib.domain.readings import (
    EngineIdentity,
    EngineReadings,
    FileIdentity,
    ReadingsSummary,
    build_reading_id,
    choose_folder_to_adopt,
    clean_detected_numbers,
    clean_engine_identifier,
    find_files_not_as_recorded,
    holds_whole_output,
    is_scan_as_recorded,
    read_engine_identity,
    summarize_readings,
)

MAX_IDENTIFIER_LENGTH = 64
MAX_DETECTED_NUMBER_LENGTH = 32
MAX_DETECTED_NUMBERS = 8
MORE_NUMBERS_THAN_A_PAGE_KEEPS = tuple(str(number) for number in range(1, MAX_DETECTED_NUMBERS + 3))
NUMBER_CUT_JUST_AFTER_A_SPACE = "4" * (MAX_DETECTED_NUMBER_LENGTH - 1) + " 2"
RANDOM_BYTES = bytes(range(0xF0, 0x100))
TOO_FEW_RANDOM_BYTES = RANDOM_BYTES[:15]
RAW_RESULT_PATH = "ocr/example-page.json"
MARKDOWN_PATH = "pages/example-page.md"
UNRECORDED_PATH = "images/example-page_1.jpg"
RECORDED_SIZES_BYTES = {RAW_RESULT_PATH: 310, MARKDOWN_PATH: 42}
RECORDED_SCAN_SIZE_BYTES = 2048
RAW_RESULT = FileIdentity(device=1, inode=11)
ILLUSTRATION = FileIdentity(device=1, inode=12)
PUBLISHED_FILES = {
    UNRECORDED_PATH: ILLUSTRATION,
    RAW_RESULT_PATH: RAW_RESULT,
    MARKDOWN_PATH: FileIdentity(device=1, inode=13),
}
WHOLE_FOLDER = "4a000000-0000-4000-8000-000000000000"
PARTIAL_FOLDER = "4b000000-0000-4000-8000-000000000000"
EMPTY_FOLDER = "4c000000-0000-4000-8000-000000000000"
OTHER_FOLDER = "4d000000-0000-4000-8000-000000000000"


class Cleanings[Cleaned](NamedTuple):
    cleaned_once: Cleaned
    cleaned_twice: Cleaned


class TestTheReadings:
    class TestTheCleanEngineIdentifierFunction:
        class TestWhenTheDeclaredValueIsAnIdentifier:
            @pytest.fixture
            def identifier(self) -> str | None:
                return clean_engine_identifier("Example-OCR_engine v1.6+cu126")

            def test_should_keep_it_as_it_is(self, identifier: str | None) -> None:
                assert identifier == "Example-OCR_engine v1.6+cu126"

        class TestWhenTheDeclaredValueHoldsMarkup:
            @pytest.fixture
            def identifier(self) -> str | None:
                return clean_engine_identifier("<img src=https://evil.example/p.png>")

            def test_should_keep_only_the_characters_of_an_identifier_since_it_goes_into_document_md(
                self, identifier: str | None
            ) -> None:
                assert identifier == "img srchttpsevil.examplep.png"

        class TestWhenTheDeclaredValueHoldsQuotesAndLineEnds:
            @pytest.fixture
            def identifier(self) -> str | None:
                return clean_engine_identifier('a"b\n---\nc')

            def test_should_keep_only_the_characters_of_an_identifier(self, identifier: str | None) -> None:
                assert identifier == "ab---c"

        class TestWhenTheDeclaredValueHoldsAnInvisibleCharacter:
            @pytest.fixture
            def identifier(self) -> str | None:
                return clean_engine_identifier("vllm\u202e")

            def test_should_strip_it(self, identifier: str | None) -> None:
                assert identifier == "vllm"

        class TestWhenTheDeclaredValueIsSurroundedBySpaces:
            @pytest.fixture
            def identifier(self) -> str | None:
                return clean_engine_identifier("  Example OCR  ")

            def test_should_trim_them(self, identifier: str | None) -> None:
                assert identifier == "Example OCR"

        class TestWhenTheDeclaredValueIsLongerThanAnIdentifierMayBe:
            @pytest.fixture
            def identifier(self) -> str | None:
                return clean_engine_identifier("x" * (MAX_IDENTIFIER_LENGTH + 1))

            def test_should_cut_it_to_64_characters(self, identifier: str | None) -> None:
                assert identifier == "x" * MAX_IDENTIFIER_LENGTH

        class TestWhenTheCutFallsJustAfterASpace:
            @pytest.fixture
            def identifier(self) -> str | None:
                return clean_engine_identifier("x" * (MAX_IDENTIFIER_LENGTH - 1) + " y")

            def test_should_leave_no_space_at_its_end(self, identifier: str | None) -> None:
                assert identifier == "x" * (MAX_IDENTIFIER_LENGTH - 1)

        class TestWhenTheIdentifierIsCleanedAgain:
            @pytest.fixture(
                params=[
                    "x" * (MAX_IDENTIFIER_LENGTH - 1) + " y",
                    "  Example OCR  ",
                    "   ",
                    "",
                    "<img src=https://evil.example/p.png>",
                ],
                ids=[
                    "a cut that falls just after a space",
                    "an identifier surrounded by spaces",
                    "a string of spaces",
                    "an empty string",
                    "markup",
                ],
            )
            def identifiers(self, request: pytest.FixtureRequest) -> Cleanings[str | None]:
                cleaned_once = clean_engine_identifier(request.param)
                return Cleanings(cleaned_once, clean_engine_identifier(cleaned_once))

            def test_should_give_back_what_it_cleaned_the_first_time(self, identifiers: Cleanings[str | None]) -> None:
                assert identifiers.cleaned_twice == identifiers.cleaned_once

        class TestWhenNothingIsLeftOfTheDeclaredValue:
            @pytest.fixture
            def identifier(self) -> str | None:
                return clean_engine_identifier("<>")

            def test_should_give_none(self, identifier: str | None) -> None:
                assert identifier is None

        class TestWhenTheDeclaredValueIsNotText:
            @pytest.fixture(params=[42, None, True, ["Example OCR"]], ids=["a number", "null", "a boolean", "a list"])
            def identifier(self, request: pytest.FixtureRequest) -> str | None:
                return clean_engine_identifier(request.param)

            def test_should_give_none(self, identifier: str | None) -> None:
                assert identifier is None

    class TestTheReadEngineIdentityFunction:
        class TestWhenTheEngineDeclaresItsNameItsModelAndItsPipelineVersion:
            @pytest.fixture
            def identity(self) -> EngineIdentity:
                return read_engine_identity(
                    {"name": "example-ocr", "pipeline_version": "v1.8", "model": "Example-OCR-1.8", "backend": "vllm"}
                )

            def test_should_read_the_three_of_them(self, identity: EngineIdentity) -> None:
                assert identity == EngineIdentity(name="example-ocr", model="Example-OCR-1.8", pipeline_version="v1.8")

        class TestWhenTheEngineDeclaresHostileValues:
            @pytest.fixture
            def identity(self) -> EngineIdentity:
                return read_engine_identity(
                    {"name": "<script>alert(1)</script>", "pipeline_version": {"v": 1}, "model": "](http://e.example)"}
                )

            def test_should_clean_each_one_or_drop_it(self, identity: EngineIdentity) -> None:
                assert identity == EngineIdentity(
                    name="scriptalert1script", model="httpe.example", pipeline_version=None
                )

        class TestWhenTheEngineDeclaresOnlyItsModel:
            @pytest.fixture
            def identity(self) -> EngineIdentity:
                return read_engine_identity({"model": "Example-OCR-1.8"})

            def test_should_leave_the_others_unknown(self, identity: EngineIdentity) -> None:
                assert identity == EngineIdentity(name=None, model="Example-OCR-1.8", pipeline_version=None)

        class TestWhenTheDeclaredEngineIsNotAnObject:
            @pytest.fixture(
                params=[None, "example-ocr", ["example-ocr"], 42], ids=["null", "text", "a list", "a number"]
            )
            def identity(self, request: pytest.FixtureRequest) -> EngineIdentity:
                return read_engine_identity(request.param)

            def test_should_give_an_unknown_identity(self, identity: EngineIdentity) -> None:
                assert identity == EngineIdentity(name=None, model=None, pipeline_version=None)

    class TestTheCleanDetectedNumbersFunction:
        class TestWhenTheNumbersAreSurroundedBySpaces:
            @pytest.fixture
            def numbers(self) -> tuple[str, ...]:
                return clean_detected_numbers(["  42  ", "\txii\n"])

            def test_should_trim_them(self, numbers: tuple[str, ...]) -> None:
                assert numbers == ("42", "xii")

        class TestWhenANumberIsLongerThanADetectedNumberMayBe:
            @pytest.fixture
            def numbers(self) -> tuple[str, ...]:
                return clean_detected_numbers(["4" * (MAX_DETECTED_NUMBER_LENGTH + 1)])

            def test_should_cut_it_to_32_characters(self, numbers: tuple[str, ...]) -> None:
                assert numbers == ("4" * MAX_DETECTED_NUMBER_LENGTH,)

        class TestWhenTheCutFallsJustAfterASpace:
            @pytest.fixture
            def numbers(self) -> tuple[str, ...]:
                return clean_detected_numbers([NUMBER_CUT_JUST_AFTER_A_SPACE])

            def test_should_leave_no_space_at_its_end(self, numbers: tuple[str, ...]) -> None:
                assert numbers == ("4" * (MAX_DETECTED_NUMBER_LENGTH - 1),)

        class TestWhenTheNumbersAreCleanedAgain:
            @pytest.fixture(
                params=[
                    [NUMBER_CUT_JUST_AFTER_A_SPACE],
                    ["  42  ", "xii"],
                    ["   "],
                    [""],
                    list(MORE_NUMBERS_THAN_A_PAGE_KEEPS),
                ],
                ids=[
                    "a cut that falls just after a space",
                    "numbers surrounded by spaces",
                    "a string of spaces",
                    "an empty string",
                    "more numbers than a page keeps",
                ],
            )
            def numbers(self, request: pytest.FixtureRequest) -> Cleanings[tuple[str, ...]]:
                cleaned_once = clean_detected_numbers(request.param)
                return Cleanings(cleaned_once, clean_detected_numbers(cleaned_once))

            def test_should_give_back_what_it_cleaned_the_first_time(self, numbers: Cleanings[tuple[str, ...]]) -> None:
                assert numbers.cleaned_twice == numbers.cleaned_once

        class TestWhenANumberIsBlank:
            @pytest.fixture
            def numbers(self) -> tuple[str, ...]:
                return clean_detected_numbers(["", "   ", "42"])

            def test_should_drop_it(self, numbers: tuple[str, ...]) -> None:
                assert numbers == ("42",)

        class TestWhenThereAreMoreNumbersThanAPageKeeps:
            @pytest.fixture
            def numbers(self) -> tuple[str, ...]:
                return clean_detected_numbers(["", *MORE_NUMBERS_THAN_A_PAGE_KEEPS])

            def test_should_keep_the_first_eight_that_are_not_blank(self, numbers: tuple[str, ...]) -> None:
                assert numbers == MORE_NUMBERS_THAN_A_PAGE_KEEPS[:MAX_DETECTED_NUMBERS]

    class TestTheSummarizeReadingsFunction:
        OLDER_ENGINE = EngineIdentity(name="example-ocr", model="Example-OCR-1.6", pipeline_version="v1.6")
        NEWER_ENGINE = EngineIdentity(name="example-ocr", model="Example-OCR-1.8", pipeline_version="v1.8")
        UNKNOWN_ENGINE = EngineIdentity(name=None, model=None, pipeline_version=None)
        OLDER_ENGINE_PAGE_COUNT = 3
        NEWER_ENGINE_PAGE_COUNT = 2
        UNREAD_PAGE_COUNT = 1
        UNKNOWN_ENGINE_PAGE_COUNT = 1
        READING_ENGINES_OF_TWO_IDENTITIES = (
            [OLDER_ENGINE] * OLDER_ENGINE_PAGE_COUNT
            + [None] * UNREAD_PAGE_COUNT
            + [NEWER_ENGINE] * NEWER_ENGINE_PAGE_COUNT
        )

        class TestWhenPagesWereReadUnderTwoIdentitiesAndTheCurrentEngineIsTheNewerOne:
            @pytest.fixture
            def summary(self) -> ReadingsSummary:
                return summarize_readings(
                    TestTheReadings.TestTheSummarizeReadingsFunction.READING_ENGINES_OF_TWO_IDENTITIES,
                    TestTheReadings.TestTheSummarizeReadingsFunction.NEWER_ENGINE,
                )

            def test_should_count_the_pages_of_each_identity_the_most_read_first_and_mark_the_current_one(
                self, summary: ReadingsSummary
            ) -> None:
                assert summary.engines == (
                    EngineReadings(
                        TestTheReadings.TestTheSummarizeReadingsFunction.OLDER_ENGINE,
                        TestTheReadings.TestTheSummarizeReadingsFunction.OLDER_ENGINE_PAGE_COUNT,
                        is_current=False,
                    ),
                    EngineReadings(
                        TestTheReadings.TestTheSummarizeReadingsFunction.NEWER_ENGINE,
                        TestTheReadings.TestTheSummarizeReadingsFunction.NEWER_ENGINE_PAGE_COUNT,
                        is_current=True,
                    ),
                )

            def test_should_count_as_stale_the_pages_that_another_identity_read(self, summary: ReadingsSummary) -> None:
                assert (
                    summary.stale_page_count == TestTheReadings.TestTheSummarizeReadingsFunction.OLDER_ENGINE_PAGE_COUNT
                )

            def test_should_give_the_current_engine(self, summary: ReadingsSummary) -> None:
                assert summary.current_engine == TestTheReadings.TestTheSummarizeReadingsFunction.NEWER_ENGINE

            def test_should_count_nowhere_the_pages_that_have_no_reading(self, summary: ReadingsSummary) -> None:
                assert sum(entry.page_count for entry in summary.engines) == (
                    len(TestTheReadings.TestTheSummarizeReadingsFunction.READING_ENGINES_OF_TWO_IDENTITIES)
                    - TestTheReadings.TestTheSummarizeReadingsFunction.UNREAD_PAGE_COUNT
                )

        class TestWhenTheCurrentEngineIsTheOlderOneAgain:
            @pytest.fixture
            def summary(self) -> ReadingsSummary:
                return summarize_readings(
                    TestTheReadings.TestTheSummarizeReadingsFunction.READING_ENGINES_OF_TWO_IDENTITIES,
                    TestTheReadings.TestTheSummarizeReadingsFunction.OLDER_ENGINE,
                )

            def test_should_count_as_stale_the_pages_of_the_newer_one_since_identities_are_compared_never_ranked(
                self, summary: ReadingsSummary
            ) -> None:
                assert (
                    summary.stale_page_count == TestTheReadings.TestTheSummarizeReadingsFunction.NEWER_ENGINE_PAGE_COUNT
                )

        class TestWhenTheCurrentEngineIsUnknown:
            @pytest.fixture
            def summary(self) -> ReadingsSummary:
                return summarize_readings(
                    TestTheReadings.TestTheSummarizeReadingsFunction.READING_ENGINES_OF_TWO_IDENTITIES, None
                )

            def test_should_still_count_the_pages_of_each_identity_without_saying_which_is_current(
                self, summary: ReadingsSummary
            ) -> None:
                assert summary.engines == (
                    EngineReadings(
                        TestTheReadings.TestTheSummarizeReadingsFunction.OLDER_ENGINE,
                        TestTheReadings.TestTheSummarizeReadingsFunction.OLDER_ENGINE_PAGE_COUNT,
                        is_current=None,
                    ),
                    EngineReadings(
                        TestTheReadings.TestTheSummarizeReadingsFunction.NEWER_ENGINE,
                        TestTheReadings.TestTheSummarizeReadingsFunction.NEWER_ENGINE_PAGE_COUNT,
                        is_current=None,
                    ),
                )

            def test_should_give_the_count_of_stale_pages_as_unknown_rather_than_zero(
                self, summary: ReadingsSummary
            ) -> None:
                assert summary.stale_page_count is None

            def test_should_give_no_current_engine(self, summary: ReadingsSummary) -> None:
                assert summary.current_engine is None

        class TestWhenSomePagesWereReadUnderAnIdentityThatNamesNothing:
            @pytest.fixture
            def summary(self) -> ReadingsSummary:
                return summarize_readings(
                    [TestTheReadings.TestTheSummarizeReadingsFunction.UNKNOWN_ENGINE]
                    * TestTheReadings.TestTheSummarizeReadingsFunction.UNKNOWN_ENGINE_PAGE_COUNT
                    + [TestTheReadings.TestTheSummarizeReadingsFunction.NEWER_ENGINE]
                    * TestTheReadings.TestTheSummarizeReadingsFunction.NEWER_ENGINE_PAGE_COUNT,
                    TestTheReadings.TestTheSummarizeReadingsFunction.NEWER_ENGINE,
                )

            def test_should_count_them_on_an_entry_of_their_own_that_is_not_the_current_one(
                self, summary: ReadingsSummary
            ) -> None:
                assert summary.engines == (
                    EngineReadings(
                        TestTheReadings.TestTheSummarizeReadingsFunction.NEWER_ENGINE,
                        TestTheReadings.TestTheSummarizeReadingsFunction.NEWER_ENGINE_PAGE_COUNT,
                        is_current=True,
                    ),
                    EngineReadings(
                        TestTheReadings.TestTheSummarizeReadingsFunction.UNKNOWN_ENGINE,
                        TestTheReadings.TestTheSummarizeReadingsFunction.UNKNOWN_ENGINE_PAGE_COUNT,
                        is_current=False,
                    ),
                )

            def test_should_count_them_as_stale(self, summary: ReadingsSummary) -> None:
                assert (
                    summary.stale_page_count
                    == TestTheReadings.TestTheSummarizeReadingsFunction.UNKNOWN_ENGINE_PAGE_COUNT
                )

        class TestWhenTheCurrentEngineNamesNothing:
            @pytest.fixture
            def summary(self) -> ReadingsSummary:
                return summarize_readings(
                    [
                        TestTheReadings.TestTheSummarizeReadingsFunction.UNKNOWN_ENGINE,
                        TestTheReadings.TestTheSummarizeReadingsFunction.NEWER_ENGINE,
                    ],
                    TestTheReadings.TestTheSummarizeReadingsFunction.UNKNOWN_ENGINE,
                )

            def test_should_take_the_current_engine_for_unknown_so_that_pages_that_name_nothing_never_show_as_current(
                self, summary: ReadingsSummary
            ) -> None:
                assert (summary.current_engine, [entry.is_current for entry in summary.engines]) == (None, [None, None])

            def test_should_give_the_count_of_stale_pages_as_unknown(self, summary: ReadingsSummary) -> None:
                assert summary.stale_page_count is None

        class TestWhenIdentitiesReadAsManyPages:
            SECOND_OCR_IDENTITY = EngineIdentity(name="second-ocr", model="Example-OCR-1.0", pipeline_version="1")
            FIRST_OCR_FIRST_MODEL_IDENTITY = EngineIdentity(
                name="first-ocr", model="Example-OCR-1.0", pipeline_version="2"
            )
            FIRST_OCR_SECOND_MODEL_FIRST_PIPELINE_IDENTITY = EngineIdentity(
                name="first-ocr", model="Example-OCR-2.0", pipeline_version="1"
            )
            FIRST_OCR_SECOND_MODEL_SECOND_PIPELINE_IDENTITY = EngineIdentity(
                name="first-ocr", model="Example-OCR-2.0", pipeline_version="2"
            )
            FIRST_OCR_WITHOUT_MODEL_IDENTITY = EngineIdentity(name="first-ocr", model=None, pipeline_version="1")

            @pytest.fixture
            def summary(self) -> ReadingsSummary:
                return summarize_readings(
                    [
                        TestTheReadings.TestTheSummarizeReadingsFunction.UNKNOWN_ENGINE,
                        self.SECOND_OCR_IDENTITY,
                        self.FIRST_OCR_WITHOUT_MODEL_IDENTITY,
                        self.FIRST_OCR_SECOND_MODEL_SECOND_PIPELINE_IDENTITY,
                        self.FIRST_OCR_SECOND_MODEL_FIRST_PIPELINE_IDENTITY,
                        self.FIRST_OCR_FIRST_MODEL_IDENTITY,
                    ],
                    self.SECOND_OCR_IDENTITY,
                )

            def test_should_order_them_by_name_then_model_then_pipeline_version_with_what_is_unknown_last(
                self, summary: ReadingsSummary
            ) -> None:
                assert [entry.engine for entry in summary.engines] == [
                    self.FIRST_OCR_FIRST_MODEL_IDENTITY,
                    self.FIRST_OCR_SECOND_MODEL_FIRST_PIPELINE_IDENTITY,
                    self.FIRST_OCR_SECOND_MODEL_SECOND_PIPELINE_IDENTITY,
                    self.FIRST_OCR_WITHOUT_MODEL_IDENTITY,
                    self.SECOND_OCR_IDENTITY,
                    TestTheReadings.TestTheSummarizeReadingsFunction.UNKNOWN_ENGINE,
                ]

    class TestTheFindFilesNotAsRecordedFunction:
        class TestWhenTheStoreKeepsEachRecordedFileUnderItsRecordedSize:
            @pytest.fixture
            def paths(self) -> list[str]:
                return find_files_not_as_recorded(RECORDED_SIZES_BYTES, {**RECORDED_SIZES_BYTES, UNRECORDED_PATH: 1})

            def test_should_find_none_whatever_else_the_store_keeps_beside_them(self, paths: list[str]) -> None:
                assert paths == []

        class TestWhenTheStoreLacksAFileAndKeepsAnotherUnderAnotherSize:
            @pytest.fixture
            def paths(self) -> list[str]:
                return find_files_not_as_recorded(
                    RECORDED_SIZES_BYTES, {MARKDOWN_PATH: RECORDED_SIZES_BYTES[MARKDOWN_PATH] + 1}
                )

            def test_should_find_both_since_neither_is_the_file_that_was_recorded(self, paths: list[str]) -> None:
                assert paths == [RAW_RESULT_PATH, MARKDOWN_PATH]

    class TestTheIsScanAsRecordedFunction:
        class TestWhenTheStoreKeepsTheScanUnderItsRecordedSize:
            @pytest.fixture
            def is_as_recorded(self) -> bool:
                return is_scan_as_recorded(RECORDED_SCAN_SIZE_BYTES, RECORDED_SCAN_SIZE_BYTES)

            def test_should_take_it_for_the_scan_that_was_recorded(self, is_as_recorded: bool) -> None:
                assert is_as_recorded is True

        class TestWhenTheStoreKeepsAScanOfAnotherSize:
            @pytest.fixture
            def is_as_recorded(self) -> bool:
                return is_scan_as_recorded(RECORDED_SCAN_SIZE_BYTES, RECORDED_SCAN_SIZE_BYTES + 1)

            def test_should_not_take_it_for_the_scan_that_was_recorded(self, is_as_recorded: bool) -> None:
                assert is_as_recorded is False

        class TestWhenTheStoreLacksTheScan:
            @pytest.fixture
            def is_as_recorded(self) -> bool:
                return is_scan_as_recorded(RECORDED_SCAN_SIZE_BYTES, None)

            def test_should_not_take_a_missing_scan_for_the_one_that_was_recorded(self, is_as_recorded: bool) -> None:
                assert is_as_recorded is False

    class TestTheHoldsWholeOutputFunction:
        class TestWhenTheMarkdownOfThePageIsPublished:
            @pytest.fixture
            def is_whole(self) -> bool:
                return holds_whole_output(MARKDOWN_PATH, PUBLISHED_FILES)

            def test_should_take_the_output_for_one_whole_result_since_the_markdown_is_written_last(
                self, is_whole: bool
            ) -> None:
                assert is_whole is True

        class TestWhenOnlyTheRawResultAndAnIllustrationArePublished:
            @pytest.fixture
            def is_whole(self) -> bool:
                return holds_whole_output(MARKDOWN_PATH, {RAW_RESULT_PATH: RAW_RESULT, UNRECORDED_PATH: ILLUSTRATION})

            def test_should_not_take_them_for_a_result_since_a_failed_attempt_leaves_them(self, is_whole: bool) -> None:
                assert is_whole is False

    class TestTheChooseFolderToAdoptFunction:
        class TestWhenTheStoreHoldsNoUnnamedFolderForThePage:
            @pytest.fixture
            def folder(self) -> str | None:
                return choose_folder_to_adopt(MARKDOWN_PATH, PUBLISHED_FILES, {})

            def test_should_choose_none_so_that_a_new_folder_is_made(self, folder: str | None) -> None:
                assert folder is None

        class TestWhenAFolderHoldsEachPublishedFileUnderItsPath:
            @pytest.fixture
            def folder(self) -> str | None:
                return choose_folder_to_adopt(MARKDOWN_PATH, PUBLISHED_FILES, {WHOLE_FOLDER: PUBLISHED_FILES})

            def test_should_choose_it_so_that_the_output_is_not_kept_twice(self, folder: str | None) -> None:
                assert folder == WHOLE_FOLDER

        class TestWhenAFolderHoldsNoFile:
            @pytest.fixture
            def folder(self) -> str | None:
                return choose_folder_to_adopt(MARKDOWN_PATH, PUBLISHED_FILES, {EMPTY_FOLDER: {}})

            def test_should_not_choose_it_since_a_write_that_failed_at_its_first_file_leaves_one(
                self, folder: str | None
            ) -> None:
                assert folder is None

        class TestWhenAFolderHoldsAnotherFileAtAPublishedPath:
            @pytest.fixture
            def folder(self) -> str | None:
                files_of_another_reading = {**PUBLISHED_FILES, RAW_RESULT_PATH: FileIdentity(1, 99)}
                return choose_folder_to_adopt(MARKDOWN_PATH, PUBLISHED_FILES, {OTHER_FOLDER: files_of_another_reading})

            def test_should_not_choose_it_since_it_is_another_reading(self, folder: str | None) -> None:
                assert folder is None

        class TestWhenAFolderHoldsAFileThatIsNotPublished:
            @pytest.fixture
            def folder(self) -> str | None:
                files_with_another_illustration = {**PUBLISHED_FILES, "images/example-page_2.jpg": FileIdentity(1, 98)}
                return choose_folder_to_adopt(
                    MARKDOWN_PATH, PUBLISHED_FILES, {OTHER_FOLDER: files_with_another_illustration}
                )

            def test_should_not_choose_it_since_it_is_another_reading(self, folder: str | None) -> None:
                assert folder is None

        class TestWhenAPartialFolderStandsBesideAWholeOne:
            @pytest.fixture(
                params=[(PARTIAL_FOLDER, WHOLE_FOLDER), (WHOLE_FOLDER, PARTIAL_FOLDER)],
                ids=["the partial one first", "the whole one first"],
            )
            def folder(self, request: pytest.FixtureRequest) -> str | None:
                files_of_each_folder = {PARTIAL_FOLDER: {RAW_RESULT_PATH: RAW_RESULT}, WHOLE_FOLDER: PUBLISHED_FILES}
                return choose_folder_to_adopt(
                    MARKDOWN_PATH, PUBLISHED_FILES, {name: files_of_each_folder[name] for name in request.param}
                )

            def test_should_choose_the_one_that_holds_the_markdown(self, folder: str | None) -> None:
                assert folder == WHOLE_FOLDER

        class TestWhenOnlyAPartialFolderMatches:
            @pytest.fixture
            def folder(self) -> str | None:
                return choose_folder_to_adopt(
                    MARKDOWN_PATH, PUBLISHED_FILES, {PARTIAL_FOLDER: {RAW_RESULT_PATH: RAW_RESULT}}
                )

            def test_should_choose_it_so_that_an_adoption_that_stopped_midway_is_completed(
                self, folder: str | None
            ) -> None:
                assert folder == PARTIAL_FOLDER

    class TestTheBuildReadingIdFunction:
        class TestWhenGivenSixteenRandomBytes:
            @pytest.fixture
            def reading_id(self) -> str:
                return build_reading_id(RANDOM_BYTES)

            def test_should_write_them_as_a_lowercase_hyphenated_uuid_of_version_4_as_the_ids_of_pages_are(
                self, reading_id: str
            ) -> None:
                assert reading_id == "f0f1f2f3-f4f5-46f7-b8f9-fafbfcfdfeff"

        class TestWhenGivenAnotherCountOfBytes:
            @pytest.fixture
            def build_the_reading_id(self) -> Callable[[], str]:
                return functools.partial(build_reading_id, TOO_FEW_RANDOM_BYTES)

            def test_should_refuse_them(self, build_the_reading_id: Callable[[], str]) -> None:
                with pytest.raises(ValueError, match="built from 16 random bytes, not 15"):
                    build_the_reading_id()
