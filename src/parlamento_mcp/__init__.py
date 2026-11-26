"""MCP server for the Assembleia da República's official records."""

import sys


def main() -> None:
    """Run the MCP server on stdio, or `parlamento-mcp refresh [LEGISLATURE]` to download and index the data."""
    arguments = sys.argv[1:]
    if arguments and arguments[0] == "refresh":
        from . import store

        legislature = arguments[1].upper() if len(arguments) > 1 else "XVII"
        print(f"indexed {legislature} at {store.ensure_database(legislature, force_refresh=True)}")
        return
    from .server import server

    server.run()
