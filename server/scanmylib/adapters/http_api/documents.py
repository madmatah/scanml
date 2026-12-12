"""Document routes: CRUD, page order, assembled Markdown/HTML, files and export."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import FileResponse, StreamingResponse

from ...application.document_readings import summarize_document_readings
from ...domain.records import DocumentRecord
from ..zip_archives import iter_zip
from .dependencies import Services, ServicesDep, require_auth, require_uuid
from .schemas import DocumentBody, PageOrderBody
from .serializers import document_json, document_reread_json, page_json, readings_json

router = APIRouter(prefix="/api/documents", dependencies=[Depends(require_auth)])

_FILE_TYPES = {
    ".md": "text/markdown; charset=utf-8",
    ".json": "application/json",
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}


def _document(services: Services, document_id: str) -> DocumentRecord:
    return services.library.require_document(document_id)


async def describe_document_with_pages(services: Services, document: DocumentRecord) -> dict[str, object]:
    # Read together, before the wait for the engine, so that a page landing meanwhile changes neither: the grid and the
    # progress of the book's re-read always tell the same pages pending.
    pages = services.library.list_pages(document.id)
    reread_progress = services.document_rereads.read_progress(document.id)
    readings = await summarize_document_readings(services.ocr, pages)
    return {
        **document_json(document, services.settings.library_host_path),
        "pages": [page_json(page) for page in pages],
        "readings": readings_json(readings),
        "reread": None if reread_progress is None else document_reread_json(reread_progress),
    }


@router.get("")
async def list_documents(services: ServicesDep) -> dict[str, object]:
    library = services.library
    library_host_path = services.settings.library_host_path
    return {"documents": [document_json(document, library_host_path) for document in library.list_documents()]}


@router.put("/{document_id}")
async def put_document(
    document_id: str, body: DocumentBody, response: Response, services: ServicesDep
) -> dict[str, object]:
    require_uuid(document_id, "document id")
    document, created = await services.library.put_document(document_id, body.changes())
    response.status_code = 201 if created else 200
    return document_json(document, services.settings.library_host_path)


@router.get("/{document_id}")
async def get_document(document_id: str, services: ServicesDep) -> dict[str, object]:
    return await describe_document_with_pages(services, _document(services, document_id))


@router.patch("/{document_id}")
async def patch_document(document_id: str, body: DocumentBody, services: ServicesDep) -> dict[str, object]:
    document = services.library.update_document(document_id, body.changes())
    return document_json(document, services.settings.library_host_path)


@router.delete("/{document_id}", status_code=204)
async def delete_document(document_id: str, services: ServicesDep) -> Response:
    if not await services.library.delete_document(document_id):
        raise HTTPException(404, "document not found")
    return Response(status_code=204)


@router.put("/{document_id}/order")
async def put_page_order(document_id: str, body: PageOrderBody, services: ServicesDep) -> dict[str, object]:
    """Reading order chosen by the user; 409 if `page_ids` is not exactly the current reading order."""
    return await describe_document_with_pages(services, services.library.reorder_pages(document_id, body.page_ids))


@router.delete("/{document_id}/order")
async def delete_page_order(document_id: str, services: ServicesDep) -> dict[str, object]:
    """Back to the automatic order (page numbers, scanning sessions)."""
    return await describe_document_with_pages(services, services.library.clear_page_order(document_id))


@router.get("/{document_id}/markdown")
async def document_markdown(document_id: str, services: ServicesDep) -> Response:
    document = _document(services, document_id)
    markdown = await services.library.document_markdown(document)
    return Response(markdown, media_type="text/markdown; charset=utf-8")


@router.get("/{document_id}/html")
async def document_html(document_id: str, services: ServicesDep) -> dict[str, object]:
    document = _document(services, document_id)
    document_sections = await services.library.read_document_sections(document)
    html = await services.previews.render_document_preview(
        document, document_sections.sections, document_sections.markdown_by_page_key
    )
    return {"html": html}


@router.get("/{document_id}/export.zip")
async def export_zip(
    document_id: str,
    services: ServicesDep,
    scans: Annotated[bool, Query(description="include the original photos")] = False,
) -> StreamingResponse:
    document = _document(services, document_id)
    entries = await services.library.export_entries(document, include_scans=scans)
    return StreamingResponse(
        iter_zip(entries),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{document.slug}.zip"'},
    )


@router.get("/{document_id}/files/{path:path}")
async def document_file(document_id: str, path: str, services: ServicesDep) -> FileResponse:
    document = _document(services, document_id)
    file = services.library.document_file(document, path)
    if file is None:
        raise HTTPException(404, "file not found")
    return FileResponse(file, media_type=_FILE_TYPES[file.suffix], headers={"Cache-Control": "no-cache"})
