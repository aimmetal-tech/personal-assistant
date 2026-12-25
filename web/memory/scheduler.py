import asyncio
import sqlite3
from contextlib import (
    closing,
)

from assistant.conversations.timeline import exclusive
from assistant.memory.backfill import backfill_status
from assistant.memory.maintenance import advance_account
from assistant.memory.visibility import pending_forget_count
from assistant.models.errors import SERVICE_ERRORS
from assistant.models.settings import (
    QIANWEN_EMBEDDING_DIM,
    QIANWEN_EMBEDDING_MODEL,
    QIANWEN_EMBEDDING_URL,
    read_settings,
    web_settings,
)
from web.accounts import account as account_config
from web.accounts.account import Account
from web.auth.database import database
from web.onboarding import profile


def _qianwen_identity():
    import hashlib

    svc = hashlib.sha256(QIANWEN_EMBEDDING_URL.encode()).hexdigest()[:16]
    return f"openai:{svc}:{QIANWEN_EMBEDDING_MODEL}"


def embedding_progress(directory):
    if not directory.exists():
        return {"total": 0, "done": 0, "pending": 0, "ready": True, "domains": {}}
    return backfill_status(directory, _qianwen_identity(), QIANWEN_EMBEDDING_DIM)


def index_status(directory):
    return {
        "backfill": embedding_progress(directory),
        "pendingForgets": pending_forget_count(directory),
    }


class IndexTasks:
    def __init__(self, root, publish):
        self.root = root
        self.publish = publish
        self.tasks = {}

    async def _run_backfill(self, uid, directory, account_factory):
        try:
            saved = account_factory()
            if not saved or saved.get("RESETTING") or not profile.view(saved)["embeddingTested"]:
                return
            with exclusive(directory, "memory-worker"):
                await advance_account(
                    directory,
                    saved,
                    account_factory,
                    expected_dim=QIANWEN_EMBEDDING_DIM,
                    can_verify=profile.view(saved)["tested"],
                )
        except (asyncio.CancelledError, *SERVICE_ERRORS, sqlite3.Error, OSError):
            return
        finally:
            self.publish(directory, index_status(directory) | {"type": "index"})

    def schedule(self, uid, directory):
        existing = self.tasks.get(uid)
        if existing and not existing.done():
            return

        def load_current():
            if self.root is not None:
                with closing(database(self.root)) as db:
                    return Account(self.root, db, uid).runtime()
            return web_settings(read_settings())

        task = asyncio.create_task(self._run_backfill(uid, directory, load_current))
        self.tasks[uid] = task

        def cleanup(_):
            if self.tasks.get(uid) is task:
                self.tasks.pop(uid, None)

        task.add_done_callback(cleanup)

    async def index_loop(self, owners):
        while True:
            await asyncio.sleep(30)
            for uid in owners():
                directory = (
                    (self.root / "users" / uid) if self.root is not None else account_config.PROFILE
                )
                if not directory.exists():
                    continue
                if (
                    pending_forget_count(directory) > 0
                    or not embedding_progress(directory)["ready"]
                ):
                    self.schedule(uid, directory)
