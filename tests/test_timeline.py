import asyncio
from contextlib import closing

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from assistant.graph import Assistant, valid_history
from assistant.mcp_server import connect
from assistant.memory import Memory
from assistant.timeline import Conflict, Timeline, exclusive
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


def test_exclusive_writer_and_pagination(tmp_path):
    with exclusive(tmp_path, "web"):
        with pytest.raises(ValueError, match="已在"), exclusive(tmp_path, "web"):
            pytest.fail()
        with exclusive(tmp_path, "memory"):
            pass
    with exclusive(tmp_path, "web"), closing(Timeline(tmp_path)) as timeline:
        with timeline.db:
            timeline.db.executemany(
                "INSERT INTO web_turns(source,request,reply,status,day,updated) VALUES(?,?,?,'done',?,0)",
                [(str(i), "test", "done", DAY) for i in range(103)],
            )
        page = timeline.history()
        assert [t["seq"] for t in page["turns"]] == list(range(54, 104))
        assert timeline.history(page["next_before"])["turns"][0]["seq"] == 4
        assert timeline.history(4)["next_before"] is None


async def test_web_turn_replay_and_interrupted_write(tmp_path, embeddings):
    path = tmp_path / "tools.sqlite"
    model = CalendarModel(
        [CREATE, CREATE, "interrupt", ("calendar_update", {"event_id": 1, "minutes": 90}), "done"]
    )
    async with local_tools(path) as tools:
        with closing(Memory(tmp_path / "memory.sqlite", embeddings)) as memory:
            with closing(Timeline(tmp_path)) as tl:
                app = Assistant(model, memory, tools, None, timeline=tl)
                with pytest.raises(TimeoutError):
                    await app.turn("查询日程", "web:main", DAY, source="a")
                assert tl.history()["turns"][0]["reply"].count("calendar_create #1") == 1
                with pytest.raises(Conflict):
                    await app.turn("查询日程", "web:main", DAY, source="a")
            with closing(Timeline(tmp_path)) as tl:
                app = Assistant(model, memory, tools, None, timeline=tl)
                text = "把这条日程改成90分钟"
                result = await app.turn(text, "web:main", DAY, source="b")
                assert "算法复习" in model.prompts[-1][0].text
                assert await app.turn(text, "web:main", DAY, source="b") == result
                assert app.trace["replayed"] and not app.trace["calls"]
                with pytest.raises(Conflict):
                    await app.turn("查询日程", "web:main", DAY, source="b")
                assert len(tl.history()["turns"]) == 2
                with closing(connect(path)) as db:
                    assert db.execute("select count(*) from operations").fetchone()[0] == 2
                    assert db.execute("select minutes from events").fetchone()[0] == 90
                tl.begin("crash", "查询日程", DAY)
                with pytest.raises(Conflict):
                    tl.receipt("crash", "查询日程")
            with closing(Timeline(tmp_path)) as tl:
                tl.recover()
                assert tl.history()["turns"][-1]["status"] == "interrupted"
