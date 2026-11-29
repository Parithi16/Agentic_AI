import argparse
import os
import sys
import time
from dotenv import load_dotenv
from openai import (
    OpenAI,
    APIConnectionError,
    APITimeoutError,
    BadRequestError,
    InternalServerError,
    RateLimitError,
)

load_dotenv()

SYSTEM_MSG = (
    "You are Desk, a support assistant for Meridian Supply Co. "
    "Keep answers direct and helpful."
)

COSTS = {
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "gpt-5-mini": (0.25, 2.00),
}


def ask_model(prompt, model, temperature=None, timeout=30, force_429=False):
    api_key = os.environ.get("LLM_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if not api_key and not force_429:
        sys.exit("Missing LLM_API_KEY or OPENAI_API_KEY")

    base_url = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")

    # max_retries=0 so our own retry/backoff loop handles attempts visibly
    client = OpenAI(
        api_key=api_key or "test",
        base_url=base_url,
        timeout=timeout,
        max_retries=0,
    )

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

        except BadRequestError as e:
            sys.exit(f"Bad request (400): {e.message}")

        except (RateLimitError, APITimeoutError, APIConnectionError, InternalServerError) as e:
            err = e
            if attempt == 3:
                break
            wait = 2 ** (attempt - 1)
            print(f"Attempt {attempt} failed ({e}), retrying in {wait}s...", file=sys.stderr)
            time.sleep(wait)

    sys.exit(f"Failed after 3 attempts: {err}")


def main():
    parser = argparse.ArgumentParser(prog="desk")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ask = sub.add_parser("ask")
    p_ask.add_argument("question")
    p_ask.add_argument("--model", default=os.environ.get("LLM_MODEL", "gpt-4o-mini"))
    p_ask.add_argument("--temperature", type=float, default=None)
    p_ask.add_argument("--timeout", type=float, default=30)
    p_ask.add_argument("--simulate-429", action="store_true")

    args = parser.parse_args()

    if args.cmd == "ask":
        resp, elapsed = ask_model(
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


if __name__ == "__main__":
    main()