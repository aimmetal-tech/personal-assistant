import asyncio
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import time
import webbrowser
from contextlib import (
    asynccontextmanager,
    closing,
    nullcontext,
    suppress,
)
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

import uvicorn
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from assistant import AssistantError
from assistant.agent.graph import assistant
from assistant.conversations.page import PageContext
from assistant.conversations.timeline import Conflict, Timeline, exclusive
from assistant.documents import files
from assistant.inspection import traces as inspector
from assistant.memory.visibility import pending_forget_count
from assistant.models.errors import SERVICE_ERRORS, error_message
from assistant.models.settings import (
    GROUPS,
    read_settings,
    service,
    web_settings,
    write_settings,
)
from assistant.subscriptions import catalog as feeds
from web import profile
from web.accounts import account as account_config
from web.accounts.account import ROOT, Account, AccountRequests
from web.auth.database import database
from web.auth.portal import portal
from web.chat.events import Events
from web.chat.runtime import ChatRuntime
from web.conversations.titles import Titles
from web.documents import routes as documents
from web.inspection import routes as inspection
from web.memory import routes as memory
from web.memory.scheduler import IndexTasks
from web.settings import routes as settings_routes
from web.subscriptions import routes as subscriptions
from web.subscriptions.scheduler import Digests, scheduler

STATIC = Path(__file__).parent / "dist"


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
            account.root if account else account_config.PROFILE,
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
    accounts = AccountRequests()
    runtime_chat = ChatRuntime()
    events = Events()
    titles = Titles(events.publish)
    indexes = IndexTasks(root, events.publish)
    digests = Digests(root, runtime_chat, events.publish)

    def owners():
        if root is None:
            return ["local"]
        with closing(database(root)) as db:
            return [r[0] for r in db.execute("SELECT id FROM users WHERE settings IS NOT NULL")]

    @asynccontextmanager
    async def lifespan(app):
        async with storage(app):
            worker = asyncio.create_task(scheduler(owners, digests.run))
            indexer = asyncio.create_task(indexes.index_loop(owners))
            try:
                yield
            finally:
                tasks = [worker, indexer, *titles.tasks.values(), *indexes.tasks.values()]
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    @asynccontextmanager
    async def storage(app):
        if root is not None:
            with exclusive(root, "web"):
                yield
            return
        with exclusive(account_config.PROFILE, "web"):
            if not read_settings().get("RESETTING"):
                with closing(Timeline(account_config.PROFILE)) as timeline:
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
        directory = account.root if account else account_config.PROFILE

        request.state.uid = uid
        request.state.directory = directory
        request.state.account = account
        lock = runtime_chat.lock(uid, "main")
        config_lock = accounts.config_lock(uid)
        request.state.config_lock = config_lock
        request.state.main_lock = lock
        accounts.active[uid] += 1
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
                    uid in digests.busy
                    or accounts.active[uid] > 1
                    or any(folder == directory for folder, _ in titles.tasks)
                ):
                    raise Conflict("夸夸正在处理请求，请稍后重试")
                bf = indexes.tasks.pop(uid, None)
                if bf and not bf.done():
                    bf.cancel()
                    with suppress(asyncio.CancelledError):
                        await bf
                reset_assistant(directory, account, uuid4().hex, saved)
                events.publish(directory, {"type": "reset"})
                return JSONResponse({})
            if path == "/api/index/status":
                return await memory.status(request)
            if "thread" in request.query_params:
                raise AssistantError("网页已更新，请刷新页面")
            if path == "/api/settings/inspector":
                return await inspection.settings(request)
            if path.startswith("/api/context/traces"):
                return await inspection.traces(request)
            if path == "/api/tavily":
                return await settings_routes.tavily(request)
            if path.startswith("/api/subscriptions"):
                return await subscriptions.manage(request)
            if path.startswith("/api/files"):
                return await documents.files_endpoint(request)
            if path == "/api/events":
                return StreamingResponse(
                    events.events(request, uid, directory),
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
                        return JSONResponse(
                            events.conversations(uid, directory, t, runtime_chat, titles)
                        )
                    if request.method == "POST":
                        new_id = t.create_side()
                        events.publish(directory, {"type": "sync"})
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
                        if runtime_chat.busy(uid, cid) or runtime_chat.lock(uid, cid).locked():
                            raise Conflict("对话正在处理中，请稍后再试")
                        files.remove(directory, cid)
                        inspector.clear(directory, cid)
                        t.delete_side()
                    events.publish(directory, {"type": "sync"})
                    return JSONResponse({})
            if path == "/api/onboarding/greeting":
                async with lock, runtime_chat.slots, config_lock:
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
                "/api/settings/LLM/test",
                "/api/settings/EMBEDDING/test",
                "/api/settings/RERANK/test",
            ):
                return await settings_routes.test_model(request)
            if path in ("/api/profile", "/api/onboarding/complete"):
                async with config_lock:
                    saved = account.load() if account else read_settings()
                    saved.setdefault("WEB_PROFILE", {})
                    runtime = web_settings(saved)
                    if request.method == "GET":
                        return JSONResponse(profile.view(runtime))
                    if path == "/api/onboarding/complete":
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
                return await settings_routes.providers_endpoint(request)
            if request.method == "GET":
                if request.url.path == "/api/settings":
                    return await settings_routes.settings(request)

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
                    result["pending"] = runtime_chat.busy(uid, timeline.cid)
                    result["pending_forgets"] = pending_forget_count(directory)
                    return JSONResponse(result)

                cid = request.query_params.get("conversation_id", "main")
                with closing(Timeline(directory, cid)) as timeline:
                    if not runtime_chat.busy(uid, cid):
                        timeline.recover()
                    return history(timeline)
            if request.url.path == "/api/chat":
                data = await request.json()
                if not isinstance(data, dict):
                    raise AssistantError("请求格式无效")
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
                if (uid, source) in runtime_chat.pending:
                    return JSONResponse({"error": "消息正在处理", "pending": True}, status_code=409)
                cid = data.get("conversation_id", "main")
                if not isinstance(cid, str):
                    raise AssistantError("对话 ID 无效")
                if uid in accounts.changing:
                    raise Conflict("正在切换嵌入模型，请稍后再试")
                lock = runtime_chat.lock(uid, cid)
                sent_at = time.time()
                runtime_chat.pending[uid, source] = cid, None
                events.publish(directory, {"type": "sync", "history": cid})
                try:
                    async with lock, runtime_chat.slots:
                        settings = account.runtime() if account else web_settings(read_settings())
                        with (
                            runtime_chat.writer(directory) if account else nullcontext(),
                            closing(Timeline(directory, cid)) as timeline,
                            inspector.capture(directory, cid, source, account is not None),
                        ):
                            timeline.sent_at = sent_at
                            runtime_chat.pending[uid, source] = cid, timeline
                            timeline.on_activity = lambda phase: events.publish(
                                directory, {"type": "phase", "id": cid, "activity": phase}
                            )
                            timeline.on_activity(timeline.activity)
                            timeline.recover()
                            timeline.on_first = lambda text: titles.schedule(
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
                    del runtime_chat.pending[uid, source]
                    events.publish(directory, {"type": "sync", "history": cid})
            return await settings_routes.settings(request)
        except (json.JSONDecodeError, UnicodeError):
            return JSONResponse({"error": "请求格式无效"}, status_code=400)
        except Conflict as error:
            return JSONResponse({"error": str(error)}, status_code=409)
        except SERVICE_ERRORS as error:
            return JSONResponse({"error": error_message(error)}, status_code=400)

        finally:
            accounts.active[uid] -= 1
            if not accounts.active[uid]:
                del accounts.active[uid]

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

    app.state.digests = digests
    app.state.indexes = indexes
    app.state.chat = runtime_chat
    app.state.events = events
    app.state.titles = titles
    app.state.requests = accounts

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
