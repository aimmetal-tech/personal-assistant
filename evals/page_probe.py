"""Offline paired Web page replay against the local v0.0.6 tag."""

import asyncio
import json
import subprocess
import sys
from contextlib import AsyncExitStack, closing
from datetime import date, timedelta
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from zipfile import ZipFile


def digest(day):
    entries = [
        {
            "title": f"第{i}项公开动态",
            "source": "测试订阅",
            "link": f"https://example.invalid/{day}/{i}",
            "summary": "这是合成新闻，用于对比日报与普通对话在消息窗口中的占用。" * 5,
        }
        for i in range(1, 9)
    ]
    body = "\n\n".join(
        ["## 每日资讯 · " + day]
        + [
            f"**[{item['title']}]({item['link']})** · {item['source']}\n{item['summary']}"
            for item in entries
        ]
    )
    return body, entries


async def run(base, version, reports):
    sys.path.insert(0, base)
    from langchain_core.messages import AIMessageChunk
    from langchain_core.tools import StructuredTool

    if version == "current":
        from assistant.agent.graph import Assistant
        from assistant.context.messages import estimate, render
        from assistant.conversations.page import PageContext
        from assistant.conversations.timeline import Timeline
        from assistant.database.engine import pooled_connections
        from assistant.memory.facts import Memory
        from assistant.models.settings import UserSettings
        from evals.timeline_probe import temporary_profile
    else:
        from assistant.graph import Assistant
        from assistant.settings import UserSettings
        from assistant.timeline import Timeline

        from assistant.context import estimate, render
        from assistant.memory import Memory
    from evals.timeline_probe import FixedReply

    class Script(FixedReply):
        summary_input = 0

        async def ainvoke(self, messages):
            self.summary_input += estimate(render(messages))
            return await super().ainvoke(messages)

        async def astream(self, messages):
            query = messages[-1].type == "human" and messages[-1].text == "列出我的待办"
            yield AIMessageChunk(
                content="" if query else "这周先准备提纲，完成后再补充细节。" * 3,
                tool_call_chunks=[
                    {"id": messages[-1].id, "name": "todo_list", "args": "{}", "index": 0}
                ]
                if query
                else [],
                usage_metadata={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
                response_metadata={"stop_reason": "tool_use" if query else "end_turn"},
            )

    class TimedTimeline(Timeline):
        def restore(self, *args):
            start = perf_counter()
            state = super().restore(*args)
            self.restore_ms = (perf_counter() - start) * 1000
            return state

    class TimedAssistant(Assistant):
        async def build(self, state):
            start = perf_counter()
            result = await super().build(state)
            self.build_ms += (perf_counter() - start) * 1000
            return result

    async def todo_list():
        """查询待办。"""
        return '{"todos":[]}'

    tool = StructuredTool.from_function(coroutine=todo_list).model_copy(
        update={"args_schema": {"type": "object", "properties": {}}}
    )
    async with AsyncExitStack() as stack:
        if version == "current":
            await stack.enter_async_context(pooled_connections())
        tmp = stack.enter_context(
            temporary_profile() if version == "current" else TemporaryDirectory()
        )
        t = stack.enter_context(closing(TimedTimeline(Path(tmp))))
        memory = stack.enter_context(
            closing(Memory(Path(tmp) if version == "current" else ":memory:", None))
        )
        t.on_activity = lambda _: None
        model = Script()
        app = TimedAssistant(
            model,
            memory,
            {"todo_list": tool},
            None,
            variant="A",
            budget=16384,
            timeline=t,
            settings=UserSettings(),
        )
        latency = []
        visible = []
        inputs = 0
        for i in range(1, 1001):
            day = (date(2026, 1, 1) + timedelta(days=(i - 1) // 20)).isoformat()
            if reports and i % 20 == 1:
                body, entries = digest(day)
                kwargs = {"presentation": {"entries": entries}} if version == "current" else {}
                seq = t.add_exchange("digest:" + day, day, "", body, **kwargs)
                visible = [{"seq": seq, "role": "assistant"}]
            if version == "current":
                t.page_context = PageContext.parse(
                    {"visible_messages": visible[-4:], "activity": "等你开口", "sidebar": True}
                )
            text = "列出我的待办" if i % 10 == 0 else f"这是合成讨论第{i}轮，帮我安排这周的计划。"
            app.build_ms = 0
            await app.turn(text, "web:main", day, source="turn-" + str(i))
            latency.append(t.restore_ms + app.build_ms)
            inputs += sum(c["estimated"] for c in app.trace["contexts"])
            seq = (
                t.reply_status("turn-" + str(i))[0]
                if version == "current"
                else t.history()["turns"][-1]["seq"]
            )
            visible = visible[-2:] + [{"seq": seq, "role": role} for role in ("user", "assistant")]
        calls = app.usage.calls
        assert sum(c["stage"] == "decision" for c in calls) == 1100
        done = 0
        before = None
        while True:
            page = t.history(before)
            done += sum(turn["status"] == "done" for turn in page["turns"])
            before = page["next_before"]
            if before is None:
                break
        assert done == (1050 if reports else 1000)
        print(
            json.dumps(
                {
                    "version": version,
                    "digests": 50 if reports else 0,
                    "decision_estimated": inputs,
                    "summary_estimated": model.summary_input,
                    "summaries": sum(c["stage"] == "summary" for c in calls),
                    "median_ms": round(median(latency), 2),
                    "p95_ms": round(sorted(latency)[949], 2),
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    if len(sys.argv) > 1:
        asyncio.run(run(sys.argv[1], sys.argv[2], sys.argv[3] == "reports"))
    else:
        with TemporaryDirectory() as temp:
            archive = Path(temp) / "baseline.zip"
            subprocess.run(
                [
                    "git",
                    "archive",
                    "--format=zip",
                    "-o",
                    str(archive),
                    "v0.0.6",
                    "pyproject.toml",
                    "uv.lock",
                    "assistant",
                    "web",
                    "evals",
                ],
                check=True,
            )
            with ZipFile(archive) as z:
                z.extractall(temp)
            for scenario in ("reports", "plain"):
                for version, root in [("v0.0.6", temp), ("current", str(Path.cwd()))]:
                    command = (
                        [sys.executable]
                        if version == "current"
                        else [
                            "uv",
                            "run",
                            "--project",
                            root,
                            "--locked",
                            "--no-dev",
                            "python",
                        ]
                    )
                    subprocess.run([*command, __file__, root, version, scenario], check=True)
