"""Reset the disposable authentication state shared by API tests or a preview server."""

from pathlib import Path

from sqlalchemy import delete, select

from assistant.database.dao import reset_account
from assistant.database.engine import database_url
from assistant.database.session import session
from web.auth.do import CodeDO, LoginAttemptDO, SendDO, SessionDO, UserDO


def clear_accounts():
    if not (database_url().database or "").endswith("_test"):
        raise ValueError("必须使用独立的 *_test 数据库")
    with session(None) as db:
        users = db.scalars(select(UserDO.id)).all()
    for uid in users:
        reset_account(Path("users") / uid)
    with session(None) as db:
        for model in (SessionDO, UserDO, CodeDO, LoginAttemptDO, SendDO):
            db.execute(delete(model))
