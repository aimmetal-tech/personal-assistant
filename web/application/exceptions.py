import json

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from assistant.conversations.timeline import Conflict
from assistant.models.errors import SERVICE_ERRORS, error_message


def register_handlers(app: FastAPI):
    @app.exception_handler(HTTPException)
    async def rejected(request, error):
        return JSONResponse(error.detail, status_code=error.status_code, headers=error.headers)

    @app.exception_handler(Conflict)
    async def conflict(request, error):
        return JSONResponse({"error": str(error)}, status_code=409)

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(json.JSONDecodeError)
    @app.exception_handler(UnicodeError)
    async def invalid(request, error):
        return JSONResponse({"error": "请求格式无效"}, status_code=400)

    async def service_error(request, error):
        return JSONResponse({"error": error_message(error)}, status_code=400)

    for exc in SERVICE_ERRORS:
        app.add_exception_handler(exc, service_error)
