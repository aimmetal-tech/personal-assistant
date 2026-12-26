import asyncio
import json
import os
from contextlib import asynccontextmanager, closing
from unittest.mock import AsyncMock, Mock

import pytest
from cryptography.fernet import Fernet
from langchain_core.messages import AIMessage, ToolMessage
from redis.exceptions import RedisError

from assistant.conversations import dao
from assistant.conversations.page import PageContext
from assistant.conversations.short_term import MAX_BYTES, ShortTerm
from assistant.conversations.timeline import Timeline
from assistant.database.base import current_owner
from assistant.database.session import session
from assistant.memory.forgetting import begin_forget
from evals.dao import seed_transcript, transcript_reads

pytestmark = pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="需要独立测试库")
DAY = "2026-12-20"


class MemoryRedis:
    def __init__(self):
        self.data = {}
        self.reads = []
        self.writes = []

    async def mget(self, keys):
        assert current_owner.get(None) is None
        self.reads.append(keys)
        return [self.data.get(key) for key in keys]

    @asynccontextmanager
    async def pipeline(self, *, transaction):
        assert not transaction
        self.pending = {}
        yield self

    def __len__(self):
        return len(self.pending)

    def set(self, key, value, *, ex):
        assert ex == 1800
        self.pending[key] = value

    async def execute(self):
        assert current_owner.get(None) is None
        assert self.pending
        self.writes.append(list(self.pending))
        self.data.update(self.pending)


@pytest.fixture
def timeline(tmp_path):
    cache = ShortTerm(MemoryRedis(), Fernet(Fernet.generate_key()), tmp_path, "main", "generation")
    with closing(Timeline(tmp_path, short_term=cache)) as timeline:
        yield timeline


def add(timeline, source, text="private prompt"):
    dao.add_turn(timeline.root, timeline.cid, source, DAY, text, "{}", reply="private response")


async def test_hot_restore_resolves_references_without_rereading_bodies(tmp_path):
    seed_transcript(tmp_path, 100, DAY)
    cache = ShortTerm(MemoryRedis(), Fernet(Fernet.generate_key()), tmp_path, "main", "instance")
    with closing(Timeline(tmp_path, short_term=cache)) as t:
        t.page_title = "主对话"
        t.page_context = PageContext.parse(
            {
                "quoted_message": {"seq": 72, "role": "assistant"},
                "visible_messages": [
                    {"seq": seq, "role": role}
                    for seq in range(71, 87)
                    for role in ("user", "assistant")
                ],
            }
        )
        expected = await t.restore_async("test", DAY)
        page = t.page_snapshot
        last_ai = t.sequence("turn:72")[-1].additional_kwargs["message_id"]
        assert page["quoted_message"]["message_id"] == last_ai
        assert len(page["visible_messages"]) == 29
        with transcript_reads() as stats:
            assert await t.restore_async("test", DAY) == expected
        assert t.page_snapshot == page and cache.hits == 30
        assert stats["pg_body_bytes"] == 0
        assert stats["sql"] <= 4

        t.page_context = PageContext.parse(
            {
                "quoted_message": {"seq": 62, "role": "assistant"},
                "visible_messages": [
                    {"seq": 62, "role": "user"},
                    {"seq": 61, "role": "assistant"},
                    {"seq": 999, "role": "assistant"},
                ],
            }
        )
        with transcript_reads() as outside:
            await t.restore_async("test", DAY)
        assert outside["sql"] == stats["sql"] + 1
        assert (
            t.page_snapshot["quoted_message"]["message_id"]
            == t.sequence("turn:62")[-1].additional_kwargs["message_id"]
        )
        assert [r["seq"] for r in t.page_snapshot["visible_messages"]] == [62, 61]


async def test_hot_restore_checks_live_objects(timeline):
    from assistant.checkpoints.do import WebObjectDO
    from assistant.conversations.timeline import version
    from assistant.mcp_server import dao as tools

    add(timeline, "first")
    await timeline.restore_async("", DAY)
    with session(timeline.root) as db:
        todo = tools.save(db, "todos", title="read")
        db.add(WebObjectDO(source="first", object="todos:1", version=version(todo)))
        tools.save(db, "todos", 1, done=1)
    state = await timeline.restore_async("", DAY)
    assert timeline.changed == {"first"}
    assert state == timeline.restore("", DAY)


async def test_hot_restore_checks_new_outputs(timeline):
    from assistant.documents import dao as documents

    add(timeline, "first")
    await timeline.restore_async("", DAY)
    with session(timeline.root) as db:
        documents.add(
            db,
            {
                "id": "f",
                "name": "sample.docx",
                "kind": "docx",
                "size": 3,
                "family": "f",
                "cid": "main",
                "source": "first",
            },
        )
    state = await timeline.restore_async("", DAY)
    assert "sample.docx" in state["messages"][-1].text
    assert state == timeline.restore("", DAY)


@pytest.mark.parametrize("reason", ["stale", "pending", "redacted", "revoked", "expired"])
async def test_hot_restore_rechecks_visibility_even_without_a_version_change(timeline, reason):
    from assistant.checkpoints.do import WebStaleDO
    from assistant.memory import dao as memory
    from assistant.memory.do import ExpiryDO, ProcessedDO, RepetitionDO

    add(timeline, "first")
    await timeline.restore_async("", DAY)
    with session(timeline.root) as db:
        if reason == "stale":
            db.add(WebStaleDO(source="first"))
        elif reason == "pending":
            memory.add_task(db, "job", "forget", "[]", 0)
            memory.insert_targets(db, "job", [("first", "turn", "first", "")])
        elif reason == "redacted":
            memory.redact(db, "first", "request", "first", "", "forget", 0)
        elif reason == "revoked":
            db.add(ProcessedDO(source="first", digest="test", revoked=1))
        else:
            db.add(ExpiryDO(fact_id=1, until=0))
            db.add(RepetitionDO(source="first", fact_id=1))
    assert (await timeline.restore_async("", DAY))["messages"] == []
    assert timeline.short_term.hits == 1


async def test_encrypted_batch_and_partial_misses(timeline, monkeypatch):
    cache = timeline.short_term
    redis = cache.client
    for source in ("first", "second", "third"):
        add(timeline, source)
    expected = timeline.restore("", DAY)
    assert await timeline.restore_async("", DAY) == expected
    keys = list(redis.data)
    assert len(keys) == 3 and redis.writes == [keys]
    for key, token in redis.data.items():
        record = json.loads(cache.cipher.decrypt(token))
        assert record["request"] == "private prompt" and record["key"] == key
        for secret in (cache.owner, "main", "generation", record["source"], "private"):
            assert secret not in key
        assert b"private prompt" not in token and b"private response" not in token

    fetch = Mock(wraps=dao.cache_groups)
    monkeypatch.setattr(dao, "cache_groups", fetch)
    assert await timeline.restore_async("", DAY) == expected
    fetch.assert_not_called()
    del redis.data[keys[0]]
    redis.data[keys[2]] = b"broken"
    assert await timeline.restore_async("", DAY) == expected
    fetch.assert_called_once_with(timeline.root, timeline.cid, ["first", "third"])
    assert redis.reads == [keys] * 3
    assert redis.writes == [keys, keys[::2]]
    assert (cache.hits, cache.misses) == (4, 5)


async def test_tool_order_and_incomplete_turn(timeline):
    state = timeline.begin("tool-source", "查询", DAY)
    calls = [{"name": "todo_list", "args": {}, "id": cid} for cid in ("b", "a")]
    timeline.record_batch(
        "tool-source",
        AIMessage("", tool_calls=calls),
        [ToolMessage("{}", name="todo_list", tool_call_id=call["id"]) for call in calls],
    )
    await timeline.short_term.publish("tool-source")
    assert not timeline.short_term.client.data
    timeline.finish(
        {**state, "source": "tool-source", "messages": [AIMessage("完成")], "dependencies": {}}
    )
    await timeline.short_term.publish("tool-source")
    timeline.start_turn("next", "下一轮", DAY)
    restored = await timeline.restore_async("", DAY)
    assert restored == timeline.restore("", DAY)
    assert timeline.short_term.hits == 1
    messages = restored["messages"]
    assert [m.type for m in messages] == ["human", "ai", "tool", "tool", "ai"]
    assert [m.tool_call_id for m in messages[2:4]] == ["b", "a"]
    cache = timeline.short_term
    key, token = next(iter(cache.client.data.items()))
    record = json.loads(cache.cipher.decrypt(token))
    group = record["messages"]
    group[2], group[3] = group[3], group[2]
    cache.client.data[key] = cache.cipher.encrypt(json.dumps(record).encode())
    assert await timeline.restore_async("", DAY) == restored
    assert cache.misses == 1


@pytest.mark.parametrize("size", [MAX_BYTES, MAX_BYTES * 3 // 4])
async def test_oversized_plaintext_or_ciphertext_skips_write(timeline, size):
    add(timeline, "large", "x" * size)
    assert await timeline.restore_async("", DAY) == timeline.restore("", DAY)
    assert not timeline.short_term.client.writes


@pytest.mark.parametrize("change", ["account", "conversation", "instance", "key", "expired"])
async def test_replay_is_a_miss(timeline, change):
    cache = timeline.short_term
    add(timeline, "shared")
    await cache.publish("shared")
    key, token = next(iter(cache.client.data.items()))
    root = timeline.root / "other" if change == "account" else timeline.root
    cid = timeline.create_side() if change == "conversation" else timeline.cid
    instance = "new-generation" if change == "instance" else "generation"
    cipher = Fernet(Fernet.generate_key()) if change == "key" else cache.cipher
    other = ShortTerm(cache.client, cipher, root, cid, instance)
    with closing(Timeline(root, cid, short_term=other)) as target:
        if change in {"account", "conversation"}:
            add(target, "different" if change == "conversation" else "shared", "other prompt")
        await other.publish("different" if change == "conversation" else "shared")
        dest = next(reversed(cache.client.data))
        assert (dest != key) == (change in {"account", "conversation", "instance"})
        if change == "expired":
            token = cipher.encrypt_at_time(cipher.decrypt(token), current_time=1)
        cache.client.data[dest] = token
        assert await target.restore_async("", DAY) == target.restore("", DAY)
        assert (other.hits, other.misses) == (0, 1)
        assert cache.client.data[dest] != token


async def test_database_changes_during_mget_override_the_cached_window(timeline, monkeypatch):
    add(timeline, "first")
    cache = timeline.short_term
    await cache.publish("first")
    mget = cache.client.mget

    async def concurrent_write(keys):
        add(timeline, "second", "newer")
        return await mget(keys)

    monkeypatch.setattr(cache.client, "mget", concurrent_write)
    restored = await timeline.restore_async("", DAY)
    assert cache.hits == 1 and restored == timeline.restore("", DAY)
    assert restored["messages"][-2].text == "newer"


@pytest.mark.parametrize("method", ["mget", "execute"])
async def test_cache_failure_isolated_but_cancellation_propagates(
    timeline, monkeypatch, caplog, method
):
    add(timeline, "first")
    cache = timeline.short_term
    failing = AsyncMock(side_effect=RedisError("secret credentials"))
    monkeypatch.setattr(cache.client, method, failing)
    assert await timeline.restore_async("", DAY) == timeline.restore("", DAY)
    assert cache.failed and "secret credentials" not in caplog.text
    await cache.publish("first")
    failing.assert_awaited_once()
    assert not cache.client.data
    failing.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await timeline.restore_async("", DAY)


async def test_publish_timeout_does_not_lose_committed_turn(timeline, monkeypatch):
    add(timeline, "first")
    cache = timeline.short_term
    monkeypatch.setattr(cache.client, "execute", AsyncMock(side_effect=TimeoutError))
    await cache.publish("first")
    assert cache.failed and not cache.client.data
    assert timeline.restore("", DAY)["messages"][-1].text == "private response"


async def test_forget_during_read_and_partial_window(timeline, monkeypatch):
    cache = timeline.short_term
    add(timeline, "erase", "old message")
    add(timeline, "keep", "other message")
    await timeline.restore_async("", DAY)
    old_keys = set(cache.client.data)
    read = cache.client.mget

    async def forget_after_get(keys):
        tokens = await read(keys)
        with session(timeline.root) as db:
            begin_forget(db, "forget", [], {"erase"}, stage=False)
        return tokens

    with monkeypatch.context() as patch:
        patch.setattr(cache.client, "mget", forget_after_get)
        result = await timeline.restore_async("", DAY)
    assert [m.text for m in result["messages"]] == ["other message", "private response"]
    assert await timeline.restore_async("", DAY) == result
    assert old_keys.isdisjoint(cache.client.reads[-1])
    assert len(set(cache.client.data) - old_keys) == 1
    # The revoked group is absent. Its absence must not force a reread of the survivor.
    hits = cache.hits
    assert await timeline.restore_async("", DAY) == result
    assert cache.hits == hits + 1
    assert timeline.window == [2]


async def test_concurrent_publish_invalidates_prefetch(timeline, monkeypatch):
    add(timeline, "first")
    cache = timeline.short_term
    await timeline.restore_async("", DAY)
    read = cache.client.mget

    async def intervening_exchange(keys):
        result = await read(keys)
        add(timeline, "second", "new message")
        return result

    monkeypatch.setattr(cache.client, "mget", intervening_exchange)
    result = await timeline.restore_async("", DAY)
    assert timeline.window == [1, 2]
    assert result == timeline.restore("", DAY)


async def test_rollback_leaves_old_epoch_valid_and_publishes_nothing(timeline):
    cache = timeline.short_term
    add(timeline, "kept")
    before = await timeline.restore_async("", DAY)
    with pytest.raises(RuntimeError, match="rollback"), session(timeline.root) as db:
        begin_forget(db, "forget", [], {"kept"}, stage=False)
        raise RuntimeError("rollback")
    assert await timeline.restore_async("", DAY) == before
    assert cache.hits == 1 and len(cache.client.writes) == 1


async def test_window_limit_never_truncates_context(timeline, monkeypatch):
    monkeypatch.setattr("assistant.conversations.short_term.MAX_GROUPS", 1)
    add(timeline, "first")
    add(timeline, "second")
    assert await timeline.restore_async("", DAY) == timeline.restore("", DAY)
    assert timeline.window == [1, 2]
    assert not timeline.short_term.client.reads


async def test_forget_while_generating_does_not_republish_a_stale_answer(timeline):
    cache = timeline.short_term
    add(timeline, "prior")
    timeline.start_turn("late", "question", DAY)
    state = await timeline.restore_async("question", DAY)
    previous = dict(cache.client.data)
    with session(timeline.root) as db:
        begin_forget(db, "forget", [], {"prior"}, stage=False)
    group = timeline.finish(
        {
            **state,
            "source": "late",
            "messages": [AIMessage("late answer")],
            "dependencies": {"late": ["prior"]},
        }
    )
    await cache.write_completed(*group)
    assert cache.client.data == previous
    assert (await timeline.restore_async("", DAY))["messages"] == []
    assert cache.client.data == previous


async def test_publish_after_commit_failure_preserves_reply_and_idempotence(timeline, monkeypatch):
    from assistant.agent.graph import Assistant
    from assistant.memory.facts import Memory
    from evals.timeline_probe import FixedEmbedding, FixedReply

    cache = timeline.short_term
    failing = AsyncMock(side_effect=RedisError("unavailable"))
    monkeypatch.setattr(cache.client, "execute", failing)
    with closing(Memory(timeline.root, FixedEmbedding())) as memory:
        app = Assistant(FixedReply(), memory, {}, None, timeline=timeline)
        answer = await app.turn("hello", "web:main", DAY, source="s")
        assert cache.failed
        assert await app.turn("hello", "web:main", DAY, source="s") == answer
        assert app.trace["replayed"]
        assert len(timeline.history()["turns"]) == 1
        failing.assert_awaited_once()
