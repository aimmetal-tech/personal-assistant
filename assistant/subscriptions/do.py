from sqlalchemy import BigInteger, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from assistant.database.base import Base, Scoped


class ArticleDO(Scoped, Base):
    __tablename__ = "articles"
    __table_args__ = (UniqueConstraint("account_id", "row_id"),)
    feed: Mapped[str] = mapped_column(primary_key=True, autoincrement=False)
    guid: Mapped[str] = mapped_column(primary_key=True, autoincrement=False)
    title: Mapped[str | None]
    link: Mapped[str | None]
    summary: Mapped[str | None]
    seen: Mapped[float | None]
    read: Mapped[int] = mapped_column(BigInteger, default=0)
    row_id: Mapped[int] = mapped_column(BigInteger)


class FeedDO(Scoped, Base):
    __tablename__ = "feeds"
    __table_args__ = (UniqueConstraint("account_id", "row_id"),)
    id: Mapped[str] = mapped_column(primary_key=True, autoincrement=False)
    title: Mapped[str | None]
    url: Mapped[str | None]
    enabled: Mapped[int | None] = mapped_column(BigInteger)
    checked: Mapped[float] = mapped_column(default=0)
    error: Mapped[str] = mapped_column(default="")
    row_id: Mapped[int] = mapped_column(BigInteger)


class PreferenceDO(Scoped, Base):
    __tablename__ = "prefs"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    enabled: Mapped[int] = mapped_column(BigInteger, default=1)
    fixed: Mapped[str] = mapped_column(default="")
    focus: Mapped[str] = mapped_column(default="")
    selected: Mapped[int] = mapped_column(BigInteger, default=0)


class ReportDO(Scoped, Base):
    __tablename__ = "reports"
    day: Mapped[str] = mapped_column(primary_key=True, autoincrement=False)
    status: Mapped[str | None]
    usage: Mapped[str | None]
    body: Mapped[str | None]
