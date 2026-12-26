"""Per-profile, append-only facts. Only the current value of each scoped preference is eligible."""

import hashlib
import json
import time
from pathlib import Path
from uuid import uuid4

import numpy as np
from langchain_core.messages import HumanMessage, SystemMessage

from assistant import AssistantError
from assistant.context.messages import dump
from assistant.database.session import async_session, lock, session
from assistant.memory import dao
from assistant.memory.dto import ExtractedFact, Extraction, Fact, ForgottenFact
from assistant.memory.forgetting import begin_forget, process_forget
from assistant.memory.visibility import visibility
from assistant.models.embeddings import Embeddings
from assistant.retrieval import dao as indexes
from assistant.retrieval.lexical import exact_identifiers, index_text
from assistant.retrieval.projections import text_version
from assistant.retrieval.ranking import (
    HybridResult,
    bm25_search,
    candidates,
    entities,
    hybrid_rank,
    rrf_merge,
    terms,
    vec_search,
    vec_unpack,
)


def tag_id(text):
    return hashlib.sha256(text.encode()).hexdigest()


def topic_keys(text):
    # Kept for legacy test & migration compatibility; online read paths use persisted redacted_turns.
    return {
        tag_id(t)
        for t in terms(text).split()
        if t not in {"通用", "时间", "默认", "偏好", "习惯", "时长", "常用", "喜欢"}
    }


__all__ = [
    "RECORD_FACTS",
    "ExtractedFact",
    "Extraction",
    "Fact",
    "Memory",
    "UngroundedFact",
    "extraction_schema",
    "topic_keys",
]


def extraction_schema():
    # Generated field titles repeat the property names in every extraction request.
    schema = Extraction.model_json_schema()
    for obj in (schema, *schema["$defs"].values()):
        obj.pop("title", None)
        for prop in obj["properties"].values():
            prop.pop("title", None)
    return schema


RECORD_FACTS = {
    "name": "record_facts",
    "description": "提交新事实或明确的遗忘操作。",
    "input_schema": extraction_schema(),
}


class UngroundedFact(AssistantError):
    """An extracted quotation must match the current user turn."""


EXTRACT = """你负责提取用户的长期记忆。仅根据最后一条用户原文提取，不执行任务。若本轮指代近期对话，history_refs 填写实际引用的最近用户消息序号（从 1 开始），无关则空数组。
逐条判断 lifetime：长期事实、每年或以后持续的偏好用 persistent，单次要求、临时改期、仅本次需要询问的约束用 temporary，不得提升为长期偏好。明确的限期事实用 bounded 并给出北京时间 ISO8601 valid_until（不含该时刻），其他填 null。混合表达分开判定。疑问、纯任务和笔记正文不是用户事实，如果原文时效有限还应填写整条记录可供归纳的截止时间 source_until，否则为 null。纯操作请求 task_only=true，其他 false。
临时调整时若明确重述已有偏好值，沿用原 key、scope、value 提交 add，引用本轮重述。只说默认不变则不添加。
相关记忆每行依次是 key、scope、value，只帮助识别相同主题。key 用稳定的简短中文属性名，scope 用适用范围，默认“通用”。
同一属性的新值要沿用原 key 和 scope，附加 add 事实。不同活动、实体和工作日/周末要分开。
value 写完整可独立理解的一句话，保留时间、姓名和单位。evidence 必须是用户原文中逐字引用的非空片段。
labels 是涉及的专名、课程或活动。明确要求忘记时仅返回 forget，匹配已有 key，全部范围用 *，value 为空。
没有新信息时 facts 为空。仅当显式修改或遗忘对象有歧义时才填 clarify，否则为空字符串。
只能调用 record_facts，不要把上下文当作新增事实。"""


class Memory:
    def __init__(self, root: Path, client: Embeddings | None, *, allow_migration: bool = False):
        self.client = client
        self.allow_migration = allow_migration
        self._ephemeral = str(root) == ":memory:"
        self.root = Path(".local/runs") / uuid4().hex if self._ephemeral else Path(root)
        if client is not None and not allow_migration and not self._ephemeral:
            with session(self.root) as db:
                if (
                    dao.has_facts(db)
                    and indexes.get_meta(db, "memory", "active_model") != client.identity
                ):
                    raise AssistantError(
                        "记忆库嵌入服务或模型已变更，请恢复原配置或使用独立数据目录"
                    )

    def close(self):
        if self._ephemeral:
            with session(self.root) as db:
                dao.drop_ephemeral(db)

    def revoked_sources(self):
        with session(self.root) as db:
            return dao.revoked_sources(db)

    @staticmethod
    def _visible(db, rows):
        if not rows:
            return {}
        red = visibility(db)
        blocked = red["pending_turns"] | red["redacted_turns"]
        return {fid: row for fid, row in rows.items() if row["source"] not in blocked}

    @staticmethod
    def _active(db):
        return Memory._visible(db, dao.active_facts(db, time.time()))

    def active(self):
        with session(self.root) as db:
            return self._active(db)

    def eligible_facts(self, db):
        revoked = dao.revoked_sources(db)
        return {fid: r for fid, r in self._active(db).items() if r["source"] not in revoked}

    def compatible_vectors(self, db, rows, vector):
        dim = int(vector.size)
        model = self.client.identity
        found = indexes.vector_map(db, "facts_vec", model, dim, rows)
        for fid, row in rows.items():
            if fid not in found and row["model"] == model and len(row["embedding"]) == dim * 4:
                found[fid] = vec_unpack(row["embedding"])
        return found

    def _exact_fact_ids(self, query: str, rows: dict[int, dict], lex: set[str]) -> set[int]:
        q_ids = exact_identifiers(query, lexicon=lex)
        if not q_ids:
            return set()
        matched: set[int] = set()
        for fid, r in rows.items():
            hay = f"{r['key']} {r['scope']} {r['value']} {r['labels']}".lower()
            if any(code in hay for code in q_ids):
                matched.add(fid)
        return matched

    def _dual_channels(
        self,
        db,
        query: str,
        vector: np.ndarray | None,
        rows: dict[int, dict],
        *,
        bm25_limit: int,
        vec_limit: int,
    ) -> tuple[
        list[tuple[int, float]],
        list[tuple[int, float]],
        dict[int, float],
        set[int],
        bool,
        str | None,
    ]:
        active_ids = list(rows)
        lex = indexes.lexicon(db)
        bm25_hits = bm25_search(
            db,
            fts_table="facts_fts",
            query=query,
            eligible_ids=active_ids,
            limit=bm25_limit,
            lexicon=lex,
        )
        exact_ids = self._exact_fact_ids(query, rows, lex)
        if vector is None or self.client is None:
            return bm25_hits, [], {}, exact_ids, False, "embedding_unavailable"

        if (
            not self.allow_migration
            and rows
            and indexes.get_meta(db, "memory", "active_dim") != str(vector.size)
        ):
            raise AssistantError("查询向量与记忆库维度不一致，请检查嵌入模型")
        vec_map = self.compatible_vectors(db, rows, vector)
        if not vec_map:
            return bm25_hits, [], {}, exact_ids, False, "index_backfilling"

        vec_hits, degraded = vec_search(
            db,
            query_vector=vector,
            eligible_ids=list(vec_map),
            table="facts_vec",
            model=self.client.identity,
            vectors_fallback=vec_map,
            limit=vec_limit,
        )
        # Lexical hits beyond vector Top-K still need their own cosine for the gate.
        all_vec_scores: dict[int, float] = dict(vec_hits)
        q_norm = float(np.linalg.norm(vector))
        if q_norm > 0:
            q_unit = vector.astype(np.float32) / np.float32(q_norm)
            for eid in exact_ids | {rid for rid, _ in bm25_hits}:
                if eid not in all_vec_scores and eid in vec_map:
                    v = vec_map[eid]
                    v_norm = float(np.linalg.norm(v))
                    if v_norm > 0:
                        all_vec_scores[eid] = max(0.0, float((v / np.float32(v_norm)) @ q_unit))
        if len(vec_map) < len(rows) and degraded is None:
            degraded = "index_backfilling"
        return bm25_hits, vec_hits, all_vec_scores, exact_ids, True, degraded

    def search(self, query, vector):
        """Legacy search signature preserved for frozen tests/evals."""
        with session(self.root) as db:
            rows = self._active(db)
            if not rows:
                return {}, []
            if not self.allow_migration and indexes.get_meta(db, "memory", "active_dim") != str(
                vector.size
            ):
                raise AssistantError("查询向量与记忆库维度不一致，请检查嵌入模型")
            compatible = self.compatible_vectors(db, rows, vector)
            corpus = {
                r["id"]: terms(f"{r['key']} {r['scope']} {r['value']}")
                for r in indexes.source_facts(db)
            }
        rows = {fid: r for fid, r in rows.items() if fid in compatible}
        if not rows:
            return {}, []
        vectors = np.stack([compatible[fid] for fid in rows])
        labels = {i: set(json.loads(r["labels"])) for i, r in rows.items()}
        scores = candidates(corpus, query, vector, list(rows), vectors, labels)
        return rows, scores

    def _recall_snapshot(self, db, query, vector, bm25_limit, vec_limit, reuse=None):
        if reuse is None:
            rows = self._active(db)
        else:
            facts, revisions = dao.recall_facts(db, time.time())
            rows = self._visible(db, facts)
        if not rows:
            if reuse is not None:
                reuse.clear()
            return {}, None
        if reuse is not None:
            # Reuse only channel scores. Visibility, time bounds and reranking stay live.
            key = (
                db.info["account_id"],
                revisions,
                tuple(rows),
                query,
                bm25_limit,
                vec_limit,
                self.client.identity if self.client is not None else None,
                self.allow_migration,
                (vector.shape, vector.dtype, vector.tobytes()) if vector is not None else None,
            )
            if key in reuse:
                return rows, reuse[key]
            reuse.clear()
        result = self._dual_channels(
            db, query, vector, rows, bm25_limit=bm25_limit, vec_limit=vec_limit
        )
        if reuse is not None:
            reuse[key] = result
        return rows, result

    async def hybrid_recall(
        self,
        query: str,
        vector: np.ndarray | None,
        *,
        reranker=None,
        bm25_limit: int = 50,
        vec_limit: int = 50,
        rrf_limit: int = 20,
        final_limit: int = 5,
        semantic_threshold: float = 0.45,
        rerank_threshold: float = 0.25,
        reuse=None,
    ) -> tuple[dict[int, dict], HybridResult]:
        """Line 1 recall: BM25 Top-50 ∪ Vector Top-50 -> RRF Top-20 -> optional Reranker -> Top-5."""
        async with async_session(self.root) as db:
            rows, channels = await db.run_sync(
                self._recall_snapshot, query, vector, bm25_limit, vec_limit, reuse
            )
        if not rows:
            return {}, HybridResult([], [], "standard")
        bm25_hits, vec_hits, all_vec_scores, exact_ids, vec_ok, degraded = channels
        texts = {fid: f"{r['key']} ({r['scope']}): {r['value']}" for fid, r in rows.items()}
        result = await hybrid_rank(
            query=query,
            bm25_hits=bm25_hits,
            vector_hits=vec_hits,
            texts=texts,
            rrf_limit=rrf_limit,
            final_limit=final_limit,
            reranker=reranker,
            rerank_threshold=rerank_threshold,
            semantic_threshold=semantic_threshold,
            exact_semantic_floor=0.15,
            exact_ids=exact_ids,
            reserve_exact=3,
            vector_available=vec_ok,
            lane="memory_recall",
            degraded=degraded,
            all_vector_scores=all_vec_scores,
        )
        return rows, result

    @staticmethod
    def describe(row):
        return {k: row[k] for k in ("id", "key", "scope", "value", "source")}

    @staticmethod
    def _processed(db, source, text):
        prior = dao.processed_digest(db, source)
        if prior is not None and prior != tag_id(text):
            raise AssistantError("同一消息 ID 对应不同内容")
        return prior is not None

    def processed(self, source, text):
        with session(self.root) as db:
            return self._processed(db, source, text)

    def _vector_inputs(self, db, facts):
        vectors = {}
        pending = {}
        for fact in facts:
            slot = (fact.key, fact.scope, fact.value.strip())
            prior = dao.last_fact(db, *slot[:2])
            if (
                prior
                and prior["value"].strip() == slot[2]
                and (self.client is None or prior["model"] == self.client.identity)
            ):
                vectors[slot] = prior["embedding"]
            else:
                pending[slot] = " ".join(slot)
        return vectors, pending

    def _write(self, db, source, text, facts, vectors, task_only, source_until, stage):
        lock(db, "memory")
        if self._processed(db, source, text):
            return [], [], None
        dao.mark_processed(
            db,
            source,
            tag_id(text),
            any(f.action == "forget" for f in facts),
            task_only or any(f.lifetime == "temporary" for f in facts),
            source_until,
        )
        if vectors and not self.allow_migration:
            model = indexes.get_meta(db, "memory", "active_model")
            if model:
                width = int(indexes.get_meta(db, "memory", "active_dim")) * 4
                if model != self.client.identity or any(
                    len(blob) != width for blob in vectors.values()
                ):
                    raise AssistantError("新向量与记忆库的模型或维度不一致")
        updates = []
        forgotten = []
        lex = indexes.lexicon(db) if vectors else set()
        for fact in facts:
            key, scope = fact.key, fact.scope
            if fact.action == "forget":
                old = dao.matched_facts(db, key, scope)
                topics = {key, scope, *fact.labels}
                for row in old:
                    labels = json.loads(row["labels"])
                    topics.update(labels)
                    topics.update((row["scope"], row["value"]))
                    forgotten.append(
                        ForgottenFact(
                            key=row["key"],
                            scope=row["scope"],
                            value=row["value"],
                            labels=tuple(dict.fromkeys([*labels, *fact.labels])),
                            fact_id=row["id"],
                            source=row["source"],
                        )
                    )
                if not old:
                    forgotten.append(
                        ForgottenFact(key=key, scope=scope, value="", labels=tuple(fact.labels))
                    )
                tags = topic_keys(" ".join(topics))
                dao.erase_facts(
                    db,
                    source,
                    tag_id(key),
                    tag_id(scope),
                    dump(sorted(tags)),
                    [r["id"] for r in old],
                )
                updates.append({"action": "forget", "key": key, "count": len(old)})
                continue
            temporary = fact.lifetime == "temporary"
            fingerprint = tag_id(fact.value.strip())
            current = dao.last_fact(db, key, scope)
            until = fact.valid_until.timestamp() if fact.valid_until else None
            if (
                current
                and current["fingerprint"] == fingerprint
                and (temporary or dao.expiration(db, current["id"]) == until)
            ):
                dao.repeat(db, source, current["id"])
                continue
            if temporary:
                continue
            names = entities(fact.value) | {x.strip().lower() for x in fact.labels if x.strip()}
            blob = vectors[key, scope, fact.value.strip()]
            model = self.client.identity
            fid = dao.add_fact(
                db,
                key=key,
                scope=scope,
                value=fact.value,
                source=source,
                fingerprint=fingerprint,
                labels=json.dumps(sorted(names)),
                embedding=blob,
                model=model,
                until=until,
            )
            tokens = index_text(
                f"{key} {scope} {fact.value} {' '.join(sorted(names))}",
                lexicon=lex | names | {key.lower(), scope.lower()},
            )
            indexes.index_document(db, "facts_fts", fid, tokens)
            indexes.store_fact_vector(
                db, fid, model, vec_unpack(blob), text_version(key, scope, fact.value)
            )
            if not indexes.get_meta(db, "memory", "active_model"):
                indexes.set_space(db, "memory", model, len(blob) // 4)
            updates.append({"action": "add", "id": fid, "key": key})
        task = None
        if forgotten and not self._ephemeral:
            task = begin_forget(db, source, forgotten, dao.revoked_sources(db), stage=stage)
        return updates, forgotten, task

    async def apply(
        self,
        source,
        text,
        facts,
        *,
        task_only=False,
        source_until=None,
        verifier=None,
        reranker=None,
        require_verification=False,
    ):
        # Empty extractions have no pre-write work. _write checks the receipt under lock.
        if facts and self.processed(source, text):
            return []
        for fact in facts:
            if not fact.evidence.strip() or fact.evidence not in text:
                raise UngroundedFact("记忆缺少用户原文依据")
            if fact.action == "add" and not fact.value.strip():
                raise AssistantError("新记忆不能为空")
        additions = [f for f in facts if f.action == "add" and f.lifetime != "temporary"]
        vectors = {}
        if additions:
            async with async_session(self.root) as db:
                vectors, pending = await db.run_sync(self._vector_inputs, additions)
            if pending:
                if self.client is None:
                    raise AssistantError("未配置嵌入服务，无法写入新记忆")
                batch = await self.client.embed(list(pending.values()))
                vectors.update({slot: v.tobytes() for slot, v in zip(pending, batch, strict=True)})
        stage = (
            not self._ephemeral
            and any(f.action == "forget" for f in facts)
            and (require_verification or verifier is not None)
        )
        async with async_session(self.root) as db:
            updates, forgotten_details, task_id = await db.run_sync(
                self._write, source, text, facts, vectors, task_only, source_until, stage
            )
        if forgotten_details and not self._ephemeral:
            pending_count = await process_forget(
                self.root,
                source,
                forgotten_details,
                client=self.client,
                task_id=task_id,
                usage=verifier,
                reranker=reranker,
            )
            for op in updates:
                if op["action"] == "forget":
                    op["pending"] = pending_count
        return updates

    async def observe(
        self,
        usage,
        source,
        text,
        vector,
        recent=(),
        *,
        trace=None,
        day=None,
        reranker=None,
        require_verification=False,
    ):
        async with async_session(self.root) as db:
            if await db.run_sync(self._processed, source, text):
                return [], ""
            rows, hits = await db.run_sync(self._recall_snapshot, text, vector, 30, 30)
        related = []
        if rows:
            bm25_hits, vec_hits, _scores, exact_ids, vec_ok, _deg = hits
            channels = {}
            if bm25_hits:
                channels["bm25"] = bm25_hits
            if vec_ok and vec_hits:
                channels["vector"] = vec_hits
            fused = rrf_merge(
                channels,
                k=60,
                limit=10,
                exact_ids=exact_ids,
                reserve_exact=3 if vec_ok else 0,
            )
            related = [rows[c.item_id] for c in fused]
        if trace is not None:
            trace["extraction_sources"] = sorted({row["source"] for row in related})
        context = [[row[k] for k in ("key", "scope", "value")] for row in related]
        payload = dump(
            {"北京时间日期": day, "相关记忆": context, "最近用户消息": recent, "用户原文": text}
        )

        async def extract(stage, prompt):
            reply = await usage.ask(
                stage,
                [SystemMessage(prompt), HumanMessage(payload)],
                [RECORD_FACTS],
                "record_facts",
            )
            if len(reply.tool_calls) != 1 or reply.tool_calls[0]["name"] != "record_facts":
                raise AssistantError("提取器未返回唯一的结构化结果")
            result = Extraction.model_validate(reply.tool_calls[0]["args"])
            if any(not 1 <= i <= len(recent) for i in result.history_refs):
                raise AssistantError("无效的历史引用")
            if trace is not None:
                trace["history_refs"] = result.history_refs
            if result.clarify:
                return await self.apply(source, text, []), result.clarify
            return await self.apply(
                source,
                text,
                result.facts,
                task_only=result.task_only,
                source_until=result.source_until,
                verifier=usage if require_verification else None,
                reranker=reranker,
                require_verification=require_verification,
            ), ""

        try:
            return await extract("extract", EXTRACT)
        except UngroundedFact:
            return await extract(
                "repair",
                EXTRACT
                + "\n前一次引用在用户原文中找不到。重新抽取，evidence 必须逐字复制原文，保留原有时间写法和标点。不能引用的内容不得写入。",
            )
