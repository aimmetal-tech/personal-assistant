"""Offline continuous-dialogue regression probe. Never opens the user's profile."""

import asyncio
import json
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np
from langchain_core.messages import AIMessage

from assistant.agent.graph import Assistant, valid_history
from assistant.conversations.timeline import Timeline
from assistant.database.dao import reset_account
from assistant.database.engine import pooled_connections
from assistant.memory.facts import Memory
from evals import dao


class FixedEmbedding:
    model = identity = "static"
    calls = ()

    async def embed(self, texts):
        return np.array([[1, 0]] * len(texts), dtype=np.float32)


class FixedReply:
    def bind_tools(self, *args, **kwargs):
        return self

    async def ainvoke(self, messages):
        if "负责提取" in messages[0].text:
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
        answer = (
            "本轮没有新增待办，已核对。"
            if "只保留仍然有效的约束" in messages[0].text
            else "离线模拟的短回复，用于检查长期对话摘要触发之后的检查点占用情况。" * 3
        )
        return AIMessage(
            answer, usage_metadata={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}
        )


@contextmanager
def temporary_profile():
    with TemporaryDirectory() as folder:
        root = Path(folder)
        try:
            yield root
        finally:
            reset_account(root)


@pooled_connections()
async def probe(root=None, *, steps=(40, 80, 160), timings=None):
    from assistant.checkpoints.saver import CheckpointSaver

    if root is None:
        with temporary_profile() as folder:
            return await probe(folder, steps=steps, timings=timings)
    with closing(Memory(root, FixedEmbedding())) as memory:
        app = Assistant(FixedReply(), memory, {}, CheckpointSaver(root))
        empty = dao.checkpoint_bytes(root)
        rows = []
        for i in range(1, steps[-1] + 1):
            start = perf_counter()
            await app.turn("列出我的待办事项", "web:main", "2026-12-20", source=f"fake-{i:04d}")
            elapsed = perf_counter() - start
            if timings is not None:
                timings.append(elapsed * 1000)
            if i not in steps:
                continue
            state = (await app.graph.aget_state({"configurable": {"thread_id": "web:main"}})).values
            visible = valid_history(state["messages"], state["dependencies"], {"fake-0002"})
            total, saved, writes = dao.checkpoint_stats(root)
            rows.append(
                {
                    "turns": i,
                    "messages": len(state["messages"]),
                    "turn_ms": round(elapsed * 1000, 2),
                    "bytes": total,
                    "net": total - empty,
                    "checkpoints": saved,
                    "writes": writes,
                    "summaries": sum(c["stage"] == "summary" for c in app.usage.calls),
                    "after_revoke": [
                        sum(m.type == role for m in visible) for role in ("human", "ai")
                    ],
                }
            )
        return rows


@pooled_connections()
async def web_probe(root, *, steps=(40, 80, 160), timings=None):
    rows = []
    with (
        closing(Memory(root, FixedEmbedding())) as memory,
        closing(Timeline(root)) as tl,
    ):
        app = Assistant(FixedReply(), memory, {}, None, timeline=tl)

        empty = dao.checkpoint_bytes(root)
        for i in range(1, steps[-1] + 1):
            start = perf_counter()
            await app.turn("列出我的待办事项", "web:main", "2026-12-20", source=f"fake-{i:04d}")
            elapsed = perf_counter() - start
            if timings is not None:
                timings.append(elapsed * 1000)
            if i in steps:
                size, history, state = dao.web_stats(root)
                rows.append(
                    {
                        "turns": i,
                        "turn_ms": round(elapsed * 1000, 2),
                        "bytes": size,
                        "net": size - empty,
                        "history_bytes": history,
                        "state_bytes": state,
                        "summaries": sum(c["stage"] == "summary" for c in app.usage.calls),
                    }
                )
        dao.revoke_source(root, "fake-0002")
        # Page through the full public timeline, excluding the revoked message.
        before = None
        visible = []
        while True:
            page = tl.history(before)
            visible += page["turns"]
            before = page["next_before"]
            if before is None:
                break
        rows[-1]["after_revoke"] = [
            len({v["seq"] for v in visible}),
            sum(v["reply"] is not None for v in visible),
        ]
        return rows


if __name__ == "__main__":
    with temporary_profile() as folder:
        print(
            json.dumps(
                {"legacy": asyncio.run(probe()), "web": asyncio.run(web_probe(folder))},
                indent=2,
            )
        )
