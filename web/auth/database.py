import sqlite3


def database(root):
    db = sqlite3.connect(root / "accounts.sqlite")
    db.executescript("""
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS users(
        id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL,
        settings BLOB, enabled INTEGER NOT NULL DEFAULT 1, password_hash BLOB);
    CREATE TABLE IF NOT EXISTS sessions(
        digest BLOB PRIMARY KEY, user TEXT NOT NULL, expires INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS codes(
        email TEXT PRIMARY KEY, digest BLOB NOT NULL, expires INTEGER NOT NULL, tries INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS sends(email TEXT, ip TEXT, created INTEGER);
    CREATE INDEX IF NOT EXISTS sends_time ON sends(created);
    CREATE TABLE IF NOT EXISTS login_attempts(email TEXT, ip TEXT, created INTEGER);
    CREATE INDEX IF NOT EXISTS login_attempts_time ON login_attempts(created);
    """)
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not any(
            column[1] == "password_hash" for column in db.execute("PRAGMA table_info(users)")
        ):
            db.execute("ALTER TABLE users ADD COLUMN password_hash BLOB")
    return db


def session_active(db, digest, uid):
    return (
        db.execute(
            "SELECT 1 FROM sessions WHERE digest=? AND user=? AND expires>unixepoch()",
            (digest, uid),
        ).fetchone()
        is not None
    )
