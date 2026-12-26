from contextlib import (
    closing,
)

from fastapi import APIRouter, Request

from assistant import AssistantError
from assistant.conversations.timeline import Timeline
from assistant.models.settings import (
    read_settings,
    write_settings,
)
from assistant.subscriptions import catalog as feeds
from assistant.subscriptions import delivery
from web.subscriptions.dto import (
    ChangeSubscriptionDTO,
    DigestResultDTO,
    ScheduleDTO,
    SubscribeDTO,
    SubscriptionsDTO,
)

router = APIRouter(prefix="/api/subscriptions", tags=["subscriptions"])


@router.post("/digest", response_model=DigestResultDTO)
async def digest(request: Request):
    return {"sent": await request.app.state.digests.run(request.state.uid, {}, True)}


@router.head("", include_in_schema=False)
@router.get("", response_model=SubscriptionsDTO)
async def subscriptions(request: Request):
    with closing(Timeline(request.state.directory)) as timeline:
        return delivery.settings(timeline)


@router.post("", response_model=SubscriptionsDTO)
async def subscribe(request: Request, data: SubscribeDTO):
    with closing(Timeline(request.state.directory)) as timeline:
        await feeds.subscribe(request.state.directory, data.source)
        return delivery.settings(timeline)


@router.patch("", response_model=SubscriptionsDTO)
async def change(request: Request, data: ChangeSubscriptionDTO):
    with closing(Timeline(request.state.directory)) as timeline:
        if data.enabled not in (-1, 0, 1):
            raise AssistantError("订阅参数无效")
        feeds.change(request.state.directory, data.id, data.enabled)
        return delivery.settings(timeline)


@router.put("", response_model=SubscriptionsDTO)
async def schedule(request: Request, data: ScheduleDTO):
    account = request.state.account
    with closing(Timeline(request.state.directory)) as timeline:
        async with request.state.config_lock:
            saved = account.load() if account else read_settings()
            feeds.schedule(request.state.directory, data.enabled, data.fixed, data.focus)
            saved.setdefault("WEB_PROFILE", {})["subscriptions"] = True
            if account:
                account.save(saved)
            else:
                write_settings(saved)
        return delivery.settings(timeline)
