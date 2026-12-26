"""Storage measurements and synthetic fixtures for evaluation runs."""

import json

from sqlalchemy import func, select, tuple_, update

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
