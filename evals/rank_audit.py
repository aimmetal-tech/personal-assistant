"""Reproduce public rankings from a read-only local cache without contacting a model."""

import sqlite3
from contextlib import closing

import numpy as np

from evals.longmemeval import CACHE, chunks, load_sample, lookup, rank_sessions


def explain(record, rankings):
    predicted = {mode: list(sessions)[:5] for mode, sessions in rankings.items()}
    if predicted != record["retrieved"]:
        raise ValueError(f"离线前五个会话与原始记录不符 {record['id']}")
    positions = {
        mode: {sid: i for i, sid in enumerate(sessions, 1)} for mode, sessions in rankings.items()
    }
    # A session's vector rank is its anonymous key within this question. Its best
    # chunk can differ between modes, so report each winner's own score components.
    rows = []
    for sid, vector in rankings["vector"].items():
        ranks = {mode: pos[sid] for mode, pos in positions.items()}
        if min(ranks.values()) > 5:
            continue
        bm25 = rankings["bm25"][sid]
        hybrid = rankings["hybrid"][sid]
        rows.append(
            {
                "id": record["id"],
                "evidence": sid in record["expected"],
                **{f"{m}_rank": i for m, i in ranks.items()},
                "vector_semantic": round(vector.semantic, 8),
                "bm25_semantic": round(bm25.semantic, 8),
                "bm25_keyword": round(bm25.keyword, 8),
                "hybrid_semantic": round(hybrid.semantic, 8),
                "hybrid_keyword": round(hybrid.keyword, 8),
                "hybrid_entity": round(hybrid.entity, 8),
            }
        )
    return rows


def audit(info, raw):
    space = info.get("embedding_id", info["model"])
    rows = []
    if not CACHE.is_file():
        raise ValueError("离线复核需要原运行的嵌入缓存")
    with closing(sqlite3.connect(CACHE.resolve().as_uri() + "?mode=ro", uri=True)) as cache:
        for case, record in zip(load_sample(20), raw, strict=True):
            if case["question_id"] != record["id"]:
                raise ValueError("缓存复核的公开题 ID 不符")
            source, texts = zip(*chunks(case), strict=True)
            query = case["question"]
            keys, _, vectors, missing = lookup(cache, space, [query, *texts])
            if missing:
                raise ValueError(f"离线复核缺少嵌入向量 {record['id']}")
            matrix = np.stack([vectors[k] for k in keys])
            rankings = rank_sessions(query, source, texts, matrix)
            rows.extend(explain(record, rankings))
    return rows
