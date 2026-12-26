import json

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from assistant.conversations.timeline import Conflict
from assistant.models.errors import SERVICE_ERRORS, error_message


class ErrorDTO(BaseModel):
    error: str
    reset: bool = False
    pending: bool = False


def register_handlers(app: FastAPI):
    @app.exception_handler(HTTPException)
    async def rejected(request, error):
        return JSONResponse(error.detail, status_code=error.status_code, headers=error.headers)

    @app.exception_handler(Conflict)
    async def conflict(request, error):
        return JSONResponse({"error": str(error)}, status_code=409)

    @app.exception_handler(RequestValidationError)
    async def invalid_fields(request, error):
        first = error.errors()[0]
        loc = first["loc"]
        field = loc[1] if len(loc) > 1 else None
        path = request.url.path
        message = "请求格式无效"
        if path.startswith("/api/auth/"):
            message = {
                "email": "请填写邮箱",
                "password": "邮箱或密码错误"
                if path.endswith("/login")
                else "密码须为 15 至 128 个字符",
                "code": "请填写六位验证码",
                "token": "请完成人机验证",
            }.get(field, message)
        elif path == "/api/chat":
            message = {
                "request_id": "缺少请求 ID",
                "text": "请填写消息",
                "attachments": "每次最多上传五个不同附件",
                "conversation_id": "对话 ID 无效",
                "page_context": "页面位置无效，请刷新页面",
            }.get(field, message)
        elif path == "/api/assistant/reset":
            message = "请确认重置夸夸"
        elif path.startswith("/api/providers"):
            message = "服务商配置格式无效"
        elif path == "/api/profile":
            message = "引导资料格式无效"
        elif path == "/api/settings/inspector":
            message = "请选择是否记录上下文"
        elif path == "/api/subscriptions":
            message = {
                "POST": "请选择信息源",
                "PATCH": "订阅参数无效",
                "PUT": "请检查日报时间与关注方向",
            }.get(request.method, message)
        return JSONResponse({"error": message}, status_code=400)

    @app.exception_handler(json.JSONDecodeError)
    @app.exception_handler(UnicodeError)
    async def invalid(request, error):
        return JSONResponse({"error": "请求格式无效"}, status_code=400)

    async def service_error(request, error):
        return JSONResponse({"error": error_message(error)}, status_code=400)

    for exc in SERVICE_ERRORS:
        app.add_exception_handler(exc, service_error)
