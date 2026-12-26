"""Account-wide erasure is restricted to tenant rows; login data is never included."""

from sqlalchemy import delete

from assistant.checkpoints import do as checkpoints
from assistant.database import do as database
from assistant.database.base import Base, Scoped
from assistant.database.session import lock, session
from assistant.documents import do as documents
from assistant.insights import do as insights
from assistant.inspection import do as inspection
from assistant.mcp_server import do as tools
from assistant.memory import do as memory
from assistant.retrieval import do as retrieval
from assistant.subscriptions import do as subscriptions

DOMAINS = (
    checkpoints,
    database,
    documents,
    insights,
    inspection,
    tools,
    memory,
    retrieval,
    subscriptions,
)


def scoped_models():
    """Use dependency order for import, reverse dependency order for erasure."""
    modules = {module.__name__ for module in DOMAINS}
    models = {
        m.local_table: m.class_
        for m in Base.registry.mappers
        if m.class_.__module__ in modules and issubclass(m.class_, Scoped)
    }
    return [models[table] for table in Base.metadata.sorted_tables if table in models]


def reset_account(root):
    with session(root) as db:
        lock(db, "reset")
        for model in reversed(scoped_models()):
            db.execute(delete(model).where(model.account_id == db.info["account_id"]))
