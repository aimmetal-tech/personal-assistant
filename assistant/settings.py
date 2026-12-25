"""Resolve whole service configurations without mixing credentials between hosts."""

import json
import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx
from dotenv import dotenv_values

from assistant import AssistantError

CONFIG = Path.home() / ".personal_assistant" / "config.json"
ENV = Path(".env")
DEFAULT_INTENT_MODEL = "tongyi-intent-detect-v3"
DEFAULT_LLM_PROTOCOL = "anthropic"
DEFAULT_PANEL = ("gpt-5.4-mini", "claude-haiku-5-5", "gemini-3.8-flash")

# Mandatory Web embedding specification: Qianwen AI Platform Beijing pay-as-you-go.
QIANWEN_EMBEDDING_HOST = "cn-beijing.maas.qianwenaiapi.com"
QIANWEN_EMBEDDING_BASE = f"https://{QIANWEN_EMBEDDING_HOST}/compatible-mode/v1"
QIANWEN_EMBEDDING_URL = f"{QIANWEN_EMBEDDING_BASE}/embeddings"
QIANWEN_EMBEDDING_MODEL = "qwen3.7-text-embedding-flash"
QIANWEN_EMBEDDING_DIM = 1024

WEB_MODEL_GROUPS = ("LLM", "EMBEDDING", "RERANK")
GROUPS = {
    "LLM": ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL", "LLM_PROTOCOL"),
    "EMBEDDING": ("EMBEDDING_BASE_URL", "EMBEDDING_API_KEY", "EMBEDDING_MODEL", "OLLAMA_MODEL"),
    "INTENT": ("DASHSCOPE_BASE_URL", "DASHSCOPE_API_KEY", "DASHSCOPE_INTENT_MODEL"),
    "RERANK": ("RERANK_BASE_URL", "RERANK_API_KEY", "RERANK_MODEL", "RERANK_PROTOCOL"),
    "JUDGE": ("JUDGE_BASE_URL", "JUDGE_API_KEY", "JUDGE_MODELS"),
}

_TOKEN_PLAN_KEY_PREFIXES = ("sk-sp-", "tp-", "token-plan-")


def validate_qianwen_embedding_key(key: str) -> str:
    if not isinstance(key, str):
        raise AssistantError("请填写有效的千问按量 Embedding Key")
    cleaned = key.strip()
    if not cleaned or not cleaned.isascii() or not cleaned.isprintable() or " " in cleaned:
        raise AssistantError("千问按量 Embedding Key 格式无效")
    lower = cleaned.lower()
    if lower.startswith(_TOKEN_PLAN_KEY_PREFIXES) or "token-plan" in lower or "tokenplan" in lower:
        raise AssistantError(
            "禁止使用 Token Plan 密钥，请填写千问 AI 平台北京地域按量 Embedding Key"
        )
    return cleaned


def validate_qianwen_embedding_url(url: str) -> str:
    if not isinstance(url, str) or not url.strip():
        return QIANWEN_EMBEDDING_URL
    try:
        parsed = httpx.URL(url.strip())
    except httpx.InvalidURL:
        raise AssistantError("嵌入服务地址格式无效") from None
    path = parsed.path.rstrip("/")
    if (
        parsed.scheme != "https"
        or parsed.port is not None
        or (parsed.host or "").lower() != QIANWEN_EMBEDDING_HOST
        or parsed.userinfo
        or parsed.query
        or parsed.fragment
        or path not in ("/compatible-mode/v1", "/compatible-mode/v1/embeddings")
    ):
        raise AssistantError(
            "Web 嵌入固定使用千问 AI 平台北京地域按量端点，不支持其他地址或 Token Plan 端点"
        )
    return QIANWEN_EMBEDDING_URL


def is_qianwen_embedding_config(saved) -> bool:
    if not isinstance(saved, dict):
        return False
    base = (saved.get("EMBEDDING_BASE_URL") or "").strip()
    key = (saved.get("EMBEDDING_API_KEY") or "").strip()
    model = (saved.get("EMBEDDING_MODEL") or "").strip()
    if not base or not key or model != QIANWEN_EMBEDDING_MODEL:
        return False
    try:
        validate_qianwen_embedding_url(base)
        validate_qianwen_embedding_key(key)
    except AssistantError:
        return False
    return True


def judge_panel(names):
    if (
        not isinstance(names, (list, tuple))
        or len(names) != 3
        or any(not isinstance(m, str) or not m.strip() or not m.isprintable() for m in names)
    ):
        raise AssistantError("请填写三个 Judge 模型名")
    panel = tuple(m.strip() for m in names)
    if len(set(panel)) != 3 or {"total", "panel"}.intersection(panel):
        raise AssistantError("Judge 模型名不能重复或使用保留名 total、panel")
    return panel


def read_settings():
    try:
        data = json.loads(CONFIG.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (ValueError, OSError):
        raise AssistantError("无法读取 ~/.personal_assistant/config.json") from None
    if not isinstance(data, dict) or any(
        not isinstance(v, str)
        for k, v in data.items()
        if k not in ("JUDGE_MODELS", "PROVIDERS", "BINDINGS", "WEB_PROFILE")
    ):
        raise AssistantError("config.json 配置格式无效")
    return data


class UserSettings(dict):
    """An isolated site account never inherits local files or process credentials."""

    def __init__(self, *args, enabled=True):
        super().__init__(*args)
        self.enabled = enabled

    @property
    def ready(self):
        return (
            self.enabled
            and not self.get("RESETTING")
            and bool(self.get("LLM_API_KEY") and self.get("EMBEDDING_API_KEY"))
        )


def service(group, *, saved=None):
    # Web uses explicit saved choices. Shell variables override files for CLI invocations.
    fields = GROUPS[group]
    if group == "INTENT" and saved is not None:
        return site_group(group)
    if isinstance(saved, UserSettings):
        return {k: saved[k] for k in fields if k in saved}
    env = {
        k: os.environ[k]
        for k in fields
        if k in os.environ and k not in ("OLLAMA_MODEL", "JUDGE_MODELS")
    }
    if saved is None:
        saved = read_settings()
        if any(env.values()) and group != "INTENT":
            if group == "JUDGE" and "JUDGE_MODELS" in saved:
                env["JUDGE_MODELS"] = saved["JUDGE_MODELS"]
            return env
    values = {k: saved[k] for k in fields if k in saved} or env
    if group == "INTENT":
        if not values:
            try:
                local = dotenv_values(ENV, interpolate=False)
                values = {k: local[k] for k in fields if local.get(k)}
            except (OSError, UnicodeError):
                logging.getLogger(__name__).warning("无法读取 .env，未加载意图识别配置")
        values = {k: v.strip() for k, v in values.items()}
        if not values.get("DASHSCOPE_INTENT_MODEL"):
            values["DASHSCOPE_INTENT_MODEL"] = DEFAULT_INTENT_MODEL
    return values


def write_settings(data):
    CONFIG.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=CONFIG.parent, delete=False, encoding="utf-8") as f:
        tmp = Path(f.name)
        try:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.close()  # Windows cannot replace an open file.
            tmp.replace(CONFIG)
        finally:
            tmp.unlink(missing_ok=True)


def site_group(group):
    names = GROUPS[group]
    values = {k: os.getenv("SITE_" + k, "").strip() for k in names if k != "OLLAMA_MODEL"}
    if not any(values[k] for k in names[:3]):
        return {}
    if group == "EMBEDDING":
        values[names[0]] = QIANWEN_EMBEDDING_URL
        values[names[2]] = QIANWEN_EMBEDDING_MODEL
    if group == "INTENT" and not values[names[2]]:
        values[names[2]] = DEFAULT_INTENT_MODEL
    return {k: v for k, v in values.items() if v}


def web_settings(saved):
    """Runtime copy only. Keep provider migration and all writes on the account record."""
    result = (
        UserSettings(saved, enabled=saved.enabled)
        if isinstance(saved, UserSettings)
        else dict(saved)
    )
    for name in GROUPS["INTENT"]:
        result.pop(name, None)
    for group in WEB_MODEL_GROUPS:
        if not any(k in saved for k in GROUPS[group]):
            values = site_group(group)
            if values:
                result.update(values)
    return result
