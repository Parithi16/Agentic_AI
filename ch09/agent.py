import asyncio
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
from contextlib import AsyncExitStack
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from dotenv import load_dotenv
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from openai import APIError, BadRequestError, OpenAI, RateLimitError

from extensions import (
    CUSTOMER_MEMORY_TOOL_DEF,
    SEARCH_TOOLS_TOOL_DEF,
    UPDATE_NOTES_TOOL_DEF,
    CustomerMemoryStore,
    NotesScratchpad,
    PromptCacheMeter,
    ToolCatalog,
)

load_dotenv()

DEFAULT_COSTS: dict[str, tuple[float, float]] = {
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "openai/gpt-oss-20b": (0.075, 0.30),
    "openai/gpt-oss-120b": (0.15, 0.60),
}

AGENT_SYSTEM_MSG = (
    "You are Desk, an autonomous supply-chain operations agent for Meridian Supply Co. "
    "Use desk__search_tools to load relevant MCP tools on demand rather than guessing. "
    "Use desk__update_notes to record progress, IDs, and decisions in notes.md. "
    "Use desk__customer_memory to read, write, or update per-customer facts (never store secrets or card numbers). "
    "Use desk__read_artifact with offset and limit to paginate large spilled outputs. "
    "Cite policy chunks or resources when referencing rules."
)

CHAPTER_DIR = Path(__file__).resolve().parent
SESSION_DIR = CHAPTER_DIR / "sessions"
MEMORY_FILE = SESSION_DIR / "memory.jsonl"
ARTIFACTS_DIR = SESSION_DIR / "artifacts"
NOTES_FILE = SESSION_DIR / "notes.md"
CUSTOMER_MEMORY_DIR = SESSION_DIR / "customer_memory"
WAIT_RE = re.compile(r"try again in ([\d.]+)s", re.I)

READ_ARTIFACT_TOOL_DEF: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "desk__read_artifact",
        "description": (
            "Read a paginated slice of a large tool output spilled to disk. "
            "Pass artifact_id, offset, and limit."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "artifact_id": {"type": "string", "description": "Artifact ID from a spilled tool result"},
                "offset": {"type": "integer", "description": "Character offset to start reading from", "default": 0},
                "limit": {"type": "integer", "description": "Max characters to return", "default": 1500},
            },
            "required": ["artifact_id"],
        },
    },
}

COMPACT_SYSTEM_MSG = (
    "You compact older agent turns into a structured working state summary. "
    "Always preserve:\n"
    "- GOAL: original user objective and standing constraints from step 1\n"
    "- DECISIONS: confirmed facts, choices, and policy findings\n"
    "- OPEN_ITEMS: remaining tasks or pending tool checks\n"
    "- IDS: order IDs, SKUs, customers, emails, file paths, and artifact IDs\n"
    "Drop verbose raw JSON dumps and superseded intermediate chatter."
)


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
        f.write(json.dumps({"role": role, "content": content}, ensure_ascii=False) + "\n")


def _normalize_call(name: str, raw_args: str) -> tuple[str, str]:
    try:
        canonical = json.dumps(json.loads(raw_args or "{}"), sort_keys=True)
    except json.JSONDecodeError:
        canonical = (raw_args or "").strip()
    return (name, canonical)


def estimate_message_tokens(items: list[dict] | None) -> int:
    if not items:
        return 0
    return sum(len(json.dumps(x, ensure_ascii=False, default=str)) // 4 + 4 for x in items)


def _create_chat_completion_safe(client: OpenAI, **kwargs):
    """Call chat.completions.create, retrying without temperature if unsupported."""
    call_kwargs = dict(kwargs)
    if call_kwargs.get("temperature") is None:
        call_kwargs.pop("temperature", None)
    try:
        return client.chat.completions.create(**call_kwargs)
    except BadRequestError as err:
        err_text = str(err).lower()
        if "temperature" in call_kwargs and "temperature" in err_text:
            call_kwargs.pop("temperature", None)
            return client.chat.completions.create(**call_kwargs)
        raise


class ArtifactStore:
    """Writes large tool outputs to disk and serves paginated slices."""

    def __init__(self, base_dir: Path, run_id: str):
        self.run_id = run_id
        self.dir = base_dir / run_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self._paths: dict[str, Path] = {}

    def spill_if_large(
        self,
        tool_name: str,
        step: int,
        payload_text: str,
        inline_limit_chars: int = 1200,
    ) -> tuple[str, str | None]:
        if len(payload_text) <= inline_limit_chars:
            return payload_text, None

        artifact_id = f"art_{step:02d}_{uuid.uuid4().hex[:8]}"
        out_path = self.dir / f"{artifact_id}_{tool_name}.txt"
        out_path.write_text(payload_text, encoding="utf-8")
        self._paths[artifact_id] = out_path

        wrapped = {
            "status": "spilled_to_artifact",
            "artifact_id": artifact_id,
            "total_chars": len(payload_text),
            "preview": payload_text[:450],
            "read_instruction": (
                f"Call desk__read_artifact(artifact_id='{artifact_id}', offset=0, limit=1500) to read more."
            ),
        }
        return json.dumps(wrapped, ensure_ascii=False), artifact_id

    def read_slice(self, artifact_id: str, offset: int = 0, limit: int = 1500) -> str:
        path = self._paths.get(artifact_id)
        if not path:
            matches = list(self.dir.glob(f"{artifact_id}*.txt"))
            path = matches[0] if matches else None

        if not path or not path.exists():
            return json.dumps({"error": "ARTIFACT_NOT_FOUND", "artifact_id": artifact_id})

        raw = path.read_text(encoding="utf-8", errors="replace")
        start = max(0, offset)
        size = max(1, min(limit, 8000))
        chunk = raw[start : start + size]
        next_offset = start + len(chunk)
        has_more = next_offset < len(raw)

        return json.dumps(
            {
                "artifact_id": artifact_id,
                "offset": start,
                "returned_chars": len(chunk),
                "total_chars": len(raw),
                "has_more": has_more,
                "next_offset": next_offset if has_more else None,
                "content": chunk,
            },
            ensure_ascii=False,
        )


class BudgetMeter:
    """Computes per-step token breakdown across system, tools, history, and tool results."""

    @staticmethod
    def measure(messages: list[dict], tools: list[dict] | None) -> dict[str, int]:
        system_tok = 0
        history_tok = 0
        tool_res_tok = 0

        for m in messages:
            role = m.get("role")
            tok = estimate_message_tokens([m])
            if role == "system":
                system_tok += tok
            elif role == "tool":
                tool_res_tok += tok
            else:
                history_tok += tok

        tools_tok = estimate_message_tokens(tools) if tools else 0
        est_tot = system_tok + tools_tok + history_tok + tool_res_tok
        return {
            "system_tok": system_tok,
            "tools_tok": tools_tok,
            "history_tok": history_tok,
            "tool_res_tok": tool_res_tok,
            "est_tot": est_tot,
        }


def _compact_history(
    client: OpenAI,
    model: str,
    messages: list[dict],
    keep_recent: int = 4,
) -> tuple[list[dict], bool]:
    """Summarizes older turns while preserving goal, decisions, open items, and IDs."""
    if len(messages) <= 1 + keep_recent + 1:
        return messages, False

    system_msg = messages[0]
    first_turn = messages[1]
    cut_idx = len(messages) - keep_recent
    older_turns = messages[2:cut_idx]
    recent_turns = messages[cut_idx:]

    sanitized_older: list[dict] = []
    for m in older_turns:
        item = dict(m)
        if item.get("role") == "tool" and isinstance(item.get("content"), str) and len(item["content"]) > 500:
            item["content"] = item["content"][:500] + "... [trimmed during compaction]"
        sanitized_older.append(item)

    summary_resp = _create_chat_completion_safe(
        client,
        model=model,
        temperature=1,
        messages=[
            {"role": "system", "content": COMPACT_SYSTEM_MSG},
            {
                "role": "user",
                "content": (
                    f"INITIAL_TURN:\n{json.dumps(first_turn, ensure_ascii=False, default=str)}\n\n"
                    f"OLDER_TURNS:\n{json.dumps(sanitized_older, ensure_ascii=False, default=str)}"
                ),
            },
        ],
    )
    summary_text = (summary_resp.choices[0].message.content or "").strip()

    compacted_msg = {
        "role": "assistant",
        "content": f"[COMPACTED STATE]\n{summary_text}",
    }
    return [system_msg, first_turn, compacted_msg, *recent_turns], True


def _supported_reasoning_effort(error_message: str) -> str | None:
    """Return the lowest effort named by a model's unsupported-value error."""
    match = re.search(r"supported values are:\s*([^\n.]+)", error_message, re.I)
    if not match:
        return None
    values = [value.lower() for value in re.findall(r"'([^']+)'", match.group(1))]
    for preferred in ("low", "none", "minimal", "medium", "high", "xhigh"):
        if preferred in values:
            return preferred
    return values[0] if values else None


def _responses_tool_fallback(
    client: OpenAI,
    request: dict[str, Any],
    stream_text: bool,
    reasoning_effort: str = "none",
):
    """Run a tool-enabled turn through Responses when Chat Completions rejects it."""
    response_input: list[dict[str, Any]] = []
    seen_call_ids: set[str] = set()

    for idx_m, message in enumerate(request.get("messages", [])):
        role = message.get("role")
        if role == "tool":
            call_id = (message.get("tool_call_id") or "").strip()
            if call_id and call_id in seen_call_ids:
                response_input.append({
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": str(message.get("content", "")),
                })
            continue

        if role == "assistant" and message.get("tool_calls"):
            if message.get("content"):
                response_input.append({"role": "assistant", "content": message["content"]})
            for idx_c, call in enumerate(message["tool_calls"]):
                fn = call.get("function", {})
                call_id = (call.get("id") or f"call_{idx_m}_{idx_c}").strip()
                fn_name = (fn.get("name") or "").strip()
                if not fn_name:
                    continue
                seen_call_ids.add(call_id)
                response_input.append({
                    "type": "function_call",
                    "call_id": call_id,
                    "name": fn_name,
                    "arguments": fn.get("arguments") or "{}",
                })
            continue

        response_input.append({"role": role, "content": message.get("content", "")})

    response_tools = []
    for tool in request.get("tools", []):
        fn = tool.get("function", {})
        response_tools.append({
            "type": "function",
            "name": fn.get("name"),
            "description": fn.get("description", ""),
            "parameters": fn.get("parameters", {"type": "object", "properties": {}}),
        })

    response = client.responses.create(
        model=request["model"],
        input=response_input,
        tools=response_tools,
        tool_choice=request.get("tool_choice", "auto"),
        reasoning={"effort": reasoning_effort},
    )

    text_parts: list[str] = []
    calls: list[SimpleNamespace] = []
    for item in getattr(response, "output", []) or []:
        if getattr(item, "type", None) == "message":
            for content in getattr(item, "content", []) or []:
                if getattr(content, "type", None) == "output_text":
                    text_parts.append(getattr(content, "text", "") or "")
        elif getattr(item, "type", None) == "function_call":
            calls.append(SimpleNamespace(
                id=getattr(item, "call_id", "") or f"call_{len(calls)}",
                type="function",
                function=SimpleNamespace(
                    name=getattr(item, "name", ""),
                    arguments=getattr(item, "arguments", "{}"),
                ),
            ))

    full_text = "".join(text_parts)
    if stream_text and full_text:
        sys.stdout.write(full_text + "\n")
        sys.stdout.flush()
    msg_dict = {
        "role": "assistant",
        "content": full_text if full_text or not calls else None,
    }
    if calls:
        msg_dict["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.function.name,
                    "arguments": call.function.arguments,
                },
            }
            for call in calls
        ]

    response_usage = getattr(response, "usage", None)
    usage = SimpleNamespace(
        prompt_tokens=getattr(response_usage, "input_tokens", 0) if response_usage else 0,
        completion_tokens=getattr(response_usage, "output_tokens", 0) if response_usage else 0,
    )
    return full_text, calls, msg_dict, usage


def _stream_chat_with_retry(client: OpenAI, stream_text: bool = True, **kwargs):
    """Stream a chat completion with 429 retry, tool_calls reassembly, and usage capture."""
    req_kwargs = dict(kwargs)
    if req_kwargs.get("temperature") is None:
        req_kwargs.pop("temperature", None)
    if req_kwargs.get("tools") and "reasoning_effort" not in req_kwargs:
        req_kwargs["reasoning_effort"] = "none"

    for attempt in range(1, 6):
        content_parts: list[str] = []
        tool_calls_by_idx: dict[int, dict] = {}
        usage = None
        streamed_any = False

        try:
            try:
                stream = _create_chat_completion_safe(
                    client,
                    stream=True,
                    stream_options={"include_usage": True},
                    **req_kwargs,
                )
            except BadRequestError as e:
                err_msg = str(e).lower()
                retry_kwargs = dict(req_kwargs)
                if "temperature" in retry_kwargs and "temperature" in err_msg:
                    retry_kwargs.pop("temperature", None)
                supported_effort = _supported_reasoning_effort(err_msg)
                if supported_effort:
                    retry_kwargs["reasoning_effort"] = supported_effort

                parameter_unsupported = any(
                    marker in err_msg
                    for marker in ("unsupported parameter", "unknown parameter", "unrecognized parameter")
                )
                if "reasoning_effort" in retry_kwargs and parameter_unsupported:
                    retry_kwargs.pop("reasoning_effort", None)
                try:
                    stream = _create_chat_completion_safe(client, stream=True, **retry_kwargs)
                except BadRequestError as retry_error:
                    retry_message = str(retry_error).lower()
                    if "temperature" in retry_kwargs and "temperature" in retry_message:
                        retry_kwargs.pop("temperature", None)
                        stream = _create_chat_completion_safe(client, stream=True, **retry_kwargs)
                    elif retry_kwargs.get("tools") and "reasoning_effort" in retry_message:
                        effort = _supported_reasoning_effort(retry_message) or retry_kwargs.get(
                            "reasoning_effort", "none"
                        )
                        return _responses_tool_fallback(client, retry_kwargs, stream_text, effort)
                    else:
                        raise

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
    max_cost: float = 0.25,
    max_seconds: float = 600.0,
    temperature: float = 1,
    stream: bool = True,
    compact_after_tokens: int | None = None,
    inline_limit_chars: int = 1200,
    max_same_call: int = 3,
) -> tuple[str, dict]:
    compact_threshold = (
        compact_after_tokens
        if compact_after_tokens is not None
        else int(os.environ.get("DESK_COMPACT_AFTER", "12000"))
    )

    cfg_file = Path(config_path)
    if not cfg_file.is_absolute():
        cfg_file = CHAPTER_DIR / cfg_file
    cfg = json.loads(cfg_file.read_text(encoding="utf-8")) if cfg_file.exists() else {"servers": []}

    run_id = f"run_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    artifacts = ArtifactStore(ARTIFACTS_DIR, run_id=run_id)
    scratchpad = NotesScratchpad(NOTES_FILE)
    customer_mem = CustomerMemoryStore(CUSTOMER_MEMORY_DIR)
    meter = BudgetMeter()
    in_rate, out_rate = costs.get(model, (0.50, 1.50))
    cache_meter = PromptCacheMeter(price_per_1m_in=in_rate)

    stack = AsyncExitStack()
    stdio_sessions: dict[str, ClientSession] = {}
    http_clients: dict[str, StatelessHttpMcpClient] = {}
    discovered_tools: list[dict] = []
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
                    discovered_tools.append({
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
                    discovered_tools.append({
                        "type": "function",
                        "function": {
                            "name": exposed_name,
                            "description": f"[{srv_name}] {t.get('description') or ''}",
                            "parameters": schema,
                        },
                    })

        core_tools = [
            READ_ARTIFACT_TOOL_DEF,
            SEARCH_TOOLS_TOOL_DEF,
            UPDATE_NOTES_TOOL_DEF,
            CUSTOMER_MEMORY_TOOL_DEF,
        ]
        core_names = {t["function"]["name"] for t in core_tools}
        catalog = ToolCatalog(all_tools=[*discovered_tools, *core_tools], always_active_names=core_names)
        active_tools = catalog.get_active_tools()

        prior_turns = load_saved_turns()
        messages: list[dict] = [{"role": "system", "content": AGENT_SYSTEM_MSG}]
        messages.extend(prior_turns)
        messages.append({"role": "user", "content": task})
        append_turn("user", task)

        connected_names = list(stdio_sessions.keys()) + list(http_clients.keys())
        startup_tokens = meter.measure(messages, active_tools)["est_tot"]
        print(
            f"[mcp] connected servers: {connected_names} | "
            f"catalog tools: {len(discovered_tools)} (active: {catalog.active_count}) | "
            f"startup ~{startup_tokens} tok | run: {run_id}"
        )

        t0 = time.time()
        call_counts: dict[tuple[str, str], int] = {}
        last_call_sig: tuple[str, str] | None = None
        total_in = 0
        total_out = 0
        compactions = 0
        spilled = 0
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

            b = meter.measure(messages, active_tools)
            if b["est_tot"] >= compact_threshold:
                messages, did_compact = _compact_history(client, model, messages, keep_recent=4)
                if did_compact:
                    compactions += 1
                    notes_snapshot = scratchpad.read().strip()
                    if notes_snapshot:
                        messages.append({
                            "role": "user",
                            "content": f"[RE-READ notes.md AFTER COMPACTION]\n{notes_snapshot[-3000:]}",
                        })
                    b = meter.measure(messages, active_tools)
                    print(f"[step {step}] COMPACTED (#{compactions}) + notes.md -> est {b['est_tot']} tok")

            print(
                f"[budget step {step}] sys:{b['system_tok']} tools:{b['tools_tok']} "
                f"hist:{b['history_tok']} tool_res:{b['tool_res_tok']} est_tot:{b['est_tot']}"
            )

            full_text, tool_calls, msg_dict, usage = _stream_chat_with_retry(
                client,
                stream_text=stream,
                model=model,
                messages=messages,
                tools=active_tools,
                tool_choice="auto",
                temperature=temperature,
            )
            step_in = usage.prompt_tokens if usage else 0
            step_out = usage.completion_tokens if usage else 0
            total_in += step_in
            total_out += step_out
            cache_meter.record(
                prompt_tokens=step_in,
                usage=usage,
                prefix_tokens=b["system_tok"] + b["tools_tok"],
                step=step,
            )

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
                    "compactions_run": compactions,
                    "spilled_artifacts": spilled,
                    "cache_savings": cache_meter.savings_summary(),
                    "elapsed": time.time() - t0,
                }

            messages.append(msg_dict)
            duplicate_hit = False

            for tc in tool_calls:
                exposed_name = tc.function.name
                raw_args = tc.function.arguments or "{}"
                sig = _normalize_call(exposed_name, raw_args)
                next_count = call_counts.get(sig, 0) + 1
                if sig == last_call_sig or next_count > max_same_call:
                    print(f"[step {step}] LOOP DETECTED: {exposed_name}({raw_args})")
                    stop_reason = f"repeated tool call: {exposed_name}({raw_args})"
                    duplicate_hit = True
                    break
                call_counts[sig] = next_count
                last_call_sig = sig

                try:
                    parsed_args = json.loads(raw_args) if raw_args.strip() else {}
                except json.JSONDecodeError:
                    parsed_args = {}

                if exposed_name == "desk__read_artifact":
                    result_text = artifacts.read_slice(
                        artifact_id=str(parsed_args.get("artifact_id", "")),
                        offset=int(parsed_args.get("offset", 0)),
                        limit=int(parsed_args.get("limit", 1500)),
                    )
                elif exposed_name == "desk__search_tools":
                    search_res = catalog.search_and_load(
                        query=str(parsed_args.get("query", "")),
                        max_results=int(parsed_args.get("max_results", 8)),
                    )
                    active_tools = catalog.get_active_tools()
                    result_text = json.dumps(search_res, ensure_ascii=False)
                elif exposed_name == "desk__update_notes":
                    note_res = scratchpad.update(
                        section=str(parsed_args.get("section", "Progress")),
                        content=str(parsed_args.get("content", "")),
                        mode=str(parsed_args.get("mode", "append")),
                    )
                    result_text = json.dumps(note_res, ensure_ascii=False)
                elif exposed_name == "desk__customer_memory":
                    mem_res = customer_mem.execute(
                        action=str(parsed_args.get("action", "read")),
                        customer_id=str(parsed_args.get("customer_id", "")),
                        key=parsed_args.get("key"),
                        value=parsed_args.get("value"),
                    )
                    result_text = json.dumps(mem_res, ensure_ascii=False, default=str)
                elif exposed_name not in tool_to_target:
                    result_text = json.dumps({"error": "UNKNOWN_TOOL", "tool": exposed_name})
                else:
                    kind, srv_name, orig_tool = tool_to_target[exposed_name]
                    if kind == "stdio":
                        tool_res = await stdio_sessions[srv_name].call_tool(orig_tool, parsed_args)
                        raw_res = json.dumps(
                            [c.model_dump(by_alias=True, exclude_none=True) for c in tool_res.content],
                            ensure_ascii=False,
                        )
                    else:
                        raw_res = await http_clients[srv_name].call_tool(orig_tool, parsed_args)

                    result_text, art_id = artifacts.spill_if_large(
                        tool_name=exposed_name,
                        step=step,
                        payload_text=raw_res,
                        inline_limit_chars=inline_limit_chars,
                    )
                    if art_id:
                        spilled += 1
                        print(f"[step {step}] spilled {exposed_name} ({len(raw_res)} chars) -> {art_id}")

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
                "Respond in plain text only with what was completed and what remains unfinished."
            ),
        })
        try:
            final_text, _, _, final_usage = _stream_chat_with_retry(
                client,
                stream_text=stream,
                model=model,
                messages=messages,
                tools=None,
                tool_choice="none",
                temperature=temperature,
            )
            if final_usage:
                total_in += final_usage.prompt_tokens or 0
                total_out += final_usage.completion_tokens or 0
            reply = (final_text or "").strip()
        except (APIError, BadRequestError) as e:
            print(f"[warn] final wrap-up skipped ({e}); using fallback summary.")
            reply = ""

        if not reply:
            reply = f"Stopped early ({stop_reason}). Review the trace above for partial results."
        append_turn("assistant", reply)
        return ("" if stream else reply), {
            "steps": steps_run,
            "stop_reason": stop_reason,
            "in_tok": total_in,
            "out_tok": total_out,
            "compactions_run": compactions,
            "spilled_artifacts": spilled,
            "cache_savings": cache_meter.savings_summary(),
            "elapsed": time.time() - t0,
        }
    finally:
        await stack.aclose()


def run_agent(
    task: str | None = None,
    client: OpenAI | None = None,
    model: str | None = None,
    costs: dict[str, tuple[float, float]] | None = None,
    max_steps: int = 15,
    max_tokens: int = 60000,
    max_cost: float = 0.25,
    max_seconds: float = 600.0,
    temperature: float = 1,
    config_path: str = "mcp_servers.json",
    stream: bool = True,
    compact_after_tokens: int | None = None,
    inline_limit_chars: int = 1200,
    prompt: str | None = None,
    max_same_call: int = 3,
) -> tuple[str, dict]:
    effective_task = task if task is not None else (prompt or "")
    effective_client = client or OpenAI()
    effective_model = model or os.environ.get("LLM_MODEL") or os.environ.get("OPENAI_MODEL", "openai/gpt-oss-20b")
    effective_costs = costs or DEFAULT_COSTS

    return asyncio.run(
        _run_async(
            task=effective_task,
            client=effective_client,
            model=effective_model,
            costs=effective_costs,
            config_path=config_path,
            max_steps=max_steps,
            max_tokens=max_tokens,
            max_cost=max_cost,
            max_seconds=max_seconds,
            temperature=temperature,
            stream=stream,
            compact_after_tokens=compact_after_tokens,
            inline_limit_chars=inline_limit_chars,
            max_same_call=max_same_call,
        )
    )