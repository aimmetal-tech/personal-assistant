"""Opt-in per-profile traces, captured at model dispatch and HTTP send."""

import json
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4

from cryptography.fernet import Fernet

from assistant.inspection import dao
from assistant.inspection.dao import clear, groups

__all__ = [
    "bind_source",
    "capture",
    "clear",
    "configure",
    "current",
    "detail",
    "groups",
    "model_call",
    "record",
    "redact",
    "wire",
]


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


def configure(root, enabled=None):
    return dao.state(root, enabled)[0]


@contextmanager
def capture(root, cid, source, production):
    enabled, epoch = dao.state(root)
    ctx = (root, cid, source or uuid4().hex, epoch, production) if enabled else None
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
    payload = dump(redact(event)).encode()
    if production:
        payload = Fernet(os.environ["APP_ENCRYPTION_KEY"]).encrypt(payload)
    dao.append(root, cid, source, epoch, payload)


def detail(root, identifier, production):
    cipher = Fernet(os.environ["APP_ENCRYPTION_KEY"]) if production else None
    return [
        {"created": created, **json.loads(cipher.decrypt(payload) if cipher else payload)}
        for created, payload in dao.detail(root, identifier)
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
