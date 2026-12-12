"""Shared services and FastAPI dependencies of the routes."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from fastapi import Depends, HTTPException, Request

from ...application.access import Access
from ...application.document_rereads import DocumentRereads
from ...application.library import LibraryService
from ...application.ocr_engine import OcrEngineMonitor
from ...application.page_readings import PageReadings
from ...domain.text import is_uuid
from .authentication import check_credential
from .preview import HtmlPreviews


@dataclass(frozen=True)
class HttpApiSettings:
    public_url: str
    apk_path: Path
    web_directory: Path
    library_host_path: str
    version: str


@dataclass(frozen=True)
class Services:
    settings: HttpApiSettings
    library: LibraryService
    page_readings: PageReadings
    document_rereads: DocumentRereads
    access: Access
    ocr: OcrEngineMonitor
    previews: HtmlPreviews


# Dependencies are coroutines so that they run on the event loop thread, the
# only one allowed to use the database connection (sync ones run in a pool).
async def get_services(request: Request) -> Services:
    services: Services = request.app.state.services
    return services


async def require_auth(request: Request) -> None:
    services: Services = request.app.state.services
    check_credential(request, services.access)


ServicesDep = Annotated[Services, Depends(get_services)]


def require_uuid(value: str, field: str) -> str:
    if not is_uuid(value):
        raise HTTPException(422, f"{field} must be a lowercase hyphenated UUID")
    return value


def public_url(services: Services, request: Request) -> str:
    """URL the phone uses to reach this server (PUBLIC_URL, else this request's origin)."""
    return services.settings.public_url or str(request.base_url).rstrip("/")
