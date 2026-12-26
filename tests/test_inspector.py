import asyncio
import json

import httpx2
from cryptography.fernet import Fernet
from langchain_core.messages import HumanMessage

from assistant.inspection import traces as inspector
from assistant.models.chat import Usage, chat_http, chat_model
from assistant.models.settings import UserSettings


async def test_dispatch_and_cleanup(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_ENCRYPTION_KEY", Fernet.generate_key().decode())
    config = UserSettings(
        {
            "LLM_BASE_URL": "https://provider.test",
            "LLM_API_KEY": "private-credential",
            "LLM_MODEL": "test",
        }
    )

    async def dns(*args, **kwargs):
        return [(0, 0, 0, "", ("1.1.1.1", 443))]

    async def send(self, request):
        return httpx2.Response(
            200,
            json={
                "id": "a",
                "type": "message",
                "role": "assistant",
                "content": [{"type": "text", "text": "ok"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 12, "output_tokens": 1},
            },
        )

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", dns)
    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", send)
    assert not inspector.configure(tmp_path)
    inspector.configure(tmp_path, True)
    with inspector.capture(tmp_path, "main", "a", True):
        async with chat_http(config) as client:
            await Usage(chat_model(settings=config, http=client)).ask(
                "decision", [HumanMessage("private-content API_KEY=sensitive")]
            )
        group = inspector.groups(tmp_path)[0]
        trace = inspector.detail(tmp_path, group["id"], True)
        assert trace[0]["requests"][0]["messages"][0]["role"] == "user"
        assert trace[0]["usage"]["input"] == 12
        assert "sensitive" not in json.dumps(trace) and "private-credential" not in json.dumps(
            trace
        )
        from assistant.inspection.dao import detail

        assert b"private-content" not in detail(tmp_path, group["id"])[0][1]
        inspector.clear(tmp_path)
        inspector.record({"stage": "late"})
        assert not inspector.groups(tmp_path)


def test_retention(tmp_path):
    inspector.configure(tmp_path, True)
    for i in range(103):
        with inspector.capture(tmp_path, "main", str(i), False):
            inspector.record(
                {"stage": "test", "image": {"type": "image", "source": {"data": "private"}}}
            )
    rows = inspector.groups(tmp_path)
    assert len(rows) == 100 and rows[-1]["source"] == "3"
    assert "private" not in str(inspector.detail(tmp_path, rows[0]["id"], False))


def test_json_redaction_and_no_id_reuse(tmp_path):
    data = {
        "access_token": "private",
        "link": "https://example.org/?access_key=private",
        "args": json.dumps({"password": "private"}),
    }
    filtered = json.loads(inspector.redact(json.dumps(data)))
    assert "private" not in str(filtered)
    assert json.loads(filtered["args"])["password"] == "[已隐藏]"
    inspector.configure(tmp_path, True)
    with inspector.capture(tmp_path, "main", "a", False):
        inspector.record({"stage": "a"})
    key = inspector.groups(tmp_path)[0]["id"]
    inspector.clear(tmp_path)
    with inspector.capture(tmp_path, "main", "b", False):
        inspector.record({"stage": "b"})
    assert inspector.detail(tmp_path, key, False) == []
