import httpx
from langchain_core.messages import AIMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from assistant.graph import Assistant
from assistant.memory import Memory
from assistant.tools import local_tools


class ScriptedModel:
    def __init__(self, answers):
        self.answers = iter(answers)

    def bind_tools(self, specs, **options):
        assert all("operation_id" not in t["input_schema"]["properties"] for t in specs)
        return self

    async def ainvoke(self, messages):
        item = next(self.answers)
        if isinstance(item, tuple):
            name, args = item
            item = AIMessage(
                "", tool_calls=[{"id": "one", "name": name, "args": args, "type": "tool_call"}]
            )
        else:
            item = AIMessage(item)
        item.usage_metadata = {"input_tokens": 42, "output_tokens": 4, "total_tokens": 46}
        return item


async def test_graph_resumes_and_replays_only_once(tmp_path):
    create = (
        "calendar_create",
        {"title": "复习", "day": "2026-12-23", "start": "09:00", "minutes": 60},
    )
    answers = [
        create,
        create,
        "完成",
        ("calendar_update", {"event_id": 1, "minutes": 90}),
        ("todo_create", {"title": "复盘"}),
        ("todo_create", {"title": "复盘", "event_id": None}),
        "完成",
    ]
    model = ScriptedModel(answers)
    db = tmp_path / "tools.sqlite"
    async with local_tools(db) as tools, httpx.AsyncClient() as client:
        store = Memory(tmp_path / "memory.sqlite", client)
        for text in ("创建复习日程", "修改为90分钟"):
            async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "state.sqlite")) as cp:
                app = Assistant(model, store, tools, cp, variant="A")
                assert await app.turn(text, "main", "2026-12-22") == "完成"
                assert all(t["ok"] for t in app.trace["tools"])
                snapshot = await app.graph.aget_state({"configurable": {"thread_id": "main"}})
        assert len(snapshot.values["messages"]) == 14
        assert [x["id"] for x in app.trace["tools"] if x["name"] == "todo_create"] == [1, 1]
        assert snapshot.values["active"]["calendar"]["minutes"] == 90
        store.close()
