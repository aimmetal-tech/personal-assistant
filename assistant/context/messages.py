import json
import math

from langchain_core.messages import HumanMessage


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def estimate(text):
    # A local planning estimate. Billing and evaluation use provider counters.
    return math.ceil(len(text.encode("utf-8")) / 3) + 6


def turns(messages):
    result = []
    for message in messages:
        source = message.additional_kwargs.get("group")
        if (
            not result
            or isinstance(message, HumanMessage)
            or (source and source != result[-1][0].additional_kwargs.get("group"))
        ):
            result.append([])
        result[-1].append(message)
    return result


def render(group):
    return dump(
        [
            [
                m.type,
                m.content,
                *(
                    [m.tool_calls]
                    if m.type == "ai"
                    else [m.tool_call_id, m.status]
                    if m.type == "tool"
                    else []
                ),
            ]
            for m in group
        ]
    )
