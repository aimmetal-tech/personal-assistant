"""Account-scoped configuration and the production memory scheduler."""

import asyncio
import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from assistant.__main__ import SERVICE_ERRORS
from assistant.dreams import Worker
from assistant.settings import UserSettings
from assistant.timeline import exclusive
from web.auth import database

ROOT = Path("/data")
BAILIAN = "https://dashscope.aliyuncs.com/compatible-mode/v1"
ENDPOINTS = {
    "LLM": ["https://api.deepseek.com/anthropic", "https://dashscope.aliyuncs.com/apps/anthropic"],
    "EMBEDDING": [BAILIAN],
    "INTENT": [BAILIAN],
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

    def save(self, settings):
        blob = self.cipher.encrypt(json.dumps({"uid": self.uid, "settings": settings}).encode())
        with self.db:
            self.db.execute("UPDATE users SET settings=? WHERE id=?", (blob, self.uid))


async def sweep(root, db):
    for (uid,) in db.execute(
        "SELECT id FROM users WHERE enabled AND settings IS NOT NULL"
    ).fetchall():
        Path("/tmp/worker.heartbeat").write_text(str(time.time()))
        account = Account(root, db, uid)
        try:
            if not account.root.is_dir() or not account.load().ready:
                continue
            with (
                exclusive(account.root, "memory-worker"),
                closing(Worker(account.root, load=account.load)) as worker,
            ):
                await worker.tick()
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
