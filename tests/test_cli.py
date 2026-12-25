import sys
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import httpx
import httpx2
import pytest
from anthropic import APIStatusError, AsyncAnthropic
from langchain_core.messages import AIMessage

from assistant import AssistantError
from assistant.cli import check
from assistant.cli import main as cli
from assistant.models.chat import Usage, chat_model
from assistant.models.settings import UserSettings
from assistant.network.outbound import chat_http


def provider_error():
    request = httpx.Request("POST", "https://private.example/messages")
    return APIStatusError(
        "do-not-print",
        response=httpx.Response(401, request=request),
        body={"detail": "also-private"},
    )


@pytest.mark.parametrize(
    "mode", ["ok", "auth", "wrong_tool", "no_usage", "zero", "malformed", "html", "missing_content"]
)
async def test_preflight_uses_no_profile_and_checks_services_independently(
    mode, embeddings, tmp_path, monkeypatch, capsys
):
    class Chat:
        def bind_tools(self, tools, tool_choice):
            assert tools[0]["name"] == tool_choice == "confirm"
            return self

        async def ainvoke(self, messages):
            if mode == "auth":
                raise provider_error()
            if mode == "malformed":
                raise ValueError("private provider response")
            if mode == "html":
                raise AttributeError("private HTML response")
            if mode == "missing_content":
                raise TypeError("private content missing")
            reply = AIMessage(
                "",
                tool_calls=[{"id": "test", "name": "confirm", "args": {"value": "ok"}}],
                usage_metadata={"input_tokens": 12, "output_tokens": 4, "total_tokens": 16},
            )
            if mode == "wrong_tool":
                reply.tool_calls[0]["args"] = {"value": "wrong"}
            if mode == "no_usage":
                reply.usage_metadata = None
            if mode == "zero":
                reply.usage_metadata = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
            return reply

    @asynccontextmanager
    async def client():
        yield embeddings

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["assistant", "--check"])
    monkeypatch.setattr(check, "chat_model", lambda **kwargs: Chat())
    monkeypatch.setattr(check, "embedding_client", client)
    assert await cli.main() == int(mode != "ok")
    out, err = capsys.readouterr()
    assert "嵌入检查通过" in out and not (tmp_path / ".local").exists()
    assert ("聊天检查通过" in out) == (mode == "ok")
    assert "private" not in err and "do-not-print" not in err
    if mode == "auth":
        assert "HTTP 401" in err
    if mode in ("html", "missing_content"):
        assert "聊天响应格式无效" in err


async def test_missing_chat_and_partial_embedding_configuration(monkeypatch, capsys):
    for name in ("LLM_MODEL", "LLM_API_KEY", "EMBEDDING_BASE_URL", "EMBEDDING_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("EMBEDDING_API_KEY", "never-echo")
    assert await cli.check_services() == 1
    err = capsys.readouterr().err
    assert "LLM_API_KEY" in err and "EMBEDDING_MODEL" in err and "never-echo" not in err


def test_deepseek_is_explicit_and_cannot_mix_keys_or_base_urls(monkeypatch):
    monkeypatch.setattr("assistant.models.chat.ChatAnthropic", lambda **kwargs: kwargs)
    monkeypatch.setenv("LLM_BASE_URL", "https://configured.example")
    monkeypatch.setenv("LLM_API_KEY", "configured")
    monkeypatch.setenv("LLM_MODEL", "original")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(ValueError, match="DEEPSEEK_API_KEY"):
        chat_model(deepseek=True)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "separate")
    alternate = chat_model(deepseek=True)
    assert alternate["base_url"] == "https://api.deepseek.com/anthropic"
    assert alternate["api_key"] == "separate" and alternate["model"] == "deepseek-flash"
    original = chat_model()
    assert original["base_url"] == "https://configured.example"
    assert original["api_key"] == "configured" and original["model"] == "original"
    for name in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"):
        monkeypatch.delenv(name)
    assert chat_model(deepseek=True) == alternate
    with pytest.raises(ValueError, match="LLM_API_KEY"):
        chat_model()


async def test_deepseek_flag_routes_the_probe(monkeypatch):
    seen = []

    async def check(*, deepseek):
        seen.append(deepseek)
        return 0

    monkeypatch.setattr(sys, "argv", ["assistant", "--check", "--deepseek"])
    monkeypatch.setattr(cli, "check_services", check)
    assert await cli.main() == 0
    assert seen == [True]


def test_rejects_malformed_key_before_opening_http_client(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "never-echo\n")
    monkeypatch.setenv("LLM_MODEL", "test")
    monkeypatch.setenv("LLM_BASE_URL", "https://private.example")
    with pytest.raises(ValueError, match="LLM_API_KEY") as exc:
        chat_model()
    assert "never-echo" not in str(exc.value)


def test_missing_or_credentialed_chat_url_is_rejected_before_sending(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "synthetic")
    monkeypatch.setenv("LLM_MODEL", "test")
    for value in ("bad-url", "https://private:never-echo@example.com"):
        monkeypatch.setenv("LLM_BASE_URL", value)
        with pytest.raises(ValueError, match="LLM_BASE_URL") as exc:
            chat_model()
        assert "never-echo" not in str(exc.value)


async def test_cli_keeps_running_and_only_prints_confirmed_write_ids(monkeypatch, capsys):
    class App:
        def __init__(self):
            self.trace = {
                "tools": [
                    {"ok": True, "name": "calendar_create", "id": 7, "args": {"title": "private"}},
                    {"ok": False, "name": "todo_create"},
                ]
            }

        async def turn(self, text, thread, day):
            if text == "安排日程":
                raise provider_error()
            return "后续请求已处理"

    prompts = iter(["安排日程", "查日程", "/exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(prompts))
    await cli.interact(App())
    out = capsys.readouterr().out
    assert "calendar_create #7" in out and "HTTP 401" in out and "后续请求已处理" in out
    assert all(s not in out for s in ["private", "do-not-print", "todo_create"])


@pytest.fixture
def account_config():
    return UserSettings(
        {
            "LLM_BASE_URL": "https://gateway.invalid",
            "LLM_API_KEY": "synthetic-only",
            "LLM_MODEL": "test-model",
        }
    )


async def test_chat_factory_builds_anthropic_with_httpx2(account_config):
    async with chat_http(account_config) as client:
        model = chat_model(settings=account_config, http=client)
        # LangChain defers SDK construction until the first access.
        sdk = model._async_client
        assert isinstance(sdk, AsyncAnthropic)
        assert isinstance(client, httpx2.AsyncClient)
        assert sdk._client is client


async def test_invalid_http_client_is_not_a_response_error():
    model = AsyncMock()
    model.ainvoke.side_effect = TypeError(
        "Invalid `http_client` argument; expected httpx2.AsyncClient, got httpx.AsyncClient"
    )
    with pytest.raises(AssistantError) as caught:
        await Usage(model).ask("decision", [])
    assert "聊天响应格式无效" not in str(caught.value)
    assert "客户端" in str(caught.value)


@pytest.mark.parametrize(
    "body",
    [b"<html>gateway</html>", b'{"type":"message","content":null}'],
    ids=["html", "null-content"],
)
async def test_malformed_messages_response_is_format_error(account_config, body):
    def respond(request):
        media = "text/html" if body.startswith(b"<") else "application/json"
        return httpx2.Response(200, headers={"content-type": media}, content=body)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as client:
        model = chat_model(settings=account_config, http=client)
        with pytest.raises(AssistantError, match="聊天响应格式无效"):
            await Usage(model).ask("decision", ["你好"])
