"""Read account evidence and persist derived insights in short transactions."""

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert

from assistant.checkpoints.do import WebAdviceDO, WebObjectDO, WebStaleDO
from assistant.checkpoints.do import WebTurnDO as Turn
from assistant.conversations.dao import last_completed_source
from assistant.database.base import values
from assistant.database.session import next_id, revision, session
from assistant.insights.do import InsightDO as Insight
from assistant.insights.do import ProgressDO as Progress
from assistant.insights.do import RunDO as Run
from assistant.insights.do import SourceCacheDO as Cache
from assistant.memory.do import ExpiryDO, ProcessedDO, RepetitionDO, SourceExpiryDO, TaskSourceDO
from assistant.memory.do import FactDO as Fact


def fact_sources(db):
    revoked = select(ProcessedDO.source).where(ProcessedDO.revoked == 1)
    origins = set(db.scalars(revoked))
    for cls in (Fact, RepetitionDO, TaskSourceDO):
        origins.update(db.scalars(select(cls.source)))
    deadlines = dict(db.execute(select(SourceExpiryDO.source, SourceExpiryDO.until)).all())
    expiry = dict(db.execute(select(ExpiryDO.fact_id, ExpiryDO.until)).all())
    rows = (
        db.execute(
            select(Fact.id, Fact.key, Fact.scope, Fact.value, Fact.source)
            .where(Fact.source.not_in(revoked))
            .order_by(Fact.id.desc())
        )
        .mappings()
        .all()
    )
    return origins, deadlines, expiry, rows


def exchanges(db):
    return (
        db.execute(
            select(Turn.seq, Turn.source, Turn.request, Turn.day)
            .where(
                Turn.status == "done",
                Turn.operations == "[]",
                Turn.source.not_in(select(WebStaleDO.source)),
                Turn.source.not_in(select(WebObjectDO.source)),
            )
            .order_by(Turn.seq)
        )
        .mappings()
        .all()
    )


def activity(root):
    with session(root) as db:
        stamp = {name: revision(db, name) for name in ("memory", "tools", "checkpoints")}
        last, running = db.execute(
            select(func.max(Turn.updated), func.bool_or(Turn.status == "running"))
        ).one()
        return stamp, last, running


def live(model, now):
    return select(Insight).where(
        Insight.model == model, (Insight.until.is_(None)) | (Insight.until > now)
    )


def routing_context(root, cid, model, now):
    with session(root) as db:
        signatures, available = db.execute(
            select(func.array_agg(WebAdviceDO.signature), live(model, now).exists()).where(
                WebAdviceDO.source == last_completed_source(cid)
            )
        ).one()
        return set(signatures or ()), available


def candidates(root, model, now):
    with session(root) as db:
        rows = [values(r) for r in db.scalars(live(model, now).order_by(Insight.row_id.desc()))]
        last = db.scalar(select(Run.status).order_by(Run.started.desc()).limit(1))
        return rows, last


def source_vectors(root, model, keys):
    with session(root) as db:
        cached = {
            r.key: (r.revision, r.dim, r.embedding)
            for r in db.scalars(select(Cache).where(Cache.model == model))
        }
        stale = cached.keys() - keys
        if stale:
            db.execute(delete(Cache).where(Cache.model == model, Cache.key.in_(stale)))
        return cached


def save_vectors(root, model, rows):
    with session(root) as db:
        for key, rev, dim, blob in rows:
            stmt = insert(Cache).values(
                account_id=db.info["account_id"],
                key=key,
                revision=rev,
                model=model,
                dim=dim,
                embedding=blob,
            )
            db.execute(
                stmt.on_conflict_do_update(
                    index_elements=[Cache.account_id, Cache.key, Cache.model],
                    set_={"revision": rev, "dim": dim, "embedding": blob},
                )
            )


def stored(db):
    return [values(r) for r in db.scalars(select(Insight))]


def update_progress(db, obsolete, reset, revisions):
    if obsolete:
        db.execute(delete(Insight).where(Insight.signature.in_(obsolete)))
    if reset:
        db.execute(delete(Progress).where(Progress.account_id == db.info["account_id"]))
    known = dict(db.execute(select(Progress.key, Progress.revision)).all())
    stale = [k for k, v in known.items() if revisions.get(k) != v]
    if stale:
        db.execute(delete(Progress).where(Progress.key.in_(stale)))
    fresh = [k for k, v in revisions.items() if known.get(k) != v]
    if fresh:
        end = next_id(db, "progress", len(fresh))
        db.add_all(
            [
                Progress(key=k, revision=revisions[k], done=0, row_id=i)
                for i, k in enumerate(fresh, end - len(fresh) + 1)
            ]
        )
    return db.scalars(
        select(Progress.key).where(Progress.done == 0).order_by(Progress.row_id)
    ).all()


def last_run(root):
    with session(root) as db:
        return db.scalar(select(func.max(Run.started)))


def begin_run(root, now):
    with session(root) as db:
        db.add(Run(started=now, status="running", usage="{}"))


def signatures(root):
    with session(root) as db:
        return set(db.scalars(select(Insight.signature)))


def publish(root, now, rows, batch):
    with session(root) as db:
        for fields in rows:
            db.add(Insight(row_id=next_id(db, "insights"), **fields))
        for s in batch:
            db.execute(
                update(Progress)
                .where(Progress.key == s.key, Progress.revision == s.revision)
                .values(done=1)
            )
        db.execute(update(Run).where(Run.started == now).values(status="done"))


def finish_run(root, now, status, counts):
    with session(root) as db:
        db.execute(update(Run).where(Run.started == now).values(status=status, usage=counts))
