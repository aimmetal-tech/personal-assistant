from contextlib import (
    closing,
)

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from assistant import AssistantError
from assistant.conversations.timeline import Conflict, Timeline, today
from assistant.documents import files
from assistant.inspection import traces as inspector
from assistant.memory.visibility import pending_forget_count

router = APIRouter(tags=["conversations"])


@router.head("/api/conversations", include_in_schema=False)
@router.get("/api/conversations")
@router.post("/api/conversations")
@router.patch("/api/conversations/{cid}")
@router.delete("/api/conversations/{cid}")
async def manage(request: Request):
    uid = request.state.uid
    directory = request.state.directory
    runtime_chat = request.app.state.chat
    titles = request.app.state.titles
    events = request.app.state.events
    cid = request.path_params.get("cid", "main")
    if request.method == "PATCH":
        data = await request.json()
        title = data.get("title") if isinstance(data, dict) else None
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 64:
            raise AssistantError("请输入 1 到 64 个字符的标题")
    with closing(Timeline(directory, cid)) as t:
        if request.method == "GET":
            return JSONResponse(events.conversations(uid, directory, t, runtime_chat, titles))
        if request.method == "POST":
            new_id = t.create_side()
            events.publish(directory, {"type": "sync"})
            return JSONResponse({"id": new_id})
        if cid == "main":
            raise Conflict("主对话不能删除或重命名")
        if request.method == "PATCH":
            t.rename(title.strip())
        else:
            if runtime_chat.busy(uid, cid) or runtime_chat.lock(uid, cid).locked():
                raise Conflict("对话正在处理中，请稍后再试")
            files.remove(directory, cid)
            inspector.clear(directory, cid)
            t.delete_side()
        events.publish(directory, {"type": "sync"})
        return JSONResponse({})


@router.head("/api/history", include_in_schema=False)
@router.get("/api/history")
async def read_history(request: Request):
    if request.method != "GET":
        raise AssistantError("请求格式无效")
    directory = request.state.directory
    uid = request.state.uid
    runtime_chat = request.app.state.chat

    def history(timeline):
        params = request.query_params
        cursors = {}
        for field in ("before", "after", "anchor"):
            value = params.get(field)
            if value is not None:
                if (
                    cursors
                    or not value.isascii()
                    or not value.isdecimal()
                    or len(value) > 19
                    or not 0 < int(value) < 2**63
                ):
                    raise AssistantError("无效的历史游标")
                cursors[field] = int(value)
        result = timeline.history(day=today(), **cursors)
        refs = {r["source"]: r["id"] for r in inspector.groups(directory, cid=timeline.cid)}
        if refs:
            for turn in result["turns"]:
                src = timeline.source_for(turn["seq"])
                if src in refs and turn["status"] == "done":
                    turn["trace_id"] = refs[src]
        result["pending"] = runtime_chat.busy(uid, timeline.cid)
        result["pending_forgets"] = pending_forget_count(directory)
        return JSONResponse(result)

    cid = request.query_params.get("conversation_id", "main")
    with closing(Timeline(directory, cid)) as timeline:
        if not runtime_chat.busy(uid, cid):
            timeline.recover()
        return history(timeline)
