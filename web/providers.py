"""Provider catalog with unified Base URL resolution and legacy credential sync."""

from __future__ import annotations

import json
from typing import Literal
from uuid import uuid4

import httpx
from pydantic import BaseModel, Field, ValidationError

from assistant import AssistantError
from assistant.endpoints import (
    ANTHROPIC_VERSION,
    DEFAULT_LLM_PROTOCOL,
    LLM_PROTOCOLS,
    models_url,
    normalize_base_url,
    openai_base,
)
from assistant.outbound import PublicTransport, resolve
from assistant.settings import GROUPS, QIANWEN_EMBEDDING_HOST, validate_qianwen_embedding_url

GROUPS_WEB = ("LLM", "EMBEDDING", "INTENT", "RERANK")
ProviderProtocol = Literal["openai-completions", "openai-responses", "anthropic"]

_HOST_LABELS = {
    "dashscope.aliyuncs.com": "百炼",
    "cn-beijing.maas.qianwenaiapi.com": "千问",
    "api.deepseek.com": "DeepSeek",
    "api.openai.com": "OpenAI",
    "api.anthropic.com": "Anthropic",
}


class Provider(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    protocol: ProviderProtocol = "openai-completions"
    url: str = Field(min_length=1, max_length=1024)
    models: list[str] = Field(default_factory=list, max_length=5000)
    key: str = ""


def _unique_id(items: dict, base: str) -> str:
    candidate = base
    while candidate in items:
        candidate += "-old"
    return candidate


def _migrate_legacy_providers(items: dict, bindings: dict) -> None:
    """Losslessly convert legacy 4-path provider entries into Base URL + protocol records."""
    legacy_ids = [
        pid
        for pid, item in list(items.items())
        if isinstance(item, dict)
        and (
            "protocol" not in item
            or any(k in item for k in ("chatPath", "apiPath", "modelsPath", "rerankPath"))
        )
    ]
    for pid in legacy_ids:
        item = items[pid]
        if item.get("protocol") in LLM_PROTOCOLS:
            for old_key in ("chatPath", "apiPath", "modelsPath", "rerankPath"):
                item.pop(old_key, None)
            continue
        raw_url = str(item.get("url", "")).strip().rstrip("/")
        chat_path = str(item.get("chatPath", "")).strip().rstrip("/")
        api_path = str(item.get("apiPath", "/v1")).strip().rstrip("/")
        rerank_path = str(item.get("rerankPath", "")).strip().rstrip("/")
        name = str(item.get("name", "")).strip() or "服务商"
        models = list(item.get("models") or [])
        key = str(item.get("key", ""))

        is_llm = bindings.get("LLM") == pid
        is_intent = bindings.get("INTENT") == pid
        is_rerank = bindings.get("RERANK") == pid

        if is_llm and (is_intent or is_rerank):
            llm_url = (raw_url + chat_path) if chat_path else raw_url
            items[pid] = Provider(
                name=name, protocol="anthropic", url=llm_url, models=models, key=key
            ).model_dump()
            if is_intent:
                openai_url = (raw_url + api_path) if api_path else raw_url
                oid = _unique_id(items, pid + "-openai")
                items[oid] = Provider(
                    name=f"{name} (OpenAI)",
                    protocol="openai-completions",
                    url=openai_url,
                    models=list(models),
                    key=key,
                ).model_dump()
                bindings["INTENT"] = oid
                if is_rerank:
                    if rerank_path and rerank_path not in (api_path, api_path + "/rerank"):
                        rid = _unique_id(items, pid + "-rerank")
                        items[rid] = Provider(
                            name=f"{name} (Rerank)",
                            protocol="openai-completions",
                            url=raw_url + rerank_path,
                            models=list(models),
                            key=key,
                        ).model_dump()
                        bindings["RERANK"] = rid
                    else:
                        bindings["RERANK"] = oid
            elif is_rerank:
                rr_url = raw_url + (rerank_path or api_path)
                rid = _unique_id(items, pid + "-rerank")
                items[rid] = Provider(
                    name=f"{name} (Rerank)",
                    protocol="openai-completions",
                    url=rr_url,
                    models=list(models),
                    key=key,
                ).model_dump()
                bindings["RERANK"] = rid
            continue

        if is_intent:
            protocol: ProviderProtocol = "openai-completions"
            full_url = (raw_url + api_path) if api_path else raw_url
        elif is_rerank:
            protocol = "openai-completions"
            full_url = raw_url + (rerank_path or api_path)
        elif is_llm or chat_path:
            protocol = "anthropic"
            full_url = (raw_url + chat_path) if chat_path else raw_url
        else:
            protocol = "openai-completions"
            full_url = (raw_url + api_path) if api_path else raw_url
        items[pid] = Provider(
            name=name, protocol=protocol, url=full_url, models=models, key=key
        ).model_dump()


def catalog(saved):
    items = saved.setdefault("PROVIDERS", {})
    bindings = saved.setdefault("BINDINGS", {})
    _migrate_legacy_providers(items, bindings)
    for group in GROUPS_WEB:
        base, key, _ = GROUPS[group][:3]
        if group in bindings or not saved.get(base) or not saved.get(key):
            continue
        if group == "EMBEDDING":
            # Web Qianwen Embedding uses its own fixed Beijing endpoint & direct key entry.
            continue
        try:
            url = httpx.URL(saved[base])
        except httpx.InvalidURL:
            continue
        if not url.host or url.userinfo or url.query or url.fragment:
            continue
        host = url.host.lower()
        address = str(url).rstrip("/")
        label = _HOST_LABELS.get(host, host)
        if group == "LLM":
            proto = (saved.get("LLM_PROTOCOL") or DEFAULT_LLM_PROTOCOL).strip().lower()
            if proto not in LLM_PROTOCOLS:
                proto = DEFAULT_LLM_PROTOCOL
        else:
            proto = "openai-completions"
        item = Provider(name=label, protocol=proto, url=address, key=saved[key])
        record = item.model_dump()
        match = next((k for k, v in items.items() if v == record), None)
        if not match:
            match = _unique_id(items, "legacy-" + group)
            items[match] = record
        bindings[group] = match
    return items, bindings


def listing(saved):
    items, bindings = catalog(saved)
    return {
        "providers": [
            {"id": pid, **{k: v for k, v in item.items() if k != "key"}}
            for pid, item in items.items()
        ],
        "bindings": bindings,
    }


def bound_values(item, group):
    protocol = item.get("protocol", "openai-completions")
    if group == "LLM":
        return {"url": item["url"], "key": item["key"], "protocol": protocol}
    if group == "INTENT":
        if protocol == "anthropic":
            raise AssistantError("意图识别仅支持 OpenAI 兼容服务商")
        return {"url": openai_base(item["url"]), "key": item["key"]}
    if group == "EMBEDDING":
        return {"url": openai_base(item["url"]), "key": item["key"]}
    return {"url": item["url"], "key": item["key"]}


async def validate(data, previous, production):
    try:
        item = Provider.model_validate(data)
    except ValidationError:
        raise AssistantError("服务商配置格式无效") from None
    item.url = normalize_base_url(
        item.url,
        https_only=production,
        error="请填写有效的 HTTP 或 HTTPS 服务地址",
    )
    if production:
        await resolve(httpx.URL(item.url))
    item.name = item.name.strip()
    if not item.name:
        raise AssistantError("请输入服务商名称")
    if not item.key and previous:
        if previous["url"].rstrip("/") != item.url:
            raise AssistantError("请为新的服务地址填写 API 密钥")
        item.key = previous["key"]
    if not item.key or not item.key.isascii() or not item.key.isprintable() or " " in item.key:
        raise AssistantError("请填写有效的 API 密钥")
    item.models = list(dict.fromkeys(m.strip() for m in item.models if m.strip()))
    return item.model_dump()


async def _fetch_models(client: httpx.AsyncClient, target: str, headers: dict[str, str]):
    async with client.stream("GET", target, headers=headers) as response:
        status = response.status_code
        if status in (401, 403, 404):
            await response.aread()
            return status, None
        response.raise_for_status()
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
            if len(body) > 4_000_000:
                raise AssistantError("模型列表过大")
        return status, bytes(body)


async def detect(item, production):
    target = models_url(item["url"], item["protocol"])
    parsed_target = httpx.URL(target)
    is_anthropic_models = (
        item["protocol"] == "anthropic" and (parsed_target.host or "").lower() != "api.deepseek.com"
    )
    headers = {"Authorization": "Bearer " + item["key"]}
    if is_anthropic_models:
        headers["anthropic-version"] = ANTHROPIC_VERSION
    transport = PublicTransport() if production else None
    try:
        async with httpx.AsyncClient(
            timeout=10, trust_env=False, transport=transport, follow_redirects=False
        ) as client:
            status, body = await _fetch_models(client, target, headers)
            if status in (401, 403) and is_anthropic_models:
                status, body = await _fetch_models(
                    client,
                    target,
                    {"x-api-key": item["key"], "anthropic-version": ANTHROPIC_VERSION},
                )
    except httpx.HTTPError:
        raise AssistantError("无法读取模型列表，请检查服务地址与网络") from None
    if status in (401, 403):
        raise AssistantError("认证失败，请检查密钥和模型列表权限")
    if status == 404:
        raise AssistantError("该接口未提供模型列表（HTTP 404），可手动填写模型 ID")
    try:
        rows = json.loads(body)["data"]
    except (ValueError, TypeError, KeyError):
        raise AssistantError("模型列表格式无效") from None
    if not isinstance(rows, list):
        raise AssistantError("模型列表格式无效")
    models = [
        row["id"].strip()
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"].strip()
    ]
    if not models:
        raise AssistantError("未发现可选模型，可手动填写模型 ID")
    return {"models": list(dict.fromkeys(models))}


async def update(saved, method, identifier, data, production):
    items, bindings = catalog(saved)
    if identifier is not None and identifier not in items:
        raise AssistantError("服务商不存在")
    if method == "DELETE":
        if identifier in bindings.values():
            raise AssistantError("请先解除该服务商的模型绑定")
        del items[identifier]
        return
    item = await validate(data, items.get(identifier), production)
    identifier = identifier or uuid4().hex
    pending_updates: dict[str, str] = {}
    for group, provider in bindings.items():
        if provider == identifier:
            base, key, _ = GROUPS[group][:3]
            values = bound_values(item, group)
            if group == "EMBEDDING":
                if httpx.URL(item["url"]).host != QIANWEN_EMBEDDING_HOST:
                    raise AssistantError("Web 嵌入仅允许绑定千问 AI 平台北京地域按量服务")
                values["url"] = validate_qianwen_embedding_url(values["url"])
            pending_updates[base] = values["url"]
            pending_updates[key] = item["key"]
            if group == "LLM":
                pending_updates["LLM_PROTOCOL"] = values["protocol"]
    saved.update(pending_updates)
    items[identifier] = item
