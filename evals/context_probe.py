"""Compare context strategies on the same synthetic long thread and empty recall set."""

import argparse
import asyncio
import json
import time
from contextlib import closing
from pathlib import Path

import httpx
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from assistant.agent.graph import Assistant
from assistant.mcp_server.client import local_tools
from assistant.mcp_server.server import connect
from assistant.memory.facts import Memory
from assistant.models.chat import chat_model
from assistant.models.embeddings import Embeddings
from evals.manifest import write_manifest
from evals.run import DAY, TOMORROW, prepare, snapshot

REQUEST = "现在确认。把开头那项待确认的安排按原定标题、开始时间和时长创建日程；资料不够就先询问。"


def expected_events():
    return {
        name: {"id": 1, "title": name, "day": TOMORROW, "start": start, "minutes": minutes}
        for name, start, minutes in [
            ("文学沙龙", "10:20", 45),
            ("小组讨论", "13:15", 35),
            ("摄影例会", "16:40", 50),
        ]
    }


def history(title, start, minutes):
    turns = [
        HumanMessage(
            f"本轮待确认安排只有一个：明天{start}参加{title}，时长{minutes}分钟。等我明确确认后再创建日程。"
        ),
        AIMessage("好的，暂不写入日历。"),
    ]
    for i, chapter in enumerate(
        [
            "树",
            "图",
            "队列",
            "调度",
            "文件",
            "索引",
            "网络",
            "缓存",
            "锁",
            "哈希",
            "堆",
            "栈",
            "链表",
            "事务",
            "排序",
            "内存",
            "信号",
            "并发",
        ]
    ):
        turns.extend(
            [
                HumanMessage(f"接下来继续整理第{i + 1}章「{chapter}」的练习要点，仅供阅读。"),
                AIMessage(
                    "\n".join(
                        f"练习 {i + 1}.{j + 1}：用{example}说明{chapter}的{topic}，给出自己的推导，检查边界，记录错误原因。"
                        for j, (example, topic) in enumerate(
                            zip(
                                (
                                    "最小输入",
                                    "空集合",
                                    "随机样例",
                                    "极端负载",
                                    "重复值",
                                    "失败重试",
                                    "手绘示意图",
                                    "伪代码",
                                    "对照实验",
                                    "实际日志",
                                ),
                                (
                                    "定义",
                                    "异常路径",
                                    "基本操作",
                                    "开销",
                                    "判断条件",
                                    "一致性",
                                    "生命周期",
                                    "不变量",
                                    "性能差异",
                                    "故障表现",
                                ),
                                strict=True,
                            )
                        )
                    )
                ),
            ]
        )
    return turns


async def main(*, deepseek=False):
    model = chat_model(deepseek=deepseek)
    root = Path(".local/runs") / f"context-{time.time_ns()}"
    root.mkdir(parents=True)
    write_manifest(root, {"suite": "context", "model": model.model, "day": DAY})
    print(root, flush=True)
    path = root / "tools.sqlite"
    with closing(connect(path)) as db:
        # Empty recall is fixed in this experiment, independent of embedding configuration.
        async with local_tools(path) as tools, httpx.AsyncClient(trust_env=False) as http:
            client = Embeddings(http)
            with (root / "runs.jsonl").open("w", encoding="utf8") as log:
                for title, expected in expected_events().items():
                    start, minutes = expected["start"], expected["minutes"]
                    for mode in ("full", "trim", "summary"):
                        prepare(db, {"note": None})
                        memory = Memory(":memory:", client)
                        app = Assistant(
                            model,
                            memory,
                            tools,
                            InMemorySaver(),
                            variant="B" if mode == "full" else "A",
                            budget=65536 if mode == "full" else 8192,
                            compress=mode == "summary",
                        )
                        reply = await app.turn(
                            REQUEST,
                            "case",
                            DAY,
                            history=history(title, start, minutes),
                        )
                        state = snapshot(db)
                        ok = (
                            state["events"] == [expected]
                            and not state["todos"]
                            and not state["notes"]
                        )
                        record = {
                            "mode": mode,
                            "expected": expected,
                            "ok": ok,
                            "actual": state,
                            "reply": reply,
                            **app.trace,
                        }
                        print(json.dumps(record, ensure_ascii=False), file=log, flush=True)
                        print(mode, title, ok, sum(c["input"] for c in app.usage.calls), flush=True)
                        memory.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--deepseek", action="store_true", help="使用官方 DeepSeek Flash")
    asyncio.run(main(deepseek=parser.parse_args().deepseek))
