import json
from uuid import uuid4

import pytest
from langchain_core.tools import ToolException

from assistant.mcp_server.client import local_tools


async def call(tools, name, **kwargs):
    result = await tools[name].ainvoke(kwargs)
    return json.loads(result[0]["text"])


async def test_mcp_preserves_account_directories_with_sqlite_suffix(tmp_path):
    users = tmp_path / "users"
    first, second = (users / f"{uuid4().hex}.sqlite" for _ in range(2))
    async with local_tools(first) as tools:
        await call(tools, "todo_create", title="first", operation_id="add")
    async with local_tools(second) as tools:
        assert (await call(tools, "todo_list"))["todos"] == []


async def test_tools_survive_reconnection(tmp_path):
    db = tmp_path
    data = {
        "title": "算法",
        "day": "2026-12-20",
        "start": "09:00",
        "minutes": 60,
        "operation_id": "add",
    }
    async with local_tools(db) as tools:
        assert len(tools) == 9
        event = await call(tools, "calendar_create", **data)
        assert await call(tools, "calendar_create", **data) == event
        with pytest.raises(ToolException, match="不一致"):
            await call(tools, "calendar_create", **(data | {"title": "another"}))
        for invalid in (
            {"event_id": True, "minutes": 1},
            {"event_id": 1, "minutes": True},
            {"event_id": 1},
        ):
            with pytest.raises(ToolException):
                await call(tools, "calendar_update", **invalid, operation_id="update")
        assert (await call(tools, "calendar_list", day=data["day"]))["events"] == [event]
        updated = await call(
            tools, "calendar_update", event_id=event["id"], minutes=90, operation_id="update"
        )
        assert updated == event | {"minutes": 90}
        with pytest.raises(ToolException, match="冲突"):
            await call(
                tools, "calendar_create", **(data | {"operation_id": "overlap", "start": "10:00"})
            )
        todo = await call(
            tools, "todo_create", title="复盘", event_id=event["id"], operation_id="todo"
        )
        saved = await call(tools, "note_save", title="树", body="练习遍历", operation_id="note")
    async with local_tools(db) as tools:
        assert (await call(tools, "calendar_list", day=data["day"]))["events"] == [updated]
        assert (await call(tools, "todo_list"))["todos"] == [todo]
        assert (await call(tools, "todo_complete", todo_id=todo["id"], operation_id="done"))[
            "done"
        ] == 1
        assert (await call(tools, "note_search", query="遍历"))["notes"][0]["id"] == saved["id"]
        assert (await call(tools, "note_get", note_id=saved["id"]))["body"] == "练习遍历"
