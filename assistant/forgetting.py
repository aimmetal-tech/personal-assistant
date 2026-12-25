"""Line 5: Provenance revocation, high-recall union scan, semantic leak classification, and resumable tombstones."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import uuid4

import httpx
import numpy as np
from anthropic import AnthropicError
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from assistant import AssistantError
from assistant.context.messages import dump
from assistant.inspection import traces as inspector
from assistant.retrieval.indexing import (
    account_lexicon,
    migrate_checkpoints_db,
    migrate_tools_db,
    text_version,
)
from assistant.retrieval.lexical import chunk_text, index_text
from assistant.retrieval.ranking import bm25_search, vec_unpack

_SERVICE_ERRS = (
    AnthropicError,
    AssistantError,
    ValueError,
    TypeError,
    RuntimeError,
    sqlite3.Error,
    httpx.HTTPError,
    OSError,
)


class LeakDecision(BaseModel):
    id: str = Field(min_length=1)
    leaks: bool = Field(strict=True)


class LeakBatch(BaseModel):
    decisions: list[LeakDecision]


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


@dataclass(frozen=True)
class ForgottenFact:
    key: str
    scope: str
    value: str
    labels: tuple[str, ...]
    fact_id: int = 0
    source: str = ""


@dataclass(frozen=True)
class ScanCandidate:
    cid: str
    source: str
    target_type: str
    target_id: str
    version: str
    text: str
    from_bm25: bool = False
    from_vector: bool = False


def _available(db: sqlite3.Connection, table: str) -> bool:
    return (
        db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        is not None
    )


def _legacy_topic_keys(text: str) -> set[str]:
    from assistant.retrieval.ranking import terms

    return {
        hashlib.sha256(t.encode()).hexdigest()
        for t in terms(text).split()
        if t not in {"通用", "时间", "默认", "偏好", "习惯", "时长", "常用", "喜欢"}
    }


def migrate_legacy_exclusions(root: Path, cp_db: sqlite3.Connection) -> None:
    """One-time migration of legacy exclusions into redacted_turns so old forgotten facts never resurrect."""
    migrate_checkpoints_db(cp_db)
    if cp_db.execute("SELECT 1 FROM web_migrations WHERE name='legacy_exclusions_v1'").fetchone():
        return
    mem_path = root / "memory.sqlite"
    if not mem_path.exists():
        with cp_db:
            cp_db.execute("INSERT OR IGNORE INTO web_migrations VALUES('legacy_exclusions_v1')")
        return
    with closing(sqlite3.connect(mem_path)) as mdb:
        if not _available(mdb, "exclusions"):
            with cp_db:
                cp_db.execute("INSERT OR IGNORE INTO web_migrations VALUES('legacy_exclusions_v1')")
            return
        excl_rows = mdb.execute(
            "SELECT id, topics, source, boundary FROM exclusions ORDER BY id"
        ).fetchall()
    if not excl_rows:
        with cp_db:
            cp_db.execute("INSERT OR IGNORE INTO web_migrations VALUES('legacy_exclusions_v1')")
        return

    excluded: dict[str, int] = {}
    for eid, raw_topics, _src, _boundary in excl_rows:
        try:
            for tag in json.loads(raw_topics or "[]"):
                excluded[tag] = max(excluded.get(tag, 0), int(eid))
        except ValueError:
            pass
    if not excluded:
        with cp_db:
            cp_db.execute("INSERT OR IGNORE INTO web_migrations VALUES('legacy_exclusions_v1')")
        return
    excl_tags = set(excluded)
    now = time.time()
    inserts: list[tuple] = []

    # Migrate web_turns + attachments + tool messages matching legacy exclusions.
    for row in cp_db.execute(
        "SELECT source, request, reply, attachments, presentation FROM web_turns WHERE status='done'"
    ).fetchall():
        src, req, rep, att, pres = row
        names = []
        try:
            names = [f.get("name", "") for f in json.loads(att or "[]") if isinstance(f, dict)]
        except ValueError:
            pass
        combined = f"{req or ''} {rep or ''} {pres or ''} {' '.join(names)}"
        if excl_tags & _legacy_topic_keys(combined):
            inserts.append(
                (
                    src,
                    "turn",
                    src,
                    text_version(req or "", rep or ""),
                    "redacted",
                    "legacy_exclusion",
                    now,
                )
            )
    for src, content, meta in cp_db.execute(
        "SELECT source, content, meta FROM web_messages WHERE role='tool' OR meta<>'{}'"
    ).fetchall():
        if excl_tags & _legacy_topic_keys((content or "") + " " + (meta or "")):
            inserts.append(
                (src, "turn", src, text_version(content or ""), "redacted", "legacy_exclusion", now)
            )
    for src, tags, boundary in cp_db.execute(
        "SELECT source, topics, boundary FROM web_advice"
    ).fetchall():
        try:
            if any(excluded.get(t, 0) > int(boundary) for t in json.loads(tags or "[]")):
                inserts.append((src, "advice", src, "", "redacted", "legacy_exclusion", now))
        except ValueError:
            pass
    for cid, title in cp_db.execute("SELECT id, title FROM conversations").fetchall():
        if title and (excl_tags & _legacy_topic_keys(title)):
            inserts.append(
                (cid, "title", cid, text_version(title), "redacted", "legacy_exclusion", now)
            )

    # Migrate tools.sqlite objects into versioned redacted_turns(target_type='object') so original
    # tools records stay intact while legacy forgotten versions remain filtered from evidence/live_objects.
    tools_path = root / "tools.sqlite"
    if tools_path.exists():
        with closing(sqlite3.connect(tools_path)) as tdb:
            tdb.row_factory = sqlite3.Row
            for table, cols in (
                ("events", ("title",)),
                ("todos", ("title",)),
                ("notes", ("title", "body")),
            ):
                if not _available(tdb, table):
                    continue
                for r in tdb.execute(f"SELECT * FROM {table}"):
                    txt = " ".join(str(r[c]) for c in cols if r[c])
                    if excl_tags & _legacy_topic_keys(txt):
                        ver = hashlib.sha256(
                            json.dumps(dict(r), sort_keys=True, ensure_ascii=False).encode()
                        ).hexdigest()
                        obj_id = f"{table}:{r['id']}"
                        inserts.append(
                            (obj_id, "object", obj_id, ver, "redacted", "legacy_exclusion", now)
                        )

    with cp_db:
        cp_db.executemany(
            "INSERT OR IGNORE INTO redacted_turns(source, target_type, target_id, version, status, reason_id, created) "
            "VALUES(?, ?, ?, ?, ?, ?, ?)",
            inserts,
        )
        cp_db.execute("INSERT OR IGNORE INTO web_migrations VALUES('legacy_exclusions_v1')")


def load_redactions(root: Path) -> dict[str, dict[str, set[str] | dict[str, str]]]:
    """Read current persisted redactions (both confirmed 'redacted' and 'pending')."""
    result = {
        "redacted_requests": set(),
        "redacted_turns": set(),
        "pending_turns": set(),
        "redacted_advice": set(),
        "pending_advice": set(),
        "redacted_attachments": set(),
        "pending_attachments": set(),
        "redacted_titles": set(),
        "pending_titles": set(),
        "redacted_objects": {},  # object_id -> set[version]
        "pending_objects": {},
    }
    cp_path = root / "checkpoints.sqlite"
    if not cp_path.exists():
        return result
    with closing(sqlite3.connect(cp_path)) as db:
        if not _available(db, "redacted_turns"):
            return result
        rows = db.execute(
            "SELECT source,target_type,target_id,version,status FROM redacted_turns"
        ).fetchall()
        if _available(db, "forget_targets"):
            rows.extend(
                db.execute(
                    "SELECT source,target_type,target_id,version,'pending' FROM forget_targets"
                )
            )
        for source, ttype, tid, ver, status in rows:
            if ttype in ("turn", "request"):
                result[f"{status}_turns"].add(source)
                if ttype == "request" and status == "redacted":
                    result["redacted_requests"].add(source)
            elif ttype == "advice":
                result[f"{status}_advice"].add(source)
            elif ttype == "attachment":
                result[f"{status}_attachments"].add(tid)
                result[f"{status}_turns"].add(source)
            elif ttype == "title":
                result[f"{status}_titles"].add(tid)
            elif ttype in ("object", "evidence"):
                result[f"{status}_objects"].setdefault(tid, set()).add(ver)
        if _available(db, "web_objects"):
            for source, key, rev in db.execute("SELECT source,object,version FROM web_objects"):
                for status in ("redacted", "pending"):
                    versions = result[f"{status}_objects"].get(key)
                    if versions and (not rev or rev in versions):
                        result[f"{status}_turns"].add(source)
        if _available(db, "web_sources"):
            for status in ("redacted", "pending"):
                result[f"{status}_turns"] = _collect_deterministic_dependents(
                    db, result[f"{status}_turns"] | result[f"{status}_advice"]
                )
                blocked = result[f"{status}_turns"]
                if blocked:
                    for src, raw in db.execute(
                        "SELECT source,attachments FROM web_turns WHERE attachments<>'[]'"
                    ):
                        if src in blocked:
                            result[f"{status}_attachments"].update(
                                f["id"] for f in json.loads(raw) if "id" in f
                            )
                    if (root / "files.sqlite").exists():
                        with closing(sqlite3.connect(root / "files.sqlite")) as file_db:
                            result[f"{status}_attachments"].update(
                                fid
                                for fid, src in file_db.execute(
                                    "SELECT id,source FROM files WHERE source<>''"
                                )
                                if src in blocked
                            )
    return result


def pending_forget_count(root: Path) -> int:
    cp_path = root / "checkpoints.sqlite"
    if not cp_path.exists():
        return 0
    with closing(sqlite3.connect(cp_path)) as db:
        if not _available(db, "forget_tasks"):
            return 0
        return db.execute("SELECT count(*) FROM forget_tasks WHERE status='pending'").fetchone()[0]


def _collect_deterministic_dependents(cp_db: sqlite3.Connection, seeds: set[str]) -> set[str]:
    affected = set(seeds)
    stack = list(seeds)
    while stack:
        dep = stack.pop()
        for (src,) in cp_db.execute("SELECT source FROM web_sources WHERE dependency=?", (dep,)):
            if src not in affected:
                affected.add(src)
                stack.append(src)
    return affected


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
    lex = account_lexicon(root)
    query_parts = []
    for f in forgotten:
        query_parts.extend([f.key, f.scope, f.value, *f.labels])
    query = " ".join(p for p in query_parts if p and p != "*").strip()
    if not query:
        return [], True

    vector_complete = True
    q_vec: np.ndarray | None = None
    if client is not None:
        try:
            q_vec = (await client.embed([query]))[0]
        except _SERVICE_ERRS:
            vector_complete = False
            q_vec = None
    else:
        vector_complete = False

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

    red = load_redactions(root)
    # 1. History turns + attachments in checkpoints.sqlite
    cp_path = root / "checkpoints.sqlite"
    if cp_path.exists():
        with closing(sqlite3.connect(cp_path)) as cp_db:
            cp_db.row_factory = sqlite3.Row
            migrate_checkpoints_db(cp_db, lexicon=lex)
            turns = [
                dict(r)
                for r in cp_db.execute(
                    "SELECT seq, source, request, reply, attachments, presentation, updated "
                    "FROM web_turns WHERE status='done' AND updated<=? ORDER BY seq",
                    (cutoff_time,),
                )
                if r["source"] not in red["redacted_requests"]
            ]
            if turns:
                by_source = {t["source"]: t for t in turns}
                by_seq = {t["seq"]: t for t in turns}
                # History replay includes intermediate replies, tool arguments and complete results.
                for t in turns:
                    t["response"] = []
                for src, role, content, meta in cp_db.execute(
                    "SELECT source,role,content,meta FROM web_messages ORDER BY source,position"
                ):
                    if src not in by_source or src in red["redacted_turns"]:
                        continue
                    if role != "human" and content:
                        by_source[src]["response"].append(content)
                    if meta != "{}":
                        by_source[src]["response"].append(dump(json.loads(meta)))
                with closing(sqlite3.connect(":memory:")) as search:
                    search.execute("CREATE VIRTUAL TABLE replay USING fts5(tokens)")
                    for t in turns:
                        if t["source"] in red["redacted_turns"]:
                            t["reply"] = None
                            t["presentation"] = "{}"
                        if t["reply"] and t["reply"] not in t["response"]:
                            t["response"].append(t["reply"])
                        if t["presentation"] != "{}":
                            t["response"].append(dump(json.loads(t["presentation"])))
                        t["response"] = "\n".join(t["response"])
                        t["payload"] = "\n".join(
                            filter(None, (t["request"], t["response"]))
                        ).strip()
                        search.execute(
                            "INSERT INTO replay(rowid,tokens) VALUES(?,?)",
                            (t["seq"], index_text(t["payload"], lexicon=lex)),
                        )
                    lexical = dict(
                        bm25_search(
                            search,
                            fts_table="replay",
                            query=query,
                            limit=limit_per_channel,
                            lexicon=lex,
                        )
                    )

                semantic = {}
                if q_vec is not None:
                    dim = int(q_vec.size)
                    for seq, src, ver, blob in cp_db.execute(
                        "SELECT seq,source,version,embedding FROM web_turn_vectors WHERE model=? AND dim=?",
                        (client.identity, dim),
                    ):
                        if (
                            src in by_source
                            and ver == text_version(by_source[src]["payload"])
                            and len(by_source[src]["payload"]) <= 2400
                            and len(blob) == dim * 4
                        ):
                            semantic[seq] = float(vec_unpack(blob) @ q_vec)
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
                for seq in sorted(lexical.keys() | top):
                    t = by_seq[seq]
                    src = t["source"]
                    for kind, cid, text in (
                        ("request", f"turn:{src}", t["request"]),
                        ("turn", f"response:{src}", t["response"]),
                    ):
                        if text:
                            add_cand(
                                ScanCandidate(
                                    cid,
                                    src,
                                    kind,
                                    src,
                                    text_version(text),
                                    text,
                                    seq in lexical,
                                    seq in top,
                                )
                            )

                # Attachment filenames (BM25 + Vector Top-50)
                att_items: list[tuple[str, str, str]] = []  # (fid, source, name)
                for t in turns:
                    if t["source"] in red["redacted_turns"]:
                        continue
                    try:
                        for f in json.loads(t["attachments"] or "[]"):
                            if isinstance(f, dict) and f.get("id") and f.get("name"):
                                att_items.append((f["id"], t["source"], f["name"]))
                    except ValueError:
                        pass
                if (root / "files.sqlite").exists():
                    with closing(sqlite3.connect(root / "files.sqlite")) as file_db:
                        att_items.extend(
                            (fid, src, name)
                            for fid, src, name in file_db.execute(
                                "SELECT id,source,name FROM files WHERE source<>''"
                            )
                            if src in by_source and src not in red["redacted_turns"]
                        )
                if att_items:
                    mem_fts = sqlite3.connect(":memory:")
                    mem_fts.execute("CREATE VIRTUAL TABLE att_fts USING fts5(tokens)")
                    for i, (_fid, _src, name) in enumerate(att_items, 1):
                        mem_fts.execute(
                            "INSERT INTO att_fts(rowid, tokens) VALUES(?, ?)",
                            (i, index_text(name, lexicon=lex)),
                        )
                    for rid, _ in bm25_search(
                        mem_fts,
                        fts_table="att_fts",
                        query=query,
                        limit=limit_per_channel,
                        lexicon=lex,
                    ):
                        fid, src, name = att_items[rid - 1]
                        add_cand(
                            ScanCandidate(
                                cid=f"attachment:{fid}",
                                source=src,
                                target_type="attachment",
                                target_id=fid,
                                version=text_version(name),
                                text=f"附件文件名：{name}",
                                from_bm25=True,
                            )
                        )
                    mem_fts.close()
                    if q_vec is not None and client is not None:
                        try:
                            att_vecs = await client.embed([n for _, _, n in att_items])
                            sims = att_vecs @ q_vec
                            order = np.argsort(-sims, kind="stable")[:limit_per_channel]
                            for idx in order:
                                fid, src, name = att_items[int(idx)]
                                add_cand(
                                    ScanCandidate(
                                        cid=f"attachment:{fid}",
                                        source=src,
                                        target_type="attachment",
                                        target_id=fid,
                                        version=text_version(name),
                                        text=f"附件文件名：{name}",
                                        from_vector=True,
                                    )
                                )
                        except _SERVICE_ERRS:
                            vector_complete = False

    # 2. Derived business objects in tools.sqlite (only for evidence/live_objects filtering; originals untouched)
    tools_path = root / "tools.sqlite"
    if tools_path.exists():
        with closing(sqlite3.connect(tools_path)) as tdb:
            tdb.row_factory = sqlite3.Row
            migrate_tools_db(tdb, lexicon=lex)
            objs: list[tuple[str, str, str]] = []  # (obj_id, version, text)
            for table, fmt in (
                ("events", lambda r: f"日程 {r['day']} {r['start']} {r['title']}"),
                ("todos", lambda r: f"待办 {r['title']}"),
                ("notes", lambda r: f"笔记 {r['title']} {r['body']}"),
            ):
                if not _available(tdb, table):
                    continue
                for r in tdb.execute(f"SELECT * FROM {table} ORDER BY id"):
                    ver = hashlib.sha256(
                        json.dumps(dict(r), sort_keys=True, ensure_ascii=False).encode()
                    ).hexdigest()
                    oid = f"{table}:{r['id']}"
                    if object_versions is None or object_versions.get(oid) == ver:
                        objs.append((oid, ver, fmt(r)))
            if objs:
                mem_fts = sqlite3.connect(":memory:")
                mem_fts.execute("CREATE VIRTUAL TABLE obj_fts USING fts5(tokens)")
                for i, (_oid, _ver, txt) in enumerate(objs, 1):
                    mem_fts.execute(
                        "INSERT INTO obj_fts(rowid, tokens) VALUES(?, ?)",
                        (i, index_text(txt, lexicon=lex)),
                    )
                for rid, _ in bm25_search(
                    mem_fts, fts_table="obj_fts", query=query, limit=limit_per_channel, lexicon=lex
                ):
                    oid, ver, txt = objs[rid - 1]
                    add_cand(
                        ScanCandidate(
                            cid=f"object:{oid}",
                            source=oid,
                            target_type="object",
                            target_id=oid,
                            version=ver,
                            text=txt,
                            from_bm25=True,
                        )
                    )
                mem_fts.close()
                if q_vec is not None and client is not None:
                    try:
                        obj_vecs = await client.embed([t for _, _, t in objs])
                        sims = obj_vecs @ q_vec
                        order = np.argsort(-sims, kind="stable")[:limit_per_channel]
                        for idx in order:
                            oid, ver, txt = objs[int(idx)]
                            add_cand(
                                ScanCandidate(
                                    cid=f"object:{oid}",
                                    source=oid,
                                    target_type="object",
                                    target_id=oid,
                                    version=ver,
                                    text=txt,
                                    from_vector=True,
                                )
                            )
                    except _SERVICE_ERRS:
                        vector_complete = False

    return list(candidates.values()), vector_complete


async def _classify_candidates(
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


def enqueue_forget(db, root, forget_source, forgotten):
    """Stage source IDs and immutable object versions before any remote verification."""
    task_id = uuid4().hex
    now = time.time()
    db.execute(
        "INSERT INTO forget_tasks VALUES(?,?,?,?,?,?,'pending',?,?,?,0)",
        (
            task_id,
            "",
            "",
            "",
            "[]",
            forget_source,
            dump(
                [
                    {"key": f.key, "scope": f.scope, "value": f.value, "labels": f.labels}
                    for f in forgotten
                ]
            ),
            now,
            now,
        ),
    )
    db.execute(
        """INSERT INTO forget_targets SELECT ?,source,'turn',source,'' FROM web_turns
        WHERE status='done' AND updated<=? AND source NOT IN
        (SELECT source FROM redacted_turns WHERE target_type='request' AND status='redacted')""",
        (task_id, now),
    )
    db.execute("UPDATE conversations SET summary='',revision=revision+1 WHERE summary<>''")
    tools_path = root / "tools.sqlite"
    if tools_path.exists():
        with closing(sqlite3.connect(tools_path)) as tools:
            tools.row_factory = sqlite3.Row
            for table in ("notes", "todos", "events"):
                if not _available(tools, table):
                    continue
                for row in tools.execute(f"SELECT * FROM {table}"):
                    oid = f"{table}:{row['id']}"
                    ver = hashlib.sha256(
                        json.dumps(dict(row), sort_keys=True, ensure_ascii=False).encode()
                    ).hexdigest()
                    db.execute(
                        "INSERT INTO forget_targets VALUES(?,?,'object',?,?)",
                        (task_id, oid, oid, ver),
                    )
    return task_id


async def process_forget(
    root: Path | None,
    forget_source: str,
    forgotten: list[ForgottenFact],
    revoked_sources: set[str],
    *,
    client=None,
    usage=None,
    reranker=None,
    require_verification: bool = False,
    task_id: str | None = None,
) -> dict:
    """Execute Line 5 forgetting:
    1. Immediately redact deterministic provenance items (revoked sources, web_sources, web_advice).
    2. High-recall union scan (BM25 Top-50 ∪ Vector Top-50) over history, attachments, and evidence.
    3. Semantic verification (distinguishing restatement vs related); persist pending task on failure.
    4. Clear inspector traces.
    """
    if root is None:
        return {"redacted": 0, "pending": 0, "task_id": None}
    now = time.time()
    cp_path = root / "checkpoints.sqlite"
    from assistant.timeline import Timeline

    deterministic_sources = set(revoked_sources) | {forget_source}
    with closing(Timeline(root)) as timeline:
        cp_db = timeline.db
        affected_turns = _collect_deterministic_dependents(cp_db, deterministic_sources)
        affected_advice = {
            src
            for (src,) in cp_db.execute("SELECT source FROM web_advice")
            if src in affected_turns
        }
        all_det = _collect_deterministic_dependents(cp_db, affected_turns | affected_advice)
        with cp_db:
            for src in all_det:
                cp_db.execute(
                    "INSERT INTO redacted_turns(source, target_type, target_id, version, status, reason_id, created) "
                    "VALUES(?, ?, ?, '', 'redacted', ?, ?) "
                    "ON CONFLICT(source, target_type, target_id) DO UPDATE SET status='redacted', reason_id=excluded.reason_id",
                    (
                        src,
                        "request" if src in deterministic_sources else "turn",
                        src,
                        forget_source,
                        now,
                    ),
                )
            for src in affected_advice:
                cp_db.execute(
                    "INSERT INTO redacted_turns(source, target_type, target_id, version, status, reason_id, created) "
                    "VALUES(?, 'advice', ?, '', 'redacted', ?, ?) "
                    "ON CONFLICT(source, target_type, target_id) DO UPDATE SET status='redacted', reason_id=excluded.reason_id",
                    (src, src, forget_source, now),
                )
            # Invalidate conversation summaries and remove stale advice query cache.
            if all_det:
                cp_db.executemany(
                    "UPDATE conversations SET summary='', revision=revision+1 "
                    "WHERE id IN (SELECT conversation FROM web_turns WHERE source=?)",
                    [(s,) for s in all_det],
                )
                cp_db.executemany(
                    "DELETE FROM web_advice_query WHERE source=?",
                    [(s,) for s in all_det],
                )

    # Also invalidate dreams.sqlite insights referencing forgotten facts or revoked sources.
    dreams_path = root / "dreams.sqlite"
    if dreams_path.exists():
        try:
            with closing(sqlite3.connect(dreams_path)) as ddb:
                if _available(ddb, "insights"):
                    bad_sigs = []
                    fact_keys = {f"fact:{f.fact_id}" for f in forgotten if f.fact_id}
                    for sig, raw_refs in ddb.execute(
                        "SELECT signature, refs FROM insights"
                    ).fetchall():
                        try:
                            refs = json.loads(raw_refs or "{}")
                        except ValueError:
                            continue
                        if any(k in fact_keys for k in refs):
                            bad_sigs.append((sig,))
                    if bad_sigs:
                        with ddb:
                            ddb.executemany("DELETE FROM insights WHERE signature=?", bad_sigs)
        except sqlite3.Error:
            pass

    inspector.clear(root)

    if not forgotten:
        return {"redacted": len(all_det), "pending": 0, "task_id": None}

    if usage is not None or require_verification:
        if task_id is None:
            with closing(sqlite3.connect(cp_path)) as db, db:
                task_id = enqueue_forget(db, root, forget_source, forgotten)
        result = await resume_forget_tasks(
            root, client=client, usage=usage, reranker=reranker, only=task_id
        )
        return {
            "redacted": len(all_det) + result["redacted"],
            "pending": result["remaining"],
            "task_id": task_id if result["remaining"] else None,
        }

    candidates, _ = await _gather_union_candidates(root, forgotten, client=client, cutoff_time=now)
    redacted_count = len(all_det)
    if usage is None and not require_verification:
        # Headless/offline unit test mode without LLM verifier: only redact direct matches.
        confirmed = [c for c in candidates if _heuristic_direct_match(forgotten, c)]
        if confirmed:
            with closing(sqlite3.connect(cp_path)) as cp_db, cp_db:
                for c in confirmed:
                    cp_db.execute(
                        "INSERT INTO redacted_turns(source, target_type, target_id, version, status, reason_id, created) "
                        "VALUES(?, ?, ?, ?, 'redacted', ?, ?) "
                        "ON CONFLICT(source, target_type, target_id) DO UPDATE SET status='redacted', version=excluded.version",
                        (c.source, c.target_type, c.target_id, c.version, forget_source, now),
                    )
                    if c.target_type in ("turn", "request"):
                        cp_db.execute(
                            "UPDATE conversations SET summary='', revision=revision+1 "
                            "WHERE id IN (SELECT conversation FROM web_turns WHERE source=?)",
                            (c.source,),
                        )
            redacted_count += len(confirmed)
        return {"redacted": redacted_count, "pending": 0, "task_id": None}


async def resume_forget_tasks(
    root: Path, *, client=None, usage=None, reranker=None, only=None
) -> dict:
    cp_path = root / "checkpoints.sqlite"
    result = {
        "processed": 0,
        "completed": 0,
        "restored": 0,
        "redacted": 0,
        "remaining": pending_forget_count(root),
    }
    if not result["remaining"] or usage is None or client is None:
        return result
    with closing(sqlite3.connect(cp_path)) as db:
        db.row_factory = sqlite3.Row
        tasks = db.execute(
            "SELECT * FROM forget_tasks WHERE status='pending' AND (? IS NULL OR id=?) ORDER BY created",
            (only, only),
        ).fetchall()
        for task in tasks:
            tid = task["id"]
            result["processed"] += 1
            facts = [ForgottenFact(**item) for item in json.loads(task["pending_items"])]
            versions = dict(
                db.execute(
                    "SELECT target_id,version FROM forget_targets WHERE task_id=? AND target_type='object'",
                    (tid,),
                )
            )
            try:
                candidates, complete = await _gather_union_candidates(
                    root,
                    facts,
                    client,
                    cutoff_time=task["created"],
                    object_versions=versions,
                )
                if not complete:
                    raise AssistantError("遗忘扫描尚未完成")
                with db:
                    if not db.execute(
                        "UPDATE forget_tasks SET updated=? WHERE id=? AND status='pending'",
                        (time.time(), tid),
                    ).rowcount:
                        continue
                    db.execute("DELETE FROM forget_targets WHERE task_id=?", (tid,))
                    db.executemany(
                        "INSERT OR IGNORE INTO forget_targets VALUES(?,?,?,?,?)",
                        [
                            (tid, c.source, c.target_type, c.target_id, c.version)
                            for c in candidates
                        ],
                    )
                decisions = await _classify_candidates(
                    facts, candidates, usage=usage, reranker=reranker
                )
            except _SERVICE_ERRS:
                with db:
                    db.execute(
                        "UPDATE forget_tasks SET attempts=attempts+1,updated=? WHERE id=?",
                        (time.time(), tid),
                    )
                continue
            with db:
                if not db.execute(
                    "UPDATE forget_tasks SET status='done',fact_key='',fact_scope='',fact_value='',labels='[]',pending_items='[]',updated=? WHERE id=? AND status='pending'",
                    (time.time(), tid),
                ).rowcount:
                    continue
                for c in candidates:
                    if decisions[c.cid]:
                        db.execute(
                            "INSERT OR REPLACE INTO redacted_turns VALUES(?,?,?,?,'redacted',?,?)",
                            (
                                c.source,
                                c.target_type,
                                c.target_id,
                                c.version,
                                task["forget_source"],
                                time.time(),
                            ),
                        )
                        result["redacted"] += 1
                    else:
                        result["restored"] += 1
                db.execute("DELETE FROM forget_targets WHERE task_id=?", (tid,))
                result["completed"] += 1
            inspector.clear(root)
    result["remaining"] = pending_forget_count(root)
    return result
