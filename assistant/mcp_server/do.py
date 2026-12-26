from sqlalchemy import BigInteger, ForeignKeyConstraint
from sqlalchemy.orm import Mapped, mapped_column

from assistant.database.base import Base, Scoped


class EventDO(Scoped, Base):
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    title: Mapped[str]
    day: Mapped[str]
    start: Mapped[str]
    minutes: Mapped[int] = mapped_column(BigInteger)


class TodoDO(Scoped, Base):
    __tablename__ = "todos"
    __table_args__ = (
        ForeignKeyConstraint(["account_id", "event_id"], ["events.account_id", "events.id"]),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    title: Mapped[str]
    event_id: Mapped[int | None] = mapped_column(BigInteger)
    done: Mapped[int] = mapped_column(BigInteger, default=0)


class NoteDO(Scoped, Base):
    __tablename__ = "notes"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    title: Mapped[str]
    body: Mapped[str]


class OperationDO(Scoped, Base):
    __tablename__ = "operations"
    operation_id: Mapped[str] = mapped_column(primary_key=True, autoincrement=False)
    request: Mapped[str]
    result: Mapped[str]
