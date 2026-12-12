"""Application factory: wires the services into the HTTP API."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI

from .adapters.filesystem.database_copy_folder import FilesystemDatabaseCopyFolder
from .adapters.filesystem.library_files import FilesystemLibrary
from .adapters.filesystem.store import FilesystemStore
from .adapters.filesystem.thumbnails import FilesystemThumbnails
from .adapters.filesystem.token_file import load_or_create_token
from .adapters.http_api.dependencies import HttpApiSettings, Services
from .adapters.http_api.fastapi_application import build_fastapi_application
from .adapters.http_api.preview import HtmlPreviews
from .adapters.ocr_sandbox.client import OcrClient
from .adapters.ocr_sandbox.engine import SandboxOcrEngine
from .adapters.pillow_images import PillowImages
from .adapters.sqlite.catalog import SqliteCatalog
from .adapters.sqlite.database import Database, is_database_present
from .adapters.sqlite.database_copier import SqliteDatabaseCopier
from .adapters.sqlite.web_sessions import SqliteWebSessions
from .adapters.system_clock import SystemClock
from .application.access import Access
from .application.clock import Clock
from .application.database_copies import DatabaseCopies
from .application.document_rereads import DocumentRereads
from .application.earlier_database_copies import set_aside_copies_of_an_earlier_database
from .application.library import LibraryService
from .application.ocr_loop import OcrLoop
from .application.page_readings import PageReadings
from .application.publisher import Publisher
from .application.reconciliation import StoreReconciliation
from .config import Settings
from .version import __version__

log = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, clock: Clock | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    clock = clock or SystemClock()
    http_api_settings = HttpApiSettings(
        public_url=settings.public_url,
        apk_path=settings.apk_path,
        web_directory=settings.web_dir,
        library_host_path=settings.library_host_path,
        version=__version__,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        store = FilesystemStore(settings.library_dir)
        # Before the database opens: a library that cannot hold the store stops the api with its database as it was,
        # not upgraded, so that the previous release still opens it.
        store.prepare()
        database_copy_folder = FilesystemDatabaseCopyFolder(settings.library_dir)
        # Before the database is created: a start whose set-aside fails leaves no database, so the next start still
        # sees a new one and tries again.
        set_aside_copies_of_an_earlier_database(
            database_copy_folder, clock, is_database_new=not is_database_present(settings.db_path)
        )
        db = Database(settings.db_path)
        catalog = SqliteCatalog(db)
        images = PillowImages()
        files = FilesystemLibrary(settings.library_dir, clock)
        thumbnails = FilesystemThumbnails(settings.thumbs_dir)
        library = LibraryService(
            catalog,
            files,
            store,
            thumbnails,
            Publisher(files, store, clock),
            clock,
            images,
            assembly_delay_seconds=settings.assemble_delay_s,
        )
        access = Access(load_or_create_token(settings.token_path, settings.token), SqliteWebSessions(db), clock)
        ocr_client = OcrClient(settings.ocr_socket, settings.ocr_timeout_s)
        ocr_engine = SandboxOcrEngine(ocr_client)
        ocr_loop = OcrLoop(
            library, ocr_engine, images, max_side=settings.ocr_max_side, retry_max_s=settings.ocr_retry_max_s
        )
        store_reconciliation = StoreReconciliation(catalog, files, store, library, clock)
        database_copies = DatabaseCopies(
            SqliteDatabaseCopier(db),
            database_copy_folder,
            clock,
            interval_seconds=settings.database_copy_interval_seconds,
        )
        document_rereads = DocumentRereads(catalog, ocr_engine, clock)
        interrupted_readings = library.start()

        def start_reading_pages() -> None:
            ocr_loop.start()
            # Only from now on: a page queued earlier would have the engine loaded on the GPU before the loop can
            # read it, and the loop finds that page when it starts.
            library.add_work_listener(ocr_loop.notify)
            document_rereads.add_work_listener(ocr_loop.notify)

        # The OCR loop starts once the store is reconciled, so that no page is read while its files are looked at.
        store_reconciliation.start(start_reading_pages)
        database_copies.start()
        app.state.services = Services(
            settings=http_api_settings,
            library=library,
            page_readings=PageReadings(catalog, store),
            document_rereads=document_rereads,
            access=access,
            ocr=ocr_engine,
            previews=HtmlPreviews(),
        )
        log.info(
            "ScanMyLib %s: library %s, OCR socket %s, %d interrupted page(s) re-queued, %d interrupted re-read(s)"
            " waiting again",
            __version__,
            settings.library_dir,
            settings.ocr_socket,
            interrupted_readings.requeued_page_count,
            interrupted_readings.waiting_again_reread_count,
        )
        try:
            yield
        finally:
            # Closed in the reverse order, each step even when one before it failed, whose error still stops the api:
            # the last copy comes once nothing writes anymore, so that it holds everything the api wrote, and is taken
            # whatever failed before it.
            async with AsyncExitStack() as shutdown:
                shutdown.callback(db.close)
                shutdown.push_async_callback(database_copies.aclose)
                shutdown.push_async_callback(ocr_client.aclose)
                shutdown.push_async_callback(library.aclose)
                shutdown.push_async_callback(ocr_loop.aclose)
                shutdown.push_async_callback(store_reconciliation.aclose)

    return build_fastapi_application(lifespan, http_api_settings)
