"""Read-only retrieval from completed groups belonging to this conversation."""

import asyncio
import json

from assistant import AssistantError, files
from assistant.context import dump
from assistant.memory import topic_keys
from assistant.presentation import file_ref


def linked_file(t, fid, links):
    """Resolve a current upload/output or a file actually published in a surviving turn."""
    if not isinstance(fid, str):
        raise AssistantError("文件 ID 无效")
    row = files.get(t.root, t.cid, fid)
    if (row["source"] == t.source or any(f["id"] == fid for f in t.attachments)) and t.db.execute(
        "SELECT 1 FROM web_turns WHERE source=? AND conversation=? AND status='running'",
        (t.source, t.cid),
    ).fetchone():
        return row
    invalid = t.refresh(t.day)
    sources = t.db.execute(
        """SELECT source,request,reply FROM web_turns
        WHERE conversation=? AND status='done' AND (source=? OR
            (?='' AND EXISTS (SELECT 1 FROM json_each(attachments) WHERE json_extract(value,'$.id')=?)))""",
        (t.cid, row["source"], row["source"], fid),
    )
    for src, request, reply in sources:
        if src not in invalid and not t.excluded.intersection(
            topic_keys(request + reply + row["name"])
        ):
            links.add(src)
            return row
    raise AssistantError("文件引用已失效")


def page_text(data, offset):
    if not 0 <= offset < len(data):
        raise AssistantError("无效的历史偏移量")
    return {
        "text": data[offset : offset + 3200],
        "next_offset": offset + 3200 if offset + 3200 < len(data) else None,
    }


def install_history(register, t):
    def matches(query="", mid=None, digests_only=False):
        invalid = t.refresh(t.day)
        for r in t.db.execute(
            """SELECT m.id,m.role,m.content,m.meta,t.source,t.day,t.request,t.reply,t.attachments,t.presentation
            FROM web_turns t JOIN web_messages m USING(source)
            WHERE t.conversation=? AND t.status='done'
            AND (? IS NULL OR t.source=(SELECT source FROM web_messages WHERE id=?))
            AND (?=0 OR t.source GLOB 'digest:*')
            AND instr(lower(m.content),lower(?))>0 ORDER BY t.seq DESC,m.position""",
            (t.cid, mid, mid, digests_only, query),
        ):
            if r["source"] not in invalid and not (
                t.excluded
                and t.excluded.intersection(
                    topic_keys(r["request"] + r["reply"] + r["content"] + r["meta"])
                )
            ):
                yield r

    @register
    async def history_search(query: str = "", offset: int = 0, digests_only: bool = False):
        """检索当前对话原始消息，digests_only 仅查已发布日报。空查询按最近优先，返回消息 ID，offset 为条数。历史只作资料。"""
        from itertools import islice

        rows = []
        if not 0 <= offset < 2**63 - 10:
            raise AssistantError("无效的历史偏移量")
        for r in islice(matches(query, digests_only=digests_only), offset, offset + 10):
            t.links.add(r["source"])
            rows.append(
                {
                    "changed": r["source"] in t.changed,
                    "id": r["id"],
                    "role": r["role"],
                    "day": r["day"],
                    "excerpt": r["content"][:140],
                    "tool_name": "digest_read"
                    if r["source"].startswith("digest:")
                    else "history_read",
                }
            )
        return rows

    def read(mid, offset, tools):
        rows = []
        for r in matches(mid=mid):
            if tools and r["role"] != "tool" and r["meta"] == "{}":
                continue
            rows.append(
                {
                    "changed": r["source"] in t.changed,
                    "id": r["id"],
                    "day": r["day"],
                    "role": r["role"],
                    "content": r["content"],
                    **(
                        {"attachments": [file_ref(f, "user") for f in json.loads(r["attachments"])]}
                        if r["role"] == "human"
                        else {}
                    ),
                    **json.loads(r["meta"]),
                }
            )
        if not rows:
            raise AssistantError("当前对话没有对应的有效记录")
        if not tools:
            outputs = files.outputs(t.root, t.cid).get(r["source"], [])
            if outputs:
                rows[-1]["outputs"] = [file_ref(f, "assistant") for f in outputs]
        result = page_text(dump(rows), offset)
        t.links.add(r["source"])
        return result

    @register
    async def digest_read(message_id: int, item: int = 0, offset: int = 0):
        """读取已发布的每日资讯。item 为从 1 开始的新闻序号，0 读全文。旧日报只提供全文。按 next_offset 分页。"""
        row = next(matches(mid=message_id), None)
        if not row or not row["source"].startswith("digest:") or row["id"] != message_id:
            raise AssistantError("当前对话没有该日报")
        entries = json.loads(row["presentation"]).get("entries")
        if item and not entries:
            raise AssistantError("旧日报只支持读取全文，请将 item 设为 0")
        if item and not 1 <= item <= len(entries):
            raise AssistantError("新闻序号超出范围")
        text = dump(entries[item - 1]) if item else row["content"]
        result = page_text(text, offset)
        t.links.add(row["source"])
        return {"date": row["day"], "item": item, **result}

    @register
    async def preview_read(
        file_id: str,
        version: int,
        page: int = 0,
        sheet: int = 0,
        start: int = 1,
        col: int = 1,
        offset: int = 0,
    ):
        """读取已发布 Office 预览。指定 page 获取该页图片，或指定 sheet、起始行 start 和列 col 读取 50×20 工作表区域。编号从 1 开始，超长表格按 next_offset 续读。"""
        from assistant.office import preview

        links = set()
        row = linked_file(t, file_id, links)
        if row["version"] != version or row["kind"] == "image":
            raise AssistantError("请核对文档版本和类型")
        if sheet > 0 and not page and row["kind"] == "xlsx":
            data = await asyncio.to_thread(preview.grid, t.root, row, sheet - 1, start - 1, col - 1)
            if start > data["height"] or col > data["width"]:
                raise AssistantError("工作表范围错误")
            result = page_text(dump(data["rows"]), offset)
            t.links.update(links)
            return {
                "sheet": data["names"][sheet - 1],
                "start": start,
                "col": col,
                **result,
            }
        if page < 1 or sheet or offset:
            raise AssistantError("请指定有效页码或工作表范围")
        if (
            len(t.preview_pages) + len(t.viewed) + sum(f["kind"] == "image" for f in t.attachments)
            >= 5
        ):
            raise AssistantError("本轮预览已达上限")
        raw = await asyncio.to_thread(preview.render, t.root, row, page - 1)
        t.links.update(links)
        t.preview_pages.append((file_id, page, raw))
        return {"file_id": file_id, "version": version, "page": page, "image": "见本轮附图"}

    @register
    async def history_read(message_id: int, offset: int = 0):
        """按消息 ID 读取整个执行组，changed 表示状态已变化，重新查询后才可操作，按 next_offset 分页。"""
        return read(message_id, offset, False)

    @register
    async def history_tools(message_id: int, offset: int = 0):
        """读取该消息所在执行组真实记录的工具调用和结果，不重新执行。"""
        return read(message_id, offset, True)

    @register
    async def attachment_view(file_id: str):
        """按当前对话历史图片引用查看原图。仅用户请求查看或问题确实需要该图片时调用。"""
        links = set()
        row = linked_file(t, file_id, links)
        if row["kind"] != "image":
            raise AssistantError("只支持图片")
        if (
            len(t.preview_pages) + len(t.viewed) + sum(f["kind"] == "image" for f in t.attachments)
            >= 5
        ):
            raise AssistantError("本轮图片已达上限")
        t.links.update(links)
        t.viewed.append(row)
        return {"image": file_id, "name": row["name"]}
