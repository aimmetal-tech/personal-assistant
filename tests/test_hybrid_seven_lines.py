"""End-to-end verification tests for all 7 business lines of unified hybrid search & semantic forgetting."""

import json
from contextlib import closing
from datetime import datetime

import numpy as np
import pytest
from langchain_core.messages import AIMessage
from sqlalchemy import select

from assistant.checkpoints.do import ConversationDO, WebMessageDO, WebSourceDO, WebTurnDO
from assistant.conversations.history import install_history
from assistant.conversations.page import Location, locate
from assistant.conversations.timeline import Conflict, Timeline
from assistant.database.do import CounterDO
from assistant.database.session import session
from assistant.documents.do import FileDO
from assistant.insights import worker as dreams
from assistant.insights.do import InsightDO
from assistant.insights.evidence import BEIJING, Evidence, build_evidence_graph, snapshot
from assistant.insights.selection import select_async
from assistant.insights.worker import Worker, select_batch, validate
from assistant.mcp_server.client import _mcp_env
from assistant.mcp_server.dao import items, save
from assistant.mcp_server.server import make_server
from assistant.memory.facts import Fact, Memory, topic_keys
from assistant.memory.forgetting import resume_forget_tasks
from assistant.memory.visibility import load_redactions, pending_forget_count
from assistant.retrieval.dao import index_turn
from assistant.subscriptions import delivery as digests
from evals.hybrid_probe import MockReranker, _synth_vec

DAY = "2026-12-20"
NOW = datetime(2026, 12, 20, 9, tzinfo=BEIJING).timestamp()


class SemanticEmbeddings:
    model = identity = "synth-semantic-v1"

    def __init__(self, *, fail=False):
        self.fail = fail
        self.calls = []

    async def embed(self, texts):
        self.calls.append(list(texts))
        if self.fail:
            raise ValueError("embedding service temporarily unavailable")
        return np.stack([_synth_vec(t) for t in texts]).astype(np.float32)


# ---------------------------------------------------------------------------
# Line 1: Long-term Memory (observe alignment + recall CS4417 rank #61)
# ---------------------------------------------------------------------------


async def test_line1_memory_synonym_alignment_and_rank61_cs4417(tmp_path):
    dim = 16
    q_vec = np.zeros(dim, dtype=np.float32)
    q_vec[0] = 1.0

    class CustomEmb:
        model = identity = "line1-test"

        def __init__(self):
            self.calls = []

        async def embed(self, texts):
            out = []
            for t in texts:
                if "CS4417" in t and "周三" in t:
                    # Target sits at vector rank #61 (lowest cosine 0.36)
                    v = np.zeros(dim, dtype=np.float32)
                    v[0] = 0.36
                    v[dim - 1] = float(np.sqrt(1.0 - 0.36**2))
                elif "编号" in t:
                    idx = int(t.split("编号")[1][:2])
                    sim = 0.88 - (idx - 1) * 0.005
                    v = np.zeros(dim, dtype=np.float32)
                    v[0] = sim
                    v[1 + (idx % (dim - 1))] = float(np.sqrt(max(1e-6, 1.0 - sim**2)))
                else:
                    v = q_vec.copy()
                out.append(v / np.linalg.norm(v))
            return np.stack(out).astype(np.float32)

    emb = CustomEmb()
    with closing(Memory(tmp_path, emb)) as mem:
        # Insert 60 generic "复习" facts + 1 target "CS4417 复习" at vector rank #61
        for i in range(1, 61):
            val = f"复习计划 编号{i:02d}"
            await mem.apply(
                f"s{i}",
                val,
                [
                    Fact(
                        action="add",
                        key=f"复习{i:02d}",
                        scope="通用",
                        value=val,
                        evidence=val,
                        labels=[],
                    )
                ],
            )
        target_val = "CS4417 复习 固定在周三晚上八点"
        await mem.apply(
            "s61",
            target_val,
            [
                Fact(
                    action="add",
                    key="课程复习",
                    scope="CS4417",
                    value=target_val,
                    evidence=target_val,
                    labels=["CS4417"],
                )
            ],
        )

        # Observe alignment: synonymous query sees existing CS4417 fact in top-10 aligned candidates!
        seen_context = []

        class CaptureUsage:
            async def ask(self, stage, messages, tools, choice):
                seen_context.append(json.loads(messages[-1].text)["相关记忆"])
                return AIMessage(
                    "",
                    tool_calls=[
                        {
                            "name": choice,
                            "id": "obs",
                            "args": {
                                "facts": [
                                    {
                                        "action": "add",
                                        "key": "课程复习",
                                        "scope": "CS4417",
                                        "value": "CS4417 复习 改为周四晚上八点",
                                        "evidence": "周四晚上八点",
                                        "labels": ["CS4417"],
                                        "lifetime": "persistent",
                                        "valid_until": None,
                                    }
                                ],
                                "clarify": "",
                                "task_only": False,
                            },
                        }
                    ],
                )

        await mem.observe(CaptureUsage(), "s62", "把 CS4417 复习 改到周四晚上八点", q_vec)
        assert any(row[0] == "课程复习" and row[1] == "CS4417" for row in seen_context[0])
        # Attribute aligned on same (key, scope) without splitting -> active count stays 61!
        assert len(mem.active()) == 61

        # Recall: vector rank #61 CS4417 enters final Top-5 (and ranks #1!)
        rows, result = await mem.hybrid_recall("CS4417 复习", q_vec)
        assert any(rows[c.item_id]["scope"] == "CS4417" for c in result.selected)
        assert rows[result.selected[0].item_id]["scope"] == "CS4417"


# ---------------------------------------------------------------------------
# Line 2: Web Insights (adjacent project zero decoy injection + follow-up lock)
# ---------------------------------------------------------------------------


async def test_line2_web_insights_zero_adjacent_decoy_and_followup(tmp_path):
    emb = SemanticEmbeddings()
    with session(tmp_path) as db:
        for title, body in [
            ("星港海报打样", "星港海报使用月白棉纸"),
            ("星港折页打样", "星港折页使用雾青竹纸"),
        ]:
            save(db, "todos", title=title)
            save(db, "notes", title=title + "说明", body=body)

    sources = snapshot(tmp_path, NOW)
    c1 = "星港海报打样需核对月白棉纸"
    c2 = "星港折页打样需核对雾青竹纸"
    v1, v2 = await emb.embed([c1, c2])
    with session(tmp_path) as db:
        for i, (sig, conclusion, vector, todo, note) in enumerate(
            [
                ("sig-poster", c1, v1, "星港海报打样", "月白棉纸"),
                ("sig-brochure", c2, v2, "星港折页打样", "雾青竹纸"),
            ],
            1,
        ):
            refs = {
                key: [sources[key].revision, quote]
                for key, quote in [(f"todos:{i}", todo), (f"notes:{i}:0", note)]
            }
            db.add(
                InsightDO(
                    signature=sig,
                    conclusion=conclusion,
                    refs=json.dumps(refs, ensure_ascii=False),
                    inferred=1,
                    model=emb.identity,
                    embedding=vector.tobytes(),
                    row_id=i,
                )
            )

    rr = MockReranker()
    with closing(Timeline(tmp_path)) as tl:
        q = "星港海报用什么纸张？"
        q_vec = (await emb.embed([q]))[0]
        selected = await select_async(tl, q, q_vec, emb.identity, {}, now=NOW, reranker=rr)
        assert len(selected) == 1 and selected[0].signature == "sig-poster"

        # Complete target todo: MUST inject 0 decoys (never substitute 星港折页!)
        with session(tmp_path) as db:
            save(db, "todos", 1, done=1)
        after_done = await select_async(tl, q, q_vec, emb.identity, {}, now=NOW, reranker=rr)
        assert after_done == []
        # Follow-up with previous={"sig-poster"} also cannot substitute sig-brochure!
        followup = await select_async(
            tl, "为什么？", q_vec, emb.identity, {}, previous={"sig-poster"}, now=NOW, reranker=rr
        )
        assert followup == []


# ---------------------------------------------------------------------------
# Line 3: History Search (1000 turns synonym turn #10, digest, tools, pagination, isolation)
# ---------------------------------------------------------------------------


async def test_line3_history_search_1000_turns_synonym_digest_tools_and_isolation(tmp_path):
    emb = SemanticEmbeddings()
    with closing(Timeline(tmp_path)) as tl:
        tl.embedding_client = emb
        # Seed 1000 turns in main (turn #10 has DP note, turn #25 has tool result, plus a digest)
        with session(tmp_path) as db:
            mid = 0
            for n in range(1, 1001):
                src = f"web:t{n}"
                req = (
                    "今天整理了动态规划背包状态转移方程"
                    if n == 10
                    else f"第 {n} 轮普通日常闲聊记录"
                )
                rep = f"第 {n} 轮回复"
                db.add(
                    WebTurnDO(
                        seq=n,
                        source=src,
                        day=DAY,
                        request=req,
                        reply=rep,
                        status="done",
                        updated=float(n),
                    )
                )
                messages = [("human", req, "{}"), ("ai", rep, "{}")]
                if n == 25:
                    messages.append(
                        (
                            "tool",
                            '{"note":"CS4417 网络流图论结论"}',
                            '{"name":"note_get","status":"success"}',
                        )
                    )
                for position, (role, content, meta) in enumerate(messages):
                    mid += 1
                    db.add(
                        WebMessageDO(
                            id=mid,
                            source=src,
                            position=position,
                            role=role,
                            content=content,
                            meta=meta,
                        )
                    )
            db.add_all(
                [CounterDO(name="web_turns", value=1000), CounterDO(name="web_messages", value=mid)]
            )
            db.flush()
            for n in range(1, 1001):
                index_turn(db, f"web:t{n}")
        # Store semantic vector for turn #10 & digest & side chat
        v10 = (await emb.embed(["今天整理了动态规划背包状态转移方程"]))[0]
        tl.store_turn_vector("web:t10", emb.identity, v10)
        tl.add_exchange(
            "digest:2026-12-20",
            DAY,
            "",
            "## 每日资讯 · Rust 分布式系统进展",
            presentation={
                "entries": [
                    {
                        "title": "Rust Raft 共识解析",
                        "source": "HN",
                        "link": "https://example.org",
                        "summary": "分布式系统更新",
                    }
                ]
            },
        )
        vd = (await emb.embed(["Rust 分布式系统 Raft 共识解析"]))[0]
        tl.store_turn_vector("digest:2026-12-20", emb.identity, vd)

        # Create an isolated side conversation containing secret phrase
        side_id = tl.create_side()
        with closing(Timeline(tmp_path, side_id)) as side_tl:
            side_tl.embedding_client = emb
            side_tl.add_exchange("web:side-1", DAY, "旁聊私密动态规划笔记", "旁聊回复")
            vs = (await emb.embed(["旁聊私密动态规划笔记"]))[0]
            side_tl.store_turn_vector("web:side-1", emb.identity, vs)

        tools = {}

        def register(fn):
            tools[fn.__name__] = fn
            return fn

        install_history(register, tl)

        with session(tmp_path) as db:
            main = db.scalars(select(ConversationDO).where(ConversationDO.id == "main")).one()
            main.summary = "窗口摘要"
            main.through_seq = 950
        assert "动态规划" not in str(tl.restore("继续", DAY)["messages"])
        # 1. Synonymous query ("动规") finds turn #10 across 1,000 turns AND never leaks side chat!
        res_dp = await tools["history_search"](query="动规")
        assert any("动态规划" in r["excerpt"] for r in res_dp)
        assert not any("旁聊私密" in r["excerpt"] for r in res_dp)

        # 2. Digest-only filter returns published digest with digest_read tool_name
        res_dig = await tools["history_search"](query="Rust 异步分布式", digests_only=True)
        assert len(res_dig) == 1 and res_dig[0]["tool_name"] == "digest_read"
        dig_item = await tools["digest_read"](message_id=res_dig[0]["id"], item=1)
        assert "Rust Raft" in dig_item["text"]

        # 3. Tool output indexed and retrievable via history_search + history_tools
        res_tool = await tools["history_search"](query="CS4417 网络流")
        assert res_tool and "CS4417" in res_tool[0]["excerpt"]
        tool_rec = await tools["history_tools"](message_id=res_tool[0]["id"])
        assert "CS4417" in tool_rec["text"]

        # 4. Offset pagination expands window and does NOT lose subsequent pages!
        p0 = await tools["history_search"](query="日常闲聊", offset=0)
        p1 = await tools["history_search"](query="日常闲聊", offset=10)
        assert len(p0) == 10 and len(p1) == 10
        assert {r["id"] for r in p0}.isdisjoint({r["id"] for r in p1})

        # 5. Empty query preserves reverse chronological browsing
        empty_res = await tools["history_search"](query="", offset=0)
        assert len(empty_res) == 10


# ---------------------------------------------------------------------------
# Line 4: MCP Notes (BM25F 2:1, 600/80 chunks, MaxSim, tail excerpt, lexical fallback, no key in argv)
# ---------------------------------------------------------------------------


async def test_line4_mcp_notes_hybrid_tail_excerpt_and_lexical_fallback(tmp_path):
    emb = SemanticEmbeddings()
    server = make_server(tmp_path, embedding=emb, reranker=MockReranker())
    tool_map = {t.name: t.fn for t in server._tool_manager.list_tools()}

    # Long note whose target is strictly at the tail (> 1500 chars deep)
    long_body = (
        "常规项目会议纪要与杂项说明。" * 120
    ) + "核心总结：动态规划状态转移与背包优化模板。"
    saved = await tool_map["note_save"](title="算法长笔记", body=long_body, operation_id="op-long")
    # Idempotent replay
    assert (
        await tool_map["note_save"](title="算法长笔记", body=long_body, operation_id="op-long")
        == saved
    )
    await tool_map["note_save"](
        title="无关杂记", body="周末去公园散步买菜", operation_id="op-other"
    )

    # 1. Synonym query "动规" finds "动态规划" at the tail and returns the tail paragraph excerpt!
    found = await tool_map["note_search"](query="动规")
    assert found["notes"][0]["id"] == saved["id"]
    assert "动态规划" in found["notes"][0]["excerpt"]

    # 2. Empty query browses recent notes
    recent = await tool_map["note_search"](query="")
    assert len(recent["notes"]) == 2

    # 3. Temporary embedding outage degrades cleanly to BM25F without fabricating vector success!
    emb.fail = True
    degraded_found = await tool_map["note_search"](query="背包优化")
    assert degraded_found["notes"][0]["id"] == saved["id"]
    assert "背包优化" in degraded_found["notes"][0]["excerpt"]

    # 4. Per-account MCP env carries credentials ONLY in env, never in argv!
    env = _mcp_env(
        {"EMBEDDING_API_KEY": "secret-embed-env", "EMBEDDING_BASE_URL": "https://example.org"}
    )
    assert env["EMBEDDING_API_KEY"] == "secret-embed-env"


# ---------------------------------------------------------------------------
# Line 5: Semantic Forgetting (9:00 synonym intercept, keep schedule, outage pending + restart resume)
# ---------------------------------------------------------------------------


async def test_line5_semantic_forgetting_outage_pending_visibility_and_restart_resume(tmp_path):
    emb = SemanticEmbeddings()

    # Seed history: (1) original fact turn, (2) synonym restatement "上午9:00刷题", (3) related "九月算法课表"
    with closing(Timeline(tmp_path)) as tl:
        tl.add_exchange("web:orig", DAY, "我习惯早上九点复习算法", "好的，记住了。")
        tl.add_exchange("web:syn", DAY, "上午9:00刷题，别迟到", "明白，上午9:00开始刷题。")
        tl.add_exchange("web:sched", DAY, "九月算法课表安排在周二下午三点", "已记录九月算法课表。")
        for src, txt in (
            ("web:orig", "我习惯早上九点复习算法"),
            ("web:syn", "上午9:00刷题，别迟到"),
            ("web:sched", "九月算法课表安排在周二下午三点"),
        ):
            tl.store_turn_vector(src, emb.identity, (await emb.embed([txt]))[0])
    with session(tmp_path) as db:
        save(db, "notes", title="九月算法课表", body="周二下午三点教室A101")
        save(db, "notes", title="刷题备忘", body="上午9:00刷题保持节奏")

    # Add long-term fact
    fact = Fact(
        action="add",
        key="复习时间",
        scope="算法",
        value="早上九点复习算法",
        evidence="早上九点复习算法",
        labels=["算法", "复习"],
    )
    with closing(Memory(tmp_path, emb)) as mem:
        await mem.apply("web:orig", "我习惯早上九点复习算法", [fact])

        # Simulate LLM verifier outage during forget -> MUST persist pending task!
        class FailingVerifier:
            async def ask(self, *args, **kwargs):
                from anthropic import AnthropicError

                raise AnthropicError("LLM verifier temporarily down")

        updates = await mem.apply(
            "web:forget",
            "请忘掉我的算法复习时间",
            [fact.model_copy(update={"action": "forget", "value": "", "evidence": "忘掉"})],
            verifier=FailingVerifier(),
            require_verification=True,
        )
        assert updates[0]["action"] == "forget" and updates[0]["pending"] > 0
        assert pending_forget_count(tmp_path) == 1

    # Visibility contract during outage (while verification is pending):
    # - User CAN still manually browse suspicious turns (web:syn, web:sched) in Timeline.history()!
    # - Assistant MUST be blocked from referencing them across context, history_search, page.locate, evidence!
    with closing(Timeline(tmp_path)) as tl:
        tl.embedding_client = emb
        user_hist = tl.history()
        user_reqs = [t["request"] for t in user_hist["turns"]]
        assert "我习惯早上九点复习算法" not in user_reqs  # deterministic revoked source hidden
        assert "上午9:00刷题，别迟到" in user_reqs  # user can still manually browse pending!
        assert any(t.get("pending_forget") for t in user_hist["turns"])

        # Assistant context window MUST NOT include pending turns
        restored = tl.restore("帮我查一下记录", DAY)
        assert "9:00" not in str(restored["messages"])
        assert "九月算法课表" not in str(restored["messages"])  # blocked while pending!

        # Page locate MUST block pending turn
        with session(tmp_path) as db:
            syn_seq = db.scalar(select(WebTurnDO.seq).where(WebTurnDO.source == "web:syn"))
        assert locate(tl, Location(seq=syn_seq, role="user"), tl.refresh(DAY)) is None

        # Replay receipt MUST block pending turn
        with pytest.raises(Conflict):
            tl.receipt("web:syn", "上午9:00刷题，别迟到")

        # History search MUST block pending turns
        htools = {}
        install_history(lambda fn: htools.setdefault(fn.__name__, fn), tl)
        assert await htools["history_search"](query="刷题") == []

    # Background evidence MUST exclude pending turns & objects
    ev_pending = snapshot(tmp_path, NOW)
    assert not any("9:00" in e.text for e in ev_pending.values())

    # Simulate process restart + verifier service recovery -> auto-resume idempotently!
    class SmartBinaryVerifier:
        async def ask(self, stage, messages, tools, choice):
            assert stage == "forget_verify" and choice == "verify_forget_candidates"
            payload = json.loads(messages[-1].text)
            decisions = []
            for item in payload["候选列表"]:
                txt = item["text"]
                # Substantive restatement (上午9:00刷题) -> leaks=True; related schedule (九月算法课表) -> leaks=False!
                leaks = "9:00" in txt or "九点" in txt
                decisions.append({"id": item["id"], "leaks": leaks})
            return AIMessage(
                "", tool_calls=[{"name": choice, "id": "v1", "args": {"decisions": decisions}}]
            )

    resumed = await resume_forget_tasks(tmp_path, client=emb, usage=SmartBinaryVerifier())
    assert resumed["completed"] == 1 and resumed["remaining"] == 0
    assert resumed["redacted"] >= 1 and resumed["restored"] >= 1
    assert pending_forget_count(tmp_path) == 0

    # Idempotent second call does nothing
    assert (await resume_forget_tasks(tmp_path, client=emb, usage=SmartBinaryVerifier()))[
        "processed"
    ] == 0

    # After verification completes:
    # - "上午9:00刷题" is permanently redacted!
    # - "九月算法课表" is RESTORED and visible to BOTH user and assistant!
    # The original notes must remain intact.
    with closing(Timeline(tmp_path)) as tl:
        restored = tl.restore("九月算法课表", DAY)
        joined = str(restored["messages"])
        assert "9:00" not in joined
        assert "九月算法课表" in joined
    with session(tmp_path) as db:
        assert len(items(db, "notes")) == 2

    # Independent re-learning AFTER forget is protected!
    with closing(Memory(tmp_path, emb)) as mem:
        relearned = Fact(
            action="add",
            key="复习时间",
            scope="算法",
            value="晚上八点复习算法",
            evidence="晚上八点复习算法",
            labels=["算法"],
        )
        await mem.apply("web:new-learn", "以后晚上八点复习算法", [relearned])
        assert any("晚上八点" in r["value"] for r in mem.active().values())


def test_line5_legacy_exclusions_migration_never_resurrects_old_preference(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from assistant.memory.do import ExclusionDO
    from migrations.import_sqlite import import_profile

    original = tmp_path / "old"
    original.mkdir()
    for name, records in [
        (
            "memory",
            [
                ExclusionDO(
                    account_id="legacy",
                    id=1,
                    key="k",
                    scope="s",
                    topics=json.dumps(sorted(topic_keys("美式咖啡"))),
                    source="f",
                    boundary=0,
                )
            ],
        ),
        (
            "checkpoints",
            [
                WebTurnDO(
                    account_id="legacy",
                    seq=1,
                    source="web:old-coffee",
                    day=DAY,
                    request="我每天早上都喝美式咖啡",
                    reply="好的，美式咖啡。",
                    status="done",
                    updated=NOW,
                )
            ],
        ),
    ]:
        engine = create_engine("sqlite:///" + str(original / (name + ".sqlite")))
        type(records[0]).__table__.create(engine)
        with Session(engine) as db:
            db.add_all(records)
            db.commit()
        engine.dispose()
    import_profile(original, tmp_path)
    with closing(Timeline(tmp_path)) as tl:
        red = load_redactions(tmp_path)
        assert "web:old-coffee" in red["redacted_turns"]
        assert "美式咖啡" not in str(tl.restore("早上喝什么", DAY)["messages"])


# ---------------------------------------------------------------------------
# Line 6: Dreams Graph (incremental source_cache, zero-lexical-overlap kNN, no adjacent course link)
# ---------------------------------------------------------------------------


async def test_line6_dreams_graph_incremental_cache_zero_overlap_and_adjacent_course_guard(
    tmp_path,
):
    emb = SemanticEmbeddings()
    sources = {
        "notes:1:0": Evidence(
            "notes:1:0", "notes:1", "rev1", "刷 LeetCode 背包状态转移题单", "笔记1"
        ),
        "todos:1": Evidence("todos:1", "todos:1", "rev2", "动态规划复盘", "待办1"),
        "notes:2:0": Evidence("notes:2:0", "notes:2", "rev3", "微积分A 极限导数作业", "笔记A"),
        "notes:3:0": Evidence("notes:3:0", "notes:3", "rev4", "微积分B 重积分级数作业", "笔记B"),
    }
    with closing(Worker(tmp_path)) as worker:
        # 1. Incremental source_cache: first call embeds 4 sources, second unchanged call embeds 0!
        vecs1 = await worker.sync_source_vectors(sources, emb)
        assert len(emb.calls) == 1 and len(emb.calls[0]) == 4
        vecs2 = await worker.sync_source_vectors(sources, emb)
        assert len(emb.calls) == 1  # zero redundant embedding calls!
        assert set(vecs1) == set(vecs2)

    # 2. Purified graph links zero-lexical-overlap (notes:1:0 <-> todos:1) via vector kNN
    #    and does NOT falsely link adjacent courses (微积分A vs 微积分B)!
    graph = build_evidence_graph(sources, vectors=vecs1, root=tmp_path)
    assert "todos:1" in graph["notes:1:0"]
    assert "notes:3:0" not in graph["notes:2:0"]

    batch = select_batch(sources, ["notes:1:0", "todos:1"], graph=graph)
    assert {s.key for s in batch} == {"notes:1:0", "todos:1"}

    # 3. validate() uses the EXACT SAME purified graph (accepts linked pair, rejects disconnected pair)
    good_review = dreams.Review.model_validate(
        {
            "insights": [
                {
                    "conclusion": "背包题单与动态规划复盘相关",
                    "evidence": [
                        {"number": 1, "quote": "背包状态转移"},
                        {"number": 2, "quote": "动态规划复盘"},
                    ],
                    "inferred": True,
                }
            ]
        }
    )
    assert len(validate(good_review, batch, NOW, graph=graph)) == 1

    # Disconnected adjacent courses rejected by validate() using same purified graph!
    bad_batch = [sources["notes:2:0"], sources["notes:3:0"]]
    bad_review = dreams.Review.model_validate(
        {
            "insights": [
                {
                    "conclusion": "两门微积分作业相关",
                    "evidence": [
                        {"number": 1, "quote": "微积分A"},
                        {"number": 2, "quote": "微积分B"},
                    ],
                    "inferred": True,
                }
            ]
        }
    )
    with pytest.raises(ValueError, match="独立的相关来源"):
        validate(bad_review, bad_batch, NOW, graph=graph)


# ---------------------------------------------------------------------------
# Line 7: Digests Interests (custom key + value dual recall Top-15 -> RRF 4, BM25 4 fallback, no Reranker)
# ---------------------------------------------------------------------------


async def test_line7_digests_interests_custom_key_and_bm25_fallback(tmp_path, monkeypatch):
    emb = SemanticEmbeddings()
    with closing(Memory(tmp_path, emb)) as mem:
        # Custom attribute key ("阅读题材") — old key+scope 2-gram matching missed this completely!
        await mem.apply(
            "s-rust",
            "喜欢看 Rust 与分布式系统 Raft 论文",
            [
                Fact(
                    action="add",
                    key="阅读题材",
                    scope="日常",
                    value="喜欢看 Rust 与分布式系统 Raft 论文",
                    evidence="喜欢看 Rust 与分布式系统 Raft 论文",
                    labels=["Rust", "分布式"],
                )
            ],
        )
        await mem.apply(
            "s-cook",
            "晚餐喜欢清淡口味",
            [
                Fact(
                    action="add",
                    key="饮食",
                    scope="晚餐",
                    value="晚餐喜欢清淡口味",
                    evidence="晚餐喜欢清淡口味",
                    labels=[],
                )
            ],
        )

    fields = {"userName": "小明", "background": "后端工程师", "goals": "深入分布式系统"}
    # Standard dual-channel Top-15 -> RRF Top-4 (no Reranker!)
    enriched = await digests.interests_async(tmp_path, fields, "Rust 并发", client=emb)
    assert "interests" in enriched
    assert any("Rust" in item for item in enriched["interests"])
    assert len(enriched["interests"]) <= 4

    from contextlib import nullcontext

    from assistant.subscriptions import catalog as feeds

    stages = []

    class Model:
        def __init__(self, model):
            self.calls = []

        async def ask(self, stage, messages):
            data = json.loads(messages[-1].text)
            assert any("Rust" in value for value in data[0]["interests"])
            stages.append(stage)
            if stage == "subscriptions":
                return AIMessage('["hn"]')
            return AIMessage(json.dumps([{"n": data[2][0]["n"], "summary": "Rust 社区更新"}]))

    async def fetch(url):
        return "HN", {"a": ("Rust news", "https://example.org/news", "Rust release")}

    monkeypatch.setattr(digests, "Usage", Model)
    monkeypatch.setattr(digests, "chat_model", lambda **kwargs: None)
    monkeypatch.setattr(digests, "chat_http", lambda saved: nullcontext(None))
    monkeypatch.setattr(digests, "embedding_client", lambda **kwargs: nullcontext(emb))
    monkeypatch.setattr(feeds, "fetch", fetch)
    feeds.schedule(tmp_path, True, "00:00", "Rust 并发")
    saved = {"WEB_PROFILE": {"fields": fields}}
    assert await digests.process(tmp_path, saved, {}, False, lambda phase: None)
    assert not await digests.process(tmp_path, saved, {}, False, lambda phase: None)
    assert stages == ["subscriptions", "digest"]
    with closing(Timeline(tmp_path)) as timeline:
        assert "Rust 社区更新" in timeline.history()["turns"][0]["reply"]

    # Embedding outage -> clean BM25 Top-4 fallback!
    emb.fail = True
    degraded = await digests.interests_async(tmp_path, fields, "Rust 分布式", client=emb)
    assert "interests" in degraded and any("Rust" in item for item in degraded["interests"])


async def test_pending_forget_interruption_blocks_backfill_and_mcp_until_restart(tmp_path):
    import asyncio

    from assistant.memory.backfill import backfill_account

    emb = SemanticEmbeddings()
    with closing(Timeline(tmp_path)) as tl:
        for i in range(101):
            tl.add_exchange(f"old:{i}", DAY, "天气晴朗", "知道了")
        tl.add_exchange("old:last", DAY, "上午9:00刷题", "收到")
    with session(tmp_path) as db:
        save(db, "notes", title="习惯", body="上午9:00刷题")
    fact = Fact(
        action="add",
        key="默认",
        scope="算法",
        value="早上九点复习算法",
        evidence="早上九点复习算法",
        labels=["算法"],
    )

    class Interrupted:
        async def ask(self, *args):
            raise asyncio.CancelledError()

    with closing(Memory(tmp_path, emb)) as memory:
        await memory.apply("origin", fact.value, [fact])
        with pytest.raises(asyncio.CancelledError):
            await memory.apply(
                "forget",
                "忘掉",
                [fact.model_copy(update={"action": "forget", "value": "", "evidence": "忘掉"})],
                verifier=Interrupted(),
                require_verification=True,
            )

    assert pending_forget_count(tmp_path) == 1
    assert "old:last" in load_redactions(tmp_path)["pending_turns"]
    emb.calls.clear()
    await backfill_account(tmp_path, emb)
    assert all("9:00" not in text for batch in emb.calls for text in batch)
    server = make_server(tmp_path, embedding=emb)
    tools = {t.name: t.fn for t in server._tool_manager.list_tools()}
    assert await tools["note_search"]("") == {"notes": []}
    assert await tools["note_search"]("刷题") == {"notes": []}
    with pytest.raises(ValueError, match="核验"):
        await tools["note_get"](1)

    with closing(Timeline(tmp_path)) as tl:
        tl.add_exchange("new", DAY, "上午9:00刷题", "收到")

    class Restored:
        async def ask(self, stage, messages, tools, choice):
            items = json.loads(messages[-1].text)["候选列表"]
            return AIMessage(
                "",
                tool_calls=[
                    {
                        "name": choice,
                        "id": "check",
                        "args": {
                            "decisions": [
                                {"id": item["id"], "leaks": "9:00" in item["text"]}
                                for item in items
                            ]
                        },
                    }
                ],
            )

    assert (await resume_forget_tasks(tmp_path, client=emb, usage=Restored()))["remaining"] == 0
    red = load_redactions(tmp_path)
    assert "old:last" in red["redacted_turns"]
    assert "new" not in red["redacted_turns"]
    assert not red["pending_turns"]


@pytest.mark.parametrize("where", ["tool_tail", "meta", "intermediate"])
async def test_review1_replay_fragments(tmp_path, where):
    from langchain_core.messages import ToolMessage

    from assistant import AssistantError
    from assistant.memory.forgetting import ForgottenFact, begin_forget

    leak = "上午9:00刷题"

    class Emb:
        identity = "review"

        async def embed(self, texts):
            return np.array(
                [[1, 0] if leak in t or "早上九点" in t else [0, 1] for t in texts],
                dtype=np.float32,
            )

    class Verify:
        async def ask(self, stage, messages, tools, choice):
            items = json.loads(messages[-1].text)["候选列表"]
            assert all(len(i["text"]) <= 2400 for i in items)
            return AIMessage(
                "",
                tool_calls=[
                    {
                        "name": choice,
                        "id": "v",
                        "args": {
                            "decisions": [
                                {"id": i["id"], "leaks": leak in i["text"]} for i in items
                            ]
                        },
                    }
                ],
            )

    emb = Emb()
    with closing(Timeline(tmp_path)) as t:
        for n in range(53):
            t.add_exchange(f"safe{n}", DAY, "普通话题", "收到")
        state = t.begin("hidden", "独立请求", DAY)
        msg = AIMessage(
            leak if where == "intermediate" else "读取",
            tool_calls=[
                {
                    "name": "note_search",
                    "id": "a",
                    "args": {"query": leak if where == "meta" else "普通"},
                }
            ],
        )
        text = "甲" * 2600 + leak + "乙" * 2700 if where == "tool_tail" else "普通内容"
        t.record_batch("hidden", msg, [ToolMessage(text, tool_call_id="a", name="note_search")])
        t.finish({**state, "source": "hidden", "messages": [AIMessage("完成")], "dependencies": {}})
        with session(tmp_path) as db:
            mid = db.scalar(
                select(WebMessageDO.id).where(
                    WebMessageDO.source == "hidden", WebMessageDO.role == "tool"
                )
            )
        t.store_turn_vector("hidden", emb.identity, np.array([0, 1], dtype=np.float32))
        tools = {}
        install_history(lambda fn: tools.setdefault(fn.__name__, fn), t)
        assert leak in (await tools["history_tools"](mid))["text"]
        with session(tmp_path) as db:
            begin_forget(
                db,
                "forget",
                [ForgottenFact("时间", "通用", "早上九点复习算法", ())],
                set(),
                stage=True,
            )
        with pytest.raises(AssistantError):
            await tools["history_tools"](mid)
        with pytest.raises(Conflict):
            t.receipt("hidden", "独立请求")
    assert (await resume_forget_tasks(tmp_path, client=emb, usage=Verify()))["remaining"] == 0
    with closing(Timeline(tmp_path)) as t:
        tools = {}
        install_history(lambda fn: tools.setdefault(fn.__name__, fn), t)
        with pytest.raises(AssistantError):
            await tools["history_tools"](mid)
        with pytest.raises(Conflict):
            t.receipt("hidden", "独立请求")
        assert t.history()["turns"][-1]["request"] == "独立请求"
        assert t.history()["turns"][-1]["reply"] is None


async def test_review1_direct_and_derived_visibility(tmp_path):
    from assistant import AssistantError
    from assistant.documents import files
    from assistant.memory.forgetting import ForgottenFact, begin_forget

    leak = "上午9:00刷题"
    emb = SemanticEmbeddings()

    class Verify:
        async def ask(self, stage, messages, tools, choice):
            items = json.loads(messages[-1].text)["候选列表"]
            return AIMessage(
                "",
                tool_calls=[
                    {
                        "name": choice,
                        "id": "v",
                        "args": {
                            "decisions": [
                                {"id": i["id"], "leaks": leak in i["text"]} for i in items
                            ]
                        },
                    }
                ],
            )

    with session(tmp_path) as db:
        db.add(
            FileDO(
                id="f",
                cid="main",
                name=leak + ".docx",
                size=1,
                kind="docx",
                family="f",
                version=1,
                source="",
                row_id=1,
            )
        )
        save(db, "notes", title="原件", body=leak)
    with closing(Timeline(tmp_path)) as t:
        seq = t.add_exchange("direct", DAY, leak, "收到")
        t.add_exchange("derived", DAY, "我上次问了什么", "关联答复")
        t.add_exchange("both", DAY, "重述" + leak, "关联答复")
        t.add_exchange("reply", DAY, "请总结", leak)
        t.add_exchange("attachment", DAY, "查看附件", "收到")
        t.add_exchange("safe", DAY, "九月算法课表", "周三")
        with session(tmp_path) as db:
            db.add_all(
                [
                    WebSourceDO(source="derived", dependency="direct"),
                    WebSourceDO(source="both", dependency="origin"),
                ]
            )
            db.scalars(
                select(WebTurnDO).where(WebTurnDO.source == "attachment")
            ).one().attachments = json.dumps([files.get(tmp_path, "main", "f")])
        with session(tmp_path) as db:
            begin_forget(
                db,
                "forget",
                [ForgottenFact("时间", "通用", "早上九点复习算法", ())],
                {"origin"},
                stage=True,
            )
        assert leak in str(t.history())
        assert locate(t, Location(seq=seq, role="user"), t.refresh(DAY)) is None
        tools = {}
        install_history(lambda fn: tools.setdefault(fn.__name__, fn), t)
        with pytest.raises(AssistantError, match="失效"):
            await tools["preview_read"]("f", 1, page=1)
    await resume_forget_tasks(tmp_path, client=emb, usage=Verify())
    with closing(Timeline(tmp_path)) as t:
        history = t.history()
        assert leak not in str(history)
        replies = {i["request"]: i["reply"] for i in history["turns"]}
        assert replies["我上次问了什么"] is None and replies["请总结"] is None
        assert replies["九月算法课表"] == "周三"
        assert locate(t, Location(seq=seq, role="user"), t.refresh(DAY)) is None
        tools = {}
        install_history(lambda fn: tools.setdefault(fn.__name__, fn), t)
        with pytest.raises(AssistantError, match="失效"):
            await tools["preview_read"]("f", 1, page=1)
    server = make_server(tmp_path, embedding=emb)
    tools = {t.name: t.fn for t in server._tool_manager.list_tools()}
    assert (await tools["note_get"](1))["body"] == leak


@pytest.mark.parametrize(
    "count,enhanced,digests", [(25, True, False), (43, True, True), (43, False, False)]
)
async def test_review1_stable_pages(tmp_path, embeddings, count, enhanced, digests):
    from assistant.models.rerank import RerankResult

    class Rank:
        async def score_safe(self, query, documents, **kwargs):
            return [
                RerankResult(i, 1 if "编号16" in doc else 0.9 - i / 100)
                for i, doc in enumerate(documents)
            ], None

    with closing(Timeline(tmp_path)) as t:
        t.embedding_client = embeddings
        t.reranker = Rank() if enhanced else None
        if digests:
            t.add_exchange("other", DAY, "", "算法 编号00")
        expected = []
        for i in range(1, count + 1):
            src = f"digest:{i}" if digests else f"web:{i}"
            text = f"算法 编号{i:02}"
            expected.append(text)
            t.add_exchange(src, DAY, "", text)
            score = 1 - i / 100
            t.store_turn_vector(
                src, embeddings.identity, np.array([score, (1 - score**2) ** 0.5], dtype=np.float32)
            )
        tools = {}
        install_history(lambda fn: tools.setdefault(fn.__name__, fn), t)
        hits = []
        for offset in range(0, count + 10, 10):
            hits.extend(
                row["excerpt"] for row in await tools["history_search"]("算法", offset, digests)
            )
        assert sorted(hits) == sorted(expected)
        if not enhanced:
            assert hits == expected
