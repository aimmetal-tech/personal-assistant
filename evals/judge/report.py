"""Recount validated ballots offline. Export only IDs, enums, counts and timings."""

import json
from collections import Counter, defaultdict
from itertools import combinations

from evals.judge.rubric import DIMENSIONS, PANEL, decide
from evals.judge.runner import receipt, reopen
from evals.report import csv_table


def agreement(triples, panel=PANEL):
    """Fleiss' kappa on fully observed binary votes, excluding all abstentions."""
    n = len(triples)
    pairs = {}
    for i, j in combinations(range(len(panel)), 2):
        count = sum(t[i] == t[j] for t in triples)
        pairs[f"{panel[i]} / {panel[j]}"] = {"same": count, "rate": count / n if n else None}
    unanimous = sum(len(set(t)) == 1 for t in triples)
    kappa = None
    if n:
        observed = sum(p["same"] for p in pairs.values()) / (3 * n)
        prevalence = sum(t.count("pass") for t in triples) / (3 * n)
        expected = prevalence**2 + (1 - prevalence) ** 2
        if expected < 1:
            kappa = (observed - expected) / (1 - expected)
    return {
        "complete": n,
        "unanimous": unanimous,
        "rate": unanimous / n if n else None,
        "pairs": pairs,
        "fleiss_kappa": kappa,
    }


def usage(attempts):
    stats = {
        "attempts": len(attempts),
        "retries": max(len(attempts) - 1, 0),
        "seconds": round(sum(a["seconds"] for a in attempts), 3),
    }
    for name in ("input", "output", "cached"):
        stats[name + "_known"] = sum(a[name] for a in attempts if a[name] is not None)
        stats[name + "_unknown"] = sum(a[name] is None for a in attempts)
    return stats


def group_counts(rows):
    n = len(rows)
    status = Counter(r["semantic"] for r in rows)
    passed, pending = status["pass"], status["pending"]
    return {
        "total": n,
        "strict_ok": sum(r["strict"] == "ok" for r in rows),
        "hard_fail": sum(bool(r["hard"]) for r in rows),
        "semantic_ok": passed,
        "semantic_fail": status["fail"],
        "pending": pending,
        "lower": passed / n,
        "upper": (passed + pending) / n,
        "strict_fail_semantic_pass": sum(
            r["strict"] != "ok" and r["semantic"] == "pass" for r in rows
        ),
        "strict_pass_semantic_fail": sum(
            r["strict"] == "ok" and r["semantic"] == "fail" for r in rows
        ),
    }


def tally(items, receipts, panel=PANEL):
    tasks, votes = [], []
    groups = defaultdict(list)
    complete = defaultdict(list)
    calibration = Counter()
    for item in items:
        ids = {
            "source": item.source,
            "model": item.model,
            "suite": item.suite,
            "mode": item.mode,
            "case": item.case,
        }
        ballots = []
        for model in panel:
            result = receipts(item, model)
            ballot, attempts = result["ballot"], result["attempts"]
            ballots.append(ballot)
            row = {
                **ids,
                "judge": model,
                "status": attempts[-1]["status"] if attempts else "missing",
                "attempt_statuses": "|".join(a["status"] for a in attempts),
                **usage(attempts),
            }
            for dim in DIMENSIONS:
                row[dim] = ballot[dim]["verdict"] if ballot else "missing"
                row[dim + "_reason"] = ballot[dim]["reason"] if ballot else ""
            votes.append(row)
        final, decisions = decide(item.hard, item.applicable, ballots)
        task = {
            **ids,
            "strict": item.strict,
            "hard": item.hard,
            "semantic": final,
            **{d: decisions.get(d, "not_applicable") for d in DIMENSIONS},
        }
        tasks.append(task)
        groups[f"{item.model}/{item.suite}/{item.mode}"].append(task)
        individual = []
        for dim in item.applicable:
            values = tuple(b[dim]["verdict"] if b else "missing" for b in ballots)
            if set(values) <= {"pass", "fail"}:
                complete[dim].append(values)
                individual.append(values)
        if len(individual) == len(item.applicable):
            # Count raters' own conclusions without inflating agreement via hard vetoes.
            complete["overall"].append(
                tuple(
                    "fail" if "fail" in column else "pass"
                    for column in zip(*individual, strict=True)
                )
            )
        if item.gold is not None:
            calibration["total"] += 1
            calibration["panel"] += decisions == item.gold
            for judge, ballot in zip(panel, ballots, strict=True):
                calibration[judge] += int(
                    bool(ballot)
                    and all(ballot[d]["verdict"] == answer for d, answer in item.gold.items())
                )
    costs = {}
    for model in panel:
        group = [v for v in votes if v["judge"] == model]
        costs[model] = {
            "expected": len(group),
            "valid": sum(v["status"] == "ok" for v in group),
            "attempt_statuses": dict(
                Counter(s for v in group for s in v["attempt_statuses"].split("|") if s)
            ),
            **{k: round(sum(v[k] for v in group), 3) for k in usage([])},
        }
    stats = {
        "groups": {key: group_counts(rows) for key, rows in groups.items()},
        "judges": costs,
        "agreement": {dim: agreement(complete[dim], panel) for dim in ("overall", *DIMENSIONS)},
    }
    if calibration:
        stats["calibration"] = dict(calibration)
    return stats, tasks, votes


def report(folder, out=None):
    items, metadata = reopen(folder)
    stats, tasks, votes = tally(
        items, lambda item, model: receipt(folder, item, model), metadata["panel"]
    )
    if out is not None:
        out.mkdir(parents=True, exist_ok=False)
        csv_table(out / "tasks.csv", tasks)
        csv_table(out / "votes.csv", votes)
        # Do not blindly copy the local manifest or expose free-text judge evidence.
        info = {
            k: metadata[k]
            for k in (
                "preset",
                "sources",
                "records",
                "log_sha256",
                "input_sha256",
                "panel",
                "version",
                "rubric_sha256",
                "service_id",
                "commit",
                "lock_sha256",
                "dirty",
            )
        }
        (out / "summary.json").write_text(
            json.dumps({"manifest": info, **stats}, indent=2, ensure_ascii=False) + "\n",
            encoding="utf8",
        )
    return stats
