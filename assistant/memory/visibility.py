import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from assistant.retrieval.indexing import table_exists


def load_redactions(root: Path) -> dict[str, dict[str, set[str] | dict[str, str]]]:
    """Read current persisted redactions (both confirmed 'redacted' and 'pending')."""
    result = {
        "redacted_requests": set(),
        "redacted_turns": set(),
        "pending_turns": set(),
        "redacted_advice": set(),
        "pending_advice": set(),
        "redacted_attachments": set(),
        "pending_attachments": set(),
        "redacted_titles": set(),
        "pending_titles": set(),
        "redacted_objects": {},  # object_id -> set[version]
        "pending_objects": {},
    }
    cp_path = root / "checkpoints.sqlite"
    if not cp_path.exists():
        return result
    with closing(sqlite3.connect(cp_path)) as db:
        if not table_exists(db, "redacted_turns"):
            return result
        rows = db.execute(
            "SELECT source,target_type,target_id,version,status FROM redacted_turns"
        ).fetchall()
        if table_exists(db, "forget_targets"):
            rows.extend(
                db.execute(
                    "SELECT source,target_type,target_id,version,'pending' FROM forget_targets"
                )
            )
        for source, ttype, tid, ver, status in rows:
            if ttype in ("turn", "request"):
                result[f"{status}_turns"].add(source)
                if ttype == "request" and status == "redacted":
                    result["redacted_requests"].add(source)
            elif ttype == "advice":
                result[f"{status}_advice"].add(source)
            elif ttype == "attachment":
                result[f"{status}_attachments"].add(tid)
                result[f"{status}_turns"].add(source)
            elif ttype == "title":
                result[f"{status}_titles"].add(tid)
            elif ttype in ("object", "evidence"):
                result[f"{status}_objects"].setdefault(tid, set()).add(ver)
        if table_exists(db, "web_objects"):
            for source, key, rev in db.execute("SELECT source,object,version FROM web_objects"):
                for status in ("redacted", "pending"):
                    versions = result[f"{status}_objects"].get(key)
                    if versions and (not rev or rev in versions):
                        result[f"{status}_turns"].add(source)
        if table_exists(db, "web_sources"):
            for status in ("redacted", "pending"):
                result[f"{status}_turns"] = dependent_sources(
                    db, result[f"{status}_turns"] | result[f"{status}_advice"]
                )
                blocked = result[f"{status}_turns"]
                if blocked:
                    for src, raw in db.execute(
                        "SELECT source,attachments FROM web_turns WHERE attachments<>'[]'"
                    ):
                        if src in blocked:
                            result[f"{status}_attachments"].update(
                                f["id"] for f in json.loads(raw) if "id" in f
                            )
                    if (root / "files.sqlite").exists():
                        with closing(sqlite3.connect(root / "files.sqlite")) as file_db:
                            result[f"{status}_attachments"].update(
                                fid
                                for fid, src in file_db.execute(
                                    "SELECT id,source FROM files WHERE source<>''"
                                )
                                if src in blocked
                            )
    return result


def pending_forget_count(root: Path) -> int:
    cp_path = root / "checkpoints.sqlite"
    if not cp_path.exists():
        return 0
    with closing(sqlite3.connect(cp_path)) as db:
        if not table_exists(db, "forget_tasks"):
            return 0
        return db.execute("SELECT count(*) FROM forget_tasks WHERE status='pending'").fetchone()[0]


def dependent_sources(cp_db: sqlite3.Connection, seeds: set[str]) -> set[str]:
    affected = set(seeds)
    stack = list(seeds)
    while stack:
        dep = stack.pop()
        for (src,) in cp_db.execute("SELECT source FROM web_sources WHERE dependency=?", (dep,)):
            if src not in affected:
                affected.add(src)
                stack.append(src)
    return affected


def blocked_objects(
    root: Path, db: sqlite3.Connection, table: str, *, pending_only=False
) -> set[int]:

    red = load_redactions(root)
    blocked = set()
    for bucket in ["pending_objects"] if pending_only else ["pending_objects", "redacted_objects"]:
        for key, versions in red[bucket].items():
            if not key.startswith(table + ":"):
                continue
            oid = int(key.split(":")[1])
            row = db.execute(f"SELECT * FROM {table} WHERE id=?", (oid,)).fetchone()
            if (
                row
                and hashlib.sha256(
                    json.dumps(dict(row), sort_keys=True, ensure_ascii=False).encode()
                ).hexdigest()
                in versions
            ):
                blocked.add(oid)
    return blocked
