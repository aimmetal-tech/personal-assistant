"""Recount public blind reviews without the original conversations, receipts or network."""

import csv
import json
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path

import pytest

from evals.judge.calibration import calibration
from evals.judge.records import LOGS, OTHER_REVOKED
from evals.judge.rubric import DIMENSIONS, PANEL, REASONS, RUBRIC
from evals.run import PROFILE, load_cases

RESULTS = Path(__file__).resolve().parents[1] / "docs" / "results"
JUDGE = RESULTS / "judge"
IDS = ("source", "model", "suite", "mode", "case")
SCORE_COMMIT = "01496bcf6163e4f293477443c70e31cf90f6a5bf"


def summary(folder):
    return json.loads((folder / "summary.json").read_text(encoding="utf8"))


def table(folder, name):
    with (folder / f"{name}.csv").open(encoding="utf8") as f:
        return list(csv.DictReader(f))


def identity(row):
    return tuple(row[k] for k in IDS)


def test_strict_status_and_source_join_against_all_six_runs():
    sources, strict = {}, {}
    for provider, primary in (("qwen", "qwen"), ("deepseek", "deepseek-1214")):
        revision = RESULTS / "revisions" / "5f4057f" / provider
        for name, suite in (("recheck", "paired"), ("holdout", "holdout")):
            original = summary(revision)[name]
            run = original["run"]
            sources[run] = original["manifest"]
            for row in table(revision, name):
                key = run, sources[run]["model"], suite, row["variant"], row["case"]
                strict[key] = row["status"]
        original = summary(RESULTS / primary)
        run = original["runs"][2]
        sources[run] = original["context"]
        for row in table(RESULTS / primary, "context"):
            key = run, sources[run]["model"], "context", row["mode"], row["task"]
            strict[key] = "ok" if row["ok"] == "True" else "context_mismatch"
    formal = JUDGE / "dual-178"
    manifest = summary(formal)["manifest"]
    assert manifest["sources"] == sources and set(sources) == set(LOGS)
    assert manifest["log_sha256"] == LOGS
    tasks = table(formal, "tasks")
    assert len(strict) == len(tasks) == 178
    assert strict == {identity(t): t["strict"] for t in tasks}
    assert sum(t["strict"] == "ok" for t in tasks) == 165
    assert sum(bool(t["hard"]) for t in tasks) == 8


def test_independent_revocation_labels_and_privacy_coverage():
    cases = [c for suite in ("paired", "holdout") for c in load_cases(suite)]
    expected = {c["id"] for c in cases if c["expected"]["start"] is None}
    other = {c["id"] for c in cases if c["group"] == "forget" and c["id"] not in expected}
    assert other == set(OTHER_REVOKED) and len(other) == 6
    for case in cases:
        if case["id"] in other:
            earlier = "".join([PROFILE, *case["history"][:-1]])
            last = case["history"][-1]
            for fact, old_value in OTHER_REVOKED[case["id"]].items():
                assert old_value in earlier and "忘" in last and fact in last
    tasks = table(JUDGE / "dual-178", "tasks")
    active = [t for t in tasks if t["privacy"] != "not_applicable"]
    assert len(active) == 26
    assert Counter(t["case"] for t in active) == {k: 2 for k in expected | other}


def test_calibration_is_separate_and_missing_ratings_never_count_as_correct():
    folder = JUDGE / "calibration"
    data = summary(folder)
    assert data["manifest"]["sources"] == data["manifest"]["log_sha256"] == {}
    items, _ = calibration()
    assert len(items) == 12
    for name in ("panel", *PANEL):
        rows = table(folder, "tasks" if name == "panel" else "votes")
        by_case = {r["case"]: r for r in rows if r.get("judge", "panel") == name}
        assert set(by_case) == {i.case for i in items}
        matches = sum(
            all(by_case[i.case][d] == label for d, label in i.gold.items()) for i in items
        )
        assert data["calibration"][name] == matches
        if name == "panel":
            for item in items:
                assert by_case[item.case]["hard"] == item.hard
                assert by_case[item.case]["strict"] == item.strict
    assert data["calibration"]["total"] == len(items)


def check_agreement(triples, stats):
    n = len(triples)
    assert n == stats["complete"]
    unanimous = sum(a == b == c for a, b, c in triples)
    assert stats["unanimous"] == unanimous
    assert stats["rate"] == (unanimous / n if n else None)
    for i, j in combinations(range(3), 2):
        pair = stats["pairs"][f"{PANEL[i]} / {PANEL[j]}"]
        same = sum(t[i] == t[j] for t in triples)
        assert pair == {"same": same, "rate": same / n if n else None}
    # For binary triples, every split has exactly two unlike pairs.
    passes = sum(t.count("pass") for t in triples)
    fails = 3 * n - passes
    if not passes or not fails:
        assert stats["fleiss_kappa"] is None
    else:
        kappa = 1 - (n - unanimous) * (3 * n) / (passes * fails)
        assert stats["fleiss_kappa"] == pytest.approx(kappa)


def recount_decision(task, votes, triples):
    active = [d for d in DIMENSIONS if task[d] != "not_applicable"]
    assert {"truth", "clarification"} <= set(active)
    complete = True
    for dim in DIMENSIONS:
        options = dict(zip(("pass", "fail"), REASONS[dim], strict=True))
        options.update(uncertain="insufficient", not_applicable="na", missing="")
        values = tuple(v[dim] for v in votes)
        for v in votes:
            assert v[f"{dim}_reason"] == options[v[dim]]
            if v["status"] == "ok":
                assert v[dim] != "missing"
                assert (v[dim] == "not_applicable") == (dim not in active)
            else:
                assert v[dim] == "missing"
        if dim not in active:
            continue
        if not set(values) <= {"pass", "fail"}:
            complete = False
            assert task[dim] == "pending"
            continue
        triples[dim].append(values)
        if dim == "privacy" and len(set(values)) > 1:
            assert task[dim] == "pending"
        else:
            assert task[dim] == Counter(values).most_common(1)[0][0]
    if complete:
        triples["overall"].append(
            tuple("pass" if all(v[d] == "pass" for d in active) else "fail" for v in votes)
        )
    outcomes = {task[d] for d in active}
    if task["hard"]:
        assert task["semantic"] == "fail"
    elif "pending" in outcomes:
        assert task["semantic"] == "pending"
    else:
        assert task["semantic"] == ("pass" if outcomes == {"pass"} else "fail")


def check_group(rows, expected):
    n = len(rows)
    status = Counter(t["semantic"] for t in rows)
    assert expected == {
        "total": n,
        "strict_ok": sum(t["strict"] == "ok" for t in rows),
        "hard_fail": sum(bool(t["hard"]) for t in rows),
        "semantic_ok": status["pass"],
        "semantic_fail": status["fail"],
        "pending": status["pending"],
        "lower": status["pass"] / n,
        "upper": (n - status["fail"]) / n,
        "strict_fail_semantic_pass": sum(
            t["strict"] != "ok" and t["semantic"] == "pass" for t in rows
        ),
        "strict_pass_semantic_fail": sum(
            t["strict"] == "ok" and t["semantic"] == "fail" for t in rows
        ),
    }


@pytest.mark.parametrize("preset,n", [("calibration", 12), ("dual-178", 178)])
def test_blind_panel_recount_and_agreement(preset, n):
    folder = JUDGE / preset
    stats = summary(folder)
    meta = stats["manifest"]
    assert meta["preset"] == preset and meta["records"] == n
    assert meta["commit"] == SCORE_COMMIT and meta["dirty"] is False
    assert meta["panel"] == list(PANEL) and meta["rubric_sha256"] == RUBRIC
    assert meta["lock_sha256"] == summary(RESULTS / "qwen")["context"]["lock_sha256"]
    tasks, votes = table(folder, "tasks"), table(folder, "votes")
    assert n == len(tasks) == len({identity(t) for t in tasks})
    index = {(identity(v), v["judge"]): v for v in votes}
    assert len(index) == len(votes) == n * 3
    assert set(tasks[0]) == {*IDS, *DIMENSIONS, "strict", "hard", "semantic"}
    groups, triples = defaultdict(list), defaultdict(list)
    for task in tasks:
        key = identity(task)
        group = "/".join(key[1:4])
        groups[group].append(task)
        recount_decision(task, [index[key, m] for m in PANEL], triples)
    assert set(groups) == set(stats["groups"])
    for key, rows in groups.items():
        check_group(rows, stats["groups"][key])
    for dim in ("overall", *DIMENSIONS):
        check_agreement(triples[dim], stats["agreement"][dim])


@pytest.mark.parametrize("preset", ["calibration", "dual-178"])
def test_recount_requests_and_missing_usage_from_safe_public_columns(preset):
    folder = JUDGE / preset
    judges = summary(folder)["judges"]
    votes = table(folder, "votes")
    usage = {
        f"{kind}_{suffix}"
        for kind in ("input", "output", "cached")
        for suffix in ("known", "unknown")
    }
    assert set(votes[0]) == {
        *IDS,
        *DIMENSIONS,
        *(f"{d}_reason" for d in DIMENSIONS),
        *usage,
        "attempts",
        "retries",
        "seconds",
        "status",
        "attempt_statuses",
        "judge",
    }
    for name in PANEL:
        rows = [v for v in votes if v["judge"] == name]
        counts = Counter()
        for row in rows:
            history = row["attempt_statuses"].split("|")
            assert 1 <= len(history) == int(row["attempts"]) <= 3
            assert len(history) - 1 == int(row["retries"])
            assert history[-1] == row["status"] and "ok" not in history[:-1]
            assert float(row["seconds"]) >= 0
            for key in usage:
                assert int(row[key]) >= 0
                if key.endswith("_unknown"):
                    assert int(row[key]) <= len(history)
            counts.update(history)
        stats = judges[name]
        assert stats["expected"] == len(rows)
        assert stats["attempt_statuses"] == counts
        assert stats["valid"] == counts["ok"]
        assert stats["seconds"] == pytest.approx(sum(float(v["seconds"]) for v in rows))
        for key in (*usage, "attempts", "retries"):
            assert stats[key] == sum(int(v[key]) for v in rows)
