"""Stage compatible vectors across active facts, completed turns and unblocked note chunks."""

import time
from collections import defaultdict

import numpy as np

from assistant import AssistantError
from assistant.database.session import async_session, lock, session, touch
from assistant.memory import dao
from assistant.memory.dto import BackfillItem
from assistant.memory.visibility import blocked_objects, visibility
from assistant.retrieval import dao as indexes
from assistant.retrieval.projections import ensure_note_chunks, text_version, turn_payload
from assistant.retrieval.ranking import vec_pack, vec_unpack

_DOMAINS = {
    "memory": ("memory", "facts_vec"),
    "history": ("checkpoints", "web_turn_vec"),
    "notes": ("tools", "note_chunks_vec"),
}


def _eligible(db, root, lane):
    if lane == "notes":
        ensure_note_chunks(db)
        blocked = blocked_objects(root, db, "notes")
        return [
            BackfillItem(
                cid, str(nid), (f"{title}\n{content}" if content else title)[:2000], version
            )
            for cid, nid, content, version, title in indexes.chunks_and_titles(db)
            if nid not in blocked
        ]

    red = visibility(db)
    revoked = dao.revoked_sources(db) | red["redacted_turns"] | red["pending_turns"]
    if lane == "memory":
        facts = dao.active_facts(db, time.time())
        return [
            BackfillItem(
                fid,
                r["source"],
                f"{r['key']} {r['scope']} {r['value']}",
                text_version(r["key"], r["scope"], r["value"]),
            )
            for fid, r in reversed(facts.items())
            if r["source"] not in revoked
        ]

    tools = defaultdict(list)
    for src, role, content, _ in dao.history_messages(db):
        if role == "tool" and content:
            tools[src].append(content)
    turns = []
    for r in dao.history_turns(db):
        source = r["source"]
        if source not in revoked:
            payload = turn_payload(r["request"], r["reply"], r["presentation"], tools[source])
            if payload:
                turns.append(BackfillItem(r["seq"], source, payload[:2400], text_version(payload)))
    return turns


def _active_space(db, domain, model, dim):
    return indexes.get_meta(db, domain, "active_model") == model and indexes.get_meta(
        db, domain, "active_dim"
    ) == str(dim)


def backfill_status(root, model_id, dim):
    """Report progress without generating embeddings or transferring source data."""
    domains = {}
    with session(root) as db:
        for lane, (domain, table) in _DOMAINS.items():
            records = _eligible(db, root, lane)
            versions = {
                (rid, ver) for rid, ver, _ in indexes.staged_versions(db, table, model_id, dim)
            }
            done = sum((r.id, r.version) in versions for r in records)
            ready = done == len(records)
            if lane == "memory" and records:
                ready = ready and _active_space(db, domain, model_id, dim)
            domains[lane] = {"total": len(records), "done": done, "ready": ready}
    total = sum(d["total"] for d in domains.values())
    done = sum(d["done"] for d in domains.values())
    return {
        "model": model_id,
        "dim": dim,
        "total": total,
        "done": done,
        "pending": total - done,
        "ready": all(d["ready"] for d in domains.values()),
        "domains": domains,
    }


def _validate_vectors(vectors, expected_count, expected_dim):
    if vectors.ndim != 2 or vectors.shape[0] != expected_count:
        raise AssistantError("补建向量返回数量与输入不一致")
    dim = int(vectors.shape[1])
    if expected_dim is not None and dim != expected_dim:
        raise AssistantError(f"补建向量维度不匹配（期望 {expected_dim}，实际 {dim}）")
    norms = np.linalg.norm(vectors, axis=1)
    if not np.isfinite(vectors).all() or (norms <= 0).any():
        raise AssistantError("补建向量存在无效值或零范数")
    return dim


def _next_batch(db, root, lane, model, dim, batch_size, embedded):
    domain, table = _DOMAINS[lane]
    lock(db, "memory")
    records = _eligible(db, root, lane)
    staged = indexes.staged_versions(db, table, model, dim)
    if dim is None and staged:
        dim = staged[0].dim
    versions = {(rid, ver) for rid, ver, width in staged if width == dim}
    batch = [r for r in records if (r.id, r.version) not in versions][:batch_size]
    if batch:
        return batch, False
    # No remote calls take place while switching pointers and active fact payloads.
    if not dim or (_active_space(db, domain, model, dim) and not embedded):
        return [], False
    if lane == "memory" and records:
        vectors = indexes.vector_map(db, table, model, dim, [r.id for r in records])
        for row in records:
            dao.update_fact_embedding(db, row.id, model, vectors[row.id].tobytes())
    indexes.set_space(db, domain, model, dim)
    touch(db, domain)
    return [], True


def _commit_batch(db, root, lane, model, batch, vectors):
    lock(db, "memory")
    # A source can change, expire or be revoked while the model is running.
    current = {r.id: r for r in _eligible(db, root, lane)}
    embedded = 0
    for record, vector in zip(batch, vectors, strict=True):
        if record != current.get(record.id):
            continue
        normalized = vec_unpack(vec_pack(vector))
        if lane == "memory":
            indexes.store_fact_vector(db, record.id, model, normalized, record.version)
        elif lane == "history":
            indexes.store_turn_vector(
                db, record.id, record.source, model, normalized, record.version, staging=True
            )
        elif not indexes.store_note_vector(
            db, record.id, model, normalized, record.version, staging=True
        ):
            continue
        embedded += 1
    if embedded:
        touch(db, _DOMAINS[lane][0])
    return embedded


async def backfill_account(root, client, *, expected_dim=None, batch_size=8, should_pause=None):
    """Complete one lane at a time. A paused batch retains its staged vectors."""
    if batch_size <= 0:
        raise ValueError("补建批次大小必须大于零")
    result = {name: {"embedded": 0, "paused": True} for name in _DOMAINS}
    result["memory"]["switched"] = False
    result["paused"] = True
    for lane in _DOMAINS:
        dim = expected_dim
        while True:
            if should_pause and should_pause():
                return result
            async with async_session(root) as db:
                batch, switched = await db.run_sync(
                    _next_batch,
                    root,
                    lane,
                    client.identity,
                    dim,
                    batch_size,
                    result[lane]["embedded"],
                )
            if not batch:
                result[lane]["paused"] = False
                if lane == "memory":
                    result[lane]["switched"] = switched
                break
            # A batch may have waited on the account lock while authorization changed.
            if should_pause and should_pause():
                return result
            vectors = await client.embed([r.text for r in batch])
            dim = _validate_vectors(vectors, len(batch), dim)
            async with async_session(root) as db:
                result[lane]["embedded"] += await db.run_sync(
                    _commit_batch, root, lane, client.identity, batch, vectors
                )
    result["paused"] = False
    return result
