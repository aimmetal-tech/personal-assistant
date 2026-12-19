from collections import Counter

from evals.longmemeval import TYPES, chunks, select
from evals.run import TOMORROW, judge, load_cases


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
