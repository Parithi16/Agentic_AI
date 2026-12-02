import json
import time
from openai import OpenAI, BadRequestError, RateLimitError
import re
from desk_tools import TOOLS_SCHEMA, execute_tool

AGENT_SYSTEM_MSG = (
    "You are Desk, an autonomous operations agent for Meridian Supply Co. "
    "Use your tools step by step to gather facts, check stock, look up policies, "
    "run calculations, and draft emails. Never guess live data or arithmetic. "
    "When you need to call get_order or check_stock for multiple IDs or SKUs, "
    "call them all in parallel in a single turn. "
    "When quoting policies, cite the exact chunk ID like [09_backorder_and_lead_times.md#1]. "
    "When you have completed the task, respond with a concise final summary."
)


WAIT_RE = re.compile(r"try again in ([\d.]+)s", re.I)

def _normalize_call(name: str, raw_args: str) -> tuple[str, str]:
    try:
        canonical = json.dumps(json.loads(raw_args or "{}"), sort_keys=True)
    except json.JSONDecodeError:
        canonical = (raw_args or "").strip()
    return (name, canonical)


def run_agent(
    task: str,
    client: OpenAI,
    model: str,
    costs: dict[str, tuple[float, float]],
    max_steps: int = 15,
    max_tokens: int = 60000,
    max_cost: float = 0.05,
    max_seconds: float = 90.0,
    temperature: float = 0,
) -> tuple[str, dict]:
    messages = [
        {"role": "system", "content": AGENT_SYSTEM_MSG},
        {"role": "user", "content": task},
    ]

    t0 = time.time()
    seen_calls: set[tuple[str, str]] = set()
    total_in = 0
    total_out = 0
    in_rate, out_rate = costs.get(model, (0.50, 1.50))
    stop_reason = None

    for step in range(1, max_steps + 1):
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

        resp = _chat_with_retry(
            client,
            model=model,
            messages=messages,
            tools=TOOLS_SCHEMA,
            tool_choice="auto",
            parallel_tool_calls=True,
            temperature=temperature,
        )
        usage = resp.usage
        step_in = usage.prompt_tokens if usage else 0
        step_out = usage.completion_tokens if usage else 0
        total_in += step_in
        total_out += step_out

        msg = resp.choices[0].message

        if not msg.tool_calls:
            print(f"[step {step}] DONE | tok: {step_in}/{step_out} | total: {total_in + total_out} tok | {time.time() - t0:.1f}s")
            return (msg.content or "").strip(), {
                "steps": step,
                "stop_reason": "completed",
                "in_tok": total_in,
                "out_tok": total_out,
                "elapsed": time.time() - t0,
            }

        messages.append(msg)
        duplicate_hit = False

        for tc in msg.tool_calls:
            name = tc.function.name
            raw_args = tc.function.arguments or "{}"
            sig = _normalize_call(name, raw_args)

            if sig in seen_calls:
                print(f"[step {step}] LOOP DETECTED: {name}({raw_args})")
                stop_reason = f"duplicate tool call: {name}({raw_args})"
                duplicate_hit = True
                break
            seen_calls.add(sig)

            result_json = execute_tool(name, raw_args)
            print(
                f"[step {step}] {name}({raw_args}) -> {len(result_json)} chars "
                f"| tok: {step_in}/{step_out}"
            )
            messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": result_json,
            })

        if duplicate_hit:
            break
    else:
        stop_reason = f"max steps ({max_steps})"

    # Graceful partial report when a stop condition fires
    print(f"[STOP] {stop_reason}")
    messages.append({
        "role": "system",
        "content": (
            f"Stopped early due to: {stop_reason}. Do NOT call any tools. "
            "Report clearly what you completed so far and what remains unfinished."
        ),
    })
    try:
        final = _chat_with_retry(
            client,
            model=model,
            messages=messages,
            temperature=temperature,
        )
        reply = (final.choices[0].message.content or "").strip()
    except BadRequestError:
        reply = f"Stopped early ({stop_reason}). Review the trace above for partial results."

    return reply, {
        "steps": max_steps,
        "stop_reason": stop_reason,
        "in_tok": total_in,
        "out_tok": total_out,
        "elapsed": time.time() - t0,
    }


def _chat_with_retry(client: OpenAI, **kwargs):
    for attempt in range(1, 6):
        try:
            return client.chat.completions.create(**kwargs)
        except RateLimitError as e:
            m = WAIT_RE.search(str(e))
            wait = float(m.group(1)) + 1.0 if m else 5.0 * attempt
            print(f"[rate limit] waiting {wait:.1f}s before retry {attempt}/5...")
            time.sleep(wait)
    raise RuntimeError("Exceeded max retries due to rate limits.")