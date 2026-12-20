"""Serve only the local UI and its same-origin API."""

import asyncio
import json
import socket
import sqlite3
import webbrowser
from contextlib import closing, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import uvicorn
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route

from assistant import AssistantError
from assistant.__main__ import SERVICE_ERRORS, error_message
from assistant.embeddings import OLLAMA_MODEL, embedding_client
from assistant.graph import assistant, valid_history
from assistant.model import chat_model
from assistant.settings import DEFAULT_PANEL, GROUPS, read_settings, service, write_settings
from evals.judge.client import Endpoint

STATIC = Path(__file__).parent
PROFILE = Path(".local/profile")


def public_settings():
    saved = read_settings()
    result = {}
    for group, names in GROUPS.items():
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
            "model": values.get(model, DEFAULT_PANEL if group == "JUDGE" else ""),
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
        if group != "JUDGE":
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
            elif group == "JUDGE":
                saved[model] = Endpoint.configured(saved).panel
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


async def history(thread):
    path = PROFILE / "checkpoints.sqlite"
    if not path.exists():
        return []
    with closing(sqlite3.connect(PROFILE / "memory.sqlite")) as db:
        revoked = {r[0] for r in db.execute("SELECT source FROM processed WHERE revoked=1")}
    async with AsyncSqliteSaver.from_conn_string(str(path)) as cp:
        rows = await cp.conn.execute_fetchall(
            "SELECT thread_id FROM checkpoints WHERE checkpoint_ns='' "
            "GROUP BY thread_id ORDER BY MAX(checkpoint_id) DESC"
        )
        result = []
        for (name,) in rows:
            if thread and name != thread:
                continue
            checkpoint = await cp.aget({"configurable": {"thread_id": name}})
            state = checkpoint["channel_values"]
            visible = valid_history(
                state.get("messages", []), state.get("dependencies", {}), revoked
            )
            messages = [
                {"role": m.type, "text": m.text}
                for m in visible
                if m.type == "human" or (m.type == "ai" and not m.tool_calls)
            ]
            if messages:
                row = {"id": name, "title": messages[0]["text"][:48]}
                if thread:
                    row["messages"] = messages
                result.append(row)
        return result


async def chat(data):
    text, thread = data.get("text"), data.get("thread")
    if not isinstance(text, str) or not text.strip() or not isinstance(thread, str) or not thread:
        raise AssistantError("请填写会话和消息")
    day = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
    async with assistant(PROFILE, settings=read_settings()) as app:
        try:
            reply = await app.turn(text.strip(), thread, day)
        except SERVICE_ERRORS as error:
            message = error_message(error)
            done = [f"{t['name']} #{t['id']}" for t in app.trace["tools"] if t["ok"] and "id" in t]
            if done:
                message += "。已确认写入 " + "、".join(done) + "，请只补未完成的步骤。"
            return JSONResponse({"error": message}, status_code=400)
    return JSONResponse({"reply": reply})


def create_app(host):
    lock = asyncio.Lock()

    async def index(request):
        return FileResponse(STATIC / (request.url.path[1:] or "index.html"))

    async def api(request: Request):
        if request.headers.get("x-assistant") != "web":
            return JSONResponse({"error": "请从本机页面访问"}, status_code=403)
        async with lock:
            try:
                if request.method == "GET":
                    if request.url.path == "/api/settings":
                        return JSONResponse(public_settings())
                    return JSONResponse(await history(request.query_params.get("thread")))
                data = await request.json()
                if not isinstance(data, dict):
                    raise AssistantError("请求格式无效")
                if request.url.path == "/api/chat":
                    return await chat(data)
                group = request.path_params["group"]
                if group not in GROUPS:
                    raise AssistantError("未知服务")
                return JSONResponse(await change_settings(group, data))
            except (json.JSONDecodeError, UnicodeError):
                return JSONResponse({"error": "请求格式无效"}, status_code=400)
            except SERVICE_ERRORS as error:
                return JSONResponse({"error": error_message(error)}, status_code=400)

    app = Starlette(
        routes=[
            *(Route(path, index) for path in ("/", "/style.css", "/app.js")),
            Route("/api/settings", api),
            Route("/api/settings/{group}", api, methods=["POST"]),
            Route("/api/history", api),
            Route("/api/chat", api, methods=["POST"]),
        ]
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
