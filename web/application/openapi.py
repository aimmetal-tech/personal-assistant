"""Export the HTTP contract without starting services or loading credentials."""

import json

from web.application.app import create_app
from web.auth import portal


def schema():
    app = create_app()
    app.include_router(portal.router)
    return app.openapi()


if __name__ == "__main__":
    print(json.dumps(schema(), ensure_ascii=False, sort_keys=True))
