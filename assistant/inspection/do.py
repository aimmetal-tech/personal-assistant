from sqlalchemy import BigInteger, Index
from sqlalchemy.orm import Mapped, mapped_column

from assistant.database.base import Base, Scoped


class ControlDO(Scoped, Base):
    __tablename__ = "control"
    enabled: Mapped[int | None] = mapped_column(BigInteger)
    epoch: Mapped[int | None] = mapped_column(BigInteger)


class TraceDO(Scoped, Base):
    __tablename__ = "traces"
    __table_args__ = (Index("trace_group", "account_id", "source", "id"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    source: Mapped[str | None]
    cid: Mapped[str | None]
    created: Mapped[float | None]
    payload: Mapped[bytes | None]
