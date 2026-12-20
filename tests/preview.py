"""Disposable loopback test harness. Never packaged in the production image."""

import json
import os
import re
import tempfile
from contextvars import ContextVar
from pathlib import Path

import httpx
import uvicorn
from cryptography.fernet import Fernet
from starlette.responses import JSONResponse

from web.auth import portal
from web.server import create_app

PORT = int(os.environ.get("PREVIEW_PORT", "8766"))
LOCAL = f"http://127.0.0.1:{PORT}"
code = ContextVar("preview", default=None)


def mock(req):
    if req.url.host == "challenges.cloudflare.com":
        return httpx.Response(200, json={"success": True, "hostname": "preview.test"})
    assert req.url.host == "api.resend.com"
    message = json.loads(req.content)
    code.set(re.search(r"[0-9]{6}", message["text"])[0])
    return httpx.Response(200)


def serve(root):
    os.environ.update(
        APP_ENCRYPTION_KEY=Fernet.generate_key().decode(),
        TURNSTILE_SITE_KEY="1x00000000000000000000AA",
        TURNSTILE_SECRET_KEY="preview",
        RESEND_FROM="preview@example.com",
        RESEND_API_KEY="preview",
    )
    app = portal(
        root,
        "https://preview.test",
        create_app(None, root=root),
        transport=httpx.MockTransport(mock),
    )

    async def wrapper(scope, receive, send):
        if scope["type"] != "http":
            return await app(scope, receive, send)
        headers = dict(scope["headers"])
        if (
            headers[b"host"] != LOCAL[7:].encode()
            or headers.get(b"origin", LOCAL.encode()) != LOCAL.encode()
        ):
            return await JSONResponse({}, 403)(scope, receive, send)
        headers[b"host"] = b"preview.test"
        if b"origin" in headers:
            headers[b"origin"] = b"https://preview.test"
        scope["headers"] = list(headers.items())
        await app(scope, receive, send)

    # Only the mock delivery route includes the locally generated code.
    for route in app.routes:
        if getattr(route, "path", "") == "/api/auth/{action}":
            original = route.app

            async def capture(scope, receive, send, original=original):
                async def output(msg):
                    if code.get() and msg["type"] == "http.response.start":
                        msg["headers"] = [
                            (k, v) for k, v in msg["headers"] if k != b"content-length"
                        ]
                    elif code.get() and msg["type"] == "http.response.body":
                        msg["body"] = json.dumps({"sent": True, "preview": code.get()}).encode()
                    await send(msg)

                await original(scope, receive, output)

            route.app = capture
    uvicorn.run(wrapper, host="127.0.0.1", port=PORT, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        serve(Path(temp))
