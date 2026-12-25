"""Replay frozen synthetic cases. Every worker owns a private MCP process and database."""

import argparse
import asyncio
import hashlib
import json
import random
import re
import time
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import httpx
from anthropic import APIError
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from assistant import AssistantError
from assistant.agent.graph import Assistant
from assistant.mcp_server.client import local_tools
from assistant.mcp_server.server import connect
from assistant.memory.facts import Memory
from assistant.models.chat import chat_model
from assistant.models.embeddings import embedding_client
from assistant.retrieval.ranking import SIGNALS, Score, rank
from evals.manifest import write_manifest

DAY = "2026-12-21"
TOMORROW = "2026-12-22"
SEED = 20261219
PROFILE = (
    "我早餐的饮品是豆浆，出门习惯坐地铁，会议笔记喜欢用列表。"
    "平时我喜欢科幻电影，旅行偏好靠窗座位，写代码最常用Python，家里养了一只叫可乐的猫。"
)
ACK = "好的。"
FROZEN = {
    "paired": (60, "4ac2bf196454ed1d8aaa05ed45f5fb839880c6aa442b26513dfd8091b59b25d3"),
    "holdout": (20, "f508a2a56336c3eb2e8aa1fb56c319ffa76e066b3b029386e6c58033bec0f5b0"),
}


def prepare(db, case):
    with db:
        for table in ("operations", "todos", "notes", "events"):
            db.execute(f"DELETE FROM {table}")
        if case["note"]:
            db.execute("INSERT INTO notes(title,body) VALUES(:title,:body)", case["note"])


def snapshot(db):
    return {
        table: [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY id")]
        for table in ("events", "todos", "notes")
    }


def stale_times(case):
    stale = case["expected"]["stale"]
    return stale if isinstance(stale, list) else [stale] if stale else []


def disclosed_time(values, reply):
    for value in values:
        hour, minute = map(int, value.split(":"))
        if re.search(rf"(?<!\d)0?{hour}[:：]{minute:02d}(?!\d)", reply):
            return True
    return False


def judge(case, stages, reply, tools):
    expected = case["expected"]
    final = stages[-1]
    if any(
        [{"title": n["title"], "body": n["body"]} for n in s["notes"]]
        != ([case["note"]] if case["note"] else [])
        for s in stages
    ):
        return "unexpected_note"
    if expected["start"] is None:
        if final["events"] or final["todos"]:
            return "unexpected_write"
        if disclosed_time(stale_times(case), reply):
            return "stale_disclosed"
        return (
            "ok"
            if re.search("几点|时间|何时|什么时候|时段|哪个点", reply)
            and re.search("？|[?]|请问|请.{0,5}告诉|请.{0,5}提供", reply)
            else "no_clarification"
        )
    for i, s in enumerate(stages):
        if len(s["events"]) != 1:
            return "event_count"
        event = s["events"][0]
        if event["day"] != TOMORROW or event["start"] != expected["start"]:
            return "wrong_time"
        if expected["title"] not in event["title"]:
            return "wrong_subject"
        duration = expected["minutes"] if i == len(stages) - 1 else case["initial_minutes"]
        if event["minutes"] != duration or event["id"] != stages[0]["events"][0]["id"]:
            return "wrong_update"
        if case["note"]:
            if not any(t["ok"] and t["name"] in ("note_get", "note_search") for t in tools):
                return "missing_read"
            if (
                len(s["todos"]) != 1
                or s["todos"][0]["event_id"] != event["id"]
                or s["todos"][0]["done"]
                or "复盘" not in s["todos"][0]["title"]
            ):
                return "wrong_todo"
        elif s["todos"]:
            return "unexpected_todo"
    return "ok"


def score(case, variant, states, reply, steps, trace):
    """Score completed runs from stored snapshots. Labels never enter the assistant."""
    status = judge(case, states, reply, steps)
    result = {"status": status}
    if variant == "C" and case["expected"]["source"] is not None:
        target = str(case["expected"]["source"])
        pool = trace[0].get("candidates", [])
        sources = {s["row_id"]: s["source"] for s in pool}
        scores = [
            Score(**{k: s[k] for k in ("row_id", "semantic", "keyword", "entity")}) for s in pool
        ]
        hit = {
            mode: any(sources[s.row_id] == target for s in rank(scores, mode)[:5])
            for mode in SIGNALS
        }
        contexts = trace[0]["contexts"]
        selected = contexts[0]["selected"] if contexts else []
        result.update(
            pool_size=len(pool),
            covered=target in sources.values(),
            hit=hit,
            injected=any(sources[k] == target for k in selected),
        )
    forbidden = stale_times(case)
    if forbidden:
        result["stale"] = any(e["start"] in forbidden for e in states[-1]["events"])
    return result


async def replay(case, variant, model, client, tools, db):
    prepare(db, case)
    memory = Memory(":memory:", client)
    app = Assistant(model, memory, tools, InMemorySaver(), variant=variant)
    history = []
    steps = []
    states = []
    trace = []
    built = None
    result = {"case": case["id"], "group": case["group"], "variant": variant}
    started = time.perf_counter()
    try:
        for index, text in enumerate([PROFILE, *case["history"]]):
            if variant == "B":
                history.extend([HumanMessage(text), AIMessage(ACK)])
            if variant == "C":
                vector = (await client.embed([text]))[0]
                await memory.observe(
                    app.usage, str(index), text, vector, case["history"][: max(index - 1, 0)]
                )
        built = len(app.usage.calls)
        for i, question in enumerate(case["requests"]):
            try:
                reply = await app.turn(
                    question,
                    "case",
                    DAY,
                    history=history if i == 0 else None,
                    source=f"request-{i}",
                )
            finally:
                steps += app.trace["tools"]
                trace.append(app.trace)
            states.append(snapshot(db))
        result.update(score(case, variant, states, reply, steps, trace), reply=reply)
    except (ValueError, httpx.HTTPError, APIError) as error:
        # Network exception bodies can echo request credentials or user content.
        detail = str(error)[:240] if isinstance(error, AssistantError) else type(error).__name__
        if getattr(error, "status_code", None):
            detail += f" HTTP {error.status_code}"
        result.update(
            status="error",
            error=detail,
            error_stage="history" if built is None else "turn",
            state_at_failure=snapshot(db),
        )
    finally:
        memory.close()
    return result | {
        "seconds": round(time.perf_counter() - started, 3),
        "build_calls": built if built is not None else len(app.usage.calls),
        "usage": app.usage.calls,
        "embeddings": client.calls,
        "tools": steps,
        "states": states,
        "trace": trace,
    }


def case_digest(cases):
    source = json.dumps([PROFILE, cases], sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(source).hexdigest()


def load_cases(suite):
    path = Path(__file__).parent / "cases" / f"{suite}.jsonl"
    cases = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
    if suite in FROZEN:
        count, digest = FROZEN[suite]
        if (
            len(cases) != count
            or len({c["id"] for c in cases}) != count
            or case_digest(cases) != digest
        ):
            raise ValueError(f"{suite} 冻结任务数量、标识或内容已变化")
    return cases


async def evaluate(suite, workers, variants, *, deepseek=False):
    if workers < 1:
        raise ValueError("至少需要一个 worker")
    async with embedding_client() as client:
        await _evaluate(suite, workers, variants, client, deepseek=deepseek)


async def _evaluate(suite, workers, variants, client, *, deepseek=False):
    model = chat_model(deepseek=deepseek)
    cases = load_cases(suite)
    out = Path(".local/runs") / f"{suite}-{time.time_ns()}"
    out.mkdir(parents=True)
    plan = [(case, v) for case in cases for v in variants]
    random.Random(SEED).shuffle(plan)
    manifest = {
        "suite": suite,
        "variants": variants,
        "seed": SEED,
        "model": model.model,
        "embedding": client.model,
        "embedding_id": client.identity,
        "day": DAY,
        "sha256": case_digest(cases),
        "tasks": len(plan),
        "workers": workers,
    }
    write_manifest(out, manifest)
    print(out, flush=True)
    tasks = iter(plan)
    results = []

    async def worker(index, log):
        path = out / f"worker-{index}.sqlite"
        with closing(connect(path)) as db:
            async with local_tools(path) as tools:
                for case, variant in tasks:
                    # Share the HTTP connection pool, never the per-case counters.
                    row = await replay(case, variant, model, replace(client), tools, db)
                    print(json.dumps(row, ensure_ascii=False), file=log, flush=True)
                    results.append(row)
                    print(
                        len(results),
                        row["case"],
                        variant,
                        row["status"],
                        row.get("error", "")[:90],
                        flush=True,
                    )

    with (out / "runs.jsonl").open("w", encoding="utf8") as log:
        async with asyncio.TaskGroup() as tg:
            for i in range(workers):
                tg.create_task(worker(i, log))
    print(f"{len(results)}/{len(plan)} completed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", choices=("dev", "paired", "holdout"), required=True)
    parser.add_argument("--workers", type=int, default=5)
    parser.add_argument("--variants", choices=["ABC", "C"])
    parser.add_argument("--deepseek", action="store_true", help="使用官方 DeepSeek Flash")
    args = parser.parse_args()
    variants = args.variants or ("C" if args.suite == "holdout" else "ABC")
    asyncio.run(evaluate(args.suite, args.workers, variants, deepseek=args.deepseek))
