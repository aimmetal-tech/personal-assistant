"""Account-scoped configuration and the production memory & index scheduler."""

import asyncio
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from assistant.conversations.timeline import exclusive
from assistant.insights.worker import Worker
from assistant.memory.maintenance import advance_account
from assistant.models.errors import SERVICE_ERRORS
from assistant.models.settings import (
    QIANWEN_EMBEDDING_DIM,
)
from web.accounts.account import Account
from web.auth.database import database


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
            from web.onboarding.profile import embedding_ready, view

            if not embedding_ready(saved) or not view(saved)["tested"]:
                continue
            with exclusive(account.root, "memory-worker"):
                if not await advance_account(
                    account.root, saved, account.runtime, expected_dim=QIANWEN_EMBEDDING_DIM
                ):
                    continue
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
