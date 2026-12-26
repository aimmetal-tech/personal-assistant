"""Run only against the throwaway PostgreSQL configured by the test suite."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError

from assistant import AssistantError
from assistant.database.base import current_owner
from assistant.database.session import account_id, async_session, exclusive, next_id, session
from assistant.mcp_server.do import NoteDO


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
