import json
import re
import time
from contextlib import asynccontextmanager

import httpx
import pytest
from sqlalchemy import delete, select, update

from assistant.checkpoints.do import ConversationDO, WebTurnDO
from assistant.database.session import session as storage
from assistant.memory.do import ProcessedDO
from tests.accounts import clear_accounts
from web.application.app import create_app
from web.auth.do import CodeDO, LoginAttemptDO, SendDO, SessionDO, UserDO

ORIGIN = "https://assistant.example.org"
PASSWORD = "local test passphrase"


@pytest.fixture(autouse=True)
def clean_accounts():
    clear_accounts()


@asynccontextmanager
async def session(tmp_path, monkeypatch):
    for name in ("TURNSTILE_SITE_KEY", "TURNSTILE_SECRET_KEY", "RESEND_FROM", "RESEND_API_KEY"):
        monkeypatch.setenv(name, "test")
    monkeypatch.setenv("APP_ENCRYPTION_KEY", "eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHg=")
    from unittest.mock import AsyncMock

    monkeypatch.setattr("web.onboarding.profile.test_connection", AsyncMock())
    sent = {}

    def handle(request):
        if request.url.host == "challenges.cloudflare.com":
            return httpx.Response(
                200,
                json={
                    "success": b"response=ok" in request.content,
                    "hostname": "assistant.example.org",
                },
            )
        assert request.url.host == "api.resend.com"
        msg = json.loads(request.content)
        sent[msg["to"][0]] = re.search("[0-9]{6}", msg["text"])[0]
        return httpx.Response(200)

    app = create_app(root=tmp_path, origin=ORIGIN, transport=httpx.MockTransport(handle))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url=ORIGIN,
            headers={"Origin": ORIGIN, "X-Assistant": "web"},
        ) as client,
    ):
        yield client, sent, app


async def register(client, sent, email):
    assert (
        await client.post("/api/auth/send-code", json={"email": email, "token": "ok"})
    ).status_code == 200
    result = await client.post(
        "/api/auth/register", json={"email": email, "code": sent[email], "password": PASSWORD}
    )
    assert result.status_code == 200
    return result


@pytest.mark.asyncio
async def test_registration_and_password_login(tmp_path, monkeypatch):
    async with session(tmp_path, monkeypatch) as (client, sent, _):
        assert (await client.get("/api/history")).status_code == 401
        assert (await client.get("/readyz")).status_code == 200
        for page in ("/", "/login", "/settings", "/docs", "/openapi.json"):
            assert (await client.get(page)).status_code == 404
        assert (await client.get("/api/auth/me")).status_code == 401
        assert (
            await client.post("/api/auth/send-code", headers={"origin": "https://bad.test"})
        ).status_code == 403
        email = "a@example.org"
        assert (
            await client.post("/api/auth/send-code", json={"email": email, "token": "no"})
        ).status_code == 400
        assert not sent
        result = await register(client, sent, email)
        assert "HttpOnly" in result.headers["set-cookie"]
        assert (await client.get("/api/auth/me")).json()["email"] == email
        assert (await client.get("/api/auth/me")).json()["enabled"] is True
        assert (
            await client.post(
                "/api/auth/register",
                json={"email": email, "code": sent[email], "password": PASSWORD},
            )
        ).status_code == 400
        assert (
            await client.post("/api/auth/send-code", json={"email": email, "token": "ok"})
        ).status_code == 429
        client.headers["X-Account"] = (await client.get("/api/auth/me")).json()["uid"]
        assert (await client.post("/api/auth/logout")).status_code == 200
        assert (await client.get("/api/auth/me")).status_code == 401
        with storage(None) as db:
            assert db.scalar(select(SessionDO)) is None
            assert PASSWORD.encode() not in db.scalar(select(UserDO.password_hash))
        sent.clear()
        for address in (email, "missing@example.org"):
            wrong = await client.post(
                "/api/auth/login", json={"email": address, "password": "wrong test passphrase"}
            )
            assert wrong.status_code == 400 and wrong.json() == {"error": "邮箱或密码错误"}
        assert (await client.get("/api/auth/me")).status_code == 401
        assert (
            await client.post(
                "/api/auth/login", json={"email": email.upper(), "password": PASSWORD}
            )
        ).status_code == 200
        assert (await client.get("/api/auth/me")).json()["uid"] == client.headers["X-Account"]
        assert not sent


async def test_stream_stops_after_logout(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from web.auth.portal import COOKIE, digest

    async with session(tmp_path, monkeypatch) as (client, sent, app):
        await register(client, sent, "events@example.org")
        uid = (await client.get("/api/auth/me")).json()["uid"]
        client.headers["X-Account"] = uid
        directory = tmp_path / "users" / uid
        request = SimpleNamespace(
            app=app, state=SimpleNamespace(account=True, session=digest(client.cookies[COOKIE]))
        )
        stream = app.state.events.events(request, uid, directory)
        assert (await anext(stream)).startswith("data:")
        assert (await client.post("/api/auth/logout")).is_success
        app.state.events.publish(directory, {"type": "sync", "history": "*"})
        assert await anext(stream, None) is None
        assert directory not in app.state.events.listeners


async def test_concurrent_code_delivery_and_single_use(tmp_path, monkeypatch):
    import asyncio

    async with session(tmp_path, monkeypatch) as (client, sent, _):
        email = "race@example.org"
        sends = await asyncio.gather(
            *(
                client.post("/api/auth/send-code", json={"email": email, "token": "ok"})
                for _ in range(2)
            )
        )
        assert sorted(r.status_code for r in sends) == [200, 429]
        registrations = await asyncio.gather(
            *(
                client.post(
                    "/api/auth/register",
                    json={"email": email, "code": sent[email], "password": PASSWORD},
                )
                for _ in range(2)
            )
        )
        assert sorted(r.status_code for r in registrations) == [200, 400]


async def test_legacy_account_sets_password_once(tmp_path, monkeypatch):
    with storage(None) as db:
        db.add(UserDO(id="legacy", email="old@example.org", settings=b"settings", enabled=0))
    email = "old@example.org"
    async with session(tmp_path, monkeypatch) as (client, sent, _):
        login = {"email": email, "password": PASSWORD}
        assert (await client.post("/api/auth/login", json=login)).status_code == 400
        await register(client, sent, email)
        assert (await client.get("/api/auth/me")).json() == {
            "uid": "legacy",
            "email": email,
            "enabled": False,
        }
        with storage(None) as db:
            settings, stored = db.execute(select(UserDO.settings, UserDO.password_hash)).one()
            assert settings == b"settings"
            db.execute(delete(SendDO))
        assert (
            await client.post("/api/auth/send-code", json={"email": email, "token": "ok"})
        ).status_code == 200
        assert (
            await client.post(
                "/api/auth/register",
                json={"email": email, "code": sent[email], "password": "another test passphrase"},
            )
        ).status_code == 409
        with storage(None) as db:
            assert db.scalar(select(UserDO.password_hash)) == stored
        client.cookies.clear()
        assert (await client.post("/api/auth/login", json=login)).status_code == 200


async def test_password_login_rate_limit(tmp_path, monkeypatch):
    async with session(tmp_path, monkeypatch) as (client, sent, _):
        email = "a@example.org"
        await register(client, sent, email)
        client.cookies.clear()
        login = {"email": email, "password": PASSWORD}
        for _ in range(10):
            assert (
                await client.post(
                    "/api/auth/login", json={**login, "password": "wrong test passphrase"}
                )
            ).status_code == 400
        assert (
            await client.post("/api/auth/login", json=login, headers={"X-Real-IP": "192.0.2.2"})
        ).status_code == 429
        with storage(None) as db:
            db.execute(update(LoginAttemptDO).values(created=0))
            db.add_all(
                LoginAttemptDO(
                    email=f"other{i}@example.org", ip="192.0.2.3", created=int(time.time())
                )
                for i in range(50)
            )
        assert (
            await client.post("/api/auth/login", json=login, headers={"X-Real-IP": "192.0.2.3"})
        ).status_code == 429
        assert (await client.post("/api/auth/login", json=login)).status_code == 200


async def test_attempts_and_expiry(tmp_path, monkeypatch):
    async with session(tmp_path, monkeypatch) as (client, sent, _):
        for email in ("a@example.org", "b@example.org"):
            await client.post("/api/auth/send-code", json={"email": email, "token": "ok"})
            if email.startswith("a"):
                with storage(None) as db:
                    db.execute(update(CodeDO).values(expires=0))
            else:
                wrong = "111111" if sent[email] == "000000" else "000000"
                for _ in range(5):
                    assert (
                        await client.post(
                            "/api/auth/register",
                            json={"email": email, "code": wrong, "password": PASSWORD},
                        )
                    ).status_code == 400
            assert (
                await client.post(
                    "/api/auth/register",
                    json={"email": email, "code": sent[email], "password": PASSWORD},
                )
            ).status_code == 400
        with storage(None) as db:
            assert db.scalar(select(UserDO.id)) is None


async def test_account_isolation(tmp_path, monkeypatch):
    from uuid import uuid4

    from web.accounts.account import ENDPOINTS, Account
    from web.accounts.worker import sweep

    monkeypatch.setattr("web.accounts.worker.Path", lambda _: tmp_path / "heartbeat")

    monkeypatch.setenv("LLM_API_KEY", "sitekey")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sitekey")
    async with session(tmp_path, monkeypatch) as (client, sent, _):
        await register(client, sent, "one@example.org")
        uid = (await client.get("/api/auth/me")).json()["uid"]
        client.headers["X-Account"] = uid
        url = "/api/settings/LLM"
        data = {"model": "m", "url": "https://bad.example.org", "key": "private-key"}
        assert (await client.post(url, json=data)).status_code == 400
        data["url"] = ENDPOINTS["LLM"][0]
        response = await client.post(url, json=data)
        assert response.status_code == 200 and "private-key" not in response.text
        with storage(None) as db:
            assert b"private-key" not in db.scalar(select(UserDO.settings))
        account = Account(tmp_path, uid)
        assert account.load()["LLM_API_KEY"] == "private-key"
        profile = (await client.get("/api/profile")).json()
        profile["fields"]["userName"] = "private-name"
        profile["step"] = 3
        assert (await client.put("/api/profile", json=profile)).is_success
        assert (await client.get("/api/profile")).json()["step"] == 3
        with storage(None) as db:
            assert b"private-name" not in db.scalar(select(UserDO.settings))
        assert (
            await client.post("/api/settings/worker", json={"enabled": False})
        ).status_code == 200
        assert not account.load().enabled
        with storage(account.root) as db:
            db.add(
                WebTurnDO(
                    seq=1,
                    source="a",
                    day="today",
                    request="private-text",
                    status="running",
                    updated=0,
                )
            )
        assert "private-text" in (await client.get("/api/history")).text
        await register(client, sent, "two@example.org")
        assert (await client.post("/api/auth/logout")).status_code == 401
        assert (await client.get("/api/history")).status_code == 401
        client.headers["X-Account"] = (await client.get("/api/auth/me")).json()["uid"]
        assert (await client.get("/api/history")).json()["turns"] == []
        assert (await client.get("/api/profile")).json()["fields"]["userName"] == ""
        assert not any(v["keySet"] for v in (await client.get("/api/settings")).json().values())
        assert (
            await client.post("/api/chat", json={"text": "hi", "request_id": str(uuid4())})
        ).status_code == 400
        await sweep(tmp_path)


async def test_concurrent_accounts_same_request(tmp_path, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from fastapi.responses import JSONResponse

    monkeypatch.setattr("web.onboarding.profile.test_embedding", AsyncMock())
    monkeypatch.setattr(
        "assistant.memory.maintenance.backfill_account", AsyncMock(return_value={"paused": False})
    )
    async with session(tmp_path, monkeypatch) as (client, sent, _):
        gate = asyncio.Barrier(2)

        async def chat(timeline, source, text, settings, account):
            await asyncio.wait_for(gate.wait(), timeout=5)
            assert timeline.root == tmp_path / "users" / account.uid
            return JSONResponse({"reply": account.uid})

        monkeypatch.setattr("web.chat.routes.chat", chat)
        req = {"request_id": str(uuid4()), "text": "query"}
        requests = []
        uids = []
        for email in ("a@a.com", "b@b.com"):
            client.cookies.clear()
            await register(client, sent, email)
            uid = (await client.get("/api/auth/me")).json()["uid"]
            assert (
                await client.post(
                    "/api/settings/EMBEDDING",
                    json={"key": "sk-qw-payg-test", "confirm": True},
                    headers={"X-Account": uid},
                )
            ).is_success
            uids.append(uid)
            requests.append(
                client.build_request("POST", "/api/chat", json=req, headers={"X-Account": uid})
            )
        results = await asyncio.gather(*(client.send(request) for request in requests))
        assert [result.json()["reply"] for result in results] == uids


async def test_model_switch_and_refresh_during_reply(tmp_path, monkeypatch, embeddings):
    import asyncio
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from langchain_core.messages import AIMessage

    from web.accounts.account import ENDPOINTS

    started, release = asyncio.Event(), asyncio.Event()

    class Model:
        def __init__(self, *, settings, **kwargs):
            self.settings = settings

        def bind_tools(self, specs, **kwargs):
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
                            "id": "ext",
                            "args": {"facts": [], "clarify": "", "task_only": True},
                        }
                    ],
                    usage_metadata={"input_tokens": 2, "output_tokens": 1, "total_tokens": 3},
                )
            started.set()
            await release.wait()
            return AIMessage(
                self.settings["LLM_MODEL"],
                usage_metadata={"input_tokens": 5, "output_tokens": 1, "total_tokens": 6},
            )

    @asynccontextmanager
    async def mock_emb(**kwargs):
        yield embeddings

    monkeypatch.setattr("assistant.agent.graph.chat_model", Model)
    monkeypatch.setattr("assistant.agent.graph.embedding_client", mock_emb)
    monkeypatch.setattr("web.onboarding.profile.test_embedding", AsyncMock())
    monkeypatch.setattr(
        "assistant.memory.maintenance.backfill_account", AsyncMock(return_value={"paused": False})
    )
    async with session(tmp_path, monkeypatch) as (client, sent, _):
        await register(client, sent, "switch@example.org")
        client.headers["X-Account"] = (await client.get("/api/auth/me")).json()["uid"]
        data = {"model": "first", "url": ENDPOINTS["LLM"][0], "key": "test-only"}
        assert (await client.post("/api/settings/LLM", json=data)).is_success
        assert (
            await client.post(
                "/api/settings/EMBEDDING", json={"key": "sk-qw-payg-test", "confirm": True}
            )
        ).is_success
        req = {"text": "你好", "request_id": str(uuid4())}
        task = asyncio.create_task(client.post("/api/chat", json=req))
        try:
            async with asyncio.timeout(15):
                await started.wait()
            async with asyncio.timeout(2):
                catalog = (await client.get("/api/providers")).json()
                selection = {"provider": catalog["bindings"]["LLM"], "model": "second"}
                assert (await client.post("/api/settings/LLM", json=selection)).is_success
                assert (await client.get("/api/settings")).json()["LLM"]["model"] == "second"
                turns = (await client.get("/api/history")).json()["turns"]
                assert turns[0]["status"] == "running"
                assert (await client.post("/api/chat", json=req)).status_code == 409
        finally:
            release.set()
            first = await task
        assert first.json()["reply"] == "first"
        req["request_id"] = str(uuid4())
        assert (await client.post("/api/chat", json=req)).json()["reply"] == "second"


async def test_reset_isolated_per_account(tmp_path, monkeypatch):
    from web.accounts.account import Account

    async with session(tmp_path, monkeypatch) as (client, sent, _):
        accounts = []
        for email in ("first@example.org", "second@example.org"):
            client.cookies.clear()
            await register(client, sent, email)
            uid = (await client.get("/api/auth/me")).json()["uid"]
            client.headers["X-Account"] = uid
            account = Account(tmp_path, uid)
            accounts.append(account)
            account.save({"LLM_API_KEY": "private", "WEB_PROFILE": {"version": 1}})
            assert (await client.post("/api/conversations", json={})).is_success
            with storage(account.root) as db:
                db.add(ProcessedDO(source="test", digest="personal", revoked=0))
        first, second = accounts
        models = {
            "LLM_API_KEY": "second-key",
            "LLM_BASE_URL": "https://example.org",
            "LLM_MODEL": "chat",
            "EMBEDDING_API_KEY": "embed-key",
            "DASHSCOPE_INTENT_MODEL": "intent",
            "PROVIDERS": {
                "p": {"name": "model", "url": "https://example.org", "key": "second-key"}
            },
            "BINDINGS": {"LLM": "p"},
        }
        second.save({**models, "WEB_PROFILE": {"version": 1}, "TAVILY_API_KEY": "search"})
        second.enable_worker(False)
        assert (await client.post("/api/assistant/reset", json={"confirm": True})).is_success
        assert (await client.get("/api/auth/me")).json()["uid"] == second.uid
        fresh = second.load()
        assert fresh.pop("WEB_INSTANCE")
        assert fresh == models
        assert not fresh.enabled
        with storage(second.root) as db:
            assert db.scalar(select(ProcessedDO)) is None
            assert db.scalar(select(ConversationDO)) is None
        assert first.load()["LLM_API_KEY"] == "private"
        with storage(first.root) as db:
            assert db.scalar(select(ProcessedDO.digest)) == "personal"
            assert db.scalar(select(ConversationDO.id).where(ConversationDO.id != "main"))


async def test_site_defaults_account_storage_and_rotation(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from web.accounts.account import ENDPOINTS, Account
    from web.onboarding import profile

    monkeypatch.setenv("LLM_API_KEY", "cli-only")
    monkeypatch.setenv("RERANK_API_KEY", "cli-only")
    monkeypatch.setenv("SITE_LLM_BASE_URL", ENDPOINTS["LLM"][0])
    monkeypatch.setenv("SITE_LLM_MODEL", "vision")
    monkeypatch.setenv("SITE_DASHSCOPE_BASE_URL", "https://site.invalid/v1")
    monkeypatch.setenv("SITE_DASHSCOPE_API_KEY", "site-intent-secret")
    monkeypatch.setenv("SITE_LLM_API_KEY", "site-vision-secret")
    monkeypatch.setenv("SITE_EMBEDDING_API_KEY", "site-embed-secret")
    monkeypatch.setattr(profile, "test_embedding", AsyncMock())
    monkeypatch.setattr(
        "assistant.memory.maintenance.backfill_account", AsyncMock(return_value={"paused": False})
    )
    async with session(tmp_path, monkeypatch) as (client, sent, _):
        assert (await client.get("/api/auth/me")).status_code == 401
        await register(client, sent, "site@example.org")
        uid = (await client.get("/api/auth/me")).json()["uid"]
        client.headers["X-Account"] = uid
        account = Account(tmp_path, uid)
        old = {
            "WEB_PROFILE": {"version": 1},
            "DASHSCOPE_API_KEY": "old-key",
            "DASHSCOPE_BASE_URL": "https://private.invalid",
            "BINDINGS": {"INTENT": "old"},
        }
        account.save(old)
        assert (await client.get("/settings")).status_code == 404
        assert set((await client.get("/api/settings")).json()) == {"LLM", "EMBEDDING", "RERANK"}
        assert (await client.get("/api/providers")).json() == {"bindings": {}, "providers": []}
        for body in ({"reset": True}, {"provider": "old", "model": "user"}):
            assert (await client.post("/api/settings/INTENT", json=body)).status_code == 400
            assert account.load() == old
        assert (await client.post("/api/settings/LLM/test", json={})).is_success
        assert (
            await client.post("/api/settings/EMBEDDING/test", json={"confirm": True})
        ).is_success
        assert account.runtime().ready
        assert "RERANK_API_KEY" not in account.runtime()
        assert profile.view(account.runtime())["tested"]
        for path in ("profile", "settings", "providers"):
            assert "secret" not in (await client.get("/api/" + path)).text
        assert "secret" not in str(account.load())
        assert (
            await client.post(
                "/api/settings/LLM", json={"url": ENDPOINTS["LLM"][0], "model": "other"}
            )
        ).status_code == 400
        assert (await client.post("/api/assistant/reset", json={"confirm": True})).is_success
        assert profile.view(account.runtime())["tested"]
        assert profile.embedding_ready(account.runtime())
        assert "secret" not in str(account.load())
        monkeypatch.setenv("SITE_LLM_API_KEY", "rotated")
        assert not profile.view(account.runtime())["tested"]
        assert profile.embedding_ready(account.runtime())
        assert profile.test_connection.await_count == 1
        assert profile.test_embedding.await_count == 1


async def test_production_worker_opens_accounts_database(tmp_path, monkeypatch):
    import asyncio

    from cryptography.fernet import Fernet

    from web.accounts import worker

    seen = []

    async def once(root):
        seen.append((root, len(worker.configured_users())))
        raise asyncio.CancelledError

    monkeypatch.setenv("APP_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(worker, "Path", lambda _: tmp_path / "heartbeat")
    monkeypatch.setattr(worker, "sweep", once)
    with pytest.raises(asyncio.CancelledError):
        await worker.schedule(tmp_path)
    assert seen == [(tmp_path, 0)]
