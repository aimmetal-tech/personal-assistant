"""Old SQLite files belong exclusively to offline migration fixtures."""

import shutil
import sqlite3
from contextlib import closing
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import delete, select

from assistant.database.session import next_id, session
from assistant.mcp_server.do import NoteDO
from assistant.retrieval.do import BM25DocumentDO, BM25PostingDO, NoteChunkDO
from migrations.import_sqlite import import_profile, import_site, snapshot, sync_files
from migrations.legacy import normalize
from tests.accounts import clear_accounts


@pytest.mark.parametrize("pending_wal", [True, False])
def test_snapshot_never_creates_sidecars_and_keeps_committed_wal(tmp_path, pending_wal):
    source, work = tmp_path / "stopped", tmp_path / "work"
    source.mkdir()
    work.mkdir()
    main = tmp_path / "tools.sqlite"
    with closing(sqlite3.connect(main)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE notes(id INTEGER PRIMARY KEY, title TEXT)")
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.execute("INSERT INTO notes VALUES(1, 'committed')")
        db.commit()
        if pending_wal:
            shutil.copyfile(main, source / main.name)
            wal = tmp_path / "tools.sqlite-wal"
            shutil.copyfile(wal, source / wal.name)
    if not pending_wal:
        shutil.copyfile(main, source / main.name)
    original = {f.name: f.read_bytes() for f in source.iterdir()}
    assert snapshot(source, work, "tools")
    assert {f.name: f.read_bytes() for f in source.iterdir()} == original
    with closing(sqlite3.connect(work / main.name)) as migrated:
        assert migrated.execute("SELECT title FROM notes").fetchall() == [("committed",)]


def test_site_preflight_rejects_missing_and_orphan_accounts(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_ENCRYPTION_KEY", Fernet.generate_key().decode())
    site = tmp_path / "source"
    orphan = site / "users" / "orphan"
    orphan.mkdir(parents=True)
    with closing(sqlite3.connect(site / "accounts.sqlite")) as auth:
        with pytest.raises(ValueError, match="users"):
            import_site(site, tmp_path / "target", check_only=True)
        auth.execute("CREATE TABLE users(id TEXT PRIMARY KEY,email TEXT)")
    with closing(sqlite3.connect(orphan / "tools.sqlite")) as db:
        db.execute("CREATE TABLE notes(id INTEGER PRIMARY KEY,title TEXT,body TEXT)")
    with pytest.raises(ValueError, match="未登记"):
        import_site(site, tmp_path / "target", check_only=True)


def test_attachment_copy_failure_is_retryable(tmp_path, monkeypatch):
    source, target = tmp_path / "old", tmp_path / "new"
    file = "files/originals/id.png"
    (source / file).parent.mkdir(parents=True)
    (source / file).write_bytes(b"photo")
    rows = [{"id": "id", "name": "photo.png", "size": 5, "source": ""}]

    def partial(src, dst):
        dst.write(src.read(2))
        raise OSError("full")

    with monkeypatch.context() as m:
        m.setattr("migrations.import_sqlite.shutil.copyfileobj", partial)
        with pytest.raises(OSError, match="full"):
            sync_files(source, target, rows, False)
    assert not (target / file).exists()
    sync_files(source, target, rows, False)
    assert (target / file).read_bytes() == b"photo"
    (target / file).write_bytes(b"other")
    for preflight in (True, False):
        with pytest.raises(ValueError, match="拒绝覆盖"):
            sync_files(source, target, rows, preflight)
    assert (target / file).read_bytes() == b"other"


def test_profile_preflight_rejects_missing_attachment_metadata(tmp_path):
    source = tmp_path / "old"
    normalize(source)
    (source / "files").mkdir()
    with pytest.raises(ValueError, match="元数据库"):
        import_profile(source, tmp_path / "new", check_only=True)
    with closing(sqlite3.connect(source / "files.sqlite")) as db:
        db.execute("CREATE TABLE files(id TEXT PRIMARY KEY)")
    with closing(sqlite3.connect(source / "checkpoints.sqlite")) as db, db:
        db.execute(
            "INSERT INTO web_turns(source,day,request,status,updated,attachments) "
            "VALUES ('s','2026-12-20','photo','done',0,?)",
            ('[{"id":"missing"}]',),
        )
    with pytest.raises(ValueError, match="附件不存在"):
        import_profile(source, tmp_path / "new", check_only=True)


def test_site_rejects_target_data_when_profile_is_missing(tmp_path, monkeypatch):
    clear_accounts()
    monkeypatch.setenv("APP_ENCRYPTION_KEY", Fernet.generate_key().decode())
    source, target = tmp_path / "old", tmp_path / "new"
    source.mkdir()
    uid = uuid4().hex
    with closing(sqlite3.connect(source / "accounts.sqlite")) as db, db:
        db.execute("CREATE TABLE users(id TEXT PRIMARY KEY,email TEXT)")
        db.execute("INSERT INTO users VALUES(?, 'old@example.test')", (uid,))
    try:
        assert import_site(source, target)["users"] == 1
        with session(target / "users" / uid) as db:
            db.add(NoteDO(id=1, title="other", body="private"))
        with pytest.raises(ValueError, match="已有业务数据"):
            import_site(source, target)
    finally:
        clear_accounts()


def test_profile_repeat_verify_and_counter(tmp_path):
    source, target = tmp_path / "old", tmp_path / "new"
    source.mkdir()
    path = source / "tools.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE notes(id INTEGER PRIMARY KEY,title TEXT,body TEXT)")
        db.execute("INSERT INTO notes VALUES(9,'example','sample')")
    before = path.read_bytes()
    assert import_profile(source, target, check_only=True)["notes"] == 1
    with session(target) as db:
        assert db.scalar(select(NoteDO.id)) is None
    counts = import_profile(source, target)
    with session(target) as db:
        for model in (BM25PostingDO, BM25DocumentDO, NoteChunkDO):
            db.execute(delete(model))
    assert import_profile(source, target) == counts
    assert path.read_bytes() == before
    with session(target) as db:
        assert db.scalar(select(NoteChunkDO.note_id)) == 9
        assert db.scalar(select(BM25DocumentDO.document_id)) == 9
        assert db.scalar(select(BM25PostingDO.document_id)) == 9
        stored = db.scalars(select(NoteDO)).one()
        assert stored.title == "example"
        assert next_id(db, "notes") == 10
        stored.title = "edited"
    with pytest.raises(ValueError, match="拒绝覆盖"):
        import_profile(source, target)
    with session(target) as db:
        assert db.scalar(select(NoteDO.title)) == "edited"
