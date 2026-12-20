import asyncio
import json
import sqlite3
from contextlib import asynccontextmanager, closing
from uuid import uuid4

import httpx
import pytest
from langchain_core.messages import AIMessage

from assistant import settings
from assistant.embeddings import embedding_client
from assistant.memory import Fact, Memory
from assistant.model import chat_model
from evals.judge import runner
from evals.judge.__main__ import main
from evals.judge.client import Endpoint
from evals.judge.report import report
from web import server


@pytest.fixture
async def browser(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "PROFILE", tmp_path / "records")
    for fields in settings.GROUPS.values():
        for name in fields:
            monkeypatch.delenv(name, raising=False)
    host = "127.0.0.1:8090"
    app = server.create_app(host)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://" + host,
            headers={"X-Assistant": "web"},
        ) as client,
    ):
        yield client


async def test_local_only(browser):
    for path in ("/", "/app.js", "/style.css"):
        response = await browser.get(path)
        assert response.status_code == 200
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    for path in ("/config.json", "/server.py", "/.local/profile/tools.sqlite"):
        assert (await browser.get(path)).status_code == 404
    for headers in (
        {"Origin": "https://other.invalid"},
        {"Host": "other.invalid"},
        {"X-Assistant": ""},
    ):
        assert (await browser.get("/api/settings", headers=headers)).status_code == 403
        assert (await browser.post("/api/chat", headers=headers, json={})).status_code == 403


async def test_settings_round_trip_and_no_key_transfer(browser, monkeypatch):
    payload = {"url": "https://example.invalid", "model": "chat", "key": "mock-chat-key"}
    path = "/api/settings/LLM"
    response = await browser.post(path, json=payload)
    assert response.status_code == 200 and "mock-chat-key" not in response.text
    assert response.json()["LLM"]["keySet"]
    assert settings.read_settings()["LLM_API_KEY"] == "mock-chat-key"
    assert (await browser.post(path, json={**payload, "model": "changed", "key": ""})).is_success
    change = {"url": "https://different.invalid", "model": "new"}
    assert (await browser.post(path, json=change)).status_code == 400
    assert (
        await browser.post(path, json={**payload, "url": "https://bad.invalid/?key=secret"})
    ).status_code == 400
    monkeypatch.setattr("assistant.model.ChatAnthropic", lambda **kwargs: kwargs)
    assert chat_model()["model"] == "changed"
    monkeypatch.setenv("LLM_BASE_URL", "https://other.invalid")
    with pytest.raises(ValueError, match="LLM_API_KEY"):
        chat_model()
    assert chat_model(settings=settings.read_settings())["api_key"] == "mock-chat-key"
    embedding = {"url": "https://vector.invalid/v1", "key": "mock-embed-key", "model": "embed"}
    assert (await browser.post("/api/settings/EMBEDDING", json=embedding)).is_success
    async with embedding_client() as client:
        assert client.model == "embed" and client.api_key == "mock-embed-key"
    assert (
        await browser.post("/api/settings/EMBEDDING", json={"local": True, "model": "local-v2"})
    ).is_success
    async with embedding_client() as client:
        assert client.model == "local-v2" and not client.api_key
    assert "mock-" not in (await browser.get("/api/settings")).text
    assert (await browser.post(path, json={"reset": True})).is_success
    assert "mock-" not in settings.CONFIG.read_text(encoding="utf-8")


async def test_incompatible_embedding_reset_preserves_key(browser, embeddings):
    path = "/api/settings/EMBEDDING"
    config = {"url": "https://vector.invalid/v1", "key": "vector-key", "model": "embed"}
    assert (await browser.post(path, json=config)).is_success
    async with embedding_client() as client:
        embeddings.identity = client.identity
    with closing(Memory(server.PROFILE / "memory.sqlite", embeddings)) as memory:
        fact = Fact(action="add", key="饮品", scope="早餐", value="茶", evidence="茶", labels=[])
        await memory.apply("source", "茶", [fact])
    for update in ({"reset": True}, {"local": True, "model": "local-v2"}):
        assert (await browser.post(path, json=update)).status_code == 400
        assert settings.read_settings()["EMBEDDING_API_KEY"] == "vector-key"


async def test_optional_custom_judges_and_frozen_recount(browser, tmp_path, capsys, monkeypatch):
    path = "/api/settings/JUDGE"
    panel = ["test-alpha", "test-beta", "test-gamma"]
    assert "JUDGE" not in (await browser.get("/api/settings")).json()
    assert (await browser.post(path, json={"reset": True})).status_code == 400
    cfg = {
        "JUDGE_BASE_URL": "https://judges.invalid",
        "JUDGE_API_KEY": "only-judge",
        "JUDGE_MODELS": panel,
    }
    for bad in (["one", "two"], ["one", "one", "one"], "bad"):
        with pytest.raises(ValueError):
            Endpoint.configured({**cfg, "JUDGE_MODELS": bad})
    settings.write_settings(cfg)
    response = await browser.post(
        "/api/settings/LLM",
        json={"url": "https://chat.invalid", "key": "new-key", "model": "daily"},
    )
    assert (
        response.is_success and "only-judge" not in response.text and "JUDGE" not in response.text
    )
    endpoint = Endpoint.configured()
    assert list(endpoint.panel) == panel
    assert await asyncio.to_thread(main, ["run", "--preset", "calibration", "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["panel"] == panel
    monkeypatch.setattr(
        runner, "provenance", lambda: {"dirty": False, "commit": "a" * 40, "lock_sha256": "b" * 64}
    )
    items, meta = runner.inputs("calibration", endpoint.panel)
    folder = runner.prepare(meta, endpoint, tmp_path)
    seen = set()

    async def mock_submit(http, endpoint, model, item):
        seen.add(model)
        return {
            "status": "filtered",
            "input": None,
            "output": None,
            "cached": None,
            "seconds": 0,
        }, None

    monkeypatch.setattr(runner, "submit", mock_submit)
    await runner.evaluate(endpoint, items[:1], folder, 1)
    assert seen == set(panel)
    settings.write_settings({})
    assert list(report(folder)["judges"]) == panel
    path = folder / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf8"))
    manifest["panel"][1] = "other"
    runner.save(path, manifest)
    with pytest.raises(ValueError, match="评审清单"):
        report(folder)


async def test_chat_real_checkpoints_and_forgetting(browser, monkeypatch, embeddings):

    class Model:
        def bind_tools(self, *args, **kwargs):
            return self

        async def ainvoke(self, messages):
            return AIMessage(
                "暂无待办",
                usage_metadata={"input_tokens": 5, "output_tokens": 4, "total_tokens": 9},
            )

    @asynccontextmanager
    async def local(**kwargs):
        yield embeddings

    monkeypatch.setattr("assistant.graph.chat_model", lambda **kwargs: Model())
    monkeypatch.setattr("assistant.graph.embedding_client", local)
    data = {"request_id": str(uuid4()), "text": "列出我的待办事项"}
    response = await browser.post("/api/chat", json=data)
    assert response.json() == {"reply": "暂无待办", "seq": 1}
    assert (await browser.post("/api/chat", json=data)).json() == response.json()
    assert (await browser.post("/api/chat", json={**data, "text": "查询日程"})).status_code == 409
    assert (await browser.post("/api/chat", json={**data, "thread": "main"})).status_code == 400
    assert (await browser.get("/api/history?thread=sample")).status_code == 400
    for invalid in ["0", "-1", "bad", "1" * 20]:
        assert (await browser.get("/api/history?before=" + invalid)).status_code == 400
    rows = (await browser.get("/api/history")).json()["turns"]
    assert len(rows) == 1 and rows[0]["request"] == data["text"] and rows[0]["reply"] == "暂无待办"
    with closing(sqlite3.connect(server.PROFILE / "memory.sqlite")) as db:
        db.execute("UPDATE processed SET revoked=1")
        db.commit()
    assert (await browser.get("/api/history")).json()["turns"] == []
    assert (await browser.post("/api/chat", json=data)).status_code == 409


async def test_chat_failure_does_not_leak(browser, monkeypatch):
    assert (await browser.post("/api/chat", json={})).status_code == 400
    data = {"request_id": str(uuid4()), "text": "查询日程"}
    response = await browser.post("/api/chat", json=data)
    assert response.status_code == 400 and "LLM_API_KEY" in response.text

    class Interrupted:
        def __init__(self):
            self.trace = {"tools": [{"ok": True, "name": "calendar_create", "id": 3}]}

        async def turn(self, *args, **kwargs):
            raise httpx.ConnectError("do-not-show")

    @asynccontextmanager
    async def failing(*args, **kwargs):
        yield Interrupted()

    monkeypatch.setattr(server, "assistant", failing)
    response = await browser.post("/api/chat", json=data)
    assert response.status_code == 400
    assert "do-not-show" not in response.text and "calendar_create #3" in response.text


async def test_parallel_read_and_duplicate(browser, monkeypatch):
    started, release = asyncio.Event(), asyncio.Event()

    class Slow:
        def __init__(self):
            self.trace = {"tools": []}

        async def turn(self, *args, **kwargs):
            started.set()
            await release.wait()
            raise httpx.ConnectError("offline")

    @asynccontextmanager
    async def slow(*args, **kwargs):
        yield Slow()

    monkeypatch.setattr(server, "assistant", slow)
    data = {"request_id": str(uuid4()), "text": "查询日程"}
    first = asyncio.create_task(browser.post("/api/chat", json=data))
    await asyncio.wait_for(started.wait(), 2)
    try:
        async with asyncio.timeout(2):
            assert (await browser.get("/api/history")).is_success
            assert (await browser.post("/api/chat", json=data)).status_code == 409
    finally:
        release.set()
        assert (await first).status_code == 400
