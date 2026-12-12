"""The fake sandbox (devtools/fake_ocr.py) follows docs/OCR_SANDBOX.md."""

from __future__ import annotations

import contextlib
import difflib
import io
import socket
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image

from scanmylib.devtools.fake_ocr import (
    FakeOcrServer,
    ParseResponse,
    build_server,
    canned_page,
    check_health,
    image_size,
    read_options,
)
from scanmylib.devtools.fake_ocr import main as fake_ocr_main
from support import jpeg, locate_socket, serving_fake_ocr, temporary_socket_directory, wait_for

IMAGE_SIZE = (321, 123)
REQUEST_ID = "abc"
FAILURE_STATUS = 400
#: Above the bound of `wait_for`, so that a held parse never outlasts its client.
HELD_PARSE_TIMEOUT_SECONDS = 60.0
OTHER_IMAGE_SIZE = (321, 124)
READING_IDENTITY_KEYS = ("name", "model", "pipeline_version")
DEFAULT_IDENTITY = {"name": "fake-ocr", "model": "FakeOCR", "pipeline_version": "0"}
SECOND_MODEL = "FakeOCR-2"
SECOND_PIPELINE_VERSION = "1"
SECOND_IDENTITY = {"name": "fake-ocr", "model": SECOND_MODEL, "pipeline_version": SECOND_PIPELINE_VERSION}
PARSES_OF_A_FAILING_ENGINE = 2
PROCESSING_FAILURE = (500, "processing_failed")
REVISED_TEXT = 1
READING_PARAMETERS = "?unwarp=1&orientation=0&charts=1"
#: The longest run of changed words that a comparison of readings shows whole.
LONGEST_CHANGE_SHOWN_WHOLE_CHARACTERS = 160
NEGATIVE_TEXT_REVISION = "-1"


def encode_image(image_format: str, **options: object) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGBA" if image_format == "PNG" else "RGB", IMAGE_SIZE).save(buffer, image_format, **options)
    return buffer.getvalue()


@dataclass(frozen=True)
class NumberingConvention:
    width: int
    height: int
    page_numbers: list[str]


@dataclass(frozen=True)
class CannedNumbering:
    convention: NumberingConvention
    page: ParseResponse


@dataclass(frozen=True)
class ProtocolSession:
    health_at_start: dict[str, Any]
    load_answer: dict[str, Any]
    parse_status: int
    parse_answer: dict[str, Any]
    health_after_parse: dict[str, Any]
    unsupported_type_status: int
    undecodable_image_answer: dict[str, Any]
    unload_answer: dict[str, Any]


@dataclass(frozen=True)
class FailingEngineSession:
    parse_answers: list[tuple[int, str]]
    engine_state_after_the_parses: str


@dataclass(frozen=True)
class HeldParse:
    answers_while_held: list[int]
    status_once_released: int


@dataclass(frozen=True)
class HeldHeight:
    status_of_another_height: int
    answers_while_held: list[int]
    status_once_released: int


@dataclass(frozen=True)
class HeldHealth:
    answers_while_held: list[int]
    status_once_released: int


@dataclass(frozen=True)
class IdentityChoice:
    serve: Callable[[Path], FakeOcrServer]
    expected_identity: dict[str, str]


@dataclass(frozen=True)
class DeclaredIdentities:
    expected_identity: dict[str, str]
    health_identity: dict[str, Any]
    page_identity: dict[str, Any]


@dataclass(frozen=True)
class TextChoice:
    serve: Callable[[Path], FakeOcrServer]
    query: str


@dataclass(frozen=True)
class WordChange:
    removed: tuple[str, ...]
    added: tuple[str, ...]


@dataclass(frozen=True)
class ParsedText:
    canned_markdown: str
    markdown: str
    word_changes: list[WordChange]


@dataclass(frozen=True)
class HealthProbes:
    is_healthy_while_serving: bool
    is_healthy_once_stopped: bool


@dataclass(frozen=True)
class StaleSocketReplacement:
    is_answering_once_started: bool
    is_socket_left_once_stopped: bool


@pytest.fixture(scope="module")
def protocol_session() -> ProtocolSession:
    with (
        temporary_socket_directory() as socket_directory,
        serving_fake_ocr(locate_socket(socket_directory)) as fake_ocr,
    ):
        transport = httpx.HTTPTransport(uds=str(fake_ocr.socket_path))
        with httpx.Client(transport=transport, base_url="http://ocr") as sandbox:
            health_at_start = sandbox.get("/health").json()
            load_answer = sandbox.post("/v1/load").json()
            parsed = sandbox.post(
                f"/v1/parse?request_id={REQUEST_ID}", content=jpeg(1200, 1042), headers={"Content-Type": "image/jpeg"}
            )
            health_after_parse = sandbox.get("/health").json()
            unsupported_type = sandbox.post("/v1/parse", content=b"x", headers={"Content-Type": "image/gif"})
            undecodable_image = sandbox.post("/v1/parse", content=b"x", headers={"Content-Type": "image/jpeg"})
            unload_answer = sandbox.post("/v1/unload").json()
    return ProtocolSession(
        health_at_start=health_at_start,
        load_answer=load_answer,
        parse_status=parsed.status_code,
        parse_answer=parsed.json(),
        health_after_parse=health_after_parse,
        unsupported_type_status=unsupported_type.status_code,
        undecodable_image_answer=undecodable_image.json(),
        unload_answer=unload_answer,
    )


@pytest.fixture(scope="module")
def failing_engine_session() -> FailingEngineSession:
    with temporary_socket_directory() as socket_directory:
        options = read_options(
            ["--socket", str(locate_socket(socket_directory)), "--delay", "0", "--load-delay", "0", "--fail-parses"]
        )
        server = build_server(options)
        server.start()
        try:
            transport = httpx.HTTPTransport(uds=str(server.socket_path))
            with httpx.Client(transport=transport, base_url="http://ocr") as sandbox:
                parses = [
                    sandbox.post("/v1/parse", content=jpeg(*IMAGE_SIZE), headers={"Content-Type": "image/jpeg"})
                    for _ in range(PARSES_OF_A_FAILING_ENGINE)
                ]
                health = sandbox.get("/health").json()
        finally:
            server.stop()
    return FailingEngineSession(
        parse_answers=[(parse.status_code, parse.json()["error"]) for parse in parses],
        engine_state_after_the_parses=health["engine"]["state"],
    )


def hold_a_parse(fake_ocr: FakeOcrServer) -> HeldParse:
    answer_statuses: list[int] = []
    transport = httpx.HTTPTransport(uds=str(fake_ocr.socket_path))
    with httpx.Client(transport=transport, base_url="http://ocr", timeout=HELD_PARSE_TIMEOUT_SECONDS) as sandbox:
        fake_ocr.parses_released.clear()
        poster = threading.Thread(
            target=lambda: answer_statuses.append(
                sandbox.post("/v1/parse", content=jpeg(*IMAGE_SIZE), headers={"Content-Type": "image/jpeg"}).status_code
            )
        )
        poster.start()
        try:
            wait_for(lambda: fake_ocr.requests)
            answers_while_held = list(answer_statuses)
        finally:
            fake_ocr.parses_released.set()
            poster.join()
    return HeldParse(answers_while_held, answer_statuses[0])


def hold_the_parses_of_a_height(fake_ocr: FakeOcrServer) -> HeldHeight:
    answer_statuses: list[int] = []
    transport = httpx.HTTPTransport(uds=str(fake_ocr.socket_path))
    with httpx.Client(transport=transport, base_url="http://ocr", timeout=HELD_PARSE_TIMEOUT_SECONDS) as sandbox:
        fake_ocr.hold_parses_of_heights([IMAGE_SIZE[1]])
        status_of_another_height = sandbox.post(
            "/v1/parse", content=jpeg(*OTHER_IMAGE_SIZE), headers={"Content-Type": "image/jpeg"}
        ).status_code
        poster = threading.Thread(
            target=lambda: answer_statuses.append(
                sandbox.post("/v1/parse", content=jpeg(*IMAGE_SIZE), headers={"Content-Type": "image/jpeg"}).status_code
            )
        )
        poster.start()
        try:
            wait_for(lambda: len(fake_ocr.requests) > 1)
            answers_while_held = list(answer_statuses)
        finally:
            fake_ocr.hold_parses_of_heights([])
            poster.join()
    return HeldHeight(status_of_another_height, answers_while_held, answer_statuses[0])


def hold_the_health(fake_ocr: FakeOcrServer) -> HeldHealth:
    answer_statuses: list[int] = []
    transport = httpx.HTTPTransport(uds=str(fake_ocr.socket_path))
    with httpx.Client(transport=transport, base_url="http://ocr", timeout=HELD_PARSE_TIMEOUT_SECONDS) as sandbox:
        fake_ocr.health_released.clear()
        prober = threading.Thread(target=lambda: answer_statuses.append(sandbox.get("/health").status_code))
        prober.start()
        try:
            wait_for(lambda: fake_ocr.health_requests)
            answers_while_held = list(answer_statuses)
        finally:
            fake_ocr.health_released.set()
            prober.join()
    return HeldHealth(answers_while_held, answer_statuses[0])


def serve_with_its_default_identity(socket_path: Path) -> FakeOcrServer:
    server = FakeOcrServer(socket_path)
    server.start()
    return server


def serve_with_a_second_identity_set_while_it_runs(socket_path: Path) -> FakeOcrServer:
    server = serve_with_its_default_identity(socket_path)
    server.model = SECOND_MODEL
    server.pipeline_version = SECOND_PIPELINE_VERSION
    return server


def serve_with_a_second_identity_from_its_command_line(socket_path: Path) -> FakeOcrServer:
    options = read_options(
        ["--socket", str(socket_path), "--delay", "0", "--load-delay", "0",
         "--model", SECOND_MODEL, "--pipeline-version", SECOND_PIPELINE_VERSION]
    )  # fmt: skip
    server = build_server(options)
    server.start()
    return server


def serve_with_a_revised_text_set_while_it_runs(socket_path: Path) -> FakeOcrServer:
    server = serve_with_its_default_identity(socket_path)
    server.text_revision = REVISED_TEXT
    return server


def serve_with_a_revised_text_from_its_command_line(socket_path: Path) -> FakeOcrServer:
    options = read_options(
        ["--socket", str(socket_path), "--delay", "0", "--load-delay", "0", "--text-revision", str(REVISED_TEXT)]
    )
    server = build_server(options)
    server.start()
    return server


def list_word_changes(original: str, revised: str) -> list[WordChange]:
    original_words, revised_words = original.split(), revised.split()
    matcher = difflib.SequenceMatcher(None, original_words, revised_words, autojunk=False)
    return [
        WordChange(tuple(original_words[original_start:original_end]), tuple(revised_words[revised_start:revised_end]))
        for tag, original_start, original_end, revised_start, revised_end in matcher.get_opcodes()
        if tag != "equal"
    ]


def parse_a_page(choice: TextChoice) -> ParsedText:
    with temporary_socket_directory() as socket_directory:
        server = choice.serve(locate_socket(socket_directory))
        try:
            transport = httpx.HTTPTransport(uds=str(server.socket_path))
            with httpx.Client(transport=transport, base_url="http://ocr") as sandbox:
                page = sandbox.post(
                    f"/v1/parse{choice.query}", content=jpeg(*IMAGE_SIZE), headers={"Content-Type": "image/jpeg"}
                ).json()
        finally:
            server.stop()
    canned_markdown = canned_page(*IMAGE_SIZE, None)["markdown"]
    return ParsedText(canned_markdown, page["markdown"], list_word_changes(canned_markdown, page["markdown"]))


def select_reading_identity(engine: dict[str, Any]) -> dict[str, Any]:
    return {key: engine.get(key) for key in READING_IDENTITY_KEYS}


@pytest.fixture(scope="module")
def health_probes() -> HealthProbes:
    with temporary_socket_directory() as socket_directory:
        socket_path = locate_socket(socket_directory)
        with serving_fake_ocr(socket_path):
            is_healthy_while_serving = check_health(socket_path)
        is_healthy_once_stopped = check_health(socket_path)
    return HealthProbes(is_healthy_while_serving, is_healthy_once_stopped)


@pytest.fixture(scope="module")
def stale_socket_replacement() -> StaleSocketReplacement:
    with temporary_socket_directory() as socket_directory:
        socket_path = locate_socket(socket_directory)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stale:
            stale.bind(str(socket_path))  # the file stays after close, with nobody listening
        with serving_fake_ocr(socket_path):
            is_answering_once_started = check_health(socket_path)
        is_socket_left_once_stopped = socket_path.exists()
    return StaleSocketReplacement(is_answering_once_started, is_socket_left_once_stopped)


class TestTheFakeOcrSandbox:
    class TestTheImageSizeFunction:
        class TestWhenTheImageIsOfAnAcceptedFormat:
            @pytest.fixture(
                params=[
                    jpeg(*IMAGE_SIZE),
                    encode_image("JPEG", progressive=True),
                    encode_image("PNG"),
                    encode_image("WEBP", quality=80),
                    encode_image("WEBP", lossless=True),
                    encode_image("WEBP", exif=b"Exif\x00\x00MM\x00*\x00\x00\x00\x08\x00\x00"),
                ],
                ids=["a-jpeg", "a-progressive-jpeg", "a-png", "a-lossy-webp", "a-lossless-webp", "an-extended-webp"],
            )
            def size(self, request: pytest.FixtureRequest) -> tuple[int, int] | None:
                return image_size(request.param)

            def test_should_read_its_size_from_its_header(self, size: tuple[int, int] | None) -> None:
                assert size == IMAGE_SIZE

        class TestWhenTheDataIsNotAnImage:
            @pytest.fixture(params=[b"not an image", b"\xff\xd8\x00"], ids=["not-an-image", "a-jpeg-cut-short"])
            def size(self, request: pytest.FixtureRequest) -> tuple[int, int] | None:
                return image_size(request.param)

            def test_should_find_no_size(self, size: tuple[int, int] | None) -> None:
                assert size is None

    class TestTheCannedPageFunction:
        class TestWhenTheImageSizeFollowsANumberingConvention:
            @pytest.fixture(
                params=[
                    NumberingConvention(1200, 1042, ["42"]),
                    NumberingConvention(1201, 1042, ["42", "43"]),
                    NumberingConvention(1202, 1012, ["xii"]),
                    NumberingConvention(1203, 1042, []),
                    NumberingConvention(1204, 1042, []),
                    NumberingConvention(1200, 2000, []),
                ],
                ids=[
                    "the-height-past-1000-as-the-page-number",
                    "a-two-page-spread-for-a-width-ending-in-1",
                    "a-roman-numeral-for-a-width-ending-in-2",
                    "the-number-in-the-running-header-for-a-width-ending-in-3",
                    "no-number-for-a-width-ending-in-4",
                    "no-number-for-a-height-ending-in-000",
                ],
            )
            def canned_numbering(self, request: pytest.FixtureRequest) -> CannedNumbering:
                convention: NumberingConvention = request.param
                return CannedNumbering(convention, canned_page(convention.width, convention.height, "r"))

            def test_should_find_the_page_numbers_of_its_convention(self, canned_numbering: CannedNumbering) -> None:
                assert canned_numbering.page["page_numbers"] == canned_numbering.convention.page_numbers

            def test_should_hold_one_illustration(self, canned_numbering: CannedNumbering) -> None:
                assert canned_numbering.page["markdown"].count("imgs/") == 1

    class TestTheHealthRoute:
        class TestWhenTheSandboxHasJustStarted:
            def test_should_answer_ok(self, protocol_session: ProtocolSession) -> None:
                assert protocol_session.health_at_start["status"] == "ok"

            def test_should_report_an_idle_engine(self, protocol_session: ProtocolSession) -> None:
                assert protocol_session.health_at_start["engine"]["state"] == "idle"

        class TestWhenAPageWasParsed:
            def test_should_count_it_as_processed(self, protocol_session: ProtocolSession) -> None:
                assert protocol_session.health_after_parse["processed"] == 1

        class TestWhenItFailsEveryParse:
            def test_should_report_a_ready_engine_as_one_that_fails_its_pages_rather_than_one_that_is_down(
                self, failing_engine_session: FailingEngineSession
            ) -> None:
                assert failing_engine_session.engine_state_after_the_parses == "ready"

        class TestWhenItsAnswersAreHeld:
            @pytest.fixture(scope="class")
            @classmethod
            def held_health(cls) -> HeldHealth:
                with (
                    temporary_socket_directory() as socket_directory,
                    serving_fake_ocr(locate_socket(socket_directory)) as fake_ocr,
                ):
                    return hold_the_health(fake_ocr)

            def test_should_answer_none_until_they_are_released(self, held_health: HeldHealth) -> None:
                assert held_health.answers_while_held == []

            def test_should_answer_once_released(self, held_health: HeldHealth) -> None:
                assert held_health.status_once_released == 200

    class TestWhenItsReadingIdentityIsChosen:
        @pytest.fixture(
            scope="class",
            params=[
                IdentityChoice(serve_with_its_default_identity, DEFAULT_IDENTITY),
                IdentityChoice(serve_with_a_second_identity_set_while_it_runs, SECOND_IDENTITY),
                IdentityChoice(serve_with_a_second_identity_from_its_command_line, SECOND_IDENTITY),
            ],
            ids=["by-default", "by-its-attributes-while-it-runs", "by-its-command-line"],
        )
        @classmethod
        def declared_identities(cls, request: pytest.FixtureRequest) -> DeclaredIdentities:
            choice: IdentityChoice = request.param
            with temporary_socket_directory() as socket_directory:
                server = choice.serve(locate_socket(socket_directory))
                try:
                    transport = httpx.HTTPTransport(uds=str(server.socket_path))
                    with httpx.Client(transport=transport, base_url="http://ocr") as sandbox:
                        health = sandbox.get("/health").json()
                        page = sandbox.post(
                            "/v1/parse", content=jpeg(*IMAGE_SIZE), headers={"Content-Type": "image/jpeg"}
                        ).json()
                finally:
                    server.stop()
            return DeclaredIdentities(
                expected_identity=choice.expected_identity,
                health_identity=select_reading_identity(health["engine"]),
                page_identity=select_reading_identity(page["engine"]),
            )

        def test_should_declare_in_its_health_the_identity_it_was_given(
            self, declared_identities: DeclaredIdentities
        ) -> None:
            assert declared_identities.health_identity == declared_identities.expected_identity

        def test_should_declare_in_its_health_the_identity_its_pages_carry_as_the_real_sandbox_does(
            self, declared_identities: DeclaredIdentities
        ) -> None:
            assert declared_identities.health_identity == declared_identities.page_identity

    class TestWhenItsTextIsNotRevised:
        @pytest.fixture(
            scope="class",
            params=[
                TextChoice(serve_with_its_default_identity, ""),
                TextChoice(serve_with_a_second_identity_set_while_it_runs, ""),
                TextChoice(serve_with_its_default_identity, READING_PARAMETERS),
            ],
            ids=["by-default", "under-a-second-identity", "with-reading-parameters"],
        )
        @classmethod
        def parsed_text(cls, request: pytest.FixtureRequest) -> ParsedText:
            return parse_a_page(request.param)

        def test_should_give_the_canned_text_whatever_its_identity_and_the_reading_parameters(
            self, parsed_text: ParsedText
        ) -> None:
            assert parsed_text.markdown == parsed_text.canned_markdown

    class TestWhenItsTextIsRevised:
        @pytest.fixture(
            scope="class",
            params=[
                TextChoice(serve_with_a_revised_text_set_while_it_runs, ""),
                TextChoice(serve_with_a_revised_text_from_its_command_line, ""),
            ],
            ids=["by-its-attribute-while-it-runs", "by-its-command-line"],
        )
        @classmethod
        def parsed_text(cls, request: pytest.FixtureRequest) -> ParsedText:
            return parse_a_page(request.param)

        def test_should_change_one_word_of_the_canned_text(self, parsed_text: ParsedText) -> None:
            assert [
                (len(change.removed), len(change.added)) for change in parsed_text.word_changes if change.removed
            ] == [(1, 1)]

        def test_should_add_a_paragraph_long_enough_for_a_comparison_of_readings_to_shorten_it(
            self, parsed_text: ParsedText
        ) -> None:
            added_texts = [" ".join(change.added) for change in parsed_text.word_changes if not change.removed]
            assert [
                (f"\n\n{text}\n\n" in parsed_text.markdown, len(text) > LONGEST_CHANGE_SHOWN_WHOLE_CHARACTERS)
                for text in added_texts
            ] == [(True, True)]

    class TestTheLoadRoute:
        class TestWhenTheEngineIsIdle:
            def test_should_answer_that_it_is_starting(self, protocol_session: ProtocolSession) -> None:
                assert protocol_session.load_answer == {"state": "starting"}

    class TestTheParseRoute:
        class TestWhenAJpegIsSent:
            def test_should_answer_ok(self, protocol_session: ProtocolSession) -> None:
                assert protocol_session.parse_status == 200

            def test_should_answer_with_the_id_of_the_request(self, protocol_session: ProtocolSession) -> None:
                assert protocol_session.parse_answer["request_id"] == REQUEST_ID

        class TestWhenAnUnsupportedTypeIsSent:
            def test_should_refuse_it_as_an_unsupported_media_type(self, protocol_session: ProtocolSession) -> None:
                assert protocol_session.unsupported_type_status == 415

        class TestWhenTheImageCannotBeDecoded:
            def test_should_answer_that_it_is_a_bad_image(self, protocol_session: ProtocolSession) -> None:
                assert protocol_session.undecodable_image_answer["error"] == "bad_image"

        class TestWhenItFailsEveryParse:
            def test_should_answer_each_one_with_a_processing_failure(
                self, failing_engine_session: FailingEngineSession
            ) -> None:
                assert failing_engine_session.parse_answers == [PROCESSING_FAILURE] * PARSES_OF_A_FAILING_ENGINE

        class TestWhenTheParsesAreHeld:
            @pytest.fixture(scope="class")
            @classmethod
            def held_parse(cls) -> HeldParse:
                with (
                    temporary_socket_directory() as socket_directory,
                    serving_fake_ocr(locate_socket(socket_directory)) as fake_ocr,
                ):
                    return hold_a_parse(fake_ocr)

            def test_should_answer_none_until_they_are_released(self, held_parse: HeldParse) -> None:
                assert held_parse.answers_while_held == []

            def test_should_answer_the_page_once_released(self, held_parse: HeldParse) -> None:
                assert held_parse.status_once_released == 200

        class TestWhenTheParsesAreHeldAndTheNextOneFails:
            @pytest.fixture(scope="class")
            @classmethod
            def held_parse(cls) -> HeldParse:
                with (
                    temporary_socket_directory() as socket_directory,
                    serving_fake_ocr(locate_socket(socket_directory)) as fake_ocr,
                ):
                    fake_ocr.fail_next(FAILURE_STATUS)
                    return hold_a_parse(fake_ocr)

            def test_should_hold_the_failure_too(self, held_parse: HeldParse) -> None:
                assert held_parse.answers_while_held == []

            def test_should_answer_the_failure_with_its_status_once_released(self, held_parse: HeldParse) -> None:
                assert held_parse.status_once_released == FAILURE_STATUS

        class TestWhenTheParsesOfAHeightAreHeld:
            @pytest.fixture(scope="class")
            @classmethod
            def held_height(cls) -> HeldHeight:
                with (
                    temporary_socket_directory() as socket_directory,
                    serving_fake_ocr(locate_socket(socket_directory)) as fake_ocr,
                ):
                    return hold_the_parses_of_a_height(fake_ocr)

            def test_should_answer_a_parse_of_another_height(self, held_height: HeldHeight) -> None:
                assert held_height.status_of_another_height == 200

            def test_should_answer_none_of_that_height_until_it_is_no_longer_held(
                self, held_height: HeldHeight
            ) -> None:
                assert held_height.answers_while_held == []

            def test_should_answer_the_page_once_its_height_is_no_longer_held(self, held_height: HeldHeight) -> None:
                assert held_height.status_once_released == 200

    class TestTheUnloadRoute:
        class TestWhenTheEngineIsLoaded:
            def test_should_answer_that_it_is_idle(self, protocol_session: ProtocolSession) -> None:
                assert protocol_session.unload_answer == {"state": "idle"}

    class TestTheCheckHealthFunction:
        class TestWhenASandboxAnswers:
            def test_should_find_it_healthy(self, health_probes: HealthProbes) -> None:
                assert health_probes.is_healthy_while_serving is True

            class TestWhenItHasStopped:
                def test_should_find_no_sandbox(self, health_probes: HealthProbes) -> None:
                    assert health_probes.is_healthy_once_stopped is False

        class TestWhenNoSocketIsThere:
            @pytest.fixture
            def is_healthy(self, socket_dir: Path) -> bool:
                return check_health(socket_dir / "missing.sock")

            def test_should_find_no_sandbox(self, is_healthy: bool) -> None:
                assert is_healthy is False

    class TestTheStartMethod:
        class TestWhenASandboxAnswersOnItsSocket:
            @pytest.fixture
            def start(self, fake_ocr: FakeOcrServer) -> Callable[[], None]:
                return FakeOcrServer(fake_ocr.socket_path).start

            def test_should_refuse_to_replace_it(self, start: Callable[[], None]) -> None:
                with pytest.raises(RuntimeError, match="served by another process"):
                    start()

        class TestWhenAStaleSocketIsOnItsPath:
            def test_should_replace_it_and_answer_on_it(self, stale_socket_replacement: StaleSocketReplacement) -> None:
                assert stale_socket_replacement.is_answering_once_started is True

        class TestWhenAFileThatIsNotASocketIsOnItsPath:
            TEXT_IN_PLACE_OF_THE_SOCKET = "not a socket"

            @pytest.fixture
            def start(self, socket_dir: Path) -> Callable[[], None]:
                path = locate_socket(socket_dir)
                path.write_text(self.TEXT_IN_PLACE_OF_THE_SOCKET)
                return FakeOcrServer(path).start

            def test_should_refuse_to_replace_it(self, start: Callable[[], None]) -> None:
                with pytest.raises(RuntimeError, match="not a socket"):
                    start()

            class TestWhenItHasRefused:
                @pytest.fixture
                def kept_text(self, start: Callable[[], None], socket_dir: Path) -> str:
                    with contextlib.suppress(RuntimeError):
                        start()
                    return locate_socket(socket_dir).read_text()

                def test_should_leave_the_file_as_it_was(self, kept_text: str) -> None:
                    situation = TestTheFakeOcrSandbox.TestTheStartMethod.TestWhenAFileThatIsNotASocketIsOnItsPath
                    assert kept_text == situation.TEXT_IN_PLACE_OF_THE_SOCKET

    class TestTheStopMethod:
        class TestWhenItsSandboxReplacedAStaleSocket:
            def test_should_remove_the_socket_it_bound(self, stale_socket_replacement: StaleSocketReplacement) -> None:
                assert stale_socket_replacement.is_socket_left_once_stopped is False

        class TestWhenItsStartWasRefusedForASocketThatAnswers:
            @pytest.fixture(scope="class")
            @classmethod
            def is_healthy(cls) -> bool:
                with (
                    temporary_socket_directory() as socket_directory,
                    serving_fake_ocr(locate_socket(socket_directory)) as fake_ocr,
                ):
                    intruder = FakeOcrServer(fake_ocr.socket_path)
                    with contextlib.suppress(RuntimeError):
                        intruder.start()
                    intruder.stop()
                    return check_health(fake_ocr.socket_path)

            def test_should_leave_the_socket_to_the_sandbox_that_answers_on_it(self, is_healthy: bool) -> None:
                assert is_healthy is True

    class TestTheReadOptionsFunction:
        class TestWhenTheTextRevisionIsNegative:
            @pytest.fixture
            def read(self) -> Callable[[], object]:
                return lambda: read_options(["--text-revision", NEGATIVE_TEXT_REVISION])

            def test_should_refuse_it_saying_that_it_takes_a_whole_number_from_zero_up(
                self, read: Callable[[], object], capsys: pytest.CaptureFixture[str]
            ) -> None:
                with pytest.raises(SystemExit, match=r"^2$"):
                    read()
                assert "not a whole number from 0 up" in capsys.readouterr().err

    class TestTheCommandLine:
        class TestWhenItRunsInTheProductionStack:
            PRODUCTION_PROJECT = "scanmylib"

            @pytest.fixture
            def run(self, monkeypatch: pytest.MonkeyPatch, socket_dir: Path) -> Callable[[], None]:
                monkeypatch.setenv("SCANMYLIB_PROJECT", self.PRODUCTION_PROJECT)
                monkeypatch.setattr(sys, "argv", ["fake_ocr", "--socket", str(locate_socket(socket_dir))])
                return fake_ocr_main

            def test_should_refuse_to_run_saying_that_production_runs_the_real_sandbox(
                self, run: Callable[[], None], caplog: pytest.LogCaptureFixture
            ) -> None:
                with pytest.raises(SystemExit, match=r"^1$"):
                    run()
                assert "refusing to run in the production stack" in caplog.text

            class TestWhenItHasExited:
                @pytest.fixture
                def is_socket_left(self, run: Callable[[], None], socket_dir: Path) -> bool:
                    with contextlib.suppress(SystemExit):
                        run()
                    return locate_socket(socket_dir).exists()

                def test_should_leave_no_socket(self, is_socket_left: bool) -> None:
                    assert is_socket_left is False

        class TestWhenASandboxAnswersOnItsSocket:
            DEVELOPMENT_PROJECT = "scanmylib-dev"

            @pytest.fixture
            def run(self, monkeypatch: pytest.MonkeyPatch, fake_ocr: FakeOcrServer) -> Callable[[], None]:
                monkeypatch.setenv("SCANMYLIB_PROJECT", self.DEVELOPMENT_PROJECT)
                monkeypatch.setattr(sys, "argv", ["fake_ocr", "--socket", str(fake_ocr.socket_path)])
                return fake_ocr_main

            def test_should_refuse_to_run_saying_that_another_process_serves_the_socket(
                self, run: Callable[[], None], caplog: pytest.LogCaptureFixture
            ) -> None:
                with pytest.raises(SystemExit, match=r"^1$"):
                    run()
                assert "served by another process" in caplog.text

            class TestWhenItHasExited:
                @pytest.fixture
                def is_healthy(self, run: Callable[[], None], fake_ocr: FakeOcrServer) -> bool:
                    with contextlib.suppress(SystemExit):
                        run()
                    return check_health(fake_ocr.socket_path)

                def test_should_leave_the_sandbox_answering(self, is_healthy: bool) -> None:
                    assert is_healthy is True
