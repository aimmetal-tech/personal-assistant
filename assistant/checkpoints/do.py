from sqlalchemy import BigInteger, Index, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from assistant.database.base import Base, Scoped


class ConversationDO(Scoped, Base):
    __tablename__ = "conversations"
    id: Mapped[str] = mapped_column(primary_key=True, autoincrement=False)
    title: Mapped[str]
    title_source: Mapped[str]
    created: Mapped[float]
    updated: Mapped[float]
    revision: Mapped[int] = mapped_column(BigInteger, default=0)
    summary: Mapped[str] = mapped_column(default="")
    through_seq: Mapped[int] = mapped_column(BigInteger, default=0)
    active: Mapped[str] = mapped_column(default="{}")


class TitleUsageDO(Scoped, Base):
    __tablename__ = "title_usage"
    conversation: Mapped[str] = mapped_column(primary_key=True, autoincrement=False)
    usage: Mapped[str]


class WebTurnDO(Scoped, Base):
    __tablename__ = "web_turns"
    __table_args__ = (
        UniqueConstraint("account_id", "source"),
        Index("conversation_seq", "account_id", "conversation", "seq"),
    )
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    conversation: Mapped[str] = mapped_column(default="main")
    source: Mapped[str]
    day: Mapped[str]
    request: Mapped[str]
    reply: Mapped[str | None]
    status: Mapped[str]
    updated: Mapped[float]
    operations: Mapped[str] = mapped_column(default="[]")
    sent_at: Mapped[float | None]
    attachments: Mapped[str] = mapped_column(default="[]")
    presentation: Mapped[str] = mapped_column(default="{}")


class WebSourceDO(Scoped, Base):
    __tablename__ = "web_sources"
    __table_args__ = (Index("web_dependents", "account_id", "dependency"),)
    source: Mapped[str] = mapped_column(primary_key=True, autoincrement=False)
    dependency: Mapped[str] = mapped_column(primary_key=True, autoincrement=False)


class WebObjectDO(Scoped, Base):
    __tablename__ = "web_objects"
    source: Mapped[str] = mapped_column(primary_key=True, autoincrement=False)
    object: Mapped[str] = mapped_column(primary_key=True, autoincrement=False)
    version: Mapped[str]


class WebStaleDO(Scoped, Base):
    __tablename__ = "web_stale"
    source: Mapped[str] = mapped_column(primary_key=True, autoincrement=False)


class WebAdviceDO(Scoped, Base):
    __tablename__ = "web_advice"
    source: Mapped[str] = mapped_column(primary_key=True, autoincrement=False)
    signature: Mapped[str] = mapped_column(primary_key=True, autoincrement=False)
    topics: Mapped[str]
    boundary: Mapped[int] = mapped_column(BigInteger)


class WebAdviceQueryDO(Scoped, Base):
    __tablename__ = "web_advice_query"
    source: Mapped[str] = mapped_column(primary_key=True, autoincrement=False)
    model: Mapped[str]
    vector: Mapped[bytes]


class WebMessageDO(Scoped, Base):
    __tablename__ = "web_messages"
    __table_args__ = (UniqueConstraint("account_id", "source", "position"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    source: Mapped[str]
    position: Mapped[int] = mapped_column(BigInteger)
    role: Mapped[str]
    content: Mapped[str]
    meta: Mapped[str] = mapped_column(default="{}")


class CheckpointDO(Scoped, Base):
    __tablename__ = "checkpoints"
    thread_id: Mapped[str] = mapped_column(primary_key=True)
    checkpoint_ns: Mapped[str] = mapped_column(primary_key=True)
    checkpoint_id: Mapped[str] = mapped_column(primary_key=True)
    parent_checkpoint_id: Mapped[str | None]
    type: Mapped[str]
    checkpoint: Mapped[bytes]
    attributes: Mapped[bytes] = mapped_column("metadata")


class WriteDO(Scoped, Base):
    __tablename__ = "writes"
    thread_id: Mapped[str] = mapped_column(primary_key=True)
    checkpoint_ns: Mapped[str] = mapped_column(primary_key=True)
    checkpoint_id: Mapped[str] = mapped_column(primary_key=True)
    task_id: Mapped[str] = mapped_column(primary_key=True)
    task_path: Mapped[str] = mapped_column(default="")
    idx: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    channel: Mapped[str]
    type: Mapped[str]
    value: Mapped[bytes]
