"""Resume a panel from atomic, per-vote receipts. Never rewrite a source run."""

import asyncio
import json
import math
import random
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

import httpx

from assistant import AssistantError
from assistant.models.settings import judge_panel
from evals.judge.calibration import calibration
from evals.judge.client import MAX_ATTEMPTS, RETRYABLE, submit
from evals.judge.records import LOGS, dual_records
from evals.judge.rubric import PANEL, RUBRIC, VERSION, canonical, digest, validate
from evals.manifest import provenance

PRESETS = {"calibration": calibration, "dual-178": dual_records}
CONFIG_ERRORS = {"configuration", "http_401", "http_402", "http_403", "http_404"}


@contextmanager
def batch_lock(folder):
    # A process crash releases SQLite's lock. An overlapping CLI must not bill the batch twice.
    with closing(sqlite3.connect(folder / "runner.sqlite", timeout=0)) as db:
        try:
            db.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError:
            raise AssistantError("该批次正在运行或无法取得独占锁") from None
        yield


def inputs(preset, panel=PANEL):
    items, sources = PRESETS[preset]()
    index = [
        [
            item.source,
            item.case,
            item.mode,
            item.strict,
            item.hard,
            item.cache_key(panel[0]),
            item.gold,
        ]
        for item in items
    ]
    return items, {
        "suite": "judge",
        "preset": preset,
        "sources": sources,
        "log_sha256": LOGS if preset == "dual-178" else {},
        "records": len(items),
        "panel": list(panel),
        "version": VERSION,
        "rubric_sha256": RUBRIC,
        # Preserve the published default panel's original input digest.
        "input_sha256": digest(index if tuple(panel) == PANEL else [panel, index]),
    }


def save(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(canonical(value) + "\n", encoding="utf8")
    tmp.replace(path)


def prepare(metadata, endpoint, root=Path(".local/runs")):
    info = provenance()
    if info["dirty"] and metadata["preset"] == "dual-178":
        raise AssistantError("正式评审应使用已提交的源码")
    frozen = {
        **metadata,
        "service_id": endpoint.identity,
        "dirty": info["dirty"],
        "lock_sha256": info["lock_sha256"],
    }
    folder = root / f"judge-{metadata['preset']}-{digest(frozen)[:20]}"
    path = folder / "manifest.json"
    folder.mkdir(parents=True, exist_ok=True)
    with batch_lock(folder):
        if path.exists():
            old = json.loads(path.read_text(encoding="utf8"))
            if any(old.get(k) != v for k, v in frozen.items()):
                raise AssistantError("已有评审配置不匹配")
        else:
            save(path, {**frozen, "commit": info["commit"]})
    return folder


def reopen(folder):
    meta = json.loads((folder / "manifest.json").read_text(encoding="utf8"))
    if meta.get("preset") not in PRESETS:
        raise AssistantError("不是裁判运行目录")
    items, expected = inputs(meta["preset"], judge_panel(meta["panel"]))
    if (
        any(meta.get(k) != v for k, v in expected.items())
        or type(meta.get("dirty")) is not bool
        or (meta["preset"] == "dual-178" and meta["dirty"])
        or not re.fullmatch("[0-9a-f]{40}", meta["commit"])
        or not re.fullmatch("[0-9a-f]{64}", meta["lock_sha256"])
        or not re.fullmatch("[0-9a-f]{16}", meta["service_id"])
    ):
        raise AssistantError("评审清单与题集、裁判或评分标准不一致")
    return items, meta


def validate_attempt(attempt):
    if not re.fullmatch(
        r"ok|invalid|filtered|network|configuration|bad_request|interrupted|http_[1-5]\d\d",
        attempt["status"],
    ):
        raise ValueError("裁判状态无效")
    for key in ("input", "output", "cached"):
        n = attempt[key]
        if n is not None and (type(n) is not int or n < 0):
            raise ValueError("裁判用量无效")
    if not math.isfinite(attempt["seconds"]) or attempt["seconds"] < 0:
        raise ValueError("裁判耗时无效")
    for key in ("retry_after", "not_before"):
        wait = attempt.get(key, 0)
        if not math.isfinite(wait) or wait < 0:
            raise ValueError("裁判重试间隔无效")


def receipt(folder, item, model):
    key = item.cache_key(model)
    result = {"key": key, "attempts": [], "ballot": None}
    if folder is None or not (folder / f"{key}.json").exists():
        return result
    result = json.loads((folder / f"{key}.json").read_text(encoding="utf8"))
    attempts = result["attempts"]
    if (
        result["key"] != key
        or not 1 <= len(attempts) <= MAX_ATTEMPTS
        or any(a["status"] not in RETRYABLE | CONFIG_ERRORS for a in attempts[:-1])
        or (attempts[-1]["status"] == "ok") != (result["ballot"] is not None)
    ):
        raise AssistantError("裁判缓存与任务不符")
    for a in attempts:
        validate_attempt(a)
    if result["ballot"] is not None:
        validate(result["ballot"], item.applicable)
    return result


async def wait_for_retry(limits, model, earliest):
    # Another worker may extend the model's cooldown while this request is waiting.
    while True:
        until = max(earliest, limits.get(model, 0))
        delay = until - time.time()
        if delay > 0:
            await asyncio.sleep(delay)
        if limits.get(model, 0) <= until:
            return


def apply_cooldown(limits, model, attempt):
    if attempt["status"] == "http_429" or attempt.get("retry_after"):
        limits[model] = max(limits.get(model, 0), attempt.get("not_before", 0))


async def review(http, endpoint, item, model, folder=None, limits=None, blocked=()):
    limits = {} if limits is None else limits
    result = receipt(folder, item, model)
    attempts = result["attempts"]
    before = len(attempts)
    while len(attempts) < MAX_ATTEMPTS:
        if attempts:
            status = attempts[-1]["status"]
            # A fresh invocation can resume after the user fixes the configuration.
            repaired = status in CONFIG_ERRORS and len(attempts) == before
            if status not in RETRYABLE and not repaired:
                break
        await wait_for_retry(limits, model, attempts[-1].get("not_before", 0) if attempts else 0)
        if model in blocked:
            break
        # Reserve the attempt before sending. A killed process cannot know whether the
        # gateway billed the request, so a restart must count this slot as consumed.
        attempts.append(
            {"status": "interrupted", "input": None, "output": None, "cached": None, "seconds": 0}
        )
        if folder is not None:
            save(folder / f"{result['key']}.json", result)
        attempt, ballot = await submit(http, endpoint, model, item)
        if attempt["status"] in RETRYABLE:
            delay = max(
                2 ** (len(attempts) - 1) + random.uniform(0, 0.5), attempt.get("retry_after", 0)
            )
            attempt["not_before"] = time.time() + delay
            apply_cooldown(limits, model, attempt)
        attempts[-1] = attempt
        result["ballot"] = ballot
        if folder is not None:
            save(folder / f"{result['key']}.json", result)
    return result, len(attempts) - before


async def evaluate(endpoint, items, folder, workers):
    limits = {m: asyncio.Semaphore(workers) for m in endpoint.panel}
    cooldowns = {}
    total = len(items) * len(endpoint.panel)
    done = calls = valid = 0
    blocked = set()
    start = time.monotonic()

    async def process(http, model, item):
        nonlocal done, calls, valid
        async with limits[model]:
            if model in blocked:
                return
            result, used = await review(http, endpoint, item, model, folder, cooldowns, blocked)
            status = result["attempts"][-1]["status"] if result["attempts"] else "missing"
            if used and status in CONFIG_ERRORS and model not in blocked:
                blocked.add(model)
                print(f"{model} 配置或权限错误 {status}，停止该模型的后续请求", flush=True)
            done += 1
            calls += used
            valid += int(result["ballot"] is not None)
            if done % 15 == 0 or done == total:
                print(
                    f"{done}/{total}  有效票 {valid}  本次请求 {calls}  "
                    f"耗时 {time.monotonic() - start:.1f} 秒",
                    flush=True,
                )

    with batch_lock(folder):
        for item in items:
            for model in endpoint.panel:
                for attempt in receipt(folder, item, model)["attempts"]:
                    apply_cooldown(cooldowns, model, attempt)
        async with httpx.AsyncClient(timeout=90) as http:
            await asyncio.gather(
                *(process(http, m, item) for item in items for m in endpoint.panel)
            )
    return valid == total
