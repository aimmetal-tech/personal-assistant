#!/usr/bin/env bash
set -euo pipefail
cd /opt/digital-assistant
umask 077
exec 8>backup.lock
flock 8
python3 - <<'PY'
from datetime import datetime, timezone
from pathlib import Path
import shutil, sqlite3
from contextlib import closing
from tempfile import TemporaryDirectory

base=Path("backups")
name=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
with TemporaryDirectory(dir=base) as temp:
    snapshot=Path(temp)/name
    snapshot.mkdir()
    for path in Path("data").rglob("*.sqlite"):
        if path.name.endswith(".lock.sqlite"):
            continue
        dest=snapshot/path.relative_to("data")
        dest.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as src, closing(sqlite3.connect(dest)) as out:
            src.backup(out)
            if out.execute("PRAGMA quick_check").fetchone()!=("ok",):
                raise RuntimeError("backup failed verification")
    for path in Path("data").rglob("files"):
        if path.is_dir() and (path.parent/"files.sqlite").exists():
            shutil.copytree(path,snapshot/path.relative_to("data"),ignore=shutil.ignore_patterns("previews"))
    snapshot.rename(base/name)
for entry in base.glob("????????T????????????Z"):
    if entry.is_dir() and datetime.now().timestamp()-entry.stat().st_mtime>604800:
        shutil.rmtree(entry)
PY
