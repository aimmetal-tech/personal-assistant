from sqlalchemy import BigInteger, Index
from sqlalchemy.orm import Mapped, mapped_column

from assistant.database.base import Base, Scoped


class FileDO(Scoped, Base):
    __tablename__ = "files"
    __table_args__ = (Index("outputs", "account_id", "cid", "source"),)
    id: Mapped[str] = mapped_column(primary_key=True, autoincrement=False)
    cid: Mapped[str | None]
    name: Mapped[str | None]
    size: Mapped[int | None] = mapped_column(BigInteger)
    kind: Mapped[str | None]
    family: Mapped[str | None]
    version: Mapped[int | None] = mapped_column(BigInteger)
    source: Mapped[str | None]
    row_id: Mapped[int] = mapped_column(BigInteger)
