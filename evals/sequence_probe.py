"""Offline paired probe against v0.0.5 using synthetic requests only."""

import asyncio
import json
import subprocess
import sys
from contextlib import AsyncExitStack, closing, nullcontext
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from zipfile import ZipFile


async def run(mode, base):
    sys.path.insert(0, base)
    from langchain_core.messages import AIMessage
    from langchain_core.tools import StructuredTool

    if mode == "baseline":
        # Only the snapshot reader is shared with the old tag's isolated environment.
        sys.path.append(str(Path(__file__).resolve().parents[1]))
        from assistant.graph import Assistant
        from assistant.timeline import Timeline

        from assistant.memory import Memory
        from migrations.snapshot import logical_kib
    else:
        from assistant.agent.graph import Assistant
        from assistant.conversations.timeline import Timeline
        from assistant.database.engine import pooled_connections
        from assistant.memory.facts import Memory
        from evals.dao import storage_kib
        from evals.timeline_probe import temporary_profile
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
    async with AsyncExitStack() as stack:
        if mode != "baseline":
            await stack.enter_async_context(pooled_connections())
        tmp = stack.enter_context(
            temporary_profile() if mode != "baseline" else TemporaryDirectory()
        )
        root = Path(tmp)
        if mode == "on":
            from assistant.inspection import traces as inspector

            inspector.configure(root, True)
        with (
            closing(Timeline(root)) as tl,
            closing(
                Memory(root / "memory.sqlite" if mode == "baseline" else root, FixedEmbedding())
            ) as mem,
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
                    if mode == "baseline":
                        sizes = {path.stem: logical_kib(path) for path in root.glob("*.sqlite")}
                    else:
                        sizes = storage_kib(root)
                    results.append(
                        {
                            "turns": n,
                            "storage_KiB": sizes,
                            "storage_basis": "sqlite-pages"
                            if mode == "baseline"
                            else "postgresql-row",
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
                    "pyproject.toml",
                    "uv.lock",
                    "assistant",
                    "web",
                    "evals",
                ],
                check=True,
            )
            with ZipFile(archive) as z:
                z.extractall(tmp)
            for mode in ("baseline", "off", "on"):
                if mode == "baseline":
                    subprocess.run(
                        [
                            "uv",
                            "run",
                            "--project",
                            tmp,
                            "--locked",
                            "--no-dev",
                            "python",
                            __file__,
                            mode,
                            tmp,
                        ],
                        check=True,
                    )
                else:
                    subprocess.run([sys.executable, __file__, mode, str(Path.cwd())], check=True)
