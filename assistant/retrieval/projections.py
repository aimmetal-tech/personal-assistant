"""Build searchable document projections and rebuild derived indexes without network calls."""

import hashlib
import json

import numpy as np

from assistant.database.session import session
from assistant.retrieval import dao
from assistant.retrieval.lexical import chunk_text, index_text


def text_version(*parts: str) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update((p or "").encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()[:24]


def account_lexicon(root) -> set[str]:
    if root is None:
        return set()
    with session(root) as db:
        return dao.lexicon(db)


def turn_index_payload(db, source: str, request: str, reply: str, presentation: str) -> str:
    """Project ordered tool messages and digest entries alongside the user/assistant pair."""
    return turn_payload(request, reply, presentation, dao.tool_contents(db, source))


def turn_payload(request, reply, presentation, tools):
    parts = [request, reply]
    parts.extend(content[:800] for content in tools if content)
    if presentation and presentation != "{}":
        try:
            entries = json.loads(presentation).get("entries") or []
        except ValueError:
            entries = []
        parts.extend(
            f"{e.get('title', '')} {e.get('summary', '')}" for e in entries if isinstance(e, dict)
        )
    return "\n".join(p for p in parts if p).strip()


def index_note_in_tx(
    db, note_id: int, title: str, body: str, lexicon: set[str] | None = None
) -> list[tuple[int, str, str]]:
    """Record the note, chunk boundaries and searchable text in the caller's transaction."""
    dao.index_document(
        db,
        "notes_fts",
        note_id,
        index_text(title, lexicon=lexicon),
        index_text(body, lexicon=lexicon),
    )
    chunks = [(ch, text_version(title, ch.text)) for ch in chunk_text(body, size=600, overlap=80)]
    ids = dao.replace_chunks(db, note_id, chunks)
    return [
        (cid, f"{title}\n{chunk.text}" if chunk.text else title, version)
        for cid, (chunk, version) in zip(ids, chunks, strict=True)
    ]


def ensure_note_chunks(db):
    missing = dao.missing_notes(db)
    if missing:
        lex = dao.lexicon(db)
        for nid, title, body in missing:
            index_note_in_tx(db, nid, title, body, lexicon=lex)


def rebuild_indexes(db):
    """Restore derived terms after importing one account; preserve original vectors and chunk IDs."""
    dao.clear_postings(db)
    lex = dao.lexicon(db)
    spaces = set()
    existing = dao.existing_facts(db)
    for fact in dao.source_facts(db):
        key, scope, value = fact["key"], fact["scope"], fact["value"]
        text = f"{key} {scope} {value} {' '.join(json.loads(fact['labels']))}"
        dao.index_document(db, "facts_fts", fact["id"], index_text(text, lexicon=lex))
        vector = np.frombuffer(fact["embedding"], dtype=np.float32)
        if vector.size and np.isfinite(vector).all() and np.linalg.norm(vector) > 0:
            spaces.add((fact["model"], int(vector.size)))
            if (fact["id"], fact["model"], int(vector.size)) not in existing:
                dao.store_fact_vector(
                    db, fact["id"], fact["model"], vector, text_version(key, scope, value)
                )
    if len(spaces) == 1 and not dao.get_meta(db, "memory", "active_model"):
        dao.set_space(db, "memory", *spaces.pop())
    for source, presentation in dao.source_turns(db):
        dao.index_turn(db, source, presentation, lex)
    ensure_note_chunks(db)
    for nid, title, body in dao.source_notes(db):
        dao.index_document(db, "notes_fts", nid, index_text(title, lex), index_text(body, lex))
