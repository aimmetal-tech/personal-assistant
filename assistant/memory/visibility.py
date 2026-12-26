"""Compute citation eligibility from immutable source and object versions."""

import hashlib
import json
from collections import defaultdict
from pathlib import Path

from assistant.database.session import session
from assistant.memory import dao


def version(row):
    return hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def dependent_sources(db, seeds):
    if not seeds:
        return set()
    children = defaultdict(set)
    for source, dep in dao.source_links(db):
        children[dep].add(source)
    affected = set(seeds)
    stack = list(seeds)
    while stack:
        for src in children[stack.pop()]:
            if src not in affected:
                affected.add(src)
                stack.append(src)
    return affected


def empty_visibility():
    return {
        "redacted_requests": set(),
        "redacted_turns": set(),
        "pending_turns": set(),
        "redacted_advice": set(),
        "pending_advice": set(),
        "redacted_attachments": set(),
        "pending_attachments": set(),
        "redacted_titles": set(),
        "pending_titles": set(),
        "redacted_objects": {},
        "pending_objects": {},
    }


def visibility(db):
    result = empty_visibility()
    targets = dao.redactions(db)
    if not targets:
        return result
    for source, ttype, tid, ver, status in targets:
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
    if result["redacted_objects"] or result["pending_objects"]:
        for source, key, rev in dao.object_links(db):
            for status in ("redacted", "pending"):
                versions = result[f"{status}_objects"].get(key)
                if versions and (not rev or rev in versions):
                    result[f"{status}_turns"].add(source)
    for status in ("redacted", "pending"):
        blocked = dependent_sources(db, result[f"{status}_turns"] | result[f"{status}_advice"])
        result[f"{status}_turns"] = blocked
        if blocked:
            for src, raw in dao.attachment_links(db):
                if src in blocked:
                    result[f"{status}_attachments"].update(
                        f["id"] for f in json.loads(raw) if "id" in f
                    )
            result[f"{status}_attachments"].update(
                fid for fid, src, _ in dao.generated_files(db) if src in blocked
            )
    return result


def load_redactions(root: Path) -> dict:
    with session(root) as db:
        return visibility(db)


def pending_forget_count(root: Path) -> int:
    with session(root) as db:
        return dao.pending_count(db)


def blocked_objects(root, db, table, *, pending_only=False):
    red = visibility(db)
    protected = defaultdict(set)
    for bucket in ["pending_objects"] if pending_only else ["pending_objects", "redacted_objects"]:
        for key, versions in red[bucket].items():
            if key.startswith(table + ":"):
                protected[int(key.split(":")[1])].update(versions)
    if not protected:
        return set()
    return {
        row["id"]
        for row in dao.object_rows(db, table, protected)
        if version(row) in protected[row["id"]]
    }
