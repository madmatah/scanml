"""Test helpers: images, uploads, clocks, a filesystem that syncs no directory, the api on a fake OCR sandbox, waiting
for the OCR loop, the logs of the store's reconciliation, of the publisher, of the database's copies and of the
set-aside of an earlier database's copies, a page's record, built or read, the record of its current reading, the
journal of a page's readings, and the identity of the library's files."""

from __future__ import annotations

import io
import logging
import os
import shutil
import stat
import struct
import tempfile
import time
import uuid
import zlib
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from scanmylib.adapters.sqlite.catalog import SqliteCatalog
from scanmylib.adapters.sqlite.database import Database
from scanmylib.app import create_app
from scanmylib.application.clock import Clock
from scanmylib.config import Settings
from scanmylib.devtools.fake_ocr import FakeOcrServer
from scanmylib.domain.reading_journal import ReadingChangeRecord
from scanmylib.domain.records import PageRecord, ReadingRecord, RereadRequest

TOKEN = "test-token-0123456789abcdefghijklmnopqrstuvwxyz"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def new_id() -> str:
    return str(uuid.uuid4())


def jpeg(
    width: int = 1200,
    height: int = 1042,
    *,
    orientation: int | None = None,
    color: tuple[int, int, int] = (235, 232, 220),
) -> bytes:
    """A JPEG; with the fake OCR, its height mod 1000 is the page number (see fake_ocr)."""
    image = Image.new("RGB", (width, height), color)
    buffer = io.BytesIO()
    if orientation is None:
        image.save(buffer, "JPEG", quality=85)
    else:
        exif = Image.Exif()
        exif[0x0112] = orientation
        image.save(buffer, "JPEG", quality=85, exif=exif.tobytes())
    return buffer.getvalue()


def png(width: int, height: int, mode: str = "RGB") -> bytes:
    buffer = io.BytesIO()
    Image.new(mode, (width, height)).save(buffer, "PNG")
    return buffer.getvalue()


def encoded(image: Image.Image, fmt: str, **options: object) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, fmt, **options)
    return buffer.getvalue()


def _png_chunk(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))


_PNG_HEADER = b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 48, 8, 2, 0, 0, 0))
_PNG_PIXELS = zlib.compress(b"".join(b"\x00" + b"\x80" * (64 * 3) for _ in range(48)))

#: Corrupt PNGs that Pillow reports with assorted exception types.
CORRUPT_PNGS = {
    # IHDR shorter than 13 bytes (ValueError when opened).
    "truncated-header": b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", b"\x00\x00\x00\x10"),
    # Pixel data that is not a zlib stream (OSError while decoding).
    "corrupt-pixels": _PNG_HEADER + _png_chunk(b"IDAT", b"not a zlib stream") + _png_chunk(b"IEND", b""),
    # Pixel data continued in a chunk with an invalid type (SyntaxError while decoding).
    "invalid-chunk": _PNG_HEADER
    + _png_chunk(b"IDAT", _PNG_PIXELS[:10])
    + b"\x00\x00\x00\x08\x00\x01\x02\x03"
    + _PNG_PIXELS[10:],
}
#: An EXIF block that is not TIFF data: Pillow raises when it is read.
BROKEN_EXIF = b"Exif\x00\x00GARBAGE, NOT TIFF"


def mpo(width: int, height: int) -> bytes:
    """A multi-picture JPEG (phone photo with a depth map or an HDR gain map)."""
    return encoded(
        Image.new("RGB", (width, height), (235, 232, 220)),
        "MPO",
        save_all=True,
        append_images=[Image.new("RGB", (width // 4, height // 4))],
    )


NO_NUMBER = 0  # page_image(NO_NUMBER): the fake OCR finds no page number, whatever the variant


# The fake OCR reads the variant from the last digit of the image's width (fake_ocr.py).
class PageNumberVariant(Enum):
    ARABIC = 0
    TWO_PAGE_SPREAD = 1
    ROMAN = 2
    IN_THE_RUNNING_HEADER = 3
    UNNUMBERED = 4


def page_image(number: int, variant: PageNumberVariant = PageNumberVariant.ARABIC) -> bytes:
    """Scan that the fake OCR reads as page `number` (variant: see fake_ocr)."""
    return jpeg(1200 + variant.value, 1000 + number)


@dataclass(frozen=True)
class FixedClock:
    moment: datetime

    def __post_init__(self) -> None:
        if self.moment.utcoffset() is None:
            raise ValueError("a fixed clock needs a moment with its offset")

    def now(self) -> datetime:
        return self.moment


class AdjustableClock:
    _moment: datetime

    def __init__(self, moment: datetime) -> None:
        self.move_to(moment)

    def now(self) -> datetime:
        return self._moment

    def move_to(self, moment: datetime) -> None:
        if moment.utcoffset() is None:
            raise ValueError("an adjustable clock needs a moment with its offset")
        self._moment = moment


def fail_directory_syncs(monkeypatch: pytest.MonkeyPatch, error_number: int) -> None:
    """Make every sync of a directory fail as a filesystem would, and leave the syncs of files as they are."""
    sync = os.fsync

    def sync_files_only(descriptor: int) -> None:
        if stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise OSError(error_number, os.strerror(error_number))
        sync(descriptor)

    monkeypatch.setattr(os, "fsync", sync_files_only)


@dataclass(frozen=True)
class RunningApi:
    client: TestClient
    fake_ocr: FakeOcrServer
    settings: Settings


def locate_socket(socket_directory: Path) -> Path:
    return socket_directory / "ocr.sock"


def make_settings(directory: Path, socket_directory: Path, *, token: str | None = TOKEN) -> Settings:
    return Settings(
        library_dir=directory / "library",
        library_host_path="/home/user/Documents/ScanMyLib",
        state_dir=directory / "state",
        ocr_socket=locate_socket(socket_directory),
        public_url="http://192.168.1.10:8765",
        apk_path=directory / "app" / "scanmylib.apk",
        web_dir=directory / "web",
        token=token,
        assemble_delay_s=0.05,
        ocr_retry_max_s=0.2,
    )


@contextmanager
def temporary_socket_directory() -> Iterator[Path]:
    # Unix socket paths are limited to ~107 bytes: pytest's tmp_path can be longer.
    path = Path(tempfile.mkdtemp(prefix="sml-", dir="/tmp"))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


@contextmanager
def serving_fake_ocr(socket_path: Path) -> Iterator[FakeOcrServer]:
    server = FakeOcrServer(socket_path)
    server.start()
    try:
        yield server
    finally:
        server.stop()


@contextmanager
def preparing_settings(directory: Path, *, token: str | None = TOKEN) -> Iterator[Settings]:
    with temporary_socket_directory() as socket_directory:
        yield make_settings(directory, socket_directory, token=token)


def build_client(settings: Settings, clock: Clock | None = None) -> TestClient:
    return TestClient(create_app(settings, clock))


@contextmanager
def running_api(directory: Path) -> Iterator[RunningApi]:
    with (
        preparing_settings(directory) as settings,
        serving_fake_ocr(settings.ocr_socket) as fake_ocr,
        build_client(settings) as client,
    ):
        yield RunningApi(client, fake_ocr, settings)


def create_document(client: TestClient, title: str = "Sample Café Guide", **fields: object) -> str:
    document_id = new_id()
    client.put(f"/api/documents/{document_id}", json={"title": title, **fields}, headers=AUTH).raise_for_status()
    return document_id


def upload(
    client: TestClient,
    document_id: str,
    image: bytes,
    *,
    page_id: str | None = None,
    session_id: str | None = None,
    seq: int | None = None,
    captured_at: str | None = None,
    hint: int | None = None,
    headers: dict[str, str] | None = None,
) -> httpx2.Response:
    data = {"page_id": page_id or new_id()}
    if session_id is not None:
        data["session_id"] = session_id
    if seq is not None:
        data["seq"] = str(seq)
    if captured_at is not None:
        data["captured_at"] = captured_at
    if hint is not None:
        data["page_number_hint"] = str(hint)
    return client.post(
        f"/api/documents/{document_id}/pages",
        files={"file": ("scan.jpg", image, "image/jpeg")},
        data=data,
        headers=AUTH if headers is None else headers,
    )


def wait_for[Outcome](
    condition: Callable[[], Outcome | None], timeout_seconds: float = 20.0, interval_seconds: float = 0.05
) -> Outcome:
    deadline = time.monotonic() + timeout_seconds
    while True:
        outcome = condition()
        if outcome:
            return outcome
        if time.monotonic() > deadline:
            raise TimeoutError(f"condition not met in {timeout_seconds} seconds")
        time.sleep(interval_seconds)


def read_until[Reading](
    read: Callable[[], Reading],
    is_reached: Callable[[Reading], bool],
    timeout_seconds: float = 20.0,
    interval_seconds: float = 0.05,
) -> Reading:
    # The last reading comes back on a timeout too, so that the test, which reads it, is the one that fails.
    deadline = time.monotonic() + timeout_seconds
    reading = read()
    while not is_reached(reading) and time.monotonic() < deadline:
        time.sleep(interval_seconds)
        reading = read()
    return reading


def wait_until_assembled(client: TestClient, document_id: str) -> None:
    """Have the api run now the assembly that the document's last change, or the start, asked for: until the next
    change, none writes in its folder, where a test that lists the names would otherwise meet, or not, by an accident
    of timing, the temporary file that an assembly renames."""
    client.get(f"/api/documents/{document_id}/markdown", headers=AUTH).raise_for_status()


PENDING_REREAD_STATES = frozenset({"waiting", "reading"})


def has_pending_reread(page: dict[str, Any]) -> bool:
    return page["reread"] is not None and page["reread"]["state"] in PENDING_REREAD_STATES


def wait_until_processed(client: TestClient, document_id: str, timeout_seconds: float = 20.0) -> dict[str, Any]:
    """Wait until no page of the document is queued or processing, nor waits for its re-read or is being re-read;
    return the document."""

    def settled() -> dict[str, Any] | None:
        document: dict[str, Any] = client.get(f"/api/documents/{document_id}", headers=AUTH).json()
        stats = document["stats"]
        is_settled = (
            stats["queued"] == 0
            and stats["processing"] == 0
            and not any(has_pending_reread(page) for page in document["pages"])
        )
        return document if is_settled else None

    return wait_for(settled, timeout_seconds)


RECONCILIATION_LOGGER = "scanmylib.application.reconciliation"
PUBLISHER_LOGGER = "scanmylib.application.publisher"
DATABASE_COPIES_LOGGER = "scanmylib.application.database_copies"
EARLIER_DATABASE_COPIES_LOGGER = "scanmylib.application.earlier_database_copies"


def capturing_the_reconciliation_s_log() -> AbstractContextManager[list[logging.LogRecord]]:
    return _capturing_the_log_of(RECONCILIATION_LOGGER)


def capturing_the_publisher_s_log() -> AbstractContextManager[list[logging.LogRecord]]:
    return _capturing_the_log_of(PUBLISHER_LOGGER)


def capturing_the_database_copies_log() -> AbstractContextManager[list[logging.LogRecord]]:
    return _capturing_the_log_of(DATABASE_COPIES_LOGGER)


def capturing_the_earlier_database_copies_log() -> AbstractContextManager[list[logging.LogRecord]]:
    return _capturing_the_log_of(EARLIER_DATABASE_COPIES_LOGGER)


@contextmanager
def _capturing_the_log_of(logger_name: str) -> Iterator[list[logging.LogRecord]]:
    records: list[logging.LogRecord] = []

    class RecordsHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    logger = logging.getLogger(logger_name)
    handler = RecordsHandler()
    level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        yield records
    finally:
        logger.setLevel(level)
        logger.removeHandler(handler)


def select_summaries(records: list[logging.LogRecord]) -> list[str]:
    return [record.getMessage() for record in records if record.getMessage().startswith("store reconciled in ")]


def select_messages(records: list[logging.LogRecord], level: int) -> list[str]:
    return [record.getMessage() for record in records if record.levelno == level]


EXAMPLE_CAPTURE_MOMENT = datetime.fromisoformat("2026-10-12T20:15:30+02:00")


def make_page_record(
    *, page_id: str, document_id: str, key: str, status: str, generation: int, reread: RereadRequest | None = None
) -> PageRecord:
    return PageRecord(
        id=page_id,
        document_id=document_id,
        key=key,
        scan_ext="jpg",
        scan_record=None,
        reading_id=None,
        reading_engine=None,
        session_id=None,
        seq=None,
        captured_at=EXAMPLE_CAPTURE_MOMENT.isoformat(),
        captured_ts=EXAMPLE_CAPTURE_MOMENT.timestamp(),
        uploaded_at=EXAMPLE_CAPTURE_MOMENT.isoformat(),
        width=1200,
        height=1600,
        status=status,
        error=None,
        attempts=0,
        generation=generation,
        rotation=0,
        excluded=False,
        hint_number=None,
        manual_number=None,
        detected_numbers=(),
        ocr=None,
        position=None,
        number=None,
        number_source=None,
        duplicate_of=None,
        in_document=False,
        placement=None,
        rank=0,
        reread=reread,
        kept=None,
    )


def read_page_record(settings: Settings, page_id: str) -> PageRecord:
    with closing(Database(settings.db_path)) as database:
        page = SqliteCatalog(database).get_page(page_id)
    if page is None:
        raise LookupError(f"no page {page_id}")
    return page


def read_current_reading_record(settings: Settings, page_id: str) -> ReadingRecord:
    page = read_page_record(settings, page_id)
    if page.reading_id is None:
        raise LookupError(f"the page {page_id} has no current reading")
    with closing(Database(settings.db_path)) as database:
        reading = SqliteCatalog(database).get_reading(page.reading_id)
    if reading is None:
        raise LookupError(f"no reading {page.reading_id}")
    return reading


def read_reading_changes(settings: Settings, page_id: str) -> list[ReadingChangeRecord]:
    with closing(Database(settings.db_path)) as database:
        return SqliteCatalog(database).list_reading_changes(page_id)


FileIdentities = dict[str, tuple[int, int]]


def identify(name: Path) -> tuple[int, int]:
    status = name.lstat()
    return status.st_dev, status.st_ino


def identify_files_under(folder: Path) -> FileIdentities:
    return {path.relative_to(folder).as_posix(): identify(path) for path in folder.rglob("*") if not path.is_dir()}


@dataclass(frozen=True)
class Answer:
    status: int
    body: Any


def capture_answer(response: httpx2.Response) -> Answer:
    return Answer(response.status_code, response.json())


def select_reading_order(document: dict[str, Any]) -> list[dict[str, Any]]:
    return [page for page in document["pages"] if page["in_document"]]


def list_labels(document: dict[str, Any]) -> list[str | None]:
    return [page["page_label"] for page in select_reading_order(document)]
