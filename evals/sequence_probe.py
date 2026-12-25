"""Offline paired probe against v0.0.5 using synthetic requests only."""

import asyncio
import json
import sqlite3
import subprocess
import sys
from contextlib import closing, nullcontext
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from zipfile import ZipFile


async def run(mode, base):
    sys.path.insert(0, base)
    from langchain_core.messages import AIMessage
    from langchain_core.tools import StructuredTool

    if mode != "baseline":
        from assistant.agent.graph import Assistant
    else:
        from assistant.graph import Assistant

    if mode != "baseline":
        from assistant.memory.facts import Memory
    else:
        from assistant.memory import Memory
    if mode != "baseline":
        from assistant.conversations.timeline import Timeline
    else:
        from assistant.timeline import Timeline
    from evals.timeline_probe import FixedEmbedding, FixedReply

    class Model(FixedReply):
        async def ainvoke(self, messages):
            if (
                messages[-1].type == "human"
                and "负责提取" not in messages[0].text
                and "只保留仍然有效" not in messages[0].text
            ):
                return AIMessage(
                    "",
                    tool_calls=[{"name": "todo_list", "args": {}, "id": messages[-1].id}],
                    usage_metadata={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
                )
            return await super().ainvoke(messages)

    async def todo_list():
        """查询待办。"""
        return '{"todos":[]}'

    tool = StructuredTool.from_function(coroutine=todo_list).model_copy(
        update={"args_schema": {"type": "object", "properties": {}}}
    )
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        if mode == "on":
            from assistant.inspection import traces as inspector

            inspector.configure(root, True)
        with (
            closing(Timeline(root)) as tl,
            closing(Memory(root / "memory.sqlite", FixedEmbedding())) as mem,
        ):
            app = Assistant(Model(), mem, {"todo_list": tool}, None, timeline=tl)
            results = []
            latencies = []
            restore = []
            for n in range(1, 1001):
                start = perf_counter()
                tl.restore("列出我的待办事项", "2026-12-20")
                restore.append(1000 * (perf_counter() - start))
                start = perf_counter()
                with (
                    inspector.capture(root, "main", str(n), False)
                    if mode == "on"
                    else nullcontext()
                ):
                    await app.turn("列出我的待办事项", "web:main", "2026-12-20", source=str(n))
                latencies.append(1000 * (perf_counter() - start))
                if n in (100, 500, 1000):
                    sizes = {}
                    for path in root.glob("*.sqlite"):
                        with closing(sqlite3.connect(path)) as db:
                            sizes[path.stem] = db.execute(
                                "SELECT page_count*page_size/1024 FROM pragma_page_count(),pragma_page_size()"
                            ).fetchone()[0]
                    results.append(
                        {
                            "turns": n,
                            "storage_KiB": sizes,
                            "median_ms": round(median(latencies), 2),
                            "restore_ms": round(median(restore), 2),
                            "estimated": app.trace["contexts"][-1]["estimated"],
                            "summaries": sum(c["stage"] == "summary" for c in app.usage.calls),
                            "extractions": sum(c["stage"] == "extract" for c in app.usage.calls),
                        }
                    )
            print(json.dumps({mode: results}), flush=True)


if __name__ == "__main__":
    if len(sys.argv) > 1:
        asyncio.run(run(*sys.argv[1:]))
    else:
        with TemporaryDirectory() as tmp:
            archive = Path(tmp) / "base.zip"
            subprocess.run(
                [
                    "git",
                    "archive",
                    "--format=zip",
                    "-o",
                    str(archive),
                    "v0.0.5",
                    "assistant",
                    "web",
                    "evals",
                ],
                check=True,
            )
            with ZipFile(archive) as z:
                z.extractall(tmp)
            for mode in ("baseline", "off", "on"):
                subprocess.run(
                    [
                        sys.executable,
                        __file__,
                        mode,
                        tmp if mode == "baseline" else str(Path.cwd()),
                    ],
                    check=True,
                )
