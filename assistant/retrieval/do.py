"""One account can stage multiple embedding spaces without mixing models or dimensions."""

from pgvector.sqlalchemy import Vector
from sqlalchemy import BigInteger, Index, Integer, UniqueConstraint
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from assistant.database.base import Base, Scoped


class IndexMetaDO(Scoped, Base):
    __tablename__ = "index_meta"

    domain: Mapped[str] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[str]


class FactVectorDO(Scoped, Base):
    __tablename__ = "fact_vectors"

    fact_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    model: Mapped[str] = mapped_column(primary_key=True)
    dim: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    version: Mapped[str]
    embedding = mapped_column(Vector(), nullable=False)


class WebTurnVectorDO(Scoped, Base):
    __tablename__ = "web_turn_vectors"
    __table_args__ = (Index("web_turn_vec_seq", "account_id", "model", "dim", "seq"),)

    seq: Mapped[int] = mapped_column(BigInteger)
    source: Mapped[str] = mapped_column(primary_key=True)
    model: Mapped[str] = mapped_column(primary_key=True)
    dim: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    version: Mapped[str]
    embedding = mapped_column(Vector(), nullable=False)


class NoteChunkDO(Scoped, Base):
    __tablename__ = "note_chunks"
    __table_args__ = (UniqueConstraint("account_id", "note_id", "chunk_idx"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    note_id: Mapped[int] = mapped_column(BigInteger)
    chunk_idx: Mapped[int]
    start_off: Mapped[int]
    end_off: Mapped[int]
    content: Mapped[str]
    version: Mapped[str]


class NoteChunkVectorDO(Scoped, Base):
    __tablename__ = "note_chunk_vectors"

    chunk_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    model: Mapped[str] = mapped_column(primary_key=True)
    dim: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    version: Mapped[str]
    embedding = mapped_column(Vector(), nullable=False)


class BM25DocumentDO(Scoped, Base):
    __tablename__ = "search_documents"

    domain: Mapped[str] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    length: Mapped[int]


class BM25PostingDO(Scoped, Base):
    __tablename__ = "search_postings"
    __table_args__ = (Index("posting_by_document", "account_id", "domain", "document_id"),)

    domain: Mapped[str] = mapped_column(primary_key=True)
    term: Mapped[bytes] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    field: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    positions: Mapped[list[int]] = mapped_column(ARRAY(Integer))
