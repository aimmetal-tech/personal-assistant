"""Line 2: Resolve optional Web recommendations with BM25+Vector RRF, live verification, and semantic disambiguation."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass

import numpy as np

from assistant.conversations.timeline import reader
from assistant.insights.evidence import snapshot
from assistant.inspection import traces as inspector
from assistant.retrieval.indexing import account_lexicon
from assistant.retrieval.lexical import index_text, tokenize
from assistant.retrieval.ranking import bm25_search, rrf_merge, vec_unpack


@dataclass
class Support:
    signature: str
    conclusion: str
    inferred: bool
    sources: list
    quotes: list

    def labels(self):
        return list(dict.fromkeys(src.label for src in self.sources))

    def prompt(self):
        return {
            "线索" if self.inferred else "归纳": self.conclusion,
            "依据": [[s.label, q] for s, q in zip(self.sources, self.quotes, strict=True)],
        }


CURRENT = "model=? AND (until IS NULL OR until>?)"


def has_candidates(timeline, model, trace):
    path = timeline.root / "dreams.sqlite"
    if not path.exists():
        trace["dreams"] = "offline"
        return False
    try:
        with closing(reader(path)) as db:
            if db.execute(
                f"SELECT 1 FROM insights WHERE {CURRENT} LIMIT 1", (model, time.time())
            ).fetchone():
                return True
    except sqlite3.Error:
        trace["dreams"] = "unavailable"
        return False
    trace["dreams"] = "empty"
    return False


def _first_contrast_token(rem: str, lex: set[str]) -> str:
    rem = rem.strip()
    if not rem:
        return ""
    toks = [t for t in tokenize(rem, lexicon=lex) if len(t) >= 2]
    if toks and rem.startswith(toks[0]):
        return toks[0]
    if rem[0].isascii() and rem[0].isalnum():
        i = 0
        while i < len(rem) and rem[i].isascii() and rem[i].isalnum():
            i += 1
        return rem[:i]
    return toks[0] if toks else rem[:2]


def _last_contrast_token(rem: str, lex: set[str]) -> str:
    rem = rem.strip()
    if not rem:
        return ""
    toks = [t for t in tokenize(rem, lexicon=lex) if len(t) >= 2]
    if toks and rem.endswith(toks[-1]):
        return toks[-1]
    return toks[-1] if toks else rem[-2:]


def _distinctive_target_filter(
    query: str, titles: dict[str, str], lex: set[str]
) -> tuple[set[str], set[str]]:
    """Disambiguate sibling named entities via shared-prefix/suffix/token contrast (no SequenceMatcher)."""
    if not titles or not query.strip():
        return set(), set()

    q_lower = query.casefold()
    q_tokens = {t for t in tokenize(query, lexicon=lex) if len(t) >= 2}
    if not q_tokens:
        return set(), set()

    origin_tokens: dict[str, set[str]] = {}
    origin_lower: dict[str, str] = {}
    by_kind: dict[str, list[str]] = {}
    for origin, title in titles.items():
        tl = title.casefold()
        origin_lower[origin] = tl
        origin_tokens[origin] = {t for t in tokenize(title, lexicon=lex) if len(t) >= 2}
        by_kind.setdefault(origin.split(":", 1)[0], []).append(origin)

    pos_tokens: set[str] = set()
    neg_tokens: set[str] = set()
    direct_anchors: set[str] = set()
    direct_competing: set[str] = set()

    def _hit(tok: str, ctx: str) -> bool:
        if not tok:
            return False
        if tok in q_tokens:
            return True
        if len(tok) >= 2 and tok in q_lower:
            return True
        return bool(ctx and ctx in q_lower)

    for origins in by_kind.values():
        if len(origins) < 2:
            continue
        for i in range(len(origins)):
            for j in range(i + 1, len(origins)):
                o1, o2 = origins[i], origins[j]
                t1, t2 = origin_lower[o1], origin_lower[o2]
                matched_pair = False

                # Rule A1: Shared prefix >= 2 chars (e.g. 晨雾摄影 vs 晨雾绘画, 微积分A vs 微积分B)
                plen = 0
                limit = min(len(t1), len(t2))
                while plen < limit and t1[plen] == t2[plen]:
                    plen += 1
                if plen >= 2:
                    prefix = t1[:plen]
                    c1 = _first_contrast_token(t1[plen:], lex)
                    c2 = _first_contrast_token(t2[plen:], lex)
                    if c1 and c2 and c1 != c2:
                        h1 = _hit(c1, prefix + c1)
                        h2 = _hit(c2, prefix + c2)
                        if h1 and not h2:
                            pos_tokens.add(c1)
                            neg_tokens.add(c2)
                            direct_anchors.add(o1)
                            direct_competing.add(o2)
                            matched_pair = True
                        elif h2 and not h1:
                            pos_tokens.add(c2)
                            neg_tokens.add(c1)
                            direct_anchors.add(o2)
                            direct_competing.add(o1)
                            matched_pair = True

                # Rule A2: Shared suffix >= 2 chars (e.g. 星港海报 vs 星海海报)
                if not matched_pair:
                    slen = 0
                    while slen < limit and t1[len(t1) - 1 - slen] == t2[len(t2) - 1 - slen]:
                        slen += 1
                    if slen >= 2:
                        suffix = t1[len(t1) - slen :]
                        c1 = _last_contrast_token(t1[: len(t1) - slen], lex)
                        c2 = _last_contrast_token(t2[: len(t2) - slen], lex)
                        if c1 and c2 and c1 != c2:
                            h1 = _hit(c1, c1 + suffix)
                            h2 = _hit(c2, c2 + suffix)
                            if h1 and not h2:
                                pos_tokens.add(c1)
                                neg_tokens.add(c2)
                                direct_anchors.add(o1)
                                direct_competing.add(o2)
                                matched_pair = True
                            elif h2 and not h1:
                                pos_tokens.add(c2)
                                neg_tokens.add(c1)
                                direct_anchors.add(o2)
                                direct_competing.add(o1)
                                matched_pair = True

                # Rule B: Shared token strict one-sided diff for sibling entities
                if not matched_pair and (origin_tokens[o1] & origin_tokens[o2]):
                    d1 = origin_tokens[o1] - origin_tokens[o2]
                    d2 = origin_tokens[o2] - origin_tokens[o1]
                    m1 = d1 & q_tokens
                    m2 = d2 & q_tokens
                    if m1 and not m2:
                        pos_tokens.update(m1)
                        neg_tokens.update(d2)
                        direct_anchors.add(o1)
                        direct_competing.add(o2)
                    elif m2 and not m1:
                        pos_tokens.update(m2)
                        neg_tokens.update(d1)
                        direct_anchors.add(o2)
                        direct_competing.add(o1)

    if not pos_tokens and not neg_tokens:
        return set(), set()

    anchors = set(direct_anchors)
    competing = set(direct_competing)
    for origin, tl in origin_lower.items():
        toks = origin_tokens[origin]
        has_neg = any(t in toks or (len(t) >= 2 and t in tl) for t in neg_tokens)
        has_pos = any(t in toks or (len(t) >= 2 and t in tl) for t in pos_tokens)
        if has_neg and not has_pos:
            competing.add(origin)
            anchors.discard(origin)
        elif has_pos and not has_neg:
            anchors.add(origin)
            competing.discard(origin)
    return anchors, competing


def _prepare_live_insights(timeline, vector, model, trace, *, previous=None, now=None):
    path = timeline.root / "dreams.sqlite"
    if not path.exists():
        trace["dreams"] = "offline"
        return None, {}, []
    now = time.time() if now is None else now
    try:
        with closing(reader(path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                f"SELECT rowid, * FROM insights WHERE {CURRENT} ORDER BY rowid DESC",
                (model, now),
            ).fetchall()
            last = db.execute("SELECT status FROM runs ORDER BY started DESC LIMIT 1").fetchone()
    except sqlite3.Error:
        trace["dreams"] = "unavailable"
        return None, {}, []
    trace["dreams"] = last[0] if last else "empty"
    if not rows:
        return [], {}, []

    titles: dict[str, str] = {}
    sources = snapshot(timeline.root, now, titles=titles)
    valid = []
    for row in rows:
        signature = row["signature"]
        if previous is not None and signature not in previous:
            continue
        try:
            refs = json.loads(row["refs"])
            vec = vec_unpack(row["embedding"])
            if vec.shape != vector.shape or not np.isfinite(vec).all():
                trace["dreams"] = "incompatible"
                continue
            if not all(
                k in sources and sources[k].revision == rev and q in sources[k].text
                for k, (rev, q) in refs.items()
            ):
                continue
            items = [sources[k] for k in refs]
            quotes = [q for _, q in refs.values()]
        except (ValueError, TypeError, AttributeError):
            trace["dreams"] = "invalid"
            continue
        obj_titles = list(dict.fromkeys(titles.get(item.origin, item.label) for item in items))
        valid.append(
            {
                "id": int(row["rowid"]),
                "signature": signature,
                "conclusion": row["conclusion"],
                "inferred": bool(row["inferred"]),
                "items": items,
                "quotes": quotes,
                "titles": obj_titles,
                "vector": vec,
                "support": Support(
                    signature, row["conclusion"], bool(row["inferred"]), items, quotes
                ),
            }
        )
    return valid, titles, sources


def _select_dual_rrf(timeline, query, vector, valid, titles, *, previous=None):
    """Dual recall (BM25 over conclusion+titles Top-20 ∪ Insight vector Top-20) -> RRF Top-15."""
    if not valid:
        return [], {}
    if previous is not None:
        # Follow-up strictly re-verifies only previously injected signatures using original query vector.
        kept = []
        for entry in valid:
            sim = float(vector @ entry["vector"])
            if sim >= np.float32(0.45):
                kept.append((sim, entry))
        kept.sort(key=lambda pair: -pair[0])
        return [e for _, e in kept[:2]], {e["id"]: s for s, e in kept}

    lex = account_lexicon(timeline.root)
    for t in titles.values():
        if t and len(t.strip()) >= 2:
            lex.add(t.strip().lower())

    anchors, competing = _distinctive_target_filter(query, titles, lex)
    filtered = []
    for entry in valid:
        origins = {item.origin for item in entry["items"]}
        if (anchors or competing) and (not (origins & anchors) or (origins & competing)):
            continue
        filtered.append(entry)
    if not filtered:
        return [], {}

    by_id = {e["id"]: e for e in filtered}
    # Channel 1: BM25 Top-20 over conclusion + associated source titles
    mem_db = sqlite3.connect(":memory:")
    mem_db.execute("CREATE VIRTUAL TABLE ins_fts USING fts5(tokens)")
    for e in filtered:
        bm25_doc = e["conclusion"] + " " + " ".join(e["titles"])
        mem_db.execute(
            "INSERT INTO ins_fts(rowid, tokens) VALUES(?, ?)",
            (e["id"], index_text(bm25_doc, lexicon=lex)),
        )
    bm25_hits = bm25_search(mem_db, fts_table="ins_fts", query=query, limit=20, lexicon=lex)
    mem_db.close()

    # Channel 2: Insight vector Top-20 (NumPy cosine over pre-filtered live valid insights)
    vec_map = {e["id"]: e["vector"] for e in filtered}
    scores = {rid: float(vector @ vec) for rid, vec in vec_map.items()}
    vec_hits = sorted(scores.items(), key=lambda item: (-item[1], item[0]))[:20]
    channels = {"vector": [(rid, score) for rid, score in vec_hits if score >= np.float32(0.45)]}
    bm25_eligible = [(rid, score) for rid, score in bm25_hits if scores[rid] >= np.float32(0.45)]
    if bm25_eligible:
        channels["bm25"] = bm25_eligible
    fused = rrf_merge(channels, k=60, limit=15)
    for c in fused:
        c.vector_score = scores[c.item_id]
    return [by_id[c.item_id] for c in fused], {c.item_id: c for c in fused}


def select(timeline, query, vector, model, trace, *, previous=None, now=None):
    """Synchronous Standard-mode selection (BM25+Vector RRF, live check, no SequenceMatcher/+0.1)."""
    valid, titles, _sources = _prepare_live_insights(
        timeline, vector, model, trace, previous=previous, now=now
    )
    if not valid:
        return []
    entries, fused_map = _select_dual_rrf(timeline, query, vector, valid, titles, previous=previous)
    if previous is not None:
        return [e["support"] for e in entries[:2]]
    selected = entries[:2]
    inspector.record(
        {
            "stage": "retrieval",
            "lane": "insights",
            "mode": "standard",
            "degraded": None,
            "fused_count": len(entries),
            "selected_count": len(selected),
            "candidates": [
                {
                    "id": e["signature"][:12],
                    "bm25_rank": fused_map[e["id"]].bm25_rank if e["id"] in fused_map else None,
                    "vector_rank": fused_map[e["id"]].vector_rank if e["id"] in fused_map else None,
                    "rrf": round(fused_map[e["id"]].rrf_score, 6) if e["id"] in fused_map else 0.0,
                    "vector": round(fused_map[e["id"]].vector_score, 4)
                    if e["id"] in fused_map
                    else 0.0,
                    "rerank": None,
                    "selected": e in selected,
                }
                for e in entries
            ],
        }
    )
    return [e["support"] for e in selected]


async def select_async(
    timeline, query, vector, model, trace, *, previous=None, now=None, reranker=None
):
    """Full Line 2 selection: BM25+Vector Top-20 -> RRF Top-15 -> optional Cross-Encoder over titles+conclusion+quotes -> Top-2."""
    valid, titles, _sources = _prepare_live_insights(
        timeline, vector, model, trace, previous=previous, now=now
    )
    if not valid:
        return []
    entries, fused_map = _select_dual_rrf(timeline, query, vector, valid, titles, previous=previous)
    if not entries:
        return []
    if previous is not None:
        return [e["support"] for e in entries[:2]]

    mode = "standard"
    degraded = None
    rerank_scores: dict[int, float] = {}
    selected = entries[:2]

    if reranker is not None:
        docs = [
            f"关联对象：{'、'.join(e['titles'])} | 归纳：{e['conclusion']} | 引文：{'；'.join(e['quotes'])}"
            for e in entries
        ]
        scored, err = await reranker.score_safe(
            query, docs, top_n=len(docs), stage="rerank:insights"
        )
        if scored is not None:
            mode = "enhanced"
            for r in scored:
                rerank_scores[entries[r.index]["id"]] = r.score
            passed = [e for e in entries if rerank_scores.get(e["id"], 0.0) >= 0.35]
            passed.sort(
                key=lambda e: (
                    -rerank_scores.get(e["id"], 0.0),
                    -(fused_map[e["id"]].rrf_score if e["id"] in fused_map else 0.0),
                )
            )
            selected = passed[:2]
        else:
            degraded = err or "rerank_error"

    inspector.record(
        {
            "stage": "retrieval",
            "lane": "insights",
            "mode": mode,
            "degraded": degraded,
            "fused_count": len(entries),
            "selected_count": len(selected),
            "candidates": [
                {
                    "id": e["signature"][:12],
                    "bm25_rank": fused_map[e["id"]].bm25_rank if e["id"] in fused_map else None,
                    "vector_rank": fused_map[e["id"]].vector_rank if e["id"] in fused_map else None,
                    "rrf": round(fused_map[e["id"]].rrf_score, 6) if e["id"] in fused_map else 0.0,
                    "vector": round(fused_map[e["id"]].vector_score, 4)
                    if e["id"] in fused_map
                    else 0.0,
                    "rerank": round(rerank_scores[e["id"]], 4)
                    if e["id"] in rerank_scores
                    else None,
                    "selected": e in selected,
                }
                for e in entries
            ],
        }
    )
    return [e["support"] for e in selected]
