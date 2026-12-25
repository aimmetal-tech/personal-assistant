import asyncio
import json
import os
import shutil
import socket
import subprocess
import webbrowser
from contextlib import (
    asynccontextmanager,
    closing,
    suppress,
)
from pathlib import Path

import uvicorn
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from assistant import AssistantError
from assistant.conversations.timeline import Conflict, Timeline, exclusive
from assistant.models.errors import SERVICE_ERRORS, error_message
from assistant.models.settings import (
    read_settings,
)
from web.accounts import account as account_config
from web.accounts.account import ROOT, Account, AccountRequests
from web.auth.database import database
from web.auth.portal import portal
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
from web.subscriptions.scheduler import Digests, scheduler

STATIC = Path(__file__).parent / "dist"


def create_app(host, *, root=None):
    accounts = AccountRequests()
    runtime_chat = ChatRuntime()
    events = Events()
    titles = Titles(events.publish)
    indexes = IndexTasks(root, events.publish)
    digests = Digests(root, runtime_chat, events.publish)

    def owners():
        if root is None:
            return ["local"]
        with closing(database(root)) as db:
            return [r[0] for r in db.execute("SELECT id FROM users WHERE settings IS NOT NULL")]

    @asynccontextmanager
    async def lifespan(app):
        async with storage(app):
            worker = asyncio.create_task(scheduler(owners, digests.run))
            indexer = asyncio.create_task(indexes.index_loop(owners))
            try:
                yield
            finally:
                tasks = [worker, indexer, *titles.tasks.values(), *indexes.tasks.values()]
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    @asynccontextmanager
    async def storage(app):
        if root is not None:
            with exclusive(root, "web"):
                yield
            return
        with exclusive(account_config.PROFILE, "web"):
            if not read_settings().get("RESETTING"):
                with closing(Timeline(account_config.PROFILE)) as timeline:
                    timeline.recover_all()
            yield

    async def index(request):
        return FileResponse(STATIC / "index.html")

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
            resetting = path == "/api/assistant/reset"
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
            if resetting:
                return await reset.perform(request, saved)
            if path == "/api/index/status":
                return await memory.status(request)
            if "thread" in request.query_params:
                raise AssistantError("网页已更新，请刷新页面")
            if path == "/api/settings/inspector":
                return await inspection.settings(request)
            if path.startswith("/api/context/traces"):
                return await inspection.traces(request)
            if path == "/api/tavily":
                return await settings_routes.tavily(request)
            if path.startswith("/api/subscriptions"):
                return await subscriptions.manage(request)
            if path.startswith("/api/files"):
                return await documents.files_endpoint(request)
            if path == "/api/events":
                return await chat_routes.stream(request)
            if path.startswith("/api/conversations"):
                return await conversation_routes.manage(request)
            if path == "/api/onboarding/greeting":
                return await onboarding.greeting(request)
            if path in (
                "/api/settings/LLM/test",
                "/api/settings/EMBEDDING/test",
                "/api/settings/RERANK/test",
            ):
                return await settings_routes.test_model(request)
            if path in ("/api/profile", "/api/onboarding/complete"):
                return await onboarding.profile_settings(request)
            if request.url.path.startswith("/api/providers"):
                return await settings_routes.providers_endpoint(request)
            if request.method == "GET":
                if request.url.path == "/api/settings":
                    return await settings_routes.settings(request)

                return await conversation_routes.read_history(request)
            if request.url.path == "/api/chat":
                return await chat_routes.send(request)
            return await settings_routes.settings(request)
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

    app = Starlette(
        lifespan=lifespan,
        routes=[
            Route("/", index),
            Route("/settings", index),
            Mount("/assets", app=StaticFiles(directory=STATIC / "assets", check_dir=False)),
            Route("/api/providers", api, methods=["GET", "POST"]),
            Route("/api/providers/detect", api, methods=["POST"]),
            Route("/api/providers/{identifier}", api, methods=["PUT", "DELETE"]),
            Route("/api/assistant/reset", api, methods=["POST"]),
            Route("/api/profile", api, methods=["GET", "PUT"]),
            Route("/api/settings/LLM/test", api, methods=["POST"]),
            Route("/api/settings/EMBEDDING/test", api, methods=["POST"]),
            Route("/api/settings/RERANK/test", api, methods=["POST"]),
            Route("/api/index/status", api, methods=["GET"]),
            Route("/api/onboarding/greeting", api, methods=["POST"]),
            Route("/api/onboarding/complete", api, methods=["POST"]),
            Route("/api/settings/inspector", api, methods=["GET", "PUT"]),
            Route("/api/context/traces", api, methods=["GET", "DELETE"]),
            Route("/api/context/traces/{trace_id:int}", api),
            Route("/api/settings", api),
            Route("/api/settings/{group}", api, methods=["POST"]),
            Route("/api/conversations", api, methods=["GET", "POST"]),
            Route("/api/conversations/{cid}", api, methods=["PATCH", "DELETE"]),
            Route("/api/tavily", api, methods=["GET", "PUT"]),
            Route("/api/subscriptions", api, methods=["GET", "POST", "PUT", "PATCH"]),
            Route("/api/subscriptions/digest", api, methods=["POST"]),
            Route("/api/files", api, methods=["POST"]),
            Route("/api/files/{fid}", api),
            Route("/api/files/{fid}/download", api),
            Route("/api/files/{fid}/preview", api),
            Route("/api/files/{fid}/versions", api),
            Route("/api/events", api),
            Route("/api/history", api),
            Route("/api/chat", api, methods=["POST"]),
        ],
    )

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


def main():
    if not (STATIC / "index.html").is_file():
        frontend = STATIC.parents[1] / "frontend"
        pnpm = shutil.which("pnpm")
        if not pnpm or not frontend.is_dir():
            raise SystemExit("缺少网页构建产物，请在源码目录安装 Node.js 24 和 pnpm")
        subprocess.run([pnpm, "install", "--frozen-lockfile"], cwd=frontend, check=True)
        subprocess.run([pnpm, "build"], cwd=frontend, check=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        host = "127.0.0.1:" + str(sock.getsockname()[1])
        url = f"http://{host}/"
        server = uvicorn.Server(
            uvicorn.Config(create_app(host), access_log=False, proxy_headers=False)
        )
        print(f"私人助理  {url}  ·  Ctrl+C 退出", flush=True)
        webbrowser.open(url)
        with suppress(KeyboardInterrupt):
            server.run(sockets=[sock])


def production():
    app = portal(ROOT, os.environ["PUBLIC_ORIGIN"], create_app(None, root=ROOT))
    uvicorn.run(app, host="0.0.0.0", port=8080, access_log=False, proxy_headers=False)
