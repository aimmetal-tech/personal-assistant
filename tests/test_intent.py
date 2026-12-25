import json
from collections import Counter
from pathlib import Path

import httpx
import pytest

from assistant.insights import intent
from assistant.models import settings
from evals.intent import PRICES, cases, classify, recheck, summarize


@pytest.mark.parametrize(
    ("answer", "prior", "expected", "error"),
    [
        (" A\n", False, "chat", None),
        ("B", True, "task", None),
        ("C", True, "explain", None),
        ("C", False, None, "invalid_label"),
        ("应该是A", True, None, "invalid_label"),
        ("empty", False, None, "invalid_response"),
        ("unauthorized", False, None, "http_401"),
        ("timeout", False, None, "ReadTimeout"),
    ],
)
async def test_web_intent_protocol(monkeypatch, answer, prior, expected, error):
    monkeypatch.setenv("SITE_DASHSCOPE_BASE_URL", "https://example.org/v1")
    monkeypatch.setenv("SITE_DASHSCOPE_API_KEY", "test-secret")

    async def send(client, request, **kwargs):
        assert request.url == "https://example.org/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer test-secret"
        data = json.loads(request.content)
        assert data["model"] == "tongyi-intent-detect-v3"
        assert ('"C":' in data["messages"][0]["content"]) == prior
        assert data["messages"][-1] == {"role": "user", "content": "用户输入"}
        if answer == "timeout":
            raise httpx.ReadTimeout("test-secret")
        if answer == "unauthorized":
            return httpx.Response(401, request=request, text="test-secret")
        if answer == "empty":
            return httpx.Response(200, request=request, json={})
        return httpx.Response(
            200,
            request=request,
            json={
                "choices": [{"message": {"content": answer}}],
                "usage": {"prompt_tokens": 88, "completion_tokens": 1},
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    trace, calls = {}, []
    assert await intent.classify("用户输入", prior, trace, calls) == expected
    assert trace.get("intent_error") == error
    assert "test-secret" not in str((trace, calls))
    if expected or error == "invalid_label":
        assert len(calls) == 1 and calls[0]["stage"] == "intent"
        assert (calls[0]["input"], calls[0]["output"]) == (88, 1)


async def test_intent_does_not_mix_key_with_another_endpoint(monkeypatch):
    settings.ENV.write_text("DASHSCOPE_API_KEY=file-key\n", encoding="utf-8")
    monkeypatch.setenv("SITE_DASHSCOPE_BASE_URL", "https://example.org/v1")
    trace = {}
    assert await intent.classify("你好", False, trace, []) is None
    assert trace["intent_error"] == "unconfigured"


def test_same_messages_without_answers():
    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "A or B"}}],
                "usage": {"prompt_tokens": 90, "completion_tokens": 3},
            },
        )

    with httpx.Client(
        transport=httpx.MockTransport(respond), base_url="https://example.org/v1"
    ) as client:
        for model in PRICES:
            row = classify(
                client,
                model,
                {
                    "id": "private-id",
                    "prior": "建议先散步。",
                    "query": "为什么？",
                    "expected": "hidden-label",
                },
            )
            assert row["prediction"] == "invalid"
    assert sent[0]["messages"] == sent[1]["messages"]
    assert [m["role"] for m in sent[0]["messages"]] == ["system", "user", "assistant", "user"]
    assert "hidden-label" not in str(sent) and "private-id" not in str(sent)
    assert sent[1]["enable_thinking"] is False


def test_frozen_pairs(tmp_path):
    path = Path("docs/results/intent.json")
    report = json.loads(path.read_text(encoding="utf-8"))
    assert recheck(path) == report["summary"]
    changed = tmp_path / "changed.json"
    changed.write_text(json.dumps({**report, "cases_sha256": "changed"}), encoding="utf-8")
    with pytest.raises(ValueError, match="摘要不一致"):
        recheck(changed)
    items = cases()
    assert len(items) == len({c["query"] for c in items}) == len({c["id"] for c in items}) == 100
    assert Counter(c["expected"] for c in items) == {"A": 46, "B": 36, "C": 18}
    rows = report["rows"]
    assert len(rows) == 200 and all(r["ms"] > 0 for r in rows)
    assert Counter(r["model"] for r in rows[::2]) == dict.fromkeys(PRICES, 50)
    for first, second in zip(rows[::2], rows[1::2], strict=True):
        assert first["id"] == second["id"] and first["model"] != second["model"]
    with pytest.raises(ValueError, match="唯一"):
        summarize(rows[:-1] + [rows[0]])
