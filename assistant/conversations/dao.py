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
from assistant.database.session import next_id, revision_query, session, touch
from assistant.documents import dao as documents
from assistant.memory import dao as memory
from assistant.memory.do import (
    ExclusionDO,
    ExpiryDO,
    FactDO,
    ForgetTaskDO,
    ProcessedDO,
    RedactedTurnDO,
    RepetitionDO,
)
from assistant.memory.visibility import visibility
from assistant.retrieval import dao as indexes
from assistant.retrieval.projections import TOOL_EXCERPT, text_version, turn_payload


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


def finish(root, cid, turn: CompletedTurnDTO, *, capture=False):
    with session(root) as db:
        query = (
            update(Turn)
            .where(Turn.conversation == cid, Turn.source == turn.source, Turn.status == "running")
            .values(reply=turn.reply, status="done", updated=time.time())
        )
        record = None
        if capture:
            revoked = (
                select(ProcessedDO.source)
                .where(ProcessedDO.source == turn.source, ProcessedDO.revoked == 1)
                .exists()
            )
            result = db.execute(
                query.returning(Turn, revision_query("privacy").scalar_subquery(), revoked)
            ).one_or_none()
            if result is None:
                return False, None
            row, privacy, forgotten = result
            presentation = row.presentation
            if not forgotten:
                record = values(row)
        else:
            presentation = db.scalar(query.returning(Turn.presentation))
            if presentation is None:
                return False, None
        pos = db.scalar(select(func.max(Message.position)).where(Message.source == turn.source))
        add_messages(db, turn.source, 0 if pos is None else pos + 1, [("ai", turn.reply, "{}")])
        messages = indexes.index_turn(
            db, turn.source, presentation, indexes.lexicon(db), capture=record is not None
        )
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
        return True, (privacy, record, messages) if record is not None else None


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


def window_manifest(root, cid, limit):
    """Read one statement snapshot. The running turn is never part of the window."""
    with session(root) as db:
        return db.execute(
            select(
                Turn.seq,
                Turn.source,
                Turn.updated,
                Conversation.through_seq,
                revision_query("checkpoints").scalar_subquery().label("checkpoints"),
                revision_query("privacy").scalar_subquery().label("privacy"),
            )
            .join(
                Conversation,
                (Conversation.account_id == Turn.account_id)
                & (Conversation.id == Turn.conversation),
            )
            .where(
                Turn.conversation == cid, Turn.status == "done", Turn.seq > Conversation.through_seq
            )
            .order_by(Turn.seq)
            .limit(limit)
        ).all()


def cache_groups(root, cid, sources):
    """Read misses in batches. Never populate a new privacy epoch with hidden records."""
    with session(root) as db:
        privacy = revision_query("privacy").scalar_subquery().label("privacy")
        rows = db.execute(
            select(Turn, privacy)
            .where(Turn.conversation == cid, Turn.status == "done", Turn.source.in_(sources))
            .order_by(Turn.seq)
        ).all()
        red = visibility(db)
        hidden = memory.revoked_sources(db) | red["pending_turns"] | red["redacted_turns"]
        allowed = [values(row) for row, _ in rows if row.source not in hidden]
        groups = sequence(db, [r["source"] for r in allowed])
        return rows[0].privacy if rows else None, allowed, groups


def _window_state(query):
    return query.add_columns(
        Conversation,
        revision_query("checkpoints").scalar_subquery(),
        revision_query("privacy").scalar_subquery(),
    )


def _matches(window, state, checkpoints, privacy):
    return (state.through_seq, checkpoints, privacy) == (
        window.through,
        window.checkpoints,
        window.privacy,
    )


def restore(db, cid, window=None, *, invalid=()):
    query = select(Conversation).where(Conversation.id == cid)
    if window is not None and window.omitted.issubset(invalid):
        state, checkpoints, privacy = db.execute(
            _window_state(select()).where(Conversation.id == cid)
        ).one()
        if _matches(window, state, checkpoints, privacy):
            return values(state), window.rows, window.groups
    else:
        state = db.scalars(query).one()
    rows = [
        values(r)
        for r in db.scalars(
            select(Turn)
            .where(Turn.conversation == cid, Turn.seq > state.through_seq, Turn.status == "done")
            .order_by(Turn.seq)
        )
    ]
    return values(state), rows, sequence(db, [r["source"] for r in rows])


def by_source(db, source):
    turn = db.scalar(select(Turn).where(Turn.source == source))
    return values(turn) if turn else None


def reply_status(root, cid, source):
    revoked = (
        select(ProcessedDO.source)
        .where(ProcessedDO.source == source, ProcessedDO.revoked == 1)
        .exists()
    )
    pending = select(ForgetTaskDO.id).where(ForgetTaskDO.status == "pending").exists()
    with session(root) as db:
        seq, forgotten, verifying = db.execute(
            select(Turn.seq, revoked, pending).where(
                Turn.conversation == cid, Turn.source == source
            )
        ).one()
        return seq, forgotten, verifying


def by_seq(root, cid, seq):
    with session(root) as db:
        row = db.scalar(
            select(Turn).where(Turn.conversation == cid, Turn.seq == seq, Turn.status == "done")
        )
        return values(row) if row else None


def referenced_turns(db, cid, seqs):
    """Fetch older quote targets and the last message ID for each display role."""

    def message_id(role):
        return (
            select(Message.id)
            .where(Message.source == Turn.source, Message.role == role)
            .order_by(Message.position.desc())
            .limit(1)
            .scalar_subquery()
        )

    query = select(
        Turn.seq,
        Turn.source,
        Turn.day,
        Turn.request,
        Turn.reply,
        Turn.attachments,
        Turn.presentation,
        message_id("human").label("user_id"),
        message_id("ai").label("assistant_id"),
    ).where(Turn.conversation == cid, Turn.status == "done", Turn.seq.in_(seqs))
    return db.execute(query).mappings().all()


def first_source(db, cid):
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


def page(db, cid, cursor, forward, hidden):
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


def _index_input(db, source, *, lock=False):
    tools = (
        select(
            func.array_agg(func.left(Message.content, TOOL_EXCERPT)).aggregate_order_by(
                Message.position
            )
        )
        .where(Message.source == source, Message.role == "tool")
        .scalar_subquery()
    )
    query = select(
        Turn.seq, Turn.request, Turn.reply, Turn.presentation, tools.label("tools")
    ).where(Turn.source == source, Turn.status == "done")
    return db.execute(query.with_for_update() if lock else query).one_or_none()


def payload(root, source):
    with session(root) as db:
        row = _index_input(db, source)
        if row:
            return turn_payload(row.request, row.reply, row.presentation, row.tools or ())


def store_vector(root, source, model, vector):
    with session(root) as db:
        row = _index_input(db, source, lock=True)
        if not row:
            return
        red = visibility(db)
        if source in (memory.revoked_sources(db) | red["redacted_turns"] | red["pending_turns"]):
            return
        body = turn_payload(row.request, row.reply, row.presentation, row.tools or ())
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


def last_completed_source(cid):
    return (
        select(Turn.source)
        .where(Turn.conversation == cid, Turn.status == "done")
        .order_by(Turn.seq.desc())
        .limit(1)
        .scalar_subquery()
    )


def advice(root, cid, model=None):
    with session(root) as db:
        last = last_completed_source(cid)
        if model is None:
            return set(db.scalars(select(Advice.signature).where(Advice.source == last)))
        return db.scalar(
            select(AdviceQuery.vector).where(
                AdviceQuery.source == last,
                AdviceQuery.model == model,
                AdviceQuery.source.not_in(select(Stale.source)),
            )
        )


def refresh_inputs(db, now, cid, window):
    """Only reuse the window directly if this statement proves no further work is needed."""
    boundary = select(func.max(ExclusionDO.id)).scalar_subquery()
    active = select(func.max(FactDO.id)).group_by(FactDO.key, FactDO.scope)
    expired = select(ExpiryDO.fact_id).where(ExpiryDO.until <= now)
    invalid = select(FactDO.id).where(FactDO.id.not_in(active)).union(expired).cte()
    ids = select(invalid.c.id)
    originals = select(FactDO.source).where(FactDO.id.in_(ids))
    repetitions = select(RepetitionDO.source).where(RepetitionDO.fact_id.in_(ids))
    revoked = select(ProcessedDO.source).where(ProcessedDO.revoked == 1)
    sources = originals.union_all(repetitions, revoked).subquery()
    query = select(boundary, select(func.array_agg(sources.c.source)).scalar_subquery())
    direct = None
    if window is None or window.omitted:
        limit, blocked = db.execute(query).one()
    else:
        needs_details = (
            memory.redaction_query().exists()
            | select(ObjectLink.source).exists()
            | select(Stale.source).exists()
            | documents.output_query(cid).exists()
        )
        limit, blocked, state, checkpoints, privacy, details = db.execute(
            _window_state(query).add_columns(needs_details).where(Conversation.id == cid)
        ).one()
        if not blocked and not details and _matches(window, state, checkpoints, privacy):
            direct = values(state)
    return limit or 0, set(blocked or ()), direct


def current_objects(db):
    return db.execute(
        select(
            ObjectLink.source,
            ObjectLink.object,
            ObjectLink.version,
            revision_query("tools").scalar_subquery().label("tools_revision"),
        ).where(ObjectLink.source.not_in(select(Stale.source)))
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
