"""Run schema migrations under the owner role, separately from the application."""

from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from assistant.checkpoints import do as checkpoint_models
from assistant.database import do as database_models
from assistant.database.base import Base
from assistant.database.engine import database_url
from assistant.documents import do as document_models
from assistant.insights import do as insight_models
from assistant.inspection import do as inspection_models
from assistant.mcp_server import do as tool_models
from assistant.memory import do as memory_models
from assistant.retrieval import do as retrieval_models
from assistant.subscriptions import do as subscription_models
from web.auth import do as auth_models

__all__ = [
    "auth_models",
    "checkpoint_models",
    "database_models",
    "document_models",
    "insight_models",
    "inspection_models",
    "memory_models",
    "retrieval_models",
    "subscription_models",
    "tool_models",
]

url = database_url(migration=True).set(drivername="postgresql+psycopg")
if context.is_offline_mode():
    context.configure(url=url, target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(url, poolclass=NullPool, hide_parameters=True)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()
