"""Authorize tool arguments and persist write identities before dispatch."""

import hashlib
import json

from assistant import AssistantError

PAGE_READERS = {
    "history_search",
    "history_read",
    "history_tools",
    "digest_read",
    "preview_read",
    "attachment_view",
    "load_skill",
    "word_read",
    "ppt_read",
    "excel_read",
}


def prepare_call(call, source, tools, external, timeline):
    args = {
        k: v
        for k, v in call["args"].items()
        if k not in ("operation_id", "expected_event") and v is not None
    }
    name = call["name"]
    if timeline and timeline.advice and name in external and name not in PAGE_READERS:
        raise AssistantError("整理结果仅用于建议，本轮未执行外部操作")
    if (
        timeline
        and name == "calendar_update"
        and args.get("event_id") not in timeline.calendar_candidates
    ):
        raise AssistantError("日程 ID 与指定的对象不一致，未修改。")
    if (
        name not in external
        and name in tools
        and "operation_id" in tools[name].args_schema["properties"]
    ):
        if timeline and timeline.advice:
            raise AssistantError("整理结果仅用于建议，本轮未执行写入")
        key = json.dumps([source, name, args], sort_keys=True)
        args["operation_id"] = hashlib.sha256(key.encode()).hexdigest()
        if timeline:
            timeline.record_operation(source, name, args["operation_id"])
    if timeline and name == "calendar_update":
        args["expected_event"] = timeline.calendar_candidates[args["event_id"]]
    return args
