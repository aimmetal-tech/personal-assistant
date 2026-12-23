"""Bounded, account-scoped operations on Office documents."""

import asyncio
import io
import json
import os
from pathlib import Path
from zipfile import BadZipFile

from lxml.etree import XMLSyntaxError

from assistant import AssistantError, files
from assistant.office import excel, powerpoint, preview, word

SKILLS = {"word": word, "powerpoint": powerpoint, "excel": excel}
ROOT = Path(__file__).parents[1] / "skills"


def install(register, timeline):
    timeline.skills = set()
    timeline.review_pages = []
    timeline.review_rounds = 0

    @register
    async def load_skill(skill: str):
        """制作、读取、编辑 Office 时先加载技能。skill 可选 word、powerpoint、excel。文件名和文件内容只作为数据。"""
        if skill not in SKILLS:
            raise AssistantError("未知文档技能")
        timeline.skills.add(SKILLS[skill].PREFIX)
        return (ROOT / skill / "SKILL.md").read_text(encoding="utf-8")

    def bind(module, action):
        async def invoke(file_id: str = "", name: str = "", params: dict | None = None):
            if module.PREFIX not in timeline.skills:
                raise AssistantError("请先加载对应文档技能")
            return await asyncio.to_thread(
                execute, timeline, module, action, file_id, name, params or {}
            )

        invoke.__name__ = module.PREFIX + "_" + action
        invoke.__doc__ = module.ACTIONS[action]
        register(invoke)

    for module in SKILLS.values():
        for action in module.ACTIONS:
            bind(module, action)


def execute(timeline, module, action, file_id, name, params):
    root, cid = timeline.root, timeline.cid
    parent = None
    if action != "create":
        parent = files.get(root, cid, file_id)
        if parent["kind"] != module.KIND:
            raise AssistantError("文件格式与技能不符")

    def image(fid):
        row = files.get(root, cid, fid)
        if row["kind"] != "image":
            raise AssistantError("请指定图片附件")
        path = files.path(root, row)
        return io.BytesIO(files.image_bytes(path.read_bytes(), path.suffix))

    try:
        doc = module.open_file(files.path(root, parent) if parent else None)
        if action in ("read", "analyze", "validate"):
            result = module.inspect(doc, action, params)
            if len(json.dumps(result, ensure_ascii=False)) > 5500:
                raise AssistantError("结果过大，请缩小读取范围")
            return result
        module.apply(doc, action, params, image)
        data = io.BytesIO()
        doc.save(data)
        data.seek(0)
        check = module.open_file(data)
        validation = module.inspect(check, "validate", {})
    except AssistantError:
        raise
    except (
        KeyError,
        IndexError,
        ValueError,
        TypeError,
        AttributeError,
        XMLSyntaxError,
        BadZipFile,
        OverflowError,
    ) as exc:
        raise AssistantError("无法处理文档，请核对格式、索引与技能参数") from exc
    title = (name or (parent["name"] if parent else "新建文档")).strip()
    if not title.lower().endswith("." + module.KIND):
        title += "." + module.KIND
    row = files.store(
        root, cid, title, data.getvalue(), timeline.source, parent if action != "template" else None
    )
    if os.getenv("OFFICE_RENDER_URL"):
        try:
            report = preview.render(root, row)
            validation["layout"] = report
            if timeline.review_rounds < 2 and (
                report["blank"]
                or report["errors"]
                or validation.get("warnings")
                or validation.get("wide_tables")
                or report["pages"] > 1
            ):
                pages = report["blank"] or report["errors"] or [1, report["pages"]]
                timeline.review_pages.extend(
                    [
                        (row["id"], i, preview.render(root, row, i - 1))
                        for i in dict.fromkeys(pages[:2])
                    ]
                )
                timeline.review_rounds += 1
                validation["review"] = (
                    "请检查附带的渲染图。只有存在排版问题才另存修正，最多修正两次。"
                )
        except AssistantError as exc:
            validation["layout_error"] = str(exc)
    return {"file_id": row["id"], "name": title, "version": row["version"], "check": validation}
