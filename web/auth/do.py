"""Global identity and authentication records, independent of tenant data."""

from sqlalchemy import BigInteger, ForeignKey, Identity, Index, Integer, LargeBinary, Text
from sqlalchemy.orm import Mapped, mapped_column

from assistant.database.base import Base


class UserDO(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    email: Mapped[str] = mapped_column(Text, unique=True)
    settings: Mapped[bytes | None] = mapped_column(LargeBinary)
    enabled: Mapped[int] = mapped_column(Integer, server_default="1")
    password_hash: Mapped[bytes | None] = mapped_column(LargeBinary)


class SessionDO(Base):
    __tablename__ = "sessions"

    digest: Mapped[bytes] = mapped_column(LargeBinary, primary_key=True)
    user: Mapped[str] = mapped_column(Text, ForeignKey("users.id"))
    expires: Mapped[int] = mapped_column(BigInteger)


class CodeDO(Base):
    __tablename__ = "codes"

    email: Mapped[str] = mapped_column(Text, primary_key=True)
    digest: Mapped[bytes] = mapped_column(LargeBinary)
    expires: Mapped[int] = mapped_column(BigInteger)
    tries: Mapped[int] = mapped_column(Integer)


class SendDO(Base):
    __tablename__ = "sends"
    __table_args__ = (Index("sends_time", "created"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    email: Mapped[str] = mapped_column(Text)
    ip: Mapped[str] = mapped_column(Text)
    created: Mapped[int] = mapped_column(BigInteger)


class LoginAttemptDO(Base):
    __tablename__ = "login_attempts"
    __table_args__ = (Index("login_attempts_time", "created"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    email: Mapped[str] = mapped_column(Text)
    ip: Mapped[str] = mapped_column(Text)
    created: Mapped[int] = mapped_column(BigInteger)
