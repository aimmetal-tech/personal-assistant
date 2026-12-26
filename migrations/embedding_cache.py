"""Read legacy evaluation vectors without creating or modifying the source database."""

import numpy as np
from sqlalchemy import inspect, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from assistant.models.embeddings import OLLAMA_MODEL
from migrations.snapshot import legacy_session


class Legacy(DeclarativeBase):
    pass


class Vector(Legacy):
    __tablename__ = "cache"
    id: Mapped[bytes] = mapped_column(primary_key=True)
    vector: Mapped[bytes]


class Dimension(Legacy):
    __tablename__ = "dimensions"
    space: Mapped[str] = mapped_column(primary_key=True)
    size: Mapped[int]


def read_cache(path, space, keys):
    with legacy_session(path) as session:
        if inspect(session.connection()).has_table("dimensions"):
            size = session.scalar(select(Dimension.size).where(Dimension.space == space))
        elif space == OLLAMA_MODEL:
            vector = session.scalar(select(Vector.vector).limit(1))
            size = len(vector) // 4 if vector else None
        else:
            return None, {}
        rows = {}
        for start in range(0, len(keys), 500):
            query = select(Vector).where(Vector.id.in_(keys[start : start + 500]))
            for row in session.scalars(query):
                rows[row.id] = np.frombuffer(row.vector, dtype=np.float32)
        return size, rows
