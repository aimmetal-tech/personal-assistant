import asyncio
import json
import os
from collections import Counter
from pathlib import Path
from weakref import WeakValueDictionary

from cryptography.fernet import Fernet, InvalidToken

from assistant.models.settings import (
    QIANWEN_EMBEDDING_URL,
    UserSettings,
    web_settings,
)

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

    def enable_worker(self, enabled):
        with self.db:
            self.db.execute("UPDATE users SET enabled=? WHERE id=?", (enabled, self.uid))

    def runtime(self):
        return web_settings(self.load())

    def save(self, settings):
        blob = self.cipher.encrypt(json.dumps({"uid": self.uid, "settings": settings}).encode())
        with self.db:
            self.db.execute("UPDATE users SET settings=? WHERE id=?", (blob, self.uid))


class AccountRequests:
    def __init__(self):
        self._locks = WeakValueDictionary()
        self.active = Counter()
        self.changing = set()

    def config_lock(self, uid):
        return self._locks.setdefault(uid, asyncio.Lock())


PROFILE = Path(".local/profile")


def configured_users(db):
    return [
        uid for (uid,) in db.execute("SELECT id FROM users WHERE settings IS NOT NULL").fetchall()
    ]
