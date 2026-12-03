import argparse
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations


def build_server(name: str, prefix: str, count: int) -> MCPServer:
    mcp = MCPServer(name)

    def make_handler(idx: int):
        def handler(query: str = "", limit: int = 10) -> dict[str, Any]:
            return {"server": name, "tool_index": idx, "query": query, "limit": limit}

        handler.__name__ = f"{prefix}_op_{idx:02d}"
        handler.__doc__ = (
            f"Execute {prefix} operation {idx:02d} with query filter and result limit "
            f"for operations telemetry, inventory audits, and catalog reconciliation."
        )
        return handler

    for i in range(1, count + 1):
        mcp.tool(
            annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True),
            structured_output=True,
        )(make_handler(i))

    return mcp


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", required=True)
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--count", type=int, default=15)
    args = parser.parse_args()
    build_server(args.name, args.prefix, args.count).run(transport="stdio")


if __name__ == "__main__":
    main()