import hashlib
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from assistant.retrieval.indexing import migrate_checkpoints_db, table_exists, text_version


def _legacy_topic_keys(text: str) -> set[str]:
    from assistant.retrieval.ranking import terms

    return {
        hashlib.sha256(t.encode()).hexdigest()
        for t in terms(text).split()
        if t not in {"通用", "时间", "默认", "偏好", "习惯", "时长", "常用", "喜欢"}
    }


def migrate_legacy_exclusions(root: Path, cp_db: sqlite3.Connection) -> None:
    """One-time migration of legacy exclusions into redacted_turns so old forgotten facts never resurrect."""
    migrate_checkpoints_db(cp_db)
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
        except ValueError:
            pass
    if not excluded:
        with cp_db:
            cp_db.execute("INSERT OR IGNORE INTO web_migrations VALUES('legacy_exclusions_v1')")
        return
    excl_tags = set(excluded)
    now = time.time()
    inserts: list[tuple] = []

    # Migrate web_turns + attachments + tool messages matching legacy exclusions.
    for row in cp_db.execute(
        "SELECT source, request, reply, attachments, presentation FROM web_turns WHERE status='done'"
    ).fetchall():
        src, req, rep, att, pres = row
        names = []
        try:
            names = [f.get("name", "") for f in json.loads(att or "[]") if isinstance(f, dict)]
        except ValueError:
            pass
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
        except ValueError:
            pass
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
