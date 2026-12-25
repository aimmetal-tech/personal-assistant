"""Export auditable measurements without dialogues, model payloads or credentials."""

import argparse
import csv
import hashlib
import json
import re
import statistics
from collections import Counter
from pathlib import Path

from assistant.retrieval.ranking import SIGNALS
from evals.context_probe import expected_events
from evals.longmemeval import SHA256, SOURCE, TYPES
from evals.rank_audit import audit
from evals.run import DAY, FROZEN, SEED, load_cases, score

MODES = ("full", "trim", "summary")
EMBED_METRICS = (
    "embedding_calls",
    "embedding_ok",
    "embedding_texts",
    "embedding_input_known",
    "embedding_unknown",
)
# Frozen ordered sample and evidence sets. Used only during scoring.
SAMPLE_SHA256 = "5aac18d7b74fe66242069998052a1cf9c86e11e626aa883df7e5921351b9b61b"
SCORE_FIELDS = {"status", "stale", "covered", "pool_size", "hit", "injected"}
COMMON_FIELDS = {"model", "commit", "dirty", "lock_sha256"}
PUBLIC_FIELDS = COMMON_FIELDS | {"source", "ids", "sha256", "seed", "embedding_id"}
CONTEXT_FIELDS = COMMON_FIELDS | {"suite", "day"}
TASK_FIELDS = CONTEXT_FIELDS | {
    "variants",
    "seed",
    "embedding",
    "embedding_id",
    "sha256",
    "tasks",
    "workers",
}


def records(folder):
    return [json.loads(s) for s in (folder / "runs.jsonl").read_text(encoding="utf-8").splitlines()]


def manifest(folder, fields):
    info = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    if info.get("dirty"):
        raise ValueError("运行时存在未提交的源码修改，不能用于正式汇总")
    return {key: value for key, value in info.items() if key in fields}


def usage(calls):
    extracts = [c for c in calls if c["stage"] in ("extract", "repair")]
    return {
        "calls": len(calls),
        "input": sum(c["input"] for c in calls),
        "output": sum(c["output"] for c in calls),
        "cached": sum(c["cache_read"] for c in calls),
        "extract_calls": len(extracts),
        "extract_input": sum(c["input"] for c in extracts),
        "decision_input": sum(c["input"] for c in calls if c["stage"] == "decision"),
        "summary_calls": sum(c["stage"] == "summary" for c in calls),
        "summary_input": sum(c["input"] for c in calls if c["stage"] == "summary"),
    }


def embedding_usage(record):
    if "embeddings" not in record:
        return dict.fromkeys(EMBED_METRICS)  # Legacy runs did not track embedding requests.
    calls = record["embeddings"]
    succeeded = [c for c in calls if c["status"] is not None and 200 <= c["status"] < 300]
    return {
        "embedding_calls": len(calls),
        "embedding_ok": len(succeeded),
        "embedding_texts": sum(c["items"] for c in succeeded),
        "embedding_input_known": sum(c["input"] for c in calls if c["input"] is not None),
        "embedding_unknown": sum(c["input"] is None for c in calls),
    }


def totals(rows, fields):
    return {
        field: sum(r[field] for r in rows) if all(r.get(field) is not None for r in rows) else None
        for field in fields
    }


def csv_table(path, rows):
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def compact(r):
    tools = r["tools"]
    built = r["build_calls"]
    if (
        r["variant"] == "C"
        and not built
        and r["status"] == "error"
        and "error_stage" not in r
        and not r["trace"]
    ):
        # The first frozen runner assigned the boundary only after all history extraction.
        for call in r["usage"]:
            if call["stage"] not in ("extract", "repair"):
                break
            built += 1
    row = {
        "case": r["case"],
        "variant": r["variant"],
        "group": r["group"],
        "status": r["status"],
        "seconds": r["seconds"],
        **usage(r["usage"]),
        **embedding_usage(r),
        "build_input": sum(c["input"] for c in r["usage"][:built]),
        "injected": r.get("injected"),
        "repairs": sum(c["stage"] == "repair" for c in r["usage"]),
        "tools": len(tools),
        "tools_ok": sum(t["ok"] for t in tools),
        "stale": r.get("stale"),
        "pool_size": r.get("pool_size"),
        "covered": r.get("covered"),
    }
    for mode in SIGNALS:
        row[mode] = r.get("hit", {}).get(mode)
    return row


def cohort_metrics(rows):
    passed = [r for r in rows if r["status"] == "ok"]
    pairs = Counter(r["case"].rsplit("-", 1)[0] for r in passed)
    return {
        "ok": len(passed),
        "total": len(rows),
        "pairs_ok": sum(v == 2 for v in pairs.values()),
        "stale": sum(r["stale"] is True for r in rows),
        "stale_n": sum(r["stale"] is not None for r in rows),
        "by_group": dict(Counter(r["group"] for r in passed)),
        "status": dict(Counter(r["status"] for r in rows)),
        "median_seconds": statistics.median(r["seconds"] for r in rows),
        **totals(rows, (*usage([]), *EMBED_METRICS, "tools", "tools_ok", "build_input", "repairs")),
    }


def retrieval_metrics(rows):
    measured = [r for r in rows if r["covered"] is not None]
    return {
        "n": len(measured),
        "pool_gt5": sum(r["pool_size"] > 5 for r in measured),
        **{m: sum(r[m] for r in measured) for m in ("covered", *SIGNALS)},
        "injected": sum(r.get("injected") is True for r in measured),
        "injected_n": sum(r.get("injected") is not None for r in measured),
    }


def aggregate(rows):
    data = {}
    for r in rows:
        slot = data.setdefault(r["case"], {})
        if r["variant"] in slot:
            raise ValueError("重复运行不能重复计入")
        slot[r["variant"]] = r
    if not data or any(set(c) != set("ABC") for c in data.values()):
        raise ValueError("有未配齐三组的任务")
    result = {label: cohort_metrics([c[label] for c in data.values()]) for label in "ABC"}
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
    result["retrieval"] = retrieval_metrics([c["C"] for c in data.values()])
    return result


def check_environment(info, baseline):
    if info.get("lock_sha256") != baseline.get("lock_sha256"):
        raise ValueError("依赖锁摘要不一致")
    if info.get("embedding_id", info.get("embedding")) != baseline.get(
        "embedding_id", baseline["embedding"]
    ):
        raise ValueError("嵌入服务或模型不一致")


def rescore(r, case, info):
    built, calls, trace = r["build_calls"], r["usage"], r["trace"]
    if type(built) is not int or not 0 <= built <= len(calls):
        raise ValueError("历史构建调用数越界")
    failed = r["status"] == "error"
    if failed:
        # Interrupted legacy runs may have untraced calls or a missing build boundary.
        if not r.get("error") or "state_at_failure" not in r:
            raise ValueError("缺少错误记录或中断快照")
        if "lock_sha256" not in info and "error_stage" not in r:
            return {"status": "error"}
        if r.get("error_stage") not in ("history", "turn") or (
            r["error_stage"] == "history" and (trace or r["states"] or built != len(calls))
        ):
            raise ValueError("中断阶段与历史构建边界不一致")
    elif not calls or len(r["states"]) != len(case["requests"]) or len(trace) != len(r["states"]):
        raise ValueError("缺少业务快照或逐轮记录")
    if (
        [c for turn in trace for c in turn["calls"]] != calls[built:]
        or [t for turn in trace for t in turn["tools"]] != r["tools"]
        or (r["variant"] != "C" and built != 0)
        or any(c["stage"] not in ("extract", "repair") for c in calls[:built])
    ):
        raise ValueError("业务快照、工具或模型用量与逐轮记录不一致")
    if failed:
        return {"status": "error"}
    measured = score(case, r["variant"], r["states"], r["reply"], r["tools"], trace)
    # The original three-way benchmark predates the injection counter.
    if "variants" not in info:
        measured.pop("injected", None)
    return measured


def check_revision(info, baseline):
    # Standalone runs have no three-way baseline to supply missing provenance.
    if any(
        not isinstance(info.get(k), str) or not info[k].strip()
        for k in ("model", "embedding", "embedding_id")
    ):
        raise ValueError("单独复验缺少模型或嵌入服务标识")
    if type(info.get("workers")) is not int or info["workers"] < 1:
        raise ValueError("复验工作进程数无效")
    if (
        info.get("dirty") is not False
        or not isinstance(info.get("commit"), str)
        or not re.fullmatch("[0-9a-f]{40}", info["commit"])
        or (baseline and info["commit"] != baseline["commit"])
    ):
        raise ValueError("单独复验需要同一提交的干净源码")
    if not isinstance(info.get("lock_sha256"), str) or not re.fullmatch(
        "[0-9a-f]{64}", info["lock_sha256"]
    ):
        raise ValueError("单独复验缺少有效依赖锁摘要")


def task_rows(folder, suite, variants, baseline=None, *, standalone=False, raw=None):
    info = manifest(folder, TASK_FIELDS)
    if standalone:
        check_revision(info, baseline)
    if raw is None:
        raw = records(folder)
    if baseline is not None:
        check_environment(info, baseline)
        if any(info[k] != baseline[k] for k in ("model", "embedding", "day", "seed")):
            raise ValueError("复验必须与首轮的模型、日期和种子一致")
    cases = {c["id"]: c for c in load_cases(suite)}
    expected = {(c["id"], c["group"], v) for c in cases.values() for v in variants}
    if (
        info["suite"] != suite
        or info.get("variants", "ABC") != variants
        or info["seed"] != SEED
        or info["day"] != DAY
        or info["sha256"] != FROZEN[suite][1]
        or info["tasks"] != len(expected)
        or len(raw) != len(expected)
        or {(r["case"], r["group"], r["variant"]) for r in raw} != expected
    ):
        raise ValueError("任务清单与冻结题不一致，或存在缺项及重复")
    rows = []
    for r in raw:
        if "lock_sha256" in info and "embeddings" not in r:
            raise ValueError("缺少任务嵌入计量")
        measured = rescore(r, cases[r["case"]], info)
        if {k: r[k] for k in SCORE_FIELDS & r.keys()} != measured:
            raise ValueError(f"任务判分与原始快照不符 {r['case']}")
        rows.append(compact(r | measured))
    rows.sort(key=lambda r: (r["case"], r["variant"]))
    return info, rows


def sample_digest(raw):
    labels = [[r["id"], r["kind"], sorted(r["expected"])] for r in raw]
    return hashlib.sha256(json.dumps(labels).encode()).hexdigest()


def public_rows(folder, baseline, audit_ranks=False):
    info = manifest(folder, PUBLIC_FIELDS)
    check_environment({**info, "embedding": info["model"]}, baseline)
    raw = records(folder)
    if (
        info["sha256"] != SHA256
        or info["source"] != SOURCE.name
        or info["seed"] != SEED
        or sample_digest(raw) != SAMPLE_SHA256
        or [r["id"] for r in raw] != info["ids"]
        or len(set(info["ids"])) != 20
        or info["model"] != baseline["embedding"]
        or Counter(r["kind"] for r in raw) != Counter({kind: 5 for kind in TYPES})
    ):
        raise ValueError("公开题版本、样本或题目顺序不完整")
    rows = []
    for r in raw:
        if "lock_sha256" in info and "embeddings" not in r:
            raise ValueError("缺少公开题嵌入计量")
        expected = set(r["expected"])
        hits = {m: len(expected.intersection(r["retrieved"][m])) for m in SIGNALS}
        if (
            not expected
            or len(expected) != len(r["expected"])
            or len(expected) != r["total"]
            or hits != r["hits"]
            or set(r["retrieved"]) != set(SIGNALS)
            or any(len(set(v)) != len(v) or len(v) > 5 for v in r["retrieved"].values())
        ):
            raise ValueError("公开题命中数或去重记录不一致")
        rows.append(
            {"id": r["id"], "kind": r["kind"], "total": r["total"], **hits, **embedding_usage(r)}
        )
    return info, rows, audit(info, raw) if audit_ranks else []


def context_rows(folder, baseline, *, raw=None):
    info = None
    if (folder / "manifest.json").exists() or "lock_sha256" in baseline:
        info = manifest(folder, CONTEXT_FIELDS)
        if info["suite"] != "context" or any(
            info[k] != baseline[k] for k in ("day", "model", "lock_sha256")
        ):
            raise ValueError("上下文实验模型、日期或依赖不一致")
    if raw is None:
        raw = records(folder)
    targets = expected_events()
    for r in raw:
        if targets.get(r["expected"]["title"]) != r["expected"]:
            raise ValueError("上下文实验预期日程与预设不一致")
        ok = r["actual"] == {"events": [r["expected"]], "todos": [], "notes": []}
        if r["ok"] != ok or not r["calls"]:
            raise ValueError("上下文实验判分与业务快照不一致或缺少用量")
    probes = [
        {
            "mode": r["mode"],
            "task": r["expected"]["title"],
            "ok": r["ok"],
            "seconds": r["elapsed"],
            **usage(r["calls"]),
        }
        for r in raw
    ]
    expected = {(m, t) for m in MODES for t in targets}
    if len(probes) != len(expected) or {(p["mode"], p["task"]) for p in probes} != expected:
        raise ValueError("上下文实验必须包含相同三个任务的三组独立记录")
    return info, probes


def primary_results(paired, public, context, audit_ranks):
    baseline, rows = task_rows(paired, "paired", "ABC")
    public_meta, questions, rankings = public_rows(public, baseline, audit_ranks)
    context_meta, probes = context_rows(context, baseline)
    metrics = aggregate(rows)
    metrics["public"] = {
        mode: statistics.mean(r[mode] / r["total"] for r in questions) for mode in SIGNALS
    }
    metrics["public_usage"] = totals(questions, EMBED_METRICS)
    metrics["context"] = {}
    for mode in MODES:
        group = [r for r in probes if r["mode"] == mode]
        metrics["context"][mode] = {
            k: round(sum(r[k] for r in group), 3)
            for k in ("ok", "calls", "input", "summary_calls", "summary_input", "output", "seconds")
        }
    evidence = {
        "runs": [p.name for p in (paired, public, context)],
        "paired": baseline,
        "public": public_meta,
        "context": context_meta,
        "metrics": metrics,
    }
    tables = {"tasks": rows, "public": questions, "context": probes}
    if rankings:
        tables["rankings"] = rankings
    return evidence, tables


def export(paired, public, context, out, recheck=None, holdout=None, audit_ranks=False):
    """Publish a complete comparison or a separate set of C-only regression runs."""
    if any((paired, public, context, audit_ranks)):
        if not all((paired, public, context)):
            raise ValueError("三组对照及排名复算需要同时提供 --paired、--public 和 --context")
        evidence, tables = primary_results(paired, public, context, audit_ranks)
    elif recheck or holdout:
        evidence, tables = {}, {}
    else:
        raise ValueError("单独复验至少提供 --recheck 或 --holdout")
    baseline = evidence.get("paired")
    for name, path, suite in (("recheck", recheck, "paired"), ("holdout", holdout, "holdout")):
        if path is None:
            continue
        info, cases = task_rows(path, suite, "C", baseline, standalone=paired is None)
        if baseline is None:
            baseline = info
        tables[name] = cases
        evidence[name] = {
            "run": path.name,
            "manifest": info,
            **cohort_metrics(cases),
            "injected": sum(r["injected"] is True for r in cases),
            "retrieval": retrieval_metrics(cases),
        }
    # Validate all related runs before publishing even the first output table.
    out.mkdir(parents=True, exist_ok=False)
    for name, subset in tables.items():
        csv_table(out / f"{name}.csv", subset)
    (out / "summary.json").write_text(
        json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf8"
    )
    print(json.dumps(evidence.get("metrics", evidence), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--recheck", type=Path, help="正式题 C 组复验目录，可单独汇总")
    parser.add_argument("--holdout", type=Path, help="独立题 C 组目录，可单独汇总")
    parser.add_argument("--audit-ranks", action="store_true", help="从只读缓存复算公开题排名")
    parser.add_argument("--out", type=Path, required=True, help="尚未创建的输出目录")
    for key in ("paired", "public", "context"):
        parser.add_argument("--" + key, type=Path)
    try:
        export(**vars(parser.parse_args()))
    except (ValueError, FileExistsError) as exc:
        parser.error(str(exc))
