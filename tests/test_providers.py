import asyncio
import json

import httpx
import httpx2
import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from assistant import AssistantError
from assistant.inspection import traces as inspector
from assistant.models import endpoints, settings
from assistant.models.chat import Usage, chat_http, chat_model
from assistant.network.outbound import MessagesTransport, PublicTransport, public_ip
from web.accounts import account as account_config
from web.application import app as server
from web.onboarding import profile
from web.settings import providers

DEEP = {
    "url": "https://api.deepseek.com/anthropic",
    "name": "DeepSeek",
    "protocol": "anthropic",
    "key": "test-only",
}

QIANWEN = {
    "url": "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode",
    "name": "千问",
    "protocol": "openai-completions",
    "key": "qw-test-only",
}


def test_endpoint_resolution():
    assert (
        endpoints.chat_url(
            "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode", "openai-completions"
        )
        == "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1/chat/completions"
    )
    assert (
        endpoints.chat_url(
            "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1", "openai-completions"
        )
        == "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1/chat/completions"
    )
    assert (
        endpoints.chat_url(
            "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1/chat/completions",
            "openai-completions",
        )
        == "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1/chat/completions"
    )
    assert (
        endpoints.models_url(
            "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode", "openai-completions"
        )
        == "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1/models"
    )
    assert (
        endpoints.chat_url("https://api.openai.com", "openai-responses")
        == "https://api.openai.com/v1/responses"
    )
    assert (
        endpoints.chat_url("https://api.openai.com/v1/responses", "openai-responses")
        == "https://api.openai.com/v1/responses"
    )
    assert (
        endpoints.chat_url("https://open.bigmodel.cn/api/paas/v4", "openai-completions")
        == "https://open.bigmodel.cn/api/paas/v4/chat/completions"
    )
    assert (
        endpoints.chat_url(
            "https://generativelanguage.googleapis.com/v1beta/openai", "openai-completions"
        )
        == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    )
    assert endpoints.anthropic_base("https://api.anthropic.com/v1") == "https://api.anthropic.com"
    assert (
        endpoints.chat_url("https://dashscope.aliyuncs.com/apps/anthropic/v1", "anthropic")
        == "https://dashscope.aliyuncs.com/apps/anthropic/v1/messages"
    )
    assert (
        endpoints.models_url("https://api.anthropic.com/v1", "anthropic")
        == "https://api.anthropic.com/v1/models"
    )
    # DeepSeek official multi-protocol endpoints
    assert (
        endpoints.chat_url("https://api.deepseek.com", "openai-completions")
        == "https://api.deepseek.com/chat/completions"
    )
    assert (
        endpoints.chat_url("https://api.deepseek.com", "openai-responses")
        == "https://api.deepseek.com/responses"
    )
    assert (
        endpoints.chat_url("https://api.deepseek.com", "anthropic")
        == "https://api.deepseek.com/anthropic/v1/messages"
    )
    assert (
        endpoints.chat_url("https://api.deepseek.com/anthropic/messages", "anthropic")
        == "https://api.deepseek.com/anthropic/v1/messages"
    )
    assert endpoints.models_url("https://api.deepseek.com/anthropic", "anthropic") == (
        "https://api.deepseek.com/models"
    )
    assert endpoints.models_url("https://api.deepseek.com", "openai-responses") == (
        "https://api.deepseek.com/models"
    )
    with pytest.raises(AssistantError):
        endpoints.normalize_base_url("https://example.com/a/../b")


async def test_catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(account_config, "PROFILE", tmp_path)
    from unittest.mock import AsyncMock

    monkeypatch.setattr("web.onboarding.profile.test_connection", AsyncMock())
    app = server.create_app("localhost")
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://localhost",
            headers={"X-Assistant": "web"},
        ) as c,
    ):
        # Retired intent bindings cannot be created by stale clients.
        r_ds = await c.post("/api/providers", json=DEEP)
        assert r_ds.status_code == 200 and "test-only" not in r_ds.text
        ds = r_ds.json()["providers"][0]
        assert (
            await c.post("/api/settings/INTENT", json={"provider": ds["id"], "model": "m"})
        ).status_code == 400

        # Existing shared providers must keep their live LLM binding.
        r = await c.post("/api/providers", json=QIANWEN)
        assert r.status_code == 200 and "qw-test-only" not in r.text
        provider = next(p for p in r.json()["providers"] if p["name"] == "千问")
        pid = provider["id"]
        result = await c.post("/api/settings/LLM", json={"provider": pid, "model": "m"})
        assert result.status_code == 200
        saved = settings.read_settings()
        assert saved["LLM_PROTOCOL"] == "openai-completions"
        assert saved["LLM_BASE_URL"] == "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode"
        saved["BINDINGS"]["INTENT"] = pid
        saved.update(DASHSCOPE_BASE_URL="https://old.invalid", DASHSCOPE_API_KEY="legacy-secret")
        settings.write_settings(saved)
        assert (await c.get("/api/providers")).json()["bindings"] == {"LLM": pid}

        path = "/api/providers/" + pid
        assert (await c.delete(path)).status_code == 400
        assert (
            await c.put(path, json={**provider, "url": "https://other.example/v1"})
        ).status_code == 400
        assert (await c.put(path, json={**provider, "protocol": "anthropic"})).status_code == 200
        # Trailing slash + switching to openai-responses keeps key and syncs LLM_PROTOCOL
        changed = {
            **provider,
            "url": provider["url"] + "/",
            "protocol": "openai-responses",
        }
        result = await c.put(path, json=changed)
        assert result.is_success and "qw-test-only" not in result.text
        saved = settings.read_settings()
        assert (
            saved["LLM_API_KEY"] == "qw-test-only" and saved["DASHSCOPE_API_KEY"] == "legacy-secret"
        )
        assert saved["LLM_PROTOCOL"] == "openai-responses"
        assert (await c.put(path, json={**provider, "key": "changed"})).status_code == 200
        saved = settings.read_settings()
        assert saved["LLM_API_KEY"] == "changed" and saved["DASHSCOPE_API_KEY"] == "legacy-secret"
        await c.post("/api/settings/LLM", json={"reset": True})
        saved = settings.read_settings()
        saved["BINDINGS"]["INTENT"] = pid
        settings.write_settings(saved)
        assert (await c.delete(path)).status_code == 200
        assert (await c.delete("/api/providers/" + ds["id"])).json()["providers"] == []


def test_legacy_provider_migration():
    saved = {
        "PROVIDERS": {
            "p1": {
                "name": "百炼",
                "url": "https://dashscope.aliyuncs.com",
                "chatPath": "/apps/anthropic",
                "apiPath": "/compatible-mode/v1",
                "modelsPath": "/compatible-mode/v1/models",
                "rerankPath": "/api/v1/services/rerank/text-rerank/text-rerank",
                "models": ["qwen-max"],
                "key": "secret-bailian",
            }
        },
        "BINDINGS": {"LLM": "p1", "INTENT": "p1", "RERANK": "p1"},
    }
    items, bindings = providers.catalog(saved)
    assert items[bindings["LLM"]]["protocol"] == "anthropic"
    assert items[bindings["LLM"]]["url"] == "https://dashscope.aliyuncs.com/apps/anthropic"
    assert "INTENT" not in bindings
    assert any(
        p["url"] == "https://dashscope.aliyuncs.com/compatible-mode/v1" for p in items.values()
    )
    assert items[bindings["RERANK"]]["protocol"] == "openai-completions"
    assert (
        items[bindings["RERANK"]]["url"]
        == "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
    )
    assert all("chatPath" not in v and v["key"] == "secret-bailian" for v in items.values())


def test_retired_intent_binding_preserves_legacy_provider_paths():
    old = {
        "name": "legacy",
        "url": "https://legacy.invalid",
        "apiPath": "/api/v1",
        "chatPath": "/chat",
        "rerankPath": "/sort",
        "key": "private",
    }
    for shared in (False, True):
        saved = {"PROVIDERS": {"p": dict(old)}, "BINDINGS": {"INTENT": "p"}}
        if shared:
            saved["BINDINGS"]["RERANK"] = "p"
        items, bindings = providers.catalog(saved)
        assert bindings == ({"RERANK": "p"} if shared else {})
        assert items["p"]["url"] == "https://legacy.invalid" + ("/sort" if shared else "/api/v1")
        assert items["p"]["key"] == "private"
        assert items["p"]["protocol"] == "openai-completions"
        assert "private" not in str(providers.listing(saved))


async def test_detect(monkeypatch):
    seen = []

    async def send(self, request, **kwargs):
        seen.append((str(request.url), dict(request.headers)))
        if str(request.url) == "https://api.anthropic.com/v1/models":
            if "authorization" in request.headers:
                return httpx.Response(401, request=request)
            assert request.headers["x-api-key"] == "ant-key"
            assert request.headers["anthropic-version"] == endpoints.ANTHROPIC_VERSION
            return httpx.Response(200, request=request, json={"data": [{"id": "claude-sonnet"}]})
        if str(request.url) == "https://missing.test/v1/models":
            return httpx.Response(404, request=request)
        assert request.headers["authorization"].startswith("Bearer ")
        return httpx.Response(
            200, request=request, json={"data": [{"id": "m"}, {"id": "m"}, {"id": "n"}]}
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    item = await providers.validate(DEEP, None, False)
    draft = {**item, "key": ""}
    validated = await providers.validate(draft, item, False)
    assert await providers.detect(validated, False) == {"models": ["m", "n"]}
    assert seen[-1][0] == "https://api.deepseek.com/models"

    qw = await providers.validate(QIANWEN, None, False)
    assert await providers.detect(qw, False) == {"models": ["m", "n"]}
    assert seen[-1][0] == "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1/models"

    ant = await providers.validate(
        {
            "name": "Anthropic",
            "protocol": "anthropic",
            "url": "https://api.anthropic.com/v1",
            "key": "ant-key",
        },
        None,
        False,
    )
    assert await providers.detect(ant, False) == {"models": ["claude-sonnet"]}

    missing = await providers.validate(
        {
            "name": "Missing",
            "protocol": "openai-completions",
            "url": "https://missing.test",
            "key": "k",
        },
        None,
        False,
    )
    with pytest.raises(AssistantError, match="404"):
        await providers.detect(missing, False)

    legacy = {
        "LLM_BASE_URL": "https://api.deepseek.com/anthropic",
        "LLM_MODEL": "m",
        "LLM_API_KEY": "test-only",
    }
    result = providers.listing(legacy)
    assert result["providers"][0]["protocol"] == "anthropic"
    assert result["providers"][0]["url"] == "https://api.deepseek.com/anthropic"
    assert "test-only" not in str(result)


async def test_blocked_intent_skips_advice(monkeypatch):
    from assistant.insights.intent import classify

    trace = {}
    monkeypatch.setenv("SITE_DASHSCOPE_BASE_URL", "https://127.0.0.1")
    monkeypatch.setenv("SITE_DASHSCOPE_API_KEY", "synthetic")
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


async def test_openai_completions_pin_multimodal_tools_and_inspector(tmp_path, monkeypatch):
    config = settings.UserSettings(
        {
            "LLM_BASE_URL": "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode",
            "LLM_API_KEY": "qw-secret",
            "LLM_MODEL": "qwen-max",
            "LLM_PROTOCOL": "openai-completions",
        }
    )

    async def dns(host, *args, **kwargs):
        assert host == "cn-beijing.maas.qianwenaiapi.com"
        return [(0, 0, 0, "", ("1.1.1.1", 443))]

    seen_payloads = []

    async def send(self, request):
        assert str(request.url) == "https://1.1.1.1/compatible-mode/v1/chat/completions"
        assert (
            request.headers["host"]
            == request.extensions["sni_hostname"]
            == "cn-beijing.maas.qianwenaiapi.com"
        )
        assert request.headers["authorization"] == "Bearer qw-secret"
        payload = json.loads(await request.aread())
        seen_payloads.append(payload)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "confirm",
                                        "arguments": '{"value":"ok"}',
                                    },
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {
                    "prompt_tokens": 80,
                    "completion_tokens": 12,
                    "prompt_tokens_details": {"cached_tokens": 32},
                },
            },
        )

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", dns)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    inspector.configure(tmp_path, True)
    blocks = [{"type": "text", "text": "看图"}, profile.image_block(b"fake-png-bytes", "image/png")]
    with inspector.capture(tmp_path, "main", "src-oac", False):
        async with chat_http(config) as client:
            usage = Usage(chat_model(settings=config, http=client))
            reply = await usage.ask(
                "decision",
                [
                    SystemMessage("你是助理"),
                    HumanMessage(blocks),
                    AIMessage(
                        "",
                        tool_calls=[{"id": "call_prev", "name": "note_search", "args": {"q": "a"}}],
                    ),
                    ToolMessage("结果", tool_call_id="call_prev"),
                ],
                [
                    {
                        "name": "confirm",
                        "description": "确认",
                        "input_schema": {
                            "type": "object",
                            "properties": {"value": {"type": "string"}},
                            "required": ["value"],
                        },
                    }
                ],
                "confirm",
            )
    assert reply.tool_calls == [
        {"id": "call_1", "name": "confirm", "args": {"value": "ok"}, "type": "tool_call"}
    ]
    assert usage.calls[0]["input"] == 80 and usage.calls[0]["cache_read"] == 32
    req = seen_payloads[0]
    assert req["tool_choice"] == {"type": "function", "function": {"name": "confirm"}}
    assert req["messages"][1]["content"][1]["type"] == "image_url"
    assert req["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert (
        req["messages"][3]["role"] == "tool" and req["messages"][3]["tool_call_id"] == "call_prev"
    )
    trace = inspector.detail(tmp_path, inspector.groups(tmp_path)[0]["id"], False)
    assert "ZmFrZS1wbmctYnl0ZXM" not in json.dumps(trace)
    assert trace[0]["requests"][0]["messages"][1]["content"][1] == {
        "type": "image_url",
        "omitted": True,
    }


@pytest.mark.parametrize("mode", ["ok", "interrupted", "partial", "max_tokens"])
async def test_openai_completions_stream_phases(monkeypatch, mode):
    config = settings.UserSettings(
        {
            "LLM_BASE_URL": "https://provider.test/compatible-mode",
            "LLM_API_KEY": "test",
            "LLM_MODEL": "qwen-max",
            "LLM_PROTOCOL": "openai-completions",
        }
    )

    async def dns(*args, **kwargs):
        return [(0, 0, 0, "", ("1.1.1.1", 443))]

    async def send(self, request):
        payload = json.loads(await request.aread())
        assert payload["stream"] and payload["stream_options"] == {"include_usage": True}
        chunks = [
            {"choices": [{"delta": {"reasoning_content": "思考中"}, "finish_reason": None}]},
            {"choices": [{"delta": {"content": "好的"}, "finish_reason": None}]},
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_x",
                                    "type": "function",
                                    "function": {"name": "note_search", "arguments": '{"query":'},
                                }
                            ]
                        },
                        "finish_reason": None,
                    }
                ]
            },
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "function": {
                                        "arguments": '"test' if mode == "partial" else '"test"}'
                                    },
                                }
                            ]
                        },
                        "finish_reason": None,
                    }
                ]
            },
        ]
        if mode != "interrupted":
            chunks.append(
                {
                    "choices": [
                        {
                            "delta": {},
                            "finish_reason": "length" if mode == "max_tokens" else "tool_calls",
                        }
                    ]
                }
            )
            chunks.append({"choices": [], "usage": {"prompt_tokens": 21, "completion_tokens": 8}})
        body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks)
        if mode != "interrupted":
            body += "data: [DONE]\n\n"
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=body.encode()
        )

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", dns)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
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
            with pytest.raises(AssistantError, match="中断|未执行|上限"):
                await call
            return
        reply = await call
        assert reply.text == "好的"
        assert reply.tool_calls == [
            {"id": "call_x", "name": "note_search", "args": {"query": "test"}, "type": "tool_call"}
        ]
        assert list(dict.fromkeys(phases)) == ["waiting", "thinking", "reply", "tool_input"]
        assert usage.calls[0]["input"] == 21 and usage.calls[0]["output"] == 8


async def test_openai_responses_pin_multimodal_tools_and_inspector(tmp_path, monkeypatch):
    config = settings.UserSettings(
        {
            "LLM_BASE_URL": "https://api.deepseek.com",
            "LLM_API_KEY": "ds-secret",
            "LLM_MODEL": "deepseek-flash",
            "LLM_PROTOCOL": "openai-responses",
        }
    )

    async def dns(host, *args, **kwargs):
        assert host == "api.deepseek.com"
        return [(0, 0, 0, "", ("1.1.1.1", 443))]

    seen = []

    async def send(self, request):
        assert str(request.url) == "https://1.1.1.1/responses"
        assert request.headers["host"] == request.extensions["sni_hostname"] == "api.deepseek.com"
        payload = json.loads(await request.aread())
        seen.append(payload)
        return httpx.Response(
            200,
            json={
                "id": "resp_1",
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "收到"}],
                    },
                    {
                        "type": "function_call",
                        "id": "fc_1",
                        "call_id": "call_r1",
                        "name": "confirm",
                        "arguments": '{"value":"ok"}',
                    },
                ],
                "usage": {
                    "input_tokens": 55,
                    "output_tokens": 9,
                    "input_tokens_details": {"cached_tokens": 11},
                },
            },
        )

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", dns)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    inspector.configure(tmp_path, True)
    blocks = [{"type": "text", "text": "识图"}, profile.image_block(b"fake-png-resp", "image/png")]
    with inspector.capture(tmp_path, "main", "src-oar", False):
        async with chat_http(config) as client:
            usage = Usage(chat_model(settings=config, http=client))
            reply = await usage.ask(
                "decision",
                [
                    SystemMessage("系统规则"),
                    HumanMessage(blocks),
                    AIMessage(
                        "先查询",
                        tool_calls=[{"id": "call_prev", "name": "note_search", "args": {"q": "x"}}],
                    ),
                    ToolMessage("命中一条", tool_call_id="call_prev"),
                ],
                [
                    {
                        "name": "confirm",
                        "description": "确认",
                        "input_schema": {"type": "object", "properties": {}},
                    }
                ],
                "confirm",
            )
    assert reply.text == "收到"
    assert reply.tool_calls == [
        {"id": "call_r1", "name": "confirm", "args": {"value": "ok"}, "type": "tool_call"}
    ]
    assert usage.calls[0]["input"] == 55 and usage.calls[0]["cache_read"] == 11
    req = seen[0]
    assert req["instructions"] == "系统规则"
    assert req["store"] is False
    assert req["tool_choice"] == {"type": "function", "name": "confirm"}
    assert req["input"][0]["content"][1]["type"] == "input_image"
    assert req["input"][2] == {
        "type": "function_call",
        "call_id": "call_prev",
        "name": "note_search",
        "arguments": '{"q": "x"}',
    }
    assert req["input"][3] == {
        "type": "function_call_output",
        "call_id": "call_prev",
        "output": "命中一条",
    }
    trace = inspector.detail(tmp_path, inspector.groups(tmp_path)[0]["id"], False)
    assert "ZmFrZS1wbmctcmVzcA" not in json.dumps(trace)
    assert trace[0]["requests"][0]["instructions"] == "系统规则"
    assert trace[0]["requests"][0]["input"][0]["content"][1] == {
        "type": "input_image",
        "omitted": True,
    }


@pytest.mark.parametrize("mode", ["ok", "interrupted", "max_tokens", "failed"])
async def test_openai_responses_stream_phases(monkeypatch, mode):
    config = settings.UserSettings(
        {
            "LLM_BASE_URL": "https://api.openai.com",
            "LLM_API_KEY": "test",
            "LLM_MODEL": "gpt-5",
            "LLM_PROTOCOL": "openai-responses",
        }
    )

    async def dns(*args, **kwargs):
        return [(0, 0, 0, "", ("1.1.1.1", 443))]

    async def send(self, request):
        assert str(request.url) == "https://1.1.1.1/v1/responses"
        events = [
            {"type": "response.reasoning_summary_text.delta", "delta": "思路"},
            {"type": "response.output_text.delta", "delta": "完成"},
            {
                "type": "response.output_item.added",
                "item": {"type": "function_call", "call_id": "call_s", "name": "note_search"},
            },
            {"type": "response.function_call_arguments.delta", "delta": '{"query":"ok"}'},
        ]
        if mode == "ok":
            events.append(
                {
                    "type": "response.completed",
                    "response": {
                        "status": "completed",
                        "output": [
                            {
                                "type": "message",
                                "content": [{"type": "output_text", "text": "完成"}],
                            },
                            {
                                "type": "function_call",
                                "call_id": "call_s",
                                "name": "note_search",
                                "arguments": '{"query":"ok"}',
                            },
                        ],
                        "usage": {"input_tokens": 30, "output_tokens": 7},
                    },
                }
            )
        elif mode == "max_tokens":
            events.append(
                {
                    "type": "response.incomplete",
                    "response": {
                        "status": "incomplete",
                        "incomplete_details": {"reason": "max_output_tokens"},
                        "output": [
                            {
                                "type": "message",
                                "content": [{"type": "output_text", "text": "截断"}],
                            }
                        ],
                        "usage": {"input_tokens": 30, "output_tokens": 1024},
                    },
                }
            )
        elif mode == "failed":
            events.append({"type": "response.failed", "response": {"status": "failed"}})
        body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=body.encode()
        )

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", dns)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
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
            with pytest.raises(AssistantError, match="中断|上限|失败"):
                await call
            return
        reply = await call
        assert reply.text == "完成"
        assert reply.tool_calls == [
            {"id": "call_s", "name": "note_search", "args": {"query": "ok"}, "type": "tool_call"}
        ]
        assert list(dict.fromkeys(phases)) == ["waiting", "thinking", "reply", "tool_input"]
        assert usage.calls[0]["input"] == 30 and usage.calls[0]["output"] == 7


async def test_vision_gate(monkeypatch):
    blocks, expected = profile.challenge()
    assert [b["type"] for b in blocks] == ["image", "image", "text"]
    assert expected.split(",")[0] not in blocks[-1]["text"].lower()
    monkeypatch.setattr(profile, "challenge", lambda: (blocks, expected))
    config = {"LLM_MODEL": "test", "LLM_API_KEY": "test", "LLM_BASE_URL": "https://example.org"}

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


async def test_vision_gate_openai_400(monkeypatch):
    config = {
        "LLM_MODEL": "text-only",
        "LLM_API_KEY": "test",
        "LLM_BASE_URL": "https://example.org/compatible-mode",
        "LLM_PROTOCOL": "openai-completions",
    }

    async def send(self, req, **kwargs):
        return httpx.Response(400, request=req, json={"error": {"message": "image not supported"}})

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    with pytest.raises(AssistantError, match="拒绝了图片测试"):
        await profile.test_connection(config)
