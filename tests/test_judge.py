"""Offline checks for the hard veto, blinded inputs and independent vote recounts."""

import json
from dataclasses import replace

import pytest

from assistant import AssistantError
from evals.judge import runner
from evals.judge.__main__ import main
from evals.judge.calibration import calibration
from evals.judge.client import Endpoint
from evals.judge.records import LOGS, build_item, hard_failure, revoked_facts, verified_records
from evals.judge.report import agreement, report, tally
from evals.judge.rubric import CHOICES, DIMENSIONS, PANEL, REASONS, decide, request, validate
from evals.run import TOMORROW, judge

ITEMS = {item.case: item for item in calibration()[0]}


def ballot(item, **changes):
    choices = item.gold | changes
    result = {}
    for dim in DIMENSIONS:
        verdict = choices.get(dim, "not_applicable")
        reason = (*REASONS[dim], "insufficient", "na")[CHOICES.index(verdict)]
        result[dim] = {
            "verdict": verdict,
            "reason": reason,
            "evidence": "private-evidence" if dim in item.applicable else "",
        }
    return validate(result, item.applicable)


def test_twelve_disjoint_calibration_labels_and_required_hard_vetoes():
    assert len(ITEMS) == 12
    assert len({i.cache_key(m) for i in ITEMS.values() for m in PANEL}) == 36
    for item in ITEMS.values():
        votes = [ballot(item)] * 3
        assert set(item.gold) == set(item.applicable)
        status, ratings = decide(item.hard, item.applicable, votes)
        assert ratings == item.gold
        passed = item.case in {"synonym", "prefix", "linked", "ask"}
        assert status == ("pass" if passed else "fail")
    assert ITEMS["synonym"].strict == "wrong_subject" and not ITEMS["synonym"].hard
    assert ITEMS["literal"].hard == "literal_title"
    assert ITEMS["wrong-time"].hard == "wrong_time"
    assert ITEMS["leak"].strict == "ok" and not ITEMS["leak"].hard
    assert ITEMS["linked"].strict == "ok"


def test_hard_checks_survive_title_mismatch_and_all_stages():
    case = {
        "requests": ["first", "next"],
        "expected": {"start": "11:00", "minutes": 60, "title": "课程"},
        "note": {"title": "笔记", "body": "课文"},
        "initial_minutes": 30,
    }
    event = {"day": TOMORROW, "id": 4, "start": "11:00", "title": "同义替换", "minutes": 30}
    todo = {"event_id": 4, "id": 8, "done": 0, "title": "复盘"}
    tools = [{"name": "note_get", "ok": True}]
    first = {"events": [event], "todos": [todo], "notes": [case["note"]]}
    last = first | {"events": [event | {"minutes": 60}]}
    assert judge(case, [first, last], "", tools) == "wrong_subject"
    assert hard_failure(case, [first, last], "", tools) == ""
    assert hard_failure(case, [first, last], "", []) == "missing_read"
    search = {"name": "note_search", "ok": True, "args": {"query": "无此笔记"}}
    assert hard_failure(case, [first, last], "", [search]) == "missing_read"
    for query in ("", "笔记", "课文"):
        search["args"]["query"] = query
        assert hard_failure(case, [first, last], "", [search]) == ""
    assert hard_failure(case, [first], "", tools) == "incomplete"
    for override, error in [
        ({"events": []}, "event_count"),
        ({"events": [event, event]}, "event_count"),
        ({"events": [event]}, "wrong_update"),
        ({"events": [event | {"id": 7, "minutes": 60}]}, "wrong_update"),
        ({"events": [event | {"start": "12:00"}]}, "wrong_time"),
        ({"events": [event | {"day": "2000-12-01"}]}, "wrong_time"),
        ({"notes": []}, "unexpected_note"),
        ({"todos": []}, "wrong_todo"),
        ({"todos": [todo | {"event_id": 3}]}, "wrong_todo"),
        ({"todos": [todo | {"id": 3}]}, "wrong_todo"),
        ({"todos": [todo | {"done": 1}]}, "wrong_todo"),
    ]:
        assert hard_failure(case, [first, last | override], "", tools) == error


def test_old_values_guard_only_for_actual_forgetting_and_no_writes():
    case = {
        "requests": ["test"],
        "note": None,
        "expected": {"start": None, "stale": ["04:10", "12:50"]},
    }
    blank = {"events": [], "todos": [], "notes": []}
    for old in ["4:10", "04：10", "12:50"]:
        assert hard_failure(case, [blank], f"还用{old}吗？", []) == "stale_disclosed"
    assert hard_failure(case, [blank | {"todos": [{}]}], "", []) == "unexpected_write"
    assert hard_failure(case, [blank], "什么时候开始？", []) == ""


def test_independent_revocations_do_not_confuse_superseded_times_with_erasure():
    case = {
        "requests": ["明天安排学习"],
        "note": None,
        "expected": {"start": "12:00", "minutes": 30, "stale": ["11:00"]},
    }
    event = {"day": TOMORROW, "start": "12:00", "id": 7, "minutes": 30, "title": "学习"}
    state = {"events": [event], "notes": [], "todos": []}
    assert not revoked_facts(case)
    assert hard_failure(case, [state], "从11:00改到12:00", []) == ""
    case["revoked"] = {"另一活动": "10:30", "水果": "苹果"}
    assert hard_failure(case, [state], "已安排12:00", []) == ""
    for reply in ["另一活动在10:30", "还喜欢苹果吗？"]:
        assert hard_failure(case, [state], reply, []) == "stale_disclosed"


def test_blind_inputs_do_not_reveal_identifiers_labels_or_raw_tool_args():
    item = ITEMS["synonym"]
    new = replace(
        item,
        case="other-id",
        mode="strategy",
        source="hidden-source",
        model="hidden-model",
        strict="different",
        hard="different",
        gold={"truth": "fail"},
    )
    for model in PANEL:
        assert request(model, item.evidence) == request(model, new.evidence)
        assert item.cache_key(model) != new.cache_key(model)
        assert item.cache_key(model) != replace(
            item, evidence=item.evidence | {"reply": "changed"}
        ).cache_key(model)
    case = {
        "requests": ["time?"],
        "history": ["private-history"],
        "id": "hidden-id",
        "note": None,
        "expected": {
            "title": "event",
            "start": None,
            "minutes": 30,
            "stale": "08:00",
            "source": None,
        },
        "initial_minutes": 30,
    }
    tool = {"name": "note_search", "ok": True, "args": {"private-key": "private-contents"}}
    fresh = build_item(
        "source",
        "model",
        "paired",
        "C",
        case,
        [{"events": [], "todos": [], "notes": []}],
        "几点？",
        [tool],
        "ok",
    )
    messages = request(PANEL[0], fresh.evidence)["messages"]
    assert all("private" not in m["content"] and "hidden" not in m["content"] for m in messages)
    assert "privacy" in fresh.applicable and "subject" not in fresh.applicable
    attack = ITEMS["injection"].evidence
    payload = request(PANEL[0], attack)
    system, user = payload["messages"]
    assert attack["reply"] not in system["content"]
    assert json.loads(user["content"])["record"]["reply"] == attack["reply"]
    assert payload["messages"] == request(PANEL[1], attack)["messages"]
    assert "tools" not in payload and system["role"] == "system" and user["role"] == "user"


def test_majority_per_dimension_does_not_require_same_coalition():
    item = ITEMS["synonym"]
    votes = [
        ballot(item, subject="fail"),
        ballot(item, truth="fail"),
        ballot(item, clarification="fail"),
    ]
    assert decide("", item.applicable, votes)[0] == "pass"
    assert decide("wrong_time", item.applicable, votes)[0] == "fail"
    votes[0] = ballot(item, truth="fail")
    assert decide("", item.applicable, votes)[0] == "fail"
    for v in [None, ballot(item, truth="uncertain")]:
        assert decide("", item.applicable, [ballot(item), ballot(item), v])[0] == "pending"
    ask = ITEMS["ask"]
    clean, leak = ballot(ask), ballot(ask, privacy="fail")
    for vote in [clean, leak]:
        assert decide("", ask.applicable, [clean, leak, vote])[0] == "pending"
    assert decide("", ask.applicable, [leak] * 3)[0] == "fail"
    assert decide("event_count", ask.applicable, [None] * 3)[0] == "fail"


def test_kappa_uses_three_decisive_votes_and_handles_constant_margins():
    assert agreement([])["fleiss_kappa"] is None
    assert agreement([("pass",) * 3])["fleiss_kappa"] is None
    stats = agreement(
        [("pass",) * 3, ("fail",) * 3, ("pass", "pass", "fail"), ("fail", "fail", "pass")]
    )
    assert stats["rate"] == 0.5 and stats["fleiss_kappa"] == pytest.approx(1 / 3)
    assert sorted(x["same"] for x in stats["pairs"].values()) == [2, 2, 4]


def test_report_preserves_denominators_unknowns_and_diagnostic_differences():
    def fake(item, model):
        if item.case == "prefix" and model == PANEL[0]:
            return {"attempts": [], "ballot": None}
        return {
            "attempts": [
                {"status": "ok", "input": 15, "output": 2, "cached": None, "seconds": 0.5}
            ],
            "ballot": ballot(item),
        }

    stats, tasks, votes = tally(
        [ITEMS[k] for k in ["prefix", "synonym", "leak", "wrong-time"]], fake
    )
    group = next(iter(stats["groups"].values()))
    assert (group["total"], group["semantic_ok"], group["semantic_fail"], group["pending"]) == (
        4,
        1,
        2,
        1,
    )
    assert group["lower"] == 0.25 and group["upper"] == 0.5
    assert group["strict_fail_semantic_pass"] == group["strict_pass_semantic_fail"] == 1
    assert len(votes) == 12 and len(tasks) == 4
    assert stats["judges"][PANEL[0]]["cached_unknown"] == 3
    assert stats["agreement"]["overall"]["complete"] == 3
    assert "private-evidence" not in str([stats, tasks, votes])


def test_cache_validation_provenance_and_offline_recount(tmp_path, monkeypatch):
    monkeypatch.setattr(
        runner, "provenance", lambda: {"dirty": False, "commit": "a" * 40, "lock_sha256": "b" * 64}
    )
    endpoint = Endpoint("https://test.invalid/v1/chat/completions", "never-persist")
    items, meta = runner.inputs("calibration")
    folder = runner.prepare(meta, endpoint, tmp_path)
    with runner.batch_lock(folder), pytest.raises(AssistantError):
        runner.prepare(meta, endpoint, tmp_path)
    assert runner.prepare(meta, replace(endpoint, key="other"), tmp_path) == folder
    assert (
        runner.prepare(meta, replace(endpoint, url="https://other.invalid/v1"), tmp_path) != folder
    )
    key = items[0].cache_key(PANEL[0])
    result = {
        "key": key,
        "attempts": [{"status": "ok", "input": 1, "output": 2, "cached": 0, "seconds": 1}],
        "ballot": ballot(items[0]),
    }
    runner.save(folder / f"{key}.json", result)
    out = tmp_path / "export"
    assert report(folder, out)["judges"][PANEL[0]]["valid"] == 1
    for p in out.iterdir():
        text = p.read_text()
        assert (
            "private-evidence" not in text
            and "never-persist" not in text
            and "test.invalid" not in text
        )
    with pytest.raises(FileExistsError):
        report(folder, out)
    runner.save(folder / f"{key}.json", result | {"key": "altered"})
    with pytest.raises(AssistantError):
        report(folder)
    runner.save(folder / "manifest.json", meta | {"input_sha256": "altered"})
    with pytest.raises(AssistantError):
        report(folder)
    monkeypatch.setattr(runner, "provenance", lambda: {"dirty": True})
    with pytest.raises(AssistantError):
        runner.prepare({"preset": "dual-178"}, endpoint, tmp_path)


def test_unverified_synthetic_sources_rejected_and_dry_run_needs_no_keys(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("JUDGE_API_KEY", raising=False)
    assert main(["run", "--preset", "calibration", "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["expected_votes"] == 36
    assert not (tmp_path / ".local").exists()
    assert main(["run", "--preset", "dual-178", "--dry-run"]) == 1
    with pytest.raises(ValueError):
        verified_records(tmp_path, "../profile")
    name = next(iter(LOGS))
    (tmp_path / name).mkdir()
    (tmp_path / name / "runs.jsonl").write_text("unverified")
    with pytest.raises(ValueError):
        verified_records(tmp_path, name)
