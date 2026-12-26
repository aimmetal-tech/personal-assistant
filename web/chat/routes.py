import time
from contextlib import (
    closing,
    nullcontext,
)
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from assistant import AssistantError
from assistant.agent.graph import assistant
from assistant.conversations.page import PageContext
from assistant.conversations.timeline import Conflict, Timeline, today
from assistant.documents import files
from assistant.inspection import traces as inspector
from assistant.memory.visibility import pending_forget_count
from assistant.models.errors import SERVICE_ERRORS, error_message
from assistant.models.settings import (
    read_settings,
    service,
    web_settings,
    write_settings,
)
from web.accounts import account as account_config
from web.onboarding import profile

router = APIRouter(tags=["chat"])


async def chat(timeline, source, text, settings, account=None):
    reply = timeline.receipt(source, text)
    if reply is None:
        day = today()
        if not settings.get("LLM_API_KEY"):
            raise AssistantError("请先配置大模型")
        if not profile.view(settings)["embeddingTested"]:
            raise AssistantError("请先在设置中配置并验证千问按量 Embedding Key")
        async with assistant(
            account.root if account else account_config.PROFILE,
            settings=settings,
            timeline=timeline,
            allow_migration=True,
        ) as app:
            try:
                reply = await app.turn(text, f"web:{timeline.cid}", day, source=source)
            except Conflict:
                raise
            except SERVICE_ERRORS as error:
                message = error_message(error)
                done = list(
                    dict.fromkeys(
                        f"{t['name']} #{t['id']}"
                        for t in app.trace["tools"]
                        if t["ok"] and "id" in t
                    )
                )
                if done:
                    message += "。已确认写入 " + "、".join(done) + "，请只补未完成的步骤。"
                return JSONResponse({"error": message}, status_code=400)
    seq = timeline.sequence_for(source)
    pending_cnt = pending_forget_count(timeline.root)
    if source in timeline.revoked():
        msg = (
            "已撤销相关记忆，但部分可疑历史记录待核验，服务恢复后将自动继续，期间助理不会引用。"
            if pending_cnt > 0
            else "已处理遗忘请求。"
        )
        return JSONResponse(
            {
                "reply": msg,
                "seq": seq,
                "forgotten": True,
                "forget_pending": pending_cnt > 0,
            }
        )
    body = {"reply": reply, "seq": seq}
    if pending_cnt > 0:
        body["forget_pending"] = True
    return JSONResponse(body)


@router.post("/api/chat")
async def send(request: Request):
    directory = request.state.directory
    account = request.state.account
    uid = request.state.uid
    accounts = request.app.state.requests
    runtime_chat = request.app.state.chat
    config_lock = request.state.config_lock
    events = request.app.state.events
    titles = request.app.state.titles
    data = await request.json()
    if not isinstance(data, dict):
        raise AssistantError("请求格式无效")
    if "thread" in data:
        raise AssistantError("网页已更新，请刷新页面")
    ids = data.get("attachments", [])
    if (
        not isinstance(ids, list)
        or len(ids) > 5
        or not all(isinstance(i, str) for i in ids)
        or len(set(ids)) != len(ids)
    ):
        raise AssistantError("每次最多上传五个不同附件")
    text = data.get("text")
    if ids and isinstance(text, str) and not text.strip():
        text = "请查看附件"
    if not isinstance(text, str) or not text.strip():
        raise AssistantError("请填写消息")
    key = data.get("request_id")
    if not isinstance(key, str):
        raise AssistantError("缺少请求 ID")
    try:
        source = "web:" + str(UUID(key))
    except ValueError:
        raise AssistantError("请求 ID 无效") from None
    if (uid, source) in runtime_chat.pending:
        return JSONResponse({"error": "消息正在处理", "pending": True}, status_code=409)
    cid = data.get("conversation_id", "main")
    if not isinstance(cid, str):
        raise AssistantError("对话 ID 无效")
    if uid in accounts.changing:
        raise Conflict("正在切换嵌入模型，请稍后再试")
    lock = runtime_chat.lock(uid, cid)
    sent_at = time.time()
    runtime_chat.pending[uid, source] = cid, None
    events.publish(directory, {"type": "sync", "history": cid})
    try:
        async with lock, runtime_chat.slots:
            settings = account.runtime() if account else web_settings(read_settings())
            with (
                runtime_chat.writer(directory) if account else nullcontext(),
                closing(Timeline(directory, cid)) as timeline,
                inspector.capture(directory, cid, source, account is not None),
            ):
                timeline.sent_at = sent_at
                runtime_chat.pending[uid, source] = cid, timeline
                timeline.on_activity = lambda phase: events.publish(
                    directory, {"type": "phase", "id": cid, "activity": phase}
                )
                timeline.on_activity(timeline.activity)
                timeline.recover()
                timeline.on_first = lambda text: titles.schedule(directory, cid, settings, text)
                if (
                    service("LLM", saved=settings).get("LLM_API_KEY")
                    and not profile.view(settings)["tested"]
                ):
                    raise AssistantError("请先在设置中完成识图测试")
                if not profile.view(settings)["embeddingTested"]:
                    raise AssistantError("请先在设置中配置并验证千问按量 Embedding Key")
                timeline.attachments = [files.get(directory, cid, i) for i in ids]
                if "page_context" in data:
                    timeline.page_context = PageContext.parse(data["page_context"])
                opening = None if ids or timeline.quote else timeline.opening()
                if (
                    "naming" in data
                    and not opening
                    and timeline.receipt(source, text.strip()) is None
                ):
                    raise Conflict("这条命名邀请已结束，请刷新页面")
                if opening and timeline.receipt(source, text.strip()) is None:
                    if "naming" in data:
                        if data["naming"] != opening["seq"]:
                            raise Conflict("命名邀请已更新，请刷新页面")
                        name = text.strip()
                        if len(name) > profile.LIMITS["assistantName"] or "\n" in name:
                            raise AssistantError("请输入不超过 24 个字符的单行名字")
                    else:
                        name = await profile.chosen_name(settings, opening["reply"], text.strip())
                    if name:
                        timeline.set_activity("naming")
                        reply = await profile.onboarding_reply(
                            settings, opening=opening["reply"], name=name
                        )
                        async with config_lock:
                            current = account.load() if account else read_settings()
                            current["WEB_PROFILE"]["fields"]["assistantName"] = name
                            if account:
                                account.save(current)
                            else:
                                write_settings(current)
                        seq = timeline.add_exchange(source, today(), text.strip(), reply)
                        return JSONResponse(
                            {
                                "reply": reply,
                                "seq": seq,
                                "profile": profile.view(web_settings(current)),
                            }
                        )
                return await chat(timeline, source, text.strip(), settings, account)
    finally:
        del runtime_chat.pending[uid, source]
        events.publish(directory, {"type": "sync", "history": cid})


@router.head("/api/events", include_in_schema=False)
@router.get("/api/events")
async def stream(request: Request):
    uid = request.state.uid
    directory = request.state.directory
    events = request.app.state.events
    return StreamingResponse(
        events.events(request, uid, directory),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"},
    )
