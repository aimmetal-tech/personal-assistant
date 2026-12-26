"""Run only against the throwaway PostgreSQL configured by the test suite."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import numpy as np
import pytest
from sqlalchemy import event, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError

from assistant import AssistantError
from assistant.database.base import current_owner
from assistant.database.engine import async_engine, database_url, pooled_connections
from assistant.database.session import account_id, async_session, exclusive, next_id, session
from assistant.mcp_server.do import NoteDO
from assistant.retrieval import dao as indexes
from assistant.retrieval.bm25 import Corpus, phrase
from tests.accounts import clear_accounts
from web.accounts import dao as accounts
from web.auth import dao as auth


def test_local_and_registered_profile_namespaces_are_distinct(tmp_path):
    assert account_id(tmp_path / "users" / "local") != account_id(".local/profile")
    assert account_id(tmp_path / "users" / "a") == account_id(tmp_path / "site" / "users" / "a")


async def test_service_pool_releases_sessions_and_resets_account_on_reuse(tmp_path):
    url = database_url()
    unpooled = async_engine(url)
    async with pooled_connections():
        engine = async_engine(url)
        assert engine is not unpooled
        pool = engine.pool
        connections = []
        event.listen(pool, "connect", lambda _, record: connections.append(record))
        async with async_session(tmp_path) as db:
            db.add(NoteDO(id=1, title="private", body="hidden"))
        assert pool.checkedout() == 0
        async with async_session(tmp_path / "other") as db:
            assert await db.scalar(select(NoteDO.id)) is None
        async with async_session(None) as db:
            assert await db.scalar(select(NoteDO.id)) is None
        assert len(connections) == 1
        assert pool.checkedout() == 0
    assert pool.checkedin() == 0
    assert async_engine(url) is unpooled


async def test_pool_outlives_overlapping_service_lifetimes():
    from contextlib import AsyncExitStack

    url = database_url()
    async with AsyncExitStack() as second:
        async with pooled_connections():
            engine = async_engine(url)
            await second.enter_async_context(pooled_connections())
        assert async_engine(url) is engine
    assert async_engine(url) is not engine


async def test_concurrent_registration_keeps_one_identity_and_consumes_code_once(request):
    request.addfinalizer(clear_accounts)
    email = f"{uuid4().hex}@example.test"
    async with async_session(None) as db:
        await auth.issue_code(db, email, "192.0.2.1", 100, b"code", 200, 1)

    async def consume():
        async with async_session(None) as db:
            return await auth.try_code(db, email, 101)

    assert set(await asyncio.gather(consume(), consume())) == {b"code", None}

    async def register():
        async with async_session(None) as db:
            return await auth.set_initial_password(db, email, uuid4().hex, b"synthetic")

    users = await asyncio.gather(register(), register())
    assert users.count(None) == 1
    uid = next(uid for uid in users if uid)
    accounts.set_enabled(uid, False)
    accounts.save_settings(uid, b"sample")
    assert accounts.read_settings(uid) == (b"sample", 0)


async def test_account_scope_across_sync_async_and_rollback(tmp_path):
    left, right = tmp_path / "a", tmp_path / "b"
    for root in (left, right):
        with session(root) as db:
            db.add(NoteDO(id=next_id(db, "notes"), title=root.name, body="private"))
    async with async_session(left) as db:
        assert list(await db.scalars(select(NoteDO.title))) == ["a"]
    with session(right) as db:
        assert list(db.scalars(select(NoteDO.title))) == ["b"]
    with pytest.raises(DBAPIError), session(left) as db:
        db.execute(
            insert(NoteDO).values(account_id=account_id(right), id=2, title="wrong", body="private")
        )
    with session(right) as db:
        assert list(db.scalars(select(NoteDO.title))) == ["b"]
    assert current_owner.get(None) is None


def test_parallel_ids_and_dedicated_lock(tmp_path):
    def allocate(_):
        with session(tmp_path) as db:
            return next_id(db, "notes")

    with ThreadPoolExecutor(max_workers=4) as threads:
        assert sorted(threads.map(allocate, range(10))) == list(range(1, 11))
    with (
        exclusive(tmp_path, "worker"),
        exclusive(tmp_path / "other", "worker"),
        pytest.raises(AssistantError),
        exclusive(tmp_path, "worker"),
    ):
        pytest.fail("acquired duplicate lock")
    with exclusive(tmp_path, "worker"), session(tmp_path) as db:
        assert next_id(db, "notes") == 11
        assert next_id(db, "notes", 300) == 311
        assert next_id(db, "messages", 3) == 3


def test_reset_preserves_other_tenants(tmp_path):
    from assistant.database.dao import reset_account, scoped_models

    assert len(scoped_models()) == 44
    for key in ("a", "b"):
        with session(tmp_path / key) as db:
            db.add(NoteDO(id=next_id(db, "notes"), title=key, body="private"))
    reset_account(tmp_path / "a")
    with session(tmp_path / "a") as db:
        assert not db.scalars(select(NoteDO)).all()
        assert next_id(db, "notes") == 1
    with session(tmp_path / "b") as db:
        assert db.scalar(select(NoteDO.title)) == "b"


def test_postings_preserve_field_boundaries_and_account_local_scores(tmp_path):
    rows = {1: ("CS-4417", "extra"), 2: ("cs", "4417 extra"), 3: ("extra", "cs 4417")}
    query = phrase("cs-4417")
    with session(tmp_path / "other") as db:
        indexes.index_document(db, "notes_fts", 1, "unrelated", "no match")
    with session(tmp_path) as db:
        for rid, fields in rows.items():
            indexes.index_document(db, "notes_fts", rid, *fields)
        actual = indexes.matching_postings(db, "notes_fts", query)
        expected = Corpus.from_texts(rows)
        assert actual.count == 3
        hits = actual.rank([query], None, 3, [2, 1])
        assert hits == expected.rank([query], None, 3, [2, 1])
        assert [rid for rid, _ in hits] == [1, 3]
        assert actual.rank([query], {2, 3}, 1, [2, 1]) == hits[1:]
        indexes.index_document(db, "notes_fts", 1, "replaced", "")
        changed = indexes.matching_postings(db, "notes_fts", query)
        assert [rid for rid, _ in changed.rank([query], None, 3)] == [3]


def test_vector_search_filters_model_dimension_and_visible_ids_before_limit(tmp_path):
    q = np.array([1, 0], dtype=np.float32)
    with session(tmp_path) as db:
        indexes.store_fact_vector(db, 1, "model", q, "a")
        indexes.store_fact_vector(db, 2, "model", q[::-1], "b")
        indexes.store_fact_vector(db, 2, "other", q, "c")
        indexes.store_fact_vector(db, 2, "model", np.array([1, 0, 0], dtype=np.float32), "d")
        assert indexes.nearest(db, "facts_vec", "model", q, [2], 1) == [(2, 0.0)]
        indexes.store_fact_vector(db, 3, "model", np.zeros_like(q), "e")
        assert indexes.nearest(db, "facts_vec", "model", q, [2, 3], 2) == [(2, 0.0)]


def test_bm25_counts_and_postings_share_one_snapshot(tmp_path):
    with session(tmp_path) as db:
        indexes.index_document(db, "notes_fts", 1, "match")

    def concurrent_insert(*_):
        with session(tmp_path) as writer:
            indexes.index_document(writer, "notes_fts", 2, "match")

    query = phrase("match")
    with session(tmp_path) as db:
        event.listen(db.connection(), "after_cursor_execute", concurrent_insert, once=True)
        corpus = indexes.matching_postings(db, "notes_fts", query)
        assert [i for i, _ in corpus.rank([query], {1}, 1)] == [1]
        assert corpus.count == 1
        assert indexes.matching_postings(db, "notes_fts", query).count == 2
