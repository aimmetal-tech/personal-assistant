"""One account, one transaction. Never reuse an ORM identity map across remote calls."""

import hashlib
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from sqlalchemy import event, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, with_loader_criteria

from assistant import AssistantError
from assistant.database.base import Scoped, current_owner
from assistant.database.do import CounterDO
from assistant.database.engine import async_engine, database_url, sync_engine


def account_id(root):
    path = Path(root).resolve()
    if path.parent.name == "users":
        return f"user:{path.name}"
    if path == Path(".local/profile").resolve():
        return "local"
    return "profile:" + hashlib.sha256(str(path).encode()).hexdigest()


class AccountSession(Session):
    pass


@event.listens_for(AccountSession, "do_orm_execute")
def scope_queries(state):
    uid = state.session.info["account_id"]
    if uid is not None and (state.is_select or state.is_update or state.is_delete):
        state.statement = state.statement.options(
            with_loader_criteria(Scoped, lambda row: row.account_id == uid, include_aliases=True)
        )


@event.listens_for(AccountSession, "before_flush")
def scope_changes(db, *_):
    for obj in db.new | db.dirty | db.deleted:
        if isinstance(obj, Scoped):
            uid = db.info["account_id"]
            if uid is None or obj.account_id not in (None, uid):
                raise ValueError("账号作用域不匹配")
            obj.account_id = uid


def _bind(uid):
    return select(func.set_config("assistant.account_id", uid or "", True))


@contextmanager
def session(root):
    uid = account_id(root) if root is not None else None
    token = current_owner.set(uid)
    try:
        with (
            AccountSession(
                sync_engine(database_url()), info={"account_id": uid}, expire_on_commit=False
            ) as db,
            db.begin(),
        ):
            db.execute(_bind(uid))
            yield db
    finally:
        current_owner.reset(token)


@asynccontextmanager
async def async_session(root):
    uid = account_id(root) if root is not None else None
    token = current_owner.set(uid)
    try:
        async with (
            AsyncSession(
                async_engine(database_url()),
                sync_session_class=AccountSession,
                info={"account_id": uid},
                expire_on_commit=False,
            ) as db,
            db.begin(),
        ):
            await db.execute(_bind(uid))
            yield db
    finally:
        current_owner.reset(token)


def next_id(db, name, count=1):
    """Reserve a range in the writing transaction and return its last ID."""
    if count < 1:
        raise ValueError("至少分配一个 ID")
    stmt = insert(CounterDO).values(name=name, account_id=db.info["account_id"], value=count)
    return db.scalar(
        stmt.on_conflict_do_update(
            index_elements=[CounterDO.account_id, CounterDO.name],
            set_={"value": CounterDO.value + count},
        ).returning(CounterDO.value)
    )


def touch(db, domain):
    next_id(db, "revision:" + domain)


def revision_query(domain):
    return select(CounterDO.value).where(CounterDO.name == "revision:" + domain)


def revision(db, domain):
    return db.scalar(revision_query(domain)) or 0


def lock_key(scope, role):
    return int.from_bytes(
        hashlib.sha256(f"{scope}/{role}".encode()).digest()[:8], "big", signed=True
    )


def lock(db, key):
    db.execute(select(func.pg_advisory_xact_lock(lock_key(db.info["account_id"], key))))


@contextmanager
def exclusive(root, role):
    """Process lock on a dedicated, non-pooled connection without a long-running transaction."""
    key = lock_key(account_id(root), role)
    with Session(
        sync_engine(database_url(), dedicated=True).execution_options(isolation_level="AUTOCOMMIT")
    ) as db:
        if not db.scalar(select(func.pg_try_advisory_lock(key))):
            raise AssistantError(f"{role} 已在当前资料目录运行")
        yield
