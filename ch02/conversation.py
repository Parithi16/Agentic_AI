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

load_dotenv()

SYSTEM_MSG = (
    "You are Desk, an operations and customer support assistant for Meridian Supply Co., "
    "an industrial parts distributor. Be direct, practical, and concise. "
    "If you don't know the answer or don't have the data to verify a claim, say so clearly—"
    "never guess or invent company policies, prices, or order details."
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


def estimate_tokens(messages):
    # quick ~4 chars/token estimate for sliding-window trimming
    return sum(len(m.get("content", "")) // 4 + 4 for m in messages)


def trim_history(messages, max_tokens):
    # always keep the system prompt at index 0
    dropped = 0
    while len(messages) > 2 and estimate_tokens(messages) > max_tokens:
        messages.pop(1)
        dropped += 1
        # if we dropped a user message, drop its paired assistant reply too
        if len(messages) > 2 and messages[1]["role"] == "assistant":
            messages.pop(1)
            dropped += 1
    return dropped


def ask_once(prompt, model, temperature=None, timeout=30, force_429=False):
    client = make_client(timeout=timeout, force_429=force_429)
    kwargs = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_MSG},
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


def stream_reply(client, messages, model, temperature=None):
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


def run_chat(model, temperature=None, max_tokens=4000, timeout=60):
    client = make_client(timeout=timeout)
    messages = [{"role": "system", "content": SYSTEM_MSG}]
    total_in = 0
    total_out = 0

    print(f"Desk chat ({model}) | window: {max_tokens} tok")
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
            messages = [{"role": "system", "content": SYSTEM_MSG}]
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
                "messages": messages,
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
            messages = data.get("messages", [{"role": "system", "content": SYSTEM_MSG}])
            total_in = data.get("total_in", 0)
            total_out = data.get("total_out", 0)
            print(f"[loaded {path} — {len(messages) - 1} messages]\n")
            continue

        messages.append({"role": "user", "content": user_input})
        dropped = trim_history(messages, max_tokens)
        if dropped:
            print(f"[trimmed {dropped} old message(s) to stay under {max_tokens} tok]", file=sys.stderr)

        print("desk> ", end="", flush=True)
        try:
            reply, in_tok, out_tok, elapsed = stream_reply(
                client, messages, model, temperature=temperature
            )
        except (BadRequestError, NotFoundError) as e:
            print(f"\nAPI error ({e.status_code}): {e.message}\n")
            messages.pop()  # remove failed user turn
            continue
        except (RateLimitError, APITimeoutError, APIConnectionError, InternalServerError) as e:
            print(f"\nRequest failed: {e}\n")
            messages.pop()
            continue

        messages.append({"role": "assistant", "content": reply})
        total_in += in_tok
        total_out += out_tok

        print(
            f"[turn: in {in_tok} / out {out_tok} | "
            f"total: in {total_in} / out {total_out} | {elapsed:.2f}s]\n"
        )


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(prog="desk")
    sub = parser.add_subparsers(dest="cmd", required=True)

    default_model = os.environ.get("LLM_MODEL", "gpt-4o-mini")

    p_ask = sub.add_parser("ask")
    p_ask.add_argument("question")
    p_ask.add_argument("--model", default=default_model)
    p_ask.add_argument("--temperature", type=float, default=None)
    p_ask.add_argument("--timeout", type=float, default=30)
    p_ask.add_argument("--simulate-429", action="store_true")

    p_chat = sub.add_parser("chat")
    p_chat.add_argument("--model", default=default_model)
    p_chat.add_argument("--temperature", type=float, default=None)
    p_chat.add_argument("--max-tokens", type=int, default=4000)
    p_chat.add_argument("--timeout", type=float, default=60)

    args = parser.parse_args()

    if args.cmd == "ask":
        resp, elapsed = ask_once(
            args.question,
            args.model,
            temperature=args.temperature,
            timeout=args.timeout,
            force_429=args.simulate_429,
        )
        text = resp.choices[0].message.content
        in_tok = resp.usage.prompt_tokens if resp.usage else 0
        out_tok = resp.usage.completion_tokens if resp.usage else 0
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
        )


if __name__ == "__main__":
    main()
