import asyncio
import shutil
from contextlib import (
    suppress,
)
from uuid import uuid4

from fastapi import APIRouter, Request

from assistant import AssistantError
from assistant.conversations.timeline import Conflict
from assistant.database import StorageError
from assistant.database.dao import reset_account
from assistant.database.session import exclusive
from assistant.models.settings import (
    GROUPS,
    web_settings,
    write_settings,
)
from web.onboarding import profile
from web.reset.dto import ConfirmResetDTO

router = APIRouter(tags=["reset"])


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
            reset_account(directory)
            if (directory / "files").is_dir():
                shutil.rmtree(directory / "files")
            save(fresh)
    except (OSError, StorageError) as error:
        raise AssistantError("重置未完成，请关闭占用资料的程序并刷新重试") from error


@router.post("/api/assistant/reset", response_model=dict[str, bool])
async def perform(request: Request, body: ConfirmResetDTO):
    saved = request.state.reset_settings
    uid = request.state.uid
    directory = request.state.directory
    account = request.state.account
    titles = request.app.state.titles
    accounts = request.app.state.requests
    indexes = request.app.state.indexes
    events = request.app.state.events
    if (
        uid in request.app.state.digests.busy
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
    if request.state.short_term:
        await request.state.short_term("main").purge(account=True)
    return {}
