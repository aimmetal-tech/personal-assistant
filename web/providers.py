"""Provider catalog with legacy active credentials kept in sync for CLI and workers."""

import json
from uuid import uuid4

import httpx
from pydantic import BaseModel, Field, ValidationError

from assistant import AssistantError
from assistant.outbound import PublicTransport, resolve
from assistant.settings import GROUPS, QIANWEN_EMBEDDING_HOST, validate_qianwen_embedding_url

GROUPS_WEB = ("LLM", "EMBEDDING", "INTENT", "RERANK")


class Provider(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    url: str = Field(min_length=1, max_length=1024)
    chatPath: str = ""
    apiPath: str = "/v1"
    modelsPath: str = "/v1/models"
    rerankPath: str = "/v1/rerank"
    models: list[str] = Field(default_factory=list, max_length=5000)
    key: str = ""


def catalog(saved):
    items = saved.setdefault("PROVIDERS", {})
    bindings = saved.setdefault("BINDINGS", {})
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
        host = url.host
        address = str(url.copy_with(path="/")).rstrip("/")
        path = url.path.rstrip("/")
        label = host
        if host == "dashscope.aliyuncs.com":
            label = "百炼"
            item = Provider(
                name=label,
                url=address,
                chatPath="/apps/anthropic",
                apiPath="/compatible-mode/v1",
                modelsPath="/compatible-mode/v1/models",
                rerankPath="/api/v1/services/rerank/text-rerank/text-rerank",
            )
        elif host == "api.deepseek.com":
            label = "DeepSeek"
            item = Provider(name=label, url=address, chatPath="/anthropic", modelsPath="/models")
        else:
            item = Provider(name=host, url=address)
        if group == "LLM":
            item.chatPath = path or item.chatPath
        elif group == "RERANK":
            item.rerankPath = path or item.rerankPath
        else:
            item.apiPath = path
        item.key = saved[key]
        record = item.model_dump()
        match = next((k for k, v in items.items() if v == record), None)
        if not match:
            match = "legacy-" + group
            while match in items:
                match += "-old"
            items[match] = record
        bindings[group] = match
    for item in items.values():
        item.setdefault("rerankPath", "/v1/rerank")
    return items, bindings


def listing(saved):
    items, bindings = catalog(saved)
    return {
        "providers": [
            {"id": id, **{k: v for k, v in item.items() if k != "key"}}
            for id, item in items.items()
        ],
        "bindings": bindings,
    }


def bound_values(item, group):
    if group == "LLM":
        path = item["chatPath"]
    elif group == "RERANK":
        path = item.get("rerankPath") or (item["apiPath"] + "/rerank")
    else:
        path = item["apiPath"]
    return {"url": item["url"] + path, "key": item["key"]}


async def validate(data, previous, production):
    try:
        item = Provider.model_validate(data)
        item.url = item.url.strip().rstrip("/")
        url = httpx.URL(item.url)
    except (ValidationError, httpx.InvalidURL):
        raise AssistantError("服务商配置格式无效") from None
    if (
        url.scheme not in ("http", "https")
        or not url.host
        or url.userinfo
        or url.query
        or url.fragment
        or url.path != "/"
    ):
        raise AssistantError("服务地址仅填写协议和域名，路径请在下方配置")
    if production:
        await resolve(url)
    item.url = str(url).rstrip("/")
    item.name = item.name.strip()
    if not item.name:
        raise AssistantError("请输入服务商名称")
    for path in (item.chatPath, item.apiPath, item.modelsPath, item.rerankPath):
        if path and (
            not path.startswith("/")
            or path.startswith("//")
            or any(c in path for c in "?#\\")
            or ".." in path
        ):
            raise AssistantError("路径应以单个 / 开头，且不含查询参数")
    if not item.modelsPath:
        raise AssistantError("请输入模型列表路径")
    item.apiPath = item.apiPath.rstrip("/")
    item.chatPath = item.chatPath.rstrip("/")
    item.rerankPath = item.rerankPath.rstrip("/")
    if not item.key and previous:
        if previous["url"] != item.url:
            raise AssistantError("请为新的服务地址填写 API 密钥")
        item.key = previous["key"]
    if not item.key or not item.key.isascii() or not item.key.isprintable() or " " in item.key:
        raise AssistantError("请填写有效的 API 密钥")
    item.models = list(dict.fromkeys(m.strip() for m in item.models if m.strip()))
    return item.model_dump()


async def detect(item, production):
    transport = PublicTransport() if production else None
    try:
        async with (
            httpx.AsyncClient(
                timeout=10, trust_env=False, transport=transport, follow_redirects=False
            ) as client,
            client.stream(
                "GET",
                item["url"] + item["modelsPath"],
                headers={"Authorization": "Bearer " + item["key"]},
            ) as response,
        ):
            if response.status_code in (401, 403):
                raise AssistantError("认证失败，请检查密钥和模型列表权限")
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > 4_000_000:
                    raise AssistantError("模型列表过大")
    except httpx.HTTPError:
        raise AssistantError("无法读取模型列表，请检查服务地址与网络") from None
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
    for group, provider in bindings.items():
        if provider == identifier:
            base, key, _ = GROUPS[group][:3]
            values = bound_values(item, group)
            if group == "EMBEDDING":
                if httpx.URL(item["url"]).host != QIANWEN_EMBEDDING_HOST:
                    raise AssistantError("Web 嵌入仅允许绑定千问 AI 平台北京地域按量服务")
                values["url"] = validate_qianwen_embedding_url(values["url"])
            saved.update({base: values["url"], key: item["key"]})
    items[identifier] = item
