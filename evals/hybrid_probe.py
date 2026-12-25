"""Offline synthetic benchmark comparing legacy matching vs unified hybrid retrieval & semantic forgetting.

Run: uv run --locked python -m evals.hybrid_probe
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from langchain_core.messages import AIMessage

from assistant.conversations.timeline import Timeline
from assistant.insights.evidence import Evidence, build_evidence_graph
from assistant.memory.forgetting import ForgottenFact, process_forget
from assistant.memory.visibility import load_redactions
from assistant.models.rerank import RerankResult
from assistant.retrieval.lexical import chunk_text, exact_identifiers, index_text
from assistant.retrieval.ranking import (
    bm25_search,
    ensure_vec_table,
    hybrid_rank,
    rrf_merge,
    terms,
    vec_pack,
    vec_search,
)

# ---------------------------------------------------------------------------
# Deterministic offline synthetic embedding & reranker simulators
# ---------------------------------------------------------------------------

_CONCEPT_AXES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("dp_algo", ("动规", "动态规划", "背包", "状态转移", "算法", "刷题", "leetcode", "复盘")),
    ("morning_9", ("早上九点", "上午9:00", "09:00", "早晨九点", "早9点", "上午九点")),
    ("schedule_table", ("课表", "九月", "教材", "目录", "大纲", "教室")),
    ("rust_dist", ("rust", "分布式", "并发", "tokio", "raft", "异步")),
    ("photo", ("摄影", "影展", "蓝色展架", "胡桃棕")),
    ("painting", ("绘画", "画展", "白色展架", "云杉绿")),
    ("poster", ("海报", "月白棉纸", "星港海报")),
    ("brochure", ("折页", "雾青竹纸", "星港折页")),
    ("calc_a", ("微积分a", "极限", "导数")),
    ("calc_b", ("微积分b", "重积分", "级数")),
    ("cs4417", ("cs4417", "图论期末", "网络流")),
    ("generic_review", ("复习", "计划", "安排", "每日")),
)


def _synth_vec(text: str, *, extra_weights: dict[int, float] | None = None) -> np.ndarray:
    lower = text.lower()
    dim = len(_CONCEPT_AXES) + 8
    vec = np.zeros(dim, dtype=np.float32)
    for i, (_name, cues) in enumerate(_CONCEPT_AXES):
        hits = sum(1 for c in cues if c in lower)
        if hits:
            vec[i] = float(hits)
    # Deterministic low-weight hash tail so orthogonal texts remain non-zero & distinct.
    digest = hashlib.sha256(lower.encode("utf-8")).digest()
    for j in range(8):
        vec[len(_CONCEPT_AXES) + j] = 0.05 * ((digest[j] / 255.0) - 0.5)
    if extra_weights:
        for k, w in extra_weights.items():
            vec[k] = float(w)
    norm = float(np.linalg.norm(vec))
    return vec / np.float32(norm) if norm > 0 else np.eye(1, dim, dtype=np.float32)[0]


@dataclass
class MockReranker:
    """Offline Cross-Encoder simulator with exact call accounting."""

    calls: int = 0
    docs_scored: int = 0

    async def score_safe(self, query: str, documents, *, top_n=None, stage="rerank"):
        self.calls += 1
        self.docs_scored += len(documents)
        q_low = query.lower()
        q_codes = exact_identifiers(query)
        q_vec = _synth_vec(query)
        results = []
        for idx, doc in enumerate(documents):
            d_low = doc.lower()
            d_vec = _synth_vec(doc)
            sim = max(0.0, float(q_vec @ d_vec))
            # Exact code or entity precision adjustment mimicking Cross-Encoder full attention
            code_match = any(c in d_low for c in q_codes) if q_codes else False
            conflict = False
            for a, b in (
                ("摄影", "绘画"),
                ("海报", "折页"),
                ("微积分a", "微积分b"),
                ("cs4417", "cs4418"),
            ):
                if (a in q_low and b in d_low and a not in d_low) or (
                    b in q_low and a in d_low and b not in d_low
                ):
                    conflict = True
            score = 0.96 if code_match else (0.04 if conflict else min(0.95, 0.15 + 0.8 * sim))
            results.append(RerankResult(idx, round(score, 4)))
        results.sort(key=lambda r: (-r.score, r.index))
        return results, None


def _mrr(ranks: list[int | None]) -> float:
    if not ranks:
        return 0.0
    return round(sum(1.0 / r for r in ranks if r is not None and r > 0) / len(ranks), 4)


def _recall_at(ranks: list[int | None], k: int) -> float:
    if not ranks:
        return 0.0
    return round(sum(1 for r in ranks if r is not None and r <= k) / len(ranks), 4)


# ---------------------------------------------------------------------------
# Frozen synthetic benchmarks (5 groups + vec0/NumPy + chunking)
# ---------------------------------------------------------------------------


async def probe_synonym() -> dict:
    """Group 1: Synonym / paraphrase queries (legacy instr/BM25 vs Standard RRF vs Enhanced Rerank)."""
    docs = [
        (1, "动态规划错题笔记：背包问题的状态转移方程总结"),
        (2, "早上九点复习算法，每天固定时间练习"),
        (3, "阅读题材偏好：喜欢看 Rust 并发与分布式系统 Raft 论文"),
        (4, "周末下午三点去公园散步放松"),
        (5, "英语四级听力高频词汇整理"),
        (6, "春季陶艺课安排：拉坯与修坯步骤"),
    ]
    queries = [
        ("动规", 1),
        ("上午9:00刷题", 2),
        ("Rust 异步分布式", 3),
    ]
    db = sqlite3.connect(":memory:")
    db.execute("CREATE VIRTUAL TABLE d_fts USING fts5(tokens)")
    vecs = {}
    texts = {}
    for did, txt in docs:
        db.execute("INSERT INTO d_fts(rowid, tokens) VALUES(?, ?)", (did, index_text(txt)))
        vecs[did] = _synth_vec(txt)
        texts[did] = txt

    reranker = MockReranker()
    t0 = time.perf_counter()
    details = []
    instr_ranks, bm25_ranks, std_ranks, enh_ranks = [], [], [], []
    for q, target in queries:
        instr_hits = [did for did, txt in docs if q.lower() in txt.lower()]
        instr_r = instr_hits.index(target) + 1 if target in instr_hits else None
        bm25_hits = bm25_search(db, fts_table="d_fts", query=q, limit=30)
        bm25_r = next((i for i, (did, _) in enumerate(bm25_hits, 1) if did == target), None)
        vec_hits, _ = vec_search(
            db,
            query_vector=_synth_vec(q),
            eligible_ids=[d[0] for d in docs],
            vectors_fallback=vecs,
            limit=30,
            force_numpy=True,
        )
        vec_r = next((i for i, (did, _) in enumerate(vec_hits, 1) if did == target), None)
        std = await hybrid_rank(
            query=q,
            bm25_hits=bm25_hits,
            vector_hits=vec_hits,
            texts=texts,
            rrf_limit=15,
            final_limit=5,
            record_inspector=False,
        )
        enh = await hybrid_rank(
            query=q,
            bm25_hits=bm25_hits,
            vector_hits=vec_hits,
            texts=texts,
            rrf_limit=15,
            final_limit=5,
            reranker=reranker,
            record_inspector=False,
        )
        std_r = next((i for i, c in enumerate(std.selected, 1) if c.item_id == target), None)
        enh_r = next((i for i, c in enumerate(enh.selected, 1) if c.item_id == target), None)
        instr_ranks.append(instr_r)
        bm25_ranks.append(bm25_r)
        std_ranks.append(std_r)
        enh_ranks.append(enh_r)
        details.append(
            {
                "query": q,
                "target": target,
                "instr_rank": instr_r,
                "bm25_rank": bm25_r,
                "vector_rank": vec_r,
                "standard_rrf_rank": std_r,
                "enhanced_rerank_rank": enh_r,
            }
        )
    db.close()
    return {
        "group": "synonym",
        "cases": details,
        "metrics": {
            "instr": {
                "recall@1": _recall_at(instr_ranks, 1),
                "recall@5": _recall_at(instr_ranks, 5),
                "mrr": _mrr(instr_ranks),
            },
            "bm25_only": {
                "recall@1": _recall_at(bm25_ranks, 1),
                "recall@5": _recall_at(bm25_ranks, 5),
                "mrr": _mrr(bm25_ranks),
            },
            "hybrid_standard": {
                "recall@1": _recall_at(std_ranks, 1),
                "recall@5": _recall_at(std_ranks, 5),
                "mrr": _mrr(std_ranks),
            },
            "hybrid_enhanced": {
                "recall@1": _recall_at(enh_ranks, 1),
                "recall@5": _recall_at(enh_ranks, 5),
                "mrr": _mrr(enh_ranks),
            },
        },
        "rerank_calls": reranker.calls,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 3),
    }


def probe_pseudo_words() -> dict:
    """Group 2: Pseudo-word false positives (legacy 2-gram terms() vs pure-Python lexical.py)."""
    corpus = [
        (1, "南京市长江大桥夜景摄影笔记"),
        (2, "星港海报打样说明使用月白棉纸"),
        (3, "算法复习课表与九月考试安排"),
        (4, "动态规划错题复盘总结"),
    ]
    pseudo_queries = [
        ("市长", 1),
        ("江大", 1),
        ("港海", 2),
        ("法复", 3),
        ("态规", 4),
    ]
    positive_queries = [
        ("南京市", 1),
        ("长江大桥", 1),
        ("星港海报", 2),
        ("动态规划", 4),
    ]
    t0 = time.perf_counter()
    legacy_db = sqlite3.connect(":memory:")
    legacy_db.execute("CREATE VIRTUAL TABLE leg_fts USING fts5(tokens)")
    new_db = sqlite3.connect(":memory:")
    new_db.execute("CREATE VIRTUAL TABLE new_fts USING fts5(tokens)")
    lex = {"星港海报", "月白棉纸"}
    for did, txt in corpus:
        legacy_db.execute("INSERT INTO leg_fts(rowid, tokens) VALUES(?, ?)", (did, terms(txt)))
        new_db.execute(
            "INSERT INTO new_fts(rowid, tokens) VALUES(?, ?)", (did, index_text(txt, lexicon=lex))
        )

    legacy_fp = 0
    new_fp = 0
    fp_details = []
    for q, trap_id in pseudo_queries:
        l_match = " OR ".join(f'"{w}"' for w in terms(q).split())
        l_ids = [
            r[0]
            for r in legacy_db.execute(
                "SELECT rowid FROM leg_fts WHERE leg_fts MATCH ?", (l_match,)
            )
        ]
        n_hits = bm25_search(new_db, fts_table="new_fts", query=q, limit=10, lexicon=lex)
        n_ids = [rid for rid, _ in n_hits]
        l_hit = trap_id in l_ids
        n_hit = trap_id in n_ids
        legacy_fp += int(l_hit)
        new_fp += int(n_hit)
        fp_details.append(
            {"pseudo_query": q, "legacy_2gram_false_hit": l_hit, "new_lexical_false_hit": n_hit}
        )

    pos_ranks = []
    for q, target in positive_queries:
        hits = bm25_search(new_db, fts_table="new_fts", query=q, limit=10, lexicon=lex)
        pos_ranks.append(next((i for i, (rid, _) in enumerate(hits, 1) if rid == target), None))

    legacy_db.close()
    new_db.close()
    return {
        "group": "pseudo_word",
        "cases": fp_details,
        "metrics": {
            "legacy_2gram_false_positive_rate": round(legacy_fp / len(pseudo_queries), 4),
            "new_lexical_false_positive_rate": round(new_fp / len(pseudo_queries), 4),
            "new_lexical_positive_recall@1": _recall_at(pos_ranks, 1),
            "new_lexical_positive_mrr": _mrr(pos_ranks),
        },
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 3),
    }


async def probe_exact_code_61() -> dict:
    """Group 3: Known 61-item CS4417 exact-code reproduction + vec0 vs NumPy + chunking MaxSim."""
    t0 = time.perf_counter()
    dim = 16
    # Construct 61 items: target #61 has "CS4417 复习" at vector rank #61 (lowest similarity among 61),
    # while items #1..#60 only contain "复习" and occupy vector ranks #1..#60.
    q_vec = np.zeros(dim, dtype=np.float32)
    q_vec[0] = 1.0

    db = sqlite3.connect(":memory:")
    db.execute("CREATE VIRTUAL TABLE f_fts USING fts5(tokens)")
    vec0_ready = ensure_vec_table(db, "f_vec", dim)

    texts: dict[int, str] = {}
    vecs: dict[int, np.ndarray] = {}
    for i in range(1, 61):
        txt = f"复习计划 编号{i:02d}"
        texts[i] = txt
        sim = 0.88 - (i - 1) * 0.005  # ranks 1..60, from 0.88 down to 0.585
        v = np.zeros(dim, dtype=np.float32)
        v[0] = sim
        v[1 + (i % (dim - 1))] = float(np.sqrt(max(1e-6, 1.0 - sim * sim)))
        v = v / np.linalg.norm(v)
        vecs[i] = v
        db.execute("INSERT INTO f_fts(rowid, tokens) VALUES(?, ?)", (i, index_text(txt)))
        if vec0_ready:
            db.execute("INSERT INTO f_vec(rowid, embedding) VALUES(?, ?)", (i, vec_pack(v)))

    target_id = 61
    target_txt = "CS4417 复习 偏好安排在周三晚上"
    texts[target_id] = target_txt
    target_sim = 0.36  # strictly below all 60 generic items -> vector rank #61!
    tv = np.zeros(dim, dtype=np.float32)
    tv[0] = target_sim
    tv[dim - 1] = float(np.sqrt(1.0 - target_sim * target_sim))
    tv = tv / np.linalg.norm(tv)
    vecs[target_id] = tv
    db.execute("INSERT INTO f_fts(rowid, tokens) VALUES(?, ?)", (target_id, index_text(target_txt)))
    if vec0_ready:
        db.execute("INSERT INTO f_vec(rowid, embedding) VALUES(?, ?)", (target_id, vec_pack(tv)))

    query = "CS4417 复习"
    eligible = list(texts)
    bm25_hits = bm25_search(db, fts_table="f_fts", query=query, eligible_ids=eligible, limit=50)

    t_vec0 = time.perf_counter()
    vec0_hits, vec0_deg = vec_search(
        db,
        query_vector=q_vec,
        eligible_ids=eligible,
        table="f_vec" if vec0_ready else None,
        vectors_fallback=vecs,
        limit=50,
    )
    vec0_ms = round((time.perf_counter() - t_vec0) * 1000, 3)

    t_np = time.perf_counter()
    np_hits, _ = vec_search(
        db,
        query_vector=q_vec,
        eligible_ids=eligible,
        table=None,
        vectors_fallback=vecs,
        limit=50,
        force_numpy=True,
    )
    np_ms = round((time.perf_counter() - t_np) * 1000, 3)

    bm25_target_rank = next(
        (i for i, (rid, _) in enumerate(bm25_hits, 1) if rid == target_id), None
    )
    vec_target_in_top50 = any(rid == target_id for rid, _ in vec0_hits)

    # Full RRF (untruncated) to confirm standard RRF drops target from BM25 #1 to fused #50.
    full_rrf = rrf_merge({"bm25": bm25_hits, "vector": vec0_hits}, k=60, limit=None)
    std_rrf_rank = next((i for i, c in enumerate(full_rrf, 1) if c.item_id == target_id), None)

    q_codes = exact_identifiers(query)
    exact_ids = {rid for rid, txt in texts.items() if any(c in txt.lower() for c in q_codes)}
    all_vec_scores = {rid: float(v @ q_vec) for rid, v in vecs.items()}

    # Compare Standard RRF (reserve_exact=0) vs Exact-Identifier Reservation (reserve_exact=3)
    reranker = MockReranker()
    std_no_reserve = await hybrid_rank(
        query=query,
        bm25_hits=bm25_hits,
        vector_hits=vec0_hits,
        texts=texts,
        rrf_limit=20,
        final_limit=5,
        exact_ids=set(),
        reserve_exact=0,
        all_vector_scores=all_vec_scores,
        record_inspector=False,
    )
    with_reserve_std = await hybrid_rank(
        query=query,
        bm25_hits=bm25_hits,
        vector_hits=vec0_hits,
        texts=texts,
        rrf_limit=20,
        final_limit=5,
        exact_ids=exact_ids,
        reserve_exact=3,
        all_vector_scores=all_vec_scores,
        record_inspector=False,
    )
    with_reserve_enh = await hybrid_rank(
        query=query,
        bm25_hits=bm25_hits,
        vector_hits=vec0_hits,
        texts=texts,
        rrf_limit=20,
        final_limit=5,
        exact_ids=exact_ids,
        reserve_exact=3,
        reranker=reranker,
        all_vector_scores=all_vec_scores,
        record_inspector=False,
    )

    # Negative control: exact code NOT present in DB should trigger 0 false exact reservations.
    absent_query = "ZZ9999 复习"
    absent_codes = exact_identifiers(absent_query)
    absent_exact = {
        rid for rid, txt in texts.items() if any(c in txt.lower() for c in absent_codes)
    }
    absent_res = await hybrid_rank(
        query=absent_query,
        bm25_hits=bm25_hits,
        vector_hits=vec0_hits,
        texts=texts,
        rrf_limit=20,
        final_limit=5,
        exact_ids=absent_exact,
        reserve_exact=3,
        all_vector_scores=all_vec_scores,
        record_inspector=False,
    )

    # Long note chunking MaxSim check (~600 chars, overlap 80): target sentence at tail of 2000-char note.
    long_note = (
        "日常工作记录与会议杂项。" * 150
    ) + "关键结论：CS4417 网络流最大流最小割定理证明要点。"
    chunks = chunk_text(long_note, size=600, overlap=80)
    tail_in_head90 = "CS4417" in long_note[:90]
    tail_in_chunk = (
        "CS4417"
        in max(chunks, key=lambda ch: float(_synth_vec(ch.text) @ _synth_vec("CS4417"))).text
    )

    db.close()
    return {
        "group": "exact_code_61",
        "reproduction": {
            "total_items": len(vecs),
            "bm25_rank": bm25_target_rank,
            "vector_true_rank": sorted(vecs, key=lambda rid: -float(vecs[rid] @ q_vec)).index(
                target_id
            )
            + 1,
            "vector_in_top50": vec_target_in_top50,
            "standard_rrf_untruncated_rank": std_rrf_rank,
        },
        "comparison": {
            "standard_rrf_no_reserve": {
                "candidate_hit@20": any(c.item_id == target_id for c in std_no_reserve.fused),
                "final_hit@5": any(c.item_id == target_id for c in std_no_reserve.selected),
                "final_rank": next(
                    (i for i, c in enumerate(std_no_reserve.selected, 1) if c.item_id == target_id),
                    None,
                ),
            },
            "exact_reserve_standard": {
                "candidate_hit@20": any(c.item_id == target_id for c in with_reserve_std.fused),
                "final_hit@5": any(c.item_id == target_id for c in with_reserve_std.selected),
                "final_rank": next(
                    (
                        i
                        for i, c in enumerate(with_reserve_std.selected, 1)
                        if c.item_id == target_id
                    ),
                    None,
                ),
                "exact_reserved_flag": any(
                    c.item_id == target_id and c.exact_reserved for c in with_reserve_std.fused
                ),
            },
            "exact_reserve_enhanced": {
                "candidate_hit@20": any(c.item_id == target_id for c in with_reserve_enh.fused),
                "final_hit@5": any(c.item_id == target_id for c in with_reserve_enh.selected),
                "final_rank": next(
                    (
                        i
                        for i, c in enumerate(with_reserve_enh.selected, 1)
                        if c.item_id == target_id
                    ),
                    None,
                ),
            },
            "absent_code_false_reservations": sum(1 for c in absent_res.fused if c.exact_reserved),
        },
        "vec0_vs_numpy": {
            "vec0_loaded": vec0_ready,
            "vec0_degraded": vec0_deg,
            "top50_id_parity": [r[0] for r in vec0_hits] == [r[0] for r in np_hits],
            "vec0_ms": vec0_ms,
            "numpy_ms": np_ms,
        },
        "chunking_check": {
            "note_len": len(long_note),
            "chunk_count": len(chunks),
            "head_90_hit": tail_in_head90,
            "chunk_maxsim_hit": tail_in_chunk,
        },
        "rerank_calls": reranker.calls,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 3),
    }


async def probe_adjacent_entity() -> dict:
    """Group 4: Adjacent entity disambiguation (insights + dreams graph)."""
    t0 = time.perf_counter()
    reranker = MockReranker()
    pairs = [
        {
            "query": "星港海报用什么纸张？",
            "target_doc": "关联对象：星港海报打样说明 | 归纳：星港海报使用月白棉纸 | 引文：星港海报使用月白棉纸",
            "decoy_doc": "关联对象：星港折页打样说明 | 归纳：星港折页使用雾青竹纸 | 引文：星港折页使用雾青竹纸",
        },
        {
            "query": "晨雾摄影用什么展架？",
            "target_doc": "关联对象：晨雾摄影布置 | 归纳：晨雾摄影使用蓝色展架 | 引文：晨雾摄影使用蓝色展架",
            "decoy_doc": "关联对象：晨雾绘画布置 | 归纳：晨雾绘画使用白色展架 | 引文：晨雾绘画使用白色展架",
        },
        {
            "query": "微积分A 期末重点是什么？",
            "target_doc": "关联对象：微积分A笔记 | 归纳：微积分A 重点在极限与导数 | 引文：微积分A 极限导数",
            "decoy_doc": "关联对象：微积分B笔记 | 归纳：微积分B 重点在重积分与级数 | 引文：微积分B 重积分级数",
        },
    ]
    enh_hits = 0
    decoy_leaks = 0
    ranks = []
    for p in pairs:
        docs = {1: p["target_doc"], 2: p["decoy_doc"]}
        q_vec = _synth_vec(p["query"])
        vec_hits = sorted(
            [(did, max(0.0, float(q_vec @ _synth_vec(txt)))) for did, txt in docs.items()],
            key=lambda x: -x[1],
        )
        mem = sqlite3.connect(":memory:")
        mem.execute("CREATE VIRTUAL TABLE e_fts USING fts5(tokens)")
        for did, txt in docs.items():
            mem.execute("INSERT INTO e_fts(rowid, tokens) VALUES(?, ?)", (did, index_text(txt)))
        bm25_hits = bm25_search(mem, fts_table="e_fts", query=p["query"], limit=20)
        mem.close()
        res = await hybrid_rank(
            query=p["query"],
            bm25_hits=bm25_hits,
            vector_hits=vec_hits,
            texts=docs,
            rrf_limit=15,
            final_limit=2,
            reranker=reranker,
            rerank_threshold=0.45,
            record_inspector=False,
        )
        sel_ids = [c.item_id for c in res.selected]
        enh_hits += int(1 in sel_ids)
        decoy_leaks += int(2 in sel_ids)
        ranks.append(sel_ids.index(1) + 1 if 1 in sel_ids else None)

    # Dreams graph check: zero-lexical-overlap vector kNN aggregation + adjacent course non-linking.
    sources = {
        "n1": Evidence("n1", "notes:1", "r1", "刷 LeetCode 背包题记录", "笔记1"),
        "t1": Evidence("t1", "todos:1", "r2", "动态规划复盘", "待办1"),
        "ca": Evidence("ca", "notes:2", "r3", "微积分A 课程安排与作业", "笔记A"),
        "cb": Evidence("cb", "notes:3", "r4", "微积分B 课程安排与作业", "笔记B"),
    }
    src_vecs = {k: _synth_vec(ev.text) for k, ev in sources.items()}
    graph = build_evidence_graph(sources, vectors=src_vecs)
    zero_overlap_linked = "t1" in graph["n1"]
    adjacent_courses_linked = "cb" in graph["ca"]

    return {
        "group": "adjacent_entity",
        "metrics": {
            "target_hit_rate": round(enh_hits / len(pairs), 4),
            "decoy_injection_rate": round(decoy_leaks / len(pairs), 4),
            "recall@1": _recall_at(ranks, 1),
            "mrr": _mrr(ranks),
            "dreams_zero_lexical_overlap_linked": zero_overlap_linked,
            "dreams_adjacent_course_false_link": adjacent_courses_linked,
        },
        "rerank_calls": reranker.calls,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 3),
    }


async def probe_synonym_forgetting() -> dict:
    """Group 5: Synonym forgetting (legacy topic_keys vs BM25∪Vector union + semantic binary verifier)."""
    t0 = time.perf_counter()
    forgotten = "早上九点复习算法"
    records = [
        ("t1", "上午9:00刷题，别忘了准时开始", True),
        ("t2", "每天早晨九点做算法题练习", True),
        ("t3", "我习惯早上九点复习算法", True),
        ("t4", "九月算法课表：每周二下午三点在教学楼", False),
        ("t5", "算法导论教材目录与推荐阅读章节", False),
        ("t6", "数据结构实验报告截止日期提醒", False),
    ]

    # Legacy 2-gram topic_keys collision scan
    legacy_tags = set(terms(forgotten).split()) - {"通用", "时间", "默认", "偏好", "习惯"}
    legacy_blocked = {rid for rid, txt, _ in records if legacy_tags & set(terms(txt).split())}
    legacy_misses = sum(1 for rid, _, is_leak in records if is_leak and rid not in legacy_blocked)
    legacy_false = sum(1 for rid, _, is_leak in records if not is_leak and rid in legacy_blocked)

    # New Line 5: High-recall union (BM25 Top-50 ∪ Vector Top-50, NO RRF truncation) + binary semantic verification
    mem = sqlite3.connect(":memory:")
    mem.execute("CREATE VIRTUAL TABLE fg_fts USING fts5(tokens)")
    vecs = {}
    id_map = {i: r for i, r in enumerate(records, 1)}
    for i, (_rid, txt, _) in id_map.items():
        mem.execute("INSERT INTO fg_fts(rowid, tokens) VALUES(?, ?)", (i, index_text(txt)))
        vecs[i] = _synth_vec(txt)
    bm25_hits = bm25_search(mem, fts_table="fg_fts", query=forgotten, limit=50)
    vec_hits, _ = vec_search(
        mem,
        query_vector=_synth_vec(forgotten),
        eligible_ids=list(id_map),
        vectors_fallback=vecs,
        limit=50,
        force_numpy=True,
    )
    mem.close()

    class Embeddings:
        identity = "synthetic"
        calls = 0

        async def embed(self, texts):
            self.calls += 1
            return np.stack([_synth_vec(text) for text in texts])

    class Verifier:
        calls = 0

        async def ask(self, stage, messages, tools, choice):
            self.calls += 1
            decisions = []
            for item in json.loads(messages[-1].text)["候选列表"]:
                seen.add(item["id"])
                v = _synth_vec(item["text"])
                decisions.append({"id": item["id"], "leaks": bool(v[1] > 0.25 and v[0] > 0.25)})
            return AIMessage(
                "", tool_calls=[{"id": "verify", "name": choice, "args": {"decisions": decisions}}]
            )

    seen = set()
    client = Embeddings()
    verifier = Verifier()
    with TemporaryDirectory() as temp:
        root = Path(temp)
        with closing(Timeline(root)) as timeline:
            for rid, txt, _ in records:
                timeline.add_exchange(rid, "2026-12-24", txt, "")
        outcome = await process_forget(
            root,
            "forget",
            [ForgottenFact("", "", forgotten, ())],
            set(),
            client=client,
            usage=verifier,
            require_verification=True,
        )
        if outcome["pending"]:
            raise RuntimeError("遗忘探针未完成核验")
        new_blocked = load_redactions(root)["redacted_turns"]
    union_ids = {i for i, (rid, _, _) in id_map.items() if f"turn:{rid}" in seen}
    union_recall = sum(1 for i in union_ids if id_map[i][2]) / sum(
        1 for _, _, leak in records if leak
    )
    bm_ranks = {id_map[r][0]: i for i, (r, _) in enumerate(bm25_hits, 1)}
    vector_ranks = {id_map[r][0]: i for i, (r, _) in enumerate(vec_hits, 1)}
    new_misses = sum(1 for rid, _, is_leak in records if is_leak and rid not in new_blocked)
    new_false = sum(1 for rid, _, is_leak in records if not is_leak and rid in new_blocked)
    n_leaks = sum(1 for _, _, leak in records if leak)
    n_safe = sum(1 for _, _, leak in records if not leak)

    return {
        "group": "synonym_forgetting",
        "forgotten_fact": forgotten,
        "cases": [
            {
                "id": rid,
                "text": txt,
                "expected_block": is_leak,
                "bm25_rank": bm_ranks.get(rid),
                "vector_rank": vector_ranks.get(rid),
                "legacy_blocked": rid in legacy_blocked,
                "new_union_candidate": any(id_map[i][0] == rid for i in union_ids),
                "new_blocked": rid in new_blocked,
            }
            for rid, txt, is_leak in records
        ],
        "metrics": {
            "legacy_leak_miss_rate": round(legacy_misses / n_leaks, 4),
            "legacy_false_block_rate": round(legacy_false / n_safe, 4),
            "new_union_recall": round(union_recall, 4),
            "new_leak_miss_rate": round(new_misses / n_leaks, 4),
            "new_false_block_rate": round(new_false / n_safe, 4),
        },
        "verifier_calls": verifier.calls,
        "embedding_calls": client.calls,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 3),
    }


async def run_all() -> dict:
    groups = [
        await probe_synonym(),
        probe_pseudo_words(),
        await probe_exact_code_61(),
        await probe_adjacent_entity(),
        await probe_synonym_forgetting(),
    ]
    return {
        "probe": "hybrid_probe_v1",
        "offline_synthetic": True,
        "groups": {g["group"]: g for g in groups},
        "limitations": [
            "全部五组对照均使用离线合成向量与确定性模拟重排/二分类器，不产生付费模型调用。",
            "合成实验用于验证分词无伪词、精确专名保留位对抗标准 RRF 跌落、vec0/NumPy 一致性、切块 MaxSim 与遗忘高召回并集架构；真实语义召回率与阈值标定仍需在线接通千问 qwen3.7-text-embedding-flash 与真实重排/聊天模型后复验。",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="离线混合检索与语义遗忘五组对照实验")
    parser.add_argument("--json", action="store_true", help="输出完整 JSON")
    args = parser.parse_args()
    report = asyncio.run(run_all())
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    print("=== 夸夸混合检索与语义遗忘离线对照实验 (hybrid_probe) ===")
    for name, data in report["groups"].items():
        print(f"\n[{name}] ({data['elapsed_ms']} ms)")
        if "metrics" in data:
            print("  metrics:", json.dumps(data["metrics"], ensure_ascii=False))
        if "reproduction" in data:
            print("  reproduction:", json.dumps(data["reproduction"], ensure_ascii=False))
            print("  comparison:", json.dumps(data["comparison"], ensure_ascii=False))
            print("  vec0_vs_numpy:", json.dumps(data["vec0_vs_numpy"], ensure_ascii=False))
            print("  chunking:", json.dumps(data["chunking_check"], ensure_ascii=False))
    print("\n[局限说明]")
    for line in report["limitations"]:
        print(" -", line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
