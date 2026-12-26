"""Account-local postings and exact pgvector retrieval. Callers own each transaction."""

import json
from collections import defaultdict

import numpy as np
from sqlalchemy import BigInteger, any_, bindparam, delete, func, insert, null, select, true
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import insert as upsert

from assistant.checkpoints.do import WebMessageDO, WebTurnDO
from assistant.database.base import values
from assistant.database.session import next_id
from assistant.mcp_server.do import EventDO, NoteDO, TodoDO
from assistant.memory.do import FactDO
from assistant.retrieval.bm25 import Corpus, document
from assistant.retrieval.do import (
    BM25DocumentDO,
    BM25PostingDO,
    FactVectorDO,
    IndexMetaDO,
    NoteChunkDO,
    NoteChunkVectorDO,
    WebTurnVectorDO,
)
from assistant.retrieval.lexical import index_text

_SPACES = {
    "facts_vec": (FactVectorDO, FactVectorDO.fact_id),
    "web_turn_vec": (WebTurnVectorDO, WebTurnVectorDO.seq),
    "note_chunks_vec": (NoteChunkVectorDO, NoteChunkVectorDO.chunk_id),
}


def _ids(ids):
    # A single bound array also works for accounts with over 65,535 historical messages.
    return any_(bindparam("eligible_ids", list(map(int, ids)), type_=ARRAY(BigInteger)))


def lexicon(db):
    words = set()
    facts = select(FactDO.key, FactDO.scope, FactDO.labels)
    titles = [select(table.title, null(), null()) for table in (NoteDO, EventDO, TodoDO)]
    for key, scope, raw in db.execute(facts.union_all(*titles)):
        if raw is None:
            if key and 2 <= len(key.strip()) <= 32:
                words.add(key.strip().lower())
            continue
        for label in (key, scope, *json.loads(raw)):
            if isinstance(label, str) and len(label.strip()) >= 2:
                words.add(label.strip().lower())
    return words


def get_meta(db, domain, key, default=""):
    value = db.scalar(
        select(IndexMetaDO.value).where(IndexMetaDO.domain == domain, IndexMetaDO.key == key)
    )
    return default if value is None else value


def set_meta(db, domain, key, value):
    stmt = upsert(IndexMetaDO).values(
        account_id=db.info["account_id"], domain=domain, key=key, value=value
    )
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=[IndexMetaDO.account_id, IndexMetaDO.domain, IndexMetaDO.key],
            set_={"value": stmt.excluded.value},
        )
    )


def set_space(db, domain, model, dim):
    set_meta(db, domain, "active_model", model)
    set_meta(db, domain, "active_dim", str(dim))


def _initialize_space(db, domain, model, dim):
    if not get_meta(db, domain, "active_model"):
        set_space(db, domain, model, dim)


def vector_map(db, table, model, dim, eligible_ids=None):
    entity, identifier = _SPACES[table]
    query = select(identifier, entity.embedding).where(entity.model == model, entity.dim == dim)
    if eligible_ids is not None:
        query = query.where(identifier == _ids(eligible_ids))
    return {rid: np.asarray(vector, dtype=np.float32) for rid, vector in db.execute(query)}


def nearest(db, table, model, query, eligible_ids, limit):
    entity, identifier = _SPACES[table]
    distance = entity.embedding.cosine_distance(query)
    statement = (
        select(identifier, distance)
        .where(
            entity.model == model,
            entity.dim == int(query.size),
            identifier == _ids(eligible_ids),
            # Zero vectors in old data have an undefined cosine distance.
            distance <= 2.0,
        )
        .order_by(distance, identifier)
        .limit(limit)
    )
    return [(rid, max(0.0, min(1.0, 1.0 - float(dist)))) for rid, dist in db.execute(statement)]


def store_fact_vector(db, fact_id, model, vector, version):
    stmt = upsert(FactVectorDO).values(
        account_id=db.info["account_id"],
        fact_id=fact_id,
        model=model,
        dim=int(vector.size),
        version=version,
        embedding=vector,
    )
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=[
                FactVectorDO.account_id,
                FactVectorDO.fact_id,
                FactVectorDO.model,
                FactVectorDO.dim,
            ],
            set_={"version": version, "embedding": stmt.excluded.embedding},
        )
    )


def store_turn_vector(db, seq, source, model, vector, version, *, staging=False):
    stmt = upsert(WebTurnVectorDO).values(
        account_id=db.info["account_id"],
        seq=seq,
        source=source,
        model=model,
        dim=int(vector.size),
        version=version,
        embedding=vector,
    )
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=[
                WebTurnVectorDO.account_id,
                WebTurnVectorDO.source,
                WebTurnVectorDO.model,
                WebTurnVectorDO.dim,
            ],
            set_={"seq": seq, "version": version, "embedding": stmt.excluded.embedding},
        )
    )
    if not staging:
        _initialize_space(db, "checkpoints", model, vector.size)


def store_note_vector(db, chunk_id, model, vector, version, *, staging=False):
    live = db.scalar(
        select(NoteChunkDO.version).where(NoteChunkDO.id == chunk_id).with_for_update()
    )
    if live != version:
        return False
    stmt = upsert(NoteChunkVectorDO).values(
        account_id=db.info["account_id"],
        chunk_id=chunk_id,
        model=model,
        dim=int(vector.size),
        version=version,
        embedding=vector,
    )
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=[
                NoteChunkVectorDO.account_id,
                NoteChunkVectorDO.chunk_id,
                NoteChunkVectorDO.model,
                NoteChunkVectorDO.dim,
            ],
            set_={"version": version, "embedding": stmt.excluded.embedding},
        )
    )
    if not staging:
        _initialize_space(db, "tools", model, vector.size)
    return True


def remove_documents(db, domain, ids):
    if not ids:
        return
    for entity in (BM25PostingDO, BM25DocumentDO):
        db.execute(
            delete(entity)
            .where(entity.domain == domain, entity.document_id == _ids(ids))
            .execution_options(synchronize_session=False)
        )


def index_document(db, domain, rid, *fields):
    _index_documents(db, domain, {rid: fields})


def _index_documents(db, domain, records):
    if not records:
        return
    documents, terms = [], []
    for rid, fields in records.items():
        length, found = document(fields)
        key = {"account_id": db.info["account_id"], "domain": domain, "document_id": rid}
        documents.append({**key, "length": length})
        terms.extend(
            {**key, "term": word, "field": field, "positions": positions}
            for (word, field), positions in found.items()
        )
    stmt = upsert(BM25DocumentDO).values(documents)
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=[
                BM25DocumentDO.account_id,
                BM25DocumentDO.domain,
                BM25DocumentDO.document_id,
            ],
            set_={"length": stmt.excluded.length},
        )
    )
    db.execute(
        delete(BM25PostingDO)
        .where(BM25PostingDO.domain == domain, BM25PostingDO.document_id == _ids(records))
        .execution_options(synchronize_session=False)
    )
    if terms:
        db.execute(insert(BM25PostingDO), terms)


def matching_postings(db, domain, words):
    docs = BM25DocumentDO
    terms = BM25PostingDO
    # READ COMMITTED provides one snapshot per statement. IDF and hits must agree.
    stats = (
        select(func.count(docs.document_id).label("n"), func.sum(docs.length).label("total"))
        .where(docs.domain == domain)
        .subquery()
    )
    results = db.execute(
        select(
            terms.term,
            terms.document_id,
            terms.field,
            terms.positions,
            docs.length,
            stats.c.n,
            stats.c.total,
        )
        .select_from(terms)
        .join(
            docs,
            (docs.account_id == terms.account_id)
            & (docs.domain == terms.domain)
            & (docs.document_id == terms.document_id),
        )
        .join(stats, true())
        .where(terms.domain == domain, terms.term.in_(words))
    )
    lengths = {}
    postings = defaultdict(dict)
    count = length = 0
    for word, rid, field, positions, size, count, length in results:
        lengths[rid] = size
        postings[word][rid, field] = positions
    return Corpus(count, int(length), lengths, postings)


def delete_fact_indexes(db, ids):
    if ids:
        remove_documents(db, "facts_fts", ids)
        db.execute(
            delete(FactVectorDO)
            .where(FactVectorDO.fact_id == _ids(ids))
            .execution_options(synchronize_session=False)
        )


def index_turn(db, source, presentation="{}", lexicon=None, *, capture=False):
    extra = ""
    if presentation and presentation != "{}":
        try:
            entries = json.loads(presentation).get("entries") or []
        except ValueError:
            entries = []
        extra = " ".join(
            f"{r.get('title', '')} {r.get('summary', '')}" for r in entries if isinstance(r, dict)
        )
    query = select(WebMessageDO.id, WebMessageDO.content)
    if capture:
        query = query.add_columns(
            WebMessageDO.source, WebMessageDO.position, WebMessageDO.role, WebMessageDO.meta
        )
    rows = db.execute(
        query.where(WebMessageDO.source == source).order_by(WebMessageDO.position)
    ).all()
    _index_documents(
        db,
        "web_messages_fts",
        {row.id: (index_text(f"{row.content or ''} {extra}", lexicon=lexicon),) for row in rows},
    )
    if capture:
        return [dict(row._mapping) for row in rows]


def delete_turn_indexes(db, sources):
    if not sources:
        return
    mids = db.scalars(select(WebMessageDO.id).where(WebMessageDO.source.in_(sources))).all()
    remove_documents(db, "web_messages_fts", mids)
    db.execute(delete(WebTurnVectorDO).where(WebTurnVectorDO.source.in_(sources)))


def note_chunks(db, note_ids=None):
    q = select(NoteChunkDO).order_by(NoteChunkDO.id)
    if note_ids is not None:
        q = q.where(NoteChunkDO.note_id == _ids(note_ids))
    return [values(c) for c in db.scalars(q)]


def replace_chunks(db, note_id, chunks):
    old = select(NoteChunkDO.id).where(NoteChunkDO.note_id == note_id)
    db.execute(
        delete(NoteChunkVectorDO)
        .where(NoteChunkVectorDO.chunk_id.in_(old))
        .execution_options(synchronize_session=False)
    )
    db.execute(delete(NoteChunkDO).where(NoteChunkDO.note_id == note_id))
    ids = []
    for chunk, version in chunks:
        cid = next_id(db, "note_chunks")
        db.add(
            NoteChunkDO(
                id=cid,
                note_id=note_id,
                chunk_idx=chunk.index,
                start_off=chunk.start,
                end_off=chunk.end,
                content=chunk.text,
                version=version,
            )
        )
        ids.append(cid)
    return ids


def missing_notes(db):
    return db.execute(
        select(NoteDO.id, NoteDO.title, NoteDO.body)
        .where(~select(NoteChunkDO.id).where(NoteChunkDO.note_id == NoteDO.id).exists())
        .order_by(NoteDO.id)
    ).all()


def source_notes(db):
    return db.execute(select(NoteDO.id, NoteDO.title, NoteDO.body).order_by(NoteDO.id)).all()


def source_turns(db):
    return db.execute(
        select(WebTurnDO.source, WebTurnDO.presentation)
        .where(WebTurnDO.status == "done")
        .order_by(WebTurnDO.seq)
    ).all()


def source_facts(db):
    return [values(row) for row in db.scalars(select(FactDO).order_by(FactDO.id))]


def clear_postings(db):
    db.execute(delete(BM25PostingDO).where(BM25PostingDO.account_id == db.info["account_id"]))
    db.execute(delete(BM25DocumentDO).where(BM25DocumentDO.account_id == db.info["account_id"]))


def existing_facts(db):
    return set(db.execute(select(FactVectorDO.fact_id, FactVectorDO.model, FactVectorDO.dim)))


def staged_versions(db, table, model, dim):
    entity, identifier = _SPACES[table]
    query = select(identifier, entity.version, entity.dim).where(entity.model == model)
    if dim is not None:
        query = query.where(entity.dim == dim)
    return db.execute(query).all()


def staged_turns(db, model, dim):
    rows = db.execute(
        select(
            WebTurnVectorDO.seq,
            WebTurnVectorDO.source,
            WebTurnVectorDO.version,
            WebTurnVectorDO.embedding,
        ).where(WebTurnVectorDO.model == model, WebTurnVectorDO.dim == dim)
    ).all()

    return [(seq, src, ver, np.asarray(vec, dtype=np.float32)) for seq, src, ver, vec in rows]


def chunks_and_titles(db):
    return db.execute(
        select(
            NoteChunkDO.id,
            NoteChunkDO.note_id,
            NoteChunkDO.content,
            NoteChunkDO.version,
            NoteDO.title,
        )
        .join(
            NoteDO,
            (NoteDO.id == NoteChunkDO.note_id) & (NoteDO.account_id == NoteChunkDO.account_id),
        )
        .order_by(NoteChunkDO.id)
    ).all()


def clear_ephemeral(db):
    uid = db.info["account_id"]
    for entity in (BM25PostingDO, BM25DocumentDO, FactVectorDO, IndexMetaDO):
        db.execute(delete(entity).where(entity.account_id == uid))
