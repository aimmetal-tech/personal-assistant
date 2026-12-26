from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from assistant import AssistantError
from assistant.inspection import traces as inspector

router = APIRouter(tags=["inspection"])


@router.head("/api/settings/inspector", include_in_schema=False)
@router.get("/api/settings/inspector")
@router.put("/api/settings/inspector")
async def settings(request: Request):
    directory = request.state.directory
    enabled = None
    if request.method == "PUT":
        body = await request.json()
        if not isinstance(body, dict) or type(body.get("enabled")) != bool:
            raise AssistantError("请选择是否记录上下文")
        enabled = body["enabled"]
    return JSONResponse({"enabled": inspector.configure(directory, enabled)})


@router.head("/api/context/traces", include_in_schema=False)
@router.get("/api/context/traces")
@router.delete("/api/context/traces")
@router.head("/api/context/traces/{trace_id:int}", include_in_schema=False)
@router.get("/api/context/traces/{trace_id:int}")
async def traces(request: Request):
    directory = request.state.directory
    account = request.state.account
    if request.method == "DELETE":
        inspector.clear(directory)
        return JSONResponse({})
    if "trace_id" in request.path_params:
        result = inspector.detail(directory, request.path_params["trace_id"], account is not None)
        if not result:
            return JSONResponse({"error": "记录不存在或已过期"}, status_code=404)
        return JSONResponse(result)
    before = int(request.query_params.get("before", 2**63 - 1))
    if not 0 < before < 2**63:
        raise AssistantError("无效游标")
    return JSONResponse(inspector.groups(directory, before))
