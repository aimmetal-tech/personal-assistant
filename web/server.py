"""Serve only the local UI and its same-origin API."""

import asyncio
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import time
import webbrowser
from collections import Counter
from contextlib import (
    ExitStack,
    asynccontextmanager,
    closing,
    contextmanager,
    nullcontext,
    suppress,
)
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4
from weakref import WeakValueDictionary

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from assistant import AssistantError, files
from assistant.graph import assistant
from assistant.inspection import traces as inspector
from assistant.memory.backfill import backfill_account, backfill_status
from assistant.memory.forgetting import resume_forget_tasks
from assistant.memory.visibility import pending_forget_count
from assistant.models.chat import Usage, chat_model
from assistant.models.embeddings import embedding_client
from assistant.models.endpoints import DEFAULT_LLM_PROTOCOL, LLM_PROTOCOLS
from assistant.models.errors import SERVICE_ERRORS, error_message
from assistant.models.rerank import rerank_client, validate_rerank_config
from assistant.models.settings import (
    GROUPS,
    QIANWEN_EMBEDDING_DIM,
    QIANWEN_EMBEDDING_MODEL,
    QIANWEN_EMBEDDING_URL,
    WEB_MODEL_GROUPS,
    is_qianwen_embedding_config,
    read_settings,
    service,
    site_group,
    validate_qianwen_embedding_key,
    validate_qianwen_embedding_url,
    web_settings,
    write_settings,
)
from assistant.network.outbound import chat_http
from assistant.office import preview
from assistant.page import PageContext
from assistant.search import tavily as search
from assistant.subscriptions import catalog as feeds
from assistant.subscriptions import delivery
from assistant.timeline import Conflict, Timeline, exclusive, reader
from web import digests, profile, providers
from web.accounts import ENDPOINTS, ROOT, Account
from web.auth import database, portal

STATIC = Path(__file__).parent / "dist"
PROFILE = Path(".local/profile")


def has_local_memory():
    path = PROFILE / "memory.sqlite"
    if not path.exists():
        return False
    with closing(reader(path)) as db:
        return db.execute("SELECT 1 FROM facts LIMIT 1").fetchone() is not None


def _qianwen_identity():
    import hashlib

    svc = hashlib.sha256(QIANWEN_EMBEDDING_URL.encode()).hexdigest()[:16]
    return f"openai:{svc}:{QIANWEN_EMBEDDING_MODEL}"


def public_settings(account=None):
    raw = account.load() if account else read_settings()
    directory = account.root if account else PROFILE
    saved = web_settings(raw)
    prof = profile.view(saved)
    result = {}
    for group in WEB_MODEL_GROUPS:
        names = GROUPS[group]
        custom = any(name in raw for name in names)
        available = bool(site_group(group))
        source = {"siteAvailable": available, "site": available and not custom} if available else {}
        values = service(group, saved=saved)
        base, key, model = names[:3]
        address = values.get(base, "")
        if address:
            try:
                url = httpx.URL(address)
                if url.userinfo or url.query or url.fragment:
                    address = ""
            except httpx.InvalidURL:
                address = ""
        if group == "EMBEDDING":
            valid_qw = is_qianwen_embedding_config(saved)
            result[group] = {
                "url": QIANWEN_EMBEDDING_URL,
                "keySet": valid_qw,
                "saved": custom,
                **source,
                "model": QIANWEN_EMBEDDING_MODEL,
                "dim": QIANWEN_EMBEDDING_DIM,
                "tested": prof["embeddingTested"],
                "confirmed": prof["embeddingConfirmed"],
                "local": False,
                "backfill": backfill_status(directory, _qianwen_identity(), QIANWEN_EMBEDDING_DIM)
                if directory.exists()
                else {"total": 0, "done": 0, "pending": 0, "ready": True, "domains": {}},
            }
            if account:
                result[group]["urls"] = ENDPOINTS[group]
            continue
        result[group] = {
            "url": "" if source.get("site") else address,
            "keySet": bool(values.get(key)),
            "saved": custom,
            **source,
            "model": values.get(model, ""),
        }
        if group == "LLM":
            result[group]["protocol"] = values.get("LLM_PROTOCOL") or DEFAULT_LLM_PROTOCOL
        if group == "RERANK":
            result[group]["protocol"] = values.get("RERANK_PROTOCOL", "auto") or "auto"
        if account:
            result[group]["urls"] = ENDPOINTS[group]
    return result


async def change_settings(group, data, account=None):
    saved = account.load() if account else read_settings()
    provider = data.get("provider")
    if group == "EMBEDDING":
        previous = service("EMBEDDING", saved=saved)
        if data.get("reset") is True:
            for name in GROUPS["EMBEDDING"]:
                saved.pop(name, None)
            if "BINDINGS" in saved:
                saved["BINDINGS"].pop("EMBEDDING", None)
            if site_group(group) and data.get("confirm") is True:
                saved.setdefault("WEB_PROFILE", {})
                await profile.verify_embedding(web_settings(saved))
            elif isinstance(saved.get("WEB_PROFILE"), dict):
                saved["WEB_PROFILE"].pop("embedding_tested", None)
                saved["WEB_PROFILE"].pop("embedding_confirmed", None)
        else:
            if data.get("local") is True:
                raise AssistantError(
                    "Web 不再支持本地 Ollama，请填写千问北京地域按量 Embedding Key"
                )
            if provider is not None:
                items, bindings = providers.catalog(saved)
                if not isinstance(provider, str) or provider not in items:
                    raise AssistantError("请选择已保存的服务商")
                vals = providers.bound_values(items[provider], "EMBEDDING")
                validate_qianwen_embedding_url(vals["url"])
                secret = validate_qianwen_embedding_key(vals["key"])
                bindings["EMBEDDING"] = provider
            else:
                if "BINDINGS" in saved:
                    saved["BINDINGS"].pop("EMBEDDING", None)
                raw_url = data.get("url", "")
                if raw_url:
                    validate_qianwen_embedding_url(raw_url)
                raw_model = data.get("model", "")
                if raw_model and raw_model.strip() != QIANWEN_EMBEDDING_MODEL:
                    raise AssistantError(f"Web 嵌入模型固定为 {QIANWEN_EMBEDDING_MODEL}")
                raw_key = data.get("key", "")
                if not isinstance(raw_key, str):
                    raise AssistantError("Embedding Key 格式无效")
                if not raw_key.strip() and is_qianwen_embedding_config(previous):
                    secret = previous.get("EMBEDDING_API_KEY", "")
                else:
                    secret = validate_qianwen_embedding_key(raw_key)
            if data.get("confirm") is not True:
                raise AssistantError(
                    "请先确认同意将旧笔记、历史消息、已发布日报与需重建的长期记忆正文发送至千问按量计费"
                )
            for name in GROUPS["EMBEDDING"]:
                saved.pop(name, None)
            saved.update(
                {
                    "EMBEDDING_BASE_URL": QIANWEN_EMBEDDING_URL,
                    "EMBEDDING_API_KEY": secret,
                    "EMBEDDING_MODEL": QIANWEN_EMBEDDING_MODEL,
                }
            )
            await profile.verify_embedding(saved)
        if account:
            account.save(saved)
            return public_settings(account)
        try:
            write_settings(saved)
        except OSError:
            raise AssistantError("无法写入 ~/.personal_assistant/config.json") from None
        return public_settings()

    if provider is not None:
        items, bindings = providers.catalog(saved)
        if not isinstance(provider, str) or provider not in items:
            raise AssistantError("请选择已保存的服务商")
        if "models" in data:
            models = data["models"]
            if (
                not isinstance(models, list)
                or len(models) > 5000
                or not all(isinstance(m, str) and m.strip() for m in models)
            ):
                raise AssistantError("模型列表无效")
            items[provider]["models"] = list(dict.fromkeys(models))
        bindings[group] = provider
        extra = {"protocol": data.get("protocol", "auto")} if group == "RERANK" else {}
        data = {
            **providers.bound_values(items[provider], group),
            "model": data.get("model"),
            **extra,
        }
    elif "BINDINGS" in saved:
        saved["BINDINGS"].pop(group, None)
    previous = service(group, saved=saved)
    names = GROUPS[group]
    for name in names:
        saved.pop(name, None)
    if data.get("reset") is not True:
        base, key, model = names[:3]
        url, secret, value = data.get("url", ""), data.get("key", ""), data.get("model")
        if not isinstance(url, str) or not isinstance(secret, str):
            raise AssistantError("服务地址或密钥格式无效")
        if not isinstance(value, str) or not value.strip():
            raise AssistantError("请填写模型名称")
        value = value.strip()
        if account and provider is None and (url not in ENDPOINTS[group] or data.get("local")):
            raise AssistantError("请选择支持的服务")
        url = url.strip().rstrip("/")
        if not secret and url == previous.get(base, "").rstrip("/"):
            secret = previous.get(key, "")
        if not url or not secret:
            raise AssistantError("请填写服务地址和 API 密钥，更换地址需重新输入密钥")
        saved.update({base: url, key: secret, model: value})
        if group == "LLM":
            proto = data.get("protocol", DEFAULT_LLM_PROTOCOL)
            if not isinstance(proto, str) or proto.strip().lower() not in LLM_PROTOCOLS:
                raise AssistantError("模型接口协议无效")
            saved["LLM_PROTOCOL"] = proto.strip().lower()
            chat_model(settings=saved)
            await profile.verify(saved)
        elif group == "RERANK":
            proto = data.get("protocol", "auto")
            if not isinstance(proto, str):
                raise AssistantError("重排协议格式无效")
            _, _, _, resolved_proto = validate_rerank_config(url, secret, value, proto)
            saved["RERANK_PROTOCOL"] = resolved_proto
    elif group == "LLM" and site_group(group):
        saved.setdefault("WEB_PROFILE", {})
        await profile.verify(web_settings(saved))
    if account:
        account.save(saved)
        return public_settings(account)
    try:
        write_settings(saved)
    except OSError:
        raise AssistantError("无法写入 ~/.personal_assistant/config.json") from None
    return public_settings()


def today():
    return datetime.now(timezone(timedelta(hours=8))).date().isoformat()


async def chat(timeline, source, text, settings, account=None):
    reply = timeline.receipt(source, text)
    if reply is None:
        day = today()
        if not settings.get("LLM_API_KEY"):
            raise AssistantError("请先配置大模型")
        if not profile.view(settings)["embeddingTested"]:
            raise AssistantError("请先在设置中配置并验证千问按量 Embedding Key")
        async with assistant(
            account.root if account else PROFILE,
            settings=settings,
            timeline=timeline,
            allow_migration=True,
        ) as app:
            try:
                reply = await app.turn(text, f"web:{timeline.cid}", day, source=source)
            except Conflict:
                raise
            except SERVICE_ERRORS as error:
                message = error_message(error)
                done = list(
                    dict.fromkeys(
                        f"{t['name']} #{t['id']}"
                        for t in app.trace["tools"]
                        if t["ok"] and "id" in t
                    )
                )
                if done:
                    message += "。已确认写入 " + "、".join(done) + "，请只补未完成的步骤。"
                return JSONResponse({"error": message}, status_code=400)
    seq = timeline.db.execute("SELECT seq FROM web_turns WHERE source=?", (source,)).fetchone()[0]
    pending_cnt = pending_forget_count(timeline.root)
    if source in timeline.revoked():
        msg = (
            "已撤销相关记忆，但部分可疑历史记录待核验，服务恢复后将自动继续，期间助理不会引用。"
            if pending_cnt > 0
            else "已处理遗忘请求。"
        )
        return JSONResponse(
            {
                "reply": msg,
                "seq": seq,
                "forgotten": True,
                "forget_pending": pending_cnt > 0,
            }
        )
    body = {"reply": reply, "seq": seq}
    if pending_cnt > 0:
        body["forget_pending"] = True
    return JSONResponse(body)


def reset_assistant(directory, account, instance, saved):
    # Persist the reset intent before deleting files so interrupted resets can finish on reload.
    save = account.save if account else write_settings
    try:
        with exclusive(directory, "memory-worker"), exclusive(directory, "cli"):
            model_keys = {"PROVIDERS", "BINDINGS"}.union(*GROUPS.values())
            fresh = {key: saved[key] for key in model_keys if key in saved}
            fresh["WEB_INSTANCE"] = instance
            preserved_profile = {}
            prof_view = profile.view(web_settings(saved))
            if prof_view["tested"]:
                preserved_profile["tested"] = saved["WEB_PROFILE"]["tested"]
            if prof_view["embeddingTested"]:
                preserved_profile["embedding_tested"] = saved["WEB_PROFILE"]["embedding_tested"]
                preserved_profile["embedding_confirmed"] = True
            if preserved_profile:
                fresh["WEB_PROFILE"] = preserved_profile
            save({**fresh, "RESETTING": account.uid if account else str(directory.resolve())})
            for name in (
                "checkpoints",
                "memory",
                "dreams",
                "tools",
                "inspector",
                "subscriptions",
                "files",
            ):
                for suffix in ("-wal", "-shm", "-journal", ""):
                    (directory / f"{name}.sqlite{suffix}").unlink(missing_ok=True)
            if (directory / "files").is_dir():
                shutil.rmtree(directory / "files")
            save(fresh)
    except (OSError, sqlite3.Error) as error:
        raise AssistantError("重置未完成，请关闭占用资料的程序并刷新重试") from error


def create_app(host, *, root=None):
    active = Counter()
    locks = WeakValueDictionary()
    config_locks = WeakValueDictionary()
    slots = asyncio.Semaphore(4)
    pending = {}
    changing = set()

    titles = {}
    title_slots = asyncio.Semaphore(4)
    backfills = {}

    listeners = {}

    def publish(directory, event):
        for queue in listeners.get(directory, ()):
            if queue.full():
                # A slow tab can resynchronize from the current snapshot.
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait({"type": "sync", "history": "*"})
            queue.put_nowait(event)

    async def _run_backfill(uid, directory, account_factory):
        try:
            saved = account_factory()
            if not saved or saved.get("RESETTING") or not profile.view(saved)["embeddingTested"]:
                return
            with exclusive(directory, "memory-worker"):
                async with embedding_client(settings=saved) as emb:
                    result = await backfill_account(
                        directory,
                        emb,
                        expected_dim=QIANWEN_EMBEDDING_DIM,
                        should_pause=lambda: account_factory() != saved,
                    )
                    if result["paused"] or account_factory() != saved:
                        return
                    if (
                        pending_forget_count(directory) > 0
                        and saved.get("LLM_API_KEY")
                        and profile.view(saved)["tested"]
                    ):
                        async with chat_http(saved) as http, rerank_client(settings=saved) as rr:
                            usage = Usage(chat_model(settings=saved, http=http))
                            await resume_forget_tasks(
                                directory, client=emb, usage=usage, reranker=rr
                            )
        except (asyncio.CancelledError, *SERVICE_ERRORS, sqlite3.Error, OSError):
            return
        finally:
            publish(
                directory,
                {
                    "type": "index",
                    "backfill": backfill_status(
                        directory, _qianwen_identity(), QIANWEN_EMBEDDING_DIM
                    )
                    if directory.exists()
                    else {"total": 0, "done": 0, "pending": 0, "ready": True, "domains": {}},
                    "pendingForgets": pending_forget_count(directory),
                },
            )

    def schedule_backfill(uid, directory):
        existing = backfills.get(uid)
        if existing and not existing.done():
            return

        def load_current():
            if root is not None:
                with closing(database(root)) as db:
                    return Account(root, db, uid).runtime()
            return web_settings(read_settings())

        task = asyncio.create_task(_run_backfill(uid, directory, load_current))
        backfills[uid] = task

        def cleanup(_):
            if backfills.get(uid) is task:
                backfills.pop(uid, None)

        task.add_done_callback(cleanup)

    async def index_loop():
        while True:
            await asyncio.sleep(30)
            for uid in owners():
                directory = (root / "users" / uid) if root is not None else PROFILE
                if not directory.exists():
                    continue
                if (
                    pending_forget_count(directory) > 0
                    or not backfill_status(directory, _qianwen_identity(), QIANWEN_EMBEDDING_DIM)[
                        "ready"
                    ]
                ):
                    schedule_backfill(uid, directory)

    def conversations(uid, directory, t):
        activities = {}
        for (owner, _), (conversation, running) in pending.items():
            if owner == uid:
                if running is None:
                    activities.setdefault(conversation, "queued")
                else:
                    activities[conversation] = running.activity
        return [
            {
                **dict(row),
                "pending": row["id"] in activities,
                "activity": activities.get(row["id"]),
                "titling": (directory, row["id"]) in titles,
            }
            for row in t.db.execute(
                "SELECT id,title FROM conversations ORDER BY id='main' DESC,updated DESC"
            )
        ]

    async def events(request, uid, directory):
        queue = asyncio.Queue(maxsize=64)
        group = listeners.setdefault(directory, set())
        group.add(queue)
        queue.put_nowait({"type": "sync", "history": "*"})
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), 15)
                except TimeoutError:
                    yield ": heartbeat\n\n"
                    continue
                if (
                    root is not None
                    and not request.state.accounts.execute(
                        "SELECT 1 FROM sessions WHERE digest=? AND user=? AND expires>unixepoch()",
                        (request.state.session, uid),
                    ).fetchone()
                ):
                    return
                if event["type"] == "sync":
                    with closing(Timeline(directory)) as timeline:
                        event = {**event, "rows": conversations(uid, directory, timeline)}
                yield "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
                if event["type"] == "reset":
                    return
        finally:
            group.remove(queue)
            if not group:
                del listeners[directory]

    async def generate(directory, cid, settings, text):
        try:
            async with title_slots:
                title, usage = await profile.conversation_title(settings, text)
        except SERVICE_ERRORS:
            return
        with closing(sqlite3.connect(directory / "checkpoints.sqlite")) as db, db:
            db.execute(
                "INSERT INTO title_usage SELECT id,? FROM conversations WHERE id=?",
                (json.dumps(usage), cid),
            )
            if title:
                db.execute(
                    "UPDATE conversations SET title=?,title_source='model' WHERE id=? AND title_source='fallback'",
                    (title, cid),
                )

    def schedule_title(directory, cid, settings, text):
        key = (directory, cid)
        task = asyncio.create_task(generate(directory, cid, settings, text))
        titles[key] = task

        def done(_):
            titles.pop(key)
            publish(directory, {"type": "sync"})

        task.add_done_callback(done)
        publish(directory, {"type": "sync"})

    writers = {}

    @contextmanager
    def writer(directory):
        # The memory worker probes this lock while any conversation is live.
        if directory not in writers:
            stack = ExitStack()
            stack.enter_context(exclusive(directory, "web"))
            writers[directory] = stack, 0
        stack, count = writers[directory]
        writers[directory] = stack, count + 1
        try:
            if not count:
                with closing(Timeline(directory)) as t:
                    t.recover_all()
            yield
        finally:
            stack, count = writers[directory]
            if count == 1:
                del writers[directory]
                stack.close()
            else:
                writers[directory] = stack, count - 1

    digest_busy = set()

    async def run_digest(uid, cache, manual=False):
        if uid in digest_busy:
            if manual:
                raise Conflict("订阅更新中")
            return False
        with closing(database(root)) if root else nullcontext() as db:
            account = Account(root, db, uid) if root else None
            directory = account.root if account else PROFILE
            saved = account.load() if account else read_settings()
            saved = web_settings(saved)
            info = saved.get("WEB_PROFILE", {})
            if (
                not info.get("subscriptions")
                or not profile.view(saved)["tested"]
                or not profile.embedding_ready(saved)
                or info.get("greeting")
            ):
                return False
            digest_busy.add(uid)
            try:

                def phase(label):
                    publish(directory, {"type": "digest", "activity": label})

                with inspector.capture(directory, "main", None, account is not None):
                    sent = await delivery.process(
                        directory,
                        saved,
                        cache,
                        manual,
                        phase,
                        locks.setdefault((uid, "main"), asyncio.Lock()),
                    )
                if sent:
                    publish(directory, {"type": "sync", "history": "main"})
                return sent
            finally:
                digest_busy.remove(uid)
                publish(directory, {"type": "digest", "activity": None})

    def owners():
        if root is None:
            return ["local"]
        with closing(database(root)) as db:
            return [r[0] for r in db.execute("SELECT id FROM users WHERE settings IS NOT NULL")]

    @asynccontextmanager
    async def lifespan(app):
        async with storage(app):
            worker = asyncio.create_task(digests.scheduler(owners, run_digest))
            indexer = asyncio.create_task(index_loop())
            try:
                yield
            finally:
                tasks = [worker, indexer, *titles.values(), *backfills.values()]
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    @asynccontextmanager
    async def storage(app):
        if root is not None:
            with exclusive(root, "web"):
                yield
            return
        with exclusive(PROFILE, "web"):
            if not read_settings().get("RESETTING"):
                with closing(Timeline(PROFILE)) as timeline:
                    timeline.recover_all()
            yield

    async def index(request):
        return FileResponse(STATIC / "index.html")

    async def api(request: Request):
        if request.headers.get("x-assistant") != "web":
            return JSONResponse({"error": "请从本机页面访问"}, status_code=403)
        account = None
        uid = "local"
        if root is not None:
            uid = request.state.uid
            if request.headers.get("x-account") != uid:
                return JSONResponse({"error": "登录账号已变更，请刷新"}, status_code=401)
            account = Account(root, request.state.accounts, uid)
        directory = account.root if account else PROFILE

        def busy(cid):
            return any(owner == uid and value == cid for (owner, _), (value, _) in pending.items())

        lock = locks.setdefault((uid, "main"), asyncio.Lock())
        config_lock = config_locks.setdefault(uid, asyncio.Lock())
        active[uid] += 1
        try:
            path = request.url.path
            resetting = path == "/api/assistant/reset"
            if resetting:
                data = await request.json()
                if not isinstance(data, dict) or data.get("confirm") is not True:
                    raise AssistantError("请确认重置夸夸")
            saved = account.load() if account else read_settings()
            instance = saved.get("WEB_INSTANCE", "")
            if saved.get("RESETTING"):
                if saved["RESETTING"] != (account.uid if account else str(directory.resolve())):
                    raise AssistantError("请先在原资料目录完成夸夸重置")
                reset_assistant(directory, account, instance, saved)
            if (
                not (path == "/api/profile" and request.method == "GET")
                and request.headers.get("x-kuakua-instance", "") != instance
            ):
                return JSONResponse(
                    {"error": "夸夸已重置，请刷新页面", "reset": True}, status_code=409
                )
            if resetting:
                if (
                    uid in digest_busy
                    or active[uid] > 1
                    or any(folder == directory for folder, _ in titles)
                ):
                    raise Conflict("夸夸正在处理请求，请稍后重试")
                bf = backfills.pop(uid, None)
                if bf and not bf.done():
                    bf.cancel()
                    with suppress(asyncio.CancelledError):
                        await bf
                reset_assistant(directory, account, uuid4().hex, saved)
                publish(directory, {"type": "reset"})
                return JSONResponse({})
            if path == "/api/index/status":
                return JSONResponse(
                    {
                        "backfill": backfill_status(
                            directory, _qianwen_identity(), QIANWEN_EMBEDDING_DIM
                        )
                        if directory.exists()
                        else {"total": 0, "done": 0, "pending": 0, "ready": True, "domains": {}},
                        "pendingForgets": pending_forget_count(directory),
                    }
                )
            if "thread" in request.query_params:
                raise AssistantError("网页已更新，请刷新页面")
            if path == "/api/settings/inspector":
                enabled = None
                if request.method == "PUT":
                    body = await request.json()
                    if not isinstance(body, dict) or type(body.get("enabled")) != bool:
                        raise AssistantError("请选择是否记录上下文")
                    enabled = body["enabled"]
                return JSONResponse({"enabled": inspector.configure(directory, enabled)})
            if path.startswith("/api/context/traces"):
                if request.method == "DELETE":
                    inspector.clear(directory)
                    return JSONResponse({})
                if "trace_id" in request.path_params:
                    result = inspector.detail(
                        directory, request.path_params["trace_id"], account is not None
                    )
                    if not result:
                        return JSONResponse({"error": "记录不存在或已过期"}, status_code=404)
                    return JSONResponse(result)
                before = int(request.query_params.get("before", 2**63 - 1))
                if not 0 < before < 2**63:
                    raise AssistantError("无效游标")
                return JSONResponse(inspector.groups(directory, before))
            if path == "/api/tavily":
                async with config_lock:
                    saved = account.load() if account else read_settings()
                    if request.method == "PUT":
                        data = await request.json()
                        if not isinstance(data, dict) or not isinstance(data.get("key", ""), str):
                            raise AssistantError("Tavily 配置无效")
                        if data.get("enabled") is False:
                            saved["TAVILY_DISABLED"] = "1"
                            saved.pop("TAVILY_API_KEY", None)
                        else:
                            saved.pop("TAVILY_DISABLED", None)
                            candidate = data.get("key", "").strip() or search.key(saved)
                            await search.request(candidate, "usage")
                            if data.get("key", "").strip():
                                saved["TAVILY_API_KEY"] = candidate
                        if account:
                            account.save(saved)
                        else:
                            write_settings(saved)
                    return JSONResponse({"enabled": bool(search.key(saved))})
            if path.startswith("/api/subscriptions"):
                if path.endswith("/digest"):
                    return JSONResponse({"sent": await run_digest(uid, {}, True)})
                if request.method != "GET":
                    data = await request.json()
                    if not isinstance(data, dict):
                        raise AssistantError("请求格式无效")
                with closing(Timeline(directory)) as timeline:
                    if request.method == "POST":
                        source = data.get("source")
                        if not isinstance(source, str):
                            raise AssistantError("请选择信息源")
                        await feeds.subscribe(directory, source)
                    elif request.method == "PATCH":
                        enabled = data.get("enabled")
                        if (
                            type(enabled) != int
                            or enabled not in (-1, 0, 1)
                            or not isinstance(data.get("id"), str)
                        ):
                            raise AssistantError("订阅参数无效")
                        feeds.change(directory, data["id"], enabled)
                    elif request.method == "PUT":
                        async with config_lock:
                            saved = account.load() if account else read_settings()
                            feeds.schedule(
                                directory, data.get("enabled"), data.get("fixed"), data.get("focus")
                            )
                            saved.setdefault("WEB_PROFILE", {})["subscriptions"] = True
                            if account:
                                account.save(saved)
                            else:
                                write_settings(saved)
                    return JSONResponse(delivery.settings(timeline))
            if path.startswith("/api/files"):
                cid = request.query_params.get("conversation_id", "main")
                if request.method == "POST":
                    raw = bytearray()
                    async for part in request.stream():
                        raw.extend(part)
                        if len(raw) > 30 * 1024 * 1024:
                            raise AssistantError("文件不能超过 30 MB")
                    with closing(Timeline(directory, cid)):
                        row = files.store(
                            directory, cid, request.query_params.get("name", ""), bytes(raw)
                        )
                    return JSONResponse(row)
                row = files.get(directory, cid, request.path_params["fid"])
                if path.endswith("/versions"):
                    return JSONResponse(files.versions(directory, row))
                if path.endswith(("/download", "/preview")):
                    if path.endswith("/preview") and row["kind"] != "image":
                        params = request.query_params
                        if row["kind"] == "xlsx" and "sheet" in params:
                            return JSONResponse(
                                await asyncio.to_thread(
                                    preview.grid,
                                    directory,
                                    row,
                                    int(params["sheet"]),
                                    int(params.get("start", "0")),
                                    int(params.get("col", "0")),
                                )
                            )
                        if "page" in params:
                            return Response(
                                await asyncio.to_thread(
                                    preview.render,
                                    directory,
                                    row,
                                    int(params["page"]),
                                    params.get("thumb") == "1",
                                ),
                                media_type="image/jpeg",
                            )
                        return JSONResponse(await asyncio.to_thread(preview.render, directory, row))
                    return FileResponse(
                        files.path(directory, row),
                        filename=row["name"],
                        content_disposition_type="inline"
                        if path.endswith("/preview")
                        else "attachment",
                        headers={"X-Content-Type-Options": "nosniff"},
                    )
                return JSONResponse(row)
            if path == "/api/events":
                return StreamingResponse(
                    events(request, uid, directory),
                    media_type="text/event-stream",
                    headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"},
                )
            if path.startswith("/api/conversations"):
                cid = request.path_params.get("cid", "main")
                if request.method == "PATCH":
                    data = await request.json()
                    title = data.get("title") if isinstance(data, dict) else None
                    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 64:
                        raise AssistantError("请输入 1 到 64 个字符的标题")
                with closing(Timeline(directory, cid)) as t:
                    if request.method == "GET":
                        return JSONResponse(conversations(uid, directory, t))
                    if request.method == "POST":
                        new_id = t.create_side()
                        publish(directory, {"type": "sync"})
                        return JSONResponse({"id": new_id})
                    if cid == "main":
                        raise Conflict("主对话不能删除或重命名")
                    if request.method == "PATCH":
                        with t.db:
                            t.db.execute(
                                "UPDATE conversations SET title=?,title_source='manual' WHERE id=?",
                                (title.strip(), cid),
                            )
                    else:
                        if busy(cid) or locks.setdefault((uid, cid), asyncio.Lock()).locked():
                            raise Conflict("对话正在处理中，请稍后再试")
                        files.remove(directory, cid)
                        inspector.clear(directory, cid)
                        t.delete_side()
                    publish(directory, {"type": "sync"})
                    return JSONResponse({})
            if path == "/api/onboarding/greeting":
                async with lock, slots, config_lock:
                    saved = account.load() if account else read_settings()
                    runtime = web_settings(saved)
                    if not profile.view(runtime)["greeting"]:
                        return JSONResponse(profile.view(runtime))
                    if not profile.view(runtime)["tested"]:
                        raise AssistantError("请先完成识图测试")
                    if not profile.view(runtime)["embeddingTested"]:
                        raise AssistantError("请先配置并验证千问按量 Embedding Key")
                    source = saved["WEB_PROFILE"]["greeting"]
                    with closing(Timeline(directory)) as timeline:
                        if timeline.receipt(source, "") is None:
                            data = await request.json()
                            if not isinstance(data, dict):
                                raise AssistantError("请求格式无效")
                            if data.get("skip") is not True:
                                with inspector.capture(
                                    directory, "main", source, account is not None
                                ):
                                    reply = await profile.onboarding_reply(runtime)
                                name = profile.view(runtime)["fields"]["assistantName"]
                                choices = list(dict.fromkeys([name, "夸夸", "小满", "小舟"]))
                                timeline.add_exchange(
                                    source, today(), "", reply, presentation={"choices": choices}
                                )
                    del saved["WEB_PROFILE"]["greeting"]
                    if account:
                        account.save(saved)
                    else:
                        write_settings(saved)
                    return JSONResponse(profile.view(runtime))
            if path in (
                "/api/profile",
                "/api/settings/LLM/test",
                "/api/settings/EMBEDDING/test",
                "/api/settings/RERANK/test",
                "/api/onboarding/complete",
            ):
                async with (
                    slots if path.endswith("/test") else nullcontext(),
                    config_lock,
                ):
                    saved = account.load() if account else read_settings()
                    saved.setdefault("WEB_PROFILE", {})
                    runtime = web_settings(saved)
                    if request.method == "GET":
                        return JSONResponse(profile.view(runtime))
                    if path == "/api/settings/LLM/test":
                        await profile.test_connection(runtime)
                        saved.setdefault("WEB_PROFILE", {})["tested"] = profile.signature(runtime)
                    elif path == "/api/settings/EMBEDDING/test":
                        if any(owner == uid for owner, _ in pending):
                            raise Conflict("对话处理中，请稍后切换嵌入模型")
                        body = await request.json() if await request.body() else {}
                        if not isinstance(body, dict):
                            raise AssistantError("请求格式无效")
                        if body.get("confirm") is not True:
                            raise AssistantError(
                                "请先确认同意将旧笔记、历史消息、已发布日报与需重建的长期记忆正文发送至千问按量计费"
                            )
                        raw_key = body.get("key", "")
                        if not isinstance(raw_key, str):
                            raise AssistantError("Embedding Key 格式无效")
                        if raw_key.strip():
                            saved.get("BINDINGS", {}).pop("EMBEDDING", None)
                            for key in GROUPS["EMBEDDING"]:
                                saved.pop(key, None)
                            saved.update(
                                EMBEDDING_BASE_URL=QIANWEN_EMBEDDING_URL,
                                EMBEDDING_API_KEY=validate_qianwen_embedding_key(raw_key),
                                EMBEDDING_MODEL=QIANWEN_EMBEDDING_MODEL,
                            )
                            runtime = web_settings(saved)
                        elif not is_qianwen_embedding_config(runtime):
                            raise AssistantError("请填写千问按量 Embedding Key")
                        await profile.verify_embedding(runtime)
                        if account:
                            account.save(saved)
                        else:
                            write_settings(saved)
                        schedule_backfill(uid, directory)
                        return JSONResponse(
                            {
                                "profile": profile.view(runtime),
                                "settings": public_settings(account),
                            }
                        )
                    elif path == "/api/settings/RERANK/test":
                        body = await request.json() if await request.body() else {}
                        if not isinstance(body, dict):
                            raise AssistantError("请求格式无效")
                        test_cfg = (
                            saved.__class__(saved) if isinstance(saved, dict) else dict(saved)
                        )
                        if body.get("provider"):
                            items, _ = providers.catalog(saved)
                            pid = body["provider"]
                            if not isinstance(pid, str) or pid not in items:
                                raise AssistantError("请选择已保存的服务商")
                            vals = providers.bound_values(items[pid], "RERANK")
                            url, key = vals["url"], vals["key"]
                            model_name = body.get("model", "")
                            proto = body.get("protocol", "auto")
                        elif body.get("url") or body.get("model") or body.get("key"):
                            prev = service("RERANK", saved=saved)
                            url = (
                                (body.get("url") or prev.get("RERANK_BASE_URL", ""))
                                .strip()
                                .rstrip("/")
                            )
                            key = (body.get("key") or "").strip()
                            if not key and url == prev.get("RERANK_BASE_URL", "").rstrip("/"):
                                key = prev.get("RERANK_API_KEY", "")
                            model_name = (body.get("model") or prev.get("RERANK_MODEL", "")).strip()
                            proto = body.get("protocol") or prev.get("RERANK_PROTOCOL", "auto")
                        else:
                            prev = service("RERANK", saved=runtime)
                            url = prev.get("RERANK_BASE_URL", "")
                            key = prev.get("RERANK_API_KEY", "")
                            model_name = prev.get("RERANK_MODEL", "")
                            proto = prev.get("RERANK_PROTOCOL", "auto")
                        endpoint, clean_key, clean_model, resolved_proto = validate_rerank_config(
                            url, key, model_name, proto
                        )
                        test_cfg.update(
                            {
                                "RERANK_BASE_URL": endpoint,
                                "RERANK_API_KEY": clean_key,
                                "RERANK_MODEL": clean_model,
                                "RERANK_PROTOCOL": resolved_proto,
                            }
                        )
                        async with rerank_client(settings=test_cfg) as rr:
                            results = await rr.verify()
                        return JSONResponse(
                            {
                                "ok": True,
                                "protocol": resolved_proto,
                                "scores": [round(r.score, 4) for r in results],
                            }
                        )
                    elif path == "/api/onboarding/complete":
                        body = await request.json()
                        profile.complete(runtime)
                        if not saved["WEB_PROFILE"].get("subscriptions"):
                            feeds.schedule(
                                directory,
                                isinstance(body, dict) and body.get("daily") is True,
                                "",
                                "",
                            )
                            saved.setdefault("WEB_PROFILE", {})["subscriptions"] = True
                    else:
                        data = await request.json()
                        if not isinstance(data, dict):
                            raise AssistantError("请求格式无效")
                        profile.update(saved, data)
                    if account:
                        account.save(saved)
                    else:
                        write_settings(saved)
                    return JSONResponse(profile.view(web_settings(saved)))
            if request.url.path.startswith("/api/providers"):
                async with config_lock:
                    saved = account.load() if account else read_settings()
                    if request.method == "GET":
                        return JSONResponse(providers.listing(saved))
                    data = {} if request.method == "DELETE" else await request.json()
                    if not isinstance(data, dict):
                        raise AssistantError("请求格式无效")
                    if request.url.path == "/api/providers/detect":
                        items, _ = providers.catalog(saved)
                        id = data.get("id")
                        if id is not None and (not isinstance(id, str) or id not in items):
                            raise AssistantError("请选择已保存的服务商")
                        item = await providers.validate(data, items.get(id), bool(account))
                        return JSONResponse(await providers.detect(item, bool(account)))
                    old_signature = profile.signature(saved)
                    await providers.update(
                        saved,
                        request.method,
                        request.path_params.get("identifier"),
                        data,
                        bool(account),
                    )
                    if old_signature != profile.signature(saved):
                        await profile.verify(saved)
                    if account:
                        account.save(saved)
                    else:
                        write_settings(saved)
                    return JSONResponse(providers.listing(saved))
            if request.method == "GET":
                if request.url.path == "/api/settings":
                    return JSONResponse(public_settings(account))

                def history(timeline):
                    params = request.query_params
                    cursors = {}
                    for field in ("before", "after", "anchor"):
                        value = params.get(field)
                        if value is not None:
                            if (
                                cursors
                                or not value.isascii()
                                or not value.isdecimal()
                                or len(value) > 19
                                or not 0 < int(value) < 2**63
                            ):
                                raise AssistantError("无效的历史游标")
                            cursors[field] = int(value)
                    result = timeline.history(day=today(), **cursors)
                    refs = {
                        r["source"]: r["id"] for r in inspector.groups(directory, cid=timeline.cid)
                    }
                    if refs:
                        for turn in result["turns"]:
                            src = timeline.db.execute(
                                "SELECT source FROM web_turns WHERE seq=?", (turn["seq"],)
                            ).fetchone()[0]
                            if src in refs and turn["status"] == "done":
                                turn["trace_id"] = refs[src]
                    result["pending"] = busy(timeline.cid)
                    result["pending_forgets"] = pending_forget_count(directory)
                    return JSONResponse(result)

                cid = request.query_params.get("conversation_id", "main")
                with closing(Timeline(directory, cid)) as timeline:
                    if not busy(cid):
                        timeline.recover()
                    return history(timeline)
            data = await request.json()
            if not isinstance(data, dict):
                raise AssistantError("请求格式无效")
            if request.url.path == "/api/chat":
                if "thread" in data:
                    raise AssistantError("网页已更新，请刷新页面")
                ids = data.get("attachments", [])
                if (
                    not isinstance(ids, list)
                    or len(ids) > 5
                    or not all(isinstance(i, str) for i in ids)
                    or len(set(ids)) != len(ids)
                ):
                    raise AssistantError("每次最多上传五个不同附件")
                text = data.get("text")
                if ids and isinstance(text, str) and not text.strip():
                    text = "请查看附件"
                if not isinstance(text, str) or not text.strip():
                    raise AssistantError("请填写消息")
                key = data.get("request_id")
                if not isinstance(key, str):
                    raise AssistantError("缺少请求 ID")
                try:
                    source = "web:" + str(UUID(key))
                except ValueError:
                    raise AssistantError("请求 ID 无效") from None
                if (uid, source) in pending:
                    return JSONResponse({"error": "消息正在处理", "pending": True}, status_code=409)
                cid = data.get("conversation_id", "main")
                if not isinstance(cid, str):
                    raise AssistantError("对话 ID 无效")
                if uid in changing:
                    raise Conflict("正在切换嵌入模型，请稍后再试")
                lock = locks.setdefault((uid, cid), asyncio.Lock())
                sent_at = time.time()
                pending[uid, source] = cid, None
                publish(directory, {"type": "sync", "history": cid})
                try:
                    async with lock, slots:
                        settings = account.runtime() if account else web_settings(read_settings())
                        with (
                            writer(directory) if account else nullcontext(),
                            closing(Timeline(directory, cid)) as timeline,
                            inspector.capture(directory, cid, source, account is not None),
                        ):
                            timeline.sent_at = sent_at
                            pending[uid, source] = cid, timeline
                            timeline.on_activity = lambda phase: publish(
                                directory, {"type": "phase", "id": cid, "activity": phase}
                            )
                            timeline.on_activity(timeline.activity)
                            timeline.recover()
                            timeline.on_first = lambda text: schedule_title(
                                directory, cid, settings, text
                            )
                            if (
                                service("LLM", saved=settings).get("LLM_API_KEY")
                                and not profile.view(settings)["tested"]
                            ):
                                raise AssistantError("请先在设置中完成识图测试")
                            if not profile.view(settings)["embeddingTested"]:
                                raise AssistantError("请先在设置中配置并验证千问按量 Embedding Key")
                            timeline.attachments = [files.get(directory, cid, i) for i in ids]
                            if "page_context" in data:
                                timeline.page_context = PageContext.parse(data["page_context"])
                            opening = None if ids or timeline.quote else timeline.opening()
                            if (
                                "naming" in data
                                and not opening
                                and timeline.receipt(source, text.strip()) is None
                            ):
                                raise Conflict("这条命名邀请已结束，请刷新页面")
                            if opening and timeline.receipt(source, text.strip()) is None:
                                if "naming" in data:
                                    if data["naming"] != opening["seq"]:
                                        raise Conflict("命名邀请已更新，请刷新页面")
                                    name = text.strip()
                                    if len(name) > profile.LIMITS["assistantName"] or "\n" in name:
                                        raise AssistantError("请输入不超过 24 个字符的单行名字")
                                else:
                                    name = await profile.chosen_name(
                                        settings, opening["reply"], text.strip()
                                    )
                                if name:
                                    timeline.set_activity("naming")
                                    reply = await profile.onboarding_reply(
                                        settings, opening=opening["reply"], name=name
                                    )
                                    async with config_lock:
                                        current = account.load() if account else read_settings()
                                        current["WEB_PROFILE"]["fields"]["assistantName"] = name
                                        if account:
                                            account.save(current)
                                        else:
                                            write_settings(current)
                                    seq = timeline.add_exchange(
                                        source, today(), text.strip(), reply
                                    )
                                    return JSONResponse(
                                        {
                                            "reply": reply,
                                            "seq": seq,
                                            "profile": profile.view(web_settings(current)),
                                        }
                                    )
                            return await chat(timeline, source, text.strip(), settings, account)
                finally:
                    del pending[uid, source]
                    publish(directory, {"type": "sync", "history": cid})
            group = request.path_params["group"]
            if account and group == "worker":
                if not isinstance(data.get("enabled"), bool):
                    raise AssistantError("请选择是否启用后台整理")
                with account.db:
                    account.db.execute(
                        "UPDATE users SET enabled=? WHERE id=?", (data["enabled"], uid)
                    )
                return JSONResponse({"enabled": data["enabled"]})
            if group not in WEB_MODEL_GROUPS:
                raise AssistantError("未知服务")
            # Changing embedding space must wait for any facts being written by this turn.
            async with config_lock:
                if group != "EMBEDDING":
                    return JSONResponse(await change_settings(group, data, account))
                if any(owner == uid for owner, _ in pending):
                    raise Conflict("对话处理中，请稍后切换嵌入模型")
                changing.add(uid)
                try:
                    updated = await change_settings(group, data, account)
                    if updated["EMBEDDING"]["tested"]:
                        schedule_backfill(uid, directory)
                    return JSONResponse(updated)
                finally:
                    changing.remove(uid)
        except (json.JSONDecodeError, UnicodeError):
            return JSONResponse({"error": "请求格式无效"}, status_code=400)
        except Conflict as error:
            return JSONResponse({"error": str(error)}, status_code=409)
        except SERVICE_ERRORS as error:
            return JSONResponse({"error": error_message(error)}, status_code=400)

        finally:
            active[uid] -= 1
            if not active[uid]:
                del active[uid]

    app = Starlette(
        lifespan=lifespan,
        routes=[
            Route("/", index),
            Route("/settings", index),
            Mount("/assets", app=StaticFiles(directory=STATIC / "assets", check_dir=False)),
            Route("/api/providers", api, methods=["GET", "POST"]),
            Route("/api/providers/detect", api, methods=["POST"]),
            Route("/api/providers/{identifier}", api, methods=["PUT", "DELETE"]),
            Route("/api/assistant/reset", api, methods=["POST"]),
            Route("/api/profile", api, methods=["GET", "PUT"]),
            Route("/api/settings/LLM/test", api, methods=["POST"]),
            Route("/api/settings/EMBEDDING/test", api, methods=["POST"]),
            Route("/api/settings/RERANK/test", api, methods=["POST"]),
            Route("/api/index/status", api, methods=["GET"]),
            Route("/api/onboarding/greeting", api, methods=["POST"]),
            Route("/api/onboarding/complete", api, methods=["POST"]),
            Route("/api/settings/inspector", api, methods=["GET", "PUT"]),
            Route("/api/context/traces", api, methods=["GET", "DELETE"]),
            Route("/api/context/traces/{trace_id:int}", api),
            Route("/api/settings", api),
            Route("/api/settings/{group}", api, methods=["POST"]),
            Route("/api/conversations", api, methods=["GET", "POST"]),
            Route("/api/conversations/{cid}", api, methods=["PATCH", "DELETE"]),
            Route("/api/tavily", api, methods=["GET", "PUT"]),
            Route("/api/subscriptions", api, methods=["GET", "POST", "PUT", "PATCH"]),
            Route("/api/subscriptions/digest", api, methods=["POST"]),
            Route("/api/files", api, methods=["POST"]),
            Route("/api/files/{fid}", api),
            Route("/api/files/{fid}/download", api),
            Route("/api/files/{fid}/preview", api),
            Route("/api/files/{fid}/versions", api),
            Route("/api/events", api),
            Route("/api/history", api),
            Route("/api/chat", api, methods=["POST"]),
        ],
    )

    async def local_only(request, call_next):
        origin = request.headers.get("origin")
        if request.headers.get("host") != host or (
            origin is not None and origin != "http://" + host
        ):
            return JSONResponse({"error": "不允许跨站访问"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' blob:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        return response

    if root is None:
        app.add_middleware(BaseHTTPMiddleware, dispatch=local_only)
    return app


def main():
    if not (STATIC / "index.html").is_file():
        frontend = STATIC.parents[1] / "frontend"
        pnpm = shutil.which("pnpm")
        if not pnpm or not frontend.is_dir():
            raise SystemExit("缺少网页构建产物，请在源码目录安装 Node.js 24 和 pnpm")
        subprocess.run([pnpm, "install", "--frozen-lockfile"], cwd=frontend, check=True)
        subprocess.run([pnpm, "build"], cwd=frontend, check=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        host = "127.0.0.1:" + str(sock.getsockname()[1])
        url = f"http://{host}/"
        server = uvicorn.Server(
            uvicorn.Config(create_app(host), access_log=False, proxy_headers=False)
        )
        print(f"私人助理  {url}  ·  Ctrl+C 退出", flush=True)
        webbrowser.open(url)
        with suppress(KeyboardInterrupt):
            server.run(sockets=[sock])


def production():
    app = portal(ROOT, os.environ["PUBLIC_ORIGIN"], create_app(None, root=ROOT))
    uvicorn.run(app, host="0.0.0.0", port=8080, access_log=False, proxy_headers=False)
