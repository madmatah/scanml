"""The OCR engine over the sandbox's protocol (adapters/ocr_sandbox/engine.py), against the fake sandbox on a real Unix
socket."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from scanmylib.adapters.ocr_sandbox.client import OcrClient
from scanmylib.adapters.ocr_sandbox.engine import SandboxOcrEngine
from scanmylib.application.ocr_engine import EngineStatus, GpuStatus
from scanmylib.devtools.fake_ocr import FakeOcrServer
from scanmylib.domain.readings import EngineIdentity
from support import locate_socket

PARSE_TIMEOUT_SECONDS = 10


def read_status_through_a_new_client(socket_path: Path) -> EngineStatus:
    async def read_status() -> EngineStatus:
        client = OcrClient(socket_path, PARSE_TIMEOUT_SECONDS)
        try:
            return await SandboxOcrEngine(client).read_status()
        finally:
            await client.aclose()

    return asyncio.run(read_status())


class TestTheSandboxOcrEngine:
    class TestTheReadStatusMethod:
        class TestWhenTheSandboxReportsMemoriesThatAreNotFiniteNumbers:
            HEALTH_BODY = (
                b'{"engine":{"state":"ready","backend":"vllm","last_error":null},'
                b'"gpu":{"name":"Example GPU","memory_used_mb":NaN,"memory_total_mb":Infinity}}'
            )

            @pytest.fixture
            def gpu_status(self, fake_ocr: FakeOcrServer) -> GpuStatus | None:
                fake_ocr.status_body = self.HEALTH_BODY
                return read_status_through_a_new_client(fake_ocr.socket_path).gpu

            def test_should_report_neither_memory_since_json_has_no_nan_and_no_infinity(
                self, gpu_status: GpuStatus | None
            ) -> None:
                assert gpu_status == GpuStatus(
                    name="Example GPU", memory_used_mebibytes=None, memory_total_mebibytes=None
                )

        class TestWhenTheSandboxDeclaresItsReadingIdentity:
            MODEL = "FakeOCR-2"
            PIPELINE_VERSION = "1"

            @pytest.fixture
            def identity(self, fake_ocr: FakeOcrServer) -> EngineIdentity | None:
                fake_ocr.model = self.MODEL
                fake_ocr.pipeline_version = self.PIPELINE_VERSION
                return read_status_through_a_new_client(fake_ocr.socket_path).identity

            def test_should_report_it_as_the_sandbox_declares_it(self, identity: EngineIdentity | None) -> None:
                assert identity == EngineIdentity(
                    name="fake-ocr", model=self.MODEL, pipeline_version=self.PIPELINE_VERSION
                )

        class TestWhenTheSandboxDeclaresAHostileReadingIdentity:
            NAME_WITH_MARKUP = "<b onclick=alert(1)>fake-ocr</b>"
            NAME_WITHOUT_MARKUP = "b onclickalert1fake-ocrb"
            OVER_LONG_MODEL_WITH_A_URL_IN_MARKUP = "<img src=https://evil.example/p.png>" + "X" * 64
            MODEL_WITHOUT_MARKUP_CUT_AT_64_CHARACTERS = "img srchttpsevil.examplep.png" + "X" * 35
            PIPELINE_VERSION_WITH_TERMINAL_CONTROLS = "v1\N{ESCAPE}[31m\N{BELL}"
            PIPELINE_VERSION_WITHOUT_TERMINAL_CONTROLS = "v131m"

            @pytest.fixture
            def identity(self, fake_ocr: FakeOcrServer) -> EngineIdentity | None:
                fake_ocr.status_body = json.dumps(
                    {
                        "engine": {
                            "name": self.NAME_WITH_MARKUP,
                            "model": self.OVER_LONG_MODEL_WITH_A_URL_IN_MARKUP,
                            "pipeline_version": self.PIPELINE_VERSION_WITH_TERMINAL_CONTROLS,
                            "state": "ready",
                        }
                    }
                ).encode()
                return read_status_through_a_new_client(fake_ocr.socket_path).identity

            def test_should_keep_only_short_identifiers_of_plain_characters_as_for_a_reading(
                self, identity: EngineIdentity | None
            ) -> None:
                assert identity == EngineIdentity(
                    name=self.NAME_WITHOUT_MARKUP,
                    model=self.MODEL_WITHOUT_MARKUP_CUT_AT_64_CHARACTERS,
                    pipeline_version=self.PIPELINE_VERSION_WITHOUT_TERMINAL_CONTROLS,
                )

        class TestWhenTheSandboxDeclaresNoReadingIdentity:
            HEALTH_BODY = b'{"engine":{"state":"ready","name":42,"model":null}}'

            @pytest.fixture
            def identity(self, fake_ocr: FakeOcrServer) -> EngineIdentity | None:
                fake_ocr.status_body = self.HEALTH_BODY
                return read_status_through_a_new_client(fake_ocr.socket_path).identity

            def test_should_report_an_identity_that_names_nothing(self, identity: EngineIdentity | None) -> None:
                assert identity == EngineIdentity(name=None, model=None, pipeline_version=None)

        class TestWhenNoSandboxAnswers:
            @pytest.fixture
            def identity(self, socket_dir: Path) -> EngineIdentity | None:
                return read_status_through_a_new_client(locate_socket(socket_dir)).identity

            def test_should_report_no_identity_since_the_current_engine_is_unknown(
                self, identity: EngineIdentity | None
            ) -> None:
                assert identity is None
