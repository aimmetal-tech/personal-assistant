import asyncio
from contextlib import closing

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from assistant.graph import Assistant, valid_history
from assistant.mcp_server import connect
from assistant.memory import Memory
from assistant.tools import local_tools
from evals.timeline_probe import FixedReply

DAY = "2026-12-20"


class CalendarModel(FixedReply):
    def __init__(self, actions):
        self.actions = iter(actions)
        self.prompts = []

    async def ainvoke(self, messages):
        self.prompts.append(messages)
        action = next(self.actions)
        if action == "interrupt":
            raise TimeoutError("response lost")
        if action == "done":
            return await super().ainvoke(messages)
        name, args = action
        return AIMessage(
            "",
            tool_calls=[{"name": name, "args": args, "id": "calendar-call"}],
            usage_metadata={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
        )


CREATE = ("calendar_create", {"title": "算法复习", "day": DAY, "start": "09:00", "minutes": 60})


async def test_interruption_and_two_callers(tmp_path, embeddings):
    path = tmp_path / "tools.sqlite"
    model = CalendarModel(
        [
            CREATE,
            "interrupt",
            ("calendar_update", {"event_id": 1, "minutes": 90}),
            "done",
            ("calendar_update", {"event_id": 1, "minutes": 45}),
            "done",
        ]
    )
    async with local_tools(path) as tools, AsyncSqliteSaver.from_conn_string(":memory:") as cp:
        with closing(Memory(":memory:", embeddings)) as memory, closing(connect(path)) as db:
            app = Assistant(model, memory, tools, cp)
            with pytest.raises(TimeoutError):
                await app.turn("查询日程", "web:main", DAY, source="first")
            assert db.execute("SELECT minutes FROM events").fetchone()[0] == 60
            await asyncio.gather(
                *(
                    app.turn(f"把这条日程改成{n}分钟", "web:main", DAY, source=str(n))
                    for n in (90, 45)
                )
            )
            assert [tuple(r) for r in db.execute("select id,minutes from events")] == [(1, 45)]
            assert db.execute("select count(*) from operations").fetchone()[0] == 3
            assert "90分钟" in str(model.prompts[-1])
            state = (await app.graph.aget_state({"configurable": {"thread_id": "web:main"}})).values
            clean = valid_history(state["messages"], state["dependencies"], {"first"})
            assert all(m.id != "first" for m in clean)
            assert [m.id for m in clean if m.type == "human"] == ["90", "45"]
