"""Lossless local migrations, per-account lexicons, space switching, and resumable background backfill."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import numpy as np

from assistant.retrieval.lexical import chunk_text, index_text
from assistant.retrieval.ranking import ensure_vec_table, load_vec, vec_pack


def text_version(*parts: str) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update((p or "").encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()[:24]


def table_exists(db: sqlite3.Connection, name: str) -> bool:
    return (
        db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
        is not None
    )


def _ro_connect(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def account_lexicon(root: Path | None) -> set[str]:
    """Collect proper-noun labels and titles strictly from this account's own SQLite files."""
    if root is None or not root.exists():
        return set()
    words: set[str] = set()
    mem_path = root / "memory.sqlite"
    if mem_path.exists():
        try:
            with closing(_ro_connect(mem_path)) as db:
                if table_exists(db, "facts"):
                    for key, scope, raw_labels in db.execute(
                        "SELECT key, scope, labels FROM facts"
                    ):
                        for item in (key, scope):
                            if isinstance(item, str) and len(item.strip()) >= 2:
                                words.add(item.strip().lower())
                        try:
                            for lbl in json.loads(raw_labels or "[]"):
                                if isinstance(lbl, str) and len(lbl.strip()) >= 2:
                                    words.add(lbl.strip().lower())
                        except ValueError:
                            pass
        except sqlite3.Error:
            pass
    tools_path = root / "tools.sqlite"
    if tools_path.exists():
        try:
            with closing(_ro_connect(tools_path)) as db:
                for table in ("notes", "events", "todos"):
                    if table_exists(db, table):
                        for (title,) in db.execute(f"SELECT title FROM {table}"):
                            if isinstance(title, str) and 2 <= len(title.strip()) <= 32:
                                words.add(title.strip().lower())
        except sqlite3.Error:
            pass
    return words


def get_meta(db: sqlite3.Connection, key: str, default: str = "") -> str:
    if not table_exists(db, "index_meta"):
        return default
    row = db.execute("SELECT value FROM index_meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def set_meta(db: sqlite3.Connection, key: str, value: str) -> None:
    db.execute(
        "INSERT INTO index_meta(key,value) VALUES(?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def sync_vec_rows(
    db: sqlite3.Connection, table: str, dim: int, rows: list[tuple[int, bytes]]
) -> bool:
    if dim <= 0 or not ensure_vec_table(db, table, dim):
        return False
    db.execute(f"DELETE FROM {table}")
    for rid, blob in rows:
        if isinstance(blob, (bytes, bytearray)) and len(blob) == dim * 4:
            vec = np.frombuffer(blob, dtype=np.float32)
            if np.isfinite(vec).all() and float(np.linalg.norm(vec)) > 0:
                db.execute(
                    f"INSERT INTO {table}(rowid, embedding) VALUES(?, ?)",
                    (int(rid), vec_pack(vec)),
                )
    return True


def upsert_vec_row(db: sqlite3.Connection, table: str, dim: int, rowid: int, blob: bytes) -> bool:
    if dim <= 0 or len(blob) != dim * 4:
        return False
    if not ensure_vec_table(db, table, dim):
        return False
    vec = np.frombuffer(blob, dtype=np.float32)
    if not np.isfinite(vec).all() or float(np.linalg.norm(vec)) == 0:
        return False
    db.execute(f"DELETE FROM {table} WHERE rowid=?", (int(rowid),))
    db.execute(f"INSERT INTO {table}(rowid, embedding) VALUES(?, ?)", (int(rowid), vec_pack(vec)))
    return True


def delete_vec_rows(db: sqlite3.Connection, table: str, rowids: list[int]) -> None:
    if not rowids or not table_exists(db, table) or not load_vec(db):
        return
    try:
        db.executemany(f"DELETE FROM {table} WHERE rowid=?", [(int(r),) for r in rowids])
    except sqlite3.Error:
        pass


# ---------------------------------------------------------------------------
# Local Zero-Network Structural Migrations (Idempotent)
# ---------------------------------------------------------------------------


def migrate_memory_db(db: sqlite3.Connection, lexicon: set[str] | None = None) -> None:
    """Upgrade memory.sqlite locally using only existing text and compatible BLOBs."""
    db.executescript("""
    CREATE TABLE IF NOT EXISTS expiry(fact_id INTEGER PRIMARY KEY, until REAL);
    CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(tokens);
    CREATE TABLE IF NOT EXISTS fact_vectors(
      fact_id INTEGER NOT NULL,
      model TEXT NOT NULL,
      dim INTEGER NOT NULL,
      version TEXT NOT NULL,
      embedding BLOB NOT NULL,
      PRIMARY KEY(fact_id, model, dim)
    );
    CREATE TABLE IF NOT EXISTS index_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS index_migrations(name TEXT PRIMARY KEY);
    """)
    if not table_exists(db, "facts"):
        return
    if db.execute("SELECT 1 FROM index_migrations WHERE name='hybrid_memory_v1'").fetchone():
        return
    rows = db.execute(
        "SELECT id, key, scope, value, labels, model, embedding FROM facts ORDER BY id"
    ).fetchall()
    lex = set(lexicon or ())
    for r in rows:
        try:
            for lbl in json.loads(r["labels"] or "[]"):
                if isinstance(lbl, str) and len(lbl.strip()) >= 2:
                    lex.add(lbl.strip().lower())
        except ValueError:
            pass
    models_dims: set[tuple[str, int]] = set()
    vec_rows: list[tuple[int, bytes]] = []
    with db:
        db.execute("DELETE FROM facts_fts")
        for r in rows:
            labels_list = []
            try:
                labels_list = json.loads(r["labels"] or "[]")
            except ValueError:
                pass
            full_text = f"{r['key']} {r['scope']} {r['value']} {' '.join(labels_list)}"
            db.execute(
                "INSERT INTO facts_fts(rowid, tokens) VALUES(?, ?)",
                (r["id"], index_text(full_text, lexicon=lex)),
            )
            blob = r["embedding"]
            if isinstance(blob, (bytes, bytearray)) and len(blob) >= 4 and len(blob) % 4 == 0:
                vector = np.frombuffer(blob, dtype=np.float32)
                norm = np.linalg.norm(vector)
                if not np.isfinite(norm) or norm <= 0:
                    continue
                dim = len(blob) // 4
                ver = text_version(r["key"], r["scope"], r["value"])
                db.execute(
                    "INSERT OR REPLACE INTO fact_vectors(fact_id, model, dim, version, embedding) "
                    "VALUES(?, ?, ?, ?, ?)",
                    (r["id"], r["model"], dim, ver, bytes(blob)),
                )
                models_dims.add((r["model"], dim))
                vec_rows.append((r["id"], bytes(blob)))
        if len(models_dims) == 1:
            active_model, active_dim = next(iter(models_dims))
            set_meta(db, "active_model", active_model)
            set_meta(db, "active_dim", str(active_dim))
            sync_vec_rows(db, "facts_vec", active_dim, vec_rows)
        db.execute("INSERT OR IGNORE INTO index_migrations VALUES('hybrid_memory_v1')")


def turn_index_payload(
    db: sqlite3.Connection, source: str, request: str, reply: str, presentation: str
) -> str:
    """Build combined searchable text for a completed turn (messages + tool outputs + digest entries)."""
    parts: list[str] = []
    if request:
        parts.append(request)
    if reply:
        parts.append(reply)
    for row in db.execute(
        "SELECT role, content, meta FROM web_messages WHERE source=? ORDER BY position",
        (source,),
    ):
        role = row[0]
        content = row[1] or ""
        if role == "tool" and content:
            parts.append(content[:800])
    if presentation and presentation != "{}":
        try:
            pres = json.loads(presentation)
            for entry in pres.get("entries") or []:
                if isinstance(entry, dict):
                    parts.append(f"{entry.get('title', '')} {entry.get('summary', '')}")
        except ValueError:
            pass
    return "\n".join(p for p in parts if p).strip()


def migrate_checkpoints_db(db: sqlite3.Connection, lexicon: set[str] | None = None) -> None:
    """Upgrade checkpoints.sqlite locally with FTS5 history index, vector table, and redaction tables."""
    db.executescript("""
    CREATE VIRTUAL TABLE IF NOT EXISTS web_messages_fts USING fts5(tokens);
    CREATE TABLE IF NOT EXISTS web_turn_vectors(
      seq INTEGER NOT NULL,
      source TEXT NOT NULL,
      model TEXT NOT NULL,
      dim INTEGER NOT NULL,
      version TEXT NOT NULL,
      embedding BLOB NOT NULL,
      PRIMARY KEY(source, model, dim)
    );
    CREATE INDEX IF NOT EXISTS web_turn_vec_seq ON web_turn_vectors(model, dim, seq);
    CREATE TABLE IF NOT EXISTS redacted_turns(
      source TEXT NOT NULL,
      target_type TEXT NOT NULL,
      target_id TEXT NOT NULL,
      version TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL,
      reason_id TEXT NOT NULL DEFAULT '',
      created REAL NOT NULL,
      PRIMARY KEY(source, target_type, target_id)
    );
    CREATE INDEX IF NOT EXISTS redacted_status ON redacted_turns(status, target_type);
    CREATE TABLE IF NOT EXISTS forget_targets(
      task_id TEXT NOT NULL,source TEXT NOT NULL,target_type TEXT NOT NULL,target_id TEXT NOT NULL,version TEXT NOT NULL,
      PRIMARY KEY(task_id,source,target_type,target_id)
    );
    CREATE TABLE IF NOT EXISTS forget_tasks(
      id TEXT PRIMARY KEY,
      fact_key TEXT NOT NULL,
      fact_scope TEXT NOT NULL,
      fact_value TEXT NOT NULL,
      labels TEXT NOT NULL DEFAULT '[]',
      forget_source TEXT NOT NULL,
      status TEXT NOT NULL,
      pending_items TEXT NOT NULL DEFAULT '[]',
      created REAL NOT NULL,
      updated REAL NOT NULL,
      attempts INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS index_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
    """)
    if db.execute("SELECT 1 FROM web_migrations WHERE name='hybrid_history_v1'").fetchone():
        return
    rows = db.execute(
        """SELECT m.id, m.content, m.role, t.presentation
        FROM web_messages m JOIN web_turns t USING(source)
        WHERE t.status='done' ORDER BY m.id"""
    ).fetchall()
    with db:
        db.execute("DELETE FROM web_messages_fts")
        for r in rows:
            body = r["content"] or ""
            if r["presentation"] and r["presentation"] != "{}":
                try:
                    pres = json.loads(r["presentation"])
                    titles = [
                        f"{e.get('title', '')} {e.get('summary', '')}"
                        for e in pres.get("entries") or []
                        if isinstance(e, dict)
                    ]
                    if titles:
                        body = body + " " + " ".join(titles)
                except ValueError:
                    pass
            db.execute(
                "INSERT INTO web_messages_fts(rowid, tokens) VALUES(?, ?)",
                (r["id"], index_text(body, lexicon=lexicon)),
            )
        db.execute("INSERT OR IGNORE INTO web_migrations VALUES('hybrid_history_v1')")


def index_note_in_tx(
    db: sqlite3.Connection, note_id: int, title: str, body: str, lexicon: set[str] | None = None
) -> list[tuple[int, str, str]]:
    """Atomically update notes_fts and note_chunks inside an active transaction. Returns [(chunk_id, text, ver)]."""
    db.execute("DELETE FROM notes_fts WHERE rowid=?", (note_id,))
    db.execute(
        "INSERT INTO notes_fts(rowid, title, body) VALUES(?, ?, ?)",
        (note_id, index_text(title, lexicon=lexicon), index_text(body, lexicon=lexicon)),
    )
    old_chunk_ids = [
        r[0] for r in db.execute("SELECT id FROM note_chunks WHERE note_id=?", (note_id,))
    ]
    if old_chunk_ids:
        db.executemany(
            "DELETE FROM note_chunk_vectors WHERE chunk_id=?", [(i,) for i in old_chunk_ids]
        )
        delete_vec_rows(db, "note_chunks_vec", old_chunk_ids)
        db.execute("DELETE FROM note_chunks WHERE note_id=?", (note_id,))
    chunks = chunk_text(body, size=600, overlap=80)
    created: list[tuple[int, str, str]] = []
    for ch in chunks:
        chunk_body = f"{title}\n{ch.text}" if ch.text else title
        ver = text_version(title, ch.text)
        cur = db.execute(
            "INSERT INTO note_chunks(note_id, chunk_idx, start_off, end_off, content, version) "
            "VALUES(?, ?, ?, ?, ?, ?)",
            (note_id, ch.index, ch.start, ch.end, ch.text, ver),
        )
        created.append((int(cur.lastrowid), chunk_body, ver))
    return created


def migrate_tools_db(db: sqlite3.Connection, lexicon: set[str] | None = None) -> None:
    """Upgrade tools.sqlite locally with BM25F notes_fts and chunk tables (zero network calls)."""
    db.executescript("""
    CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(title, body);
    CREATE TABLE IF NOT EXISTS note_chunks(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      note_id INTEGER NOT NULL,
      chunk_idx INTEGER NOT NULL,
      start_off INTEGER NOT NULL,
      end_off INTEGER NOT NULL,
      content TEXT NOT NULL,
      version TEXT NOT NULL,
      UNIQUE(note_id, chunk_idx)
    );
    CREATE INDEX IF NOT EXISTS note_chunks_note ON note_chunks(note_id);
    CREATE TABLE IF NOT EXISTS note_chunk_vectors(
      chunk_id INTEGER NOT NULL,
      model TEXT NOT NULL,
      dim INTEGER NOT NULL,
      version TEXT NOT NULL,
      embedding BLOB NOT NULL,
      PRIMARY KEY(chunk_id, model, dim)
    );
    CREATE TABLE IF NOT EXISTS index_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS tools_migrations(name TEXT PRIMARY KEY);
    """)
    if db.execute("SELECT 1 FROM tools_migrations WHERE name='hybrid_notes_v1'").fetchone():
        # Self-heal any notes inserted outside note_save (e.g. legacy import or direct SQL) locally.
        missing = db.execute(
            "SELECT id, title, body FROM notes WHERE id NOT IN (SELECT DISTINCT note_id FROM note_chunks)"
        ).fetchall()
        if missing:
            lex = set(lexicon or ())
            with db:
                for r in missing:
                    index_note_in_tx(db, r["id"], r["title"], r["body"], lexicon=lex)
        return
    rows = db.execute("SELECT id, title, body FROM notes ORDER BY id").fetchall()
    lex = set(lexicon or ())
    for r in rows:
        if r["title"] and len(r["title"].strip()) >= 2:
            lex.add(r["title"].strip().lower())
    with db:
        db.execute("DELETE FROM notes_fts")
        db.execute("DELETE FROM note_chunks")
        for r in rows:
            index_note_in_tx(db, r["id"], r["title"], r["body"], lexicon=lex)
        db.execute("INSERT OR IGNORE INTO tools_migrations VALUES('hybrid_notes_v1')")


# ---------------------------------------------------------------------------
# Resumable Background Batch Backfill & Lossless Space Switching
# ---------------------------------------------------------------------------
