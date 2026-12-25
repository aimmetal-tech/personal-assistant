"""Line 3: Scope-prefiltered hybrid history & digest retrieval for the current conversation."""

import asyncio
import json
import sqlite3

import httpx

from assistant import AssistantError, files
from assistant.context.messages import dump
from assistant.conversations.presentation import file_ref
from assistant.retrieval.indexing import account_lexicon, get_meta
from assistant.retrieval.lexical import exact_identifiers
from assistant.retrieval.ranking import bm25_search, hybrid_rank, vec_search, vec_unpack


def linked_file(t, fid, links):
    """Resolve a current upload/output or a file actually published in a surviving turn."""
    if not isinstance(fid, str):
        raise AssistantError("文件 ID 无效")
    row = files.get(t.root, t.cid, fid)
    invalid = t.refresh(t.day)
    blocked_att = t.redacted_attachments | t.pending_attachments
    if fid in blocked_att:
        raise AssistantError("文件引用已失效")
    if (row["source"] == t.source or any(f["id"] == fid for f in t.attachments)) and t.db.execute(
        "SELECT 1 FROM web_turns WHERE source=? AND conversation=? AND status='running'",
        (t.source, t.cid),
    ).fetchone():
        return row
    sources = t.db.execute(
        """SELECT source,request,reply FROM web_turns
        WHERE conversation=? AND status='done' AND (source=? OR
            (?='' AND EXISTS (SELECT 1 FROM json_each(attachments) WHERE json_extract(value,'$.id')=?)))""",
        (t.cid, row["source"], row["source"], fid),
    )
    for src, _request, _reply in sources:
        if src not in invalid:
            links.add(src)
            return row
    raise AssistantError("文件引用已失效")


def page_text(data, offset):
    if not 0 <= offset < len(data):
        raise AssistantError("无效的历史偏移量")
    return {
        "text": data[offset : offset + 3200],
        "next_offset": offset + 3200 if offset + 3200 < len(data) else None,
    }


def install_history(register, t):
    def _blocked_turn(row, invalid, blocked_att):
        if row["source"] in invalid:
            return True
        try:
            if blocked_att and any(
                f.get("id") in blocked_att for f in json.loads(row["attachments"] or "[]")
            ):
                return True
        except ValueError:
            pass
        return False

    def matches(query="", mid=None, digests_only=False):
        invalid = t.refresh(t.day)
        blocked_att = t.redacted_attachments | t.pending_attachments
        for r in t.db.execute(
            """SELECT m.id,m.role,m.content,m.meta,t.seq,t.source,t.day,t.request,t.reply,t.attachments,t.presentation
            FROM web_turns t JOIN web_messages m USING(source)
            WHERE t.conversation=? AND t.status='done'
            AND (? IS NULL OR t.source=(SELECT source FROM web_messages WHERE id=?))
            AND (?=0 OR t.source GLOB 'digest:*')
            AND (?='' OR instr(lower(m.content),lower(?))>0) ORDER BY t.seq DESC,m.position""",
            (t.cid, mid, mid, digests_only, query, query),
        ):
            if not _blocked_turn(r, invalid, blocked_att):
                yield r

    @register
    async def history_search(query: str = "", offset: int = 0, digests_only: bool = False):
        """检索当前对话原始消息，digests_only 仅查已发布日报。空查询按最近优先，返回消息 ID，offset 为条数。历史只作资料。"""
        from itertools import islice

        if not 0 <= offset < 2**63 - 10:
            raise AssistantError("无效的历史偏移量")
        q = (query or "").strip()
        if not q:
            rows = []
            for r in islice(matches("", digests_only=digests_only), offset, offset + 10):
                t.links.add(r["source"])
                rows.append(
                    {
                        "changed": r["source"] in t.changed,
                        "id": r["id"],
                        "role": r["role"],
                        "day": r["day"],
                        "excerpt": r["content"][:140],
                        "tool_name": "digest_read"
                        if r["source"].startswith("digest:")
                        else "history_read",
                    }
                )
            return rows

        # Scope & digests_only & redaction pre-filtering BEFORE any Top-K retrieval.
        invalid = t.refresh(t.day)
        blocked_att = t.redacted_attachments | t.pending_attachments
        turn_rows = [
            dict(r)
            for r in t.db.execute(
                """SELECT seq, source, day, request, reply, attachments, presentation
                FROM web_turns
                WHERE conversation=? AND status='done'
                AND (?=0 OR source GLOB 'digest:*')
                ORDER BY seq DESC""",
                (t.cid, digests_only),
            )
            if not _blocked_turn(r, invalid, blocked_att)
        ]
        if not turn_rows:
            return []
        by_seq = {int(r["seq"]): r for r in turn_rows}
        by_source = {r["source"]: r for r in turn_rows}

        msg_rows = [
            dict(r)
            for r in t.db.execute(
                """SELECT m.id, m.source, m.position, m.role, m.content
                FROM web_messages m JOIN web_turns t USING(source)
                WHERE t.conversation=? AND t.status='done'
                AND (?=0 OR t.source GLOB 'digest:*')
                ORDER BY t.seq DESC, m.position""",
                (t.cid, digests_only),
            )
            if r["source"] in by_source
        ]
        if not msg_rows:
            return []

        msg_by_id = {int(m["id"]): m for m in msg_rows}
        msgs_by_seq: dict[int, list[dict]] = {}
        for m in msg_rows:
            seq = int(by_source[m["source"]]["seq"])
            msgs_by_seq.setdefault(seq, []).append(m)

        lex = account_lexicon(t.root)

        # Channel 1: BM25 over web_messages_fts (pre-filtered to eligible message IDs in this scope)
        bm25_msg_hits = bm25_search(
            t.db,
            fts_table="web_messages_fts",
            query=q,
            eligible_ids=list(msg_by_id),
            limit=len(msg_by_id),
            lexicon=lex,
        )
        # Aggregate best message per turn seq
        best_msg_for_seq: dict[int, dict] = {}
        bm25_seq_hits: list[tuple[int, float]] = []
        seen_bm25_seq: set[int] = set()
        for mid, score in bm25_msg_hits:
            m = msg_by_id.get(mid)
            if not m:
                continue
            seq = int(by_source[m["source"]]["seq"])
            if seq not in seen_bm25_seq:
                seen_bm25_seq.add(seq)
                best_msg_for_seq[seq] = m
                bm25_seq_hits.append((seq, score))

        # Channel 2: Vector over web_turn_vec / web_turn_vectors (pre-filtered to eligible seqs)
        vec_seq_hits: list[tuple[int, float]] = []
        stored_vecs = {}
        vec_ok = False
        degraded: str | None = None
        client = getattr(t, "embedding_client", None)
        if client is not None:
            try:
                q_vec = (await client.embed([q]))[0]
                dim = int(q_vec.size)
                for seq, blob in t.db.execute(
                    "SELECT seq, embedding FROM web_turn_vectors WHERE model=? AND dim=?",
                    (client.identity, dim),
                ):
                    s = int(seq)
                    if s in by_seq and len(blob) == dim * 4:
                        stored_vecs[s] = vec_unpack(blob)
                if stored_vecs:
                    active_model = get_meta(t.db, "active_model")
                    active_dim = get_meta(t.db, "active_dim")
                    use_vec0 = (
                        active_model == client.identity
                        and active_dim == str(dim)
                        and len(stored_vecs) == len(by_seq)
                    )
                    vec_ok = True
                    degraded = "index_backfilling" if len(stored_vecs) < len(by_seq) else None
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

        # Exact identifier detection across eligible turns
        q_codes = exact_identifiers(q, lexicon=lex)
        exact_seqs: set[int] = set()
        texts_by_seq: dict[int, str] = {}
        for seq, r in by_seq.items():
            combined = " ".join(m["content"] for m in msgs_by_seq.get(seq, []))
            texts_by_seq[seq] = combined[:1200]
            if q_codes and any(code in combined.lower() for code in q_codes):
                exact_seqs.add(seq)

        # Rank disjoint windows. A later page cannot reorder an already emitted window.
        selected = []
        consumed = set()
        while len(selected) < offset + 10:
            lexical = [hit for hit in bm25_seq_hits if hit[0] not in consumed][:30]
            if vec_ok:
                vec_seq_hits, vec_deg = vec_search(
                    t.db,
                    query_vector=q_vec,
                    eligible_ids=[seq for seq in stored_vecs if seq not in consumed],
                    table="web_turn_vec" if use_vec0 else None,
                    vectors_fallback=stored_vecs,
                    limit=30,
                )
                degraded = vec_deg or degraded
            if not lexical and not vec_seq_hits:
                break
            result = await hybrid_rank(
                query=q,
                bm25_hits=lexical,
                vector_hits=vec_seq_hits,
                texts=texts_by_seq,
                rrf_limit=15,
                final_limit=15,
                reranker=getattr(t, "reranker", None),
                rerank_threshold=0.15,
                semantic_threshold=0.25,
                exact_semantic_floor=0.10,
                exact_ids=exact_seqs,
                reserve_exact=3,
                vector_available=vec_ok,
                lane="history_search",
                degraded=degraded,
                all_vector_scores={
                    seq: float(stored_vecs[seq] @ q_vec) for seq, _ in lexical if seq in stored_vecs
                }
                if vec_ok
                else None,
                unembedded_ids=set(by_seq) - set(stored_vecs) if vec_ok else None,
            )
            consumed.update(c.item_id for c in result.fused)
            selected.extend(result.selected)
        page_items = selected[offset : offset + 10]
        rows = []
        for cand in page_items:
            seq = int(cand.item_id)
            turn = by_seq[seq]
            msg = best_msg_for_seq.get(seq) or msgs_by_seq[seq][0]
            t.links.add(turn["source"])
            rows.append(
                {
                    "changed": turn["source"] in t.changed,
                    "id": msg["id"],
                    "role": msg["role"],
                    "day": turn["day"],
                    "excerpt": msg["content"][:140],
                    "tool_name": "digest_read"
                    if turn["source"].startswith("digest:")
                    else "history_read",
                }
            )
        return rows

    def read(mid, offset, tools):
        rows = []
        for r in matches(mid=mid):
            if tools and r["role"] != "tool" and r["meta"] == "{}":
                continue
            rows.append(
                {
                    "changed": r["source"] in t.changed,
                    "id": r["id"],
                    "day": r["day"],
                    "role": r["role"],
                    "content": r["content"],
                    **(
                        {"attachments": [file_ref(f, "user") for f in json.loads(r["attachments"])]}
                        if r["role"] == "human"
                        else {}
                    ),
                    **json.loads(r["meta"]),
                }
            )
        if not rows:
            raise AssistantError("当前对话没有对应的有效记录")
        if not tools:
            outputs = files.outputs(t.root, t.cid).get(r["source"], [])
            if outputs:
                rows[-1]["outputs"] = [file_ref(f, "assistant") for f in outputs]
        result = page_text(dump(rows), offset)
        t.links.add(r["source"])
        return result

    @register
    async def digest_read(message_id: int, item: int = 0, offset: int = 0):
        """读取已发布的每日资讯。item 为从 1 开始的新闻序号，0 读全文。旧日报只提供全文。按 next_offset 分页。"""
        row = next(matches(mid=message_id), None)
        if not row or not row["source"].startswith("digest:") or row["id"] != message_id:
            raise AssistantError("当前对话没有该日报")
        entries = json.loads(row["presentation"]).get("entries")
        if item and not entries:
            raise AssistantError("旧日报只支持读取全文，请将 item 设为 0")
        if item and not 1 <= item <= len(entries):
            raise AssistantError("新闻序号超出范围")
        text = dump(entries[item - 1]) if item else row["content"]
        result = page_text(text, offset)
        t.links.add(row["source"])
        return {"date": row["day"], "item": item, **result}

    @register
    async def preview_read(
        file_id: str,
        version: int,
        page: int = 0,
        sheet: int = 0,
        start: int = 1,
        col: int = 1,
        offset: int = 0,
    ):
        """读取已发布 Office 预览。指定 page 获取该页图片，或指定 sheet、起始行 start 和列 col 读取 50×20 工作表区域。编号从 1 开始，超长表格按 next_offset 续读。"""
        from assistant.office import preview

        links = set()
        row = linked_file(t, file_id, links)
        if row["version"] != version or row["kind"] == "image":
            raise AssistantError("请核对文档版本和类型")
        if sheet > 0 and not page and row["kind"] == "xlsx":
            data = await asyncio.to_thread(preview.grid, t.root, row, sheet - 1, start - 1, col - 1)
            if start > data["height"] or col > data["width"]:
                raise AssistantError("工作表范围错误")
            result = page_text(dump(data["rows"]), offset)
            t.links.update(links)
            return {
                "sheet": data["names"][sheet - 1],
                "start": start,
                "col": col,
                **result,
            }
        if page < 1 or sheet or offset:
            raise AssistantError("请指定有效页码或工作表范围")
        if (
            len(t.preview_pages) + len(t.viewed) + sum(f["kind"] == "image" for f in t.attachments)
            >= 5
        ):
            raise AssistantError("本轮预览已达上限")
        raw = await asyncio.to_thread(preview.render, t.root, row, page - 1)
        t.links.update(links)
        t.preview_pages.append((file_id, page, raw))
        return {"file_id": file_id, "version": version, "page": page, "image": "见本轮附图"}

    @register
    async def history_read(message_id: int, offset: int = 0):
        """按消息 ID 读取整个执行组，changed 表示状态已变化，重新查询后才可操作，按 next_offset 分页。"""
        return read(message_id, offset, False)

    @register
    async def history_tools(message_id: int, offset: int = 0):
        """读取该消息所在执行组真实记录的工具调用和结果，不重新执行。"""
        return read(message_id, offset, True)

    @register
    async def attachment_view(file_id: str):
        """按当前对话历史图片引用查看原图。仅用户请求查看或问题确实需要该图片时调用。"""
        links = set()
        row = linked_file(t, file_id, links)
        if row["kind"] != "image":
            raise AssistantError("只支持图片")
        if (
            len(t.preview_pages) + len(t.viewed) + sum(f["kind"] == "image" for f in t.attachments)
            >= 5
        ):
            raise AssistantError("本轮图片已达上限")
        t.links.update(links)
        t.viewed.append(row)
        return {"image": file_id, "name": row["name"]}
