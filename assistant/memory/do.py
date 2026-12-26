"""Account-scoped facts, their source history and the two-phase erasure ledger."""

from sqlalchemy import BigInteger, Index
from sqlalchemy.orm import Mapped, mapped_column

from assistant.database.base import Base, Scoped


class FactDO(Scoped, Base):
    __tablename__ = "facts"
    __table_args__ = (Index("facts_slot", "account_id", "key", "scope", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    key: Mapped[str]
    scope: Mapped[str]
    value: Mapped[str]
    source: Mapped[str]
    fingerprint: Mapped[str]
    labels: Mapped[str]
    embedding: Mapped[bytes]
    model: Mapped[str]


class TaskSourceDO(Scoped, Base):
    __tablename__ = "task_sources"

    source: Mapped[str] = mapped_column(primary_key=True)


class SourceExpiryDO(Scoped, Base):
    __tablename__ = "source_expiry"

    source: Mapped[str] = mapped_column(primary_key=True)
    until: Mapped[float]


class ExpiryDO(Scoped, Base):
    __tablename__ = "expiry"

    fact_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    until: Mapped[float]


class ProcessedDO(Scoped, Base):
    __tablename__ = "processed"

    source: Mapped[str] = mapped_column(primary_key=True)
    digest: Mapped[str]
    revoked: Mapped[int]


class ExclusionDO(Scoped, Base):
    __tablename__ = "exclusions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    key: Mapped[str]
    scope: Mapped[str]
    topics: Mapped[str]
    source: Mapped[str]
    boundary: Mapped[int] = mapped_column(BigInteger)


class RepetitionDO(Scoped, Base):
    __tablename__ = "repetitions"

    source: Mapped[str] = mapped_column(primary_key=True)
    fact_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)


class RedactedTurnDO(Scoped, Base):
    __tablename__ = "redacted_turns"
    __table_args__ = (Index("redacted_status", "account_id", "status", "target_type"),)

    source: Mapped[str] = mapped_column(primary_key=True)
    target_type: Mapped[str] = mapped_column(primary_key=True)
    target_id: Mapped[str] = mapped_column(primary_key=True)
    version: Mapped[str] = mapped_column(default="")
    status: Mapped[str]
    reason_id: Mapped[str] = mapped_column(default="")
    created: Mapped[float]


class ForgetTaskDO(Scoped, Base):
    __tablename__ = "forget_tasks"
    __table_args__ = (Index("forget_by_status", "account_id", "status", "created"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    fact_key: Mapped[str]
    fact_scope: Mapped[str]
    fact_value: Mapped[str]
    labels: Mapped[str] = mapped_column(default="[]")
    forget_source: Mapped[str]
    status: Mapped[str]
    pending_items: Mapped[str] = mapped_column(default="[]")
    created: Mapped[float]
    updated: Mapped[float]
    attempts: Mapped[int] = mapped_column(default=0)


class ForgetTargetDO(Scoped, Base):
    __tablename__ = "forget_targets"

    task_id: Mapped[str] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(primary_key=True)
    target_type: Mapped[str] = mapped_column(primary_key=True)
    target_id: Mapped[str] = mapped_column(primary_key=True)
    version: Mapped[str]
