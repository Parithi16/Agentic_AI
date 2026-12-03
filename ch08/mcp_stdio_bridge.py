import argparse
import asyncio
import json
import sys
import urllib.error
import urllib.request


def _forward_rpc(url: str, token: str | None, payload: dict) -> dict:
    method = payload.get("method", "")
    params = payload.get("params") or {}
    tool_name = params.get("name") if method == "tools/call" else None

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2026-07-28",
        "Mcp-Method": method,
    }
    if tool_name:
        headers["Mcp-Name"] = tool_name
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        err_text = e.read().decode("utf-8", errors="replace")
        return {
            "jsonrpc": "2.0",
            "id": payload.get("id"),
            "error": {"code": e.code, "message": err_text or e.reason},
        }
    except Exception as e:
        return {
            "jsonrpc": "2.0",
            "id": payload.get("id"),
            "error": {"code": -32000, "message": str(e)},
        }


async def main() -> None:
    parser = argparse.ArgumentParser(description="Stdio-to-Stateless-HTTP MCP bridge")
    parser.add_argument("--url", default="http://127.0.0.1:8001/mcp")
    parser.add_argument("--token", default="dev-admin-token")
    args = parser.parse_args()

    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    protocol = asyncio.StreamReaderProtocol(reader)
    await loop.connect_read_pipe(lambda: protocol, sys.stdin)

    while True:
        line = await reader.readline()
        if not line:
            break
        text = line.decode("utf-8").strip()
        if not text:
            continue
        try:
            msg = json.loads(text)
            if msg.get("method") == "initialize":
                req_params = msg.get("params") or {}
                client_ver = req_params.get("protocolVersion", "2026-07-28")
                init_reply = {
                    "jsonrpc": "2.0",
                    "id": msg["id"],
                    "result": {
                        "protocolVersion": client_ver,
                        "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
                        "serverInfo": {"name": "meridian-ops-bridge", "version": "0.1.0"},
                    },
                }
                sys.stdout.write(json.dumps(init_reply) + "\n")
                sys.stdout.flush()
                continue
        except json.JSONDecodeError:
            continue

        # JSON-RPC notifications (no "id") do not expect a response line
        if "id" not in msg:
            continue

        reply = await asyncio.to_thread(_forward_rpc, args.url, args.token, msg)
        sys.stdout.write(json.dumps(reply) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    asyncio.run(main())