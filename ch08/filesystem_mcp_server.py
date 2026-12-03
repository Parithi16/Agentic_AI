import argparse
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations


def build_filesystem_server(allowed_dirs: list[str]) -> MCPServer:
    roots = [Path(d).resolve() for d in allowed_dirs]
    for r in roots:
        r.mkdir(parents=True, exist_ok=True)

    mcp = MCPServer("filesystem-third-party")

    def _resolve_safe(target: str) -> Path:
        candidate = Path(target)
        if not candidate.is_absolute():
            candidate = roots[0] / candidate
        resolved = candidate.resolve()
        for root in roots:
            try:
                resolved.relative_to(root)
                return resolved
            except ValueError:
                continue
        raise ValueError(f"Access denied outside allowed directories: {target}")

    @mcp.tool(
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True),
        structured_output=True,
    )
    def list_allowed_directories() -> dict[str, Any]:
        """List directories this filesystem server is permitted to access."""
        return {"allowed_directories": [str(r) for r in roots]}

    @mcp.tool(
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True),
        structured_output=True,
    )
    def list_directory(path: str = ".") -> dict[str, Any]:
        """List files and folders inside an allowed directory."""
        target = _resolve_safe(path)
        if not target.exists() or not target.is_dir():
            return {"error": "NOT_A_DIRECTORY", "path": str(target)}
        entries = [
            {
                "name": p.name,
                "type": "dir" if p.is_dir() else "file",
                "size": p.stat().st_size if p.is_file() else None,
            }
            for p in sorted(target.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
        ]
        return {"path": str(target), "entries": entries}

    @mcp.tool(
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True),
        structured_output=True,
    )
    def read_file(path: str, max_chars: int = 8000) -> dict[str, Any]:
        """Read UTF-8 text from a file inside an allowed directory."""
        target = _resolve_safe(path)
        if not target.exists() or not target.is_file():
            return {"error": "FILE_NOT_FOUND", "path": str(target)}
        text = target.read_text(encoding="utf-8", errors="replace")
        truncated = len(text) > max_chars
        return {
            "path": str(target),
            "truncated": truncated,
            "content": text[:max_chars],
        }

    @mcp.tool(
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False),
        structured_output=True,
    )
    def write_file(path: str, content: str, append: bool = False) -> dict[str, Any]:
        """Write or append UTF-8 text to a file inside an allowed directory."""
        target = _resolve_safe(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if append else "w"
        with target.open(mode, encoding="utf-8") as f:
            f.write(content)
        return {"path": str(target), "bytes_written": len(content.encode("utf-8")), "append": append}

    return mcp


def main() -> None:
    parser = argparse.ArgumentParser(description="Third-party filesystem MCP server (stdio)")
    parser.add_argument(
        "--allowed-dirs",
        nargs="+",
        default=["D:/ai_task/Agentic_AI/ch08/workspace", "D:/policies"],
    )
    args = parser.parse_args()
    server = build_filesystem_server(args.allowed_dirs)
    server.run(transport="stdio")


if __name__ == "__main__":
    main()