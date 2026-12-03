import json
import re
import time
from pathlib import Path
from typing import Any

SECRET_PATTERNS = [
    re.compile(r"\b(sk-[A-Za-z0-9_-]{12,}|bearer\s+[A-Za-z0-9._-]{8,})\b", re.I),
    re.compile(r"\b(password|passwd|api[_-]?key|secret|auth[_-]?token)\s*[:=]\s*\S+", re.I),
    re.compile(r"\b(?:\d[ -]*?){13,16}\b"),  # raw card-like numbers
]

NEVER_STORE_KEYS = {
    "password",
    "passwd",
    "secret",
    "api_key",
    "apikey",
    "token",
    "auth_token",
    "ssn",
    "credit_card",
    "card_number",
    "cvv",
}


class ToolCatalog:
    """Holds all discovered tool schemas and activates subsets on demand."""

    def __init__(
        self,
        all_tools: list[dict[str, Any]],
        always_active_names: set[str] | None = None,
    ):
        self._by_name: dict[str, dict[str, Any]] = {}
        for t in all_tools:
            fn = t.get("function") or {}
            name = fn.get("name")
            if name:
                self._by_name[name] = t
        self._active_names: set[str] = {
            n for n in (always_active_names or set()) if n in self._by_name
        }

    @property
    def total_count(self) -> int:
        return len(self._by_name)

    @property
    def active_count(self) -> int:
        return len(self._active_names)

    def activate(self, names: list[str]) -> list[str]:
        added: list[str] = []
        for n in names:
            if n in self._by_name and n not in self._active_names:
                self._active_names.add(n)
                added.append(n)
        return added

    def get_active_tools(self) -> list[dict[str, Any]]:
        # Deterministic ordering keeps the prompt prefix stable for caching
        return [
            self._by_name[name]
            for name in sorted(self._active_names)
            if name in self._by_name
        ]

    def search_and_load(self, query: str, max_results: int = 8) -> dict[str, Any]:
        terms = [
            tok.lower()
            for tok in re.findall(r"[a-z0-9_]+", query.lower())
            if len(tok) > 1
        ]
        scored: list[tuple[int, str, str]] = []

        for name, tool_def in self._by_name.items():
            fn = tool_def.get("function") or {}
            desc = (fn.get("description") or "").lower()
            haystack = f"{name.lower()} {desc}"
            score = sum(haystack.count(term) for term in terms) if terms else 1
            if score > 0 or not terms:
                scored.append((score, name, fn.get("description") or ""))

        scored.sort(key=lambda item: (-item[0], item[1]))
        chosen = scored[: max(1, min(max_results, 20))]
        newly_loaded = self.activate([name for _, name, _ in chosen])

        return {
            "query": query,
            "matched_count": len(chosen),
            "newly_loaded_tools": newly_loaded,
            "total_active_tools": self.active_count,
            "total_catalog_tools": self.total_count,
            "matches": [
                {
                    "name": name,
                    "score": score,
                    "description": desc[:200],
                    "active": name in self._active_names,
                }
                for score, name, desc in chosen
            ],
        }


SEARCH_TOOLS_TOOL_DEF: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "desk__search_tools",
        "description": (
            "Search available MCP tools by keyword (e.g. 'order', 'stock', 'policy', 'file', 'customer') "
            "and load matching tool schemas into your active toolset on demand."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Keywords describing the needed capability",
                },
                "max_results": {
                    "type": "integer",
                    "description": "Max tools to load",
                    "default": 8,
                },
            },
            "required": ["query"],
        },
    },
}


class NotesScratchpad:
    """Maintains a notes.md scratchpad and supports re-reading after compaction."""

    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text("# Agent Scratchpad\n\n", encoding="utf-8")

    def read(self) -> str:
        if not self.path.exists():
            return ""
        return self.path.read_text(encoding="utf-8", errors="replace")

    def update(self, section: str, content: str, mode: str = "append") -> dict[str, Any]:
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        clean_section = (section or "Update").strip()
        clean_content = (content or "").strip()
        block = f"\n## [{ts}] {clean_section}\n{clean_content}\n"
        if mode == "overwrite":
            self.path.write_text(f"# Agent Scratchpad\n{block}", encoding="utf-8")
        else:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(block)
        return {
            "status": "ok",
            "path": str(self.path),
            "mode": mode,
            "chars": len(self.read()),
        }


UPDATE_NOTES_TOOL_DEF: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "desk__update_notes",
        "description": (
            "Record key findings, decisions, order/SKU/customer IDs, and next steps in notes.md "
            "so they survive context compaction."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "section": {
                    "type": "string",
                    "description": "Heading or topic for the note",
                },
                "content": {
                    "type": "string",
                    "description": "Concise factual notes to persist",
                },
                "mode": {
                    "type": "string",
                    "enum": ["append", "overwrite"],
                    "default": "append",
                },
            },
            "required": ["section", "content"],
        },
    },
}


class CustomerMemoryStore:
    """Per-customer long-term memory with read/write/update, never-store guard, and audit log."""

    def __init__(self, base_dir: Path | None = None):
        self.base_dir = base_dir or (Path(__file__).resolve().parent / "sessions/customer_memory")
        self.profiles_dir = self.base_dir / "profiles"
        self.audit_path = self.base_dir / "audit.jsonl"
        self.profiles_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _slug(customer_id: str) -> str:
        cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", customer_id.strip().lower()).strip("_")
        return cleaned or "unknown_customer"

    def _profile_file(self, customer_id: str) -> Path:
        return self.profiles_dir / f"{self._slug(customer_id)}.json"

    def _audit(self, action: str, customer_id: str, detail: dict[str, Any]) -> None:
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "action": action,
            "customer_id": customer_id,
            **detail,
        }
        with self.audit_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    @staticmethod
    def _check_never_store(key: str, value: Any) -> str | None:
        norm_key = key.strip().lower().replace("-", "_")
        if norm_key in NEVER_STORE_KEYS:
            return f"Blocked by never-store policy: restricted key '{key}'."
        val_str = (
            value
            if isinstance(value, str)
            else json.dumps(value, ensure_ascii=False, default=str)
        )
        for pat in SECRET_PATTERNS:
            if pat.search(val_str):
                return "Blocked by never-store policy: matches credential, token, or raw card pattern."
        return None

    def execute(
        self,
        action: str,
        customer_id: str,
        key: str | None = None,
        value: Any = None,
    ) -> dict[str, Any]:
        action = action.lower().strip()
        path = self._profile_file(customer_id)
        profile: dict[str, Any] = (
            json.loads(path.read_text(encoding="utf-8"))
            if path.exists()
            else {"customer_id": customer_id, "facts": {}, "updated_at": None}
        )

        clean_key = key.strip() if isinstance(key, str) and key.strip() else None
        if action == "read":
            self._audit("read", customer_id, {"keys": list(profile.get("facts", {}).keys())})
            return {"status": "ok", "profile": profile}

        if not clean_key:
            return {
                "status": "error",
                "error": "MISSING_KEY",
                "message": "Provide 'key' for write or update.",
            }

        blocked_reason = self._check_never_store(key, value)
        if blocked_reason:
            self._audit(
                "blocked_write",
                customer_id,
                {"attempted_action": action, "key": key, "reason": blocked_reason},
            )
            return {"status": "blocked", "reason": blocked_reason}

        facts = profile.setdefault("facts", {})
        if action == "write":
            facts[key] = value
        elif action == "update":
            if key not in facts:
                return {
                    "status": "error",
                    "error": "KEY_NOT_FOUND",
                    "message": f"Key '{key}' does not exist; use write.",
                }
            facts[key] = value
        else:
            return {
                "status": "error",
                "error": "INVALID_ACTION",
                "message": "Use read, write, or update.",
            }

        profile["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        path.write_text(
            json.dumps(profile, indent=2, ensure_ascii=False, default=str),
            encoding="utf-8",
        )
        self._audit(action, customer_id, {"key": key})
        return {
            "status": "ok",
            "customer_id": customer_id,
            "key": key,
            "facts": facts,
        }


CUSTOMER_MEMORY_TOOL_DEF: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "desk__customer_memory",
        "description": (
            "Read, write, or update long-term facts for a specific customer (such as preferred_courier). "
            "Never stores passwords, tokens, API keys, or raw payment card numbers."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["read", "write", "update"]},
                "customer_id": {"type": "string", "description": "Customer name or ID"},
                "key": {
                        "type": ["string", "null"],
                        "description": "Fact key, e.g. preferred_courier (omit or null for read)",
                    },
                "value": {"description": "Fact value to store or update"},
            },
            "required": ["action", "customer_id"],
        },
    },
}


class PromptCacheMeter:
    """Tracks reported cached input tokens and estimates prefix-cache savings."""

    def __init__(self, price_per_1m_in: float = 0.15, cached_discount_ratio: float = 0.5):
        self.price_per_1m_in = price_per_1m_in
        self.cached_discount_ratio = cached_discount_ratio
        self.total_prompt_tokens = 0
        self.total_cached_tokens = 0
        self.estimated_prefix_hits = 0

    def record(
        self,
        prompt_tokens: int,
        usage: Any,
        prefix_tokens: int,
        step: int,
    ) -> dict[str, int]:
        self.total_prompt_tokens += max(0, prompt_tokens)
        cached = 0
        details = getattr(usage, "prompt_tokens_details", None) if usage else None
        if details is not None:
            cached = int(getattr(details, "cached_tokens", 0) or 0)

        # Fallback estimate if provider does not return cached_tokens: after step 1,
        # the static system + active tools prefix is reusable across steps.
        if cached == 0 and step > 1 and prefix_tokens > 0:
            cached = min(prompt_tokens, prefix_tokens)
            self.estimated_prefix_hits += cached

        self.total_cached_tokens += cached
        return {
            "step_cached_tok": cached,
            "cum_cached_tok": self.total_cached_tokens,
        }

    def savings_summary(self) -> dict[str, Any]:
        saved_tokens = self.total_cached_tokens
        est_usd_saved = (
            saved_tokens * self.price_per_1m_in * self.cached_discount_ratio
        ) / 1_000_000
        return {
            "total_prompt_tokens": self.total_prompt_tokens,
            "total_cached_tokens": saved_tokens,
            "estimated_usd_saved": round(est_usd_saved, 6),
        }
