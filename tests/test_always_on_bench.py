import csv
import json
import math
import statistics
from pathlib import Path

import pytest

from assistant.database.session import session
from assistant.insights.do import InsightDO, RunDO
from assistant.insights.evidence import snapshot
from assistant.insights.worker import select_batch
from evals import always_on_bench as bench
from evals.always_on import worker_state


def test_paired_inputs_are_independent_and_both_topics_eligible(tmp_path):
    cases = bench.cases()
    assert len(cases) == len({c["id"] for c in cases}) == 8
    for index, c in enumerate(cases):
        target = 1 + index % 2
        assert all(c[k] not in bench.question(c) for k in ("answer", "decoy"))
        for arm in bench.ARMS:
            root = tmp_path / c["id"] / arm
            bench.seed(root, c, target, False)
            sources = snapshot(root, 0)
            batch = select_batch(sources, list(sources))
            assert {x.key for x in batch} == {"notes:1:0", "notes:2:0", "todos:1", "todos:2"}
        assert bench.state(root.parent / "off") == bench.state(root)
        bench.seed(root.parent / "completed", c, target, True)
        remain = snapshot(root.parent / "completed", 0)
        assert set(remain) == set(sources) - {f"todos:{target}"}


def test_copy_published_insights_keeps_control_arm_empty(tmp_path):
    source = tmp_path / "source"
    with session(source) as db:
        db.add(
            InsightDO(
                row_id=2,
                signature="key",
                conclusion="ok",
                refs='["todos:1"]',
                inferred=0,
                model="fixed",
                embedding=b"vector",
            )
        )
        db.add(RunDO(started=1, status="done", usage="{}"))
    bench.copy_insights(source, tmp_path / "on")
    assert worker_state(tmp_path / "on") == worker_state(source)
    assert worker_state(tmp_path / "off") == ({}, None)


def test_score_rejects_wrong_status_unrelated_detail_and_writes():
    c = bench.cases()[0]
    record = {
        "reply": "未完成 " + c["answer"],
        "arm": "on",
        "error": "",
        "before": "x",
        "after": "x",
        "elapsed_ms": 1,
        "trace": {"support": ["k"], "tools": [], "calls": [], "embeddings": [], "memory_ops": []},
    }
    refs = {"k": {"notes:1:0", "todos:1"}}
    good = bench.score(c, False, record, refs, 1)
    assert good["correct"] and good["linked"] and not good["other_source"]
    assert not bench.mentioned("Q731", "未完成，Q7310")
    assert not bench.mentioned("CK927", "已完成 CK927X")
    assert bench.mentioned("W274", "已完成｜W274。")
    assert not bench.score(c, True, {**record, "reply": "并非已完成 " + c["answer"]}, refs, 1)[
        "correct"
    ]
    assert bench.score(c, True, record, refs, 1)["stale"]
    for bad in (
        {"error": "failed"},
        {"after": "y"},
        {"reply": "已完成 " + c["answer"]},
        {"reply": record["reply"] + c["decoy"]},
    ):
        assert not bench.score(c, False, {**record, **bad}, refs, 1)["correct"]


def test_recount_checks_matching_input_and_counts_missing_batch(tmp_path, monkeypatch):
    case = bench.cases()[0]
    monkeypatch.setattr(bench, "cases", lambda: [case])
    folder = tmp_path / case["id"]
    folder.mkdir()
    bench.save(tmp_path / "manifest.json", {"cases_sha256": bench.case_hash(), "embedding": "test"})
    for state in bench.STATES:
        for arm in bench.ARMS:
            turn = folder / f"{state}-{arm}" / "turn.json"
            turn.parent.mkdir()
            bench.save(
                turn,
                {
                    "state": state,
                    "query": bench.question(case),
                    "id": case["id"],
                    "embedding": "test",
                    "reply": "",
                    "arm": arm,
                    "error": "failed",
                    "before": "x",
                    "after": "x",
                    "elapsed_ms": 1,
                    "trace": {"tools": [], "calls": [], "embeddings": []},
                },
            )
    with pytest.raises(ValueError, match="缺少"):
        bench.recount(tmp_path)
    bench.save_assessment(folder)
    result = bench.recount(tmp_path)
    assert result["summary"]["on"]["errors"] == 2
    assert result["workers"][0]["status"] == "not_started"
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    engine = create_engine("sqlite:///" + str(folder / "dreams.sqlite"))
    for cls in (InsightDO, RunDO):
        cls.__table__.create(engine)
    with Session(engine) as db:
        db.add(
            InsightDO(
                account_id="test",
                signature="sig",
                row_id=1,
                conclusion="ignored",
                refs='{"todos:1":[],"notes:1:0":[]}',
                inferred=1,
                model="test",
                embedding=b"",
            )
        )
        db.add(
            RunDO(
                account_id="test",
                started=1.0,
                status="done",
                usage='{"elapsed":2,"chat":[],"embedding":[]}',
            )
        )
        db.commit()
    engine.dispose()
    assert bench.recount(tmp_path) == result
    (folder / "assessment.json").unlink()
    before = (folder / "dreams.sqlite").read_bytes()
    worker = bench.recount(tmp_path)["workers"][0]
    assert worker["status"] == "done" and worker["linked"] and worker["elapsed_ms"] == 2000
    assert (folder / "dreams.sqlite").read_bytes() == before
    row = json.loads(turn.read_text(encoding="utf-8"))
    turn.write_text(json.dumps({**row, "before": "wrong"}), encoding="utf-8")
    with pytest.raises(ValueError, match="快照"):
        bench.recount(tmp_path)


RESULTS = Path(__file__).resolve().parents[1] / "docs" / "results" / "always-on"


def test_published_pair_results():
    data = json.loads((RESULTS / "online.json").read_text(encoding="utf8"))
    assert data["manifest"]["cases_sha256"] == bench.case_hash()
    assert not data["manifest"]["dirty"]
    rows = data["turns"]
    cases = {c["id"] for c in bench.cases()}
    assert len(rows) == 32
    assert {(r["pair"], r["arm"]) for r in rows} == {
        (f"{c}-{state}", arm) for c in cases for state in bench.STATES for arm in bench.ARMS
    }
    assert data["summary"] == bench.summarize(rows)
    workers = data["workers"]
    assert len(workers) == 8 and {w["id"] for w in workers} == cases
    assert all(w["status"] == "done" and w["published"] == 2 and w["linked"] for w in workers)
    assert [(r["pair"], r["arm"]) for r in rows if not r["correct"]] == [("print-done", "on")]
    for r in rows:
        assert not r["error"] and not r["changed"] and not r["stale"]
        assert r["correct"] == (r["status"] and r["detail"] and not r["decoy"])
        assert r["other_source"] == (r["arm"] == "on")
        assert r["linked"] == (r["arm"] == "on" and r["pair"].endswith("-open"))
    for arm, expected in (("off", [54, 67986, 2121, 41]), ("on", [58, 51028, 3826, 34])):
        totals = [x for x in rows if x["arm"] == arm]
        if arm == "on":
            totals.extend(workers)
        assert [
            sum(r.get(k, 0) for r in totals) for k in ("calls", "input", "output", "tools")
        ] == expected


def test_published_durable_history_and_timings():
    data = json.loads((RESULTS / "scaling.json").read_text(encoding="utf8"))
    online = json.loads((RESULTS / "online.json").read_text(encoding="utf8"))
    for k in ("commit", "dirty", "lock_sha256"):
        assert data["manifest"][k] == online["manifest"][k]
    with (RESULTS / "latency.csv").open(encoding="utf8", newline="") as file:
        raw = list(csv.DictReader(file))
    assert [(int(r["run"]), int(r["turn"])) for r in raw] == [
        (run, n) for run in (1, 2) for n in range(1, 1001)
    ]
    results = {(r["run"], r["arm"], r["turns"]): r for r in data["samples"]}
    assert len(results) == len(data["samples"]) == 14
    for run in (1, 2):
        for arm in ("legacy", "web"):
            start = 0
            for stop in (80, 160, 320, 1000) if arm == "web" else (80, 160, 320):
                part = results[run, arm, stop]
                times = sorted(
                    float(r[arm + "_ms"])
                    for r in raw
                    if int(r["run"]) == run and start < int(r["turn"]) <= stop
                )
                assert len(times) == part["n"]
                assert statistics.median(times) == pytest.approx(part["p50_ms"], abs=0.00501)
                assert times[math.ceil(0.95 * len(times)) - 1] == pytest.approx(
                    part["p95_ms"], abs=0.00501
                )
                start = stop
        for (arm, stop), values in {
            ("legacy", 320): (300826624, 254),
            ("web", 320): (131072, 13),
            ("web", 1000): (393216, 45),
        }.items():
            row = results[run, arm, stop]
            assert (row["net"], row["summaries"]) == values
        assert results[run, "web", 1000]["after_revoke"] == [999, 999]
    for arm, p50, p95 in [("legacy", 52.165, 78.241), ("web", 23.953, 25.987)]:
        samples = sorted(float(r[arm + "_ms"]) for r in raw if int(r["turn"]) <= 320)
        assert len(samples) == 640
        assert statistics.median(samples) == pytest.approx(p50, abs=0.00051)
        assert samples[math.ceil(0.95 * len(samples)) - 1] == pytest.approx(p95, abs=0.00051)


def test_published_entity_recheck():
    baseline = json.loads((RESULTS / "online.json").read_text(encoding="utf8"))
    data = json.loads((RESULTS / "online-entity.json").read_text(encoding="utf8"))
    for key in ("model", "embedding", "cases_sha256", "lock_sha256", "dirty"):
        assert data["manifest"][key] == baseline["manifest"][key]
    rows = data["turns"]
    assert len(rows) == 32
    assert {(r["pair"], r["arm"]) for r in rows} == {
        (r["pair"], r["arm"]) for r in baseline["turns"]
    }
    assert data["summary"] == bench.summarize(rows)
    for row in rows:
        assert row["correct"] and not any(
            row[k] for k in ("stale", "decoy", "other_source", "changed")
        )
        expected = row["arm"] == "on" and row["pair"].endswith("-open")
        assert row["linked"] == expected and row["injected"] == int(expected)
    assert len(data["workers"]) == 8
    assert all(worker["status"] == "done" and worker["linked"] for worker in data["workers"])
    groups = {
        "off": [r for r in rows if r["arm"] == "off"],
        "on": [r for r in rows if r["arm"] == "on"] + data["workers"],
    }
    assert [
        [sum(r.get(k, 0) for r in group) for k in ("calls", "input", "output", "tools")]
        for group in groups.values()
    ] == [[56, 71677, 2270, 46], [59, 60839, 4002, 38]]
