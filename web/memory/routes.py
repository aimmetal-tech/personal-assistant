from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from web.memory.scheduler import index_status

router = APIRouter(tags=["memory"])


@router.head("/api/index/status", include_in_schema=False)
@router.get("/api/index/status")
async def status(request: Request):
    directory = request.state.directory
    return JSONResponse(index_status(directory))
