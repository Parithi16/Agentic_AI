import argparse
import json
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from openai import (
    OpenAI,
    APIConnectionError,
    APITimeoutError,
    BadRequestError,
    InternalServerError,
    NotFoundError,
    RateLimitError,
)

from rag_v2 import ingest_v2, retrieve_v2
from desk_tools import TOOLS_SCHEMA, execute_tool
from agent import run_agent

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

COSTS = {
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "openai/gpt-oss-20b": (0.075, 0.30),
    "openai/gpt-oss-120b": (0.15, 0.60),
}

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


def build_rag_prompt(question: str, hits: list[dict]) -> str:
    context = "\n\n---\n\n".join(f"[{h['id']}]\n{h['text']}" for h in hits)
    return f"CONTEXT:\n{context}\n\nQUESTION:\n{question}"


def rewrite_query(client: OpenAI, model: str, history: list[dict], follow_up: str) -> str:
    """Turn a vague follow-up + recent chat history into a standalone search query."""
    recent = [m for m in history if m["role"] in ("user", "assistant")][-4:]
    if not recent:
        return follow_up

    convo = "\n".join(f"{m['role']}: {m['content'][:250]}" for m in recent)
    resp = client.chat.completions.create(
        model=model,
        temperature=0,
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


def ask_once(prompt, model, temperature=0, timeout=30, force_429=False, system_msg=RAG_SYSTEM_MSG):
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
            resp = client.chat.completions.create(**kwargs)
            return resp, time.time() - t0
        except (BadRequestError, NotFoundError) as e:
            sys.exit(f"API error ({e.status_code}): {e.message}")
        except (RateLimitError, APITimeoutError, APIConnectionError, InternalServerError) as e:
            err = e
            if attempt == 3:
                break
            wait = 2 ** (attempt - 1)
            print(f"Attempt {attempt} failed ({e}), retrying in {wait}s...", file=sys.stderr)
            time.sleep(wait)

    sys.exit(f"Failed after 3 attempts: {err}")


def stream_reply(client, messages, model, temperature=0):
    kwargs = {
        "model": model,
        "messages": messages,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if temperature is not None:
        kwargs["temperature"] = temperature

    t0 = time.time()
    chunks = []
    in_tok = 0
    out_tok = 0

    stream = client.chat.completions.create(**kwargs)
    for event in stream:
        if event.choices and event.choices[0].delta.content:
            piece = event.choices[0].delta.content
            print(piece, end="", flush=True)
            chunks.append(piece)
        if getattr(event, "usage", None):
            in_tok = event.usage.prompt_tokens or 0
            out_tok = event.usage.completion_tokens or 0

    print()
    reply = "".join(chunks)

    if in_tok == 0 and out_tok == 0:
        in_tok = estimate_tokens(messages)
        out_tok = max(1, len(reply) // 4)

    return reply, in_tok, out_tok, time.time() - t0


def run_chat(model, temperature=0, max_tokens=4000, timeout=60, k=5, debug=False):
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

        # 1. Rewrite vague follow-ups into a standalone query
        search_query = rewrite_query(client, model, history, user_input)
        hits = retrieve_v2(search_query, k=k)
        if not hits:
            print("Vector DB is empty. Run `desk ingest` first.\n")
            continue

        if debug:
            print(f"[rewritten query] {search_query}")
            for h in hits:
                print(f"  [{h['id']}] date={h['effective_date']} score={h['score']}")

        # 2. Send history + current turn with retrieved context (store raw user_input in history)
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
    temperature: float = 0,
    timeout: float = 30,
    debug: bool = False,
    max_rounds: int = 2,
):
    client = make_client(timeout=timeout)
    messages = [
        {"role": "system", "content": TOOL_SYSTEM_MSG + " When multiple independent lookups are needed, call all tools in parallel in one turn."},
        {"role": "user", "content": question},
    ]

    t0 = time.time()
    last_usage = None

    for _ in range(max_rounds):
        resp = client.chat.completions.create(
            model=model,
            messages=messages,
            tools=TOOLS_SCHEMA,
            tool_choice="auto",
            parallel_tool_calls=True,
            temperature=temperature,
        )
        last_usage = resp.usage
        msg = resp.choices[0].message

        if not msg.tool_calls:
            return msg.content or "", last_usage, time.time() - t0

        messages.append(msg)
        for tc in msg.tool_calls:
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

    # Final synthesis after tool rounds (tell the model explicitly not to call more tools)
    messages.append({
        "role": "system",
        "content": "Do not call any more tools. Answer the user using only the tool results already retrieved.",
    })
    resp_final = client.chat.completions.create(
        model=model,
        messages=messages,
        temperature=temperature,
    )
    return resp_final.choices[0].message.content or "", resp_final.usage, time.time() - t0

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
    p_ask.add_argument("--temperature", type=float, default=0)
    p_ask.add_argument("--timeout", type=float, default=30)
    p_ask.add_argument("--simulate-429", action="store_true")
    p_ask.add_argument("--k", type=int, default=5)
    p_ask.add_argument("--debug", action="store_true")

    p_chat = sub.add_parser("chat")
    p_chat.add_argument("--model", default=default_model)
    p_chat.add_argument("--temperature", type=float, default=0)
    p_chat.add_argument("--max-tokens", type=int, default=4000)
    p_chat.add_argument("--timeout", type=float, default=60)
    p_chat.add_argument("--k", type=int, default=5)
    p_chat.add_argument("--debug", action="store_true")

    p_agent = sub.add_parser("agent")
    p_agent.add_argument("task")
    p_agent.add_argument("--model", default=default_model)
    p_agent.add_argument("--max-steps", type=int, default=15)
    p_agent.add_argument("--max-tokens", type=int, default=60000)
    p_agent.add_argument("--max-seconds", type=float, default=90.0)
    p_agent.add_argument("--temperature", type=float, default=0)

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
        )
        in_tok = usage.prompt_tokens if usage else 0
        out_tok = usage.completion_tokens if usage else 0
        in_rate, out_rate = COSTS.get(args.model, (0.50, 1.50))
        cost = (in_tok * in_rate + out_tok * out_rate) / 1_000_000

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
        answer, stats = run_agent(
            task=args.task,
            client=client,
            model=args.model,
            costs=COSTS,
            max_steps=args.max_steps,
            max_tokens=args.max_tokens,
            max_seconds=args.max_seconds,
            temperature=args.temperature,
        )
        print("\n=== FINAL ANSWER ===\n" + answer)
        print(
            f"\n[status: {stats['stop_reason']} | steps: {stats['steps']} | "
            f"in: {stats['in_tok']} / out: {stats['out_tok']} | {stats['elapsed']:.1f}s]"
        )


if __name__ == "__main__":
    main()