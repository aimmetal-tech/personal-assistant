"""Tests for mandatory Web Qianwen Embedding config, optional Reranker config, migrations, cross-account isolation, and resumable backfill."""

import json
from collections import Counter
from contextlib import asynccontextmanager, closing
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import numpy as np
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from assistant import AssistantError
from assistant.conversations.timeline import Timeline
from assistant.database.session import session
from assistant.mcp_server.dao import save
from assistant.memory.backfill import backfill_account, backfill_status
from assistant.memory.do import ExpiryDO, FactDO, ProcessedDO
from assistant.models import settings
from assistant.models.embeddings import Embeddings
from assistant.models.settings import (
    QIANWEN_EMBEDDING_DIM,
    QIANWEN_EMBEDDING_MODEL,
    QIANWEN_EMBEDDING_URL,
    validate_qianwen_embedding_key,
    validate_qianwen_embedding_url,
)
from assistant.retrieval.dao import get_meta
from assistant.retrieval.do import (
    BM25DocumentDO,
    FactVectorDO,
    NoteChunkDO,
    NoteChunkVectorDO,
    WebTurnVectorDO,
)
from assistant.retrieval.projections import (
    account_lexicon,
    rebuild_indexes,
)
from web.accounts import account as account_config
from web.accounts import account as accounts
from web.application import app as server
from web.auth.do import UserDO


def test_qianwen_key_and_url_validation_rejects_token_plan_and_wrong_hosts():
    assert validate_qianwen_embedding_url(QIANWEN_EMBEDDING_URL) == QIANWEN_EMBEDDING_URL
    assert (
        validate_qianwen_embedding_url(
            "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1"
        )
        == QIANWEN_EMBEDDING_URL
    )
    for bad_url in (
        "https://cn-beijing.maas.qianwenaiapi.com:8443/compatible-mode/v1/embeddings",
        "https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings",
        "https://coding.dashscope.aliyuncs.com/v1/embeddings",
        "https://token-plan.example.com/v1/embeddings",
        "http://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1/embeddings",
        "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1/embeddings?x=1",
    ):
        with pytest.raises(AssistantError):
            validate_qianwen_embedding_url(bad_url)

    assert validate_qianwen_embedding_key("sk-qw-payg-valid-key") == "sk-qw-payg-valid-key"
    for bad_key in ("", "   ", "sk-sp-tokenplan123", "my-token-plan-key", "bad key with spaces"):
        with pytest.raises(AssistantError):
            validate_qianwen_embedding_key(bad_key)


@pytest.fixture
async def web_client(tmp_path, monkeypatch):
    monkeypatch.setattr(account_config, "PROFILE", tmp_path / "profile")
    for fields in settings.GROUPS.values():
        for name in fields:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("web.onboarding.profile.test_connection", AsyncMock())
    host = "127.0.0.1:8092"
    app = server.create_app(host)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://" + host,
            headers={"X-Assistant": "web"},
        ) as client,
    ):
        yield client


async def test_web_mandatory_qianwen_embedding_onboarding_legacy_browsing_and_reset(
    web_client, monkeypatch
):
    # Mock minimal synthetic embedding check validating 1024-dim vector and Qianwen Beijing URL.
    embed_calls = []

    def mock_embed_transport(request):
        assert str(request.url) == QIANWEN_EMBEDDING_URL
        body = json.loads(request.content)
        assert body["model"] == QIANWEN_EMBEDDING_MODEL
        embed_calls.append((request.headers["authorization"], body["input"]))
        if request.headers["authorization"] == "Bearer sk-bad-dim":
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0, 0.0]}]})
        if request.headers["authorization"] == "Bearer sk-zero-vec":
            return httpx.Response(
                200, json={"data": [{"index": 0, "embedding": [0.0] * QIANWEN_EMBEDDING_DIM}]}
            )
        vec = [0.0] * QIANWEN_EMBEDDING_DIM
        vec[0] = 1.0
        return httpx.Response(
            200,
            json={
                "data": [{"index": i, "embedding": vec} for i in range(len(body["input"]))],
                "usage": {"prompt_tokens": 6},
            },
        )

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def mock_emb_client(*, transport=None, settings=None):
        async with httpx.AsyncClient(transport=httpx.MockTransport(mock_embed_transport)) as http:
            yield Embeddings(
                http,
                QIANWEN_EMBEDDING_MODEL,
                QIANWEN_EMBEDDING_URL,
                (settings or {}).get("EMBEDDING_API_KEY", ""),
            )

    monkeypatch.setattr("web.onboarding.profile.embedding_client", mock_emb_client)
    monkeypatch.setattr("assistant.memory.maintenance.embedding_client", mock_emb_client)

    # Setup profile & LLM first (without embedding)
    prof = (await web_client.get("/api/profile")).json()
    prof["fields"]["userName"] = "小明"
    prof["step"] = 6
    await web_client.put("/api/profile", json=prof)
    await web_client.post(
        "/api/settings/LLM",
        json={"url": "https://example.invalid", "model": "chat", "key": "llm-secret"},
    )
    assert (await web_client.get("/api/profile")).json()["tested"]
    assert not (await web_client.get("/api/profile")).json()["embeddingTested"]

    # Cannot bypass onboarding completion without Qianwen Embedding Key!
    r = await web_client.post("/api/onboarding/complete", json={})
    assert r.status_code == 400 and "Embedding" in r.json()["error"]

    # Rejects local Ollama, Token Plan key, wrong URL, missing confirmation, wrong dim, zero vector
    assert (
        await web_client.post(
            "/api/settings/EMBEDDING", json={"local": True, "model": "qwen3-embedding:0.6b"}
        )
    ).status_code == 400
    assert (
        await web_client.post(
            "/api/settings/EMBEDDING", json={"key": "sk-sp-tokenplan", "confirm": True}
        )
    ).status_code == 400
    assert (
        await web_client.post(
            "/api/settings/EMBEDDING",
            json={
                "url": "https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings",
                "key": "sk-qw-payg-key",
                "confirm": True,
            },
        )
    ).status_code == 400
    assert (
        await web_client.post(
            "/api/settings/EMBEDDING", json={"key": "sk-qw-payg-key", "confirm": False}
        )
    ).status_code == 400
    assert (
        await web_client.post(
            "/api/settings/EMBEDDING", json={"key": "sk-bad-dim", "confirm": True}
        )
    ).status_code == 400
    assert (
        await web_client.post(
            "/api/settings/EMBEDDING", json={"key": "sk-zero-vec", "confirm": True}
        )
    ).status_code == 400

    # Legacy user scenario: seed completed profile & old history WITHOUT valid embedding ->
    # can STILL browse history, conversations, profile, settings; chat is blocked until key is filled!
    legacy = settings.read_settings()
    legacy["WEB_PROFILE"]["version"] = 1
    legacy.update(
        EMBEDDING_BASE_URL="https://legacy.invalid/v1",
        EMBEDDING_API_KEY="old-key",
        EMBEDDING_MODEL="legacy",
    )
    settings.write_settings(legacy)
    assert (await web_client.get("/api/profile")).json()["completed"]
    assert (
        await web_client.post("/api/settings/EMBEDDING", json={"key": "", "confirm": True})
    ).status_code == 400
    assert not any("old-key" in auth for auth, _ in embed_calls)
    with closing(Timeline(account_config.PROFILE)) as tl:
        tl.add_exchange("web:legacy-1", "2026-12-20", "旧记录提问", "旧记录回答")
    assert (await web_client.get("/api/history")).json()["turns"][0]["request"] == "旧记录提问"
    assert (
        await web_client.post("/api/chat", json={"request_id": str(uuid4()), "text": "继续聊天"})
    ).status_code == 400

    # Valid Qianwen Beijing pay-as-you-go key verifies, saves without echoing key, and enables onboarding!
    saved_res = await web_client.post(
        "/api/settings/EMBEDDING", json={"key": "sk-qw-payg-valid", "confirm": True}
    )
    assert saved_res.status_code == 200
    assert "sk-qw-payg-valid" not in saved_res.text
    assert saved_res.json()["EMBEDDING"]["tested"] is True
    assert saved_res.json()["EMBEDDING"]["model"] == QIANWEN_EMBEDDING_MODEL
    assert saved_res.json()["EMBEDDING"]["dim"] == QIANWEN_EMBEDDING_DIM

    import asyncio

    async with asyncio.timeout(5):
        while not any("旧记录提问" in text for _, batch in embed_calls for text in batch):
            await asyncio.sleep(0.01)
    assert all(
        auth == "Bearer sk-qw-payg-valid"
        for auth, batch in embed_calls
        if any("旧记录提问" in text for text in batch)
    )
    assert (await web_client.get("/api/profile")).json()["fields"]["userName"] == "小明"
    # Same-address key reuse works with blank key
    reuse_res = await web_client.post("/api/settings/EMBEDDING", json={"key": "", "confirm": True})
    assert reuse_res.status_code == 200 and "sk-qw-payg-valid" not in reuse_res.text

    # Onboarding completes now!
    done = await web_client.post("/api/onboarding/complete", json={})
    assert done.status_code == 200 and done.json()["completed"] is True

    # Configure optional Reranker + verify test endpoint + reset preserves ALL model configs including Embedding & Rerank!
    def mock_rerank_transport(request):
        assert request.headers["authorization"] == "Bearer rr-secret-key"
        return httpx.Response(
            200,
            json={
                "results": [
                    {"index": 0, "relevance_score": 0.91},
                    {"index": 1, "relevance_score": 0.12},
                ],
                "usage": {"total_tokens": 18},
            },
        )

    from assistant.models.rerank import Reranker, validate_rerank_config

    @asynccontextmanager
    async def mock_rr_client(*, transport=None, settings=None, timeout=8.0):
        ep, key, mod, proto = validate_rerank_config(
            settings["RERANK_BASE_URL"],
            settings["RERANK_API_KEY"],
            settings["RERANK_MODEL"],
            settings.get("RERANK_PROTOCOL", "auto"),
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(mock_rerank_transport)) as http:
            yield Reranker(http, mod, ep, proto, key)

    monkeypatch.setattr("web.settings.routes.rerank_client", mock_rr_client)
    rr_save = await web_client.post(
        "/api/settings/RERANK",
        json={
            "url": "https://api.jina.ai/v1/rerank",
            "key": "rr-secret-key",
            "model": "jina-reranker-v2",
            "protocol": "jina",
        },
    )
    assert rr_save.status_code == 200 and "rr-secret-key" not in rr_save.text
    assert rr_save.json()["RERANK"]["protocol"] == "jina"
    rr_test = await web_client.post("/api/settings/RERANK/test", json={})
    assert rr_test.status_code == 200 and rr_test.json()["ok"] is True

    # Reset assistant preserves LLM, Qianwen Embedding (and tested/confirmed), Rerank, and clears data!
    reset_res = await web_client.post("/api/assistant/reset", json={"confirm": True})
    assert reset_res.status_code == 200
    after_prof = (await web_client.get("/api/profile")).json()
    assert after_prof["tested"] is True and after_prof["embeddingTested"] is True
    assert not after_prof["completed"]
    persisted = settings.read_settings()
    assert persisted["EMBEDDING_API_KEY"] == "sk-qw-payg-valid"
    assert persisted["RERANK_API_KEY"] == "rr-secret-key"


async def test_zero_network_migration_lossless_space_switch_and_resumable_backfill(tmp_path):
    # Seed the pre-index records as they arrive from the legacy importer.
    root = tmp_path / "acct_a"
    root.mkdir()
    old_client = type(
        "OldEmb", (), {"identity": "qwen3-embedding:0.6b", "model": "qwen3-embedding:0.6b"}
    )()
    with session(root) as db:
        for i in range(1, 5):
            db.add(
                FactDO(
                    id=i,
                    key=f"习惯{i}",
                    scope="通用",
                    value=f"每天练习内容{i}",
                    source=f"s{i}",
                    fingerprint=f"fp{i}",
                    labels=json.dumps([f"标签{i}"]),
                    embedding=np.array([1, 0], np.float32).tobytes(),
                    model=old_client.identity,
                )
            )
            db.add(ProcessedDO(source=f"s{i}", digest=f"d{i}", revoked=0))

    with closing(Timeline(root)) as tl:
        tl.add_exchange("web:1", "2026-12-20", "历史消息一", "历史回答一")
        tl.add_exchange("web:2", "2026-12-20", "历史消息二", "历史回答二")
    with session(root) as db:
        save(db, "notes", title="旧笔记", body="动态规划状态转移说明")
        rebuild_indexes(db)
        rebuild_indexes(db)
        docs = Counter(db.scalars(select(BM25DocumentDO.domain)))
        assert docs["facts_fts"] == 4 and docs["notes_fts"] == 1
        assert len(db.scalars(select(NoteChunkDO)).all()) == 1
        assert len(db.scalars(select(FactVectorDO)).all()) == 4
        assert get_meta(db, "memory", "active_model") == old_client.identity
        assert get_meta(db, "memory", "active_dim") == "2"

    # 3. Lossless space switch to new 1024-dim Qianwen space with pause/resume checkpointing!
    new_id = "openai:qianwen_beijing:qwen3.7-text-embedding-flash"
    embed_batches = []
    pause_after = [1]  # pause after 1 batch to verify checkpoint resume without recomputing!

    class StagedEmb:
        identity = new_id
        model = QIANWEN_EMBEDDING_MODEL

        async def embed(self, texts):
            embed_batches.append(list(texts))
            out = np.zeros((len(texts), 1024), dtype=np.float32)
            for idx, txt in enumerate(texts):
                out[idx, idx % 1024] = 1.0
            return out

    # First run: pauses after batch 1 (2 facts) — active_model MUST NOT switch prematurely!
    res1 = await backfill_account(
        root,
        StagedEmb(),
        expected_dim=1024,
        batch_size=2,
        should_pause=lambda: len(embed_batches) >= pause_after[0],
    )
    assert res1["paused"] is True
    with session(root) as db:
        assert get_meta(db, "memory", "active_model") == old_client.identity
        assert Counter(db.scalars(select(FactVectorDO.model))) == {
            old_client.identity: 4,
            new_id: 2,
        }
        db.scalars(select(ProcessedDO).where(ProcessedDO.source == "s4")).one().revoked = 1

    # Second run: resumes from checkpoint, NEVER re-embeds first 2 facts, skips revoked s4, atomically switches!
    before_calls = len(embed_batches)
    res2 = await backfill_account(root, StagedEmb(), expected_dim=1024, batch_size=2)
    assert res2["paused"] is False and res2["memory"]["switched"] is True
    # Only fact 3 needed embedding in memory domain (not facts 1, 2, or revoked 4)
    all_embedded_texts = [t for batch in embed_batches[before_calls:] for t in batch]
    assert not any(
        "每天练习内容1" in t or "每天练习内容2" in t or "每天练习内容4" in t
        for t in all_embedded_texts
    )
    assert any("每天练习内容3" in t for t in all_embedded_texts)

    with session(root) as db:
        assert get_meta(db, "memory", "active_model") == new_id
        assert get_meta(db, "memory", "active_dim") == "1024"
        assert Counter(db.scalars(select(FactVectorDO.model)))[old_client.identity] == 4

    status = backfill_status(root, new_id, 1024)
    assert status["ready"] is True and status["pending"] == 0

    # Third run: idempotent — zero extra network calls!
    before_noop = len(embed_batches)
    await backfill_account(root, StagedEmb(), expected_dim=1024, batch_size=2)
    assert len(embed_batches) == before_noop


def test_cross_account_lexicon_and_settings_isolation(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_ENCRYPTION_KEY", Fernet.generate_key().decode())
    uid1, uid2 = uuid4().hex, uuid4().hex
    with session(None) as db:
        db.add_all([UserDO(id=uid, email=f"{uid}@example.com") for uid in (uid1, uid2)])
    a1 = accounts.Account(tmp_path, uid1)
    a2 = accounts.Account(tmp_path, uid2)
    for a, key, title in [(a1, "key-u1", "机密代号Alpha"), (a2, "key-u2", "普通笔记Beta")]:
        a.save({"EMBEDDING_API_KEY": key, "EMBEDDING_BASE_URL": QIANWEN_EMBEDDING_URL})
        with session(a.root) as db:
            save(db, "notes", title=title, body="另一账号")
    assert a1.load()["EMBEDDING_API_KEY"] == "key-u1"
    assert a2.load()["EMBEDDING_API_KEY"] == "key-u2"
    assert "机密代号alpha" in account_lexicon(a1.root)
    assert "机密代号alpha" not in account_lexicon(a2.root)


async def test_backfill_rechecks_permission_after_waiting_for_batch(tmp_path, monkeypatch):
    from assistant.memory import backfill

    with session(tmp_path) as db:
        save(db, "notes", title="test", body="private")
    revoked = False
    read = backfill._next_batch
    original = backfill.async_session
    has_batch = False

    def observe(*args):
        nonlocal has_batch
        batch, switched = read(*args)
        has_batch = bool(batch)
        return batch, switched

    @asynccontextmanager
    async def completing(root):
        nonlocal revoked
        async with original(root) as db:
            yield db
        revoked |= has_batch

    client = AsyncMock(identity="synthetic")
    client.embed.return_value = np.array([[1, 0]], dtype=np.float32)
    monkeypatch.setattr(backfill, "_next_batch", observe)
    monkeypatch.setattr(backfill, "async_session", completing)
    result = await backfill_account(tmp_path, client, expected_dim=2, should_pause=lambda: revoked)
    assert revoked and result["paused"]
    client.embed.assert_not_called()


async def test_same_dimension_switch_keeps_history_and_notes_in_old_space_until_complete(tmp_path):
    with closing(Timeline(tmp_path)) as timeline:
        for i in range(3):
            timeline.add_exchange(f"turn:{i}", "2026-12-24", f"问题{i}", f"回答{i}")
    with session(tmp_path) as db:
        for i in range(3):
            save(db, "notes", title=f"标题{i}", body=f"正文{i}")

    class Model:
        def __init__(self, identity):
            self.identity = identity
            self.texts = []

        async def embed(self, texts):
            self.texts.extend(texts)
            return np.tile(
                np.array([1, 0] if self.identity == "old" else [0, 1], dtype=np.float32),
                (len(texts), 1),
            )

    old = Model("old")
    new = Model("new")
    await backfill_account(tmp_path, old, expected_dim=2, batch_size=1)
    for domain, limit in (("checkpoints", 1), ("tools", 4)):
        result = await backfill_account(
            tmp_path,
            new,
            expected_dim=2,
            batch_size=1,
            should_pause=lambda cutoff=limit: len(new.texts) >= cutoff,
        )
        assert result["paused"]
        with session(tmp_path) as db:
            assert get_meta(db, domain, "active_model") == "old"
    await backfill_account(tmp_path, new, expected_dim=2, batch_size=1)
    assert len(new.texts) == len(set(new.texts)) == 6
    with session(tmp_path) as db:
        for domain, table in (("checkpoints", WebTurnVectorDO), ("tools", NoteChunkVectorDO)):
            assert get_meta(db, domain, "active_model") == "new"
            assert Counter(db.scalars(select(table.model))) == {"old": 3, "new": 3}


async def test_review1_cli_active_space_after_expiry(tmp_path):
    from assistant.memory.facts import Fact, Memory

    class Model:
        def __init__(self, name):
            self.identity = name

        async def embed(self, texts):
            return np.tile(
                np.array([1, 0] if self.identity == "old" else [0, 1], dtype=np.float32),
                (len(texts), 1),
            )

    path = tmp_path
    old, new = Model("old"), Model("new")

    def fact(value, key="习惯"):
        return Fact(action="add", key=key, scope="通用", value=value, evidence=value, labels=[])

    with closing(Memory(path, old)) as m:
        await m.apply("one", "晨练", [fact("晨练")])
        await m.apply("two", "晚练", [fact("晚练")])
        await m.apply("expired", "过期", [fact("过期", "其他")])
        with session(path) as db:
            db.add(ExpiryDO(fact_id=3, until=0))
    with pytest.raises(AssistantError, match="已变更"):
        Memory(path, new)
    await backfill_account(tmp_path, new, expected_dim=2)
    with pytest.raises(AssistantError, match="已变更"):
        Memory(path, old)
    with closing(Memory(path, new)) as m:
        await m.apply("three", "喝水", [fact("喝水", "饮食")])
        with session(path) as db:
            db.add(ExpiryDO(fact_id=2, until=0))
    with closing(Memory(path, new)) as m:
        rows = m.active()
        assert rows[1]["value"] == "晨练"
        with session(path) as db:
            compatible = m.compatible_vectors(db, rows, np.array([0, 1], dtype=np.float32))
        assert 1 not in compatible
        await m.apply("four", "游泳", [fact("游泳", "运动")])
    await backfill_account(tmp_path, new, expected_dim=2)
    with closing(Memory(path, new)) as m:
        assert m.active()[1]["model"] == "new"
        with session(path) as db:
            assert len(db.scalars(select(FactVectorDO).where(FactVectorDO.fact_id == 1)).all()) == 2


def test_backfill_status_handles_imported_memory_without_expiry(tmp_path):
    with session(tmp_path) as db:
        db.add(
            FactDO(
                id=1,
                key="习惯",
                scope="通用",
                value="早起",
                source="s1",
                fingerprint="fp1",
                labels="[]",
                embedding=np.array([1, 0], np.float32).tobytes(),
                model="old",
            )
        )
    status = backfill_status(tmp_path, "new", 1024)
    assert status["total"] == 1 and status["done"] == 0 and status["ready"] is False


async def test_site_groups_stay_runtime_only(web_client, monkeypatch):
    for key, value in {
        "LLM_BASE_URL": "https://site.example/v1",
        "LLM_MODEL": "vision",
        "LLM_PROTOCOL": "openai-responses",
        "LLM_API_KEY": "synthetic-site-llm",
        "EMBEDDING_API_KEY": "synthetic-site-embedding",
        "RERANK_API_KEY": "synthetic-site-rerank",
        "RERANK_BASE_URL": "https://api.cohere.com/v2/rerank",
        "RERANK_MODEL": "rerank-v3.5",
        "DASHSCOPE_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "DASHSCOPE_API_KEY": "synthetic-site-intent",
    }.items():
        monkeypatch.setenv("SITE_" + key, value)
    monkeypatch.setattr("web.onboarding.profile.test_embedding", AsyncMock())
    monkeypatch.setattr(
        "assistant.memory.maintenance.backfill_account", AsyncMock(return_value={"paused": False})
    )
    cfg = (await web_client.get("/api/settings")).json()
    assert all(item["site"] and not item["saved"] for item in cfg.values())
    assert "synthetic-site" not in str(cfg)
    assert (await web_client.get("/api/providers")).json()["providers"] == []
    assert (await web_client.post("/api/settings/LLM/test", json={})).json()["tested"]
    response = await web_client.post("/api/settings/EMBEDDING/test", json={"confirm": True})
    assert response.json()["profile"]["embeddingTested"]
    assert "synthetic-site" not in str(settings.read_settings())
    for group, body in [
        ("LLM", {"url": "https://site.example/v1", "model": "other"}),
        ("EMBEDDING", {"confirm": True}),
        ("RERANK/test", {"url": "https://api.cohere.com/v2/rerank", "model": "other"}),
    ]:
        assert (await web_client.post("/api/settings/" + group, json=body)).status_code == 400
    custom = await web_client.post(
        "/api/settings/LLM",
        json={"url": "https://custom.example", "model": "user", "key": "user-key"},
    )
    assert not custom.json()["LLM"]["site"] and custom.json()["EMBEDDING"]["site"]
    runtime = settings.web_settings(settings.UserSettings(settings.read_settings()))
    assert runtime["LLM_PROTOCOL"] == "anthropic"
    assert runtime["LLM_API_KEY"] == "user-key"
    assert "DASHSCOPE_API_KEY" not in runtime
    assert runtime["EMBEDDING_API_KEY"] == "synthetic-site-embedding"
    reset = await web_client.post("/api/settings/LLM", json={"reset": True})
    assert reset.json()["LLM"]["site"]
    assert "synthetic-site" not in str(settings.read_settings())
    monkeypatch.setenv("SITE_EMBEDDING_API_KEY", "rotated")
    assert not (await web_client.get("/api/profile")).json()["embeddingTested"]
    assert not settings.service("LLM", saved=settings.UserSettings())


@pytest.mark.parametrize("paused", [True, False])
async def test_web_backfill_stops_before_forget(web_client, monkeypatch, paused):
    import asyncio
    from contextlib import nullcontext
    from unittest.mock import Mock

    monkeypatch.setenv("SITE_LLM_API_KEY", "synthetic-chat")
    monkeypatch.setenv("SITE_LLM_MODEL", "vision")
    monkeypatch.setenv("SITE_LLM_BASE_URL", "https://site.example")
    monkeypatch.setenv("SITE_EMBEDDING_API_KEY", "synthetic-embed")
    monkeypatch.setattr("web.onboarding.profile.test_embedding", AsyncMock())
    monkeypatch.setattr(
        "assistant.memory.maintenance.embedding_client", lambda **_: nullcontext(None)
    )
    completed = asyncio.Event()
    chat = Mock(return_value=nullcontext(None))
    monkeypatch.setattr("assistant.memory.maintenance.chat_http", chat)

    async def interrupt(*args, **kwargs):
        if not paused:
            saved = settings.read_settings()
            saved["WEB_PROFILE"].pop("embedding_confirmed")
            settings.write_settings(saved)
        return {"paused": paused}

    def pending(_):
        completed.set()
        return 1

    pending_check = Mock(return_value=1)
    monkeypatch.setattr("assistant.memory.maintenance.pending_forget_count", pending_check)
    monkeypatch.setattr("web.memory.scheduler.pending_forget_count", pending)
    monkeypatch.setattr("assistant.memory.maintenance.backfill_account", interrupt)
    assert (await web_client.post("/api/settings/LLM/test", json={})).is_success
    assert (
        await web_client.post("/api/settings/EMBEDDING/test", json={"confirm": True})
    ).is_success
    await asyncio.wait_for(completed.wait(), timeout=3)
    chat.assert_not_called()
    pending_check.assert_not_called()
