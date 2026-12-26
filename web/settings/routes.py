from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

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
from web.settings import embedding, providers
from web.settings.models import change_settings, public_settings

router = APIRouter(tags=["settings"])


@router.head("/api/tavily", include_in_schema=False)
@router.get("/api/tavily")
@router.put("/api/tavily")
async def tavily(request: Request):
    account = request.state.account
    config_lock = request.state.config_lock
    async with config_lock:
        saved = account.load() if account else read_settings()
        if request.method == "PUT":
            data = await request.json()
            if not isinstance(data, dict) or not isinstance(data.get("key", ""), str):
                raise AssistantError("Tavily 配置无效")
            if data.get("enabled") is False:
                saved["TAVILY_DISABLED"] = "1"
                saved.pop("TAVILY_API_KEY", None)
            else:
                saved.pop("TAVILY_DISABLED", None)
                candidate = data.get("key", "").strip() or search.key(saved)
                await search.request(candidate, "usage")
                if data.get("key", "").strip():
                    saved["TAVILY_API_KEY"] = candidate
            if account:
                account.save(saved)
            else:
                write_settings(saved)
        return JSONResponse({"enabled": bool(search.key(saved))})


@router.head("/api/providers", include_in_schema=False)
@router.get("/api/providers")
@router.post("/api/providers")
@router.post("/api/providers/detect")
@router.put("/api/providers/{identifier}")
@router.delete("/api/providers/{identifier}")
async def providers_endpoint(request: Request):
    account = request.state.account
    config_lock = request.state.config_lock
    async with config_lock:
        saved = account.load() if account else read_settings()
        if request.method == "GET":
            return JSONResponse(providers.listing(saved))
        data = {} if request.method == "DELETE" else await request.json()
        if not isinstance(data, dict):
            raise AssistantError("请求格式无效")
        if request.url.path == "/api/providers/detect":
            items, _ = providers.catalog(saved)
            id = data.get("id")
            if id is not None and (not isinstance(id, str) or id not in items):
                raise AssistantError("请选择已保存的服务商")
            item = await providers.validate(data, items.get(id), bool(account))
            return JSONResponse(await providers.detect(item, bool(account)))
        old_signature = profile.signature(saved)
        await providers.update(
            saved,
            request.method,
            request.path_params.get("identifier"),
            data,
            bool(account),
        )
        if old_signature != profile.signature(saved):
            await profile.verify(saved)
        if account:
            account.save(saved)
        else:
            write_settings(saved)
        return JSONResponse(providers.listing(saved))


@router.post("/api/settings/LLM/test")
@router.post("/api/settings/EMBEDDING/test")
@router.post("/api/settings/RERANK/test")
async def test_model(request: Request):
    path = request.url.path
    account = request.state.account
    directory = request.state.directory
    uid = request.state.uid
    config_lock = request.state.config_lock
    runtime_chat = request.app.state.chat
    indexes = request.app.state.indexes
    async with runtime_chat.slots, config_lock:
        saved = account.load() if account else read_settings()
        saved.setdefault("WEB_PROFILE", {})
        runtime = web_settings(saved)
        if path == "/api/settings/LLM/test":
            await profile.test_connection(runtime)
            saved.setdefault("WEB_PROFILE", {})["tested"] = profile.signature(runtime)
        elif path == "/api/settings/EMBEDDING/test":
            if runtime_chat.active(uid):
                raise Conflict("对话处理中，请稍后切换嵌入模型")
            body = await request.json() if await request.body() else {}
            if not isinstance(body, dict):
                raise AssistantError("请求格式无效")
            runtime = await embedding.test_and_confirm(saved, runtime, body)
            if account:
                account.save(saved)
            else:
                write_settings(saved)
            indexes.schedule(uid, directory)
            return JSONResponse(
                {
                    "profile": profile.view(runtime),
                    "settings": public_settings(account),
                }
            )
        elif path == "/api/settings/RERANK/test":
            body = await request.json() if await request.body() else {}
            if not isinstance(body, dict):
                raise AssistantError("请求格式无效")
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
            return JSONResponse(
                {
                    "ok": True,
                    "protocol": resolved_proto,
                    "scores": [round(r.score, 4) for r in results],
                }
            )
        if account:
            account.save(saved)
        else:
            write_settings(saved)
        return JSONResponse(profile.view(web_settings(saved)))


@router.head("/api/settings", include_in_schema=False)
@router.get("/api/settings")
@router.post("/api/settings/{group}")
async def settings(request: Request):
    account = request.state.account
    directory = request.state.directory
    uid = request.state.uid
    config_lock = request.state.config_lock
    runtime_chat = request.app.state.chat
    accounts = request.app.state.requests
    indexes = request.app.state.indexes
    if request.method == "GET":
        return JSONResponse(public_settings(account))
    data = await request.json()
    if not isinstance(data, dict):
        raise AssistantError("请求格式无效")
    group = request.path_params["group"]
    if account and group == "worker":
        if not isinstance(data.get("enabled"), bool):
            raise AssistantError("请选择是否启用后台整理")
        account.enable_worker(data["enabled"])
        return JSONResponse({"enabled": data["enabled"]})
    if group not in WEB_MODEL_GROUPS:
        raise AssistantError("未知服务")
    # Changing embedding space must wait for any facts being written by this turn.
    async with config_lock:
        if group != "EMBEDDING":
            return JSONResponse(await change_settings(group, data, account))
        if runtime_chat.active(uid):
            raise Conflict("对话处理中，请稍后切换嵌入模型")
        accounts.changing.add(uid)
        try:
            updated = await change_settings(group, data, account)
            if updated["EMBEDDING"]["tested"]:
                indexes.schedule(uid, directory)
            return JSONResponse(updated)
        finally:
            accounts.changing.remove(uid)
