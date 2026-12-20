import json
import re
from contextlib import asynccontextmanager

import httpx
import pytest
from starlette.applications import Starlette

from web.auth import portal

ORIGIN = "https://assistant.example.org"


@asynccontextmanager
async def session(tmp_path, monkeypatch, application=None):
    for name in ("TURNSTILE_SITE_KEY", "TURNSTILE_SECRET_KEY", "RESEND_FROM", "RESEND_API_KEY"):
        monkeypatch.setenv(name, "test")
    monkeypatch.setenv("APP_ENCRYPTION_KEY", "eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHg=")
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

    app = portal(
        tmp_path, ORIGIN, application or Starlette(), transport=httpx.MockTransport(handle)
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url=ORIGIN,
            headers={"Origin": ORIGIN, "X-Assistant": "web"},
        ) as client,
    ):
        yield client, sent, app.state.db


async def login(client, sent, email):
    assert (
        await client.post("/api/auth/send-code", json={"email": email, "token": "ok"})
    ).status_code == 200
    result = await client.post("/api/auth/verify", json={"email": email, "code": sent[email]})
    assert result.status_code == 200
    return result


@pytest.mark.asyncio
async def test_login(tmp_path, monkeypatch):
    async with session(tmp_path, monkeypatch) as (client, sent, db):
        assert (await client.get("/api/history")).status_code == 401
        assert (await client.get("/readyz")).status_code == 200
        assert (await client.get("/")).headers["location"] == "/login"
        assert (
            await client.post("/api/auth/send-code", headers={"origin": "https://bad.test"})
        ).status_code == 403
        email = "a@example.org"
        assert (
            await client.post("/api/auth/send-code", json={"email": email, "token": "no"})
        ).status_code == 400
        assert not sent
        result = await login(client, sent, email)
        assert "HttpOnly" in result.headers["set-cookie"]
        assert (await client.get("/api/auth/me")).json()["email"] == email
        assert (await client.get("/api/auth/me")).json()["enabled"] is True
        assert (
            await client.post("/api/auth/verify", json={"email": email, "code": sent[email]})
        ).status_code == 400
        assert (
            await client.post("/api/auth/send-code", json={"email": email, "token": "ok"})
        ).status_code == 429
        client.headers["X-Account"] = (await client.get("/api/auth/me")).json()["uid"]
        assert (await client.post("/api/auth/logout")).status_code == 200
        assert (await client.get("/api/auth/me")).status_code == 401
        assert not db.execute("select * from sessions").fetchall()


async def test_attempts_and_expiry(tmp_path, monkeypatch):
    async with session(tmp_path, monkeypatch) as (client, sent, db):
        for email in ("a@example.org", "b@example.org"):
            await client.post("/api/auth/send-code", json={"email": email, "token": "ok"})
            if email.startswith("a"):
                with db:
                    db.execute("UPDATE codes SET expires=0")
            else:
                wrong = "111111" if sent[email] == "000000" else "000000"
                for _ in range(5):
                    assert (
                        await client.post("/api/auth/verify", json={"email": email, "code": wrong})
                    ).status_code == 400
            assert (
                await client.post("/api/auth/verify", json={"email": email, "code": sent[email]})
            ).status_code == 400


async def test_account_isolation(tmp_path, monkeypatch):
    from contextlib import closing
    from uuid import uuid4

    from assistant.timeline import Timeline
    from web import server
    from web.accounts import ENDPOINTS, Account, sweep

    monkeypatch.setenv("LLM_API_KEY", "sitekey")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sitekey")
    async with session(tmp_path, monkeypatch, server.create_app(None, root=tmp_path)) as (
        client,
        sent,
        db,
    ):
        await login(client, sent, "one@example.org")
        uid = (await client.get("/api/auth/me")).json()["uid"]
        client.headers["X-Account"] = uid
        url = "/api/settings/LLM"
        data = {"model": "m", "url": "https://bad.example.org", "key": "private-key"}
        assert (await client.post(url, json=data)).status_code == 400
        data["url"] = ENDPOINTS["LLM"][0]
        response = await client.post(url, json=data)
        assert response.status_code == 200 and "private-key" not in response.text
        assert b"private-key" not in db.execute("select settings from users").fetchone()[0]
        account = Account(tmp_path, db, uid)
        assert account.load()["LLM_API_KEY"] == "private-key"
        assert (
            await client.post("/api/settings/worker", json={"enabled": False})
        ).status_code == 200
        assert not account.load().enabled
        with closing(Timeline(account.root)) as timeline, timeline.db:
            timeline.db.execute(
                "insert into web_turns(source,day,request,status,updated) values ('a','today','private-text','running',0)"
            )
        assert "private-text" in (await client.get("/api/history")).text
        await login(client, sent, "two@example.org")
        assert (await client.post("/api/auth/logout")).status_code == 401
        assert (await client.get("/api/history")).status_code == 401
        client.headers["X-Account"] = (await client.get("/api/auth/me")).json()["uid"]
        assert (await client.get("/api/history")).json()["turns"] == []
        assert not any(v["keySet"] for v in (await client.get("/api/settings")).json().values())
        assert (
            await client.post("/api/chat", json={"text": "hi", "request_id": str(uuid4())})
        ).status_code == 400
        await sweep(tmp_path, db)


async def test_concurrent_accounts_same_request(tmp_path, monkeypatch):
    import asyncio
    from uuid import uuid4

    from starlette.responses import JSONResponse

    from web import server

    async with session(tmp_path, monkeypatch, server.create_app(None, root=tmp_path)) as (
        client,
        sent,
        _db,
    ):
        gate = asyncio.Barrier(2)

        async def chat(timeline, source, text, account):
            await asyncio.wait_for(gate.wait(), timeout=5)
            assert timeline.root == tmp_path / "users" / account.uid
            return JSONResponse({"reply": account.uid})

        monkeypatch.setattr(server, "chat", chat)
        req = {"request_id": str(uuid4()), "text": "query"}
        requests = []
        uids = []
        for email in ("a@a.com", "b@b.com"):
            client.cookies.clear()
            await login(client, sent, email)
            uid = (await client.get("/api/auth/me")).json()["uid"]
            uids.append(uid)
            requests.append(
                client.build_request("POST", "/api/chat", json=req, headers={"X-Account": uid})
            )
        results = await asyncio.gather(*(client.send(request) for request in requests))
        assert [result.json()["reply"] for result in results] == uids
