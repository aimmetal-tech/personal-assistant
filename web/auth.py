"""Production registration, password login, and authenticated application boundary."""

import asyncio
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from contextlib import asynccontextmanager, closing
from pathlib import Path
from uuid import uuid4

import httpx
from cryptography.fernet import Fernet
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.routing import Mount, Route

COOKIE = "__Host-assistant"
STATIC = Path(__file__).parent / "dist"
MONTH = 30 * 86400
LOGIN_WINDOW = 15 * 60
SALT_BYTES = 16
DUMMY_PASSWORD_HASH = bytes(SALT_BYTES + 32)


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


def error(message, status=400):
    return JSONResponse({"error": message}, status_code=status)


def digest(token):
    return hashlib.sha256(token.encode()).digest()


def password_hash(password, salt):
    return salt + hashlib.scrypt(
        password, salt=salt, n=2**15, r=8, p=3, maxmem=64 * 1024**2, dklen=32
    )


def portal(root, origin, application, *, transport=None):
    host = httpx.URL(origin).host
    if not host or origin != f"https://{host}":
        raise ValueError("PUBLIC_ORIGIN 必须是 HTTPS 站点根地址，不带末尾斜杠")
    secret = os.environ["APP_ENCRYPTION_KEY"].encode()
    Fernet(secret)
    site = os.environ["TURNSTILE_SITE_KEY"]
    turnstile = os.environ["TURNSTILE_SECRET_KEY"]
    sender = os.environ["RESEND_FROM"]
    resend = os.environ["RESEND_API_KEY"]
    if not all((secret, site, turnstile, sender, resend)):
        raise ValueError("登录服务配置不完整")
    password_workers = asyncio.Semaphore(2)

    @asynccontextmanager
    async def lifespan(app):
        root.mkdir(parents=True, exist_ok=True)
        with closing(database(root)) as db:
            app.state.db = db
            async with application.router.lifespan_context(application):
                yield

    def code_digest(email, code):
        return hmac.digest(secret, f"otp:{email}:{code}".encode(), "sha256")

    async def send(db, email, token, ip):
        if not isinstance(token, str) or not 0 < len(token) <= 2048:
            return error("请完成人机验证")
        async with httpx.AsyncClient(transport=transport, timeout=12, trust_env=False) as http:
            result = await http.post(
                "https://challenges.cloudflare.com/turnstile/v0/siteverify",
                data={"secret": turnstile, "response": token, "remoteip": ip},
            )
            result.raise_for_status()
            check = result.json()
            if not check.get("success") or check.get("hostname") != host:
                return error("人机验证失败，请重试")
            now = int(time.time())
            code = f"{secrets.randbelow(1000000):06d}"
            mac = code_digest(email, code)
            with db:
                db.execute("DELETE FROM sends WHERE created<=?", (now - 3600,))
                db.execute("DELETE FROM codes WHERE expires<=?", (now,))
                count, last = db.execute(
                    "SELECT count(*),max(created) FROM sends WHERE email=?", (email,)
                ).fetchone()
                by_ip = db.execute("SELECT count(*) FROM sends WHERE ip=?", (ip,)).fetchone()[0]
                if count >= 5 or by_ip >= 20 or (last and now - last < 60):
                    return error("发送过于频繁，请稍后重试", 429)
                db.execute("INSERT INTO sends VALUES(?,?,?)", (email, ip, now))
                db.execute("INSERT OR REPLACE INTO codes VALUES(?,?,?,5)", (email, mac, now + 300))
            try:
                response = await http.post(
                    "https://api.resend.com/emails",
                    headers={"Authorization": f"Bearer {resend}"},
                    json={
                        "from": sender,
                        "to": [email],
                        "subject": "私人助理邮箱验证码",
                        "text": f"注册或首次设置密码的验证码为 {code}，5 分钟内有效。请勿转发。",
                    },
                )
                response.raise_for_status()
            except httpx.HTTPError:
                with db:
                    db.execute("DELETE FROM codes WHERE email=? AND digest=?", (email, mac))
                raise
        return JSONResponse({"sent": True})

    def start_session(db, request, uid, email):
        now = int(time.time())
        token = secrets.token_urlsafe(32)
        db.execute(
            "DELETE FROM sessions WHERE expires<=? OR digest=?", (now, request.state.session)
        )
        db.execute("INSERT INTO sessions VALUES(?,?,?)", (digest(token), uid, now + MONTH))
        response = JSONResponse({"email": email})
        response.set_cookie(
            COOKIE, token, max_age=MONTH, secure=True, httponly=True, samesite="lax"
        )
        return response

    async def auth(request):
        db = app.state.db
        action = request.path_params["action"]
        if action == "logout":
            if request.headers.get("x-account") != request.state.uid:
                return error("登录账号已变更，请刷新", 401)
            with db:
                db.execute("DELETE FROM sessions WHERE digest=?", (request.state.session,))
            response = JSONResponse({"ok": True})
            response.delete_cookie(COOKIE, secure=True, httponly=True)
            return response
        try:
            data = await request.json()
        except ValueError:
            return error("请求格式无效")
        if not isinstance(data, dict) or not isinstance(data.get("email"), str):
            return error("请填写邮箱")
        email = data["email"].strip().lower()
        if len(email) > 254 or not re.fullmatch(r"[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}", email):
            return error("邮箱格式无效")
        ip = request.headers.get("x-real-ip", request.client.host)
        if action == "send-code":
            try:
                return await send(db, email, data.get("token"), ip)
            except (httpx.HTTPError, ValueError):
                return error("验证服务暂时不可用，请稍后重试", 503)
        if action not in {"login", "register"}:
            return error("接口不存在", 404)
        invalid_password = "邮箱或密码错误" if action == "login" else "密码须为 15 至 128 个字符"
        password = data.get("password")
        if not isinstance(password, str) or not 15 <= len(password) <= 128:
            return error(invalid_password)
        try:
            password = password.encode()
        except UnicodeEncodeError:
            return error(invalid_password)
        now = int(time.time())
        if action == "login":
            with db:
                db.execute("DELETE FROM login_attempts WHERE created<=?", (now - LOGIN_WINDOW,))
                by_email, by_ip = db.execute(
                    "SELECT count(CASE WHEN email=? THEN 1 END), count(CASE WHEN ip=? THEN 1 END) "
                    "FROM login_attempts",
                    (email, ip),
                ).fetchone()
                if by_email >= 10 or by_ip >= 50:
                    return error("登录尝试过于频繁，请稍后重试", 429)
                db.execute("INSERT INTO login_attempts VALUES(?,?,?)", (email, ip, now))
            row = db.execute(
                "SELECT id,password_hash FROM users WHERE email=?", (email,)
            ).fetchone()
            stored = row[1] if row and row[1] else DUMMY_PASSWORD_HASH
            async with password_workers:
                candidate = await asyncio.to_thread(password_hash, password, stored[:SALT_BYTES])
            if not hmac.compare_digest(candidate, stored) or not row or not row[1]:
                return error(invalid_password)
            with db:
                return start_session(db, request, row[0], email)
        code = data.get("code")
        if not isinstance(code, str) or not re.fullmatch("[0-9]{6}", code):
            return error("请填写六位验证码")
        with db:
            row = db.execute(
                """UPDATE codes SET tries=tries-1 WHERE email=? AND expires>? AND tries>0
                              RETURNING digest""",
                (email, now),
            ).fetchone()
            if not row or not hmac.compare_digest(row[0], code_digest(email, code)):
                return error("验证码错误或已过期")
            db.execute("DELETE FROM codes WHERE email=?", (email,))
            user = db.execute(
                "SELECT id,password_hash FROM users WHERE email=?", (email,)
            ).fetchone()
            if user and user[1] is not None:
                return error("此邮箱已设置密码，请直接登录", 409)
            stored = password_hash(password, secrets.token_bytes(SALT_BYTES))
            if user:
                uid = user[0]
                db.execute("UPDATE users SET password_hash=? WHERE id=?", (stored, uid))
            else:
                uid = uuid4().hex
                db.execute(
                    "INSERT INTO users(id,email,password_hash) VALUES(?,?,?)", (uid, email, stored)
                )
            return start_session(db, request, uid, email)

    async def login(request):
        return FileResponse(STATIC / "index.html")

    async def me(request):
        return JSONResponse(
            {
                "email": request.state.email,
                "enabled": bool(request.state.enabled),
                "uid": request.state.uid,
            }
        )

    async def config(request):
        return JSONResponse({"siteKey": site})

    async def health(request):
        if request.url.path == "/readyz":
            app.state.db.execute("SELECT id FROM users LIMIT 1")
        return JSONResponse({"ok": True})

    app = Starlette(
        lifespan=lifespan,
        routes=[
            Route("/healthz", health),
            Route("/readyz", health),
            Route("/login", login),
            Route("/api/auth/config", config),
            Route("/api/auth/me", me),
            Route("/api/auth/{action}", auth, methods=["POST"]),
            Mount("/", app=application),
        ],
    )
    public = {
        "/login",
        "/healthz",
        "/readyz",
        "/api/auth/config",
        "/api/auth/send-code",
        "/api/auth/register",
        "/api/auth/login",
    }

    async def secure(request, call_next):
        path = request.url.path
        if request.headers.get("host") != host or request.headers.get("origin", origin) != origin:
            return error("不允许跨站访问", 403)
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and (
            request.headers.get("origin") != origin or request.headers.get("x-assistant") != "web"
        ):
            return error("请从本站访问", 403)
        request.state.session = digest(request.cookies.get(COOKIE, ""))
        if path not in public and not path.startswith("/assets/"):
            row = app.state.db.execute(
                """SELECT id,email,enabled FROM users JOIN sessions ON users.id=sessions.user
                WHERE digest=? AND expires>?""",
                (request.state.session, int(time.time())),
            ).fetchone()
            if not row:
                return (
                    RedirectResponse(
                        "/login?next=settings" if path == "/settings" else "/login",
                        headers={"Cache-Control": "no-store"},
                    )
                    if path in ("/", "/settings")
                    else error("请重新登录", 401)
                )
            request.state.uid, request.state.email, request.state.enabled = row
            request.state.accounts = app.state.db
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; "
            "style-src 'self' 'unsafe-inline'; script-src 'self' https://challenges.cloudflare.com; frame-src https://challenges.cloudflare.com"
        )
        return response

    app.add_middleware(BaseHTTPMiddleware, dispatch=secure)
    return app
