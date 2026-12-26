import os

import uvicorn

from web.accounts.account import ROOT
from web.application.app import create_app


def main():
    uvicorn.run(create_app(), host="127.0.0.1", port=8000, access_log=False, proxy_headers=False)


def production():
    app = create_app(root=ROOT, origin=os.environ["PUBLIC_ORIGIN"])
    uvicorn.run(app, host="0.0.0.0", port=8080, access_log=False, proxy_headers=False)
