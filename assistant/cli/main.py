import argparse
import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from assistant import AssistantError
from assistant.agent.graph import assistant
from assistant.cli.check import check_services
from assistant.database.engine import pooled_connections
from assistant.database.session import exclusive
from assistant.models.errors import SERVICE_ERRORS, error_message
from assistant.models.settings import read_settings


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
            async with pooled_connections(), assistant(root, deepseek=args.deepseek) as app:
                await interact(app)
    except SERVICE_ERRORS as error:
        print(f"助理启动失败，{error_message(error)}", file=sys.stderr)
        return 1
    return 0
