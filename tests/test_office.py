import json
from contextlib import closing

import pytest
from langchain_core.tools import ToolException

from assistant import files
from assistant.timeline import Timeline
from assistant.webtools import web_tools


@pytest.fixture
def office(tmp_path):
    with closing(Timeline(tmp_path)) as timeline:
        timeline.source = "source"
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
