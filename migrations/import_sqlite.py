"""Offline, single-writer cutover. The source is a stopped deployment or local profile."""

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

import numpy as np
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import inspect, select
from sqlalchemy.exc import SQLAlchemyError

from assistant.database.dao import scoped_models
from assistant.database.do import CounterDO
from assistant.database.session import lock, session
from assistant.documents.files import path as file_path
from assistant.retrieval.do import BM25DocumentDO, NoteChunkDO
from assistant.retrieval.projections import rebuild_indexes
from migrations.legacy import normalize, table_exists
from migrations.snapshot import snapshot_uri
from web.auth.do import CodeDO, LoginAttemptDO, SendDO, SessionDO, UserDO

DOMAINS = ("memory", "tools", "dreams", "checkpoints", "subscriptions", "files", "inspector")
SYSTEM = (UserDO, SessionDO, CodeDO, SendDO, LoginAttemptDO)
INDEXES = {"search_documents", "search_postings"}
VECTORS = {"fact_vectors", "web_turn_vectors", "note_chunk_vectors"}
COUNTERS = {
    "facts": "id",
    "exclusions": "id",
    "note_chunks": "id",
    "web_turns": "seq",
    "web_messages": "id",
    "events": "id",
    "todos": "id",
    "notes": "id",
    "traces": "id",
    "files": "row_id",
    "feeds": "row_id",
    "articles": "row_id",
    "progress": "row_id",
    "insights": "row_id",
}


def snapshot(source, work, domain):
    path = source / (domain + ".sqlite")
    if not path.is_file():
        return False
    with (
        snapshot_uri(path) as uri,
        closing(sqlite3.connect(uri, uri=True)) as original,
        closing(sqlite3.connect(work / path.name)) as db,
    ):
        original.backup(db)
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError(f"{domain} 完整性检查失败")
    return True


def normalized(value):
    if isinstance(value, (list, np.ndarray)):
        value = np.asarray(value, dtype=np.float32).tobytes()
    if isinstance(value, bytes):
        return {"sha256": hashlib.sha256(value).hexdigest()}
    return value


def project(model, record):
    data = {}
    for attr in inspect(model).column_attrs:
        col = attr.columns[0]
        if attr.key == "account_id" or col.identity is not None:
            continue
        if col.name in record:
            data[attr.key] = record[col.name]
        elif col.default and col.default.is_scalar:
            data[attr.key] = col.default.arg
        elif col.nullable:
            data[attr.key] = None
        elif col.name == "enabled" and model is UserDO:
            data[attr.key] = 1
        else:
            raise ValueError(f"{model.__tablename__}.{col.name} 缺少必需字段")
    if model.__tablename__ in VECTORS:
        vector = np.frombuffer(data["embedding"], dtype=np.float32)
        if vector.size != data["dim"] or not np.isfinite(vector).all():
            raise ValueError(f"{model.__tablename__} 向量维度或数值无效")
        data["embedding"] = vector.copy()
    return data


def fingerprint(data):
    raw = json.dumps(
        {k: normalized(v) for k, v in data.items()},
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(raw.encode()).digest()


def read_snapshot(work, domains, models):
    by_table = {m.__tablename__: m for m in models}
    records = {k: [] for k in by_table}
    counters = {}
    for domain in domains:
        with closing(sqlite3.connect(work / (domain + ".sqlite"))) as db:
            db.row_factory = sqlite3.Row
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if domain == "accounts" and "users" not in tables:
                raise ValueError("账号库缺少 users 表，不能迁移")
            # All identifiers below are model constants, never names supplied by the source.
            for name in tables & by_table.keys():
                if name in INDEXES or name == "account_counters":
                    continue
                for row in db.execute(f'SELECT rowid AS _old_id,* FROM "{name}" ORDER BY rowid'):
                    raw = dict(row)
                    if COUNTERS.get(name) == "row_id":
                        raw["row_id"] = raw["_old_id"]
                    if name == "index_meta":
                        raw["domain"] = domain
                    if name == "writes":
                        raw.setdefault("task_path", "")
                    records[name].append(project(by_table[name], raw))
            if table_exists(db, "sqlite_sequence"):
                for name, seq in db.execute("SELECT name,seq FROM sqlite_sequence"):
                    if name in COUNTERS:
                        counters[name] = seq
    for name, key in COUNTERS.items():
        if records.get(name):
            counters[name] = max(counters.get(name, 0), max(row[key] for row in records[name]))
    return records, counters


def check_rows(db, model, rows):
    expected = Counter(map(fingerprint, rows))
    actual = Counter()
    keys = [
        a.key
        for a in inspect(model).column_attrs
        if a.key != "account_id" and a.columns[0].identity is None
    ]
    for obj in db.scalars(select(model).execution_options(yield_per=500)):
        actual[fingerprint({k: getattr(obj, k) for k in keys})] += 1
    # Rebuild may synthesize missing chunks, spaces and fact vectors from older formats.
    derived = model.__tablename__ in {"fact_vectors", "index_meta", "note_chunks"}
    if expected - actual or (not derived and actual - expected):
        raise ValueError(f"{model.__tablename__} 记录数或摘要不符，拒绝覆盖")


def load(db, models, records, counters):
    lock(db, "offline-import")
    imported = any(db.scalar(select(model).limit(1)) is not None for model in models)
    if not imported:
        for model in models:
            for start in range(0, len(records[model.__tablename__]), 500):
                db.add_all(
                    model(**fields) for fields in records[model.__tablename__][start : start + 500]
                )
                db.flush()
        db.add_all(CounterDO(name=k, value=n) for k, n in counters.items())
        db.flush()
        db.expunge_all()
    for model in models:
        check_rows(db, model, records[model.__tablename__])
    if counters:
        actual = dict(db.execute(select(CounterDO.name, CounterDO.value)).all())
        if any(actual.get(k, 0) < n for k, n in counters.items()):
            raise ValueError("ID 计数器校验失败")


def checksum(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").digest()


def sync_files(source, target, rows, check_only):
    for row in rows:
        src = file_path(source, row)
        dst = file_path(target, row)
        for base, file in ((source, src), (target, dst)):
            if not file.resolve().is_relative_to(base.resolve() / "files"):
                raise ValueError("附件路径越界")
        if not src.is_file() or src.stat().st_size != row["size"]:
            raise ValueError("附件丢失或大小不符")
        expected = checksum(src)
        if dst.exists():
            if checksum(dst) != expected:
                raise ValueError("附件内容校验失败，拒绝覆盖")
            continue
        if check_only:
            continue
        dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=dst.parent, delete_on_close=False) as staged:
            with src.open("rb") as fin:
                shutil.copyfileobj(fin, staged)
            staged.flush()
            os.fsync(staged.fileno())
            staged.close()
            if checksum(Path(staged.name)) != expected:
                raise ValueError("临时附件内容校验失败")
            os.link(staged.name, dst)


def import_profile(source, target, *, check_only=False):
    source = Path(source)
    target = Path(target)
    if (source / "files").exists() and not (source / "files.sqlite").is_file():
        raise ValueError("缺失附件元数据库")
    models = [m for m in scoped_models() if m.__tablename__ not in INDEXES | {"account_counters"}]
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        domains = [name for name in DOMAINS if snapshot(source, work, name)]
        if not domains:
            raise ValueError("未发现待迁移资料库")
        normalize(work)
        if "checkpoints" not in domains:
            domains.append("checkpoints")
        data, counters = read_snapshot(work, domains, models)
    files = {(row["cid"], row["id"]) for row in data["files"]}
    for turn in data["web_turns"]:
        for item in json.loads(turn["attachments"]):
            if (turn["conversation"], item["id"]) not in files:
                raise ValueError("历史消息引用的附件不存在或归属不符")
    sync_files(source, target, data["files"], check_only)
    if not check_only:
        with session(target) as db:
            load(db, models, data, counters)
            rebuild_indexes(db)
            db.flush()
            db.expunge_all()
            for model in models:
                check_rows(db, model, data[model.__tablename__])
            done = {row["source"] for row in data["web_turns"] if row["status"] == "done"}
            expected = {
                *(("facts_fts", row["id"]) for row in data["facts"]),
                *(("notes_fts", row["id"]) for row in data["notes"]),
                *(
                    ("web_messages_fts", row["id"])
                    for row in data["web_messages"]
                    if row["source"] in done
                ),
            }
            docs = set(db.execute(select(BM25DocumentDO.domain, BM25DocumentDO.document_id)))
            if docs != expected or {row["id"] for row in data["notes"]} - set(
                db.scalars(select(NoteChunkDO.note_id))
            ):
                raise ValueError("检索索引或笔记分块覆盖不完整")
    return {k: len(rows) for k, rows in data.items() if rows}


def import_site(source, target, *, check_only=False, progress=None):
    source, target = Path(source), Path(target)
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        if not snapshot(source, work, "accounts"):
            raise ValueError("未发现账号数据库")
        data, _ = read_snapshot(work, ["accounts"], SYSTEM)
    cipher = Fernet(os.environ["APP_ENCRYPTION_KEY"])
    users = {record["id"] for record in data["users"]}
    for user in data["users"]:
        uid = user["id"]
        if not uid or Path(uid).name != uid or uid in {".", ".."} or "\\" in uid:
            raise ValueError("无效的旧账号目录")
        for base in (source, target):
            if (base / "users" / uid).resolve() != base.resolve() / "users" / uid:
                raise ValueError("账号目录不能指向其他位置")
        if user["settings"] and json.loads(cipher.decrypt(user["settings"]))["uid"] != uid:
            raise ValueError("账号与配置密文不一致")
    user_dirs = source / "users"
    if user_dirs.is_dir():
        orphans = [
            folder
            for folder in user_dirs.iterdir()
            if folder.name not in users
            and (
                any((folder / (domain + ".sqlite")).is_file() for domain in DOMAINS)
                or (folder / "files").exists()
            )
        ]
        if orphans:
            raise ValueError(f"发现 {len(orphans)} 个未登记账号的业务目录，不能迁移")
    if any(r["user"] not in users for r in data["sessions"]):
        raise ValueError("发现无所属账号的会话")
    if not check_only:
        with session(None) as db:
            load(db, SYSTEM, data, {})
    totals = Counter({k: len(v) for k, v in data.items()})
    for uid in sorted(users):
        folder = source / "users" / uid
        destination = target / "users" / uid
        counts = {}
        if (folder / "files").exists() or any(
            (folder / (name + ".sqlite")).is_file() for name in DOMAINS
        ):
            counts = import_profile(folder, destination, check_only=check_only)
            totals.update(counts)
        elif not check_only:
            with session(destination) as db:
                if any(db.scalar(select(m).limit(1)) is not None for m in scoped_models()):
                    raise ValueError("源账号没有业务库，目标账号已有业务数据")
        if progress:
            progress(uid, counts)
    return dict(totals)


def main():
    parser = argparse.ArgumentParser(description="停写后导入 SQLite 快照，原库只读。")
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("--site", action="store_true")
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--report", type=Path, help="追加脱敏 JSONL 进度与核对结果")
    args = parser.parse_args()
    if args.report and (
        args.report.resolve().is_relative_to(args.source.resolve())
        or args.report.suffix != ".jsonl"
    ):
        parser.error("报告必须是源目录之外的 .jsonl 文件")
    mode = "check" if args.check_only else "import"

    def record(uid, counts):
        if args.report:
            entry = {"mode": mode, "rows": counts}
            if uid is not None:
                entry["profile"] = hashlib.sha256(uid.encode()).hexdigest()[:16]
            with args.report.open("a", encoding="utf8") as report:
                print(json.dumps(entry, sort_keys=True), file=report)

    try:
        if args.site:
            counts = import_site(
                args.source, args.target, check_only=args.check_only, progress=record
            )
        else:
            counts = import_profile(args.source, args.target, check_only=args.check_only)
        record(None, counts)
    except SQLAlchemyError as exc:
        raise SystemExit(f"数据库校验失败，当前事务已回滚（{type(exc).__name__}）") from None
    except InvalidToken:
        raise SystemExit("账号配置解密失败，请核对原站 APP_ENCRYPTION_KEY") from None
    print(json.dumps({"mode": mode, "rows": counts}, sort_keys=True))


if __name__ == "__main__":
    main()
