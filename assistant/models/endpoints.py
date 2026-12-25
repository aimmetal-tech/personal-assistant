"""Unified Base URL validation and standard OpenAI / Anthropic endpoint resolution."""

from __future__ import annotations

import re

import httpx

from assistant import AssistantError

LLM_PROTOCOLS = ("openai-completions", "openai-responses", "anthropic")
DEFAULT_LLM_PROTOCOL = "anthropic"
ANTHROPIC_VERSION = "2023-06-01"

_DEEPSEEK_HOST = "api.deepseek.com"
_VERSION_SUFFIX = re.compile(r"/v\d+(?:(?:alpha|beta)\d*)?(?:/openai)?$", re.IGNORECASE)
_OPENAI_LEAVES = ("/chat/completions", "/responses", "/embeddings", "/models")
_ANTHROPIC_LEAVES = ("/messages", "/models")


def normalize_base_url(
    raw: str,
    *,
    https_only: bool = False,
    error: str = "请填写有效的 HTTP 或 HTTPS 服务地址",
) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise AssistantError(error)
    text = raw.strip()
    try:
        url = httpx.URL(text)
    except httpx.InvalidURL:
        raise AssistantError(error) from None
    allowed_schemes = ("https",) if https_only else ("http", "https")
    if (
        url.scheme not in allowed_schemes
        or not url.host
        or url.userinfo
        or url.query
        or url.fragment
    ):
        raise AssistantError(
            "请填写不含凭据、查询参数和片段的 HTTPS 服务地址" if https_only else error
        )
    path = url.path
    raw_after_scheme = text.split("://", 1)[1] if "://" in text else text
    raw_path = raw_after_scheme.split("/", 1)[1] if "/" in raw_after_scheme else ""
    if (
        "//" in path
        or "\\" in text
        or any(seg == ".." for seg in path.split("/"))
        or any(seg == ".." for seg in raw_path.split("/"))
    ):
        raise AssistantError("服务地址路径格式无效")
    return str(url).rstrip("/")


def _strip_suffixes(base: str, suffixes: tuple[str, ...]) -> str:
    value = base.rstrip("/")
    lower = value.lower()
    for suffix in suffixes:
        if lower.endswith(suffix):
            return value[: -len(suffix)].rstrip("/")
    return value


def _is_deepseek(url: httpx.URL) -> bool:
    return (url.host or "").lower() == _DEEPSEEK_HOST and url.port is None


def openai_base(base: str) -> str:
    """Return the OpenAI-compatible base URL ready for /chat/completions, /responses, or /models."""
    cleaned = _strip_suffixes(base, _OPENAI_LEAVES)
    parsed = httpx.URL(cleaned)
    path = parsed.path.rstrip("/")
    if _is_deepseek(parsed):
        if path.lower() in ("", "/anthropic"):
            return f"{parsed.scheme}://{_DEEPSEEK_HOST}"
        if _VERSION_SUFFIX.search(path):
            return cleaned
        return cleaned
    if _VERSION_SUFFIX.search(path):
        return cleaned
    return cleaned + "/v1"


def anthropic_base(base: str) -> str:
    """Return the Anthropic SDK base URL (without trailing /v1, since the SDK appends /v1/messages)."""
    cleaned = _strip_suffixes(base, _ANTHROPIC_LEAVES)
    parsed = httpx.URL(cleaned)
    path = parsed.path.rstrip("/")
    if path.lower().endswith("/v1"):
        cleaned = cleaned[:-3].rstrip("/")
        parsed = httpx.URL(cleaned)
        path = parsed.path.rstrip("/")
    if _is_deepseek(parsed) and not path:
        return f"{parsed.scheme}://{_DEEPSEEK_HOST}/anthropic"
    return cleaned


def chat_url(base: str, protocol: str) -> str:
    if protocol == "anthropic":
        return anthropic_base(base) + "/v1/messages"
    if protocol == "openai-completions":
        return openai_base(base) + "/chat/completions"
    if protocol == "openai-responses":
        return openai_base(base) + "/responses"
    raise AssistantError("不支持的模型接口协议")


def models_url(base: str, protocol: str) -> str:
    cleaned = base.rstrip("/")
    parsed = httpx.URL(cleaned)
    if _is_deepseek(parsed):
        return f"{parsed.scheme}://{_DEEPSEEK_HOST}/models"
    if protocol == "anthropic":
        return anthropic_base(cleaned) + "/v1/models"
    if protocol in ("openai-completions", "openai-responses"):
        return openai_base(cleaned) + "/models"
    raise AssistantError("不支持的模型接口协议")


def intent_url(base: str) -> str:
    return openai_base(base) + "/chat/completions"
