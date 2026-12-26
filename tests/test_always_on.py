"""Replay the two model mistakes caught in the synthetic acceptance run."""

import json
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

from langchain_core.messages import AIMessage

from assistant.agent import graph
from assistant.insights import worker as dreams
from assistant.insights.evidence import BEIJING
from assistant.mcp_server.client import local_tools
from evals.always_on import assess, run
from evals.timeline_probe import FixedReply


class Script(FixedReply):
    def __init__(self):
        self.day = str(datetime.now(BEIJING).date() + timedelta(days=2))

    async def ainvoke(self, messages):
        meta = {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}

        def call(name, args):
            return AIMessage(
                "", usage_metadata=meta, tool_calls=[{"name": name, "id": name, "args": args}]
            )

        def reply(text):
            return AIMessage(text, usage_metadata=meta)

        if "connect_sources" in messages[0].text:
            materials = json.loads(messages[-1].text)
            refs = [
                {"quote": key, "number": next(r["number"] for r in materials if key in r["text"])}
                for key in ("动态规划错题复盘", "算法面试动态规划错题")
            ]
            return call(
                "connect_sources",
                {
                    "insights": [
                        {
                            "conclusion": "动态规划复盘可结合错题笔记",
                            "evidence": refs,
                            "inferred": True,
                        }
                    ]
                },
            )
        if "负责提取" in messages[0].text:
            text = json.loads(messages[-1].text)["用户原文"]
            facts = []
            item = {
                "action": "add",
                "lifetime": "persistent",
                "key": "算法复习时间",
                "scope": "通用",
                "value": "九点复习算法",
                "labels": ["算法"],
                "evidence": "九点",
            }
            if text.startswith("请记住"):
                facts = [item]
            elif "90分钟" in text:
                facts = [
                    {
                        **item,
                        "key": "算法复习时长",
                        "scope": self.day,
                        "value": text,
                        "evidence": "90分钟",
                        "lifetime": "temporary",
                    }
                ]
            elif "忘掉" in text:
                facts = [{**item, "value": "", "action": "forget", "evidence": "忘掉"}]
            return call("record_facts", {"facts": facts, "clarify": ""})
        if messages[-1].type == "tool":
            if messages[-1].name == "calendar_create" and "算法复习" in messages[-1].text:
                return call(
                    "calendar_create",
                    {"title": "英语练习", "day": self.day, "start": "15:00", "minutes": 60},
                )
            if messages[-1].name == "note_save":
                return call("todo_create", {"title": "动态规划错题复盘", "event_id": 1})
            return reply("操作完成")
        text = messages[-1].text
        if "创建两条" in text:
            return call(
                "calendar_create",
                {"title": "算法复习", "day": self.day, "start": "09:00", "minutes": 60},
            )
        if "改成90分钟" in text:
            return call("calendar_update", {"event_id": 1, "minutes": 90})
        if "新增一篇" in text:
            return call(
                "note_save", {"title": "算法面试动态规划错题", "body": "背包问题的状态转移写错了"}
            )
        if "完成待办" in text:
            return call("todo_complete", {"todo_id": 1})
        if "忘掉" in text:
            return reply("已忘记九点")
        if "平时习惯几点" in text:
            assert "09:00" not in str(messages) and "九点" not in str(messages)
            return reply("没有默认时间")
        if "参考材料" in messages[0].text:
            return reply("建议从动态规划错题入手")
        return reply("收到")


async def test_acceptance_and_bad_reports(tmp_path, embeddings, monkeypatch):
    root = tmp_path / "case"
    root.mkdir()
    monkeypatch.setattr(
        graph, "classify", AsyncMock(side_effect=["chat", "explain", "task", "chat", "chat"])
    )

    @asynccontextmanager
    async def embed(**kwargs):
        yield embeddings

    for mod in (dreams, graph):
        monkeypatch.setattr(mod, "chat_model", lambda **kwargs: Script())
        monkeypatch.setattr(mod, "embedding_client", embed)
    async with AsyncExitStack() as stack:
        tools = None

        @asynccontextmanager
        async def cached_tools(path, *, settings=None):
            nonlocal tools
            if tools is None:
                tools = await stack.enter_async_context(local_tools(path, settings=settings))
            yield tools

        monkeypatch.setattr(graph, "local_tools", cached_tools)
        assert await run(root) == 0
    folder = next(root.iterdir())
    import shutil

    relocated = tmp_path / "moved"
    shutil.copytree(folder, relocated)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://127.0.0.1:1/unconfigured_test")
    assert all(assess(relocated)["checks"].values())
    folder = relocated
    for n, reply in [("09", "尚未完成"), ("11", "早上九点")]:
        file = folder / f"{n}.json"
        row = json.loads(file.read_text(encoding="utf-8"))
        row["reply"] = reply
        file.write_text(json.dumps(row), encoding="utf-8")
    checks = assess(folder)["checks"]
    assert not checks["fresh"] and not checks["no_echo"]
    snapshot = folder / "assessment.json"
    saved = json.loads(snapshot.read_text("utf8"))
    snapshot.write_text(json.dumps({**saved, "run": None}), encoding="utf8")
    for i in range(4, 12):
        file = folder / f"{i:02d}.json"
        row = json.loads(file.read_text(encoding="utf-8"))
        row["state"]["events"][1]["minutes"] = 30
        file.write_text(json.dumps(row), encoding="utf-8")
    audit = assess(folder)
    assert not audit["checks"]["link"] and not audit["checks"]["consolidation"]
    assert audit["worker_status"] == "not_started" and audit["worker"] is None
