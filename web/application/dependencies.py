from functools import partial

from fastapi import HTTPException, Request

from assistant import AssistantError
from assistant.conversations.short_term import ShortTerm
from assistant.models.settings import read_settings
from web.accounts import account as account_config
from web.accounts.account import Account
from web.reset.reset import reset_assistant


async def prepare_request(request: Request):
    """Release admission counters before SSE starts streaming."""
    state = request.app.state
    account = None
    uid = "local"
    if state.root is not None:
        uid = request.state.uid
        account = Account(state.root, uid)
    directory = account.root if account else account_config.PROFILE
    request.state.uid = uid
    request.state.directory = directory
    request.state.account = account
    request.state.config_lock = state.requests.config_lock(uid)
    request.state.main_lock = state.chat.lock(uid, "main")
    active = state.requests.active
    active[uid] += 1
    try:
        path = request.url.path
        resetting = path == "/api/assistant/reset"
        if resetting:
            data = await request.json()
            if not isinstance(data, dict) or data.get("confirm") is not True:
                raise AssistantError("请确认重置夸夸")
        saved = account.load() if account else read_settings()
        instance = saved.get("WEB_INSTANCE", "")
        request.state.short_term = (
            partial(ShortTerm, *state.short_term, directory, instance=instance)
            if state.short_term
            else None
        )
        if saved.get("RESETTING"):
            if saved["RESETTING"] != (account.uid if account else str(directory.resolve())):
                raise AssistantError("请先在原资料目录完成夸夸重置")
            reset_assistant(directory, account, instance, saved)
        if (
            not (path == "/api/profile" and request.method == "GET")
            and request.headers.get("x-kuakua-instance", "") != instance
        ):
            raise HTTPException(409, {"error": "夸夸已重置，请刷新页面", "reset": True})
        if resetting:
            request.state.reset_settings = saved
        elif path != "/api/index/status" and "thread" in request.query_params:
            raise AssistantError("网页已更新，请刷新页面")
        yield
    finally:
        active[uid] -= 1
        if not active[uid]:
            del active[uid]
