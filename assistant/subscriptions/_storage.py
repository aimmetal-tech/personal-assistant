"""SQLite operations for one account's subscriptions. No connection spans a model or feed request."""

import json
import sqlite3
from contextlib import closing
from time import time

from assistant import AssistantError


def _connect(root):
    db = sqlite3.connect(root / "subscriptions.sqlite")
    db.row_factory = sqlite3.Row
    return db


def database(root):
    root.mkdir(parents=True, exist_ok=True)
    db = _connect(root)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS feeds(id TEXT PRIMARY KEY,title TEXT,url TEXT,enabled INTEGER,checked REAL DEFAULT 0,error TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS articles(feed TEXT,guid TEXT,title TEXT,link TEXT,summary TEXT,seen REAL,read INTEGER DEFAULT 0,PRIMARY KEY(feed,guid));
    CREATE TABLE IF NOT EXISTS prefs(id INTEGER PRIMARY KEY,enabled INTEGER DEFAULT 1,fixed TEXT DEFAULT '',focus TEXT DEFAULT '',selected INTEGER DEFAULT 0);
    INSERT OR IGNORE INTO prefs(id) VALUES(1);
    CREATE TABLE IF NOT EXISTS reports(day TEXT PRIMARY KEY,status TEXT,usage TEXT,body TEXT);
    """)
    return db


def subscribe(root, key, title, url, items):
    with closing(_connect(root)) as db, db:
        db.execute(
            "INSERT INTO feeds(id,title,url,enabled) VALUES(?,?,?,1) ON CONFLICT(id) DO UPDATE SET enabled=1",
            (key, title, url),
        )
        record(db, key, items)


def record(db, key, items):
    now = time()
    db.executemany(
        "INSERT OR IGNORE INTO articles(feed,guid,title,link,summary,seen) VALUES(?,?,?,?,?,?)",
        [(key, g, *v, now) for g, v in items.items()],
    )
    db.execute("UPDATE feeds SET checked=?,error='' WHERE id=?", (now, key))
    db.execute(
        "DELETE FROM articles WHERE feed=? AND rowid NOT IN (SELECT rowid FROM articles WHERE feed=? ORDER BY seen DESC,rowid LIMIT 300)",
        (key, key),
    )


def list_feeds(root):
    with closing(database(root)) as db:
        return [
            dict(r)
            for r in db.execute("SELECT id,title,enabled,checked,error FROM feeds WHERE enabled>=0")
        ]


def change(root, key, enabled):
    with closing(database(root)) as db, db:
        if not db.execute(
            "UPDATE feeds SET enabled=? WHERE id=? AND enabled>=0", (enabled, key)
        ).rowcount:
            raise AssistantError("订阅不存在")
        if enabled == -1:
            db.execute("DELETE FROM articles WHERE feed=?", (key,))
    return {"id": key, "enabled": enabled}


def schedule(root, enabled, fixed, focus):
    with closing(database(root)) as db, db:
        db.execute("UPDATE prefs SET enabled=?,fixed=?,focus=?", (enabled, fixed, focus))
    return {"enabled": enabled, "fixed": fixed, "focus": focus}


def preferences(root):
    with closing(database(root)) as db:
        return dict(db.execute("SELECT * FROM prefs").fetchone())


def articles(root, key="", unread=True, limit=10):
    with closing(database(root)) as db:
        return [
            dict(r)
            for r in db.execute(
                """SELECT a.rowid AS n,f.title AS source,a.title,a.link,substr(a.summary,1,220) AS summary FROM articles a JOIN feeds f ON f.id=a.feed WHERE f.enabled=1 AND (?='' OR a.feed=?) AND (?=0 OR (a.read=0 AND seen>=?)) ORDER BY seen DESC,a.rowid LIMIT ?""",
                (key, key, unread, time() - 86400, limit),
            )
        ]


def pending_feeds(root):
    with closing(_connect(root)) as db:
        return db.execute(
            "SELECT * FROM feeds WHERE enabled=1 AND checked<?", (time() - 1800,)
        ).fetchall()


def refresh(root, key, items):
    with closing(_connect(root)) as db, db:
        if db.execute("SELECT 1 FROM feeds WHERE id=? AND enabled=1", (key,)).fetchone():
            record(db, key, items)


def refresh_error(root, key, error):
    with closing(_connect(root)) as db, db:
        db.execute("UPDATE feeds SET checked=?,error=? WHERE id=?", (time(), str(error), key))


def reported(root, key):
    with closing(_connect(root)) as db:
        return bool(db.execute("SELECT 1 FROM reports WHERE day=?", (key,)).fetchone())


def reserve(root, key):
    with closing(_connect(root)) as db, db:
        return bool(
            db.execute(
                "INSERT OR IGNORE INTO reports VALUES(?,'running',NULL,NULL)", (key,)
            ).rowcount
        )


def finish_selection(root, key, calls):
    with closing(_connect(root)) as db, db:
        db.execute(
            "UPDATE reports SET status=CASE WHEN (SELECT selected FROM prefs)=1 THEN 'done' ELSE 'failed' END,usage=? WHERE day=?",
            (json.dumps(calls), key),
        )


def save_selection(root, rows):
    with closing(_connect(root)) as db, db:
        if not db.execute("SELECT enabled FROM prefs").fetchone()[0]:
            return []
        db.executemany("INSERT OR IGNORE INTO feeds(id,title,url,enabled) VALUES(?,?,?,1)", rows)
        db.execute("UPDATE prefs SET selected=1")
    return list_feeds(root)


def identities(root, items):
    with closing(_connect(root)) as db:
        return {
            r["n"]: tuple(
                db.execute(
                    "SELECT feed,guid,seen FROM articles WHERE rowid=?", (r["n"],)
                ).fetchone()
            )
            for r in items
        }


def still_current(root, prefs, articles):
    with closing(_connect(root)) as db:
        return prefs == dict(db.execute("SELECT * FROM prefs").fetchone()) and all(
            db.execute(
                "SELECT 1 FROM articles a JOIN feeds f ON f.id=a.feed WHERE a.feed=? AND guid=? AND seen=? AND f.enabled=1",
                identity,
            ).fetchone()
            for identity in articles
        )


def complete(root, key, body, calls, mark_read):
    with closing(_connect(root)) as db, db:
        if mark_read:
            db.executemany(
                "UPDATE articles SET read=1 WHERE feed=? AND guid=? AND seen=?",
                mark_read,
            )
        db.execute(
            "UPDATE reports SET status='done',usage=?,body=? WHERE day=?",
            (json.dumps(calls), body, key),
        )


def fail_if_running(root, key, calls):
    with closing(_connect(root)) as db, db:
        db.execute(
            "UPDATE reports SET status='failed',usage=? WHERE day=? AND status='running'",
            (json.dumps(calls), key),
        )
