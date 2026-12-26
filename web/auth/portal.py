"""Production registration, password login, and authenticated application boundary."""

import asyncio
import hashlib
import hmac
import os
import re
import secrets
import time
from dataclasses import dataclass
from uuid import uuid4

import httpx
from cryptography.fernet import Fernet
from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse

from assistant import AssistantError
from assistant.database.session import async_session
from web.auth import dao
from web.auth.dto import (
    AuthConfigDTO,
    LoggedOutDTO,
    LoginDTO,
    RegisterDTO,
    SendCodeDTO,
    SentDTO,
    SessionDTO,
    UserDTO,
)

COOKIE = "__Host-assistant"

MONTH = 30 * 86400
LOGIN_WINDOW = 15 * 60
SALT_BYTES = 16
DUMMY_PASSWORD_HASH = bytes(SALT_BYTES + 32)


def error(message, status=400):
    return JSONResponse({"error": message}, status_code=status)


def digest(token):
    return hashlib.sha256(token.encode()).digest()


def password_hash(password, salt):
    return salt + hashlib.scrypt(
        password, salt=salt, n=2**15, r=8, p=3, maxmem=64 * 1024**2, dklen=32
    )


router = APIRouter(prefix="/api/auth", tags=["auth"])
identity_router = APIRouter(prefix="/api/auth", tags=["auth"])


@dataclass(repr=False)
class AuthSite:
    host: str
    secret: bytes
    site: str
    turnstile: str
    sender: str
    resend: str
    password_workers: asyncio.Semaphore
    transport: httpx.AsyncBaseTransport | None


def install(app: FastAPI, origin, *, transport=None):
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

    app.state.auth = AuthSite(
        host, secret, site, turnstile, sender, resend, password_workers, transport
    )

    app.include_router(router)
    public = {
        "/healthz",
        "/readyz",
        "/api/auth/config",
        "/api/auth/send-code",
        "/api/auth/register",
        "/api/auth/login",
    }

    @app.middleware("http")
    async def secure(request, call_next):
        path = request.url.path
        if request.headers.get("host") != host or request.headers.get("origin", origin) != origin:
            return error("不允许跨站访问", 403)
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and (
            request.headers.get("origin") != origin or request.headers.get("x-assistant") != "web"
        ):
            return error("请从本站访问", 403)
        request.state.session = digest(request.cookies.get(COOKIE, ""))
        if path.startswith("/api/") and path not in public:
            row = await dao.identity(request.state.session, int(time.time()))
            if not row:
                return error("请重新登录", 401)
            request.state.uid, request.state.email, request.state.enabled = row
            if not path.startswith("/api/auth/"):
                if request.headers.get("x-assistant") != "web":
                    return error("请从本机页面访问", 403)
                if request.headers.get("x-account") != request.state.uid:
                    return error("登录账号已变更，请刷新", 401)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response


def code_digest(site, email, code):
    return hmac.digest(site.secret, f"otp:{email}:{code}".encode(), "sha256")


async def send(site, email, token, ip):
    if not 0 < len(token) <= 2048:
        return error("请完成人机验证")
    async with httpx.AsyncClient(transport=site.transport, timeout=12, trust_env=False) as http:
        result = await http.post(
            "https://challenges.cloudflare.com/turnstile/v0/siteverify",
            data={"secret": site.turnstile, "response": token, "remoteip": ip},
        )
        result.raise_for_status()
        check = result.json()
        if not check.get("success") or check.get("hostname") != site.host:
            return error("人机验证失败，请重试")
        now = int(time.time())
        code = f"{secrets.randbelow(1000000):06d}"
        mac = code_digest(site, email, code)
        async with async_session(None) as db:
            count, by_ip, last = await dao.sends(db, email, ip, now - 3600)
            if count >= 5 or by_ip >= 20 or (last and now - last < 60):
                return error("发送过于频繁，请稍后重试", 429)
            await dao.issue_code(db, email, ip, now, mac, now + 300, 5)
        try:
            response = await http.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {site.resend}"},
                json={
                    "from": site.sender,
                    "to": [email],
                    "subject": "私人助理邮箱验证码",
                    "text": f"注册或首次设置密码的验证码为 {code}，5 分钟内有效。请勿转发。",
                },
            )
            response.raise_for_status()
        except httpx.HTTPError:
            async with async_session(None) as db:
                await dao.discard_code(db, email, mac)
            raise
    return SentDTO(sent=True)


async def start_session(db, request, uid, email):
    now = int(time.time())
    token = secrets.token_urlsafe(32)
    await dao.replace_session(db, request.state.session, digest(token), uid, now, now + MONTH)
    response = JSONResponse(SessionDTO(email=email).model_dump())
    response.set_cookie(COOKIE, token, max_age=MONTH, secure=True, httponly=True, samesite="lax")
    return response


def valid_email(value):
    email = value.strip().lower()
    if len(email) > 254 or not re.fullmatch(r"[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}", email):
        raise AssistantError("邮箱格式无效")
    return email


def password_bytes(password, message):
    if not 15 <= len(password) <= 128:
        raise AssistantError(message)
    try:
        return password.encode()
    except UnicodeEncodeError:
        raise AssistantError(message) from None


@router.post("/send-code", response_model=SentDTO)
async def send_code(request: Request, data: SendCodeDTO):
    email = valid_email(data.email)
    ip = request.headers.get("x-real-ip", request.client.host)
    try:
        return await send(request.app.state.auth, email, data.token, ip)
    except (httpx.HTTPError, ValueError):
        return error("验证服务暂时不可用，请稍后重试", 503)


@router.post("/login", response_model=SessionDTO)
async def login(request: Request, data: LoginDTO):
    email = valid_email(data.email)
    ip = request.headers.get("x-real-ip", request.client.host)
    invalid_password = "邮箱或密码错误"
    password = password_bytes(data.password, invalid_password)
    now = int(time.time())
    async with async_session(None) as db:
        by_email, by_ip, _ = await dao.login_attempts(db, email, ip, now - LOGIN_WINDOW)
        if by_email >= 10 or by_ip >= 50:
            return error("登录尝试过于频繁，请稍后重试", 429)
        row = await dao.record_login(db, email, ip, now)
    stored = row[1] if row and row[1] else DUMMY_PASSWORD_HASH
    async with request.app.state.auth.password_workers:
        candidate = await asyncio.to_thread(password_hash, password, stored[:SALT_BYTES])
    if not hmac.compare_digest(candidate, stored) or not row or not row[1]:
        return error(invalid_password)
    async with async_session(None) as db:
        return await start_session(db, request, row[0], email)


@router.post("/register", response_model=SessionDTO)
async def register(request: Request, data: RegisterDTO):
    email = valid_email(data.email)
    password = password_bytes(data.password, "密码须为 15 至 128 个字符")
    code = data.code
    if not re.fullmatch("[0-9]{6}", code):
        return error("请填写六位验证码")
    now = int(time.time())
    async with async_session(None) as db:
        mac = await dao.try_code(db, email, now)
        if not mac or not hmac.compare_digest(
            mac, code_digest(request.app.state.auth, email, code)
        ):
            return error("验证码错误或已过期")
        await dao.discard_code(db, email, mac)
    async with request.app.state.auth.password_workers:
        stored = await asyncio.to_thread(password_hash, password, secrets.token_bytes(SALT_BYTES))
    async with async_session(None) as db:
        uid = await dao.set_initial_password(db, email, uuid4().hex, stored)
        if uid is None:
            return error("此邮箱已设置密码，请直接登录", 409)
        return await start_session(db, request, uid, email)


@router.post("/logout", response_model=LoggedOutDTO)
async def logout(request: Request):
    if request.headers.get("x-account") != request.state.uid:
        return error("登录账号已变更，请刷新", 401)
    await dao.logout(request.state.session)
    response = JSONResponse(LoggedOutDTO(ok=True).model_dump())
    response.delete_cookie(COOKIE, secure=True, httponly=True)
    return response


@identity_router.head("/me", include_in_schema=False)
@identity_router.get("/me", response_model=UserDTO | None)
async def me(request: Request):
    if request.app.state.root is None:
        return None
    return UserDTO(
        email=request.state.email, enabled=bool(request.state.enabled), uid=request.state.uid
    )


@router.head("/config", include_in_schema=False)
@router.get("/config", response_model=AuthConfigDTO)
async def config(request: Request):
    return AuthConfigDTO(siteKey=request.app.state.auth.site)
