from sqlalchemy import select, update

from assistant.database.session import session
from web.auth.do import UserDO


def configured_users():
    with session(None) as db:
        return db.scalars(select(UserDO.id).where(UserDO.settings.is_not(None))).all()


def read_settings(uid):
    with session(None) as db:
        return db.execute(select(UserDO.settings, UserDO.enabled).where(UserDO.id == uid)).one()


def set_enabled(uid, enabled):
    with session(None) as db:
        db.execute(update(UserDO).where(UserDO.id == uid).values(enabled=int(enabled)))


def save_settings(uid, blob):
    with session(None) as db:
        db.execute(update(UserDO).where(UserDO.id == uid).values(settings=blob))
