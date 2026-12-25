"""Per-profile, append-only facts. Only the current value of each scoped preference is eligible."""

import hashlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Literal

import numpy as np
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import AwareDatetime, BaseModel, Field, model_validator

from assistant import AssistantError
from assistant.checkpoints.database import open_checkpoints
from assistant.context.messages import dump
from assistant.memory.forgetting import ForgottenFact, enqueue_forget, process_forget
from assistant.memory.visibility import load_redactions
from assistant.models.embeddings import Embeddings
from assistant.retrieval.indexing import (
    account_lexicon,
    delete_vec_rows,
    get_meta,
    migrate_memory_db,
    set_meta,
    text_version,
    upsert_vec_row,
)
from assistant.retrieval.lexical import exact_identifiers, index_text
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


class Fact(BaseModel):
    action: Literal["add", "forget"]
    key: str = Field(min_length=1)
    scope: str
    value: str
    evidence: str
    labels: list[str]
    lifetime: Literal["persistent", "temporary", "bounded"] = "persistent"
    valid_until: AwareDatetime | None = None

    @model_validator(mode="after")
    def check_expiry(self):
        if (self.lifetime == "bounded") != (self.valid_until is not None):
            raise ValueError("有期限的信息必须提供带时区的截止时间")
        return self


class ExtractedFact(Fact):
    lifetime: Literal["persistent", "temporary", "bounded"]


class Extraction(BaseModel):
    facts: list[ExtractedFact]
    clarify: str
    task_only: bool = False
    history_refs: list[int] = Field(default_factory=list)
    source_until: AwareDatetime | None = None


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
    def __init__(self, path: Path, client: Embeddings | None, *, allow_migration: bool = False):
        self.client = client
        self.allow_migration = allow_migration
        self.root = Path(path).parent if str(path) != ":memory:" else None
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS facts(
          id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, scope TEXT NOT NULL,
          value TEXT NOT NULL, source TEXT NOT NULL, fingerprint TEXT NOT NULL,
          labels TEXT NOT NULL, embedding BLOB NOT NULL, model TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS slot ON facts(key,scope,id);
        CREATE VIRTUAL TABLE IF NOT EXISTS lexical USING fts5(tokens);
        CREATE TABLE IF NOT EXISTS task_sources(source TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS source_expiry(source TEXT PRIMARY KEY,until REAL);
        CREATE TABLE IF NOT EXISTS expiry(fact_id INTEGER PRIMARY KEY,until REAL);
        CREATE TABLE IF NOT EXISTS processed(
          source TEXT PRIMARY KEY, digest TEXT NOT NULL, revoked INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS exclusions(
          id INTEGER PRIMARY KEY, key TEXT NOT NULL, scope TEXT NOT NULL,
          topics TEXT NOT NULL, source TEXT NOT NULL, boundary INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS repetitions(
          source TEXT NOT NULL, fact_id INTEGER NOT NULL, PRIMARY KEY(source,fact_id));
        """)
        migrate_memory_db(self.db, lexicon=account_lexicon(self.root))
        if (
            client is not None
            and not allow_migration
            and self.db.execute("SELECT 1 FROM facts LIMIT 1").fetchone()
            and get_meta(self.db, "active_model") != client.identity
        ):
            self.db.close()
            raise AssistantError("记忆库嵌入服务或模型已变更，请恢复原配置或使用独立数据目录")

    def close(self):
        self.db.close()

    def revoked_sources(self):
        return {r[0] for r in self.db.execute("SELECT source FROM processed WHERE revoked=1")}

    def active(self):
        blocked = set()
        if self.root:
            red = load_redactions(self.root)
            blocked = red["pending_turns"] | red["redacted_turns"]
        return {
            row["id"]: row
            for row in self.db.execute(
                "SELECT * FROM facts WHERE id IN (SELECT MAX(id) FROM facts WHERE id NOT IN (SELECT fact_id FROM expiry WHERE until<=?) GROUP BY key,scope) ORDER BY id DESC",
                (time.time(),),
            )
            if row["source"] not in blocked
        }

    def _lexicon(self, rows: dict[int, sqlite3.Row]) -> set[str]:
        lex = account_lexicon(self.root)
        for r in rows.values():
            for field in (r["key"], r["scope"]):
                if field and len(field.strip()) >= 2:
                    lex.add(field.strip().lower())
            try:
                for lbl in json.loads(r["labels"] or "[]"):
                    if isinstance(lbl, str) and len(lbl.strip()) >= 2:
                        lex.add(lbl.strip().lower())
            except ValueError:
                pass
        return lex

    def _compatible_vectors(
        self, rows: dict[int, sqlite3.Row], vector: np.ndarray | None
    ) -> tuple[dict[int, np.ndarray], bool]:
        """Return only vectors belonging to the current client's exact (model, dim) space."""
        if vector is None or self.client is None:
            return {}, False
        dim = int(vector.size)
        model_id = self.client.identity
        active_model = get_meta(self.db, "active_model")
        active_dim = get_meta(self.db, "active_dim")
        # Collect from fact_vectors first (supports lossless staged spaces without mixing).
        found: dict[int, np.ndarray] = {}
        for fid, blob in self.db.execute(
            "SELECT fact_id, embedding FROM fact_vectors WHERE model=? AND dim=?",
            (model_id, dim),
        ):
            if fid in rows and len(blob) == dim * 4:
                found[int(fid)] = vec_unpack(blob)
        # Fallback to facts.embedding only when row's own model and dim match exactly.
        for fid, row in rows.items():
            if fid not in found and row["model"] == model_id and len(row["embedding"]) == dim * 4:
                found[fid] = vec_unpack(row["embedding"])
        use_vec0 = active_model == model_id and active_dim == str(dim) and len(found) == len(rows)
        return found, use_vec0

    def _exact_fact_ids(self, query: str, rows: dict[int, sqlite3.Row], lex: set[str]) -> set[int]:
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
        query: str,
        vector: np.ndarray | None,
        rows: dict[int, sqlite3.Row],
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
        lex = self._lexicon(rows)
        bm25_hits = bm25_search(
            self.db,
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
            and get_meta(self.db, "active_dim") != str(vector.size)
        ):
            raise AssistantError("查询向量与记忆库维度不一致，请检查嵌入模型")
        vec_map, use_vec0 = self._compatible_vectors(rows, vector)
        if not vec_map:
            return bm25_hits, [], {}, exact_ids, False, "index_backfilling"

        vec_hits, degraded = vec_search(
            self.db,
            query_vector=vector,
            eligible_ids=list(vec_map),
            table="facts_vec" if use_vec0 else None,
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
        rows = self.active()
        if not rows:
            return {}, []
        if not self.allow_migration and get_meta(self.db, "active_dim") != str(vector.size):
            raise AssistantError("查询向量与记忆库维度不一致，请检查嵌入模型")
        compatible, _ = self._compatible_vectors(rows, vector)
        rows = {fid: r for fid, r in rows.items() if fid in compatible}
        if not rows:
            return {}, []
        vectors = np.stack([compatible[fid] for fid in rows])
        labels = {i: set(json.loads(r["labels"])) for i, r in rows.items()}
        scores = candidates(self.db, query, vector, list(rows), vectors, labels)
        return rows, scores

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
    ) -> tuple[dict[int, sqlite3.Row], HybridResult]:
        """Line 1 recall: BM25 Top-50 ∪ Vector Top-50 -> RRF Top-20 -> optional Reranker -> Top-5."""
        rows = self.active()
        if not rows:
            return {}, HybridResult([], [], "standard")
        bm25_hits, vec_hits, all_vec_scores, exact_ids, vec_ok, degraded = self._dual_channels(
            query, vector, rows, bm25_limit=bm25_limit, vec_limit=vec_limit
        )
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

    def processed(self, source, text):
        digest = hashlib.sha256(text.encode()).hexdigest()
        prior = self.db.execute("SELECT digest FROM processed WHERE source=?", (source,)).fetchone()
        if prior and prior[0] != digest:
            raise AssistantError("同一消息 ID 对应不同内容")
        return prior is not None

    async def _vectors(self, facts):
        # Only the current version controls deduplication. Exact repeats need no network call.
        vectors = {}
        pending = {}
        for fact in facts:
            if fact.action != "add":
                continue
            slot = (fact.key, fact.scope, fact.value.strip())
            prior = self.db.execute(
                "SELECT value,embedding,model FROM facts WHERE key=? AND scope=? ORDER BY id DESC LIMIT 1",
                slot[:2],
            ).fetchone()
            if (
                prior
                and prior["value"].strip() == slot[2]
                and (self.client is None or prior["model"] == self.client.identity)
            ):
                vectors[slot] = prior["embedding"]
            else:
                pending[slot] = " ".join(slot)
        if pending:
            if self.client is None:
                raise AssistantError("未配置嵌入服务，无法写入新记忆")
            batch = await self.client.embed(list(pending.values()))
            vectors.update({slot: v.tobytes() for slot, v in zip(pending, batch, strict=True)})
        return vectors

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
        if self.processed(source, text):
            return []
        for fact in facts:
            if not fact.evidence.strip() or fact.evidence not in text:
                raise UngroundedFact("记忆缺少用户原文依据")
            if fact.action == "add" and not fact.value.strip():
                raise AssistantError("新记忆不能为空")
        proposals = [(f, f.lifetime == "temporary") for f in facts]
        vectors = await self._vectors([f for f, temporary in proposals if not temporary])
        updates = []
        forgotten_details: list[ForgottenFact] = []
        lex = account_lexicon(self.root)
        forget = any(f.action == "forget" for f in facts)
        stage = forget and self.root and (require_verification or verifier is not None)
        task_id = None
        if stage and "privacy" not in {row[1] for row in self.db.execute("PRAGMA database_list")}:
            open_checkpoints(self.root).close()
            self.db.execute(
                "ATTACH DATABASE ? AS privacy", (str(self.root / "checkpoints.sqlite"),)
            )
        with self.db:
            # A forget request can itself quote the value. Exclude that turn from future prompts.
            digest = hashlib.sha256(text.encode()).hexdigest()
            self.db.execute("INSERT INTO processed VALUES(?,?,?)", (source, digest, forget))
            if source_until:
                self.db.execute(
                    "INSERT INTO source_expiry VALUES(?,?)", (source, source_until.timestamp())
                )
            if task_only or any(t for _, t in proposals):
                self.db.execute("INSERT INTO task_sources VALUES(?)", (source,))
            if vectors and not self.allow_migration:
                model = get_meta(self.db, "active_model")
                width = int(get_meta(self.db, "active_dim")) * 4 if model else None
                if model and (
                    model != self.client.identity
                    or any(len(blob) != width for blob in vectors.values())
                ):
                    raise AssistantError("新向量与记忆库的模型或维度不一致")
            for fact, temporary in proposals:
                key, scope = fact.key, fact.scope
                if fact.action == "forget":
                    topics = {key, scope, *fact.labels}
                    old_rows = self.db.execute(
                        "SELECT id,key,scope,value,source,labels FROM facts WHERE key=? AND (scope=? OR ?='*')",
                        (key, scope, scope),
                    ).fetchall()
                    for old in old_rows:
                        old_labels = json.loads(old["labels"])
                        topics.update(old_labels)
                        topics.update((old["scope"], old["value"]))
                        forgotten_details.append(
                            ForgottenFact(
                                key=old["key"],
                                scope=old["scope"],
                                value=old["value"],
                                labels=tuple(dict.fromkeys([*old_labels, *fact.labels])),
                                fact_id=int(old["id"]),
                                source=old["source"],
                            )
                        )
                    if not old_rows:
                        forgotten_details.append(
                            ForgottenFact(
                                key=key,
                                scope=scope,
                                value="",
                                labels=tuple(fact.labels),
                            )
                        )
                    tags = topic_keys(" ".join(topics))
                    self.db.execute(
                        """INSERT INTO exclusions(key,scope,topics,source,boundary)
                           SELECT ?,?,?,?,coalesce(max(id),0) FROM facts""",
                        (tag_id(key), tag_id(scope), dump(sorted(tags)), source),
                    )
                    self.db.execute(
                        """UPDATE processed SET revoked=1 WHERE source IN
                           (SELECT source FROM facts WHERE key=? AND (scope=? OR ?='*'))""",
                        (key, scope, scope),
                    )
                    ids = [(r["id"],) for r in old_rows]
                    id_ints = [int(r["id"]) for r in old_rows]
                    self.db.executemany(
                        "UPDATE processed SET revoked=1 WHERE source IN (SELECT source FROM repetitions WHERE fact_id=?)",
                        ids,
                    )
                    self.db.executemany("DELETE FROM repetitions WHERE fact_id=?", ids)
                    self.db.executemany("DELETE FROM lexical WHERE rowid=?", ids)
                    self.db.executemany("DELETE FROM facts_fts WHERE rowid=?", ids)
                    self.db.executemany("DELETE FROM fact_vectors WHERE fact_id=?", ids)
                    delete_vec_rows(self.db, "facts_vec", id_ints)
                    self.db.executemany("DELETE FROM expiry WHERE fact_id=?", ids)
                    self.db.executemany("DELETE FROM facts WHERE id=?", ids)
                    updates.append({"action": "forget", "key": key, "count": len(ids)})
                    continue
                fingerprint = hashlib.sha256(fact.value.strip().encode()).hexdigest()
                current = self.db.execute(
                    "SELECT fingerprint,id FROM facts WHERE key=? AND scope=? ORDER BY id DESC LIMIT 1",
                    (key, scope),
                ).fetchone()
                until = fact.valid_until.timestamp() if fact.valid_until else None
                if (
                    current
                    and current[0] == fingerprint
                    and (
                        temporary
                        or self.db.execute(
                            "SELECT (SELECT until FROM expiry WHERE fact_id=?)", (current[1],)
                        ).fetchone()[0]
                        == until
                    )
                ):
                    self.db.execute(
                        "INSERT OR IGNORE INTO repetitions VALUES(?,?)", (source, current[1])
                    )
                    continue
                # A temporary instruction must not create a new version. An exact
                # repetition above still needs its source revoked on later forgetting.
                if temporary:
                    continue
                names = entities(fact.value) | {x.strip().lower() for x in fact.labels if x.strip()}
                blob = vectors[key, scope, fact.value.strip()]
                dim = len(blob) // 4
                record = self.db.execute(
                    "INSERT INTO facts(key,scope,value,source,fingerprint,labels,embedding,model) VALUES(?,?,?,?,?,?,?,?)",
                    (
                        key,
                        scope,
                        fact.value,
                        source,
                        fingerprint,
                        json.dumps(sorted(names)),
                        blob,
                        self.client.identity,
                    ),
                )
                fact_id = int(record.lastrowid)
                if until is not None:
                    self.db.execute("INSERT INTO expiry VALUES(?,?)", (fact_id, until))
                self.db.execute(
                    "INSERT INTO lexical(rowid,tokens) VALUES(?,?)",
                    (fact_id, terms(f"{key} {scope} {fact.value}")),
                )
                lex_local = lex | names | {key.lower(), scope.lower()}
                self.db.execute(
                    "INSERT INTO facts_fts(rowid,tokens) VALUES(?,?)",
                    (
                        fact_id,
                        index_text(
                            f"{key} {scope} {fact.value} {' '.join(sorted(names))}",
                            lexicon=lex_local,
                        ),
                    ),
                )
                ver = text_version(key, scope, fact.value)
                self.db.execute(
                    "INSERT OR REPLACE INTO fact_vectors(fact_id,model,dim,version,embedding) VALUES(?,?,?,?,?)",
                    (fact_id, self.client.identity, dim, ver, blob),
                )
                active_model = get_meta(self.db, "active_model")
                active_dim = get_meta(self.db, "active_dim")
                if not active_model:
                    set_meta(self.db, "active_model", self.client.identity)
                    set_meta(self.db, "active_dim", str(dim))
                    active_model, active_dim = self.client.identity, str(dim)
                if active_model == self.client.identity and active_dim == str(dim):
                    upsert_vec_row(self.db, "facts_vec", dim, fact_id, blob)
                updates.append({"action": "add", "id": fact_id, "key": key})
            if stage:
                task_id = enqueue_forget(self.db, self.root, source, forgotten_details)
        if forget and self.root:
            revoked_now = self.revoked_sources()
            forget_outcome = await process_forget(
                self.root,
                source,
                forgotten_details,
                revoked_now,
                client=self.client,
                task_id=task_id,
                usage=verifier,
                reranker=reranker,
                require_verification=require_verification,
            )
            for op in updates:
                if op["action"] == "forget":
                    op["pending"] = forget_outcome["pending"]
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
        if self.processed(source, text):
            return [], ""
        rows = self.active()
        related = []
        if rows:
            bm25_hits, vec_hits, _scores, exact_ids, vec_ok, _deg = self._dual_channels(
                text, vector, rows, bm25_limit=30, vec_limit=30
            )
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
