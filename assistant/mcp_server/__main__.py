import argparse
from pathlib import Path

from assistant.mcp_server.server import make_server

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("database", type=Path)
    make_server(parser.parse_args().database).run(transport="stdio")
