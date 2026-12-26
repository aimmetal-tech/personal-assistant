from sqlalchemy import BigInteger, Text
from sqlalchemy.orm import Mapped, mapped_column

from assistant.database.base import Base, Scoped


class CounterDO(Scoped, Base):
    __tablename__ = "account_counters"
    name: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[int] = mapped_column(BigInteger)
