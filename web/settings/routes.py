from fastapi import APIRouter, Request

from assistant import AssistantError
from assistant.conversations.timeline import Conflict
from assistant.models.rerank import rerank_client, validate_rerank_config
from assistant.models.settings import (
    WEB_MODEL_GROUPS,
    read_settings,
    service,
    web_settings,
    write_settings,
)
from assistant.search import tavily as search
from web.onboarding import profile
from web.onboarding.dto import ProfileDTO
from web.settings import embedding, providers
from web.settings.dto import (
    EmbeddingResultDTO,
    EmbeddingTestDTO,
    IntegrationDTO,
    ModelChangeDTO,
    ProviderCatalogDTO,
    ProviderInputDTO,
    ProviderModelsDTO,
    RerankResultDTO,
    SettingsDTO,
    TavilyInputDTO,
)
from web.settings.models import change_settings, public_settings

router = APIRouter(tags=["settings"])


def load(request):
    account = request.state.account
    return account.load() if account else read_settings()


def save(request, saved):
    account = request.state.account
    if account:
        account.save(saved)
    else:
        write_settings(saved)


@router.head("/api/tavily", include_in_schema=False)
@router.get("/api/tavily", response_model=IntegrationDTO)
async def tavily(request: Request):
    async with request.state.config_lock:
        return {"enabled": bool(search.key(load(request)))}


@router.put("/api/tavily", response_model=IntegrationDTO)
async def change_tavily(request: Request, data: TavilyInputDTO):
    async with request.state.config_lock:
        saved = load(request)
        if not data.enabled:
            saved["TAVILY_DISABLED"] = "1"
            saved.pop("TAVILY_API_KEY", None)
        else:
            saved.pop("TAVILY_DISABLED", None)
            candidate = data.key.strip() or search.key(saved)
            await search.request(candidate, "usage")
            if data.key.strip():
                saved["TAVILY_API_KEY"] = candidate
        save(request, saved)
        return {"enabled": bool(search.key(saved))}


@router.head("/api/providers", include_in_schema=False)
@router.get("/api/providers", response_model=ProviderCatalogDTO)
async def list_providers(request: Request):
    async with request.state.config_lock:
        return providers.listing(load(request))


@router.post("/api/providers/detect", response_model=ProviderModelsDTO)
async def detect(request: Request, data: ProviderInputDTO):
    async with request.state.config_lock:
        items, _ = providers.catalog(load(request))
        if data.id is not None and data.id not in items:
            raise AssistantError("请选择已保存的服务商")
        production = request.state.account is not None
        item = await providers.validate(
            data.model_dump(exclude_unset=True), items.get(data.id), production
        )
        return await providers.detect(item, production)


async def update_provider(request, identifier, data):
    async with request.state.config_lock:
        saved = load(request)
        old_signature = profile.signature(saved)
        await providers.update(
            saved, request.method, identifier, data, request.state.account is not None
        )
        if old_signature != profile.signature(saved):
            await profile.verify(saved)
        save(request, saved)
        return providers.listing(saved)


@router.post("/api/providers", response_model=ProviderCatalogDTO)
async def create_provider(request: Request, data: ProviderInputDTO):
    return await update_provider(request, None, data.model_dump(exclude_unset=True))


@router.put("/api/providers/{identifier}", response_model=ProviderCatalogDTO)
async def change_provider(request: Request, identifier: str, data: ProviderInputDTO):
    return await update_provider(request, identifier, data.model_dump(exclude_unset=True))


@router.delete("/api/providers/{identifier}", response_model=ProviderCatalogDTO)
async def remove_provider(request: Request, identifier: str):
    return await update_provider(request, identifier, {})


@router.post("/api/settings/LLM/test", response_model=ProfileDTO)
async def test_chat(request: Request):
    async with request.app.state.chat.slots, request.state.config_lock:
        saved = load(request)
        saved.setdefault("WEB_PROFILE", {})
        runtime = web_settings(saved)
        await profile.test_connection(runtime)
        saved["WEB_PROFILE"]["tested"] = profile.signature(runtime)
        save(request, saved)
        return profile.view(web_settings(saved))


@router.post(
    "/api/settings/EMBEDDING/test",
    response_model=EmbeddingResultDTO,
    response_model_exclude_unset=True,
)
async def test_embedding(request: Request, data: EmbeddingTestDTO | None = None):
    runtime_chat = request.app.state.chat
    async with runtime_chat.slots, request.state.config_lock:
        saved = load(request)
        saved.setdefault("WEB_PROFILE", {})
        if runtime_chat.active(request.state.uid):
            raise Conflict("对话处理中，请稍后切换嵌入模型")
        runtime = await embedding.test_and_confirm(
            saved, web_settings(saved), data.model_dump(exclude_unset=True) if data else {}
        )
        save(request, saved)
        request.app.state.indexes.schedule(request.state.uid, request.state.directory)
        return {
            "profile": profile.view(runtime),
            "settings": public_settings(request.state.account),
        }


@router.post("/api/settings/RERANK/test", response_model=RerankResultDTO)
async def test_rerank(request: Request, data: ModelChangeDTO | None = None):
    async with request.app.state.chat.slots, request.state.config_lock:
        saved = load(request)
        saved.setdefault("WEB_PROFILE", {})
        runtime = web_settings(saved)
        body = data.model_dump(exclude_unset=True) if data else {}
        test_cfg = saved.__class__(saved) if isinstance(saved, dict) else dict(saved)
        if body.get("provider"):
            items, _ = providers.catalog(saved)
            pid = body["provider"]
            if not isinstance(pid, str) or pid not in items:
                raise AssistantError("请选择已保存的服务商")
            vals = providers.bound_values(items[pid], "RERANK")
            url, key = vals["url"], vals["key"]
            model_name = body.get("model", "")
            proto = body.get("protocol", "auto")
        elif body.get("url") or body.get("model") or body.get("key"):
            prev = service("RERANK", saved=saved)
            url = (body.get("url") or prev.get("RERANK_BASE_URL", "")).strip().rstrip("/")
            key = (body.get("key") or "").strip()
            if not key and url == prev.get("RERANK_BASE_URL", "").rstrip("/"):
                key = prev.get("RERANK_API_KEY", "")
            model_name = (body.get("model") or prev.get("RERANK_MODEL", "")).strip()
            proto = body.get("protocol") or prev.get("RERANK_PROTOCOL", "auto")
        else:
            prev = service("RERANK", saved=runtime)
            url = prev.get("RERANK_BASE_URL", "")
            key = prev.get("RERANK_API_KEY", "")
            model_name = prev.get("RERANK_MODEL", "")
            proto = prev.get("RERANK_PROTOCOL", "auto")
        endpoint, clean_key, clean_model, resolved_proto = validate_rerank_config(
            url, key, model_name, proto
        )
        test_cfg.update(
            {
                "RERANK_BASE_URL": endpoint,
                "RERANK_API_KEY": clean_key,
                "RERANK_MODEL": clean_model,
                "RERANK_PROTOCOL": resolved_proto,
            }
        )
        async with rerank_client(settings=test_cfg) as rr:
            results = await rr.verify()
        return {
            "ok": True,
            "protocol": resolved_proto,
            "scores": [round(r.score, 4) for r in results],
        }


@router.head("/api/settings", include_in_schema=False)
@router.get("/api/settings", response_model=SettingsDTO, response_model_exclude_unset=True)
async def settings(request: Request):
    return public_settings(request.state.account)


@router.post(
    "/api/settings/{group}",
    response_model=SettingsDTO | IntegrationDTO,
    response_model_exclude_unset=True,
)
async def change_model(request: Request, group: str, change: ModelChangeDTO):
    account = request.state.account
    directory = request.state.directory
    uid = request.state.uid
    config_lock = request.state.config_lock
    runtime_chat = request.app.state.chat
    accounts = request.app.state.requests
    indexes = request.app.state.indexes
    data = change.model_dump(exclude_unset=True)
    if account and group == "worker":
        if not isinstance(data.get("enabled"), bool):
            raise AssistantError("请选择是否启用后台整理")
        account.enable_worker(data["enabled"])
        return {"enabled": data["enabled"]}
    if group not in WEB_MODEL_GROUPS:
        raise AssistantError("未知服务")
    # Changing embedding space must wait for any facts being written by this turn.
    async with config_lock:
        if group != "EMBEDDING":
            return await change_settings(group, data, account)
        if runtime_chat.active(uid):
            raise Conflict("对话处理中，请稍后切换嵌入模型")
        accounts.changing.add(uid)
        try:
            updated = await change_settings(group, data, account)
            if updated["EMBEDDING"]["tested"]:
                indexes.schedule(uid, directory)
            return updated
        finally:
            accounts.changing.remove(uid)
