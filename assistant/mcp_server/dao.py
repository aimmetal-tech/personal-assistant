"""Keep an operation and its receipt in the same account transaction."""

import json

import numpy as np
from sqlalchemy import BigInteger, Text, any_, bindparam, select
from sqlalchemy.dialects.postgresql import ARRAY

from assistant.database.base import values
from assistant.database.session import async_session, lock, next_id, touch
from assistant.mcp_server.do import EventDO, NoteDO, OperationDO, TodoDO
from assistant.retrieval.do import NoteChunkDO, NoteChunkVectorDO

ENTITIES = {"events": EventDO, "notes": NoteDO, "todos": TodoDO}


def _lookup(db, table, row_id):
    cls = ENTITIES[table]
    return db.scalar(select(cls).where(cls.id == row_id))


def find(db, table, row_id):
    obj = _lookup(db, table, row_id)
    return values(obj) if obj else None


def item(db, table, row_id):
    obj = find(db, table, row_id)
    if obj is None:
        raise ValueError(f"{table} 中没有 ID {row_id}")
    return obj


def items(db, table, *, day=None):
    cls = ENTITIES[table]
    q = select(cls)
    if day is not None:
        q = q.where(EventDO.day == day).order_by(EventDO.start)
    return [values(obj) for obj in db.scalars(q.order_by(cls.id))]


def linked_items(db, table, ids, days, *, all_rows):
    """Load one kind of linked object, including any requested calendar days."""
    cls = ENTITIES[table]
    query = select(cls)
    if not all_rows:
        condition = cls.id == any_(bindparam("ids", list(ids), type_=ARRAY(BigInteger)))
        if days:
            condition |= EventDO.day == any_(bindparam("days", list(days), type_=ARRAY(Text)))
        query = query.where(condition)
    return [values(row) for row in db.scalars(query.order_by(cls.id))]


def receipt(db, key):
    row = db.scalar(select(OperationDO).where(OperationDO.operation_id == key))
    return values(row) if row else None


async def write(root, operation_id, request, mutate):
    payload = json.dumps(request, ensure_ascii=False)

    def apply(db):
        lock(db, "tools-write")
        prior = receipt(db, operation_id)
        if prior:
            if prior["request"] != payload:
                raise ValueError("同一操作 ID 的写入参数不一致")
            return json.loads(prior["result"]), False
        result = mutate(db)
        db.add(OperationDO(operation_id=operation_id, request=payload, result=json.dumps(result)))
        touch(db, "tools")
        return result, True

    async with async_session(root) as db:
        return await db.run_sync(apply)


def save(db, table, identifier=None, **fields):
    if identifier is None:
        obj = ENTITIES[table](id=next_id(db, table), **fields)
        db.add(obj)
    else:
        obj = _lookup(db, table, identifier)
        if obj is None:
            raise ValueError(f"{table} 中没有 ID {identifier}")
        for key, value in fields.items():
            setattr(obj, key, value)
    db.flush()
    return values(obj)


def note_vectors(db, ids, model, dim):
    v, c = NoteChunkVectorDO, NoteChunkDO
    rows = db.execute(
        select(v.chunk_id, v.embedding)
        .join(c, (v.account_id == c.account_id) & (v.chunk_id == c.id) & (v.version == c.version))
        .where(c.note_id.in_(list(ids)), v.model == model, v.dim == dim)
    )
    return {i: np.asarray(value, dtype=np.float32) for i, value in rows}
