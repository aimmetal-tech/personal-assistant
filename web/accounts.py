"""Account-scoped configuration and the production memory & index scheduler."""

import asyncio
import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from assistant.dreams import Worker
from assistant.memory.backfill import backfill_account
from assistant.memory.forgetting import resume_forget_tasks
from assistant.memory.visibility import pending_forget_count
from assistant.models.chat import Usage, chat_model
from assistant.models.embeddings import embedding_client
from assistant.models.errors import SERVICE_ERRORS
from assistant.models.rerank import rerank_client
from assistant.models.settings import (
    QIANWEN_EMBEDDING_DIM,
    QIANWEN_EMBEDDING_URL,
    UserSettings,
    web_settings,
)
from assistant.network.outbound import chat_http
from assistant.timeline import exclusive
from web.auth import database

ROOT = Path("/data")
ENDPOINTS = {
    "LLM": ["https://api.deepseek.com/anthropic", "https://dashscope.aliyuncs.com/apps/anthropic"],
    "EMBEDDING": [QIANWEN_EMBEDDING_URL],
    "RERANK": [
        "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank",
        "https://api.cohere.com/v2/rerank",
        "https://api.jina.ai/v1/rerank",
    ],
}


class Account:
    def __init__(self, root, db, uid):
        self.root = root / "users" / uid
        self.db = db
        self.uid = uid
        self.cipher = Fernet(os.environ["APP_ENCRYPTION_KEY"])

    def load(self):
        blob, enabled = self.db.execute(
            "SELECT settings,enabled FROM users WHERE id=?", (self.uid,)
        ).fetchone()
        if not blob:
            return UserSettings()
        record = json.loads(self.cipher.decrypt(blob))
        if record["uid"] != self.uid:
            raise InvalidToken()
        return UserSettings(record["settings"], enabled=bool(enabled))

    def runtime(self):
        return web_settings(self.load())

    def save(self, settings):
        blob = self.cipher.encrypt(json.dumps({"uid": self.uid, "settings": settings}).encode())
        with self.db:
            self.db.execute("UPDATE users SET settings=? WHERE id=?", (blob, self.uid))


async def sweep(root, db):
    for (uid,) in db.execute("SELECT id FROM users WHERE settings IS NOT NULL").fetchall():
        Path("/tmp/worker.heartbeat").write_text(str(time.time()))
        account = Account(root, db, uid)
        try:
            if not account.root.is_dir():
                continue
            saved = account.runtime()
            if saved.get("RESETTING"):
                continue
            # Resume background index backfill and pending forget tasks whenever valid embedding/LLM exist.
            from web.profile import embedding_ready, view

            if not embedding_ready(saved) or not view(saved)["tested"]:
                continue
            with exclusive(account.root, "memory-worker"):
                async with embedding_client(settings=saved) as emb:
                    result = await backfill_account(
                        account.root,
                        emb,
                        expected_dim=QIANWEN_EMBEDDING_DIM,
                        should_pause=lambda acc=account, cfg=saved: acc.runtime() != cfg,
                    )
                    if result["paused"] or account.runtime() != saved:
                        continue
                    if pending_forget_count(account.root) > 0 and saved.get("LLM_API_KEY"):
                        async with chat_http(saved) as http, rerank_client(settings=saved) as rr:
                            usage = Usage(chat_model(settings=saved, http=http))
                            await resume_forget_tasks(
                                account.root, client=emb, usage=usage, reranker=rr
                            )
                if saved.ready:
                    with closing(Worker(account.root, load=account.runtime)) as worker:
                        await worker.tick(expected=saved)
        except (*SERVICE_ERRORS, sqlite3.Error, InvalidToken) as exc:
            print("整理失败", uid, type(exc).__name__, flush=True)


async def schedule(root):
    Fernet(os.environ["APP_ENCRYPTION_KEY"])
    root.mkdir(parents=True, exist_ok=True)
    with exclusive(root, "scheduler"), closing(database(root)) as db:
        while True:
            Path("/tmp/worker.heartbeat").write_text(str(time.time()))
            await sweep(root, db)
            await asyncio.sleep(60)


if __name__ == "__main__":
    asyncio.run(schedule(ROOT))
