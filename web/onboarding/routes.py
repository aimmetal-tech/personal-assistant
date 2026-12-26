from contextlib import (
    closing,
)

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from assistant import AssistantError
from assistant.conversations.timeline import Timeline, today
from assistant.inspection import traces as inspector
from assistant.models.settings import (
    read_settings,
    web_settings,
    write_settings,
)
from assistant.subscriptions import catalog as feeds
from web.onboarding import profile

router = APIRouter(tags=["onboarding"])


@router.post("/api/onboarding/greeting")
async def greeting(request: Request):
    directory = request.state.directory
    account = request.state.account
    config_lock = request.state.config_lock
    lock = request.state.main_lock
    runtime_chat = request.app.state.chat
    async with lock, runtime_chat.slots, config_lock:
        saved = account.load() if account else read_settings()
        runtime = web_settings(saved)
        if not profile.view(runtime)["greeting"]:
            return JSONResponse(profile.view(runtime))
        if not profile.view(runtime)["tested"]:
            raise AssistantError("请先完成识图测试")
        if not profile.view(runtime)["embeddingTested"]:
            raise AssistantError("请先配置并验证千问按量 Embedding Key")
        source = saved["WEB_PROFILE"]["greeting"]
        with closing(Timeline(directory)) as timeline:
            if timeline.receipt(source, "") is None:
                data = await request.json()
                if not isinstance(data, dict):
                    raise AssistantError("请求格式无效")
                if data.get("skip") is not True:
                    with inspector.capture(directory, "main", source, account is not None):
                        reply = await profile.onboarding_reply(runtime)
                    name = profile.view(runtime)["fields"]["assistantName"]
                    choices = list(dict.fromkeys([name, "夸夸", "小满", "小舟"]))
                    timeline.add_exchange(
                        source, today(), "", reply, presentation={"choices": choices}
                    )
        del saved["WEB_PROFILE"]["greeting"]
        if account:
            account.save(saved)
        else:
            write_settings(saved)
        return JSONResponse(profile.view(runtime))


@router.head("/api/profile", include_in_schema=False)
@router.get("/api/profile")
@router.put("/api/profile")
@router.post("/api/onboarding/complete")
async def profile_settings(request: Request):
    account = request.state.account
    path = request.url.path
    config_lock = request.state.config_lock
    directory = request.state.directory
    async with config_lock:
        saved = account.load() if account else read_settings()
        saved.setdefault("WEB_PROFILE", {})
        runtime = web_settings(saved)
        if request.method == "GET":
            return JSONResponse(profile.view(runtime))
        if path == "/api/onboarding/complete":
            body = await request.json()
            profile.complete(runtime)
            if not saved["WEB_PROFILE"].get("subscriptions"):
                feeds.schedule(
                    directory,
                    isinstance(body, dict) and body.get("daily") is True,
                    "",
                    "",
                )
                saved.setdefault("WEB_PROFILE", {})["subscriptions"] = True
        else:
            data = await request.json()
            if not isinstance(data, dict):
                raise AssistantError("请求格式无效")
            profile.update(saved, data)
        if account:
            account.save(saved)
        else:
            write_settings(saved)
        return JSONResponse(profile.view(web_settings(saved)))
