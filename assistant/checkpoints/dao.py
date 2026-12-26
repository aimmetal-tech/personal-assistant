"""Persistence for ordered Web exchanges and the independent graph checkpointer."""

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from assistant.checkpoints.do import CheckpointDO, WriteDO
from assistant.checkpoints.do import WebMessageDO as Message
from assistant.checkpoints.do import WebTurnDO as Turn
from assistant.database.base import values


def history_rows(db, cid, *, mid=None, digests_only=False):
    query = (
        select(
            Message.id,
            Message.role,
            Message.content,
            Message.meta,
            Message.position,
            Turn.seq,
            Turn.source,
            Turn.day,
            Turn.request,
            Turn.reply,
            Turn.attachments,
            Turn.presentation,
        )
        .join(Turn, (Turn.account_id == Message.account_id) & (Turn.source == Message.source))
        .where(Turn.conversation == cid, Turn.status == "done")
    )
    if mid is not None:
        source = select(Message.source).where(Message.id == mid).correlate(None).scalar_subquery()
        query = query.where(Turn.source == source)
    if digests_only:
        query = query.where(Turn.source.startswith("digest:"))
    return [
        dict(row)
        for row in db.execute(query.order_by(Turn.seq.desc(), Message.position)).mappings()
    ]


async def checkpoints(db, thread, namespace, identifier, before, limit):
    query = select(CheckpointDO)
    if thread is not None:
        query = query.where(CheckpointDO.thread_id == thread)
    if namespace is not None:
        query = query.where(CheckpointDO.checkpoint_ns == namespace)
    if identifier is not None:
        query = query.where(CheckpointDO.checkpoint_id == identifier)
    if before:
        query = query.where(CheckpointDO.checkpoint_id < before)
    query = query.order_by(CheckpointDO.checkpoint_id.desc()).limit(limit)
    return [values(row) for row in await db.scalars(query)]


async def writes(db, thread, ns, identifier):
    return [
        values(row)
        for row in await db.scalars(
            select(WriteDO).where(
                WriteDO.thread_id == thread,
                WriteDO.checkpoint_ns == ns,
                WriteDO.checkpoint_id == identifier,
            )
        )
    ]


async def put_checkpoint(db, fields):
    stmt = insert(CheckpointDO).values(**fields, account_id=db.info["account_id"])
    await db.execute(
        stmt.on_conflict_do_update(
            index_elements=[
                CheckpointDO.account_id,
                CheckpointDO.thread_id,
                CheckpointDO.checkpoint_ns,
                CheckpointDO.checkpoint_id,
            ],
            set_={
                CheckpointDO.parent_checkpoint_id: stmt.excluded.parent_checkpoint_id,
                CheckpointDO.type: stmt.excluded.type,
                CheckpointDO.checkpoint: stmt.excluded.checkpoint,
                CheckpointDO.attributes: stmt.excluded["metadata"],
            },
        )
    )


async def put_writes(db, rows, replace):
    if not rows:
        return
    stmt = insert(WriteDO)
    if replace:
        stmt = stmt.on_conflict_do_update(
            index_elements=[
                WriteDO.account_id,
                WriteDO.thread_id,
                WriteDO.checkpoint_ns,
                WriteDO.checkpoint_id,
                WriteDO.task_id,
                WriteDO.idx,
            ],
            set_={key: stmt.excluded[key] for key in ("task_path", "channel", "type", "value")},
        )
    else:
        stmt = stmt.on_conflict_do_nothing()
    await db.execute(stmt, rows)


async def delete_thread(db, thread_id):
    await db.execute(delete(WriteDO).where(WriteDO.thread_id == thread_id))
    await db.execute(delete(CheckpointDO).where(CheckpointDO.thread_id == thread_id))
