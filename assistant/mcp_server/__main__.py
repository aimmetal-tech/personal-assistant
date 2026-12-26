import argparse
from pathlib import Path

from assistant.mcp_server.server import make_server

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "profile", type=Path, help="助理资料目录（旧 tools.sqlite 参数只用于定位目录）"
    )
    profile = parser.parse_args().profile
    if profile.name == "tools.sqlite" and profile.parent.name != "users":
        profile = profile.parent
    make_server(profile).run(transport="stdio")
