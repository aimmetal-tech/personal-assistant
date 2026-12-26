"""Read stopped SQLite snapshots without creating WAL indexes in the source directory."""

import shutil
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory


def logical_kib(path):
    """Measure the live legacy probe's logical database, including pages in its WAL."""
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        pages = db.execute("PRAGMA page_count").fetchone()[0]
        size = db.execute("PRAGMA page_size").fetchone()[0]
        return pages * size // 1024


@contextmanager
def snapshot_uri(path):
    if not path.is_file():
        raise ValueError(f"缺少评测快照及旧批次 {path.name}，无法复核")
    journals = [path.with_name(path.name + suffix) for suffix in ("-wal", "-journal")]
    active = [sidecar for sidecar in journals if sidecar.is_file() and sidecar.stat().st_size]
    if not active:
        yield path.resolve().as_uri() + "?mode=ro&immutable=1"
        return
    # SQLite must rebuild -shm or replay a rollback journal on a writable, disposable copy.
    with TemporaryDirectory() as folder:
        for src in (path, *active):
            shutil.copyfile(src, Path(folder) / src.name)
        yield (Path(folder) / path.name).resolve().as_uri() + "?mode=rw"


@contextmanager
def legacy_session(path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    with snapshot_uri(path) as uri:
        engine = create_engine("sqlite:///" + uri + "&uri=true")
        try:
            with Session(engine) as db:
                yield db
        finally:
            engine.dispose()
