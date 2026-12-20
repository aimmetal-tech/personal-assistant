"""Serve only the local UI and its same-origin API."""

import asyncio
import json
import socket
import sqlite3
import webbrowser
from contextlib import asynccontextmanager, closing, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route

from assistant import AssistantError
from assistant.__main__ import SERVICE_ERRORS, error_message
from assistant.embeddings import OLLAMA_MODEL, embedding_client
from assistant.graph import assistant
from assistant.intent import endpoint as intent_endpoint
from assistant.model import chat_model
from assistant.settings import GROUPS, read_settings, service, write_settings
from assistant.timeline import Conflict, Timeline, exclusive

STATIC = Path(__file__).parent
PROFILE = Path(".local/profile")
DAILY = ("LLM", "EMBEDDING", "INTENT")


def public_settings():
    saved = read_settings()
    result = {}
    for group in DAILY:
        names = GROUPS[group]
        values = service(group, saved=saved)
        base, key, model = names[:3]
        address = values.get(base, "")
        if address:
            try:
                url = httpx.URL(address)
                if url.userinfo or url.query or url.fragment:
                    address = ""
            except httpx.InvalidURL:
                address = ""
        result[group] = {
            "url": address,
            "keySet": bool(values.get(key)),
            "saved": any(name in saved for name in names),
            "model": values.get(model, ""),
        }
        if group == "EMBEDDING":
            local = not any(values.get(name) for name in names[:3])
            result[group]["local"] = local
            if local:
                result[group]["model"] = values.get("OLLAMA_MODEL", OLLAMA_MODEL)
    return result


async def change_settings(group, data):
    saved = read_settings()
    previous = service(group, saved=saved)
    names = GROUPS[group]
    for name in names:
        saved.pop(name, None)
    if data.get("reset") is not True:
        base, key, model = names[:3]
        url, secret, value = data.get("url", ""), data.get("key", ""), data.get("model")
        if not isinstance(url, str) or not isinstance(secret, str):
            raise AssistantError("服务地址或密钥格式无效")
        if not isinstance(value, str) or not value.strip():
            raise AssistantError("请填写模型名称")
        value = value.strip()
        if group == "EMBEDDING" and data.get("local") is True:
            saved["OLLAMA_MODEL"] = value
        else:
            url = url.strip().rstrip("/")
            if not secret and url == previous.get(base, "").rstrip("/"):
                secret = previous.get(key, "")
            if not url or not secret:
                raise AssistantError("请填写服务地址和 API 密钥，更换地址需重新输入密钥")
            saved.update({base: url, key: secret, model: value})
            if group == "LLM":
                chat_model(settings=saved)
            elif group == "INTENT":
                intent_endpoint(url, secret)
    if group == "EMBEDDING":
        async with embedding_client(settings=saved) as client:
            memory = PROFILE / "memory.sqlite"
            if memory.exists():
                with closing(sqlite3.connect(memory)) as db:
                    if db.execute(
                        "SELECT 1 FROM facts WHERE model<>?", (client.identity,)
                    ).fetchone():
                        raise AssistantError("已有记忆使用其他嵌入模型，请保留原配置。")
    try:
        write_settings(saved)
    except OSError:
        raise AssistantError("无法写入 ~/.personal_assistant/config.json") from None
    return public_settings()


async def chat(timeline, source, text):
    reply = timeline.receipt(source, text)
    if reply is None:
        day = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
        async with assistant(PROFILE, settings=read_settings(), timeline=timeline) as app:
            try:
                reply = await app.turn(text, "web:main", day, source=source)
            except Conflict:
                raise
            except SERVICE_ERRORS as error:
                message = error_message(error)
                done = list(
                    dict.fromkeys(
                        f"{t['name']} #{t['id']}"
                        for t in app.trace["tools"]
                        if t["ok"] and "id" in t
                    )
                )
                if done:
                    message += "。已确认写入 " + "、".join(done) + "，请只补未完成的步骤。"
                return JSONResponse({"error": message}, status_code=400)
    seq = timeline.db.execute("SELECT seq FROM web_turns WHERE source=?", (source,)).fetchone()[0]
    if source in timeline.revoked():
        return JSONResponse({"reply": "已处理遗忘请求。", "seq": seq, "forgotten": True})
    return JSONResponse({"reply": reply, "seq": seq})


def create_app(host):
    lock = asyncio.Lock()
    pending = set()

    @asynccontextmanager
    async def lifespan(app):
        with exclusive(PROFILE, "web"), closing(Timeline(PROFILE)) as timeline:
            timeline.recover()
            app.state.timeline = timeline
            yield

    async def index(request):
        return FileResponse(STATIC / (request.url.path[1:] or "index.html"))

    async def api(request: Request):
        if request.headers.get("x-assistant") != "web":
            return JSONResponse({"error": "请从本机页面访问"}, status_code=403)
        timeline = request.app.state.timeline
        try:
            if "thread" in request.query_params:
                raise AssistantError("网页已更新，请刷新页面")
            if request.method == "GET":
                if request.url.path == "/api/settings":
                    return JSONResponse(public_settings())
                before = request.query_params.get("before")
                if before is not None and (
                    not before.isascii()
                    or not before.isdecimal()
                    or len(before) > 19
                    or not 0 < int(before) < 2**63
                ):
                    raise AssistantError("无效的历史游标")
                return JSONResponse(timeline.history(int(before) if before else None))
            data = await request.json()
            if not isinstance(data, dict):
                raise AssistantError("请求格式无效")
            if request.url.path == "/api/chat":
                if "thread" in data:
                    raise AssistantError("网页已更新，请刷新页面")
                text = data.get("text")
                if not isinstance(text, str) or not text.strip():
                    raise AssistantError("请填写消息")
                key = data.get("request_id")
                if not isinstance(key, str):
                    raise AssistantError("缺少请求 ID")
                try:
                    source = "web:" + str(UUID(key))
                except ValueError:
                    raise AssistantError("请求 ID 无效") from None
                if source in pending:
                    return JSONResponse({"error": "消息正在处理", "pending": True}, status_code=409)
                pending.add(source)
                try:
                    async with lock:
                        return await chat(timeline, source, text.strip())
                finally:
                    pending.remove(source)
            group = request.path_params["group"]
            if group not in DAILY:
                raise AssistantError("未知服务")
            async with lock:
                return JSONResponse(await change_settings(group, data))
        except (json.JSONDecodeError, UnicodeError):
            return JSONResponse({"error": "请求格式无效"}, status_code=400)
        except Conflict as error:
            return JSONResponse({"error": str(error)}, status_code=409)
        except SERVICE_ERRORS as error:
            return JSONResponse({"error": error_message(error)}, status_code=400)

    app = Starlette(
        lifespan=lifespan,
        routes=[
            *(Route(path, index) for path in ("/", "/style.css", "/app.js")),
            Route("/api/settings", api),
            Route("/api/settings/{group}", api, methods=["POST"]),
            Route("/api/history", api),
            Route("/api/chat", api, methods=["POST"]),
        ],
    )

    async def local_only(request, call_next):
        origin = request.headers.get("origin")
        if request.headers.get("host") != host or (
            origin is not None and origin != "http://" + host
        ):
            return JSONResponse({"error": "不允许跨站访问"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        return response

    app.add_middleware(BaseHTTPMiddleware, dispatch=local_only)
    return app


def main():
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
