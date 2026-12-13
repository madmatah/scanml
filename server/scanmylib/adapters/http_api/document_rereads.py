"""The routes of a book's re-read: its preview, its launch, its pause, its resume and its cancel."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from .dependencies import ServicesDep, require_auth
from .documents import describe_document_with_pages
from .schemas import DocumentRereadActionBody, DocumentRereadBody
from .serializers import reread_preview_json

router = APIRouter(prefix="/api/documents", dependencies=[Depends(require_auth)])


@router.get("/{document_id}/reread-preview")
async def preview_reread(document_id: str, services: ServicesDep) -> dict[str, object]:
    """409 while the engine cannot be reached or names none."""
    return reread_preview_json(await services.document_rereads.preview(document_id))


@router.post("/{document_id}/reread", status_code=202)
async def launch_reread(document_id: str, body: DocumentRereadBody, services: ServicesDep) -> dict[str, object]:
    """409 while the engine cannot be reached or names none, when it is not the one in the body, while a re-read of the
    book is under way, and when no page of the book is to be re-read."""
    await services.document_rereads.launch(document_id, body.engine.identity(), includes_kept=body.include_kept)
    return await describe_document_with_pages(services, services.library.require_document(document_id))


@router.post("/{document_id}/reread/pause")
async def pause_reread(document_id: str, body: DocumentRereadActionBody, services: ServicesDep) -> dict[str, object]:
    """409 while no re-read of the book is under way, or when the one under way is not the one in the body."""
    services.document_rereads.pause(document_id, body.reread_id)
    return await describe_document_with_pages(services, services.library.require_document(document_id))


@router.post("/{document_id}/reread/resume")
async def resume_reread(document_id: str, body: DocumentRereadActionBody, services: ServicesDep) -> dict[str, object]:
    """409 while no re-read of the book is under way, or when the one under way is not the one in the body."""
    services.document_rereads.resume(document_id, body.reread_id)
    return await describe_document_with_pages(services, services.library.require_document(document_id))


@router.post("/{document_id}/reread/cancel")
async def cancel_reread(document_id: str, body: DocumentRereadActionBody, services: ServicesDep) -> dict[str, object]:
    """409 while no re-read of the book is under way, or when the one under way is not the one in the body."""
    services.document_rereads.cancel(document_id, body.reread_id)
    return await describe_document_with_pages(services, services.library.require_document(document_id))
