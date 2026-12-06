"""A reading's rules, on plain values."""

from __future__ import annotations

import pytest

from scanmylib.domain.readings import EngineIdentity, clean_engine_identifier, read_engine_identity

MAX_IDENTIFIER_LENGTH = 64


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
