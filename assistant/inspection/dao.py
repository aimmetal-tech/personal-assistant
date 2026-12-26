from time import time

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from assistant.database.session import next_id, session
from assistant.inspection.do import ControlDO as Control
from assistant.inspection.do import TraceDO as Trace


def _control(db, *, write=False):
    if write:
        db.execute(insert(Control).values(enabled=0, epoch=0).on_conflict_do_nothing())
    query = select(Control)
    row = db.scalar(query.with_for_update() if write else query)
    if row:
        db.execute(delete(Trace).where(Trace.created < time() - 7 * 86400))
    return row


def clear(root, cid=None):
    with session(root) as db:
        clear_in_transaction(db, cid)


def clear_in_transaction(db, cid=None):
    control = _control(db, write=True)
    control.epoch += 1
    db.execute(delete(Trace) if cid is None else delete(Trace).where(Trace.cid == cid))


def state(root, enabled=None):
    with session(root) as db:
        control = _control(db, write=enabled is not None)
        if not control:
            return False, 0
        if enabled is not None:
            control.enabled = int(enabled)
            control.epoch += 1
        return bool(control.enabled), control.epoch


def append(root, cid, source, epoch, payload):
    with session(root) as db:
        control = _control(db, write=True)
        if not control.enabled or control.epoch != epoch:
            return
        db.add(
            Trace(id=next_id(db, "traces"), source=source, cid=cid, created=time(), payload=payload)
        )
        keep = (
            select(Trace.source)
            .group_by(Trace.source)
            .order_by(func.max(Trace.id).desc())
            .limit(100)
        )
        db.execute(
            delete(Trace)
            .where(Trace.source.not_in(keep))
            .execution_options(synchronize_session=False)
        )


def groups(root, before=2**63 - 1, cid=None):
    with session(root) as db:
        _control(db)
        query = select(
            func.min(Trace.id).label("id"),
            Trace.source,
            func.min(Trace.cid).label("cid"),
            func.min(Trace.created).label("created"),
            func.count().label("events"),
        )
        if cid is not None:
            query = query.where(Trace.cid == cid)
        query = (
            query.group_by(Trace.source)
            .having(func.min(Trace.id) < before)
            .order_by(func.min(Trace.id).desc())
            .limit(100)
        )
        return [dict(row) for row in db.execute(query).mappings()]


def detail(root, identifier):
    with session(root) as db:
        _control(db)
        source = select(Trace.source).where(Trace.id == identifier).scalar_subquery()
        return db.execute(
            select(Trace.created, Trace.payload).where(Trace.source == source).order_by(Trace.id)
        ).all()
