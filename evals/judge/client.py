"""Isolated OpenAI-compatible transport for the judge panel."""

import json
import time
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime

import httpx

from assistant import AssistantError
from assistant.models.settings import judge_panel, service
from evals.judge.rubric import PANEL, digest, request, validate

MAX_ATTEMPTS = 3
RETRYABLE = {
    "network",
    "interrupted",
    "invalid",
    "http_400",
    "http_408",
    "http_425",
    "http_429",
    "http_500",
    "http_502",
    "http_503",
    "http_504",
    "http_520",
    "http_522",
    "http_524",
}


def failure_status(response):
    if response.status_code in (400, 429):
        # A gateway can return a transient 400 even for a previously accepted payload.
        # Distinguish explicit configuration errors without logging any response text.
        try:
            error = response.json()["error"]
            codes = {str(error.get(k) or "").lower() for k in ("code", "type")}
        except (ValueError, AttributeError, KeyError, TypeError):
            return f"http_{response.status_code}"
        if codes & {
            "model_not_found",
            "invalid_model",
            "model_not_supported",
            "invalid_api_key",
            "insufficient_quota",
            "insufficient_balance",
            "billing_hard_limit_reached",
        }:
            return "configuration"
        if codes & {"content_filter", "content_policy_violation"}:
            return "filtered"
        if codes & {
            "invalid_parameter",
            "invalid_schema",
            "context_length_exceeded",
            "invalid_json_schema",
        }:
            return "bad_request"
    return f"http_{response.status_code}"


def retry_after(value):
    """HTTP Retry-After may specify seconds or an absolute HTTP date."""
    value = value.strip()
    if value.isascii() and value.isdecimal() and len(value) <= 9:
        return int(value)
    try:
        return max(0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError, OverflowError, OSError):
        return 0


@dataclass(frozen=True)
class Endpoint:
    url: str = field(repr=False)
    key: str = field(repr=False)
    panel: tuple[str, ...] = PANEL

    @classmethod
    def configured(cls, config=None):
        if config is None:
            config = service("JUDGE")
        base = config.get("JUDGE_BASE_URL", "").strip().rstrip("/")
        key = config.get("JUDGE_API_KEY", "").strip()
        if not base or not key:
            raise AssistantError("需配置 JUDGE_BASE_URL 和 JUDGE_API_KEY")
        if not key.isascii() or not key.isprintable() or " " in key:
            raise AssistantError("JUDGE_API_KEY 格式无效")
        try:
            url = httpx.URL(base)
        except httpx.InvalidURL:
            raise AssistantError("JUDGE_BASE_URL 地址无效") from None
        if url.scheme != "https" or not url.host or url.userinfo or url.query or url.fragment:
            raise AssistantError("裁判服务需要无登录信息、查询和片段的 HTTPS 地址")
        if not url.path.endswith("/chat/completions"):
            if not url.path.endswith("/v1"):
                base += "/v1"
            base += "/chat/completions"
        return cls(base, key, judge_panel(config.get("JUDGE_MODELS", PANEL)))

    @property
    def identity(self):
        return digest(self.url)[:16]


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("裁判 JSON 字段重复")
        result[key] = value
    return result


def token_count(value):
    return value if type(value) is int and value >= 0 else None


def parse_response(body, model, item):
    if body["model"] != model or len(body["choices"]) != 1:
        raise ValueError("裁判模型标识或响应数量不符")
    choice = body["choices"][0]
    if choice["finish_reason"] != "stop":
        raise ValueError("裁判输出不完整")
    ballot = json.loads(choice["message"]["content"], object_pairs_hook=unique_keys)
    return validate(ballot, item.applicable)


async def submit(http, endpoint, model, item):
    """One attempt. Never persist an exception body, URL or unvalidated response."""
    if model not in endpoint.panel:
        raise AssistantError("未知裁判模型")
    attempt = {"status": "network", "input": None, "output": None, "cached": None}
    ballot = None
    start = time.monotonic()
    try:
        response = await http.post(
            endpoint.url,
            headers={"Authorization": "Bearer " + endpoint.key},
            json=request(model, item.evidence),
            follow_redirects=False,
        )
        if response.status_code != 200:
            attempt["status"] = failure_status(response)
            if "retry-after" in response.headers:
                attempt["retry_after"] = retry_after(response.headers["retry-after"])
        else:
            attempt["status"] = "invalid"
            body = response.json()
            usage = body.get("usage")
            if isinstance(usage, dict):
                attempt["input"] = token_count(usage.get("prompt_tokens"))
                attempt["output"] = token_count(usage.get("completion_tokens"))
                details = usage.get("prompt_tokens_details")
                if isinstance(details, dict):
                    attempt["cached"] = token_count(details.get("cached_tokens"))
            choice = body["choices"][0]
            if choice.get("finish_reason") == "content_filter" or choice.get("message", {}).get(
                "refusal"
            ):
                attempt["status"] = "filtered"
            else:
                ballot = parse_response(body, model, item)
                attempt["status"] = "ok"
    except httpx.RequestError:
        pass
    except (AttributeError, ValueError, TypeError, KeyError, IndexError, RecursionError):
        attempt["status"] = "invalid"
    attempt["seconds"] = round(time.monotonic() - start, 3)
    return attempt, ballot
