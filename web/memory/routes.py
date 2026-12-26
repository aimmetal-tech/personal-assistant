from fastapi import APIRouter, Request

from web.memory.dto import IndexStatusDTO
from web.memory.scheduler import index_status

router = APIRouter(tags=["memory"])


@router.head("/api/index/status", include_in_schema=False)
@router.get("/api/index/status", response_model=IndexStatusDTO, response_model_exclude_unset=True)
async def status(request: Request):
    directory = request.state.directory
    return index_status(directory)
