"""Persistence operations for facts and the versioned forgetting ledger."""

from collections import Counter

from sqlalchemy import delete, func, literal, select, update
from sqlalchemy.dialects.postgresql import insert as upsert

from assistant.checkpoints.do import (
    ConversationDO,
    WebAdviceDO,
    WebAdviceQueryDO,
    WebMessageDO,
    WebObjectDO,
    WebSourceDO,
    WebTurnDO,
)
from assistant.database.base import values
from assistant.database.do import CounterDO
from assistant.database.session import next_id, revision_query, touch
from assistant.documents.do import FileDO
from assistant.insights.do import InsightDO
from assistant.mcp_server.do import EventDO, NoteDO, TodoDO
from assistant.memory.do import (
    ExclusionDO,
    ExpiryDO,
    FactDO,
    ForgetTargetDO,
    ForgetTaskDO,
    ProcessedDO,
    RedactedTurnDO,
    RepetitionDO,
    SourceExpiryDO,
    TaskSourceDO,
)
from assistant.retrieval import dao as indexes

_OBJECTS = {"events": EventDO, "notes": NoteDO, "todos": TodoDO}


def has_facts(db):
    return db.scalar(select(FactDO.id).limit(1)) is not None


def revoked_sources(db):
    return set(db.scalars(select(ProcessedDO.source).where(ProcessedDO.revoked == 1)))


def processed_digest(db, source):
    return db.scalar(select(ProcessedDO.digest).where(ProcessedDO.source == source))


def mark_processed(db, source, digest, revoked, task_only, until):
    db.add(ProcessedDO(source=source, digest=digest, revoked=int(revoked)))
    if until:
        db.add(SourceExpiryDO(source=source, until=until.timestamp()))
    if task_only:
        db.add(TaskSourceDO(source=source))
    touch(db, "memory")


def _active_query(now):
    expired = select(ExpiryDO.fact_id).where(ExpiryDO.until <= now)
    latest = (
        select(func.max(FactDO.id))
        .where(FactDO.id.not_in(expired))
        .group_by(FactDO.key, FactDO.scope)
    )
    return select(FactDO).where(FactDO.id.in_(latest)).order_by(FactDO.id.desc())


def active_facts(db, now):
    rows = db.scalars(_active_query(now))
    return {row.id: values(row) for row in rows}


def recall_facts(db, now):
    # Bind the ranking inputs and their revisions to the same PostgreSQL statement.
    rows = db.execute(
        _active_query(now).add_columns(
            revision_query("memory").scalar_subquery(),
            revision_query("tools").scalar_subquery(),
        )
    ).all()
    return {fact.id: values(fact) for fact, _, _ in rows}, rows[0][1:] if rows else None


def last_fact(db, key, scope):
    row = db.scalar(
        select(FactDO)
        .where(FactDO.key == key, FactDO.scope == scope)
        .order_by(FactDO.id.desc())
        .limit(1)
    )
    return values(row) if row else None


def expiration(db, fact_id):
    return db.scalar(select(ExpiryDO.until).where(ExpiryDO.fact_id == fact_id))


def repeat(db, source, fact_id):
    db.execute(
        upsert(RepetitionDO)
        .values(account_id=db.info["account_id"], source=source, fact_id=fact_id)
        .on_conflict_do_nothing()
    )


def matched_facts(db, key, scope):
    query = select(FactDO).where(FactDO.key == key)
    if scope != "*":
        query = query.where(FactDO.scope == scope)
    return [values(row) for row in db.scalars(query.order_by(FactDO.id))]


def erase_facts(db, source, key, scope, topics, ids):
    db.add(
        ExclusionDO(
            id=next_id(db, "exclusions"),
            key=key,
            scope=scope,
            topics=topics,
            source=source,
            boundary=db.scalar(select(func.max(FactDO.id))) or 0,
        )
    )
    if not ids:
        return
    for entity, identifier in ((FactDO, FactDO.id), (RepetitionDO, RepetitionDO.fact_id)):
        sources = select(entity.source).where(identifier.in_(ids))
        db.execute(
            update(ProcessedDO)
            .where(ProcessedDO.source.in_(sources))
            .values(revoked=1)
            .execution_options(synchronize_session=False)
        )
    db.execute(delete(RepetitionDO).where(RepetitionDO.fact_id.in_(ids)))
    indexes.delete_fact_indexes(db, ids)
    db.execute(delete(ExpiryDO).where(ExpiryDO.fact_id.in_(ids)))
    db.execute(delete(FactDO).where(FactDO.id.in_(ids)))


def add_fact(db, *, until, **fields):
    fid = next_id(db, "facts")
    db.add(FactDO(id=fid, **fields))
    if until is not None:
        db.add(ExpiryDO(fact_id=fid, until=until))
    return fid


def update_fact_embedding(db, fid, model, blob):
    db.execute(update(FactDO).where(FactDO.id == fid).values(model=model, embedding=blob))


def object_rows(db, table, ids=None):
    entity = _OBJECTS[table]
    query = select(entity).order_by(entity.id)
    if ids is not None:
        query = query.where(entity.id.in_(ids))
    return [values(row) for row in db.scalars(query)]


def redaction_query():
    # Finalization moves a target between these tables. Read both in the same snapshot.
    done = select(
        RedactedTurnDO.source,
        RedactedTurnDO.target_type,
        RedactedTurnDO.target_id,
        RedactedTurnDO.version,
        RedactedTurnDO.status,
    )
    pending = select(
        ForgetTargetDO.source,
        ForgetTargetDO.target_type,
        ForgetTargetDO.target_id,
        ForgetTargetDO.version,
        literal("pending"),
    )
    return done.union_all(pending)


def redactions(db):
    return db.execute(redaction_query()).all()


def object_links(db):
    return db.execute(select(WebObjectDO.source, WebObjectDO.object, WebObjectDO.version)).all()


def source_links(db):
    return db.execute(select(WebSourceDO.source, WebSourceDO.dependency)).all()


def attachment_links(db):
    return db.execute(
        select(WebTurnDO.source, WebTurnDO.attachments).where(WebTurnDO.attachments != "[]")
    ).all()


def generated_files(db):
    return db.execute(
        select(FileDO.id, FileDO.source, FileDO.name).where(FileDO.source != "").order_by(FileDO.id)
    ).all()


def pending_count(db):
    return db.scalar(select(func.count(ForgetTaskDO.id)).where(ForgetTaskDO.status == "pending"))


def pending_tasks(db, only):
    query = (
        select(ForgetTaskDO)
        .where(ForgetTaskDO.status == "pending")
        .order_by(ForgetTaskDO.created, ForgetTaskDO.id)
    )
    if only is not None:
        query = query.where(ForgetTaskDO.id == only)
    return [values(task) for task in db.scalars(query)]


def object_versions(db, tid):
    return dict(
        db.execute(
            select(ForgetTargetDO.target_id, ForgetTargetDO.version).where(
                ForgetTargetDO.task_id == tid, ForgetTargetDO.target_type == "object"
            )
        ).all()
    )


def history_turns(db, cutoff=None):
    query = select(WebTurnDO).where(WebTurnDO.status == "done")
    if cutoff is not None:
        query = query.where(WebTurnDO.updated <= cutoff)
    return [values(row) for row in db.scalars(query.order_by(WebTurnDO.seq))]


def history_messages(db):
    return db.execute(
        select(
            WebMessageDO.source, WebMessageDO.role, WebMessageDO.content, WebMessageDO.meta
        ).order_by(WebMessageDO.source, WebMessageDO.position)
    ).all()


def add_task(db, tid, source, payload, now):
    db.add(
        ForgetTaskDO(
            id=tid,
            fact_key="",
            fact_scope="",
            fact_value="",
            forget_source=source,
            status="pending",
            pending_items=payload,
            created=now,
            updated=now,
        )
    )
    db.execute(
        update(ConversationDO)
        .where(ConversationDO.summary != "")
        .values(summary="", revision=ConversationDO.revision + 1)
    )
    touch(db, "checkpoints")


def target_sources(db, now):
    excluded = select(RedactedTurnDO.source).where(
        RedactedTurnDO.target_type == "request", RedactedTurnDO.status == "redacted"
    )
    return db.scalars(
        select(WebTurnDO.source).where(
            WebTurnDO.status == "done", WebTurnDO.updated <= now, WebTurnDO.source.not_in(excluded)
        )
    ).all()


def insert_targets(db, tid, targets):
    batch = [
        {
            "account_id": db.info["account_id"],
            "task_id": tid,
            "source": source,
            "target_type": kind,
            "target_id": key,
            "version": version,
        }
        for source, kind, key, version in targets
    ]
    if batch:
        db.execute(upsert(ForgetTargetDO).on_conflict_do_nothing(), batch)


def advice_sources(db, sources):
    return set(db.scalars(select(WebAdviceDO.source).where(WebAdviceDO.source.in_(sources))))


def invalidate_summaries(db, sources):
    counts = Counter(
        db.scalars(select(WebTurnDO.conversation).where(WebTurnDO.source.in_(sources)))
    )
    for cid, count in counts.items():
        db.execute(
            update(ConversationDO)
            .where(ConversationDO.id == cid)
            .values(summary="", revision=ConversationDO.revision + count)
        )
    touch(db, "checkpoints")


def remove_advice_queries(db, sources):
    db.execute(delete(WebAdviceQueryDO).where(WebAdviceQueryDO.source.in_(sources)))


def insight_refs(db):
    return db.execute(select(InsightDO.signature, InsightDO.refs)).all()


def remove_insights(db, signatures):
    db.execute(delete(InsightDO).where(InsightDO.signature.in_(signatures)))


def redact(db, source, kind, key, version, reason, created):
    stmt = upsert(RedactedTurnDO).values(
        account_id=db.info["account_id"],
        source=source,
        target_type=kind,
        target_id=key,
        version=version,
        status="redacted",
        reason_id=reason,
        created=created,
    )
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=[
                RedactedTurnDO.account_id,
                RedactedTurnDO.source,
                RedactedTurnDO.target_type,
                RedactedTurnDO.target_id,
            ],
            set_={
                "status": "redacted",
                "reason_id": reason,
                "created": created,
                "version": version,
            },
        )
    )


def update_pending(db, tid, now, *, complete=False):
    fields = {"updated": now}
    if complete:
        fields.update(
            status="done",
            fact_key="",
            fact_scope="",
            fact_value="",
            labels="[]",
            pending_items="[]",
        )
    result = db.execute(
        update(ForgetTaskDO)
        .where(ForgetTaskDO.id == tid, ForgetTaskDO.status == "pending")
        .values(**fields)
    )
    if not result.rowcount:
        return False
    db.execute(delete(ForgetTargetDO).where(ForgetTargetDO.task_id == tid))
    touch(db, "checkpoints")
    return True


def failed_attempt(db, tid, now):
    db.execute(
        update(ForgetTaskDO)
        .where(ForgetTaskDO.id == tid, ForgetTaskDO.status == "pending")
        .values(attempts=ForgetTaskDO.attempts + 1, updated=now)
    )


def drop_ephemeral(db):
    """Release all rows in the isolated, short-lived evaluation identity."""
    indexes.clear_ephemeral(db)
    for entity in (
        FactDO,
        ProcessedDO,
        TaskSourceDO,
        ExpiryDO,
        SourceExpiryDO,
        RepetitionDO,
        ExclusionDO,
        CounterDO,
    ):
        db.execute(delete(entity).where(entity.account_id == db.info["account_id"]))
