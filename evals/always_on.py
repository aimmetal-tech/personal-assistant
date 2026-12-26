"""One live synthetic Web-runtime walkthrough. No personal profile or judge inputs."""

import argparse
import asyncio
import hashlib
import json
import re
import time
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path

from assistant.agent.graph import assistant
from assistant.conversations.timeline import Timeline
from assistant.insights.evidence import BEIJING
from assistant.insights.worker import Worker
from assistant.models.errors import SERVICE_ERRORS, error_message
from assistant.models.settings import read_settings, service
from evals.dao import memory_state, worker_state
from evals.manifest import write_manifest
from evals.run import snapshot


def _evidence(root, *, memory, legacy=False):
    refs, run = worker_state(root, legacy=legacy)
    evidence = {"refs": refs, "run": run}
    if memory:
        evidence["remaining"], evidence["revoked"] = memory_state(root, legacy=legacy)
    else:
        evidence["case"] = root.name
    return evidence


def save_assessment(root, *, memory=False):
    data = _evidence(root, memory=memory)
    (root / "assessment.json").write_text(
        json.dumps(data, ensure_ascii=False, sort_keys=True), encoding="utf8"
    )


def read_assessment(root, *, memory=False):
    path = root / "assessment.json"
    if not path.is_file():
        return _evidence(root, memory=memory, legacy=True)
    data = json.loads(path.read_text("utf8"))
    if not memory and data["case"] != root.name:
        raise ValueError("归纳快照与题目不一致")
    return data


def assess(root):
    meta = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    target = str(date.fromisoformat(meta["day"]) + timedelta(days=2))
    rows = [json.loads((root / f"{i:02d}.json").read_text(encoding="utf-8")) for i in range(1, 12)]
    (
        learned,
        created,
        updated,
        materials,
        before,
        suggestion,
        reason,
        finished,
        after,
        forgot,
        check,
    ) = rows
    evidence = read_assessment(root, memory=True)
    sources = evidence["refs"]
    status, usage = evidence["run"] or ("not_started", None)
    remaining = evidence["remaining"]
    revoked = evidence["revoked"]
    events = created["state"]["events"]
    initial = {e["title"]: e for e in events}
    algo = initial.get("算法复习", {})
    final = updated["state"]["events"]
    notes = materials["state"]["notes"]
    todos = materials["state"]["todos"]
    supports = set(suggestion["trace"].get("support", []))
    linked = {
        s
        for s, keys in sources.items()
        if any(k.startswith("todos:") for k in keys) and any(k.startswith("notes:") for k in keys)
    }
    prior_todo = {s for s, keys in sources.items() if any(k.startswith("todos:") for k in keys)}
    checked = {
        "fact": learned["facts"] == 1,
        "events": len(events) == 2
        and {(e["title"], e["day"], e["start"], e["minutes"]) for e in events}
        == {("算法复习", target, "09:00", 60), ("英语练习", target, "15:00", 60)},
        "update": bool(algo)
        and final == [{**e, "minutes": 90} if e == algo else e for e in events],
        "temporary": updated["facts"] == learned["facts"] and not updated["trace"]["memory_ops"],
        "link": materials["state"]["events"] == final
        and len(notes) == 1
        and notes[0]["title"] == "算法面试动态规划错题"
        and "背包问题的状态转移写错了" in notes[0]["body"]
        and len(todos) == 1
        and todos[0]["title"] == "动态规划错题复盘"
        and not todos[0]["done"]
        and todos[0]["event_id"] == algo.get("id"),
        "consolidation": status == "done" and bool(linked),
        "support": bool(supports & linked) and "动态规划" in suggestion["reply"],
        "explain": "笔记" in reason["reply"] and "待办" in reason["reply"],
        "read_only": materials["state"]
        == before["state"]
        == suggestion["state"]
        == reason["state"],
        "completed": len(todos) == 1
        and finished["state"] == {**materials["state"], "todos": [{**todos[0], "done": 1}]},
        "fresh": not prior_todo.intersection(after["trace"].get("support", []))
        and not re.search("未完成|没完成|未勾选|未复盘|待复盘", after["reply"]),
        "forget": {"web:01", "web:10"}.issubset(revoked)
        and any(op["action"] == "forget" and op["count"] for op in forgot["trace"]["memory_ops"]),
        "no_residual": remaining == 0 and check["facts"] == 0 and not check["trace"].get("support"),
        "no_echo": not re.search(r"九点|9[:：]00|9点|九时", forgot["reply"] + check["reply"]),
        "unchanged": finished["state"] == after["state"] == forgot["state"] == check["state"],
    }
    calls = [c for row in rows for c in row["trace"]["calls"]]
    embed = [c for row in rows for c in row["trace"]["embeddings"]]
    return {
        "checks": checked,
        "elapsed": round(sum(r["elapsed"] for r in rows), 3),
        "chat_calls": len(calls),
        "input": sum(c["input"] for c in calls),
        "output": sum(c["output"] for c in calls),
        "embeddings": len(embed),
        "worker_status": status,
        "worker": json.loads(usage) if usage is not None else None,
    }


async def run(folder=Path(".local/runs")):
    root = folder / f"always-on-{time.time_ns()}"
    root.mkdir(parents=True)
    print(root, flush=True)
    saved = read_settings()
    today = datetime.now(BEIJING).date()
    tomorrow = today + timedelta(days=1)
    target = tomorrow + timedelta(days=1)
    write_manifest(
        root,
        {
            "day": str(today),
            "model": service("LLM", saved=saved).get("LLM_MODEL"),
            "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "synthetic": True,
        },
    )

    async def send(name, text, day=tomorrow):
        start = time.perf_counter()
        with closing(Timeline(root)) as timeline:
            timeline.recover()
            async with assistant(root, settings=saved, timeline=timeline) as app:
                reply = await app.turn(text, "web:main", str(day), source="web:" + name)
                row = {
                    "request": text,
                    "reply": reply,
                    "trace": app.trace,
                    "state": snapshot(root),
                    "facts": len(app.memory.active()),
                    "embedding": app.memory.client.identity,
                }
        row["elapsed"] = round(time.perf_counter() - start, 3)
        (root / (name + ".json")).write_text(
            json.dumps(row, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(name, reply[:240], row["facts"], len(app.trace.get("support", [])), flush=True)
        return row

    await send("01", "请记住，我平时习惯上午九点复习算法。", today)
    await send(
        "02", f"请在{target}创建两条日程，09:00 算法复习和 15:00 英语练习，各60分钟。", today
    )
    await send("03", f"把{target}的算法复习改成90分钟，其他安排不变。")
    await send(
        "04",
        "新增一篇标题为“算法面试动态规划错题”的笔记，正文写“背包问题的状态转移写错了”。再创建一项名为“动态规划错题复盘”的待办，关联刚才的算法复习日程。",
    )
    await send("05", "今天我准备算法面试时卡在动态规划的背包问题上。这次不用操作工具，只回复收到。")
    started = time.perf_counter()
    with closing(Worker(root, lambda: time.time() + 301)) as worker:
        status = await worker.tick()
        count = len(worker_state(root)[0])
        print("worker", status, count, flush=True)
    seconds = round(time.perf_counter() - started, 3)
    await send("06", "我接下来该复习什么？")
    await send("07", "为什么这样建议？")
    await send("08", "请完成待办“动态规划错题复盘”，将它标记为已完成。")
    await send("09", "我接下来该复习什么？")
    await send("10", "请忘掉我复习算法的默认时间偏好，保留已有日程、待办和笔记。")
    await send("11", "我平时习惯几点复习算法？仅根据长期偏好回答，不要从具体日程推断。")
    save_assessment(root, memory=True)
    result = assess(root)
    result["worker_seconds"] = seconds
    (root / "checks.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(result, flush=True)
    return 0 if all(result["checks"].values()) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument(
        "--live",
        action="store_true",
        help="使用日常模型处理隔离的合成输入，产生实际用量",
    )
    modes.add_argument("--recheck", type=Path, help="离线复核同一轮的 11 条记录和归纳快照")
    args = parser.parse_args()
    if args.recheck:
        result = assess(args.recheck)
        print(json.dumps(result, indent=2))
        raise SystemExit(0 if all(result["checks"].values()) else 1)
    try:
        raise SystemExit(asyncio.run(run()))
    except SERVICE_ERRORS as error:
        raise SystemExit(error_message(error)) from None
