import json
import time
import uuid
from pathlib import Path
from typing import Any

from openai import OpenAI


def approx_tokens(obj: Any) -> int:
    text = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, default=str)
    return max(1, len(text) // 4 + 4)


class ArtifactStore:
    """Spills large tool payloads to disk and supports paginated reads."""

    def __init__(self, base_dir: Path, run_id: str | None = None):
        self.run_id = run_id or f"run_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        self.dir = base_dir / self.run_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self._records: dict[str, Path] = {}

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
        file_path = self.dir / f"{artifact_id}_{tool_name}.txt"
        file_path.write_text(payload_text, encoding="utf-8")
        self._records[artifact_id] = file_path

        preview = payload_text[:500]
        wrapped = {
            "status": "spilled_to_artifact",
            "artifact_id": artifact_id,
            "total_chars": len(payload_text),
            "preview": preview,
            "hint": (
                f"Full output ({len(payload_text)} chars) saved to artifact '{artifact_id}'. "
                f"Call read_artifact(artifact_id='{artifact_id}', offset=0, limit=1500) to paginate."
            ),
        }
        return json.dumps(wrapped, ensure_ascii=False), artifact_id

    def read_slice(self, artifact_id: str, offset: int = 0, limit: int = 1500) -> dict[str, Any]:
        path = self._records.get(artifact_id)
        if not path:
            candidate = self.dir / f"{artifact_id}.txt"
            matches = list(self.dir.glob(f"{artifact_id}*.txt"))
            path = matches[0] if matches else (candidate if candidate.exists() else None)

        if not path or not path.exists():
            return {"error": "ARTIFACT_NOT_FOUND", "artifact_id": artifact_id}

        raw = path.read_text(encoding="utf-8", errors="replace")
        safe_offset = max(0, offset)
        safe_limit = max(1, min(limit, 8000))
        chunk = raw[safe_offset : safe_offset + safe_limit]
        next_offset = safe_offset + len(chunk)
        has_more = next_offset < len(raw)

        return {
            "artifact_id": artifact_id,
            "offset": safe_offset,
            "returned_chars": len(chunk),
            "total_chars": len(raw),
            "has_more": has_more,
            "next_offset": next_offset if has_more else None,
            "content": chunk,
        }


READ_ARTIFACT_TOOL_DEF: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "desk__read_artifact",
        "description": (
            "Read a paginated slice of a large tool output that was spilled to disk. "
            "Use offset and limit instead of guessing truncated data."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "artifact_id": {"type": "string", "description": "Artifact ID returned by a tool call"},
                "offset": {"type": "integer", "description": "Character offset to start from", "default": 0},
                "limit": {"type": "integer", "description": "Max characters to return", "default": 1500},
            },
            "required": ["artifact_id"],
        },
    },
}


class ContextBudgetMeter:
    """Tracks per-step token breakdown across system, tools, history, and tool results."""

    def breakdown(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None) -> dict[str, int]:
        system_tok = 0
        history_tok = 0
        tool_results_tok = 0

        for m in messages:
            role = m.get("role")
            t = approx_tokens(m)
            if role == "system":
                system_tok += t
            elif role == "tool":
                tool_results_tok += t
            else:
                history_tok += t

        tools_tok = approx_tokens(tools) if tools else 0
        est_total = system_tok + tools_tok + history_tok + tool_results_tok
        return {
            "system_tok": system_tok,
            "tools_tok": tools_tok,
            "history_tok": history_tok,
            "tool_results_tok": tool_results_tok,
            "est_total_tok": est_total,
        }


COMPACT_SYSTEM_PROMPT = (
    "You are a context compaction engine for an autonomous agent. "
    "Compress older conversation turns and raw tool outputs into a concise, high-signal state block. "
    "You MUST preserve:\n"
    "1. GOAL: The user's original objective and any standing constraints from step 1.\n"
    "2. DECISIONS_MADE: Concrete choices, policies applied, or confirmed facts.\n"
    "3. OPEN_ITEMS: Remaining tasks, pending checks, or uncompleted steps.\n"
    "4. IDS: Every relevant order ID, SKU, customer name/ID, email, file path, or artifact_id.\n"
    "Drop verbose raw JSON dumps and superseded intermediate chatter. Output plain structured text."
)


def compact_messages(
    client: OpenAI,
    model: str,
    messages: list[dict[str, Any]],
    keep_recent_turns: int = 4,
) -> tuple[list[dict[str, Any]], bool]:
    """
    Keeps messages[0] (system) and messages[1] (initial user goal) intact,
    summarizes older middle messages into a compact handoff block, and keeps
    only the most recent `keep_recent_turns` non-system items verbatim.
    """
    if len(messages) <= 2 + keep_recent_turns:
        return messages, False

    system_msg = messages[0]
    first_user_msg = messages[1]
    middle_end = len(messages) - keep_recent_turns
    older_slice = messages[2:middle_end]
    tail_slice = messages[middle_end:]

    # Scrub large raw tool payloads inside older_slice before summarizing
    sanitized_older: list[dict[str, Any]] = []
    for m in older_slice:
        item = dict(m)
        if item.get("role") == "tool" and isinstance(item.get("content"), str) and len(item["content"]) > 600:
            item["content"] = item["content"][:600] + "... [compacted]"
        sanitized_older.append(item)

    compaction_req = [
        {"role": "system", "content": COMPACT_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"ORIGINAL_USER_GOAL:\n{json.dumps(first_user_msg, ensure_ascii=False)}\n\n"
                f"OLDER_TURNS_TO_COMPACT:\n{json.dumps(sanitized_older, ensure_ascii=False)}"
            ),
        },
    ]

    resp = client.chat.completions.create(
        model=model,
        messages=compaction_req,
        temperature=0,
    )
    summary_text = (resp.choices[0].message.content or "").strip()

    compacted_block = {
        "role": "assistant",
        "content": (
            "[COMPACTED CONTEXT — GOAL, DECISIONS, OPEN ITEMS & IDS PRESERVED]\n"
            f"{summary_text}"
        ),
    }

    new_messages = [system_msg, first_user_msg, compacted_block, *tail_slice]
    return new_messages, True