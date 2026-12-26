"""Disposable loopback test harness. Never packaged in the production image."""

import asyncio
import json
import os
import re
import tempfile
from contextvars import ContextVar
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn
from cryptography.fernet import Fernet
from fastapi.responses import JSONResponse
from langchain_core.messages import AIMessage

from assistant.checkpoints.do import WebMessageDO, WebTurnDO
from assistant.database.do import CounterDO
from assistant.database.session import session
from tests.accounts import clear_accounts
from web.application.app import create_app
from web.auth.do import UserDO

PORT = int(os.environ.get("PREVIEW_PORT", "8766"))
FRONTEND_PORT = int(os.getenv("PREVIEW_FRONTEND_PORT", "3000"))
LOCAL = f"http://127.0.0.1:{FRONTEND_PORT}"
code = ContextVar("preview", default=None)


def mock(req):
    if req.url.host == "challenges.cloudflare.com":
        return httpx.Response(200, json={"success": True, "hostname": "preview.test"})
    assert req.url.host == "api.resend.com"
    message = json.loads(req.content)
    code.get()["preview"] = re.search(r"[0-9]{6}", message["text"])[0]
    return httpx.Response(200)


def seed_history(root):
    uid = "a" * 32
    with session(None) as db:
        db.add(UserDO(id=uid, email="history@example.com"))
    with session(root / "users" / uid) as db:
        db.add(CounterDO(name="web_turns", value=1000))
        db.add(CounterDO(name="web_messages", value=2000))
        db.add_all(
            WebMessageDO(
                id=2 * n - 1 + pos,
                source=str(n),
                position=pos,
                role=role,
                content=content,
            )
            for n in range(1, 1001)
            for pos, (role, content) in enumerate(
                [("human", f"第 {n} 条记录"), ("ai", "回复内容。 " * (1 + n % 18))]
            )
        )
        db.add_all(
            WebTurnDO(
                seq=n,
                source=str(n),
                request=f"第 {n} 条记录",
                reply="回复内容。 " * (1 + n % 18),
                status="done",
                day=(date(2026, 1, 1) + timedelta(days=(n - 1) // 10)).isoformat(),
                updated=n,
            )
            for n in range(1, 1001)
        )


async def preview_reply(saved, *, opening=None, name=None):
    if name is None:
        return "你好呀，很高兴认识你！你想给我起个什么名字？"
    return f"我喜欢{name}这个名字！"


async def preview_chat(timeline, source, text, settings, account):
    from assistant.inspection import traces as inspector

    state = timeline.begin(source, text, date.today().isoformat())
    inspector.record(
        {
            "stage": "preview",
            "page": timeline.page_snapshot,
            "messages": [{"role": "user", "content": text}],
        }
    )
    if text == "办公文件验收":
        from assistant.agent.webtools import web_tools

        tools = web_tools(timeline, settings)
        for skill, action, params in [
            ("word", "word_create", {"blocks": [{"type": "heading", "text": "验收"}]}),
            ("powerpoint", "ppt_create", {"slides": [{"title": "汇报"}, {"title": "展望"}]}),
            (
                "excel",
                "excel_create",
                {"sheets": [{"name": "样表", "rows": [["月份", "数据"], ["一月", 10]]}]},
            ),
        ]:
            await tools["load_skill"].ainvoke({"skill": skill})
            await tools[action].ainvoke({"params": params})
    stages = ["thinking", "reply"]
    if text == "SSE测试":
        stages = ["waiting", "thinking", "tool_input", "note", "reply"]
    for phase in stages:
        timeline.set_activity(phase)
        await asyncio.sleep(0.8 if text == "SSE测试" else 0.4)
    reply = "收到：" + text
    timeline.finish({**state, "source": source, "messages": [AIMessage(reply)], "dependencies": {}})
    return JSONResponse({"reply": reply})


def serve(root):
    os.environ.update(REDIS_URL="", REDIS_CACHE_ENCRYPTION_KEY="")
    key = (
        "PREVIEW_SITE_DATABASE_URL"
        if os.environ.get("PREVIEW_SITE") == "1"
        else "PREVIEW_DATABASE_URL"
    )
    os.environ["DATABASE_URL"] = os.environ[key]
    clear_accounts()
    for key in tuple(os.environ):
        if key.startswith("SITE_"):
            del os.environ[key]
    if os.environ.get("PREVIEW_SITE") == "1":
        os.environ.update(
            SITE_LLM_BASE_URL="https://site.example",
            SITE_LLM_API_KEY="synthetic-site-llm",
            SITE_LLM_MODEL="site-vision",
            SITE_EMBEDDING_API_KEY="synthetic-site-embedding",
        )
    if os.environ.get("PREVIEW_FIXTURES") == "1":
        seed_history(root)
    os.environ.update(
        APP_ENCRYPTION_KEY=Fernet.generate_key().decode(),
        TURNSTILE_SITE_KEY="1x00000000000000000000AA",
        TURNSTILE_SECRET_KEY="preview",
        RESEND_FROM="preview@example.com",
        RESEND_API_KEY="preview",
    )
    app = create_app(
        root=root,
        origin="https://preview.test",
        transport=httpx.MockTransport(mock),
    )

    async def wrapper(scope, receive, send):
        if scope["type"] != "http":
            return await app(scope, receive, send)
        headers = dict(scope["headers"])
        if (
            headers[b"host"] not in (LOCAL[7:].encode(), f"127.0.0.1:{PORT}".encode())
            or headers.get(b"origin", LOCAL.encode()) != LOCAL.encode()
        ):
            return await JSONResponse({}, 403)(scope, receive, send)
        headers[b"host"] = b"preview.test"
        if b"origin" in headers:
            headers[b"origin"] = b"https://preview.test"
        scope["headers"] = list(headers.items())
        if scope["path"] != "/api/auth/send-code":
            return await app(scope, receive, send)
        # Keep the preview code local to this synthetic email transaction.
        delivered = {}
        token = code.set(delivered)

        async def output(msg):
            if delivered and msg["type"] == "http.response.start":
                msg["headers"] = [(k, v) for k, v in msg["headers"] if k != b"content-length"]
            elif delivered and msg["type"] == "http.response.body" and msg.get("body"):
                msg["body"] = json.dumps({"sent": True, **delivered}).encode()
            await send(msg)

        try:
            await app(scope, receive, output)
        finally:
            code.reset(token)

    # Loopback preview may resolve providers through a local Fake-IP proxy.
    with (
        patch("assistant.network.outbound.public_ip", lambda address: True),
        patch("web.onboarding.profile.test_connection"),
        patch("web.onboarding.profile.test_embedding"),
        patch("assistant.memory.maintenance.backfill_account", return_value={"paused": False}),
        patch("web.onboarding.profile.chosen_name", return_value=None),
        patch("web.chat.routes.chat", preview_chat),
        patch("assistant.subscriptions.delivery.process", return_value=False),
        patch("web.onboarding.profile.conversation_title", return_value=("模拟主题", {})),
        patch("web.onboarding.profile.onboarding_reply", preview_reply),
    ):
        uvicorn.run(wrapper, host="127.0.0.1", port=PORT, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        serve(Path(temp))
