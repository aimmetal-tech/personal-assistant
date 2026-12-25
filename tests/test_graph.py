from contextlib import closing

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from assistant.agent.graph import Assistant
from assistant.mcp_server.client import local_tools
from assistant.mcp_server.server import connect
from assistant.memory.facts import Fact, Memory


class ScriptedModel:
    def __init__(self, answers):
        self.explicit = bool(
            answers and isinstance(answers[0], tuple) and answers[0][0] == "record_facts"
        )
        self.answers = iter(answers)

    def bind_tools(self, specs, **options):
        assert all("operation_id" not in t["input_schema"]["properties"] for t in specs)
        return self

    async def ainvoke(self, messages):
        if "负责提取" in messages[0].text and not self.explicit:
            return AIMessage(
                "",
                tool_calls=[
                    {
                        "name": "record_facts",
                        "id": "m",
                        "args": {"facts": [], "clarify": "", "task_only": True},
                    }
                ],
                usage_metadata={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
            )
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


async def test_graph_resumes_and_replays_only_once(tmp_path, embeddings):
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
    async with local_tools(db) as tools:
        store = Memory(tmp_path / "memory.sqlite", embeddings)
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


async def test_trace_keeps_successful_write_before_model_error(tmp_path, embeddings):
    class Interrupted(ScriptedModel):
        async def ainvoke(self, messages):
            if messages[-1].type == "tool":
                raise ValueError("模型中断")
            return await super().ainvoke(messages)

    async with local_tools(tmp_path / "tools.sqlite") as tools:
        store = Memory(":memory:", embeddings)
        model = Interrupted([("todo_create", {"title": "整理"})])
        app = Assistant(model, store, tools, InMemorySaver(), variant="A")
        with pytest.raises(ValueError, match="模型中断"):
            await app.turn("建待办", "case", "2026-12-22")
        assert [c["stage"] for c in app.trace["calls"]] == ["decision"]
        assert app.trace["tools"][0]["id"] == 1
        assert app.trace["elapsed"] >= app.trace["tools"][0]["elapsed"]
        assert not app.trace["embeddings"]
        store.close()


async def test_resume_after_failed_todo_keeps_the_original_event(tmp_path, embeddings):
    class ResumeModel(ScriptedModel):
        async def ainvoke(self, messages):
            if messages[-1].type == "human":
                assert '"calendar":{"id":1' in messages[0].text
                assert any(m.type == "tool" and m.status == "error" for m in messages)
            return await super().ainvoke(messages)

    database = tmp_path / "tools.sqlite"
    checkpoint = str(tmp_path / "state.sqlite")
    create = (
        "calendar_create",
        {"title": "小组讨论", "day": "2026-12-23", "start": "15:20", "minutes": 60},
    )
    invalid = ("todo_create", {"title": "复盘", "event_id": 999})
    valid = ("todo_create", {"title": "复盘", "event_id": 1})
    with closing(Memory(":memory:", embeddings)) as memory:
        async with (
            local_tools(database) as tools,
            AsyncSqliteSaver.from_conn_string(checkpoint) as cp,
        ):
            model = ScriptedModel([create, invalid, "日程已建，待办失败"])
            app = Assistant(model, memory, tools, cp, variant="A")
            await app.turn("安排讨论并建复盘待办", "main", "2026-12-22")
            assert [t["ok"] for t in app.trace["tools"]] == [True, False]
        with closing(connect(database)) as db:
            assert db.execute("SELECT COUNT(*) FROM todos").fetchone()[0] == 0
            assert db.execute("SELECT COUNT(*) FROM operations").fetchone()[0] == 1
        async with (
            local_tools(database) as tools,
            AsyncSqliteSaver.from_conn_string(checkpoint) as cp,
        ):
            model = ResumeModel([valid, "已补待办"])
            app = Assistant(model, memory, tools, cp, variant="A")
            await app.turn("只补未完成的待办", "main", "2026-12-22")
            assert [t["name"] for t in app.trace["tools"]] == ["todo_create"]
            assert app.trace["tools"][0]["ok"]
    with closing(connect(database)) as db:
        assert [r["id"] for r in db.execute("SELECT * FROM events")] == [1]
        assert [r["event_id"] for r in db.execute("SELECT * FROM todos")] == [1]
        assert db.execute("SELECT COUNT(*) FROM operations").fetchone()[0] == 2


async def test_one_off_change_keeps_original_preference_and_recall(tmp_path, embeddings):
    model = ScriptedModel(
        [
            ("calendar_update", {"event_id": 1, "start": "20:00"}),
            "已改期",
            ("calendar_list", {"day": "2026-12-23"}),
            "晚上八点练琴",
        ]
    )
    async with local_tools(tmp_path / "tools.sqlite") as tools:
        await tools["calendar_create"].ainvoke(
            {
                "title": "练琴",
                "day": "2026-12-23",
                "start": "07:00",
                "minutes": 30,
                "operation_id": "seed",
            }
        )
        store = Memory(":memory:", embeddings)
        fact = Fact(
            action="add",
            key="练琴时间",
            scope="通用",
            value="早上七点",
            evidence="早上七点",
            labels=[],
        )
        await store.apply("original", "早上七点练琴", [fact])
        app = Assistant(model, store, tools, InMemorySaver())
        await app.turn("这次临时改到晚上八点，默认时间不变。", "first", "2026-12-22")
        assert app.trace["tools"][0]["ok"]
        await app.turn("请查一下明天的日程。", "second", "2026-12-22")
        assert [c["stage"] for c in app.usage.calls] == ["extract", "decision", "decision"] * 2
        assert app.trace["contexts"][0]["selected"] == [1]
        assert [(r["source"], r["value"]) for r in store.active().values()] == [
            ("original", "早上七点")
        ]
        store.close()


async def test_replay_after_restart_uses_receipt_without_resending_revoked_data(
    tmp_path, embeddings
):
    path = str(tmp_path / "state.sqlite")
    store = Memory(tmp_path / "memory.sqlite", embeddings)
    pref = Fact(
        action="add", key="课程时间", scope="通用", value="上午", evidence="上午", labels=[]
    )
    await store.apply("pref", "我喜欢上午上课", [pref])
    request = "查一下明天的日程"
    async with local_tools(tmp_path / "tools.sqlite") as tools:
        async with AsyncSqliteSaver.from_conn_string(path) as cp:
            app = Assistant(ScriptedModel(["明天上午有课"]), store, tools, cp)
            assert await app.turn(request, "a", "2026-12-22", source="r") == "明天上午有课"
        async with AsyncSqliteSaver.from_conn_string(path) as cp:
            app = Assistant(ScriptedModel([]), store, tools, cp)
            assert await app.turn(request, "a", "2026-12-22", source="r") == "明天上午有课"
            assert app.trace["replayed"] and not app.trace["calls"] and not app.trace["tools"]
            with pytest.raises(ValueError, match="当前会话"):
                await app.turn(request, "b", "2026-12-22", source="r")
            with pytest.raises(ValueError, match="同一消息"):
                await app.turn("改时间", "a", "2026-12-22", source="r")
            forget = pref.model_copy(update={"action": "forget", "value": "", "evidence": "忘掉"})
            await store.apply("f", "忘掉我喜欢上午上课的偏好", [forget])
            for source, text in [("r", request), ("pref", "我喜欢上午上课")]:
                with pytest.raises(ValueError, match="遗忘"):
                    await app.turn(text, "a", "2026-12-22", source=source)
    store.close()


async def test_clarification_replay_cannot_become_a_delete(tmp_path, embeddings):
    ask = ("record_facts", {"facts": [], "clarify": "想忘掉早饭喝豆浆的偏好吗？"})
    async with local_tools(tmp_path / "tools.sqlite") as tools:
        store = Memory(":memory:", embeddings)
        pref = Fact(
            action="add", key="早餐", scope="通用", value="豆浆", evidence="豆浆", labels=[]
        )
        await store.apply("p", "早饭喝豆浆", [pref])
        app = Assistant(ScriptedModel([ask]), store, tools, InMemorySaver())
        for _ in range(2):
            answer = await app.turn("忘掉那个偏好", "a", "2026-12-22", source="request")
            assert answer == "想忘掉早饭喝豆浆的偏好吗？"
        assert app.trace["replayed"] and not app.trace["calls"]
        with pytest.raises(ValueError, match="当前会话"):
            await app.turn("忘掉那个偏好", "b", "2026-12-22", source="request")
        await store.apply(
            "f",
            "忘掉早餐偏好",
            [pref.model_copy(update={"action": "forget", "value": "", "evidence": "忘掉"})],
        )
        with pytest.raises(ValueError, match="遗忘"):
            await app.turn("忘掉那个偏好", "a", "2026-12-22", source="request")
        store.close()


async def test_indirect_answer_cannot_replay_after_forgetting(tmp_path, embeddings):
    from langchain_core.messages import HumanMessage

    async with local_tools(tmp_path / "tools.sqlite") as tools:
        store = Memory(":memory:", embeddings)
        pref = Fact(
            action="add", key="早餐", scope="通用", value="豆浆", evidence="豆浆", labels=[]
        )
        await store.apply("p", "我喜欢豆浆", [pref])
        app = Assistant(ScriptedModel(["早饭喝豆浆"]), store, tools, InMemorySaver())
        history = [HumanMessage("我喜欢豆浆", id="p"), AIMessage("已了解")]
        request = "查一下明天的日程"
        from assistant.retrieval.ranking import HybridResult

        async def no_recall(*args, **kwargs):
            return {}, HybridResult([], [], "standard")

        app.memory.hybrid_recall = no_recall
        await app.turn(request, "a", "2026-12-22", source="r", history=history)
        assert not app.trace["contexts"][0]["selected"]
        await store.apply(
            "f",
            "忘掉早餐偏好",
            [pref.model_copy(update={"action": "forget", "value": "", "evidence": "忘掉"})],
        )
        with pytest.raises(ValueError, match="已遗忘"):
            await app.turn(request, "a", "2026-12-22", source="r")
        store.close()


async def test_web_embedding_outage_still_reaches_tool_loop(tmp_path):
    from assistant import AssistantError
    from assistant.conversations.timeline import Timeline

    class Offline:
        identity = "offline"
        calls = ()

        async def embed(self, texts):
            raise AssistantError("嵌入服务暂不可用")

    with (
        closing(Timeline(tmp_path)) as timeline,
        closing(Memory(tmp_path / "memory.sqlite", Offline())) as memory,
    ):
        model = ScriptedModel(["已收到"])
        app = Assistant(model, memory, {}, None, timeline=timeline)
        assert await app.turn("你好", "web:main", "2026-12-24", source="web:offline") == "已收到"
        assert app.trace["index_degraded"] == "embedding_unavailable"
        assert timeline.db.execute("SELECT count(*) FROM web_turn_vectors").fetchone()[0] == 0
