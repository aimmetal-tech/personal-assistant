from contextlib import (
    closing,
)

from fastapi import APIRouter, Request

from assistant import AssistantError
from assistant.conversations.timeline import Conflict, Timeline, today
from assistant.documents import files
from assistant.inspection import traces as inspector
from assistant.memory.visibility import pending_forget_count
from web.conversations.dto import ConversationDTO, ConversationIdDTO, HistoryDTO, RenameDTO

router = APIRouter(tags=["conversations"])


@router.head("/api/conversations", include_in_schema=False)
@router.get("/api/conversations", response_model=list[ConversationDTO])
async def conversations(request: Request):
    state = request.app.state
    directory = request.state.directory
    with closing(Timeline(directory)) as timeline:
        return state.events.conversations(
            request.state.uid, directory, timeline, state.chat, state.titles
        )


@router.post("/api/conversations", response_model=ConversationIdDTO)
async def new_conversation(request: Request):
    directory = request.state.directory
    with closing(Timeline(directory)) as t:
        new_id = t.create_side()
        request.app.state.events.publish(directory, {"type": "sync"})
        return {"id": new_id}


@router.patch("/api/conversations/{cid}", response_model=dict[str, bool])
async def rename(request: Request, cid: str, data: RenameDTO):
    directory = request.state.directory
    title = data.title.strip()
    if not 1 <= len(title) <= 64:
        raise AssistantError("请输入 1 到 64 个字符的标题")
    with closing(Timeline(directory, cid)) as t:
        if cid == "main":
            raise Conflict("主对话不能删除或重命名")
        t.rename(title)
        request.app.state.events.publish(directory, {"type": "sync"})
        return {}


@router.delete("/api/conversations/{cid}", response_model=dict[str, bool])
async def remove(request: Request, cid: str):
    directory = request.state.directory
    uid = request.state.uid
    runtime = request.app.state.chat
    with closing(Timeline(directory, cid)) as t:
        if cid == "main":
            raise Conflict("主对话不能删除或重命名")
        if runtime.busy(uid, cid) or runtime.lock(uid, cid).locked():
            raise Conflict("对话正在处理中，请稍后再试")
        files.remove(directory, cid)
        inspector.clear(directory, cid)
        t.delete_side()
        request.app.state.events.publish(directory, {"type": "sync"})
        return {}


@router.head("/api/history", include_in_schema=False)
@router.get("/api/history", response_model=HistoryDTO, response_model_exclude_unset=True)
async def read_history(
    request: Request,
    conversation_id: str = "main",
    before: str | None = None,
    after: str | None = None,
    anchor: str | None = None,
):
    if request.method != "GET":
        raise AssistantError("请求格式无效")
    directory = request.state.directory
    uid = request.state.uid
    runtime = request.app.state.chat
    with closing(Timeline(directory, conversation_id)) as timeline:
        if not runtime.busy(uid, conversation_id):
            timeline.recover()
        cursors = {}
        for field, value in (("before", before), ("after", after), ("anchor", anchor)):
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
        result["pending"] = runtime.busy(uid, timeline.cid)
        result["pending_forgets"] = pending_forget_count(directory)
        return result
