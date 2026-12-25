"""Resolve UI locations against this account's timeline, never against client-supplied text."""

import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from assistant import AssistantError
from assistant.context.messages import dump
from assistant.conversations.history import linked_file
from assistant.conversations.presentation import digest_ref, file_ref

Index = Annotated[int, Field(gt=0, le=2**63 - 1)]


class Location(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    seq: Index
    role: Literal["user", "assistant"]


class Preview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    file_id: str = Field(min_length=1, max_length=64)
    version: Index
    page: Index | None = None
    sheet: Index | None = None
    start: Index | None = None
    col: Index | None = None


class PageContext(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    visible_messages: list[Location] = Field(default_factory=list, max_length=32)
    last_preview: Preview | None = None
    quoted_message: Location | None = None
    activity: str = Field(default="", max_length=16)
    sidebar: bool = False
    at_latest: bool = True
    welcome: bool = False
    naming: bool = False
    shortcuts: bool = False

    @classmethod
    def parse(cls, data):
        try:
            return cls.model_validate(data)
        except ValidationError as error:
            raise AssistantError("页面位置无效，请刷新页面") from error


def locate(t, location, invalid):
    row = t.db.execute(
        """SELECT * FROM web_turns WHERE conversation=? AND seq=? AND status='done'""",
        (t.cid, location.seq),
    ).fetchone()
    if not row or row["source"] in invalid or (location.role == "user" and not row["request"]):
        return None
    blocked_att = getattr(t, "redacted_attachments", set()) | getattr(
        t, "pending_attachments", set()
    )
    if blocked_att:
        try:
            if any(f.get("id") in blocked_att for f in json.loads(row["attachments"] or "[]")):
                return None
        except ValueError:
            pass
    return row


def describe(t, location, row, outputs):
    user = location.role == "user"
    msg = t.db.execute(
        "SELECT id FROM web_messages WHERE source=? AND role=? ORDER BY position DESC LIMIT 1",
        (row["source"], "human" if user else "ai"),
    ).fetchone()
    ref = {**location.model_dump(), "message_id": msg["id"], "date": row["day"]}
    if row["source"].startswith("digest:"):
        ref.update(digest_ref(row, msg["id"]))
    else:
        ref.update(tool_name="history_read", excerpt=row["request" if user else "reply"][:80])
        cards = json.loads(row["attachments"]) if user else outputs.get(row["source"], [])
        if cards:
            ref["files"] = [file_ref(f, location.role) for f in cards]
    if row["source"] in t.changed:
        ref["changed"] = True
    return ref


def preview_ref(t, preview):
    links = set()
    try:
        row = linked_file(t, preview.file_id, links)
    except AssistantError:
        return {"available": False}
    if preview.version != row["version"]:
        return {"available": False}
    args = preview.model_dump(exclude_none=True)
    if row["kind"] == "image":
        if preview.page or preview.sheet:
            return {"available": False}
        args = {"file_id": row["id"]}
        tool = "attachment_view"
    elif (preview.page and not preview.sheet) or (
        row["kind"] == "xlsx"
        and preview.sheet
        and preview.start
        and preview.col
        and not preview.page
    ):
        tool = "preview_read"
    else:
        return {"available": False}
    t.links.update(links)
    return {"name": row["name"], "tool_name": tool, "arguments": args}


def snapshot(t, invalid, outputs):
    page = t.page_context
    actions = ["发送消息", "添加附件", "查看助理简介", "切换主题", "选择模型"]
    if page.sidebar:
        actions += ["收起侧栏", "设置", "切换对话"]
    else:
        actions.append("打开侧栏")
    if page.shortcuts:
        actions += ["今日日程", "待办事项", "查找笔记"]
    if page.naming:
        actions += ["选择名字", "自己取名"]
    if not page.at_latest:
        actions.append("回到最新")
    first_turn = t.db.execute(
        "SELECT source FROM web_turns WHERE conversation=? ORDER BY seq ASC LIMIT 1",
        (t.cid,),
    ).fetchone()
    blocked_titles = getattr(t, "redacted_titles", set()) | getattr(t, "pending_titles", set())
    title_hidden = t.cid in blocked_titles or (first_turn is not None and first_turn[0] in invalid)
    result = {
        "conversation_id": t.cid,
        "title": None if title_hidden else t.page_title,
        "activity": page.activity,
        "at_latest": page.at_latest,
        "available_actions": actions,
    }
    if page.quoted_message:
        row = locate(t, page.quoted_message, invalid)
        if row:
            result["quoted_message"] = describe(t, page.quoted_message, row, outputs)
            t.links.add(row["source"])
    if page.welcome:
        result["welcome"] = "今天想做些什么？"
    if page.last_preview:
        result["last_preview"] = preview_ref(t, page.last_preview)
    visible = []
    sources = set()
    for location in dict.fromkeys(page.visible_messages):
        if location == page.quoted_message:
            continue
        row = locate(t, location, invalid)
        if row:
            ref = describe(t, location, row, outputs)
            if row["seq"] <= t.through or not page.at_latest:
                sources.add(row["source"])
            else:
                # The active window already carries this text. Don't make every new
                # reply transitively dependent on every previous page at the tail.
                ref = {
                    k: v
                    for k, v in ref.items()
                    if k in ("role", "message_id", "seq", "tool_name", "type")
                }
            visible.append(ref)
            if (
                row["attachments"] != "[]" or outputs.get(row["source"])
            ) and "预览文件" not in actions:
                actions += ["预览文件", "下载文件"]
    if len(dump(visible)) > 2600:
        visible = [
            {
                key: v
                for key, v in ref.items()
                if key in ("role", "message_id", "type", "tool_name", "seq")
            }
            for ref in visible
        ]
    else:
        t.links.update(sources)
    result["visible_messages"] = visible
    return result
