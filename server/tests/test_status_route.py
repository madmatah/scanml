"""The status route (GET /api/status): what it reports of the OCR sandbox, from the sandbox's /health, how many
pages of the queue are in each status, how many re-reads wait, are being read or failed, and how many books' re-reads
run and are paused."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

import pytest
from fastapi.testclient import TestClient

import scanmylib.app
from scanmylib.version import __version__
from support import (
    AUTH,
    build_client,
    create_document,
    jpeg,
    preparing_settings,
    running_api,
    upload,
    wait_for,
    wait_until_processed,
)

PAGE_STATUSES = ("queued", "processing", "error", "done")
REREAD_STATES = ("reread_waiting", "reread_reading", "reread_failed")
DOCUMENT_REREAD_STATES = ("document_rereads_running", "document_rereads_paused")


def read_again(client: TestClient, page_id: str) -> None:
    client.post(f"/api/pages/{page_id}/reprocess", headers=AUTH).raise_for_status()


def read_queue(client: TestClient) -> dict[str, Any]:
    queue: dict[str, Any] = client.get("/api/status", headers=AUTH).json()["queue"]
    return queue


def launch_the_reread(client: TestClient, document_id: str) -> int:
    document = client.get(f"/api/documents/{document_id}", headers=AUTH).json()
    launch = client.post(
        f"/api/documents/{document_id}/reread", json={"engine": document["readings"]["current_engine"]}, headers=AUTH
    )
    launch.raise_for_status()
    reread_id: int = launch.json()["reread"]["id"]
    return reread_id


def act_on_the_reread(client: TestClient, document_id: str, action: str, reread_id: int) -> None:
    client.post(
        f"/api/documents/{document_id}/reread/{action}", json={"reread_id": reread_id}, headers=AUTH
    ).raise_for_status()


@dataclass(frozen=True)
class QueuesOfARereadOnItsLastPage:
    queue_while_running: dict[str, Any]
    queue_once_paused: dict[str, Any]
    queue_once_resumed: dict[str, Any]
    queue_once_canceled: dict[str, Any]


@dataclass(frozen=True)
class QueuesOfAFinishedReread:
    queue_while_running: dict[str, Any]
    queue_once_read: dict[str, Any]


@dataclass(frozen=True)
class GuardedHealth:
    rule: str
    health: Mapping[str, object]
    relayed_ocr_status: Mapping[str, object]


@dataclass(frozen=True)
class UnreachableSandbox:
    ocr_status: dict[str, Any]
    socket_path: Path


@dataclass(frozen=True)
class StatusAnswer:
    status: int
    ocr_status: dict[str, Any]


@dataclass(frozen=True)
class ReportedVersions:
    health_version: str
    status_version: str


class TestTheStatusRoute:
    class TestTheGetMethod:
        class TestWhenNoSandboxListensOnItsSocket:
            @pytest.fixture(scope="class")
            @classmethod
            def unreachable_sandbox(cls, tmp_path_factory: pytest.TempPathFactory) -> UnreachableSandbox:
                with preparing_settings(tmp_path_factory.mktemp("api")) as settings, build_client(settings) as client:
                    return UnreachableSandbox(
                        client.get("/api/status", headers=AUTH).json()["ocr"], settings.ocr_socket
                    )

            def test_should_report_it_unreachable_for_its_missing_socket(
                self, unreachable_sandbox: UnreachableSandbox
            ) -> None:
                assert unreachable_sandbox.ocr_status == {
                    "reachable": False,
                    "state": "unreachable",
                    "backend": None,
                    "last_error": f"socket {unreachable_sandbox.socket_path} absent",
                    "gpu": None,
                }

        class TestWhenTheSandboxAnswers:
            @pytest.fixture(scope="class")
            @classmethod
            def status(cls, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
                with running_api(tmp_path_factory.mktemp("api")) as api:
                    status: dict[str, Any] = api.client.get("/api/status", headers=AUTH).json()
                    return status

            def test_should_report_its_engine(self, status: dict[str, Any]) -> None:
                assert status["ocr"] == {
                    "reachable": True,
                    "state": "idle",
                    "backend": "fake",
                    "last_error": None,
                    "gpu": None,
                }

            def test_should_report_the_version_of_the_api(self, status: dict[str, Any]) -> None:
                assert status["version"] == __version__

        class TestWhenTheApiWasBuiltWithAVersion:
            VERSION_THE_API_WAS_BUILT_WITH = "9.8.7-dev.6+g5a4b3c2d1e0f"

            @pytest.fixture(scope="class")
            @classmethod
            def reported_versions(cls, tmp_path_factory: pytest.TempPathFactory) -> ReportedVersions:
                with pytest.MonkeyPatch.context() as patch:
                    patch.setattr(scanmylib.app, "__version__", cls.VERSION_THE_API_WAS_BUILT_WITH)
                    with running_api(tmp_path_factory.mktemp("api")) as api:
                        return ReportedVersions(
                            health_version=api.client.get("/api/health").json()["version"],
                            status_version=api.client.get("/api/status", headers=AUTH).json()["version"],
                        )

            def test_should_report_that_version_in_its_health_and_its_status_so_that_a_deploy_can_check_it(
                self, reported_versions: ReportedVersions
            ) -> None:
                assert reported_versions == ReportedVersions(
                    self.VERSION_THE_API_WAS_BUILT_WITH, self.VERSION_THE_API_WAS_BUILT_WITH
                )

        class TestWhenTheSandboxReportsItsGpu:
            REPORTED_HEALTH_BODY = (
                b'{"engine":{"state":"ready","backend":"vllm","last_error":null},'
                b'"gpu":{"name":"Example GPU","memory_used_mb":4410,"memory_total_mb":24576.5}}'
            )
            RELAYED_OCR_MEMBER = (
                '"ocr":{"reachable":true,"state":"ready","backend":"vllm","last_error":null,'
                '"gpu":{"name":"Example GPU","memory_used_mb":4410,"memory_total_mb":24576.5}}'
            )

            @pytest.fixture(scope="class")
            @classmethod
            def status_text(cls, tmp_path_factory: pytest.TempPathFactory) -> str:
                with running_api(tmp_path_factory.mktemp("api")) as api:
                    api.fake_ocr.status_body = cls.REPORTED_HEALTH_BODY
                    return api.client.get("/api/status", headers=AUTH).text

            def test_should_relay_its_fields_in_order_with_each_number_as_the_sandbox_sent_it(
                self, status_text: str
            ) -> None:
                assert self.RELAYED_OCR_MEMBER in status_text

        class TestWhenTheSandboxAnswersWithFieldsOfOtherTypes:
            @pytest.fixture(scope="class")
            @classmethod
            def status_answer(cls, tmp_path_factory: pytest.TempPathFactory) -> StatusAnswer:
                with running_api(tmp_path_factory.mktemp("api")) as api:
                    api.fake_ocr.status_body = json.dumps(
                        {
                            "engine": {"state": 1, "backend": {"a": 1}, "last_error": "x\ud800\n" + "y" * 5000},
                            "gpu": {"name": ["x"], "memory_used_mb": "lots", "memory_total_mb": 24576, "extra": "z"},
                        }
                    ).encode()
                    response = api.client.get("/api/status", headers=AUTH)
                    return StatusAnswer(response.status_code, response.json()["ocr"])

            def test_should_answer_ok(self, status_answer: StatusAnswer) -> None:
                assert status_answer.status == 200

            def test_should_relay_only_its_typed_and_bounded_fields_since_the_phone_reads_them_as_strings(
                self, status_answer: StatusAnswer
            ) -> None:
                assert status_answer.ocr_status == {
                    "reachable": True,
                    "state": None,
                    "backend": None,
                    "last_error": ("x? " + "y" * 5000)[:1000],
                    "gpu": {"name": None, "memory_used_mb": None, "memory_total_mb": 24576},
                }

        class TestWhenTheSandboxAnswersWithValuesOutOfTheirBounds:
            STATE_AND_BACKEND_MAX_CHARACTERS = 32
            GPU_NAME_MAX_CHARACTERS = 128
            OVERLONG_TEXT = "x" * (GPU_NAME_MAX_CHARACTERS + 1)
            READY_ENGINE: ClassVar[Mapping[str, object]] = {"state": "ready", "backend": "vllm", "last_error": None}
            REPORTED_GPU: ClassVar[Mapping[str, object]] = {
                "name": "Example GPU",
                "memory_used_mb": 4410,
                "memory_total_mb": 24576,
            }
            RELAYED_GPU: ClassVar[Mapping[str, object]] = REPORTED_GPU
            RELAYED_READY_ENGINE: ClassVar[Mapping[str, object]] = {"reachable": True, **READY_ENGINE, "gpu": None}
            GUARDED_HEALTHS = (
                GuardedHealth(
                    "a memory in use that is NaN is relayed as null, since JSON has no NaN",
                    {"engine": READY_ENGINE, "gpu": {**REPORTED_GPU, "memory_used_mb": math.nan}},
                    {**RELAYED_READY_ENGINE, "gpu": {**RELAYED_GPU, "memory_used_mb": None}},
                ),
                GuardedHealth(
                    "a total memory that is infinite is relayed as null, since JSON has no Infinity",
                    {"engine": READY_ENGINE, "gpu": {**REPORTED_GPU, "memory_total_mb": math.inf}},
                    {**RELAYED_READY_ENGINE, "gpu": {**RELAYED_GPU, "memory_total_mb": None}},
                ),
                GuardedHealth(
                    "a memory in use that is a boolean is relayed as null, though Python counts it as an integer",
                    {"engine": READY_ENGINE, "gpu": {**REPORTED_GPU, "memory_used_mb": True}},
                    {**RELAYED_READY_ENGINE, "gpu": {**RELAYED_GPU, "memory_used_mb": None}},
                ),
                GuardedHealth(
                    "a state is cut to its bound, so that the sandbox cannot flood the status that the api relays",
                    {"engine": {**READY_ENGINE, "state": OVERLONG_TEXT}},
                    {**RELAYED_READY_ENGINE, "state": OVERLONG_TEXT[:STATE_AND_BACKEND_MAX_CHARACTERS]},
                ),
                GuardedHealth(
                    "a backend is cut to its bound, so that the sandbox cannot flood the status that the api relays",
                    {"engine": {**READY_ENGINE, "backend": OVERLONG_TEXT}},
                    {**RELAYED_READY_ENGINE, "backend": OVERLONG_TEXT[:STATE_AND_BACKEND_MAX_CHARACTERS]},
                ),
                GuardedHealth(
                    "a GPU name is cut to its bound, so that the sandbox cannot flood the status that the api relays",
                    {"engine": READY_ENGINE, "gpu": {**REPORTED_GPU, "name": OVERLONG_TEXT}},
                    {**RELAYED_READY_ENGINE, "gpu": {**RELAYED_GPU, "name": OVERLONG_TEXT[:GPU_NAME_MAX_CHARACTERS]}},
                ),
                GuardedHealth(
                    "an engine that is not an object relays none of its fields",
                    {"engine": [READY_ENGINE]},
                    {**RELAYED_READY_ENGINE, "state": None, "backend": None},
                ),
                GuardedHealth(
                    "a GPU that is not an object is relayed as null",
                    {"engine": READY_ENGINE, "gpu": [REPORTED_GPU]},
                    RELAYED_READY_ENGINE,
                ),
                GuardedHealth(
                    "an empty state is relayed as null, since an empty text says no more than a missing one",
                    {"engine": {**READY_ENGINE, "state": ""}},
                    {**RELAYED_READY_ENGINE, "state": None},
                ),
            )

            @pytest.fixture(scope="class")
            @classmethod
            def relayed_ocr_statuses(cls, tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[str, Any]]:
                relayed_ocr_statuses: dict[str, dict[str, Any]] = {}
                with running_api(tmp_path_factory.mktemp("api")) as api:
                    for guarded_health in cls.GUARDED_HEALTHS:
                        api.fake_ocr.status_body = json.dumps(guarded_health.health).encode()
                        relayed_ocr_statuses[guarded_health.rule] = api.client.get("/api/status", headers=AUTH).json()[
                            "ocr"
                        ]
                return relayed_ocr_statuses

            def test_should_relay_each_field_only_within_its_guard(
                self, relayed_ocr_statuses: dict[str, dict[str, Any]]
            ) -> None:
                mismatches = {
                    guarded_health.rule: relayed_ocr_statuses.get(guarded_health.rule)
                    for guarded_health in self.GUARDED_HEALTHS
                    if relayed_ocr_statuses.get(guarded_health.rule) != guarded_health.relayed_ocr_status
                }
                assert (mismatches, len(relayed_ocr_statuses)) == ({}, len(self.GUARDED_HEALTHS))

        class TestWhenTheSandboxAnswersWithAnUnusableHealth:
            @pytest.fixture(
                scope="class",
                params=[
                    b"[" * 50_000,
                    b'{"engine": {"state": "error", "last_error": "' + b"A" * (1024 * 1024) + b'"}}',
                ],
                ids=["deeply-nested", "oversized"],
            )
            @classmethod
            def status_answer(
                cls, request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
            ) -> StatusAnswer:
                with running_api(tmp_path_factory.mktemp("api")) as api:
                    api.fake_ocr.status_body = request.param
                    response = api.client.get("/api/status", headers=AUTH)
                    return StatusAnswer(response.status_code, response.json()["ocr"])

            def test_should_answer_ok(self, status_answer: StatusAnswer) -> None:
                assert status_answer.status == 200

            def test_should_report_it_unreachable(self, status_answer: StatusAnswer) -> None:
                assert (status_answer.ocr_status["reachable"], status_answer.ocr_status["state"]) == (
                    False,
                    "unreachable",
                )

            def test_should_bound_its_error_to_300_characters(self, status_answer: StatusAnswer) -> None:
                assert len(status_answer.ocr_status["last_error"]) <= 300

        class TestWhenPagesAreInEveryStatusOfTheQueue:
            REFUSAL_STATUS = 400
            REFUSED_PAGE_COUNT = 2
            READ_PAGE_COUNT = 3
            HELD_PAGE_COUNT = 1
            WAITING_PAGE_COUNT = 4

            @pytest.fixture(scope="class")
            @classmethod
            def queue(cls, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
                with running_api(tmp_path_factory.mktemp("api")) as api:
                    client = api.client
                    document_id = create_document(client)
                    api.fake_ocr.fail_next(cls.REFUSAL_STATUS, cls.REFUSED_PAGE_COUNT)
                    for _ in range(cls.REFUSED_PAGE_COUNT + cls.READ_PAGE_COUNT):
                        upload(client, document_id, jpeg()).raise_for_status()
                    wait_until_processed(client, document_id)
                    api.fake_ocr.parses_released.clear()
                    try:
                        upload(client, document_id, jpeg()).raise_for_status()
                        wait_for(lambda: len(api.fake_ocr.requests) > cls.REFUSED_PAGE_COUNT + cls.READ_PAGE_COUNT)
                        for _ in range(cls.WAITING_PAGE_COUNT):
                            upload(client, document_id, jpeg()).raise_for_status()
                        queue: dict[str, Any] = client.get("/api/status", headers=AUTH).json()["queue"]
                    finally:
                        api.fake_ocr.parses_released.set()
                    return queue

            def test_should_count_the_pages_in_each_status_and_no_re_read(self, queue: dict[str, Any]) -> None:
                assert list(queue.items()) == [
                    ("queued", self.WAITING_PAGE_COUNT),
                    ("processing", self.HELD_PAGE_COUNT),
                    ("error", self.REFUSED_PAGE_COUNT),
                    ("done", self.READ_PAGE_COUNT),
                    ("reread_waiting", 0),
                    ("reread_reading", 0),
                    ("reread_failed", 0),
                    ("document_rereads_running", 0),
                    ("document_rereads_paused", 0),
                ]

        class TestWhenReReadsWaitAreBeingReadAndFailed:
            REFUSAL_STATUS = 400
            READ_PAGE_COUNT = 4
            FAILED_PAGE_INDEX = 0
            HELD_PAGE_INDEX = 1
            WAITING_PAGE_INDEXES = (2, 3)

            @pytest.fixture(scope="class")
            @classmethod
            def queue(cls, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
                with running_api(tmp_path_factory.mktemp("api")) as api:
                    client = api.client
                    document_id = create_document(client)
                    page_ids = [upload(client, document_id, jpeg()).json()["id"] for _ in range(cls.READ_PAGE_COUNT)]
                    wait_until_processed(client, document_id)
                    api.fake_ocr.fail_next(cls.REFUSAL_STATUS)
                    read_again(client, page_ids[cls.FAILED_PAGE_INDEX])
                    wait_until_processed(client, document_id)
                    request_count = len(api.fake_ocr.requests)
                    api.fake_ocr.parses_released.clear()
                    try:
                        read_again(client, page_ids[cls.HELD_PAGE_INDEX])
                        wait_for(lambda: len(api.fake_ocr.requests) > request_count)
                        for index in cls.WAITING_PAGE_INDEXES:
                            read_again(client, page_ids[index])
                        queue: dict[str, Any] = client.get("/api/status", headers=AUTH).json()["queue"]
                    finally:
                        api.fake_ocr.parses_released.set()
                    return queue

            def test_should_count_the_re_reads_in_each_state(self, queue: dict[str, Any]) -> None:
                assert [(state, queue[state]) for state in REREAD_STATES] == [
                    ("reread_waiting", len(self.WAITING_PAGE_INDEXES)),
                    ("reread_reading", 1),
                    ("reread_failed", 1),
                ]

            def test_should_count_their_pages_as_read_so_that_the_queue_of_first_readings_stays_apart(
                self, queue: dict[str, Any]
            ) -> None:
                assert [(status, queue[status]) for status in PAGE_STATUSES] == [
                    ("queued", 0),
                    ("processing", 0),
                    ("error", 0),
                    ("done", self.READ_PAGE_COUNT),
                ]

        class TestWhenTheLastPageOfABookSReReadIsBeingRead:
            OTHER_MODEL = "FakeOCR-2"

            @pytest.fixture(scope="class")
            @classmethod
            def queues(cls, tmp_path_factory: pytest.TempPathFactory) -> QueuesOfARereadOnItsLastPage:
                """The book has one page, whose parse is held throughout, so that no request of its re-read waits."""
                with running_api(tmp_path_factory.mktemp("api")) as api:
                    client = api.client
                    document_id = create_document(client, kind="book")
                    upload(client, document_id, jpeg()).raise_for_status()
                    wait_until_processed(client, document_id)
                    api.fake_ocr.model = cls.OTHER_MODEL
                    request_count = len(api.fake_ocr.requests)
                    api.fake_ocr.parses_released.clear()
                    try:
                        reread_id = launch_the_reread(client, document_id)
                        wait_for(lambda: len(api.fake_ocr.requests) > request_count)
                        queue_while_running = read_queue(client)
                        act_on_the_reread(client, document_id, "pause", reread_id)
                        queue_once_paused = read_queue(client)
                        act_on_the_reread(client, document_id, "resume", reread_id)
                        queue_once_resumed = read_queue(client)
                        act_on_the_reread(client, document_id, "cancel", reread_id)
                        queue_once_canceled = read_queue(client)
                    finally:
                        api.fake_ocr.parses_released.set()
                    return QueuesOfARereadOnItsLastPage(
                        queue_while_running, queue_once_paused, queue_once_resumed, queue_once_canceled
                    )

            def test_should_count_it_running_then_paused_then_running_then_in_neither_once_canceled(
                self, queues: QueuesOfARereadOnItsLastPage
            ) -> None:
                assert [
                    [queue[state] for state in DOCUMENT_REREAD_STATES]
                    for queue in (
                        queues.queue_while_running,
                        queues.queue_once_paused,
                        queues.queue_once_resumed,
                        queues.queue_once_canceled,
                    )
                ] == [[1, 0], [0, 1], [1, 0], [0, 0]]

            def test_should_leave_the_counts_of_pages_and_requests_as_they_are_so_that_only_these_tell_another_tab(
                self, queues: QueuesOfARereadOnItsLastPage
            ) -> None:
                request_counts = [*PAGE_STATUSES, *REREAD_STATES]
                assert [
                    [queue[state] for state in request_counts]
                    for queue in (queues.queue_once_paused, queues.queue_once_resumed, queues.queue_once_canceled)
                ] == [[queues.queue_while_running[state] for state in request_counts]] * 3

        class TestWhenABookSReReadReadsItsLastPage:
            OTHER_MODEL = "FakeOCR-2"

            @pytest.fixture(scope="class")
            @classmethod
            def queues(cls, tmp_path_factory: pytest.TempPathFactory) -> QueuesOfAFinishedReread:
                with running_api(tmp_path_factory.mktemp("api")) as api:
                    client = api.client
                    document_id = create_document(client, kind="book")
                    upload(client, document_id, jpeg()).raise_for_status()
                    wait_until_processed(client, document_id)
                    api.fake_ocr.model = cls.OTHER_MODEL
                    request_count = len(api.fake_ocr.requests)
                    api.fake_ocr.parses_released.clear()
                    try:
                        launch_the_reread(client, document_id)
                        wait_for(lambda: len(api.fake_ocr.requests) > request_count)
                        queue_while_running = read_queue(client)
                    finally:
                        api.fake_ocr.parses_released.set()
                    wait_until_processed(client, document_id)
                    return QueuesOfAFinishedReread(queue_while_running, read_queue(client))

            def test_should_count_it_in_neither_state_once_its_last_page_is_read(
                self, queues: QueuesOfAFinishedReread
            ) -> None:
                assert [
                    [queue[state] for state in DOCUMENT_REREAD_STATES]
                    for queue in (queues.queue_while_running, queues.queue_once_read)
                ] == [[1, 0], [0, 0]]
