"""Lossless local migrations, per-account lexicons, space switching, and resumable background backfill."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import numpy as np

from assistant import AssistantError
from assistant.retrieval.indexing import (
    account_lexicon,
    get_meta,
    migrate_checkpoints_db,
    migrate_memory_db,
    migrate_tools_db,
    set_meta,
    sync_vec_rows,
    table_exists,
    text_version,
    turn_index_payload,
    upsert_vec_row,
)
from assistant.retrieval.ranking import ensure_vec_table, vec_pack


def _revoked_and_redacted(root: Path) -> tuple[set[str], set[str]]:
    cp = root / "checkpoints.sqlite"
    if cp.exists():
        with closing(sqlite3.connect(cp)) as db:
            if table_exists(db, "web_turns") and (
                not table_exists(db, "web_migrations")
                or not db.execute(
                    "SELECT 1 FROM web_migrations WHERE name='legacy_exclusions_v1'"
                ).fetchone()
            ):
                from assistant.checkpoints.database import open_checkpoints

                open_checkpoints(root).close()
    revoked: set[str] = set()
    redacted: set[str] = set()
    mem = root / "memory.sqlite"
    if mem.exists():
        with closing(sqlite3.connect(mem)) as db:
            if table_exists(db, "processed"):
                revoked = {r[0] for r in db.execute("SELECT source FROM processed WHERE revoked=1")}
    from assistant.forgetting import load_redactions

    red = load_redactions(root)
    redacted = red["redacted_turns"] | red["pending_turns"]
    return revoked | redacted, redacted


def blocked_objects(
    root: Path, db: sqlite3.Connection, table: str, *, pending_only=False
) -> set[int]:
    from assistant.forgetting import load_redactions

    red = load_redactions(root)
    blocked = set()
    for bucket in ["pending_objects"] if pending_only else ["pending_objects", "redacted_objects"]:
        for key, versions in red[bucket].items():
            if not key.startswith(table + ":"):
                continue
            oid = int(key.split(":")[1])
            row = db.execute(f"SELECT * FROM {table} WHERE id=?", (oid,)).fetchone()
            if (
                row
                and hashlib.sha256(
                    json.dumps(dict(row), sort_keys=True, ensure_ascii=False).encode()
                ).hexdigest()
                in versions
            ):
                blocked.add(oid)
    return blocked


def backfill_status(root: Path, model_id: str, dim: int) -> dict:
    """Migrate local schemas if needed and count progress without network access."""
    domains = {}
    revoked, redacted = _revoked_and_redacted(root)
    now = time.time()

    # 1. memory
    mem = root / "memory.sqlite"
    mem_total = mem_done = 0
    space_ready = True
    if mem.exists():
        with closing(sqlite3.connect(mem)) as db:
            db.row_factory = sqlite3.Row
            migrate_memory_db(db)
            if table_exists(db, "facts"):
                active_ids = [
                    r["id"]
                    for r in db.execute(
                        "SELECT id, source FROM facts WHERE id IN ("
                        "SELECT MAX(id) FROM facts WHERE id NOT IN "
                        "(SELECT fact_id FROM expiry WHERE until<=?) GROUP BY key, scope)",
                        (now,),
                    )
                    if r["source"] not in revoked
                ]
                mem_total = len(active_ids)
                if active_ids:
                    done_ids = {
                        r[0]
                        for r in db.execute(
                            "SELECT fact_id FROM fact_vectors WHERE model=? AND dim=?",
                            (model_id, dim),
                        )
                    }
                    mem_done = sum(1 for fid in active_ids if fid in done_ids)
                    space_ready = (
                        get_meta(db, "active_model") == model_id
                        and get_meta(db, "active_dim") == str(dim)
                        and mem_done == mem_total
                    )
    domains["memory"] = {"total": mem_total, "done": mem_done, "ready": space_ready}

    # 2. history
    cp = root / "checkpoints.sqlite"
    hist_total = hist_done = 0
    if cp.exists():
        with closing(sqlite3.connect(cp)) as db:
            db.row_factory = sqlite3.Row
            if table_exists(db, "web_turns"):
                migrate_checkpoints_db(db)
                turns = [
                    r["source"]
                    for r in db.execute("SELECT source FROM web_turns WHERE status='done'")
                    if r["source"] not in revoked and r["source"] not in redacted
                ]
                hist_total = len(turns)
                if turns:
                    done_sources = {
                        r[0]
                        for r in db.execute(
                            "SELECT source FROM web_turn_vectors WHERE model=? AND dim=?",
                            (model_id, dim),
                        )
                    }
                    hist_done = sum(1 for s in turns if s in done_sources)
    domains["history"] = {"total": hist_total, "done": hist_done, "ready": hist_done == hist_total}

    # 3. notes
    tools = root / "tools.sqlite"
    notes_total = notes_done = 0
    if tools.exists():
        with closing(sqlite3.connect(tools)) as db:
            db.row_factory = sqlite3.Row
            if table_exists(db, "notes"):
                migrate_tools_db(db)
                blocked = blocked_objects(root, db, "notes")
                chunks = [
                    r[0]
                    for r in db.execute("SELECT id,note_id FROM note_chunks")
                    if r[1] not in blocked
                ]
                notes_total = len(chunks)
                if chunks:
                    done_chunks = {
                        r[0]
                        for r in db.execute(
                            "SELECT chunk_id FROM note_chunk_vectors WHERE model=? AND dim=?",
                            (model_id, dim),
                        )
                    }
                    notes_done = sum(1 for cid in chunks if cid in done_chunks)
    domains["notes"] = {
        "total": notes_total,
        "done": notes_done,
        "ready": notes_done == notes_total,
    }

    total = mem_total + hist_total + notes_total
    done = mem_done + hist_done + notes_done
    return {
        "model": model_id,
        "dim": dim,
        "total": total,
        "done": done,
        "pending": max(0, total - done),
        "ready": done == total and space_ready,
        "domains": domains,
    }


def _validate_vectors(vectors: np.ndarray, expected_count: int, expected_dim: int | None) -> int:
    if vectors.ndim != 2 or vectors.shape[0] != expected_count:
        raise AssistantError("补建向量返回数量与输入不一致")
    dim = int(vectors.shape[1])
    if expected_dim is not None and dim != expected_dim:
        raise AssistantError(f"补建向量维度不匹配（期望 {expected_dim}，实际 {dim}）")
    norms = np.linalg.norm(vectors, axis=1)
    if not np.isfinite(vectors).all() or (norms <= 0).any():
        raise AssistantError("补建向量存在无效值或零范数")
    return dim


async def _backfill_memory(
    root: Path,
    client,
    *,
    expected_dim: int | None,
    batch_size: int,
    should_pause: Callable[[], bool] | None,
) -> dict:
    mem = root / "memory.sqlite"
    if not mem.exists():
        return {"embedded": 0, "switched": False, "paused": False}
    embedded = 0
    dim = expected_dim
    lex = account_lexicon(root)
    with closing(sqlite3.connect(mem)) as db:
        db.row_factory = sqlite3.Row
        migrate_memory_db(db, lexicon=lex)
        if not table_exists(db, "facts"):
            return {"embedded": 0, "switched": False, "paused": False}

    while True:
        if should_pause and should_pause():
            return {"embedded": embedded, "switched": False, "paused": True}
        now = time.time()
        revoked, _ = _revoked_and_redacted(root)
        with closing(sqlite3.connect(mem)) as db:
            db.row_factory = sqlite3.Row
            active_rows = [
                dict(r)
                for r in db.execute(
                    "SELECT id, key, scope, value, source FROM facts WHERE id IN ("
                    "SELECT MAX(id) FROM facts WHERE id NOT IN "
                    "(SELECT fact_id FROM expiry WHERE until<=?) GROUP BY key, scope) ORDER BY id",
                    (now,),
                )
                if r["source"] not in revoked
            ]
            existing: dict[int, tuple[str, int]] = {}
            for fid, ver, d in db.execute(
                "SELECT fact_id, version, dim FROM fact_vectors WHERE model=?",
                (client.identity,),
            ):
                if dim is None or d == dim:
                    existing[fid] = (ver, d)
        missing = [
            r
            for r in active_rows
            if existing.get(r["id"], ("", -1))[0] != text_version(r["key"], r["scope"], r["value"])
        ]
        if not missing:
            break
        batch = missing[:batch_size]
        texts = [f"{r['key']} {r['scope']} {r['value']}" for r in batch]
        # Network request strictly outside any SQLite transaction.
        vectors = await client.embed(texts)
        dim = _validate_vectors(vectors, len(batch), dim)
        # Re-check existence, version, and revocation before committing.
        revoked_after, _ = _revoked_and_redacted(root)
        with closing(sqlite3.connect(mem)) as db, db:
            db.row_factory = sqlite3.Row
            for row, vec in zip(batch, vectors, strict=True):
                if row["source"] in revoked_after:
                    continue
                live = db.execute(
                    "SELECT key, scope, value, source FROM facts WHERE id=?", (row["id"],)
                ).fetchone()
                if not live or live["source"] in revoked_after:
                    continue
                ver = text_version(live["key"], live["scope"], live["value"])
                if ver != text_version(row["key"], row["scope"], row["value"]):
                    continue
                blob = vec_pack(vec)
                db.execute(
                    "INSERT OR REPLACE INTO fact_vectors(fact_id, model, dim, version, embedding) "
                    "VALUES(?, ?, ?, ?, ?)",
                    (row["id"], client.identity, dim, ver, blob),
                )
                embedded += 1

    # Verify completeness and atomically switch active space when all active facts are ready.
    switched = False
    with closing(sqlite3.connect(mem)) as db:
        db.row_factory = sqlite3.Row
        now = time.time()
        revoked, _ = _revoked_and_redacted(root)
        active_rows = [
            dict(r)
            for r in db.execute(
                "SELECT id, key, scope, value, source FROM facts WHERE id IN ("
                "SELECT MAX(id) FROM facts WHERE id NOT IN "
                "(SELECT fact_id FROM expiry WHERE until<=?) GROUP BY key, scope) ORDER BY id",
                (now,),
            )
            if r["source"] not in revoked
        ]
        if not active_rows:
            if dim:
                with db:
                    set_meta(db, "active_model", client.identity)
                    set_meta(db, "active_dim", str(dim))
                    ensure_vec_table(db, "facts_vec", dim)
                switched = True
            return {"embedded": embedded, "switched": switched, "paused": False}
        if dim is None:
            row = db.execute(
                "SELECT dim FROM fact_vectors WHERE model=? LIMIT 1", (client.identity,)
            ).fetchone()
            if row:
                dim = int(row[0])
        if dim is None:
            return {"embedded": embedded, "switched": False, "paused": False}
        staged = {
            r["fact_id"]: (r["version"], bytes(r["embedding"]))
            for r in db.execute(
                "SELECT fact_id, version, embedding FROM fact_vectors WHERE model=? AND dim=?",
                (client.identity, dim),
            )
        }
        all_ready = all(
            r["id"] in staged
            and staged[r["id"]][0] == text_version(r["key"], r["scope"], r["value"])
            and len(staged[r["id"]][1]) == dim * 4
            for r in active_rows
        )
        if all_ready and (
            get_meta(db, "active_model") != client.identity
            or get_meta(db, "active_dim") != str(dim)
            or embedded > 0
        ):
            with db:
                # Atomic space switch: keep old vectors in fact_vectors, update active pointers & vec0.
                for r in active_rows:
                    blob = staged[r["id"]][1]
                    db.execute(
                        "UPDATE facts SET model=?, embedding=? WHERE id=?",
                        (client.identity, blob, r["id"]),
                    )
                set_meta(db, "active_model", client.identity)
                set_meta(db, "active_dim", str(dim))
                sync_vec_rows(
                    db,
                    "facts_vec",
                    dim,
                    [(r["id"], staged[r["id"]][1]) for r in active_rows],
                )
            switched = True
    return {"embedded": embedded, "switched": switched, "paused": False}


async def _backfill_history(
    root: Path,
    client,
    *,
    expected_dim: int | None,
    batch_size: int,
    should_pause: Callable[[], bool] | None,
) -> dict:
    cp = root / "checkpoints.sqlite"
    if not cp.exists():
        return {"embedded": 0, "paused": False}
    embedded = 0
    dim = expected_dim
    lex = account_lexicon(root)
    with closing(sqlite3.connect(cp)) as db:
        db.row_factory = sqlite3.Row
        if not table_exists(db, "web_turns"):
            return {"embedded": 0, "paused": False}
        migrate_checkpoints_db(db, lexicon=lex)

    while True:
        if should_pause and should_pause():
            return {"embedded": embedded, "paused": True}
        revoked, redacted = _revoked_and_redacted(root)
        with closing(sqlite3.connect(cp)) as db:
            db.row_factory = sqlite3.Row
            rows = [
                dict(r)
                for r in db.execute(
                    "SELECT seq, source, request, reply, presentation FROM web_turns "
                    "WHERE status='done' ORDER BY seq"
                )
                if r["source"] not in revoked and r["source"] not in redacted
            ]
            done_map: dict[str, str] = {}
            for src, ver, d in db.execute(
                "SELECT source, version, dim FROM web_turn_vectors WHERE model=?",
                (client.identity,),
            ):
                if dim is None or d == dim:
                    done_map[src] = ver
            todo: list[tuple[int, str, str, str]] = []
            for r in rows:
                payload = turn_index_payload(
                    db, r["source"], r["request"] or "", r["reply"] or "", r["presentation"] or "{}"
                )
                if not payload:
                    continue
                ver = text_version(payload)
                if done_map.get(r["source"]) != ver:
                    todo.append((r["seq"], r["source"], payload[:2400], ver))
        if not todo:
            break
        batch = todo[:batch_size]
        vectors = await client.embed([item[2] for item in batch])
        dim = _validate_vectors(vectors, len(batch), dim)
        revoked_after, redacted_after = _revoked_and_redacted(root)
        with closing(sqlite3.connect(cp)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for (seq, source, _payload, ver), vec in zip(batch, vectors, strict=True):
                if source in revoked_after or source in redacted_after:
                    continue
                still = db.execute(
                    "SELECT request,reply,presentation FROM web_turns WHERE source=? AND status='done'",
                    (source,),
                ).fetchone()
                if not still or text_version(turn_index_payload(db, source, *still)) != ver:
                    continue
                blob = vec_pack(vec)
                db.execute(
                    "INSERT OR REPLACE INTO web_turn_vectors(seq, source, model, dim, version, embedding) "
                    "VALUES(?, ?, ?, ?, ?, ?)",
                    (seq, source, client.identity, dim, ver, blob),
                )
                if get_meta(db, "active_model") == client.identity and get_meta(
                    db, "active_dim"
                ) == str(dim):
                    upsert_vec_row(db, "web_turn_vec", dim, seq, blob)
                embedded += 1
    # Ensure vec0 table is synchronized if switching space cleanly
    if dim:
        with closing(sqlite3.connect(cp)) as db:
            if get_meta(db, "active_model") != client.identity or get_meta(db, "active_dim") != str(
                dim
            ):
                revoked_now, redacted_now = _revoked_and_redacted(root)
                rows = [
                    (r[0], bytes(r[2]))
                    for r in db.execute(
                        "SELECT seq, source, embedding FROM web_turn_vectors WHERE model=? AND dim=?",
                        (client.identity, dim),
                    )
                    if r[1] not in revoked_now and r[1] not in redacted_now
                ]
                with db:
                    set_meta(db, "active_model", client.identity)
                    set_meta(db, "active_dim", str(dim))
                    sync_vec_rows(db, "web_turn_vec", dim, rows)
    return {"embedded": embedded, "paused": False}


async def _backfill_notes(
    root: Path,
    client,
    *,
    expected_dim: int | None,
    batch_size: int,
    should_pause: Callable[[], bool] | None,
) -> dict:
    tools = root / "tools.sqlite"
    if not tools.exists():
        return {"embedded": 0, "paused": False}
    embedded = 0
    dim = expected_dim
    lex = account_lexicon(root)
    with closing(sqlite3.connect(tools)) as db:
        db.row_factory = sqlite3.Row
        if not table_exists(db, "notes"):
            return {"embedded": 0, "paused": False}
        migrate_tools_db(db, lexicon=lex)

    while True:
        if should_pause and should_pause():
            return {"embedded": embedded, "paused": True}
        with closing(sqlite3.connect(tools)) as db:
            db.row_factory = sqlite3.Row
            blocked = blocked_objects(root, db, "notes")
            chunks = [
                dict(r)
                for r in db.execute(
                    "SELECT c.id, c.note_id, c.content, c.version, n.title "
                    "FROM note_chunks c JOIN notes n ON n.id=c.note_id ORDER BY c.id"
                )
                if r["note_id"] not in blocked
            ]
            done_map: dict[int, str] = {}
            for cid, ver, d in db.execute(
                "SELECT chunk_id, version, dim FROM note_chunk_vectors WHERE model=?",
                (client.identity,),
            ):
                if dim is None or d == dim:
                    done_map[cid] = ver
        missing = [c for c in chunks if done_map.get(c["id"]) != c["version"]]
        if not missing:
            break
        batch = missing[:batch_size]
        texts = [
            (f"{c['title']}\n{c['content']}" if c["content"] else c["title"])[:2000] for c in batch
        ]
        vectors = await client.embed(texts)
        dim = _validate_vectors(vectors, len(batch), dim)
        with closing(sqlite3.connect(tools)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            blocked = blocked_objects(root, db, "notes")
            for ch, vec in zip(batch, vectors, strict=True):
                if ch["note_id"] in blocked:
                    continue
                live = db.execute(
                    "SELECT version FROM note_chunks WHERE id=?", (ch["id"],)
                ).fetchone()
                if not live or live[0] != ch["version"]:
                    continue
                blob = vec_pack(vec)
                db.execute(
                    "INSERT OR REPLACE INTO note_chunk_vectors(chunk_id, model, dim, version, embedding) "
                    "VALUES(?, ?, ?, ?, ?)",
                    (ch["id"], client.identity, dim, ch["version"], blob),
                )
                if get_meta(db, "active_model") == client.identity and get_meta(
                    db, "active_dim"
                ) == str(dim):
                    upsert_vec_row(db, "note_chunks_vec", dim, ch["id"], blob)
                embedded += 1
    if dim:
        with closing(sqlite3.connect(tools)) as db:
            if get_meta(db, "active_model") != client.identity or get_meta(db, "active_dim") != str(
                dim
            ):
                rows = [
                    (r[0], bytes(r[1]))
                    for r in db.execute(
                        "SELECT chunk_id, embedding FROM note_chunk_vectors WHERE model=? AND dim=?",
                        (client.identity, dim),
                    )
                ]
                with db:
                    set_meta(db, "active_model", client.identity)
                    set_meta(db, "active_dim", str(dim))
                    sync_vec_rows(db, "note_chunks_vec", dim, rows)
    return {"embedded": embedded, "paused": False}


async def backfill_account(
    root: Path,
    client,
    *,
    expected_dim: int | None = None,
    batch_size: int = 8,
    should_pause: Callable[[], bool] | None = None,
) -> dict:
    """Run resumable batch backfill across memory, history, and notes for one account."""
    mem = await _backfill_memory(
        root, client, expected_dim=expected_dim, batch_size=batch_size, should_pause=should_pause
    )
    if mem["paused"]:
        return {
            "memory": mem,
            "history": {"embedded": 0, "paused": True},
            "notes": {"embedded": 0, "paused": True},
            "paused": True,
        }
    hist = await _backfill_history(
        root, client, expected_dim=expected_dim, batch_size=batch_size, should_pause=should_pause
    )
    if hist["paused"]:
        return {
            "memory": mem,
            "history": hist,
            "notes": {"embedded": 0, "paused": True},
            "paused": True,
        }
    notes = await _backfill_notes(
        root, client, expected_dim=expected_dim, batch_size=batch_size, should_pause=should_pause
    )
    return {"memory": mem, "history": hist, "notes": notes, "paused": notes["paused"]}
