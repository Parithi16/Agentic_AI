import asyncio
import json
import re
import sys
import time
import urllib.error
import urllib.request
from contextlib import AsyncExitStack
from pathlib import Path
from types import SimpleNamespace

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from openai import BadRequestError, OpenAI, RateLimitError

AGENT_SYSTEM_MSG = (
    "You are Desk, an autonomous operations agent for Meridian Supply Co. "
    "Use discovered MCP tools step by step to check orders, stock, catalog, policies, "
    "and draft emails. Never guess live data or arithmetic. "
    "Cite policy chunks or resources when referencing rules."
)

MEMORY_FILE = Path("sessions/memory.jsonl")
WAIT_RE = re.compile(r"try again in ([\d.]+)s", re.I)


def load_saved_turns(limit: int = 12) -> list[dict]:
    if not MEMORY_FILE.exists():
        return []
    lines = MEMORY_FILE.read_text(encoding="utf-8").splitlines()[-limit:]
    turns: list[dict] = []
    for line in lines:
        try:
            turns.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return turns


def append_turn(role: str, content: str) -> None:
    MEMORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    with MEMORY_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"role": role, "content": content}) + "\n")


def _normalize_call(name: str, raw_args: str) -> tuple[str, str]:
    try:
        canonical = json.dumps(json.loads(raw_args or "{}"), sort_keys=True)
    except json.JSONDecodeError:
        canonical = (raw_args or "").strip()
    return (name, canonical)


def estimate_message_tokens(items: list[dict]) -> int:
    return sum(len(json.dumps(x)) // 4 + 4 for x in items)


def _stream_chat_with_retry(client: OpenAI, stream_text: bool = True, **kwargs):
    """Stream a chat completion with 429 retry, tool_calls reassembly, and usage capture."""
    for attempt in range(1, 6):
        content_parts: list[str] = []
        tool_calls_by_idx: dict[int, dict] = {}
        usage = None
        streamed_any = False

        try:
            try:
                stream = client.chat.completions.create(
                    stream=True,
                    stream_options={"include_usage": True},
                    **kwargs,
                )
            except BadRequestError:
                stream = client.chat.completions.create(stream=True, **kwargs)

            for chunk in stream:
                if getattr(chunk, "usage", None):
                    usage = chunk.usage

                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if not delta:
                    continue

                if delta.content:
                    content_parts.append(delta.content)
                    if stream_text:
                        sys.stdout.write(delta.content)
                        sys.stdout.flush()
                        streamed_any = True

                if delta.tool_calls:
                    for tc_delta in delta.tool_calls:
                        idx = tc_delta.index if tc_delta.index is not None else 0
                        entry = tool_calls_by_idx.setdefault(
                            idx,
                            {
                                "id": "",
                                "type": "function",
                                "function": {"name": "", "arguments": ""},
                            },
                        )
                        if tc_delta.id:
                            entry["id"] += tc_delta.id
                        if tc_delta.type:
                            entry["type"] = tc_delta.type
                        if tc_delta.function:
                            if tc_delta.function.name:
                                entry["function"]["name"] += tc_delta.function.name
                            if tc_delta.function.arguments:
                                entry["function"]["arguments"] += tc_delta.function.arguments

            if streamed_any:
                sys.stdout.write("\n")
                sys.stdout.flush()

            full_content = "".join(content_parts)
            assembled_calls = [
                SimpleNamespace(
                    id=tool_calls_by_idx[i]["id"] or f"call_{i}",
                    type="function",
                    function=SimpleNamespace(
                        name=tool_calls_by_idx[i]["function"]["name"],
                        arguments=tool_calls_by_idx[i]["function"]["arguments"],
                    ),
                )
                for i in sorted(tool_calls_by_idx)
            ]

            msg_dict = {
                "role": "assistant",
                "content": full_content if full_content or not assembled_calls else None,
            }
            if assembled_calls:
                msg_dict["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments,
                        },
                    }
                    for tc in assembled_calls
                ]

            return full_content, assembled_calls, msg_dict, usage

        except RateLimitError as e:
            if streamed_any:
                sys.stdout.write("\n")
                sys.stdout.flush()
            m = WAIT_RE.search(str(e))
            wait = float(m.group(1)) + 1.0 if m else 5.0 * attempt
            print(f"[rate limit] waiting {wait:.1f}s before retry {attempt}/5...")
            time.sleep(wait)

    raise RuntimeError("Exceeded max retries due to rate limits.")


class StatelessHttpMcpClient:
    """Stateless Streamable HTTP MCP client (2026-07-28) with Bearer token auth."""

    def __init__(self, url: str, token: str | None = None, timeout: float = 15.0):
        self.url = url
        self.token = token
        self.timeout = timeout

    def _post_rpc(self, method: str, params: dict | None = None, name: str | None = None) -> dict:
        payload = {
            "jsonrpc": "2.0",
            "id": int(time.time() * 1000) % 1_000_000_000,
            "method": method,
            "params": params or {},
        }
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2026-07-28",
            "Mcp-Method": method,
        }
        if name:
            headers["Mcp-Name"] = name
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        req = urllib.request.Request(
            self.url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")
            return {"error": {"code": e.code, "message": err_body or e.reason}}
        except Exception as e:
            return {"error": {"code": -32000, "message": str(e)}}

    async def list_tools(self) -> list[dict]:
        data = await asyncio.to_thread(self._post_rpc, "tools/list", {})
        if "error" in data:
            raise RuntimeError(f"HTTP tools/list failed ({self.url}): {data['error']}")
        return data.get("result", {}).get("tools", [])

    async def call_tool(self, name: str, arguments: dict) -> str:
        data = await asyncio.to_thread(
            self._post_rpc,
            "tools/call",
            {"name": name, "arguments": arguments},
            name,
        )
        if "error" in data:
            return json.dumps({"error": data["error"]})
        content = data.get("result", {}).get("content", [])
        return json.dumps(content)


async def _run_async(
    task: str,
    client: OpenAI,
    model: str,
    costs: dict[str, tuple[float, float]],
    config_path: str = "mcp_servers.json",
    max_steps: int = 15,
    max_tokens: int = 60000,
    max_cost: float = 0.05,
    max_seconds: float = 180.0,
    temperature: float = 0,
    stream: bool = True,
) -> tuple[str, dict]:
    cfg_file = Path(config_path)
    cfg = json.loads(cfg_file.read_text(encoding="utf-8")) if cfg_file.exists() else {"servers": []}

    stack = AsyncExitStack()
    stdio_sessions: dict[str, ClientSession] = {}
    http_clients: dict[str, StatelessHttpMcpClient] = {}
    openai_tools: list[dict] = []
    tool_to_target: dict[str, tuple[str, str, str]] = {}

    try:
        for srv in cfg.get("servers", []):
            srv_name = srv["name"]
            transport = srv.get("transport", "stdio")

            if transport == "stdio":
                cmd = srv["command"]
                if cmd in ("python", "python3"):
                    cmd = sys.executable
                params = StdioServerParameters(
                    command=cmd,
                    args=srv.get("args", []),
                    env=srv.get("env"),
                )
                read_stream, write_stream = await stack.enter_async_context(stdio_client(params))
                session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
                await session.initialize()
                stdio_sessions[srv_name] = session

                listed = await session.list_tools()
                for t in listed.tools:
                    exposed_name = f"{srv_name}__{t.name}"
                    tool_to_target[exposed_name] = ("stdio", srv_name, t.name)
                    schema = getattr(t, "input_schema", None) or getattr(t, "inputSchema", None) or {
                        "type": "object",
                        "properties": {},
                    }
                    openai_tools.append({
                        "type": "function",
                        "function": {
                            "name": exposed_name,
                            "description": f"[{srv_name}] {t.description or ''}",
                            "parameters": schema,
                        },
                    })

            elif transport == "http":
                http_cli = StatelessHttpMcpClient(url=srv["url"], token=srv.get("token"))
                http_clients[srv_name] = http_cli
                tools_meta = await http_cli.list_tools()
                for t in tools_meta:
                    orig_name = t["name"]
                    exposed_name = f"{srv_name}__{orig_name}"
                    tool_to_target[exposed_name] = ("http", srv_name, orig_name)
                    schema = t.get("inputSchema") or t.get("input_schema") or {
                        "type": "object",
                        "properties": {},
                    }
                    openai_tools.append({
                        "type": "function",
                        "function": {
                            "name": exposed_name,
                            "description": f"[{srv_name}] {t.get('description') or ''}",
                            "parameters": schema,
                        },
                    })

        prior_turns = load_saved_turns()
        messages: list[dict] = [{"role": "system", "content": AGENT_SYSTEM_MSG}]
        messages.extend(prior_turns)
        messages.append({"role": "user", "content": task})
        append_turn("user", task)

        connected_names = list(stdio_sessions.keys()) + list(http_clients.keys())
        startup_tokens = estimate_message_tokens(messages) + estimate_message_tokens(openai_tools)
        print(
            f"[mcp] connected servers: {connected_names} | "
            f"tools: {len(openai_tools)} | startup ~{startup_tokens} tok"
        )

        t0 = time.time()
        seen_calls: set[tuple[str, str]] = set()
        total_in = 0
        total_out = 0
        in_rate, out_rate = costs.get(model, (0.50, 1.50))
        stop_reason = None
        steps_run = 0

        for step in range(1, max_steps + 1):
            steps_run = step
            elapsed = time.time() - t0
            total_tok = total_in + total_out
            total_cost = (total_in * in_rate + total_out * out_rate) / 1_000_000

            if elapsed >= max_seconds:
                stop_reason = f"wall-clock timeout ({elapsed:.1f}s >= {max_seconds}s)"
                break
            if total_tok >= max_tokens:
                stop_reason = f"token budget ({total_tok} >= {max_tokens})"
                break
            if total_cost >= max_cost:
                stop_reason = f"cost budget (${total_cost:.5f} >= ${max_cost:.5f})"
                break

            full_text, tool_calls, msg_dict, usage = _stream_chat_with_retry(
                client,
                stream_text=stream,
                model=model,
                messages=messages,
                tools=openai_tools or None,
                tool_choice="auto" if openai_tools else None,
                temperature=temperature,
            )
            step_in = usage.prompt_tokens if usage else 0
            step_out = usage.completion_tokens if usage else 0
            total_in += step_in
            total_out += step_out

            reply_text = (full_text or "").strip()
            if not tool_calls:
                append_turn("assistant", reply_text)
                print(
                    f"[step {step}] DONE | tok: {step_in}/{step_out} | "
                    f"total: {total_in + total_out} tok | {time.time() - t0:.1f}s"
                )
                return ("" if stream else reply_text), {
                    "steps": steps_run,
                    "stop_reason": "completed",
                    "in_tok": total_in,
                    "out_tok": total_out,
                    "elapsed": time.time() - t0,
                }

            messages.append(msg_dict)
            duplicate_hit = False

            for tc in tool_calls:
                exposed_name = tc.function.name
                raw_args = tc.function.arguments or "{}"
                sig = _normalize_call(exposed_name, raw_args)
                if sig in seen_calls:
                    print(f"[step {step}] LOOP DETECTED: {exposed_name}({raw_args})")
                    stop_reason = f"duplicate tool call: {exposed_name}({raw_args})"
                    duplicate_hit = True
                    break
                seen_calls.add(sig)

                if exposed_name not in tool_to_target:
                    result_text = json.dumps({"error": "UNKNOWN_TOOL", "tool": exposed_name})
                else:
                    kind, srv_name, orig_tool = tool_to_target[exposed_name]
                    parsed_args = json.loads(raw_args) if raw_args.strip() else {}
                    if kind == "stdio":
                        tool_res = await stdio_sessions[srv_name].call_tool(orig_tool, parsed_args)
                        result_text = json.dumps([
                            c.model_dump(by_alias=True, exclude_none=True)
                            for c in tool_res.content
                        ])
                    else:
                        result_text = await http_clients[srv_name].call_tool(orig_tool, parsed_args)

                print(
                    f"[step {step}] {exposed_name}({raw_args}) -> {len(result_text)} chars "
                    f"| tok: {step_in}/{step_out}"
                )
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": result_text,
                })

            if duplicate_hit:
                messages.pop()
                break
        else:
            stop_reason = f"max steps ({max_steps})"

        print(f"[STOP] {stop_reason}")
        messages.append({
            "role": "system",
            "content": (
                f"Stopped early due to: {stop_reason}. Do NOT call any tools. "
                "Report clearly what was completed and what remains unfinished."
            ),
        })
        try:
            final_text, _, _, final_usage = _stream_chat_with_retry(
                client,
                stream_text=stream,
                model=model,
                messages=messages,
                temperature=temperature,
            )
            if final_usage:
                total_in += final_usage.prompt_tokens or 0
                total_out += final_usage.completion_tokens or 0
            reply = (final_text or "").strip()
        except BadRequestError:
            reply = ""

        if not reply:
            reply = f"Stopped early ({stop_reason}). Review the trace above for partial results."
        append_turn("assistant", reply)
        return ("" if stream else reply), {
            "steps": steps_run,
            "stop_reason": stop_reason,
            "in_tok": total_in,
            "out_tok": total_out,
            "elapsed": time.time() - t0,
        }
    finally:
        await stack.aclose()


def run_agent(
    task: str,
    client: OpenAI,
    model: str,
    costs: dict[str, tuple[float, float]],
    max_steps: int = 15,
    max_tokens: int = 60000,
    max_cost: float = 0.05,
    max_seconds: float = 180.0,
    temperature: float = 0,
    config_path: str = "mcp_servers.json",
    stream: bool = True,
) -> tuple[str, dict]:
    return asyncio.run(
        _run_async(
            task=task,
            client=client,
            model=model,
            costs=costs,
            config_path=config_path,
            max_steps=max_steps,
            max_tokens=max_tokens,
            max_cost=max_cost,
            max_seconds=max_seconds,
            temperature=temperature,
            stream=stream,
        )
    )