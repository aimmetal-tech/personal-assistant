from sqlalchemy import BigInteger, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from assistant.database.base import Base, Scoped


class InsightDO(Scoped, Base):
    __tablename__ = "insights"
    __table_args__ = (UniqueConstraint("account_id", "row_id"),)
    signature: Mapped[str] = mapped_column(primary_key=True, autoincrement=False)
    conclusion: Mapped[str]
    refs: Mapped[str]
    inferred: Mapped[int] = mapped_column(BigInteger)
    until: Mapped[float | None]
    model: Mapped[str]
    embedding: Mapped[bytes]
    row_id: Mapped[int] = mapped_column(BigInteger)


class ProgressDO(Scoped, Base):
    __tablename__ = "progress"
    __table_args__ = (UniqueConstraint("account_id", "row_id"),)
    key: Mapped[str] = mapped_column(primary_key=True, autoincrement=False)
    revision: Mapped[str]
    done: Mapped[int] = mapped_column(BigInteger)
    row_id: Mapped[int] = mapped_column(BigInteger)


class SourceCacheDO(Scoped, Base):
    __tablename__ = "source_cache"
    key: Mapped[str] = mapped_column(primary_key=True, autoincrement=False)
    revision: Mapped[str]
    model: Mapped[str] = mapped_column(primary_key=True, autoincrement=False)
    dim: Mapped[int] = mapped_column(BigInteger)
    embedding: Mapped[bytes]


class RunDO(Scoped, Base):
    __tablename__ = "runs"
    started: Mapped[float] = mapped_column(primary_key=True, autoincrement=False)
    status: Mapped[str]
    usage: Mapped[str]
