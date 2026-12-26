"""Storage measurements and synthetic fixtures for evaluation runs."""

import json
from contextlib import contextmanager

from sqlalchemy import Engine, event, func, select, tuple_, update

from assistant.checkpoints import do as checkpoints
from assistant.database.base import values
from assistant.database.dao import scoped_models
from assistant.database.session import next_id, session
from assistant.insights.do import InsightDO, RunDO
from assistant.inspection import do as inspection
from assistant.mcp_server import dao as tools_dao
from assistant.mcp_server.do import OperationDO
from assistant.memory import do as memory
from assistant.memory.do import FactDO, ProcessedDO
from migrations.snapshot import legacy_session


@contextmanager
def transcript_reads():
    """Count SQL and the raw bytes returned for transcript bodies by psycopg."""
    stats = {"sql": 0, "pg_body_bytes": 0}
    results = []

    def record(conn, cursor, statement, parameters, context, many):
        stats["sql"] += 1
        if (
            conn.dialect.driver == "psycopg"
            and ("web_turns" in statement or "web_messages" in statement)
            and cursor.pgresult is not None
            and cursor.pgresult.ntuples
        ):
            results.append((statement, cursor.pgresult))

    event.listen(Engine, "after_cursor_execute", record)
    try:
        yield stats
    finally:
        event.remove(Engine, "after_cursor_execute", record)

    # Read the returned values after the timer stops.
    for statement, result in results:
        for col in range(result.nfields):
            name = result.fname(col)
            if (name in (b"request", b"reply") and "web_turns" in statement) or (
                name == b"content" and "web_messages" in statement
            ):
                stats["pg_body_bytes"] += sum(
                    len(result.get_value(i, col) or b"") for i in range(result.ntuples)
                )


def seed_transcript(root, count, day):
    """Insert a summarized synthetic transcript into a fresh account."""
    with session(root) as db:
        db.add(
            checkpoints.ConversationDO(
                id="main",
                title="主对话",
                title_source="fixed",
                created=0,
                updated=count,
                summary="此前已核对待办。",
                through_seq=count - 30,
            )
        )
        last = next_id(db, "web_turns", count)
        mid = 0
        for seq in range(1, last + 1):
            source = f"turn:{seq}"
            request = f"第{seq}轮，请核对任务清单。"
            reply = f"第{seq}轮。" + "目前没有尚未完成的任务。" * 12
            presentation = {}
            records = [("human", request, {})]
            if seq % 10 == 1:
                source = f"digest:{seq}"
                presentation = {"entries": [{"title": f"日报第{seq}期"}]}
                records = []
                request = ""
            elif seq % 10 == 2:
                call = {"name": "todo_list", "id": f"call-{seq}", "args": {}}
                records.extend(
                    [
                        ("ai", "", {"tool_calls": [call]}),
                        ("tool", '{"todos":[]}', {"name": "todo_list", "tool_call_id": call["id"]}),
                    ]
                )
            elif seq % 10 == 3:
                presentation = {"quote": {"seq": seq - 1, "role": "assistant"}}
            db.add(
                checkpoints.WebTurnDO(
                    seq=seq,
                    source=source,
                    day=day,
                    request=request,
                    reply=reply,
                    status="done",
                    updated=seq,
                    presentation=json.dumps(presentation),
                )
            )
            records.append(("ai", reply, {}))
            for pos, (role, content, meta) in enumerate(records, start=int(not request)):
                mid += 1
                db.add(
                    checkpoints.WebMessageDO(
                        id=mid,
                        source=source,
                        position=pos,
                        role=role,
                        content=content,
                        meta=json.dumps(meta),
                    )
                )
        next_id(db, "web_messages", mid)


def worker_state(root, *, legacy=False):
    with legacy_session(root / "dreams.sqlite") if legacy else session(root) as db:
        refs = {
            signature: sorted(json.loads(data))
            for signature, data in db.execute(select(InsightDO.signature, InsightDO.refs))
        }
        latest = db.execute(
            select(RunDO.status, RunDO.usage).order_by(RunDO.started.desc()).limit(1)
        ).first()
        return refs, list(latest) if latest is not None else None


def memory_state(root, *, legacy=False):
    with legacy_session(root / "memory.sqlite") if legacy else session(root) as db:
        remaining = db.scalar(select(func.count(FactDO.id)))
        revoked = sorted(db.scalars(select(ProcessedDO.source).where(ProcessedDO.revoked == 1)))
        return remaining, revoked


def tool_state(root):
    with session(root) as db:
        result = {table: tools_dao.items(db, table) for table in ("events", "todos", "notes")}
        result["operations"] = [
            values(row)
            for row in db.scalars(select(OperationDO).order_by(OperationDO.operation_id))
        ]
        return result


def copy_insights(folder, root):
    with session(folder) as db:
        rows = [values(row) for row in db.scalars(select(InsightDO).order_by(InsightDO.row_id))]
        runs = [values(row) for row in db.scalars(select(RunDO))]
    with session(root) as db:
        if rows:
            next_id(db, "insights", count=rows[-1]["row_id"])
            db.add_all(InsightDO(**row) for row in rows)
        db.add_all(RunDO(**row) for row in runs)


def seed_tools(root, items):
    with session(root) as db:
        for title, body, task, done in items:
            tools_dao.save(db, "notes", title=title, body=body)
            tools_dao.save(db, "todos", title=task, done=done)


def row_bytes(db, module):
    """PostgreSQL composite row bytes for this account, excluding indexes and free pages."""
    total = 0
    for model in scoped_models():
        if model.__module__ == module.__name__:
            row = tuple_(*(getattr(model, field.key) for field in model.__mapper__.column_attrs))
            total += db.scalar(select(func.sum(func.pg_column_size(row))).select_from(model)) or 0
    return total


def storage_kib(root):
    with session(root) as db:
        return {
            module.__name__.split(".")[1]: row_bytes(db, module) // 1024
            for module in (checkpoints, memory, inspection)
        }


def checkpoint_bytes(root):
    with session(root) as db:
        return row_bytes(db, checkpoints)


def checkpoint_stats(root):
    with session(root) as db:
        total = row_bytes(db, checkpoints)
        saved = db.scalar(select(func.sum(func.octet_length(checkpoints.CheckpointDO.checkpoint))))
        writes = db.scalar(select(func.sum(func.octet_length(checkpoints.WriteDO.value))))
        return total, saved, writes


def web_stats(root):
    turn = checkpoints.WebTurnDO
    conv = checkpoints.ConversationDO
    with session(root) as db:
        size = row_bytes(db, checkpoints)
        history = db.scalar(
            select(func.sum(func.octet_length(turn.request) + func.octet_length(turn.reply)))
        )
        state = db.scalar(
            select(func.octet_length(conv.summary) + func.octet_length(conv.active)).where(
                conv.id == "main"
            )
        )
        return size, history, state


def revoke_source(root, source):
    with session(root) as db:
        db.execute(update(ProcessedDO).where(ProcessedDO.source == source).values(revoked=1))
