"""Open and migrate the shared Web checkpoint store."""

import sqlite3

from assistant.checkpoints.migrations import migrate_legacy_exclusions
from assistant.retrieval.indexing import account_lexicon, migrate_checkpoints_db


def open_checkpoints(root):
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
        migrate_checkpoints_db(db, lexicon=account_lexicon(root))
        migrate_legacy_exclusions(root, db)
        return db
    except BaseException:
        db.close()
        raise
