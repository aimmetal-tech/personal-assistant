from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert

from assistant.database.session import async_session, lock
from web.auth.do import CodeDO, LoginAttemptDO, SendDO, SessionDO, UserDO


async def ready():
    async with async_session(None) as db:
        await db.scalar(select(UserDO.id).limit(1))


async def identity(digest, now):
    async with async_session(None) as db:
        return (
            await db.execute(
                select(UserDO.id, UserDO.email, UserDO.enabled)
                .join(SessionDO)
                .where(SessionDO.digest == digest, SessionDO.expires > now)
            )
        ).one_or_none()


async def session_active(digest, uid, now):
    async with async_session(None) as db:
        return (
            await db.scalar(
                select(SessionDO.user).where(
                    SessionDO.digest == digest, SessionDO.user == uid, SessionDO.expires > now
                )
            )
            is not None
        )


async def attempts(db, model, email, ip, cutoff):
    # Count and reserve atomically even when there is no matching row yet.
    await db.run_sync(lock, f"{model.__tablename__}:email:{email}")
    await db.run_sync(lock, f"{model.__tablename__}:ip:{ip}")
    await db.execute(delete(model).where(model.created <= cutoff))
    return (
        await db.execute(
            select(
                func.count().filter(model.email == email),
                func.count().filter(model.ip == ip),
                func.max(model.created).filter(model.email == email),
            )
        )
    ).one()


async def sends(db, email, ip, cutoff):
    return await attempts(db, SendDO, email, ip, cutoff)


async def issue_code(db, email, ip, now, digest, expires, tries):
    db.add(SendDO(email=email, ip=ip, created=now))
    await db.execute(delete(CodeDO).where(CodeDO.expires <= now))
    values = {"digest": digest, "expires": expires, "tries": tries}
    await db.execute(
        insert(CodeDO)
        .values(email=email, **values)
        .on_conflict_do_update(index_elements=[CodeDO.email], set_=values)
    )


async def discard_code(db, email, digest):
    await db.execute(delete(CodeDO).where(CodeDO.email == email, CodeDO.digest == digest))


async def try_code(db, email, now):
    return await db.scalar(
        update(CodeDO)
        .where(CodeDO.email == email, CodeDO.expires > now, CodeDO.tries > 0)
        .values(tries=CodeDO.tries - 1)
        .returning(CodeDO.digest)
    )


async def login_attempts(db, email, ip, cutoff):
    return await attempts(db, LoginAttemptDO, email, ip, cutoff)


async def record_login(db, email, ip, now):
    db.add(LoginAttemptDO(email=email, ip=ip, created=now))
    return (
        await db.execute(select(UserDO.id, UserDO.password_hash).where(UserDO.email == email))
    ).one_or_none()


async def set_initial_password(db, email, uid, stored):
    return await db.scalar(
        insert(UserDO)
        .values(id=uid, email=email, password_hash=stored)
        .on_conflict_do_update(
            index_elements=[UserDO.email],
            set_={"password_hash": stored},
            where=UserDO.password_hash.is_(None),
        )
        .returning(UserDO.id)
    )


async def replace_session(db, previous, digest, uid, now, expires):
    await db.execute(
        delete(SessionDO).where((SessionDO.expires <= now) | (SessionDO.digest == previous))
    )
    db.add(SessionDO(digest=digest, user=uid, expires=expires))


async def logout(digest):
    async with async_session(None) as db:
        await db.execute(delete(SessionDO).where(SessionDO.digest == digest))
