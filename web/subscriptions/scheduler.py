import asyncio
import logging
import sqlite3
from contextlib import (
    closing,
    nullcontext,
)

from assistant.conversations.timeline import Conflict
from assistant.inspection import traces as inspector
from assistant.models.errors import SERVICE_ERRORS
from assistant.models.settings import (
    read_settings,
    web_settings,
)
from assistant.subscriptions import delivery
from web.accounts import account as account_config
from web.accounts.account import Account
from web.auth.database import database
from web.onboarding import profile


class Digests:
    def __init__(self, root, chat, publish):
        self.root = root
        self.chat = chat
        self.publish = publish
        self.busy = set()

    async def run(self, uid, cache, manual=False):
        if uid in self.busy:
            if manual:
                raise Conflict("订阅更新中")
            return False
        with closing(database(self.root)) if self.root else nullcontext() as db:
            account = Account(self.root, db, uid) if self.root else None
            directory = account.root if account else account_config.PROFILE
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
            self.busy.add(uid)
            try:

                def phase(label):
                    self.publish(directory, {"type": "digest", "activity": label})

                with inspector.capture(directory, "main", None, account is not None):
                    sent = await delivery.process(
                        directory,
                        saved,
                        cache,
                        manual,
                        phase,
                        self.chat.lock(uid, "main"),
                    )
                if sent:
                    self.publish(directory, {"type": "sync", "history": "main"})
                return sent
            finally:
                self.busy.remove(uid)
                self.publish(directory, {"type": "digest", "activity": None})


async def scheduler(accounts, run):
    while True:
        await asyncio.sleep(60)
        cache = {}
        for uid in accounts():
            try:
                await run(uid, cache)
            except (*SERVICE_ERRORS, sqlite3.Error) as error:
                logging.getLogger(__name__).warning("订阅更新失败 %s", type(error).__name__)
