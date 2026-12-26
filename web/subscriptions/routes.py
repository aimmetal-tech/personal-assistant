from contextlib import (
    closing,
)

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from assistant import AssistantError
from assistant.conversations.timeline import Timeline
from assistant.models.settings import (
    read_settings,
    write_settings,
)
from assistant.subscriptions import catalog as feeds
from assistant.subscriptions import delivery

router = APIRouter(tags=["subscriptions"])


@router.head("/api/subscriptions", include_in_schema=False)
@router.get("/api/subscriptions")
@router.post("/api/subscriptions")
@router.put("/api/subscriptions")
@router.patch("/api/subscriptions")
@router.post("/api/subscriptions/digest")
async def manage(request: Request):
    path = request.url.path
    uid = request.state.uid
    account = request.state.account
    directory = request.state.directory
    config_lock = request.state.config_lock
    if path.endswith("/digest"):
        return JSONResponse({"sent": await request.app.state.digests.run(uid, {}, True)})
    if request.method != "GET":
        data = await request.json()
        if not isinstance(data, dict):
            raise AssistantError("请求格式无效")
    with closing(Timeline(directory)) as timeline:
        if request.method == "POST":
            source = data.get("source")
            if not isinstance(source, str):
                raise AssistantError("请选择信息源")
            await feeds.subscribe(directory, source)
        elif request.method == "PATCH":
            enabled = data.get("enabled")
            if (
                type(enabled) != int
                or enabled not in (-1, 0, 1)
                or not isinstance(data.get("id"), str)
            ):
                raise AssistantError("订阅参数无效")
            feeds.change(directory, data["id"], enabled)
        elif request.method == "PUT":
            async with config_lock:
                saved = account.load() if account else read_settings()
                feeds.schedule(directory, data.get("enabled"), data.get("fixed"), data.get("focus"))
                saved.setdefault("WEB_PROFILE", {})["subscriptions"] = True
                if account:
                    account.save(saved)
                else:
                    write_settings(saved)
        return JSONResponse(delivery.settings(timeline))
