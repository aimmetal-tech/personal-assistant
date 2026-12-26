import asyncio
from contextlib import (
    closing,
)

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, Response

from assistant import AssistantError
from assistant.conversations.timeline import Timeline
from assistant.documents import files
from assistant.documents.office import preview
from web.documents.dto import DocumentPreviewDTO, FileDTO, SheetPreviewDTO

router = APIRouter(prefix="/api/files", tags=["documents"])
BINARY = {"schema": {"type": "string", "format": "binary"}}


@router.post(
    "",
    response_model=FileDTO,
    openapi_extra={
        "requestBody": {"required": True, "content": {"application/octet-stream": BINARY}}
    },
)
async def upload(request: Request, conversation_id: str = "main", name: str = ""):
    directory = request.state.directory
    raw = bytearray()
    async for part in request.stream():
        raw.extend(part)
        if len(raw) > 30 * 1024 * 1024:
            raise AssistantError("文件不能超过 30 MB")
    with closing(Timeline(directory, conversation_id)):
        return files.store(directory, conversation_id, name, bytes(raw))


@router.head("/{fid}", include_in_schema=False)
@router.get("/{fid}", response_model=FileDTO)
async def file_metadata(request: Request, fid: str, conversation_id: str = "main"):
    return files.get(request.state.directory, conversation_id, fid)


@router.head("/{fid}/versions", include_in_schema=False)
@router.get("/{fid}/versions", response_model=list[FileDTO])
async def versions(request: Request, fid: str, conversation_id: str = "main"):
    directory = request.state.directory
    row = files.get(directory, conversation_id, fid)
    return files.versions(directory, row)


def file_response(directory, row, disposition):
    return FileResponse(
        files.path(directory, row),
        filename=row["name"],
        content_disposition_type=disposition,
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.head("/{fid}/download", include_in_schema=False)
@router.get(
    "/{fid}/download",
    response_class=FileResponse,
    responses={200: {"content": {"application/octet-stream": BINARY}}},
)
async def download(request: Request, fid: str, conversation_id: str = "main"):
    directory = request.state.directory
    row = files.get(directory, conversation_id, fid)
    return file_response(directory, row, "attachment")


@router.head("/{fid}/preview", include_in_schema=False)
@router.get(
    "/{fid}/preview",
    response_model=DocumentPreviewDTO | SheetPreviewDTO,
    responses={200: {"content": {"image/*": BINARY}}},
)
async def file_preview(
    request: Request,
    fid: str,
    conversation_id: str = "main",
    page: str | None = None,
    thumb: str = "",
    sheet: str | None = None,
    start: str = "0",
    col: str = "0",
):
    directory = request.state.directory
    row = files.get(directory, conversation_id, fid)
    if row["kind"] == "image":
        return file_response(directory, row, "inline")
    if row["kind"] == "xlsx" and sheet is not None:
        return await asyncio.to_thread(
            preview.grid, directory, row, int(sheet), int(start), int(col)
        )
    if page is not None:
        return Response(
            await asyncio.to_thread(preview.render, directory, row, int(page), thumb == "1"),
            media_type="image/jpeg",
        )
    return await asyncio.to_thread(preview.render, directory, row)
