import json
from contextlib import closing

import pytest
from langchain_core.messages import AIMessageChunk, HumanMessage

from assistant import inspector
from assistant.context import compose
from assistant.graph import Assistant
from assistant.memory import Memory
from assistant.page import PageContext
from assistant.timeline import Timeline
from evals.timeline_probe import FixedReply


@pytest.mark.parametrize("compressed", [False, True])
async def test_digest_source_in_model_and_inspector(tmp_path, compressed):
    class Script(FixedReply):
        async def astream(self, messages):
            assert "发送时的当前页面" in messages[0].text
            assert "daily_digest" in messages[0].text
            first = messages[-1].type == "human"
            if first:
                assert all("完整新闻细节" not in m.text for m in messages)
            else:
                assert messages[-1].name == "digest_read" and "完整新闻细节" in messages[-1].text
            yield AIMessageChunk(
                content="" if first else "回答",
                tool_call_chunks=[
                    {
                        "name": "digest_read",
                        "args": json.dumps({"message_id": mid, "item": 2}),
                        "id": "read2",
                        "index": 0,
                    }
                ]
                if first
                else [],
                usage_metadata={"input_tokens": 3, "output_tokens": 1, "total_tokens": 4},
                response_metadata={"stop_reason": "tool_use" if first else "end_turn"},
            )

    inspector.configure(tmp_path, True)
    with closing(Timeline(tmp_path)) as t, closing(Memory(tmp_path / "memory.sqlite", None)) as mem:
        seq = t.add_exchange(
            "digest:a",
            "day",
            "",
            "完整新闻细节",
            presentation={
                "entries": [
                    {"title": "第一条", "summary": "略"},
                    {"title": "第二条", "summary": "完整新闻细节"},
                ]
            },
        )
        mid = t.sequence("digest:a")[0].additional_kwargs["message_id"]
        if compressed:
            with t.db:
                t.db.execute("UPDATE conversations SET through_seq=?,summary='昨日有日报'", (seq,))
        t.page_context = PageContext.parse({"quoted_message": {"seq": seq, "role": "assistant"}})
        t.on_activity = lambda stage: None
        app = Assistant(Script(), mem, {}, None, variant="A", budget=16384, timeline=t, settings={})
        with inspector.capture(tmp_path, "main", "question", False):
            assert await app.turn("展开第二条", "main", "day", source="question") == "回答"
        events = inspector.detail(tmp_path, inspector.groups(tmp_path)[0]["id"], False)
        contexts = [e for e in events if e["stage"] == "context"]
        assert len(contexts) == 2
        for event in contexts:
            assert event["page"]["quoted_message"]["message_id"] == mid
            if compressed:
                assert not event["cards"]
            else:
                assert event["cards"][0]["items"][0]["tool_name"] == "digest_read"
        assert [e["name"] for e in events if e["stage"] == "tool"] == ["digest_read"]
        assert [m.type for m in t.sequence("question")] == ["human", "ai", "tool", "ai"]


async def test_page_budget_preserves_locator_and_active_request():
    page = {
        "visible_messages": [
            {
                "role": "assistant",
                "message_id": 12,
                "tool_name": "history_read",
                "excerpt": "甲" * 2000,
            }
        ],
        "quoted_message": {
            "role": "user",
            "message_id": 10,
            "excerpt": "乙" * 1500,
            "tool_name": "history_read",
        },
    }
    ctx = await compose(
        None, [HumanMessage("继续")], [], "", 0, "", 0, budget=900, web=True, page=page
    )
    assert ctx.estimated <= 900
    assert "excerpt" not in str(ctx.page)
    assert ctx.page["quoted_message"]["message_id"] == 10
    assert ctx.messages[-1].text == "继续"
    assert "excerpt" in str(page)


async def test_tight_page_budget_trims_viewport_before_quote_and_preview():
    page = {
        "visible_messages": [
            {"role": "assistant", "message_id": n, "tool_name": "history_read"} for n in range(32)
        ],
        "quoted_message": {"role": "user", "message_id": 10, "tool_name": "history_read"},
        "last_preview": {
            "tool_name": "preview_read",
            "arguments": {"file_id": "doc", "version": 1, "page": 5},
        },
    }
    request = HumanMessage("x" * 34800)
    ctx = await compose(None, [request], [], "", 3500, "", 0, budget=16384, web=True, page=page)
    assert ctx.estimated <= 16384 and ctx.messages[-1] == request
    assert len(ctx.page["visible_messages"]) < 32 and ctx.page["visible_truncated"]
    assert ctx.page["quoted_message"] == page["quoted_message"]
    assert ctx.page["last_preview"] == page["last_preview"]
    assert len(page["visible_messages"]) == 32
