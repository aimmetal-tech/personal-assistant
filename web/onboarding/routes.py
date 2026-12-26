from contextlib import (
    closing,
)

from fastapi import APIRouter, Request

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
from web.onboarding.dto import CompleteDTO, GreetingDTO, ProfileDTO, ProfileUpdateDTO

router = APIRouter(tags=["onboarding"])


@router.post("/api/onboarding/greeting", response_model=ProfileDTO)
async def greeting(request: Request, data: GreetingDTO):
    directory = request.state.directory
    account = request.state.account
    config_lock = request.state.config_lock
    lock = request.state.main_lock
    runtime_chat = request.app.state.chat
    async with lock, runtime_chat.slots, config_lock:
        saved = account.load() if account else read_settings()
        runtime = web_settings(saved)
        if not profile.view(runtime)["greeting"]:
            return profile.view(runtime)
        if not profile.view(runtime)["tested"]:
            raise AssistantError("请先完成识图测试")
        if not profile.view(runtime)["embeddingTested"]:
            raise AssistantError("请先配置并验证千问按量 Embedding Key")
        source = saved["WEB_PROFILE"]["greeting"]
        with closing(Timeline(directory)) as timeline:
            if timeline.receipt(source, "") is None and not data.skip:
                with inspector.capture(directory, "main", source, account is not None):
                    reply = await profile.onboarding_reply(runtime)
                name = profile.view(runtime)["fields"]["assistantName"]
                choices = list(dict.fromkeys([name, "夸夸", "小满", "小舟"]))
                timeline.add_exchange(source, today(), "", reply, presentation={"choices": choices})
        del saved["WEB_PROFILE"]["greeting"]
        if account:
            account.save(saved)
        else:
            write_settings(saved)
        return profile.view(runtime)


@router.head("/api/profile", include_in_schema=False)
@router.get("/api/profile", response_model=ProfileDTO)
async def profile_settings(request: Request):
    account = request.state.account
    async with request.state.config_lock:
        saved = account.load() if account else read_settings()
        return profile.view(web_settings(saved))


@router.put("/api/profile", response_model=ProfileDTO)
async def change_profile(request: Request, data: ProfileUpdateDTO):
    account = request.state.account
    async with request.state.config_lock:
        saved = account.load() if account else read_settings()
        profile.update(saved, data.model_dump(exclude_unset=True))
        if account:
            account.save(saved)
        else:
            write_settings(saved)
        return profile.view(web_settings(saved))


@router.post("/api/onboarding/complete", response_model=ProfileDTO)
async def complete(request: Request, data: CompleteDTO):
    account = request.state.account
    async with request.state.config_lock:
        saved = account.load() if account else read_settings()
        saved.setdefault("WEB_PROFILE", {})
        profile.complete(web_settings(saved))
        if not saved["WEB_PROFILE"].get("subscriptions"):
            feeds.schedule(request.state.directory, data.daily, "", "")
            saved["WEB_PROFILE"]["subscriptions"] = True
        if account:
            account.save(saved)
        else:
            write_settings(saved)
        return profile.view(web_settings(saved))
