import asyncio

from web.accounts.account import ROOT
from web.accounts.worker import schedule

if __name__ == "__main__":
    asyncio.run(schedule(ROOT))
