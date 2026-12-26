import asyncio
from contextlib import (
    closing,
)

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from assistant import AssistantError
from assistant.conversations.timeline import Timeline
from assistant.documents import files
from assistant.documents.office import preview

router = APIRouter(tags=["documents"])


@router.post("/api/files")
@router.head("/api/files/{fid}", include_in_schema=False)
@router.get("/api/files/{fid}")
@router.head("/api/files/{fid}/download", include_in_schema=False)
@router.get("/api/files/{fid}/download")
@router.head("/api/files/{fid}/preview", include_in_schema=False)
@router.get("/api/files/{fid}/preview")
@router.head("/api/files/{fid}/versions", include_in_schema=False)
@router.get("/api/files/{fid}/versions")
async def files_endpoint(request: Request):
    path = request.url.path
    directory = request.state.directory
    cid = request.query_params.get("conversation_id", "main")
    if request.method == "POST":
        raw = bytearray()
        async for part in request.stream():
            raw.extend(part)
            if len(raw) > 30 * 1024 * 1024:
                raise AssistantError("文件不能超过 30 MB")
        with closing(Timeline(directory, cid)):
            row = files.store(directory, cid, request.query_params.get("name", ""), bytes(raw))
        return JSONResponse(row)
    row = files.get(directory, cid, request.path_params["fid"])
    if path.endswith("/versions"):
        return JSONResponse(files.versions(directory, row))
    if path.endswith(("/download", "/preview")):
        if path.endswith("/preview") and row["kind"] != "image":
            params = request.query_params
            if row["kind"] == "xlsx" and "sheet" in params:
                return JSONResponse(
                    await asyncio.to_thread(
                        preview.grid,
                        directory,
                        row,
                        int(params["sheet"]),
                        int(params.get("start", "0")),
                        int(params.get("col", "0")),
                    )
                )
            if "page" in params:
                return Response(
                    await asyncio.to_thread(
                        preview.render,
                        directory,
                        row,
                        int(params["page"]),
                        params.get("thumb") == "1",
                    ),
                    media_type="image/jpeg",
                )
            return JSONResponse(await asyncio.to_thread(preview.render, directory, row))
        return FileResponse(
            files.path(directory, row),
            filename=row["name"],
            content_disposition_type="inline" if path.endswith("/preview") else "attachment",
            headers={"X-Content-Type-Options": "nosniff"},
        )
    return JSONResponse(row)
