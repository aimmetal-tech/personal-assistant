import asyncio

from assistant.cli.main import main

if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
