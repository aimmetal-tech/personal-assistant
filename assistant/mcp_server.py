"""Single-profile MCP server. A separate directory owns each user's business data.

Line 4: Transactional notes + notes_fts (2:1 title/body BM25F), ~600-char chunks with 80 overlap,
MaxSim note_id vector aggregation, dual-channel Top-30 + RRF + optional Reranker, and lexical fallback.
"""

import argparse
import json
import os
import sqlite3
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from pathlib import Path
from typing import Annotated

import httpx
from mcp.server.fastmcp import FastMCP
from pydantic import Field

from assistant import AssistantError
from assistant.models.embeddings import embedding_client
from assistant.models.rerank import rerank_client
from assistant.models.settings import GROUPS, UserSettings
from assistant.retrieval.backfill import blocked_objects
from assistant.retrieval.indexing import (
    account_lexicon,
    get_meta,
    index_note_in_tx,
    migrate_tools_db,
    set_meta,
    upsert_vec_row,
)
from assistant.retrieval.lexical import exact_identifiers, tokenize
from assistant.retrieval.ranking import bm25_search, hybrid_rank, vec_pack, vec_search, vec_unpack

Text = Annotated[str, Field(min_length=1, max_length=240)]
ObjectId = Annotated[int, Field(strict=True, ge=1)]
Duration = Annotated[int, Field(strict=True, ge=1, le=1440)]


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript("""
    CREATE TABLE IF NOT EXISTS events(
      id INTEGER PRIMARY KEY, title TEXT NOT NULL, day TEXT NOT NULL,
      start TEXT NOT NULL, minutes INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS todos(
      id INTEGER PRIMARY KEY, title TEXT NOT NULL, event_id INTEGER REFERENCES events,
      done INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS notes(
      id INTEGER PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS operations(
      operation_id TEXT PRIMARY KEY, request TEXT NOT NULL, result TEXT NOT NULL);
    """)
    db.execute("PRAGMA foreign_keys = ON")
    migrate_tools_db(db, lexicon=account_lexicon(path.parent))
    return db


def item(db, table, row_id):
    row = db.execute(f"SELECT * FROM {table} WHERE id=?", (row_id,)).fetchone()
    if row is None:
        raise ValueError(f"{table} 中没有 ID {row_id}")
    return dict(row)


def slot(day, start):
    parsed = datetime.strptime(f"{day} {start}", "%Y-%m-%d %H:%M")
    if parsed.strftime("%Y-%m-%d %H:%M") != f"{day} {start}":
        raise ValueError("时间格式应为 YYYY-MM-DD HH:MM")
    return parsed.hour * 60 + parsed.minute


def _env_settings():
    data = {}
    for group in ("EMBEDDING", "RERANK"):
        for key in GROUPS[group]:
            val = os.environ.get(key, "").strip()
            if val:
                data[key] = val
    if os.environ.get("MCP_ISOLATED_ACCOUNT") == "1":
        return UserSettings(data)
    return data


def _best_snippet(
    body: str, query: str, chunk_text: str | None, lex: set[str], limit: int = 160
) -> str:
    """Return the most relevant paragraph/chunk excerpt rather than a fixed head slice."""
    source = (chunk_text or body or "").strip()
    if len(source) <= limit:
        return source
    tokens = [t for t in tokenize(query, lexicon=lex) if len(t) >= 2]
    lower = source.lower()
    best_pos = -1
    for tok in tokens:
        pos = lower.find(tok)
        if pos != -1 and (best_pos == -1 or pos < best_pos):
            best_pos = pos
    if best_pos == -1:
        return source[:limit]
    start = max(0, best_pos - limit // 3)
    end = min(len(source), start + limit)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(source) else ""
    return prefix + source[start:end].strip() + suffix


def make_server(path: Path, *, settings=None, embedding=None, reranker=None):
    db = connect(path)
    root = path.parent
    cfg = _env_settings() if settings is None else settings
    server = FastMCP("私人助理", log_level="WARNING")

    @asynccontextmanager
    async def _embed_ctx():
        if embedding is not None:
            yield embedding
            return
        if isinstance(cfg, UserSettings) and not cfg.get("EMBEDDING_API_KEY"):
            yield None
            return
        if not cfg and not any(os.environ.get(k) for k in GROUPS["EMBEDDING"]):
            yield None
            return
        try:
            async with embedding_client(settings=cfg) as client:
                yield client
        except (
            AssistantError,
            ValueError,
            TypeError,
            RuntimeError,
            httpx.HTTPError,
            OSError,
        ):
            yield None

    @asynccontextmanager
    async def _rerank_ctx():
        if reranker is not None:
            yield reranker
            return
        try:
            async with rerank_client(settings=cfg) as rr:
                yield rr
        except (
            AssistantError,
            ValueError,
            TypeError,
            RuntimeError,
            httpx.HTTPError,
            OSError,
        ):
            yield None

    def write(operation_id, request, mutate):
        payload = json.dumps(request, ensure_ascii=False)
        with db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute(
                "SELECT * FROM operations WHERE operation_id=?", (operation_id,)
            ).fetchone()
            if prior:
                if prior["request"] != payload:
                    raise ValueError("同一操作 ID 的写入参数不一致")
                return json.loads(prior["result"]), False
            result = mutate()
            db.execute(
                "INSERT INTO operations VALUES(?,?,?)", (operation_id, payload, json.dumps(result))
            )
            return result, True

    def schedule(title, day, start, minutes, event_id=None):
        begin = slot(day, start)
        if begin + minutes > 1440:
            raise ValueError("日程不能跨天")
        for other in db.execute("SELECT * FROM events WHERE day=?", (day,)):
            if other["id"] == event_id:
                continue
            when = slot(day, other["start"])
            if begin < when + other["minutes"] and when < begin + minutes:
                raise ValueError(f"日程冲突，{day} {other['start']} 已有安排")
        values = (title, day, start, minutes)
        if event_id is None:
            event_id = db.execute(
                "INSERT INTO events(title,day,start,minutes) VALUES(?,?,?,?)", values
            ).lastrowid
        else:
            db.execute(
                "UPDATE events SET title=?,day=?,start=?,minutes=? WHERE id=?",
                (*values, event_id),
            )
        return item(db, "events", event_id)

    @server.tool()
    async def calendar_list(day: str) -> dict:
        """查询指定日期(YYYY-MM-DD)已占用的时段，空档由其余时间推算。"""
        slot(day, "00:00")
        blocked = blocked_objects(root, db, "events", pending_only=True)
        return {
            "events": [
                dict(row)
                for row in db.execute("SELECT * FROM events WHERE day=? ORDER BY start", (day,))
                if row["id"] not in blocked
            ]
        }

    @server.tool()
    async def calendar_create(
        title: Text, day: str, start: str, minutes: Duration, operation_id: Text
    ) -> dict:
        """创建日程。day 格式 YYYY-MM-DD，start 为北京时间 HH:MM，minutes 为分钟。"""
        res, _ = write(
            operation_id,
            ["create", title, day, start, minutes],
            lambda: schedule(title, day, start, minutes),
        )
        return res

    @server.tool()
    async def calendar_update(
        event_id: ObjectId,
        operation_id: Text,
        day: str | None = None,
        start: str | None = None,
        minutes: Duration | None = None,
        expected_event: dict | None = None,
    ) -> dict:
        """按日程 ID 改期或改时长，仅提供变化的字段，保留原日程。"""

        if day is None and start is None and minutes is None:
            raise ValueError("至少提供一个修改字段")

        def update():
            old = item(db, "events", event_id)
            if expected_event is not None and expected_event != old:
                raise ValueError("日程已变化，请重新查询后确认")
            return schedule(
                old["title"],
                day if day is not None else old["day"],
                start if start is not None else old["start"],
                minutes or old["minutes"],
                event_id,
            )

        res, _ = write(operation_id, ["update", event_id, day, start, minutes], update)
        return res

    @server.tool()
    async def todo_create(
        title: Text, operation_id: Text, event_id: ObjectId | None = None
    ) -> dict:
        """新建一条待办，可用 event_id 关联已有日程。"""

        def add():
            if event_id is not None:
                item(db, "events", event_id)
            cursor = db.execute("INSERT INTO todos(title,event_id) VALUES(?,?)", (title, event_id))
            return item(db, "todos", cursor.lastrowid)

        res, _ = write(operation_id, ["todo", title, event_id], add)
        return res

    @server.tool()
    async def todo_complete(todo_id: ObjectId, operation_id: Text) -> dict:
        """将指定待办标记为完成。"""

        def complete():
            db.execute("UPDATE todos SET done=1 WHERE id=?", (todo_id,))
            return item(db, "todos", todo_id)

        res, _ = write(operation_id, ["complete", todo_id], complete)
        return res

    @server.tool()
    async def todo_list() -> dict:
        """列出待办。done=1 表示完成。"""
        blocked = blocked_objects(root, db, "todos", pending_only=True)
        return {
            "todos": [
                dict(row)
                for row in db.execute("SELECT * FROM todos ORDER BY id")
                if row["id"] not in blocked
            ]
        }

    @server.tool()
    async def note_save(title: Text, body: str, operation_id: Text) -> dict:
        """新增笔记，返回已保存的笔记 ID 和标题。"""
        created_chunks: list[tuple[int, str, str]] = []
        lex = account_lexicon(root)
        if title.strip():
            lex.add(title.strip().lower())

        def add():
            cursor = db.execute("INSERT INTO notes(title,body) VALUES(?,?)", (title, body))
            note = item(db, "notes", cursor.lastrowid)
            created_chunks.extend(
                index_note_in_tx(db, int(note["id"]), note["title"], note["body"], lexicon=lex)
            )
            return {"id": note["id"], "title": note["title"]}

        res, is_new = write(operation_id, ["note", title, body], add)
        # Network embedding strictly outside transaction; lexical index is already committed atomically.
        if is_new and created_chunks:
            async with _embed_ctx() as client:
                if client is not None:
                    with suppress(
                        AssistantError,
                        ValueError,
                        TypeError,
                        RuntimeError,
                        sqlite3.Error,
                        httpx.HTTPError,
                        OSError,
                    ):
                        vecs = await client.embed([c[1][:2000] for c in created_chunks])
                        dim = int(vecs.shape[1])
                        with db:
                            if res["id"] in blocked_objects(root, db, "notes"):
                                return res
                            active_model = get_meta(db, "active_model")
                            active_dim = get_meta(db, "active_dim")
                            if not active_model:
                                set_meta(db, "active_model", client.identity)
                                set_meta(db, "active_dim", str(dim))
                                active_model, active_dim = client.identity, str(dim)
                            for (cid, _txt, ver), vec in zip(created_chunks, vecs, strict=True):
                                live = db.execute(
                                    "SELECT version FROM note_chunks WHERE id=?", (cid,)
                                ).fetchone()
                                if not live or live[0] != ver:
                                    continue
                                blob = vec_pack(vec)
                                db.execute(
                                    "INSERT OR REPLACE INTO note_chunk_vectors(chunk_id,model,dim,version,embedding) "
                                    "VALUES(?,?,?,?,?)",
                                    (cid, client.identity, dim, ver, blob),
                                )
                                if active_model == client.identity and active_dim == str(dim):
                                    upsert_vec_row(db, "note_chunks_vec", dim, cid, blob)
        return res

    @server.tool()
    async def note_search(query: str = "") -> dict:
        """按语义与关键词混合搜索笔记，返回最匹配段落摘要。空字符串查最近笔记。"""
        q = (query or "").strip()
        blocked = blocked_objects(root, db, "notes", pending_only=True)
        if not q:
            rows = db.execute(
                "SELECT id,title,substr(body,1,140) AS excerpt FROM notes ORDER BY id DESC"
            )
            return {"notes": [dict(row) for row in rows if row["id"] not in blocked][:20]}

        notes = {
            int(r["id"]): dict(r)
            for r in db.execute("SELECT id, title, body FROM notes ORDER BY id DESC")
            if r["id"] not in blocked
        }
        if not notes:
            return {"notes": []}

        lex = account_lexicon(root)
        for n in notes.values():
            if n["title"] and len(n["title"].strip()) >= 2:
                lex.add(n["title"].strip().lower())

        # Ensure every note has chunks (handles externally inserted notes safely).
        missing_notes = [
            nid
            for nid in notes
            if not db.execute(
                "SELECT 1 FROM note_chunks WHERE note_id=? LIMIT 1", (nid,)
            ).fetchone()
        ]
        if missing_notes:
            with db:
                for nid in missing_notes:
                    n = notes[nid]
                    index_note_in_tx(db, nid, n["title"], n["body"], lexicon=lex)

        # Channel 1: FTS5 BM25F Top-30 with title:body weight 2:1
        bm25_hits = bm25_search(
            db,
            fts_table="notes_fts",
            query=q,
            eligible_ids=list(notes),
            limit=30,
            lexicon=lex,
            weights=(2.0, 1.0),
        )

        # Channel 2: Chunk vector search -> MaxSim aggregation by note_id -> Top-30
        vec_note_hits: list[tuple[int, float]] = []
        embedded_note_ids: set[int] = set()
        best_chunk_text: dict[int, str] = {}
        vec_ok = False
        degraded: str | None = None

        async with _embed_ctx() as client, _rerank_ctx() as rr:
            if client is not None:
                try:
                    q_vec = (await client.embed([q]))[0]
                    dim = int(q_vec.size)
                    chunk_rows = {
                        int(r["id"]): (int(r["note_id"]), r["content"], r["version"])
                        for r in db.execute("SELECT id, note_id, content, version FROM note_chunks")
                        if int(r["note_id"]) in notes
                    }
                    stored_vecs = {}
                    for cid, ver, blob in db.execute(
                        "SELECT chunk_id, version, embedding FROM note_chunk_vectors WHERE model=? AND dim=?",
                        (client.identity, dim),
                    ):
                        c_int = int(cid)
                        if (
                            c_int in chunk_rows
                            and chunk_rows[c_int][2] == ver
                            and len(blob) == dim * 4
                        ):
                            stored_vecs[c_int] = vec_unpack(blob)
                    if stored_vecs:
                        active_model = get_meta(db, "active_model")
                        active_dim = get_meta(db, "active_dim")
                        use_vec0 = (
                            active_model == client.identity
                            and active_dim == str(dim)
                            and len(stored_vecs) == len(chunk_rows)
                        )
                        chunk_hits, vec_deg = vec_search(
                            db,
                            query_vector=q_vec,
                            eligible_ids=list(stored_vecs),
                            table="note_chunks_vec" if use_vec0 else None,
                            vectors_fallback=stored_vecs,
                            limit=len(stored_vecs),
                        )
                        # MaxSim aggregation by note_id
                        embedded_note_ids = {chunk_rows[cid][0] for cid in stored_vecs}
                        max_sim: dict[int, float] = {}
                        for cid, sim in chunk_hits:
                            nid, content, _ = chunk_rows[cid]
                            if nid not in max_sim or sim > max_sim[nid]:
                                max_sim[nid] = sim
                                best_chunk_text[nid] = content
                        vec_note_hits = sorted(
                            max_sim.items(), key=lambda pair: (-pair[1], pair[0])
                        )[:30]
                        vec_ok = True
                        degraded = vec_deg or (
                            "index_backfilling" if len(stored_vecs) < len(chunk_rows) else None
                        )
                    else:
                        degraded = "index_backfilling"
                except (
                    AssistantError,
                    ValueError,
                    TypeError,
                    RuntimeError,
                    sqlite3.Error,
                    httpx.HTTPError,
                    OSError,
                ):
                    degraded = "embedding_unavailable"
            else:
                degraded = "embedding_unavailable"

            q_codes = exact_identifiers(q, lexicon=lex)
            exact_note_ids = {
                nid
                for nid, n in notes.items()
                if q_codes and any(c in (n["title"] + " " + n["body"]).lower() for c in q_codes)
            }
            # Choose best chunk text for reranking & excerpting (for BM25-only notes, pick chunk with most query token hits)
            q_toks = set(tokenize(q, lexicon=lex))
            rerank_texts: dict[int, str] = {}
            for nid, n in notes.items():
                if nid not in best_chunk_text:
                    cands = [
                        r[0]
                        for r in db.execute(
                            "SELECT content FROM note_chunks WHERE note_id=? ORDER BY chunk_idx",
                            (nid,),
                        )
                    ]
                    if cands:
                        best_c = max(
                            cands,
                            key=lambda txt: sum(1 for tok in q_toks if tok in txt.lower()),
                        )
                        best_chunk_text[nid] = best_c
                    else:
                        best_chunk_text[nid] = n["body"]
                rerank_texts[nid] = f"{n['title']}\n{best_chunk_text[nid]}"

            result = await hybrid_rank(
                query=q,
                bm25_hits=bm25_hits,
                vector_hits=vec_note_hits,
                texts=rerank_texts,
                rrf_limit=20,
                final_limit=20,
                reranker=rr,
                rerank_threshold=0.15,
                semantic_threshold=0.25,
                exact_semantic_floor=0.10,
                exact_ids=exact_note_ids,
                reserve_exact=3,
                vector_available=vec_ok,
                lane="note_search",
                degraded=degraded,
                all_vector_scores=max_sim if vec_ok else None,
                unembedded_ids=set(notes) - embedded_note_ids if vec_ok else None,
                record_inspector=False,
            )

        out = []
        for cand in result.selected:
            nid = int(cand.item_id)
            n = notes[nid]
            excerpt = _best_snippet(n["body"], q, best_chunk_text.get(nid), lex)
            out.append({"id": nid, "title": n["title"], "excerpt": excerpt})
        return {"notes": out}

    @server.tool()
    async def note_get(note_id: ObjectId) -> dict:
        """读取一条笔记的正文。"""
        if note_id in blocked_objects(root, db, "notes", pending_only=True):
            raise ValueError("笔记正在核验")
        return item(db, "notes", note_id)

    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("database", type=Path)
    make_server(parser.parse_args().database).run(transport="stdio")
