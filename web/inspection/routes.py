from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from assistant import AssistantError
from assistant.inspection import traces as inspector
from web.inspection.dto import InspectorDTO, TraceEventDTO, TraceGroupDTO

router = APIRouter(tags=["inspection"])


@router.get("/api/settings/inspector", response_model=InspectorDTO)
@router.head("/api/settings/inspector", include_in_schema=False)
async def settings(request: Request):
    return {"enabled": inspector.configure(request.state.directory)}


@router.put("/api/settings/inspector", response_model=InspectorDTO)
async def configure(request: Request, data: InspectorDTO):
    return {"enabled": inspector.configure(request.state.directory, data.enabled)}


@router.delete("/api/context/traces", response_model=dict[str, bool])
async def clear(request: Request):
    inspector.clear(request.state.directory)
    return {}


@router.get("/api/context/traces/{trace_id:int}", response_model=list[TraceEventDTO])
@router.head("/api/context/traces/{trace_id:int}", include_in_schema=False)
async def detail(request: Request, trace_id: int):
    result = inspector.detail(request.state.directory, trace_id, request.state.account is not None)
    if not result:
        return JSONResponse({"error": "记录不存在或已过期"}, status_code=404)
    return result


@router.get("/api/context/traces", response_model=list[TraceGroupDTO])
@router.head("/api/context/traces", include_in_schema=False)
async def traces(request: Request, before: int = 2**63 - 1):
    if not 0 < before < 2**63:
        raise AssistantError("无效游标")
    return inspector.groups(request.state.directory, before)
