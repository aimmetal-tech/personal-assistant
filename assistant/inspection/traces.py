"""Opt-in per-profile traces, captured at model dispatch and HTTP send."""

import json
import os
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from contextvars import ContextVar
from uuid import uuid4

from cryptography.fernet import Fernet


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


current = ContextVar("inspection", default=None)
pending = ContextVar("model_call", default=None)
SECRET = re.compile(
    r"(?i)(?:authorization|cookie|[a-z0-9_-]*(?:api[_-]?key|password|token|secret|access[_-]?key|signature)|operation_id)"
)
INLINE = re.compile(
    r"""(?i)(?:bearer\s+|(?:authorization|cookie|api[_-]?key|access[_-]?key|password|token|secret|signature|operation_id)["']?\s*[:=]\s*["']?|(?:sk|tvly)-(?=[\w-]{10}))[^\"'\n&,}]+"""
)


def redact(value):
    if isinstance(value, str):
        if value.lstrip().startswith(("{", "[", '"')):
            try:
                parsed = json.loads(value)
            except json.JSONDecodeError:
                return INLINE.sub("[已隐藏]", value)
            clean = redact(parsed)
            return value if clean == parsed else dump(clean)
        return INLINE.sub("[已隐藏]", value)
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, dict):
        if value.get("type") in (
            "image",
            "image_url",
            "input_image",
            "base64",
            "thinking",
            "redacted_thinking",
            "reasoning",
        ):
            return {"type": value["type"], "omitted": True}
        return {k: ("[已隐藏]" if SECRET.fullmatch(k) else redact(v)) for k, v in value.items()}
    return value


def database(root):
    root.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(root / "inspector.sqlite")
    db.row_factory = sqlite3.Row
    db.executescript("""
    CREATE TABLE IF NOT EXISTS control(enabled INTEGER,epoch INTEGER);
    INSERT INTO control SELECT 0,0 WHERE NOT EXISTS(SELECT 1 FROM control);
    CREATE TABLE IF NOT EXISTS traces(id INTEGER PRIMARY KEY AUTOINCREMENT,source TEXT,cid TEXT,created REAL,payload BLOB);
    CREATE INDEX IF NOT EXISTS trace_group ON traces(source,id);
    """)
    with db:
        db.execute("DELETE FROM traces WHERE created<?", (time.time() - 7 * 86400,))
    return db


def clear(root, cid=None):
    if not (root / "inspector.sqlite").exists():
        return
    with closing(database(root)) as db, db:
        db.execute("UPDATE control SET epoch=epoch+1")
        db.execute("DELETE FROM traces WHERE ? IS NULL OR cid=?", (cid, cid))


def configure(root, enabled=None):
    if enabled is None and not (root / "inspector.sqlite").exists():
        return False
    with closing(database(root)) as db, db:
        if enabled is not None:
            db.execute("UPDATE control SET enabled=?,epoch=epoch+1", (enabled,))
        return bool(db.execute("SELECT enabled FROM control").fetchone()[0])


@contextmanager
def capture(root, cid, source, production):
    ctx = None
    if (root / "inspector.sqlite").exists():
        with closing(database(root)) as db:
            enabled, epoch = db.execute("SELECT * FROM control").fetchone()
            if enabled:
                ctx = (root, cid, source or uuid4().hex, epoch, production)
    token = current.set(ctx)
    try:
        yield
    finally:
        current.reset(token)


def bind_source(source):
    ctx = current.get()
    if ctx:
        root, cid, _, epoch, production = ctx
        current.set((root, cid, source, epoch, production))


def record(event):
    context = current.get()
    if not context:
        return
    root, cid, source, epoch, production = context
    if not (root / "inspector.sqlite").exists():
        return
    payload = dump(redact(event)).encode()
    if production:
        payload = Fernet(os.environ["APP_ENCRYPTION_KEY"]).encrypt(payload)
    with closing(database(root)) as db, db:
        db.execute(
            "INSERT INTO traces(source,cid,created,payload) SELECT ?,?,?,? FROM control WHERE enabled AND epoch=?",
            (source, cid, time.time(), payload, epoch),
        )
        db.execute(
            "DELETE FROM traces WHERE source NOT IN (SELECT source FROM traces GROUP BY source ORDER BY max(id) DESC LIMIT 100)"
        )


def groups(root, before=2**63 - 1, cid=None):
    if not (root / "inspector.sqlite").exists():
        return []
    with closing(database(root)) as db:
        return [
            dict(r)
            for r in db.execute(
                "SELECT min(id) id,source,cid,min(created) created,count(*) events FROM traces WHERE (? IS NULL OR cid=?) GROUP BY source HAVING min(id)<? ORDER BY min(id) DESC LIMIT 100",
                (cid, cid, before),
            )
        ]


def detail(root, identifier, production):
    with closing(database(root)) as db:
        rows = db.execute(
            "SELECT created,payload FROM traces WHERE source=(SELECT source FROM traces WHERE id=?) ORDER BY id",
            (identifier,),
        )
        cipher = Fernet(os.environ["APP_ENCRYPTION_KEY"]) if production else None
        return [
            {"created": r[0], **json.loads(cipher.decrypt(r[1]) if cipher else r[1])} for r in rows
        ]


async def wire(request):
    call = pending.get()
    if call is not None:
        data = json.loads(await request.aread())
        call["requests"].append(
            redact(
                {
                    k: data[k]
                    for k in (
                        "model",
                        "system",
                        "instructions",
                        "messages",
                        "input",
                        "tools",
                        "tool_choice",
                        "max_tokens",
                        "max_output_tokens",
                        "stream",
                    )
                    if k in data
                }
            )
        )


@contextmanager
def model_call(stage, messages, tools):
    if not current.get():
        yield None
        return
    event = {
        "stage": stage,
        "requests": [],
        "messages": [
            {
                "role": m.type,
                "content": m.content,
                "tool_calls": m.tool_calls if m.type == "ai" else [],
                "tool_call_id": m.tool_call_id if m.type == "tool" else None,
            }
            for m in messages
        ],
        "tools": tools,
    }
    token = pending.set(event)
    try:
        yield event
    finally:
        pending.reset(token)
        record(event)
