import asyncio
import json

import httpx
import httpx2
import pytest
from langchain_core.messages import HumanMessage

from assistant import AssistantError, settings
from assistant.model import Usage, chat_model
from assistant.outbound import MessagesTransport, PublicTransport, chat_http, public_ip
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
    from unittest.mock import AsyncMock

    monkeypatch.setattr("web.profile.test_connection", AsyncMock())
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


@pytest.mark.parametrize(
    ("http", "transport"), [(httpx, PublicTransport), (httpx2, MessagesTransport)]
)
async def test_pin_and_redirect(monkeypatch, http, transport):
    loop = asyncio.get_running_loop()

    async def dns(*args, **kwargs):
        return [(0, 0, 0, "", ("1.1.1.1", 443))]

    async def send(self, request):
        assert request.url.host == "1.1.1.1"
        assert request.headers["host"] == request.extensions["sni_hostname"] == "provider.test"
        return http.Response(302, headers={"location": "https://elsewhere.test"})

    monkeypatch.setattr(loop, "getaddrinfo", dns)
    monkeypatch.setattr(http.AsyncHTTPTransport, "handle_async_request", send)
    async with http.AsyncClient(transport=transport()) as client:
        with pytest.raises(http.RequestError):
            await client.get("https://provider.test/models")
    with pytest.raises(AssistantError):
        await providers.validate({**DEEP, "url": "http://proxy.test"}, None, True)


async def test_account_messages_sdk_pins_peer_and_parses_usage(monkeypatch):
    config = settings.UserSettings(
        {
            "LLM_BASE_URL": "https://provider.test",
            "LLM_API_KEY": "test-only",
            "LLM_MODEL": "gpt-6-luna",
        }
    )

    async def dns(host, *args, **kwargs):
        assert host == "provider.test"
        return [(0, 0, 0, "", ("1.1.1.1", 443))]

    async def send(self, request):
        assert str(request.url) == "https://1.1.1.1/v1/messages"
        assert request.headers["host"] == request.extensions["sni_hostname"] == "provider.test"
        assert request.headers["authorization"] == "Bearer test-only"
        payload = json.loads(await request.aread())
        assert payload["model"] == "gpt-6-luna"
        assert payload["tools"][0]["name"] == "confirm"
        return httpx2.Response(
            200,
            json={
                "id": "msg_test",
                "type": "message",
                "role": "assistant",
                "content": [{"type": "text", "text": "OK"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 138, "output_tokens": 5, "cache_read_input_tokens": 3328},
            },
        )

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", dns)
    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", send)
    async with chat_http(config) as client:
        usage = Usage(chat_model(settings=config, http=client))
        reply = await usage.ask(
            "decision",
            [HumanMessage("你好")],
            [
                {
                    "name": "confirm",
                    "description": "确认",
                    "input_schema": {"type": "object", "properties": {}},
                }
            ],
        )
        assert reply.text == "OK"
        assert usage.calls[0]["output"] == 5
        assert usage.calls[0]["cache_read"] == 3328


@pytest.mark.parametrize("mode", ["ok", "interrupted", "partial", "wrong_stop"])
async def test_messages_stream_phases(monkeypatch, mode):
    config = settings.UserSettings(
        {"LLM_BASE_URL": "https://provider.test", "LLM_API_KEY": "test", "LLM_MODEL": "test"}
    )

    async def dns(*args, **kwargs):
        return [(0, 0, 0, "", ("1.1.1.1", 443))]

    async def send(self, request):
        assert json.loads(await request.aread())["stream"]
        events = [
            {
                "type": "message_start",
                "message": {
                    "type": "message",
                    "id": "msg",
                    "role": "assistant",
                    "model": "test",
                    "content": [],
                    "usage": {"input_tokens": 17, "output_tokens": 1},
                },
            }
        ]
        for i, (block, delta) in enumerate(
            [
                (
                    {"type": "thinking", "thinking": "", "signature": ""},
                    {"type": "thinking_delta", "thinking": "private"},
                ),
                ({"type": "text", "text": ""}, {"type": "text_delta", "text": "好"}),
                (
                    {"type": "tool_use", "id": "abc", "name": "note_search", "input": {}},
                    {"type": "input_json_delta", "partial_json": '{"query":"test"}'},
                ),
            ]
        ):
            events.extend(
                [
                    {"type": "content_block_start", "index": i, "content_block": block},
                    {"type": "content_block_delta", "index": i, "delta": delta},
                    {"type": "content_block_stop", "index": i},
                ]
            )
        if mode == "partial":
            events[-2]["delta"]["partial_json"] = '{"query":"test'
        if mode != "interrupted":
            events.extend(
                [
                    {
                        "type": "message_delta",
                        "delta": {
                            "stop_reason": "end_turn" if mode == "wrong_stop" else "tool_use",
                            "stop_sequence": None,
                        },
                        "usage": {"input_tokens": 17, "output_tokens": 9},
                    },
                    {"type": "message_stop"},
                ]
            )
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content="".join(
                f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events
            ).encode(),
        )

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", dns)
    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", send)
    async with chat_http(config) as client:
        usage = Usage(chat_model(settings=config, http=client))
        phases = []
        call = usage.ask(
            "decision",
            [HumanMessage("查笔记")],
            [
                {
                    "name": "note_search",
                    "description": "查找",
                    "input_schema": {"type": "object", "properties": {}},
                }
            ],
            on_phase=phases.append,
        )
        if mode != "ok":
            with pytest.raises(AssistantError, match="中断|未执行"):
                await call
            return
        reply = await call
        assert reply.text == "好" and reply.tool_calls[0]["args"] == {"query": "test"}
        assert list(dict.fromkeys(phases)) == ["waiting", "thinking", "reply", "tool_input"]
        assert usage.calls[0]["input"] == 17 and usage.calls[0]["output"] == 9


async def test_vision_gate(monkeypatch):
    from web import profile

    blocks, expected = profile.challenge()
    assert [b["type"] for b in blocks] == ["image", "image", "text"]
    assert expected.split(",")[0] not in blocks[-1]["text"].lower()
    monkeypatch.setattr(profile, "challenge", lambda: (blocks, expected))
    config = {"LLM_MODEL": "test", "LLM_API_KEY": "test", "LLM_BASE_URL": "https://example.org"}
    from langchain_core.messages import AIMessage

    responses = iter(["hello", expected])

    async def ask(self, stage, messages):
        assert messages[0].content == blocks
        return AIMessage(next(responses))

    monkeypatch.setattr(Usage, "ask", ask)
    with pytest.raises(AssistantError, match="未通过识图"):
        await profile.verify(config)
    await profile.verify(config)
    await profile.verify(config)
    assert profile.view(config)["tested"]
    config["LLM_MODEL"] = "other"
    assert not profile.view(config)["tested"]
