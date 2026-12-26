"""Command line for the isolated, opt-in panel. See python -m evals.judge --help."""

import argparse
import asyncio
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

import httpx

from assistant import AssistantError
from assistant.database import StorageError
from assistant.models.settings import judge_panel, service
from evals.judge.calibration import calibration
from evals.judge.client import Endpoint
from evals.judge.report import report, usage
from evals.judge.rubric import PANEL
from evals.judge.runner import PRESETS, evaluate, inputs, prepare, review


def display(data):
    print(json.dumps(data, ensure_ascii=False, indent=2), flush=True)


async def check():
    endpoint = Endpoint.configured()
    item = calibration()[0][0]
    async with httpx.AsyncClient(timeout=90) as http:
        results = await asyncio.gather(*(review(http, endpoint, item, m) for m in endpoint.panel))
    for model, (result, _) in zip(endpoint.panel, results, strict=True):
        attempts = result["attempts"]
        display({"judge": model, "status": attempts[-1]["status"], **usage(attempts)})
    return int(any(result["ballot"] is None for result, _ in results))


async def run(args):
    config = service("JUDGE")
    panel = judge_panel(config.get("JUDGE_MODELS", PANEL))
    items, meta = inputs(args.preset, panel)
    display(
        {
            "preset": args.preset,
            "rubric_sha256": meta["rubric_sha256"],
            "panel": panel,
            "records": len(items),
            "expected_votes": len(items) * len(panel),
            "hard_failures": sum(bool(item.hard) for item in items),
            "groups": dict(Counter(f"{i.model}/{i.suite}/{i.mode}" for i in items)),
        }
    )
    if args.dry_run:
        return 0
    endpoint = Endpoint.configured(config)
    folder = prepare(meta, endpoint)
    print(folder, flush=True)
    valid = await evaluate(endpoint, items, folder, args.workers)
    stats = report(folder)
    display({k: v for k, v in stats.items() if k != "agreement"})
    return int(not valid)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m evals.judge")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="用一条合成样例实测三家裁判的结构化输出")
    batch = commands.add_parser("run", help="执行或续跑校准与正式盲评")
    batch.add_argument("--preset", choices=list(PRESETS), required=True)
    batch.add_argument("--workers", type=int, default=3, help="每个裁判的最大并发数")
    batch.add_argument("--dry-run", action="store_true", help="离线核验来源与预计票数")
    recount = commands.add_parser("report", help="离线重算现有评审，可导出脱敏表")
    recount.add_argument("--run", type=Path, required=True)
    recount.add_argument("--out", type=Path, help="尚未创建的输出目录")
    args = parser.parse_args(argv)
    try:
        if args.command == "report":
            display(report(args.run, args.out))
            return 0
        if args.command == "check":
            return asyncio.run(check())
        if args.workers < 1:
            parser.error("--workers 至少为 1")
        return asyncio.run(run(args))
    except AssistantError as exc:
        print(str(exc), file=sys.stderr)
    except FileExistsError:
        print("导出目录已存在，请另选新目录", file=sys.stderr)
    except FileNotFoundError:
        print("找不到原始运行或评审记录，仓库脱敏表不能还原原始回复", file=sys.stderr)
    except (
        OSError,
        StorageError,
        subprocess.CalledProcessError,
        KeyError,
        ValueError,
        IndexError,
        TypeError,
    ):
        print("评审清单、记录或运行环境校验失败，请检查源码与原始日志", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
