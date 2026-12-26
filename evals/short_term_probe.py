"""Compare PostgreSQL-only and Redis-assisted timeline replay with offline models."""

import argparse
import asyncio
import json
import os
from contextlib import closing, contextmanager
from math import ceil
from statistics import mean, median
from time import perf_counter
from uuid import uuid4

from cryptography.fernet import Fernet

from assistant.agent.graph import Assistant
from assistant.conversations import short_term
from assistant.conversations.timeline import Timeline
from assistant.database.engine import database_url, pooled_connections
from assistant.database.redis import redis_client
from assistant.memory.facts import Memory
from evals.dao import seed_transcript, transcript_reads
from evals.timeline_probe import FixedEmbedding, FixedReply, temporary_profile

DAY = "2026-12-20"


@contextmanager
def measure(rows, cache=None):
    hits, misses = (cache.hits, cache.misses) if cache else (0, 0)
    with transcript_reads() as stats:
        start = perf_counter()
        yield
        stats["ms"] = (perf_counter() - start) * 1000
    if cache:
        stats.update(hits=cache.hits - hits, misses=cache.misses - misses)
    rows.append(stats)


def report(groups):
    result = {}
    for label, rows in groups.items():
        times = sorted(r["ms"] for r in rows)
        result[label] = {
            "p50_ms": median(times),
            "p95_ms": times[ceil(len(times) * 0.95) - 1],
            **{f"mean_{k}": mean(r[k] for r in rows) for k in rows[0] if k != "ms"},
        }
    return result


async def replay(client, cipher, count, samples):
    rows = {"postgres": [], "cold": [], "hot": []}
    with temporary_profile() as root:
        seed_transcript(root, count, DAY)
        cache = short_term.ShortTerm(client, cipher, root, "main", "test-instance")
        with closing(Timeline(root)) as plain, closing(Timeline(root, short_term=cache)) as cached:
            try:
                expected = await plain.restore_async("核对清单", DAY)
                if len(plain.window) != 30:
                    raise AssertionError("预期 30 组有效消息")
                for i in range(samples):
                    await cache.purge()
                    order = ("postgres", "cold", "hot") if i % 2 else ("cold", "hot", "postgres")
                    for label in order:
                        timeline = plain if label == "postgres" else cached
                        with measure(rows[label], None if timeline is plain else cache):
                            state = await timeline.restore_async("核对清单", DAY)
                        if state != expected or timeline.window != plain.window:
                            raise AssertionError(f"{label} 恢复结果不同")
                        if label != "postgres" and cache.failed:
                            raise AssertionError(f"{label} 缓存故障")
                    hot = rows["hot"][-1]
                    if hot["hits"] + hot["misses"] != 30 or rows["cold"][-1]["misses"] != 30:
                        raise AssertionError("未覆盖预期的 30 个消息组")
                    if not rows["postgres"][-1]["pg_body_bytes"]:
                        raise AssertionError("未测得 PostgreSQL 正文")
            finally:
                await cache.purge()
    return report(rows)


async def chat(client, cipher, samples):
    rows = {"postgres": [], "redis": []}
    with temporary_profile() as left, temporary_profile() as right:
        cache = short_term.ShortTerm(client, cipher, right, "main", "test-instance")
        with (
            closing(Timeline(left)) as plain,
            closing(Timeline(right, short_term=cache)) as cached,
            closing(Memory(left, FixedEmbedding())) as a,
            closing(Memory(right, FixedEmbedding())) as b,
        ):
            apps = {
                "postgres": Assistant(FixedReply(), a, {}, None, timeline=plain),
                "redis": Assistant(FixedReply(), b, {}, None, timeline=cached),
            }
            try:
                for i in range(samples + 2):
                    source = uuid4().hex
                    text = f"第{i}轮，请核对我的待办事项。"
                    outputs = []
                    for label in apps if i % 2 else reversed(apps):
                        app = apps[label]
                        with measure(
                            rows[label] if i >= 2 else [], cache if label == "redis" else None
                        ):
                            answer = await app.turn(text, "web:main", DAY, source=source)
                        outputs.append((answer, [m.model_dump(exclude={"id"}) for m in app.prompt]))
                        if label == "redis" and cache.failed:
                            raise AssertionError(f"第{i}轮缓存故障，不能计为热缓存对照")
                    if outputs[0] != outputs[1]:
                        raise AssertionError(f"第{i}轮模型输入或回复不同")
                    if i >= 2 and (not rows["redis"][-1]["hits"] or rows["redis"][-1]["misses"]):
                        raise AssertionError(f"第{i}轮未完整命中活跃窗口")
            finally:
                await cache.purge()
    return report(rows)


async def main(samples):
    os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
    if not (database_url().database or "").endswith("_test") or database_url().query:
        raise ValueError("请设置独立的 *_test PostgreSQL 测试库，地址不含查询参数")
    os.environ["REDIS_URL"] = os.environ["TEST_REDIS_URL"]
    os.environ["REDIS_CACHE_ENCRYPTION_KEY"] = Fernet.generate_key().decode()
    async with pooled_connections(), redis_client() as config:
        if config is None:
            raise ValueError("需要有效的 TEST_REDIS_URL")
        client, cipher = config
        await client.ping()
        restore = {n: await replay(client, cipher, n, samples) for n in (100, 500, 1000)}
        turn = await chat(client, cipher, samples)
        checks = {
            "hot_restore_p50": all(
                r["hot"]["p50_ms"] <= 0.70 * r["postgres"]["p50_ms"] for r in restore.values()
            ),
            "hot_hit_rate": all(
                r["hot"]["mean_hits"] >= 0.90 * (r["hot"]["mean_hits"] + r["hot"]["mean_misses"])
                for r in restore.values()
            ),
            "hot_pg_body_bytes": all(
                r["hot"]["mean_pg_body_bytes"] <= 0.30 * r["postgres"]["mean_pg_body_bytes"]
                for r in restore.values()
            ),
            "turn_p95": turn["redis"]["p95_ms"] <= 1.05 * turn["postgres"]["p95_ms"],
        }
        print(
            json.dumps(
                {
                    "samples": samples,
                    "restore": restore,
                    "turn": turn,
                    "equivalent": True,
                    "performance_checks": checks,
                    "performance_passed": all(checks.values()),
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=5)
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples must be positive")
    asyncio.run(main(args.samples))
