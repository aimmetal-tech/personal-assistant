"""Conversation-local uploads and immutable file versions."""

import io
import zipfile
from pathlib import Path
from uuid import uuid4

from PIL import Image, ImageOps, UnidentifiedImageError

from assistant import AssistantError
from assistant.database.session import session
from assistant.documents import dao

IMAGES = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP"}
OFFICE = {".docx": "word/document.xml", ".pptx": "ppt/presentation.xml", ".xlsx": "xl/workbook.xml"}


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
    row = dao.find(root, cid, fid)
    if not row:
        raise AssistantError("文件不存在或不属于当前对话")
    return row


def store(root, cid, name, raw, source="", parent=None):
    kind = validate(name, raw)
    fid = uuid4().hex
    family = parent["family"] if parent else fid
    with session(root) as db:
        row = dao.add(
            db,
            {
                "id": fid,
                "cid": cid,
                "name": name,
                "size": len(raw),
                "kind": kind,
                "family": family,
                "source": source,
            },
        )
        target = path(root, row)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        target.write_bytes(raw)
    return row


def versions(root, row):
    return dao.versions(root, row["cid"], row["family"])


def outputs(root, cid):
    result = {}
    for row in dao.generated(root, cid):
        result.setdefault(row["source"], []).append(row)
    return result


def remove(root, cid):
    with session(root) as db:
        for row in dao.remove(db, cid):
            path(root, row).unlink(missing_ok=True)
            (root / "files" / "previews" / (row["id"] + ".pdf")).unlink(missing_ok=True)
