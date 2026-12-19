"""Export auditable measurements without dialogues, model payloads or credentials."""

import argparse
import csv
import json
import statistics
from collections import Counter
from pathlib import Path


def records(folder):
    return [json.loads(s) for s in (folder / "runs.jsonl").read_text(encoding="utf-8").splitlines()]


def usage(calls):
    return {
        "calls": len(calls),
        "input": sum(c["input"] for c in calls),
        "output": sum(c["output"] for c in calls),
        "cached": sum(c["cache_read"] for c in calls),
        "summary_input": sum(c["input"] for c in calls if c["stage"] == "summary"),
    }


def csv_table(path, rows):
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def compact(r):
    tools = r["tools"]
    built = r["build_calls"]
    if r["variant"] == "C" and not built and r["status"] == "error" and not r["trace"]:
        # The first frozen runner assigned the boundary only after all history extraction.
        built = len(r["usage"])
    row = {
        "case": r["case"],
        "variant": r["variant"],
        "group": r["group"],
        "status": r["status"],
        "seconds": r["seconds"],
        **usage(r["usage"]),
        "build_input": sum(c["input"] for c in r["usage"][:built]),
        "injected": r.get("injected"),
        "repairs": sum(c["stage"] == "repair" for c in r["usage"]),
        "tools": len(tools),
        "tools_ok": sum(t["ok"] for t in tools),
        "stale": r.get("stale"),
        "pool_size": r.get("pool_size"),
        "covered": r.get("covered"),
    }
    for mode in ("vector", "bm25", "hybrid"):
        row[mode] = r.get("hit", {}).get(mode)
    return row


def aggregate(rows):
    data = {}
    for r in rows:
        slot = data.setdefault(r["case"], {})
        if r["variant"] in slot:
            raise ValueError("重复运行不能重复计入")
        slot[r["variant"]] = r
    if not data or any(set(c) != set("ABC") for c in data.values()):
        raise ValueError("有未配齐三组的任务")
    result = {}
    for label in "ABC":
        cohort = [c[label] for c in data.values()]
        passed = [c for c in cohort if c["status"] == "ok"]
        totals = {
            k: sum(c[k] for c in cohort)
            for k in ("calls", "tools", "tools_ok", "input", "output", "cached", "build_input")
        }
        pairs = Counter(c["case"].rsplit("-", 1)[0] for c in passed)
        result[label] = {
            "ok": len(passed),
            "total": len(cohort),
            "pairs_ok": sum(v == 2 for v in pairs.values()),
            "stale": sum(c["stale"] is True for c in cohort),
            "stale_n": sum(c["stale"] is not None for c in cohort),
            "by_group": dict(Counter(c["group"] for c in passed)),
            "status": dict(Counter(c["status"] for c in cohort)),
            "median_seconds": statistics.median(c["seconds"] for c in cohort),
            **totals,
        }
    valid = [
        c for c in data.values() if all(r["status"] != "error" and r["calls"] for r in c.values())
    ]
    success = [c for c in valid if c["B"]["status"] == c["C"]["status"] == "ok"]
    for key, group in (("complete", valid), ("bc_success", success)):
        result[key] = {
            "n": len(group),
            **{v: sum(c[v]["input"] for c in group) for v in "ABC"},
            "build": sum(c["C"]["build_input"] for c in group),
            "passed": {v: sum(c[v]["status"] == "ok" for c in group) for v in "ABC"},
        }
    retr = [c["C"] for c in data.values() if c["C"]["covered"] is not None]
    result["retrieval"] = {
        "n": len(retr),
        "pool_gt5": sum(c["pool_size"] > 5 for c in retr),
        **{m: sum(r[m] for r in retr) for m in ("covered", "vector", "bm25", "hybrid")},
    }
    return result


def export(paired, public, context, out, recheck=None):
    rows = sorted((compact(r) for r in records(paired)), key=lambda r: (r["case"], r["variant"]))
    public_rows = [
        {"id": r["id"], "kind": r["kind"], "total": r["total"], **r["hits"]}
        for r in records(public)
    ]
    probes = [
        {
            "mode": r["mode"],
            "task": r["expected"]["title"],
            "ok": r["ok"],
            "seconds": r["elapsed"],
            **usage(r["calls"]),
        }
        for r in records(context)
    ]
    manifest = json.loads((paired / "manifest.json").read_text(encoding="utf-8"))
    public_meta = json.loads((public / "manifest.json").read_text(encoding="utf-8"))
    if (
        len(rows) != manifest["tasks"]
        or [r["id"] for r in public_rows] != public_meta["ids"]
        or len(probes) != 9
    ):
        raise ValueError("未完成评测，暂不汇总")
    metrics = aggregate(rows)
    metrics["public"] = {
        mode: statistics.mean(r[mode] / r["total"] for r in public_rows)
        for mode in ("vector", "bm25", "hybrid")
    }
    metrics["context"] = {}
    for mode in ("full", "trim", "summary"):
        group = [r for r in probes if r["mode"] == mode]
        metrics["context"][mode] = {
            k: round(sum(r[k] for r in group), 3)
            for k in ("ok", "calls", "input", "summary_input", "output", "seconds")
        }
    out.mkdir(parents=True, exist_ok=False)
    for name, subset in (("tasks", rows), ("public", public_rows), ("context", probes)):
        csv_table(out / f"{name}.csv", subset)
    evidence = {
        "runs": [p.name for p in (paired, public, context)],
        "paired": manifest,
        "public": public_meta,
        "metrics": metrics,
    }
    if recheck:
        new = json.loads((recheck / "manifest.json").read_text(encoding="utf-8"))
        if (
            new.get("embedding_id", new["embedding"])
            != manifest.get("embedding_id", manifest["embedding"])
            or new["variants"] != "C"
            or any(new[k] != manifest[k] for k in ("model", "embedding", "day", "sha256", "seed"))
        ):
            raise ValueError("复验必须与首轮的数据和模型一致")
        latest = sorted((compact(r) for r in records(recheck)), key=lambda r: r["case"])
        if [r["case"] for r in latest] != [r["case"] for r in rows if r["variant"] == "C"] or any(
            r["variant"] != "C" for r in latest
        ):
            raise ValueError("复验缺少原始 C 组任务或含有重复任务")
        csv_table(out / "recheck.csv", latest)
        evidence["recheck"] = {
            "run": recheck.name,
            "manifest": new,
            "ok": sum(r["status"] == "ok" for r in latest),
            "input": sum(r["input"] for r in latest),
            "injected": sum(r["injected"] is True for r in latest),
            "repairs": sum(r["repairs"] for r in latest),
        }
    (out / "summary.json").write_text(
        json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf8"
    )
    print(json.dumps(metrics, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--recheck", type=Path)
    for key in ("paired", "public", "context", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    export(**vars(parser.parse_args()))
