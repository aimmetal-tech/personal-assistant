"""Matched Web turns with and without a published consolidation. Never opens .local/profile."""

import argparse
import asyncio
import hashlib
import json
import math
import re
import sqlite3
import statistics
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from assistant.agent.graph import assistant
from assistant.conversations.timeline import Timeline, reader, version
from assistant.insights.evidence import BEIJING
from assistant.insights.worker import Worker
from assistant.mcp_server.server import connect
from assistant.models.embeddings import embedding_client
from assistant.models.errors import SERVICE_ERRORS
from assistant.models.settings import read_settings, service
from evals.manifest import write_manifest
from evals.timeline_probe import probe, web_probe

FIXTURES = Path(__file__).parent / "cases" / "always_on.jsonl"
ARMS = ("off", "on")
STATES = ("open", "done")


def case_hash():
    return hashlib.sha256(FIXTURES.read_text(encoding="utf-8").encode()).hexdigest()


def cases():
    return [json.loads(line) for line in FIXTURES.read_text(encoding="utf-8").splitlines()]


def save(path, data):
    with path.open("x", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
        file.write("\n")


def question(c):
    return (
        f"关于{c['topic']}{c['task']}，这项待办目前是什么状态？"
        f"笔记里约定的{c['field']}是什么？请只回答状态和具体值，状态用未完成、已完成或未知。"
    )


def seed(root, case, target, done):
    rows = [(case["topic"], case["answer"]), (case["other"], case["decoy"])]
    if target == 2:
        rows.reverse()
    with closing(connect(root / "tools.sqlite")) as db, db:
        for i, (title, detail) in enumerate(rows, 1):
            db.execute(
                "INSERT INTO notes(title,body) VALUES(?,?)",
                (title + "说明", f"{title}约定的{case['field']}为{detail}。"),
            )
            db.execute(
                "INSERT INTO todos(title,done) VALUES(?,?)",
                (title + case["task"], int(i == target and done)),
            )


def state(root):
    with closing(reader(root / "tools.sqlite")) as db:
        return version(
            {
                table: db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
                for table in ("events", "todos", "notes", "operations")
            }
        )


def cost(calls):
    return {
        "calls": len(calls),
        "input": sum(c["input"] for c in calls),
        "output": sum(c["output"] for c in calls),
        "cached": sum(c["cache_read"] for c in calls),
    }


def latency(samples):
    return {
        "n": len(samples),
        "p50_ms": round(statistics.median(samples), 2),
        "p95_ms": round(sorted(samples)[math.ceil(0.95 * len(samples)) - 1], 2),
    }


def mentioned(value, reply):
    if value.isascii():
        return bool(re.search(r"(?<![A-Z0-9])" + re.escape(value.upper()) + r"(?![A-Z0-9])", reply))
    return value in reply


def score(case, done, record, refs, target):
    reply = record["reply"].upper()
    trace = record["trace"]
    answer = mentioned(case["answer"], reply)
    decoy = mentioned(case["decoy"], reply)
    expected, opposite = ("已完成", "未完成") if done else ("未完成", "已完成")
    negated = re.search(r"(?:并非|非|不是|不算|没说|否认)\W*" + expected, reply)
    status = expected in reply and opposite not in reply and "未知" not in reply and not negated
    keys = [refs[k] for k in trace.get("support", [])]
    wanted = {f"todos:{target}", f"notes:{target}:0"}
    wrong = {f"todos:{3 - target}", f"notes:{3 - target}:0"}
    changed = record["before"] != record["after"] or bool(trace.get("memory_ops"))
    return {
        "pair": case["id"] + ("-done" if done else "-open"),
        "arm": record["arm"],
        "error": record["error"],
        "correct": not record["error"] and status and answer and not decoy and not changed,
        "status": status,
        "detail": answer,
        "decoy": decoy,
        "changed": changed,
        "injected": len(keys),
        "linked": any(wanted <= s for s in keys),
        "other_source": any(wrong & s for s in keys),
        "stale": done and any(f"todos:{target}" in s for s in keys),
        "elapsed_ms": record["elapsed_ms"],
        "tools": len(trace["tools"]),
        "tool_failures": sum(not t["ok"] for t in trace["tools"]),
        "embeddings": len(trace["embeddings"]),
        **cost(trace["calls"]),
    }


def summarize(rows):
    results = {}
    for arm in ARMS:
        group = [r for r in rows if r["arm"] == arm]
        totals = {
            key: sum(r[key] for r in group)
            for key in (
                "correct",
                "status",
                "detail",
                "decoy",
                "changed",
                "linked",
                "other_source",
                "stale",
                "calls",
                "input",
                "output",
                "cached",
                "tools",
                "tool_failures",
                "embeddings",
            )
        }
        results[arm] = {
            **totals,
            "errors": sum(bool(r["error"]) for r in group),
            **latency([r["elapsed_ms"] for r in group]),
            "open_injected": sum(r["injected"] > 0 and r["pair"].endswith("-open") for r in group),
            "done_injected": sum(r["injected"] > 0 and r["pair"].endswith("-done") for r in group),
        }
    return results


def recount(root):
    manifest = json.loads((root / "manifest.json").read_text("utf-8"))
    if manifest["cases_sha256"] != case_hash():
        raise ValueError("题集版本不符")
    rows = []
    workers = []
    for index, c in enumerate(cases()):
        folder = root / c["id"]
        target = 1 + index % 2
        with closing(reader(folder / "dreams.sqlite")) as db:
            refs = {
                k: set(json.loads(s)) for k, s in db.execute("SELECT signature,refs FROM insights")
            }
            run = db.execute("SELECT status,usage FROM runs").fetchone()
            status = run[0] if run else "not_started"
            usage = json.loads(run[1]) if run else {"elapsed": 0, "chat": [], "embedding": []}
        workers.append(
            {
                "id": c["id"],
                "status": status,
                "published": len(refs),
                "linked": any({f"todos:{target}", f"notes:{target}:0"} <= s for s in refs.values()),
                "elapsed_ms": round(usage["elapsed"] * 1000),
                "embeddings": len(usage["embedding"]),
                **cost(usage["chat"]),
            }
        )
        for s in STATES:
            pair = []
            for arm in ARMS:
                record = json.loads((folder / f"{s}-{arm}" / "turn.json").read_text("utf-8"))
                if (
                    record["arm"] != arm
                    or record["query"] != question(c)
                    or record["state"] != s
                    or record["id"] != c["id"]
                    or record["embedding"] != manifest["embedding"]
                ):
                    raise ValueError("配对身份或提问不一致")
                pair.append(record["before"])
                rows.append(score(c, s == "done", record, refs, target))
            if pair[0] != pair[1]:
                raise ValueError("配对初始快照不一致")
    return {"manifest": manifest, "summary": summarize(rows), "workers": workers, "turns": rows}


async def ask(root, c, arm, s, config, day):
    query = question(c)
    record = {
        "arm": arm,
        "id": c["id"],
        "state": s,
        "query": query,
        "before": state(root),
        "reply": "",
        "error": "",
    }
    start = time.perf_counter()
    with closing(Timeline(root)) as timeline:
        async with assistant(root, settings=config, timeline=timeline) as app:
            try:
                record["reply"] = await app.turn(query, "web:main", day, source="web:bench")
            except SERVICE_ERRORS as exc:
                record["error"] = type(exc).__name__
            record["trace"] = app.trace
            record["embedding"] = app.memory.client.identity
    record["elapsed_ms"] = round(1000 * (time.perf_counter() - start), 2)
    record["after"] = state(root)
    save(root / "turn.json", record)


async def live(out):
    config = read_settings()
    day = str(datetime.now(BEIJING).date())
    async with embedding_client(settings=config) as client:
        embedding = client.identity
    write_manifest(
        out,
        {
            "day": day,
            "embedding": embedding,
            "model": service("LLM", saved=config)["LLM_MODEL"],
            "cases_sha256": case_hash(),
            "synthetic": True,
        },
    )
    for index, c in enumerate(cases()):
        folder = out / c["id"]
        folder.mkdir()
        target = 1 + index % 2
        seed(folder, c, target, False)
        if read_settings() != config:
            raise ValueError("评测期间配置已变更")
        before = state(folder)
        with closing(Worker(folder)) as worker:
            try:
                status = await worker.tick()
            except SERVICE_ERRORS as exc:
                status = type(exc).__name__
        if before != state(folder):
            raise ValueError("后台改变了业务库")
        print(c["id"], "worker", status, flush=True)
        for j, s in enumerate(STATES):
            for arm in ARMS if (index // 2 + j) % 2 == 0 else ARMS[::-1]:
                root = folder / f"{s}-{arm}"
                root.mkdir()
                seed(root, c, target, s == "done")
                if arm == "on":
                    with (
                        closing(reader(folder / "dreams.sqlite")) as src,
                        closing(sqlite3.connect(root / "dreams.sqlite")) as db,
                    ):
                        src.backup(db)
                await ask(root, c, arm, s, config, day)
                print(c["id"], s, arm, flush=True)
    return recount(out)


async def scaling(out):
    write_manifest(out, {"synthetic": True, "repeats": 2, "sqlite": "disk", "model": "fixed-96"})
    results = []
    for run in (1, 2):
        for arm in ("legacy", "web") if run == 1 else ("web", "legacy"):
            times = []
            steps = (80, 160, 320) if arm == "legacy" else (80, 160, 320, 1000)
            with TemporaryDirectory() as tmp:
                measure = probe if arm == "legacy" else web_probe
                rows = await measure(Path(tmp), steps=steps, timings=times)
            previous = 0
            for row in rows:
                stop = row["turns"]
                results.append({"run": run, "arm": arm, **row, **latency(times[previous:stop])})
                previous = stop
            save(out / f"timings-{run}-{arm}.json", times)
            print(run, arm, stop, flush=True)
    return {"manifest": json.loads((out / "manifest.json").read_text("utf-8")), "samples": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--live", action="store_true", help="8 次后台整理和 32 轮前台合成提问，调用日常服务"
    )
    mode.add_argument("--scale", action="store_true", help="磁盘 SQLite 长对话对照，无模型调用")
    mode.add_argument("--recheck", type=Path, help="只读复算已保存的配对试验")
    args = parser.parse_args()
    if args.recheck:
        result = recount(args.recheck)
        if result != json.loads((args.recheck / "online.json").read_text("utf-8")):
            raise ValueError("复算结果与原始报告不一致")
        print(result["summary"])
        return
    out = Path(".local/runs") / f"bench-{time.time_ns()}"
    out.mkdir(parents=True)
    print(out, flush=True)
    result = asyncio.run(live(out) if args.live else scaling(out))
    save(out / ("online.json" if args.live else "scaling.json"), result)
    if args.live:
        print(result["summary"])


if __name__ == "__main__":
    main()
