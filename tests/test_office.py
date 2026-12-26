import json
from contextlib import closing

import pytest
from langchain_core.tools import ToolException

from assistant.agent.webtools import web_tools
from assistant.conversations.timeline import Timeline
from assistant.documents import files


@pytest.fixture
def office(tmp_path):
    with closing(Timeline(tmp_path)) as timeline:
        timeline.begin("source", "创建文档", "2026-12-24")
        tools = web_tools(timeline, {})

        async def call(name, **kwargs):
            return json.loads(await tools[name].ainvoke(kwargs))

        yield call


async def test_word(office, tmp_path):
    with pytest.raises(ToolException):
        await office("word_create")
    assert "word_read" in await office("load_skill", skill="word")
    doc = await office(
        "word_create",
        params={
            "blocks": [
                {"type": "heading", "text": "第一版"},
                {"type": "table", "rows": [["名称", "数据"], ["示例", 1]]},
            ]
        },
    )
    fid = doc["file_id"]
    edited = await office(
        "word_edit",
        file_id=fid,
        params={"blocks": [{"type": "replace", "index": 0, "text": "第二版"}]},
    )
    assert edited["version"] == 2
    assert (await office("word_read", file_id=fid))["paragraphs"][0][-1] == "第一版"
    assert (await office("word_read", file_id=edited["file_id"]))["paragraphs"][0][-1] == "第二版"
    assert len(files.outputs(tmp_path, "main")["source"]) == 2
    copied = await office(
        "word_template",
        file_id=fid,
        params={"blocks": [{"type": "cell", "table": 0, "row": 1, "col": 1, "text": "2"}]},
    )
    assert copied["version"] == 1
    assert (await office("word_read", file_id=copied["file_id"], params={"table": 0}))[1][1] == "2"

    with pytest.raises(ToolException, match="行列越界"):
        await office(
            "word_edit",
            file_id=fid,
            params={"blocks": [{"type": "cell", "table": 0, "row": 0, "col": 2, "text": "wrong"}]},
        )


async def test_deck(office):
    await office("load_skill", skill="powerpoint")
    doc = await office(
        "ppt_create", params={"slides": [{"title": "计划", "body": "第一周"}, {"title": "目标"}]}
    )
    assert doc["check"]["pages"] == 2
    edit = await office(
        "ppt_edit",
        file_id=doc["file_id"],
        params={"slides": [{"index": 0, "elements": [{"shape": 0, "text": "完成", "left": -1}]}]},
    )
    assert edit["check"]["warnings"][0][-1] == "越界"
    data = await office("ppt_read", file_id=edit["file_id"])
    assert data["slides"][0][1][0][1] == "完成"
    copy = await office(
        "ppt_template", file_id=doc["file_id"], params={"slides": [{"title": "总结"}]}
    )
    assert copy["version"] == 1 and copy["check"]["pages"] == 3
    changed = await office(
        "ppt_edit", file_id=doc["file_id"], params={"slides": [{"index": 0, "title": "替换"}]}
    )
    assert (await office("ppt_read", file_id=changed["file_id"]))["slides"][0][1] == [
        [0, "替换"],
        [1, "第一周"],
    ]


async def test_excel(office):
    await office("load_skill", skill="excel")
    sheet = {
        "name": "统计",
        "rows": [["地区", "值"], ["甲", 5], ["甲", 7]],
        "cells": {"B4": {"formula": "=SUM(B2:B3)"}},
    }
    result = await office("excel_create", params={"sheets": [sheet, {"name": "表二"}]})
    assert result["check"]["formulas"] == 1
    stats = await office(
        "excel_analyze", file_id=result["file_id"], params={"range": "A2:B3", "group": 0}
    )
    assert stats["甲"]["mean"] == 6
    chart = await office(
        "excel_chart", file_id=result["file_id"], params={"range": "A1:B3", "title": "数据"}
    )
    assert chart["check"]["charts"] == 1
    edited = await office(
        "excel_edit",
        file_id=chart["file_id"],
        params={"sheets": [{"name": "统计", "cells": {"B2": {"value": 10}}}]},
    )
    data = await office("excel_read", file_id=edited["file_id"], params={"range": "B2:B4"})
    assert data["rows"] == [[10], [7], ["=SUM(B2:B3)"]]

    for spec in [{"name": "统计", "new": True}, {"name": "统计", "rows": [[]]}]:
        with pytest.raises(ToolException):
            await office("excel_edit", file_id=edited["file_id"], params={"sheets": [spec]})


async def test_renderer(office, tmp_path):
    import os

    from assistant.documents.office import preview

    if not os.getenv("OFFICE_RENDER_URL"):
        pytest.skip("isolated renderer not configured")
    for skill, tool, params in [
        ("word", "word_create", {"blocks": [{"type": "heading", "text": "测试报告"}]}),
        ("powerpoint", "ppt_create", {"slides": [{"title": "Overview", "body": "中文内容"}]}),
        (
            "excel",
            "excel_create",
            {
                "sheets": [
                    {"name": "表一", "rows": [["数字"], [3]], "cells": {"A3": {"formula": "=A2*2"}}}
                ]
            },
        ),
    ]:
        await office("load_skill", skill=skill)
        data = await office(tool, params=params)
        assert data["check"]["layout"]["pages"] == 1, data
        row = files.get(tmp_path, "main", data["file_id"])
        assert preview.render(tmp_path, row, 0).startswith(bytes.fromhex("ffd8"))
        ref = {"file_id": row["id"], "version": 1}
        assert (await office("preview_read", **ref, page=1))["page"] == 1
        if skill == "excel":
            assert preview.grid(tmp_path, row, 0, 0, 0)["rows"][1] == ["3"]
            cells = await office("preview_read", **ref, sheet=1, start=2)
            assert json.loads(cells["text"])[0] == ["3"]
            with pytest.raises(ToolException):
                await office("preview_read", **ref, sheet=2)
        with pytest.raises(ToolException):
            await office("preview_read", **ref, page=2)


async def test_bad_preview_not_cached(office, tmp_path, monkeypatch):
    import httpx

    monkeypatch.setenv("OFFICE_RENDER_URL", "http://example.invalid")
    monkeypatch.setattr(
        httpx.Client,
        "post",
        lambda *a, **kw: httpx.Response(
            200, content=b"%PDF-bad", request=httpx.Request("POST", "https://example.org")
        ),
    )
    await office("load_skill", skill="word")
    doc = await office("word_create", params={"blocks": [{"type": "paragraph", "text": "ok"}]})
    assert doc["check"]["layout_error"]
    assert not list((tmp_path / "files" / "previews").glob("*.pdf"))


async def test_cross_tool_graph_and_replay(tmp_path, monkeypatch):
    from langchain_core.messages import AIMessageChunk

    from assistant.agent.graph import Assistant
    from assistant.memory.facts import Memory
    from assistant.search import tavily as search

    async def lookup(secret, endpoint, **args):
        assert secret == "synthetic" and endpoint == "search"
        return [{"title": "文档", "url": "https://example.org", "content": "样例"}]

    monkeypatch.setattr(search, "request", lookup)

    class Script:
        def __init__(self):
            self.steps = iter(
                [
                    ("time_now", {}),
                    ("web_search", {"query": "示例"}),
                    ("load_skill", {"skill": "word"}),
                    ("word_create", {"params": {"blocks": [{"type": "heading", "text": "报告"}]}}),
                    ("load_skill", {"skill": "powerpoint"}),
                    ("ppt_create", {"params": {"slides": [{"title": "汇报"}]}}),
                    ("load_skill", {"skill": "excel"}),
                    (
                        "excel_create",
                        {"params": {"sheets": [{"name": "结果", "rows": [["来源"], ["示例"]]}]}},
                    ),
                    ("", {}),
                ]
            )

        def bind_tools(self, specs, **kwargs):
            self.names = {s["name"] for s in specs}
            return self

        async def astream(self, messages):
            name, args = next(self.steps)
            if name == "time_now":
                assert "word_create" not in self.names
            if name:
                assert name in self.names
            if messages[-1].type == "tool":
                assert messages[-1].status == "success", messages[-1].content
            yield AIMessageChunk(
                content="" if name else "完成",
                tool_call_chunks=[
                    {
                        "name": name,
                        "args": json.dumps(args),
                        "id": name + str(len(messages)),
                        "index": 0,
                    }
                ]
                if name
                else [],
                usage_metadata={"input_tokens": 5, "output_tokens": 3, "total_tokens": 8},
                response_metadata={"stop_reason": "tool_use" if name else "end_turn"},
            )

    with closing(Timeline(tmp_path)) as t, closing(Memory(tmp_path / "memory.sqlite", None)) as mem:
        phases = []
        t.on_activity = phases.append
        app = Assistant(
            Script(),
            mem,
            {},
            None,
            timeline=t,
            settings={"TAVILY_API_KEY": "synthetic"},
            variant="A",
            budget=16384,
        )
        for _ in range(2):
            assert (
                await app.turn(
                    "查资料并整理成三份办公文件", "web:main", "2026-12-23", source="cross"
                )
                == "完成"
            )
        assert [r["kind"] for r in t.history()["turns"][0]["outputs"]] == ["docx", "pptx", "xlsx"]
        assert all(p in phases for p in ["time", "web", "word", "ppt", "excel"])
        with closing(Timeline(tmp_path, t.create_side())) as side:
            assert not side.history()["turns"]


def test_concurrent_file_versions_and_removal(tmp_path):
    import io
    from concurrent.futures import ThreadPoolExecutor

    from PIL import Image

    from assistant import AssistantError

    data = io.BytesIO()
    Image.new("RGB", (1, 1)).save(data, "PNG")
    raw = data.getvalue()
    first = files.store(tmp_path, "main", "original.png", raw)
    with ThreadPoolExecutor(max_workers=3) as workers:
        pending = [
            workers.submit(files.store, tmp_path, "main", "edited.png", raw, "answer", first)
            for _ in range(3)
        ]
        rows = [f.result() for f in pending]
    assert [r["version"] for r in files.versions(tmp_path, first)] == [4, 3, 2, 1]
    assert files.outputs(tmp_path, "main")["answer"] == sorted(rows, key=lambda r: r["version"])
    assert set(files.get(tmp_path, "main", first["id"])) == {
        "id",
        "cid",
        "name",
        "size",
        "kind",
        "family",
        "version",
        "source",
    }
    with pytest.raises(AssistantError):
        files.get(tmp_path / "other", "main", first["id"])
    with pytest.raises(AssistantError):
        files.get(tmp_path, "side", first["id"])
    other = files.store(tmp_path, "side", "other.png", raw)
    files.remove(tmp_path, "main")
    assert not files.versions(tmp_path, first)
    assert all(not files.path(tmp_path, row).exists() for row in [first, *rows])
    assert files.path(tmp_path, other).read_bytes() == raw
