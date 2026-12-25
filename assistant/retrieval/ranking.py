"""Unified hybrid retrieval kernel (FTS5 BM25 + sqlite-vec/NumPy + RRF + optional Reranker).

Preserves legacy terms/entities/Score/eligible/rank/candidates exports for frozen audit replay.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from assistant.inspection import traces as inspector
from assistant.retrieval.lexical import fts_match

SIGNALS = ("vector", "bm25", "hybrid")


# ---------------------------------------------------------------------------
# Legacy retrieval exports (preserved unchanged for frozen eval/audit replay)
# ---------------------------------------------------------------------------


def terms(text: str) -> str:
    tokens = []
    for word in re.findall(r"[一-鿿]+|[a-z0-9]+", text.lower()):
        if word[0] >= "一" and len(word) > 1:
            tokens.extend(word[i : i + 2] for i in range(len(word) - 1))
        else:
            tokens.append(word)
    return " ".join(tokens)


def entities(text: str) -> set[str]:
    matches = re.findall(r"[「《“](.{1,60}?)[」》”]|(\b[A-Z][A-Za-z0-9_-]{2,}\b)", text)
    return {(a or b).lower() for a, b in matches}


@dataclass(frozen=True)
class Score:
    row_id: int
    semantic: float
    keyword: float
    entity: float


def eligible(score: Score, model: str) -> bool:
    """Gate personalization only. Keep the full candidate pool for evaluation."""
    if score.semantic >= 0.50:
        return True
    # On this model, even exact activity matches can sit below the Ollama cutoff.
    return (
        model == "qwen3.7-text-embedding-flash"
        and score.semantic >= 0.45
        and score.keyword == 1.0
        and score.entity == 1.0
    )


def rank(scores: list[Score], mode: str = "hybrid") -> list[Score]:
    use_keywords = mode != "vector" and any(s.keyword for s in scores)
    use_entities = mode == "hybrid" and any(s.entity for s in scores)

    def score(s):
        return (s.semantic + use_keywords * s.keyword + 0.5 * use_entities * s.entity) / (
            1 + use_keywords + 0.5 * use_entities
        )

    return sorted(scores, key=score, reverse=True)


def candidates(
    db: sqlite3.Connection,
    query: str,
    vector: np.ndarray,
    ids: Sequence[int],
    embeddings: np.ndarray,
    labels: dict[int, set[str]],
    limit=60,
) -> list[Score]:
    if not ids:
        return []
    similarities = embeddings @ vector
    indices = np.argsort(-similarities, kind="stable")[:limit]
    words = list(dict.fromkeys(terms(query).split()))[:100]
    lexical = {}
    if words:
        match = " OR ".join(f'"{word}"' for word in words)
        lexical = {
            i: -v
            for i, v in db.execute(
                "SELECT rowid,bm25(lexical) FROM lexical WHERE lexical MATCH ?", (match,)
            )
        }
    peak = max((lexical.get(ids[i], 0) for i in indices), default=0)
    text = query.lower()
    matched = {tag for i in indices for tag in labels[ids[i]] if tag and tag in text}
    return [
        Score(
            ids[i],
            max(0.0, float(similarities[i])),
            lexical.get(ids[i], 0) / peak if peak else 0.0,
            len(labels[ids[i]] & matched) / len(matched) if matched else 0.0,
        )
        for i in indices
    ]


# ---------------------------------------------------------------------------
# Unified Hybrid Retrieval Kernel (sqlite-vec + NumPy fallback + FTS5 + RRF)
# ---------------------------------------------------------------------------

_SAFE_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _check_ident(name: str) -> str:
    if not _SAFE_IDENT.fullmatch(name):
        raise ValueError(f"invalid SQL identifier: {name!r}")
    return name


def load_vec(db: sqlite3.Connection, *, force_fail: bool = False) -> bool:
    """Attempt to load sqlite-vec into db. Returns False cleanly when unavailable."""
    if force_fail:
        return False
    try:
        import sqlite_vec

        db.enable_load_extension(True)
        try:
            sqlite_vec.load(db)
        finally:
            db.enable_load_extension(False)
        return True
    except (ImportError, sqlite3.Error, OSError, AttributeError):
        return False


def vec_pack(vector: np.ndarray) -> bytes:
    arr = np.asarray(vector, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(arr))
    if norm > 0 and np.isfinite(norm):
        arr = arr / np.float32(norm)
    return arr.astype(np.float32, copy=False).tobytes()


def vec_unpack(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype=np.float32)


def ensure_vec_table(
    db: sqlite3.Connection, table: str, dim: int, *, force_fail: bool = False
) -> bool:
    """Create or align a vec0 virtual table for the given dimension. Returns True if ready."""
    _check_ident(table)
    if dim <= 0 or not load_vec(db, force_fail=force_fail):
        return False
    row = db.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    expected = f"float[{int(dim)}]"
    if row is not None and expected not in (row[0] or ""):
        db.execute(f"DROP TABLE IF EXISTS {table}")
        row = None
    if row is None:
        db.execute(
            f"CREATE VIRTUAL TABLE {table} USING vec0(embedding float[{int(dim)}] distance_metric=cosine)"
        )
    return True


def _table_exists(db: sqlite3.Connection, table: str) -> bool:
    return (
        db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        is not None
    )


def vec_search(
    db: sqlite3.Connection,
    *,
    query_vector: np.ndarray,
    eligible_ids: Sequence[int] | set[int],
    table: str | None = None,
    vectors_fallback: Mapping[int, np.ndarray] | None = None,
    limit: int = 50,
    force_numpy: bool = False,
) -> tuple[list[tuple[int, float]], str | None]:
    """Pre-filtered Top-K cosine vector search using sqlite-vec when available, else NumPy."""
    if not eligible_ids or limit <= 0:
        return [], None
    q = np.asarray(query_vector, dtype=np.float32).reshape(-1)
    q_norm = float(np.linalg.norm(q))
    if q_norm == 0 or not np.isfinite(q_norm):
        return [], "invalid_query_vector"
    q = q / np.float32(q_norm)
    allowed = list(dict.fromkeys(int(i) for i in eligible_ids))
    allowed_set = set(allowed)
    k = min(limit, len(allowed))

    degraded: str | None = None
    if table and not force_numpy:
        _check_ident(table)
        if load_vec(db) and _table_exists(db, table):
            try:
                q_blob = q.tobytes()
                if len(allowed) <= 500:
                    placeholders = ",".join("?" for _ in allowed)
                    rows = db.execute(
                        f"SELECT rowid, distance FROM {table} "
                        f"WHERE embedding MATCH ? AND k = ? AND rowid IN ({placeholders})",
                        (q_blob, k, *allowed),
                    ).fetchall()
                else:
                    rows = db.execute(
                        f"SELECT rowid, distance FROM {table} "
                        f"WHERE embedding MATCH ? AND k = ? "
                        f"AND rowid IN (SELECT value FROM json_each(?))",
                        (q_blob, k, json.dumps(allowed)),
                    ).fetchall()
                hits = [
                    (int(rid), max(0.0, min(1.0, 1.0 - float(dist))))
                    for rid, dist in rows
                    if int(rid) in allowed_set
                ]
                hits.sort(key=lambda pair: (-pair[1], pair[0]))
                if len(hits) == k or vectors_fallback is None:
                    return hits[:k], None
                degraded = "vec_numpy_fallback"
            except sqlite3.Error:
                degraded = "vec_numpy_fallback"
        elif _table_exists(db, table):
            degraded = "vec_numpy_fallback"

    if not vectors_fallback:
        return [], degraded
    valid_ids: list[int] = []
    rows_vec: list[np.ndarray] = []
    for rid in allowed:
        v = vectors_fallback.get(rid)
        if v is not None and v.size == q.size and np.isfinite(v).all():
            valid_ids.append(rid)
            rows_vec.append(v)
    if not valid_ids:
        return [], degraded
    matrix = np.stack(rows_vec).astype(np.float32, copy=False)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    safe = norms[:, 0] > 0
    if not safe.all():
        valid_ids = [rid for rid, ok in zip(valid_ids, safe, strict=True) if ok]
        matrix = matrix[safe]
        norms = norms[safe]
    if not valid_ids:
        return [], degraded
    matrix = matrix / norms
    sims = matrix @ q
    order = np.argsort(-sims, kind="stable")[:k]
    hits = [(valid_ids[int(idx)], max(0.0, float(sims[int(idx)]))) for idx in order]
    return hits, degraded


def bm25_search(
    db: sqlite3.Connection,
    *,
    fts_table: str,
    query: str,
    eligible_ids: Sequence[int] | set[int] | None = None,
    limit: int = 50,
    lexicon: Iterable[str] | None = None,
    weights: Sequence[float] | None = None,
) -> list[tuple[int, float]]:
    """Pre-filtered FTS5 BM25 search with safe MATCH generation and optional BM25F weights."""
    _check_ident(fts_table)
    if limit <= 0 or not _table_exists(db, fts_table):
        return []
    match = fts_match(query, lexicon=lexicon)
    if not match:
        return []
    bm25_expr = (
        f"bm25({fts_table}, {', '.join(str(float(w)) for w in weights)})"
        if weights
        else f"bm25({fts_table})"
    )
    if eligible_ids is not None:
        allowed = list(dict.fromkeys(int(i) for i in eligible_ids))
        if not allowed:
            return []
        if len(allowed) <= 500:
            placeholders = ",".join("?" for _ in allowed)
            sql = (
                f"SELECT rowid, {bm25_expr} AS score FROM {fts_table} "
                f"WHERE {fts_table} MATCH ? AND rowid IN ({placeholders}) "
                f"ORDER BY score ASC, rowid ASC LIMIT ?"
            )
            rows = db.execute(sql, (match, *allowed, limit)).fetchall()
        else:
            sql = (
                f"SELECT rowid, {bm25_expr} AS score FROM {fts_table} "
                f"WHERE {fts_table} MATCH ? AND rowid IN (SELECT value FROM json_each(?)) "
                f"ORDER BY score ASC, rowid ASC LIMIT ?"
            )
            rows = db.execute(sql, (match, json.dumps(allowed), limit)).fetchall()
    else:
        sql = (
            f"SELECT rowid, {bm25_expr} AS score FROM {fts_table} "
            f"WHERE {fts_table} MATCH ? ORDER BY score ASC, rowid ASC LIMIT ?"
        )
        rows = db.execute(sql, (match, limit)).fetchall()
    # SQLite bm25() returns negative scores where more negative = better match.
    return [(int(rid), max(0.0, -float(score))) for rid, score in rows]


@dataclass
class HybridCandidate:
    item_id: Any
    rrf_score: float
    bm25_rank: int | None = None
    vector_rank: int | None = None
    bm25_score: float = 0.0
    vector_score: float = 0.0
    rerank_score: float | None = None
    exact_match: bool = False
    exact_reserved: bool = False


@dataclass
class HybridResult:
    selected: list[HybridCandidate]
    fused: list[HybridCandidate]
    mode: str  # "enhanced" | "standard" | "lexical_fallback"
    degraded: str | None = None

    def trace(self, lane: str) -> dict:
        selected_ids = {c.item_id for c in self.selected}
        return {
            "stage": "retrieval",
            "lane": lane,
            "mode": self.mode,
            "degraded": self.degraded,
            "fused_count": len(self.fused),
            "selected_count": len(self.selected),
            "candidates": [
                {
                    "id": c.item_id,
                    "bm25_rank": c.bm25_rank,
                    "vector_rank": c.vector_rank,
                    "rrf": round(c.rrf_score, 6),
                    "vector": round(c.vector_score, 4),
                    "rerank": round(c.rerank_score, 4) if c.rerank_score is not None else None,
                    "exact_reserved": c.exact_reserved,
                    "selected": c.item_id in selected_ids,
                }
                for c in self.fused[:20]
            ],
        }


def rrf_merge(
    lists: Mapping[str, Sequence[tuple[Any, float]]],
    *,
    k: int = 60,
    limit: int | None = None,
    exact_ids: set[Any] | None = None,
    reserve_exact: int = 0,
) -> list[HybridCandidate]:
    """Reciprocal Rank Fusion with stable deduplication, rank tracking, and optional exact-identifier slots."""
    by_id: dict[Any, HybridCandidate] = {}
    order: dict[Any, int] = {}
    best_rank: dict[Any, int] = {}

    for channel, items in lists.items():
        seen_in_channel: set[Any] = set()
        rank_pos = 0
        for item_id, raw_score in items:
            if item_id in seen_in_channel:
                continue
            seen_in_channel.add(item_id)
            rank_pos += 1
            cand = by_id.get(item_id)
            if cand is None:
                cand = HybridCandidate(
                    item_id=item_id,
                    rrf_score=0.0,
                    exact_match=bool(exact_ids and item_id in exact_ids),
                )
                by_id[item_id] = cand
                order[item_id] = len(order)
                best_rank[item_id] = rank_pos
            else:
                best_rank[item_id] = min(best_rank[item_id], rank_pos)
            cand.rrf_score += 1.0 / (k + rank_pos)
            if channel == "bm25":
                cand.bm25_rank = rank_pos
                cand.bm25_score = float(raw_score)
            elif channel == "vector":
                cand.vector_rank = rank_pos
                cand.vector_score = float(raw_score)

    ranked = sorted(
        by_id.values(),
        key=lambda c: (-c.rrf_score, best_rank[c.item_id], order[c.item_id]),
    )
    if limit is None or len(ranked) <= limit:
        return ranked

    head = ranked[:limit]
    if reserve_exact > 0 and exact_ids:
        head_ids = {c.item_id for c in head}
        # Exact-identifier BM25 hits pushed below the cutoff by dual-channel generic items.
        missing_exact = [
            c
            for c in ranked[limit:]
            if c.exact_match and c.bm25_rank is not None and c.item_id not in head_ids
        ]
        missing_exact.sort(key=lambda c: (c.bm25_rank or 10**9, -c.rrf_score))
        already_exact = sum(1 for c in head if c.exact_match and c.bm25_rank is not None)
        slots_to_fill = max(0, min(reserve_exact - already_exact, len(missing_exact)))
        if slots_to_fill > 0:
            promoted = missing_exact[:slots_to_fill]
            for c in promoted:
                c.exact_reserved = True
            # Replace the lowest-ranked non-exact tail entries so output size stays == limit.
            kept = list(head)
            removed = 0
            for idx in range(len(kept) - 1, -1, -1):
                if removed >= slots_to_fill:
                    break
                if not kept[idx].exact_match:
                    kept.pop(idx)
                    removed += 1
            head = kept + promoted[:removed]
    return head


async def hybrid_rank(
    *,
    query: str,
    bm25_hits: Sequence[tuple[Any, float]],
    vector_hits: Sequence[tuple[Any, float]],
    texts: Mapping[Any, str],
    rrf_limit: int = 20,
    final_limit: int = 5,
    rrf_k: int = 60,
    reranker=None,
    rerank_threshold: float = 0.25,
    semantic_threshold: float = 0.42,
    exact_semantic_floor: float = 0.20,
    exact_ids: set[Any] | None = None,
    reserve_exact: int = 3,
    vector_available: bool = True,
    lane: str = "",
    degraded: str | None = None,
    all_vector_scores: Mapping[Any, float] | None = None,
    unembedded_ids: set[Any] | None = None,
    record_inspector: bool = True,
) -> HybridResult:
    """Run unified RRF fusion + optional Cross-Encoder reranking + clean mode-aware gating."""
    channels: dict[str, Sequence[tuple[Any, float]]] = {}
    if bm25_hits:
        channels["bm25"] = bm25_hits
    if vector_available and vector_hits:
        channels["vector"] = vector_hits

    fused = rrf_merge(
        channels,
        k=rrf_k,
        limit=rrf_limit,
        exact_ids=exact_ids,
        reserve_exact=reserve_exact if vector_available else 0,
    )
    # Fill true cosine score for BM25-only exact-reserved items when precomputed scores are provided.
    if all_vector_scores:
        for cand in fused:
            if cand.vector_rank is None and cand.item_id in all_vector_scores:
                cand.vector_score = float(all_vector_scores[cand.item_id])

    if not fused:
        mode = (
            "lexical_fallback"
            if not vector_available
            else "enhanced"
            if reranker is not None
            else "standard"
        )
        res = HybridResult([], [], mode, degraded)
        if record_inspector and lane:
            inspector.record(res.trace(lane))
        return res

    # Enhanced mode: Cross-Encoder rerank with graceful fallback to Standard mode.
    if reranker is not None and vector_available:
        docs = [texts.get(c.item_id, "") for c in fused]
        scored, err_reason = await reranker.score_safe(
            query, docs, top_n=len(docs), stage=f"rerank:{lane or 'hybrid'}"
        )
        if scored is not None:
            score_map = {r.index: r.score for r in scored}
            for idx, cand in enumerate(fused):
                cand.rerank_score = score_map.get(idx, 0.0)
            passed = [c for c in fused if (c.rerank_score or 0.0) >= rerank_threshold]
            passed.sort(key=lambda c: (-(c.rerank_score or 0.0), -c.rrf_score))
            res = HybridResult(passed[:final_limit], fused, "enhanced", degraded)
            if record_inspector and lane:
                inspector.record(res.trace(lane))
            return res
        degraded = err_reason or "rerank_error"

    if not vector_available:
        selected = sorted(fused, key=lambda c: (-c.bm25_score, c.bm25_rank or 10**9))[:final_limit]
        res = HybridResult(selected, fused, "lexical_fallback", degraded or "embedding_unavailable")
        if record_inspector and lane:
            inspector.record(res.trace(lane))
        return res

    # Standard mode: clean semantic gate + exact-identifier preservation (no /peak, no model-name hack).
    gated = [
        c
        for c in fused
        if c.vector_score >= semantic_threshold
        or (c.exact_match and c.bm25_rank is not None and c.vector_score >= exact_semantic_floor)
        or (unembedded_ids is not None and c.item_id in unembedded_ids and c.bm25_rank is not None)
    ]
    # Preserve exact-identifier BM25 hits inside final_limit so exact codes cannot be drowned out.
    gated.sort(
        key=lambda c: (
            -(1 if (c.exact_match and c.bm25_rank is not None) else 0),
            -c.rrf_score,
            -c.vector_score,
        )
    )
    selected = gated[:final_limit]
    res = HybridResult(selected, fused, "standard", degraded)
    if record_inspector and lane:
        inspector.record(res.trace(lane))
    return res
