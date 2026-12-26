import asyncio
from contextlib import (
    asynccontextmanager,
    closing,
)
from functools import partial

from assistant.conversations.timeline import Timeline, exclusive
from assistant.models.settings import (
    read_settings,
)
from web.accounts import account as account_config
from web.accounts.account import configured_users
from web.auth.database import database
from web.subscriptions.scheduler import scheduler


def owners(root):
    if root is None:
        return ["local"]
    with closing(database(root)) as db:
        return configured_users(db)


@asynccontextmanager
async def lifespan(app):
    state = app.state
    load_users = partial(owners, state.root)
    async with storage(state):
        worker = asyncio.create_task(scheduler(load_users, state.digests.run))
        indexer = asyncio.create_task(state.indexes.index_loop(load_users))
        try:
            yield
        finally:
            tasks = [worker, indexer, *state.titles.tasks.values(), *state.indexes.tasks.values()]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


@asynccontextmanager
async def storage(state):
    root = state.root
    if root is not None:
        with exclusive(root, "web"), closing(database(root)) as db:
            state.db = db
            yield
        return
    with exclusive(account_config.PROFILE, "web"):
        if not read_settings().get("RESETTING"):
            with closing(Timeline(account_config.PROFILE)) as timeline:
                timeline.recover_all()
        yield
