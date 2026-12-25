import json

from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from assistant import AssistantError
from assistant.conversations.timeline import Conflict
from assistant.models.errors import SERVICE_ERRORS, error_message
from assistant.models.settings import (
    read_settings,
)
from web import STATIC
from web.accounts import account as account_config
from web.accounts.account import Account, AccountRequests
from web.application.lifespan import lifespan
from web.chat import routes as chat_routes
from web.chat.events import Events
from web.chat.runtime import ChatRuntime
from web.conversations import routes as conversation_routes
from web.conversations.titles import Titles
from web.documents import routes as documents
from web.inspection import routes as inspection
from web.memory import routes as memory
from web.memory.scheduler import IndexTasks
from web.onboarding import routes as onboarding
from web.reset import reset
from web.settings import routes as settings_routes
from web.subscriptions import routes as subscriptions
from web.subscriptions.scheduler import Digests


def create_app(host, *, root=None):
    accounts = AccountRequests()
    runtime_chat = ChatRuntime()
    events = Events()
    titles = Titles(events.publish)
    indexes = IndexTasks(root, events.publish)
    digests = Digests(root, runtime_chat, events.publish)

    async def index(request):
        return FileResponse(STATIC / "index.html")

    def protected(handler):
        async def api(request: Request):
            if request.headers.get("x-assistant") != "web":
                return JSONResponse({"error": "请从本机页面访问"}, status_code=403)
            account = None
            uid = "local"
            if root is not None:
                uid = request.state.uid
                if request.headers.get("x-account") != uid:
                    return JSONResponse({"error": "登录账号已变更，请刷新"}, status_code=401)
                account = Account(root, request.state.accounts, uid)
            directory = account.root if account else account_config.PROFILE

            request.state.uid = uid
            request.state.directory = directory
            request.state.account = account
            lock = runtime_chat.lock(uid, "main")
            config_lock = accounts.config_lock(uid)
            request.state.config_lock = config_lock
            request.state.main_lock = lock
            accounts.active[uid] += 1
            try:
                path = request.url.path
                resetting = handler is reset.perform
                if resetting:
                    data = await request.json()
                    if not isinstance(data, dict) or data.get("confirm") is not True:
                        raise AssistantError("请确认重置夸夸")
                saved = account.load() if account else read_settings()
                instance = saved.get("WEB_INSTANCE", "")
                if saved.get("RESETTING"):
                    if saved["RESETTING"] != (account.uid if account else str(directory.resolve())):
                        raise AssistantError("请先在原资料目录完成夸夸重置")
                    reset.reset_assistant(directory, account, instance, saved)
                if (
                    not (path == "/api/profile" and request.method == "GET")
                    and request.headers.get("x-kuakua-instance", "") != instance
                ):
                    return JSONResponse(
                        {"error": "夸夸已重置，请刷新页面", "reset": True}, status_code=409
                    )
                if handler is reset.perform:
                    return await handler(request, saved)
                if handler is not memory.status and "thread" in request.query_params:
                    raise AssistantError("网页已更新，请刷新页面")
                return await handler(request)
            except (json.JSONDecodeError, UnicodeError):
                return JSONResponse({"error": "请求格式无效"}, status_code=400)
            except Conflict as error:
                return JSONResponse({"error": str(error)}, status_code=409)
            except SERVICE_ERRORS as error:
                return JSONResponse({"error": error_message(error)}, status_code=400)

            finally:
                accounts.active[uid] -= 1
                if not accounts.active[uid]:
                    del accounts.active[uid]

        return api

    app = Starlette(
        lifespan=lifespan,
        routes=[
            Route("/", index),
            Route("/settings", index),
            Mount("/assets", app=StaticFiles(directory=STATIC / "assets", check_dir=False)),
            Route(
                "/api/providers",
                protected(settings_routes.providers_endpoint),
                methods=["GET", "POST"],
            ),
            Route(
                "/api/providers/detect",
                protected(settings_routes.providers_endpoint),
                methods=["POST"],
            ),
            Route(
                "/api/providers/{identifier}",
                protected(settings_routes.providers_endpoint),
                methods=["PUT", "DELETE"],
            ),
            Route("/api/assistant/reset", protected(reset.perform), methods=["POST"]),
            Route("/api/profile", protected(onboarding.profile_settings), methods=["GET", "PUT"]),
            Route(
                "/api/settings/LLM/test", protected(settings_routes.test_model), methods=["POST"]
            ),
            Route(
                "/api/settings/EMBEDDING/test",
                protected(settings_routes.test_model),
                methods=["POST"],
            ),
            Route(
                "/api/settings/RERANK/test", protected(settings_routes.test_model), methods=["POST"]
            ),
            Route("/api/index/status", protected(memory.status), methods=["GET"]),
            Route("/api/onboarding/greeting", protected(onboarding.greeting), methods=["POST"]),
            Route(
                "/api/onboarding/complete", protected(onboarding.profile_settings), methods=["POST"]
            ),
            Route(
                "/api/settings/inspector", protected(inspection.settings), methods=["GET", "PUT"]
            ),
            Route("/api/context/traces", protected(inspection.traces), methods=["GET", "DELETE"]),
            Route("/api/context/traces/{trace_id:int}", protected(inspection.traces)),
            Route("/api/settings", protected(settings_routes.settings)),
            Route("/api/settings/{group}", protected(settings_routes.settings), methods=["POST"]),
            Route(
                "/api/conversations", protected(conversation_routes.manage), methods=["GET", "POST"]
            ),
            Route(
                "/api/conversations/{cid}",
                protected(conversation_routes.manage),
                methods=["PATCH", "DELETE"],
            ),
            Route("/api/tavily", protected(settings_routes.tavily), methods=["GET", "PUT"]),
            Route(
                "/api/subscriptions",
                protected(subscriptions.manage),
                methods=["GET", "POST", "PUT", "PATCH"],
            ),
            Route("/api/subscriptions/digest", protected(subscriptions.manage), methods=["POST"]),
            Route("/api/files", protected(documents.files_endpoint), methods=["POST"]),
            Route("/api/files/{fid}", protected(documents.files_endpoint)),
            Route("/api/files/{fid}/download", protected(documents.files_endpoint)),
            Route("/api/files/{fid}/preview", protected(documents.files_endpoint)),
            Route("/api/files/{fid}/versions", protected(documents.files_endpoint)),
            Route("/api/events", protected(chat_routes.stream)),
            Route("/api/history", protected(conversation_routes.read_history)),
            Route("/api/chat", protected(chat_routes.send), methods=["POST"]),
        ],
    )

    app.state.root = root
    app.state.digests = digests
    app.state.indexes = indexes
    app.state.chat = runtime_chat
    app.state.events = events
    app.state.titles = titles
    app.state.requests = accounts

    async def local_only(request, call_next):
        origin = request.headers.get("origin")
        if request.headers.get("host") != host or (
            origin is not None and origin != "http://" + host
        ):
            return JSONResponse({"error": "不允许跨站访问"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' blob:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        return response

    if root is None:
        app.add_middleware(BaseHTTPMiddleware, dispatch=local_only)
    return app
