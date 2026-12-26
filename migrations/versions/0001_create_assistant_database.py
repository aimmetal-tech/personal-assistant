"""create assistant database

Revision ID: 0001
Revises:
Create Date: 2026-12-26 11:05:19.006015

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "account_counters",
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("value", sa.BigInteger(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("name", "account_id"),
    )
    op.create_table(
        "articles",
        sa.Column("feed", sa.String(), autoincrement=False, nullable=False),
        sa.Column("guid", sa.String(), autoincrement=False, nullable=False),
        sa.Column("title", sa.String(), nullable=True),
        sa.Column("link", sa.String(), nullable=True),
        sa.Column("summary", sa.String(), nullable=True),
        sa.Column("seen", sa.Double(), nullable=True),
        sa.Column("read", sa.BigInteger(), nullable=False),
        sa.Column("row_id", sa.BigInteger(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("feed", "guid", "account_id"),
        sa.UniqueConstraint("account_id", "row_id"),
    )
    op.create_table(
        "checkpoints",
        sa.Column("thread_id", sa.String(), nullable=False),
        sa.Column("checkpoint_ns", sa.String(), nullable=False),
        sa.Column("checkpoint_id", sa.String(), nullable=False),
        sa.Column("parent_checkpoint_id", sa.String(), nullable=True),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("checkpoint", sa.LargeBinary(), nullable=False),
        sa.Column("metadata", sa.LargeBinary(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("thread_id", "checkpoint_ns", "checkpoint_id", "account_id"),
    )
    op.create_table(
        "codes",
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("digest", sa.LargeBinary(), nullable=False),
        sa.Column("expires", sa.BigInteger(), nullable=False),
        sa.Column("tries", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("email"),
    )
    op.create_table(
        "control",
        sa.Column("enabled", sa.BigInteger(), nullable=True),
        sa.Column("epoch", sa.BigInteger(), nullable=True),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("account_id"),
    )
    op.create_table(
        "conversations",
        sa.Column("id", sa.String(), autoincrement=False, nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("title_source", sa.String(), nullable=False),
        sa.Column("created", sa.Double(), nullable=False),
        sa.Column("updated", sa.Double(), nullable=False),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("summary", sa.String(), nullable=False),
        sa.Column("through_seq", sa.BigInteger(), nullable=False),
        sa.Column("active", sa.String(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", "account_id"),
    )
    op.create_table(
        "events",
        sa.Column("id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("day", sa.String(), nullable=False),
        sa.Column("start", sa.String(), nullable=False),
        sa.Column("minutes", sa.BigInteger(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", "account_id"),
    )
    op.create_table(
        "exclusions",
        sa.Column("id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("scope", sa.String(), nullable=False),
        sa.Column("topics", sa.String(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("boundary", sa.BigInteger(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", "account_id"),
    )
    op.create_table(
        "expiry",
        sa.Column("fact_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("until", sa.Double(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("fact_id", "account_id"),
    )
    op.create_table(
        "fact_vectors",
        sa.Column("fact_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("dim", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("version", sa.String(), nullable=False),
        sa.Column("embedding", Vector(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("fact_id", "model", "dim", "account_id"),
    )
    op.create_table(
        "facts",
        sa.Column("id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("scope", sa.String(), nullable=False),
        sa.Column("value", sa.String(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("fingerprint", sa.String(), nullable=False),
        sa.Column("labels", sa.String(), nullable=False),
        sa.Column("embedding", sa.LargeBinary(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", "account_id"),
    )
    op.create_index("facts_slot", "facts", ["account_id", "key", "scope", "id"], unique=False)
    op.create_table(
        "feeds",
        sa.Column("id", sa.String(), autoincrement=False, nullable=False),
        sa.Column("title", sa.String(), nullable=True),
        sa.Column("url", sa.String(), nullable=True),
        sa.Column("enabled", sa.BigInteger(), nullable=True),
        sa.Column("checked", sa.Double(), nullable=False),
        sa.Column("error", sa.String(), nullable=False),
        sa.Column("row_id", sa.BigInteger(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", "account_id"),
        sa.UniqueConstraint("account_id", "row_id"),
    )
    op.create_table(
        "files",
        sa.Column("id", sa.String(), autoincrement=False, nullable=False),
        sa.Column("cid", sa.String(), nullable=True),
        sa.Column("name", sa.String(), nullable=True),
        sa.Column("size", sa.BigInteger(), nullable=True),
        sa.Column("kind", sa.String(), nullable=True),
        sa.Column("family", sa.String(), nullable=True),
        sa.Column("version", sa.BigInteger(), nullable=True),
        sa.Column("source", sa.String(), nullable=True),
        sa.Column("row_id", sa.BigInteger(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", "account_id"),
    )
    op.create_index("outputs", "files", ["account_id", "cid", "source"], unique=False)
    op.create_table(
        "forget_targets",
        sa.Column("task_id", sa.String(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("target_type", sa.String(), nullable=False),
        sa.Column("target_id", sa.String(), nullable=False),
        sa.Column("version", sa.String(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("task_id", "source", "target_type", "target_id", "account_id"),
    )
    op.create_table(
        "forget_tasks",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("fact_key", sa.String(), nullable=False),
        sa.Column("fact_scope", sa.String(), nullable=False),
        sa.Column("fact_value", sa.String(), nullable=False),
        sa.Column("labels", sa.String(), nullable=False),
        sa.Column("forget_source", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("pending_items", sa.String(), nullable=False),
        sa.Column("created", sa.Double(), nullable=False),
        sa.Column("updated", sa.Double(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", "account_id"),
    )
    op.create_index(
        "forget_by_status", "forget_tasks", ["account_id", "status", "created"], unique=False
    )
    op.create_table(
        "index_meta",
        sa.Column("domain", sa.String(), nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("value", sa.String(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("domain", "key", "account_id"),
    )
    op.create_table(
        "insights",
        sa.Column("signature", sa.String(), autoincrement=False, nullable=False),
        sa.Column("conclusion", sa.String(), nullable=False),
        sa.Column("refs", sa.String(), nullable=False),
        sa.Column("inferred", sa.BigInteger(), nullable=False),
        sa.Column("until", sa.Double(), nullable=True),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("embedding", sa.LargeBinary(), nullable=False),
        sa.Column("row_id", sa.BigInteger(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("signature", "account_id"),
        sa.UniqueConstraint("account_id", "row_id"),
    )
    op.create_table(
        "login_attempts",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("ip", sa.Text(), nullable=False),
        sa.Column("created", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("login_attempts_time", "login_attempts", ["created"], unique=False)
    op.create_table(
        "note_chunk_vectors",
        sa.Column("chunk_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("dim", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("version", sa.String(), nullable=False),
        sa.Column("embedding", Vector(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("chunk_id", "model", "dim", "account_id"),
    )
    op.create_table(
        "note_chunks",
        sa.Column("id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("note_id", sa.BigInteger(), nullable=False),
        sa.Column("chunk_idx", sa.Integer(), nullable=False),
        sa.Column("start_off", sa.Integer(), nullable=False),
        sa.Column("end_off", sa.Integer(), nullable=False),
        sa.Column("content", sa.String(), nullable=False),
        sa.Column("version", sa.String(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", "account_id"),
        sa.UniqueConstraint("account_id", "note_id", "chunk_idx"),
    )
    op.create_table(
        "notes",
        sa.Column("id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("body", sa.String(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", "account_id"),
    )
    op.create_table(
        "operations",
        sa.Column("operation_id", sa.String(), autoincrement=False, nullable=False),
        sa.Column("request", sa.String(), nullable=False),
        sa.Column("result", sa.String(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("operation_id", "account_id"),
    )
    op.create_table(
        "prefs",
        sa.Column("id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("enabled", sa.BigInteger(), nullable=False),
        sa.Column("fixed", sa.String(), nullable=False),
        sa.Column("focus", sa.String(), nullable=False),
        sa.Column("selected", sa.BigInteger(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", "account_id"),
    )
    op.create_table(
        "processed",
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("digest", sa.String(), nullable=False),
        sa.Column("revoked", sa.Integer(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("source", "account_id"),
    )
    op.create_table(
        "progress",
        sa.Column("key", sa.String(), autoincrement=False, nullable=False),
        sa.Column("revision", sa.String(), nullable=False),
        sa.Column("done", sa.BigInteger(), nullable=False),
        sa.Column("row_id", sa.BigInteger(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("key", "account_id"),
        sa.UniqueConstraint("account_id", "row_id"),
    )
    op.create_table(
        "redacted_turns",
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("target_type", sa.String(), nullable=False),
        sa.Column("target_id", sa.String(), nullable=False),
        sa.Column("version", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("reason_id", sa.String(), nullable=False),
        sa.Column("created", sa.Double(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("source", "target_type", "target_id", "account_id"),
    )
    op.create_index(
        "redacted_status", "redacted_turns", ["account_id", "status", "target_type"], unique=False
    )
    op.create_table(
        "repetitions",
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("fact_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("source", "fact_id", "account_id"),
    )
    op.create_table(
        "reports",
        sa.Column("day", sa.String(), autoincrement=False, nullable=False),
        sa.Column("status", sa.String(), nullable=True),
        sa.Column("usage", sa.String(), nullable=True),
        sa.Column("body", sa.String(), nullable=True),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("day", "account_id"),
    )
    op.create_table(
        "runs",
        sa.Column("started", sa.Double(), autoincrement=False, nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("usage", sa.String(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("started", "account_id"),
    )
    op.create_table(
        "search_documents",
        sa.Column("domain", sa.String(), nullable=False),
        sa.Column("document_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("length", sa.Integer(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("domain", "document_id", "account_id"),
    )
    op.create_table(
        "search_postings",
        sa.Column("domain", sa.String(), nullable=False),
        sa.Column("term", sa.LargeBinary(), nullable=False),
        sa.Column("document_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("field", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("positions", postgresql.ARRAY(sa.Integer()), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("domain", "term", "document_id", "field", "account_id"),
    )
    op.create_index(
        "posting_by_document",
        "search_postings",
        ["account_id", "domain", "document_id"],
        unique=False,
    )
    op.create_table(
        "sends",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("ip", sa.Text(), nullable=False),
        sa.Column("created", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("sends_time", "sends", ["created"], unique=False)
    op.create_table(
        "source_cache",
        sa.Column("key", sa.String(), autoincrement=False, nullable=False),
        sa.Column("revision", sa.String(), nullable=False),
        sa.Column("model", sa.String(), autoincrement=False, nullable=False),
        sa.Column("dim", sa.BigInteger(), nullable=False),
        sa.Column("embedding", sa.LargeBinary(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("key", "model", "account_id"),
    )
    op.create_table(
        "source_expiry",
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("until", sa.Double(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("source", "account_id"),
    )
    op.create_table(
        "task_sources",
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("source", "account_id"),
    )
    op.create_table(
        "title_usage",
        sa.Column("conversation", sa.String(), autoincrement=False, nullable=False),
        sa.Column("usage", sa.String(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("conversation", "account_id"),
    )
    op.create_table(
        "traces",
        sa.Column("id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("source", sa.String(), nullable=True),
        sa.Column("cid", sa.String(), nullable=True),
        sa.Column("created", sa.Double(), nullable=True),
        sa.Column("payload", sa.LargeBinary(), nullable=True),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", "account_id"),
    )
    op.create_index("trace_group", "traces", ["account_id", "source", "id"], unique=False)
    op.create_table(
        "users",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("settings", sa.LargeBinary(), nullable=True),
        sa.Column("enabled", sa.Integer(), server_default="1", nullable=False),
        sa.Column("password_hash", sa.LargeBinary(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email"),
    )
    op.create_table(
        "web_advice",
        sa.Column("source", sa.String(), autoincrement=False, nullable=False),
        sa.Column("signature", sa.String(), autoincrement=False, nullable=False),
        sa.Column("topics", sa.String(), nullable=False),
        sa.Column("boundary", sa.BigInteger(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("source", "signature", "account_id"),
    )
    op.create_table(
        "web_advice_query",
        sa.Column("source", sa.String(), autoincrement=False, nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("vector", sa.LargeBinary(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("source", "account_id"),
    )
    op.create_table(
        "web_messages",
        sa.Column("id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("position", sa.BigInteger(), nullable=False),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("content", sa.String(), nullable=False),
        sa.Column("meta", sa.String(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", "account_id"),
        sa.UniqueConstraint("account_id", "source", "position"),
    )
    op.create_table(
        "web_objects",
        sa.Column("source", sa.String(), autoincrement=False, nullable=False),
        sa.Column("object", sa.String(), autoincrement=False, nullable=False),
        sa.Column("version", sa.String(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("source", "object", "account_id"),
    )
    op.create_table(
        "web_sources",
        sa.Column("source", sa.String(), autoincrement=False, nullable=False),
        sa.Column("dependency", sa.String(), autoincrement=False, nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("source", "dependency", "account_id"),
    )
    op.create_index("web_dependents", "web_sources", ["account_id", "dependency"], unique=False)
    op.create_table(
        "web_stale",
        sa.Column("source", sa.String(), autoincrement=False, nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("source", "account_id"),
    )
    op.create_table(
        "web_turn_vectors",
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("dim", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("embedding", Vector(), nullable=False),
        sa.Column("version", sa.String(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("source", "model", "dim", "account_id"),
    )
    op.create_index(
        "web_turn_vec_seq", "web_turn_vectors", ["account_id", "model", "dim", "seq"], unique=False
    )
    op.create_table(
        "web_turns",
        sa.Column("seq", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("conversation", sa.String(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("day", sa.String(), nullable=False),
        sa.Column("request", sa.String(), nullable=False),
        sa.Column("reply", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("updated", sa.Double(), nullable=False),
        sa.Column("operations", sa.String(), nullable=False),
        sa.Column("sent_at", sa.Double(), nullable=True),
        sa.Column("attachments", sa.String(), nullable=False),
        sa.Column("presentation", sa.String(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("seq", "account_id"),
        sa.UniqueConstraint("account_id", "source"),
    )
    op.create_index(
        "conversation_seq", "web_turns", ["account_id", "conversation", "seq"], unique=False
    )
    op.create_table(
        "writes",
        sa.Column("thread_id", sa.String(), nullable=False),
        sa.Column("checkpoint_ns", sa.String(), nullable=False),
        sa.Column("checkpoint_id", sa.String(), nullable=False),
        sa.Column("task_id", sa.String(), nullable=False),
        sa.Column("task_path", sa.String(), nullable=False),
        sa.Column("idx", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("channel", sa.String(), nullable=False),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("value", sa.LargeBinary(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint(
            "thread_id", "checkpoint_ns", "checkpoint_id", "task_id", "idx", "account_id"
        ),
    )
    op.create_table(
        "sessions",
        sa.Column("digest", sa.LargeBinary(), nullable=False),
        sa.Column("user", sa.Text(), nullable=False),
        sa.Column("expires", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("digest"),
    )
    op.create_table(
        "todos",
        sa.Column("id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("event_id", sa.BigInteger(), nullable=True),
        sa.Column("done", sa.BigInteger(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["account_id", "event_id"],
            ["events.account_id", "events.id"],
        ),
        sa.PrimaryKeyConstraint("id", "account_id"),
    )

    for table in (
        "account_counters",
        "articles",
        "checkpoints",
        "control",
        "conversations",
        "events",
        "exclusions",
        "expiry",
        "fact_vectors",
        "facts",
        "feeds",
        "files",
        "forget_targets",
        "forget_tasks",
        "index_meta",
        "insights",
        "note_chunk_vectors",
        "note_chunks",
        "notes",
        "operations",
        "prefs",
        "processed",
        "progress",
        "redacted_turns",
        "repetitions",
        "reports",
        "runs",
        "search_documents",
        "search_postings",
        "source_cache",
        "source_expiry",
        "task_sources",
        "title_usage",
        "traces",
        "web_advice",
        "web_advice_query",
        "web_messages",
        "web_objects",
        "web_sources",
        "web_stale",
        "web_turn_vectors",
        "web_turns",
        "writes",
        "todos",
    ):
        op.execute(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY')
        op.execute(
            f'CREATE POLICY account_scope ON "{table}" '
            "USING (account_id = current_setting('assistant.account_id', true)) "
            "WITH CHECK (account_id = current_setting('assistant.account_id', true))"
        )
    for table in (
        "account_counters",
        "articles",
        "checkpoints",
        "codes",
        "control",
        "conversations",
        "events",
        "exclusions",
        "expiry",
        "fact_vectors",
        "facts",
        "feeds",
        "files",
        "forget_targets",
        "forget_tasks",
        "index_meta",
        "insights",
        "login_attempts",
        "note_chunk_vectors",
        "note_chunks",
        "notes",
        "operations",
        "prefs",
        "processed",
        "progress",
        "redacted_turns",
        "repetitions",
        "reports",
        "runs",
        "search_documents",
        "search_postings",
        "sends",
        "source_cache",
        "source_expiry",
        "task_sources",
        "title_usage",
        "traces",
        "users",
        "web_advice",
        "web_advice_query",
        "web_messages",
        "web_objects",
        "web_sources",
        "web_stale",
        "web_turn_vectors",
        "web_turns",
        "writes",
        "sessions",
        "todos",
    ):
        op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON "{table}" TO da_app')
    op.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO da_app")


def downgrade() -> None:
    """Downgrade schema."""

    op.drop_table("todos")
    op.drop_table("sessions")
    op.drop_table("writes")
    op.drop_index("conversation_seq", table_name="web_turns")
    op.drop_table("web_turns")
    op.drop_index("web_turn_vec_seq", table_name="web_turn_vectors")
    op.drop_table("web_turn_vectors")
    op.drop_table("web_stale")
    op.drop_index("web_dependents", table_name="web_sources")
    op.drop_table("web_sources")
    op.drop_table("web_objects")
    op.drop_table("web_messages")
    op.drop_table("web_advice_query")
    op.drop_table("web_advice")
    op.drop_table("users")
    op.drop_index("trace_group", table_name="traces")
    op.drop_table("traces")
    op.drop_table("title_usage")
    op.drop_table("task_sources")
    op.drop_table("source_expiry")
    op.drop_table("source_cache")
    op.drop_index("sends_time", table_name="sends")
    op.drop_table("sends")
    op.drop_index("posting_by_document", table_name="search_postings")
    op.drop_table("search_postings")
    op.drop_table("search_documents")
    op.drop_table("runs")
    op.drop_table("reports")
    op.drop_table("repetitions")
    op.drop_index("redacted_status", table_name="redacted_turns")
    op.drop_table("redacted_turns")
    op.drop_table("progress")
    op.drop_table("processed")
    op.drop_table("prefs")
    op.drop_table("operations")
    op.drop_table("notes")
    op.drop_table("note_chunks")
    op.drop_table("note_chunk_vectors")
    op.drop_index("login_attempts_time", table_name="login_attempts")
    op.drop_table("login_attempts")
    op.drop_table("insights")
    op.drop_table("index_meta")
    op.drop_index("forget_by_status", table_name="forget_tasks")
    op.drop_table("forget_tasks")
    op.drop_table("forget_targets")
    op.drop_index("outputs", table_name="files")
    op.drop_table("files")
    op.drop_table("feeds")
    op.drop_index("facts_slot", table_name="facts")
    op.drop_table("facts")
    op.drop_table("fact_vectors")
    op.drop_table("expiry")
    op.drop_table("exclusions")
    op.drop_table("events")
    op.drop_table("conversations")
    op.drop_table("control")
    op.drop_table("codes")
    op.drop_table("checkpoints")
    op.drop_table("articles")
    op.drop_table("account_counters")
