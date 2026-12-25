from assistant import AssistantError
from assistant.models.settings import (
    GROUPS,
    QIANWEN_EMBEDDING_MODEL,
    QIANWEN_EMBEDDING_URL,
    is_qianwen_embedding_config,
    service,
    site_group,
    validate_qianwen_embedding_key,
    validate_qianwen_embedding_url,
    web_settings,
)
from web.onboarding import profile
from web.settings import providers


def _set_personal(saved, key):
    for field in GROUPS["EMBEDDING"]:
        saved.pop(field, None)
    saved.update(
        EMBEDDING_BASE_URL=QIANWEN_EMBEDDING_URL,
        EMBEDDING_API_KEY=key,
        EMBEDDING_MODEL=QIANWEN_EMBEDDING_MODEL,
    )


async def change(saved, data):
    group = "EMBEDDING"
    provider = data.get("provider")
    previous = service("EMBEDDING", saved=saved)
    if data.get("reset") is True:
        for name in GROUPS["EMBEDDING"]:
            saved.pop(name, None)
        if "BINDINGS" in saved:
            saved["BINDINGS"].pop("EMBEDDING", None)
        if site_group(group) and data.get("confirm") is True:
            saved.setdefault("WEB_PROFILE", {})
            await profile.verify_embedding(web_settings(saved))
        elif isinstance(saved.get("WEB_PROFILE"), dict):
            saved["WEB_PROFILE"].pop("embedding_tested", None)
            saved["WEB_PROFILE"].pop("embedding_confirmed", None)
    else:
        if data.get("local") is True:
            raise AssistantError("Web 不再支持本地 Ollama，请填写千问北京地域按量 Embedding Key")
        if provider is not None:
            items, bindings = providers.catalog(saved)
            if not isinstance(provider, str) or provider not in items:
                raise AssistantError("请选择已保存的服务商")
            vals = providers.bound_values(items[provider], "EMBEDDING")
            validate_qianwen_embedding_url(vals["url"])
            secret = validate_qianwen_embedding_key(vals["key"])
            bindings["EMBEDDING"] = provider
        else:
            if "BINDINGS" in saved:
                saved["BINDINGS"].pop("EMBEDDING", None)
            raw_url = data.get("url", "")
            if raw_url:
                validate_qianwen_embedding_url(raw_url)
            raw_model = data.get("model", "")
            if raw_model and raw_model.strip() != QIANWEN_EMBEDDING_MODEL:
                raise AssistantError(f"Web 嵌入模型固定为 {QIANWEN_EMBEDDING_MODEL}")
            raw_key = data.get("key", "")
            if not isinstance(raw_key, str):
                raise AssistantError("Embedding Key 格式无效")
            if not raw_key.strip() and is_qianwen_embedding_config(previous):
                secret = previous.get("EMBEDDING_API_KEY", "")
            else:
                secret = validate_qianwen_embedding_key(raw_key)
        if data.get("confirm") is not True:
            raise AssistantError(
                "请先确认同意将旧笔记、历史消息、已发布日报与需重建的长期记忆正文发送至千问按量计费"
            )
        _set_personal(saved, secret)
        await profile.verify_embedding(saved)


async def test_and_confirm(saved, runtime, body):
    if body.get("confirm") is not True:
        raise AssistantError(
            "请先确认同意将旧笔记、历史消息、已发布日报与需重建的长期记忆正文发送至千问按量计费"
        )
    raw_key = body.get("key", "")
    if not isinstance(raw_key, str):
        raise AssistantError("Embedding Key 格式无效")
    if raw_key.strip():
        saved.get("BINDINGS", {}).pop("EMBEDDING", None)
        _set_personal(saved, validate_qianwen_embedding_key(raw_key))
        runtime = web_settings(saved)
    elif not is_qianwen_embedding_config(runtime):
        raise AssistantError("请填写千问按量 Embedding Key")
    await profile.verify_embedding(runtime)
    return runtime
