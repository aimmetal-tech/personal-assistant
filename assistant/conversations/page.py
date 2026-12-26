"""Resolve UI locations against this account's timeline, never against client-supplied text."""

import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from assistant import AssistantError
from assistant.context.messages import dump
from assistant.conversations import dao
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
    row = dao.by_seq(t.root, t.cid, location.seq)
    return _visible(t, row, location, invalid)


def _visible(t, row, location, invalid):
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


def resolve_references(t, db, rows, groups, invalid, outputs):
    """Resolve the whole restore against one validated window, including page locations."""
    quotes = {}
    for row in rows:
        if row["source"] in invalid or row["presentation"] == "{}":
            continue
        if quoted := json.loads(row["presentation"]).get("quote"):
            quotes[row["seq"]] = Location.model_validate(quoted)
    locations = set(quotes.values())
    if page := t.page_context:
        locations.update(page.visible_messages)
        if page.quoted_message:
            locations.add(page.quoted_message)

    missing = {loc.seq for loc in locations}
    targets = {}
    for row in rows:
        if row["seq"] not in missing:
            continue
        missing.remove(row["seq"])
        # Messages are in position order. The last AI message follows any tool calls.
        ids = {m["role"]: m["id"] for m in groups[row["source"]]}
        targets[row["seq"]] = (row, ids.get("human"), ids.get("ai"))
    if missing:
        for row in dao.referenced_turns(db, t.cid, missing):
            targets[row["seq"]] = (row, row["user_id"], row["assistant_id"])
    refs = {}
    for location in locations:
        if location.seq in targets:
            row, user_id, assistant_id = targets[location.seq]
            if _visible(t, row, location, invalid):
                mid = user_id if location.role == "user" else assistant_id
                refs[location] = row, describe(t, location, row, outputs, mid)
    return quotes, refs


def describe(t, location, row, outputs, mid):
    user = location.role == "user"
    ref = {**location.model_dump(), "message_id": mid, "date": row["day"]}
    if row["source"].startswith("digest:"):
        ref.update(digest_ref(row, mid))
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
        row = t.linked_file(preview.file_id, links)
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


def snapshot(t, invalid, outputs, refs, first_turn):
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
    blocked_titles = getattr(t, "redacted_titles", set()) | getattr(t, "pending_titles", set())
    title_hidden = t.cid in blocked_titles or (first_turn is not None and first_turn in invalid)
    result = {
        "conversation_id": t.cid,
        "title": None if title_hidden else t.page_title,
        "activity": page.activity,
        "at_latest": page.at_latest,
        "available_actions": actions,
    }
    if page.quoted_message in refs:
        row, result["quoted_message"] = refs[page.quoted_message]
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
        if location in refs:
            row, ref = refs[location]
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
