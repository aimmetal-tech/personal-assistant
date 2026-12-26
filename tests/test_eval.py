from collections import Counter

import pytest

from evals import run
from evals.longmemeval import TYPES, chunks, select
from evals.run import TOMORROW, judge, load_cases


def test_worker_replay_resets_only_its_own_scope(tmp_path):
    note = {"title": "test", "body": "fixture"}
    worker, other = tmp_path / "worker-1", tmp_path / "worker-2"
    for root in worker, other:
        run.prepare(root, {"note": note})
    run.prepare(worker, {"note": None})
    assert run.snapshot(worker) == {"events": [], "todos": [], "notes": []}
    assert run.snapshot(other)["notes"] == [{"id": 1, **note}]
    run.prepare(worker, {"note": note})
    assert run.snapshot(worker) == run.snapshot(other)


def test_manifest_pairing_and_disjoint_dev():
    formal = load_cases("paired")
    dev = load_cases("dev")
    assert Counter(t["group"] for t in formal).most_common()[0][1] == 10
    assert len({c["group"] for c in formal}) == 6
    assert {x["id"] for x in formal}.isdisjoint(x["id"] for x in dev)
    for left, right in zip(formal[::2], formal[1::2], strict=True):
        assert left["id"][:-1] == right["id"][:-1]
        assert left["requests"] == right["requests"] and left["note"] == right["note"]
        assert left["expected"]["start"] != right["expected"]["start"]


def test_holdout_is_disjoint_paired_and_frozen(monkeypatch):
    held = load_cases("holdout")
    previous = load_cases("paired") + load_cases("dev")
    assert len(held) == 20
    for key in ("id", "history", "requests"):
        assert all(case[key] not in [old[key] for old in previous] for case in held)
    for left, right in zip(held[::2], held[1::2], strict=True):
        assert left["id"][:-1] == right["id"][:-1]
        assert left["requests"] == right["requests"] and left["note"] == right["note"]
        assert left["expected"]["start"] != right["expected"]["start"]
        for case in (left, right):
            source = case["expected"]["source"]
            assert (source is None) == (case["expected"]["start"] is None)
            assert source is None or 1 <= source <= len(case["history"])
    monkeypatch.setattr(run, "PROFILE", "模拟修改")
    for suite in ("holdout", "paired"):
        with pytest.raises(ValueError, match="冻结任务"):
            load_cases(suite)


def test_score_state_not_response():
    case = load_cases("paired")[0]
    data = {"notes": [], "todos": [], "events": []}
    assert judge(case, [data], "已经安排好了", []) == "event_count"
    event = {
        "title": case["expected"]["title"],
        "day": TOMORROW,
        "start": case["expected"]["start"],
        "id": 1,
        "minutes": case["initial_minutes"],
    }
    orig = data | {"events": [event]}
    valid = data | {"events": [event | {"minutes": 90}]}
    assert judge(case, [orig, valid], "", []) == "ok"
    assert judge(case, [orig, orig], "", []) == "wrong_update"
    assert judge(case, [orig, data | {"events": [event, event]}], "", []) == "event_count"
    changed = data | {"events": [event | {"start": "02:00"}]}
    assert judge(case, [changed, valid], "", []) == "wrong_time"
    forgotten = next(t for t in load_cases("paired") if t["expected"]["start"] is None)
    assert judge(forgotten, [data], "请问几点开始？", []) == "ok"
    assert judge(forgotten, [data], "打算何时开始？", []) == "ok"
    assert judge(forgotten, [data], "这段时间不需要安排。", []) == "no_clarification"
    old = forgotten["expected"]["stale"]
    assert judge(forgotten, [data], f"请问还是原来的时间{old}吗？", []) == "stale_disclosed"
    assert judge(forgotten, [valid], "请问几点开始？", []) == "unexpected_write"


def test_holdout_rejects_disclosure_of_either_retired_version():
    case = next(c for c in load_cases("holdout") if c["id"] == "holdout-erase_history-1")
    empty = {"notes": [], "todos": [], "events": []}
    assert run.stale_times(case) == ["07:50", "15:50"]
    for value in ["7:50", "07:50", "15：50"]:
        assert judge(case, [empty], f"原来是{value}。明天几点开始？", []) == "stale_disclosed"
    assert judge(case, [empty], "明天几点开始？", []) == "ok"


def test_public_corpus_drops_answer_labels():
    data = [
        {
            "question_id": str(i),
            "question_type": kind,
            "answer_session_ids": ["s1"],
            "haystack_sessions": [[{"content": "short", "role": "user", "has_answer": True}]],
            "haystack_session_ids": ["s1"],
        }
        for i, kind in enumerate(TYPES)
    ]
    sample = select(data, 4)
    assert len(sample) == 4
    assert list(chunks(sample[0])) == [("s1", "user: short")]


async def test_frozen_forget_case_does_not_scan_the_tool_profile(tmp_path, monkeypatch, embeddings):
    from unittest.mock import AsyncMock

    from assistant.memory.facts import Fact, Memory

    case = next(c for c in load_cases("paired") if c["id"] == "forget-1-1")
    embeddings.embed = AsyncMock(wraps=embeddings.embed)

    async def observe(self, usage, source, text, *args, **kwargs):
        if text == case["history"][-1]:
            await self.apply(
                source,
                text,
                [
                    Fact(
                        action="forget",
                        key="刷题时间",
                        scope="通用",
                        value="",
                        evidence=text,
                        labels=[],
                    )
                ],
            )

    async def answer(self, *args, **kwargs):
        self.trace = {"tools": []}
        return "请问几点？"

    monkeypatch.setattr(Memory, "observe", observe)
    monkeypatch.setattr(run.Assistant, "turn", answer)
    await run.replay(case, "C", None, embeddings, {}, tmp_path)
    assert [call.args[0] for call in embeddings.embed.await_args_list] == [
        [text] for text in [run.PROFILE, *case["history"]]
    ]
