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
    monkeypatch.setenv("APP_ENCRYPTION_KEY", "x" * 32)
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
        assert (
            await client.post("/api/auth/verify", json={"email": email, "code": sent[email]})
        ).status_code == 400
        assert (
            await client.post("/api/auth/send-code", json={"email": email, "token": "ok"})
        ).status_code == 429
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
