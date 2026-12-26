import os
from contextlib import asynccontextmanager, closing
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from redis.exceptions import ConnectionError

from assistant.agent.graph import Assistant
from assistant.database.dao import reset_account
from assistant.memory.facts import Memory
from evals.timeline_probe import FixedEmbedding, FixedReply
from tests import test_web

browser = test_web.browser
pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL") or not os.getenv("TEST_REDIS_URL"),
    reason="需要独立测试库和 TEST_REDIS_URL",
)


@pytest.fixture(autouse=True)
def cache_settings(monkeypatch):
    monkeypatch.setenv("REDIS_URL", os.environ["TEST_REDIS_URL"])
    monkeypatch.setenv("REDIS_CACHE_ENCRYPTION_KEY", Fernet.generate_key().decode())


async def test_chat_cache_lifecycle(browser, monkeypatch, tmp_path):
    turns = []

    @asynccontextmanager
    async def offline(root, *, timeline, **kwargs):
        turns.append(timeline.short_term)
        timeline.on_activity = None  # FixedReply only implements non-streaming inference.
        with closing(Memory(root, FixedEmbedding())) as memory:
            yield Assistant(FixedReply(), memory, {}, None, timeline=timeline)

    monkeypatch.setattr("web.chat.routes.assistant", offline)
    monkeypatch.setattr(
        "web.onboarding.profile.conversation_title", AsyncMock(return_value=("测试", {}))
    )
    for group, data in (
        ("LLM", {"url": "https://example.invalid", "model": "chat", "key": "llm-key"}),
        ("EMBEDDING", {"key": "sk-qw-payg-test", "confirm": True}),
    ):
        assert (await browser.post(f"/api/settings/{group}", json=data)).is_success

    async def send(cid="main"):
        response = await browser.post(
            "/api/chat",
            json={"conversation_id": cid, "request_id": str(uuid4()), "text": "核对待办"},
        )
        assert response.is_success and response.json()["reply"]
        return turns[-1]

    async def keys(cache):
        return {k async for k in cache.client.scan_iter(match=cache.prefix + "*")}

    try:
        main = await send()
        assert len(await keys(main)) == 1
        assert (await send()).hits == 1
        before = await keys(main)
        cid = (await browser.post("/api/conversations")).json()["id"]
        side = await send(cid)
        assert len(await keys(side)) == 1
        assert (await browser.delete(f"/api/conversations/{cid}")).is_success
        assert not await keys(side)
        assert await keys(main) == before

        with monkeypatch.context() as patch:
            patch.setattr(main.client, "mget", AsyncMock(side_effect=ConnectionError()))
            assert (await send()).failed
        recovered = await send()
        assert (recovered.hits, recovered.misses) == (2, 1)
        assert len(await keys(main)) == 4

        assert (await browser.post("/api/assistant/reset", json={"confirm": True})).is_success
        assert not await keys(main)
        stale = await browser.post("/api/chat", json={"request_id": str(uuid4()), "text": "旧请求"})
        assert stale.status_code == 409 and stale.json()["reset"]
        instance = (await browser.get("/api/profile")).json()["instance"]
        assert instance
        browser.headers["x-kuakua-instance"] = instance
        fresh = await send()
        assert fresh.prefix != main.prefix and fresh.hits == 0
        assert len(await keys(fresh)) == 1
    finally:
        for cache in {c.instance: c for c in turns if c}.values():
            await cache.purge(account=True)
        reset_account(tmp_path / "records")
