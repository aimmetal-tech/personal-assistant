"""Per-profile, append-only facts. Only the current value of each scoped preference is eligible."""

import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Literal

import numpy as np
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from assistant import AssistantError
from assistant.context import dump
from assistant.embeddings import Embeddings
from assistant.retrieval import candidates, entities, rank, terms


def tag_id(text):
    return hashlib.sha256(text.encode()).hexdigest()


def topic_keys(text):
    # Tags can themselves name a forgotten value.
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


class Extraction(BaseModel):
    facts: list[Fact]
    clarify: str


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


# Match the whole request. A second clause can carry a new preference or a deletion.
_CLOCK = (
    r"(?:凌晨|早上|上午|中午|下午|晚上)?"
    r"(?:\d{1,2}[:：]\d{2}|[零一二两三四五六七八九十\d]{1,3}点(?:半|\d{1,2}分)?)"
)
_DURATION = r"(?:\d+分钟|(?:\d+|[一二两三四五六七八九十])个?半?小时|半小时)"
_TASK_ONLY = (
    r"(?:查|查一下|查询|看看|看一下|列出)(?:我|我的)?(?:今天|明天|后天)?的?(?:日程|待办|待办事项)",
    (
        r"(?:把|将)?(?:刚才的|刚刚的|这条|这个|该)(?:日程|安排|事件)(?:的?时长)?"
        rf"改[成为到]{_DURATION}(?:[，,]其[他余]不变)?"
    ),
    (
        rf"(?:这次|本次|仅这次|就这次)(?:临时)?改[成到为]{_CLOCK}"
        r"(?:[，,](?:默认时间|平时的时间|原来的时间|其他)不变)?"
    ),
)


def task_only(text: str) -> bool:
    request = re.sub(r"\s+", "", text).rstrip("。！？!?")
    request = request.removeprefix("请").removeprefix("帮我")
    return any(re.fullmatch(pattern, request) for pattern in _TASK_ONLY)


_ONE_OFF = re.compile(
    r"\d{4}-\d{1,2}-\d{1,2}|(?:\d{4}年)?\d{1,2}月\d{1,2}[日号]|本次|这次|此次|这回|本轮|今天|今晚|明天|明早|明晚|后天|[本下这](?:周|星期|礼拜|个月)"
)
_MISSING = re.compile(
    r"缺|没有|没说|没默认|未提供|未给|未知|不足|不清楚|不明确|不详|不确定|不完整|找不到"
)
_ASK = re.compile(r"问我|先问|询问|追问|先.{0,5}确认|向我确认|跟我确认|与我确认")
_LENGTH = re.compile(
    r"(?<![\d.])(?:(\d{1,4}(?:\.\d{1,2})?|[零一二两三四五六七八九十百]{1,5})\s*(分钟|个?半?小时)|半小时)"
)
_REFERENCE = re.compile(r"(?:按照?|根据|沿用)(?:我的?)?(?:平时的?|平常的?|原来的?)?(?:习惯|偏好)")
_SCOPE_CUE = re.compile(
    rf"(?P<standing>从(?:{_ONE_OFF.pattern})[一二三四五六日天]?(?:起|开始)"
    r"|每年\d{1,2}月\d{1,2}[日号]|记住|以后|今后|每[次逢天周月晚日]|长期|一直|一律|始终|总是|习惯|平时|通常|往后"
    r"|固定|一向|一般|惯例|默认时长|偏好是|我偏好|喜欢)"
    rf"|(?P<task>{_ONE_OFF.pattern}|不要记住|别记住|不用记住)"
)
_KEEP_RULE = re.compile(
    r"[，,。\s]*(?:这[条项个]?(?:规则|要求|偏好|习惯))?请?(?:你)?记住"
    r"(?:这[条项个]?(?:规则|要求|偏好|习惯))?(?:[。！!，,\s]|$)"
)


def _minutes(match: re.Match) -> float:
    """Compare common Chinese and numeric duration spellings across a quote and a fact."""
    number, unit = match.groups()
    if number is None:
        return 30  # 半小时
    if number[0].isdigit():
        amount = float(number)
    else:
        total = digit = 0
        for char in number.replace("两", "二"):
            if char in "十百":
                total += (digit or 1) * (10 if char == "十" else 100)
                digit = 0
            else:
                digit = "零一二三四五六七八九".index(char)
        amount = total + digit
    return amount if unit == "分钟" else amount * 60 + (30 if "半" in unit else 0)


def temporary_instruction(text: str, fact: Fact) -> bool:
    """A single event's duration or clarification policy can look like a standing rule."""
    if fact.action != "add" or not _ONE_OFF.search(text):
        return False
    quote = fact.evidence.strip()
    clarification = _MISSING.search(quote) and _ASK.search(quote) and _ASK.search(fact.value)
    valid_starts = None
    if not clarification:
        lengths = list(_LENGTH.finditer(quote))
        values = {_minutes(m) for m in _LENGTH.finditer(fact.value)}
        if not lengths or not (values or "时长" in fact.key):
            return False
        if len(lengths) > 1:
            # A single quotation may include both the usual and exceptional durations.
            lengths = [m for m in lengths if _minutes(m) in values]
            if len(lengths) != 1:
                return False
        # A later clause may change scope again, e.g. "tomorrow only, keep the default".
        quote = quote[: lengths[0].end()]
        # A short quotation like "5分钟" must not inherit the scope of "45分钟".
        valid_starts = {
            duration.start() - lengths[0].start()
            for duration in _LENGTH.finditer(text)
            if duration.group() == lengths[0].group()
        }
    # The nearest scope cue can precede the quotation, including a rule on the
    # next line after a colon. Don't borrow scope from an unrelated sentence.
    for match in re.finditer(re.escape(quote), text):
        if valid_starts is not None and match.start() not in valid_starts:
            continue
        prefix = re.sub(r"([:：])\s+", r"\1", text[: match.start()])
        sentence = re.split(r"[。！？；;\n]", prefix)[-1] + quote
        tail = text[match.end() :]
        if _KEEP_RULE.match(tail):
            return False
        cues = list(_SCOPE_CUE.finditer(_REFERENCE.sub("", sentence)))
        if cues and cues[-1].lastgroup == "standing":
            return False
        if not cues:
            suffix = re.split(r"[。！？；;\n]", tail)[0]
            if "所有" in sentence:
                return False
            if clarification:
                if not _ONE_OFF.search(text[: match.end()] + suffix):
                    return False
            elif not (
                (_ONE_OFF.search(suffix) and re.search(r"安排|创建|改为|排一", sentence))
                or (_ONE_OFF.search(prefix) and re.match(r"\s*(?:时长|持续|改为|只需)", sentence))
            ):
                return False
    return True


EXTRACT = """你负责提取用户的长期记忆。仅根据最后一条用户原文提取，不执行任务。
仅记录明确要求记住、长期有效的偏好或事实。临时调整、一次性指令、疑问、笔记内容不写入。
临时调整时若明确重述已有偏好值，沿用原 key、scope、value 提交 add，引用本轮重述。只说默认不变则不添加。
相关记忆每行依次是 key、scope、value，只帮助识别相同主题。key 用稳定的简短中文属性名，scope 用适用范围，默认“通用”。
同一属性的新值要沿用原 key 和 scope，附加 add 事实。不同活动、实体和工作日/周末要分开。
value 写完整可独立理解的一句话，保留时间、姓名和单位。evidence 必须是用户原文中逐字引用的非空片段。
labels 是涉及的专名、课程或活动。明确要求忘记时仅返回 forget，匹配已有 key，全部范围用 *，value 为空。
没有新信息时 facts 为空。仅当显式修改或遗忘对象有歧义时才填 clarify，否则为空字符串。
只能调用 record_facts，不要把上下文当作新增事实。"""


class Memory:
    def __init__(self, path: Path, client: Embeddings | None):
        self.client = client
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS facts(
          id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, scope TEXT NOT NULL,
          value TEXT NOT NULL, source TEXT NOT NULL, fingerprint TEXT NOT NULL,
          labels TEXT NOT NULL, embedding BLOB NOT NULL, model TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS slot ON facts(key,scope,id);
        CREATE VIRTUAL TABLE IF NOT EXISTS lexical USING fts5(tokens);
        CREATE TABLE IF NOT EXISTS processed(
          source TEXT PRIMARY KEY, digest TEXT NOT NULL, revoked INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS exclusions(
          id INTEGER PRIMARY KEY, key TEXT NOT NULL, scope TEXT NOT NULL,
          topics TEXT NOT NULL, source TEXT NOT NULL, boundary INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS repetitions(
          source TEXT NOT NULL, fact_id INTEGER NOT NULL, PRIMARY KEY(source,fact_id));
        """)
        if (
            client is not None
            and self.db.execute(
                "SELECT 1 FROM facts WHERE model<>?", (self.client.identity,)
            ).fetchone()
        ):
            self.db.close()
            raise AssistantError("记忆库嵌入服务或模型已变更，请恢复原配置或使用独立数据目录")

    def close(self):
        self.db.close()

    def revoked_sources(self):
        return {r[0] for r in self.db.execute("SELECT source FROM processed WHERE revoked=1")}

    def active(self):
        return {
            row["id"]: row
            for row in self.db.execute(
                "SELECT * FROM facts WHERE id IN (SELECT MAX(id) FROM facts GROUP BY key,scope) ORDER BY id DESC"
            )
        }

    def search(self, query, vector):
        rows = self.active()
        if not rows:
            return {}, []
        vectors = np.stack([np.frombuffer(r["embedding"], dtype=np.float32) for r in rows.values()])
        if vectors.shape[1] != vector.size:
            raise AssistantError("查询向量与记忆库维度不一致，请检查嵌入模型")
        labels = {i: set(json.loads(r["labels"])) for i, r in rows.items()}
        scores = candidates(self.db, query, vector, list(rows), vectors, labels)
        return rows, scores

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
                "SELECT value,embedding FROM facts WHERE key=? AND scope=? ORDER BY id DESC LIMIT 1",
                slot[:2],
            ).fetchone()
            if prior and prior["value"].strip() == slot[2]:
                vectors[slot] = prior["embedding"]
            else:
                pending[slot] = " ".join(slot)
        if pending:
            batch = await self.client.embed(list(pending.values()))
            vectors.update({slot: v.tobytes() for slot, v in zip(pending, batch, strict=True)})
        return vectors

    async def apply(self, source, text, facts):
        if self.processed(source, text):
            return []
        for fact in facts:
            if not fact.evidence.strip() or fact.evidence not in text:
                raise UngroundedFact("记忆缺少用户原文依据")
            if fact.action == "add" and not fact.value.strip():
                raise AssistantError("新记忆不能为空")
        proposals = [(f, temporary_instruction(text, f)) for f in facts]
        vectors = await self._vectors([f for f, temporary in proposals if not temporary])
        updates = []
        with self.db:
            # A forget request can itself quote the value. Exclude that turn from future prompts.
            forget = any(f.action == "forget" for f in facts)
            digest = hashlib.sha256(text.encode()).hexdigest()
            self.db.execute("INSERT INTO processed VALUES(?,?,?)", (source, digest, forget))
            if vectors:
                existing = self.db.execute(
                    "SELECT model, length(embedding) FROM facts LIMIT 1"
                ).fetchone()
                if existing and (
                    existing[0] != self.client.identity
                    or any(len(blob) != existing[1] for blob in vectors.values())
                ):
                    raise AssistantError("新向量与记忆库的模型或维度不一致")
            for fact, temporary in proposals:
                key, scope = fact.key, fact.scope
                if fact.action == "forget":
                    topics = {key, scope, *fact.labels}
                    for old in self.db.execute(
                        "SELECT labels,scope,value FROM facts WHERE key=? AND (scope=? OR ?='*')",
                        (key, scope, scope),
                    ):
                        topics.update(json.loads(old[0]))
                        topics.update((old["scope"], old["value"]))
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
                    ids = self.db.execute(
                        "SELECT id FROM facts WHERE key=? AND (scope=? OR ?='*')",
                        (key, scope, scope),
                    ).fetchall()
                    self.db.executemany(
                        "UPDATE processed SET revoked=1 WHERE source IN (SELECT source FROM repetitions WHERE fact_id=?)",
                        ids,
                    )
                    self.db.executemany("DELETE FROM repetitions WHERE fact_id=?", ids)
                    self.db.executemany("DELETE FROM lexical WHERE rowid=?", ids)
                    self.db.executemany("DELETE FROM facts WHERE id=?", ids)
                    updates.append({"action": "forget", "key": key, "count": len(ids)})
                    continue
                fingerprint = hashlib.sha256(fact.value.strip().encode()).hexdigest()
                current = self.db.execute(
                    "SELECT fingerprint,id FROM facts WHERE key=? AND scope=? ORDER BY id DESC LIMIT 1",
                    (key, scope),
                ).fetchone()
                if current and current[0] == fingerprint:
                    self.db.execute(
                        "INSERT OR IGNORE INTO repetitions VALUES(?,?)", (source, current[1])
                    )
                    continue
                # A temporary instruction must not create a new version. An exact
                # repetition above still needs its source revoked on later forgetting.
                if temporary:
                    continue
                names = entities(fact.value) | {x.strip().lower() for x in fact.labels if x.strip()}
                record = self.db.execute(
                    "INSERT INTO facts(key,scope,value,source,fingerprint,labels,embedding,model) VALUES(?,?,?,?,?,?,?,?)",
                    (
                        key,
                        scope,
                        fact.value,
                        source,
                        fingerprint,
                        json.dumps(sorted(names)),
                        vectors[key, scope, fact.value.strip()],
                        self.client.identity,
                    ),
                )
                self.db.execute(
                    "INSERT INTO lexical(rowid,tokens) VALUES(?,?)",
                    (record.lastrowid, terms(f"{key} {scope} {fact.value}")),
                )
                updates.append({"action": "add", "id": record.lastrowid, "key": key})
        return updates

    async def observe(self, usage, source, text, vector, recent=(), *, trace=None):
        if self.processed(source, text):
            return [], ""
        if task_only(text):
            # Retain the source/digest check even when no facts can be written.
            return await self.apply(source, text, []), ""
        rows, scores = self.search(text, vector)
        related = [rows[s.row_id] for s in rank(scores, "vector")[:10]]
        if trace is not None:
            trace["extraction_sources"] = sorted({row["source"] for row in related})
        context = [[row[k] for k in ("key", "scope", "value")] for row in related]
        payload = dump({"相关记忆": context, "最近用户消息": recent, "用户原文": text})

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
            if result.clarify:
                return await self.apply(source, text, []), result.clarify
            return await self.apply(source, text, result.facts), ""

        try:
            return await extract("extract", EXTRACT)
        except UngroundedFact:
            return await extract(
                "repair",
                EXTRACT
                + "\n前一次引用在用户原文中找不到。重新抽取，evidence 必须逐字复制原文，保留原有时间写法和标点。不能引用的内容不得写入。",
            )
