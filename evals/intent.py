"""Paired, single-label intent evaluation. Only the bundled synthetic cases are sent."""

import argparse
import hashlib
import json
import math
import os
import random
import statistics
import time
from collections import Counter
from pathlib import Path

import httpx

from evals.manifest import provenance

CASES = Path(__file__).with_name("cases") / "intent.jsonl"
PRICES = {"tongyi-intent-detect-v3": (0.4, 1), "qwen3.7-flash": (0.2, 0.8)}
PROMPT = """You are Qwen, created by Alibaba Cloud. You are a helpful assistant.
You should choose one tag from the tag list:
{"A":"闲聊、知识问答、咨询或寻求新建议，不要求实际操作业务记录","B":"要求查询日程、待办、笔记等原始记录，或实际新增、修改、完成、记住、遗忘。混合请求含实际操作时选此项","C":"追问助手上一条建议或判断的原因、依据、来源，不要求实际操作"}
Just reply with the chosen tag."""
LABELS = ("A", "B", "C")


def cases():
    return [json.loads(line) for line in CASES.read_text(encoding="utf-8").splitlines()]


def classify(client, model, case):
    messages = [{"role": "system", "content": PROMPT}]
    if case["prior"]:
        messages.extend(
            [
                {"role": "user", "content": "你有什么建议？"},
                {"role": "assistant", "content": case["prior"]},
            ]
        )
    messages.append({"role": "user", "content": case["query"]})
    payload = {"model": model, "messages": messages, "temperature": 0, "max_tokens": 8}
    if model == "qwen3.7-flash":
        payload["enable_thinking"] = False
    start = time.perf_counter()
    response = client.post("chat/completions", json=payload)
    elapsed = time.perf_counter() - start
    if not response.is_success:
        raise RuntimeError(f"{model} / {case['id']} HTTP {response.status_code}")
    data = response.json()
    label = data["choices"][0]["message"]["content"].strip()
    usage = data["usage"]
    return {
        "id": case["id"],
        "model": model,
        "prediction": label if label in LABELS else "invalid",
        "ms": round(elapsed * 1000, 3),
        "input": usage["prompt_tokens"],
        "output": usage["completion_tokens"],
    }


def summarize(rows):
    expected = {c["id"]: c["expected"] for c in cases()}
    if Counter((r["model"], r["id"]) for r in rows) != Counter(
        (m, i) for m in PRICES for i in expected
    ):
        raise ValueError("两模型必须各有每题唯一的回执")
    results = {}
    for model, (price_in, price_out) in PRICES.items():
        part = [r for r in rows if r["model"] == model]
        times = sorted(r["ms"] for r in part)
        matrix = {label: Counter() for label in LABELS}
        errors = []
        by_group = {}
        binary = 0
        for r in part:
            key = r["id"]
            gold, pred = expected[key], r["prediction"]
            matrix[gold][pred] += 1
            binary += pred in LABELS and (gold == "B") == (pred == "B")
            group = by_group.setdefault(key.split("-")[0], {"correct": 0, "total": 0})
            group["total"] += 1
            group["correct"] += gold == pred
            if gold != pred:
                errors.append(key)
        tokens_in = sum(r["input"] for r in part)
        tokens_out = sum(r["output"] for r in part)
        results[model] = {
            "total": len(part),
            "correct": len(part) - len(errors),
            "binary_correct": binary,
            "by_group": by_group,
            "matrix": matrix,
            "errors": errors,
            "mean_ms": round(statistics.mean(times), 3),
            "p50_ms": round(statistics.median(times), 3),
            "p95_ms": times[math.ceil(len(times) * 0.95) - 1],
            "max_ms": times[-1],
            "input": tokens_in,
            "output": tokens_out,
            "list_price_cny": round((price_in * tokens_in + price_out * tokens_out) / 1_000_000, 8),
        }
    return results


def recheck(path):
    report = json.loads(path.read_text(encoding="utf-8"))
    if (
        report["cases_sha256"]
        != hashlib.sha256(CASES.read_text(encoding="utf-8").encode()).hexdigest()
    ):
        raise ValueError("题集与运行时的摘要不一致，不能复算")
    return summarize(report["rows"])


def run():
    models = [os.environ["INTENT_MODEL_A"], os.environ["INTENT_MODEL_B"]]
    if set(models) != set(PRICES):
        raise ValueError("模型与本轮固定计价不符")
    base = httpx.URL(os.environ["DASHSCOPE_BASE_URL"])
    if base.scheme != "https" or not base.host or base.userinfo or base.query or base.fragment:
        raise ValueError("请提供不含凭据的 HTTPS 接口地址")
    batch = cases()
    random.Random(20261220).shuffle(batch)
    folder = Path(".local/runs") / f"intent-{time.time_ns()}"
    folder.mkdir(parents=True)
    print(folder, flush=True)
    report = {"provenance": provenance(), "warmup": [], "rows": []}
    for name, path in (("cases", CASES), ("runner", Path(__file__))):
        report[name + "_sha256"] = hashlib.sha256(
            path.read_text(encoding="utf-8").encode()
        ).hexdigest()
    with (
        httpx.Client(
            base_url=base,
            headers={"Authorization": "Bearer " + os.environ["DASHSCOPE_API_KEY"]},
            trust_env=False,
            timeout=30,
        ) as client,
        (folder / "receipts.jsonl").open("x", encoding="utf-8") as out,
    ):
        for model in models:
            row = classify(
                client,
                model,
                {"id": "warmup", "prior": "可以先整理书桌。", "query": "怎样保持书房整洁？"},
            )
            report["warmup"].append(row)
            print(row, flush=True)
        for index, case in enumerate(batch):
            for model in models if index % 2 == 0 else models[::-1]:
                row = classify(client, model, case)
                report["rows"].append(row)
                print(json.dumps(row), file=out, flush=True)
            if (index + 1) % 10 == 0:
                print(index + 1, flush=True)
    report["summary"] = summarize(report["rows"])
    (folder / "results.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report["summary"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--recheck", type=Path)
    args = parser.parse_args()
    result = run() if args.live else recheck(args.recheck)
    print(json.dumps(result, indent=2))
