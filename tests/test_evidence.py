"""Recount the published tables offline, without private logs or the exporter."""

import csv
import json
from collections import Counter
from itertools import pairwise
from pathlib import Path
from statistics import mean, median

import pytest

from evals.run import FROZEN, load_cases

RESULTS = Path(__file__).resolve().parents[1] / "docs" / "results"
QWEN = RESULTS / "qwen"
DEEPSEEK = RESULTS / "deepseek-1214"
REVISIONS = RESULTS / "revisions"
PROVIDERS = {"qwen": QWEN, "deepseek": DEEPSEEK}
MODES = ("vector", "bm25", "hybrid")
EMBEDDING = (
    "embedding_calls",
    "embedding_ok",
    "embedding_texts",
    "embedding_input_known",
    "embedding_unknown",
)


def table(name, root=QWEN):
    with (root / f"{name}.csv").open(encoding="utf8") as source:
        return list(csv.DictReader(source))


def total(rows, key):
    return sum(int(row[key]) for row in rows)


def summary(root):
    return json.loads((root / "summary.json").read_text(encoding="utf8"))


REPORT = summary(QWEN)
METRICS = REPORT["metrics"]


@pytest.mark.parametrize(
    "root,name",
    [(QWEN, name) for name in ("tasks", "recheck", "holdout")]
    + [(DEEPSEEK, name) for name in ("tasks", "holdout")]
    + [(REVISIONS / "4092af5" / provider, "holdout") for provider in PROVIDERS]
    + [
        (REVISIONS / "5f4057f" / provider, name)
        for provider in PROVIDERS
        for name in ("recheck", "holdout")
    ],
)
def test_task_tables_match_frozen_populations_and_stage_costs(root, name):
    report = summary(root)
    rows = table(name, root)
    suite = "holdout" if name == "holdout" else "paired"
    cases = {c["id"]: c for c in load_cases(suite)}
    manifest = report["paired"] if name == "tasks" else report[name]["manifest"]
    variants = "ABC" if name == "tasks" else "C"
    assert manifest["sha256"] == FROZEN[suite][1] and manifest["variants"] == variants
    assert len(rows) == manifest["tasks"] == len(cases) * len(variants)
    for v in variants:
        group = [r for r in rows if r["variant"] == v]
        assert {r["case"] for r in group} == set(cases)
        stats = report["metrics"][v] if name == "tasks" else report[name]
        passed = [r for r in group if r["status"] == "ok"]
        pairs = Counter(r["case"].rsplit("-", 1)[0] for r in passed)
        assert stats["total"] == len(group) and stats["ok"] == len(passed)
        assert stats["pairs_ok"] == sum(n == 2 for n in pairs.values())
        assert stats["by_group"] == Counter(r["group"] for r in passed)
        assert stats["status"] == Counter(r["status"] for r in group)
        assert stats["stale_n"] == sum(r["stale"] != "" for r in group)
        assert stats["stale"] == sum(r["stale"] == "True" for r in group)
        assert stats["median_seconds"] == median(float(r["seconds"]) for r in group)
        for key in (
            "input",
            "output",
            "cached",
            "calls",
            "summary_calls",
            "summary_input",
            "extract_calls",
            "extract_input",
            "decision_input",
            "build_input",
            "repairs",
            "tools",
            "tools_ok",
            *EMBEDDING,
        ):
            assert stats[key] == total(group, key)
        for r in group:
            case = cases[r["case"]]
            assert r["group"] == case["group"]
            for key in ("stale", "covered", *MODES, "injected"):
                assert r[key] in ("", "True", "False")
            assert bool(r["stale"]) == bool(case["expected"]["stale"])
            assert int(r["input"]) == sum(
                int(r[k]) for k in ("extract_input", "decision_input", "summary_input")
            )
            assert int(r["build_input"]) <= int(r["extract_input"])
            target = v == "C" and case["expected"]["source"] is not None
            for key in ("covered", *MODES, "injected", "pool_size"):
                assert bool(r[key]) == target
        if v == "C":
            retrieval = report["metrics"]["retrieval"] if name == "tasks" else stats["retrieval"]
            targets = [r for r in group if r["covered"]]
            assert len(targets) == retrieval["n"] == retrieval["injected_n"]
            assert retrieval["pool_gt5"] == sum(int(r["pool_size"]) > 5 for r in targets)
            for key in ("covered", *MODES, "injected"):
                assert retrieval[key] == sum(r[key] == "True" for r in targets)
            if name != "tasks":
                assert stats["injected"] == retrieval["injected"]


@pytest.mark.parametrize("root", PROVIDERS.values())
def test_cost_comparisons_use_the_same_tasks(root):
    metrics = summary(root)["metrics"]
    rows = table("tasks", root)
    index = {(r["case"], r["variant"]): r for r in rows}
    complete = {
        name
        for name, _ in index
        if all(index[name, v]["status"] != "error" and int(index[name, v]["calls"]) for v in "ABC")
    }
    passed = {name for name in complete if all(index[name, v]["status"] == "ok" for v in "BC")}
    for key, selected in (("complete", complete), ("bc_success", passed)):
        stats = metrics[key]
        assert len(selected) == stats["n"]
        for v in "ABC":
            matching = [index[name, v] for name in selected]
            assert stats[v] == total(matching, "input")
            assert stats["passed"][v] == sum(r["status"] == "ok" for r in matching)
        assert stats["build"] == total([index[name, "C"] for name in selected], "build_input")


def test_public_rankings_recover_order_hits_and_macro_recall():
    questions, rankings = table("public"), table("rankings")
    deepseek = summary(DEEPSEEK)
    assert deepseek["runs"][1] == REPORT["runs"][1]
    assert deepseek["public"] == REPORT["public"]
    assert (DEEPSEEK / "public.csv").read_bytes() == (QWEN / "public.csv").read_bytes()
    for key in ("public", "public_usage"):
        assert deepseek["metrics"][key] == METRICS[key]
    identity = lambda r: (r["id"], r["kind"], r["total"])
    assert list(map(identity, questions)) == list(map(identity, table("public", RESULTS)))
    assert [q["id"] for q in questions] == REPORT["public"]["ids"]
    assert {r["id"] for r in rankings} == set(REPORT["public"]["ids"])
    assert len(questions) == 20 and total(questions, "total") == 36
    for key in EMBEDDING:
        assert METRICS["public_usage"][key] == total(questions, key)
    for mode in MODES:
        recall = []
        for q in questions:
            rows = [r for r in rankings if r["id"] == q["id"]]
            order = sorted(rows, key=lambda r: int(r[f"{mode}_rank"]))
            ranks = [int(r[f"{mode}_rank"]) for r in order]
            assert ranks[:5] == [1, 2, 3, 4, 5] and len(ranks) == len(set(ranks))
            scores = [
                float(r[f"{mode}_semantic"])
                + float(r.get(f"{mode}_keyword", 0))
                + 0.5 * float(r.get(f"{mode}_entity", 0))
                for r in order
            ]
            assert all(a + 3e-8 >= b for a, b in pairwise(scores))
            hits = sum(r["evidence"] == "True" for r in order[:5])
            assert hits == int(q[mode])
            recall.append(hits / int(q["total"]))
        assert mean(recall) == METRICS["public"][mode]


def test_two_model_runs_compare_like_for_like():
    previous = json.loads((RESULTS / "summary.json").read_text(encoding="utf8"))
    for key in ("sha256", "day", "seed"):
        assert previous["recheck"]["manifest"][key] == REPORT["recheck"]["manifest"][key]
    old = {r["case"]: r for r in table("recheck", RESULTS)}
    new = {r["case"]: r for r in table("recheck")}
    assert len(old) == 60 and old.keys() == new.keys()
    assert all(old[k]["status"] == new[k]["status"] == "ok" for k in old)
    assert sum(int(old[k]["input"]) > int(new[k]["input"]) for k in old) == 58
    assert total(old.values(), "input") - total(new.values(), "input") == 75950
    assert all(float(old[k]["seconds"]) < float(new[k]["seconds"]) for k in old)
    assert median(float(r["seconds"]) for r in old.values()) == pytest.approx(5.823)
    assert previous["public"]["sha256"] == REPORT["public"]["sha256"]
    original = {r["id"]: r for r in table("public", RESULTS)}
    for mode, counts in zip(MODES, [(5, 15, 0), (2, 18, 0), (1, 18, 1)], strict=True):
        changes = [
            (int(r[mode]) - int(original[r["id"]][mode])) / int(r["total"]) for r in table("public")
        ]
        assert (
            sum(d > 0 for d in changes),
            changes.count(0),
            sum(d < 0 for d in changes),
        ) == counts
        assert mean(changes) == pytest.approx(
            METRICS["public"][mode] - previous["metrics"]["public"][mode]
        )


@pytest.mark.parametrize("root", PROVIDERS.values())
def test_context_records_and_provenance(root):
    report = summary(root)
    runs = [report[k] for k in ("paired", "public", "context")]
    runs.extend(report[k]["manifest"] for k in ("recheck", "holdout") if k in report)
    assert len({run["lock_sha256"] for run in runs}) == 1
    assert all(run["dirty"] is False and len(run["commit"]) == 40 for run in runs)
    assert len({run["embedding_id"] for run in runs if "embedding_id" in run}) == 1
    rows = table("context", root)
    assert len(rows) == 9
    for mode, stats in report["metrics"]["context"].items():
        group = [r for r in rows if r["mode"] == mode]
        assert len({r["task"] for r in group}) == 3
        assert stats["ok"] == sum(r["ok"] == "True" for r in group)
        assert stats["seconds"] == pytest.approx(sum(float(r["seconds"]) for r in group))
        for key in ("calls", "input", "output", "summary_input", "summary_calls"):
            assert stats[key] == total(group, key)


@pytest.mark.parametrize("revision", ["4092af5", "5f4057f"])
def test_revision_runs_use_matching_settings(revision):
    runs = set()
    manifests = []
    for provider, root in PROVIDERS.items():
        original = summary(root)["paired"]
        records = summary(REVISIONS / revision / provider)
        assert set(records) == ({"holdout"} if revision == "4092af5" else {"holdout", "recheck"})
        for name, record in records.items():
            info = record["manifest"]
            assert record["run"] not in runs
            runs.add(record["run"])
            assert info["dirty"] is False and info["commit"].startswith(revision)
            assert info["workers"] == (5 if name == "recheck" else 3)
            assert info["model"] == original["model"]
            for key in ("embedding_id", "lock_sha256", "day", "seed"):
                assert info[key] == original[key]
            manifests.append(info)
    for key in ("commit", "embedding_id", "lock_sha256", "day", "seed"):
        assert len({m[key] for m in manifests}) == 1


def test_deepseek_published_chat_usage_and_off_peak_estimate():
    primary = [r for name in ("tasks", "context", "holdout") for r in table(name, DEEPSEEK)]
    revisions = table("holdout", REVISIONS / "4092af5" / "deepseek")
    for name in ("holdout", "recheck"):
        revisions.extend(table(name, REVISIONS / "5f4057f" / "deepseek"))
    for rows, counts, cost in (
        (primary, (1074, 1571129, 1059707, 94977), 0.91252414),
        (revisions, (749, 879498, 488047, 85480), 0.74313194),
    ):
        assert all(0 <= int(r["cached"]) <= int(r["input"]) for r in rows)
        assert tuple(total(rows, k) for k in ("calls", "input", "cached", "output")) == counts
        _, tokens, cached, output = counts
        assert (tokens - cached + 0.02 * cached + 4 * output) / 1e6 == pytest.approx(cost)
