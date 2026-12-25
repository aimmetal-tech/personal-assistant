"""Conversation-local uploads and immutable file versions."""

import io
import sqlite3
import zipfile
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from PIL import Image, ImageOps, UnidentifiedImageError

from assistant import AssistantError

IMAGES = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP"}
OFFICE = {".docx": "word/document.xml", ".pptx": "ppt/presentation.xml", ".xlsx": "xl/workbook.xml"}


def open_db(root):
    root.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(root / "files.sqlite")
    db.row_factory = sqlite3.Row
    db.executescript("""CREATE TABLE IF NOT EXISTS files(
    id TEXT PRIMARY KEY,cid TEXT,name TEXT,size INTEGER,kind TEXT,family TEXT,version INTEGER,source TEXT);
    CREATE INDEX IF NOT EXISTS outputs ON files(cid,source);""")
    return db


def image_bytes(raw, ext):
    try:
        with Image.open(io.BytesIO(raw)) as im:
            if im.format != IMAGES[ext] or im.width * im.height > 24_000_000:
                raise AssistantError("图片格式不匹配或超过 2400 万像素")
            im = ImageOps.exif_transpose(im)
            im.thumbnail((1280, 1280))
            out = io.BytesIO()
            im.convert("RGB").save(out, "JPEG", quality=90)
            return out.getvalue()
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError, ValueError) as e:
        raise AssistantError("无法读取图片，请检查格式和尺寸") from e


def validate(name, raw):
    ext = Path(name).suffix.lower()
    if (
        not raw
        or len(raw) > 30 * 1024 * 1024
        or not name
        or len(name) > 180
        or "/" in name
        or "\\" in name
        or not name.isprintable()
    ):
        raise AssistantError("文件名无效、内容为空或超过 30 MB")
    if ext in IMAGES:
        if len(raw) > 10 * 1024 * 1024:
            raise AssistantError("图片不能超过 10 MB")
        image_bytes(raw, ext)
        return "image"
    if ext not in OFFICE:
        raise AssistantError("请选择 PNG、JPEG、WebP、DOCX、XLSX 或 PPTX")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            names = z.namelist()
            if (
                OFFICE[ext] not in names
                or "[Content_Types].xml" not in names
                or len(names) > 5000
                or len(set(names)) != len(names)
                or sum(m.file_size for m in z.infolist()) > 100 * 1024 * 1024
            ):
                raise AssistantError("Office 文件结构无效或解压后过大")
            from defusedxml.ElementTree import fromstring

            for n in names:
                if (
                    "vba" in n.lower()
                    or "/externallinks/" in n.lower()
                    or "/embeddings/" in n.lower()
                ):
                    raise AssistantError("不支持宏、嵌入对象或外部工作簿")
                if n.endswith(".rels"):
                    for rel in fromstring(z.read(n)):
                        if rel.get("TargetMode") == "External" and not rel.get("Type", "").endswith(
                            "/hyperlink"
                        ):
                            raise AssistantError("不支持外部资源")
    except (zipfile.BadZipFile, RuntimeError, SyntaxError, NotImplementedError) as e:
        raise AssistantError("请上传未加密的有效 Office 文件") from e
    return ext[1:]


def path(root, row):
    return (
        root
        / "files"
        / ("generated" if row["source"] else "originals")
        / (row["id"] + Path(row["name"]).suffix.lower())
    )


def get(root, cid, fid):
    with closing(open_db(root)) as db:
        row = db.execute("SELECT * FROM files WHERE id=? AND cid=?", (fid, cid)).fetchone()
        if not row:
            raise AssistantError("文件不存在或不属于当前对话")
        return dict(row)


def store(root, cid, name, raw, source="", parent=None):
    kind = validate(name, raw)
    fid = uuid4().hex
    family = parent["family"] if parent else fid
    with closing(open_db(root)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        version = db.execute(
            "SELECT coalesce(max(version),0)+1 FROM files WHERE family=?", (family,)
        ).fetchone()[0]
        row = {
            "id": fid,
            "cid": cid,
            "name": name,
            "size": len(raw),
            "kind": kind,
            "family": family,
            "version": version,
            "source": source,
        }
        target = path(root, row)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        target.write_bytes(raw)
        db.execute("INSERT INTO files VALUES(?,?,?,?,?,?,?,?)", tuple(row.values()))
    return row


def versions(root, row):
    with closing(open_db(root)) as db:
        return [
            dict(r)
            for r in db.execute(
                "SELECT * FROM files WHERE cid=? AND family=? ORDER BY version DESC",
                (row["cid"], row["family"]),
            )
        ]


def outputs(root, cid):
    if not (root / "files.sqlite").exists():
        return {}
    with closing(open_db(root)) as db:
        result = {}
        for r in db.execute(
            "SELECT * FROM files WHERE cid=? AND source<>'' ORDER BY rowid", (cid,)
        ):
            result.setdefault(r["source"], []).append(dict(r))
        return result


def remove(root, cid):
    if not (root / "files.sqlite").exists():
        return
    with closing(open_db(root)) as db, db:
        for r in db.execute("SELECT * FROM files WHERE cid=?", (cid,)):
            path(root, r).unlink(missing_ok=True)
            (root / "files" / "previews" / (r["id"] + ".pdf")).unlink(missing_ok=True)
        db.execute("DELETE FROM files WHERE cid=?", (cid,))
