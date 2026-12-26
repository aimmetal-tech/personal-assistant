"""Normalize only disposable SQLite copies before loading PostgreSQL."""

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from assistant.retrieval.projections import text_version


def table_exists(db, name):
    return (
        db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
        is not None
    )


def _legacy_topic_keys(text: str) -> set[str]:
    from assistant.retrieval.ranking import terms

    return {
        hashlib.sha256(t.encode()).hexdigest()
        for t in terms(text).split()
        if t not in {"通用", "时间", "默认", "偏好", "习惯", "时长", "常用", "喜欢"}
    }


def migrate_legacy_exclusions(root: Path, cp_db: sqlite3.Connection) -> None:
    """One-time migration of legacy exclusions into redacted_turns so old forgotten facts never resurrect."""
    if cp_db.execute("SELECT 1 FROM web_migrations WHERE name='legacy_exclusions_v1'").fetchone():
        return
    mem_path = root / "memory.sqlite"
    if not mem_path.exists():
        with cp_db:
            cp_db.execute("INSERT OR IGNORE INTO web_migrations VALUES('legacy_exclusions_v1')")
        return
    with closing(sqlite3.connect(mem_path)) as mdb:
        if not table_exists(mdb, "exclusions"):
            with cp_db:
                cp_db.execute("INSERT OR IGNORE INTO web_migrations VALUES('legacy_exclusions_v1')")
            return
        excl_rows = mdb.execute(
            "SELECT id, topics, source, boundary FROM exclusions ORDER BY id"
        ).fetchall()
    if not excl_rows:
        with cp_db:
            cp_db.execute("INSERT OR IGNORE INTO web_migrations VALUES('legacy_exclusions_v1')")
        return

    excluded: dict[str, int] = {}
    for eid, raw_topics, _src, _boundary in excl_rows:
        try:
            for tag in json.loads(raw_topics or "[]"):
                excluded[tag] = max(excluded.get(tag, 0), int(eid))
        except ValueError as exc:
            raise ValueError("旧版会话记录无法解析") from exc
    if not excluded:
        with cp_db:
            cp_db.execute("INSERT OR IGNORE INTO web_migrations VALUES('legacy_exclusions_v1')")
        return
    excl_tags = set(excluded)
    now = 0.0  # Legacy exclusions have no original timestamp. Keep repeated imports identical.
    inserts: list[tuple] = []

    # Migrate web_turns + attachments + tool messages matching legacy exclusions.
    for row in cp_db.execute(
        "SELECT source, request, reply, attachments, presentation FROM web_turns WHERE status='done'"
    ).fetchall():
        src, req, rep, att, pres = row
        names = []
        try:
            names = [f.get("name", "") for f in json.loads(att or "[]") if isinstance(f, dict)]
        except ValueError as exc:
            raise ValueError("旧版会话记录无法解析") from exc
        combined = f"{req or ''} {rep or ''} {pres or ''} {' '.join(names)}"
        if excl_tags & _legacy_topic_keys(combined):
            inserts.append(
                (
                    src,
                    "turn",
                    src,
                    text_version(req or "", rep or ""),
                    "redacted",
                    "legacy_exclusion",
                    now,
                )
            )
    for src, content, meta in cp_db.execute(
        "SELECT source, content, meta FROM web_messages WHERE role='tool' OR meta<>'{}'"
    ).fetchall():
        if excl_tags & _legacy_topic_keys((content or "") + " " + (meta or "")):
            inserts.append(
                (src, "turn", src, text_version(content or ""), "redacted", "legacy_exclusion", now)
            )
    for src, tags, boundary in cp_db.execute(
        "SELECT source, topics, boundary FROM web_advice"
    ).fetchall():
        try:
            if any(excluded.get(t, 0) > int(boundary) for t in json.loads(tags or "[]")):
                inserts.append((src, "advice", src, "", "redacted", "legacy_exclusion", now))
        except ValueError as exc:
            raise ValueError("旧版会话记录无法解析") from exc
    for cid, title in cp_db.execute("SELECT id, title FROM conversations").fetchall():
        if title and (excl_tags & _legacy_topic_keys(title)):
            inserts.append(
                (cid, "title", cid, text_version(title), "redacted", "legacy_exclusion", now)
            )

    # Migrate tools.sqlite objects into versioned redacted_turns(target_type='object') so original
    # tools records stay intact while legacy forgotten versions remain filtered from evidence/live_objects.
    tools_path = root / "tools.sqlite"
    if tools_path.exists():
        with closing(sqlite3.connect(tools_path)) as tdb:
            tdb.row_factory = sqlite3.Row
            for table, cols in (
                ("events", ("title",)),
                ("todos", ("title",)),
                ("notes", ("title", "body")),
            ):
                if not table_exists(tdb, table):
                    continue
                for r in tdb.execute(f"SELECT * FROM {table}"):
                    txt = " ".join(str(r[c]) for c in cols if r[c])
                    if excl_tags & _legacy_topic_keys(txt):
                        ver = hashlib.sha256(
                            json.dumps(dict(r), sort_keys=True, ensure_ascii=False).encode()
                        ).hexdigest()
                        obj_id = f"{table}:{r['id']}"
                        inserts.append(
                            (obj_id, "object", obj_id, ver, "redacted", "legacy_exclusion", now)
                        )

    with cp_db:
        cp_db.executemany(
            "INSERT OR IGNORE INTO redacted_turns(source, target_type, target_id, version, status, reason_id, created) "
            "VALUES(?, ?, ?, ?, ?, ?, ?)",
            inserts,
        )
        cp_db.execute("INSERT OR IGNORE INTO web_migrations VALUES('legacy_exclusions_v1')")


def normalize(root):
    root.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(root / "checkpoints.sqlite")
    try:
        db.row_factory = sqlite3.Row
        db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS conversations(
          id TEXT PRIMARY KEY,title TEXT NOT NULL,title_source TEXT NOT NULL,
          created REAL NOT NULL,updated REAL NOT NULL,revision INTEGER NOT NULL DEFAULT 0,summary TEXT NOT NULL DEFAULT '',
          through_seq INTEGER NOT NULL DEFAULT 0,active TEXT NOT NULL DEFAULT '{}');
        INSERT OR IGNORE INTO conversations(id,title,title_source,created,updated)
          VALUES('main','主对话','fixed',0,0);
        CREATE TABLE IF NOT EXISTS title_usage(conversation TEXT PRIMARY KEY,usage TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS web_turns(
          seq INTEGER PRIMARY KEY AUTOINCREMENT, conversation TEXT NOT NULL DEFAULT 'main', source TEXT UNIQUE NOT NULL, day TEXT NOT NULL,
          request TEXT NOT NULL, reply TEXT, status TEXT NOT NULL, updated REAL NOT NULL,
          operations TEXT NOT NULL DEFAULT '[]');
        CREATE TABLE IF NOT EXISTS web_sources(
          source TEXT NOT NULL, dependency TEXT NOT NULL, PRIMARY KEY(source,dependency));
        CREATE INDEX IF NOT EXISTS web_dependents ON web_sources(dependency);
        CREATE TABLE IF NOT EXISTS web_objects(
          source TEXT NOT NULL, object TEXT NOT NULL, version TEXT NOT NULL,
          PRIMARY KEY(source,object));
        CREATE TABLE IF NOT EXISTS web_stale(source TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS web_advice(
          source TEXT NOT NULL,signature TEXT NOT NULL,topics TEXT NOT NULL,boundary INTEGER NOT NULL,PRIMARY KEY(source,signature));
        CREATE TABLE IF NOT EXISTS web_advice_query(
          source TEXT PRIMARY KEY,model TEXT NOT NULL,vector BLOB NOT NULL);
        """)

        if not any(r[1] == "conversation" for r in db.execute("PRAGMA table_info(web_turns)")):
            db.executescript("""
            BEGIN IMMEDIATE;
            ALTER TABLE web_turns RENAME TO old_turns;
        CREATE TABLE IF NOT EXISTS web_turns(
          seq INTEGER PRIMARY KEY AUTOINCREMENT, conversation TEXT NOT NULL DEFAULT 'main', source TEXT UNIQUE NOT NULL, day TEXT NOT NULL,
          request TEXT NOT NULL, reply TEXT, status TEXT NOT NULL, updated REAL NOT NULL,
          operations TEXT NOT NULL DEFAULT '[]');
            INSERT INTO web_turns SELECT seq,'main',source,day,request,reply,status,updated,operations FROM old_turns;
            DROP TABLE old_turns;
            UPDATE conversations SET (summary,through_seq,active)=(SELECT summary,through_seq,active FROM web_state) WHERE id='main';
            DROP TABLE web_state;
            COMMIT;
            """)
        if not any(r[1] == "sent_at" for r in db.execute("PRAGMA table_info(web_turns)")):
            db.execute("ALTER TABLE web_turns ADD COLUMN sent_at REAL")
        if not any(r[1] == "attachments" for r in db.execute("PRAGMA table_info(web_turns)")):
            db.execute("ALTER TABLE web_turns ADD COLUMN attachments TEXT NOT NULL DEFAULT '[]'")
        if not any(r[1] == "presentation" for r in db.execute("PRAGMA table_info(web_turns)")):
            db.execute("ALTER TABLE web_turns ADD COLUMN presentation TEXT NOT NULL DEFAULT '{}'")
        db.executescript("""
        CREATE INDEX IF NOT EXISTS conversation_seq ON web_turns(conversation,seq);
        CREATE TABLE IF NOT EXISTS web_messages(
          id INTEGER PRIMARY KEY AUTOINCREMENT,source TEXT NOT NULL,position INTEGER NOT NULL,
          role TEXT NOT NULL,content TEXT NOT NULL,meta TEXT NOT NULL DEFAULT '{}',
          UNIQUE(source,position));
        CREATE TRIGGER IF NOT EXISTS mirror_new_turn AFTER INSERT ON web_turns BEGIN
          INSERT INTO web_messages(source,position,role,content)
            SELECT NEW.source,0,'human',NEW.request WHERE NEW.request<>'';
          INSERT INTO web_messages(source,position,role,content)
            SELECT NEW.source,1,'ai',NEW.reply WHERE NEW.status='done' AND NEW.reply IS NOT NULL;
        END;
        CREATE TRIGGER IF NOT EXISTS mirror_final AFTER UPDATE OF status ON web_turns
          WHEN NEW.status='done' AND OLD.status='running' BEGIN
          INSERT INTO web_messages(source,position,role,content)
            SELECT NEW.source,coalesce(max(position),0)+1,'ai',NEW.reply FROM web_messages WHERE source=NEW.source;
        END;
        CREATE TRIGGER IF NOT EXISTS erase_turn AFTER DELETE ON web_turns BEGIN
          DELETE FROM web_messages WHERE source=OLD.source;
        END;
        CREATE TABLE IF NOT EXISTS web_migrations(name TEXT PRIMARY KEY);
        """)
        if not db.execute("SELECT 1 FROM web_migrations WHERE name='messages'").fetchone():
            with db:
                db.execute("""INSERT OR IGNORE INTO web_messages(source,position,role,content)
                SELECT source,0,'human',request FROM web_turns WHERE request<>''""")
                db.execute("""INSERT OR IGNORE INTO web_messages(source,position,role,content)
                SELECT source,1,'ai',reply FROM web_turns WHERE status='done' AND reply IS NOT NULL""")
                db.execute("INSERT OR IGNORE INTO web_migrations VALUES('messages')")
        db.execute("""CREATE TABLE IF NOT EXISTS redacted_turns(
          source TEXT NOT NULL, target_type TEXT NOT NULL, target_id TEXT NOT NULL,
          version TEXT NOT NULL DEFAULT '',status TEXT NOT NULL,reason_id TEXT NOT NULL DEFAULT '',
          created REAL NOT NULL,PRIMARY KEY(source,target_type,target_id))""")
        migrate_legacy_exclusions(root, db)
    finally:
        db.close()
