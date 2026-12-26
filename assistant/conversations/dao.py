"""Account-bound transcript reads and atomic writes. Message positions are explicit."""

import json
import time
from collections import defaultdict

from sqlalchemy import case, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert

from assistant.checkpoints.do import ConversationDO as Conversation
from assistant.checkpoints.do import TitleUsageDO
from assistant.checkpoints.do import WebAdviceDO as Advice
from assistant.checkpoints.do import WebAdviceQueryDO as AdviceQuery
from assistant.checkpoints.do import WebMessageDO as Message
from assistant.checkpoints.do import WebObjectDO as ObjectLink
from assistant.checkpoints.do import WebSourceDO as Source
from assistant.checkpoints.do import WebStaleDO as Stale
from assistant.checkpoints.do import WebTurnDO as Turn
from assistant.conversations.dto import CompletedTurnDTO
from assistant.database.base import values
from assistant.database.session import next_id, session, touch
from assistant.memory import dao as memory
from assistant.memory.do import ExclusionDO, ExpiryDO, FactDO, RedactedTurnDO, RepetitionDO
from assistant.memory.visibility import visibility
from assistant.retrieval import dao as indexes
from assistant.retrieval.projections import text_version, turn_index_payload


def ensure(root, cid):
    with session(root) as db:
        db.execute(
            insert(Conversation)
            .values(id="main", title="主对话", title_source="fixed", created=0, updated=0)
            .on_conflict_do_nothing()
        )
        return (
            cid == "main"
            or db.scalar(select(Conversation.id).where(Conversation.id == cid)) is not None
        )


def save_generated_title(directory, cid, title, usage):
    with session(directory) as db:
        current = db.scalar(select(Conversation).where(Conversation.id == cid).with_for_update())
        if current:
            db.add(TitleUsageDO(conversation=cid, usage=json.dumps(usage)))
            if title and current.title_source == "fallback":
                current.title, current.title_source = title, "model"
            touch(db, "checkpoints")


def add_messages(db, source, start, records):
    if not records:
        return
    first = next_id(db, "web_messages", len(records)) - len(records) + 1
    db.add_all(
        [
            Message(
                id=first + i,
                source=source,
                position=start + i,
                role=role,
                content=content,
                meta=meta,
            )
            for i, (role, content, meta) in enumerate(records)
        ]
    )


def add_turn(
    root, cid, source, day, request, presentation, *, reply=None, attachments="[]", sent_at=None
):
    with session(root) as db:
        seq = next_id(db, "web_turns")
        db.add(
            Turn(
                seq=seq,
                conversation=cid,
                source=source,
                day=day,
                request=request,
                reply=reply,
                status="done" if reply is not None else "running",
                updated=time.time(),
                sent_at=sent_at,
                attachments=attachments,
                presentation=presentation,
            )
        )
        records = [("human", request, "{}")] if request else []
        if reply is not None:
            records.append(("ai", reply, "{}"))
        add_messages(db, source, 0 if request else 1, records)
        if reply is not None:
            indexes.index_turn(db, source, presentation, indexes.lexicon(db))
            first = False
        else:
            first = bool(
                db.execute(
                    update(Conversation)
                    .where(Conversation.id == cid, Conversation.title_source == "empty")
                    .values(
                        title=" ".join(request.split())[:20],
                        title_source="fallback",
                        updated=time.time(),
                    )
                ).rowcount
            )
        touch(db, "checkpoints")
        return seq, first


def running(db, cid, source):
    return db.scalar(
        select(Turn)
        .where(Turn.conversation == cid, Turn.source == source, Turn.status == "running")
        .with_for_update()
    )


def append_operation(root, cid, source, name, operation):
    with session(root) as db:
        row = running(db, cid, source)
        if row is None:
            return False
        row.operations = json.dumps(
            [*json.loads(row.operations), [name, operation]],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        touch(db, "checkpoints")
        return True


def append_batch(root, cid, source, records):
    with session(root) as db:
        if not running(db, cid, source):
            return False
        pos = db.scalar(select(func.max(Message.position)).where(Message.source == source))
        if pos is None:
            return False
        add_messages(db, source, pos + 1, records)
        touch(db, "checkpoints")
        return True


def finish(root, cid, turn: CompletedTurnDTO):
    with session(root) as db:
        row = running(db, cid, turn.source)
        if not row:
            return False
        row.reply, row.status, row.updated = turn.reply, "done", time.time()
        pos = db.scalar(select(func.max(Message.position)).where(Message.source == turn.source))
        add_messages(db, turn.source, 0 if pos is None else pos + 1, [("ai", turn.reply, "{}")])
        indexes.index_turn(db, turn.source, row.presentation, indexes.lexicon(db))
        db.execute(
            update(Conversation)
            .where(Conversation.id == cid)
            .values(
                summary=case((Conversation.revision == turn.revision, turn.summary), else_=""),
                through_seq=turn.through_seq,
                active=turn.active,
                updated=time.time(),
            )
        )
        if turn.dependencies:
            db.execute(
                insert(Source).on_conflict_do_nothing(),
                [{"source": turn.source, "dependency": dep} for dep in turn.dependencies],
            )
        db.add_all(
            [
                Advice(source=turn.source, signature=k, topics=tags, boundary=turn.boundary)
                for k, tags in turn.advice.items()
            ]
        )
        db.execute(
            delete(AdviceQuery)
            .where(AdviceQuery.source.in_(select(Turn.source).where(Turn.conversation == cid)))
            .execution_options(synchronize_session=False)
        )
        if turn.query:
            db.add(AdviceQuery(source=turn.source, model=turn.query[0], vector=turn.query[1]))
        db.add_all(
            [ObjectLink(source=turn.source, object=k, version=v) for k, v in turn.objects.items()]
        )
        touch(db, "checkpoints")
        return True


def sequence(db, sources):
    groups = defaultdict(list)
    if sources:
        for msg in db.scalars(
            select(Message).where(Message.source.in_(sources)).order_by(Message.position)
        ):
            groups[msg.source].append(values(msg))
    return groups


def messages(root, cid, source):
    with session(root) as db:
        if not db.scalar(
            select(Turn.seq).where(
                Turn.source == source, Turn.conversation == cid, Turn.status == "done"
            )
        ):
            return []
        return sequence(db, [source])[source]


def restore(root, cid):
    with session(root) as db:
        state = db.scalars(select(Conversation).where(Conversation.id == cid)).one()
        rows = [
            values(r)
            for r in db.scalars(
                select(Turn)
                .where(
                    Turn.conversation == cid, Turn.seq > state.through_seq, Turn.status == "done"
                )
                .order_by(Turn.seq)
            )
        ]
        return values(state), rows, sequence(db, [r["source"] for r in rows])


def by_source(root, source):
    with session(root) as db:
        turn = db.scalar(select(Turn).where(Turn.source == source))
        return values(turn) if turn else None


def by_seq(root, cid, seq):
    with session(root) as db:
        row = db.scalar(
            select(Turn).where(Turn.conversation == cid, Turn.seq == seq, Turn.status == "done")
        )
        return values(row) if row else None


def message_id(root, source, role):
    with session(root) as db:
        return db.scalar(
            select(Message.id)
            .where(Message.source == source, Message.role == role)
            .order_by(Message.position.desc())
            .limit(1)
        )


def first_source(root, cid):
    with session(root) as db:
        return db.scalar(
            select(Turn.source).where(Turn.conversation == cid).order_by(Turn.seq).limit(1)
        )


def latest(root, cid, *, done=False):
    with session(root) as db:
        query = select(Turn).where(Turn.conversation == cid)
        if done:
            query = query.where(Turn.status == "done")
        row = db.scalar(query.order_by(Turn.seq.desc()).limit(1))
        return values(row) if row else None


def page(root, cid, cursor, forward, hidden):
    with session(root) as db:
        query = select(
            Turn.seq,
            Turn.source,
            Turn.request,
            Turn.reply,
            Turn.day,
            Turn.status,
            Turn.attachments,
            Turn.presentation,
        ).where(Turn.conversation == cid, Turn.seq > cursor if forward else Turn.seq < cursor)
        if hidden:
            query = query.where(Turn.source.not_in(hidden))
        return (
            db.execute(query.order_by(Turn.seq if forward else Turn.seq.desc()).limit(51))
            .mappings()
            .all()
        )


def conversations(root):
    with session(root) as db:
        return [
            dict(row)
            for row in db.execute(
                select(Conversation.id, Conversation.title).order_by(
                    (Conversation.id == "main").desc(), Conversation.updated.desc(), Conversation.id
                )
            ).mappings()
        ]


def title(root, cid):
    with session(root) as db:
        return db.scalar(select(Conversation.title).where(Conversation.id == cid))


def rename(root, cid, title):
    with session(root) as db:
        db.execute(
            update(Conversation)
            .where(Conversation.id == cid)
            .values(title=title, title_source="manual")
        )
        touch(db, "checkpoints")


def create_side(root, cid, now):
    with session(root) as db:
        db.add(Conversation(id=cid, title="新旁聊", title_source="empty", created=now, updated=now))
        touch(db, "checkpoints")


def delete_side(root, cid):
    with session(root) as db:
        sources = db.scalars(select(Turn.source).where(Turn.conversation == cid)).all()
        if sources:
            indexes.delete_turn_indexes(db, sources)
            for model in (
                Source,
                Stale,
                ObjectLink,
                Advice,
                AdviceQuery,
                RedactedTurnDO,
                Message,
                Turn,
            ):
                db.execute(delete(model).where(model.source.in_(sources)))
        db.execute(delete(TitleUsageDO).where(TitleUsageDO.conversation == cid))
        db.execute(delete(Conversation).where(Conversation.id == cid))
        touch(db, "checkpoints")


def payload(root, source):
    with session(root) as db:
        row = db.scalar(select(Turn).where(Turn.source == source, Turn.status == "done"))
        if row:
            return turn_index_payload(db, source, row.request, row.reply, row.presentation)


def store_vector(root, source, model, vector):
    with session(root) as db:
        row = db.scalar(
            select(Turn).where(Turn.source == source, Turn.status == "done").with_for_update()
        )
        if not row:
            return
        red = visibility(db)
        if source in (memory.revoked_sources(db) | red["redacted_turns"] | red["pending_turns"]):
            return
        body = turn_index_payload(db, source, row.request, row.reply, row.presentation)
        indexes.store_turn_vector(db, row.seq, source, model, vector, text_version(body))


def sent_times(root, since):
    with session(root) as db:
        return db.scalars(
            select(Turn.sent_at).where(Turn.sent_at >= since, Turn.request != "")
        ).all()


def running_ids(root):
    with session(root) as db:
        return db.scalars(
            select(Turn.conversation).where(Turn.status == "running").distinct()
        ).all()


def file_sources(root, cid, source, fid):
    with session(root) as db:
        query = select(Turn.source, Turn.attachments).where(
            Turn.conversation == cid, Turn.status == "done"
        )
        if source:
            query = query.where(Turn.source == source)
        return [
            s
            for s, attachments in db.execute(query)
            if s == source or any(f["id"] == fid for f in json.loads(attachments))
        ]


def advice(root, cid, model=None):
    with session(root) as db:
        last = (
            select(Turn.source)
            .where(Turn.conversation == cid, Turn.status == "done")
            .order_by(Turn.seq.desc())
            .limit(1)
            .scalar_subquery()
        )
        if model is None:
            return set(db.scalars(select(Advice.signature).where(Advice.source == last)))
        return db.scalar(
            select(AdviceQuery.vector).where(
                AdviceQuery.source == last,
                AdviceQuery.model == model,
                AdviceQuery.source.not_in(select(Stale.source)),
            )
        )


def outdated(db, now):
    boundary = db.scalar(select(func.max(ExclusionDO.id))) or 0
    active = select(func.max(FactDO.id)).group_by(FactDO.key, FactDO.scope)
    expired = select(ExpiryDO.fact_id).where(ExpiryDO.until <= now)
    invalid = select(FactDO.id).where(FactDO.id.not_in(active)).union(expired).cte()
    ids = select(invalid.c.id)
    originals = select(FactDO.source).where(FactDO.id.in_(ids))
    repetitions = select(RepetitionDO.source).where(RepetitionDO.fact_id.in_(ids))
    return boundary, set(db.scalars(originals.union_all(repetitions)))


def current_objects(db):
    return db.execute(
        select(ObjectLink.source, ObjectLink.object, ObjectLink.version).where(
            ObjectLink.source.not_in(select(Stale.source))
        )
    ).all()


def invalidate(db, confirmed, pending):
    already = set(db.scalars(select(Stale.source)))
    if added := confirmed - already:
        db.execute(insert(Stale).on_conflict_do_nothing(), [{"source": s} for s in added])
        memory.invalidate_summaries(db, added)
        touch(db, "checkpoints")
    if pending:
        db.execute(
            update(Conversation)
            .where(
                Conversation.summary != "",
                Conversation.id.in_(select(Turn.conversation).where(Turn.source.in_(pending))),
            )
            .values(summary="", revision=Conversation.revision + 1)
            .execution_options(synchronize_session=False)
        )
    return already | confirmed | pending


def interrupted(db, cid):
    return [
        values(r)
        for r in db.scalars(
            select(Turn).where(Turn.conversation == cid, Turn.status == "running").with_for_update()
        )
    ]


def active(db, cid):
    return json.loads(
        db.scalar(select(Conversation.active).where(Conversation.id == cid).with_for_update())
    )


def interrupt(db, cid, seq, reply, active):
    db.execute(
        update(Turn)
        .where(Turn.seq == seq, Turn.status == "running")
        .values(reply=reply, status="interrupted", updated=time.time())
    )
    db.execute(update(Conversation).where(Conversation.id == cid).values(active=active))
    touch(db, "checkpoints")
