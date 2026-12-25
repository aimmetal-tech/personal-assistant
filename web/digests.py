"""Run the Web scheduler across accounts."""

import asyncio
import logging
import sqlite3

from assistant.models.errors import SERVICE_ERRORS


async def scheduler(accounts, run):
    while True:
        await asyncio.sleep(60)
        cache = {}
        for uid in accounts():
            try:
                await run(uid, cache)
            except (*SERVICE_ERRORS, sqlite3.Error) as error:
                logging.getLogger(__name__).warning("订阅更新失败 %s", type(error).__name__)
