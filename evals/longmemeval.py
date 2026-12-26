"""Evidence-session retrieval on a frozen subset. Labels are used only to score results."""

import argparse
import asyncio
import hashlib
import json
import random
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import numpy as np

from assistant.models.embeddings import embedding_client
from assistant.retrieval.ranking import SIGNALS, candidates, entities, rank, terms
from evals.manifest import write_manifest

SOURCE = Path(".local/data/longmemeval_s_cleaned.json")
CACHE = SOURCE.with_name("embeddings-v1")
SHA256 = "d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442"
TYPES = ("single-session-preference", "multi-session", "temporal-reasoning", "knowledge-update")
SEED = 20261219


def select(data, n):
    rng = random.Random(SEED)
    sample = []
    for i, kind in enumerate(TYPES):
        pool = sorted(
            (
                c
                for c in data
                if c["question_type"] == kind
                and not c["question_id"].endswith("_abs")
                and c["answer_session_ids"]
            ),
            key=lambda c: c["question_id"],
        )
        sample.extend(rng.sample(pool, n // 4 + int(i < n % 4)))
    return sample


def chunks(case):
    result = []
    for session_id, turns in zip(
        case["haystack_session_ids"], case["haystack_sessions"], strict=True
    ):
        text = "\n".join(f"{t['role']}: {t['content']}" for t in turns)
        for start in range(0, len(text), 2200):
            result.append((session_id, text[start : start + 2400]))
    return result


def lookup(cache, space, texts):
    keys = [hashlib.sha256((space + "\n" + s).encode()).digest() for s in texts]
    folder = cache / hashlib.sha256(space.encode()).hexdigest()
    width = folder / "dimension"
    size = int(width.read_text()) if width.exists() else None
    rows = {}
    missing = dict(zip(keys, texts, strict=True))
    for key in list(missing):
        path = folder / (key.hex() + ".npy")
        if path.exists():
            rows[key] = np.load(path, allow_pickle=False)
            del missing[key]
    legacy = cache.with_name("embeddings.sqlite")
    if legacy.is_file() and (missing or not size):
        from migrations.embedding_cache import read_cache

        old_size, old_rows = read_cache(legacy, space, list(missing))
        if old_size and size and old_size != size:
            raise ValueError("嵌入缓存维度不一致")
        size = size or old_size
        rows.update(old_rows)
        for key in old_rows:
            del missing[key]
    if any(
        v.shape != (size,) or v.dtype != np.float32 or not np.isfinite(v).all()
        for v in rows.values()
    ):
        raise ValueError("嵌入缓存维度不一致或数据无效")
    return keys, size, rows, missing


async def cached_vectors(client, cache, texts):
    space = client.identity
    keys, size, rows, missing = lookup(cache, space, texts)
    folder = cache / hashlib.sha256(space.encode()).hexdigest()
    unique = list(missing)
    for start in range(0, len(unique), 8):
        batch = unique[start : start + 8]
        vectors = await client.embed([missing[k] for k in batch])
        size = size or vectors.shape[1]
        if vectors.shape[1] != size:
            raise ValueError("新向量与嵌入缓存维度不一致")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "dimension").write_text(str(size))
        for key, vec in zip(batch, vectors, strict=True):
            np.save(folder / (key.hex() + ".npy"), vec, allow_pickle=False)
            rows[key] = vec
    return np.stack([rows[k] for k in keys])


def best_chunks(source, scores):
    """Retain the first chunk per session in each independent scoring order."""
    rankings = {}
    for mode in SIGNALS:
        sessions = {}
        for score in rank(scores, mode):
            sessions.setdefault(source[score.row_id], score)
        rankings[mode] = sessions
    return rankings


def rank_sessions(question, source, texts, vectors):
    ids = list(range(len(texts)))
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE VIRTUAL TABLE lexical USING fts5(tokens)")
        db.executemany(
            "INSERT INTO lexical(rowid,tokens) VALUES(?,?)",
            ((i, terms(t)) for i, t in enumerate(texts)),
        )
        scores = candidates(
            db,
            question,
            vectors[0],
            ids,
            vectors[1:],
            {i: entities(t) for i, t in enumerate(texts)},
        )
    return best_chunks(source, scores)


async def retrieve(client, cache, case):
    source, texts = zip(*chunks(case), strict=True)
    vectors = await cached_vectors(client, cache, [case["question"], *texts])
    rankings = rank_sessions(case["question"], source, texts, vectors)
    return {mode: list(sessions)[:5] for mode, sessions in rankings.items()}


def load_sample(n):
    with SOURCE.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != SHA256:
            raise ValueError("公开数据文件摘要不匹配")
    return select(json.loads(SOURCE.read_text(encoding="utf-8")), n)


async def measure(client, cache, case, out):
    first = len(client.calls)
    start = time.perf_counter()
    try:
        predicted = await retrieve(client, cache, case)
    except Exception as error:
        # Earlier batches may already be cached and won't be billed again on retry.
        failure = {
            "id": case["question_id"],
            "seconds": round(time.perf_counter() - start, 3),
            "embeddings": client.calls[first:],
            "error": type(error).__name__,
        }
        (out / "failure.json").write_text(json.dumps(failure, indent=2), encoding="utf8")
        raise
    expected = set(case["answer_session_ids"])
    return {
        "id": case["question_id"],
        "kind": case["question_type"],
        "expected": sorted(expected),
        "retrieved": predicted,
        "hits": {m: len(expected.intersection(v)) for m, v in predicted.items()},
        "total": len(expected),
        "seconds": round(time.perf_counter() - start, 3),
        "embeddings": client.calls[first:],
    }


async def main(n):
    if n < 1:
        raise ValueError("公开题样本量必须大于 0")
    sample = load_sample(n)
    out = Path(".local/runs") / f"public-{time.time_ns()}"
    out.mkdir(parents=True)
    async with embedding_client() as client:
        info = {
            "source": SOURCE.name,
            "sha256": SHA256,
            "seed": SEED,
            "model": client.model,
            "embedding_id": client.identity,
            "ids": [c["question_id"] for c in sample],
        }
        write_manifest(out, info)
        records = []
        print(out, flush=True)
        with (
            (out / "runs.jsonl").open("w", encoding="utf-8") as f,
        ):
            cache = CACHE
            for case in sample:
                record = await measure(client, cache, case, out)
                records.append(record)
                print(json.dumps(record), file=f, flush=True)
                print(len(records), record["kind"], record["hits"], record["total"], flush=True)
    report = {m: sum(r["hits"][m] / r["total"] for r in records) / len(records) for m in SIGNALS}
    (out / "summary.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample-size", type=int, default=20)
    asyncio.run(main(parser.parse_args().sample_size))
