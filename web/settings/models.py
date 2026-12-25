from contextlib import (
    closing,
)

import httpx

from assistant import AssistantError
from assistant.conversations.timeline import reader
from assistant.models.chat import chat_model
from assistant.models.endpoints import DEFAULT_LLM_PROTOCOL, LLM_PROTOCOLS
from assistant.models.rerank import validate_rerank_config
from assistant.models.settings import (
    GROUPS,
    QIANWEN_EMBEDDING_DIM,
    QIANWEN_EMBEDDING_MODEL,
    QIANWEN_EMBEDDING_URL,
    WEB_MODEL_GROUPS,
    is_qianwen_embedding_config,
    read_settings,
    service,
    site_group,
    web_settings,
    write_settings,
)
from web.accounts import account as account_config
from web.accounts.account import ENDPOINTS
from web.memory.scheduler import embedding_progress
from web.onboarding import profile
from web.settings import embedding, providers


def has_local_memory():
    path = account_config.PROFILE / "memory.sqlite"
    if not path.exists():
        return False
    with closing(reader(path)) as db:
        return db.execute("SELECT 1 FROM facts LIMIT 1").fetchone() is not None


def public_settings(account=None):
    raw = account.load() if account else read_settings()
    directory = account.root if account else account_config.PROFILE
    saved = web_settings(raw)
    prof = profile.view(saved)
    result = {}
    for group in WEB_MODEL_GROUPS:
        names = GROUPS[group]
        custom = any(name in raw for name in names)
        available = bool(site_group(group))
        source = {"siteAvailable": available, "site": available and not custom} if available else {}
        values = service(group, saved=saved)
        base, key, model = names[:3]
        address = values.get(base, "")
        if address:
            try:
                url = httpx.URL(address)
                if url.userinfo or url.query or url.fragment:
                    address = ""
            except httpx.InvalidURL:
                address = ""
        if group == "EMBEDDING":
            valid_qw = is_qianwen_embedding_config(saved)
            result[group] = {
                "url": QIANWEN_EMBEDDING_URL,
                "keySet": valid_qw,
                "saved": custom,
                **source,
                "model": QIANWEN_EMBEDDING_MODEL,
                "dim": QIANWEN_EMBEDDING_DIM,
                "tested": prof["embeddingTested"],
                "confirmed": prof["embeddingConfirmed"],
                "local": False,
                "backfill": embedding_progress(directory),
            }
            if account:
                result[group]["urls"] = ENDPOINTS[group]
            continue
        result[group] = {
            "url": "" if source.get("site") else address,
            "keySet": bool(values.get(key)),
            "saved": custom,
            **source,
            "model": values.get(model, ""),
        }
        if group == "LLM":
            result[group]["protocol"] = values.get("LLM_PROTOCOL") or DEFAULT_LLM_PROTOCOL
        if group == "RERANK":
            result[group]["protocol"] = values.get("RERANK_PROTOCOL", "auto") or "auto"
        if account:
            result[group]["urls"] = ENDPOINTS[group]
    return result


async def change_settings(group, data, account=None):
    saved = account.load() if account else read_settings()
    provider = data.get("provider")
    if group == "EMBEDDING":
        await embedding.change(saved, data)
        if account:
            account.save(saved)
            return public_settings(account)
        try:
            write_settings(saved)
        except OSError:
            raise AssistantError("无法写入 ~/.personal_assistant/config.json") from None
        return public_settings()

    if provider is not None:
        items, bindings = providers.catalog(saved)
        if not isinstance(provider, str) or provider not in items:
            raise AssistantError("请选择已保存的服务商")
        if "models" in data:
            models = data["models"]
            if (
                not isinstance(models, list)
                or len(models) > 5000
                or not all(isinstance(m, str) and m.strip() for m in models)
            ):
                raise AssistantError("模型列表无效")
            items[provider]["models"] = list(dict.fromkeys(models))
        bindings[group] = provider
        extra = {"protocol": data.get("protocol", "auto")} if group == "RERANK" else {}
        data = {
            **providers.bound_values(items[provider], group),
            "model": data.get("model"),
            **extra,
        }
    elif "BINDINGS" in saved:
        saved["BINDINGS"].pop(group, None)
    previous = service(group, saved=saved)
    names = GROUPS[group]
    for name in names:
        saved.pop(name, None)
    if data.get("reset") is not True:
        base, key, model = names[:3]
        url, secret, value = data.get("url", ""), data.get("key", ""), data.get("model")
        if not isinstance(url, str) or not isinstance(secret, str):
            raise AssistantError("服务地址或密钥格式无效")
        if not isinstance(value, str) or not value.strip():
            raise AssistantError("请填写模型名称")
        value = value.strip()
        if account and provider is None and (url not in ENDPOINTS[group] or data.get("local")):
            raise AssistantError("请选择支持的服务")
        url = url.strip().rstrip("/")
        if not secret and url == previous.get(base, "").rstrip("/"):
            secret = previous.get(key, "")
        if not url or not secret:
            raise AssistantError("请填写服务地址和 API 密钥，更换地址需重新输入密钥")
        saved.update({base: url, key: secret, model: value})
        if group == "LLM":
            proto = data.get("protocol", DEFAULT_LLM_PROTOCOL)
            if not isinstance(proto, str) or proto.strip().lower() not in LLM_PROTOCOLS:
                raise AssistantError("模型接口协议无效")
            saved["LLM_PROTOCOL"] = proto.strip().lower()
            chat_model(settings=saved)
            await profile.verify(saved)
        elif group == "RERANK":
            proto = data.get("protocol", "auto")
            if not isinstance(proto, str):
                raise AssistantError("重排协议格式无效")
            _, _, _, resolved_proto = validate_rerank_config(url, secret, value, proto)
            saved["RERANK_PROTOCOL"] = resolved_proto
    elif group == "LLM" and site_group(group):
        saved.setdefault("WEB_PROFILE", {})
        await profile.verify(web_settings(saved))
    if account:
        account.save(saved)
        return public_settings(account)
    try:
        write_settings(saved)
    except OSError:
        raise AssistantError("无法写入 ~/.personal_assistant/config.json") from None
    return public_settings()
