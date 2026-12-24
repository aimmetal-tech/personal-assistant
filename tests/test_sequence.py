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
