from contextlib import closing

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from assistant.timeline import Conflict, Timeline


def test_sequence(tmp_path):
    with closing(Timeline(tmp_path)) as t:
        t.add_exchange("digest:x", "today", "", "日报")
        state = t.begin("q", "新闻", "today")
        call = AIMessage("调用", tool_calls=[{"name": "rss_read", "args": {}, "id": "a"}])
        t.record_batch("q", call, [ToolMessage("内容", name="rss_read", tool_call_id="a")])
        t.finish({**state, "source": "q", "messages": [AIMessage("回复")], "dependencies": {}})
        t.db.execute("DELETE FROM web_migrations")
        t.db.commit()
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

    from assistant.context import compose, turns

    with closing(Timeline(tmp_path)) as t:
        t.add_exchange("greeting:test", "day", "", "你好")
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
            assert "结尾" in ctx.messages[2].text and "最近日报" not in ctx.messages[0].text
            assert len(turns(ctx.messages[1:])) == 4


async def test_read_compressed_tools(tmp_path):
    import json

    from langchain_core.tools import ToolException

    from assistant.webtools import web_tools

    with closing(Timeline(tmp_path)) as t:
        state = t.begin("q", "新闻", "today")
        t.record_batch(
            "q",
            AIMessage("", tool_calls=[{"name": "rss_read", "args": {}, "id": "x"}]),
            [ToolMessage("真实工具结果", name="rss_read", tool_call_id="x")],
        )
        t.finish({**state, "source": "q", "messages": [AIMessage("答")], "dependencies": {}})
        with t.db:
            t.db.execute("UPDATE conversations SET through_seq=1,summary='已压缩'")
        assert not t.restore("查询", "today")["messages"]
        tools = web_tools(t, {})
        hits = json.loads(await tools["history_search"].ainvoke({"query": "工具结果"}))
        args = {"message_id": hits[0]["id"]}
        assert "真实工具结果" in await tools["history_tools"].ainvoke(args)
        with closing(Timeline(tmp_path, t.create_side())) as side:
            side.restore("test", "today")
            with pytest.raises(ToolException):
                await web_tools(side, {})["history_read"].ainvoke(args)
