from sqlalchemy import delete, func, select

from assistant.database.base import values
from assistant.database.session import lock, next_id, session
from assistant.documents.do import FileDO


def metadata(row):
    result = values(row)
    del result["row_id"]
    return result


def find(root, cid, fid):
    with session(root) as db:
        row = db.scalar(select(FileDO).where(FileDO.id == fid, FileDO.cid == cid))
        return metadata(row) if row else None


def add(db, data):
    lock(db, "files:" + data["cid"])
    latest = db.scalar(
        select(func.max(FileDO.version)).where(
            FileDO.cid == data["cid"], FileDO.family == data["family"]
        )
    )
    row = FileDO(**data, version=(latest or 0) + 1, row_id=next_id(db, "files"))
    db.add(row)
    return metadata(row)


def versions(root, cid, family):
    with session(root) as db:
        return [
            metadata(r)
            for r in db.scalars(
                select(FileDO)
                .where(FileDO.cid == cid, FileDO.family == family)
                .order_by(FileDO.version.desc())
            )
        ]


def output_query(cid):
    return select(FileDO).where(FileDO.cid == cid, FileDO.source != "")


def outputs(db, cid):
    result = {}
    query = output_query(cid).order_by(FileDO.row_id)
    for row in db.scalars(query):
        result.setdefault(row.source, []).append(metadata(row))
    return result


def remove(db, cid):
    lock(db, "files:" + cid)
    return [
        metadata(r) for r in db.scalars(delete(FileDO).where(FileDO.cid == cid).returning(FileDO))
    ]
