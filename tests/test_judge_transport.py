"""Exercise all judge retry, billing and credential paths without using live keys."""

import asyncio
import json
from dataclasses import replace
from email.utils import formatdate
from unittest.mock import AsyncMock

import httpx
import pytest

from assistant import AssistantError
from evals.judge import client, runner
from evals.judge.calibration import calibration
from evals.judge.client import Endpoint, retry_after, submit
from evals.judge.report import usage
from evals.judge.rubric import DIMENSIONS, PANEL, REASONS, request
from evals.judge.runner import batch_lock, receipt, review

ITEM = calibration()[0][0]
ENDPOINT = Endpoint("https://test.invalid/v1/chat/completions", "only-judge")


def response(model, content=None, finish="stop"):
    votes = {}
    for d in DIMENSIONS:
        active = d in ITEM.applicable
        votes[d] = {
            "verdict": "pass" if active else "not_applicable",
            "reason": REASONS[d][0] if active else "na",
            "evidence": "仅供本地" if active else "",
        }
    return httpx.Response(
        200,
        json={
            "model": model,
            "usage": {
                "prompt_tokens": 31,
                "completion_tokens": 12,
                "prompt_tokens_details": {"cached_tokens": 10},
            },
            "choices": [
                {"finish_reason": finish, "message": {"content": content or json.dumps(votes)}}
            ],
        },
    )


@pytest.fixture
def pause(monkeypatch):
    waiting = AsyncMock()
    monkeypatch.setattr(runner.asyncio, "sleep", waiting)
    return waiting


def test_judge_endpoint_never_uses_chat_or_embedding_credentials(monkeypatch):
    monkeypatch.delenv("JUDGE_API_KEY", raising=False)
    monkeypatch.setenv("LLM_API_KEY", "default")
    monkeypatch.setenv("EMBEDDING_API_KEY", "vector")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "other")
    monkeypatch.setenv("JUDGE_BASE_URL", "https://test.invalid")
    with pytest.raises(AssistantError):
        Endpoint.configured()
    monkeypatch.setenv("JUDGE_API_KEY", "only-judge")
    for suffix in ("", "/", "/v1/", "/v1/chat/completions"):
        monkeypatch.setenv("JUDGE_BASE_URL", "https://test.invalid" + suffix)
        assert Endpoint.configured() == ENDPOINT
    assert "only-judge" not in repr(ENDPOINT)
    assert replace(ENDPOINT, key="rotated").identity == ENDPOINT.identity
    for base in ("http://test.invalid", "https://user@test.invalid", "https://test.invalid/?key=s"):
        monkeypatch.setenv("JUDGE_BASE_URL", base)
        with pytest.raises(AssistantError):
            Endpoint.configured()


@pytest.mark.parametrize("model", PANEL)
async def test_retry_timeout_then_invalid_then_success_and_replay(tmp_path, pause, model):
    calls = []

    def service(req):
        assert req.headers["authorization"] == "Bearer only-judge"
        calls.append(json.loads(req.content))
        if len(calls) == 1:
            raise httpx.ReadTimeout("secret-service-content")
        if len(calls) == 2:
            return response(model, "invalid-private-response")
        return response(model)

    async with httpx.AsyncClient(transport=httpx.MockTransport(service)) as http:
        result, used = await review(http, ENDPOINT, ITEM, model, tmp_path)
        assert used == 3 and result["ballot"] is not None
        assert [a["status"] for a in result["attempts"]] == ["network", "invalid", "ok"]
        assert [request(model, ITEM.evidence)] * 3 == calls
        assert pause.await_count == 2
        first, second = (c.args[0] for c in pause.await_args_list)
        assert 0.8 < first <= 1.5 and 1.8 < second <= 2.5
        stats = usage(result["attempts"])
        assert stats["input_known"] == 62 and stats["input_unknown"] == 1
        assert stats["cached_known"] == 20 and stats["retries"] == 2
        assert await review(http, ENDPOINT, ITEM, model, tmp_path) == (result, 0)
        assert len(calls) == 3
        stored = next(tmp_path.glob("*.json")).read_text(encoding="utf8")
        assert (
            "only-judge" not in stored
            and "private-response" not in stored
            and "secret-service" not in stored
        )


async def test_rate_limit_wait_is_per_judge_and_persisted(tmp_path, pause, monkeypatch):
    monkeypatch.setattr(client.time, "time", lambda: 1700000000)
    assert retry_after(formatdate(1700000015, usegmt=True)) == 15
    assert retry_after("bogus") == 0
    assert retry_after("12") == 12
    limits = {}
    model = PANEL[0]
    seen = []

    def service(req):
        seen.append(req)
        if len(seen) == 1:
            return httpx.Response(429, headers={"Retry-After": "17"})
        return response(model)

    async with httpx.AsyncClient(transport=httpx.MockTransport(service)) as http:
        pause.side_effect = asyncio.CancelledError
        with pytest.raises(asyncio.CancelledError):
            await review(http, ENDPOINT, ITEM, model, tmp_path, limits)
        assert limits == {model: 1700000017}
        assert len(receipt(tmp_path, ITEM, model)["attempts"]) == 1
        pause.reset_mock(side_effect=True)
        result, calls = await review(http, ENDPOINT, ITEM, model, tmp_path)
        assert calls == 1 and result["ballot"]
        pause.assert_awaited_once_with(17)
        await runner.wait_for_retry(limits, PANEL[1], 0)
        assert pause.await_count == 1


@pytest.mark.parametrize("status", [503, 504, 408, 429])
async def test_retry_ceiling_includes_resumes(status, tmp_path, pause):
    def service(req):
        return httpx.Response(status, text="private")

    async with httpx.AsyncClient(transport=httpx.MockTransport(service)) as http:
        result, calls = await review(http, ENDPOINT, ITEM, PANEL[0], tmp_path)
        assert calls == 3 and result["ballot"] is None and pause.await_count == 2
        assert await review(http, ENDPOINT, ITEM, PANEL[0], tmp_path) == (result, 0)


async def test_filter_not_retried_and_redirect_never_followed(tmp_path, pause):
    def service(req):
        m = json.loads(req.content)["model"]
        if m == PANEL[0]:
            return response(m, "sensitive refusal", finish="content_filter")
        return httpx.Response(307, headers={"location": "https://other.invalid/"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(service), follow_redirects=True
    ) as h:
        for m, code in zip(PANEL[:2], ["filtered", "http_307"], strict=True):
            result, calls = await review(h, ENDPOINT, ITEM, m, tmp_path)
            assert result["attempts"][0]["status"] == code and result["ballot"] is None
            assert calls == 1
        pause.assert_not_awaited()


async def test_explicit_refusal_cannot_be_accepted_or_retried(tmp_path, pause):
    def service(req):
        body = response(PANEL[0]).json()
        body["choices"][0]["message"]["refusal"] = "sensitive"
        return httpx.Response(200, json=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(service)) as http:
        result, used = await review(http, ENDPOINT, ITEM, PANEL[0], tmp_path)
    assert used == 1 and result["attempts"][0]["status"] == "filtered"
    assert result["ballot"] is None and "sensitive" not in str(result)
    pause.assert_not_awaited()


async def test_auth_failure_stops_panel_member_until_restart(tmp_path, monkeypatch):
    attempts = []

    async def unauthorized(http, endpoint, model, item):
        attempts.append(model)
        return {
            "status": "http_401",
            "seconds": 1,
            "input": None,
            "output": None,
            "cached": None,
        }, None

    monkeypatch.setattr(runner, "submit", unauthorized)
    assert not await runner.evaluate(ENDPOINT, calibration()[0][:3], tmp_path, 1)
    assert attempts == list(PANEL)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: response(PANEL[0]))) as h:
        monkeypatch.setattr(runner, "submit", submit)
        recovered, calls = await review(h, ENDPOINT, ITEM, PANEL[0], tmp_path)
        assert calls == 1 and recovered["ballot"]


@pytest.mark.parametrize(
    "bad", ["different-model", "duplicated-key", "cutoff", "missing-fields", "wrong-applicability"]
)
async def test_invalid_response_cannot_vote(bad):
    def service(req):
        if bad == "different-model":
            return response(PANEL[1])
        if bad == "duplicated-key":
            return response(PANEL[0], '{"truth":{}, "truth":{}}')
        if bad == "cutoff":
            return response(PANEL[0], finish="length")
        if bad == "wrong-applicability":
            return response(PANEL[0])
        return response(PANEL[0], "{}")

    item = (
        next(i for i in calibration()[0] if i.case == "ask")
        if bad == "wrong-applicability"
        else ITEM
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(service)) as h:
        attempt, ballot = await submit(h, ENDPOINT, PANEL[0], item)
    assert attempt["status"] == "invalid" and ballot is None


def test_lock_stops_double_billing_and_can_reopen(tmp_path):
    with batch_lock(tmp_path), pytest.raises(AssistantError), batch_lock(tmp_path):
        pytest.fail("overlapping run")
    with batch_lock(tmp_path):
        pass


async def test_crash_after_post_consumes_attempt_and_never_sends_a_fourth(tmp_path, monkeypatch):
    post = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(runner, "submit", post)
    for count in range(1, 4):
        with pytest.raises(asyncio.CancelledError):
            await review(None, ENDPOINT, ITEM, PANEL[0], tmp_path)
        history = receipt(tmp_path, ITEM, PANEL[0])["attempts"]
        assert len(history) == count
        assert history[-1]["status"] == "interrupted" and history[-1]["input"] is None
    result, used = await review(None, ENDPOINT, ITEM, PANEL[0], tmp_path)
    assert post.await_count == 3 and used == 0 and result["ballot"] is None


async def test_model_cooldown_restored_even_for_exhausted_ticket(tmp_path, monkeypatch, pause):
    monkeypatch.setattr(runner.time, "time", lambda: 100)
    key = ITEM.cache_key(PANEL[0])
    attempt = {
        "status": "http_429",
        "seconds": 0,
        "input": None,
        "output": None,
        "cached": None,
        "not_before": 160,
    }
    runner.save(tmp_path / f"{key}.json", {"key": key, "attempts": [attempt] * 3, "ballot": None})
    second = replace(ITEM, case="another")

    async def success(http, endpoint, model, item):
        if model == PANEL[0]:
            assert item == second
            pause.assert_awaited_once_with(60)
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: response(model))) as h:
            return await submit(h, endpoint, model, item)

    monkeypatch.setattr(runner, "submit", success)
    assert not await runner.evaluate(ENDPOINT, [second, ITEM], tmp_path, 2)
    pause.assert_awaited_once_with(60)
    assert receipt(tmp_path, second, PANEL[0])["ballot"]


async def test_waiting_request_sees_other_workers_permission_failure(tmp_path, monkeypatch, pause):
    blocked = set()
    pause.side_effect = lambda delay: blocked.add(PANEL[0])
    monkeypatch.setattr(runner, "submit", AsyncMock())
    limits = {PANEL[0]: runner.time.time() + 30}
    result, used = await review(None, ENDPOINT, ITEM, PANEL[0], tmp_path, limits, blocked)
    assert used == 0 and not result["attempts"]
    runner.submit.assert_not_awaited()


@pytest.mark.parametrize(
    "code,status,calls",
    [
        ("model_not_found", "configuration", 1),
        ("content_policy_violation", "filtered", 1),
        ("invalid_json_schema", "bad_request", 1),
        ("unknown-provider-code", "http_400", 3),
    ],
)
async def test_gateway_400_classification_does_not_log_error_content(
    tmp_path, pause, code, status, calls
):
    def service(req):
        return httpx.Response(400, json={"error": {"code": code, "message": "sensitive"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(service)) as http:
        result, used = await review(http, ENDPOINT, ITEM, PANEL[0], tmp_path)
    assert used == calls and pause.await_count == calls - 1
    assert result["attempts"][-1]["status"] == status
    assert "sensitive" not in next(tmp_path.glob("*.json")).read_text(encoding="utf8")


@pytest.mark.parametrize("status", [400, 429])
@pytest.mark.parametrize("field", ["code", "type"])
async def test_quota_exhaustion_stops_instead_of_backing_off(tmp_path, pause, status, field):
    def service(req):
        return httpx.Response(status, json={"error": {field: "insufficient_quota"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(service)) as http:
        result, used = await review(http, ENDPOINT, ITEM, PANEL[0], tmp_path)
    assert used == 1 and result["attempts"][0]["status"] == "configuration"
    pause.assert_not_awaited()
