"""Web onboarding state stored alongside the account's model configuration."""

import hashlib
import json

from langchain_core.messages import HumanMessage

from assistant import AssistantError
from assistant.model import Usage, chat_model
from assistant.outbound import chat_http
from assistant.settings import service

LIMITS = {
    "assistantName": 24,
    "userName": 32,
    "background": 400,
    "goals": 400,
    "communicationStyle": 200,
}


def signature(saved):
    return hashlib.sha256(
        json.dumps(service("LLM", saved=saved), sort_keys=True).encode()
    ).hexdigest()


def view(saved):
    state = saved.get("WEB_PROFILE", {})
    return {
        "fields": state.get("fields", {**dict.fromkeys(LIMITS, ""), "assistantName": "夸夸"}),
        "step": state.get("step", 1),
        "completed": state.get("version") == 1,
        "tested": state.get("tested") == signature(saved),
    }


async def test_connection(saved):
    async with chat_http(saved) as http:
        model = chat_model(settings=saved, http=http)
        reply = await Usage(model).ask("check", [HumanMessage("你好，请只回复一句简短的问候。")])
        if not reply.text.strip():
            raise AssistantError("模型未返回文字，请检查对话模型")


def update(saved, data):
    state = saved.setdefault("WEB_PROFILE", {})
    if data.get("guided") and state.get("version") == 1:
        return
    fields = data.get("fields")
    step = data.get("step")
    if not isinstance(fields, dict) or type(step) is not int or not 1 <= step <= 9:
        raise AssistantError("引导资料格式无效")
    values = {}
    for name, limit in LIMITS.items():
        value = fields.get(name)
        if not isinstance(value, str) or len(value) > limit:
            raise AssistantError("个人资料格式或长度无效")
        values[name] = value.strip()
    values["assistantName"] = values["assistantName"] or "夸夸"
    if data.get("restart") is True:
        state.clear()
        step = 1
    if not state.get("version") and step > 2 and not values["userName"]:
        raise AssistantError("请填写你的称呼")
    state.update(fields=values, step=step)


def complete(saved):
    current = view(saved)
    if not current["tested"]:
        raise AssistantError("请先测试当前对话模型")
    if not current["fields"]["userName"]:
        raise AssistantError("请填写你的称呼")
    saved["WEB_PROFILE"]["version"] = 1
