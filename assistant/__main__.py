import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from assistant.graph import assistant


async def main():
    thread = "main"
    async with assistant(Path(".local/profile")) as app:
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
                except ValueError as error:
                    completed = [t for t in app.trace["tools"] if t["ok"] and "id" in t]
                    print(f"本轮中止，{error}。已确认的写入：{completed}")


if __name__ == "__main__":
    asyncio.run(main())
