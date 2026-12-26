import asyncio
from contextlib import closing
from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy import event, func, select

from assistant.agent.graph import Assistant, valid_history
from assistant.checkpoints.do import WebObjectDO, WebTurnDO
from assistant.conversations.timeline import Conflict, Timeline, business_objects, version
from assistant.database.base import values
from assistant.database.session import exclusive, session
from assistant.mcp_server import dao
from assistant.mcp_server.client import local_tools
from assistant.mcp_server.do import EventDO, OperationDO
from assistant.memory.dao import add_task
from assistant.memory.do import ExclusionDO, ProcessedDO
from assistant.memory.facts import Fact, Memory, topic_keys
from evals.timeline_probe import FixedReply, web_probe

DAY = "2026-12-20"


class CalendarModel(FixedReply):
    def __init__(self, actions):
        self.explicit = bool(
            actions and isinstance(actions[0], tuple) and actions[0][0] == "record_facts"
        )
        self.actions = iter(actions)
        self.prompts = []

    async def ainvoke(self, messages):
        if "负责提取" in messages[0].text and not self.explicit:
            return await super().ainvoke(messages)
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


async def test_tool_loop_reuses_only_this_turns_reads(tmp_path, embeddings, monkeypatch):
    from langchain_core.tools import StructuredTool

    async def todo_list():
        """列出待办。"""
        return '{"todos":[]}'

    with closing(Timeline(tmp_path)) as timeline, closing(Memory(tmp_path, embeddings)) as memory:
        fact = Fact(action="add", key="饮品", scope="通用", value="茶", evidence="茶", labels=[])
        await memory.apply("pref", "茶", [fact])
        with session(tmp_path) as db:
            db.add(WebObjectDO(source="prior", object="todos:*", version=version([])))
        rank = Mock(wraps=memory._dual_channels)
        read = Mock(wraps=dao.linked_items)
        monkeypatch.setattr(memory, "_dual_channels", rank)
        monkeypatch.setattr(dao, "linked_items", read)
        model = CalendarModel([("todo_list", {}), "done"] * 2)
        tool = StructuredTool.from_function(
            coroutine=todo_list, args_schema={"type": "object", "properties": {}}
        )
        app = Assistant(model, memory, {"todo_list": tool}, None, timeline=timeline)
        for source in ("first", "next"):
            rank.reset_mock()
            read.reset_mock()
            await app.turn("列出待办", "web:main", DAY, source=source)
            assert [call.kwargs["bm25_limit"] for call in rank.call_args_list] == [30, 50]
            assert read.call_count == 1
            assert timeline.recall_inputs is None


async def test_turn_scores_do_not_cross_accounts_or_expiry(tmp_path, embeddings):
    from assistant.memory.do import ExpiryDO

    with (
        closing(Timeline(tmp_path)) as timeline,
        closing(Memory(tmp_path, embeddings)) as first,
        closing(Memory(tmp_path / "other", embeddings)) as second,
        timeline.turn_reads(),
    ):
        fact = Fact(action="add", key="饮品", scope="通用", value="茶", evidence="茶", labels=[])
        for store in (first, second):
            await store.apply("pref", "茶", [fact])
        vector = (await embeddings.embed(["饮品"]))[0]
        rows, _ = await first.hybrid_recall("饮品", vector, reuse=timeline.recall_inputs)
        assert list(rows) == [1]
        second._dual_channels = Mock(wraps=second._dual_channels)
        await second.hybrid_recall("饮品", vector, reuse=timeline.recall_inputs)
        second._dual_channels.assert_called_once()
        with session(second.root) as db:
            db.add(ExpiryDO(fact_id=1, until=0))
        rows, result = await second.hybrid_recall("饮品", vector, reuse=timeline.recall_inputs)
        assert not rows and not result.selected


async def test_turn_reads_recheck_changes_visibility_and_cancellation(
    tmp_path, embeddings, monkeypatch
):
    from assistant.memory.dao import insert_targets

    with closing(Timeline(tmp_path)) as timeline, closing(Memory(tmp_path, embeddings)) as memory:
        fact = Fact(action="add", key="饮品", scope="通用", value="茶", evidence="茶", labels=[])
        await memory.apply("pref", "茶", [fact])
        with session(tmp_path) as db:
            row = dao.save(db, "todos", title="review")
            db.add(WebObjectDO(source="prior", object="todos:1", version=version(row)))
        rank = Mock(wraps=memory._dual_channels)
        monkeypatch.setattr(memory, "_dual_channels", rank)
        vector = (await embeddings.embed(["饮品"]))[0]

        async def recall():
            rows, _ = await memory.hybrid_recall("饮品", vector, reuse=timeline.recall_inputs)
            return [row["value"] for row in rows.values()]

        with pytest.raises(asyncio.CancelledError), timeline.turn_reads():
            timeline.refresh(DAY)
            assert not timeline.changed
            assert await recall() == ["茶"]
            assert await recall() == ["茶"]
            assert rank.call_count == 1
            with session(tmp_path) as db:
                dao.save(db, "todos", 1, done=1)
            timeline.refresh(DAY)
            assert timeline.changed == {"prior"}
            assert await recall() == ["茶"]
            assert rank.call_count == 2
            with session(tmp_path) as db:
                add_task(db, "t", "forget", "[]", 0)
                insert_targets(db, "t", [("pref", "turn", "pref", "")])
            assert await recall() == []
            raise asyncio.CancelledError
        assert timeline.recall_inputs is None
        assert timeline._linked is None


async def test_interruption_and_two_callers(tmp_path, embeddings):
    from assistant.checkpoints.saver import CheckpointSaver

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
    cp = CheckpointSaver(tmp_path)
    async with local_tools(tmp_path) as tools:
        with closing(Memory(tmp_path, embeddings)) as memory:
            app = Assistant(model, memory, tools, cp)
            with pytest.raises(TimeoutError):
                await app.turn("查询日程", "web:main", DAY, source="first")
            with session(tmp_path) as db:
                assert db.scalar(select(EventDO.minutes)) == 60
            await asyncio.gather(
                *(
                    app.turn(f"把这条日程改成{n}分钟", "web:main", DAY, source=str(n))
                    for n in (90, 45)
                )
            )
            with session(tmp_path) as db:
                assert db.execute(select(EventDO.id, EventDO.minutes)).all() == [(1, 45)]
                assert db.scalar(select(func.count()).select_from(OperationDO)) == 3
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
        with session(tmp_path) as db:
            db.add_all(
                WebTurnDO(
                    seq=i + 1,
                    source=str(i),
                    request="test",
                    reply="done",
                    status="done",
                    day=DAY,
                    updated=0,
                )
                for i in range(103)
            )
        page = timeline.history()
        assert [t["seq"] for t in page["turns"]] == list(range(54, 104))
        assert timeline.history(page["next_before"])["turns"][0]["seq"] == 4
        assert timeline.history(4)["next_before"] is None


async def test_web_turn_replay_and_interrupted_write(tmp_path, embeddings):
    model = CalendarModel(
        [CREATE, CREATE, "interrupt", ("calendar_update", {"event_id": 1, "minutes": 90}), "done"]
    )
    async with local_tools(tmp_path) as tools:
        with closing(Memory(tmp_path, embeddings)) as memory:
            with closing(Timeline(tmp_path)) as tl:
                app = Assistant(model, memory, tools, None, timeline=tl)
                with pytest.raises(TimeoutError):
                    await app.turn("查询日程", "web:main", DAY, source="a")
                assert tl.recall_inputs is None and tl._linked is None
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
                with session(tmp_path) as db:
                    assert db.scalar(select(func.count()).select_from(OperationDO)) == 2
                    assert db.scalar(select(EventDO.minutes)) == 90
                tl.begin("crash", "查询日程", DAY)
                with pytest.raises(Conflict):
                    tl.receipt("crash", "查询日程")
            with closing(Timeline(tmp_path)) as tl:
                tl.recover()
                turns = tl.history(trace_ids={"b": 42, "crash": 43})["turns"]
                assert turns[-2]["trace_id"] == 42
                assert turns[-1]["status"] == "interrupted" and "trace_id" not in turns[-1]


async def test_bounded_storage_and_summary(tmp_path):
    _, mid, end = await web_probe(tmp_path)
    assert end["net"] <= 2.5 * mid["net"]
    assert 0 < end["summaries"] - mid["summaries"] <= 16
    assert end["after_revoke"] == [159, 159]


def test_simple_restore_history_and_replay_each_use_one_transaction(tmp_path):
    with closing(Timeline(tmp_path)) as timeline:
        seq = timeline.add_exchange("source", DAY, "hello", "reply")
        with session(tmp_path) as db:
            engine = db.get_bind()
        transactions = []

        def record(conn):
            transactions.append(conn)

        event.listen(engine, "begin", record)
        try:
            assert timeline.restore("next", DAY)["messages"][-1].text == "reply"
            assert len(transactions) == 1
            assert timeline.history(anchor=seq)["turns"][0]["seq"] == seq
            assert len(transactions) == 2
            assert timeline.receipt("source", "hello") == "reply"
            assert len(transactions) == 3
        finally:
            event.remove(engine, "begin", record)


def test_reply_status_scopes_revocation_and_account_wide_pending_tasks(tmp_path):
    with closing(Timeline(tmp_path)) as timeline:
        seq = timeline.add_exchange("s", DAY, "question", "answer")
        other = timeline.add_exchange("other", DAY, "next", "response")
        with session(tmp_path / "another") as db:
            db.add(ProcessedDO(source="s", digest="d", revoked=1))
            add_task(db, "task", "s", "[]", 0)
        assert timeline.reply_status("s") == (seq, False, False)
        with session(tmp_path) as db:
            db.add(ProcessedDO(source="s", digest="d", revoked=1))
            add_task(db, "task", "s", "[]", 0)
        assert timeline.reply_status("s") == (seq, True, True)
        assert timeline.reply_status("other") == (other, False, True)


def test_refresh_vector_payload_and_reply_status_round_trips(tmp_path):
    from assistant.conversations import dao as turns

    with closing(Timeline(tmp_path)) as timeline:
        seq = timeline.add_exchange("s", DAY, "question", "answer")
        with session(tmp_path) as db:
            engine = db.get_bind()
        statements = []

        def record(conn, cursor, statement, *args):
            if "set_config(" not in statement:
                statements.append(statement)

        event.listen(engine, "before_cursor_execute", record)
        try:
            assert timeline.refresh(DAY) == set()
            refresh_count = len(statements)
            statements.clear()
            assert turns.payload(tmp_path, "s") == "question\nanswer"
            assert (refresh_count, len(statements)) == (4, 1)
            statements.clear()
            assert timeline.reply_status("s") == (seq, False, False)
            assert len(statements) == 1
        finally:
            event.remove(engine, "before_cursor_execute", record)


def test_refresh_does_not_query_each_linked_object(tmp_path):
    with closing(Timeline(tmp_path)) as timeline:
        with session(tmp_path) as db:
            engine = db.get_bind()
            for i in range(40):
                row = dao.save(db, "todos", title=str(i))
                db.add(
                    WebObjectDO(source=str(i), object=f"todos:{row['id']}", version=version(row))
                )
            dao.save(db, "todos", 1, done=1)
        with session(tmp_path / "other") as db:
            dao.save(db, "todos", title="other")
        statements = []

        def record(conn, cursor, statement, *args):
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", record)
        try:
            timeline.refresh(DAY)
        finally:
            event.remove(engine, "before_cursor_execute", record)
        assert timeline.changed == {"0"}
        assert sum("FROM todos" in sql for sql in statements) == 1


def test_bulk_links_preserve_list_order_days_and_missing_objects(tmp_path):
    with session(tmp_path) as db:
        for start in ["11:00", "08:00", "08:00"]:
            dao.save(db, "events", title=start, day=DAY, start=start, minutes=20)
        todo = dao.save(db, "todos", title="review")
        note = dao.save(db, "notes", title="todo", body="body")
        keys = [
            f"events:{DAY}",
            "events:1",
            "events:2026-12-21",
            "todos:*",
            "todos:1",
            "notes:1",
            "notes:2",
        ]
        expected = {
            f"events:{DAY}": dao.items(db, "events", day=DAY),
            "events:1": dao.item(db, "events", 1),
            "events:2026-12-21": [],
            "todos:*": [todo],
            "todos:1": todo,
            "notes:1": note,
            "notes:2": None,
        }
        assert business_objects(db, keys) == expected
        assert business_objects(db, [*keys, "events:*"]) == {
            **expected,
            "events:*": dao.items(db, "events"),
        }


def test_revocation_sources_and_stale_business(tmp_path):
    with closing(Timeline(tmp_path)) as tl:
        with session(tmp_path) as db:
            todo = dao.save(db, "todos", title="复盘")
            dao.save(db, "events", title="算法复习", day=DAY, start="09:00", minutes=60)
            dao.save(db, "events", title="英语练习", day=DAY, start="12:00", minutes=60)
        state = tl.begin("s", "待办", DAY)
        tl.observe_tool("todo_list", {}, {"todos": [todo]})
        tl.finish(
            {
                **state,
                "source": "s",
                "messages": [AIMessage("待办未完成")],
                "summary": "未完成",
                "dependencies": {},
            }
        )
        with session(tmp_path) as db:
            dao.save(db, "todos", todo["id"], done=1)
        data = tl.restore("把算法复习改成90分钟", DAY)
        assert "历史状态已变化" in data["messages"][0].text and data["summary"] == "未完成"
        assert "calendar" not in data["active"]
        tl.restore("把它改成90分钟", DAY)
        assert not tl.calendar_candidates
        with session(tmp_path) as db:
            dao.save(db, "events", title="算法复习", day="2026-12-21", start="08:00", minutes=60)
        data = tl.restore("把2026-12-21的算法复习改成90分钟", DAY)
        assert "calendar" not in data["active"]
        tl.restore("把算法复习改到2026-12-21", DAY)
        assert not tl.calendar_candidates
        assert tl.history()["turns"][0]["reply"] == "待办未完成"


async def test_web_forget_and_repetition_across_restart(tmp_path, embeddings):
    with (
        closing(Memory(tmp_path, embeddings)) as mem,
        closing(Timeline(tmp_path)) as tl,
    ):
        pref = Fact(
            action="add",
            key="练琴时间",
            scope="通用",
            value="早上七点",
            evidence="七点",
            labels=["练琴"],
        )
        await mem.apply("pref", "七点", [pref])
        await mem.apply("echo", "七点", [pref])
        for source, text, refs in [
            ("answer", "几点", ["pref"]),
            ("repeat", "再说一遍", ["answer"]),
            ("other", "明天英语课", []),
        ]:
            state = tl.begin(source, text, DAY)
            tl.finish(
                {
                    **state,
                    "source": source,
                    "messages": [
                        AIMessage(
                            "早晨七时"
                            if source == "repeat"
                            else "七点"
                            if source == "answer"
                            else "有课"
                        )
                    ],
                    "dependencies": {source: refs},
                }
            )
        await mem.apply(
            "forget",
            "忘掉",
            [pref.model_copy(update={"action": "forget", "evidence": "忘掉", "value": ""})],
        )
        assert mem.revoked_sources() == {"pref", "echo", "forget"}
        with session(tmp_path) as db:
            rule = values(db.scalars(select(ExclusionDO)).first())
        assert "七点" not in str(rule) and "练琴" not in rule["topics"]
        assert next(iter(topic_keys("练琴"))) in rule["topics"]
    with closing(Timeline(tmp_path)) as tl:
        assert [r["reply"] for r in tl.history()["turns"]] == [None, None, "有课"]
        with pytest.raises(Conflict):
            tl.receipt("repeat", "再说一遍")
        assert "七点" not in str(tl.restore("上次怎么说", DAY))


async def test_corrected_echo_not_restored(tmp_path, embeddings):
    with (
        closing(Memory(tmp_path, embeddings)) as mem,
        closing(Timeline(tmp_path)) as tl,
    ):
        pref = Fact(
            action="add", key="饮品", scope="早餐", value="咖啡", evidence="咖啡", labels=["咖啡"]
        )
        await mem.apply("pref", "咖啡", [pref])
        state = tl.begin("echo", "咖啡", DAY)
        await mem.apply("echo", "咖啡", [pref])
        tl.finish({**state, "source": "echo", "messages": [AIMessage("咖啡")], "dependencies": {}})
        await mem.apply(
            "cli", "茶", [pref.model_copy(update={"value": "茶", "evidence": "茶", "labels": []})]
        )
        assert "咖啡" not in str(tl.restore("再说一遍", DAY))
        await mem.apply(
            "forget",
            "忘掉",
            [pref.model_copy(update={"action": "forget", "value": "", "evidence": "忘掉"})],
        )
        with session(tmp_path) as db:
            assert "咖啡" not in str(values(db.scalars(select(ExclusionDO)).first()))


async def test_web_erasure_does_not_echo_old_time(tmp_path, embeddings):
    with (
        closing(Memory(tmp_path, embeddings)) as mem,
        closing(Timeline(tmp_path)) as tl,
    ):
        fact = Fact(
            action="add",
            key="复习时间",
            scope="通用",
            value="九点",
            evidence="九点",
            labels=["算法"],
        )
        await mem.apply("old", "九点", [fact])
        erase = fact.model_copy(update={"action": "forget", "evidence": "忘掉", "value": ""})

        class Model(CalendarModel):
            async def ainvoke(self, messages):
                result = await super().ainvoke(messages)
                return (
                    result
                    if result.tool_calls
                    else result.model_copy(update={"content": "之前是九点"})
                )

        app = Assistant(
            Model([("record_facts", {"facts": [erase.model_dump()], "clarify": ""}), "done"]),
            mem,
            {},
            None,
            timeline=tl,
        )
        answer = await app.turn("忘掉我的复习时间", "web:main", DAY, source="rm")
        assert answer == "已处理遗忘请求。"
        assert not mem.active() and not tl.history()["turns"]


def test_date_anchors(tmp_path):
    from datetime import date, timedelta

    with closing(Timeline(tmp_path)) as t:
        with session(tmp_path) as db:
            db.add_all(
                WebTurnDO(
                    seq=n,
                    source=str(n),
                    request=str(n),
                    reply="答",
                    status="done",
                    day=(date(2026, 1, 1) + timedelta(days=(n - 1) // 10)).isoformat(),
                    updated=0,
                )
                for n in range(1, 1001)
            )
            db.add(ProcessedDO(source="501", digest="synthetic", revoked=1))
        window = t.history(anchor=502)
        assert window["turns"][50]["seq"] == 502 and len(window["turns"]) == 100
        assert t.history(window["next_before"])["turns"][-1]["seq"] == 450
        assert t.history(after=window["next_after"])["turns"][0]["seq"] == 552


async def test_recall_after_side_update_during_compression(tmp_path, embeddings):
    with (
        closing(Timeline(tmp_path)) as main,
        closing(Timeline(tmp_path, main.create_side())) as side,
        closing(Memory(tmp_path, embeddings)) as memory,
        main.turn_reads(),
    ):
        fact = Fact(
            action="add",
            key="早餐饮品",
            scope="通用",
            value="绿茶",
            evidence="绿茶",
            labels=["早餐"],
        )
        question = "早餐饮品"
        for i in range(8):
            main.add_exchange(str(i), DAY, "复习" * 60, "好")
        state = main.begin("q", question, DAY)
        from langchain_core.messages import HumanMessage

        state["messages"].append(HumanMessage(question))
        state.update(request=question, day=DAY, batches=0, source="q")

        class Update(FixedReply):
            async def ainvoke(self, messages):
                if not side.history()["turns"]:
                    side.add_exchange("pref", DAY, "早餐饮品绿茶", "好")
                    await memory.apply("pref", "早餐饮品绿茶", [fact])
                return await super().ainvoke(messages)

        app = Assistant(Update(), memory, {}, None, timeline=main, budget=850)
        app.trace = {"contexts": [], "memory_ops": []}
        app.advice_vector = None
        app.vector = (await embeddings.embed([question]))[0]
        await app.recall(state)
        assert not app.memories
        await app.build(state)
        assert app.trace["contexts"][0]["summarized"]
        assert "绿茶" in app.prompt[0].content
        assert "早餐饮品绿茶" not in str(app.prompt[1:])
        side.delete_side()
        await app.recall(state)
        assert app.memories[0]["value"] == "绿茶"


@pytest.mark.parametrize("side", [False, True])
async def test_web_discussion_policy(tmp_path, side):
    with (
        closing(Timeline(tmp_path)) as main,
        closing(Memory(tmp_path, None)) as memory,
    ):
        cid = main.create_side() if side else "main"
        with closing(Timeline(tmp_path, cid)) as timeline:
            model = CalendarModel(["done", "done"])
            app = Assistant(model, memory, {}, None, variant="A", timeline=timeline)
            for i, text in enumerate(["怎么安排复习？比较两种方案", "简单确认一下"]):
                await app.turn(text, "web:" + cid, DAY, source=str(i))
                prompt = model.prompts[-1][0].text
                assert "比较取舍并推荐" in prompt and "操作确认直接简答" in prompt
                assert "建议不代表授权" in prompt and "最终回复用简短自然语言" not in prompt
                assert not app.trace["tools"]


async def test_image_prompt_without_base64_history(tmp_path):
    import base64

    from assistant.documents import files
    from web.onboarding.profile import challenge

    raw = base64.b64decode(challenge()[0][0]["source"]["data"])
    with (
        closing(Timeline(tmp_path)) as timeline,
        closing(Memory(tmp_path, None)) as memory,
    ):
        timeline.attachments = [files.store(tmp_path, "main", "photo.png", raw)]
        model = CalendarModel(["done", "done"])
        app = Assistant(model, memory, {}, None, variant="A", timeline=timeline)
        await app.turn("看看图片", "web:main", DAY, source="img1")
        model_file = timeline.attachments[0]
        timeline.attachments = []
        await app.turn("刚才那张呢", "web:main", DAY, source="img2")
        assert model.prompts[0][-1].content[1]["source"]["type"] == "base64"
        assert "base64" not in str(model.prompts[1])
        assert "photo.png" in str(model.prompts[1])
        from assistant.agent.webtools import web_tools

        view = web_tools(timeline, {})["attachment_view"]
        await view.ainvoke({"file_id": model_file["id"]})
        assert timeline.viewed == [model_file]
        assert "base64" not in str(timeline.history())
        timeline.restore("帮我建个待办", DAY)
        assert not timeline.current_files
