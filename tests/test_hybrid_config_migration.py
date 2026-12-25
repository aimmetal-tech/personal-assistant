from web.accounts import account as account_config

"""Tests for mandatory Web Qianwen Embedding config, optional Reranker config, migrations, cross-account isolation, and resumable backfill."""

import json
import sqlite3
from contextlib import closing
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import numpy as np
import pytest
from cryptography.fernet import Fernet

from assistant import AssistantError
from assistant.conversations.timeline import Timeline
from assistant.mcp_server.server import connect as connect_tools
from assistant.memory.backfill import backfill_account, backfill_status
from assistant.models import settings
from assistant.models.embeddings import Embeddings
from assistant.models.settings import (
    QIANWEN_EMBEDDING_DIM,
    QIANWEN_EMBEDDING_MODEL,
    QIANWEN_EMBEDDING_URL,
    validate_qianwen_embedding_key,
    validate_qianwen_embedding_url,
)
from assistant.retrieval.indexing import (
    account_lexicon,
    get_meta,
    migrate_checkpoints_db,
    migrate_memory_db,
    migrate_tools_db,
)
from web.accounts import account as accounts
from web.application import app as server
from web.auth import database as auth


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
    # 1. Seed a legacy 2-dim Ollama memory.sqlite, checkpoints.sqlite, and tools.sqlite.
    root = tmp_path / "acct_a"
    root.mkdir()
    old_client = type(
        "OldEmb", (), {"identity": "qwen3-embedding:0.6b", "model": "qwen3-embedding:0.6b"}
    )()
    with closing(sqlite3.connect(root / "memory.sqlite")) as db, db:
        db.executescript("""
        CREATE TABLE facts(
          id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, scope TEXT NOT NULL,
          value TEXT NOT NULL, source TEXT NOT NULL, fingerprint TEXT NOT NULL,
          labels TEXT NOT NULL, embedding BLOB NOT NULL, model TEXT NOT NULL);
        CREATE VIRTUAL TABLE lexical USING fts5(tokens);
        CREATE TABLE task_sources(source TEXT PRIMARY KEY);
        CREATE TABLE source_expiry(source TEXT PRIMARY KEY,until REAL);
        CREATE TABLE expiry(fact_id INTEGER PRIMARY KEY,until REAL);
        CREATE TABLE processed(source TEXT PRIMARY KEY, digest TEXT NOT NULL, revoked INTEGER NOT NULL);
        CREATE TABLE exclusions(id INTEGER PRIMARY KEY, key TEXT NOT NULL, scope TEXT NOT NULL,
          topics TEXT NOT NULL, source TEXT NOT NULL, boundary INTEGER NOT NULL);
        CREATE TABLE repetitions(source TEXT NOT NULL, fact_id INTEGER NOT NULL, PRIMARY KEY(source,fact_id));
        """)
        for i in range(1, 5):
            db.execute(
                "INSERT INTO facts(key,scope,value,source,fingerprint,labels,embedding,model) VALUES(?,?,?,?,?,?,?,?)",
                (
                    f"习惯{i}",
                    "通用",
                    f"每天练习内容{i}",
                    f"s{i}",
                    f"fp{i}",
                    json.dumps([f"标签{i}"]),
                    np.array([1.0, 0.0], dtype=np.float32).tobytes(),
                    old_client.identity,
                ),
            )
            db.execute("INSERT INTO processed VALUES(?,?,0)", (f"s{i}", f"d{i}"))

    with closing(Timeline(root)) as tl:
        tl.add_exchange("web:1", "2026-12-20", "历史消息一", "历史回答一")
        tl.add_exchange("web:2", "2026-12-20", "历史消息二", "历史回答二")
    with closing(connect_tools(root / "tools.sqlite")) as tdb, tdb:
        tdb.execute("INSERT INTO notes(title,body) VALUES('旧笔记','动态规划状态转移说明')")

    # 2. Structural migrations run with ZERO external requests and are idempotent!
    with closing(sqlite3.connect(root / "memory.sqlite")) as db:
        db.row_factory = sqlite3.Row
        migrate_memory_db(db)
        migrate_memory_db(db)  # idempotent repeat
        assert db.execute("SELECT count(*) FROM facts_fts").fetchone()[0] == 4
        assert db.execute("SELECT count(*) FROM fact_vectors").fetchone()[0] == 4
        assert get_meta(db, "active_model") == "qwen3-embedding:0.6b"
        assert get_meta(db, "active_dim") == "2"
    with closing(sqlite3.connect(root / "checkpoints.sqlite")) as db:
        db.row_factory = sqlite3.Row
        migrate_checkpoints_db(db)
        migrate_checkpoints_db(db)
    with closing(sqlite3.connect(root / "tools.sqlite")) as db:
        db.row_factory = sqlite3.Row
        migrate_tools_db(db)
        migrate_tools_db(db)
        assert db.execute("SELECT count(*) FROM notes_fts").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM note_chunks").fetchone()[0] == 1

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
    with closing(sqlite3.connect(root / "memory.sqlite")) as db:
        # Old space still active, zero mixing!
        assert get_meta(db, "active_model") == "qwen3-embedding:0.6b"
        assert (
            db.execute("SELECT count(*) FROM fact_vectors WHERE model=?", (new_id,)).fetchone()[0]
            == 2
        )
        assert (
            db.execute(
                "SELECT count(*) FROM fact_vectors WHERE model='qwen3-embedding:0.6b'"
            ).fetchone()[0]
            == 4
        )

    # Revoke s4 before resuming: backfill MUST skip revoked source!
    with closing(sqlite3.connect(root / "memory.sqlite")) as db, db:
        db.execute("UPDATE processed SET revoked=1 WHERE source='s4'")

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

    with closing(sqlite3.connect(root / "memory.sqlite")) as db:
        assert get_meta(db, "active_model") == new_id
        assert get_meta(db, "active_dim") == "1024"
        # Old space vectors preserved in fact_vectors
        assert (
            db.execute(
                "SELECT count(*) FROM fact_vectors WHERE model='qwen3-embedding:0.6b'"
            ).fetchone()[0]
            == 4
        )

    status = backfill_status(root, new_id, 1024)
    assert status["ready"] is True and status["pending"] == 0

    # Third run: idempotent — zero extra network calls!
    before_noop = len(embed_batches)
    await backfill_account(root, StagedEmb(), expected_dim=1024, batch_size=2)
    assert len(embed_batches) == before_noop


def test_cross_account_lexicon_and_settings_isolation(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_ENCRYPTION_KEY", Fernet.generate_key().decode())
    with closing(auth.database(tmp_path)) as db, db:
        db.execute(
            "INSERT INTO users(id,email) VALUES('u1','a@example.com'),('u2','b@example.com')"
        )
        a1 = accounts.Account(tmp_path, db, "u1")
        a2 = accounts.Account(tmp_path, db, "u2")
        a1.save({"EMBEDDING_API_KEY": "key-u1", "EMBEDDING_BASE_URL": QIANWEN_EMBEDDING_URL})
        a2.save({"EMBEDDING_API_KEY": "key-u2", "EMBEDDING_BASE_URL": QIANWEN_EMBEDDING_URL})
        assert a1.load()["EMBEDDING_API_KEY"] == "key-u1"
        assert a2.load()["EMBEDDING_API_KEY"] == "key-u2"
    with closing(connect_tools(a1.root / "tools.sqlite")) as db1, db1:
        db1.execute("INSERT INTO notes(title,body) VALUES('机密代号Alpha','私有内容')")
    with closing(connect_tools(a2.root / "tools.sqlite")) as db2, db2:
        db2.execute("INSERT INTO notes(title,body) VALUES('普通笔记Beta','另一账号')")
    assert "机密代号alpha" in account_lexicon(a1.root)
    assert "机密代号alpha" not in account_lexicon(a2.root)


async def test_same_dimension_switch_keeps_history_and_notes_in_old_space_until_complete(tmp_path):
    with closing(Timeline(tmp_path)) as timeline:
        for i in range(3):
            timeline.add_exchange(f"turn:{i}", "2026-12-24", f"问题{i}", f"回答{i}")
    with closing(connect_tools(tmp_path / "tools.sqlite")) as db, db:
        db.executemany(
            "INSERT INTO notes(title,body) VALUES(?,?)",
            [(f"标题{i}", f"正文{i}") for i in range(3)],
        )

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
    for path, limit in (("checkpoints.sqlite", 1), ("tools.sqlite", 4)):
        result = await backfill_account(
            tmp_path,
            new,
            expected_dim=2,
            batch_size=1,
            should_pause=lambda cutoff=limit: len(new.texts) >= cutoff,
        )
        assert result["paused"]
        with closing(sqlite3.connect(tmp_path / path)) as db:
            assert get_meta(db, "active_model") == "old"
    await backfill_account(tmp_path, new, expected_dim=2, batch_size=1)
    assert len(new.texts) == len(set(new.texts)) == 6
    for path, table in (
        ("checkpoints.sqlite", "web_turn_vectors"),
        ("tools.sqlite", "note_chunk_vectors"),
    ):
        with closing(sqlite3.connect(tmp_path / path)) as db:
            assert get_meta(db, "active_model") == "new"
            assert dict(db.execute(f"SELECT model,count(*) FROM {table} GROUP BY model")) == {
                "old": 3,
                "new": 3,
            }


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

    path = tmp_path / "memory.sqlite"
    old, new = Model("old"), Model("new")

    def fact(value, key="习惯"):
        return Fact(action="add", key=key, scope="通用", value=value, evidence=value, labels=[])

    with closing(Memory(path, old)) as m:
        await m.apply("one", "晨练", [fact("晨练")])
        await m.apply("two", "晚练", [fact("晚练")])
        await m.apply("expired", "过期", [fact("过期", "其他")])
        with m.db:
            m.db.execute("INSERT INTO expiry VALUES(3,0)")
    with pytest.raises(AssistantError, match="已变更"):
        Memory(path, new)
    await backfill_account(tmp_path, new, expected_dim=2)
    with pytest.raises(AssistantError, match="已变更"):
        Memory(path, old)
    with closing(Memory(path, new)) as m:
        await m.apply("three", "喝水", [fact("喝水", "饮食")])
        with m.db:
            m.db.execute("INSERT INTO expiry VALUES(2,0)")
    with closing(Memory(path, new)) as m:
        rows = m.active()
        assert rows[1]["value"] == "晨练"
        compatible, _ = m._compatible_vectors(rows, np.array([0, 1], dtype=np.float32))
        assert 1 not in compatible
        await m.apply("four", "游泳", [fact("游泳", "运动")])
    await backfill_account(tmp_path, new, expected_dim=2)
    with closing(Memory(path, new)) as m:
        assert m.active()[1]["model"] == "new"
        assert m.db.execute("SELECT count(*) FROM fact_vectors WHERE fact_id=1").fetchone()[0] == 2


def test_backfill_status_handles_legacy_memory_without_expiry_table(tmp_path):
    mem = tmp_path / "memory.sqlite"
    with closing(sqlite3.connect(mem)) as db, db:
        db.executescript("""
        CREATE TABLE facts(
          id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, scope TEXT NOT NULL,
          value TEXT NOT NULL, source TEXT NOT NULL, fingerprint TEXT NOT NULL,
          labels TEXT NOT NULL, embedding BLOB NOT NULL, model TEXT NOT NULL);
        CREATE TABLE processed(source TEXT PRIMARY KEY, digest TEXT NOT NULL, revoked INTEGER NOT NULL);
        """)
        db.execute(
            "INSERT INTO facts(key,scope,value,source,fingerprint,labels,embedding,model) VALUES(?,?,?,?,?,?,?,?)",
            (
                "习惯",
                "通用",
                "早起",
                "s1",
                "fp1",
                "[]",
                np.array([1.0, 0.0], dtype=np.float32).tobytes(),
                "old",
            ),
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
