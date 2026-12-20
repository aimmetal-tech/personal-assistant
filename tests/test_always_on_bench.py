import json
from contextlib import closing

import pytest

from assistant.dreams import Worker, select_batch
from assistant.evidence import snapshot
from evals import always_on_bench as bench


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
    with closing(Worker(folder)):
        pass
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
    result = bench.recount(tmp_path)
    assert result["summary"]["on"]["errors"] == 2
    assert result["workers"][0]["status"] == "not_started"
    row = json.loads(turn.read_text(encoding="utf-8"))
    turn.write_text(json.dumps({**row, "before": "wrong"}), encoding="utf-8")
    with pytest.raises(ValueError, match="快照"):
        bench.recount(tmp_path)
