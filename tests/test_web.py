import asyncio
import json
from contextlib import asynccontextmanager, closing
from uuid import uuid4

import httpx
import pytest
from fastapi.responses import JSONResponse
from langchain_core.messages import AIMessage
from sqlalchemy import select, update

from assistant.checkpoints.do import ConversationDO
from assistant.conversations.timeline import Timeline, today
from assistant.database.session import exclusive, session
from assistant.insights import intent
from assistant.insights.do import ProgressDO
from assistant.mcp_server.do import TodoDO
from assistant.memory.do import ProcessedDO
from assistant.memory.facts import Fact, Memory
from assistant.models import settings
from assistant.models.chat import chat_model
from assistant.models.embeddings import embedding_client
from evals.judge import runner
from evals.judge.__main__ import main
from evals.judge.client import Endpoint
from evals.judge.report import report
from web.accounts import account as account_config
from web.application import app as server
from web.onboarding import profile as onboarding_profile


async def test_index_scheduler_survives_account_list_and_status_failures(
    tmp_path, monkeypatch, caplog
):
    from unittest.mock import AsyncMock, Mock

    from assistant.database import StorageError
    from web.application import lifespan
    from web.memory import scheduler

    users = Mock(side_effect=[StorageError("private"), ["a", "b"], ["a"]])
    monkeypatch.setattr(lifespan, "configured_users", users)
    monkeypatch.setattr(
        scheduler, "pending_forget_count", Mock(side_effect=[StorageError("private"), 1, 1])
    )
    monkeypatch.setattr(
        scheduler.asyncio,
        "sleep",
        AsyncMock(side_effect=[None, None, None, asyncio.CancelledError()]),
    )
    indexes = scheduler.IndexTasks(tmp_path, Mock())
    scheduled = []
    monkeypatch.setattr(indexes, "schedule", lambda uid, folder: scheduled.append(uid))
    with pytest.raises(asyncio.CancelledError):
        await indexes.index_loop(lambda: lifespan.owners(tmp_path))
    assert scheduled == ["b", "a"]
    assert len(caplog.records) == 2 and "private" not in caplog.text


@pytest.fixture
async def browser(tmp_path, monkeypatch):
    monkeypatch.setattr(account_config, "PROFILE", tmp_path / "records")
    for fields in settings.GROUPS.values():
        for name in fields:
            monkeypatch.delenv(name, raising=False)
    from unittest.mock import AsyncMock

    monkeypatch.setattr("web.onboarding.profile.test_connection", AsyncMock())
    monkeypatch.setattr("web.onboarding.profile.test_embedding", AsyncMock())
    monkeypatch.setattr(
        "assistant.memory.maintenance.backfill_account", AsyncMock(return_value={"paused": False})
    )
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


async def test_web_onboarding(browser, monkeypatch):
    profile = (await browser.get("/api/profile")).json()
    assert profile["step"] == 2 and not profile["completed"]
    profile["fields"].update(userName="小明", assistantName="星星", goals="准备面试")
    profile["step"] = 6
    profile["completed"] = True
    assert not (await browser.put("/api/profile", json=profile)).json()["completed"]
    finish = "/api/onboarding/complete"
    check = "/api/settings/LLM/test"
    assert (await browser.post(finish, json={})).status_code == 400
    payload = {"url": "https://example.invalid", "model": "chat", "key": "mock-chat-key"}
    assert (await browser.post("/api/settings/LLM", json=payload)).is_success
    prompts = []

    class Model:
        reply = ""

        def bind_tools(self, *args, **kwargs):
            return self

        async def astream(self, messages):
            from langchain_core.messages import AIMessageChunk

            reply = await self.ainvoke(messages)
            yield AIMessageChunk(
                content=reply.content,
                usage_metadata=reply.usage_metadata,
                response_metadata={"stop_reason": "end_turn"},
            )

        async def ainvoke(self, messages):
            if "负责提取" in messages[0].text:
                return AIMessage(
                    "",
                    tool_calls=[
                        {
                            "name": "record_facts",
                            "id": "m",
                            "args": {"facts": [], "clarify": "", "task_only": True},
                        }
                    ],
                    usage_metadata={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
                )
            prompts.append(messages[0].content)
            return AIMessage(
                self.reply,
                usage_metadata={"input_tokens": 5, "output_tokens": 4, "total_tokens": 9},
            )

    monkeypatch.setattr("web.onboarding.profile.chat_model", lambda **kwargs: Model())
    monkeypatch.setattr("assistant.agent.graph.chat_model", lambda **kwargs: Model())
    from contextlib import asynccontextmanager

    import numpy as np

    class FakeEmb:
        model = identity = "test"

        def __init__(self):
            self.calls = []

        async def embed(self, texts):
            return np.array([[1.0, 0.0]] * len(texts), dtype=np.float32)

    @asynccontextmanager
    async def fake_emb_ctx(**kwargs):
        yield FakeEmb()

    monkeypatch.setattr("assistant.agent.graph.embedding_client", fake_emb_ctx)
    assert (await browser.get("/api/profile")).json()["tested"]
    Model.reply = "你好"
    assert (await browser.post(check, json={})).json()["tested"]
    assert (await browser.post("/api/settings/LLM", json={**payload, "key": "new-key"})).is_success
    assert (await browser.get("/api/profile")).json()["tested"]
    assert (await browser.post(finish, json={})).status_code == 400
    assert (
        await browser.post(
            "/api/settings/EMBEDDING", json={"key": "sk-qw-payg-test", "confirm": True}
        )
    ).is_success
    assert (await browser.get("/api/profile")).json()["embeddingTested"]
    assert all("小明" not in p for p in prompts)
    assert not (await browser.get("/api/history")).json()["turns"]
    assert (await browser.post(finish, json={})).json()["completed"]
    greeting = "/api/onboarding/greeting"
    Model.reply = "你想给我起什么名字？"
    before = len(prompts)
    assert not (await browser.post(greeting, json={})).json()["greeting"]
    assert not (await browser.post(greeting, json={})).json()["greeting"]
    assert len(prompts) == before + 1
    turns = (await browser.get("/api/history")).json()["turns"]
    assert len(turns) == 1 and turns[0]["request"] == "" and turns[0]["reply"] == Model.reply
    choice = {"request_id": str(uuid4()), "text": "小满", "naming": turns[0]["seq"]}
    Model.reply = ""
    assert (await browser.post("/api/chat", json=choice)).status_code == 400
    assert (await browser.get("/api/profile")).json()["fields"]["assistantName"] == "星星"
    assert len((await browser.get("/api/history")).json()["turns"]) == 1
    Model.reply = "小满，听起来真好。"
    assert (await browser.post("/api/chat", json=choice)).json()["reply"] == Model.reply
    assert (await browser.post("/api/chat", json=choice)).json()["reply"] == Model.reply
    assert len(prompts) == before + 3
    assert (await browser.get("/api/profile")).json()["fields"]["assistantName"] == "小满"
    assert (
        await browser.post("/api/chat", json={**choice, "request_id": str(uuid4())})
    ).status_code == 409
    stale = {"fields": {**profile["fields"], "userName": "旧页面"}, "step": 2, "guided": True}
    assert (await browser.put("/api/profile", json=stale)).json()["fields"]["userName"] == "小明"
    with closing(Memory(account_config.PROFILE, None)):
        assert not (await browser.get("/api/settings")).json()["EMBEDDING"]["local"]
    for goal in ("准备面试", "学游泳", ""):
        profile["fields"]["goals"] = goal
        assert (await browser.put("/api/profile", json=profile)).json()["completed"]
        response = await browser.post(
            "/api/chat", json={"request_id": str(uuid4()), "text": "你好"}
        )
        assert response.is_success, response.text
        assert "星星" in prompts[-1] and "小明" in prompts[-1]
        assert ("准备面试" in prompts[-1]) == (goal == "准备面试")
        assert ("学游泳" in prompts[-1]) == (goal == "学游泳")
    restarted = (await browser.put("/api/profile", json={**profile, "restart": True})).json()
    assert restarted["completed"]
    reset = "/api/assistant/reset"
    assert (await browser.post(reset, json={})).status_code == 400
    assert (await browser.post(reset, json={"confirm": True})).is_success
    fresh = (await browser.get("/api/profile")).json()
    assert fresh["step"] == 2 and fresh["tested"] and not fresh["completed"]
    assert fresh["fields"]["userName"] == "" and fresh["fields"]["assistantName"] == "夸夸"
    assert (await browser.put("/api/profile", json=profile)).status_code == 409
    browser.headers["X-Kuakua-Instance"] = fresh["instance"]
    assert not (await browser.get("/api/history")).json()["turns"]
    assert (await browser.put("/api/profile", json=profile)).is_success
    assert settings.read_settings()["LLM_API_KEY"] == "new-key"
    assert (await browser.post(finish, json={})).json()["greeting"]
    Model.reply = ""
    assert (await browser.post(greeting, json={})).status_code == 400
    assert (await browser.get("/api/profile")).json()["greeting"]
    Model.reply = "想叫我什么？"
    assert not (await browser.post(greeting, json={})).json()["greeting"]

    async def name_reply(self, stage, messages, tools=None, choice=None):
        if stage == "confirmation":
            assert "小舟" in messages[-1].content and "想叫我什么" in messages[-1].content
            return AIMessage("小舟，收到！")
        assert stage == "naming" and choice == "choose_name"
        return AIMessage("", tool_calls=[{"name": choice, "args": {"name": "小舟"}, "id": "name"}])

    monkeypatch.setattr("web.onboarding.profile.Usage.ask", name_reply)
    answer = await browser.post(
        "/api/chat", json={"request_id": str(uuid4()), "text": "以后就叫你小舟吧"}
    )
    assert answer.json()["reply"] == "小舟，收到！"
    assert answer.json()["profile"]["fields"]["assistantName"] == "小舟"


async def test_local_only(browser):
    response = await browser.get("/api/auth/me")
    assert response.status_code == 200 and response.json() is None
    assert (await browser.get("/readyz")).json() == {"ok": True}
    assert (await browser.get("/openapi.json")).status_code == 200
    for path in (
        "/",
        "/settings",
        "/login",
        "/assets/index.js",
        "/config.json",
        "/server.py",
        "/.local/profile/tools.sqlite",
    ):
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
    monkeypatch.setattr("assistant.models.chat.ChatAnthropic", lambda **kwargs: kwargs)
    assert chat_model()["model"] == "changed"
    monkeypatch.setenv("LLM_BASE_URL", "https://other.invalid")
    with pytest.raises(ValueError, match="LLM_API_KEY"):
        chat_model()
    assert chat_model(settings=settings.read_settings())["api_key"] == "mock-chat-key"
    assert (
        await browser.post(
            "/api/settings/EMBEDDING", json={"key": "mock-embed-key", "confirm": True}
        )
    ).is_success
    async with embedding_client() as client:
        assert (
            client.model == settings.QIANWEN_EMBEDDING_MODEL and client.api_key == "mock-embed-key"
        )
    assert (
        await browser.post("/api/settings/EMBEDDING", json={"local": True, "model": "local-v2"})
    ).status_code == 400
    assert "mock-" not in (await browser.get("/api/settings")).text
    assert (await browser.post(path, json={"reset": True})).is_success
    assert (await browser.post("/api/settings/EMBEDDING", json={"reset": True})).is_success
    assert "mock-" not in settings.CONFIG.read_text(encoding="utf-8")


async def test_removed_intent_api_is_read_only_for_legacy_accounts(browser, monkeypatch):
    original = {
        "LLM_MODEL": "daily",
        "JUDGE_API_KEY": "judge-secret",
        "DASHSCOPE_BASE_URL": "https://old.invalid/v1",
        "DASHSCOPE_API_KEY": "legacy-secret",
        "DASHSCOPE_INTENT_MODEL": "old",
        "BINDINGS": {"INTENT": "old"},
    }
    settings.write_settings(original)
    monkeypatch.setenv("SITE_DASHSCOPE_BASE_URL", "https://site.invalid/v1")
    monkeypatch.setenv("SITE_DASHSCOPE_API_KEY", "site-secret")
    public = await browser.get("/api/settings")
    assert set(public.json()) == {"LLM", "EMBEDDING", "RERANK"}
    assert "secret" not in public.text and "site.invalid" not in public.text
    catalog = (await browser.get("/api/providers")).json()
    assert catalog == {"providers": [], "bindings": {}}
    for payload in [
        {"url": "https://private.invalid", "key": "user-secret", "model": "personal"},
        {"provider": "old", "model": "other"},
        {"reset": True},
    ]:
        response = await browser.post("/api/settings/INTENT", json=payload)
        assert response.status_code == 400 and "secret" not in response.text
        assert settings.read_settings() == original


@pytest.mark.parametrize("production", [False, True])
@pytest.mark.parametrize("legacy", [False, True])
async def test_web_classification_uses_only_site(monkeypatch, production, legacy):
    old = (
        {
            "DASHSCOPE_API_KEY": "account-secret",
            "DASHSCOPE_BASE_URL": "https://account.invalid/v1",
            "DASHSCOPE_INTENT_MODEL": "account-model",
            "BINDINGS": {"INTENT": "private"},
            "PROVIDERS": {"private": {"url": "https://private.invalid", "key": "private-secret"}},
        }
        if legacy
        else {}
    )
    saved = settings.UserSettings(old) if production else old
    settings.ENV.write_text(
        "DASHSCOPE_BASE_URL=https://file.invalid/v1\nDASHSCOPE_API_KEY=file-secret", encoding="utf8"
    )
    monkeypatch.setenv("DASHSCOPE_BASE_URL", "https://process.invalid/v1")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "process-secret")
    monkeypatch.setenv("DASHSCOPE_INTENT_MODEL", "process-model")
    requests = []

    async def send(client, request, **kwargs):
        requests.append(request)
        return httpx.Response(
            200,
            request=request,
            json={
                "choices": [{"message": {"content": "C"}}],
                "usage": {"prompt_tokens": 40, "completion_tokens": 1},
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    for name, value in [
        ("SITE_DASHSCOPE_API_KEY", "site-secret"),
        ("SITE_DASHSCOPE_BASE_URL", "https://site.invalid/v1"),
    ]:
        trace = {}
        assert (
            await intent.classify("为什么", True, trace, [], settings.web_settings(saved)) is None
        )
        assert trace["intent_error"] == "unconfigured" and not requests
        monkeypatch.setenv(name, value)
    for model in ("tongyi-intent-detect-v3", "site-model"):
        calls = []
        assert (
            await intent.classify("为什么", True, {}, calls, settings.web_settings(saved))
            == "explain"
        )
        request = requests.pop()
        assert request.url == "https://site.invalid/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer site-secret"
        assert json.loads(request.content)["model"] == model
        assert "secret" not in str(calls)
        monkeypatch.setenv("SITE_DASHSCOPE_INTENT_MODEL", "site-model")
    assert "site-secret" not in str(saved)
    assert settings.service("INTENT")["DASHSCOPE_API_KEY"] == "process-secret"
    monkeypatch.delenv("SITE_DASHSCOPE_API_KEY")
    trace = {}
    assert await intent.classify("问题", False, trace, [], saved) is None
    assert not requests and trace["intent_error"] == "unconfigured"


async def test_incompatible_embedding_reset_preserves_key(browser, embeddings):
    path = "/api/settings/EMBEDDING"
    assert (await browser.post(path, json={"key": "vector-key", "confirm": True})).is_success
    with closing(Memory(account_config.PROFILE, embeddings)) as memory:
        fact = Fact(action="add", key="饮品", scope="早餐", value="茶", evidence="茶", labels=[])
        await memory.apply("source", "茶", [fact])
    # Switching to local Ollama is rejected in Web and preserves existing Qianwen key.
    assert (await browser.post(path, json={"local": True, "model": "local-v2"})).status_code == 400
    assert settings.read_settings()["EMBEDDING_API_KEY"] == "vector-key"
    # Re-verifying with Qianwen Beijing succeeds losslessly even with old Ollama facts in DB.
    assert (await browser.post(path, json={"key": "vector-key-2", "confirm": True})).is_success
    assert settings.read_settings()["EMBEDDING_API_KEY"] == "vector-key-2"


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

        async def astream(self, messages):
            from langchain_core.messages import AIMessageChunk

            reply = await self.ainvoke(messages)
            yield AIMessageChunk(
                content=reply.content,
                usage_metadata=reply.usage_metadata,
                response_metadata={"stop_reason": "end_turn"},
            )

        async def ainvoke(self, messages):
            if "负责提取" in messages[0].text:
                return AIMessage(
                    "",
                    tool_calls=[
                        {
                            "name": "record_facts",
                            "id": "m",
                            "args": {"facts": [], "clarify": "", "task_only": True},
                        }
                    ],
                    usage_metadata={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
                )
            return AIMessage(
                "暂无待办",
                usage_metadata={"input_tokens": 5, "output_tokens": 4, "total_tokens": 9},
            )

    @asynccontextmanager
    async def local(**kwargs):
        yield embeddings

    monkeypatch.setattr("assistant.agent.graph.chat_model", lambda **kwargs: Model())
    monkeypatch.setattr("assistant.agent.graph.embedding_client", local)
    assert (
        await browser.post(
            "/api/settings/LLM",
            json={"url": "https://example.invalid", "model": "chat", "key": "llm-key"},
        )
    ).is_success
    assert (
        await browser.post(
            "/api/settings/EMBEDDING", json={"key": "sk-qw-payg-test", "confirm": True}
        )
    ).is_success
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
    with session(account_config.PROFILE) as db:
        assert db.execute(update(ProcessedDO).values(revoked=1)).rowcount == 1
    assert (await browser.get("/api/history")).json()["turns"] == []
    assert (await browser.post("/api/chat", json=data)).status_code == 409


async def test_chat_failure_does_not_leak(browser, monkeypatch):
    assert (await browser.post("/api/chat", json={})).status_code == 400
    assert (
        await browser.post(
            "/api/settings/EMBEDDING", json={"key": "sk-qw-payg-test", "confirm": True}
        )
    ).is_success
    data = {"request_id": str(uuid4()), "text": "查询日程"}
    response = await browser.post("/api/chat", json=data)
    assert response.status_code == 400 and ("LLM" in response.text or "大模型" in response.text)
    assert (
        await browser.post(
            "/api/settings/LLM",
            json={"url": "https://example.invalid", "model": "chat", "key": "llm-key"},
        )
    ).is_success

    class Interrupted:
        def __init__(self):
            self.trace = {"tools": [{"ok": True, "name": "calendar_create", "id": 3}]}

        async def turn(self, *args, **kwargs):
            raise httpx.ConnectError("do-not-show")

    @asynccontextmanager
    async def failing(*args, **kwargs):
        yield Interrupted()

    monkeypatch.setattr("web.chat.routes.assistant", failing)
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

    monkeypatch.setattr("web.chat.routes.assistant", slow)
    assert (
        await browser.post(
            "/api/settings/LLM",
            json={"url": "https://example.invalid", "model": "chat", "key": "llm-key"},
        )
    ).is_success
    assert (
        await browser.post(
            "/api/settings/EMBEDDING", json={"key": "sk-qw-payg-test", "confirm": True}
        )
    ).is_success
    data = {"request_id": str(uuid4()), "text": "查询日程"}
    first = asyncio.create_task(browser.post("/api/chat", json=data))
    await asyncio.wait_for(started.wait(), 2)
    try:
        async with asyncio.timeout(2):
            assert (await browser.get("/api/history")).json()["pending"] is True
            assert (await browser.post("/api/chat", json=data)).status_code == 409
    finally:
        release.set()
        assert (await first).status_code == 400


@pytest.fixture
async def saved_provider(browser):
    response = await browser.post(
        "/api/providers",
        json={
            "name": "test",
            "url": "https://gateway.invalid",
            "key": "synthetic-original",
        },
    )
    response.raise_for_status()
    provider = response.json()["providers"][0]
    assert "key" not in provider
    binding = await browser.post(
        "/api/settings/LLM", json={"provider": provider["id"], "model": "test-model"}
    )
    binding.raise_for_status()
    return provider


async def test_provider_blank_key_survives_path_change_and_reopen(browser, saved_provider):
    path = "/api/providers/" + saved_provider["id"]
    draft = {
        **saved_provider,
        "key": "",
        "protocol": "openai-responses",
    }
    changed = await browser.put(path, json=draft)
    assert changed.is_success
    reopened = (await browser.get("/api/providers")).json()["providers"][0]
    assert reopened["protocol"] == "openai-responses" and "key" not in reopened
    assert (await browser.put(path, json={**reopened, "name": "renamed", "key": ""})).is_success
    saved = settings.read_settings()
    assert (
        saved["PROVIDERS"][saved_provider["id"]]["key"]
        == saved["LLM_API_KEY"]
        == "synthetic-original"
    )
    assert saved["LLM_BASE_URL"] == "https://gateway.invalid"
    assert saved["LLM_PROTOCOL"] == "openai-responses"


async def test_provider_detection_reuses_key_without_saving_draft(
    browser, saved_provider, monkeypatch
):
    seen = []

    async def send(self, request):
        seen.append(
            (
                str(request.url),
                request.headers["authorization"],
                request.headers.get("anthropic-version"),
            )
        )
        return httpx.Response(200, json={"data": [{"id": "test-model"}]})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    before = settings.read_settings()
    draft = {**saved_provider, "protocol": "anthropic", "key": ""}
    result = await browser.post("/api/providers/detect", json=draft)
    assert result.is_success and result.json() == {"models": ["test-model"]}
    assert seen == [
        ("https://gateway.invalid/v1/models", "Bearer synthetic-original", "2023-06-01")
    ]
    assert settings.read_settings() == before


async def test_provider_new_address_requires_fresh_key(browser, saved_provider, monkeypatch):
    async def forbidden(self, request):
        pytest.fail("跨地址请求不应进入传输层")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", forbidden)
    before = settings.read_settings()
    draft = {**saved_provider, "url": "https://other.invalid", "key": ""}
    for method, path in [
        ("POST", "/api/providers/detect"),
        ("PUT", "/api/providers/" + draft["id"]),
    ]:
        response = await browser.request(method, path, json=draft)
        assert response.status_code == 400 and "密钥" in response.json()["error"]
    assert settings.read_settings() == before


async def test_provider_key_rotation_and_redacted_reads(browser, saved_provider):
    changed = await browser.put(
        "/api/providers/" + saved_provider["id"],
        json={**saved_provider, "key": "synthetic-replacement"},
    )
    assert changed.is_success
    saved = settings.read_settings()
    assert (
        saved["PROVIDERS"][saved_provider["id"]]["key"]
        == saved["LLM_API_KEY"]
        == "synthetic-replacement"
    )
    catalog = await browser.get("/api/providers")
    config = await browser.get("/api/settings")
    assert "key" not in catalog.json()["providers"][0]
    assert config.json()["LLM"]["keySet"] is True
    for response in (changed, catalog, config):
        assert (
            "synthetic-original" not in response.text
            and "synthetic-replacement" not in response.text
        )


async def test_parallel_conversations(browser, monkeypatch):
    path = "/api/conversations"
    cid = (await browser.post(path)).json()["id"]

    async def title(*args):
        return "主题", {}

    monkeypatch.setattr(onboarding_profile, "conversation_title", title)
    entered = set()
    both = asyncio.Event()
    release = asyncio.Event()

    async def chat(timeline, source, text, *args):
        timeline.begin(source, text, today())
        timeline.set_activity("calendar" if timeline.cid == "main" else "note")
        entered.add(timeline.cid)
        if len(entered) == 2:
            both.set()
        await release.wait()
        timeline.recover()
        return JSONResponse({})

    monkeypatch.setattr("web.chat.routes.chat", chat)
    assert (
        await browser.post(
            "/api/settings/EMBEDDING", json={"key": "sk-qw-payg-test", "confirm": True}
        )
    ).is_success
    tasks = [
        asyncio.create_task(
            browser.post(
                "/api/chat", json={"text": c, "request_id": str(uuid4()), "conversation_id": c}
            )
        )
        for c in ("main", cid)
    ]
    try:
        await asyncio.wait_for(both.wait(), 3)
        rows = (await browser.get(path)).json()
        assert {r["id"]: r["activity"] for r in rows} == {"main": "calendar", cid: "note"}
        for c in entered:
            page = (await browser.get("/api/history", params={"conversation_id": c})).json()
            assert page["pending"] and [r["request"] for r in page["turns"]] == [c]
            assert page["turns"][0]["status"] == "running"
        assert (await browser.delete(path + "/" + cid)).status_code == 409
        assert (
            await browser.post("/api/assistant/reset", json={"confirm": True})
        ).status_code == 409
    finally:
        release.set()
        await asyncio.gather(*tasks)
    assert (await browser.patch(path + "/" + cid, json={"title": "主题"})).is_success
    assert (await browser.get(path)).json()[1]["title"] == "主题"
    assert all(row["activity"] is None for row in (await browser.get(path)).json())
    assert (await browser.delete(path + "/main/history")).status_code == 404
    assert (await browser.delete(path + "/main")).status_code == 409
    assert (await browser.get("/api/history")).json()["turns"]
    assert (await browser.get("/api/history", params={"conversation_id": cid})).json()["turns"]
    assert (await browser.delete(path + "/" + cid)).is_success
    assert (await browser.get("/api/history", params={"conversation_id": cid})).status_code == 409


def test_migrate_main(tmp_path):
    import sqlite3

    from migrations.import_sqlite import import_profile

    source = tmp_path / "legacy"
    source.mkdir()
    with closing(sqlite3.connect(source / "checkpoints.sqlite")) as db:
        db.executescript("""
        CREATE TABLE web_state(id INTEGER PRIMARY KEY,summary TEXT,through_seq INTEGER,active TEXT);
        INSERT INTO web_state VALUES(1,'旧摘要',8,'{}');
        CREATE TABLE web_turns(seq INTEGER PRIMARY KEY,source TEXT,day TEXT,request TEXT,reply TEXT,status TEXT,updated REAL,operations TEXT);
        INSERT INTO web_turns VALUES(8,'a','2026-01-01','旧','答','done',1,'[]');
        """)
    target = tmp_path / "imported"
    import_profile(source, target)
    with closing(Timeline(target)) as t:
        assert t.restore("好", today())["summary"] == "旧摘要"
        assert t.history()["turns"][0]["seq"] == 8
        assert t.add_exchange("b", today(), "新", "答") > 8


def test_stale_summary_during_generation(tmp_path):
    with (
        closing(Timeline(tmp_path)) as t,
        closing(Timeline(tmp_path, t.create_side())) as side,
    ):
        t.add_exchange("old", today(), "旧", "答")
        state = t.begin("new", "新", today())
        with session(tmp_path) as db:
            db.add(ProcessedDO(source="old", digest="old", revoked=1))
        side.refresh(today())
        t.finish(
            {
                **state,
                "summary": "旧",
                "messages": [AIMessage("答")],
                "source": "new",
                "dependencies": {},
            }
        )
        assert t.restore("继续", today())["summary"] == ""


@pytest.mark.parametrize("action", ["success", "rename", "delete", "failure"])
async def test_side_title(browser, monkeypatch, action):
    path = "/api/conversations"
    cid = (await browser.post(path)).json()["id"]
    release = asyncio.Event()
    calls = []

    async def title(settings, text):
        calls.append(text)
        await release.wait()
        if action == "failure":
            raise httpx.ConnectError("offline")
        return "模型标题", {"stage": "title", "input": 7}

    async def chat(timeline, source, text, *args):
        timeline.begin(source, text, today())
        timeline.recover()
        return JSONResponse({})

    monkeypatch.setattr(onboarding_profile, "conversation_title", title)
    monkeypatch.setattr("web.chat.routes.chat", chat)
    assert (
        await browser.post(
            "/api/settings/EMBEDDING", json={"key": "sk-qw-payg-test", "confirm": True}
        )
    ).is_success
    for text in ["首条消息", "第二条"]:
        async with asyncio.timeout(2):
            assert (
                await browser.post(
                    "/api/chat",
                    json={"conversation_id": cid, "request_id": str(uuid4()), "text": text},
                )
            ).is_success
    assert calls == ["首条消息"]
    if action == "rename":
        await browser.patch(path + "/" + cid, json={"title": "手动"})
    if action == "delete":
        await browser.delete(path + "/" + cid)
    release.set()
    await asyncio.sleep(0)
    rows = (await browser.get(path)).json()
    if action == "delete":
        assert len(rows) == 1
    else:
        assert (
            rows[1]["title"]
            == {"success": "模型标题", "failure": "首条消息", "rename": "手动"}[action]
        )


async def test_reset_clears_only_assistant_databases(browser, monkeypatch):
    root = account_config.PROFILE
    reset = "/api/assistant/reset"
    args = {"confirm": True}
    with session(root) as db:
        db.add(TodoDO(id=1, title="old"))
        db.add(ProgressDO(key="old", revision="1", done=0, row_id=1))
        db.add(ProcessedDO(source="old", digest="old", revoked=0))
    (root / "files").mkdir(parents=True)
    (root / "files" / "old").write_bytes(b"old")
    models = {"OLLAMA_MODEL": "local", "JUDGE_MODELS": ["a", "b", "c"], "LLM_API_KEY": "saved"}
    settings.write_settings({**models, "WEB_PROFILE": {"tested": "stale"}})
    (root / "other.txt").write_text("keep")
    with exclusive(root, "memory-worker"):
        assert (await browser.post(reset, json=args)).status_code == 400
    with session(root) as db:
        assert db.scalar(select(ProcessedDO)) is not None
    with monkeypatch.context() as m:
        from unittest.mock import Mock

        m.setattr("web.reset.reset.shutil.rmtree", Mock(side_effect=PermissionError))
        assert (await browser.post(reset, json=args)).status_code == 400
        assert settings.read_settings()["RESETTING"] == str(root.resolve())
    with monkeypatch.context() as m:
        other = root.parent / "other"
        other.mkdir()
        (other / "other.bin").write_bytes(b"keep")
        m.setattr(account_config, "PROFILE", other)
        assert (await browser.get("/api/profile")).status_code == 400
        assert (other / "other.bin").read_bytes() == b"keep"
    assert (await browser.get("/api/profile")).is_success
    saved = settings.read_settings()
    assert saved.pop("WEB_INSTANCE")
    assert saved == models
    assert (root / "other.txt").read_text() == "keep"
    assert not (root / "files").exists()
    with session(root) as db:
        for model in (TodoDO, ProgressDO, ProcessedDO, ConversationDO):
            assert db.scalar(select(model)) is None


async def test_tavily_user_key(browser, monkeypatch):
    from assistant.agent.webtools import web_tools
    from assistant.search import tavily as search

    monkeypatch.setenv("TAVILY_API_KEY", "local-only")
    assert not search.key(settings.UserSettings())

    async def request(key, path, **payload):
        assert key == "tvly-mine"
        return [{"url": "https://example.org", "content": "长" * 3500}] if path != "usage" else True

    monkeypatch.setattr(search, "request", request)
    reply = await browser.put("/api/tavily", json={"key": "tvly-mine"})
    assert reply.json() == {"enabled": True}
    tool = web_tools(None, settings.read_settings())["web_search"]
    for _ in range(2):
        result = json.loads(await tool.ainvoke({"query": "term"}))
        assert len(result[0]["content"]) == 1600
    assert (await browser.put("/api/tavily", json={"enabled": False})).is_success
    assert "web_search" not in web_tools(None, settings.read_settings())


async def test_uploaded_image_is_scoped(browser):
    import base64

    raw = base64.b64decode(onboarding_profile.challenge()[0][0]["source"]["data"])
    cid = (await browser.post("/api/conversations")).json()["id"]
    url = "/api/files?name=test.png&conversation_id=" + cid
    assert (await browser.post(url, content=b"fake")).status_code == 400
    item = (await browser.post(url, content=raw)).json()
    path = "/api/files/" + item["id"] + "/download"
    assert (await browser.get(path)).status_code == 400
    assert (await browser.get(path + "?conversation_id=" + cid)).content == raw
    await browser.delete("/api/conversations/" + cid)
    assert (await browser.get(path + "?conversation_id=" + cid)).status_code == 400


async def test_subscriptions_http_and_time_tool_share_preferences(browser, monkeypatch):
    from assistant.agent.webtools import web_tools
    from assistant.conversations.timeline import Timeline
    from assistant.subscriptions import catalog

    async def fetch(url):
        return "test", {"one": ("item", "https://example.org", "body")}

    monkeypatch.setattr(catalog, "fetch", fetch)
    path = "/api/subscriptions"
    saved = await browser.put(path, json={"enabled": True, "fixed": "08:10", "focus": "科技"})
    assert saved.json()["fixed"] == "08:10"
    with closing(Timeline(account_config.PROFILE)) as timeline:
        tools = web_tools(timeline, settings.read_settings())
        result = await tools["time_schedule"].ainvoke({"enabled": True, "fixed": "20:10"})
        assert json.loads(result)["focus"] == "科技"
        added = (await browser.post(path, json={"source": "hn"})).json()
        assert added["fixed"] == "20:10" and added["focus"] == "科技"
        feed = added["feeds"][0]
        assert json.loads(await tools["rss_list"].ainvoke({})) == [feed]
        deleted = await browser.patch(path, json={"id": feed["id"], "enabled": -1})
        assert deleted.json()["feeds"] == []
        assert json.loads(await tools["rss_unread"].ainvoke({})) == []
        assert (await browser.get(path)).json()["focus"] == "科技"


async def test_openapi_and_validation_keep_secrets_out(browser, monkeypatch):
    from web.application.openapi import schema

    monkeypatch.setenv("SITE_LLM_API_KEY", "schema-secret-marker")
    exported = schema()
    assert "schema-secret-marker" not in json.dumps(exported)
    assert "/api/auth/login" in exported["paths"]
    assert "key" not in exported["components"]["schemas"]["ProviderDTO"]["properties"]
    assert "password" not in exported["components"]["schemas"]["UserDTO"]["properties"]
    for route in exported["paths"].values():
        for operation in route.values():
            assert "422" not in operation["responses"]
    assert "/api/auth/login" not in (await browser.get("/openapi.json")).json()["paths"]
    invalid = await browser.post(
        "/api/providers", json={"name": "bad", "key": "secret-marker", "models": False}
    )
    assert invalid.status_code == 400 and invalid.json() == {"error": "服务商配置格式无效"}
    malformed = await browser.post(
        "/api/chat",
        headers={"content-type": "application/json", "x-assistant": ""},
        content=b'{"secret":"private"',
    )
    assert malformed.status_code == 403
    malformed = await browser.post(
        "/api/chat", headers={"content-type": "application/json"}, content=b'{"secret":"private"'
    )
    assert malformed.status_code == 400 and malformed.json() == {"error": "请求格式无效"}
