import argparse
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from desk_tools import (
    calculate,
    check_stock,
    draft_email,
    get_order,
    list_orders,
    search_catalog,
    search_policies,
)

POLICIES_DIR = Path("D:/policies")

# Scope map for HTTP transport enforcement
TOOL_SCOPES: dict[str, str] = {
    "get_order": "read",
    "list_orders": "read",
    "check_stock": "read",
    "search_catalog": "read",
    "calculate": "read",
    "search_policies": "read",
    "draft_email": "write",
}

# Token -> granted scopes
TOKENS: dict[str, set[str]] = {
    "dev-read-token": {"read"},
    "dev-admin-token": {"read", "write"},
}

mcp = MCPServer("meridian-ops")


@mcp.tool(
    annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True),
    structured_output=True,
)
def mcp_get_order(order_id: str) -> dict[str, Any]:
    """Fetch order details and line items by order ID."""
    return get_order(order_id=order_id)


@mcp.tool(
    annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True),
    structured_output=True,
)
def mcp_list_orders(company: str | None = None, status: str | None = None) -> dict[str, Any]:
    """List orders filtered by company and/or status."""
    return list_orders(company=company, status=status)


@mcp.tool(
    annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True),
    structured_output=True,
)
def mcp_check_stock(sku: str) -> dict[str, Any]:
    """Check inventory stock level for a SKU."""
    return check_stock(sku=sku)


@mcp.tool(
    annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True),
    structured_output=True,
)
def mcp_search_catalog(query: str) -> dict[str, Any]:
    """Search product catalog for matching items and pricing."""
    return search_catalog(query=query)


@mcp.tool(
    annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True),
    structured_output=True,
)
def mcp_calculate(expression: str) -> dict[str, Any]:
    """Evaluate a safe arithmetic expression."""
    return calculate(expression=expression)


@mcp.tool(
    annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True),
    structured_output=True,
)
def mcp_search_policies(query: str, k: int = 4) -> dict[str, Any]:
    """Search policy documents for rules on delays, backorders, refunds, or SLAs."""
    return search_policies(query=query, k=k)


@mcp.tool(
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
    structured_output=True,
)
def mcp_draft_email(to: str, subject: str, body: str) -> dict[str, Any]:
    """Save an email draft to outbox/ without sending external email."""
    return draft_email(to=to, subject=subject, body=body)


PUBLIC_TO_INTERNAL: dict[str, str] = {
    "mcp_get_order": "get_order",
    "mcp_list_orders": "list_orders",
    "mcp_check_stock": "check_stock",
    "mcp_search_catalog": "search_catalog",
    "mcp_calculate": "calculate",
    "mcp_search_policies": "search_policies",
    "mcp_draft_email": "draft_email",
}


@mcp.resource("policy://all")
def list_policy_files() -> str:
    """List available Meridian policy documents."""
    if not POLICIES_DIR.exists():
        return json.dumps({"files": []})
    files = sorted(p.name for p in POLICIES_DIR.glob("*.md"))
    return json.dumps({"policies_dir": str(POLICIES_DIR), "files": files}, indent=2)


@mcp.resource("policy://{filename}")
def read_policy_file(filename: str) -> str:
    """Read a single policy markdown file by name."""
    safe_name = Path(filename).name
    path = POLICIES_DIR / safe_name
    if not path.exists() or not path.is_file():
        return f"Policy document not found: {safe_name}"
    return path.read_text(encoding="utf-8")


@mcp.prompt(name="delay-apology")
def delay_apology_prompt(company: str, min_delay_days: int = 5) -> str:
    """Generate a structured operational prompt for delayed order triage and apology drafting."""
    return (
        f"Check orders for {company} delayed more than {min_delay_days} days. "
        "Verify item stock status, cite the relevant policy clause, and save an apology draft "
        "to outbox/ without sending."
    )


def _authorize(authorization: str | None, tool_name: str | None) -> set[str]:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Bearer token")
    token = authorization.removeprefix("Bearer ").strip()
    scopes = TOKENS.get(token)
    if not scopes:
        raise HTTPException(status_code=403, detail="Unknown token")

    if tool_name:
        internal_name = PUBLIC_TO_INTERNAL.get(tool_name, tool_name)
        required_scope = TOOL_SCOPES.get(internal_name, "read")
        if required_scope not in scopes:
            raise HTTPException(
                status_code=403,
                detail=f"Scope '{required_scope}' required for tool '{tool_name}'",
            )
    return scopes


def build_http_app() -> FastAPI:
    app = FastAPI(title="meridian-ops MCP")

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "server": "meridian-ops", "spec": "2026-07-28"}

    @app.post("/mcp")
    async def handle_mcp(
        request: Request,
        authorization: str | None = Header(default=None),
        mcp_method: str | None = Header(default=None, alias="Mcp-Method"),
        mcp_name: str | None = Header(default=None, alias="Mcp-Name"),
    ):
        body = await request.json()
        method = mcp_method or body.get("method")
        params = body.get("params") or {}
        tool_name = mcp_name or (params.get("name") if method == "tools/call" else None)

        _authorize(authorization, tool_name)
        rpc_id = body.get("id")

        if method == "tools/list":
            tools_meta = await mcp.list_tools()
            return JSONResponse({
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {
                    "tools": [t.model_dump(by_alias=True, exclude_none=True) for t in tools_meta],
                    "ttlMs": 60000,
                    "cacheScope": "global",
                },
            })

        if method == "tools/call":
            args = params.get("arguments") or {}
            res = await mcp.call_tool(tool_name, args)
            content_list = res.content if hasattr(res, "content") else res
            return JSONResponse({
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {
                    "resultType": "complete",
                    "content": [
                        c.model_dump(by_alias=True, exclude_none=True) if hasattr(c, "model_dump") else c
                        for c in content_list
                    ],
                },
            })

        if method == "resources/list":
            res_list = await mcp.list_resources()
            return JSONResponse({
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {
                    "resources": [r.model_dump(by_alias=True, exclude_none=True) for r in res_list],
                },
            })

        if method == "prompts/get":
            prompt_name = params.get("name")
            prompt_args = params.get("arguments") or {}
            rendered = await mcp.get_prompt(prompt_name, prompt_args)
            return JSONResponse({
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {
                    "resultType": "complete",
                    "messages": [m.model_dump(by_alias=True, exclude_none=True) for m in rendered.messages],
                },
            })

        return JSONResponse(
            {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32601, "message": f"Method not found: {method}"}},
            status_code=400,
        )

    return app


def main():
    parser = argparse.ArgumentParser(description="meridian-ops MCP server")
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8001)
    args = parser.parse_args()

    if args.transport == "stdio":
        mcp.run(transport="stdio")
    else:
        import uvicorn
        uvicorn.run(build_http_app(), host=args.host, port=args.port)


if __name__ == "__main__":
    main()