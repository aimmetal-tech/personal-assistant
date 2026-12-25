import os
import shutil
import socket
import subprocess
import webbrowser
from contextlib import (
    suppress,
)

import uvicorn

from web import STATIC
from web.accounts.account import ROOT
from web.application.app import create_app
from web.auth.portal import portal


def main():
    if not (STATIC / "index.html").is_file():
        frontend = STATIC.parents[1] / "frontend"
        pnpm = shutil.which("pnpm")
        if not pnpm or not frontend.is_dir():
            raise SystemExit("缺少网页构建产物，请在源码目录安装 Node.js 24 和 pnpm")
        subprocess.run([pnpm, "install", "--frozen-lockfile"], cwd=frontend, check=True)
        subprocess.run([pnpm, "build"], cwd=frontend, check=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        host = "127.0.0.1:" + str(sock.getsockname()[1])
        url = f"http://{host}/"
        server = uvicorn.Server(
            uvicorn.Config(create_app(host), access_log=False, proxy_headers=False)
        )
        print(f"私人助理  {url}  ·  Ctrl+C 退出", flush=True)
        webbrowser.open(url)
        with suppress(KeyboardInterrupt):
            server.run(sockets=[sock])


def production():
    app = portal(ROOT, os.environ["PUBLIC_ORIGIN"], create_app(None, root=ROOT))
    uvicorn.run(app, host="0.0.0.0", port=8080, access_log=False, proxy_headers=False)
