"""A reading's rules, on plain values."""

from __future__ import annotations

import functools
from collections.abc import Callable

import pytest

from scanmylib.domain.readings import (
    EngineIdentity,
    build_reading_id,
    clean_engine_identifier,
    find_files_not_as_recorded,
    read_engine_identity,
)

MAX_IDENTIFIER_LENGTH = 64
RANDOM_BYTES = bytes(range(0xF0, 0x100))
TOO_FEW_RANDOM_BYTES = RANDOM_BYTES[:15]
RAW_RESULT_PATH = "ocr/example-page.json"
MARKDOWN_PATH = "pages/example-page.md"
UNRECORDED_PATH = "images/example-page_1.jpg"
RECORDED_SIZES_BYTES = {RAW_RESULT_PATH: 310, MARKDOWN_PATH: 42}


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
