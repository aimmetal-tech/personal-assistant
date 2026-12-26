"""Shared mapping conventions, with tenant-local business keys."""

from contextvars import ContextVar

from sqlalchemy import Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

current_owner: ContextVar[str] = ContextVar("current_owner")


class Base(DeclarativeBase):
    pass


class Scoped:
    account_id: Mapped[str] = mapped_column(
        Text, primary_key=True, default=lambda: current_owner.get()
    )


def values(obj):
    """Project legacy business fields without leaking tenancy or ORM state."""
    return {
        field.key: getattr(obj, field.key)
        for field in obj.__mapper__.column_attrs
        if field.key != "account_id"
    }
