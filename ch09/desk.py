import argparse
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from dotenv import load_dotenv
from openai import (
    APIConnectionError,
    APITimeoutError,
    BadRequestError,
    InternalServerError,
    NotFoundError,
    OpenAI,
    RateLimitError,
)

from agent import (
    DEFAULT_COSTS,
    _responses_tool_fallback,
    _supported_reasoning_effort,
    run_agent,
)
from desk_tools import TOOLS_SCHEMA, execute_tool
from rag_v2 import ingest_v2, retrieve_v2

load_dotenv()

RAG_SYSTEM_MSG = (
    "You are Desk, an operations assistant for Meridian Supply Co. "
    "Answer the user's question using ONLY the provided context chunks. "
    "Cite every claim inline using the exact chunk tag, e.g. [returns.md#2]. "
    "If two documents disagree, follow the one with the later Effective date and explicitly "
    "state which newer document you used. "
    "If the provided context does not contain the answer, reply with exactly: "
    "not in the documents"
)

TOOL_SYSTEM_MSG = (
    "You are Desk, an operations assistant for Meridian Supply Co. "
    "Use the provided tools for live order status, stock checks, catalog lookups, arithmetic, and policy questions. "
    "Never guess order status, stock, or math. If a tool returns an error (like ORDER_NOT_FOUND), "
    "explain it clearly to the user. Cite policy chunks inline like [02_returns_policy_2026.md#1]."
)

COSTS = DEFAULT_COSTS
SESSIONS_DIR = Path("sessions")


def make_client(timeout=30, force_429=False):
    api_key = os.environ.get("LLM_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if not api_key and not force_429:
        sys.exit("Missing LLM_API_KEY or OPENAI_API_KEY")

    base_url = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")
    return OpenAI(
        api_key=api_key or "test",
        base_url=base_url,
        timeout=timeout,
        max_retries=0,
    )


def estimate_tokens(messages: list[dict]) -> int:
    return sum(len(m.get("content", "")) // 4 + 4 for m in messages)


def trim_history(messages: list[dict], max_tokens: int) -> int:
    dropped = 0
    while len(messages) > 2 and estimate_tokens(messages) > max_tokens:
        messages.pop(1)
        dropped += 1
        if len(messages) > 2 and messages[1]["role"] == "assistant":
            messages.pop(1)
            dropped += 1
    return dropped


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


def _stream_chat_turn(client: OpenAI, stream_text: bool = True, **kwargs):
    """Stream a chat completion and reassemble text + tool_calls + usage."""
    content_parts: list[str] = []
    tool_calls_by_idx: dict[int, dict] = {}
    usage = None
    streamed_any = False
    req_kwargs = dict(kwargs)
    if req_kwargs.get("temperature") is None:
        req_kwargs.pop("temperature", None)
    if req_kwargs.get("tools") and "reasoning_effort" not in req_kwargs:
        req_kwargs["reasoning_effort"] = "none"

    try:
        stream = _create_chat_completion_safe(
            client,
            stream=True,
            stream_options={"include_usage": True},
            **req_kwargs,
        )
    except BadRequestError as first_error:
        kwargs_no_opt = dict(req_kwargs)
        first_message = str(first_error).lower()
        if "temperature" in kwargs_no_opt and "temperature" in first_message:
            kwargs_no_opt.pop("temperature", None)
        supported_effort = _supported_reasoning_effort(first_message)
        if supported_effort:
            kwargs_no_opt["reasoning_effort"] = supported_effort
        try:
            stream = _create_chat_completion_safe(client, stream=True, **kwargs_no_opt)
        except BadRequestError as retry_error:
            retry_message = str(retry_error).lower()
            if "temperature" in kwargs_no_opt and "temperature" in retry_message:
                kwargs_no_opt.pop("temperature", None)
                stream = _create_chat_completion_safe(client, stream=True, **kwargs_no_opt)
            elif req_kwargs.get("tools") and "reasoning_effort" in retry_message:
                effort = _supported_reasoning_effort(retry_message) or kwargs_no_opt.get(
                    "reasoning_effort", "none"
                )
                return _responses_tool_fallback(client, kwargs_no_opt, stream_text, effort)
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


def build_rag_prompt(question: str, hits: list[dict]) -> str:
    context = "\n\n---\n\n".join(f"[{h['id']}]\n{h['text']}" for h in hits)
    return f"CONTEXT:\n{context}\n\nQUESTION:\n{question}"


def rewrite_query(client: OpenAI, model: str, history: list[dict], follow_up: str) -> str:
    """Turn a vague follow-up + recent chat history into a standalone search query."""
    recent = [m for m in history if m["role"] in ("user", "assistant")][-4:]
    if not recent:
        return follow_up

    convo = "\n".join(f"{m['role']}: {m['content'][:250]}" for m in recent)
    resp = _create_chat_completion_safe(
        client,
        model=model,
        temperature=1,
        messages=[
            {
                "role": "system",
                "content": (
                    "Rewrite the user's latest message into a standalone search query "
                    "using the conversation history. Return ONLY the rewritten query."
                ),
            },
            {
                "role": "user",
                "content": f"History:\n{convo}\n\nLatest message: {follow_up}",
            },
        ],
    )
    return (resp.choices[0].message.content or follow_up).strip()


def ask_once(prompt, model, temperature=1, timeout=30, force_429=False, system_msg=RAG_SYSTEM_MSG):
    client = make_client(timeout=timeout, force_429=force_429)
    kwargs = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_msg},
            {"role": "user", "content": prompt},
        ],
    }
    if temperature is not None:
        kwargs["temperature"] = temperature

    t0 = time.time()
    err = None

    for attempt in range(1, 4):
        try:
            if force_429:
                raise RateLimitError("Simulated 429", response=None, body=None)
            resp = _create_chat_completion_safe(client, **kwargs)
            return resp, time.time() - t0
        except (BadRequestError, NotFoundError) as e:
            sys.exit(f"API error ({e.status_code}): {e.message}")
        except (RateLimitError, APITimeoutError, APIConnectionError, InternalServerError) as e:
            err = e
            if attempt == 3:
                break
            wait = 2 ** (attempt - 1)
            print(f"Attempt 1 failed ({e}), retrying in {wait}s...", file=sys.stderr)
            time.sleep(wait)

    sys.exit(f"Failed after 3 attempts: {err}")


def stream_reply(client, messages, model, temperature=1):
    kwargs = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
    }
    t0 = time.time()
    reply, _, _, usage = _stream_chat_turn(client, stream_text=True, **kwargs)

    in_tok = usage.prompt_tokens if usage and usage.prompt_tokens else 0
    out_tok = usage.completion_tokens if usage and usage.completion_tokens else 0
    if in_tok == 0 and out_tok == 0:
        in_tok = estimate_tokens(messages)
        out_tok = max(1, len(reply) // 4)

    return reply, in_tok, out_tok, time.time() - t0


def run_chat(model, temperature=1, max_tokens=4000, timeout=60, k=5, debug=False):
    client = make_client(timeout=timeout)
    history = [{"role": "system", "content": RAG_SYSTEM_MSG}]
    total_in = 0
    total_out = 0

    print(f"Desk RAG chat ({model}) | window: {max_tokens} tok | top-k: {k}")
    print("Commands: /reset, /save <name>, /load <name>, /quit\n")

    while True:
        try:
            user_input = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nBye.")
            break

        if not user_input:
            continue

        if user_input in ("/quit", "/exit"):
            print("Bye.")
            break

        if user_input == "/reset":
            history = [{"role": "system", "content": RAG_SYSTEM_MSG}]
            total_in = 0
            total_out = 0
            print("[session reset]\n")
            continue

        if user_input.startswith("/save "):
            name = user_input.split(maxsplit=1)[1].strip()
            SESSIONS_DIR.mkdir(exist_ok=True)
            path = SESSIONS_DIR / f"{name}.json"
            data = {
                "model": model,
                "total_in": total_in,
                "total_out": total_out,
                "messages": history,
            }
            path.write_text(json.dumps(data, indent=2), encoding="utf-8")
            print(f"[saved to {path}]\n")
            continue

        if user_input.startswith("/load "):
            name = user_input.split(maxsplit=1)[1].strip()
            path = SESSIONS_DIR / f"{name}.json"
            if not path.exists():
                print(f"[not found: {path}]\n")
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            history = data.get("messages", [{"role": "system", "content": RAG_SYSTEM_MSG}])
            total_in = data.get("total_in", 0)
            total_out = data.get("total_out", 0)
            print(f"[loaded {path} — {len(history) - 1} messages]\n")
            continue

        search_query = rewrite_query(client, model, history, user_input)
        hits = retrieve_v2(search_query, k=k)
        if not hits:
            print("Vector DB is empty. Run `desk ingest` first.\n")
            continue

        if debug:
            print(f"[rewritten query] {search_query}")
            for h in hits:
                print(f"  [{h['id']}] date={h['effective_date']} score={h['score']}")

        turn_messages = list(history) + [{"role": "user", "content": build_rag_prompt(user_input, hits)}]

        print("desk> ", end="", flush=True)
        try:
            reply, in_tok, out_tok, elapsed = stream_reply(
                client, turn_messages, model, temperature=temperature
            )
        except (BadRequestError, NotFoundError) as e:
            print(f"\nAPI error ({e.status_code}): {e.message}\n")
            continue
        except (RateLimitError, APITimeoutError, APIConnectionError, InternalServerError) as e:
            print(f"\nRequest failed: {e}\n")
            continue

        history.append({"role": "user", "content": user_input})
        history.append({"role": "assistant", "content": reply})
        dropped = trim_history(history, max_tokens)
        if dropped:
            print(f"[trimmed {dropped} old message(s) to stay under {max_tokens} tok]", file=sys.stderr)

        total_in += in_tok
        total_out += out_tok
        print(
            f"[turn: in {in_tok} / out {out_tok} | "
            f"total: in {total_in} / out {total_out} | {elapsed:.2f}s]\n"
        )


def ask_with_tools(
    question: str,
    model: str,
    temperature: float = 1,
    timeout: float = 30,
    debug: bool = False,
    max_rounds: int = 2,
    stream: bool = True,
):
    client = make_client(timeout=timeout)
    messages = [
        {
            "role": "system",
            "content": TOOL_SYSTEM_MSG
            + " When multiple independent lookups are needed, call all tools in parallel in one turn.",
        },
        {"role": "user", "content": question},
    ]

    t0 = time.time()
    last_usage = None

    for _ in range(max_rounds):
        full_text, tool_calls, msg_dict, usage = _stream_chat_turn(
            client,
            stream_text=stream,
            model=model,
            messages=messages,
            tools=TOOLS_SCHEMA,
            tool_choice="auto",
            parallel_tool_calls=True,
            temperature=temperature,
        )
        if usage:
            last_usage = usage

        if not tool_calls:
            return ("" if stream else full_text), last_usage, time.time() - t0

        messages.append(msg_dict)
        for tc in tool_calls:
            if debug:
                print(f"[tool call] {tc.function.name}({tc.function.arguments})")
            result_json = execute_tool(tc.function.name, tc.function.arguments)
            if debug:
                print(f"[tool res ] {result_json[:200]}")
            messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": result_json,
            })

    messages.append({
        "role": "system",
        "content": "Do not call any more tools. Answer the user using only the tool results already retrieved.",
    })
    final_text, _, _, final_usage = _stream_chat_turn(
        client,
        stream_text=stream,
        model=model,
        messages=messages,
        temperature=temperature,
    )
    usage_out = final_usage or last_usage
    return ("" if stream else final_text), usage_out, time.time() - t0


def main():
    parser = argparse.ArgumentParser(prog="desk")
    sub = parser.add_subparsers(dest="cmd", required=True)
    default_model = os.environ.get("LLM_MODEL", "openai/gpt-oss-20b")

    p_ingest = sub.add_parser("ingest")
    p_ingest.add_argument("--policies-dir", default="D:/policies")
    p_ingest.add_argument("--catalog", default="D:/catalog.csv")

    p_ask = sub.add_parser("ask")
    p_ask.add_argument("question")
    p_ask.add_argument("--model", default=default_model)
    p_ask.add_argument("--temperature", type=float, default=1)
    p_ask.add_argument("--timeout", type=float, default=30)
    p_ask.add_argument("--simulate-429", action="store_true")
    p_ask.add_argument("--k", type=int, default=5)
    p_ask.add_argument("--debug", action="store_true")
    p_ask.add_argument("--no-stream", action="store_true")

    p_chat = sub.add_parser("chat")
    p_chat.add_argument("--model", default=default_model)
    p_chat.add_argument("--temperature", type=float, default=1)
    p_chat.add_argument("--max-tokens", type=int, default=4000)
    p_chat.add_argument("--timeout", type=float, default=60)
    p_chat.add_argument("--k", type=int, default=5)
    p_chat.add_argument("--debug", action="store_true")

    p_agent = sub.add_parser("agent")
    p_agent.add_argument("task")
    p_agent.add_argument("--model", default=default_model)
    p_agent.add_argument("--max-steps", type=int, default=15)
    p_agent.add_argument("--max-tokens", type=int, default=60000)
    p_agent.add_argument("--max-cost", type=float, default=0.05)
    p_agent.add_argument("--max-seconds", type=float, default=180.0)
    p_agent.add_argument("--temperature", type=float, default=1)
    p_agent.add_argument("--config", default="mcp_servers.json")
    p_agent.add_argument("--no-stream", action="store_true")
    p_agent.add_argument("--compact-after", type=int, default=12000)

    args = parser.parse_args()

    if args.cmd == "ingest":
        try:
            n_files, total_stored = ingest_v2(args.policies_dir, args.catalog)
        except FileNotFoundError as e:
            sys.exit(str(e))
        print(f"Ingested {n_files} source(s). Total chunks in DB: {total_stored}")
        return

    if args.cmd == "ask":
        text, usage, elapsed = ask_with_tools(
            args.question,
            args.model,
            temperature=args.temperature,
            timeout=args.timeout,
            debug=args.debug,
            stream=not args.no_stream,
        )
        in_tok = usage.prompt_tokens if usage else 0
        out_tok = usage.completion_tokens if usage else 0
        in_rate, out_rate = COSTS.get(args.model, (0.50, 1.50))
        cost = (in_tok * in_rate + out_tok * out_rate) / 1_000_000

        if text:
            print(text)
        print(f"\n[in: {in_tok} | out: {out_tok} | {elapsed:.2f}s | ~${cost:.6f}]")

    elif args.cmd == "chat":
        run_chat(
            model=args.model,
            temperature=args.temperature,
            max_tokens=args.max_tokens,
            timeout=args.timeout,
            k=args.k,
            debug=args.debug,
        )

    elif args.cmd == "agent":
        client = make_client(timeout=60)
        use_stream = not args.no_stream
        answer, stats = run_agent(
            task=args.task,
            client=client,
            model=args.model,
            costs=COSTS,
            max_steps=args.max_steps,
            max_tokens=args.max_tokens,
            max_cost=args.max_cost,
            max_seconds=args.max_seconds,
            temperature=args.temperature,
            config_path=args.config,
            stream=use_stream,
            compact_after_tokens=args.compact_after,
        )
        if answer:
            print("\n=== FINAL ANSWER ===\n" + answer)
        cache_info = stats.get("cache_savings", {})
        print(
            f"\n[status: {stats['stop_reason']} | steps: {stats['steps']} | "
            f"in: {stats['in_tok']} / out: {stats['out_tok']} | "
            f"compactions: {stats.get('compactions_run', 0)} | "
            f"cached_tok: {cache_info.get('total_cached_tokens', 0)} | "
            f"{stats['elapsed']:.1f}s]"
        )


if __name__ == "__main__":
    main()