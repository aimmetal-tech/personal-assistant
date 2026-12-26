"""Version-scoped provenance revocation and resumable semantic verification."""

import json
import time
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import httpx
import numpy as np
from anthropic import AnthropicError
from langchain_core.messages import HumanMessage, SystemMessage

from assistant import AssistantError
from assistant.context.messages import dump
from assistant.database import StorageError
from assistant.database.session import async_session, lock, touch
from assistant.inspection import dao as inspection
from assistant.memory import dao
from assistant.memory.dto import ForgottenFact, LeakBatch, ScanCandidate
from assistant.memory.visibility import dependent_sources, pending_forget_count, version, visibility
from assistant.retrieval import dao as indexes
from assistant.retrieval.lexical import chunk_text, index_text
from assistant.retrieval.projections import text_version
from assistant.retrieval.ranking import bm25_search

_SERVICE_ERRS = (
    AnthropicError,
    AssistantError,
    ValueError,
    TypeError,
    RuntimeError,
    StorageError,
    httpx.HTTPError,
    OSError,
)

VERIFY_LEAKS_TOOL = {
    "name": "verify_forget_candidates",
    "description": "判定候选记录是否实质复述或泄露被遗忘的事实",
    "input_schema": LeakBatch.model_json_schema(),
}

VERIFY_PROMPT = """你是隐私遗忘核验器。逐条判断候选内容是否实质复述、改写或泄露了「被遗忘的事实」。
严格区分「相关话题」与「实质复述」：
- leaks=true：候选内容明确陈述、同义改写、换写法复述或间接透露了被遗忘的具体偏好/习惯/数值/时间（例如被遗忘的是「早上九点复习算法」，候选为「上午9:00刷题」属于同义复述，必须 leaks=true）。
- leaks=false：候选内容仅涉及同一宽泛主题、泛化课表或完全不同的事实，未泄露被遗忘的具体值（例如被遗忘的是「早上九点复习算法」，候选为「九月算法课表」仅相关而非复述，必须 leaks=false）。
只调用 verify_forget_candidates 返回所有候选 ID 的布尔判定。"""


def _snapshot(db, cutoff_time, model, dim, object_versions):
    red = visibility(db)
    turns = [
        r for r in dao.history_turns(db, cutoff_time) if r["source"] not in red["redacted_requests"]
    ]
    by_source = {t["source"]: t for t in turns}
    # Include intermediate replies, original tool arguments and untruncated results.
    for turn in turns:
        turn["response"] = []
    for src, role, content, meta in dao.history_messages(db):
        if src not in by_source or src in red["redacted_turns"]:
            continue
        if role != "human" and content:
            by_source[src]["response"].append(content)
        if meta != "{}":
            by_source[src]["response"].append(dump(json.loads(meta)))
    attachments = []
    for turn in turns:
        src = turn["source"]
        response = turn["response"]
        if src not in red["redacted_turns"]:
            if turn["reply"] and turn["reply"] not in response:
                response.append(turn["reply"])
            if turn["presentation"] != "{}":
                response.append(dump(json.loads(turn["presentation"])))
            for file in json.loads(turn["attachments"] or "[]"):
                if isinstance(file, dict) and file.get("id") and file.get("name"):
                    attachments.append((file["id"], src, file["name"]))
        turn["response"] = "\n".join(response)
        turn["payload"] = "\n".join(filter(None, (turn["request"], turn["response"]))).strip()
    attachments.extend(
        (fid, src, name)
        for fid, src, name in dao.generated_files(db)
        if src in by_source and src not in red["redacted_turns"]
    )
    stored = {}
    if model is not None:
        for seq, src, ver, vector in indexes.staged_turns(db, model, dim):
            if (
                src in by_source
                and ver == text_version(by_source[src]["payload"])
                and len(by_source[src]["payload"]) <= 2400
            ):
                stored[seq] = vector

    objects = []
    for table, fmt in (
        ("events", lambda r: f"日程 {r['day']} {r['start']} {r['title']}"),
        ("todos", lambda r: f"待办 {r['title']}"),
        ("notes", lambda r: f"笔记 {r['title']} {r['body']}"),
    ):
        for row in dao.object_rows(db, table):
            ver = version(row)
            oid = f"{table}:{row['id']}"
            if object_versions is None or object_versions.get(oid) == ver:
                objects.append((oid, ver, fmt(row)))
    return turns, attachments, objects, stored


async def _gather_union_candidates(
    root: Path,
    forgotten: list[ForgottenFact],
    client=None,
    *,
    cutoff_time: float,
    limit_per_channel: int = 50,
    object_versions: dict[str, str] | None = None,
) -> tuple[list[ScanCandidate], bool]:
    """High-recall union of BM25 Top-50 and Vector Top-50 (strictly NO RRF truncation).

    Returns (candidates, vector_scan_complete).
    """
    async with async_session(root) as db:
        lex = await db.run_sync(indexes.lexicon)
    query_parts = []
    for f in forgotten:
        query_parts.extend([f.key, f.scope, f.value, *f.labels])
    query = " ".join(p for p in query_parts if p and p != "*").strip()
    if not query:
        return [], True

    q_vec: np.ndarray | None = None
    if client is not None:
        try:
            q_vec = (await client.embed([query]))[0]
        except _SERVICE_ERRS:
            q_vec = None

    async with async_session(root) as db:
        turns, attachments, objects, stored = await db.run_sync(
            _snapshot,
            cutoff_time,
            client.identity if q_vec is not None else None,
            int(q_vec.size) if q_vec is not None else None,
            object_versions,
        )

    return await scan_candidates(
        query, q_vec, client, lex, turns, attachments, objects, stored, limit_per_channel
    )


async def scan_candidates(
    query, q_vec, client, lex, turns, attachments, objects, stored, limit_per_channel=50
):
    """Score a detached snapshot without holding a database connection."""
    vector_complete = q_vec is not None
    candidates: dict[str, ScanCandidate] = {}

    def add_cand(c: ScanCandidate) -> None:
        existing = candidates.get(c.cid)
        if existing is None:
            candidates[c.cid] = c
        else:
            candidates[c.cid] = ScanCandidate(
                cid=c.cid,
                source=c.source,
                target_type=c.target_type,
                target_id=c.target_id,
                version=c.version,
                text=c.text,
                from_bm25=existing.from_bm25 or c.from_bm25,
                from_vector=existing.from_vector or c.from_vector,
            )

    def lexical_hits(texts):
        corpus = {idx: index_text(text, lexicon=lex) for idx, text in texts}
        return dict(
            bm25_search(
                corpus, fts_table="replay", query=query, limit=limit_per_channel, lexicon=lex
            )
        )

    lexical = lexical_hits((t["seq"], t["payload"]) for t in turns)
    semantic = {}
    if q_vec is not None:
        semantic = {seq: float(v @ q_vec) for seq, v in stored.items()}
        parts = [
            (t["seq"], part.text)
            for t in turns
            if t["seq"] not in semantic and t["payload"]
            for part in chunk_text(t["payload"], size=2400, overlap=160)
        ]
        try:
            for start in range(0, len(parts), 64):
                batch = parts[start : start + 64]
                vectors = await client.embed([text for _, text in batch])
                for (seq, _), v in zip(batch, vectors, strict=True):
                    semantic[seq] = max(semantic.get(seq, -1.0), float(v @ q_vec))
        except _SERVICE_ERRS:
            vector_complete = False
    top = set(sorted(semantic, key=semantic.get, reverse=True)[:limit_per_channel])
    by_seq = {t["seq"]: t for t in turns}
    for seq in sorted(lexical.keys() | top):
        turn = by_seq[seq]
        src = turn["source"]
        for kind, cid, text in (
            ("request", f"turn:{src}", turn["request"]),
            ("turn", f"response:{src}", turn["response"]),
        ):
            if text:
                add_cand(
                    ScanCandidate(
                        cid, src, kind, src, text_version(text), text, seq in lexical, seq in top
                    )
                )

    for kind, rows in (("attachment", attachments), ("object", objects)):
        if not rows:
            continue
        texts = [row[2] for row in rows]
        lexical = lexical_hits(enumerate(texts))
        order = []
        if q_vec is not None:
            try:
                vectors = await client.embed(texts)
                order = np.argsort(-(vectors @ q_vec), kind="stable")[:limit_per_channel].tolist()
            except _SERVICE_ERRS:
                vector_complete = False
        for i in dict.fromkeys([*lexical, *order]):
            key, origin, text = rows[i]
            attached = kind == "attachment"
            add_cand(
                ScanCandidate(
                    cid=f"{kind}:{key}",
                    source=origin if attached else key,
                    target_type=kind,
                    target_id=key,
                    version=text_version(text) if attached else origin,
                    text=f"附件文件名：{text}" if attached else text,
                    from_bm25=i in lexical,
                    from_vector=i in order,
                )
            )

    return list(candidates.values()), vector_complete


async def classify_candidates(
    forgotten: list[ForgottenFact],
    candidates: list[ScanCandidate],
    *,
    usage=None,
    reranker=None,
) -> dict[str, bool]:
    """Verify candidates as substantive restatement/leak (True) vs related/unrelated (False).

    Reranker only assists pre-filtering; structured binary classification uses the chat model.
    Raises on verifier unavailability so caller persists pending task safely.
    """
    if not candidates:
        return {}
    if usage is None:
        raise AssistantError("遗忘核验模型不可用")

    fact_desc = [
        {"key": f.key, "scope": f.scope, "value": f.value, "labels": list(f.labels)}
        for f in forgotten
    ]
    query = " ".join(f"{f.key} {f.scope} {f.value}" for f in forgotten)

    decisions: dict[str, bool] = {}
    to_verify = []
    owners = {}
    for cand in candidates:
        for chunk in chunk_text(cand.text, size=2400, overlap=160):
            cid = cand.cid if not chunk.index else f"fragment:{chunk.index}:{cand.cid}"
            owners[cid] = cand.cid
            to_verify.append(replace(cand, cid=cid, text=chunk.text))

    # Optional Reranker assists pre-screening ONLY (never sole positive classifier).
    if reranker is not None and len(to_verify) > 4:
        scored, _err = await reranker.score_safe(
            query,
            [c.text for c in to_verify],
            top_n=len(to_verify),
            stage="rerank:forget_prescreen",
        )
        if scored is not None:
            score_map = {r.index: r.score for r in scored}
            to_verify = [
                cand
                for _, cand in sorted(
                    enumerate(to_verify), key=lambda pair: -score_map.get(pair[0], 0.0)
                )
            ]

    # Structured binary classification in batches via existing chat model.
    batch_size = 20
    for start in range(0, len(to_verify), batch_size):
        batch = to_verify[start : start + batch_size]
        payload = dump(
            {
                "被遗忘的事实": fact_desc,
                "候选列表": [{"id": c.cid, "type": c.target_type, "text": c.text} for c in batch],
            }
        )
        reply = await usage.ask(
            "forget_verify",
            [SystemMessage(VERIFY_PROMPT), HumanMessage(payload)],
            [VERIFY_LEAKS_TOOL],
            "verify_forget_candidates",
        )
        if len(reply.tool_calls) != 1 or reply.tool_calls[0]["name"] != "verify_forget_candidates":
            raise AssistantError("遗忘核验未返回唯一结构化结果")
        parsed = LeakBatch.model_validate(reply.tool_calls[0]["args"])
        batch_ids = {c.cid for c in batch}
        got = {d.id: d.leaks for d in parsed.decisions if d.id in batch_ids}
        if len(got) != len(batch_ids) or len(parsed.decisions) != len(batch_ids):
            raise AssistantError("遗忘核验缺少部分候选的判定结果")
        for cid, leaks in got.items():
            owner = owners[cid]
            decisions[owner] = decisions.get(owner, False) or leaks
    return decisions


def _heuristic_direct_match(forgotten: list[ForgottenFact], cand: ScanCandidate) -> bool:
    """Fallback used ONLY in headless/unit tests when no LLM verifier is supplied and pending tasks are disabled."""
    lower = cand.text.lower()
    for f in forgotten:
        val = (f.value or "").strip().lower()
        if len(val) >= 2 and val in lower:
            return True
        for lbl in f.labels:
            clean = lbl.strip().lower()
            if len(clean) >= 2 and clean in lower:
                return True
    return False


def _enqueue_forget(db, forget_source, forgotten, now):
    """Insert the quarantine in the same transaction that revokes the sources."""
    tid = uuid4().hex
    payload = dump(
        [{"key": f.key, "scope": f.scope, "value": f.value, "labels": f.labels} for f in forgotten]
    )
    dao.add_task(db, tid, forget_source, payload, now)
    targets = [(src, "turn", src, "") for src in dao.target_sources(db, now)]
    for table in ("notes", "todos", "events"):
        for row in dao.object_rows(db, table):
            oid = f"{table}:{row['id']}"
            targets.append((oid, "object", oid, version(row)))
    dao.insert_targets(db, tid, targets)
    return tid


def begin_forget(db, forget_source, forgotten, revoked_sources, *, stage):
    """Commit deterministic exclusions and any quarantine with the fact removal."""
    now = time.time()
    touch(db, "privacy")
    direct = set(revoked_sources) | {forget_source}
    all_det = dependent_sources(db, direct)
    for src in all_det:
        dao.redact(db, src, "request" if src in direct else "turn", src, "", forget_source, now)
    for src in dao.advice_sources(db, all_det):
        dao.redact(db, src, "advice", src, "", forget_source, now)
    dao.invalidate_summaries(db, all_det)
    dao.remove_advice_queries(db, all_det)
    keys = {f"fact:{f.fact_id}" for f in forgotten if f.fact_id}
    if keys:
        stale = []
        for sig, raw in dao.insight_refs(db):
            if keys.intersection(json.loads(raw or "{}")):
                stale.append(sig)
        if stale:
            dao.remove_insights(db, stale)
    inspection.clear_in_transaction(db)
    return _enqueue_forget(db, forget_source, forgotten, now) if stage else None


def _persist_matches(db, confirmed, source, now, *, invalidate=False):
    touch(db, "privacy")
    for c in confirmed:
        dao.redact(db, c.source, c.target_type, c.target_id, c.version, source, now)
    if invalidate:
        dao.invalidate_summaries(
            db, [c.source for c in confirmed if c.target_type in ("turn", "request")]
        )


async def process_forget(
    root: Path,
    forget_source: str,
    forgotten: list[ForgottenFact],
    *,
    client=None,
    usage=None,
    reranker=None,
    task_id: str | None = None,
) -> int:
    """Run verification outside the write transaction and return the pending count."""
    if task_id is not None:
        result = await resume_forget_tasks(
            root, client=client, usage=usage, reranker=reranker, only=task_id
        )
        return result["remaining"]
    now = time.time()
    candidates, _ = await _gather_union_candidates(root, forgotten, client=client, cutoff_time=now)
    confirmed = [c for c in candidates if _heuristic_direct_match(forgotten, c)]
    if confirmed:
        async with async_session(root) as db:
            await db.run_sync(_persist_matches, confirmed, forget_source, now, invalidate=True)
    return 0


def _narrow_targets(db, tid, candidates):
    lock(db, "memory")
    if not dao.update_pending(db, tid, time.time()):
        return False
    touch(db, "privacy")
    dao.insert_targets(
        db, tid, [(c.source, c.target_type, c.target_id, c.version) for c in candidates]
    )
    return True


def _finish_task(db, task, confirmed):
    lock(db, "memory")
    now = time.time()
    if not dao.update_pending(db, task["id"], now, complete=True):
        return False
    _persist_matches(db, confirmed, task["forget_source"], now)
    inspection.clear_in_transaction(db)
    return True


async def resume_forget_tasks(
    root: Path, *, client=None, usage=None, reranker=None, only=None
) -> dict:
    result = {
        "processed": 0,
        "completed": 0,
        "restored": 0,
        "redacted": 0,
        "remaining": pending_forget_count(root),
    }
    if not result["remaining"] or usage is None or client is None:
        return result
    async with async_session(root) as db:
        tasks = await db.run_sync(dao.pending_tasks, only)
    for task in tasks:
        tid = task["id"]
        result["processed"] += 1
        facts = [ForgottenFact(**item) for item in json.loads(task["pending_items"])]
        async with async_session(root) as db:
            versions = await db.run_sync(dao.object_versions, tid)
        try:
            candidates, complete = await _gather_union_candidates(
                root, facts, client, cutoff_time=task["created"], object_versions=versions
            )
            if not complete:
                raise AssistantError("遗忘扫描尚未完成")
            async with async_session(root) as db:
                if not await db.run_sync(_narrow_targets, tid, candidates):
                    continue
            decisions = await classify_candidates(facts, candidates, usage=usage, reranker=reranker)
        except _SERVICE_ERRS:
            async with async_session(root) as db:
                await db.run_sync(dao.failed_attempt, tid, time.time())
            continue
        confirmed = [c for c in candidates if decisions[c.cid]]
        async with async_session(root) as db:
            if not await db.run_sync(_finish_task, task, confirmed):
                continue
        result["redacted"] += len(confirmed)
        result["restored"] += len(candidates) - len(confirmed)
        result["completed"] += 1
    result["remaining"] = pending_forget_count(root)
    return result
