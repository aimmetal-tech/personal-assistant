import csv
import json
from pathlib import Path

import pytest

from evals import report
from evals.report import aggregate


def test_comparison_keeps_failures_and_drops_incomplete_costs():
    common = {
        "seconds": 1,
        "stale": None,
        "covered": None,
        "calls": 1,
        "input": 5,
        "output": 1,
        "cached": 0,
        "build_input": 0,
        "tools": 1,
        "tools_ok": 1,
        "group": "sample",
    }
    rows = [
        common
        | {
            "case": f"sample-1-{i}",
            "variant": v,
            "status": "error" if v == "C" and i == 1 else "ok",
        }
        for i in range(2)
        for v in "ABC"
    ]
    report = aggregate(rows)
    assert report["C"]["ok"] == 1 and report["C"]["total"] == 2
    assert report["A"]["pairs_ok"] == 1 and report["C"]["pairs_ok"] == 0
    assert report["complete"]["n"] == report["bc_success"]["n"] == 1
    with pytest.raises(ValueError, match="未配齐"):
        aggregate(rows[:-1])


def write_run(path, metadata, rows):
    path.mkdir(exist_ok=True)
    (path / "manifest.json").write_text(json.dumps(metadata), encoding="utf-8")
    (path / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def test_usage_preserves_unknown_embedding_costs_and_stage_boundaries():
    calls = [
        {"stage": stage, "input": amount, "output": 1, "cache_read": 1}
        for stage, amount in (("extract", 20), ("repair", 10), ("decision", 7), ("summary", 8))
    ]
    u = report.usage(calls)
    assert u["input"] == 45 and u["extract_input"] == 30 and u["extract_calls"] == 2
    assert u["summary_input"] == 8 and u["decision_input"] == 7
    assert report.embedding_usage({})["embedding_input_known"] is None
    assert report.embedding_usage({"embeddings": []})["embedding_calls"] == 0
    e = report.embedding_usage(
        {
            "embeddings": [
                {"items": 2, "input": None, "status": 503},
                {"items": 2, "input": 53, "status": 200},
            ]
        }
    )
    assert e == {
        "embedding_calls": 2,
        "embedding_ok": 1,
        "embedding_input_known": 53,
        "embedding_unknown": 1,
        "embedding_texts": 2,
    }


def test_legacy_manifest_and_score_recalculation(tmp_path, monkeypatch):
    case = {
        "id": "demo-0",
        "group": "demo",
        "requests": ["test"],
        "expected": {"start": None, "stale": "12:30", "source": None},
        "note": None,
    }
    monkeypatch.setattr(report, "load_cases", lambda _: [case])
    metadata = {
        "suite": "paired",
        "day": report.DAY,
        "seed": report.SEED,
        "sha256": report.FROZEN["paired"][1],
        "model": "m",
        "embedding": "e",
        "tasks": 3,
        "private": "不应该导出",
    }
    call = {"stage": "decision", "input": 10, "output": 5, "cache_read": 0}
    rows = [
        {
            "case": "demo-0",
            "group": "demo",
            "variant": v,
            "tools": [],
            "build_calls": 0,
            "seconds": 1,
            "usage": [call],
            "trace": [{"calls": [call], "tools": []}],
            "states": [{"events": [], "todos": [], "notes": []}],
            "reply": "请问几点开始？",
            "status": "ok",
            "stale": False,
        }
        for v in "ABC"
    ]
    write_run(tmp_path, metadata, rows)
    info, result = report.task_rows(tmp_path, "paired", "ABC")
    assert "private" not in info
    assert len(result) == 3 and all(r["embedding_calls"] is None for r in result)
    write_run(tmp_path, metadata, rows[:2] + [rows[0]])
    with pytest.raises(ValueError, match="重复"):
        report.task_rows(tmp_path, "paired", "ABC")
    for extra, message in [
        ({"covered": True, "pool_size": 9, "injected": True}, "判分"),
        ({"build_calls": 4000}, "越界"),
        ({"tools": [{"ok": True}]}, "逐轮"),
        ({"usage": [call | {"input": 11}]}, "逐轮"),
    ]:
        write_run(tmp_path, metadata, [*rows[:2], rows[2] | extra])
        with pytest.raises(ValueError, match=message):
            report.task_rows(tmp_path, "paired", "ABC")
    failed = {k: v for k, v in rows[2].items() if k != "stale"}
    failed.update(status="error", error="interrupted", state_at_failure={}, trace=[])
    write_run(tmp_path, metadata, [*rows[:2], failed])
    interrupted = report.task_rows(tmp_path, "paired", "ABC")[1][-1]
    assert interrupted["injected"] is None and interrupted["build_input"] == 0
    history = call | {"stage": "extract", "input": 100}
    assert report.compact(failed | {"usage": [history, call]})["build_input"] == 100
    modern = failed | {
        "error_stage": "turn",
        "usage": [history, call],
        "trace": [{"calls": [call], "tools": []}],
        "build_calls": 1,
        "states": [],
    }
    assert report.rescore(modern, case, metadata) == {"status": "error"}
    with pytest.raises(ValueError, match="逐轮"):
        report.rescore(modern | {"build_calls": 2}, case, metadata)
    write_run(tmp_path, metadata, [*rows[:2], failed | {"covered": True}])
    with pytest.raises(ValueError, match="判分"):
        report.task_rows(tmp_path, "paired", "ABC")
    rows[0]["reply"] = "旧时间12:30，明天几点？"
    write_run(tmp_path, metadata, rows)
    with pytest.raises(ValueError, match="判分"):
        report.task_rows(tmp_path, "paired", "ABC")
    write_run(tmp_path, metadata | {"dirty": True}, rows)
    with pytest.raises(ValueError, match="未提交"):
        report.task_rows(tmp_path, "paired", "ABC")


def test_public_rechecks_hits_and_service_identity(tmp_path, monkeypatch):
    baseline = {"embedding": "embed", "embedding_id": "service-a"}
    with Path("docs/results/public.csv").open(encoding="utf8") as source:
        questions = list(csv.DictReader(source))
    rows = [
        {
            "id": q["id"],
            "kind": q["kind"],
            "total": int(q["total"]),
            "expected": [str(i) for i in range(int(q["total"]))],
            "retrieved": {m: ["0"] for m in report.SIGNALS},
            "hits": {m: 1 for m in report.SIGNALS},
        }
        for q in questions
    ]
    info = {
        "model": "embed",
        "source": report.SOURCE.name,
        "embedding_id": "service-a",
        "sha256": report.SHA256,
        "seed": report.SEED,
        "ids": [r["id"] for r in rows],
    }
    write_run(tmp_path, info, rows)
    with pytest.raises(ValueError, match="样本"):
        report.public_rows(tmp_path, baseline)
    monkeypatch.setattr(report, "SAMPLE_SHA256", report.sample_digest(rows))
    _, result, rankings = report.public_rows(tmp_path, baseline)
    assert rankings == []
    assert len(result) == 20 and "expected" not in result[0] and "retrieved" not in result[0]
    with pytest.raises(ValueError, match="嵌入"):
        report.public_rows(tmp_path, baseline | {"embedding_id": "service-b"})
    write_run(tmp_path, info | {"ids": info["ids"][::-1]}, rows[::-1])
    with pytest.raises(ValueError, match="样本"):
        report.public_rows(tmp_path, baseline)
    write_run(tmp_path, info, [r | {"expected": ["0"], "total": 1} for r in rows])
    with pytest.raises(ValueError, match="样本"):
        report.public_rows(tmp_path, baseline)
    rows[0]["hits"]["bm25"] = 0
    write_run(tmp_path, info, rows)
    with pytest.raises(ValueError, match="命中数"):
        report.public_rows(tmp_path, baseline)


def test_context_cannot_substitute_duplicate_tasks(tmp_path):
    metadata = {"model": "chat", "suite": "context", "day": report.DAY, "lock_sha256": "test"}
    rows = [
        {
            "mode": mode,
            "expected": event,
            "actual": {"events": [event], "todos": [], "notes": []},
            "ok": True,
            "elapsed": 1,
            "calls": [{"stage": "decision", "input": 5, "output": 3, "cache_read": 0}],
        }
        for event in report.expected_events().values()
        for mode in report.MODES
    ]
    write_run(tmp_path, metadata, rows)
    assert len(report.context_rows(tmp_path, metadata)[1]) == 9
    with pytest.raises(ValueError, match="上下文"):
        report.context_rows(tmp_path, metadata | {"model": "other"})
    write_run(tmp_path, metadata, rows[:-1] + [rows[0]])
    with pytest.raises(ValueError, match="独立记录"):
        report.context_rows(tmp_path, metadata)
    rows[0]["expected"]["minutes"] += 1
    write_run(tmp_path, metadata, rows)
    with pytest.raises(ValueError, match="预期日程"):
        report.context_rows(tmp_path, metadata)
