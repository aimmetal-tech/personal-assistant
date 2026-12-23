import httpx
import pytest

from assistant import AssistantError, settings
from assistant.outbound import PublicTransport, public_ip
from web import providers, server

DEEP = {
    "url": "https://api.deepseek.com",
    "name": "DeepSeek",
    "chatPath": "/anthropic",
    "modelsPath": "/models",
    "key": "test-only",
}


async def test_catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "PROFILE", tmp_path)
    app = server.create_app("localhost")
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://localhost",
            headers={"X-Assistant": "web"},
        ) as c,
    ):
        r = await c.post("/api/providers", json=DEEP)
        assert r.status_code == 200 and "test-only" not in r.text
        provider = r.json()["providers"][0]
        id = provider["id"]
        for group in ("LLM", "INTENT"):
            result = await c.post("/api/settings/" + group, json={"provider": id, "model": "m"})
            assert result.status_code == 200
        path = "/api/providers/" + id
        assert (await c.delete(path)).status_code == 400
        assert (
            await c.put(path, json={**provider, "url": "https://other.example"})
        ).status_code == 400
        changed = {
            **provider,
            "url": provider["url"] + "/",
            "chatPath": "/chat",
            "apiPath": "/api",
            "modelsPath": "/api/models",
        }
        result = await c.put(path, json=changed)
        assert result.is_success and "test-only" not in result.text
        saved = settings.read_settings()
        assert saved["LLM_API_KEY"] == saved["DASHSCOPE_API_KEY"] == "test-only"
        assert saved["LLM_BASE_URL"] == provider["url"] + "/chat"
        assert (await c.put(path, json={**provider, "key": "changed"})).status_code == 200
        saved = settings.read_settings()
        assert saved["LLM_API_KEY"] == saved["DASHSCOPE_API_KEY"] == "changed"
        for group in ("LLM", "INTENT"):
            await c.post("/api/settings/" + group, json={"reset": True})
        assert (await c.delete(path)).json()["providers"] == []


async def test_detect(monkeypatch):
    async def request(self, request, **kwargs):
        req = request
        assert str(req.url) == "https://api.deepseek.com/models"
        assert req.headers["authorization"] == "Bearer test-only"
        return httpx.Response(
            200, request=req, json={"data": [{"id": "m"}, {"id": "m"}, {"id": "n"}]}
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", request)
    item = await providers.validate(DEEP, None, False)
    draft = {**item, "key": "", "chatPath": "/other"}
    validated = await providers.validate(draft, item, False)
    assert await providers.detect(validated, False) == {"models": ["m", "n"]}
    legacy = {
        "LLM_BASE_URL": "https://api.deepseek.com/anthropic",
        "LLM_MODEL": "m",
        "LLM_API_KEY": "test-only",
    }
    result = providers.listing(legacy)
    assert result["providers"][0]["modelsPath"] == "/models"
    assert "test-only" not in str(result)


async def test_blocked_intent_skips_advice():
    from assistant.intent import classify

    trace = {}
    cfg = settings.UserSettings(
        {"DASHSCOPE_API_KEY": "test", "DASHSCOPE_BASE_URL": "https://127.0.0.1"}
    )
    assert await classify("问题", False, trace, [], cfg) is None
    assert trace["intent_error"]


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "::1",
        "169.254.169.254",
        "100.125.5.1",
        "192.168.0.1",
        "198.18.1.149",
        "::ffff:10.0.0.1",
        "fc00::2",
        "0.0.0.0",
    ],
)
def test_private_addresses(ip):
    assert not public_ip(ip)


async def test_pin_and_redirect(monkeypatch):
    import asyncio

    loop = asyncio.get_running_loop()

    async def dns(*args, **kwargs):
        return [(0, 0, 0, "", ("1.1.1.1", 443))]

    async def send(self, request):
        assert request.url.host == "1.1.1.1"
        assert request.headers["host"] == request.extensions["sni_hostname"] == "provider.test"
        return httpx.Response(302, headers={"location": "https://elsewhere.test"})

    monkeypatch.setattr(loop, "getaddrinfo", dns)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    async with httpx.AsyncClient(transport=PublicTransport()) as client:
        with pytest.raises(httpx.RequestError):
            await client.get("https://provider.test/models")
    with pytest.raises(AssistantError):
        await providers.validate({**DEEP, "url": "http://proxy.test"}, None, True)
