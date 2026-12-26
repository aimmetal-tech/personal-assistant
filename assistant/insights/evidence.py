"""Read a profile's current, attributable evidence without opening a writer.

Line 6: Removes manual NOISE list, filters persisted redacted/pending tombstones, and builds
a 3-way purified evidence graph (structured event_id + cross-origin vector kNN + cross-origin BM25).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from assistant.database.session import session
from assistant.insights import dao
from assistant.memory.dao import object_rows
from assistant.memory.visibility import version, visibility
from assistant.retrieval.bm25 import Corpus
from assistant.retrieval.lexical import tokenize
from assistant.retrieval.projections import account_lexicon
from assistant.retrieval.ranking import bm25_search

BEIJING = timezone(timedelta(hours=8))


@dataclass(frozen=True)
class Evidence:
    key: str
    origin: str
    revision: str
    text: str
    label: str
    until: float | None = None
    event: int | None = None

    def words(self):
        return keywords(self.text)


def keywords(text: str, lexicon=None) -> set[str]:
    """Clean lexical keywords via pure-Python Chinese tokenizer (no manual NOISE stopword table)."""
    return {t for t in tokenize(text, lexicon=lexicon) if len(t) >= 2 and not t.isdecimal()}


def _course_codes(text: str) -> set[str]:
    """Extract only alphanumeric/suffixed course or code discriminators (e.g. CS4417, 微积分A)."""
    import re

    codes: set[str] = set()
    for m in re.finditer(
        r"(?<![A-Za-z0-9])(?:[A-Za-z]{1,6}[0-9]{2,6}|[一-鿿]{2,8}[A-Za-z](?![A-Za-z])|[一-鿿]{2,8}[0-9]{1,2}(?![0-9]))",
        text,
    ):
        codes.add(m.group(0).lower())
    return codes


def _conflicting_entities(left: Evidence, right: Evidence, lex: set[str]) -> bool:
    """Detect adjacent distinct courses/codes (e.g. 微积分A vs 微积分B, CS4417 vs CS4418)."""
    left_ids = _course_codes(left.text)
    right_ids = _course_codes(right.text)
    if left_ids and right_ids and not (left_ids & right_ids):
        for a in left_ids:
            for b in right_ids:
                if len(a) >= 3 and len(b) >= 3 and a[:-1] == b[:-1] and a[-1] != b[-1]:
                    return True
                if (
                    len(a) >= 4
                    and len(b) >= 4
                    and a[:2] == b[:2]
                    and a != b
                    and a.isascii()
                    and b.isascii()
                ):
                    return True
    return False


def connected(left: Evidence, right: Evidence) -> bool:
    """Pairwise compatibility check using structured event_id or lexical overlap without NOISE list."""
    if left.origin == right.origin:
        return False
    if left.event is not None and left.event == right.event:
        return True
    if _conflicting_entities(left, right, set()):
        return False
    # Exclude generic structural prefixes from matching unrelated labels (e.g. "待办", "笔记", "日程", "尚未", "完成")
    struct_words = {
        "待办",
        "笔记",
        "日程",
        "偏好",
        "对话",
        "记录",
        "日期",
        "尚未",
        "完成",
        "分钟",
        "通用",
    }
    lw = keywords(left.text) - struct_words
    rw = keywords(right.text) - struct_words
    return bool(lw & rw)


def _object_redacted(redactions: dict, obj_id: str, rev: str) -> bool:
    for bucket in ("redacted_objects", "pending_objects"):
        vers = redactions[bucket].get(obj_id)
        if vers and ("" in vers or rev in vers):
            return True
    return False


def build_evidence_graph(
    sources: dict[str, Evidence],
    *,
    vectors: dict[str, np.ndarray] | None = None,
    root: Path | None = None,
    vector_threshold: float = 0.55,
    knn: int = 6,
) -> dict[str, set[str]]:
    """Build purified evidence graph synchronously (structured event_id + cross-origin vector kNN + BM25)."""
    graph: dict[str, set[str]] = {k: set() for k in sources}
    keys = list(sources)
    if len(keys) < 2:
        return graph

    lex = account_lexicon(root)
    strong_edges: set[tuple[str, str]] = set()
    candidate_edges: set[tuple[str, str]] = set()

    def add_pair(u: str, v: str, *, strong: bool = False):
        if u == v or sources[u].origin == sources[v].origin:
            return
        pair = (u, v) if u < v else (v, u)
        if strong:
            strong_edges.add(pair)
        else:
            candidate_edges.add(pair)

    # 1. Structured event_id strong edges
    by_event: dict[int, list[str]] = {}
    for k, ev in sources.items():
        if ev.event is not None:
            by_event.setdefault(ev.event, []).append(k)
    for group in by_event.values():
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                add_pair(group[i], group[j], strong=True)

    # 2. Cross-origin Vector kNN edges (connects semantically related sources even with 0 shared terms!)
    if vectors:
        valid_keys = [k for k in keys if k in vectors and np.isfinite(vectors[k]).all()]
        if len(valid_keys) >= 2:
            mat = np.stack([vectors[k] for k in valid_keys]).astype(np.float32)
            norms = np.linalg.norm(mat, axis=1, keepdims=True)
            norms[norms == 0] = 1.0
            mat = mat / norms
            sims = mat @ mat.T
            for i, u in enumerate(valid_keys):
                order = np.argsort(-sims[i], kind="stable")
                added = 0
                for j in order:
                    v = valid_keys[int(j)]
                    if sources[u].origin == sources[v].origin:
                        continue
                    sim = float(sims[i, int(j)])
                    if sim < vector_threshold:
                        break
                    add_pair(u, v)
                    added += 1
                    if added >= knn:
                        break

    # 3. Cross-origin BM25 edges (using FTS5 IDF weighting — NO manual NOISE list!)
    # Strip boilerplate label prefixes so "待办「...」尚未完成" doesn't link every todo to every todo.
    def _bm25_body(ev: Evidence) -> str:
        text = ev.text
        for boilerplate in ("尚未完成", "记录日期"):
            text = text.replace(boilerplate, "")
        for prefix in ("待办", "笔记", "日程", "偏好", "对话"):
            text = text.replace(prefix, "")
        return text

    documents = {}
    id_to_key = {i: k for i, k in enumerate(keys, 1)}
    doc_tokens: dict[str, set[str]] = {}
    df: Counter[str] = Counter()
    for rid, k in id_to_key.items():
        toks = [
            t
            for t in tokenize(_bm25_body(sources[k]), lexicon=lex)
            if len(t) >= 2 and not t.isdecimal()
        ]
        doc_tokens[k] = set(toks)
        df.update(doc_tokens[k])
        documents[rid] = " ".join(toks)
    mem_db = Corpus.from_texts(documents)

    for rid, u in id_to_key.items():
        q_body = _bm25_body(sources[u])
        hits = bm25_search(mem_db, fts_table="ev_fts", query=q_body, limit=knn * 2 + 2, lexicon=lex)
        added = 0
        for other_rid, _score in hits:
            v = id_to_key[other_rid]
            if sources[u].origin == sources[v].origin:
                continue
            shared = doc_tokens[u] & doc_tokens[v]
            if not shared:
                continue
            add_pair(u, v)
            added += 1
            if added >= knn:
                break

    # 4. Purify edges: keep all strong edges; prune conflicting adjacent entities from candidate edges.
    for u, v in strong_edges:
        graph[u].add(v)
        graph[v].add(u)
    for u, v in candidate_edges:
        if (u, v) in strong_edges:
            continue
        if _conflicting_entities(sources[u], sources[v], lex):
            continue
        graph[u].add(v)
        graph[v].add(u)
    return graph


async def build_evidence_graph_async(
    sources: dict[str, Evidence],
    *,
    vectors: dict[str, np.ndarray] | None = None,
    reranker=None,
    root: Path | None = None,
    vector_threshold: float = 0.55,
    rerank_threshold: float = 0.45,
    knn: int = 6,
) -> dict[str, set[str]]:
    """Build purified evidence graph with optional Cross-Encoder semantic edge verification."""
    graph = build_evidence_graph(
        sources, vectors=vectors, root=root, vector_threshold=vector_threshold, knn=knn
    )
    if reranker is None:
        return graph

    # Verify non-structured edges via Cross-Encoder reranker (structured event_id edges stay unconditional).
    strong_edges: set[tuple[str, str]] = set()
    to_check: list[tuple[str, str]] = []
    for u, neighbors in graph.items():
        for v in neighbors:
            if u < v:
                if sources[u].event is not None and sources[u].event == sources[v].event:
                    strong_edges.add((u, v))
                else:
                    to_check.append((u, v))
    if not to_check:
        return graph

    # Group candidate edges by anchor u to minimize reranker calls.
    by_anchor: dict[str, list[str]] = {}
    for u, v in to_check:
        by_anchor.setdefault(u, []).append(v)

    pruned: set[tuple[str, str]] = set()
    for u, vs in by_anchor.items():
        scored, err = await reranker.score_safe(
            sources[u].text,
            [sources[v].text for v in vs],
            top_n=len(vs),
            stage="rerank:dreams_edge",
        )
        if scored is None or err is not None:
            # Graceful fallback: retain standard-mode purified edges on reranker outage.
            continue
        score_map = {vs[r.index]: r.score for r in scored}
        for v in vs:
            if score_map.get(v, 0.0) < rerank_threshold:
                pruned.add((u, v))

    if pruned:
        for u, v in pruned:
            graph[u].discard(v)
            graph[v].discard(u)
    return graph


def snapshot(root, now, *, titles=None):
    with session(root) as db:
        return _snapshot(db, now, titles)


def _snapshot(db, now, titles):
    result = {}
    redactions = visibility(db)
    blocked_turns = redactions["redacted_turns"] | redactions["pending_turns"]

    def put(e):
        if e.until is None or now < e.until:
            if len(e.text) <= 700:
                result[e.key] = e
            else:
                for offset in range(0, len(e.text), 700):
                    part = replace(e, key=f"{e.key}/{offset}", text=e.text[offset : offset + 700])
                    result[part.key] = part

    origins, deadlines, expiry, facts = dao.fact_sources(db)
    keys = set()
    for r in facts:
        key = r["key"], r["scope"]
        if key in keys or (r["id"] in expiry and expiry[r["id"]] <= now):
            continue
        keys.add(key)
        # A newly learned explicit value has its own independent evidence.
        text, until = " ".join((r["key"], r["scope"], r["value"])), expiry.get(r["id"])
        if text and r["source"] not in blocked_turns:
            put(
                Evidence(
                    f"fact:{r['id']}",
                    r["source"],
                    version(dict(r)),
                    text,
                    "偏好「" + r["key"] + "」",
                    until,
                )
            )
    for r in dao.exchanges(db):
        raw = r["request"]
        if r["source"] in origins or r["source"] in blocked_turns or not raw:
            continue
        text, until = f"记录日期 {r['day']}。{raw}", deadlines.get(r["source"])
        if text and r["source"] not in blocked_turns:
            put(
                Evidence(
                    f"web:{r['seq']}",
                    r["source"],
                    version(dict(r)),
                    text,
                    r["day"] + " 对话",
                    until,
                )
            )
    for r in object_rows(db, "events"):
        key = f"events:{r['id']}"
        rev = version(dict(r))
        if titles is not None:
            titles[key] = r["title"]
        if _object_redacted(redactions, key, rev):
            continue
        start = datetime.fromisoformat(r["day"] + "T" + r["start"]).replace(tzinfo=BEIJING)
        label = f"{r['day']} 日程「{r['title']}」"
        put(
            Evidence(
                key,
                key,
                rev,
                f"{label} {r['start']}，{r['minutes']} 分钟",
                label,
                (start + timedelta(minutes=r["minutes"])).timestamp(),
                r["id"],
            )
        )
    for r in object_rows(db, "todos"):
        key = f"todos:{r['id']}"
        rev = version(dict(r))
        if titles is not None:
            titles[key] = r["title"]
        if r["done"] or _object_redacted(redactions, key, rev):
            continue
        label = f"待办「{r['title']}」"
        put(Evidence(key, key, rev, f"{label} 尚未完成", label, event=r["event_id"]))
    for r in object_rows(db, "notes"):
        origin = f"notes:{r['id']}"
        rev = version(dict(r))
        if titles is not None:
            titles[origin] = r["title"]
        if _object_redacted(redactions, origin, rev):
            continue
        label = f"笔记「{r['title']}」"
        for offset in range(0, len(r["body"]), 450):
            text, until = label + " " + r["body"][offset : offset + 450], None
            if text:
                put(Evidence(f"{origin}:{offset}", origin, rev, text, label, until))
    return result
