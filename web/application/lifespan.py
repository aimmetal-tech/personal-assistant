import asyncio
import logging
from contextlib import (
    asynccontextmanager,
    closing,
)
from functools import partial

from assistant.conversations.timeline import Timeline
from assistant.database import StorageError
from assistant.database.engine import pooled_connections
from assistant.database.redis import redis_client
from assistant.database.session import exclusive
from assistant.models.settings import (
    read_settings,
)
from web.accounts import account as account_config
from web.accounts.dao import configured_users
from web.subscriptions.scheduler import scheduler


def owners(root):
    if root is None:
        return ["local"]
    try:
        return configured_users()
    except StorageError as error:
        logging.getLogger(__name__).warning("本轮调度无法读取账号 %s", type(error).__name__)
        return ()


@asynccontextmanager
async def lifespan(app):
    state = app.state
    load_users = partial(owners, state.root)
    async with pooled_connections(), storage(state), redis_client() as cache:
        state.short_term = cache
        worker = asyncio.create_task(scheduler(load_users, state.digests.run))
        indexer = asyncio.create_task(state.indexes.index_loop(load_users))
        try:
            yield
        finally:
            tasks = [worker, indexer, *state.titles.tasks.values(), *state.indexes.tasks.values()]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            state.short_term = None


@asynccontextmanager
async def storage(state):
    root = state.root
    if root is not None:
        with exclusive(root, "web"):
            yield
        return
    with exclusive(account_config.PROFILE, "web"):
        if not read_settings().get("RESETTING"):
            with closing(Timeline(account_config.PROFILE)) as timeline:
                timeline.recover_all()
        yield
