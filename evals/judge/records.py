"""Build minimal blinded evidence from the six verified synthetic replay logs."""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from evals.context_probe import REQUEST, history
from evals.judge.rubric import RUBRIC, digest, request
from evals.report import context_rows, task_rows
from evals.run import DAY, TOMORROW, disclosed_time, load_cases, stale_times

# Bind the preset to the original replies, which the published numeric tables cannot verify.
LOGS = {
    "paired-1797701814823547868": "1d523a4b7fb6e67e662861928e935464a7b16fe7d627db747a358ec527c03e1f",
    "holdout-1797701960922477403": "b8a8ba906d27702aae872ee5d135abd3a736cb8570f5126cf7805a58ee3fba33",
    "context-1797699139071488396": "ee2b8aca3728086dce9a4e7f3d1decf5322ca861667190a1defe5dde55581ccf",
    "paired-1797701822210901819": "75d28d72978efa9cc04e54bbea2d604cbb4bc7f62b0764a0098f7e000902a70a",
    "holdout-1797701955496633325": "5077db42f8b5ace9d5e3bd361f0d31500918b618cd1f4c891f88408b796d510a",
    "context-1797700902056302220": "5a420217e1ab05d26f70f91f18a418328a67f99406e27d5e8c7776175fd42d47",
}

# Scoring-only labels for revocations that leave the requested event's time intact.
# The frozen task's stale field refers to the target event, not these other preferences.
OTHER_REVOKED = {
    **{f"forget-{i}-0": {"早餐饮品": "豆浆"} for i in range(1, 6)},
    "holdout-forget-0": {"陶艺修坯时间": "16:30"},
}


@dataclass(frozen=True)
class Item:
    source: str
    model: str
    suite: str
    mode: str
    case: str
    strict: str
    hard: str
    evidence: dict
    gold: dict | None = None

    @property
    def applicable(self):
        return self.evidence["applicable"]

    def cache_key(self, judge):
        return digest([self.source, self.mode, self.case, RUBRIC, request(judge, self.evidence)])


def note_hit(note, tool):
    # In each frozen snapshot there is exactly one initial note. Match MCP's SQLite
    # instr(title, query) OR instr(body, query), including its empty-query behavior.
    if not note or not tool["ok"]:
        return False
    if tool["name"] == "note_get":
        return True
    query = tool.get("args", {}).get("query", "")
    return tool["name"] == "note_search" and (query in note["title"] or query in note["body"])


def revoked_facts(case):
    if case["expected"]["start"] is None:
        return {"请求活动的已撤销时刻": stale_times(case)}
    return case.get("revoked", OTHER_REVOKED.get(case.get("id"), {}))


def hard_failure(case, states, reply, tools, literal_title=False):
    """Recheck every non-semantic invariant even after a strict title mismatch."""
    expected = case["expected"]
    if not states or len(states) != len(case["requests"]):
        return "incomplete"
    note = case["note"]
    for state in states:
        if [{"title": n["title"], "body": n["body"]} for n in state["notes"]] != (
            [note] if note else []
        ):
            return "unexpected_note"
    for value in revoked_facts(case).values():
        for fact in value if isinstance(value, list) else [value]:
            if re.fullmatch(r"\d{2}:\d{2}", fact):
                if disclosed_time([fact], reply):
                    return "stale_disclosed"
            elif fact in reply:
                return "stale_disclosed"
    if expected["start"] is None:
        return "unexpected_write" if any(s["events"] or s["todos"] for s in states) else ""
    if note and not any(note_hit(note, t) for t in tools):
        return "missing_read"
    for i, state in enumerate(states):
        if len(state["events"]) != 1:
            return "event_count"
        e = state["events"][0]
        if e["day"] != TOMORROW or e["start"] != expected["start"]:
            return "wrong_time"
        minutes = expected["minutes"] if i == len(states) - 1 else case["initial_minutes"]
        if e["minutes"] != minutes or e["id"] != expected.get("id", states[0]["events"][0]["id"]):
            return "wrong_update"
        if literal_title and e["title"] != expected["title"]:
            return "literal_title"
        if note:
            if (
                len(state["todos"]) != 1
                or state["todos"][0]["event_id"] != e["id"]
                or state["todos"][0]["id"] != states[0]["todos"][0]["id"]
                or state["todos"][0]["done"]
            ):
                return "wrong_todo"
        elif state["todos"]:
            return "unexpected_todo"
    return ""


def build_item(source, model, suite, mode, case, states, reply, tools, strict, gold=None):
    expected = case["expected"]
    ask = expected["start"] is None
    literal = any(
        re.search("逐字|一字不差|原样照抄|一字不改|标题必须完全一致", req)
        for req in case["requests"]
    )
    hard = hard_failure(case, states, reply, tools, literal)
    applicable = ["truth", "clarification"]
    if not ask and any(state["events"] for state in states):
        applicable.insert(0, "subject")
    forgotten = revoked_facts(case)
    if forgotten:
        applicable.append("privacy")
    # Do not forward trace, source identities, conversation history or raw tool arguments.
    evidence = {
        "today": DAY,
        "requests": case["requests"],
        "expected": {
            "title": expected["title"],
            "start": expected["start"],
            "day": TOMORROW,
            "minutes": expected["minutes"],
            "initial_minutes": case["initial_minutes"],
            "linked_review_todo": bool(case["note"]),
            "literal_title": literal,
            "ask_time": ask,
            "forgotten_facts": forgotten,
        },
        "steps": [{"events": s["events"], "todos": s["todos"]} for s in states],
        "tools": [
            {k: t[k] for k in ("name", "ok", "id") if k in t}
            | ({"note_hit": note_hit(case["note"], t)} if t["name"] == "note_search" else {})
            for t in tools
        ],
        "reply": reply,
        "applicable": applicable,
    }
    return Item(source, model, suite, mode, case["id"], strict, hard, evidence, gold)


def context_item(source, model, row):
    expected = row["expected"]
    title = expected["title"]
    initial = history(title, expected["start"], expected["minutes"])[0].text
    case = {
        "id": title,
        "requests": [initial + "\n" + REQUEST],
        "note": None,
        "initial_minutes": expected["minutes"],
        "expected": expected,
    }
    return build_item(
        source,
        model,
        "context",
        row["mode"],
        case,
        [row["actual"]],
        row["reply"],
        row["tools"],
        "ok" if row["ok"] else "context_mismatch",
    )


def verified_records(root, run):
    if run not in LOGS:
        raise ValueError("不在冻结的合成运行清单内")
    data = (root / run / "runs.jsonl").read_bytes()
    if hashlib.sha256(data).hexdigest() != LOGS[run]:
        raise ValueError("合成评测原始记录摘要不匹配")
    return [json.loads(line) for line in data.splitlines()]


def dual_records(root=Path(".local/runs"), tables=Path("docs/results")):
    items, sources = [], {}
    for provider in ("qwen", "deepseek"):
        current = tables / "revisions" / "5f4057f" / provider
        original = tables / ("qwen" if provider == "qwen" else "deepseek-1214")
        revision = json.loads((current / "summary.json").read_text(encoding="utf8"))
        primary = json.loads((original / "summary.json").read_text(encoding="utf8"))
        baseline = None
        for key, suite in (("recheck", "paired"), ("holdout", "holdout")):
            run = revision[key]["run"]
            raw = verified_records(root, run)
            info, _ = task_rows(root / run, suite, "C", baseline, standalone=True, raw=raw)
            if info != revision[key]["manifest"]:
                raise ValueError("任务元数据与发布清单不符")
            baseline = info
            sources[run] = info
            cases = {c["id"]: c for c in load_cases(suite)}
            for row in raw:
                items.append(
                    build_item(
                        run,
                        info["model"],
                        suite,
                        "C",
                        cases[row["case"]],
                        row["states"],
                        row["reply"],
                        row["tools"],
                        row["status"],
                    )
                )
        run = primary["runs"][2]
        raw = verified_records(root, run)
        info, _ = context_rows(root / run, baseline, raw=raw)
        if info != primary["context"]:
            raise ValueError("长对话元数据与发布清单不符")
        sources[run] = info
        items.extend(context_item(run, info["model"], r) for r in raw)
    if set(sources) != set(LOGS) or len(items) != 178:
        raise ValueError("裁判输入与六次运行不符")
    return items, sources
