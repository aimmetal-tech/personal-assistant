import argparse
import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import httpx
from anthropic import AnthropicError
from langchain_core.messages import HumanMessage

from assistant import AssistantError
from assistant.embeddings import embedding_client
from assistant.graph import assistant
from assistant.model import Usage, chat_model
from assistant.settings import read_settings
from assistant.timeline import exclusive

SERVICE_ERRORS = (ValueError, AnthropicError, httpx.HTTPError, httpx.InvalidURL)


def error_message(error):
    # Remote responses and validation dumps can contain credentials or prompt text.
    if isinstance(error, AssistantError):
        return str(error)
    if isinstance(error, (AnthropicError, httpx.HTTPError)):
        status = getattr(error, "status_code", None) or getattr(
            getattr(error, "response", None), "status_code", None
        )
        if status:
            return f"服务请求失败（HTTP {status}），请核对地址、密钥和模型权限"
        return "无法完成服务请求，请检查网络和服务配置"
    return "服务配置或结构化返回值格式无效"


async def check_services(*, deepseek=False):
    """Probe fixed synthetic inputs, without opening a profile or executing tools."""
    failed = False
    try:
        usage = Usage(chat_model(deepseek=deepseek))
        tool = {
            "name": "confirm",
            "description": "确认连接测试",
            "input_schema": {
                "type": "object",
                "properties": {"value": {"type": "string", "enum": ["ok"]}},
                "required": ["value"],
            },
        }
        reply = await usage.ask(
            "check", [HumanMessage("请调用 confirm，参数 value 填 ok。")], [tool], "confirm"
        )
        if (
            len(reply.tool_calls) != 1
            or reply.tool_calls[0]["name"] != "confirm"
            or reply.tool_calls[0]["args"] != {"value": "ok"}
        ):
            raise AssistantError("未返回预期的工具调用")
        call = usage.calls[0]
        print(f"聊天检查通过，工具调用有效，输入 {call['input']}、输出 {call['output']} Token")
    except SERVICE_ERRORS as error:
        failed = True
        print(f"聊天检查失败，{error_message(error)}", file=sys.stderr)
    try:
        async with embedding_client() as client:
            vectors = await client.embed(["连接测试", "示例日程"])
            print(f"嵌入检查通过，返回 {len(vectors)} 条 {vectors.shape[1]} 维向量")
    except SERVICE_ERRORS as error:
        failed = True
        print(f"嵌入检查失败，{error_message(error)}", file=sys.stderr)
    return int(failed)


async def interact(app):
    thread = "main"
    print("私人助理 · /new 新会话  /resume ID 恢复  /trace 查看执行记录  /exit 退出")
    while True:
        try:
            text = (await asyncio.to_thread(input, f"[{thread}] > ")).strip()
        except EOFError:
            return
        if not text:
            continue
        if text == "/exit":
            return
        if text == "/new":
            thread = uuid4().hex[:12]
        elif text.startswith("/resume ") and text.split(maxsplit=1)[1].strip():
            thread = text.split(maxsplit=1)[1].strip()
        elif text == "/trace":
            print(json.dumps(app.trace, ensure_ascii=False, indent=2))
        else:
            day = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
            try:
                print(await app.turn(text, thread, day))
            except SERVICE_ERRORS as error:
                print(f"本轮中止，{error_message(error)}。")
                completed = [
                    f"{t['name']} #{t['id']}" for t in app.trace["tools"] if t["ok"] and "id" in t
                ]
                if completed:
                    print(
                        "已确认写入 "
                        + "、".join(completed)
                        + "。请用 /trace 核对，只补未完成步骤。"
                    )


async def main():
    parser = argparse.ArgumentParser(prog="python -m assistant", description="本地私人助理")
    parser.add_argument("--check", action="store_true", help="用合成内容检查聊天和嵌入接口后退出")
    parser.add_argument(
        "--deepseek", action="store_true", help="使用官方 DeepSeek Flash 和 DEEPSEEK_API_KEY"
    )
    args = parser.parse_args()
    if args.check:
        return await check_services(deepseek=args.deepseek)
    try:
        root = Path(".local/profile")
        with exclusive(root, "cli"):
            if read_settings().get("RESETTING"):
                raise AssistantError("请先打开原本机网页完成夸夸重置")
            async with assistant(root, deepseek=args.deepseek) as app:
                await interact(app)
    except SERVICE_ERRORS as error:
        print(f"助理启动失败，{error_message(error)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
