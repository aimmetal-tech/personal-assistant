import json
from contextlib import closing

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from sqlalchemy import update

from assistant.checkpoints.do import ConversationDO, WebStaleDO
from assistant.conversations import dao as turns
from assistant.conversations.timeline import Conflict, Timeline
from assistant.database.session import session


def test_index_input_keeps_tool_order_and_excerpt_boundary(tmp_path):
    with closing(Timeline(tmp_path)) as timeline:
        state = timeline.begin("q", "question", "today")
        for i, text in enumerate(["甲" * 800 + "tail", "乙"]):
            tool_id = str(i)
            call = AIMessage("", tool_calls=[{"name": "rss_read", "args": {}, "id": tool_id}])
            timeline.record_batch(
                "q", call, [ToolMessage(text, name="rss_read", tool_call_id=tool_id)]
            )
        timeline.finish(
            {**state, "source": "q", "messages": [AIMessage("reply")], "dependencies": {}}
        )
        assert turns.payload(tmp_path, "q") == "question\nreply\n" + "甲" * 800 + "\n乙"


def test_sequence(tmp_path):
    with closing(Timeline(tmp_path)) as t:
        t.add_exchange("digest:x", "today", "", "日报")
        state = t.begin("q", "新闻", "today")
        call = AIMessage("调用", tool_calls=[{"name": "rss_read", "args": {}, "id": "a"}])
        t.record_batch("q", call, [ToolMessage("内容", name="rss_read", tool_call_id="a")])
        t.finish({**state, "source": "q", "messages": [AIMessage("回复")], "dependencies": {}})
    with closing(Timeline(tmp_path)) as t:
        assert [m.type for m in t.sequence("digest:x")] == ["ai"]
        group = t.sequence("q")
        assert [m.type for m in group] == ["human", "ai", "tool", "ai"]
        assert group[1].tool_calls == call.tool_calls
        assert group[2].text == "内容"
        assert t.receipt("q", "新闻") == "回复"

        with closing(Timeline(tmp_path, t.create_side())) as side:
            assert not side.sequence("q")
            t.begin("pending", "hi", "today")
            with pytest.raises(Conflict):
                side.record_batch("pending", call, [ToolMessage("内容", tool_call_id="a")])


async def test_proactive_sequence(tmp_path):
    from langchain_core.messages import HumanMessage

    from assistant.context.compose import compose
    from assistant.context.messages import turns

    with closing(Timeline(tmp_path)) as t:
        t.add_exchange(
            "greeting:test", "day", "", "你好", presentation={"choices": ["小舟", "夸夸"]}
        )
        t.add_exchange("digest:1", "day", "", "甲" * 1700 + "结尾")
        t.add_exchange("digest:2", "day", "", "第二份")
        for q in [
            "能看到现在的每日咨询了吗",
            "这是你调用工具看到的还是我上一条提示词自动注入的",
            "系统提供的最近日报是以一条消息的格式加入你的上下文的吗",
            "展开第二条",
        ]:
            state = t.restore(q, "day")
            ctx = await compose(None, [*state["messages"], HumanMessage(q)], [], "", 0, "", 0)
            assert [m.type for m in ctx.messages] == ["system", "ai", "ai", "ai", "human"]
            assert "小舟" in ctx.messages[1].text and t.history()["turns"][0]["choices"] == [
                "小舟",
                "夸夸",
            ]
            ref = json.loads(ctx.messages[2].text)
            assert ref["type"] == "daily_digest" and len(ref["excerpt"]) == 160
            assert t.sequence("digest:1")[0].text.endswith("结尾")
            assert not ctx.messages[2].tool_calls and "最近日报" not in ctx.messages[0].text
            assert len(turns(ctx.messages[1:])) == 4


def legacy_profile(root, topic=None):
    import sqlite3

    from assistant.memory.facts import topic_keys

    root.mkdir()
    with closing(sqlite3.connect(root / "checkpoints.sqlite")) as db, db:
        db.executescript("""
        CREATE TABLE web_turns(seq INTEGER PRIMARY KEY AUTOINCREMENT,conversation TEXT DEFAULT 'main',source TEXT UNIQUE,day TEXT,request TEXT,reply TEXT,status TEXT,updated REAL DEFAULT 0,operations TEXT DEFAULT '[]',sent_at REAL,attachments TEXT DEFAULT '[]',presentation TEXT DEFAULT '{}');
        INSERT INTO web_turns(source,day,request,reply,status) VALUES('greeting:old','2026-12-23','','你好','done'),('digest:old','2026-12-23','','日报','done'),('chat','2026-12-23','展开第二条','好的','done');
        """)
        if topic:
            db.execute(
                "UPDATE web_turns SET presentation=? WHERE source='greeting:old'",
                (json.dumps({"choices": ["星星", "小满"]}, ensure_ascii=False),),
            )
            db.executescript("""
            CREATE TABLE conversations(id TEXT PRIMARY KEY,title TEXT,title_source TEXT,created REAL,updated REAL,revision INTEGER,summary TEXT,through_seq INTEGER,active TEXT);
            INSERT INTO conversations VALUES('main','主聊','manual',0,0,0,'',0,'{}'),('side','练琴记录','manual',0,0,0,'',0,'{}');
            """)
    if topic:
        with closing(sqlite3.connect(root / "memory.sqlite")) as db, db:
            db.execute(
                "CREATE TABLE exclusions(id INTEGER PRIMARY KEY,key TEXT,scope TEXT,topics TEXT,source TEXT,boundary INTEGER)"
            )
            db.execute(
                "INSERT INTO exclusions VALUES(1,'k','s',?,'forget',1)",
                (json.dumps(list(topic_keys(topic))),),
            )


def test_forgotten_name_only_in_choices(tmp_path):
    from migrations.import_sqlite import import_profile

    source = tmp_path / "legacy"
    legacy_profile(source, "星星")
    target = tmp_path / "imported"
    import_profile(source, target)
    with closing(Timeline(target)) as t:
        messages = t.restore("名字", "day")["messages"]
        assert "星星" not in str(messages)
        assert "日报" in str(messages)


async def test_read_compressed_tools(tmp_path):

    from langchain_core.tools import ToolException

    from assistant.agent.webtools import web_tools

    with closing(Timeline(tmp_path)) as t:
        state = t.begin("q", "新闻", "today")
        t.record_batch(
            "q",
            AIMessage("", tool_calls=[{"name": "rss_read", "args": {}, "id": "x"}]),
            [ToolMessage("真实工具结果", name="rss_read", tool_call_id="x")],
        )
        t.finish({**state, "source": "q", "messages": [AIMessage("答")], "dependencies": {}})
        with session(tmp_path) as db:
            db.execute(update(ConversationDO).values(through_seq=1, summary="已压缩"))
        assert not t.restore("查询", "today")["messages"]
        tools = web_tools(t, {})
        hits = json.loads(await tools["history_search"].ainvoke({"query": "工具结果"}))
        args = {"message_id": hits[0]["id"]}
        assert "真实工具结果" in await tools["history_tools"].ainvoke(args)
        with closing(Timeline(tmp_path, t.create_side())) as side:
            side.restore("test", "today")
            with pytest.raises(ToolException):
                await web_tools(side, {})["history_read"].ainvoke(args)


async def test_published_digest_read(tmp_path):
    from langchain_core.tools import ToolException

    from assistant.agent.webtools import web_tools

    with closing(Timeline(tmp_path)) as t:
        t.add_exchange("digest:legacy", "day", "", "旧" * 3400)
        t.add_exchange(
            "digest:new",
            "day",
            "",
            "全文",
            presentation={
                "entries": [{"title": "甲", "summary": "A"}, {"title": "乙", "summary": "B"}]
            },
        )
        t.add_exchange("chat", "day", "问", "答")
        old, new, _, chat = t.restore("哪条", "day")["messages"]
        tools = web_tools(t, {})
        ref = json.loads(new.text)
        read = tools[ref["tool_name"]]
        args = ref["arguments"]
        assert (
            json.loads(json.loads(await read.ainvoke({**args, "item": 2}))["text"])["summary"]
            == "B"
        )
        assert "digest:new" in t.links
        hits = json.loads(await tools["history_search"].ainvoke({"digests_only": True}))
        assert [h["id"] for h in hits] == [m.additional_kwargs["message_id"] for m in (new, old)]
        assert all(h["tool_name"] == "digest_read" for h in hits)
        old_args = json.loads(old.text)["arguments"]
        page = json.loads(await read.ainvoke(old_args))
        assert page["next_offset"] == 3200
        assert json.loads(await read.ainvoke({**old_args, "offset": 3200}))["text"] == "旧" * 200
        for bad in [{**args, "item": 3}, {"message_id": chat.additional_kwargs["message_id"]}]:
            with pytest.raises(ToolException):
                await read.ainvoke(bad)
        with closing(Timeline(tmp_path, t.create_side())) as side:
            side.restore("看一下", "day")
            with pytest.raises(ToolException):
                await web_tools(side, {})["digest_read"].ainvoke(args)


async def test_read_preview_is_scoped_and_versioned(tmp_path, monkeypatch):
    from langchain_core.tools import ToolException

    from assistant.agent.webtools import web_tools
    from assistant.documents.office import preview

    monkeypatch.delenv("OFFICE_RENDER_URL", raising=False)
    monkeypatch.setattr(preview, "render", lambda root, row, index: b"preview" + bytes([index]))
    with closing(Timeline(tmp_path)) as t:
        state = t.begin("made", "制作", "day")
        tools = web_tools(t, {})
        await tools["load_skill"].ainvoke({"skill": "powerpoint"})
        doc = json.loads(
            await tools["ppt_create"].ainvoke(
                {"params": {"slides": [{"title": "A"}, {"title": "B"}]}}
            )
        )
        t.finish({**state, "messages": [AIMessage("文件")], "source": "made", "dependencies": {}})
        t.begin("read", "看一看", "day")
        args = {"file_id": doc["file_id"], "version": 1, "page": 2}
        with pytest.raises(ToolException):
            await tools["preview_read"].ainvoke({**args, "version": 2})
        assert not t.links
        await tools["preview_read"].ainvoke(args)
        assert t.preview_pages == [(args["file_id"], 2, b"preview\x01")]
        assert t.links == {"made"}
        with closing(Timeline(tmp_path, t.create_side())) as side:
            side.restore("同名文件", "day")
            with pytest.raises(ToolException):
                await web_tools(side, {})["preview_read"].ainvoke(args)
        with session(tmp_path) as db:
            db.add(WebStaleDO(source="made"))
        with pytest.raises(ToolException):
            await tools["preview_read"].ainvoke(args)
        with pytest.raises(ToolException):
            await tools["ppt_read"].ainvoke({"file_id": args["file_id"]})


async def test_document_images_require_published_source(tmp_path, monkeypatch):
    import base64

    from langchain_core.tools import ToolException

    from assistant.agent.webtools import web_tools
    from assistant.documents import files
    from web.onboarding.profile import challenge

    monkeypatch.delenv("OFFICE_RENDER_URL", raising=False)
    raw = base64.b64decode(challenge()[0][0]["source"]["data"])
    with closing(Timeline(tmp_path)) as t:
        img = files.store(tmp_path, "main", "photo.png", raw)
        t.attachments = [img]
        state = t.begin("photo", "图片", "day")
        t.finish({**state, "messages": [AIMessage("收到")], "source": "photo", "dependencies": {}})
        t.attachments = []
        t.begin("doc", "制作", "day")
        tools = web_tools(t, {})
        await tools["load_skill"].ainvoke({"skill": "word"})
        await tools["word_create"].ainvoke(
            {"params": {"blocks": [{"type": "image", "id": img["id"]}]}}
        )
        assert t.links == {"photo"}
        with session(tmp_path) as db:
            db.add(WebStaleDO(source="photo"))
        await tools["load_skill"].ainvoke({"skill": "powerpoint"})
        with pytest.raises(ToolException):
            await tools["ppt_create"].ainvoke(
                {"params": {"slides": [{"title": "图", "image": img["id"]}]}}
            )


async def test_visible_locations_stay_scoped_after_compression(tmp_path):
    from assistant import AssistantError
    from assistant.agent.graph import Assistant
    from assistant.conversations.page import PageContext
    from assistant.memory.facts import Memory
    from tests.test_timeline import CalendarModel

    with closing(Timeline(tmp_path)) as t, closing(Memory(tmp_path, None)) as mem:
        with closing(Timeline(tmp_path, t.create_side())) as other:
            wrong = other.add_exchange("other", "day", "其他对话", "私密")
        seq = t.add_exchange("a", "day", "用户内容", "可见回答")
        with session(tmp_path) as db:
            db.execute(
                update(ConversationDO)
                .where(ConversationDO.id == "main")
                .values(through_seq=seq, summary="略")
            )
        with pytest.raises(AssistantError):
            PageContext.parse(
                {"visible_messages": [{"seq": seq, "role": "assistant", "text": "伪造内容"}]}
            )
        t.page_context = PageContext.parse(
            {
                "activity": "晒晒太阳",
                "sidebar": True,
                "at_latest": False,
                "visible_messages": [{"seq": i, "role": "assistant"} for i in (seq, wrong, seq)],
            }
        )
        model = CalendarModel(["done"])
        app = Assistant(model, mem, {}, None, variant="A", timeline=t)
        await app.turn("刚才这条呢", "main", "day", source="b")
        header = model.prompts[0][0].text
        assert "可见回答" in header and "晒晒太阳" in header and "回到最新" in header
        assert "私密" not in header and "用户内容" not in header
        assert len(t.page_snapshot["visible_messages"]) == 1
        assert t.history()["turns"][-1]["request"] == "刚才这条呢"
        assert "晒晒太阳" not in str(t.sequence("b"))
        assert "b" in t.affected({"a"})


def test_forgotten_side_title(tmp_path):
    from assistant.conversations.page import PageContext
    from migrations.import_sqlite import import_profile

    source = tmp_path / "legacy"
    legacy_profile(source, "练琴")
    target = tmp_path / "imported"
    import_profile(source, target)
    with closing(Timeline(target, "side")) as side:
        side.page_context = PageContext()
        side.begin("next", "继续", "day")
        assert not side.page_snapshot["title"]


def test_quoted_side_and_role_are_checked_and_replayed(tmp_path):
    from assistant.conversations.page import PageContext

    with closing(Timeline(tmp_path)) as t:
        seq = t.add_exchange("orig", "day", "用户的原文", "回复的原文")
        args = {"quoted_message": {"seq": seq, "role": "assistant"}}
        t.page_context = PageContext.parse(args)
        with closing(Timeline(tmp_path, t.create_side())) as side:
            side.page_context = t.page_context
            with pytest.raises(Conflict):
                side.begin("other", "引用", "day")
            assert not side.history()["turns"]
        state = t.begin("q", "解释", "day")
        assert t.page_snapshot["quoted_message"]["excerpt"] == "回复的原文"
        t.finish({**state, "messages": [AIMessage("答")], "source": "q", "dependencies": {}})
        assert t.receipt("q", "解释") == "答"
        t.page_context = PageContext.parse({"quoted_message": {"seq": seq, "role": "user"}})
        with pytest.raises(Conflict):
            t.receipt("q", "解释")
    with closing(Timeline(tmp_path)) as t:
        quote = t.history()["turns"][-1]["quote"]
        assert quote == {**args["quoted_message"], "excerpt": "回复的原文"}
        assert "回复的原文" in t.restore("继续", "day")["messages"][-2].text
        assert "回复的原文" not in t.sequence("q")[0].text
        assert "q" in t.affected({"orig"})
        with session(tmp_path) as db:
            db.add(WebStaleDO(source="orig"))
        assert "quote" not in t.history()["turns"][-1]


async def test_digest_waits_for_inflight_main_turn(tmp_path):
    import asyncio

    from assistant.subscriptions import catalog as feeds
    from assistant.subscriptions import dao
    from assistant.subscriptions.delivery import report

    gate = asyncio.Lock()
    started = asyncio.Event()
    release = asyncio.Event()

    class Model:
        calls = ()

        async def ask(self, *args):
            started.set()
            await release.wait()
            return AIMessage('[{"n":1,"summary":"今日摘要"}]')

    with closing(Timeline(tmp_path)) as t:
        feeds.schedule(tmp_path, True, "00:00", "")
        await dao.run_async(
            tmp_path,
            dao.subscribe,
            "x",
            "test",
            "https://example.org",
            {"x": ("news", "https://example.org", "update")},
        )
        task = asyncio.create_task(report(t, Model(), {}, main_lock=gate))
        await asyncio.wait_for(started.wait(), 2)
        async with gate:
            state = t.begin("chat", "hi", "2026-12-24")
            release.set()
            await asyncio.sleep(0)
            assert not task.done()
            t.finish(
                {**state, "messages": [AIMessage("hello")], "source": "chat", "dependencies": {}}
            )
        assert await task
        assert [r["kind"] for r in t.history()["turns"]] == ["chat", "digest"]
        ref = json.loads(t.restore("这条", "2026-12-24")["messages"][-1].text)
        assert ref["titles"] == ["news"] and ref["count"] == 1
        assert "今日摘要" not in str(ref)
        assert "今日摘要" in t.history()["turns"][-1]["reply"]


def test_file_cards_stay_on_their_own_messages(tmp_path):
    from assistant.documents import dao as documents

    def card(fid, kind):
        return {"id": fid, "name": "报告." + kind, "version": 1, "kind": kind}

    with closing(Timeline(tmp_path)) as t:
        t.attachments = [card("in", "image")]
        state = t.begin("a", "写报告", "day")
        t.finish({**state, "messages": [AIMessage("已生成")], "source": "a", "dependencies": {}})
        with session(tmp_path) as db:
            documents.add(
                db,
                {
                    "id": "out",
                    "name": "报告.pptx",
                    "kind": "pptx",
                    "size": 10,
                    "family": "out",
                    "cid": "main",
                    "source": "a",
                },
            )
        user, answer = t.restore("看一下", "day")["messages"]
        assert "attachment_view" in user.text and "ppt_read" not in user.text
        assert "ppt_read" in answer.text and '"origin":"assistant"' in answer.text
        assert [m.text for m in t.sequence("a")] == ["写报告", "已生成"]


def test_migrate_legacy_then_continue_with_old_writer(tmp_path):
    import sqlite3

    from migrations.import_sqlite import import_profile

    source = tmp_path / "legacy"
    legacy_profile(source)
    target = tmp_path / "imported"
    import_profile(source, target)
    for _ in range(2):
        with closing(Timeline(target)) as t:
            assert [m.type for m in t.restore("继续", "2026-12-23")["messages"]] == [
                "ai",
                "ai",
                "human",
                "ai",
            ]
    with closing(sqlite3.connect(source / "checkpoints.sqlite")) as db, db:
        db.execute(
            "INSERT INTO web_turns(source,day,request,status) VALUES('rollback','2026-12-23','旧版请求','running')"
        )
        db.execute("UPDATE web_turns SET reply='旧版回复',status='done' WHERE source='rollback'")
    import_profile(source, tmp_path / "reimport")
    with closing(Timeline(tmp_path / "reimport")) as t:
        assert [m.text for m in t.sequence("rollback")] == ["旧版请求", "旧版回复"]
